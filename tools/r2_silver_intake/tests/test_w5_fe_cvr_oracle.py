"""Wave 5 FE regressions: non-CVR TX/CallTheMap detection & Bexar__CVR oracle quarantine."""

from __future__ import annotations

from pathlib import Path
import zipfile

import openpyxl

from r2_silver_intake.intake.adapters.archive_unpacker import inspect_and_classify_zip
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_COLUMNS,
    aggregate_cvr_delimited_lines,
    aggregate_ess_xlsx_cvr,
    is_non_cvr_summary_or_log_csv,
    is_non_cvr_summary_or_log_rows,
)
from r2_silver_intake.intake.oracle import (
    KNOWN_MISLABELED_MIRROR_KEYS,
    MirrorFileInput,
    evaluate_mirror_batch,
    lookup_mirror_quarantine_or_remap,
)

_PALO_PINTO_CSV = (
    "political_subdivision,election_date,election_name,total provisional ballots,"
    "total provisional ballots counted,precinct_number,reg_voters,race_name,"
    "candidate_name,party code,early_votes,election_day_votes,total_votes\n"
    'Palo Pinto,2020-11-03,General,10,8,001,1200,President,"Donald J. Trump\n'
    'Michael R. Pence",REP,400,250,650\n'
    'Palo Pinto,2020-11-03,General,10,8,001,1200,President,"Joseph R. Biden\n'
    'Kamala D. Harris",DEM,220,110,330\n'
)

_TARRANT_CSV = (
    "state,timestamp,state_last_updated,county_name,precincts_reporting,"
    "absentee_max_ballots,total_votes,total_non_absentee_votes,total_absentee_votes\n"
    "TX,2020-11-04T01:00:00Z,2020-11-04T00:55:00Z,Tarrant,700,150000,835000,695000,140000\n"
)

_CALLTHEMAP_CSVS: dict[str, str] = {
    "races.csv": (
        "race_id,state,office,title,status,outcome,reason,candidate,party,votes,"
        "share_pct,total_votes,seats,called_utc,count_updated_utc,source\n"
        "TX-PRES-2026,TX,President,US President,called,won,margin,Alice,DEM,5000,"
        "55.5,9000,1,2026-11-04T03:00:00Z,2026-11-04T02:55:00Z,sos\n"
    ),
    "counties.csv": (
        "race_id,state,office,place_kind,fips,place,candidate_a,party_a,votes_a,"
        "candidate_b,party_b,votes_b,votes_other,total_votes,finished,"
        "count_updated_utc,count_note\n"
        "TX-PRES-2026,TX,President,county,48001,Anderson,Alice,DEM,3000,"
        "Bob,REP,2500,100,5600,true,2026-11-04T03:00:00Z,final\n"
    ),
    "legislatures.csv": (
        "state,chamber,district,contest,seats,candidate,party,votes,share_pct,"
        "leads,uncontested,held_by_before,total_votes,precincts_reporting,"
        "precincts_total,count_updated_utc\n"
        "TX,House,1,HD-1,1,Alice,DEM,12000,100.0,true,true,DEM,12000,20,20,"
        "2026-11-04T03:00:00Z\n"
    ),
    "measures.csv": (
        "state,measure,yes_votes,no_votes,yes_share_pct,needs_pct,on_the_count,"
        "choices,count_updated_utc\n"
        "TX,Prop 1,10000,5000,66.7,50.0,100,Yes|No,2026-11-04T03:00:00Z\n"
    ),
    "measure-counties.csv": (
        "state,measure,county,choice,votes\nTX,Prop 1,Anderson,Yes,600\nTX,Prop 1,Anderson,No,400\n"
    ),
}

_COOKE_SOS_PCT_ROW0 = (
    "COUNTY NUMBER,ELECTION DATE,ELECTION,PROVISIONAL TOTAL ,PROVISIONAL COUNTED,"
    "METHOD OF VOTING,PRECINCT NAME,REGISTERED VOTERS TOTAL,BALLOTS CAST TOTAL,"
    "REP Donald J. Trump\n"
    "049,11/03/2020,GENERAL,12,10,ELECTION DAY,001,1500,900,700\n"
)

