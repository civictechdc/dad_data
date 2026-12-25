"""Unit tests for Wave 3A NIST-inspired canonical CVR aggregator."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from r2_silver_intake.cli.mirror_intake_oracle import KNOWN_MISLABELED_MIRROR_KEYS
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
    aggregate_cvr_zip_bytes,
    aggregate_dominion_4row_csv,
    aggregate_dominion_json_cvr,
    aggregate_ess_flat_csv,
    aggregate_macomb_jsonl_cvr,
    aggregate_nist_or_hart_xml,
    assert_cvr_source_allowed,
)
from r2_silver_intake.intake.writers import write_silver_parquet


def test_quarantine_gate_blocks_known_mislabeled_and_pii() -> None:
    bad_key = next(iter(KNOWN_MISLABELED_MIRROR_KEYS))
    with pytest.raises(ValueError, match="quarantined"):
        assert_cvr_source_allowed(bad_key)
    with pytest.raises(ValueError, match="PII-restricted"):
        assert_cvr_source_allowed(
            "raw/fl/port_st_lucie.csv",
            license_class="private_browser_or_terms_restricted",
        )


def test_dominion_4row_aggregates_without_ballot_rows() -> None:
    lines = [
        "Sample County 2024 General,5.17.18.1,,,,",
        ",,,President (Vote For=1),President (Vote For=1),President (Vote For=1)",
        ",,,Alice,Bob,Undervote",
        ",,,DEM,REP,",
        "Cast Vote Record,Precinct,Ballot Type,ColA,ColB,ColC",
        "1,P01,Mail,1,0,0",
        "2,P01,Mail,1,0,0",
        "3,P01,InPerson,0,1,0",
        "4,P01,Mail,0,0,1",
    ]
    df = aggregate_dominion_4row_csv(lines, source_r2_key="raw/vdb/sample.csv.gz")
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    assert df["votes"].sum() == 4
    assert int(df.loc[df["is_undervote"], "votes"].sum()) == 1
    assert (df["source_trust"] == "unverified_third_party_mirror").all()
    assert (df["reconciled_vs_official"] == False).all()  # noqa: E712


def test_ess_flat_csv_and_nist_xml_emit_same_schema(tmp_path: Path) -> None:
    ess_lines = [
        "Cast Vote Record,Precinct,Ballot Style,President,US Senate",
        "1,P01,BS1,Alice,Undervote",
        "2,P01,BS1,Alice,Write-In: Bob",
        "3,P02,BS2,Overvote,",
    ]
    df_ess = aggregate_ess_flat_csv(ess_lines, source_r2_key="raw/vdb/ess.csv")
    # Empty "" in row 3 US Senate means contest not on ballot style (NOT a fabricated undervote).
    assert df_ess["votes"].sum() == 5
    assert int(df_ess.loc[df_ess["is_overvote"], "votes"].sum()) == 1
    assert int(df_ess.loc[df_ess["is_undervote"], "votes"].sum()) == 1
    assert int(df_ess.loc[df_ess["is_writein"], "votes"].sum()) == 1

    xml_data = b"""<?xml version="1.0"?>
<CastVoteRecordReport>
  <CVR>
    <Precinct>P01</Precinct>
    <BallotType>Mail</BallotType>
    <CVRContest>
      <ContestId>President</ContestId>
      <CVRContestSelection><SelectionId>Alice</SelectionId></CVRContestSelection>
    </CVRContest>
  </CVR>
  <CVR>
    <Precinct>P01</Precinct>
    <BallotType>Mail</BallotType>
    <CVRContest>
      <ContestId>President</ContestId>
      <Undervotes>1</Undervotes>
    </CVRContest>
  </CVR>
