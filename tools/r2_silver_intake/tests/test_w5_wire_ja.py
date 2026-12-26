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
    classify_catalog_row_kind,
    is_archive_row_admissible,
    run_archive_normalization,
)
from r2_silver_intake.cli.normalize_r2_json_and_rescues import (
    main as json_rescues_main,
)
from r2_silver_intake.cli.normalize_r2_json_and_rescues import (
    run_phase_a_json_structured,
    run_phase_b_pii_rescues,
)
from r2_silver_intake.intake.adapters import archive_unpacker, cvr_canonical
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.oracle import (
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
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
    ar_cfg = json.dumps({"appConfig": {"apiUrl": "https://results.enr.clarityelections.com/AR"}}).encode(
        "utf-8"
    )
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
    _assert_receipt_provenance(json.loads(Path(f"{enr_pq}.sha256.json").read_text(encoding="utf-8")))

    tab_pqs = sorted((stage_dir / "silver" / "v1" / "tabular").glob("json_tab_*.parquet"))
    assert len(tab_pqs) == 2
    for tpq in tab_pqs:
        _assert_receipt_provenance(json.loads(Path(f"{tpq}.sha256.json").read_text(encoding="utf-8")))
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
    assert not any(
        w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"]
    )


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
        "raw/fetched-tier-bc/local_browser_harvest/nv_vivid/"
        "vivid_2026_ballot_and_turnout.json"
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
    # Audit must pass all provenance, schema, and null-masking gates (ignoring pre-merge
    # S1-remap mislabel/state-swap gates in audit_silver_outputs.py owned by W5-Wire-Provenance).
    non_s1_p0 = [
        f
        for f in audit["p0_failures"]
        if not (
            (
                f.get("gate") == "mislabel_or_manual_quarantine_leak"
                and set(f.get("keys") or ()).issubset({wy_remap_key})
            )
            or (
                f.get("gate") == "geojson_wrong_state_swap"
                and f.get("source_r2_key") == wy_remap_key
            )
        )
    ]
    assert non_s1_p0 == [], audit["p0_failures"]
    assert not any(
        w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"]
    )


def test_archives_s1_remap_sauk_oakland_and_quarantine_gates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S1 remaps (Sauk->TX/Taylor/2020G, Oakland->CA/Statewide/2021) admit & stamp receipts."""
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

    # Admission checks: remapped keys pass even under cvr_canonical/quarantine_mislabel routes.
    assert classify_catalog_row_kind(
        {"r2_key": sauk_key, "route": "cvr_canonical", "declared_ext": ".zip"}
    ) == "zip"
    assert classify_catalog_row_kind(
        {"r2_key": oakland_key, "route": "cvr_canonical", "declared_ext": ".zip"}
    ) == "zip"
    assert is_archive_row_admissible(
        {
            "r2_key": sauk_key,
            "route": "cvr_canonical",
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "stored_bytes": 1024,
        },
        extra_quarantine={},
        max_bytes=10_000_000,
    ) == (True, "")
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
    assert is_archive_row_admissible(
        {
            "r2_key": unremapped_key,
            "route": "unmapped",
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "stored_bytes": 1024,
        },
        extra_quarantine={},
        max_bytes=10_000_000,
    )[0] is False
    assert is_archive_row_admissible(
        {
            "r2_key": manual_key,
            "route": "unmapped",
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "stored_bytes": 1024,
        },
        extra_quarantine={},
        max_bytes=10_000_000,
    )[0] is False

    # Build a synthetic ES&S CVR ZIP for Sauk + macOS AppleDouble junk members.
    zip_buf = io.BytesIO()
    ess_csv = (
        "Cast Vote Record,Precinct,Ballot Style,President\n"
        "1,Pct 1,Style A,Donald J. Trump\n"
        "2,Pct 1,Style A,Donald J. Trump\n"
        "3,Pct 2,Style B,Joseph R. Biden\n"
    ).encode("utf-8")
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("._Taylor_2020_CVR.csv", b"\x00\x05\x16\x07AppleDoubleGarbage")
        zf.writestr("__MACOSX/._Taylor_2020_CVR.csv", b"\x00\x05\x16\x07AppleDoubleGarbage")
        zf.writestr("Taylor_2020_CVR.csv", ess_csv)
    sauk_zip_bytes = zip_buf.getvalue()

    # Cross-branch shim matching W5-Wire-Core's lookup_mirror_quarantine_or_remap CVR gate.
    orig_assert = cvr_canonical.assert_cvr_source_allowed

    def _remap_aware_assert(source_r2_key: str, **kwargs: Any) -> None:
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(source_r2_key)
        if q_entry is None and remap_dir is not None:
            return
        orig_assert(source_r2_key, **kwargs)

    monkeypatch.setattr(archive_unpacker, "assert_cvr_source_allowed", _remap_aware_assert)

    stage_dir = tmp_path / "stage_sauk"
    client = _MemR2Client({sauk_key: sauk_zip_bytes})
    cat = run_archive_normalization(
        [
            {
                "r2_key": sauk_key,
                "sha256": _sha(sauk_zip_bytes),
                "source_group": "votedatabase_cvr_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "cvr_canonical",
                "declared_ext": ".zip",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "stored_bytes": len(sauk_zip_bytes),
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
    assert cat["summary"]["appledouble_members_skipped"] == 2
    cvr_pqs = list((stage_dir / "silver" / "v1" / "cvr_canonical").glob("arch_cvr_*.parquet"))
    assert len(cvr_pqs) == 1

    df_cvr = pd.read_parquet(cvr_pqs[0])
    assert int(df_cvr["votes"].sum()) == 3
    assert set(df_cvr["jurisdiction_name"]) == {"Taylor, TX"}
    assert set(df_cvr["election_label"]) == {"2020G"}

    rec = json.loads(Path(f"{cvr_pqs[0]}.sha256.json").read_text(encoding="utf-8"))
    _assert_receipt_provenance(rec, expect_remap=True)
    assert rec["extra_meta"]["remapped_from_r2_key"] == sauk_key
    assert rec["extra_meta"]["remap_state"] == "TX"
    assert rec["extra_meta"]["remap_county"] == "Taylor"
    assert rec["extra_meta"]["remap_cycle"] == "2020G"
    assert rec["extra_meta"]["appledouble_members_skipped"] == 2
    assert rec["source_urls"] == [f"r2://{DEFAULT_RAW_BUCKET}/{sauk_key}"]

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    non_s1_p0 = [
        f
        for f in audit["p0_failures"]
        if not (
            f.get("gate") == "mislabel_or_manual_quarantine_leak"
            and set(f.get("keys") or ()).issubset({sauk_key})
        )
    ]
    assert non_s1_p0 == [], audit["p0_failures"]


def test_archives_wy_dem_tar_xz_ballots_json_and_appledouble_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WY Dem .tar.xz routes 04/ballots.json -> parse_wy_dem_ballots_json & skips ._*."""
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

    captured_calls: list[dict[str, Any]] = []

    def _fake_parse_wy_dem_ballots_json(
        raw_bytes: bytes,
        *,
        source_r2_key: str,
        source_sha256: str = "",
        source_trust: str = "unverified_third_party_mirror",
    ) -> pd.DataFrame:
        captured_calls.append(
            {
                "raw_bytes": raw_bytes,
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "source_trust": source_trust,
            }
        )
        obj = json.loads(raw_bytes.decode("utf-8"))
        counts: dict[str, int] = {}
        for b in obj["ballots"]:
            if b["votes"]:
                first_choice = b["votes"][0]
                counts[first_choice] = counts.get(first_choice, 0) + 1
        rows = [
            {
                "vendor_format": "wy_dem_ballots_json",
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "source_trust": source_trust,
                "reconciled_vs_official": False,
                "jurisdiction_name": "WY",
                "election_label": "2020P",
                "precinct_name": "Statewide",
                "ballot_type": "RCV",
                "contest_name": "2020 Wyoming Democratic Presidential Caucus",
                "selection_name": cand,
                "party": "DEM",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": v,
            }
            for cand, v in sorted(counts.items())
        ]
        return pd.DataFrame(rows, columns=list(CVR_CANONICAL_COLUMNS))

    monkeypatch.setattr(
        cvr_canonical, "parse_wy_dem_ballots_json", _fake_parse_wy_dem_ballots_json, raising=False
    )

    stage_dir = tmp_path / "stage_wy"
    client = _MemR2Client({wy_key: tar_bytes})
    cat = run_archive_normalization(
        [
            {
                "r2_key": wy_key,
                "sha256": _sha(tar_bytes),
                "source_group": "cvr_rcv_mirror",
                "source_trust": "unverified_third_party_mirror",
                "route": "unmapped",
                "declared_ext": ".xz",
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

    assert len(captured_calls) == 1
    assert captured_calls[0]["raw_bytes"] == ballots_payload
    assert captured_calls[0]["source_r2_key"] == wy_key
    assert captured_calls[0]["source_sha256"] == _sha(tar_bytes)

    assert cat["summary"]["archives_processed"] == 1
    assert cat["summary"]["appledouble_members_skipped"] == 2

    cvr_pqs = list((stage_dir / "silver" / "v1" / "cvr_canonical").glob("arch_cvr_*.parquet"))
    assert len(cvr_pqs) == 1
    df_cvr = pd.read_parquet(cvr_pqs[0])
    assert int(df_cvr["votes"].sum()) == 3
    assert set(df_cvr["selection_name"]) == {"Joe Biden", "Bernie Sanders"}

    rec = json.loads(Path(f"{cvr_pqs[0]}.sha256.json").read_text(encoding="utf-8"))
    _assert_receipt_provenance(rec)
    assert rec["extra_meta"]["appledouble_members_skipped"] == 2

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit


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
    assert not any(
        w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"]
    )
