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
    # so they count as opaque hidden mass in the coarsest stratum and are excluded from finer
    # category keys.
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
            if not hid_idxs:
                continue
            has_rollover = any(
                all(pub_df.at[i, c] == "ALL_SUPPRESSED" for c in breakdown_cols) for i in hid_idxs
            )
            # If the entire stratum collapsed into ONE opaque ALL_SUPPRESSED row, the adversary
            # cannot know how many original categories or cells were pooled inside it.
            if len(idxs) == 1 and has_rollover:
                continue

            axis_tot = raw_axis_totals[axis].get(akey)
            if axis_tot is None:
                continue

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
                if len(hid_idxs) == 1:
                    leaks.append(
                        f"single_hidden_cell:axis={axis}:key={akey}:measure={m}:residual={residual}"
                    )
                    continue
                if m == primary_col and not has_rollover:
                    if (residual - (len(hid_idxs) - 1)) < k:
                        leaks.append(
                            f"zero_free_slack_leak:axis={axis}:key={akey}:measure={m}:"
                            f"n_hid={len(hid_idxs)}:residual={residual}"
                        )
                else:
                    if residual < k:
                        leaks.append(
                            f"small_residual_leak:axis={axis}:key={akey}:measure={m}:"
                            f"residual={residual}"
                        )
                    else:
                        # Count positive hidden rows (for non-rollover exact cells).
                        n_pos = 0
                        for i in hid_idxs:
                            rkey = tuple(pub_df.at[i, c] for c in key_cols)
                            if rkey in raw_truth and raw_truth[rkey][m] > 0:
                                n_pos += 1
                        if n_pos > 0 and (residual - (n_pos - 1)) < k:
                            leaks.append(
                                f"positive_slack_leak:axis={axis}:key={akey}:measure={m}:"
                                f"n_pos={n_pos}:residual={residual}"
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
        ),
        (
            "me_absentee_panel_county_party_status_reason_k11",
            f"""
            SELECT COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'ME') AS state_abbr,
                   CAST(election_year AS BIGINT) AS election_year,
                   COALESCE(NULLIF(TRIM(CAST(snapshot_date AS VARCHAR)), ''), 'UNKNOWN') AS snapshot_date,
                   COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '23000') AS county_fips_2022,
                   COALESCE(NULLIF(TRIM(CAST(party AS VARCHAR)), ''), 'UNKNOWN') AS party,
                   COALESCE(NULLIF(TRIM(CAST(status_reason AS VARCHAR)), ''), 'NONE_OR_ACCEPTED') AS status_reason,
                   COUNT(*)::BIGINT AS panel_ballot_records
            FROM read_parquet('{panel_dir / "me_absentee_panel.parquet"}')
            GROUP BY 1, 2, 3, 4, 5, 6
            """,
            ("state_abbr", "election_year", "snapshot_date", "county_fips_2022"),
            ("party", "status_reason"),
            ("panel_ballot_records",),
            (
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
        ),
    ]

    try:
        for name, sql, stratum, breakdown, counts, axes, bounds, gold_guard in specs:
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
    finally:
        con.close()
    return stats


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
