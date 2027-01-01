"""Regression tests for Spine S2 congressional district rollups and Manski bounds (dd-ns9e).

Pure DuckDB verification over `answers/tables/{dim_state,districts,dim_cd_*,district_rates,mart_8_cd_rollups_cvr_forensics}.sql`:
- 435 voting House seats + 6 non-voting delegate districts across CD-118/119/120
- Direct sub-county VCU-to-CD aggregation for New England (CT/MA/ME/NH/RI) + WI towns
- County-reporting fallback for non-VCU states (e.g. Nebraska 'NE')
- Verified-zero (d=0, y=0) and valid-skip (d=0, y=NULL) WI-07 Manski bound guard
- Negative controls: all-zero district (no NaN), contradictory (d=0, y>0), genuinely missing VCU
"""

from __future__ import annotations

import json
import math
import re

import duckdb
import pytest

import answers


def _duck_sql(name: str) -> str:
    sql = answers.expand((answers.ROOT / "answers" / "tables" / f"{name}.sql").read_text())
    sql = re.sub(r"(\w+_value\(\w+)\) IGNORE NULLS", r"\1 IGNORE NULLS)", sql)
    sql = re.sub(r"\bcolumn([1-9]\d*)\b", lambda m: f"col{int(m.group(1)) - 1}", sql)
    return (
        sql.replace("LEFT ANTI JOIN", "ANTI JOIN")
        .replace("* EXCEPT", "* EXCLUDE")
        .replace(" EXCEPT (", " EXCLUDE (")
        .replace("array_has_any(", "list_has_any(")
        .replace("make_array(", "list_value(")
    )


def _add_functions(con: duckdb.DuckDBPyConnection, *names: str) -> None:
    for name in names:
        function = json.loads((answers.ROOT / "functions" / name / "function.json").read_text())
        given = ", ".join(argument["name"] for argument in function["arguments"])
        con.execute(f"CREATE MACRO {name}({given}) AS {function['expression']}")


