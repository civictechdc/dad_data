"""Shared base-count, margin-slack, and suppression-flag checks for k11_strata. PyArrow only."""

from __future__ import annotations

from collections import defaultdict
import math
import re
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

_TOTAL_LABELS = frozenset({"all", "total", "overall"})
_SLICE_KEYS = (
    "year",
    "election_year",
    "state_abbr",
    "state",
    "geo_level",
    "geo_id",
    "geoid",
    "geo",
    "geo_code",
    "county",
    "county_fips_2022",
    "county_fips_2020",
    "county_fips",
    "fips",
    "election_id",
    "election_type",
    "election_date",
    "election_label",
    "trust_lane",
    "record_stage",
    "snapshot_t0_date",
    "snapshot_t1_date",
    "snapshot_date",
    "snapshot_key",
    "eric_status",
    "cohort_group",
    "cohort_view",
    "status_transition",
    "mail_channel",
    "return_channel_scope",
    "outcome_metric",
    "estimator_method",
    "metric",
    "metric_kind",
    "stratification_dim",
    "stratum",
    "stratum_id",
)
_PARENT_TOTAL_RE = re.compile(
    r"^(?:(?:county|state|geo|district|jurisdiction)_(?:[a-z0-9]+_)?total(?:_[a-z0-9]+)?|"
    r"parent_total|stage_total|total_ballots|total_voters|total_records)$"
)
_EXCLUDED_PARENT_RE = re.compile(
    r"(?:^|_)(?:counties|states|districts|jurisdictions|files|rows|keys|pages|rounds|batches|"
    r"n|num|count|cnt)(?:$|_)"
)
_COUNT_COL_RE = re.compile(
    r"(?:^|_)(?:count|ballots|records|voters|cast|sent|returned|accepted|rejected|removed|n)$"
)
_NON_COUNT_TOKEN_RE = re.compile(
    r"(?:^|_)(?:year|fips|id|code|rate|share|pct|percent|ratio|prop|frac|ci\d*|se|moe|mae|rmse|"
    r"total|tot|n_counties|n_split|n_unsplit|n_contests|key_count|r2_key)$"
)
_PANEL_COUNT_COLS = frozenset(
    {
        "panel_ballot_records",
        "panel_removal_records",
        "ballot_records",
        "distinct_voters",
        "record_count",
        "ballots_cast",
    }
)


def _finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _is_numeric_type(dtype: pa.DataType) -> bool:
    return pa.types.is_integer(dtype) or pa.types.is_floating(dtype) or pa.types.is_decimal(dtype)


def _is_present_value(val: Any) -> bool:
    if val is None:
        return False
    if isinstance(val, float) and math.isnan(val):
        return False
    return True


def _needs_margin_slack(residual: float, n_hidden: int, k_min: int) -> bool:
    if residual <= 1e-9:
        return False
    if residual < float(k_min) - 1e-9:
        return True
    if n_hidden >= 2 and (residual - float(n_hidden - 1)) <= float(k_min) + 1e-9:
        return True
    return False


def _row_labels(data: dict[str, list[Any]], labels: list[str], i: int) -> tuple[str, ...]:
    return tuple(str(data[name][i] or "").strip().casefold() for name in labels)


def _is_rollover(lbls: tuple[str, ...]) -> bool:
    return bool(lbls) and all(lbl == "all_suppressed" for lbl in lbls)


def _margin_violation(rem: float, n_sup: int, pub_sum: float, k_min: int) -> bool:
    return (
        rem < -1e-9
        or (n_sup == 1 and rem >= -1e-9)
        or (n_sup == 0 and rem > 1e-9)
        or (abs(rem) <= 1e-9 and n_sup >= 1 and pub_sum > 0.0)
        or (n_sup >= 2 and _needs_margin_slack(rem, n_sup, k_min))
    )


