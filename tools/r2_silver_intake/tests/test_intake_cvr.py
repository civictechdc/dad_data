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
