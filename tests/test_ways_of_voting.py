"""The ways of voting against the state's own count of ballots."""

import duckdb
import pytest
from test_survey_rules import wrong_rows


@pytest.mark.parametrize(
    ("parts", "official", "answered", "found"),
    [
        ((700, 300), 1_000, False, []),
        # A few more than the state counted, such as rejected ballots, prove nothing.
        ((740, 300), 1_000, False, []),
        ((800, 300), 1_000, False, [("2012|UT|4900700000|CARBON COUNTY|1", 1_000, 1_100)]),
        ((800, 300), 1_000, True, []),
        ((800, 300), None, False, []),
    ],
)
def test_the_ways_of_voting_are_not_more_than_the_count_we_show(parts, official, answered, found):
    con = duckdb.connect()
    con.execute(f"""
        CREATE TABLE survey_unmarked_numbers AS SELECT '2012|UT|4900700000|CARBON COUNTY|1' AS eavs_row_id,
          2012 AS "Year", 'UT' AS "State_Abbr", '4900700000' AS office_code, * FROM (VALUES
          ('turnout_ed', {parts[0]}), ('turnout_ev', {parts[1]}), ('mail_ret', 900)) AS answer (question, number);
        CREATE TABLE survey_lists AS SELECT 'turnout_tot' AS total, question, true AS adds_up
          FROM (VALUES ('turnout_ed'), ('turnout_ev')) AS part (question);
        CREATE TABLE survey_corrections AS SELECT '2012|UT|4900700000|CARBON COUNTY' AS survey_row,
          'row' AS level, CAST({official or "NULL"} AS BIGINT) AS official_ballots;
        CREATE TABLE survey_answers AS SELECT 'ways_fit_official_count' AS rule, 'UT' AS "State_Abbr",
          '4900700000' AS place_id, '2012' AS years WHERE {answered}""")
    assert wrong_rows(con, "survey_unmarked_numbers") == found
