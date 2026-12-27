"""Offline unit tests for W5-Wire-Silver wiring in ``normalize_r2_silver.py``."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import DEFAULT_RAW_BUCKET
from r2_silver_intake.cli._runner_common import adapter_parser_version
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_silver import (
    _clearballot_county_prefix,
    _effective_silver_route,
    _infer_state_abbr,
    _is_fvap_evag_xml_row,
    _is_row_admissible,
    _read_delimited_bytes,
    run_cvr_family,
    run_enr_family,
    run_geojson_family,
    run_tabular_cluster_family,
)
from r2_silver_intake.intake.adapters.tabular import (
    is_crystal_reports_precinct_workbook,
    read_csv_bytes_strict,
    read_csv_text_strict,
)
from r2_silver_intake.intake.oracle import KNOWN_MANUAL_REVIEW_GATES


class _MockR2Client:
    """In-memory R2 client recording downloads and uploads without network I/O."""

    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = dict(blobs)
        self.downloads: list[str] = []
        self.uploaded_files: dict[str, bytes] = {}
        self.uploaded_jsons: dict[str, Any] = {}

    def download_to_file(self, key: str, dest_path: Path) -> None:
        self.downloads.append(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        raw = src_path.read_bytes()
        self.uploaded_files[key] = raw
        return hashlib.sha256(raw).hexdigest(), "0" * 32, len(raw)

    def put_json(self, key: str, payload: Any) -> bytes:
        self.uploaded_jsons[key] = payload
        return json.dumps(payload).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _build_gpkg_gz_bytes(
    tmp_path: Path,
    features: list[tuple[int, str, str, str, float, float]],
    *,
    layer_name: str = "precincts",
) -> bytes:
    """Create a real WGS84 GeoPackage via DuckDB Spatial and return gzipped bytes."""
    gpkg_path = tmp_path / f"{layer_name}.gpkg"
    con = duckdb.connect(":memory:")
    try:
        con.execute("LOAD spatial; SET geometry_always_xy = true;")
        con.execute(
            "CREATE TABLE tmp_pts ("
            "objectid INTEGER, name VARCHAR, created_user VARCHAR, "
            "user_ip VARCHAR, geom GEOMETRY)"
        )
        for oid, name, cuser, uip, lon, lat in features:
            con.execute(
                "INSERT INTO tmp_pts VALUES (?, ?, ?, ?, ST_Point(?, ?))",
                [oid, name, cuser, uip, lon, lat],
            )
        con.execute(
            f"COPY tmp_pts TO '{gpkg_path.as_posix()}' "
            f"WITH (FORMAT GDAL, DRIVER 'GPKG', LAYER_NAME '{layer_name}', SRS 'EPSG:4326')"
        )
    finally:
        con.close()
    return gzip.compress(gpkg_path.read_bytes())


def _build_crystal_reports_xlsx(path: Path) -> bytes:
    """Create a Crystal Reports paginated Excel workbook (Document map + Sheet1/Sheet2)."""
    wb = openpyxl.Workbook()
    ws_map = wb.active
    assert ws_map is not None
    ws_map.title = "Document map"
    ws_map.append(["Precinct 101"])
    ws_map.append(["Precinct 102"])

    ws1 = wb.create_sheet("Sheet1")
    ws1.append(["Official Results - General Election", "", "", "Page 1 of 2"])
    ws1.append(["Run Date: 11/12/2024", "", "", ""])
    ws1.append(["Precinct 101", "", "", ""])
    ws1.append(["Registered Voters", "", "1,200", ""])
    ws1.append(["Ballots Cast", "", "900", "75.00%"])
    ws1.append(["County Commissioner", "", "", ""])
    ws1.append(["Choice", "Early Voting", "Election Day", "Total"])
    ws1.append(["Alice Smith", "200", "300", "500"])
    ws1.append(["Bob Jones", "150", "250", "400"])

    ws2 = wb.create_sheet("Sheet2")
    ws2.append(["Official Results - General Election", "", "", "Page 2 of 2"])
    ws2.append(["Precinct 102", "", "", ""])
    ws2.append(["Registered Voters", "", "800", ""])
    ws2.append(["County Commissioner", "", "", ""])
    ws2.append(["Choice", "Early Voting", "Election Day", "Total"])
    ws2.append(["Alice Smith", "120", "180", "300"])

    wb.save(path)
    return path.read_bytes()


# ---------------------------------------------------------------------------
# 1. S1 Remap admission, routing, state inference, and fail-closed quarantine
# ---------------------------------------------------------------------------


def test_s1_remap_admission_routing_and_fail_closed_quarantine() -> None:
    mo_boone = "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz"
    dc_xyz = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"
    dc_dup = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz"
    wy_rds = "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz"
    ar_faulk = "raw/fetched-tier-bc/tier4_serp_ar/cvr_mirror/ar_faulkner_2020_manifest.csv"

    # Remapped S1 keys are admitted even when legacy catalog rows carry mislabel metadata.
    for rk, expected_state, expected_route in (
        (mo_boone, "MO", "cvr_canonical"),
        (dc_xyz, "MO", "cvr_canonical"),
        (wy_rds, "MN", "geojson"),
        (ar_faulk, "AR", "tabular"),
    ):
        row = {
            "r2_key": rk,
            "route": "quarantine_mislabel",
            "quarantine_reason": "MISLABELED_STATE",
            "license_class": "open_academic_civic",
        }
        ok, reason = _is_row_admissible(row, extra_quarantine={rk: "MISLABELED_STATE"})
        assert ok is True, f"{rk} blocked unexpectedly: {reason}"
        assert _infer_state_abbr(rk) == expected_state
        assert _effective_silver_route(row) == expected_route

    # Unremapped sibling duplicate and manual-review gates MUST remain fail-closed!
    ok_dup, dup_reason = _is_row_admissible(
        {"r2_key": dc_dup, "route": "cvr_canonical", "license_class": "open_academic_civic"},
        extra_quarantine={},
    )
    assert ok_dup is False
    assert dup_reason

    manual_key = next(iter(KNOWN_MANUAL_REVIEW_GATES))
    ok_man, man_reason = _is_row_admissible(
        {"r2_key": manual_key, "route": "cvr_canonical", "license_class": "open_academic_civic"},
        extra_quarantine={},
    )
    assert ok_man is False
    assert man_reason

    # Remap MUST NOT bypass PII or OCR fail-closed gates.
    ok_pii, pii_reason = _is_row_admissible(
        {
            "r2_key": mo_boone,
            "route": "quarantine_pii_restricted",
            "quarantine_reason": "PII_FOUND",
            "license_class": "open_academic_civic",
        },
        extra_quarantine={},
    )
    assert ok_pii is False
    assert pii_reason

    # ClearBallot sidecars route cleanly to tabular.
    for sidecar in (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.precincts.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.contests.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.choices.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.parties.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sheboygan.precincts_1_.csv.gz",
    ):
        assert _effective_silver_route({"r2_key": sidecar, "route": "cvr_canonical"}) == "tabular"


# ---------------------------------------------------------------------------
# 2. S1 Remap end-to-end: mo_boone_cvr, wy_rds -> MN, ar_faulkner -> tabular
# ---------------------------------------------------------------------------


def test_s1_remaps_end_to_end_cvr_geojson_and_tabular_receipts(tmp_path: Path) -> None:
    mo_boone_key = "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz"
    dc_xyz_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"
    wy_rds_key = "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz"
    ar_faulk_key = "raw/fetched-tier-bc/tier4_serp_ar/cvr_mirror/ar_faulkner_2020_manifest.csv"

    mo_cvr_csv = gzip.compress(
        (
            "Cast Vote Record,Precinct,Ballot Style,US Rep District 7\n"
            "1,Precinct A,Style 1,Candidate Alpha\n"
            "2,Precinct A,Style 1,Candidate Alpha\n"
            "3,Precinct B,Style 2,Candidate Beta\n"
        ).encode("utf-8")
    )
    dc_cvr_csv = gzip.compress(
        (
            "Cast Vote Record,Precinct,Ballot Style,County Assessor\n"
            "1,Gasconade 1,Style 1,Jane Doe\n"
            "2,Gasconade 1,Style 1,Jane Doe\n"
        ).encode("utf-8")
    )
    # Minnesota coordinates (Braham ISD 314) inside MN bbox, outside WY bbox!
    wy_mn_geojson = gzip.compress(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "id": "isd_314",
                        "geometry": {"type": "Point", "coordinates": [-93.17, 45.73]},
                        "properties": {"district_name": "Braham ISD 314"},
                    }
                ],
            }
        ).encode("utf-8")
    )
    ar_manifest_csv = b"batch_id,box_label,ballot_count\nB01,Box 1,250\nB02,Box 2,310\n"

    client = _MockR2Client(
        {
            mo_boone_key: mo_cvr_csv,
            dc_xyz_key: dc_cvr_csv,
            wy_rds_key: wy_mn_geojson,
            ar_faulk_key: ar_manifest_csv,
        }
    )

    # A. CVR S1 remaps (mo_boone -> Greene, MO; dc/xyz -> Gasconade, MO / 2024P)
    cvr_rep = run_cvr_family(
        [
            {
                "r2_key": mo_boone_key,
                "sha256": _sha(mo_cvr_csv),
                "stored_bytes": len(mo_cvr_csv),
                "source_group": "tier4_serp_mo",
                "route": "cvr_canonical",
                "detected_format": "csv",
                "license_class": "open_academic_civic",
                "source_trust": "unverified_third_party_mirror",
                "quarantine_reason": "MISLABELED_STATE",
            },
            {
                "r2_key": dc_xyz_key,
                "sha256": _sha(dc_cvr_csv),
                "stored_bytes": len(dc_cvr_csv),
                "source_group": "votedatabase_dc_remap",
                "route": "cvr_canonical",
                "detected_format": "csv",
                "license_class": "open_academic_civic",
                "source_trust": "unverified_third_party_mirror",
                "quarantine_reason": "MISLABELED_STATE",
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={mo_boone_key: "MISLABELED_STATE", dc_xyz_key: "MISLABELED_STATE"},
    )
    assert cvr_rep["processed_files"] == 2
    assert cvr_rep["total_votes_aggregated"] == 5

    mo_pq = tmp_path / "silver" / "v1" / "cvr_canonical" / "tier4_serp_mo.parquet"
    mo_df = pd.read_parquet(mo_pq)
    assert set(mo_df["jurisdiction_name"]) == {"Greene, MO"}
    mo_rec = json.loads(Path(str(mo_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert mo_rec["extra_meta"]["remapped_from_r2_key"] == mo_boone_key
    assert "Greene County, MO" in mo_rec["extra_meta"]["remap_reason"]
    assert mo_rec["adapter_id"] == "cvr_canonical"
    assert mo_rec["parser_version"] == adapter_parser_version("cvr_canonical")

    dc_pq = tmp_path / "silver" / "v1" / "cvr_canonical" / "votedatabase_dc_remap.parquet"
    dc_df = pd.read_parquet(dc_pq)
    assert set(dc_df["jurisdiction_name"]) == {"Gasconade, MO"}
    assert set(dc_df["election_label"]) == {"2024P"}
    dc_rec = json.loads(Path(str(dc_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert dc_rec["extra_meta"]["remapped_from_r2_key"] == dc_xyz_key
    assert "Gasconade" in dc_rec["extra_meta"]["remap_reason"]

    # B. GeoJSON S1 remap (wy_rds -> MN passes MN bbox validation and stamps receipt!)
    geo_rep = run_geojson_family(
        [
            {
                "r2_key": wy_rds_key,
                "sha256": _sha(wy_mn_geojson),
                "stored_bytes": len(wy_mn_geojson),
                "source_group": "tier4_serp_wy",
                "route": "geojson",
                "license_class": "open_academic_civic",
                "quarantine_reason": "MISLABELED_STATE",
            }
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert geo_rep["processed_files"] == 1
    wy_pq = tmp_path / "silver" / "v1" / "geojson" / "tier4_serp_wy.parquet"
    wy_rec = json.loads(Path(str(wy_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert wy_rec["extra_meta"]["validated_state"] == "MN"
    assert wy_rec["extra_meta"]["remapped_from_r2_key"] == wy_rds_key
    assert "Minnesota" in wy_rec["extra_meta"]["remap_reason"]
    assert wy_rec["adapter_id"] == "geojson"
    assert wy_rec["parser_version"] == adapter_parser_version("geojson")
    assert wy_rec["source_urls"]
    assert wy_rec["raw_sha256"]

    # C. Tabular S1 remap (ar_faulkner_2020_manifest.csv -> tabular with receipt lineage!)
    tab_rep = run_tabular_cluster_family(
        [
            {
                "r2_key": ar_faulk_key,
                "sha256": _sha(ar_manifest_csv),
                "stored_bytes": len(ar_manifest_csv),
                "source_group": "tier4_serp_ar",
                "header_sig": "faulkner_manifest",
                "delimiter": ",",
                "header_row_index": 0,
                "route": "tabular",
                "license_class": "open_academic_civic",
                "quarantine_reason": "NON_CVR_MANIFEST",
            }
        ],
        family="tabular",
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert tab_rep["processed_files"] == 1
    ar_pq = tmp_path / "silver" / "v1" / "tabular" / "tier4_serp_ar__faulkner_manifest.parquet"
    ar_rec = json.loads(Path(str(ar_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert ar_rec["extra_meta"]["remapped_from_r2_key"] == ar_faulk_key
    assert "Faulkner" in ar_rec["extra_meta"]["remap_reason"]
    assert ar_rec["source_urls"]
    assert ar_rec["raw_sha256"]

    # Cluster index receipt also carries full provenance fields.
    idx_pq = tmp_path / "silver" / "v1" / "tabular" / "_tabular_cluster_index.parquet"
    idx_rec = json.loads(Path(str(idx_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert idx_rec["source_urls"]
    assert idx_rec["raw_sha256"]
    assert idx_rec["adapter_id"] == "tabular_index"
    assert idx_rec["parser_version"] == adapter_parser_version("tabular_index")

    # Unmodified Gate 2 audit across all S1-remapped outputs MUST PASS with zero gate filters!
    audit = audit_silver_directory(
        tmp_path / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]


# ---------------------------------------------------------------------------
# 3. GeoPackage (.gpkg.gz) in run_geojson_family
# ---------------------------------------------------------------------------


def test_run_geojson_family_parses_gpkg_gz_sanitizes_dedups_and_stamps_provenance(
    tmp_path: Path,
) -> None:
    gpkg_a = _build_gpkg_gz_bytes(
        tmp_path,
        [
            (1, "Madison Ward 1", "gis_admin", "10.1.2.3", -89.40, 43.07),
            (2, "Madison Ward 2", "gis_admin", "10.1.2.3", -89.38, 43.08),
        ],
        layer_name="wi_precincts_a",
    )
    # Identical feature (1) repeated in second file -> deduplicated by deduplicate_gis_features!
    gpkg_b = _build_gpkg_gz_bytes(
        tmp_path,
        [
            (1, "Madison Ward 1", "gis_admin", "10.1.2.3", -89.40, 43.07),
            (3, "Madison Ward 3", "gis_admin", "10.1.2.3", -89.42, 43.06),
        ],
        layer_name="wi_precincts_a",
    )
    key_a = "raw/wi/wi_precincts_a.gpkg.gz"
    key_b = "raw/wi/wi_precincts_b.gpkg.gz"
    client = _MockR2Client({key_a: gpkg_a, key_b: gpkg_b})

    stage_dir = tmp_path / "stage_gpkg"
    stage_dir.mkdir(parents=True)
    rep = run_geojson_family(
        [
            {
                "r2_key": key_a,
                "sha256": _sha(gpkg_a),
                "stored_bytes": len(gpkg_a),
                "source_group": "wi_gpkg",
                "route": "geojson",
                "detected_format": "gpkg",
                "vendor_hint": "geopackage",
                "license_class": "public_domain_state",
            },
            {
                "r2_key": key_b,
                "sha256": _sha(gpkg_b),
                "stored_bytes": len(gpkg_b),
                "source_group": "wi_gpkg",
                "route": "geojson",
                "detected_format": "gpkg",
                "vendor_hint": "geopackage",
                "license_class": "public_domain_state",
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 2
    assert rep["total_features"] == 3  # 4 raw features -> 1 duplicate removed
    assert rep["invalid_coord_rows"] == 0

    out_pq = stage_dir / "silver" / "v1" / "geojson" / "wi_gpkg.parquet"
    df = pd.read_parquet(out_pq)
    assert len(df) == 3
    for pj in df["properties_json"]:
        props = json.loads(pj)
        assert props["_gpkg_layer"] == "wi_precincts_a"
        assert "created_user" not in props
        assert "user_ip" not in props

    rec = json.loads(Path(str(out_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert rec["adapter_id"] == "geojson"
    assert rec["parser_version"] == adapter_parser_version("geojson")
    assert rec["extra_meta"]["dedup_removed"] == 1
    assert rec["extra_meta"]["validated_state"] == "WI"
    assert len(rec["source_urls"]) == 2
    assert set(rec["raw_sha256"]) == {key_a, key_b}

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]


# ---------------------------------------------------------------------------
# 4. fvap_evag_xml, ledb_candidatelevel, Crystal Reports, empty->NULL, superseded_skip
# ---------------------------------------------------------------------------


def test_run_tabular_cluster_family_evag_xml_ledb_null_norm_and_superseded_skip(
    tmp_path: Path,
) -> None:
    evag_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ElectionOffices state="VA">\n'
        "  <ElectionOffice>\n"
        "    <JurisdictionName>Fairfax County</JurisdictionName>\n"
        "    <MailingCity>Fairfax</MailingCity>\n"
        "    <Notes>   </Notes>\n"
        "  </ElectionOffice>\n"
        "  <ElectionOffice>\n"
        "    <JurisdictionName>Arlington County</JurisdictionName>\n"
        "    <MailingCity>Arlington</MailingCity>\n"
        "    <Notes>Main Office</Notes>\n"
        "  </ElectionOffice>\n"
        "</ElectionOffices>\n"
    ).encode("utf-8")
    ledb_csv = (
        "fips,candidate,notes,votes\n"
        '06037,"John \\"Jack\\" Smith","Line 1\nLine 2",5400\n'
        '06037,"Jane Doe","",6100\n'
        '06037,"Sam Lee","   ",2300\n'
    ).encode("utf-8")
    good_or_csv = b"county,precinct,votes\nMultnomah,P1,100\n"
    superseded_or_key = "raw/fetched-tier-bc/local_browser_harvest/or_socrata/or_8h6y_5uec.csv"
    nv_vivid_key = (
        "raw/fetched-tier-bc/local_browser_harvest/nv_vivid/vivid_2026_ballot_and_turnout.json"
    )
    evag_key = "raw/fvap_evag/VA_election_offices.xml"
    ledb_key = "raw/ledb/ledb_candidatelevel.csv"
    good_or_key = "raw/tier1_or/or_socrata_full.csv"

    client = _MockR2Client(
        {
            evag_key: evag_xml,
            ledb_key: ledb_csv,
            good_or_key: good_or_csv,
            # Superseded keys intentionally omitted so any download raises KeyError!
        }
    )

    stage_dir = tmp_path / "stage_tab"
    stage_dir.mkdir(parents=True)
    tab_rows = [
        {
            "r2_key": evag_key,
            "sha256": _sha(evag_xml),
            "stored_bytes": len(evag_xml),
            "source_group": "fvap_evag",
            "header_sig": "evag_offices",
            "route": "tabular",
            "detected_format": "xml",
            "vendor_hint": "fvap_evag_xml",
            "license_class": "public_domain_federal",
        },
        {
            "r2_key": ledb_key,
            "sha256": _sha(ledb_csv),
            "stored_bytes": len(ledb_csv),
            "source_group": "ledb",
            "header_sig": "ledb_cand",
            "delimiter": ",",
            "header_row_index": 0,
            "route": "tabular",
            "detected_format": "csv",
            "license_class": "open_academic_civic",
        },
        {
            "r2_key": good_or_key,
            "sha256": _sha(good_or_csv),
            "stored_bytes": len(good_or_csv),
            "source_group": "or_socrata_mix",
            "header_sig": "or_mix",
            "delimiter": ",",
            "header_row_index": 0,
            "route": "tabular",
            "detected_format": "csv",
            "license_class": "public_domain_state",
        },
        {
            "r2_key": superseded_or_key,
            "sha256": "9" * 64,
            "stored_bytes": 1234,
            "source_group": "or_socrata_mix",
            "header_sig": "or_mix",
            "delimiter": ",",
            "header_row_index": 0,
            "route": "tabular",
            "detected_format": "csv",
            "license_class": "public_domain_state",
        },
    ]
    rep = run_tabular_cluster_family(
        tab_rows,
        family="tabular",
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 3
    assert rep["skipped_files"] == 1
    assert rep["skipped_reasons"].get("superseded_skip") == 1
    assert superseded_or_key not in client.downloads

    # EVAG XML checks
    evag_pq = stage_dir / "silver" / "v1" / "tabular" / "fvap_evag__evag_offices.parquet"
    evag_df = pd.read_parquet(evag_pq)
    assert len(evag_df) == 2
    assert "source_r2_key_2" not in evag_df.columns
    assert set(evag_df["state_abbr"]) == {"VA"}
    assert pd.isna(evag_df.loc[0, "notes"])
    evag_rec = json.loads(Path(str(evag_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert evag_rec["adapter_id"] == "fvap_evag_xml"
    assert evag_rec["parser_version"] == adapter_parser_version("fvap_evag_xml")

    # LEDB CSV checks: embedded newline + backslash quote + bad_rows==0 + empty->NULL
    ledb_pq = stage_dir / "silver" / "v1" / "tabular" / "ledb__ledb_cand.parquet"
    ledb_df = pd.read_parquet(ledb_pq)
    assert len(ledb_df) == 3
    assert "Jack" in str(ledb_df.loc[0, "candidate"])
    assert "Line 1\nLine 2" == str(ledb_df.loc[0, "notes"])
    assert pd.isna(ledb_df.loc[1, "notes"])
    assert pd.isna(ledb_df.loc[2, "notes"])
    ledb_rec = json.loads(Path(str(ledb_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert ledb_rec["conservation"]["bad_rows"] == 0

    # Mixed cluster with superseded_skip: excluded in receipt, omitted from index, only_stale parity
    or_pq = stage_dir / "silver" / "v1" / "tabular" / "or_socrata_mix__or_mix.parquet"
    or_rec = json.loads(Path(str(or_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert or_rec["excluded_input_sha256"] == {superseded_or_key: "9" * 64}
    assert or_rec["excluded_input_reasons"] == {superseded_or_key: "superseded_skip"}

    idx_pq = stage_dir / "silver" / "v1" / "tabular" / "_tabular_cluster_index.parquet"
    idx_df = pd.read_parquet(idx_pq)
    or_idx = idx_df[idx_df["source_group"] == "or_socrata_mix"].iloc[0]
    assert json.loads(or_idx["source_r2_keys_json"]) == [good_or_key]

    # Re-run with only_stale=True: zero downloads AND identical cluster index!
    client.downloads.clear()
    rep_stale = run_tabular_cluster_family(
        tab_rows,
        family="tabular",
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=True,
    )
    assert rep_stale["processed_files"] == 3
    assert client.downloads == []
    idx_df2 = pd.read_parquet(idx_pq)
    or_idx2 = idx_df2[idx_df2["source_group"] == "or_socrata_mix"].iloc[0]
    assert json.loads(or_idx2["source_r2_keys_json"]) == [good_or_key]

    # nv_vivid superseded_skip in ENR family does not download or emit
    enr_rep = run_enr_family(
        [
            {
                "r2_key": nv_vivid_key,
                "sha256": "8" * 64,
                "stored_bytes": 512,
                "route": "json_enr",
                "vendor_hint": "",
                "license_class": "public_domain_state",
            }
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert enr_rep["processed_files"] == 0
    assert enr_rep["skipped_reasons"].get("superseded_skip") == 1
    assert nv_vivid_key not in client.downloads

    # Gate 2 & Rule 8 audit: PASS with 0 P0 failures and 0 tabular_empty_string_null_masking!
    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    assert not any(
        w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"]
    ), audit["p1_warnings"]


def test_run_tabular_cluster_family_crystal_reports_excel_and_null_normalization(
    tmp_path: Path,
) -> None:
    xlsx_bytes = _build_crystal_reports_xlsx(tmp_path / "tx_parker.xlsx")
    key = "raw/tier12_chrome_beta_tx_parker/2024_general_precinct_report.xlsx"
    client = _MockR2Client({key: xlsx_bytes})

    stage_dir = tmp_path / "stage_excel"
    stage_dir.mkdir(parents=True)
    rep = run_tabular_cluster_family(
        [
            {
                "r2_key": key,
                "sha256": _sha(xlsx_bytes),
                "stored_bytes": len(xlsx_bytes),
                "source_group": "tier12_chrome_beta_tx_parker",
                "header_sig": "tx_parker_cr",
                "route": "excel",
                "detected_format": "xlsx",
                "license_class": "public_domain_county",
            }
        ],
        family="excel",
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 1
    out_pq = (
        stage_dir / "silver" / "v1" / "excel" / "tier12_chrome_beta_tx_parker__tx_parker_cr.parquet"
    )
    df = pd.read_parquet(out_pq)
    assert {
        "page_sheet",
        "contest_name",
        "precinct_or_unit",
        "choice_or_metric",
        "raw_value",
        "row_type",
    }.issubset(df.columns)
    assert set(df["precinct_or_unit"].dropna()) == {"Precinct 101", "Precinct 102"}
    assert "turnout" in set(df["row_type"])
    assert "contest_choice" in set(df["row_type"])
    # Turnout rows have blank contest_name normalized to SQL NULL (not "")!
    turnout_rows = df[df["row_type"] == "turnout"]
    assert turnout_rows["contest_name"].isna().all()

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    assert not any(
        w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"]
    ), audit["p1_warnings"]


# ---------------------------------------------------------------------------
# 5. S2 ClearBallot Precinct Crosswalk Loading in run_cvr_family
# ---------------------------------------------------------------------------


def test_run_cvr_family_applies_clearballot_precinct_crosswalk_without_county_leak(
    tmp_path: Path,
) -> None:
    wasco_cvr_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.cvr.csv.gz"
    wasco_pct_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.precincts.csv.gz"
    deschutes_cvr_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Deschutes_2020.cvr.csv.gz"
    deschutes_pct_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Deschutes.precincts.csv.gz"
    sheb_cvr_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/"
        "Sheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr.csv.gz"
    )
    sheb_pct_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sheboygan.precincts_1_.csv.gz"

    assert _clearballot_county_prefix(wasco_cvr_key) == "wasco"
    assert _clearballot_county_prefix(wasco_pct_key) == "wasco"
    assert _clearballot_county_prefix(deschutes_cvr_key) == "deschutes"
    assert _clearballot_county_prefix(deschutes_pct_key) == "deschutes"
    assert _clearballot_county_prefix(sheb_cvr_key) == "sheboygan"
    assert _clearballot_county_prefix(sheb_pct_key) == "sheboygan"

    wasco_pct = gzip.compress(
        b"PrecinctID,BallotStyleID,PrecinctName\n101,BS01,Wasco Precinct 101\n"
    )
    wasco_cvr = gzip.compress(
        (
            "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID,BallotStyleID,"
            "Choice_1:Governor:Vote For=1:Candidate A\n"
            "1,1,1,1001,,BS01,1\n"
            "2,1,2,1002,,BS01,1\n"
        ).encode("utf-8")
    )
    deschutes_pct = gzip.compress(
        b"PrecinctID,BallotStyleID,PrecinctName\n12-2,BS12,12-2\n03-1,BS03,03-1\n"
    )
    deschutes_cvr = gzip.compress(
        (
            "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID,BallotStyleID,"
            "Choice_1:Governor:Vote For=1:Candidate B\n"
            "1,1,1,2001,2-Dec,BS12,1\n"
            "2,1,2,2002,1-Mar,BS03,1\n"
        ).encode("utf-8")
    )
    sheb_pct = gzip.compress(
        b"PrecinctID,BallotStyleID,PrecinctName\n42,BS42,City of Sheboygan Ward 1\n"
    )
    sheb_cvr = gzip.compress(
        (
            "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID,BallotStyleID,"
            "Choice_1:US President:Vote For=1:Candidate C\n"
            "1,1,1,3001,42,BS42,1\n"
        ).encode("utf-8")
    )

    client = _MockR2Client(
        {
            wasco_cvr_key: wasco_cvr,
            wasco_pct_key: wasco_pct,
            deschutes_cvr_key: deschutes_cvr,
            deschutes_pct_key: deschutes_pct,
            sheb_cvr_key: sheb_cvr,
            sheb_pct_key: sheb_pct,
        }
    )

    cvr_rows = [
        {
            "r2_key": wasco_cvr_key,
            "sha256": _sha(wasco_cvr),
            "stored_bytes": len(wasco_cvr),
            "source_group": "or_clearballot",
            "route": "cvr_canonical",
            "detected_format": "csv",
            "license_class": "open_academic_civic",
            "source_trust": "unverified_third_party_mirror",
        },
        {
            "r2_key": deschutes_cvr_key,
            "sha256": _sha(deschutes_cvr),
            "stored_bytes": len(deschutes_cvr),
            "source_group": "or_clearballot",
            "route": "cvr_canonical",
            "detected_format": "csv",
            "license_class": "open_academic_civic",
            "source_trust": "unverified_third_party_mirror",
        },
        {
            "r2_key": sheb_cvr_key,
            "sha256": _sha(sheb_cvr),
            "stored_bytes": len(sheb_cvr),
            "source_group": "wi_clearballot",
            "route": "cvr_canonical",
            "detected_format": "csv",
            "license_class": "open_academic_civic",
            "source_trust": "unverified_third_party_mirror",
        },
    ]
    sidecar_rows = [
        {
            "r2_key": wasco_pct_key,
            "sha256": _sha(wasco_pct),
            "stored_bytes": len(wasco_pct),
            "source_group": "or_clearballot_sidecars",
            "header_sig": "cb_pct",
            "route": "tabular",
            "detected_format": "csv",
            "license_class": "open_academic_civic",
        },
        {
            "r2_key": deschutes_pct_key,
            "sha256": _sha(deschutes_pct),
            "stored_bytes": len(deschutes_pct),
            "source_group": "or_clearballot_sidecars",
            "header_sig": "cb_pct",
            "route": "tabular",
            "detected_format": "csv",
            "license_class": "open_academic_civic",
        },
        {
            "r2_key": sheb_pct_key,
            "sha256": _sha(sheb_pct),
            "stored_bytes": len(sheb_pct),
            "source_group": "wi_clearballot_sidecars",
            "header_sig": "cb_pct",
            "route": "tabular",
            "detected_format": "csv",
            "license_class": "open_academic_civic",
        },
    ]

    stage_dir = tmp_path / "stage_cb"
    stage_dir.mkdir(parents=True)
    rep = run_cvr_family(
        cvr_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        catalog_rows=[*cvr_rows, *sidecar_rows],
    )
    assert rep["processed_files"] == 3
    assert rep["total_votes_aggregated"] == 5

    or_pq = stage_dir / "silver" / "v1" / "cvr_canonical" / "or_clearballot.parquet"
    or_df = pd.read_parquet(or_pq)
    assert set(or_df["vendor_format"]) == {"clearballot_csv"}
    wasco_rows = or_df[or_df["source_r2_key"] == wasco_cvr_key]
    deschutes_rows = or_df[or_df["source_r2_key"] == deschutes_cvr_key]
    assert set(wasco_rows["precinct_name"]) == {"Wasco Precinct 101"}
    assert set(deschutes_rows["precinct_name"]) == {"12-2", "03-1"}
    assert int(or_df["votes"].sum()) == 4

    # Matched ClearBallot sidecar r2_key + sha256 MUST be stamped in CVR receipt provenance.
    or_rec = json.loads(Path(str(or_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert or_rec["raw_sha256"][wasco_pct_key] == _sha(wasco_pct)
    assert or_rec["raw_sha256"][deschutes_pct_key] == _sha(deschutes_pct)
    assert f"r2://{DEFAULT_RAW_BUCKET}/{wasco_pct_key}" in or_rec["source_urls"]
    assert f"r2://{DEFAULT_RAW_BUCKET}/{deschutes_pct_key}" in or_rec["source_urls"]
    assert or_rec["extra_meta"]["clearballot_precinct_sidecar_keys"] == sorted(
        [wasco_pct_key, deschutes_pct_key]
    )
    assert or_rec["extra_meta"]["clearballot_precinct_sidecar_sha256s"] == {
        deschutes_pct_key: _sha(deschutes_pct),
        wasco_pct_key: _sha(wasco_pct),
    }

    wi_pq = stage_dir / "silver" / "v1" / "cvr_canonical" / "wi_clearballot.parquet"
    wi_df = pd.read_parquet(wi_pq)
    assert set(wi_df["precinct_name"]) == {"City of Sheboygan Ward 1"}
    assert int(wi_df["votes"].sum()) == 1
    wi_rec = json.loads(Path(str(wi_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert wi_rec["raw_sha256"][sheb_pct_key] == _sha(sheb_pct)
    assert wi_rec["extra_meta"]["clearballot_precinct_sidecar_keys"] == [sheb_pct_key]

    # Re-run with only_stale=True: unchanged sidecars stay fresh (0 downloads)!
    client.downloads.clear()
    rep_fresh = run_cvr_family(
        cvr_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=True,
        catalog_rows=[*cvr_rows, *sidecar_rows],
    )
    assert rep_fresh["processed_files"] == 3
    assert client.downloads == []

    # Mutate sidecar SHA in catalog -> only_stale MUST invalidate and re-process or_clearballot!
    wasco_pct_v2 = gzip.compress(
        b"PrecinctID,BallotStyleID,PrecinctName\n101,BS01,Wasco Precinct 101 Updated\n"
    )
    client.blobs[wasco_pct_key] = wasco_pct_v2
    sidecar_rows_v2 = [
        {**r, "sha256": _sha(wasco_pct_v2), "stored_bytes": len(wasco_pct_v2)}
        if r["r2_key"] == wasco_pct_key
        else r
        for r in sidecar_rows
    ]
    client.downloads.clear()
    rep_refreshed = run_cvr_family(
        cvr_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=True,
        catalog_rows=[*cvr_rows, *sidecar_rows_v2],
    )
    assert rep_refreshed["processed_files"] == 3
    assert wasco_pct_key in client.downloads
    assert sheb_cvr_key not in client.downloads
    or_df_v2 = pd.read_parquet(or_pq)
    assert set(or_df_v2.loc[or_df_v2["source_r2_key"] == wasco_cvr_key, "precinct_name"]) == {
        "Wasco Precinct 101 Updated"
    }
    or_rec_v2 = json.loads(Path(str(or_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert or_rec_v2["raw_sha256"][wasco_pct_key] == _sha(wasco_pct_v2)
    # Restore original blob for downstream sidecar tabular check below.
    client.blobs[wasco_pct_key] = wasco_pct

    # Also emit sidecars cleanly to tabular via run_tabular_cluster_family.
    tab_rep = run_tabular_cluster_family(
        sidecar_rows,
        family="tabular",
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert tab_rep["processed_files"] == 3

    # Verify 100% documented provenance & zero audit P0 failures across all emitted Parquets!
    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    for pq_file in sorted((stage_dir / "silver" / "v1").rglob("*.parquet")):
        rec = json.loads(Path(str(pq_file) + ".sha256.json").read_text(encoding="utf-8"))
        assert rec["source_urls"], pq_file.name
        assert rec["raw_sha256"], pq_file.name
        assert rec["adapter_id"], pq_file.name
        assert rec["parser_version"], pq_file.name
        assert pq.read_metadata(pq_file).num_rows == rec["row_count"]


@pytest.mark.parametrize(
    "bad_key",
    [
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__alcona__CvrExport_0.json.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/Otero__CvrExport.json.gz",
    ],
)
def test_unremapped_quarantined_dominion_duplicates_stay_blocked(bad_key: str) -> None:
    ok, reason = _is_row_admissible(
        {"r2_key": bad_key, "route": "cvr_canonical", "license_class": "open_academic_civic"},
        extra_quarantine={},
    )
    assert ok is False
    assert reason


# ---------------------------------------------------------------------------
# 6. Phase 2 Hardening Tests: ClearBallot prefixes/isolation/vendor-gate,
#    FVAP XML scoping, empty_or_corrupt, Crystal Reports, header_row_index
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("r2_key", "expected_prefix"),
    [
        ("raw/cb/md/pre2024__prince_george__cvr.csv.gz", "prince_george"),
        ("raw/cb/md/pre2024__prince_george__precincts.csv.gz", "prince_george"),
        ("raw/cb/va/pre2024__prince_william__cvr.csv.gz", "prince_william"),
        ("raw/cb/va/pre2024__prince_william__precincts.csv.gz", "prince_william"),
        ("raw/cb/wa/pre2024__king__cvr.csv.gz", "king"),
        ("raw/cb/va/pre2024__king_william__cvr.csv.gz", "king_william"),
        ("raw/cb/nj/pre2024__cape_may__cvr.csv.gz", "cape_may"),
        ("raw/cb/mo/pre2024__cape_girardeau__cvr.csv.gz", "cape_girardeau"),
        ("raw/cb/fl/pre2024__palm_beach__cvr.csv.gz", "palm_beach"),
        ("raw/cb/il/pre2024__rock_island__cvr.csv.gz", "rock_island"),
        ("raw/cb/or/pre2024__wasco__precincts.csv.gz", "wasco"),
        ("raw/cb/or/pre2024__or__wasco__precincts.csv.gz", "wasco"),
        (
            "raw/cb/or/OR_Deschutes_2020_Nov_General_Official_Election.cvr.csv.gz",
            "deschutes",
        ),
        ("raw/cb/or/OR_Coos_2020.precincts.csv.gz", "coos"),
        ("raw/cb/or/2020_wasco.precincts.csv.gz", "wasco"),
        ("raw/cb/or/2020_general_coos.precincts.csv.gz", "coos"),
        ("raw/cb/or/precincts.csv.gz", ""),
        ("raw/cb/or/2020_precincts.csv.gz", ""),
        ("raw/cb/or/2020_general_precincts.csv.gz", ""),
        ("raw/cb/or/OR_precincts.csv.gz", ""),
    ],
)
def test_clearballot_county_prefix_multiword_state_year_and_empty(
    r2_key: str, expected_prefix: str
) -> None:
    assert _clearballot_county_prefix(r2_key) == expected_prefix


def test_clearballot_crosswalk_isolation_fail_closed_and_vendor_gate(tmp_path: Path) -> None:
    pg_cvr_key = "raw/cb/shared/pre2024__prince_george__cvr.csv.gz"
    pg_pct_key = "raw/cb/shared/pre2024__prince_george__precincts.csv.gz"
    pw_cvr_key = "raw/cb/shared/pre2024__prince_william__cvr.csv.gz"
    pw_pct_key = "raw/cb/shared/pre2024__prince_william__precincts.csv.gz"
    bare_pct_key = "raw/cb/shared/precincts.csv.gz"
    year_bare_pct_key = "raw/cb/shared/2020_precincts.csv.gz"
    unmatched_cvr_key = "raw/cb/shared/pre2024__rock_island__cvr.csv.gz"

    # Non-ClearBallot CVRs sharing a county prefix with ClearBallot sidecars!
    ess_cvr_key = "raw/cb/shared/pre2024__prince_george__ess_export.csv.gz"
    dom_cvr_key = "raw/cb/shared/pre2024__prince_william__dominion_4row.csv.gz"

    # Cross-election sidecars for same county: 2020 vs 2022 + untagged CVR.
    wasco_2020_cvr_key = "raw/cb/elec/2020_wasco.cvr.csv.gz"
    wasco_untagged_cvr_key = "raw/cb/elec/wasco.cvr.csv.gz"
    wasco_2020_pct_key = "raw/cb/elec/2020_wasco.precincts.csv.gz"
    wasco_2022_pct_key = "raw/cb/elec/2022_wasco.precincts.csv.gz"

    pg_pct = gzip.compress(b"PrecinctID,BallotStyleID,PrecinctName\n10,BS10,Prince George 10\n")
    pw_pct = gzip.compress(b"PrecinctID,BallotStyleID,PrecinctName\n10,BS10,Prince William 10\n")
    bare_pct = gzip.compress(b"PrecinctID,BallotStyleID,PrecinctName\n10,BS10,WRONG BARE\n")
    year_bare_pct = gzip.compress(
        b"PrecinctID,BallotStyleID,PrecinctName\n10,BS10,WRONG 2020 BARE\n"
    )
    wasco_2020_pct = gzip.compress(
        b"PrecinctID,BallotStyleID,PrecinctName\n101,BS01,Wasco 2020 Pct 101\n"
    )
    wasco_2022_pct = gzip.compress(
        b"PrecinctID,BallotStyleID,PrecinctName\n101,BS01,Wasco 2022 Pct 101\n"
    )

    pg_cvr = gzip.compress(
        (
            "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID,BallotStyleID,"
            "Choice_1:Governor:Vote For=1:Cand A\n"
            "1,1,1,1,10,BS10,1\n"
        ).encode("utf-8")
    )
    pw_cvr = gzip.compress(
        (
            "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID,BallotStyleID,"
            "Choice_1:Governor:Vote For=1:Cand B\n"
            "1,1,1,2,10,BS10,1\n"
        ).encode("utf-8")
    )
    unmatched_cvr = gzip.compress(
        (
            "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID,BallotStyleID,"
            "Choice_1:Governor:Vote For=1:Cand C\n"
            "1,1,1,3,10,BS10,1\n"
        ).encode("utf-8")
    )
    ess_cvr = gzip.compress(
        ("Cast Vote Record,Precinct,Ballot Style,Governor\n1,10,BS10,ESS Candidate\n").encode(
            "utf-8"
        )
    )
    dom_cvr = gzip.compress(
        (
            "5.11.1.0,2024 General Election,,,,,,\n"
            ",,,,,,Governor,Governor\n"
            ",,,,,,Dom Cand A,Dom Cand B\n"
            "CvrNumber,TabulatorNum,BatchId,RecordId,CountingGroup,PrecinctPortion,DEM,REP\n"
            "1,1,1,1,Absentee,10,1,0\n"
        ).encode("utf-8")
    )
    wasco_2020_cvr = gzip.compress(
        (
            "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID,BallotStyleID,"
            "Choice_1:Governor:Vote For=1:Cand W20\n"
            "1,1,1,10,,BS01,1\n"
        ).encode("utf-8")
    )
    wasco_untagged_cvr = gzip.compress(
        (
            "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID,BallotStyleID,"
            "Choice_1:Governor:Vote For=1:Cand WU\n"
            "1,1,1,11,101,BS01,1\n"
        ).encode("utf-8")
    )

    blobs = {
        pg_cvr_key: pg_cvr,
        pg_pct_key: pg_pct,
        pw_cvr_key: pw_cvr,
        pw_pct_key: pw_pct,
        bare_pct_key: bare_pct,
        year_bare_pct_key: year_bare_pct,
        unmatched_cvr_key: unmatched_cvr,
        ess_cvr_key: ess_cvr,
        dom_cvr_key: dom_cvr,
        wasco_2020_cvr_key: wasco_2020_cvr,
        wasco_untagged_cvr_key: wasco_untagged_cvr,
        wasco_2020_pct_key: wasco_2020_pct,
        wasco_2022_pct_key: wasco_2022_pct,
    }
    client = _MockR2Client(blobs)

    def _row(rk: str, group: str, route: str = "cvr_canonical") -> dict[str, Any]:
        return {
            "r2_key": rk,
            "sha256": _sha(blobs[rk]),
            "stored_bytes": len(blobs[rk]),
            "source_group": group,
            "route": route,
            "detected_format": "csv",
            "license_class": "open_academic_civic",
            "source_trust": "unverified_third_party_mirror",
        }

    cvr_rows = [
        _row(pg_cvr_key, "cb_multi"),
        _row(pw_cvr_key, "cb_multi"),
        _row(unmatched_cvr_key, "cb_multi"),
        _row(ess_cvr_key, "non_cb_vendors"),
        _row(dom_cvr_key, "non_cb_vendors"),
        _row(wasco_2020_cvr_key, "cb_election_match"),
        _row(wasco_untagged_cvr_key, "cb_election_ambig"),
    ]
    sidecar_rows = [
        _row(pg_pct_key, "sidecars", "tabular"),
        _row(pw_pct_key, "sidecars", "tabular"),
        _row(bare_pct_key, "sidecars", "tabular"),
        _row(year_bare_pct_key, "sidecars", "tabular"),
        _row(wasco_2020_pct_key, "sidecars", "tabular"),
        _row(wasco_2022_pct_key, "sidecars", "tabular"),
    ]

    stage_dir = tmp_path / "stage_cb_harden"
    stage_dir.mkdir(parents=True)
    rep = run_cvr_family(
        cvr_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        catalog_rows=[*cvr_rows, *sidecar_rows],
    )
    assert rep["processed_files"] == 7

    # 1. Multi-word counties stay isolated; bare/2020_precincts never broadcast to rock_island!
    multi_pq = stage_dir / "silver" / "v1" / "cvr_canonical" / "cb_multi.parquet"
    multi_df = pd.read_parquet(multi_pq)
    assert set(multi_df.loc[multi_df["source_r2_key"] == pg_cvr_key, "precinct_name"]) == {
        "Prince George 10"
    }
    assert set(multi_df.loc[multi_df["source_r2_key"] == pw_cvr_key, "precinct_name"]) == {
        "Prince William 10"
    }
    assert set(multi_df.loc[multi_df["source_r2_key"] == unmatched_cvr_key, "precinct_name"]) == {
        "10"
    }
    assert bare_pct_key not in client.downloads
    assert year_bare_pct_key not in client.downloads

    # 2. Non-ClearBallot ES&S & Dominion CVRs MUST NOT be overwritten by ClearBallot sidecars!
    non_cb_pq = stage_dir / "silver" / "v1" / "cvr_canonical" / "non_cb_vendors.parquet"
    non_cb_df = pd.read_parquet(non_cb_pq)
    assert set(non_cb_df.loc[non_cb_df["source_r2_key"] == ess_cvr_key, "vendor_format"]) == {
        "ess_cvr_csv"
    }
    assert set(non_cb_df.loc[non_cb_df["source_r2_key"] == ess_cvr_key, "precinct_name"]) == {"10"}
    assert set(non_cb_df.loc[non_cb_df["source_r2_key"] == dom_cvr_key, "vendor_format"]) == {
        "dominion_csv_4row"
    }
    assert set(non_cb_df.loc[non_cb_df["source_r2_key"] == dom_cvr_key, "precinct_name"]) == {"10"}
    non_cb_rec = json.loads(Path(str(non_cb_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert "clearballot_precinct_sidecar_keys" not in non_cb_rec["extra_meta"]
    assert pg_pct_key not in non_cb_rec["raw_sha256"]
    assert pw_pct_key not in non_cb_rec["raw_sha256"]

    # 3. Election-matched sidecar picks 2020_wasco.precincts; ambiguous untagged CVR fails closed!
    e_match_pq = stage_dir / "silver" / "v1" / "cvr_canonical" / "cb_election_match.parquet"
    e_match_df = pd.read_parquet(e_match_pq)
    assert set(e_match_df["precinct_name"]) == {"Wasco 2020 Pct 101"}
    e_match_rec = json.loads(Path(str(e_match_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert e_match_rec["extra_meta"]["clearballot_precinct_sidecar_keys"] == [wasco_2020_pct_key]
    assert e_match_rec["raw_sha256"][wasco_2020_pct_key] == _sha(wasco_2020_pct)

    e_ambig_pq = stage_dir / "silver" / "v1" / "cvr_canonical" / "cb_election_ambig.parquet"
    e_ambig_df = pd.read_parquet(e_ambig_pq)
    assert set(e_ambig_df["precinct_name"]) == {"101"}
    e_ambig_rec = json.loads(Path(str(e_ambig_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert "clearballot_precinct_sidecar_keys" not in e_ambig_rec["extra_meta"]

    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]


def test_is_fvap_evag_xml_row_rejects_generic_xml() -> None:
    assert (
        _is_fvap_evag_xml_row(
            {"r2_key": "raw/misc/clarity_export.xml", "detected_format": "xml", "vendor_hint": ""}
        )
        is False
    )
    assert _is_fvap_evag_xml_row({"r2_key": "raw/misc/clarity_export.xml"}) is False
    assert (
        _is_fvap_evag_xml_row({"r2_key": "raw/fvap_evag/VA_offices.xml", "detected_format": "xml"})
        is True
    )
    assert (
        _is_fvap_evag_xml_row({"r2_key": "raw/other/offices.xml", "vendor_hint": "fvap_evag_xml"})
        is True
    )
    assert (
        _is_fvap_evag_xml_row({"r2_key": "raw/fvap_evag/summary.csv", "detected_format": "csv"})
        is False
    )


def test_empty_or_corrupt_hard_blocked_even_when_remapped() -> None:
    mo_boone = "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz"
    for q_reason in ("empty_or_corrupt", "probe_empty_or_corrupt_header"):
        row = {
            "r2_key": mo_boone,
            "route": "quarantine_empty_or_corrupt",
            "quarantine_reason": q_reason,
            "license_class": "open_academic_civic",
        }
        ok, reason = _is_row_admissible(row, extra_quarantine={})
        assert ok is False
        assert reason
        assert _effective_silver_route(row) == "quarantine_empty_or_corrupt"

    ok_ext, ext_reason = _is_row_admissible(
        {"r2_key": mo_boone, "route": "cvr_canonical", "license_class": "open_academic_civic"},
        extra_quarantine={mo_boone: "empty_or_corrupt"},
    )
    assert ok_ext is False
    assert "empty_or_corrupt" in ext_reason


def test_ordinary_two_sheet_election_excel_not_misclassified_as_crystal_reports(
    tmp_path: Path,
) -> None:
    for idx, sheet_names in enumerate((("Summary", "Precincts"), ("Sheet1", "Sheet2"))):
        wb = openpyxl.Workbook()
        ws1 = wb.active
        assert ws1 is not None
        ws1.title = sheet_names[0]
        ws1.append(["2024 General Election Official Results"])
        ws1.append(["County", "Registered Voters", "Ballots Cast", "Turnout"])
        ws1.append(["Ada", "10000", "7500", "75.0%"])
        ws1.append(["Canyon", "8000", "6000", "75.0%"])

        ws2 = wb.create_sheet(sheet_names[1])
        ws2.append(["2024 General Election Official Results"])
        ws2.append(["Precinct", "Registered Voters", "Ballots Cast", "Candidate A"])
        ws2.append(["P01", "500", "400", "220"])
        ws2.append(["P02", "600", "450", "260"])

        xlsx_path = tmp_path / f"normal_election_{idx}.xlsx"
        wb.save(xlsx_path)
        assert is_crystal_reports_precinct_workbook(xlsx_path) is False

    # Confirm run_tabular_cluster_family emits ordinary tabular Excel columns (not Crystal schema).
    normal_bytes = (tmp_path / "normal_election_0.xlsx").read_bytes()
    key = "raw/tier1_id/id_2024_general_results.xlsx"
    client = _MockR2Client({key: normal_bytes})
    stage_dir = tmp_path / "stage_normal_xlsx"
    stage_dir.mkdir(parents=True)
    rep = run_tabular_cluster_family(
        [
            {
                "r2_key": key,
                "sha256": _sha(normal_bytes),
                "stored_bytes": len(normal_bytes),
                "source_group": "tier1_id",
                "header_sig": "id_normal",
                "route": "excel",
                "detected_format": "xlsx",
                "license_class": "public_domain_state",
            }
        ],
        family="excel",
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 1
    out_pq = stage_dir / "silver" / "v1" / "excel" / "tier1_id__id_normal.parquet"
    df = pd.read_parquet(out_pq)
    assert "page_sheet" not in df.columns
    assert "registered_voters" in df.columns
    assert "ballots_cast" in df.columns


def test_header_row_index_preserved_in_strict_csv_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "State,Year,Report\n"
        "\n"
        "Generated,2024,Official\n"
        "county,precinct,votes\n"
        "Ada,P1,100\n"
        "Canyon,P2,250\n"
    )
    df_txt, stats_txt = read_csv_text_strict(
        text, r2_key="raw/id/banner.csv", delimiter=",", header_row_index=3
    )
    assert list(df_txt.columns) == ["county", "precinct", "votes"]
    assert len(df_txt) == 2
    assert stats_txt["banner_rows"] == 2
    assert stats_txt["blank_rows"] == 1
    assert stats_txt["header_rows"] == 1

    # Raw bytes with banner/blank rows + high-byte C1 char (0x81).
    raw_c1 = (
        b"State,Year,Report\n"
        b"\n"
        b"Generated,2024,Official\n"
        b"county,precinct,votes\n"
        b"Ada,P1\x81,100\n"
        b"Canyon,P2,250\n"
    )
    df_bytes, stats_bytes = read_csv_bytes_strict(
        raw_c1, r2_key="raw/id/banner_c1.csv", delimiter=",", header_row_index=3
    )
    assert list(df_bytes.columns) == ["county", "precinct", "votes"]
    assert len(df_bytes) == 2
    assert stats_bytes["banner_rows"] == 2
    assert stats_bytes["blank_rows"] == 1

    # Force read_delimited_text_checked to fail so _read_delimited_bytes MUST execute the
    # read_csv_bytes_strict(..., header_row_index=3) fallback path!
    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise pd.errors.ParserError("forced fallback to strict CSV reader")

    monkeypatch.setattr(
        "r2_silver_intake.cli.normalize_r2_silver.read_delimited_text_checked", _boom
    )
    df_fb, stats_fb = _read_delimited_bytes(
        raw_c1,
        delimiter=",",
        header_row_index=3,
        r2_key="raw/id/banner_c1.csv",
        return_stats=True,
    )
    assert list(df_fb.columns) == ["county", "precinct", "votes"]
    assert len(df_fb) == 2
    assert stats_fb["banner_rows"] == 2
    assert stats_fb["blank_rows"] == 1


def test_source_prefixed_provenance_excluded_from_empty_to_null_norm(tmp_path: Path) -> None:
    evag_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ElectionOffices state="VA">\n'
        "  <ElectionOffice>\n"
        "    <JurisdictionName>Fairfax County</JurisdictionName>\n"
        "    <Notes>   </Notes>\n"
        "  </ElectionOffice>\n"
        "  <ElectionOffice>\n"
        "    <JurisdictionName>Arlington County</JurisdictionName>\n"
        "    <Notes>Main Office</Notes>\n"
        "  </ElectionOffice>\n"
        "</ElectionOffices>\n"
    ).encode("utf-8")
    evag_key = "raw/fvap_evag/VA_empty_prov.xml"
    client = _MockR2Client({evag_key: evag_xml})
    stage_dir = tmp_path / "stage_evag_prov"
    stage_dir.mkdir(parents=True)
    rep = run_tabular_cluster_family(
        [
            {
                "r2_key": evag_key,
                "sha256": _sha(evag_xml),
                "stored_bytes": len(evag_xml),
                "source_group": "",
                "header_sig": "evag_prov",
                "route": "tabular",
                "detected_format": "xml",
                "vendor_hint": "fvap_evag_xml",
                "license_class": "public_domain_federal",
                "source_trust": "",
            }
        ],
        family="tabular",
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 1
    out_pq = stage_dir / "silver" / "v1" / "tabular" / "misc__evag_prov.parquet"
    df = pd.read_parquet(out_pq)
    # Data column whitespace becomes SQL NULL, while provenance columns remain non-null strings.
    assert pd.isna(df.loc[0, "notes"])
    assert df.loc[0, "source_group"] == "fvap_evag"
    assert df.loc[0, "source_trust"] == "official_or_primary"
    audit = audit_silver_directory(
        stage_dir / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    assert not any(
        w["gate"] == "tabular_empty_string_null_masking" for w in audit["p1_warnings"]
    ), audit["p1_warnings"]
