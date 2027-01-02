"""Margin of error and Kish effective sample size for CPS disability turnout gaps."""

import json
import math
from pathlib import Path
import shutil

import duckdb
import pyarrow as pa
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import add_functions, answer_sql

import answers


def test_the_margin_of_the_turnout_gap_follows_the_people_asked():
    con = duckdb.connect()
    con.execute("CREATE MACRO share(n, d) AS CASE WHEN d > 0 THEN n / d END")
    con.execute("""CREATE TABLE cps_voting_state AS
        SELECT 2024 AS "Year", 'AA' AS "State_Abbr", 620.0 AS voters, 380.0 AS nonvoters, 50.0 AS disability_voters,
               50.0 AS disability_nonvoters, 570.0 AS nondisability_voters, 330.0 AS nondisability_nonvoters,
               100 AS disability_people, 100.0 AS disability_effective_people, 900.0 AS nondisability_effective_people
        UNION ALL SELECT 2024, 'BB', 620.0, 380.0, 50.0, 50.0, 570.0, 330.0, 400, 400.0, 3600.0
        UNION ALL SELECT 2024, 'CC', 620.0, 380.0, 50.0, 50.0, 570.0, 330.0, 100, 100.0, 900.0""")
    # In the first two states, as many voted as said so. In the third, fewer did.
    con.execute("""CREATE TABLE uf_vep_turnout AS
        SELECT 2024 AS "Year", state AS "State_Abbr", rate AS vep_turnout_rate, NULL::DOUBLE AS highest_office_votes, NULL::DOUBLE AS vep
        FROM (VALUES ('AA', 0.62), ('BB', 0.62), ('CC', 0.5)) v(state, rate)""")
    sql = (answers.ROOT / "sources/cps_voting_disability_state.sql").read_text()
    table = con.execute(sql).df().set_index("State_Abbr").sort_index()
    textbook = 1.96 * (0.5 * 0.5 / 100 + (570 / 900) * (330 / 900) / 900) ** 0.5
    margin = table["raked_disability_turnout_gap_margin"]
    assert margin["AA"] == pytest.approx(textbook)
    assert margin["BB"] == pytest.approx(textbook / 2), "four times the people, half the margin"
    assert table["disability_people"].tolist() == [100, 400, 100]

    # The adjustment to real turnout stretches the gap and its margin alike: move a share a little and see.
    def adjusted(share: float) -> float:
        voted, stayed = share * 0.5 / 0.62, (1 - share) * 0.5 / 0.38
        return voted / (voted + stayed)

    def stretch(share: float) -> float:
        return (adjusted(share + 1e-6) - adjusted(share - 1e-6)) / 2e-6

    parts = ((0.5, 100), (570 / 900, 900))
    expected = 1.96 * sum(stretch(p) ** 2 * p * (1 - p) / n for p, n in parts) ** 0.5
    assert margin["CC"] == pytest.approx(expected, rel=1e-5)


def test_cps_voting_state_kish_effective_sample_size():
    schema = json.loads((answers.ROOT / "sources/cps_voting_state.json").read_text())["schema"][0]
    where = schema["customProperties"][0]["value"]["where"]
    props = {p["name"]: p["transformLogic"] for p in schema["properties"] if "transformLogic" in p}
    con = duckdb.connect()
    add_functions(con, "number", "whole")
    con.execute("""CREATE TABLE raw AS SELECT * FROM (VALUES
        ('30', '1', '10000', '1', '1'), ('40', '1', '10000', '1', '2'), ('50', '1', '40000', '1', '1'),
        ('60', '1', '20000', '2', '1'), ('70', '1', '20000', '2', '2'),
        ('35', '1', '50000', '1', '-1'), ('16', '1', '50000', '1', '1'), ('45', '1', '0', '1', '1')
    ) v(age, citizenship, weight, disability, voted)""")
    cols = (
        "disability_people",
        "disability_effective_people",
        "nondisability_people",
        "nondisability_effective_people",
    )
    select = ", ".join(f"{props[c]} AS {c}" for c in cols)
    n_dis, neff_dis, n_non, neff_non = con.execute(
        f"SELECT {select} FROM raw WHERE {where}"
    ).fetchone()
    assert n_dis == 3 and neff_dis == pytest.approx((1 + 1 + 4) ** 2 / (1 + 1 + 16))
    assert n_non == 2 and neff_non == pytest.approx(2.0)


