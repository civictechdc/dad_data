"""Numbers from voter lists never give away a group of 1 to 10 people. Each case runs in the build's own engine and in DuckDB."""

import json
from pathlib import Path
import random
import shutil

import duckdb
import pyarrow as pa
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import add_functions, duck_sql

import answers

KINDS = {"year": pa.int64(), "number": pa.float64(), "flag": pa.bool_()}
FUNCTIONS = ("code", "election_kind", "enough_voters", "share", "sort_key", "unless")
SHARES = ("svra_black_share", "svra_white_share", "svra_asian_share")
KEYS = ["Year", "county_fips_2022"]
RACE_FILES = [name for name in answers.SOURCES if name.endswith("_voters_by_race")]


def source(name: str, rows: list[dict]) -> pa.Table:
    """A source as the build reads it: every column that it declares, with the ones left out empty."""
    kinds = answers.SOURCES[name]["columns"]
    assert all(row.keys() <= kinds.keys() for row in rows)
    rule = {c: kind["rule"] if isinstance(kind, dict) else kind for c, kind in kinds.items()}
    fields = [(c, KINDS.get(kind, pa.string())) for c, kind in rule.items()]
    return pa.Table.from_pylist(rows, schema=pa.schema(fields))


def duck(given: dict[str, pa.Table]) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"threads": 1})
    con.execute("""CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b),
        (a, b, c) AS regexp_matches(a, b, c)""")
    add_functions(con, *FUNCTIONS)
    for name, table in given.items():
        con.register(name, table)
    return con


@pytest.fixture(params=["docspec", "duckdb"])
def build(request, tmp_path: Path):
    """Builds answer tables in order, each from the given ones and those before it. Returns the last one's rows."""

    def in_docspec(tables: list[str], given: dict[str, pa.Table], columns: list[str]) -> list[dict]:
        if shutil.which(answers.DOCSPEC) is None:
            pytest.skip("docspec binary not available")
        steps = [{"name": t, "sql": answers.table_step(t)[0]["sql"]} for t in tables]
        return _run_docspec(tmp_path, given, steps, [(tables[-1], columns, KEYS)])[tables[-1]]

    def in_duckdb(tables: list[str], given: dict[str, pa.Table], columns: list[str]) -> list[dict]:
        con = duck(given)
        for name in tables:
            con.execute(f"CREATE TABLE {name} AS {duck_sql(name)}")
        chosen = ", ".join(f'"{c}"' for c in columns)
        found = con.execute(f"SELECT {chosen} FROM {tables[-1]} ORDER BY {', '.join(KEYS)}")
        return found.to_arrow_table().to_pylist()

    return {"docspec": in_docspec, "duckdb": in_duckdb}[request.param]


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
    "of two that add up to 12 one could be 11": ({"B": 6, "A": 6, "W": 588}, (None, 0.98, None)),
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
            # What is left over is nobody, or it leaves room for 11 people in any one of the groups held back.
            assert left_over == 0 or left_over - max(sum(n < 11 for n in held_back) - 1, 0) >= 11, (
                voters
            )
        kind = "some held back" if held_back else "none held back"
        seen[f"some shares, {kind}" if any(shown.values()) else "none"] += 1
    assert len(found) == 3000 and min(seen.values()) > 100, seen


CHURN = ("voter_churn_rate", "sentinel_eb_posterior_churn_rate", "sentinel_churn_anomaly_z", "sentinel_churn_anomaly_flag", "sentinel_source_license")  # fmt: skip
SCORES = (
    "observed_removal_rate",
    "eb_posterior_churn_rate",
    "excess_churn_zscore",
    "is_churn_anomaly_flag",
)


def voter_lists(counties: dict[str, tuple[int, int]]) -> dict[str, pa.Table]:
    """A score for each county, all with an upstream rate of 5%, and two copies of the voter list for the ones in `counties`."""
    score = {
        "State_Abbr": "NC",
        "eric_status": "never_eric",
        "days": 30,
        "removal_rate": 0.05,
        "expected_rate": 0.04,
    }
    score |= {"modeled_rate": 0.045, "modeled_low": 0.03, "modeled_high": 0.06, "unusual_score": 1.0, "reason_mix_score": 0.1, "is_unusual": False}  # fmt: skip
    scores = [
        score | {"Year": 2026, "county_fips_2022": county, "source": "sentinel_roll_panel"}
        for county in ["37001", *counties]
    ]
    scores.append(
        score | {"Year": 2024, "county_fips_2022": "37001", "source": "eavs_a12_national"}
    )
    dates = {
        "first_date": "2026-11-14",
        "last_date": "2026-12-14",
        "race": "ALL",
        "is_hidden": False,
        "license": "CC0-1.0",
    }
    changes = [
        dates | {"county_fips_2022": county, "change": f"active_to_{change}", "voters": n}
        for county, (removed, kept) in counties.items()
        for change, n in (("removed", removed), ("active", kept))
    ]
    survey = {"Year": [2024], "county_fips_2022": ["37001"], "voter_churn_rate": [0.05]}
    return {
        "voter_removal_scores": source("voter_removal_scores", scores),
        "voter_list_changes": source("voter_list_changes", changes),
        "mart_3_list_maintenance_policy": pa.table(survey),
    }


def test_a_rate_from_voter_lists_needs_the_lists_to_show_enough_voters(build) -> None:
    """37001 has a rate from its voter list for 2026, but no lists here to check it with, and one from the survey for 2024."""
    given = voter_lists({"37003": (5, 95), "37005": (50, 950), "37007": (100, 900)})
    rows = build(["voter_roll_churn"], given, [*KEYS, *CHURN])
    withheld = (None, None, None, None)
    assert {(r["Year"], r["county_fips_2022"]): tuple(r[c] for c in CHURN) for r in rows} == {
        (2026, "37001"): (*withheld, None),
        (2026, "37003"): (*withheld, "CC0-1.0"),
        (2026, "37005"): (0.05, 0.045, 1.0, False, "CC0-1.0"),
        # The lists give 10%, so the model's numbers, made from an upstream 5%, stand for some other count of voters.
        (2026, "37007"): (0.1, None, None, None, "CC0-1.0"),
        (2024, "37001"): (0.05, 0.045, 1.0, False, "EAVS_PUBLIC_DOMAIN"),
    }


def test_the_published_scores_show_only_rates_that_the_lists_confirm(build) -> None:
    given = voter_lists({"37003": (5, 95), "37005": (50, 950), "37007": (100, 900)})
    tables = ["voter_roll_churn", "sentinel_churn_anomaly_scores"]
    rows = build(tables, given, [*KEYS, *SCORES])
    shown, withheld = (0.05, 0.045, 1.0, False), (None, None, None, None)
    assert {(r["Year"], r["county_fips_2022"]): tuple(r[c] for c in SCORES) for r in rows} == {
        (2026, "37001"): withheld,
        (2026, "37003"): withheld,
        (2026, "37005"): shown,
        (2026, "37007"): withheld,
        (2024, "37001"): shown,
    }
