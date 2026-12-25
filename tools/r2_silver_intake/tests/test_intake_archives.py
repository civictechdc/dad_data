"""Comprehensive unit tests & planted negative controls for Wave 4A archive normalizer."""

from __future__ import annotations

import bz2
import gzip
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
from typing import Any
import zipfile

import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_archives import (
    KY_RECAP_TAR_R2_KEY,
    build_parser,
    run_archive_normalization,
)
from r2_silver_intake.intake.adapters.archive_unpacker import (
    GEOJSON_CANONICAL_COLUMNS,
    convert_gis_to_geojson_silver,
    inspect_and_classify_zip,
    parse_preflib_toi_bytes,
    parse_rcv_tar_xz,
    unpack_bz2_tabular_or_cvr,
    unpack_tabular_zip,
)
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.adapters.geojson import GEOJSON_FEATURES_COLUMNS
from r2_silver_intake.intake.oracle import KNOWN_MISLABELED_MIRROR_KEYS


def _make_minimal_text_pdf(lines: list[str]) -> bytes:
    """Build a valid single-page PDF 1.4 containing text lines readable by Poppler."""
    escaped_cmds: list[str] = ["BT", "/F1 11 Tf", "40 740 Td", "16 TL"]
    for idx, line in enumerate(lines):
        esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        escaped_cmds.append(f"({esc}) Tj" if idx == 0 else f"T* ({esc}) Tj")
    escaped_cmds.append("ET")
    stream = ("\n".join(escaped_cmds) + "\n").encode("ascii")

    objs: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"endstream\nendobj\n"
        ),
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def _duckdb_create_gpkg(out_gpkg: Path, *, srs: str = "EPSG:4326") -> None:
    """Create a real GeoPackage via DuckDB spatial COPY (FORMAT GDAL, DRIVER 'GPKG')."""
    poly_wkt = "POLYGON((-77.1 38.8, -77.0 38.8, -77.0 38.9, -77.1 38.9, -77.1 38.8))"
    if srs == "EPSG:3857":
        geom_a = "ST_Transform(ST_Point(-77.0365, 38.8977), 'EPSG:4326', 'EPSG:3857', true)"
        geom_b = f"ST_Transform(ST_GeomFromText('{poly_wkt}'), 'EPSG:4326', 'EPSG:3857', true)"
    else:
        geom_a = "ST_Point(-77.0365, 38.8977)"
        geom_b = f"ST_GeomFromText('{poly_wkt}')"
    sql = (
        "LOAD spatial;\n"
        "SET geometry_always_xy = true;\n"
        "COPY (\n"
        f"  SELECT 1 AS fid, 'Drop Box 1' AS facility_name, 120 AS voters, {geom_a} AS geom\n"
        "  UNION ALL\n"
        f"  SELECT 2 AS fid, 'Precinct 2' AS facility_name, 340 AS voters, {geom_b} AS geom\n"
        f") TO '{out_gpkg}' WITH (FORMAT GDAL, DRIVER 'GPKG', SRS '{srs}');\n"
    )
    proc = subprocess.run(
        ["duckdb", "-no-init", "-dark-mode"],
        input=sql,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"DuckDB GPKG creation failed: {proc.stderr}"


def _duckdb_create_shapefile_zip(out_zip: Path, *, include_pii_col: bool = False) -> None:
    """Create a real ESRI Shapefile via DuckDB spatial and package into a ZIP."""
    shp_dir = out_zip.parent / f"{out_zip.stem}_shp_tmp"
    shp_dir.mkdir(parents=True, exist_ok=True)
    shp_path = shp_dir / "precincts.shp"
    extra_col = ", '123456' AS voter_id" if include_pii_col else ", 'Ward 4' AS district"
    poly_wkt = "POLYGON((-122.5 37.7, -122.4 37.7, -122.4 37.8, -122.5 37.8, -122.5 37.7))"
    sql = (
        "LOAD spatial;\n"
        "SET geometry_always_xy = true;\n"
        "COPY (\n"
        f"  SELECT 10 AS fid, 'Pct A' AS name{extra_col}, "
        f"ST_GeomFromText('{poly_wkt}') AS geom\n"
        f") TO '{shp_path}' WITH (FORMAT GDAL, DRIVER 'ESRI Shapefile', SRS 'EPSG:4326');\n"
    )
    proc = subprocess.run(
        ["duckdb", "-no-init", "-dark-mode"],
        input=sql,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"DuckDB SHP creation failed: {proc.stderr}"
    with zipfile.ZipFile(out_zip, "w") as zf:
        for f in sorted(shp_dir.iterdir()):
            zf.write(f, arcname=f"shapefile/{f.name}")
        # Add macOS AppleDouble junk to assert it is ignored cleanly.
        zf.writestr("__MACOSX/shapefile/._precincts.shp", b"\x00\x05\x16\x07junk")
    shutil.rmtree(shp_dir, ignore_errors=True)


class _FakeR2Client:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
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
        return "a" * 64, "b" * 32, len(raw)

    def put_json(self, key: str, payload: Any) -> bytes:
        self.uploaded_jsons[key] = payload
        return json.dumps(payload).encode("utf-8")


def test_parse_preflib_toi_ranks_undervote_writein_and_vote_conservation() -> None:
    toi_bytes = (
        "# FILE NAME: 00042-00000001.toi\n"
        "# TITLE: Minneapolis 2021 Mayor\n"
        "# DATA TYPE: toi\n"
        "# NUMBER ALTERNATIVES: 3\n"
        "# NUMBER VOTERS: 105\n"
        "# ALTERNATIVE NAME 1: Jacob Frey\n"
        "# ALTERNATIVE NAME 2: Sheila Nezhad\n"
        "# ALTERNATIVE NAME 3: Write-In\n"
        "50: 1,2\n"
        "30: 2,1,3\n"
        "9: 3\n"
        "11:\n"
        "5: {1,2},3\n"
    ).encode("utf-8")

    df = parse_preflib_toi_bytes(
        toi_bytes,
        source_r2_key="raw/rcv/mn_minneapolis_2021.toi",
        source_sha256="1" * 64,
        state_abbr="MN",
        county_or_jurisdiction="Minneapolis",
        cycle=2021,
    )
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    assert (df["vendor_format"] == "preflib_rcv").all()
    assert (df["reconciled_vs_official"] == False).all()  # noqa: E712
    assert (df["source_trust"] == "unverified_third_party_mirror").all()
    assert set(df["jurisdiction_name"]) == {"Minneapolis, MN"}
    assert set(df["election_label"]) == {"2021"}

    # Exact rank-1 total vote conservation: 50 + 30 + 9 + 11 (undervote) + 5 (tied overvote) = 105!
    r1 = df.loc[df["ballot_type"] == "rcv_rank_1"]
    assert int(r1["votes"].sum()) == 105
    assert int(r1.loc[r1["selection_name"] == "Jacob Frey", "votes"].sum()) == 50
    assert int(r1.loc[r1["selection_name"] == "Sheila Nezhad", "votes"].sum()) == 30
    assert int(r1.loc[r1["is_undervote"], "votes"].sum()) == 11
    assert set(r1.loc[r1["is_undervote"], "selection_name"]) == {"UNDERVOTE"}
    assert int(r1.loc[r1["is_overvote"], "votes"].sum()) == 5
    assert set(r1.loc[r1["is_overvote"], "selection_name"]) == {"OVERVOTE"}

    # Higher ranks preserved without inflating rank-1 totals:
    r2 = df.loc[df["ballot_type"] == "rcv_rank_2"]
    assert int(r2["votes"].sum()) == 85  # 50 + 30 + 5
    r3 = df.loc[df["ballot_type"] == "rcv_rank_3"]
    assert int(r3["votes"].sum()) == 30

    # Write-In flag accurately stamped across all ranks:
    wi = df.loc[df["is_writein"]]
    assert set(wi["selection_name"]) == {"Write-In"}
    assert int(wi["votes"].sum()) == 9 + 30 + 5


def test_parse_rcv_tar_xz_ignores_macos_appledouble_and_combines_members(tmp_path: Path) -> None:
    toi_a = (
        "# TITLE: Portland 2024 Mayor\n"
        "# ALTERNATIVE NAME 1: Alice\n"
        "# ALTERNATIVE NAME 2: Write-In\n"
        "40: 1,2\n"
        "10:\n"
    ).encode("utf-8")
    ess_csv = (
        "Cast Vote Record,Precinct,Ballot Style,City Council\n"
        "1,P01,BS1,Candidate X\n"
        "2,P01,BS1,Candidate X\n"
        "3,P02,BS1,Undervote\n"
    ).encode("utf-8")
    appledouble_garbage = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        \x00\x00\xff\xfe"

    tar_path = tmp_path / "rcv_bundle_2024.tar.xz"
    with tarfile.open(tar_path, "w:xz") as tf:
        for name, data in (
            ("2024/portland_mayor.toi", toi_a),
            ("2024/._portland_mayor.toi", appledouble_garbage),
            ("__MACOSX/2024/._portland_mayor.toi", appledouble_garbage),
            ("2024/council_cvr.csv", ess_csv),
            ("2024/._council_cvr.csv", appledouble_garbage),
        ):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    df = parse_rcv_tar_xz(
        tar_path,
        source_r2_key="raw/rcv/or_portland_2024.tar.xz",
        source_sha256="2" * 64,
        state_abbr="OR",
        cycle=2024,
    )
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    assert set(df["contest_name"]) == {"Portland 2024 Mayor", "City Council"}
    # Rank-1 PrefLib (40 + 10) + 3 ES&S ballots (plus 40 rank-2 PrefLib)
    mayor_r1 = df.loc[
        (df["contest_name"] == "Portland 2024 Mayor") & (df["ballot_type"] == "rcv_rank_1")
    ]
    assert int(mayor_r1["votes"].sum()) == 50
    council = df.loc[df["contest_name"] == "City Council"]
    assert int(council["votes"].sum()) == 3


@pytest.mark.skipif(shutil.which("duckdb") is None, reason="duckdb CLI not installed")
def test_convert_gis_gpkg_gz_and_projected_crs_to_geojson_silver(tmp_path: Path) -> None:
    gpkg_4326 = tmp_path / "sites.gpkg"
    _duckdb_create_gpkg(gpkg_4326, srs="EPSG:4326")
    gpkg_gz = tmp_path / "sites.gpkg.gz"
    gpkg_gz.write_bytes(gzip.compress(gpkg_4326.read_bytes()))

    df = convert_gis_to_geojson_silver(
        gpkg_gz,
        source_r2_key="raw/gis/dc_sites.gpkg.gz",
        source_sha256="3" * 64,
        source_group="gis_sites",
    )
    assert list(df.columns) == list(GEOJSON_CANONICAL_COLUMNS)
    assert list(df.columns) == list(GEOJSON_FEATURES_COLUMNS)
    assert len(df) == 2
    assert bool(df["coords_valid"].all()) is True
    assert set(df["geometry_type"]) == {"Point", "Polygon"}
    props0 = json.loads(df.loc[0, "properties_json"])
    assert props0["facility_name"] in ("Drop Box 1", "Precinct 2")
    geom0 = json.loads(df.loc[0, "geometry_json"])
    assert geom0["type"] in ("Point", "Polygon")

    # Also verify non-WGS84 EPSG:3857 GeoPackage reprojects accurately to WGS84!
    gpkg_3857 = tmp_path / "projected_3857.gpkg"
    _duckdb_create_gpkg(gpkg_3857, srs="EPSG:3857")
    gpkg_3857_gz = tmp_path / "projected_3857.gpkg.gz"
    gpkg_3857_gz.write_bytes(gzip.compress(gpkg_3857.read_bytes()))
    df_proj = convert_gis_to_geojson_silver(
        gpkg_3857_gz,
        source_r2_key="raw/gis/dc_3857.gpkg.gz",
        source_sha256="4" * 64,
    )
    assert len(df_proj) == 2
    assert bool(df_proj["coords_valid"].all()) is True
    pt_row = df_proj.loc[df_proj["geometry_type"] == "Point"].iloc[0]
    assert abs(float(pt_row["lon_min"]) - (-77.0365)) < 1e-3
    assert abs(float(pt_row["lat_min"]) - 38.8977) < 1e-3


@pytest.mark.skipif(shutil.which("duckdb") is None, reason="duckdb CLI not installed")
def test_convert_shapefile_zip_and_gis_pii_negative_control(tmp_path: Path) -> None:
    shp_zip = tmp_path / "ca_precincts.zip"
    _duckdb_create_shapefile_zip(shp_zip, include_pii_col=False)

    info = inspect_and_classify_zip(shp_zip, r2_key="raw/gis/ca_precincts.zip")
    assert info["kind"] == "shapefile_zip"
    assert info["shp_members"] == ["shapefile/precincts.shp"]

    df = convert_gis_to_geojson_silver(
        shp_zip,
        source_r2_key="raw/gis/ca_precincts.zip",
        source_sha256="5" * 64,
    )
    assert list(df.columns) == list(GEOJSON_CANONICAL_COLUMNS)
    assert len(df) == 1
    assert bool(df.loc[0, "coords_valid"]) is True
    assert df.loc[0, "geometry_type"] == "Polygon"

    # Planted negative control: Shapefile containing voter_id column MUST fail closed!
    pii_shp_zip = tmp_path / "bad_voter_shp.zip"
    _duckdb_create_shapefile_zip(pii_shp_zip, include_pii_col=True)
    with pytest.raises(ValueError, match="pii_columns_in_gis_layer"):
        convert_gis_to_geojson_silver(
            pii_shp_zip,
            source_r2_key="raw/gis/bad_voter_shp.zip",
            source_sha256="6" * 64,
        )


def test_bz2_tabular_and_zip_pii_and_hidden_cvr_negative_controls(tmp_path: Path) -> None:
    # 1. Clean .csv.bz2 parses cleanly to tabular & strips Total subtotal row.
    bz2_path = tmp_path / "county_turnout.csv.bz2"
    csv_text = "county,precinct,ballots_cast\nAda,P01,420\nBoise,P02,310\nTotal,,730\n"
    bz2_path.write_bytes(bz2.compress(csv_text.encode("utf-8")))
    fam, df_bz, dropped, reason = unpack_bz2_tabular_or_cvr(
        bz2_path,
        source_r2_key="raw/id/county_turnout.csv.bz2",
        source_sha256="7" * 64,
    )
    assert fam == "tabular"
    assert reason == ""
    assert dropped == 1
    assert len(df_bz) == 2

    # 2. Planted negative control: PII CSV inside a .zip fails closed (NOT emitted to tabular).
    pii_zip = tmp_path / "mixed_pii.zip"
    with zipfile.ZipFile(pii_zip, "w") as zf:
        zf.writestr(
            "voters_dump.csv",
            "voter_id,first_name,last_name,precinct\n1001,Jane,Doe,P01\n1002,John,Smith,P02\n",
        )
    res_pii = unpack_tabular_zip(
        pii_zip,
        source_r2_key="raw/fl/mixed_pii.zip",
        source_sha256="8" * 64,
    )
    assert res_pii["tabular_df"].empty
    assert res_pii["pii_blocked_members"] == ["voters_dump.csv"]

    # 3. Planted negative control: ballot-level CVR CSV hidden inside an innocuously named .zip
    # MUST be routed to cvr_canonical (aggregated) and NEVER emitted raw to tabular!
    hidden_cvr_zip = tmp_path / "county_export_2024.zip"
    dominion_4row = (
        "Mariposa County 2024 General,5.17.18.1,,,,\n"
        ",,,President (Vote For=1),President (Vote For=1),President (Vote For=1)\n"
        ",,,Alice,Bob,Undervote\n"
        ",,,DEM,REP,\n"
        "Cast Vote Record,Precinct,Ballot Type,ColA,ColB,ColC\n"
        "1,P01,Mail,1,0,0\n"
        "2,P01,Mail,1,0,0\n"
        "3,P02,InPerson,0,1,0\n"
    )
    with zipfile.ZipFile(hidden_cvr_zip, "w") as zf:
        zf.writestr("export_data.csv", dominion_4row)
        zf.writestr("county_summary.csv", "county,precinct,votes\nMariposa,P01,2\n")

    # Even when unpacked through unpack_tabular_zip, the hidden CVR member routes to cvr_df!
    res_mixed = unpack_tabular_zip(
        hidden_cvr_zip,
        source_r2_key="raw/ca/county_export_2024.zip",
        source_sha256="9" * 64,
    )
    assert res_mixed["cvr_rerouted_members"] == ["export_data.csv"]
    assert not res_mixed["cvr_df"].empty
    assert list(res_mixed["cvr_df"].columns) == list(CVR_CANONICAL_COLUMNS)
    assert int(res_mixed["cvr_df"]["votes"].sum()) == 3
    # Tabular output contains ONLY the clean summary row, ZERO ballot-level CVR columns/rows!
    assert len(res_mixed["tabular_df"]) == 1
    assert set(res_mixed["tabular_df"]["_source_member"]) == {"county_summary.csv"}

    # Pure hidden-CVR zip classifies directly as cvr_zip via content peek!
    pure_hidden_cvr = tmp_path / "innocent_name.zip"
    with zipfile.ZipFile(pure_hidden_cvr, "w") as zf:
        zf.writestr("data.csv", dominion_4row)
    cls = inspect_and_classify_zip(pure_hidden_cvr, r2_key="raw/ca/innocent_name.zip")
    assert cls["kind"] == "cvr_zip"


def test_inspect_and_classify_zip_census_cd_pl_and_other_kinds(tmp_path: Path) -> None:
    # Census CD18/CD19 PL zip selects ONLY *geo2020.cd* and skips 44 numeric segment files!
    cd_zip = tmp_path / "al2020.cd18.zip"
    with zipfile.ZipFile(cd_zip, "w") as zf:
        zf.writestr("algeo2020.cd18", "PLST|AL|040|00|00|000|00|0000001|0400000US01|01|Alabama\n")
        for seg in range(1, 45):
            zf.writestr(f"al000{seg:02d}2020.cd18", f"PLST|AL|000|00|{seg}|100|200\n")
    info_cd = inspect_and_classify_zip(cd_zip, r2_key="raw/census/al2020.cd18.zip")
    assert info_cd["kind"] == "census_cd_pl_zip"
    assert info_cd["selected_members"] == ["algeo2020.cd18"]

    # PDF bundle with readme.txt classifies as pdf_bundle_zip (NOT tabular_zip)!
    pdf_zip = tmp_path / "audits.zip"
    with zipfile.ZipFile(pdf_zip, "w") as zf:
        zf.writestr("readme.txt", "This archive contains official 2024 post-election audits.\n")
        zf.writestr("county_audit.pdf", _make_minimal_text_pdf(["Audit Report 2024"]))
    info_pdf = inspect_and_classify_zip(pdf_zip, r2_key="raw/co/audits.zip")
    assert info_pdf["kind"] == "pdf_bundle_zip"

    # JSON zip
    json_zip = tmp_path / "bills.zip"
    with zipfile.ZipFile(json_zip, "w") as zf:
        zf.writestr("bill/HB1.json", json.dumps({"bill": {"bill_id": 1, "state": "VA"}}))
    info_json = inspect_and_classify_zip(json_zip, r2_key="raw/legiscan/bills.zip")
    assert info_json["kind"] == "json_zip"

    # Binary/image-only zip -> other_unparsed
    bin_zip = tmp_path / "scans.zip"
    with zipfile.ZipFile(bin_zip, "w") as zf:
        zf.writestr("ballot_001.png", b"\x89PNG\r\n\x1a\nfake")
    info_bin = inspect_and_classify_zip(bin_zip, r2_key="raw/scans/scans.zip")
    assert info_bin["kind"] == "other_unparsed"


@pytest.mark.skipif(
    shutil.which("duckdb") is None or shutil.which("pdftotext") is None,
    reason="duckdb and pdftotext CLIs required for full end-to-end archive test",
)
def test_end_to_end_archive_normalizer_resume_and_blind_audit_pass(tmp_path: Path) -> None:
    # Prepare synthetic archives for ALL 5 kinds + planted quarantine/PII/CVR-leak controls!
    # 1. RCV .tar.xz
    tar_xz_p = tmp_path / "src_rcv.tar.xz"
    with tarfile.open(tar_xz_p, "w:xz") as tf:
        toi = (
            b"# TITLE: Alaska 2022 House\n"
            b"# ALTERNATIVE NAME 1: Peltola\n"
            b"# ALTERNATIVE NAME 2: Write-In\n"
            b"60: 1,2\n"
            b"15:\n"
        )
        ti = tarfile.TarInfo("ak_2022.toi")
        ti.size = len(toi)
        tf.addfile(ti, io.BytesIO(toi))

    # 2. .gpkg.gz
    gpkg_p = tmp_path / "src.gpkg"
    _duckdb_create_gpkg(gpkg_p, srs="EPSG:4326")
    gpkg_gz_bytes = gzip.compress(gpkg_p.read_bytes())

    # 3. .csv.bz2
    bz2_bytes = bz2.compress(b"county,office,votes\nFayette,Governor,900\nTotal,,900\n")

    # 4. Shapefile .zip
    shp_zip_p = tmp_path / "src_shp.zip"
    _duckdb_create_shapefile_zip(shp_zip_p, include_pii_col=False)

    # 5. Census CD18 .zip
    cd_buf = io.BytesIO()
    with zipfile.ZipFile(cd_buf, "w") as zf:
        zf.writestr("degeo2020.cd18", "PLST|DE|040|00|00|000|00|0000001|0400000US10|10|Delaware\n")
        zf.writestr("de000012020.cd18", "PLST|DE|000|00|01|999\n")

    # 6. Hidden-CVR .zip
    hid_cvr_buf = io.BytesIO()
    with zipfile.ZipFile(hid_cvr_buf, "w") as zf:
        zf.writestr(
            "ballots.csv",
            "Cast Vote Record,Precinct,Ballot Style,Governor\n1,P1,Mail,Alice\n2,P1,Mail,Alice\n",
        )

    # 7. PII-only .zip (MUST fail closed!)
    pii_buf = io.BytesIO()
    with zipfile.ZipFile(pii_buf, "w") as zf:
        zf.writestr("rolls.csv", "voter_id,first_name,last_name\n1,Jane,Doe\n")

    # 8. KY recap PDF tar.gz (1 valid text PDF + 1 PII-flagged PDF that MUST be blocked!)
    ky_tar_buf = io.BytesIO()
    good_pdf = _make_minimal_text_pdf(
        [
            "2022 General Election Official Recap Report - Fayette County KY",
            "Contest                   Machine Votes   Absentee Votes   Total",
            "US Senate                        12,450            2,310  14,760",
            "Statewide Total                  12,450            2,310  14,760",
        ]
    )
    pii_pdf = _make_minimal_text_pdf(
        [
            "Confidential Exit Checklist - Social Security and Date of Birth",
            "Voter ID #12345  Jane Doe  1980-01-01",
        ]
    )
    with tarfile.open(fileobj=ky_tar_buf, mode="w:gz") as tf:
        for name, data in (
            ("fayette_2022_recap.pdf", good_pdf),
            ("leaked_checklist.pdf", pii_pdf),
            ("._fayette_2022_recap.pdf", b"\x00\x05\x16\x07junk"),
        ):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    bad_known_key = next(iter(KNOWN_MISLABELED_MIRROR_KEYS))
    blobs = {
        "raw/rcv/ak_2022.tar.xz": tar_xz_p.read_bytes(),
        "raw/gis/dc_sites.gpkg.gz": gpkg_gz_bytes,
        "raw/ky/turnout.csv.bz2": bz2_bytes,
        "raw/gis/ca_precincts.zip": shp_zip_p.read_bytes(),
        "raw/census/de2020.cd18.zip": cd_buf.getvalue(),
        "raw/ca/hidden_cvr.zip": hid_cvr_buf.getvalue(),
        "raw/fl/pii_only.zip": pii_buf.getvalue(),
        KY_RECAP_TAR_R2_KEY: ky_tar_buf.getvalue(),
        "raw/priv/restricted.zip": cd_buf.getvalue(),
        bad_known_key: bz2_bytes,
    }

    records = [
        {
            "r2_key": "raw/rcv/ak_2022.tar.xz",
            "sha256": "a" * 64,
            "source_group": "rcv_fairvote",
            "license_class": "open_academic_civic",
            "stored_bytes": len(blobs["raw/rcv/ak_2022.tar.xz"]),
            "declared_ext": ".xz",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "unverified_third_party_mirror",
        },
        {
            "r2_key": "raw/gis/dc_sites.gpkg.gz",
            "sha256": "b" * 64,
            "source_group": "gis_dc",
            "license_class": "public_domain_state",
            "stored_bytes": len(blobs["raw/gis/dc_sites.gpkg.gz"]),
            "declared_ext": ".gpkg.gz",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        {
            "r2_key": "raw/ky/turnout.csv.bz2",
            "sha256": "c" * 64,
            "source_group": "tier2_ky",
            "license_class": "public_domain_state",
            "stored_bytes": len(blobs["raw/ky/turnout.csv.bz2"]),
            "declared_ext": ".bz2",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        {
            "r2_key": "raw/gis/ca_precincts.zip",
            "sha256": "d" * 64,
            "source_group": "gis_ca",
            "license_class": "public_domain_county",
            "stored_bytes": len(blobs["raw/gis/ca_precincts.zip"]),
            "declared_ext": ".zip",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        {
            "r2_key": "raw/census/de2020.cd18.zip",
            "sha256": "e" * 64,
            "source_group": "census_cd18",
            "license_class": "public_domain_federal",
            "stored_bytes": len(blobs["raw/census/de2020.cd18.zip"]),
            "declared_ext": ".zip",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        {
            "r2_key": "raw/ca/hidden_cvr.zip",
            "sha256": "f" * 64,
            "source_group": "tier4_serp_ca",
            "license_class": "public_domain_county",
            "stored_bytes": len(blobs["raw/ca/hidden_cvr.zip"]),
            "declared_ext": ".zip",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        {
            "r2_key": "raw/fl/pii_only.zip",
            "sha256": "0" * 64,
            "source_group": "tier4_serp_fl",
            "license_class": "public_domain_county",
            "stored_bytes": len(blobs["raw/fl/pii_only.zip"]),
            "declared_ext": ".zip",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        {
            "r2_key": KY_RECAP_TAR_R2_KEY,
            "sha256": "1" * 64,
            "source_group": "tier2_ky",
            "license_class": "public_domain_state",
            "stored_bytes": len(blobs[KY_RECAP_TAR_R2_KEY]),
            "declared_ext": ".tar.gz",
            "route": "tar_bundle",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        # Sidecar .parts.json must be skipped cleanly!
        {
            "r2_key": "raw/huge/images.zip.parts.json",
            "sha256": "2" * 64,
            "source_group": "images",
            "license_class": "public_domain_county",
            "stored_bytes": 100,
            "declared_ext": ".zip",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        # Private restricted license MUST be skipped fail-closed!
        {
            "r2_key": "raw/priv/restricted.zip",
            "sha256": "3" * 64,
            "source_group": "priv",
            "license_class": "private_browser_or_terms_restricted",
            "stored_bytes": len(blobs["raw/priv/restricted.zip"]),
            "declared_ext": ".zip",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "official_or_primary",
        },
        # Known mislabeled mirror key MUST be skipped fail-closed!
        {
            "r2_key": bad_known_key,
            "sha256": "4" * 64,
            "source_group": "vdb",
            "license_class": "open_academic_civic",
            "stored_bytes": 100,
            "declared_ext": ".bz2",
            "route": "unmapped",
            "quarantine_reason": "",
            "source_trust": "unverified_third_party_mirror",
        },
    ]

    stage_dir = tmp_path / "stage"
    client = _FakeR2Client(blobs)
    cat = run_archive_normalization(
        records,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        workers=2,
        keep_local=True,
        upload=False,
        min_free_gib=0.1,
    )
    assert_no_private_leaks(cat, label="test_archives_catalog")

    # 7 clean archives processed (rcv tar.xz, gpkg.gz, bz2, shp, cd18, hidden cvr, ky_tar)
    assert cat["summary"]["archives_processed"] == 7
    assert cat["summary"]["archives_skipped"] == 3  # pii_only.zip, restricted.zip, bad_known_key
    assert set(cat["families"].keys()) == {"cvr_canonical", "geojson", "pdf_reports", "tabular"}
    assert cat["families"]["cvr_canonical"]["parquet_count"] == 2
    assert cat["families"]["geojson"]["parquet_count"] == 2
    # turnout.csv.bz2 + Census degeo2020.cd18 + de000012020.cd18 = 3 Parquets
    assert cat["families"]["tabular"]["parquet_count"] == 3
    assert cat["summary"]["pdf_documents_extracted"] == 1  # leaked_checklist.pdf blocked!

    # Verify distinct arch_ prefixes across all silver/v1/ families!
    silver_v1 = stage_dir / "silver" / "v1"
    for pq_file in silver_v1.rglob("*.parquet"):
        assert pq_file.name.startswith("arch_"), f"Missing arch_ prefix on {pq_file.name}"

    # Verify Phase 3 blind audit gate passes with ZERO P0 failures!
    audit_receipt = audit_silver_directory(silver_v1, sample_size=25, seed=42)
    assert audit_receipt["verdict"] == "PASS", f"Audit failed: {audit_receipt['p0_failures']}"
    assert audit_receipt["p0_failure_count"] == 0

    # Verify --resume skips all already-processed archives without re-downloading!
    client2 = _FakeR2Client(blobs)
    cat_resume = run_archive_normalization(
        records,
        client=client2,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        workers=2,
        keep_local=True,
        upload=False,
        resume=True,
        min_free_gib=0.1,
    )
    assert cat_resume["summary"]["archives_resumed"] == 7
    assert cat_resume["summary"]["archives_processed"] == 0
    # Only non-resumed pii_only.zip was downloaded (restricted/bad_known blocked pre-download).
    assert client2.downloads == ["raw/fl/pii_only.zip"]


def test_preflib_legacy_format_utf16_bz2_dominion_json_zip_and_corrupt_gpkg(
    tmp_path: Path,
) -> None:
    # 1. Legacy pre-2022 PrefLib format
    legacy_toi = (
        "3\n1,Candidate A\n2,Candidate B\n3,Write-In\n30,30,3\n15,1,2\n10,2,3\n5,\n"
    ).encode("utf-8")
    df_leg = parse_preflib_toi_bytes(
        legacy_toi,
        source_r2_key="raw/rcv/me_2018_cd2.toi",
        source_sha256="a" * 64,
        state_abbr="ME",
    )
    assert list(df_leg.columns) == list(CVR_CANONICAL_COLUMNS)
    assert int(df_leg.loc[df_leg["ballot_type"] == "rcv_rank_1", "votes"].sum()) == 30
    assert int(df_leg.loc[df_leg["is_undervote"], "votes"].sum()) == 5
    assert int(df_leg.loc[df_leg["is_writein"], "votes"].sum()) == 10

    # 2. UTF-16 BOM .csv.bz2 with a stray SQL Server NUL byte decodes cleanly
    utf16_text = "county\tprecinct\tvotes\n" + ("ANSON\tP01\t12\n" * 20) + "ANSON\tP02\t34\x00\n"
    utf16_bz2 = tmp_path / "nc_utf16.csv.bz2"
    utf16_bz2.write_bytes(bz2.compress(utf16_text.encode("utf-16")))
    fam, df_u16, _, reason = unpack_bz2_tabular_or_cvr(
        utf16_bz2,
        source_r2_key="raw/nc/nc_utf16.csv.bz2",
        source_sha256="b" * 64,
    )
    assert fam == "tabular"
    assert reason == ""
    assert len(df_u16) == 21
    assert all("\ufffd" not in c and "\x00" not in c for c in df_u16.columns)

    # 3. Dominion JSON CVR .zip with manifests + stray binary .txt member still succeeds!
    dom_zip = tmp_path / "dom_json_bundle.zip"
    with zipfile.ZipFile(dom_zip, "w") as zf:
        zf.writestr(
            "ContestManifest.json",
            json.dumps({"List": [{"Id": 7, "Description": "Governor"}]}),
        )
        zf.writestr(
            "CandidateManifest.json",
            json.dumps({"List": [{"Id": 71, "Description": "Jane Doe"}]}),
        )
        zf.writestr(
            "CvrExport_0.json",
            json.dumps(
                {
                    "Sessions": [
                        {
                            "CountingGroupId": "Mail",
                            "Original": {
                                "PrecinctPortionId": "P1",
                                "Cards": [
                                    {
                                        "Contests": [
                                            {
                                                "Id": 7,
                                                "Marks": [{"CandidateId": 71, "IsVote": True}],
                                            }
                                        ]
                                    }
                                ],
                            },
                        }
                    ]
                }
            ),
        )
        zf.writestr("binary_junk.txt", b"\x00\x01\x02\x03" * 200)

    info_dom = inspect_and_classify_zip(dom_zip, r2_key="raw/vdb/dom_json_bundle.zip")
    assert info_dom["kind"] == "cvr_zip"
    from r2_silver_intake.intake.adapters.archive_unpacker import parse_cvr_zip

    df_dom = parse_cvr_zip(
        dom_zip,
        source_r2_key="raw/vdb/dom_json_bundle.zip",
        source_sha256="c" * 64,
    )
    assert list(df_dom.columns) == list(CVR_CANONICAL_COLUMNS)
    assert int(df_dom["votes"].sum()) == 1
    assert set(df_dom["contest_name"]) == {"Governor"}
    assert set(df_dom["selection_name"]) == {"Jane Doe"}

    # 4. Corrupt .gpkg raises cleanly without leaking private host paths!
    if shutil.which("duckdb") is not None:
        bad_gpkg = tmp_path / "broken.gpkg"
        bad_gpkg.write_bytes(b"not a valid geopackage sqlite database")
        with pytest.raises(RuntimeError) as exc_info:
            convert_gis_to_geojson_silver(
                bad_gpkg,
                source_r2_key="raw/gis/broken.gpkg",
                source_sha256="d" * 64,
            )
        assert_no_private_leaks(str(exc_info.value), label="corrupt_gpkg_error")


def test_cli_parser_smoke() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "--schema-catalog",
            "schema_catalog.parquet",
            "--stage-dir",
            "stage",
            "--max-file-mib",
            "350",
            "--max-rps",
            "1.2",
            "--workers",
            "2",
            "--keep-local",
            "--resume",
            "--limit",
            "5",
            "--kinds",
            "zip,xz,gpkg,bz2,ky_tar",
        ]
    )
    assert args.max_file_mib == 350
    assert args.max_rps == 1.2
    assert args.workers == 2
    assert args.keep_local is True
    assert args.resume is True
    assert args.limit == 5


def test_unpack_tabular_zip_headerless_census_acs_preserves_all_rows_and_uniform_schema(
    tmp_path: Path,
) -> None:
    """BUG-4a: Headerless Census ACS sequence ZIPs retain row 0 with uniform col_0..N schema."""
    acs_zip = tmp_path / "20191mi0178000.zip"
    e_lines = (
        "ACSSF,2019e1,mi,000,0178,0000001,7562464,1565440,1672945,2581484\n"
        "ACSSF,2019e1,mi,000,0178,0000002,5557024,1256811,1262002,1830424\n"
        "ACSSF,2019e1,mi,000,0178,0000003,2005440,308629,410943,751060\n"
    )
    m_lines = (
        "ACSSF,2019m1,mi,000,0178,0000001,9607,5480,6851,5876\n"
        "ACSSF,2019m1,mi,000,0178,0000002,18604,9069,9711,10126\n"
        "ACSSF,2019m1,mi,000,0178,0000003,17909,7812,8369,9724\n"
    )
    with zipfile.ZipFile(acs_zip, "w") as zf:
        zf.writestr("e20191mi0178000.txt", e_lines)
        zf.writestr("m20191mi0178000.txt", m_lines)

    res = unpack_tabular_zip(
        acs_zip,
        source_r2_key="raw/core-and-tier-a/raw/census_cvap/2019/20191mi0178000.zip",
        source_sha256="a" * 64,
    )
    df = res["tabular_df"]
    assert len(df) == 6  # 0 rows dropped (both row 0s preserved!)
    expected_data_cols = [f"col_{i}" for i in range(10)]
    assert list(df.columns) == expected_data_cols + [
        "_source_r2_key",
        "_source_sha256",
        "_source_member",
    ]
    # First data rows from both members are intact, not promoted to numeric column names.
    assert "7562464" not in df.columns
    assert "9607" not in df.columns
    e_rows = df.loc[df["_source_member"] == "e20191mi0178000.txt"]
    m_rows = df.loc[df["_source_member"] == "m20191mi0178000.txt"]
    assert list(e_rows["col_6"]) == ["7562464", "5557024", "2005440"]
    assert list(m_rows["col_6"]) == ["9607", "18604", "17909"]

    # Normal headed CSV with year columns inside a ZIP must preserve real headers.
    headed_zip = tmp_path / "state_turnout_years.zip"
    with zipfile.ZipFile(headed_zip, "w") as zf:
        zf.writestr(
            "turnout.csv",
            "County,State,2018,2020,2022,2024\nAdams,CO,100,200,300,400\nBoulder,CO,150,250,350,450\n",
        )
    res_headed = unpack_tabular_zip(
        headed_zip,
        source_r2_key="raw/co/state_turnout_years.zip",
        source_sha256="b" * 64,
    )
    df_h = res_headed["tabular_df"]
    assert len(df_h) == 2
    assert list(df_h.columns)[:6] == ["county", "state", "2018", "2020", "2022", "2024"]


def test_legiscan_unpack_json_zip_filters_people_and_splits_bills_rollcalls(tmp_path: Path) -> None:
    """LegiScan JSON ZIP: no 5000 cap, /people/ filtered before limit, bills/rollcalls split."""
    from r2_silver_intake.intake.adapters.archive_unpacker import unpack_json_zip

    leg_zip = tmp_path / "VA_2024_legiscan.zip"
    with zipfile.ZipFile(leg_zip, "w") as zf:
        for i in range(10):
            zf.writestr(
                f"VA/people/person_{i}.json",
                json.dumps({"person": {"people_id": i, "name": f"Rep {i}"}}),
            )
        for i in range(4):
            zf.writestr(
                f"VA/bill/HB{i}.json",
                json.dumps({"bill": {"bill_id": 100 + i, "bill_number": f"HB{i}", "state": "VA"}}),
            )
        for i in range(2):
            zf.writestr(
                f"VA/vote/RC{i}.json",
                json.dumps({"roll_call": {"roll_call_id": 500 + i, "yea": 60, "nay": 40}}),
            )

    # Default max_members=None ingests ALL bills + rollcalls, filters all 10 /people/!
    res = unpack_json_zip(leg_zip, source_r2_key="raw/legiscan/VA_2024.zip", source_sha256="a" * 64)
    assert res["people_filtered_count"] == 10
    assert len(res["bills_df"]) == 4
    assert len(res["rollcalls_df"]) == 2
    assert "bill_number" in res["bills_df"].columns
    assert "bill_number" not in res["rollcalls_df"].columns
    assert "yea" in res["rollcalls_df"].columns
    assert "yea" not in res["bills_df"].columns
    assert res["conservation"]["archive_members_total"] == 16
    assert res["conservation"]["archive_members_ingested"] == 6
    assert res["conservation"]["people_filtered_count"] == 10

    # With explicit max_members=3, /people/ members are filtered BEFORE counting the limit!
    res_lim = unpack_json_zip(
        leg_zip,
        source_r2_key="raw/legiscan/VA_2024.zip",
        source_sha256="a" * 64,
        max_members=3,
    )
    assert res_lim["people_filtered_count"] == 10
    assert res_lim["conservation"]["archive_members_ingested"] == 3


def test_stream_census_cd_pl_zip_duckdb_45_of_45_typed_streaming(tmp_path: Path) -> None:
    """Census CD119 pipe-delimited headerless zip streams 1-by-1 via DuckDB with 45/45 receipt."""
    import duckdb

    from r2_silver_intake.intake.adapters.archive_unpacker import stream_census_cd_pl_zip_duckdb

    cd_zip = tmp_path / "dc2020.cd19.zip"
    with zipfile.ZipFile(cd_zip, "w") as zf:
        # 97-col headerless geo2020 member with leading-zero FIPS strings
        geo_rows = [
            "|".join(
                ["CD119", "DC", "040", "00", "00", "000", "00", f"{r:07d}", "0400000US11", "11"]
                + ["01" if c == 10 else str(c * r) for c in range(10, 97)]
            )
            for r in range(1, 6)
        ]
        zf.writestr("dcgeo2020.cd19", "\n".join(geo_rows) + "\n")
        # 44 headerless data segments (mix of 66-col -> pad 2 and 239-col -> pad 3)
        for seg in range(1, 45):
            ncols = 66 if seg % 2 == 0 else 239
            seg_rows = [
                "|".join(
                    ["CD119", "DC", "000", f"{seg:02d}", f"{r:07d}"]
                    + [str(r * 100 + c) for c in range(5, ncols)]
                )
                for r in range(1, 6)
            ]
            zf.writestr(f"dc000{seg:02d}2020.cd19", "\n".join(seg_rows) + "\n")

    info = inspect_and_classify_zip(cd_zip, r2_key="raw/census/cd119/dc2020.cd19.zip")
    assert info["kind"] == "census_cd_pl_zip"
    assert len(info["census_segment_members"]) == 44
    assert len(info["census_all_members"]) == 45
    assert info["selected_members"] == ["dcgeo2020.cd19"]

    out_dir = tmp_path / "census_out"
    receipt = stream_census_cd_pl_zip_duckdb(
        cd_zip,
        out_dir=out_dir,
        source_r2_key="raw/census/cd119/dc2020.cd19.zip",
        source_sha256="f" * 64,
    )
    assert receipt["archive_members_total"] == 45
    assert receipt["archive_members_ingested"] == 45
    assert receipt["archive_members_skipped"] == 0
    assert receipt["member_conservation_ok"] is True

    # Verify geo2020 preserves leading-zero FIPS as VARCHAR and numeric cols remain typed!
    geo_entry = next(e for e in receipt["outputs"] if e["is_geo"])
    seg1_entry = next(e for e in receipt["outputs"] if e["segment_id"] == "seg00001")
    con = duckdb.connect(":memory:")
    geo_desc = dict(
        (r[0], r[1])
        for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{geo_entry['parquet_path']}')"
        ).fetchall()
    )
    assert geo_desc["column02"] == "VARCHAR"  # SUMLEV '040'
    assert geo_desc["column07"] == "VARCHAR"  # LOGRECNO '0000001'
    assert geo_desc["column10"] == "VARCHAR"  # detected leading-zero '01'
    seg1_desc = dict(
        (r[0], r[1])
        for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{seg1_entry['parquet_path']}')"
        ).fetchall()
    )
    assert seg1_desc["column000"] == "VARCHAR"  # FILEID
    assert seg1_desc["column004"] == "VARCHAR"  # LOGRECNO
    assert seg1_desc["column005"] == "BIGINT"  # typed numeric count
    con.close()


def test_posix_truncated_magic_parquet_fixed_width_and_fail_closed_bad_rows(
    tmp_path: Path,
) -> None:
    """Magic sniffing on truncated POSIX names, .parquet/.txt fixed-width, and strict bad_rows."""
    import pandas as pd

    from r2_silver_intake.intake.adapters.archive_unpacker import (
        _read_delimited_text_to_df,
        detect_fixed_width_colspecs,
        sniff_member_format_by_magic,
    )

    # 1. Magic sniffing on truncated POSIX extensions
    pq_src = tmp_path / "sample.parquet"
    pd.DataFrame({"county": ["Tarrant", "Dallas"], "votes": ["100", "200"]}).to_parquet(
        pq_src, index=False
    )
    pq_bytes = pq_src.read_bytes()
    assert sniff_member_format_by_magic(pq_bytes, "very/long/posix/truncated_name.p") == "parquet"
    assert sniff_member_format_by_magic(b"%PDF-1.4\n", "truncated.pd") == "pdf"
    assert sniff_member_format_by_magic(b'{"type":"Topology","objects":{}}', "t.j") == "geojson"

    # 2. Fixed-width .txt detection
    fw_text = (
        "STATE  COUNTY   VOTES\n"
        "TX     Tarrant  12345\n"
        "TX     Dallas   67890\n"
        "CA     Alameda  54321\n"
    )
    assert len(detect_fixed_width_colspecs(fw_text.splitlines())) == 3

    # 3. unpack_tabular_zip reads .parquet, magic-byte truncated parquet, and fixed-width .txt
    mixed_zip = tmp_path / "mixed_formats.zip"
    with zipfile.ZipFile(mixed_zip, "w") as zf:
        zf.writestr("tarrant.parquet", pq_bytes)
        zf.writestr("truncated_name.p", pq_bytes)
        zf.writestr("fixed_results.txt", fw_text)
    res = unpack_tabular_zip(
        mixed_zip, source_r2_key="raw/tx/mixed_formats.zip", source_sha256="1" * 64
    )
    assert res["conservation"]["archive_members_ingested"] == 3
    assert res["conservation"]["archive_members_skipped"] == 0
    assert res["bad_rows"] == 0
    assert len(res["tabular_df"]) == 7  # 2 + 2 + 3

    # 4. Ragged CSV fails closed instead of silently skipping via on_bad_lines="skip"!
    ragged_csv = "county,precinct,votes\nAda,P1,100\nBoise,P2,200,EXTRA_BAD_COL\nCanyon,P3,300\n"
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded"):
        _read_delimited_text_to_df(ragged_csv, bad_rows_allowed=0)

    # With explicit bad_rows_allowed=1, counts exact bad_rows=1 cleanly.
    df_allow = _read_delimited_text_to_df(ragged_csv, bad_rows_allowed=1)
    assert df_allow.attrs["bad_rows"] == 1
    assert len(df_allow) == 2

    # Inside unpack_tabular_zip, ragged CSV is recorded in skipped_members (NOT silently dropped!).
    bad_zip = tmp_path / "ragged.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("bad.csv", ragged_csv)
    res_bad = unpack_tabular_zip(
        bad_zip, source_r2_key="raw/bad/ragged.zip", source_sha256="2" * 64
    )
    assert res_bad["tabular_df"].empty
    assert res_bad["conservation"]["archive_members_skipped"] == 1
    assert "csv_bad_rows_exceeded" in res_bad["skipped_members"][0]["reason"]


def test_census_txgeo_zzzzzz_row_12k_segment_dot_and_decimal_past_10k(tmp_path: Path) -> None:
    """P0-1/P0-2: txgeo2020 ZZZZZZ at row 12k+, '.' and '38.4' past row 10k, metadata, fallback."""
    import duckdb

    from r2_silver_intake.intake.adapters.archive_unpacker import stream_census_cd_pl_zip_duckdb

    n_rows = 12_100
    tx_zip = tmp_path / "tx2020.cd19.zip"
    geo_lines: list[str] = []
    seg_lines: list[str] = []
    for r in range(1, n_rows + 1):
        # Put 'ZZZZZZ' in VTD (idx 77), 'ZZ' in CD119 (idx 64), leading-zero STATE/COUNTY
        vtd = "ZZZZZZ" if r == 12_050 else "000101"
        cd119 = "ZZ" if r == 12_050 else "01"
        pop = "." if r == 12_010 else str(r * 10)
        lat = "." if r == 12_011 else "+30.2672"
        lon = "-" if r == 12_012 else "-097.7431"
        row = ["01" if c in (12, 14) else ("040" if c == 2 else str(c)) for c in range(97)]
        row[0] = "CD119"
        row[1] = "TX"
        row[7] = f"{r:07d}"
        row[8] = f"1000000US48{r:010d}"
        row[12] = "48"
        row[14] = "001"
        row[64] = cd119
        row[77] = vtd
        row[84] = str(r * 100)  # AREALAND
        row[85] = str(r * 5)  # AREAWATR
        row[86] = f"Block {r}"  # BASENAME
        row[87] = f"Block {r}, TX"  # NAME
        row[90] = pop  # POP100
        row[91] = str(r * 4)  # HU100
        row[92] = lat  # INTPTLAT
        row[93] = lon  # INTPTLON
        geo_lines.append("|".join(row))

        # Segment past row 10,000 has '.' and decimal '38.4'
        val = "38.4" if r == 10_500 else ("." if r == 10_600 else str(r))
        seg_lines.append(f"CD119|TX|000|01|{r:07d}|{val}")

    with zipfile.ZipFile(tx_zip, "w") as zf:
        zf.writestr("txgeo2020.cd19", "\n".join(geo_lines) + "\n")
        zf.writestr("tx000012020.cd19", "\n".join(seg_lines) + "\n")

    receipt = stream_census_cd_pl_zip_duckdb(
        tx_zip,
        out_dir=tmp_path / "tx_out",
        source_r2_key="raw/census/cd119/tx2020.cd19.zip",
        source_sha256="a" * 64,
    )
    assert receipt["member_conservation_ok"] is True
    assert receipt["census_vintage"] == "2020"
    assert receipt["congress_vintage"] == "cd119"
    assert receipt["has_das_noise"] is True

    geo_out = next(e for e in receipt["outputs"] if e["is_geo"])
    seg_out = next(e for e in receipt["outputs"] if not e["is_geo"])
    assert geo_out["census_vintage"] == "2020"
    assert geo_out["congress_vintage"] == "cd119"
    assert geo_out["has_das_noise"] is True
    assert geo_out["all_varchar_fallback"] is False

    con = duckdb.connect(":memory:")
    geo_desc = dict(
        (r[0], r[1])
        for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{geo_out['parquet_path']}')"
        ).fetchall()
    )
    # Exactly the 6 numeric cols are BIGINT/DOUBLE; all 91 others are VARCHAR.
    assert geo_desc["column84"] == "BIGINT"  # AREALAND
    assert geo_desc["column85"] == "BIGINT"  # AREAWATR
    assert geo_desc["column90"] == "BIGINT"  # POP100
    assert geo_desc["column91"] == "BIGINT"  # HU100
    assert geo_desc["column92"] == "DOUBLE"  # INTPTLAT
    assert geo_desc["column93"] == "DOUBLE"  # INTPTLON
    assert geo_desc["column12"] == "VARCHAR"  # STATE
    assert geo_desc["column14"] == "VARCHAR"  # COUNTY '001'
    assert geo_desc["column64"] == "VARCHAR"  # CD119 'ZZ'
    assert geo_desc["column77"] == "VARCHAR"  # VTD 'ZZZZZZ'
    assert sum(1 for t in geo_desc.values() if t == "VARCHAR") == 91

    zz_row = con.execute(
        f"SELECT column14, column64, column77 FROM read_parquet('{geo_out['parquet_path']}') "
        "WHERE column07 = '0012050'"
    ).fetchone()
    assert zz_row == ("001", "ZZ", "ZZZZZZ")

    dot_pop = con.execute(
        f"SELECT column90 FROM read_parquet('{geo_out['parquet_path']}') WHERE column07 = '0012010'"
    ).fetchone()
    assert dot_pop == (None,)

    seg_desc = dict(
        (r[0], r[1])
        for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{seg_out['parquet_path']}')"
        ).fetchall()
    )
    assert seg_desc["column5"] == "DOUBLE"
    dec_val = con.execute(
        f"SELECT column5 FROM read_parquet('{seg_out['parquet_path']}') WHERE column4 = '0010500'"
    ).fetchone()
    dot_val = con.execute(
        f"SELECT column5 FROM read_parquet('{seg_out['parquet_path']}') WHERE column4 = '0010600'"
    ).fetchone()
    assert dec_val == (38.4,)
    assert dot_val == (None,)
    con.close()

    # Non-97-col geo2020 falls back cleanly to all_varchar=True.
    odd_zip = tmp_path / "odd2020.pl.zip"
    with zipfile.ZipFile(odd_zip, "w") as zf:
        zf.writestr("zzgeo2020.pl", "PLST|ZZ|040|00|00|000|00|0000001|0400000US01|01|Extra\n")
    odd_rec = stream_census_cd_pl_zip_duckdb(
        odd_zip, out_dir=tmp_path / "odd_out", source_r2_key="raw/census/odd2020.pl.zip"
    )
    assert odd_rec["member_conservation_ok"] is True
    assert odd_rec["congress_vintage"] == "pl94_171"
    assert odd_rec["outputs"][0]["all_varchar_fallback"] is True


def test_stream_census_cd_pl_zip_duckdb_latin1_geo_member(tmp_path: Path) -> None:
    """Latin-1 bytes in Census CD119 geo2020 decode cleanly to valid UTF-8 Parquet."""
    import duckdb

    from r2_silver_intake.intake.adapters.archive_unpacker import stream_census_cd_pl_zip_duckdb

    pr_zip = tmp_path / "pr2020.cd19.zip"
    geo_row = ["01" if c in (12, 14) else ("040" if c == 2 else str(c)) for c in range(97)]
    geo_row[0] = "CD119"
    geo_row[1] = "PR"
    geo_row[7] = "0000007"
    geo_row[8] = "5101900US72980"
    geo_row[12] = "72"
    geo_row[14] = "011"
    geo_row[84] = "102123456"
    geo_row[85] = "54321"
    geo_row[86] = "Añasco"
    geo_row[87] = "Doña Ana"
    geo_row[88] = "Cañon City"
    geo_row[90] = "25590"
    geo_row[91] = "11000"
    geo_row[92] = "+18.2856"
    geo_row[93] = "-067.1404"
    geo_bytes = ("|".join(geo_row) + "\n").encode("latin-1")
    # Confirm fixture actually contains raw Latin-1 non-UTF-8 bytes.
    assert b"A\xf1asco|Do\xf1a Ana|Ca\xf1on City" in geo_bytes

    seg_bytes = b"CD119|PR|000|01|0000007|25590|11000\n"
    with zipfile.ZipFile(pr_zip, "w") as zf:
        zf.writestr("prgeo2020.cd19", geo_bytes)
        zf.writestr("pr000012020.cd19", seg_bytes)

    receipt = stream_census_cd_pl_zip_duckdb(
        pr_zip,
        out_dir=tmp_path / "pr_out",
        source_r2_key="raw/census/cd119/pr2020.cd19.zip",
        source_sha256="b" * 64,
    )
    assert receipt["archive_members_total"] == 2
    assert receipt["archive_members_ingested"] == 2
    assert receipt["archive_members_skipped"] == 0
    assert receipt["member_conservation_ok"] is True

    seg_ids = {e["segment_id"] for e in receipt["outputs"]}
    assert seg_ids == {"geo2020", "seg00001"}

    geo_entry = next(e for e in receipt["outputs"] if e["segment_id"] == "geo2020")
    seg_entry = next(e for e in receipt["outputs"] if e["segment_id"] == "seg00001")
    assert geo_entry["detected_encoding"] == "cp1252"
    assert seg_entry["detected_encoding"] == "utf-8"
    con = duckdb.connect(":memory:")
    decoded = con.execute(
        f"SELECT column86, column87, column88 FROM read_parquet('{geo_entry['parquet_path']}')"
    ).fetchone()
    con.close()
    assert decoded == ("Añasco", "Doña Ana", "Cañon City")

    # Also verify the all_varchar fallback branch decodes CP1252/Latin-1 cleanly.
    odd_zip = tmp_path / "pr_odd.cd19.zip"
    with zipfile.ZipFile(odd_zip, "w") as zf:
        zf.writestr("prgeo2020.cd19", b"CD119|PR|040|A\xf1asco|Do\xf1a Ana|Ca\xf1on City\n")
    odd_rec = stream_census_cd_pl_zip_duckdb(
        odd_zip,
        out_dir=tmp_path / "pr_odd_out",
        source_r2_key="raw/census/cd119/pr_odd.cd19.zip",
    )
    assert odd_rec["member_conservation_ok"] is True
    assert odd_rec["outputs"][0]["all_varchar_fallback"] is True
    assert odd_rec["outputs"][0]["detected_encoding"] == "cp1252"
    odd_pq = odd_rec["outputs"][0]["parquet_path"]
    con = duckdb.connect(":memory:")
    odd_decoded = con.execute(
        f"SELECT column3, column4, column5 FROM read_parquet('{odd_pq}')"
    ).fetchone()
    con.close()
    assert odd_decoded == ("Añasco", "Doña Ana", "Cañon City")


def test_detect_census_member_encoding_edge_cases(tmp_path: Path) -> None:
    """_detect_census_member_encoding handles BOM, chunk splits, CP1252, and ISO-8859-1."""
    from r2_silver_intake.intake.adapters.archive_unpacker import _detect_census_member_encoding

    # 1. UTF-8 with BOM and valid UTF-8 multibyte sequence containing byte 0x81 (Á = c3 81).
    p_bom = tmp_path / "utf8_bom.txt"
    p_bom.write_bytes(b"\xef\xbb\xbfCD119|PR|\xc3\x81nasco|A\xc3\xb1asco\n")
    assert _detect_census_member_encoding(p_bom, chunk_size=4) == "utf-8"

    # 2. Split 2-byte UTF-8 character across chunk_size=4 boundary.
    p_split = tmp_path / "utf8_split.txt"
    payload = b"abc\xc3\xb1xyz"
    assert payload[3:5] == b"\xc3\xb1"
    p_split.write_bytes(payload)
    assert _detect_census_member_encoding(p_split, chunk_size=4) == "utf-8"

    # 3. Truncated multibyte UTF-8 at EOF falls back to cp1252.
    p_trunc = tmp_path / "utf8_trunc.txt"
    p_trunc.write_bytes(b"abc\xc3")
    assert _detect_census_member_encoding(p_trunc, chunk_size=4) == "cp1252"

    # 4. CP1252 smart quote (0x92) and en-dash (0x96) select cp1252.
    p_cp1252 = tmp_path / "cp1252.txt"
    p_cp1252.write_bytes(b"St. John\x92s|North\x96South|A\xf1asco\n")
    assert _detect_census_member_encoding(p_cp1252, chunk_size=4) == "cp1252"

    # 5. Undefined CP1252 byte 0x81 selects iso-8859-1 (even after earlier non-UTF-8 chunk).
    p_iso = tmp_path / "iso.txt"
    p_iso.write_bytes(b"A\xf1asco|bad\x81byte\n")
    assert _detect_census_member_encoding(p_iso, chunk_size=4) == "iso-8859-1"


def test_stream_census_cd_pl_zip_duckdb_cp1252_quotes_blank_line_and_iso(
    tmp_path: Path,
) -> None:
    """CP1252 0x92/0x96, literal unclosed quotes, leading blank line, and 0x81 iso-8859-1."""
    import duckdb

    from r2_silver_intake.intake.adapters.archive_unpacker import stream_census_cd_pl_zip_duckdb

    def _geo_row(logrecno: str, basename: str, name: str) -> str:
        row = ["01" if c in (12, 14) else ("040" if c == 2 else str(c)) for c in range(97)]
        row[0] = "CD119"
        row[1] = "TX"
        row[7] = logrecno
        row[8] = f"5311900US48{logrecno}"
        row[12] = "48"
        row[14] = "001"
        row[84] = "100"
        row[85] = "50"
        row[86] = basename
        row[87] = name
        row[90] = "123"
        row[91] = "45"
        row[92] = "+30.0"
        row[93] = "-97.0"
        return "|".join(row)

    # 97-col typed member with leading blank line, CP1252 0x92/0x96, and literal unclosed quote.
    geo_bytes = (
        "\n"
        + _geo_row("0000001", 'St. John\x92s "North', "A\x96B Place")
        + "\n"
        + _geo_row("0000002", "Second Row", "Normal")
        + "\n"
    ).encode("latin-1")
    z_cp = tmp_path / "tx_cp1252.cd19.zip"
    with zipfile.ZipFile(z_cp, "w") as zf:
        zf.writestr("txgeo2020.cd19", geo_bytes)
    rec_cp = stream_census_cd_pl_zip_duckdb(
        z_cp,
        out_dir=tmp_path / "cp_out",
        source_r2_key="raw/census/cd119/tx_cp1252.cd19.zip",
    )
    assert rec_cp["member_conservation_ok"] is True
    out_cp = rec_cp["outputs"][0]
    assert out_cp["detected_encoding"] == "cp1252"
    assert out_cp["all_varchar_fallback"] is False
    assert out_cp["row_count"] == 2
    con = duckdb.connect(":memory:")
    rows = con.execute(
        f"SELECT column07, column86, column87 FROM read_parquet('{out_cp['parquet_path']}') "
        "ORDER BY column07"
    ).fetchall()
    con.close()
    assert rows == [
        ("0000001", 'St. John’s "North', "A–B Place"),
        ("0000002", "Second Row", "Normal"),
    ]

    # all_varchar branch with leading blank line, literal quote, and undefined CP1252 byte 0x81.
    z_iso = tmp_path / "tx_iso.cd19.zip"
    with zipfile.ZipFile(z_iso, "w") as zf:
        zf.writestr(
            "txgeo2020.cd19",
            b'\nCD119|TX|040|Bad\x81 "Quote|A\xf1asco\nCD119|TX|040|Row2|Ok\n',
        )
    rec_iso = stream_census_cd_pl_zip_duckdb(
        z_iso,
        out_dir=tmp_path / "iso_out",
        source_r2_key="raw/census/cd119/tx_iso.cd19.zip",
    )
    assert rec_iso["member_conservation_ok"] is True
    out_iso = rec_iso["outputs"][0]
    assert out_iso["all_varchar_fallback"] is True
    assert out_iso["detected_encoding"] == "iso-8859-1"
    assert out_iso["row_count"] == 2
    con = duckdb.connect(":memory:")
    iso_rows = con.execute(
        f"SELECT column3, column4 FROM read_parquet('{out_iso['parquet_path']}') ORDER BY column3"
    ).fetchall()
    con.close()
    assert iso_rows == [('Bad\x81 "Quote', "Añasco"), ("Row2", "Ok")]


def test_census_incomplete_conservation_blocks_resume_and_fails_audit(tmp_path: Path) -> None:
    """Partial 44/45 Census outputs cannot resume/skip stale and fail pre-pin audit as P0."""
    import hashlib

    import pandas as pd

    from r2_silver_intake.cli._runner_common import (
        adapter_parser_version,
        emit_census_cd_pl_zip_parquets,
        is_output_fresh,
        stamp_silver_receipt_v2,
    )
    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
    from r2_silver_intake.cli.normalize_r2_archives import (
        archive_output_slug,
        run_archive_normalization,
    )
    from r2_silver_intake.common import verify_parquet_receipt

    raw_key = "raw/census/cd119/pr2020.cd19.zip"
    source_group = "decennial_2020_cd/cd119"
    slug = archive_output_slug(raw_key, source_group)
    stage_dir = tmp_path / "stage"
    tab_dir = stage_dir / "silver" / "v1" / "tabular"
    tab_dir.mkdir(parents=True, exist_ok=True)

    # Build a valid 2-member CD119 ZIP (geo2020 + seg00001) containing CP1252 bytes.
    geo_row = ["01" if c in (12, 14) else ("040" if c == 2 else str(c)) for c in range(97)]
    geo_row[0] = "CD119"
    geo_row[1] = "PR"
    geo_row[7] = "0000007"
    geo_row[8] = "5101900US72980"
    geo_row[12] = "72"
    geo_row[14] = "011"
    geo_row[84] = "100"
    geo_row[85] = "50"
    geo_row[86] = "Añasco"
    geo_row[87] = "St. John\x92s"
    geo_row[90] = "25590"
    geo_row[91] = "11000"
    geo_row[92] = "+18.2856"
    geo_row[93] = "-067.1404"
    zip_path = tmp_path / "pr2020.cd19.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("prgeo2020.cd19", ("|".join(geo_row) + "\n").encode("latin-1"))
        zf.writestr("pr000012020.cd19", b"CD119|PR|000|01|0000007|25590\n")
    zip_bytes = zip_path.read_bytes()
    sha = hashlib.sha256(zip_bytes).hexdigest()

    # Seed a partial 1/2 (simulating 44/45) verified Census Parquet + receipt on disk.
    partial_pq = tab_dir / f"arch_tab_{slug}__seg00001.parquet"
    pd.DataFrame({"column0": ["CD119"], "column1": ["PR"]}).to_parquet(partial_pq, index=False)
    stamp_silver_receipt_v2(
        partial_pq,
        source_urls=[f"r2://test/{raw_key}"],
        entity_grain="voter_aggregate",
        raw_sha256={raw_key: sha},
        extra_meta={
            "family": "tabular",
            "archive_kind": "census_cd_pl_zip",
            "archive_members_total": 45,
            "archive_members_ingested": 44,
            "archive_members_skipped": 1,
            "member_conservation_ok": False,
            "extractor": "stream_census_cd_pl_zip_duckdb",
        },
        visibility="public",
        parser_version=adapter_parser_version("census_cd_pl_zip"),
        adapter_id="census_cd_pl_zip",
        conservation={
            "raw_rows": 1,
            "silver_rows": 1,
            "bad_rows": 0,
            "archive_members_total": 45,
            "archive_members_ingested": 44,
            "archive_members_skipped": 1,
            "skipped_members_summary": ["prgeo2020.cd19:Invalid unicode"],
        },
        silver_r2_key=f"silver/v1/tabular/{partial_pq.name}",
    )

    # 1. is_output_fresh must reject the partial Census receipt.
    assert not is_output_fresh(
        partial_pq,
        expected_raw_shas={raw_key: sha},
        parser_version=adapter_parser_version("census_cd_pl_zip"),
        visibility="public",
    )

    # 2. audit_silver_directory must emit P0 census_member_conservation_failed.
    audit_rep = audit_silver_directory(stage_dir / "silver" / "v1", sample_size=10, seed=42)
    assert audit_rep["verdict"] == "FAIL"
    assert any(
        f.get("gate") == "census_member_conservation_failed" for f in audit_rep["p0_failures"]
    )

    # 3. Both --resume and --only-stale must refuse to skip the partial archive and re-run it.
    class _FakeClient:
        def download_to_file(self, key: str, dest: Path) -> None:
            assert key == raw_key
            dest.write_bytes(zip_bytes)

    row = {
        "r2_key": raw_key,
        "sha256": sha,
        "stored_bytes": len(zip_bytes),
        "source_group": "decennial_2020_cd/cd119",
        "source_trust": "official_or_primary",
        "detected_format": "zip",
        "route": "unmapped",
        "license_class": "public_domain",
        "quarantine_reason": "",
        "pii_flag": False,
        "pii_risk": False,
    }
    from r2_silver_intake.common import receipt_path_for

    def _seed_partial(target_stage: Path) -> Path:
        td = target_stage / "silver" / "v1" / "tabular"
        td.mkdir(parents=True, exist_ok=True)
        pq_f = td / f"arch_tab_{slug}__seg00001.parquet"
        pd.DataFrame({"column0": ["CD119"], "column1": ["PR"]}).to_parquet(pq_f, index=False)
        stamp_silver_receipt_v2(
            pq_f,
            source_urls=[f"r2://test/{raw_key}"],
            entity_grain="voter_aggregate",
            raw_sha256={raw_key: sha},
            extra_meta={
                "family": "tabular",
                "archive_kind": "census_cd_pl_zip",
                "archive_members_total": 45,
                "archive_members_ingested": 44,
                "archive_members_skipped": 1,
                "member_conservation_ok": False,
                "extractor": "stream_census_cd_pl_zip_duckdb",
            },
            visibility="public",
            parser_version=adapter_parser_version("census_cd_pl_zip"),
            adapter_id="census_cd_pl_zip",
            conservation={
                "raw_rows": 1,
                "silver_rows": 1,
                "bad_rows": 0,
                "archive_members_total": 45,
                "archive_members_ingested": 44,
                "archive_members_skipped": 1,
                "skipped_members_summary": ["prgeo2020.cd19:Invalid unicode"],
            },
            silver_r2_key=f"silver/v1/tabular/{pq_f.name}",
        )
        return pq_f

    for mode_name, mode_kwargs in (
        ("resume", {"resume": True}),
        ("only_stale", {"only_stale": True}),
    ):
        mode_stage = tmp_path / f"stage_{mode_name}"
        _seed_partial(mode_stage)
        rep = run_archive_normalization(
            [row],
            client=_FakeClient(),  # type: ignore[arg-type]
            stage_dir=mode_stage,
            kinds=("zip",),
            min_free_gib=0.01,
            **mode_kwargs,
        )
        assert rep["summary"]["archives_processed"] == 1
        assert rep["summary"]["archives_resumed"] == 0

    # Verify emit_census_cd_pl_zip_parquets stamps detected_encoding in extra_meta.
    emit_dir = tmp_path / "emit_out"
    emitted_pairs, _ = emit_census_cd_pl_zip_parquets(
        zip_path,
        out_dir=emit_dir,
        file_prefix="test_pr",
        silver_dir_prefix="silver/v1/tabular",
        source_r2_key=raw_key,
        source_sha256=sha,
        source_urls=[f"r2://test/{raw_key}"],
        raw_sha256={raw_key: sha},
        parser_version=adapter_parser_version("census_cd_pl_zip"),
        extra_meta_base={"archive_kind": "census_cd_pl_zip"},
    )
    recs_by_seg = {}
    for pq_p, _rec_p, _skey, _item in emitted_pairs:
        r = verify_parquet_receipt(pq_p)
        recs_by_seg[r["extra_meta"]["segment_id"]] = r
    assert recs_by_seg["geo2020"]["extra_meta"]["detected_encoding"] == "cp1252"
    assert recs_by_seg["seg00001"]["extra_meta"]["detected_encoding"] == "utf-8"

    # 4. Complete 2/2 archive passes is_output_fresh and resumes, then re-runs if 1 member deleted.
    complete_geo = next(
        pq_p for pq_p, _, _, item in emitted_pairs if item["segment_id"] == "geo2020"
    )
    assert is_output_fresh(
        complete_geo,
        expected_raw_shas={raw_key: sha},
        parser_version=adapter_parser_version("census_cd_pl_zip"),
        visibility="public",
    )
    resume_stage = tmp_path / "stage_resume"
    rep_complete = run_archive_normalization(
        [row],
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=resume_stage,
        kinds=("zip",),
        min_free_gib=0.01,
        resume=True,
    )
    assert rep_complete["summary"]["archives_processed"] == 0
    assert rep_complete["summary"]["archives_resumed"] == 1

    # Delete geo from stage_resume leaving 1/2 receipts with member_conservation_ok=True.
    geo_staged = resume_stage / "silver" / "v1" / "tabular" / f"arch_tab_{slug}__geo.parquet"
    geo_staged.unlink()
    receipt_path_for(geo_staged).unlink()
    rep_missing = run_archive_normalization(
        [row],
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=resume_stage,
        kinds=("zip",),
        min_free_gib=0.01,
        resume=True,
    )
    assert rep_missing["summary"]["archives_processed"] == 1
    assert rep_missing["summary"]["archives_resumed"] == 0


@pytest.mark.skipif(shutil.which("duckdb") is None, reason="duckdb CLI not installed")
def test_duckdb_gis_aleutians_antimeridian_centroid(tmp_path: Path) -> None:
    """P0-3: DuckDB GIS path computes [0, 360) antimeridian centroid for AK Aleutians."""
    gpkg = tmp_path / "ak_aleutians.gpkg"
    sql = (
        "LOAD spatial;\n"
        "SET geometry_always_xy = true;\n"
        "COPY (\n"
        "  SELECT 1 AS fid, 'Aleutians West' AS name,\n"
        "  ST_GeomFromText('MULTIPOINT((172.9 52.8), (-176.6 51.9))') AS geom\n"
        f") TO '{gpkg}' WITH (FORMAT GDAL, DRIVER 'GPKG', SRS 'EPSG:4326');\n"
    )
    proc = subprocess.run(
        ["duckdb", "-no-init", "-dark-mode"],
        input=sql,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    df = convert_gis_to_geojson_silver(gpkg, source_r2_key="raw/ak/aleutians.gpkg")
    assert len(df) == 1
    assert abs(float(df.loc[0, "centroid_lon"]) - 178.15) < 1e-3
    assert bool(df.loc[0, "coords_valid"]) is True


def test_unpack_json_zip_atomic_pii_conservation_and_source_member(tmp_path: Path) -> None:
    """P0-6 & Nit 1: atomic member PII rejection, full conservation, _source_member preserved."""
    from r2_silver_intake.intake.adapters.archive_unpacker import unpack_json_zip

    zpath = tmp_path / "mixed_json.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("clean.json", json.dumps([{"county": "Ada", "votes": 100}]))
        # Record 0 is clean, record 1 has voter_id -> BOTH records MUST be blocked!
        zf.writestr(
            "partial_pii.json",
            json.dumps(
                [
                    {"county": "Boise", "votes": 50},
                    {"county": "Boise", "votes": 60, "voter_id": "V123"},
                ]
            ),
        )
        # GeoJSON with PII only on feature 1 (not feature 0) -> MUST be blocked!
        zf.writestr(
            "gj_pii.geojson",
            json.dumps(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [-77.0, 38.9]},
                            "properties": {"precinct": "P1"},
                        },
                        {
                            "type": "Feature",
                            "geometry": {"type": "Point", "coordinates": [-77.1, 38.9]},
                            "properties": {"precinct": "P2", "voter_id": "999"},
                        },
                    ],
                }
            ),
        )

    res = unpack_json_zip(zpath, source_r2_key="raw/test/mixed_json.zip", source_sha256="c" * 64)
    cons = res["conservation"]
    assert cons["archive_members_total"] == 3
    assert cons["archive_members_ingested"] == 1
    assert cons["archive_members_skipped"] == 2
    assert (
        cons["archive_members_ingested"] + cons["archive_members_skipped"]
        == (cons["archive_members_total"])
    )
    assert set(res["pii_blocked_members"]) == {"partial_pii.json", "gj_pii.geojson"}
    # Only clean.json leaked through — zero rows from partial_pii.json!
    assert len(res["tabular_df"]) == 1
    assert "_source_member" in res["tabular_df"].columns
    assert "source_member" not in res["tabular_df"].columns
    assert res["tabular_df"]["_source_member"].iloc[0] == "clean.json"


def test_posix_early_dot_gz_fixed_width_year_headers_xlsx_skip_and_hdr_span_zero(
    tmp_path: Path,
) -> None:
    """P1-4, P1-5, P1-6 & 1A hdr_span==0 regression checks."""
    from unittest.mock import patch

    import pandas as pd

    from r2_silver_intake.intake.adapters.archive_unpacker import (
        _read_delimited_text_to_df,
        _read_fixed_width_text_to_df,
        detect_fixed_width_colspecs,
    )

    # 1. Early-dot truncated POSIX name (>4 char suffix) + truncated gzipped CSV stream
    csv_plain = "county,votes\nAda,10\nBoise,20\n"
    csv_gz = gzip.compress(csv_plain.encode("utf-8"))
    posix_zip = tmp_path / "posix_early_dot.zip"
    with zipfile.ZipFile(posix_zip, "w") as zf:
        zf.writestr("report.2024_very_long_truncated_posix_name", csv_plain)
        zf.writestr("report.2024_very_long_gzipped_stream", csv_gz)

    info = inspect_and_classify_zip(posix_zip, r2_key="raw/posix/test.zip")
    assert info["kind"] == "tabular_zip"
    assert len(info["tabular_members"]) == 2
    res = unpack_tabular_zip(posix_zip, source_r2_key="raw/posix/test.zip", source_sha256="d" * 64)
    assert res["conservation"]["archive_members_ingested"] == 2
    assert res["conservation"]["archive_members_skipped"] == 0
    assert len(res["tabular_df"]) == 4

    # 2. Fixed-width year headers (2020/2024) are NOT demoted to col_0..col_N
    fw_years = "COUNTY    2020   2024\nAdams      100    120\nBoulder    200    240\n"
    colspecs = detect_fixed_width_colspecs(fw_years.splitlines())
    df_fw = _read_fixed_width_text_to_df(fw_years, colspecs)
    assert list(df_fw.columns) == ["COUNTY", "2020", "2024"]
    assert len(df_fw) == 2

    # 3. .xlsx member with 2 PII-blocked sheets counts ONCE in skipped_members
    xlsx_zip = tmp_path / "pii_wb.zip"
    with zipfile.ZipFile(xlsx_zip, "w") as zf:
        zf.writestr("bad_wb.xlsx", b"PK\x03\x04fake")
    fake_sheets = {
        "Sheet1": pd.DataFrame({"voter_id": ["1"], "first_name": ["A"]}),
        "Sheet2": pd.DataFrame({"voter_id": ["2"], "last_name": ["B"]}),
    }
    with patch(
        "r2_silver_intake.intake.adapters.archive_unpacker.read_excel_workbook_calamine",
        return_value=fake_sheets,
    ):
        res_wb = unpack_tabular_zip(xlsx_zip, source_r2_key="raw/wb/pii_wb.zip")
    assert res_wb["conservation"]["archive_members_total"] == 1
    assert res_wb["conservation"]["archive_members_ingested"] == 0
    assert res_wb["conservation"]["archive_members_skipped"] == 1

    # 4. Cross-stream 1A note: hdr_span == 0 from sniff_csv_header_and_dialect preserves row 0
    with patch(
        "r2_silver_intake.intake.adapters.archive_unpacker.sniff_csv_header_and_dialect",
        return_value=(",", 0, 0, [], ""),
    ):
        df_h0 = _read_delimited_text_to_df("Ada,10\nBoise,20\n")
    assert list(df_h0.columns) == ["col_0", "col_1"]
    assert len(df_h0) == 2


def test_legiscan_json_zip_emits_both_bills_and_rollcalls(tmp_path: Path) -> None:
    """normalize_r2_archives emits separate Parquets for all partitioned_tables entries."""
    import hashlib

    from r2_silver_intake.cli.normalize_r2_archives import run_archive_normalization
    from r2_silver_intake.common import verify_parquet_receipt

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr(
            "state/2024/bill/HB1.json",
            json.dumps({"bill": {"bill_id": 101, "state": "CO", "bill_number": "HB1"}}),
        )
        zf.writestr(
            "state/2024/vote/RC1.json",
            json.dumps({"roll_call": {"roll_call_id": 202, "bill_id": 101, "yea": 40, "nay": 25}}),
        )
        zf.writestr(
            "state/2024/people/P1.json",
            json.dumps({"person": {"people_id": 999, "name": "Filtered Out"}}),
        )

    rk = "raw/legiscan/co_2024_dataset.zip"
    raw_bytes = zip_buf.getvalue()
    sha = hashlib.sha256(raw_bytes).hexdigest()

    row = {
        "r2_key": rk,
        "sha256": sha,
        "stored_bytes": len(raw_bytes),
        "raw_bytes": len(raw_bytes),
        "source_group": "legiscan",
        "source_trust": "official_or_primary",
        "license_class": "open_academic_civic",
        "declared_ext": ".zip",
        "route": "unmapped",
        "quarantine_reason": "",
    }
    catalog = run_archive_normalization(
        [row],
        client=_FakeR2Client({rk: raw_bytes}),  # type: ignore[arg-type]
        stage_dir=tmp_path / "stage",
        kinds=["zip"],
        min_free_gib=0.1,
    )
    tab_pqs = sorted((tmp_path / "stage" / "silver" / "v1" / "tabular").glob("arch_tab_*.parquet"))
    assert len(tab_pqs) == 2
    names = {p.name for p in tab_pqs}
    assert any("__bills.parquet" in n for n in names)
    assert any("__rollcalls.parquet" in n for n in names)
    for pq_p in tab_pqs:
        rec = verify_parquet_receipt(pq_p)
        assert rec["receipt_version"] == "silver_receipt.v2"
        assert rec["visibility"] == "public"
    assert catalog["summary"]["total_silver_parquets"] == 2


def test_runner_common_strict_csv_duckdb_and_staleness(tmp_path: Path) -> None:
    """_runner_common checks bad rows, headerless row 0, O\"CONNOR TSV & staleness."""
    import pandas as pd

    from r2_silver_intake.cli._runner_common import (
        adapter_parser_version,
        duckdb_stream_csv_to_parquet,
        is_output_fresh,
        load_r2_keys_file,
        matches_selective_filters,
        read_delimited_text_checked,
        stamp_silver_receipt_v2,
    )

    # 1. Ragged CSV fails closed in pandas reader (NO on_bad_lines="skip")
    with pytest.raises(ValueError, match="csv_bad_lines_blocked"):
        read_delimited_text_checked(b"a,b\n1,2\n3,4,5,6\n7,8\n", r2_key="raw/test/ragged.csv")

    # 2. Headerless CSV preserves Row 0
    hdrless_df, stats = read_delimited_text_checked(
        b"USW00094728,20241105,TMAX,120\nUSW00094728,20241106,TMIN,40\n",
        r2_key="raw/test/ghcn_sample.csv",
        return_stats=True,
    )
    assert len(hdrless_df) == 2
    assert list(hdrless_df.columns) == ["col_0", "col_1", "col_2", "col_3"]
    assert hdrless_df.iloc[0, 0] == "USW00094728"
    assert stats["header_rows"] == 0

    # 3. Arlo ######## multi-section CSV parses cleanly
    arlo_txt = b"batch,ballots\n1,50\n2,60\n########\nbatch,ballots\n3,70\n"
    arlo_df = read_delimited_text_checked(arlo_txt, r2_key="raw/test/arlo_manifest.csv")
    assert len(arlo_df) == 3
    assert set(arlo_df["_section_index"].tolist()) == {"0", "1"}

    # 4. DuckDB store_rejects=true fails closed on ragged CSV (NO ignore_errors/null_padding!)
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("a,b\n1,2\n3,4,5,6\n7,8\n9\n", encoding="utf-8")
    with pytest.raises(ValueError, match="csv_rejects_exceeded"):
        duckdb_stream_csv_to_parquet(
            bad_csv,
            tmp_path / "bad.parquet",
            source_r2_key="raw/test/bad.csv",
            source_sha256="a" * 64,
        )
    assert not (tmp_path / "bad.parquet").exists()

    # 5. DuckDB unquoted TSV with interior quote (O"CONNOR) parses cleanly with bad_rows == 0
    tsv_path = tmp_path / "pa.tsv"
    tsv_path.write_text('row_label\tparty_member\n1\tO"CONNOR\n2\tSMITH\n', encoding="utf-8")
    out_pq = tmp_path / "pa.parquet"
    sres = duckdb_stream_csv_to_parquet(
        tsv_path,
        out_pq,
        source_r2_key="raw/test/pa.tsv",
        source_sha256="b" * 64,
        visibility="public",
    )
    assert sres.silver_rows == 2
    assert sres.bad_rows == 0
    tdf = pd.read_parquet(out_pq)
    assert tdf["party_member"].tolist() == ['O"CONNOR', "SMITH"]

    # 6. is_output_fresh keyed strictly on (raw_sha256, parser_version, visibility)
    pver = adapter_parser_version("test_adapter")
    stamp_silver_receipt_v2(
        out_pq,
        source_urls=["r2://bucket/raw/test/pa.tsv"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/test/pa.tsv": "b" * 64},
        visibility="public",
        parser_version=pver,
        adapter_id="test_adapter",
        conservation=sres.to_conservation_dict(),
        silver_r2_key="silver/v1/tabular/pa.parquet",
    )
    assert is_output_fresh(
        out_pq,
        expected_raw_shas={"raw/test/pa.tsv": "b" * 64},
        parser_version=pver,
        visibility="public",
    )
    assert not is_output_fresh(
        out_pq,
        expected_raw_shas={"raw/test/pa.tsv": "c" * 64},
        parser_version=pver,
        visibility="public",
    )
    assert not is_output_fresh(
        out_pq,
        expected_raw_shas={"raw/test/pa.tsv": "b" * 64},
        parser_version="test_adapter@9.9.9",
        visibility="public",
    )
    assert not is_output_fresh(
        out_pq,
        expected_raw_shas={"raw/test/pa.tsv": "b" * 64},
        parser_version=pver,
        visibility="private",
    )

    # 7. --r2-keys-file & --clusters intersection filtering
    kf = tmp_path / "keys.txt"
    kf.write_text("# comment\nraw/a/one.zip\nraw/b/two.zip\n", encoding="utf-8")
    allowed = load_r2_keys_file(kf)
    assert allowed == frozenset({"raw/a/one.zip", "raw/b/two.zip"})
    assert matches_selective_filters(
        r2_keys=["raw/base.zip", "raw/a/one.zip"],
        source_group="grp_alpha",
        allowed_r2_keys=allowed,
        allowed_clusters=("alpha",),
    )
    assert not matches_selective_filters(
        r2_keys="raw/a/one.zip",
        source_group="grp_beta",
        allowed_r2_keys=allowed,
        allowed_clusters=("alpha",),
    )


def test_peek_file_head_text_large_gzip_csv(tmp_path: Path) -> None:
    """P0-1: .csv.gz larger than 32 KiB must stream-decompress in _peek_file_head_text."""
    import gzip

    from r2_silver_intake.cli._runner_common import duckdb_stream_csv_to_parquet

    gz_path = tmp_path / "large_precinct.csv.gz"
    rows = ["county,precinct,votes\n"]
    # Compress > 64 KiB of unique-ish lines so compressed bytes exceed 32 KiB.
    for i in range(6_000):
        rows.append(
            f"County_{i % 97},Precinct_{i:05d}_X{i * 2654435761 & 0xFFFFFFFF:08x},{i + 1}\n"
        )
    with gzip.open(gz_path, "wt", encoding="utf-8") as fh:
        fh.writelines(rows)
    assert gz_path.stat().st_size > 64 * 1024

    out_pq = tmp_path / "large_precinct.parquet"
    res = duckdb_stream_csv_to_parquet(
        gz_path,
        out_pq,
        source_r2_key="raw/test/large_precinct.csv.gz",
        source_sha256="d" * 64,
        visibility="public",
    )
    assert res.silver_rows == 6_000
    assert res.bad_rows == 0
    assert out_pq.is_file()


def test_read_delimited_trailing_comma_with_leading_blanks() -> None:
    """P2-2: leading blank lines + trailing comma align header index with raw splitlines()."""
    from r2_silver_intake.cli._runner_common import read_delimited_text_checked

    raw = b"\n\nReport Title\n\ncounty,precinct,votes\nAdams,P1,10,\nBaker,P2,20,\n"
    df_auto, stats_auto = read_delimited_text_checked(raw, return_stats=True)
    assert list(df_auto.columns) == ["county", "precinct", "votes"]
    assert len(df_auto) == 2
    assert df_auto["county"].tolist() == ["Adams", "Baker"]
    assert stats_auto["banner_rows"] == 4
    assert stats_auto["bad_rows"] == 0

    df_exp, stats_exp = read_delimited_text_checked(
        raw, delimiter=",", header_row_index=4, return_stats=True
    )
    assert list(df_exp.columns) == ["county", "precinct", "votes"]
    assert df_exp["votes"].tolist() == ["10", "20"]
    assert stats_exp["banner_rows"] == 4


def test_archives_only_stale_guards_corrupt_and_stale_receipt(tmp_path: Path) -> None:
    """P0-2: corrupt JSON or stale parser_version receipts are reprocessed, never echoed."""
    import hashlib

    import pandas as pd

    from r2_silver_intake.cli._runner_common import adapter_parser_version, stamp_silver_receipt_v2
    from r2_silver_intake.cli.normalize_r2_archives import (
        archive_output_slug,
        run_archive_normalization,
    )
    from r2_silver_intake.common import receipt_path_for

    csv_bytes = b"county,votes\nAdams,12\nBaker,34\n"
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    raw_key = "raw/test/state_tab.csv.bz2"
    import bz2

    bz_bytes = bz2.compress(csv_bytes)
    dest = raw_dir / raw_key
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(bz_bytes)
    sha = hashlib.sha256(bz_bytes).hexdigest()

    stage_dir = tmp_path / "stage"
    slug = archive_output_slug(raw_key, "test_grp")
    out_pq = stage_dir / "silver" / "v1" / "tabular" / f"arch_tab_{slug}.parquet"
    out_pq.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"county": ["Adams"], "votes": ["12"]}).to_parquet(out_pq, index=False)

    # 1. Corrupt receipt JSON must NOT crash; must treat as stale and reprocess.
    receipt_path_for(out_pq).write_text("{corrupt json", encoding="utf-8")
    rec_row = {
        "r2_key": raw_key,
        "sha256": sha,
        "stored_bytes": len(bz_bytes),
        "source_group": "test_grp",
        "source_trust": "official_or_primary",
        "detected_format": "bz2",
        "route": "unmapped",
        "license_class": "open_academic_civic",
        "quarantine_reason": "",
        "pii_flag": False,
        "pii_risk": False,
    }

    class _LocalFakeClient:
        def download_to_file(self, key: str, dest: Path) -> None:
            assert key == raw_key
            dest.write_bytes(bz_bytes)

    res1 = run_archive_normalization(
        [rec_row],
        client=_LocalFakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("bz2",),
        corpora_root=raw_dir,
        min_free_gib=0.01,
        only_stale=True,
    )
    assert res1["summary"]["archives_resumed"] == 0
    assert res1["summary"]["archives_processed"] == 1

    # 2. Stale parser_version receipt must NOT pass only_stale via self-echo.
    stamp_silver_receipt_v2(
        out_pq,
        source_urls=[f"r2://bucket/{raw_key}"],
        entity_grain="voter_aggregate",
        raw_sha256={raw_key: sha},
        visibility="public",
        parser_version="bz2@0.0.1",
        adapter_id="bz2",
        silver_r2_key=f"silver/v1/tabular/arch_tab_{slug}.parquet",
    )
    res2 = run_archive_normalization(
        [rec_row],
        client=_LocalFakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("bz2",),
        corpora_root=raw_dir,
        min_free_gib=0.01,
        only_stale=True,
    )
    assert res2["summary"]["archives_resumed"] == 0
    assert res2["summary"]["archives_processed"] == 1

    # 3. Current parser_version + matching sha DOES resume fresh.
    fresh_rec = json.loads(receipt_path_for(out_pq).read_text(encoding="utf-8"))
    assert fresh_rec["parser_version"] == adapter_parser_version("bz2")
    res3 = run_archive_normalization(
        [rec_row],
        client=_LocalFakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("bz2",),
        corpora_root=raw_dir,
        min_free_gib=0.01,
        only_stale=True,
    )
    assert res3["summary"]["archives_resumed"] == 1


