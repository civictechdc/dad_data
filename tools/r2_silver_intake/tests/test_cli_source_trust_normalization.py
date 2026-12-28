"""DI-clean regression tests routing all 5 normalization CLIs through infer_source_trust."""

from __future__ import annotations

import ast
import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
from typing import Any

import pandas as pd
import pytest

from r2_silver_intake.cli import resolve_catalog_row_source_trust
from r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr import _build_archive_pdf_ocr_job
from r2_silver_intake.cli.normalize_r2_archives import _process_one_archive
from r2_silver_intake.cli.normalize_r2_json_and_rescues import (
    run_phase_a_json_structured,
    run_phase_b_pii_rescues,
)
from r2_silver_intake.cli.normalize_r2_pdf_ocr import _materialize_pdf_for_row
from r2_silver_intake.cli.normalize_r2_silver import run_cvr_family, run_enr_family

_CLI_DIR = Path(__file__).resolve().parents[1] / "r2_silver_intake" / "cli"
_FIVE_CLIS = (
    "normalize_r2_silver.py",
    "normalize_r2_archives.py",
    "normalize_r2_json_and_rescues.py",
    "normalize_r2_pdf_ocr.py",
    "normalize_r2_archive_pdfs_ocr.py",
)
_HARDCODED_TRUST_VALUES = frozenset(
    {
        "official_or_primary",
        "civic_or_academic_reference",
        "unverified_third_party_mirror",
        "academic_or_research",
    }
)


class _MemR2Client:
    """In-memory R2 client stand-in for local DI tests (zero network)."""

    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = dict(blobs)

    def download_to_file(self, key: str, dest_path: Path, **kwargs: Any) -> Path:
        if key not in self.blobs:
            raise FileNotFoundError(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])
        return dest_path


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _make_macomb_jsonl_gz(label: str) -> bytes:
    header = {
        "_record_type": "event_header",
        "election_date": "2024-11-05",
        "contests": [
            {
                "id": "1",
                "name": label,
                "candidates": [{"id": "10", "displayName": "Yes", "isWriteIn": False}],
            }
        ],
    }
    ballot = {
        "id": 1,
        "isAdjudicated": False,
        "votes": [{"contestId": 1, "votedFor": [{"candidateInContest": {"id": 10}}]}],
    }
    return gzip.compress((json.dumps(header) + "\n" + json.dumps(ballot) + "\n").encode("utf-8"))


def _make_tally_enr_json(contest: str) -> bytes:
    return json.dumps(
        {
            "FullDataFile": {
                "ElectionName": "2024 General Election",
                "ElectionDate": "2024-11-05",
                "ContestData": [
                    {
                        "ContestId": "101",
                        "ContestTitle": contest,
                        "VoteFor": 1,
                        "Choices": [
                            {"ChoiceId": "1", "ChoiceName": "Alpha (DEM)", "TotalVotes": 120},
                            {"ChoiceId": "2", "ChoiceName": "Beta (REP)", "TotalVotes": 80},
                        ],
                    }
                ],
            }
        }
    ).encode("utf-8")


