"""District CVR selection, allocation and disclosure checks."""

import duckdb
from test_silver_gold_wave_g2 import _add_functions, _duck_sql


def _build_mart8_cvr_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    _add_functions(con, "unless", "steady", "code", "share")
    con.execute("""
        CREATE TABLE dim_state (state_fips VARCHAR, "State_Abbr" VARCHAR);
        INSERT INTO dim_state VALUES
            ('02', 'AK'), ('12', 'FL'), ('24', 'MD'), ('48', 'TX');

        CREATE TABLE county_codes (version BIGINT, "State_Abbr" VARCHAR, code VARCHAR, county_name VARCHAR);
        INSERT INTO county_codes VALUES
            (2022, 'TX', '48201', 'Harris County'),
            (2022, 'TX', '48337', 'Montague County'),
            (2022, 'MD', '24001', 'Allegany County'),
            (2022, 'FL', '12005', 'Bay County');

        CREATE TABLE ballots_by_contest ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, under DOUBLE, over DOUBLE, exhausted DOUBLE);
        -- Legacy statewide Alaska record in 2020 blocks Silver AK 2020 county rows.
        INSERT INTO ballots_by_contest VALUES (2020, 'AK', NULL, 300000.0, 2000.0, 500.0, NULL);

        CREATE TABLE nv_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, under DOUBLE, over DOUBLE, residual DOUBLE);
        CREATE TABLE nyc_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, residual DOUBLE);
        CREATE TABLE ga_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, residual DOUBLE);
        CREATE TABLE dane_wi_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, under DOUBLE, over DOUBLE, residual DOUBLE);

        CREATE TABLE kuriwaki_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, county_name VARCHAR, ballots DOUBLE, under DOUBLE, over DOUBLE, residual DOUBLE);
        -- Legacy county record for Harris County TX (48201) in 2020 blocks Silver 48201 2020.
        INSERT INTO kuriwaki_ballots VALUES (2020, 'TX', '48201', 'Harris County', 100000.0, 1000.0, 100.0, 1100.0);

        CREATE TABLE silver_cvr_county_forensics_rollup (
            "Year" BIGINT, "State_Abbr" VARCHAR, geo_code VARCHAR, election_type VARCHAR, trust_lane VARCHAR,
            county_fips_2022 VARCHAR, geo_grain VARCHAR, source_trust VARCHAR, reconciled_vs_official BOOLEAN,
            canonical_source_group VARCHAR, residual_reporting_mode VARCHAR, cvr_contest_scope VARCHAR,
            partial_cvr_coverage BOOLEAN, all_contests_ballot_evaluations DOUBLE,
            all_contests_undervotes DOUBLE, all_contests_overvotes DOUBLE, all_contests_residual_votes DOUBLE,
            reconciliation_grade VARCHAR
        );
        INSERT INTO silver_cvr_county_forensics_rollup VALUES
            -- ADMITTED 1: Official reconciled separable_explicit general county CVR (MD 24001, 2024).
            (2024, 'MD', '24001', 'general', 'official', '24001', 'county', 'official_or_primary', true, 'tier4_serp_md', 'separable_explicit', 'all', false, 20000.0, 1800.0, 200.0, 2000.0, 'reconciled_strict_1pct'),
            -- ADMITTED 2: Official reconciled combined_residual_only general county CVR (FL 12005, 2022) -> under/over MUST be NULL.
            (2022, 'FL', '12005', 'general', 'official', '12005', 'county', 'official_or_primary', true, 'tier22b_fl', 'combined_residual_only', 'all_contests', false, 15000.0, 0.0, 0.0, 900.0, 'reconciled_within_5pct'),
            -- ADMITTED 2b: Genuine zero-overvote separable_explicit Silver county (FL 12063, 2022) sharing FL-02 with combined_residual_only 12005.
            (2022, 'FL', '12063', 'general', 'official', '12063', 'county', 'official_or_primary', true, 'tier22b_fl', 'separable_explicit', 'all', false, 5000.0, 300.0, 0.0, 300.0, 'reconciled_strict_1pct'),
            -- ADMITTED 3: Official reconciled 2020 TX Montague (48337) in same district as Kuriwaki Harris (48201) -> mixed scope!
            (2020, 'TX', '48337', 'general', 'official', '48337', 'county', 'official_or_primary', true, 'tier27_tx', 'separable_explicit', 'all', false, 10000.0, 450.0, 50.0, 500.0, 'reconciled_strict_1pct'),
            -- ADMITTED 4: Official reconciled 2026 MD 24001 with top_federal_only scope -> maps to CD120.
            (2026, 'MD', '24001', 'general', 'official', '24001', 'county', 'official_or_primary', true, 'tier4_serp_md', 'separable_explicit', 'top_federal_only', false, 12000.0, 500.0, 100.0, 600.0, 'reconciled_strict_1pct'),
            -- REJECTED (anti-join county): 2020 TX 48201 already in kuriwaki_ballots.
            (2020, 'TX', '48201', 'general', 'official', '48201', 'county', 'official_or_primary', true, 'dup_tx', 'separable_explicit', 'all', false, 99999.0, 900.0, 99.0, 999.0, 'reconciled_strict_1pct'),
            -- REJECTED (anti-join state): 2020 AK county blocked by statewide ak_cvr.
            (2020, 'AK', '02020', 'general', 'official', '02020', 'county', 'official_or_primary', true, 'dup_ak', 'separable_explicit', 'all', false, 50000.0, 400.0, 100.0, 500.0, 'reconciled_strict_1pct'),
            -- REJECTED: third_party_mirror.
            (2024, 'MD', '24003', 'general', 'third_party_mirror', '24003', 'county', 'unverified_third_party_mirror', true, 'mirror', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: partial_cvr_coverage = true.
            (2024, 'MD', '24005', 'general', 'official', '24005', 'county', 'official_or_primary', true, 'part', 'separable_explicit', 'all', true, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: reconciliation_grade = overcount_quarantined.
            (2024, 'MD', '24009', 'general', 'official', '24009', 'county', 'official_or_primary', true, 'over', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'overcount_quarantined'),
            -- REJECTED: residual_reporting_mode = candidate_selections_only.
            (2024, 'MD', '24011', 'general', 'official', '24011', 'county', 'official_or_primary', true, 'cand', 'candidate_selections_only', 'all', false, 10000.0, NULL, NULL, 0.0, 'reconciled_strict_1pct'),
            -- REJECTED: odd year (2023).
            (2023, 'MD', '24013', 'general', 'official', '24013', 'county', 'official_or_primary', true, 'odd', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: non-general election (primary).
            (2024, 'MD', '24015', 'primary', 'official', '24015', 'county', 'official_or_primary', true, 'prim', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: non-county geo_grain ('city').
            (2024, 'MD', 'CITY:1', 'general', 'official', '24017', 'city', 'official_or_primary', true, 'city', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: scope = 'recount'.
            (2024, 'MD', '24019', 'general', 'official', '24019', 'county', 'official_or_primary', true, 'rec', 'separable_explicit', 'recount', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct');

        CREATE TABLE county_districts (
            congress BIGINT, cd_geoid VARCHAR, "State_Abbr" VARCHAR, county VARCHAR,
            weight_basis VARCHAR, weight DOUBLE, is_split BOOLEAN, share DOUBLE, is_whole_state BOOLEAN
        );
        INSERT INTO county_districts VALUES
            (118, '0200', 'AK', '02020', 'statewide_at_large', 1.0, false, 1.0, true),
            (118, '1202', 'FL', '12005', 'block_vap_2020', 60.0, false, 1.0, false),
            (118, '1202', 'FL', '12063', 'block_vap_2020', 40.0, false, 1.0, false),
            (119, '1202', 'FL', '12005', 'block_vap_2020', 100.0, false, 1.0, false),
            (120, '1202', 'FL', '12005', 'block_vap_2020', 100.0, false, 1.0, false),
            (118, '2406', 'MD', '24001', 'block_vap_2020', 100.0, false, 1.0, false),
            (119, '2406', 'MD', '24001', 'block_vap_2020', 100.0, false, 1.0, false),
            (120, '2406', 'MD', '24001', 'block_vap_2020', 100.0, false, 1.0, false),
            (118, '4813', 'TX', '48201', 'block_vap_2020', 60.0, false, 1.0, false),
            (118, '4813', 'TX', '48337', 'block_vap_2020', 40.0, false, 1.0, false);

        CREATE TABLE district_rates (cd_geoid VARCHAR);
    """)
    return con


