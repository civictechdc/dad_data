"""2D k>=11 primary, complementary, rollover, and residual-slack disclosure control for NC mail."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

K_SUPPRESSION_THRESHOLD: int = 11

NC_RACE_K11_SUPPRESS_VALUE_COLS: tuple[str, ...] = (
    "ballots_sent",
    "ballots_returned",
    "ballots_accepted",
    "ballots_cured",
    "ballots_rejected_total",
    "unresolved_returns",
    "rej_postal_late",
    "rej_signature_witness_envelope",
    "rej_other",
    "arrived_post_eday",
    "arrived_after_t1",
    "arrived_after_t3",
    "arrived_after_t7",
    "returned_with_dates",
    "share_arrived_by_t7",
    "share_arrived_by_t3",
    "share_arrived_by_t1",
    "share_arrived_by_t0",
    "late_rejection_rate",
    "signature_witness_defect_rate",
)
NC_RACE_K11_SUBCOUNT_RATE_PAIRS: tuple[tuple[str, str | None], ...] = (
    ("ballots_accepted", None),
    ("ballots_cured", None),
    ("ballots_rejected_total", None),
    ("unresolved_returns", None),
    ("rej_postal_late", "late_rejection_rate"),
    ("rej_signature_witness_envelope", "signature_witness_defect_rate"),
    ("rej_other", None),
    ("returned_with_dates", None),
    ("arrived_post_eday", "share_arrived_by_t0"),
    ("arrived_after_t1", "share_arrived_by_t1"),
    ("arrived_after_t3", "share_arrived_by_t3"),
    ("arrived_after_t7", "share_arrived_by_t7"),
)
NC_RACE_K11_PAIRED_SUPPRESS_GROUPS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    # Returned ballots can still be unresolved after counting acceptances and rejections.
    # Nulling either side nulls both plus sub-rejections, rejection rates, and share_arrived_by_t0
    # so subtraction or rate*denom cannot recover [1, 10].
    (
        ("ballots_accepted", "ballots_rejected_total", "unresolved_returns"),
        (
            "ballots_cured",
            "rej_postal_late",
            "rej_signature_witness_envelope",
            "late_rejection_rate",
            "signature_witness_defect_rate",
            "arrived_post_eday",
            "share_arrived_by_t0",
        ),
    ),
    # Sub-rejection partition: ballots_rejected_total = rej_postal_late + rej_swe + rej_other.
    # Nulling any sub-rejection nulls all plus paired rates, arrived_post_eday, and
    # share_arrived_by_t0.
    (
        ("rej_postal_late", "rej_signature_witness_envelope", "rej_other"),
        (
            "late_rejection_rate",
            "signature_witness_defect_rate",
            "arrived_post_eday",
            "share_arrived_by_t0",
        ),
    ),
    # Ballots that arrived after day 1 also arrived after day 3, and so on. Hiding
    # returned_with_dates (when 1..10 ballots are dated or undated) must hide every arrival
    # share so an attacker cannot recover the denominator d = returned_with_dates from
    # share_arrived_by_t* and subtract it from ballots_returned.
    (("returned_with_dates",), ("arrived_after_t7",)),
    (("arrived_after_t7",), ("arrived_after_t3",)),
    (("arrived_after_t3",), ("arrived_after_t1",)),
    (("arrived_after_t1",), ("arrived_post_eday",)),
)
NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS: tuple[str, ...] = (
    "ballots_sent",
    "ballots_returned",
    "returned_with_dates",
    "ballots_rejected_total",
    "unresolved_returns",
    "ballots_accepted",
    "ballots_cured",
    "rej_postal_late",
    "rej_signature_witness_envelope",
    "rej_other",
    "arrived_post_eday",
    "arrived_after_t1",
    "arrived_after_t3",
    "arrived_after_t7",
)
NC_RACE_K11_COL_PARENT_BOUNDS: dict[str, str] = {
    "ballots_accepted": "ballots_returned",
    "ballots_cured": "ballots_accepted",
    "ballots_rejected_total": "ballots_returned",
    "unresolved_returns": "ballots_returned",
    "rej_postal_late": "ballots_rejected_total",
    "rej_signature_witness_envelope": "ballots_rejected_total",
    "rej_other": "ballots_rejected_total",
    "arrived_post_eday": "arrived_after_t1",
    "arrived_after_t1": "arrived_after_t3",
    "arrived_after_t3": "arrived_after_t7",
    "arrived_after_t7": "returned_with_dates",
    "returned_with_dates": "ballots_returned",
}


def validate_k_threshold(
    threshold: int,
    *,
    min_threshold: int = K_SUPPRESSION_THRESHOLD,
) -> int:
    """Fail closed unless min_threshold >= 11 and threshold >= min_threshold (real ints only)."""
    if isinstance(min_threshold, bool) or not isinstance(min_threshold, int):
        raise ValueError(
            f"k-suppression min_threshold must be an int >= {K_SUPPRESSION_THRESHOLD}, "
            f"got {min_threshold!r}"
        )
    if min_threshold < K_SUPPRESSION_THRESHOLD:
        raise ValueError(
            f"k-suppression min_threshold must be >= {K_SUPPRESSION_THRESHOLD}, got {min_threshold}"
        )
    if isinstance(threshold, bool) or not isinstance(threshold, int):
        raise ValueError(
            f"k-suppression threshold must be an int >= {min_threshold}, got {threshold!r}"
        )
    if threshold < min_threshold:
        raise ValueError(f"k-suppression threshold must be >= {min_threshold}, got {threshold}")
    return threshold


def _capture_raw_counts(df: pd.DataFrame, count_cols: Sequence[str]) -> dict[str, list[int]]:
    """Snapshot integer counts before masking, failing closed on nulls, bools, or bad types."""
    raw_counts: dict[str, list[int]] = {}
    for col in count_cols:
        vals: list[int] = []
        for row_idx, val in enumerate(df[col].tolist()):
            if isinstance(val, (bool, np.bool_)):
                raise ValueError(f"Boolean count in column {col!r} at row {row_idx}: {val!r}")
            if isinstance(val, (int, np.integer)):
                iv = int(val)
            elif isinstance(val, (float, np.floating)):
                if not np.isfinite(val) or not float(val).is_integer():
                    raise ValueError(
                        f"Non-integer count in column {col!r} at row {row_idx}: {val!r}"
                    )
                iv = int(val)
            else:
                raise ValueError(f"Invalid count in column {col!r} at row {row_idx}: {val!r}")
            if iv < 0:
                raise ValueError(f"Negative count in column {col!r} at row {row_idx}: {val!r}")
            vals.append(iv)
        raw_counts[col] = vals
    return raw_counts


def _with_implied_counts(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Add the counts that a reader can work out, so that they are protected like the others.

    Each share must match its counts. Otherwise the engine would protect one count while a reader
    works out another.
    """
    df = raw_df.copy()
    for count_col, share_col in NC_RACE_K11_SUBCOUNT_RATE_PAIRS:
        if share_col not in df.columns:
            continue
        on_time = share_col.startswith("share_arrived_by_")  # its count is of those that came later
        whole_col = "returned_with_dates" if on_time else "ballots_returned"
        if whole_col not in df.columns:
            raise ValueError(f"Column {share_col!r} needs {whole_col!r}, which it is a share of")
        wholes = _capture_raw_counts(df, [whole_col])[whole_col]
        counts = []
        for row_idx, (share, whole) in enumerate(zip(df[share_col].tolist(), wholes)):
            if whole == 0 and pd.isna(share):
                share = 0  # of nothing
            elif (
                whole == 0
                or pd.isna(share)
                or isinstance(share, (bool, np.bool_, str))
                or not 0 <= share <= 1
            ):
                raise ValueError(
                    f"Invalid share in column {share_col!r} at row {row_idx}: {share!r}; "
                    f"expected 0 to 1, or null where {whole_col!r} is 0"
                )
            part = round(share * whole)
            counts.append(whole - part if on_time else part)
        if count_col not in df.columns:
            df[count_col] = counts
        for row_idx, count in enumerate(_capture_raw_counts(df, [count_col])[count_col]):
            if count != counts[row_idx]:
                raise ValueError(
                    f"{share_col!r} of {whole_col!r} contradicts {count_col!r} at row {row_idx}"
                )
    outcomes = ["ballots_returned", "ballots_accepted", "ballots_rejected_total"]
    if set(outcomes) <= set(df.columns):
        columns = _capture_raw_counts(df, outcomes).values()
        df["unresolved_returns"] = [
            total - accepted - rejected for total, accepted, rejected in zip(*columns)
        ]
    rejected = ["ballots_rejected_total", "rej_postal_late", "rej_signature_witness_envelope"]
    if set(rejected) <= set(df.columns):
        columns = _capture_raw_counts(df, rejected).values()
        df["rej_other"] = [total - late - defect for total, late, defect in zip(*columns)]
    return df


