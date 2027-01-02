"""Planted exact-pin (<= k) slack negative/positive controls for tools/panel_k11_rollups."""

from __future__ import annotations

import pandas as pd
import pytest

from tools.panel_k11_rollups.suppression import (
    _hidden_group_is_leaky,
    suppress_2d_k11,
)


@pytest.mark.parametrize("all_rows_min_one", [True, False])
@pytest.mark.parametrize(
    ("vals", "expected_leaky"),
    [
        ([11, 1], True),  # exact-pin: 12 - 1 == 11
        ([5, 7], True),  # exact-pin: 12 - 1 == 11
        ([10, 2, 1], True),  # exact-pin: 13 - 2 == 11
        ([11, 2], False),  # safe: 13 - 1 == 12 > 11
        ([5, 8], False),  # safe: 13 - 1 == 12 > 11
        ([10, 2, 2], False),  # safe: 14 - 2 == 12 > 11
    ],
)
def test_hidden_group_is_leaky_exact_pin_slack(
    all_rows_min_one: bool, vals: list[int], expected_leaky: bool
) -> None:
    assert (
        _hidden_group_is_leaky(vals, threshold=11, all_rows_min_one=all_rows_min_one)
        is expected_leaky
    )


def test_hidden_group_is_leaky_zero_aware_boundary() -> None:
    # With zeros allowed (all_rows_min_one=False), [11, 0] has n_pos=1 and slack 11 <= 11.
    assert _hidden_group_is_leaky([11, 0], threshold=11, all_rows_min_one=False) is True
    assert _hidden_group_is_leaky([12, 0], threshold=11, all_rows_min_one=False) is False
    # Zero cells cannot create slack for a small positive sibling.
    assert _hidden_group_is_leaky([5, 0], threshold=11, all_rows_min_one=False) is True
    assert _hidden_group_is_leaky([11, 1, 0], threshold=11, all_rows_min_one=False) is True
    assert _hidden_group_is_leaky([11, 2, 0], threshold=11, all_rows_min_one=False) is False


def test_suppress_2d_k11_exact_pin_11_1_vs_11_2_primary_counts() -> None:
    raw_leaky = pd.DataFrame(
        {
            "state_abbr": ["NV"] * 3,
            "county_fips_2022": ["32031"] * 3,
            "cat": ["A", "B", "C"],
            "ballot_records": [1, 11, 40],
        }
    )
    out_leaky = suppress_2d_k11(
        raw_leaky,
        stratum_cols=("state_abbr", "county_fips_2022"),
        breakdown_cols=("cat",),
        count_cols=("ballot_records",),
    )
    assert bool(out_leaky["k_suppressed"].all())
    assert out_leaky["ballot_records"].isna().all()
    assert (out_leaky["suppression_kind"] == "k11_suppressed").all()

    raw_safe = raw_leaky.copy()
    raw_safe.loc[raw_safe["cat"] == "A", "ballot_records"] = 2
    out_safe = suppress_2d_k11(
        raw_safe,
        stratum_cols=("state_abbr", "county_fips_2022"),
        breakdown_cols=("cat",),
        count_cols=("ballot_records",),
    )
    assert int(out_safe["k_suppressed"].sum()) == 2
    c_row = out_safe.loc[out_safe["cat"] == "C"].iloc[0]
    assert bool(c_row["k_suppressed"]) is False
    assert int(c_row["ballot_records"]) == 40


def test_suppress_2d_k11_exact_pin_11_1_vs_11_2_parent_remainder() -> None:
    raw_leaky = pd.DataFrame(
        {
            "state_abbr": ["NV"] * 3,
            "county_fips_2022": ["32031"] * 3,
            "cat": ["A", "B", "C"],
            "ballot_records": [100, 120, 200],
            "distinct_voters": [99, 109, 160],  # rest = [1, 11, 40] -> slack 11 <= 11
        }
    )
    out_leaky = suppress_2d_k11(
        raw_leaky,
        stratum_cols=("state_abbr", "county_fips_2022"),
        breakdown_cols=("cat",),
        count_cols=("ballot_records", "distinct_voters"),
        parent_bounds={"distinct_voters": "ballot_records"},
    )
    assert bool(out_leaky["k_suppressed"].all())
    assert out_leaky["ballot_records"].isna().all()
    assert (out_leaky["suppression_kind"] == "k11_suppressed").all()

    raw_safe = raw_leaky.copy()
    raw_safe.loc[raw_safe["cat"] == "A", "distinct_voters"] = 98  # rest = [2, 11, 40] -> slack 12
    out_safe = suppress_2d_k11(
        raw_safe,
        stratum_cols=("state_abbr", "county_fips_2022"),
        breakdown_cols=("cat",),
        count_cols=("ballot_records", "distinct_voters"),
        parent_bounds={"distinct_voters": "ballot_records"},
    )
    assert int(out_safe["k_suppressed"].sum()) == 2
    c_row = out_safe.loc[out_safe["cat"] == "C"].iloc[0]
    assert bool(c_row["k_suppressed"]) is False
    assert int(c_row["distinct_voters"]) == 160
