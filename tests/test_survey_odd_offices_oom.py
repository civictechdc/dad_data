"""Check the office readings at their cutoffs and inspect DataFusion's actual sort plan."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import subprocess

import duckdb
import pytest
from test_survey_oom_parity import HERE, ROOT, _connect, _create_survey_lists_sql, _find_docspec
from test_survey_oom_twins import BASE_DDL, _put_office


@pytest.fixture
def offices() -> Iterator[duckdb.DuckDBPyConnection]:
    con = _connect()
    con.execute(
        _create_survey_lists_sql()
        + BASE_DDL
        + f"CREATE TABLE survey_limits AS FROM read_csv('{HERE / 'survey_limits.csv'}');"
        + 'CREATE TABLE county_deaths ("Year" BIGINT, county_fips VARCHAR, deaths BIGINT);'
    )
    # The second-lowest year is exactly one fifth of the median or just below it.
    # Pre-2008 values count toward history. Low-median offices count toward the state denominator.
    for office in range(10):
        for year in range(2006, 2018, 2):
            value = 100
            if office < 2:
                value = {2006: 60 - office, 2016: 6}.get(year, 300)
            _put_office(con, year, "FB", str(office), {"reg_tot": value})

    # A subset cannot exceed the total, even by one and without inactive counts.
    for place, active in (("Shelburne", 5102), ("one", 5032), ("equal", 5031), ("below", 5030)):
        _put_office(con, 2012, "VT", place, {"regist_tot": 5031, "regist_actv": active})
    _put_office(con, 2012, "VT", "missing", {"regist_actv": 5102})

    # An independent mail count can fill the gap without an earlier survey or statewide mail use.
    for code, counted in (("yes", 200), ("no", 100)):
        values = {"turnout_tot": 1000, "turnout_ed": 800, "turnout_mail": 0, "mail_count": counted}
        _put_office(con, 2022, "LO", code, values)

    # Tied largest parts each get a reading. A larger sibling instead flags just the total.
    for code, moved in (("tie", 300), ("larger", 340)):
        values = {"remov_tot": 300, "remov_death": 300, "remov_moved": moved, "remov_novote": 23}
        _put_office(con, 2022, "PT", code, values)

    # The same high office qualifies for both death checks. A second low office suppresses
    # only the swap. In both cases the prior-year comparison must appear exactly once.
    for state, prefix, third in (("DT", "90", 175), ("DL", "91", 50)):
        for i, removed in enumerate((600, 200, third, 175, 175, 175)):
            fips = f"{prefix}{i:03}"
            con.execute(
                "INSERT INTO county_deaths VALUES (2022, ?, ?)", [fips, 300 if i == 1 else 100]
            )
            values = {"remov_death": removed, "remov_tot": 1500 if i == 0 else 500}
            _put_office(con, 2022, state, fips, values)
        con.execute("INSERT INTO county_deaths VALUES (2020, ?, 100)", [prefix + "000"])
        _put_office(con, 2020, state, prefix + "000", {"remov_death": 120})

    con.execute(
        f"CREATE TABLE survey_ways_of_voting AS {(HERE / 'survey_ways_of_voting.sql').read_text()}"
    )
    yield con
    con.close()


def test_office_candidates_preserve_denominators_peers_and_ties(
    offices: duckdb.DuckDBPyConnection,
) -> None:
    sql = (HERE / "survey_odd_offices.sql").read_text()
    rows = offices.execute(f"""
        SELECT "State_Abbr", split_part(eavs_row_id, '|', 3), reading, question, number, other_number
        FROM ({sql}) AS readings ORDER BY ALL
    """).fetchall()
    assert offices.execute(f"""
        SELECT count(*) FROM ({sql}) WHERE question = 'regist_actv'
        AND reading = 'above_its_limit' AND clearly_wrong AND NOT answered
    """).fetchone() == (2,)
    assert rows == [
        ("DL", "91000", "remov_death_above_deaths", "remov_death", 600, 200),
        ("DT", "90000", "remov_death_above_deaths", "remov_death", 600, 200),
        ("DT", "90000", "remov_death_swapped", "remov_death", 600, 200),
        ("DT", "90001", "remov_death_swapped", "remov_death", 200, 600),
        ("FB", "0", "far_below_usual", "reg_tot", 6, 300),
        ("LO", "yes", "voters_left_over", "turnout_mail", 0, 200),
        ("PT", "larger", "total_below_a_part", "remov_tot", 300, 340),
        ("PT", "tie", "part_is_the_total", "remov_death", 300, 623),
        ("PT", "tie", "part_is_the_total", "remov_moved", 300, 623),
        ("VT", "Shelburne", "above_its_limit", "regist_actv", 5102, 5031),
        ("VT", "Shelburne", "total_below_a_part", "regist_tot", 5031, 5102),
        ("VT", "one", "above_its_limit", "regist_actv", 5032, 5031),
        ("VT", "one", "total_below_a_part", "regist_tot", 5031, 5032),
    ]


def test_datafusion_ranks_each_swap_population_once_and_matches_duckdb(
    offices: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    """Mail and death swaps each need one name sort, even though they compare pairs."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")
    inputs = []
    for (table,) in offices.execute("SHOW TABLES").fetchall():
        path = tmp_path / f"{table}.parquet"
        offices.execute(f"COPY {table} TO '{path}' (FORMAT parquet)")
        inputs.append({"kind": "parquet", "name": table, "path": str(path.resolve())})
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sql = (HERE / "survey_odd_offices.sql").read_text()
    job = {
        "id": "office_sorts",
        "scratch": str(scratch.resolve()),
        "inputs": inputs,
        "steps": [
            {"name": "explained", "sql": f"EXPLAIN {sql}", "materialize": True},
            {"name": "readings", "sql": sql, "materialize": True},
        ],
        "queries": [
            {
                "name": "physical",
                "sql": "SELECT plan FROM explained WHERE plan_type = 'physical_plan'",
            },
            {"name": "results", "sql": "SELECT * FROM readings"},
        ],
        "outputs": [],
    }
    spec = tmp_path / "job.json"
    spec.write_text(json.dumps(job), encoding="utf-8")
    limits = json.loads((ROOT / "limits.json").read_text(encoding="utf-8"))
    limits["memory_bytes"] //= 2
    stress = tmp_path / "limits.json"
    stress.write_text(json.dumps(limits), encoding="utf-8")
    result = subprocess.run(
        [docspec, "--limits", str(stress.resolve()), "job", "--spec", str(spec.resolve())],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    physical, results = json.loads(result.stdout)["queries"]
    plan = physical["data"][0]["plan"]
    sorts = [line for line in plan.splitlines() if "SortExec:" in line]
    assert len([line for line in sorts if "regexp_replace(office_name" in line]) == 2, sorts
    actual = [tuple(row[col] for col in results["columns"]) for row in results["data"]]
    assert sorted(actual) == sorted(offices.execute(sql).fetchall())
