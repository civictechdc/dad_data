"""Offline unit tests & planted negative controls for ``normalize_r2_chunked.py``."""

from __future__ import annotations

import bz2
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tarfile
from typing import Any
import zipfile

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_chunked import (
    GEOJSON_CANONICAL_COLUMNS,
    SQLITE_AGG_COLUMNS,
    SQLITE_SCHEMA_SUMMARY_COLUMNS,
    build_parser,
    classify_chunked_archive,
    group_and_filter_chunked_archives,
    run_chunked_normalization,
)
from r2_silver_intake.common import receipt_path_for, verify_parquet_receipt
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS


class _FakeR2Client:
    """In-memory R2 client double tracking download calls for resume & integrity tests."""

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


def _split_into_part_records(
    base_key: str,
    payload: bytes,
    n_parts: int,
    *,
    start_idx: int = 0,
    license_class: str = "open_academic_civic",
    quarantine_reason: str = "",
    source_group: str = "tier_chunked",
    source_trust: str = "official_or_primary",
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    """Split ``payload`` into ``n_parts`` `.partNNN` blobs + matching schema_catalog rows."""
    step = max(1, (len(payload) + n_parts - 1) // n_parts)
    chunks = [payload[i : i + step] for i in range(0, len(payload), step)]
    while len(chunks) < n_parts:
        chunks.append(b"")
    if len(chunks) > n_parts:
        chunks[n_parts - 1] = b"".join(chunks[n_parts - 1 :])
        chunks = chunks[:n_parts]

    rows: list[dict[str, Any]] = []
    blobs: dict[str, bytes] = {}
    for offset, chunk in enumerate(chunks):
        part_num = start_idx + offset
        rk = f"{base_key}.part{part_num:03d}"
        blobs[rk] = chunk
        rows.append(
            {
                "r2_key": rk,
                "sha256": hashlib.sha256(chunk).hexdigest(),
                "stored_bytes": len(chunk),
                "license_class": license_class,
                "quarantine_reason": quarantine_reason,
                "route": "skip_ballot_image_parts",
                "source_group": source_group,
                "source_trust": source_trust,
                "vendor_hint": "",
            }
        )
    return rows, blobs


def test_grouping_numeric_order_gap_detection_rind_and_pii_exclusions() -> None:
    # 1. Valid 11-part archive (part000..part010) shuffled to verify numeric sort (0..10, not lex!)
    good_base = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ga/fulton_2024_cvr.zip"
    good_rows = [
        {
            "r2_key": f"{good_base}.part{i:03d}",
            "sha256": f"{i:064x}",
            "stored_bytes": 1024,
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "route": "skip_ballot_image_parts",
            "source_group": "votedatabase_cvr_mirror",
            "source_trust": "unverified_third_party_mirror",
        }
        for i in [10, 2, 0, 9, 1, 3, 8, 4, 7, 5, 6]
    ]
    # Add manifest & parts sidecars that MUST be ignored as standalone targets.
    sidecars = [
        {
            "r2_key": f"{good_base}.manifest.json",
            "stored_bytes": 200,
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "route": "skip_ballot_image_parts",
        },
        {
            "r2_key": f"{good_base}.parts.json",
            "stored_bytes": 200,
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "route": "skip_ballot_image_parts",
        },
    ]

    # 2. Gap negative control: part000, part001, part003 (missing part002 -> MUST fail closed!)
    gap_base = "raw/fetched-tier-bc/votedatabase_cvr_mirror/az/maricopa_2024_cvr.zip"
    gap_rows = [
        {
            "r2_key": f"{gap_base}.part{i:03d}",
            "stored_bytes": 512,
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "route": "skip_ballot_image_parts",
        }
        for i in (0, 1, 3)
    ]

    # 3. Planted RIND negative controls (tarrant, openstates_pgdump, PPMF20_8_PER, das_ppmf)
    rind_bases = [
        "raw/fetched-tier-bc/tx/tarrant_2024g_ballots.tar",
        "raw/fetched-tier-bc/leg/openstates_pgdump_2025.sql.gz",
        "raw/fetched-tier-bc/census/PPMF20_8_PER_06.csv.gz",
        "raw/fetched-tier-bc/census/das_ppmf_replicate_2020.zip",
    ]
    rind_rows = [
        {
            "r2_key": f"{bk}.part000",
            "stored_bytes": 1000,
            "license_class": "public_domain_federal",
            "quarantine_reason": "",
            "route": "skip_ballot_image_parts",
        }
        for bk in rind_bases
    ]

    # 4. Planted PII-restricted & quarantine_reason negative controls
    priv_rows = [
        {
            "r2_key": "raw/fetched-tier-bc/fl/voter_roll_dump.zip.part000",
            "stored_bytes": 1000,
            "license_class": "private_browser_or_terms_restricted",
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
        },
        {
            "r2_key": "raw/fetched-tier-bc/ga/quarantined_cvr.zip.part000",
            "stored_bytes": 1000,
            "license_class": "open_academic_civic",
            "quarantine_reason": "MISLABELED_STATE",
            "route": "quarantine_mislabel",
        },
    ]

    # 5. Oversized archive (> 3.0 GiB) negative control
    huge_rows = [
        {
            "r2_key": f"raw/fetched-tier-bc/ca/giant_cvr.zip.part{i:03d}",
            "stored_bytes": 2 * (1024**3),
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "route": "skip_ballot_image_parts",
        }
        for i in (0, 1)
    ]

    admitted, excluded = group_and_filter_chunked_archives(
        good_rows + sidecars + gap_rows + rind_rows + priv_rows + huge_rows,
        max_archive_gib=3.0,
    )

    assert len(admitted) == 1
    assert admitted[0].base_key == good_base
    assert [p.part_index for p in admitted[0].parts] == list(range(11))

    excl_by_key = {e["base_key"]: e["reason"] for e in excluded}
    assert excl_by_key[gap_base].startswith("missing_part_indices:[2]")
    assert excl_by_key["raw/fetched-tier-bc/tx/tarrant_2024g_ballots.tar"] == (
        "rind_tarrant_ballot_images"
    )
    assert excl_by_key["raw/fetched-tier-bc/leg/openstates_pgdump_2025.sql.gz"] == (
        "rind_openstates_pgdump"
    )
    assert excl_by_key["raw/fetched-tier-bc/census/PPMF20_8_PER_06.csv.gz"] == (
        "rind_census_das_ppmf"
    )
    assert excl_by_key["raw/fetched-tier-bc/census/das_ppmf_replicate_2020.zip"] == (
        "rind_census_das_ppmf"
    )
    assert excl_by_key["raw/fetched-tier-bc/fl/voter_roll_dump.zip"] == (
        "private_browser_or_terms_restricted"
    )
    assert excl_by_key["raw/fetched-tier-bc/ga/quarantined_cvr.zip"].startswith(
        "quarantine_reason:"
    )
    assert excl_by_key["raw/fetched-tier-bc/ca/giant_cvr.zip"] == "exceeds_max_archive_gib"


def test_category_classification_covers_all_six_families() -> None:
    cases = [
        ("raw/vdb/ga/fulton_2024_cvr.zip", "cvr"),
        ("raw/vdb/ca/Nevada_CA_2020_pdf.pdf", "cvr"),
        ("raw/tx/parker_cvr_pdf_14735.pdf", "cvr"),
        ("raw/fl_2012_2016_evid_5min_checkins/evid-db.sqlite3", "sqlite"),
        ("raw/gis/co_voting_districts_v1.geojson", "gis"),
        ("raw/gis/SBE_PRECINCTS_CENSUSBLOCKS_20251212.zip", "gis"),
        ("raw/gis/dra2020_vtd_data.zip", "gis"),
        ("raw/gis/tigerweb_sldl_2026_national.geojson", "gis"),
        ("raw/gis/ca2020.cd18.zip", "gis"),
        ("raw/gis/ca2020.cd19.zip", "gis"),
        ("raw/canvass/az_2024_canvass_tier20.tar", "canvass"),
        ("raw/canvass/az_2026_primary_tier20.tar", "canvass"),
        ("raw/canvass/sd_2024p_audits.tar.gz", "canvass"),
        ("raw/canvass/ut_county_canvass_pdfs_2024_2025.tar.gz", "canvass"),
        ("raw/canvass/tx_bexar_2026_official_results_and_audits.zip", "canvass"),
        ("raw/canvass/nealmcb_auditcenter_repo.zip", "canvass"),
        (
            "raw/ookla_county_broadband_speeds_2026q3/2026-07-01_performance_fixed_tiles.parquet",
            "parquet",
        ),
        ("raw/other/dallas_pehca_dem_runoff.zip", "other"),
        ("raw/other/citation-map-2026-09-30.csv.bz2", "other"),
        ("raw/other/WI_List_Maintenance_Replication_Data.zip", "other"),
        ("raw/other/kaplan_yuan_2020_aej_app_20180192/231469-V1.zip", "other"),
    ]
    for key, expected in cases:
        assert classify_chunked_archive(key) == expected, f"Mismatch for {key}"


def test_end_to_end_chunked_cvr_zip_reassembly_cleanup_and_resume(tmp_path: Path) -> None:
    # Build nested ZIP inside outer CVR ZIP with high-cardinality ID column + blank cells!
    inner_buf = io.BytesIO()
    ess_rows = [
        "Cast Vote Record,Precinct,Ballot Style,MysteryBallotSerial,US President,Local Bond"
    ]
    for i in range(60):
        # Alternate blank cells in Local Bond to confirm zero fabricated undervotes!
        bond_val = "Yes" if i % 2 == 0 else ""
        pres_val = "Alice" if i < 40 else ("Undervote" if i < 50 else "Bob")
        ess_rows.append(f"{i + 1},P01,BS1,SER-{90000 + i},{pres_val},{bond_val}")
    with zipfile.ZipFile(inner_buf, "w") as inner_zf:
        inner_zf.writestr("county_cvr.csv", "\n".join(ess_rows) + "\n")

    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w") as outer_zf:
        outer_zf.writestr("nested_batch.zip", inner_buf.getvalue())
        # Planted PII filename inside ZIP that MUST be ignored!
        outer_zf.writestr("Exit checklist.csv", "voter_id,voter_name\n1,Jane Doe\n")

    base_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ga/fulton_2024_cvr.zip"
    rows, blobs = _split_into_part_records(
        base_key,
        outer_buf.getvalue(),
        n_parts=3,
        source_group="votedatabase_cvr_mirror",
        source_trust="unverified_third_party_mirror",
    )
    client = _FakeR2Client(blobs)

    catalog = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        categories=["cvr"],
        min_free_gib=0.1,
        keep_local=True,
        resume=False,
    )

    assert catalog["summary"]["processed_archives"] == 1
    assert catalog["summary"]["failed_archives"] == 0
    assert len(client.download_calls) == 3

    # Verify strict stream-and-delete: ZERO temp directories or reassembled raw files left!
    assert list(tmp_path.glob("chunk_tmp_*")) == []
    assert list(tmp_path.rglob("reassembled_*")) == []

    # Verify exact CVR canonical Parquet contract, P0 guards, and receipt!
    cvr_pqs = list((tmp_path / "silver" / "v1" / "cvr_canonical").glob("chunk_cvr_*.parquet"))
    assert len(cvr_pqs) == 1
    cvr_pq = cvr_pqs[0]
    assert receipt_path_for(cvr_pq).is_file()
    verify_parquet_receipt(cvr_pq)

    df = pd.read_parquet(cvr_pq)
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    # High-cardinality serial column & metadata columns MUST be stripped!
    assert set(df["contest_name"]) == {"US President", "Local Bond"}
    # 60 President marks (40 Alice, 10 Undervote, 10 Bob) + 30 Local Bond marks (30 blank skipped!)
    assert int(df["votes"].sum()) == 90
    assert int(df.loc[df["contest_name"] == "Local Bond", "votes"].sum()) == 30
    assert int(df.loc[df["is_undervote"], "votes"].sum()) == 10
    assert (df["reconciled_vs_official"] == False).all()  # noqa: E712

    # Verify --resume skips re-downloading when output + receipt already exist!
    client.download_calls.clear()
    catalog_resume = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        categories=["cvr"],
        min_free_gib=0.1,
        keep_local=True,
        resume=True,
    )
    assert catalog_resume["summary"]["resumed_archives"] == 1
    assert client.download_calls == []


