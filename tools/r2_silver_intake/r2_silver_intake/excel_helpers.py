"""Calamine-first Excel workbook helpers with bounded openpyxl fallback for OOXML ZIPs."""

from __future__ import annotations

from collections.abc import Sequence
from numbers import Real
from pathlib import Path
import re
from typing import Any

import numpy as np
import openpyxl
import pandas as pd

try:
    from python_calamine import CalamineError
except ImportError:  # pragma: no cover - defensive fallback
    CalamineError = ()  # type: ignore[assignment,misc]

_DOCUMENTATION_PREFIX = re.compile(
    r"^(?:documentation|codebook|metadata|notes|read\s*me|definitions|"
    r"contents|legend|methodology)(?![a-z])",
    re.IGNORECASE,
)
_IDENTIFIER_RE = re.compile(
    r".*fips.*|(?:county|state)code|district(?:id|code)|"
    r"(?:geoid|zip|zcta|precinct|vtd|tract|block)(?:\d*(?:code|id|ce|st|no|num|number|group))?\d*"
)
_OOXML_ZIP_MAGIC = b"PK\x03\x04"


def is_documentation_name(name: str) -> bool:
    """Recognize publisher cover tabs, including versioned names such as Codebook2024."""
    return (
        name.strip().casefold() == "overview"
        or _DOCUMENTATION_PREFIX.match(name.strip()) is not None
    )


def _identifier_text(value: Any, name: str) -> str | None:
    """Preserve text verbatim. Only restore fixed widths on unambiguous numeric cells."""
    if pd.isna(value):
        return None
    if isinstance(value, Real) and not isinstance(value, bool) and float(value).is_integer():
        digits = str(int(value))
        if digits.isdecimal():
            if name in {"zip", "zip5", "zipcode", "zcta", "zcta5"}:
                return digits.zfill(5)
            if name in {"statefips", "statefipscode"}:
                return digits.zfill(2)
            # A bare FIPS label can also denote a state or subdivision.
            if name in {"fips", "fipscode", "countyfips", "countyfipscode"} and len(digits) == 4:
                return digits.zfill(5)
        return digits
    return str(value)


