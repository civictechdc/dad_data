"""Shared pandas/Arrow string, key, and numeric coercion helpers for native DDK functions.

Pure stdlib + numpy/pandas/pyarrow utilities with zero eavs, network, R2, or PII side effects.
Entrypoints: clean_opt_str*, to_arrow_string, is_exact_int_array, normalize_year_state_keys,
nonneg_float, col_nonneg, extract_value, safe_rate.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pyarrow as pa

_OPT_STR_NULL_TOKENS: frozenset[str] = frozenset({"", "nan", "none", "<na>"})
_EXACT_INT_FLOAT64_LIMIT: float = float(1 << 53)


def clean_opt_str_scalar(value: object) -> str | None:
    """Return stripped non-empty string, or None for null/blank/'nan'/'none'/'<na>'."""
    if isinstance(value, pa.Scalar):
        value = value.as_py()
    if value is None:
        return None
    if not pd.api.types.is_scalar(value):
        raise ValueError(f"Expected scalar value, got {type(value).__name__}.")
    if isinstance(value, str):
        text = value.strip()
        return None if text.lower() in _OPT_STR_NULL_TOKENS else text
    if pd.isna(value):
        return None
    text = str(value).strip()
    return None if text.lower() in _OPT_STR_NULL_TOKENS else text


def clean_opt_str(series: pd.Series) -> pd.Series:
    """Return nullable Arrow string Series with stripped whitespace and null tokens as `<NA>`."""
    cleaned = [clean_opt_str_scalar(val) for val in series.tolist()]
    return pd.Series(cleaned, index=series.index, dtype=pd.ArrowDtype(pa.string()))


def to_arrow_string(series: pd.Series) -> pd.Series:
    """Safely cast any Series (including mixed-type object Series) to nullable Arrow string."""
    target_dtype = pd.ArrowDtype(pa.string())
    if series.dtype == target_dtype:
        return series
    return series.astype("string").astype(target_dtype)


def is_exact_int_array(values: pd.Series | np.ndarray) -> bool:
    """Return True iff all values are finite exact integers (strict < 2^53 for float/object)."""
    if isinstance(values, pd.Series):
        if pd.api.types.is_integer_dtype(values.dtype):
            return not bool(values.isna().any())
        arr = values.to_numpy(dtype=np.float64, na_value=np.nan)
    else:
        raw = np.asarray(values)
        if np.issubdtype(raw.dtype, np.integer):
            return True
        arr = np.asarray(raw, dtype=np.float64)
    return arr.size == 0 or bool(
        np.all(np.isfinite(arr) & (arr == np.trunc(arr)) & (np.abs(arr) < _EXACT_INT_FLOAT64_LIMIT))
    )


def normalize_year_state_keys(
    df: pd.DataFrame,
    *,
    context: str = "DataFrame",
    require_unique: bool = True,
) -> pd.DataFrame:
    """Validate non-null `(Year, State_Abbr)` keys, normalize types/case, and check uniqueness."""
    out = df.copy()
    for col in ("Year", "State_Abbr"):
        if col not in out.columns:
            raise ValueError(f"{context} missing required join key column {col!r}.")
        if out[col].isna().any():
            raise ValueError(f"{context} contains null {col} values.")
    if pd.api.types.is_bool_dtype(out["Year"].dtype) or (
        out["Year"].dtype == object
        and any(isinstance(v, (bool, np.bool_)) for v in out["Year"].tolist())
    ):
        raise ValueError(f"{context} contains boolean Year values.")
    year_num = pd.to_numeric(out["Year"], errors="raise")
    if not is_exact_int_array(year_num):
        raise ValueError(f"{context} contains non-integer Year values.")
    out["Year"] = year_num.astype("Int64").astype(pd.ArrowDtype(pa.int64()))
    out["State_Abbr"] = to_arrow_string(out["State_Abbr"]).str.strip().str.upper()
    if (out["State_Abbr"] == "").fillna(True).any():
        raise ValueError(f"{context} contains blank State_Abbr values.")
    if require_unique:
        dup_mask = out.duplicated(subset=["Year", "State_Abbr"], keep=False)
        if dup_mask.any():
            dups = out.loc[dup_mask, ["Year", "State_Abbr"]].drop_duplicates().to_dict("records")
            raise ValueError(f"{context} contains duplicate (Year, State_Abbr) key(s): {dups}")
    return out


def nonneg_float(series: pd.Series) -> pd.Series:
    """Coerce `series` to nullable `Float64`, masking negative or non-finite values to `pd.NA`."""
    vals = pd.to_numeric(series, errors="coerce").astype("Float64")
    arr = vals.to_numpy(dtype="float64", na_value=np.nan)
    bad = (~np.isfinite(arr)) | (arr < 0)
    return vals.mask(pd.Series(bad, index=vals.index, dtype="bool"), pd.NA)


def col_nonneg(df: pd.DataFrame, col: str) -> pd.Series:
    """Return `nonneg_float(df[col])` if present, else an all-`pd.NA` nullable `Float64` Series."""
    if col not in df.columns:
        return pd.Series(pd.NA, index=df.index, dtype="Float64")
    return nonneg_float(df[col])


def extract_value(df: pd.DataFrame, source: str | tuple[str, ...]) -> pd.Series:
    """Extract a single non-negative column or sum a tuple of columns with `min_count=1`."""
    if isinstance(source, str):
        return col_nonneg(df, source)
    parts = pd.DataFrame({c: col_nonneg(df, c) for c in source}, index=df.index)
    return parts.sum(axis=1, min_count=1).astype("Float64")


def safe_rate(numer: pd.Series, denom: pd.Series) -> pd.Series:
    """Compute nullable `Float64` ratio `numer / denom`, returning `pd.NA` if `denom <= 0` or NA."""
    num = pd.to_numeric(numer, errors="coerce").astype("Float64")
    den = pd.to_numeric(denom, errors="coerce").astype("Float64")
    if not num.index.equals(den.index):
        den = den.reindex(num.index)
    valid = num.notna() & den.notna() & (den > 0)
    return (num.where(valid, pd.NA) / den.where(valid, pd.NA)).astype("Float64")