_COOKE_SOS_PCT_ROW2 = (
    "COOKE COUNTY GENERAL ELECTION\n"
    "SUMMARY REPORT\n"
    ",,,,,,,VOTERS,BALLOTS CAST,REP Donald J. Trump\n"
    ",,,,,,,1500,900,700\n"
)

_COOKE_MATRIX_ROWS: list[list[str]] = [
    ["GENERAL ELECTION  NOVEMBER 3, 2020 "],
    ["", "PRECINCTS ", "", "1", "2", "3", "4", "5", "6", "7", "8", "9"],
    [
        "",
        "REGISTERED VOTERS - TOTAL",
        "",
        "100",
        "200",
        "150",
        "120",
        "180",
        "90",
        "110",
        "130",
        "140",
    ],
    ["", "BALLOTS CAST - TOTAL", "", "80", "160", "120", "95", "140", "70", "85", "100", "115"],
]

_HOOD_FIXED_WIDTH_TXT = (
    "5102725    3 *    1 Donald J. Trump /                       President / Vice-President\n"
    "5102725    3     13 August Pfluger                          "
    "United States Representive, District 11\n"
    "5102725    3     20 John Cornyn                             United States Senator\n"
    "5102725    3     31 Mary Jane                               Governor\n"
)

_BEXAR_CSV_KEY = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.csv.gz"
_BEXAR_XLSX_KEY = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.xlsx"
_BEXAR_2022_KEY = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR2022.csv.gz"


def test_non_cvr_tx_samples_detected() -> None:
    samples = {
        "Palo_Pinto_TX.csv.gz": _PALO_PINTO_CSV,
        "Tarrant_TX.csv.gz": _TARRANT_CSV,
        "Cooke__SOS_PCT_BY_PCT_row0": _COOKE_SOS_PCT_ROW0,
        "Cooke__SOS_PCT_BY_PCT_row2": _COOKE_SOS_PCT_ROW2,
        "Hood__cvr.txt.gz": _HOOD_FIXED_WIDTH_TXT,
    }
    for name, body in samples.items():
        lines = body.splitlines(keepends=True)
        assert is_non_cvr_summary_or_log_csv(lines) is True, name
        df = aggregate_cvr_delimited_lines(lines, source_r2_key=f"raw/tx/{name}")
        assert df.empty, name
        assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)

    assert is_non_cvr_summary_or_log_rows(_COOKE_MATRIX_ROWS) is True


def test_multiline_quoted_cells_preserve_logical_rows_in_summary_check() -> None:
    # Row 0 is neutral; Row 1 contains a multiline quoted field spanning 5 physical lines;
    # Row 2 carries the Cooke SOS row-2 summary signature (VOTERS, BALLOTS CAST).
    csv_lines = [
        "TITLE,NOTES,A,B,C,D,E,F,G,H\n",
        '"line 1\n',
        "line 2\n",
        "line 3\n",
        "line 4\n",
        'line 5",note,,,,,,,,\n',
        ",,,,,,,VOTERS,BALLOTS CAST,Candidate\n",
    ]
    assert is_non_cvr_summary_or_log_csv(csv_lines) is True

    # Palo Pinto multiline candidate row 1 followed by data rows stays aligned.
    palo_lines = _PALO_PINTO_CSV.splitlines(keepends=True)
    assert is_non_cvr_summary_or_log_csv(palo_lines) is True


