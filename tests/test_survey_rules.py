import csv

"""The survey rules find mistakes made on purpose, and leave real changes alone."""

import json
from pathlib import Path
import re

from ddk.odcs_sql_runner import evaluate_catalog_quality
import duckdb
import pytest

HERE = Path(__file__).resolve().parents[1] / "sources"
COUNTIES = ["01001", "01003", "01005", "01007", "01009"]
NAMES = dict(zip(COUNTIES, ["AUTAUGA", "BALDWIN", "BARBOUR", "BIBB", "BLOUNT"], strict=True))


def broken_rules(folder: Path, change: str = "", answer: tuple | None = None) -> dict[str, int]:
    """Build survey_places from five steady counties after `change`, and count what each rule finds."""
    con = duckdb.connect()
    con.execute("CREATE MACRO place_key(name) AS regexp_replace(upper(name), '[^A-Z]', '', 'g')")
    con.execute(
        "CREATE TABLE counties (county_fips_2022 VARCHAR, State_Abbr VARCHAR, county_name VARCHAR)"
    )
    con.executemany("INSERT INTO counties VALUES (?, 'AL', ?)", list(NAMES.items()))
    con.execute("""
        CREATE TABLE census_places AS SELECT county_fips_2022 AS place_id, State_Abbr,
          county_name AS place_name, place_key(county_name) AS place_key FROM counties;
        CREATE TABLE survey_counts AS SELECT county_fips_2022 || year AS eavs_row_id, year AS "Year",
          State_Abbr, county_name AS office_name, 10000 AS registered_voters,
          CASE WHEN year % 4 = 0 THEN 7000 ELSE 5000 END AS ballots
          FROM counties, range(2004, 2026, 2) years(year);
        CREATE TABLE survey_place_codes AS SELECT eavs_row_id, left(eavs_row_id, 5) AS place_id,
          left(eavs_row_id, 5) AS county_fips_2022 FROM survey_counts;
        CREATE TABLE presidential_votes AS SELECT year AS "Year", county_fips_2022, State_Abbr,
          6900 AS votes FROM counties, (VALUES (2020), (2024)) years(year);
        CREATE TABLE midterm_votes AS SELECT year AS "Year", county_fips_2022, State_Abbr,
          4900 AS votes FROM counties, (VALUES (2018), (2022)) years(year);
        CREATE TABLE survey_corrections (erratum_id VARCHAR, "Year" INTEGER, place_id VARCHAR,
          State_Abbr VARCHAR, registered_voters_wrong BOOLEAN, ballots_wrong BOOLEAN,
          survey_row VARCHAR, official_ballots INTEGER, level VARCHAR DEFAULT 'row');
        CREATE TABLE survey_answers (rule VARCHAR, State_Abbr VARCHAR, place_id VARCHAR,
          years VARCHAR, place_name VARCHAR, reason VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN,
          total_is_off BOOLEAN);
    """)
    if answer:
        con.execute(
            "INSERT INTO survey_answers VALUES (?, 'AL', ?, ?, 'A place', 'Checked')", answer
        )
    con.execute(change)
    con.execute(f"CREATE TABLE survey_places AS {(HERE / 'survey_places.sql').read_text()}")
    datasets, files = [], {}
    needed = (
        "survey_places",
        "presidential_votes",
        "midterm_votes",
        "census_places",
        "counties",
        "survey_answers",
    )
    needed += ("survey_counts", "survey_place_codes", "split_cities", "survey_corrections")
    for name in needed:
        files[name] = folder / f"{name}.parquet"
        con.execute(f"COPY {name} TO '{files[name]}' (FORMAT parquet)")
        rules = []
        if name in needed[:3]:
            contract = json.loads((HERE / f"{name}.json").read_text())
            rules = contract["schema"][0]["quality"]
        datasets.append({"name": name, "alias": name, "properties": [], "quality": rules})
    report = evaluate_catalog_quality(
        {"datasets": datasets}, parquet_map=files, include_join_metrics=False
    )
    assert report["rules_checked"] == 14 and not report["unmapped_count"]
    return {f"{v['alias']}.{v['rule_id']}": v["observed"] for v in report["violations"]}


def test_steady_counties_break_no_rule(tmp_path):
    assert broken_rules(tmp_path) == {}


ONE = "WHERE eavs_row_id = '010032014'"


@pytest.mark.parametrize(
    ("change", "rule"),
    [
        (f"UPDATE survey_counts SET registered_voters = 152 {ONE}", "registered_voters_fit"),
        (f"UPDATE survey_counts SET registered_voters = 23129 {ONE}", "registered_voters_fit"),
        (f"UPDATE survey_counts SET ballots = 49 {ONE}", "ballots_fit"),
        (f"UPDATE survey_counts SET ballots = 407555 {ONE}", "ballots_fit"),
        (
            "UPDATE survey_counts SET ballots = 5900 WHERE eavs_row_id = '010032024'",
            "ballots_match_president",
        ),
        (
            "UPDATE survey_counts SET ballots = 4600 WHERE eavs_row_id = '010032022'",
            "ballots_match_midterm",
        ),
        (
            "UPDATE survey_counts SET ballots = 5700 WHERE eavs_row_id = '010032022'",
            "ballots_match_midterm",
        ),
        # Every county a little too high, so that none stands out alone.
        (
            'UPDATE survey_counts SET ballots = 7400 WHERE "Year" = 2020',
            "state_ballots_match_votes",
        ),
        (
            "UPDATE survey_counts SET ballots = 10000 WHERE eavs_row_id = '010032016'",
            "own_counts",
        ),
        (f"UPDATE survey_counts SET office_name = 'BIBB' {ONE}", "own_name"),
        (f"DELETE FROM survey_counts {ONE}", "every_county"),
        # A town, so its county is still there.
        (
            "INSERT INTO survey_counts VALUES ('0100399992014', 2014, 'AL', 'DAPHNE', 9, 5)",
            "every_row_placed",
        ),
        # A town that no county counts, as New Hampshire's cities were in 2004.
        (
            """INSERT INTO survey_counts VALUES ('0100399992014', 2014, 'AL', 'DAPHNE', 9, 5);
            INSERT INTO survey_place_codes VALUES ('0100399992014', 'AL_NAME_DAPHNE', NULL)""",
            "every_row_in_a_county",
        ),
        # A town in the surveys of 2012 and 2016, but not in the one between.
        (
            """INSERT INTO survey_counts VALUES ('01003999992012', 2012, 'AL', 'DAPHNE', 9, 5),
              ('01003999992016', 2016, 'AL', 'DAPHNE', 9, 5);
            INSERT INTO survey_place_codes SELECT eavs_row_id, '0100399999', '01003'
              FROM survey_counts WHERE office_name = 'DAPHNE'""",
            "every_office",
        ),
        # A town that the newest survey lost.
        (
            """INSERT INTO survey_counts VALUES ('01003999992020', 2020, 'AL', 'DAPHNE', 9, 5),
              ('01003999992022', 2022, 'AL', 'DAPHNE', 9, 5);
            INSERT INTO survey_place_codes SELECT eavs_row_id, '0100399999', '01003'
              FROM survey_counts WHERE office_name = 'DAPHNE'""",
            "every_office",
        ),
    ],
)
def test_a_mistake_is_found(tmp_path, change, rule):
    assert broken_rules(tmp_path, change) == {f"survey_places.{rule}": 1}


@pytest.mark.parametrize("year", ["2022", "2024"])
def test_a_mark_on_ballots_that_fit_the_votes_is_found(tmp_path, year):
    change = f"""INSERT INTO survey_corrections (erratum_id, "Year", place_id, State_Abbr,
      registered_voters_wrong, ballots_wrong) VALUES ('AL_MARK', {year}, '01003', 'AL', false, true)"""
    assert broken_rules(tmp_path, change) == {"survey_places.marked_ballots_miss_votes": 1}
    known = ("marked_ballots_miss_votes", "01003", year)
    assert broken_rules(tmp_path, change, known) == {}


@pytest.mark.parametrize(("race", "year"), [("presidential", 2024), ("midterm", 2022)])
def test_a_county_missing_from_the_vote_file_is_found(tmp_path, race, year):
    change = f"""DELETE FROM {race}_votes WHERE county_fips_2022 = '01005' AND "Year" = {year}"""
    assert broken_rules(tmp_path, change) == {f"{race}_votes.every_county": 1}


def test_a_state_where_many_skip_the_race_is_left_alone(tmp_path):
    # Every county has a fifth more ballots than votes, as where nobody ran against the senator.
    # The state as a whole needs a reason, and no county does.
    found = broken_rules(tmp_path, "UPDATE midterm_votes SET votes = 4200")
    assert list(found) == ["survey_places.state_ballots_match_votes"]


def test_a_change_that_the_whole_state_shares_is_left_alone(tmp_path):
    change = 'UPDATE survey_counts SET ballots = 1700 WHERE "Year" = 2014'
    assert broken_rules(tmp_path, change) == {}


@pytest.mark.parametrize("answer", [("01003", "2014"), ("all", "2014"), ("01003", "all")])
def test_an_answer_settles_only_what_it_names(tmp_path, answer):
    change = f"UPDATE survey_counts SET ballots = 49 {ONE}"
    assert broken_rules(tmp_path, change, ("ballots_fit", *answer)) == {}
    assert broken_rules(tmp_path, change, ("registered_voters_fit", *answer)) != {}


def test_a_correction_settles_a_count(tmp_path):
    change = f"""UPDATE survey_counts SET ballots = 49 {ONE};
        INSERT INTO survey_corrections VALUES ('A', 2014, '01003', 'AL', false, true, NULL, NULL, 'row')"""
    assert broken_rules(tmp_path, change) == {}


@pytest.mark.parametrize(
    ("ballots", "found"), [(5000, {}), (500, {"survey_places.ballots_fit": 1})]
)
def test_the_states_own_count_has_to_fit_as_well(tmp_path, ballots, found):
    change = f"""UPDATE survey_counts SET ballots = 49 {ONE};
        INSERT INTO survey_corrections
          VALUES ('A', 2014, '01003', 'AL', false, false, '010032014', {ballots}, 'row')"""
    assert broken_rules(tmp_path, change) == found


PARTS = (HERE / "survey_parts.sql").read_text()


