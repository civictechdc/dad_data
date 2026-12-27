"""Offline unit tests & negative controls for ``normalize_r2_private_enclave.py`` (Wave 4E)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from typing import Any
import zipfile

import openpyxl
import pandas as pd
import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli.normalize_r2_private_enclave import (
    ENCLAVE_CLASSIFICATION,
    PRIVATE_SILVER_PREFIX,
    build_parser,
    run_private_enclave_normalization,
    select_private_enclave_targets,
)
from r2_silver_intake.common import receipt_path_for, verify_parquet_receipt
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.adapters.geojson import GEOJSON_FEATURES_COLUMNS
from r2_silver_intake.intake.oracle import KNOWN_MISLABELED_MIRROR_KEYS


class _FakeR2Client:
    """In-memory R2 client double tracking downloads & verifying zero leaks on uploads."""

    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
        self.download_calls: list[str] = []
        self.uploaded_files: dict[str, bytes] = {}
        self.uploaded_jsons: dict[str, Any] = {}

    def download_to_file(self, key: str, dest_path: Path) -> None:
        self.download_calls.append(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        raw = src_path.read_bytes()
        self.uploaded_files[key] = raw
        return hashlib.sha256(raw).hexdigest(), hashlib.md5(raw).hexdigest(), len(raw)

    def put_json(self, key: str, payload: Any) -> bytes:
        assert_no_private_leaks(payload, label=key)
        self.uploaded_jsons[key] = payload
        return json.dumps(payload).encode("utf-8")


def _split_into_parts(
    base_key: str,
    payload: bytes,
    n_parts: int,
    *,
    license_class: str = "private_browser_or_terms_restricted",
    route: str = "quarantine_pii_restricted",
    source_group: str = "5f_voter_roll",
    source_trust: str = "official_or_primary",
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    """Split ``payload`` into ``n_parts`` `.partNNN` blobs and schema_catalog rows."""
    step = max(1, (len(payload) + n_parts - 1) // n_parts)
    chunks = [payload[i : i + step] for i in range(0, len(payload), step)]
    while len(chunks) < n_parts:
        chunks.append(b"")
    if len(chunks) > n_parts:
        chunks[n_parts - 1] = b"".join(chunks[n_parts - 1 :])
        chunks = chunks[:n_parts]

    rows: list[dict[str, Any]] = []
    blobs: dict[str, bytes] = {}
    for idx, chunk in enumerate(chunks):
        rk = f"{base_key}.part{idx:03d}"
        blobs[rk] = chunk
        rows.append(
            {
                "r2_key": rk,
                "sha256": hashlib.sha256(chunk).hexdigest(),
                "stored_bytes": len(chunk),
                "license_class": license_class,
                "quarantine_reason": "",
                "route": route,
                "source_group": source_group,
                "source_trust": source_trust,
                "vendor_hint": "",
                "columns_json": "[]",
                "pii_columns_json": "[]",
            }
        )
    return rows, blobs


def _single_row(
    r2_key: str,
    payload: bytes,
    *,
    license_class: str = "private_browser_or_terms_restricted",
    route: str = "quarantine_pii_restricted",
    source_group: str = "private_enclave",
    source_trust: str = "official_or_primary",
    columns: list[str] | None = None,
    vendor_hint: str = "",
) -> dict[str, Any]:
    return {
        "r2_key": r2_key,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "stored_bytes": len(payload),
        "license_class": license_class,
        "quarantine_reason": "",
        "route": route,
        "source_group": source_group,
        "source_trust": source_trust,
        "vendor_hint": vendor_hint,
        "columns_json": json.dumps(columns or []),
        "pii_columns_json": "[]",
        "delimiter": "",
        "header_row_index": 0,
        "encoding": "",
    }


def _build_real_shapefile_zip_bytes(tmp_path: Path) -> bytes:
    """Build a real EPSG:3857 ESRI Shapefile ZIP via DuckDB spatial GDAL driver."""
    duckdb_bin = shutil.which("duckdb")
    assert duckdb_bin is not None, "duckdb CLI must be on PATH for shapefile GIS tests"
    shp_dir = tmp_path / "src_shp"
    shp_dir.mkdir(parents=True, exist_ok=True)
    shp_path = shp_dir / "pa_2024_precincts.shp"
    sql = (
        "LOAD spatial;\n"
        "SET geometry_always_xy = true;\n"
        "COPY (\n"
        "  SELECT\n"
        "    1 AS fid,\n"
        "    '42003-001' AS geoid20,\n"
        "    'Allegheny Precinct 1' AS precinct_name,\n"
        "    'Jane Editor' AS editor,\n"
        "    '412-555-0100' AS phone,\n"
        "    ST_GeomFromText('POLYGON((-8571600 4707400, -8571500 4707400, "
        "-8571500 4707500, -8571600 4707500, -8571600 4707400))') AS geom\n"
        f") TO '{shp_path.resolve()}' "
        "WITH (FORMAT GDAL, DRIVER 'ESRI Shapefile', SRS 'EPSG:3857');\n"
    )
    proc = subprocess.run(
        [duckdb_bin, "-no-init", "-dark-mode"],
        input=sql,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"DuckDB shapefile creation failed: {proc.stderr}"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for f in sorted(shp_dir.iterdir()):
            zf.write(f, arcname=f"pa_2024/{f.name}")
    shutil.rmtree(shp_dir, ignore_errors=True)
    return buf.getvalue()


def _build_xlsx_bytes(rows: list[list[Any]], sheet_name: str = "Rollup") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet_name
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_selection_filter_exclusions_and_inclusions() -> None:
    """Verify PPMF, skip_already_parquet, mislabeled mirrors, and Wave 4C rescues are excluded."""
    known_mislabel_key = next(iter(KNOWN_MISLABELED_MIRROR_KEYS))

    records: list[dict[str, Any]] = [
        # INCLUDED: private_browser_or_terms_restricted single file
        {
            "r2_key": "raw/tier-bc-harvests/5g_browser/nv_washoe_daily_mail_cure_agg/day1.csv",
            "stored_bytes": 2048,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "nv_washoe_daily_mail_cure_agg",
        },
        # INCLUDED: private_browser_or_terms_restricted chunked archive (2 parts)
        {
            "r2_key": "raw/tier-bc-harvests/5f_voter_roll/pa_voter_file/Statewide.zip.part000",
            "stored_bytes": 1024,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "pa_voter_file",
        },
        {
            "r2_key": "raw/tier-bc-harvests/5f_voter_roll/pa_voter_file/Statewide.zip.part001",
            "stored_bytes": 1024,
            "license_class": "private_browser_or_terms_restricted",
            "route": "skip_ballot_image_parts",
            "source_group": "pa_voter_file",
        },
        # INCLUDED: non-private quarantine_pii_restricted row where classify_pii_columns is False
        {
            "r2_key": "raw/fetched-tier-bc/tier1_nc/provisional_20241105.txt",
            "stored_bytes": 4096,
            "license_class": "public_domain_state",
            "route": "quarantine_pii_restricted",
            "source_group": "tier1_nc",
            "columns_json": json.dumps(["county_desc", "voter_reg_num", "first_name", "last_name"]),
        },
        # INCLUDED: non-private quarantine_pii_restricted with hard-block donor path
        {
            "r2_key": "raw/fetched-tier-bc/tier4_serp_ny/ny_socrata_contributions_2024.csv",
            "stored_bytes": 8192,
            "license_class": "public_domain_state",
            "route": "quarantine_pii_restricted",
            "source_group": "ny_socrata",
            "columns_json": json.dumps(["filer_id", "donor_name", "amount"]),
        },
        # EXCLUDED: Wave 4C already-rescued false positive (statutory voter_id flag on law dataset)
        {
            "r2_key": "raw/fetched-tier-bc/w7a_law_in_force/jloffredo_state_laws.csv",
            "stored_bytes": 4096,
            "license_class": "open_academic_civic",
            "route": "quarantine_pii_restricted",
            "source_group": "w7a_law_in_force",
            "columns_json": json.dumps(["state_abbr", "year", "general_voterid"]),
        },
        # EXCLUDED: synthetic Census DAS PPMF20_*_PER (both single and chunked)
        {
            "r2_key": "raw/fetched-tier-bc/census/PPMF20_8_PER_06.csv.gz",
            "stored_bytes": 1000,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "census",
        },
        {
            "r2_key": "raw/fetched-tier-bc/census/das_ppmf_replicate_2020.zip.part000",
            "stored_bytes": 1000,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "census",
        },
        # EXCLUDED: skip_already_parquet
        {
            "r2_key": "companions-cache/eavs_big_harvests/5f_voter_roll/already_done.parquet",
            "stored_bytes": 1000,
            "license_class": "private_browser_or_terms_restricted",
            "route": "skip_already_parquet",
            "source_group": "5f_voter_roll",
        },
        # EXCLUDED: KNOWN_MISLABELED_MIRROR_KEYS
        {
            "r2_key": known_mislabel_key,
            "stored_bytes": 1000,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "votedatabase_cvr_mirror",
        },
        # EXCLUDED: sidecar manifests/receipts
        {
            "r2_key": "raw/tier-bc-harvests/5f_voter_roll/pa_voter_file/Statewide.zip.parts.json",
            "stored_bytes": 256,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "pa_voter_file",
        },
        {
            "r2_key": (
                "raw/tier-bc-harvests/5f_voter_roll/pa_voter_file/Statewide.zip.manifest.json"
            ),
            "stored_bytes": 256,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "pa_voter_file",
        },
        {
            "r2_key": "raw/tier-bc-harvests/5f_voter_roll/pa_voter_file/Statewide.zip.sha256.json",
            "stored_bytes": 256,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "pa_voter_file",
        },
        # EXCLUDED: non-contiguous chunk gap (missing part001)
        {
            "r2_key": "raw/tier-bc-harvests/5f_voter_roll/broken.zip.part000",
            "stored_bytes": 1024,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "5f_voter_roll",
        },
        {
            "r2_key": "raw/tier-bc-harvests/5f_voter_roll/broken.zip.part002",
            "stored_bytes": 1024,
            "license_class": "private_browser_or_terms_restricted",
            "route": "quarantine_pii_restricted",
            "source_group": "5f_voter_roll",
        },
        # EXCLUDED: normal public non-quarantined row (should be ignored completely)
        {
            "r2_key": "raw/core-and-tier-a/eavs_2024.csv",
            "stored_bytes": 1024,
            "license_class": "public_domain_federal",
            "route": "tabular",
            "source_group": "eavs_core_tier_a",
        },
    ]

    chunked, singles, excluded = select_private_enclave_targets(records, max_archive_gib=3.0)

    assert [a.base_key for a in chunked] == [
        "raw/tier-bc-harvests/5f_voter_roll/pa_voter_file/Statewide.zip"
    ]
    assert [p.part_index for p in chunked[0].parts] == [0, 1]

    single_keys = {r["r2_key"] for r in singles}
    assert single_keys == {
        "raw/tier-bc-harvests/5g_browser/nv_washoe_daily_mail_cure_agg/day1.csv",
        "raw/fetched-tier-bc/tier1_nc/provisional_20241105.txt",
        "raw/fetched-tier-bc/tier4_serp_ny/ny_socrata_contributions_2024.csv",
    }

    excl_by_key = {e["r2_key"]: e["reason"] for e in excluded}
    assert excl_by_key["raw/fetched-tier-bc/census/PPMF20_8_PER_06.csv.gz"] == (
        "excluded_synthetic_ppmf"
    )
    assert excl_by_key["raw/fetched-tier-bc/census/das_ppmf_replicate_2020.zip"] == (
        "excluded_synthetic_ppmf"
    )
    assert (
        excl_by_key["companions-cache/eavs_big_harvests/5f_voter_roll/already_done.parquet"]
        == "control_or_cache_prefix"
    )
    assert excl_by_key[known_mislabel_key].startswith("known_mislabeled:")
    assert excl_by_key["raw/fetched-tier-bc/w7a_law_in_force/jloffredo_state_laws.csv"] == (
        "already_rescued_in_public_silver"
    )
    assert excl_by_key["raw/tier-bc-harvests/5f_voter_roll/broken.zip"].startswith(
        "missing_part_indices:[1]"
    )
    # Public non-quarantined row is not admitted and not polluting excluded.
    assert "raw/core-and-tier-a/eavs_2024.csv" not in single_keys
    assert "raw/core-and-tier-a/eavs_2024.csv" not in excl_by_key


def test_end_to_end_chunked_voter_roll_zip_duckdb_cleanup_and_resume(tmp_path: Path) -> None:
    """Stream chunked PA Statewide.zip via DuckDB -> silver_private/v1/tabular with full columns."""
    # Include accented Latin-1 name + unescaped double quote inside tab-delimited row to prove
    # zero silent row drops on real-world voter rolls!
    csv_bytes = (
        "voter_id\tfirst_name\tlast_name\tcounty\tstatus\n"
        '1001\tAlice\tO"CONNOR\tAllegheny\tActive\n'
        "1002\tJos\xe9\tNu\xf1ez\tPhiladelphia\tActive\n"
        "1003\tGrace\tHopper\tBucks\tInactive\n"
    ).encode("latin-1")

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("allegheny_FVE_2024.txt", csv_bytes)
        zf.writestr("README.txt", "PA voter file documentation notes\n")

    base_key = "raw/tier-bc-harvests/5f_voter_roll/pa_voter_file/Statewide.zip"
    part_rows, blobs = _split_into_parts(
        base_key,
        zip_buf.getvalue(),
        n_parts=2,
        source_group="pa_voter_file",
    )
    client = _FakeR2Client(blobs)

    catalog = run_private_enclave_normalization(
        part_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
        resume=False,
    )

    assert catalog["enclave_classification"] == ENCLAVE_CLASSIFICATION
    assert catalog["silver_prefix"] == PRIVATE_SILVER_PREFIX
    assert catalog["summary"]["processed_chunked_archives"] == 1
    assert catalog["summary"]["failed_chunked_archives"] == 0
    assert_no_private_leaks(catalog, label="catalog")

    # Strictly separated prefix: NO public silver/v1/ outputs created!
    assert not (tmp_path / "silver").exists()

    # Temp chunk workspace completely cleaned up!
    assert not list(tmp_path.glob("priv_chunk_*"))

    tab_pqs = list((tmp_path / "silver_private" / "v1" / "tabular").glob("priv_tab_*.parquet"))
    assert len(tab_pqs) == 1
    pq_path = tab_pqs[0]
    rec_path = receipt_path_for(pq_path)
    assert rec_path.is_file()

    # Verify receipt integrity, enclave stamp, DuckDB extractor, and zero private path leaks!
    rec = verify_parquet_receipt(pq_path)
    assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
    assert rec["silver_prefix"] == PRIVATE_SILVER_PREFIX
    assert rec["silver_r2_key"].startswith("silver_private/v1/tabular/priv_tab_")
    assert rec["extra_meta"]["extractor"] == "duckdb_read_csv"
    assert_no_private_leaks(rec, label="voter_receipt")

    # Verify full high-signal enclave voter columns & all 3 rows preserved!
    df = pd.read_parquet(pq_path)
    for col in (
        "voter_id",
        "first_name",
        "last_name",
        "county",
        "status",
        "_source_r2_key",
        "_source_sha256",
    ):
        assert col in df.columns
    assert len(df) == 3
    assert set(df["first_name"].tolist()) == {"Alice", "José", "Grace"}
    assert set(df["county"].tolist()) == {"Allegheny", "Philadelphia", "Bucks"}
    assert (df["_source_r2_key"] == base_key).all()

    # Verify --resume idempotency: zero additional downloads on second run!
    first_downloads = list(client.download_calls)
    assert len(first_downloads) == 2

    catalog_resume = run_private_enclave_normalization(
        part_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
        resume=True,
    )
    assert catalog_resume["summary"]["resumed_chunked_archives"] == 1
    assert catalog_resume["summary"]["processed_chunked_archives"] == 0
    assert client.download_calls == first_downloads

    # Negative control: tamper with receipt SHA -> --resume MUST re-verify and regenerate!
    tampered = json.loads(rec_path.read_text(encoding="utf-8"))
    tampered["parquet_sha256"] = "0" * 64
    rec_path.write_text(json.dumps(tampered, indent=2) + "\n", encoding="utf-8")

    catalog_rebuilt = run_private_enclave_normalization(
        part_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
        resume=True,
    )
    assert catalog_rebuilt["summary"]["processed_chunked_archives"] == 1
    assert len(client.download_calls) == 4
    rebuilt_rec = verify_parquet_receipt(pq_path)
    assert rebuilt_rec["parquet_sha256"] != "0" * 64


def test_end_to_end_private_rdh_shapefile_zip_and_esri_json(tmp_path: Path) -> None:
    """Private RDH shapefile ZIP + Esri JSON -> WGS84 ``silver_private/v1/geojson/``."""
    shp_zip_bytes = _build_real_shapefile_zip_bytes(tmp_path)
    shp_key = (
        "raw/tier-bc-harvests/precinct_rdh/"
        "elections_results_precinct_boundaries_2024/pa_2024_precincts.zip"
    )

    esri_payload = json.dumps(
        {
            "spatialReference": {"wkid": 102100, "latestWkid": 3857},
            "features": [
                {
                    "attributes": {
                        "OBJECTID": 42,
                        "PRECINCT": "WV-01",
                        "editor": "GIS Admin",
                    },
                    "geometry": {"x": -8950000.0, "y": 4650000.0},
                }
            ],
        }
    ).encode("utf-8")
    esri_key = "raw/tier-bc-harvests/5e_precinct_gis/WV_Election_Precincts_2026.json"

    rows = [
        _single_row(shp_key, shp_zip_bytes, source_group="precinct_rdh"),
        _single_row(esri_key, esri_payload, source_group="5e_precinct_gis"),
    ]
    client = _FakeR2Client({shp_key: shp_zip_bytes, esri_key: esri_payload})

    catalog = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=2,
        keep_local=True,
    )

    assert catalog["summary"]["processed_single_files"] == 2
    assert catalog["summary"]["failed_single_files"] == 0
    assert not list(tmp_path.glob("priv_single_*"))
    assert not (tmp_path / "silver").exists()

    gis_pqs = sorted((tmp_path / "silver_private" / "v1" / "geojson").glob("priv_gis_*.parquet"))
    assert len(gis_pqs) == 2

    for pq_path in gis_pqs:
        rec = verify_parquet_receipt(pq_path)
        assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
        assert rec["silver_prefix"] == PRIVATE_SILVER_PREFIX
        assert_no_private_leaks(rec, label=pq_path.name)

        gdf = pd.read_parquet(pq_path)
        assert tuple(gdf.columns) == GEOJSON_FEATURES_COLUMNS
        assert len(gdf) == 1
        assert bool(gdf.loc[0, "coords_valid"]) is True
        # Confirm reprojection from EPSG:3857 meters into WGS84 degrees!
        assert -100.0 < float(gdf.loc[0, "centroid_lon"]) < -70.0
        assert 35.0 < float(gdf.loc[0, "centroid_lat"]) < 42.0
        # Confirm private enclave did NOT drop/block attributes like editor or phone!
        props = json.loads(str(gdf.loc[0, "properties_json"]))
        assert "editor" in props


def test_end_to_end_private_cvr_zip_strictly_aggregated_zero_ballot_ids(tmp_path: Path) -> None:
    """Private CVR ZIP -> ``silver_private/v1/cvr_canonical/`` (zero raw ballot IDs)."""
    cvr_lines = [
        "Cast Vote Record,Precinct,Ballot Style,UniqueBallotSerial,US President,Local Bond"
    ]
    for i in range(60):
        pres = "Alice" if i < 35 else ("Undervote" if i < 45 else "Bob")
        # Leave half of Local Bond cells blank to verify zero fabricated undervotes!
        bond = "Yes" if i % 2 == 0 else ""
        cvr_lines.append(f"{i + 1},Pct-101,Style-A,BALLOT-{800000 + i},{pres},{bond}")

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("G20CVR_export.csv", "\n".join(cvr_lines) + "\n")

    rk = "raw/tier-bc-harvests/w3_cvr/travis_2020g_G20CVR_h.zip"
    rows = [_single_row(rk, zip_buf.getvalue(), source_group="w3_cvr")]
    client = _FakeR2Client({rk: zip_buf.getvalue()})

    catalog = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
    )

    assert catalog["summary"]["processed_single_files"] == 1
    assert not (tmp_path / "silver").exists()

    cvr_pqs = list(
        (tmp_path / "silver_private" / "v1" / "cvr_canonical").glob("priv_cvr_*.parquet")
    )
    assert len(cvr_pqs) == 1
    pq_path = cvr_pqs[0]
    rec = verify_parquet_receipt(pq_path)
    assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
    assert rec["silver_prefix"] == PRIVATE_SILVER_PREFIX
    assert_no_private_leaks(rec, label=pq_path.name)

    cdf = pd.read_parquet(pq_path)
    assert tuple(cdf.columns) == CVR_CANONICAL_COLUMNS
    # Strictly aggregated: ZERO ballot serial columns or high-cardinality ID contests!
    assert "UniqueBallotSerial" not in set(cdf["contest_name"].tolist())
    assert "Cast Vote Record" not in set(cdf["contest_name"].tolist())
    assert not cdf["reconciled_vs_official"].any()

    pres_df = cdf.loc[cdf["contest_name"] == "US President"]
    votes_by_sel = dict(zip(pres_df["selection_name"], pres_df["votes"], strict=True))
    assert votes_by_sel == {"Alice": 35, "UNDERVOTE": 10, "Bob": 15}

    bond_df = cdf.loc[cdf["contest_name"] == "Local Bond"]
    assert dict(zip(bond_df["selection_name"], bond_df["votes"], strict=True)) == {"Yes": 30}


def test_dat_magic_byte_dispatch_census_pl_and_utf16_text(tmp_path: Path) -> None:
    """Verify .dat magic-byte dispatch (text CSV + XLSX + ZIP), Census *geo2020.pl, and UTF-16."""
    # 1. Text pipe-delimited .dat file
    text_dat_bytes = b"county|registered_voters|mail_cured\nWayne|500000|120\nOakland|400000|85\n"
    text_dat_key = "raw/tier-bc-harvests/5g_browser/mi_wa_va_county_rollup/mi_rollup.dat"

    # 2. XLSX workbook disguised as .dat (PK\x03\x04 + xl/workbook.xml)
    xlsx_dat_bytes = _build_xlsx_bytes(
        [
            ["county", "precinct_count", "mail_ballots"],
            ["King", 2500, 910000],
            ["Pierce", 900, 320000],
        ]
    )
    xlsx_dat_key = "raw/tier-bc-harvests/5g_browser/mi_wa_va_county_rollup/wa_rollup.dat"

    # 2b. ZIP archive disguised as .dat (PK\x03\x04 without xl/workbook.xml)
    zip_dat_buf = io.BytesIO()
    with zipfile.ZipFile(zip_dat_buf, "w") as zf:
        zf.writestr("va_counties.csv", "county,ballots\nFairfax,420000\nLoudoun,190000\n")
    zip_dat_key = "raw/tier-bc-harvests/5g_browser/mi_wa_va_county_rollup/va_bundle.dat"

    # 3. Census PL ZIP containing geo2020.pl + population segment (must extract ONLY geo!)
    pl_zip_buf = io.BytesIO()
    with zipfile.ZipFile(pl_zip_buf, "w") as zf:
        zf.writestr(
            "gageo2020.pl",
            "PLST|GA|750|00|00|000|0000|0000001|7500000US13121|13121\n"
            "PLST|GA|750|00|00|000|0000|0000002|7500000US13089|13089\n",
        )
        zf.writestr("ga000012020.pl", "PLST|GA|000|00001|0000001|999999|888888\n")
    pl_zip_key = "raw/tier-bc-harvests/precinct_block_weights_2020/ga2020.pl.zip"

    # 4. UTF-16 BOM + rare stray NUL byte (< 1% density) provisional voter text file
    utf16_str = (
        "county\tvoter_reg_num\tfirst_name\tlast_name\tstatus\n"
        "Wake\tNC001\tA\x00lice\tSmith\tCounted\n"
        "Durham\tNC002\tBob\tJones\tCounted\n"
        "Mecklenburg\tNC003\tCarol\tLee\tRejected\n"
    )
    utf16_bytes = utf16_str.encode("utf-16")
    utf16_key = "raw/fetched-tier-bc/tier1_nc/provisional_20241105.txt"

    blobs = {
        text_dat_key: text_dat_bytes,
        xlsx_dat_key: xlsx_dat_bytes,
        zip_dat_key: zip_dat_buf.getvalue(),
        pl_zip_key: pl_zip_buf.getvalue(),
        utf16_key: utf16_bytes,
    }
    rows = [
        _single_row(text_dat_key, text_dat_bytes, source_group="mi_wa_va_county_rollup"),
        _single_row(xlsx_dat_key, xlsx_dat_bytes, source_group="mi_wa_va_county_rollup"),
        _single_row(zip_dat_key, zip_dat_buf.getvalue(), source_group="mi_wa_va_county_rollup"),
        _single_row(pl_zip_key, pl_zip_buf.getvalue(), source_group="precinct_block_weights_2020"),
        _single_row(
            utf16_key,
            utf16_bytes,
            license_class="public_domain_state",
            route="quarantine_pii_restricted",
            source_group="tier1_nc",
            columns=["county", "voter_reg_num", "first_name", "last_name", "status"],
        ),
    ]
    client = _FakeR2Client(blobs)

    catalog = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=2,
        keep_local=True,
    )

    assert catalog["summary"]["processed_single_files"] == 5
    assert catalog["summary"]["failed_single_files"] == 0
    assert_no_private_leaks(catalog, label="dat_catalog")

    tab_pqs = sorted((tmp_path / "silver_private" / "v1" / "tabular").glob("priv_tab_*.parquet"))
    assert len(tab_pqs) == 6

    by_source: dict[str, list[pd.DataFrame]] = {}
    by_member: dict[str, pd.DataFrame] = {}
    for pq_path in tab_pqs:
        rec = verify_parquet_receipt(pq_path)
        assert rec["receipt_version"] == "silver_receipt.v2"
        assert rec["visibility"] == "private"
        assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
        assert rec["silver_prefix"] == PRIVATE_SILVER_PREFIX
        assert_no_private_leaks(rec, label=pq_path.name)
        df = pd.read_parquet(pq_path)
        if "_source_r2_key" in df.columns:
            src_k = str(df["_source_r2_key"].iloc[0])
            by_source.setdefault(src_k, []).append(df)
        else:
            src_k = str(rec["source_urls"][0]).split("/", 3)[-1]
            by_source.setdefault(src_k, []).append(df)
            by_member[str(rec["extra_meta"]["source_member"])] = df
            cons = rec["conservation"]
            assert cons["archive_members_total"] == 2
            assert cons["archive_members_ingested"] == 2
            assert cons["archive_members_skipped"] == 0

    # Verify pipe-delimited .dat
    assert len(by_source[text_dat_key][0]) == 2
    assert set(by_source[text_dat_key][0]["county"].tolist()) == {"Wayne", "Oakland"}

    # Verify XLSX-disguised-as-.dat read via calamine
    assert len(by_source[xlsx_dat_key][0]) == 2
    assert set(by_source[xlsx_dat_key][0]["county"].tolist()) == {"King", "Pierce"}

    # Verify ZIP-disguised-as-.dat unpacked cleanly
    assert len(by_source[zip_dat_key][0]) == 2
    assert set(by_source[zip_dat_key][0]["county"].tolist()) == {"Fairfax", "Loudoun"}

    # Verify Census PL streamed BOTH gageo2020.pl AND ga000012020.pl with 2/2 member conservation
    assert set(by_member.keys()) == {"gageo2020.pl", "ga000012020.pl"}
    assert len(by_member["gageo2020.pl"]) == 2
    assert len(by_member["ga000012020.pl"]) == 1

    # Verify UTF-16 BOM + stray NUL decoded cleanly with full enclave columns preserved
    u16_df = by_source[utf16_key][0]
    assert len(u16_df) == 3
    assert u16_df.loc[0, "first_name"] == "Alice"
    assert u16_df.loc[0, "voter_reg_num"] == "NC001"


def _build_minimal_pdf_bytes(lines: list[str]) -> bytes:
    """Create a valid minimal 1-page PDF 1.4 document readable by Poppler pdftotext."""
    escaped = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines]
    stream_cmds = ["BT", "/F1 10 Tf", "36 740 Td", "14 TL"]
    for idx, ln in enumerate(escaped):
        stream_cmds.append(f"({ln}) Tj" if idx == 0 else f"T* ({ln}) Tj")
    stream_cmds.append("ET")
    stream_bytes = ("\n".join(stream_cmds) + "\n").encode("latin-1")

    objs: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        (
            f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def test_private_pdf_tar_gz_records_pii_flagged_without_blocking(tmp_path: Path) -> None:
    """Private PDFs inside .tar.gz emit priv_pdf_summary + priv_pdf_tables with enclave stamp."""
    pdf_bytes = _build_minimal_pdf_bytes(
        [
            "2026 Bandera County Audit & Exit Checklist Summary",
            "Precinct Name          Ballots Cast     Hand Count     Variance",
            "Precinct 101                  1,250          1,250            0",
            "Precinct 102                    890            889            1",
        ]
    )
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="audits/bandera_2026_audit.pdf")
        info.size = len(pdf_bytes)
        tf.addfile(info, io.BytesIO(pdf_bytes))

    rk = "raw/tier-bc-harvests/5g_browser/tx_bandera_2026_results_and_audits.tar.gz"
    rows = [_single_row(rk, tar_buf.getvalue(), source_group="tx_bandera")]
    client = _FakeR2Client({rk: tar_buf.getvalue()})

    catalog = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
    )

    assert catalog["summary"]["processed_single_files"] == 1
    pdf_dir = tmp_path / "silver_private" / "v1" / "pdf_reports"
    sum_pq = pdf_dir / "priv_pdf_summary.parquet"
    tbl_pq = pdf_dir / "priv_pdf_tables.parquet"
    assert sum_pq.is_file()
    assert tbl_pq.is_file()

    sum_rec = verify_parquet_receipt(sum_pq)
    tbl_rec = verify_parquet_receipt(tbl_pq)
    assert sum_rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
    assert tbl_rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
    assert_no_private_leaks(sum_rec, label="pdf_sum_rec")
    assert_no_private_leaks(tbl_rec, label="pdf_tbl_rec")

    sum_df = pd.read_parquet(sum_pq)
    tbl_df = pd.read_parquet(tbl_pq)
    assert len(sum_df) == 1
    assert bool(sum_df.loc[0, "pii_flagged"]) is True
    assert int(sum_df.loc[0, "table_rows_extracted"]) == 2
    assert len(tbl_df) == 2
    assert set(tbl_df["label_col"].tolist()) == {"Precinct 101", "Precinct 102"}


def test_large_single_utf16_csv_streams_via_duckdb_with_zero_temp_leaks(tmp_path: Path) -> None:
    """Single CSV > threshold with UTF-16 BOM + stray NUL streams via transcode + DuckDB CLI."""
    utf16_payload = (
        "voter_id\tfirst_name\tlast_name\tcounty\n"
        "NC100\tA\x00lice\tSmith\tWake\n"
        "NC101\tBob\tJones\tDurham\n"
        "NC102\tCarol\tLee\tMecklenburg\n"
    ).encode("utf-16")
    rk = "raw/tier-bc-harvests/5f_voter_roll/nc_absentee_agg/absentee_20241105.txt"
    rows = [_single_row(rk, utf16_payload, source_group="nc_absentee_agg")]
    client = _FakeR2Client({rk: utf16_payload})

    catalog = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
        duckdb_csv_threshold_bytes=16,
    )

    assert catalog["summary"]["processed_single_files"] == 1
    assert not list(tmp_path.glob("priv_single_*"))
    tab_pqs = list((tmp_path / "silver_private" / "v1" / "tabular").glob("priv_tab_*.parquet"))
    assert len(tab_pqs) == 1
    rec = verify_parquet_receipt(tab_pqs[0])
    assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
    assert rec["extra_meta"]["extractor"] == "duckdb_read_csv"
    df = pd.read_parquet(tab_pqs[0])
    assert len(df) == 3
    assert set(df["first_name"].tolist()) == {"Alice", "Bob", "Carol"}
    assert (df["_source_r2_key"] == rk).all()


def test_headerless_multi_county_fl_zip_merges_all_members_without_row_drops(
    tmp_path: Path,
) -> None:
    """Headerless multi-county FL-style ZIPs merge ALL members with zero row drops."""
    # Build 20 headerless county TSV members (> 16 to exercise multi-batch cluster flushing)
    # including unescaped nickname quotes and an all-text row 5 that previously fooled header
    # sniffing into skipping rows 0..4.
    zip1_buf = io.BytesIO()
    expected_rows_1 = 0
    with zipfile.ZipFile(zip1_buf, "w") as zf:
        for idx in range(20):
            code = f"C{idx:02d}"
            cname = f"County{idx:02d}"
            lines = [
                f"{code}\t{cname}\t9546\t08/14/2012\t2012 Primary Election\t101\t"
                f"101 Civic Center\t2236\t208\t867\t1161\tUS Senator\t \t120001\t"
                f"Times Over Voted\t\t0\t901\t0",
                f"{code}\t{cname}\t9546\t08/14/2012\t2012 Primary Election\t101\t"
                f"101 Civic Center\t2236\t208\t867\t1161\tUS Senator\t \t120001\t"
                f'Jane "J.D." Candidate\tREP\t111374199\t57690\t{10 + idx}',
                f"{code}\t{cname}\t9546\t08/14/2012\t2012 Primary Election\t102\t"
                f"102 Library Hall\t1500\t100\t700\t700\tUS Senator\t \t120001\t"
                f"Alex Alpha\tDEM\t111374200\t57691\t{20 + idx}",
                f"{code}\t{cname}\t9546\t08/14/2012\t2012 Primary Election\t102\t"
                f"102 Library Hall\t1500\t100\t700\t700\tUS Senator\t \t120001\t"
                f"Sam Beta\tNOP\t111374201\t57692\t{30 + idx}",
                f"{code}\t{cname}\t9546\t08/14/2012\t2012 Primary Election\t103\t"
                f"103 Main Gym\t1200\t90\t600\t510\tUS Senator\t \t120001\t"
                f"Pat Gamma\tREP\t111374202\t57693\t{40 + idx}",
                f"{code}\t{cname}\t9546\t08/14/2012\t2012 Primary Election\t103\t"
                f"East Community Center\t1200\t90\t600\t510\tUS Senator\tDistrict One\t120001\t"
                f"Morgan Delta\tDEM\t111374203\t57694\t{50 + idx}",
            ]
            zf.writestr(f"{code}_PctResults20120814.txt", ("\n".join(lines) + "\n").encode("utf-8"))
            expected_rows_1 += len(lines)

    # Second ZIP: 18 headerless counties + 1 recount member WITH the official 19-col header.
    # All 19 members must unify into ONE Parquet adopting the named header columns!
    zip2_buf = io.BytesIO()
    expected_rows_2 = 0
    with zipfile.ZipFile(zip2_buf, "w") as zf:
        for idx in range(18):
            code = f"D{idx:02d}"
            cname = f"DistrictCounty{idx:02d}"
            lines = [
                f"{code}\t{cname}\t10282\t11/08/2016\t2016 General Election\t1\t"
                f"Precinct One\t1000\t400\t400\t200\tPresident\t \t100000\t"
                f"Candidate A\tDEM\t0\t65001\t{100 + idx}",
                f"{code}\t{cname}\t10282\t11/08/2016\t2016 General Election\t1\t"
                f"Precinct One\t1000\t400\t400\t200\tPresident\t \t100000\t"
                f"Candidate B\tREP\t0\t65002\t{110 + idx}",
            ]
            zf.writestr(f"{code}_PctResults20161108.txt", ("\n".join(lines) + "\n").encode("utf-8"))
            expected_rows_2 += len(lines)
        recount_lines = [
            "CountyCode\tCountyName\tElectionNumber\tElectionDate\tElectionName\t"
            "Precinct\tPollingLocation\tReVoters\tRegDem\tRegRep\tRegOth\tContestName\t"
            "DistrictName\tContestID\tCanName\tCanParty\tVoterID\tCanAcct\tCanVotes",
            "IND\tIndian River\t10282\t11/08/2016\t2016 General Election\t1\t"
            "Hall One\t500\t200\t200\t100\tLocal Measure\t \t730030\tYes\tNOP\t0\t1\t250",
            "IND\tIndian River\t10282\t11/08/2016\t2016 General Election\t1\t"
            "Hall One\t500\t200\t200\t100\tLocal Measure\t \t730030\tNo\tNOP\t0\t2\t210",
        ]
        zf.writestr(
            "IND_PctResults20161108_Recount.txt",
            ("\n".join(recount_lines) + "\n").encode("utf-8"),
        )
        expected_rows_2 += len(recount_lines) - 1  # Exclude real header line

    rk1 = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2012_2018/precinctlevelelectionresults2012pri.zip"
    )
    rk2 = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2012_2018/precinctlevelelectionresults2016gen.zip"
    )
    rows = [
        _single_row(rk1, zip1_buf.getvalue(), source_group="st_fl_precinct_results_zips"),
        _single_row(rk2, zip2_buf.getvalue(), source_group="st_fl_precinct_results_zips"),
    ]
    client = _FakeR2Client({rk1: zip1_buf.getvalue(), rk2: zip2_buf.getvalue()})

    catalog = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
    )

    assert catalog["summary"]["processed_single_files"] == 2
    assert catalog["summary"]["failed_single_files"] == 0
    tab_pqs = sorted((tmp_path / "silver_private" / "v1" / "tabular").glob("priv_tab_*.parquet"))
    # Exactly ONE unified Parquet per ZIP (NOT 20+ fragmented __sig8 files)!
    assert len(tab_pqs) == 2

    by_src: dict[str, tuple[pd.DataFrame, dict[str, Any]]] = {}
    for pq_path in tab_pqs:
        rec = verify_parquet_receipt(pq_path)
        assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
        for req_k in ("sha256", "parquet_sha256", "md5", "bytes", "size_bytes", "rows"):
            assert req_k in rec
        assert rec["sha256"] == rec["parquet_sha256"]
        assert rec["bytes"] == rec["size_bytes"]
        assert rec["rows"] == rec["row_count"]
        assert_no_private_leaks(rec, label=pq_path.name)
        df = pd.read_parquet(pq_path)
        by_src[str(df["_source_r2_key"].iloc[0])] = (df, rec)

    df1, rec1 = by_src[rk1]
    assert len(df1) == expected_rows_1
    assert df1["_source_member"].nunique() == 20
    assert rec1["extra_meta"]["member_parts_merged"] == 20
    assert [f"col_{i}" for i in range(19)] == [
        c for c in df1.columns if not c.startswith("_source_")
    ]
    assert 'Jane "J.D." Candidate' in set(df1["col_14"].tolist())

    df2, rec2 = by_src[rk2]
    assert len(df2) == expected_rows_2
    assert df2["_source_member"].nunique() == 19
    assert rec2["extra_meta"]["member_parts_merged"] == 19
    assert "county_code" in df2.columns
    assert "county_name" in df2.columns
    assert "can_votes" in df2.columns
    assert set(df2["county_code"].tolist()) == {f"D{i:02d}" for i in range(18)} | {"IND"}


def test_voter_roll_csv_xlsx_and_swdb_blocked_from_cvr_routed_to_tabular(tmp_path: Path) -> None:
    """Voter-roll CSV/XLSX under CVR mirrors & CA SWDB CVR-reg ZIP route to tabular, NEVER CVR."""
    # 1. Synthetic dummy voter-roll / ballot-return CSV.gz inside votedatabase_cvr_mirror!
    vr_csv = (
        "COUNTY,VOTER_ID,LAST_NAME,FIRST_NAME,MIDDLE_NAME,YOB,GENDER,PARTY,PHONE,"
        "PRECINCT,BALLOT_STYLE,RES_ADDRESS,RES_CITY,RES_STATE,RES_ZIP,"
        "MAIL_BALLOT_SENT_DATE,MAIL_BALLOT_RECEIVE_DATE,VOTE_METHOD\n"
        "ExampleCo,V-0001,ExampleLastA,ExampleFirstA,M,1980,F,DEM,555-0101,"
        "PCT-01,STYLE-1,100 Sample Ave,Testville,CO,81401,2022-06-06,2022-06-14,Mail\n"
        "ExampleCo,V-0002,ExampleLastB,ExampleFirstB,K,1975,M,REP,555-0102,"
        "PCT-02,STYLE-2,200 Sample Blvd,Testville,CO,81401,2022-06-06,2022-06-18,Mail\n"
        "ExampleCo,V-0003,ExampleLastC,ExampleFirstC,,1992,U,UNA,555-0103,"
        "PCT-01,STYLE-1,300 Sample Rd,Testville,CO,81401,,,In Person\n"
    ).encode("utf-8")
    vr_gz = gzip.compress(vr_csv)
    vr_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/"
        "2022_primaries/ca/synthetic__ReturnLog_2022_Primary_001.csv.gz"
    )

    # 2. Synthetic dummy removed-voters XLSX under votedatabase_cvr_mirror!
    rm_xlsx = _build_xlsx_bytes(
        [
            ["First Name", "Last Name", "Middle Name", "Date of Birth", "Status Reason"],
            ["DummyA", "SampleA", "J", "1970-01-01", "Moved"],
            ["DummyB", "SampleB", "R", "1985-05-15", "Deceased"],
        ],
        sheet_name="Removed",
    )
    rm_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/"
        "2022_primaries/fl/synthetic__Removed_List_2022.xlsx"
    )

    # 3. Synthetic CA SWDB County Voter Registration ("CVR") demographic aggregate ZIP
    swdb_buf = io.BytesIO()
    with zipfile.ZipFile(swdb_buf, "w") as zf:
        zf.writestr(
            "state_g24_CVR_by_g24_srprec.csv",
            "COUNTY,SRPREC,TOTREG,DEM,REP,AIP,DCL,DEMF1824,DEMM1824\n"
            "01,000100,1200,700,200,50,250,40,35\n"
            "01,000200,900,500,180,30,190,25,22\n",
        )
    swdb_key = (
        "raw/fetched-tier-bc/p2/st_ca_swdb_svra/"
        "ca_swdb_g24_sor_vbm_modes_srprec/state_g24_CVR_by_g24_srprec.zip"
    )

    rows = [
        _single_row(vr_key, vr_gz, source_group="votedatabase_cvr_mirror/2022_primaries/ca"),
        _single_row(rm_key, rm_xlsx, source_group="votedatabase_cvr_mirror/2022_primaries/fl"),
        _single_row(
            swdb_key,
            swdb_buf.getvalue(),
            source_group="st_ca_swdb_svra/ca_swdb_g24_sor_vbm_modes_srprec",
        ),
    ]
    client = _FakeR2Client({vr_key: vr_gz, rm_key: rm_xlsx, swdb_key: swdb_buf.getvalue()})

    catalog = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
    )

    assert catalog["summary"]["processed_single_files"] == 3
    assert catalog["summary"]["failed_single_files"] == 0

    # CRITICAL: ZERO files routed to cvr_canonical!
    cvr_dir = tmp_path / "silver_private" / "v1" / "cvr_canonical"
    assert not list(cvr_dir.glob("*.parquet")) if cvr_dir.exists() else True

    tab_pqs = sorted((tmp_path / "silver_private" / "v1" / "tabular").glob("priv_tab_*.parquet"))
    assert len(tab_pqs) == 3

    by_src: dict[str, pd.DataFrame] = {}
    for pq_path in tab_pqs:
        rec = verify_parquet_receipt(pq_path)
        assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
        assert rec["sha256"] == rec["parquet_sha256"]
        assert_no_private_leaks(rec, label=pq_path.name)
        df = pd.read_parquet(pq_path)
        by_src[str(df["_source_r2_key"].iloc[0])] = df

    assert len(by_src[vr_key]) == 3
    assert {"voter_id", "last_name", "first_name", "res_address", "yob"} <= set(
        by_src[vr_key].columns
    )
    assert len(by_src[rm_key]) == 2
    assert {"first_name", "last_name", "date_of_birth", "status_reason"} <= set(
        by_src[rm_key].columns
    )
    assert len(by_src[swdb_key]) == 2
    assert {"county", "srprec", "totreg", "dem", "rep"} <= set(by_src[swdb_key].columns)


def test_assert_no_private_leaks_and_cli_help_smoke() -> None:
    """Verify leak guard catches planted local paths and CLI --help exposes all required flags."""
    with pytest.raises(ValueError, match="Private path or secret leak"):
        assert_no_private_leaks(
            {"enclave_classification": ENCLAVE_CLASSIFICATION, "bad": "/Users/alice/secret.csv"},
            label="planted_leak",
        )

    parser = build_parser()
    parsed = parser.parse_args(
        [
            "--schema-catalog",
            "schema_catalog.parquet",
            "--stage-dir",
            "stage",
            "--max-rps",
            "1.2",
            "--workers",
            "2",
            "--resume",
            "--keep-local",
            "--max-archive-gib",
            "3.0",
            "--limit",
            "5",
        ]
    )
    assert parsed.max_rps == 1.2
    assert parsed.workers == 2
    assert parsed.resume is True
    assert parsed.keep_local is True
    assert parsed.max_archive_gib == 3.0
    assert parsed.limit == 5

    proc = subprocess.run(
        [sys.executable, "-m", "r2_silver_intake.cli.normalize_r2_private_enclave", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for flag in (
        "--schema-catalog",
        "--stage-dir",
        "--out-catalog",
        "--audit-json",
        "--eavs-data-dir",
        "--corpora-root",
        "--env-file",
        "--max-rps",
        "--workers",
        "--resume",
        "--keep-local",
        "--max-archive-gib",
        "--limit",
        "--r2-keys-file",
        "--clusters",
        "--only-stale",
    ):
        assert flag in proc.stdout


def test_nyc_candidacy_id_to_name_lookup_zip_and_sibling(tmp_path: Path) -> None:
    """NYC RCV CandidacyID_To_Name.xlsx resolves numeric IDs with 100% vote conservation."""
    lookup_bytes = _build_xlsx_bytes(
        [
            ["CandidacyID", "DefaultBallotName"],
            [217492, "Maya Wiley"],
            [217493, "Eric Adams"],
        ]
    )
    cvr_csv = (
        "Cast Vote Record,Precinct,Ballot Style,DEM Mayor Choice 1 of 2,DEM Mayor Choice 2 of 2\n"
        "1001,AD01 ED01,Style A,217492,217493\n"
        "1002,AD01 ED01,Style A,217493,undervote\n"
        "1003,AD01 ED01,Style A,217492,217493\n"
    ).encode("utf-8")

    # Case 1: lookup workbook bundled inside the RCV ZIP
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("2021P_CandidacyID_To_Name.xlsx", lookup_bytes)
        zf.writestr("2021P_CVR_Export.csv", cvr_csv)
    zip_key = "raw/tier-bc-harvests/nyc_rcv_2021/2021P_CVR_Final.zip"

    # Case 2: lookup workbook shipped as a sibling file in the same R2 directory
    sib_lu_key = "raw/tier-bc-harvests/nyc_rcv_sib/2021P_CandidacyID_To_Name.xlsx"
    sib_cvr_key = "raw/tier-bc-harvests/nyc_rcv_sib/2021P_CVR_Export.csv"

    blobs = {
        zip_key: zbuf.getvalue(),
        sib_lu_key: lookup_bytes,
        sib_cvr_key: cvr_csv,
    }
    rows = [
        _single_row(zip_key, blobs[zip_key], source_group="nyc_rcv_2021"),
        _single_row(sib_lu_key, blobs[sib_lu_key], source_group="nyc_rcv_sib"),
        _single_row(sib_cvr_key, blobs[sib_cvr_key], source_group="nyc_rcv_sib"),
    ]
    client = _FakeR2Client(blobs)
    catalog = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.1,
        workers=1,
        keep_local=True,
    )
    assert catalog["summary"]["failed_single_files"] == 0
    cvr_pqs = sorted((tmp_path / "silver_private" / "v1" / "cvr_canonical").glob("*.parquet"))
    assert len(cvr_pqs) == 2

    for pq_path in cvr_pqs:
        rec = verify_parquet_receipt(pq_path)
        assert rec["receipt_version"] == "silver_receipt.v2"
        assert rec["visibility"] == "private"
        cdf = pd.read_parquet(pq_path)
        sels = set(cdf["selection_name"].astype(str))
        assert "Maya Wiley" in sels
        assert "Eric Adams" in sels
        assert "217492" not in sels
        assert "217493" not in sels
        # Total ballot marks across 3 ballots x 2 ranks = 6
        assert int(cdf["votes"].sum()) == 6


def test_private_only_stale_rejects_stale_parser_version_and_records_nyc_meta(
    tmp_path: Path,
) -> None:
    """P0-2 & P2-1: non-tautological private --only-stale, sibling lookup w/ --r2-keys-file."""
    from r2_silver_intake.cli._runner_common import adapter_parser_version, stamp_silver_receipt_v2
    from r2_silver_intake.common import receipt_path_for

    lookup_bytes = _build_xlsx_bytes(
        [
            ["CandidacyID", "DefaultBallotName"],
            [217492, "Maya Wiley"],
            [217493, "Eric Adams"],
        ]
    )
    cvr_csv = (
        "Cast Vote Record,Precinct,Ballot Style,DEM Mayor Choice 1 of 2,DEM Mayor Choice 2 of 2\n"
        "1001,AD01 ED01,Style A,217492,217493\n"
    ).encode("utf-8")

    # Sibling lookup must be found even when --r2-keys-file selects ONLY the CVR file!
    sib_lu_key = "raw/tier-bc-harvests/nyc_rcv_sel/2021P_CandidacyID_To_Name.xlsx"
    sib_cvr_key = "raw/tier-bc-harvests/nyc_rcv_sel/2021P_CVR_Export.csv"
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("2021P_CandidacyID_To_Name.xlsx", lookup_bytes)
        zf.writestr("2021P_CVR_Export.csv", cvr_csv)
    zip_key = "raw/tier-bc-harvests/nyc_rcv_zip/2021P_CVR_Final.zip"

    blobs = {sib_lu_key: lookup_bytes, sib_cvr_key: cvr_csv, zip_key: zbuf.getvalue()}
    rows = [
        _single_row(sib_lu_key, blobs[sib_lu_key], source_group="nyc_rcv_sel"),
        _single_row(sib_cvr_key, blobs[sib_cvr_key], source_group="nyc_rcv_sel"),
        _single_row(zip_key, blobs[zip_key], source_group="nyc_rcv_zip"),
    ]
    client = _FakeR2Client(blobs)
    cat1 = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.01,
        workers=1,
        keep_local=True,
        allowed_r2_keys=frozenset({sib_cvr_key, zip_key}),
    )
    assert cat1["summary"]["processed_single_files"] == 2
    cvr_pqs = sorted((tmp_path / "silver_private" / "v1" / "cvr_canonical").glob("*.parquet"))
    assert len(cvr_pqs) == 2
    for pq_path in cvr_pqs:
        rec = verify_parquet_receipt(pq_path)
        assert rec["extra_meta"]["nyc_candidacy_lookup_size"] == 2
        assert rec["extra_meta"]["nyc_candidacy_ids_resolved"] >= 2
        cdf = pd.read_parquet(pq_path)
        assert "Maya Wiley" in set(cdf["selection_name"].astype(str))

    # Stamp one receipt with stale parser_version -> only_stale MUST reprocess it (no echo).
    stale_pq = cvr_pqs[0]
    stale_rec = json.loads(receipt_path_for(stale_pq).read_text(encoding="utf-8"))
    stamp_silver_receipt_v2(
        stale_pq,
        source_urls=stale_rec["source_urls"],
        entity_grain="voter_aggregate",
        raw_sha256=stale_rec["raw_input_sha256"],
        visibility="private",
        parser_version="private_cvr@0.0.1",
        adapter_id="private_cvr",
        silver_r2_key=stale_rec["silver_r2_key"],
        enclave_classification=ENCLAVE_CLASSIFICATION,
    )
    cat2 = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.01,
        workers=1,
        keep_local=True,
        allowed_r2_keys=frozenset({sib_cvr_key, zip_key}),
        only_stale=True,
    )
    assert cat2["summary"]["resumed_single_files"] == 1
    assert cat2["summary"]["processed_single_files"] == 1
    repaired_rec = verify_parquet_receipt(stale_pq)
    assert repaired_rec["parser_version"] == adapter_parser_version("private_cvr")


def test_private_small_csv_override_and_bad_rows_conservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-1: r2_key fires overrides.json on small private CSVs and preserves bad_rows stats."""
    from r2_silver_intake.cli import _runner_common as rc_mod
    from r2_silver_intake.intake.overrides import IntakeOverride

    rk = "raw/private/voter_bad_row.csv"
    raw_bytes = b"voter_id;county;status\n1;Adams;A\nBAD;EXTRA;COLS;HERE\n2;Baker;I\n"
    ov = IntakeOverride(
        match_r2_key=rk,
        match_glob=None,
        reason="test bad row allowance",
        delimiter=";",
        has_header=True,
        header_rows=None,
        sheet_roles={},
        bad_rows_allowed=2,
    )
    monkeypatch.setattr(
        rc_mod,
        "resolve_override",
        lambda key, overrides=None: ov if key == rk else None,
    )
    rows = [_single_row(rk, raw_bytes, source_group="priv_ov")]
    client = _FakeR2Client({rk: raw_bytes})
    cat = run_private_enclave_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        min_free_gib=0.01,
        workers=1,
        keep_local=True,
    )
    assert cat["summary"]["processed_single_files"] == 1
    tab_pqs = list((tmp_path / "silver_private" / "v1" / "tabular").glob("*.parquet"))
    assert len(tab_pqs) == 1
    rec = verify_parquet_receipt(tab_pqs[0])
    assert rec["conservation"]["bad_rows"] == 1
    assert rec["conservation"]["bad_rows_allowed"] == 2
    assert rec["conservation"]["raw_rows"] == 3
    assert rec["conservation"]["silver_rows"] == 2