def test_callthemap_csv_headers_and_zip_classify_as_tabular_zip(tmp_path: Path) -> None:
    for fname, body in _CALLTHEMAP_CSVS.items():
        assert is_non_cvr_summary_or_log_csv(body.splitlines(keepends=True)) is True, fname

    zp = tmp_path / "callthemap_2026g_all.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        for fname, body in _CALLTHEMAP_CSVS.items():
            zf.writestr(fname, body)

    info = inspect_and_classify_zip(
        zp,
        r2_key="raw/fetched-tier-bc/callthemap/callthemap_2026g_all.zip",
    )
    assert info["kind"] == "tabular_zip"
    assert info["cvr_members"] == []


def test_cooke_precinct_matrix_xlsx_skipped_by_aggregate_ess_xlsx_cvr(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "Cooke__GENERAL_ELECTION_NOVEMBER_3_2020_1.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Sheet1"
    for row in _COOKE_MATRIX_ROWS:
        ws.append(row)
    wb.save(xlsx_path)

    df = aggregate_ess_xlsx_cvr(
        xlsx_path,
        source_r2_key="raw/tx/Cooke__GENERAL_ELECTION_NOVEMBER_3_2020_1.xlsx",
    )
    assert df.empty
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)


def test_negative_controls_genuine_cvrs_still_parse(tmp_path: Path) -> None:
    ess_csv = (
        "Cast Vote Record,Precinct,Ballot Style,"
        "President (Vote For=1),County Measure (Vote For=1)\n"
        "1,PCT 1,Style A,Alice,Yes\n"
        "2,PCT 1,Style A,Bob,No\n"
        "3,PCT 2,Style B,Alice,Yes\n"
        "4,PCT 2,Style B,Alice,UNDER VOTE\n"
    )
    lines = ess_csv.splitlines(keepends=True)
    assert is_non_cvr_summary_or_log_csv(lines) is False
    df = aggregate_cvr_delimited_lines(lines, source_r2_key="raw/tx/genuine_ess.csv")
    assert not df.empty
    assert int(df["votes"].sum()) == 8

    # Genuine CVR containing a "precinct" column and >=5 numeric ballot marks in rows 1..4
    # MUST NOT trigger Rule 15b because Cast Vote Record is present in row 0.
    numeric_mark_rows = [
        ["Cast Vote Record", "Precinct", "Ballot Style", "C1", "C2", "C3", "C4", "C5"],
        ["1", "10", "1", "1", "0", "1", "0", "1"],
        ["2", "10", "1", "0", "1", "0", "1", "0"],
    ]
    assert is_non_cvr_summary_or_log_rows(numeric_mark_rows) is False

    # Genuine ES&S XLSX CVR still parses through aggregate_ess_xlsx_cvr.
    xlsx_path = tmp_path / "genuine_ess.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    for ln in ess_csv.splitlines():
        ws.append(ln.split(","))
    wb.save(xlsx_path)

    xdf = aggregate_ess_xlsx_cvr(xlsx_path, source_r2_key="raw/tx/genuine_ess.xlsx")
    assert not xdf.empty
    assert int(xdf["votes"].sum()) == 8

    # Single-column lines without 4+ space runs do not trip Rule 16.
    assert (
        is_non_cvr_summary_or_log_rows(
            [["President"], ["Alice Smith"], ["Bob Jones"], ["Carol Lee"]]
        )
        is False
    )


