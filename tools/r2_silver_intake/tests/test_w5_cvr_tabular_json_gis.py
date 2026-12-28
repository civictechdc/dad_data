"""Unit tests and planted negative controls for Stream W5-CVR-Tabular adapters & audit gates."""

from __future__ import annotations

import gzip
import json
import math
from pathlib import Path

import duckdb
import openpyxl
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory, build_parser
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_COLUMNS,
    aggregate_cvr_delimited_lines,
    aggregate_ess_flat_csv,
    apply_clearballot_precinct_crosswalk,
    assert_cvr_source_allowed,
    is_cvr_meta_column,
    is_non_cvr_summary_or_log_rows,
    is_tidy_long_cvr_header,
    load_clearballot_precincts_csv,
    load_la_vsap_candidate_codes,
    parse_la_vsap_cvr_bytes,
    sniff_cvr_vendor_and_delimiter,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_COLUMNS,
    parse_vt_electionresults_json,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_COLUMNS,
    parse_geopackage_features,
    validate_state_bbox,
)
from r2_silver_intake.intake.adapters.json_structured import (
    classify_json_payload,
    explode_big_local_election_results,
    parse_structured_json_table,
    parse_tally_enr_json,
)
from r2_silver_intake.intake.adapters.tabular import (
    CRYSTAL_REPORTS_COLUMNS,
    is_crystal_reports_precinct_workbook,
    normalize_empty_strings_to_null,
    parse_crystal_reports_precinct_workbook,
    parse_fvap_evag_xml_bytes,
    read_csv_bytes_strict,
    read_csv_text_strict,
    strip_all_blank_csv_rows_and_banner,
)

_CONTRACT_PATH = (
    Path(__file__).resolve().parents[1]
    / "r2_silver_intake"
    / "intake"
    / "contracts"
    / "silver_cvr_canonical.odcs.json"
)


# ---------------------------------------------------------------------------
# 1. CVR: ES&S 'Type' strip + ODCS SQL + Audit P0
# ---------------------------------------------------------------------------


def test_ess_type_meta_column_stripped_and_caught_by_odcs_and_audit(tmp_path: Path) -> None:
    """'Type' is stripped by ES&S parser, blocked by ODCS SQL, and flagged P0 by audit."""
    assert is_cvr_meta_column("Type") is True
    assert is_cvr_meta_column("type") is True
    assert is_cvr_meta_column("Type (Redacted)") is True
    assert is_cvr_meta_column("BoxNumber") is True
    assert is_cvr_meta_column("School District Type A") is False

    lines = [
        "Cast Vote Record,Precinct,Type,President of the United States\n",
        "1,Cuyahoga-01,Absentee,Alice Smith\n",
        "2,Cuyahoga-01,In-Person,Bob Jones\n",
        "3,Cuyahoga-01,Absentee,Alice Smith\n",
    ]
    df = aggregate_cvr_delimited_lines(
        lines,
        source_r2_key="raw/cvr/oh/cuyahoga_2020.csv",
        jurisdiction_name="Cuyahoga County, OH",
        election_label="2020",
    )
    assert set(df["contest_name"]) == {"President of the United States"}
    assert "Type" not in set(df["contest_name"])
    assert int(df["votes"].sum()) == 3

    # Verify ODCS SQL rule cvr-no-metadata-contest-leak catches planted 'Type' & 'BoxNumber'.
    contract = json.loads(_CONTRACT_PATH.read_text(encoding="utf-8"))
    q_rule = next(
        q for q in contract["schema"][0]["quality"] if q["id"] == "cvr-no-metadata-contest-leak"
    )
    sql = q_rule["query"].replace("${table}", "cvr_tbl")

    bad_df = pd.DataFrame(
        [
            {
                "vendor_format": "ess_cvr_csv",
                "source_r2_key": "raw/cvr/oh/putnam_2020.csv",
                "source_sha256": "abc",
                "source_trust": "unverified_third_party_mirror",
                "reconciled_vs_official": False,
                "jurisdiction_name": "OH",
                "election_label": "2020",
                "precinct_name": "P1",
                "ballot_type": "Mail",
                "contest_name": "Type",
                "selection_name": "Absentee",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 42,
            }
        ],
        columns=list(CVR_CANONICAL_COLUMNS),
    )

    con = duckdb.connect(":memory:")
    try:
        con.register("cvr_tbl", bad_df)
        assert con.execute(sql).fetchall()[0][0] == 1
        con.register("cvr_tbl", df)
        assert con.execute(sql).fetchall()[0][0] == 0
    finally:
        con.close()

    # Verify audit_silver_directory flags planted contest_name='Type' as P0.
    cvr_dir = tmp_path / "silver" / "v1" / "cvr_canonical"
    cvr_dir.mkdir(parents=True)
    bad_df.to_parquet(cvr_dir / "putnam_bad.parquet", index=False)
    report = audit_silver_directory(tmp_path / "silver" / "v1", require_receipts=False)
    p0_gates = {f["gate"] for f in report["p0_failures"]}
    assert "cvr_meta_contest_leak" in p0_gates
    leak = next(f for f in report["p0_failures"] if f["gate"] == "cvr_meta_contest_leak")
    assert "Type" in leak["contests"]


# ---------------------------------------------------------------------------
# 2. S4 Fort Collins Tidy Long-Format CVR + Negative Control
# ---------------------------------------------------------------------------


def test_fort_collins_tidy_long_cvr_positive_and_summary_negative_control() -> None:
    """Tidy {county, contest, choice, [ballots]} aggregates cleanly; summary w/o choice rejected."""
    tidy_weighted = [
        "county,contest,choice,ballots\n",
        "Larimer,District 1,Alice,40\n",
        "Larimer,District 1,Bob,26\n",
        "Larimer,District 3,Carol,55\n",
        "Larimer,Mayor,Dana,1200\n",
        "Larimer,Mayor,Evan,1033\n",
    ]
    vfmt, _ = sniff_cvr_vendor_and_delimiter(tidy_weighted)
    assert vfmt == "tidy_long_cvr_csv"
    assert is_tidy_long_cvr_header(["county", "contest", "choice", "ballots"]) is True

    df = aggregate_cvr_delimited_lines(
        tidy_weighted,
        source_r2_key="raw/cvr/co/fort_collins_tidy.csv",
        jurisdiction_name="Larimer County, CO",
        election_label="2023",
    )
    assert not df.empty
    assert set(df["vendor_format"]) == {"tidy_long_cvr_csv"}
    assert set(df["contest_name"]) == {"District 1", "District 3", "Mayor"}
    assert "county" not in set(df["contest_name"])
    assert "contest" not in set(df["contest_name"])
    assert int(df["votes"].sum()) == 2354
    assert int(df.loc[df["contest_name"] == "Mayor", "votes"].sum()) == 2233
    assert set(df["precinct_name"]) == {"Larimer"}

    # Direct call to aggregate_ess_flat_csv also refuses to melt {county, contest, candidate, rank}.
    tidy_ballot_rows = [
        "county,contest,candidate,rank\n",
        "Larimer,Mayor,Dana,1\n",
        "Larimer,Mayor,Evan,2\n",
        "Larimer,Mayor,Dana,1\n",
    ]
    df_rcv = aggregate_ess_flat_csv(
        tidy_ballot_rows,
        source_r2_key="raw/cvr/co/fort_collins_rcv.csv",
        jurisdiction_name="Larimer County, CO",
    )
    assert set(df_rcv["contest_name"]) == {"Mayor"}
    assert set(df_rcv["ballot_type"]) == {"rcv_rank_1", "rcv_rank_2"}
    assert int(df_rcv["votes"].sum()) == 3

    # Planted negative control: Fort Collins county/contest summary with ZERO choice column.
    summary_only = [
        "county,contest,ballots\n",
        "Larimer,District 1,66\n",
        "Larimer,District 3,55\n",
        "Larimer,Mayor,2233\n",
    ]
    assert is_non_cvr_summary_or_log_rows([r.strip().split(",") for r in summary_only]) is True
    vfmt_neg, _ = sniff_cvr_vendor_and_delimiter(summary_only)
    assert vfmt_neg == "non_cvr_summary"
    df_neg = aggregate_cvr_delimited_lines(
        summary_only,
        source_r2_key="raw/cvr/co/nealmcb_summary.csv",
        jurisdiction_name="Larimer County, CO",
    )
    assert df_neg.empty


# ---------------------------------------------------------------------------
# 3. LA VSAP Codebook Parser + Fail-Closed Controls
# ---------------------------------------------------------------------------