@pytest.mark.parametrize(
    ("r2_key", "row", "kwargs", "expected"),
    [
        (
            "raw/tier1/official.csv",
            {"source_trust": "academic_or_research", "source_group": "tier1"},
            {},
            "civic_or_academic_reference",
        ),
        (
            "raw/votedatabase_cvr_mirror/dc/file.csv",
            {"source_trust": "official_or_primary", "source_group": "dc"},
            {},
            "unverified_third_party_mirror",
        ),
        (
            r"raw\tier29c_mirrors\ca\file.csv",
            {"source_trust": "official_or_primary", "source_group": "ca"},
            {},
            "unverified_third_party_mirror",
        ),
        (
            "vdb_mirror.zip::sub/doc.pdf",
            {"source_trust": "official_or_primary", "source_group": "tier1"},
            {},
            "unverified_third_party_mirror",
        ),
        (
            "raw/official.zip::nested/vdb_sub.zip::sub/doc.pdf",
            {"source_trust": "official_or_primary", "source_group": "tier1"},
            {},
            "unverified_third_party_mirror",
        ),
        (
            "raw/official.zip::vdb_inner.pdf",
            {"source_trust": "official_or_primary", "source_group": "tier1"},
            {},
            "unverified_third_party_mirror",
        ),
        (
            "raw/5h_tier2_enrichment/bundle.zip::dv_study.pdf",
            {"source_trust": "official_or_primary", "source_group": "tier1"},
            {},
            "civic_or_academic_reference",
        ),
        (
            "raw/tier1/official.csv",
            {"source_trust": "official_or_primary", "source_group": "unofficial_mirror"},
            {"source_group": "archives"},
            "unverified_third_party_mirror",
        ),
        (
            "raw/tier1/official.csv",
            pd.Series({"source_trust": "academic_or_research", "source_group": "tier1"}),
            {},
            "civic_or_academic_reference",
        ),
        (
            "raw/tier1/official.csv",
            {"source_trust": "official_or_primary", "source_group": "unofficial_mirror"},
            {},
            "unverified_third_party_mirror",
        ),
        (
            "raw/tier1/official.csv",
            {"source_trust": "unknown_tier", "source_group": "tier1"},
            {},
            "unverified_third_party_mirror",
        ),
        (
            "raw/medsl/results.csv",
            {"source_trust": "official_or_primary", "source_group": "tier1"},
            {},
            "civic_or_academic_reference",
        ),
        (
            "raw/harvard_dataverse/study.dta",
            {"source_trust": "official_or_primary", "source_group": "tier1"},
            {},
            "civic_or_academic_reference",
        ),
        (
            "raw/tier1/study.dta",
            {"source_trust": float("nan"), "source_group": "tier1"},
            {"default_trust": "civic_or_academic_reference"},
            "civic_or_academic_reference",
        ),
        (
            "raw/tier1/study.dta",
            {"source_trust": pd.NA, "source_group": "tier1"},
            {"default_trust": "civic_or_academic_reference"},
            "civic_or_academic_reference",
        ),
        (
            "raw/tier1/file.csv",
            {"source_trust": " nan ", "source_group": "tier1"},
            {},
            "official_or_primary",
        ),
        (
            "raw/tier1/file.csv",
            {"source_trust": "academic_or_research", "source_group": "tier1"},
            {"existing_trust": "", "default_trust": "unverified_third_party_mirror"},
            "unverified_third_party_mirror",
        ),
        (
            "raw/votedatabase/file.dta",
            {"source_trust": "", "source_group": "tier1"},
            {"default_trust": "civic_or_academic_reference"},
            "unverified_third_party_mirror",
        ),
    ],
)
def test_resolve_catalog_row_source_trust_contract(
    r2_key: str,
    row: dict[str, Any],
    kwargs: dict[str, Any],
    expected: str,
) -> None:
    assert resolve_catalog_row_source_trust(r2_key, row=row, **kwargs) == expected