@pytest.mark.parametrize(
    ("change", "found"),
    [
        ("SELECT 1", []),
        # A little over is a definition that differs, not a wrong number.
        ("UPDATE survey_counts SET turnout_mail = 7900", []),
        ("UPDATE survey_counts SET turnout_mail = 70000", [("turnout_mail", "turnout_tot")]),
        ("UPDATE survey_counts SET mail_ret = 90000", [("mail_ret", "mail_trans_tot")]),
        # Each of these answers the first mistake above.
        (
            """UPDATE survey_counts SET turnout_mail = 70000;
            INSERT INTO survey_corrections VALUES ('2024|AL|01003|BALDWIN', '^(turnout_mail)$')""",
            [],
        ),
        (
            """UPDATE survey_counts SET turnout_mail = 70000;
            INSERT INTO survey_answers VALUES ('parts_fit', 'AL', '01003', '2024')""",
            [],
        ),
        (
            """UPDATE survey_counts SET turnout_mail = 70000;
            INSERT INTO survey_corrections VALUES ('2024|AL|01003|BALDWIN', '^(regist_.*)$')""",
            [("turnout_mail", "turnout_tot")],
        ),
    ],
)
def test_a_part_far_above_its_total_is_found(change, found):
    columns = set(re.findall(r"'(\w+)'", PARTS)) - {"turnout_tot", "regist_tot", "parts_fit", "all"}
    counts = {column: 100 for column in columns} | {"ballots": 7000, "registered_voters": 10000}
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute(f"""
        CREATE TABLE survey_counts AS SELECT '2024|AL|01003|BALDWIN|1' AS eavs_row_id,
          2024 AS "Year", 'AL' AS "State_Abbr", 'BALDWIN' AS office_name,
          {", ".join(f"{count} AS {name}" for name, count in counts.items())};
        CREATE TABLE survey_place_codes AS SELECT eavs_row_id, '01003' AS place_id FROM survey_counts;
        CREATE TABLE survey_corrections (survey_row VARCHAR, wrong_columns VARCHAR);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);
        {change};
        CREATE TABLE survey_parts AS {PARTS}""")
    assert [(row[3], row[5]) for row in wrong_rows(con, "survey_parts")] == found


TWO_ANSWERS = (HERE / "survey_two_answers.sql").read_text()


@pytest.mark.parametrize(
    ("change", "found"),
    [
        ("SELECT 1", []),
        ("UPDATE survey_counts SET mail_trans_tot = mail_ret", [("own_answers", "mail_ret")]),
        (
            "UPDATE survey_counts SET confnotc_tot = remov_tot WHERE number % 2 = 0",
            [("own_answers", "remov_tot")],
        ),
        # The mail ballots counted include early voters.
        (
            "UPDATE survey_counts SET mail_count = 3 * mail_count",
            [("same_voters_fit", "all_mail_voters")],
        ),
        ("UPDATE survey_counts SET mail_ret = 900", [("same_voters_fit", "mail_count")]),
        ("UPDATE survey_counts SET regist_actv = 1500", [("same_voters_fit", "turnout_tot")]),
        # One office gives its ballots cast as its active voters.
        (
            "UPDATE survey_counts SET regist_actv = ballots WHERE number = 3",
            [("active_voters_are_no_ballots", "turnout_tot")],
        ),
        # Places that vote by mail alone count their voters under another question.
        ("UPDATE survey_counts SET turnout_allmail = turnout_mail, turnout_mail = NULL", []),
        # Each of these answers the first mistake above.
        (
            """UPDATE survey_counts SET mail_trans_tot = mail_ret;
            INSERT INTO survey_corrections
              SELECT regexp_replace(eavs_row_id, '[|]1$', ''), '^(mail_trans.*)$' FROM survey_counts""",
            [],
        ),
        (
            """UPDATE survey_counts SET mail_trans_tot = mail_ret;
            INSERT INTO survey_answers
              VALUES ('two_answers_fit.mail_trans_tot.mail_ret', 'AL', 'all', '2024')""",
            [],
        ),
        # An answer about one pair of questions leaves the others.
        (
            """UPDATE survey_counts SET mail_trans_tot = mail_ret, confnotc_tot = remov_tot;
            INSERT INTO survey_answers
              VALUES ('two_answers_fit.mail_trans_tot.mail_ret', 'AL', 'all', '2024')""",
            [("own_answers", "remov_tot")],
        ),
    ],
)
def test_two_answers_that_are_the_same_or_clash_are_found(change, found):
    columns = {
        "registered_voters": 9000, "regist_actv": 8000, "regist_inctv": 1000, "remov_tot": 500,
        "remov_moved": 150, "remov_novote": 200, "confnotc_tot": 700, "confnotc_unret": 400,
        "mail_trans_tot": 600, "mail_ret": 450, "mail_count": 440, "ballots": 5000,
        "turnout_ed": 3000, "turnout_ev": 1500, "turnout_prov": 60, "turnout_mail": 435,
    }  # fmt: skip
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute(f"""
        CREATE TABLE survey_counts AS SELECT '2024|AL|' || number || '|PLACE|1' AS eavs_row_id,
          2024 AS "Year", 'AL' AS "State_Abbr", number, CAST(NULL AS BIGINT) AS turnout_allmail,
          {", ".join(f"{count} + number AS {name}" for name, count in columns.items())}
          FROM range(10) offices(number);
        CREATE TABLE survey_corrections (survey_row VARCHAR, wrong_columns VARCHAR);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);
        {change};
        CREATE TABLE survey_two_answers AS {TWO_ANSWERS}""")
    wrong = []
    for rule in json.loads((HERE / "survey_two_answers.json").read_text())["schema"][0]["quality"]:
        rows = re.search(r"FROM \((.*)\) AS wrong_rows", rule["query"])[1]
        rows = con.sql(rows.replace("${object}", "survey_two_answers")).fetchall()
        wrong += [(rule["id"], row[3]) for row in rows]
    assert wrong == found


def _source_table_ddl(name: str) -> str:
    """Build exact DuckDB DDL for `sources/<name>.json`, resolving shared property definitions."""
    duck_types = {
        "Utf8": "VARCHAR",
        "Int64": "BIGINT",
        "Float64": "DOUBLE",
        "Boolean": "BOOLEAN",
        "string": "VARCHAR",
        "integer": "BIGINT",
        "number": "DOUBLE",
        "boolean": "BOOLEAN",
    }
    contract = json.loads((HERE / f"{name}.json").read_text())
    cols = []
    for prop in contract["schema"][0]["properties"]:
        ptype = prop.get("physicalType") or prop.get("logicalType")
        if not ptype:
            defs = prop.get("authoritativeDefinitions") or []
            ref_url = defs[0]["url"].replace("../", "")
            shared = json.loads((HERE.parent / ref_url).read_text())
            ptype = shared.get("physicalType") or shared.get("logicalType")
        cols.append(f'"{prop["name"]}" {duck_types[ptype]}')
    return f"CREATE TABLE {name} ({', '.join(cols)})"


def wrong_rows(con: duckdb.DuckDBPyConnection, table: str, number: int = 0) -> list[tuple]:
    """The rows that a contract's rule lists."""
    rule = json.loads((HERE / f"{table}.json").read_text())["schema"][0]["quality"][number]
    rows = re.search(r"FROM \((.*)\) AS wrong_rows", rule["query"])[1]
    return con.sql(rows.replace("${object}", table)).fetchall()


DIFFERENCES = (HERE / "survey_differences.sql").read_text()
ITEMS = re.findall(r"(\w+) AS survey_count, original_(\w+) AS", DIFFERENCES)


@pytest.mark.parametrize(
    ("change", "found"),
    [
        ("SELECT 1", []),
        # The survey file holds the two offices' ballots on each other's rows.
        (
            "UPDATE survey_counts SET ballots = 15 - ballots",
            [(2024, "AL", "ballots", 2, "AUTAUGA")],
        ),
        ("UPDATE survey_originals SET notices = 7", [(2024, "AL", "notices", 2, "AUTAUGA")]),
        ("UPDATE survey_counts SET pworker_tot = 7", [(2024, "AL", "poll_workers", 2, "AUTAUGA")]),
        # The older files name that question in another way.
        (
            """UPDATE survey_counts SET pworker_tot = 7, "Year" = 2018;
            UPDATE survey_originals SET "Year" = 2018""",
            [],
        ),
        # An empty count isn't a 0: the office gave no answer.
        ("UPDATE survey_originals SET notices = 0", [(2024, "AL", "notices", 2, "AUTAUGA")]),
        # We put the ballots on their own rows, and the list of changes has what both federal files say.
        (
            """INSERT INTO survey_changed_values
              SELECT eavs_row_id, 'turnout_tot', 15 - ballots FROM survey_counts;
            UPDATE survey_originals SET ballots = 15 - ballots""",
            [],
        ),
        # The list of changes has another filed number, so it doesn't explain this one.
        (
            """INSERT INTO survey_changed_values
              SELECT eavs_row_id, 'turnout_tot', 15 - ballots FROM survey_counts;
            UPDATE survey_originals SET ballots = 77""",
            [(2024, "AL", "ballots", 2, "AUTAUGA")],
        ),
        # An answer about one count leaves the others.
        (
            """UPDATE survey_counts SET ballots = 15 - ballots;
            INSERT INTO survey_answers VALUES ('same_as_original.notices', 'AL', 'all', '2024')""",
            [(2024, "AL", "ballots", 2, "AUTAUGA")],
        ),
        (
            """UPDATE survey_counts SET ballots = 15 - ballots;
            INSERT INTO survey_answers VALUES ('same_as_original', 'AL', 'all', '2024')""",
            [],
        ),
        (
            """UPDATE survey_counts SET ballots = 15 - ballots;
            INSERT INTO survey_answers VALUES ('same_as_original', 'AL', 'all', '2022')""",
            [(2024, "AL", "ballots", 2, "AUTAUGA")],
        ),
        # An answer for one place leaves the others.
        (
            """UPDATE survey_counts SET ballots = 15 - ballots;
            INSERT INTO survey_answers VALUES ('same_as_original', 'AL', '01001', '2024')""",
            [(2024, "AL", "ballots", 1, "BALDWIN")],
        ),
        # The survey file dropped the zero in front of the code.
        ("UPDATE survey_counts SET eavs_row_id = replace(eavs_row_id, '|0', '|')", []),
    ],
)
def test_a_count_that_differs_from_the_original_is_found(change, found):
    con = duckdb.connect()
    con.execute(f"""
        CREATE TABLE survey_counts AS
          SELECT '2024|AL|' || code || '|' || name || '|1' AS eavs_row_id, 2024 AS "Year",
            'AL' AS "State_Abbr", name AS office_name, ballots,
            {", ".join(f"CAST(NULL AS BIGINT) AS {count}" for count, _ in ITEMS if count != "ballots")}
          FROM (VALUES ('0100100000', 'AUTAUGA', 5), ('0100300000', 'BALDWIN', 10))
            AS office (code, name, ballots);
        CREATE TABLE survey_originals AS
          SELECT "Year", split_part(eavs_row_id, '|', 3) AS survey_code,
            {", ".join(f"{count} AS {item}" for count, item in ITEMS)}
          FROM survey_counts;
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);
        CREATE TABLE survey_changed_values (eavs_row_id VARCHAR, question VARCHAR, filed_number DOUBLE);
        CREATE TABLE survey_place_codes AS
          SELECT eavs_row_id, left(split_part(eavs_row_id, '|', 3), 5) AS place_id FROM survey_counts;
        {change};
        CREATE TABLE survey_differences AS {DIFFERENCES}""")
    assert wrong_rows(con, "survey_differences") == found