</CastVoteRecordReport>"""
    df_xml = aggregate_nist_or_hart_xml(xml_data, source_r2_key="raw/vdb/hart.xml")
    assert df_xml["votes"].sum() == 2
    assert int(df_xml.loc[df_xml["is_undervote"], "votes"].sum()) == 1

    combined = pd.concat([df_ess, df_xml], ignore_index=True)
    out_pq, _ = write_silver_parquet(
        combined,
        tmp_path / "cvr_canonical.parquet",
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=["https://votedatabase.com/cvr/example"],
    )
    assert out_pq.is_file()


def test_dominion_json_and_macomb_jsonl_cvr_canonical() -> None:
    import io
    import json
    import zipfile

    dom_zip = io.BytesIO()
    with zipfile.ZipFile(dom_zip, "w") as zf:
        zf.writestr(
            "ContestManifest.json",
            json.dumps({"List": [{"Id": 10, "Description": "US President"}]}),
        )
        zf.writestr(
            "CandidateManifest.json",
            json.dumps({"List": [{"Id": 101, "Description": "Alice"}]}),
        )
        zf.writestr(
            "PrecinctPortionManifest.json",
            json.dumps({"List": [{"Id": 5, "Description": "Precinct 5"}]}),
        )
        zf.writestr(
            "CountingGroupManifest.json",
            json.dumps({"List": [{"Id": 2, "Description": "Mail"}]}),
        )
        zf.writestr(
            "CvrExport_0.json",
            json.dumps(
                {
                    "Sessions": [
                        {
                            "CountingGroupId": 2,
                            "Original": {
                                "PrecinctPortionId": 5,
                                "Cards": [
                                    {
                                        "Contests": [
                                            {
                                                "Id": 10,
                                                "Undervotes": 0,
                                                "Overvotes": 0,
                                                "Marks": [{"CandidateId": 101, "IsVote": True}],
                                            }
                                        ]
                                    }
                                ],
                            },
                        },
                        {
                            "CountingGroupId": 2,
                            "Original": {
                                "PrecinctPortionId": 5,
                                "Cards": [
                                    {
                                        "Contests": [
                                            {
                                                "Id": 10,
                                                "Undervotes": 1,
                                                "Overvotes": 0,
                                                "Marks": [],
                                            }
                                        ]
                                    }
                                ],
                            },
                        },
                    ]
                }
            ),
        )

    df_dom = aggregate_cvr_zip_bytes(
        dom_zip.getvalue(),
        source_r2_key="raw/vdb/dom_json.zip",
        vendor_format="dominion_json_cvr",
    )
    assert list(df_dom.columns) == list(CVR_CANONICAL_COLUMNS)
    assert df_dom["votes"].sum() == 2
    assert set(df_dom["contest_name"]) == {"US President"}
    assert set(df_dom["precinct_name"]) == {"Precinct 5"}
    assert set(df_dom["ballot_type"]) == {"Mail"}
    assert int(df_dom.loc[df_dom["is_undervote"], "votes"].sum()) == 1

    # Direct single Dominion JSON payload
    df_dom2 = aggregate_dominion_json_cvr(
        {
            "Sessions": [
                {
                    "CountingGroupId": "Early",
                    "Modified": {
                        "PrecinctPortionId": "P9",
                        "Contests": [
                            {
                                "Id": "Gov",
                                "Marks": [
                                    {"CandidateId": "Write-In: Bob", "IsVote": True},
                                    {"CandidateId": "Ignored", "IsVote": False},
                                ],
                            }
                        ],
                    },
                }
            ]
        },
        source_r2_key="raw/vdb/dom_single.json",
    )
    assert len(df_dom2) == 1
    assert bool(df_dom2.loc[0, "is_writein"]) is True

    # Macomb County MI Ballot Verifier JSONL
    macomb_lines = [
        json.dumps(
            {
                "_record_type": "event_header",
                "election_date": "2025-05-06",
                "contests": [
                    {
                        "id": "55",
                        "name": "Bond Proposal",
                        "candidates": [
                            {"id": "1", "displayName": "Yes", "isWriteIn": False},
                            {"id": "2", "displayName": "No", "isWriteIn": False},
                        ],
                    }
                ],
            }
        ),
        json.dumps(
            {
                "id": 1001,
                "isAdjudicated": False,
                "votes": [
                    {"contestId": 55, "votedFor": [{"candidateInContest": {"id": 1}}]},
                ],
            }
        ),
        json.dumps(
            {
                "id": 1002,
                "isAdjudicated": True,
                "votes": [{"contestId": 55, "votedFor": []}],
            }
        ),
    ]
    df_mac = aggregate_macomb_jsonl_cvr(
        macomb_lines,
        source_r2_key="raw/tier22c/macomb_event89.jsonl.gz",
    )
    assert df_mac["votes"].sum() == 2
    assert (df_mac["source_trust"] == "official_or_primary").all()
    assert (df_mac["reconciled_vs_official"] == False).all()  # noqa: E712
    assert int(df_mac.loc[df_mac["is_undervote"], "votes"].sum()) == 1


def test_cvr_p0_guards_strip_meta_ids_tsv_utf16_and_binary() -> None:
    from r2_silver_intake.intake.adapters.cvr_canonical import decode_text_bytes

    # P0-2: Metadata & high-cardinality unique ballot IDs dropped structurally.
    tsv_lines = [
        "BallotID\tAudit Number\tUnnamed: 6\tballot_type\t"
        "BallotTypeId\tPrecinct\tMysterySerial\tPresident",
        *[f"B-{i}\tA-{i}\tX\tMail\t13\tP1\tSER-{10000 + i}\tAlice" for i in range(60)],
    ]
    df_tsv = aggregate_ess_flat_csv(tsv_lines, source_r2_key="raw/fl/walton.csv.gz")
    assert set(df_tsv["contest_name"]) == {"President"}
    assert int(df_tsv["votes"].sum()) == 60

    # Strip trailing DOS EOF (\x1a) markers cleanly without rejecting valid CSVs.
    assert "\x1a" not in decode_text_bytes(b"Precinct,President\nP1,Alice\n\x1a")

    # P0-3: UTF-16 decodes cleanly (even with a single stray SQL Server NUL byte),
    # while high-density NUL binary payloads, PK00, and OLE2 still fail closed.
    utf16_csv = "Precinct,President\nP1,Alice\n".encode("utf-16")
    assert "President" in decode_text_bytes(utf16_csv)
    stray_nul_utf16 = (
        "election_dt\tcounty\taddr\n"
        + ("11/05/2024\tANSON\t61 W POLK ST\n" * 40)
        + "11/05/2024\tANSON\t\x00\n"
    ).encode("utf-16")
    decoded_stray = decode_text_bytes(stray_nul_utf16, hint_encoding="utf-16")
    assert "\x00" not in decoded_stray
    assert "ANSON" in decoded_stray
    with pytest.raises(ValueError, match="binary_null_bytes"):
        decode_text_bytes(b"abc\x00def\x00ghi\x00" * 50)
    with pytest.raises(ValueError, match="binary_container"):
        decode_text_bytes(b"PK00PK\x03\x04fake-spanned-zip")
    with pytest.raises(ValueError, match="ole2_xls"):
        decode_text_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1fake-xls")


def test_pre2024_cycle_inference_and_dominion_event_manifest_override() -> None:
    import io
    import json
    import zipfile

    from r2_silver_intake.cli.normalize_r2_archives import _infer_cycle_from_key
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        parse_dominion_election_event_manifest,
    )

    # BUG-2a: _infer_cycle_from_key strips pre2024__ and export timestamps.
    assert (
        _infer_cycle_from_key(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
            "pre2024__gogebic__cvr__november_2020__CVR_Export_20220525113228.zip"
        )
        == 2020
    )
    assert (
        _infer_cycle_from_key(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
            "pre2024__wayne__CVR_Export_20220419121406.zip"
        )
        == 0
    )
    assert (
        _infer_cycle_from_key(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
            "pre2024__wayne__CVR_Export_20240422165853.zip"
        )
        == 0
    )
    assert (
        _infer_cycle_from_key(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
            "pre2024__alger__2018_august_primary__CVR_Export_20220818135354.zip"
        )
        == 2018
    )
    assert (
        _infer_cycle_from_key(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/"
            "pre2024__okaloosa__Okaloosa_Part_1_Cast_Vote_Record_20201103.zip"
        )
        == 2020
    )
    assert _infer_cycle_from_key("raw/fetched-tier-bc/tier3_ak/ak_2026G_CVR_Export.zip") == 2026

    # BUG-2b: ElectionEventManifest.json populates true election year and blank jurisdiction.
    manifest = {
        "Version": "5.5.12.1",
        "List": [
            {
                "Description": "Gogebic November 2020",
                "Id": 1120,
                "Jurisdiction": "Gogebic County, Michigan",
                "ElectionDate": "20201103",
            }
        ],
    }
    assert parse_dominion_election_event_manifest(manifest) == (
        "2020",
        "Gogebic County, Michigan",
    )

    dom_zip = io.BytesIO()
    with zipfile.ZipFile(dom_zip, "w") as zf:
        zf.writestr("ElectionEventManifest.json", json.dumps(manifest))
        zf.writestr(
            "ContestManifest.json",
            json.dumps({"List": [{"Id": 10, "Description": "US President"}]}),
        )
        zf.writestr(
            "CandidateManifest.json",
            json.dumps({"List": [{"Id": 101, "Description": "Alice"}]}),
        )
        zf.writestr(
            "CvrExport_0.json",
            json.dumps(
                {
                    "Sessions": [
                        {
                            "CountingGroupId": 1,
                            "Original": {
                                "PrecinctPortionId": 5,
                                "Cards": [
                                    {
                                        "Contests": [
                                            {
                                                "Id": 10,
                                                "Undervotes": 0,
                                                "Overvotes": 0,
                                                "Marks": [{"CandidateId": 101, "IsVote": True}],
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

    df = aggregate_cvr_zip_bytes(
        dom_zip.getvalue(),
        source_r2_key="raw/vdb/mi/pre2024__gogebic__CVR_Export_20220525113228.zip",
        vendor_format="dominion_json_cvr",
        election_label="2024",
    )
    assert set(df["election_label"]) == {"2020"}
    assert set(df["jurisdiction_name"]) == {"Gogebic County, Michigan"}


def test_confirmed_mirror_mislabels_blocked_by_oracle() -> None:
    expected_blocked = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "mclean_not_including_city_of_bloomington__McLean_IL_2022_Primary.csv.gz",
        "raw/fetched-tier-bc/tier14_greedy_wave5/aud_MO/"
        "57de30_MST-2026-Post-Election-Audit-Report.pdf",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
        "pre2024__seneca__CVRArchive_1646_1583_0_510404.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Wood__CVR_11-3-2020.xlsx",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__riverside__Election_Data_Nov_2020_1.zip.part000",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/"
        "Cameron__Election_Data_Nov_2020.zip.part000",
    )
    for rk in expected_blocked:
        assert rk in KNOWN_MISLABELED_MIRROR_KEYS
        with pytest.raises(ValueError, match="quarantined"):
            assert_cvr_source_allowed(rk)


def test_hart_nested_options_and_nist_selection_positions_and_multi_seat_counts() -> None:
    xml_data = b"""<?xml version="1.0"?>
