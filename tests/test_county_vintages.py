"""Run the county and budget joins against the complete Connecticut town crosswalk."""

from __future__ import annotations

import duckdb
from test_answer_guards import _add_macros, _budget_inputs, _duck_sql, _load_duck
from test_rates import with_counties

import answers


def load_bridge(con: duckdb.DuckDBPyConnection) -> None:
    path = answers.HERE / "assets" / "ct_town_planning_region_fips.csv"
    con.read_csv(str(path), all_varchar=True).create_view("ct_towns")
    con.execute("""
        CREATE OR REPLACE MACRO regexp_like(s, p) AS regexp_matches(s, p);
        CREATE TABLE dim_state AS SELECT 'CT' AS "State_Abbr", '09' AS state_fips;
        INSERT INTO dim_state VALUES ('AK', '02');
        CREATE TABLE historical_places (county_fips_2020 VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE eavs_geo_bridge AS FROM historical_places;
        ALTER TABLE historical_places ADD COLUMN geo_resolution VARCHAR;
        ALTER TABLE historical_places ADD COLUMN jurisdiction_name VARCHAR;
        CREATE TABLE county_cvap (county_fips_2022 VARCHAR);
        CREATE TABLE usda_rucc AS SELECT *, NULL::VARCHAR AS name FROM county_cvap;
        CREATE TABLE usda_uic AS FROM usda_rucc;
        CREATE TABLE county_district_people AS FROM county_cvap;
        INSERT INTO county_cvap VALUES ('09001'), ('02261'), ('02063'), ('02066');
        INSERT INTO eavs_geo_bridge VALUES ('09110', '09110'), ('02261', '02063');
    """)
    for name in ("county_pairs", "bridge_county_2020_2022", "ct_county_shares"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {_duck_sql(name)}")


def test_only_town_pairs_and_no_retired_alaska_identity():
    con = with_counties([{"State_Abbr": "CT", "county_fips_2022": "09110", "voters": 20}])
    load_bridge(con)
    assert con.sql("""
        SELECT count(*), sum(ct_town_count), count(DISTINCT county_fips_2022),
               count(DISTINCT county_fips_2020) FROM bridge_county_2020_2022 WHERE "State_Abbr" = 'CT'
    """).fetchall() == [(19, 169, 9, 8)]
    con.execute("CREATE MACRO initcap(s) AS s")
    codes = _duck_sql("county_codes").replace("first_value(", "first(")
    assert con.sql(f"""
        SELECT version, count(*) FILTER (WHERE code LIKE '09%'),
               count(*) FILTER (WHERE code IN ('02063', '02066')),
               count(*) FILTER (WHERE code = '02261')
        FROM ({codes}) GROUP BY version ORDER BY version
    """).fetchall() == [(2020, 8, 2, 0), (2022, 9, 2, 0)]
    assert con.sql("FROM county_pairs WHERE county_fips_2020 LIKE '02%' ORDER BY 1").fetchall() == [
        ("02063", "02063"),
        ("02066", "02066"),
    ]


def test_partial_reporting_does_not_turn_a_split_region_into_a_single_county():
    con = with_counties(
        [
            {"State_Abbr": "CT", "county_fips_2022": code, "voters": 20}
            for code in ("09110", "09120", "09170")
        ]
    )
    con.execute(
        "UPDATE county_rows SET county_fips_2020 = CASE WHEN county_fips_2022 = '09110' THEN '09003' END"
    )
    load_bridge(con)
    assert con.sql(f"""
        SELECT county_fips_2022, county_fips_2020, eavs_regist_tot
        FROM ({_duck_sql("county_totals")}) ORDER BY 1
    """).fetchall() == [("09110", None, 20), ("09120", "09001", 20), ("09170", "09009", 20)]


def test_ct_budgets_do_not_duplicate_spending_or_guess_a_legacy_county():
    con = duckdb.connect()
    _add_macros(
        con, "unless", "few_answered", "material_blank", "budget_tier", "budget_rank", "code"
    )
    _load_duck(con, _budget_inputs())
    con.execute("""
        CREATE TABLE jurisdictions ("Year" INT, "State_Abbr" VARCHAR, county_fips_2020 VARCHAR,
          county_fips_2022 VARCHAR, eavs_row_id VARCHAR, regist_tot DOUBLE, wrong_row VARCHAR);
        INSERT INTO dim_county_2022 VALUES ('09110', 'Capitol'), ('09120', 'Greater Bridgeport');
        INSERT INTO general_government_spending ("Year", "State_Abbr", county_fips_2022, place_type, spending) VALUES (2024, 'CT', '09110', 'town', 100),
            (2024, 'CT', '09110', 'town', 50), (2024, 'CT', '09120', 'town', 42);
    """)
    load_bridge(con)
    assert con.sql(f"""
        SELECT county_fips_2022, county_fips_2020, election_spend_total_usd
        FROM ({_duck_sql("county_election_budgets_harmonized")})
        WHERE "State_Abbr" = 'CT' ORDER BY 1
    """).fetchall() == [("09110", None, 150), ("09120", "09001", 42)]


def test_presidential_checks_compare_towns_by_former_county(tmp_path):
    from test_survey_rules import broken_rules

    # Bethel and Bridgeport are in different regions but both belonged to Fairfield.
    change = """
        INSERT INTO survey_counts VALUES
          ('ct1', 2024, 'CT', 'Bethel', 2000, 500), ('ct2', 2024, 'CT', 'Bridgeport', 2000, 500),
          ('ct3', 2024, 'CT', 'Hartford', 2000, 1000), ('ct4', 2024, 'CT', 'Kent', 2000, 1000);
        INSERT INTO survey_place_codes VALUES
          ('ct1','0900104720','09190','09001'), ('ct2','0900108070','09120','09001'),
          ('ct3','0900337070','09110','09003'), ('ct4','0900540290','09160','09005');
        INSERT INTO presidential_votes VALUES
          (2024, '09001', 'CT', 990), (2024, '09003', 'CT', 990), (2024, '09005', 'CT', 990);
    """
    rules = {"survey_places.ballots_match_president", "survey_places.state_ballots_match_votes"}
    assert not rules.intersection(broken_rules(tmp_path, change))
    changed = change + "UPDATE presidential_votes SET votes = 1500 WHERE State_Abbr = 'CT'"
    found = broken_rules(tmp_path, changed)
    assert found["survey_places.ballots_match_president"] == 3
    assert found["survey_places.state_ballots_match_votes"] == 1