@pytest.mark.parametrize(
    ("change", "found"),
    [
        ("", []),
        ("DELETE FROM survey_originals", [(2024, "AL", 2, 0)]),
        ("UPDATE survey_counts SET eavs_row_id = '2024|AL|NA|AUTAUGA|1'", [(2024, "AL", 2, 0)]),
        (
            """DELETE FROM survey_originals;
            INSERT INTO survey_answers VALUES ('in_original', 'AL', '2024')""",
            [],
        ),
    ],
)
def test_a_state_that_is_not_compared_is_found(change, found):
    con = duckdb.connect()
    con.execute(f"""
        CREATE TABLE survey_counts AS SELECT * FROM (VALUES
          ('2024|AL|0100100000|AUTAUGA|1', 2024, 'AL'), ('2024|AL|0100300000|BALDWIN|1', 2024, 'AL'))
          AS office (eavs_row_id, "Year", "State_Abbr");
        CREATE TABLE survey_originals AS
          SELECT "Year", split_part(eavs_row_id, '|', 3) AS survey_code FROM survey_counts;
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, years VARCHAR);
        {change}""")
    assert wrong_rows(con, "survey_differences", 1) == found


@pytest.mark.parametrize(
    ("change", "found"),
    [
        ("", [(2016, "MN", 2, "2016|MN|2700100000|AITKIN|1")]),
        # A correction takes the number out of the unmarked ones.
        ("DELETE FROM survey_unmarked_numbers", []),
        # Without booths the number is right.
        ("UPDATE survey_originals SET scanner_booths = 0", []),
        ("UPDATE survey_unmarked_numbers SET number = 30", []),
        # The two offices' numbers stood on each other's rows in the federal file.
        (
            """UPDATE survey_unmarked_numbers SET number = 1002 - number;
            INSERT INTO survey_changed_values VALUES
              ('2016|MN|2700100000|AITKIN|1', 'scanner_count1', '2016|MN|2700300000|ANOKA|1'),
              ('2016|MN|2700300000|ANOKA|1', 'scanner_count1', '2016|MN|2700100000|AITKIN|1')""",
            [(2016, "MN", 2, "2016|MN|2700100000|AITKIN|1")],
        ),
    ],
)
def test_booths_among_the_scanners_are_found(change, found):
    con = duckdb.connect()
    con.execute(f"""
        CREATE TABLE survey_unmarked_numbers AS SELECT * FROM (VALUES
          ('2016|MN|2700100000|AITKIN|1', 2016, 'MN', 'scanner_count1', 173),
          ('2016|MN|2700300000|ANOKA|1', 2016, 'MN', 'scanner_count1', 829))
          AS office (eavs_row_id, "Year", "State_Abbr", question, number);
        CREATE TABLE survey_originals AS SELECT * FROM (VALUES
          (2016, '2700100000', 30, 143), (2016, '2700300000', 128, 701))
          AS office ("Year", survey_code, scanners, scanner_booths);
        CREATE TABLE survey_changed_values (eavs_row_id VARCHAR, question VARCHAR, filed_on VARCHAR);
        {change}""")
    assert wrong_rows(con, "survey_differences", 2) == found


TOTALS = (HERE / "survey_totals.sql").read_text()
CONTRADICTIONS = (HERE / "survey_contradictions.sql").read_text()
COUNTS = [
    column["name"]
    for column in json.loads((HERE / "survey_counts.json").read_text())["schema"][0]["properties"]
][4:]


def survey(
    offices: list[dict], lines: list[tuple[str, str, str, str]]
) -> duckdb.DuckDBPyConnection:
    """Offices of Alabama in 2024 with the given counts, and corrections of some of them."""
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute(f"""
        CREATE TABLE survey_counts (eavs_row_id VARCHAR, "Year" INTEGER DEFAULT 2024,
          "State_Abbr" VARCHAR DEFAULT 'AL', office_name VARCHAR DEFAULT 'An office',
          {", ".join(f"{count} BIGINT" for count in COUNTS)});
        CREATE TABLE survey_place_codes (eavs_row_id VARCHAR, place_id VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE survey_corrections (survey_row VARCHAR, level VARCHAR, place_id VARCHAR,
          wrong_columns VARCHAR, "Year" INTEGER DEFAULT 2024, still_adds_up BOOLEAN DEFAULT false,
          official_ballots INTEGER, official_mail_rejected INTEGER, erratum_id VARCHAR DEFAULT 'A');
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN,
          total_is_off BOOLEAN);
        CREATE TABLE survey_usual_numbers (eavs_row_id VARCHAR, question VARCHAR, size DOUBLE, usual_size DOUBLE)""")
    for office in offices:
        place = office["place"]
        row = f"2024|AL|{place}|OFFICE|1"
        counts = {count: number for count, number in office.items() if count != "place"}
        con.execute(
            f"INSERT INTO survey_counts (eavs_row_id, {', '.join(counts)}) VALUES (?, {', '.join('?' * len(counts))})",
            [row, *counts.values()],
        )
        con.execute("INSERT INTO survey_place_codes VALUES (?, ?, left(?, 5))", [row, place, place])
    for line in lines:
        con.execute(
            "INSERT INTO survey_corrections (survey_row, level, place_id, wrong_columns) VALUES (?, ?, ?, ?)",
            line,
        )
    names = {"ballots": "turnout_tot", "registered_voters": "regist_tot"}
    con.execute(f"""
        CREATE VIEW survey_numbers AS SELECT * FROM (
          {" UNION ALL ".join(f"SELECT eavs_row_id, '{names.get(count, count)}' AS question, {count} AS number FROM survey_counts" for count in COUNTS)}
        ) WHERE number IS NOT NULL""")
    return con


WRONG_TOWN = ("2024|AL|0100300100|OFFICE", "row", "0100300100", "^(turnout_.*)$")
TOWNS = [
    {"place": "0100100100", "ballots": 95_000},
    {"place": "0100300100", "ballots": 500},
    {"place": "0100300200", "ballots": 4_500},
]


@pytest.mark.parametrize(
    ("offices", "lines", "found"),
    [
        (TOWNS, [], []),
        # The wrong town is a tenth of its county, but little of the state.
        (TOWNS, [WRONG_TOWN], [(2024, "01003", "turnout_tot", 1, 500, 0, 5_000)]),
        (TOWNS, [WRONG_TOWN, ("2024|AL|NA", "county_total", "01003", "^(turnout_tot)$")], []),
        # Here it is over a tenth of the state as well.
        (
            [{"place": "0100300100", "ballots": 1_000}, *TOWNS[2:]],
            [WRONG_TOWN],
            [
                (2024, "01003", "turnout_tot", 1, 1_000, 0, 5_500),
                (2024, "AL", "turnout_tot", 1, 1_000, 0, 5_500),
            ],
        ),
    ],
)
def test_a_total_that_wrong_counts_are_part_of_is_found(offices, lines, found):
    con = survey(offices, lines)
    con.execute(f"CREATE TABLE survey_totals AS {TOTALS}")
    assert sorted(wrong_rows(con, "survey_totals")) == found


@pytest.mark.parametrize(
    ("usual", "found"),
    [
        # The city filed 10 of its usual 40,000 voters. That is a tiny part of the sums, which miss it.
        (40_000, [(2024, "01001", 95_010, 39_990), (2024, "AL", 100_010, 39_990)]),
        # Too few are missing for the sums to be far off.
        (900, []),
    ],
)
def test_a_total_that_misses_a_large_place_is_found(usual, found):
    con = survey(
        [*TOWNS, {"place": "0100100200", "ballots": 10}],
        [("2024|AL|0100100200|OFFICE", "row", "0100100200", "^(turnout_tot)$")],
    )
    con.execute(
        "INSERT INTO survey_usual_numbers VALUES ('2024|AL|0100100200|OFFICE|1', 'turnout_tot', ln(10.5), ln(? + 0.5))",
        [usual],
    )
    con.execute(f"CREATE TABLE survey_totals AS {TOTALS}")
    rows = sorted(wrong_rows(con, "survey_totals"))
    assert [(year, place, total, missing) for year, place, _, _, _, missing, total in rows] == found


def test_a_total_whose_offices_are_mostly_wrong_is_found():
    con = survey(
        [{**town, "ballots": 0} for town in TOWNS[1:]] + TOWNS[:1],
        [
            (f"2024|AL|{place}|OFFICE", "row", place, "^(turnout_tot)$")
            for place in ("0100300100", "0100300200")
        ],
    )
    con.execute(f"CREATE TABLE survey_totals AS {TOTALS}")
    assert [row[1] for row in sorted(wrong_rows(con, "survey_totals"))] == ["01003", "AL"]


@pytest.mark.parametrize(
    ("other", "counties"),
    [("0100300200", []), ("0100100100", ["01001", "01003"]), (None, ["01003"])],
)
def test_a_count_on_another_office_s_row_is_wrong_in_a_county_that_the_other_is_not_in(
    other, counties
):
    con = survey(
        TOWNS,
        [
            (f"2024|AL|{place}|OFFICE", "row", place, "^(turnout_tot)$")
            for place in ("0100300100", other)
            if place
        ],
    )
    con.execute("UPDATE survey_corrections SET still_adds_up = true")
    con.execute(f"CREATE TABLE survey_totals AS {TOTALS}")
    assert [row[1] for row in sorted(wrong_rows(con, "survey_totals"))] == counties