def test_la_vsap_codebook_parser_and_fail_closed_controls() -> None:
    """LA VSAP CandidateCodes.csv.gz decodes BoxNumber CVR and fails closed at >5% numeric."""
    codebook_csv = (
        "code,name,name\n"
        "1001,PRESIDENT AND VICE PRESIDENT,JOSEPH R. BIDEN\n"
        "1002,PRESIDENT AND VICE PRESIDENT,DONALD J. TRUMP\n"
        "2001,MEASURE J,YES\n"
        "2002,MEASURE J,NO\n"
    ).encode("utf-8")
    codes = load_la_vsap_candidate_codes(gzip.compress(codebook_csv))
    assert codes["1001"] == ("PRESIDENT AND VICE PRESIDENT", "JOSEPH R. BIDEN", "")
    assert codes["2002"] == ("MEASURE J", "NO", "")

    cvr_csv = (
        "BoxNumber,Precinct,ReportingGroup,Selections,MEASURE J\n"
        'B001,9000101,VBM,"[1001, 2001]",\n'
        "B001,9000101,VBM,1002,2002\n"
        "B002,9000102,In-Person,1001,Undervote\n"
    ).encode("utf-8")
    df = parse_la_vsap_cvr_bytes(
        gzip.compress(cvr_csv),
        codes,
        source_r2_key="raw/cvr/ca/pre2024__los_angeles__la.csv.gz",
        election_label="2020",
    )
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    assert "BoxNumber" not in set(df["contest_name"])
    assert set(df["contest_name"]) == {"PRESIDENT AND VICE PRESIDENT", "MEASURE J"}
    pres = df[df["contest_name"] == "PRESIDENT AND VICE PRESIDENT"]
    assert int(pres.loc[pres["selection_name"] == "JOSEPH R. BIDEN", "votes"].sum()) == 2
    assert int(pres.loc[pres["selection_name"] == "DONALD J. TRUMP", "votes"].sum()) == 1
    meas = df[df["contest_name"] == "MEASURE J"]
    assert int(meas.loc[meas["is_undervote"], "votes"].sum()) == 1

    # Negative control 1: empty candidate_codes fails closed.
    with pytest.raises(ValueError, match="la_vsap_empty_candidate_codes"):
        parse_la_vsap_cvr_bytes(
            cvr_csv,
            {},
            source_r2_key="raw/cvr/ca/pre2024__los_angeles__la.csv.gz",
        )

    # Negative control 2: >5% unmapped numeric selection_name ratio fails closed.
    unmapped_rows = ["BoxNumber,Precinct,PRESIDENT AND VICE PRESIDENT\n"]
    for i in range(18):
        unmapped_rows.append(f"B{i},P1,1001\n")
    # 2 out of 20 votes = 10% > 5% unmapped numeric codes!
    unmapped_rows.append("B99,P1,9999\n")
    unmapped_rows.append("B100,P1,9998\n")
    with pytest.raises(ValueError, match="la_vsap_unmapped_numeric_selections_exceeded"):
        parse_la_vsap_cvr_bytes(
            "".join(unmapped_rows).encode("utf-8"),
            codes,
            source_r2_key="raw/cvr/ca/pre2024__los_angeles__la.csv.gz",
        )


# ---------------------------------------------------------------------------
# 4. S2 ClearBallot Precinct Crosswalk Repair
# ---------------------------------------------------------------------------


def test_clearballot_precinct_crosswalk_repairs_blank_and_excel_dates() -> None:
    """Repairs blank Wasco/Coos/Linn precincts and Deschutes Excel date-mangled tokens."""
    precincts_csv = (
        "PrecinctID,BallotStyleID,PrecinctName\n"
        "101,BS01,Wasco Precinct 101\n"
        "12-2,BS12,12-2\n"
        "03-1,BS03,03-1\n"
    ).encode("utf-8")
    lookup = load_clearballot_precincts_csv(gzip.compress(precincts_csv))
    assert lookup["101"] == ("Wasco Precinct 101", "BS01")
    assert lookup["12-2"] == ("12-2", "BS12")

    raw_df = pd.DataFrame(
        [
            {
                "vendor_format": "clearballot_csv",
                "source_r2_key": "raw/cvr/or/wasco.csv",
                "source_sha256": "s1",
                "source_trust": "official_or_primary",
                "reconciled_vs_official": False,
                "jurisdiction_name": "OR",
                "election_label": "2024",
                "precinct_name": "",
                "ballot_type": "BS01|rcv_rank_1",
                "contest_name": "Mayor",
                "selection_name": "Alice",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 10,
            },
            {
                "vendor_format": "clearballot_csv",
                "source_r2_key": "raw/cvr/or/deschutes.csv",
                "source_sha256": "s2",
                "source_trust": "official_or_primary",
                "reconciled_vs_official": False,
                "jurisdiction_name": "OR",
                "election_label": "2024",
                "precinct_name": "2-Dec",
                "ballot_type": "BS12",
                "contest_name": "Mayor",
                "selection_name": "Alice",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 7,
            },
            {
                "vendor_format": "clearballot_csv",
                "source_r2_key": "raw/cvr/or/deschutes.csv",
                "source_sha256": "s2",
                "source_trust": "official_or_primary",
                "reconciled_vs_official": False,
                "jurisdiction_name": "OR",
                "election_label": "2024",
                "precinct_name": "12-2",
                "ballot_type": "BS12",
                "contest_name": "Mayor",
                "selection_name": "Alice",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 5,
            },
            {
                "vendor_format": "clearballot_csv",
                "source_r2_key": "raw/cvr/or/deschutes.csv",
                "source_sha256": "s2",
                "source_trust": "official_or_primary",
                "reconciled_vs_official": False,
                "jurisdiction_name": "OR",
                "election_label": "2024",
                "precinct_name": "1-Mar",
                "ballot_type": "BS03",
                "contest_name": "Mayor",
                "selection_name": "Bob",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 9,
            },
        ],
        columns=list(CVR_CANONICAL_COLUMNS),
    )

    repaired = apply_clearballot_precinct_crosswalk(raw_df, lookup)
    assert int(repaired["votes"].sum()) == 31
    assert set(repaired["precinct_name"]) == {"Wasco Precinct 101", "12-2", "03-1"}
    # Merged '2-Dec' (7) + '12-2' (5) cleanly into 12 votes with zero duplicates!
    d12 = repaired[repaired["precinct_name"] == "12-2"]
    assert len(d12) == 1
    assert int(d12["votes"].iloc[0]) == 12
    # Preserved |rcv_rank_1 suffix on Wasco ballot_type!
    wasco = repaired[repaired["precinct_name"] == "Wasco Precinct 101"]
    assert wasco["ballot_type"].iloc[0] == "BS01|rcv_rank_1"


# ---------------------------------------------------------------------------
# 5. Tabular: Blank Trailing Rows + Banner, Empty->NULL, Format Quirks,
#    Crystal Reports Excel, FVAP EVAG XML
# ---------------------------------------------------------------------------


def test_strip_blank_trailing_csv_rows_and_banner() -> None:
    """Trims 50,000 all-comma trailing rows + 2-row banner cleanly with bad_rows == 0."""
    header_and_data = (
        "Election Date,11/03/2026,,,,\n"
        "Report Date,10/31/2026,,,,\n"
        "County,Precinct,Early,Mail,Provisional,Total\n"
        "Adams,P01,100,50,5,155\n"
        "Baker,P02,200,80,2,282\n"
    )
    trailing = ",,,,,\n" * 50_000
    full_csv = header_and_data + trailing

    cleaned, cstats = strip_all_blank_csv_rows_and_banner(full_csv, delimiter=",")
    assert cstats["blank_rows_stripped"] == 50_000
    assert cstats["banner_rows_stripped"] == 2
    assert cleaned.startswith("County,Precinct,Early")

    df, stats = read_csv_text_strict(full_csv, r2_key="raw/ev/EV-Totals-10-31-26.csv")
    assert list(df.columns) == ["County", "Precinct", "Early", "Mail", "Provisional", "Total"]
    assert len(df) == 2
    assert stats["bad_rows"] == 0
    assert stats["blank_rows"] == 50_000
    assert stats["banner_rows"] == 2