<CastVoteRecordReport>
  <CVR>
    <Precinct>P01</Precinct>
    <BallotType>Mail</BallotType>
    <Contests>
      <Contest>
        <Name>Proposition 50</Name>
        <Id>50</Id>
        <Undervotes>2</Undervotes>
        <Overvotes>3</Overvotes>
        <Options>
          <Option><Name>No</Name><Value>1</Value></Option>
          <Option><Name>Yes</Name><Value>0</Value></Option>
        </Options>
      </Contest>
      <Contest>
        <Name>City Council</Name>
        <Selections>
          <Selection><Name>Alice</Name><IsVote>true</IsVote></Selection>
          <Selection><Name>Bob</Name><IsVote>false</IsVote></Selection>
          <Selection><Name>Carol</Name><HasIndication>yes</HasIndication></Selection>
          <Selection><Name>Dan</Name><HasIndication>no</HasIndication></Selection>
        </Selections>
      </Contest>
      <CVRContest>
        <ContestId>School Board</ContestId>
        <CVRContestSelection>
          <SelectionId>Eve</SelectionId>
          <SelectionPosition>
            <HasIndication>yes</HasIndication>
            <NumberVotes>2</NumberVotes>
          </SelectionPosition>
        </CVRContestSelection>
        <CVRContestSelection>
          <SelectionId>Frank</SelectionId>
          <SelectionPosition>
            <HasIndication>no</HasIndication>
            <NumberVotes>0</NumberVotes>
          </SelectionPosition>
        </CVRContestSelection>
      </CVRContest>
    </Contests>
  </CVR>