def test_private_pdf_accumulator_writes_v2_receipt(tmp_path: Path) -> None:
    """P1-2: _flush_private_pdf_accumulator stamps full silver_receipt.v2 private metadata."""
    from r2_silver_intake.cli._runner_common import adapter_parser_version
    from r2_silver_intake.cli.normalize_r2_private_enclave import _flush_private_pdf_accumulator
    from r2_silver_intake.intake.adapters.pdf_tables import PdfExtractionResult

    pdf_res = PdfExtractionResult(
        summary={
            "source_r2_key": "raw/priv/doc.pdf",
            "source_sha256": "e" * 64,
            "source_group": "priv_pdf",
            "source_trust": "official_or_primary",
            "page_count": 1,
            "text_char_count": 120,
            "mean_chars_per_page": 120.0,
            "table_rows_extracted": 1,
            "numeric_tokens_extracted": 2,
            "needs_ocr": False,
            "pii_flagged": False,
            "status": "ok",
        },
        table_rows=[
            {
                "source_r2_key": "raw/priv/doc.pdf",
                "source_sha256": "e" * 64,
                "source_group": "priv_pdf",
                "page_num": 1,
                "row_index": 0,
                "row_text": "Adams 10 20",
                "numeric_values_json": "[10, 20]",
                "column_count": 3,
                "is_total_row": False,
            }
        ],
        needs_ocr=False,
        pii_flagged=False,
    )
    arts = _flush_private_pdf_accumulator(
        [pdf_res],
        stage_dir=tmp_path,
        bucket="bucket",
        client=None,
        upload=False,
        keep_local=True,
        resume=False,
    )
    assert len(arts) == 2
    for art in arts:
        pq_p = tmp_path / art["silver_r2_key"]
        rec = verify_parquet_receipt(pq_p)
        assert rec["receipt_version"] == "silver_receipt.v2"
        assert rec["visibility"] == "private"
        assert rec["adapter_id"] == "pdf_report"
        assert rec["parser_version"] == adapter_parser_version("pdf_report")
        assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
        assert rec["silver_r2_key"] == art["silver_r2_key"]
        assert rec["conservation"]["silver_rows"] == 1