def test_normalize_empty_strings_to_null_clears_audit_rule8(tmp_path: Path) -> None:
    """normalize_empty_strings_to_null writes SQL NULLs and passes audit with 0 Rule 8 warnings."""
    raw_df = pd.DataFrame(
        {
            "county": ["Adams", "Baker", "Clark"],
            "note": ["", "   ", "Verified"],
            "votes": [100, 200, 300],
            "pct": [0.45, 0.55, 0.60],
            "is_final": [True, False, True],
        }
    )
    # First confirm unnormalized triggers tabular_empty_string_null_masking.
    bad_dir = tmp_path / "unnorm" / "tabular"
    bad_dir.mkdir(parents=True)
    raw_df.to_parquet(bad_dir / "t.parquet", index=False)
    rep_bad = audit_silver_directory(tmp_path / "unnorm", require_receipts=False)
    assert any(w["gate"] == "tabular_empty_string_null_masking" for w in rep_bad["p1_warnings"])

    # Normalize and verify real Parquet NULLs + 0 tabular_empty_string_null_masking warnings.
    norm_df = normalize_empty_strings_to_null(raw_df)
    assert pd.isna(norm_df.loc[0, "note"])
    assert pd.isna(norm_df.loc[1, "note"])
    assert norm_df.loc[2, "note"] == "Verified"
    assert pd.api.types.is_integer_dtype(norm_df["votes"])
    assert pd.api.types.is_float_dtype(norm_df["pct"])
    assert pd.api.types.is_bool_dtype(norm_df["is_final"])

    ok_dir = tmp_path / "norm" / "tabular"
    ok_dir.mkdir(parents=True)
    pq.write_table(pa.Table.from_pandas(norm_df, preserve_index=False), ok_dir / "t.parquet")
    tbl = pq.read_table(ok_dir / "t.parquet")
    assert tbl.column("note").null_count == 2
    rep_ok = audit_silver_directory(tmp_path / "norm", require_receipts=False)
    assert not any(w["gate"] == "tabular_empty_string_null_masking" for w in rep_ok["p1_warnings"])


def test_recoverable_format_quirks_and_fail_closed_ragged() -> None:
    """Recovers BOM-less UTF-16LE, cp1252, NULs, and backslash/unescaped quotes without drops."""
    # 1. BOM-less UTF-16LE TSV with stray quote inside unquoted NC name field
    tsv_text = 'county\tprecinct\tstatus\nWake\tP1\tVoter "A" Provisional\nDurham\tP2\tAccepted\n'
    utf16le_bomless = tsv_text.encode("utf-16-le")
    df_u16, st_u16 = read_csv_bytes_strict(utf16le_bomless, r2_key="raw/nc/provisional.tsv")
    assert len(df_u16) == 2
    assert st_u16["bad_rows"] == 0
    assert "Voter" in df_u16.loc[0, "status"]

    # 2. cp1252 bytes with smart apostrophe + rare stray NUL byte (<1% density)
    cp1252_raw = (
        b"county,candidate,votes\n"
        b"Wake,O\x92Connor,120\n"
        b"Durham,Sm\x00ith,95\n"
        b"Mecklenburg,Johnson,210\n"
        b"Guilford,Williams,175\n"
        b"Forsyth,Brown,160\n"
    )
    df_cp, st_cp = read_csv_bytes_strict(cp1252_raw, r2_key="raw/nc/absentee.csv")
    assert len(df_cp) == 5
    assert st_cp["bad_rows"] == 0
    assert df_cp.loc[1, "candidate"] == "Smith"

    # 3. Backslash-escaped quotes (ledb_candidatelevel.csv pattern)
    ledb_csv = (
        "fips,candidate,office,votes\n"
        '06037,"John \\"Jack\\" Smith",Mayor,5400\n'
        '06037,"Jane Doe",Mayor,6100\n'
    )
    df_ledb, st_ledb = read_csv_text_strict(ledb_csv, r2_key="raw/ledb/ledb_candidatelevel.csv")
    assert len(df_ledb) == 2
    assert st_ledb["bad_rows"] == 0
    assert "Jack" in df_ledb.loc[0, "candidate"]

    # 4. Unescaped interior quote inside quoted CSV field
    unesc_csv = 'county,candidate,votes\nWake,"John "Jack" Smith",120\nDurham,"Jane Doe",95\n'
    df_un, st_un = read_csv_text_strict(unesc_csv, r2_key="raw/nc/unescaped.csv")
    assert len(df_un) == 2
    assert st_un["bad_rows"] == 0

    # 5. Negative control: genuinely ragged row (missing column) MUST fail closed!
    ragged = "a,b,c\n1,2,3\n4,5\n6,7,8\n"
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded"):
        read_csv_text_strict(ragged, r2_key="raw/bad/ragged.csv", max_bad_rows=0)


def test_crystal_reports_precinct_workbook_parser(tmp_path: Path) -> None:
    """Parses Crystal Reports Document map + Sheet1..N preserving 100% of numeric values."""
    wb = openpyxl.Workbook()
    ws_dm = wb.active
    ws_dm.title = "Document map"
    ws_dm.append(["Precinct 101 - Weatherford"])
    ws_dm.append(["Precinct 102 - Aledo"])

    ws1 = wb.create_sheet("Sheet1")
    ws1.append(["GENERAL ELECTION", None, None, None, None])
    ws1.append(["Run Date: 11/10/2024", None, None, None, "Page 1 of 2"])
    ws1.append(["Precinct 101 - Weatherford", None, None, None, None])
    ws1.append(["Registered Voters", None, None, "2,500", None])
    ws1.append(["Ballots Cast", None, None, "1,650", "66.00%"])
    ws1.append(["President and Vice President", None, None, None, None])
    ws1.append(["Choice", "Early Voting", "Election Day", "Total", "%"])
    ws1.append(["Candidate Alpha", "800", "200", "1,000", "62.50%"])
    ws1.append(["Candidate Beta", "400", "200", "600", "37.50%"])
    ws1.append(["Undervotes:", None, None, "50", None])

    ws2 = wb.create_sheet("Sheet2")
    ws2.append(["GENERAL ELECTION", None, None, None, None])
    ws2.append(["Run Date: 11/10/2024", None, None, None, "Page 2 of 2"])
    ws2.append(["Precinct 102 - Aledo", None, None, None, None])
    ws2.append(["Registered Voters", None, None, "1,200", None])
    ws2.append(["United States Senator", None, None, None, None])
    ws2.append(["Choice", "Early Voting", "Election Day", "Total", "%"])
    ws2.append(["Senator One", "500", "300", "800", "100.00%"])

    xlsx_path = tmp_path / "parker_precinct_14465.xlsx"
    wb.save(xlsx_path)

    assert is_crystal_reports_precinct_workbook(xlsx_path) is True
    df = parse_crystal_reports_precinct_workbook(xlsx_path, source_r2_key="raw/tx_parker/p.xlsx")
    assert list(df.columns) == list(CRYSTAL_REPORTS_COLUMNS)
    # Every numeric value across both sheets is preserved:
    # Sheet1: 2,500; 1,650; 66.00%; 800, 200, 1,000, 62.50%; 400, 200, 600, 37.50%; 50 -> 12
    # Sheet2: 1,200; 500, 300, 800, 100.00% -> 5  => Total 17 numeric cells!
    assert len(df) == 17
    assert set(df["page_sheet"]) == {"Sheet1", "Sheet2"}
    assert set(df["row_type"]) == {"turnout", "contest_choice", "contest_stat"}
    assert set(df["precinct_or_unit"]) == {
        "Precinct 101 - Weatherford",
        "Precinct 102 - Aledo",
    }
    assert "2,500" in set(df.loc[df["row_type"] == "turnout", "raw_value"])
    assert "50" in set(df.loc[df["row_type"] == "contest_stat", "raw_value"])

    # Negative control: ordinary non-Crystal Excel sheet returns False / empty.
    wb_plain = openpyxl.Workbook()
    ws_p = wb_plain.active
    ws_p.title = "Data"
    ws_p.append(["County", "Votes"])
    ws_p.append(["Parker", "100"])
    plain_path = tmp_path / "plain.xlsx"
    wb_plain.save(plain_path)
    assert is_crystal_reports_precinct_workbook(plain_path) is False
    assert parse_crystal_reports_precinct_workbook(plain_path).empty


def test_crystal_precinct_regex_rejects_ward_county_and_matches_numbered_wards() -> None:
    """Ward County/Parish never triggers Crystal precinct classification; Ward 1 / 3A still does."""
    from r2_silver_intake.intake.adapters.tabular import (
        _CRYSTAL_PRECINCT_RE,
        _sheet_has_crystal_vertical_layout_markers,
    )

    for county_label in ("Ward County", "Ward Parish", "Ward County, TX", "Ward", "Warden 1"):
        assert _CRYSTAL_PRECINCT_RE.match(county_label) is None, county_label

    for valid_precinct in ("Ward 1", "Ward 3A", "Ward #4", "Ward: 12B", "Precinct 101", "Pct. 5"):
        assert _CRYSTAL_PRECINCT_RE.match(valid_precinct) is not None, valid_precinct

    ward_county_df = pd.DataFrame(
        [
            ["Ward County", None, None],
            ["Registered Voters", None, "12,345"],
        ]
    )
    assert _sheet_has_crystal_vertical_layout_markers(ward_county_df) is False

    ward_precinct_df = pd.DataFrame(
        [
            ["Ward 3A", None, None],
            ["Registered Voters", None, "1,234"],
        ]
    )
    assert _sheet_has_crystal_vertical_layout_markers(ward_precinct_df) is True


