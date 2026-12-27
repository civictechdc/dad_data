"""Offline canary conservation, visibility matrix, P0 gate, override, and replay_diff tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ddk.table_compare import CodedError, DocumentError, Tolerance, table_sha256
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.audit_silver_outputs import build_parser as build_audit_parser
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION, receipt_path_for
from r2_silver_intake.intake import replay_diff
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_ARROW_SCHEMA
from r2_silver_intake.intake.adapters.enr import ELECTION_RESULTS_ARROW_SCHEMA
from r2_silver_intake.intake.adapters.geojson import GEOJSON_FEATURES_ARROW_SCHEMA
from r2_silver_intake.intake.overrides import (
    IntakeOverride,
    load_intake_overrides,
    match_intake_override,
)
from r2_silver_intake.intake.replay_diff import compare_silver_tables


def _write_pq(path: Path, df: pd.DataFrame, *, schema: pa.Schema | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if schema is not None:
        table = pa.Table.from_pandas(df, schema=schema, preserve_index=False)
    else:
        table = pa.Table.from_pandas(df, preserve_index=False)
    pq.write_table(table, path)
    return path


def _write_receipt(pq_path: Path, payload: dict[str, Any]) -> Path:
    rp = receipt_path_for(pq_path)
    rp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return rp


def _public_receipt(pq_path: Path, *, conservation: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "receipt_version": "silver_receipt.v2",
        "visibility": "public",
        "artifact": pq_path.name,
        "adapter_id": "tabular",
        "parser_version": "tabular@2.0.0",
        "source_urls": [f"r2://dad-spicygov-raw/raw/public/{pq_path.stem}.csv"],
        "silver_r2_key": f"silver/v1/tabular/{pq_path.name}",
        "raw_input_sha256": "a" * 64,
        "raw_sha256": "a" * 64,
        "conservation": conservation,
    }


def _private_receipt(
    pq_path: Path,
    *,
    silver_r2_key: str | None = None,
    enclave_classification: str = ENCLAVE_CLASSIFICATION,
    conservation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "receipt_version": "silver_receipt.v2",
        "visibility": "private",
        "artifact": pq_path.name,
        "adapter_id": "private_tabular",
        "parser_version": "private_tabular@2.0.0",
        "source_urls": [f"r2://dad-spicygov-raw/raw/restricted/{pq_path.stem}.csv"],
        "enclave_classification": enclave_classification,
        "silver_r2_key": silver_r2_key or f"silver_private/v1/tabular/{pq_path.name}",
        "raw_input_sha256": "b" * 64,
        "raw_sha256": "b" * 64,
        "conservation": conservation,
    }


def _make_schema_catalog(path: Path, rows: list[dict[str, str]]) -> Path:
    df = pd.DataFrame(rows)
    return _write_pq(path, df)


def _enr_df(*, votes: int, vendor_total_votes: int) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "vendor": "clarity",
                "source_r2_key": "raw/ga/enr_2024.json",
                "source_sha256": "a" * 64,
                "source_trust": "official_or_primary",
                "election_name": "2024 General",
                "election_date": "2024-11-05",
                "state_abbr": "GA",
                "jurisdiction_name": "Fulton",
                "precinct_name": "P01",
                "contest_id": "C1",
                "contest_name": "President",
                "contest_type": "federal",
                "vote_for": 1,
                "choice_id": "CH1",
                "choice_name": "Candidate A",
                "party": "DEM",
                "vote_type": "Election Day",
                "votes": votes,
                "precincts_participating": 1,
                "precincts_reported": 1,
                "vendor_total_votes": vendor_total_votes,
                "is_virtual_precinct": False,
                "jurisdiction_level": "precinct",
                "is_summary": False,
            }
        ]
    )


def _cvr_row(
    *,
    selection_name: str = "Candidate A",
    contest_name: str = "Mayor",
    is_undervote: bool = False,
    is_overvote: bool = False,
    votes: int = 25,
    source_r2_key: str = "raw/ny/cvr_2024.csv",
    jurisdiction_name: str = "NY",
) -> dict[str, Any]:
    return {
        "vendor_format": "dominion",
        "source_r2_key": source_r2_key,
        "source_sha256": "a" * 64,
        "source_trust": "official_or_primary",
        "reconciled_vs_official": False,
        "jurisdiction_name": jurisdiction_name,
        "election_label": "2024",
        "precinct_name": "P01",
        "ballot_type": "All",
        "contest_name": contest_name,
        "selection_name": selection_name,
        "party": "",
        "is_overvote": is_overvote,
        "is_undervote": is_undervote,
        "is_writein": False,
        "votes": votes,
    }


def _geo_row(
    *,
    lon_min: float | None = -77.5,
    lat_min: float | None = 37.5,
    lon_max: float | None = -77.4,
    lat_max: float | None = 37.6,
    geometry_type: str = "Polygon",
    coords_valid: bool = True,
    source_r2_key: str = "raw/va/districts.geojson",
    feature_index: int = 0,
) -> dict[str, Any]:
    return {
        "source_r2_key": source_r2_key,
        "source_sha256": "a" * 64,
        "feature_index": feature_index,
        "feature_id": f"f{feature_index}",
        "geometry_type": geometry_type,
        "lon_min": lon_min,
        "lat_min": lat_min,
        "lon_max": lon_max,
        "lat_max": lat_max,
        "centroid_lon": None if lon_min is None or lon_max is None else (lon_min + lon_max) / 2,
        "centroid_lat": None if lat_min is None or lat_max is None else (lat_min + lat_max) / 2,
        "coords_valid": coords_valid,
        "properties_json": "{}",
        "geometry_json": "{}",
    }


def _gates(receipt: dict[str, Any], *, bucket: str = "p0_failures") -> set[str]:
    return {str(item.get("gate")) for item in receipt[bucket]}


# ---------------------------------------------------------------------------
# 1. Visibility Matrix & CLI parser tests
# ---------------------------------------------------------------------------


def test_audit_cli_exposes_visibility_and_require_receipts() -> None:
    parser = build_audit_parser()
    args = parser.parse_args(
        [
            "--silver-root",
            "silver/v1",
            "--out",
            "out.json",
            "--visibility",
            "private",
            "--require-receipts",
        ]
    )
    assert args.visibility == "private"
    assert args.require_receipts is True
    assert args.require_documented_provenance is True
    default_args = parser.parse_args(["--silver-root", "silver/v1", "--out", "out.json"])
    assert default_args.visibility == "public"
    assert default_args.require_receipts is False
    assert default_args.require_documented_provenance is True
    opt_out = parser.parse_args(
        ["--silver-root", "silver/v1", "--out", "out.json", "--no-require-documented-provenance"]
    )
    assert opt_out.require_documented_provenance is False
    explicit_on = parser.parse_args(
        ["--silver-root", "silver/v1", "--out", "out.json", "--require-documented-provenance"]
    )
    assert explicit_on.require_documented_provenance is True


def test_default_documented_provenance_gate_covers_public_private_derived_and_cluster_index(
    tmp_path: Path,
) -> None:
    # 1. Public receipt missing source_urls fails closed by default.
    pub_root = tmp_path / "pub"
    pub_pq = _write_pq(
        pub_root / "tabular" / "no_url.parquet",
        pd.DataFrame([{"source_r2_key": "raw/public/a.csv", "county": "Wake", "votes": "10"}]),
    )
    bad_pub = _public_receipt(pub_pq)
    bad_pub["source_urls"] = []
    _write_receipt(pub_pq, bad_pub)
    pub_res = audit_silver_directory(pub_root, visibility="public", require_receipts=True)
    assert pub_res["verdict"] == "FAIL"
    assert "receipt_missing_documented_provenance" in _gates(pub_res)

    # Opt-out flag still bypasses provenance gate cleanly when explicitly requested.
    pub_opt_out = audit_silver_directory(
        pub_root,
        visibility="public",
        require_receipts=True,
        require_documented_provenance=False,
    )
    assert pub_opt_out["verdict"] == "PASS", pub_opt_out["p0_failures"]

    # 2. Private receipt missing adapter_id fails closed by default.
    priv_root = tmp_path / "priv"
    priv_pq = _write_pq(
        priv_root / "tabular" / "vr.parquet",
        pd.DataFrame([{"source_r2_key": "raw/restricted/vr.csv", "voter_id": "V1"}]),
    )
    bad_priv = _private_receipt(priv_pq)
    bad_priv["adapter_id"] = ""
    _write_receipt(priv_pq, bad_priv)
    priv_res = audit_silver_directory(priv_root, visibility="private", require_receipts=True)
    assert priv_res["verdict"] == "FAIL"
    assert "receipt_missing_documented_provenance" in _gates(priv_res)

    # 3. Derived receipt with top-level derived_from + source_urls passes Gate 2 by default.
    der_root = tmp_path / "der"
    der_pq = _write_pq(
        der_root / "derived" / "agg.parquet",
        pd.DataFrame([{"state": "GA", "ballots_cast": 25}]),
    )
    _write_receipt(
        der_pq,
        {
            "receipt_version": "silver_receipt.v2",
            "visibility": "public",
            "artifact": der_pq.name,
            "silver_r2_key": f"silver/v1/derived/{der_pq.name}",
            "adapter_id": "derived_builder",
            "parser_version": "derived@1.0.0",
            "source_urls": ["r2://dad-spicygov-raw/raw/ga/eavs_2024.csv"],
            "derived_from": ["silver/v1/tabular/ga_eavs.parquet"],
            "asserted": False,
            "disclosure_control": {
                "k_min": 11,
                "rule_registry": "derived_rules@1.0.0",
                "suppressed_record_share": 0.0,
            },
        },
    )
    der_res = audit_silver_directory(der_root, visibility="public", require_receipts=True)
    assert der_res["verdict"] == "PASS", der_res["p0_failures"]

    # 4. Cluster index with manifests/schema_catalog.parquet passes; missing provenance fails.
    idx_root = tmp_path / "idx"
    idx_pq = _write_pq(
        idx_root / "tabular" / "_tabular_cluster_index.parquet",
        pd.DataFrame([{"cluster_id": "c1", "rows": 10}]),
    )
    _write_receipt(
        idx_pq,
        {
            "receipt_version": "silver_receipt.v2",
            "visibility": "public",
            "artifact": idx_pq.name,
            "silver_r2_key": "silver/v1/tabular/_tabular_cluster_index.parquet",
            "adapter_id": "tabular_index",
            "parser_version": "tabular_index@2.0.0",
            "source_urls": ["r2://dad-spicygov-raw/manifests/schema_catalog.parquet"],
        },
    )
    idx_ok = audit_silver_directory(idx_root, visibility="public", require_receipts=True)
    assert idx_ok["verdict"] == "PASS", idx_ok["p0_failures"]

    _write_receipt(
        idx_pq,
        {
            "receipt_version": "silver_receipt.v2",
            "visibility": "public",
            "artifact": idx_pq.name,
            "silver_r2_key": "silver/v1/tabular/_tabular_cluster_index.parquet",
            "adapter_id": "tabular_index",
            "parser_version": "tabular_index@2.0.0",
            "source_urls": [],
        },
    )
    idx_bad = audit_silver_directory(idx_root, visibility="public", require_receipts=True)
    assert idx_bad["verdict"] == "FAIL"
    assert "receipt_missing_documented_provenance" in _gates(idx_bad)


def test_public_visibility_blocks_restricted_and_enclave_receipts(tmp_path: Path) -> None:
    root = tmp_path / "silver" / "v1"
    sc_path = _make_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": "raw/restricted/voter_file.csv",
                "license_class": "private_browser_or_terms_restricted",
                "declared_ext": ".csv",
                "detected_format": "csv",
            }
        ],
    )
    pq_file = _write_pq(
        root / "tabular" / "clean.parquet",
        pd.DataFrame(
            [{"source_r2_key": "raw/public/turnout.csv", "county": "Wake", "turnout": "100"}]
        ),
    )
    _write_receipt(pq_file, _public_receipt(pq_file))
    ok = audit_silver_directory(
        root, schema_catalog_path=sc_path, visibility="public", require_receipts=True
    )
    assert ok["verdict"] == "PASS"
    assert ok["visibility"] == "public"

    # Missing receipt fails when require_receipts=True.
    receipt_path_for(pq_file).unlink()
    miss = audit_silver_directory(
        root, schema_catalog_path=sc_path, visibility="public", require_receipts=True
    )
    assert miss["verdict"] == "FAIL"
    assert "missing_parquet_receipt" in _gates(miss)

    # Restricted source key + enclave receipt both P0-fail in public mode.
    bad_pq = _write_pq(
        root / "tabular" / "leaked.parquet",
        pd.DataFrame(
            [{"source_r2_key": "raw/restricted/voter_file.csv", "county": "Wake", "turnout": "10"}]
        ),
    )
    _write_receipt(pq_file, _public_receipt(pq_file))
    _write_receipt(bad_pq, _private_receipt(bad_pq))
    bad = audit_silver_directory(root, schema_catalog_path=sc_path, visibility="public")
    assert bad["verdict"] == "FAIL"
    assert {"private_restricted_license_leak", "private_enclave_leak_in_public"}.issubset(
        _gates(bad)
    )


def test_private_visibility_allows_voter_rolls_but_enforces_enclave_and_cvr_ballot_ids(
    tmp_path: Path,
) -> None:
    root = tmp_path / "silver_private" / "v1"
    sc_path = _make_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": "raw/restricted/nc_voter_roll.csv",
                "license_class": "private_browser_or_terms_restricted",
                "declared_ext": ".csv",
                "detected_format": "csv",
            }
        ],
    )
    audit_json = tmp_path / "mirror_audit.json"
    audit_json.write_text(
        json.dumps(
            {
                "flagged_findings": [
                    {
                        "r2_key": "raw/restricted/nc_voter_roll.csv",
                        "verdict": "PII_REVIEW_REQUIRED",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    vr = _write_pq(
        root / "tabular" / "voter_roll.parquet",
        pd.DataFrame(
            [
                {
                    "source_r2_key": "raw/restricted/nc_voter_roll.csv",
                    "voter_id": "V123",
                    "first_name": "Jane",
                    "last_name": "Doe",
                    "note": "123-45-6789",
                }
            ]
        ),
    )
    _write_receipt(vr, _private_receipt(vr))
    res = audit_silver_directory(
        root,
        schema_catalog_path=sc_path,
        audit_json_path=audit_json,
        visibility="private",
    )
    assert res["verdict"] == "PASS", res["p0_failures"]

    # Missing enclave classification -> P0 fail.
    _write_receipt(vr, _private_receipt(vr, enclave_classification=""))
    no_cls = audit_silver_directory(root, visibility="private")
    assert "missing_private_enclave_stamp" in _gates(no_cls)

    # Public silver/v1/ path leak inside private receipt -> P0 fail.
    _write_receipt(vr, _private_receipt(vr, silver_r2_key="silver/v1/tabular/voter_roll.parquet"))
    leak = audit_silver_directory(root, visibility="private")
    assert "public_prefix_leak_in_private" in _gates(leak)

    # Missing receipt entirely -> P0 fail.
    receipt_path_for(vr).unlink()
    no_rcp = audit_silver_directory(root, visibility="private")
    assert "missing_private_enclave_stamp" in _gates(no_rcp)

    # Restore valid voter-roll receipt; CVR ballot-ID leak must STILL fail P0 in private mode.
    _write_receipt(vr, _private_receipt(vr))
    bad_cvr = _write_pq(
        root / "cvr_canonical" / "ballot_leak.parquet",
        pd.DataFrame(
            [
                {
                    **_cvr_row(),
                    "cvr_number": "999",
                }
            ]
        ),
    )
    _write_receipt(
        bad_cvr,
        _private_receipt(bad_cvr, silver_r2_key="silver_private/v1/cvr_canonical/b.parquet"),
    )
    cvr_res = audit_silver_directory(root, visibility="private")
    assert cvr_res["verdict"] == "FAIL"
    assert "cvr_ballot_level_column_leak" in _gates(cvr_res)

    # Also verify private mode STILL blocks MISLABELED_STATE audit verdicts.
    audit_json.write_text(
        json.dumps(
            {
                "adjudicated_critical_findings": [
                    {
                        "r2_key": "raw/restricted/nc_voter_roll.csv",
                        "adjudicated_verdict": "MISLABELED_STATE",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    mis_res = audit_silver_directory(root, audit_json_path=audit_json, visibility="private")
    assert "mislabel_or_manual_quarantine_leak" in _gates(mis_res)


# ---------------------------------------------------------------------------
# 2. All 8 P0 Gate Upgrades (+ Consultation 1 B6 refinement)
# ---------------------------------------------------------------------------


def test_geojson_coords_and_sparse_null_geometry_refinement(tmp_path: Path) -> None:
    # (a) va_districts-style sparse valid null-geometry rows (~0.1% <= 5%) -> PASS!
    sparse_rows = [_geo_row(feature_index=i) for i in range(998)]
    sparse_rows.append(
        _geo_row(
            lon_min=None,
            lat_min=None,
            lon_max=None,
            lat_max=None,
            geometry_type="",
            coords_valid=False,
            feature_index=999,
        )
    )
    root_ok = tmp_path / "ok"
    _write_pq(
        root_ok / "geojson" / "va_districts.parquet",
        pd.DataFrame(sparse_rows),
        schema=GEOJSON_FEATURES_ARROW_SCHEMA,
    )
    ok = audit_silver_directory(root_ok)
    assert ok["verdict"] == "PASS", ok["p0_failures"]

    # (b) Non-empty geometry with coords_valid=False -> P0 FAIL geojson_invalid_coords!
    root_inv = tmp_path / "inv"
    _write_pq(
        root_inv / "geojson" / "bad_geom.parquet",
        pd.DataFrame([_geo_row(coords_valid=False, geometry_type="Polygon")]),
        schema=GEOJSON_FEATURES_ARROW_SCHEMA,
    )
    inv = audit_silver_directory(root_inv)
    assert inv["verdict"] == "FAIL"
    assert "geojson_invalid_coords" in _gates(inv)

    # (c) >5% null-geometry rows -> P0 FAIL geojson_excessive_null_geometries!
    root_null = tmp_path / "excessive_null"
    null_rows = [_geo_row(feature_index=i) for i in range(90)]
    for j in range(10):
        null_rows.append(
            _geo_row(
                lon_min=None,
                lat_min=None,
                lon_max=None,
                lat_max=None,
                geometry_type="",
                coords_valid=False,
                feature_index=90 + j,
            )
        )
    _write_pq(
        root_null / "geojson" / "too_many_nulls.parquet",
        pd.DataFrame(null_rows),
        schema=GEOJSON_FEATURES_ARROW_SCHEMA,
    )
    too_many = audit_silver_directory(root_null)
    assert too_many["verdict"] == "FAIL"
    assert "geojson_excessive_null_geometries" in _gates(too_many)
    assert "geojson_invalid_coords" not in _gates(too_many)

    # (d) 100% null-geometry rows -> P0 FAIL geojson_excessive_null_geometries!
    root_all_null = tmp_path / "all_null"
    _write_pq(
        root_all_null / "geojson" / "all_null.parquet",
        pd.DataFrame(
            [
                _geo_row(
                    lon_min=None,
                    lat_min=None,
                    lon_max=None,
                    lat_max=None,
                    geometry_type="",
                    coords_valid=False,
                )
            ]
        ),
        schema=GEOJSON_FEATURES_ARROW_SCHEMA,
    )
    all_null = audit_silver_directory(root_all_null)
    assert "geojson_excessive_null_geometries" in _gates(all_null)


def test_geojson_two_tier_bbox_guard(tmp_path: Path) -> None:
    # zero_state_match_swap: Minnesota coords tagged under /wy/ -> P0 FAIL.
    root_swap = tmp_path / "swap"
    _write_pq(
        root_swap / "geojson" / "wy_swapped.parquet",
        pd.DataFrame(
            [
                _geo_row(
                    lon_min=-93.3,
                    lat_min=44.9,
                    lon_max=-93.2,
                    lat_max=45.0,
                    source_r2_key="raw/wy/precincts.geojson",
                )
            ]
        ),
        schema=GEOJSON_FEATURES_ARROW_SCHEMA,
    )
    swap = audit_silver_directory(root_swap)
    assert swap["verdict"] == "FAIL"
    assert "geojson_wrong_state_swap" in _gates(swap)

    # multi_state_superset: CO + 4 US states tagged under /co/ -> P1 WARN, PASS verdict.
    root_super = tmp_path / "superset"
    superset_rows = [
        _geo_row(
            lon_min=-105.0,
            lat_min=39.7,
            lon_max=-104.9,
            lat_max=39.8,
            source_r2_key="raw/co/vtds_national.geojson",
            feature_index=0,
        ),
        _geo_row(
            lon_min=-93.3,
            lat_min=44.9,
            lon_max=-93.2,
            lat_max=45.0,
            source_r2_key="raw/co/vtds_national.geojson",
            feature_index=1,
        ),
        _geo_row(
            lon_min=-122.4,
            lat_min=37.7,
            lon_max=-122.3,
            lat_max=37.8,
            source_r2_key="raw/co/vtds_national.geojson",
            feature_index=2,
        ),
        _geo_row(
            lon_min=-87.7,
            lat_min=41.8,
            lon_max=-87.6,
            lat_max=41.9,
            source_r2_key="raw/co/vtds_national.geojson",
            feature_index=3,
        ),
        _geo_row(
            lon_min=-74.0,
            lat_min=40.7,
            lon_max=-73.9,
            lat_max=40.8,
            source_r2_key="raw/co/vtds_national.geojson",
            feature_index=4,
        ),
    ]
    _write_pq(
        root_super / "geojson" / "co_superset.parquet",
        pd.DataFrame(superset_rows),
        schema=GEOJSON_FEATURES_ARROW_SCHEMA,
    )
    sup = audit_silver_directory(root_super)
    assert sup["verdict"] == "PASS", sup["p0_failures"]
    assert "geojson_multi_state_superset" in _gates(sup, bucket="p1_warnings")


def test_enr_vote_conservation_is_p0_failure(tmp_path: Path) -> None:
    root = tmp_path / "silver"
    _write_pq(
        root / "enr" / "mismatch.parquet",
        _enr_df(votes=100, vendor_total_votes=125),
        schema=ELECTION_RESULTS_ARROW_SCHEMA,
    )
    res = audit_silver_directory(root)
    assert res["verdict"] == "FAIL"
    assert "enr_vote_conservation" in _gates(res, bucket="p0_failures")
    assert "enr_vote_conservation" not in _gates(res, bucket="p1_warnings")


def test_cvr_all_undervote_collapse_p0_and_numeric_id_p1(tmp_path: Path) -> None:
    # 100% undervotes with >= 20 votes -> P0 FAIL.
    root_uv = tmp_path / "uv"
    _write_pq(
        root_uv / "cvr_canonical" / "all_uv.parquet",
        pd.DataFrame([_cvr_row(selection_name="UNDERVOTE", is_undervote=True, votes=25)]),
        schema=CVR_CANONICAL_ARROW_SCHEMA,
    )
    uv = audit_silver_directory(root_uv)
    assert uv["verdict"] == "FAIL"
    assert "cvr_all_undervote_collapse" in _gates(uv)

    # selection_name="UNDERVOTE" even with is_undervote=False -> still P0 FAIL.
    root_uv2 = tmp_path / "uv2"
    _write_pq(
        root_uv2 / "cvr_canonical" / "text_uv.parquet",
        pd.DataFrame([_cvr_row(selection_name="UNDERVOTE", is_undervote=False, votes=30)]),
        schema=CVR_CANONICAL_ARROW_SCHEMA,
    )
    uv2 = audit_silver_directory(root_uv2)
    assert "cvr_all_undervote_collapse" in _gates(uv2)

    # < 20 votes does not trip collapse guard.
    root_small = tmp_path / "small"
    _write_pq(
        root_small / "cvr_canonical" / "small_uv.parquet",
        pd.DataFrame([_cvr_row(selection_name="UNDERVOTE", is_undervote=True, votes=5)]),
        schema=CVR_CANONICAL_ARROW_SCHEMA,
    )
    assert audit_silver_directory(root_small)["verdict"] == "PASS"

    # >50% purely numeric contest/selection IDs -> P1 warning (m1!).
    root_num = tmp_path / "num_ids"
    _write_pq(
        root_num / "cvr_canonical" / "numeric_ids.parquet",
        pd.DataFrame(
            [
                _cvr_row(contest_name="101", selection_name="217492", votes=10),
                _cvr_row(contest_name="101", selection_name="217493", votes=12),
                _cvr_row(contest_name="Mayor", selection_name="Alice", votes=15),
            ]
        ),
        schema=CVR_CANONICAL_ARROW_SCHEMA,
    )
    num_res = audit_silver_directory(root_num)
    assert num_res["verdict"] == "PASS", num_res["p0_failures"]
    assert "cvr_numeric_id_names" in _gates(num_res, bucket="p1_warnings")


def test_tabular_formula_literal_json_blob_and_headerless_p0(tmp_path: Path) -> None:
    # Excel formula literal ="01001" -> P0 FAIL.
    root_fx = tmp_path / "fx"
    _write_pq(
        root_fx / "tabular" / "formulas.parquet",
        pd.DataFrame(
            {
                "source_r2_key": ["raw/x/f.csv"] * 5,
                "fips": ['="01001"', '="01003"', '="01005"', "01007", "01009"],
                "note": ["=SUM(A1:A2)", "ok", "ok", "ok", "ok"],
            }
        ),
    )
    fx = audit_silver_directory(root_fx)
    assert fx["verdict"] == "FAIL"
    assert "tabular_excel_formula_literal" in _gates(fx)

    # 1-row oversized JSON blob (>10 KiB) -> P0 FAIL.
    root_blob = tmp_path / "blob"
    big_json = json.dumps({"records": ["x" * 200 for _ in range(60)]})
    assert len(big_json.encode("utf-8")) > 10_240
    _write_pq(
        root_blob / "tabular" / "unexploded.parquet",
        pd.DataFrame([{"source_r2_key": "raw/x/big.json", "payload": big_json}]),
    )
    blob = audit_silver_directory(root_blob)
    assert blob["verdict"] == "FAIL"
    assert "tabular_oversized_json_blob_row" in _gates(blob)

    # Headerless NOAA GHCN data row promoted to column headers -> P0 FAIL.
    root_hdr = tmp_path / "hdr"
    _write_pq(
        root_hdr / "tabular" / "noaa_bad.parquet",
        pd.DataFrame(
            [
                {
                    "source_r2_key": "raw/x/ghcn_sample.csv",
                    "USW00094728": "USW00094728",
                    "20241105": "20241106",
                    "TMAX": "TMIN",
                    "185": "110",
                }
            ]
        ),
    )
    hdr = audit_silver_directory(root_hdr)
    assert hdr["verdict"] == "FAIL"
    assert "tabular_headerless_data_as_header" in _gates(hdr)

    # Valid year-indexed headers must NOT trigger headerless false positive.
    root_yr = tmp_path / "yr"
    _write_pq(
        root_yr / "tabular" / "years_ok.parquet",
        pd.DataFrame(
            [
                {
                    "source_r2_key": "raw/x/turnout.csv",
                    "County": "Wake",
                    "State": "NC",
                    "2018": "50",
                    "2020": "75",
                    "2022": "55",
                    "2024": "78",
                }
            ]
        ),
    )
    yr = audit_silver_directory(root_yr)
    assert yr["verdict"] == "PASS", yr["p0_failures"]


def test_receipt_bad_rows_and_member_conservation_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "silver"
    pq_file = _write_pq(
        root / "tabular" / "data.parquet",
        pd.DataFrame([{"source_r2_key": "raw/fl/test_allow.csv", "county": "Dade", "val": "1"}]),
    )

    # bad_rows=2 with default allowed=0 -> P0 FAIL.
    _write_receipt(
        pq_file,
        _public_receipt(
            pq_file,
            conservation={
                "bad_rows": 2,
                "archive_members_total": 4,
                "archive_members_ingested": 3,
                "archive_members_skipped": 1,
            },
        ),
    )
    bad = audit_silver_directory(root)
    assert bad["verdict"] == "FAIL"
    assert "receipt_bad_rows_exceeded" in _gates(bad)
    assert "receipt_member_conservation_mismatch" not in _gates(bad)

    # Archive member conservation mismatch -> P0 FAIL.
    _write_receipt(
        pq_file,
        _public_receipt(
            pq_file,
            conservation={
                "bad_rows": 0,
                "archive_members_total": 5,
                "archive_members_ingested": 3,
                "archive_members_skipped": 1,
            },
        ),
    )
    mm = audit_silver_directory(root)
    assert "receipt_member_conservation_mismatch" in _gates(mm)

    # Override explicitly allowing bad_rows_allowed=2 -> PASS.
    _write_receipt(
        pq_file,
        _public_receipt(
            pq_file,
            conservation={
                "bad_rows": 2,
                "archive_members_total": 4,
                "archive_members_ingested": 4,
                "archive_members_skipped": 0,
            },
        ),
    )
    monkeypatch.setattr(
        "r2_silver_intake.cli.audit_silver_outputs.load_intake_overrides",
        lambda: (
            IntakeOverride(
                match_r2_key="raw/fl/test_allow.csv",
                bad_rows_allowed=2,
                reason="Test fixture explicit bad_rows allowance.",
            ),
        ),
    )
    ok = audit_silver_directory(root)
    assert ok["verdict"] == "PASS", ok["p0_failures"]


# ---------------------------------------------------------------------------
# 3. replay_diff.py 3-tier dispatch tests
# ---------------------------------------------------------------------------


def test_replay_diff_ddk_direct_and_acceptances(tmp_path: Path) -> None:
    base_df = pd.DataFrame(
        {
            "state": ["VA", "VA", "NC", "NC"],
            "id": [1, 2, 3, 4],
            "votes": [100, 200, 150, 250],
            "party": ["DEM", "REP", "DEM", "REP"],
        }
    )
    cand_same = base_df.copy()
    cand_drift = base_df.copy()
    cand_drift["votes"] = [500, 600, 550, 650]
    cand_drift["party"] = ["", "", "", ""]
    cand_drift["extra_col"] = ["a", "b", "c", "d"]

    b_pq = _write_pq(tmp_path / "base.parquet", base_df)
    c_same = _write_pq(tmp_path / "cand_same.parquet", cand_same)
    c_drift = _write_pq(tmp_path / "cand_drift.parquet", cand_drift)

    ok = compare_silver_tables(b_pq, c_same, table_name="enr_canary", groups=("state",))
    assert ok.mode == "ddk_direct"
    assert ok.verdict == "PASS"
    assert ok.to_dict()["base_files"] == ["base.parquet"]

    bad = compare_silver_tables(b_pq, c_drift, table_name="enr_canary", groups=("state",))
    assert bad.mode == "ddk_direct"
    assert bad.verdict == "FAIL"
    assert bad.added_columns == ("extra_col",)
    rules = {f["rule"] for f in bad.findings}
    assert {"IMPACT-DATA-BLANK", "IMPACT-DATA-SHIFT"}.issubset(rules)

    # Honoring DDK acceptance rules clears accepted findings.
    acc = {
        "base": table_sha256(b_pq),
        "accept": [
            {"rule": "IMPACT-DATA-BLANK", "column": "party", "reason": "Intentional test blank."},
            {"rule": "IMPACT-DATA-SHIFT", "column": "votes", "reason": "Intentional test shift."},
        ],
    }
    accepted_res = compare_silver_tables(
        b_pq, c_drift, table_name="enr_canary", groups=("state",), acceptances=acc
    )
    assert accepted_res.verdict == "PASS", accepted_res.findings


def test_replay_diff_per_shard_mode(tmp_path: Path) -> None:
    b_dir = tmp_path / "base_shards"
    c_dir = tmp_path / "cand_shards"
    df0 = pd.DataFrame({"state": ["VA", "VA"], "votes": [10, 20]})
    df1 = pd.DataFrame({"state": ["NC", "NC"], "votes": [30, 40]})
    df1_bad = pd.DataFrame({"state": ["NC", "NC"], "votes": [300, 400]})

    _write_pq(b_dir / "part000.parquet", df0)
    _write_pq(b_dir / "part001.parquet", df1)
    _write_pq(c_dir / "part000.parquet", df0)
    _write_pq(c_dir / "part001.parquet", df1)

    ok = compare_silver_tables(b_dir, c_dir, table_name="sharded_ok", groups=("state",))
    assert ok.mode == "ddk_per_shard"
    assert ok.verdict == "PASS"
    assert len(ok.ddk_records) == 2

    _write_pq(c_dir / "part001.parquet", df1_bad)
    bad = compare_silver_tables(b_dir, c_dir, table_name="sharded_bad", groups=("state",))
    assert bad.mode == "ddk_per_shard"
    assert bad.verdict == "FAIL"
    assert all(f["shard"] == "part001.parquet" for f in bad.findings)


def test_replay_diff_duckdb_aggregate_max_rows_and_layout_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = pd.DataFrame(
        {
            "state": ["VA"] * 5 + ["NC"] * 5,
            "votes": [10, 20, 30, 40, 50, 15, 25, 35, 45, 55],
            "label": [f"r{i}" for i in range(10)],
        }
    )
    b_pq = _write_pq(tmp_path / "base_10.parquet", rows)
    c_pq = _write_pq(tmp_path / "cand_10.parquet", rows)
    dropped_pq = _write_pq(tmp_path / "cand_dropped.parquet", rows.iloc[:5].copy())

    # Simulate >50M-row fallback via DDK_MAX_ROWS=5 monkeypatch.
    monkeypatch.setattr(replay_diff, "DDK_MAX_ROWS", 5)
    ok = compare_silver_tables(b_pq, c_pq, table_name="big_table", groups=("state",))
    assert ok.mode == "duckdb_aggregate"
    assert ok.verdict == "PASS"
    assert ok.to_dict()["base_rows"] == 10

    bad = compare_silver_tables(b_pq, dropped_pq, table_name="big_table", groups=("state",))
    assert bad.mode == "duckdb_aggregate"
    assert bad.verdict == "FAIL"
    assert any(f["rule"] == "IMPACT-DATA-GROUP-LOST" for f in bad.findings)

    # Restore threshold and test shard layout change (1 unsharded file vs 2 sharded files).
    monkeypatch.setattr(replay_diff, "DDK_MAX_ROWS", 50_000_000)
    cand_dir = tmp_path / "repacked"
    _write_pq(cand_dir / "part000.parquet", rows.iloc[:5].copy())
    _write_pq(cand_dir / "part001.parquet", rows.iloc[5:].copy())

    repacked_ok = compare_silver_tables(b_pq, cand_dir, table_name="repack", groups=("state",))
    assert repacked_ok.mode == "duckdb_aggregate"
    assert repacked_ok.verdict == "PASS"

    cand_bad_dir = tmp_path / "repacked_bad"
    _write_pq(cand_bad_dir / "part000.parquet", rows.iloc[:5].copy())
    _write_pq(cand_bad_dir / "part001.parquet", rows.iloc[5:8].copy())
    repacked_bad = compare_silver_tables(b_pq, cand_bad_dir, table_name="repack", groups=("state",))
    assert repacked_bad.mode == "duckdb_aggregate"
    assert repacked_bad.verdict == "FAIL"


def test_replay_diff_assert_no_private_leaks(tmp_path: Path) -> None:
    df = pd.DataFrame({"k": [1, 2], "v": [10, 20]})
    b_pq = _write_pq(tmp_path / "b.parquet", df)
    c_pq = _write_pq(tmp_path / "c.parquet", df)
    host_path = "/" + "Users" + "/alice/secret"
    with pytest.raises(ValueError, match="Private path or secret leak"):
        compare_silver_tables(b_pq, c_pq, table_name=host_path)


# ---------------------------------------------------------------------------
# 4. overrides.json seed validation
# ---------------------------------------------------------------------------


def test_overrides_json_seed_validates_and_matches_all_categories() -> None:
    overrides = load_intake_overrides()
    assert len(overrides) >= 7
    for ov in overrides:
        assert ov.reason.strip() != ""
        assert ov.match_r2_key is not None or ov.match_glob is not None

    cases = [
        ("raw/noaa/2024_ghcn_daily.csv.gz", False, ","),
        ("raw/ny/2024_General_EDLevel.csv", False, ","),
        ("raw/ny/2024_general_edlevel.csv", False, ","),
        ("raw/co/arlo_audit_export.csv", True, ","),
        ("raw/mi/rla_2024_ballot_manifest.csv", True, ","),
        ("raw/fl/ALA_PctResults_20241105.txt", None, "\t"),
        ("raw/census/dc2020.cd19.zip", False, "|"),
        ("raw/census/ga2020.pl.zip", False, "|"),
        ("raw/ny/2021_CandidacyID_To_Name.xlsx", None, None),
        ("raw/misc/LICENSE.txt", None, None),
        ("raw/misc/README.txt", None, None),
        ("raw/misc/partial_movie_file_list.txt", None, None),
        ("raw/pr/ENR_PR26.txt", None, None),
        ("raw/meta/harvest_summary_2024.json", None, None),
    ]
    for r2_key, exp_header, exp_delim in cases:
        ov = match_intake_override(r2_key, overrides)
        assert ov is not None, f"Expected override match for {r2_key}"
        assert ov.has_header is exp_header, f"Unexpected has_header for {r2_key}: {ov}"
        assert ov.delimiter == exp_delim, f"Unexpected delimiter for {r2_key}: {ov}"

    # P1-5 boundary-anchored Arlo globs: reject substring false positives, match anchored names.
    for non_arlo_key in (
        "raw/nc/charlotte_2024_precincts.csv",
        "raw/va/charlottesville_2024.csv",
        "raw/oh/barlow_2024.csv",
    ):
        assert match_intake_override(non_arlo_key, overrides) is None, (
            f"Unexpected Arlo false match for {non_arlo_key}"
        )

    for arlo_key in (
        "raw/mi/arlo_checkins.csv.gz",
        "raw/co/rla_arlo_2024.csv",
        "raw/co/rla-arlo-2024.csv",
        "raw/co/Arlo_2024.csv",
    ):
        ov = match_intake_override(arlo_key, overrides)
        assert ov is not None, f"Expected Arlo override match for {arlo_key}"
        assert ov.has_header is True
        assert ov.delimiter == ","


# ---------------------------------------------------------------------------
# 5. Wave 2C blind-review regression tests (P0-1 .. P2-6)
# ---------------------------------------------------------------------------


def test_p0_1_nested_and_flat_paths_and_public_enclave_leaks(tmp_path: Path) -> None:
    # Nested enclave/cvr_canonical/ resolves to cvr_canonical and catches ballot-ID leak.
    root_nested = tmp_path / "nested_enclave"
    _write_pq(
        root_nested / "enclave" / "cvr_canonical" / "leak.parquet",
        pd.DataFrame([{**_cvr_row(), "cvr_number": "123"}]),
    )
    res_nested = audit_silver_directory(root_nested, visibility="public")
    assert res_nested["verdict"] == "FAIL"
    assert "cvr_ballot_level_column_leak" in _gates(res_nested)
    assert "cvr_canonical" in res_nested["family_stats"]

    # Nested silver_private/v1/cvr_canonical/ fails both enclave leak and CVR ballot-ID leak.
    root_sp = tmp_path / "nested_sp"
    sp_pq = _write_pq(
        root_sp / "silver_private" / "v1" / "cvr_canonical" / "leak.parquet",
        pd.DataFrame([{**_cvr_row(), "cvr_number": "456"}]),
    )
    _write_receipt(
        sp_pq,
        {
            "receipt_version": "silver_receipt.v2",
            "visibility": "public",
            "artifact": sp_pq.name,
            "silver_r2_key": "silver/v1/cvr_canonical/leak.parquet",
            "raw_input_sha256": "a" * 64,
            "raw_sha256": "a" * 64,
        },
    )
    res_sp = audit_silver_directory(root_sp, visibility="public")
    assert res_sp["verdict"] == "FAIL"
    assert {"private_enclave_leak_in_public", "cvr_ballot_level_column_leak"}.issubset(
        _gates(res_sp)
    )

    # Flat leak.parquet at silver root runs tabular safety checks & catches ballot-ID leak.
    root_flat = tmp_path / "flat"
    _write_pq(
        root_flat / "leak.parquet",
        pd.DataFrame([{"source_r2_key": "raw/x/flat.csv", "cvr_number": "789", "county": "Wake"}]),
    )
    res_flat = audit_silver_directory(root_flat, visibility="public")
    assert res_flat["verdict"] == "FAIL"
    assert "tabular_ballot_level_cvr_leak" in _gates(res_flat)

    # Unknown nested directory still runs ballot-ID leak checks.
    root_unknown = tmp_path / "unknown_dir"
    _write_pq(
        root_unknown / "enclave" / "misc_leak.parquet",
        pd.DataFrame([{"source_r2_key": "raw/x/m.csv", "cvr_number": "321", "county": "Wake"}]),
    )
    res_unknown = audit_silver_directory(root_unknown, visibility="public")
    assert res_unknown["verdict"] == "FAIL"
    assert "tabular_ballot_level_cvr_leak" in _gates(res_unknown)

    # Public mode also flags silver_prefix containing silver_private & extra_meta enclave stamp.
    root_meta = tmp_path / "meta_leak"
    p_prefix = _write_pq(
        root_meta / "tabular" / "prefix_leak.parquet",
        pd.DataFrame([{"source_r2_key": "raw/x/a.csv", "county": "Wake", "votes": "10"}]),
    )
    _write_receipt(
        p_prefix,
        {
            **_public_receipt(p_prefix),
            "silver_prefix": "silver_private/v1/tabular",
        },
    )
    res_prefix = audit_silver_directory(root_meta, visibility="public")
    assert "private_enclave_leak_in_public" in _gates(res_prefix)

    _write_receipt(
        p_prefix,
        {
            **_public_receipt(p_prefix),
            "extra_meta": {"enclave_classification": ENCLAVE_CLASSIFICATION},
        },
    )
    res_extra = audit_silver_directory(root_meta, visibility="public")
    assert "private_enclave_leak_in_public" in _gates(res_extra)


def test_p0_2_non_us_noaa_and_edlevel_row1_headerless_detection(tmp_path: Path) -> None:
    # Non-US NOAA GHCN-Daily stations (appear first alphabetically in global files).
    for station_id, elem, val in (("AE000041196", "TMAX", "250"), ("ACW00011604", "PRCP", "0")):
        root_noaa = tmp_path / f"noaa_{station_id}"
        _write_pq(
            root_noaa / "tabular" / "ghcn_global.parquet",
            pd.DataFrame(
                [
                    {
                        "source_r2_key": "raw/noaa/global.csv",
                        station_id: station_id,
                        "20240101": "20240102",
                        elem: "TMIN",
                        val: "100",
                    }
                ]
            ),
        )
        res = audit_silver_directory(root_noaa)
        assert res["verdict"] == "FAIL"
        assert "tabular_headerless_data_as_header" in _gates(res)

    # NYC EDLevel key-value repeated rows (<40% numeric, caught via row1 signature).
    root_ed = tmp_path / "nyc_edlevel"
    ed_cols = [
        "AD",
        "23",
        "ED",
        "001",
        "County",
        "Queens",
        "Unit Name",
        "Total",
        "Tally",
        "42",
    ]
    ed_row1 = [
        "AD",
        "23",
        "ED",
        "001",
        "County",
        "Queens",
        "Unit Name",
        "Public Counter",
        "Tally",
        "40",
    ]
    _write_pq(
        root_ed / "tabular" / "edlevel.parquet",
        pd.DataFrame(
            [dict(zip(["source_r2_key", *ed_cols], ["raw/ny/ed.csv", *ed_row1], strict=True))]
        ),
    )
    res_ed = audit_silver_directory(root_ed)
    assert res_ed["verdict"] == "FAIL"
    assert "tabular_headerless_data_as_header" in _gates(res_ed)

    # Clean header control must PASS.
    root_clean = tmp_path / "clean_hdr"
    _write_pq(
        root_clean / "tabular" / "clean.parquet",
        pd.DataFrame(
            [
                {
                    "source_r2_key": "raw/nc/results.csv",
                    "County": "Wake",
                    "State": "NC",
                    "Votes": "100",
                    "Pct": "0.55",
                }
            ]
        ),
    )
    res_clean = audit_silver_directory(root_clean)
    assert res_clean["verdict"] == "PASS", res_clean["p0_failures"]


def test_p1_3_corrupt_receipt_conservation_and_private_visibility_contradiction(
    tmp_path: Path,
) -> None:
    root = tmp_path / "silver"
    pq_file = _write_pq(
        root / "tabular" / "data.parquet",
        pd.DataFrame([{"source_r2_key": "raw/fl/test.csv", "county": "Dade", "val": "1"}]),
    )

    bad_conservations: list[Any] = [
        "not-a-mapping",
        {"bad_rows": "corrupt"},
        {"bad_rows": True},
        {"bad_rows": -1},
        {"bad_rows": 1.5},
        {"bad_rows_allowed": -2},
        {"archive_members_total": -1, "archive_members_ingested": 0, "archive_members_skipped": 0},
        {
            "archive_members_total": 2,
            "archive_members_ingested": True,
            "archive_members_skipped": 1,
        },
        {
            "archive_members_total": 2,
            "archive_members_ingested": 1.5,
            "archive_members_skipped": 0,
        },
        {
            "archive_members_total": 2,
            "archive_members_ingested": 1,
            "archive_members_skipped": "bad",
        },
    ]
    for bad_cons in bad_conservations:
        _write_receipt(pq_file, _public_receipt(pq_file, conservation=bad_cons))
        res = audit_silver_directory(root, visibility="public")
        assert res["verdict"] == "FAIL", f"Expected FAIL for conservation={bad_cons!r}"
        assert "invalid_parquet_receipt" in _gates(res), (
            f"Expected invalid_parquet_receipt for {bad_cons!r}, got {res['p0_failures']}"
        )

    # Contradictory visibility="public" inside private enclave receipt -> P0 FAIL.
    priv_root = tmp_path / "silver_private" / "v1"
    priv_pq = _write_pq(
        priv_root / "tabular" / "vr.parquet",
        pd.DataFrame([{"source_r2_key": "raw/nc/vr.csv", "voter_id": "V1", "last_name": "Doe"}]),
    )
    contradictory = _private_receipt(priv_pq)
    contradictory["visibility"] = "public"
    _write_receipt(priv_pq, contradictory)
    res_priv = audit_silver_directory(priv_root, visibility="private")
    assert res_priv["verdict"] == "FAIL"
    assert "public_prefix_leak_in_private" in _gates(res_priv)


def test_p1_4_replay_diff_duckdb_bool_null_zero_shift_cnt_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(replay_diff, "DDK_MAX_ROWS", 1)

    # Boolean NULLs count as blanks, not zeros -> IMPACT-DATA-BLANK.
    b_bool = _write_pq(
        tmp_path / "b_bool.parquet",
        pd.DataFrame({"flag": pd.array([True, False, True, False], dtype="boolean")}),
    )
    c_bool = _write_pq(
        tmp_path / "c_bool.parquet",
        pd.DataFrame({"flag": pd.array([True, None, None, None], dtype="boolean")}),
    )
    bool_res = compare_silver_tables(b_bool, c_bool, table_name="bool_nulls")
    assert bool_res.mode == "duckdb_aggregate"
    assert bool_res.verdict == "FAIL"
    bool_rules = {f["rule"] for f in bool_res.findings}
    assert "IMPACT-DATA-BLANK" in bool_rules
    assert "IMPACT-DATA-ZERO" not in bool_rules

    # Zero-base shift [0,0,0,0] -> [100,200,300,400] -> IMPACT-DATA-SHIFT.
    b_zero = _write_pq(tmp_path / "b_zero.parquet", pd.DataFrame({"v": [0, 0, 0, 0]}))
    c_zero = _write_pq(tmp_path / "c_zero.parquet", pd.DataFrame({"v": [100, 200, 300, 400]}))
    shift_res = compare_silver_tables(b_zero, c_zero, table_name="zero_shift")
    assert shift_res.mode == "duckdb_aggregate"
    assert shift_res.verdict == "FAIL"
    assert any(f["rule"] == "IMPACT-DATA-SHIFT" for f in shift_res.findings)

    # Group column literally named "cnt" must not collide with row count alias.
    b_cnt = _write_pq(
        tmp_path / "b_cnt.parquet",
        pd.DataFrame({"cnt": ["a", "a", "b", "b"], "votes": [10, 20, 30, 40]}),
    )
    c_cnt_same = _write_pq(
        tmp_path / "c_cnt_same.parquet",
        pd.DataFrame({"cnt": ["a", "a", "b", "b"], "votes": [10, 20, 30, 40]}),
    )
    c_cnt_drop = _write_pq(
        tmp_path / "c_cnt_drop.parquet",
        pd.DataFrame({"cnt": ["a", "a"], "votes": [10, 20]}),
    )
    cnt_ok = compare_silver_tables(b_cnt, c_cnt_same, table_name="cnt_group", groups=("cnt",))
    assert cnt_ok.mode == "duckdb_aggregate"
    assert cnt_ok.verdict == "PASS"

    cnt_bad = compare_silver_tables(b_cnt, c_cnt_drop, table_name="cnt_group", groups=("cnt",))
    assert cnt_bad.mode == "duckdb_aggregate"
    assert cnt_bad.verdict == "FAIL"
    assert any(
        f["rule"] == "IMPACT-DATA-GROUP-LOST" and f["group"] == {"cnt": "b"}
        for f in cnt_bad.findings
    )

    # Malformed acceptances must be rejected via read_acceptances.
    with pytest.raises(DocumentError):
        compare_silver_tables(
            b_cnt, c_cnt_same, table_name="bad_acc", acceptances={"unexpected": True}
        )

    # Invalid tolerances must be rejected consistently across Tier 3.
    with pytest.raises(CodedError):
        compare_silver_tables(b_cnt, c_cnt_same, table_name="bad_tol", limits=Tolerance(rows=1.0))
    with pytest.raises(CodedError):
        compare_silver_tables(
            b_cnt, c_cnt_same, table_name="bad_tol_neg", limits=Tolerance(values=-0.1)
        )


def test_p2_6_geojson_invalid_only_emits_invalid_coords_and_nan_r2_key(tmp_path: Path) -> None:
    # Non-empty invalid GeoJSON must emit ONLY geojson_invalid_coords.
    root_inv = tmp_path / "inv_only"
    _write_pq(
        root_inv / "geojson" / "bad_only.parquet",
        pd.DataFrame([_geo_row(coords_valid=False, geometry_type="Polygon")]),
        schema=GEOJSON_FEATURES_ARROW_SCHEMA,
    )
    inv = audit_silver_directory(root_inv)
    assert inv["verdict"] == "FAIL"
    inv_gates = _gates(inv)
    assert "geojson_invalid_coords" in inv_gates
    assert "geojson_excessive_null_geometries" not in inv_gates

    # GeoJSON with _source_r2_key containing NaN must not stringify as "nan" and still runs bbox.
    root_nan = tmp_path / "nan_rk"
    df_nan = pd.DataFrame(
        [
            {
                "_source_r2_key": None,
                "geometry_type": "Polygon",
                "lon_min": -77.5,
                "lat_min": 37.5,
                "lon_max": -77.4,
                "lat_max": 37.6,
                "coords_valid": True,
            },
            {
                "_source_r2_key": "raw/wy/swapped.geojson",
                "geometry_type": "Polygon",
                "lon_min": -93.3,
                "lat_min": 44.9,
                "lon_max": -93.2,
                "lat_max": 45.0,
                "coords_valid": True,
            },
        ]
    )
    _write_pq(root_nan / "geojson" / "underscore_rk.parquet", df_nan)
    res_nan = audit_silver_directory(root_nan)
    assert res_nan["verdict"] == "FAIL"
    assert "geojson_wrong_state_swap" in _gates(res_nan)
    assert all(
        item.get("source_r2_key") != "nan"
        for item in res_nan["p0_failures"]
        if item.get("gate") == "geojson_wrong_state_swap"
    )