def _cast_nullable_numeric_columns(out: pd.DataFrame, cols: Sequence[str]) -> None:
    """Cast numpy integer/float columns to object so element-wise pd.NA assignment never fails."""
    for col in cols:
        if col not in out.columns:
            continue
        dtype = out[col].dtype
        if isinstance(dtype, np.dtype) and (
            np.issubdtype(dtype, np.integer) or np.issubdtype(dtype, np.floating)
        ):
            out[col] = out[col].astype(object)


def _column_stratum_needs_suppression(
    eff_vals: Sequence[int],
    *,
    threshold: int,
    require_all_rows_min_one: bool,
    min_lb_count: int = 0,
) -> bool:
    """Return True when effective hidden cells leak a value in [1, threshold - 1] via slack."""
    n_eff = len(eff_vals)
    if n_eff == 0:
        return False
    if n_eff == 1:
        return True
    residual = sum(eff_vals)
    if residual == 0:
        return False
    if require_all_rows_min_one:
        lb_count = n_eff
    else:
        n_pos = sum(1 for v in eff_vals if v > 0)
        lb_count = max(n_pos, min_lb_count)
    return (residual - max(0, lb_count - 1)) < threshold


def _apply_row_pair_closure(
    out: pd.DataFrame,
    row_idx: int,
    paired_suppress_groups: Sequence[tuple[tuple[str, ...], tuple[str, ...]]],
    *,
    subcount_rate_map: Mapping[str, Sequence[str]] | None = None,
) -> bool:
    """Enforce paired within-row suppression groups and rate nulls until fixed point."""
    changed_any = False
    while True:
        step_changed = False
        for trigger_cols, companion_cols in paired_suppress_groups:
            present_triggers = [c for c in trigger_cols if c in out.columns]
            if not present_triggers:
                continue
            if any(pd.isna(out.at[row_idx, c]) for c in present_triggers):
                for c in (*present_triggers, *(c for c in companion_cols if c in out.columns)):
                    if pd.notna(out.at[row_idx, c]):
                        out.at[row_idx, c] = pd.NA
                        step_changed = True
                        changed_any = True
        if subcount_rate_map:
            for sub_col, rate_cols in subcount_rate_map.items():
                if sub_col in out.columns and pd.isna(out.at[row_idx, sub_col]):
                    for rc in rate_cols:
                        if rc in out.columns and pd.notna(out.at[row_idx, rc]):
                            out.at[row_idx, rc] = pd.NA
                            step_changed = True
                            changed_any = True
        if not step_changed:
            break
    return changed_any


