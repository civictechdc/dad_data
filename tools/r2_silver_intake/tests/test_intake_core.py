"""Unit tests for Wave 1A DRY schema extraction and Parquet writer core."""

from __future__ import annotations

from collections import namedtuple
import gzip
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import time
from xml.sax.saxutils import escape
import zipfile

import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.intake import (
    SCHEMA_CATALOG_COLUMNS,
    canonical_header_sig,
    detect_pii_columns,
    probe_bytes_sample,
    probe_manifest_entries,
    sniff_csv_header_and_dialect,
    sniff_magic_format,
    validate_table_columns,
    write_silver_parquet,
)
from r2_silver_intake.intake.adapters.tabular import (
    classify_excel_sheet_role,
    detect_excel_header_row,
    drop_subtotal_rows,
    group_excel_sheets_by_schema,
    is_headerless_first_row,
    parse_excel_workbook_tabular,
    parse_tar_bundle_tabular,
    read_csv_text_strict,
    read_excel_workbook_calamine,
    read_excel_workbook_with_receipts,
    split_arlo_sections,
    stream_tar_csv_bundle,
)
from r2_silver_intake.intake.schema_probe import (
    CsvDialectProbe,
    probe_csv_dialect_and_header,
)
from r2_silver_intake.io_utils import decode_text_bytes, detect_bomless_utf16


def test_magic_format_ignores_misleading_extensions() -> None:
    # XLSX bytes disguised with .pdf filename (matches NV 2026 polling files).
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", "<workbook/>")
    assert sniff_magic_format(buf.getvalue(), "nv_2026_polls_20783.pdf") == "xlsx"

    # TSV bytes disguised as .txt (matches MT 2026G precinct file).
    tsv = b"County ID\tCounty\tPrecinct\tRace\tVotes\n01\tBEAVERHEAD\tP01\tSEN\t41\n"
    assert sniff_magic_format(tsv, "mt_2026g.txt") == "tsv"

    # GZIP-wrapped CSV with UTF-8 BOM (matches NV 2024 precinct file).
    gz_csv = gzip.compress(
        b"\xef\xbb\xbfJurisdiction,Precinct,Race,Candidate,Votes\nA,P1,Gov,X,1\n"
    )
    assert sniff_magic_format(gz_csv, "nv_2024_prec.csv.gz") == "csv"

    # Binary PNG/XZ/null-heavy files and Quarto prose must NEVER misclassify as CSV/TSV.
    assert sniff_magic_format(b"\x89PNG\r\n\x1a\n\x00\t\t\trest", "chart.png") == "png"
    assert sniff_magic_format(b"\xfd7zXZ\x00\t\t\trest", "archive.xz") == "xz"
    assert sniff_magic_format(b"# Title\nSome prose, with commas, here.\n", "doc.qmd") == "text_doc"

    # Dominion JSON CVR containing both "Contests" and "Sessions" must route to cvr_canonical!
    dom_json = json.dumps(
        {"Version": "5.5", "Sessions": [{"TabulatorId": 1, "Original": {"Contests": []}}]}
    ).encode("utf-8")
    r_dom = probe_bytes_sample(dom_json, r2_key="mi/alcona_CvrExport_0.json.gz", sha256="e" * 64)
    assert r_dom.vendor_hint == "dominion_json_cvr"
    assert r_dom.route == "cvr_canonical"

    # P0-6: Private local host paths in raw JSON previews must be redacted before storage.
    leaked_json = ('{"output_dir": "/' + "Users" + '/alice/Work/data"}').encode("utf-8")
    r_priv = probe_bytes_sample(leaked_json, r2_key="raw/status.json", sha256="f" * 64)
    assert "REDACTED_LOCAL_PATH" in r_priv.sample_preview
    assert "/Users/" not in r_priv.sample_preview

    # P0-1: Dominion 4-row CSV with CvrNumber/TabulatorNum on row 3 must route to cvr_canonical.
    dom_r3 = (
        "Clark County 2026 Primary,,,,\n"
        ",,President,,\n"
        ",,Alice,,\n"
        "CvrNumber,TabulatorNum,BatchId,PrecinctPortion,BallotType\n"
        "1,10,2,P1,Mail\n"
    )
    _, _, span3, _, vend3 = sniff_csv_header_and_dialect(dom_r3)
    assert vend3 == "dominion_csv_4row"
    assert span3 >= 3


def test_header_sig_order_and_case_invariant() -> None:
    s1 = canonical_header_sig(["County Name", "Precinct_ID", "Votes"])
    s2 = canonical_header_sig(["votes", "county_name", "Precinct ID"])
    assert len(s1) == 16
    assert s1 == s2


def test_dominion_4row_header_detection() -> None:
    raw = (
        "County General 2024,5.17.18.1,,,,\n"
        ",President (Vote For=1),President (Vote For=1),US Senate (Vote For=1),\n"
        ",Alice,Bob,Carol,\n"
        ",DEM,REP,DEM,\n"
        "Cast Vote Record,Tabulator,Batch,Precinct,Ballot Type\n"
        "1,100,1,P1,Mail\n"
    )
    delim, idx, span, cols, vendor = sniff_csv_header_and_dialect(raw)
    assert delim == ","
    assert idx == 0
    assert span == 4
    assert vendor == "dominion_csv_4row"
    assert "President (Vote For=1)" in cols


