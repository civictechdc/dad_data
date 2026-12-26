"""Tests for W5-Wire-JA: normalize_r2_json_and_rescues.py & normalize_r2_archives.py wiring."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
from typing import Any
import zipfile

import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import DEFAULT_RAW_BUCKET
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_archives import (
    _extract_wy_dem_ballots_from_tar,
    classify_catalog_row_kind,
    is_archive_row_admissible,
    run_archive_normalization,
)
from r2_silver_intake.cli.normalize_r2_json_and_rescues import (
    _collect_remap_extra_meta,
    run_phase_a_json_structured,
    run_phase_b_pii_rescues,
)
from r2_silver_intake.cli.normalize_r2_json_and_rescues import main as json_rescues_main
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.oracle import (
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    RemapDirective,
    lookup_mirror_quarantine_or_remap,
)


class _MemR2Client:
    """In-memory stand-in for R2Client serving raw objects by r2_key."""

    def __init__(self, payloads: dict[str, bytes]) -> None:
        self.payloads = dict(payloads)
        self.downloaded: list[str] = []

    def download_to_file(self, key: str, dest: Path) -> Path:
        self.downloaded.append(key)
        if key not in self.payloads:
            raise FileNotFoundError(f"Mock R2 key not found: {key}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.payloads[key])
        return dest


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _assert_receipt_provenance(rec: dict[str, Any], *, expect_remap: bool = False) -> None:
    assert rec.get("receipt_version") == "silver_receipt.v2"
    assert isinstance(rec.get("source_urls"), list) and len(rec["source_urls"]) >= 1
    raw_sha = rec.get("raw_sha256")
    assert isinstance(raw_sha, dict) and len(raw_sha) >= 1
    assert all(isinstance(v, str) and len(v) == 64 for v in raw_sha.values())
    assert str(rec.get("adapter_id") or "").strip() != ""
    assert str(rec.get("parser_version") or "").strip() != ""
    if expect_remap:
        em = rec.get("extra_meta") or {}
        assert str(em.get("remapped_from_r2_key") or "").strip() != ""
        assert str(em.get("remap_reason") or "").strip() != ""


def test_phase_a_routes_json_enr_and_json_tabular_ar_mo_vt_and_nulls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main() accepts json_enr + json_tabular, parses AR/MO/VT ENR, skips configs, nulls blanks."""
    ar_full = json.dumps(
        {
            "FullDataFile": {
                "ElectionName": "2024 Arkansas General Election",
                "ElectionDate": "2024-11-05",
                "ContestData": [
                    {
                        "ContestId": "101",
                        "ContestTitle": "U.S. President",
                        "VoteFor": 1,
                        "Choices": [
                            {"ChoiceId": "1", "ChoiceName": "Candidate A (REP)", "TotalVotes": 120},
                            {"ChoiceId": "2", "ChoiceName": "Candidate B (DEM)", "TotalVotes": 80},
                        ],
                    }
                ],
            }
        }
    ).encode("utf-8")
    ar_cfg = json.dumps(
        {"appConfig": {"apiUrl": "https://results.enr.clarityelections.com/AR"}}
    ).encode("utf-8")
    mo_full = json.dumps(
        {
            "FullDataFile": {
                "ElectionName": "2024 Missouri General Election",
                "ElectionDate": "2024-11-05",
                "ContestData": [
                    {
                        "ContestId": "201",
                        "ContestTitle": "Governor",
                        "VoteFor": 1,
                        "Choices": [
                            {"ChoiceId": "10", "ChoiceName": "Mike Kehoe (REP)", "TotalVotes": 300},
                            {
                                "ChoiceId": "11",
                                "ChoiceName": "Crystal Quade (DEM)",
                                "TotalVotes": 210,
                            },
                        ],
                    }
                ],
            }
        }
    ).encode("utf-8")
    mo_info = json.dumps(
        {
            "GetElectionInfo": {
                "ElectionId": "mo2024g",
                "ElectionName": "2024 General",
                "ElectionDate": "2024-11-05",
            }
        }
    ).encode("utf-8")
    vt_2024_gz = gzip.compress(
        json.dumps(
            {
                "election_name": "2024 Vermont General Election",
                "election_date": "2024-11-05",
                "offices": [
                    {
                        "office_id": "vt_gov",
                        "office_name": "Governor",
                        "towns": [
                            {
                                "town_name": "Burlington",
                                "candidates": [
                                    {
                                        "candidate_id": "c1",
                                        "candidate_name": "Phil Scott",
                                        "party": "REP",
                                        "votes": 450,
                                    },
                                    {
                                        "candidate_id": "c2",
                                        "candidate_name": "Esther Charlestin",
                                        "party": "DEM",
                                        "votes": 520,
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
        ).encode("utf-8")
    )
    vt_elections_gz = gzip.compress(
        json.dumps(
            [
                {"election_id": "101", "election_title": "2024 General", "notes": ""},
                {"election_id": "102", "election_title": "2022 General", "notes": "   "},
            ]
        ).encode("utf-8")
    )
    vt_towns_gz = gzip.compress(
        json.dumps(
            [
                {"town_id": "T1", "town_name": "Burlington", "county": "Chittenden", "note": ""},
                {"town_id": "T2", "town_name": "Montpelier", "county": "Washington", "note": "ok"},
            ]
        ).encode("utf-8")
    )

    k_ar_full = "raw/fetched-tier-bc/tier18/ar_tally_enr/FullDataFile.json"
    k_ar_cfg = "raw/fetched-tier-bc/tier18/ar_tally_enr/appConfig.json"
    k_mo_full = "raw/fetched-tier-bc/tier18/mo_tally_enr/FullDataFile.json"
    k_mo_info = "raw/fetched-tier-bc/tier18/mo_tally_enr/GetElectionInfo.json"
    k_vt_2024 = "raw/fetched-tier-bc/tier18/vt_electionresults/vt_2024_general.json.gz"
    k_vt_elec = "raw/fetched-tier-bc/tier18/vt_electionresults/vt_elections.json.gz"
    k_vt_towns = "raw/fetched-tier-bc/tier18/vt_electionresults/vt_towns.json.gz"

    payloads = {
        k_ar_full: ar_full,
        k_ar_cfg: ar_cfg,
        k_mo_full: mo_full,
        k_mo_info: mo_info,
        k_vt_2024: vt_2024_gz,
        k_vt_elec: vt_elections_gz,
        k_vt_towns: vt_towns_gz,
    }
    mock_client = _MemR2Client(payloads)

    catalog_rows = [
        {
            "r2_key": k_ar_full,
            "sha256": _sha(ar_full),
            "source_group": "ar_tally_enr",
            "route": "json_enr",
            "vendor_hint": "tally_enr_json",
            "license_class": "open_public_gov",
            "source_trust": "official_or_primary",
            "quarantine_reason": "",
            "stored_bytes": len(ar_full),
        },
        {
            "r2_key": k_ar_cfg,
            "sha256": _sha(ar_cfg),
            "source_group": "ar_tally_enr",
            "route": "json_enr",
            "vendor_hint": "tally_enr_json",
            "license_class": "open_public_gov",
            "source_trust": "official_or_primary",
            "quarantine_reason": "",
            "stored_bytes": len(ar_cfg),
        },
        {
            "r2_key": k_mo_full,
            "sha256": _sha(mo_full),
            "source_group": "mo_tally_enr",
            "route": "json_enr",
            "vendor_hint": "tally_enr_json",
            "license_class": "open_public_gov",
            "source_trust": "official_or_primary",
            "quarantine_reason": "",
            "stored_bytes": len(mo_full),
        },
        {
            "r2_key": k_mo_info,
            "sha256": _sha(mo_info),
            "source_group": "mo_tally_enr",
            "route": "json_enr",
            "vendor_hint": "tally_enr_json",
            "license_class": "open_public_gov",
            "source_trust": "official_or_primary",
            "quarantine_reason": "",
            "stored_bytes": len(mo_info),
        },
        {
            "r2_key": k_vt_2024,
            "sha256": _sha(vt_2024_gz),
            "source_group": "vt_electionresults",
            "route": "json_enr",
            "vendor_hint": "vt_electionresults_json",
            "license_class": "open_public_gov",
            "source_trust": "official_or_primary",
            "quarantine_reason": "",
            "stored_bytes": len(vt_2024_gz),
        },
        {
            "r2_key": k_vt_elec,
            "sha256": _sha(vt_elections_gz),
            "source_group": "vt_electionresults",
            "route": "json_enr",
            "vendor_hint": "vt_electionresults_json",
            "license_class": "open_public_gov",
            "source_trust": "official_or_primary",
            "quarantine_reason": "",
            "stored_bytes": len(vt_elections_gz),
        },
        {
            "r2_key": k_vt_towns,
            "sha256": _sha(vt_towns_gz),
            "source_group": "vt_electionresults",
            "route": "json_tabular",
            "vendor_hint": "",
            "license_class": "open_public_gov",
            "source_trust": "official_or_primary",
            "quarantine_reason": "",
            "stored_bytes": len(vt_towns_gz),
        },
    ]
    cat_pq = tmp_path / "schema_catalog.parquet"
    pd.DataFrame(catalog_rows).to_parquet(cat_pq, index=False)

    stage_dir = tmp_path / "stage"
    import r2_silver_intake.cli.normalize_r2_json_and_rescues as njsr

    monkeypatch.setattr(njsr, "MIN_WAVE4C_FREE_DISK_GIB", 0.01)
    monkeypatch.setattr(njsr, "load_r2_token", lambda env_file=None: "test-token")
    monkeypatch.setattr(njsr, "R2Client", lambda **kwargs: mock_client)

    rc = json_rescues_main(
        [
            "--schema-catalog",
            str(cat_pq),
            "--stage-dir",
            str(stage_dir),
            "--phases",
            "a",
            "--keep-local",
        ]
    )
    assert rc == 0

    cat_out = json.loads((stage_dir / "silver_catalog_wave4c.v1.json").read_text(encoding="utf-8"))
    phase_a = cat_out["phases"]["phase_a_json_structured"]
    assert phase_a["candidates"] == 7
    assert phase_a["processed_enr_files"] == 3
    assert phase_a["processed_tabular_files"] == 2
    assert phase_a["control_metadata_skipped"] == 2

    enr_pq = stage_dir / "silver" / "v1" / "enr" / "enr_tally_and_misc.parquet"
    assert enr_pq.is_file()
    df_enr = pd.read_parquet(enr_pq)
    assert len(df_enr.columns) == 24
    assert set(df_enr["state_abbr"]) == {"AR", "MO", "VT"}
    assert "vt_electionresults" in set(df_enr["vendor"])
    _assert_receipt_provenance(
        json.loads(Path(f"{enr_pq}.sha256.json").read_text(encoding="utf-8"))
    )

    tab_pqs = sorted((stage_dir / "silver" / "v1" / "tabular").glob("json_tab_*.parquet"))
    assert len(tab_pqs) == 2
    for tpq in tab_pqs:
        _assert_receipt_provenance(
            json.loads(Path(f"{tpq}.sha256.json").read_text(encoding="utf-8"))
        )
        tbl = pq.read_table(tpq)
        for col_name in ("notes", "note"):
            if col_name in tbl.column_names:
                assert tbl.column(col_name).null_count >= 1

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit
    assert not any(w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"])


def test_phase_a_and_b_honor_superseded_skip_without_downloading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """overrides.json superseded_skip entries record excluded_inputs and skip before download."""
    import r2_silver_intake.cli.normalize_r2_json_and_rescues as njsr

    monkeypatch.setattr(njsr, "MIN_WAVE4C_FREE_DISK_GIB", 0.01)

    class _FailIfCalledClient:
        def download_to_file(self, key: str, dest: Path) -> Path:
            raise AssertionError(f"Should not download superseded_skip key: {key}")

    nv_key1 = (
        "raw/fetched-tier-bc/local_browser_harvest/nv_vivid/vivid_2026_ballot_and_turnout.json"
    )
    nv_key2 = "raw/fetched-tier-bc/local_browser_harvest/nv_vivid/turnout-seed.json"
    or_key = "raw/fetched-tier-bc/local_browser_harvest/or_socrata/or_8h6y_5uec.csv"

    rep_a = run_phase_a_json_structured(
        [
            {
                "r2_key": nv_key1,
                "sha256": "1" * 64,
                "source_group": "nv_vivid",
                "route": "json_tabular",
                "license_class": "open_public_gov",
                "stored_bytes": 500,
            },
            {
                "r2_key": nv_key2,
                "sha256": "2" * 64,
                "source_group": "nv_vivid",
                "route": "json_enr",
                "license_class": "open_public_gov",
                "stored_bytes": 500,
            },
        ],
        client=_FailIfCalledClient(),  # type: ignore[arg-type]
        stage_dir=tmp_path / "stage_a",
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    assert rep_a["processed_files"] == 0
    assert rep_a["excluded_inputs_count"] == 2
    assert {e["r2_key"] for e in rep_a["excluded_inputs"]} == {nv_key1, nv_key2}
    assert all(e["reason"].startswith("superseded_skip:") for e in rep_a["excluded_inputs"])
    assert rep_a["skipped_reasons"].get("superseded_skip") == 2

    rep_b = run_phase_b_pii_rescues(
        [
            {
                "r2_key": or_key,
                "sha256": "3" * 64,
                "source_group": "or_socrata",
                "route": "quarantine_pii_restricted",
                "license_class": "open_public_gov",
                "detected_format": "csv",
                "stored_bytes": 500,
                "columns_json": json.dumps(["county", "votes"]),
            }
        ],
        client=_FailIfCalledClient(),  # type: ignore[arg-type]
        stage_dir=tmp_path / "stage_b",
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    assert rep_b["processed_files"] == 0
    assert rep_b["excluded_inputs_count"] == 1
    assert rep_b["excluded_inputs"][0]["r2_key"] == or_key
    assert rep_b["excluded_inputs"][0]["reason"].startswith("superseded_skip:")


def test_phase_a_big_local_explosion_and_s1_remap_stamping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase A explodes big_local_election_results, honors S1 remaps, and blocks unremapped keys."""
    import r2_silver_intake.cli.normalize_r2_json_and_rescues as njsr

    monkeypatch.setattr(njsr, "MIN_WAVE4C_FREE_DISK_GIB", 0.01)

    big_local_raw = json.dumps(
        {
            "scraped_datetime": "2024-11-06T03:00:00Z",
            "election": {"state": "CA", "election_date": "2024-11-05", "type": "general"},
            "races": [
                {
                    "race_id": "r1",
                    "race_name": "U.S. Senate",
                    "candidates": [
                        {
                            "candidate_name": "Adam Schiff",
                            "party": "DEM",
                            "votes": 50000,
                            "pct": 58.5,
                        },
                        {
                            "candidate_name": "Steve Garvey",
                            "party": "",
                            "votes": 35470,
                            "pct": 41.5,
                        },
                    ],
                }
            ],
            "ballot_measures": [
                {
                    "measure_name": "Prop 36",
                    "yes_votes": 60000,
                    "no_votes": 25000,
                    "yes_pct": 70.6,
                    "no_pct": 29.4,
                }
            ],
        }
    ).encode("utf-8")

    wy_remap_key = "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz"
    wy_remap_raw = gzip.compress(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"OBJECTID": 1, "DISTRICT": "Braham ISD 314"},
                        "geometry": {"type": "Point", "coordinates": [-93.17, 45.73]},
                    }
                ],
            }
        ).encode("utf-8")
    )

    unremapped_mislabel_key = next(
        k
        for k in KNOWN_MISLABELED_MIRROR_KEYS
        if lookup_mirror_quarantine_or_remap(k)[0] is not None
    )
    manual_gate_key = next(iter(KNOWN_MANUAL_REVIEW_GATES))

    k_bl = "raw/fetched-tier-bc/big_local_election_results/ca_2024.json"
    client = _MemR2Client({k_bl: big_local_raw, wy_remap_key: wy_remap_raw})

    stage_dir = tmp_path / "stage"
    rep = run_phase_a_json_structured(
        [
            {
                "r2_key": k_bl,
                "sha256": _sha(big_local_raw),
                "source_group": "big_local_election_results",
                "route": "json_tabular",
                "license_class": "open_academic_civic",
                "source_trust": "civic_or_academic_reference",
                "quarantine_reason": "",
                "stored_bytes": len(big_local_raw),
            },
            {
                "r2_key": wy_remap_key,
                "sha256": _sha(wy_remap_raw),
                "source_group": "tier4_serp_wy",
                "route": "json_tabular",
                "license_class": "open_public_gov",
                "source_trust": "official_or_primary",
                "quarantine_reason": "MISLABELED_STATE_IN_FILENAME",
                "stored_bytes": len(wy_remap_raw),
            },
            {
                "r2_key": unremapped_mislabel_key,
                "sha256": "a" * 64,
                "source_group": "mirror",
                "route": "json_tabular",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": 128,
            },
            {
                "r2_key": manual_gate_key,
                "sha256": "b" * 64,
                "source_group": "mirror",
                "route": "json_tabular",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": 128,
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50_000_000,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )

    assert rep["processed_tabular_files"] == 1
    assert rep["processed_gis_files"] == 1
    assert rep["skipped_files"] == 2

    tab_pqs = list((stage_dir / "silver" / "v1" / "tabular").glob("json_tab_*.parquet"))
    assert len(tab_pqs) == 1
    df_bl = pd.read_parquet(tab_pqs[0])
    assert len(df_bl) == 4
    assert "races" not in df_bl.columns
    assert set(df_bl["candidate_name"]) == {"Adam Schiff", "Steve Garvey", "Yes", "No"}
    assert pq.read_table(tab_pqs[0]).column("party").null_count >= 1

    gis_pqs = list((stage_dir / "silver" / "v1" / "geojson").glob("json_gis_*.parquet"))
    assert len(gis_pqs) == 1
    gis_rec = json.loads(Path(f"{gis_pqs[0]}.sha256.json").read_text(encoding="utf-8"))
    _assert_receipt_provenance(gis_rec, expect_remap=True)
    assert gis_rec["extra_meta"]["remapped_from_r2_key"] == wy_remap_key
    assert gis_rec["extra_meta"]["remap_state"] == "MN"

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["p0_failure_count"] == 0, audit["p0_failures"]
    assert audit["verdict"] == "PASS"
    assert not any(w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"])


def test_archives_s1_remap_sauk_oakland_and_quarantine_gates(
    tmp_path: Path,
) -> None:
    """S1 remaps (Sauk->TX/Taylor/2020G, Oakland->CA/Statewide/2021) admit unmocked & stamp."""
    sauk_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip"
    oakland_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/mi/"
        "Oakland-CVRExport-7-5-2022_09-27-25_AM.zip"
    )
    wy_geo_key = "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz"
    unremapped_key = next(
        k
        for k in KNOWN_MISLABELED_MIRROR_KEYS
        if lookup_mirror_quarantine_or_remap(k)[0] is not None
    )
    manual_key = next(iter(KNOWN_MANUAL_REVIEW_GATES))

    # Admission checks: remapped keys pass under cvr_canonical and all quarantine_remap_* routes.
    for qroute in (
        "cvr_canonical",
        "quarantine_mislabel",
        "quarantine_remap_state",
        "quarantine_remap_county",
        "quarantine_remap_cycle",
    ):
        assert (
            classify_catalog_row_kind({"r2_key": sauk_key, "route": qroute, "declared_ext": ".zip"})
            == "zip"
        )
        assert is_archive_row_admissible(
            {
                "r2_key": sauk_key,
                "route": qroute,
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": 1024,
            },
            extra_quarantine={},
            max_bytes=10_000_000,
        ) == (True, "")

    # empty_or_corrupt MUST stay hard-blocked even when a remap directive exists!
    assert (
        is_archive_row_admissible(
            {
                "r2_key": sauk_key,
                "route": "quarantine_remap_state",
                "license_class": "open_academic_civic",
                "quarantine_reason": "EMPTY_OR_CORRUPT",
                "stored_bytes": 1024,
            },
            extra_quarantine={},
            max_bytes=10_000_000,
        )[0]
        is False
    )
    assert (
        is_archive_row_admissible(
            {
                "r2_key": sauk_key,
                "route": "quarantine_empty_or_corrupt",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": 1024,
            },
            extra_quarantine={},
            max_bytes=10_000_000,
        )[0]
        is False
    )

    assert (
        classify_catalog_row_kind(
            {"r2_key": oakland_key, "route": "cvr_canonical", "declared_ext": ".zip"}
        )
        == "zip"
    )
    assert is_archive_row_admissible(
        {
            "r2_key": wy_geo_key,
            "route": "geojson",
            "license_class": "open_public_gov",
            "quarantine_reason": "",
            "stored_bytes": 1024,
        },
        extra_quarantine={},
        max_bytes=10_000_000,
    ) == (True, "")
    assert (
        is_archive_row_admissible(
            {
                "r2_key": unremapped_key,
                "route": "unmapped",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": 1024,
            },
            extra_quarantine={},
            max_bytes=10_000_000,
        )[0]
        is False
    )
    assert (
        is_archive_row_admissible(
            {
                "r2_key": manual_key,
                "route": "unmapped",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": 1024,
            },
            extra_quarantine={},
            max_bytes=10_000_000,
        )[0]
        is False
    )

    # Build synthetic ES&S CVR ZIPs for BOTH Sauk & Oakland + macOS AppleDouble junk members.
    sauk_buf = io.BytesIO()
    ess_sauk = (
        "Cast Vote Record,Precinct,Ballot Style,President\n"
        "1,Pct 1,Style A,Donald J. Trump\n"
        "2,Pct 1,Style A,Donald J. Trump\n"
        "3,Pct 2,Style B,Joseph R. Biden\n"
    ).encode("utf-8")
    with zipfile.ZipFile(sauk_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("._Taylor_2020_CVR.csv", b"\x00\x05\x16\x07AppleDoubleGarbage")
        zf.writestr("__MACOSX/._Taylor_2020_CVR.csv", b"\x00\x05\x16\x07AppleDoubleGarbage")
        zf.writestr("Taylor_2020_CVR.csv", ess_sauk)
    sauk_zip_bytes = sauk_buf.getvalue()

    oak_buf = io.BytesIO()
    ess_oak = (
        "Cast Vote Record,Precinct,Ballot Style,Governor Recall\n"
        "10,Pct 10,Style R,No\n"
        "11,Pct 10,Style R,Yes\n"
    ).encode("utf-8")
    with zipfile.ZipFile(oak_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("CA_2021_Recall_CVR.csv", ess_oak)
    oak_zip_bytes = oak_buf.getvalue()

    # End-to-end UNMOCKED run: real cvr_canonical.assert_cvr_source_allowed admits Sauk & Oakland!
    stage_dir = tmp_path / "stage_sauk_oakland"
    client = _MemR2Client({sauk_key: sauk_zip_bytes, oakland_key: oak_zip_bytes})
    cat = run_archive_normalization(
        [
            {
                "r2_key": sauk_key,
                "sha256": _sha(sauk_zip_bytes),
                "source_group": "votedatabase_cvr_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "quarantine_remap_state",
                "declared_ext": ".zip",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(sauk_zip_bytes),
            },
            {
                "r2_key": oakland_key,
                "sha256": _sha(oak_zip_bytes),
                "source_group": "votedatabase_cvr_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "quarantine_remap_cycle",
                "declared_ext": ".zip",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(oak_zip_bytes),
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("zip",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
    )

    assert cat["summary"]["archives_processed"] == 2
    assert cat["summary"]["appledouble_members_skipped"] == 2
    cvr_pqs = sorted((stage_dir / "silver" / "v1" / "cvr_canonical").glob("arch_cvr_*.parquet"))
    assert len(cvr_pqs) == 2

    by_src: dict[str, tuple[pd.DataFrame, dict[str, Any]]] = {}
    for pq_p in cvr_pqs:
        df_c = pd.read_parquet(pq_p)
        rec_c = json.loads(Path(f"{pq_p}.sha256.json").read_text(encoding="utf-8"))
        by_src[str(df_c["source_r2_key"].iloc[0])] = (df_c, rec_c)

    df_sauk, rec_sauk = by_src[sauk_key]
    assert int(df_sauk["votes"].sum()) == 3
    assert set(df_sauk["jurisdiction_name"]) == {"Taylor, TX"}
    assert set(df_sauk["election_label"]) == {"2020G"}
    _assert_receipt_provenance(rec_sauk, expect_remap=True)
    assert rec_sauk["extra_meta"]["remapped_from_r2_key"] == sauk_key
    assert rec_sauk["extra_meta"]["remap_state"] == "TX"
    assert rec_sauk["extra_meta"]["remap_county"] == "Taylor"
    assert rec_sauk["extra_meta"]["remap_cycle"] == "2020G"
    assert rec_sauk["extra_meta"]["appledouble_members_skipped"] == 2
    assert rec_sauk["source_urls"] == [f"r2://{DEFAULT_RAW_BUCKET}/{sauk_key}"]

    df_oak, rec_oak = by_src[oakland_key]
    assert int(df_oak["votes"].sum()) == 2
    assert set(df_oak["jurisdiction_name"]) == {"Statewide, CA"}
    assert set(df_oak["election_label"]) == {"2021"}
    _assert_receipt_provenance(rec_oak, expect_remap=True)
    assert rec_oak["extra_meta"]["remapped_from_r2_key"] == oakland_key
    assert rec_oak["extra_meta"]["remap_state"] == "CA"
    assert rec_oak["extra_meta"]["remap_cycle"] == "2021"

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["p0_failure_count"] == 0, audit["p0_failures"]
    assert audit["verdict"] == "PASS"

    # Extra quarantine: Sauk MISLABELED_STATE succeeds; Oakland EMPTY_OR_CORRUPT fails closed.
    stage_eq = tmp_path / "stage_sauk_eq"
    cat_eq = run_archive_normalization(
        [
            {
                "r2_key": sauk_key,
                "sha256": _sha(sauk_zip_bytes),
                "source_group": "votedatabase_cvr_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "quarantine_remap_state",
                "declared_ext": ".zip",
                "license_class": "open_academic_civic",
                "quarantine_reason": "MISLABELED_STATE",
                "stored_bytes": len(sauk_zip_bytes),
            },
            {
                "r2_key": oakland_key,
                "sha256": _sha(oak_zip_bytes),
                "source_group": "votedatabase_cvr_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "quarantine_remap_cycle",
                "declared_ext": ".zip",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(oak_zip_bytes),
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_eq,
        kinds=("zip",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
        extra_quarantine={
            sauk_key: "MISLABELED_STATE",
            oakland_key: "EMPTY_OR_CORRUPT",
        },
    )
    assert cat_eq["summary"]["archives_processed"] == 1
    assert cat_eq["summary"]["archives_skipped"] == 1
    eq_pqs = list((stage_eq / "silver" / "v1" / "cvr_canonical").glob("arch_cvr_*.parquet"))
    assert len(eq_pqs) == 1
    assert set(pd.read_parquet(eq_pqs[0])["source_r2_key"]) == {sauk_key}


def test_archives_wy_dem_tar_xz_ballots_json_and_appledouble_skip(
    tmp_path: Path,
) -> None:
    """WY Dem .tar.xz routes 04/ballots.json -> real parse_wy_dem_ballots_json & skips ._*."""
    wy_live_key = (
        "raw/fetched-tier-bc/tier21c_cvr_in_counties/wy/cvr_rcv_mirror/"
        "rcv_report_WY_dem_2020_04.tar.xz"
    )
    assert (
        classify_catalog_row_kind(
            {
                "r2_key": wy_live_key,
                "route": "tabular",
                "declared_ext": ".xz",
                "detected_format": "csv",
            }
        )
        == "xz"
    )
    assert (
        classify_catalog_row_kind(
            {
                "r2_key": "raw/fetched-tier-bc/other/results.csv",
                "route": "tabular",
                "declared_ext": ".csv",
                "detected_format": "csv",
            }
        )
        is None
    )
    assert (
        classify_catalog_row_kind(
            {
                "r2_key": wy_live_key,
                "route": "quarantine_pii_restricted",
                "declared_ext": ".xz",
                "detected_format": "csv",
            }
        )
        is None
    )
    assert (
        classify_catalog_row_kind(
            {
                "r2_key": wy_live_key,
                "route": "skip_empty",
                "declared_ext": ".xz",
                "detected_format": "csv",
            }
        )
        is None
    )

    wy_key = "raw/fetched-tier-bc/wy/cvr_rcv_mirror/rcv_report_WY_dem_2020_04.tar.xz"
    ballots_payload = json.dumps(
        {
            "ballots": [
                {"id": "b1", "votes": ["Joe Biden", "Bernie Sanders"]},
                {"id": "b2", "votes": ["Joe Biden"]},
                {"id": "b3", "votes": ["Bernie Sanders", "Elizabeth Warren"]},
            ]
        }
    ).encode("utf-8")
    appledouble_garbage = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        "

    tar_path = tmp_path / "rcv_report_WY_dem_2020_04.tar.xz"
    with tarfile.open(tar_path, "w:xz") as tf:
        for mname, data in (
            ("04/._ballots.json", appledouble_garbage),
            ("__MACOSX/04/._ballots.json", appledouble_garbage),
            ("04/ballots.json", ballots_payload),
        ):
            ti = tarfile.TarInfo(name=mname)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    tar_bytes = tar_path.read_bytes()

    stage_dir = tmp_path / "stage_wy"
    client = _MemR2Client({wy_key: tar_bytes})
    cat = run_archive_normalization(
        [
            {
                "r2_key": wy_key,
                "sha256": _sha(tar_bytes),
                "source_group": "cvr_rcv_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "tabular",
                "declared_ext": ".xz",
                "detected_format": "csv",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(tar_bytes),
            }
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("xz",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
    )

    assert cat["summary"]["archives_processed"] == 1
    assert cat["summary"]["appledouble_members_skipped"] == 2

    cvr_pqs = list((stage_dir / "silver" / "v1" / "cvr_canonical").glob("arch_cvr_*.parquet"))
    assert len(cvr_pqs) == 1
    df_cvr = pd.read_parquet(cvr_pqs[0])
    assert list(df_cvr.columns) == list(CVR_CANONICAL_COLUMNS)
    assert set(df_cvr["vendor_format"]) == {"wy_rcv_ballots_json"}
    assert int(df_cvr["votes"].sum()) == 5
    rank1 = df_cvr[df_cvr["contest_name"].str.endswith("rcv_rank_1")]
    assert int(rank1["votes"].sum()) == 3
    assert set(rank1["selection_name"]) == {"Joe Biden", "Bernie Sanders"}
    assert set(df_cvr["selection_name"]) == {"Joe Biden", "Bernie Sanders", "Elizabeth Warren"}

    rec = json.loads(Path(f"{cvr_pqs[0]}.sha256.json").read_text(encoding="utf-8"))
    _assert_receipt_provenance(rec)
    assert rec["extra_meta"]["appledouble_members_skipped"] == 2

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit
    assert audit["p0_failure_count"] == 0


def test_archives_big_local_zip_explodes_snapshots_and_nulls_blanks(
    tmp_path: Path,
) -> None:
    """local-election-results-etl-main.zip emits exploded race/candidate rows with SQL NULLs."""
    bl_key = "raw/fetched-tier-bc/big_local_election_results/local-election-results-etl-main.zip"
    snap1 = {
        "scraped_datetime": "2024-11-06T03:00:00Z",
        "election": {"state": "CA", "election_date": "2024-11-05", "type": "general"},
        "races": [
            {
                "race_id": "r1",
                "race_name": "Mayor",
                "candidates": [
                    {"candidate_name": "Alice Smith", "party": "DEM", "votes": 1200, "pct": 60.0},
                    {"candidate_name": "Bob Jones", "party": "", "votes": 800, "pct": 40.0},
                ],
            }
        ],
    }
    snap2 = {
        "scraped_datetime": "2024-11-06T04:00:00Z",
        "election": {"state": "WA", "election_date": "2024-11-05", "type": "general"},
        "ballot_measures": [
            {
                "measure_name": "Initiative 2117",
                "yes_votes": 900,
                "no_votes": 1500,
                "yes_pct": 37.5,
                "no_pct": 62.5,
            }
        ],
    }

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("local-election-results-etl-main/._ca.json", b"\x00\x05\x16\x07AppleDouble")
        zf.writestr("local-election-results-etl-main/data/ca.json", json.dumps(snap1))
        zf.writestr("local-election-results-etl-main/data/wa.json", json.dumps(snap2))
    zip_bytes = zbuf.getvalue()

    stage_dir = tmp_path / "stage_bl"
    client = _MemR2Client({bl_key: zip_bytes})
    cat = run_archive_normalization(
        [
            {
                "r2_key": bl_key,
                "sha256": _sha(zip_bytes),
                "source_group": "big_local_election_results",
                "source_trust": "civic_or_academic_reference",
                "route": "unmapped",
                "declared_ext": ".zip",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(zip_bytes),
            }
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("zip",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
    )

    assert cat["summary"]["archives_processed"] == 1
    assert cat["summary"]["appledouble_members_skipped"] == 1

    tab_pqs = list((stage_dir / "silver" / "v1" / "tabular").glob("arch_tab_*.parquet"))
    assert len(tab_pqs) == 1
    df_tab = pd.read_parquet(tab_pqs[0])
    assert len(df_tab) == 4
    assert "races" not in df_tab.columns
    assert "ballot_measures" not in df_tab.columns
    assert set(df_tab["race_name"]) == {"Mayor", "Initiative 2117"}
    assert set(df_tab["candidate_name"]) == {"Alice Smith", "Bob Jones", "Yes", "No"}
    assert pq.read_table(tab_pqs[0]).column("party").null_count >= 1

    rec = json.loads(Path(f"{tab_pqs[0]}.sha256.json").read_text(encoding="utf-8"))
    _assert_receipt_provenance(rec)
    assert rec["extra_meta"]["big_local_exploded"] is True
    assert rec["extra_meta"]["appledouble_members_skipped"] == 1

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit
    assert not any(w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"])


def test_archives_wy_multi_member_reagg_and_non_wy_ballots_json_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multi-member WY .tar.xz re-aggregates votes; non-WY ballots.json never gets WY labels."""
    # 1. Multi-member WY .tar.xz (04/ballots.json + 05/ballots.json + .toi) opens .tar.xz ONCE
    #    and groupby-sums overlapping (contest_name, selection_name) rows cleanly!
    wy_key = "raw/fetched-tier-bc/wy/cvr_rcv_mirror/rcv_report_WY_dem_2020_multi.tar.xz"
    b04 = json.dumps(
        {
            "ballots": [
                {"id": "b1", "votes": ["Joe Biden", "Bernie Sanders"]},
                {"id": "b2", "votes": ["Joe Biden", "under"]},
            ]
        }
    ).encode("utf-8")
    b05 = json.dumps(
        {
            "ballots": [
                {"id": "b3", "votes": ["Joe Biden", "Bernie Sanders"]},
                {"id": "b4", "votes": ["Elizabeth Warren", "under"]},
            ]
        }
    ).encode("utf-8")
    toi_bytes = (
        "# TITLE: Supplemental Rank Race\n"
        "# ALTERNATIVE NAME 1: Alice\n"
        "# ALTERNATIVE NAME 2: Bob\n"
        "2: 1, 2\n"
    ).encode("utf-8")

    wy_tar = tmp_path / "rcv_report_WY_dem_2020_multi.tar.xz"
    with tarfile.open(wy_tar, "w:xz") as tf:
        for mname, data in (
            ("04/ballots.json", b04),
            ("05/ballots.json", b05),
            ("extra/race.toi", toi_bytes),
        ):
            ti = tarfile.TarInfo(name=mname)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    wy_bytes = wy_tar.read_bytes()

    xz_open_count = 0
    orig_tar_open = tarfile.open

    def _counting_tar_open(name: Any = None, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        nonlocal xz_open_count
        if name is not None and str(name).endswith(".xz") and "r" in mode:
            xz_open_count += 1
        return orig_tar_open(name, mode, *args, **kwargs)

    monkeypatch.setattr(tarfile, "open", _counting_tar_open)

    stage_wy = tmp_path / "stage_wy_multi"
    cat_wy = run_archive_normalization(
        [
            {
                "r2_key": wy_key,
                "sha256": _sha(wy_bytes),
                "source_group": "cvr_rcv_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "unmapped",
                "declared_ext": ".xz",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(wy_bytes),
            }
        ],
        client=_MemR2Client({wy_key: wy_bytes}),  # type: ignore[arg-type]
        stage_dir=stage_wy,
        kinds=("xz",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
    )
    assert cat_wy["summary"]["archives_processed"] == 1
    assert xz_open_count == 1, f"Expected single .tar.xz decompression pass, got {xz_open_count}"

    wy_pqs = list((stage_wy / "silver" / "v1" / "cvr_canonical").glob("arch_cvr_*.parquet"))
    assert len(wy_pqs) == 1
    df_wy = pd.read_parquet(wy_pqs[0])
    # Joe Biden rank 1 appeared in BOTH 04/ballots.json (2) and 05/ballots.json (1) -> 1 summed row!
    biden_r1 = df_wy.loc[
        (df_wy["contest_name"] == "2020 Wyoming Democratic Caucus | rcv_rank_1")
        & (df_wy["selection_name"] == "Joe Biden")
    ]
    assert len(biden_r1) == 1
    assert int(biden_r1["votes"].iloc[0]) == 3
    # No duplicate non-vote canonical keys anywhere.
    assert not df_wy.duplicated(subset=list(CVR_CANONICAL_COLUMNS[:-1])).any()
    # Both WY JSON ballots (8 ranked marks) and PrefLib .toi member (2 votes) are preserved!
    assert "wy_rcv_ballots_json" in set(df_wy["vendor_format"])
    assert "preflib_rcv" in set(df_wy["vendor_format"])

    # 2. Negative control: non-WY archive me/rcv_report_ME_2022.tar.xz containing ballots.json
    #    MUST NEVER be mislabeled as "2020 Wyoming Democratic Caucus" / "WY" / "2020_dem_primary"!
    me_key = "raw/fetched-tier-bc/me/rcv_report_ME_2022.tar.xz"
    me_tar = tmp_path / "rcv_report_ME_2022.tar.xz"
    me_toi = (
        "# TITLE: Maine CD-2 2022\n"
        "# ALTERNATIVE NAME 1: Jared Golden\n"
        "# ALTERNATIVE NAME 2: Bruce Poliquin\n"
        "5: 1, 2\n"
        "3: 2, 1\n"
    ).encode("utf-8")
    with tarfile.open(me_tar, "w:xz") as tf:
        for mname, data in (("01/ballots.json", b04), ("me_cd2.toi", me_toi)):
            ti = tarfile.TarInfo(name=mname)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    me_bytes = me_tar.read_bytes()

    wy_df_neg, ad_neg, has_other_neg = _extract_wy_dem_ballots_from_tar(
        me_tar,
        source_r2_key=me_key,
        source_sha256=_sha(me_bytes),
        source_trust="unverified_third_party_mirror",
    )
    assert wy_df_neg.empty and ad_neg == 0 and has_other_neg is True

    xz_open_count = 0
    stage_me = tmp_path / "stage_me"
    cat_me = run_archive_normalization(
        [
            {
                "r2_key": me_key,
                "sha256": _sha(me_bytes),
                "source_group": "cvr_rcv_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "unmapped",
                "declared_ext": ".xz",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(me_bytes),
            }
        ],
        client=_MemR2Client({me_key: me_bytes}),  # type: ignore[arg-type]
        stage_dir=stage_me,
        kinds=("xz",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
    )
    assert cat_me["summary"]["archives_processed"] == 1
    assert xz_open_count == 1
    me_pqs = list((stage_me / "silver" / "v1" / "cvr_canonical").glob("arch_cvr_*.parquet"))
    assert len(me_pqs) == 1
    df_me = pd.read_parquet(me_pqs[0])
    assert "wy_rcv_ballots_json" not in set(df_me["vendor_format"])
    assert not any("Wyoming" in str(c) for c in df_me["contest_name"])
    assert set(df_me["jurisdiction_name"]) == {"ME"}
    assert set(df_me["election_label"]) == {"2022"}


def test_archives_big_local_post_explosion_pii_blocked(tmp_path: Path) -> None:
    """Nested PII keys revealed after Big Local explosion MUST be blocked from Ring-0 Public."""
    bl_pii_key = "raw/fetched-tier-bc/big_local_election_results/nested_pii_snapshot.zip"
    snap_pii = {
        "scraped_datetime": "2024-11-06T03:00:00Z",
        "election": {"state": "CA", "election_date": "2024-11-05", "type": "general"},
        "races": [
            {
                "race_id": "r1",
                "race_name": "Mayor",
                "candidates": [
                    {
                        "candidate_name": "Alice Smith",
                        "party": "DEM",
                        "votes": 1200,
                        "ssn": "123-45-6789",
                        "voter_id": "V99999",
                    }
                ],
            }
        ],
    }
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("nested_pii/data/ca.json", json.dumps(snap_pii))
    zip_bytes = zbuf.getvalue()

    stage_dir = tmp_path / "stage_bl_pii"
    cat = run_archive_normalization(
        [
            {
                "r2_key": bl_pii_key,
                "sha256": _sha(zip_bytes),
                "source_group": "big_local_election_results",
                "source_trust": "civic_or_academic_reference",
                "route": "unmapped",
                "declared_ext": ".zip",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(zip_bytes),
            }
        ],
        client=_MemR2Client({bl_pii_key: zip_bytes}),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("zip",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
    )
    assert cat["summary"]["archives_processed"] == 0
    assert cat["summary"]["archives_skipped"] == 1
    assert list((stage_dir / "silver" / "v1" / "tabular").glob("*.parquet")) == []


def test_json_rescues_main_admits_quarantine_remap_routes_and_joins_multi_remaps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main() admits quarantine_remap_* routes, blocks empty_or_corrupt, and joins >1 remaps."""
    import r2_silver_intake.cli.normalize_r2_json_and_rescues as njsr

    monkeypatch.setattr(njsr, "MIN_WAVE4C_FREE_DISK_GIB", 0.01)

    wy_remap_key = "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz"
    wy_remap_raw = gzip.compress(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"OBJECTID": 1, "DISTRICT": "Braham ISD 314"},
                        "geometry": {"type": "Point", "coordinates": [-93.17, 45.73]},
                    }
                ],
            }
        ).encode("utf-8")
    )

    cat_pq = tmp_path / "schema_catalog.parquet"
    pd.DataFrame(
        [
            {
                "r2_key": wy_remap_key,
                "sha256": _sha(wy_remap_raw),
                "source_group": "tier4_serp_wy",
                "route": "quarantine_remap_state",
                "vendor_hint": "",
                "detected_format": "geojson",
                "license_class": "open_public_gov",
                "source_trust": "official_or_primary",
                "quarantine_reason": "MISLABELED_STATE_IN_FILENAME",
                "stored_bytes": len(wy_remap_raw),
            }
        ]
    ).to_parquet(cat_pq, index=False)

    mock_client = _MemR2Client({wy_remap_key: wy_remap_raw})
    monkeypatch.setattr(njsr, "load_r2_token", lambda env_file=None: "test-token")
    monkeypatch.setattr(njsr, "R2Client", lambda **kwargs: mock_client)

    stage_dir = tmp_path / "stage_qremap"
    rc = json_rescues_main(
        [
            "--schema-catalog",
            str(cat_pq),
            "--stage-dir",
            str(stage_dir),
            "--phases",
            "a",
            "--keep-local",
        ]
    )
    assert rc == 0
    gis_pqs = list((stage_dir / "silver" / "v1" / "geojson").glob("json_gis_*.parquet"))
    assert len(gis_pqs) == 1
    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit

    # empty_or_corrupt stays hard-blocked even when a remap directive exists!
    ok_corrupt, reason_corrupt, _ = njsr._check_phase_a_admissible(
        {
            "r2_key": wy_remap_key,
            "route": "quarantine_remap_state",
            "license_class": "open_public_gov",
            "quarantine_reason": "EMPTY_OR_CORRUPT",
        },
        extra_quarantine={},
    )
    assert ok_corrupt is False
    assert "empty_or_corrupt" in reason_corrupt.lower()

    # Multi-remap cluster metadata parity: >1 remapped input joins ALL keys & reasons!
    rd1 = RemapDirective(
        r2_key="raw/a/file1.json",
        remap_state="MN",
        reason="remap one",
        remapped_from_r2_key="raw/a/file1.json",
    )
    rd2 = RemapDirective(
        r2_key="raw/b/file2.json",
        remap_state="TX",
        reason="remap two",
        remapped_from_r2_key="raw/b/file2.json",
    )
    joined = _collect_remap_extra_meta([rd2, rd1])
    assert joined["remapped_from_r2_key"] == "raw/a/file1.json; raw/b/file2.json"
    assert joined["remap_reason"] == "raw/a/file1.json: remap one; raw/b/file2.json: remap two"
    assert len(joined["remapped_inputs"]) == 2


def test_archives_tar_xz_s1_remap_mislabel_admitted_and_corrupt_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S1-remapped .tar.xz admits MISLABELED_STATE and blocks EMPTY_OR_CORRUPT."""
    import r2_silver_intake.cli.normalize_r2_archives as nra
    import r2_silver_intake.intake.adapters.cvr_canonical as cvr_mod

    tar_key = "raw/fetched-tier-bc/me/rcv_report_ME_2022_remap.tar.xz"
    rd = RemapDirective(
        r2_key=tar_key,
        remap_state="AK",
        remap_county="Statewide",
        remap_cycle="2022G",
        remap_route="cvr_canonical",
        reason="synthetic S1 remap test for tar.xz",
        remapped_from_r2_key=tar_key,
    )
    orig_nra_lookup = nra.lookup_mirror_quarantine_or_remap
    orig_cvr_lookup = cvr_mod.lookup_mirror_quarantine_or_remap

    def _patched_nra(k: str) -> Any:
        if k == tar_key:
            return (None, rd)
        return orig_nra_lookup(k)

    def _patched_cvr(k: str) -> Any:
        if k == tar_key:
            return (None, rd)
        return orig_cvr_lookup(k)

    monkeypatch.setattr(nra, "lookup_mirror_quarantine_or_remap", _patched_nra)
    monkeypatch.setattr(cvr_mod, "lookup_mirror_quarantine_or_remap", _patched_cvr)

    toi_bytes = (
        "# TITLE: Senate Race\n# ALTERNATIVE NAME 1: Alice\n# ALTERNATIVE NAME 2: Bob\n3: 1, 2\n"
    ).encode("utf-8")
    tar_path = tmp_path / "rcv_report_ME_2022_remap.tar.xz"
    with tarfile.open(tar_path, "w:xz") as tf:
        ti = tarfile.TarInfo(name="race.toi")
        ti.size = len(toi_bytes)
        tf.addfile(ti, io.BytesIO(toi_bytes))
    tar_bytes = tar_path.read_bytes()

    row_mislabel = {
        "r2_key": tar_key,
        "sha256": _sha(tar_bytes),
        "source_group": "cvr_rcv_mirror",
        "source_trust": "unverified_third_party_mirror",
        "route": "quarantine_remap_state",
        "declared_ext": ".xz",
        "license_class": "open_academic_civic",
        "quarantine_reason": "MISLABELED_STATE",
        "stored_bytes": len(tar_bytes),
    }

    stage_ok = tmp_path / "stage_tar_ok"
    cat_ok = run_archive_normalization(
        [row_mislabel],
        client=_MemR2Client({tar_key: tar_bytes}),  # type: ignore[arg-type]
        stage_dir=stage_ok,
        kinds=("xz",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
        extra_quarantine={tar_key: "MISLABELED_STATE"},
    )
    assert cat_ok["summary"]["archives_processed"] == 1
    pqs = list((stage_ok / "silver" / "v1" / "cvr_canonical").glob("arch_cvr_*.parquet"))
    assert len(pqs) == 1
    df_tar = pd.read_parquet(pqs[0])
    assert set(df_tar["jurisdiction_name"]) == {"Statewide, AK"}
    assert set(df_tar["election_label"]) == {"2022G"}

    stage_bad = tmp_path / "stage_tar_bad"
    cat_bad = run_archive_normalization(
        [row_mislabel],
        client=_MemR2Client({tar_key: tar_bytes}),  # type: ignore[arg-type]
        stage_dir=stage_bad,
        kinds=("xz",),
        workers=1,
        upload=False,
        keep_local=True,
        min_free_gib=0.01,
        extra_quarantine={tar_key: "EMPTY_OR_CORRUPT"},
    )
    assert cat_bad["summary"]["archives_processed"] == 0
    assert cat_bad["summary"]["archives_skipped"] == 1
    assert list((stage_bad / "silver" / "v1" / "cvr_canonical").glob("*.parquet")) == []


def test_ff_final_d_archive_admissibility_and_quarantine_hard_tokens() -> None:
    """S1 remaps on archives must block ENCRYPTED_ARCHIVE, DUPLICATE_*, NON_CVR_*, and compounds."""
    from r2_silver_intake.cli.normalize_r2_archives import _effective_cvr_quarantine_args

    sauk_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip"
    _, sauk_remap = lookup_mirror_quarantine_or_remap(sauk_key)
    assert sauk_remap is not None

    base_row: dict[str, Any] = {
        "r2_key": sauk_key,
        "route": "quarantine_mislabel",
        "license_class": "open_academic_civic",
        "quarantine_reason": "MISLABELED_STATE",
        "stored_bytes": 1024,
    }

    ok_mis, reason_mis = is_archive_row_admissible(
        dict(base_row), extra_quarantine={sauk_key: "MISLABELED_STATE"}, max_bytes=0
    )
    assert ok_mis is True and reason_mis == ""

    for hard_val in (
        "ENCRYPTED_ARCHIVE",
        "DUPLICATE_MIRROR_CVR",
        "NON_CVR_SUMMARY",
        "MISLABELED_STATE;ENCRYPTED_ARCHIVE",
    ):
        ok_q, reason_q = is_archive_row_admissible(
            {**base_row, "quarantine_reason": hard_val},
            extra_quarantine={},
            max_bytes=0,
        )
        assert ok_q is False and reason_q == hard_val

        ok_eq, reason_eq = is_archive_row_admissible(
            {**base_row, "quarantine_reason": ""},
            extra_quarantine={sauk_key: hard_val},
            max_bytes=0,
        )
        assert ok_eq is False and reason_eq == hard_val

    eff_q, eff_eq = _effective_cvr_quarantine_args(
        sauk_key,
        {"quarantine_reason": "MISLABELED_STATE;ENCRYPTED_ARCHIVE"},
        {sauk_key: "MISLABELED_STATE;ENCRYPTED_ARCHIVE"},
        sauk_remap,
    )
    assert eff_q == "MISLABELED_STATE;ENCRYPTED_ARCHIVE"
    assert eff_eq[sauk_key] == "MISLABELED_STATE;ENCRYPTED_ARCHIVE"
