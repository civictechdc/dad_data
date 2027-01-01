"""State totals of mail ballots: there although we hide some counties, and never a way to a hidden count."""

import json
from pathlib import Path

import duckdb
import pytest
from test_answer_tables import _duck_answer_sql, add_functions
from test_mail_answers import _mail_sources

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "answers/contracts/mail_ballot_state_totals.json").read_text())
RULES = {rule["id"]: rule["query"] for rule in CONTRACT["schema"][0]["quality"]}


def totals(whole: tuple | None, counties: list[tuple], state: str = "GA") -> dict:
    """The state's row, from its counts before masks (sent, returned, counted, rejected) and the counties we show."""
    with duckdb.connect() as con:
        add_functions(con, "enough_voters", "share")
        con.execute("""
            CREATE TABLE mail_lifecycle_funnel_7state ("State_Abbr" VARCHAR, "Year" INT, election_id VARCHAR, election_date VARCHAR, mail_channel VARCHAR,
              issuance_regime VARCHAR, source_dataset_id VARCHAR, county_fips_2022 VARCHAR, funnel_identity_ok BOOLEAN,
              stage_3_mailed BIGINT, stage_4_returned BIGINT, stage_7_counted BIGINT, stage_8_rejected_total BIGINT);
            CREATE TABLE mail_ballots_by_status ("State_Abbr" VARCHAR, "Year" INT, election_id VARCHAR, mail_channel VARCHAR,
              state_mailed DOUBLE, state_returned DOUBLE, state_counted DOUBLE, state_rejected DOUBLE);
            CREATE TABLE north_carolina_mail_ballots ("Year" INT, mail_channel VARCHAR, ballots_sent DOUBLE, ballots_returned DOUBLE,
              ballots_accepted DOUBLE, ballots_rejected_total DOUBLE);
        """)
        for number, (*counts, fits) in enumerate(counties):
            con.execute(
                "INSERT INTO mail_lifecycle_funnel_7state VALUES (?, 2026, '2026_general', '2026-11-03', 'domestic_mail', 'no_excuse_absentee', 'file', ?, ?, ?, ?, ?, ?)",
                [state, f"{number:05}", fits, *counts],
            )
        if whole and state == "NC":
            con.execute(
                "INSERT INTO north_carolina_mail_ballots VALUES (2026, 'domestic_mail', ?, ?, ?, ?)",
                whole,
            )
        elif whole:
            con.execute(
                "INSERT INTO mail_ballots_by_status VALUES (?, 2026, '2026_general', 'domestic_mail', ?, ?, ?, ?)",
                [state, *whole],
            )
        con.execute(f"CREATE TABLE answer AS {_duck_answer_sql('mail_ballot_state_totals')}")
        for name, query in RULES.items():
            if name != "hidden_counts_have_totals":
                assert con.execute(query.replace("${object}", "answer")).fetchone() == (0,), name
        found = con.execute("SELECT * FROM answer")
        columns = [column[0] for column in found.description]
        row = found.fetchone()
        return dict(zip(columns, row, strict=True)) if row else {}


SHOWN = (1000, 800, 750, 50, True)
HIDDEN = (None, None, None, None, True)
COUNTS = ("ballots_sent", "ballots_returned", "ballots_counted", "ballots_rejected")


@pytest.mark.parametrize("state", ["GA", "NC"])
def test_a_state_has_its_totals_although_some_counties_are_hidden(state: str) -> None:
    row = totals((3000, 2400, 2280, 120), [SHOWN, HIDDEN, HIDDEN], state)
    assert [row[name] for name in COUNTS] == [3000, 2400, 2280, 120]
    assert (row["counties"], row["counties_with_blanks"]) == (3, 2)
    assert (row["return_rate"], row["rejection_rate"]) == (0.8, 0.05)