def test_fvap_evag_xml_parser_and_xxe_defusal() -> None:
    """Flattens ballot_rules & election_offices XMLs and fails closed on DOCTYPE/ENTITY."""
    offices_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <ElectionOffices state="AL">
      <ElectionOffice id="1">
        <OfficeName>Autauga County Board of Registrars</OfficeName>
        <County>Autauga</County>
        <MailingAddress>
          <Street>135 N Court St</Street>
          <City>Prattville</City>
          <Zip>36067</Zip>
        </MailingAddress>
        <Phone>334-358-6740</Phone>
        <Email></Email>
      </ElectionOffice>
      <ElectionOffice id="2">
        <OfficeName>Baldwin County Board of Registrars</OfficeName>
        <County>Baldwin</County>
        <MailingAddress>
          <Street>220 Courthouse Sq</Street>
          <City>Bay Minette</City>
          <Zip>36507</Zip>
        </MailingAddress>
        <Phone>251-937-0244</Phone>
      </ElectionOffice>
    </ElectionOffices>
    """
    df_off = parse_fvap_evag_xml_bytes(
        gzip.compress(offices_xml),
        source_r2_key="raw/fvap/al_election_offices.xml.gz",
        source_sha256="sha_al",
    )
    assert len(df_off) == 2
    assert set(df_off["state_abbr"]) == {"AL"}
    assert set(df_off["evag_doc_type"]) == {"election_offices"}
    assert "mailing_address_street" in df_off.columns
    assert df_off.loc[0, "county"] == "Autauga"
    assert pd.isna(df_off.loc[0, "email"]) if "email" in df_off.columns else True

    rules_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <BallotRules>
      <BallotRule category="Registration">
        <VoterType>Military</VoterType>
        <DeadlineDays>22</DeadlineDays>
        <OnlineAllowed>Yes</OnlineAllowed>
      </BallotRule>
      <BallotRule category="BallotReturn">
        <VoterType>Overseas</VoterType>
        <DeadlineDays>0</DeadlineDays>
        <OnlineAllowed>No</OnlineAllowed>
      </BallotRule>
    </BallotRules>
    """
    df_rules = parse_fvap_evag_xml_bytes(
        rules_xml,
        source_r2_key="raw/fvap/va_ballot_rules.xml",
        source_sha256="sha_va",
    )
    assert len(df_rules) == 2
    assert set(df_rules["state_abbr"]) == {"VA"}
    assert set(df_rules["evag_doc_type"]) == {"ballot_rules"}
    assert list(df_rules["voter_type"]) == ["Military", "Overseas"]

    # Negative controls: XXE / Billion Laughs ENTITY & DOCTYPE MUST fail closed.
    xxe_payload = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b"<BallotRules><BallotRule><Note>&xxe;</Note></BallotRule></BallotRules>"
    )
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        parse_fvap_evag_xml_bytes(xxe_payload, source_r2_key="raw/fvap/xxe.xml")


# ---------------------------------------------------------------------------
# 6. JSON/ENR: GetElectionInfo/appConfig, AR/MO FullDataFile, VT ENR,
#    Big Local explosion, recursive nested unnesting
# ---------------------------------------------------------------------------


