"""Shared EAC missing-value sentinel parsing and wide-matrix lookup helpers.

Pure stdlib + numpy/pandas utilities with zero eavs, network, R2, or PII side effects.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Sequence
import re

import numpy as np
import pandas as pd

from functions._eavs_core.fips_helpers import align_by_eavs_row_id_or_4tuple, has_valid_eavs_row_id
from functions._eavs_core.io_helpers import to_arrow_string

KNOWN_NEGATIVE_SENTINELS: frozenset[int] = frozenset({-66, -77, -88, -99, -99999})
_FIRST_TOKEN = (
    r"(?:"
    r"-999999|-99999|-99|-888888|-88888|-88|-777777|-77|-66"
    r"|DOES NOT APPLY|DATA NOT AVAILABLE|VALID SKIP|ITEM NOT COVERED IN EAVS YEAR"
    r"|DNA\s*[\(\-]\s*DATA NOT AVAILABLE\s*\)?"
    r"|N/A\s*\(\s*NOT APPLICABLE\s*\)"
    r"|NOT APPLICABLE|NOT AVAILABLE|N/A|NA|DNA"
    r")"
)
_CONT_TOKEN = rf"(?:{_FIRST_TOKEN}|-8)"
# Matches cells made exclusively of EAC sentinel tokens (including ward-merged concatenations).
PURE_STRING_SENTINEL_RE = re.compile(
    rf"^{_FIRST_TOKEN}(?:[\s\.,;:\-/]+{_CONT_TOKEN})*[\s\.,;:\-]*$", re.IGNORECASE
)
_SENTINEL_TOKEN_RE = re.compile(_CONT_TOKEN, re.IGNORECASE)
_SENTINEL_PRECEDENCE: dict[int, int] = {-99: 0, -88: 1, -77: 2, -66: 3}
_TOKEN_TO_SENTINEL_CODE: dict[str, int] = {
    "-999999": -99,
    "-99999": -99,
    "-99": -99,
    "DNA": -99,
    "DATA NOT AVAILABLE": -99,
    "NOT AVAILABLE": -99,
    "-888888": -88,
    "-88888": -88,
    "-88": -88,
    "-8": -88,
    "DOES NOT APPLY": -88,
    "N/A": -88,
    "NA": -88,
    "NOT APPLICABLE": -88,
    "-777777": -77,
    "-77": -77,
    "VALID SKIP": -77,
    "-66": -66,
    "ITEM NOT COVERED IN EAVS YEAR": -66,
}
SENTINEL_MATRIX_KEY_COLUMNS: tuple[str, ...] = (
    "eavs_row_id",
    "Year",
    "State_Abbr",
    "FIPSCode",
    "Jurisdiction_Name",
)
_KNOWN_SENTINEL_FLOATS: tuple[float, ...] = tuple(float(v) for v in KNOWN_NEGATIVE_SENTINELS)
_FLOAT_SENTINEL_CODES: dict[float, int] = {
    -999999.0: -99,
    -99999.0: -99,
    -99.0: -99,
    -888888.0: -88,
    -88888.0: -88,
    -88.0: -88,
    -777777.0: -77,
    -77.0: -77,
    -66.0: -66,
}


def _coerce_numeric_with_text_sentinels(series: pd.Series) -> pd.Series:
    """Convert numeric or mixed numeric/text-sentinel series to float64 with EAC codes intact."""
    if pd.api.types.is_numeric_dtype(series.dtype):
        return pd.to_numeric(series, errors="coerce")
    s = to_arrow_string(series)
    non_null = s.dropna()
    if non_null.empty:
        return pd.to_numeric(series, errors="coerce")
    replacements: dict[str, str] = {}
    for val in non_null.unique().tolist():
        parsed_code = _parse_string_sentinel_code(str(val))
        if parsed_code is not None:
            replacements[val] = str(parsed_code)
    mapped = s.replace(replacements) if replacements else s
    return pd.to_numeric(mapped, errors="coerce")


def _sentinel_token_to_code(token: str) -> int:
    """Map a single matched EAC string-sentinel token to `-99/-88/-77/-66`."""
    norm = " ".join(token.strip().upper().split())
    code = _TOKEN_TO_SENTINEL_CODE.get(norm)
    if code is not None:
        return code
    if norm.startswith("DNA"):
        return -99
    if norm.startswith("N/A"):
        return -88
    raise ValueError(f"Unrecognized EAC sentinel token: {token!r}")


def _parse_string_sentinel_code(text: str) -> int | None:
    """Map a pure EAC string-sentinel cell (single or compound) to `-66/-77/-88/-99` or None.

    Uses deterministic token precedence `-99 > -88 > -77 > -66` across all tokens matched inside
    any string satisfying `PURE_STRING_SENTINEL_RE`, and handles float-formatted sentinel strings
    (e.g., `"-99.0"`) arising from mixed `object` columns.
    """
    stripped = text.strip()
    if not stripped:
        return None
    if not PURE_STRING_SENTINEL_RE.match(stripped):
        try:
            fval = float(stripped)
        except ValueError:
            return None
        return _FLOAT_SENTINEL_CODES.get(fval)
    codes = [_sentinel_token_to_code(tok) for tok in _SENTINEL_TOKEN_RE.findall(stripped)]
    if not codes:
        return None
    return min(codes, key=_SENTINEL_PRECEDENCE.__getitem__)


def _reject_legacy_long_sentinel_ledger(sentinels: pd.DataFrame) -> None:
    """Fail closed if a caller passes a retired long-format (`variable`, `sentinel_code`) DF."""
    if {"variable", "sentinel_code"}.issubset(sentinels.columns):
        raise ValueError(
            "Legacy long-format sentinel ledgers ('variable'/'sentinel_code') were retired in "
            "v0.3.0; pass a wide int8 sentinel matrix."
        )


def filter_sentinel_ledger_by_years(
    sentinels: pd.DataFrame | None,
    years: Sequence[int] | None,
) -> pd.DataFrame | None:
    """Filter a wide `int8` sentinel matrix by `years`.

    Preserves relative row order so wide `int8` sentinel matrices stay positionally aligned with
    year-filtered timeseries DataFrames for O(1) lookup in `sentinel_series_for_column`.
    """
    if sentinels is None:
        return sentinels
    _reject_legacy_long_sentinel_ledger(sentinels)
    if sentinels.empty:
        return sentinels
    out = sentinels
    if years is not None and "Year" in out.columns:
        year_list = list(years)
        yr_col = out["Year"]
        if pd.api.types.is_numeric_dtype(yr_col.dtype):
            mask = yr_col.isin(year_list).fillna(False)
        else:
            mask = pd.to_numeric(yr_col, errors="coerce").isin(year_list).fillna(False)
        out = out.loc[mask]
    return out


def sentinel_series_for_column(
    ts: pd.DataFrame,
    col: str,
    raw_series: pd.Series | None = None,
    sentinels: pd.DataFrame | None = None,
) -> pd.Series:
    """Return jurisdiction-level EAC sentinel codes (-66/-77/-88/-99) aligned to `ts`.

    Reads wide `int8[pyarrow]` sentinel matrices (O(1) column lookup with exact `eavs_row_id`
    fast path, failing closed on retired legacy long-format ledgers) plus numeric and
    text-sentinel raw fallbacks via `_coerce_numeric_with_text_sentinels`.
    """
    if sentinels is not None:
        _reject_legacy_long_sentinel_ledger(sentinels)
    codes = pd.Series(np.nan, index=ts.index, dtype="float64")
    if raw_series is not None:
        raw_arr = _coerce_numeric_with_text_sentinels(raw_series).to_numpy(
            dtype="float64", na_value=np.nan
        )
        raw_num = pd.Series(raw_arr, index=ts.index, dtype="float64")
        is_sent = raw_num.isin(_KNOWN_SENTINEL_FLOATS)
        if is_sent.any():
            codes = codes.mask(is_sent, raw_num.replace(-99999.0, -99.0))
    if (
        sentinels is not None
        and not sentinels.empty
        and not ts.empty
        and col in sentinels.columns
        and col not in SENTINEL_MATRIX_KEY_COLUMNS
        and not sentinels[col].isna().all()
    ):
        if (
            len(sentinels) == len(ts)
            and has_valid_eavs_row_id(ts, require_unique=True)
            and "eavs_row_id" in sentinels.columns
            and sentinels["eavs_row_id"].notna().all()
            and (
                ts["eavs_row_id"].to_numpy(dtype=object)
                == sentinels["eavs_row_id"].to_numpy(dtype=object)
            ).all()
        ):
            aligned = sentinels[col]
        else:
            key_cols = [c for c in SENTINEL_MATRIX_KEY_COLUMNS if c in sentinels.columns]
            sub = sentinels.loc[sentinels[col].notna(), [*key_cols, col]]
            aligned = align_by_eavs_row_id_or_4tuple(
                ts, sub, value_cols=(col,), require_unique_right=False
            )[col]
        matched_num = pd.to_numeric(aligned, errors="coerce").to_numpy(
            dtype="float64", na_value=np.nan
        )
        matched = pd.Series(matched_num, index=ts.index, dtype="float64").replace(-99999.0, -99.0)
        codes = codes.fillna(matched).astype("float64")
    return codes


def combine_multi_slot_sentinels(
    slot_sents: Sequence[pd.Series],
    combined_vals: pd.Series,
) -> pd.Series:
    """Combine EAC sentinels across multi-slot `*_oth1..k` columns where the sum is NA.

    Precedence on rows where `combined_vals` is NA:
    - `-99.0` if any slot is `-99.0`
    - `-88.0` if all slots are in `{-88.0, -77.0, -66.0}` with at least one `-88.0`
    - `-77.0` if all slots are in `{-77.0, -66.0}` with at least one `-77.0`
    - `NaN` otherwise (including any row where `combined_vals` is non-NA).
    """
    idx = combined_vals.index
    if not slot_sents:
        return pd.Series(np.nan, index=idx, dtype="float64")
    any_99 = pd.Series(False, index=idx, dtype="bool")
    any_88 = pd.Series(False, index=idx, dtype="bool")
    any_77 = pd.Series(False, index=idx, dtype="bool")
    all_88_77_66 = pd.Series(True, index=idx, dtype="bool")
    all_77_66 = pd.Series(True, index=idx, dtype="bool")
    for s in slot_sents:
        sf = pd.Series(
            pd.to_numeric(s, errors="coerce").to_numpy(dtype="float64", na_value=np.nan),
            index=idx,
            dtype="float64",
        )
        any_99 |= (sf == -99.0).fillna(False)
        any_88 |= (sf == -88.0).fillna(False)
        any_77 |= (sf == -77.0).fillna(False)
        all_88_77_66 &= sf.isin([-88.0, -77.0, -66.0]).fillna(False)
        all_77_66 &= sf.isin([-77.0, -66.0]).fillna(False)
    comb = pd.Series(np.nan, index=idx, dtype="float64")
    comb = comb.mask(all_77_66 & any_77, -77.0)
    comb = comb.mask(all_88_77_66 & any_88, -88.0)
    comb = comb.mask(any_99, -99.0)
    return comb.where(combined_vals.isna(), np.nan)
