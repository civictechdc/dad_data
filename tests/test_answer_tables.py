"""Answer tables that add up rows a publisher lists more than once."""

import json
import re
import runpy
import sys
import types

import duckdb
import pandas as pd
import pytest

import answers


def answer_sql(name: str) -> str:
    sql = answers.expand((answers.ROOT / "answers" / "tables" / f"{name}.sql").read_text())
    return re.sub(r"(\w+_value\(\w+)\) IGNORE NULLS", r"\1 IGNORE NULLS)", sql)  # DuckDB's spelling


def add_functions(con: duckdb.DuckDBPyConnection, *names: str) -> None:
    for name in names:
        function = json.loads((answers.ROOT / "functions" / name / "function.json").read_text())
        given = ", ".join(argument["name"] for argument in function["arguments"])
        con.execute(f"CREATE MACRO {name}({given}) AS {function['expression']}")


def answer_tables(*surveys: list[dict]) -> duckdb.DuckDBPyConnection:
    """The first answer tables, from Alabama's offices with the given counts in 2022, 2024 and so on."""
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    add_functions(con, "unless", "share", "few_answered", "material_blank", "total_of")
    kinds = {"number": "DOUBLE", "year": "INTEGER"}
    columns = answers.SOURCES["timeseries"]["columns"].items()
    con.execute(f"""
        CREATE TABLE timeseries ({", ".join(f'"{c}" {kinds.get(k, "VARCHAR")}' for c, k in columns)});
        CREATE TABLE eavs_geo_bridge (eavs_row_id VARCHAR, canonical_geo_id VARCHAR, geo_resolution VARCHAR,
          regist_tot_jump_flag BOOLEAN, county_fips_2020 VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN);
        CREATE TABLE corrections ("Year" INTEGER, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, level VARCHAR, cause VARCHAR,
          action VARCHAR, columns VARCHAR, correct_value DOUBLE, erratum_id VARCHAR);
        CREATE TABLE state_rates ("Year" INTEGER, "State_Abbr" VARCHAR, cvap_est DOUBLE,
          registration_rate DOUBLE, turnout_rate DOUBLE, turnout_rate_coverage_share DOUBLE,
          turnout_rate_cvap DOUBLE, turnout_rate_cvap_coverage_share DOUBLE, active_registration_rate DOUBLE)""")
    for number, offices in enumerate(surveys):
        for office in offices:
            place, year = office["place"], 2022 + 2 * number
            counts = {count: value for count, value in office.items() if count != "place"}
            row = {"eavs_row_id": f"{year}|{place}", "Year": year, "State_Abbr": "AL"}
            row |= {"Jurisdiction_Name": place, **counts}
            names = ", ".join(f'"{name}"' for name in row)
            con.execute(
                f"INSERT INTO timeseries ({names}) VALUES ({', '.join('?' * len(row))})",
                [*row.values()],
            )
            con.execute(
                "INSERT INTO eavs_geo_bridge VALUES (?, ?, 'county', false, ?, ?)",
                [row["eavs_row_id"], *[place] * 3],
            )
    for name in ("jurisdictions", "state_rows", "state_unmarked_rows", "state_totals"):
        con.execute(f"CREATE TABLE {name} AS {answer_sql(name)}")
    return con