def test_silver_cluster_index_preserved_and_selective_cvr_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P0-2 & P1-3: fresh clusters stay in _tabular_cluster_index; single-family selective CVR."""
    import hashlib

    import pandas as pd

    from r2_silver_intake.cli import normalize_r2_silver as nrs
    from r2_silver_intake.cli._runner_common import adapter_parser_version

    # Part A: cluster_index preserves fresh cluster alongside stale cluster.
    csv_a = b"county,votes\nAdams,10\n"
    csv_b = b"county,votes\nBaker,20\n"
    raw_dir = tmp_path / "raw"
    (raw_dir / "raw" / "grp").mkdir(parents=True)
    (raw_dir / "raw" / "grp" / "a.csv").write_bytes(csv_a)
    (raw_dir / "raw" / "grp" / "b.csv").write_bytes(csv_b)
    sha_a = hashlib.sha256(csv_a).hexdigest()
    sha_b = hashlib.sha256(csv_b).hexdigest()

    rows = [
        {
            "r2_key": "raw/grp/a.csv",
            "sha256": sha_a,
            "stored_bytes": len(csv_a),
            "source_group": "grp_a",
            "header_sig": "sig_a",
            "route": "tabular",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "pii_flag": False,
        },
        {
            "r2_key": "raw/grp/b.csv",
            "sha256": sha_b,
            "stored_bytes": len(csv_b),
            "source_group": "grp_b",
            "header_sig": "sig_b",
            "route": "tabular",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
            "pii_flag": False,
        },
    ]
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir(parents=True)
    monkeypatch.setattr(nrs, "MIN_INTAKE_FREE_DISK_GIB", 0.01)

    class _MapFakeClient:
        def __init__(self, blobs: dict[str, bytes]) -> None:
            self._blobs = blobs

        def download_to_file(self, key: str, dest: Path) -> None:
            dest.write_bytes(self._blobs[key])

    nrs.run_tabular_cluster_family(
        rows,
        family="tabular",
        client=_MapFakeClient({"raw/grp/a.csv": csv_a, "raw/grp/b.csv": csv_b}),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        corpora_root=raw_dir,
        only_stale=False,
    )
    # Mark only cluster B stale by changing its sha256; cluster A stays fresh.
    csv_b2 = b"county,votes\nBaker,25\n"
    (raw_dir / "raw" / "grp" / "b.csv").write_bytes(csv_b2)
    rows[1]["sha256"] = hashlib.sha256(csv_b2).hexdigest()
    nrs.run_tabular_cluster_family(
        rows,
        family="tabular",
        client=_MapFakeClient({"raw/grp/a.csv": csv_a, "raw/grp/b.csv": csv_b2}),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        corpora_root=raw_dir,
        only_stale=True,
    )
    idx_pq = stage_dir / "silver" / "v1" / "tabular" / "_tabular_cluster_index.parquet"
    idx_df = pd.read_parquet(idx_pq)
    assert set(idx_df["source_group"].astype(str)) == {"grp_a", "grp_b"}

    # Part B: main() with --families cvr_canonical --r2-keys-file admits route="tabular" key
    # and warns loudly about unrouted keys.
    cat_pq = tmp_path / "schema_catalog.parquet"
    cvr_csv = b"Cast Vote Record,Precinct,Ballot Style,Mayor\n1,P1,S1,Alice\n2,P1,S1,Bob\n"
    cvr_key = "raw/cvr/drifted_route.csv"
    (raw_dir / "raw" / "cvr").mkdir(parents=True)
    (raw_dir / "raw" / "cvr" / "drifted_route.csv").write_bytes(cvr_csv)
    pd.DataFrame(
        [
            {
                "r2_key": cvr_key,
                "sha256": hashlib.sha256(cvr_csv).hexdigest(),
                "stored_bytes": len(cvr_csv),
                "source_group": "test_cvr",
                "header_sig": "sig_cvr",
                "route": "tabular",
                "vendor_hint": "",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
                "pii_flag": False,
            }
        ]
    ).to_parquet(cat_pq, index=False)
    kf = tmp_path / "cvr_keys.txt"
    missing_key = "raw/cvr/not_in_catalog.csv"
    kf.write_text(f"{cvr_key}\n{missing_key}\n", encoding="utf-8")

    monkeypatch.setattr(nrs, "load_r2_token", lambda env_file=None: "tok")
    monkeypatch.setattr(nrs, "adapter_parser_version", adapter_parser_version)

    class _CvrFakeClient:
        def __init__(self, **_kw: object) -> None:
            pass

        def download_to_file(self, key: str, dest: Path) -> None:
            assert key == cvr_key
            dest.write_bytes(cvr_csv)

    monkeypatch.setattr(nrs, "R2Client", _CvrFakeClient)
    rc = nrs.main(
        [
            "--schema-catalog",
            str(cat_pq),
            "--stage-dir",
            str(tmp_path / "stage_cvr"),
            "--families",
            "cvr_canonical",
            "--r2-keys-file",
            str(kf),
            "--corpora-root",
            str(raw_dir),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert missing_key in captured.err
    assert "WARNING:" in captured.err
    out_cat = json.loads((tmp_path / "stage_cvr" / "silver_catalog.v1.json").read_text())
    assert out_cat["families"]["cvr_canonical"]["candidates"] == 1
    assert out_cat["families"]["cvr_canonical"]["processed_files"] == 1


def test_json_and_rescues_main_forwards_only_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0-2: normalize_r2_json_and_rescues.main() forwards args.only_stale to both phases."""
    import pandas as pd

    from r2_silver_intake.cli import normalize_r2_json_and_rescues as njsr

    cat_pq = tmp_path / "cat.parquet"
    pd.DataFrame(
        [
            {
                "r2_key": "raw/j/a.json",
                "route": "json_enr",
                "vendor_hint": "",
                "source_group": "g",
                "header_sig": "s",
            }
        ]
    ).to_parquet(cat_pq, index=False)

    seen: dict[str, bool] = {}

    def _fake_a(*args: object, **kwargs: object) -> dict[str, object]:
        seen["a"] = bool(kwargs.get("only_stale"))
        return {"processed_files": 0, "artifacts": []}

    def _fake_b(*args: object, **kwargs: object) -> dict[str, object]:
        seen["b"] = bool(kwargs.get("only_stale"))
        return {"processed_files": 0, "artifacts": [], "still_quarantined_pii": []}

    monkeypatch.setattr(njsr, "MIN_WAVE4C_FREE_DISK_GIB", 0.01)
    monkeypatch.setattr(njsr, "load_r2_token", lambda env_file=None: "tok")
    monkeypatch.setattr(njsr, "run_phase_a_json_structured", _fake_a)
    monkeypatch.setattr(njsr, "run_phase_b_pii_rescues", _fake_b)

    rc = njsr.main(
        [
            "--schema-catalog",
            str(cat_pq),
            "--stage-dir",
            str(tmp_path / "stage"),
            "--only-stale",
        ]
    )
    assert rc == 0
    assert seen == {"a": True, "b": True}