def test_the_state_table_has_every_state_of_the_survey():
    """Alaska answers the election survey as one office, so the county table has no row for it."""
    kept = [
        "raked_turnout_rate",
        "raked_disability_turnout_rate",
        "raked_nondisability_turnout_rate",
    ]
    kept += [
        "raked_disability_turnout_gap",
        "raked_disability_turnout_gap_margin",
        "disability_people",
    ]
    con = duckdb.connect()
    con.execute(f"""CREATE TABLE cps_disability_state AS SELECT * FROM (VALUES
        (2024, 'AK', 0.64, 0.52, 0.65, -0.13, 0.12, 92), (2024, 'CT', 0.67, 0.61, 0.68, -0.07, 0.13, 178)
        ) v("Year", "State_Abbr", {", ".join(kept)})""")
    table = con.execute(answer_sql("disability_turnout_state")).df()
    contract = json.loads(
        (answers.ROOT / "answers/contracts/disability_turnout_state.json").read_text()
    )
    assert list(table) == [column["name"] for column in contract["schema"][0]["properties"]]
    assert list(table["State_Abbr"]) == ["AK", "CT"]
    assert list(table.iloc[0])[2:] == [0.64, 0.52, 0.65, -0.13, 0.12, 92], (
        "each number in its own column"
    )


def test_cps_disability_gap_margin_boundaries_avoid_inf_and_nan(tmp_path: Path):
    rows = [
        ("Z0", 620.0, 380.0, 50.0, 50.0, 570.0, 330.0, 0, 0.0, 900.0),
        ("R0", 620.0, 380.0, 100.0, 0.0, 520.0, 380.0, 100, 100.0, 900.0),
        ("R1", 620.0, 380.0, 0.0, 100.0, 620.0, 280.0, 100, 100.0, 900.0),
        ("P0", 620.0, 380.0, 0.0, 100.0, 620.0, 280.0, 100, 100.0, 900.0),
        ("P1", 620.0, 380.0, 100.0, 0.0, 520.0, 380.0, 100, 100.0, 900.0),
        ("T0", 620.0, 380.0, 50.0, 50.0, 570.0, 330.0, 100, 100.0, 900.0),
        ("T1", 620.0, 380.0, 50.0, 50.0, 570.0, 330.0, 100, 100.0, 900.0),
        ("NA", 620.0, 380.0, 50.0, 50.0, 570.0, 330.0, 100, 100.0, 900.0),
    ]
    turnout = {"Z0": 0.62, "R0": 0.0, "R1": 1.0, "P0": 0.62, "P1": 0.62, "T0": 0.0, "T1": 1.0}
    cols = [
        "Year",
        "State_Abbr",
        "voters",
        "nonvoters",
        "disability_voters",
        "disability_nonvoters",
        "nondisability_voters",
        "nondisability_nonvoters",
        "disability_people",
        "disability_effective_people",
        "nondisability_effective_people",
    ]
    cps_pa = pa.table(dict(zip(cols, [[2024] * len(rows), *zip(*rows, strict=True)], strict=True)))
    nulls = pa.array([None] * len(turnout), type=pa.float64())
    uf_pa = pa.table(
        {
            "Year": [2024] * len(turnout),
            "State_Abbr": list(turnout),
            "vep_turnout_rate": list(turnout.values()),
            "highest_office_votes": nulls,
            "vep": nulls,
        }
    )
    sql = (answers.ROOT / "sources/cps_voting_disability_state.sql").read_text()
    col = "raked_disability_turnout_gap_margin"

    def check(by_state: dict[str, float | None]) -> None:
        assert all(by_state[s] is None for s in ("Z0", "R0", "R1", "NA"))
        assert all(
            by_state[s] is not None and math.isfinite(by_state[s]) for s in ("P0", "P1", "T0", "T1")
        )
        assert by_state["T0"] == 0.0 and by_state["T1"] == 0.0
        assert by_state["P0"] == pytest.approx(1.96 * ((620 / 900) * (280 / 900) / 900) ** 0.5)
        assert by_state["P1"] == pytest.approx(1.96 * ((520 / 900) * (380 / 900) / 900) ** 0.5)

    con = duckdb.connect()
    add_functions(con, "share")
    con.register("cps_voting_state", cps_pa)
    con.register("uf_vep_turnout", uf_pa)
    check(dict(con.execute(f"SELECT State_Abbr, {col} FROM ({sql})").fetchall()))

    if shutil.which(answers.DOCSPEC):
        out = [("cps_voting_disability_state", ["State_Abbr", col], ["State_Abbr"])]
        ds = _run_docspec(
            tmp_path,
            {"cps_voting_state": cps_pa, "uf_vep_turnout": uf_pa},
            [{"name": "cps_voting_disability_state", "sql": sql}],
            out,
        )["cps_voting_disability_state"]
        check({r["State_Abbr"]: r[col] for r in ds})