def test_enr_config_metadata_and_ar_mo_tally_and_vt_electionresults() -> None:
    """Handles GetElectionInfo/appConfig cleanly and parses AR/MO FullDataFile + VT ENR."""
    app_cfg = json.dumps(
        {"apiUrl": "https://results.enr.clarity/api", "defaultElectionId": 42}
    ).encode()
    assert (
        classify_json_payload(app_cfg, r2_key="raw/ar_tally_enr/appConfig.json")
        == "control_metadata"
    )
    assert parse_tally_enr_json(app_cfg, source_r2_key="raw/ar_tally_enr/appConfig.json").empty

    get_info = json.dumps(
        {
            "ElectionInfo": {
                "ElectionId": 10,
                "ElectionName": "2024 General",
                "ElectionDate": "2024-11-05",
            }
        }
    ).encode()
    assert (
        classify_json_payload(get_info, r2_key="raw/mo_tally_enr/GetElectionInfo.json")
        == "control_metadata"
    )
    assert parse_tally_enr_json(
        get_info, source_r2_key="raw/mo_tally_enr/GetElectionInfo.json"
    ).empty

    # AR/MO Tally FullDataFile with BOTH statewide Choices AND nested CountyResults.
    tally_full = {
        "FullDataFile": {
            "ElectionData": {
                "ElectionName": "2024 General Election",
                "ElectionDate": "2024-11-05",
                "StateName": "Missouri",
            },
            "ContestData": [
                {
                    "ContestId": "1",
                    "ContestName": "Governor",
                    "VoteFor": 1,
                    "Choices": [
                        {
                            "ChoiceId": "10",
                            "ChoiceName": "Jane Doe",
                            "Party": "DEM",
                            "TotalVotes": 300,
                            "VoteTypes": [
                                {"Name": "Early", "Votes": 100},
                                {"Name": "Election Day", "Votes": 200},
                            ],
                        }
                    ],
                    "CountyResults": [
                        {
                            "CountyName": "Boone County",
                            "Choices": [
                                {
                                    "ChoiceId": "10",
                                    "ChoiceName": "Jane Doe",
                                    "Party": "DEM",
                                    "TotalVotes": 180,
                                }
                            ],
                        },
                        {
                            "CountyName": "Cole County",
                            "Choices": [
                                {
                                    "ChoiceId": "10",
                                    "ChoiceName": "Jane Doe",
                                    "Party": "DEM",
                                    "TotalVotes": 120,
                                }
                            ],
                        },
                    ],
                }
            ],
        }
    }
    raw_tally = json.dumps(tally_full).encode()
    assert (
        classify_json_payload(raw_tally, r2_key="raw/mo_tally_enr/FullDataFile.json") == "tally_enr"
    )
    df_mo = parse_tally_enr_json(
        raw_tally, source_r2_key="raw/mo_tally_enr/FullDataFile.json", state_abbr="MO"
    )
    assert list(df_mo.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert reconcile_vote_type_totals(df_mo) == []
    # Statewide summary rows: is_summary=True; county rows: is_summary=False (no double-count).
    sw_rows = df_mo[df_mo["jurisdiction_level"] == "statewide"]
    cty_rows = df_mo[df_mo["jurisdiction_level"] == "county"]
    assert len(sw_rows) == 2 and bool(sw_rows["is_summary"].all()) is True
    assert len(cty_rows) == 2 and bool((~cty_rows["is_summary"]).all()) is True
    assert int(cty_rows["votes"].sum()) == 300

    # Vermont SOS electionresults JSON (nested offices + statewide + towns).
    vt_payload = {
        "electionName": "2024 Vermont General Election",
        "electionDate": "2024-11-05",
        "offices": [
            {
                "office_id": "GOV",
                "office_name": "Governor",
                "candidates": [
                    {
                        "candidate_id": "1",
                        "candidate_name": "Phil Scott",
                        "party": "REP",
                        "votes": 500,
                    }
                ],
                "towns": [
                    {
                        "town_name": "Burlington",
                        "county_name": "Chittenden",
                        "candidates": [
                            {
                                "candidate_id": "1",
                                "candidate_name": "Phil Scott",
                                "party": "REP",
                                "votes": 300,
                            }
                        ],
                    },
                    {
                        "town_name": "Montpelier",
                        "county_name": "Washington",
                        "candidates": [
                            {
                                "candidate_id": "1",
                                "candidate_name": "Phil Scott",
                                "party": "REP",
                                "votes": 200,
                            }
                        ],
                    },
                ],
            }
        ],
    }
    vt_gz = gzip.compress(json.dumps(vt_payload).encode("utf-8"))
    assert (
        classify_json_payload(vt_gz, r2_key="raw/vt_electionresults/vt_2024.json.gz") == "tally_enr"
    )
    df_vt = parse_tally_enr_json(
        vt_gz, source_r2_key="raw/vt_electionresults/vt_2024.json.gz", state_abbr="VT"
    )
    assert list(df_vt.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert set(df_vt["state_abbr"]) == {"VT"}
    assert bool(df_vt.loc[df_vt["jurisdiction_level"] == "statewide", "is_summary"].all()) is True
    vt_local = df_vt[df_vt["jurisdiction_level"] == "local"]
    assert set(vt_local["jurisdiction_name"]) == {"Burlington", "Montpelier"}
    assert bool((~vt_local["is_summary"]).all()) is True
    assert int(vt_local["votes"].sum()) == 500

    # Also verify direct parse_vt_electionresults_json on flat list with Total rollup.
    vt_flat = [
        {
            "office": "Governor",
            "town": "Total",
            "candidate": "Phil Scott",
            "party": "R",
            "votes": 500,
        },
        {
            "office": "Governor",
            "town": "Burlington",
            "candidate": "Phil Scott",
            "party": "R",
            "votes": 300,
        },
        {
            "office": "Governor",
            "town": "Montpelier",
            "candidate": "Phil Scott",
            "party": "R",
            "votes": 200,
        },
    ]
    df_vt_flat = parse_vt_electionresults_json(
        vt_flat, source_r2_key="raw/vt_electionresults/flat.json"
    )
    assert int(df_vt_flat.loc[~df_vt_flat["is_summary"], "votes"].sum()) == 500
    assert (
        bool(df_vt_flat.loc[df_vt_flat["jurisdiction_level"] == "statewide", "is_summary"].all())
        is True
    )


def test_explode_big_local_election_results_and_nested_unwrap() -> None:
    """Explodes big_local_election_results (dict + multi-row JSON strings) and nested wrappers."""
    big_local_snapshot = {
        "scraped_datetime": "2024-11-06T03:00:00Z",
        "election": json.dumps({"state": "CA", "election_date": "2024-11-05", "type": "general"}),
        "races": json.dumps(
            [
                {
                    "race_id": "r1",
                    "race_name": "U.S. Senate",
                    "precincts_reporting": 500,
                    "candidates": [
                        {
                            "candidate_name": "Adam Schiff",
                            "party": "DEM",
                            "votes": 50000,
                            "pct": 58.5,
                        },
                        {
                            "candidate_name": "Steve Garvey",
                            "party": "REP",
                            "votes": 35470,
                            "pct": 41.5,
                        },
                    ],
                }
            ]
        ),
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
    raw_bl = json.dumps(big_local_snapshot).encode()
    assert classify_json_payload(raw_bl, r2_key="raw/big_local/ca_2024.json") == "tabular"
    df_bl = parse_structured_json_table(raw_bl, source_r2_key="raw/big_local/ca_2024.json")
    assert len(df_bl) == 4
    assert set(df_bl["scraped_datetime"]) == {"2024-11-06T03:00:00Z"}
    assert set(df_bl["election_state"]) == {"CA"}
    assert set(df_bl["election_date"]) == {"2024-11-05"}
    assert set(df_bl["candidate_name"]) == {"Adam Schiff", "Steve Garvey", "Yes", "No"}
    assert set(df_bl["race_name"]) == {"U.S. Senate", "Prop 36"}

    # Multi-row tabular DataFrame input to explode_big_local_election_results
    df_in = pd.DataFrame([big_local_snapshot, big_local_snapshot])
    df_exp = explode_big_local_election_results(df_in, source_r2_key="raw/big_local/multi.json")
    assert len(df_exp) == 8

    # Enhanced recursive _try_unwrap_singleton_row on nested map-of-records (>12 KiB!)
    de_totalv = {
        "updated": "2024-11-05T14:00:00Z",
        "state": "DE",
        "traffic": {
            f"SITE_{i:03d}": {
                "name": f"Polling Place {i}",
                "wait_minutes": i % 30,
                "notes": "x" * 120,
            }
            for i in range(120)
        },
    }
    df_de = parse_structured_json_table(de_totalv, source_r2_key="raw/de_totalv/traffic.json")
    assert len(df_de) == 120
    assert set(df_de["state"]) == {"DE"}
    assert "SITE_000" in set(df_de["record_key"])

    # Deeply nested wrapper dict (suffolk_ny / tn_shelby shape)
    deep_wrapper = {
        "agency": "Shelby County",
        "payload": {
            "envelope": {
                "polling_sites": [
                    {"site_id": f"S{i}", "address": f"{i} Main St", "desc": "y" * 120}
                    for i in range(100)
                ]
            }
        },
    }
    df_deep = parse_structured_json_table(deep_wrapper, source_r2_key="raw/tn_shelby/sites.json")
    assert len(df_deep) == 100
    assert set(df_deep["agency"]) == {"Shelby County"}

    # Negative control: genuine unstructured 1-row oversized blob still fails closed!
    oversized_single = {"meta": "opaque", "blob": {"raw": "x" * 12_000}}
    with pytest.raises(ValueError, match="oversized_single_row_json_blob"):
        parse_structured_json_table(oversized_single, source_r2_key="raw/other/opaque.json")


# ---------------------------------------------------------------------------
# 7. GeoPackage (.gpkg / .gpkg.gz) DuckDB Spatial Parser
# ---------------------------------------------------------------------------


def test_parse_geopackage_features_reprojects_gpkg_gz_and_preserves_layers(tmp_path: Path) -> None:
    """Parses .gpkg/.gpkg.gz via DuckDB ST_Read_Meta, reprojects EPSG:3857->4326, tracks layer."""
    gpkg_path = tmp_path / "va_precincts.gpkg"
    con = duckdb.connect(":memory:")
    try:
        con.execute("LOAD spatial; SET geometry_always_xy = true;")
        # Arlington / Richmond VA coordinates in EPSG:3857 Web Mercator:
        # (-77.1, 38.88) -> (-8582734.5, 4704480.2)
        con.execute(
            f"""
            COPY (
                SELECT 1 AS fid, 'VA01' AS geoid, 'Arlington' AS county,
                       ST_Point(-8582734.5, 4704480.2) AS geom
                UNION ALL
                SELECT 2 AS fid, 'VA02' AS geoid, 'Richmond' AS county,
                       ST_Point(-8620000.0, 4514000.0) AS geom
            ) TO '{gpkg_path}'
            WITH (FORMAT GDAL, DRIVER 'GPKG', LAYER_NAME 'precincts_3857', SRS 'EPSG:3857');
            """
        )
    finally:
        con.close()

    gpkg_gz_path = tmp_path / "va_precincts.gpkg.gz"
    gpkg_gz_bytes = gzip.compress(gpkg_path.read_bytes())
    gpkg_gz_path.write_bytes(gpkg_gz_bytes)

    for inp in (gpkg_path, gpkg_gz_path, gpkg_gz_bytes):
        df = parse_geopackage_features(
            inp,
            source_r2_key="raw/gis/va/va_precincts.gpkg.gz",
            source_sha256="sha_va_gpkg",
        )
        assert list(df.columns) == list(GEOJSON_FEATURES_COLUMNS)
        assert len(df) == 2
        assert bool(df["coords_valid"].all()) is True
        assert math.isclose(float(df.loc[0, "centroid_lon"]), -77.1, abs_tol=0.05)
        assert math.isclose(float(df.loc[0, "centroid_lat"]), 38.88, abs_tol=0.05)
        bbox_check = validate_state_bbox(df, state_abbr="VA")
        assert bbox_check["valid"] is True
        props0 = json.loads(df.loc[0, "properties_json"])
        assert props0["_gpkg_layer"] == "precincts_3857"
        assert props0["county"] == "Arlington"


# ---------------------------------------------------------------------------
# 8. Audit: LegiScan 1-row & multi-row JSON-blob allowlist + non-LegiScan P0
# ---------------------------------------------------------------------------


def test_audit_legiscan_json_blob_allowlist_and_non_legiscan_p0(tmp_path: Path) -> None:
    """LegiScan JSON-blob tables (1-row and multi-row) are allowlisted; non-LegiScan stays P0."""
    big_json = json.dumps({"bill_id": 1, "texts": ["t" * 200 for _ in range(80)]})
    assert len(big_json.encode("utf-8")) > 10_240

    # 1. LegiScan 1-row table matched via arch_tab_legiscan filename -> 0 P0!
    leg_root = tmp_path / "legiscan_ok"
    tab_dir = leg_root / "tabular"
    tab_dir.mkdir(parents=True)
    pd.DataFrame({"bill_json": [big_json], "_source_group": ["archive"]}).to_parquet(
        tab_dir / "arch_tab_legiscan_1row.parquet", index=False
    )
    # 2. LegiScan 1-row table matched via _source_group='legiscan' -> 0 P0!
    pd.DataFrame({"bill_json": [big_json], "_source_group": ["legiscan"]}).to_parquet(
        tab_dir / "other_name_1row.parquet", index=False
    )
    # 3. LegiScan multi-row table (5 rows) -> 0 P1!
    pd.DataFrame({"bill_json": [big_json] * 5, "_source_group": ["legiscan"] * 5}).to_parquet(
        tab_dir / "arch_tab_legiscan_5row.parquet", index=False
    )
    rep_leg = audit_silver_directory(leg_root, require_receipts=False)
    assert not any(f["gate"] == "tabular_oversized_json_blob_row" for f in rep_leg["p0_failures"])
    assert not any(w["gate"] == "tabular_multirow_json_blob" for w in rep_leg["p1_warnings"])

    # 4. Planted negative control: non-LegiScan 1-row blob MUST still fail P0!
    bad_root = tmp_path / "non_legiscan_bad"
    bad_tab = bad_root / "tabular"
    bad_tab.mkdir(parents=True)
    pd.DataFrame({"payload": [big_json], "_source_group": ["other_source"]}).to_parquet(
        bad_tab / "random_1row_blob.parquet", index=False
    )
    rep_bad = audit_silver_directory(bad_root, require_receipts=False)
    assert any(f["gate"] == "tabular_oversized_json_blob_row" for f in rep_bad["p0_failures"])


def test_audit_gate2_receipt_documented_provenance(tmp_path: Path) -> None:
    """Gate 2 passes full documented provenance and fails closed on missing required fields."""
    sample_df = pd.DataFrame({"county": ["Adams", "Baker"], "votes": [100, 200]})

    # 1. Valid silver_receipt.v2 with source_urls, raw_sha256, adapter_id, parser_version, remap.
    ok_root = tmp_path / "prov_ok"
    ok_tab = ok_root / "tabular"
    ok_tab.mkdir(parents=True)
    ok_pq = ok_tab / "clean.parquet"
    sample_df.to_parquet(ok_pq, index=False)
    (ok_tab / "clean.parquet.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "adapter_id": "tabular_csv_strict",
                "parser_version": "1.2.0",
                "source_urls": ["https://example.gov/results.csv"],
                "raw_sha256": {"raw/co/results.csv": "a" * 64},
                "extra_meta": {
                    "remapped_from_r2_key": "raw/old/results.csv",
                    "remap_reason": "state_folder_corrected",
                },
            }
        ),
        encoding="utf-8",
    )
    rep_ok = audit_silver_directory(
        ok_root, require_receipts=True, require_documented_provenance=True
    )
    assert rep_ok["verdict"] == "PASS"
    assert not any(
        f["gate"] == "receipt_missing_documented_provenance" for f in rep_ok["p0_failures"]
    )

    # 2. Missing source_urls -> P0 receipt_missing_documented_provenance.
    no_url_root = tmp_path / "prov_no_urls"
    no_url_tab = no_url_root / "tabular"
    no_url_tab.mkdir(parents=True)
    sample_df.to_parquet(no_url_tab / "missing_url.parquet", index=False)
    (no_url_tab / "missing_url.parquet.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v1",
                "source_urls": [],
                "raw_sha256": {"raw/co/results.csv": "a" * 64},
            }
        ),
        encoding="utf-8",
    )
    rep_no_url = audit_silver_directory(
        no_url_root, require_receipts=True, require_documented_provenance=True
    )
    p0_url = [
        f for f in rep_no_url["p0_failures"] if f["gate"] == "receipt_missing_documented_provenance"
    ]
    assert len(p0_url) == 1
    assert "source_urls" in p0_url[0]["missing"]

    # 3. silver_receipt.v2 missing adapter_id and parser_version -> P0.
    v2_root = tmp_path / "prov_v2_missing"
    v2_tab = v2_root / "tabular"
    v2_tab.mkdir(parents=True)
    sample_df.to_parquet(v2_tab / "v2_bad.parquet", index=False)
    (v2_tab / "v2_bad.parquet.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "source_urls": ["https://example.gov/results.csv"],
                "raw_sha256": {"raw/co/results.csv": "a" * 64},
            }
        ),
        encoding="utf-8",
    )
    rep_v2 = audit_silver_directory(
        v2_root, require_receipts=True, require_documented_provenance=True
    )
    p0_v2 = [
        f for f in rep_v2["p0_failures"] if f["gate"] == "receipt_missing_documented_provenance"
    ]
    assert len(p0_v2) == 1
    assert {"adapter_id", "parser_version"}.issubset(set(p0_v2[0]["missing"]))

    # 4. S1 remap receipt with remapped_from_r2_key but missing remap_reason -> P0 (always on).
    remap_root = tmp_path / "prov_remap_missing"
    remap_tab = remap_root / "tabular"
    remap_tab.mkdir(parents=True)
    sample_df.to_parquet(remap_tab / "remap_bad.parquet", index=False)
    (remap_tab / "remap_bad.parquet.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v1",
                "source_urls": ["https://example.gov/results.csv"],
                "raw_sha256": {"raw/co/results.csv": "a" * 64},
                "extra_meta": {"remapped_from_r2_key": "raw/old/results.csv"},
            }
        ),
        encoding="utf-8",
    )
    rep_remap = audit_silver_directory(remap_root, require_receipts=True)
    p0_remap = [
        f for f in rep_remap["p0_failures"] if f["gate"] == "receipt_missing_documented_provenance"
    ]
    assert len(p0_remap) == 1
    assert "remap_reason" in p0_remap[0]["missing"]

    # 5. CLI flag --require-documented-provenance parses cleanly.
    parsed_args = build_parser().parse_args(
        [
            "--silver-root",
            str(ok_root),
            "--out",
            str(tmp_path / "audit.json"),
            "--require-documented-provenance",
        ]
    )
    assert parsed_args.require_documented_provenance is True


