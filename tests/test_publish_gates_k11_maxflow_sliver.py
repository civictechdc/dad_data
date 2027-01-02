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

    # Malformed input converts ValueError to SystemExit consistently with publish_gates.
    with pytest.raises(SystemExit, match="geo_sliver_invalid_input"):
        publish_gates.check_cross_table_geo_slivers({"A": True}, {"A": {"s": 1}}, name="bad_pack")


def test_maxflow_strict_validation_missing_marginals_and_check_mail_disparities() -> None:
    import hashlib
    import io

    import pyarrow.parquet as pq

    # 5a: Suppressed cell missing its row or column marginal must fail closed.
    tbl_missing = pa.table(
        {
            "county": ["r0", "r0", "r1", "ALL"],
            "race": ["c0", "ALL", "c0", "c0"],
            "voters": [None, 20, None, 20],
            "is_k11_suppressed": [True, False, True, False],
        }
    )
    res_miss = audit_2d_table_maxflow_disclosure(
        tbl_missing,
        row_col="county",
        col_col="race",
        value_col="voters",
        flag_cols=("is_k11_suppressed",),
    )
    # Row r1 has no ALL row marginal -> fail closed!
    assert not res_miss.ok and res_miss.reason == "k11_2d_missing_marginals"

    # 5b: Flag=True with non-null value, non-bool flag, and visible small cell fail closed.
    tbl_sup_nn = pa.table(
        {
            "county": ["r0", "r0", "ALL"],
            "race": ["c0", "ALL", "c0"],
            "voters": [15, 15, 15],
            "is_k11_suppressed": [True, False, False],
        }
    )
    assert (
        audit_2d_table_maxflow_disclosure(
            tbl_sup_nn,
            row_col="county",
            col_col="race",
            value_col="voters",
            flag_cols=("is_k11_suppressed",),
        ).reason
        == "k11_2d_suppressed_non_null_value"
    )
    tbl_str_flag = pa.table(
        {
            "county": ["r0", "r0", "ALL"],
            "race": ["c0", "ALL", "c0"],
            "voters": [20, 20, 20],
            "is_k11_suppressed": ["false", "false", "false"],
        }
    )
    assert (
        audit_2d_table_maxflow_disclosure(
            tbl_str_flag,
            row_col="county",
            col_col="race",
            value_col="voters",
            flag_cols=("is_k11_suppressed",),
        ).reason
        == "k11_2d_invalid_flag_value"
    )
    tbl_vis_small = pa.table(
        {
            "county": ["r0", "r0", "ALL"],
            "race": ["c0", "ALL", "c0"],
            "voters": [5, 5, 5],
            "is_k11_suppressed": [False, False, False],
        }
    )
    assert (
        audit_2d_table_maxflow_disclosure(
            tbl_vis_small,
            row_col="county",
            col_col="race",
            value_col="voters",
            flag_cols=("is_k11_suppressed",),
        ).reason
        == "k11_2d_visible_small_cell"
    )

    # 5c & 5d: Bool in external totals raises SystemExit; custom mixed-case total_labels normalize.
    with pytest.raises(SystemExit, match="k11_2d_invalid_input"):
        publish_gates.check_2d_maxflow_disclosure(
            tbl_vis_small,
            name="bool_tot",
            row_col="county",
            col_col="race",
            value_col="voters",
            row_totals={"r0": True},  # type: ignore[dict-item]
        )
    tbl_custom_lbl = pa.table(
        {
            "county": ["r0", "r0", "r0", "r1", "r1", "r1", " Grand Total ", " Grand Total "],
            "race": ["c0", "c1", " Grand Total ", "c0", "c1", " Grand Total ", "c0", "c1"],
            "voters": [None, None, 13, None, None, 50, 30, 33],
            "is_k11_suppressed": [True, True, False, True, True, False, False, False],
        }
    )
    assert audit_2d_table_maxflow_disclosure(
        tbl_custom_lbl,
        row_col="county",
        col_col="race",
        value_col="voters",
        flag_cols=("is_k11_suppressed",),
        total_labels=frozenset({"GRAND TOTAL"}),
        require_marginals=True,
    ).ok

    # 5e: check_2d_maxflow_disclosure defaults require_marginals=True.
    tbl_no_marg = pa.table(
        {"county": ["r0"], "race": ["c0"], "voters": [None], "is_k11_suppressed": [True]}
    )
    with pytest.raises(SystemExit, match="k11_2d_missing_marginals"):
        publish_gates.check_2d_maxflow_disclosure(
            tbl_no_marg,
            name="no_marg",
            row_col="county",
            col_col="race",
            value_col="voters",
            flag_cols=("is_k11_suppressed",),
        )

    # 5e: check_mail_disparities automatically catches a 2D bridge trap (all 1D marginals >= 95)
    #     that passes 1D check_grouped_disclosure.
    b_rows = [
        ("r0", "c0", None, True),
        ("r0", "c1", None, True),
        ("r0", "ALL", 100, False),
        ("r1", "c0", None, True),
        ("r1", "c1", None, True),
        ("r1", "c2", None, True),
        ("r1", "ALL", 105, False),
        ("r2", "c2", None, True),
        ("r2", "c3", None, True),
        ("r2", "ALL", 100, False),
        ("r3", "c2", None, True),
        ("r3", "c3", None, True),
        ("r3", "ALL", 100, False),
        ("ALL", "c0", 100, False),
        ("ALL", "c1", 100, False),
        ("ALL", "c2", 110, False),
        ("ALL", "c3", 95, False),
    ]
    tbl_2d_bridge = pa.table(
        {
            "county": [r[0] for r in b_rows],
            "race": [r[1] for r in b_rows],
            "voter_count": [r[2] for r in b_rows],
            "is_k11_suppressed": [r[3] for r in b_rows],
        }
    )
    buf = io.BytesIO()
    pq.write_table(tbl_2d_bridge, buf)
    raw = buf.getvalue()
    entry = {
        "contract_object": "nc_mail_arrival_county_race_k11",
        "members": [{"remote_key": "r", "sha256": hashlib.sha256(raw).hexdigest()}],
    }
    with pytest.raises(SystemExit, match="k11_2d_exact_pin_disclosure"):
        publish_gates.check_mail_disparities([entry], {}, {"r": raw}.__getitem__)


