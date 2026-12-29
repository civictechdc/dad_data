"""Protect Tally JSON geographic reporting levels and vote totals across shared ENR rules."""

from __future__ import annotations

import pytest

from r2_silver_intake.intake.adapters.json_structured import parse_tally_enr_json


def _contest(jurisdiction: str, votes: int, contest_id: str = "1") -> dict:
    return {
        "ContestId": contest_id,
        "ContestName": "Governor",
        "JurisdictionName": jurisdiction,
        "Choices": [{"ChoiceName": "A", "TotalVotes": votes}],
    }


@pytest.mark.parametrize("county", ["New York County", "New York"])
def test_new_york_rollup_and_namesake_county(county: str) -> None:
    data = {
        "ContestData": [
            _contest(county, 20),
            _contest("New York", 50),
            _contest("Kings", 30),
            _contest("New York", 75, "2"),
        ],
    }
    frame = parse_tally_enr_json(data, source_r2_key="raw/ny/tally.json", state_abbr="NY")
    assert frame[["jurisdiction_name", "jurisdiction_level", "is_summary"]].values.tolist() == [
        [county, "county", False],
        ["New York", "statewide", True],
        ["Kings", "county", False],
        ["New York", "statewide", False],
    ]
    assert frame.loc[~frame.is_summary, "votes"].sum() == 125


@pytest.mark.parametrize(
    ("state", "name", "expected"),
    [
        ("RI", "Providence", "local"),
        ("RI", "Newport", "local"),
        ("MD", "Baltimore City", "county"),
        ("MO", "St. Louis City", "county"),
        ("NV", "Carson City", "county"),
        ("NY", "New York City", "local"),
        ("NY", "Brooklyn", "county"),
        ("PR", "Municipio de San Juan", "county"),
    ],
)
def test_tally_state_and_named_detail(state: str, name: str, expected: str) -> None:
    data = {"ContestData": [_contest("Statewide", 18), _contest(name, 18)]}
    frame = parse_tally_enr_json(data, source_r2_key="raw/results.json", state_abbr=state)
    assert frame["jurisdiction_level"].tolist() == ["statewide", expected]
    assert frame["is_summary"].tolist() == [True, False]
    assert frame.loc[~frame.is_summary, "votes"].sum() == 18


def test_explicit_namesake_county_needs_no_peer_to_be_identified() -> None:
    county = _contest("", 18)
    county["CountyName"] = "New York"
    frame = parse_tally_enr_json(
        {"ContestData": [county]}, source_r2_key="raw/ny/tally.json", state_abbr="NY"
    )
    assert frame["jurisdiction_level"].tolist() == ["county"]
    assert frame["is_summary"].tolist() == [False]


def test_ada_county_does_not_turn_other_idaho_counties_into_summaries() -> None:
    data = {
        "ContestData": [
            _contest("Statewide", 50),
            _contest("Ada County", 30),
            _contest("Canyon County", 20),
        ]
    }
    frame = parse_tally_enr_json(data, source_r2_key="raw/id/tally.json", state_abbr="ID")
    assert frame["jurisdiction_level"].tolist() == ["statewide", "county", "county"]
    assert frame["is_summary"].tolist() == [True, False, False]
    assert frame.loc[~frame.is_summary, "votes"].sum() == 50


def test_tally_root_total_and_county_data_count_votes_once() -> None:
    data = {
        "ContestData": [_contest("Missouri Total", 25)],
        "CountyData": [{"CountyName": "Boone", "ContestData": [_contest("", 25)]}],
    }
    frame = parse_tally_enr_json(data, source_r2_key="raw/mo/tally.json", state_abbr="MO")
    assert frame["jurisdiction_name"].tolist() == ["Missouri Total", "Boone"]
    assert frame["jurisdiction_level"].tolist() == ["statewide", "county"]
    assert frame["is_summary"].tolist() == [True, False]
    assert frame.loc[~frame.is_summary, "votes"].sum() == 25


def test_vermont_county_and_town_buckets_count_votes_once() -> None:
    contest = {
        "ContestName": "Governor",
        "Counties": [{"CountyName": "Chittenden", "Choices": [{"ChoiceName": "A", "Votes": 42}]}],
        "Towns": [{"TownName": "Burlington", "Choices": [{"ChoiceName": "A", "Votes": 42}]}],
    }
    frame = parse_tally_enr_json(
        {"ContestData": [contest]}, source_r2_key="raw/vt/tally.json", state_abbr="VT"
    )
    assert frame["jurisdiction_name"].tolist() == ["Chittenden", "Burlington"]
    assert frame["jurisdiction_level"].tolist() == ["county", "local"]
    assert frame["is_summary"].tolist() == [True, False]
    assert frame.loc[~frame.is_summary, "votes"].sum() == 42


@pytest.mark.parametrize("name", ["Anchorage Municipality", "Municipality of Anchorage"])
def test_anchorage_is_county_equivalent_even_in_a_municipal_bucket(name: str) -> None:
    contest = _contest("Statewide", 18)
    contest["Municipalities"] = [{"Name": name, "Choices": [{"ChoiceName": "A", "Votes": 18}]}]
    frame = parse_tally_enr_json(
        {"ContestData": [contest]}, source_r2_key="raw/ak/tally.json", state_abbr="AK"
    )
    assert frame["jurisdiction_level"].tolist() == ["statewide", "county"]
    assert frame["is_summary"].tolist() == [True, False]


@pytest.mark.parametrize(
    ("state", "name", "level"),
    [
        ("CO", "Adams County", "county"),
        ("DC", "District of Columbia", "statewide"),
        ("NJ", "Township of Edison", "local"),
        ("MI", "Bloomfield Twp", "local"),
        ("NY", "Election District 5", "precinct"),
        ("AK", "HD 12", "local"),
        ("NY", "AD1A", "local"),
        ("NY", "AD A", "local"),
    ],
)
def test_district_codes_do_not_override_geographic_labels(
    state: str, name: str, level: str
) -> None:
    frame = parse_tally_enr_json(
        {"ContestData": [_contest(name, 12)]}, source_r2_key="raw/tally.json", state_abbr=state
    )
    assert frame["jurisdiction_level"].tolist() == [level]
