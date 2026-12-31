"""1:1 DuckDB benchmark loading and MEDSL reporting-unit classification for CVR rollups.

Dependency tier 2: imports only ``_sql_str`` from ``silver_gold_rollup_io`` and packaged
``intake/data/counties_2022.json``.
"""

from __future__ import annotations

from collections.abc import Mapping
import functools
import json
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa

from r2_silver_intake.cli.silver_gold_rollup_io import _sql_str

_COUNTIES_2022_JSON = Path(__file__).resolve().parents[1] / "intake" / "data" / "counties_2022.json"
_CT_LEGACY_COUNTY_FIPS = ("09001", "09003", "09005", "09007", "09009", "09011", "09013", "09015")


@functools.cache
def _load_valid_counties_2022() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return canonical ``(county_fips_2022, state_abbr)`` and ``(state_abbr, state_fips)``."""
    doc = json.loads(_COUNTIES_2022_JSON.read_text(encoding="utf-8"))
    counties = sorted({(str(entry[2]), str(entry[0])) for entry in doc["entries"]})
    states = sorted({(state, fips[:2]) for fips, state in counties})
    return counties, states


def _load_benchmark_tables(
    con: duckdb.DuckDBPyConnection,
    benchmark_paths: Mapping[str, Path],
) -> dict[str, Any]:
    """Load pre-aggregated 1:1 county, state, and special-unit benchmark tables into DuckDB."""
    m4_path = _sql_str(str(benchmark_paths["mart-4-polling-access-voter-exp"]))
    m1_path = _sql_str(str(benchmark_paths["mart-1-turnout-residual-votes"]))
    mp_path = _sql_str(str(benchmark_paths["medsl-countypres-clean"]))

    counties, states = _load_valid_counties_2022()
    con.register(
        "_ref_counties_2022",
        pa.table(
            {
                "county_fips_2022": [fips for fips, _ in counties],
                "state_abbr": [state for _, state in counties],
            }
        ),
    )
    con.register(
        "_ref_state_fips",
        pa.table(
            {
                "state_abbr": [state for state, _ in states],
                "state_fips": [prefix for _, prefix in states],
            }
        ),
    )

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
    # Classify MEDSL reporting units against canonical counties_2022.json so statewide sentinels
    # (AK 02000, VT 50000, WI 55000), KCMO (29380), legacy CT counties (09001..09015), and
    # malformed/retired codes (00000, AK districts, 02261/02270) are never cast as county_fips_2022.
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_medsl_unit AS
        WITH normed AS (
            SELECT CAST(year AS BIGINT) AS Year,
                   upper(trim(CAST(state_po AS VARCHAR))) AS State_Abbr,
                   CASE
                       WHEN regexp_matches(trim(CAST(medsl_join_fips AS VARCHAR)), '^[0-9]{{1,5}}$')
                           THEN lpad(trim(CAST(medsl_join_fips AS VARCHAR)), 5, '0')
                       ELSE trim(CAST(medsl_join_fips AS VARCHAR))
                   END AS medsl_join_fips,
                   CAST(total_pres_votes AS DOUBLE) AS total_pres_votes
            FROM read_parquet({mp_path})
            WHERE year IS NOT NULL AND state_po IS NOT NULL
              AND medsl_join_fips IS NOT NULL AND trim(CAST(medsl_join_fips AS VARCHAR)) <> ''
        ), mapped AS (
            SELECT
                n.Year, n.State_Abbr, n.medsl_join_fips, n.total_pres_votes,
                sf.state_fips,
                CASE
                    WHEN n.medsl_join_fips = '46113' THEN '46102'
                    WHEN n.medsl_join_fips = '51515' THEN '51019'
                    ELSE n.medsl_join_fips
                END AS candidate_fips
            FROM normed n
            LEFT JOIN _ref_state_fips sf ON sf.state_abbr = n.State_Abbr
        ), classified AS (
            SELECT
                m.Year, m.State_Abbr, m.medsl_join_fips, m.total_pres_votes,
                CASE
                    WHEN m.state_fips IS NOT NULL
                     AND m.medsl_join_fips = m.state_fips || '000'
                        THEN 'statewide'
                    WHEN m.State_Abbr = 'MO' AND m.medsl_join_fips = '29380'
                        THEN 'municipal_board'
                    WHEN m.State_Abbr = 'CT'
                     AND m.medsl_join_fips IN {_CT_LEGACY_COUNTY_FIPS}
                        THEN 'ct_legacy_county'
                    WHEN rc.county_fips_2022 IS NOT NULL
                        THEN 'county'
                    ELSE 'other_unmapped'
                END AS reporting_unit_kind,
                CASE
                    WHEN (m.state_fips IS NOT NULL AND m.medsl_join_fips = m.state_fips || '000')
                      OR (m.State_Abbr = 'MO' AND m.medsl_join_fips = '29380')
                      OR (m.State_Abbr = 'CT' AND m.medsl_join_fips IN {_CT_LEGACY_COUNTY_FIPS})
                        THEN NULL
                    ELSE rc.county_fips_2022
                END AS county_fips_2022,
                CASE
                    WHEN m.state_fips IS NOT NULL AND m.medsl_join_fips = m.state_fips || '000'
                        THEN 'STATE:' || m.State_Abbr
                    WHEN m.State_Abbr = 'MO' AND m.medsl_join_fips = '29380'
                        THEN 'LOCAL:MO:KCEB'
                    WHEN m.State_Abbr = 'CT' AND m.medsl_join_fips IN {_CT_LEGACY_COUNTY_FIPS}
                        THEN NULL
                    ELSE rc.county_fips_2022
                END AS geo_code_key
            FROM mapped m
            LEFT JOIN _ref_counties_2022 rc
              ON rc.county_fips_2022 = m.candidate_fips AND rc.state_abbr = m.State_Abbr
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
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_medsl_state AS
        -- Each unit has one row per year. Use a reported statewide total first.
        -- Only a complete set of legacy counties can stand in for CT. Planning
        -- regions remain in the county join and never enter this sum.
        WITH totals AS (
            SELECT Year, State_Abbr, reporting_unit_kind, SUM(medsl_pres_votes) AS votes
            FROM _bench_medsl_unit
            WHERE reporting_unit_kind IN ('statewide', 'ct_legacy_county')
            GROUP BY 1, 2, 3
            HAVING reporting_unit_kind = 'statewide'
                OR COUNT(medsl_pres_votes) = {len(_CT_LEGACY_COUNTY_FIPS)}
        )
        SELECT Year, State_Abbr,
               COALESCE(MAX(votes) FILTER (WHERE reporting_unit_kind = 'statewide'),
                        MAX(votes) FILTER (WHERE reporting_unit_kind = 'ct_legacy_county'))
                   AS medsl_state_pres_votes
        FROM totals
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
    mixed_state_county_dups = int(
        con.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT Year, State_Abbr
                FROM _bench_medsl_unit
                WHERE reporting_unit_kind IN ('county', 'statewide')
                GROUP BY Year, State_Abbr
                HAVING COUNT(DISTINCT reporting_unit_kind) > 1
            )
            """
        ).fetchall()[0][0]
    )
    # Count each filed vote in exactly one source category, even when legacy
    # counties also supply the derived state benchmark.
    medsl_counts = con.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN reporting_unit_kind = 'statewide' THEN 1 ELSE 0 END), 0),
            COALESCE(SUM(CASE WHEN reporting_unit_kind = 'municipal_board' THEN 1 ELSE 0 END), 0),
            COALESCE(SUM(CASE WHEN reporting_unit_kind = 'ct_legacy_county' THEN 1 ELSE 0 END), 0),
            COALESCE(SUM(CASE WHEN reporting_unit_kind = 'other_unmapped' THEN 1 ELSE 0 END), 0),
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
            ),
            COALESCE(
                SUM(
                    CASE WHEN reporting_unit_kind = 'other_unmapped'
                         THEN medsl_pres_votes ELSE 0 END
                ),
                0.0
            )
        FROM _bench_medsl_unit
        """
    ).fetchone()
    ct_legacy_rows = int(medsl_counts[2])
    other_unmapped_rows = int(medsl_counts[3])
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
        "medsl_mixed_statewide_county_dups": mixed_state_county_dups,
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
        "medsl_ct_legacy_rows": ct_legacy_rows,
        "medsl_other_unmapped_rows": other_unmapped_rows,
        "medsl_unmapped_rows": ct_legacy_rows + other_unmapped_rows,
        "medsl_total_votes": float(medsl_counts[4]),
        "medsl_county_votes": float(medsl_counts[5]),
        "medsl_state_votes": float(medsl_counts[6]),
        "medsl_special_votes": float(medsl_counts[7]),
        "medsl_ct_legacy_votes": float(medsl_counts[8]),
        "medsl_other_unmapped_votes": float(medsl_counts[9]),
        "state_rows": int(con.execute("SELECT COUNT(*) FROM _bench_state").fetchall()[0][0]),
    }