def test_probe_routes_clarity_az_pii_and_mislabels() -> None:
    clarity_xml = b'<?xml version="1.0"?><ElectionResult><Region>Parker</Region></ElectionResult>'
    r_xml = probe_bytes_sample(clarity_xml, r2_key="tx/parker/detail.xml", sha256="a" * 64)
    assert r_xml.route == "clarity_xml"
    assert r_xml.vendor_hint == "clarity_xml"

    az_json = json.dumps(
        [{"CountyName": "Apache", "ContestName": "President", "ChoiceTotalVotes": 100}]
    ).encode()
    r_az = probe_bytes_sample(az_json, r2_key="az/all_county_races.json", sha256="b" * 64)
    assert r_az.route == "json_enr"
    assert r_az.vendor_hint == "az_cdn_json"

    pii_csv = b"voter_id,first_name,last_name,precinct,votes\n123,Jane,Doe,P1,1\n"
    r_pii = probe_bytes_sample(pii_csv, r2_key="fl/port_st_lucie.csv", sha256="c" * 64)
    assert r_pii.route == "quarantine_pii_restricted"
    assert "voter_id" in json.loads(r_pii.pii_columns_json)
    assert detect_pii_columns(["voter_id", "precinct"]) == ["voter_id"]

    # Public ballot candidate columns (MT 2026G) must NOT trip voter PII quarantine.
    mt_tsv = (
        b"County ID\tCounty\tPrecinct\tRace\tCandidate Last Name\tVotes\tFull Name On Ballot\n"
        b"01\tBEAVERHEAD\tP01\tSEN\tSMITH\t41\tALICE SMITH\n"
    )
    r_mt = probe_bytes_sample(mt_tsv, r2_key="mt/mt_2026g.txt.gz", sha256="d" * 64)
    assert r_mt.route == "tabular"
    assert json.loads(r_mt.pii_columns_json) == []

    # Clarity summary CSV with "(Vote For 1)" + vote totals must NOT misclassify as Dominion 4-row.
    clarity_sum = (
        "line number,contest name,choice name,party name,total votes,percent\n"
        "1,United States Senator (Vote For 1),Alice,DEM,3898,66.60\n"
        "2,United States Senator (Vote For 1),Bob,REP,1955,33.40\n"
        "3,Governor (Vote For 1),Carol,DEM,4000,70.00\n"
        "4,Governor (Vote For 1),Dan,REP,1714,30.00\n"
        "5,AG (Vote For 1),Eve,DEM,3500,60.00\n"
    )
    _, _, span, _, vendor = sniff_csv_header_and_dialect(clarity_sum)
    assert span == 1
    assert vendor != "dominion_csv_4row"


def test_probe_manifest_dedups_sha_and_skips_cache_and_parts(tmp_path: Path) -> None:
    fetches: list[str] = []

    def fake_fetch(key: str, nbytes: int) -> bytes:
        fetches.append(key)
        return b"County,Precinct,Office,Votes\nA,P1,Gov,10\n"

    entries = [
        {"r2_key": "companions-cache/foo/bar.parquet", "sha256": "1" * 64, "bytes": 100},
        {"r2_key": "raw/tarrant/ballots.zip.part000", "sha256": "2" * 64, "bytes": 100},
        {"r2_key": "raw/openelections/a.csv", "sha256": "3" * 64, "bytes": 50},
        {"r2_key": "raw/openelections/a_dup.csv", "sha256": "3" * 64, "bytes": 50},
    ]
    out_pq = tmp_path / "schema_catalog.parquet"
    df, counts = probe_manifest_entries(
        entries,
        fetch_sample_fn=fake_fetch,
        out_parquet=out_pq,
        unmapped_json=tmp_path / "unmapped.json",
        min_free_gib=1.0,
    )
    assert fetches == ["raw/openelections/a.csv"]
    assert list(df.columns) == list(SCHEMA_CATALOG_COLUMNS)
    assert counts["skip_already_parquet"] == 1
    assert counts["skip_ballot_image_parts"] == 1
    assert counts["tabular"] == 1
    assert pq.read_metadata(out_pq).num_rows == 3


def test_writers_fail_fast_on_column_drift_and_pii(tmp_path: Path) -> None:
    df = pd.DataFrame({"state": ["GA"], "votes": [42]})
    with pytest.raises(ValueError, match="missing="):
        validate_table_columns(df, ["state", "vote_count"], context="unit_test")

    bad_pii = pd.DataFrame({"voter_id": ["x"], "votes": [1]})
    with pytest.raises(ValueError):
        write_silver_parquet(
            bad_pii,
            tmp_path / "bad.parquet",
            expected_columns=["voter_id", "votes"],
            source_urls=["https://example.org/a.csv"],
        )

    out_pq, out_rec = write_silver_parquet(
        df,
        tmp_path / "good.parquet",
        expected_columns=["state", "votes"],
        source_urls=["https://example.org/good.csv"],
    )
    assert out_pq.is_file() and out_rec.is_file()
    assert json.loads(out_rec.read_text())["row_count"] == 1


@pytest.mark.skipif(shutil.which("duckdb") is None, reason="duckdb CLI not installed")
def test_duckdb_dark_mode_fast_startup() -> None:
    t0 = time.monotonic()
    proc = subprocess.run(
        ["duckdb", "-dark-mode", "-batch", "-noheader", "-c", "SELECT 42;"],
        input="",
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    elapsed = time.monotonic() - t0
    assert "42" in proc.stdout
    assert elapsed < 1.5


def _make_minimal_xlsx_bytes(sheets: dict[str, list[list[str]]]) -> bytes:
    """Build a valid OOXML .xlsx workbook using stdlib zipfile (no openpyxl dependency)."""
    buf = io.BytesIO()
    sheet_names = list(sheets.keys())
    rels_ct = "application/vnd.openxmlformats-package.relationships+xml"
    doc_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        ct_overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheet_names) + 1)
        )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Default Extension="rels" ContentType="{rels_ct}"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{ct_overrides}</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{doc_rel}" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        wb_sheets = "".join(
            f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
            for i, name in enumerate(sheet_names, start=1)
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{wb_sheets}</sheets></workbook>",
        )
        wb_rels = "".join(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheet_names) + 1)
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{wb_rels}</Relationships>",
        )
        for s_idx, name in enumerate(sheet_names, start=1):
            row_xmls: list[str] = []
            for r_idx, row in enumerate(sheets[name], start=1):
                cell_xmls: list[str] = []
                for c_idx, val in enumerate(row):
                    if val == "":
                        continue
                    col_lbl = chr(ord("A") + c_idx)
                    cell_xmls.append(
                        f'<c r="{col_lbl}{r_idx}" t="inlineStr"><is><t>{escape(val)}</t></is></c>'
                    )
                row_xmls.append(f'<row r="{r_idx}">{"".join(cell_xmls)}</row>')
            zf.writestr(
                f"xl/worksheets/sheet{s_idx}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(row_xmls)}</sheetData></worksheet>",
            )
    return buf.getvalue()