def test_read_csv_checked_once_ragged_rows_no_truncation_or_multiindex() -> None:
    """P1-A: C-engine ParserWarning and python MultiIndex bugs are prevented by csv.reader."""
    import pandas as pd

    from r2_silver_intake.cli._runner_common import _read_csv_checked_once

    # Bug 1: Row 1 over-wide triggers C-engine ParserWarning (previously silent truncation).
    ragged_row1 = "a,b,c\n1,2,3,4\n5,6,7\n"
    with pytest.raises(ValueError, match="csv_bad_lines_blocked"):
        _read_csv_checked_once(
            ragged_row1,
            sep=",",
            header=0,
            names=None,
            skiprows=0,
            quoting=0,
            bad_rows_allowed=0,
        )
    df1, bad1 = _read_csv_checked_once(
        ragged_row1,
        sep=",",
        header=0,
        names=None,
        skiprows=0,
        quoting=0,
        bad_rows_allowed=1,
    )
    assert bad1 == 1
    assert list(df1.columns) == ["a", "b", "c"]
    assert df1.values.tolist() == [["5", "6", "7"]]
    assert isinstance(df1.index, pd.RangeIndex)

    # Bug 2: Over-wide middle row previously caused MultiIndex + column shift + bad_rows=0.
    ragged_mid = "a,b\n1,2\n3,4,5,6\n7,8\n"
    df2, bad2 = _read_csv_checked_once(
        ragged_mid,
        sep=",",
        header=0,
        names=None,
        skiprows=0,
        quoting=0,
        bad_rows_allowed=1,
    )
    assert bad2 == 1
    assert list(df2.columns) == ["a", "b"]
    assert df2.values.tolist() == [["1", "2"], ["7", "8"]]
    assert isinstance(df2.index, pd.RangeIndex)