def _make_rollover_row(
    template_row: Mapping[str, Any],
    *,
    collapse_label_cols: Mapping[str, str],
    suppress_value_cols: Sequence[str],
) -> dict[str, Any]:
    """Build one opaque ``ALL_SUPPRESSED`` rollover row from a stratum template row."""
    row = dict(template_row)
    for col, lbl in collapse_label_cols.items():
        row[col] = lbl
    for col in suppress_value_cols:
        if col in row:
            row[col] = pd.NA
    row["k_suppressed"] = True
    # Emit opaque token so primary/complementary/collapsed stay indistinguishable.
    row["suppression_kind"] = "k11_suppressed"
    return row


def _apply_rollover_replacements(
    out: pd.DataFrame,
    raw_counts: dict[str, list[int]],
    count_cols: Sequence[str],
    drop_indices: set[int],
    rollover_rows: list[dict[str, Any]],
    rollover_raw_counts: dict[str, list[int]],
) -> tuple[pd.DataFrame, dict[str, list[int]]]:
    """Replace dropped stratum rows with rollover rows while keeping raw_counts aligned."""
    if not drop_indices:
        return out.reset_index(drop=True), raw_counts
    keep_indices = [i for i in range(len(out)) if i not in drop_indices]
    kept_records = out.iloc[keep_indices].to_dict(orient="records")
    new_out = pd.DataFrame(kept_records + rollover_rows, columns=out.columns).reset_index(drop=True)
    new_out["k_suppressed"] = new_out["k_suppressed"].astype(pd.ArrowDtype(pa.bool_()))
    new_out["suppression_kind"] = new_out["suppression_kind"].astype(pd.ArrowDtype(pa.string()))
    new_raw_counts = {
        col: [raw_counts[col][i] for i in keep_indices] + rollover_raw_counts[col]
        for col in count_cols
    }
    return new_out, new_raw_counts


