"""Planted negative-control tests for dd-r6lb sibling k>=11 disclosure audit verifier."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import promote_h1_ring0 as prom_mod
from r2_silver_intake.cli.k11_disclosure_audit import (
    _EXCLUDED_NON_PARENT_STEM_RE,
    _check_stratum_residual,
    _discover_parent_child_pairs,
    _rate_matches_denom,
    audit_k11_small_cell_disclosure,
)


def _write_pq(tmp_path: Path, name: str, table: pa.Table) -> tuple[pq.ParquetFile, int]:
    path = tmp_path / name
    pq.write_table(table, path)
    return pq.ParquetFile(path), path.stat().st_size


@pytest.mark.parametrize("bad_k", [0, 1, 10, True, False, 11.0])
def test_rejects_invalid_threshold_fail_closed(tmp_path: Path, bad_k: object) -> None:
    pf, sz = _write_pq(tmp_path, "ok.parquet", pa.table({"voters_total": [100]}))
    with pytest.raises(ValueError, match="k11 threshold"):
        audit_k11_small_cell_disclosure(pf, parquet_bytes=sz, threshold=bad_k)  # type: ignore[arg-type]


def test_direct_small_cell_counts_and_strings_fail_closed(tmp_path: Path) -> None:
    pf, sz = _write_pq(tmp_path, "direct_int.parquet", pa.table({"county": ["A"], "votes": [7]}))
    ok, reason, _ = audit_k11_small_cell_disclosure(pf, parquet_bytes=sz)
    assert not ok and reason == "small_cell_disclosure_below_k11"

    pf_str, sz_str = _write_pq(
        tmp_path, "direct_str.parquet", pa.table({"county": ["A"], "votes": ["9"]})
    )
    ok, reason, _ = audit_k11_small_cell_disclosure(pf_str, parquet_bytes=sz_str)
    assert not ok and reason == "small_cell_disclosure_below_k11"


def test_complementary_single_suppressed_and_slack_controls(tmp_path: Path) -> None:
    # Mode 1: explicit ALL marginal row with 1 suppressed cell leaking 5.
    tbl_marg = pa.table(
        {
            "county": ["Wake", "Wake", "Wake", "Wake"],
            "party": ["ALL", "DEM", "REP", "OTH"],
            "ballots_count": [120, 100, 15, None],
        }
    )
    pf_m, sz_m = _write_pq(tmp_path, "marg_leak.parquet", tbl_marg)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_m, parquet_bytes=sz_m)
    assert not ok and reason == "k11_complementary_suppression_leak"
    assert detail["reconstructed_value"] == 5.0

    # Mode 2: repeated constant parent total column with 1 suppressed cell leaking 8.
    tbl_parent = pa.table(
        {
            "county": ["Wake", "Wake", "Wake"],
            "method": ["Mail", "Early", "Provisional"],
            "ballots_total": [120, 120, 120],
            "method_count": [80, 32, None],
        }
    )
    pf_p, sz_p = _write_pq(tmp_path, "parent_leak.parquet", tbl_parent)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_p, parquet_bytes=sz_p)
    assert not ok and reason == "k11_complementary_suppression_leak"
    assert detail["reconstructed_value"] == 8.0

    # Valid 2D complementary suppression: 2 suppressed rows, rem=20, slack=19 >= 11 -> PASS.
    tbl_ok = pa.table(
        {
            "county": ["Wake", "Wake", "Wake"],
            "method": ["Mail", "Early", "Provisional"],
            "ballots_total": [120, 120, 120],
            "method_count": [100, None, None],
        }
    )
    pf_ok, sz_ok = _write_pq(tmp_path, "comp_ok.parquet", tbl_ok)
    ok, reason, _ = audit_k11_small_cell_disclosure(pf_ok, parquet_bytes=sz_ok)
    assert ok and reason == ""

    # Insufficient slack: 2 suppressed rows, rem=12, slack=11 <= 11 (exact-pin) -> FAIL.
    tbl_slack = pa.table(
        {
            "county": ["Wake", "Wake", "Wake"],
            "method": ["Mail", "Early", "Provisional"],
            "ballots_total": [120, 120, 120],
            "method_count": [108, None, None],
        }
    )
    pf_s, sz_s = _write_pq(tmp_path, "slack_leak.parquet", tbl_slack)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_s, parquet_bytes=sz_s)
    assert not ok and reason == "k11_residual_slack_below_k11"
    assert detail["residual_slack"] == 11.0

    # Safe slack: 2 suppressed rows, rem=13, slack=12 > 11 -> PASS.
    tbl_slack_ok = pa.table(
        {
            "county": ["Wake", "Wake", "Wake"],
            "method": ["Mail", "Early", "Provisional"],
            "ballots_total": [120, 120, 120],
            "method_count": [107, None, None],
        }
    )
    pf_so, sz_so = _write_pq(tmp_path, "slack_ok.parquet", tbl_slack_ok)
    assert audit_k11_small_cell_disclosure(pf_so, parquet_bytes=sz_so)[:2] == (True, "")


def test_parent_child_remainder_fails_closed_for_1_to_10(tmp_path: Path) -> None:
    tbl_bad = pa.table(
        {
            "county": ["Durham"],
            "ballots_returned": [100],
            "ballots_accepted": [95],
        }
    )
    pf_bad, sz_bad = _write_pq(tmp_path, "pc_bad.parquet", tbl_bad)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_bad, parquet_bytes=sz_bad)
    assert not ok and reason == "parent_child_remainder_below_k11"
    assert detail["remainder"] == 5.0

    tbl_ok = pa.table(
        {
            "county": ["Durham", "Orange"],
            "ballots_returned": [100, 100],
            "ballots_accepted": [89, 100],
        }
    )
    pf_ok, sz_ok = _write_pq(tmp_path, "pc_ok.parquet", tbl_ok)
    ok, reason, _ = audit_k11_small_cell_disclosure(pf_ok, parquet_bytes=sz_ok)
    assert ok and reason == ""


def test_rounded_rate_farey_and_m4_simultaneous_denominator_leaks(tmp_path: Path) -> None:
    # Farey bound at p=6 is floor(sqrt(10^6 / 2)) = 707.
    # Float64 with non-zero 6th digit (3/703 = 0.004267) and fixed 6-decimal string ("0.004280"
    # for 3/701) both uniquely reconstruct d <= 707 and leak numerator k=3 with no visible parent.
    tbl_farey = pa.table(
        {
            "county": ["Hidden"],
            "accept_rate": [round(3 / 703, 6)],
        }
    )
    pf_f, sz_f = _write_pq(tmp_path, "farey_leak.parquet", tbl_farey)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_f, parquet_bytes=sz_f)
    assert not ok and reason == "rounded_rate_farey_leak_below_k11"
    assert detail["inferred_denominator"] == 703
    assert detail["inferred_numerator"] == 3

    tbl_farey_str = pa.table(
        {
            "county": ["Hidden"],
            "accept_rate": [f"{3 / 701:.6f}"],
        }
    )
    pf_fs, sz_fs = _write_pq(tmp_path, "farey_str_leak.parquet", tbl_farey_str)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_fs, parquet_bytes=sz_fs)
    assert not ok and reason == "rounded_rate_farey_leak_below_k11"
    assert detail["inferred_denominator"] == 701
    assert detail["inferred_numerator"] == 3

    # m=4 simultaneous leak at N=5,000, hidden d=4,995 (u=5 in 1..10), p=6 decimal places.
    n_parent, d_hidden = 5000, 4995
    tbl_m4 = pa.table(
        {
            "county": ["Mecklenburg"],
            "voters_total": [n_parent],
            "rate_a": [round(1234 / d_hidden, 6)],
            "rate_b": [round(2345 / d_hidden, 6)],
            "rate_c": [round(3456 / d_hidden, 6)],
            "rate_d": [round(4123 / d_hidden, 6)],
        }
    )
    pf_m4, sz_m4 = _write_pq(tmp_path, "m4_leak.parquet", tbl_m4)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_m4, parquet_bytes=sz_m4)
    assert not ok and reason == "rounded_rate_denominator_leak_below_k11"
    assert detail["matching_denominators"] == [4995]

    # Direct numerator leak from rate * N: round(5 / 5000, 6) = 0.001.
    tbl_num = pa.table(
        {
            "county": ["Wake"],
            "voters_total": [5000],
            "late_rate": [round(5 / 5000, 6)],
        }
    )
    pf_num, sz_num = _write_pq(tmp_path, "num_leak.parquet", tbl_num)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_num, parquet_bytes=sz_num)
    assert not ok and reason == "rounded_rate_numerator_below_k11"
    assert detail["reconstructed_numerator"] == 5

    # Clean visible-denominator >= 11 control (N=5,000, D=4,980, u=20 >= 11, all k_i >= 11).
    d_safe = 4980
    tbl_clean = pa.table(
        {
            "county": ["Mecklenburg"],
            "voters_total": [n_parent],
            "eligible_voters": [d_safe],
            "rate_a": [round(1234 / d_safe, 6)],
            "rate_b": [round(2345 / d_safe, 6)],
            "rate_c": [round(3456 / d_safe, 6)],
            "rate_d": [round(4123 / d_safe, 6)],
        }
    )
    pf_c, sz_c = _write_pq(tmp_path, "clean_visible_denom.parquet", tbl_clean)
    ok, reason, _ = audit_k11_small_cell_disclosure(pf_c, parquet_bytes=sz_c)
    assert ok and reason == ""


def test_promote_h1_ring0_honors_max_scan_bytes(tmp_path: Path) -> None:
    pf, sz = _write_pq(tmp_path, "ok.parquet", pa.table({"voters_total": [100]}))
    ok, reason, _ = prom_mod._check_k11_small_cell_disclosure(pf, parquet_bytes=sz)
    assert ok and reason == ""

    ok, reason, _ = prom_mod._check_k11_small_cell_disclosure(
        pf, parquet_bytes=sz, max_scan_bytes=10
    )
    assert not ok and reason == "k11_disclosure_unverifiable_oversized"


def test_bounded_farey_leak_runs_with_visible_parent_present(tmp_path: Path) -> None:
    # Visible parent N_max=2000 cannot admit a k>=11 multiple of 3/703 (4 * 703 = 2812 > 2000).
    tbl_703 = pa.table(
        {"county": ["Wake"], "voters_total": [2000], "cure_rate": [round(3 / 703, 6)]}
    )
    pf_703, sz_703 = _write_pq(tmp_path, "parent_farey_703.parquet", tbl_703)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_703, parquet_bytes=sz_703)
    assert not ok and reason == "rounded_rate_farey_leak_below_k11"
    assert detail["inferred_denominator"] == 703
    assert detail["min_safe_multiple"] == 4

    # Visible parent N_max=50 cannot admit a k>=11 multiple of 3/17 (4 * 17 = 68 > 50).
    tbl_17 = pa.table({"county": ["Wake"], "voters_total": [50], "cure_rate": [round(3 / 17, 6)]})
    pf_17, sz_17 = _write_pq(tmp_path, "parent_farey_17.parquet", tbl_17)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_17, parquet_bytes=sz_17)
    assert not ok and reason == "rounded_rate_farey_leak_below_k11"
    assert detail["inferred_denominator"] == 17
    assert detail["min_safe_multiple"] == 4


def test_clean_k11_tables_do_not_false_positive(tmp_path: Path) -> None:
    # (a) Independent per-rate-column denominator clearing across two different denominators.
    tbl_multi = pa.table(
        {
            "county": ["Mecklenburg"],
            "ballots_sent": [5000],
            "ballots_returned": [503],
            "reject_rate": [round(50 / 5000, 6)],
            "early_rate": [round(123 / 503, 6)],
        }
    )
    pf_m, sz_m = _write_pq(tmp_path, "multi_denom_clean.parquet", tbl_multi)
    assert audit_k11_small_cell_disclosure(pf_m, parquet_bytes=sz_m)[:2] == (True, "")

    # (b) Clean reduced ratios (14/1002 = 7/501, 12/2002 = 6/1001) admit safe multiples <= 5000.
    for name, col_val in (
        ("reduced_1002.parquet", round(14 / 1002, 6)),
        ("reduced_2002_p6.parquet", round(12 / 2002, 6)),
        ("reduced_2002_p7.parquet", f"{12 / 2002:.7f}"),
    ):
        tbl_r = pa.table({"county": ["Wake"], "voters_total": [5000], "accept_rate": [col_val]})
        pf_r, sz_r = _write_pq(tmp_path, name, tbl_r)
        assert audit_k11_small_cell_disclosure(pf_r, parquet_bytes=sz_r)[:2] == (True, ""), name

    # (c) Unrelated per-row count column tying across rows is NOT a Mode-2 stratum marginal.
    tbl_tied = pa.table(
        {
            "county": ["Wake", "Wake"],
            "race": ["WHITE", "BLACK"],
            "ballots_accepted": [50, 50],
            "ballots_rejected": [45, None],
        }
    )
    pf_t, sz_t = _write_pq(tmp_path, "unrelated_tied_col.parquet", tbl_tied)
    assert audit_k11_small_cell_disclosure(pf_t, parquet_bytes=sz_t)[:2] == (True, "")


def test_m12_wilson_ci_endpoints_do_not_false_positive_while_real_rate_leak_fails(
    tmp_path: Path,
) -> None:
    # Clean disparity row with Wilson 95% CI endpoints that happen to sit near small fractions
    # (e.g. 12 / 1000 has Wilson hi ~ 0.020901 which would trigger Farey if treated as k/d).
    tbl_ci = pa.table(
        {
            "Year": [2024, 2024],
            "State_Abbr": ["NC", "NC"],
            "geo_level": ["state", "state"],
            "geo_id": ["NC", "NC"],
            "return_channel_scope": ["mail_only", "mail_only"],
            "outcome_metric": ["rej_postal_late_rate", "rej_postal_late_rate"],
            "race_group": ["white_nh", "black_nh"],
            "is_k11_suppressed": [False, False],
            "denominator_n": [1000, 1000],
            "numerator_n": [12.0, 20.0],
            "rate_est": [0.012, 0.02],
            "rate_se_dual_bootstrap": [0.003443, 0.004427],
            "rate_ci95_lo": [0.006873, 0.012976],
            "rate_ci95_hi": [0.020874, 0.030715],
            "disparity_ci95_lo_pp": [None, -0.3512],
            "disparity_ci95_hi_pp": [None, 1.9876],
        }
    )
    pf_ci, sz_ci = _write_pq(tmp_path, "wilson_ci_clean.parquet", tbl_ci)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_ci, parquet_bytes=sz_ci)
    assert ok and reason == "", (reason, detail)
    assert detail["rate_cols_checked"] == 1

    # Real leaky rate_est (3/703 without safe visible numerator/denom) MUST still fail.
    tbl_bad_rate = pa.table(
        {
            "county": ["Hidden"],
            "rate_est": [round(3 / 703, 6)],
            "rate_ci95_lo": [0.001453],
            "rate_ci95_hi": [0.012465],
        }
    )
    pf_br, sz_br = _write_pq(tmp_path, "real_rate_leak.parquet", tbl_bad_rate)
    ok_b, reason_b, _ = audit_k11_small_cell_disclosure(pf_br, parquet_bytes=sz_br)
    assert not ok_b and reason_b == "rounded_rate_farey_leak_below_k11"


def test_b1_shared_denom_and_b2a_cross_measure_leaks_rejected_by_audit(tmp_path: Path) -> None:
    def _row(
        geo_level: str,
        geo_id: str,
        metric: str,
        race: str,
        sup: bool,
        den: int | None,
        num: float | None,
    ) -> dict[str, object]:
        return {
            "Year": 2024,
            "election_type": "general",
            "State_Abbr": "NC",
            "geo_level": geo_level,
            "geo_id": geo_id,
            "return_channel_scope": "mail_only",
            "outcome_metric": metric,
            "race_group": race,
            "estimator_method": "self_reported_exact",
            "is_k11_suppressed": sup,
            "denominator_n": den,
            "numerator_n": num,
        }

    # B1 within-geo shared-denominator union: each individual metric has 2 hidden races
    # (late: a+b, sig: a+c, env: a+d), passing single-metric checks, while the shared-denominator
    # union leaves ONLY race A hidden!
    b1_rows = [
        _row("county", "37001", "rej_postal_late_rate", "a", True, None, None),
        _row("county", "37001", "rej_signature_mismatch_rate", "a", True, None, None),
        _row("county", "37001", "rej_objective_envelope_rate", "a", True, None, None),
        _row("county", "37001", "rej_postal_late_rate", "b", True, None, None),
        _row("county", "37001", "rej_signature_mismatch_rate", "b", False, 50, 0.0),
        _row("county", "37001", "rej_objective_envelope_rate", "b", False, 50, 0.0),
        _row("county", "37001", "rej_postal_late_rate", "c", False, 60, 0.0),
        _row("county", "37001", "rej_signature_mismatch_rate", "c", True, None, None),
        _row("county", "37001", "rej_objective_envelope_rate", "c", False, 60, 0.0),
        _row("county", "37001", "rej_postal_late_rate", "d", False, 70, 0.0),
        _row("county", "37001", "rej_signature_mismatch_rate", "d", False, 70, 0.0),
        _row("county", "37001", "rej_objective_envelope_rate", "d", True, None, None),
    ]
    pf_b1, sz_b1 = _write_pq(tmp_path, "b1_shared_geo.parquet", pa.Table.from_pylist(b1_rows))
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_b1, parquet_bytes=sz_b1)
    assert not ok and reason == "shared_denominator_single_group_disclosure"
    assert detail == {"unsafe_geo_strata": 1}

    # B2a returned vs arrival-date base differs by 4 (in 1..10).
    b2a_arr = [
        _row("state", "NC", "rej_postal_late_rate", "white_nh", False, 200, 20.0),
        _row("state", "NC", "late_arrival_t3_t0_share", "white_nh", False, 196, 30.0),
    ]
    pf_a, sz_a = _write_pq(tmp_path, "b2a_arr.parquet", pa.Table.from_pylist(b2a_arr))
    ok_a, reason_a, detail_a = audit_k11_small_cell_disclosure(pf_a, parquet_bytes=sz_a)
    assert not ok_a and reason_a == "cross_measure_difference_below_k11"
    assert detail_a == {"unsafe_cross_measure_cells": 1}

    # B2a curable denominator minus cured minus envelope leaves 3 (in 1..10).
    b2a_cure = [
        _row("state", "NC", "cure_completion_rate", "white_nh", False, 35, 15.0),
        _row("state", "NC", "rej_objective_envelope_rate", "white_nh", False, 200, 17.0),
    ]
    pf_c, sz_c = _write_pq(tmp_path, "b2a_cure.parquet", pa.Table.from_pylist(b2a_cure))
    ok_c, reason_c, detail_c = audit_k11_small_cell_disclosure(pf_c, parquet_bytes=sz_c)
    assert not ok_c and reason_c == "cross_measure_difference_below_k11"
    assert detail_c == {"unsafe_cross_measure_cells": 1}

    # HIGH-1: each individual metric has 2 hidden races (rej_*: a+b, late_arrival: b+c),
    # while the 4-metric union {rej_*, late_arrival} leaves ONLY race B hidden!
    h1_rows = [
        _row("county", "37001", "rej_postal_late_rate", "a", True, None, None),
        _row("county", "37001", "rej_signature_mismatch_rate", "a", True, None, None),
        _row("county", "37001", "rej_objective_envelope_rate", "a", True, None, None),
        _row("county", "37001", "late_arrival_t3_t0_share", "a", False, 50, 20.0),
        _row("county", "37001", "rej_postal_late_rate", "b", True, None, None),
        _row("county", "37001", "rej_signature_mismatch_rate", "b", True, None, None),
        _row("county", "37001", "rej_objective_envelope_rate", "b", True, None, None),
        _row("county", "37001", "late_arrival_t3_t0_share", "b", True, None, None),
        _row("county", "37001", "rej_postal_late_rate", "c", False, 80, 0.0),
        _row("county", "37001", "rej_signature_mismatch_rate", "c", False, 80, 0.0),
        _row("county", "37001", "rej_objective_envelope_rate", "c", False, 80, 0.0),
        _row("county", "37001", "late_arrival_t3_t0_share", "c", True, None, None),
    ]
    pf_h1, sz_h1 = _write_pq(tmp_path, "h1_arr_leak.parquet", pa.Table.from_pylist(h1_rows))
    ok_h1, reason_h1, _ = audit_k11_small_cell_disclosure(pf_h1, parquet_bytes=sz_h1)
    assert not ok_h1 and reason_h1 == "shared_denominator_single_group_disclosure"


def test_grain_prefixed_totals_admitted_while_entity_counts_stay_excluded(tmp_path: Path) -> None:
    # Grain-prefixed population totals are admitted as parent totals, catching remainder leaks.
    for parent_col in ("county_t0_total", "county_total_ballots", "state_voters_total"):
        assert not _EXCLUDED_NON_PARENT_STEM_RE.search(parent_col), parent_col
    tbl_leak = pa.table(
        {
            "county_fips_2022": ["37183"],
            "county_t0_total": [100],
            "voter_count": [95],
        }
    )
    pf_leak, sz_leak = _write_pq(tmp_path, "county_t0_remainder_leak.parquet", tbl_leak)
    ok, reason, detail = audit_k11_small_cell_disclosure(pf_leak, parquet_bytes=sz_leak)
    assert not ok and reason == "parent_child_remainder_below_k11"
    assert detail["parent_col"] == "county_t0_total"
    assert detail["child_col"] == "voter_count"
    assert detail["remainder"] == 5.0

    # Clean churn table with grain-prefixed `county_t0_total` clears its rate without Farey FPs.
    tbl_clean_churn = pa.table(
        {
            "county_fips_2022": ["37183"],
            "county_t0_total": [1000],
            "voter_count": [14],
            "voter_churn_rate": [round(14 / 1000, 6)],
        }
    )
    pf_cc, sz_cc = _write_pq(tmp_path, "county_t0_clean_churn.parquet", tbl_clean_churn)
    assert audit_k11_small_cell_disclosure(pf_cc, parquet_bytes=sz_cc)[:2] == (True, "")

    # Entity-count columns stay excluded so they are never mistaken for population totals.
    excluded_entity_cols = (
        "county_count",
        "n_counties_total",
        "total_counties",
        "counties",
        "counties_with_blanks",
        "precinct_count",
        "precinct_tot",
        "pollplace_tot",
        "total_jurisdictions",
        "num_precincts",
        "source_r2_key_count",
        "districts_total",
    )
    for col in excluded_entity_cols:
        assert _EXCLUDED_NON_PARENT_STEM_RE.search(col), col

    tbl_entity_counts = pa.table(
        {
            "state": ["NC"],
            "county_count": [20],
            "n_counties_total": [20],
            "total_jurisdictions": [20],
            "voters_total": [1000],
            "voter_count": [15],
        }
    )
    pf_ec, sz_ec = _write_pq(tmp_path, "entity_counts_excluded.parquet", tbl_entity_counts)
    assert audit_k11_small_cell_disclosure(pf_ec, parquet_bytes=sz_ec)[:2] == (True, "")

    # Direct parent-child discovery check with entity counts = 5 (never mistaken for parent totals).
    entity_parsed: dict[str, list[tuple[float | None, bool]]] = {
        "county_count": [(5.0, False)],
        "n_counties_total": [(5.0, False)],
        "total_jurisdictions": [(5.0, False)],
        "voter_count": [(3.0, False)],
    }
    assert _discover_parent_child_pairs(list(entity_parsed.keys()), entity_parsed, None) == []


def test_grim_bound_catches_half_up_rate_leaks(tmp_path: Path) -> None:
    # Direct GRIM check: 1/8 = 0.125 rounds half-up to 0.13 and half-to-even to 0.12.
    assert _rate_matches_denom(0.13, 2, 8)
    assert _rate_matches_denom(0.12, 2, 8)
    assert not _rate_matches_denom(0.14, 2, 8)

    # Hidden denominator leak: N=12, hidden d=8 (u=4 < 11), rate=1/8 rounded half-up to 0.13.
    tbl_denom = pa.table(
        {
            "county": ["Wake"],
            "voters_total": [12],
            "accept_rate": [0.13],
        }
    )
    pf_d, sz_d = _write_pq(tmp_path, "grim_half_up_denom.parquet", tbl_denom)
    ok_d, reason_d, detail_d = audit_k11_small_cell_disclosure(pf_d, parquet_bytes=sz_d)
    assert not ok_d and reason_d == "rounded_rate_denominator_leak_below_k11"
    assert detail_d["matching_denominators"] == [8]

    # Direct numerator leak: N=16, k=2 (2/16 = 0.125) rounded half-up to 0.13 at 2 decimals.
    tbl_num = pa.table(
        {
            "county": ["Wake"],
            "voters_total": [16],
            "accept_rate": [0.13],
        }
    )
    pf_n, sz_n = _write_pq(tmp_path, "grim_half_up_num.parquet", tbl_num)
    ok_n, reason_n, detail_n = audit_k11_small_cell_disclosure(pf_n, parquet_bytes=sz_n)
    assert not ok_n and reason_n == "rounded_rate_numerator_below_k11"
    assert detail_n["reconstructed_numerator"] == 2

    # Unbounded Farey leak: 5/16 = 0.3125 rounded half-up to 0.313 at 3 decimals.
    tbl_f = pa.table({"county": ["Hidden"], "accept_rate": [0.313]})
    pf_f, sz_f = _write_pq(tmp_path, "grim_half_up_farey.parquet", tbl_f)
    ok_f, reason_f, detail_f = audit_k11_small_cell_disclosure(pf_f, parquet_bytes=sz_f)
    assert not ok_f and reason_f == "rounded_rate_farey_leak_below_k11"
    assert detail_f["inferred_denominator"] == 16
    assert detail_f["inferred_numerator"] == 5


def test_stratum_residual_closes_zero_visible_fail_open_without_optional_null_fp(
    tmp_path: Path,
) -> None:
    # Mode 1 (ALL=11, 2 suppressed, n_vis == 0): slack = 11 - 1 = 10 < 11 -> FAIL CLOSED.
    tbl_all11 = pa.table(
        {
            "county": ["Wake", "Wake", "Wake"],
            "party": ["ALL", "DEM", "REP"],
            "ballots_count": [11, None, None],
        }
    )
    pf_11, sz_11 = _write_pq(tmp_path, "all11_zero_vis.parquet", tbl_all11)
    ok_11, reason_11, detail_11 = audit_k11_small_cell_disclosure(pf_11, parquet_bytes=sz_11)
    assert not ok_11 and reason_11 == "k11_residual_slack_below_k11"
    assert detail_11["residual_slack"] == 10.0

    # Mode 1 (ALL=12, 2 suppressed, n_vis == 0): slack = 12 - 1 = 11 <= 11 (exact-pin) -> FAIL.
    tbl_all12 = pa.table(
        {
            "county": ["Wake", "Wake", "Wake"],
            "party": ["ALL", "DEM", "REP"],
            "ballots_count": [12, None, None],
        }
    )
    pf_12, sz_12 = _write_pq(tmp_path, "all12_zero_vis.parquet", tbl_all12)
    ok_12, reason_12, detail_12 = audit_k11_small_cell_disclosure(pf_12, parquet_bytes=sz_12)
    assert not ok_12 and reason_12 == "k11_residual_slack_below_k11"
    assert detail_12["residual_slack"] == 11.0

    # Mode 1 (ALL=13, 2 suppressed, n_vis == 0): slack = 13 - 1 = 12 > 11 -> PASS.
    tbl_all13 = pa.table(
        {
            "county": ["Wake", "Wake", "Wake"],
            "party": ["ALL", "DEM", "REP"],
            "ballots_count": [13, None, None],
        }
    )
    pf_13, sz_13 = _write_pq(tmp_path, "all13_zero_vis.parquet", tbl_all13)
    assert audit_k11_small_cell_disclosure(pf_13, parquet_bytes=sz_13)[:2] == (True, "")

    # Mode 1 (ALL=10, 1 suppressed, n_vis == 0): direct helper check -> FAIL CLOSED.
    ok_10, reason_10, detail_10 = _check_stratum_residual(
        col="ballots_count",
        stratum_col="party",
        marginal_total=10.0,
        entries=[(None, False)],
        threshold=11,
        marginal_source="marginal_row",
    )
    assert not ok_10 and reason_10 == "k11_complementary_suppression_leak"
    assert detail_10["reconstructed_value"] == 10.0

    # Mode 1 (ALL=15, 1 explicitly suppressed string cell, n_vis == 0) -> FAIL CLOSED.
    tbl_all15_sup = pa.table(
        {
            "county": ["Wake", "Wake"],
            "party": ["ALL", "DEM"],
            "ballots_count": ["15", "*"],
        }
    )
    pf_15, sz_15 = _write_pq(tmp_path, "all15_explicit_sup.parquet", tbl_all15_sup)
    ok_15, reason_15, detail_15 = audit_k11_small_cell_disclosure(pf_15, parquet_bytes=sz_15)
    assert not ok_15 and reason_15 == "k11_complementary_suppression_leak"
    assert detail_15["reconstructed_value"] == 15.0

    # Mode 2 with explicit string suppression tokens (n_vis == 0, total=11, 2 sup) -> FAIL CLOSED.
    tbl_m2_sup = pa.table(
        {
            "county": ["Wake", "Wake"],
            "method": ["Mail", "Early"],
            "ballots_total": [11, 11],
            "method_count": ["*", "*"],
        }
    )
    pf_m2s, sz_m2s = _write_pq(tmp_path, "m2_explicit_sup_zero_vis.parquet", tbl_m2_sup)
    ok_m2s, reason_m2s, detail_m2s = audit_k11_small_cell_disclosure(pf_m2s, parquet_bytes=sz_m2s)
    assert not ok_m2s and reason_m2s == "k11_residual_slack_below_k11"
    assert detail_m2s["residual_slack"] == 10.0

    # Mode 2 with explicit string suppression tokens (n_vis == 0, total=12, 2 sup) -> FAIL.
    tbl_m2_sup_12 = pa.table(
        {
            "county": ["Wake", "Wake"],
            "method": ["Mail", "Early"],
            "ballots_total": [12, 12],
            "method_count": ["*", "*"],
        }
    )
    pf_m2s12, sz_m2s12 = _write_pq(tmp_path, "m2_explicit_sup_12.parquet", tbl_m2_sup_12)
    ok_m2s12, reason_m2s12, detail_m2s12 = audit_k11_small_cell_disclosure(
        pf_m2s12, parquet_bytes=sz_m2s12
    )
    assert not ok_m2s12 and reason_m2s12 == "k11_residual_slack_below_k11"
    assert detail_m2s12["residual_slack"] == 11.0

    # Mode 2 with explicit string suppression tokens (n_vis == 0, total=13, 2 sup) -> PASS.
    tbl_m2_sup_ok = pa.table(
        {
            "county": ["Wake", "Wake"],
            "method": ["Mail", "Early"],
            "ballots_total": [13, 13],
            "method_count": ["*", "*"],
        }
    )
    pf_m2so, sz_m2so = _write_pq(tmp_path, "m2_explicit_sup_ok.parquet", tbl_m2_sup_ok)
    assert audit_k11_small_cell_disclosure(pf_m2so, parquet_bytes=sz_m2so)[:2] == (True, "")

    # Mode 2 all-NULL optional numeric column (n_vis == 0, no suppression tokens) -> PASS (0 FP).
    tbl_m2_opt = pa.table(
        {
            "county": pa.array(["Wake", "Wake"], type=pa.string()),
            "method": pa.array(["Mail", "Early"], type=pa.string()),
            "ballots_total": pa.array([11, 11], type=pa.int64()),
            "optional_cured_count": pa.array([None, None], type=pa.int64()),
        }
    )
    pf_m2o, sz_m2o = _write_pq(tmp_path, "m2_optional_all_null.parquet", tbl_m2_opt)
    assert audit_k11_small_cell_disclosure(pf_m2o, parquet_bytes=sz_m2o)[:2] == (True, "")


def test_stratum_residual_float64_epsilon_exact_pin_and_zero_residual(tmp_path: Path) -> None:
    # IEEE-754 drift above 12.0: 100.7 - (50.3 + 38.4) == 12.000000000000014 -> FAIL (slack 11).
    tbl_exact_pin = pa.table(
        {
            "county": ["Wake"] * 5,
            "party": ["ALL", "DEM", "REP", "LIB", "GRN"],
            "ballots_count": [100.7, 50.3, 38.4, None, None],
        }
    )
    pf_ep, sz_ep = _write_pq(tmp_path, "float_exact_pin_12.parquet", tbl_exact_pin)
    ok_ep, reason_ep, detail_ep = audit_k11_small_cell_disclosure(pf_ep, parquet_bytes=sz_ep)
    assert not ok_ep and reason_ep == "k11_residual_slack_below_k11"
    assert detail_ep["residual_slack"] == 11.0

    # IEEE-754 drift above 0.0: 100.7 - (50.3 + 50.4) == 1.42e-14 -> PASS (true zero residual).
    tbl_zero = pa.table(
        {
            "county": ["Wake"] * 5,
            "party": ["ALL", "DEM", "REP", "LIB", "GRN"],
            "ballots_count": [100.7, 50.3, 50.4, None, None],
        }
    )
    pf_z, sz_z = _write_pq(tmp_path, "float_zero_residual.parquet", tbl_zero)
    assert audit_k11_small_cell_disclosure(pf_z, parquet_bytes=sz_z)[:2] == (True, "")


def test_mode2_excludes_suppression_meta_continues_past_null_total_and_catches_all_hidden(
    tmp_path: Path,
) -> None:
    # (a) CVR exact-pin leak with is_suppressed/suppression_reason + 1 NULL parent-total row.
    # Previously dim_cols kept is_suppressed/suppression_reason and 1 NULL total aborted Mode 2!
    tbl_cvr = pa.table(
        {
            "Year": [2025, 2025, 2025, 2025, 2025, 2025],
            "county_fips_2022": ["13287", "13287", "13287", "13287", "13999", "13999"],
            "voting_method_group": ["early", "eday", "mail", "prov", "early", "eday"],
            "county_total_ballots": [909, 909, 909, 909, None, None],
            "ballots_cast": [401, 496, None, None, None, None],
            "is_suppressed": [False, False, True, True, True, True],
            "suppression_reason": ["none", "none", "k11", "k11", "k11", "k11"],
        }
    )
    pf_cvr, sz_cvr = _write_pq(tmp_path, "cvr_mode2_leak.parquet", tbl_cvr)
    ok_c, reason_c, detail_c = audit_k11_small_cell_disclosure(pf_cvr, parquet_bytes=sz_cvr)
    assert not ok_c and reason_c == "k11_residual_slack_below_k11"
    assert detail_c["residual_slack"] == 11.0

    # (b) TX SB1 all-hidden group (n_vis == 0) under visible total=12 with boolean flag -> FAIL.
    tbl_all_hid = pa.table(
        {
            "Year": [2022, 2022, 2022, 2022],
            "county_fips_2022": ["48001", "48001", "48003", "48003"],
            "reject_reason": ["A", "B", "A", "B"],
            "county_stage_total": [12, 12, None, None],
            "record_count": pa.array([None, None, None, None], type=pa.int64()),
            "is_k11_suppressed": [True, True, True, True],
            "suppression_reason": ["k11_suppressed"] * 4,
        }
    )
    pf_ah, sz_ah = _write_pq(tmp_path, "tx_all_hidden_12.parquet", tbl_all_hid)
    ok_ah, reason_ah, detail_ah = audit_k11_small_cell_disclosure(pf_ah, parquet_bytes=sz_ah)
    assert not ok_ah and reason_ah == "k11_residual_slack_below_k11"
    assert detail_ah["residual_slack"] == 11.0

    # (c) Safe control: visible total=13 (2 sup -> slack=12 > 11) + NULL total group -> PASS.
    tbl_safe = pa.table(
        {
            "Year": [2022, 2022, 2022, 2022],
            "county_fips_2022": ["48001", "48001", "48003", "48003"],
            "reject_reason": ["A", "B", "A", "B"],
            "county_stage_total": [13, 13, None, None],
            "record_count": pa.array([None, None, None, None], type=pa.int64()),
            "is_k11_suppressed": [True, True, True, True],
            "suppression_reason": ["k11_suppressed"] * 4,
        }
    )
    pf_s, sz_s = _write_pq(tmp_path, "tx_all_hidden_13.parquet", tbl_safe)
    assert audit_k11_small_cell_disclosure(pf_s, parquet_bytes=sz_s)[:2] == (True, "")


def test_mode2_p1_1_mixed_null_total_all_suppressed_sibling_dim_and_sub_dim_total(
    tmp_path: Path,
) -> None:
    # (a) Mixed NULL / non-NULL parent total in the same group still uses visible constant 50.
    tbl_mixed = pa.table(
        {
            "Year": [2022, 2022, 2022],
            "county_fips_2022": ["48001", "48001", "48001"],
            "reject_reason": ["R1", "R2", "R3"],
            "county_stage_total": pa.array([50, 50, None], type=pa.int64()),
            "record_count": pa.array([25, 20, None], type=pa.int64()),
            "is_k11_suppressed": [False, False, True],
        }
    )
    pf_m, sz_m = _write_pq(tmp_path, "mode2_mixed_null_total.parquet", tbl_mixed)
    ok_m, reason_m, detail_m = audit_k11_small_cell_disclosure(pf_m, parquet_bytes=sz_m)
    assert not ok_m and reason_m == "k11_complementary_suppression_leak"
    assert detail_m["reconstructed_value"] == 5.0

    # (b) Sibling dim (reject_category) splitting rows when EVERY group has >=1 suppressed row
    # (so short == 0 and no 100%-visible group exists) -> MUST still unite and catch R1 = 5!
    tbl_sib = pa.table(
        {
            "Year": [2022, 2022, 2022],
            "county_fips_2022": ["48001", "48001", "48001"],
            "record_stage": ["ballot_rejected"] * 3,
            "reject_category": ["CatA", "CatB", "CatC"],
            "reject_reason": ["R1", "R2", "R3"],
            "county_stage_total": [50, 50, 50],
            "record_count": pa.array([None, 25, 20], type=pa.int64()),
            "is_k11_suppressed": [True, False, False],
        }
    )
    pf_sb, sz_sb = _write_pq(tmp_path, "mode2_sib_split.parquet", tbl_sib)
    ok_sb, reason_sb, detail_sb = audit_k11_small_cell_disclosure(pf_sb, parquet_bytes=sz_sb)
    assert not ok_sb and reason_sb == "k11_complementary_suppression_leak"
    assert detail_sb["reconstructed_value"] == 5.0

    # (c) Non-overall stratification_dim='party' with its own dim_total=50 and 2 suppressed rows
    # (passes single_group_stratum_disclosure!) -> Mode 2 MUST catch rem=11, slack=10 <= 11!
    tbl_subdim = pa.table(
        {
            "county_fips_2022": ["37001"] * 4,
            "stratification_dim": ["overall", "party", "party", "party"],
            "stratum_value": ["ALL", "DEM", "REP", "UNA"],
            "dim_total": [100, 50, 50, 50],
            "voter_count": pa.array([100, 39, None, None], type=pa.int64()),
            "is_suppressed": [False, False, True, True],
        }
    )
    pf_sd, sz_sd = _write_pq(tmp_path, "mode2_subdim_leak.parquet", tbl_subdim)
    ok_sd, reason_sd, detail_sd = audit_k11_small_cell_disclosure(pf_sd, parquet_bytes=sz_sd)
    assert not ok_sd and reason_sd == "k11_residual_slack_below_k11"
    assert detail_sd["residual_slack"] == 10.0