def test_every_sum_that_we_publish_is_checked():
    sources = json.loads((HERE.parent / "answers" / "sources.json").read_text())
    published = {
        name for name, kind in sources["timeseries"]["columns"].items() if kind == "number"
    }
    [checked] = re.findall(r"question IN \((.*?)\)", TOTALS, re.DOTALL)
    assert set(re.findall(r"'(\w+)'", checked)) == published


def test_a_city_in_two_counties_is_part_of_its_main_one():
    con = survey(TOWNS, [WRONG_TOWN])
    con.execute(
        "UPDATE survey_place_codes SET county_fips_2022 = NULL WHERE place_id = '0100300100'"
    )
    con.execute(
        "INSERT INTO split_cities VALUES ('0100300100', '01001', false, false), ('0100300100', '01003', true, false)"
    )
    con.execute(f"CREATE TABLE survey_totals AS {TOTALS}")
    assert wrong_rows(con, "survey_totals") == [(2024, "01003", "turnout_tot", 1, 500, 0, 5_000)]


def test_a_count_that_is_put_right_is_still_part_of_the_total():
    con = survey(TOWNS, [WRONG_TOWN])
    con.execute("UPDATE survey_corrections SET official_ballots = 510")
    con.execute(f"CREATE TABLE survey_totals AS {TOTALS}")
    assert wrong_rows(con, "survey_totals") == []


STEADY = {
    "place": "0100300000",
    "registered_voters": 90_000,
    "regist_actv": 80_000,
    "regist_inctv": 10_000,
    "ballots": 50_000,
    "turnout_ed": 30_000,
    "turnout_ev": 15_000,
    "turnout_mail": 5_000,
    "mail_trans_tot": 6_000,
    "mail_ret": 5_100,
    "mail_count": 5_000,
    "confnotc_unret": 4_000,
}


@pytest.mark.parametrize(
    ("change", "column", "reading"),
    [
        ({"turnout_ed": 3_000}, "turnout_ed", "ways_of_voting"),
        # Without an answer for early voters, only far too few voters stand out.
        ({"turnout_ed": 300, "turnout_ev": None}, "turnout_ed", "ways_of_voting"),
        ({"turnout_mail": 0}, "turnout_mail", "mail_voters"),
        ({"mail_count": 500}, "mail_count", "mail_counted"),
        # A small office whose voters by mail were worked out from the ballots counted.
        (
            {"ballots": 1_000, "turnout_ed": 700, "turnout_ev": 298, "turnout_mail": 2, "mail_trans_tot": 180, "mail_ret": 160, "mail_count": 2},
            "mail_count",
            "mail_counted",
        ),
        # Each place entered twice, or only the election office.
        ({"pollplace_tot": 30, "pollplace_ed_tot": 60, "pollplace_ev_tot": 2}, "pollplace_ed_tot", "polling_places"),
        ({"pollplace_tot": 30, "pollplace_ed_tot": 1, "pollplace_ev_tot": 2}, "pollplace_ed_tot", "polling_places"),
        ({"mail_trans_tot": None, "mail_ret": 53_000, "mail_count": None}, "mail_ret", "mail_ballots"),
        ({"remov_tot": 0, "remov_death": 5}, "remov_tot", "removals"),
        ({"regist_actv": 8_000}, "regist_actv", "active_voters"),
        ({"regist_actv": 30_000, "regist_inctv": 60_000}, "regist_inctv", "inactive_voters"),
    ],
)  # fmt: skip
def test_answers_that_contradict_each_other_are_found(change, column, reading):
    correction = ("2024|AL|0100300000|OFFICE", "row", "01003", f"^({column})$")
    for office, lines, found in (
        (STEADY, [], []),
        (STEADY | change, [], [reading]),
        (STEADY | change, [correction], []),
    ):
        con = survey([office], lines)
        con.execute(f"CREATE TABLE survey_contradictions AS {CONTRADICTIONS}")
        assert [row[3] for row in wrong_rows(con, "survey_contradictions")] == found


COPIES = (HERE / "survey_copied_answers.sql").read_text()
NUMBERS = {"registered_voters": 1_000, "regist_actv": 900, "regist_inctv": 100}


SHORT = {"registered_voters": 60, "regist_actv": 40, "regist_inctv": 20}
TWICE = {"registered_voters": 5_000, "regist_actv": 5_000, "mail_ret": 900, "mail_count": 900}


@pytest.mark.parametrize(
    ("one", "other", "lines", "found"),
    [
        (NUMBERS, NUMBERS, [], 1),
        # Two numbers can be the same by chance, and so can three short ones.
        (NUMBERS, NUMBERS | {"regist_inctv": 101}, [], 0),
        (SHORT, SHORT, [], 0),
        # A number that answers two questions is one number.
        (TWICE, TWICE, [], 0),
        (NUMBERS, NUMBERS, [("2024|AL|01003|OFFICE", "row", "01003", "^(regist_.*)$")], 0),
    ],
)
def test_a_row_with_another_countys_numbers_is_found(one, other, lines, found):
    con = survey([{"place": "01001", **one}, {"place": "01003", **other}], lines)
    con.execute(f"CREATE TABLE survey_copied_answers AS {COPIES}")
    assert len(wrong_rows(con, "survey_copied_answers")) == found


def test_a_row_that_was_filed_again_is_found():
    con = survey([{"place": "0100100100", **NUMBERS}, {"place": "0100100200", **NUMBERS}], [])
    con.execute(f"CREATE TABLE survey_copied_answers AS {COPIES}")
    assert wrong_rows(con, "survey_copied_answers") == []  # Two towns.
    # One town, listed twice in a year or filed again two years later.
    con.execute("UPDATE survey_place_codes SET place_id = '0100100100'")
    con.execute(f"CREATE OR REPLACE TABLE survey_copied_answers AS {COPIES}")
    assert [row[4] for row in wrong_rows(con, "survey_copied_answers")] == [2024]
    con.execute("""UPDATE survey_counts SET "Year" = 2022 WHERE eavs_row_id LIKE '%0100100200%'""")
    con.execute(f"CREATE OR REPLACE TABLE survey_copied_answers AS {COPIES}")
    assert [row[4] for row in wrong_rows(con, "survey_copied_answers")] == [2022]


def test_an_answer_about_one_contradiction_leaves_the_others():
    for reading, found in (("ways_of_voting", []), ("mail_voters", ["ways_of_voting"])):
        con = survey([STEADY | {"turnout_ed": 3_000}], [])
        con.execute(
            "INSERT INTO survey_answers VALUES (?, 'AL', 'all', '2024')",
            [f"answers_agree.{reading}"],
        )
        con.execute(f"CREATE TABLE survey_contradictions AS {CONTRADICTIONS}")
        assert [row[3] for row in wrong_rows(con, "survey_contradictions")] == found


def test_many_notices_are_wrong_where_their_total_is():
    left_out = ("2024|AL|0100300000|OFFICE", "row", "01003", "^(confnotc_tot)$")
    for lines, found in (([], []), ([left_out], ["notices"])):
        con = survey([STEADY | {"confnotc_unret": 400_000}], lines)
        con.execute(f"CREATE TABLE survey_contradictions AS {CONTRADICTIONS}")
        assert [row[3] for row in wrong_rows(con, "survey_contradictions")] == found


def test_a_missing_answer_is_no_contradiction():
    con = survey([STEADY | {"turnout_ev": None, "regist_inctv": None, "mail_trans_tot": 0}], [])
    con.execute(f"CREATE TABLE survey_contradictions AS {CONTRADICTIONS}")
    assert wrong_rows(con, "survey_contradictions") == []


QUESTIONS = ("regist_tot", "turnout_tot", "scanner_num")


def numbers_of_a_state(change: str) -> duckdb.DuckDBPyConnection:
    """Forty offices of one state in eight surveys, with a mistake planted in 2012."""
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    # Sizes jump from office to office. The codes don't follow the names, as with "ST." and "SAINT".
    con.execute(f"""
        CREATE TABLE offices AS
          SELECT place, round(exp(6 + place * place * 7 % 41 / 8.0)) AS voters, place * 7 % 40 + 1 AS by_code,
            'OFFICE ' || lpad(CAST(place AS VARCHAR), 2, '0') AS office_name
          FROM range(40) AS list (place);
        CREATE TABLE survey_numbers AS
          SELECT concat_ws('|', survey_year, 'AL', lpad(CAST(by_code AS VARCHAR), 5, '0'), office_name, '1') AS eavs_row_id,
            question, survey_year, place, by_code,
            round(voters / (1 + question_number * 0.7) * (1 + (place * 13 + survey_year) % 7 / 100.0)) AS number
          FROM offices, (SELECT unnest([2008, 2010, 2012, 2014, 2016, 2018, 2020, 2022]) AS survey_year),
            (SELECT unnest({list(QUESTIONS)}) AS question, unnest(range({len(QUESTIONS)})) AS question_number);
        CREATE TABLE as_filed AS SELECT * FROM survey_numbers;
        {change};
        CREATE TABLE survey_place_codes AS SELECT DISTINCT eavs_row_id FROM survey_numbers;
        CREATE TABLE survey_corrections (level VARCHAR, survey_row VARCHAR, wrong_columns VARCHAR);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR)""")
    for table in (
        "survey_usual_numbers",
        "survey_unmarked_numbers",
        "survey_slipped_rows",
        "survey_traded_rows",
        "survey_mixed_lists",
    ):
        con.execute(f"CREATE TABLE {table} AS {(HERE / f'{table}.sql').read_text()}")
    return con


SLIPPED = """UPDATE survey_numbers SET number = other.number FROM as_filed other
  WHERE other.question = survey_numbers.question AND other.survey_year = 2012 AND survey_numbers.survey_year = 2012
    AND survey_numbers.question = 'turnout_tot' AND survey_numbers.place BETWEEN 10 AND 30
    AND other.place = survey_numbers.place + 2"""