def test_stream_tar_csv_bundle_recovers_posix_truncated_csvs_and_xlsx(tmp_path: Path) -> None:
    """BUG-3: Recover POSIX 100-char tar-truncated CSVs (.cs/.c/./none) and .xlsx members."""
    xlsx_bytes = _make_minimal_xlsx_bytes(
        {
            "NoticeList": [
                ["2022 RLA Public Notice", "", "", ""],
                ["Locality", "Location", "Time", "Date"],
                ["Bedford County", "Central Library", "09:00", "2022-11-28"],
                ["Carroll County", "Gov Center", "12:30", "2022-11-28"],
            ]
        }
    )
    trunc_none = (
        "160413__PD43+__2024_State_Representative_Special_Republican_Primary_"
        "6th_Worcester_District_including"
    )
    trunc_cs = "a" * 97 + ".cs"
    trunc_c = "b" * 98 + ".c"
    trunc_dot = "c" * 99 + "."
    assert len(trunc_none) == 100 and len(trunc_cs) == 100 and len(trunc_c) == 100

    tar_path = tmp_path / "ma_va_bundle.tar.gz"
    csv_body = b"City/Town,Ward,Pct,Votes\nBoston,1,1,120\n"
    tsv_trunc = b"City/Town\tWard\tPct\tVotes\nCambridge\t2\t3\t85\n"
    with tarfile.open(tar_path, "w:gz") as tf:
        for name, data in (
            ("normal.csv", csv_body),
            (trunc_none, csv_body),
            (trunc_cs, csv_body),
            (trunc_c, tsv_trunc),
            (trunc_dot, csv_body),
            ("va_notice.xlsx", xlsx_bytes),
            ("_manifest.json", b'{"captured_csvs": 5}\n'),
            ("report.pdf", b"%PDF-1.7\n1 0 obj\n"),
            ("._appledouble.csv", b"\x00\x05\x16\x07junk"),
            ("__MACOSX/._normal.csv", b"\x00\x05\x16\x07junk"),
            ("binary_blob_without_ext", b"\x00\x01\x02,a,b\n\x00\x03,c,d\n"),
        ):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    assert parse_tar_bundle_tabular is stream_tar_csv_bundle
    df, skipped = stream_tar_csv_bundle(tar_path, source_r2_key="raw/ma/ma_va_bundle.tar.gz")
    assert skipped == []
    assert len(df) == 7  # 5 CSV/TSV rows + 2 XLSX rows
    assert set(df["_source_member"]) == {
        "normal.csv",
        trunc_none,
        trunc_cs,
        trunc_c,
        trunc_dot,
        "va_notice.xlsx::NoticeList",
    }
    xlsx_rows = df.loc[df["_source_member"] == "va_notice.xlsx::NoticeList"]
    assert list(xlsx_rows["Locality"]) == ["Bedford County", "Carroll County"]


def test_is_headerless_first_row_and_year_header_guard() -> None:
    """BUG-4a: Detect headerless numeric/code rows while avoiding year-header false positives."""
    acs_r0 = ["ACSSF", "2019e1", "mi", "000", "0178", "0000001", "7562464", "1565440", "."]
    acs_r1 = ["ACSSF", "2019e1", "mi", "000", "0178", "0000002", "5557024", "1256811", "-12.3"]
    assert is_headerless_first_row(acs_r0, acs_r1) is True
    assert is_headerless_first_row(acs_r0) is True

    # Under 40% numeric in row0, but exact numeric column alignment with row1.
    aligned_r0 = ["MI", "Wayne", "DistrictA", "P01", "1234", "56.7"]
    aligned_r1 = ["MI", "Oakland", "DistrictB", "P02", "5678", "43.3"]
    assert is_headerless_first_row(aligned_r0, aligned_r1) is True

    # Normal text header MUST return False.
    assert (
        is_headerless_first_row(
            ["County", "Precinct", "Office", "Votes"],
            ["Ada", "P01", "Governor", "420"],
        )
        is False
    )

    # Year-indexed column headers MUST NOT be misclassified as headerless data.
    assert (
        is_headerless_first_row(
            ["County", "State", "2018", "2020", "2022", "2024"],
            ["Adams", "CO", "100", "200", "300", "400"],
        )
        is False
    )

    # 2-3 column headerless rows (B7): HI Census Block Equivalency & numeric rows match row1.
    assert is_headerless_first_row(["150010201001000", "2"], ["150010201001001", "2"]) is True
    assert is_headerless_first_row(["1", "2", "3"], ["4", "5", "6"]) is True
    # 2-3 column text or distinct-year headers and 1-column rows stay False.
    assert is_headerless_first_row(["County", "Votes"], ["Ada", "100"]) is False
    assert is_headerless_first_row(["2020", "2024"], ["100", "200"]) is False
    assert is_headerless_first_row(["150010201001000", "2"]) is False
    assert is_headerless_first_row(["100"], ["200"]) is False


def test_read_excel_workbook_calamine_skips_blank_and_banner_headers(tmp_path: Path) -> None:
    """BUG-7: Skip leading blank rows and sparse merged title banners in Excel workbooks."""
    wb_bytes = _make_minimal_xlsx_bytes(
        {
            "AuditDates": [
                ["", ""],
                ["COUNTY", "POST-ELECTION AUDIT DATE"],
                ["Allen", "9:30am on November 5th"],
                ["Anderson", "9am on November 6th"],
            ],
            "PollingPlaces": [
                ["2026 General Early Voting Polling Locations", "", "", "", ""],
                ["", "", "Week 1", "", ""],
                ["County", "Location Name", "Address", "City", "Zip Code"],
                ["", "", "", "", ""],
                ["Lander", "Courthouse", "50 State Route 305", "Battle Mountain", "89820"],
                ["Lander", "Community Bldg", "37 Mountain View Dr", "Battle Mountain", "89820"],
            ],
            "NormalTable": [
                ["County", "Precinct", "Votes", "Turnout"],
                ["Beaver", "P01", "1944", "0.702"],
                ["Cache", "P02", "14427", "0.362"],
            ],
        }
    )
    xlsx_path = tmp_path / "mixed_headers.xlsx"
    xlsx_path.write_bytes(wb_bytes)

    assert parse_excel_workbook_tabular is read_excel_workbook_calamine
    sheets = read_excel_workbook_calamine(xlsx_path)
    assert set(sheets.keys()) == {"AuditDates", "PollingPlaces", "NormalTable"}

    df_ks = sheets["AuditDates"]
    assert list(df_ks.columns) == ["COUNTY", "POST-ELECTION AUDIT DATE"]
    assert len(df_ks) == 2
    assert list(df_ks["COUNTY"]) == ["Allen", "Anderson"]

    df_nv = sheets["PollingPlaces"]
    assert list(df_nv.columns) == ["County", "Location Name", "Address", "City", "Zip Code"]
    assert len(df_nv) == 2
    assert list(df_nv["Location Name"]) == ["Courthouse", "Community Bldg"]

    df_norm = sheets["NormalTable"]
    assert list(df_norm.columns) == ["County", "Precinct", "Votes", "Turnout"]
    assert len(df_norm) == 2
    banner_df = pd.DataFrame([["Title", "", ""], ["A", "B", "C"], ["1", "2", "3"]])
    assert detect_excel_header_row(banner_df) == 1