def test_end_to_end_chunked_geojson_duckdb_st_read_and_census_cd(tmp_path: Path) -> None:
    geojson_payload = json.dumps(
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": "co_vtd_001",
                    "properties": {
                        "vtd_name": "Denver 01",
                        "county": "Denver",
                        "last_edited_user": "staff_secret_editor",
                    },
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [-105.0, 39.7],
                                [-104.9, 39.7],
                                [-104.9, 39.8],
                                [-105.0, 39.8],
                                [-105.0, 39.7],
                            ]
                        ],
                    },
                },
                {
                    "type": "Feature",
                    "id": "co_vtd_002",
                    "properties": {
                        "vtd_name": "Boulder 02",
                        "county": "Boulder",
                        "last_edited_user": "staff_secret_editor",
                    },
                    "geometry": {"type": "Point", "coordinates": [-105.27, 40.01]},
                },
            ],
        }
    ).encode("utf-8")

    # Also build synthetic Census ca2020.cd18.zip with geo2020.cd18 + segment 00001!
    cd_buf = io.BytesIO()
    with zipfile.ZipFile(cd_buf, "w") as zf:
        zf.writestr("cageo2020.cd18", "CD118|CA|040|00|00|000|00|0000001|0400000US06|06\n")
        zf.writestr("ca000012020.cd18", "CD118|CA|000|00001|0000001|39538223|39538223\n")

    r_gj, b_gj = _split_into_part_records(
        "raw/gis/co_voting_districts_v1.geojson",
        geojson_payload,
        n_parts=2,
        source_group="gis_co",
    )
    r_cd, b_cd = _split_into_part_records(
        "raw/gis/ca2020.cd18.zip",
        cd_buf.getvalue(),
        n_parts=2,
        source_group="census_cd",
    )

    client = _FakeR2Client({**b_gj, **b_cd})
    catalog = run_chunked_normalization(
        r_gj + r_cd,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        categories=["gis"],
        min_free_gib=0.1,
        keep_local=True,
    )

    assert catalog["summary"]["processed_archives"] == 2
    assert list(tmp_path.glob("chunk_tmp_*")) == []

    gis_pqs = list((tmp_path / "silver" / "v1" / "geojson").glob("chunk_gis_*.parquet"))
    assert len(gis_pqs) == 1
    verify_parquet_receipt(gis_pqs[0])
    gdf = pd.read_parquet(gis_pqs[0])
    assert list(gdf.columns) == list(GEOJSON_CANONICAL_COLUMNS)
    assert len(gdf) == 2
    assert bool(gdf["coords_valid"].all()) is True
    # GIS PII editor audit field must be stripped from properties_json!
    assert all("last_edited_user" not in str(p) for p in gdf["properties_json"])
    assert all("Denver 01" in p or "Boulder 02" in p for p in gdf["properties_json"])

    # Verify ca2020.cd18.zip streamed BOTH cageo2020.cd18 and ca000012020.cd18 with v2 receipts!
    tab_pqs = sorted((tmp_path / "silver" / "v1" / "tabular").glob("chunk_tab_*.parquet"))
    assert len(tab_pqs) == 2
    by_seg = {}
    for tp in tab_pqs:
        rec = verify_parquet_receipt(tp)
        assert rec["receipt_version"] == "silver_receipt.v2"
        assert rec["visibility"] == "public"
        cons = rec["conservation"]
        assert cons["archive_members_total"] == 2
        assert cons["archive_members_ingested"] == 2
        assert cons["archive_members_skipped"] == 0
        by_seg[str(rec["extra_meta"]["segment_id"])] = pd.read_parquet(tp)
    assert set(by_seg.keys()) == {"geo2020", "seg00001"}
    assert len(by_seg["geo2020"]) == 1
    assert len(by_seg["seg00001"]) == 1