def _check_grouped_base_counts(
    table: pa.Table,
    *,
    labels: list[str],
    flags: list[str],
    keys: list[str],
    bases: list[str],
    k_min: int,
) -> tuple[bool, str, dict[str, int]]:
    """Enforce direct k>=k_min, suppressed-null, and non-null total checks on grouped bases."""
    if not bases or not flags or table.num_rows == 0:
        return True, "", {}
    dim_col = next((k for k in keys if k.casefold() == "stratification_dim"), None)
    needed = list(dict.fromkeys([*flags, *bases, *labels, *([dim_col] if dim_col else [])]))
    data = table.select(needed).to_pydict()
    sup_non_null = small_cnt = null_overall = neg_cnt = 0
    for i in range(table.num_rows):
        sup = any(bool(data[fc][i]) for fc in flags)
        is_total_row = (
            dim_col is not None and str(data[dim_col][i] or "").strip().casefold() == "overall"
        ) or any(lbl in _TOTAL_LABELS for lbl in _row_labels(data, labels, i))
        for bcol in bases:
            raw_val = data[bcol][i]
            if sup:
                if _is_present_value(raw_val):
                    sup_non_null += 1
                continue
            val = _finite_float(raw_val)
            if raw_val is None or val is None:
                if is_total_row:
                    null_overall += 1
            elif val < -1e-9:
                neg_cnt += 1
            elif 0.0 < val < float(k_min) - 1e-9:
                small_cnt += 1
    if sup_non_null:
        return False, "suppressed_non_null_base_count", {"suppressed_non_null_cells": sup_non_null}
    if null_overall:
        return False, "k11_unverifiable_strata", {"null_overall_base_rows": null_overall}
    if neg_cnt:
        return False, "k11_unverifiable_strata", {"negative_base_rows": neg_cnt}
    if small_cnt:
        return False, "grouped_small_count_below_k11", {"small_count_rows": small_cnt}
    return True, "", {}


def _check_overall_dim_margin_slack(
    table: pa.Table,
    *,
    keys: list[str],
    flags: list[str],
    bases: list[str],
    k_min: int,
    labels: list[str],
) -> tuple[bool, str, dict[str, int]]:
    """Block exact-pin / small-residual subtraction across every base column against totals."""
    if not bases or not flags or table.num_rows == 0:
        return True, "", {}
    dim_col = next((k for k in keys if k.casefold() == "stratification_dim"), None)
    if dim_col is not None:
        margin_keys = [k for k in keys if k != dim_col]
        cols = list(dict.fromkeys([*margin_keys, dim_col, *bases, *flags, *labels]))
        data = table.select(cols).to_pydict()
        unsafe = 0
        for base_col in bases:
            overall_vals: dict[tuple[Any, ...], float] = {}
            dim_slices: dict[tuple[tuple[Any, ...], str], list[tuple[bool, float | None, bool]]] = (
                defaultdict(list)
            )
            for i in range(table.num_rows):
                mk = tuple(data[k][i] for k in margin_keys)
                dim = str(data[dim_col][i] or "").strip().casefold()
                sup = any(bool(data[fc][i]) for fc in flags)
                val = _finite_float(data[base_col][i])
                if dim == "overall":
                    if not sup and val is not None:
                        if mk in overall_vals and abs(overall_vals[mk] - val) > 1e-9:
                            return False, "k11_unverifiable_strata", {}
                        overall_vals[mk] = val
                elif dim:
                    is_ro = _is_rollover(_row_labels(data, labels, i))
                    dim_slices[(mk, dim)].append((sup, val, is_ro))
            for (mk, _), rows in dim_slices.items():
                if mk not in overall_vals:
                    continue
                if rows and all(sup and is_ro for sup, _, is_ro in rows):
                    continue
                ov_val = overall_vals[mk]
                n_sup = sum(sup for sup, _, _ in rows)
                pub_sum = sum(v for sup, v, _ in rows if not sup and v is not None)
                if _margin_violation(ov_val - pub_sum, n_sup, pub_sum, k_min):
                    unsafe += 1
        if unsafe:
            return False, "exact_pin_margin_slack_disclosure", {"unsafe_margin_slices": unsafe}
        return True, "", {}

    if not labels:
        return True, "", {}
    cols = list(dict.fromkeys([*keys, *bases, *flags, *labels]))
    data = table.select(cols).to_pydict()
    strata: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in range(table.num_rows):
        strata[tuple(data[k][i] for k in keys)].append(i)
    unsafe = 0
    for base_col in bases:
        for idxs in strata.values():
            ov_val: float | None = None
            detail_rows: list[tuple[bool, float | None, bool]] = []
            for i in idxs:
                lbls = _row_labels(data, labels, i)
                sup = any(bool(data[fc][i]) for fc in flags)
                val = _finite_float(data[base_col][i])
                if any(lbl in _TOTAL_LABELS for lbl in lbls):
                    if not sup and val is not None:
                        if ov_val is not None and abs(ov_val - val) > 1e-9:
                            return False, "k11_unverifiable_strata", {}
                        ov_val = val
                else:
                    detail_rows.append((sup, val, _is_rollover(lbls)))
            if ov_val is None or not detail_rows:
                continue
            if all(sup and is_ro for sup, _, is_ro in detail_rows):
                continue
            n_sup = sum(sup for sup, _, _ in detail_rows)
            pub_sum = sum(v for sup, v, _ in detail_rows if not sup and v is not None)
            if _margin_violation(ov_val - pub_sum, n_sup, pub_sum, k_min):
                unsafe += 1
    if unsafe:
        return False, "exact_pin_margin_slack_disclosure", {"unsafe_margin_slices": unsafe}
    return True, "", {}