def test_archives_json_zip_only_stale_resumes_cleanly(tmp_path: Path) -> None:
    """P1-B: json_zip receipts stamped with json_zip@2.0.0 resume cleanly under --only-stale."""
    import hashlib
    import io
    import zipfile

    from r2_silver_intake.cli._runner_common import adapter_parser_version
    from r2_silver_intake.cli.normalize_r2_archives import run_archive_normalization
    from r2_silver_intake.common import verify_parquet_receipt

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr(
            "CA/2024/bill/HB1.json",
            json.dumps(
                {
                    "bill": {
                        "bill_id": 101,
                        "bill_number": "HB1",
                        "title": "Test Election Bill",
                        "state": "CA",
                    }
                }
            ),
        )
    zip_bytes = zbuf.getvalue()
    sha = hashlib.sha256(zip_bytes).hexdigest()
    raw_key = "raw/legiscan/ca_2024_bills.zip"
    row = {
        "r2_key": raw_key,
        "sha256": sha,
        "stored_bytes": len(zip_bytes),
        "source_group": "legiscan_json",
        "source_trust": "official_or_primary",
        "detected_format": "zip",
        "route": "unmapped",
        "license_class": "open_academic_civic",
        "quarantine_reason": "",
        "pii_flag": False,
        "pii_risk": False,
    }

    class _ZipFakeClient:
        def download_to_file(self, key: str, dest: Path) -> None:
            assert key == raw_key
            dest.write_bytes(zip_bytes)

    stage_dir = tmp_path / "stage"
    rep1 = run_archive_normalization(
        [row],
        client=_ZipFakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("zip",),
        min_free_gib=0.01,
        only_stale=True,
    )
    assert rep1["summary"]["archives_processed"] == 1
    assert rep1["summary"]["archives_resumed"] == 0
    tab_pqs = list((stage_dir / "silver" / "v1" / "tabular").glob("*.parquet"))
    assert len(tab_pqs) == 1
    rec = verify_parquet_receipt(tab_pqs[0])
    assert rec["parser_version"] == adapter_parser_version("json_zip")
    assert rec["extra_meta"]["archive_kind"] == "json_zip"

    # Second run with only_stale=True must skip (archives_resumed == 1, archives_processed == 0).
    rep2 = run_archive_normalization(
        [row],
        client=_ZipFakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        kinds=("zip",),
        min_free_gib=0.01,
        only_stale=True,
    )
    assert rep2["summary"]["archives_resumed"] == 1
    assert rep2["summary"]["archives_processed"] == 0


