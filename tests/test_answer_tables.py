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
    add_functions(con, "unless", "share", "few_answered", "total_of")
    kinds = {"number": "DOUBLE", "year": "INTEGER"}
    columns = answers.SOURCES["timeseries"]["columns"].items()
    con.execute(f"""
        CREATE TABLE timeseries ({", ".join(f'"{c}" {kinds.get(k, "VARCHAR")}' for c, k in columns)});
        CREATE TABLE eavs_geo_bridge (eavs_row_id VARCHAR, canonical_geo_id VARCHAR, geo_resolution VARCHAR,
          regist_tot_jump_flag BOOLEAN, county_fips_2020 VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN);
        CREATE TABLE corrections ("Year" INTEGER, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, level VARCHAR, cause VARCHAR,
          action VARCHAR, columns VARCHAR, correct_value DOUBLE);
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
    for name in ("jurisdictions", "state_rows", "state_totals"):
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
    for name in ("jurisdictions", "state_rows", "state_totals"):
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
        ALTER TABLE corrections ADD COLUMN erratum_id VARCHAR;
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
        "The office gave 0. Offices with 8,192 to 16,383 registered voters gave 401 answers to this question in all surveys, "
        "and only 4 are 0. The 0 can be a real count or stand for no answer."
    )


def test_an_unusual_number_is_far_from_the_offices_other_surveys() -> None:
    con = duckdb.connect()
    con.execute("SET integer_division = true")  # as in DocSpec
    add_functions(con, "with_commas")

    questions = sorted(
        set(re.findall(r"'question': '(\w+)', 'number': \w\.", duck_sql("usable_numbers")))
    )
    questions += sorted(
        set(re.findall(r"'question': '(\w+)', 'number': d\.", duck_sql("unusual_states")))
        - {*questions}
    )
    columns = ", ".join(
        f"NULL::DOUBLE AS {name}"
        for name in questions
        if name
        not in (
            "regist_tot",
            "regist_actv",
            "turnout_tot",
            "turnout_ed",
            "turnout_mail",
            "turnout_allmail",
            "mail_ret",
            "mail_count",
            "pollplace_ed_tot",
            "precinct_tot",
            "prov_tot",
            "remov_novote",
            "remov_death",
            "remov_convic",
            "reg_updt",
            "reg_dup",
            "confnotc_tot",
            "regtot_dmv",
            "regtot_automatic",
            "regtot_inpers",
        )
    )
    # Twelve offices with 1,000 ballots or a little more in each of seven surveys, except:
    # office 1 gave 50,000 in 2012, office 2 gave 3 in 2014 and is marked as inconsistent,
    # and in 2016 three offices gave ten times as many, so the whole state did something else.
    # In 2018 office 8 got 4 mail ballots back and counted 300, so the 4 is wrong and not unusual.
    # In 2020 office 9 counted 9 of the 609 it got back, and office 10 has voters and no polling
    # places.
    # In 2020 offices 6 and 7 gave no mail voters, but office 6 has them under the question for
    # elections by mail.
    # Offices 1 to 3 are the only ones of their counties, where about 100 people die in a year. In
    # 2010, for which there is no count, office 1 removed 500 dead voters and office 2 removed 390.
    # In 2012 office 3 removed 5.
    # In 2012 every office gave six times as many polling places, so only the whole state stands out.
    # Five offices did the same with provisional ballots, too few to stand for the state, and seven with voters who didn't vote.
    # The state has twice the returned mail ballots of office 1 in 2014 and nearly the same in 2018.
    # In 2014 its count of office 3 is higher too, but there the voters by mail and in person make
    # up all ballots, so the state's file is off.
    # Every office removed 30 convicted voters, but office 12 gave 0 twice and office 11 in the last
    # survey. In 2016 two of the twelve offices gave 0, too many for a slip and too few for the state.
    # Office 4 had a tenth of its precincts and of its convicted voters in 2010. Only the precincts are steady enough to say so.
    # Half of the offices gave no changed forms in 2014, and none gave duplicate ones in 2010 and 2016.
    # In 2020 all gave 0 forms from the motor vehicle office, but as many automatic ones, and 0 forms in person.
    # In 2014 all gave 0 notices, which our tables read as no answer.
    # Half of the active voters vote. In 2008 office 12 gave its ballots as active voters, and office 11 its active voters as ballots. In 2018 every office did, as if voters could register at the polls.
    con.execute(f"""
        CREATE TABLE timeseries AS
        SELECT o || '-' || y AS eavs_row_id, y AS "Year", 'AL' AS "State_Abbr",
          'office ' || o AS "FIPSCode", 'Office ' || o AS "Jurisdiction_Name",
          CASE WHEN (o, y) = (1, 2012) THEN 50000
               WHEN (o, y) = (2, 2014) THEN 3
               WHEN (o, y) = (11, 2008) THEN 2022
               WHEN y = 2016 AND o IN (3, 4, 5) THEN 10000
               ELSE 1000 + o END AS turnout_tot,
          CASE WHEN o IN (6, 7) AND y = 2020 THEN 0 ELSE 500 + o END AS turnout_mail,
          CASE WHEN o = 6 AND y = 2020 THEN 800 END AS turnout_allmail,
          CASE WHEN (o, y) IN ((8, 2018), (9, 2018)) THEN 4
               WHEN (o, y) <> (7, 2020) THEN 600 + o END AS mail_ret,
          CASE (o, y) WHEN (8, 2018) THEN 300 WHEN (9, 2020) THEN 9 WHEN (3, 2014) THEN 503 END AS mail_count,
          1000000 AS regist_tot,
          CASE WHEN (o, y) IN ((1, 2012), (2, 2014)) OR y = 2016 THEN NULL WHEN (o, y) = (12, 2008) OR y = 2018 THEN 1000 + o ELSE 2 * (1000 + o) END::DOUBLE AS regist_actv, CASE WHEN (o, y) = (3, 2014) THEN 500 END AS turnout_ed,
          CASE WHEN o = 10 AND y = 2020 THEN 0 WHEN y = 2012 THEN 6 * (200 + o) ELSE 200 + o END AS pollplace_ed_tot,
          CASE (o, y) WHEN (4, 2010) THEN 4 WHEN (5, 2018) THEN 400 ELSE 40 END AS precinct_tot,
          CASE WHEN o <= 5 THEN CASE WHEN y = 2012 THEN 1200 ELSE 200 END END AS prov_tot,
          CASE WHEN o <= 7 THEN CASE WHEN y = 2012 THEN 1200 ELSE 200 END END AS remov_novote,
          CASE (o, y) WHEN (1, 2010) THEN 500 WHEN (2, 2010) THEN 390 WHEN (3, 2012) THEN 5 END AS remov_death,
          CASE WHEN (o, y) IN ((12, 2010), (12, 2014), (11, 2020), (1, 2016), (2, 2016)) THEN 0 WHEN (o, y) = (4, 2010) THEN 3 ELSE 30 END AS remov_convic,
          CASE WHEN y = 2014 AND o <= 6 THEN 0 ELSE 70 END AS reg_updt,
          CASE WHEN y IN (2010, 2016) THEN 0 ELSE 5000 END AS reg_dup,
          CASE WHEN y = 2020 THEN 0 ELSE 5000 END AS regtot_dmv, CASE WHEN y = 2020 THEN 5000 END AS regtot_automatic,
          CASE WHEN y = 2020 THEN 0 ELSE 5000 END AS regtot_inpers, CASE WHEN y = 2014 THEN 0 ELSE 5000 END AS confnotc_tot,
          {columns}
        FROM range(1, 13) a(o), range(2008, 2022, 2) b(y);
        CREATE TABLE timeseries_details AS SELECT * FROM timeseries;
        CREATE TABLE jurisdictions AS SELECT * REPLACE (nullif(confnotc_tot, 0) AS confnotc_tot), '01001' AS canonical_geo_id, regist_tot AS voters,
          CASE WHEN split_part("FIPSCode", ' ', 2) IN ('1', '2', '3') THEN "FIPSCode" ELSE 'shared' END AS county_fips_2020,
          county_fips_2020 AS county_fips_2022 FROM timeseries;
        CREATE TABLE county_deaths AS SELECT 'office ' || o AS county_fips, y AS "Year", 95 + (y - 2008) / 2 * 5 AS deaths
          FROM range(1, 4) a(o), (VALUES (2008), (2012)) b(y);
        CREATE TABLE state_mail_ballots AS SELECT *, NULL::DOUBLE AS state_admin_mail_sent,
          NULL::DOUBLE AS state_admin_mail_rejected, 'wa_sos' AS state_admin_mail_source
        FROM (VALUES (2014, 'office 1', 1202, NULL), (2018, 'office 1', 610, NULL), (2014, 'office 3', NULL, 900))
          AS s("Year", county_fips_2022, state_admin_mail_returned, state_admin_mail_accepted);
        CREATE TABLE survey_inconsistent_numbers AS
          SELECT '2-2014' AS eavs_row_id, 'turnout_tot' AS question, 'office' AS level,
            2014 AS "Year", '01001' AS place_id
          UNION ALL SELECT NULL, 'mail_ret', 'state', 2012, 'AL';
        -- Read one by one: a number that the rule finds too, one that it doesn't, and two totals
        -- of the state, of which one is marked as inconsistent.
        CREATE TABLE doubtful_numbers AS SELECT * FROM (VALUES
          ('7-2020', '2020', 'AL', 'turnout_mail', '0', 'Read.'),
          ('11-2010', '2010', 'AL', 'mail_ret', '611', 'Read too.'),
          (NULL, '2010', 'AL', 'mail_ret', '7000', 'A total.'),
          (NULL, '2012', 'AL', 'mail_ret', '7000', 'A marked total.')
        ) AS list(eavs_row_id, "Year", "State_Abbr", question, number, unusual)""")
    # A question that only the details hold is in no other table.
    for column in set(answers.SOURCES["timeseries_details"]["columns"]) - {
        *answers.SOURCES["timeseries"]["columns"]
    }:
        con.execute(f"ALTER TABLE timeseries DROP COLUMN {column}")
        con.execute(f"ALTER TABLE jurisdictions DROP COLUMN {column}")
    for table in (
        "usable_numbers",
        "lone_zeros",
        "rare_zeros",
        "far_numbers",
        "odd_numbers",
        "few_active_voters",
        "unusual_states",
    ):
        con.execute(f"CREATE TABLE {table} AS {duck_sql(table)}")
    listed = con.sql(f"""
        SELECT number_id, number, usual_number, other_surveys, reason, evidence
        FROM ({duck_sql("survey_unusual_numbers")}) ORDER BY 1""").fetchall()
    forms = [
        row
        for row in listed
        if row[0].endswith(("reg_updt", "reg_dup", "confnotc_tot", "_dmv", "_inpers"))
    ]
    listed = [row for row in listed if row not in forms]
    evidence = "The office's 6 other surveys with a usable number have 1,001."
    precincts = "The office's 6 other surveys with a usable number have 40."
    died = "voters off its list because they died. In the two years before, about"
    washington = "mail ballots that came back. Washington's own ballot reconciliation report has"
    bureau = "people died there, by the Census Bureau's estimates."

    def lone_zero(office: str, first: int, second: int, year: int) -> tuple:
        around = f"The office gave 0, but 30 in {first} and 30 in {second}. In its state, 1 of 12 offices gave 0 in {year}."
        reason = "zero_unlike_other_surveys"
        doubt = "The 0 can be a real count or stand for no answer."
        return (f"office|{office}|remov_convic", 0, None, None, reason, f"{around} {doubt}")

    assert listed == [
        (
            "office|1-2010|remov_death",
            500,
            None,
            None,
            "far_from_deaths",
            f"The office took 500 {died} 200 {bureau}",
        ),
        ("office|1-2012|turnout_tot", 50000, 1001, 6, "far_from_other_surveys", evidence),
        (
            "office|1-2014|mail_ret",
            601,
            None,
            None,
            "far_from_state_count",
            f"The office reported 601 {washington} 1,202 for the county.",
        ),
        (
            "office|11-2008|turnout_tot",
            2022,
            None,
            None,
            "active_voters_near_ballots",
            (
                "The office gave the same number, 2,022, for active voters and for ballots cast. "
                "In its 2 other elections for president it was 50. "
                "Its ballots differ more from those elections than its active voters."
            ),
        ),
        ("office|11-2010|mail_ret", 611, None, None, "checked_one_by_one", "Read too."),
        lone_zero("11-2020", 2016, 2018, 2020),
        (
            "office|12-2008|regist_actv",
            1012,
            None,
            None,
            "active_voters_near_ballots",
            (
                "The office gave the same number, 1,012, for active voters and for ballots cast. "
                "In its 2 other elections for president it was 50. "
                "Its active voters differ more from those elections than its ballots."
            ),
        ),
        lone_zero("12-2010", 2008, 2012, 2010),
        lone_zero("12-2014", 2012, 2016, 2014),
        (
            "office|3-2012|remov_death",
            5,
            None,
            None,
            "far_from_deaths",
            f"The office took 5 {died} 210 {bureau}",
        ),
        ("office|4-2010|precinct_tot", 4, 40, 6, "far_from_other_surveys", precincts),
        ("office|5-2018|precinct_tot", 400, 40, 6, "far_from_other_surveys", precincts),
        ("office|7-2020|turnout_mail", 0, 507, 6, "checked_one_by_one", "Read."),
        ("state|2010|AL|mail_ret", 7000, None, None, "checked_one_by_one", "A total."),
        (
            "state|2012|AL|pollplace_ed_tot",
            14868,
            None,
            None,
            "state_far_from_other_surveys",
            (
                "The state's offices together gave 14,868, which is 124 for every 100,000 registered voters. In its 6 other surveys "
                "with a usable number above 0 it was 19 to 21. A new law or a new way to count can explain that, and so can a mistake in the whole state."
            ),
        ),
        (
            "state|2012|AL|remov_novote",
            8400,
            None,
            None,
            "state_far_from_other_surveys",
            (
                "The offices with a usable number, which have 58 percent of the state's registered voters, together gave 8,400, "
                "which is 120 for every 100,000 of their registered voters. In its 6 other surveys "
                "with a usable number above 0 it was 20. A new law or a new way to count can explain that, and so can a mistake in the whole state."
            ),
        ),
    ]
    offices = {row[0].split("|")[1]: row[5] for row in forms if row[0].startswith("office")}
    assert len(offices) == 6
    assert offices["3-2014"] == (
        "The office gave 0, but 70 in 2012 and 70 in 2016. In its state, 6 of 12 offices gave 0 in 2014, "
        "0 of 12 in 2012 and 0 of 12 in 2016. The 0 can be a real count or stand for no answer."
    )
    states = [row for row in forms if row[0].startswith("state")]
    assert [row[0] for row in states] == [
        "state|2010|AL|reg_dup",
        "state|2016|AL|reg_dup",
        "state|2020|AL|regtot_inpers",
    ]
    assert states[1][5].startswith(
        "The state's offices together gave 0. In its 5 other surveys with a usable number above 0 it was 500 "
        "for every 100,000 registered voters, with 500 in 2014 and 500 in 2018."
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
        CREATE TABLE timeseries_sentinels (eavs_row_id VARCHAR, {numbers});
        INSERT INTO timeseries (eavs_row_id, "State_Abbr", "Year") VALUES ('office', 'IN', 2024);
        CREATE TABLE timeseries_missingness AS
          SELECT 'IN' AS "State_Abbr", 2024 AS "Year", variable, 1 AS total_jurisdictions, 0 AS reported,
                 0 AS not_available, 0 AS not_applicable, 0 AS valid_skip, 0 AS not_asked,
                 0 AS negative_anomaly, 1 AS blank
          FROM scorecard_questions;
        CREATE TABLE lost_answer_errors AS
          SELECT 2024 AS "Year", 'IN' AS "State_Abbr", 'office' AS eavs_row_id, unnest(['turnout_tot', 'precinct_tot']) AS variable""")
    assert "precinct_tot" not in questions
    for table, columns in {
        "jurisdiction": "n_not_asked, n_blank",
        "state": "not_asked, blank",
    }.items():
        counts = con.execute(
            f"SELECT {columns} FROM ({sql(f'transparency_scorecard_{table}')})"
        ).fetchone()
        assert counts == (1, len(questions) - 1), table


