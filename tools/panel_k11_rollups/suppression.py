"""Standalone 2D k>=11 primary, complementary, rollover, and residual-slack suppression.

Pure functional disclosure-control core (Pandas + PyArrow + NumPy, zero I/O). Enforces:
1. Strict threshold >= 11 (fail-closed on bools, floats, or < 11).
2. Zero PII or direct-identifier columns on the published schema.
3. Primary suppression whenever any additive count or parent-child remainder is in [1, k - 1].
4. Iterative multi-axis 2D complementary suppression guaranteeing |S| >= 2 and zero-free
   residual slack R - (|S| - 1) >= k (and R - (|S_pos| - 1) >= k) on every protected axis.
5. Opaque rollover collapse (`ALL_SUPPRESSED`, single token `k11_suppressed`) for unresolvable
   small marginal slices or strata so primary, complementary, and collapsed cells stay
   indistinguishable on disk.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

K_SUPPRESSION_THRESHOLD: int = 11
OPAQUE_SUPPRESSION_TOKEN: str = "k11_suppressed"
ROLLOVER_LABEL: str = "ALL_SUPPRESSED"

_FORBIDDEN_PII_COL_RE = re.compile(
    r"^(?:voter_hmac|voter_id|ncid|sos_voter_id|county_voter_id|state_voter_id|"
    r"precinct|precinct_id|precinct_code|precinct_name|vtd|ward|"
    r"first_name|middle_name|last_name|full_name|voter_name|name|"
    r"dob|date_of_birth|birth_date|birth_year|ssn|social_security|"
    r"email|email_address|phone|phone_number|telephone|mobile|"
    r"address|home_address|street_address|residential_address|mailing_address|"
    r"drivers_license|ip_address)$",
    re.IGNORECASE,
)


def validate_k_threshold(
    threshold: int,
    *,
    min_threshold: int = K_SUPPRESSION_THRESHOLD,
) -> int:
    """Fail closed unless min_threshold >= 11 and threshold >= min_threshold (real ints only)."""
    if isinstance(min_threshold, bool) or not isinstance(min_threshold, int):
        raise TypeError(
            f"k-suppression min_threshold must be an int >= {K_SUPPRESSION_THRESHOLD}, "
            f"got {min_threshold!r}"
        )
    if min_threshold < K_SUPPRESSION_THRESHOLD:
        raise ValueError(
            f"k-suppression min_threshold must be >= {K_SUPPRESSION_THRESHOLD}, got {min_threshold}"
        )
    if isinstance(threshold, bool) or not isinstance(threshold, int):
        raise TypeError(
            f"k-suppression threshold must be an int >= {min_threshold}, got {threshold!r}"
        )
    if threshold < min_threshold:
        raise ValueError(f"k-suppression threshold must be >= {min_threshold}, got {threshold}")
    return threshold


def assert_zero_pii_columns(columns: Sequence[str]) -> None:
    """Fail closed if any direct voter identifier, PII, or fine precinct column is present."""
    bad = sorted(col for col in columns if _FORBIDDEN_PII_COL_RE.match(col.strip()))
    if bad:
        raise ValueError(f"Forbidden PII or fine-grain columns in k>=11 rollup output: {bad}")


def _capture_raw_counts(df: pd.DataFrame, count_cols: Sequence[str]) -> dict[str, list[int]]:
    """Snapshot non-negative integer counts prior to masking, failing closed on bad values."""
    raw: dict[str, list[int]] = {}
    for col in count_cols:
        vals: list[int] = []
        for idx, val in enumerate(df[col].tolist()):
            if isinstance(val, (bool, np.bool_)):
                raise TypeError(f"Boolean count in column {col!r} at row {idx}: {val!r}")
            if isinstance(val, (int, np.integer)):
                iv = int(val)
            elif isinstance(val, (float, np.floating)):
                if not np.isfinite(val) or not float(val).is_integer():
                    raise ValueError(f"Non-integer count in column {col!r} at row {idx}: {val!r}")
                iv = int(val)
            else:
                raise TypeError(f"Invalid count in column {col!r} at row {idx}: {val!r}")
            if iv < 0:
                raise ValueError(f"Negative count in column {col!r} at row {idx}: {val!r}")
            vals.append(iv)
        raw[col] = vals
    return raw


def _hidden_group_is_leaky(
    vals: Sequence[int],
    *,
    threshold: int,
    all_rows_min_one: bool,
) -> bool:
    """Return True when hidden cells leak a [1, threshold - 1] value via exact or slack bounds."""
    n_hidden = len(vals)
    if n_hidden == 0:
        return False
    residual = sum(vals)
    if residual == 0:
        return False
    if n_hidden == 1:
        return True
    if all_rows_min_one:
        # Zero-free residual slack: every hidden row is known >= 1, so max cell is R - (|S| - 1).
        return (residual - (n_hidden - 1)) < threshold
    n_pos = sum(1 for v in vals if v > 0)
    return residual < threshold or (residual - max(0, n_pos - 1)) < threshold


def _collapse_rows_to_rollover(
    work: pd.DataFrame,
    raw_counts: dict[str, list[int]],
    *,
    drop_indices: set[int],
    stratum_cols: Sequence[str],
    breakdown_cols: Sequence[str],
    count_cols: Sequence[str],
    suppressed: list[bool],
) -> tuple[pd.DataFrame, dict[str, list[int]], list[bool], int]:
    """Pool dropped rows by coarsest stratum into one opaque ALL_SUPPRESSED rollover row."""
    if not drop_indices:
        return work, raw_counts, suppressed, 0

    by_stratum: dict[tuple[Any, ...], list[int]] = {}
    for idx in sorted(drop_indices):
        key = tuple(work.at[idx, c] for c in stratum_cols)
        by_stratum.setdefault(key, []).append(idx)

    # Also merge any existing ALL_SUPPRESSED rollover row in the same stratum so each stratum
    # emits at most one opaque rollover row.
    all_drop = set(drop_indices)
    for idx in range(len(work)):
        if idx in all_drop:
            continue
        if all(work.at[idx, c] == ROLLOVER_LABEL for c in breakdown_cols):
            key = tuple(work.at[idx, c] for c in stratum_cols)
            if key in by_stratum:
                by_stratum[key].append(idx)
                all_drop.add(idx)

    keep = [i for i in range(len(work)) if i not in all_drop]
    kept_records = work.iloc[keep].to_dict(orient="records")
    new_suppressed = [suppressed[i] for i in keep]
    new_raw = {col: [raw_counts[col][i] for i in keep] for col in count_cols}

    rollover_records: list[dict[str, Any]] = []
    for idxs in by_stratum.values():
        template = work.iloc[idxs[0]].to_dict()
        for col in breakdown_cols:
            template[col] = ROLLOVER_LABEL
        for col in count_cols:
            total = sum(raw_counts[col][i] for i in idxs)
            template[col] = total
            new_raw[col].append(total)
        rollover_records.append(template)
        new_suppressed.append(True)

    rebuilt = pd.DataFrame(kept_records + rollover_records, columns=work.columns).reset_index(
        drop=True
    )
    return rebuilt, new_raw, new_suppressed, len(rollover_records)


def suppress_2d_k11(
    df: pd.DataFrame,
    *,
    stratum_cols: Sequence[str],
    breakdown_cols: Sequence[str],
    count_cols: Sequence[str],
    marginal_axes: Sequence[Sequence[str]] = (),
    parent_bounds: Mapping[str, str] | None = None,
    cumulative_snapshot_col: str | None = None,
    threshold: int = K_SUPPRESSION_THRESHOLD,
) -> pd.DataFrame:
    """Apply strict multi-axis 2D k>=11 primary, complementary, rollover, slack, and snapshot-diff suppression.

    Every suppressed row has all `count_cols` nulled (`pd.NA`), `k_suppressed = True`, and
    `suppression_kind = "k11_suppressed"` (one opaque token for primary, complementary, and
    rollover rows). True zero cells on unsuppressed rows stay `0` (distinct from suppressed NULL).

    When `cumulative_snapshot_col` is set (e.g., `"snapshot_date"` on cumulative state panels),
    within each entity series `(non-snapshot stratum + breakdown cols)` ordered by that column,
    adjacent visible snapshots whose counts differ by `1 <= |v_curr - v_prev| < threshold` are
    suppressed and fed back into the 2D complementary + rollover fixed-point loop until both
    marginal invariants and consecutive-snapshot differencing invariants hold simultaneously.
    """
    threshold = validate_k_threshold(threshold)
    assert_zero_pii_columns(list(df.columns))

    if not stratum_cols:
        raise ValueError("stratum_cols must be non-empty")
    if not breakdown_cols:
        raise ValueError("breakdown_cols must be non-empty")
    if not count_cols:
        raise ValueError("count_cols must be non-empty")

    required = list(
        dict.fromkeys(
            [
                *stratum_cols,
                *breakdown_cols,
                *count_cols,
                *([cumulative_snapshot_col] if cumulative_snapshot_col else []),
                *(c for axis in marginal_axes for c in axis),
                *(parent_bounds or {}).keys(),
                *(parent_bounds or {}).values(),
            ]
        )
    )
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required suppression columns: {missing}")

    if df.empty:
        out = df.copy()
        out["k_suppressed"] = pd.Series([], dtype=pd.ArrowDtype(pa.bool_()))
        out["suppression_kind"] = pd.Series([], dtype=pd.ArrowDtype(pa.string()))
        out.attrs["collapsed_groups"] = 0
        out.attrs["primary_suppressed_rows"] = 0
        return out

    primary_col = count_cols[0]
    parent_map = dict(parent_bounds or {})
    for child, parent in parent_map.items():
        if child not in count_cols or parent not in count_cols:
            raise ValueError(f"parent_bounds ({child!r} -> {parent!r}) must reference count_cols")

    work = df.copy().reset_index(drop=True)
    for col in breakdown_cols:
        work[col] = work[col].astype(object)

    raw_counts = _capture_raw_counts(work, count_cols)
    for child, parent in parent_map.items():
        for idx in range(len(work)):
            if raw_counts[child][idx] > raw_counts[parent][idx]:
                raise ValueError(f"{child!r} exceeds its parent {parent!r} at row {idx}")

    def _measure_val(measure: tuple[str, str], row_idx: int) -> int:
        kind, col = measure
        if kind == "count":
            return raw_counts[col][row_idx]
        parent = parent_map[col]
        return raw_counts[parent][row_idx] - raw_counts[col][row_idx]

    measures: list[tuple[str, str]] = [("count", c) for c in count_cols] + [
        ("rest", child) for child in parent_map
    ]

    # Step 1: primary suppression on [1, threshold - 1] for every count and parent-child rest.
    suppressed = [
        any(0 < _measure_val(m, i) < threshold for m in measures) for i in range(len(work))
    ]
    primary_count = sum(suppressed)

    all_axes: list[tuple[str, ...]] = list(
        dict.fromkeys([tuple(stratum_cols), *(tuple(a) for a in marginal_axes)])
    )
    coarsest_axis = tuple(stratum_cols)
    collapsed_groups = 0

    # Snapshot exact original pre-collapse totals on EVERY axis and exact original per-cell values
    # so post-collapse rollover checks and cumulative snapshot hidden-delta checks enforce true
    # residuals even after rare cells collapse into coarsest-stratum `ALL_SUPPRESSED` rows.
    orig_axis_totals: dict[tuple[str, ...], dict[tuple[Any, ...], dict[tuple[str, str], int]]] = {}
    for axis in all_axes:
        totals_map: dict[tuple[Any, ...], dict[tuple[str, str], int]] = {}
        grouped_orig = work.groupby(list(axis), sort=False, dropna=False).indices
        for akey, idxs in grouped_orig.items():
            key_tuple = akey if isinstance(akey, tuple) else (akey,)
            totals_map[key_tuple] = {m: sum(_measure_val(m, i) for i in idxs) for m in measures}
        orig_axis_totals[axis] = totals_map

    orig_cell_vals: dict[tuple[tuple[Any, ...], tuple[Any, ...]], dict[tuple[str, str], int]] = {}
    for i in range(len(work)):
        skey = tuple(work.at[i, c] for c in stratum_cols)
        bkey = tuple(work.at[i, c] for c in breakdown_cols)
        orig_cell_vals[(skey, bkey)] = {m: _measure_val(m, i) for m in measures}
    zero_measures: dict[tuple[str, str], int] = {m: 0 for m in measures}

    series_cols: list[str] = (
        [c for c in dict.fromkeys([*stratum_cols, *breakdown_cols]) if c != cumulative_snapshot_col]
        if cumulative_snapshot_col
        else []
    )
    snap_stratum_cols: list[str] = (
        [c for c in stratum_cols if c != cumulative_snapshot_col] if cumulative_snapshot_col else []
    )
    orig_snap_groups: list[list[tuple[Any, tuple[Any, ...]]]] = []
    if cumulative_snapshot_col and cumulative_snapshot_col in stratum_cols and snap_stratum_cols:
        snap_col_pos = stratum_cols.index(cumulative_snapshot_col)
        by_base_skey: dict[tuple[Any, ...], list[tuple[Any, tuple[Any, ...]]]] = {}
        for full_skey in orig_axis_totals[coarsest_axis]:
            snap_val = full_skey[snap_col_pos]
            base_skey = full_skey[:snap_col_pos] + full_skey[snap_col_pos + 1 :]
            by_base_skey.setdefault(base_skey, []).append((snap_val, full_skey))
        for snap_items in by_base_skey.values():
            if len(snap_items) > 1:
                snap_items.sort(key=lambda pair: str(pair[0]))
                orig_snap_groups.append(snap_items)

    def _leaky_measure_for_vals(
        vals_by_measure: Mapping[tuple[str, str], Sequence[int]],
        *,
        is_rollover_present: bool,
    ) -> tuple[str, str] | None:
        for m in measures:
            kind, col = m
            min_one = kind == "count" and col == primary_col and not is_rollover_present
            if _hidden_group_is_leaky(
                vals_by_measure[m],
                threshold=threshold,
                all_rows_min_one=min_one,
            ):
                return m
        return None

    # Outer fixed-point loop: complementary suppression across all axes + cumulative snapshot
    # differencing + rollover pooling of any unresolvable all-suppressed leaky slice into the
    # coarsest stratum's opaque ALL_SUPPRESSED row.
    while True:
        is_rollover = [
            all(work.at[i, c] == ROLLOVER_LABEL for c in breakdown_cols) for i in range(len(work))
        ]
        # Precompute axis groupings once per outer iteration (Step 2 never changes `work`).
        # Rollover rows (`ALL_SUPPRESSED`) pool dropped categories within their coarsest stratum,
        # so they participate only on `coarsest_axis` and never form fake cross-stratum categories.
        axis_groups: list[tuple[tuple[str, ...], list[tuple[tuple[Any, ...], list[int]]]]] = []
        for axis in all_axes:
            if axis == coarsest_axis:
                grouped = work.groupby(list(axis), sort=False, dropna=False).indices
                items = [
                    (akey if isinstance(akey, tuple) else (akey,), list(idxs))
                    for akey, idxs in grouped.items()
                ]
                axis_groups.append((axis, items))
            else:
                non_roll = work.loc[[not r for r in is_rollover]]
                grouped = non_roll.groupby(list(axis), sort=False, dropna=False).indices
                orig_idx = non_roll.index.tolist()
                items = [
                    (
                        akey if isinstance(akey, tuple) else (akey,),
                        [orig_idx[pos] for pos in idxs],
                    )
                    for akey, idxs in grouped.items()
                ]
                axis_groups.append((axis, items))

        # Precompute cumulative entity series & non-rollover stratum index (non-rollover rows only).
        entity_series_groups: list[list[int]] = []
        non_roll_by_skey: dict[tuple[Any, ...], list[int]] = {}
        if cumulative_snapshot_col and series_cols:
            non_roll = work.loc[[not r for r in is_rollover]]
            if not non_roll.empty:
                orig_idx = non_roll.index.tolist()
                for idxs in non_roll.groupby(
                    series_cols, sort=False, dropna=False
                ).indices.values():
                    rows_in_series = [orig_idx[pos] for pos in idxs]
                    if len(rows_in_series) > 1:
                        rows_in_series.sort(
                            key=lambda idx: str(work.at[idx, cumulative_snapshot_col])
                        )
                        entity_series_groups.append(rows_in_series)
                if orig_snap_groups:
                    for ri in orig_idx:
                        skey = tuple(work.at[ri, c] for c in stratum_cols)
                        non_roll_by_skey.setdefault(skey, []).append(ri)

        def _effective_hidden_vals(
            axis: tuple[str, ...],
            akey: tuple[Any, ...],
            idx_list: Sequence[int],
            sup_idxs: Sequence[int],
        ) -> tuple[dict[tuple[str, str], list[int]], bool]:
            """Include any collapsed-into-rollover mass belonging to `(axis, akey)`."""
            orig_tot = orig_axis_totals[axis].get(akey)
            vals_map: dict[tuple[str, str], list[int]] = {}
            has_collapsed_mass = False
            for m in measures:
                vals = [_measure_val(m, i) for i in sup_idxs]
                if orig_tot is not None and axis != coarsest_axis:
                    present_sum = sum(_measure_val(m, i) for i in idx_list)
                    collapsed_part = orig_tot[m] - present_sum
                    if collapsed_part > 0:
                        vals.append(collapsed_part)
                        has_collapsed_mass = True
                vals_map[m] = vals
            return vals_map, has_collapsed_mass

        # Step 2: multi-axis 2D complementary + cumulative snapshot-differencing fixed point.
        while True:
            step_changed = False

            # Step 2a: consecutive and pairwise snapshot differencing on cumulative entity series.
            for rows_in_series in entity_series_groups:
                vis_rows = [i for i in rows_in_series if not suppressed[i]]
                if len(vis_rows) < 2:
                    continue
                kept_vis = [vis_rows[0]]
                for curr_i in vis_rows[1:]:
                    if any(
                        0 < abs(_measure_val(m, curr_i) - _measure_val(m, prev_i)) < threshold
                        for prev_i in kept_vis
                        for m in measures
                    ):
                        suppressed[curr_i] = True
                        step_changed = True
                    else:
                        kept_vis.append(curr_i)

            # Step 2b: cumulative stratum-level hidden-delta protection across all snapshot pairs.
            # Uses pre-collapse stratum totals and cell values so newly arriving categories,
            # non-adjacent snapshot pairs (t_a vs t_b), and post-collapse rollover mass cannot
            # yield a hidden residual difference in [1, threshold - 1].
            for ordered_snaps in orig_snap_groups:
                for pos, (_curr_s, curr_skey) in enumerate(ordered_snaps):
                    curr_rows = non_roll_by_skey.get(curr_skey, ())
                    curr_vis = [i for i in curr_rows if not suppressed[i]]
                    if not curr_vis:
                        continue
                    curr_tot = orig_axis_totals[coarsest_axis][curr_skey]
                    curr_by_key = {
                        tuple(work.at[i, c] for c in breakdown_cols): i for i in curr_vis
                    }
                    curr_vis_keys = set(curr_by_key)
                    leaky_pair: tuple[tuple[str, str], tuple[Any, ...]] | None = None
                    for other_pos, (_other_s, other_skey) in enumerate(ordered_snaps):
                        if other_pos == pos:
                            continue
                        other_tot = orig_axis_totals[coarsest_axis][other_skey]
                        for m in measures:
                            curr_hid_sum = curr_tot[m] - sum(
                                _measure_val(m, curr_by_key[k]) for k in curr_vis_keys
                            )
                            if curr_hid_sum == 0:
                                continue
                            other_hid_sum = other_tot[m] - sum(
                                orig_cell_vals.get((other_skey, k), zero_measures)[m]
                                for k in curr_vis_keys
                            )
                            if 0 < abs(curr_hid_sum - other_hid_sum) < threshold:
                                leaky_pair = (m, other_skey)
                                break
                        if leaky_pair is not None:
                            break
                    if leaky_pair is not None:
                        leaky_m, other_skey = leaky_pair
                        cands = [
                            (
                                abs(
                                    _measure_val(leaky_m, i)
                                    - orig_cell_vals.get(
                                        (
                                            other_skey,
                                            tuple(work.at[i, c] for c in breakdown_cols),
                                        ),
                                        zero_measures,
                                    )[leaky_m]
                                ),
                                raw_counts[primary_col][i],
                                i,
                            )
                            for i in curr_vis
                        ]
                        pos_cands = [c for c in cands if c[0] > 0]
                        chosen = min(pos_cands or cands)[2]
                        suppressed[chosen] = True
                        step_changed = True

            # Step 2c: multi-axis 2D complementary + residual-slack closure.
            for axis, groups in axis_groups:
                for akey, idx_list in groups:
                    sup_idxs = [i for i in idx_list if suppressed[i]]
                    vis_idxs = [i for i in idx_list if not suppressed[i]]
                    if not vis_idxs:
                        continue
                    vals_map, has_collapsed_mass = _effective_hidden_vals(
                        axis, akey, idx_list, sup_idxs
                    )
                    if not sup_idxs and not has_collapsed_mass:
                        continue
                    has_rollover = has_collapsed_mass or any(is_rollover[i] for i in sup_idxs)
                    leaky = _leaky_measure_for_vals(vals_map, is_rollover_present=has_rollover)
                    if leaky is None:
                        continue
                    # Pick smallest visible row adding positive mass to the leaky measure, else
                    # smallest visible row overall.
                    pos_cands = [
                        (_measure_val(leaky, i), raw_counts[primary_col][i], i)
                        for i in vis_idxs
                        if _measure_val(leaky, i) > 0
                    ]
                    if pos_cands:
                        chosen = min(pos_cands)[2]
                    else:
                        chosen = min((raw_counts[primary_col][i], i) for i in vis_idxs)[1]
                    suppressed[chosen] = True
                    step_changed = True
            if not step_changed:
                break

        # Step 3: detect any unresolvable all-suppressed leaky slices (on finer marginal axes or
        # the coarsest stratum) and pool them into opaque ALL_SUPPRESSED rollover rows.
        to_collapse: set[int] = set()
        for axis, groups in axis_groups:
            for akey, idx_list in groups:
                if not all(suppressed[i] for i in idx_list):
                    continue
                if len(idx_list) == 1 and is_rollover[idx_list[0]]:
                    continue
                vals_map, has_collapsed_mass = _effective_hidden_vals(
                    axis, akey, idx_list, idx_list
                )
                has_rollover = has_collapsed_mass or any(is_rollover[i] for i in idx_list)
                if _leaky_measure_for_vals(vals_map, is_rollover_present=has_rollover) or (
                    axis != coarsest_axis
                    and len(idx_list) == 1
                    and any(0 < _measure_val(m, idx_list[0]) < threshold for m in measures)
                ):
                    to_collapse.update(idx_list)

        if not to_collapse:
            break

        prev_len = len(work)
        work, raw_counts, suppressed, n_new = _collapse_rows_to_rollover(
            work,
            raw_counts,
            drop_indices=to_collapse,
            stratum_cols=stratum_cols,
            breakdown_cols=breakdown_cols,
            count_cols=count_cols,
            suppressed=suppressed,
        )
        collapsed_groups += n_new
        # Strict termination safety guard when a single non-rollover row becomes a rollover row.
        if len(work) >= prev_len and all(
            all(work.at[i, c] == ROLLOVER_LABEL for c in breakdown_cols)
            for i in range(len(work))
            if suppressed[i]
        ):
            break

    # Final masking: null all count_cols on suppressed rows; emit one single opaque token.
    out = work.copy()
    for col in count_cols:
        out[col] = pd.array(
            [pd.NA if suppressed[i] else raw_counts[col][i] for i in range(len(out))],
            dtype=pd.ArrowDtype(pa.int64()),
        )
    out["k_suppressed"] = pd.Series(suppressed, dtype=pd.ArrowDtype(pa.bool_()))
    out["suppression_kind"] = pd.Series(
        [OPAQUE_SUPPRESSION_TOKEN if s else "none" for s in suppressed],
        dtype=pd.ArrowDtype(pa.string()),
    )
    out.attrs["collapsed_groups"] = collapsed_groups
    out.attrs["primary_suppressed_rows"] = primary_count
    assert_zero_pii_columns(list(out.columns))
    return out
