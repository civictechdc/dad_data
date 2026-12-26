"""Regression tests for Consultation-2 fixes (B1 + M1-M5) — fully offline."""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import tarfile
import zipfile

import duckdb
import openpyxl
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli._runner_common import (
    _census_fips_pack_expr,
    duckdb_spatial_to_geojson_parquet,
    sniff_cvr_format_from_lines,
    sniff_cvr_zip_vendor_format,
)
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_json_and_rescues import run_phase_a_json_structured
from r2_silver_intake.cli.normalize_r2_private_enclave import _process_single_private_file
from r2_silver_intake.cli.normalize_r2_silver import (
    run_geojson_family,
    run_tabular_cluster_family,
)
from r2_silver_intake.intake.adapters.archive_unpacker import (
    _iter_decoded_text_lines_from_path,
    _looks_dominion_4row_lines,
    read_zip_member_head_bytes,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
    aggregate_dominion_4row_csv,
    is_dominion_4row_header_lines,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
    parse_geojson_features,
    validate_state_bbox,
)
from r2_silver_intake.intake.adapters.json_structured import parse_structured_json_table
from r2_silver_intake.intake.adapters.tabular import (
    _normalize_excel_sheet_with_stats,
    detect_excel_header_row,
    drop_subtotal_rows,
    stream_tar_csv_bundle,
    subtotal_row_mask,
)
from r2_silver_intake.intake.writers import write_silver_parquet
from r2_silver_intake.io_utils import decode_text_bytes


