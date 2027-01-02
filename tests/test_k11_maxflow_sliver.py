"""Planted negative controls for 2D Dinic max-flow and cross-table geo-sliver publish gates."""

from __future__ import annotations

from fractions import Fraction

import pyarrow as pa
import pytest

import publish_gates
from tools.r2_silver_intake.r2_silver_intake.k11_strata import (
    audit_2d_maxflow_disclosure,
    audit_2d_table_maxflow_disclosure,
    audit_cross_table_geo_slivers,
    solve_2d_suppression_bounds,
)


def _check_cut_identity(
    cert,
    row_totals: dict[str, int],
    col_totals: dict[str, int],
    positive_hidden: bool,
) -> None:
    lb = 1 if positive_hidden else 0
    expected = cert.row_margin_sum - cert.col_margin_sum - lb * (cert.cut_hidden_count - 1)
    assert cert.upper_bound == expected
    assert sum(row_totals[r] for r in cert.min_cut_rows) == cert.row_margin_sum
    assert (
        sum(v for k, v in col_totals.items() if k not in cert.min_cut_cols) == cert.col_margin_sum
    )


def test_maxflow_all_11_vs_12_vs_13_n_sup_2_positive_hidden() -> None:
    # ALL=11, n_sup=2 under x >= 1 -> [1, 10], U=10 < 11 -> CAUGHT.
    r_11, c_11 = {"r0": 11, "r1": 50}, {"c0": 30, "c1": 31}
    cells = [("r0", "c0"), ("r0", "c1"), ("r1", "c0"), ("r1", "c1")]
    res_11 = solve_2d_suppression_bounds(r_11, c_11, cells, positive_hidden=True)
    assert not res_11.ok and res_11.feasible
    assert res_11.reason == "k11_2d_maxflow_upper_bound_below_k11"
    v_map = {(v.row_key, v.col_key): v for v in res_11.violations}
    assert ("r0", "c0") in v_map and ("r0", "c1") in v_map
    assert (v_map[("r0", "c0")].lower_bound, v_map[("r0", "c0")].upper_bound) == (1, 10)
    _check_cut_identity(v_map[("r0", "c0")], r_11, c_11, True)

    # ALL=12, n_sup=2 under x >= 1 -> [1, 11], U=11 <= 11 (exact-pin boundary) -> CAUGHT.
    r_12, c_12 = {"r0": 12, "r1": 50}, {"c0": 30, "c1": 32}
    res_12 = solve_2d_suppression_bounds(r_12, c_12, cells, positive_hidden=True)
    assert not res_12.ok and res_12.reason == "k11_2d_maxflow_exact_pin_boundary"

    # ALL=13, n_sup=2 under x >= 1 -> [1, 12], U=12 > 11 -> PASSES.
    r_13, c_13 = {"r0": 13, "r1": 50}, {"c0": 30, "c1": 33}
    res_13 = solve_2d_suppression_bounds(r_13, c_13, cells, positive_hidden=True)
    assert res_13.ok and res_13.feasible and res_13.violations == ()
    b_map = {(b.row_key, b.col_key): b for b in res_13.bounds}
    assert (b_map[("r0", "c0")].lower_bound, b_map[("r0", "c0")].upper_bound) == (1, 12)


def test_maxflow_bridge_trap_all_degree_ge_2_and_safe_cycle() -> None:
    # Every row/col has >= 2 hidden cells and every 1D marginal >= 95, yet bridge (r1, c2) == 5.
    row_totals = {"r0": 100, "r1": 105, "r2": 100, "r3": 100}
    col_totals = {"c0": 100, "c1": 100, "c2": 110, "c3": 95}
    bridge_cells = [
        ("r0", "c0"),
        ("r0", "c1"),
        ("r1", "c0"),
        ("r1", "c1"),
        ("r1", "c2"),
        ("r2", "c2"),
        ("r2", "c3"),
        ("r3", "c2"),
        ("r3", "c3"),
    ]
    res = solve_2d_suppression_bounds(row_totals, col_totals, bridge_cells, positive_hidden=True)
    assert not res.ok and res.feasible
    assert res.reason == "k11_2d_exact_pin_disclosure"
    assert len(res.violations) == 1
    cert = res.violations[0]
    assert (cert.row_key, cert.col_key) == ("r1", "c2")
    assert (cert.lower_bound, cert.upper_bound) == (5, 5)
    assert cert.min_cut_rows == ("r0", "r1")
    assert cert.min_cut_cols == ("c2", "c3")
    assert cert.lower_cut_rows == ("r0", "r1")
    assert cert.lower_cut_cols == ("c0", "c1")
    _check_cut_identity(cert, row_totals, col_totals, True)

    # Safe 2D bipartite 6-cycle: every cell in [1, 29] -> PASSES.
    r_safe = {"r0": 30, "r1": 30, "r2": 30}
    c_safe = {"c0": 30, "c1": 30, "c2": 30}
    cycle = [("r0", "c0"), ("r0", "c1"), ("r1", "c1"), ("r1", "c2"), ("r2", "c2"), ("r2", "c0")]
    assert audit_2d_maxflow_disclosure(r_safe, c_safe, cycle, positive_hidden=True).ok