TRADED = """UPDATE survey_numbers SET number = other.number FROM as_filed other
  WHERE other.question = survey_numbers.question AND other.survey_year = 2012 AND survey_numbers.survey_year = 2012
    AND survey_numbers.place IN (4, 7) AND other.place = 11 - survey_numbers.place"""
# Many other questions stay on their own rows, so that the offices as a whole look right.
MORE_QUESTIONS = """INSERT INTO survey_numbers SELECT eavs_row_id, prefix || part, survey_year, place, by_code, round(number / part)
    FROM as_filed, (SELECT unnest(['confnotc_', 'remov_', 'mail_', 'mail_rej_']) AS prefix), (SELECT unnest([2, 3, 4, 5, 6]) AS part) WHERE question = 'regist_tot';
  CREATE OR REPLACE TABLE as_filed AS SELECT * FROM survey_numbers"""
TRADED_NOTICES = f"{MORE_QUESTIONS}; {TRADED} AND survey_numbers.question LIKE 'confnotc_%'"
# No kind of polling question has the five that a section needs, but together they do.
TRADED_POLLING = f"""{MORE_QUESTIONS}; INSERT INTO survey_numbers SELECT eavs_row_id, name, survey_year, place, by_code, round(number / part)
    FROM as_filed, (SELECT unnest(['pollplace_tot', 'pollplace_ed_tot', 'precinct_tot', 'pworker_tot', 'pworker_ed']) AS name, unnest([2, 3, 4, 5, 6]) AS part)
    WHERE question = 'regist_tot';
  CREATE OR REPLACE TABLE as_filed AS SELECT * FROM survey_numbers;
  {TRADED} AND regexp_like(survey_numbers.question, '^p')"""
# This section has only two questions, and voters alone prove the trade.
TRADED_VOTERS = f"""INSERT INTO survey_numbers SELECT eavs_row_id, 'regist_actv', survey_year, place, by_code, round(number * 0.9) FROM as_filed WHERE question = 'regist_tot';
  CREATE OR REPLACE TABLE as_filed AS SELECT * FROM survey_numbers;
  {MORE_QUESTIONS}; {TRADED} AND survey_numbers.question LIKE 'regist_%'"""
MIXED = """UPDATE survey_numbers SET number = other.number FROM as_filed other
  WHERE other.question = survey_numbers.question AND other.survey_year = 2012 AND survey_numbers.survey_year = 2012
    AND survey_numbers.question = 'scanner_num' AND other.place = survey_numbers.by_code - 1"""


def test_numbers_on_other_rows_are_found_by_the_rule_for_that_mistake():
    rules = ("survey_slipped_rows", "survey_traded_rows", "survey_mixed_lists")
    con = numbers_of_a_state("SELECT 1")
    assert [wrong_rows(con, rule) for rule in rules] == [[], [], []]

    [slip] = wrong_rows(numbers_of_a_state(SLIPPED), "survey_slipped_rows")
    # The numbers that office 10 usually has are now two rows up.
    assert slip[:5] == (2012, "AL", "turnout_tot", "name", -2)

    trades = wrong_rows(numbers_of_a_state(TRADED), "survey_traded_rows")
    assert {tuple(sorted(row.split("|")[3] for row in trade[:2])) for trade in trades} == {
        ("OFFICE 04", "OFFICE 07")
    }
    assert {trade[2]: trade[3] for trade in trades} == {
        "all": len(QUESTIONS),
        "regist": 1,
        "turnout": 1,
    }

    for change, section in (
        (TRADED_NOTICES, "notices"),
        (TRADED_POLLING, "polling"),
        (TRADED_VOTERS, "regist"),
    ):
        con = numbers_of_a_state(change)
        assert {row[2] for row in wrong_rows(con, "survey_traded_rows")} == {section}

    mixes = wrong_rows(numbers_of_a_state(MIXED), "survey_mixed_lists")
    assert {mix[:3] for mix in mixes} == {(2012, "AL", "scanner_num")}
    mix = max(mixes, key=lambda found: found[-1])
    assert mix[:4] == (2012, "AL", "scanner_num", "name")


@pytest.mark.parametrize(
    ("mistake", "table", "answer"),
    [
        (SLIPPED, "survey_slipped_rows", "numbers_on_their_own_row.turnout_tot"),
        (MIXED, "survey_mixed_lists", "list_in_one_order.scanner_num"),
    ],
)
def test_a_written_reason_counts_only_for_its_own_year(mistake, table, answer):
    con = numbers_of_a_state(mistake)
    query = (HERE / f"{table}.sql").read_text()
    for year, found in (("2010", True), ("2012", False)):
        con.execute(f"INSERT INTO survey_answers VALUES ('{answer}', 'AL', 'all', '{year}')")
        con.execute(f"CREATE OR REPLACE TABLE {table} AS {query}")
        assert bool(wrong_rows(con, table)) == found


@pytest.mark.parametrize(
    ("change", "found"),
    [
        ("SELECT 1", []),
        # Two offices have each other's active voters. The state's sum stays right.
        (
            "UPDATE survey_numbers SET number = 1300 - number WHERE question = 'regist_actv'",
            ["A", "B"],
        ),
        # One office that doesn't add up is its own mistake, not a trade.
        (
            "UPDATE survey_numbers SET number = 1 WHERE question = 'regist_actv' AND office = 'A'",
            [],
        ),
    ],
)
def test_totals_that_miss_their_parts_and_cancel_out_are_found(change, found):
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute(f"""
        CREATE TABLE survey_numbers AS SELECT '2012|AL|0000' || office || '|' || office || '|1' AS eavs_row_id, * FROM (VALUES
          ('A', 'regist_tot', 550), ('A', 'regist_actv', 500), ('A', 'regist_inctv', 50),
          ('B', 'regist_tot', 900), ('B', 'regist_actv', 800), ('B', 'regist_inctv', 100)) AS n (office, question, number);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);
        {change};
        CREATE TABLE survey_lists AS SELECT * FROM read_csv('{HERE / "survey_lists.csv"}');
        CREATE TABLE survey_sums AS {(HERE / "survey_sums.sql").read_text()}""")
    assert sorted(row[2] for row in wrong_rows(con, "survey_sums")) == found


def test_small_leads_count_when_many_questions_have_the_same_one():
    con = duckdb.connect()
    con.execute("""CREATE TABLE survey_slipped_rows AS
      SELECT 'question ' || question AS question, state AS "State_Abbr", 2018 AS "Year", 'name' AS sorted_by,
        1 AS rows_away, 25 AS fit, 15 AS next_best, false AS answered
      FROM (VALUES ('CT', 7), ('WI', 6)) AS s (state, questions), range(7) AS q (question) WHERE question < questions""")
    assert wrong_rows(con, "survey_slipped_rows") == []
    assert wrong_rows(con, "survey_slipped_rows", 1) == [(2018, "CT", "name", 1, 7, 70)]


def test_fewer_polling_questions_are_enough_to_find_a_slip():
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("""CREATE TABLE survey_slipped_rows AS
      SELECT section || question AS question, state AS "State_Abbr", 2018 AS "Year", 'code' AS sorted_by,
        1 AS rows_away, 23 AS fit, 15 AS next_best, false AS answered
      FROM (VALUES ('CO', 'pworker_', 4), ('WI', 'pworker_', 3), ('IA', 'remov_', 4)) AS s (state, section, questions),
        range(4) AS q (question) WHERE question < questions""")
    assert wrong_rows(con, "survey_slipped_rows", 2) == [(2018, "CO", "code", 1, 4, 32)]


def test_two_questions_that_traded_numbers_are_found():
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("""
        CREATE TABLE survey_numbers AS
          SELECT concat_ws('|', survey_year, state, place, 'OFFICE', '1') AS eavs_row_id, question,
            -- Only in 2014, and only in South Carolina, does each question have the other's numbers.
            place * CASE WHEN (question = 'remov_death') = (state = 'SC' AND survey_year = 2014) THEN 5 ELSE 100 END AS number
          FROM range(1, 21) AS p (place), (VALUES ('SC'), ('NC')) AS s (state),
            (SELECT unnest([2008, 2010, 2012, 2014, 2016]) AS survey_year), (VALUES ('remov_death'), ('remov_novote')) AS q (question);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR)""")
    query = (HERE / "survey_traded_questions.sql").read_text()
    con.execute(f"CREATE TABLE survey_traded_questions AS {query}")
    [found] = wrong_rows(con, "survey_traded_questions")
    assert found[:5] == (2014, "SC", "remov_death", "remov_novote", 20)


def wrong_errata(rule: str, evidence: str) -> int:
    """How many places a rule of survey_errata counts in one explanation."""
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    con.execute(f"CREATE TABLE survey_lists AS FROM read_csv('{HERE / 'survey_lists.csv'}')")
    con.execute("""CREATE TABLE survey_numbers AS SELECT * FROM (VALUES
        ('2006|IL|1702700000|CLINTON COUNTY|1', 'regtot_mail', 3699),
        ('2006|IL|1702700000|CLINTON COUNTY|1', 'regtot_dmv', 5784),
        ('2006|IL|1702900000|COLES COUNTY|1', 'regtot_dmv', 16)) filed (eavs_row_id, question, number)""")
    con.execute(
        "CREATE TABLE survey_errata AS SELECT 'IL_2006' AS erratum_id, $1 AS evidence_summary",
        [evidence],
    )
    rules = json.loads((HERE / "survey_errata.json").read_text())["schema"][0]["quality"]
    [query] = [r["query"] for r in rules if r["id"] == rule]
    return con.execute(query.replace("${object}", "survey_errata")).fetchall()[0][0]


@pytest.mark.parametrize(
    ("told", "found"),
    [
        ("9,483 by source", 0),
        ("9,483 by source, and 3,699 without the numbers that another error marks", 0),
        ("3,699 by source", 1),
    ],
)
def test_a_sum_in_the_evidence_leaves_no_filed_number_out(told, found):
    evidence = (
        f"Too many. Clinton County (2006|IL|1702700000: registration forms: 3,000 in all, {told})."
    )
    assert wrong_errata("sums_are_as_filed", evidence) == found


