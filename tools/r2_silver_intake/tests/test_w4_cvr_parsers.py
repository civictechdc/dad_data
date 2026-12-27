"""Unit tests for Wave 4 CVR parser fixes (multiline Dominion, ClearBallot, Long, TX, routing)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

import pandas as pd
import pytest

from r2_silver_intake.cli._runner_common import (
    sniff_cvr_format_from_lines,
    sniff_cvr_zip_vendor_format,
)
from r2_silver_intake.cli.normalize_r2_chunked import (
    _aggregate_cvr_delimited_stream,
    _member_looks_like_cvr,
)
from r2_silver_intake.cli.normalize_r2_silver import _effective_silver_route
from r2_silver_intake.intake.adapters.archive_unpacker import (
    inspect_and_classify_zip,
    parse_cvr_zip,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    aggregate_clearballot_1row_csv,
    aggregate_clearballot_2row_csv,
    aggregate_cvr_zip_bytes,
    aggregate_dominion_4row_csv,
    aggregate_dominion_long_csv,
    aggregate_ess_xlsx_cvr,
    aggregate_hart_tx_5col_csv,
    is_non_cvr_summary_or_log_csv,
)


def test_dominion_4row_multiline_quoted_headers_list_and_stream() -> None:
    raw_csv = (
        '"20201103","5.10.50.85",,,,,,,,,\n'
        ',,,,,,,,"President and Vice President\nof the United States\n'
        'Vote for One Party (Vote For=1)","President and Vice President\n'
        'of the United States\nVote for One Party (Vote For=1)"\n'
        ',,,,,,,,"JOSEPH R BIDEN","DONALD J TRUMP"\n'
        '"CvrNumber","TabulatorNum","BatchId","RecordId","ImprintedId",'
        '"CountingGroup","PrecinctPortion","BallotType","DEM","REP"\n'
        "1,201,1,92,201-1-92,Mail,PCT-1,BT-5,1,0\n"
        "2,201,1,93,201-1-93,Mail,PCT-1,BT-5,0,1\n"
        "3,201,1,94,201-1-94,Mail,PCT-1,BT-5,1,0\n"
    )
    lines = raw_csv.splitlines(keepends=True)
    vfmt, delim = sniff_cvr_format_from_lines(lines, r2_key="el_dorado.csv.gz")
    assert vfmt == "dominion_csv_4row"

    for source in (lines, iter(lines)):
        df = aggregate_dominion_4row_csv(
            source,
            source_r2_key="raw/ca/el_dorado.csv.gz",
            delimiter=delim,
        )
        assert int(df["votes"].sum()) == 3
        assert set(df["selection_name"]) == {"JOSEPH R BIDEN", "DONALD J TRUMP"}
        assert "0" not in set(df["selection_name"])
        assert "1" not in set(df["selection_name"])
        assert int(df.loc[df["selection_name"] == "JOSEPH R BIDEN", "votes"].sum()) == 2
        assert set(df["party"]) == {"DEM", "REP"}
        assert all("\n" not in c for c in df["contest_name"])


def test_dominion_4row_chavez_top_reordered_and_tail_sorted() -> None:
    # Chavez 2022 style: [meta_row, version_row, contest_row, choice_row] at top.
    top_reordered = [
        "CvrNumber,TabulatorNum,BatchId,RecordId,ImprintedId,CountingGroup,DEM,REP\n",
        "Chaves 2022 Primary Election,5.4.17.5,,,,,,\n",
        ",,,,,,DEM-GOVERNOR (Vote For=1),REP-GOVERNOR (Vote For=1)\n",
        ",,,,,,MICHELLE LUJAN GRISHAM,MARK RONCHETTI\n",
        "41,958,0,2504,,Early,1,0\n",
        "168,958,0,58853,,Early,0,1\n",
    ]
    vfmt, _ = sniff_cvr_format_from_lines(top_reordered, r2_key="chavez_2022.csv.gz")
    assert vfmt == "dominion_csv_4row"
    df_top = aggregate_dominion_4row_csv(top_reordered, source_r2_key="chavez_2022.csv.gz")
    assert int(df_top["votes"].sum()) == 2
    assert set(df_top["selection_name"]) == {"MICHELLE LUJAN GRISHAM", "MARK RONCHETTI"}
    assert set(df_top["party"]) == {"DEM", "REP"}

    # Chavez 2020 style: data rows first, 4 Dominion header rows sorted to EOF.
    tail_sorted = [
        "34,968,0,385480,,Early,1,0\n",
        "153,968,0,893664,,Early,0,1\n",
        "496,968,0,256937,,Early,1,0\n",
        "520,968,0,76716,,Early,1,0\n",
        "CvrNumber,TabulatorNum,BatchId,RecordId,ImprintedId,CountingGroup,DEM,REP\n",
        "Chaves General 2020,5.4.17.5,,,,,,\n",
        ",,,,,,PRESIDENT (Vote For=1),PRESIDENT (Vote For=1)\n",
        ",,,,,,JOSEPH R BIDEN,DONALD J TRUMP\n",
    ]
    vfmt_tail, _ = sniff_cvr_format_from_lines(tail_sorted, r2_key="chavez_2020.csv.gz")
    assert vfmt_tail == "dominion_csv_4row"
    df_tail = aggregate_dominion_4row_csv(tail_sorted, source_r2_key="chavez_2020.csv.gz")
    assert int(df_tail["votes"].sum()) == 4
    assert int(df_tail.loc[df_tail["selection_name"] == "JOSEPH R BIDEN", "votes"].sum()) == 3
    assert int(df_tail.loc[df_tail["selection_name"] == "DONALD J TRUMP", "votes"].sum()) == 1
    assert "0" not in set(df_tail["selection_name"])


def test_headerless_unlabeled_binary_cvr_rejected_fail_closed() -> None:
    unlabeled = [
        "34,968,0,385480,0,1,0,1,0,1\n",
        "153,968,0,893664,1,0,1,0,1,0\n",
        "496,968,0,256937,0,1,0,0,1,1\n",
        "520,968,0,76716,1,1,0,0,0,1\n",
    ]
    with pytest.raises(ValueError, match="headerless_unlabeled_binary_cvr"):
        aggregate_dominion_4row_csv(unlabeled, source_r2_key="raw/bad/unlabeled.csv")


def test_clearballot_1row_standard_and_portland_rcv() -> None:
    portland_lines = [
        '"RowNumber","BoxID","BoxPosition","BallotID","PrecinctID","BallotStyleID",'
        '"PrecinctStyleName","ScanComputerName","Status","Remade",'
        '"Choice_20_1:City of Portland, Councilor, District 1:1:'
        'Number of Winners 3:Peggy Sue Owens:NON",'
        '"Choice_20_2:City of Portland, Councilor, District 1:2:'
        'Number of Winners 3:Candace Avalos:NON",\n',
        '1,"RCV-0001",1,"RCV-0001+10003",26,3,"4506-1","ScanStation6",0,0,1,0\n',
        '2,"RCV-0001",2,"RCV-0001+10005",32,1,"2804-1","ScanStation6",0,0,0,1\n',
    ]
    df = aggregate_clearballot_1row_csv(portland_lines, source_r2_key="Portland_D1.csv")
    assert set(df["vendor_format"]) == {"clearballot_csv"}
    assert int(df["votes"].sum()) == 2
    assert set(df["selection_name"]) == {"Peggy Sue Owens", "Candace Avalos"}
    assert set(df["party"]) == {"NON"}
    assert "3|rcv_rank_1" in set(df["ballot_type"])
    assert "1|rcv_rank_2" in set(df["ballot_type"])
    assert "0" not in set(df["selection_name"])
    assert "1" not in set(df["selection_name"])


def test_clearballot_2row_hi_and_or_redacted() -> None:
    # HI style: metadata column names on Row 0, blanks on Row 1.
    hi_lines = [
        'CVRNumber,BatchId,RecordId,"Counting Group",Precinct,'
        '"President and Vice President","President and Vice President"\n',
        ',,,,,"(R) TRUMP, Donald J.","(D) HARRIS, Kamala D."\n',
        '1,-1,0,"In Person",48-02VSC,1,0\n',
        '2,-1,0,"In Person",02-01VSC,,1\n',
    ]
    df_hi = aggregate_clearballot_2row_csv(hi_lines, source_r2_key="hi_2024.csv")
    assert set(df_hi["vendor_format"]) == {"clearballot_2row_csv"}
    assert int(df_hi["votes"].sum()) == 2
    assert set(df_hi["selection_name"]) == {"(R) TRUMP, Donald J.", "(D) HARRIS, Kamala D."}
    assert set(df_hi["precinct_name"]) == {"48-02VSC", "02-01VSC"}

    # Coos OR style: blanks on Row 0, metadata names with "(Redacted)" on Row 1.
    or_lines = [
        ',,,,,,,,,,"President and Vice President","President and Vice President"\n',
        "RowNumber,BoxID,BoxPosition,BallotID,PrecinctID (Redacted),BallotStyleID,"
        "PrecinctStyleName (Redacted),ScanComputerName,Status,Remade,"
        '"Donald J Trump / Michael R Pence","Joseph R Biden / Kamala D Harris"\n',
        "1,VBM-1,1,VBM-1+1,,5,,Scan1,0,0,1,0\n",
        "2,VBM-1,2,VBM-1+2,,10,,Scan1,0,0,0,1\n",
    ]
    df_or = aggregate_clearballot_2row_csv(or_lines, source_r2_key="coos_or.csv")
    assert set(df_or["vendor_format"]) == {"clearballot_2row_csv"}
    assert int(df_or["votes"].sum()) == 2
    assert set(df_or["selection_name"]) == {
        "Donald J Trump / Michael R Pence",
        "Joseph R Biden / Kamala D Harris",
    }
    assert "0" not in set(df_or["selection_name"])


def test_dominion_long_format_csv_alpena() -> None:
    lines = [
        "CVRNumber,Tabulator ID,Tabulator Name,Batchid,RecordId,Counting Group,"
        "SessionType,PrecinctPortionId,BallotTypeId,IsCurrent,PaperIndex,"
        "Contest,Candidate,Undervotes,Overvotes,MarkDensity,IsAmbiguous,IsVote\n",
        '1,1,"Alpena Twp Pct 1",0,101,Election Day,ScannedVote,6,6,true,0,'
        "Straight Party Ticket,Republican Party,0,0,60,false,true\n",
        '2,1,"Alpena Twp Pct 1",0,102,Election Day,ScannedVote,6,6,false,0,'
        "Straight Party Ticket,Democratic Party,0,0,98,false,true\n",
        '3,1,"Alpena Twp Pct 1",0,103,Election Day,ScannedVote,6,6,true,0,'
        "Straight Party Ticket,,1,0,0,false,false\n",
        '4,1,"Alpena Twp Pct 1",0,104,Election Day,ScannedVote,6,6,true,0,'
        "Straight Party Ticket,,0,1,0,false,false\n",
        '5,1,"Alpena Twp Pct 1",0,105,Election Day,ScannedVote,6,6,true,0,'
        "Straight Party Ticket,Green Party,0,0,12,false,false\n",
    ]
    df = aggregate_dominion_long_csv(lines, source_r2_key="alpena.csv.gz")
    assert set(df["vendor_format"]) == {"dominion_long_csv"}
    # IsCurrent=false row skipped, IsVote=false unvoted row skipped.
    assert int(df["votes"].sum()) == 3
    assert int(df.loc[df["is_undervote"], "votes"].sum()) == 1
    assert int(df.loc[df["is_overvote"], "votes"].sum()) == 1
    assert int(df.loc[df["selection_name"] == "Republican Party", "votes"].sum()) == 1
    assert "Democratic Party" not in set(df["selection_name"])
    assert "Green Party" not in set(df["selection_name"])


def test_hart_tx_5col_headerless_mclennan_and_montgomery() -> None:
    lines = [
        '"Mayor|| Waco","David Morrow","","9/14/2022  1:57:19PM","Page -1 of 1"\n',
        '"Mayor|| Waco","No Selection","","9/14/2022  1:57:19PM","Page -1 of 1"\n',
        '"President and Vice President","Joseph R. Biden /|Kamala D. Harris","",'
        '"7/25/2022  8:46:15AM","Page -1 of 1"\n',
        '"United States Representative,|District 8","Over Vote","",'
        '"7/25/2022  8:46:15AM","Page -1 of 1"\n',
    ]
    vfmt, _ = sniff_cvr_format_from_lines(lines, r2_key="montgomery.csv")
    assert vfmt == "hart_tx_5col_csv"

    df = aggregate_hart_tx_5col_csv(lines, source_r2_key="montgomery.csv")
    assert set(df["vendor_format"]) == {"hart_tx_5col_csv"}
    assert int(df["votes"].sum()) == 4
    assert int(df.loc[df["is_undervote"], "votes"].sum()) == 1
    assert int(df.loc[df["is_overvote"], "votes"].sum()) == 1
    assert "Joseph R. Biden / Kamala D. Harris" in set(df["selection_name"])
    assert "Mayor|| Waco" in set(df["contest_name"])
    assert not any("/2022" in c for c in df["contest_name"])

    # Also verify streaming path used by normalize_r2_chunked.py
    raw_stream = io.BytesIO("".join(lines).encode("utf-8"))
    df_s = _aggregate_cvr_delimited_stream(
        raw_stream,
        source_r2_key="montgomery.zip",
        source_sha256="abc",
        source_trust="unverified_third_party_mirror",
    )
    assert int(df_s["votes"].sum()) == 4


def test_monroe_skips_auxiliary_worksheet_and_st_croix_drops_analyst_cols(tmp_path: Path) -> None:
    # Monroe: 1 valid dominion_xlsx_4row sheet + 1 auxiliary analyst Worksheet.
    monroe_path = tmp_path / "monroe.xlsx"
    dom_sheet = pd.DataFrame(
        [
            ["Monroe November 2020", "5.5.12.1", "", "", "", "", "", "", "", ""],
            [
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "Straight Party (Vote For=1)",
                "Straight Party (Vote For=1)",
            ],
            ["", "", "", "", "", "", "", "", "Democratic Party", "Republican Party"],
            [
                "CvrNumber",
                "TabulatorNum",
                "BatchId",
                "RecordId",
                "ImprintedId",
                "CountingGroup",
                "PrecinctPortion",
                "BallotType",
                "DEM",
                "REP",
            ],
            ["1", "815", "0", "25310", "", "AV", "La Salle 1E", "BT-84", "1", "0"],
            ["2", "815", "0", "31256", "", "AV", "La Salle 1E", "BT-84", "0", "1"],
        ]
    )
    aux_sheet = pd.DataFrame(
        [
            ["CvrNumber", "TabulatorNum", "Trump", "Biden", "Trump/Biden"],
            ["1", "815", "0", "1", "0"],
            ["2", "815", "1", "0", "1"],
        ]
    )
    with pd.ExcelWriter(monroe_path) as writer:
        dom_sheet.to_excel(writer, sheet_name="CVR_Export", index=False, header=False)
        aux_sheet.to_excel(writer, sheet_name="Worksheet", index=False, header=False)

    df_m = aggregate_ess_xlsx_cvr(monroe_path, source_r2_key="monroe.xlsx")
    assert set(df_m["vendor_format"]) == {"dominion_xlsx_4row"}
    assert int(df_m["votes"].sum()) == 2
    assert set(df_m["selection_name"]) == {"Democratic Party", "Republican Party"}

    # St_Croix: ES&S wide sheet + binary Trump/Biden Vote, Cumulative, and ratio columns.
    sc_path = tmp_path / "st_croix.xlsx"
    sc_df = pd.DataFrame(
        [
            [
                "Cast Vote Record",
                "Precinct",
                "Ballot Style",
                "President / Vice President (152)",
                "Trump Vote",
                "Trump Cumulative",
                "Biden Vote",
                "Biden Cumulative ",
                "Trump/Biden",
                "County Clerk (197)",
            ],
            [
                "1",
                "P1",
                "BS1",
                "Dem Biden / Harris (CND001)",
                "0",
                "0",
                "1",
                "1",
                "0.5",
                "Dem Cindy Campbell (CND023)",
            ],
            [
                "2",
                "P1",
                "BS1",
                "Rep Trump / Pence (CND002)",
                "1",
                "1",
                "0",
                "1",
                "2.6667",
                "Dem Cindy Campbell (CND023)",
            ],
            [
                "3",
                "P1",
                "BS1",
                "Rep Trump / Pence (CND002)",
                "1",
                "2",
                "0",
                "1",
                "1.3333",
                "Dem Cindy Campbell (CND023)",
            ],
        ]
    )
    with pd.ExcelWriter(sc_path) as writer:
        sc_df.to_excel(writer, sheet_name="Marked Sheet", index=False, header=False)

    df_sc = aggregate_ess_xlsx_cvr(sc_path, source_r2_key="st_croix.xlsx")
    assert set(df_sc["contest_name"]) == {
        "President / Vice President (152)",
        "County Clerk (197)",
    }
    assert int(df_sc["votes"].sum()) == 6
    assert "0" not in set(df_sc["selection_name"])
    assert "1" not in set(df_sc["selection_name"])


def test_san_bernardino_nested_zip_and_redaction_sheet_skip(tmp_path: Path) -> None:
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w") as izf:
        izf.writestr(
            "ContestManifest.json",
            json.dumps({"List": [{"Id": 10, "Description": "President"}]}),
        )
        izf.writestr(
            "CandidateManifest.json",
            json.dumps({"List": [{"Id": 101, "Description": "Alice"}]}),
        )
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
        izf.writestr("__MACOSX/._CvrExport_100.json", b"\x00\x05\x16\x07")

    redacted_path = tmp_path / "PrecinctsRedactedFromNov2020CVRReports.xlsx"
    pd.DataFrame([["Precinct", "Precinct Number", "Voters Cast"], ["P1", "100", "2"]]).to_excel(
        redacted_path, index=False, header=False
    )

    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w") as ozf:
        ozf.writestr("Archive 55.zip", inner_buf.getvalue())
        ozf.write(redacted_path, arcname="PrecinctsRedactedFromNov2020CVRReports.xlsx")

    zvfmt = sniff_cvr_zip_vendor_format(outer_buf.getvalue())
    assert zvfmt == "dominion_json_cvr"

    df = aggregate_cvr_zip_bytes(
        outer_buf.getvalue(),
        source_r2_key="raw/ca/san_bernardino.zip",
        vendor_format=zvfmt,
    )
    assert set(df["vendor_format"]) == {"dominion_json_cvr"}
    assert int(df["votes"].sum()) == 1
    assert set(df["contest_name"]) == {"President"}
    assert set(df["selection_name"]) == {"Alice"}

    outer_path = tmp_path / "san_bernardino.zip"
    outer_path.write_bytes(outer_buf.getvalue())
    df2 = parse_cvr_zip(outer_path, source_r2_key="raw/ca/san_bernardino.zip")
    assert int(df2["votes"].sum()) == 1
    assert set(df2["selection_name"]) == {"Alice"}


def test_rla_and_all_11_non_cvr_summary_log_reroutes(tmp_path: Path) -> None:
    # nealmcb RLA sheet must NOT route as CVR.
    rla_sample = (
        "round,audit board,multiplicity,counted,scanner id,audited sample count,min margin\n"
        "1,A,1,100,S1,20,0.05\n"
    )
    assert is_non_cvr_summary_or_log_csv(rla_sample.splitlines(keepends=True))
    assert not _member_looks_like_cvr("audit_round_summary.csv", rla_sample)

    # Summary / ENR / WI export / PR Colegios / Adjudication log / GEMS 24-col headerless.
    samples = {
        "eaton": '"line number","contest name","choice name","total votes"\n1,"Gov","Alice",100\n',
        "marquette": "PRECINCT_NAME,PRECINCT_ID,CONTEST_FULL_NAME,VOTE_COUNT\nP1,1,Gov,50\n",
        "lacross": (
            '"COUNTY NUMBER","PRECINCT CODE","PRECINCT NAME","REGISTERED VOTERS"\n'
            "01,0100,Bangor,367\n"
        ),
        "colegios": "PREKEY,UNIKEY,COLKEY,GOB_PNP,GOB_PPD\n1,1,1,85,49\n",
        "mercer": (
            "RowType,AdjudicationType,AdjudicationCount,TabulatorId\n"
            "Mark Adjudicated,Write In,1,100\n"
        ),
        "gems": (
            '"",10001,"ASHMORE 1","10001",999999,"Race Statistics","",0,"NP","",0,"NP","",'
            '999999,"Num","",0,"NP","",999999,"Total","",1,\n'
            '"",10001,"ASHMORE 1","10001",10,"DEM GOV","10",4,"DEM","4",0,"NP","",'
            '10,"BOB","10:10",4,"DEM","4",999999,"Total","",16,\n'
        ),
    }
    for name, body in samples.items():
        assert is_non_cvr_summary_or_log_csv(body.splitlines(keepends=True)), name

    # ZIP routing: summary / GEMS / Colegios ZIPs must route to tabular_zip, NOT cvr_zip.
    for zname, member, body in (
        ("Coles__Coles_County_2006-2021_CVRs.zip", "2006.txt", samples["gems"]),
        ("Macon__Macon_CVRs_going_BACK_to_2004.zip", "2004.txt", samples["gems"]),
        ("pre2024__eaton__summary_-_Eaton_County_MI.zip", "summary.csv", samples["eaton"]),
        ("Colegios.zip", "estatal.csv", samples["colegios"]),
    ):
        zp = tmp_path / zname
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr(member, body)
        assert inspect_and_classify_zip(zp, r2_key=f"raw/cvr/{zname}")["kind"] == "tabular_zip", (
            zname
        )

    # Single-file reroutes inside normalize_r2_silver._effective_silver_route.
    assert (
        _effective_silver_route(
            {
                "route": "cvr_canonical",
                "r2_key": (
                    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
                    "pre2024__essex__2020_Cast_Vote_Records_for_Essex_County_NJ.csv.gz"
                ),
            }
        )
        == "tabular"
    )
    assert (
        _effective_silver_route(
            {
                "route": "cvr_canonical",
                "r2_key": (
                    "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
                    "pre2024__placer__PlacerCoCATabulators.xlsx"
                ),
            }
        )
        == "excel"
    )


def test_votekit_zip_keeps_portland_and_mn_skips_test_fixtures() -> None:
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr(
            "VoteKit-main/notebooks/Portland_D1_raw_from_city.csv",
            '"RowNumber","BoxID","BoxPosition","BallotID","PrecinctID","BallotStyleID",'
            '"PrecinctStyleName","ScanComputerName","Status","Remade",'
            '"Choice_20_1:City of Portland, Councilor, District 1:1:'
            'Number of Winners 3:Alice:NON"\n'
            '1,"RCV-0001",1,"B1",26,3,"4506-1","S1",0,0,1\n',
        )
        zf.writestr(
            "VoteKit-main/examples/data/mn_2013_cast_vote_record.csv",
            'rank1,Rank2,rank3\n"Alice","Bob","Carol"\n',
        )
        zf.writestr(
            "VoteKit-main/notebooks/Portland_D1_cleaned_votekit_pref_profile.csv",
            "VoteKit RankProfile\nCandidates\n(Alice:0)\n",
        )
        zf.writestr(
            "VoteKit-main/tests/pref_profile/data/rank_profile/test_csv_pp_misformat_header_0.csv",
            "(1.0:float:D),(1:int:C)\n!23,&\n",
        )
    df = aggregate_cvr_zip_bytes(
        zbuf.getvalue(),
        source_r2_key="raw/wave_c/mggg_VoteKit_main.zip",
        vendor_format="ess_cvr_csv",
    )
    assert set(df["vendor_format"]) == {"clearballot_csv", "ess_cvr_csv"}
    assert int(df["votes"].sum()) == 4
    assert "(1.0:float:D)" not in set(df["contest_name"])
    assert "VoteKit RankProfile" not in set(df["contest_name"])


def test_dominion_4row_roosevelt_alternating_all_comma_blank_rows() -> None:
    lines = [
        "Roosevelt 2022 Primary,5.4.17.5,,,,,,\n",
        ",,,,,,,\n",
        ",,,,,,DEM-GOVERNOR (Vote For=1),REP-GOVERNOR (Vote For=1)\n",
        ",,,,,,,\n",
        ",,,,,,MICHELLE LUJAN GRISHAM,MARK RONCHETTI\n",
        ",,,,,,,\n",
        "CvrNumber,TabulatorNum,BatchId,RecordId,ImprintedId,CountingGroup,DEM,REP\n",
        ",,,,,,,\n",
        "41,958,0,2504,,Early,1,0\n",
        ",,,,,,,\n",
        "168,958,0,58853,,Early,0,1\n",
        ",,,,,,,\n",
    ]
    vfmt, delim = sniff_cvr_format_from_lines(lines, r2_key="Roosevelt_2022_Primary.csv.gz")
    assert vfmt == "dominion_csv_4row"
    df = aggregate_dominion_4row_csv(
        lines,
        source_r2_key="raw/nm/Roosevelt_2022_Primary.csv.gz",
        delimiter=delim,
    )
    assert int(df["votes"].sum()) == 2
    assert set(df["selection_name"]) == {"MICHELLE LUJAN GRISHAM", "MARK RONCHETTI"}
    assert set(df["party"]) == {"DEM", "REP"}


def test_p0_1_nested_sibling_manifests_external_lookups_and_unresolved_id_guard(
    tmp_path: Path,
) -> None:
    # Archive 2 holds Contest/Candidate manifests, Archive 3 holds CVRs (sibling nested ZIPs).
    arch2 = io.BytesIO()
    with zipfile.ZipFile(arch2, "w") as z2:
        z2.writestr(
            "ContestManifest.json",
            json.dumps({"List": [{"Id": 10, "Description": "Mayor"}]}),
        )
        z2.writestr(
            "CandidateManifest.json",
            json.dumps({"List": [{"Id": 101, "Description": "Alice"}]}),
        )
    arch3 = io.BytesIO()
    with zipfile.ZipFile(arch3, "w") as z3:
        z3.writestr(
            "CvrExport_1.json",
            json.dumps(
                {
                    "Sessions": [
                        {
                            "IsCurrent": True,
                            "CountingGroupId": 1,
                            "Original": {
                                "Cards": [
                                    {
                                        "PrecinctPortionId": 9,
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
    # Put Archive 3 BEFORE Archive 2 so single-pass ordering would have failed!
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as oz:
        oz.writestr("Archive 3.zip", arch3.getvalue())
        oz.writestr("Archive 2.zip", arch2.getvalue())

    df = aggregate_cvr_zip_bytes(
        outer.getvalue(),
        source_r2_key="raw/ca/sb_2_3.zip",
        vendor_format="dominion_json_cvr",
    )
    assert set(df["contest_name"]) == {"Mayor"}
    assert set(df["selection_name"]) == {"Alice"}

    # External (split FOIA) lookups override unresolved numeric IDs via parse_cvr_zip.
    arch3_outer = io.BytesIO()
    with zipfile.ZipFile(arch3_outer, "w") as oz:
        oz.writestr("Archive 3.zip", arch3.getvalue())
    arch3_path = tmp_path / "sb_split.zip"
    arch3_path.write_bytes(arch3_outer.getvalue())
    df_ext = parse_cvr_zip(
        arch3_path,
        source_r2_key="raw/ca/sb_split.zip",
        external_dominion_lookups=(
            {"10": "Mayor"},
            {"101": "Alice Ext"},
            {"9": "PCT-09"},
            {"1": "Mail Ballot"},
        ),
        external_election_meta=("2020", "County of San Bernardino"),
    )
    assert set(df_ext["selection_name"]) == {"Alice Ext"}
    assert set(df_ext["precinct_name"]) == {"PCT-09"}
    assert set(df_ext["ballot_type"]) == {"Mail Ballot"}
    assert set(df_ext["election_label"]) == {"2020"}

    # Unresolved CandidateId "0"/"1" must NOT emit raw binary "0"/"1" selection_name.
    no_manifest = io.BytesIO()
    with zipfile.ZipFile(no_manifest, "w") as nm:
        nm.writestr(
            "CvrExport_0.json",
            json.dumps(
                {
                    "Sessions": [
                        {
                            "IsCurrent": True,
                            "Original": {
                                "Cards": [
                                    {
                                        "Contests": [
                                            {
                                                "Id": 5,
                                                "Marks": [
                                                    {"CandidateId": "0", "IsVote": True},
                                                    {"CandidateId": "1", "IsVote": True},
                                                ],
                                            }
                                        ]
                                    }
                                ]
                            },
                        }
                    ]
                }
            ),
        )
    df_unres = aggregate_cvr_zip_bytes(
        no_manifest.getvalue(),
        source_r2_key="raw/ca/unres.zip",
        vendor_format="dominion_json_cvr",
    )
    assert "0" not in set(df_unres["selection_name"])
    assert "1" not in set(df_unres["selection_name"])
    assert set(df_unres["selection_name"]) == {"candidate_id:0", "candidate_id:1"}


def test_p0_2_and_p2_1_clearballot_2row_over_under_single_contest_and_leading_blanks() -> None:
    # Single contest with OVERVOTE, UNDERVOTE, and trailing Write-in + leading blank col.
    lines = [
        ',,,,,,"President","President","President","President","President"\n',
        ",RowNumber,BoxID,PrecinctID,BallotStyleID,Status,Alice,Bob,OVERVOTE,UNDERVOTE,Write-in\n",
        ",1,B1,P1,S1,0,1,0,0,0,0\n",
        ",2,B1,P1,S1,0,0,1,0,0,0\n",
        ",3,B1,P1,S1,0,0,0,1,0,0\n",
        ",4,B1,P1,S1,0,0,0,0,1,0\n",
        ",5,B1,P1,S1,0,0,0,0,0,1\n",
        ",6,B1,P1,S1,0,1,0,0,0,0\n",
    ]
    df = aggregate_clearballot_2row_csv(lines, source_r2_key="cb_2row.csv")
    assert int(df["votes"].sum()) == 6
    assert int(df.loc[df["is_overvote"], "votes"].sum()) == 1
    assert int(df.loc[df["is_undervote"], "votes"].sum()) == 1
    assert int(df.loc[df["is_writein"], "votes"].sum()) == 1
    assert set(df["precinct_name"]) == {"P1"}
    assert set(df["ballot_type"]) == {"S1"}


def test_p0_4_clearballot_1row_anchors_vote_for_and_rejects_mixed_case_party() -> None:
    lines = [
        "RowNumber,PrecinctStyleName,BallotStyleID,"
        '"Choice_1:City of X: District 1:Vote For 1:Kamala:Harris",'
        '"Choice_2:Mayor:Vote For 1:Alice:DEM",'
        '"Choice_3:Measure A:Vote For 1:0"\n',
        "1,PCT-1,BS1,1,1,1\n",
    ]
    df = aggregate_clearballot_1row_csv(lines, source_r2_key="cb_1row.csv")
    assert int(df["votes"].sum()) == 2
    assert "Kamala: Harris" in set(df["selection_name"])
    assert "Harris" not in set(df["party"])
    assert "City of X: District 1" in set(df["contest_name"])
    assert "DEM" in set(df["party"])
    assert "0" not in set(df["selection_name"])


def test_p1_1_streaming_tsv_delimiter_redetection() -> None:
    cb_tsv = [
        "RowNumber\tPrecinctStyleName\tBallotStyleID\t"
        "Choice_1:Mayor:Vote For 1:Alice:DEM\tChoice_2:Mayor:Vote For 1:Bob:REP\n",
        "1\tPCT-1\tBS1\t1\t0\n",
        "2\tPCT-1\tBS1\t0\t1\n",
    ]
    from r2_silver_intake.intake.adapters.cvr_canonical import aggregate_cvr_delimited_lines

    df_cb = aggregate_cvr_delimited_lines(iter(cb_tsv), source_r2_key="cb.tsv")
    assert set(df_cb["vendor_format"]) == {"clearballot_csv"}
    assert int(df_cb["votes"].sum()) == 2

    long_tsv = [
        "CVRNumber\tPrecinctPortionId\tContest\tCandidate\tIsCurrent\tIsVote\n",
        "1\tP1\tMayor\tAlice\ttrue\ttrue\n",
        "2\tP1\tMayor\tBob\ttrue\ttrue\n",
    ]
    df_long = aggregate_cvr_delimited_lines(iter(long_tsv), source_r2_key="long.tsv")
    assert set(df_long["vendor_format"]) == {"dominion_long_csv"}
    assert int(df_long["votes"].sum()) == 2


def test_p1_2_p1_3_p1_4_zip_sniff_and_summary_drop(tmp_path: Path) -> None:
    from r2_silver_intake.intake.adapters.cvr_canonical import is_votekit_non_cvr_member

    assert is_votekit_non_cvr_member("VoteKit-main/tests/data/csv/malformed.csv")
    assert not is_votekit_non_cvr_member("VoteKit-main/notebooks/Portland_D1_raw_from_city.csv")

    # P1-3: filename-matched CVR member whose contents are actually a summary must be dropped.
    zp = tmp_path / "fake_cvr.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr(
            "cvr_export_summary.csv",
            '"line number","contest name","choice name","total votes"\n1,"Gov","Alice",10\n',
        )
    assert inspect_and_classify_zip(zp, r2_key="raw/mi/fake_cvr.zip")["kind"] == "tabular_zip"

    # P1-4: nested ZIP placed AFTER 3 non-zip files must still be sniffed!
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as iz:
        iz.writestr("ContestManifest.json", json.dumps({"List": []}))
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as oz:
        for i in range(5):
            oz.writestr(f"README_{i}.md", "docs")
        oz.writestr("Archive 10.zip", inner.getvalue())
    assert sniff_cvr_zip_vendor_format(outer.getvalue()) == "dominion_json_cvr"


def test_p1_5_dominion_party_row_lead_guard_and_streaming_tail() -> None:
    # 4-row Dominion where Ballot #1 starts with non-blank IDs ("CVR-A,TAB-A,...,X,")
    # must NOT be swallowed as a 5th header party_row.
    dom4 = [
        "County 2024,5.10.1.1,,,,,\n",
        ",,,,President (Vote For=1),President (Vote For=1)\n",
        ",,,,Alice,Bob\n",
        "CvrNumber,TabulatorNum,BatchId,RecordId,DEM,REP\n",
        "CVR-A,TAB-A,B-1,R-1,X,\n",
        "CVR-B,TAB-A,B-1,R-2,,X\n",
    ]
    df4 = aggregate_dominion_4row_csv(dom4, source_r2_key="dom4.csv")
    assert int(df4["votes"].sum()) == 2
    assert set(df4["selection_name"]) == {"Alice", "Bob"}

    # Tail-sorted 5-row Dominion preserves party row.
    tail5 = [
        "1,968,0,100,,Early,1,0\n",
        "2,968,0,101,,Early,0,1\n",
        "3,968,0,102,,Early,1,0\n",
        "4,968,0,103,,Early,1,0\n",
        "Chaves General 2020,5.4.17.5,,,,,,,\n",
        ",,,,,,PRESIDENT (Vote For=1),PRESIDENT (Vote For=1)\n",
        ",,,,,,JOSEPH R BIDEN,DONALD J TRUMP\n",
        ",,,,,,DEM,REP\n",
        "CvrNumber,TabulatorNum,BatchId,RecordId,ImprintedId,CountingGroup,ColA,ColB\n",
    ]
    df_t5 = aggregate_dominion_4row_csv(tail5, source_r2_key="chavez_5row_tail.csv")
    assert int(df_t5["votes"].sum()) == 4
    assert set(df_t5["party"]) == {"DEM", "REP"}

    # Streaming iterator tail recovery (Chavez 2020 style).
    tail4 = [
        "34,968,0,385480,,Early,1,0\n",
        "153,968,0,893664,,Early,0,1\n",
        "496,968,0,256937,,Early,1,0\n",
        "520,968,0,76716,,Early,1,0\n",
        "CvrNumber,TabulatorNum,BatchId,RecordId,ImprintedId,CountingGroup,DEM,REP\n",
        "Chaves General 2020,5.4.17.5,,,,,,\n",
        ",,,,,,PRESIDENT (Vote For=1),PRESIDENT (Vote For=1)\n",
        ",,,,,,JOSEPH R BIDEN,DONALD J TRUMP\n",
    ]
    df_stream_tail = aggregate_dominion_4row_csv(iter(tail4), source_r2_key="chavez_stream.csv")
    assert int(df_stream_tail["votes"].sum()) == 4
    assert set(df_stream_tail["selection_name"]) == {"JOSEPH R BIDEN", "DONALD J TRUMP"}


def test_p2_2_and_p2_3_long_multiseat_tx_writein_and_leading_blank_lines() -> None:
    # Dominion long multi-seat row with Undervotes=1 AND IsVote=true candidate + formula strings.
    long_lines = [
        "CVRNumber,Contest,Candidate,Undervotes,Overvotes,IsCurrent,IsVote\n",
        '1,Council,Alice,1,0,="true",="true"\n',
        '2,Council,Bob,0,0,="false",="true"\n',
    ]
    df_l = aggregate_dominion_long_csv(long_lines, source_r2_key="long.csv")
    assert int(df_l["votes"].sum()) == 2
    assert int(df_l.loc[df_l["selection_name"] == "Alice", "votes"].sum()) == 1
    assert int(df_l.loc[df_l["is_undervote"], "votes"].sum()) == 1

    # Hart TX 5-col preserves col2 write-in candidate name.
    tx_lines = [
        '"United States Senator","Write-in","DONNIE WAHLBERG",'
        '"9/14/2022  1:57:19PM","Page -1 of 1"\n',
        '"President","","BRIAN CARROLL","9/14/2022  1:57:19PM","Page -1 of 1"\n',
    ]
    df_tx = aggregate_hart_tx_5col_csv(tx_lines, source_r2_key="mclennan.csv")
    assert set(df_tx["selection_name"]) == {
        "Write-in: DONNIE WAHLBERG",
        "Write-in: BRIAN CARROLL",
    }
    assert all(df_tx["is_writein"])

    # P2-3: >= 4 leading blank lines must NOT drop the stream.
    padded = "\n\n\n\n\n" + "".join(tx_lines)
    df_pad = _aggregate_cvr_delimited_stream(
        io.BytesIO(padded.encode("utf-8")),
        source_r2_key="tx_padded.csv",
        source_sha256="abc",
        source_trust="unverified_third_party_mirror",
    )
    assert int(df_pad["votes"].sum()) == 2


def test_r2_1_sibling_manifest_cache_not_poisoned_when_manifest_zip_runs_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from r2_silver_intake.cli import normalize_r2_archives as nra

    sib_2_3 = nra._SIBLING_DOMINION_MANIFEST_GROUPS[0][1][0]
    sib_55_57 = nra._SIBLING_DOMINION_MANIFEST_GROUPS[0][1][1]
    att_10_13 = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__san_bernardino__Attachments-10_11_12_13_-_CVRs_California_-"
        "_San_Bernardino_County_public_records_request_22-2777.zip"
    )

    def _make_manifest_zip(member_name: str, payload: dict[str, object]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(member_name, json.dumps(payload))
        return buf.getvalue()

    blobs = {
        sib_2_3: _make_manifest_zip(
            "CandidateManifest.json",
            {"List": [{"Id": 101, "Description": "Alice"}]},
        ),
        sib_55_57: _make_manifest_zip(
            "ElectionEventManifest.json",
            {"List": [{"ElectionDate": "20201103", "Jurisdiction": "San Bernardino"}]},
        ),
    }

    class _FakeClient:
        def __init__(self) -> None:
            self.downloaded: list[str] = []

        def download_to_file(self, key: str, dest: Path) -> None:
            self.downloaded.append(key)
            dest.write_bytes(blobs[key])

    monkeypatch.setattr(nra, "_SIBLING_MANIFEST_CACHE", {})
    monkeypatch.setattr(nra, "resolve_local_asset_path", lambda *a, **kw: None)
    client = _FakeClient()

    # Call with Attachments-2_3 FIRST: must still cache BOTH sibling manifest ZIPs,
    # while excluding Attachments-2_3 only from its own returned sibling_manifest_r2_keys.
    lookups_1, meta_1, keys_1 = nra._load_sibling_dominion_manifests(
        sib_2_3,
        client=client,
        stage_dir=tmp_path,  # type: ignore[arg-type]
    )
    assert lookups_1 is not None and lookups_1[1] == {"101": "Alice"}
    assert meta_1 == ("2020", "San Bernardino")
    assert keys_1 == (sib_55_57,)

    # Subsequent sibling must get the COMPLETE cached union without re-downloading.
    lookups_2, meta_2, keys_2 = nra._load_sibling_dominion_manifests(
        att_10_13,
        client=client,
        stage_dir=tmp_path,  # type: ignore[arg-type]
    )
    assert lookups_2 is not None and lookups_2[1] == {"101": "Alice"}
    assert meta_2 == ("2020", "San Bernardino")
    assert keys_2 == (sib_2_3, sib_55_57)
    assert len(client.downloaded) == 2


def test_r2_2_streaming_tail_sorted_binary_csv_over_8_rows() -> None:
    from r2_silver_intake.intake.adapters.cvr_canonical import aggregate_cvr_delimited_lines

    rows = [f"{i},968,0,{100 + i},,Early,1,0\n" for i in range(1, 13)]
    rows.extend(
        [
            "CvrNumber,TabulatorNum,BatchId,RecordId,ImprintedId,CountingGroup,DEM,REP\n",
            "Chaves General 2020,5.4.17.5,,,,,,\n",
            ",,,,,,PRESIDENT (Vote For=1),PRESIDENT (Vote For=1)\n",
            ",,,,,,JOSEPH R BIDEN,DONALD J TRUMP\n",
        ]
    )
    df = aggregate_cvr_delimited_lines(iter(rows), source_r2_key="chavez_big_stream.csv")
    assert set(df["vendor_format"]) == {"dominion_csv_4row"}
    assert int(df["votes"].sum()) == 12
    assert set(df["selection_name"]) == {"JOSEPH R BIDEN"}
    assert set(df["party"]) == {"DEM"}

    # Unlabeled binary stream with >8 rows and NO tail header must still fail closed.
    no_tail = [f"{i},968,0,{100 + i},,Early,1,0\n" for i in range(1, 13)]
    with pytest.raises(ValueError, match="headerless_unlabeled_binary_cvr"):
        aggregate_cvr_delimited_lines(iter(no_tail), source_r2_key="unlabeled_big.csv")


def test_los_alamos_shifted_dominion_4row_header_and_version_col_bound(tmp_path: Path) -> None:
    import openpyxl

    from r2_silver_intake.intake.adapters.cvr_canonical import (
        _row_is_dominion_version,
        has_dominion_version_header_cue,
    )

    lines = [
        ",,,Los Alamos 2021 Regular Local Election,5.4.17.5,,,,,,,,\n",
        (
            ",,,,,,,,,,SCHOOL BOARD MEMBER POSITION 1 (Vote For=1),"
            "SCHOOL BOARD MEMBER POSITION 1 (Vote For=1)\n"
        ),
        ",,,,,,,,,,ELLEN BETH SPECTER,ANTONIO RAY JAURIGUE\n",
        (
            "Batch,Hampton,Hanson,CvrNumber,TabulatorNum,BatchId,"
            "RecordId,ImprintedId,CountingGroup,BallotType,,\n"
        ),
        "1,40,50,1,1725,0,351725,,Early,Ballot 3 - Type 3,1,0\n",
        "2,40,50,2,1725,0,351726,,Early,Ballot 3 - Type 3,0,1\n",
    ]
    assert has_dominion_version_header_cue(lines, delimiter=",") is True
    vfmt, delim = sniff_cvr_format_from_lines(lines, r2_key="los_alamos.csv")
    assert vfmt == "dominion_csv_4row"
    df_csv = aggregate_dominion_4row_csv(lines, source_r2_key="raw/nm/la.csv", delimiter=delim)
    assert int(df_csv["votes"].sum()) == 2
    assert set(df_csv["selection_name"]) == {"ELLEN BETH SPECTER", "ANTONIO RAY JAURIGUE"}
    assert set(df_csv["election_label"]) == {"Los Alamos 2021 Regular Local Election"}

    # Full Excel round-trip matching LosAlamos-*.xlsx layout.
    xlsx_path = tmp_path / "LosAlamos.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    for ln in lines:
        ws.append(ln.rstrip("\n").split(","))
    wb.save(xlsx_path)
    df_xlsx = aggregate_ess_xlsx_cvr(xlsx_path, source_r2_key="raw/nm/LosAlamos.xlsx")
    assert int(df_xlsx["votes"].sum()) == 2
    assert set(df_xlsx["selection_name"]) == {"ELLEN BETH SPECTER", "ANTONIO RAY JAURIGUE"}
    assert set(df_xlsx["election_label"]) == {"Los Alamos 2021 Regular Local Election"}

    # Version-like token pushed out to column index >= 10 must return False.
    far_row = [""] * 10 + ["5.4.17.5"]
    assert _row_is_dominion_version(far_row) is False
    late_row = ["Banner", ""] + [""] * 8 + ["5.4.17.5"]
    assert _row_is_dominion_version(late_row) is False


def test_coles_gems_blank_col3_and_unisyn_summary_classification(tmp_path: Path) -> None:
    gems_blank_col3 = (
        '"",10,"CHARLESTON 1","",999999,"Race Statistics","",0,"NP","",0,"NP","",'
        '999999,"Number of Precincts","",0,"NP","",999999,"Total","",1,\n'
        '"",10,"CHARLESTON 1","",999999,"Race Statistics","",0,"NP","",0,"NP","",'
        '999998,"Number of Precincts Reporting","",0,"NP","",999999,"Total","",1,\n'
    )
    unisyn_summary = (
        '"#  RecordType","Source","Timestamp","SourceHost","ElectionID",'
        '"IsPrimary","RunID","PrecinctBySplit","IncludeSpecialPrecincts"\n'
        '"0","OE_TABULATOR_UNISYN","Thu Apr 05 11:03:17 CDT 2018","UVSOVS210",'
        '"114","1","4","1","1"\n'
    )
    assert is_non_cvr_summary_or_log_csv(gems_blank_col3.splitlines(keepends=True)) is True
    assert is_non_cvr_summary_or_log_csv(unisyn_summary.splitlines(keepends=True)) is True

    zp = tmp_path / "Coles__Coles_County_2006-2021_CVRs.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("2007+feb+27+il+coles.txt", gems_blank_col3)
        zf.writestr("2018+mar+20+il+coles.txt", unisyn_summary)
        zf.writestr("2018+nov+6+il+coles.txt", unisyn_summary)
        zf.writestr("2019+apr+2+il+coles.txt", unisyn_summary)
        zf.writestr("2020+mar+17+il+coles.txt", unisyn_summary)
    assert (
        inspect_and_classify_zip(
            zp,
            r2_key=(
                "raw/fetched-tier-bc/votedatabase_cvr_mirror/il/"
                "Coles__Coles_County_2006-2021_CVRs.zip"
            ),
        )["kind"]
        == "tabular_zip"
    )