def test_probe_handles_manual_gates_receipts_manifest_json_and_checkpoint(tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_fetch(key: str, nbytes: int) -> bytes:
        calls.append(key)
        if key.endswith(".jsonl.gz"):
            return gzip.compress(
                b'{"_record_type":"event_header","expected_ballots":100,"contests":[]}\n'
            )
        return b"County,Precinct,Office,Votes\nA,P1,Gov,10\n"

    entries = [
        {
            "r2_key": "raw/fetched-tier-bc/votedatabase_cvr_mirror/vt/Hubbardton_File_4.zip",
            "sha256": "1" * 64,
            "bytes": 1000,
        },
        {
            "r2_key": "raw/fetched-tier-bc/tier4_serp_ma/cvr/ma_pelham_cvr.pdf",
            "sha256": "2" * 64,
            "bytes": 2000,
        },
        {
            "r2_key": "raw/tier-bc-harvests/w1/file.parquet.sha256.json",
            "sha256": "3" * 64,
            "bytes": 300,
        },
        {
            "r2_key": "raw/fetched-tier-bc/tier21c/sd_2024p_audits.tar.gz.manifest.json",
            "sha256": "4" * 64,
            "bytes": 769,
            "chunked_manifest": True,
        },
        {
            "r2_key": "raw/fetched-tier-bc/tier22c/macomb_mi_event89_cvr.jsonl.gz",
            "sha256": "5" * 64,
            "bytes": 5000,
        },
        {
            "r2_key": "raw/fetched-tier-bc/tier1/results.csv",
            "sha256": "6" * 64,
            "bytes": 200,
        },
    ]
    ckpt = tmp_path / "probe_ckpt.jsonl"
    out_pq = tmp_path / "schema_catalog.parquet"
    df, counts = probe_manifest_entries(
        entries,
        fetch_sample_fn=fake_fetch,
        out_parquet=out_pq,
        checkpoint_jsonl=ckpt,
        max_workers=2,
        min_free_gib=1.0,
    )
    assert sorted(calls) == [
        "raw/fetched-tier-bc/tier1/results.csv",
        "raw/fetched-tier-bc/tier22c/macomb_mi_event89_cvr.jsonl.gz",
    ]
    by_key = dict(zip(df["r2_key"], df["route"]))
    assert (
        by_key["raw/fetched-tier-bc/votedatabase_cvr_mirror/vt/Hubbardton_File_4.zip"]
        == "quarantine_pii_restricted"
    )
    assert by_key["raw/fetched-tier-bc/tier4_serp_ma/cvr/ma_pelham_cvr.pdf"] == "pdf_needs_ocr"
    assert by_key["raw/tier-bc-harvests/w1/file.parquet.sha256.json"] == "skip_control_plane"
    assert (
        by_key["raw/fetched-tier-bc/tier21c/sd_2024p_audits.tar.gz.manifest.json"]
        == "skip_ballot_image_parts"
    )
    assert by_key["raw/fetched-tier-bc/tier22c/macomb_mi_event89_cvr.jsonl.gz"] == "cvr_canonical"
    assert by_key["raw/fetched-tier-bc/tier1/results.csv"] == "tabular"

    # Second run using checkpoint must perform ZERO network fetches!
    calls.clear()
    _, counts2 = probe_manifest_entries(
        entries,
        fetch_sample_fn=fake_fetch,
        out_parquet=out_pq,
        checkpoint_jsonl=ckpt,
        max_workers=2,
        min_free_gib=1.0,
    )
    assert calls == []
    assert counts2 == counts


def test_decode_text_bytes_bomless_utf16_and_binary_guards() -> None:
    """Contract 1: Canonical decode_text_bytes handles BOM-less UTF-16LE/BE & fails closed."""
    sample = "County,Precinct,Votes\nHonolulu,P01,1234\nMaui,P02,567\n"
    raw_le = sample.encode("utf-16-le")
    raw_be = sample.encode("utf-16-be")
    assert detect_bomless_utf16(raw_le) == "utf-16-le"
    assert detect_bomless_utf16(raw_be) == "utf-16-be"
    assert decode_text_bytes(raw_le) == sample
    assert decode_text_bytes(raw_be) == sample
    assert decode_text_bytes(gzip.compress(raw_le)) == sample

    # sniff_magic_format and probe_bytes_sample must NOT misclassify BOM-less UTF-16LE as binary.
    assert sniff_magic_format(raw_le, "hi/hi_results.csv") == "csv"
    probed = probe_bytes_sample(raw_le, r2_key="raw/hi/hi_results.csv", sha256="1" * 64)
    assert probed.detected_format == "csv"
    assert probed.encoding == "utf-16-le"
    assert probed.has_bom is False
    assert probed.route == "tabular"

    # Fail closed on binary containers (PK, PDF, PAR1, OLE2), high NULs, and >2% U+FFFD/ctrl.
    for bad in (
        b"PK\x03\x04zipdata",
        b"PK00spanned",
        b"%PDF-1.7\n",
        b"PAR1parquet",
        gzip.compress(b"PAR1parquet"),
    ):
        with pytest.raises(ValueError, match="binary_container"):
            decode_text_bytes(bad)
    with pytest.raises(ValueError, match="ole2_xls"):
        decode_text_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1xlsdata")
    with pytest.raises(ValueError, match="binary_null_bytes"):
        decode_text_bytes(b"abc\x00def\x00ghi\x00" * 50)
    with pytest.raises(ValueError, match="binary_control_bytes"):
        decode_text_bytes(("A,B\n" + "\ufffd" * 20).encode("utf-8"))

    # Rare stray NUL (<1%) and DOS EOF (\x1a) are stripped cleanly.
    rare_nul = ("County,Votes\n" + "Honolulu,100\n" * 30 + "Maui\x00,200\n\x1a").encode("utf-8")
    decoded = decode_text_bytes(rare_nul)
    assert "\x00" not in decoded and "\x1a" not in decoded
    assert "Maui,200" in decoded


def test_probe_csv_dialect_headerless_noaa_nws_nyc_and_ambiguity() -> None:
    """Contract 2 (RC1): Detect headerless NOAA/NWS/NYC/numeric row 0 + ambiguity margin."""
    # NOAA GHCN station ID + YYYYMMDD date in row 0.
    noaa = (
        "US1COAD0001,20240101,PRCP,0,,,N,\n"
        "US1COAD0001,20240102,PRCP,12,,,N,\n"
        "US1COAD0002,20240101,TMAX,85,,,N,\n"
    )
    p_noaa = probe_csv_dialect_and_header(noaa, r2_key="noaa/2024.csv.gz")
    assert isinstance(p_noaa, CsvDialectProbe)
    assert p_noaa.delimiter == ","
    assert p_noaa.has_header is False
    assert p_noaa.header_row_span == 0
    assert p_noaa.pattern_score > 0.5
    assert p_noaa.is_ambiguous is False
    assert p_noaa.columns == tuple(f"col_{i}" for i in range(8))

    df_noaa, stats_noaa = read_csv_text_strict(noaa, r2_key="noaa/2024.csv.gz")
    assert len(df_noaa) == 3  # Row 0 NOT promoted!
    assert df_noaa.iloc[0]["station_id"] == "US1COAD0001"
    assert stats_noaa["header_rows"] == 0
    assert stats_noaa["bad_rows"] == 0

    # NWS pipe-delimited headerless storm events.
    nws = (
        "20240115|TX|Harris|Tornado|10|500\n"
        "20240116|OK|Oklahoma|Hail|2|150\n"
        "20240117|KS|Sedgwick|Wind|0|75\n"
    )
    p_nws = probe_csv_dialect_and_header(nws, r2_key="nws/storm_shock.txt")
    assert p_nws.delimiter == "|"
    assert p_nws.has_header is False
    df_nws, _ = read_csv_text_strict(nws, r2_key="nws/storm_shock.txt")
    assert len(df_nws) == 3
    assert df_nws.iloc[0]["col_0"] == "20240115"

    # NYC EDLevel repeated key-value prefix (row0[:k] == row1[:k] for k >= 3).
    nyc = (
        '"01","000","00001","AD","01","ED","001","Public Counter","123"\n'
        '"01","000","00001","AD","01","ED","002","Public Counter","145"\n'
        '"01","000","00001","AD","01","ED","003","Public Counter","98"\n'
    )
    p_nyc = probe_csv_dialect_and_header(nyc, r2_key="nyc/edlevel.csv")
    assert p_nyc.has_header is False
    df_nyc, _ = read_csv_text_strict(nyc, r2_key="nyc/edlevel.csv")
    assert len(df_nyc) == 3
    assert df_nyc.iloc[0]["col_8"] == "123"

    # Pure numeric headerless row 0.
    p_num = probe_csv_dialect_and_header("1,2,3\n4,5,6\n7,8,9\n")
    assert p_num.has_header is False

    # Ambiguous delimiter tie (comma and semicolon both split identically -> delta < 0.05).
    ambig = "a,b;c\nd,e;f\ng,h;i\n"
    p_amb = probe_csv_dialect_and_header(ambig)
    assert p_amb.runner_up_margin < 0.05
    assert p_amb.is_ambiguous is True

    # Year-indexed column headers MUST still be treated as headers.
    yr_hdr = "County,State,2018,2020,2022,2024\nAdams,CO,100,200,300,400\n"
    p_yr = probe_csv_dialect_and_header(yr_hdr)
    assert p_yr.has_header is True
    assert p_yr.header_row_span == 1
    assert p_yr.columns == ("County", "State", "2018", "2020", "2022", "2024")

    # Legacy 5-tuple signature stays intact.
    legacy = sniff_csv_header_and_dialect(yr_hdr)
    assert isinstance(legacy, tuple) and len(legacy) == 5
    assert legacy[0] == "," and legacy[1] == 0 and legacy[2] == 1
    assert legacy[3] == ["County", "State", "2018", "2020", "2022", "2024"]


def test_arlo_multisection_trailing_comma_and_bad_rows_conservation(tmp_path: Path) -> None:
    """Contract 2 (RC9/RC11): Arlo sections, trailing commas, embedded parquet, bad_rows."""
    arlo_csv = (
        "######## ELECTION ########\n"
        "Field,Value\n"
        "Name,General 2024\n"
        "######## CONTESTS ########\n"
        "Contest,Candidate,Party,Votes\n"
        "President,Alice,DEM,1000\n"
        "President,Bob,REP,950\n"
    )
    p_arlo = probe_csv_dialect_and_header(arlo_csv, r2_key="rla/arlo_export.csv")
    assert p_arlo.is_multi_section is True
    sections = split_arlo_sections(arlo_csv)
    assert [s[0] for s in sections] == ["ELECTION", "CONTESTS"]

    # Trailing comma CSV (uniform N+1 data fields vs N header fields).
    trailing_csv = (
        "County,Office,Candidate,Votes\n"
        "Ada,Governor,Alice,100,\n"
        "Ada,Governor,Bob,90,\n"
        "Boise,Governor,Alice,50,\n"
    )
    p_tr = probe_csv_dialect_and_header(trailing_csv, r2_key="enr/trailing.csv")
    assert p_tr.has_trailing_comma is True
    assert p_tr.has_header is True
    df_tr, st_tr = read_csv_text_strict(trailing_csv, r2_key="enr/trailing.csv")
    assert list(df_tr.columns) == ["County", "Office", "Candidate", "Votes"]
    assert len(df_tr) == 3
    assert list(df_tr["Votes"]) == ["100", "90", "50"]
    assert st_tr["bad_rows"] == 0
    assert st_tr["has_trailing_comma"] is True

    # Strict bad_rows conservation: fail closed on ragged CSV by default (zero silent skips).
    ragged_csv = "A,B,C\n1,2,3\n4,5\n6,7,8\n"
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded"):
        read_csv_text_strict(ragged_csv, r2_key="bad/ragged.csv")
    df_ok, st_ok = read_csv_text_strict(ragged_csv, r2_key="bad/ragged.csv", max_bad_rows=1)
    assert st_ok["raw_rows"] == 3
    assert st_ok["silver_rows"] == 2
    assert st_ok["bad_rows"] == 1
    assert len(df_ok) == 2

    # Bundle with Arlo multi-section, BOM-less UTF-16LE CSV, embedded .parquet, and ragged CSV.
    pq_buf = io.BytesIO()
    pd.DataFrame({"county": ["Tarrant"], "votes": [42]}).to_parquet(pq_buf, index=False)
    hi_u16_bytes = "County,Precinct,Votes\nHonolulu,P01,77\n".encode("utf-16-le")

    tar_path = tmp_path / "hardened_bundle.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for name, data in (
            ("arlo.csv", arlo_csv.encode("utf-8")),
            ("hi_utf16le.csv", hi_u16_bytes),
            ("embedded_tarrant.parquet", pq_buf.getvalue()),
            ("ragged.csv", ragged_csv.encode("utf-8")),
        ):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    df_b, skipped_b = stream_tar_csv_bundle(tar_path, source_r2_key="raw/mixed/bundle.tar.gz")
    members = set(df_b["_source_member"])
    assert "arlo.csv::ELECTION" in members
    assert "arlo.csv::CONTESTS" in members
    assert "hi_utf16le.csv" in members
    assert "embedded_tarrant.parquet" in members
    assert len(df_b.loc[df_b["_source_member"] == "arlo.csv::CONTESTS"]) == 2
    assert len(df_b.loc[df_b["_source_member"] == "embedded_tarrant.parquet"]) == 1
    assert len(skipped_b) == 1
    assert skipped_b[0]["member"] == "ragged.csv"
    assert "csv_bad_rows_exceeded" in skipped_b[0]["reason"]


