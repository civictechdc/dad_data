"""Exercise both public OCR queues and their resumed outputs without R2 or a real OCR engine."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from test_archive_pdf_ocr_hardening import _clean_ocr_shim, _FakeR2, _make_summary_row
from test_intake_pdf import _write_minimal_text_pdf

from r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr import run_archive_pdfs_ocr
from r2_silver_intake.cli.normalize_r2_pdf_ocr import run_pdf_ocr_batch, select_ocr_candidates
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE

RESTRICTED = (
    "raw/pa/2024_Deficiency_List.pdf",
    "raw/tx/tx_longview_06012026_voter_checkins_pii.pdf",
    "raw/tx/tx_gillespie_results_and_bbm_pii_flagged.tar.gz::scan.pdf",
    "raw/fetched-tier-bc/pa_voter_file/scan.pdf",
    "raw/tx/reports.zip::appendix_pii.pdf",
)
CLEAN = "raw/tx/counts.pdf"


@pytest.mark.parametrize("resume", [False, True])
def test_selector_denies_restricted_keys_before_resume_and_limit(resume: bool) -> None:
    rows = [_make_summary_row(k, sha256="a" * 64) for k in (*RESTRICTED, CLEAN)]
    candidates, skipped = select_ocr_candidates(
        pd.DataFrame(rows),
        source_catalog={},
        allow_empty_catalog=True,
        already_processed_keys=set(RESTRICTED) if resume else set(),
        limit=1,
    )
    assert [row["source_r2_key"] for row in candidates] == [CLEAN]
    assert skipped == [
        {"r2_key": key, "reason": "ring1_enclave_permanent"} for key in sorted(RESTRICTED)
    ]


@pytest.mark.parametrize("private", [False, True])
def test_archive_runner_checks_parent_member_and_standalone_before_fetch(
    tmp_path: Path, private: bool
) -> None:
    client = _FakeR2({})
    cat = run_archive_pdfs_ocr(
        pd.DataFrame([_make_summary_row(k, sha256="a" * 64) for k in RESTRICTED]),
        out_dir=tmp_path,
        summary_filename="summary.parquet",
        tables_filename="tables.parquet",
        client=client,
        allow_empty_catalog=not private,
        engine="tesseract",
        private_enclave=private,
        min_free_gib=0,
    )
    if private:
        assert sorted(client.downloaded) == sorted(k.partition("::")[0] for k in RESTRICTED)
    else:
        assert client.downloaded == []
        assert cat["summary"]["parents_processed"] == 0
        assert cat["skipped_reasons"] == {"ring1_enclave_permanent": len(RESTRICTED)}
        assert set(cat["pii_blocked_keys"]) == set(RESTRICTED)


@pytest.mark.parametrize("archive", [False, True])
@pytest.mark.parametrize("prior_only", [False, True])
def test_resume_evicts_held_sources_from_ocr_output_and_receipts(
    tmp_path: Path, archive: bool, prior_only: bool
) -> None:
    pdf = _write_minimal_text_pdf([["County totals"]], tmp_path / "report.pdf")
    shim = _clean_ocr_shim(tmp_path / "clean_ocr.py")
    row = _make_summary_row(CLEAN, sha256="a" * 64)
    client = _FakeR2({CLEAN: pdf.read_bytes()})
    out = tmp_path / "silver/v1/pdf_reports"

    def run(frame: pd.DataFrame, resume: bool) -> dict:
        opts = dict(
            client=client, engine="fast-ocr", fast_ocr_bin=shim, resume=resume, min_free_gib=0
        )
        if archive:
            return run_archive_pdfs_ocr(
                frame,
                out_dir=out,
                summary_filename="pdf_ocr_summary.parquet",
                tables_filename="pdf_ocr_tables.parquet",
                allow_empty_catalog=True,
                **opts,
            )
        return run_pdf_ocr_batch(
            frame, stage_dir=tmp_path, source_catalog={}, allow_empty_catalog=True, **opts
        )

    assert run(pd.DataFrame([row]), False)["summary"]["total_silver_documents"] == 1
    assert len(pd.read_parquet(out / "pdf_ocr_tables.parquet")) == 2
    held = {**row, "extra": {"pii_check": {"checked": False}}}
    if prior_only:
        # An older runner left an unfinished, now restricted document outside this wave.
        for name in ("pdf_ocr_summary.parquet", "pdf_ocr_tables.parquet"):
            frame = pd.read_parquet(out / name)
            frame["source_r2_key"] = RESTRICTED[0]
            if name == "pdf_ocr_summary.parquet":
                frame["needs_ocr"] = True
            frame.to_parquet(out / name, index=False)
        resumed = run(pd.DataFrame([row]).iloc[:0], True)
        assert resumed["skipped_reasons"] == {"ring1_enclave_permanent": 1}
    else:
        resumed = run(pd.DataFrame([row, held]), True)
        assert resumed["skipped_reasons"] == {"quarantine_unreviewed": 1}
    assert client.downloaded == [CLEAN]
    for name in ("pdf_ocr_summary.parquet", "pdf_ocr_tables.parquet"):
        assert pd.read_parquet(out / name).empty
        receipt = json.loads((out / f"{name}.sha256.json").read_text(encoding="utf-8"))
        assert not receipt.get("raw_sha256")
    if not prior_only:
        assert not any(r["disposition"] == "complete" for r in resumed.get("resume_records", []))


def test_reviewed_pdf_remap_cannot_override_nested_license_denial() -> None:
    key = "raw/fetched-tier-bc/tier4_serp_in/cvr/in_carroll_2022_cvr.pdf"
    row = _make_summary_row(key, sha256="a" * 64)
    row["raw_sources"] = [{"license_class": PRIVATE_RESTRICTED_LICENSE}]
    candidates, skips = select_ocr_candidates(
        pd.DataFrame([row]),
        source_catalog={},
        allow_empty_catalog=True,
        include_all_pdfs=True,
    )
    assert not candidates
    assert skips == [{"r2_key": key, "reason": "restricted_license"}]


@pytest.mark.parametrize("suffix", ["", ".part002"])
def test_archive_respects_review_hold_on_parent_or_part(tmp_path: Path, suffix: str) -> None:
    client = _FakeR2({})
    key = "raw/tx/canvass.zip"
    schema = tmp_path / "schema.parquet"
    pd.DataFrame(
        [
            {
                "r2_key": key + suffix,
                "license_class": "public_domain_state",
                "route": "pdf_needs_ocr",
                "quarantine_reason": "",
                "allow_public_silver": False,
            }
        ]
    ).to_parquet(schema)
    cat = run_archive_pdfs_ocr(
        pd.DataFrame([_make_summary_row(key + "::scan.pdf", sha256="a" * 64)]),
        out_dir=tmp_path,
        summary_filename="summary.parquet",
        tables_filename="tables.parquet",
        schema_catalog_path=schema,
        client=client,
        engine="tesseract",
        min_free_gib=0,
    )
    assert not client.downloaded
    assert cat["skipped_reasons"] == {"quarantine_unreviewed": 1}
