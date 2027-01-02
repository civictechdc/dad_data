"""Guard historical county codes and split-mode precinct results through their real consumers."""

import duckdb
import pytest
from test_answer_tables import _duck_answer_sql, add_functions, answer_sql, answer_tables
from test_rates import NO_ERRORS

import answers


def test_shannon_code_uses_historical_override_even_when_name_differs() -> None:
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE survey_offices AS SELECT * FROM (VALUES
            (1, 'a', 2004, 'SD', '4611300000', 'SHANNON'),
            (2, 'b', 2004, 'MO', '2920300000', 'SHANNON COUNTY'),
            (3, 'c', 2004, 'SD', '46113', 'OTHER LABEL'),
            (4, 'd', 2014, 'SD', '46113', 'OTHER LABEL'),
            (5, 'e', 2016, 'SD', '46113', 'OTHER LABEL')
        ) s(line,eavs_row_id,"Year","State_Abbr","FIPSCode","Jurisdiction_Name");
    """)
    _bridge(con)
    assert con.sql("""
        SELECT "FIPSCode",county_fips_2022 FROM eavs_geo_bridge ORDER BY eavs_row_id
    """).fetchall() == [
        ("4611300000", "46102"),
        ("2920300000", "29203"),
        ("46113", "46102"),
        ("46113", "46102"),
        ("46113", "46113"),
    ]


def _bridge(con: duckdb.DuckDBPyConnection) -> None:
    add_functions(con, "county_key")
    con.execute("""
        CREATE TABLE counties ("State_Abbr" VARCHAR, county_key VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE ct_towns (town_fips_2020 VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE survey_final_answers (line INT, question VARCHAR, answer INT);
    """)
    con.execute(
        """
        CREATE TABLE survey_listed_places AS
        SELECT state_abbr AS "State_Abbr", jurisdiction_name AS name, min_year::INT AS first_year,
               max_year::INT AS last_year, canonical_geo_id AS place_id,
               county_fips_2020, county_fips_2022, geo_resolution
        FROM read_csv(?, all_varchar=true)
    """,
        [str(answers.ROOT / "answers/assets/historical_geo_overrides.csv")],
    )
    for name in ("survey_place_codes", "eavs_geo_bridge"):
        sql = (answers.ROOT / "sources" / f"{name}.sql").read_text()
        con.execute(f"CREATE TABLE {name} AS {sql}")


def test_maine_overrides_reach_offices_equipment_and_language_matches() -> None:
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE survey_offices AS SELECT * FROM (VALUES
            (1, 'a', 2024, 'ME', '2301955225', 'OLD ORCHARD BEACH'),
            (2, 'b', 2024, 'ME', '2303155085', 'OLD TOWN')
        ) s(line,eavs_row_id,"Year","State_Abbr","FIPSCode","Jurisdiction_Name")
    """)
    _bridge(con)
    con.execute("""
        CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat);
        CREATE MACRO regexp_match(s, pat) AS [nullif(regexp_extract(s, pat, 1), '')];
        ALTER TABLE ct_towns ADD COLUMN legacy_cousub_fips VARCHAR;
        ALTER TABLE ct_towns ADD COLUMN town_name VARCHAR;
        ALTER TABLE ct_towns ADD COLUMN planning_region_fips VARCHAR;
        CREATE TABLE mi_spending (place_id VARCHAR, place_name VARCHAR, county_fips_2022 VARCHAR, place_type VARCHAR);
        CREATE TABLE dim_state AS SELECT 'ME' AS "State_Abbr", '23' AS state_fips;
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES ('23019'), ('23031')) d(county_fips_2022);
        CREATE TABLE historical_places (canonical_geo_id VARCHAR, geo_resolution VARCHAR);
        CREATE TABLE census_places AS SELECT * FROM (VALUES
          ('2301955225', 'Old Town city', 'OLD'), ('2303155085', 'Old Orchard Beach town', 'OLDORCHARDBEACH'))
          c(place_id, place_name, place_key);
        CREATE TABLE vra_sec203 AS SELECT 2021 AS determination_year, 'MCD' AS level,
          'ME' AS "State_Abbr", 'OLD TOWN' AS place_name, 'test' AS language,
          '23019' AS county_fips_2020, '55225' AS town_code;
        CREATE TABLE verified_voting_equipment AS SELECT 2024 AS "Year",
          false AS verifier_has_paperless_dre, false AS verifier_has_standalone_paperless_dre,
          false AS verifier_has_hybrid_paperless_dre, NULL::VARCHAR AS verifier_dre_models, *
          FROM (VALUES ('2301955225', 'OLD TOWN'), ('2303155085', 'OLD ORCHARD BEACH'))
          t(fips_10_digit, verifier_jurisdiction);
        CREATE TABLE timeseries AS SELECT *, left("FIPSCode", 5) AS county_fips, 0 AS drenovvpat_use
          FROM survey_offices;
    """)
    numbers = answers.expand("{each number in timeseries: 100.0 AS $c}")
    con.execute(
        f"CREATE TABLE jurisdictions AS SELECT *, NULL::VARCHAR AS wrong_row, false AS registration_conflict, {numbers} FROM eavs_geo_bridge"
    )
    add_functions(
        con,
        "code",
        "place_key",
        "place_name",
        "reported",
        "unless",
        "vcu_admin_grain",
        "office_fips",
        "town_key",
        "town_code",
    )
    for name in (
        "dim_vcu_jurisdiction",
        "town_offices",
        "verified_voting_dre_audit_2024_jurisdiction",
        "language_coverage",
    ):
        sql = _duck_answer_sql(name).replace("first_value(", "first(")
        con.execute(f"CREATE TABLE {name} AS {sql}")
    assert con.sql("""
        SELECT a."Jurisdiction_Name", a."FIPSCode", d.canonical_geo_id, d.fips_10_digit, d.cousub_geoid_10,
               t.fips_10_digit, d.county_fips_2022, t.county_fips_2020, a.fips_10_digit,
               a.verifier_jurisdiction, d.vcu_admin_grain, l.level
        FROM town_offices t JOIN dim_vcu_jurisdiction d USING (canonical_geo_id)
        JOIN verified_voting_dre_audit_2024_jurisdiction a USING (eavs_row_id)
        JOIN language_coverage l USING (eavs_row_id)
        ORDER BY a.eavs_row_id
    """).fetchall() == [
        (
            "OLD ORCHARD BEACH",
            "2301955225",
            *["2303155085"] * 4,
            "23031",
            "23031",
            "2303155085",
            "OLD ORCHARD BEACH",
            "town",
            None,
        ),
        (
            "OLD TOWN",
            "2303155085",
            *["2301955225"] * 4,
            "23019",
            "23019",
            "2301955225",
            "OLD TOWN",
            "city",
            "mcd",
        ),
    ]


def test_ca_preserves_both_vote_modes_with_one_population_per_canonical_precinct() -> None:
    con = duckdb.connect()
    add_functions(con, "shared_race_list")
    con.execute("""
        CREATE TABLE precinct_releases AS SELECT 'combined' AS release, 'CA' AS "State_Abbr",
            'PASS' AS status, true AS has_files;
        CREATE TABLE raw_votes AS SELECT * FROM (VALUES (NULL, 32), ('A', 126)) t(sub,votes);
        -- answers/sources.json maps precinct_id_canonical to precinct and omits sub.
        CREATE TABLE precinct_crosswalk_2024 AS SELECT 2024 AS "Year", 'CA' AS "State_Abbr",
            '06001' AS county_fips_2022, '2024:CA:06001:1' AS precinct,
            true AS is_geographic_precinct, 'PASS' AS qa_status, votes AS votes_geographic_only,
            0 AS votes_non_geo_quarantined, false AS das_small_area_risk_flag,
            'spd15_1997' AS race_taxonomy_vintage FROM raw_votes;
        CREATE TABLE precinct_2024_expansion AS FROM precinct_crosswalk_2024 LIMIT 0;
        CREATE TABLE precinct_canonical_crosswalk AS FROM precinct_crosswalk_2024 LIMIT 0;
        CREATE TABLE precinct_areas AS SELECT 2024 AS "Year", 'CA' AS "State_Abbr", '06001' AS county_fips_2022,
            '0601' AS cd_geoid, '2024:CA:06001:1' AS precinct, 300 AS adults, false AS is_small, 'spd15_1997' AS race_vintage;
        CREATE TABLE county_districts AS SELECT 120 AS congress, '0601' AS cd_geoid, 'CA' AS "State_Abbr",
            '06001' AS county, 'block_vap_2020' AS weight_basis, false AS is_split, 1.0 AS share;
    """)
    for name in (
        "precinct_results",
        "precinct_quality",
        "precinct_districts",
        "precinct_county_districts",
        "district_precincts",
    ):
        con.execute(f"CREATE TABLE {name} AS {_duck_answer_sql(name)}")
    assert con.sql("SELECT votes_geographic_only FROM precinct_results").fetchall() == [(158,)]
    assert con.sql("SELECT precincts,votes,adults FROM district_precincts").fetchall() == [
        (1, 158, 300)
    ]
    con.execute(
        "UPDATE precinct_crosswalk_2024 SET qa_status = 'GATED' WHERE votes_geographic_only = 126"
    )
    con.execute(
        f"CREATE OR REPLACE TABLE precinct_results AS {_duck_answer_sql('precinct_results')}"
    )
    assert not con.sql(_duck_answer_sql("precinct_quality")).fetchall()


def test_nh_equipment_uses_corrected_code_for_both_city_fallbacks() -> None:
    con = duckdb.connect()
    con.execute("""
        CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat);
        CREATE MACRO regexp_match(s, pat) AS [nullif(regexp_extract(s, pat, 1), '')];
        CREATE TABLE timeseries AS
        SELECT 2024 AS "Year", 'NH' AS "State_Abbr", '33001' AS county_fips, 0 AS drenovvpat_use, *
        FROM (VALUES ('a','3300111115','CITY WARD 12'), ('b','3300122225','CITY NORTH'))
        t(eavs_row_id,"FIPSCode","Jurisdiction_Name");
        CREATE TABLE eavs_geo_bridge AS SELECT * FROM (VALUES
            ('a','3300133335'), ('b','3300144445')) b(eavs_row_id,canonical_geo_id);
        CREATE TABLE verified_voting_equipment AS
        SELECT 2024 AS "Year", false AS verifier_has_paperless_dre,
               false AS verifier_has_standalone_paperless_dre, false AS verifier_has_hybrid_paperless_dre,
               NULL::VARCHAR AS verifier_dre_models, 'CITY' AS verifier_jurisdiction, *
        FROM (VALUES ('3300111103'), ('3300122220'), ('3300133323'), ('3300144440')) e(fips_10_digit)
    """)
    add_functions(con, "office_fips", "town_key")
    sql = _duck_answer_sql("verified_voting_dre_audit_2024_jurisdiction")
    assert con.sql(f"""
        SELECT "FIPSCode", fips_10_digit, verifier_join_method FROM ({sql}) ORDER BY eavs_row_id
    """).fetchall() == [
        ("3300111115", "3300133323", "nh_ward_to_city_fallback"),
        ("3300122225", "3300144440", "nh_ward_to_city_fallback"),
    ]


def test_active_registration_conflict_stays_filed_but_out_of_town_and_state_counts() -> None:
    with answer_tables(
        [
            {"place": "0100100001", "regist_tot": 5031, "regist_actv": 5102, "turnout_tot": 4000},
            {
                "place": "0100100002",
                "regist_tot": 50000,
                "regist_actv": 50000,
                "turnout_tot": 30000,
            },
        ]
    ) as con:
        con.execute("""
            INSERT INTO corrections VALUES
              (2022, 'AL', NULL, '0100100001', '0100100001', 'row', 'size',
               'blank', 'regist_actv;regist_tot', NULL, 'CONFLICT');
            CREATE TABLE office_errors ("Year" INTEGER, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR,
                                        any_error BOOLEAN, registration_error BOOLEAN);
            UPDATE eavs_geo_bridge SET geo_resolution = 'municipality_single_county',
                                       county_fips_2022 = '01001';
        """)
        for table in ("jurisdictions", "state_rows", "state_unmarked_rows", "state_totals"):
            con.execute(f"CREATE OR REPLACE TABLE {table} AS {answer_sql(table)}")
        add_functions(con, "code", "reported", "office_fips")
        query = _duck_answer_sql("town_offices").replace("first_value(", "first(")
        # A correction is an inconsistency, not a missing answer. Both filed
        # values must survive the join used by survey_unanswered_numbers.
        assert con.sql("""
            SELECT j.regist_actv, j.regist_tot, j.voters
            FROM timeseries t JOIN jurisdictions j USING (eavs_row_id)
            WHERE t.regist_actv > t.regist_tot
        """).fetchall() == [(5102, 5031, 4000)]
        assert con.sql(
            f"SELECT eavs_regist_actv, eavs_regist_tot, eavs_turnout_tot FROM ({query}) ORDER BY canonical_geo_id"
        ).fetchall() == [(None, None, 4000), (50000, 50000, 30000)]
        # Both totals keep all ballots. Only the rate needs matched offices.
        for table in ("county_rows", "state_rows"):
            assert con.execute(
                f"SELECT sum(regist_actv), sum(regist_tot), sum(turnout_tot) FROM ({answer_sql(table)})"
            ).fetchone() == (50000, 50000, 34000)
        assert con.execute(
            "SELECT turnout_tot, regist_tot, turnout_rate FROM state_totals"
        ).fetchone() == (34000, 50000, pytest.approx(30000 / 50000))


def test_excluded_county_share_uses_registration_as_filed_before_masking() -> None:
    with answer_tables(
        [
            {"place": "0100100001", "regist_tot": 15000, "regist_actv": 15001, "turnout_tot": 8000},
            {
                "place": "0100100002",
                "regist_tot": 85000,
                "regist_actv": 80000,
                "turnout_tot": 50000,
            },
        ]
    ) as con:
        add_functions(con, "code", "weight", "partly_reported", "provisional_outcomes")
        con.execute(NO_ERRORS)
        con.execute("""
            ALTER TABLE office_errors ADD COLUMN any_error BOOLEAN;
            INSERT INTO office_errors ("Year", "State_Abbr", canonical_geo_id, any_error, registration_error)
            VALUES (2022, 'AL', '0100100001', true, true);
            ALTER TABLE split_cities ADD COLUMN total_is_off BOOLEAN;
            CREATE TABLE ct_county_shares (county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, counties INT);
            UPDATE jurisdictions SET county_fips_2022 = '01001', geo_resolution = 'municipality_single_county';
        """)
        con.execute(f"CREATE TABLE county_rows AS {answer_sql('county_rows')}")
        assert con.sql(f"""
            SELECT excluded_share, eavs_regist_tot FROM ({_duck_answer_sql("county_totals")})
        """).fetchall() == [(pytest.approx(0.15), 85000)]


def test_covered_state_leaves_out_counties_that_the_list_does_not_name() -> None:
    con = duckdb.connect()
    con.execute("""
        CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat);
        CREATE TABLE dim_state AS SELECT * FROM (VALUES ('CA', '06'), ('MI', '26'), ('WI', '55')) s("State_Abbr", state_fips);
        CREATE TABLE historical_places (canonical_geo_id VARCHAR, geo_resolution VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, share_of_people DOUBLE);
        CREATE TABLE vra_sec203 AS SELECT 2021 AS determination_year, * FROM (VALUES
            ('State', 'CA', NULL, NULL, 'California', 'Hispanic'),
            ('County', 'CA', '06073', NULL, 'San Diego County', 'Hispanic'),
            ('County', 'CA', '06073', NULL, 'San Diego County', 'Filipino'),
            ('MCD', 'MI', NULL, '16720', 'Clyde township', 'Hispanic'),
            ('MCD', 'MI', NULL, '27740', 'Fennville city', 'Hispanic'),
            ('MCD', 'WI', NULL, '53000', 'Milwaukee city', 'Hispanic')
        ) v(level, "State_Abbr", county_fips_2020, town_code, place_name, language);
        CREATE TABLE jurisdictions AS SELECT row_number() OVER () AS eavs_row_id, 'county' AS geo_resolution,
               county_fips_2022 AS county_fips_2020, "FIPSCode" AS canonical_geo_id, * FROM (VALUES
            (2024, 'CA', '0607300000', 'SAN DIEGO COUNTY', '06073', 100.0),
            (2024, 'CA', '0600300000', 'ALPINE COUNTY', '06003', 100.0),
            (2024, 'MI', '2600500000', 'ALLEGAN COUNTY', '26005', 100.0),
            (2024, 'WI', '5507953000', 'CITY OF MILWAUKEE', '55079', 75.0),
            (2024, 'WI', '5507984675', 'CITY OF WAUWATOSA', '55079', 25.0),
            (2020, 'CA', '0607300000', 'SAN DIEGO COUNTY', '06073', 100.0)
        ) j("Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name", county_fips_2022, regist_tot);
    """)
    add_functions(con, "code", "office_fips", "town_code", "share")
    for name in ("language_coverage", "county_language_help"):
        con.execute(f"CREATE TABLE {name} AS {_duck_answer_sql(name)}")
    assert con.sql("""
        SELECT county_fips_2022, vra_sec203_covered, vra_sec203_scope, vra_sec203_languages,
               vra_sec203_covered_places, vra_sec203_covered_mcd_count, vra_sec203_covered_vap_share
        FROM county_language_help ORDER BY county_fips_2022
    """).fetchall() == [
        ("06003", False, "none", None, None, 0, 0.0),
        ("06073", True, "county", "Filipino; Hispanic", None, 0, 1.0),
        ("26005", True, "mcd_subset", "Hispanic", "Clyde township; Fennville city", 2, None),
        ("55079", True, "mcd_subset", "Hispanic", "Milwaukee city", 1, 0.75),
    ]