@pytest.mark.parametrize(("year", "found"), [(2024, 1), (2026, 0)])
def test_a_sum_in_the_evidence_skips_retired_parts_after_last_year(year, found):
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    con.execute(f"CREATE TABLE survey_lists AS FROM read_csv('{HERE / 'survey_lists.csv'}')")
    con.execute(f"""CREATE TABLE survey_numbers AS SELECT * FROM (VALUES
        ('{year}|IL|1702700000|CLINTON COUNTY|1', 'regtot_mail', 900),
        ('{year}|IL|1702700000|CLINTON COUNTY|1', 'regtot_automatic', 100)) filed (eavs_row_id, question, number)""")
    evidence = f"Too many. Clinton County ({year}|IL|1702700000: registration forms: 900 in all, 900 by source)."
    con.execute(
        f"CREATE TABLE survey_errata AS SELECT 'IL_{year}' AS erratum_id, $1 AS evidence_summary",
        [evidence],
    )
    rules = json.loads((HERE / "survey_errata.json").read_text())["schema"][0]["quality"]
    [query] = [r["query"] for r in rules if r["id"] == "sums_are_as_filed"]
    assert con.execute(query.replace("${object}", "survey_errata")).fetchall()[0][0] == found


@pytest.mark.parametrize(
    ("told", "found"),
    [
        ("regtot_mail=3,699, regtot_dmv=5,784", 0),
        ("regtot_mail=3,699, regtot_inpers=blank", 0),
        ("regtot_mail=3,698", 1),
        # A blank isn't a 0.
        ("regtot_inpers=0", 1),
        ("regtot_mail=blank", 1),
    ],
)
def test_a_figure_in_the_evidence_is_the_filed_number(told, found):
    evidence = f"Too many. Clinton County (2006|IL|1702700000: {told})."
    assert wrong_errata("figures_are_as_filed", evidence) == found


@pytest.mark.parametrize(("total", "found"), [("5,800", 0), ("5,799", 1)])
def test_a_state_total_in_the_evidence_is_the_sum_of_the_filed_numbers(total, found):
    evidence = f"Too many. The state's total of {total} is left out too."
    assert wrong_errata("state_totals_are_as_filed", evidence) == found


@pytest.mark.parametrize(
    ("change", "mark", "answer", "misfits", "mistaken_marks"),
    [
        ("SELECT 1", None, None, [], []),
        # Four percent apart can be another day of counting. Seven percent can't.
        (
            "UPDATE survey_numbers SET number = 960 WHERE eavs_row_id LIKE '%BIBB%'",
            None,
            None,
            [],
            [],
        ),
        (
            "UPDATE survey_numbers SET number = 930 WHERE eavs_row_id LIKE '%BIBB%'",
            None,
            None,
            ["BIBB"],
            [],
        ),
        (
            "UPDATE survey_numbers SET number = 930 WHERE eavs_row_id LIKE '%BIBB%'",
            "BIBB",
            None,
            [],
            [],
        ),
        (
            "UPDATE survey_numbers SET number = 930 WHERE eavs_row_id LIKE '%BIBB%'",
            None,
            "2020",
            [],
            [],
        ),
        # A reason for another year doesn't count.
        (
            "UPDATE survey_numbers SET number = 930 WHERE eavs_row_id LIKE '%BIBB%'",
            None,
            "2018",
            ["BIBB"],
            [],
        ),
        # A town gave its voter list as ballots.
        (
            """INSERT INTO survey_numbers VALUES ('2020|CT|0901513810|CHAPLIN TOWN|1', 'turnout_tot', 1561);
            INSERT INTO ct_statement_of_vote ("State_Abbr", "Year", county_fips_2022, town_fips_2020, ballots_cast)
              VALUES ('CT', 2020, '09150', '0901513810', 1264)""",
            None,
            None,
            ["CHAPLIN TOWN"],
            [],
        ),
        # A county gave all its ballots as Election Day ballots, so its early voters count twice.
        (
            """INSERT INTO nc_voter_statistics BY NAME SELECT 'NC' AS "State_Abbr", 2006 AS "Year", '37023' AS county_fips_2022, 9000 AS registered_voters,
              1000 AS ballots_cast, 700 AS election_day_ballots, 300 AS early_ballots;
            INSERT INTO survey_numbers VALUES ('2006|NC|3702300000|BURKE|1', 'turnout_tot', 1300), ('2006|NC|3702300000|BURKE|1', 'turnout_ed', 1000),
              ('2006|NC|3702300000|BURKE|1', 'turnout_ev', 300)""",
            None,
            None,
            ["BURKE", "BURKE"],
            [],
        ),
        # The state's own file confirms the number that we marked.
        ("SELECT 1", "BIBB", None, [], ["BIBB"]),
        # We use the state's own number instead, and once a wrong one.
        (
            "INSERT INTO survey_corrections VALUES ('2020|AL|0100700000|BIBB', 1000)",
            "BIBB",
            None,
            [],
            [],
        ),
        (
            "INSERT INTO survey_corrections VALUES ('2020|AL|0100700000|BIBB', 990)",
            "BIBB",
            None,
            [],
            ["BIBB"],
        ),
    ],
)
def test_the_states_own_files_confirm_the_survey(change, mark, answer, misfits, mistaken_marks):
    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE survey_numbers AS SELECT '2020|AL|' || fips || '00000|' || name || '|1' AS eavs_row_id, 'turnout_tot' AS question, 1000.0 AS number
          FROM (VALUES ('01001', 'AUTAUGA'), ('01007', 'BIBB')) AS counties (fips, name);
        CREATE TABLE al_turnout_by_race AS SELECT 'AL' AS "State_Abbr", 2020 AS "Year", fips AS county_fips_2022, 1000 AS ballots_cast
          FROM (VALUES ('01001'), ('01007')) AS counties (fips);
        CREATE TABLE survey_answers AS SELECT 'state_files_fit.turnout_tot' AS rule, 'AL' AS "State_Abbr", '01007' AS place_id, $1 AS years""",
        [answer],
    )
    for table in (
        "al_voters_by_race",
        "ca_registration",
        "co_registration",
        "id_turnout_county",
        "in_turnout_county",
        "md_turnout_county",
        "mn_voters_2006",
        "nc_voter_statistics",
        "ne_turnout_county",
        "nj_turnout_county",
        "tx_votes_county",
        "ut_turnout_county",
        "wa_ballot_reconciliation",
        "ct_statement_of_vote",
    ):
        con.execute(_source_table_ddl(table))
    con.execute("CREATE TABLE survey_corrections (survey_row VARCHAR, official_ballots BIGINT)")
    con.execute(change)
    con.execute(
        "CREATE TABLE survey_unmarked_numbers AS FROM survey_numbers WHERE $1 IS NULL OR eavs_row_id NOT LIKE '%|' || $1 || '|%'",
        [mark],
    )
    con.execute(
        f"CREATE TABLE survey_state_files AS {(HERE / 'survey_state_files.sql').read_text()}"
    )
    found = [
        [
            row[0].split("|")[3]
            for rule in rules
            for row in wrong_rows(con, "survey_state_files", rule)
        ]
        for rules in ((0,), (1, 2))
    ]
    assert found == [misfits, mistaken_marks]


@pytest.mark.parametrize(
    "change, misfits, mistaken_marks",
    [
        ("SELECT 1", [], []),
        # Two towns have each other's ballots.
        (
            """UPDATE survey_numbers SET number = CASE eavs_row_id WHEN '2020|RI|4400000001|WESTERLY TOWN|1' THEN 1300 ELSE 1010 END
            WHERE eavs_row_id LIKE '%WEST%' AND question = 'turnout_tot'""",
            ["WEST WARWICK TOWN", "WESTERLY TOWN"],
            [],
        ),
        # A town left out part of its voters.
        (
            "UPDATE survey_numbers SET number = 700 WHERE eavs_row_id LIKE '%STOWE%'",
            ["STOWE"],
            [],
        ),
        # Blank votes are ballots too.
        ("UPDATE town_votes_2022 SET blank_votes = 200", ["STOWE"], []),
        # A town with a reason, and a small difference.
        (
            """UPDATE survey_numbers SET number = 700 WHERE eavs_row_id LIKE '%STOWE%';
            INSERT INTO survey_answers VALUES ('town_votes_fit.turnout_tot', 'VT', '5000000001', 'all')""",
            [],
            [],
        ),
        ("UPDATE survey_numbers SET number = 970 WHERE eavs_row_id LIKE '%STOWE%'", [], []),
        # The votes confirm a number that we marked.
        ("DELETE FROM survey_unmarked_numbers WHERE eavs_row_id LIKE '%STOWE%'", [], ["STOWE"]),
    ],
)
def test_towns_have_as_many_ballots_as_votes(change, misfits, mistaken_marks):
    con = duckdb.connect()
    con.execute(
        f"""
        CREATE TABLE survey_numbers AS SELECT * FROM (VALUES
          ('2020|RI|4400000001|WESTERLY TOWN|1', 'turnout_tot', 1010.0), ('2020|RI|4400000002|WEST WARWICK TOWN|1', 'turnout_tot', 1313.0),
          ('2020|RI|4400000003|BRISTOL TOWN|1', 'turnout_tot', 505.0), ('2020|RI|4400000004|WARREN TOWN|1', 'turnout_tot', 404.0),
          ('2020|RI|4400000005|EXETER TOWN|1', 'turnout_tot', 303.0), ('2022|VT|5000000001|STOWE|1', 'turnout_tot', 1000.0)) AS n (eavs_row_id, question, number);
        CREATE TABLE ri_votes_by_town AS SELECT 2020 AS "Year", *, votes AS election_day_votes, 0 AS mail_votes, 0 AS early_votes
          FROM (VALUES ('WESTERLY', 1000), ('WEST WARWICK', 1300), ('BRISTOL', 500), ('WARREN', 400), ('EXETER', 300)) AS v (town_name, votes);
        CREATE TABLE town_votes_2022 AS SELECT 'VT' AS "State_Abbr", '5000000001' AS town_fips, 990 AS votes, 10 AS blank_votes;
        {_source_table_ddl("medsl_2024_official_precinct")};
        INSERT INTO medsl_2024_official_precinct ("State_Abbr", jurisdiction_fips, votes) VALUES
          ('ME', '2300100001', 1000), ('VT', '5000000002', 800);
        INSERT INTO survey_numbers VALUES
          ('2024|ME|2300100001|LEWISTON|1', 'turnout_tot', 1000.0),
          ('2024|VT|5000000002|MONTPELIER|1', 'turnout_tot', 400.0);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);
        CREATE TABLE survey_unmarked_numbers AS FROM survey_numbers"""
    )
    con.execute(change)
    con.execute(f"CREATE TABLE survey_town_votes AS {(HERE / 'survey_town_votes.sql').read_text()}")
    found = [
        sorted(row[0].split("|")[3] for row in wrong_rows(con, "survey_town_votes", rule))
        for rule in (0, 1)
    ]
    assert found == [sorted([*misfits, "MONTPELIER"]), mistaken_marks]


@pytest.mark.parametrize(
    "westerly, west_warwick, marked, found",
    [
        # Each town's list of reasons has as many as its rejected ballots.
        ((112, 112), (41, 41), None, []),
        # The two towns have each other's list.
        ((112, 41), (41, 112), None, ["WEST WARWICK TOWN", "WESTERLY TOWN"]),
        ((112, 41), (41, 112), "prov_rej_tot", []),
        # One number that another town has too can be chance.
        ((112, 41), (50, 112), None, []),
        # Numbers this close to each other prove nothing.
        ((112, 110), (110, 112), None, []),
    ],
)
def test_offices_that_hold_each_others_answers(westerly, west_warwick, marked, found):
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE)"
    )
    towns = {f"TOWN {n}": (200 + n, 200 + n) for n in range(10)}
    towns |= {"WESTERLY TOWN": westerly, "WEST WARWICK TOWN": west_warwick}
    for name, numbers in towns.items():
        for question, number in zip(("prov_rej", "prov_rej_tot"), numbers, strict=True):
            con.execute(
                "INSERT INTO survey_numbers VALUES ($1, $2, $3)",
                [f"2020|RI|44|{name}|1", question, number],
            )
    con.execute(
        "CREATE TABLE survey_unmarked_numbers AS FROM survey_numbers WHERE question IS DISTINCT FROM $1",
        [marked],
    )
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute(
        f"CREATE TABLE survey_crossed_answers AS {(HERE / 'survey_crossed_answers.sql').read_text()}"
    )
    assert (
        sorted(row[0].split("|")[3] for row in wrong_rows(con, "survey_crossed_answers", 0))
        == found
    )


@pytest.mark.parametrize(
    "change, found",
    [
        ("SELECT 1", []),
        # A typo in one county: 13,266 ballots for 19,266.
        ("UPDATE survey_numbers SET number = 13266 WHERE number = 19266", [("ND", 2014, -6000)]),
        # The mark replaces the typo with the number that the state's total leaves.
        (
            """UPDATE survey_numbers SET number = 13266 WHERE number = 19266;
            INSERT INTO survey_corrections VALUES ('2014|ND|3810100000|WARD', 19266)""",
            [],
        ),
        # Where an office gave no number, or 0, nothing can be said.
        ("UPDATE survey_numbers SET number = 0 WHERE number = 19266", []),
        (
            """UPDATE survey_numbers SET number = 13266 WHERE number = 19266;
            INSERT INTO survey_answers VALUES ('states_add_up', 'ND', '2014')""",
            [],
        ),
    ],
)
def test_a_state_adds_up_to_its_own_total(change, found):
    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE survey_numbers AS SELECT '2014|ND|' || fips || '00000|' || name || '|1' AS eavs_row_id, 'turnout_tot' AS question, ballots AS number
          FROM (VALUES ('38101', 'WARD', 19266.0), ('38017', 'CASS', 80000.0)) AS counties (fips, name, ballots);
        CREATE TABLE uf_vep_turnout AS SELECT 'ND' AS "State_Abbr", 2014 AS "Year", 99266 AS total_ballots_counted;
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, years VARCHAR);
        CREATE TABLE survey_corrections (survey_row VARCHAR, official_ballots BIGINT)"""
    )
    con.execute(change)
    con.execute("CREATE TABLE survey_unmarked_numbers AS FROM survey_numbers")
    con.execute(
        f"CREATE TABLE survey_state_totals AS {(HERE / 'survey_state_totals.sql').read_text()}"
    )
    rows = wrong_rows(con, "survey_state_totals", 0)
    assert [(row[0], row[1], row[5]) for row in rows] == found