# ---------------------------------------------------------------------------
# 9. FF-Adapters Dual-Review & Cross-Stream Regression Controls
# ---------------------------------------------------------------------------


def test_ff_tabular_utf16_xxe_bounded_gz_and_lossless_quote_recovery() -> None:
    """Blocks UTF-16 XXE/DTD, bounds .gz decompression, and enforces bad_rows==0 recovery."""
    xxe_xml = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        "<BallotRules><BallotRule><Note>&xxe;</Note></BallotRule></BallotRules>"
    )
    for enc in ("utf-16", "utf-16-le", "utf-16-be"):
        with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
            parse_fvap_evag_xml_bytes(xxe_xml.encode(enc), source_r2_key=f"raw/fvap/xxe_{enc}.xml")

    # Bounded .gz decompression fails closed on oversized gzip payload in XML and CSV readers.
    big_xml = (
        b"<BallotRules>" + (b"<BallotRule><Note>A</Note></BallotRule>" * 50) + b"</BallotRules>"
    )
    with pytest.raises(ValueError, match="decompressed_gzip_size_exceeded"):
        parse_fvap_evag_xml_bytes(
            gzip.compress(big_xml),
            source_r2_key="raw/fvap/bomb.xml.gz",
            max_decompressed_bytes=128,
        )

    big_csv = "a,b\n" + ("1,2\n" * 100)
    with pytest.raises(ValueError, match="decompressed_gzip_size_exceeded"):
        read_csv_bytes_strict(
            gzip.compress(big_csv.encode("utf-8")),
            r2_key="raw/tabular/bomb.csv.gz",
            max_decompressed_bytes=64,
        )

    # Quote recovery MUST enforce bad_rows == 0 (never drop rows even when max_bad_rows > 0).
    broken_and_ragged = (
        "county,candidate,votes\n"
        'Wake,"John "Jack" Smith",120\n'
        "Durham,Jane Doe,95\n"
        "Orange,MissingCol\n"
        "Chatham,MissingCol2\n"
    )
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded"):
        read_csv_text_strict(
            broken_and_ragged,
            r2_key="raw/nc/broken_and_ragged.csv",
            max_bad_rows=1,
        )


def test_ff_normalize_empty_strings_precision_arrow_string_categorical_and_dups() -> None:
    """Preserves >53-bit ints, Arrow string schema on all-blank cols, Categoricals, & dup cols."""
    big_int = 1234567890123456789  # > 2^53 (float64 would corrupt low bits)
    df_in = pd.DataFrame(
        {
            "int_id": pd.Series([big_int, "", 3], dtype=object),
            "str_id": pd.Series(["12345678901234567890123", "", "42"], dtype=object),
            "all_blank": pd.Series(["", "   ", ""], dtype=object),
            "cat_col": pd.Categorical(["a", "", "b"]),
            "cat_all_blank": pd.Categorical(["", "   ", ""]),
        }
    )
    out = normalize_empty_strings_to_null(df_in)
    assert out["int_id"].dtype == object
    assert out.loc[0, "int_id"] == big_int
    assert out.loc[1, "int_id"] is None
    assert out.loc[2, "int_id"] == 3

    tbl = pa.Table.from_pandas(out, preserve_index=False)
    assert pa.types.is_integer(tbl.schema.field("int_id").type)
    assert tbl.column("int_id").to_pylist() == [big_int, None, 3]
    assert pa.types.is_string(tbl.schema.field("str_id").type)
    assert tbl.column("str_id").to_pylist() == ["12345678901234567890123", None, "42"]
    assert pa.types.is_string(tbl.schema.field("all_blank").type)
    assert tbl.column("all_blank").null_count == 3
    assert tbl.column("cat_col").to_pylist() == ["a", None, "b"]
    assert pa.types.is_string(tbl.schema.field("cat_all_blank").type)
    assert tbl.column("cat_all_blank").null_count == 3

    # Duplicate column names survive cleanly via positional iloc iteration.
    df_dup = pd.DataFrame([["", "keep"], ["  ", ""]], columns=["dup", "dup"])
    out_dup = normalize_empty_strings_to_null(df_dup)
    assert list(out_dup.columns) == ["dup", "dup"]
    assert pd.isna(out_dup.iloc[0, 0]) and pd.isna(out_dup.iloc[1, 0])
    assert out_dup.iloc[0, 1] == "keep" and pd.isna(out_dup.iloc[1, 1])


