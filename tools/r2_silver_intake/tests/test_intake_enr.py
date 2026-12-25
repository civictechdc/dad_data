"""Unit tests for unified Wave 2B ENR adapters (EnhancedVoting, Clarity XML, AZ cdn1)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

import pandas as pd

from r2_silver_intake.intake.adapters import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
    parse_az_cdn_json,
    parse_clarity_detail_xml,
    parse_enhancedvoting_json,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.enr import parse_clarity_summary_csv
from r2_silver_intake.intake.writers import write_silver_parquet


def test_enhancedvoting_json_with_group_results_and_conservation() -> None:
    sample = {
        "electionName": "Detroit General 2026",
        "electionDate": "2026-11-03",
        "results": {
            "id": "u1",
            "name": "City of Detroit",
            "ballotItems": [
                {
                    "id": "1",
                    "name": "Straight Party Ticket",
                    "contestType": "Candidate",
                    "voteFor": 1,
                    "precinctsParticipating": 452,
                    "precinctsReporting": 452,
                    "ballotOptions": [
                        {
                            "id": "10",
                            "name": "Democratic Party",
                            "politicalParty": "Democrat",
                            "voteCount": 158838,
                            "groupResults": [
                                {"groupName": "Early Voting", "voteCount": 18870},
                                {"groupName": "Election Day", "voteCount": 76959},
                                {"groupName": "Absentee", "voteCount": 63009},
                            ],
                        }
                    ],
                }
            ],
        },
    }
    df = parse_enhancedvoting_json(
        json.dumps(sample).encode(),
        source_r2_key="raw/ev/detroit.json.gz",
        state_abbr="MI",
    )
    assert list(df.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert len(df) == 3
    assert df["votes"].sum() == 158838
    assert reconcile_vote_type_totals(df) == []


def test_clarity_detail_xml_zip_and_conservation() -> None:
    xml_body = b"""<?xml version="1.0" encoding="utf-8"?>
<ElectionResult>
  <ElectionName>2026 Primary Election</ElectionName>
  <ElectionDate>3/3/2026</ElectionDate>
  <Region>Parker</Region>
  <Contest key="88" text="United States Senator" voteFor="1" isQuestion="false"
           precinctsReporting="46" precinctsReported="46">
    <Choice key="3" text="Alice Example" party="DEM" totalVotes="3898">
      <VoteType name="Absentee" votes="170"/>
      <VoteType name="Early Voting" votes="2000"/>
      <VoteType name="Election Day" votes="1728"/>
    </Choice>
  </Contest>
</ElectionResult>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("detail.xml", xml_body)
    df = parse_clarity_detail_xml(
        buf.getvalue(),
        source_r2_key="raw/clarity/parker.zip",
        state_abbr="TX",
    )
    assert len(df) == 3
    assert df["jurisdiction_name"].iloc[0] == "Parker"
    assert reconcile_vote_type_totals(df) == []


def test_az_cdn_json_and_unified_silver_write(tmp_path: Path) -> None:
    az_sample = [
        {
            "CountyName": "Apache",
            "ContestId": 3064,
            "StateContestMatchId": 13967,
            "ContestTypeId": 1,
            "NumberToElect": 1,
            "ContestName": "President of the United States",
            "ChoiceMatchId": 27929,
            "ChoiceName": "Harris, Kamala D. (DEM)",
            "PrecinctsParticipating": 44,
            "PrecinctsReported": 44,
            "ChoiceTotalVotes": 18872,
        },
        # Two retention justices share ContestId=3135; must stay distinct via StateContestMatchId.
        {
            "CountyName": "Apache",
            "ContestId": 3135,
            "StateContestMatchId": 15510,
            "ContestTypeId": 17,
            "ContestName": "Justice of the Arizona Supreme Court",
            "ChoiceName": "Yes",
            "ChoiceTotalVotes": 17337,
        },
        {
            "CountyName": "Apache",
            "ContestId": 3135,
            "StateContestMatchId": 15511,
            "ContestTypeId": 17,
            "ContestName": "Justice of the Arizona Supreme Court",
            "ChoiceName": "Yes",
            "ChoiceTotalVotes": 18862,
        },
    ]
    df_az = parse_az_cdn_json(
        json.dumps(az_sample).encode(),
        source_r2_key="raw/az/all_county_races_47.json.gz",
        election_name="2024 General",
        election_date="2024-11-05",
    )
    assert df_az["party"].iloc[0] == "DEM"
    assert df_az["choice_name"].iloc[0] == "Harris, Kamala D."
    assert reconcile_vote_type_totals(df_az) == []

    out_pq, out_rec = write_silver_parquet(
        pd.concat([df_az], ignore_index=True),
        tmp_path / "enr_canonical.parquet",
        expected_columns=ELECTION_RESULTS_COLUMNS,
        arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
        source_urls=["https://cdn1.arizona.vote/data/47/0/all_county_races_47_0_en_12036.json"],
    )
    assert out_pq.is_file() and out_rec.is_file()