def _parquet_entry(obj_name: str, table: pa.Table) -> tuple[dict, bytes]:
    import hashlib
    import io

    import pyarrow.parquet as pq

    buf = io.BytesIO()
    pq.write_table(table, buf)
    raw = buf.getvalue()
    entry = {
        "contract_object": obj_name,
        "members": [{"remote_key": "r", "sha256": hashlib.sha256(raw).hexdigest()}],
    }
    return entry, raw


def _multi_year_2d_table(*, bridge_2024_col: str | None = None) -> pa.Table:
    """Build a 2-year (2020, 2024) 2D table with safe 6-cycles or an optional 2024 bridge trap."""
    years: list[int] = []
    counties: list[str] = []
    races: list[str] = []
    sent: list[int | None] = []
    returned: list[int | None] = []
    sup: list[bool] = []

    def _add(yr: int, r: str, c: str, s: int | None, ret: int | None, flag: bool) -> None:
        years.append(yr)
        counties.append(r)
        races.append(c)
        sent.append(s)
        returned.append(ret)
        sup.append(flag)

    safe_rows = [
        ("r0", "c0", None, None, True),
        ("r0", "c1", None, None, True),
        ("r0", "ALL", 30, 30, False),
        ("r1", "c1", None, None, True),
        ("r1", "c2", None, None, True),
        ("r1", "ALL", 30, 30, False),
        ("r2", "c2", None, None, True),
        ("r2", "c0", None, None, True),
        ("r2", "ALL", 30, 30, False),
        ("ALL", "c0", 30, 30, False),
        ("ALL", "c1", 30, 30, False),
        ("ALL", "c2", 30, 30, False),
        ("ALL", "ALL", 90, 90, False),
    ]
    bridge_rows = [
        ("r0", "c0", None, True),
        ("r0", "c1", None, True),
        ("r0", "ALL", 100, False),
        ("r1", "c0", None, True),
        ("r1", "c1", None, True),
        ("r1", "c2", None, True),
        ("r1", "ALL", 105, False),
        ("r2", "c2", None, True),
        ("r2", "c3", None, True),
        ("r2", "ALL", 100, False),
        ("r3", "c2", None, True),
        ("r3", "c3", None, True),
        ("r3", "ALL", 100, False),
        ("ALL", "c0", 100, False),
        ("ALL", "c1", 100, False),
        ("ALL", "c2", 110, False),
        ("ALL", "c3", 95, False),
        ("ALL", "ALL", 405, False),
    ]
    for yr in (2020, 2024):
        if yr == 2024 and bridge_2024_col == "ballots_sent":
            for r, c, v, flag in bridge_rows:
                _add(yr, r, c, v, v, flag)
        elif yr == 2024 and bridge_2024_col == "ballots_returned":
            for r, c, v, flag in bridge_rows:
                # Keep ballots_sent on a non-pinning wider scale (4x), trap ballots_returned only.
                _add(yr, r, c, None if v is None else v * 4, v, flag)
        else:
            for r, c, s, ret, flag in safe_rows:
                _add(yr, r, c, s, ret, flag)

    return pa.table(
        {
            "year": years,
            "county": counties,
            "race": races,
            "ballots_sent": sent,
            "ballots_returned": returned,
            "is_k11_suppressed": sup,
        }
    )