def test_private_pdf_accumulator_over_200_resume_backfill_and_audit(tmp_path: Path) -> None:
    """Private PDF accumulator keeps >200 SHAs, deduplicates URLs, and heals capped receipts."""
    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
    from r2_silver_intake.cli.normalize_r2_private_enclave import _flush_private_pdf_accumulator
    from r2_silver_intake.intake.adapters.pdf_tables import PdfExtractionResult

    def _make_priv_pdf(idx: int) -> PdfExtractionResult:
        arch = "raw/priv_a.zip" if idx < 202 else "raw/priv_b.zip"
        rk = f"{arch}::doc_{idx:03d}.pdf"
        sha = f"{idx:064x}"
        has_tbl = idx % 25 == 0
        return PdfExtractionResult(
            summary={
                "source_r2_key": rk,
                "source_sha256": sha,
                "source_group": "priv_pdf",
                "source_trust": "official_or_primary",
                "page_count": 1,
                "text_char_count": 120,
                "mean_chars_per_page": 120.0,
                "table_rows_extracted": 1 if has_tbl else 0,
                "numeric_tokens_extracted": 2 if has_tbl else 0,
                "needs_ocr": False,
                "pii_flagged": False,
                "status": "ok",
            },
            table_rows=(
                [
                    {
                        "source_r2_key": rk,
                        "source_sha256": sha,
                        "source_group": "priv_pdf",
                        "page_num": 1,
                        "row_index": 0,
                        "row_text": f"Row {idx} 10 20",
                        "numeric_values_json": "[10, 20]",
                        "column_count": 3,
                        "is_total_row": False,
                    }
                ]
                if has_tbl
                else []
            ),
            needs_ocr=False,
            pii_flagged=False,
        )

    batch1 = [_make_priv_pdf(i) for i in range(205)]
    _flush_private_pdf_accumulator(
        batch1,
        stage_dir=tmp_path,
        bucket="bucket",
        client=None,
        upload=False,
        keep_local=True,
        resume=False,
    )
    sum_pq = tmp_path / "silver_private/v1/pdf_reports/priv_pdf_summary.parquet"
    tbl_pq = tmp_path / "silver_private/v1/pdf_reports/priv_pdf_tables.parquet"
    sum_rec1 = json.loads(receipt_path_for(sum_pq).read_text(encoding="utf-8"))
    tbl_rec1 = json.loads(receipt_path_for(tbl_pq).read_text(encoding="utf-8"))
    assert len(sum_rec1["raw_sha256"]) == 205
    assert len(tbl_rec1["raw_sha256"]) == 9
    assert sum_rec1["source_urls"] == [
        "r2://bucket/raw/priv_a.zip",
        "r2://bucket/raw/priv_b.zip",
    ]

    # Simulate pre-fix capped 200-key receipt while Parquet bytes + sha256 remain valid.
    capped = dict(sum_rec1)
    capped["raw_sha256"] = dict(list(sum_rec1["raw_sha256"].items())[:200])
    receipt_path_for(sum_pq).write_text(json.dumps(capped), encoding="utf-8")

    batch2 = [_make_priv_pdf(205 + i) for i in range(5)]
    _flush_private_pdf_accumulator(
        batch2,
        stage_dir=tmp_path,
        bucket="bucket",
        client=None,
        upload=False,
        keep_local=True,
        resume=True,
    )
    sum_rec2 = json.loads(receipt_path_for(sum_pq).read_text(encoding="utf-8"))
    assert len(sum_rec2["raw_sha256"]) == 210
    assert sum_rec2["raw_sha256"]["raw/priv_a.zip::doc_200.pdf"] == f"{200:064x}"
    assert sum_rec2["raw_sha256"]["raw/priv_b.zip::doc_209.pdf"] == f"{209:064x}"

    audit = audit_silver_directory(
        tmp_path / "silver_private/v1",
        visibility="private",
        require_receipts=True,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    assert audit["p0_failure_count"] == 0
