"""Shared topic-metric primitives for native DDK state-ratio and notice-reason functions.

Pure stdlib + numpy/pandas utilities with zero eavs, loguru, network, R2, or PII side effects.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from functions._eavs_core.coverage import (
    MIN_COVERAGE_SHARE,
    build_matched_state_rate,
    compute_matched_coverage,
)
from functions._eavs_core.io_helpers import col_nonneg, normalize_year_state_keys
from functions._eavs_core.sentinels import (
    filter_sentinel_ledger_by_years,
    sentinel_series_for_column,
)

LIST_MAINTENANCE_METHODOLOGY_NOTE = (
    "Neutral list-maintenance interpretation required: per Huber, Meredith, Morse & Steele "
    "(2021, Science Advances, doi:10.1126/sciadv.abe4498; >=4% false-positive mover rate on "
    "non-responding confirmation-notice recipients and 2x racial disparity) and Stewart "
    "(2018/2019), confirmation-notice and removal counts reflect statutory list-maintenance "
    "processes and mail-delivery/response friction and must NEVER be interpreted as a standalone "
    "'list cleanliness' score without confnotc_nochange, confnotc_update, regist_actv / "
    "regist_tot, and Policy Survey / ERIC context."
)
KEY_COLUMNS: frozenset[str] = frozenset(
    {"eavs_row_id", "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"}
)
_EXACT_INT_LIMIT: float = float(1 << 53)


@dataclass(frozen=True)
class RateSpec:
    """Declarative specification for one dual-coverage-gated matched state-year rate."""

    name: str
    numer: pd.Series
    denom: pd.Series
    w: pd.Series | None = None
    zd_kind: str | None = None
    vzd: pd.Series | None = None
    exempt: pd.Series | None = None
    sent: pd.Series | None = None
    denom_sent: pd.Series | None = None
    fb: pd.Series | None = None
    scale: float = 1.0
    min_year: int | None = None
    max_year: int | None = None
    exclude_numer_gt_denom: bool = False


def drop_empty_data_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Drop all-null data columns while keeping `KEY_COLUMNS` intact for guards and joins."""
    keep = [col for col in df.columns if col in KEY_COLUMNS or not df[col].isna().all()]
    return df.loc[:, keep]


def coerce_non_bool_numeric_year(series: pd.Series) -> pd.Series:
    """Coerce `Year` to numeric while turning booleans into `NaN` (never `1`/`0`)."""
    if pd.api.types.is_bool_dtype(series.dtype):
        return pd.Series(np.nan, index=series.index, dtype="float64")
    if series.dtype == object:
        cleaned = [np.nan if isinstance(val, (bool, np.bool_)) else val for val in series.tolist()]
        return pd.to_numeric(pd.Series(cleaned, index=series.index), errors="coerce")
    return pd.to_numeric(series, errors="coerce")


def _valid_int_year_mask(yr_num: pd.Series) -> pd.Series:
    yr_arr = yr_num.to_numpy(dtype="float64", na_value=np.nan)
    mask = np.isfinite(yr_arr) & (yr_arr == np.trunc(yr_arr)) & (np.abs(yr_arr) < _EXACT_INT_LIMIT)
    return pd.Series(mask, index=yr_num.index, dtype="bool")


def extract_valid_years(df: pd.DataFrame, *, min_year: int) -> list[int]:
    """Return sorted unique exact-integer `Year >= min_year`, rejecting bool/NaN/inf/fractions."""
    if df.empty or "Year" not in df.columns:
        return []
    yr_num = coerce_non_bool_numeric_year(df["Year"])
    valid_int = _valid_int_year_mask(yr_num)
    yr_arr = yr_num.to_numpy(dtype="float64", na_value=np.nan)
    return sorted(
        {int(year) for year in yr_arr[valid_int.to_numpy(dtype=bool)] if int(year) >= min_year}
    )