def test_hardening_unclosed_quote_two_commas_and_float_matrix() -> None:
    # Unmatched quote on line 1 must not collapse fixed-width lines to 1 logical row.
    unclosed_fixed_width = [
        '5102725    3 *    1 6" Pipe Committee                       Measure A\n',
        "5102725    3     13 August Pfluger                          US Rep, District 11\n",
        "5102725    3     20 John Cornyn                             US Senator\n",
        "5102725    3     31 Mary Jane                               Governor\n",
    ]
    assert is_non_cvr_summary_or_log_csv(unclosed_fixed_width) is True

    # Unmatched quote on line 1 of a summary CSV still triggers line-based fallback.
    unclosed_summary = [
        'race_name,candidate_name,early_votes,"broken note\n',
        "President,Alice,100,ok\n",
        "President,Bob,200,ok\n",
    ]
    assert is_non_cvr_summary_or_log_csv(unclosed_summary) is True

    # Fixed-width lines containing 2 commas (3 parsed fields) still match Rule 16.
    two_comma_fixed_width = [
        "5102725    3     10 Jane Doe                                "
        "Judge, 355th District, Place 1\n",
        "5102725    3     13 August Pfluger                          US Rep, District 11\n",
        "5102725    3     20 John Cornyn                             US Senator\n",
    ]
    assert is_non_cvr_summary_or_log_csv(two_comma_fixed_width) is True

    # Float-string Excel header cells ("1.0".."5.0") trigger Rule 15b.
    float_matrix_rows = [
        ["GENERAL ELECTION  NOVEMBER 3, 2020 "],
        ["", "PRECINCTS ", "", "1.0", "2.0", "3.0", "4.0", "5.0"],
        ["", "REGISTERED VOTERS - TOTAL", "", "100.0", "200.0", "150.0", "120.0", "180.0"],
    ]
    assert is_non_cvr_summary_or_log_rows(float_matrix_rows) is True

    # Unified ballot-ID guards (row_number / box_id / imprinted_id) protect Rules 15b & 16.
    assert (
        is_non_cvr_summary_or_log_rows(
            [
                ["Box ID", "Precinct", "C1", "C2", "C3"],
                ["", "PRECINCTS", "", "1.0", "2.0", "3.0", "4.0", "5.0"],
            ]
        )
        is False
    )
    assert (
        is_non_cvr_summary_or_log_rows(
            [
                ["Imprinted ID"],
                ["5102725    3     10 Alice                                   President"],
                ["5102725    3     11 Bob                                     President"],
            ]
        )
        is False
    )


def test_oracle_quarantines_bexar_cvr_exact_keys_only() -> None:
    assert len(KNOWN_MISLABELED_MIRROR_KEYS) == 60
    for key in (_BEXAR_CSV_KEY, _BEXAR_XLSX_KEY):
        assert key in KNOWN_MISLABELED_MIRROR_KEYS
        verdict, action, note = KNOWN_MISLABELED_MIRROR_KEYS[key]
        assert verdict == "MISLABELED_COUNTY"
        assert action == "quarantine_dedup_cross_county"
        assert "Andrews County, TX 2020 General CVR" in note
        assert "82,138 votes" in note

        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(key)
        assert q_entry == KNOWN_MISLABELED_MIRROR_KEYS[key]
        assert remap_dir is None

    # Exact key match only: Bexar__CVR2022.csv.gz MUST remain admissible.
    assert _BEXAR_2022_KEY not in KNOWN_MISLABELED_MIRROR_KEYS
    q22, remap22 = lookup_mirror_quarantine_or_remap(_BEXAR_2022_KEY)
    assert q22 is None
    assert remap22 is None

    verdicts = {
        v.r2_key: v
        for v in evaluate_mirror_batch(
            [
                MirrorFileInput(r2_key=_BEXAR_CSV_KEY, state_folder="TX", expected_year="2020"),
                MirrorFileInput(r2_key=_BEXAR_XLSX_KEY, state_folder="TX", expected_year="2020"),
                MirrorFileInput(
                    r2_key=_BEXAR_2022_KEY,
                    state_folder="TX",
                    expected_year="2022",
                    header_text="Cast Vote Record,Precinct,Ballot Style,President",
                ),
            ]
        )
    }
    assert verdicts[_BEXAR_CSV_KEY].admissible_for_l1 is False
    assert verdicts[_BEXAR_CSV_KEY].verdict == "MISLABELED_COUNTY"
    assert verdicts[_BEXAR_XLSX_KEY].admissible_for_l1 is False
    assert verdicts[_BEXAR_XLSX_KEY].verdict == "MISLABELED_COUNTY"
    assert verdicts[_BEXAR_2022_KEY].admissible_for_l1 is True
