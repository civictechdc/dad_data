"""Planted survey discrepancies and checks against the public correction lists."""

from __future__ import annotations

import json

import duckdb
import pytest
from test_survey_rules import HERE, _source_table_ddl, wrong_rows


@pytest.fixture
def state_files():
    schema = json.loads((HERE / "survey_state_files.json").read_text())["schema"][0]
    with duckdb.connect() as con:
        for source in schema["customProperties"][0]["value"]["from"]:
            if not source.startswith("survey_"):
                con.execute(_source_table_ddl(source))
        con.execute(
            """
            CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE);
            CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);
            CREATE TABLE survey_corrections (survey_row VARCHAR, official_ballots BIGINT);
            CREATE VIEW survey_unmarked_numbers AS
                SELECT * FROM survey_numbers WHERE eavs_row_id NOT LIKE '%|MARKED|%';
            CREATE VIEW survey_state_files AS """
            + (HERE / "survey_state_files.sql").read_text()
        )
        yield con


@pytest.mark.parametrize(
    ("table", "state", "grade"),
    [
        ("md_turnout_county", "MD", "snapshot_offset"),
        ("in_turnout_county", "IN", "same_vrs_export"),
    ],
)
def test_other_state_files_keep_the_five_percent_limit(state_files, table, state, grade):
    for i, number in enumerate((95000, 105000, 94999, 105001), start=1):
        code = f"0100{i}"
        state_files.execute(
            f'INSERT INTO {table} ("State_Abbr", "Year", county_fips_2022, ballots_cast) '
            "VALUES (?, 2020, ?, 100000)",
            [state, code],
        )
        state_files.execute(
            "INSERT INTO survey_numbers VALUES (?, 'turnout_tot', ?)",
            [f"2020|{state}|{code}00000|TEST|1", number],
        )
    assert state_files.sql(
        "SELECT comparison_grade, count(*) FROM survey_state_files GROUP BY 1"
    ).fetchall() == [(grade, 4)]
    assert sorted(row[2] for row in wrong_rows(state_files, "survey_state_files")) == [
        94999,
        105001,
    ]


def test_exact_canvass_distinguishes_a_shared_offset_from_an_outlier(state_files):
    # The unmarked median is +1%. A marked cluster must not move it toward +4%.
    values = [101000, 101000, 101000, 101000, 103000, 103001, 105001]
    for i, number in enumerate(values + [104000] * 7):
        code = f"{1001 + i:05}"
        name = "MARKED" if i >= len(values) else "TEST"
        state_files.execute(
            'INSERT INTO al_turnout_by_race ("State_Abbr", "Year", county_fips_2022, ballots_cast) '
            "VALUES ('AL', 2020, ?, 100000)",
            [code],
        )
        state_files.execute(
            "INSERT INTO survey_numbers VALUES (?, 'turnout_tot', ?)",
            [f"2020|AL|{code}00000|{name}|1", number],
        )
    assert sorted(row[2] for row in wrong_rows(state_files, "survey_state_files")) == [
        103001,
        105001,
    ]
    assert wrong_rows(state_files, "survey_state_files", 1) == []


def test_lone_exact_canvass_keeps_the_absolute_limit(state_files):
    state_files.execute("""
        INSERT INTO al_turnout_by_race ("State_Abbr", "Year", county_fips_2022, ballots_cast)
            VALUES ('AL', 2020, '01001', 100000), ('AL', 2022, '01001', 100000);
        INSERT INTO survey_numbers VALUES
            ('2020|AL|0100100000|BIG|1', 'turnout_tot', 96000),
            ('2022|AL|0100100000|BIG|1', 'turnout_tot', 99000);
        """)
    assert [row[2] for row in wrong_rows(state_files, "survey_state_files")] == [96000]


def test_nj_notice_results_are_omitted_once_without_swapping_them():
    from test_corrections import read

    # Three counties and the state already had both marks in 2008 for a different reason.
    expected = {f"34{i:03}00000" for i in range(1, 42, 2)} | {""}
    corrections = read("corrections.csv")
    for year in ("2008", "2010"):
        for question in ("confnotc_nochange", "confnotc_unret"):
            rows = [
                row
                for row in corrections
                if row["State_Abbr"] == "NJ"
                and row["Year"] == year
                and question in row["columns"].split(";")
            ]
            assert sorted(row["FIPSCode"] for row in rows) == sorted(expected)
            for row in rows:
                assert row["action"] == "blank"
                assert row["level"] == ("row" if row["FIPSCode"] else "state_total")