def _make_burlington_versionless_lines(n_contests: int = 5840, n_ballots: int = 60) -> list[str]:
    """Synthesize a BurlingtonNJ-style ~300 KiB/line version-less 4-row Dominion CVR CSV."""
    meta_cols = [
        "CvrNumber",
        "TabulatorNum",
        "BatchId",
        "RecordId",
        "ImprintedId",
        "CountingGroup",
        "PrecinctPortion",
        "BallotType",
    ]
    # Include quoted contest labels so prefix slicing also exercises quote-error fallback!
    contest_names = [f'"Municipal Council, Ward {i} (Vote For=1)"' for i in range(n_contests // 2)]
    cands = ["Alice Smith", "Bob Jones"]

    r0 = ["Burlington General Election 2024"] + [""] * (len(meta_cols) - 1 + len(contest_names) * 2)
    r1 = [""] * len(meta_cols)
    r2 = [""] * len(meta_cols)
    r3 = list(meta_cols)
    for cname in contest_names:
        r1.extend([cname, cname])
        r2.extend(cands)
        r3.extend(cands)

    lines = [
        ",".join(r0),
        ",".join(r1),
        ",".join(r2),
        ",".join(r3),
    ]
    # Ballots: mark Alice on contest 0, Bob on contest 1 (sparse across remaining cols).
    trailing_blanks = ",".join([""] * ((len(contest_names) - 2) * 2))
    for b in range(n_ballots):
        mark0 = "1,0" if b % 3 != 0 else "0,1"
        mark1 = "0,1" if b % 2 == 0 else "1,0"
        row_meta = [str(b + 1), "1", "1", str(b + 1), f"IMP-{b + 1}", "Mail", "Pct 01", "BT1"]
        lines.append(",".join(row_meta) + f",{mark0},{mark1},{trailing_blanks}")
    return lines


def _geo_row(lon: float, lat: float, rk: str = "raw/co/layer.geojson", fid: str = "1") -> dict:
    return {
        "source_r2_key": rk,
        "source_sha256": "a" * 64,
        "feature_index": 0,
        "feature_id": fid,
        "geometry_type": "Point",
        "lon_min": lon,
        "lat_min": lat,
        "lon_max": lon,
        "lat_max": lat,
        "centroid_lon": lon,
        "centroid_lat": lat,
        "coords_valid": True,
        "properties_json": "{}",
        "geometry_json": json.dumps({"type": "Point", "coordinates": [lon, lat]}),
    }


def _cvr_row(
    rk: str,
    selection_name: str,
    votes: int,
    *,
    is_undervote: bool = False,
    is_overvote: bool = False,
) -> dict:
    return {
        "vendor_format": "dominion_csv_4row",
        "source_r2_key": rk,
        "source_sha256": "b" * 64,
        "source_trust": "official_or_primary",
        "reconciled_vs_official": True,
        "jurisdiction_name": "NJ",
        "election_label": "2024 General",
        "precinct_name": "Pct 01",
        "ballot_type": "Mail",
        "contest_name": "Mayor",
        "selection_name": selection_name,
        "party": "",
        "is_overvote": is_overvote,
        "is_undervote": is_undervote,
        "is_writein": False,
        "votes": votes,
    }


# ---------------------------------------------------------------------------
# B1: Version-less & ultra-wide Dominion 4-row CVR + binary selection gate
# ---------------------------------------------------------------------------


def test_b1_versionless_ultrawide_dominion_detection_and_streaming(tmp_path: Path) -> None:
    lines = _make_burlington_versionless_lines(n_contests=5848, n_ballots=60)
    # Verify lines are genuinely ultra-wide (~250-350 KiB each for rows 1..3).
    assert len(lines[1]) > 200_000
    assert len(lines[2]) > 50_000

    # 1. Direct detector + sniff_cvr_format_from_lines + _looks_dominion_4row_lines
    assert is_dominion_4row_header_lines(lines) is True
    vfmt, delim = sniff_cvr_format_from_lines(lines, r2_key="raw/nj/burlington_2024.csv")
    assert vfmt == "dominion_csv_4row"
    assert delim == ","
    assert _looks_dominion_4row_lines(lines) is True

    # Negative control: ordinary ES&S flat header with >= 8 cols must NOT match.
    ess_lines = [
        "Cast Vote Record,Precinct,Ballot Style,President,Governor,Mayor,Treasurer,Clerk,Judge",
        "1,P01,BS1,Alice,Bob,Carol,Dave,Eve,Frank",
        "2,P01,BS1,Bob,Alice,Carol,Dave,Eve,Frank",
        "3,P02,BS1,Alice,Bob,Carol,Dave,Eve,Frank",
    ]
    assert is_dominion_4row_header_lines(ess_lines) is False

    # Trailing incomplete quote inside 16 KiB prefix must not crash parsing.
    long_quoted_contests = ",".join(f'"Contest Ward {i}, Seat 1"' for i in range(1000))
    assert is_dominion_4row_header_lines(
        [
            "Burlington General Election 2024",
            ",,," + long_quoted_contests,
            ",,,,,,,,C1,C2,C3",
            "CvrNumber,TabulatorNum,BatchId,RecordId,ImprintedId,CountingGroup,PrecinctPortion,BallotType,C1,C2,C3",
        ]
    )

    # 2. Bounded line reader reaches Row 3+ for plain, gzip, and bz2 inside ZIP and on disk.
    raw_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    zip_path = tmp_path / "burlington.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("cvr_plain.csv", raw_bytes)
        zf.writestr("cvr_gz.csv.gz", gzip.compress(raw_bytes))
        zf.writestr("cvr_bz2.csv.bz2", bz2.compress(raw_bytes))

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in ("cvr_plain.csv", "cvr_gz.csv.gz", "cvr_bz2.csv.bz2"):
            head = read_zip_member_head_bytes(zf, member)
            head_lines = head.decode("utf-8").splitlines()
            assert len(head_lines) >= 6, member
            assert is_dominion_4row_header_lines(head_lines) is True, member

    assert sniff_cvr_zip_vendor_format(zip_path) == "dominion_csv_4row"

    # Disk streaming reader on plain, gzip, and bz2 files
    for ext, payload in (
        (".csv", raw_bytes),
        (".csv.gz", gzip.compress(raw_bytes)),
        (".csv.bz2", bz2.compress(raw_bytes)),
    ):
        fpath = tmp_path / f"burl{ext}"
        fpath.write_bytes(payload)
        head_lines, _ = _iter_decoded_text_lines_from_path(fpath)
        assert len(head_lines) >= 6, ext
        assert is_dominion_4row_header_lines(head_lines) is True, ext

    # 3. End-to-end aggregation emits real candidate names (NEVER binary '0'/'1'!).
    df_agg = aggregate_dominion_4row_csv(
        lines,
        source_r2_key="raw/nj/burlington_2024.csv",
        source_sha256="c" * 64,
        source_trust="official_or_primary",
        jurisdiction_name="Burlington County",
        election_label="2024 General",
    )
    assert not df_agg.empty
    sel_set = set(df_agg["selection_name"].astype(str))
    assert "Alice Smith" in sel_set
    assert "Bob Jones" in sel_set
    assert "0" not in sel_set
    assert "1" not in sel_set


def test_b1_odcs_and_audit_binary_selection_collapse_gate(tmp_path: Path) -> None:
    contract_path = (
        Path(__file__).resolve().parents[1]
        / "r2_silver_intake"
        / "intake"
        / "contracts"
        / "silver_cvr_canonical.odcs.json"
    )
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    quality = {q["id"]: q["query"] for q in contract["schema"][0]["quality"]}
    assert "cvr-no-binary-selection-collapse" in quality
    sql = quality["cvr-no-binary-selection-collapse"]

    bad_df = pd.DataFrame(
        [
            _cvr_row("raw/nj/collapsed.csv", "1", 60),
            _cvr_row("raw/nj/collapsed.csv", "0", 40),
            _cvr_row("raw/nj/clean.csv", "Alice Smith", 120),
            _cvr_row("raw/nj/clean.csv", "Bob Jones", 80),
            # Undervote/overvote rows carrying '0' must NOT trip the gate.
            _cvr_row("raw/nj/clean.csv", "0", 90, is_undervote=True),
            # Small source (<50 non-uv/ov votes) must NOT trip the gate.
            _cvr_row("raw/nj/tiny.csv", "1", 20),
        ]
    )
    con = duckdb.connect()
    con.register("cvr_tbl", bad_df)
    hits = con.execute(sql.replace("${table}", "cvr_tbl")).fetchall()[0][0]
    assert hits == 1

    # Audit P0 gate must catch the exact same collapsed source.
    silver_root = tmp_path / "silver" / "v1"
    write_silver_parquet(
        bad_df,
        silver_root / "cvr_canonical" / "nj_cvr.parquet",
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=["r2://bucket/raw/nj/collapsed.csv"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/nj/collapsed.csv": "b" * 64},
        adapter_id="cvr_canonical",
        parser_version="cvr_canonical@2.0.0",
    )
    audit = audit_silver_directory(silver_root)
    assert audit["verdict"] == "FAIL"
    bin_fails = [f for f in audit["p0_failures"] if f["gate"] == "cvr_binary_selection_collapse"]
    assert len(bin_fails) == 1
    assert bin_fails[0]["source_r2_key"] == "raw/nj/collapsed.csv"


# ---------------------------------------------------------------------------
# M1: Sparse out-of-US typo coordinates warning & receipt tracking
# ---------------------------------------------------------------------------


def test_m1_sparse_out_of_us_coords_warning_and_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [_geo_row(-104.99, 39.74, "raw/co/precincts.geojson", fid=f"f{i}") for i in range(9)]
    rows.append(_geo_row(104.99, 39.74, "raw/co/precincts.geojson", fid="typo"))
    df = pd.DataFrame(rows)

    res = validate_state_bbox(df, state_abbr="CO")
    assert res["valid"] is True
    assert res["out_of_us_rows"] == 1
    assert len(res["sample_out_of_us"]) == 1
    assert res["sample_out_of_us"][0]["lon_min"] == pytest.approx(104.99)

    silver_root = tmp_path / "silver" / "v1"
    write_silver_parquet(
        df,
        silver_root / "geojson" / "co_precincts.parquet",
        expected_columns=GEOJSON_FEATURES_COLUMNS,
        arrow_schema=GEOJSON_FEATURES_ARROW_SCHEMA,
        source_urls=["r2://bucket/raw/co/precincts.geojson"],
        entity_grain="public_facility",
        raw_sha256={"raw/co/precincts.geojson": "a" * 64},
        adapter_id="geojson",
        parser_version="geojson@2.0.0",
    )
    audit = audit_silver_directory(silver_root)
    assert audit["verdict"] == "PASS"
    warns = [w for w in audit["p1_warnings"] if w["gate"] == "geojson_sparse_out_of_us_coords"]
    assert len(warns) == 1
    assert warns[0]["out_of_us_rows"] == 1
    assert warns[0]["checked_rows"] == 10
    assert len(warns[0]["sample_out_of_us"]) == 1

    # End-to-end receipt tracking in run_geojson_family
    features = [
        {
            "type": "Feature",
            "id": f"f{i}",
            "properties": {"name": f"P{i}"},
            "geometry": {"type": "Point", "coordinates": [-104.99, 39.74]},
        }
        for i in range(9)
    ] + [
        {
            "type": "Feature",
            "id": "typo",
            "properties": {"name": "Typo"},
            "geometry": {"type": "Point", "coordinates": [104.99, 39.74]},
        }
    ]
    gj_bytes = json.dumps({"type": "FeatureCollection", "features": features}).encode("utf-8")
    sha = hashlib.sha256(gj_bytes).hexdigest()

    import r2_silver_intake.cli.normalize_r2_silver as mod_sil

    def _fake_fetch(client, r2_key, dest_path, **kwargs):
        Path(dest_path).write_bytes(gj_bytes)
        return Path(dest_path)

    monkeypatch.setattr(mod_sil, "_fetch_or_reuse_raw", _fake_fetch)
    stage2 = tmp_path / "stage2"
    stage2.mkdir(parents=True, exist_ok=True)
    run_geojson_family(
        [
            {
                "r2_key": "raw/co/co_typo.geojson",
                "sha256": sha,
                "stored_bytes": len(gj_bytes),
                "source_group": "co_geo",
                "license_class": "open_academic_civic",
            }
        ],
        client=None,  # type: ignore[arg-type]
        stage_dir=stage2,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    rec_path = stage2 / "silver" / "v1" / "geojson" / "co_geo.parquet.sha256.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    assert rec["extra_meta"]["out_of_us_rows"] == 1
    assert len(rec["extra_meta"]["sample_out_of_us"]) == 1


# ---------------------------------------------------------------------------
# M2: Zero-padded Census/FIPS strings in DuckDB Spatial properties_json
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("duckdb") is None, reason="duckdb CLI not installed")
def test_m2_duckdb_spatial_preserves_zero_padded_fips(tmp_path: Path) -> None:
    gj = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "1",
                "properties": {
                    "STATEFP20": 8,
                    "COUNTYFP20": 1,
                    "TRACTCE20": 123,
                    "BLOCKCE": "42",
                    "BLKGRPCE20": 3,
                    "ZCTA5CE20": 2138,
                    "COUSUBFP": "7",
                    "PLACEFP": "ABC",  # non-digit string must NOT be corrupted!
                    "NAME": "Denver",
                },
                "geometry": {"type": "Point", "coordinates": [-104.99, 39.74]},
            }
        ],
    }
    src = tmp_path / "fips.geojson"
    raw = json.dumps(gj).encode("utf-8")
    src.write_bytes(raw)
    out_pq = tmp_path / "fips.parquet"

    work_m2 = tmp_path / "work"
    work_m2.mkdir(parents=True, exist_ok=True)
    n_rows = duckdb_spatial_to_geojson_parquet(
        src,
        out_pq,
        source_r2_key="raw/co/fips.geojson",
        source_sha256=hashlib.sha256(raw).hexdigest(),
        tmp_root=work_m2,
    )
    assert n_rows == 1
    df = pd.read_parquet(out_pq)
    props = json.loads(df.loc[0, "properties_json"])
    assert props["STATEFP20"] == "08"
    assert props["COUNTYFP20"] == "001"
    assert props["TRACTCE20"] == "000123"
    assert props["BLOCKCE"] == "0042"
    assert props["BLKGRPCE20"] == "3"
    assert props["ZCTA5CE20"] == "02138"
    assert props["COUSUBFP"] == "00007"
    assert props["PLACEFP"] == "ABC"
    assert props["NAME"] == "Denver"


