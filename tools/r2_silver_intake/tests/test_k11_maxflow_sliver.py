"""Unit and negative-control tests for 2D exact-int Dinic max-flow and geo-sliver auditors."""

from __future__ import annotations

from fractions import Fraction

import pytest

from r2_silver_intake._k11_geo_sliver import audit_cross_table_geo_slivers
from r2_silver_intake._k11_maxflow_2d import (
    audit_2d_maxflow_disclosure,
    solve_2d_suppression_bounds,
)


def test_maxflow_positive_hidden_false_zero_aware_and_infeasible() -> None:
    cells = [("r0", "c0"), ("r0", "c1"), ("r1", "c0"), ("r1", "c1")]

    # Under x >= 0, ALL=11 -> [0, 11] fails exact-pin boundary; ALL=12 -> [0, 12] passes.
    res_11 = solve_2d_suppression_bounds(
        {"r0": 11, "r1": 50}, {"c0": 30, "c1": 31}, cells, positive_hidden=False
    )
    assert not res_11.ok and res_11.reason == "k11_2d_maxflow_exact_pin_boundary"

    res_12 = solve_2d_suppression_bounds(
        {"r0": 12, "r1": 50}, {"c0": 30, "c1": 32}, cells, positive_hidden=False
    )
    assert res_12.ok and res_12.violations == ()

    # Under x >= 0, proven structural zeros [0, 0] do not trigger positive small-cell failure.
    res_zero = solve_2d_suppression_bounds(
        {"r0": 0, "r1": 50}, {"c0": 25, "c1": 25}, cells, positive_hidden=False
    )
    assert res_zero.ok and res_zero.violations == ()

    # Under x >= 1, R0 = 1 with degree 2 is infeasible.
    res_inf = solve_2d_suppression_bounds(
        {"r0": 1, "r1": 50}, {"c0": 25, "c1": 26}, cells, positive_hidden=True
    )
    assert not res_inf.ok and not res_inf.feasible
    assert res_inf.reason == "k11_2d_infeasible_marginals"

    # Mismatched sums fail closed.
    res_mis = audit_2d_maxflow_disclosure({"r0": 30}, {"c0": 29}, [("r0", "c0")])
    assert not res_mis.ok and res_mis.reason == "k11_2d_marginal_sum_mismatch"


def test_maxflow_double_bridge_range_pin_and_input_validation() -> None:
    # Two bridges connecting left/right 2x2 blocks: total across cut == 10 -> each in [1, 9].
    r_tot = {"r0": 105, "r1": 105, "r2": 100, "r3": 100}
    c_tot = {"c0": 100, "c1": 100, "c2": 110, "c3": 100}
    cells = [
        ("r0", "c0"),
        ("r0", "c1"),
        ("r0", "c3"),
        ("r1", "c0"),
        ("r1", "c1"),
        ("r1", "c2"),
        ("r2", "c2"),
        ("r2", "c3"),
        ("r3", "c2"),
        ("r3", "c3"),
    ]
    res = solve_2d_suppression_bounds(r_tot, c_tot, cells, positive_hidden=True)
    assert not res.ok and res.reason == "k11_2d_maxflow_upper_bound_below_k11"
    v_map = {(v.row_key, v.col_key): (v.lower_bound, v.upper_bound) for v in res.violations}
    assert v_map == {("r0", "c3"): (1, 9), ("r1", "c2"): (1, 9)}

    with pytest.raises(ValueError, match="k_min"):
        solve_2d_suppression_bounds({"r0": 20}, {"c0": 20}, [("r0", "c0")], k_min=10)
    with pytest.raises(ValueError, match="strict integer"):
        solve_2d_suppression_bounds({"r0": True}, {"c0": 1}, [("r0", "c0")])  # type: ignore[dict-item]
    with pytest.raises(ValueError, match="Duplicate"):
        solve_2d_suppression_bounds({"r0": 20}, {"c0": 20}, [("r0", "c0"), ("r0", "c0")])