def _make_hart_verity_xml(
    precinct: str, ballot_type: str, choice: str, *, overvotes: int = 0
) -> bytes:
    over_xml = f"<Overvotes>{overvotes}</Overvotes>" if overvotes else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<Cvr xmlns="http://tempuri.org/CVRDesign.xsd">'
        f"<PrecinctSplit>{precinct}</PrecinctSplit>"
        f"<BallotType>{ballot_type}</BallotType>"
        "<Contests>"
        "<Contest>"
        "<Name>President</Name>"
        "<Options>"
        f"<Option><Name>{choice}</Name><Value>1</Value></Option>"
        "</Options>"
        f"{over_xml}"
        "</Contest>"
        "</Contests>"
        "</Cvr>"
    ).encode("utf-8")


def _sort_cvr_df(df: Any) -> Any:
    key_cols = [c for c in CVR_CANONICAL_COLUMNS if c != "votes"]
    return df.loc[:, list(CVR_CANONICAL_COLUMNS)].sort_values(key_cols).reset_index(drop=True)


def test_cvr_zip_hart_xml_parity_and_corrupt_skip(tmp_path: Path) -> None:
    import pandas as pd

    from r2_silver_intake.intake.adapters.archive_unpacker import _sanitize_cvr_frame, parse_cvr_zip
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        aggregate_cvr_zip_bytes,
        aggregate_nist_or_hart_xml,
    )

    xml_items = [
        ("ballot_001.xml", _make_hart_verity_xml("P1", "Mail", "Alice")),
        ("ballot_002.xml", _make_hart_verity_xml("P1", "Mail", "Bob")),
        ("ballot_003.xml", _make_hart_verity_xml("P2", "InPerson", "Alice", overvotes=1)),
    ]
    gz_xml = _make_hart_verity_xml("P2", "InPerson", "Alice")

    zip_with_gz_and_corrupt = tmp_path / "hart_mixed.zip"
    with zipfile.ZipFile(zip_with_gz_and_corrupt, "w") as zf:
        for name, raw in xml_items:
            zf.writestr(name, raw)
        zf.writestr("ballot_004.xml.gz", gzip.compress(gz_xml))
        zf.writestr("ballot_bad.xml", b"<Cvr><broken")

    expected_parts = [
        aggregate_nist_or_hart_xml(
            raw,
            source_r2_key="raw/tx/hart_mixed.zip",
            source_sha256="1" * 64,
            jurisdiction_name="TX",
            election_label="2024",
            reconciled_vs_official=False,
        )
        for _, raw in [*xml_items, ("ballot_004.xml", gz_xml)]
    ]
    expected_df = _sanitize_cvr_frame(
        pd.concat(expected_parts, ignore_index=True),
        source_trust="unverified_third_party_mirror",
    )

    got_df = parse_cvr_zip(
        zip_with_gz_and_corrupt,
        source_r2_key="raw/tx/hart_mixed.zip",
        source_sha256="1" * 64,
        state_abbr="TX",
        cycle=2024,
    )
    pd.testing.assert_frame_equal(_sort_cvr_df(got_df), _sort_cvr_df(expected_df))
    assert int(got_df["votes"].sum()) == 5

    got_bytes_df = aggregate_cvr_zip_bytes(
        zip_with_gz_and_corrupt.read_bytes(),
        source_r2_key="raw/tx/hart_mixed.zip",
        vendor_format="hart_or_nist_xml",
        source_sha256="1" * 64,
        jurisdiction_name="TX",
        election_label="2024",
    )
    pd.testing.assert_frame_equal(_sort_cvr_df(got_bytes_df), _sort_cvr_df(expected_df))

    # Corrupt JSON + gzipped Dominion JSON inside aggregate_cvr_zip_bytes skips corrupt cleanly.
    bad_json_buf = io.BytesIO()
    good_dom = {
        "Sessions": [
            {
                "CountingGroupId": "Mail",
                "Original": {
                    "PrecinctPortionId": "P1",
                    "Cards": [
                        {
                            "Contests": [
                                {
                                    "Id": 7,
                                    "Description": "Governor",
                                    "Marks": [
                                        {"CandidateId": 71, "Description": "Ada", "IsVote": True}
                                    ],
                                }
                            ]
                        }
                    ],
                },
            }
        ]
    }
    with zipfile.ZipFile(bad_json_buf, "w") as zf:
        zf.writestr("bad.json", b"{not valid json")
        zf.writestr("good.json.gz", gzip.compress(json.dumps(good_dom).encode("utf-8")))
    got_dom_bytes = aggregate_cvr_zip_bytes(
        bad_json_buf.getvalue(),
        source_r2_key="raw/tx/dom_corrupt_mix.zip",
        vendor_format="dominion_json_cvr",
        source_sha256="2" * 64,
        jurisdiction_name="TX",
        election_label="2024",
    )
    assert int(got_dom_bytes["votes"].sum()) == 1
    assert set(got_dom_bytes["selection_name"]) == {"Ada"}