def normalize_year_column(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce valid exact-integer `Year` entries to nullable `Int64` and invalid entries to NA."""
    if "Year" not in df.columns or pd.api.types.is_integer_dtype(df["Year"].dtype):
        return df
    yr_num = coerce_non_bool_numeric_year(df["Year"])
    valid_int = _valid_int_year_mask(yr_num)
    return df.assign(Year=yr_num.where(valid_int, np.nan).astype("Int64"))


def group_cols_for(df: pd.DataFrame) -> list[str]:
    """Return canonical state-year grouping columns matching input column presence."""
    return (
        ["State_Full", "State_Abbr", "Year"]
        if "State_Full" in df.columns
        else ["State_Abbr", "Year"]
    )


def filter_years(ts: pd.DataFrame, years: Sequence[int] | None) -> pd.DataFrame:
    """Copy `ts` restricted to `years` when provided."""
    if ts.empty or years is None:
        return ts.copy()
    return ts[ts["Year"].isin(list(years))].copy()


def filter_ts_and_sentinels(
    ts: pd.DataFrame,
    sentinels: pd.DataFrame | None,
    years: Sequence[int] | None,
) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """Filter both timeseries and wide sentinel matrix to `years`."""
    sub = filter_years(ts, years)
    if years is None:
        return sub, sentinels
    return sub, filter_sentinel_ledger_by_years(sentinels, years)


def to_np_float(series: pd.Series) -> pd.Series:
    """Convert any Series to plain numpy-backed `float64` with `np.nan` for missing entries."""
    arr = pd.to_numeric(series, errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
    return pd.Series(arr, index=series.index, dtype="float64")


def any_rate_exceeds_one(df: pd.DataFrame, rate_cols: Sequence[str]) -> pd.Series:
    """Return a non-null boolean mask True where any listed unit-interval rate exceeds 1.0."""
    flagged = pd.Series(False, index=df.index, dtype="bool")
    for col in rate_cols:
        if col in df.columns:
            vals = to_np_float(df[col])
            flagged |= (vals > 1.0 + 1e-12).fillna(False).to_numpy(dtype=bool)
    return flagged


def partition_sum_exceeds_one(
    df: pd.DataFrame,
    cols: Sequence[str],
    *,
    tol: float = 1e-9,
) -> pd.Series:
    """Return True where the sum of non-null partition shares exceeds `1 + tol`."""
    present = [c for c in cols if c in df.columns]
    if not present:
        return pd.Series(False, index=df.index, dtype="bool")
    parts = pd.DataFrame({c: to_np_float(df[c]) for c in present}, index=df.index)
    has_any = parts.notna().any(axis=1)
    total = parts.fillna(0.0).sum(axis=1).where(has_any, np.nan)
    return pd.Series(
        (total > 1.0 + tol).fillna(False).to_numpy(dtype=bool),
        index=df.index,
        dtype="bool",
    )


def mask_cycle(
    series: pd.Series,
    years: pd.Series,
    *,
    min_year: int | None = None,
    max_year: int | None = None,
    exclude_years: Sequence[int] = (),
) -> pd.Series:
    """Enforce EAC -66 active-cycle windows even on 0-filled synthetic fixtures."""
    yr = pd.to_numeric(years, errors="coerce")
    active = pd.Series(yr.notna().to_numpy(dtype=bool), index=series.index, dtype="bool")
    if min_year is not None:
        active &= (yr >= min_year).fillna(False).to_numpy(dtype=bool)
    if max_year is not None:
        active &= (yr <= max_year).fillna(False).to_numpy(dtype=bool)
    if exclude_years:
        active &= (~yr.isin(list(exclude_years))).fillna(False).to_numpy(dtype=bool)
    return series.where(active, np.nan)


def col_nonneg_cycle(
    sub: pd.DataFrame,
    col: str,
    *,
    min_year: int | None = None,
    max_year: int | None = None,
    exclude_years: Sequence[int] = (),
) -> pd.Series:
    """Read non-negative float64 column masked outside its active EAC cycle window."""
    s = col_nonneg(sub, col).astype("float64")
    if min_year is not None or max_year is not None or exclude_years:
        return mask_cycle(
            s, sub["Year"], min_year=min_year, max_year=max_year, exclude_years=exclude_years
        )
    return s


def col_sentinel(
    sub: pd.DataFrame,
    col: str,
    sentinels: pd.DataFrame | None,
    *,
    min_year: int | None = None,
    max_year: int | None = None,
    exclude_years: Sequence[int] = (),
) -> pd.Series:
    """Look up plain float64 sentinel codes for `col`, respecting active-cycle guards."""
    sent = sentinel_series_for_column(sub, col, sub[col] if col in sub.columns else None, sentinels)
    if min_year is not None or max_year is not None or exclude_years:
        return mask_cycle(
            sent, sub["Year"], min_year=min_year, max_year=max_year, exclude_years=exclude_years
        )
    return sent


def propagate_parent_not_applicable(child: pd.Series, parent: pd.Series) -> pd.Series:
    """Map child valid-skip (-77) to -88 when parent is -88, Arrow-safe via fillna(False)."""
    c, p = to_np_float(child), to_np_float(parent)
    return c.mask(((c == -77.0) & (p == -88.0)).fillna(False).to_numpy(dtype=bool), -88.0)


def sum_by_group(
    sub: pd.DataFrame, group_cols: list[str], cols_map: Mapping[str, pd.Series]
) -> pd.DataFrame:
    """Aggregate mapped series by `group_cols` using `sum(min_count=1)`."""
    return (
        sub[group_cols]
        .assign(**cols_map)
        .groupby(group_cols, as_index=False)[list(cols_map.keys())]
        .sum(min_count=1)
    )


def index_by_year_state(
    df: pd.DataFrame,
    columns: Sequence[str],
    *,
    context: str,
) -> pd.DataFrame:
    """Project `columns` onto a canonical sorted unique `(Year, State_Abbr)` MultiIndex."""
    attrs = dict(df.attrs)
    if df.empty:
        empty_idx = pd.MultiIndex.from_arrays(
            [pd.Series([], dtype="int64"), pd.Series([], dtype="string")],
            names=["Year", "State_Abbr"],
        )
        out = pd.DataFrame(columns=list(columns), index=empty_idx)
        out.attrs.update(attrs)
        return out

    norm = normalize_year_state_keys(df, context=context, require_unique=True)
    norm["Year"] = norm["Year"].astype("int64")
    norm["State_Abbr"] = norm["State_Abbr"].astype("string")
    missing = [c for c in columns if c not in norm.columns]
    if missing:
        raise KeyError(f"{context} missing expected ratio column(s): {missing}")
    out = (
        norm.loc[:, ["Year", "State_Abbr", *columns]]
        .sort_values(["Year", "State_Abbr"], kind="mergesort")
        .set_index(["Year", "State_Abbr"])
    )
    out.attrs.update(attrs)
    return out


def apply_active_sibling_joint_subset(
    sub: pd.DataFrame,
    gcols: list[str],
    denom: pd.Series,
    items: Sequence[tuple[str, pd.Series, pd.Series]],
    *,
    base_vzd: pd.Series | None = None,
    exempt_rows: pd.Series | None = None,
    min_coverage_share: float = MIN_COVERAGE_SHARE,
    active_year_masks: Mapping[str, pd.Series] | None = None,
    exclude_numer_gt_denom: bool = False,
) -> dict[str, tuple[pd.Series, pd.Series, pd.Series | None]]:
    """Intersect mutually exclusive partition siblings ONLY across independently publishable items."""
    d_f = to_np_float(denom)
    ex = (
        exempt_rows.reindex(sub.index).fillna(False).astype("bool")
        if exempt_rows is not None
        else pd.Series(False, index=sub.index, dtype="bool")
    )
    active_masks: list[pd.Series] = []
    numers: list[pd.Series] = []
    sents: list[pd.Series] = []
    row_pubs: list[pd.Series] = []
    sats: list[pd.Series] = []

    for key, numer, sent in items:
        am = (
            active_year_masks[key].reindex(sub.index).fillna(False).astype("bool")
            if active_year_masks is not None and key in active_year_masks
            else pd.Series(True, index=sub.index, dtype="bool")
        )
        n_eff = to_np_float(numer).where(am, np.nan)
        d_eff = d_f.where(am, np.nan)
        s_eff = to_np_float(sent).where(am, np.nan)
        ex_eff = (ex & am).astype("bool")
        sent_excl = (n_eff.isna() & s_eff.isin([-88.0, -99.0]).fillna(False) & ~ex_eff).astype(
            "bool"
        )
        vzd_i = (
            (base_vzd & ~(n_eff > 0).fillna(False) & ~sent_excl & am)
            if base_vzd is not None
            else None
        )
        mc = compute_matched_coverage(
            sub,
            n_eff,
            d_eff,
            group_cols=gcols,
            verified_zero_denom=vzd_i,
            exempt_rows=ex_eff,
            numer_sentinel=s_eff,
            min_coverage_share=min_coverage_share,
            exclude_numer_gt_denom=exclude_numer_gt_denom,
        )
        active_masks.append(am)
        numers.append(n_eff)
        sents.append(s_eff)
        row_pubs.append((mc.row_meets_coverage_threshold & am).astype("bool"))
        sat_i = n_eff.notna() & ~(exclude_numer_gt_denom & mc.numer_gt_denom_anomaly)
        sats.append(sat_i.astype("bool"))

    n_pub = pd.Series(0, index=sub.index, dtype="int64")
    for pub in row_pubs:
        n_pub += pub.astype(np.int64)

    joint_ok = pd.Series(True, index=sub.index, dtype="bool")
    any_pub_sibling_99 = pd.Series(False, index=sub.index, dtype="bool")
    any_pub_sibling_88 = pd.Series(False, index=sub.index, dtype="bool")
    any_pub_pos_numer = pd.Series(False, index=sub.index, dtype="bool")
    for pub, sat, num, s_eff in zip(row_pubs, sats, numers, sents, strict=True):
        joint_ok &= (~pub) | sat
        any_pub_sibling_99 |= pub & (~sat) & (s_eff == -99.0)
        any_pub_sibling_88 |= pub & (~sat) & (s_eff == -88.0)
        any_pub_pos_numer |= pub & (num > 0).fillna(False)

    apply_joint = (n_pub >= 2) & (d_f > 0).fillna(False)

    out: dict[str, tuple[pd.Series, pd.Series, pd.Series | None]] = {}
    for (key, _, _), am, num, s_eff, pub in zip(
        items, active_masks, numers, sents, row_pubs, strict=True
    ):
        excluded = apply_joint & pub & (~joint_ok)
        n_out = num.where(~excluded, np.nan)
        s_out = s_eff.mask(excluded & s_eff.isna() & any_pub_sibling_88, -88.0)
        s_out = s_out.mask(excluded & s_eff.isna() & any_pub_sibling_99, -99.0)
        if base_vzd is None:
            vzd_out = None
        else:
            in_joint_grp = (n_pub >= 2) & pub
            other_anom = any_pub_pos_numer & in_joint_grp
            ex_eff = (ex & am).astype("bool")
            sent_excl = (num.isna() & s_eff.isin([-88.0, -99.0]).fillna(False) & ~ex_eff).astype(
                "bool"
            )
            vzd_out = (base_vzd & ~(num > 0).fillna(False) & ~other_anom & ~sent_excl & am).astype(
                "bool"
            )
        out[key] = (n_out, s_out, vzd_out)
    return out


def merge_rate_specs(
    state_df: pd.DataFrame,
    sub: pd.DataFrame,
    group_cols: list[str],
    specs: Sequence[RateSpec],
    min_coverage_share: float,
    *,
    default_fb: pd.Series | None = None,
) -> pd.DataFrame:
    """Compute and merge dual-coverage-gated matched state-year rates via shared builder."""
    out = state_df
    for sp in specs:
        vzd = (sp.vzd & ~(sp.numer > 0).fillna(False)) if sp.vzd is not None else None
        part = build_matched_state_rate(
            sub,
            group_cols,
            sp.name,
            sp.numer,
            sp.denom,
            coverage_weight=sp.w,
            zero_denom_kind=sp.zd_kind,
            verified_zero_denom=vzd,
            exempt_rows=sp.exempt,
            numer_sentinel=sp.sent,
            denom_sentinel=sp.denom_sent,
            fallback_sentinel_weight=sp.fb if sp.fb is not None else default_fb,
            min_coverage_share=min_coverage_share,
            scale=sp.scale,
            min_year=sp.min_year,
            max_year=sp.max_year,
            exclude_numer_gt_denom=sp.exclude_numer_gt_denom,
        )
        out = out.merge(part, on=group_cols, how="left")
    return out