def test_sniff_magic_format_excludes_non_tabular_docs_and_control() -> None:
    """Contract 2 (RC11): Exclude non-tabular docs (text_doc) and harvest summaries (control)."""
    csv_like = b"foo,bar,baz\n1,2,3\n4,5,6\n"
    assert sniff_magic_format(csv_like, "repo/LICENSE.txt") == "text_doc"
    assert sniff_magic_format(csv_like, "raw/partial_movie_file_list.txt") == "text_doc"
    assert sniff_magic_format(csv_like, "raw/pr/ENR_PR26.txt") == "text_doc"
    assert sniff_magic_format(csv_like, "raw/docs/README.md") == "text_doc"
    assert sniff_magic_format(b'{"captured": 10}', "raw/harvest_summary_2026.json") == "control"
    assert sniff_magic_format(b'{"captured": 10}', "raw/harvest_summary.json.gz") == "control"


def test_excel_usda_ers_fips_str_doc_sheet_separation_merged_header_and_receipts(
    tmp_path: Path,
) -> None:
    """RC5: Preserve '01001' FIPS str, separate doc_sheets, collapse 2-row headers, trim footers."""
    import inspect

    from r2_silver_intake.excel_helpers import read_excel_calamine
    from r2_silver_intake.intake.adapters import tabular as tabular_mod

    # Backwards-compat invariant: excel_helpers default dtype=None unchanged; dead func deleted.
    assert inspect.signature(read_excel_calamine).parameters["dtype"].default is None
    assert not hasattr(tabular_mod, "csv_to_parquet_duckdb")

    wb_bytes = _make_minimal_xlsx_bytes(
        {
            "Documentation": [
                ["Variable", "Description"],
                ["FIPS", "5-digit county FIPS code including leading zeros"],
            ],
            "Overview": [
                ["USDA ERS County Summary Table"],
                ["Prepared for public release."],
            ],
            "CountyData": [
                ["Table 1. County Population and Income", "", "", "", "", ""],
                ["FIPS", "County", "Population", "", "Income", ""],
                ["", "", "2020", "2024", "Median", "Mean"],
                ["01001", "Autauga", "58805", "59900", "68000", "85000"],
                ["01003", "Baldwin", "231767", "246435", "73000", "95000"],
                ["Total", "", "290572", "306335", "", ""],
                ["Source: U.S. Census Bureau ACS 5-Year Estimates", "", "", "", "", ""],
            ],
            "OtherShape": [
                ["State", "Code"],
                ["AL", "01"],
            ],
        }
    )
    xlsx_path = tmp_path / "usda_ers.xlsx"
    xlsx_path.write_bytes(wb_bytes)

    assert classify_excel_sheet_role("Documentation") == "doc_sheet"
    assert classify_excel_sheet_role("README") == "doc_sheet"
    assert classify_excel_sheet_role("CountyData") == "data"

    sheets, receipt = read_excel_workbook_with_receipts(xlsx_path)
    assert set(sheets.keys()) == {"CountyData", "OtherShape"}
    assert set(receipt["doc_sheets_skipped"]) == {"Documentation", "Overview"}
    assert receipt["banner_rows"] == 1
    assert receipt["header_rows"] == 3  # 2-row merged CountyData + 1-row OtherShape
    assert receipt["footer_rows"] == 2  # Total + Source footnote

    df = sheets["CountyData"]
    assert list(df.columns) == [
        "FIPS",
        "County",
        "Population - 2020",
        "Population - 2024",
        "Income - Median",
        "Income - Mean",
    ]
    assert list(df["FIPS"]) == ["01001", "01003"]
    assert len(df) == 2

    # Schema grouper separates mismatched data sheets instead of blindly concatenating.
    grouped = group_excel_sheets_by_schema(sheets)
    assert len(grouped) == 2