def test_cvr_zip_dominion_json_cross_file_rcv_manifest_and_macomb(tmp_path: Path) -> None:
    import pandas as pd

    from r2_silver_intake.intake.adapters.archive_unpacker import parse_cvr_zip
    from r2_silver_intake.intake.adapters.cvr_canonical import aggregate_cvr_zip_bytes

    manifests = {
        "ContestManifest.json": {"List": [{"Id": 10, "Description": "City Council"}]},
        "CandidateManifest.json": {
            "List": [
                {"Id": 101, "Description": "Alice"},
                {"Id": 102, "Description": "Bob"},
            ]
        },
        "PrecinctPortionManifest.json": {"List": [{"Id": 1, "Description": "Ward 1"}]},
        "CountingGroupManifest.json": {"List": [{"Id": 9, "Description": "Mail"}]},
    }
    event_manifest = {
        "List": [
            {
                "Description": "Sample County 2022 General",
                "Jurisdiction": "Sample County",
                "ElectionDate": "20221108",
            }
        ]
    }
    # Ballot 1 only contains Rank 1; Ballot 2 contains Rank 2 for the SAME contest.
    # Shared ranks_by_contest promotes Rank 1 on Ballot 1 to Mail|rcv_rank_1!
    ballot_1 = {
        "ElectionDate": "20221108",
        "Sessions": [
            {
                "CountingGroupId": "9",
                "Original": {
                    "PrecinctPortionId": "1",
                    "Cards": [
                        {
                            "Contests": [
                                {
                                    "Id": 10,
                                    "Marks": [{"CandidateId": 101, "IsVote": True, "Rank": 1}],
                                }
                            ]
                        }
                    ],
                },
            }
        ],
    }
    ballot_2 = {
        "Sessions": [
            {
                "CountingGroupId": "9",
                "Original": {
                    "PrecinctPortionId": "1",
                    "Cards": [
                        {
                            "Contests": [
                                {
                                    "Id": 10,
                                    "Marks": [{"CandidateId": 102, "IsVote": True, "Rank": 2}],
                                }
                            ]
                        }
                    ],
                },
            }
        ],
    }
    macomb_jsonl = "\n".join(
        [
            json.dumps(
                {
                    "_record_type": "event_header",
                    "election_date": "2024-11-05",
                    "contests": [
                        {
                            "id": "C1",
                            "name": "Mayor",
                            "candidates": [{"id": "K1", "displayName": "Carol"}],
                        }
                    ],
                }
            ),
            json.dumps(
                {
                    "ballotInternalUuid": "2024-11-05_PCT01_0001",
                    "votes": [
                        {
                            "contestId": "C1",
                            "votedFor": [
                                {"candidateInContest": {"id": "K1", "displayName": "Carol"}}
                            ],
                        }
                    ],
                }
            ),
        ]
    )

    dom_zip = tmp_path / "dom_rcv_mixed.zip"
    with zipfile.ZipFile(dom_zip, "w") as zf:
        for name, doc in manifests.items():
            zf.writestr(name, json.dumps(doc))
        zf.writestr("ElectionEventManifest.json", json.dumps(event_manifest))
        zf.writestr("CvrExport_0.json", json.dumps(ballot_1))
        zf.writestr("CvrExport_1.json.gz", gzip.compress(json.dumps(ballot_2).encode("utf-8")))
        zf.writestr("macomb_sample.json", macomb_jsonl)

    got_zip = parse_cvr_zip(
        dom_zip, source_r2_key="raw/test/dom_rcv_mixed.zip", source_sha256="3" * 64
    )
    assert set(got_zip["vendor_format"]) == {"dominion_json_cvr", "macomb_ballot_verifier_jsonl"}
    dom_rows = got_zip.loc[got_zip["vendor_format"] == "dominion_json_cvr"]
    assert set(dom_rows["contest_name"]) == {"City Council"}
    assert set(dom_rows["precinct_name"]) == {"Ward 1"}
    assert set(dom_rows["ballot_type"]) == {"Mail|rcv_rank_1", "Mail|rcv_rank_2"}
    assert set(dom_rows["election_label"]) == {"2022"}
    assert int(dom_rows["votes"].sum()) == 2
    mac_rows = got_zip.loc[got_zip["vendor_format"] == "macomb_ballot_verifier_jsonl"]
    assert int(mac_rows["votes"].sum()) == 1

    # Also verify aggregate_cvr_zip_bytes uses ElectionEventManifest + shared RCV ranks.
    dom_only_buf = io.BytesIO()
    with zipfile.ZipFile(dom_only_buf, "w") as zf:
        for name, doc in manifests.items():
            zf.writestr(name, json.dumps(doc))
        zf.writestr("ElectionEventManifest.json", json.dumps(event_manifest))
        zf.writestr("CvrExport_0.json", json.dumps(ballot_1))
        zf.writestr("CvrExport_1.json", json.dumps(ballot_2))

    got_bytes = aggregate_cvr_zip_bytes(
        dom_only_buf.getvalue(),
        source_r2_key="raw/test/dom_rcv_only.zip",
        vendor_format="dominion_json_cvr",
        source_sha256="4" * 64,
    )
    assert set(got_bytes["ballot_type"]) == {"Mail|rcv_rank_1", "Mail|rcv_rank_2"}
    assert set(got_bytes["jurisdiction_name"]) == {"Sample County"}
    assert set(got_bytes["election_label"]) == {"2022"}
    assert int(got_bytes["votes"].sum()) == 2
    assert pd.api.types.is_integer_dtype(got_bytes["votes"])