def test_wave_g2b_selective_admission_antijoin_scope_and_congress_guard() -> None:
    """Verify ballot_records.sql + district_ballot_records.sql admission, dedup, scope, and CD120 guard."""
    con = _build_mart8_cvr_db()
    con.execute(f"CREATE TABLE ballot_records AS {_duck_sql('ballot_records')}")
    br = {
        (r[1], r[2], r[3]): {
            "ballots": r[4],
            "under": r[5],
            "over": r[6],
            "residual": r[7],
            "sources": r[10],
            "scopes": r[11],
        }
        for r in con.execute("SELECT * FROM ballot_records").fetchall()
    }
    # Exactly 7 place-years: legacy AK 2020, legacy TX 48201 2020, + 5 admitted Silver county-years.
    assert set(br) == {
        (2020, "AK", "AK"),
        (2020, "TX", "48201"),
        (2020, "TX", "48337"),
        (2022, "FL", "12005"),
        (2022, "FL", "12063"),
        (2024, "MD", "24001"),
        (2026, "MD", "24001"),
    }
    # Anti-join kept legacy Kuriwaki 48201 untouched and blocked AK 02020.
    assert br[(2020, "TX", "48201")]["sources"] == ["kuriwaki_2020"]
    assert br[(2020, "TX", "48201")]["ballots"] == 100000.0
    assert br[(2020, "TX", "48201")]["scopes"] == ["top_federal_only"]
    # separable_explicit preserves under/over (including genuine over=0); combined_residual_only masks under/over to NULL.
    assert br[(2024, "MD", "24001")]["under"] == 1800.0
    assert br[(2024, "MD", "24001")]["over"] == 200.0
    assert br[(2024, "MD", "24001")]["sources"] == ["silver_official_tier4_serp_md"]
    assert br[(2022, "FL", "12063")]["under"] == 300.0
    assert br[(2022, "FL", "12063")]["over"] == 0.0
    assert br[(2022, "FL", "12063")]["residual"] == 300.0
    assert br[(2022, "FL", "12005")]["under"] is None
    assert br[(2022, "FL", "12005")]["over"] is None
    assert br[(2022, "FL", "12005")]["residual"] == 900.0

    con.execute(f"CREATE TABLE district_ballot_records AS {_duck_sql('district_ballot_records')}")
    dbr = {
        (r[0], r[2]): {
            "congress": r[1],
            "under": r[15],
            "over": r[16],
            "residual": r[17],
            "sources": r[22],
            "scope": r[23],
        }
        for r in con.execute("SELECT * FROM district_ballot_records").fetchall()
    }
    # Active-cycle Congress routing: 2022 -> 118 (not 119/120), 2024 -> 119 (not 120), 2026 -> 120.
    assert dbr[(2022, "1202")]["congress"] == 118
    assert dbr[(2024, "2406")]["congress"] == 119
    assert dbr[(2026, "2406")]["congress"] == 120
    assert all(row["congress"] < 120 for (year, _), row in dbr.items() if year < 2026)

    # Generalized cvr_contest_scope: all_contests, mixed (kuriwaki + silver), and Silver top_federal_only.
    assert dbr[(2024, "2406")]["scope"] == "all_contests"
    assert dbr[(2020, "4813")]["scope"] == "mixed"
    assert dbr[(2026, "2406")]["scope"] == "top_federal_only"
    # District combining separable_explicit (12063) + combined_residual_only (12005) masks under/over to NULL while summing residual.
    assert dbr[(2022, "1202")]["under"] is None
    assert dbr[(2022, "1202")]["over"] is None
    assert dbr[(2022, "1202")]["residual"] == 1200.0


