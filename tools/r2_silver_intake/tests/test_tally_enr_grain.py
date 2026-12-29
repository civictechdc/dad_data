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


@pytest.mark.parametrize(
    ("state", "name", "level"),
    [
        ("CO", "Adams County", "county"),
        ("DC", "District of Columbia", "statewide"),
        ("NJ", "Township of Edison", "local"),
        ("MI", "Bloomfield Twp", "local"),
        ("NY", "Election District 5", "precinct"),
        ("AK", "HD 12", "local"),
    ],
)
def test_district_codes_do_not_override_geographic_labels(
    state: str, name: str, level: str
) -> None:
    frame = parse_tally_enr_json(
        {"ContestData": [_contest(name, 12)]}, source_r2_key="raw/tally.json", state_abbr=state
    )
    assert frame["jurisdiction_level"].tolist() == [level]
