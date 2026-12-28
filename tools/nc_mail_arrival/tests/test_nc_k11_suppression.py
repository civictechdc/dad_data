"""Comprehensive 2D k>=11 complementary-suppression and DuckDB invariant tests for NC mail race."""

from __future__ import annotations

import ast
from decimal import Decimal
from fractions import Fraction
import importlib.util
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
from typing import Any

import duckdb
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from helpers import (
    apply_arrow_schema,
    assert_entity_grain_pii_clean,
    assert_odcs_arrow_parity,
    build_odcs_contract,
    verify_parquet_receipt,
)

TOOL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = TOOL_DIR


def _load_nc_mod() -> Any:
    mod_path = SCRIPTS_DIR / "reingest_nc_mail_dates.py"
    mod_name = "test_nc_k11_reingest_mod"
    spec = importlib.util.spec_from_file_location(mod_name, mod_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_race_row(
    *,
    year: int = 2024,
    fips: str = "37001",
    county: str = "ALAMANCE",
    channel: str = "domestic_mail",
    race: str,
    eth: str = "NOT HISPANIC OR NOT LATINO",
    sent: int,
    returned: int,
    accepted: int,
    cured: int = 0,
    rej_late: int = 0,
    rej_swe: int = 0,
    rej_other: int = 0,
    arrived_post_eday: int | None = None,
) -> dict[str, Any]:
    rej_total = rej_late + rej_swe + rej_other
    assert accepted + rej_total == returned
    post = rej_late if arrived_post_eday is None else arrived_post_eday
    return {
        "Year": year,
        "election_date": f"{year}-11-05",
        "State_Abbr": "NC",
        "county_fips_2022": fips,
        "county_name": county,
        "mail_channel": channel,
        "race": race,
        "ethnicity": eth,
        "race_taxonomy_vintage": "state_voter_file_legacy",
        "ballots_sent": sent,
        "ballots_returned": returned,
        "ballots_accepted": accepted,
        "ballots_cured": cured,
        "ballots_rejected_total": rej_total,
        "rej_postal_late": rej_late,
        "rej_signature_witness_envelope": rej_swe,
        "arrived_post_eday": post,
        "returned_with_dates": returned,
        "share_arrived_by_t7": 0.5 if returned else None,
        "share_arrived_by_t3": 0.8 if returned else None,
        "share_arrived_by_t1": 0.9 if returned else None,
        "share_arrived_by_t0": round(1.0 - post / returned, 6) if returned else None,
        "late_rejection_rate": round(rej_late / returned, 6) if returned else None,
        "signature_witness_defect_rate": round(rej_swe / returned, 6) if returned else None,
    }


def _write_typed_race_parquet(nc_mod: Any, sup_df: pd.DataFrame, dest: Path) -> None:
    typed_race = apply_arrow_schema(
        sup_df[[f.name for f in nc_mod.NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA]],
        nc_mod.NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA,
    )
    pq.write_table(
        pa.Table.from_pandas(
            typed_race,
            schema=nc_mod.NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA,
            preserve_index=False,
        ),
        dest,
    )


def _assert_duckdb_invariants(nc_mod: Any, race_pq: Path, county_pq: Path) -> None:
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
                   AND (sent_res - (n_eff_null - 1)) < 11
            )
        """,
        "visible_small_cell_1_to_10": f"""
            SELECT COUNT(*) FROM read_parquet('{race_pq}')
            WHERE ballots_sent BETWEEN 1 AND 10
               OR ballots_returned BETWEEN 1 AND 10
               OR ballots_accepted BETWEEN 1 AND 10
               OR ballots_cured BETWEEN 1 AND 10
               OR ballots_rejected_total BETWEEN 1 AND 10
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
                     OR (residual - GREATEST(0, n_eff_null_non_row_supp - 1)) < 11
                   )
            )
        """

    if "arrived_post_eday" in county_cols:
        assert len(checks) == 40, f"Expected 40 DuckDB invariants, got {len(checks)}"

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


def test_canonical_2d_suppression_blocks_all_leaks_and_regressions(tmp_path: Path) -> None:
    """Block row subtraction, share_arrived_by_t0, zero-parent partners, rollovers, and n=1."""
    nc_mod = _load_nc_mod()
    rows = [
        # 37001: small rejection (1), small accepted (5), small sub-rejection (2 vs 13),
        # plus small arrived_post_eday (3) with rej_late=0 (uocava-style), plus healthy WHITE.
        _make_race_row(fips="37001", race="ASIAN", sent=50, returned=32, accepted=31, rej_late=1),
        _make_race_row(fips="37001", race="BLACK", sent=40, returned=20, accepted=5, rej_late=15),
        _make_race_row(
            fips="37001", race="HISPANIC", sent=75, returned=55, accepted=40, rej_late=2, rej_swe=13
        ),
        _make_race_row(
            fips="37001",
            race="OTHER",
            sent=80,
            returned=50,
            accepted=50,
            arrived_post_eday=3,
        ),
        _make_race_row(
            fips="37001",
            race="WHITE",
            sent=200,
            returned=180,
            accepted=150,
            rej_late=15,
            rej_swe=15,
        ),
        # 37003 (Case A): BLACK has ballots_returned=0 (smaller sent than WHITE) -> MUST pick WHITE
        # rather than BLACK so visible BLACK.ballots_returned=0 cannot prove BLACK=0.
        _make_race_row(
            fips="37003",
            county="ALEXANDER",
            race="ASIAN",
            sent=60,
            returned=40,
            accepted=37,
            cured=3,
            rej_late=3,
        ),
        _make_race_row(
            fips="37003", county="ALEXANDER", race="BLACK", sent=20, returned=0, accepted=0
        ),
        _make_race_row(
            fips="37003", county="ALEXANDER", race="WHITE", sent=200, returned=180, accepted=180
        ),
        # 37005 (Case B): BLACK has ballots_rejected_total=0 (smaller sent than WHITE) -> MUST pick
        # WHITE for rej_postal_late rather than BLACK so BLACK.rej_total=0 cannot prove late=0.
        _make_race_row(
            fips="37005",
            county="ALLEGHANY",
            race="HISPANIC",
            sent=75,
            returned=55,
            accepted=40,
            rej_late=2,
            rej_swe=13,
        ),
        _make_race_row(
            fips="37005", county="ALLEGHANY", race="BLACK", sent=65, returned=45, accepted=45
        ),
        _make_race_row(
            fips="37005",
            county="ALLEGHANY",
            race="WHITE",
            sent=200,
            returned=180,
            accepted=165,
            rej_swe=15,
        ),
        # 37007: all four rows must be hidden. INDIGENOUS (4 sent, 0 returned), TWO_OR_MORE (5, 0)
        # and BLACK (15, 12) are small cells, BLACK because 3 ballots never came back. Subtracting
        # WHITE from the county row gives what those three hold together. Each holds at least 1, so
        # the most that one of them can hold is the total less 1 for each of the others:
        #   sent         4 + 5 + 15 = 24, at most 24 - 2 = 22
        #   returned     0 + 0 + 12 = 12, at most 12
        #   unreturned   4 + 5 + 3  = 12, at most 12 - 2 = 10, so all three are proven to be 1-10
        # Only WHITE (20 unreturned) is left to add: 32 - 3 = 29.
        _make_race_row(
            fips="37007", county="ANSON", race="INDIGENOUS", sent=4, returned=0, accepted=0
        ),
        _make_race_row(
            fips="37007", county="ANSON", race="TWO_OR_MORE", sent=5, returned=0, accepted=0
        ),
        _make_race_row(
            fips="37007", county="ANSON", race="BLACK", sent=15, returned=12, accepted=12
        ),
        _make_race_row(
            fips="37007", county="ANSON", race="WHITE", sent=100, returned=80, accepted=80
        ),
        # 37015: one more BLACK ballot unreturned gives 4 + 5 + 4 - 2 = 11, so WHITE can stay.
        _make_race_row(
            fips="37015", county="BERTIE", race="INDIGENOUS", sent=4, returned=0, accepted=0
        ),
        _make_race_row(
            fips="37015", county="BERTIE", race="TWO_OR_MORE", sent=5, returned=0, accepted=0
        ),
        _make_race_row(
            fips="37015", county="BERTIE", race="BLACK", sent=16, returned=12, accepted=12
        ),
        _make_race_row(
            fips="37015", county="BERTIE", race="WHITE", sent=100, returned=80, accepted=80
        ),
        # 37009 (37177 regression): tiny positive rows (sum=8 < 11) + zero-sent sibling -> collapses
        # entire stratum into 1 ALL_SUPPRESSED row.
        _make_race_row(
            fips="37009",
            county="ASHE",
            channel="domestic_mail",
            race="BLACK",
            sent=4,
            returned=0,
            accepted=0,
        ),
        _make_race_row(
            fips="37009",
            county="ASHE",
            channel="domestic_mail",
            race="WHITE",
            sent=4,
            returned=0,
            accepted=0,
        ),
        _make_race_row(
            fips="37009",
            county="ASHE",
            channel="domestic_mail",
            race="UNDESIGNATED",
            sent=0,
            returned=0,
            accepted=0,
        ),
        # 37011: n_rows == 1 with sent >= 11 and small rej_late=2 -> collapse to ALL_SUPPRESSED.
        _make_race_row(
            fips="37011",
            county="AVERY",
            channel="uocava_mail",
            race="WHITE",
            sent=20,
            returned=18,
            accepted=16,
            rej_late=2,
        ),
        # 37013: n_rows == 1 all-zero stratum -> stays cleanly published with zero nulls.
        _make_race_row(
            fips="37013",
            county="BEAUFORT",
            channel="uocava_mail",
            race="WHITE",
            sent=0,
            returned=0,
            accepted=0,
        ),
    ]
    raw_df = pd.DataFrame(rows)
    sup_df = nc_mod.suppress_nc_mail_race_k11(raw_df)
    assert_entity_grain_pii_clean(sup_df, entity_grain="voter_aggregate")

    # 37001 checks including P0 share_arrived_by_t0 closure.
    c1 = sup_df[sup_df["county_fips_2022"] == "37001"].set_index("race")
    for rname in ("ASIAN", "BLACK"):
        for col in (
            "ballots_accepted",
            "ballots_rejected_total",
            "rej_postal_late",
            "rej_signature_witness_envelope",
            "late_rejection_rate",
            "signature_witness_defect_rate",
            "share_arrived_by_t0",
        ):
            assert pd.isna(c1.loc[rname, col]), f"{rname}.{col} leaked"
    assert pd.isna(c1.loc["HISPANIC", "rej_postal_late"])
    assert pd.isna(c1.loc["HISPANIC", "rej_signature_witness_envelope"])
    assert pd.isna(c1.loc["HISPANIC", "share_arrived_by_t0"])
    assert int(c1.loc["HISPANIC", "ballots_rejected_total"]) == 15
    assert pd.isna(c1.loc["OTHER", "share_arrived_by_t0"])

    # Case A (37003): WHITE chosen over BLACK (ret=0) for rej_total & cured.
    c3 = sup_df[sup_df["county_fips_2022"] == "37003"].set_index("race")
    assert pd.isna(c3.loc["WHITE", "ballots_rejected_total"])
    assert pd.isna(c3.loc["WHITE", "ballots_cured"])
    assert pd.isna(c3.loc["WHITE", "share_arrived_by_t0"])

    # Case B (37005): WHITE chosen over BLACK (rej_total=0) for rej_postal_late.
    c5 = sup_df[sup_df["county_fips_2022"] == "37005"].set_index("race")
    assert pd.isna(c5.loc["WHITE", "rej_postal_late"])
    assert pd.isna(c5.loc["WHITE", "rej_signature_witness_envelope"])
    assert pd.isna(c5.loc["WHITE", "share_arrived_by_t0"])

    # 37007 hides all four rows without a rollover; 37015, one ballot away, hides only three.
    for fips, shown in (("37007", {}), ("37015", {"WHITE": 100})):
        rows_left = sup_df[sup_df["county_fips_2022"] == fips].set_index("race")
        assert set(rows_left.index) == {"INDIGENOUS", "TWO_OR_MORE", "BLACK", "WHITE"}
        assert int(rows_left["k_suppressed"].sum()) == 4 - len(shown)
        assert rows_left["ballots_sent"].dropna().to_dict() == shown

    # 37177-style 37009 collapses entire stratum including zero-sent sibling.
    c9 = sup_df[sup_df["county_fips_2022"] == "37009"]
    assert len(c9) == 1
    assert c9.iloc[0]["race"] == "ALL_SUPPRESSED"
    assert bool(c9.iloc[0]["k_suppressed"]) is True

    # n_rows == 1 with sent >= 11 and small rej_late=2 collapses to ALL_SUPPRESSED.
    c11 = sup_df[sup_df["county_fips_2022"] == "37011"]
    assert len(c11) == 1
    assert c11.iloc[0]["race"] == "ALL_SUPPRESSED"
    assert bool(c11.iloc[0]["k_suppressed"]) is True

    # n_rows == 1 all-zero stays cleanly published with zero nulls.
    c13 = sup_df[sup_df["county_fips_2022"] == "37013"]
    assert len(c13) == 1
    assert bool(c13.iloc[0]["k_suppressed"]) is False
    assert int(c13.iloc[0]["ballots_sent"]) == 0

    county_agg = raw_df.groupby(
        ["Year", "election_date", "State_Abbr", "county_fips_2022", "county_name", "mail_channel"],
        as_index=False,
    )[[c for c in nc_mod.NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS if c in raw_df]].sum()
    race_pq = tmp_path / "race.parquet"
    county_pq = tmp_path / "county.parquet"
    _write_typed_race_parquet(nc_mod, sup_df, race_pq)
    county_agg.to_parquet(county_pq, index=False)

    assert_odcs_arrow_parity(
        race_pq,
        build_odcs_contract(
            nc_mod.NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA,
            nc_mod.NC_MAIL_COUNTY_RACE_SPEC,
        ),
    )
    _assert_duckdb_invariants(nc_mod, race_pq, county_pq)


def test_nc_k11_test_file_has_zero_em_en_dashes_and_zero_host_paths() -> None:
    """Match Dream #4 repo hygiene checks."""
    text = Path(__file__).read_text(encoding="utf-8")
    assert "\u2014" not in text
    assert "\u2013" not in text
    assert Path.home().as_posix() not in text


