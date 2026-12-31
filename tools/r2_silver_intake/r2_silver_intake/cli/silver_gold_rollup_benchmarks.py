"""1:1 DuckDB benchmark loading and MEDSL reporting-unit classification for CVR rollups.

Dependency tier 2: imports only ``_sql_str`` from ``silver_gold_rollup_io``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import duckdb

from r2_silver_intake.cli.silver_gold_rollup_io import _sql_str

_CT_LEGACY_COUNTY_FIPS_SQL = "('09001','09003','09005','09007','09009','09011','09013','09015')"


def _load_benchmark_tables(
    con: duckdb.DuckDBPyConnection,
    benchmark_paths: Mapping[str, Path],
) -> dict[str, Any]:
    """Load pre-aggregated 1:1 county, state, and special-unit benchmark tables into DuckDB."""
    m4_path = _sql_str(str(benchmark_paths["mart-4-polling-access-voter-exp"]))
    m1_path = _sql_str(str(benchmark_paths["mart-1-turnout-residual-votes"]))
    mp_path = _sql_str(str(benchmark_paths["medsl-countypres-clean"]))

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_eavs_county AS
        SELECT
            CAST(Year AS BIGINT) AS Year,
            upper(trim(CAST(State_Abbr AS VARCHAR))) AS State_Abbr,
            lpad(trim(CAST(county_fips_2022 AS VARCHAR)), 5, '0') AS county_fips_2022,
            CASE WHEN COUNT(eavs_turnout_tot) > 0 THEN SUM(CAST(eavs_turnout_tot AS DOUBLE))
                 ELSE NULL END AS benchmark_eavs_turnout_tot
        FROM read_parquet({m4_path})
        WHERE Year IS NOT NULL AND State_Abbr IS NOT NULL
          AND county_fips_2022 IS NOT NULL AND trim(CAST(county_fips_2022 AS VARCHAR)) <> ''
        GROUP BY 1, 2, 3
        """
    )
    # Classify MEDSL reporting units explicitly so statewide sentinels (AK 02000, VT 50000,
    # WI 55000), KCMO (29380), and legacy CT counties (09001..09015) are never cast as
    # county_fips_2022 or silently dropped.
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_medsl_unit AS
        WITH normed AS (
            SELECT CAST(year AS BIGINT) AS Year,
                   upper(trim(CAST(state_po AS VARCHAR))) AS State_Abbr,
                   lpad(trim(CAST(medsl_join_fips AS VARCHAR)), 5, '0') AS medsl_join_fips,
                   CAST(total_pres_votes AS DOUBLE) AS total_pres_votes
            FROM read_parquet({mp_path})
            WHERE year IS NOT NULL AND state_po IS NOT NULL
              AND medsl_join_fips IS NOT NULL AND trim(CAST(medsl_join_fips AS VARCHAR)) <> ''
        ), classified AS (
            SELECT
                Year, State_Abbr, medsl_join_fips, total_pres_votes,
                CASE
                    WHEN right(medsl_join_fips, 3) = '000' THEN 'statewide'
                    WHEN State_Abbr = 'MO' AND medsl_join_fips = '29380' THEN 'municipal_board'
                    WHEN State_Abbr = 'CT' AND medsl_join_fips IN {_CT_LEGACY_COUNTY_FIPS_SQL}
                        THEN 'ct_legacy_county'
                    ELSE 'county'
                END AS reporting_unit_kind,
                CASE
                    WHEN right(medsl_join_fips, 3) = '000'
                      OR (State_Abbr = 'MO' AND medsl_join_fips = '29380')
                      OR (State_Abbr = 'CT' AND medsl_join_fips IN {_CT_LEGACY_COUNTY_FIPS_SQL})
                        THEN NULL
                    WHEN medsl_join_fips = '46113' THEN '46102'
                    WHEN medsl_join_fips = '51515' THEN '51019'
                    ELSE medsl_join_fips
                END AS county_fips_2022,
                CASE
                    WHEN right(medsl_join_fips, 3) = '000' THEN 'STATE:' || State_Abbr
                    WHEN State_Abbr = 'MO' AND medsl_join_fips = '29380' THEN 'LOCAL:MO:KCEB'
                    WHEN State_Abbr = 'CT' AND medsl_join_fips IN {_CT_LEGACY_COUNTY_FIPS_SQL}
                        THEN NULL
                    WHEN medsl_join_fips = '46113' THEN '46102'
                    WHEN medsl_join_fips = '51515' THEN '51019'
                    ELSE medsl_join_fips
                END AS geo_code_key
            FROM normed
        )
        SELECT Year, State_Abbr, medsl_join_fips, reporting_unit_kind, county_fips_2022,
               geo_code_key,
               CASE WHEN COUNT(total_pres_votes) > 0 THEN SUM(total_pres_votes)
                    ELSE NULL END AS medsl_pres_votes
        FROM classified
        GROUP BY 1, 2, 3, 4, 5, 6
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _bench_medsl_county AS
        SELECT Year, State_Abbr, county_fips_2022,
               CASE WHEN COUNT(medsl_pres_votes) > 0 THEN SUM(medsl_pres_votes)
                    ELSE NULL END AS medsl_county_pres_votes
        FROM _bench_medsl_unit
        WHERE reporting_unit_kind = 'county' AND county_fips_2022 IS NOT NULL
        GROUP BY 1, 2, 3
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _bench_medsl_state AS
        SELECT Year, State_Abbr,
               CASE WHEN COUNT(medsl_pres_votes) > 0 THEN SUM(medsl_pres_votes)
                    ELSE NULL END AS medsl_state_pres_votes
        FROM _bench_medsl_unit
        WHERE reporting_unit_kind = 'statewide'
        GROUP BY 1, 2
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _bench_medsl_special AS
        SELECT Year, State_Abbr, geo_code_key AS geo_code,
               CASE WHEN COUNT(medsl_pres_votes) > 0 THEN SUM(medsl_pres_votes)
                    ELSE NULL END AS medsl_special_pres_votes
        FROM _bench_medsl_unit
        WHERE reporting_unit_kind = 'municipal_board' AND geo_code_key IS NOT NULL
        GROUP BY 1, 2, 3
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_state AS
        SELECT
            CAST(Year AS BIGINT) AS Year,
            upper(trim(CAST(State_Abbr AS VARCHAR))) AS State_Abbr,
            COALESCE(
                NULLIF(MAX(CAST(eavs_turnout_tot AS DOUBLE)), 0),
                NULLIF(MAX(CAST(uf_total_ballots_counted AS DOUBLE)), 0),
                NULLIF(MAX(CAST(medsl_pres_total_votes AS DOUBLE)), 0)
            ) AS state_benchmark_votes
        FROM read_parquet({m1_path})
        WHERE Year IS NOT NULL AND State_Abbr IS NOT NULL
        GROUP BY 1, 2
        """
    )
    dup_sql = "SELECT COUNT(*) FROM (SELECT {cols} FROM {tbl} GROUP BY {cols} HAVING COUNT(*) > 1)"
    medsl_counts = con.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN reporting_unit_kind = 'statewide' THEN 1 ELSE 0 END), 0),
            COALESCE(SUM(CASE WHEN reporting_unit_kind = 'municipal_board' THEN 1 ELSE 0 END), 0),
            COALESCE(SUM(CASE WHEN reporting_unit_kind = 'ct_legacy_county' THEN 1 ELSE 0 END), 0),
            COALESCE(SUM(medsl_pres_votes), 0.0),
            COALESCE(
                SUM(CASE WHEN reporting_unit_kind = 'county' THEN medsl_pres_votes ELSE 0 END),
                0.0
            ),
            COALESCE(
                SUM(CASE WHEN reporting_unit_kind = 'statewide' THEN medsl_pres_votes ELSE 0 END),
                0.0
            ),
            COALESCE(
                SUM(
                    CASE WHEN reporting_unit_kind = 'municipal_board'
                         THEN medsl_pres_votes ELSE 0 END
                ),
                0.0
            ),
            COALESCE(
                SUM(
                    CASE WHEN reporting_unit_kind = 'ct_legacy_county'
                         THEN medsl_pres_votes ELSE 0 END
                ),
                0.0
            )
        FROM _bench_medsl_unit
        """
    ).fetchone()
    return {
        "eavs_county_dups": int(
            con.execute(
                dup_sql.format(cols="Year, State_Abbr, county_fips_2022", tbl="_bench_eavs_county")
            ).fetchall()[0][0]
        ),
        "medsl_county_dups": int(
            con.execute(
                dup_sql.format(cols="Year, State_Abbr, county_fips_2022", tbl="_bench_medsl_county")
            ).fetchall()[0][0]
        ),
        "medsl_state_dups": int(
            con.execute(
                dup_sql.format(cols="Year, State_Abbr", tbl="_bench_medsl_state")
            ).fetchall()[0][0]
        ),
        "medsl_special_dups": int(
            con.execute(
                dup_sql.format(cols="Year, State_Abbr, geo_code", tbl="_bench_medsl_special")
            ).fetchall()[0][0]
        ),
        "state_dups": int(
            con.execute(dup_sql.format(cols="Year, State_Abbr", tbl="_bench_state")).fetchall()[0][
                0
            ]
        ),
        "eavs_county_rows": int(
            con.execute("SELECT COUNT(*) FROM _bench_eavs_county").fetchall()[0][0]
        ),
        "medsl_county_rows": int(
            con.execute("SELECT COUNT(*) FROM _bench_medsl_county").fetchall()[0][0]
        ),
        "medsl_state_rows": int(medsl_counts[0]),
        "medsl_special_rows": int(medsl_counts[1]),
        "medsl_ct_legacy_rows": int(medsl_counts[2]),
        "medsl_unmapped_rows": int(medsl_counts[2]),
        "medsl_total_votes": float(medsl_counts[3]),
        "medsl_county_votes": float(medsl_counts[4]),
        "medsl_state_votes": float(medsl_counts[5]),
        "medsl_special_votes": float(medsl_counts[6]),
        "medsl_ct_legacy_votes": float(medsl_counts[7]),
        "state_rows": int(con.execute("SELECT COUNT(*) FROM _bench_state").fetchall()[0][0]),
    }