def test_cvr_zip_and_tar_path_traversal_blocked(tmp_path: Path) -> None:
    from r2_silver_intake.intake.adapters.archive_unpacker import parse_cvr_zip

    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../evil.xml", _make_hart_verity_xml("P1", "Mail", "Alice"))
    with pytest.raises(ValueError, match="Unsafe"):
        parse_cvr_zip(evil_zip, source_r2_key="raw/test/evil.zip")

    evil_tar = tmp_path / "evil.tar.xz"
    raw = _make_hart_verity_xml("P1", "Mail", "Alice")
    with tarfile.open(evil_tar, "w:xz") as tf:
        info = tarfile.TarInfo(name="../evil.xml")
        info.size = len(raw)
        tf.addfile(info, io.BytesIO(raw))
    with pytest.raises(ValueError, match="Unsafe"):
        parse_rcv_tar_xz(evil_tar, source_r2_key="raw/test/evil.tar.xz")


def test_chunked_and_private_cvr_stream_xml_and_dominion_parity(tmp_path: Path) -> None:
    from r2_silver_intake.cli.normalize_r2_chunked import _stream_cvr_tar_path, _stream_cvr_zip_path
    from r2_silver_intake.cli.normalize_r2_private_enclave import _parse_private_cvr_zip

    manifests = {
        "ContestManifest.json": {"List": [{"Id": 5, "Description": "School Board"}]},
        "CandidateManifest.json": {
            "List": [
                {"Id": 51, "Description": "Dana"},
                {"Id": 52, "Description": "Eli"},
            ]
        },
    }
    b1 = {
        "ElectionDate": "20231107",
        "Sessions": [
            {
                "CountingGroupId": "Early",
                "Original": {
                    "PrecinctPortionId": "P1",
                    "Cards": [
                        {
                            "Contests": [
                                {"Id": 5, "Marks": [{"CandidateId": 51, "IsVote": True, "Rank": 1}]}
                            ]
                        }
                    ],
                },
            }
        ],
    }
    b2 = {
        "Sessions": [
            {
                "CountingGroupId": "Early",
                "Original": {
                    "PrecinctPortionId": "P1",
                    "Cards": [
                        {
                            "Contests": [
                                {"Id": 5, "Marks": [{"CandidateId": 52, "IsVote": True, "Rank": 2}]}
                            ]
                        }
                    ],
                },
            }
        ],
    }
    xml_a = _make_hart_verity_xml("P1", "Early", "Dana")
    xml_b = _make_hart_verity_xml("P2", "Mail", "Eli")

    zpath = tmp_path / "combo.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for name, doc in manifests.items():
            zf.writestr(name, json.dumps(doc))
        zf.writestr("b1.json", json.dumps(b1))
        zf.writestr("b2.json.gz", gzip.compress(json.dumps(b2).encode("utf-8")))
        zf.writestr("h1.xml", xml_a)
        zf.writestr("h2.xml.gz", gzip.compress(xml_b))

    tpath = tmp_path / "combo.tar.gz"
    with tarfile.open(tpath, "w:gz") as tf:
        for name, doc in manifests.items():
            raw = json.dumps(doc).encode("utf-8")
            ti = tarfile.TarInfo(name=name)
            ti.size = len(raw)
            tf.addfile(ti, io.BytesIO(raw))
        for name, raw in (
            ("b1.json", json.dumps(b1).encode("utf-8")),
            ("b2.json.gz", gzip.compress(json.dumps(b2).encode("utf-8"))),
            ("h1.xml", xml_a),
            ("h2.xml.gz", gzip.compress(xml_b)),
        ):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(raw)
            tf.addfile(ti, io.BytesIO(raw))

    tmp_work = tmp_path / "work"
    tmp_work.mkdir()

    for df in (
        _stream_cvr_zip_path(
            zpath,
            source_r2_key="raw/test/combo.zip",
            source_sha256="5" * 64,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_work,
            jurisdiction_name="Test County",
        ),
        _stream_cvr_tar_path(
            tpath,
            source_r2_key="raw/test/combo.tar.gz",
            source_sha256="5" * 64,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_work,
            jurisdiction_name="Test County",
        ),
        _parse_private_cvr_zip(
            zpath,
            source_r2_key="raw/test/combo.zip",
            source_sha256="5" * 64,
            state_abbr="CO",
            cycle=0,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_work,
        ),
    ):
        assert int(df["votes"].sum()) == 4
        dom = df.loc[df["vendor_format"] == "dominion_json_cvr"]
        assert set(dom["ballot_type"]) == {"Early|rcv_rank_1", "Early|rcv_rank_2"}
        assert set(dom["election_label"]) == {"2023"}
        assert set(dom["contest_name"]) == {"School Board"}
        xml = df.loc[df["vendor_format"] == "hart_or_nist_xml"]
        assert int(xml["votes"].sum()) == 2