def test_mail_ballots_by_status_totals_state_mail_and_town_reports() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO election_day(y) AS CAST(y || '-11-05' AS DATE)")
    con.execute(
        "CREATE MACRO election_kind(e) AS CASE WHEN lower(coalesce(e, '')) LIKE '%primary%' THEN 2 ELSE 1 END"
    )
    add_functions(con, "unless", "share", "mail_defect", "reported")
    con.execute("""
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES
          ('23005', 'Cumberland County'), ('13121', 'Fulton County'), ('42101', 'Philadelphia County'),
          ('32031', 'Washoe County'), ('12086', 'Miami-Dade County'), ('06037', 'Los Angeles County')
        ) t(county_fips_2022, county_name);
        CREATE TABLE mail_elections AS SELECT * FROM (VALUES
          ('NV', '2024_general', '2024_general', DATE '2024-11-05', 2024),
          ('CA', '2024_november-general-2024', '2024_general', DATE '2024-11-05', 2024)
        ) t("State_Abbr", label, election_id, election_date, "Year");
        CREATE TABLE washoe_mail_ballots AS SELECT * FROM (VALUES
          ('2024_general', 'v1', '2024-11-10', 'mail_ballot_detail', 'Mail', false, 'Signature Cure Needed', 'CURE_NEEDED', 'Signature mismatch', DATE '2024-10-10', DATE '2024-11-04'),
          ('2024_general', 'v2', '2024-11-10', 'mail_ballot_detail', 'Mail', false, 'Contact County Clerk', 'CURE_NEEDED', 'Missing ID', DATE '2024-10-10', DATE '2024-11-04'),
          ('2024_general', 'v3', '2024-11-10', 'mail_ballot_detail', 'Mail', false, 'Rejected', 'UNCURED', 'Ballot received after deadline', DATE '2024-10-10', DATE '2024-11-09'),
          ('2024_general', 'v4', '2024-11-10', 'mail_ballot_detail', 'Mail', false, 'Accepted', 'CURED', NULL, DATE '2024-10-10', DATE '2024-11-02')
        ) t(election, voter_hmac, last_snapshot_date, report_type, voting_method, uocava_flag, ballot_status, cure_status, status_reason, ballot_mail_date, ballot_returned_date);
        CREATE TABLE maine_ballots_by_county AS SELECT * FROM (VALUES
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'ACT', '', 100.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'RNC', '', 5.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'REJ', 'SNR', 3.0)
        ) t("Year", county_fips_2022, municipality, rec_type, issued_type, req_type, ballot_type, ballot_status, rejection_reason, ballot_count);
        CREATE TABLE georgia_mail_ballots AS SELECT * FROM (VALUES
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'A', '', 50.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'R', 'SIGNATURE DOES NOT MATCH', 2.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', '', 'APPLICATION REJECTED', 4.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', '', 'CURE PENDING', 6.0),
          (2024, '13121', 'Fulton', 'IN PERSON', 'A', '', 500.0)
        ) t("Year", county_fips_2022, county_name, ballot_style, ballot_status, status_reason, voter_count);
        CREATE TABLE pa_mail_ballots_by_status AS SELECT * FROM (VALUES
          (2024, '42101', 'Philadelphia', 'APPR', 'VOTE RECORDED', '', 80.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'CANCELLED', 'UNDELIVERABLE', 4.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'CANCELLED', 'REPLACED BY VOTER', 3.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'CANCELLED', 'OTHER ADMIN CODE', 7.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'PENDING', '', 6.0)
        ) t("Year", county_fips_2022, county_name, application, status, reason, ballots);
        CREATE TABLE pennsylvania_mail_totals AS SELECT * FROM (VALUES
          (2024, '42101', 'Philadelphia', 'general', 'general', 100.0, 90.0, 80.0, 10.0),
          (2026, '42101', 'Philadelphia', 'primary', 'primary', 50.0, 40.0, 35.0, 5.0)
        ) t("Year", county_fips_2022, county_name, election_type, election, total_ballots, returned_ballots, recorded_ballots, cancelled_ballots);
        CREATE TABLE north_carolina_mail_ballots AS SELECT 2024 AS "Year", '2024-11-05' AS election_date,
          '37183' AS county_fips_2022, 'WAKE' AS county_name, 'domestic_mail' AS mail_channel,
          10.0 AS ballots_requested, 10.0 AS ballots_sent, 8.0 AS ballots_returned, 7.0 AS ballots_flagged_defect,
          1.0 AS ballots_cured, 0.0 AS ballots_substituted_in_person, 7.0 AS ballots_accepted,
          1.0 AS ballots_rejected_total, 1.0 AS ballots_undeliverable, 0.0 AS ballots_spoiled_or_cancelled,
          0.0 AS rej_postal_late, 1.0 AS rej_signature_mismatch, 0.0 AS rej_signature_missing,
          0.0 AS rej_envelope_objective, 0.0 AS rej_other_admin, 8 AS returned_with_dates,
          0.2 AS share_arrived_by_t7, 0.5 AS share_arrived_by_t3, 0.8 AS share_arrived_by_t1,
          1.0 AS share_arrived_by_t0, 0.0 AS share_arrived_post_eday, 4.0 AS median_send_to_return_days;
        CREATE TABLE eavs_geo_bridge AS SELECT '2024|FL|wrong' AS eavs_row_id, '12086' AS county_fips_2022;
        CREATE TABLE jurisdictions AS SELECT '2024|FL|wrong' AS eavs_row_id, 2024 AS "Year", 'FL' AS "State_Abbr",
          '9999900000' AS "FIPSCode", 'MIAMI-DADE COUNTY' AS "Jurisdiction_Name", '99999' AS county_fips_2022,
          100.0 AS mail_trans_tot, 80.0 AS mail_ret, 5.0 AS mail_cure_tot, 2.0 AS mail_cure_count,
          0.0 AS mail_inperprov, 75.0 AS mail_count, 5.0 AS mail_rej_tot, 2.0 AS mail_undel, 1.0 AS mail_spoil,
          17.0 AS mail_unret, 1.0 AS mail_rej_late, 0.0 AS mail_rej_postmark, 1.0 AS mail_rej_nomatchsign,
          1.0 AS mail_rej_novotersign, 1.0 AS mail_rej_nowitnsign, 0.0 AS mail_rej_unofenvel,
          0.0 AS mail_rej_missballot, 0.0 AS mail_rej_nosecrenvel, 0.0 AS mail_rej_multballot,
          0.0 AS mail_rej_unsealenvel, 0.0 AS mail_rej_noaddress, 0.0 AS mail_rej_noreqdoc, 0.0 AS mail_rej_noeosign,
          CAST(NULL AS VARCHAR) AS wrong_row, CAST(NULL AS VARCHAR) AS wrong_county;
        CREATE TABLE florida_mail_ballots AS SELECT * FROM (VALUES
          (2024, '50900', '11/05/2024', '12086', 'MIAMI-DADE', 'Voted Vote-by-Mail', 10.0),
          (2024, '50900', '11/05/2024', '12086', 'MIAMI-DADE', 'Provided', 5.0),
          (2024, '50899', '03/19/2024', '12086', 'MIAMI-DADE', 'Voted Vote-by-Mail', 3.0),
          (2024, '50899', '03/19/2024', '12086', 'MIAMI-DADE', 'Provided', 1.0),
          (2027, '50901', '01/26/2027', '12086', 'MIAMI-DADE', 'Voted Vote-by-Mail', 4.0),
          (2027, '50901', '01/26/2027', '12086', 'MIAMI-DADE', 'Provided', 2.0)
        ) t("Year", election_number, election_date, county_fips_2022, county_name, stat_type, grand_total);
        CREATE TABLE california_mail_ballots AS SELECT 2024 AS "Year", 'general' AS election, '06037' AS county_fips_2022,
          'Los Angeles' AS county_name, 100.0 AS vbm_issued, 80.0 AS vbm_returned, 76.0 AS vbm_accepted, 4.0 AS vbm_rejected,
          1.0 AS rej_not_received_on_time, 1.0 AS rej_non_matching_signature, 1.0 AS rej_no_voter_signature,
          1.0 AS rej_ballot_missing_from_envelope, 0.0 AS rej_multiple_ballots_in_envelope,
          0.0 AS rej_missing_or_incorrect_address, 0.0 AS rej_no_id_provided,
          0.0 AS rej_voter_already_voted, 0.0 AS rej_contact_county_other;
    """)
    con.execute(f"CREATE TABLE mail_ballots_by_status AS {answer_sql('mail_ballots_by_status')}")
    nv = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_cure_pending),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_returned)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'NV'
    """).fetchone()
    assert nv == (2.0, 4.0, 1.0, 4.0)
    me = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_returned),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_counted)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'ME'
    """).fetchone()
    assert me == (108.0, 8.0, 3.0, 100.0)
    pa = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_returned),
               sum(ballots) FILTER (WHERE is_spoiled),
               sum(ballots) FILTER (WHERE is_cancelled_other),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_flagged)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'PA'
    """).fetchone()
    assert pa == (80.0, 3.0, 7.0, None, None)
    ga = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_issued),
               sum(ballots) FILTER (WHERE is_cure_pending),
               sum(ballots) FILTER (WHERE is_rejected)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'GA'
    """).fetchone()
    assert ga == (52.0, 6.0, 2.0)

    # DuckDB uses \N backreferences in regexp_replace whereas DataFusion uses $N.
    mbt_sql = answer_sql("mail_ballot_totals").replace("'$3-$1-$2'", r"'\3-\1-\2'")
    con.execute(f"CREATE TABLE mail_ballot_totals AS {mbt_sql}")
    # FL 2024 uses eavs_geo_bridge FIPS 12086, suppresses same-date general snapshot 50900, and keeps distinct-date special 50899 as secondary.
    fl_rows = con.execute("""
        SELECT election_id, county_fips_2022, is_primary_cycle_row
        FROM mail_ballot_totals WHERE "State_Abbr" = 'FL' ORDER BY election_id
    """).fetchall()
    assert fl_rows == [
        ("2024_fl_daily_50899", "12086", False),
        ("2024_general", "12086", True),
        ("2027_fl_daily_50901", "12086", True),
    ]
    # PA 2024 comes from pa_sure (not duplicated by pa_dos); PA 2026 primary DOS has NULL rejected.
    pa_rows = con.execute("""
        SELECT election_id, source_dataset_id, rejected, flagged, late
        FROM mail_ballot_totals WHERE "State_Abbr" = 'PA' ORDER BY election_id
    """).fetchall()
    assert pa_rows == [
        ("2024_general", "pa_sure_mail_status_reasons_2024g", 0.0, 0.0, 0.0),
        ("2026_primary", "pa_dos_mail_summary_2026_primary", None, None, None),
    ]
    # CA VoteCal keeps rejected=4.0 while emitting flagged=NULL.
    assert con.execute(
        "SELECT flagged, rejected FROM mail_ballot_totals WHERE \"State_Abbr\" = 'CA'"
    ).fetchone() == (
        None,
        4.0,
    )
    con.execute(
        f"CREATE TABLE mail_lifecycle_funnel_7state AS {answer_sql('mail_lifecycle_funnel_7state')}"
    )
    assert con.execute(
        "SELECT count(*) FROM mail_lifecycle_funnel_7state WHERE NOT funnel_identity_ok"
    ).fetchone() == (0,)
    assert con.execute(
        'SELECT election_id FROM mail_lifecycle_funnel_7state WHERE "State_Abbr" = \'FL\' AND "Year" = 2024 ORDER BY election_id'
    ).fetchall() == [("2024_fl_daily_50899",), ("2024_general",)]

    # state_mail_ballots: NC pending/curable != rejected while received-after-deadline & not-cured are rejected;
    # ME RNC returned not rejected; GA sent skips rejected apps & in-person.
    con.execute("""
        CREATE TABLE nc_mail AS SELECT * FROM (VALUES
          (2024, '37183', 'MAIL', 'ACCEPTED', 50.0),
          (2024, '37183', 'MAIL', 'PENDING CURE', 4.0),
          (2024, '37183', 'MAIL', 'RETURNED AFTER DEADLINE', 2.0),
          (2024, '37183', 'MAIL', 'RECEIVED', 3.0),
          (2024, '37183', 'MAIL', 'RECEIVED AFTER DEADLINE', 5.0),
          (2024, '37183', 'MAIL', 'RETURNED - CURABLE', 6.0),
          (2024, '37183', 'MAIL', 'NOT CURED', 7.0)
        ) t("Year", county_fips_2022, request, status, ballots);
        CREATE TABLE pennsylvania_mail_requests AS SELECT 2024 AS "Year", '42101' AS county_fips_2022, 80.0 AS returned WHERE false;
        CREATE TABLE nv_mail AS SELECT 2024 AS "Year", '32031' AS county_fips_2022, 1.0 AS sent, 1.0 AS returned, 1.0 AS accepted, 0.0 AS rejected, 0.0 AS cured WHERE false;
        CREATE TABLE ut_mail AS SELECT 2024 AS "Year", '49035' AS county_fips_2022, 'gen' AS election, 1.0 AS accepted, 0.0 AS not_cured, 0.0 AS not_curable, 0.0 AS challenged WHERE false;
        CREATE TABLE or_mail AS SELECT 2024 AS "Year", '41005' AS county_fips_2022, 1.0 AS returned WHERE false;
        CREATE TABLE oh_mail AS SELECT 2024 AS "Year", '39049' AS county_fips_2022, true AS is_sent, true AS is_returned, 1.0 AS ballots WHERE false;
        CREATE TABLE wi_mail AS SELECT '2024-11-05' AS as_of_date, '55025' AS county_fips_2022, 1.0 AS sent, 1.0 AS returned WHERE false;
        CREATE TABLE wa_mail AS SELECT 2024 AS "Year", '53033' AS county_fips_2022, 'gen' AS election, 1.0 AS returned, 1.0 AS accepted, 0.0 AS rejected WHERE false;
        CREATE TABLE nj_mail AS SELECT 2024 AS "Year", '34003' AS county_fips_2022, 'gen' AS election, 1.0 AS accepted WHERE false;
    """)
    sm_sql = answer_sql("state_mail_ballots").replace(
        'FROM pennsylvania_mail_requests r LEFT ANTI JOIN pennsylvania_mail_totals p ON p."Year" = r."Year"',
        'FROM pennsylvania_mail_requests r WHERE NOT EXISTS (SELECT 1 FROM pennsylvania_mail_totals p WHERE p."Year" = r."Year")',
    )
    con.execute(f"CREATE TABLE state_mail_ballots AS {sm_sql}")
    sm = {
        r[0]: r[1:]
        for r in con.execute("""
            SELECT state_admin_mail_source, state_admin_mail_sent, state_admin_mail_returned,
                   state_admin_mail_accepted, state_admin_mail_rejected
            FROM state_mail_ballots
        """).fetchall()
    }
    assert sm["nc_absentee"] == (77.0, 77.0, 50.0, 14.0)
    assert sm["me_absentee"] == (108.0, 108.0, 100.0, 3.0)
    assert sm["ga_absentee"] == (52.0, None, 50.0, 2.0)

    # town_reports: ME RNC not rejected; MA 2020 uses direct mail_ballots_rejected.
    con.execute("""
        CREATE TABLE ma_registration AS SELECT 2020 AS "Year", 'municipality' AS geo_level, 'Boston' AS jurisdiction_name, 100.0 AS registered_voters WHERE false;
        CREATE TABLE ma_turnout AS SELECT 2020 AS "Year", 'Boston' AS town_name, 100.0 AS ballots_cast, 90.0 AS mail_ballots_mailed, 80.0 AS mail_ballots_returned, 60.0 AS mail_ballots_accepted, 60.0 AS mail_ballots_cast, 3.0 AS mail_ballots_rejected;
        CREATE TABLE wi_list_maintenance AS SELECT 2023 AS "Year", '55025' AS county_fips_2022, 'Madison' AS municipality, 1.0 AS total_deactivated, 1.0 AS no_response WHERE false;
        CREATE TABLE rhode_island_audits AS SELECT 2024 AS "Year", 'Providence' AS municipality, 1.0 AS ballots_in_batch, false AS is_sum WHERE false;
        CREATE TABLE mohr_general_finance AS SELECT 2024 AS "Year", 'WI' AS "State_Abbr", '55025' AS county_fips_2022, '1' AS jurisdiction_fips_10, NULL AS ct_town_fips, 'M' AS jurisdiction_name, 'CITY' AS jurisdiction_type, 1.0 AS total_expenditure WHERE false;
        CREATE TABLE local_grants AS SELECT 2024 AS "Year", 'WI' AS "State_Abbr", '55025' AS county_fips_2022, 'City' AS recipient_name, 'M' AS town_name, 1.0 AS total_grant_usd WHERE false;
        CREATE TABLE medsl_2024_precincts AS SELECT 'WI' AS "State_Abbr", '55025' AS county_fips_2022, '1' AS jurisdiction_fips, 'M' AS jurisdiction_name, 'P1' AS precinct, 'US PRESIDENT' AS office, 'GEN' AS stage, 'DEMOCRAT' AS party_simplified, 1.0 AS votes, false AS is_mode_total_duplicate, false AS special, false AS is_residual_or_non_candidate WHERE false;
        CREATE TABLE general_government_spending AS SELECT 2024 AS "Year", 'WI' AS "State_Abbr", '55025' AS county_fips_2022, '1' AS place_id, 'M' AS place_name, 'city' AS place_type, 1.0 AS spending WHERE false;
        CREATE TABLE listed_polling_places AS SELECT 2024 AS "Year", 'WI' AS "State_Abbr", 'A | B' AS jurisdiction_name, 1.0 AS distinct_site_count, 1.0 AS distinct_precinct_count WHERE false;
        CREATE TABLE nyt_precincts_2024 AS SELECT 'WI' AS "State_Abbr", '55025' AS county_fips_2022, 'P1' AS precinct, 1.0 AS votes, 1.0 AS votes_dem, 0.0 AS votes_rep WHERE false;
    """)
    con.execute("CREATE MACRO town_code(x) AS x")
    con.execute("CREATE MACRO town_key(x) AS upper(x)")
    con.execute("CREATE MACRO town_kind(x) AS upper(x)")
    con.execute(
        "CREATE MACRO regexp_match(text, pattern, flags) AS list_value(regexp_extract(text, pattern, 1, flags))"
    )
    con.execute("CREATE MACRO named_struct(k1, v1, k2, v2) AS {'measure': v1, 'value': v2}")
    tr_sql = answer_sql("town_reports").replace("make_array(", "list_value(")
    tr_rows = dict(
        con.execute(f"""
            SELECT measure, sum(value) FROM ({tr_sql})
            WHERE measure IN ('ma_sec_mail_ballots_rejected', 'me_absentee_ballots_rejected')
            GROUP BY 1
        """).fetchall()
    )
    assert tr_rows == {
        "ma_sec_mail_ballots_rejected": 3.0,
        "me_absentee_ballots_rejected": 3.0,
    }