def test_normalize_r2_silver_enr_and_cvr_normalize_trust(tmp_path: Path) -> None:
    az_raw = gzip.compress(
        json.dumps(
            [
                {
                    "CountyName": "Apache",
                    "StateContestMatchId": 100,
                    "ContestName": "Governor",
                    "ChoiceMatchId": 1,
                    "ChoiceName": "Jane Doe (DEM)",
                    "ChoiceTotalVotes": 420,
                }
            ]
        ).encode("utf-8")
    )
    mac_legacy = _make_macomb_jsonl_gz("Prop Legacy")
    mac_blank = _make_macomb_jsonl_gz("Prop Blank")
    mac_mirror = _make_macomb_jsonl_gz("Prop Mirror")

    enr_keys = {
        "raw/medsl/az_2024.json.gz": ("official_or_primary", "medsl_az"),
        "raw/az/unofficial_site.json.gz": ("official_or_primary", "unofficial_mirror"),
        "raw/az/official_2024.json.gz": ("academic_or_research", "az_sos"),
    }
    cvr_blobs = {
        "raw/tier22c/macomb_legacy.jsonl.gz": mac_legacy,
        "raw/tier22c/macomb_blank.jsonl.gz": mac_blank,
        "raw/tier22c/macomb_mirror.jsonl.gz": mac_mirror,
    }
    client = _MemR2Client({**{k: az_raw for k in enr_keys}, **cvr_blobs})

    enr_rows = [
        {
            "r2_key": rk,
            "sha256": _sha(az_raw + rk.encode("utf-8")),
            "stored_bytes": len(az_raw),
            "source_group": sg,
            "route": "json_enr",
            "vendor_hint": "az_cdn_json",
            "license_class": "public_domain_state",
            "source_trust": st,
            "quarantine_reason": "",
        }
        for rk, (st, sg) in enr_keys.items()
    ]
    enr_stage = tmp_path / "enr"
    cvr_stage = tmp_path / "cvr"
    enr_stage.mkdir()
    cvr_stage.mkdir()
    enr_rep = run_enr_family(
        enr_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=enr_stage,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert enr_rep["processed_files"] == 3
    enr_df = pd.read_parquet(
        tmp_path / "enr" / "silver" / "v1" / "enr" / "election_results_canonical.parquet"
    )
    enr_trust = dict(zip(enr_df["source_r2_key"], enr_df["source_trust"], strict=False))
    assert enr_trust == {
        "raw/medsl/az_2024.json.gz": "civic_or_academic_reference",
        "raw/az/unofficial_site.json.gz": "unverified_third_party_mirror",
        "raw/az/official_2024.json.gz": "civic_or_academic_reference",
    }

    cvr_rows = [
        {
            "r2_key": "raw/tier22c/macomb_legacy.jsonl.gz",
            "sha256": _sha(mac_legacy),
            "source_group": "macomb_legacy",
            "stored_bytes": len(mac_legacy),
            "route": "cvr_canonical",
            "vendor_hint": "macomb_ballot_verifier_jsonl",
            "detected_format": "json",
            "license_class": "public_domain_local",
            "source_trust": "academic_or_research",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/tier22c/macomb_blank.jsonl.gz",
            "sha256": _sha(mac_blank),
            "source_group": "macomb_blank",
            "stored_bytes": len(mac_blank),
            "route": "cvr_canonical",
            "vendor_hint": "macomb_ballot_verifier_jsonl",
            "detected_format": "json",
            "license_class": "public_domain_local",
            "source_trust": "",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/tier22c/macomb_mirror.jsonl.gz",
            "sha256": _sha(mac_mirror),
            "source_group": "unofficial_mirror",
            "stored_bytes": len(mac_mirror),
            "route": "cvr_canonical",
            "vendor_hint": "macomb_ballot_verifier_jsonl",
            "detected_format": "json",
            "license_class": "public_domain_local",
            "source_trust": "official_or_primary",
            "quarantine_reason": "",
        },
    ]
    cvr_rep = run_cvr_family(
        cvr_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=cvr_stage,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert cvr_rep["processed_files"] == 3
    cvr_parts = list((tmp_path / "cvr" / "silver" / "v1").rglob("*.parquet"))
    assert cvr_parts
    cvr_df = pd.concat([pd.read_parquet(p) for p in cvr_parts], ignore_index=True)
    cvr_trust = dict(zip(cvr_df["source_r2_key"], cvr_df["source_trust"], strict=False))
    assert cvr_trust == {
        "raw/tier22c/macomb_legacy.jsonl.gz": "civic_or_academic_reference",
        "raw/tier22c/macomb_blank.jsonl.gz": "official_or_primary",
        "raw/tier22c/macomb_mirror.jsonl.gz": "unverified_third_party_mirror",
    }
    assert not cvr_df.loc[
        cvr_df["source_r2_key"] == "raw/tier22c/macomb_mirror.jsonl.gz", "reconciled_vs_official"
    ].any()


def test_normalize_r2_silver_precanonical_cvr_parquet_normalizes_trust(tmp_path: Path) -> None:
    from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS

    def _row(
        source_r2_key: str,
        source_trust: str,
        reconciled: bool,
        candidate: str,
    ) -> dict[str, Any]:
        return {
            "source_r2_key": source_r2_key,
            "source_sha256": "a" * 64,
            "source_trust": source_trust,
            "vendor_format": "hart_csv",
            "jurisdiction_name": "Wayne County",
            "state_abbr": "MI",
            "election_label": "2024 General",
            "precinct_name": "Pct 1",
            "ballot_type": "absentee",
            "counting_group": "absentee",
            "contest_name": "President",
            "selection_name": candidate,
            "vote_category": "candidate",
            "reconciled_vs_official": reconciled,
            "ballot_count": 50,
        }

    mirror_df = pd.DataFrame(
        [_row("raw/mi/inner_official.csv", "academic_or_research", True, "Alice")],
        columns=list(CVR_CANONICAL_COLUMNS),
    )
    mixed_df = pd.DataFrame(
        [
            _row("raw/mi/official_a.csv", "official_or_primary", True, "Alice"),
            _row("raw/mi/legacy_b.csv", "academic_or_research", True, "Bob"),
            _row("raw/votedatabase/inner_c.csv", "official_or_primary", True, "Carol"),
        ],
        columns=list(CVR_CANONICAL_COLUMNS),
    )
    mirror_buf = io.BytesIO()
    mirror_df.to_parquet(mirror_buf, index=False)
    mixed_buf = io.BytesIO()
    mixed_df.to_parquet(mixed_buf, index=False)
    mirror_bytes = mirror_buf.getvalue()
    mixed_bytes = mixed_buf.getvalue()

    mirror_rk = "raw/votedatabase_cvr_mirror/mi/precanon.parquet"
    mixed_rk = "raw/mi/official_precanon.parquet"
    client = _MemR2Client({mirror_rk: mirror_bytes, mixed_rk: mixed_bytes})
    stage = tmp_path / "precanon_stage"
    stage.mkdir()
    rep = run_cvr_family(
        [
            {
                "r2_key": mirror_rk,
                "sha256": _sha(mirror_bytes),
                "source_group": "mi_vdb",
                "stored_bytes": len(mirror_bytes),
                "route": "cvr_canonical",
                "vendor_hint": "",
                "detected_format": "parquet",
                "license_class": "public_domain_local",
                "source_trust": "official_or_primary",
                "quarantine_reason": "",
            },
            {
                "r2_key": mixed_rk,
                "sha256": _sha(mixed_bytes),
                "source_group": "mi_official",
                "stored_bytes": len(mixed_bytes),
                "route": "cvr_canonical",
                "vendor_hint": "",
                "detected_format": "parquet",
                "license_class": "public_domain_local",
                "source_trust": "official_or_primary",
                "quarantine_reason": "",
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 2
    out_parts = list((stage / "silver" / "v1").rglob("*.parquet"))
    assert out_parts
    out_df = pd.concat([pd.read_parquet(p) for p in out_parts], ignore_index=True)
    by_key = {
        str(r["source_r2_key"]): (str(r["source_trust"]), bool(r["reconciled_vs_official"]))
        for _, r in out_df.iterrows()
    }
    assert by_key == {
        "raw/mi/inner_official.csv": ("unverified_third_party_mirror", False),
        "raw/mi/official_a.csv": ("official_or_primary", True),
        "raw/mi/legacy_b.csv": ("civic_or_academic_reference", True),
        "raw/votedatabase/inner_c.csv": ("unverified_third_party_mirror", False),
    }


def test_normalize_r2_archives_normalizes_trust(tmp_path: Path) -> None:
    toi_bytes = (
        "# FILE NAME: 00042-00000001.toi\n"
        "# TITLE: Test 2024 Mayor\n"
        "# DATA TYPE: toi\n"
        "# NUMBER ALTERNATIVES: 2\n"
        "# NUMBER VOTERS: 10\n"
        "# ALTERNATIVE NAME 1: Alice\n"
        "# ALTERNATIVE NAME 2: Bob\n"
        "6: 1,2\n"
        "4: 2,1\n"
    ).encode("utf-8")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        info = tarfile.TarInfo(name="rcv/00042-00000001.toi")
        info.size = len(toi_bytes)
        tf.addfile(info, io.BytesIO(toi_bytes))
    xz_bytes = buf.getvalue()
    client = _MemR2Client(
        {
            "raw/tier1/legacy_rcv.tar.xz": xz_bytes,
            "raw/tier1/mirror_rcv.tar.xz": xz_bytes,
        }
    )

    for rk, sg, raw_trust, expected in (
        (
            "raw/tier1/legacy_rcv.tar.xz",
            "id_legacy",
            "academic_or_research",
            "civic_or_academic_reference",
        ),
        (
            "raw/tier1/mirror_rcv.tar.xz",
            "unofficial_mirror",
            "official_or_primary",
            "unverified_third_party_mirror",
        ),
    ):
        stage = tmp_path / sg
        stage.mkdir()
        res = _process_one_archive(
            "xz",
            {
                "r2_key": rk,
                "sha256": _sha(xz_bytes),
                "source_group": sg,
                "source_trust": raw_trust,
                "route": "unmapped",
                "declared_ext": ".tar.xz",
                "license_class": "public_domain_state",
                "quarantine_reason": "",
                "stored_bytes": len(xz_bytes),
            },
            client=client,  # type: ignore[arg-type]
            stage_dir=stage,
            max_bytes=50 * 1024 * 1024,
            upload=False,
            keep_local=True,
            resume=False,
            resumed_pdf_keys=set(),
            extra_quarantine={},
            eavs_data_dir=None,
            corpora_root=None,
            bucket="test-bucket",
            max_pdf_pages=20,
            min_free_gib=0.01,
        )
        assert res["status"] == "ok", res
        pqs = list((stage / "silver" / "v1").rglob("*.parquet"))
        assert len(pqs) == 1
        df = pd.read_parquet(pqs[0])
        assert set(df["source_trust"]) == {expected}
        if expected == "unverified_third_party_mirror":
            assert not df["reconciled_vs_official"].any()


def test_normalize_r2_json_and_rescues_phases_a_and_b_normalize_trust(tmp_path: Path) -> None:
    enr_legacy = _make_tally_enr_json("Governor")
    enr_mirror = _make_tally_enr_json("Secretary of State")
    csv_legacy = b"county,precinct,votes\nAda,P1,15\n"
    csv_mirror = b"county,precinct,votes\nBoise,P2,25\n"

    blobs = {
        "raw/ar/legacy_enr.json": enr_legacy,
        "raw/ar/mirror_enr.json": enr_mirror,
        "raw/id/legacy_rescue.csv": csv_legacy,
        "raw/id/mirror_rescue.csv": csv_mirror,
    }
    client = _MemR2Client(blobs)

    stage_a = tmp_path / "phase_a"
    rep_a = run_phase_a_json_structured(
        [
            {
                "r2_key": "raw/ar/legacy_enr.json",
                "sha256": _sha(enr_legacy),
                "source_group": "ar_legacy",
                "route": "json_enr",
                "vendor_hint": "tally_enr_json",
                "detected_format": "json",
                "license_class": "public_domain_state",
                "source_trust": "academic_or_research",
                "quarantine_reason": "",
                "stored_bytes": len(enr_legacy),
            },
            {
                "r2_key": "raw/ar/mirror_enr.json",
                "sha256": _sha(enr_mirror),
                "source_group": "unofficial_mirror",
                "route": "json_enr",
                "vendor_hint": "tally_enr_json",
                "detected_format": "json",
                "license_class": "public_domain_state",
                "source_trust": "official_or_primary",
                "quarantine_reason": "",
                "stored_bytes": len(enr_mirror),
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_a,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    assert rep_a["processed_files"] == 2
    df_a = pd.read_parquet(stage_a / "silver" / "v1" / "enr" / "enr_tally_and_misc.parquet")
    assert dict(zip(df_a["source_r2_key"], df_a["source_trust"], strict=False)) == {
        "raw/ar/legacy_enr.json": "civic_or_academic_reference",
        "raw/ar/mirror_enr.json": "unverified_third_party_mirror",
    }

    stage_b = tmp_path / "phase_b"
    rep_b = run_phase_b_pii_rescues(
        [
            {
                "r2_key": "raw/id/legacy_rescue.csv",
                "sha256": _sha(csv_legacy),
                "source_group": "id_legacy",
                "route": "quarantine_pii_restricted",
                "detected_format": "csv",
                "columns_json": json.dumps(["county", "precinct", "votes"]),
                "license_class": "public_domain_county",
                "source_trust": "academic_or_research",
                "quarantine_reason": "",
                "stored_bytes": len(csv_legacy),
            },
            {
                "r2_key": "raw/id/mirror_rescue.csv",
                "sha256": _sha(csv_mirror),
                "source_group": "unofficial_mirror",
                "route": "quarantine_pii_restricted",
                "detected_format": "csv",
                "columns_json": json.dumps(["county", "precinct", "votes"]),
                "license_class": "public_domain_county",
                "source_trust": "official_or_primary",
                "quarantine_reason": "",
                "stored_bytes": len(csv_mirror),
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_b,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    assert rep_b["processed_files"] == 2
    tab_pqs = list((stage_b / "silver" / "v1" / "tabular").glob("rescued_tab_*.parquet"))
    assert len(tab_pqs) == 2
    df_b = pd.concat([pd.read_parquet(p) for p in tab_pqs], ignore_index=True)
    assert dict(zip(df_b["_source_r2_key"], df_b["_source_trust"], strict=False)) == {
        "raw/id/legacy_rescue.csv": "civic_or_academic_reference",
        "raw/id/mirror_rescue.csv": "unverified_third_party_mirror",
    }


def test_pdf_ocr_cli_job_builders_normalize_trust(tmp_path: Path) -> None:
    pdf_cases = (
        (
            "raw/core-and-tier-a/doc/legacy.pdf",
            "state_docs",
            "academic_or_research",
            "civic_or_academic_reference",
        ),
        (
            "raw/core-and-tier-a/medsl/report.pdf",
            "medsl",
            "official_or_primary",
            "civic_or_academic_reference",
        ),
        (
            "raw/core-and-tier-a/doc/mirror.pdf",
            "unofficial_mirror",
            "official_or_primary",
            "unverified_third_party_mirror",
        ),
    )
    for idx, (rk, sg, raw_trust, expected) in enumerate(pdf_cases):
        local_pdf = tmp_path / rk.removeprefix("raw/core-and-tier-a/")
        local_pdf.parent.mkdir(parents=True, exist_ok=True)
        local_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        job, tmp_pdf, is_local, err = _materialize_pdf_for_row(
            {
                "source_r2_key": rk,
                "source_sha256": "a" * 64,
                "source_group": sg,
                "source_trust": raw_trust,
            },
            idx=idx,
            tmp_root=tmp_path / "tmp",
            client=None,
            eavs_data_dir=tmp_path,
            corpora_root=None,
        )
        assert err == "" and is_local and tmp_pdf is None and job is not None
        assert job.source_trust == expected

    dummy_pdf = tmp_path / "extracted.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    archive_cases = (
        (
            "vdb_mirror.zip::sub/doc.pdf",
            "tier1",
            "official_or_primary",
            "unverified_third_party_mirror",
        ),
        (
            "raw/medsl/bundle.zip::sub/doc.pdf",
            "tier1",
            "official_or_primary",
            "civic_or_academic_reference",
        ),
        ("raw/doc/standalone.pdf", "tier1", "unknown_garbage", "unverified_third_party_mirror"),
        ("raw/doc/legacy.pdf", "tier1", "academic_or_research", "civic_or_academic_reference"),
    )
    for rk, sg, raw_trust, expected in archive_cases:
        job = _build_archive_pdf_ocr_job(
            {
                "source_r2_key": rk,
                "source_sha256": "b" * 64,
                "source_group": sg,
                "source_trust": raw_trust,
            },
            dummy_pdf,
        )
        assert job.source_trust == expected


def test_five_clis_contain_no_raw_source_trust_fallback_or_hardcoded_trust_kwarg() -> None:
    violations: list[str] = []
    for name in _FIVE_CLIS:
        path = _CLI_DIR / name
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=name)
        for node in ast.walk(tree):
            if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
                for val in node.values:
                    src = ast.unparse(val)
                    if 'row.get("source_trust")' in src or "row.get('source_trust')" in src:
                        violations.append(f"{name}:{node.lineno}: raw boolean fallback `{src}`")
            if isinstance(node, ast.keyword) and node.arg == "source_trust":
                if (
                    isinstance(node.value, ast.Constant)
                    and node.value.value in _HARDCODED_TRUST_VALUES
                ):
                    violations.append(
                        f"{name}:{node.value.lineno}: hardcoded source_trust={node.value.value!r}"
                    )
    assert not violations, "\n".join(violations)