# ---------------------------------------------------------------------------
# M3: Propagate exceeded_transfer_limit & source_gaps into v2 receipts
# ---------------------------------------------------------------------------


def test_m3_arcgis_truncation_gap_propagated_to_public_and_private_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arcgis_payload = {
        "exceededTransferLimit": True,
        "geometryType": "esriGeometryPoint",
        "spatialReference": {"wkid": 4326},
        "features": [
            {
                "attributes": {"OBJECTID": 1, "PRECINCT": "P01"},
                "geometry": {"x": -104.99, "y": 39.74},
            }
        ],
    }
    raw = json.dumps(arcgis_payload).encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest()
    rk = "raw/co/arcgis_truncated.json"

    # Public pipeline (normalize_r2_json_and_rescues.py)
    import r2_silver_intake.cli.normalize_r2_json_and_rescues as mod_pub

    def _fake_fetch(client, r2_key, dest_path, **kwargs):
        Path(dest_path).write_bytes(raw)
        return Path(dest_path)

    monkeypatch.setattr(mod_pub, "_fetch_or_reuse_raw", _fake_fetch)
    stage_pub = tmp_path / "stage_pub"
    stage_pub.mkdir(parents=True, exist_ok=True)
    res_pub = run_phase_a_json_structured(
        [
            {
                "r2_key": rk,
                "sha256": sha,
                "stored_bytes": len(raw),
                "source_group": "co_gis",
                "license_class": "open_academic_civic",
                "columns_json": json.dumps(["OBJECTID", "PRECINCT"]),
            }
        ],
        client=None,  # type: ignore[arg-type]
        stage_dir=stage_pub,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    assert res_pub["processed_gis_files"] == 1
    pub_recs = list((stage_pub / "silver" / "v1" / "geojson").glob("*.sha256.json"))
    assert len(pub_recs) == 1
    pub_rec = json.loads(pub_recs[0].read_text(encoding="utf-8"))
    assert pub_rec["extra_meta"]["exceeded_transfer_limit"] is True
    assert len(pub_rec["extra_meta"]["source_gaps"]) == 1
    assert pub_rec["extra_meta"]["source_gaps"][0]["source_r2_key"] == rk

    # Private enclave pipeline (normalize_r2_private_enclave.py)
    raw_file = tmp_path / "arcgis_truncated.json"
    raw_file.write_bytes(raw)
    stage_priv = tmp_path / "stage_priv"
    work_priv = tmp_path / "work_priv"
    work_priv.mkdir()
    arts, _, err = _process_single_private_file(
        raw_file,
        row={
            "r2_key": rk,
            "sha256": sha,
            "source_group": "co_priv_gis",
            "license_class": "private_browser_or_terms_restricted",
        },
        slug="co_arcgis_trunc",
        tmp_root=work_priv,
        stage_dir=stage_priv,
        bucket="eavs-raw",
        client=None,
        upload=False,
        keep_local=True,
        max_pdf_pages=10,
        min_free_gib=0.0,
        duckdb_csv_threshold_bytes=10_000_000,
    )
    assert err == ""
    assert len(arts) == 1
    priv_recs = list((stage_priv / "silver_private" / "v1" / "geojson").glob("*.sha256.json"))
    assert len(priv_recs) == 1
    priv_rec = json.loads(priv_recs[0].read_text(encoding="utf-8"))
    assert priv_rec["extra_meta"]["exceeded_transfer_limit"] is True
    assert len(priv_rec["extra_meta"]["source_gaps"]) == 1
    assert priv_rec["extra_meta"]["source_gaps"][0]["source_r2_key"] == rk


# ---------------------------------------------------------------------------
# M4: Excel Row-12 header scan, ****-only Unnamed drop, subtotal suffixes
# ---------------------------------------------------------------------------


def test_m4_excel_header_row12_asterisk_spacer_and_subtotal_suffixes() -> None:
    # Build a raw Excel sheet with 12 leading banner/blank rows (UT SLCo Sheet1 shape).
    rows: list[list[str]] = [["Salt Lake County Official Election Results", "", "", ""]]
    for _ in range(11):
        rows.append(["", "", "", ""])
    rows.append(["Precinct", "Candidate A", "", "Candidate B"])
    rows.append(["Pct 1", "100", "****", "200"])
    rows.append(["Pct 2", "****", "****", "150"])
    rows.append(["Salt Lake County - Total", "100", "****", "350"])
    raw_df = pd.DataFrame(rows)

    hdr_idx = detect_excel_header_row(raw_df)
    assert hdr_idx == 12

    norm_df, _ = _normalize_excel_sheet_with_stats(raw_df, sheet_name="Sheet1")
    # ****-only Unnamed spacer column MUST be dropped, named Candidate A **** cell preserved!
    assert not any(str(c).startswith("Unnamed:") for c in norm_df.columns)
    assert "Candidate A" in norm_df.columns
    assert "****" in set(norm_df["Candidate A"].astype(str))

    # drop_subtotal_rows strips 'totals', ' - total', ' - totals', and 'cumulative' on Precinct.
    sub_df = pd.DataFrame(
        {
            "Precinct": [
                "Pct 1",
                "Pct 2",
                "Totals",
                "Salt Lake County - Total",
                "County - Totals",
                "Cumulative - Total",
                "Cumulative",
            ],
            "Votes": ["10", "20", "30", "30", "30", "30", "30"],
        }
    )
    cleaned, dropped = drop_subtotal_rows(sub_df)
    assert dropped == 5
    assert list(cleaned["Precinct"]) == ["Pct 1", "Pct 2"]

    # Non-Precinct dimension column must preserve exact 'Cumulative' label.
    cat_df = pd.DataFrame({"Category": ["Cumulative", "Totals", "Single"], "Val": ["1", "2", "3"]})
    cleaned_cat, dropped_cat = drop_subtotal_rows(cat_df)
    assert dropped_cat == 1
    assert list(cleaned_cat["Category"]) == ["Cumulative", "Single"]


def test_m4_excel_per_sheet_subtotal_drop_misaligned_sheets(tmp_path: Path) -> None:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Sheet1"
    ws1.append(["County", "Votes"])
    ws1.append(["Alpha", 10])
    ws1.append(["Alpha - Total", 10])
    ws2 = wb.create_sheet("Sheet2")
    ws2.append(["Precinct", "Ballots"])
    ws2.append(["P01", 5])
    ws2.append(["Cumulative", 5])
    ws2.append(["Totals", 5])
    ws2.append(["P02", 7])
    xlsx_path = tmp_path / "multi.xlsx"
    wb.save(xlsx_path)

    from r2_silver_intake.intake.adapters.tabular import read_excel_workbook_calamine

    sheets = read_excel_workbook_calamine(xlsx_path)
    s1, d1 = drop_subtotal_rows(sheets["Sheet1"])
    s2, d2 = drop_subtotal_rows(sheets["Sheet2"])
    assert d1 == 1 and list(s1["County"]) == ["Alpha"]
    assert d2 == 2 and list(s2["Precinct"]) == ["P01", "P02"]


# ---------------------------------------------------------------------------
# M5: Multi-state national VTD superset shard guard (>= 5 states)
# ---------------------------------------------------------------------------


def test_m5_multistate_shard_superset_vs_single_state_swap() -> None:
    # National VTD shard tagged CO with 0 CO rows across 5 US states -> PASS with warning.
    shard_5_states = pd.DataFrame(
        [
            _geo_row(-74.00, 40.71, "raw/co/vtd_part2.geojson", "1"),  # NY
            _geo_row(-118.24, 34.05, "raw/co/vtd_part2.geojson", "2"),  # CA
            _geo_row(-87.63, 41.88, "raw/co/vtd_part2.geojson", "3"),  # IL
            _geo_row(-95.37, 29.76, "raw/co/vtd_part2.geojson", "4"),  # TX
            _geo_row(-81.38, 28.54, "raw/co/vtd_part2.geojson", "5"),  # FL
        ]
    )
    res_sup = validate_state_bbox(shard_5_states, state_abbr="CO")
    assert res_sup["valid"] is True
    assert res_sup["multi_state_superset"] is True
    assert res_sup["warning"] == "multi_state_superset:CO"
    assert len(res_sup["distinct_states_hit"]) >= 5

    # Small single/few-state swap (< 5 states) tagged WY -> MUST still hard-fail!
    swap_2_states = pd.DataFrame(
        [
            _geo_row(-94.68, 46.52, "raw/wy/mn_swap.geojson", "1"),  # MN
            _geo_row(-89.40, 43.07, "raw/wy/mn_swap.geojson", "2"),  # WI
        ]
    )
    res_swap = validate_state_bbox(swap_2_states, state_abbr="WY")
    assert res_swap["valid"] is False
    assert res_swap["reason"] == "zero_state_match_swap:WY"

    # Mid-Atlantic tight cluster (>=5 overlapping state bboxes, <8 deg lon & <6 deg lat)
    # tagged WY MUST STILL hard-fail zero_state_match_swap:WY!
    mid_atlantic_points = [
        _geo_row(-77.03, 38.90, "raw/wy/midatl.geojson", "dc"),  # DC/MD/VA
        _geo_row(-75.80, 39.65, "raw/wy/midatl.geojson", "de"),  # DE/MD/PA
        _geo_row(-75.20, 39.90, "raw/wy/midatl.geojson", "nj"),  # NJ/PA
        _geo_row(-76.50, 39.30, "raw/wy/midatl.geojson", "md"),  # MD
        _geo_row(-75.55, 39.74, "raw/wy/midatl.geojson", "pa"),  # DE/PA/NJ
    ]
    res_midatl = validate_state_bbox(pd.DataFrame(mid_atlantic_points), state_abbr="WY")
    assert len(res_midatl["distinct_states_hit"]) >= 5
    assert res_midatl["valid"] is False
    assert res_midatl["reason"] == "zero_state_match_swap:WY"


# ---------------------------------------------------------------------------
# Blind Reviewer Finding 7: Comprehensive edge-case regression suite
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "enc,bom",
    [
        ("utf-16-le", b"\xff\xfe"),
        ("utf-16-be", b"\xfe\xff"),
        ("utf-16-le", b""),
        ("utf-16-be", b""),
    ],
)
@pytest.mark.parametrize("compressed", [False, True])
def test_r1_ultrawide_utf16_bom_and_bomless_readers(
    tmp_path: Path, enc: str, bom: bytes, compressed: bool
) -> None:
    lines = _make_burlington_versionless_lines(n_contests=5848, n_ballots=6)
    text = "\n".join(lines) + "\n"
    raw_u16 = bom + text.encode(enc)
    assert len(raw_u16) > 600_000
    payload = gzip.compress(raw_u16) if compressed else raw_u16
    ext = ".csv.gz" if compressed else ".csv"

    # Disk reader (_iter_decoded_text_lines_from_path)
    fpath = tmp_path / f"u16_{enc}_{bool(bom)}_{compressed}{ext}"
    fpath.write_bytes(payload)
    head_lines, stream = _iter_decoded_text_lines_from_path(fpath)
    assert len(head_lines) >= 6
    assert is_dominion_4row_header_lines(head_lines) is True
    # Confirm line generator yields valid decoded text with zero replacement corruption.
    first_gen_line = next(iter(stream))
    assert "Burlington General Election 2024" in first_gen_line

    # ZIP member reader (read_zip_member_head_bytes)
    zp = tmp_path / f"u16_{enc}_{bool(bom)}_{compressed}.zip"
    member = f"burl{ext}"
    with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member, payload)
    with zipfile.ZipFile(zp, "r") as zf:
        head_bytes = read_zip_member_head_bytes(zf, member)
    decoded_lines = decode_text_bytes(head_bytes).splitlines()
    assert len(decoded_lines) >= 6
    assert is_dominion_4row_header_lines(decoded_lines) is True