def test_ff_sparse_header_not_silently_dropped_by_banner_stripper() -> None:
    """Explicit has_header=True never strips Row 0; auto-detect preserves valid sparse headers."""
    sparse_header_csv = (
        "County,Precinct,,\nAdams,P01,Democrat,Primary\nBaker,P02,Republican,Primary\n"
    )
    cleaned, cstats = strip_all_blank_csv_rows_and_banner(sparse_header_csv, delimiter=",")
    assert cstats["banner_rows_stripped"] == 0
    assert cleaned.startswith("County,Precinct,,")

    df_auto, st_auto = read_csv_text_strict(sparse_header_csv, r2_key="raw/test/sparse_hdr.csv")
    assert len(df_auto) == 2
    assert st_auto["banner_rows"] == 0
    assert list(df_auto.columns[:2]) == ["County", "Precinct"]
    assert df_auto.loc[0, "County"] == "Adams"

    # Non-semantic sparse header above non-repeating all-text data rows also stays intact.
    sparse_non_sem_csv = (
        "Region,Label,,\nAdams,P01,Democrat,General\nBaker,P02,Republican,Primary\n"
    )
    df_auto2, st_auto2 = read_csv_text_strict(
        sparse_non_sem_csv, r2_key="raw/test/sparse_non_sem.csv"
    )
    assert len(df_auto2) == 2
    assert st_auto2["banner_rows"] == 0
    assert list(df_auto2.columns[:2]) == ["Region", "Label"]

    # Explicit has_header=True must NEVER strip Row 0 even when Row 0 looks banner-like.
    banner_like_csv = (
        "Election Date,11/03/2026,,,,\n"
        "County,Precinct,Early,Mail,Provisional,Total\n"
        "Adams,P01,100,50,5,155\n"
    )
    df_explicit, st_explicit = read_csv_text_strict(
        banner_like_csv, r2_key="raw/test/explicit_hdr.csv", has_header=True
    )
    assert st_explicit["banner_rows"] == 0
    assert list(df_explicit.columns[:2]) == ["Election Date", "11/03/2026"]
    assert len(df_explicit) == 2


def test_ff_big_local_drop_cols_scrubs_json_stringified_pii() -> None:
    """drop_cols=['user_ip'] strips user_ip AND election_user_ip from stringified JSON cells."""
    snap = {
        "scraped_datetime": "2024-11-06T03:00:00Z",
        "user_ip": "203.0.113.10",
        "election": json.dumps(
            {"state": "CA", "election_date": "2024-11-05", "user_ip": "203.0.113.11"}
        ),
        "races": json.dumps(
            [
                {
                    "race_id": "r1",
                    "race_name": "U.S. Senate",
                    "user_ip": "203.0.113.12",
                    "candidates": [
                        {
                            "candidate_name": "Adam Schiff",
                            "party": "DEM",
                            "votes": 50000,
                            "pct": 58.5,
                            "user_ip": "203.0.113.13",
                        }
                    ],
                }
            ]
        ),
        "ballot_measures": json.dumps(
            [
                {
                    "measure_name": "Prop 36",
                    "user_ip": "203.0.113.14",
                    "yes_votes": 60000,
                    "no_votes": 25000,
                }
            ]
        ),
    }
    for df in (
        parse_structured_json_table(
            json.dumps(snap).encode("utf-8"),
            source_r2_key="raw/big_local/ca_pii.json",
            drop_cols=["user_ip"],
        ),
        explode_big_local_election_results(
            pd.DataFrame([snap]),
            source_r2_key="raw/big_local/ca_pii.json",
            drop_cols=["user_ip"],
        ),
    ):
        assert not df.empty
        cols_low = {c.lower() for c in df.columns}
        assert "user_ip" not in cols_low
        assert "election_user_ip" not in cols_low
        assert "203.0.113" not in df.to_json()


def test_ff_tally_enr_no_double_counting_bare_counties_and_missing_contest_id() -> None:
    """Checks C/D/E: Choices+Counties, ContestData+CountyData w/o ContestId or 'County' suffix."""
    # Check C: direct Choices + nested Counties with bare county names & no StateName.
    payload_c = {
        "Contests": [
            {
                "ContestName": "U.S. Senator",
                "Choices": [{"ChoiceName": "Alice", "TotalVotes": 500}],
                "Counties": [
                    {"Name": "Pulaski", "Choices": [{"ChoiceName": "Alice", "TotalVotes": 320}]},
                    {"Name": "Boone", "Choices": [{"ChoiceName": "Alice", "TotalVotes": 180}]},
                ],
            }
        ]
    }
    df_c = parse_tally_enr_json(
        payload_c, source_r2_key="raw/ar_tally_enr/check_c.json", state_abbr="AR"
    )
    sw_c = df_c[df_c["jurisdiction_level"] == "statewide"]
    cty_c = df_c[df_c["jurisdiction_level"] == "county"]
    assert len(sw_c) == 1 and bool(sw_c["is_summary"].all()) is True
    assert len(cty_c) == 2 and bool((~cty_c["is_summary"]).all()) is True
    assert int(df_c.loc[~df_c["is_summary"], "votes"].sum()) == 500

    # Check D: root ContestData + root CountyData with bare county names AND omitted ContestId.
    payload_d = {
        "FullDataFile": {
            "ElectionData": {
                "ElectionName": "2024 General",
                "ElectionDate": "2024-11-05",
            },
            "ContestData": [
                {
                    "ContestName": "Governor",
                    "Choices": [{"ChoiceName": "Jane Doe", "TotalVotes": 300}],
                }
            ],
            "CountyData": [
                {
                    "CountyName": "Pulaski",
                    "Contests": [
                        {
                            "ContestName": "Governor",
                            "Choices": [{"ChoiceName": "Jane Doe", "TotalVotes": 180}],
                        }
                    ],
                },
                {
                    "CountyName": "Arkansas",
                    "Contests": [
                        {
                            "ContestName": "Governor",
                            "Choices": [{"ChoiceName": "Jane Doe", "TotalVotes": 120}],
                        }
                    ],
                },
            ],
        }
    }
    df_d = parse_tally_enr_json(
        payload_d, source_r2_key="raw/ar_tally_enr/check_d.json", state_abbr="AR"
    )
    sw_d = df_d[df_d["jurisdiction_level"] == "statewide"]
    cty_d = df_d[df_d["jurisdiction_level"] == "county"]
    assert len(sw_d) == 1 and bool(sw_d["is_summary"].all()) is True
    # "Arkansas" inside CountyData stays county (not misclassified as statewide!).
    assert set(cty_d["jurisdiction_name"]) == {"Pulaski", "Arkansas"}
    assert bool((~cty_d["is_summary"]).all()) is True
    assert int(df_d.loc[~df_d["is_summary"], "votes"].sum()) == 300

    # Check E: JurisdictionName matching full state name for state_abbr ("Missouri" for "MO").
    payload_e = {
        "ContestData": [
            {
                "ContestId": "GOV",
                "ContestName": "Governor",
                "JurisdictionName": "Missouri",
                "Choices": [{"ChoiceName": "Jane Doe", "TotalVotes": 400}],
            }
        ],
        "CountyResults": [
            {
                "CountyName": "Boone",
                "Contests": [
                    {
                        "ContestId": "GOV",
                        "ContestName": "Governor",
                        "Choices": [{"ChoiceName": "Jane Doe", "TotalVotes": 400}],
                    }
                ],
            }
        ],
    }
    df_e = parse_tally_enr_json(
        payload_e, source_r2_key="raw/mo_tally_enr/check_e.json", state_abbr="MO"
    )
    sw_e = df_e[df_e["jurisdiction_level"] == "statewide"]
    assert len(sw_e) == 1 and bool(sw_e["is_summary"].all()) is True
    assert int(df_e.loc[~df_e["is_summary"], "votes"].sum()) == 400


