"""Wave 6 Stream 2A (w6/w2-unmapped-tar) tests & all 7 mandatory planted negative controls."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tarfile
import warnings
import zipfile

import openpyxl
import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli._runner_common import (
    emit_census_cd_pl_zip_parquets,
    sniff_cvr_zip_vendor_format,
)
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_archives import (
    _emit_vra_sec203_zip_duckdb,
    _process_one_archive,
    _read_dominion_event_meta_from_zip,
    _try_parse_enhancedvoting_zip_enr,
    classify_catalog_row_kind,
    is_archive_row_admissible,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    ALL_FAMILIES,
    LARGE_EXCEL_CVR_SEQUENTIAL_BYTES,
    _effective_silver_route,
    _select_cvr_worker_count,
    run_geojson_family,
    run_sqlite_family,
)
from r2_silver_intake.intake.adapters.archive_unpacker import (
    convert_gis_to_geojson_silver,
    extract_pdf_bundle_archive,
    inspect_and_classify_zip,
    is_gated_oe_sources_tar,
    is_ivotronic_el155_text,
    parse_clarity_detail_txt,
    parse_clarity_detail_xls,
    parse_clarity_summary_json,
    parse_cvr_zip,
    parse_ivotronic_el155_stream,
    tag_openelections_summary_rows,
    unpack_clarity_tar_bundle,
    unpack_el155_tar_bundle,
    unpack_json_zip,
    unpack_openelections_tar_bundle,
    unpack_sqlite_gz_to_frames,
    unpack_tabular_zip,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    aggregate_dominion_json_cvr,
    aggregate_ess_xlsx_cvr,
    strip_windows_image_mask_paths,
)
from r2_silver_intake.intake.adapters.geojson import validate_state_bbox
from r2_silver_intake.intake.adapters.tabular import (
    ACS_20191_SEQ0178_23_HEADERS,
    is_superseded_stata_dta,
    parse_acs_20191_seq0178_csv,
    parse_dotnet_dataset_xml_bytes,
    read_stata_dta_safe,
)
from r2_silver_intake.intake.pii_policy import check_catalog_record_pii_gate
from r2_silver_intake.intake.registry import default_adapter_specs, route_probe_record
from r2_silver_intake.intake.schema_probe import probe_bytes_sample, sniff_magic_format

# ---------------------------------------------------------------------------
# Helpers for building synthetic archives in tmp_path
# ---------------------------------------------------------------------------


def _make_el155_line(
    serial: str,
    bseq: int,
    star: bool,
    rseq: int,
    cand: str,
    contest: str,
) -> str:
    star_s = " *" if star else "  "
    return f"{serial:>7}{bseq:>5}{star_s}{rseq:>5} {cand:<40}{contest}"


def _write_tar_gz(path: Path, members: dict[str, bytes]) -> Path:
    mode = "w:gz" if path.name.endswith(".gz") else "w"
    with tarfile.open(path, mode) as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _write_xlsx_sheets(path: Path, sheets: dict[str, list[list[object]]]) -> Path:
    wb = openpyxl.Workbook()
    first = True
    for sname, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=sname)
        ws.title = sname
        first = False
        for row in rows:
            ws.append(row)
    wb.save(path)
    return path


# ---------------------------------------------------------------------------
# Control 1: EL155 vs EL152 / Write-In / Sum Conservation (SC tar + TX .LST)
# ---------------------------------------------------------------------------


def test_control1_el155_vs_el152_writein_and_conservation(tmp_path: Path) -> None:
    el155_lines = [
        (
            "\x1bE\x1b&l0O  RUN DATE:04/30/12 01:50 PM   "
            "PRECINCT  103 - Atlantic Beach   ELECTION ID: 26TWAB11"
        ),
        "VOTR.    B/I     CANDIDATES RECEIVING A VOTE",
        _make_el155_line("5130262", 15, True, 7, "ALICE SMITH (DEM)", "MAYOR"),
        _make_el155_line("5130262", 15, False, 12, "W/I JANE WRITEIN", "TOWN COUNCIL"),
        _make_el155_line("5130262", 16, True, 7, "BOB JONES (REP)", "MAYOR"),
        "- - - PRECINCT TOTALS - - -",
        "CAND VOTES  MAYOR  ALICE SMITH (DEM) 1  BOB JONES (REP) 1",
        "RUN DATE:04/30/12 01:55 PM   PRECINCT  104 - Bishops Branch   ELECTION ID: 26TWAB11",
        "VOTR.    B/I     CANDIDATES RECEIVING A VOTE",
        _make_el155_line("5130999", 1, True, 7, "ALICE SMITH (DEM)", "MAYOR"),
        # Interleaved EL152 event log lines must produce 0 CVR rows
        "Votronic  PEB#   Type    Date       Time     Event",
        "5130999   12345  SUP     04/30/2012 07:00:01 0001001 OPEN POLLS",
        "5130999   12345  VOT     04/30/2012 07:05:12 0001002 VOTE CAST",
    ]
    el152_only_lines = [
        "RUN DATE:04/30/12 01:50 PM   EVENT LOG",
        "Votronic  PEB#   Type    Date       Time     Event",
        "5130262   44112  SUP     04/30/2012 06:55:00 0001001 OPEN POLLS",
        "5130262   44112  CLOS    04/30/2012 19:00:05 0001999 CLOSE POLLS",
    ]

    assert is_ivotronic_el155_text("\n".join(el155_lines)) is True
    assert is_ivotronic_el155_text("\n".join(el152_only_lines)) is False

    # Pure EL152 emits 0 CVR rows.
    df_el152 = parse_ivotronic_el155_stream(
        el152_only_lines,
        source_r2_key="raw/tier29a_sc_el155_all/sc_el152.txt",
    )
    assert df_el152.empty

    # Mixed EL155 + EL152 emits exact 4 marks, flags W/I, never leaks VOTR. serial.
    df_el155 = parse_ivotronic_el155_stream(
        el155_lines,
        source_r2_key="raw/tier29a_sc_el155_all/sc_test.txt",
        jurisdiction_name="Horry County, SC",
    )
    assert int(df_el155["votes"].sum()) == 4
    assert set(df_el155["precinct_name"]) == {"103 - Atlantic Beach", "104 - Bishops Branch"}
    wi_rows = df_el155[df_el155["is_writein"]]
    assert len(wi_rows) == 1
    assert wi_rows.iloc[0]["selection_name"] == "W/I JANE WRITEIN"
    serialized = df_el155.to_json(orient="records")
    assert "5130262" not in serialized
    assert "5130999" not in serialized

    # SC nested-ZIP tar bundle skips EL152 / EL30 / EL45 / EL68 cleanly.
    nested_zip = _zip_bytes(
        {
            "26TWAB11/EL155": "\n".join(el155_lines).encode("utf-8"),
            "26TWAB11/EL152": "\n".join(el152_only_lines).encode("utf-8"),
            "26TWAB11/EL30": b"SUMMARY REPORT EL30\n",
            "26TWAB11/EL45": b"SUMMARY REPORT EL45\n",
            "26TWAB11/EL68": b"SUMMARY REPORT EL68\n",
        }
    )
    sc_tar = _write_tar_gz(tmp_path / "sc_el155_sample.tar", {"atlantic_beach.zip": nested_zip})
    tar_res = unpack_el155_tar_bundle(
        sc_tar,
        source_r2_key="raw/tier29a_sc_el155_all/sc_el155_sample.tar",
        state_abbr="SC",
    )
    assert int(tar_res["cvr_df"]["votes"].sum()) == 4
    assert tar_res["parsed_marks"] == 4
    skipped_names = {s["member"] for s in tar_res["skipped_members"]}
    assert "atlantic_beach.zip::26TWAB11/EL152" in skipped_names
    assert "atlantic_beach.zip::26TWAB11/EL30" in skipped_names

    # TX .LST ZIP uses the same shared parser via inspect_and_classify_zip + parse_cvr_zip.
    tx_zip = tmp_path / "Hood__HOOD_CO_TX.zip"
    tx_zip.write_bytes(
        _zip_bytes(
            {
                "HOOD_EL155.LST": "\n".join(el155_lines).encode("utf-8"),
                "HOOD_EL152.LST": "\n".join(el152_only_lines).encode("utf-8"),
            }
        )
    )
    info = inspect_and_classify_zip(
        tx_zip, r2_key="raw/votedatabase_cvr_mirror/tx/Hood__HOOD_CO_TX.zip"
    )
    assert info["kind"] == "cvr_zip"
    tx_df = parse_cvr_zip(
        tx_zip,
        source_r2_key="raw/votedatabase_cvr_mirror/tx/Hood__HOOD_CO_TX.zip",
        state_abbr="TX",
        county_or_jurisdiction="Hood",
    )
    assert int(tx_df["votes"].sum()) == 4
    assert set(tx_df["vendor_format"]) == {"ess_ivotronic_el155"}


# ---------------------------------------------------------------------------
# Control 2: PII Fail-Closed — CO TRACER & Read-Only SQLite3
# ---------------------------------------------------------------------------


def test_control2_pii_fail_closed_co_tracer_and_sqlite(tmp_path: Path) -> None:
    # 2a. CO TRACER donor ZIP CSV blocked both at catalog admission AND at column gate.
    tracer_zip = tmp_path / "co_tracer_2024.zip"
    tracer_zip.write_bytes(
        _zip_bytes(
            {
                "2024_ContributionData.csv": (
                    "donor_name,street_address,city,amount\nJane Donor,123 Main St,Denver,250\n"
                ).encode("utf-8")
            }
        )
    )
    adm_ok, adm_reason = is_archive_row_admissible(
        {
            "r2_key": "raw/co_tracer/2024_ContributionData.zip",
            "route": "unmapped",
            "stored_bytes": 1024,
        },
        extra_quarantine={},
        max_bytes=50 * 1024 * 1024,
    )
    assert adm_ok is False
    assert adm_reason == "pii_co_tracer_donor_blocked"

    tab_res = unpack_tabular_zip(
        tracer_zip,
        source_r2_key="raw/campaign_finance/donors_test.zip",
    )
    assert tab_res["tabular_df"].empty
    assert tab_res["pii_blocked_members"] == ["2024_ContributionData.csv"]

    # 2b. Synthetic .sqlite3.gz with 1 tainted PII table + 1 clean RCV table.
    raw_db = tmp_path / "mixed.sqlite3"
    conn = sqlite3.connect(raw_db)
    try:
        conn.execute("CREATE TABLE voters_pii (voter_id TEXT, ssn TEXT, precinct TEXT)")
        conn.execute("INSERT INTO voters_pii VALUES ('V100', '123-45-6789', 'P1')")
        conn.execute("CREATE TABLE rcv_rounds (round_num INTEGER, candidate TEXT, votes INTEGER)")
        conn.execute("INSERT INTO rcv_rounds VALUES (1, 'Alice', 510), (1, 'Bob', 490)")
        conn.commit()
    finally:
        conn.close()

    gz_db = tmp_path / "reports.sqlite3.gz"
    gz_db.write_bytes(gzip.compress(raw_db.read_bytes()))

    sres = unpack_sqlite_gz_to_frames(
        gz_db,
        source_r2_key="raw/ranked_vote/reports.sqlite3.gz",
    )
    assert "voters_pii" not in sres["tables"]
    assert any(b["table"] == "voters_pii" for b in sres["pii_blocked_tables"])
    assert "rcv_rounds" in sres["tables"]
    assert len(sres["tables"]["rcv_rounds"]) == 2
    assert int(sres["tables"]["rcv_rounds"]["votes"].sum()) == 1000

    # Verify registry routing for sqlite preserves all priorities <= 50 untouched.
    low_specs = [s for s in default_adapter_specs() if s.priority <= 50]
    assert [(s.priority, s.route) for s in low_specs] == [
        (10, "skip_control_plane"),
        (20, "skip_already_parquet"),
        (30, "quarantine_mislabel"),
        (40, "quarantine_pii_restricted"),
        (50, "skip_ballot_image_parts"),
    ]
    probe_db = probe_bytes_sample(
        r2_key="raw/ranked_vote/reports.sqlite3.gz",
        data=gz_db.read_bytes(),
        sha256="a" * 64,
    )
    assert probe_db.detected_format == "sqlite"
    assert probe_db.vendor_hint == "sqlite_structured"
    assert probe_db.route == "sqlite"
    assert check_catalog_record_pii_gate({"r2_key": "raw/ranked_vote/reports.sqlite3.gz"})[0]


# ---------------------------------------------------------------------------
# Control 3: XML XXE / DTD Bomb (UTF-8 & UTF-16LE) + Valid <NewDataSet>
# ---------------------------------------------------------------------------


def test_control3_dotnet_dataset_xml_xxe_dtd_blocked_and_valid_parse() -> None:
    xxe_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        "<NewDataSet><Table><Race>&xxe;</Race></Table></NewDataSet>"
    )
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        parse_dotnet_dataset_xml_bytes(
            xxe_xml.encode("utf-8"),
            source_r2_key="raw/ne/evil_utf8.xml",
        )
    # UTF-16LE with BOM
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        parse_dotnet_dataset_xml_bytes(
            xxe_xml.encode("utf-16"),
            source_r2_key="raw/ne/evil_utf16_bom.xml",
        )
    # UTF-16LE WITHOUT BOM
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        parse_dotnet_dataset_xml_bytes(
            xxe_xml.encode("utf-16-le"),
            source_r2_key="raw/ne/evil_utf16_nobom.xml",
        )

    valid_xml = (
        '<?xml version="1.0" standalone="yes"?>'
        "<NewDataSet>"
        "<Table><RaceID>1</RaceID><RaceName>Governor</RaceName></Table>"
        "<Table1><RaceID>1</RaceID><CandidateName>Jane Doe</CandidateName>"
        "<Votes>1234</Votes></Table1>"
        "</NewDataSet>"
    ).encode("utf-8")
    valid_gz = gzip.compress(valid_xml)
    rec = probe_bytes_sample(
        r2_key="raw/ne_totalvote/ne_totalvote_results.xml.gz",
        data=valid_gz,
        sha256="b" * 64,
    )
    assert rec.detected_format == "xml"
    assert rec.vendor_hint == "dotnet_dataset_xml"
    assert rec.route == "tabular"

    df = parse_dotnet_dataset_xml_bytes(
        valid_gz,
        source_r2_key="raw/ne_totalvote/ne_totalvote_results.xml.gz",
    )
    assert len(df) == 2
    assert set(df["xml_table"]) == {"table", "table1"}
    assert "jane doe" in df["candidate_name"].dropna().str.lower().tolist()


# ---------------------------------------------------------------------------
# Control 4: Path Traversal, .zip.gz, Empty Tar, .rds -> "binary", LFH, .dta
# ---------------------------------------------------------------------------


def test_control4_traversal_zip_gz_empty_tar_rds_binary_lfh_and_dta(tmp_path: Path) -> None:
    # 4a. Nested ../evil.csv rejected across zip & tar unpackers.
    evil_zip = tmp_path / "evil.zip"
    evil_zip.write_bytes(_zip_bytes({"../evil.csv": b"county,votes\nAda,10\n"}))
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        unpack_tabular_zip(evil_zip, source_r2_key="raw/test/evil.zip")

    evil_tar = _write_tar_gz(
        tmp_path / "evil_oe.tar.gz",
        {"../evil.csv": b"county,office,candidate,votes\nAda,Mayor,Alice,10\n"},
    )
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        unpack_openelections_tar_bundle(evil_tar, source_r2_key="raw/oe/oe_ms_2025.tar.gz")

    evil_el_tar = _write_tar_gz(tmp_path / "evil_el155.tar", {"../evil.txt": b"x\n"})
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        unpack_el155_tar_bundle(evil_el_tar, source_r2_key="raw/tier29a_sc_el155_all/evil.tar")

    # 4b. Valid .zip.gz unpacks identically to .zip.
    csv_payload = b"county,precinct,votes\nAda,P1,42\nAda,P2,58\n"
    plain_zip = tmp_path / "sample.zip"
    plain_zip.write_bytes(_zip_bytes({"results.csv": csv_payload}))
    zip_gz = tmp_path / "sample.zip.gz"
    zip_gz.write_bytes(gzip.compress(plain_zip.read_bytes()))

    assert (
        inspect_and_classify_zip(zip_gz, r2_key="raw/test/sample.zip.gz")["kind"] == "tabular_zip"
    )
    r_plain = unpack_tabular_zip(plain_zip, source_r2_key="raw/test/sample.zip")["tabular_df"]
    r_gz = unpack_tabular_zip(zip_gz, source_r2_key="raw/test/sample.zip.gz")["tabular_df"]
    assert list(r_plain["votes"]) == list(r_gz["votes"]) == ["42", "58"]

    # 4c. Empty / invalid_empty_payload SC tar skips cleanly.
    empty_tar = tmp_path / "invalid_empty_payload.tar"
    empty_tar.write_bytes(b"")
    empty_res = unpack_el155_tar_bundle(
        empty_tar, source_r2_key="raw/tier29a_sc_el155_all/empty.tar"
    )
    assert empty_res["cvr_df"].empty
    assert empty_res["status_reason"] == "invalid_empty_payload"

    # 4d. Planted .rds / .rda binary headers probe as "binary", NEVER "tsv".
    # Craft an RDS payload with lots of ASCII tabs so NUL ratio < 0.005 (triggers old tsv bug!).
    rds_raw = b"X\n\x00\x00\x00\x02" + (b"colA\tcolB\tcolC\n" * 400)
    rds_gz = gzip.compress(rds_raw)
    assert sniff_magic_format(rds_gz, "raw/imai_wru_v4/wru-data-last_c.rds") == "binary"
    assert sniff_magic_format(rds_raw, "raw/unknown/no_ext_rds") == "binary"
    rds_probe = probe_bytes_sample(
        r2_key="raw/imai_wru_v4/wru-data-last_c.rds",
        data=rds_gz,
        sha256="c" * 64,
    )
    assert rds_probe.detected_format == "binary"
    assert rds_probe.detected_format != "tsv"
    assert sniff_magic_format(b"BZh91AY&SYfake", "raw/misc/oc_colclasses.rda") == "binary"

    # 4e. Bounded Local File Header (PK\x03\x04) preview on truncated 64 KiB ZIP prefix.
    full_zip = _zip_bytes({"precincts/state_results.csv": b"a,b\n" + b"1,2\n" * 500})
    truncated_zip = full_zip[:-64]  # Strip Central Directory to force zipfile.BadZipFile
    trunc_probe = probe_bytes_sample(
        r2_key="raw/test/large_archive.zip",
        data=truncated_zip,
        sha256="d" * 64,
    )
    assert trunc_probe.detected_format == "zip"
    assert trunc_probe.sample_preview.startswith("zip_prefix_only(1+):")
    assert "precincts/state_results.csv" in trunc_probe.sample_preview

    # 4f. Stata .dta detection (<stata_dta> XML tag AND legacy 0x73 binary header) + safe reader.
    assert sniff_magic_format(b"<stata_dta><header><release>118", "raw/x/a.dta") == "stata_dta"
    assert (
        sniff_magic_format(b"\x73\x02\x01\x00" + b"\x00" * 32, "raw/2016_seo/PEV11601_Pub.dta")
        == "stata_dta"
    )
    assert is_superseded_stata_dta("raw/hall_vbm/analysis.dta") is True
    assert read_stata_dta_safe(
        b"<stata_dta>ignored", source_r2_key="raw/hall_vbm/analysis.dta"
    ).empty

    dta_path = tmp_path / "2016_seo_PEV11601_Pub.dta"
    pd.DataFrame({"state_code": ["01", "02"], "turnout_pct": [62.5, 68.0]}).to_stata(
        dta_path, write_index=False, version=118
    )
    dta_df = read_stata_dta_safe(dta_path, source_r2_key="raw/2016_seo/2016_seo_PEV11601_Pub.dta")
    assert len(dta_df) == 2
    assert set(dta_df["state_code"]) == {"01", "02"}

    # Preserve 1C-b .png/.jpg/.tex non-tabular skip behavior.
    assert sniff_magic_format(b"\\documentclass{article}\n", "raw/paper/notes.tex") == "text_doc"
    assert sniff_magic_format(b"\x89PNG\r\n\x1a\nxxxx", "raw/img/chart.png") == "png"
    assert sniff_magic_format(b"\xff\xd8\xff\xe0xxxx", "raw/img/photo.jpg") == "jpeg"


# ---------------------------------------------------------------------------
# Control 5: CVR .xlsx (Adams, Jackson, Milwaukee) & OpenElections Summary Guard
# ---------------------------------------------------------------------------


def test_control5_cvr_xlsx_cohorts_and_openelections_summary_guard(tmp_path: Path) -> None:
    # 5a. Adams CO 2-sheet Dominion workbook: 'ballots redacted for privacy' skipped.
    adams_xlsx = _write_xlsx_sheets(
        tmp_path / "adams_2024g_cvr_redacted.xlsx",
        {
            "Adams CVR_redacted": [
                ["2024 Adams County Primary", "5.17.17.1", "", "", "", "", "", "", ""],
                ["", "", "", "", "", "", "", "Governor (Vote For=1)", "Governor (Vote For=1)"],
                ["", "", "", "", "", "", "", "Alice", "Bob"],
                [
                    "CvrNumber",
                    "TabulatorNum",
                    "BatchId",
                    "RecordId",
                    "ImprintedId",
                    "PrecinctPortion",
                    "BallotType",
                    "DEM",
                    "REP",
                ],
                ["1", "101", "1", "1", "101-1-1", "Pct 10", "Mail", "1", "0"],
                ["2", "101", "1", "2", "101-1-2", "Pct 10", "Mail", "0", "1"],
            ],
            "ballots redacted for privacy": [
                [
                    "CvrNumber",
                    "TabulatorNum",
                    "BatchId",
                    "RecordId",
                    "ImprintedId",
                    "PrecinctPortion",
                    "BallotType",
                ],
                ["999", "107", "3", "17", "107-3-17", "Pct 99", "Mail"],
            ],
        },
    )
    adams_df = aggregate_ess_xlsx_cvr(
        adams_xlsx, source_r2_key="raw/co/adams_2024g_cvr_redacted.xlsx"
    )
    assert int(adams_df["votes"].sum()) == 2
    assert "Pct 99" not in set(adams_df["precinct_name"])

    # 5b. FL Jackson 'Marked Sheet' lacking Precinct/Ballot Style emits precinct_name="".
    jackson_xlsx = _write_xlsx_sheets(
        tmp_path / "primary_redacted_CAST_VOTE_RECORD_PRIMARY_redacted.xlsx",
        {
            "Marked Sheet": [
                ["Cast Vote Record", "US Senator (Vote For 1)", "Sheriff (Vote For 1)"],
                ["41", "Alice", "undervote"],
                ["42", "Bob", "Carol"],
            ]
        },
    )
    jackson_df = aggregate_ess_xlsx_cvr(
        jackson_xlsx,
        source_r2_key="raw/fl/primary_redacted_CAST_VOTE_RECORD_PRIMARY_redacted.xlsx",
    )
    assert not jackson_df.empty
    assert int(jackson_df["votes"].sum()) == 4
    assert set(jackson_df["precinct_name"]) == {""}

    # 5c. Milwaukee 'Marked Sheet' trailing blank '' column ignored.
    milwaukee_xlsx = _write_xlsx_sheets(
        tmp_path / "2-18-25-Spring-Primary-Cast-Vote-Record.xlsx",
        {
            "Marked Sheet": [
                [
                    "Cast Vote Record",
                    "Precinct",
                    "Ballot Style",
                    "State Superintendent (Vote For 1)",
                    "",
                ],
                ["1", "Ward 12", "Style A", "Jill Underly", ""],
                ["2", "Ward 12", "Style A", "Jeff Wright", ""],
            ]
        },
    )
    mke_df = aggregate_ess_xlsx_cvr(
        milwaukee_xlsx,
        source_r2_key="raw/wi/2-18-25-Spring-Primary-Cast-Vote-Record.xlsx",
    )
    assert int(mke_df["votes"].sum()) == 2
    assert set(mke_df["contest_name"]) == {"State Superintendent (Vote For 1)"}

    # 5d. Registry routes new CVR tokens to cvr_canonical while keeping SOVC/summary in excel!
    for cvr_k in (
        "raw/co/adams_2024g_cvr_redacted.xlsx",
        "raw/fl/primary_CAST_VOTE_RECORD_redacted.xlsx",
        "raw/wi/2-18-25-Cast-Vote-Record.xlsx",
        "raw/xx/county_castvoterecord_2024.xlsx",
    ):
        assert route_probe_record({"r2_key": cvr_k, "detected_format": "xlsx"}) == "cvr_canonical"
    for non_cvr_k in (
        "raw/ca/county_2024_sovc.xlsx",
        "raw/ca/cast_vote_record_summary.xlsx",
        "raw/ca/statement_of_votes_cast.xlsx",
    ):
        assert route_probe_record({"r2_key": non_cvr_k, "detected_format": "xlsx"}) == "excel"

    # 5e. OpenElections compact CSV tar skips .md, tags summary rows, and gates oe_sources_*.
    oe_csv = (
        "county,precinct,office,district,party,candidate,votes\n"
        "Hinds,P1,Governor,,DEM,Alice,120\n"
        "Hinds,P1,Governor,,REP,Bob,80\n"
        "Hinds,P1,Ballots Cast,,,Ballots Cast,210\n"
        "Hinds,P1,Registered Voters,,,Registered Voters,300\n"
        "Hinds,P1,Governor,,,Over Votes,3\n"
        "Hinds,P1,Governor,,,Under Votes,7\n"
    ).encode("utf-8")
    oe_tar = _write_tar_gz(
        tmp_path / "oe_ms_2025.tar.gz",
        {
            "README.md": b"# Mississippi OpenElections\n",
            "20251104__ms__general__hinds__precinct.csv": oe_csv,
        },
    )
    oe_res = unpack_openelections_tar_bundle(oe_tar, source_r2_key="raw/oe/oe_ms_2025.tar.gz")
    oe_df = oe_res["tabular_df"]
    assert oe_res["members_ingested"] == 1
    assert any(s["member"] == "README.md" for s in oe_res["skipped_members"])
    assert int(oe_df["is_summary_row"].sum()) == 4
    cand_df = oe_df[~oe_df["is_summary_row"]]
    assert sum(int(v) for v in cand_df["votes"]) == 200
    assert is_gated_oe_sources_tar("raw/oe/oe_sources_2024_mega.tar.gz") is True
    with pytest.raises(ValueError, match="oe_sources_mega_tar_gated"):
        unpack_openelections_tar_bundle(oe_tar, source_r2_key="raw/oe/oe_sources_2024_mega.tar.gz")

    # Direct helper check
    tagged = tag_openelections_summary_rows(
        pd.DataFrame({"office": ["Mayor", "Ballots Cast"], "candidate": ["Alice", ""]})
    )
    assert tagged["is_summary_row"].tolist() == [False, True]


# ---------------------------------------------------------------------------
# Control 6: KML WGS84, Shapefile ZIP (DuckDB Spatial), Dominion ImageMask Strip
# ---------------------------------------------------------------------------


def test_control6_kml_wgs84_shapefile_and_dominion_imagemask_strip(tmp_path: Path) -> None:
    # 6a. KML (.kml.gz) probes as kml -> routes to geojson -> parses valid WGS84 Points in NM.
    kml_bytes = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2">'
        "<Document><name>Santa Fe Drop Boxes</name>"
        "<Placemark><name>Courthouse Box</name>"
        "<Point><coordinates>-105.9378,35.6870,0</coordinates></Point>"
        "</Placemark>"
        "<Placemark><name>Library Box</name>"
        "<Point><coordinates>-105.9501,35.6655,0</coordinates></Point>"
        "</Placemark>"
        "</Document></kml>"
    ).encode("utf-8")
    kml_gz = tmp_path / "nm_santafe_drop_boxes.kml.gz"
    kml_gz.write_bytes(gzip.compress(kml_bytes))

    kml_probe = probe_bytes_sample(
        r2_key="raw/drop_boxes/nm_santafe_drop_boxes.kml.gz",
        data=kml_gz.read_bytes(),
        sha256="e" * 64,
    )
    assert kml_probe.detected_format == "kml"
    assert kml_probe.vendor_hint == "kml"
    assert kml_probe.route == "geojson"

    gis_df = convert_gis_to_geojson_silver(
        kml_gz,
        source_r2_key="raw/drop_boxes/nm_santafe_drop_boxes.kml.gz",
    )
    assert len(gis_df) == 2
    assert bool(gis_df["coords_valid"].all())
    bb = validate_state_bbox(gis_df, state_abbr="NM")
    assert bb["valid"] is True
    assert bb["in_us_ratio"] == 1.0

    # 6b. Shapefile ZIP (generated with DuckDB Spatial — zero shapely) routes & converts cleanly.
    shp_dir = tmp_path / "mt_shp"
    shp_dir.mkdir()
    shp_file = shp_dir / "precincts.shp"
    sql = (
        "INSTALL spatial; LOAD spatial; SET geometry_always_xy = true; "
        f"COPY (SELECT 'MT-01' AS pct_id, ST_GeomFromText('POINT(-112.0245 46.5891)') AS geom) "
        f"TO '{shp_file.as_posix()}' WITH (FORMAT GDAL, DRIVER 'ESRI Shapefile', SRS 'EPSG:4326');"
    )
    proc = subprocess.run(["duckdb", "-c", sql], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    shp_zip = tmp_path / "mt_msl_MontanaVotingPrecincts_shp.zip"
    shp_zip.write_bytes(
        _zip_bytes({p.name: p.read_bytes() for p in shp_dir.iterdir() if p.is_file()})
    )
    assert (
        inspect_and_classify_zip(
            shp_zip, r2_key="raw/mt_msl/mt_msl_MontanaVotingPrecincts_shp.zip"
        )["kind"]
        == "shapefile_zip"
    )
    mt_df = convert_gis_to_geojson_silver(
        shp_zip, source_r2_key="raw/mt_msl/mt_msl_MontanaVotingPrecincts_shp.zip"
    )
    assert len(mt_df) == 1
    assert bool(mt_df["coords_valid"].all())
    assert validate_state_bbox(mt_df, state_abbr="MT")["in_us_ratio"] == 1.0

    # 6c. Dominion JSON CVR with C:\NAS\... ImageMask strips all Windows host paths cleanly.
    dom_payload = {
        "Version": "5.10.1",
        "ElectionId": "2024G",
        "Sessions": [
            {
                "TabulatorId": 1,
                "BatchId": 1,
                "RecordId": 1,
                "CountingGroupId": "Mail",
                "ImageMask": r"C:\NAS\San Francisco\2024\00001_00001.tif",
                "Original": {
                    "PrecinctPortionId": r"Pct 1 C:\NAS\leak.tif",
                    "Cards": [
                        {
                            "Id": 1,
                            "ImageMask": r"D:\NAS\ElectionImages\card1.tif",
                            "Contests": [
                                {
                                    "Id": "Mayor",
                                    "Marks": [
                                        {
                                            "CandidateId": "Alice",
                                            "IsVote": True,
                                            "ImageMask": r"C:\NAS\mark.tif",
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                },
            }
        ],
    }
    dom_df = aggregate_dominion_json_cvr(
        dom_payload,
        source_r2_key="raw/sf/sf_cvr_export_final.zip.gz",
    )
    assert int(dom_df["votes"].sum()) == 1
    dom_serialized = dom_df.to_json(orient="records")
    assert "C:\\NAS" not in dom_serialized
    assert "D:\\NAS" not in dom_serialized
    assert "ImageMask" not in dom_serialized

    # Also verify unpack_json_zip strips ImageMask & Windows NAS paths from JSON dicts.
    jzip = tmp_path / "dom_meta.zip.gz"
    jzip.write_bytes(
        gzip.compress(
            _zip_bytes(
                {
                    "meta.json": json.dumps(
                        {
                            "election": "2024G",
                            "ImageMask": r"C:\NAS\secret\img.tif",
                            "note": r"clean C:\NAS\path\file.tif ok",
                        }
                    ).encode("utf-8")
                }
            )
        )
    )
    jres = unpack_json_zip(jzip, source_r2_key="raw/sf/dom_meta.zip.gz")
    j_str = jres["tabular_df"].to_json(orient="records")
    assert "C:\\NAS" not in j_str
    assert "ImageMask" not in j_str


# ---------------------------------------------------------------------------
# Control 7: Repo Leak Hygiene + Remaining W2A Unit Coverage
# ---------------------------------------------------------------------------


def test_control7_repo_leak_hygiene() -> None:
    pkg_root = Path(__file__).resolve().parents[1]
    targets = [
        pkg_root / "r2_silver_intake" / "intake" / "registry.py",
        pkg_root / "r2_silver_intake" / "intake" / "schema_probe.py",
        pkg_root / "r2_silver_intake" / "intake" / "adapters" / "archive_unpacker.py",
        pkg_root / "r2_silver_intake" / "intake" / "adapters" / "tabular.py",
        pkg_root / "r2_silver_intake" / "intake" / "adapters" / "cvr_canonical.py",
        pkg_root / "r2_silver_intake" / "io_utils.py",
        pkg_root / "r2_silver_intake" / "cli" / "_runner_common.py",
        pkg_root / "r2_silver_intake" / "cli" / "normalize_r2_archives.py",
        pkg_root / "r2_silver_intake" / "cli" / "normalize_r2_silver.py",
        Path(__file__).resolve(),
    ]
    for p in targets:
        assert p.is_file(), f"Missing target file {p.name}"
        assert_no_private_leaks(p.read_text(encoding="utf-8"), p.name)


def test_clarity_tar_bundle_dedup_detail_txt_and_spreadsheetml_xls(tmp_path: Path) -> None:
    detail_txt = (
        "President of the United States\n"
        f"{'':<30}{'Alice (DEM)':<45}{'Bob (REP)':<45}{'Zero Cand (IND)':<30}\n"
        f"{'Precinct':<30}{'Election Day':<15}{'Absentee':<15}{'Choice Total':<15}"
        f"{'Election Day':<15}{'Absentee':<15}{'Choice Total':<15}{'Choice Total':<15}\n"
        f"{'Precinct 01':<30}{'100':<15}{'50':<15}{'150':<15}"
        f"{'80':<15}{'20':<15}{'100':<15}{'0':<15}\n"
        f"{'Totals:':<30}{'100':<15}{'50':<15}{'150':<15}"
        f"{'80':<15}{'20':<15}{'100':<15}{'0':<15}\n"
    )

    spreadsheetml_str = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<?mso-application progid="Excel.Sheet"?>'
        '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" '
        'xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">'
        '<Worksheet ss:Name="1"><Table>'
        '<Row><Cell><Data ss:Type="String">Governor</Data></Cell></Row>'
        '<Row><Cell ss:Index="2"><Data ss:Type="String">Alice (DEM)</Data></Cell>'
        '<Cell ss:Index="4"><Data ss:Type="String">Bob (REP)</Data></Cell>'
        '<Cell ss:Index="6"><Data ss:Type="String">Zero Cand (IND)</Data></Cell></Row>'
        '<Row><Cell><Data ss:Type="String">County</Data></Cell>'
        '<Cell><Data ss:Type="String">Election Day</Data></Cell>'
        '<Cell><Data ss:Type="String">Total</Data></Cell>'
        '<Cell><Data ss:Type="String">Election Day</Data></Cell>'
        '<Cell><Data ss:Type="String">Total</Data></Cell>'
        '<Cell><Data ss:Type="String">Total</Data></Cell></Row>'
        '<Row><Cell><Data ss:Type="String">Cole</Data></Cell>'
        '<Cell><Data ss:Type="Number">75</Data></Cell>'
        '<Cell><Data ss:Type="Number">75</Data></Cell>'
        '<Cell><Data ss:Type="Number">25</Data></Cell>'
        '<Cell><Data ss:Type="Number">25</Data></Cell>'
        '<Cell><Data ss:Type="Number">0</Data></Cell></Row>'
        '<Row><Cell><Data ss:Type="String">Total:</Data></Cell>'
        '<Cell><Data ss:Type="Number">75</Data></Cell>'
        '<Cell><Data ss:Type="Number">75</Data></Cell>'
        '<Cell><Data ss:Type="Number">25</Data></Cell>'
        '<Cell><Data ss:Type="Number">25</Data></Cell>'
        '<Cell><Data ss:Type="Number">0</Data></Cell></Row>'
        "</Table></Worksheet></Workbook>"
    )
    spreadsheetml = spreadsheetml_str.encode("utf-8")

    detail_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<ElectionResult>"
        "<ElectionName>2024 General</ElectionName>"
        "<ElectionDate>2024-11-05</ElectionDate>"
        "<Region>Missouri</Region>"
        '<Contest key="1" text="Attorney General" voteFor="1" '
        'precinctsParticipating="10" precinctsReported="10">'
        '<Choice key="10" text="Dana" party="DEM" totalVotes="120">'
        '<VoteType name="Election Day" votes="120"/>'
        "</Choice>"
        '<Choice key="11" text="Evan" party="REP" totalVotes="0">'
        '<VoteType name="Election Day" votes="0"/>'
        "</Choice>"
        "</Contest>"
        "</ElectionResult>"
    ).encode("utf-8")

    summary_json = json.dumps(
        [
            {
                "C": "State Treasurer",
                "CH": ["Carol (DEM)", "Zero Summary (IND)"],
                "V": [300, 0],
                "P": ["DEM", "IND"],
                "PR": 12,
                "TP": 15,
            }
        ]
    ).encode("utf-8")

    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always", FutureWarning)
        txt_df = parse_clarity_detail_txt(
            detail_txt, source_r2_key="raw/clarity/mo/detail.txt", state_abbr="MO"
        )
        xls_df = parse_clarity_detail_xls(
            _zip_bytes({"detail.xls": spreadsheetml}),
            source_r2_key="raw/clarity/mo/detailxls.zip",
            state_abbr="MO",
        )
        # UTF-16LE SpreadsheetML XML parses cleanly (P0-3c)
        utf16_xls = spreadsheetml_str.replace('encoding="utf-8"', 'encoding="utf-16"').encode(
            "utf-16"
        )
        xls_u16_df = parse_clarity_detail_xls(
            _zip_bytes({"detail.xls": utf16_xls}),
            source_r2_key="raw/clarity/mo/detailxls_u16.zip",
            state_abbr="MO",
        )
        sum_df = parse_clarity_summary_json(
            summary_json, source_r2_key="raw/clarity/mo/_summary.json", state_abbr="MO"
        )

        # Clarity tar bundle deduplicates per <eid>: detailxml > detailtxt > detailxls > summary
        clarity_tar = _write_tar_gz(
            tmp_path / "clarity_mo_2024_bundle.tar.gz",
            {
                "1000/detailxml.zip": _zip_bytes({"detail.xml": detail_xml}),
                "1000/detailtxt.zip": _zip_bytes({"detail.txt": detail_txt.encode("utf-8")}),
                "1001/current_ver.txt": b"42",
                "1001/manifest.json": b"{}",
                "1001/detailtxt.zip": _zip_bytes({"detail.txt": detail_txt.encode("utf-8")}),
                "1001/detailxls.zip": _zip_bytes({"detail.xls": spreadsheetml}),
                "1002/_summary.json": summary_json,
            },
        )
        cres = unpack_clarity_tar_bundle(
            clarity_tar,
            source_r2_key="raw/tier11_highroi_clarity/clarity_mo_2024_bundle.tar.gz",
            state_abbr="MO",
            election_date="2024-11-05",
        )

    assert len(caught_warnings) == 0, [str(w.message) for w in caught_warnings]

    # P0-2 assertions on detail_txt: exact choice_name, 0-vote preserved, Precinct grain.
    assert int(txt_df["votes"].sum()) == 250
    assert set(txt_df["choice_name"]) == {"Alice", "Bob", "Zero Cand"}
    assert "(unspecified choice)" not in set(txt_df["choice_name"])
    assert set(txt_df["vote_type"]) == {"election_day", "absentee_mail", "total"}
    assert set(txt_df["jurisdiction_level"]) == {"precinct"}
    assert set(txt_df["precinct_name"]) == {"Precinct 01"}
    assert int(txt_df.loc[txt_df["choice_name"] == "Zero Cand", "votes"].sum()) == 0
    assert bool((~txt_df["is_summary"]).all())

    # P0-2 assertions on detail_xls (UTF-8 & UTF-16LE): exact choice_name, 0-vote preserved, county.
    for xdf in (xls_df, xls_u16_df):
        assert int(xdf["votes"].sum()) == 100
        assert set(xdf["choice_name"]) == {"Alice", "Bob", "Zero Cand"}
        assert set(xdf["jurisdiction_level"]) == {"county"}
        assert set(xdf["jurisdiction_name"]) == {"Cole"}
        assert int(xdf.loc[xdf["choice_name"] == "Zero Cand", "votes"].sum()) == 0

    # P0-2 summary_json: statewide, is_summary=True, PR/TP populated, 0-vote preserved.
    assert set(sum_df["choice_name"]) == {"Carol", "Zero Summary"}
    assert set(sum_df["jurisdiction_level"]) == {"statewide"}
    assert bool(sum_df["is_summary"].all())
    assert int(sum_df["precincts_reported"].iloc[0]) == 12
    assert int(sum_df["precincts_participating"].iloc[0]) == 15

    # Dict-style Choices summary JSON with Votes=0 and PR=0 also preserves 0-vote rows & PR=0.
    dict_sum_bytes = json.dumps(
        {
            "Contests": [
                {
                    "Name": "Treasurer",
                    "PR": 0,
                    "TP": 15,
                    "Choices": [
                        {"Name": "Dana (DEM)", "Votes": 42},
                        {"Name": "Zero Dict (REP)", "Votes": 0},
                    ],
                }
            ]
        }
    ).encode("utf-8")
    dict_sum_df = parse_clarity_summary_json(
        dict_sum_bytes, source_r2_key="raw/clarity/mo/dict_summary.json", state_abbr="MO"
    )
    assert set(dict_sum_df["choice_name"]) == {"Dana", "Zero Dict"}
    assert int(dict_sum_df.loc[dict_sum_df["choice_name"] == "Zero Dict", "votes"].sum()) == 0
    assert int(dict_sum_df["precincts_reported"].iloc[0]) == 0
    assert int(dict_sum_df["precincts_participating"].iloc[0]) == 15

    # Bundle dedup: 1000 uses detailxml (120), 1001 uses detailtxt (250), 1002 uses summary (300).
    assert cres["elections_ingested"] == 3
    assert int(cres["enr_df"]["votes"].sum()) == 670
    assert "(unspecified choice)" not in set(cres["enr_df"]["choice_name"])
    assert any("1000/detailtxt.zip" in s["member"] for s in cres["skipped_members"])
    assert any("1001/detailxls.zip" in s["member"] for s in cres["skipped_members"])


def test_p0_3_xml_dtd_xxe_blocked_for_kml_detailxml_and_utf16_spreadsheetml(
    tmp_path: Path,
) -> None:
    # (a) .kml.gz DTD entity bomb blocked BEFORE DuckDB Spatial / GDAL expat runs.
    kml_bomb = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<!DOCTYPE kml [<!ENTITY bomb "AAAA">]>'
        '<kml xmlns="http://www.opengis.net/kml/2.2">'
        "<Document><Placemark><name>&bomb;</name>"
        "<Point><coordinates>-105.93,35.68,0</coordinates></Point>"
        "</Placemark></Document></kml>"
    ).encode("utf-8")
    kml_gz = tmp_path / "bomb.kml.gz"
    kml_gz.write_bytes(gzip.compress(kml_bomb))
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        convert_gis_to_geojson_silver(kml_gz, source_r2_key="raw/nm/bomb.kml.gz")

    # (b) detailxml.zip DTD entity bomb inside Clarity tar fails closed.
    clarity_xml_bomb = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<!DOCTYPE ElectionResult [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        "<ElectionResult><ElectionName>&xxe;</ElectionName></ElectionResult>"
    ).encode("utf-8")
    bomb_tar = _write_tar_gz(
        tmp_path / "clarity_bomb.tar.gz",
        {"2001/detailxml.zip": _zip_bytes({"detail.xml": clarity_xml_bomb})},
    )
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        unpack_clarity_tar_bundle(
            bomb_tar,
            source_r2_key="raw/tier11_highroi_clarity/clarity_bomb.tar.gz",
            state_abbr="MO",
        )

    # (c) UTF-16LE DTD bomb masquerading as detail.xls fails closed.
    xls_u16_bomb = (
        '<?xml version="1.0" encoding="utf-16"?>'
        '<!DOCTYPE Workbook [<!ENTITY xxe "bad">]>'
        '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"/>'
    ).encode("utf-16")
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        parse_clarity_detail_xls(
            _zip_bytes({"detail.xls": xls_u16_bomb}),
            source_r2_key="raw/clarity/mo/u16_bomb.zip",
            state_abbr="MO",
        )


def test_p0_1_and_p1_4_run_sqlite_family_e2e_audit_only_stale_slug_and_ssn_cvr(
    tmp_path: Path,
) -> None:
    raw_db = tmp_path / "full_test.sqlite3"
    conn = sqlite3.connect(raw_db)
    try:
        # Two clean tables sharing identical 24-char prefix (collision test!)
        conn.execute(
            "CREATE TABLE rcv_election_results_2024_round_a "
            "(round_num INTEGER, cand TEXT, v INTEGER)"
        )
        conn.execute("INSERT INTO rcv_election_results_2024_round_a VALUES (1, 'Alice', 500)")
        conn.execute(
            "CREATE TABLE rcv_election_results_2024_round_b "
            "(round_num INTEGER, cand TEXT, v INTEGER)"
        )
        conn.execute(
            "INSERT INTO rcv_election_results_2024_round_b "
            "VALUES (2, 'Alice', 600), (2, 'Bob', 400)"
        )
        # PII column table (blocked by pii_policy)
        conn.execute("CREATE TABLE voters_pii (voter_id TEXT, ssn TEXT, precinct TEXT)")
        conn.execute("INSERT INTO voters_pii VALUES ('V1', '000-00-0000', 'P1')")
        # Benign column names containing SSN values (P1-4 SSN value scan!)
        conn.execute("CREATE TABLE notes_with_ssn (note_id INTEGER, memo TEXT)")
        conn.execute("INSERT INTO notes_with_ssn VALUES (1, 'ref 123-45-6789')")
        # Ballot-level CVR table (P1-4 CVR block!)
        conn.execute(
            "CREATE TABLE raw_ballots "
            "(cast_vote_record TEXT, ballot_style TEXT, precinct TEXT, president TEXT)"
        )
        conn.execute("INSERT INTO raw_ballots VALUES ('1', 'S1', 'P1', 'Alice')")
        conn.commit()
    finally:
        conn.close()

    gz_bytes = gzip.compress(raw_db.read_bytes())
    db_sha = hashlib.sha256(gz_bytes).hexdigest()
    rk = "raw/ranked_vote/reports.sqlite3.gz"

    class _MockR2:
        def __init__(self, payloads: dict[str, bytes]) -> None:
            self.payloads = payloads
            self.downloads = 0

        def download_to_file(self, key: str, dest: Path) -> None:
            self.downloads += 1
            dest.write_bytes(self.payloads[key])

    client = _MockR2({rk: gz_bytes})
    stage_dir = tmp_path / "stage_sqlite"
    stage_dir.mkdir()
    row = {
        "r2_key": rk,
        "sha256": db_sha,
        "stored_bytes": len(gz_bytes),
        "source_group": "ranked_vote",
        "route": "sqlite",
        "detected_format": "sqlite",
        "vendor_hint": "sqlite_structured",
        "license_class": "public_domain_state",
    }

    rep1 = run_sqlite_family(
        [row],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=False,
    )
    assert rep1["processed_files"] == 1
    assert rep1["pii_blocked_tables"] == 2
    assert len(rep1["artifacts"]) == 2
    emitted_keys = {a["silver_r2_key"] for a in rep1["artifacts"]}
    assert len(emitted_keys) == 2  # Distinct slugs despite shared 24-char prefix!
    assert client.downloads == 1

    # Blind audit passes cleanly on staged SQLite Silver outputs.
    audit_rep = audit_silver_directory(stage_dir)
    assert audit_rep["p0_failures"] == []
    assert audit_rep["p1_warnings"] == []

    # Second run with only_stale=True reuses fresh Parquets without re-downloading.
    rep2 = run_sqlite_family(
        [row],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=True,
    )
    assert rep2["processed_files"] == 1
    assert rep2["resumed_files"] == 1
    assert len(rep2["artifacts"]) == 2
    assert client.downloads == 1


def test_p1_1_zip_gz_end_to_end_json_cvr_pdf_and_census(tmp_path: Path) -> None:
    class _MockR2:
        def __init__(self, payloads: dict[str, bytes]) -> None:
            self.payloads = payloads

        def download_to_file(self, key: str, dest: Path) -> None:
            dest.write_bytes(self.payloads[key])

    # 1. Dominion CVR .zip.gz with ElectionEventManifest.json populates election year &
    #    jurisdiction (even when R2 key has no year) and strips ImageMask paths.
    dom_ev_manifest = json.dumps(
        {
            "List": [
                {
                    "Description": "San Francisco Municipal 2025",
                    "Jurisdiction": "San Francisco County, California",
                    "ElectionDate": "2025-09-16",
                }
            ]
        }
    ).encode("utf-8")
    dom_cvr = json.dumps(
        {
            "Version": "5.10.1",
            "Sessions": [
                {
                    "CountingGroupId": "Mail",
                    "ImageMask": r"D:\NAS\San Francisco\2025\0001.tif",
                    "Original": {
                        "PrecinctPortionId": "Pct 10",
                        "Cards": [
                            {
                                "Contests": [
                                    {
                                        "Id": "Mayor",
                                        "Marks": [{"CandidateId": "Alice", "IsVote": True}],
                                    }
                                ]
                            }
                        ],
                    },
                }
            ],
        }
    ).encode("utf-8")
    cvr_zip_gz = gzip.compress(
        _zip_bytes({"ElectionEventManifest.json": dom_ev_manifest, "CvrExport_0.json": dom_cvr})
    )

    # 2. EnhancedVoting json_zip inside .zip.gz -> emits ENR Parquet!
    ev_json = json.dumps(
        {
            "election": {"name": "2024 General", "electionDate": "2024-11-05"},
            "results": {
                "ballotItems": [
                    {
                        "id": "C1",
                        "name": "Governor",
                        "ballotOptions": [
                            {
                                "id": "O1",
                                "name": "Alice",
                                "voteCount": 120,
                                "groupResults": [{"groupName": "Election Day", "voteCount": 120}],
                            }
                        ],
                    }
                ]
            },
        }
    ).encode("utf-8")
    ev_zip_gz = gzip.compress(_zip_bytes({"export.json": ev_json}))

    # 3. Census CD/PL .zip.gz -> streams via DuckDB!
    geo_fields = ["PLST", "AK", "040", "00", "00", "", "", "0000001"] + [""] * 89
    census_zip_gz = gzip.compress(
        _zip_bytes({"akgeo2020.pl": ("|".join(geo_fields) + "\n").encode()})
    )

    # Direct standalone .zip.gz helper checks (before _process_one_archive unwraps).
    direct_cvr_path = tmp_path / "direct_dom_cvr.zip.gz"
    direct_cvr_path.write_bytes(cvr_zip_gz)
    assert _read_dominion_event_meta_from_zip(direct_cvr_path) == (
        "2025",
        "San Francisco County, California",
    )
    assert sniff_cvr_zip_vendor_format(direct_cvr_path) == "dominion_json_cvr"
    assert sniff_cvr_zip_vendor_format(cvr_zip_gz) == "dominion_json_cvr"

    direct_ev_path = tmp_path / "direct_ev.zip.gz"
    direct_ev_path.write_bytes(ev_zip_gz)
    direct_ev_df = _try_parse_enhancedvoting_zip_enr(
        direct_ev_path,
        source_r2_key="raw/ga/direct_ev.zip.gz",
        source_sha256="b" * 64,
        source_trust="official_or_primary",
    )
    assert direct_ev_df is not None and int(direct_ev_df["votes"].sum()) == 120

    direct_census_path = tmp_path / "direct_ak2020.pl.zip.gz"
    direct_census_path.write_bytes(census_zip_gz)
    direct_cen_out = tmp_path / "direct_census_out" / "tabular"
    direct_segs, _ = emit_census_cd_pl_zip_parquets(
        direct_census_path,
        out_dir=direct_cen_out,
        file_prefix="direct_ak",
        silver_dir_prefix="silver/v1/tabular",
        source_r2_key="raw/census/ak2020.pl.zip.gz",
        source_sha256="c" * 64,
        source_urls=["r2://test-bucket/raw/census/ak2020.pl.zip.gz"],
        raw_sha256={"raw/census/ak2020.pl.zip.gz": "c" * 64},
    )
    assert len(direct_segs) == 1

    # 4. Minimal valid text PDF inside .zip.gz -> extract_pdf_bundle_archive handles .zip.gz!
    minimal_pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length 44 >> stream\n"
        b"BT /F1 12 Tf 72 720 Td (Hello Election) Tj ET\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n0\n%%EOF\n"
    )
    pdf_zip_gz_path = tmp_path / "recap_pdfs.zip.gz"
    pdf_zip_gz_path.write_bytes(gzip.compress(_zip_bytes({"report.pdf": minimal_pdf})))
    pdf_out = extract_pdf_bundle_archive(
        pdf_zip_gz_path,
        source_r2_key="raw/test/recap_pdfs.zip.gz",
    )
    assert isinstance(pdf_out, dict)
    assert len(pdf_out["results"]) + len(pdf_out["skipped"]) >= 1

    # No year in rk_cvr so election_label == "2025" and jurisdiction_name prove manifest read!
    rk_cvr = "raw/sf/sf_cvr_export.zip.gz"
    rk_ev = "raw/ga/ga_ev_results.zip.gz"
    rk_cen = "raw/census/ak2020.pl.zip.gz"
    client = _MockR2({rk_cvr: cvr_zip_gz, rk_ev: ev_zip_gz, rk_cen: census_zip_gz})
    stage_dir = tmp_path / "stage_zip_gz"
    stage_dir.mkdir()

    for rk_i, payload_i, grp_i, expected_fam in (
        (rk_cvr, cvr_zip_gz, "sf_cvr", "cvr_canonical"),
        (rk_ev, ev_zip_gz, "ga_ev", "enr"),
        (rk_cen, census_zip_gz, "census_pl", "tabular"),
    ):
        res_i = _process_one_archive(
            "zip_gz",
            {
                "r2_key": rk_i,
                "sha256": hashlib.sha256(payload_i).hexdigest(),
                "stored_bytes": len(payload_i),
                "source_group": grp_i,
                "route": "unmapped",
                "license_class": "public_domain_state",
            },
            client=client,  # type: ignore[arg-type]
            stage_dir=stage_dir,
            extra_quarantine={},
            max_bytes=50 * 1024 * 1024,
            upload=False,
            keep_local=True,
            resume=False,
            bucket="test-bucket",
            resumed_pdf_keys=set(),
            eavs_data_dir=None,
            corpora_root=None,
            max_pdf_pages=20,
            min_free_gib=0.1,
        )
        assert res_i["status"] == "ok", res_i
        assert any(fam == expected_fam for fam, _ in res_i["outputs"])
        if rk_i == rk_cvr:
            cvr_pq = stage_dir / res_i["outputs"][0][1]["silver_r2_key"]
            cdf = pd.read_parquet(cvr_pq)
            assert set(cdf["election_label"]) == {"2025"}
            assert set(cdf["jurisdiction_name"]) == {"San Francisco County, California"}
            assert "NAS" not in cdf.to_json(orient="records")


def test_p1_2_gis_zip_traversal_tar_cumulative_cap_and_regex_precision(tmp_path: Path) -> None:
    # 1. GIS ZIP with ../evil.kml fails closed (NEVER strips '..' and ingests!).
    evil_kml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2">'
        "<Document><Placemark><name>Evil</name>"
        "<Point><coordinates>-105.93,35.68,0</coordinates></Point>"
        "</Placemark></Document></kml>"
    ).encode("utf-8")
    evil_gis_zip = tmp_path / "evil_gis.zip"
    evil_gis_zip.write_bytes(_zip_bytes({"../evil.kml": evil_kml}))
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        convert_gis_to_geojson_silver(evil_gis_zip, source_r2_key="raw/nm/evil_gis.zip")

    # 2. Cumulative uncompressed byte caps enforced across tar members.
    big_csv_1 = ("county,office,candidate,votes\n" + ("Ada,Mayor,Alice,10\n" * 60)).encode("utf-8")
    big_csv_2 = ("county,office,candidate,votes\n" + ("Boise,Mayor,Bob,20\n" * 60)).encode("utf-8")
    oe_cap_tar = _write_tar_gz(
        tmp_path / "oe_cap.tar.gz",
        {"a.csv.gz": gzip.compress(big_csv_1), "b.csv.gz": gzip.compress(big_csv_2)},
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_openelections_tar_bundle(
            oe_cap_tar,
            source_r2_key="raw/oe/oe_ms_2025.tar.gz",
            max_total_bytes=1200,
        )

    el_line = _make_el155_line("5130262", 1, True, 1, "ALICE (DEM)", "MAYOR") + "\n"
    el_blob = ("VOTR.    B/I     CANDIDATES RECEIVING A VOTE\n" + el_line * 40).encode("utf-8")
    el_cap_tar = _write_tar_gz(
        tmp_path / "el_cap.tar",
        {"a.zip": _zip_bytes({"EL155_a.txt": el_blob, "EL155_b.txt": el_blob})},
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_el155_tar_bundle(
            el_cap_tar,
            source_r2_key="raw/tier29a_sc_el155_all/el_cap.tar",
            max_total_bytes=2000,
        )

    # Clarity tar cumulative cap across nested detailtxt.zip members.
    big_clarity_txt = (
        "Governor\n"
        "                    Alice (DEM)\n"
        "Precinct            Election Day\n" + ("Precinct 01         100\n" * 60)
    ).encode("utf-8")
    clarity_cap_tar = _write_tar_gz(
        tmp_path / "clarity_cap.tar.gz",
        {
            "100/detailtxt.zip": _zip_bytes({"detail.txt": big_clarity_txt}),
            "101/detailtxt.zip": _zip_bytes({"detail.txt": big_clarity_txt}),
        },
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_clarity_tar_bundle(
            clarity_cap_tar,
            source_r2_key="raw/tier11_highroi_clarity/clarity_cap.tar.gz",
            state_abbr="MO",
            max_total_bytes=2000,
        )

    # 3. _WINDOWS_IMAGE_MASK_PATH_RE strips space-containing NAS paths without eating trailing text.
    assert (
        strip_windows_image_mask_paths(r"clean C:\NAS\San Francisco\2024\0001.tif trailing_ok")
        == "clean trailing_ok"
    )
    assert strip_windows_image_mask_paths(r"foo C:\NAS\0001.tif see note.txt") == "foo see note.txt"
    assert strip_windows_image_mask_paths(r"D:\NAS\ElectionImages\card1.tif") == ""


def test_p1_3_disjoint_runner_ownership_across_all_w2a_cohorts(tmp_path: Path) -> None:
    """Prove normalize_r2_silver and normalize_r2_archives selection sets are 100% disjoint."""
    silver_routes = set(ALL_FAMILIES) | {"clarity_xml", "json_enr"}
    cohort_rows = [
        {
            "r2_key": "raw/ranked_vote/reports.sqlite3.gz",
            "route": "sqlite",
            "detected_format": "sqlite",
        },
        {
            "r2_key": "raw/ranked_vote/stale_reports.sqlite3.gz",
            "route": "tabular",
            "detected_format": "csv",
        },
        {
            "r2_key": "raw/nm/nm_santafe_drop_boxes.kml.gz",
            "route": "geojson",
            "detected_format": "kml",
        },
        {"r2_key": "raw/nm/stale_santafe.kml.gz", "route": "unmapped", "detected_format": "xml"},
        {
            "r2_key": "raw/sf/sf_cvr_export_final.zip.gz",
            "route": "unmapped",
            "detected_format": "zip",
        },
        {
            "r2_key": "raw/tier29a_sc_el155_all/sc_2011.tar",
            "route": "tar_bundle",
            "detected_format": "tar",
        },
        {
            "r2_key": "raw/tier11_highroi_clarity/clarity_mo.tar.gz",
            "route": "tar_bundle",
            "detected_format": "tar.gz",
        },
        {"r2_key": "raw/oe/oe_ms_2025.tar.gz", "route": "tar_bundle", "detected_format": "tar.gz"},
        {
            "r2_key": "raw/fetched-tier-bc/tier2_ky/ky_recap_pdfs_2022G_h2b.tar.gz",
            "route": "tar_bundle",
            "detected_format": "tar.gz",
        },
        {
            "r2_key": "raw/ne/ne_totalvote_results.xml.gz",
            "route": "unmapped",
            "detected_format": "xml",
        },
        {"r2_key": "raw/wi/precincts.gpkg.gz", "route": "geojson", "detected_format": "gpkg"},
        {
            "r2_key": "raw/wi/unmapped_precincts.gpkg.gz",
            "route": "unmapped",
            "detected_format": "gpkg",
        },
        {
            "r2_key": "raw/co/adams_2024g_cvr_redacted.xlsx",
            "route": "excel",
            "detected_format": "xlsx",
        },
    ]
    silver_claimed: set[str] = set()
    archive_claimed: set[str] = set()
    for row in cohort_rows:
        rk = row["r2_key"]
        if _effective_silver_route(row) in silver_routes:
            silver_claimed.add(rk)
        if classify_catalog_row_kind(row) is not None:
            archive_claimed.add(rk)

    assert silver_claimed & archive_claimed == set()
    assert silver_claimed | archive_claimed == {r["r2_key"] for r in cohort_rows}
    assert "raw/ranked_vote/reports.sqlite3.gz" in silver_claimed
    assert "raw/nm/nm_santafe_drop_boxes.kml.gz" in silver_claimed
    assert "raw/sf/sf_cvr_export_final.zip.gz" in archive_claimed
    assert "raw/tier29a_sc_el155_all/sc_2011.tar" in archive_claimed
    assert "raw/tier11_highroi_clarity/clarity_mo.tar.gz" in archive_claimed
    assert "raw/oe/oe_ms_2025.tar.gz" in archive_claimed

    # End-to-end verification that designated single owner normalize_r2_silver.run_geojson_family
    # parses .kml.gz cleanly into staged Silver GeoJSON Parquet.
    kml_payload = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<kml xmlns="http://www.opengis.net/kml/2.2">'
        "<Document><Placemark><name>Santa Fe Box</name>"
        "<Point><coordinates>-105.9378,35.6870,0</coordinates></Point>"
        "</Placemark></Document></kml>"
    ).encode("utf-8")
    kml_gz_bytes = gzip.compress(kml_payload)
    kml_rk = "raw/nm/nm_santafe_drop_boxes.kml.gz"

    class _KmlR2:
        def download_to_file(self, key: str, dest: Path) -> None:
            assert key == kml_rk
            dest.write_bytes(kml_gz_bytes)

    kml_stage = tmp_path / "stage_kml"
    kml_stage.mkdir()
    geo_rep = run_geojson_family(
        [
            {
                "r2_key": kml_rk,
                "sha256": hashlib.sha256(kml_gz_bytes).hexdigest(),
                "stored_bytes": len(kml_gz_bytes),
                "source_group": "nm_drop_boxes",
                "route": "geojson",
                "detected_format": "kml",
                "license_class": "public_domain_state",
            }
        ],
        client=_KmlR2(),  # type: ignore[arg-type]
        stage_dir=kml_stage,
        max_bytes=50 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=False,
    )
    assert geo_rep["processed_files"] == 1
    assert len(geo_rep["artifacts"]) == 1
    geo_pq = kml_stage / geo_rep["artifacts"][0]["silver_r2_key"]
    gdf = pd.read_parquet(geo_pq)
    assert len(gdf) == 1


def test_acs_20191_seq0178_and_vra_sec203_streaming_and_cli_guards(tmp_path: Path) -> None:
    # 1. ACS 2019 1-year seq 0178 (23 cols) + sibling g20191ak.csv LOGRECNO join.
    acs_row = ",".join(
        ["ACSSF", "2019e1", "ak", "000", "0178", "0000001"] + [str(100 + i) for i in range(17)]
    )
    geo_fields = [""] * 53
    geo_fields[2] = "040"
    geo_fields[3] = "00"
    geo_fields[4] = "0000001"
    geo_fields[9] = "02"
    geo_fields[48] = "04000US02"
    geo_fields[49] = "Alaska"
    geo_csv = ",".join(geo_fields) + "\n"

    acs_df = parse_acs_20191_seq0178_csv(
        (acs_row + "\n").encode("utf-8"),
        member_name="e20191ak0178000.txt",
        geo_csv_bytes=geo_csv.encode("utf-8"),
        source_r2_key="raw/census_cvap/2019/20191ak0178000.zip",
    )
    assert len(acs_df) == 1
    assert all(col in acs_df.columns for col in ACS_20191_SEQ0178_23_HEADERS)
    assert acs_df.iloc[0]["geoid"] == "04000US02"
    assert acs_df.iloc[0]["geo_name"] == "Alaska"
    assert acs_df.iloc[0]["measure_type"] == "estimate"

    # 2. VRA Sec203 ZIP streams via DuckDB (including quoted header with embedded comma).
    sec203_zip = tmp_path / "Sec203_PUF_2021_12_01.zip"
    ascii_pad = (b'"050","County",1000\n') * 5000  # >95 KiB ASCII prefix before deep cp1252
    sec203_zip.write_bytes(
        _zip_bytes(
            {
                "sect203_All_Areas.csv": (
                    b'"state,code",area_name,cvap_total\n'
                    + ascii_pad
                    + b'"35013","Do\xf1a Ana County (St. John\x92s)",142000\n'
                ),
                "sect203_Iso_Fallback.csv": (
                    b"state_code,area_name,cvap_total\nAA,Ctrl\x81Area,42\n"
                ),
                "readme.pdf": b"%PDF-1.4\n",
            }
        )
    )
    stage_dir = tmp_path / "stage"
    vra_outs, vra_pii = _emit_vra_sec203_zip_duckdb(
        sec203_zip,
        stage_dir=stage_dir,
        slug="vra_sec203_test",
        r2_key="raw/vra/Sec203_PUF_2021_12_01.zip",
        sha256="a" * 64,
        source_group="vra_sec203",
        client=None,
        upload=False,
        keep_local=True,
        bucket="test-bucket",
    )
    assert not vra_pii
    assert len(vra_outs) == 2
    by_mem = {}
    for _, art in vra_outs:
        rec_json = json.loads(
            (stage_dir / f"{art['silver_r2_key']}.sha256.json").read_text(encoding="utf-8")
        )
        by_mem[rec_json["extra_meta"]["source_member"]] = (art, rec_json["extra_meta"])
    assert by_mem["sect203_All_Areas.csv"][1]["detected_encoding"] == "cp1252"
    assert by_mem["sect203_Iso_Fallback.csv"][1]["detected_encoding"] == "iso-8859-1"
    pq_all = stage_dir / by_mem["sect203_All_Areas.csv"][0]["silver_r2_key"]
    assert pq.read_metadata(pq_all).num_rows == 5001
    df_all = pd.read_parquet(pq_all)
    assert len(df_all) == 5001
    assert "Doña Ana County (St. John’s)" in set(df_all["area_name"])

    # 3. Archive CLI kind classification + disjointness (.kml.gz & .sqlite3.gz owned by silver).
    assert (
        classify_catalog_row_kind(
            {"r2_key": "raw/sf/sf_cvr_export_final.zip.gz", "route": "unmapped"}
        )
        == "zip_gz"
    )
    assert (
        classify_catalog_row_kind(
            {"r2_key": "raw/nm/nm_santafe_drop_boxes.kml.gz", "route": "unmapped"}
        )
        is None
    )
    assert (
        classify_catalog_row_kind(
            {"r2_key": "raw/ranked_vote/reports.sqlite3.gz", "route": "sqlite"}
        )
        is None
    )
    assert (
        classify_catalog_row_kind(
            {"r2_key": "raw/tier29a_sc_el155_all/sc_2011.tar", "route": "tar_bundle"}
        )
        == "el155_tar"
    )
    assert (
        classify_catalog_row_kind(
            {"r2_key": "raw/tier11_highroi_clarity/clarity_mo.tar.gz", "route": "tar_bundle"}
        )
        == "clarity_tar"
    )
    assert (
        classify_catalog_row_kind({"r2_key": "raw/oe/oe_ms_2025.tar.gz", "route": "tar_bundle"})
        == "oe_tar"
    )
    assert (
        classify_catalog_row_kind(
            {"r2_key": "raw/oe/oe_sources_2024_all.tar.gz", "route": "tar_bundle"}
        )
        is None
    )

    for blocked_key, expected_reason in (
        ("raw/alfin/file1.zip", "already_normalized_alfin"),
        ("raw/hall_vbm/analysis.dta", "already_normalized_hall_vbm_dta"),
        ("raw/w7d_wait_tenex/snap.html.gz", "already_normalized_tenex_html"),
        ("raw/co_tracer/2024_donors.csv.gz", "pii_co_tracer_donor_blocked"),
        ("raw/vt/Hubbardton_File_1.zip", "ballot_image_pdfs_skip"),
        ("raw/oe/oe_sources_mega.tar.gz", "oe_sources_mega_tar_gated"),
    ):
        ok, reason = is_archive_row_admissible(
            {"r2_key": blocked_key, "route": "unmapped", "stored_bytes": 100},
            extra_quarantine={},
            max_bytes=50 * 1024 * 1024,
        )
        assert ok is False
        assert reason == expected_reason

    # 4. Silver CLI >= 50 MiB Excel CVR sequential RAM guard & effective routing.
    assert (
        _select_cvr_worker_count(
            [
                {"r2_key": "raw/co/small.xlsx", "stored_bytes": 10 * 1024 * 1024},
                {
                    "r2_key": "raw/co/huge_cvr.xlsx",
                    "stored_bytes": LARGE_EXCEL_CVR_SEQUENTIAL_BYTES,
                },
            ]
        )
        == 1
    )
    assert (
        _select_cvr_worker_count(
            [
                {"r2_key": "raw/co/a.xlsx", "stored_bytes": 5 * 1024 * 1024},
                {"r2_key": "raw/co/b.xlsx", "stored_bytes": 5 * 1024 * 1024},
            ]
        )
        == 2
    )
    assert (
        _effective_silver_route(
            {"r2_key": "raw/ne/ne_totalvote_results.xml.gz", "route": "unmapped"}
        )
        == "tabular"
    )
    assert (
        _effective_silver_route(
            {"r2_key": "raw/nm/nm_santafe_drop_boxes.kml.gz", "route": "unmapped"}
        )
        == "geojson"
    )
    assert (
        _effective_silver_route(
            {"r2_key": "raw/ranked_vote/reports.sqlite3.gz", "route": "tabular"}
        )
        == "sqlite"
    )
    assert (
        _effective_silver_route(
            {"r2_key": "raw/co/adams_2024g_cvr_redacted.xlsx", "route": "excel"}
        )
        == "cvr_canonical"
    )
    assert (
        _effective_silver_route(
            {
                "r2_key": "raw/tier18e/imai_wru_v4/wru-data-mid_c.rds",
                "route": "tabular",
                "detected_format": "tsv",
            }
        )
        == "unmapped"
    )
    assert (
        _effective_silver_route(
            {
                "r2_key": "raw/w5/replication-file-01052020.Rdata",
                "route": "tabular",
                "detected_format": "tsv",
            }
        )
        == "unmapped"
    )
