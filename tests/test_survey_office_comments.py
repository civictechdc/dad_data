"""The comments of election offices: next to the right office, the right numbers, and none changed."""

import json
import re

import duckdb
import pytest
from test_answer_tables import duck_sql

import answers

ASSETS = answers.ROOT / "answers" / "assets"
CONTRACT = json.loads(
    (answers.ROOT / "answers" / "contracts" / "survey_office_comments.json").read_text()
)
RULES = {rule["id"]: rule for rule in CONTRACT["schema"][0]["quality"]}


def table(*comments: tuple) -> duckdb.DuckDBPyConnection:
    """The answer table for these comments: year, code, questions, office name and words."""
    con = duckdb.connect()
    con.execute(
        "CREATE MACRO regexp_like(text, pattern, flags := '') AS regexp_matches(text, pattern, flags)"
    )
    con.execute(f"""
        CREATE TABLE survey_comments ("Year" BIGINT, survey_code VARCHAR, questions VARCHAR, office_name VARCHAR, comment VARCHAR);
        CREATE TABLE survey_comment_topics AS SELECT * FROM read_csv('{ASSETS / "survey_comment_topics.csv"}');
        CREATE TABLE dim_state AS SELECT * FROM (VALUES ('CA', '06'), ('WI', '55')) s ("State_Abbr", state_fips);
        CREATE TABLE jurisdictions AS SELECT split_part(id, '|', 1)::BIGINT AS "Year", split_part(id, '|', 2) AS "State_Abbr",
          split_part(id, '|', 4) AS "Jurisdiction_Name", id AS eavs_row_id, split_part(id, '|', 3) AS canonical_geo_id
          FROM (SELECT unnest(['2018|CA|0608100000|SAN MATEO COUNTY|1', '2018|CA|608300000|SANTA BARBARA COUNTY|1',
            '2010|WI|NA|ADAMS COUNTY|1', '2010|WI|NA|DANE COUNTY|1', '2014|WI|00100|CITY OF ABBOTSFORD|1',
            '2018|CA|0608100000|SAN MATEO COUNTY|2']) AS id
            UNION ALL SELECT '2018|CA|06999' || lpad(n::VARCHAR, 5, '0') || '|OFFICE|1' FROM range(150) r(n));
        CREATE TABLE survey_inconsistent_numbers AS SELECT * FROM (VALUES
          ('2018|CA|0608100000|SAN MATEO COUNTY|1', 'rej_tot'), ('2018|CA|0608100000|SAN MATEO COUNTY|1', 'rej_us'),
          ('2018|CA|0608100000|SAN MATEO COUNTY|1', 'mail_rej_tot'), (NULL, 'rej_tot')) n (eavs_row_id, question);
        CREATE TABLE survey_unanswered_numbers AS SELECT * FROM (VALUES
          ('2018|CA|608300000|SANTA BARBARA COUNTY|1', 'mail_rej_tot')) n (eavs_row_id, question)""")
    con.executemany("INSERT INTO survey_comments VALUES (?, ?, ?, ?, ?)", comments)
    con.execute(f"CREATE TABLE survey_office_comments AS {duck_sql('survey_office_comments')}")
    return con


def test_a_comment_stands_next_to_the_numbers_it_is_about():
    con = table(
        (2018, "0608100000", "B18 to B22", "San Mateo", "Should be 36, 0, 36."),
        (2018, "0608100000", "C3", "San Mateo", "All of them."),
        (2018, "0608300000", "C4", "Santa Barbara", "Not tracked."),
    )
    rows = con.sql(
        "SELECT eavs_row_id, topic, numbers_marked, numbers_unanswered FROM survey_office_comments ORDER BY questions"
    ).fetchall()
    assert rows == [
        (
            "2018|CA|0608100000|SAN MATEO COUNTY|1",
            "Rejected ballots of military and overseas voters",
            2,
            0,
        ),
        ("2018|CA|0608100000|SAN MATEO COUNTY|1", "Mail ballots counted", 0, 0),
        ("2018|CA|608300000|SANTA BARBARA COUNTY|1", "Mail ballots rejected", 0, 1),
    ]


def test_wisconsin_offices_are_found_by_name_or_by_the_end_of_their_code():
    con = table(
        (2010, "5500100000", "A1", "ADAMS", "Counted by the towns."),
        (2010, "5502500000", "A1", "DANE", "Counted by the towns."),
        (2014, "5500100100", "A1", "CITY OF ABBOTSFORD - 10201", "In two counties."),
        (2012, "5500171370", "A1", "TOWN OF QUINCY - Ward 1", "A ward has no row."),
    )
    rows = con.sql(
        "SELECT place_name, eavs_row_id IS NULL, offices_with_same_comment, numbers_marked FROM survey_office_comments ORDER BY 1"
    ).fetchall()
    assert rows == [
        ("ADAMS COUNTY", False, 2, 0),
        ("CITY OF ABBOTSFORD", False, 1, 0),
        ("DANE COUNTY", False, 2, 0),
        ("TOWN OF QUINCY - Ward 1", True, 1, None),
    ]


def broken(con: duckdb.DuckDBPyConnection, rule: str) -> int:
    query = RULES[rule]["query"].replace("${object}", "survey_office_comments")
    con.execute("DROP MACRO regexp_like")  # answers.py runs the rules in plain DuckDB
    return con.sql(query).fetchall()[0][0]


@pytest.mark.parametrize(
    ("words", "found"), [("All zeros are true zeros.", 1), ("We don't keep this.", 0)]
)
def test_a_zero_that_the_office_confirms_may_not_be_read_as_no_answer(words, found):
    con = table((2018, "0608300000", "C4", "Santa Barbara", words))
    assert broken(con, "true_zeros_are_kept") == found


def test_a_state_whose_offices_are_not_found_breaks_the_rule():
    known = [(2018, f"06999{n:05}", "C3", "Office", "Words") for n in range(150)]
    unknown = [(2018, f"06888{n:05}", "C3", "Nowhere", "Words") for n in range(151)]
    assert broken(table(*known, *unknown), "offices_are_found") == 1
    assert broken(table(*known, *unknown[:140]), "offices_are_found") == 0


def test_every_topic_names_numbers_that_the_survey_table_has_and_no_question_has_two():
    con = duckdb.connect()
    topics = con.sql(f"FROM read_csv('{ASSETS / 'survey_comment_topics.csv'}')").fetchall()
    # The reader of the survey lists every column of its table.
    names = set(re.findall(r"\w+", (answers.ROOT / "sources" / "survey_numbers.json").read_text()))
    for first, last, questions, topic, numbers in topics:
        assert first <= last and topic, questions
        for pattern in (numbers or "").split(";"):
            found = [name for name in names if re.fullmatch(pattern.replace("*", ".*"), name)]
            assert found or not pattern, f"{questions} {first}: {pattern}"
    for year in range(2010, 2026, 2):
        named = [questions for first, last, questions, *_ in topics if first <= year <= last]
        assert len(named) == len(set(named)), year