def test_rhode_island_batches_counted_together_are_counted_once():
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE ri_rla_batches AS SELECT * FROM (VALUES
          (2024, 'MB Pawtucket 1', 'MB Pawtucket 1&2', 650.0),
          (2024, 'MB Pawtucket 2', 'MB Pawtucket 1&2', 614.0),
          (2024, 'MB Pawtucket 1&2', 'Combines MB Pawtucket 1, MB Pawtucket 2', 1264.0),
          (2024, 'Pawtucket 2801', NULL, 605.0),
          (2026, 'Smithfield 3106 (combined)', 'Combines Smithfield 3106 - 1', 679.0)
        ) b("Year", batch_name, combined_batch, ballots_in_batch)
    """)
    query = (answers.ROOT / "answers" / "tables" / "rhode_island_audits.sql").read_text()
    con.execute(f"CREATE TABLE audits AS {query}")
    assert con.sql("SELECT batch_name FROM audits WHERE is_sum").fetchall() == [
        ("MB Pawtucket 1&2",)
    ]
    counted = 'SELECT sum(ballots_in_batch) FROM audits WHERE NOT is_sum GROUP BY "Year" ORDER BY 1'
    assert con.sql(counted).fetchall() == [(679.0,), (1869.0,)]


def test_a_zero_that_a_whole_state_shares_is_no_answer():
    sql = (answers.ROOT / "answers" / "tables" / "jurisdictions.sql").read_text()
    asked = sql[sql.index("asked AS (") : sql.index("), answered AS (")]
    names = ("regist_tot", "turnout_tot", "remov_tot", "remov_moved", "remov_convic")
    names += ("remov_death", "remov_novote", "confnotc_tot", "mail_trans_tot", "mail_ret")
    names += ("pworker_tot", "removed_most", "regist_actv", "mail_count", "mail_rej_tot")
    names += ("turnout_ed", "turnout_ev", "turnout_mail", "turnout_allmail", "rejected_most")
    names += ("mail_rej_late", "mail_rej_novotersign", "mail_rej_nomatchsign", "pworker_ed")
    names += ("prov_tot", "prov_rej", "provisional_most", "pollplace_ed_tot")
    con = duckdb.connect()
    con.execute("CREATE MACRO unless(wrong, value) AS CASE WHEN wrong THEN NULL ELSE value END")
    # Alabama's six counties all say 0. Two in Alaska don't. Arizona has too few to tell. Oregon mails
    # every voter a ballot, so nobody voting on Election Day is true there. South Dakota has early voters.
    con.execute(f"""CREATE TABLE placed AS
        SELECT 2024 AS "Year", state AS "State_Abbr", number, number = 5 AS reasons_above_total,
          state = 'OR' AS workers_are_minimum, {", ".join(f"0 AS {n}" for n in names)}
        FROM (VALUES ('AL', 6), ('AK', 6), ('AZ', 5), ('OR', 6), ('SD', 6)) s(state, size), range(6) n(number)
        WHERE number < size;
        UPDATE placed SET turnout_tot = 50 WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET remov_moved = 9, removed_most = 9
          WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET mail_rej_late = 9, rejected_most = 9
          WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET turnout_tot = 50, turnout_allmail = 50 WHERE "State_Abbr" = 'OR';
        UPDATE placed SET prov_rej = 9, provisional_most = 9
          WHERE "State_Abbr" = 'AK' AND number < 1;
        UPDATE placed SET pworker_tot = 4 WHERE "State_Abbr" IN ('AK', 'OR')""")
    found = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(turnout_tot), count(remov_moved),
        count(remov_novote), count(remov_death), count(*) FILTER (WHERE filed_no_ballots)
        FROM asked WHERE "State_Abbr" < 'OR' GROUP BY 1 ORDER BY 1""").fetchall()
    # No removals for not voting can be true of a whole state, when it gave other reasons. No deaths can't.
    # The reasons of the sixth county add up to more than its removals.
    assert found == [("AK", 6, 5, 5, 0, 4), ("AL", 0, 0, 0, 0, 6), ("AZ", 5, 5, 5, 5, 5)]
    # The same goes for the reasons that mail ballots were turned away.
    reasons = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(mail_rej_late),
        count(mail_rej_nomatchsign) FROM asked WHERE "State_Abbr" < 'AZ' GROUP BY 1 ORDER BY 1""")
    assert reasons.fetchall() == [("AK", 6, 6), ("AL", 0, 0)]
    # Nobody in Alabama had a provisional ballot, which only Minnesota, North Dakota and New Hampshire allow.
    # Oregon filed 4 poll workers for each precinct.
    counts = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(prov_tot), count(prov_rej),
        count(pworker_tot) FROM asked WHERE "State_Abbr" IN ('AK', 'AL', 'OR') GROUP BY 1 ORDER BY 1""")
    assert counts.fetchall() == [("AK", 6, 6, 6), ("AL", 0, 0, 0), ("OR", 0, 0, 0)]
    ways = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(turnout_ed), count(turnout_ev),
        count(turnout_mail), count(mail_count) FROM asked GROUP BY 1 ORDER BY 1""").fetchall()
    assert ways == [
        ("AK", 0, 6, 0, 0),
        ("AL", 0, 6, 0, 0),
        ("AZ", 5, 5, 5, 5),
        ("OR", 6, 6, 6, 0),
        ("SD", 0, 0, 0, 0),
    ]


def test_a_zero_next_to_ballots_of_the_same_kind_is_no_answer():
    con = answer_tables(
        [
            {"place": "01001", "turnout_tot": 100, "turnout_ed": 0},
            {"place": "01003", "turnout_tot": 100, "turnout_ed": 0, "turnout_mail": 100},
            {"place": "01005", "turnout_mail": 0, "mail_count": 100},
            {"place": "01007", "turnout_mail": 0, "mail_count": 100, "turnout_allmail": 100},
            {"place": "01009", "mail_ret": 10_001, "mail_rej_tot": 0},
            {"place": "01011", "mail_ret": 10_000, "mail_rej_tot": 0},
            {"place": "01013", "turnout_ed": 300, "pollplace_ed_tot": 0},
            {"place": "01015", "turnout_ed": 299, "pollplace_ed_tot": 0},
        ]
    )
    found = con.sql("""SELECT canonical_geo_id[4:], turnout_ed, turnout_mail, mail_rej_tot, pollplace_ed_tot
        FROM jurisdictions WHERE 0 IN (turnout_ed, turnout_mail, mail_rej_tot, pollplace_ed_tot) ORDER BY 1""")
    assert found.fetchall() == [
        ("03", 0, 100, None, None),
        ("07", None, 0, None, None),
        ("11", None, None, 0, None),
        ("15", 299, None, None, 0),
    ]


def test_notices_from_one_place_in_twenty_are_no_answer_elsewhere():
    places = [{"place": f"01{n:03}", "confnotc_tot": 9 if n == 1 else 0} for n in range(1, 21)]
    con = answer_tables([*places, {"place": "01021", "confnotc_tot": 9}])
    assert con.sql("SELECT count(confnotc_tot) FROM jurisdictions").fetchall() == [(2,)]
    con = answer_tables([*places, *({"place": f"01{n:03}", "confnotc_tot": 9} for n in (21, 22))])
    assert con.sql("SELECT count(confnotc_tot) FROM jurisdictions").fetchall() == [(22,)]


def test_a_zero_that_the_offices_other_counts_rule_out_is_no_answer():
    con = answer_tables(
        [
            {"place": "01001", "mail_ret": 100, "mail_count": 0, "remov_tot": 0},
            {"place": "01003", "mail_ret": 100, "mail_count": 0, "mail_rej_tot": 100},
            {"place": "01005", "regist_tot": 20_001, "remov_tot": 0},
            {"place": "01007", "turnout_ed": 200, "turnout_ev": 100, "pworker_tot": 0},
            {"place": "01009", "turnout_ed": 200, "turnout_mail": 800, "pworker_tot": 0},
            {"place": "01011", "regist_tot": 30, "turnout_tot": 0, "pworker_tot": 0},
        ]
    )
    found = con.sql("SELECT mail_count, remov_tot, pworker_tot FROM jurisdictions ORDER BY 1, 2, 3")
    assert found.fetchall() == [
        (0, None, None),
        (None, 0, None),
        (None, None, 0),
        (None, None, None),
        (None, None, None),
        (None, None, None),
    ]


SMALL_AND_LARGE = [
    {"place": "01001", "regist_tot": 100, "turnout_tot": 50},
    {"place": "01003", "regist_tot": 900, "turnout_tot": 300},
]


def test_an_office_that_answers_nothing_counts_as_much_as_in_its_last_survey():
    silent = [{"place": "01003"}, {"place": "01005", "regist_tot": 1_000, "turnout_tot": 400}]
    con = answer_tables(SMALL_AND_LARGE, silent)
    assert con.sql(
        """SELECT "Year", canonical_geo_id, voters FROM jurisdictions ORDER BY 1, 2"""
    ).fetchall() == [
        (2022, "01001", 100),
        (2022, "01003", 900),
        (2024, "01003", 900),
        (2024, "01005", 1_000),
    ]
    totals = con.sql('SELECT "Year", regist_tot, turnout_tot FROM state_totals ORDER BY 1')
    assert totals.fetchall() == [(2022, 1_000, 350), (2024, None, None)]


def test_an_office_that_is_gone_counts_for_nothing():
    """The survey still lists a place in the year that another took over, without a number."""
    town = {"Jurisdiction_Name": "TOWN OF LISBON - WAUKESHA COUNTY"}
    village = {"Jurisdiction_Name": "VILLAGE OF LISBON - WAUKESHA COUNTY"}
    con = answer_tables(
        [*SMALL_AND_LARGE, {"place": "01007", "regist_tot": 500, **town}],
        [
            {"place": "01003"},
            {"place": "01007", **town},
            {"place": "01009", "regist_tot": 500, **village},
        ],
    )
    silent = """SELECT canonical_geo_id, voters FROM jurisdictions
      WHERE "Year" = 2024 AND regist_tot IS NULL ORDER BY 1"""
    assert con.sql(silent).fetchall() == [("01003", 900), ("01007", None)]


def test_state_rates_come_from_the_totals_shown():
    con = answer_tables([*SMALL_AND_LARGE, {"place": "01005", "regist_tot": 50}])
    rates = """SELECT registration_rate, turnout_rate_cvap, round(turnout_rate, 6),
      active_registration_rate FROM state_totals"""
    assert con.sql(rates).fetchall() == [(None, None, 0.35, None)]
    # The published rates say which ones to show. The numbers behind them are from an older survey file.
    con.execute("INSERT INTO state_rates VALUES (2022, 'AL', 2100, 0.9, 0.9, 1, NULL, NULL, 0.9)")
    con.execute(f"CREATE OR REPLACE TABLE state_totals AS {answer_sql('state_totals')}")
    assert con.sql(rates).fetchall() == [(0.5, None, 0.35, None)]


def test_the_states_own_count_of_ballots_goes_before_the_sum_of_its_offices():
    con = answer_tables([*SMALL_AND_LARGE, {"place": "01005", "regist_tot": 50, "turnout_tot": 10}])
    totals = "SELECT turnout_tot, round(turnout_rate, 6) FROM state_totals"
    assert con.sql(totals).fetchall() == [(360, 0.342857)]
    con.execute("""INSERT INTO corrections ("Year", "State_Abbr", level, action, columns, correct_value)
      VALUES (2022, 'AL', 'state_total', 'set', 'turnout_tot', 420)""")
    con.execute(f"CREATE OR REPLACE TABLE state_totals AS {answer_sql('state_totals')}")
    assert con.sql(totals).fetchall() == [(420, 0.4)]


def test_the_share_of_offices_that_answered_stands_where_their_total_is_wrong():
    con = answer_tables([*SMALL_AND_LARGE, {"place": "01005", "regist_tot": 50}])
    con.execute("""INSERT INTO corrections ("Year", "State_Abbr", level, action, columns)
      VALUES (2022, 'AL', 'state_total', 'blank', 'turnout_tot')""")
    for name in ("jurisdictions", "state_rows", "state_unmarked_rows", "state_totals"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {answer_sql(name)}")
    shares = "SELECT turnout_tot, round(turnout_coverage, 6), regist_coverage FROM state_totals"
    assert con.sql(shares).fetchall() == [(None, 0.666667, 1.0)]


def test_poll_workers_that_follow_a_formula_are_no_count():
    sql = (answers.ROOT / "answers" / "tables" / "jurisdictions.sql").read_text()
    minimums = sql[sql.index("worker_ratios AS (") : sql.index("), placed AS (")]
    con = duckdb.connect()
    # Alabama files 6 for each precinct, but for one county. Alaska files 3 for each polling place.
    # Arizona counts, and Delaware has too few places to tell.
    con.execute("""CREATE TABLE timeseries AS
        SELECT 2024 AS "Year", state AS "State_Abbr", number AS precinct_tot, 2 * number AS pollplace_ed_tot, NULL AS pollplace_tot,
               CASE state WHEN 'AL' THEN 6 * number + CASE WHEN number = 50 THEN 1 ELSE 0 END
                 WHEN 'AZ' THEN 6 * number + number % 4 ELSE 6 * number END AS pworker_tot
        FROM (VALUES ('AK', 60), ('AL', 60), ('AZ', 60), ('DE', 3)) s(state, size), range(1, 61) n(number)
        WHERE number <= size""")
    found = con.sql(
        f'WITH {minimums}) SELECT "State_Abbr" FROM worker_minimums WHERE workers_are_minimum ORDER BY 1'
    )
    assert found.fetchall() == [("AK",), ("AL",)]


def test_a_polling_place_is_in_the_county_its_list_names():
    con = duckdb.connect()
    con.execute("CREATE MACRO county_key(name) AS replace(upper(name), ' COUNTY', '')")
    # Maine's election offices are towns. Penobscot is a town in Hancock County, and also a county.
    con.execute("""
        CREATE TABLE county_codes AS SELECT * FROM (VALUES
          ('23009', 2022, 'ME', 'Hancock County'), ('23019', 2022, 'ME', 'Penobscot County'),
          ('23005', 2022, 'ME', 'Cumberland County')
        ) c(code, version, "State_Abbr", county_name);
        CREATE TABLE jurisdictions AS SELECT 2024 AS "Year", 'ME' AS "State_Abbr",
          'PENOBSCOT' AS "Jurisdiction_Name", '23009' AS county_fips_2020, '23009' AS county_fips_2022;
        CREATE TABLE zip_counties AS SELECT '04401' AS zip5, true AS is_main_county,
          'ME' AS "State_Abbr", '23019' AS county_fips_2022;
        CREATE TABLE cdc_svi AS SELECT '23019' AS county_fips_2022, 3557.0 AS area_sqmi;
        CREATE TABLE publici_sites AS
        SELECT y AS "Year", 'ME' AS "State_Abbr", county_name, town AS jurisdiction_name,
               '1-1' AS precinct_id, town || ' Hall' AS facility_name,
               CASE WHEN town = 'Bangor' AND y = 2014 THEN '2 Elm St' ELSE '1 Main St' END
                 AS facility_street_address, NULL AS facility_zip,
               CASE WHEN town LIKE 'Mail%' THEN 'no place'
                    WHEN county_name = 'Cumberland' AND y = 2014 THEN 'not named'
                    ELSE 'named' END AS place_status
        FROM (VALUES ('Penobscot', 'Bangor'), ('Penobscot', 'Orono'), ('Penobscot', 'Old Town'),
                     ('Hancock', 'Penobscot'), ('Hancock', 'Mail Only'), ('Cumberland', 'Portland'),
                     ('Cumberland', 'Gray')) t(county_name, town), (VALUES (2012), (2014)) e(y)
        UNION ALL
        SELECT y, 'ME', 'Hancock', 'Bar Harbor', 'A' || n, 'Site ' || n, n || ' Main St', NULL, 'named'
        FROM range(1, 9) sites(n), (VALUES (2012), (2016)) e(y)
        UNION ALL
        SELECT 2016, 'ME', 'Hancock', 'Penobscot', '1-1', 'Penobscot Hall', '1 Main St', NULL, 'named'
    """)
    query = (answers.ROOT / "answers" / "tables" / "polling_place_moves.sql").read_text()
    found = con.sql(f"""SELECT county_fips_2022, latest_sites, precincts_per_site_jump_pct,
        round(precincts_moved_share, 2) FROM ({query}) ORDER BY 1""").fetchall()
    # Every town calls its precinct 1-1. Bangor's moved, so a third of the county's did. Cumberland's
    # 2014 list only says "any vote center", so that election isn't compared with the one before.
    # Hancock has 9 places in 2012 and 2016 but 1 in 2014, so its 2014 list is incomplete.
    assert found == [("23005", 2, None, None), ("23009", 9, 0, 0), ("23019", 3, 0, 0.33)]


def test_a_zero_in_2006_is_an_answer():
    # eavs_clc has emptied the zeros that stood for no answer, and lists them in `survey_changed_values`.
    office = {
        "place": "01001",
        "Year": 2006,
        "regist_tot": 900,
        "turnout_tot": 500,
        "remov_tot": 40,
    }
    office |= {"remov_moved": 40, "remov_novote": 0}
    con = answer_tables([office])
    assert con.sql("SELECT remov_moved, remov_novote FROM jurisdictions").fetchall() == [(40, 0)]


def test_a_state_count_of_voters_in_person_needs_nearly_all_offices(monkeypatch):
    library = types.SimpleNamespace(table_function=lambda function: function)
    monkeypatch.setitem(sys.modules, "docspec_function", library)
    run = runpy.run_path(str(answers.ROOT / "functions" / "state_survey_ratios" / "run.py"))
    survey = pd.DataFrame(
        {
            "Year": [2020, 2020],
            "State_Abbr": ["AZ", "AZ"],
            "regist_tot": [100.0, 900.0],
            "turnout_tot": [80.0, 700.0],
            "in_person_turnout": [30.0, None],
        }
    )
    state = pd.DataFrame({"Year": [2020], "State_Abbr": ["AZ"], "in_person_turnout": [30.0]})
    counts = {"in_person_turnout": "in_person_turnout"}
    assert (
        run["without_partial_counts"](state, survey, counts, 0.9)["in_person_turnout"].isna().all()
    )


@pytest.mark.parametrize(
    ("offices", "kept"),
    [
        # Registered voters, voters and rejected ballots of each office.
        # One of two is too few, unless it answers for the whole state.
        ([(100.0, None, 649.0), (900.0, None, None)], False),
        ([(600.0, None, 649.0), (400.0, None, None)], True),
        ([(None, None, 649.0), (900.0, None, None), (100.0, None, 1.0)], True),
        ([(None, None, 1.0), (900.0, None, None), (100.0, None, 649.0)], False),
        # Maine's office files the ballots from overseas as its turnout too.
        ([(None, 700.0, 649.0), (90000.0, 60000.0, None)], True),
        # North Dakota has no registered voters at all.
        ([(None, 100.0, 649.0), (None, 900.0, None)], False),
    ],
)
def test_a_state_count_of_overseas_ballots_needs_half_of_the_voters(monkeypatch, offices, kept):
    library = types.SimpleNamespace(table_function=lambda function: function)
    monkeypatch.setitem(sys.modules, "docspec_function", library)
    run = runpy.run_path(str(answers.ROOT / "functions" / "state_survey_ratios" / "run.py"))
    survey = pd.DataFrame(offices, columns=["regist_tot", "turnout_tot", "rej_tot"]).assign(
        Year=2024, State_Abbr="AL"
    )
    state = pd.DataFrame({"Year": [2024], "State_Abbr": ["AL"], "rej_tot_clean": [650.0]})
    result = run["without_partial_counts"](
        state, survey, run["OVERSEAS_COUNTS"], run["MIN_ANSWERED_OVERSEAS"]
    )
    assert result["rej_tot_clean"].notna().all() == kept


def test_an_inconsistent_number_is_listed_as_filed_with_its_evidence():
    con = answer_tables(
        [
            {"place": "01001", "turnout_tot": 900.0, "regist_tot": 1000.0},
            {"place": "01003", "turnout_tot": 50.0, "regist_tot": 1000.0},
        ]
    )
    details = ", ".join(f'"{c}" DOUBLE' for c in answers.SOURCES["timeseries_details"]["columns"])
    details = details.replace('"eavs_row_id" DOUBLE', '"eavs_row_id" VARCHAR')
    con.execute(f"""
        CREATE TABLE timeseries_details ({details});
        INSERT INTO timeseries_details (eavs_row_id) SELECT eavs_row_id FROM timeseries;
        CREATE TABLE survey_offices (line BIGINT, eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
          "FIPSCode" VARCHAR, "Jurisdiction_Name" VARCHAR);
        CREATE TABLE survey_final_answers (question VARCHAR, line BIGINT, answer DOUBLE);
        CREATE TABLE upstream_errata (erratum_id VARCHAR, basis VARCHAR, evidence_summary VARCHAR);
        INSERT INTO upstream_errata VALUES ('A', 'judgment', 'Too few.'), ('B', 'contradiction', 'Another count.');
        INSERT INTO corrections ("Year", "State_Abbr", "Jurisdiction_Name", level, action, columns,
          correct_value, erratum_id, cause) VALUES
          (2022, 'AL', '01001', 'row', 'blank', 'turnout_*;mail_ret', NULL, 'A', 'size'),
          (2022, 'AL', '01001', 'row', 'blank', 'turnout_tot', NULL, 'B', 'rows'),
          (2022, 'AL', '01003', 'row', 'set', 'turnout_tot', 500, 'B', 'size'),
          (2022, 'AL', NULL, 'state_total', 'blank', 'turnout_tot', NULL, 'A', 'size')""")
    sql = answer_sql("survey_inconsistent_numbers").replace("make_array(", "list_value(")
    sql = re.sub(
        r"named_struct\('question', ('\w+'), 'filed', ", r"{'question': \1, 'filed': ", sql
    )
    sql = sql.replace("AS DOUBLE))", "AS DOUBLE)}").replace("* EXCEPT", "* EXCLUDE")
    listed = con.sql(f"""
        SELECT level, place_name, question, filed_number, number, reason, basis, evidence, erratum_ids
        FROM ({sql}) ORDER BY level, place_name""").fetchall()
    assert listed == [
        (
            "office",
            "01001",
            "turnout_tot",
            900,
            None,
            "conflicts",
            "contradiction",
            "Another count. Too few.",
            "A;B",
        ),
        (
            "office",
            "01003",
            "turnout_tot",
            50,
            500,
            "official_count",
            "contradiction",
            "Another count.",
            "B",
        ),
        ("state", None, "turnout_tot", 950, None, "conflicts", "judgment", "Too few.", "A"),
    ]


def test_every_number_read_as_no_answer_has_its_reason() -> None:
    con = duckdb.connect()
    add_functions(con, "with_commas")
    sql = answer_sql("survey_unanswered_numbers").replace("make_array(", "list_value(")
    sql = re.sub(
        r"named_struct\('question', ('\w+'), 'filed', ", r"{'question': \1, 'filed': ", sql
    )
    numbers = sorted(set(re.findall(r"'used', j\.(\w+)\)", sql)))
    sql = re.sub(r"'used', (j\.\w+)\)", r"'used': \1}", sql)
    columns = ", ".join(f"{name} DOUBLE" for name in numbers)
    details = ", ".join(
        f"CASE WHEN eavs_row_id = 'b' AND '{name}' = 'remov_voterreq' THEN 4 END AS {name}"
        for name in sorted(set(re.findall(r"d\.(remov_\w+)", sql)))
    )
    con.execute(f"""
        CREATE TABLE timeseries (eavs_row_id VARCHAR, "Year" INTEGER, "State_Abbr" VARCHAR,
          "Jurisdiction_Name" VARCHAR, {columns});
        INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "Jurisdiction_Name", regist_tot,
          remov_tot, remov_moved, mail_ret, turnout_tot, pworker_tot) VALUES
          ('a', 2022, 'AL', 'A', 5000, 0, 12, 0, 1500, 8),
          ('b', 2022, 'AL', 'B', 0, 10, 30, 40, 900, 0);
        CREATE TABLE timeseries_details AS SELECT eavs_row_id, {details} FROM timeseries;
        CREATE TABLE jurisdictions AS SELECT * REPLACE (
            CASE WHEN eavs_row_id = 'a' THEN NULL ELSE remov_tot END AS remov_tot,
            CASE WHEN eavs_row_id = 'b' THEN NULL ELSE remov_moved END AS remov_moved,
            nullif(regist_tot, 0) AS regist_tot,
            CASE WHEN eavs_row_id = 'a' THEN NULL ELSE pworker_tot END AS pworker_tot,
            CASE WHEN eavs_row_id = 'b' THEN NULL ELSE mail_ret END AS mail_ret),
          eavs_row_id = 'a' AS workers_are_minimum, eavs_row_id = 'b' AS reasons_above_total,
          '01001' AS canonical_geo_id
        FROM timeseries""")
    listed = con.sql(f"""
        SELECT eavs_row_id, question, filed_number, reason, evidence
        FROM ({sql}) ORDER BY 1, 2""").fetchall()
    assert [row[:4] for row in listed] == [
        ("a", "pworker_tot", 8, "legal_minimum"),
        ("a", "remov_tot", 0, "parts_above_zero"),
        # Nothing explains a number above 0 that disappears, so the contract stops the build.
        ("b", "mail_ret", 40, None),
        ("b", "regist_tot", 0, "other_numbers"),
        ("b", "remov_moved", 30, "above_total"),
    ]
    assert listed[1][4] == "The office gave 0 as the total, but one of its parts is 12."
    assert (
        listed[3][4] == "The office also reports 900 ballots cast, so the 0 stands for no answer."
    )
    # The sum holds every reason, not only the four that the answer tables use.
    assert listed[4][4].endswith(
        "took 10 voters off the list in all, but its reasons add up to 34."
    )


def duck_sql(name: str) -> str:
    sql = answer_sql(name).replace("make_array(", "list_value(")
    sql = sql.replace("array_sort(", "list_sort(").replace("regexp_like(", "regexp_matches(")
    return re.sub(
        r"named_struct\(([^()]*)\)",
        lambda m: "{" + re.sub(r"('\w+'), ([^,]+)", r"\1: \2", m[1]) + "}",
        sql,
    )


def test_a_rare_zero_is_one_that_hardly_any_office_of_its_size_gave():
    con = duckdb.connect()
    for macro in (
        "regexp_like(a, b) AS regexp_matches(a, b)",
        "with_commas(n) AS format('{:,}', n)",
    ):
        con.execute(f"CREATE MACRO {macro}")
    # Offices 0 to 2 gave 0. Office 1 is much smaller, office 2 votes by mail, and all of Ohio gave 0.
    con.execute("""
        CREATE TABLE usable_numbers AS
          SELECT o AS eavs_row_id, question, 2020 AS "Year", CASE WHEN o >= 400 THEN 'OH' ELSE 'AL' END AS "State_Abbr",
            o AS place_id, 'place' AS place_name, CASE WHEN o < 3 OR o >= 400 THEN 0 ELSE 9 END AS number
          FROM range(402) a(o), (VALUES ('turnout_ed'), ('precinct_tot')) b(question);
        CREATE TABLE jurisdictions AS
          SELECT o AS eavs_row_id, CASE WHEN o = 1 THEN 100 ELSE 9000 END AS voters, 5000 AS turnout_tot,
            CASE WHEN o = 2 THEN 0 ELSE 4000 END AS turnout_ed, 0 AS turnout_ev FROM range(402) a(o)""")
    rare = con.sql(
        f"SELECT eavs_row_id, question, evidence FROM ({duck_sql('rare_zeros')}) ORDER BY 1, 2"
    ).fetchall()
    assert [row[:2] for row in rare] == [
        (0, "precinct_tot"),
        (0, "turnout_ed"),
        (2, "precinct_tot"),
    ]
    assert rare[0][2] == (
        "The office gave 0. Offices of similar size (8,192 to 16,383 voters) gave 401 answers to this question in all surveys, "
        "and only 4 are 0. The 0 can be a real count or stand for no answer."
    )


def test_a_lost_answer_counts_only_for_a_question_of_the_scorecards() -> None:
    con = duckdb.connect()
    add_functions(con, "proportion", "completeness_tier")

    def sql(name: str) -> str:
        return answer_sql(name).replace("make_array(", "list_value(")

    con.execute(f"CREATE TABLE scorecard_questions AS {sql('scorecard_questions')}")
    questions = [name for (name,) in con.execute("FROM scorecard_questions").fetchall()]
    numbers = ", ".join(f"{name} DOUBLE" for name in questions)
    names = [
        "eavs_row_id",
        "State_Full",
        "State_Abbr",
        "FIPSCode",
        "county_fips",
        "Jurisdiction_Name",
    ]
    con.execute(f"""
        CREATE TABLE timeseries ({", ".join(f'"{name}" VARCHAR' for name in names)}, "Year" INTEGER, {numbers});
        CREATE TABLE timeseries_codes (eavs_row_id VARCHAR, {numbers});
        INSERT INTO timeseries (eavs_row_id, "State_Abbr", "Year", count_tot) VALUES ('office', 'IN', 2024, -2);
        CREATE TABLE survey_missing_answers AS
          SELECT 'IN' AS "State_Abbr", 2024 AS "Year", variable, 1 AS total_jurisdictions, 0 AS reported,
                 0 AS not_available, 0 AS not_applicable, 0 AS valid_skip, 0 AS not_asked,
                 0 AS negative_anomaly, 1 AS blank
          FROM scorecard_questions;
        CREATE TABLE lost_answer_errors AS
          SELECT 2024 AS "Year", 'IN' AS "State_Abbr", 'office' AS eavs_row_id, unnest(['turnout_tot', 'precinct_tot']) AS variable;
        CREATE TABLE filled_in_answers (eavs_row_id VARCHAR, "State_Abbr" VARCHAR, "Year" BIGINT, variable VARCHAR)""")
    assert "precinct_tot" not in questions
    # The office's -2 can't be a count, so it stands with the blanks and the counts still add up.
    for table, columns in {
        "jurisdiction": "n_not_asked, n_blank",
        "state": "not_asked, blank",
    }.items():
        counts = con.execute(
            f"SELECT {columns} FROM ({sql(f'transparency_scorecard_{table}')})"
        ).fetchone()
        assert counts == (1, len(questions) - 1), table


def test_state_totals_applies_state_total_set_overrides() -> None:
    con = answer_tables([{"place": "18001", "turnout_tot": 100, "regist_tot": 3000000}])
    con.execute('UPDATE timeseries SET "Year" = 2018, "State_Abbr" = \'IN\'')
    con.execute(
        "INSERT INTO corrections VALUES (2018, 'IN', NULL, NULL, 'IN', 'state_total', 'size', 'set', 'turnout_tot', 2308258, NULL)"
    )
    con.execute(
        "INSERT INTO state_rates VALUES (2018, 'IN', 5000000, 0.5, 0.5, 1.0, 0.5, 1.0, 0.5)"
    )
    for name in ("jurisdictions", "state_rows", "state_unmarked_rows", "state_totals"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {answer_sql(name)}")
    assert con.execute(
        "SELECT turnout_tot, round(turnout_rate, 6), round(turnout_rate_cvap, 6), is_turnout_all_zero FROM state_totals"
    ).fetchone() == (
        2308258.0,
        round(2308258.0 / 3000000.0, 6),
        round(2308258.0 / 5000000.0, 6),
        False,
    )
    # Also holds when underlying state_rows turnout_tot is blanked.
    con.execute(
        "INSERT INTO corrections VALUES (2018, 'IN', NULL, '18001', '18001', 'row', 'size', 'blank', 'turnout_tot', NULL, NULL)"
    )
    for name in ("jurisdictions", "state_rows", "state_unmarked_rows", "state_totals"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {answer_sql(name)}")
    assert con.execute(
        "SELECT turnout_tot, round(turnout_rate, 6), is_turnout_all_zero FROM state_totals"
    ).fetchone() == (2308258.0, round(2308258.0 / 3000000.0, 6), False)


def test_a_wrong_number_empties_its_county_but_not_its_states_total() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO code(x) AS lower(trim(x))")
    add_functions(con, "unless", "share", "few_answered", "material_blank", "total_of")
    kinds = {"number": "DOUBLE", "year": "INTEGER"}
    columns = answers.SOURCES["timeseries"]["columns"].items()
    con.execute(f"""
        CREATE TABLE timeseries ({", ".join(f'"{c}" {kinds.get(k, "VARCHAR")}' for c, k in columns)});
        CREATE TABLE eavs_geo_bridge (eavs_row_id VARCHAR, canonical_geo_id VARCHAR, geo_resolution VARCHAR,
          regist_tot_jump_flag BOOLEAN, county_fips_2020 VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN);
        CREATE TABLE corrections ("Year" INTEGER, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, level VARCHAR, cause VARCHAR,
          action VARCHAR, columns VARCHAR, correct_value DOUBLE, erratum_id VARCHAR);
        CREATE TABLE state_rates ("Year" INTEGER, "State_Abbr" VARCHAR, cvap_est DOUBLE,
          registration_rate DOUBLE, turnout_rate DOUBLE, turnout_rate_coverage_share DOUBLE,
          turnout_rate_cvap DOUBLE, turnout_rate_cvap_coverage_share DOUBLE, active_registration_rate DOUBLE);
        CREATE TABLE office_errors ("Year" INTEGER, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR, fips_10_digit VARCHAR,
          any_error BOOLEAN, registration_error BOOLEAN);
        INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name", regist_tot, turnout_tot) VALUES
          -- UT 2016: a wrong number empties its county. The state's total keeps it, as leaving it out makes a hole.
          ('2016|UT|49009', 2016, 'UT', '4900900000', 'DAGGETT COUNTY', 1000, 900),
          ('2016|UT|49011', 2016, 'UT', '4901100000', 'DAVIS COUNTY', 10000, 7000),
          -- VT 2024: two towns' swapped numbers still add up for their county and their state.
          ('2024|VT|5000724175', 2024, 'VT', '5000724175', 'ESSEX TOWN', 5000, 3000),
          ('2024|VT|5000724400', 2024, 'VT', '5000724400', 'ESSEX JUNCTION', 4000, 2500),
          -- IL 2008: county_total blank suppresses Cook+Chicago in county_rows, keeps Chicago in state_rows.
          ('2008|IL|17031', 2008, 'IL', '1703100000', 'COOK COUNTY', 100000, 70000),
          ('2008|IL|17140', 2008, 'IL', '1714000000', 'CHICAGO CITY', 90000, 60000),
          -- IL 2006: the county office's wrong number empties the county, which the city's office is in too.
          ('2006|IL|17113', 2006, 'IL', '1711300000', 'MCLEAN COUNTY', 60000, 23),
          ('2006|IL|17113C', 2006, 'IL', '1706100000', 'BLOOMINGTON CITY', 40000, 18508),
          -- VA 2012: Bedford City (51515, NULL FIPSCode) row blank does not blank parent Bedford County (51019).
          ('2012|VA|51515', 2012, 'VA', NULL, 'BEDFORD CITY', 4000, 3000),
          ('2012|VA|51019', 2012, 'VA', '5101900000', 'BEDFORD COUNTY', 50000, 35000);
        INSERT INTO eavs_geo_bridge VALUES
          ('2016|UT|49009', '49009', 'county', false, '49009', '49009'),
          ('2016|UT|49011', '49011', 'county', false, '49011', '49011'),
          ('2024|VT|5000724175', '5000724175', 'municipality_single_county', false, '50007', '50007'),
          ('2024|VT|5000724400', '5000724400', 'municipality_single_county', false, '50007', '50007'),
          ('2008|IL|17031', '17031', 'county', false, '17031', '17031'),
          ('2008|IL|17140', '1714000000', 'municipal_board', false, '17031', '17031'),
          ('2006|IL|17113', '17113', 'county', false, '17113', '17113'),
          ('2006|IL|17113C', '1706100000', 'municipal_board', false, '17113', '17113'),
          ('2012|VA|51515', '51515', 'county', false, '51515', '51019'),
          ('2012|VA|51019', '51019', 'county', false, '51019', '51019');
        INSERT INTO corrections ("Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name", canonical_geo_id, level, cause, action, columns, correct_value, erratum_id) VALUES
          (2006, 'IL', '1711300000', 'MCLEAN COUNTY', '17113', 'row', 'size', 'blank', 'turnout_tot', NULL, 'IL_2006_MCLEAN'),
          (2016, 'UT', '4900900000', 'DAGGETT COUNTY', '49009', 'row', 'size', 'blank', 'turnout_tot', NULL, 'UT_2016_DAGGETT'),
          (2024, 'VT', '5000724175', 'ESSEX TOWN', '5000724175', 'row', 'rows', 'blank', 'turnout_tot', NULL, 'VT_2024_ESSEX'),
          (2024, 'VT', '5000724400', 'ESSEX JUNCTION', '5000724400', 'row', 'rows', 'blank', 'turnout_tot', NULL, 'VT_2024_ESSEX'),
          (2008, 'IL', NULL, NULL, '17031', 'county_total', 'size', 'blank', 'turnout_tot', NULL, 'IL_2008_COOK'),
          (2012, 'VA', NULL, 'BEDFORD CITY', '51515', 'row', 'size', 'blank', 'regist_tot', NULL, 'VA_2012_BEDFORD');
    """)
    names = ("jurisdictions", "county_rows", "state_rows", "state_unmarked_rows", "state_totals")
    for name in names:
        con.execute(f"CREATE TABLE {name} AS {answer_sql(name)}")
    q = "SELECT eavs_row_id, regist_tot, turnout_tot FROM {}"
    cr = {r[0]: r[1:] for r in con.execute(q.format("county_rows")).fetchall()}
    assert cr["2016|UT|49009"] == (1000.0, None)
    assert cr["2024|VT|5000724175"] == (5000.0, 3000.0)
    assert cr["2006|IL|17113"] == (60000.0, None)
    assert cr["2006|IL|17113C"] == (40000.0, None)
    assert cr["2008|IL|17031"] == (100000.0, None)
    assert cr["2008|IL|17140"] == (90000.0, None)
    assert cr["2012|VA|51515"] == (4000.0, 3000.0)
    assert cr["2012|VA|51019"] == (50000.0, 35000.0)
    sr = {
        r[0]: (r[1], r[2])
        for r in con.execute(
            "SELECT eavs_row_id, regist_tot, turnout_tot FROM state_rows"
        ).fetchall()
    }
    assert sr["2016|UT|49009"] == (1000.0, 900.0)
    assert sr["2024|VT|5000724175"] == (5000.0, 3000.0)
    assert sr["2008|IL|17140"] == (90000.0, 60000.0)
    assert sr["2012|VA|51515"] == (4000.0, 3000.0)
    assert sr["2012|VA|51019"] == (50000.0, 35000.0)
    st = {
        (r[0], r[1]): r[2:]
        for r in con.execute(
            'SELECT "State_Abbr", "Year", turnout_tot, is_turnout_all_zero FROM state_totals'
        ).fetchall()
    }
    assert st["UT", 2016] == (None, False)
    assert st["VT", 2024] == (5500.0, False)
    assert st["IL", 2006] == (None, False)
    assert st["IL", 2008] == (130000.0, False)


def test_county_rows_keep_a_towns_wrong_number_unless_the_county_is_marked() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO code(x) AS lower(trim(x))")
    add_functions(con, "unless")
    cols = answers.SOURCES["timeseries"]["columns"]
    num_cols = [c for c, r in cols.items() if r == "number"]
    con.execute(f"""
        CREATE TABLE jurisdictions (
          eavs_row_id VARCHAR, "Year" INTEGER, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR, canonical_geo_id VARCHAR,
          "Jurisdiction_Name" VARCHAR, county_fips_2022 VARCHAR, county_fips_2020 VARCHAR,
          geo_resolution VARCHAR, regist_tot_jump_flag BOOLEAN, registration_conflict BOOLEAN DEFAULT false, voters DOUBLE,
          workers_are_minimum BOOLEAN, wrong_row VARCHAR, wrong_answer VARCHAR, local_swap_id VARCHAR, wrong_county VARCHAR,
          {", ".join(f'"{c}" DOUBLE' for c in num_cols)}
        );
        CREATE TABLE office_errors ("Year" INTEGER, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR, fips_10_digit VARCHAR,
          any_error BOOLEAN, registration_error BOOLEAN);
        INSERT INTO jurisdictions (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name",
          county_fips_2022, county_fips_2020, geo_resolution, regist_tot, turnout_tot, wrong_row, wrong_county) VALUES
          ('2012|VA|51515', 2012, 'VA', NULL, 'BEDFORD CITY', '51019', '51515', 'county', 4000, 3000, '^(regist_tot)$', NULL),
          ('2012|VA|51019', 2012, 'VA', '5101900000', 'BEDFORD COUNTY', '51019', '51019', 'county', 50000, 35000, NULL, NULL),
          ('2020|IL|17031', 2020, 'IL', '1703100000', 'COOK COUNTY', '17031', '17031', 'county', 100000, 70000, '^(turnout_tot)$', '^(turnout_tot)$'),
          ('2020|IL|17140', 2020, 'IL', '1714000000', 'CHICAGO CITY', '17031', '17031', 'municipal_board', 90000, 60000, NULL, '^(turnout_tot)$'),
          ('2024|CT|0900174190', 2024, 'CT', '0900174190', 'STRATFORD TOWN', '09120', '09001', 'municipality_single_county', 18000, 12000, '^(regist_tot)$', NULL);
    """)
    con.execute(f"CREATE TABLE county_rows AS {answer_sql('county_rows')}")
    got = {
        r[0]: (r[1], r[2])
        for r in con.execute(
            "SELECT eavs_row_id, regist_tot, turnout_tot FROM county_rows"
        ).fetchall()
    }
    assert got == {
        "2012|VA|51515": (4000.0, 3000.0),
        "2012|VA|51019": (50000.0, 35000.0),
        "2020|IL|17031": (100000.0, None),
        "2020|IL|17140": (90000.0, None),
        "2024|CT|0900174190": (18000.0, 12000.0),
    }


def test_state_survey_ratios_zero_voters_fails_closed(monkeypatch) -> None:
    library = types.SimpleNamespace(table_function=lambda function: function)
    monkeypatch.setitem(sys.modules, "docspec_function", library)
    run = runpy.run_path(str(answers.ROOT / "functions" / "state_survey_ratios" / "run.py"))
    survey = pd.DataFrame(
        {
            "Year": [2024, 2024],
            "State_Abbr": ["ZZ", "AK"],
            "regist_tot": [0.0, 1000.0],
            "turnout_tot": [0.0, 500.0],
            "pworker_tot": [10.0, 50.0],
        }
    )
    state = pd.DataFrame(
        {"Year": [2024, 2024], "State_Abbr": ["ZZ", "AK"], "pworker_tot": [10.0, 50.0]}
    )
    out = run["without_partial_counts"](
        state, survey, {"pworker_tot": "pworker_tot"}, 0.9
    ).set_index("State_Abbr")["pworker_tot"]
    assert pd.isna(out["ZZ"])
    assert out["AK"] == 50.0


def one_county_of_mart_7() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    add_functions(con, "county_completeness", "shared_race_list", "share_margin")
    con.execute("""
        CREATE TABLE county_totals AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", '09120' AS county_fips_2022,
          0.0::DOUBLE AS dropped_muni_voter_share, 0.08::DOUBLE AS excluded_share, []::VARCHAR[] AS partly;
        CREATE TABLE voters_by_race AS SELECT 2024 AS "Year", '09120' AS county_fips_2022, NULL::DOUBLE AS svra_black_share;
        CREATE TABLE cdc_svi AS SELECT '09120' AS county_fips_2022, 0.5::DOUBLE AS rpl_themes, 0.5::DOUBLE AS rpl_theme1, 0.5::DOUBLE AS rpl_theme3, 10.0::DOUBLE AS ep_disabl, 5.0::DOUBLE AS ep_limeng, 5.0::DOUBLE AS ep_noint, 2022 AS svi_year;
        CREATE TABLE acs_b18101 AS SELECT '09120' AS county_fips_2022, 50.0::DOUBLE AS adult_disability_est, 5.0::DOUBLE AS adult_disability_moe, 500.0::DOUBLE AS adult_pop_est, 30.0::DOUBLE AS adult_pop_moe, 0.1::DOUBLE AS adult_disability_rate, 0.2::DOUBLE AS senior_65plus_disability_rate;
        CREATE TABLE census_s1810 AS SELECT '09120' AS county_fips_2022, 0.05::DOUBLE AS ambulatory_difficulty_18plus_share, 0.02::DOUBLE AS vision_difficulty_18plus_share;
        CREATE TABLE census_mobility_bb AS SELECT '09120' AS county_fips_2022, 0.1::DOUBLE AS mobility_rate_1yr, 0.9::DOUBLE AS broadband_any_share, 20.0::DOUBLE AS hh_no_internet, 8.0::DOUBLE AS hh_no_internet_moe, 200.0::DOUBLE AS households, 0.0::DOUBLE AS households_moe, 0.1::DOUBLE AS no_internet_share, 25.0::DOUBLE AS adult_18plus_lep_pop, NULL::DOUBLE AS adult_18plus_lep_pop_moe, 500.0::DOUBLE AS adult_18plus_lang_pop, 30.0::DOUBLE AS adult_18plus_lang_pop_moe, 0.05::DOUBLE AS adult_18plus_lep_share;
        CREATE TABLE cps_disability_state AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 0.6::DOUBLE AS raked_turnout_rate, 0.55::DOUBLE AS raked_disability_turnout_rate, 0.62::DOUBLE AS raked_nondisability_turnout_rate, -0.07::DOUBLE AS raked_disability_turnout_gap, 0.09::DOUBLE AS raked_disability_turnout_gap_margin, 178 AS disability_people;
        CREATE TABLE tribal_aiannh AS SELECT '09120' AS county_fips_2022, false AS has_aiannh_overlap, 0.0::DOUBLE AS aiannh_land_area_share, 0.0::DOUBLE AS aian_cvap_share, 0.0::DOUBLE AS aiannh_tract_cvap_share, 1000 AS total_cvap_est, 'spd15_1997' AS race_schema_vintage;
        CREATE TABLE pdb_county AS SELECT '09120' AS county_fips_2022, 20.0::DOUBLE AS low_response_score_pop_wtd, 70.0::DOUBLE AS self_response_rate_cen_2020, 10.0::DOUBLE AS pct_rural_pop_cen_2020, 80000.0::DOUBLE AS med_hhd_inc_acs_20_24;
        CREATE TABLE county_unemployment AS SELECT 2024 AS "Year", '09120' AS county_fips_2022, 4.0::DOUBLE AS bls_unemployment_rate;
        CREATE TABLE umich_vra AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 0 AS vra_case_count, 0 AS vra_plaintiff_success_count, 0 AS vra_violation_found_count;
        CREATE TABLE landmark_voting_citations AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 'd1' AS decision_id, true AS is_published WHERE false; CREATE TABLE federated_fjc_judges AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 'federal_district' AS court_level, 8::BIGINT AS active_judge_count, 5::BIGINT AS senior_judge_count, 6::BIGINT AS active_dem_appointed_count, 2::BIGINT AS active_rep_appointed_count, 1::BIGINT AS vacancy_events_in_year;
        CREATE TABLE texas_spanish_surnames AS SELECT 2024 AS "Year", '09120' AS county_fips_2022, NULL::DOUBLE AS tx_ssvr_share;
        CREATE TABLE census_poverty AS SELECT '09120' AS county_fips_2022, 0.12::DOUBLE AS school_age_poverty_share;
        CREATE TABLE urban_education_county AS SELECT '09120' AS county_fips_2022, 5 AS n_leas, 20.0::DOUBLE AS number_of_schools, 10000.0::DOUBLE AS ccd_total_enrollment, 0.1::DOUBLE AS enr_locale_rural_share, 0.5::DOUBLE AS enr_locale_city_share, 2023 AS year;
        CREATE TABLE felony_disenfranchisement AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 0.0::DOUBLE AS black, 0.0::DOUBLE AS black_pct, 0.0::DOUBLE AS latino, 0.0::DOUBLE AS latino_pct;
        CREATE TABLE county_language_help AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", '09120' AS county_fips_2022, false AS vra_sec203_covered;
        CREATE TABLE county_eligible_voters AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", '09120' AS county_fips_2022, 1000.0::DOUBLE AS county_cvap_5yr_est, '2020-2024' AS county_cvap_5yr_vintage;
    """)
    return con


def test_mart_7_duckdb_alias_and_excluded_share_wired() -> None:
    for mart in (
        "mart_2_mail_rejection_lost_votes",
        "mart_4_polling_access_voter_exp",
        "mart_6_governance_finance_shocks",
        "mart_7_equity_disability_tribal_litigation",
    ):
        sql = answer_sql(mart)
        assert "0.0 AS excluded_errata_voter_share" not in sql, mart
        assert "excluded_share AS excluded_errata_voter_share" in sql, mart
        assert "excluded_share > 0 OR" in sql, mart
    mart7 = answer_sql("mart_7_equity_disability_tribal_litigation")
    assert "LEFT JOIN census_poverty cp" in mart7
    assert "cp.school_age_poverty_share" in mart7
    assert re.search(r"(?<![a-z])p\.school_age_poverty_share", mart7) is None
    m7_sql = mart7.replace("make_array(", "list_value(")
    row = (
        one_county_of_mart_7()
        .execute(f"""
        SELECT is_partial_county_reporting, excluded_errata_voter_share,
               cps_raked_turnout_rate, urban_ed_saipe_child_poverty_rate,
               cps_raked_disability_turnout_gap_margin, cps_disability_people,
               round(acs_b18101_adult_disability_rate_moe, 9), acs_no_internet_share_moe,
               acs_adult_18plus_lep_share_moe
        FROM ({m7_sql})
    """)
        .fetchone()
    )
    assert row == (True, 0.08, 0.6, 0.12, 0.09, 178, 0.008, 0.04, None)


def _duck_answer_sql(name: str) -> str:
    return (
        answer_sql(name)
        .replace("LEFT ANTI JOIN", "ANTI JOIN")
        .replace("* EXCEPT", "* EXCLUDE")
        .replace(" EXCEPT (", " EXCLUDE (")
        .replace("array_has_any(", "list_has_any(")
        .replace("make_array(", "list_value(")
        .replace("'$3-$1-$2'", "'\\3-\\1-\\2'")
    )
