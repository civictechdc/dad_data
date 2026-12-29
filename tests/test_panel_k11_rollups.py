"""Pytest + zero-shared-code 2D attacker suite for `tools/panel_k11_rollups/`.

The attacker shares zero implementation code with `tools/panel_k11_rollups/suppression.py`:
it independently checks PII absence, opaque suppression tokens, visible small cells, parent-child
remainders, 2D multi-axis linear interval propagation, zero-free residual slack `R - (|S| - 1) >= 11`,
cross-table total subtraction, and ME/UT Gold zero-double-count metadata guards.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
import random
import re
from typing import Any

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tools.panel_k11_rollups import (
    DEFAULT_CACHE_DIR,
    DEFAULT_PANEL_DIR,
    K_SUPPRESSION_THRESHOLD,
    OPAQUE_SUPPRESSION_TOKEN,
    ROLLOVER_LABEL,
    assert_zero_pii_columns,
    export_all_local_panels,
    export_me_absentee_incremental_rollups,
    suppress_2d_k11,
    validate_k_threshold,
)
from tools.panel_k11_rollups.cli import main as cli_main

# ---------------------------------------------------------------------------
# Zero-shared-code independent 2D k>=11 attacker
# ---------------------------------------------------------------------------

_ATTACKER_PII_COLS = {
    "voter_hmac",
    "voter_id",
    "ncid",
    "precinct",
    "precinct_id",
    "precinct_code",
    "precinct_name",
    "first_name",
    "last_name",
    "full_name",
    "dob",
    "birth_date",
    "ssn",
    "email",
    "phone",
    "address",
    "home_address",
}
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)


def find_k11_leaks(
    raw_df: pd.DataFrame,
    pub_df: pd.DataFrame,
    *,
    stratum_cols: Sequence[str],
    breakdown_cols: Sequence[str],
    count_cols: Sequence[str],
    marginal_axes: Sequence[Sequence[str]] = (),
    parent_bounds: Mapping[str, str] | None = None,
    cumulative_snapshot_col: str | None = None,
    k: int = 11,
) -> list[str]:
    """Independent adversary checking whether `pub_df` leaks any count in [1, k - 1].

    Assumes the adversary knows:
    - Every published cell in `pub_df`
    - Every exact stratum total AND every exact marginal total along `marginal_axes`
      (e.g., from sibling rollup tables or Gold summary tables)
    - Parent-child identities `parent = child + rest` (`rest >= 0`)
    - That every non-rollover grouped row in a sparse table has `primary_col >= 1`.
    """
    leaks: list[str] = []
    parent_map = dict(parent_bounds or {})

    # 1. Schema / PII / opaque-token checks.
    bad_cols = sorted(c for c in pub_df.columns if c.lower() in _ATTACKER_PII_COLS)
    if bad_cols:
        leaks.append(f"pii_columns_present:{bad_cols}")
    for col in pub_df.columns:
        if pd.api.types.is_string_dtype(pub_df[col]) or pub_df[col].dtype == object:
            for val in pub_df[col].dropna().tolist():
                if isinstance(val, str) and _HEX64_RE.match(val.strip()):
                    leaks.append(f"voter_hmac_value_leaked_in:{col}")
                    break

    if pub_df.empty:
        return leaks

    primary_col = count_cols[0]
    for idx in range(len(pub_df)):
        is_sup = bool(pub_df.at[idx, "k_suppressed"])
        kind = str(pub_df.at[idx, "suppression_kind"])
        if is_sup:
            if kind != "k11_suppressed":
                leaks.append(f"non_opaque_suppression_token:row={idx}:kind={kind}")
            for col in count_cols:
                if pd.notna(pub_df.at[idx, col]):
                    leaks.append(f"suppressed_row_has_visible_value:row={idx}:col={col}")
        else:
            if kind != "none":
                leaks.append(f"visible_row_bad_kind:row={idx}:kind={kind}")
            for col in count_cols:
                val = pub_df.at[idx, col]
                if pd.isna(val):
                    leaks.append(f"visible_row_has_null:row={idx}:col={col}")
                    continue
                iv = int(val)
                if 1 <= iv < k:
                    leaks.append(f"visible_small_cell:row={idx}:col={col}:val={iv}")
            for child, parent in parent_map.items():
                cv = pub_df.at[idx, child]
                pv = pub_df.at[idx, parent]
                if pd.notna(cv) and pd.notna(pv):
                    diff = int(pv) - int(cv)
                    if 1 <= diff < k:
                        leaks.append(f"visible_small_parent_rest:row={idx}:{parent}-{child}={diff}")

    # 2. Build raw truth lookup and marginal totals for EVERY axis.
    key_cols = [*stratum_cols, *breakdown_cols]
    raw_truth: dict[tuple[Any, ...], dict[str, int]] = {}
    for idx in range(len(raw_df)):
        key = tuple(raw_df.at[idx, c] for c in key_cols)
        vals = {c: int(raw_df.at[idx, c]) for c in count_cols}
        for child, parent in parent_map.items():
            vals[f"{parent}__minus__{child}"] = vals[parent] - vals[child]
        raw_truth[key] = vals

    measure_names = [*count_cols, *(f"{p}__minus__{c}" for c, p in parent_map.items())]
    all_axes = list(dict.fromkeys([tuple(stratum_cols), *(tuple(a) for a in marginal_axes)]))

    raw_axis_totals: dict[tuple[str, ...], dict[tuple[Any, ...], dict[str, int]]] = {}
    for axis in all_axes:
        totals_map: dict[tuple[Any, ...], dict[str, int]] = defaultdict(
            lambda: {m: 0 for m in measure_names}
        )
        for idx in range(len(raw_df)):
            akey = tuple(raw_df.at[idx, c] for c in axis)
            for col in count_cols:
                totals_map[akey][col] += int(raw_df.at[idx, col])
            for child, parent in parent_map.items():
                totals_map[akey][f"{parent}__minus__{child}"] += int(raw_df.at[idx, parent]) - int(
                    raw_df.at[idx, child]
                )
        raw_axis_totals[axis] = totals_map

    # 3. Check residual slack & single-hidden-cell exposure on EVERY axis (coarsest + 2D marginals).
    # Note: rollover rows (`ALL_SUPPRESSED`) pool dropped categories within their coarsest stratum,
    # so they count as opaque hidden mass in the coarsest stratum and are accounted for as at most
    # one pooled slot when checking post-collapse residuals on finer axes.
    raw_axis_row_counts: dict[tuple[str, ...], dict[tuple[Any, ...], int]] = {}
    for axis in all_axes:
        cnts: dict[tuple[Any, ...], int] = defaultdict(int)
        for idx in range(len(raw_df)):
            cnts[tuple(raw_df.at[idx, c] for c in axis)] += 1
        raw_axis_row_counts[axis] = cnts

    for axis in all_axes:
        pub_groups: dict[tuple[Any, ...], list[int]] = defaultdict(list)
        for idx in range(len(pub_df)):
            is_rollover = all(pub_df.at[idx, c] == "ALL_SUPPRESSED" for c in breakdown_cols)
            if is_rollover and axis != tuple(stratum_cols):
                continue
            akey = tuple(pub_df.at[idx, c] for c in axis)
            pub_groups[akey].append(idx)

        for akey, idxs in pub_groups.items():
            vis_idxs = [i for i in idxs if not bool(pub_df.at[i, "k_suppressed"])]
            hid_idxs = [i for i in idxs if bool(pub_df.at[i, "k_suppressed"])]
            has_collapsed_from_slice = axis != tuple(stratum_cols) and raw_axis_row_counts[
                axis
            ].get(akey, 0) > len(idxs)
            if not hid_idxs and not has_collapsed_from_slice:
                continue
            has_rollover = has_collapsed_from_slice or any(
                all(pub_df.at[i, c] == "ALL_SUPPRESSED" for c in breakdown_cols) for i in hid_idxs
            )
            # If the entire stratum collapsed into ONE opaque ALL_SUPPRESSED row, the adversary
            # cannot know how many original categories or cells were pooled inside it.
            if len(idxs) == 1 and has_rollover and not has_collapsed_from_slice:
                continue

            axis_tot = raw_axis_totals[axis].get(akey)
            if axis_tot is None:
                continue

            n_hid_slots = len(hid_idxs) + (1 if has_collapsed_from_slice else 0)
            for m in measure_names:
                vis_sum = 0
                for i in vis_idxs:
                    if "__minus__" in m:
                        p, c = m.split("__minus__", 1)
                        vis_sum += int(pub_df.at[i, p]) - int(pub_df.at[i, c])
                    else:
                        vis_sum += int(pub_df.at[i, m])
                residual = axis_tot[m] - vis_sum
                if residual == 0:
                    continue
                if n_hid_slots == 1:
                    leaks.append(
                        f"single_hidden_cell:axis={axis}:key={akey}:measure={m}:residual={residual}"
                    )
                    continue
                if m == primary_col and not has_rollover:
                    if (residual - (n_hid_slots - 1)) < k:
                        leaks.append(
                            f"zero_free_slack_leak:axis={axis}:key={akey}:measure={m}:"
                            f"n_hid={n_hid_slots}:residual={residual}"
                        )
                else:
                    if residual < k:
                        leaks.append(
                            f"small_residual_leak:axis={axis}:key={akey}:measure={m}:"
                            f"residual={residual}"
                        )
                    else:
                        # Count positive hidden rows (exact hidden cells + positive collapsed part).
                        hid_sum = 0
                        n_pos = 0
                        for i in hid_idxs:
                            rkey = tuple(pub_df.at[i, c] for c in key_cols)
                            if rkey in raw_truth:
                                val = raw_truth[rkey][m]
                                hid_sum += val
                                if val > 0:
                                    n_pos += 1
                        if has_collapsed_from_slice and (residual - hid_sum) > 0:
                            n_pos += 1
                        if n_pos > 0 and (residual - (n_pos - 1)) < k:
                            leaks.append(
                                f"positive_slack_leak:axis={axis}:key={akey}:measure={m}:"
                                f"n_pos={n_pos}:residual={residual}"
                            )

    # 3b. Independent pairwise-snapshot differencing attack on cumulative snapshot panels.
    if cumulative_snapshot_col is not None:
        series_cols = [
            c
            for c in dict.fromkeys([*stratum_cols, *breakdown_cols])
            if c != cumulative_snapshot_col
        ]
        by_series: dict[tuple[Any, ...], list[int]] = defaultdict(list)
        for idx in range(len(pub_df)):
            if bool(pub_df.at[idx, "k_suppressed"]):
                continue
            if all(pub_df.at[idx, c] == "ALL_SUPPRESSED" for c in breakdown_cols):
                continue
            skey = tuple(pub_df.at[idx, c] for c in series_cols)
            by_series[skey].append(idx)
        for skey, idxs in by_series.items():
            if len(idxs) < 2:
                continue
            idxs.sort(key=lambda i: str(pub_df.at[i, cumulative_snapshot_col]))
            for pos_a in range(len(idxs)):
                for pos_b in range(pos_a + 1, len(idxs)):
                    prev_i, curr_i = idxs[pos_a], idxs[pos_b]
                    for m in measure_names:
                        if "__minus__" in m:
                            p, c = m.split("__minus__", 1)
                            prev_v = int(pub_df.at[prev_i, p]) - int(pub_df.at[prev_i, c])
                            curr_v = int(pub_df.at[curr_i, p]) - int(pub_df.at[curr_i, c])
                        else:
                            prev_v = int(pub_df.at[prev_i, m])
                            curr_v = int(pub_df.at[curr_i, m])
                        delta = abs(curr_v - prev_v)
                        if 1 <= delta < k:
                            leaks.append(
                                f"consecutive_snapshot_diff_leak:series={skey}:measure={m}:"
                                f"snaps=({pub_df.at[prev_i, cumulative_snapshot_col]}->"
                                f"{pub_df.at[curr_i, cumulative_snapshot_col]}):delta={delta}"
                            )

        # Independent cumulative stratum-level hidden-delta attack across all snapshot pairs
        # (catches newly arriving rare categories, non-adjacent snapshot pairs, and post-collapse
        # rollover mass whose hidden residual differs by 1..k-1 from another snapshot).
        if cumulative_snapshot_col in stratum_cols:
            snap_pos = stratum_cols.index(cumulative_snapshot_col)
            raw_snaps_by_base: dict[tuple[Any, ...], list[tuple[Any, tuple[Any, ...]]]] = (
                defaultdict(list)
            )
            for full_skey in raw_axis_totals[tuple(stratum_cols)]:
                snap_v = full_skey[snap_pos]
                base_skey = full_skey[:snap_pos] + full_skey[snap_pos + 1 :]
                raw_snaps_by_base[base_skey].append((snap_v, full_skey))

            raw_by_sb: dict[tuple[tuple[Any, ...], tuple[Any, ...]], dict[str, int]] = {}
            for idx in range(len(raw_df)):
                skey = tuple(raw_df.at[idx, c] for c in stratum_cols)
                bkey = tuple(raw_df.at[idx, c] for c in breakdown_cols)
                row_m = {col: int(raw_df.at[idx, col]) for col in count_cols}
                for child, parent in parent_map.items():
                    row_m[f"{parent}__minus__{child}"] = row_m[parent] - row_m[child]
                raw_by_sb[(skey, bkey)] = row_m

            pub_vis_by_skey: dict[tuple[Any, ...], dict[tuple[Any, ...], dict[str, int]]] = (
                defaultdict(dict)
            )
            for idx in range(len(pub_df)):
                if bool(pub_df.at[idx, "k_suppressed"]):
                    continue
                if all(pub_df.at[idx, c] == "ALL_SUPPRESSED" for c in breakdown_cols):
                    continue
                skey = tuple(pub_df.at[idx, c] for c in stratum_cols)
                bkey = tuple(pub_df.at[idx, c] for c in breakdown_cols)
                row_m = {col: int(pub_df.at[idx, col]) for col in count_cols}
                for child, parent in parent_map.items():
                    row_m[f"{parent}__minus__{child}"] = row_m[parent] - row_m[child]
                pub_vis_by_skey[skey][bkey] = row_m

            for base_skey, snap_list in raw_snaps_by_base.items():
                if len(snap_list) < 2:
                    continue
                snap_list.sort(key=lambda pair: str(pair[0]))
                for pos, (curr_s, curr_skey) in enumerate(snap_list):
                    curr_vis_map = pub_vis_by_skey.get(curr_skey)
                    if not curr_vis_map:
                        continue
                    curr_tot = raw_axis_totals[tuple(stratum_cols)][curr_skey]
                    for other_pos, (other_s, other_skey) in enumerate(snap_list):
                        if other_pos == pos:
                            continue
                        other_tot = raw_axis_totals[tuple(stratum_cols)][other_skey]
                        for m in measure_names:
                            curr_hid_sum = curr_tot[m] - sum(
                                vals[m] for vals in curr_vis_map.values()
                            )
                            if curr_hid_sum == 0:
                                continue
                            other_hid_sum = other_tot[m] - sum(
                                raw_by_sb.get((other_skey, bkey), {}).get(m, 0)
                                for bkey in curr_vis_map
                            )
                            delta = abs(curr_hid_sum - other_hid_sum)
                            if 1 <= delta < k:
                                leaks.append(
                                    f"stratum_snapshot_hidden_delta_leak:base={base_skey}:"
                                    f"measure={m}:snaps=({other_s}->{curr_s}):delta={delta}"
                                )

    # 4. Exact 2D linear interval propagation across non-collapsed rows & all axes.
    # For every published non-rollover row `i`, bound `[low, high]` using exact totals on all axes
    # where the published slice contains the exact set of raw rows (no rollover rows dropped).
    non_rollover = [
        i
        for i in range(len(pub_df))
        if not all(pub_df.at[i, c] == "ALL_SUPPRESSED" for c in breakdown_cols)
    ]
    if non_rollover:
        # Identify exact-coverage axis slices (where pub rows == raw rows for that slice).
        raw_axis_counts: dict[tuple[str, ...], dict[tuple[Any, ...], int]] = {}
        for axis in all_axes:
            cnts: dict[tuple[Any, ...], int] = defaultdict(int)
            for idx in range(len(raw_df)):
                cnts[tuple(raw_df.at[idx, c] for c in axis)] += 1
            raw_axis_counts[axis] = cnts

        exact_slices: list[tuple[tuple[str, ...], tuple[Any, ...], list[int]]] = []
        for axis in all_axes:
            g: dict[tuple[Any, ...], list[int]] = defaultdict(list)
            for i in non_rollover:
                g[tuple(pub_df.at[i, c] for c in axis)].append(i)
            for akey, idxs in g.items():
                if len(idxs) == raw_axis_counts[axis].get(akey, -1):
                    exact_slices.append((axis, akey, idxs))

        low: dict[tuple[int, str], int] = {}
        high: dict[tuple[int, str], int] = {}
        for i in non_rollover:
            is_sup = bool(pub_df.at[i, "k_suppressed"])
            skey = tuple(pub_df.at[i, c] for c in stratum_cols)
            st_tot = raw_axis_totals[tuple(stratum_cols)][skey]
            for m in measure_names:
                if not is_sup:
                    if "__minus__" in m:
                        p, c = m.split("__minus__", 1)
                        v = int(pub_df.at[i, p]) - int(pub_df.at[i, c])
                    else:
                        v = int(pub_df.at[i, m])
                    low[i, m] = v
                    high[i, m] = v
                else:
                    low[i, m] = 1 if m == primary_col else 0
                    high[i, m] = st_tot[m]

        prev_state = None
        while prev_state != (prev_state := (sum(low.values()), sum(high.values()))):
            for i in non_rollover:
                for child, parent in parent_map.items():
                    rest = f"{parent}__minus__{child}"
                    low[i, parent] = max(low[i, parent], low[i, child] + low[i, rest])
                    high[i, parent] = min(high[i, parent], high[i, child] + high[i, rest])
                    low[i, child] = max(low[i, child], low[i, parent] - high[i, rest])
                    high[i, child] = min(high[i, child], high[i, parent] - low[i, rest])
                    low[i, rest] = max(low[i, rest], low[i, parent] - high[i, child])
                    high[i, rest] = min(high[i, rest], high[i, parent] - low[i, child])
            for axis, akey, idxs in exact_slices:
                tot = raw_axis_totals[axis][akey]
                for m in measure_names:
                    sum_low = sum(low[j, m] for j in idxs)
                    sum_high = sum(high[j, m] for j in idxs)
                    t = tot[m]
                    for i in idxs:
                        low[i, m] = max(low[i, m], t - (sum_high - high[i, m]))
                        high[i, m] = min(high[i, m], t - (sum_low - low[i, m]))

        for i in non_rollover:
            for m in measure_names:
                if low[i, m] >= 1 and high[i, m] <= k - 1:
                    leaks.append(
                        f"interval_recovered_small_cell:row={i}:measure={m}:"
                        f"bounds=[{low[i, m]},{high[i, m]}]"
                    )

    return leaks


# ---------------------------------------------------------------------------
# Tier 1: Fail-closed threshold, PII, and negative-control guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_k", [0, 1, 5, 10, -1, True, False, 11.0, "11", None])
def test_validate_k_threshold_fails_closed(bad_k: Any) -> None:
    with pytest.raises((TypeError, ValueError), match="k-suppression"):
        validate_k_threshold(bad_k)  # type: ignore[arg-type]


def test_validate_k_threshold_accepts_11_and_higher() -> None:
    assert validate_k_threshold(11) == 11
    assert validate_k_threshold(25) == 25


@pytest.mark.parametrize(
    "bad_col", ["voter_hmac", "precinct", "voter_id", "ncid", "email", "dob", "ssn", "home_address"]
)
def test_assert_zero_pii_columns_rejects_pii_and_precinct(bad_col: str) -> None:
    with pytest.raises(ValueError, match="Forbidden PII"):
        assert_zero_pii_columns(["state_abbr", "county_fips_2022", bad_col])


def test_suppress_2d_k11_rejects_bad_counts_and_child_gt_parent() -> None:
    bad_child = pd.DataFrame(
        {
            "state_abbr": ["NV", "NV"],
            "county_fips_2022": ["32031", "32031"],
            "cat": ["A", "B"],
            "ballot_records": [20, 30],
            "distinct_voters": [25, 30],
        }
    )
    with pytest.raises(ValueError, match="exceeds its parent"):
        suppress_2d_k11(
            bad_child,
            stratum_cols=("state_abbr", "county_fips_2022"),
            breakdown_cols=("cat",),
            count_cols=("ballot_records", "distinct_voters"),
            parent_bounds={"distinct_voters": "ballot_records"},
        )

    neg_df = bad_child.copy()
    neg_df["distinct_voters"] = [-1, 20]
    with pytest.raises(ValueError, match="Negative count"):
        suppress_2d_k11(
            neg_df,
            stratum_cols=("state_abbr", "county_fips_2022"),
            breakdown_cols=("cat",),
            count_cols=("ballot_records", "distinct_voters"),
        )


# ---------------------------------------------------------------------------
# Tier 1: Zero-shared-code attacker tests (deterministic + randomized 2D)
# ---------------------------------------------------------------------------


def test_attacker_catches_planted_leaks_and_suppression_closes_every_case() -> None:
    # Case A: Two small cells (4 and 5 -> residual=9, slack=8 < 11) must pull a 3rd partner!
    raw_a = pd.DataFrame(
        {
            "state_abbr": ["NV"] * 4,
            "county_fips_2022": ["32031"] * 4,
            "cat": ["A", "B", "C", "D"],
            "ballot_records": [4, 5, 30, 100],
            "distinct_voters": [4, 5, 30, 100],
        }
    )
    naive_a = raw_a.copy()
    naive_a["k_suppressed"] = [True, True, False, False]
    naive_a["suppression_kind"] = [
        OPAQUE_SUPPRESSION_TOKEN,
        OPAQUE_SUPPRESSION_TOKEN,
        "none",
        "none",
    ]
    naive_a.loc[naive_a["k_suppressed"], ["ballot_records", "distinct_voters"]] = pd.NA
    # Attacker MUST catch the residual-slack leak (9 - 1 = 8 < 11) in the naive version!
    assert any(
        "slack_leak" in x or "interval_recovered" in x
        for x in find_k11_leaks(
            raw_a,
            naive_a,
            stratum_cols=("state_abbr", "county_fips_2022"),
            breakdown_cols=("cat",),
            count_cols=("ballot_records", "distinct_voters"),
            parent_bounds={"distinct_voters": "ballot_records"},
        )
    )

    sup_a = suppress_2d_k11(
        raw_a,
        stratum_cols=("state_abbr", "county_fips_2022"),
        breakdown_cols=("cat",),
        count_cols=("ballot_records", "distinct_voters"),
        parent_bounds={"distinct_voters": "ballot_records"},
    )
    assert (
        find_k11_leaks(
            raw_a,
            sup_a,
            stratum_cols=("state_abbr", "county_fips_2022"),
            breakdown_cols=("cat",),
            count_cols=("ballot_records", "distinct_voters"),
            parent_bounds={"distinct_voters": "ballot_records"},
        )
        == []
    )
    assert sup_a.loc[sup_a["cat"] == "D", "ballot_records"].iloc[0] == 100
    assert sup_a["k_suppressed"].sum() == 3

    # Case B: Small parent-child remainder (100 records, 97 voters -> 3 repeat voters!).
    raw_b = pd.DataFrame(
        {
            "state_abbr": ["NV"] * 3,
            "county_fips_2022": ["32031"] * 3,
            "cat": ["A", "B", "C"],
            "ballot_records": [100, 200, 300],
            "distinct_voters": [97, 170, 260],
        }
    )
    sup_b = suppress_2d_k11(
        raw_b,
        stratum_cols=("state_abbr", "county_fips_2022"),
        breakdown_cols=("cat",),
        count_cols=("ballot_records", "distinct_voters"),
        parent_bounds={"distinct_voters": "ballot_records"},
    )
    assert (
        find_k11_leaks(
            raw_b,
            sup_b,
            stratum_cols=("state_abbr", "county_fips_2022"),
            breakdown_cols=("cat",),
            count_cols=("ballot_records", "distinct_voters"),
            parent_bounds={"distinct_voters": "ballot_records"},
        )
        == []
    )
    assert sup_b["k_suppressed"].sum() == 2

    # Case C: True 2D cross-tab where 1D suppression leaks via the orthogonal axis!
    raw_c = pd.DataFrame(
        [
            {"state_abbr": "ME", "county": "23005", "party": "D", "reason": "BND", "n": 3, "v": 3},
            {
                "state_abbr": "ME",
                "county": "23005",
                "party": "R",
                "reason": "BND",
                "n": 50,
                "v": 50,
            },
            {
                "state_abbr": "ME",
                "county": "23005",
                "party": "U",
                "reason": "BND",
                "n": 80,
                "v": 80,
            },
            {
                "state_abbr": "ME",
                "county": "23005",
                "party": "D",
                "reason": "SNR",
                "n": 40,
                "v": 40,
            },
            {
                "state_abbr": "ME",
                "county": "23005",
                "party": "R",
                "reason": "SNR",
                "n": 60,
                "v": 60,
            },
            {
                "state_abbr": "ME",
                "county": "23005",
                "party": "U",
                "reason": "SNR",
                "n": 90,
                "v": 90,
            },
            # Sparse unresolvable reason: only 2 parties summing to 5 (slack = 4 < 11!)
            {"state_abbr": "ME", "county": "23005", "party": "D", "reason": "RARE", "n": 2, "v": 2},
            {"state_abbr": "ME", "county": "23005", "party": "R", "reason": "RARE", "n": 3, "v": 3},
        ]
    )
    axes_c = (("state_abbr", "county", "party"), ("state_abbr", "county", "reason"))
    sup_c = suppress_2d_k11(
        raw_c,
        stratum_cols=("state_abbr", "county"),
        breakdown_cols=("party", "reason"),
        count_cols=("n", "v"),
        marginal_axes=axes_c,
        parent_bounds={"v": "n"},
    )
    assert (
        find_k11_leaks(
            raw_c,
            sup_c,
            stratum_cols=("state_abbr", "county"),
            breakdown_cols=("party", "reason"),
            count_cols=("n", "v"),
            marginal_axes=axes_c,
            parent_bounds={"v": "n"},
        )
        == []
    )
    # Sparse unresolvable RARE rows collapsed cleanly into opaque ALL_SUPPRESSED rollover row!
    assert (sup_c["reason"] == ROLLOVER_LABEL).any()
    assert (sup_c["n"].notna()).sum() >= 2


def test_randomized_2d_tables_leak_before_suppression_and_have_zero_leaks_after() -> None:
    rng = random.Random(20261229)
    leaks_before = 0
    published_cells_after = 0

    for trial in range(150):
        n_rows_dim = rng.randint(2, 5)
        n_cols_dim = rng.randint(2, 5)
        records = []
        for r in range(n_rows_dim):
            for c in range(n_cols_dim):
                if rng.random() < 0.15:
                    continue
                n = rng.choice(
                    [
                        rng.randint(1, 10),
                        rng.randint(11, 25),
                        rng.randint(30, 300),
                        rng.randint(50, 500),
                    ]
                )
                dup = rng.choice(
                    [0, 0, 0, min(n - 1, rng.randint(1, 12)), min(n - 1, rng.randint(12, 30))]
                )
                v = max(1, n - dup)
                records.append(
                    {
                        "state": "UT",
                        "county": f"49{trial:03d}",
                        "dim_a": f"A{r}",
                        "dim_b": f"B{c}",
                        "n": n,
                        "v": v,
                    }
                )
        if not records:
            continue
        raw = pd.DataFrame(records)
        unmasked = raw.copy()
        unmasked["k_suppressed"] = False
        unmasked["suppression_kind"] = "none"
        axes = (("state", "county", "dim_a"), ("state", "county", "dim_b"))
        if find_k11_leaks(
            raw,
            unmasked,
            stratum_cols=("state", "county"),
            breakdown_cols=("dim_a", "dim_b"),
            count_cols=("n", "v"),
            marginal_axes=axes,
            parent_bounds={"v": "n"},
        ):
            leaks_before += 1

        sup = suppress_2d_k11(
            raw,
            stratum_cols=("state", "county"),
            breakdown_cols=("dim_a", "dim_b"),
            count_cols=("n", "v"),
            marginal_axes=axes,
            parent_bounds={"v": "n"},
        )
        after_leaks = find_k11_leaks(
            raw,
            sup,
            stratum_cols=("state", "county"),
            breakdown_cols=("dim_a", "dim_b"),
            count_cols=("n", "v"),
            marginal_axes=axes,
            parent_bounds={"v": "n"},
        )
        assert after_leaks == [], f"trial={trial} leaked: {after_leaks[:5]}"
        published_cells_after += int(sup["n"].notna().sum())

    assert leaks_before > 100
    assert published_cells_after > 100


# ---------------------------------------------------------------------------
# Tier 1: Synthetic end-to-end panel exporter + CLI + zero-double-count tests
# ---------------------------------------------------------------------------


def _write_synthetic_panels(panel_dir: Path) -> None:
    panel_dir.mkdir(parents=True, exist_ok=True)

    # 1. Synthetic Washoe NV panel (includes voter_hmac, precinct, negative transit days, small cells)
    nv_rows = []
    vid = 0
    for election in ("2026_primary", "2026_general"):
        for method, status, cure, uocava, mail_d, ret_d, count in [
            ("Mail", "Accepted", "NONE", False, "2026-10-01", "2026-10-06", 50),
            ("Mail", "Rejected", "CURE_NEEDED", False, "2026-10-01", "2026-10-12", 4),
            ("Drop Box", "Accepted", "NONE", False, "2026-10-01", "2026-10-03", 40),
            ("Drop Box", "Rejected", "CURED", False, "2026-10-01", "2026-10-20", 15),
            ("Mail_UOCAVA", "Accepted", "NONE", True, "2026-10-01", "2026-11-05", 20),
            (
                "EASE ADA",
                "Accepted",
                "NONE",
                False,
                "2026-10-10",
                "2026-10-05",
                3,
            ),  # negative days!
        ]:
            for _ in range(count):
                vid += 1
                nv_rows.append(
                    {
                        "voter_hmac": f"{vid:064x}",
                        "state_abbr": "NV",
                        "county_fips_2022": "32031",
                        "election": election,
                        "report_type": "mail_ballot_detail",
                        "precinct": f"PCT_{vid % 7}",
                        "uocava_flag": uocava,
                        "voting_method": method,
                        "ballot_status": status,
                        "cure_status": cure,
                        "ballot_mail_date": mail_d,
                        "ballot_returned_date": ret_d,
                    }
                )
    pq.write_table(pa.Table.from_pylist(nv_rows), panel_dir / "nv_washoe_mail_panel.parquet")

    # 2. Synthetic Maine absentee panel
    me_rows = []
    for county in ("23005", "23031"):
        for party, status, reason, count in [
            ("D", "ACT", None, 60),
            ("R", "ACT", None, 50),
            ("U", "ACT", None, 40),
            ("D", "REJ", "BND", 15),
            ("R", "REJ", "BND", 5),
            ("U", "REJ", "BND", 20),
            ("G", "REJ", "SNR", 3),
        ]:
            for _ in range(count):
                vid += 1
                me_rows.append(
                    {
                        "voter_hmac": f"{vid:064x}",
                        "state_abbr": "ME",
                        "election_year": 2026,
                        "snapshot_date": "2026-11-03",
                        "county_name": "CUMBERLAND" if county == "23005" else "YORK",
                        "county_fips_2022": county,
                        "party": party,
                        "ballot_style": "RB",
                        "ballot_status": status,
                        "status_reason": reason,
                        "source_dataset_id": "st_me_absentee_2026g",
                        "precinct": f"WARD_{vid % 5}",
                    }
                )
    pq.write_table(pa.Table.from_pylist(me_rows), panel_dir / "me_absentee_panel.parquet")

    # 3. Synthetic Utah NVRA panel
    ut_rows = []
    for county in ("49035", "49049"):
        for snap in ("2026-07-01", "2026-08-01"):
            for reason, count in [
                ("voters_removed_public", 40),
                ("voters_removed_private", 15),
                ("voters_removed_withheld", 4),
                ("voters_removed_at_risk", 2),
            ]:
                for _ in range(count):
                    vid += 1
                    ut_rows.append(
                        {
                            "voter_hmac": f"{vid:064x}",
                            "state_abbr": "UT",
                            "election_year": 2026,
                            "snapshot_date": snap,
                            "county_name": "SALT LAKE" if county == "49035" else "UTAH",
                            "county_fips_2022": county,
                            "removal_reason": reason,
                            "source_dataset_id": "st_ut_83_nvra_csvs_pii_stream",
                        }
                    )
    pq.write_table(pa.Table.from_pylist(ut_rows), panel_dir / "ut_nvra_panel.parquet")


def _check_all_exported_parquets_with_independent_attacker(
    panel_dir: Path,
    output_dir: Path,
) -> dict[str, tuple[int, int]]:
    """Recompute raw truth directly via DuckDB and attack all 7 emitted Parquets."""
    con = duckdb.connect(":memory:")
    stats: dict[str, tuple[int, int]] = {}

    specs: list[
        tuple[
            str,
            str,
            tuple[str, ...],
            tuple[str, ...],
            tuple[str, ...],
            tuple[tuple[str, ...], ...],
            dict[str, str],
            str | None,
            str | None,
        ]
    ] = [
        (
            "nv_washoe_election_method_status_k11",
            f"""
            SELECT COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'NV') AS state_abbr,
                   COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '32031') AS county_fips_2022,
                   COALESCE(NULLIF(TRIM(CAST(election AS VARCHAR)), ''), 'UNKNOWN') AS election,
                   COALESCE(NULLIF(TRIM(CAST(voting_method AS VARCHAR)), ''), 'UNKNOWN') AS voting_method,
                   COALESCE(NULLIF(TRIM(CAST(ballot_status AS VARCHAR)), ''), 'UNKNOWN') AS ballot_status,
                   COUNT(*)::BIGINT AS ballot_records,
                   COUNT(DISTINCT voter_hmac)::BIGINT AS distinct_voters
            FROM read_parquet('{panel_dir / "nv_washoe_mail_panel.parquet"}')
            GROUP BY 1, 2, 3, 4, 5
            """,
            ("state_abbr", "county_fips_2022", "election"),
            ("voting_method", "ballot_status"),
            ("ballot_records", "distinct_voters"),
            (
                ("state_abbr", "county_fips_2022", "election", "voting_method"),
                ("state_abbr", "county_fips_2022", "election", "ballot_status"),
            ),
            {"distinct_voters": "ballot_records"},
            None,
            None,
        ),
        (
            "nv_washoe_election_cure_status_k11",
            f"""
            SELECT COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'NV') AS state_abbr,
                   COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '32031') AS county_fips_2022,
                   COALESCE(NULLIF(TRIM(CAST(election AS VARCHAR)), ''), 'UNKNOWN') AS election,
                   COALESCE(NULLIF(TRIM(CAST(cure_status AS VARCHAR)), ''), 'NONE') AS cure_status,
                   COUNT(*)::BIGINT AS ballot_records,
                   COUNT(DISTINCT voter_hmac)::BIGINT AS distinct_voters
            FROM read_parquet('{panel_dir / "nv_washoe_mail_panel.parquet"}')
            GROUP BY 1, 2, 3, 4
            """,
            ("state_abbr", "county_fips_2022", "election"),
            ("cure_status",),
            ("ballot_records", "distinct_voters"),
            (),
            {"distinct_voters": "ballot_records"},
            None,
            None,
        ),
        (
            "nv_washoe_election_uocava_k11",
            f"""
            SELECT COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'NV') AS state_abbr,
                   COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '32031') AS county_fips_2022,
                   COALESCE(NULLIF(TRIM(CAST(election AS VARCHAR)), ''), 'UNKNOWN') AS election,
                   CASE WHEN uocava_flag IS TRUE THEN 'true' WHEN uocava_flag IS FALSE THEN 'false' ELSE 'unknown' END AS uocava_flag,
                   COUNT(*)::BIGINT AS ballot_records,
                   COUNT(DISTINCT voter_hmac)::BIGINT AS distinct_voters
            FROM read_parquet('{panel_dir / "nv_washoe_mail_panel.parquet"}')
            GROUP BY 1, 2, 3, 4
            """,
            ("state_abbr", "county_fips_2022", "election"),
            ("uocava_flag",),
            ("ballot_records", "distinct_voters"),
            (),
            {"distinct_voters": "ballot_records"},
            None,
            None,
        ),
        (
            "nv_washoe_election_transit_buckets_k11",
            f"""
            WITH d AS (
                SELECT COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'NV') AS state_abbr,
                       COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '32031') AS county_fips_2022,
                       COALESCE(NULLIF(TRIM(CAST(election AS VARCHAR)), ''), 'UNKNOWN') AS election,
                       voter_hmac,
                       TRY_CAST(ballot_mail_date AS DATE) AS m,
                       TRY_CAST(ballot_returned_date AS DATE) AS r
                FROM read_parquet('{panel_dir / "nv_washoe_mail_panel.parquet"}')
            )
            SELECT state_abbr, county_fips_2022, election,
                   CASE
                       WHEN m IS NULL OR r IS NULL THEN 'missing_mail_or_return_date'
                       WHEN DATEDIFF('day', m, r) < 0 THEN 'negative_date_order'
                       WHEN DATEDIFF('day', m, r) <= 3 THEN '0_3_days'
                       WHEN DATEDIFF('day', m, r) <= 7 THEN '4_7_days'
                       WHEN DATEDIFF('day', m, r) <= 14 THEN '8_14_days'
                       WHEN DATEDIFF('day', m, r) <= 30 THEN '15_30_days'
                       ELSE '31_plus_days'
                   END AS transit_day_bucket,
                   COUNT(*)::BIGINT AS ballot_records,
                   COUNT(DISTINCT voter_hmac)::BIGINT AS distinct_voters
            FROM d
            GROUP BY 1, 2, 3, 4
            """,
            ("state_abbr", "county_fips_2022", "election"),
            ("transit_day_bucket",),
            ("ballot_records", "distinct_voters"),
            (),
            {"distinct_voters": "ballot_records"},
            None,
            None,
        ),
        (
            "me_absentee_panel_snapshot_trajectory_k11",
            f"""
            SELECT COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'ME') AS state_abbr,
                   CAST(election_year AS BIGINT) AS election_year,
                   COALESCE(NULLIF(TRIM(CAST(snapshot_date AS VARCHAR)), ''), 'UNKNOWN') AS snapshot_date,
                   COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '23000') AS county_fips_2022,
                   COALESCE(NULLIF(TRIM(CAST(ballot_status AS VARCHAR)), ''), 'UNKNOWN') AS ballot_status,
                   COUNT(*)::BIGINT AS panel_ballot_records
            FROM read_parquet('{panel_dir / "me_absentee_panel.parquet"}')
            GROUP BY 1, 2, 3, 4, 5
            """,
            ("state_abbr", "election_year", "snapshot_date", "county_fips_2022"),
            ("ballot_status",),
            ("panel_ballot_records",),
            (("state_abbr", "election_year", "snapshot_date", "ballot_status"),),
            {},
            "me_absentee_summary",
            "snapshot_date",
        ),
        (
            "me_absentee_panel_county_party_status_reason_k11",
            f"""
            SELECT COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'ME') AS state_abbr,
                   CAST(election_year AS BIGINT) AS election_year,
                   COALESCE(NULLIF(TRIM(CAST(snapshot_date AS VARCHAR)), ''), 'UNKNOWN') AS snapshot_date,
                   COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '23000') AS county_fips_2022,
                   COALESCE(NULLIF(TRIM(CAST(ballot_status AS VARCHAR)), ''), 'UNKNOWN') AS ballot_status,
                   COALESCE(NULLIF(TRIM(CAST(party AS VARCHAR)), ''), 'UNKNOWN') AS party,
                   COALESCE(NULLIF(TRIM(CAST(status_reason AS VARCHAR)), ''), 'NONE_OR_ACCEPTED') AS status_reason,
                   COUNT(*)::BIGINT AS panel_ballot_records
            FROM read_parquet('{panel_dir / "me_absentee_panel.parquet"}')
            GROUP BY 1, 2, 3, 4, 5, 6, 7
            """,
            ("state_abbr", "election_year", "snapshot_date", "county_fips_2022"),
            ("ballot_status", "party", "status_reason"),
            ("panel_ballot_records",),
            (
                (
                    "state_abbr",
                    "election_year",
                    "snapshot_date",
                    "county_fips_2022",
                    "ballot_status",
                ),
                ("state_abbr", "election_year", "snapshot_date", "ballot_status"),
                (
                    "state_abbr",
                    "election_year",
                    "snapshot_date",
                    "county_fips_2022",
                    "status_reason",
                ),
                ("state_abbr", "election_year", "snapshot_date", "county_fips_2022", "party"),
                ("state_abbr", "election_year", "snapshot_date", "party", "status_reason"),
            ),
            {},
            "me_absentee_summary",
            "snapshot_date",
        ),
        (
            "ut_nvra_panel_cohort_removals_k11",
            f"""
            SELECT COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'UT') AS state_abbr,
                   CAST(election_year AS BIGINT) AS election_year,
                   COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '49000') AS county_fips_2022,
                   COALESCE(NULLIF(TRIM(CAST(snapshot_date AS VARCHAR)), ''), 'UNKNOWN') AS snapshot_date,
                   COALESCE(NULLIF(TRIM(CAST(removal_reason AS VARCHAR)), ''), 'UNKNOWN') AS removal_reason,
                   COUNT(*)::BIGINT AS panel_removal_records
            FROM read_parquet('{panel_dir / "ut_nvra_panel.parquet"}')
            GROUP BY 1, 2, 3, 4, 5
            """,
            ("state_abbr", "election_year", "county_fips_2022"),
            ("snapshot_date", "removal_reason"),
            ("panel_removal_records",),
            (
                ("state_abbr", "election_year", "county_fips_2022", "snapshot_date"),
                ("state_abbr", "election_year", "county_fips_2022", "removal_reason"),
                ("state_abbr", "election_year", "snapshot_date", "removal_reason"),
            ),
            {},
            "ut_nvra_monthly",
            None,
        ),
    ]

    try:
        for name, sql, stratum, breakdown, counts, axes, bounds, gold_guard, snap_col in specs:
            pq_path = output_dir / f"{name}.parquet"
            assert pq_path.is_file(), f"Missing output Parquet: {pq_path}"
            tbl = pq.read_table(pq_path)
            meta = {
                k.decode("utf-8"): v.decode("utf-8") for k, v in (tbl.schema.metadata or {}).items()
            }
            assert meta.get("dad_data.k_suppression_threshold") == str(K_SUPPRESSION_THRESHOLD)
            assert meta.get("dad_data.suppression_token") == OPAQUE_SUPPRESSION_TOKEN
            if gold_guard:
                assert meta.get("dad_data.rollup_scope") == "incremental_panel_only"
                assert meta.get("dad_data.excludes_gold_double_count_of") == gold_guard
                assert meta.get("dad_data.do_not_sum_with")
                # Zero Gold count-column name collision!
                assert not (
                    set(tbl.column_names)
                    & {
                        "ballots",
                        "record_count",
                        "state_admin_mail_sent",
                        "state_nvra_removals_total",
                    }
                )
                assert "panel_only_dimension" in tbl.column_names
                assert "gold_overlap_guard" in tbl.column_names

            pub_df = tbl.to_pandas()
            raw_df = con.execute(sql).df()
            leaks = find_k11_leaks(
                raw_df,
                pub_df,
                stratum_cols=stratum,
                breakdown_cols=breakdown,
                count_cols=counts,
                marginal_axes=axes,
                parent_bounds=bounds,
                cumulative_snapshot_col=snap_col,
            )
            assert leaks == [], f"{name} failed independent attacker: {leaks[:10]}"
            stats[name] = (len(pub_df), int(pub_df["k_suppressed"].sum()))

        # Cross-table Washoe NV attack: compute exact election totals from fully published
        # `uocava` table and verify residual slack R - (|S| - 1) >= 11 on every sibling table!
        uocava_pub = pq.read_table(output_dir / "nv_washoe_election_uocava_k11.parquet").to_pandas()
        if not uocava_pub["k_suppressed"].any():
            elec_totals = (
                uocava_pub.groupby("election")["ballot_records"].sum().astype(int).to_dict()
            )
            for sib in (
                "nv_washoe_election_method_status_k11",
                "nv_washoe_election_cure_status_k11",
                "nv_washoe_election_transit_buckets_k11",
            ):
                sdf = pq.read_table(output_dir / f"{sib}.parquet").to_pandas()
                for election, tot in elec_totals.items():
                    sub = sdf[sdf["election"] == election]
                    hid = sub[sub["k_suppressed"]]
                    if len(hid) == 0:
                        continue
                    vis_sum = int(sub[~sub["k_suppressed"]]["ballot_records"].sum())
                    residual = tot - vis_sum
                    assert len(hid) >= 2, f"Cross-table single hidden cell in {sib} {election}"
                    assert residual - (len(hid) - 1) >= 11, (
                        f"Cross-table slack leak in {sib} {election}: R={residual}, |S|={len(hid)}"
                    )

        # Cross-table Maine attack (P0-2): for every visible `(year, snapshot, county, ballot_status)`
        # in `snapshot_trajectory`, subtract visible `county_party_status_reason` rows in that exact
        # bucket and verify zero small/single/slack leaks!
        me_traj = pq.read_table(
            output_dir / "me_absentee_panel_snapshot_trajectory_k11.parquet"
        ).to_pandas()
        me_pr = pq.read_table(
            output_dir / "me_absentee_panel_county_party_status_reason_k11.parquet"
        ).to_pandas()
        _assert_me_cross_table_ballot_status_safe(me_traj, me_pr)
    finally:
        con.close()
    return stats


def _assert_me_cross_table_ballot_status_safe(
    me_traj: pd.DataFrame,
    me_pr: pd.DataFrame,
    *,
    k: int = 11,
) -> None:
    """Verify visible Maine trajectory `ballot_status` totals never leak party/reason cells."""
    for idx in range(len(me_traj)):
        if bool(me_traj.at[idx, "k_suppressed"]):
            continue
        ey = me_traj.at[idx, "election_year"]
        sd = me_traj.at[idx, "snapshot_date"]
        cf = me_traj.at[idx, "county_fips_2022"]
        bs = me_traj.at[idx, "ballot_status"]
        traj_total = int(me_traj.at[idx, "panel_ballot_records"])

        county_slice = me_pr[
            (me_pr["election_year"] == ey)
            & (me_pr["snapshot_date"] == sd)
            & (me_pr["county_fips_2022"] == cf)
        ]
        bs_slice = county_slice[county_slice["ballot_status"] == bs]
        has_county_rollover = bool((county_slice["ballot_status"] == ROLLOVER_LABEL).any())

        vis_rows = bs_slice[~bs_slice["k_suppressed"]]
        vis_cnt = len(vis_rows)
        vis_sum = int(vis_rows["panel_ballot_records"].sum())
        residual = traj_total - vis_sum
        if residual == 0:
            continue
        assert residual >= k, (
            f"ME cross-table small residual for ({ey}, {sd}, {cf}, {bs}): "
            f"traj={traj_total}, vis={vis_sum}, residual={residual}"
        )
        explicit_hid = int(bs_slice["k_suppressed"].sum())
        # When an entire (county, ballot_status) slice is completely withheld and pooled into the
        # opaque county ALL_SUPPRESSED rollover (0 visible rows, 0 explicit hidden rows for `bs`),
        # `me_pr` publishes zero breakdown keys for `bs` and residual == traj_total >= k.
        if vis_cnt == 0 and explicit_hid == 0 and has_county_rollover:
            assert residual == traj_total >= k
            continue
        n_hid_slots = explicit_hid + (1 if has_county_rollover else 0)
        assert n_hid_slots >= 2, (
            f"ME cross-table single hidden slot for ({ey}, {sd}, {cf}, {bs}): "
            f"vis_cnt={vis_cnt}, explicit_hid={explicit_hid}, rollover={has_county_rollover}, "
            f"residual={residual}"
        )
        assert (residual - (n_hid_slots - 1)) >= k, (
            f"ME cross-table slack leak for ({ey}, {sd}, {cf}, {bs}): "
            f"residual={residual}, n_hid_slots={n_hid_slots}"
        )

    # Statewide cross-table check: whenever every county for `(year, snapshot, ballot_status)` is
    # visible in `me_traj`, verify statewide `traj_total - sum(visible me_pr)` is also safe.
    for (ey, sd, bs), grp in me_traj.groupby(
        ["election_year", "snapshot_date", "ballot_status"], sort=False
    ):
        if grp["k_suppressed"].any():
            continue
        state_traj_total = int(grp["panel_ballot_records"].sum())
        snap_pr = me_pr[(me_pr["election_year"] == ey) & (me_pr["snapshot_date"] == sd)]
        bs_pr = snap_pr[snap_pr["ballot_status"] == bs]
        vis_pr = bs_pr[~bs_pr["k_suppressed"]]
        vis_sum = int(vis_pr["panel_ballot_records"].sum())
        residual = state_traj_total - vis_sum
        if residual == 0:
            continue
        assert residual >= k, (
            f"ME statewide cross-table small residual for ({ey}, {sd}, {bs}): "
            f"traj={state_traj_total}, vis={vis_sum}, residual={residual}"
        )
        explicit_hid = int(bs_pr["k_suppressed"].sum())
        n_rollovers = int((snap_pr["ballot_status"] == ROLLOVER_LABEL).sum())
        if len(vis_pr) == 0 and explicit_hid == 0 and n_rollovers > 0:
            continue
        n_hid_slots = explicit_hid + (1 if n_rollovers > 0 else 0)
        assert n_hid_slots >= 2, (
            f"ME statewide cross-table single hidden slot for ({ey}, {sd}, {bs}): "
            f"explicit_hid={explicit_hid}, rollovers={n_rollovers}, residual={residual}"
        )
        assert (residual - (n_hid_slots - 1)) >= k, (
            f"ME statewide cross-table slack leak for ({ey}, {sd}, {bs}): "
            f"residual={residual}, n_hid_slots={n_hid_slots}"
        )


def test_synthetic_end_to_end_exporters_and_cli_pass_independent_attacker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    panel_dir = tmp_path / "panels"
    out_dir = tmp_path / "out"
    _write_synthetic_panels(panel_dir)

    rc = cli_main(["--panel-dir", str(panel_dir), "--output-dir", str(out_dir)])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "voter_hmac" not in captured
    assert "PCT_" not in captured

    stats = _check_all_exported_parquets_with_independent_attacker(panel_dir, out_dir)
    assert len(stats) == 7
    assert all(rows > 0 for rows, _ in stats.values())
    # Negative transit bucket (3 rows) was suppressed and hidden with a complementary bucket!
    assert stats["nv_washoe_election_transit_buckets_k11"][1] >= 4

    # CLI fails closed on k < 11!
    bad_rc = cli_main(
        ["--panel-dir", str(panel_dir), "--output-dir", str(out_dir), "--threshold", "10"]
    )
    assert bad_rc == 1


def test_cumulative_snapshot_differencing_blocks_small_inter_snapshot_deltas(
    tmp_path: Path,
) -> None:
    """P0-1 regression: cumulative Maine snapshots with 1..4 daily deltas cannot be differenced."""
    me_rows = []
    vid = 0
    plan = [
        ("2026-10-30", "23005", "ACT", "D", None, 200),
        ("2026-10-30", "23005", "ACT", "R", None, 150),
        ("2026-10-30", "23005", "REJ", "D", "BND", 40),
        ("2026-10-30", "23005", "REJ", "R", "BND", 30),
        ("2026-10-31", "23005", "ACT", "D", None, 201),  # +1 delta!
        ("2026-10-31", "23005", "ACT", "R", None, 152),  # +2 delta!
        ("2026-10-31", "23005", "REJ", "D", "BND", 43),  # +3 delta!
        ("2026-10-31", "23005", "REJ", "R", "BND", 34),  # +4 delta!
        ("2026-11-02", "23005", "ACT", "D", None, 240),  # +40 vs 10-30 (safe!)
        ("2026-11-02", "23005", "ACT", "R", None, 180),  # +30 vs 10-30 (safe!)
        ("2026-11-02", "23005", "REJ", "D", "BND", 65),  # +25 vs 10-30 (safe!)
        ("2026-11-02", "23005", "REJ", "R", "BND", 55),  # +25 vs 10-30 (safe!)
    ]
    for snap, county, status, party, reason, count in plan:
        for _ in range(count):
            vid += 1
            me_rows.append(
                {
                    "voter_hmac": f"{vid:064x}",
                    "state_abbr": "ME",
                    "election_year": 2026,
                    "snapshot_date": snap,
                    "county_name": "CUMBERLAND",
                    "county_fips_2022": county,
                    "party": party,
                    "ballot_style": "RB",
                    "ballot_status": status,
                    "status_reason": reason,
                    "source_dataset_id": "st_me_absentee_2026g",
                    "precinct": "WARD_1",
                }
            )
    in_pq = tmp_path / "me_absentee_panel.parquet"
    out_dir = tmp_path / "out"
    pq.write_table(pa.Table.from_pylist(me_rows), in_pq)

    con = duckdb.connect(":memory:")
    raw_traj = con.execute(
        f"""
        SELECT state_abbr, CAST(election_year AS BIGINT) AS election_year, snapshot_date,
               county_fips_2022, ballot_status, COUNT(*)::BIGINT AS panel_ballot_records
        FROM read_parquet('{in_pq}') GROUP BY 1, 2, 3, 4, 5
        """
    ).df()
    raw_pr = con.execute(
        f"""
        SELECT state_abbr, CAST(election_year AS BIGINT) AS election_year, snapshot_date,
               county_fips_2022, ballot_status, party,
               COALESCE(status_reason, 'NONE_OR_ACCEPTED') AS status_reason,
               COUNT(*)::BIGINT AS panel_ballot_records
        FROM read_parquet('{in_pq}') GROUP BY 1, 2, 3, 4, 5, 6, 7
        """
    ).df()
    con.close()

    # Non-vacuity: independent attacker catches the planted deltas BEFORE suppression!
    unmasked_traj = raw_traj.copy()
    unmasked_traj["k_suppressed"] = False
    unmasked_traj["suppression_kind"] = "none"
    pre_leaks = find_k11_leaks(
        raw_traj,
        unmasked_traj,
        stratum_cols=("state_abbr", "election_year", "snapshot_date", "county_fips_2022"),
        breakdown_cols=("ballot_status",),
        count_cols=("panel_ballot_records",),
        marginal_axes=(("state_abbr", "election_year", "snapshot_date", "ballot_status"),),
        cumulative_snapshot_col="snapshot_date",
    )
    assert any("consecutive_snapshot_diff_leak" in x for x in pre_leaks)

    export_me_absentee_incremental_rollups(in_pq, out_dir)
    pub_traj = pq.read_table(
        out_dir / "me_absentee_panel_snapshot_trajectory_k11.parquet"
    ).to_pandas()
    pub_pr = pq.read_table(
        out_dir / "me_absentee_panel_county_party_status_reason_k11.parquet"
    ).to_pandas()

    assert (
        find_k11_leaks(
            raw_traj,
            pub_traj,
            stratum_cols=("state_abbr", "election_year", "snapshot_date", "county_fips_2022"),
            breakdown_cols=("ballot_status",),
            count_cols=("panel_ballot_records",),
            marginal_axes=(("state_abbr", "election_year", "snapshot_date", "ballot_status"),),
            cumulative_snapshot_col="snapshot_date",
        )
        == []
    )
    assert (
        find_k11_leaks(
            raw_pr,
            pub_pr,
            stratum_cols=("state_abbr", "election_year", "snapshot_date", "county_fips_2022"),
            breakdown_cols=("ballot_status", "party", "status_reason"),
            count_cols=("panel_ballot_records",),
            marginal_axes=(
                (
                    "state_abbr",
                    "election_year",
                    "snapshot_date",
                    "county_fips_2022",
                    "ballot_status",
                ),
                ("state_abbr", "election_year", "snapshot_date", "ballot_status"),
                (
                    "state_abbr",
                    "election_year",
                    "snapshot_date",
                    "county_fips_2022",
                    "status_reason",
                ),
                ("state_abbr", "election_year", "snapshot_date", "county_fips_2022", "party"),
                ("state_abbr", "election_year", "snapshot_date", "party", "status_reason"),
            ),
            cumulative_snapshot_col="snapshot_date",
        )
        == []
    )
    _assert_me_cross_table_ballot_status_safe(pub_traj, pub_pr)
    assert pub_traj.loc[pub_traj["snapshot_date"] == "2026-10-31", "k_suppressed"].all()
    assert (~pub_traj.loc[pub_traj["snapshot_date"] == "2026-10-30", "k_suppressed"]).all()
    assert (~pub_traj.loc[pub_traj["snapshot_date"] == "2026-11-02", "k_suppressed"]).all()


def test_cumulative_snapshot_stratum_hidden_delta_repros_a_and_b() -> None:
    """P0-1b regressions: newly arriving rare category (Repro A) & non-adjacent t0->t2 (Repro B)."""
    stratum = ("state_abbr", "election_year", "snapshot_date", "county_fips_2022")
    breakdown = ("ballot_status",)
    counts = ("panel_ballot_records",)
    axes = (("state_abbr", "election_year", "snapshot_date", "ballot_status"),)

    # Repro A: new rare category ACH=3 arrives on Day 2 while RNC=20 stays unchanged.
    # Naive complementary pairing hides {ACH=3, RNC=20} (sum=23), leaking 23 - prev(RNC=20) = +3!
    raw_a = pd.DataFrame(
        [
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-30",
                "county_fips_2022": "23005",
                "ballot_status": "ACT",
                "panel_ballot_records": 1000,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-30",
                "county_fips_2022": "23005",
                "ballot_status": "REJ",
                "panel_ballot_records": 50,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-30",
                "county_fips_2022": "23005",
                "ballot_status": "RNC",
                "panel_ballot_records": 20,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-31",
                "county_fips_2022": "23005",
                "ballot_status": "ACT",
                "panel_ballot_records": 1300,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-31",
                "county_fips_2022": "23005",
                "ballot_status": "REJ",
                "panel_ballot_records": 50,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-31",
                "county_fips_2022": "23005",
                "ballot_status": "RNC",
                "panel_ballot_records": 20,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-31",
                "county_fips_2022": "23005",
                "ballot_status": "ACH",
                "panel_ballot_records": 3,
            },
        ]
    )
    # Non-vacuity: naive table leaving ACT=1300 and REJ=50 visible on Day 2 MUST trigger attacker.
    naive_a = raw_a.copy()
    naive_a["k_suppressed"] = naive_a["snapshot_date"].eq("2026-10-31") & naive_a[
        "ballot_status"
    ].isin(["RNC", "ACH"])
    naive_a["suppression_kind"] = [
        OPAQUE_SUPPRESSION_TOKEN if s else "none" for s in naive_a["k_suppressed"]
    ]
    naive_a["panel_ballot_records"] = pd.array(
        [
            pd.NA if s else int(v)
            for s, v in zip(naive_a["k_suppressed"], naive_a["panel_ballot_records"], strict=True)
        ],
        dtype=pd.ArrowDtype(pa.int64()),
    )
    naive_a_leaks = find_k11_leaks(
        raw_a,
        naive_a,
        stratum_cols=stratum,
        breakdown_cols=breakdown,
        count_cols=counts,
        marginal_axes=axes,
        cumulative_snapshot_col="snapshot_date",
    )
    assert any("stratum_snapshot_hidden_delta_leak" in x for x in naive_a_leaks)

    pub_a = suppress_2d_k11(
        raw_a,
        stratum_cols=stratum,
        breakdown_cols=breakdown,
        count_cols=counts,
        marginal_axes=axes,
        cumulative_snapshot_col="snapshot_date",
    )
    assert (
        find_k11_leaks(
            raw_a,
            pub_a,
            stratum_cols=stratum,
            breakdown_cols=breakdown,
            count_cols=counts,
            marginal_axes=axes,
            cumulative_snapshot_col="snapshot_date",
        )
        == []
    )
    # Day 2 cannot leave ACT=1300 visible while hiding only {RNC=20, ACH=3} (delta=+3).
    day2_a = pub_a[pub_a["snapshot_date"] == "2026-10-31"]
    day2_vis_a = int(day2_a[~day2_a["k_suppressed"]]["panel_ballot_records"].sum())
    assert abs((1373 - day2_vis_a) - 20) >= 11 or day2_vis_a == 0

    # Repro B: non-adjacent t0 -> t2 hidden delta (|73 - 70| = 3 while t1 -> t2 is |73 - 84| = 11).
    raw_b = pd.DataFrame(
        [
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-29",
                "county_fips_2022": "23005",
                "ballot_status": "ACT",
                "panel_ballot_records": 1000,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-29",
                "county_fips_2022": "23005",
                "ballot_status": "REJ",
                "panel_ballot_records": 50,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-29",
                "county_fips_2022": "23005",
                "ballot_status": "RNC",
                "panel_ballot_records": 20,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-30",
                "county_fips_2022": "23005",
                "ballot_status": "ACT",
                "panel_ballot_records": 1002,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-30",
                "county_fips_2022": "23005",
                "ballot_status": "REJ",
                "panel_ballot_records": 52,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-30",
                "county_fips_2022": "23005",
                "ballot_status": "RNC",
                "panel_ballot_records": 32,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-31",
                "county_fips_2022": "23005",
                "ballot_status": "ACT",
                "panel_ballot_records": 1022,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-31",
                "county_fips_2022": "23005",
                "ballot_status": "REJ",
                "panel_ballot_records": 53,
            },
            {
                "state_abbr": "ME",
                "election_year": 2026,
                "snapshot_date": "2026-10-31",
                "county_fips_2022": "23005",
                "ballot_status": "RNC",
                "panel_ballot_records": 20,
            },
        ]
    )
    # Non-vacuity: naive table leaving t2 ACT=1022 visible while hiding {REJ=53, RNC=20} leaks |73-70|=3!
    naive_b = raw_b.copy()
    naive_b["k_suppressed"] = naive_b["snapshot_date"].eq("2026-10-30") | (
        naive_b["snapshot_date"].eq("2026-10-31") & naive_b["ballot_status"].isin(["REJ", "RNC"])
    )
    naive_b["suppression_kind"] = [
        OPAQUE_SUPPRESSION_TOKEN if s else "none" for s in naive_b["k_suppressed"]
    ]
    naive_b["panel_ballot_records"] = pd.array(
        [
            pd.NA if s else int(v)
            for s, v in zip(naive_b["k_suppressed"], naive_b["panel_ballot_records"], strict=True)
        ],
        dtype=pd.ArrowDtype(pa.int64()),
    )
    naive_b_leaks = find_k11_leaks(
        raw_b,
        naive_b,
        stratum_cols=stratum,
        breakdown_cols=breakdown,
        count_cols=counts,
        marginal_axes=axes,
        cumulative_snapshot_col="snapshot_date",
    )
    assert any("stratum_snapshot_hidden_delta_leak" in x and "delta=3" in x for x in naive_b_leaks)

    pub_b = suppress_2d_k11(
        raw_b,
        stratum_cols=stratum,
        breakdown_cols=breakdown,
        count_cols=counts,
        marginal_axes=axes,
        cumulative_snapshot_col="snapshot_date",
    )
    assert (
        find_k11_leaks(
            raw_b,
            pub_b,
            stratum_cols=stratum,
            breakdown_cols=breakdown,
            count_cols=counts,
            marginal_axes=axes,
            cumulative_snapshot_col="snapshot_date",
        )
        == []
    )
    # t2 ACT=1022 must be suppressed so t0 -> t2 hidden delta |73 - 70| = 3 cannot leak.
    day3_b = pub_b[pub_b["snapshot_date"] == "2026-10-31"]
    assert day3_b["k_suppressed"].all()


def test_me_cross_table_ballot_status_attack_closed(tmp_path: Path) -> None:
    """P0-2 regression: RNC=405 with (D,ENS)=150, (U,ENS)=250, (R,CNC)=5 cannot leak via trajectory."""
    me_rows = []
    vid = 0
    for county, cname, status, party, reason, count in [
        ("23005", "CUMBERLAND", "ACT", "D", None, 500),
        ("23005", "CUMBERLAND", "ACT", "R", None, 400),
        ("23005", "CUMBERLAND", "ACT", "U", None, 300),
        ("23005", "CUMBERLAND", "REJ", "D", "BND", 80),
        ("23005", "CUMBERLAND", "REJ", "R", "BND", 60),
        ("23005", "CUMBERLAND", "REJ", "U", "BND", 50),
        ("23005", "CUMBERLAND", "RNC", "D", "ENS", 150),
        ("23005", "CUMBERLAND", "RNC", "U", "ENS", 250),
        ("23005", "CUMBERLAND", "RNC", "R", "CNC", 5),
        # Second county provides realistic multi-county cross-axis support so 23005 keeps utility.
        ("23019", "PENOBSCOT", "ACT", "D", None, 420),
        ("23019", "PENOBSCOT", "ACT", "R", None, 380),
        ("23019", "PENOBSCOT", "ACT", "U", None, 290),
        ("23019", "PENOBSCOT", "REJ", "D", "BND", 75),
        ("23019", "PENOBSCOT", "REJ", "R", "BND", 65),
        ("23019", "PENOBSCOT", "REJ", "U", "BND", 55),
        ("23019", "PENOBSCOT", "RNC", "D", "ENS", 120),
        ("23019", "PENOBSCOT", "RNC", "U", "ENS", 180),
        ("23019", "PENOBSCOT", "RNC", "R", "CNC", 25),
    ]:
        for _ in range(count):
            vid += 1
            me_rows.append(
                {
                    "voter_hmac": f"{vid:064x}",
                    "state_abbr": "ME",
                    "election_year": 2026,
                    "snapshot_date": "2026-11-03",
                    "county_name": cname,
                    "county_fips_2022": county,
                    "party": party,
                    "ballot_style": "RB",
                    "ballot_status": status,
                    "status_reason": reason,
                    "source_dataset_id": "st_me_absentee_2026g",
                    "precinct": "WARD_1",
                }
            )
    in_pq = tmp_path / "me_absentee_panel.parquet"
    out_dir = tmp_path / "out"
    pq.write_table(pa.Table.from_pylist(me_rows), in_pq)

    export_me_absentee_incremental_rollups(in_pq, out_dir)
    pub_traj = pq.read_table(
        out_dir / "me_absentee_panel_snapshot_trajectory_k11.parquet"
    ).to_pandas()
    pub_pr = pq.read_table(
        out_dir / "me_absentee_panel_county_party_status_reason_k11.parquet"
    ).to_pandas()

    assert "ballot_status" in pub_pr.columns
    _assert_me_cross_table_ballot_status_safe(pub_traj, pub_pr)

    # Cumberland RNC=405 stays visible in trajectory, while party_reason pairs (R,CNC)=5 with
    # a complementary RNC partner so subtracting visible RNC cells cannot isolate 5.
    cumb_rnc_traj = pub_traj[
        (pub_traj["county_fips_2022"] == "23005") & (pub_traj["ballot_status"] == "RNC")
    ]
    assert int(cumb_rnc_traj["panel_ballot_records"].iloc[0]) == 405
    cumb_pr = pub_pr[pub_pr["county_fips_2022"] == "23005"]
    assert int((~cumb_pr["k_suppressed"]).sum()) > 0
    cumb_rnc_vis = int(
        cumb_pr[(cumb_pr["ballot_status"] == "RNC") & (~cumb_pr["k_suppressed"])][
            "panel_ballot_records"
        ].sum()
    )
    assert 405 - cumb_rnc_vis >= 155

    # Non-vacuity check: verify our cross-table attacker CATCHES a naive table lacking ballot_status
    # complementary pairing (e.g. if only (R, CNC)=5 were hidden leaving residual=5).
    bad_pr = pub_pr.copy()
    mask_d_ens = (
        (bad_pr["county_fips_2022"] == "23005")
        & (bad_pr["ballot_status"] == "RNC")
        & (bad_pr["party"] == "D")
        & (bad_pr["status_reason"] == "ENS")
    )
    mask_u_ens = (
        (bad_pr["county_fips_2022"] == "23005")
        & (bad_pr["ballot_status"] == "RNC")
        & (bad_pr["party"] == "U")
        & (bad_pr["status_reason"] == "ENS")
    )
    if mask_d_ens.any() and mask_u_ens.any():
        bad_pr.loc[mask_d_ens, "k_suppressed"] = False
        bad_pr.loc[mask_d_ens, "panel_ballot_records"] = 150
        bad_pr.loc[mask_u_ens, "k_suppressed"] = False
        bad_pr.loc[mask_u_ens, "panel_ballot_records"] = 250
        with pytest.raises(AssertionError, match="small residual"):
            _assert_me_cross_table_ballot_status_safe(pub_traj, bad_pr)


@pytest.mark.skipif(
    not (DEFAULT_PANEL_DIR / "nv_washoe_mail_panel.parquet").is_file(),
    reason="Local Ring-1 voter panels not present in this environment",
)
def test_real_local_ring1_panels_pass_zero_shared_code_attacker() -> None:
    """Export all 3 real Ring-1 local panels into $HOME/.cache/dad-data-panel-k11/ and attack them."""
    summary = export_all_local_panels(DEFAULT_PANEL_DIR, DEFAULT_CACHE_DIR)
    assert len(summary.artifacts) == 7
    stats = _check_all_exported_parquets_with_independent_attacker(
        DEFAULT_PANEL_DIR, DEFAULT_CACHE_DIR
    )
    assert len(stats) == 7
    for art in summary.artifacts:
        rows, sup = stats[art.name]
        assert rows == art.row_count > 0
        assert sup == art.suppressed_rows
        assert art.published_rows > 0