def type_excel_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Type a sheet after assigning its real headers, before combining it with other sheets."""
    typed = frame.copy()
    for i in range(frame.shape[1]):
        col = frame.columns[i]
        leaf = col[-1] if isinstance(col, tuple) else str(col).rsplit(" - ", 1)[-1]
        base = re.sub(r"\.\d+$", "", str(leaf).strip())
        name = re.sub(r"[^a-z0-9]", "", base.casefold())
        if _IDENTIFIER_RE.fullmatch(name):
            values = frame.iloc[:, i].map(lambda v: _identifier_text(v, name))
            typed.isetitem(i, values.astype("string"))
    # infer_objects respects numbers stored as text and never reparses identifier strings.
    return typed.infer_objects(copy=False)


def _is_ooxml_zip(path: Path) -> bool:
    """Return True when ``path`` begins with the standard ZIP/OOXML magic header."""
    try:
        with Path(path).open("rb") as fh:
            return fh.read(4) == _OOXML_ZIP_MAGIC
    except OSError:
        return False


def _is_calamine_error(exc: BaseException) -> bool:
    return (bool(CalamineError) and isinstance(exc, CalamineError)) or type(
        exc
    ).__name__ == "CalamineError"


def _openpyxl_sheet_names(path: Path) -> list[str]:
    wb = openpyxl.load_workbook(Path(path), read_only=True, data_only=True)
    try:
        return [str(s) for s in wb.sheetnames]
    finally:
        wb.close()


def _cell_for_dtype(val: Any, *, as_str: bool) -> Any:
    if val is None or val == "":
        return np.nan if as_str else None
    if as_str:
        return val if isinstance(val, str) else str(val)
    return val


def _read_excel_openpyxl(
    path: Path,
    *,
    sheet_name: str | int = 0,
    header: int | Sequence[int] | None = 0,
    skiprows: int | Sequence[int] | None = None,
    dtype: Any = None,
) -> pd.DataFrame:
    """Bounded read-only openpyxl reader mirroring calamine/pandas ``dtype=str`` semantics."""
    as_str = dtype is str or dtype == "str"
    frame_dtype = object if as_str or dtype is object else None
    skip_set: set[int] = set()
    skip_count = 0
    if isinstance(skiprows, int) and not isinstance(skiprows, bool):
        skip_count = max(skiprows, 0)
    elif isinstance(skiprows, Sequence) and not isinstance(skiprows, (str, bytes)):
        skip_set = {int(i) for i in skiprows}

    wb = openpyxl.load_workbook(Path(path), read_only=True, data_only=True)
    try:
        if isinstance(sheet_name, int) and not isinstance(sheet_name, bool):
            target = wb.sheetnames[sheet_name]
        else:
            target = str(sheet_name)
        ws = wb[target]
        rows: list[list[Any]] = []
        max_cols = 0
        for r_idx, raw_row in enumerate(ws.iter_rows(values_only=True)):
            if skip_count and r_idx < skip_count:
                continue
            if r_idx in skip_set:
                continue
            row = [_cell_for_dtype(v, as_str=as_str) for v in raw_row]
            if len(row) > max_cols:
                max_cols = len(row)
            rows.append(row)
    finally:
        wb.close()

    if not rows or max_cols == 0:
        return pd.DataFrame()

    pad_val: Any = np.nan if as_str else None
    for row in rows:
        if len(row) < max_cols:
            row.extend([pad_val] * (max_cols - len(row)))

    if header is None:
        return pd.DataFrame(rows, dtype=frame_dtype)

    if isinstance(header, Sequence) and not isinstance(header, (str, bytes)):
        hdr_indices = [int(i) for i in header]
        if not hdr_indices or max(hdr_indices) >= len(rows):
            return pd.DataFrame()
        tuples = [
            tuple("" if pd.isna(rows[hi][c]) else str(rows[hi][c]) for hi in hdr_indices)
            for c in range(max_cols)
        ]
        body = rows[max(hdr_indices) + 1 :]
        return pd.DataFrame(
            body,
            columns=pd.MultiIndex.from_tuples(tuples),
            dtype=frame_dtype,
        )

    hdr_idx = int(header)
    if hdr_idx < 0 or hdr_idx >= len(rows):
        return pd.DataFrame()
    raw_hdr = rows[hdr_idx]
    used: set[str] = set()
    cols: list[str] = []
    for c_idx, val in enumerate(raw_hdr):
        base = f"Unnamed: {c_idx}" if pd.isna(val) else str(val)
        cand = base
        if cand in used:
            n = 1
            while f"{base}.{n}" in used:
                n += 1
            cand = f"{base}.{n}"
        used.add(cand)
        cols.append(cand)
    body = rows[hdr_idx + 1 :]
    return pd.DataFrame(body, columns=cols, dtype=frame_dtype)


def list_excel_sheets_calamine(path: Path) -> list[str]:
    """List workbook sheet names using python-calamine, falling back to openpyxl on OOXML ZIPs."""
    target = Path(path)
    try:
        with pd.ExcelFile(target, engine="calamine") as xf:
            return [str(s) for s in xf.sheet_names]
    except Exception as exc:
        if _is_calamine_error(exc) and _is_ooxml_zip(target):
            return _openpyxl_sheet_names(target)
        raise


def read_excel_calamine(
    path: Path,
    *,
    sheet_name: str | int = 0,
    header: int | Sequence[int] | None = 0,
    skiprows: int | Sequence[int] | None = None,
    dtype: Any = None,
) -> pd.DataFrame:
    """Read an Excel sheet via ``calamine`` with bounded ``openpyxl`` fallback for OOXML ZIPs."""
    target = Path(path)
    # Delay inference until identifier columns have been separated from measurements.
    infer = dtype is None and header is not None
    cell_dtype = object if infer else dtype
    try:
        with pd.ExcelFile(target, engine="calamine") as xf:
            frame = pd.read_excel(
                xf,
                sheet_name=sheet_name,
                header=header,
                skiprows=skiprows,
                dtype=cell_dtype,
                keep_default_na=cell_dtype is not object,
                na_values=[""] if cell_dtype is object else None,
            )
    except Exception as exc:
        if _is_calamine_error(exc) and _is_ooxml_zip(target):
            frame = _read_excel_openpyxl(
                target,
                sheet_name=sheet_name,
                header=header,
                skiprows=skiprows,
                dtype=cell_dtype,
            )
        else:
            raise
    return type_excel_columns(frame) if infer else frame
