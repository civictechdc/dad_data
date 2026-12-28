"""Native 2024+ confirmation-notice reason share rules.

Pure stdlib + numpy/pandas rules with zero eavs, loguru, network, R2, or PII side effects.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd

from functions._eavs_core.coverage import (
    MIN_COVERAGE_SHARE,
    build_matched_state_rate,
    fallback_weight,
)
from functions._eavs_core.io_helpers import col_nonneg, extract_value, normalize_year_state_keys
from functions._eavs_core.sentinels import (
    combine_multi_slot_sentinels,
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
_CONFRSN_OTHER_COLS: tuple[str, ...] = ("confrsn_oth1", "confrsn_oth2", "confrsn_oth3")
CONFRSN_SPECS: tuple[tuple[str, str, str | tuple[str, ...]], ...] = (
    ("confrsn_undeliv", "Undeliverable mail", "confrsn_undeliv"),
    ("confrsn_moved", "Moved / change of address", "confrsn_moved"),
    ("confrsn_novote", "Non-voting / inactivity", "confrsn_novote"),
    ("confrsn_convic", "Felony conviction", "confrsn_convic"),
    ("confrsn_voterreq", "Voter request", "confrsn_voterreq"),
    ("confrsn_incomp", "Mental incompetence", "confrsn_incomp"),
    ("confrsn_death", "Deceased", "confrsn_death"),
    ("confrsn_license", "Driver's license / agency change", "confrsn_license"),
    ("confrsn_nocontct", "No contact", "confrsn_nocontct"),
    ("confrsn_routine", "Routine list maintenance", "confrsn_routine"),
    ("confrsn_duplicate", "Duplicate registration", "confrsn_duplicate"),
    ("confrsn_other", "Other", _CONFRSN_OTHER_COLS),
)
_NOTICE_REASONS_METRIC_COLS: tuple[str, ...] = (
    "reason_key",
    "reason_label",
    "count",
    "share_of_notices",
    "coverage_share",
    "metric_coverage_share",
    "voter_base_coverage_share",
    "reporting_jurisdictions",
    "meets_coverage_threshold",
    "not_available_share",
    "not_applicable_share",
    "confrsn_sum_gt_one_flag",
)
CONFIRMATION_NOTICE_REASON_COLUMNS: tuple[str, ...] = (
    "reason_label",
    "count",
    "share_of_notices",
    "coverage_share",
    "meets_coverage_threshold",
    "not_available_share",
    "not_applicable_share",
    "confrsn_sum_gt_one_flag",
)


def _group_cols_for(df: pd.DataFrame) -> list[str]:
    return (
        ["State_Full", "State_Abbr", "Year"]
        if "State_Full" in df.columns
        else ["State_Abbr", "Year"]
    )


def _filter_years(ts: pd.DataFrame, years: Sequence[int] | None) -> pd.DataFrame:
    if ts.empty or years is None:
        return ts.copy()
    return ts[ts["Year"].isin(list(years))].copy()


def _filter_ts_and_sentinels(
    ts: pd.DataFrame,
    sentinels: pd.DataFrame | None,
    years: Sequence[int] | None,
) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    sub = _filter_years(ts, years)
    if years is None:
        return sub, sentinels
    return sub, filter_sentinel_ledger_by_years(sentinels, years)


def _to_np_float(series: pd.Series) -> pd.Series:
    arr = pd.to_numeric(series, errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
    return pd.Series(arr, index=series.index, dtype="float64")


def _mask_cycle(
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


def _col_sentinel(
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
        return _mask_cycle(
            sent, sub["Year"], min_year=min_year, max_year=max_year, exclude_years=exclude_years
        )
    return sent


def _propagate_parent_not_applicable(child: pd.Series, parent: pd.Series) -> pd.Series:
    """Map child valid-skip (-77) to -88 when parent is -88, Arrow-safe via fillna(False)."""
    c, p = _to_np_float(child), _to_np_float(parent)
    return c.mask(((c == -77.0) & (p == -88.0)).fillna(False).to_numpy(dtype=bool), -88.0)


def _sum_by_group(
    sub: pd.DataFrame, group_cols: list[str], cols_map: Mapping[str, pd.Series]
) -> pd.DataFrame:
    return (
        sub[group_cols]
        .assign(**cols_map)
        .groupby(group_cols, as_index=False)[list(cols_map.keys())]
        .sum(min_count=1)
    )


def _build_confirmation_notice_reasons(
    sub: pd.DataFrame,
    gcols: list[str],
    min_coverage_share: float,
    *,
    sentinels: pd.DataFrame | None = None,
    denom_sent: pd.Series | None = None,
    fallback_sentinel_weight: pd.Series | None = None,
) -> pd.DataFrame:
    """Emit the 12 2024+ confirmation-notice reason breakdowns in long format."""
    out_cols = [*gcols, *_NOTICE_REASONS_METRIC_COLS]
    yr_num = pd.to_numeric(sub["Year"], errors="coerce")
    sub_2024 = sub[yr_num >= 2024].copy()
    if sub_2024.empty:
        empty = pd.DataFrame(columns=out_cols)
        empty.attrs["methodology_note"] = LIST_MAINTENANCE_METHODOLOGY_NOTE
        return empty
    years_2024 = sorted(
        pd.to_numeric(sub_2024["Year"], errors="coerce").dropna().astype(int).unique().tolist()
    )
    sentinels_2024 = filter_sentinel_ledger_by_years(sentinels, years_2024)

    c_tot = col_nonneg(sub_2024, "confnotc_tot").astype("float64")
    d_sent = (
        denom_sent.reindex(sub_2024.index)
        if denom_sent is not None
        else _col_sentinel(sub_2024, "confnotc_tot", sentinels_2024)
    )
    fb_w = (
        fallback_sentinel_weight.reindex(sub_2024.index)
        if fallback_sentinel_weight is not None
        else fallback_weight(sub_2024, gcols, ("regist_tot", "turnout_tot"))
    )
    frames: list[pd.DataFrame] = []
    for reason_key, reason_label, src in CONFRSN_SPECS:
        r_vals = extract_value(sub_2024, src).astype("float64")
        if isinstance(src, str):
            raw_n_sent = _col_sentinel(sub_2024, src, sentinels_2024)
        else:
            raw_n_sent = combine_multi_slot_sentinels(
                [_col_sentinel(sub_2024, c, sentinels_2024) for c in src],
                r_vals,
            )
        n_sent = _propagate_parent_not_applicable(raw_n_sent, d_sent)

        counts = _sum_by_group(sub_2024, gcols, {"count": r_vals})
        vzd = (c_tot == 0) & ~(r_vals > 0)
        rate_df = build_matched_state_rate(
            sub_2024,
            gcols,
            "share_of_notices",
            r_vals,
            c_tot,
            verified_zero_denom=vzd,
            numer_sentinel=n_sent,
            denom_sentinel=d_sent,
            fallback_sentinel_weight=fb_w,
            min_coverage_share=min_coverage_share,
            min_year=2024,
        ).rename(
            columns={
                "share_of_notices_coverage_share": "coverage_share",
                "share_of_notices_metric_coverage_share": "metric_coverage_share",
                "share_of_notices_voter_base_coverage_share": "voter_base_coverage_share",
                "share_of_notices_reporting_jurisdictions": "reporting_jurisdictions",
                "share_of_notices_not_available_share": "not_available_share",
                "share_of_notices_not_applicable_share": "not_applicable_share",
            }
        )
        part = rate_df.merge(counts, on=gcols, how="left")
        part["reason_key"] = reason_key
        part["reason_label"] = reason_label
        part["meets_coverage_threshold"] = (
            part["coverage_share"].notna() & (part["coverage_share"] >= min_coverage_share)
        ).astype("bool")
        frames.append(part)

    reasons_df = (
        pd.concat(frames, ignore_index=True)
        .sort_values(["Year", "State_Abbr", "reason_key"], kind="mergesort")
        .reset_index(drop=True)
    )
    gkeys = [reasons_df[c] for c in gcols]
    has_any = reasons_df["share_of_notices"].notna().groupby(gkeys, dropna=False).transform("any")
    sum_shares = (
        reasons_df["share_of_notices"].fillna(0.0).groupby(gkeys, dropna=False).transform("sum")
    )
    reasons_df["confrsn_sum_gt_one_flag"] = (
        (has_any & (sum_shares > 1.0 + 1e-9)).fillna(False).astype("bool")
    )
    reasons_df["reason_key"] = reasons_df["reason_key"].astype("string")
    reasons_df["reason_label"] = reasons_df["reason_label"].astype("string")
    reasons_df = reasons_df[out_cols]
    reasons_df.attrs["methodology_note"] = LIST_MAINTENANCE_METHODOLOGY_NOTE
    return reasons_df


def finalize_notice_reason_shares(reasons: pd.DataFrame) -> pd.DataFrame:
    """Validate unique ``(Year, State_Abbr, reason_key)`` keys and index reason-share output."""
    attrs = dict(reasons.attrs)
    if reasons.empty:
        empty_idx = pd.MultiIndex.from_arrays(
            [
                pd.Series([], dtype="int64"),
                pd.Series([], dtype="string"),
                pd.Series([], dtype="string"),
            ],
            names=["Year", "State_Abbr", "reason_key"],
        )
        out = pd.DataFrame(columns=list(CONFIRMATION_NOTICE_REASON_COLUMNS), index=empty_idx)
        out.attrs.update(attrs)
        return out

    norm = normalize_year_state_keys(
        reasons, context="confirmation_notice_reason_shares", require_unique=False
    )
    norm["Year"] = norm["Year"].astype("int64")
    norm["State_Abbr"] = norm["State_Abbr"].astype("string")
    norm["reason_key"] = norm["reason_key"].astype("string")
    dup_mask = norm.duplicated(subset=["Year", "State_Abbr", "reason_key"], keep=False)
    if dup_mask.any():
        dups = (
            norm.loc[dup_mask, ["Year", "State_Abbr", "reason_key"]]
            .drop_duplicates()
            .head(5)
            .to_dict(orient="records")
        )
        raise ValueError(
            "confirmation_notice_reason_shares has duplicate "
            f"(Year, State_Abbr, reason_key) keys: {dups}"
        )
    out = (
        norm.loc[:, ["Year", "State_Abbr", "reason_key", *CONFIRMATION_NOTICE_REASON_COLUMNS]]
        .sort_values(["Year", "State_Abbr", "reason_key"], kind="mergesort")
        .set_index(["Year", "State_Abbr", "reason_key"])
    )
    out.attrs.update(attrs)
    return out


def compute_confirmation_notice_reason_shares(
    ts: pd.DataFrame,
    *,
    sentinels: pd.DataFrame | None = None,
    years: Sequence[int] | None = (2024,),
    min_coverage_share: float = MIN_COVERAGE_SHARE,
) -> pd.DataFrame:
    """Return 2024+ 12-reason notice shares indexed by ``(Year, State_Abbr, reason_key)``.

    Attaches ``LIST_MAINTENANCE_METHODOLOGY_NOTE`` in ``df.attrs["methodology_note"]``.

    Columns (see ``CONFIRMATION_NOTICE_REASON_COLUMNS``):
    - ``reason_label``, ``count``, ``share_of_notices``, ``coverage_share``,
      ``meets_coverage_threshold``, ``not_available_share``, ``not_applicable_share``,
      ``confrsn_sum_gt_one_flag``.
    """
    sub, sent_sub = _filter_ts_and_sentinels(ts, sentinels, years)
    if sub.empty:
        reasons = pd.DataFrame()
        reasons.attrs["methodology_note"] = LIST_MAINTENANCE_METHODOLOGY_NOTE
    else:
        gcols = _group_cols_for(sub)
        reasons = _build_confirmation_notice_reasons(
            sub,
            gcols,
            min_coverage_share,
            sentinels=sent_sub,
        )
    return finalize_notice_reason_shares(reasons)


COLUMNS: list[str] = [
    "Year",
    "State_Abbr",
    "reason_key",
    "share_of_notices",
    "meets_coverage_threshold",
]
_KEY_COLUMNS: frozenset[str] = frozenset(
    {"eavs_row_id", "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"}
)
_EXACT_INT_LIMIT: float = float(1 << 53)


def _empty_notice_reason_table() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Year": pd.Series([], dtype="int64"),
            "State_Abbr": pd.Series([], dtype="string"),
            "reason_key": pd.Series([], dtype="string"),
            "share_of_notices": pd.Series([], dtype="float64"),
            "meets_coverage_threshold": pd.Series([], dtype="bool"),
        }
    )


def _drop_empty_data_columns(df: pd.DataFrame) -> pd.DataFrame:
    keep = [col for col in df.columns if col in _KEY_COLUMNS or not df[col].isna().all()]
    return df.loc[:, keep]


def _coerce_non_bool_numeric_year(series: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(series.dtype):
        return pd.Series(np.nan, index=series.index, dtype="float64")
    if series.dtype == object:
        cleaned = [np.nan if isinstance(val, (bool, np.bool_)) else val for val in series.tolist()]
        return pd.to_numeric(pd.Series(cleaned, index=series.index), errors="coerce")
    return pd.to_numeric(series, errors="coerce")


def run_notice_reason_shares(survey: pd.DataFrame, answer_codes: pd.DataFrame) -> pd.DataFrame:
    """Compute the DocSpec notice-reason shares table from raw pandas inputs (no DocSpec runtime)."""
    # A column the survey file doesn't have arrives empty. Keep key columns intact so
    # State_Abbr checks and 4-tuple sentinel fallbacks never fail on all-null key columns.
    survey_df = _drop_empty_data_columns(survey)
    codes_df = _drop_empty_data_columns(answer_codes)
    if (
        survey_df.empty
        or "Year" not in survey_df
        or "State_Abbr" not in survey_df
        or survey_df["State_Abbr"].isna().all()
    ):
        return _empty_notice_reason_table()
    yr_num = _coerce_non_bool_numeric_year(survey_df["Year"])
    yr_arr = yr_num.to_numpy(dtype="float64", na_value=np.nan)
    valid_int = (
        np.isfinite(yr_arr) & (yr_arr == np.trunc(yr_arr)) & (np.abs(yr_arr) < _EXACT_INT_LIMIT)
    )
    years = sorted({int(year) for year in yr_arr[valid_int] if int(year) >= 2024})
    if not years:
        return _empty_notice_reason_table()
    if not pd.api.types.is_integer_dtype(survey_df["Year"].dtype):
        yr_clean = yr_num.where(pd.Series(valid_int, index=survey_df.index), np.nan)
        survey_df = survey_df.assign(Year=yr_clean)
    codes_empty = codes_df.empty or not any(col not in _KEY_COLUMNS for col in codes_df.columns)
    shares = compute_confirmation_notice_reason_shares(
        survey_df, sentinels=None if codes_empty else codes_df, years=years
    )
    return shares.reset_index()[COLUMNS]