def test_end_to_end_chunked_sqlite_zero_pii_aggregation(tmp_path: Path) -> None:
    db_path = tmp_path / "source_evid.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE checkins (
                voter_id TEXT,
                voter_name TEXT,
                dob TEXT,
                street_address TEXT,
                county TEXT,
                precinct TEXT,
                election_date TEXT,
                checkin_time TEXT,
                status TEXT
            )
            """
        )
        conn.executemany(
            "INSERT INTO checkins VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "FL-99001",
                    "Jane SecretVoter",
                    "1981-04-12",
                    "123 Main St",
                    "Miami-Dade",
                    "PCT-101",
                    "2016-11-08",
                    "2016-11-08 07:11:10",
                    "EV",
                ),
                (
                    "FL-99002",
                    "John PrivateCitizen",
                    "1972-09-22",
                    "456 Oak Ave",
                    "Miami-Dade",
                    "PCT-101",
                    "2016-11-08",
                    "2016-11-08 07:14:55",
                    "EV",
                ),
                (
                    "FL-99003",
                    "Alice Confidential",
                    "1990-01-03",
                    "789 Pine Rd",
                    "Miami-Dade",
                    "PCT-101",
                    "2016-11-08",
                    "2016-11-08 07:15:02",
                    "EV",
                ),
                (
                    "FL-99004",
                    "Bob HiddenName",
                    "1965-11-30",
                    "321 Elm Blvd",
                    "Broward",
                    "PCT-202",
                    "2016-11-08",
                    "2016-11-08 08:02:00",
                    "ED",
                ),
            ],
        )
        # Pure PII voter lookup table: must NOT emit any rows into checkins_agg!
        conn.execute("CREATE TABLE voters_raw (voter_id TEXT, first_name TEXT, dob TEXT)")
        conn.execute("INSERT INTO voters_raw VALUES ('FL-99001', 'Jane', '1981-04-12')")
        conn.commit()
    finally:
        conn.close()

    raw_db_bytes = db_path.read_bytes()
    db_path.unlink()

    base_key = "raw/fetched-tier-bc/fl_2012_2016_evid_5min_checkins/evid-db.sqlite3"
    rows, blobs = _split_into_part_records(
        base_key, raw_db_bytes, n_parts=2, source_group="fl_evid"
    )
    client = _FakeR2Client(blobs)

    stage = tmp_path / "stage"
    catalog = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["sqlite"],
        min_free_gib=0.1,
        keep_local=True,
    )

    assert catalog["summary"]["processed_archives"] == 1
    assert list(stage.glob("chunk_tmp_*")) == []

    agg_pq = stage / "silver" / "v1" / "tabular" / "chunk_fl_evid_checkins_agg.parquet"
    sch_pq = stage / "silver" / "v1" / "tabular" / "chunk_fl_evid_schema_summary.parquet"
    assert agg_pq.is_file()
    assert sch_pq.is_file()
    verify_parquet_receipt(agg_pq)
    verify_parquet_receipt(sch_pq)

    agg_df = pd.read_parquet(agg_pq)
    assert list(agg_df.columns) == list(SQLITE_AGG_COLUMNS)
    # 2 voters in 07:10 bucket + 1 in 07:15 bucket + 1 in Broward 08:00 bucket = 3 rows, 4 total!
    assert len(agg_df) == 3
    assert int(agg_df["checkin_count"].sum()) == 4
    assert set(agg_df["time_bucket_5min"]) == {
        "2016-11-08 07:10:00",
        "2016-11-08 07:15:00",
        "2016-11-08 08:00:00",
    }

    sch_df = pd.read_parquet(sch_pq)
    assert list(sch_df.columns) == list(SQLITE_SCHEMA_SUMMARY_COLUMNS)
    raw_tbl_row = sch_df.loc[sch_df["table_name"] == "voters_raw"].iloc[0]
    assert bool(raw_tbl_row["aggregated_into_silver"]) is False
    assert int(raw_tbl_row["pii_col_excluded_count"]) == 3

    # CRITICAL PII ZERO-LEAK ASSERTION across ALL columns & serialized values of BOTH outputs!
    forbidden_tokens = [
        "voter_id",
        "voter_name",
        "dob",
        "street_address",
        "Jane SecretVoter",
        "John PrivateCitizen",
        "Alice Confidential",
        "Bob HiddenName",
        "FL-99001",
        "1981-04-12",
        "123 Main St",
    ]
    combined_dump = agg_df.to_json() + sch_df.to_json()
    for tok in forbidden_tokens:
        assert tok not in combined_dump, f"PII leak detected: {tok!r}"


def test_chunked_parquet_bz2_canvass_and_silver_blind_audit_pass(tmp_path: Path) -> None:
    # 1. Chunked Ookla Parquet (2 parts)
    ookla_tbl = pa.table(
        {
            "quadkey": pa.array(["032010", "032011"]),
            "avg_d_kbps": pa.array([150000, 95000]),
            "tests": pa.array([42, 19]),
        }
    )
    ookla_buf = io.BytesIO()
    pq.write_table(ookla_tbl, ookla_buf)
    r_pq, b_pq = _split_into_part_records(
        "raw/ookla_county_broadband_speeds_2026q3/2026-07-01_performance_fixed_tiles.parquet",
        ookla_buf.getvalue(),
        n_parts=2,
        source_group="ookla",
    )

    # 2. Chunked `.csv.bz2` (CourtListener citation-map)
    bz2_bytes = bz2.compress(b"citing_opinion_id,cited_opinion_id,depth\n100,200,1\nTotal,,\n")
    r_bz, b_bz = _split_into_part_records(
        "raw/other/citation-map-2026-09-30.csv.bz2",
        bz2_bytes,
        n_parts=2,
        source_group="courtlistener",
    )

    # 3. Chunked canvass `.tar.gz` with non-PII CSV (including subtotal row) + binary `.rds` skipped
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        csv_data = b"county,contest,votes\nMaricopa,Gov,1200\nGrand Total,,1200\n"
        ti = tarfile.TarInfo("results/az_2024_canvass.csv")
        ti.size = len(csv_data)
        tf.addfile(ti, io.BytesIO(csv_data))

        rds_data = b"\x00\x01\x02binary-stata-rds-blob"
        ti2 = tarfile.TarInfo("scripts/ignore_me.rds")
        ti2.size = len(rds_data)
        tf.addfile(ti2, io.BytesIO(rds_data))
    r_can, b_can = _split_into_part_records(
        "raw/canvass/az_2024_canvass_tier20.tar.gz",
        tar_buf.getvalue(),
        n_parts=2,
        source_group="tier20_az",
    )

    client = _FakeR2Client({**b_pq, **b_bz, **b_can})
    stage = tmp_path / "stage"
    catalog = run_chunked_normalization(
        r_pq + r_bz + r_can,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["parquet", "other", "canvass"],
        min_free_gib=0.1,
        keep_local=True,
    )

    assert catalog["summary"]["processed_archives"] == 3
    assert catalog["summary"]["failed_archives"] == 0
    assert (stage / "silver" / "v1" / "tabular" / "chunk_ookla_broadband_2026q3.parquet").is_file()

    # Verify subtotal row dropped in BOTH `.csv.bz2` and canvass `.tar.gz`!
    bz_pqs = list((stage / "silver" / "v1" / "tabular").glob("chunk_other_*.parquet"))
    assert len(bz_pqs) == 1
    assert len(pd.read_parquet(bz_pqs[0])) == 1

    can_pqs = list((stage / "silver" / "v1" / "tabular").glob("chunk_canvass_*.parquet"))
    assert len(can_pqs) == 1
    assert len(pd.read_parquet(can_pqs[0])) == 1

    # Verify zero private path leaks in catalog & every receipt!
    assert_no_private_leaks(catalog, label="chunked_catalog")
    for rec in (stage / "silver" / "v1").rglob("*.sha256.json"):
        assert_no_private_leaks(json.loads(rec.read_text(encoding="utf-8")), label=rec.name)

    # Full Phase 3 pre-pin blind audit MUST PASS with 0 P0 failures!
    audit_receipt = audit_silver_directory(stage / "silver" / "v1", sample_size=10, seed=42)
    assert audit_receipt["verdict"] == "PASS"
    assert audit_receipt["p0_failure_count"] == 0


def test_part_sha_mismatch_and_disk_headroom_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Corrupt part payload SHA-256 mismatch -> caught cleanly (zero partial Parquet emitted!)
    rows, blobs = _split_into_part_records(
        "raw/ookla_county_broadband_speeds_2026q3/sample.parquet",
        b"PAR1corrupt",
        n_parts=2,
    )
    rows[0]["sha256"] = "f" * 64  # planted wrong SHA-256
    client = _FakeR2Client(blobs)
    catalog = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path / "stage_sha",
        categories=["parquet"],
        min_free_gib=0.1,
    )
    assert catalog["summary"]["failed_archives"] == 1
    assert "SHA-256 mismatch" in catalog["archives"][0]["error"]
    assert list((tmp_path / "stage_sha").glob("chunk_tmp_*")) == []

    # 2. Disk headroom floor breach (< 25 GiB) -> fails closed BEFORE any download!
    def _low_disk(_path: Path, *, min_free_gib: float = 25.0) -> float:
        raise RuntimeError(f"Disk headroom floor breached: 10.00 GiB free < {min_free_gib:.2f} GiB")

    monkeypatch.setattr("r2_silver_intake.cli.normalize_r2_chunked.assert_disk_headroom", _low_disk)
    client.download_calls.clear()
    with pytest.raises(RuntimeError, match="Disk headroom floor breached"):
        run_chunked_normalization(
            rows,
            client=client,  # type: ignore[arg-type]
            stage_dir=tmp_path / "stage_disk",
            categories=["parquet"],
            min_free_gib=25.0,
        )
    assert client.download_calls == []


def test_cli_parser_accepts_required_flags() -> None:
    parser = build_parser()
    ns = parser.parse_args(
        [
            "--schema-catalog",
            "schema_catalog.parquet",
            "--stage-dir",
            "stage",
            "--out-catalog",
            "out.json",
            "--env-file",
            ".env",
            "--max-rps",
            "1.2",
            "--keep-local",
            "--categories",
            "cvr,gis,sqlite,canvass,parquet,other",
            "--max-archive-gib",
            "3.0",
            "--resume",
        ]
    )
    assert ns.max_rps == 1.2
    assert ns.keep_local is True
    assert ns.max_archive_gib == 3.0
    assert ns.resume is True


def test_chunked_gis_sharded_census_resume_discovery(tmp_path: Path) -> None:
    """P1-4: _find_existing_resume_artifacts discovers chunk_tab_{slug}__*.parquet for gis."""
    from r2_silver_intake.cli._runner_common import adapter_parser_version, stamp_silver_receipt_v2
    from r2_silver_intake.cli.normalize_r2_chunked import (
        ChunkedArchive,
        ChunkPart,
        _find_existing_resume_artifacts,
    )

    arch = ChunkedArchive(
        base_key="raw/census/tx2020.cd118.zip",
        category="gis",
        source_group="census_cd118",
        source_trust="official_or_primary",
        slug="tx2020_cd118",
        parts=(
            ChunkPart(
                r2_key="raw/census/tx2020.cd118.zip.part000",
                part_index=0,
                stored_bytes=100,
                sha256="a" * 64,
                license_class="open_academic_civic",
                quarantine_reason="",
                route="gis",
                source_group="census_cd118",
                source_trust="official_or_primary",
                vendor_hint="",
            ),
        ),
        total_bytes=100,
    )
    tab_dir = tmp_path / "silver" / "v1" / "tabular"
    tab_dir.mkdir(parents=True)
    for seg in ("geo", "00001"):
        pq_p = tab_dir / f"chunk_tab_{arch.slug}__{seg}.parquet"
        pd.DataFrame({"geoid": ["4801"], "pop": ["100"]}).to_parquet(pq_p, index=False)
        stamp_silver_receipt_v2(
            pq_p,
            source_urls=[f"r2://bucket/{arch.base_key}"],
            entity_grain="voter_aggregate",
            raw_sha256={arch.parts[0].r2_key: "a" * 64},
            visibility="public",
            parser_version=adapter_parser_version("census_cd_pl_zip"),
            adapter_id="census_cd_pl_zip",
            silver_r2_key=f"silver/v1/tabular/{pq_p.name}",
        )
    found = _find_existing_resume_artifacts(arch, tmp_path)
    assert len(found) == 2
    assert {Path(f["silver_r2_key"]).name for f in found} == {
        f"chunk_tab_{arch.slug}__geo.parquet",
        f"chunk_tab_{arch.slug}__00001.parquet",
    }


def test_chunked_only_stale_rejects_missing_raw_sha_and_bad_rows_conservation(
    tmp_path: Path,
) -> None:
    """P0-2 & P1-1: only_stale never falls back to exp_shas; bad_rows conserved into receipt."""
    import hashlib
    import json

    from r2_silver_intake.cli._runner_common import (
        CsvStreamResult,
        adapter_parser_version,
        stamp_silver_receipt_v2,
    )
    from r2_silver_intake.cli.normalize_r2_chunked import (
        _expected_parser_version_for_chunked_artifact,
        extract_other_archive,
        run_chunked_normalization,
    )
    from r2_silver_intake.common import receipt_path_for

    csv_bytes = b"county,votes\nAdams,10\nBaker,20\n"
    sha = hashlib.sha256(csv_bytes).hexdigest()
    raw_key = "raw/other/big_table.csv.part000"
    base_key = "raw/other/big_table.csv"
    rows = [
        {
            "r2_key": raw_key,
            "sha256": sha,
            "stored_bytes": len(csv_bytes),
            "source_group": "other_grp",
            "route": "tabular",
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "pii_flag": False,
        }
    ]
    client = _FakeR2Client({raw_key: csv_bytes})
    stage_dir = tmp_path / "stage"

    # First run writes a fresh v2 receipt.
    rep1 = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        categories=["other"],
        min_free_gib=0.01,
    )
    assert rep1["summary"]["processed_archives"] == 1
    out_pq = Path(stage_dir) / rep1["artifacts"][0]["silver_r2_key"]
    rec_p = receipt_path_for(out_pq)
    rec = json.loads(rec_p.read_text(encoding="utf-8"))
    assert rec["parser_version"] == adapter_parser_version("chunked_tabular")

    # Tamper receipt to drop raw_input_sha256 -> only_stale MUST reprocess (no `or exp_shas`!).
    stamp_silver_receipt_v2(
        out_pq,
        source_urls=[f"r2://bucket/{base_key}"],
        entity_grain="voter_aggregate",
        raw_sha256=None,
        visibility="public",
        parser_version=adapter_parser_version("chunked_tabular"),
        adapter_id="chunked_tabular",
        silver_r2_key=rep1["artifacts"][0]["silver_r2_key"],
    )
    rep2 = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        categories=["other"],
        min_free_gib=0.01,
        only_stale=True,
    )
    assert rep2["summary"]["resumed_archives"] == 0
    assert rep2["summary"]["processed_archives"] == 1

    # Verify conservation stats from CsvStreamResult propagate into receipt.
    from unittest.mock import patch

    def _fake_duck(_csv: Path, out: Path, **_kw: object) -> CsvStreamResult:
        pd.DataFrame({"county": ["Adams"], "votes": ["10"]}).to_parquet(out, index=False)
        return CsvStreamResult(
            silver_rows=1,
            bad_rows=2,
            header_rows=1,
            banner_rows=1,
            raw_rows=3,
            columns=("county", "votes"),
            bad_rows_allowed=5,
        )

    raw_src = tmp_path / "src.csv"
    raw_src.write_bytes(csv_bytes)
    from r2_silver_intake.cli.normalize_r2_chunked import ChunkedArchive, ChunkPart

    tmp_w = tmp_path / "tmp_w"
    tmp_w.mkdir()
    arch = ChunkedArchive(
        base_key=base_key,
        category="other",
        source_group="other_grp",
        source_trust="official_or_primary",
        slug="other_cons_test",
        parts=(
            ChunkPart(
                r2_key=raw_key,
                part_index=0,
                stored_bytes=len(csv_bytes),
                sha256=sha,
                license_class="open_academic_civic",
                quarantine_reason="",
                route="tabular",
                source_group="other_grp",
                source_trust="official_or_primary",
                vendor_hint="",
            ),
        ),
        total_bytes=len(csv_bytes),
    )
    assert _expected_parser_version_for_chunked_artifact(
        f"silver/v1/tabular/chunk_other_{arch.slug}.parquet", arch
    ) == adapter_parser_version("chunked_tabular")
    with patch(
        "r2_silver_intake.cli.normalize_r2_chunked._duckdb_csv_to_silver_parquet",
        side_effect=_fake_duck,
    ):
        res_cons = extract_other_archive(
            arch,
            raw_src,
            sha,
            tmp_root=tmp_path / "tmp_w",
            stage_dir=stage_dir,
            client=None,
            bucket="bucket",
            upload=False,
            keep_local=True,
        )
    assert res_cons["status"] == "processed"
    cons_pq = stage_dir / res_cons["artifacts"][0]["silver_r2_key"]
    cons_rec = json.loads(receipt_path_for(cons_pq).read_text(encoding="utf-8"))
    assert cons_rec["conservation"]["bad_rows"] == 2
    assert cons_rec["conservation"]["bad_rows_allowed"] == 5
    assert cons_rec["conservation"]["banner_rows"] == 1


def test_flush_canvass_pdf_accumulator_preserves_over_200_shas_and_merges_on_resume(
    tmp_path: Path,
) -> None:
    from r2_silver_intake.cli._runner_common import merge_pdf_receipt_shas
    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
    from r2_silver_intake.cli.normalize_r2_chunked import _flush_canvass_pdf_accumulator
    from r2_silver_intake.intake.adapters.pdf_tables import PdfExtractionResult

    def _make_pdf_res(idx: int) -> PdfExtractionResult:
        arch = "raw/arch1.zip" if idx < 210 else "raw/arch2.zip"
        rk = f"{arch}::doc_{idx:03d}.pdf"
        sha = f"{idx:064x}"
        has_tbl = idx % 10 == 0
        return PdfExtractionResult(
            summary={
                "source_r2_key": rk,
                "source_sha256": sha,
                "source_group": "test_grp",
                "source_trust": "official_or_primary",
                "doc_category": "canvass_or_reconciliation",
                "page_count": 1,
                "extracted_pages": 1,
                "mean_chars_per_page": 250.0,
                "needs_ocr": False,
                "pii_flagged": False,
                "detected_years_json": "[2024]",
                "table_rows_extracted": 1 if has_tbl else 0,
                "title_preview": f"Doc {idx}",
                "extractor_version": "pdf_tables@1.0.0",
                "extractor_tool": "pdftotext",
            },
            table_rows=(
                [
                    {
                        "source_r2_key": rk,
                        "source_sha256": sha,
                        "source_group": "test_grp",
                        "source_trust": "official_or_primary",
                        "doc_category": "canvass_or_reconciliation",
                        "page_num": 1,
                        "row_index": 0,
                        "label_col": "Total",
                        "cells_json": '["Total", "10"]',
                        "numeric_values_json": "[10]",
                        "is_subtotal_row": True,
                    }
                ]
                if has_tbl
                else []
            ),
            needs_ocr=False,
            pii_flagged=False,
        )

    stage = tmp_path / "stage"
    batch1 = [_make_pdf_res(i) for i in range(215)]
    _flush_canvass_pdf_accumulator(
        batch1,
        stage_dir=stage,
        bucket="bucket",
        client=None,
        upload=False,
        keep_local=True,
        resume=False,
    )
    sum_pq = stage / "silver/v1/pdf_reports/chunk_canvass_pdf_summary.parquet"
    tbl_pq = stage / "silver/v1/pdf_reports/chunk_canvass_pdf_tables.parquet"
    rec1 = json.loads(receipt_path_for(sum_pq).read_text(encoding="utf-8"))
    tbl_rec1 = json.loads(receipt_path_for(tbl_pq).read_text(encoding="utf-8"))
    assert len(rec1["raw_sha256"]) == 215
    assert len(tbl_rec1["raw_sha256"]) == 22
    assert rec1["source_urls"] == ["r2://bucket/raw/arch1.zip", "r2://bucket/raw/arch2.zip"]

    # Simulate a pre-fix staged receipt capped at 200 entries; --resume must self-heal from df_sum.
    capped = dict(rec1)
    capped["raw_sha256"] = dict(list(rec1["raw_sha256"].items())[:200])
    receipt_path_for(sum_pq).write_text(json.dumps(capped), encoding="utf-8")

    # Resuming with additional PDFs preserves all 215 prior digests + new ones.
    batch2 = [_make_pdf_res(215 + i) for i in range(15)]
    _flush_canvass_pdf_accumulator(
        batch2,
        stage_dir=stage,
        bucket="bucket",
        client=None,
        upload=False,
        keep_local=True,
        resume=True,
    )
    rec2 = json.loads(receipt_path_for(sum_pq).read_text(encoding="utf-8"))
    tbl_rec2 = json.loads(receipt_path_for(tbl_pq).read_text(encoding="utf-8"))
    assert len(rec2["raw_sha256"]) == 230
    assert len(tbl_rec2["raw_sha256"]) == 23
    assert rec2["raw_sha256"]["raw/arch1.zip::doc_000.pdf"] == f"{0:064x}"
    assert rec2["raw_sha256"]["raw/arch2.zip::doc_229.pdf"] == f"{229:064x}"
    assert merge_pdf_receipt_shas(sum_pq, [], set(), resume=True) == {}

    audit = audit_silver_directory(stage / "silver/v1", visibility="public", require_receipts=True)
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    assert audit["p0_failure_count"] == 0
