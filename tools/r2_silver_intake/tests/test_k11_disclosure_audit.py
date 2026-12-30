"""Planted negative-control tests for dd-r6lb sibling k>=11 disclosure audit verifier."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import promote_h1_ring0 as prom_mod
from r2_silver_intake.cli.k11_disclosure_audit import audit_k11_small_cell_disclosure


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

    # Insufficient slack: 2 suppressed rows, rem=11, slack=10 < 11 -> FAIL.
    tbl_slack = pa.table(
        {
            "county": ["Wake", "Wake", "Wake"],
            "method": ["Mail", "Early", "Provisional"],
            "ballots_total": [120, 120, 120],
            "method_count": [109, None, None],
        }
    )
    pf_s, sz_s = _write_pq(tmp_path, "slack_leak.parquet", tbl_slack)
    ok, reason, _ = audit_k11_small_cell_disclosure(pf_s, parquet_bytes=sz_s)
    assert not ok and reason == "k11_residual_slack_below_k11"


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


def test_promote_h1_ring0_delegates_and_honors_max_scan_monkeypatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pf, sz = _write_pq(tmp_path, "ok.parquet", pa.table({"voters_total": [100]}))
    ok, reason, _ = prom_mod._check_k11_small_cell_disclosure(pf, parquet_bytes=sz)
    assert ok and reason == ""

    monkeypatch.setattr(prom_mod, "DEFAULT_K11_MAX_SCAN_BYTES", 10)
    ok, reason, _ = prom_mod._check_k11_small_cell_disclosure(pf, parquet_bytes=sz)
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