def test_maxflow_table_and_publish_gate_integration() -> None:
    tbl_leaky = pa.table(
        {
            "county": ["r0", "r0", "r0", "r1", "r1", "r1", "ALL", "ALL"],
            "race": ["c0", "c1", "ALL", "c0", "c1", "ALL", "c0", "c1"],
            "voters": [None, None, 11, None, None, 50, 30, 31],
            "is_k11_suppressed": [True, True, False, True, True, False, False, False],
        }
    )
    res = audit_2d_table_maxflow_disclosure(
        tbl_leaky,
        row_col="county",
        col_col="race",
        value_col="voters",
        flag_cols=("is_k11_suppressed",),
    )
    assert not res.ok
    with pytest.raises(SystemExit, match="k11_2d_maxflow_upper_bound_below_k11"):
        publish_gates.check_2d_maxflow_disclosure(
            tbl_leaky,
            name="nc_mail_arrival_county_race_k11",
            row_col="county",
            col_col="race",
            value_col="voters",
            flag_cols=("is_k11_suppressed",),
        )

    tbl_safe = pa.table(
        {
            "county": ["r0", "r0", "r0", "r1", "r1", "r1", "ALL", "ALL"],
            "race": ["c0", "c1", "ALL", "c0", "c1", "ALL", "c0", "c1"],
            "voters": [None, None, 13, None, None, 50, 30, 33],
            "is_k11_suppressed": [True, True, False, True, True, False, False, False],
        }
    )
    publish_gates.check_2d_maxflow_disclosure(
        tbl_safe,
        name="nc_mail_arrival_county_race_k11",
        row_col="county",
        col_col="race",
        value_col="voters",
        flag_cols=("is_k11_suppressed",),
    )


def test_cross_table_geo_sliver_pack_and_publish_gate() -> None:
    # County + CD-119 + CD-120 + ZCTA where every published total >= 37, yet tract_3 == 4.
    incidence = {
        "COUNTY_A": {"t1": 1, "t2": 1, "t3": 1, "t4": 1, "t5": 1},
        "CD119_01": {"t1": 1, "t2": 1, "t3": 1},
        "CD119_02": {"t4": 1, "t5": 1},
        "CD120_01": {"t1": 1, "t2": 1},
        "CD120_02": {"t3": 1, "t4": 1, "t5": 1},
        "ZCTA_10001": {"t1": 1, "t4": 1},
        "ZCTA_10002": {"t2": 1, "t5": 1},
    }
    leaky_totals = {
        "COUNTY_A": 83,
        "CD119_01": 42,
        "CD119_02": 41,
        "CD120_01": 38,
        "CD120_02": 45,
        "ZCTA_10001": 42,
        "ZCTA_10002": 37,
    }
    assert all(v >= 18 for v in leaky_totals.values())
    res = audit_cross_table_geo_slivers(leaky_totals, incidence)
    assert not res.ok and res.reason == "geo_sliver_exact_disclosure"
    [w] = res.witnesses
    assert w.sliver_id == "t3"
    assert w.reconstructed_count == Fraction(4)
    # Verify A^T y = e_{t3} and y^T b == 4 exactly.
    all_slivers = {"t1", "t2", "t3", "t4", "t5"}
    for sid in all_slivers:
        lhs = sum(
            (coef * Fraction(incidence[gid].get(sid, 0)) for gid, coef in w.weights.items()),
            Fraction(0),
        )
        assert lhs == (Fraction(1) if sid == "t3" else Fraction(0))
    assert sum(coef * leaky_totals[gid] for gid, coef in w.weights.items()) == Fraction(4)

    with pytest.raises(SystemExit, match="geo_sliver_exact_disclosure"):
        publish_gates.check_cross_table_geo_slivers(leaky_totals, incidence, name="cd_zcta_pack")

    # Safe pack where t3 = 15 >= 11 PASSES.
    safe_totals = {
        "COUNTY_A": 94,
        "CD119_01": 53,
        "CD119_02": 41,
        "CD120_01": 38,
        "CD120_02": 56,
        "ZCTA_10001": 42,
        "ZCTA_10002": 37,
    }
    publish_gates.check_cross_table_geo_slivers(safe_totals, incidence, name="cd_zcta_pack")
