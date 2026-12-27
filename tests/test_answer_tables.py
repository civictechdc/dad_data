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
          "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, level VARCHAR, action VARCHAR,
          columns VARCHAR, correct_value DOUBLE);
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
        ALTER TABLE corrections ADD COLUMN cause VARCHAR;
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
    for table in ("jurisdictions", "timeseries"):
        con.execute(f"""INSERT INTO {table} BY NAME SELECT * REPLACE ('second' AS eavs_row_id, 90 AS turnout_tot) FROM {table}
          WHERE eavs_row_id = (SELECT eavs_row_id FROM jurisdictions WHERE "Year" = 2022 AND county_fips_2022 = '01005' AND eavs_row_id <> 'second')""")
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


def test_a_district_rate_is_the_same_in_every_order_of_its_counties():
    """A sum of doubles changes its last digits with the order they are added in, and with them the file's checksum."""
    questions = ("mail_ret", "mail_rej_tot", "prov_tot", "prov_rej", "remov_tot")
    columns = ", ".join(
        f"{c} DOUBLE" for c in answers.SOURCES["timeseries"]["columns"] if c.endswith("_tot")
    )
    found = set()
    for order in ("ASC", "DESC"):
        con = duckdb.connect(config={"threads": 1})
        con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
        add_functions(con, "unless", "steady", "code")
        con.execute(f"""
            CREATE TABLE counties AS SELECT 2024 AS "Year", lpad(c::VARCHAR, 5, '0') AS county_fips_2022, c / 97 AS share,
                1000.0 + 7 * c AS eavs_regist_tot, 500.0 + 3 * c AS eavs_turnout_tot, {", ".join(f"NULL AS eavs_{q}" for q in questions)}
              FROM range(1, 90) AS list (c) ORDER BY c {order};
            CREATE TABLE county_totals AS FROM counties;
            CREATE TABLE county_districts AS SELECT 119 AS congress, '0101' AS cd_geoid, 'AL' AS "State_Abbr", county_fips_2022 AS county,
              'block_vap_2020' AS weight_basis, share, 100.0 AS weight, true AS is_split, false AS is_whole_state FROM counties;
            CREATE TABLE precinct_county_districts AS SELECT 2024 AS "Year", *, false AS is_complete FROM county_districts LIMIT 0;
            CREATE TABLE town_districts (congress BIGINT, "Year" BIGINT, cd_geoid VARCHAR, canonical_geo_id VARCHAR, share DOUBLE, adults DOUBLE,
              is_split BOOLEAN, is_small BOOLEAN);
            CREATE TABLE office_errors ("Year" BIGINT, "State_Abbr" VARCHAR, fips_10_digit VARCHAR, registration_error BOOLEAN);
            CREATE TABLE state_rows ("Year" BIGINT, "State_Abbr" VARCHAR, {columns}, mail_ret DOUBLE, prov_rej DOUBLE)""")
        kinds = {"number": "DOUBLE", "year": "BIGINT"}
        names = {
            c: kinds.get(k, "VARCHAR") for c, k in answers.SOURCES["timeseries"]["columns"].items()
        }
        names |= {
            "canonical_geo_id": "VARCHAR",
            "geo_resolution": "VARCHAR",
            "wrong_row": "VARCHAR",
        }
        con.execute(
            f"CREATE TABLE jurisdictions ({', '.join(f'{c!r} {k}' for c, k in names.items())})".replace(
                "'", '"'
            )
        )
        con.execute('INSERT INTO jurisdictions ("Year") VALUES (2024)')
        [turnout] = con.sql(f"""
            SELECT cd_metric_weighted_est, cd_denom_weighted_est, cd_metric_lower, cd_metric_upper, answered_people_share
            FROM ({duck_sql("district_rates").replace("LEFT ANTI JOIN", "ANTI JOIN").replace("* EXCEPT", "* EXCLUDE")})
            WHERE metric_name = 'turnout_rate_registered'""").fetchall()
        found.add(turnout)
    assert len(found) == 1
    assert turnout[0] == pytest.approx(
        sum((500 + 3 * c) * c for c in range(1, 90)) / sum((1000 + 7 * c) * c for c in range(1, 90))
    )