@pytest.mark.parametrize(
    "whole,counties,given",
    [
        # With one hidden county, the total is that county's count.
        ((2000, 1600, 1500, 100), [SHOWN, HIDDEN], (False,) * 4),
        # Seven ballots rejected, or seven neither counted nor rejected, in all hidden counties together.
        ((3000, 2400, 2343, 57), [SHOWN, HIDDEN, HIDDEN], (True, False, False, False)),
        ((3000, 2400, 2273, 120), [SHOWN, HIDDEN, HIDDEN], (True, False, False, False)),
        # Seven of the ballots sent didn't come back. Without the ballots sent, nobody can tell.
        ((3000, 2793, 2673, 120), [SHOWN, HIDDEN, HIDDEN], (False, True, True, True)),
        # The ballots sent are there for each county, so here the ballots returned would tell.
        (
            (3000, 2793, 2673, 120),
            [SHOWN, (1000, None, None, None, True), (1000, None, None, None, True)],
            (True, False, False, False),
        ),
        # One county hides the ballots sent and two what became of them.
        (
            (3000, 2400, 2280, 120),
            [SHOWN, (1000, None, None, None, True), HIDDEN],
            (False, True, True, True),
        ),
        # No rejected ballot in the hidden counties points to nobody.
        ((3000, 2400, 2350, 50), [SHOWN, HIDDEN, HIDDEN], (True, True, True, True)),
        # The state's file hides some counts itself, so nobody knows the total.
        (None, [SHOWN, HIDDEN, HIDDEN], (False,) * 4),
        # The file gives no number of rejected ballots.
        (
            None,
            [(1000, 800, 750, None, True), (1000, 800, 750, None, True)],
            (True, True, True, False),
        ),
    ],
)
def test_a_total_that_gives_a_hidden_count_away_is_left_out(whole, counties, given) -> None:
    row = totals(whole, counties)
    assert tuple(row[name] is not None for name in COUNTS) == given


def test_no_rate_where_counts_contradict_each_other_and_no_state_from_one_county() -> None:
    row = totals(None, [SHOWN, (1000, 800, 810, 0, False)])
    assert (
        row["ballots_returned"],
        row["counts_fit"],
        row["return_rate"],
        row["rejection_rate"],
    ) == (1600, False, None, None)
    assert totals(None, [SHOWN], "NV") == {}


def test_the_rule_finds_a_total_that_gives_a_hidden_count_away() -> None:
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE mail_lifecycle_funnel_7state AS SELECT 'GA' AS "State_Abbr", 2026 AS "Year", 'e' AS election_id, 'm' AS mail_channel,
              unnest([1000, NULL, NULL]) AS stage_3_mailed, unnest([800, NULL, NULL]) AS stage_4_returned,
              unnest([750, NULL, NULL]) AS stage_7_counted, unnest([50, NULL, NULL]) AS stage_8_rejected_total;
            CREATE TABLE answer AS SELECT 'GA' AS "State_Abbr", 2026 AS "Year", 'e' AS election_id, 'm' AS mail_channel,
              3000 AS ballots_sent, 2400 AS ballots_returned, 2343 AS ballots_counted, 57 AS ballots_rejected
        """)
        query = RULES["no_total_gives_a_hidden_count_away"].replace("${object}", "answer")
        assert con.execute(query).fetchone() == (1,)
        con.execute("UPDATE answer SET ballots_counted = 2280, ballots_rejected = 120")
        assert con.execute(query).fetchone() == (0,)


def test_the_state_is_added_up_before_its_counties_are_hidden() -> None:
    con = _mail_sources()
    con.execute("DELETE FROM georgia_mail_ballots; DELETE FROM pa_mail_ballots_by_status")
    for county, counted, rejected in (("13001", 500, 40), ("13003", 300, 4), ("13005", 200, 3)):
        for status, ballots in (("A", counted), ("R", rejected)):
            con.execute(
                'INSERT INTO georgia_mail_ballots ("Year", county_fips_2022, county_name, ballot_style, ballot_status, status_reason, voter_count)'
                " VALUES (2026, ?, 'Test', 'ABSENTEE BY MAIL', ?, '', ?)",
                [county, status, ballots],
            )
    # Pennsylvania's file leaves small groups empty before we read it.
    con.execute("""
        INSERT INTO pa_mail_ballots_by_status VALUES
            (2026, '42101', 'Test', 'APPR', 'VOTE RECORDED', '', 50),
            (2026, '42103', 'Test', 'APPR', 'CANCELLED', 'CANC - NO SIGNATURE', NULL)
    """)
    rows = con.execute(f"""
        SELECT DISTINCT "State_Abbr", state_mailed, state_returned, state_counted, state_rejected
        FROM ({_duck_answer_sql("mail_ballots_by_status")}) WHERE "State_Abbr" IN ('GA', 'PA') ORDER BY 1
    """).fetchall()
    assert rows == [("GA", 1047, 1047, 1000, 47), ("PA", None, None, None, None)]
    hidden = con.execute(f"""
        SELECT county_fips_2022, count(*) - count(ballots) FROM ({_duck_answer_sql("mail_ballots_by_status")})
        WHERE "State_Abbr" = 'GA' GROUP BY 1 ORDER BY 1
    """).fetchall()
    assert hidden == [("13001", 0), ("13003", 2), ("13005", 2)]