def test_district_cannot_reveal_a_small_county_by_subtraction() -> None:
    con = _build_mart8_cvr_db()
    for under, over, residual in (
        (450, 1, 451),
        (None, None, 451),
        (2, 1, 3),
        (11, 1, 12),
        (12, 1, 13),
        (None, None, None),
    ):
        con.execute(
            """
            UPDATE silver_cvr_county_forensics_rollup SET all_contests_undervotes = ?,
                all_contests_overvotes = ?, all_contests_residual_votes = ?
            WHERE geo_code = '48337'
        """,
            [under, over, residual],
        )
        con.execute(f"CREATE OR REPLACE TABLE ballot_records AS {_duck_sql('ballot_records')}")
        # The other county has 100 overvotes. Showing 101 would reveal the 1.
        # Hidden residual <= 12 (including exact-pin 12) must be masked; 13 stays visible.
        expected_residual = 1100 + residual if residual is not None and residual > 12 else None
        assert con.sql(f"""
            SELECT cvr_overvotes, cvr_undervotes, cvr_residual_votes, has_hidden_overvotes
            FROM ({_duck_sql("district_ballot_records")}) WHERE cd_geoid = '4813'
        """).fetchall() == [(None, None, expected_residual, True)]


def test_ranked_only_county_does_not_widen_general_contest_scope() -> None:
    con = _build_mart8_cvr_db()
    con.execute(f"CREATE TABLE ballot_records AS {_duck_sql('ballot_records')}")
    # Harris has federal contests. Give Montague ranked ballots only, with a different scope.
    con.execute("""
        UPDATE ballot_records SET ballots = NULL, under = NULL, over = NULL, residual = NULL,
            ranked_ballots = 1000, exhausted = 25 WHERE place = '48337'
    """)
    assert con.execute(f"""
        SELECT cvr_contest_scope, cvr_ballot_contest_evaluations, cvr_rcv_ballots_cast,
               cvr_rcv_exhausted_ballots, cvr_observed_vap_share
        FROM ({_duck_sql("district_ballot_records")}) WHERE cd_geoid = '4813'
    """).fetchall() == [("top_federal_only", 100000, 1000, 25, 0.6)]


