"""Calamine-only Excel workbook helpers for R2 Silver intake adapters."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd


def list_excel_sheets_calamine(path: Path) -> list[str]:
    """List workbook sheet names using python-calamine only (never openpyxl/xlrd)."""
    with pd.ExcelFile(Path(path), engine="calamine") as xf:
        return [str(s) for s in xf.sheet_names]


def read_excel_calamine(
    path: Path,
    *,
    sheet_name: str | int = 0,
    header: int | Sequence[int] | None = 0,
    skiprows: int | Sequence[int] | None = None,
    dtype: Any = None,
) -> pd.DataFrame:
    """Read an `.xlsx`/`.xls`/`.xlsm`/`.xlsb`/`.ods` sheet via `calamine` closing its handle."""
    with pd.ExcelFile(Path(path), engine="calamine") as xf:
        return pd.read_excel(
            xf,
            sheet_name=sheet_name,
            header=header,
            skiprows=skiprows,
            dtype=dtype,
        )