def test_cvr_zip_5000_hart_xml_benchmark(tmp_path: Path) -> None:
    import time

    from r2_silver_intake.intake.adapters.archive_unpacker import parse_cvr_zip

    payload_a = _make_hart_verity_xml("P1", "Mail", "Alice")
    payload_b = _make_hart_verity_xml("P2", "InPerson", "Bob")
    zip_path = tmp_path / "hart_5000.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for i in range(5000):
            zf.writestr(f"ballot_{i:05d}.xml", payload_a if i % 2 == 0 else payload_b)

    t0 = time.perf_counter()
    df = parse_cvr_zip(
        zip_path,
        source_r2_key="raw/tx/hart_5000.zip",
        source_sha256="9" * 64,
        state_abbr="TX",
        cycle=2024,
    )
    elapsed = time.perf_counter() - t0
    assert int(df["votes"].sum()) == 5000
    assert elapsed < 3.0, f"Expected 5000-member Hart XML ZIP in <3.0s, took {elapsed:.2f}s"


def test_cvr_dominion_malformed_counts_windows_paths_and_corrupt_tar_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from r2_silver_intake.cli.normalize_r2_chunked import _stream_cvr_tar_path, _stream_cvr_zip_path
    from r2_silver_intake.cli.normalize_r2_private_enclave import _parse_private_cvr_zip
    from r2_silver_intake.intake.adapters.archive_unpacker import parse_cvr_zip
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        aggregate_cvr_zip_bytes,
        aggregate_dominion_json_cvr,
    )

    # P2 #2: malformed Overvotes / Undervotes ("N/A", {}) parse cleanly as 0.
    malformed_dom = {
        "Sessions": [
            {
                "CountingGroupId": "Mail",
                "Original": {
                    "PrecinctPortionId": "P1",
                    "Cards": [
                        {
                            "Contests": [
                                {
                                    "Id": 1,
                                    "Description": "Mayor",
                                    "Overvotes": "N/A",
                                    "Undervotes": {},
                                    "Marks": [
                                        {"CandidateId": 11, "Description": "Alice", "IsVote": True}
                                    ],
                                }
                            ]
                        }
                    ],
                },
            }
        ]
    }
    df_mal = aggregate_dominion_json_cvr(malformed_dom, source_r2_key="raw/test/mal.json")
    assert int(df_mal["votes"].sum()) == 1
    assert set(df_mal["selection_name"]) == {"Alice"}

    # P2 #3: Windows-style backslash paths resolve manifests and parse cleanly.
    win_zip = tmp_path / "win_paths.zip"
    dom_doc = {
        "Sessions": [
            {
                "CountingGroupId": "Mail",
                "Original": {
                    "PrecinctPortionId": "P1",
                    "Cards": [
                        {
                            "Contests": [
                                {
                                    "Id": 42,
                                    "Marks": [{"CandidateId": 420, "IsVote": True}],
                                }
                            ]
                        }
                    ],
                },
            }
        ]
    }
    with zipfile.ZipFile(win_zip, "w") as zf:
        zf.writestr(
            r"sub\ContestManifest.json",
            json.dumps({"List": [{"Id": 42, "Description": "Assessor"}]}),
        )
        zf.writestr(
            r"sub\CandidateManifest.json",
            json.dumps({"List": [{"Id": 420, "Description": "Jordan"}]}),
        )
        zf.writestr(r".\dir\CvrExport_0.json", json.dumps(dom_doc))
        zf.writestr(r".\dir\ballot.xml", _make_hart_verity_xml("P1", "Mail", "Taylor"))

    tmp_work = tmp_path / "win_work"
    tmp_work.mkdir()
    for got in (
        parse_cvr_zip(win_zip, source_r2_key="raw/test/win_paths.zip"),
        _stream_cvr_zip_path(
            win_zip,
            source_r2_key="raw/test/win_paths.zip",
            source_sha256="6" * 64,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_work,
        ),
        _parse_private_cvr_zip(
            win_zip,
            source_r2_key="raw/test/win_paths.zip",
            source_sha256="6" * 64,
            state_abbr="WA",
            cycle=2024,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_work,
        ),
    ):
        dom_rows = got.loc[got["vendor_format"] == "dominion_json_cvr"]
        assert set(dom_rows["contest_name"]) == {"Assessor"}
        assert set(dom_rows["selection_name"]) == {"Jordan"}
        xml_rows = got.loc[got["vendor_format"] == "hart_or_nist_xml"]
        assert int(xml_rows["votes"].sum()) == 1

    got_bytes_dom = aggregate_cvr_zip_bytes(
        win_zip.read_bytes(),
        source_r2_key="raw/test/win_paths.zip",
        vendor_format="dominion_json_cvr",
    )
    assert set(got_bytes_dom["contest_name"]) == {"Assessor"}
    assert set(got_bytes_dom["selection_name"]) == {"Jordan"}
    got_bytes_xml = aggregate_cvr_zip_bytes(
        win_zip.read_bytes(),
        source_r2_key="raw/test/win_paths.zip",
        vendor_format="hart_or_nist_xml",
    )
    assert int(got_bytes_xml["votes"].sum()) == 1

    # P2 #4: corrupt/unreadable TAR manifest skips cleanly without aborting healthy members.
    tar_path = tmp_path / "corrupt_manifest.tar.gz"
    xml_raw = _make_hart_verity_xml("P1", "Mail", "Morgan")
    bad_manifest = b'{"List": [{"Id": 1, "Description": "Bad"}]}'
    with tarfile.open(tar_path, "w:gz") as tf:
        for mname, payload in (("ContestManifest.json", bad_manifest), ("ballot.xml", xml_raw)):
            ti = tarfile.TarInfo(name=mname)
            ti.size = len(payload)
            tf.addfile(ti, io.BytesIO(payload))

    orig_extractfile = tarfile.TarFile.extractfile

    def _failing_manifest_extractfile(self: tarfile.TarFile, member: Any) -> Any:
        if isinstance(member, tarfile.TarInfo) and "contestmanifest.json" in member.name.lower():
            raise OSError("simulated truncated tar manifest")
        return orig_extractfile(self, member)

    monkeypatch.setattr(tarfile.TarFile, "extractfile", _failing_manifest_extractfile)
    got_chunked_tar = _stream_cvr_tar_path(
        tar_path,
        source_r2_key="raw/test/corrupt_manifest.tar.gz",
        source_sha256="7" * 64,
        source_trust="unverified_third_party_mirror",
        tmp_root=tmp_work,
    )
    assert int(got_chunked_tar["votes"].sum()) == 1
    got_rcv_tar = parse_rcv_tar_xz(
        tar_path,
        source_r2_key="raw/test/corrupt_manifest.tar.gz",
        source_sha256="7" * 64,
    )
    assert int(got_rcv_tar["votes"].sum()) == 1


def test_inspect_nested_cvr_zip_and_strict_parser_warning_trap(tmp_path: Path) -> None:
    from r2_silver_intake.intake.adapters.archive_unpacker import (
        _parse_delimited_strict,
        parse_cvr_zip,
    )

    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w") as izf:
        izf.writestr(
            "CvrExport_100.json",
            json.dumps(
                {
                    "Sessions": [
                        {
                            "IsCurrent": True,
                            "CountingGroupId": 1,
                            "Original": {
                                "Cards": [
                                    {
                                        "PrecinctPortionId": 1,
                                        "Contests": [
                                            {
                                                "Id": 10,
                                                "Marks": [{"CandidateId": 101, "IsVote": True}],
                                            }
                                        ],
                                    }
                                ]
                            },
                        }
                    ]
                }
            ),
        )
    outer_zip = tmp_path / "Attachments-10_11.zip"
    with zipfile.ZipFile(outer_zip, "w") as ozf:
        ozf.writestr("Archive 10.zip", inner_buf.getvalue())

    cls = inspect_and_classify_zip(
        outer_zip,
        r2_key="raw/ca/pre2024__san_bernardino__Attachments-10_11.zip",
    )
    assert cls["kind"] == "cvr_zip"
    assert cls["selected_members"] == ["Archive 10.zip"]
    parsed_cvr = parse_cvr_zip(
        outer_zip,
        source_r2_key="raw/ca/pre2024__san_bernardino__Attachments-10_11.zip",
        members=cls["selected_members"],
        external_dominion_lookups=({"10": "Mayor"}, {"101": "Alice"}, {}, {}),
    )
    assert int(parsed_cvr["votes"].sum()) == 1
    assert set(parsed_cvr["selection_name"]) == {"Alice"}

    ragged = "h1\nval1,extra_dropped_if_untrapped,more\nval2\n"
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded:parser_error"):
        _parse_delimited_strict(ragged, sep=",", has_header=True, bad_rows_allowed=0)


def test_inspect_nested_zip_negative_controls_and_gz_json(tmp_path: Path) -> None:
    from r2_silver_intake.intake.adapters.archive_unpacker import _nested_zip_looks_like_cvr

    # 1. Generic manifest.json inside a nested zip alongside results.csv must stay tabular_zip.
    meta_inner = io.BytesIO()
    with zipfile.ZipFile(meta_inner, "w") as izf:
        izf.writestr("manifest.json", json.dumps({"dataset": "dataverse_export"}))
    tab_outer = tmp_path / "results_bundle.zip"
    with zipfile.ZipFile(tab_outer, "w") as ozf:
        ozf.writestr("results.csv", "precinct,candidate,votes\nP1,Alice,10\n")
        ozf.writestr("metadata.zip", meta_inner.getvalue())
    cls_tab = inspect_and_classify_zip(tab_outer, r2_key="raw/wi/results_bundle.zip")
    assert cls_tab["kind"] == "tabular_zip"
    assert cls_tab["selected_members"] == ["results.csv"]

    # 2. Gzip-compressed CVR JSON without 'cvr' in filename is detected inside nested zip.
    gz_inner = io.BytesIO()
    with zipfile.ZipFile(gz_inner, "w") as izf:
        izf.writestr(
            "ballots_part_01.json.gz",
            gzip.compress(b'{"CastVoteRecords":[{"Id":1}]}'),
        )
    assert _nested_zip_looks_like_cvr(gz_inner.getvalue()) == (True, False)
    gz_outer = tmp_path / "nested_gz_cvr.zip"
    with zipfile.ZipFile(gz_outer, "w") as ozf:
        ozf.writestr("part1.zip", gz_inner.getvalue())
    cls_gz = inspect_and_classify_zip(gz_outer, r2_key="raw/ca/nested_gz_cvr.zip")
    assert cls_gz["kind"] == "cvr_zip"
    assert cls_gz["selected_members"] == ["part1.zip"]

    # 3. Corrupt nested zip alongside a CSV does not crash inspection.
    corrupt_outer = tmp_path / "corrupt_nested.zip"
    with zipfile.ZipFile(corrupt_outer, "w") as ozf:
        ozf.writestr("results.csv", "precinct,votes\nP1,5\n")
        ozf.writestr("broken.zip", b"not-a-valid-zip-stream")
    cls_corrupt = inspect_and_classify_zip(corrupt_outer, r2_key="raw/wi/corrupt_nested.zip")
    assert cls_corrupt["kind"] == "tabular_zip"
    assert cls_corrupt["selected_members"] == ["results.csv"]


def test_blocks_mhtml_yaml_dotfiles_and_repo_metadata_but_keeps_truncated_csv(
    tmp_path: Path,
) -> None:
    from r2_silver_intake.intake.adapters.archive_unpacker import _read_delimited_text_to_df
    from r2_silver_intake.intake.adapters.tabular import _looks_like_delimited_text_bytes

    mhtml_payload = (
        "From: <Saved by Blink>\n"
        "Subject: GA Audit\n"
        "Date: Fri, 20 Nov 2026 23:28:40 GMT\n"
        "MIME-Version: 1.0\n"
        "Content-Type: multipart/related; boundary=abc\n\n"
        "Line,One\nLine,Two\n"
    )
    assert not _looks_like_delimited_text_bytes(mhtml_payload.encode("utf-8"))
    assert not _looks_like_delimited_text_bytes(
        b"-----BEGIN PUBLIC KEY-----\nA,B\nC,D\n-----END PUBLIC KEY-----\n"
    )
    # Positive CSV header/banner controls must NOT be falsely rejected by From: / from_date guards.
    assert _looks_like_delimited_text_bytes(b"from_date,votes\n2024-11-05,10\n2024-11-06,20\n")
    assert _looks_like_delimited_text_bytes(b"From,To,Votes\nP1,P2,10\nP3,P4,20\n")
    df_banner = _read_delimited_text_to_df("From: 2024 Election Results\nCounty,Votes\nAdams,10\n")
    assert len(df_banner) == 1
    with pytest.raises(ValueError, match="non_tabular_prose_or_html"):
        _read_delimited_text_to_df(mhtml_payload)

    pem_payload = b"-----BEGIN PUBLIC KEY-----\na,b\nc,d\n-----END PUBLIC KEY-----\n"
    yaml_payload = b"jobs:\n\ttest: true,yes\n\tbuild: 1,2\n"
    zip_path = tmp_path / "repo_with_noise.zip"
    with zipfile.ZipFile(zip_path, "w") as ozf:
        ozf.writestr("./data/results.csv", "precinct,votes\nP1,10\n")
        ozf.writestr("data/tallies.dat", "precinct,votes\nP2,15\n")
        ozf.writestr("data/counts.tab", "precinct\tvotes\nP3\t25\n")
        ozf.writestr("data/sub.csv.gz", gzip.compress(b"precinct,votes\nP4,30\n"))
        ozf.writestr("data/sub_tab.txt.gz", gzip.compress(b"precinct,votes\nP5,35\n"))
        ozf.writestr("data/precincts.asc", "precinct,votes\nP6,40\n")
        ozf.writestr("data/pl94.pl", "precinct|votes\nP7|45\n")
        ozf.writestr(
            "data/very_long_truncated_census_export_file_name_without_ext",
            "precinct,votes\nP8,50\n",
        )
        # Non-tabular noise (plain, compressed, dotdir, and extensionless prose/MIME/PEM)
        ozf.writestr("evidence/saved.mhtml", mhtml_payload)
        ozf.writestr("evidence/saved.mhtml.gz", gzip.compress(mhtml_payload.encode("utf-8")))
        ozf.writestr("evidence/saved_mime_no_ext", mhtml_payload)
        ozf.writestr(".github/workflows/lint.yml", yaml_payload)
        ozf.writestr("config/lint.yml.gz", gzip.compress(yaml_payload))
        ozf.writestr("config/settings.yaml.bz2", bz2.compress(yaml_payload))
        ozf.writestr(".pre-commit-config.yaml", "repos:\n- repo: a,b\n- rev: 1,2\n")
        ozf.writestr(".gitignore", "*.pyc,*.pyo\nbuild/,dist/\n")
        ozf.writestr(".git/HEAD", "ref: refs/heads/main\n")
        ozf.writestr(".git/config", "[core]\n\trepositoryformatversion = 0\n")
        ozf.writestr("Makefile", "all:\n\techo a,b\n\techo c,d\n")
        ozf.writestr("Makefile.gz", gzip.compress(b"all:\n\techo a,b\n\techo c,d\n"))
        ozf.writestr("VERSION", "1.2.3\n")
        ozf.writestr("Gemfile", 'source "https://example.org"\ngem "a", "1"\n')
        ozf.writestr("SHA256SUMS", "abc123  file1.csv,ok\ndef456  file2.csv,ok\n")
        ozf.writestr("cosign.pub", pem_payload)
        ozf.writestr("keys/cosign.pub.bz2", bz2.compress(pem_payload))
        ozf.writestr("keys/signing_pem_no_ext", pem_payload)

    expected_valid = {
        "./data/results.csv",
        "data/tallies.dat",
        "data/counts.tab",
        "data/sub.csv.gz",
        "data/sub_tab.txt.gz",
        "data/precincts.asc",
        "data/pl94.pl",
        "data/very_long_truncated_census_export_file_name_without_ext",
    }
    cls = inspect_and_classify_zip(zip_path, r2_key="raw/test/repo_with_noise.zip")
    assert cls["kind"] == "tabular_zip"
    assert set(cls["selected_members"]) == expected_valid

    unpacked = unpack_tabular_zip(
        zip_path,
        source_r2_key="raw/test/repo_with_noise.zip",
        source_sha256="a" * 64,
        members=None,
    )
    df = unpacked["tabular_df"]
    assert len(df) == len(expected_valid)
    assert set(df["_source_member"]) == expected_valid
    assert unpacked["conservation"]["archive_members_total"] == len(expected_valid)
    assert unpacked["conservation"]["archive_members_ingested"] == len(expected_valid)
    assert unpacked["conservation"]["archive_members_skipped"] == 0