def test_wave1a_review_p0_p1_b7_nits_regressions(tmp_path: Path) -> None:
    """Regressions for Wave 1A P0/P1 findings, Consultation 1 B7/M4, and Nits 1-4."""
    # P0-1: Pure-letter "USPRESIDENT" must not match NOAA station ID; Yes/No ballot-measure
    # header must not trigger headerless via bool.
    uspres_csv = "County,Precinct,USPRESIDENT,Votes\nAda,P01,Alice,120\nAda,P01,Bob,95\n"
    p_usp = probe_csv_dialect_and_header(uspres_csv)
    assert p_usp.has_header is True
    assert p_usp.columns == ("County", "Precinct", "USPRESIDENT", "Votes")
    df_usp, st_usp = read_csv_text_strict(uspres_csv)
    assert len(df_usp) == 2
    assert st_usp["bad_rows"] == 0

    yesno_csv = "County,Precinct,Yes,No\nAda,P01,450,320\nBoise,P02,120,85\n"
    p_yn = probe_csv_dialect_and_header(yesno_csv)
    assert p_yn.has_header is True
    assert p_yn.columns == ("County", "Precinct", "Yes", "No")

    yesno_bool_csv = "County,Precinct,Yes,No\nAda,P01,true,false\nBoise,P02,false,true\n"
    assert probe_csv_dialect_and_header(yesno_bool_csv).has_header is True

    # P0-1 (matched_data_cols >= 1): date-like header over numeric body must stay a header.
    date_hdr_mismatch = "County,State,01/01/2024,Notes\nAda,ID,100,ok\nBoise,ID,200,ok\n"
    assert probe_csv_dialect_and_header(date_hdr_mismatch).has_header is True

    # P0-2: Whitespace-only and delimiter-only (",,,") blank lines before header must not desync.
    desync_csv = (
        "   \n"
        ",,,\n"
        "Title Banner,,,\n"
        ",,,\n"
        "County,Precinct,Office,Votes\n"
        "Ada,P01,Gov,100\n"
        "Boise,P02,Gov,200\n"
    )
    p_desync = probe_csv_dialect_and_header(desync_csv)
    assert p_desync.has_header is True
    assert p_desync.header_row_index == 1
    df_desync, st_desync = read_csv_text_strict(desync_csv)
    assert list(df_desync.columns) == ["County", "Precinct", "Office", "Votes"]
    assert len(df_desync) == 2
    assert st_desync["banner_rows"] == 1
    assert st_desync["bad_rows"] == 0

    # Delimiter-only CSVs and Arlo sections must not raise IndexError.
    p_delims_only = probe_csv_dialect_and_header(",,,\n,,,\n")
    assert p_delims_only.has_header is False
    assert p_delims_only.columns == ()
    assert p_delims_only.is_ambiguous is True
    p_arlo_delims = probe_csv_dialect_and_header("######## SEC ########\n,,,\n,,,\n")
    assert p_arlo_delims.has_header is False
    assert p_arlo_delims.is_multi_section is True
    assert p_arlo_delims.vendor_hint == "multi_section_csv"
    df_delims_only, st_delims_only = read_csv_text_strict(",,,\n,,,\n")
    assert df_delims_only.empty
    assert st_delims_only["silver_rows"] == 0
    assert st_delims_only["bad_rows"] == 0

    # P0-3: Bannerless and titled 2-row merged Excel headers with all-text subheaders.
    # Also P1-5: Slash-date final row ("11/05/2024") preserved while real footnote "1/ ..." trimmed.
    # Also Nit-3: Multi-word "Registration Sources" data sheet preserved.
    wb_bytes = _make_minimal_xlsx_bytes(
        {
            "BannerlessMerged": [
                ["Location", "", "Votes", ""],
                ["County", "Precinct", "Early", "Election"],
                ["Ada", "P01", "100", "200"],
                ["Boise", "P02", "50", "75"],
            ],
            "TitledMergedText": [
                ["2024 Election Summary", "", "", "", "", ""],
                ["", "", "Registration", "", "Turnout", ""],
                ["FIPS", "County", "Active", "Inactive", "Mail", "InPerson"],
                ["01001", "Autauga", "1000", "100", "500", "400"],
            ],
            "BannerlessAllText": [
                ["Geography", "", "Schedule", ""],
                ["County", "Site", "Open", "Close"],
                ["Ada", "Library", "8am", "8pm"],
            ],
            "MetadataBanner": [
                ["State", "Virginia", "", ""],
                ["County", "Precinct", "Office", "Votes"],
                ["Accomack", "P01", "Gov", "321"],
            ],
            "SlashDateEnd": [
                ["Event", "ElectionDate", "County", "Votes"],
                ["Primary", "05/21/2024", "Ada", "100"],
                ["11/05/2024", "", "", ""],
            ],
            "RealFootnote": [
                ["County", "Votes"],
                ["Ada", "100"],
                ["1/ Revised count", ""],
            ],
            "Registration Sources": [
                ["County", "Source", "Active", "Inactive"],
                ["Ada", "DMV", "50000", "5000"],
                ["Boise", "Online", "4000", "300"],
            ],
            "Data Dictionary": [
                ["Field", "Type", "Description"],
                ["FIPS", "text", "Five-digit county identifier"],
                ["Active", "int", "Active registered voters"],
            ],
        }
    )
    wb_path = tmp_path / "wave1a_excel_fixes.xlsx"
    wb_path.write_bytes(wb_bytes)
    sheets, receipt = read_excel_workbook_with_receipts(wb_path)
    assert "Registration Sources" in sheets
    assert "Data Dictionary" in receipt["doc_sheets_skipped"]
    assert classify_excel_sheet_role("Registration Sources") == "doc_sheet"
    assert list(sheets["BannerlessMerged"].columns) == [
        "Location - County",
        "Location - Precinct",
        "Votes - Early",
        "Votes - Election",
    ]
    assert list(sheets["TitledMergedText"].columns) == [
        "FIPS",
        "County",
        "Registration - Active",
        "Registration - Inactive",
        "Turnout - Mail",
        "Turnout - InPerson",
    ]
    assert list(sheets["BannerlessAllText"].columns) == [
        "Geography - County",
        "Geography - Site",
        "Schedule - Open",
        "Schedule - Close",
    ]
    assert len(sheets["BannerlessAllText"]) == 1
    assert list(sheets["MetadataBanner"].columns) == ["County", "Precinct", "Office", "Votes"]
    assert len(sheets["SlashDateEnd"]) == 2
    assert sheets["SlashDateEnd"].iloc[-1]["Event"] == "11/05/2024"
    assert len(sheets["RealFootnote"]) == 1

    # P0-4: All-NUL and sparse mixed-NUL payloads must NOT match detect_bomless_utf16.
    assert detect_bomless_utf16(b"\x00" * 100) is None
    assert sniff_magic_format(b"\x00" * 100, "zero.bin") == "binary"
    sparse_mixed = (b"\x00A\x00\x00\x00B\x00\x00") * 20
    assert detect_bomless_utf16(sparse_mixed) is None

    # P1-6: Single-cell date/numeric banner above wider CSV falls through to header selection.
    banner_csv = "20241105\nCounty,Precinct,Votes\nAda,P01,100\nBoise,P02,200\n"
    p_ban = probe_csv_dialect_and_header(banner_csv)
    assert p_ban.has_header is True
    assert p_ban.header_row_index == 1
    df_ban, st_ban = read_csv_text_strict(banner_csv)
    assert list(df_ban.columns) == ["County", "Precinct", "Votes"]
    assert len(df_ban) == 2
    assert st_ban["bad_rows"] == 0

    # P1-7: Generic hint_encoding="utf-16" on BOM-less UTF-16BE must not mojibake.
    sample_be = "County,Precinct,Votes\nHonolulu,P01,123\n"
    assert decode_text_bytes(sample_be.encode("utf-16-be"), hint_encoding="utf-16") == sample_be

    # UTF-16LE headerless + trailing comma CSV.
    u16_hdrless_tr = "150010201001000,2,\n150010201001001,2,\n".encode("utf-16-le")
    txt_u16 = decode_text_bytes(u16_hdrless_tr)
    p_u16 = probe_csv_dialect_and_header(txt_u16)
    assert p_u16.has_header is False
    df_u16, st_u16 = read_csv_text_strict(txt_u16, probe=p_u16)
    assert len(df_u16) == 2
    assert list(df_u16.columns) == ["col_0", "col_1", "col_2"]
    assert st_u16["bad_rows"] == 0

    # Single-column CSV (with header and headerless).
    df_1c_hdr, st_1c_hdr = read_csv_text_strict("Votes\n100\n200\n")
    assert list(df_1c_hdr.columns) == ["Votes"]
    assert len(df_1c_hdr) == 2
    assert st_1c_hdr["has_header"] is True
    df_1c_nohdr, st_1c_nohdr = read_csv_text_strict("100\n200\n300\n")
    assert list(df_1c_nohdr.columns) == ["col_0"]
    assert len(df_1c_nohdr) == 3
    assert st_1c_nohdr["has_header"] is False

    # Consultation 1 B7: 2-column HI Census Block Equivalency CSV.
    hi_bef = "150010201001000,2\n150010201001001,2\n150010201001002,3\n"
    p_hi = probe_csv_dialect_and_header(hi_bef, r2_key="hi/block_equiv.csv")
    assert p_hi.has_header is False
    df_hi, st_hi = read_csv_text_strict(hi_bef, probe=p_hi)
    assert len(df_hi) == 3
    assert df_hi.iloc[0]["col_0"] == "150010201001000"
    assert st_hi["bad_rows"] == 0

    # Consultation 1 B7: drop_subtotal_rows preserves metric labels like "Total Population".
    metrics_df = pd.DataFrame(
        {
            "Metric": ["Total Population", "Total Registered Voters", "Total", "Turnout"],
            "Value": ["1000", "700", "1700", "0.7"],
        }
    )
    kept_m, drop_m = drop_subtotal_rows(metrics_df)
    assert drop_m == 1
    assert list(kept_m["Metric"]) == ["Total Population", "Total Registered Voters", "Turnout"]

    dim_df = pd.DataFrame(
        {"County": ["Ada", "Total Votes", "Grand Total"], "Votes": ["100", "100", "100"]}
    )
    kept_d, drop_d = drop_subtotal_rows(dim_df)
    assert drop_d == 2
    assert list(kept_d["County"]) == ["Ada"]

    # Nit-2 & Nit-4: Semicolon format sniff and explicit delimiter= override.
    semi_bytes = b"County;Precinct;Votes\nAda;P01;100\nBoise;P02;200\n"
    assert sniff_magic_format(semi_bytes, "eu/results.txt") == "csv"
    df_semi, st_semi = read_csv_text_strict(
        "County;Precinct;Votes\nAda;P01;100;\nBoise;P02;200;\n",
        delimiter=";",
    )
    assert list(df_semi.columns) == ["County", "Precinct", "Votes"]
    assert len(df_semi) == 2
    assert st_semi["delimiter"] == ";"
    assert st_semi["has_trailing_comma"] is True

    # P1-8: Arlo section atomicity & list-typed Parquet cells in stream_tar_csv_bundle.
    bad_arlo = "######## GOOD ########\nA,B\n1,2\n######## BAD ########\nX,Y,Z\n1,2,3\n4,5\n"
    list_pq = io.BytesIO()
    pd.DataFrame({"county": ["Ada"], "tags": [["a", "b"]]}).to_parquet(list_pq, index=False)
    tar_path = tmp_path / "atomicity_and_list.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for name, data in (
            ("bad_arlo.csv", bad_arlo.encode("utf-8")),
            ("list_cells.parquet", list_pq.getvalue()),
        ):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    df_atom, skipped_atom = stream_tar_csv_bundle(tar_path, source_r2_key="raw/test/atom.tar.gz")
    assert set(df_atom["_source_member"]) == {"list_cells.parquet"}
    assert df_atom.iloc[0]["tags"] == '["a", "b"]'
    assert len(skipped_atom) == 1
    assert skipped_atom[0]["member"] == "bad_arlo.csv"
    assert "csv_bad_rows_exceeded" in skipped_atom[0]["reason"]


def test_assert_disk_headroom_enforces_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify assert_disk_headroom passes >= floor and fails closed below floor."""
    disk_usage_nt = namedtuple("usage", ("total", "used", "free"))
    gib = 1024**3

    autouse_usage = shutil.disk_usage(tmp_path)
    assert autouse_usage.free >= 64 * gib
    assert autouse_usage.total >= autouse_usage.used + autouse_usage.free

    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: disk_usage_nt(200 * gib, 160 * gib, 40 * gib)
    )
    assert assert_disk_headroom(tmp_path, min_free_gib=22.0) == pytest.approx(40.0)

    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: disk_usage_nt(200 * gib, 190 * gib, 10 * gib)
    )
    with pytest.raises(RuntimeError, match="Disk headroom floor breached"):
        assert_disk_headroom(tmp_path, min_free_gib=22.0)