def _check_county_t0_total_margin_slack(
    table: pa.Table,
    *,
    keys: list[str],
    flags: list[str],
    bases: list[str],
    k_min: int,
) -> tuple[bool, str, dict[str, int]]:
    """Block cross-transition exact-pin or small-residual leaks against ``county_t0_total``."""
    by_name = {name.casefold(): name for name in table.column_names}
    t0_col = by_name.get("county_t0_total")
    dim_col = next((k for k in keys if k.casefold() == "stratification_dim"), None)
    if t0_col is None or dim_col is None or not bases or not flags or table.num_rows == 0:
        return True, "", {}
    slice_keys = [k for k in keys if k != dim_col and k.casefold() != "status_transition"]
    if not slice_keys:
        return False, "k11_unverifiable_strata", {}
    target_bases = (
        [by_name["voter_count"]]
        if "voter_count" in by_name and by_name["voter_count"] in bases
        else bases
    )
    cols = list(dict.fromkeys([*slice_keys, dim_col, t0_col, *target_bases, *flags]))
    data = table.select(cols).to_pydict()
    slice_t0: dict[tuple[Any, ...], float] = {}
    overall_rows: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in range(table.num_rows):
        sk = tuple(data[k][i] for k in slice_keys)
        t0_val = _finite_float(data[t0_col][i])
        if t0_val is None or t0_val < -1e-9:
            return False, "k11_unverifiable_strata", {"invalid_county_t0_total_rows": 1}
        if sk in slice_t0 and abs(slice_t0[sk] - t0_val) > 1e-9:
            return False, "k11_unverifiable_strata", {"conflicting_county_t0_total_slices": 1}
        slice_t0[sk] = t0_val
        if str(data[dim_col][i] or "").strip().casefold() == "overall":
            overall_rows[sk].append(i)
    unsafe = 0
    for base_col in target_bases:
        for sk, idxs in overall_rows.items():
            t0_val = slice_t0[sk]
            n_sup = 0
            pub_sum = 0.0
            for i in idxs:
                if any(bool(data[fc][i]) for fc in flags):
                    n_sup += 1
                    continue
                val = _finite_float(data[base_col][i])
                if val is not None:
                    pub_sum += val
            rem = t0_val - pub_sum
            if (
                rem < -1e-9
                or (abs(rem) <= 1e-9 and n_sup >= 1 and pub_sum > 0.0)
                or (n_sup == 1 and rem > 1e-9)
                or (0.0 < rem < float(k_min) - 1e-9)
                or (n_sup >= 2 and rem > 1e-9 and (rem - float(n_sup - 1)) <= float(k_min) + 1e-9)
            ):
                unsafe += 1
    if unsafe:
        return False, "county_t0_total_margin_disclosure", {"unsafe_county_t0_slices": unsafe}
    return True, "", {}