def test_geo_sliver_exact_fraction_nonnegative_bound_and_inconsistency() -> None:
    # Non-RREF nonnegative bound: s2 - s5 == 5 and s2 + s5 + s6 == 18 => 2*s5 + s6 == 13 => U_s5=6.
    inc = {
        "g0": {"s0": 1, "s1": 1, "s2": 1},
        "g1": {"s0": 1, "s1": 1, "s5": 1},
        "g2": {"s2": 1, "s5": 1, "s6": 1},
    }
    totals = {"g0": 30, "g1": 25, "g2": 18}
    res = audit_cross_table_geo_slivers(totals, inc)
    assert not res.ok and res.reason == "geo_sliver_bounded_disclosure"
    s5_w = next(w for w in res.witnesses if w.sliver_id == "s5")
    assert s5_w.kind == "nonnegative_bound"
    assert s5_w.upper_bound == 6
    # Verify exact rational witness yields A^T y >= e_{s5} (all non-negative) and floor(y^T b) == 6.
    for sid in ("s0", "s1", "s2", "s5", "s6"):
        lhs = sum(
            (coef * Fraction(inc[gid].get(sid, 0)) for gid, coef in s5_w.weights.items()),
            Fraction(0),
        )
        assert lhs >= (Fraction(1) if sid == "s5" else Fraction(0))
    assert sum(coef * totals[gid] for gid, coef in s5_w.weights.items()) == Fraction(13, 2)

    # Fractional incidence matrix with zero float drift (1/3 + 2/3 == 1).
    frac_inc = {
        "a": {"x": Fraction(1, 3), "y": Fraction(1, 3)},
        "b": {"x": Fraction(2, 3), "y": Fraction(1, 3)},
    }
    frac_tot = {"a": 10, "b": 11}  # x = 3*(b - a) = 3 < 11, y = 27
    res_f = audit_cross_table_geo_slivers(frac_tot, frac_inc)
    assert not res_f.ok and res_f.reason == "geo_sliver_exact_disclosure"
    assert res_f.witnesses[0].sliver_id == "x"
    assert res_f.witnesses[0].reconstructed_count == Fraction(3)
    assert res_f.witnesses[0].weights == {"a": Fraction(-3), "b": Fraction(3)}

    # Unidentifiable wide interval passes cleanly.
    safe_inc = {
        "g0": {"s0": 1, "s1": 1},
        "g1": {"s1": 1, "s2": 1},
    }
    assert audit_cross_table_geo_slivers({"g0": 20, "g1": 20}, safe_inc).ok

    # Contradictory redundant totals fail closed.
    bad_inc = {
        "g0": {"s0": 1, "s1": 1},
        "g1": {"s0": 1},
        "g2": {"s1": 1},
    }
    res_bad = audit_cross_table_geo_slivers({"g0": 30, "g1": 20, "g2": 20}, bad_inc)
    assert not res_bad.ok and res_bad.reason == "geo_sliver_inconsistent_totals"

    # Negative reconstructed sliver fails closed.
    res_neg = audit_cross_table_geo_slivers({"g0": 20, "g1": 25, "g2": 20}, bad_inc)
    assert not res_neg.ok and res_neg.reason == "geo_sliver_inconsistent_totals"


def test_geo_sliver_positive_union_normalization_and_empty_incidence() -> None:
    # Blocker 3: n_s == 0 with non-zero published total must fail closed.
    res_empty = audit_cross_table_geo_slivers({"g0": 5}, {"g0": {}})
    assert not res_empty.ok and res_empty.reason == "geo_sliver_inconsistent_totals"
    assert audit_cross_table_geo_slivers({"g0": 0}, {"g0": {}}).ok

    # Blocker 1: 1*s1 + 2*s4 == 1 has true unweighted union <= 1 (NOT 0!).
    res_u1 = audit_cross_table_geo_slivers({"g0": 1}, {"g0": {"s1": 1, "s4": 2}})
    assert not res_u1.ok
    u1_w = next(w for w in res_u1.witnesses if w.kind == "positive_union")
    assert u1_w.upper_bound == 1
    assert u1_w.reconstructed_count == Fraction(1)

    # Blocker 1: 1*s0 + (1/5)*s1 == 10 has union bound 50 >= 11 (NOT a positive_union leak),
    # while individual s0 <= 10 IS still caught as nonnegative_bound with valid dual weights.
    res_frac = audit_cross_table_geo_slivers({"g0": 10}, {"g0": {"s0": 1, "s1": Fraction(1, 5)}})
    assert not res_frac.ok and res_frac.reason == "geo_sliver_bounded_disclosure"
    assert not any(w.kind == "positive_union" for w in res_frac.witnesses)
    s0_w = next(w for w in res_frac.witnesses if w.sliver_id == "s0")
    assert s0_w.kind == "nonnegative_bound" and s0_w.upper_bound == 10


