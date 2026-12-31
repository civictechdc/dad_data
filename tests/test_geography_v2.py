"""Guard historical county codes and split-mode precinct results through their real consumers."""

import duckdb
from test_answer_tables import _duck_answer_sql, add_functions

import answers


def test_shannon_code_uses_historical_override_even_when_name_differs() -> None:
    con = duckdb.connect()
    add_functions(con, "county_key")
    con.execute("""
        CREATE TABLE survey_offices AS SELECT * FROM (VALUES
            (1, 'a', 2004, 'SD', '4611300000', 'SHANNON'),
            (2, 'b', 2004, 'MO', '2920300000', 'SHANNON COUNTY'),
            (3, 'c', 2004, 'SD', '46113', 'OTHER LABEL'),
            (4, 'd', 2014, 'SD', '46113', 'OTHER LABEL'),
            (5, 'e', 2016, 'SD', '46113', 'OTHER LABEL')
        ) s(line,eavs_row_id,"Year","State_Abbr","FIPSCode","Jurisdiction_Name");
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
    assert con.sql("""
        SELECT "FIPSCode",county_fips_2022 FROM eavs_geo_bridge ORDER BY eavs_row_id
    """).fetchall() == [
        ("4611300000", "46102"),
        ("2920300000", "29203"),
        ("46113", "46102"),
        ("46113", "46102"),
        ("46113", "46113"),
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
        CREATE TABLE precinct_districts AS SELECT 2024 AS "Year",120 AS congress, '0601' AS cd_geoid,
            '2024:CA:06001:1' AS precinct, 300 AS adults, false AS is_small, 'spd15_1997' AS race_vintage;
        CREATE TABLE precinct_county_districts AS SELECT 2024 AS "Year",120 AS congress,
            '0601' AS cd_geoid, true AS is_complete;
        CREATE TABLE precinct_areas ("Year" INT, county_fips_2022 VARCHAR, adults INT, race_vintage VARCHAR);
        CREATE TABLE county_districts (congress INT, cd_geoid VARCHAR, county VARCHAR, weight_basis VARCHAR)
    """)
    for name in ("precinct_results", "precinct_quality", "district_precincts"):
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