def _build_district_rate_db() -> duckdb.DuckDBPyConnection:
    """Create a minimal DuckDB schema with all inputs required by `district_rates.sql`."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    functions = "unless steady code share few_answered provisional_outcomes impossible_mail counted_as_sent mail_rejections_unsure"
    _add_functions(con, *functions.split())

    kinds = {"number": "DOUBLE", "year": "BIGINT"}
    j_cols = {
        c: kinds.get(k, "VARCHAR") for c, k in answers.SOURCES["timeseries"]["columns"].items()
    }
    j_cols |= {
        "county_fips_2022": "VARCHAR",
        "canonical_geo_id": "VARCHAR",
        "geo_resolution": "VARCHAR",
        "wrong_row": "VARCHAR",
        "registration_conflict": "BOOLEAN",
    }
    j_defs = ", ".join(f'"{c}" {k}' for c, k in j_cols.items())
    con.execute(f"""
        CREATE TABLE jurisdictions ({j_defs});
        CREATE TABLE county_totals (
            "Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR,
            eavs_turnout_tot DOUBLE, eavs_regist_tot DOUBLE,
            eavs_mail_ret DOUBLE, eavs_mail_rej_tot DOUBLE,
            prov_outcomes DOUBLE, prov_outcomes_rejected DOUBLE, eavs_remov_tot DOUBLE,
            eavs_mail_trans_tot DOUBLE, eavs_mail_count DOUBLE, eavs_turnout_mail DOUBLE,
            excluded_share DOUBLE DEFAULT 0.0
        );
        CREATE VIEW county_rates AS SELECT "Year", "State_Abbr", county_fips_2022, 'mail' AS topic, 'rejected' AS rate,
            eavs_mail_rej_tot AS part, eavs_mail_ret AS whole FROM county_totals;
        CREATE TABLE state_rows (
            "Year" BIGINT, "State_Abbr" VARCHAR, voters DOUBLE,
            turnout_tot DOUBLE, regist_tot DOUBLE,
            mail_trans_tot DOUBLE, mail_ret DOUBLE, mail_count DOUBLE, mail_rej_tot DOUBLE, turnout_mail DOUBLE,
            prov_tot DOUBLE, prov_countfull DOUBLE, prov_countpart DOUBLE,
            prov_rej DOUBLE, prov_oth DOUBLE, remov_tot DOUBLE
        );
        CREATE VIEW state_unmarked_rows AS FROM state_rows;
        CREATE TABLE office_errors (
            "Year" BIGINT, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR, fips_10_digit VARCHAR,
            registration_error BOOLEAN, mail_swap BOOLEAN, turnout_error BOOLEAN
        );
        CREATE TABLE county_errors (
            "Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR,
            registration_error BOOLEAN, mail_swap BOOLEAN, turnout_error BOOLEAN
        );
        CREATE TABLE state_errors (
            "Year" BIGINT, "State_Abbr" VARCHAR,
            turnout_error BOOLEAN, mail_swap BOOLEAN,
            zero_mail_rejections BOOLEAN, zero_removals BOOLEAN
        );
        CREATE TABLE county_districts (
            congress BIGINT, cd_geoid VARCHAR, "State_Abbr" VARCHAR,
            county VARCHAR, weight_basis VARCHAR, share DOUBLE,
            weight DOUBLE, is_split BOOLEAN, is_whole_state BOOLEAN
        );
        CREATE TABLE precinct_county_districts (
            "Year" BIGINT, congress BIGINT, cd_geoid VARCHAR,
            county VARCHAR, weight DOUBLE, share DOUBLE,
            is_split BOOLEAN, is_complete BOOLEAN
        );
        CREATE TABLE town_districts (
            "Year" BIGINT, congress BIGINT, canonical_geo_id VARCHAR,
            cd_geoid VARCHAR, adults DOUBLE, share DOUBLE,
            is_split BOOLEAN, is_small BOOLEAN
        );
    """)
    return con


def test_active_congressional_spine_has_435_voting_and_6_delegate_seats() -> None:
    """dim_cd_{118,119,120} match 435 voting seats + 6 delegates with zero duplicate GEOIDs."""
    con = duckdb.connect(config={"threads": 1})
    con.execute(f"CREATE TABLE dim_state AS {_duck_sql('dim_state')}")
    con.execute(f"CREATE TABLE districts AS {_duck_sql('districts')}")

    for congress in (118, 119, 120):
        table = f"dim_cd_{congress}"
        con.execute(f"CREATE TABLE {table} AS {_duck_sql(table)}")
        geoid_col = f"cd_geoid_{congress}"
        rows = con.execute(f"""
            SELECT {geoid_col}, "State_Abbr", cd_code, cd_name
            FROM {table}
        """).fetchall()
        geoids = [r[0] for r in rows]
        assert len(rows) == 441, f"{table} expected 441 seats (435 + 6), got {len(rows)}"
        assert len(set(geoids)) == 441, f"{table} has duplicate cd_geoids"

        delegates = sorted(r[1] for r in rows if r[2] == "98")
        voting = [r for r in rows if r[2] != "98"]
        assert len(voting) == 435
        assert delegates == ["AS", "DC", "GU", "MP", "PR", "VI"]

        ne_codes = sorted(r[2] for r in rows if r[1] == "NE")
        wi_codes = sorted(r[2] for r in rows if r[1] == "WI")
        assert ne_codes == ["01", "02", "03"]
        assert wi_codes == ["01", "02", "03", "04", "05", "06", "07", "08"]


def test_direct_vcu_aggregation_for_new_england_and_wi_with_county_fallback_for_nebraska() -> None:
    """New England (MA/CT) and WI aggregate directly via vcu_town; county-run NE falls back cleanly."""
    con = _build_district_rate_db()
    # County fallback rows exist (with different rates) so we prove vcu_town (choice=1) wins for MA/WI
    # while county-reporting Nebraska ('NE') uses county aggregation (choice=3, block_vap_2020).
    con.execute("""
        INSERT INTO county_districts VALUES
          (119, '2501', 'MA', '25003', 'block_vap_2020', 0.80, 1000.0, true,  false),
          (119, '5507', 'WI', '55073', 'block_vap_2020', 0.75, 1000.0, true,  false),
          (119, '3102', 'NE', '31055', 'block_vap_2020', 1.00, 1000.0, false, false);
        INSERT INTO county_totals (
            "Year", "State_Abbr", county_fips_2022,
            eavs_turnout_tot, eavs_regist_tot, eavs_mail_ret, eavs_mail_rej_tot,
            prov_outcomes, prov_outcomes_rejected, eavs_remov_tot
        ) VALUES
          (2024, 'MA', '25003', 600.0, 1000.0, 200.0, 20.0, 50.0, 5.0, 30.0),
          (2024, 'WI', '55073', 600.0, 1000.0, 200.0, 20.0, 50.0, 5.0, 30.0),
          (2024, 'NE', '31055', 700.0, 1000.0, 200.0,  6.0, 50.0, 2.0, 25.0);
        INSERT INTO town_districts VALUES
          (2024, 119, '2500300001', '2501', 600.0, 1.0, false, false),
          (2024, 119, '2500300002', '2501', 400.0, 1.0, false, false),
          (2024, 119, '5507300001', '5507', 500.0, 1.0, false, false),
          (2024, 119, '5507300002', '5507', 500.0, 1.0, false, false);
        INSERT INTO jurisdictions (
            "Year", "State_Abbr", "FIPSCode", canonical_geo_id, geo_resolution,
            turnout_tot, regist_tot, mail_ret, mail_rej_tot, prov_tot, prov_rej, remov_tot
        ) VALUES
          (2024, 'MA', '2500300001', '2500300001', 'municipality_single_county', 450.0, 600.0, 100.0, 2.0, 20.0, 1.0, 12.0),
          (2024, 'MA', '2500300002', '2500300002', 'municipal_board',            350.0, 400.0, 100.0, 4.0, 30.0, 2.0,  8.0),
          (2024, 'WI', '5507300001', '5507300001', 'municipality_single_county', 350.0, 500.0, 100.0, 1.0, 10.0, 0.0, 10.0),
          (2024, 'WI', '5507300002', '5507300002', 'multi_county',               450.0, 500.0, 100.0, 3.0, 10.0, 1.0, 10.0);
    """)

    rows = {
        r[0]: r[1:]
        for r in con.execute(f"""
            SELECT cd_geoid, cd_aggregation_grain, weight_basis, vcu_unit_count,
                   cd_metric_lower, cd_metric_weighted_est, cd_metric_upper, cd_metric_point_safe
            FROM ({_duck_sql("district_rates")})
            WHERE metric_name = 'turnout_rate_registered'
        """).fetchall()
    }

    assert set(rows) == {"2501", "5507", "3102"}
    for geoid in ("2501", "5507"):
        grain, basis, vcu_count, low, est, high, point_safe = rows[geoid]
        assert grain == "vcu_town"
        assert basis == "vcu_block_vap_2020"
        assert vcu_count == 2
        assert est == pytest.approx(0.80)
        assert low == pytest.approx(0.80)
        assert high == pytest.approx(0.80)
        assert point_safe == pytest.approx(0.80)

    ne_grain, ne_basis, ne_vcu_count, ne_low, ne_est, ne_high, ne_safe = rows["3102"]
    assert ne_grain == "county"
    assert ne_basis == "block_vap_2020"
    assert ne_vcu_count is None
    assert ne_est == pytest.approx(0.70)
    assert ne_low == pytest.approx(0.70)
    assert ne_high == pytest.approx(0.70)
    assert ne_safe == pytest.approx(0.70)


def test_wi07_verified_zero_vcus_count_as_observed_without_manski_blowup() -> None:
    """Verified-zero (d=0, y=0) and valid-skip (d=0, y=NULL) VCUs stay observed in WI-07 bounds."""
    con = _build_district_rate_db()
    # 20 unsplit VCUs in WI-07 (5507):
    # - 10 VCUs have verified zero (prov_tot=0, prov_rej=0)
    # - 6 VCUs have valid-skip zero (prov_tot=0, prov_rej=NULL)
    # - 4 VCUs have positive provisional counts (99 counted and 1 rejected -> 1% rate)
    con.execute("""
        INSERT INTO county_districts VALUES
          (119, '5507', 'WI', '55073', 'block_vap_2020', 1.0, 2000.0, false, false);
    """)
    for idx in range(1, 21):
        cid = f"55073000{idx:02d}"
        con.execute(
            "INSERT INTO town_districts VALUES (2024, 119, ?, '5507', 100.0, 1.0, false, false)",
            [cid],
        )
        if idx <= 10:
            prov_tot, prov_rej = 0.0, 0.0
        elif idx <= 16:
            prov_tot, prov_rej = 0.0, None
        else:
            prov_tot, prov_rej = 25.0, (1.0 if idx == 20 else 0.0)
        con.execute(
            """
            INSERT INTO jurisdictions (
                "Year", "State_Abbr", "FIPSCode", canonical_geo_id, geo_resolution,
                turnout_tot, regist_tot, prov_tot, prov_countfull, prov_rej
            ) VALUES (2024, 'WI', ?, ?, 'municipality_single_county', 60.0, 100.0, ?, ?, ?)
            """,
            [cid, cid, prov_tot, None if prov_rej is None else prov_tot - prov_rej, prov_rej],
        )

    [row] = con.execute(f"""
        SELECT answered_people_share, requires_manski_bounds,
               cd_metric_lower, cd_metric_weighted_est, cd_metric_upper,
               manski_bound_width, cd_metric_point_safe, cd_denom_weighted_est
        FROM ({_duck_sql("district_rates")})
        WHERE cd_geoid = '5507' AND metric_name = 'provisional_rejection_rate'
    """).fetchall()

    covered, req_manski, low, est, high, width, point_safe, denom = row
    assert covered == pytest.approx(1.0)
    assert req_manski is False
    assert denom == pytest.approx(100.0)
    assert est == pytest.approx(0.01)
    assert low == pytest.approx(0.01)
    assert high == pytest.approx(0.01)
    assert width == pytest.approx(0.0)
    assert point_safe == pytest.approx(0.01)

    # Now make 1 VCU genuinely missing (prov_tot=NULL, prov_rej=NULL) -> covered drops only to 0.95
    # rather than collapsing to 0.20 (which would blow up upper bound ~80x and mask est to NULL).
    con.execute(
        "UPDATE jurisdictions SET prov_tot = NULL, prov_countfull = NULL, prov_rej = NULL WHERE canonical_geo_id = '5507300001'"
    )
    [missing_row] = con.execute(f"""
        SELECT answered_people_share, requires_manski_bounds,
               cd_metric_lower, cd_metric_weighted_est, cd_metric_upper,
               manski_bound_width, cd_metric_point_safe
        FROM ({_duck_sql("district_rates")})
        WHERE cd_geoid = '5507' AND metric_name = 'provisional_rejection_rate'
    """).fetchall()
    m_cov, m_req, m_low, m_est, m_high, m_width, m_safe = missing_row
    assert m_cov == pytest.approx(0.95)
    assert m_req is True
    assert m_est == pytest.approx(0.01)
    assert m_low == pytest.approx(0.0095)
    assert m_high == pytest.approx(0.0595)
    assert m_width == pytest.approx(0.05)
    assert m_safe is None


def test_negative_controls_zero_denom_contradictions_and_mart8_invariants() -> None:
    """All-zero districts omit safely; (d=0, y>0) is rejected; mart_8 bounds stay finite and ordered."""
    con = _build_district_rate_db()
    con.execute(f"CREATE TABLE dim_state AS {_duck_sql('dim_state')}")
    con.execute("""
        -- District 5501: all-zero denominator -> must emit 0 rows (never NaN / div-by-zero).
        -- District 5502: 2 unsplit counties; one has valid (100, 5), one has contradictory (0, 5) -> rejected as missing.
        -- District 5503: 1 split county (share=0.4) + 1 unsplit zero county (0, 0) -> valid [LB, UB] in [0, 1].
        INSERT INTO county_districts VALUES
          (119, '5501', 'WI', '55001', 'block_vap_2020', 1.0, 500.0, false, false),
          (119, '5502', 'WI', '55003', 'block_vap_2020', 1.0, 600.0, false, false),
          (119, '5502', 'WI', '55005', 'block_vap_2020', 1.0, 400.0, false, false),
          (119, '5503', 'WI', '55007', 'block_vap_2020', 0.4, 400.0, true,  false),
          (119, '5503', 'WI', '55009', 'block_vap_2020', 1.0, 600.0, false, false);
        INSERT INTO county_totals (
            "Year", "State_Abbr", county_fips_2022,
            eavs_turnout_tot, eavs_regist_tot, eavs_mail_ret, eavs_mail_rej_tot,
            prov_outcomes, prov_outcomes_rejected, eavs_remov_tot
        ) VALUES
          (2024, 'WI', '55001', NULL, NULL, NULL, NULL,   0.0, 0.0, NULL),
          (2024, 'WI', '55003', NULL, NULL, NULL, NULL, 100.0, 5.0, NULL),
          (2024, 'WI', '55005', NULL, NULL, NULL, NULL,   0.0, 5.0, NULL),
          (2024, 'WI', '55007', NULL, NULL, NULL, NULL, 100.0, 40.0, NULL),
          (2024, 'WI', '55009', NULL, NULL, NULL, NULL,   0.0, 0.0, NULL);
        INSERT INTO jurisdictions ("Year") VALUES (2024);
    """)

    con.execute(f"CREATE TABLE district_rates AS {_duck_sql('district_rates')}")
    con.execute("""
        CREATE TABLE district_precincts (
            "Year" BIGINT, congress BIGINT, cd_geoid VARCHAR, weight_basis VARCHAR,
            join_level VARCHAR, is_covered BOOLEAN, precincts INTEGER, votes DOUBLE,
            other_votes DOUBLE, adults DOUBLE, small_precincts INTEGER, race_vintage VARCHAR,
            county_allocated DOUBLE, geo_min DOUBLE, geo_max DOUBLE, other_min DOUBLE, other_max DOUBLE
        );
        CREATE TABLE precinct_quality ("State_Abbr" VARCHAR, status VARCHAR);
        CREATE TABLE district_ballot_records (
            "Year" BIGINT, congress BIGINT, cd_geoid VARCHAR, metric_name VARCHAR,
            aggregation_mode VARCHAR, weight_basis VARCHAR, n_counties_total BIGINT,
            n_unsplit_counties BIGINT, n_split_counties BIGINT, exact_share DOUBLE,
            has_split_counties BOOLEAN, requires_manski_bounds BOOLEAN,
            cd_aggregation_grain VARCHAR, cvr_observed_vap_share DOUBLE,
            cvr_ballot_contest_evaluations DOUBLE, cvr_undervotes DOUBLE, cvr_overvotes DOUBLE,
            cvr_residual_votes DOUBLE, cvr_residual_vote_rate DOUBLE,
            cvr_rcv_ballots_cast DOUBLE, cvr_rcv_exhausted_ballots DOUBLE,
            cvr_rcv_exhaustion_rate DOUBLE, cvr_sources VARCHAR, cvr_contest_scope VARCHAR,
            has_hidden_overvotes BOOLEAN
        );
    """)
    con.execute("""
        INSERT INTO district_ballot_records
          ("Year", congress, cd_geoid, metric_name, cvr_sources, cvr_undervotes,
           cvr_overvotes, cvr_residual_votes, cvr_ballot_contest_evaluations, cvr_residual_vote_rate)
        SELECT 2024, 119, cd, 'cvr_forensics_only', 'fixture', 100, n, 100+n, 1000, (100+n)/1000
        FROM (VALUES ('5501', 0), ('5502', 0.2), ('5503', 10), ('5504', 10.8),
                     ('5505', 11)) t(cd, n)
    """)
    con.execute(f"CREATE TABLE mart_8 AS {_duck_sql('mart_8_cd_rollups_cvr_forensics')}")

    rows = {
        r[0]: r[1:]
        for r in con.execute("""
            SELECT cd_geoid, answered_people_share, cd_metric_lower, cd_metric_weighted_est,
                   cd_metric_upper, manski_bound_width, is_retrojected_boundary,
                   is_active_congress_boundary, n_counties_total, n_unsplit_counties, n_split_counties
            FROM mart_8
            WHERE metric_name = 'provisional_rejection_rate'
        """).fetchall()
    }

    # 5501 (all-zero denominator) must be absent rather than emitting NaN.
    assert "5501" not in rows

    # 5502: contradictory (0, 5) county (weight 400/1000) must be excluded -> covered = 0.6.
    cov_2, low_2, est_2, high_2, width_2, retro_2, active_2, n_tot_2, n_un_2, n_sp_2 = rows["5502"]
    assert cov_2 == pytest.approx(0.6)
    assert est_2 == pytest.approx(0.05)
    assert low_2 == pytest.approx(0.03)
    assert high_2 == pytest.approx(0.43)
    assert width_2 == pytest.approx(high_2 - low_2, abs=1e-9)
    assert retro_2 is False
    assert active_2 is True
    assert n_tot_2 == n_un_2 + n_sp_2

    # 5503: split county + verified-zero unsplit county -> covered = 1.0, finite ordered [0, 1] bounds.
    cov_3, low_3, est_3, high_3, width_3, retro_3, active_3, n_tot_3, n_un_3, n_sp_3 = rows["5503"]
    assert cov_3 == pytest.approx(1.0)
    assert retro_3 is False
    assert active_3 is True
    for val in (low_3, est_3, high_3, width_3):
        assert val is not None and math.isfinite(val)
    assert 0.0 <= low_3 <= est_3 <= high_3 <= 1.0
    assert width_3 == pytest.approx(high_3 - low_3, abs=1e-9)
    assert n_tot_3 == n_un_3 + n_sp_3 == 2
    assert con.sql("""
        SELECT cvr_overvotes, cvr_undervotes, is_suppressed FROM mart_8
        WHERE has_cvr_forensics ORDER BY cd_geoid
    """).fetchall() == [(0, 100, False), *[(None, None, True)] * 3, (11, 100, False)]