def test_enhancedvoting_ny_fusion_party_and_zero_group_results_fallback() -> None:
    """NY fusion ballot lines keep party distinct; all-zero groupResults preserve voteCount."""
    sample = {
        "electionName": "NY/GA Edge Cases",
        "electionDate": "2026-11-03",
        "results": {
            "name": "Sample County",
            "ballotItems": [
                {
                    "id": "1",
                    "name": "President",
                    "ballotOptions": [
                        {
                            "id": "1",
                            "name": "Alice Example",
                            "politicalParty": "Democratic",
                            "voteCount": 100,
                            "groupResults": [
                                {"groupName": "Election Day", "voteCount": 60},
                                {"groupName": "Early", "voteCount": 40},
                            ],
                        },
                        {
                            "id": "1",
                            "name": "Alice Example",
                            "politicalParty": "Working Families",
                            "voteCount": 25,
                            "groupResults": [
                                {"groupName": "Election Day", "voteCount": 15},
                                {"groupName": "Early", "voteCount": 10},
                            ],
                        },
                    ],
                },
                {
                    "id": "25",
                    "name": "Local Board",
                    "ballotOptions": [
                        {
                            "id": "52",
                            "name": "Melody Dareing",
                            "politicalParty": "",
                            "voteCount": 377,
                            "groupResults": [
                                {"groupName": "Election Day", "voteCount": 0},
                                {"groupName": "Advance Voting", "voteCount": 0},
                            ],
                        }
                    ],
                },
            ],
        },
    }
    df = parse_enhancedvoting_json(
        json.dumps(sample).encode("utf-8"),
        source_r2_key="raw/ev/ny_ga_edge.json.gz",
        state_abbr="NY",
    )
    assert reconcile_vote_type_totals(df) == []
    assert int(df.loc[df["contest_id"] == "1", "votes"].sum()) == 125
    local = df[df["contest_id"] == "25"]
    assert len(local) == 1
    assert local.iloc[0]["vote_type"] == "TOTAL"
    assert int(local.iloc[0]["votes"]) == 377