def test_r1_utf8_multibyte_straddling_line_limit_no_mojibake(tmp_path: Path) -> None:
    # Place 2-byte UTF-8 'é' and 'ñ' right across byte offset 16_384.
    prefix_ascii = "A" * 16_383
    line0 = f"{prefix_ascii}éñ_tail\n"
    line1 = "Precinct,Candidate\n"
    line2 = "San José,Peña\n"
    fpath = tmp_path / "utf8_cut.csv"
    fpath.write_bytes((line0 + line1 + line2).encode("utf-8"))

    head_lines, stream = _iter_decoded_text_lines_from_path(fpath)
    assert len(head_lines) == 3
    all_lines = list(stream)
    assert "San José,Peña" in all_lines[2]
    assert "Ã©" not in all_lines[2]
    assert "Ã±" not in all_lines[2]


def test_r1_standard_versioned_dominion_sniff() -> None:
    lines = [
        '"Election","5.7.17.9","","","","",""',
        '"","","","President (Vote For=1)","President (Vote For=1)","",""',
        '"","","","Alice","Bob","",""',
        '"CvrNumber","TabulatorNum","BatchId","RecordId","ImprintedId","CountingGroup","BallotType"',
        '"1","1","1","1","IMP1","Mail","BT1"',
    ]
    vfmt, delim = sniff_cvr_format_from_lines(lines, r2_key="raw/co/dom_v57.csv")
    assert vfmt == "dominion_csv_4row"
    assert delim == ","