@pytest.mark.parametrize(
    ("table", "state", "col", "should_retract"),
    [
        ("al_turnout_by_race", "AL", "ballots_cast", True),
        ("ca_registration", "CA", "registered_voters", False),
        ("co_registration", "CO", "registered_voters", False),
        ("mn_voters_2006", "MN", "ballots_cast", False),
        ("md_turnout_county", "MD", "ballots_cast", False),
        ("in_turnout_county", "IN", "ballots_cast", False),
    ],
)
def test_state_file_comparison_grade_gates_auto_retraction(table, state, col, should_retract):
    con = duckdb.connect()
    state_tables = (
        "al_voters_by_race",
        "al_turnout_by_race",
        "ca_registration",
        "co_registration",
        "id_turnout_county",
        "in_turnout_county",
        "md_turnout_county",
        "mn_voters_2006",
        "nc_voter_statistics",
        "ne_turnout_county",
        "nj_turnout_county",
        "tx_votes_county",
        "ut_turnout_county",
        "wa_ballot_reconciliation",
        "ct_statement_of_vote",
    )
    for t in state_tables:
        con.execute(_source_table_ddl(t))
    question = (
        "turnout_tot"
        if col == "ballots_cast"
        else ("regist_actv" if table == "ca_registration" else "regist_tot")
    )
    con.execute(
        f'INSERT INTO {table} ("State_Abbr", "Year", county_fips_2022, {col}) VALUES (?, 2020, ?, 1000)',
        [state, "01001"],
    )
    con.execute(
        "CREATE TABLE survey_numbers AS SELECT ? AS eavs_row_id, ? AS question, 1000.0 AS number",
        [f"2020|{state}|0100100000|TEST|1", question],
    )
    con.execute("CREATE TABLE survey_unmarked_numbers (eavs_row_id VARCHAR, question VARCHAR)")
    con.execute(
        'CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR)'
    )
    con.execute("CREATE TABLE survey_corrections (survey_row VARCHAR, official_ballots BIGINT)")
    con.execute(
        f"CREATE TABLE survey_state_files AS {(HERE / 'survey_state_files.sql').read_text()}"
    )
    assert bool(wrong_rows(con, "survey_state_files", 1)) is should_retract


def test_large_county_state_file_tolerance_is_capped_at_1000():
    con = duckdb.connect()
    state_tables = (
        "al_voters_by_race",
        "al_turnout_by_race",
        "ca_registration",
        "co_registration",
        "id_turnout_county",
        "in_turnout_county",
        "md_turnout_county",
        "mn_voters_2006",
        "nc_voter_statistics",
        "ne_turnout_county",
        "nj_turnout_county",
        "tx_votes_county",
        "ut_turnout_county",
        "wa_ballot_reconciliation",
        "ct_statement_of_vote",
    )
    for t in state_tables:
        con.execute(_source_table_ddl(t))
    con.execute(
        "INSERT INTO al_turnout_by_race (\"State_Abbr\", \"Year\", county_fips_2022, ballots_cast) VALUES ('AL', 2020, '01001', 100000)"
    )
    con.execute(
        "CREATE TABLE survey_numbers AS SELECT '2020|AL|0100100000|BIG|1' AS eavs_row_id, 'turnout_tot' AS question, 96000.0 AS number"
    )
    con.execute("CREATE TABLE survey_unmarked_numbers AS FROM survey_numbers")
    con.execute(
        'CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR)'
    )
    con.execute("CREATE TABLE survey_corrections (survey_row VARCHAR, official_ballots BIGINT)")
    con.execute(
        f"CREATE TABLE survey_state_files AS {(HERE / 'survey_state_files.sql').read_text()}"
    )
    assert len(wrong_rows(con, "survey_state_files", 0)) == 1