def test_ff_vt_enr_no_results_double_count_county_grain_and_gz_cap() -> None:
    """VT parser skips duplicate 'results' when 'towns' exist, preserves county grain, caps .gz."""
    vt_both = {
        "electionName": "2024 VT General",
        "offices": [
            {
                "office_id": "GOV",
                "office_name": "Governor",
                "candidates": [{"candidate_name": "Phil Scott", "party": "REP", "votes": 500}],
                "towns": [
                    {
                        "town_name": "Burlington",
                        "candidates": [{"candidate_name": "Phil Scott", "votes": 300}],
                    },
                    {
                        "town_name": "Montpelier",
                        "candidates": [{"candidate_name": "Phil Scott", "votes": 200}],
                    },
                ],
                # Duplicate generic "results" bucket MUST be ignored because "towns" yielded rows!
                "results": [
                    {
                        "town_name": "Burlington",
                        "candidates": [{"candidate_name": "Phil Scott", "votes": 300}],
                    },
                    {
                        "town_name": "Montpelier",
                        "candidates": [{"candidate_name": "Phil Scott", "votes": 200}],
                    },
                ],
            }
        ],
    }
    df_both = parse_vt_electionresults_json(
        vt_both, source_r2_key="raw/vt_electionresults/no_dup.json"
    )
    non_sum = df_both[~df_both["is_summary"]]
    assert len(non_sum) == 2
    assert int(non_sum["votes"].sum()) == 500

    # When only "results" exists with county records, check county_name/county BEFORE name.
    vt_county_results = {
        "electionName": "2024 VT General",
        "offices": [
            {
                "office_name": "Governor",
                "results": [
                    {
                        "county_name": "Chittenden",
                        "name": "Chittenden",
                        "candidates": [{"candidate_name": "Phil Scott", "votes": 300}],
                    },
                    {
                        "county": "Washington",
                        "name": "Washington",
                        "candidates": [{"candidate_name": "Phil Scott", "votes": 200}],
                    },
                ],
            }
        ],
    }
    df_cty = parse_vt_electionresults_json(
        vt_county_results, source_r2_key="raw/vt_electionresults/county_results.json"
    )
    assert set(df_cty["jurisdiction_level"]) == {"county"}
    assert set(df_cty["jurisdiction_name"]) == {"Chittenden County", "Washington County"}
    assert int(df_cty["votes"].sum()) == 500

    # Bounded .gz decompression fails closed on oversized gzip payload.
    vt_gz = gzip.compress(json.dumps(vt_both).encode("utf-8"))
    with pytest.raises(ValueError, match="decompressed_gzip_size_exceeded"):
        parse_vt_electionresults_json(
            vt_gz,
            source_r2_key="raw/vt_electionresults/bomb.json.gz",
            max_decompressed_bytes=64,
        )


def test_ff_geopackage_drop_cols_alias_collision_threads_and_gz_cap(tmp_path: Path) -> None:
    """GeoPackage drops PII cols, preserves user '__g' column, clamps threads, and caps .gz."""
    gpkg_path = tmp_path / "pii_and_dunder_g.gpkg"
    con = duckdb.connect(":memory:")
    try:
        con.execute("LOAD spatial; SET geometry_always_xy = true;")
        con.execute(
            f"""
            COPY (
                SELECT 1 AS fid, 'Arlington' AS county, 'keep_user_g' AS "__g",
                       'alice_admin' AS created_user, '198.51.100.7' AS user_ip,
                       ST_Point(-77.1, 38.88) AS geom
            ) TO '{gpkg_path}'
            WITH (FORMAT GDAL, DRIVER 'GPKG', LAYER_NAME 'precincts', SRS 'EPSG:4326');
            """
        )
    finally:
        con.close()

    df = parse_geopackage_features(
        gpkg_path,
        source_r2_key="raw/gis/va/pii_test.gpkg",
        drop_cols=["created_user", "user_ip"],
        threads=0,
    )
    assert len(df) == 1
    assert bool(df["coords_valid"].all()) is True
    props = json.loads(df.loc[0, "properties_json"])
    assert props["county"] == "Arlington"
    assert props["__g"] == "keep_user_g"
    assert "created_user" not in props
    assert "user_ip" not in props

    # Bounded .gpkg.gz streaming decompression fails closed on oversized payload.
    gpkg_gz = gzip.compress(gpkg_path.read_bytes())
    with pytest.raises(ValueError, match="decompressed_gpkg_size_exceeded"):
        parse_geopackage_features(
            gpkg_gz,
            source_r2_key="raw/gis/va/bomb.gpkg.gz",
            max_decompressed_bytes=128,
        )


def test_ff_la_vsap_comma_split_float_unmapped_generic_2col_and_s1_cvr_gate() -> None:
    """Tests LA VSAP comma tokens, float/UNMAPPED guard, 2-col fail-closed, & S1 CVR gate."""
    codes_3col = {
        "1001": ("PRESIDENT", "JOSEPH R. BIDEN", "DEM"),
        "1002": ("PRESIDENT", "DONALD J. TRUMP", "REP"),
        "2001": ("MEASURE J", "YES", ""),
    }
    # 1. Bracketless comma-separated numeric tokens split cleanly.
    cvr_comma = (
        'BoxNumber,Precinct,Selections\nB001,P1,"1001,2001"\nB002,P1,"1002, 2001"\n'
    ).encode("utf-8")
    df_comma = parse_la_vsap_cvr_bytes(
        cvr_comma,
        codes_3col,
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz",
    )
    assert set(df_comma["contest_name"]) == {"PRESIDENT", "MEASURE J"}
    assert int(df_comma["votes"].sum()) == 4

    # 2. Float-formatted unmapped numeric code ("9999.0") fails closed at >5%.
    cvr_float_unmapped = (
        "BoxNumber,Precinct,PRESIDENT\n" + ("B1,P1,1001\n" * 18) + "B99,P1,9999.0\nB100,P1,9998.0\n"
    ).encode("utf-8")
    with pytest.raises(ValueError, match="la_vsap_unmapped_numeric_selections_exceeded"):
        parse_la_vsap_cvr_bytes(
            cvr_float_unmapped,
            codes_3col,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz",
        )

    # 3. Unmapped tokens on generic "Selections" (UNMAPPED_VSAP_CONTEST) count toward >5%.
    cvr_generic_unmapped = (
        "BoxNumber,Precinct,Selections\n"
        + ("B1,P1,1001\n" * 18)
        + "B99,P1,UNKNOWN_CODE_A\nB100,P1,UNKNOWN_CODE_B\n"
    ).encode("utf-8")
    with pytest.raises(ValueError, match="la_vsap_unmapped_numeric_selections_exceeded"):
        parse_la_vsap_cvr_bytes(
            cvr_generic_unmapped,
            codes_3col,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz",
        )

    # 4. 2-col (code, name) codebook on generic "Selections" column MUST raise (not silently drop).
    codes_2col = load_la_vsap_candidate_codes(b"code,name\n1001,JOSEPH R. BIDEN\n")
    with pytest.raises(ValueError, match="la_vsap_missing_contest_name_for_generic_column"):
        parse_la_vsap_cvr_bytes(
            b"BoxNumber,Precinct,Selections\nB1,P1,1001\n",
            codes_2col,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz",
        )

    # 5. Cross-stream S1 Remap Fix in assert_cvr_source_allowed:
    # All 7 S1 remapped CVRs are allowed cleanly.
    s1_allowed_cvrs = (
        "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__lycoming__cvr.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "mclean_not_including_city_of_bloomington__McLean_IL_2022_Primary.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/mi/"
        "Oakland-CVRExport-7-5-2022_09-27-25_AM.zip",
    )
    for rk in s1_allowed_cvrs:
        assert_cvr_source_allowed(rk)

    # Unremapped duplicates, OR dups, encrypted ZIPs, non-CVR remaps, and LA VSAP without codebook
    # remain fail-closed!
    still_blocked = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__clatsop__Nov2020CVR_1.xlsx",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "san_diego__Vote_Cast_2022_GP_San_Diego.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz",
        "raw/fetched-tier-bc/tier4_serp_ar/cvr_mirror/ar_faulkner_2020_manifest.csv",
        "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz",
    )
    for rk in still_blocked:
        with pytest.raises(ValueError, match="quarantined"):
            assert_cvr_source_allowed(rk)

    # LA VSAP allowed only when explicit codebook flag is set.
    assert_cvr_source_allowed(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz",
        allow_la_vsap_codebook=True,
    )

    # Manual review gates (Hubbardton / Pelham) ALWAYS fail closed even with allow_la_vsap_codebook.
    for manual_key in (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/vt/Hubbardton_File_4.zip",
        "raw/fetched-tier-bc/tier4_serp_ma/cvr/ma_pelham_cvr.pdf",
    ):
        with pytest.raises(ValueError, match="manual-review"):
            assert_cvr_source_allowed(manual_key, allow_la_vsap_codebook=True)