def test_check_mail_disparities_multi_year_secondary_col_and_discovered_k11() -> None:
    # (a) Valid 2-year (2020, 2024) 2D table passes (no false k11_2d_duplicate_cell).
    ok_entry, ok_raw = _parquet_entry("nc_mail_arrival_county_race_k11", _multi_year_2d_table())
    publish_gates.check_mail_disparities([ok_entry], {}, {"r": ok_raw}.__getitem__)

    # (b1) Bridge trap in 2024 only fails closed.
    bad_sent_entry, bad_sent_raw = _parquet_entry(
        "nc_mail_arrival_county_race_k11", _multi_year_2d_table(bridge_2024_col="ballots_sent")
    )
    with pytest.raises(SystemExit, match="k11_2d_exact_pin_disclosure"):
        publish_gates.check_mail_disparities([bad_sent_entry], {}, {"r": bad_sent_raw}.__getitem__)

    # (b2) Bridge trap in secondary count column (ballots_returned) only fails closed.
    bad_ret_entry, bad_ret_raw = _parquet_entry(
        "nc_mail_arrival_county_race_k11",
        _multi_year_2d_table(bridge_2024_col="ballots_returned"),
    )
    with pytest.raises(SystemExit, match="ballots_returned.*k11_2d_exact_pin_disclosure"):
        publish_gates.check_mail_disparities([bad_ret_entry], {}, {"r": bad_ret_raw}.__getitem__)

    # (c) Schema-discovered non-hardcoded _k11 table with a 2D bridge trap fails closed.
    disc_entry, disc_raw = _parquet_entry(
        "custom_county_race_audit_k11", _multi_year_2d_table(bridge_2024_col="ballots_sent")
    )
    with pytest.raises(SystemExit, match="k11_2d_exact_pin_disclosure"):
        publish_gates.check_mail_disparities([disc_entry], {}, {"r": disc_raw}.__getitem__)


def test_maxflow_grand_total_mismatch_fails_closed() -> None:
    tbl_bad_gt = pa.table(
        {
            "county": ["r0", "r0", "r0", "r1", "r1", "r1", "ALL", "ALL", "ALL"],
            "race": ["c0", "c1", "ALL", "c0", "c1", "ALL", "c0", "c1", "ALL"],
            "voters": [None, None, 13, None, None, 50, 30, 33, 99],
            "is_k11_suppressed": [True, True, False, True, True, False, False, False, False],
        }
    )
    res = audit_2d_table_maxflow_disclosure(
        tbl_bad_gt,
        row_col="county",
        col_col="race",
        value_col="voters",
        flag_cols=("is_k11_suppressed",),
    )
    assert not res.ok and res.reason == "k11_2d_marginal_sum_mismatch"

    tbl_dup_gt = pa.table(
        {
            "county": ["r0", "r0", "r0", "r1", "r1", "r1", "ALL", "ALL", "ALL", "ALL"],
            "race": ["c0", "c1", "ALL", "c0", "c1", "ALL", "c0", "c1", "ALL", "ALL"],
            "voters": [None, None, 13, None, None, 50, 30, 33, 63, 64],
            "is_k11_suppressed": [True, True, False, True, True, False, False, False, False, False],
        }
    )
    res_dup = audit_2d_table_maxflow_disclosure(
        tbl_dup_gt,
        row_col="county",
        col_col="race",
        value_col="voters",
        flag_cols=("is_k11_suppressed",),
    )
    assert not res_dup.ok and res_dup.reason == "k11_2d_marginal_conflict"
