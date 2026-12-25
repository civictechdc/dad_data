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