def test_geo_sliver_dual_soundness_and_limits() -> None:
    import math
    import random

    # Blocker 2 exact counterexample: every nonnegative_bound witness must satisfy A^T y >= e_j
    # and floor(y^T b) == upper_bound.
    inc = {"g0": {"s1": 1, "s2": 1}, "g1": {"s0": 2, "s1": 1}}
    tot = {"g0": 8, "g1": 43}
    res = audit_cross_table_geo_slivers(tot, inc)
    assert not res.ok
    for w in res.witnesses:
        if w.kind == "nonnegative_bound":
            all_s = {"s0", "s1", "s2"}
            for sid in all_s:
                lhs = sum(
                    (c * Fraction(inc[gid].get(sid, 0)) for gid, c in w.weights.items()),
                    Fraction(0),
                )
                assert lhs >= (Fraction(1) if sid == w.sliver_id else Fraction(0))
            yb = sum((c * tot[gid] for gid, c in w.weights.items()), Fraction(0))
            assert math.floor(yb) == w.upper_bound

    # Randomized dual-certificate soundness audit across 40 sparse instances.
    rng = random.Random(42)
    for _ in range(40):
        slivers = [f"s{i}" for i in range(rng.randint(3, 6))]
        true_x = {s: rng.randint(0, 15) for s in slivers}
        r_inc: dict[str, dict[str, int]] = {}
        r_tot: dict[str, int] = {}
        for g in range(rng.randint(2, 5)):
            chosen = rng.sample(slivers, rng.randint(1, min(3, len(slivers))))
            row = {s: rng.randint(1, 3) for s in chosen}
            r_inc[f"g{g}"] = row
            r_tot[f"g{g}"] = sum(w * true_x[s] for s, w in row.items())
        out = audit_cross_table_geo_slivers(r_tot, r_inc)
        for w in out.witnesses:
            if w.kind == "exact_rowspace":
                for sid in slivers:
                    lhs = sum(
                        (c * Fraction(r_inc[gid].get(sid, 0)) for gid, c in w.weights.items()),
                        Fraction(0),
                    )
                    assert lhs == (Fraction(1) if sid == w.sliver_id else Fraction(0))
                assert sum(c * r_tot[gid] for gid, c in w.weights.items()) == w.reconstructed_count
            elif w.kind == "nonnegative_bound":
                for sid in slivers:
                    lhs = sum(
                        (c * Fraction(r_inc[gid].get(sid, 0)) for gid, c in w.weights.items()),
                        Fraction(0),
                    )
                    assert lhs >= (Fraction(1) if sid == w.sliver_id else Fraction(0))
                yb = sum((c * r_tot[gid] for gid, c in w.weights.items()), Fraction(0))
                assert math.floor(yb) == w.upper_bound
            elif w.kind == "propagated_integer_bound":
                assert w.weights == {}
            elif w.kind == "positive_union":
                for sid in slivers:
                    lhs = sum(
                        (c * Fraction(r_inc[gid].get(sid, 0)) for gid, c in w.weights.items()),
                        Fraction(0),
                    )
                    assert lhs >= (Fraction(1) if sid in w.union_sliver_ids else Fraction(0))
                yb = sum((c * r_tot[gid] for gid, c in w.weights.items()), Fraction(0))
                assert math.floor(yb) == w.upper_bound

    # Warning 1: component limit fails closed.
    big_inc = {"g0": {"s0": 1, "s1": 1}, "g1": {"s1": 1, "s2": 1}, "g2": {"s2": 1, "s3": 1}}
    big_tot = {"g0": 20, "g1": 20, "g2": 20}
    res_lim = audit_cross_table_geo_slivers(big_tot, big_inc, max_component_geos=2)
    assert not res_lim.ok and res_lim.reason == "k11_geo_sliver_component_limit_exceeded"

    # Warning 1: fraction bit-length limit fails closed.
    res_bits = audit_cross_table_geo_slivers(
        {"g0": 100}, {"g0": {"s0": 1 << 50, "s1": 1}}, max_fraction_bits=16
    )
    assert not res_bits.ok and res_bits.reason == "geo_sliver_precision_limit_exceeded"