def test_voter_roll_churn_two_sided_k11_and_complementary_suppression() -> None:
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE voter_removal_scores AS SELECT * FROM (VALUES
          (2026, '37001', 0.1, 0.05, 0.09, 1.0, 0.01, false, 'sentinel_roll_panel', 'active_eric', 365.0),
          (2026, '37003', 0.1, 0.05, 0.09, 1.0, 0.01, false, 'sentinel_roll_panel', 'active_eric', 365.0),
          (2026, '37005', 0.1, 0.05, 0.09, 1.0, 0.01, false, 'sentinel_roll_panel', 'active_eric', 365.0),
          (2026, '37007', NULL, 0.05, 0.09, 1.0, 0.01, false, 'sentinel_roll_panel', 'active_eric', 365.0),
          (2026, '37009', 0.1, 0.05, 0.09, 1.0, 0.01, false, 'sentinel_roll_panel', 'active_eric', 365.0),
          (2026, '37011', 0.1, 0.05, 0.09, 1.0, 0.01, false, 'sentinel_roll_panel', 'active_eric', 365.0),
          (2026, '37013', NULL, 0.05, 0.09, 1.0, 0.01, false, 'sentinel_roll_panel', 'active_eric', 365.0)
        ) t("Year", county_fips_2022, removal_rate, expected_rate, modeled_rate, unusual_score, reason_mix_score, is_unusual, source, eric_status, days);
        CREATE TABLE voter_list_changes AS SELECT * FROM (VALUES
          -- 37001: (50, 0) WHITE and (50, 11) BLACK -> kept, gap = +22.0 pp (ALL=11/110=0.10 passes two-sided k>=11)
          ('37001', '2025-01-01', '2026-01-01', 'ALL', 'active_to_active', 99.0, 0.9, false, 'NC'),
          ('37001', '2025-01-01', '2026-01-01', 'ALL', 'active_to_removed', 11.0, 0.1, false, 'NC'),
          ('37001', '2025-01-01', '2026-01-01', 'WHITE', 'active_to_active', 50.0, 1.0, false, 'NC'),
          ('37001', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_active', 39.0, 0.78, false, 'NC'),
          ('37001', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_removed', 11.0, 0.22, false, 'NC'),
          -- 37003: (4, 0) WHITE -> suppressed (voters < 11)
          ('37003', '2025-01-01', '2026-01-01', 'ALL', 'active_to_active', 99.0, 0.9, false, 'NC'),
          ('37003', '2025-01-01', '2026-01-01', 'ALL', 'active_to_removed', 11.0, 0.1, false, 'NC'),
          ('37003', '2025-01-01', '2026-01-01', 'WHITE', 'active_to_active', 4.0, 1.0, false, 'NC'),
          ('37003', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_active', 39.0, 0.78, false, 'NC'),
          ('37003', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_removed', 11.0, 0.22, false, 'NC'),
          -- 37005: (50, 5) BLACK -> suppressed (0 < removed < 11)
          ('37005', '2025-01-01', '2026-01-01', 'ALL', 'active_to_active', 99.0, 0.9, false, 'NC'),
          ('37005', '2025-01-01', '2026-01-01', 'ALL', 'active_to_removed', 11.0, 0.1, false, 'NC'),
          ('37005', '2025-01-01', '2026-01-01', 'WHITE', 'active_to_active', 50.0, 1.0, false, 'NC'),
          ('37005', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_active', 45.0, 0.9, false, 'NC'),
          ('37005', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_removed', 5.0, 0.1, false, 'NC'),
          -- 37007: numerator parity on race='ALL' (active_to_removed + inactive_to_dropped_from_file = 12/100)
          ('37007', '2025-01-01', '2026-01-01', 'ALL', 'active_to_active', 88.0, 0.88, false, 'NC'),
          ('37007', '2025-01-01', '2026-01-01', 'ALL', 'active_to_removed', 6.0, 0.06, false, 'NC'),
          ('37007', '2025-01-01', '2026-01-01', 'ALL', 'inactive_to_dropped_from_file', 6.0, 0.06, false, 'NC'),
          -- 37009: complementary suppression when 1 race (HISPANIC 50,5) is masked alongside removal_rate
          ('37009', '2025-01-01', '2026-01-01', 'ALL', 'active_to_active', 99.0, 0.9, false, 'NC'),
          ('37009', '2025-01-01', '2026-01-01', 'ALL', 'active_to_removed', 11.0, 0.1, false, 'NC'),
          ('37009', '2025-01-01', '2026-01-01', 'WHITE', 'active_to_active', 50.0, 1.0, false, 'NC'),
          ('37009', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_active', 39.0, 0.78, false, 'NC'),
          ('37009', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_removed', 11.0, 0.22, false, 'NC'),
          ('37009', '2025-01-01', '2026-01-01', 'HISPANIC', 'active_to_active', 45.0, 0.9, false, 'NC'),
          ('37009', '2025-01-01', '2026-01-01', 'HISPANIC', 'active_to_removed', 5.0, 0.1, false, 'NC'),
          -- 37011: (15, 12) BLACK -> upper-tail complement (3 retained < 11) suppressed
          ('37011', '2025-01-01', '2026-01-01', 'ALL', 'active_to_active', 99.0, 0.9, false, 'NC'),
          ('37011', '2025-01-01', '2026-01-01', 'ALL', 'active_to_removed', 11.0, 0.1, false, 'NC'),
          ('37011', '2025-01-01', '2026-01-01', 'WHITE', 'active_to_active', 50.0, 1.0, false, 'NC'),
          ('37011', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_active', 3.0, 0.2, false, 'NC'),
          ('37011', '2025-01-01', '2026-01-01', 'BLACK', 'active_to_removed', 12.0, 0.8, false, 'NC'),
          -- 37013: (15, 12) ALL -> panel.churn_rate upper-tail complement suppressed
          ('37013', '2025-01-01', '2026-01-01', 'ALL', 'active_to_active', 3.0, 0.2, false, 'NC'),
          ('37013', '2025-01-01', '2026-01-01', 'ALL', 'active_to_removed', 12.0, 0.8, false, 'NC')
        ) t(county_fips_2022, first_date, last_date, race, change, voters, share, is_hidden, license);
    """)
    con.execute(f"CREATE TABLE churn AS {answer_sql('voter_roll_churn')}")
    rows = {
        r[0]: r[1:]
        for r in con.execute("""
            SELECT county_fips_2022, voter_churn_rate, sentinel_black_vs_white_removal_gap_pp,
                   sentinel_hisp_vs_white_removal_gap_pp, sentinel_race_disparity_source
            FROM churn
        """).fetchall()
    }
    assert rows["37001"] == (0.1, pytest.approx(22.0), None, "self_reported")
    assert rows["37003"] == (0.1, None, None, None)
    assert rows["37005"] == (0.1, None, None, None)
    assert rows["37007"][0] == pytest.approx(0.12)
    assert rows["37009"] == (0.1, None, None, None)
    assert rows["37011"] == (0.1, None, None, None)
    assert rows["37013"] == (None, None, None, None)


def test_state_totals_applies_state_total_set_overrides() -> None:
    con = answer_tables([{"place": "18001", "turnout_tot": 100, "regist_tot": 3000000}])
    con.execute('UPDATE timeseries SET "Year" = 2018, "State_Abbr" = \'IN\'')
    con.execute(
        "INSERT INTO corrections VALUES (2018, 'IN', NULL, NULL, 'IN', 'state_total', 'size', 'set', 'turnout_tot', 2308258)"
    )
    con.execute(
        "INSERT INTO state_rates VALUES (2018, 'IN', 5000000, 0.5, 0.5, 1.0, 0.5, 1.0, 0.5)"
    )
    for name in ("jurisdictions", "state_rows", "state_totals"):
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
        "INSERT INTO corrections VALUES (2018, 'IN', NULL, '18001', '18001', 'row', 'size', 'blank', 'turnout_tot', NULL)"
    )
    for name in ("jurisdictions", "state_rows", "state_totals"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {answer_sql(name)}")
    assert con.execute(
        "SELECT turnout_tot, round(turnout_rate, 6), is_turnout_all_zero FROM state_totals"
    ).fetchone() == (2308258.0, round(2308258.0 / 3000000.0, 6), False)


def test_a_wrong_number_empties_its_county_but_not_its_states_total() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO code(x) AS lower(trim(x))")
    add_functions(con, "unless", "share", "few_answered", "total_of")
    kinds = {"number": "DOUBLE", "year": "INTEGER"}
    columns = answers.SOURCES["timeseries"]["columns"].items()
    con.execute(f"""
        CREATE TABLE timeseries ({", ".join(f'"{c}" {kinds.get(k, "VARCHAR")}' for c, k in columns)});
        CREATE TABLE eavs_geo_bridge (eavs_row_id VARCHAR, canonical_geo_id VARCHAR, geo_resolution VARCHAR,
          regist_tot_jump_flag BOOLEAN, county_fips_2020 VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN);
        CREATE TABLE corrections ("Year" INTEGER, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, level VARCHAR, cause VARCHAR,
          action VARCHAR, columns VARCHAR, correct_value DOUBLE);
        CREATE TABLE state_rates ("Year" INTEGER, "State_Abbr" VARCHAR, cvap_est DOUBLE,
          registration_rate DOUBLE, turnout_rate DOUBLE, turnout_rate_coverage_share DOUBLE,
          turnout_rate_cvap DOUBLE, turnout_rate_cvap_coverage_share DOUBLE, active_registration_rate DOUBLE);
        CREATE TABLE office_errors ("Year" INTEGER, "State_Abbr" VARCHAR, fips_10_digit VARCHAR,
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
        INSERT INTO corrections VALUES
          (2006, 'IL', '1711300000', 'MCLEAN COUNTY', '17113', 'row', 'size', 'blank', 'turnout_tot', NULL),
          (2016, 'UT', '4900900000', 'DAGGETT COUNTY', '49009', 'row', 'size', 'blank', 'turnout_tot', NULL),
          (2024, 'VT', '5000724175', 'ESSEX TOWN', '5000724175', 'row', 'rows', 'blank', 'turnout_tot', NULL),
          (2008, 'IL', NULL, NULL, '17031', 'county_total', 'size', 'blank', 'turnout_tot', NULL),
          (2012, 'VA', NULL, 'BEDFORD CITY', '51515', 'row', 'size', 'blank', 'regist_tot', NULL);
    """)
    for name in ("jurisdictions", "county_rows", "state_rows", "state_totals"):
        con.execute(f"CREATE TABLE {name} AS {answer_sql(name)}")
    cr = {
        r[0]: (r[1], r[2])
        for r in con.execute(
            "SELECT eavs_row_id, regist_tot, turnout_tot FROM county_rows"
        ).fetchall()
    }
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
    assert st["UT", 2016] == (7900.0, False)
    assert st["VT", 2024] == (5500.0, False)
    assert st["IL", 2006] == (18531.0, False)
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
          eavs_row_id VARCHAR, "Year" INTEGER, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, county_fips_2022 VARCHAR, county_fips_2020 VARCHAR,
          geo_resolution VARCHAR, regist_tot_jump_flag BOOLEAN, voters DOUBLE,
          workers_are_minimum BOOLEAN, wrong_row VARCHAR, wrong_county VARCHAR,
          {", ".join(f'"{c}" DOUBLE' for c in num_cols)}
        );
        CREATE TABLE office_errors ("Year" INTEGER, "State_Abbr" VARCHAR, fips_10_digit VARCHAR,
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
    con = duckdb.connect()
    add_functions(con, "county_completeness")
    con.execute(
        "CREATE MACRO regexp_match(text, pattern) AS list_value(regexp_extract(text, pattern, 1), regexp_extract(text, pattern, 2))"
    )
    con.execute("""
        CREATE TABLE county_totals AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", '09120' AS county_fips_2022,
          0.0::DOUBLE AS dropped_muni_voter_share, 0.08::DOUBLE AS excluded_share, []::VARCHAR[] AS partly;
        CREATE TABLE voters_by_race AS SELECT 2024 AS "Year", '09120' AS county_fips_2022, NULL::DOUBLE AS svra_black_share;
        CREATE TABLE cdc_svi AS SELECT '09120' AS county_fips_2022, 0.5::DOUBLE AS rpl_themes, 0.5::DOUBLE AS rpl_theme1, 0.5::DOUBLE AS rpl_theme3, 10.0::DOUBLE AS ep_disabl, 5.0::DOUBLE AS ep_limeng, 5.0::DOUBLE AS ep_noint, 2022 AS svi_year;
        CREATE TABLE acs_b18101 AS SELECT '09120' AS county_fips_2022, 0.1::DOUBLE AS adult_disability_rate, 0.2::DOUBLE AS senior_65plus_disability_rate;
        CREATE TABLE census_s1810 AS SELECT '09120' AS county_fips_2022, 0.05::DOUBLE AS ambulatory_difficulty_18plus_share, 0.02::DOUBLE AS vision_difficulty_18plus_share;
        CREATE TABLE census_mobility_bb AS SELECT '09120' AS county_fips_2022, 0.1::DOUBLE AS mobility_rate_1yr, 0.9::DOUBLE AS broadband_any_share, 0.1::DOUBLE AS no_internet_share, 0.05::DOUBLE AS adult_18plus_lep_share;
        CREATE TABLE cps_disability_state AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 0.6::DOUBLE AS raked_turnout_rate, 0.55::DOUBLE AS raked_disability_turnout_rate, 0.62::DOUBLE AS raked_nondisability_turnout_rate, -0.07::DOUBLE AS raked_disability_turnout_gap;
        CREATE TABLE tribal_aiannh AS SELECT '09120' AS county_fips_2022, false AS has_aiannh_overlap, 0.0::DOUBLE AS aiannh_land_area_share, 0.0::DOUBLE AS aian_cvap_share, 0.0::DOUBLE AS aiannh_tract_cvap_share, 1000 AS total_cvap_est;
        CREATE TABLE pdb_county AS SELECT '09120' AS county_fips_2022, 20.0::DOUBLE AS low_response_score_pop_wtd, 70.0::DOUBLE AS self_response_rate_cen_2020, 10.0::DOUBLE AS pct_rural_pop_cen_2020, 80000.0::DOUBLE AS med_hhd_inc_acs_20_24;
        CREATE TABLE county_unemployment AS SELECT 2024 AS "Year", '09120' AS county_fips_2022, 4.0::DOUBLE AS bls_unemployment_rate;
        CREATE TABLE umich_vra AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 0 AS vra_case_count, 0 AS vra_plaintiff_success_count, 0 AS vra_violation_found_count;
        CREATE TABLE landmark_voting_citations AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 'd1' AS decision_id, true AS is_published WHERE false;
        CREATE TABLE texas_spanish_surnames AS SELECT 2024 AS "Year", '09120' AS county_fips_2022, NULL::DOUBLE AS tx_ssvr_share;
        CREATE TABLE census_poverty AS SELECT '09120' AS county_fips_2022, 0.12::DOUBLE AS school_age_poverty_share;
        CREATE TABLE urban_education_county AS SELECT '09120' AS county_fips_2022, 5 AS n_leas, 20.0::DOUBLE AS number_of_schools, 10000.0::DOUBLE AS ccd_total_enrollment, 0.1::DOUBLE AS enr_locale_rural_share, 0.5::DOUBLE AS enr_locale_city_share, 2023 AS year;
        CREATE TABLE felony_disenfranchisement AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", 0.0::DOUBLE AS black, 0.0::DOUBLE AS black_pct, 0.0::DOUBLE AS latino, 0.0::DOUBLE AS latino_pct;
        CREATE TABLE county_language_help AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", '09120' AS county_fips_2022, false AS vra_sec203_covered;
        CREATE TABLE county_eligible_voters AS SELECT 2024 AS "Year", 'CT' AS "State_Abbr", '09120' AS county_fips_2022, 1000.0::DOUBLE AS county_cvap_5yr_est, '2020-2024' AS county_cvap_5yr_vintage;
    """)
    m7_sql = mart7.replace("make_array(", "list_value(")
    row = con.execute(f"""
        SELECT is_partial_county_reporting, excluded_errata_voter_share,
               cps_raked_turnout_rate, urban_ed_saipe_child_poverty_rate
        FROM ({m7_sql})
    """).fetchone()
    assert row == (True, 0.08, 0.6, 0.12)


def test_medsl_2024_contract_dedups_and_quarantines_la() -> None:
    contract = json.loads(
        (answers.ROOT / "sources" / "medsl_2024_official_precinct.json").read_text()
    )
    where = contract["schema"][0]["customProperties"][0]["value"]["where"]
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO yes(x) AS coalesce(x, false)")
    con.execute("CREATE MACRO number(x) AS CAST(x AS DOUBLE)")
    con.execute("CREATE MACRO whole(x) AS CAST(x AS BIGINT)")
    con.execute("""
        CREATE TABLE raw AS SELECT * FROM (VALUES
          ('NJ', '34003', 'Allendale', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 2008),
          ('NJ', '34003', 'Allendale 1', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'ELECTION DAY', 350),
          ('NJ', '34015', 'COUNTY TOTAL', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 78708),
          ('NJ', '34015', 'Deptford Twp', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 8659),
          ('OR', '41005', '131', 'US PRESIDENT', 'GEN', false, 'CAST VOTES', 'TOTAL', 5911),
          ('OR', '41005', '131', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 3750),
          ('IN', '18141', '130202', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 591),
          ('IN', '18141', 'SOUTH BEND 130202', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 591),
          ('IN', '18063', '1229-Washington 29', 'US PRESIDENT', 'GEN', false, 'CHASE OLIVER', 'ABSENTEE', 55),
          ('IN', '18063', '1229-Washington 29', 'US PRESIDENT', 'GEN', false, 'CHASE OLIVER', 'ABSENTEE', 2),
          ('IN', '18063', '1229-Washington 29', 'US PRESIDENT', 'GEN', false, 'CHASE OLIVER', NULL, 4),
          ('NJ', '34003', 'Allendale 2', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', NULL, 20),
          ('AK', NULL, '01-001', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 100),
          ('MO', NULL, 'KC Ward 1', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 200),
          ('GA', NULL, '130202', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 50),
          ('RI', NULL, 'Statewide', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 30),
          ('LA', '22051', '00 001', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 99)
        ) t(state_po, county_fips, precinct, office, stage, special, candidate, mode, votes);
    """)
    kept = con.execute(
        f"SELECT state_po, county_fips, precinct, candidate, votes, (raw.state_po = 'LA') FROM raw WHERE {where} ORDER BY 1, 2 NULLS LAST, 3, 4 NULLS LAST, 5"
    ).fetchall()
    assert kept == [
        ("AK", None, "01-001", "KAMALA D HARRIS", 100, False),
        ("GA", None, "130202", "KAMALA D HARRIS", 50, False),
        ("IN", "18063", "1229-Washington 29", "CHASE OLIVER", 2, False),
        ("IN", "18063", "1229-Washington 29", "CHASE OLIVER", 4, False),
        ("IN", "18141", "SOUTH BEND 130202", "KAMALA D HARRIS", 591, False),
        ("LA", "22051", "00 001", "KAMALA D HARRIS", 99, True),
        ("MO", None, "KC Ward 1", "KAMALA D HARRIS", 200, False),
        ("NJ", "34003", "Allendale 1", "KAMALA D HARRIS", 350, False),
        ("NJ", "34003", "Allendale 2", "KAMALA D HARRIS", 20, False),
        ("NJ", "34015", "Deptford Twp", "KAMALA D HARRIS", 8659, False),
        ("OR", "41005", "131", "KAMALA D HARRIS", 3750, False),
        ("RI", None, "Statewide", "KAMALA D HARRIS", 30, False),
    ]


def test_unlinked_errata_do_not_claim_corrections_csv() -> None:
    import csv

    corr_ids = {
        r["erratum_id"]
        for r in csv.DictReader((answers.ROOT / "answers" / "assets" / "corrections.csv").open())
    }
    errata = list(
        csv.DictReader((answers.ROOT / "answers" / "assets" / "upstream_errata.csv").open())
    )
    bad = [
        r["erratum_id"]
        for r in errata
        if r["erratum_id"] not in corr_ids
        and (
            "answers/assets/corrections.csv" in r["pipeline_handling"]
            or "corrections.csv) leave out" in r["pipeline_handling"]
        )
    ]
    assert bad == []


def test_nv_ballots_vote_for_guard_and_split_cities_tie_breaker() -> None:
    nv_contract = json.loads((answers.ROOT / "sources" / "nv_ballots_by_county.json").read_text())
    where = nv_contract["schema"][0]["customProperties"][0]["value"]["where"]
    con = duckdb.connect()
    con.execute("CREATE MACRO whole(x) AS TRY_CAST(x AS BIGINT)")
    con.execute(
        "CREATE MACRO regexp_match(text, pattern) AS list_value(regexp_extract(text, pattern, 1))"
    )
    con.execute("""
        CREATE TABLE raw AS SELECT * FROM (VALUES
          ('President (Vote For=1)', '1'),
          ('Header Row No Vote For', '1'),
          ('Invalid (Vote For=0)', '0')
        ) t(contest, marks);
    """)
    assert con.execute(f"SELECT contest FROM raw WHERE {where}").fetchall() == [
        ("President (Vote For=1)",)
    ]

    con.execute("""
        CREATE TABLE city_counties AS SELECT * FROM (VALUES
          ('55001', '55025', 'Equal City (pt.)', 100),
          ('55001', '55001', 'Equal City (pt.)', 100)
        ) t(city_fips, county_fips_2022, city_name, people);
        CREATE TABLE survey_place_codes AS SELECT 'WI_55001' AS place_id, CAST(NULL AS VARCHAR) AS county_fips_2022;
    """)
    sql = (answers.ROOT / "sources" / "split_cities.sql").read_text()
    assert con.execute(f"SELECT county_fips_2022 FROM ({sql}) WHERE is_main").fetchall() == [
        ("55001",)
    ]


def test_a_cost_per_ballot_is_empty_where_the_study_took_a_wrong_number_of_ballots() -> None:
    con = answer_tables(
        [
            {"place": place, "regist_tot": 1000, "turnout_tot": 400}
            for place in ("01001", "01003", "01005", "01007")
        ]
    )
    con.execute("""INSERT INTO corrections ("Year", "State_Abbr", "Jurisdiction_Name", canonical_geo_id,
        level, action, columns, correct_value) VALUES
      (2022, 'AL', '01003', '01003', 'row', 'set', 'turnout_tot', 700),
      (2022, 'AL', '01005', '01005', 'row', 'blank', 'turnout_tot', NULL)""")
    con.execute(f"CREATE OR REPLACE TABLE jurisdictions AS {answer_sql('jurisdictions')}")
    con.execute("""
      CREATE TABLE county_totals AS SELECT "Year", "State_Abbr", county_fips_2022, regist_tot AS eavs_regist_tot,
        unless(regexp_like('turnout_tot', wrong_county), turnout_tot) AS eavs_turnout_tot FROM jurisdictions;
      CREATE TABLE county_errors AS SELECT "Year", "State_Abbr", county_fips_2022, false AS turnout_error FROM jurisdictions;
      CREATE TABLE state_errors AS SELECT DISTINCT "Year", "State_Abbr", false AS turnout_error FROM jurisdictions;
      CREATE TABLE mohr_mit_opcap ("Year" INTEGER, county_fips_2022 VARCHAR, operating_total DOUBLE, capital_total DOUBLE);
      -- The study covers a quarter of the last county.
      CREATE TABLE mohr_general_finance AS SELECT 2022 AS "Year", place AS county_fips_2022, 8000.0 AS total_expenditure,
        ballots AS ballots_cast, voters AS registered_voters, NULL AS cost_per_ballot, NULL AS cost_per_registered_voter
      FROM (VALUES ('01001', 400, 1000), ('01003', 410, 1000), ('01005', 400, 1000), ('01007', 100, 250)) s(place, ballots, voters)""")
    # A second office of a county, whose number is right. The study has the wrong one of the first office.
    first_row = con.execute(
        "SELECT eavs_row_id FROM jurisdictions WHERE \"Year\" = 2022 AND county_fips_2022 = '01005' ORDER BY eavs_row_id LIMIT 1"
    ).fetchone()
    assert first_row is not None
    first_id = first_row[0]
    for table in ("jurisdictions", "timeseries"):
        con.execute(
            f"INSERT INTO {table} BY NAME SELECT * REPLACE ('second' AS eavs_row_id, 90 AS turnout_tot) FROM {table} WHERE eavs_row_id = ?",
            [first_id],
        )
    con.execute("UPDATE jurisdictions SET wrong_county = NULL WHERE eavs_row_id = 'second'")
    costs = con.sql(f"""SELECT county_fips_2022, mohr_is_partial_county, mohr_cost_per_ballot, mohr_cost_per_registered_voter
      FROM ({answer_sql("election_costs_study")}) ORDER BY 1""")
    assert costs.fetchall() == [
        ("01001", False, 20, 8),
        ("01003", False, None, 8),
        ("01005", False, None, 8),
        ("01007", True, None, None),
    ]


def test_the_reasons_for_notices_have_no_sum_where_one_of_them_is_wrong() -> None:
    con = answer_tables([{"place": "01001", "regist_tot": 1000, "turnout_tot": 400}])
    con.execute("""CREATE TABLE notice_reason_shares AS SELECT 2022 AS "Year", 'AL' AS "State_Abbr", reason_key,
        CAST(share AS DOUBLE) AS share_of_notices, true AS meets_coverage_threshold
      FROM (VALUES ('confrsn_novote', 0.5), ('confrsn_death', 0.25), ('confrsn_moved', NULL)) r(reason_key, share)""")
    reasons = answer_sql("notice_reasons").replace("first_value(", "first(")  # DuckDB's spelling
    assert con.execute(reasons).fetchall() == [(2022, "AL", 0.75, "confrsn_novote", 0.5)]
    con.execute("""INSERT INTO corrections ("Year", "State_Abbr", canonical_geo_id, level, action, columns)
      VALUES (2022, 'AL', 'AL', 'state_total', 'blank', 'confrsn_moved;confnotc_unret')""")
    con.execute(f"CREATE OR REPLACE TABLE jurisdictions AS {answer_sql('jurisdictions')}")
    assert con.execute(reasons).fetchall() == [(2022, "AL", None, "confrsn_novote", 0.5)]


def test_a_state_says_that_one_of_its_overseas_numbers_is_left_out() -> None:
    con = answer_tables([{"place": "01001", "regist_tot": 1000, "trans_tot": 30, "rej_tot": 2}])
    wrong = "SELECT is_overseas_wrong FROM state_totals"
    assert con.execute(wrong).fetchall() == [(False,)]
    con.execute("""INSERT INTO corrections ("Year", "State_Abbr", canonical_geo_id, level, action, columns)
      VALUES (2022, 'AL', 'AL', 'state_total', 'blank', 'mail_trans_tot;rej_tot')""")
    for name in ("jurisdictions", "state_rows", "state_totals"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {answer_sql(name)}")
    assert con.execute(wrong).fetchall() == [(True,)]


PROVISIONAL_OUTCOMES = ("prov_countfull", "prov_countpart", "prov_rej", "prov_oth")


def district_tables(order: str = "ASC") -> duckdb.DuckDBPyConnection:
    """What `district_rates` reads: 89 counties of Alabama that all cross a district line, and no towns."""
    questions = ("mail_ret", "mail_rej_tot", "prov_tot", *PROVISIONAL_OUTCOMES, "remov_tot")
    columns = ", ".join(
        f"{c} DOUBLE" for c in answers.SOURCES["timeseries"]["columns"] if c.endswith("_tot")
    )
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    add_functions(con, "unless", "steady", "code", "few_answered", "provisional_outcomes")
    con.execute(f"""
        CREATE TABLE counties AS SELECT 2024 AS "Year", 'AL' AS "State_Abbr", lpad(c::VARCHAR, 5, '0') AS county_fips_2022, c / 97 AS share,
            1000.0 + 7 * c AS eavs_regist_tot, 500.0 + 3 * c AS eavs_turnout_tot, 0.0 AS excluded_share, {", ".join(f"NULL AS eavs_{q}" for q in questions)}
          FROM range(1, 90) AS list (c) ORDER BY c {order};
        CREATE TABLE county_totals AS FROM counties;
        CREATE TABLE county_districts AS SELECT 119 AS congress, '0101' AS cd_geoid, 'AL' AS "State_Abbr", county_fips_2022 AS county,
          'block_vap_2020' AS weight_basis, share, 100.0 AS weight, true AS is_split, false AS is_whole_state FROM counties;
        CREATE TABLE precinct_county_districts AS SELECT 2024 AS "Year", *, false AS is_complete FROM county_districts LIMIT 0;
        CREATE TABLE town_districts (congress BIGINT, "Year" BIGINT, cd_geoid VARCHAR, canonical_geo_id VARCHAR, share DOUBLE, adults DOUBLE,
          is_split BOOLEAN, is_small BOOLEAN);
        CREATE TABLE office_errors ("Year" BIGINT, "State_Abbr" VARCHAR, fips_10_digit VARCHAR, registration_error BOOLEAN, mail_swap BOOLEAN, turnout_error BOOLEAN);
        CREATE TABLE county_errors ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, turnout_error BOOLEAN, mail_swap BOOLEAN, registration_error BOOLEAN);
        CREATE TABLE state_errors ("Year" BIGINT, "State_Abbr" VARCHAR, turnout_error BOOLEAN, mail_swap BOOLEAN, zero_mail_rejections BOOLEAN, zero_removals BOOLEAN);
        CREATE TABLE state_rows ("Year" BIGINT, "State_Abbr" VARCHAR, voters DOUBLE, {columns}, mail_ret DOUBLE, {", ".join(f"{c} DOUBLE" for c in PROVISIONAL_OUTCOMES)})""")
    kinds = {"number": "DOUBLE", "year": "BIGINT"}
    names = {
        c: kinds.get(k, "VARCHAR") for c, k in answers.SOURCES["timeseries"]["columns"].items()
    }
    names |= dict.fromkeys(
        ("county_fips_2022", "canonical_geo_id", "geo_resolution", "wrong_row"), "VARCHAR"
    )
    con.execute(
        f"CREATE TABLE jurisdictions ({', '.join(f'{c!r} {k}' for c, k in names.items())})".replace(
            "'", '"'
        )
    )
    con.execute('INSERT INTO jurisdictions ("Year") VALUES (2024)')
    con.execute(
        f"CREATE VIEW rates AS {duck_sql('district_rates').replace('LEFT ANTI JOIN', 'ANTI JOIN').replace('* EXCEPT', '* EXCLUDE')}"
    )
    return con


def test_a_district_rate_is_the_same_in_every_order_of_its_counties():
    """A sum of doubles changes its last digits with the order they are added in, and with them the file's checksum."""
    found = set()
    for order in ("ASC", "DESC"):
        [turnout] = (
            district_tables(order)
            .sql("""
            SELECT cd_metric_weighted_est, cd_denom_weighted_est, cd_metric_lower, cd_metric_upper, answered_people_share
            FROM rates WHERE metric_name = 'turnout_rate_registered'""")
            .fetchall()
        )
        found.add(turnout)
    assert len(found) == 1
    assert turnout[0] == pytest.approx(
        sum((500 + 3 * c) * c for c in range(1, 90)) / sum((1000 + 7 * c) * c for c in range(1, 90))
    )


def test_a_provisional_rate_leaves_out_an_office_that_gave_only_its_rejected_ballots():
    """As in EAC Appendix D: rejected ballots over the ones decided on, from the offices that gave both."""
    con = district_tables()
    con.execute("UPDATE county_districts SET \"State_Abbr\" = 'VT', is_whole_state = true")
    con.executemany(
        f'INSERT INTO state_rows ("Year", "State_Abbr", voters, prov_tot, {", ".join(PROVISIONAL_OUTCOMES)}) '
        "VALUES (2024, 'VT', ?, ?, ?, ?, ?, ?)",
        [
            (5000, 100, 60, 5, 30, 5),
            (4000, None, 0, 0, 0, 2),  # Two ballots with another outcome, next to an unanswered 0.
            (400, 40, None, None, 40, None),  # Would add a false 100%.
            (400, 50, 45, None, None, 5),  # Never said how many it rejected.
        ],
    )
    rate = "SELECT cd_metric_weighted_est, cd_denom_weighted_est FROM rates WHERE metric_name = 'provisional_rejection_rate'"
    assert con.sql(rate).fetchall() == [(pytest.approx(30 / 102), 102)]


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


def test_b09_m20_m22_mail_lifecycle_statuses_filters_and_precedence() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO election_day(y) AS CAST(y || '-11-05' AS DATE)")
    con.execute(
        "CREATE MACRO election_kind(e) AS CASE WHEN lower(coalesce(e, '')) LIKE '%primary%' THEN 2 ELSE 1 END"
    )
    add_functions(con, "unless", "share", "mail_defect", "reported")
    con.execute("""
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES
          ('23005', 'Cumberland County'), ('13121', 'Fulton County'), ('42101', 'Philadelphia County'),
          ('32031', 'Washoe County'), ('12049', 'Hardee County'), ('06037', 'Los Angeles County')
        ) t(county_fips_2022, county_name);
        CREATE TABLE mail_elections AS SELECT * FROM (VALUES
          ('NV', '2024_general', '2024_general', DATE '2024-11-05', 2024),
          ('CA', '2024_november-general-2024', '2024_general', DATE '2024-11-05', 2024)
        ) t("State_Abbr", label, election_id, election_date, "Year");
        CREATE TABLE washoe_mail_ballots AS SELECT * FROM (VALUES
          ('2024_general', 'v1', '2024-11-10', 'mail_ballot_detail', 'Mail', false, 'Signature Cure Needed', 'CURE_NEEDED', 'Signature mismatch', DATE '2024-10-10', DATE '2024-11-04'),
          ('2024_general', 'v2', '2024-11-10', 'mail_ballot_detail', 'Mail', false, 'Contact County Clerk', 'CURE_NEEDED', 'Missing ID', DATE '2024-10-10', DATE '2024-11-04'),
          ('2024_general', 'v3', '2024-11-10', 'mail_ballot_detail', 'Mail', false, 'Rejected', 'UNCURED', 'Ballot received after deadline', DATE '2024-10-10', DATE '2024-11-09'),
          ('2024_general', 'v4', '2024-11-10', 'mail_ballot_detail', 'Mail', false, 'Accepted', 'CURED', NULL, DATE '2024-10-10', DATE '2024-11-02')
        ) t(election, voter_hmac, last_snapshot_date, report_type, voting_method, uocava_flag, ballot_status, cure_status, status_reason, ballot_mail_date, ballot_returned_date);
        CREATE TABLE maine_ballots_by_county AS SELECT * FROM (VALUES
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'ACT', '', 100.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'RNC', '', 5.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'REJ', 'SNR', 3.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'REJ', 'BRU', 4.0),
          (2024, '23005', 'Portland', 'IP', 'IP', '', '', 'REJ', 'SNR', 99.0),
          (2024, '23005', 'Portland', 'DB', 'MV', '', '', 'ACT', '', 20.0)
        ) t("Year", county_fips_2022, municipality, rec_type, issued_type, req_type, ballot_type, ballot_status, rejection_reason, ballot_count);
        CREATE TABLE georgia_mail_ballots AS SELECT * FROM (VALUES
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'A', '', 50.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'R', 'SIGNATURE DOES NOT MATCH', 2.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', '', 'APPLICATION REJECTED', 4.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', '', 'CURE PENDING', 6.0),
          (2024, '13121', 'Fulton', 'ADVANCE IN PERSON', 'A', '', 500.0),
          (2024, '13121', 'Fulton', NULL, 'R', 'LATE', 9.0)
        ) t("Year", county_fips_2022, county_name, ballot_style, ballot_status, status_reason, voter_count);
        CREATE TABLE pa_mail_ballots_by_status AS SELECT * FROM (VALUES
          (2024, '42101', 'Philadelphia', 'APPR', 'Vote Recorded', 'RECORD - BALLOT RETURNED', 80.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - UNDELIVERABLE', 4.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - REPLACED', 3.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - VOTER CANCELLED', 2.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - RETURNED AFTER DEADLINE', 5.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - NO SIGNATURE', 1.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - OTHER', 7.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Pending', 'PEND - NOT YET RETURNED', 6.0)
        ) t("Year", county_fips_2022, county_name, application, status, reason, ballots);
        CREATE TABLE pennsylvania_mail_totals AS SELECT * FROM (VALUES
          (2024, '42101', 'Philadelphia', 'general', 'general', 108.0, 90.0, 80.0, 10.0),
          (2026, '42101', 'Philadelphia', 'primary', 'primary', 50.0, 40.0, 35.0, 5.0)
        ) t("Year", county_fips_2022, county_name, election_type, election, total_ballots, returned_ballots, recorded_ballots, cancelled_ballots);
        CREATE TABLE north_carolina_mail_ballots AS SELECT 2024 AS "Year", '2024-11-05' AS election_date,
          '37001' AS county_fips_2022, 'ALAMANCE' AS county_name, 'domestic_mail' AS mail_channel,
          100.0 AS ballots_requested, 90.0 AS ballots_sent, 80.0 AS ballots_returned, 5.0 AS ballots_flagged_defect,
          2.0 AS ballots_cured, 1.0 AS ballots_substituted_in_person, 75.0 AS ballots_accepted, 5.0 AS ballots_rejected_total,
          2.0 AS ballots_undeliverable, 1.0 AS ballots_spoiled_or_cancelled, 1.0 AS rej_postal_late,
          1.0 AS rej_signature_mismatch, 1.0 AS rej_signature_missing, 1.0 AS rej_envelope_objective, 1.0 AS rej_other_admin,
          80 AS returned_with_dates, 0.2 AS share_arrived_by_t7, 0.4 AS share_arrived_by_t3, 0.7 AS share_arrived_by_t1,
          0.9 AS share_arrived_by_t0, 0.1 AS share_arrived_post_eday, 5.0 AS median_send_to_return_days;
        CREATE TABLE eavs_geo_bridge AS SELECT '2024|FL|hardee' AS eavs_row_id, '12049' AS county_fips_2022;
        CREATE TABLE jurisdictions AS SELECT '2024|FL|hardee' AS eavs_row_id, 2024 AS "Year", 'FL' AS "State_Abbr",
          '9999900000' AS "FIPSCode", 'HARDEE COUNTY' AS "Jurisdiction_Name", '99999' AS county_fips_2022,
          1200.0 AS mail_trans_tot, 979.0 AS mail_ret, 10.0 AS mail_cure_tot, 3.0 AS mail_cure_count,
          0.0 AS mail_inperprov, 979.0 AS mail_count, 7.0 AS mail_rej_tot, 2.0 AS mail_undel, 1.0 AS mail_spoil,
          218.0 AS mail_unret, 2.0 AS mail_rej_late, 0.0 AS mail_rej_postmark, 2.0 AS mail_rej_nomatchsign,
          2.0 AS mail_rej_novotersign, 1.0 AS mail_rej_nowitnsign, 0.0 AS mail_rej_unofenvel,
          0.0 AS mail_rej_missballot, 0.0 AS mail_rej_nosecrenvel, 0.0 AS mail_rej_multballot,
          0.0 AS mail_rej_unsealenvel, 0.0 AS mail_rej_noaddress, 0.0 AS mail_rej_noreqdoc, 0.0 AS mail_rej_noeosign,
          CAST(NULL AS VARCHAR) AS wrong_row, CAST(NULL AS VARCHAR) AS wrong_county;
        CREATE TABLE florida_mail_ballots AS SELECT * FROM (VALUES
          (2024, '50900', '11/05/2024', '12049', 'HARDEE', 'Voted Vote-by-Mail', 10.0),
          (2024, '50900', '11/05/2024', '12049', 'HARDEE', 'Provided', 5.0),
          (2024, '50901', '08/20/2024', '12049', 'HARDEE', 'Voted Vote-by-Mail', 4.0),
          (2024, '50901', '08/20/2024', '12049', 'HARDEE', 'Provided', 2.0)
        ) t("Year", election_number, election_date, county_fips_2022, county_name, stat_type, grand_total);
        CREATE TABLE california_mail_ballots AS SELECT 2024 AS "Year", 'general' AS election, '06037' AS county_fips_2022,
          'Los Angeles' AS county_name, 100.0 AS vbm_issued, 80.0 AS vbm_returned, 76.0 AS vbm_accepted, 4.0 AS vbm_rejected,
          1.0 AS rej_not_received_on_time, 1.0 AS rej_non_matching_signature, 1.0 AS rej_no_voter_signature,
          1.0 AS rej_ballot_missing_from_envelope, 0.0 AS rej_multiple_ballots_in_envelope,
          0.0 AS rej_missing_or_incorrect_address, 0.0 AS rej_no_id_provided,
          0.0 AS rej_voter_already_voted, 0.0 AS rej_contact_county_other;
        CREATE TABLE nc_mail ("Year" INT, county_fips_2022 VARCHAR, request VARCHAR, status VARCHAR, ballots DOUBLE);
        INSERT INTO nc_mail VALUES
          (2024, '37001', 'MAIL', 'ACCEPTED', 50.0),
          (2024, '37001', 'MAIL', 'PENDING', 4.0),
          (2024, '37001', 'MAIL', 'RETURNED - SIGNATURE MISMATCH', 3.0);
        CREATE TABLE wi_mail (as_of_date VARCHAR, county_fips_2022 VARCHAR, sent DOUBLE, returned DOUBLE);
        CREATE TABLE pennsylvania_mail_requests ("Year" INT, county_fips_2022 VARCHAR, returned DOUBLE);
        CREATE TABLE nv_mail ("Year" INT, county_fips_2022 VARCHAR, sent DOUBLE, returned DOUBLE, accepted DOUBLE, rejected DOUBLE, cured DOUBLE);
        CREATE TABLE ut_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, accepted DOUBLE, not_cured DOUBLE, not_curable DOUBLE, challenged DOUBLE);
        CREATE TABLE or_mail ("Year" INT, county_fips_2022 VARCHAR, returned DOUBLE);
        CREATE TABLE oh_mail ("Year" INT, county_fips_2022 VARCHAR, is_sent INT, is_returned INT, ballots DOUBLE);
        CREATE TABLE wa_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, returned DOUBLE, accepted DOUBLE, rejected DOUBLE);
        CREATE TABLE nj_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, accepted DOUBLE);
    """)
    con.execute(f"CREATE TABLE mail_ballots_by_status AS {answer_sql('mail_ballots_by_status')}")
    assert con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_cure_pending),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_returned)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'NV'
    """).fetchone() == (2.0, 4.0, 1.0, 4.0)
    assert con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_returned),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_counted)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'ME'
    """).fetchone() == (108.0, 8.0, 3.0, 100.0)
    assert con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_returned),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_cancelled_other)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'PA'
    """).fetchone() == (86.0, 6.0, 6.0, 7.0)
    con.execute(f"CREATE TABLE mail_ballot_totals AS {_duck_answer_sql('mail_ballot_totals')}")
    pa_dos = con.execute(
        "SELECT rejected FROM mail_ballot_totals WHERE \"State_Abbr\" = 'PA' AND election_id = '2026_primary'"
    ).fetchone()
    assert pa_dos == (None,)
    assert (
        con.execute(
            "SELECT count(*) FROM mail_ballot_totals WHERE \"State_Abbr\" = 'PA' AND election_id = '2024_general'"
        ).fetchone()[0]
        == 1
    )
    assert con.execute(
        "SELECT flagged, rejected FROM mail_ballot_totals WHERE \"State_Abbr\" = 'CA'"
    ).fetchone() == (None, 4.0)
    fl_rows = con.execute(
        "SELECT election_id, county_fips_2022, is_primary_cycle_row FROM mail_ballot_totals WHERE \"State_Abbr\" = 'FL' ORDER BY 1"
    ).fetchall()
    assert fl_rows == [("2024_fl_daily_50901", "12049", False), ("2024_general", "12049", True)]
    # M-22: Hardee 12049 (counted=979 + rejected=7 > returned=979) fails funnel_identity_ok and masks rates.
    con.execute(
        f"CREATE TABLE mail_lifecycle_funnel_7state AS {answer_sql('mail_lifecycle_funnel_7state')}"
    )
    add_functions(con, "code")
    hardee = con.execute(f"""
        SELECT county_fips_2022, mail_funnel_unreturned_rate, mail_funnel_late_rejection_rate
        FROM ({answer_sql("mail_ballot_tracking").replace("LIKE '%\\_general'", "LIKE '%\\_general' ESCAPE '\\'")})
        WHERE county_fips_2022 = '12049'
    """).fetchone()
    assert hardee == ("12049", None, None)
    # M-20: state_mail_ballots mirrors GA & ME filters and NC allowlist.
    smb = {
        r[0]: r[1:]
        for r in con.execute(f"""
            SELECT state_admin_mail_source, state_admin_mail_sent, state_admin_mail_returned,
                   state_admin_mail_accepted, state_admin_mail_rejected
            FROM ({_duck_answer_sql("state_mail_ballots")})
        """).fetchall()
    }
    assert smb["ga_absentee"] == (52.0, None, 50.0, 2.0)
    assert smb["me_absentee"] == (112.0, 108.0, 100.0, 3.0)
    assert smb["nc_absentee"] == (57.0, 53.0, 50.0, 3.0)


def test_b10_voter_roll_churn_two_sided_k11_and_complementary_marginals() -> None:
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE voter_removal_scores AS SELECT * FROM (VALUES
          (2026, '37001', NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, false, 'sentinel_roll_panel', 'never_eric', 30.0),
          (2026, '37003', NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, false, 'sentinel_roll_panel', 'never_eric', 30.0),
          (2026, '37005', 0.95::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, false, 'sentinel_roll_panel', 'never_eric', 30.0),
          (2026, '37007', NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, false, 'sentinel_roll_panel', 'never_eric', 30.0)
        ) t("Year", county_fips_2022, removal_rate, expected_rate, modeled_rate, unusual_score, reason_mix_score, is_unusual, source, eric_status, days);
        CREATE TABLE voter_list_changes (first_date VARCHAR, last_date VARCHAR, county_fips_2022 VARCHAR,
          race VARCHAR, change VARCHAR, voters DOUBLE, share DOUBLE, is_hidden BOOLEAN, license VARCHAR);
        INSERT INTO voter_list_changes VALUES
          -- 37001: aligned all_attrition numerator (active_to_removed 20 + inactive_to_dropped_from_file 30 = 50 / 1000 = 0.05)
          -- plus 1 primary-suppressed race (AIAN removed=5) -> complementary suppression masks next-smallest (ASIAN_PI)!
          ('2026-11-14', '2026-12-14', '37001', 'ALL', 'active_to_active', 950, 0.95, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'ALL', 'active_to_removed', 20, 0.02, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'ALL', 'inactive_to_dropped_from_file', 30, 0.03, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'WHITE', 'active_to_active', 500, 0.96, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'WHITE', 'active_to_removed', 20, 0.04, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'BLACK', 'active_to_active', 300, 0.94, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'BLACK', 'active_to_removed', 20, 0.06, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'ASIAN_PI', 'active_to_active', 120, 0.90, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'ASIAN_PI', 'active_to_removed', 15, 0.10, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'AIAN', 'active_to_active', 30, 0.85, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37001', 'AIAN', 'active_to_removed', 5, 0.15, false, 'CC0'),
          -- 37003: small denominator (voters=10, removed=0) -> suppressed to NULL
          ('2026-11-14', '2026-12-14', '37003', 'ALL', 'active_to_active', 10, 1.0, false, 'CC0'),
          -- 37005: small retained complement (voters=100, removed=95 -> complement=5 < 11) -> suppressed to NULL
          ('2026-11-14', '2026-12-14', '37005', 'ALL', 'active_to_active', 5, 0.05, false, 'CC0'),
          ('2026-11-14', '2026-12-14', '37005', 'ALL', 'active_to_removed', 95, 0.95, false, 'CC0'),
          -- 37007: exactly 11 voters, 0 removed -> allowed (two-sided k >= 11)
          ('2026-11-14', '2026-12-14', '37007', 'ALL', 'active_to_active', 11, 1.0, false, 'CC0');
    """)
    rows = {
        r[0]: r[1:]
        for r in con.execute(f"""
            SELECT county_fips_2022, voter_churn_rate, sentinel_black_vs_white_removal_gap_pp
            FROM ({answer_sql("voter_roll_churn")})
        """).fetchall()
    }
    assert rows["37001"][0] == pytest.approx(0.05)
    assert rows["37001"][1] == pytest.approx((20 / 320 - 20 / 520) * 100.0)
    assert rows["37003"][0] is None
    assert rows["37005"][0] is None
    assert rows["37007"][0] == 0.0
    # Verify 0 county-year strata have exactly 1 suppressed race marginal after complementary suppression.
    churn_sql = answer_sql("voter_roll_churn").split("), gaps AS (")[0] + ")"
    single_sup = con.execute(f"""
        {churn_sql}
        SELECT count(*) FROM (
          SELECT cycle, county_fips_2022, count(*) FILTER (WHERE final_suppressed) AS n_sup
          FROM race_complementary
          GROUP BY 1, 2
          HAVING n_sup = 1
        )
    """).fetchone()[0]
    assert single_sup == 0


def test_m21_medsl_2024_dedup_clackamas_and_la_flag() -> None:
    contract = json.loads(
        (answers.ROOT / "sources" / "medsl_2024_official_precinct.json").read_text()
    )
    schema = contract["schema"][0]
    build = next(p["value"] for p in schema["customProperties"] if p["property"] == "build")
    where = build["where"]
    flag_prop = next(p for p in schema["properties"] if p["name"] == "is_upstream_count_erratum")
    assert flag_prop["physicalType"] == "Boolean"
    con = duckdb.connect()
    con.execute("CREATE MACRO yes(x) AS coalesce(x, false)")
    con.execute("CREATE MACRO number(x) AS CAST(x AS DOUBLE)")
    con.execute("CREATE MACRO whole(x) AS CAST(x AS BIGINT)")
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("""
        CREATE TABLE raw AS SELECT * FROM (VALUES
          ('OR', '41005', '131', 'US PRESIDENT', 'GEN', false, 'CAST VOTES', 'TOTAL', 3750),
          ('OR', '41005', '131', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 3750),
          ('NJ', '34003', 'Allendale', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 350),
          ('NJ', '34003', 'Allendale 1', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 350),
          ('NJ', '34015', 'County Total', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 8659),
          ('NJ', '34015', 'Deptford Twp', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 8659),
          ('IN', '18141', '130202', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 591),
          ('IN', '18141', 'SOUTH BEND 130202', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 591),
          ('IN', '18063', '1229-Washington 29', 'US PRESIDENT', 'GEN', false, 'CHASE OLIVER', 'ABSENTEE', 55),
          ('IN', '18063', '1229-Washington 29', 'US PRESIDENT', 'GEN', false, 'CHASE OLIVER', 'ABSENTEE', 2),
          ('LA', '22051', '00 001', 'US PRESIDENT', 'GEN', false, 'KAMALA D HARRIS', 'TOTAL', 99)
        ) t(state_po, county_fips, precinct, office, stage, special, candidate, mode, votes);
    """)
    kept = con.execute(
        f"SELECT state_po, county_fips, precinct, candidate, votes, ({flag_prop['transformLogic'].replace('bool_or(', '(')}) FROM raw WHERE {where} ORDER BY 1, 2, 3, 4, 5"
    ).fetchall()
    assert kept == [
        ("IN", "18063", "1229-Washington 29", "CHASE OLIVER", 2, False),
        ("IN", "18141", "SOUTH BEND 130202", "KAMALA D HARRIS", 591, False),
        ("LA", "22051", "00 001", "KAMALA D HARRIS", 99, True),
        ("NJ", "34003", "Allendale 1", "KAMALA D HARRIS", 350, False),
        ("NJ", "34015", "Deptford Twp", "KAMALA D HARRIS", 8659, False),
        ("OR", "41005", "131", "KAMALA D HARRIS", 3750, False),
    ]
    assert "AND \"State_Abbr\" <> 'LA'" in answer_sql("town_reports")


def test_m23_polling_wait_times_no_mrp_suppression_and_se() -> None:
    contract = json.loads(
        (answers.ROOT / "answers" / "contracts" / "polling_wait_times_mrp_county.json").read_text()
    )
    assert "not from a statistical model" in contract["description"]["limitations"]
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE spae_state AS VALUES (2024, 'VA', 200, 12.0, 0.25);
        CREATE TABLE dim_county_2022 AS VALUES ('VA', '51001'), ('VA', '51003'), ('VA', '51005'), ('VA', '51007');
        CREATE TABLE spae_county AS VALUES
          (2024, '51001', 0, NULL::DOUBLE, NULL::DOUBLE, 0.0),
          (2024, '51003', 5, 10.0, 0.2, 4.0),
          (2024, '51005', 16, 15.0, 0.25, 12.0),
          (2024, '51007', 40, 8.0, 0.1, 35.0);
        ALTER TABLE spae_state RENAME COLUMN col0 TO "Year";
        ALTER TABLE spae_state RENAME COLUMN col1 TO "State_Abbr";
        ALTER TABLE spae_state RENAME COLUMN col2 TO wait_valid_n;
        ALTER TABLE spae_state RENAME COLUMN col3 TO wait_mean_minutes;
        ALTER TABLE spae_state RENAME COLUMN col4 TO wait_over_30m_share;
        ALTER TABLE dim_county_2022 RENAME COLUMN col0 TO "State_Abbr";
        ALTER TABLE dim_county_2022 RENAME COLUMN col1 TO county_fips_2022;
        ALTER TABLE spae_county RENAME COLUMN col0 TO "Year";
        ALTER TABLE spae_county RENAME COLUMN col1 TO county_fips_2022;
        ALTER TABLE spae_county RENAME COLUMN col2 TO wait_valid_n;
        ALTER TABLE spae_county RENAME COLUMN col3 TO wait_mean_minutes;
        ALTER TABLE spae_county RENAME COLUMN col4 TO wait_over_30m_share;
        ALTER TABLE spae_county RENAME COLUMN col5 TO effective_n;
    """)
    rows = {
        r[0]: r[1:]
        for r in con.execute(f"""
            SELECT county_fips_2022, spae_direct_wait_valid_n, spae_direct_wait_n_band,
                   spae_direct_wait_low_n_flag, spae_direct_wait_mean_minutes,
                   spae_direct_wait_over_30m_se, spae_direct_wait_over_30m_moe95
            FROM ({answer_sql("polling_wait_times_mrp_county")})
        """).fetchall()
    }
    assert rows["51001"] == (0, "0", None, None, None, None)
    assert rows["51003"] == (None, "1_to_9", None, None, None, None)
    assert rows["51005"][:4] == (16, "10_to_29", True, 15.0)
    expected_se = (0.25 * 0.75 / 12.0) ** 0.5
    assert rows["51005"][4] == pytest.approx(expected_se)
    assert rows["51005"][5] == pytest.approx(1.96 * expected_se)
    assert rows["51007"][:4] == (40, "30_plus", False, 8.0)


def test_m24_n03_mart7_alias_and_metadata_race_vintage() -> None:
    sql_text = answer_sql("mart_7_equity_disability_tribal_litigation")
    assert "LEFT JOIN census_poverty cp" in sql_text
    assert "cp.school_age_poverty_share AS urban_ed_saipe_child_poverty_rate" in sql_text
    assert "LEFT JOIN census_poverty p" not in sql_text
    con = duckdb.connect()
    con.execute("CREATE MACRO county_completeness(d, p) AS 'full'")
    con.execute(
        "CREATE MACRO regexp_match(text, pattern) AS list_value(regexp_extract(text, pattern, 1), regexp_extract(text, pattern, 2))"
    )
    con.execute("""
        CREATE TABLE county_totals AS SELECT 2024 AS "Year", 'AL' AS "State_Abbr", '01001' AS county_fips_2022,
          CAST([] AS VARCHAR[]) AS partly, 0.0::DOUBLE AS dropped_muni_voter_share, 0.02::DOUBLE AS excluded_share;
        CREATE TABLE voters_by_race ("Year" INT, county_fips_2022 VARCHAR, svra_black_share DOUBLE);
        CREATE TABLE cdc_svi (county_fips_2022 VARCHAR, rpl_themes DOUBLE, rpl_theme1 DOUBLE, rpl_theme3 DOUBLE,
          ep_disabl DOUBLE, ep_limeng DOUBLE, ep_noint DOUBLE, svi_year INT);
        CREATE TABLE acs_b18101 (county_fips_2022 VARCHAR, adult_disability_rate DOUBLE, senior_65plus_disability_rate DOUBLE);
        CREATE TABLE census_s1810 (county_fips_2022 VARCHAR, ambulatory_difficulty_18plus_share DOUBLE, vision_difficulty_18plus_share DOUBLE);
        CREATE TABLE census_mobility_bb (county_fips_2022 VARCHAR, mobility_rate_1yr DOUBLE, broadband_any_share DOUBLE,
          no_internet_share DOUBLE, adult_18plus_lep_share DOUBLE);
        CREATE TABLE cps_disability_state ("Year" INT, "State_Abbr" VARCHAR, raked_turnout_rate DOUBLE,
          raked_disability_turnout_rate DOUBLE, raked_nondisability_turnout_rate DOUBLE, raked_disability_turnout_gap DOUBLE);
        CREATE TABLE tribal_aiannh (county_fips_2022 VARCHAR, has_aiannh_overlap BOOLEAN, aiannh_land_area_share DOUBLE,
          aian_cvap_share DOUBLE, aiannh_tract_cvap_share DOUBLE, total_cvap_est BIGINT);
        CREATE TABLE pdb_county (county_fips_2022 VARCHAR, low_response_score_pop_wtd DOUBLE,
          self_response_rate_cen_2020 DOUBLE, pct_rural_pop_cen_2020 DOUBLE, med_hhd_inc_acs_20_24 DOUBLE);
        CREATE TABLE county_unemployment ("Year" INT, county_fips_2022 VARCHAR, bls_unemployment_rate DOUBLE);
        CREATE TABLE umich_vra ("Year" INT, "State_Abbr" VARCHAR, vra_case_count INT,
          vra_plaintiff_success_count INT, vra_violation_found_count INT);
        CREATE TABLE landmark_voting_citations ("Year" INT, "State_Abbr" VARCHAR, decision_id VARCHAR, is_published BOOLEAN);
        CREATE TABLE texas_spanish_surnames ("Year" INT, county_fips_2022 VARCHAR, tx_ssvr_share DOUBLE);
        CREATE TABLE census_poverty (county_fips_2022 VARCHAR, school_age_poverty_share DOUBLE);
        INSERT INTO census_poverty VALUES ('01001', 0.21);
        CREATE TABLE urban_education_county (county_fips_2022 VARCHAR, n_leas INT, number_of_schools DOUBLE,
          ccd_total_enrollment DOUBLE, enr_locale_rural_share DOUBLE, enr_locale_city_share DOUBLE, year INT);
        CREATE TABLE felony_disenfranchisement ("Year" INT, "State_Abbr" VARCHAR, black DOUBLE, black_pct DOUBLE,
          latino DOUBLE, latino_pct DOUBLE);
        CREATE TABLE county_language_help ("Year" INT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, vra_sec203_covered BOOLEAN);
        CREATE TABLE county_eligible_voters ("Year" INT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, county_cvap_5yr_vintage VARCHAR);
        INSERT INTO county_eligible_voters VALUES (2024, 'AL', '01001', '2020-2024');
    """)
    row = con.execute(f"""
        SELECT is_partial_county_reporting, excluded_errata_voter_share, urban_ed_saipe_child_poverty_rate, race_schema_vintage
        FROM ({_duck_answer_sql("mart_7_equity_disability_tribal_litigation")})
    """).fetchone()
    assert row == (True, 0.02, 0.21, "spd15_1997")
    con.execute("UPDATE county_eligible_voters SET county_cvap_5yr_vintage = '2023-2027'")
    assert con.execute(
        f"SELECT race_schema_vintage FROM ({_duck_answer_sql('mart_7_equity_disability_tribal_litigation')})"
    ).fetchone() == ("spd15_2024_mixed_5yr",)
    con.execute("UPDATE county_eligible_voters SET county_cvap_5yr_vintage = '2027-2031'")
    assert con.execute(
        f"SELECT race_schema_vintage FROM ({_duck_answer_sql('mart_7_equity_disability_tribal_litigation')})"
    ).fetchone() == ("spd15_2024",)


def test_m12_m13_m14_m15_n02_invariants_and_ddk_parity() -> None:
    from pathlib import Path

    # m-12: answers.ddk.json matches answers/contracts/*.json 1:1; unpublished validation contracts tagged publish=false.
    ddk_artifacts = json.loads((answers.ROOT / "answers.ddk.json").read_text())["artifacts"]
    contract_files = {
        p.stem: p for p in sorted((answers.ROOT / "answers" / "contracts").glob("*.json"))
    }
    ddk_stems = {Path(v["path"]).stem for v in ddk_artifacts.values()}
    assert ddk_stems == set(contract_files)
    internal = ddk_stems - set(answers.CONTRACTS)
    assert internal == {"checked_answers", "numbers_by_state", "values_by_place"}
    for name in internal:
        doc = json.loads(contract_files[name].read_text())
        assert {"vendor": "ddk", "property": "publish", "value": False} in doc.get(
            "customProperties", []
        )
        assert "not published" in doc["description"]["purpose"].lower()
    # N-02: static 2020-2024 county CVAP documented in mart_3 and mart_7.
    m3_doc = json.loads(contract_files["mart_3_list_maintenance_policy"].read_text())
    m7_doc = json.loads(contract_files["mart_7_equity_disability_tribal_litigation"].read_text())
    assert "2020-2024" in m3_doc["description"]["limitations"]
    assert "2020-2024" in m7_doc["description"]["limitations"]
    # m-13: Bastrop TX 48021 ($368 / $0.01/ballot / is_partial NULL) suppressed.
    con = answer_tables([{"place": "48021", "regist_tot": 50000, "turnout_tot": 28424}])
    con.execute("""
      CREATE TABLE county_totals AS SELECT "Year", "State_Abbr", county_fips_2022,
        regist_tot AS eavs_regist_tot, turnout_tot AS eavs_turnout_tot FROM jurisdictions;
      CREATE TABLE county_errors AS SELECT "Year", "State_Abbr", county_fips_2022, false AS turnout_error FROM jurisdictions;
      CREATE TABLE state_errors AS SELECT DISTINCT "Year", "State_Abbr", false AS turnout_error FROM jurisdictions;
      CREATE TABLE mohr_mit_opcap ("Year" INTEGER, county_fips_2022 VARCHAR, operating_total DOUBLE, capital_total DOUBLE);
      CREATE TABLE mohr_general_finance AS SELECT 2022 AS "Year", '48021' AS county_fips_2022,
        368.0::DOUBLE AS total_expenditure, 28424.0::DOUBLE AS ballots_cast, 50000.0::DOUBLE AS registered_voters,
        NULL::DOUBLE AS cost_per_ballot, NULL::DOUBLE AS cost_per_registered_voter;
    """)
    assert con.execute(
        f"SELECT mohr_is_partial_county, mohr_cost_per_ballot, mohr_cost_per_registered_voter FROM ({answer_sql('election_costs_study')})"
    ).fetchone() == (False, None, None)
    con.execute(
        "UPDATE mohr_general_finance SET ballots_cast = NULL, registered_voters = NULL, total_expenditure = 100000.0, cost_per_ballot = 3.5, cost_per_registered_voter = 2.0"
    )
    assert con.execute(
        f"SELECT mohr_is_partial_county, mohr_cost_per_ballot, mohr_cost_per_registered_voter FROM ({answer_sql('election_costs_study')})"
    ).fetchone() == (None, None, None)
    # m-14: VI 2022 delegate residual and NULL coverage both return NULL.
    con_m1 = duckdb.connect()
    con_m1.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    add_functions(con_m1, "unless", "share")
    con_m1.execute("""
        CREATE TABLE state_totals AS SELECT * FROM (VALUES
          (2022, 'VI', 1, 1, 22557.0, 40000.0, 35000.0, 1.0, 1.0, false, false, 40000.0, 0.5, 0.5, 1.0, 0.5, 1.0, 0.5, false, true),
          (2022, 'VA', 133, 133, 3000000.0, 6000000.0, 5500000.0, 1.0, 1.0, false, false, 6000000.0, 0.5, 0.5, 1.0, 0.5, NULL::DOUBLE, 0.5, false, true),
          (2022, 'CO', 64, 64, 2500000.0, 4000000.0, 3800000.0, 1.0, 1.0, false, false, 4000000.0, 0.6, 0.6, 1.0, 0.6, 0.98, 0.6, false, true)
        ) t("Year", "State_Abbr", jurisdictions, counties, turnout_tot, regist_tot, regist_actv,
            regist_coverage, turnout_coverage, is_turnout_all_zero, is_regist_all_zero, cvap_est,
            registration_rate, turnout_rate, turnout_rate_coverage_share, turnout_rate_cvap,
            turnout_rate_cvap_coverage_share, active_registration_rate, is_overseas_wrong, has_state_rates);
        CREATE TABLE uf_vep ("Year" INT, "State_Abbr" VARCHAR, vep DOUBLE, vap DOUBLE, total_ballots_counted DOUBLE, highest_office_votes DOUBLE, vep_turnout_rate DOUBLE, vap_turnout_rate DOUBLE, ineligible_felons_total DOUBLE);
        CREATE TABLE mit_epi ("Year" INT, "State_Abbr" VARCHAR, epi_index DOUBLE, epi_release_year INT);
        CREATE TABLE fec_president ("Year" INT, "State_Abbr" VARCHAR, fec_pres_total_votes DOUBLE, margin_pct DOUBLE);
        CREATE TABLE fec_congress ("Year" INT, "State_Abbr" VARCHAR, fec_senate_total_votes DOUBLE, fec_house_total_votes DOUBLE, fec_highest_office_votes DOUBLE);
        INSERT INTO fec_congress VALUES (2022, 'VI', NULL, 16563.0, 16563.0), (2022, 'VA', NULL, 2900000.0, 2900000.0), (2022, 'CO', 2450000.0, NULL, 2450000.0);
        CREATE TABLE medsl_state_votes ("Year" INT, "State_Abbr" VARCHAR, president_votes DOUBLE, president_blank DOUBLE, president_blank_rate DOUBLE, president_margin DOUBLE, senate_votes DOUBLE, senate_blank DOUBLE, senate_blank_rate DOUBLE);
        CREATE TABLE medsl_county_votes ("Year" INT, "State_Abbr" VARCHAR, matched INT, votes DOUBLE);
        CREATE TABLE felony_disenfranchisement ("Year" INT, "State_Abbr" VARCHAR, total DOUBLE, total_pct DOUBLE, category VARCHAR, black DOUBLE, latino DOUBLE);
        CREATE TABLE overseas_survey ("Year" INT, place VARCHAR, sheet VARCHAR, series VARCHAR, records DOUBLE, is_voter_survey BOOLEAN);
        CREATE TABLE state_survey_ratios ("Year" INT, "State_Abbr" VARCHAR, trans_tot_clean DOUBLE, retrn_tot_clean DOUBLE, count_tot_clean DOUBLE, rej_tot_clean DOUBLE,
          uocava_return_rate DOUBLE, uocava_count_rate DOUBLE, uocava_rejection_rate DOUBLE, uocava_late_rejection_share DOUBLE, uocava_signature_rejection_share DOUBLE,
          fpca_rejection_rate DOUBLE, uocava_structural_quarantine_flag BOOLEAN, uocava_rate_exceeds_one_flag BOOLEAN, uocava_cross_item_anomaly_count INT,
          sdr_tot DOUBLE, sdr_share_of_turnout DOUBLE, sdr_election_day_share DOUBLE, sdr_non_election_day_share DOUBLE, sdr_rate_exceeds_one_flag BOOLEAN);
        CREATE TABLE state_errors ("Year" INT, "State_Abbr" VARCHAR, any_error BOOLEAN, turnout_error BOOLEAN, blanks_in_other BOOLEAN);
    """)
    m1_rows = {
        r[0]: r[1]
        for r in con_m1.execute(
            f'SELECT "State_Abbr", implied_eavs_fec_residual_rate FROM ({answer_sql("mart_1_turnout_residual_votes")})'
        ).fetchall()
    }
    assert m1_rows["VI"] is None
    assert m1_rows["VA"] is None
    assert m1_rows["CO"] == pytest.approx(50000.0 / 2500000.0)
    # m-15: postal_service fallback filters W41-W44 and gates election_on_time on election_mail.
    con_ps = duckdb.connect()
    con_ps.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con_ps.execute("CREATE MACRO election_day(y) AS CAST(y || '-11-05' AS DATE)")
    add_functions(con_ps, "code")
    con_ps.execute("""
        CREATE TABLE usps_spm_county_rollup ("Year" INT, week VARCHAR, mail_class VARCHAR, county_fips_2022 VARCHAR,
          zcta3_count INT, weighted_on_time_pct DOUBLE, weighted_on_time_plus1_pct DOUBLE, weighted_avg_days_to_deliver DOUBLE);
        CREATE TABLE usps_spm_zcta3 AS SELECT * FROM (VALUES
          (2024, '2024W10', 'first_class', '200', 50.0, 60.0, 5.0),
          (2024, '2024W42', 'first_class', '200', 92.0, 96.0, 2.0)
        ) t("Year", week, mail_class, zcta3, on_time_pct, on_time_plus1_pct, avg_days_to_deliver);
        CREATE TABLE zip3_counties AS SELECT '200' AS zip3, '11001' AS county_fips_2022, 100.0 AS people;
        CREATE TABLE suspended_post_offices (zip5 VARCHAR, closed_on DATE);
        CREATE TABLE zip_counties (zip5 VARCHAR, county_fips_2022 VARCHAR, is_main_county BOOLEAN);
    """)
    ps_row = con_ps.execute(
        f"SELECT usps_spm_election_mail_ontime_pct, usps_spm_election_mail_days_mean, usps_spm_on_time_pct FROM ({_duck_answer_sql('postal_service')})"
    ).fetchone()
    assert ps_row == (None, None, 92.0)
