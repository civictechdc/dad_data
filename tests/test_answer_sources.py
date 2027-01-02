"""Source-specific corrections, coverage and answer parity checks."""

import json

import duckdb
import pytest
from test_answer_tables import _duck_answer_sql, add_functions, answer_sql, answer_tables

import answers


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


def test_overlapping_notice_reasons_cannot_supply_a_share_or_ranking():
    con = duckdb.connect()
    add_functions(con, "unless")
    con.execute("""
      CREATE MACRO regexp_like(s, p) AS regexp_matches(s, p);
      CREATE TABLE jurisdictions ("Year" INT, "State_Abbr" VARCHAR, wrong_state VARCHAR);
      CREATE TABLE notice_reason_shares AS SELECT 2024 AS "Year", 'OK' AS "State_Abbr", reason_key,
        CAST(share AS DOUBLE) AS share_of_notices, true AS meets_coverage_threshold
      FROM (VALUES ('moved', 0.72460081506), ('other', 0.4)) r(reason_key, share)
    """)
    reasons = answer_sql("notice_reasons").replace("first_value(", "first(")
    assert con.execute(reasons).fetchall() == [(2024, "OK", None, None, None)]
    # A one-ULP overshoot retains the ranking and reports a bounded share.
    for moved in (0.6, 0.6000000000000002):
        con.execute(
            "UPDATE notice_reason_shares SET share_of_notices = ? WHERE reason_key = 'moved'",
            [moved],
        )
        assert con.execute(reasons).fetchall() == [(2024, "OK", 1, "moved", moved)]
    con.execute(
        "UPDATE notice_reason_shares SET share_of_notices = 0.600000000002 WHERE reason_key = 'moved'"
    )
    assert con.execute(reasons).fetchall() == [(2024, "OK", None, None, None)]


def test_a_state_says_that_one_of_its_overseas_numbers_is_left_out() -> None:
    con = answer_tables([{"place": "01001", "regist_tot": 1000, "trans_tot": 30, "rej_tot": 2}])
    wrong = "SELECT is_overseas_wrong FROM state_totals"
    assert con.execute(wrong).fetchall() == [(False,)]
    con.execute("""INSERT INTO corrections ("Year", "State_Abbr", canonical_geo_id, level, action, columns)
      VALUES (2022, 'AL', 'AL', 'state_total', 'blank', 'mail_trans_tot;rej_tot')""")
    for name in ("jurisdictions", "state_rows", "state_unmarked_rows", "state_totals"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {answer_sql(name)}")
    assert con.execute(wrong).fetchall() == [(True,)]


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
        CREATE TABLE state_turnout ("Year" INT, "State_Abbr" VARCHAR, ballots_counted DOUBLE, is_count_doubtful BOOLEAN, eligible_citizens DOUBLE, turnout_rate DOUBLE, voting_age_people DOUBLE, voting_age_turnout_rate DOUBLE, barred_by_felony DOUBLE, top_office_votes DOUBLE);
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
          sdr_tot DOUBLE, sdr_share_of_turnout DOUBLE, sdr_election_day_share DOUBLE, sdr_non_election_day_share DOUBLE, sdr_rate_exceeds_one_flag BOOLEAN); CREATE TABLE state_survey_counts AS FROM state_survey_ratios;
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


def test_eric_registration_discrepancy_preserves_filed_counts_and_missing_data():
    path = answers.ROOT / "sources" / "eric_exit_registration.json"
    contract = json.loads(path.read_text())
    fields = {p["name"]: p.get("transformLogic") for p in contract["schema"][0]["properties"]}
    con = duckdb.connect()
    con.execute("CREATE MACRO whole(x) AS CAST(x AS BIGINT)")
    assert con.sql(f"""
        SELECT {fields["active_voters"]}, {fields["inactive_voters"]},
               {fields["total_voters"]}, {fields["registration_parts_disagree"]}
        FROM (VALUES ('100','20','133'), ('100','20','120'), ('100',NULL,'120'))
          raw(active_registered, inactive_registered, total_registered)
    """).fetchall() == [(100, 20, 133, True), (100, 20, 120, False), (100, None, 120, None)]