def test_rebuild_nc_aggregates_from_panel_synthetic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify rebuild_nc_aggregates_from_panel end-to-end on synthetic panel rows."""
    nc_mod = _load_nc_mod()
    real_disk_usage = shutil.disk_usage
    min_test_free = 25 * 1024**3

    def _disk_usage_with_headroom(path: Path | str) -> Any:
        usage = real_disk_usage(path)
        return usage._replace(free=max(usage.free, min_test_free))

    # Avoid failing on standard ubuntu-latest CI runners with <20 GiB free on /tmp.
    monkeypatch.setattr(shutil, "disk_usage", _disk_usage_with_headroom)
    panel_dir = tmp_path / "panel"
    out_dir = tmp_path / "out"
    panel_dir.mkdir()

    def _rows(
        *,
        fips: str,
        county: str,
        race: str,
        uocava: bool,
        status: str,
        count: int,
        send_dt: str = "2024-10-01",
        rtn_dt: str | None = "2024-10-25",
        ballot_style: str = "MAIL",
        voting_method: str = "MAIL",
    ) -> list[dict[str, Any]]:
        return [
            {
                "election_year": 2024,
                "county_fips_2022": fips,
                "county_name": county,
                "race": race,
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "ballot_style": ballot_style,
                "voting_method": voting_method,
                "ballot_status": status,
                "ballot_send_dt": send_dt,
                "ballot_rtn_dt": rtn_dt,
                "uocava_flag": uocava,
            }
            for _ in range(count)
        ]

    records: list[dict[str, Any]] = []
    # Domestic healthy + small rejection + date typo + excluded Early Voting row.
    records.extend(
        _rows(
            fips="37001",
            county="ALAMANCE",
            race="WHITE",
            uocava=False,
            status="ACCEPTED",
            count=30,
        )
    )
    records.extend(
        _rows(
            fips="37001",
            county="ALAMANCE",
            race="WHITE",
            uocava=False,
            status="RETURNED AFTER DEADLINE",
            count=12,
        )
    )
    records.extend(
        _rows(
            fips="37001",
            county="ALAMANCE",
            race="WHITE",
            uocava=False,
            status="ACCEPTED",
            count=1,
            rtn_dt="2224-01-10",
        )
    )
    records.extend(
        _rows(
            fips="37001",
            county="ALAMANCE",
            race="BLACK",
            uocava=False,
            status="ACCEPTED",
            count=20,
        )
    )
    records.extend(
        _rows(
            fips="37001",
            county="ALAMANCE",
            race="BLACK",
            uocava=False,
            status="RETURNED AFTER DEADLINE",
            count=2,
        )
    )
    records.extend(
        _rows(
            fips="37001",
            county="ALAMANCE",
            race="ASIAN",
            uocava=False,
            status="ACCEPTED",
            count=5,
        )
    )
    records.extend(
        _rows(
            fips="37001",
            county="ALAMANCE",
            race="WHITE",
            uocava=False,
            status="ACCEPTED",
            count=10,
            ballot_style="EARLY VOTING",
        )
    )
    # UOCAVA single-row stratum with small count -> collapses to ALL_SUPPRESSED.
    records.extend(
        _rows(
            fips="37003",
            county="ALEXANDER",
            race="WHITE",
            uocava=True,
            status="ACCEPTED",
            count=4,
        )
    )

    pd.DataFrame(records).to_parquet(panel_dir / "nc_absentee_panel.parquet", index=False)
    summary = nc_mod.rebuild_nc_aggregates_from_panel(panel_dir=panel_dir, out_dir=out_dir)

    assert summary["date_typos_excluded"] == 1
    assert summary["county_agg_rows"] == 2
    assert summary["county_race_k11_collapsed_strata"] == 1

    county_pq = out_dir / "nc_mail_arrival_county_agg.parquet"
    race_pq = out_dir / "nc_mail_arrival_county_race_k11.parquet"
    assert verify_parquet_receipt(county_pq)["row_count"] == 2
    assert verify_parquet_receipt(race_pq)["row_count"] == summary["county_race_k11_rows"]

    county_odcs = json.loads(
        (out_dir / "nc_mail_arrival_county_agg.odcs.json").read_text(encoding="utf-8")
    )
    race_odcs = json.loads(
        (out_dir / "nc_mail_arrival_county_race_k11.odcs.json").read_text(encoding="utf-8")
    )
    assert_odcs_arrow_parity(county_pq, county_odcs)
    assert_odcs_arrow_parity(race_pq, race_odcs)

    # Early Voting row is excluded from domestic ballots_sent (30+12+1+20+2+5 = 70).
    county_df = pd.read_parquet(county_pq)
    c1 = county_df[county_df["county_fips_2022"] == "37001"].iloc[0]
    assert int(c1["ballots_sent"]) == 70
    assert int(c1["returned_with_dates"]) == 69

    race_df = pd.read_parquet(race_pq)
    c3 = race_df[race_df["county_fips_2022"] == "37003"]
    assert len(c3) == 1
    assert c3.iloc[0]["race"] == "ALL_SUPPRESSED"
    assert bool(c3.iloc[0]["k_suppressed"]) is True

    _assert_duckdb_invariants(nc_mod, race_pq, county_pq)


def test_package_is_self_contained_and_free_of_host_paths() -> None:
    """Ensure tools/nc_mail_arrival imports no external eavs_clc modules or host paths."""
    forbidden_roots = {"companions", "eavs", "verified_voting"}
    for py_file in sorted(TOOL_DIR.rglob("*.py")):
        if ".venv" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8")
        assert Path.home().as_posix() not in text, py_file.name
        assert "\u2014" not in text, py_file.name
        assert "\u2013" not in text, py_file.name
        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_roots, (
                        py_file.name,
                        alias.name,
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_roots, (
                    py_file.name,
                    node.module,
                )


def _run_suppression_with_invariants(
    nc_mod: Any, rows: list[dict[str, Any]], tmp_path: Path
) -> pd.DataFrame:
    raw_df = pd.DataFrame(rows)
    sup_df = nc_mod.suppress_nc_mail_race_k11(raw_df)
    county_agg = raw_df.groupby(
        ["Year", "election_date", "State_Abbr", "county_fips_2022", "county_name", "mail_channel"],
        as_index=False,
    )[[c for c in nc_mod.NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS if c in raw_df]].sum()
    race_pq = tmp_path / "race.parquet"
    county_pq = tmp_path / "county.parquet"
    _write_typed_race_parquet(nc_mod, sup_df, race_pq)
    county_agg.to_parquet(county_pq, index=False)
    _assert_duckdb_invariants(nc_mod, race_pq, county_pq)
    return sup_df


def test_secondary_returned_residual_closure_and_candidate_order(tmp_path: Path) -> None:
    """Block small ballots_returned residuals and prefer ret>0 partners before ret=0 siblings."""
    nc_mod = _load_nc_mod()
    rows = [
        # 37021: two primary-suppressed rows (sent=50, ret=2) x 2 + published D(110, 90).
        _make_race_row(
            fips="37021", county="BUNCOMBE", race="ASIAN", sent=50, returned=2, accepted=2
        ),
        _make_race_row(
            fips="37021", county="BUNCOMBE", race="BLACK", sent=50, returned=2, accepted=2
        ),
        _make_race_row(
            fips="37021", county="BUNCOMBE", race="WHITE", sent=110, returned=90, accepted=90
        ),
        # 37023: variant with zero-returned sibling C(20, 0) -> must pick D(110, 90) before C.
        _make_race_row(fips="37023", county="BURKE", race="ASIAN", sent=50, returned=2, accepted=2),
        _make_race_row(fips="37023", county="BURKE", race="BLACK", sent=50, returned=2, accepted=2),
        _make_race_row(fips="37023", county="BURKE", race="OTHER", sent=20, returned=0, accepted=0),
        # Day 1 leaves 18 of D's ballots. The usual 9 would be too few to hide A and B among.
        {
            **_make_race_row(
                fips="37023", county="BURKE", race="WHITE", sent=110, returned=90, accepted=90
            ),
            "share_arrived_by_t1": 0.8,
        },
        # 37025: variant with no other ret>0 row -> collapses entire stratum to ALL_SUPPRESSED.
        _make_race_row(
            fips="37025", county="CABARRUS", race="ASIAN", sent=50, returned=2, accepted=2
        ),
        _make_race_row(
            fips="37025", county="CABARRUS", race="BLACK", sent=50, returned=2, accepted=2
        ),
        _make_race_row(
            fips="37025", county="CABARRUS", race="OTHER", sent=20, returned=0, accepted=0
        ),
        # 37027: single-row stratum with sent=50, ret=4 -> collapses to ALL_SUPPRESSED.
        _make_race_row(
            fips="37027", county="CALDWELL", race="WHITE", sent=50, returned=4, accepted=4
        ),
    ]
    sup_df = _run_suppression_with_invariants(nc_mod, rows, tmp_path)

    c21 = sup_df[sup_df["county_fips_2022"] == "37021"].set_index("race")
    assert int(c21["k_suppressed"].sum()) == 3
    assert bool(c21.loc["WHITE", "k_suppressed"]) is True

    c23 = sup_df[sup_df["county_fips_2022"] == "37023"].set_index("race")
    assert bool(c23.loc["WHITE", "k_suppressed"]) is True
    assert bool(c23.loc["OTHER", "k_suppressed"]) is False

    c25 = sup_df[sup_df["county_fips_2022"] == "37025"]
    assert len(c25) == 1
    assert c25.iloc[0]["race"] == "ALL_SUPPRESSED"
    assert bool(c25.iloc[0]["k_suppressed"]) is True

    c27 = sup_df[sup_df["county_fips_2022"] == "37027"]
    assert len(c27) == 1
    assert c27.iloc[0]["race"] == "ALL_SUPPRESSED"
    assert bool(c27.iloc[0]["k_suppressed"]) is True


def test_subcount_residual_slack_boundaries_and_dtype_safety(tmp_path: Path) -> None:
    """Block sub-count residual < 11, tight slack boundaries, and zero-row-suppression dtypes."""
    nc_mod = _load_nc_mod()
    rows = [
        # 37031: rej_postal_late = 3 + 4 = 7 < 11 alongside published 20 -> must pull WHITE(20).
        _make_race_row(
            fips="37031",
            county="CARTERET",
            race="ASIAN",
            sent=70,
            returned=50,
            accepted=30,
            rej_late=3,
            rej_swe=17,
        ),
        _make_race_row(
            fips="37031",
            county="CARTERET",
            race="BLACK",
            sent=70,
            returned=50,
            accepted=30,
            rej_late=4,
            rej_swe=16,
        ),
        _make_race_row(
            fips="37031",
            county="CARTERET",
            race="WHITE",
            sent=200,
            returned=180,
            accepted=140,
            rej_late=20,
            rej_swe=20,
        ),
        # 37033: tight boundary 5 + 6 = 11 (slack = 10 < 11) -> must pull WHITE(25).
        _make_race_row(
            fips="37033",
            county="CASWELL",
            race="ASIAN",
            sent=70,
            returned=50,
            accepted=30,
            rej_late=5,
            rej_swe=15,
        ),
        _make_race_row(
            fips="37033",
            county="CASWELL",
            race="BLACK",
            sent=70,
            returned=50,
            accepted=30,
            rej_late=6,
            rej_swe=14,
        ),
        _make_race_row(
            fips="37033",
            county="CASWELL",
            race="WHITE",
            sent=200,
            returned=180,
            accepted=130,
            rej_late=25,
            rej_swe=25,
        ),
        # 37035: 3-row boundary 4 + 4 + 4 = 12 (slack = 10 < 11) -> must pull WHITE(30).
        _make_race_row(
            fips="37035",
            county="CATAWBA",
            race="ASIAN",
            sent=70,
            returned=50,
            accepted=30,
            rej_late=4,
            rej_swe=16,
        ),
        _make_race_row(
            fips="37035",
            county="CATAWBA",
            race="BLACK",
            sent=70,
            returned=50,
            accepted=30,
            rej_late=4,
            rej_swe=16,
        ),
        _make_race_row(
            fips="37035",
            county="CATAWBA",
            race="HISPANIC",
            sent=70,
            returned=50,
            accepted=30,
            rej_late=4,
            rej_swe=16,
        ),
        _make_race_row(
            fips="37035",
            county="CATAWBA",
            race="WHITE",
            sent=200,
            returned=180,
            accepted=120,
            rej_late=30,
            rej_swe=30,
        ),
        # 37037: ballots_cured with ZERO row-level suppressions and residual=9 < 11 (dtype safety).
        _make_race_row(
            fips="37037",
            county="CHATHAM",
            race="ASIAN",
            sent=70,
            returned=50,
            accepted=50,
            cured=4,
        ),
        _make_race_row(
            fips="37037",
            county="CHATHAM",
            race="BLACK",
            sent=70,
            returned=50,
            accepted=50,
            cured=5,
        ),
        _make_race_row(
            fips="37037",
            county="CHATHAM",
            race="WHITE",
            sent=200,
            returned=180,
            accepted=180,
            cured=20,
        ),
    ]
    sup_df = _run_suppression_with_invariants(nc_mod, rows, tmp_path)

    for fips in ("37031", "37033", "37035"):
        grp = sup_df[sup_df["county_fips_2022"] == fips].set_index("race")
        assert pd.isna(grp.loc["WHITE", "rej_postal_late"]), f"{fips} WHITE.rej_postal_late leaked"

    c37 = sup_df[sup_df["county_fips_2022"] == "37037"].set_index("race")
    assert int(c37["k_suppressed"].sum()) == 0
    assert pd.isna(c37.loc["WHITE", "ballots_cured"])


def test_collapse_none_enforces_step2b_and_guards_reject_bad_inputs() -> None:
    """Enforce Step 2b slack when collapse_label_cols=None and fail closed on bad schema/counts."""
    nc_mod = _load_nc_mod()
    rows = [
        _make_race_row(
            fips="37041", county="CHOWAN", race="ASIAN", sent=50, returned=2, accepted=2
        ),
        _make_race_row(
            fips="37041", county="CHOWAN", race="BLACK", sent=50, returned=2, accepted=2
        ),
        _make_race_row(
            fips="37041", county="CHOWAN", race="WHITE", sent=110, returned=90, accepted=90
        ),
    ]
    sup_df = nc_mod.apply_k11_primary_and_complementary_suppression(
        pd.DataFrame(rows).filter(regex="^(?!share_arrived_by_t[731])"),  # no counts, no shares
        stratum_cols=("Year", "county_fips_2022", "mail_channel"),
        primary_count_col="ballots_sent",
        secondary_count_col="ballots_returned",
        suppress_value_cols=nc_mod.NC_RACE_K11_SUPPRESS_VALUE_COLS,
        subcount_rate_pairs=nc_mod.NC_RACE_K11_SUBCOUNT_RATE_PAIRS,
        paired_suppress_groups=nc_mod.NC_RACE_K11_PAIRED_SUPPRESS_GROUPS,
        stratum_complementary_cols=nc_mod.NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS,
        col_parent_bounds=nc_mod.NC_RACE_K11_COL_PARENT_BOUNDS,
        collapse_label_cols=None,
        threshold=11,
    )
    assert bool(sup_df.set_index("race").loc["WHITE", "k_suppressed"]) is True

    neg_rows = [
        _make_race_row(fips="37043", county="CLAY", race="WHITE", sent=-1, returned=0, accepted=0),
        _make_race_row(
            fips="37043", county="CLAY", race="BLACK", sent=50, returned=50, accepted=50
        ),
    ]
    with pytest.raises(ValueError, match="(?i)negative"):
        nc_mod.suppress_nc_mail_race_k11(pd.DataFrame(neg_rows))

    for bad_val, pattern in ((-0.5, "(?i)non-integer"), (3.5, "(?i)non-integer"), (True, "Bool")):
        bad_df = pd.DataFrame(rows)
        bad_df["ballots_sent"] = bad_df["ballots_sent"].astype(object)
        bad_df.at[0, "ballots_sent"] = bad_val
        with pytest.raises(ValueError, match=pattern):
            nc_mod.suppress_nc_mail_race_k11(bad_df)

    missing_df = pd.DataFrame(rows).drop(columns=["ballots_returned"])
    with pytest.raises(ValueError, match="ballots_returned"):
        nc_mod.suppress_nc_mail_race_k11(missing_df)


def test_post_step4c_rollover_and_single_row_post_eday_collapse(tmp_path: Path) -> None:
    """Collapse leaky post-Step-4c fully promoted strata and single-row post-eday leaks."""
    nc_mod = _load_nc_mod()
    rows = [
        # 37045: Step 4c promotes both rows (zero-parent hide) -> R_sent=11 across 2 rows
        # has slack 10 < 11 -> Step 4d safety net must collapse to ALL_SUPPRESSED.
        _make_race_row(
            fips="37045",
            county="CLEVELAND",
            race="ASIAN",
            sent=11,
            returned=11,
            accepted=11,
            cured=2,
        ),
        _make_race_row(
            fips="37045", county="CLEVELAND", race="BLACK", sent=0, returned=0, accepted=0
        ),
        # 37047: single-row stratum with small arrived_post_eday=3 -> collapses to ALL_SUPPRESSED.
        _make_race_row(
            fips="37047",
            county="COLUMBUS",
            race="WHITE",
            sent=50,
            returned=50,
            accepted=50,
            arrived_post_eday=3,
        ),
    ]
    sup_df = _run_suppression_with_invariants(nc_mod, rows, tmp_path)

    for fips in ("37045", "37047"):
        grp = sup_df[sup_df["county_fips_2022"] == fips]
        assert len(grp) == 1, f"{fips} failed to collapse to single rollover row"
        assert grp.iloc[0]["race"] == "ALL_SUPPRESSED"
        assert bool(grp.iloc[0]["k_suppressed"]) is True

    # Rollover path must preserve ArrowDtype just like non-rollover paths.
    assert sup_df["k_suppressed"].dtype == pd.ArrowDtype(pa.bool_())
    assert sup_df["suppression_kind"].dtype == pd.ArrowDtype(pa.string())


def test_arrived_post_eday_stratum_complementary_and_slack_closure(tmp_path: Path) -> None:
    """Block exact and residual<11 recovery of arrived_post_eday via share_arrived_by_t0."""
    nc_mod = _load_nc_mod()
    rows = [
        # 37051: 2-row UOCAVA stratum with arrived_post_eday=3 and WHITE=20.
        _make_race_row(
            fips="37051",
            county="CUMBERLAND",
            channel="uocava_mail",
            race="ASIAN",
            sent=50,
            returned=50,
            accepted=50,
            arrived_post_eday=3,
        ),
        _make_race_row(
            fips="37051",
            county="CUMBERLAND",
            channel="uocava_mail",
            race="WHITE",
            sent=200,
            returned=200,
            accepted=200,
            arrived_post_eday=20,
        ),
        # 37053: multi-row arrived_post_eday=3+4=7 < 11 alongside published WHITE=20.
        _make_race_row(
            fips="37053",
            county="CURRITUCK",
            channel="uocava_mail",
            race="ASIAN",
            sent=50,
            returned=50,
            accepted=50,
            arrived_post_eday=3,
        ),
        _make_race_row(
            fips="37053",
            county="CURRITUCK",
            channel="uocava_mail",
            race="BLACK",
            sent=50,
            returned=50,
            accepted=50,
            arrived_post_eday=4,
        ),
        _make_race_row(
            fips="37053",
            county="CURRITUCK",
            channel="uocava_mail",
            race="WHITE",
            sent=200,
            returned=200,
            accepted=200,
            arrived_post_eday=20,
        ),
    ]
    sup_df = _run_suppression_with_invariants(nc_mod, rows, tmp_path)
    assert sup_df["k_suppressed"].dtype == pd.ArrowDtype(pa.bool_())
    assert sup_df["suppression_kind"].dtype == pd.ArrowDtype(pa.string())

    for fips in ("37051", "37053"):
        grp = sup_df[sup_df["county_fips_2022"] == fips].set_index("race")
        assert pd.isna(grp.loc["WHITE", "share_arrived_by_t0"])
        assert pd.isna(grp.loc["WHITE", "arrived_post_eday"])


def test_ballots_cured_coupled_to_ballots_accepted(tmp_path: Path) -> None:
    """Enforce ballots_cured <= ballots_accepted coupling and chained zero-parent closure."""
    nc_mod = _load_nc_mod()
    rows = [
        # 37055 (a): BLACK(acc=5, cured=0), ASIAN(acc=15, cured=12), WHITE(acc=200, cured=0).
        # Publishing ASIAN.cured=12 would prove BLACK.acc <= 8 < 11.
        _make_race_row(
            fips="37055",
            county="DARE",
            race="BLACK",
            sent=50,
            returned=50,
            accepted=5,
            cured=0,
            rej_late=20,
            rej_swe=25,
        ),
        _make_race_row(
            fips="37055",
            county="DARE",
            race="ASIAN",
            sent=50,
            returned=50,
            accepted=15,
            cured=12,
            rej_late=15,
            rej_swe=20,
        ),
        _make_race_row(
            fips="37055",
            county="DARE",
            race="WHITE",
            sent=200,
            returned=200,
            accepted=200,
            cured=0,
        ),
        # 37057 (b): ASIAN(acc=50, cured=3), BLACK(acc=0, cured=0, rej_late=25, rej_swe=25).
        # Visible BLACK.acc=0 would prove BLACK.cured=0 and recover ASIAN.cured=3.
        _make_race_row(
            fips="37057",
            county="DAVIDSON",
            race="ASIAN",
            sent=50,
            returned=50,
            accepted=50,
            cured=3,
        ),
        _make_race_row(
            fips="37057",
            county="DAVIDSON",
            race="BLACK",
            sent=50,
            returned=50,
            accepted=0,
            cured=0,
            rej_late=25,
            rej_swe=25,
        ),
    ]
    sup_df = _run_suppression_with_invariants(nc_mod, rows, tmp_path)

    c55 = sup_df[sup_df["county_fips_2022"] == "37055"].set_index("race")
    assert pd.isna(c55.loc["ASIAN", "ballots_cured"])

    c57 = sup_df[sup_df["county_fips_2022"] == "37057"].set_index("race")
    assert pd.isna(c57.loc["ASIAN", "ballots_cured"])
    assert pd.isna(c57.loc["BLACK", "ballots_cured"])
    assert pd.isna(c57.loc["BLACK", "ballots_accepted"])


def test_raw_count_strict_type_guards_and_public_api_edges() -> None:
    """Reject null/bad raw count types, missing row-level suppress cols, and uncollapsed n=1."""
    nc_mod = _load_nc_mod()
    base_rows = [
        _make_race_row(
            fips="37061", county="DUPLIN", race="ASIAN", sent=50, returned=50, accepted=50, cured=2
        ),
        _make_race_row(
            fips="37061", county="DUPLIN", race="BLACK", sent=50, returned=0, accepted=0, cured=0
        ),
    ]

    nan_df = pd.DataFrame(base_rows)
    nan_df["ballots_sent"] = [np.nan, np.nan]
    with pytest.raises(ValueError, match="(?i)non-integer"):
        nc_mod.suppress_nc_mail_race_k11(nan_df)

    for bad_val in (None, pd.NA, Decimal("3.5"), Fraction(7, 2), "5", complex(1, 0), object()):
        bad_df = pd.DataFrame(base_rows)
        bad_df["ballots_sent"] = bad_df["ballots_sent"].astype(object)
        bad_df.at[0, "ballots_sent"] = bad_val
        with pytest.raises(ValueError):
            nc_mod.suppress_nc_mail_race_k11(bad_df)

    # Omitting a row-level count col from suppress_value_cols must fail closed (no infinite loop).
    with pytest.raises(ValueError, match="ballots_returned"):
        nc_mod.apply_k11_primary_and_complementary_suppression(
            pd.DataFrame(base_rows),
            stratum_cols=("Year", "county_fips_2022", "mail_channel"),
            primary_count_col="ballots_sent",
            secondary_count_col="ballots_returned",
            suppress_value_cols=("ballots_sent", "ballots_cured"),
            col_parent_bounds={"ballots_cured": "ballots_returned"},
        )

    # Single-row sub-count collapse must run even when stratum_complementary_cols=().
    sole_df = pd.DataFrame(
        [
            _make_race_row(
                fips="37063",
                county="DURHAM",
                race="WHITE",
                sent=50,
                returned=50,
                accepted=50,
                cured=3,
            )
        ]
    )
    collapsed = nc_mod.apply_k11_primary_and_complementary_suppression(
        sole_df,
        stratum_cols=("Year", "county_fips_2022", "mail_channel"),
        primary_count_col="ballots_sent",
        secondary_count_col="ballots_returned",
        suppress_value_cols=nc_mod.NC_RACE_K11_SUPPRESS_VALUE_COLS,
        subcount_rate_pairs=(("ballots_cured", None),),
        collapse_label_cols={"race": "ALL_SUPPRESSED"},
    )
    assert len(collapsed) == 1
    assert collapsed.iloc[0]["race"] == "ALL_SUPPRESSED"
    assert bool(collapsed.iloc[0]["k_suppressed"]) is True
    assert collapsed["k_suppressed"].dtype == pd.ArrowDtype(pa.bool_())
    assert collapsed["suppression_kind"].dtype == pd.ArrowDtype(pa.string())


def test_seeded_random_strata_satisfy_every_duckdb_invariant(tmp_path: Path) -> None:
    """Fuzz 500 seeded random 1-5-row strata covering post-eday and cured couplings."""
    nc_mod = _load_nc_mod()
    rng = random.Random(20261228)
    races = ("ASIAN", "BLACK", "HISPANIC", "OTHER", "WHITE")
    rows: list[dict[str, Any]] = []
    for stratum_idx in range(500):
        fips = f"37{stratum_idx:03d}"
        channel = "uocava_mail" if stratum_idx % 3 == 0 else "domestic_mail"
        n_rows = rng.randint(1, 5)
        for rname in races[:n_rows]:
            sent = rng.choice([0, rng.randint(1, 12), rng.randint(13, 60)])
            returned = 0 if sent == 0 else rng.choice([0, rng.randint(0, sent)])
            rej_late = 0 if returned == 0 else rng.choice([0, rng.randint(0, min(returned, 20))])
            rem = returned - rej_late
            rej_swe = 0 if rem == 0 else rng.choice([0, rng.randint(0, min(rem, 20))])
            rem -= rej_swe
            rej_other = 0 if rem == 0 else rng.choice([0, 0, rng.randint(0, min(rem, 15))])
            accepted = rem - rej_other
            cured = 0 if accepted == 0 else rng.choice([0, rng.randint(0, min(accepted, 15))])
            extra_post = (
                0 if accepted == 0 else rng.choice([0, 0, rng.randint(0, min(accepted, 15))])
            )
            rows.append(
                _make_race_row(
                    fips=fips,
                    county=f"C{stratum_idx:03d}",
                    channel=channel,
                    race=rname,
                    sent=sent,
                    returned=returned,
                    accepted=accepted,
                    cured=cured,
                    rej_late=rej_late,
                    rej_swe=rej_swe,
                    rej_other=rej_other,
                    arrived_post_eday=rej_late + extra_post,
                )
            )
    sup_df = _run_suppression_with_invariants(nc_mod, rows, tmp_path)
    assert sup_df["k_suppressed"].dtype == pd.ArrowDtype(pa.bool_())
    assert sup_df["suppression_kind"].dtype == pd.ArrowDtype(pa.string())