def suppress_nc_mail_race_k11(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Apply canonical NC county-by-race k>=11 2D suppression config.

    Arrival shares are of the returns that have a date, so they need `returned_with_dates`.

    The result is not ready to publish. It still has `returned_with_dates` and `arrived_post_eday`,
    which are for the engine and not for readers. Callers must first keep only the columns of the
    published schema, as `build_county_race_k11_dataframe` does.
    """
    df = _with_implied_counts(raw_df)
    pk_cols = ["Year", "county_fips_2022", "mail_channel", "race", "ethnicity"]
    if not df.empty and all(c in df.columns for c in pk_cols):
        pk_norm = pd.DataFrame(
            {
                c: (
                    df[c].map(lambda v: v.strip().casefold() if isinstance(v, str) else v)
                    if df[c].dtype == object or pd.api.types.is_string_dtype(df[c])
                    else df[c]
                )
                for c in pk_cols
            }
        )
        if pk_norm.duplicated().any():
            raise ValueError(
                "Duplicate (Year, county_fips_2022, mail_channel, race, ethnicity) rows rejected; "
                "suppress_nc_mail_race_k11 only accepts one finalized snapshot per election year."
            )
    out = apply_k11_primary_and_complementary_suppression(
        df,
        stratum_cols=("Year", "county_fips_2022", "mail_channel"),
        primary_count_col="ballots_sent",
        secondary_count_col="ballots_returned",
        suppress_value_cols=NC_RACE_K11_SUPPRESS_VALUE_COLS,
        subcount_rate_pairs=NC_RACE_K11_SUBCOUNT_RATE_PAIRS,
        paired_suppress_groups=NC_RACE_K11_PAIRED_SUPPRESS_GROUPS,
        stratum_complementary_cols=NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS,
        col_parent_bounds=NC_RACE_K11_COL_PARENT_BOUNDS,
        collapse_label_cols={"race": "ALL_SUPPRESSED", "ethnicity": "ALL_SUPPRESSED"},
        threshold=K_SUPPRESSION_THRESHOLD,
    )
    return out.drop(columns=df.columns.difference(raw_df.columns))


def apply_k11_primary_and_complementary_suppression(
    df: pd.DataFrame,
    *,
    stratum_cols: Sequence[str],
    primary_count_col: str,
    secondary_count_col: str | None = None,
    suppress_value_cols: Sequence[str],
    subcount_rate_pairs: Sequence[tuple[str, str | None]] = (),
    paired_suppress_groups: Sequence[tuple[tuple[str, ...], tuple[str, ...]]] = (),
    stratum_complementary_cols: Sequence[str] = (),
    col_parent_bounds: Mapping[str, str] | None = None,
    collapse_label_cols: Mapping[str, str] | None = None,
    threshold: int = K_SUPPRESSION_THRESHOLD,
) -> pd.DataFrame:
    """Apply strict k>=11 primary, 2D complementary, rollover-collapse, and slack suppression.

    1. Validate threshold >= 11 before checking emptiness, validate required columns, and snapshot
       raw integer counts, none negative or above its parent, prior to any pd.NA masking.
    2. Primary suppression: marks rows where the primary count, the secondary count, or what the
       secondary leaves of the primary (ballots never returned) is in ``[1, threshold - 1]``.
    3. Complementary row suppression (unconditional): loops per stratum until those three hidden
       totals satisfy the slack predicate or no positive candidate remains.
    4. Rollover collapse (when ``collapse_label_cols`` is set): collapses entire strata that still
       fail the slack predicate on a row-level total into one opaque ``ALL_SUPPRESSED`` row.
    5. 2D cell-level suppression and iterative residual-slack closure: masks sub-counts that are,
       or leave of their parent, ``[1, threshold - 1]``, and paired rates, enforces
       ``paired_suppress_groups``, promotes rows to ``k_suppressed=True`` whenever a row-level
       column or zero parent is hidden, and runs a post-Step-4c rollover safety net for any fully
       row-suppressed leaky multi-row stratum.
    """
    threshold = validate_k_threshold(threshold)

    row_level_cols: set[str] = {primary_count_col}
    if secondary_count_col is not None:
        row_level_cols.add(secondary_count_col)
    missing_row_suppress = sorted(row_level_cols - set(suppress_value_cols))
    if missing_row_suppress:
        raise ValueError(
            f"suppress_value_cols must include row-level count columns: {missing_row_suppress}"
        )

    if df.empty:
        out = df.copy()
        out["k_suppressed"] = pd.Series([], dtype=pd.ArrowDtype(pa.bool_()))
        out["suppression_kind"] = pd.Series([], dtype=pd.ArrowDtype(pa.string()))
        out.attrs["collapsed_strata"] = 0
        return out

    required_cols: list[str] = [*stratum_cols, primary_count_col]
    if secondary_count_col is not None:
        required_cols.append(secondary_count_col)
    if collapse_label_cols:
        required_cols.extend(collapse_label_cols.keys())
    required_cols.extend(sub for sub, rate in subcount_rate_pairs if rate in df.columns)
    missing_cols = [c for c in dict.fromkeys(required_cols) if c not in df.columns]
    if missing_cols:
        raise ValueError(f"Missing required suppression columns: {missing_cols}")

    out = df.copy().reset_index(drop=True)
    active_comp_cols = [c for c in stratum_complementary_cols if c in out.columns]
    present_sub_cols = [sub for sub, _ in subcount_rate_pairs if sub in out.columns]
    parent_map = dict(col_parent_bounds or {})
    if secondary_count_col is not None:
        parent_map.setdefault(secondary_count_col, primary_count_col)

    def _parent_chain(col: str) -> list[str]:
        chain: list[str] = []
        seen: set[str] = {col}
        cur = parent_map.get(col)
        while cur and cur not in seen:
            seen.add(cur)
            if cur in out.columns:
                chain.append(cur)
            cur = parent_map.get(cur)
        return chain

    count_cols = list(
        dict.fromkeys(
            [
                primary_count_col,
                *([secondary_count_col] if secondary_count_col is not None else []),
                *active_comp_cols,
                *present_sub_cols,
                *(p for col in (*active_comp_cols, *present_sub_cols) for p in _parent_chain(col)),
            ]
        )
    )
    raw_counts = _capture_raw_counts(out, count_cols)
    parents = {col: _parent_chain(col) for col in count_cols}

    def _count(col: str, row_idx: int) -> int:
        return raw_counts[col][row_idx]

    def _rest(col: str, row_idx: int) -> int:
        """What `col` leaves of its parent, such as the ballots sent that never came back."""
        return raw_counts[parents[col][0]][row_idx] - raw_counts[col][row_idx]

    for col in (col for col in count_cols if parents[col]):
        for row_idx in range(len(out)):
            if _rest(col, row_idx) < 0:
                raise ValueError(f"{col!r} exceeds its parent {parents[col][0]!r} at row {row_idx}")

    # A row gives away how many ballots were sent, how many came back, and how many did not.
    row_measures = [(_count, primary_count_col)]
    if secondary_count_col is not None:
        row_measures += [(_count, secondary_count_col), (_rest, secondary_count_col)]
    internal_kinds = [
        "primary" if any(0 < size(col, i) < threshold for size, col in row_measures) else "none"
        for i in range(len(out))
    ]

    def _leaky_row_measure(sup_idxs: Sequence[int]) -> tuple[Callable[[str, int], int], str] | None:
        """The first row-level measure whose hidden total would still give a small cell away."""
        for size, col in row_measures:
            if _column_stratum_needs_suppression(
                [size(col, i) for i in sup_idxs],
                threshold=threshold,
                require_all_rows_min_one=(size is _count and col == primary_count_col),
            ):
                return size, col
        return None

    def _next_row_candidate(
        idx_list: Sequence[int], size: Callable[[str, int], int], col: str
    ) -> int | None:
        """The published row that adds least to the leaky measure, or else the smallest row."""
        for size_of, name in ((size, col), (_count, primary_count_col)):
            cands = [
                (size_of(name, i), raw_counts[primary_count_col][i], i)
                for i in idx_list
                if internal_kinds[i] == "none" and size_of(name, i) > 0
            ]
            if cands:
                return min(cands)[2]
        return None

    grouped = out.groupby(list(stratum_cols), sort=False, dropna=False).indices

    # Step 2 + Step 2b: unconditional row-level complementary suppression for primary & secondary.
    for idxs in grouped.values():
        idx_list = list(idxs)
        while leaky := _leaky_row_measure([i for i in idx_list if internal_kinds[i] != "none"]):
            chosen = _next_row_candidate(idx_list, *leaky)
            if chosen is None:
                break
            internal_kinds[chosen] = "complementary"

    # Step 3: rollover-collapse tiny suppressed strata that still fail the slack predicate.
    drop_indices: set[int] = set()
    rollover_rows: list[dict[str, Any]] = []
    rollover_raw_counts: dict[str, list[int]] = {col: [] for col in count_cols}
    if collapse_label_cols:
        for idxs in grouped.values():
            idx_list = list(idxs)
            sup_idxs = [i for i in idx_list if internal_kinds[i] != "none"]
            if not sup_idxs:
                continue
            if _leaky_row_measure(sup_idxs):
                rollover_rows.append(
                    _make_rollover_row(
                        out.loc[sup_idxs[0]].to_dict(),
                        collapse_label_cols=collapse_label_cols,
                        suppress_value_cols=suppress_value_cols,
                    )
                )
                for col in count_cols:
                    rollover_raw_counts[col].append(sum(raw_counts[col][i] for i in idx_list))
                # Collapse the entire stratum so zero-sent/zero-returned siblings cannot expose
                # the hidden sum against county aggregates.
                drop_indices.update(idx_list)

    n_collapsed = len(rollover_rows)
    suppressed_mask = pd.Series([k != "none" for k in internal_kinds], index=out.index)

    nullable_cols: list[str] = [*suppress_value_cols, *active_comp_cols]
    for sub_col, rate_col in subcount_rate_pairs:
        nullable_cols.append(sub_col)
        if rate_col:
            nullable_cols.append(rate_col)
    for trigger_cols, companion_cols in paired_suppress_groups:
        nullable_cols.extend(trigger_cols)
        nullable_cols.extend(companion_cols)
    nullable_cols_unique = list(dict.fromkeys(nullable_cols))
    _cast_nullable_numeric_columns(out, nullable_cols_unique)

    for col in suppress_value_cols:
        if col in out.columns:
            out.loc[suppressed_mask, col] = pd.NA

    # Step 4a: suppress each small sub-count, each that leaves a small rest of its parent (such as
    # 3 uncured of 96 accepted), and their paired rates.
    for sub_col, rate_col in subcount_rate_pairs:
        if sub_col not in out.columns:
            continue
        sizes = [_count, _rest] if parents[sub_col] else [_count]
        small_sub = ~suppressed_mask & np.array(
            [any(0 < size(sub_col, i) < threshold for size in sizes) for i in range(len(out))]
        )
        if small_sub.any():
            out.loc[small_sub, sub_col] = pd.NA
            if rate_col and rate_col in out.columns:
                out.loc[small_sub, rate_col] = pd.NA

    out["k_suppressed"] = suppressed_mask.astype(pd.ArrowDtype(pa.bool_()))
    out["suppression_kind"] = pd.Series(
        ["k11_suppressed" if k != "none" else "none" for k in internal_kinds],
        index=out.index,
        dtype=pd.ArrowDtype(pa.string()),
    )

    out, raw_counts = _apply_rollover_replacements(
        out, raw_counts, count_cols, drop_indices, rollover_rows, rollover_raw_counts
    )
    _cast_nullable_numeric_columns(out, nullable_cols_unique)

    subcount_rate_map: dict[str, list[str]] = defaultdict(list)
    for sub_col, rate_col in subcount_rate_pairs:
        if rate_col and rate_col in out.columns:
            subcount_rate_map[sub_col].append(rate_col)

    def _promote_row(row_idx: int) -> bool:
        did_change = False
        if not bool(out.at[row_idx, "k_suppressed"]):
            out.at[row_idx, "k_suppressed"] = True
            did_change = True
        if out.at[row_idx, "suppression_kind"] != "k11_suppressed":
            out.at[row_idx, "suppression_kind"] = "k11_suppressed"
            did_change = True
        for col in dict.fromkeys((*suppress_value_cols, *row_level_cols)):
            if col in out.columns and pd.notna(out.at[row_idx, col]):
                out.at[row_idx, col] = pd.NA
                did_change = True
        return did_change

    def _null_cell_and_rates(row_idx: int, col: str) -> bool:
        if col in row_level_cols:
            return _promote_row(row_idx)
        did_change = False
        if col in out.columns and pd.notna(out.at[row_idx, col]):
            out.at[row_idx, col] = pd.NA
            did_change = True
        for rate_col in subcount_rate_map.get(col, ()):
            if pd.notna(out.at[row_idx, rate_col]):
                out.at[row_idx, rate_col] = pd.NA
                did_change = True
        return did_change

    # Step 4b: enforce 2D within-row pairing and paired rates on published rows.
    for row_idx in range(len(out)):
        if not bool(out.at[row_idx, "k_suppressed"]):
            _apply_row_pair_closure(
                out,
                row_idx,
                paired_suppress_groups,
                subcount_rate_map=subcount_rate_map,
            )

    def _shows_zero_parent(row_idx: int, col: str) -> bool:
        return any(
            raw_counts[p][row_idx] == 0 and pd.notna(out.at[row_idx, p]) for p in parents[col]
        )

    def _known_zeros(idx_list: Sequence[int], col: str) -> set[int]:
        """Rows where a parent is 0: shown, or left over once the county row is less all shown."""
        zeros: set[int] = set()
        for p in parents[col]:
            hidden = {i for i in idx_list if pd.isna(out.at[i, p])}
            secret = hidden if any(raw_counts[p][i] for i in hidden) else set()
            zeros.update(i for i in idx_list if raw_counts[p][i] == 0 and i not in secret)
        return zeros

    # Step 4c: iterative 2D within-stratum complementary + residual-slack closure.
    loop_comp_cols = (
        list(
            dict.fromkeys(
                [
                    primary_count_col,
                    *([secondary_count_col] if secondary_count_col is not None else []),
                    *active_comp_cols,
                ]
            )
        )
        if active_comp_cols
        else []
    )
    sole_check_cols = list(dict.fromkeys([*loop_comp_cols, *present_sub_cols]))
    if loop_comp_cols or (collapse_label_cols and sole_check_cols):
        post_grouped = out.groupby(list(stratum_cols), sort=False, dropna=False).indices
        while True:
            changed = False
            for idxs in post_grouped.values():
                idx_list = list(idxs)
                if len(idx_list) == 1:
                    sole_idx = idx_list[0]
                    if (
                        collapse_label_cols
                        and sole_check_cols
                        and not bool(out.at[sole_idx, "k_suppressed"])
                        and any(pd.isna(out.at[sole_idx, c]) for c in sole_check_cols)
                    ):
                        for col, lbl in collapse_label_cols.items():
                            out.at[sole_idx, col] = lbl
                        _promote_row(sole_idx)
                        n_collapsed += 1
                        changed = True
                    continue
                if not loop_comp_cols:
                    continue
                for col in loop_comp_cols:
                    shown = [i for i in idx_list if pd.notna(out.at[i, col])]
                    if len(shown) == len(idx_list):
                        continue
                    known = {*shown, *_known_zeros(idx_list, col)}
                    eff_null_idxs = [i for i in idx_list if i not in known]
                    if not eff_null_idxs or len(eff_null_idxs) == len(idx_list):
                        continue
                    n_cell_only = sum(
                        1 for i in eff_null_idxs if not bool(out.at[i, "k_suppressed"])
                    )
                    if _column_stratum_needs_suppression(
                        [_count(col, i) for i in eff_null_idxs],
                        threshold=threshold,
                        require_all_rows_min_one=(col == primary_count_col),
                        min_lb_count=n_cell_only,
                    ):
                        size = _count
                    elif parents[col] and _column_stratum_needs_suppression(
                        [_rest(col, i) for i in eff_null_idxs],
                        threshold=threshold,
                        require_all_rows_min_one=False,
                    ):
                        size = _rest
                    else:
                        continue
                    # Hide the smallest shown cell that adds to the total, then a shown 0, then the
                    # 0 parent of a hidden cell. Failing all, each sibling is a known 0, so hide the
                    # parent that sets this row apart from them.
                    sent = raw_counts[primary_count_col]
                    chosen_idx = min(
                        [(size(col, i), sent[i], i) for i in shown if size(col, i) > 0]
                        or [(_shows_zero_parent(i, col), sent[i], i) for i in shown]
                        or [(0, sent[i], i) for i in idx_list if _shows_zero_parent(i, col)]
                        or [(0, sent[i], i) for i in eff_null_idxs]
                    )[2]
                    mutated = _null_cell_and_rates(chosen_idx, col)
                    for p in parents[col]:
                        if pd.isna(out.at[chosen_idx, p]):
                            continue
                        if chosen_idx in eff_null_idxs:
                            mutated = _null_cell_and_rates(chosen_idx, p)
                            break
                        if raw_counts[p][chosen_idx] == 0:
                            mutated = _null_cell_and_rates(chosen_idx, p) or mutated
                    if not bool(out.at[chosen_idx, "k_suppressed"]):
                        if _apply_row_pair_closure(
                            out,
                            chosen_idx,
                            paired_suppress_groups,
                            subcount_rate_map=subcount_rate_map,
                        ):
                            mutated = True
                    if mutated:
                        changed = True
            if not changed:
                break

        # Step 4d: post-Step-4c rollover safety net for fully row-suppressed leaky multi-row strata.
        if loop_comp_cols and collapse_label_cols:
            post_drop: set[int] = set()
            post_rollover_rows: list[dict[str, Any]] = []
            post_rollover_raw: dict[str, list[int]] = {col: [] for col in count_cols}
            for idxs in post_grouped.values():
                idx_list = list(idxs)
                if len(idx_list) <= 1:
                    continue
                if not all(bool(out.at[i, "k_suppressed"]) for i in idx_list):
                    continue
                if _leaky_row_measure(idx_list):
                    post_rollover_rows.append(
                        _make_rollover_row(
                            out.loc[idx_list[0]].to_dict(),
                            collapse_label_cols=collapse_label_cols,
                            suppress_value_cols=suppress_value_cols,
                        )
                    )
                    for col in count_cols:
                        post_rollover_raw[col].append(sum(raw_counts[col][i] for i in idx_list))
                    post_drop.update(idx_list)
            if post_drop:
                n_collapsed += len(post_rollover_rows)
                out, raw_counts = _apply_rollover_replacements(
                    out, raw_counts, count_cols, post_drop, post_rollover_rows, post_rollover_raw
                )

    out.attrs["collapsed_strata"] = n_collapsed
    return out