</CastVoteRecordReport>"""
    df = aggregate_nist_or_hart_xml(xml_data, source_r2_key="raw/ca/san_joaquin.xml")
    assert set(df.loc[df["contest_name"] == "Proposition 50", "selection_name"]) == {
        "No",
        "UNDERVOTE",
        "OVERVOTE",
    }
    assert int(df.loc[df["selection_name"] == "No", "votes"].sum()) == 1
    assert int(df.loc[df["is_undervote"], "votes"].sum()) == 2
    assert int(df.loc[df["is_overvote"], "votes"].sum()) == 3
    assert set(df.loc[df["contest_name"] == "City Council", "selection_name"]) == {
        "Alice",
        "Carol",
    }
    assert int(df.loc[df["selection_name"] == "Eve", "votes"].sum()) == 2
    assert "Frank" not in set(df["selection_name"])


def test_dominion_4row_wide_xlsx_with_version_row_and_header_none(tmp_path: Path) -> None:
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        _sheet_looks_dominion_4row,
        aggregate_ess_xlsx_cvr,
    )

    # Wide Dominion header where metadata/version sit past column 12.
    pad = [""] * 14
    rows = [
        ["Salem 2020 General", "5.7.17.9", *pad],
        [*pad, "President (Vote For=1)", "President (Vote For=1)"],
        [*pad, "Alice", "Bob"],
        [*pad, "DEM", "REP"],
        ["CvrNumber", "Precinct", "Ballot Type", *([""] * 11), "ColA", "ColB"],
        ["1", "001", "Mail", *([""] * 11), "1", "0"],
        ["2", "001", "Mail", *([""] * 11), "0", "1"],
    ]
    xlsx_path = tmp_path / "salem_dominion.xlsx"
    pd.DataFrame(rows).to_excel(xlsx_path, index=False, header=False)

    csv_lines = [",".join(r) for r in rows]
    assert _sheet_looks_dominion_4row(csv_lines) is True

    df = aggregate_ess_xlsx_cvr(xlsx_path, source_r2_key="raw/nj/salem.xlsx")
    assert set(df["vendor_format"]) == {"dominion_xlsx_4row"}
    assert "5.7.17.9" not in set(df["contest_name"])
    assert set(df["contest_name"]) == {"President (Vote For=1)"}
    assert set(df["selection_name"]) == {"Alice", "Bob"}
    assert set(df["precinct_name"]) == {"001"}
    assert int(df["votes"].sum()) == 2


def test_wood_wv_blank_continuation_cols_and_binary_matrix() -> None:
    # Wood WV style: blank & Unnamed continuation columns under multi-seat contests.
    wood_lines = [
        "Precinct,Ballot Style,FOR CITY COUNCIL NORTH HILLS (1305),,Unnamed: 4,"
        "FOR CITY COUNCIL VIENNA (1314),Column1",
        "P1,BS1,Alice,Bob,Carol,Dan,Eve",
        "P1,BS1,Alice,,Carol,Dan,",
    ]
    df_wood = aggregate_ess_flat_csv(wood_lines, source_r2_key="raw/wv/wood24.csv.gz")
    assert int(df_wood["votes"].sum()) == 8
    assert (
        int(
            df_wood.loc[
                df_wood["contest_name"] == "FOR CITY COUNCIL NORTH HILLS (1305)", "votes"
            ].sum()
        )
        == 5
    )
    assert (
        int(df_wood.loc[df_wood["contest_name"] == "FOR CITY COUNCIL VIENNA (1314)", "votes"].sum())
        == 3
    )
    assert "Unnamed: 4" not in set(df_wood["contest_name"])
    assert "Column1" not in set(df_wood["contest_name"])

    # Burlington NJ style: binary 0/1 indicator matrix must skip "0" cells.
    bin_lines = [
        "Precinct,Ballot Style,Senate: Alice,Senate: Bob,NJ-3: Carol",
        "P1,Mail,1,0,1",
        "P1,Mail,0,1,0",
        "P2,Mail,0,0,1",
    ]
    df_bin = aggregate_ess_flat_csv(bin_lines, source_r2_key="raw/nj/burlington24.csv.gz")
    assert "0" not in set(df_bin["selection_name"])
    assert int(df_bin["votes"].sum()) == 4


def test_nyc_candidacy_id_to_name_lookup_and_zip_skip(tmp_path: Path) -> None:
    import io
    import zipfile

    from r2_silver_intake.intake.adapters.cvr_canonical import (
        is_cvr_lookup_member,
        load_candidacy_id_lookup,
    )

    assert is_cvr_lookup_member("2021P_CandidacyID_To_Name.xlsx") is True
    assert is_cvr_lookup_member("dir/2021_CandidacyID_To_Name.csv") is True
    assert is_cvr_lookup_member("CVR_Export_0.xlsx") is False

    lookup_df = pd.DataFrame(
        [
            {"CandidacyID": "101", "DefaultBallotName": "Alice Candidate"},
            {"CandidacyID": "102.0", "DefaultBallotName": "Write-In: Bob"},
        ]
    )
    lookup_path = tmp_path / "2021_CandidacyID_To_Name.xlsx"
    lookup_df.to_excel(lookup_path, index=False)
    assert load_candidacy_id_lookup(lookup_path) == {
        "101": "Alice Candidate",
        "102": "Write-In: Bob",
    }

    ballot_path = tmp_path / "ballots.xlsx"
    pd.DataFrame(
        [
            ["Precinct", "Mayor Choice 1"],
            ["AD01", "101"],
            ["AD01", "102"],
            ["AD02", "Undervote"],
        ]
    ).to_excel(ballot_path, index=False, header=False)

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.write(lookup_path, arcname="2021_CandidacyID_To_Name.xlsx")
        zf.write(ballot_path, arcname="ballots.xlsx")

    df = aggregate_cvr_zip_bytes(
        zbuf.getvalue(),
        source_r2_key="raw/ny/nyc_rcv.zip",
        vendor_format="ess_cvr_xlsx",
    )
    assert "CandidacyID" not in set(df["contest_name"])
    assert "DefaultBallotName" not in set(df["contest_name"])
    assert set(df["selection_name"]) == {"Alice Candidate", "Write-In: Bob", "UNDERVOTE"}
    assert int(df.loc[df["is_writein"], "votes"].sum()) == 1


def test_bomless_utf16_decoding_in_cvr_canonical() -> None:
    from r2_silver_intake.intake.adapters.cvr_canonical import decode_text_bytes

    utf16le_bomless = "Precinct,President\nP1,Alice\n".encode("utf-16-le")
    utf16be_bomless = "Precinct,President\nP1,Bob\n".encode("utf-16-be")
    assert "Alice" in decode_text_bytes(utf16le_bomless)
    assert "Bob" in decode_text_bytes(utf16be_bomless)


def test_oracle_blocks_new_mislabeled_mirrors_and_cvr_odcs_duckdb2(tmp_path: Path) -> None:
    import json

    import duckdb

    new_blocked = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip",
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/mi/"
            "Oakland-CVRExport-7-5-2022_09-27-25_AM.zip"
        ),
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Erath__CVR_November_2020.zip",
        "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz",
        "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz",
        "raw/fetched-tier-bc/tier4_serp_ar/cvr_mirror/ar_faulkner_2020_manifest.csv",
    )
    for rk in new_blocked:
        assert rk in KNOWN_MISLABELED_MIRROR_KEYS
        with pytest.raises(ValueError, match="quarantined"):
            assert_cvr_source_allowed(rk)

    contract_path = (
        Path(__file__).resolve().parents[1]
        / "r2_silver_intake"
        / "intake"
        / "contracts"
        / "silver_cvr_canonical.odcs.json"
    )
    contract = json.loads(contract_path.read_text())
    quality = {q["id"]: q["query"] for q in contract["schema"][0]["quality"]}
    assert all("regexp_like" not in q for q in quality.values())
    assert "cvr-no-excel-formula-selection" in quality
    assert "cvr-no-dominion-version-contest" in quality
    assert "cvr-no-all-undervote-source" in quality

    con = duckdb.connect()
    bad_df = pd.DataFrame(
        [
            {
                "vendor_format": "ess_cvr_csv",
                "source_r2_key": "raw/bad_all_uv.xml",
                "source_sha256": "abc",
                "source_trust": "unverified_third_party_mirror",
                "reconciled_vs_official": False,
                "jurisdiction_name": "CA",
                "election_label": "2024",
                "precinct_name": "P1",
                "ballot_type": "Mail",
                "contest_name": "5.7.17.9",
                "selection_name": '="17"',
                "party": "",
                "is_overvote": False,
                "is_undervote": True,
                "is_writein": False,
                "votes": 5,
            }
        ]
    )
    con.register("cvr_bad", bad_df)
    for qid in (
        "cvr-no-excel-formula-selection",
        "cvr-no-dominion-version-contest",
        "cvr-no-all-undervote-source",
    ):
        assert con.execute(quality[qid].replace("${table}", "cvr_bad")).fetchall()[0][0] == 1, qid
    # Clean rows pass all quality checks natively in DuckDB 2.0.1 (no regexp_like macro).
    clean_df = pd.DataFrame(
        [
            {
                "vendor_format": "hart_or_nist_xml",
                "source_r2_key": "raw/good.xml",
                "source_sha256": "def",
                "source_trust": "official_or_primary",
                "reconciled_vs_official": False,
                "jurisdiction_name": "CA",
                "election_label": "2024",
                "precinct_name": "P1",
                "ballot_type": "Mail",
                "contest_name": "Proposition 50",
                "selection_name": "No",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 10,
            }
        ]
    )
    con.register("cvr_good", clean_df)
    for qid, sql in quality.items():
        assert con.execute(sql.replace("${table}", "cvr_good")).fetchall()[0][0] == 0, qid