def check_flagged_suppression_margins(
    pf: pq.ParquetFile,
    *,
    flag_cols: tuple[str, ...],
    k_min: int = 11,
) -> tuple[bool, str, dict[str, int]]:
    """Check non-``_k11`` suppression-flagged tables for flags, counts, and parent totals."""
    schema = pf.schema_arrow
    by_name = {name.casefold(): name for name in schema.names}
    flags = [by_name[f.casefold()] for f in flag_cols if f.casefold() in by_name]
    if not flags:
        return False, "k11_unverifiable_strata", {}
    for fc in flags:
        if not pa.types.is_boolean(schema.field(fc).type):
            return False, "k11_unverifiable_strata", {}
    if pf.metadata.num_rows == 0:
        return True, "", {}
    dim_col = by_name.get("stratification_dim")
    parent_cols = [
        f.name
        for f in schema
        if _is_numeric_type(f.type)
        and f.name.casefold() not in {fc.casefold() for fc in flags}
        and not (f.name.casefold() == "county_t0_total" and dim_col is not None)
        and _PARENT_TOTAL_RE.fullmatch(f.name.casefold())
        and not _EXCLUDED_PARENT_RE.search(f.name.casefold())
    ]
    panel_cols = [by_name[c] for c in sorted(_PANEL_COUNT_COLS) if c in by_name]
    if parent_cols:
        count_cols = list(
            dict.fromkeys(
                [
                    *panel_cols,
                    *(
                        f.name
                        for f in schema
                        if _is_numeric_type(f.type)
                        and f.name not in parent_cols
                        and f.name not in flags
                        and _COUNT_COL_RE.search(f.name.casefold())
                        and not _NON_COUNT_TOKEN_RE.search(f.name.casefold())
                    ),
                ]
            )
        )
    else:
        count_cols = panel_cols
    if not parent_cols and not count_cols:
        # Validate no null suppression flags on non-grouped summary/mart tables.
        flag_tbl = pf.read(columns=flags)
        if any(flag_tbl[fc].null_count for fc in flags):
            return False, "k11_unverifiable_strata", {}
        return True, "", {}
    slice_keys = [by_name[k] for k in _SLICE_KEYS if k in by_name]
    if parent_cols and not slice_keys:
        return False, "k11_unverifiable_strata", {}
    cols = list(dict.fromkeys([*flags, *parent_cols, *count_cols, *slice_keys]))
    table = pf.read(columns=cols)
    if any(table[fc].null_count for fc in flags):
        return False, "k11_unverifiable_strata", {}
    data = table.to_pydict()
    sup_arr = [any(bool(data[fc][i]) for fc in flags) for i in range(table.num_rows)]
    sup_non_null = small_cnt = neg_cnt = 0
    for i in range(table.num_rows):
        for cc in count_cols:
            raw_val = data[cc][i]
            if sup_arr[i]:
                if _is_present_value(raw_val):
                    sup_non_null += 1
                continue
            val = _finite_float(raw_val)
            if val is None:
                continue
            if val < -1e-9:
                neg_cnt += 1
            elif 0.0 < val < float(k_min) - 1e-9:
                small_cnt += 1
    if sup_non_null:
        return False, "suppressed_non_null_base_count", {"suppressed_non_null_cells": sup_non_null}
    if neg_cnt:
        return False, "k11_unverifiable_strata", {"negative_base_rows": neg_cnt}
    if small_cnt:
        return False, "grouped_small_count_below_k11", {"small_count_rows": small_cnt}
    if not parent_cols or not count_cols:
        return True, "", {}
    strata: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in range(table.num_rows):
        strata[tuple(data[k][i] for k in slice_keys)].append(i)
    unsafe = 0
    for pcol in parent_cols:
        for idxs in strata.values():
            p_vals: list[float] = []
            for i in idxs:
                raw_p = data[pcol][i]
                if raw_p is None:
                    continue
                pval = _finite_float(raw_p)
                if pval is None or pval < -1e-9:
                    return False, "k11_unverifiable_strata", {}
                p_vals.append(pval)
            if not p_vals:
                continue
            tot = p_vals[0]
            if any(abs(v - tot) > 1e-9 for v in p_vals[1:]):
                return False, "k11_unverifiable_strata", {}
            n_sup = sum(sup_arr[i] for i in idxs)
            for cc in count_cols:
                pub_sum = sum(
                    v
                    for i in idxs
                    if not sup_arr[i] and (v := _finite_float(data[cc][i])) is not None
                )
                if _margin_violation(tot - pub_sum, n_sup, pub_sum, k_min):
                    unsafe += 1
    if unsafe:
        return False, "exact_pin_margin_slack_disclosure", {"unsafe_margin_slices": unsafe}
    return True, "", {}
