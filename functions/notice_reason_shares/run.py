"""Calls the project's own rules for why confirmation notices were sent."""

from docspec_function import table_function
import numpy as np
import pandas as pd

from functions.notice_reason_shares.rules import compute_confirmation_notice_reason_shares

COLUMNS = ["Year", "State_Abbr", "reason_key", "share_of_notices", "meets_coverage_threshold"]
_KEY_COLUMNS: frozenset[str] = frozenset(
    {"eavs_row_id", "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"}
)
_EXACT_INT_LIMIT: float = float(1 << 53)


def _empty_result() -> pd.DataFrame:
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


@table_function
def notice_reason_shares(tables, parameters):
    # A column the survey file doesn't have arrives empty. Keep key columns intact so
    # State_Abbr checks and 4-tuple sentinel fallbacks never fail on all-null key columns.
    survey, codes = (
        _drop_empty_data_columns(tables[name].to_pandas()) for name in ("survey", "answer_codes")
    )
    if (
        survey.empty
        or "Year" not in survey
        or "State_Abbr" not in survey
        or survey["State_Abbr"].isna().all()
    ):
        return _empty_result()
    yr_num = _coerce_non_bool_numeric_year(survey["Year"])
    yr_arr = yr_num.to_numpy(dtype="float64", na_value=np.nan)
    valid_int = (
        np.isfinite(yr_arr) & (yr_arr == np.trunc(yr_arr)) & (np.abs(yr_arr) < _EXACT_INT_LIMIT)
    )
    years = sorted({int(year) for year in yr_arr[valid_int] if int(year) >= 2024})
    if not years:
        return _empty_result()
    if not pd.api.types.is_integer_dtype(survey["Year"].dtype):
        yr_clean = yr_num.where(pd.Series(valid_int, index=survey.index), np.nan)
        survey = survey.assign(Year=yr_clean)
    codes_empty = codes.empty or not any(col not in _KEY_COLUMNS for col in codes.columns)
    shares = compute_confirmation_notice_reason_shares(
        survey, sentinels=None if codes_empty else codes, years=years
    )
    return shares.reset_index()[COLUMNS]