def test_state_totals_exempts_zero_townships_and_allows_98pct_coverage():
    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE survey_numbers AS SELECT * FROM (VALUES
          ('2024|NH|3300100001|BIG|1', 'regist_tot', 100000.0),
          ('2024|NH|3300100001|BIG|1', 'turnout_tot', 70000.0),
          ('2024|NH|3300100002|EMPTY|1', 'regist_tot', 0.0),
          ('2024|NH|3300100002|EMPTY|1', 'turnout_tot', 0.0),
          ('2024|NH|3300100003|SMALL|1', 'regist_tot', 500.0),
          ('2024|NH|3300100003|SMALL|1', 'turnout_tot', 0.0),
          ('2006|NY|3600100000|ALBANY|1', 'regist_tot', 0.0),
          ('2006|NY|3600100000|ALBANY|1', 'turnout_tot', 0.0)
        ) AS n (eavs_row_id, question, number);
        CREATE TABLE uf_vep_turnout AS SELECT * FROM (VALUES
          ('NH', 2024, 70300), ('NY', 2006, 4703830)) AS u ("State_Abbr", "Year", total_ballots_counted);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, years VARCHAR);
        CREATE TABLE survey_corrections (survey_row VARCHAR, official_ballots BIGINT);
        CREATE TABLE survey_unmarked_numbers AS FROM survey_numbers WHERE number > 0;
        CREATE TABLE survey_state_totals AS """
        + (HERE / "survey_state_totals.sql").read_text()
    )
    # A whole state of zeros gave no answer, so New York isn't compared.
    rows = con.execute(
        'SELECT "State_Abbr", comparison_kind, fits, round(coverage_share, 4) FROM survey_state_totals'
    ).fetchall()
    assert rows == [("NH", "partial_98pct", True, round(100000.0 / 100500.0, 4))]


def test_check_tests_harness_is_deterministic():
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "run_check_tests", HERE.parent / "scripts" / "run_check_tests.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    r1 = mod.evaluate_checks(seed=mod.DEFAULT_SEED)
    r2 = mod.evaluate_checks(seed=mod.DEFAULT_SEED)
    assert r1 == r2
    assert r1["planted"] == 60
    assert 0.0 <= r1["voter_weighted_recall"] <= 1.0
    assert r1["shock_fp_rate"] == 0.0
    assert r1["shock_control_caught"] >= 1
    # Test mark-level reconciliation unconditionally without requiring deep git history (shallow CI clones).
    old_rows = [
        {
            "Year": "2006",
            "State_Abbr": "IN",
            "level": "row",
            "FIPSCode": "1800100000",
            "Jurisdiction_Name": "ADAMS COUNTY",
            "canonical_geo_id": "18001",
            "action": "blank",
            "erratum_id": "OLD_ED",
            "columns": "turnout_ed;turnout_tot",
            "correct_value": "",
        },
        {
            "Year": "2006",
            "State_Abbr": "MN",
            "level": "row",
            "FIPSCode": "2700100000",
            "Jurisdiction_Name": "AITKIN COUNTY",
            "canonical_geo_id": "27001",
            "action": "blank",
            "erratum_id": "OLD_MN",
            "columns": "turnout_tot",
            "correct_value": "",
        },
    ]
    new_rows = [
        {
            "Year": "2006",
            "State_Abbr": "IN",
            "level": "row",
            "FIPSCode": "1800100000",
            "Jurisdiction_Name": "ADAMS COUNTY",
            "canonical_geo_id": "18001",
            "action": "blank",
            "erratum_id": "NEW_TOT",
            "columns": "turnout_tot",
            "correct_value": "",
        },
        {
            "Year": "2006",
            "State_Abbr": "MN",
            "level": "row",
            "FIPSCode": "2700100000",
            "Jurisdiction_Name": "AITKIN COUNTY",
            "canonical_geo_id": "27001",
            "action": "set",
            "erratum_id": "SET_MN",
            "columns": "turnout_tot",
            "correct_value": "7000",
        },
    ]
    synth = mod.reconcile_correction_rows(
        old_rows,
        new_rows,
        survey_cols=["turnout_ed", "turnout_tot"],
        fit=100,
        reviewed_kept=5,
        newly_marked=10,
    )
    assert synth["compared_before"] == 115
    assert synth["retracted_to_clean"] == 1
    assert synth["blank_to_set"] == 1
    assert synth["reattributed_erratum_id"] == 1
    assert synth["reattributed_or_set"] == 2
    assert synth["marks_taken_back"] == 1

    # Verify committed state_files.csv conservation on disk (works in shallow clones).
    with (HERE.parent / "answers" / "assets" / "state_files.csv").open(encoding="utf-8") as fh:
        committed_sf = list(csv.DictReader(fh))[-1]
    assert int(committed_sf["compared_before"]) == (
        int(committed_sf["fit"])
        + int(committed_sf["reviewed_kept"])
        + int(committed_sf["newly_marked"])
    )
    assert int(committed_sf["retracted_to_clean"]) == int(committed_sf["marks_taken_back"]) == 94

    # When full git history is present, verify git-ref reconciliation matches committed values.
    if mod._has_git_ref(mod.STATE_FILES_BASE_REF) and mod._has_git_ref(mod.STATE_FILES_HEAD_REF):
        sf = mod.reconcile_state_files()
        assert sf["compared_before"] == sf["fit"] + sf["reviewed_kept"] + sf["newly_marked"]
        assert sf["retracted_to_clean"] == 94
        assert sf["marks_taken_back"] == 94


def test_state_totals_uses_turnout_weight_when_regist_tot_is_zero():
    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE survey_numbers AS SELECT * FROM (VALUES
          ('2006|ND|3801700000|CASS|1', 'regist_tot', 0.0),
          ('2006|ND|3801700000|CASS|1', 'turnout_tot', 50000.0),
          ('2006|ND|3801500000|BURLEIGH|1', 'regist_tot', 40000.0),
          ('2006|ND|3801500000|BURLEIGH|1', 'turnout_tot', 30000.0)
        ) AS n (eavs_row_id, question, number);
        CREATE TABLE uf_vep_turnout AS SELECT 'ND' AS "State_Abbr", 2006 AS "Year", 80000 AS total_ballots_counted;
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, years VARCHAR);
        CREATE TABLE survey_corrections (survey_row VARCHAR, official_ballots BIGINT);
        CREATE TABLE survey_unmarked_numbers AS SELECT * FROM survey_numbers WHERE eavs_row_id LIKE '%BURLEIGH%';
        CREATE TABLE survey_state_totals AS """
        + (HERE / "survey_state_totals.sql").read_text()
    )
    assert con.execute("SELECT count(*) FROM survey_state_totals").fetchone()[0] == 0


def test_a_countys_own_wrong_numbers_leave_its_total_traded_ones_too():
    con = survey(
        [
            {"place": "0100100000", "ballots": 5000, "prov_tot": 200},
            {"place": "0100300000", "ballots": 5000, "prov_tot": 200},
        ],
        [
            ("2024|AL|0100100000|OFFICE", "row", "01001", "^(prov_tot)$"),
            ("2024|AL|0100100000|OFFICE", "row", "01001", "^(turnout_tot)$"),
        ],
    )
    con.execute(
        "UPDATE survey_corrections SET still_adds_up = true WHERE wrong_columns = '^(prov_tot)$'"
    )
    con.execute(f"CREATE TABLE survey_totals AS {TOTALS}")
    rows = {
        (place, q): left_out
        for place, q, left_out in con.execute(
            "SELECT place_id, question, is_left_out FROM survey_totals WHERE place_id = '01001'"
        ).fetchall()
    }
    assert rows[("01001", "turnout_tot")] is True
    # The tables leave it out as well: a traded number is still not this county's.
    assert rows[("01001", "prov_tot")] is True


def test_far_numbers_detects_midterm_spike_in_small_state():
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO with_commas(n) AS format('{:,}', CAST(round(n) AS BIGINT))")
    con.execute("""
        CREATE TABLE usable_numbers AS
          SELECT county || '-' || y AS eavs_row_id, 'turnout_tot' AS question, y AS "Year",
                 'DE' AS "State_Abbr", county AS office_code, county AS place_id, county AS place_name,
                 CAST(NULL AS DOUBLE) AS turnout_allmail,
                 CASE
                   WHEN county = '10001' AND y = 2018 THEN 20000.0
                   WHEN y % 4 = 0 THEN 1500.0
                   ELSE 1000.0
                 END AS number
          FROM (VALUES ('10001'), ('10003'), ('10005')) c(county),
               (SELECT unnest([2004, 2006, 2008, 2010, 2012, 2014, 2016, 2018, 2020, 2022, 2024]) AS y)
    """)
    sql = (HERE.parent / "answers" / "tables" / "far_numbers.sql").read_text()
    rows = con.execute(f"SELECT eavs_row_id, number FROM ({sql})").fetchall()
    assert rows == [("10001-2018", 20000.0)]


def test_nd_2006_zero_registration_keeps_turnout_voters_and_flags_zero_ballots():
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    con.execute("CREATE MACRO unless(cond, x) AS CASE WHEN cond THEN NULL ELSE x END")
    con.execute(
        "CREATE MACRO total_of(total, part) AS CASE WHEN total = 0 AND part > 0 THEN NULL ELSE total END"
    )
    jsql = (HERE.parent / "answers" / "tables" / "jurisdictions.sql").read_text()
    jsql = jsql.replace(
        "last_value(own_voters) IGNORE NULLS", "last_value(own_voters IGNORE NULLS)"
    ).replace("first_value(own_voters) IGNORE NULLS", "first_value(own_voters IGNORE NULLS)")
    ts_cols = [
        "regist_tot",
        "regist_actv",
        "regist_inctv",
        "turnout_tot",
        "turnout_ed",
        "turnout_ev",
        "turnout_mail",
        "turnout_allmail",
        "remov_tot",
        "remov_moved",
        "remov_death",
        "remov_convic",
        "remov_novote",
        "confnotc_tot",
        "confnotc_udeliv",
        "confnotc_unret",
        "confnotc_nochange",
        "confnotc_update",
        "mail_trans_tot",
        "mail_ret",
        "mail_count",
        "mail_rej_tot",
        "mail_rej_late",
        "mail_rej_postmark",
        "mail_rej_novotersign",
        "mail_rej_nomatchsign",
        "mail_rej_nowitnsign",
        "mail_rej_noeosign",
        "mail_rej_unofenvel",
        "mail_rej_missballot",
        "mail_rej_nosecrenvel",
        "mail_rej_multballot",
        "mail_rej_unsealenvel",
        "mail_rej_noaddress",
        "mail_rej_noreqdoc",
        "prov_tot",
        "prov_countfull",
        "prov_countpart",
        "prov_rej",
        "prov_oth",
        "pworker_tot",
        "pworker_ed",
        "pworker_ev",
        "precinct_tot",
        "pollplace_ed_tot",
        "pollplace_tot",
    ]
    null_cols = ", ".join(
        f"CAST(NULL AS DOUBLE) AS {c}"
        for c in ts_cols
        if c not in ("regist_tot", "regist_actv", "turnout_tot")
    )
    con.execute(f"""
        CREATE TABLE timeseries AS SELECT * FROM (VALUES
          ('2006|ND|3801700000|CASS|1', 2006, 'ND', '3801700000', 'CASS COUNTY', '38017', 0.0, 0.0, 50000.0),
          ('2006|ND|3800100000|ADAMS|1', 2006, 'ND', '3800100000', 'ADAMS COUNTY', '38001', 0.0, 0.0, 0.0)
        ) AS t(eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name", county_fips, regist_tot, regist_actv, turnout_tot);
        CREATE TABLE timeseries_ext AS SELECT *, {null_cols} FROM timeseries;
        DROP TABLE timeseries;
        ALTER TABLE timeseries_ext RENAME TO timeseries;
        CREATE TABLE eavs_geo_bridge (eavs_row_id VARCHAR, canonical_geo_id VARCHAR, geo_resolution VARCHAR, regist_tot_jump_flag BOOLEAN, county_fips_2022 VARCHAR, county_fips_2020 VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN);
        CREATE TABLE corrections ("Year" BIGINT, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR, "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, level VARCHAR, cause VARCHAR, action VARCHAR, columns VARCHAR, correct_value DOUBLE);
        CREATE TABLE jurisdictions AS {jsql}
    """)
    rows = {
        r[0]: (r[1], r[2], r[3])
        for r in con.execute(
            'SELECT "FIPSCode", voters, turnout_tot, ballots_unanswered FROM jurisdictions'
        ).fetchall()
    }
    # The state registers nobody, so the question doesn't apply. A 0 would say that nobody could vote.
    assert con.execute(
        "SELECT count(regist_tot), count(regist_actv) FROM jurisdictions"
    ).fetchone() == (0, 0)
    assert rows["3801700000"] == (50000.0, 50000.0, False)
    assert rows["3800100000"][2] is True