def _build_ballot_tables(con: duckdb.DuckDBPyConnection) -> None:
    for name in ("county_districts", "ballot_records", "district_ballot_records"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {_duck_sql(name)}")


def test_overlapping_county_and_direct_cvr_use_one_grain_per_measure() -> None:
    """Hennepin covers 75% of MN-05's adults. Anoka has no records in either year."""
    con = _build_mart8_cvr_db()
    con.execute("""
        INSERT INTO dim_state VALUES ('27', 'MN');
        CREATE TABLE county_district_people AS
        SELECT 'MN' AS "State_Abbr", * FROM
          (VALUES (118), (119)) c(congress) CROSS JOIN (VALUES
            ('27053', '2705', 300000, 0.6), ('27053', '2703', 200000, 0.4),
            ('27003', '2705', 100000, 0.5), ('27003', '2706', 100000, 0.5)
          ) p(county_fips_2022, cd_geoid, adults, share_of_adults);
        INSERT INTO ballots_by_contest VALUES
            (2022, 'MN', NULL, 100000, 1000, 100, 5000),
            (2024, 'MN', NULL, 100000, 1000, 100, 5000);
        INSERT INTO silver_cvr_county_forensics_rollup VALUES
            (2024, 'MN', '27053', 'general', 'official', '27053', 'county', 'official_or_primary',
             true, 'mn_hennepin', 'separable_explicit', 'all', false, 500000, 4000, 1000, 5000,
             'reconciled_strict_1pct');
    """)
    _build_ballot_tables(con)
    direct, overlap = (
        con.sql("""
        SELECT * FROM district_ballot_records WHERE cd_geoid = '2705' ORDER BY "Year"
    """)
        .to_arrow_table()
        .to_pylist()
    )
    assert (direct["Year"], direct["congress"], direct["cd_aggregation_grain"]) == (
        2022,
        118,
        "precinct",
    )
    assert direct["cvr_observed_vap_share"] == 1
    assert direct["cvr_ballot_contest_evaluations"] == 100000
    assert direct["cvr_residual_votes"] == 1100
    assert direct["cvr_sources"] == "minneapolis_rcv_cvr"

    assert (overlap["Year"], overlap["congress"], overlap["cd_aggregation_grain"]) == (
        2024,
        119,
        "county",
    )
    assert overlap["cvr_observed_vap_share"] == 0.75
    assert overlap["exact_share"] == 0
    assert overlap["requires_manski_bounds"] is True
    assert overlap["cvr_ballot_contest_evaluations"] == 300000
    assert overlap["cvr_undervotes"] == 2400
    assert overlap["cvr_overvotes"] == 600
    assert overlap["cvr_residual_votes"] == 3000
    assert overlap["cvr_residual_vote_rate"] == 0.01
    assert overlap["cvr_sources"] == "minneapolis_rcv_cvr;silver_official_mn_hennepin"
    for row in (direct, overlap):
        assert row["cvr_rcv_ballots_cast"] == 100000
        assert row["cvr_rcv_exhausted_ballots"] == 5000
        assert row["cvr_rcv_exhaustion_rate"] == 0.05

    # With no map, the fallback must not add the overlapping district back in.
    con.execute("DELETE FROM county_districts")
    assert con.execute(f"""
        SELECT congress, cd_aggregation_grain, cvr_ballot_contest_evaluations, cvr_rcv_exhausted_ballots
        FROM ({_duck_sql("district_ballot_records")}) WHERE "Year" = 2024 AND cd_geoid = '2700'
    """).fetchall() == [(0, "state_fallback", 500000, 5000)]


def test_official_state_cvrs_route_only_to_at_large_districts() -> None:
    con = _build_mart8_cvr_db()
    con.execute("""
        CREATE TABLE county_district_people AS
        SELECT 119 AS congress, 100.0 AS adults, 1.0 AS share_of_adults, * FROM (VALUES
            ('AK', '02020', '0200'), ('DC', '11001', '1198'), ('DE', '10001', '1000'),
            ('DE', '10003', '1000'), ('ND', '38017', '3800'), ('SD', '46099', '4600'),
            ('VT', '50007', '5000'), ('WY', '56021', '5600'),
            ('RI', '44001', '4401'), ('RI', '44003', '4402')
        ) p("State_Abbr", county_fips_2022, cd_geoid);
        INSERT INTO kuriwaki_ballots VALUES
            (2020, 'DC', NULL, 'Statewide', 800, 5, 1, 6),
            (2020, 'RI', NULL, 'Statewide', 900, 7, 1, 8);
        INSERT INTO silver_cvr_county_forensics_rollup
        SELECT yr, st, 'STATE:' || st, 'general', 'official', NULL, 'state', 'official_or_primary',
               true, 'statewide', CASE WHEN st = 'DE' THEN 'combined_residual_only'
                    ELSE 'separable_explicit' END, 'all', false, 10000, 89, 11, 100, 'reconciled_strict_1pct'
        FROM (
          SELECT DISTINCT 2024 AS yr, "State_Abbr" AS st FROM county_district_people
          UNION ALL
          SELECT 2020, st FROM (VALUES ('AK'), ('DC'), ('RI')) legacy(st)
        ) candidates;
    """)
    _build_ballot_tables(con)
    assert con.execute("""
        SELECT "State_Abbr", place, ballots, sources FROM ballot_records
        WHERE kind = 'state' AND "Year" = 2020 ORDER BY 1
    """).fetchall() == [
        ("AK", "AK", 300000, ["ak_cvr"]),
        ("DC", "DC", 800, ["kuriwaki_2020"]),
        ("RI", "RI", 900, ["kuriwaki_2020"]),
    ]
    assert con.execute("""
        SELECT place, under, over, residual FROM ballot_records
        WHERE kind = 'state' AND "Year" = 2024 AND place IN ('DE', 'VT') ORDER BY 1
    """).fetchall() == [("DE", None, None, 100), ("VT", 89, 11, 100)]
    at_large = ["0200", "1000", "1198", "3800", "4600", "5000", "5600"]
    assert con.execute("""
        SELECT cd_geoid, cd_aggregation_grain, cvr_observed_vap_share,
               cvr_ballot_contest_evaluations, cvr_undervotes, cvr_overvotes, cvr_residual_votes
        FROM district_ballot_records ORDER BY cd_geoid
    """).fetchall() == [
        (
            cd,
            "statewide_at_large",
            1,
            10000,
            None if cd == "1000" else 89,
            None if cd == "1000" else 11,
            100,
        )
        for cd in at_large
    ]


def test_ineligible_state_cvrs_cannot_enter_ballot_records() -> None:
    con = _build_mart8_cvr_db()
    # Vary one guard at a time. A mislabeled lane or source alone must block admission.
    changes = (
        "true AS partial_cvr_coverage",
        "NULL AS partial_cvr_coverage",
        "'candidate_selections_only' AS residual_reporting_mode",
        "false AS reconciled_vs_official",
        "'unbenchmarked' AS reconciliation_grade",
        "'third_party_mirror' AS trust_lane",
        "'civic_reference' AS trust_lane",
        "'civic_or_academic_reference' AS source_trust",
        "'unverified_third_party_mirror' AS source_trust",
        "'primary' AS election_type",
    )
    for change in changes:
        con.execute(f"""
            INSERT INTO silver_cvr_county_forensics_rollup
            SELECT * REPLACE ('VT' AS "State_Abbr", 'STATE:VT' AS geo_code, 'state' AS geo_grain,
                              NULL AS county_fips_2022, {change})
            FROM silver_cvr_county_forensics_rollup WHERE "Year" = 2024 AND geo_code = '24001'
        """)
    assert con.execute("""
        SELECT count(*) FROM silver_cvr_county_forensics_rollup WHERE geo_grain = 'state'
    """).fetchone() == (len(changes),)
    assert con.execute(f"""
        SELECT "Year", place FROM ({_duck_sql("ballot_records")}) WHERE kind = 'state'
    """).fetchall() == [(2020, "AK")]
