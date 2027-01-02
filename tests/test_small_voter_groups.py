"""Shares of voters by race never give away a group of 1 to 10 people. Each case runs in the build's own engine and in DuckDB."""

import json
import random

from conftest import KEYS, duck, source
import pytest
from test_answer_tables import duck_sql

import answers

SHARES = ("svra_black_share", "svra_white_share", "svra_asian_share")
RACE_FILES = [name for name in answers.SOURCES if name.endswith("_voters_by_race")]


def shares_by_race(build, **files: list[dict]) -> dict[str, tuple]:
    given = {name: source(name, files.get(name, [])) for name in RACE_FILES}
    rows = build(["voters_by_race"], given, [*KEYS, *SHARES])
    return {row["county_fips_2022"]: tuple(row[c] for c in SHARES) for row in rows}


def north_carolina(county: str, voters: dict[str, float | None]) -> list[dict]:
    place = {"Year": 2026, "county_fips_2022": county, "status": "A"}
    return [place | {"race_code": race, "voter_count": n} for race, n in voters.items()]


# Voters by race, as the list codes it (O is any other race), and the shares that are Black, white and Asian.
COUNTIES = {
    "the other group gives a small one away": ({"B": 5, "W": 95}, (None, None, None)),
    "a third group has no number": ({"B": 5, "W": 95, "A": None}, (None, None, None)),
    "nobody is a true zero": ({"B": 5, "W": 95, "A": 0}, (None, None, 0.0)),
    "without one number the whole is unknown": (
        {"B": 500, "W": 400, "A": None, "O": 100},
        (None, None, None),
    ),
    "a code is no count": ({"B": 500, "W": 400, "A": -1, "O": 100}, (None, None, None)),
    "a small one hides among other races": (
        {"B": 5, "W": 500, "A": 40, "O": 455},
        (None, 0.5, 0.04),
    ),
    "too few of those, so the next smallest goes too": (
        {"B": 5, "W": 750, "A": 240, "O": 5},
        (None, 0.75, None),
    ),
    "two that add up to 11 are each under 11": ({"B": 6, "A": 5, "W": 489}, (None, None, None)),
    "of two that add up to 12 one could be 11": ({"B": 6, "A": 6, "W": 588}, (None, None, None)),
    "of two that add up to 13 slack exceeds 11": (
        {"B": 6, "A": 7, "W": 587},
        (None, 587 / 600, None),
    ),
    "the other races are few themselves": (
        {"B": 100, "W": 250, "A": 46, "O": 4},
        (0.25, 0.625, None),
    ),
    "a county of ten": ({"W": 10, "B": 0}, (None, None, None)),
    "enough of everyone": ({"B": 11, "W": 78, "A": 11}, (0.11, 0.78, 0.11)),
}


def test_a_small_group_has_no_share_and_no_other_share_gives_it_away(build) -> None:
    counties = {f"37{i:03}": case for i, case in enumerate(COUNTIES)}
    rows = [
        r for county, case in counties.items() for r in north_carolina(county, COUNTIES[case][0])
    ]
    found = shares_by_race(build, nc_voters_by_race=rows)
    assert {case: found[county] for county, case in counties.items()} == {
        case: expected for case, (_, expected) in COUNTIES.items()
    }


def test_every_state_follows_the_same_rule(build) -> None:
    """The other states' files have a column for each group, or a row for each as Florida's does."""

    def columns(county: str, whole: float, black: float, white: float) -> dict:
        voters = {"registered_voters": whole, "voters_black": black, "voters_white": white}
        return {"Year": 2024, "county_fips_2022": county} | voters

    def florida(county: str, black: float | None, white: float) -> list[dict]:
        place = {"Year": 2024, "county_fips_2022": county, "election": "general"}
        groups = {"Black": black, "White": white, "County Total": 9999}
        return [place | {"race_group": race, "voters": n} for race, n in groups.items()]

    # In turn: a small group, enough of everyone, and groups that add up to more than the whole.
    found = shares_by_race(
        build,
        **{
            f"{state}_voters_by_race": [
                columns(f"{fips}001", 100, 5, 95),
                columns(f"{fips}003", 1000, 250, 500),
                columns(f"{fips}005", 1000, 700, 500),
            ]
            for state, fips in (("al", "01"), ("la", "22"), ("sc", "45"))
        },
        # The last one has no number for its Black voters.
        fl_voters_by_race=[
            *florida("12001", 5, 95),
            *florida("12003", 250, 750),
            *florida("12005", None, 750),
        ],
    )
    nothing = (None, None, None)
    expected = {f"{fips}00{i}": nothing for fips in ("01", "12", "22", "45") for i in (1, 5)}
    expected |= {f"{fips}003": (0.25, 0.5, None) for fips in ("01", "22", "45")}
    assert found == expected | {"12003": (0.25, 0.75, None)}


