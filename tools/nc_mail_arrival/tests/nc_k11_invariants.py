"""SQL checks on a published NC race table: no subtraction may give away a count from 1 to 10.

Runs in the DuckDB CLI if there is one, else in the Python package. Reads two Parquet files.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from typing import Any

import duckdb
import pyarrow.parquet as pq


def assert_duckdb_invariants(nc_mod: Any, race_pq: Path, county_pq: Path) -> None:
    """Verify all B-12 2D disclosure invariants using DuckDB CLI."""
    duckdb_bin = shutil.which("duckdb")
    county_cols = set(pq.read_schema(county_pq).names)

    checks = {
        "row_ret_minus_acc_leak": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND ballots_rejected_total IS NULL
              AND ballots_returned IS NOT NULL AND ballots_accepted IS NOT NULL
              AND (ballots_returned - ballots_accepted) BETWEEN 1 AND 10
        """,
        "row_ret_minus_rej_leak": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND ballots_accepted IS NULL
              AND ballots_returned IS NOT NULL AND ballots_rejected_total IS NOT NULL
              AND (ballots_returned - ballots_rejected_total) BETWEEN 1 AND 10
        """,
        "row_ret_minus_rej_parts_leak": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND (ballots_accepted IS NULL OR ballots_rejected_total IS NULL)
              AND ballots_returned IS NOT NULL
              AND (rej_postal_late IS NOT NULL OR rej_signature_witness_envelope IS NOT NULL)
        """,
        "row_acc_null_cured_visible": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND (ballots_accepted IS NULL OR ballots_rejected_total IS NULL)
              AND ballots_cured IS NOT NULL
        """,
        "row_rej_total_minus_swe_leak": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND rej_postal_late IS NULL
              AND ballots_rejected_total IS NOT NULL
              AND rej_signature_witness_envelope IS NOT NULL
        """,
        "row_rej_total_minus_late_leak": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND rej_signature_witness_envelope IS NULL
              AND ballots_rejected_total IS NOT NULL
              AND rej_postal_late IS NOT NULL
        """,
        "row_share_t0_rej_late_leak": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND rej_postal_late IS NULL
              AND share_arrived_by_t0 IS NOT NULL
        """,
        "row_share_t0_small_post_eday_leak": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND share_arrived_by_t0 IS NOT NULL
              AND ballots_returned IS NOT NULL
              AND ROUND((1.0 - share_arrived_by_t0) * ballots_returned) BETWEEN 1 AND 10
        """,
        "row_rate_times_denom_leak": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND (
                (rej_postal_late IS NULL AND late_rejection_rate IS NOT NULL)
                OR (
                  rej_signature_witness_envelope IS NULL
                  AND signature_witness_defect_rate IS NOT NULL
                )
                OR (
                  ballots_rejected_total IS NULL
                  AND (
                    late_rejection_rate IS NOT NULL
                    OR signature_witness_defect_rate IS NOT NULL
                  )
                )
                OR (
                  ballots_accepted IS NULL
                  AND (
                    late_rejection_rate IS NOT NULL
                    OR signature_witness_defect_rate IS NOT NULL
                  )
                )
              )
        """,
        "unpublished_null_sent_or_returned": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE NOT k_suppressed
              AND (ballots_sent IS NULL OR ballots_returned IS NULL)
        """,
        "single_row_non_collapsed_stratum": f"""
            SELECT COUNT(*) FROM (
                SELECT Year, county_fips_2022, mail_channel,
                       COUNT(*) AS n_rows,
                       COUNT(*) FILTER (WHERE race = 'ALL_SUPPRESSED') AS n_rollover,
                       COUNT(*) FILTER (
                         WHERE ballots_sent IS NULL
                            OR ballots_returned IS NULL
                            OR ballots_accepted IS NULL
                            OR ballots_cured IS NULL
                            OR ballots_rejected_total IS NULL
                            OR rej_postal_late IS NULL
                            OR rej_signature_witness_envelope IS NULL
                       ) AS n_any_null
                FROM read_parquet('{race_pq}')
                GROUP BY Year, county_fips_2022, mail_channel
                HAVING n_rows = 1 AND n_rollover = 0 AND n_any_null > 0
            )
        """,
        "multi_row_rollover_small_residual": f"""
            SELECT COUNT(*) FROM (
                SELECT r.Year, r.county_fips_2022, r.mail_channel,
                       COUNT(*) AS n_rows,
                       COUNT(*) FILTER (WHERE r.race = 'ALL_SUPPRESSED') AS n_rollover,
                       a.ballots_sent - COALESCE(SUM(r.ballots_sent), 0) AS sent_res,
                       a.ballots_returned - COALESCE(SUM(r.ballots_returned), 0) AS ret_res
                FROM read_parquet('{county_pq}') a
                JOIN read_parquet('{race_pq}') r USING (Year, county_fips_2022, mail_channel)
                GROUP BY r.Year, r.county_fips_2022, r.mail_channel,
                         a.ballots_sent, a.ballots_returned
                HAVING n_rows > 1 AND n_rollover > 0
                   AND (sent_res BETWEEN 1 AND 10 OR ret_res BETWEEN 1 AND 10)
            )
        """,
        "stratum_sent_slack_leak": f"""
            SELECT COUNT(*) FROM (
                SELECT r.Year, r.county_fips_2022, r.mail_channel,
                       COUNT(*) FILTER (WHERE r.race = 'ALL_SUPPRESSED') AS n_rollover,
                       COUNT(*) FILTER (WHERE r.ballots_sent IS NULL) AS n_eff_null,
                       a.ballots_sent - COALESCE(SUM(r.ballots_sent), 0) AS sent_res
                FROM read_parquet('{county_pq}') a
                JOIN read_parquet('{race_pq}') r USING (Year, county_fips_2022, mail_channel)
                GROUP BY r.Year, r.county_fips_2022, r.mail_channel, a.ballots_sent
                HAVING n_eff_null > 0 AND n_rollover = 0 AND sent_res > 0
                   AND (sent_res - (n_eff_null - 1)) <= 11
            )
        """,
        "visible_small_cell_1_to_10": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE ballots_sent BETWEEN 1 AND 10
               OR ballots_returned BETWEEN 1 AND 10
               OR ballots_accepted BETWEEN 1 AND 10
               OR ballots_cured BETWEEN 1 AND 10
               OR ballots_rejected_total BETWEEN 1 AND 10
               OR (ballots_returned - ballots_accepted - ballots_rejected_total) BETWEEN 1 AND 10
               OR rej_postal_late BETWEEN 1 AND 10
               OR rej_signature_witness_envelope BETWEEN 1 AND 10
        """,
    }
    for name, total, shown in (
        ("returned", "a.ballots_returned", "r.ballots_returned"),
        (
            "unreturned",
            "a.ballots_sent - a.ballots_returned",
            "r.ballots_sent - r.ballots_returned",
        ),
    ):
        checks[f"stratum_{name}_small_residual"] = f"""
            SELECT COUNT(*) FROM (
                SELECT r.Year, r.county_fips_2022, r.mail_channel,
                       COUNT(*) FILTER (WHERE r.race = 'ALL_SUPPRESSED') AS n_rollover,
                       COUNT(*) FILTER (WHERE r.ballots_returned IS NULL) AS n_eff_null,
                       {total} - COALESCE(SUM({shown}), 0) AS residual
                FROM read_parquet('{county_pq}') a
                JOIN read_parquet('{race_pq}') r USING (Year, county_fips_2022, mail_channel)
                GROUP BY r.Year, r.county_fips_2022, r.mail_channel, {total}
                HAVING n_eff_null > 0 AND n_rollover = 0 AND residual BETWEEN 1 AND 10
            )
        """
    for part, whole in (
        ("ballots_returned", "ballots_sent"),
        ("ballots_cured", "ballots_accepted"),
        ("rej_postal_late", "ballots_rejected_total"),
        ("rej_signature_witness_envelope", "ballots_rejected_total"),
        *(
            (f"ROUND(share_arrived_by_t{day} * ballots_returned)", "ballots_returned")
            for day in (7, 3, 1, 0)
        ),
    ):
        checks[f"row_small_part_or_rest_{part}"] = f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE {part} BETWEEN 1 AND 10 OR {whole} - {part} BETWEEN 1 AND 10
        """
    for col in nc_mod.NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS:
        if col not in county_cols and col != "rej_signature_witness_envelope":
            continue  # worked out from other columns: test_nc_k11_attacker.py covers these
        if col == "returned_with_dates":
            # returned_with_dates is dropped from published race_pq; arrival shares expose it
            # whenever visible, so verify both single-null and denominator-reconstruction safety.
            eff_cond = (
                "r.share_arrived_by_t7 IS NULL AND (r.ballots_returned IS NULL OR "
                "r.ballots_returned > 0)"
            )
            checks["stratum_effective_single_null_returned_with_dates"] = f"""
                SELECT COUNT(*) FROM (
                    SELECT r.Year, r.county_fips_2022, r.mail_channel
                    FROM read_parquet('{race_pq}') r
                    GROUP BY r.Year, r.county_fips_2022, r.mail_channel
                    HAVING COUNT(*) > 1 AND COUNT(*) FILTER (WHERE {eff_cond}) = 1
                )
            """
            continue
        if col == "arrived_post_eday":
            eff_cond = (
                "r.share_arrived_by_t0 IS NULL AND (r.ballots_returned IS NULL OR "
                "r.ballots_returned > 0)"
            )
            published_sum_expr = (
                "COALESCE(SUM(CASE WHEN r.share_arrived_by_t0 IS NOT NULL "
                "AND r.ballots_returned IS NOT NULL "
                "THEN CAST(ROUND((1.0 - r.share_arrived_by_t0) * r.ballots_returned) "
                "AS BIGINT) ELSE 0 END), 0)"
            )
        elif col in ("ballots_accepted", "ballots_rejected_total"):
            eff_cond = f"r.{col} IS NULL AND (r.ballots_returned IS NULL OR r.ballots_returned > 0)"
            published_sum_expr = f"COALESCE(SUM(r.{col}), 0)"
        elif col == "ballots_cured":
            eff_cond = (
                "r.ballots_cured IS NULL "
                "AND (r.ballots_returned IS NULL OR r.ballots_returned > 0) "
                "AND (r.ballots_accepted IS NULL OR r.ballots_accepted > 0)"
            )
            published_sum_expr = "COALESCE(SUM(r.ballots_cured), 0)"
        elif col in ("rej_postal_late", "rej_signature_witness_envelope"):
            eff_cond = (
                f"r.{col} IS NULL AND (r.ballots_returned IS NULL OR r.ballots_returned > 0) "
                "AND (r.ballots_rejected_total IS NULL OR r.ballots_rejected_total > 0)"
            )
            published_sum_expr = f"COALESCE(SUM(r.{col}), 0)"
        else:
            eff_cond = f"r.{col} IS NULL"
            published_sum_expr = f"COALESCE(SUM(r.{col}), 0)"
        if col == "rej_signature_witness_envelope" and col not in county_cols:
            county_expr = (
                "a.rej_signature_mismatch + a.rej_signature_missing + a.rej_envelope_objective"
            )
        else:
            county_expr = f"a.{col}"
        checks[f"stratum_effective_single_null_{col}"] = f"""
            SELECT COUNT(*) FROM (
                SELECT r.Year, r.county_fips_2022, r.mail_channel
                FROM read_parquet('{race_pq}') r
                GROUP BY r.Year, r.county_fips_2022, r.mail_channel
                HAVING COUNT(*) > 1 AND COUNT(*) FILTER (WHERE {eff_cond}) = 1
            )
        """
        checks[f"stratum_partial_residual_slack_{col}"] = f"""
            SELECT COUNT(*) FROM (
                SELECT r.Year, r.county_fips_2022, r.mail_channel,
                       COUNT(*) AS n_rows,
                       COUNT(*) FILTER (WHERE {eff_cond}) AS n_eff_null,
                       COUNT(*) FILTER (
                         WHERE ({eff_cond}) AND NOT r.k_suppressed
                       ) AS n_eff_null_non_row_supp,
                       ({county_expr}) - {published_sum_expr} AS residual
                FROM read_parquet('{county_pq}') a
                JOIN read_parquet('{race_pq}') r USING (Year, county_fips_2022, mail_channel)
                GROUP BY r.Year, r.county_fips_2022, r.mail_channel, ({county_expr})
                HAVING n_eff_null > 0 AND n_eff_null < n_rows AND residual > 0
                   AND (
                     residual < 11
                     OR (residual - GREATEST(0, n_eff_null_non_row_supp - 1)) <= 11
                   )
            )
        """

    if "arrived_post_eday" in county_cols:
        expected_sql = 41 if "returned_with_dates" in county_cols else 40
        assert len(checks) == expected_sql, f"Expected {expected_sql} checks, got {len(checks)}"

    for name, sql in checks.items():
        if duckdb_bin is not None:
            proc = subprocess.run(
                [duckdb_bin, "-csv", "-noheader", "-c", sql],
                capture_output=True,
                text=True,
                check=True,
            )
            val = int(proc.stdout.strip())
        else:
            val = int(duckdb.sql(sql).fetchall()[0][0])
        assert val == 0, f"Invariant {name} failed with {val} violations"

    # Exact integer denominator reconstruction attack on arrival shares:
    # For every unmasked row with visible share_arrived_by_t*, ballots_returned MUST be a valid
    # denominator OR the set of consistent denominators d <= ballots_returned MUST NOT force
    # ballots_returned - d into [1, 10] (which exposes 1..10 undated voters).
    race_tbl = pq.read_table(
        race_pq,
        columns=[
            "Year",
            "county_fips_2022",
            "mail_channel",
            "race",
            "ethnicity",
            "k_suppressed",
            "ballots_returned",
            "share_arrived_by_t7",
            "share_arrived_by_t3",
            "share_arrived_by_t1",
            "share_arrived_by_t0",
        ],
    ).to_pylist()
    undated_denom_leaks = 0
    for row in race_tbl:
        if row["k_suppressed"] or row["ballots_returned"] is None:
            continue
        ret = int(row["ballots_returned"])
        if ret <= 0:
            continue
        shares = [
            float(row[c])
            for c in (
                "share_arrived_by_t7",
                "share_arrived_by_t3",
                "share_arrived_by_t1",
                "share_arrived_by_t0",
            )
            if row[c] is not None
        ]
        if not shares:
            continue
        valid_d = [
            d
            for d in range(1, ret + 1)
            if all(round(round(s * d) / d, 6) == round(s, 6) for s in shares)
        ]
        assert valid_d, f"No consistent denominator for row {row}"
        undated_vals = {ret - d for d in valid_d}
        if undated_vals and min(undated_vals) >= 1 and max(undated_vals) <= 10:
            undated_denom_leaks += 1
    assert undated_denom_leaks == 0, f"Undated denominator leaks: {undated_denom_leaks}"