def test_az_cdn_nested_choices_extracts_modes_maricopa_and_conserves_votes() -> None:
    """Nested-Choices AZ CDN JSON (featured_races / all_races) emits full choices & vote modes."""
    nested_payload = [
        {
            "ContestId": 3976,
            "ContestMatchId": 15993,
            "ContestName": "Governor (DEM)",
            "ContestType": 1,
            "NumberToElect": 1,
            "ContestTotalVotes": 512550,
            "Choices": [
                {
                    "ChoiceId": 23946,
                    "ChoiceMatchId": 29408,
                    "ContestId": 3976,
                    "ChoiceName": "Hobbs, Katie",
                    "PartyShortName": "DEM",
                    "ChoiceTotalVotes": 512550,
                    "PollingPlaceVotes": 39147,
                    "EarlyVotes": 472792,
                    "ProvisionalVotes": 611,
                    "MaricopaVotes": 0,
                }
            ],
        },
        # Older AZ election where MaricopaVotes is additive to ChoiceTotalVotes.
        {
            "ContestId": 1209,
            "ContestMatchId": 3809,
            "ContestName": "U.S. Senator (REP)",
            "ContestType": 1,
            "NumberToElect": 1,
            "Choices": [
                {
                    "ChoiceId": 9712,
                    "ChoiceMatchId": 8242,
                    "ChoiceName": "Candidate One (REP)",
                    "PartyShortName": "REP",
                    "ChoiceTotalVotes": 1000,
                    "PollingPlaceVotes": 100,
                    "EarlyVotes": 400,
                    "ProvisionalVotes": 50,
                    "MaricopaVotes": 450,
                }
            ],
        },
        # Vendor mode-sum mismatch (100+200+10 != 300) must fall back to TOTAL to conserve votes.
        {
            "ContestId": 4041,
            "ContestMatchId": 16286,
            "ContestName": "U.S. Representative - District 9 (REP)",
            "ContestType": 1,
            "NumberToElect": 1,
            "Choices": [
                {
                    "ChoiceId": 24168,
                    "ChoiceMatchId": 29960,
                    "ChoiceName": "Candidate Two",
                    "PartyShortName": "REP",
                    "ChoiceTotalVotes": 300,
                    "PollingPlaceVotes": 100,
                    "EarlyVotes": 200,
                    "ProvisionalVotes": 10,
                    "MaricopaVotes": 0,
                }
            ],
        },
        # Contest with empty Choices list must not emit a 0-vote blank stub row.
        {
            "ContestId": 9999,
            "ContestMatchId": 99999,
            "ContestName": "Empty Contest",
            "ContestType": 1,
            "Choices": [],
        },
    ]
    df = parse_az_cdn_json(
        json.dumps(nested_payload).encode("utf-8"),
        source_r2_key="raw/az_cdn/featured_races_68_0_en_13065.json.gz",
    )
    assert list(df.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert (df["choice_name"] != "").all()
    assert reconcile_vote_type_totals(df) == []
    assert int(df["votes"].sum()) == 512550 + 1000 + 300

    gov = df[df["contest_id"] == "15993"]
    assert set(gov["vote_type"]) == {"Polling Place", "Early", "Provisional"}
    assert set(gov["choice_id"]) == {"29408"}
    assert set(gov["choice_name"]) == {"Hobbs, Katie"}
    assert set(gov["party"]) == {"DEM"}
    assert int(gov["votes"].sum()) == 512550

    sen = df[df["contest_id"] == "3809"]
    assert set(sen["vote_type"]) == {"Polling Place", "Early", "Provisional", "Maricopa"}
    assert set(sen["choice_name"]) == {"Candidate One"}
    assert int(sen["votes"].sum()) == 1000

    rep = df[df["contest_id"] == "16286"]
    assert len(rep) == 1
    assert rep.iloc[0]["vote_type"] == "TOTAL"
    assert int(rep.iloc[0]["votes"]) == 300


def test_clarity_summary_csv_maps_area_precinct_counts() -> None:
    csv_body = (
        '"line number","contest name","choice name","party name","total votes",'
        '"percent of votes","registered voters","ballots cast","num Area total","num Area rptg"\n'
        '1,"U.S. SENATOR (Vote For 1)","ALICE EXAMPLE","REP",266772,58.30,1210385,465425,55,55\n'
        '2,"U.S. SENATOR (Vote For 1)","BOB EXAMPLE","DEM",173656,37.95,1210385,465425,55,54\n'
    ).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("summary.csv", csv_body)
    df = parse_clarity_summary_csv(
        buf.getvalue(),
        source_r2_key="raw/clarity/wv_2026g_summary.zip",
        state_abbr="WV",
    )
    assert list(df.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert len(df) == 2
    assert list(df["precincts_participating"]) == [55, 55]
    assert list(df["precincts_reported"]) == [55, 54]
    assert int(df["votes"].sum()) == 266772 + 173656
    assert reconcile_vote_type_totals(df) == []


def test_enhancedvoting_mixed_grain_summary_flag_new_england_and_strip() -> None:
    """Statewide results emit is_summary=True; subordinate localResults stay is_summary=False."""
    ga_payload = {
        "electionName": "  2024 General Election  ",
        "electionDate": " 2024-11-05 ",
        "results": {
            "name": "Georgia ",
            "ballotItems": [
                {
                    "id": "1",
                    "name": "President",
                    "ballotOptions": [
                        {"id": "10", "name": "Alice", "politicalParty": "DEM", "voteCount": 100}
                    ],
                }
            ],
        },
        "localResults": [
            {
                "name": "Fulton ",
                "ballotItems": [
                    {
                        "id": "1",
                        "name": "President",
                        "ballotOptions": [
                            {"id": "10", "name": "Alice", "politicalParty": "DEM", "voteCount": 60}
                        ],
                    }
                ],
            },
            {
                "name": "DeKalb",
                "ballotItems": [
                    {
                        "id": "1",
                        "name": "President",
                        "ballotOptions": [
                            {"id": "10", "name": "Alice", "politicalParty": "DEM", "voteCount": 40}
                        ],
                    }
                ],
            },
        ],
    }
    df_ga = parse_enhancedvoting_json(
        ga_payload,
        source_r2_key="raw/ev/ga.json.gz",
        state_abbr="GA",
    )
    assert len(ELECTION_RESULTS_COLUMNS) == 24
    assert list(df_ga.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert set(df_ga["election_name"]) == {"2024 General Election"}
    assert set(df_ga["election_date"]) == {"2024-11-05"}
    summary_rows = df_ga[df_ga["is_summary"]]
    detail_rows = df_ga[~df_ga["is_summary"]]
    assert set(summary_rows["jurisdiction_level"]) == {"statewide"}
    assert set(summary_rows["jurisdiction_name"]) == {"Georgia"}
    assert int(summary_rows["votes"].sum()) == 100
    assert set(detail_rows["jurisdiction_level"]) == {"county"}
    assert set(detail_rows["jurisdiction_name"]) == {"Fulton", "DeKalb"}
    assert int(detail_rows["votes"].sum()) == 100
    assert reconcile_vote_type_totals(df_ga) == []

    # New England localResults represent MCDs/towns (jurisdiction_level='local').
    ri_payload = {
        "electionName": "RI 2026 General",
        "electionDate": "2026-11-03",
        "results": {
            "name": "Rhode Island",
            "ballotItems": [
                {
                    "id": "1",
                    "name": "Governor",
                    "ballotOptions": [{"id": "1", "name": "Alice", "voteCount": 50}],
                }
            ],
        },
        "localResults": [
            {
                "name": "Providence",
                "ballotItems": [
                    {
                        "id": "1",
                        "name": "Governor",
                        "ballotOptions": [{"id": "1", "name": "Alice", "voteCount": 50}],
                    }
                ],
            }
        ],
    }
    df_ri = parse_enhancedvoting_json(
        ri_payload,
        source_r2_key="raw/ev/ri.json.gz",
        state_abbr="RI",
    )
    assert set(df_ri.loc[df_ri["is_summary"], "jurisdiction_level"]) == {"statewide"}
    assert set(df_ri.loc[~df_ri["is_summary"], "jurisdiction_level"]) == {"local"}

    # County-only feed without localResults must NOT be marked is_summary=True.
    county_only = {
        "electionName": "Kent 2024",
        "electionDate": "2024-11-05",
        "results": {
            "name": "Kent County",
            "ballotItems": [
                {
                    "id": "1",
                    "name": "Sheriff",
                    "ballotOptions": [{"id": "1", "name": "Bob", "voteCount": 25}],
                }
            ],
        },
    }
    df_county = parse_enhancedvoting_json(
        county_only,
        source_r2_key="raw/ev/kent.json.gz",
        state_abbr="MI",
    )
    assert bool(df_county.loc[0, "is_summary"]) is False
    assert df_county.loc[0, "jurisdiction_level"] == "county"


def test_empty_choice_id_synthesis_prevents_collisions_and_finalize_defaults() -> None:
    from r2_silver_intake.intake.adapters.enr import finalize_enr_frame

    payload = {
        "electionName": "Write-in Collision Check",
        "electionDate": "2024-11-05",
        "results": {
            "name": "Test County",
            "ballotItems": [
                {
                    "id": "9",
                    "name": "Mayor",
                    "ballotOptions": [
                        {"id": "", "name": "Write-in: Alice", "voteCount": 12},
                        {"id": None, "name": "Write-in: Bob", "voteCount": 7},
                        {"id": "", "name": "Write-in", "politicalParty": "DEM", "voteCount": 3},
                        {"id": "", "name": "Write-in", "politicalParty": "REP", "voteCount": 4},
                    ],
                }
            ],
        },
    }
    df = parse_enhancedvoting_json(payload, source_r2_key="raw/ev/wi.json", state_abbr="UT")
    assert (df["choice_id"] != "").all()
    assert df["choice_id"].nunique() == 4
    assert reconcile_vote_type_totals(df) == []

    # Legacy 22-col dict rows default gracefully in finalize_enr_frame.
    legacy_rows = [
        {
            "vendor": "clarity_summary_json",
            "source_r2_key": "raw/legacy.json",
            "source_sha256": "abc",
            "source_trust": "official_or_primary",
            "election_name": " Legacy ",
            "election_date": " 2024-11-05 ",
            "state_abbr": "CO",
            "jurisdiction_name": " Denver ",
            "precinct_name": "",
            "contest_id": "1",
            "contest_name": "Race",
            "contest_type": "Candidate",
            "vote_for": 1,
            "choice_id": "",
            "choice_name": "Alice",
            "party": "DEM",
            "vote_type": "TOTAL",
            "votes": 42,
            "precincts_participating": 1,
            "precincts_reported": 1,
            "vendor_total_votes": 42,
            "is_virtual_precinct": False,
        }
    ]
    df_leg = finalize_enr_frame(legacy_rows)
    assert list(df_leg.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert df_leg.loc[0, "jurisdiction_level"] == "unknown"
    assert bool(df_leg.loc[0, "is_summary"]) is False
    assert df_leg.loc[0, "election_name"] == "Legacy"
    assert df_leg.loc[0, "jurisdiction_name"] == "Denver"
    assert df_leg.loc[0, "choice_id"] != ""


def test_enr_odcs_contract_duckdb2() -> None:
    import duckdb

    contract_path = (
        Path(__file__).resolve().parents[1]
        / "r2_silver_intake"
        / "intake"
        / "contracts"
        / "silver_enr.odcs.json"
    )
    contract = json.loads(contract_path.read_text())
    props = {p["name"]: p for p in contract["schema"][0]["properties"]}
    assert len(props) == 24
    assert props["jurisdiction_level"]["required"] is True
    assert props["is_summary"]["required"] is True
    quality = {q["id"]: q["query"] for q in contract["schema"][0]["quality"]}
    assert "enr-jurisdiction-level-and-summary-not-null" in quality
    assert "jurisdiction_level" in quality["enr-vote-type-conservation"]
    assert "is_summary" in quality["enr-vote-type-conservation"]

    con = duckdb.connect()
    df_ok = parse_enhancedvoting_json(
        {
            "electionName": "GA 2024",
            "electionDate": "2024-11-05",
            "results": {
                "name": "Georgia",
                "ballotItems": [
                    {
                        "id": "1",
                        "name": "Gov",
                        "ballotOptions": [{"id": "10", "name": "Alice", "voteCount": 100}],
                    }
                ],
            },
            "localResults": [
                {
                    "name": "Fulton",
                    "ballotItems": [
                        {
                            "id": "1",
                            "name": "Gov",
                            "ballotOptions": [{"id": "10", "name": "Alice", "voteCount": 100}],
                        }
                    ],
                }
            ],
        },
        source_r2_key="raw/ev/ga.json",
        state_abbr="GA",
    )
    con.register("enr_ok", df_ok)
    for qid, sql in quality.items():
        assert con.execute(sql.replace("${table}", "enr_ok")).fetchall()[0][0] == 0, qid