@pytest.mark.parametrize("state", ["al", "sc"])
def test_groups_that_add_up_to_more_than_the_whole_have_no_shares(build, state: str) -> None:
    """Every voter is in one group on these states' forms, so one of the numbers is wrong. The small groups count too."""
    # Of 100 voters: white, Black, Hispanic and Asian.
    counties = {
        "the large ones are the whole, and 5 more are Hispanic": (60, 40, 5, 0),
        "the large ones leave 5, and 17 are in small groups": (60, 35, 8, 9),
        "one number is a code": (60, 50, -99, 0),
        "all four fit": (60, 29, 11, 0),
    }
    groups = [f"voters_{race}" for race in ("white", "black", "hispanic", "asian")]
    rows = [
        {"Year": 2024, "county_fips_2022": county, "registered_voters": 100}
        | dict(zip(groups, voters, strict=True))
        for county, voters in counties.items()
    ]
    found = shares_by_race(build, **{f"{state}_voters_by_race": rows})
    nothing = dict.fromkeys(counties, (None, None, None))
    assert found == nothing | {"all four fit": (0.29, 0.6, 0.0)}


def test_each_group_in_floridas_workbook_is_counted_once(build) -> None:
    """The state writes "White, Not Hispanic", and our copy of its newest file has short codes instead."""
    workbook = json.loads((answers.ROOT / "sources/fl_bookclosing_race_party.json").read_text())
    columns = [server["customProperties"][0]["value"] for server in workbook["servers"]]
    names = {column["add"]["race_group"]: column["columns"][1] for column in columns}
    assert names["white"] == "White, Not Hispanic" and len(names) == 8
    # And 7 or 8 of each other race.
    voters = {"white": 600, "black": 150, "hispanic": 200, "api": 20}
    rows = [
        {"Year": 2024, "county_fips_2022": county, "election": "general"}
        | {"race_group": label, "voters": voters.get(race, 7 if race == "other" else 8)}
        for county, labels in (("12001", names), ("12003", {race: race for race in names}))
        for race, label in labels.items()
    ]
    given = {name: source(name, rows if name.startswith("fl") else []) for name in RACE_FILES}
    shares = [f"svra_{race}_share" for race in ("white", "black", "hispanic", "asian")]
    whole = sum(voters.values()) + 31
    expected = [pytest.approx(n / whole) for n in voters.values()]
    found = build(["voters_by_race"], given, [*KEYS, *shares])
    assert [[row[share] for share in shares] for row in found] == [expected, expected]


def test_no_sum_that_a_reader_can_do_finds_a_small_group() -> None:
    """Takes the shares that are out from the whole, as a reader could, in 3,000 counties made up at random."""
    dice = random.Random(11)
    sizes = [
        lambda: 0,
        lambda: dice.randint(1, 10),
        lambda: dice.randint(11, 30),
        lambda: dice.randint(31, 900),
    ]
    counties = {f"{i:05}": {race: dice.choice(sizes)() for race in "BWAO"} for i in range(3000)}
    rows = [row for county, voters in counties.items() for row in north_carolina(county, voters)]
    con = duck({name: source(name, rows if name.startswith("nc") else []) for name in RACE_FILES})
    found = con.execute(
        f"SELECT county_fips_2022, {', '.join(SHARES)} FROM ({duck_sql('voters_by_race')})"
    ).fetchall()
    seen = {"some shares, none held back": 0, "some shares, some held back": 0, "none": 0}
    for county, *shares in found:
        voters = counties[county]
        whole = sum(voters.values())
        shown = {
            race: round(share * whole)
            for race, share in zip("BWA", shares, strict=True)
            if share is not None
        }
        assert shown == {race: voters[race] for race in shown}
        assert all(n == 0 or n >= 11 for n in shown.values()), voters
        held_back = [n for race, n in voters.items() if race in "BWA" and race not in shown and n]
        if any(shown.values()):
            left_over = whole - sum(shown.values())
            # What is left over is nobody, or leaves > 11 slack for >= 2 hidden groups (or >= 11 for 1).
            small_held = sum(n < 11 for n in held_back)
            slack = left_over - max(small_held - 1, 0)
            assert left_over == 0 or (slack > 11 if small_held >= 2 else slack >= 11), voters
        kind = "some held back" if held_back else "none held back"
        seen[f"some shares, {kind}" if any(shown.values()) else "none"] += 1
    assert len(found) == 3000 and min(seen.values()) > 100, seen