def test_r1_yes_no_measures_and_floor_boundary_parity(tmp_path: Path) -> None:
    contract_path = (
        Path(__file__).resolve().parents[1]
        / "r2_silver_intake"
        / "intake"
        / "contracts"
        / "silver_cvr_canonical.odcs.json"
    )
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    quality = {q["id"]: q["query"] for q in contract["schema"][0]["quality"]}
    sql = quality["cvr-no-binary-selection-collapse"]

    # Boundary: total_votes=5050, bin_votes=50.
    # FLOOR(5050 * 0.01) = 50 -> GREATEST(50, 50) = 50 -> 50 >= 50 => FAIL in BOTH ODCS and audit!
    # Also 'Yes'/'No' ballot measure with 5000 votes must PASS cleanly!
    df = pd.DataFrame(
        [
            _cvr_row("raw/nj/boundary.csv", "1", 50),
            _cvr_row("raw/nj/boundary.csv", "Alice", 5000),
            _cvr_row("raw/nj/yesno.csv", "Yes", 3000),
            _cvr_row("raw/nj/yesno.csv", "No", 2000),
        ]
    )
    con = duckdb.connect()
    con.register("cvr_b", df)
    hits = con.execute(sql.replace("${table}", "cvr_b")).fetchall()[0][0]
    assert hits == 1

    silver_root = tmp_path / "silver" / "v1"
    write_silver_parquet(
        df,
        silver_root / "cvr_canonical" / "parity.parquet",
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=["r2://bucket/raw/nj/boundary.csv"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/nj/boundary.csv": "b" * 64, "raw/nj/yesno.csv": "c" * 64},
        adapter_id="cvr_canonical",
        parser_version="cvr_canonical@2.0.0",
    )
    audit = audit_silver_directory(silver_root)
    bin_fails = [f for f in audit["p0_failures"] if f["gate"] == "cvr_binary_selection_collapse"]
    assert [f["source_r2_key"] for f in bin_fails] == ["raw/nj/boundary.csv"]


def test_r1_census_fips_no_truncation_and_double_nan_safe() -> None:
    con = duckdb.connect()
    expr_str = _census_fips_pack_expr("COUNTYFP20", "VARCHAR")
    expr_dbl = _census_fips_pack_expr("COUNTYFP20", "DOUBLE")
    expr_num = _census_fips_pack_expr("COUNTYFP20", "BIGINT")

    # VARCHAR wider than 3 chars must NOT right-truncate ('08001' -> '08001').
    res_str = con.execute(
        f"SELECT {expr_str} FROM (VALUES ('08001'), ('1'), ('')) t(COUNTYFP20)"
    ).fetchall()
    assert [r[0] for r in res_str] == ["08001", "001", None]

    # DOUBLE NaN / Inf must yield NULL cleanly instead of ConversionException.
    res_dbl = con.execute(
        f"SELECT {expr_dbl} FROM "
        "(VALUES (1.0::DOUBLE), ('NaN'::DOUBLE), ('Inf'::DOUBLE)) t(COUNTYFP20)"
    ).fetchall()
    assert [r[0] for r in res_dbl] == ["001", None, None]

    # BIGINT wider than 3 digits must NOT right-truncate.
    res_num = con.execute(
        f"SELECT {expr_num} FROM (VALUES (8001::BIGINT), (7::BIGINT)) t(COUNTYFP20)"
    ).fetchall()
    assert [r[0] for r in res_num] == ["8001", "007"]


def test_r1_excel_header_row_18_leading_blanks_no_value_error() -> None:
    rows = [["", "", ""]] * 18 + [["Precinct", "Candidate A", "Candidate B"], ["P01", "10", "20"]]
    raw_df = pd.DataFrame(rows)
    assert detect_excel_header_row(raw_df) == 18


def test_r1_run_tabular_cluster_family_excel_per_sheet_subtotals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Sheet1"
    ws1.append(["County", "Votes"])
    ws1.append(["Alpha", 10])
    ws1.append(["Alpha - Total", 10])
    ws2 = wb.create_sheet("Sheet2")
    ws2.append(["Precinct", "Ballots"])
    ws2.append(["P01", 5])
    ws2.append(["Cumulative", 5])
    ws2.append(["Totals", 5])
    ws2.append(["P02", 7])
    xlsx_path = tmp_path / "slco.xlsx"
    wb.save(xlsx_path)
    raw = xlsx_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()

    import r2_silver_intake.cli.normalize_r2_silver as mod_sil

    def _fake_fetch(client, r2_key, dest_path, **kwargs):
        Path(dest_path).write_bytes(raw)
        return Path(dest_path)

    monkeypatch.setattr(mod_sil, "_fetch_or_reuse_raw", _fake_fetch)
    stage = tmp_path / "stage_xl"
    stage.mkdir(parents=True, exist_ok=True)
    rep = run_tabular_cluster_family(
        [
            {
                "r2_key": "raw/ut/slco.xlsx",
                "sha256": sha,
                "stored_bytes": len(raw),
                "source_group": "ut_slco",
                "header_sig": "sig1",
                "license_class": "open_academic_civic",
            }
        ],
        family="excel",
        client=None,  # type: ignore[arg-type]
        stage_dir=stage,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 1
    pq_path = stage / "silver" / "v1" / "excel" / "ut_slco__sig1.parquet"
    assert pq_path.is_file()
    df = pd.read_parquet(pq_path)
    assert len(df) == 3
    assert "Alpha - Total" not in set(df["county"].dropna().astype(str))
    assert "Cumulative" not in set(df["precinct"].dropna().astype(str))
    assert "Totals" not in set(df["precinct"].dropna().astype(str))
    rec = json.loads(pq_path.with_name(pq_path.name + ".sha256.json").read_text(encoding="utf-8"))
    assert rec["extra_meta"]["subtotals_dropped"] == 3


def test_r1_geojson_and_structured_json_truncation_attrs() -> None:
    gj_payload = {
        "type": "FeatureCollection",
        "exceededTransferLimit": True,
        "features": [
            {
                "type": "Feature",
                "id": "1",
                "properties": {"name": "P01"},
                "geometry": {"type": "Point", "coordinates": [-104.99, 39.74]},
            }
        ],
    }
    gdf = parse_geojson_features(gj_payload, source_r2_key="raw/co/gj_trunc.geojson")
    assert gdf.attrs.get("exceeded_transfer_limit") is True
    assert gdf.attrs["source_gaps"][0]["source_r2_key"] == "raw/co/gj_trunc.geojson"

    tab_payload = {
        "exceededTransferLimit": True,
        "features": [{"attributes": {"OBJECTID": 1, "NAME": "P01"}}],
    }
    tdf = parse_structured_json_table(tab_payload, source_r2_key="raw/co/tab_trunc.json")
    assert tdf.attrs.get("exceeded_transfer_limit") is True
    assert tdf.attrs["source_gaps"][0]["source_r2_key"] == "raw/co/tab_trunc.json"


# ---------------------------------------------------------------------------
# M4-Residual: Per-member tar_bundle subtotal stripping & audit parity
# ---------------------------------------------------------------------------


def _add_tar_member(tf: tarfile.TarFile, name: str, data: bytes) -> None:
    ti = tarfile.TarInfo(name=name)
    ti.size = len(data)
    tf.addfile(ti, io.BytesIO(data))


def test_m4_residual_tar_bundle_per_member_subtotals_and_skip_reason(tmp_path: Path) -> None:
    tar_path = tmp_path / "mixed_subtotals.tar.gz"
    cities_csv = b"City/Town,Ward,Votes\nBoston,1,120\nTOTALS,All,120\nCambridge,2,85\n"
    localities_csv = b"Locality,Ballots\nBedford,40\nTotals,40\nCarroll,50\n"
    only_totals_csv = b"Locality,Ballots\nTOTALS,90\nGrand Total,90\n"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "TotalsOnly"
    ws.append(["County", "Votes"])
    ws.append(["County - Totals", 10])
    ws.append(["Total", 10])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    arlo_only_totals = b"#### Section A ####\nPrecinct,Votes\nCumulative,10\nTOTALS,10\n"
    pq_buf = io.BytesIO()
    pq.write_table(
        pa.table({"Jurisdiction": ["Alpha", "Alpha - Totals"], "Count": ["5", "5"]}),
        pq_buf,
    )

    with tarfile.open(tar_path, "w:gz") as tf:
        _add_tar_member(tf, "cities.csv", cities_csv)
        _add_tar_member(tf, "localities.csv", localities_csv)
        _add_tar_member(tf, "only_totals.csv", only_totals_csv)
        _add_tar_member(tf, "only_totals.xlsx", xlsx_buf.getvalue())
        _add_tar_member(tf, "arlo_totals.csv", arlo_only_totals)
        _add_tar_member(tf, "sub.parquet", pq_buf.getvalue())

    stats: dict[str, int] = {}
    df, skipped = stream_tar_csv_bundle(
        tar_path,
        source_r2_key="raw/ma/mixed_subtotals.tar.gz",
        stats_out=stats,
    )
    # read_excel_workbook_calamine trims the trailing "Total" footer row before drop_subtotal_rows
    # runs on "County - Totals", so stats["subtotals_dropped"] is 8 (1+1+2+1+2+1).
    assert stats["subtotals_dropped"] == 8
    assert len(df) == 5
    assert "TOTALS" not in set(df["City/Town"].dropna().astype(str))
    assert "Totals" not in set(df["Locality"].dropna().astype(str))
    assert "Alpha - Totals" not in set(df["Jurisdiction"].dropna().astype(str))
    assert skipped == [
        {"member": "only_totals.csv", "reason": "only_subtotal_rows"},
        {"member": "only_totals.xlsx", "reason": "only_subtotal_rows"},
        {"member": "arlo_totals.csv", "reason": "only_subtotal_rows"},
    ]
    city_cols = json.loads(
        df.loc[df["_source_member"] == "cities.csv", "_source_cols_json"].iloc[0]
    )
    loc_cols = json.loads(
        df.loc[df["_source_member"] == "localities.csv", "_source_cols_json"].iloc[0]
    )
    assert city_cols == ["City/Town", "Ward", "Votes"]
    assert loc_cols == ["Locality", "Ballots"]

    stats_raw: dict[str, int] = {}
    df_raw, skipped_raw = stream_tar_csv_bundle(
        tar_path,
        source_r2_key="raw/ma/mixed_subtotals.tar.gz",
        drop_subtotals=False,
        stats_out=stats_raw,
    )
    assert stats_raw["subtotals_dropped"] == 0
    assert skipped_raw == []
    assert len(df_raw) == 13


def test_m4_residual_normalize_and_audit_tar_bundle_subtotals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tar_path = tmp_path / "bundle.tar.gz"
    cities_csv = b"City/Town,Ward,Votes\nBoston,1,120\nTOTALS,All,120\n"
    localities_csv = b"Locality,Ballots\nBedford,40\nTOTALS,40\n"
    only_totals_csv = b"Locality,Ballots\nTOTALS,90\nGrand Total,90\n"
    with tarfile.open(tar_path, "w:gz") as tf:
        _add_tar_member(tf, "cities.csv", cities_csv)
        _add_tar_member(tf, "localities.csv", localities_csv)
        _add_tar_member(tf, "only_totals.csv", only_totals_csv)

    raw = tar_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()

    import r2_silver_intake.cli.normalize_r2_silver as mod_sil

    def _fake_fetch(client, r2_key, dest_path, **kwargs):
        Path(dest_path).write_bytes(raw)
        return Path(dest_path)

    monkeypatch.setattr(mod_sil, "_fetch_or_reuse_raw", _fake_fetch)
    stage = tmp_path / "stage_tar"
    stage.mkdir(parents=True, exist_ok=True)
    rep = run_tabular_cluster_family(
        [
            {
                "r2_key": "raw/ma/bundle.tar.gz",
                "sha256": sha,
                "stored_bytes": len(raw),
                "source_group": "ma_tar",
                "header_sig": "tarsig1",
                "license_class": "open_academic_civic",
            }
        ],
        family="tar_bundle",
        client=None,  # type: ignore[arg-type]
        stage_dir=stage,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 1
    pq_path = stage / "silver" / "v1" / "tar_bundle" / "ma_tar__tarsig1.parquet"
    assert pq_path.is_file()
    out_df = pd.read_parquet(pq_path)
    assert len(out_df) == 2
    assert "TOTALS" not in set(out_df["city_town"].dropna().astype(str))
    assert "TOTALS" not in set(out_df["locality"].dropna().astype(str))
    rec = json.loads(pq_path.with_name(pq_path.name + ".sha256.json").read_text(encoding="utf-8"))
    assert rec["extra_meta"]["subtotals_dropped"] == 4
    assert rec["conservation"]["footer_rows"] == 4

    clean_audit = audit_silver_directory(stage / "silver" / "v1")
    assert clean_audit["verdict"] == "PASS"
    assert clean_audit["adversarial_slices"]["subtotal_edge_hits"] == []
    assert not [w for w in clean_audit["p1_warnings"] if w["gate"] == "tabular_subtotal_residual"]

    # Legacy tar_bundle Parquet with unstripped subtotals in col_names[0] AND secondary col-0.
    legacy_root = tmp_path / "legacy_silver" / "v1"
    legacy_dir = legacy_root / "tar_bundle"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_df = pd.DataFrame(
        [
            {
                "county": "Alpha",
                "locality": "",
                "region": "",
                "votes": "10",
                "source_cols_json": json.dumps(["County", "Votes"]),
            },
            {
                "county": "Alpha - Totals",
                "locality": "",
                "region": "",
                "votes": "10",
                "source_cols_json": json.dumps(["County", "Votes"]),
            },
            {
                "county": "",
                "locality": "TOTALS",
                "region": "",
                "votes": "40",
                "source_cols_json": json.dumps(["Locality", "Votes"]),
            },
            {
                # Non-col-0 'Locality' holding 'TOTALS' must NOT be double-counted.
                "county": "",
                "locality": "TOTALS",
                "region": "North",
                "votes": "5",
                "source_cols_json": json.dumps(["Region", "Locality", "Votes"]),
            },
        ]
    )
    legacy_df.to_parquet(legacy_dir / "legacy_tar.parquet", index=False)

    # Also verify raw '_source_cols_json' + exact 'totals' in col_names[0].
    raw_prov_df = pd.DataFrame(
        [
            {
                "City/Town": "totals",
                "Locality": "Bedford",
                "_source_cols_json": json.dumps(["City/Town", "Locality"]),
            },
            {
                "City/Town": "Boston",
                "Locality": "TOTALS",
                "_source_cols_json": json.dumps(["Locality", "City/Town"]),
            },
        ]
    )
    raw_prov_df.to_parquet(legacy_dir / "legacy_raw_prov.parquet", index=False)

    legacy_audit = audit_silver_directory(legacy_root)
    hits = legacy_audit["adversarial_slices"]["subtotal_edge_hits"]
    hit_map = {(h["file"], h["col"]): h["subtotal_rows"] for h in hits}
    assert hit_map == {
        ("tar_bundle/legacy_tar.parquet", "county"): 1,
        ("tar_bundle/legacy_tar.parquet", "locality"): 1,
        ("tar_bundle/legacy_raw_prov.parquet", "City/Town"): 1,
        ("tar_bundle/legacy_raw_prov.parquet", "Locality"): 1,
    }


def _make_tar_bytes(tmp_path: Path, name: str, members: list[tuple[str, bytes]]) -> bytes:
    tar_path = tmp_path / name
    with tarfile.open(tar_path, "w:gz") as tf:
        for mname, data in members:
            _add_tar_member(tf, mname, data)
    return tar_path.read_bytes()


def test_m4_residual_p1_1_subtotals_not_leaked_before_admission_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import r2_silver_intake.cli.normalize_r2_silver as mod_sil

    healthy_bytes = _make_tar_bytes(
        tmp_path,
        "healthy.tar.gz",
        [("a.csv", b"City/Town,Votes\nBoston,100\nTOTALS,100\nCambridge,50\n")],
    )
    only_sub_bytes = _make_tar_bytes(
        tmp_path,
        "only_sub.tar.gz",
        [("b.csv", b"City/Town,Votes\nTOTALS,90\nGrand Total,90\n")],
    )
    pii_bytes = _make_tar_bytes(
        tmp_path,
        "pii.tar.gz",
        [("c.csv", b"City/Town,SSN,Votes\nBoston,123-45-6789,10\nTOTALS,,10\n")],
    )
    payloads = {
        "raw/ma/healthy.tar.gz": healthy_bytes,
        "raw/ma/only_sub.tar.gz": only_sub_bytes,
        "raw/ma/pii.tar.gz": pii_bytes,
    }

    def _fake_fetch(client, r2_key, dest_path, **kwargs):
        Path(dest_path).write_bytes(payloads[r2_key])
        return Path(dest_path)

    monkeypatch.setattr(mod_sil, "_fetch_or_reuse_raw", _fake_fetch)

    # (a) Single all-subtotal tar_bundle reports "only_subtotal_rows".
    stage_a = tmp_path / "stage_p1_1a"
    stage_a.mkdir()
    rep_a = run_tabular_cluster_family(
        [
            {
                "r2_key": "raw/ma/only_sub.tar.gz",
                "sha256": hashlib.sha256(only_sub_bytes).hexdigest(),
                "stored_bytes": len(only_sub_bytes),
                "source_group": "ma_only_sub",
                "header_sig": "sig_only_sub",
                "license_class": "open_academic_civic",
            }
        ],
        family="tar_bundle",
        client=None,  # type: ignore[arg-type]
        stage_dir=stage_a,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep_a["processed_files"] == 0
    assert rep_a["skipped_reasons"] == {"only_subtotal_rows": 1}
    assert rep_a["subtotals_dropped"] == 0

    # (b) Multi-file cluster counts ONLY healthy_tar's subtotals in receipt conservation.
    stage_b = tmp_path / "stage_p1_1b"
    stage_b.mkdir()
    rows = [
        {
            "r2_key": rk,
            "sha256": hashlib.sha256(data).hexdigest(),
            "stored_bytes": len(data),
            "source_group": "ma_cluster",
            "header_sig": "sig_cluster",
            "license_class": "open_academic_civic",
        }
        for rk, data in payloads.items()
    ]
    rep_b = run_tabular_cluster_family(
        rows,
        family="tar_bundle",
        client=None,  # type: ignore[arg-type]
        stage_dir=stage_b,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep_b["processed_files"] == 1
    assert rep_b["skipped_reasons"] == {"only_subtotal_rows": 1, "pii_col_gate": 1}
    assert rep_b["pii_quarantined_runtime_sample"] == ["raw/ma/pii.tar.gz"]
    assert rep_b["subtotals_dropped"] == 1
    pq_path = stage_b / "silver" / "v1" / "tar_bundle" / "ma_cluster__sig_cluster.parquet"
    rec = json.loads(pq_path.with_name(pq_path.name + ".sha256.json").read_text(encoding="utf-8"))
    assert rec["conservation"]["raw_rows"] == 3
    assert rec["conservation"]["silver_rows"] == 2
    assert rec["conservation"]["footer_rows"] == 1
    assert rec["extra_meta"]["subtotals_dropped"] == 1


def test_m4_residual_p1_2_non_col0_totals_preserved_and_not_false_positive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import r2_silver_intake.cli.normalize_r2_silver as mod_sil

    tar_bytes = _make_tar_bytes(
        tmp_path,
        "non_col0.tar.gz",
        [
            ("m1.csv", b"City/Town,Votes\nBoston,100\nTOTALS,100\n"),
            ("m2.csv", b"Locality,City/Town,Votes\nBedford,TOTALS,15\n"),
        ],
    )

    def _fake_fetch(client, r2_key, dest_path, **kwargs):
        Path(dest_path).write_bytes(tar_bytes)
        return Path(dest_path)

    monkeypatch.setattr(mod_sil, "_fetch_or_reuse_raw", _fake_fetch)
    stage = tmp_path / "stage_p1_2"
    stage.mkdir()
    rep = run_tabular_cluster_family(
        [
            {
                "r2_key": "raw/ma/non_col0.tar.gz",
                "sha256": hashlib.sha256(tar_bytes).hexdigest(),
                "stored_bytes": len(tar_bytes),
                "source_group": "ma_non_col0",
                "header_sig": "sig_non_col0",
                "license_class": "open_academic_civic",
            }
        ],
        family="tar_bundle",
        client=None,  # type: ignore[arg-type]
        stage_dir=stage,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 1
    pq_path = stage / "silver" / "v1" / "tar_bundle" / "ma_non_col0__sig_non_col0.parquet"
    out_df = pd.read_parquet(pq_path)
    assert len(out_df) == 2
    assert "TOTALS" in set(out_df["city_town"].astype(str))
    rec = json.loads(pq_path.with_name(pq_path.name + ".sha256.json").read_text(encoding="utf-8"))
    assert rec["extra_meta"]["subtotals_dropped"] == 1

    audit = audit_silver_directory(stage / "silver" / "v1")
    assert audit["verdict"] == "PASS"
    assert audit["adversarial_slices"]["subtotal_edge_hits"] == []

    # Fallback: null source_cols_json row with subtotal in data_cols[0] MUST still be flagged.
    fb_root = tmp_path / "fb_silver" / "v1"
    fb_dir = fb_root / "tar_bundle"
    fb_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "city_town": "Boston",
                "locality": "",
                "source_cols_json": json.dumps(["City/Town", "Locality"]),
            },
            {
                "city_town": "totals",
                "locality": "",
                "source_cols_json": None,
            },
        ]
    ).to_parquet(fb_dir / "fb.parquet", index=False)
    fb_audit = audit_silver_directory(fb_root)
    assert fb_audit["adversarial_slices"]["subtotal_edge_hits"] == [
        {"file": "tar_bundle/fb.parquet", "col": "city_town", "subtotal_rows": 1}
    ]


def test_m4_residual_p1_3_dedup_suffixed_col0_audit_parity(tmp_path: Path) -> None:
    root = tmp_path / "dedup_silver" / "v1"
    tdir = root / "tar_bundle"
    tdir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(
        [
            {
                "city_town": "Boston",
                "city_town_2": "",
                "precinct": "",
                "precinct_2": "",
                "votes": "100",
                "source_cols_json": json.dumps(["City/Town", "Votes"]),
            },
            {
                "city_town": "",
                "city_town_2": "TOTALS",
                "precinct": "",
                "precinct_2": "",
                "votes": "100",
                "source_cols_json": json.dumps(["CITY/TOWN", "Votes"]),
            },
            {
                "city_town": "",
                "city_town_2": "",
                "precinct": "P01",
                "precinct_2": "",
                "votes": "50",
                "source_cols_json": json.dumps(["Precinct", "Votes"]),
            },
            {
                "city_town": "",
                "city_town_2": "",
                "precinct": "",
                "precinct_2": "Cumulative",
                "votes": "50",
                "source_cols_json": json.dumps(["PRECINCT", "Votes"]),
            },
            {
                # Non-string parsed[0] (JSON null) must not crash or turn into "none".
                "city_town": "Cambridge",
                "city_town_2": "",
                "precinct": "",
                "precinct_2": "",
                "votes": "25",
                "source_cols_json": json.dumps([None, "Votes"]),
            },
        ]
    )
    df.to_parquet(tdir / "dedup.parquet", index=False)

    audit = audit_silver_directory(root)
    hit_map = {
        (h["file"], h["col"]): h["subtotal_rows"]
        for h in audit["adversarial_slices"]["subtotal_edge_hits"]
    }
    assert hit_map == {
        ("tar_bundle/dedup.parquet", "city_town_2"): 1,
        ("tar_bundle/dedup.parquet", "precinct_2"): 1,
    }


def test_m4_residual_p2_2_rescued_tar_bundle_no_double_drop(tmp_path: Path) -> None:
    from r2_silver_intake.cli.normalize_r2_json_and_rescues import _read_rescued_tabular_file

    tar_path = tmp_path / "rescued.tar.gz"
    tar_path.write_bytes(
        _make_tar_bytes(
            tmp_path,
            "rescued_src.tar.gz",
            [
                ("m1.csv", b"City/Town,Votes\nBoston,100\nTOTALS,100\n"),
                ("m2.csv", b"Locality,City/Town,Votes\nBedford,TOTALS,15\n"),
            ],
        )
    )
    stats: dict = {}
    kind, df, _ = _read_rescued_tabular_file(
        tar_path,
        r2_key="raw/ma/rescued.tar.gz",
        sha256="a" * 64,
        source_group="ma_rescue",
        source_trust="official_or_primary",
        detected_format="tar.gz",
        delimiter="",
        header_row_index=0,
        encoding="utf-8",
        stats_out=stats,
    )
    assert kind == "tab"
    assert stats == {"is_tar_bundle": True, "subtotals_dropped": 1}
    assert isinstance(df, pd.DataFrame)
    assert len(df) == 2


def test_m4_residual_p2_4_subtotal_row_mask_nullable_string_dtype() -> None:
    s = pd.Series(["TOTALS", pd.NA, "Boston", "Cumulative"], dtype="string")
    mask = subtotal_row_mask(s, "precinct")
    assert mask.dtype == bool
    assert mask.tolist() == [True, False, False, True]
