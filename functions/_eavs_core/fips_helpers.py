"""Shared EAVS FIPS normalization and row-ID/4-tuple alignment helpers for native DDK functions.

Pure stdlib + pandas/pyarrow utilities with zero eavs, network, R2, or PII side effects.
Entrypoints: normalize_fips_scalar, normalize_fips_series, has_valid_eavs_row_id,
make_normalized_4tuple_key, align_by_eavs_row_id_or_4tuple.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Sequence
import re

import numpy as np
import pandas as pd
import pyarrow as pa

_NULL_TOKENS: frozenset[str] = frozenset({"", "nan", "none", "<na>", "0<na>", "na", "null"})
_WHITESPACE_RE: re.Pattern[str] = re.compile(r"\s+")
_FOUR_TUPLE_COLS: tuple[str, ...] = ("Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name")
_EXACT_INT_FLOAT64_LIMIT: float = float(1 << 53)


def _unwrap_scalar(value: object) -> object:
    return value.as_py() if isinstance(value, pa.Scalar) else value


def normalize_fips_scalar(raw: object) -> str | None:
    """Normalize a single raw EAVS FIPS value to a 2-, 5-, or 10-digit string or None."""
    raw = _unwrap_scalar(raw)
    if raw is None:
        return None
    if not pd.api.types.is_scalar(raw):
        raise ValueError(f"Expected scalar FIPS value, got {type(raw).__name__}.")
    if pd.isna(raw):
        return None
    text = str(raw).strip()
    if text.lower() in _NULL_TOKENS:
        return None
    if text.endswith(".0") and text[:-2].isascii() and text[:-2].isdigit():
        text = text[:-2]
    if text.isascii() and text.isdigit():
        if len(text) == 9:
            text = text.zfill(10)
        elif len(text) in (3, 4):
            text = text.zfill(5)
    return text


def normalize_fips_series(series: pd.Series) -> pd.Series:
    """Keep valid 2-, 5-, and 10-digit EAVS FIPS codes as nullable Arrow strings."""
    out = [normalize_fips_scalar(raw) for raw in series.tolist()]
    return pd.Series(out, index=series.index, dtype=pd.ArrowDtype(pa.string()))


def has_valid_eavs_row_id(df: pd.DataFrame, *, require_unique: bool = True) -> bool:
    """Return True iff `df` has non-null, non-blank (and optionally unique) `eavs_row_id`."""
    if "eavs_row_id" not in df.columns:
        return False
    series = df["eavs_row_id"]
    if series.isna().any():
        return False
    stripped = series.astype("string").str.strip()
    if (stripped == "").any():
        return False
    return not require_unique or bool(stripped.is_unique)


def make_normalized_4tuple_key(df: pd.DataFrame) -> pd.Series:
    """Build canonical key from `(Year, State_Abbr, FIPSCode, Jurisdiction_Name)`."""
    missing = [col for col in _FOUR_TUPLE_COLS if col not in df.columns]
    if missing:
        raise ValueError(f"make_normalized_4tuple_key missing required column(s): {missing}")
    if df.empty:
        return pd.Series([], index=df.index, dtype=pd.ArrowDtype(pa.string()))

    years_raw = [_unwrap_scalar(v) for v in df["Year"].tolist()]
    years_num = pd.to_numeric(
        pd.Series(
            [np.nan if isinstance(v, (bool, np.bool_)) else v for v in years_raw],
            index=df.index,
        ),
        errors="coerce",
    )
    years = [
        str(int(v))
        if v is not None
        and not pd.isna(v)
        and np.isfinite(float(v))
        and float(v) == np.trunc(float(v))
        and abs(float(v)) < _EXACT_INT_FLOAT64_LIMIT
        else ""
        for v in years_num.tolist()
    ]
    states = [
        ""
        if (sv := _unwrap_scalar(v)) is None or not pd.api.types.is_scalar(sv) or pd.isna(sv)
        else str(sv).strip().upper()
        for v in df["State_Abbr"].tolist()
    ]
    fips_vals = [normalize_fips_scalar(v) or "" for v in df["FIPSCode"].tolist()]
    jnames = [
        ""
        if (jv := _unwrap_scalar(v)) is None or not pd.api.types.is_scalar(jv) or pd.isna(jv)
        else _WHITESPACE_RE.sub(" ", str(jv).strip()).upper()
        for v in df["Jurisdiction_Name"].tolist()
    ]
    keys = [
        f"{yr}\x1f{st}\x1f{code}\x1f{jn}"
        for yr, st, code, jn in zip(years, states, fips_vals, jnames, strict=True)
    ]
    return pd.Series(keys, index=df.index, dtype=pd.ArrowDtype(pa.string()))


def align_by_eavs_row_id_or_4tuple(
    left_df: pd.DataFrame,
    right_df: pd.DataFrame,
    *,
    value_cols: Sequence[str],
    require_unique_right: bool = True,
    allow_left_duplicates: bool = False,
) -> pd.DataFrame:
    """Align `value_cols` from `right_df` onto `left_df.index` via `eavs_row_id` or 4-tuple.

    Uses `eavs_row_id` ONLY when `has_valid_eavs_row_id` holds on both sides (respecting
    `allow_left_duplicates` and `require_unique_right`); otherwise falls back to
    `make_normalized_4tuple_key`, raising `ValueError` on duplicate right keys when
    `require_unique_right=True`.
    """
    cols = list(value_cols)
    missing_vals = [c for c in cols if c not in right_df.columns]
    if missing_vals:
        raise ValueError(f"right_df missing requested value column(s): {missing_vals}")
    if not cols:
        return pd.DataFrame(index=left_df.index)

    use_row_id = has_valid_eavs_row_id(
        left_df, require_unique=not allow_left_duplicates
    ) and has_valid_eavs_row_id(right_df, require_unique=require_unique_right)

    if use_row_id:
        left_keys = left_df["eavs_row_id"].astype("string").str.strip()
        right_keys = right_df["eavs_row_id"].astype("string").str.strip()
    else:
        left_keys = make_normalized_4tuple_key(left_df)
        right_keys = make_normalized_4tuple_key(right_df)
        if require_unique_right and not right_keys.is_unique:
            raise ValueError(
                "right_df contains duplicate normalized 4-tuple keys; cannot align uniquely."
            )

    lookup = right_df.loc[:, cols].copy()
    lookup.index = pd.Index(right_keys.tolist())
    if not require_unique_right:
        lookup = lookup[~lookup.index.duplicated(keep="first")]
    aligned = lookup.reindex(left_keys.tolist())
    aligned.index = left_df.index
    return aligned
