"""Reusable Wave 2A adapters: delimited CSV/TSV/TXT, Excel (calamine, dtype=str), tar bundles."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
import csv
from dataclasses import asdict, dataclass
import gzip
import io
import json
from pathlib import Path
import re
import tarfile
import tempfile
from typing import Any, Literal
import xml.etree.ElementTree as ET

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.excel_helpers import list_excel_sheets_calamine, read_excel_calamine
from r2_silver_intake.intake.pii_policy import (
    classify_pii_columns,
    normalize_policy_col_name,
    sanitize_dataframe_for_silver,
)
from r2_silver_intake.intake.schema_probe import (
    CsvDialectProbe,
    probe_csv_dialect_and_header,
)
from r2_silver_intake.io_utils import decode_text_bytes, detect_bomless_utf16

_SUBTOTAL_EXACT: tuple[str, ...] = (
    "total",
    "totals",
    "grand total",
    "subtotal",
    "county total",
    "state total",
)
_SUBTOTAL_LABEL_RE = _SUBTOTAL_EXACT
_ASTERISK_SPACER_RE = re.compile(r"^\*+$")
_PLACEHOLDER_CELL_RE = re.compile(
    r"^(?:no[\s_]?data(?:[_\s.]*\d+)?|n/?a|null|none|unnamed[:\s_]*\d*)$",
    re.IGNORECASE,
)
_BANNER_PLACEHOLDER_RE = re.compile(
    r"^(?:no[\s_]?data(?:[_\s.]*\d+)?|unnamed[:\s_]*\d*)$",
    re.IGNORECASE,
)
_NO_DATA_HEADER_RE = re.compile(r"^no[\s_]?data(?:[_\s.]*\d+)?$", re.IGNORECASE)
_SYNTH_HEADER_RE = re.compile(r"^(?:col_\d+|unnamed:\s*\d+)$", re.IGNORECASE)
_PHANTOM_EXCEL_COL_RE = re.compile(r"^column\d+$", re.IGNORECASE)
_HEX64_HEADER_RE = re.compile(r"^[0-9a-f]{64}(?:[_\s.-]|$)", re.IGNORECASE)
_SHA_COMMENT_HEADER_RE = re.compile(r"^#[\s_]*sha[\s_]*256(?:sums?)?\b", re.IGNORECASE)
_EMAIL_HEADER_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$", re.IGNORECASE)
_GENERATED_TS_HEADER_RE = re.compile(r"^generated[\s_]+\d{1,2}[/_-]", re.IGNORECASE)

_RLA_AUDIT_REPORT_COLS: frozenset[str] = frozenset(
    {
        "audit_board",
        "audit_board_comment",
        "audit_reason",
        "storage_location",
        "audited",
        "audit_random_seed",
        "random_seed",
        "random_audit_status",
        "total_ballot_cards_audited",
        "ballot_cards_audited",
        "discrepancy",
        "consensus",
        "re_audit_ballot_comment",
        "time_of_submission",
        "choice_per_audit_board",
        "choice_per_voting_computer",
        "valid_interpretation",
        "risk_limit_met",
        "risk_measurement",
        "audit_risk_limit",
        "diluted_margin",
        "audited_sample_count",
        "number_of_ballot_cards_audited",
    }
)
_RLA_FILENAME_RE = re.compile(
    r"(?:auditactivityreport|auditresultsreport|statecoordinatedauditreport|"
    r"r[12]_(?:activityreport|resultsreport|stategeneral)|"
    r"nealmcb.*(?:activityreport|resultsreport|auditreport)|"
    r"summarize_irv)",
    re.IGNORECASE,
)
_RLA_BALLOT_SERIAL_COLS: frozenset[str] = frozenset(
    {
        "imprinted_id",
        "imprintedid",
        "record_id",
        "recordid",
        "db_id",
        "dbid",
        "scanner_id",
        "scannerid",
    }
)
_DIM_COL_NAME_RE = re.compile(
    r"(?:county|precinct|jurisdiction|candidate|office|party|unnamed|col_\d+)",
    re.I,
)
_CENSUS_GEOID_RE = re.compile(r"^(?:\d{11,15}|\d{5})$")
_NOAA_STATION_RE = re.compile(r"^US(?=.*\d)[A-Z0-9]{9}$")
_PURE_NUMBER_RE = re.compile(
    r"^[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?)$"
)
_PLAIN_NONNEG_INT_RE = re.compile(r"^(?:0|[1-9]\d*)$")
_EXCEL_FORMULA_STR_RE = re.compile(r'^=\s*"((?:[^"]|"")*)"$', re.DOTALL)
_DATE_CELL_RE = re.compile(
    r"^(?:\d{4}[-_/]\d{2}[-_/]\d{2}|\d{1,2}[-_/]\d{1,2}[-_/]\d{4}|"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))$"
)
_NUMBERED_FORM_ITEM_RE = re.compile(r"^\d+[.)]$")
_STATE_ZIP_TAIL_RE = re.compile(r"\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\s*$")
_SC_PRECINCT_CONT_RE = re.compile(r"^\s*(?:ward|box)\b", re.IGNORECASE)
_US_STATE_2_RE = re.compile(r"^[A-Z]{2}$")
_US_ZIP_RE = re.compile(r"^\d{5}(?:-\d{4})?$")
_SEMANTIC_HEADER_TOKENS: frozenset[str] = frozenset(
    {
        "name",
        "txt_name",
        "text",
        "total",
        "totals",
        "democratic",
        "republican",
        "undeclared",
        "round_summary",
        "ballot_number",
        "info_supp",
        "county",
        "precinct",
        "office",
        "candidate",
        "district",
        "party",
        "state",
    }
)
_CTRL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ARLO_BANNER_RE = re.compile(r"^\s*#{4,}\s*(.*?)\s*#{4,}\s*$")
_ARLO_PREFIX_RE = re.compile(r"^\s*#{4,}\s*(.*)$")
_DOC_SHEET_NAME_RE = re.compile(
    r"(?:^|[\s_\-/])("
    r"documentation|docs?|overview|codebook|notes?|read\s*me|"
    r"data\s*dictionary|dictionary|metadata|glossary|legend|"
    r"definitions?|instructions?|about|cover|contents|table\s*of\s*contents|"
    r"toc|changelog|revision\s*history|sources?|methodology|footnotes?|"
    r"information\s+supplied\s+by|example"
    r")(?:$|[\s_\-/])",
    re.I,
)
_FOOTER_TOTAL_RE = re.compile(
    r"^(?:grand\s+|sub\s*-?\s*|county\s+|state\s+)?totals?\b",
    re.I,
)
_FOOTER_NOTE_RE = re.compile(
    r"^(?:sources?|notes?|footnotes?|data\s+source|prepared\s+by|"
    r"(?:last\s+)?updated\b|https?://|\*+|†|‡|\d+/\s+\S)",
    re.I,
)
_NON_TABULAR_TAR_EXTS: tuple[str, ...] = (
    ".pdf",
    ".json",
    ".jsonl",
    ".ndjson",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".tif",
    ".tiff",
    ".webp",
    ".bmp",
    ".zip",
    ".gz",
    ".bz2",
    ".xz",
    ".tar",
    ".tgz",
    ".7z",
    ".rar",
    ".shp",
    ".shx",
    ".dbf",
    ".prj",
    ".cpg",
    ".sbn",
    ".sbx",
    ".gpkg",
    ".kml",
    ".kmz",
    ".fgb",
    ".geojson",
    ".xml",
    ".html",
    ".htm",
    ".md",
    ".markdown",
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".rds",
    ".dta",
    ".sav",
    ".py",
    ".sh",
    ".js",
    ".css",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".bin",
)
_BINARY_MAGIC_PREFIXES: tuple[bytes, ...] = (
    b"%PDF",
    b"PK\x03\x04",
    b"PK00",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"PAR1",
    b"\x1f\x8b",
    b"BZh",
    b"\xfd7zXZ\x00",
    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    b"SQLite format 3\x00",
)


def _is_pure_number_cell(value: Any) -> bool:
    """Return True when ``value`` parses as a pure number or Census/Stata ``.`` missing token."""
    if value is None:
        return False
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return not pd.isna(value)
    s = str(value).strip()
    if not s:
        return False
    if s == ".":
        return True
    return _PURE_NUMBER_RE.match(s) is not None


def unwrap_excel_formula_literal(value: Any) -> Any:
    """Unwrap Excel text-formula wrappers like ``="1322/1322"`` (unescaping ``""`` -> ``"``)."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped.startswith("="):
        return value
    m = _EXCEL_FORMULA_STR_RE.match(stripped)
    if m is None:
        return value
    return m.group(1).replace('""', '"')


def unwrap_dataframe_formula_literals(df: pd.DataFrame) -> pd.DataFrame:
    """Strip Excel ``="..."`` formula wrappers from all string/object columns in ``df``."""
    if df.empty:
        return df
    out = df
    copied = False
    for col in df.columns:
        ser = df[col]
        if not (pd.api.types.is_string_dtype(ser) or pd.api.types.is_object_dtype(ser)):
            continue
        has_eq = ser.dropna().astype(str).str.lstrip().str.startswith("=").any()
        if not has_eq:
            continue
        if not copied:
            out = df.copy()
            copied = True
        out[col] = ser.map(unwrap_excel_formula_literal)
    return out


def _is_year_header_token(token: str) -> bool:
    """Return True for clean 4-digit calendar year labels like ``2020`` (avoid headerless FP)."""
    s = token.strip()
    return len(s) == 4 and s.isdigit() and 1900 <= int(s) <= 2099


def is_sequential_ordinal_header(
    row0: Sequence[Any],
    row1: Sequence[Any] | None = None,
) -> bool:
    """Return True for headers with sequential small-integer round/district/ballot labels.

    Matches headers like ``['round_summary', '1', '2', '3', '4', 'total']``,
    ``['ballot_number', '26', ..., '32']``, ``['unnamed:_0', 'democratic', ..., '1', '2', '3']``,
    or ``['al', 'b', '0', 'name', 'txt_name', 'text', 'info_supp', 'c']`` while continuing to
    reject numbered form rows (``1)``), comma-formatted counts (``42,474``), and data rows whose
    col-0 non-numeric label repeats in ``row1``.
    """
    r0 = ["" if (v is None or pd.isna(v)) else str(v).strip() for v in row0]
    if len(r0) < 3:
        return False
    if r0[0] and _NUMBERED_FORM_ITEM_RE.match(r0[0]):
        return False

    non_empty = [c for c in r0 if c]
    if len(non_empty) < 3:
        return False

    num_cells = [c for c in non_empty if _is_pure_number_cell(c)]
    if not num_cells:
        return False
    # Reject any row containing date-formatted cells (e.g., data rows with dates + counts).
    if any(_DATE_CELL_RE.match(c) for c in non_empty):
        return False
    # All numeric cells in an ordinal header must be plain non-negative integers <= 200
    # without leading zeroes ("01", "02", "03" are typically data codes, not ordinal headers).
    if not all(_PLAIN_NONNEG_INT_RE.match(c) for c in num_cells):
        return False
    int_vals = [int(c) for c in num_cells]
    if any(v > 200 for v in int_vals):
        return False

    text_cells = [c for c in non_empty if not _is_pure_number_cell(c)]
    if not text_cells:
        return False

    r1_cells: list[str] | None = None
    if row1 is not None and len(row1) > 0:
        r1_cells = ["" if (v is None or pd.isna(v)) else str(v).strip() for v in row1]
        if r0[0] and r0[0].lower() == r1_cells[0].lower():
            return False
        m_cmp = min(len(r0), len(r1_cells))
        repeated_non_num = sum(
            1
            for i in range(m_cmp)
            if r0[i] and not _is_pure_number_cell(r0[i]) and r0[i].lower() == r1_cells[i].lower()
        )
        if repeated_non_num >= 2:
            return False

    if len(int_vals) >= 3 and all(b - a == 1 for a, b in zip(int_vals, int_vals[1:], strict=False)):
        return True

    if (
        len(int_vals) == 2
        and int_vals[1] - int_vals[0] == 1
        and bool(r0[0])
        and not _is_pure_number_cell(r0[0])
    ):
        return True

    if len(int_vals) == 1 and int_vals[0] <= 10:
        if r1_cells is not None:
            m_cmp = min(len(r0), len(r1_cells))
            if any(
                r0[i] and not _is_pure_number_cell(r0[i]) and r0[i].lower() == r1_cells[i].lower()
                for i in range(m_cmp)
            ):
                return False
        norm_tokens = {normalize_policy_col_name(c) for c in text_cells}
        if norm_tokens & _SEMANTIC_HEADER_TOKENS:
            return True

    return False


def _coarse_val_type(cell: str) -> str:
    s = cell.strip()
    if not s:
        return "empty"
    if _CENSUS_GEOID_RE.match(s):
        return "geoid"
    if _NOAA_STATION_RE.match(s):
        return "station"
    if _is_pure_number_cell(s):
        return "num"
    return "text"


def is_headerless_first_row(
    row0: Sequence[Any],
    row1: Sequence[Any] | None = None,
) -> bool:
    """Conservatively detect when ``row0`` is data rather than a column header row.

    Returns ``True`` when:
    - ``2 <= len(row0) <= 3``, ``row1`` is provided, col 0 is a Census GEOID
      (``^\\d{11,15}$`` or ``^\\d{5}$``), pure number (excluding distinct 4-digit year headers),
      or NOAA station token, and ``row1`` shares ``row0``'s column type signature; or
    - ``len(row0) >= 4`` (with at least 4 non-empty cells) and either ``>= 40%`` of ``row0``
      cells parse as pure numbers, or ``row0`` contains numeric cells whose positions match
      ``row1``'s numeric columns (alongside repeated literal code tokens).

    Guards against false positives on year-indexed column headers like
    ``County, State, 2018, 2020, 2022, 2024``.
    """
    r0 = ["" if (v is None or pd.isna(v)) else str(v).strip() for v in row0]
    if len(r0) < 2:
        return False

    r1: list[str] | None = None
    if row1 is not None:
        r1 = ["" if (v is None or pd.isna(v)) else str(v).strip() for v in row1]

    if len(r0) < 4:
        if r1 is None or len(r1) < 2 or not r0[0]:
            return False
        t0_first = _coarse_val_type(r0[0])
        if t0_first not in ("geoid", "num", "station"):
            return False
        num_cells_short = [c for c in r0 if _is_pure_number_cell(c)]
        if (
            num_cells_short
            and all(_is_year_header_token(c) for c in num_cells_short)
            and len(set(num_cells_short)) == len(num_cells_short)
        ):
            return False
        m_s = min(len(r0), len(r1))
        types0 = [_coarse_val_type(r0[i]) for i in range(m_s)]
        types1 = [_coarse_val_type(r1[i]) for i in range(m_s)]
        return types0[0] == types1[0] and all(
            a == b for a, b in zip(types0, types1, strict=True) if a != "empty" and b != "empty"
        )

    if r0[0] and _NUMBERED_FORM_ITEM_RE.match(r0[0]):
        if any(_is_pure_number_cell(c) and not _is_year_header_token(c) for c in r0[1:]):
            return True

    if sum(1 for c in r0 if c) < 4:
        return False

    num_flags0 = [_is_pure_number_cell(c) for c in r0]
    num_cells0 = [c for c, flag in zip(r0, num_flags0, strict=True) if flag]
    num_count0 = len(num_cells0)
    if num_count0 == 0:
        return False

    # Guard against year-column headers (e.g., County, State, 2018, 2020, 2022, 2024).
    all_distinct_years = all(_is_year_header_token(c) for c in num_cells0) and len(
        set(num_cells0)
    ) == len(num_cells0)
    if all_distinct_years:
        repeated_code_with_r1 = False
        if r1 is not None:
            m_y = min(len(r0), len(r1))
            repeated_code_with_r1 = any(
                r0[i] and not num_flags0[i] and r0[i] == r1[i] for i in range(m_y)
            )
        if not repeated_code_with_r1:
            return False

    if is_sequential_ordinal_header(r0, row1=r1):
        return False

    if (num_count0 / len(r0)) >= 0.40:
        return True

    if r1 is not None:
        m = min(len(r0), len(r1))
        if m >= 4:
            num_flags1 = [_is_pure_number_cell(r1[i]) for i in range(m)]
            r0_n = sum(num_flags0[:m])
            r1_n = sum(num_flags1)
            both_n = sum(1 for i in range(m) if num_flags0[i] and num_flags1[i])
            if r0_n >= 2 and r1_n >= 2 and both_n == r0_n and both_n >= max(2, int(0.75 * r1_n)):
                return True
            repeated_non_num = sum(
                1 for i in range(m) if r0[i] and not num_flags0[i] and r0[i] == r1[i]
            )
            if r0_n >= 1 and both_n == r0_n and repeated_non_num >= 2:
                return True

    return False


def _is_hidden_tar_member(member_name: str) -> bool:
    """Return True for macOS resource forks, ``__MACOSX/`` entries, or hidden dotfiles."""
    norm = member_name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    if any(p == "__MACOSX" for p in parts):
        return True
    base = parts[-1]
    return base.startswith(".") or base in ("Thumbs.db", "desktop.ini")


@dataclass(frozen=True)
class ExcelSheetRegionReceipt:
    """Structured Pytheas/Koci region accounting for a single Excel worksheet."""

    sheet_name: str
    role: Literal["data", "doc_sheet"]
    banner_rows: int
    header_rows: int
    footer_rows: int
    blank_rows: int
    raw_rows: int
    silver_rows: int
    col_count: int


def _cell_str(value: Any) -> str:
    """Return stripped cell string without float coercion (empty string for null)."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    return str(value).strip()


def _is_placeholder_cell(value: Any) -> bool:
    """Return True for empty cells or placeholder tokens like ``No Data`` / ``N/A`` / ``Null``."""
    s = _cell_str(value)
    return (not s) or (_PLACEHOLDER_CELL_RE.match(s) is not None)


def _is_banner_placeholder_cell(value: Any) -> bool:
    """Return True for empty/banner-padding cells (``No Data``, ``Unnamed:``), not ``None``."""
    s = _cell_str(value)
    return (not s) or (_BANNER_PLACEHOLDER_RE.match(s) is not None)


def is_placeholder_header(col: str) -> bool:
    """Return True when a normalized/raw column name is empty, ``no_data*``, or ``unnamed:*``."""
    s = str(col or "").strip()
    return (not s) or (_BANNER_PLACEHOLDER_RE.match(s) is not None)


def is_suspect_header_token(col: str) -> bool:
    """Return True for checksum hex headers, ``# SHA256`` comments, bare emails, or timestamps."""
    s = str(col or "").strip()
    if not s:
        return False
    return bool(
        _HEX64_HEADER_RE.match(s)
        or _SHA_COMMENT_HEADER_RE.match(s)
        or _EMAIL_HEADER_RE.match(s)
        or _GENERATED_TS_HEADER_RE.match(s)
    )


def detect_row0_header_inversion(
    data_cols: Sequence[str],
    row0: Sequence[Any] | None = None,
) -> bool:
    """Return True when banner/placeholder headers displaced real column names into Row 0."""
    if not data_cols:
        return False
    stripped = [str(c).strip() for c in data_cols]
    if all(_SYNTH_HEADER_RE.match(c) for c in stripped):
        return False
    no_data_cnt = sum(1 for c in stripped if _NO_DATA_HEADER_RE.match(c))
    if no_data_cnt >= 2:
        return True
    ph_flags = [is_placeholder_header(c) for c in stripped]
    ph_ratio = sum(1 for flag in ph_flags if flag) / len(stripped)
    if row0 is None or (ph_ratio < 0.40 and no_data_cnt == 0):
        return False
    r0 = [_cell_str(v) for v in row0]
    m = min(len(stripped), len(r0))
    filled_ph_text = sum(
        1
        for j in range(m)
        if ph_flags[j]
        and not _is_placeholder_cell(r0[j])
        and not _is_pure_number_cell(r0[j])
        and len(r0[j]) <= 60
    )
    r0_uniq_real = len(
        {
            r0[j].lower()
            for j in range(m)
            if not _is_placeholder_cell(r0[j]) and not _is_pure_number_cell(r0[j])
        }
    )
    hdr_uniq_real = len(
        {
            stripped[j].lower()
            for j in range(len(stripped))
            if not ph_flags[j] and not _is_pure_number_cell(stripped[j])
        }
    )
    return filled_ph_text >= 2 and r0_uniq_real >= max(3, hdr_uniq_real * 2)


def is_rla_audit_report(columns: Sequence[str], *, source_name: str = "") -> bool:
    """Return True when columns or filename identify a Risk-Limiting Audit report (never CVR)."""
    norm_cols = {normalize_policy_col_name(c) for c in columns if normalize_policy_col_name(c)}
    if len(norm_cols & _RLA_AUDIT_REPORT_COLS) >= 2:
        return True
    if source_name and _RLA_FILENAME_RE.search(source_name):
        if not (norm_cols & {"cast_vote_record", "cvr_number", "cvrnumber"}):
            return True
    return False


def strip_rla_ballot_serial_cols(df: pd.DataFrame) -> pd.DataFrame:
    """Drop ballot-serial identifier columns (e.g. ``imprinted_id``) from RLA audit reports."""
    drop = [c for c in df.columns if normalize_policy_col_name(c) in _RLA_BALLOT_SERIAL_COLS]
    if not drop:
        return df
    return df.drop(columns=drop)


def _is_multi_word_sheet_name(sheet_name: str) -> bool:
    return len(re.findall(r"[A-Za-z0-9]+", sheet_name)) >= 2


def classify_excel_sheet_role(
    sheet_name: str,
    raw_df: pd.DataFrame | None = None,
) -> Literal["data", "doc_sheet"]:
    """Classify an Excel worksheet as ``"data"`` or ``"doc_sheet"`` (Pytheas/Koci gate)."""
    name = str(sheet_name).strip()
    name_matches_doc = bool(_DOC_SHEET_NAME_RE.search(name))
    if name_matches_doc and not _is_multi_word_sheet_name(name):
        return "doc_sheet"
    if raw_df is None or raw_df.empty:
        return "doc_sheet" if name_matches_doc else "data"

    # Compute structural density over the first 40 rows for prose detection and
    # multi-word doc-name overrides (e.g. "Registration Sources" holding real tabular data).
    non_empty_rows: list[list[str]] = []
    populated_cols: set[int] = set()
    for i in range(min(len(raw_df), 40)):
        cells = [_cell_str(v) for v in raw_df.iloc[i].tolist()]
        if any(cells):
            non_empty_rows.append(cells)
            for j, c in enumerate(cells):
                if c:
                    populated_cols.add(j)

    all_vals = [c for r in non_empty_rows for c in r if c]
    if all_vals and not any(not _is_placeholder_cell(v) for v in all_vals):
        return "doc_sheet"
    avg_len = (sum(len(v) for v in all_vals) / float(len(all_vals))) if all_vals else 0.0
    num_count = sum(1 for v in all_vals if _is_pure_number_cell(v))

    if name_matches_doc:
        if (
            len(populated_cols) >= 3
            and len(non_empty_rows) >= 2
            and avg_len < 60.0
            and (num_count >= 1 or len(populated_cols) >= 4)
        ):
            return "data"
        return "doc_sheet"

    # Structural prose check: sheets with <= 2 populated columns and long prose sentences
    # (no numeric data columns) are documentation/notes sheets, not tabular datasets.
    if len(populated_cols) <= 2 and len(non_empty_rows) >= 3:
        if all_vals and avg_len >= 60.0 and num_count == 0:
            return "doc_sheet"

    # Sparse cover/title worksheets (e.g. a single header/timestamp line above centered title rows)
    # are documentation sheets, while preserving genuine 2-column key-value lookup tables.
    row_widths = [sum(1 for c in r if c) for r in non_empty_rows]
    if (
        1 <= len(non_empty_rows) <= 15
        and max(row_widths) <= 2
        and sum(1 for w in row_widths if w >= 2) <= 1
        and num_count <= 2
    ):
        return "doc_sheet"
    return "data"


def _is_subheader_like_row(cells: Sequence[str]) -> bool:
    """Return True when a row consists of header labels or standalone 4-digit years."""
    non_empty = [c for c in cells if c]
    if not non_empty:
        return False
    for c in non_empty:
        if _is_pure_number_cell(c) and not _is_year_header_token(c):
            return False
    return True


def detect_excel_header_span(
    raw_df: pd.DataFrame,
    header_start: int,
    *,
    max_span: int = 4,
) -> int:
    """Detect 1..``max_span`` merged/multi-level Excel header rows starting at ``header_start``.

    Merges a subsequent row ``r`` only when the preceding header level contains blank
    merged-cell slots filled by header-like tokens (text or 4-digit years) in ``r``, leaving
    at least one non-empty data row below the collapsed header.
    """
    if raw_df.empty or header_start < 0 or header_start >= len(raw_df) - 1:
        return 1

    def _row_cells(idx: int) -> list[str]:
        return [_cell_str(v) for v in raw_df.iloc[idx].tolist()]

    def _has_non_empty_after(idx: int) -> bool:
        for k in range(idx + 1, min(len(raw_df), idx + 5)):
            if any(_row_cells(k)):
                return True
        return False

    top = _row_cells(header_start)
    top_non_empty = [i for i, c in enumerate(top) if c]
    if not top_non_empty:
        return 1

    # Track forward-filled occupied slots vs explicitly blank merged continuation slots.
    prev_cells = top
    span = 1
    limit = min(len(raw_df), header_start + max(1, int(max_span)))
    for next_idx in range(header_start + 1, limit):
        if not _has_non_empty_after(next_idx):
            break
        cand = _row_cells(next_idx)
        if not any(cand):
            break
        if not _is_subheader_like_row(cand):
            break
        # Must fill at least one column that was blank in the preceding header row (merged parent)
        # while avoiding merging normal single-row all-text data rows.
        fills_parent_blank = any(
            (not prev_cells[j]) and bool(cand[j]) for j in range(min(len(prev_cells), len(cand)))
        )
        if not fills_parent_blank:
            break
        # Ensure at least one row below cand differs in structure (e.g. contains non-year numeric
        # values, FIPS codes, or higher fill ratio) so we don't swallow an actual data row.
        below_idx = next(
            (k for k in range(next_idx + 1, min(len(raw_df), next_idx + 4)) if any(_row_cells(k))),
            None,
        )
        if below_idx is None:
            break
        below = _row_cells(below_idx)
        cand_non_empty = sum(1 for c in cand if c)
        below_non_empty = sum(1 for c in below if c)
        prev_non_empty_idx = [j for j, c in enumerate(prev_cells) if c]
        below_has_data_num = any(
            _is_pure_number_cell(c) and not _is_year_header_token(c) for c in below if c
        )
        parent_fans_out = (
            len(prev_non_empty_idx) >= 2
            and cand_non_empty > len(prev_non_empty_idx)
            and not (len(prev_non_empty_idx) == 2 and prev_non_empty_idx == [0, 1])
        )
        if not (below_has_data_num or below_non_empty > cand_non_empty or parent_fans_out):
            break
        span += 1
        prev_cells = cand

    return span


def _forward_fill_group_row(cells: Sequence[str], active_mask: Sequence[bool]) -> list[str]:
    """Forward-fill merged header labels across blank continuation slots that have sub-headers."""
    out: list[str] = []
    last = ""
    for j, raw in enumerate(cells):
        val = raw.strip()
        if val:
            last = val
            out.append(val)
        elif last and j < len(active_mask) and active_mask[j]:
            out.append(last)
        else:
            out.append("")
    return out


def collapse_excel_header_rows(
    raw_df: pd.DataFrame,
    header_start: int,
    header_span: int,
) -> list[str]:
    """Collapse ``1..header_span`` Excel header rows into deduplicated flat column names."""
    if header_span <= 1:
        return _dedupe_excel_header_names(raw_df.iloc[header_start].tolist())

    n_cols = raw_df.shape[1]
    levels: list[list[str]] = [
        [_cell_str(v) for v in raw_df.iloc[r].tolist()]
        for r in range(header_start, header_start + header_span)
    ]
    # A column is active under level i if any lower level has a non-empty cell in that column.
    filled_levels: list[list[str]] = []
    for i, lvl in enumerate(levels):
        if i < len(levels) - 1:
            active_mask = [
                any(bool(levels[k][j]) for k in range(i + 1, len(levels))) for j in range(n_cols)
            ]
            filled_levels.append(_forward_fill_group_row(lvl, active_mask))
        else:
            filled_levels.append(lvl)

    combined: list[str] = []
    for j in range(n_cols):
        parts: list[str] = []
        for lvl in filled_levels:
            tok = lvl[j] if j < len(lvl) else ""
            if tok and (not parts or parts[-1].lower() != tok.lower()):
                parts.append(tok)
        combined.append(" - ".join(parts))
    return _dedupe_excel_header_names(combined)


def _is_excel_footer_row(cells: Sequence[str], *, table_width: int) -> bool:
    """Return True when a trailing Excel row is a total summary or footnote/source line."""
    non_empty = [c.strip() for c in cells if c.strip()]
    if not non_empty:
        return False
    first = non_empty[0]
    if _FOOTER_TOTAL_RE.match(first):
        return True
    sparse_threshold = 2 if table_width >= 4 else 1
    if len(non_empty) <= sparse_threshold:
        if _FOOTER_NOTE_RE.match(first):
            return True
        if len(non_empty) == 1 and len(first) > 80 and table_width >= 2:
            return True
    return False


def trim_excel_footer_rows(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Trim contiguous trailing total/footnote rows from the bottom of an Excel DataFrame."""
    if df.empty:
        return df, 0
    width = df.shape[1]
    cut = len(df)
    while cut > 0:
        row_cells = [_cell_str(v) for v in df.iloc[cut - 1].tolist()]
        if _is_excel_footer_row(row_cells, table_width=width):
            cut -= 1
        else:
            break
    dropped = len(df) - cut
    if dropped == 0:
        return df, 0
    return df.iloc[:cut].reset_index(drop=True), dropped


def group_excel_sheets_by_schema(
    sheets: dict[str, pd.DataFrame],
) -> dict[tuple[str, ...], dict[str, pd.DataFrame]]:
    """Group Excel sheets by exact column tuple so mismatched schemas are never concatenated."""
    groups: dict[tuple[str, ...], dict[str, pd.DataFrame]] = {}
    for sname, sdf in sheets.items():
        sig = tuple(str(c) for c in sdf.columns)
        groups.setdefault(sig, {})[sname] = sdf
    return groups


_NON_TABULAR_TEXT_HEADER_PREFIXES: tuple[str, ...] = (
    "\\section",
    "\\subsection",
    "<!doctype",
    "<html",
    "mime-version:",
    "content-type:",
    "snapshot-content-location:",
    "-----begin ",
)


def _looks_like_non_tabular_text_header(stripped: str) -> bool:
    """Return True when leading non-whitespace text indicates MIME, HTML, LaTeX, or PEM."""
    low = stripped.lower()
    if low.startswith(_NON_TABULAR_TEXT_HEADER_PREFIXES):
        return True
    if low.startswith("from:"):
        head = low[:2048]
        return low.startswith("from: <") or any(
            tok in head for tok in ("\nmime-version:", "\ncontent-type:", "\nsubject:", "\ndate:")
        )
    return False


def _looks_like_delimited_text_bytes(raw: bytes) -> bool:
    """Sniff the first 4 KiB for valid UTF-8/UTF-16/latin-1 multi-line delimited content."""
    head = raw[:4096]
    if not head.strip():
        return False
    if head.startswith(_BINARY_MAGIC_PREFIXES):
        return False
    try:
        text = decode_text_bytes(head)
    except ValueError:
        return False
    if text and (len(_CTRL_CHAR_RE.findall(text)) / len(text)) > 0.01:
        return False

    stripped = text.lstrip()
    if stripped.startswith(("{", "[", "<")) or _looks_like_non_tabular_text_header(stripped):
        return False

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(raw) > 4096 and not head.endswith((b"\n", b"\r")) and len(lines) > 2:
        lines = lines[:-1]
    if len(lines) < 2:
        return False

    sample_lines = lines[:10]
    for delim in (",", "\t", "|"):
        counts: list[int] = []
        for ln in sample_lines:
            if delim not in ln:
                counts.append(1)
                continue
            try:
                counts.append(len(next(csv.reader([ln], delimiter=delim))))
            except csv.Error:
                counts.append(0)
        ge2 = [c for c in counts if c >= 2]
        if len(ge2) < 2:
            continue
        _, mode_n = Counter(ge2).most_common(1)[0]
        if mode_n >= 2 and mode_n >= (len(sample_lines) / 2.0):
            return True
    return False


def _is_parent_merged_header_row(prev: Sequence[str], curr: Sequence[str]) -> bool:
    """Return True when ``prev`` is a merged parent header row spanning slots over ``curr``."""
    prev_non_empty = [j for j, c in enumerate(prev) if c]
    if len(prev_non_empty) < 2:
        return False
    if not _is_subheader_like_row(prev):
        return False
    if any(prev[j].endswith(":") for j in prev_non_empty):
        return False
    # Reject 2-cell left-aligned metadata banners like ["State", "Virginia", "", ""].
    if len(prev_non_empty) == 2 and prev_non_empty == [0, 1]:
        return False
    width = min(len(prev), len(curr))
    fills_parent_blank = any((not prev[j]) and bool(curr[j]) for j in range(width))
    if not fills_parent_blank:
        return False
    # Require at least one parent label spanning into a blank right-neighbor subheader slot.
    return any(
        prev[j] and (j + 1 < width) and (not prev[j + 1]) and curr[j + 1] for j in range(width)
    )


def detect_excel_header_row(raw_df: pd.DataFrame, *, max_scan_rows: int = 25) -> int:
    """Detect the true table header row in a raw (``header=None``) Excel sheet.

    Scans up to ``max_scan_rows`` rows, skipping leading blank rows and title/placeholder
    banner rows (including ``"No Data"``-padded banners) when a subsequent row has higher
    real header density/uniqueness. Walks upward 1..2 rows to retain genuine multi-level
    merged parent headers while rejecting placeholder banners.
    """
    if raw_df.empty:
        return 0
    n_scan = min(int(max_scan_rows), len(raw_df))
    # Tuple per row:
    # (any_non_empty, n_real_non_empty, n_real_text, n_unique_real_text, n_numeric, ph_ratio)
    stats: list[tuple[int, int, int, int, int, float]] = []
    for i in range(n_scan):
        cells = [_cell_str(v) for v in raw_df.iloc[i].tolist()]
        non_empty_all = [c for c in cells if c]
        real_non_empty = [c for c in non_empty_all if not _is_banner_placeholder_cell(c)]
        real_text = [c for c in real_non_empty if not _is_pure_number_cell(c)]
        n_real_non_empty = len(real_non_empty)
        n_real_text = len(real_text)
        n_unique_real_text = len({c.lower() for c in real_text})
        n_numeric = n_real_non_empty - n_real_text
        ph_in_pop = len(non_empty_all) - n_real_non_empty
        ph_ratio = (ph_in_pop / float(len(non_empty_all))) if non_empty_all else 1.0
        stats.append(
            (
                len(non_empty_all),
                n_real_non_empty,
                n_real_text,
                n_unique_real_text,
                n_numeric,
                ph_ratio,
            )
        )

    first_non_blank = next((i for i, st in enumerate(stats) if st[0] > 0), None)
    if first_non_blank is None:
        return 0
    if raw_df.shape[1] <= 1 or first_non_blank >= len(raw_df) - 1:
        return first_non_blank

    candidate_end = min(n_scan, max(18, int(max_scan_rows)))
    if first_non_blank >= candidate_end:
        return first_non_blank
    max_real_text = max(stats[i][2] for i in range(first_non_blank, candidate_end))
    max_unique_real_text = max(stats[i][3] for i in range(first_non_blank, candidate_end))
    _, first_real_non_empty, first_real_text, first_uniq_real, _, first_ph_ratio = stats[
        first_non_blank
    ]

    is_sparse_banner = (
        (first_real_non_empty <= 1 and max_real_text >= 2)
        or (first_real_text > 0 and max_real_text >= (2 * first_real_text) and max_real_text >= 2)
        or (
            first_uniq_real <= 2
            and max_unique_real_text >= (3 * max(first_uniq_real, 1))
            and max_unique_real_text >= 3
        )
        or (first_ph_ratio >= 0.40 and max_unique_real_text >= 2)
    )
    if not is_sparse_banner:
        return first_non_blank

    def _is_banner_cand(i: int) -> bool:
        _, _, r_txt, r_uniq, _, _ = stats[i]
        return r_txt >= 2 and (
            r_txt >= 2 * max(first_real_text, 1)
            or first_real_non_empty <= 1
            or r_uniq >= 3 * max(first_uniq_real, 1)
            or (first_ph_ratio >= 0.40 and r_uniq >= 2)
        )

    last_row_idx = len(raw_df) - 1
    candidates = [
        i for i in range(first_non_blank, candidate_end) if _is_banner_cand(i) and i < last_row_idx
    ]
    if not candidates:
        candidates = [i for i in range(first_non_blank, candidate_end) if _is_banner_cand(i)]
    if not candidates:
        return first_non_blank

    hdr_idx = max(
        candidates,
        key=lambda i: (stats[i][3], stats[i][2], -stats[i][4], -i),
    )

    # Walk upward 1..2 rows so merged parent headers (>= 2 aligned/spanning labels)
    # are retained without walking back onto "No Data" placeholder banners.
    for _ in range(2):
        if hdr_idx <= 0:
            break
        if hdr_idx - 1 < len(stats):
            _, _, prev_real_txt, _, _, prev_ph_ratio = stats[hdr_idx - 1]
            if prev_real_txt <= 1 or prev_ph_ratio >= 0.40:
                break
        prev_cells = [_cell_str(v) for v in raw_df.iloc[hdr_idx - 1].tolist()]
        curr_cells = [_cell_str(v) for v in raw_df.iloc[hdr_idx].tolist()]
        if _is_parent_merged_header_row(prev_cells, curr_cells):
            hdr_idx -= 1
        else:
            break
    return hdr_idx


def _dedupe_excel_header_names(raw_row: Sequence[Any]) -> list[str]:
    used: set[str] = set()
    cols: list[str] = []
    for idx, val in enumerate(raw_row):
        base = "" if pd.isna(val) else str(val).strip()
        if not base:
            base = f"Unnamed: {idx}"
        cand = base
        if cand in used:
            n = 1
            while f"{base}.{n}" in used:
                n += 1
            cand = f"{base}.{n}"
        used.add(cand)
        cols.append(cand)
    return cols


def _is_excel_headerless_form_row(
    hdr_cells: Sequence[str],
    next_cells: Sequence[str] | None,
) -> bool:
    """Detect headerless numbered-form Excel sheets (e.g. AR ballot disposition ``1), 895``)."""
    first = hdr_cells[0].strip() if hdr_cells else ""
    if first and _NUMBERED_FORM_ITEM_RE.match(first):
        next_first = next_cells[0].strip() if next_cells else ""
        if next_first and _NUMBERED_FORM_ITEM_RE.match(next_first):
            return True
        if any(_is_pure_number_cell(c) and not _is_year_header_token(c) for c in hdr_cells if c):
            return True
    if (
        next_cells is not None
        and len(hdr_cells) >= 4
        and sum(1 for c in hdr_cells if c) == 3
        and not any(c.strip().lower() in _SEMANTIC_HEADER_TOKENS for c in hdr_cells if c)
    ):
        m_3 = min(len(hdr_cells), len(next_cells))
        has_repeated_literal = any(
            hdr_cells[i]
            and not _is_pure_number_cell(hdr_cells[i])
            and not _is_placeholder_cell(hdr_cells[i])
            and hdr_cells[i] == next_cells[i]
            for i in range(m_3)
        )
        has_matched_non_year_num = any(
            _is_pure_number_cell(hdr_cells[k])
            and not _is_year_header_token(hdr_cells[k])
            and _is_pure_number_cell(next_cells[k])
            and not _is_year_header_token(next_cells[k])
            for k in range(m_3)
        )
        if has_repeated_literal and has_matched_non_year_num:
            return True
    return is_headerless_first_row(hdr_cells, row1=next_cells)


def _normalize_excel_sheet_with_stats(
    raw_df: pd.DataFrame,
    *,
    sheet_name: str = "",
) -> tuple[pd.DataFrame, ExcelSheetRegionReceipt]:
    """Slice a ``header=None, dtype=str`` Excel sheet into data + Pytheas/Koci region receipt."""
    if raw_df.empty:
        return (
            pd.DataFrame(),
            ExcelSheetRegionReceipt(
                sheet_name=sheet_name,
                role="data",
                banner_rows=0,
                header_rows=0,
                footer_rows=0,
                blank_rows=0,
                raw_rows=0,
                silver_rows=0,
                col_count=0,
            ),
        )
    hdr_idx = detect_excel_header_row(raw_df)
    if hdr_idx >= len(raw_df) - 1:
        return (
            pd.DataFrame(),
            ExcelSheetRegionReceipt(
                sheet_name=sheet_name,
                role="data",
                banner_rows=hdr_idx,
                header_rows=1,
                footer_rows=0,
                blank_rows=0,
                raw_rows=0,
                silver_rows=0,
                col_count=int(raw_df.shape[1]),
            ),
        )

    hdr_cells = [_cell_str(v) for v in raw_df.iloc[hdr_idx].tolist()]
    next_non_blank_idx = next(
        (
            k
            for k in range(hdr_idx + 1, min(len(raw_df), hdr_idx + 10))
            if any(_cell_str(v) for v in raw_df.iloc[k].tolist())
        ),
        None,
    )
    next_cells = (
        [_cell_str(v) for v in raw_df.iloc[next_non_blank_idx].tolist()]
        if next_non_blank_idx is not None
        else None
    )
    if _is_excel_headerless_form_row(hdr_cells, next_cells):
        hdr_span = 0
        cols = [f"col_{i}" for i in range(int(raw_df.shape[1]))]
        raw_body = raw_df.iloc[hdr_idx:].copy()
    else:
        hdr_span = detect_excel_header_span(raw_df, hdr_idx)
        cols = collapse_excel_header_rows(raw_df, hdr_idx, hdr_span)
        raw_body = raw_df.iloc[hdr_idx + hdr_span :].copy()
    raw_body.columns = cols
    raw_body_len = len(raw_body)

    # Drop completely empty rows (e.g. blank separator rows right below merged headers).
    non_blank_mask = raw_body.apply(
        lambda row: any(_cell_str(v) != "" for v in row),
        axis=1,
    )
    blank_rows = int((~non_blank_mask).sum())
    data = raw_body.loc[non_blank_mask].reset_index(drop=True)
    if data.empty:
        return (
            data,
            ExcelSheetRegionReceipt(
                sheet_name=sheet_name,
                role="data",
                banner_rows=hdr_idx,
                header_rows=hdr_span,
                footer_rows=0,
                blank_rows=blank_rows,
                raw_rows=raw_body_len,
                silver_rows=0,
                col_count=len(cols),
            ),
        )

    # Drop phantom Unnamed, "No Data", or Excel ColumnN columns holding only blanks/spacers.
    keep_cols: list[str] = []
    for col in data.columns:
        col_s = str(col).strip()
        if (
            col_s.startswith("Unnamed:")
            or _NO_DATA_HEADER_RE.match(col_s)
            or _PHANTOM_EXCEL_COL_RE.match(col_s)
        ):
            vals = [_cell_str(v) for v in data[col].tolist()]
            if not any(
                v and not _is_placeholder_cell(v) and not _ASTERISK_SPACER_RE.match(v) for v in vals
            ):
                continue
        keep_cols.append(col)
    if keep_cols and len(keep_cols) < len(data.columns):
        data = data.loc[:, keep_cols]

    data, footer_rows = trim_excel_footer_rows(data)
    data = unwrap_dataframe_formula_literals(data)
    orphan_dropped = 0
    if not data.empty:
        data, orphan_dropped = drop_orphan_partial_footer_rows(data)
        data = annotate_early_voting_row_grain(data)
    receipt = ExcelSheetRegionReceipt(
        sheet_name=sheet_name,
        role="data",
        banner_rows=hdr_idx,
        header_rows=hdr_span,
        footer_rows=footer_rows + orphan_dropped,
        blank_rows=blank_rows,
        raw_rows=raw_body_len,
        silver_rows=len(data),
        col_count=int(data.shape[1]),
    )
    return data, receipt


def _normalize_excel_sheet_df(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Slice a ``header=None`` Excel sheet at its detected header row and drop blank rows."""
    data, _ = _normalize_excel_sheet_with_stats(raw_df)
    return data


def subtotal_row_mask(series: pd.Series, col_name: str) -> pd.Series:
    """Return boolean mask of subtotal/aggregate rows for a key column."""
    col_str = str(col_name)
    norm = series.fillna("").astype(str).str.strip().str.lower()
    mask = norm.isin(_SUBTOTAL_EXACT)
    if _DIM_COL_NAME_RE.search(col_str):
        mask = (
            mask
            | norm.str.startswith("total ")
            | norm.str.endswith(" - total")
            | norm.str.endswith(" - totals")
        )
    if col_str.lower().strip() == "precinct":
        mask = mask | norm.eq("cumulative")
    return mask.fillna(False).astype(bool)


def drop_subtotal_rows(df: pd.DataFrame, *, key_col: str | None = None) -> tuple[pd.DataFrame, int]:
    """Remove trailing/inline aggregate subtotal rows cleanly while returning count removed.

    Always trims exact subtotal labels (``"total"``, ``"totals"``, ``"grand total"``,
    ``"subtotal"``, ``"county total"``, ``"state total"``). Only strips ``startswith("total ")``
    and ``" - total"``/``" - totals"`` suffixes when the key column header looks like a
    dimension (not metric/codebook labels such as ``"Total Population"``). Strips exact
    ``"cumulative"`` only when the key column is literally ``"precinct"``.
    """
    if df.empty:
        return df, 0
    col = key_col if key_col and key_col in df.columns else df.columns[0]
    mask = subtotal_row_mask(df[col], str(col))
    dropped = int(mask.sum())
    if dropped == 0:
        return df, 0
    return df.loc[~mask].reset_index(drop=True), dropped


def read_excel_workbook_calamine(
    path: Path,
    *,
    sheets: Sequence[str] | None = None,
    skip_empty_sheets: bool = True,
    detect_header: bool = True,
    include_doc_sheets: bool = False,
    receipt_out: dict[str, Any] | None = None,
) -> dict[str, pd.DataFrame]:
    """Read workbook sheets strictly via ``python-calamine`` with explicit ``dtype=str``.

    Preserves leading-zero FIPS codes (e.g. ``'01001'``) and date strings without float/serial
    mangling. Classifies and separates documentation/overview/codebook/notes/README sheets
    (``doc_sheet``) from ``data`` sheets, trims title banners, collapses 2-4 row merged headers,
    trims trailing total/footnote rows, and optionally populates ``receipt_out``.
    """
    available = list_excel_sheets_calamine(path)
    targets = list(sheets) if sheets is not None else available
    out: dict[str, pd.DataFrame] = {}
    doc_sheets_skipped: list[str] = []
    sheet_receipts: list[dict[str, Any]] = []
    total_banner = 0
    total_header = 0
    total_footer = 0
    total_blank = 0

    for sname in targets:
        if sname not in available:
            continue
        if (
            not include_doc_sheets
            and not _is_multi_word_sheet_name(sname)
            and classify_excel_sheet_role(sname) == "doc_sheet"
        ):
            doc_sheets_skipped.append(sname)
            sheet_receipts.append(
                asdict(
                    ExcelSheetRegionReceipt(
                        sheet_name=sname,
                        role="doc_sheet",
                        banner_rows=0,
                        header_rows=0,
                        footer_rows=0,
                        blank_rows=0,
                        raw_rows=0,
                        silver_rows=0,
                        col_count=0,
                    )
                )
            )
            continue

        if detect_header:
            raw_df = read_excel_calamine(path, sheet_name=sname, header=None, dtype=str)
            if not include_doc_sheets and classify_excel_sheet_role(sname, raw_df) == "doc_sheet":
                doc_sheets_skipped.append(sname)
                sheet_receipts.append(
                    asdict(
                        ExcelSheetRegionReceipt(
                            sheet_name=sname,
                            role="doc_sheet",
                            banner_rows=0,
                            header_rows=0,
                            footer_rows=0,
                            blank_rows=0,
                            raw_rows=len(raw_df),
                            silver_rows=0,
                            col_count=int(raw_df.shape[1]),
                        )
                    )
                )
                continue
            df, srec = _normalize_excel_sheet_with_stats(raw_df, sheet_name=sname)
        else:
            df = read_excel_calamine(path, sheet_name=sname, dtype=str)
            orphan_dropped = 0
            if not df.empty:
                df, orphan_dropped = drop_orphan_partial_footer_rows(df)
                df = annotate_early_voting_row_grain(df)
            srec = ExcelSheetRegionReceipt(
                sheet_name=sname,
                role="data",
                banner_rows=0,
                header_rows=1,
                footer_rows=orphan_dropped,
                blank_rows=0,
                raw_rows=len(df) + orphan_dropped,
                silver_rows=len(df),
                col_count=int(df.shape[1]),
            )

        sheet_receipts.append(asdict(srec))
        total_banner += srec.banner_rows
        total_header += srec.header_rows
        total_footer += srec.footer_rows
        total_blank += srec.blank_rows

        if skip_empty_sheets and df.empty:
            continue
        out[sname] = df

    if receipt_out is not None:
        receipt_out.clear()
        receipt_out.update(
            {
                "banner_rows": total_banner,
                "header_rows": total_header,
                "footer_rows": total_footer,
                "blank_rows": total_blank,
                "doc_sheets_skipped": doc_sheets_skipped,
                "sheets": sheet_receipts,
            }
        )
    return out


def read_excel_workbook_with_receipts(
    path: Path,
    *,
    sheets: Sequence[str] | None = None,
    skip_empty_sheets: bool = True,
    detect_header: bool = True,
    include_doc_sheets: bool = False,
) -> tuple[dict[str, pd.DataFrame], dict[str, Any]]:
    """Read Excel workbook via calamine (``dtype=str``) and return ``(sheets, region_receipt)``."""
    receipt: dict[str, Any] = {}
    parsed = read_excel_workbook_calamine(
        path,
        sheets=sheets,
        skip_empty_sheets=skip_empty_sheets,
        detect_header=detect_header,
        include_doc_sheets=include_doc_sheets,
        receipt_out=receipt,
    )
    return parsed, receipt


parse_excel_workbook_tabular = read_excel_workbook_calamine


def split_arlo_sections(text: str) -> list[tuple[str, str]]:
    """Split an Arlo ``######## SECTION ########`` multi-section CSV into named sections."""
    sections: list[tuple[str, str]] = []
    cur_name = "section_0"
    cur_lines: list[str] = []
    found_banner = False

    for line in text.splitlines():
        m_full = _ARLO_BANNER_RE.match(line)
        m_pref = _ARLO_PREFIX_RE.match(line) if m_full is None else None
        if m_full is not None or m_pref is not None:
            if cur_lines and any(ln.strip() for ln in cur_lines):
                sections.append((cur_name, "\n".join(cur_lines)))
            raw_name = (m_full.group(1) if m_full is not None else m_pref.group(1)).strip()
            clean_name = re.sub(r"[^A-Za-z0-9_\-]+", "_", raw_name).strip("_")
            cur_name = clean_name or f"section_{len(sections)}"
            cur_lines = []
            found_banner = True
        else:
            cur_lines.append(line)

    if cur_lines and any(ln.strip() for ln in cur_lines):
        sections.append((cur_name, "\n".join(cur_lines)))
    if not found_banner and not sections and text.strip():
        sections.append(("section_0", text))
    return sections


_LEADING_HASH_HEADER_RE = re.compile(r'^#+(?:\s*"([A-Za-z_][^"]*)"|([A-Za-z_][A-Za-z0-9_.\-]*))$')
_PARQUET_FORBIDDEN_CVR_COLS: frozenset[str] = frozenset(
    {
        "cvr_guid",
        "cvr_number",
        "cvrnumber",
        "cvr_id",
        "cast_vote_record",
        "cast_vote_record_id",
        "tabulator_cvr",
        "tabulator_num",
        "tabulatornum",
        "imprinted_id",
        "imprintedid",
        "ballot_serial",
        "ballot_sequence",
        "record_id_ballot",
        "unique_voting_identifier",
        "voting_session_identifier",
        "ballot_internal_uuid",
        "original_ballot_exception",
        "remaining_ballot_exception",
    }
)
_PARQUET_SHEET_ID_COOCCUR_COLS: frozenset[str] = frozenset(
    {
        "vote_mode",
        "contest_code",
        "option_code",
        "marks",
        "batch_sequence",
        "precinct_split",
    }
)
_PARQUET_BALLOT_ID_COOCCUR_COLS: frozenset[str] = frozenset(
    {
        "ballot_style",
        "ballot_style_id",
        "precinct_id",
        "tabulator",
        "batch",
        "choice_1_1",
        "contest",
        "contest_name",
        "choice",
        "candidate",
        "selection",
        "precinct",
        "counting_group",
        "tabulator_num",
        "batch_id",
    }
)
_SUBHEADER_REJECT_EXACT: frozenset[str] = frozenset(
    {"total", "totals", "subtotal", "grand total", "n/a", "-"}
)
_SUBHEADER_REJECT_SUB_RE = re.compile(
    r"\b(?:totals?|subtotals?|grand\s+total)\b|[%$]",
    re.IGNORECASE,
)


def _has_subheader_reject_marker(val: str) -> bool:
    s = val.strip().lower()
    if not s:
        return False
    return s in _SUBHEADER_REJECT_EXACT or bool(_SUBHEADER_REJECT_SUB_RE.search(s))


def strip_leading_hash_header(col: str) -> str:
    """Strip comment-style leading ``#`` before an identifier/quote on column 0.

    Turns e.g. ``#"Precinct_Name"`` or ``#Precinct_Name`` into ``Precinct_Name`` while
    leaving genuine hash headers such as ``#``, ``#1``, or ``# of Votes`` intact.
    """
    s = str(col).strip()
    m = _LEADING_HASH_HEADER_RE.match(s)
    if m is None:
        return s
    return (m.group(1) or m.group(2) or s).strip()


def _make_unique_col_names(cols: Sequence[str]) -> list[str]:
    used: set[str] = set()
    out: list[str] = []
    for idx, c in enumerate(cols):
        cleaned = strip_leading_hash_header(c) if idx == 0 else c.strip()
        base = cleaned if cleaned else f"col_{idx}"
        cand = base
        if cand in used:
            n = 1
            while f"{base}.{n}" in used:
                n += 1
            cand = f"{base}.{n}"
        used.add(cand)
        out.append(cand)
    return out


def repair_unquoted_interior_commas(
    row: list[str],
    col_names: Sequence[str],
) -> list[str] | None:
    """Deterministically repair known unquoted interior-comma rows without dropping data.

    Supports:
    - 7-column ``(..., address, city, state, zip)`` rows split to width 8 where the final 3
      fields confirm ``CITY, ST, ZIP`` (merges ``row[3] + ',' + row[4]``).
    - 6-column ``(county_code, county_name, precinct_code, precinct_name, polling_location,
      polling_location_address)`` rows split to width 7 or 8 where the final field ends with
      ``ST ZIP`` (merges ``Ward``/``Box`` continuations into ``precinct_name`` and remaining
      interior parts into ``polling_location``).
    """
    expected = len(col_names)
    got = len(row)
    if got <= expected:
        return None
    norm_cols = [normalize_policy_col_name(c) for c in col_names]

    if (
        expected == 7
        and got == 8
        and norm_cols[-4:] == ["address", "city", "state", "zip"]
        and row[5].strip()
        and _US_STATE_2_RE.match(row[6].strip())
        and _US_ZIP_RE.match(row[7].strip())
    ):
        return [*row[:3], f"{row[3]},{row[4]}", *row[5:]]

    if (
        expected == 6
        and got in (7, 8)
        and norm_cols
        == [
            "county_code",
            "county_name",
            "precinct_code",
            "precinct_name",
            "polling_location",
            "polling_location_address",
        ]
        and _STATE_ZIP_TAIL_RE.search(row[-1])
    ):
        interior = row[3:-1]
        precinct_parts = [interior[0]]
        pos = 1
        # Keep at least one part for polling_location.
        while pos < len(interior) - 1 and _SC_PRECINCT_CONT_RE.match(interior[pos]):
            precinct_parts.append(interior[pos])
            pos += 1
        loc_parts = interior[pos:]
        if not loc_parts:
            return None
        repaired = [
            row[0],
            row[1],
            row[2],
            ",".join(precinct_parts),
            ",".join(loc_parts),
            row[-1],
        ]
        return repaired if len(repaired) == 6 else None

    return None


def _is_multipage_electionware_report(
    text: str,
    non_blank_rows: Sequence[Sequence[str]],
) -> bool:
    if len(non_blank_rows) < 10:
        return False
    widths = {len(r) for r in non_blank_rows}
    if len(widths) != 2:
        return False
    min_w, max_w = min(widths), max(widths)
    if min_w < 4 or max_w <= min_w:
        return False
    first_cell = (non_blank_rows[0][0] if non_blank_rows[0] else "").strip().lower()
    if "summary results report" not in first_cell:
        return False
    return "report generated with electionware" in text.lower()


_CVR_MEMBER_BASENAME_RE = re.compile(
    r"(?:cvr_?export|vote_?cast_?record|cast_?vote_?record)",
    re.IGNORECASE,
)


def _is_cvr_member_name_or_cols(
    member_name: str,
    columns: Sequence[Any],
    *,
    sheet_name: str = "",
) -> bool:
    """Return True when a tar member (CSV/Excel) is a ballot-level CVR export."""
    base = member_name.replace("\\", "/").rsplit("/", 1)[-1]
    if _CVR_MEMBER_BASENAME_RE.search(base):
        return True
    if sheet_name.strip().lower() == "marked sheet":
        return True
    col_norm = {normalize_policy_col_name(c) for c in columns}
    if col_norm & _PARQUET_FORBIDDEN_CVR_COLS:
        return True
    if "ballot_id" in col_norm and (col_norm & _PARQUET_BALLOT_ID_COOCCUR_COLS):
        return True
    if "sheet_id" in col_norm and (col_norm & _PARQUET_SHEET_ID_COOCCUR_COLS):
        return True
    return False


def _is_empty_cell_value(val: Any) -> bool:
    if val is None or val is pd.NA:
        return True
    if isinstance(val, float) and pd.isna(val):
        return True
    return str(val).strip() == ""


def _resolve_multigrain_ev_columns(columns: Sequence[Any]) -> tuple[str, str, str] | None:
    """Return ``(juris_col, poll_col, election_col)`` if schema resembles an EV totals sheet."""
    norm_to_orig: dict[str, str] = {}
    for c in columns:
        orig = str(c)
        if orig.startswith("_source_"):
            continue
        norm = normalize_policy_col_name(orig)
        if norm and norm not in norm_to_orig:
            norm_to_orig[norm] = orig
    juris_col = next(
        (norm_to_orig[k] for k in ("jurisdiction", "county", "county_name") if k in norm_to_orig),
        "",
    )
    poll_col = next(
        (
            norm_to_orig[k]
            for k in (
                "poll_place",
                "polling_place",
                "polling_location",
                "early_voting_site",
                "site_name",
                "ev_site",
            )
            if k in norm_to_orig
        ),
        "",
    )
    if not juris_col or not poll_col:
        return None
    elec_col = next(
        (norm_to_orig[k] for k in ("election_name", "election") if k in norm_to_orig),
        "",
    )
    return juris_col, poll_col, elec_col


_US_STATE_NAMES_LOWER: frozenset[str] = frozenset(
    {
        "alabama",
        "alaska",
        "arizona",
        "arkansas",
        "california",
        "colorado",
        "connecticut",
        "delaware",
        "district of columbia",
        "florida",
        "georgia",
        "hawaii",
        "idaho",
        "illinois",
        "indiana",
        "iowa",
        "kansas",
        "kentucky",
        "louisiana",
        "maine",
        "maryland",
        "massachusetts",
        "michigan",
        "minnesota",
        "mississippi",
        "missouri",
        "montana",
        "nebraska",
        "nevada",
        "new hampshire",
        "new jersey",
        "new mexico",
        "new york",
        "north carolina",
        "north dakota",
        "ohio",
        "oklahoma",
        "oregon",
        "pennsylvania",
        "rhode island",
        "south carolina",
        "south dakota",
        "tennessee",
        "texas",
        "utah",
        "vermont",
        "virginia",
        "washington",
        "west virginia",
        "wisconsin",
        "wyoming",
    }
)


def _parse_numeric_total(val: Any) -> float | None:
    if _is_empty_cell_value(val):
        return None
    s = str(val).strip().replace(",", "")
    if not _PURE_NUMBER_RE.match(s):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def detect_early_voting_multigrain(df: pd.DataFrame) -> bool:
    """Return True when ``df`` mixes subtotal (jurisdiction-only) and polling-site rows."""
    if df.empty or len(df) < 2:
        return False
    resolved = _resolve_multigrain_ev_columns(df.columns)
    if resolved is None:
        return False
    juris_col, poll_col, _ = resolved
    has_subtotal_row = False
    has_site_row = False
    for j_val, p_val in zip(df[juris_col].tolist(), df[poll_col].tolist(), strict=True):
        j_empty = _is_empty_cell_value(j_val)
        p_empty = _is_empty_cell_value(p_val)
        if not j_empty and p_empty:
            has_subtotal_row = True
        elif j_empty and not p_empty:
            has_site_row = True
        if has_subtotal_row and has_site_row:
            return True
    return False


def annotate_early_voting_row_grain(df: pd.DataFrame) -> pd.DataFrame:
    """Annotate hierarchical early-voting tables with ``row_grain``.

    Assigns ``state_total``, ``county_total``, or ``polling_site`` only when ``df`` mixes
    jurisdiction-only subtotal rows and site-only rows (e.g. SC ``EV-Totals-10-31-26.csv``),
    leaving single-grain tables untouched.
    """
    if df.empty or "row_grain" in df.columns or not detect_early_voting_multigrain(df):
        return df
    resolved = _resolve_multigrain_ev_columns(df.columns)
    assert resolved is not None
    juris_col, poll_col, elec_col = resolved
    total_col = next(
        (
            str(c)
            for c in df.columns
            if normalize_policy_col_name(str(c)) in ("total", "grand_total", "total_votes")
        ),
        "",
    )
    j_vals = df[juris_col].tolist()
    p_vals = df[poll_col].tolist()
    e_vals = df[elec_col].tolist() if elec_col else [None] * len(df)
    t_vals = df[total_col].tolist() if total_col else [None] * len(df)

    # First pass: classify polling_site vs jurisdiction subtotal candidates.
    # Guard US state names that collide with county names (e.g., Washington, Delaware,
    # New York, Ohio) by requiring either blank election_name (when county rows populate it)
    # or numeric reconciliation against the sum of remaining county_total rows.
    prelim: list[str] = []
    state_name_candidates: list[int] = []
    for i, (j_v, p_v) in enumerate(zip(j_vals, p_vals, strict=True)):
        j_empty = _is_empty_cell_value(j_v)
        p_empty = _is_empty_cell_value(p_v)
        if not p_empty and j_empty:
            prelim.append("polling_site")
        elif not j_empty and p_empty:
            j_low = str(j_v).strip().lower()
            if j_low in ("statewide", "state total", "total"):
                prelim.append("state_total")
            else:
                prelim.append("county_total")
                if j_low in _US_STATE_NAMES_LOWER:
                    state_name_candidates.append(i)
        elif not p_empty:
            prelim.append("polling_site")
        elif not j_empty:
            prelim.append("county_total")
        else:
            prelim.append("unknown")

    sub_idxs = [i for i, g in enumerate(prelim) if g == "county_total"]
    if "state_total" not in prelim and state_name_candidates:
        cand_set = set(state_name_candidates)
        other_counties_have_elec = bool(elec_col) and any(
            not _is_empty_cell_value(e_vals[i]) for i in sub_idxs if i not in cand_set
        )
        parsed_totals_by_sub = (
            {i: _parse_numeric_total(t_vals[i]) for i in sub_idxs} if total_col else {}
        )
        all_totals_numeric = (
            bool(parsed_totals_by_sub)
            and len(sub_idxs) >= 3
            and all(v is not None for v in parsed_totals_by_sub.values())
        )
        for cand_i in state_name_candidates:
            blank_elec_ok = other_counties_have_elec and _is_empty_cell_value(e_vals[cand_i])
            reconciles_total = False
            if all_totals_numeric:
                cand_val = parsed_totals_by_sub[cand_i]
                other_sum = sum(
                    v for k, v in parsed_totals_by_sub.items() if k != cand_i and v is not None
                )
                reconciles_total = (
                    cand_val is not None and cand_val > 0 and abs(cand_val - other_sum) <= 1e-6
                )
            if blank_elec_ok or reconciles_total:
                prelim[cand_i] = "state_total"
                break

    # Fallback: if no state_total was named explicitly, check whether a single subtotal row
    # with blank election_name equals the sum of all other county_total rows.
    if "state_total" not in prelim and total_col:
        if len(sub_idxs) >= 3:
            parsed_totals = {i: _parse_numeric_total(t_vals[i]) for i in sub_idxs}
            if all(v is not None for v in parsed_totals.values()):
                for cand_i in sub_idxs:
                    if elec_col and not _is_empty_cell_value(e_vals[cand_i]):
                        continue
                    cand_val = parsed_totals[cand_i]
                    other_sum = sum(
                        v for k, v in parsed_totals.items() if k != cand_i and v is not None
                    )
                    if cand_val is not None and cand_val > 0 and abs(cand_val - other_sum) <= 1e-6:
                        prelim[cand_i] = "state_total"
                        break

    out = df.copy()
    if df.attrs:
        out.attrs.update(df.attrs)
    out["row_grain"] = prelim
    return out


def drop_orphan_partial_footer_rows(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Drop trailing malformed partial-footer rows (blank dims + sparse orphan numeric cell).

    Catches Excel max-row orphan values (e.g. SC ``EV-Totals-10-31-26.csv`` line 1,048,575
    holding only ``10/19/2026='294226'`` with all dimensions and other dates blank) without
    dropping legitimate full-width footer totals or normal sparse data rows.
    """
    if df.empty or len(df) < 5 or df.shape[1] < 4:
        return df, 0

    col_names = [str(c) for c in df.columns]
    # Identify dimension (predominantly text) vs metric (predominantly numeric) columns using
    # the leading body rows (excluding the final candidate row).
    body = df.iloc[:-1]
    dim_cols: list[int] = []
    metric_cols: list[int] = []
    for idx, cname in enumerate(col_names):
        if cname.startswith("_source_") or cname == "row_grain":
            continue
        vals = [v for v in body.iloc[:, idx].tolist() if not _is_empty_cell_value(v)]
        if not vals:
            continue
        num_cnt = sum(1 for v in vals if _is_pure_number_cell(v))
        if (num_cnt / len(vals)) >= 0.80:
            metric_cols.append(idx)
        else:
            dim_cols.append(idx)

    if len(dim_cols) < 2 or len(metric_cols) < 4:
        return df, 0

    # Require a well-populated body before classifying trailing partial rows as malformed footers.
    body_has_dim = sum(
        1
        for i in range(len(body))
        if any(not _is_empty_cell_value(body.iat[i, j]) for j in dim_cols)
    )
    if (body_has_dim / len(body)) < 0.80:
        return df, 0

    body_metric_filled = sum(
        1 for i in range(len(body)) for j in metric_cols if not _is_empty_cell_value(body.iat[i, j])
    )
    if (body_metric_filled / (len(body) * len(metric_cols))) < 0.80:
        return df, 0

    max_orphan_metrics = max(1, min(2, len(metric_cols) // 4))
    cut = len(df)
    while cut > 1:
        row_idx = cut - 1
        any_dim_filled = any(not _is_empty_cell_value(df.iat[row_idx, j]) for j in dim_cols)
        if any_dim_filled:
            break
        filled_metrics = sum(1 for j in metric_cols if not _is_empty_cell_value(df.iat[row_idx, j]))
        if 1 <= filled_metrics <= max_orphan_metrics:
            cut -= 1
        else:
            break

    dropped = len(df) - cut
    if dropped == 0:
        return df, 0
    out = df.iloc[:cut].reset_index(drop=True)
    if df.attrs:
        out.attrs.update(df.attrs)
    out.attrs["orphan_footer_rows_dropped"] = dropped
    return out, dropped


def read_csv_text_strict(
    text: str,
    *,
    r2_key: str = "",
    probe: CsvDialectProbe | None = None,
    delimiter: str | None = None,
    has_header: bool | None = None,
    header_row_index: int | None = None,
    max_bad_rows: int = 0,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Parse one CSV/TSV/pipe section with strict ``bad_rows`` accounting (zero silent skips).

    Enforces:
    - Explicit leading banner/blank row skipping when ``header_row_index > 0`` without stripping
      past the requested column header row.
    - All-blank/all-delimiter trailing row trimming + sparse leading banner skipping.
    - Pure-Python :func:`probe_csv_dialect_and_header` dialect and header detection.
    - Clean synthetic ``col_0, col_1, ...`` names when ``has_header=False`` (never promotes Row 0).
    - Uniform trailing-comma alignment (``N+1`` data rows ending in empty field vs ``N`` headers).
    - Lossless unescaped-quote recovery (``QUOTE_NONE``, ``escapechar='\\\\'``, interior quote
      doubling) ONLY when strict RFC 4180 parsing fails AND 100% of rows recover without drops.
    - Exact ``bad_rows`` conservation; raises ``ValueError`` when ``bad_rows > max_bad_rows``.
    """
    if "\x00" in text:
        probe_head = text[:8192]
        if probe_head and (probe_head.count("\x00") / len(probe_head)) < 0.01:
            text = text.replace("\x00", "")

    explicit_hdr_idx = header_row_index is not None and int(header_row_index) > 0
    if header_row_index is not None and int(header_row_index) < 0:
        raise ValueError(f"header_row_index={header_row_index} must be >= 0 ({r2_key})")

    explicit_blank_rows = 0
    explicit_banner_rows = 0
    if explicit_hdr_idx:
        skip_n = int(header_row_index)  # type: ignore[arg-type]
        raw_lines = text.splitlines(keepends=True)
        if skip_n >= len(raw_lines):
            raise ValueError(
                f"header_row_index={skip_n} out of range for {len(raw_lines)} lines ({r2_key})"
            )
        leading_lines = raw_lines[:skip_n]
        explicit_blank_rows = sum(1 for ln in leading_lines if not ln.strip())
        explicit_banner_rows = len(leading_lines) - explicit_blank_rows
        text = "".join(raw_lines[skip_n:])

    if (
        not explicit_hdr_idx
        and probe is not None
        and (delimiter is None or delimiter == probe.delimiter)
    ):
        info = probe
    else:
        info = probe_csv_dialect_and_header(text, r2_key=r2_key, delimiter=delimiter)
    eff_delim = delimiter if delimiter is not None else info.delimiter
    eff_has_header = (
        (True if has_header is None else has_header)
        if explicit_hdr_idx
        else (info.has_header if has_header is None else has_header)
    )

    is_electionware_text = "report generated with electionware" in text.lower()
    allow_banner_strip = (
        (not explicit_hdr_idx)
        and (has_header is None)
        and (eff_has_header is True)
        and (not is_electionware_text)
        and (probe is None or int(info.header_row_index) == 0)
    )
    cleaned_text, trim_stats = strip_all_blank_csv_rows_and_banner(
        text,
        delimiter=eff_delim,
        strip_banner=allow_banner_strip,
    )
    pre_blank_rows = explicit_blank_rows + trim_stats["blank_rows_stripped"]
    pre_banner_rows = explicit_banner_rows + trim_stats["banner_rows_stripped"]
    if pre_banner_rows > explicit_banner_rows:
        info = probe_csv_dialect_and_header(
            cleaned_text[:32_768], r2_key=r2_key, delimiter=eff_delim
        )
        eff_has_header = info.has_header if has_header is None else has_header
    text = cleaned_text
    hdr_idx = (
        0
        if (explicit_hdr_idx or (has_header is True and probe is None))
        else (info.header_row_index if eff_has_header else 0)
    )

    if eff_has_header:
        raw_text_lines = text.splitlines(keepends=True)
        eff_non_empty = [i for i, ln in enumerate(raw_text_lines) if ln.strip()]
        if hdr_idx < len(eff_non_empty):
            target_i = eff_non_empty[hdr_idx]
            if re.match(r'^\s*#+(?=")', raw_text_lines[target_i]):
                raw_text_lines[target_i] = re.sub(
                    r'^\s*#+(?=")', "", raw_text_lines[target_i], count=1
                )
                text = "".join(raw_text_lines)

    try:
        all_rows = list(csv.reader(io.StringIO(text), delimiter=eff_delim))
        parse_exc: csv.Error | None = None
    except csv.Error as exc:
        all_rows = []
        parse_exc = exc

    if parse_exc is not None:
        recovered = _try_lossless_quote_recovery(
            text,
            delimiter=eff_delim,
            has_header=eff_has_header,
            hdr_idx=hdr_idx,
            align_trailing_hint=info.has_trailing_comma,
            max_bad_rows=max_bad_rows,
            pre_blank_rows=pre_blank_rows,
            pre_banner_rows=pre_banner_rows,
        )
        if recovered is not None:
            return recovered
        raise ValueError(f"csv_parse_error: r2_key={r2_key!r}: {parse_exc}") from parse_exc

    if not all_rows:
        return pd.DataFrame(), {
            "raw_rows": 0,
            "silver_rows": 0,
            "banner_rows": pre_banner_rows,
            "header_rows": 0,
            "blank_rows": pre_blank_rows,
            "bad_rows": 0,
            "delimiter": eff_delim,
            "has_header": eff_has_header,
            "has_trailing_comma": info.has_trailing_comma,
        }

    # Preserve non-blank line mapping consistent with probe_csv_dialect_and_header.
    non_blank_rows = [r for r in all_rows if any(c.strip() for c in r)]
    blank_rows = pre_blank_rows + (len(all_rows) - len(non_blank_rows))
    if not non_blank_rows:
        return pd.DataFrame(), {
            "raw_rows": 0,
            "silver_rows": 0,
            "banner_rows": pre_banner_rows,
            "header_rows": 0,
            "blank_rows": blank_rows,
            "bad_rows": 0,
            "delimiter": eff_delim,
            "has_header": eff_has_header,
            "has_trailing_comma": info.has_trailing_comma,
        }

    # Multipage Electionware Summary Results Reports mix page-1 width (e.g. 7) with pages 2+ (14).
    if (
        not explicit_hdr_idx
        and has_header is None
        and _is_multipage_electionware_report(text, non_blank_rows)
    ):
        max_w = max(len(r) for r in non_blank_rows)
        col_names = [f"col_{i}" for i in range(max_w)]
        accepted = [
            [unwrap_excel_formula_literal(c) for c in r] + [""] * (max_w - len(r))
            for r in non_blank_rows
        ]
        return pd.DataFrame(accepted, columns=col_names, dtype=str), {
            "raw_rows": len(non_blank_rows),
            "silver_rows": len(accepted),
            "banner_rows": pre_banner_rows,
            "header_rows": 0,
            "blank_rows": blank_rows,
            "bad_rows": 0,
            "delimiter": eff_delim,
            "has_header": False,
            "has_trailing_comma": False,
        }

    # Re-verify row 0 on full multiline CSV records (catches embedded newlines like NYC Recap).
    if (
        not explicit_hdr_idx
        and has_header is None
        and eff_has_header
        and len(non_blank_rows) >= 2
        and len(non_blank_rows[0]) >= 4
        and len(non_blank_rows[0]) == len(non_blank_rows[1])
        and is_headerless_first_row(non_blank_rows[0], row1=non_blank_rows[1])
    ):
        eff_has_header = False
        hdr_idx = 0

    if eff_has_header:
        if hdr_idx >= len(non_blank_rows):
            raise ValueError(
                f"header_row_index={hdr_idx} out of range for {len(non_blank_rows)} rows ({r2_key})"
            )
        if (
            not explicit_hdr_idx
            and has_header is None
            and hdr_idx > 0
            and len(non_blank_rows[0]) == len(non_blank_rows[hdr_idx])
            and not _is_banner_above_header_rows(non_blank_rows, hdr_idx)
        ):
            hdr_idx = 0
        header_row = non_blank_rows[hdr_idx]
        next_row = non_blank_rows[hdr_idx + 1] if hdr_idx + 1 < len(non_blank_rows) else None
        if (
            not explicit_hdr_idx
            and has_header is None
            and len(header_row) >= 4
            and is_headerless_first_row(header_row, row1=next_row)
        ):
            eff_has_header = False

    if eff_has_header:
        if hdr_idx >= len(non_blank_rows):
            raise ValueError(
                f"header_row_index={hdr_idx} out of range for {len(non_blank_rows)} rows ({r2_key})"
            )
        header_row = non_blank_rows[hdr_idx]
        raw_header_for_drop = list(header_row)
        banner_rows = pre_banner_rows + hdr_idx
        header_rows = 1
        data_rows = non_blank_rows[hdr_idx + 1 :]
        expected_width = len(header_row)
        col_names = _make_unique_col_names(header_row)
        # Fold 2-row party/group CSV subheaders (e.g. MA PD43+ exports) with structural contrast.
        if (
            len(data_rows) >= 2
            and len(data_rows[0]) <= expected_width
            and data_rows[0]
            and data_rows[0][0].strip() == ""
            and any(c.strip() for c in data_rows[0])
            and all(
                not _is_pure_number_cell(c) and not _has_subheader_reject_marker(c)
                for c in data_rows[0]
                if c.strip()
            )
            and data_rows[1]
            and data_rows[1][0].strip() != ""
            and (
                len(data_rows[1]) == expected_width
                or (len(data_rows[1]) == expected_width + 1 and data_rows[1][-1].strip() == "")
            )
        ):
            sub_cols = [j for j, c in enumerate(data_rows[0]) if c.strip()]
            if sub_cols and len(data_rows[1]) > max(sub_cols):
                num_hits = sum(1 for j in sub_cols if _is_pure_number_cell(data_rows[1][j]))
                if num_hits >= 1 and num_hits * 2 >= len(sub_cols):
                    folded_cols = list(col_names)
                    for j in sub_cols:
                        sub_j = data_rows[0][j].strip()
                        if sub_j.lower() not in folded_cols[j].lower():
                            folded_cols[j] = f"{folded_cols[j]} ({sub_j})"
                            raw_header_for_drop[j] = folded_cols[j]
                    col_names = _make_unique_col_names(folded_cols)
                    data_rows = data_rows[1:]
                    header_rows += 1
    else:
        raw_header_for_drop = []
        banner_rows = pre_banner_rows + (hdr_idx if 0 < hdr_idx < len(non_blank_rows) else 0)
        header_rows = 0
        data_rows = non_blank_rows[hdr_idx if 0 < hdr_idx < len(non_blank_rows) else 0 :]
        expected_width = len(data_rows[0])
        col_names = [f"col_{i}" for i in range(expected_width)]

    sample_data = data_rows[:20]
    match_cnt = sum(1 for r in sample_data if len(r) == expected_width + 1 and r[-1].strip() == "")
    data_has_trailing_comma = (
        eff_has_header and bool(sample_data) and match_cnt * 10 >= 9 * len(sample_data)
    )
    align_trailing = (info.has_trailing_comma or data_has_trailing_comma) and eff_has_header
    # Preserve optional trailing single-letter "S" footnote marker on 2-column label lists.
    preserve_s_footnote = (
        eff_has_header
        and expected_width == 2
        and not align_trailing
        and any(len(r) == 3 and r[2].strip() == "S" for r in data_rows)
        and all(len(r) == 2 or (len(r) == 3 and r[2].strip() == "S") for r in data_rows)
    )
    if preserve_s_footnote:
        col_names = _make_unique_col_names([*col_names, "note_flag"])

    accepted: list[list[str]] = []
    bad_rows = 0
    bad_samples: list[str] = []

    for r_idx, row in enumerate(data_rows):
        if preserve_s_footnote:
            if len(row) == 2:
                accepted.append([unwrap_excel_formula_literal(c) for c in row] + [""])
                continue
            if len(row) == 3 and row[2].strip() == "S":
                accepted.append([unwrap_excel_formula_literal(c) for c in row])
                continue
        if align_trailing and len(row) == expected_width + 1 and row[-1].strip() == "":
            row = row[:-1]
        if eff_has_header and len(row) > expected_width:
            repaired = repair_unquoted_interior_commas(row, col_names[:expected_width])
            if repaired is not None:
                row = repaired
        if len(row) != expected_width:
            bad_rows += 1
            if len(bad_samples) < 3:
                bad_samples.append(f"row={r_idx} got={len(row)} expected={expected_width}")
            continue
        accepted.append([unwrap_excel_formula_literal(c) for c in row])

    stats: dict[str, Any] = {
        "raw_rows": len(data_rows),
        "silver_rows": len(accepted),
        "banner_rows": banner_rows,
        "header_rows": header_rows,
        "blank_rows": blank_rows,
        "bad_rows": bad_rows,
        "delimiter": eff_delim,
        "has_header": eff_has_header,
        "has_trailing_comma": align_trailing,
    }
    if bad_rows > max_bad_rows:
        recovered = _try_lossless_quote_recovery(
            text,
            delimiter=eff_delim,
            has_header=eff_has_header,
            hdr_idx=hdr_idx,
            align_trailing_hint=align_trailing,
            max_bad_rows=max_bad_rows,
            pre_blank_rows=pre_blank_rows,
            pre_banner_rows=pre_banner_rows,
        )
        if recovered is not None:
            return recovered
        sample_str = "; ".join(bad_samples)
        raise ValueError(
            f"csv_bad_rows_exceeded: r2_key={r2_key!r} bad_rows={bad_rows} "
            f"(max_bad_rows={max_bad_rows}, expected_width={expected_width}; {sample_str})"
        )

    df = pd.DataFrame(accepted, columns=col_names, dtype=str)
    if eff_has_header and raw_header_for_drop:
        df = _drop_empty_raw_header_columns(df, raw_header_for_drop)
    orphan_dropped = 0
    if eff_has_header and not df.empty:
        df, orphan_dropped = drop_orphan_partial_footer_rows(df)
        df = annotate_early_voting_row_grain(df)
    stats["orphan_footer_rows_dropped"] = orphan_dropped
    stats["silver_rows"] = len(df)
    return df, stats


def _cell_to_str(value: Any) -> str:
    """Safely convert scalar or nested Parquet values (list/tuple/dict/ndarray) to str."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if hasattr(value, "ndim"):
        return json.dumps(value.tolist(), ensure_ascii=False, default=str)
    if pd.isna(value):
        return ""
    return str(value)


def _frame_to_str_cells(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce every cell of a DataFrame to plain string (``""`` for NaN/None)."""
    out = df.copy()
    for col in out.columns:
        out[col] = out[col].map(_cell_to_str)
    return out


def _prepare_tar_member_frame(
    member_df: pd.DataFrame,
    *,
    source_r2_key: str,
    source_member: str,
    drop_subtotals: bool,
    stats_out: dict[str, int] | None,
) -> pd.DataFrame | None:
    """Drop per-member subtotals before attaching provenance columns; return ``None`` if emptied."""
    if drop_subtotals and len(member_df.columns) > 0:
        member_df, dropped_n = drop_subtotal_rows(member_df)
        if dropped_n and stats_out is not None:
            stats_out["subtotals_dropped"] = stats_out.get("subtotals_dropped", 0) + dropped_n
        if member_df.empty:
            return None
    raw_cols = list(member_df.columns)
    out = member_df.copy()
    out["_source_bundle_key"] = source_r2_key
    out["_source_member"] = source_member
    out["_source_cols_json"] = json.dumps(raw_cols)
    return out


def stream_tar_csv_bundle(
    tar_path: Path,
    *,
    source_r2_key: str,
    member_filter: Callable[[str], bool] | None = None,
    max_members: int = 0,
    max_bad_rows: int = 0,
    max_parquet_rows: int = 250_000,
    drop_subtotals: bool = True,
    stats_out: dict[str, int] | None = None,
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Stream tabular members inside ``.tar`` / ``.tar.gz`` without unpacking the whole archive.

    Supports ``.csv``/``.tsv``/``.parquet``, POSIX 100-char tar-truncated or extensionless
    delimited text members (detected via sniffing the first 4 KiB), Arlo ``########``
    multi-section CSVs, BOM-less UTF-16LE/BE text, and ``.xlsx``/``.xls``/``.xlsm`` workbooks
    (with ``doc_sheet`` separation and ``dtype=str`` preservation).

    Drops subtotal rows per member before provenance attachment when ``drop_subtotals`` is True
    (recording dropped counts in ``stats_out["subtotals_dropped"]`` when provided), adds
    ``_source_bundle_key``, ``_source_member``, and ``_source_cols_json`` provenance columns,
    and returns ``(combined_df, skipped_log)``. Never silently skips ragged CSV rows.
    """
    frames: list[pd.DataFrame] = []
    skipped: list[dict[str, Any]] = []
    seen = 0
    if stats_out is not None:
        stats_out.setdefault("subtotals_dropped", 0)

    with (
        tarfile.open(tar_path, "r:*") as tf,
        tempfile.TemporaryDirectory(prefix="tar_bundle_xlsx_") as xlsx_td,
    ):
        xlsx_root = Path(xlsx_td)
        for idx, member in enumerate(tf):
            if not member.isfile():
                continue
            if _is_hidden_tar_member(member.name):
                continue
            if member_filter is not None and not member_filter(member.name):
                continue
            if max_members and seen >= max_members:
                break

            low = member.name.lower()
            is_explicit_delim = low.endswith((".csv", ".tsv"))
            is_excel = low.endswith((".xlsx", ".xls", ".xlsm"))
            is_parquet = low.endswith(".parquet")

            if not is_explicit_delim and not is_excel and not is_parquet:
                if low.endswith(_NON_TABULAR_TAR_EXTS):
                    continue
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                raw = fh.read()
                if not _looks_like_delimited_text_bytes(raw):
                    continue
            else:
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                raw = fh.read()

            if not raw.strip():
                skipped.append({"member": member.name, "reason": "empty"})
                continue

            if is_parquet:
                base_name = member.name.replace("\\", "/").rsplit("/", 1)[-1]
                if _CVR_MEMBER_BASENAME_RE.search(base_name):
                    skipped.append(
                        {
                            "member": member.name,
                            "reason": "ballot_level_cvr_parquet_blocked",
                        }
                    )
                    continue
                try:
                    pf = pq.ParquetFile(io.BytesIO(raw))
                    col_norm = {normalize_policy_col_name(c) for c in pf.schema_arrow.names}
                    if (
                        (col_norm & _PARQUET_FORBIDDEN_CVR_COLS)
                        or (
                            "ballot_id" in col_norm and (col_norm & _PARQUET_BALLOT_ID_COOCCUR_COLS)
                        )
                        or ("sheet_id" in col_norm and (col_norm & _PARQUET_SHEET_ID_COOCCUR_COLS))
                    ):
                        skipped.append(
                            {
                                "member": member.name,
                                "reason": "ballot_level_cvr_parquet_blocked",
                            }
                        )
                        continue
                    num_rows = int(pf.metadata.num_rows) if pf.metadata is not None else 0
                    if max_parquet_rows > 0 and num_rows > max_parquet_rows:
                        skipped.append(
                            {
                                "member": member.name,
                                "reason": f"parquet_exceeds_row_cap:{num_rows}",
                            }
                        )
                        continue
                    if num_rows == 0:
                        skipped.append({"member": member.name, "reason": "zero_rows"})
                        continue
                    pdf = pf.read().to_pandas()
                    if pdf.empty:
                        skipped.append({"member": member.name, "reason": "zero_rows"})
                        continue
                    str_df = _frame_to_str_cells(pdf)
                    member_ctx = f"{source_r2_key}::{member.name}"
                    pol = classify_pii_columns(
                        list(str_df.columns),
                        r2_key=member_ctx,
                        allowlist_key=member.name,
                    )
                    if not pol["admissible"]:
                        skipped.append({"member": member.name, "reason": "pii_member_blocked"})
                        continue
                    if pol["benign_cols"] or pol["drop_cols"]:
                        str_df, _ = sanitize_dataframe_for_silver(
                            str_df, pol, entity_grain="voter_aggregate", context=member_ctx
                        )
                except Exception as exc:
                    skipped.append({"member": member.name, "reason": str(exc)[:120]})
                    continue
                prepared = _prepare_tar_member_frame(
                    str_df,
                    source_r2_key=source_r2_key,
                    source_member=member.name,
                    drop_subtotals=drop_subtotals,
                    stats_out=stats_out,
                )
                if prepared is None:
                    skipped.append({"member": member.name, "reason": "only_subtotal_rows"})
                    continue
                frames.append(prepared)
                seen += 1
                continue

            if is_excel:
                ext = ".xls" if low.endswith(".xls") else ".xlsx"
                tmp_xlsx = xlsx_root / f"member_{idx}{ext}"
                had_excel_rows = False
                blocked_excel_reason = ""
                try:
                    tmp_xlsx.write_bytes(raw)
                    base_name = member.name.replace("\\", "/").rsplit("/", 1)[-1]
                    if _CVR_MEMBER_BASENAME_RE.search(base_name):
                        skipped.append(
                            {
                                "member": member.name,
                                "reason": "ballot_level_cvr_excel_blocked",
                            }
                        )
                        continue
                    sheets = read_excel_workbook_calamine(tmp_xlsx)
                    sheet_frames: list[pd.DataFrame] = []
                    for sname, sdf in sheets.items():
                        if sdf.empty:
                            continue
                        if _is_cvr_member_name_or_cols(
                            member.name, list(sdf.columns), sheet_name=sname
                        ):
                            blocked_excel_reason = "ballot_level_cvr_excel_blocked"
                            continue
                        str_df = _frame_to_str_cells(sdf)
                        member_ctx = f"{source_r2_key}::{member.name}::{sname}"
                        pol = classify_pii_columns(
                            list(str_df.columns),
                            r2_key=member_ctx,
                            allowlist_key=f"{member.name}::{sname}",
                        )
                        if not pol["admissible"]:
                            blocked_excel_reason = "pii_member_blocked"
                            continue
                        had_excel_rows = True
                        if pol["benign_cols"] or pol["drop_cols"]:
                            str_df, _ = sanitize_dataframe_for_silver(
                                str_df, pol, entity_grain="voter_aggregate", context=member_ctx
                            )
                        prepared = _prepare_tar_member_frame(
                            str_df,
                            source_r2_key=source_r2_key,
                            source_member=f"{member.name}::{sname}",
                            drop_subtotals=drop_subtotals,
                            stats_out=stats_out,
                        )
                        if prepared is not None:
                            sheet_frames.append(prepared)
                except Exception as exc:
                    skipped.append({"member": member.name, "reason": str(exc)[:120]})
                    continue
                finally:
                    tmp_xlsx.unlink(missing_ok=True)
                if not sheet_frames:
                    reason = (
                        "only_subtotal_rows"
                        if had_excel_rows
                        else (blocked_excel_reason or "zero_rows")
                    )
                    skipped.append({"member": member.name, "reason": reason})
                    continue
                frames.extend(sheet_frames)
                seen += 1
                continue

            if _CVR_MEMBER_BASENAME_RE.search(member.name.replace("\\", "/").rsplit("/", 1)[-1]):
                skipped.append(
                    {
                        "member": member.name,
                        "reason": "ballot_level_cvr_csv_blocked",
                    }
                )
                continue

            try:
                text = decode_text_bytes(raw)
                probe = probe_csv_dialect_and_header(text, r2_key=member.name)
                if probe.header_row_span >= 3:
                    skipped.append({"member": member.name, "reason": "multirow_cvr_header"})
                    continue
                if probe.is_multi_section:
                    sections = split_arlo_sections(text)
                    sec_frames: list[pd.DataFrame] = []
                    had_sec_rows = False
                    blocked_sec_reason = ""
                    for sec_name, sec_text in sections:
                        sec_df, _ = read_csv_text_strict(
                            sec_text,
                            r2_key=f"{member.name}::{sec_name}",
                            max_bad_rows=max_bad_rows,
                        )
                        if sec_df.empty:
                            continue
                        if _is_cvr_member_name_or_cols(member.name, list(sec_df.columns)):
                            blocked_sec_reason = "ballot_level_cvr_csv_blocked"
                            continue
                        sec_ctx = f"{source_r2_key}::{member.name}::{sec_name}"
                        pol = classify_pii_columns(
                            list(sec_df.columns),
                            r2_key=sec_ctx,
                            allowlist_key=f"{member.name}::{sec_name}",
                        )
                        if not pol["admissible"]:
                            blocked_sec_reason = "pii_member_blocked"
                            continue
                        if pol["benign_cols"] or pol["drop_cols"]:
                            sec_df, _ = sanitize_dataframe_for_silver(
                                sec_df, pol, entity_grain="voter_aggregate", context=sec_ctx
                            )
                        had_sec_rows = True
                        prepared = _prepare_tar_member_frame(
                            sec_df,
                            source_r2_key=source_r2_key,
                            source_member=f"{member.name}::{sec_name}",
                            drop_subtotals=drop_subtotals,
                            stats_out=stats_out,
                        )
                        if prepared is not None:
                            sec_frames.append(prepared)
                    if not sec_frames:
                        reason = (
                            "only_subtotal_rows"
                            if had_sec_rows
                            else (blocked_sec_reason or "zero_rows")
                        )
                        skipped.append({"member": member.name, "reason": reason})
                        continue
                    frames.extend(sec_frames)
                    seen += 1
                    continue
                df, _ = read_csv_text_strict(
                    text,
                    r2_key=member.name,
                    probe=probe,
                    max_bad_rows=max_bad_rows,
                )
            except Exception as exc:
                skipped.append({"member": member.name, "reason": str(exc)[:180]})
                continue
            if df.empty:
                skipped.append({"member": member.name, "reason": "zero_rows"})
                continue
            if _is_cvr_member_name_or_cols(member.name, list(df.columns)):
                skipped.append({"member": member.name, "reason": "ballot_level_cvr_csv_blocked"})
                continue
            member_ctx = f"{source_r2_key}::{member.name}"
            pol = classify_pii_columns(
                list(df.columns),
                r2_key=member_ctx,
                allowlist_key=member.name,
            )
            if not pol["admissible"]:
                skipped.append({"member": member.name, "reason": "pii_member_blocked"})
                continue
            if pol["benign_cols"] or pol["drop_cols"]:
                df, _ = sanitize_dataframe_for_silver(
                    df, pol, entity_grain="voter_aggregate", context=member_ctx
                )
            prepared = _prepare_tar_member_frame(
                df,
                source_r2_key=source_r2_key,
                source_member=member.name,
                drop_subtotals=drop_subtotals,
                stats_out=stats_out,
            )
            if prepared is None:
                skipped.append({"member": member.name, "reason": "only_subtotal_rows"})
                continue
            frames.append(prepared)
            seen += 1

    if not frames:
        return pd.DataFrame(), skipped
    return pd.concat(frames, ignore_index=True, sort=False), skipped


parse_tar_bundle_tabular = stream_tar_csv_bundle


_BANNER_HEADER_TOKENS: frozenset[str] = _SEMANTIC_HEADER_TOKENS | frozenset(
    {
        "id",
        "code",
        "fips",
        "geoid",
        "date",
        "year",
        "votes",
        "early",
        "mail",
        "absentee",
        "provisional",
        "election_day",
        "registered",
        "turnout",
        "ballots",
        "status",
        "type",
        "address",
        "city",
        "zip",
        "zipcode",
        "jurisdiction",
        "town",
        "ward",
        "municipality",
        "choice",
        "contest",
        "race",
        "percent",
        "pct",
        "count",
        "description",
        "category",
    }
)


_EMPTY_UNNAMED_COL_RE = re.compile(r"^unnamed:\s*\d+$", re.IGNORECASE)


def _is_all_blank_series(ser: pd.Series) -> bool:
    return bool((ser.isna() | ser.astype(str).str.strip().eq("")).all())


def _drop_empty_raw_header_columns(df: pd.DataFrame, header_row: Sequence[str]) -> pd.DataFrame:
    """Drop columns whose raw header is empty/``Unnamed: N`` and values are 100% blank."""
    if df.empty or len(df.columns) == 0 or not header_row:
        return df
    raw_empty_indices = {
        i
        for i, raw_h in enumerate(header_row)
        if not str(raw_h).strip() or _EMPTY_UNNAMED_COL_RE.match(str(raw_h).strip())
    }
    if not raw_empty_indices:
        return df
    keep_idx = [
        i
        for i in range(len(df.columns))
        if i not in raw_empty_indices or not _is_all_blank_series(df.iloc[:, i])
    ]
    if len(keep_idx) == len(df.columns):
        return df
    out = df.iloc[:, keep_idx].copy()
    if df.attrs:
        out.attrs.update(df.attrs)
    return out


def drop_empty_placeholder_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Drop empty or ``Unnamed: N`` columns whose values are 100% null or whitespace-empty."""
    return _drop_empty_raw_header_columns(df, [str(c) for c in df.columns])


def _is_banner_above_header_rows(rows: Sequence[Sequence[str]], h: int) -> bool:
    """Return True when rows ``0..h-1`` are sparse banners above a contrasting header row ``h``."""
    if h < 1 or h >= len(rows) - 1:
        return False
    r0 = rows[0]
    r_h = rows[h]
    r_next = rows[h + 1]
    non_empty_counts = [sum(1 for c in rows[k] if c.strip()) for k in range(h + 2)]
    ne_h = non_empty_counts[h]
    r0_non_empty = [c.strip() for c in r0 if c.strip()]
    r0_looks_like_sparse_header = (
        len(r0_non_empty) == 2
        and all(normalize_policy_col_name(c) in _BANNER_HEADER_TOKENS for c in r0_non_empty)
        and not any(
            _DATE_CELL_RE.match(c) or _is_pure_number_cell(c) or ":" in c for c in r0_non_empty
        )
    )
    relaxed_r0_guard = (len(r0) < 3) or r0_looks_like_sparse_header
    if relaxed_r0_guard and (h == 1 or ne_h < 4):
        return False
    if not (1 <= non_empty_counts[0] <= 2) or ne_h < 3 or non_empty_counts[h + 1] < 2:
        return False
    text_h = [c.strip() for c in r_h if c.strip() and not _is_pure_number_cell(c)]
    uniq_h = {c.lower() for c in text_h}
    if len(text_h) < 3 or len(uniq_h) < 3:
        return False
    if not all(1 <= non_empty_counts[k] <= 2 and non_empty_counts[k] * 2 <= ne_h for k in range(h)):
        return False
    if is_headerless_first_row(r_h, row1=r_next):
        return False
    m_cmp = min(len(r_h), len(r_next))
    if any(
        r_h[j].strip() and r_h[j].strip().lower() == r_next[j].strip().lower() for j in range(m_cmp)
    ):
        return False
    has_type_contrast = any(
        bool(r_h[j].strip())
        and not _is_pure_number_cell(r_h[j])
        and not _DATE_CELL_RE.match(r_h[j].strip())
        and (_is_pure_number_cell(r_next[j]) or bool(_DATE_CELL_RE.match(r_next[j].strip())))
        for j in range(m_cmp)
    )
    date_h = [c for c in text_h if _DATE_CELL_RE.match(c)]
    if date_h:
        non_date_h = [c for c in text_h if not _DATE_CELL_RE.match(c)]
        non_date_sem_hits = sum(
            1 for c in non_date_h if normalize_policy_col_name(c) in _BANNER_HEADER_TOKENS
        )
        has_date_col_contrast = any(
            bool(_DATE_CELL_RE.match(r_h[j].strip())) and _is_pure_number_cell(r_next[j])
            for j in range(m_cmp)
        )
        return (
            len(non_date_h) >= 2
            and non_date_sem_hits >= 2
            and (has_type_contrast or has_date_col_contrast)
        )
    r_h_sem_hits = sum(1 for c in text_h if normalize_policy_col_name(c) in _BANNER_HEADER_TOKENS)
    r_h_has_non_year_digits = any(
        any(ch.isdigit() for ch in c) and not _is_year_header_token(c) for c in text_h
    )
    strong_hdr_evidence = r_h_sem_hits >= 2 and not r_h_has_non_year_digits
    if relaxed_r0_guard:
        banner_has_meta_cue = any(
            _DATE_CELL_RE.match(c.strip()) or _is_pure_number_cell(c.strip()) or ":" in c
            for k in range(1, h)
            for c in rows[k]
            if c.strip()
        )
        return strong_hdr_evidence or (has_type_contrast and banner_has_meta_cue)
    return has_type_contrast or strong_hdr_evidence


def strip_all_blank_csv_rows_and_banner(
    text: str,
    *,
    delimiter: str = ",",
    strip_banner: bool = True,
) -> tuple[str, dict[str, int]]:
    """Strip all-blank/all-delimiter CSV rows (e.g. 1M trailing Excel rows) and sparse banners.

    Quote-aware line pass skips lines consisting solely of whitespace and ``delimiter`` characters
    without allocating intermediate lists for millions of trailing comma rows, and optionally
    trims leading sparse key-value/title banner rows (e.g. ``Election Date,11/03/2026,,,,``)
    when a wider text header row immediately follows with structural contrast against data below.
    """
    if not text:
        return "", {"blank_rows_stripped": 0, "banner_rows_stripped": 0}

    delim = delimiter or ","
    strip_chars = delim + " \t\r\n"
    kept_lines: list[str] = []
    blank_stripped = 0
    in_quote = False

    for line in text.splitlines(keepends=True):
        if not in_quote and not line.strip(strip_chars):
            blank_stripped += 1
            continue
        kept_lines.append(line)
        if '"' in line:
            if line.count('"') % 2 == 1:
                in_quote = not in_quote

    if not kept_lines:
        return "", {"blank_rows_stripped": blank_stripped, "banner_rows_stripped": 0}

    banner_stripped = 0
    if strip_banner and len(kept_lines) >= 3:
        # Inspect up to the first 10 lines for sparse leading metadata banner rows
        # (<= 2 populated cells on width >= 3) above a wider real header row.
        preview_n = min(10, len(kept_lines))
        parsed_preview: list[list[str]] = []
        ok_preview = True
        for ln in kept_lines[:preview_n]:
            if ln.count('"') % 2 == 1:
                ok_preview = False
                break
            try:
                parsed_preview.append(next(csv.reader([ln], delimiter=delim), []))
            except csv.Error:
                ok_preview = False
                break
        if ok_preview and len(parsed_preview) >= 3:
            best_h: int | None = None
            for h in range(1, len(parsed_preview) - 1):
                if _is_banner_above_header_rows(parsed_preview, h):
                    best_h = h
                    break
            if best_h is not None:
                kept_lines = kept_lines[best_h:]
                banner_stripped = best_h

    return "".join(kept_lines), {
        "blank_rows_stripped": blank_stripped,
        "banner_rows_stripped": banner_stripped,
    }


def _evaluate_candidate_csv_rows(
    all_rows: list[list[str]],
    *,
    delimiter: str,
    has_header: bool,
    hdr_idx: int,
    align_trailing_hint: bool,
    max_bad_rows: int,
    pre_blank_rows: int,
    pre_banner_rows: int,
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    non_blank_rows = [r for r in all_rows if any(c.strip() for c in r)]
    blank_rows = pre_blank_rows + (len(all_rows) - len(non_blank_rows))
    if not non_blank_rows:
        return None
    header_row_for_drop: list[str] = []
    if has_header:
        if hdr_idx >= len(non_blank_rows):
            return None
        header_row = non_blank_rows[hdr_idx]
        header_row_for_drop = list(header_row)
        data_rows = non_blank_rows[hdr_idx + 1 :]
        expected_width = len(header_row)
        col_names = _make_unique_col_names(header_row)
        banner_rows = pre_banner_rows + hdr_idx
        header_rows = 1
    else:
        start = hdr_idx if 0 < hdr_idx < len(non_blank_rows) else 0
        data_rows = non_blank_rows[start:]
        if not data_rows:
            return None
        expected_width = len(data_rows[0])
        col_names = [f"col_{i}" for i in range(expected_width)]
        banner_rows = pre_banner_rows + start
        header_rows = 0

    if not data_rows or expected_width < 1:
        return None

    sample_data = data_rows[:20]
    match_cnt = sum(1 for r in sample_data if len(r) == expected_width + 1 and r[-1].strip() == "")
    align_trailing = (
        align_trailing_hint or (bool(sample_data) and match_cnt * 10 >= 9 * len(sample_data))
    ) and has_header

    accepted: list[list[str]] = []
    bad_rows = 0
    for row in data_rows:
        if align_trailing and len(row) == expected_width + 1 and row[-1].strip() == "":
            row = row[:-1]
        if has_header and len(row) > expected_width:
            repaired = repair_unquoted_interior_commas(row, col_names[:expected_width])
            if repaired is not None:
                row = repaired
        if len(row) != expected_width:
            bad_rows += 1
            if bad_rows > max_bad_rows:
                return None
            continue
        accepted.append([unwrap_excel_formula_literal(c) for c in row])

    if not accepted:
        return None
    stats: dict[str, Any] = {
        "raw_rows": len(data_rows),
        "silver_rows": len(accepted),
        "banner_rows": banner_rows,
        "header_rows": header_rows,
        "blank_rows": blank_rows,
        "bad_rows": bad_rows,
        "delimiter": delimiter,
        "has_header": has_header,
        "has_trailing_comma": align_trailing,
    }
    df_out = pd.DataFrame(accepted, columns=col_names, dtype=str)
    if has_header and header_row_for_drop:
        df_out = _drop_empty_raw_header_columns(df_out, header_row_for_drop)
    return df_out, stats


def _escape_interior_unescaped_quotes(text: str, delimiter: str) -> str:
    """Double unescaped interior quotes inside quoted CSV fields without altering delimiters."""
    esc_d = re.escape(delimiter)
    pat = re.compile(rf'(?<=[^{esc_d}\r\n"])"(?=[^{esc_d}\r\n"])')
    return pat.sub('""', text)


def _try_lossless_quote_recovery(
    text: str,
    *,
    delimiter: str,
    has_header: bool,
    hdr_idx: int,
    align_trailing_hint: bool,
    max_bad_rows: int,
    pre_blank_rows: int,
    pre_banner_rows: int,
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    """Attempt strictly lossless quote-quirk recovery without dropping any rows."""
    strategies: list[tuple[str, Callable[[], list[list[str]]]]] = [
        (
            "escapechar_backslash",
            lambda: list(
                csv.reader(
                    io.StringIO(text),
                    delimiter=delimiter,
                    escapechar="\\",
                    doublequote=True,
                )
            ),
        ),
        (
            "quote_none",
            lambda: list(
                csv.reader(
                    io.StringIO(text),
                    delimiter=delimiter,
                    quoting=csv.QUOTE_NONE,
                )
            ),
        ),
        (
            "interior_quote_doubling",
            lambda: list(
                csv.reader(
                    io.StringIO(_escape_interior_unescaped_quotes(text, delimiter)),
                    delimiter=delimiter,
                )
            ),
        ),
    ]
    _ = max_bad_rows  # Quote recovery is strictly lossless: always enforce bad_rows == 0.
    for strat_name, reader_fn in strategies:
        try:
            cand_rows = reader_fn()
        except csv.Error:
            continue
        res = _evaluate_candidate_csv_rows(
            cand_rows,
            delimiter=delimiter,
            has_header=has_header,
            hdr_idx=hdr_idx,
            align_trailing_hint=align_trailing_hint,
            max_bad_rows=0,
            pre_blank_rows=pre_blank_rows,
            pre_banner_rows=pre_banner_rows,
        )
        if res is not None:
            df_rec, stats_rec = res
            if int(stats_rec.get("bad_rows", 0)) != 0:
                continue
            orphan_dropped = 0
            if has_header and not df_rec.empty:
                df_rec, orphan_dropped = drop_orphan_partial_footer_rows(df_rec)
                df_rec = annotate_early_voting_row_grain(df_rec)
            stats_rec["orphan_footer_rows_dropped"] = orphan_dropped
            stats_rec["silver_rows"] = len(df_rec)
            stats_rec["quote_recovery"] = strat_name
            return df_rec, stats_rec
    return None


MAX_DECOMPRESSED_CSV_BYTES: int = 512 * 1024 * 1024
MAX_DECOMPRESSED_XML_BYTES: int = 256 * 1024 * 1024


def _decompress_gzip_bounded(
    raw: bytes,
    *,
    max_bytes: int,
    context: str = "",
) -> bytes:
    """Decompress gzip bytes with a hard streaming byte cap (fail-closed on zip bombs)."""
    if raw[:2] != b"\x1f\x8b":
        return bytes(raw)
    chunks: list[bytes] = []
    total = 0
    chunk_size = 1 << 20
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gzf:
        while True:
            remaining = max_bytes - total
            to_read = min(chunk_size, remaining + 1)
            buf = gzf.read(to_read)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError(
                    f"decompressed_gzip_size_exceeded: exceeded {max_bytes} bytes"
                    + (f" in {context!r}" if context else "")
                )
            chunks.append(buf)
    out = b"".join(chunks)
    if out[:2] == b"\x1f\x8b":
        raise ValueError(
            "nested_gzip_not_allowed: refusing nested gzip stream"
            + (f" in {context!r}" if context else "")
        )
    return out


def normalize_empty_strings_to_null(
    df: pd.DataFrame,
    *,
    strip_whitespace_only: bool = True,
    exclude_cols: Sequence[str] = (),
) -> pd.DataFrame:
    """Convert empty (or whitespace-only) string cells to real ``None``/``pd.NA`` SQL NULLs.

    Iterates by positional column index (surviving duplicate column names), avoids
    ``Series.map`` float64 re-inference on mixed ``object`` columns (preserving >53-bit integer
    precision), keeps all-blank string columns as nullable string (preventing Arrow ``null``
    schema downgrade), normalizes ``Categorical`` string categories cleanly, and leaves numeric,
    boolean, datetime, and non-string values untouched.
    """
    if df.empty:
        return df.copy()
    excluded = set(exclude_cols)
    cols_out: list[pd.Series] = []
    any_changed = False

    def _is_empty_str(val: Any) -> bool:
        if not isinstance(val, str):
            return False
        return (val.strip() == "") if strip_whitespace_only else (val == "")

    for idx in range(df.shape[1]):
        col_name = df.columns[idx]
        ser = df.iloc[:, idx]
        if col_name in excluded:
            cols_out.append(ser)
            continue
        dtype = ser.dtype
        if isinstance(dtype, pd.ArrowDtype) and (
            pa.types.is_string(dtype.pyarrow_dtype) or pa.types.is_large_string(dtype.pyarrow_dtype)
        ):
            mask = ser.str.strip().eq("") if strip_whitespace_only else ser.eq("")
            if bool(mask.fillna(False).any()):
                cols_out.append(ser.mask(mask.fillna(False), pd.NA))
                any_changed = True
            else:
                cols_out.append(ser)
        elif isinstance(dtype, pd.StringDtype):
            mask = ser.str.strip().eq("") if strip_whitespace_only else ser.eq("")
            if bool(mask.fillna(False).any()):
                cols_out.append(ser.mask(mask.fillna(False), pd.NA))
                any_changed = True
            else:
                cols_out.append(ser)
        elif isinstance(dtype, pd.CategoricalDtype):
            cats = ser.cat.categories
            empty_cats = [c for c in cats if _is_empty_str(c)]
            if empty_cats:
                cleaned_cat = ser.cat.remove_categories(empty_cats)
                if len(cleaned_cat.cat.categories) == 0:
                    cols_out.append(
                        pd.Series(
                            [pd.NA] * len(ser),
                            index=df.index,
                            dtype=pd.StringDtype(),
                            name=col_name,
                        )
                    )
                else:
                    cols_out.append(cleaned_cat)
                any_changed = True
            else:
                cols_out.append(ser)
        elif pd.api.types.is_object_dtype(dtype):
            vals = ser.tolist()
            has_empty_str = False
            has_non_null_remaining = False
            all_orig_str_or_null = True
            new_vals: list[Any] = []
            for v in vals:
                if _is_empty_str(v):
                    has_empty_str = True
                    new_vals.append(None)
                else:
                    if (
                        v is not None
                        and not (isinstance(v, float) and pd.isna(v))
                        and v is not pd.NA
                    ):
                        has_non_null_remaining = True
                        if not isinstance(v, str):
                            all_orig_str_or_null = False
                    new_vals.append(v)
            if has_empty_str:
                if not has_non_null_remaining and all_orig_str_or_null:
                    cols_out.append(
                        pd.Series(
                            [pd.NA] * len(vals),
                            index=df.index,
                            dtype=pd.StringDtype(),
                            name=col_name,
                        )
                    )
                else:
                    cols_out.append(
                        pd.Series(new_vals, index=df.index, dtype=object, name=col_name)
                    )
                any_changed = True
            else:
                cols_out.append(ser)
        else:
            cols_out.append(ser)

    if not any_changed:
        return df.copy()
    out = pd.concat(cols_out, axis=1)
    out.columns = df.columns.copy()
    if df.attrs:
        out.attrs.update(df.attrs)
    return out


def read_csv_bytes_strict(
    raw: bytes,
    *,
    r2_key: str = "",
    encoding: str = "",
    delimiter: str | None = None,
    has_header: bool | None = None,
    header_row_index: int | None = None,
    max_bad_rows: int = 0,
    normalize_empty_to_null: bool = False,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_CSV_BYTES,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Decode raw CSV/TSV/pipe bytes (UTF-16, UTF-8, cp1252/latin-1, bounded gzip) strictly."""
    raw_unwrapped = _decompress_gzip_bounded(raw, max_bytes=max_decompressed_bytes, context=r2_key)
    try:
        text = decode_text_bytes(raw_unwrapped, hint_encoding=encoding)
    except ValueError as exc:
        # Preserve fail-closed binary rejection; only try latin-1 fallback when cp1252
        # decoding hit high-byte C1 chars (0x81, 0x8D, 0x8F, 0x90, 0x9D) producing U+FFFD.
        if "binary_control_bytes_in_text" not in str(exc):
            raise
        if raw_unwrapped[:4] in (b"PK\x03\x04", b"PK00", b"%PDF", b"PAR1"):
            raise
        if raw_unwrapped[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise
        text = raw_unwrapped.decode("latin-1").replace("\x00", "").replace("\x1a", "")
        probe_head = text[:8192]
        ctrl = sum(1 for ch in probe_head if ord(ch) < 32 and ch not in ("\n", "\r", "\t"))
        if probe_head and (ctrl / len(probe_head)) > 0.02:
            raise
    df, stats = read_csv_text_strict(
        text,
        r2_key=r2_key,
        delimiter=delimiter,
        has_header=has_header,
        header_row_index=header_row_index,
        max_bad_rows=max_bad_rows,
    )
    if normalize_empty_to_null:
        df = normalize_empty_strings_to_null(df)
    return df, stats


CRYSTAL_REPORTS_COLUMNS: tuple[str, ...] = (
    "page_sheet",
    "contest_name",
    "precinct_or_unit",
    "choice_or_metric",
    "raw_value",
    "row_type",
)

_CRYSTAL_CUE_RE = re.compile(
    r"(?:registered\s+voters|ballots\s+cast|page\s+\d+(?:\s+of\s+\d+)?|"
    r"run\s+date|run\s+time|general\s+election|primary\s+election|special\s+election|"
    r"voter\s+turnout|precincts\s+reporting|official\s+results|unofficial\s+results)",
    re.IGNORECASE,
)
_CRYSTAL_STRICT_REPORT_CUE_RE = re.compile(
    r"(?:\bpage\s+\d+\s+of\s+\d+\b|\brun\s+date\b|\brun\s+time\b|"
    r"\breport\s+generated\b|\bcrystal\s+reports?\b)",
    re.IGNORECASE,
)
_CRYSTAL_PAGE_SHEET_NAME_RE = re.compile(r"^(?:sheet|page)\s*\d+$", re.IGNORECASE)
_CRYSTAL_BOILERPLATE_RE = re.compile(
    r"^(?:page\s+\d+(?:\s+of\s+\d+)?|run\s+date\b.*|run\s+time\b.*|"
    r"official\s+results\b.*|unofficial\s+results\b.*|"
    r"(?:general|primary|special|joint)\s+election\b.*|"
    r"report\s+generated\b.*|vote\s+for\s+\d+.*|summary\s+results\s+report.*|"
    r"precinct\s+report\b.*|canvass\s+report\b.*)$",
    re.IGNORECASE,
)
_CRYSTAL_PRECINCT_RE = re.compile(
    r"^(?:(?:precinct|pct\.?)\s*[:#\-]?\s*[A-Za-z0-9]|ward\b[\s#:.-]*\d+[a-z]?)",
    re.IGNORECASE,
)
_CRYSTAL_TURNOUT_RE = re.compile(
    r"(?:registered\s+voters|ballots?\s+cast|voter\s+turnout|total\s+voters|"
    r"cards?\s+cast|times\s+counted|blank\s+ballots|turnout\s*%?)",
    re.IGNORECASE,
)
_CRYSTAL_CONTEST_STAT_RE = re.compile(
    r"^(?:cast\s+votes?|total\s+votes?|under\s*votes?|over\s*votes?|"
    r"unresolved\s+write[\-\s]?ins?|total\s+ballots?|precincts?\s+reporting|"
    r"total\s+cast\s+votes?|votes\s+cast)\s*:?$",
    re.IGNORECASE,
)
_CRYSTAL_COL_HEADER_TOKENS: frozenset[str] = frozenset(
    {
        "choice",
        "candidate",
        "party",
        "early",
        "early voting",
        "absentee",
        "absentee/mail",
        "mail",
        "election day",
        "provisional",
        "total",
        "total votes",
        "votes",
        "%",
        "percent",
        "percentage",
        "absentee voting",
        "ballots cast",
    }
)
_CRYSTAL_NUM_OR_PCT_RE = re.compile(r"^[+-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)\s*%?$")


def _is_crystal_num_or_pct(val: str) -> bool:
    s = val.strip()
    return bool(s and _CRYSTAL_NUM_OR_PCT_RE.match(s))


def _resolve_excel_path_ctx(
    raw_or_path: Path | str | bytes | bytearray,
) -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
    if isinstance(raw_or_path, (bytes, bytearray)):
        raw = bytes(raw_or_path)
        ext = ".xls" if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" else ".xlsx"
        td = tempfile.TemporaryDirectory(prefix="crystal_xlsx_")
        p = Path(td.name) / f"workbook{ext}"
        p.write_bytes(raw)
        return p, td
    return Path(raw_or_path), None


def _sheet_has_crystal_vertical_layout_markers(raw_df: pd.DataFrame) -> bool:
    """Return True when a worksheet exhibits vertical Crystal Reports report blocks (not a grid)."""
    if raw_df.empty:
        return False
    has_standalone_precinct = False
    has_kv_turnout_row = False
    has_choice_header_row = False
    has_report_boilerplate = False
    for i in range(min(30, len(raw_df))):
        cells = [_cell_str(v) for v in raw_df.iloc[i].tolist()]
        populated = [c for c in cells if c]
        if not populated:
            continue
        num_cells = [c for c in populated if _is_crystal_num_or_pct(c)]
        text_cells = [c for c in populated if not _is_crystal_num_or_pct(c)]
        if len(populated) <= 2 and all(_CRYSTAL_BOILERPLATE_RE.match(c) for c in populated):
            has_report_boilerplate = True
        if not num_cells and len(text_cells) == 1 and _CRYSTAL_PRECINCT_RE.match(text_cells[0]):
            has_standalone_precinct = True
        if num_cells and len(text_cells) == 1 and _CRYSTAL_TURNOUT_RE.search(text_cells[0]):
            has_kv_turnout_row = True
        if not num_cells and len(text_cells) >= 2:
            hdr_hits = sum(1 for c in text_cells if c.strip().lower() in _CRYSTAL_COL_HEADER_TOKENS)
            if hdr_hits >= 2 and any(
                c.strip().lower() in ("choice", "candidate") for c in text_cells
            ):
                has_choice_header_row = True
    return (has_standalone_precinct and (has_kv_turnout_row or has_choice_header_row)) or (
        has_report_boilerplate and has_kv_turnout_row and has_choice_header_row
    )


def _matches_crystal_reports_workbook(
    sheets: Sequence[str],
    sample_dfs: Sequence[pd.DataFrame],
) -> bool:
    """Strict Crystal Reports classifier avoiding false positives on ordinary multi-sheet Excel."""
    if not sheets:
        return False
    has_doc_map = any(s.strip().lower() == "document map" for s in sheets)
    page_sheets = [s for s in sheets if s.strip().lower() != "document map"]
    if not page_sheets:
        return False
    homogeneous_page_sheets = len(page_sheets) >= 2 and all(
        _CRYSTAL_PAGE_SHEET_NAME_RE.match(s.strip()) for s in page_sheets
    )

    max_general_cues = 0
    max_strict_cues = 0
    has_vertical_layout = False
    for raw_df in sample_dfs:
        if raw_df.empty:
            continue
        head_txt = " ".join(
            _cell_str(v)
            for i in range(min(30, len(raw_df)))
            for v in raw_df.iloc[i].tolist()
            if _cell_str(v)
        )
        gen_hits = len({m.group(0).strip().lower() for m in _CRYSTAL_CUE_RE.finditer(head_txt)})
        strict_hits = len(
            {m.group(0).strip().lower() for m in _CRYSTAL_STRICT_REPORT_CUE_RE.finditer(head_txt)}
        )
        max_general_cues = max(max_general_cues, gen_hits)
        max_strict_cues = max(max_strict_cues, strict_hits)
        if homogeneous_page_sheets and not has_vertical_layout:
            has_vertical_layout = _sheet_has_crystal_vertical_layout_markers(raw_df)

    if has_doc_map and max_general_cues >= 1:
        return True
    if max_strict_cues >= 1 and max_general_cues >= 2:
        return True
    return homogeneous_page_sheets and has_vertical_layout and max_general_cues >= 2


def is_crystal_reports_precinct_workbook(
    raw_or_path: Path | str | bytes | bytearray,
) -> bool:
    """Detect Crystal Reports paginated election workbooks (``Document map`` + ``Sheet1..N``)."""
    path, td = _resolve_excel_path_ctx(raw_or_path)
    try:
        sheets = list_excel_sheets_calamine(path)
        if not sheets:
            return False
        page_sheets = [s for s in sheets if s.strip().lower() != "document map"]
        if not page_sheets:
            return False
        sample_dfs = [
            read_excel_calamine(path, sheet_name=sname, header=None, dtype=str)
            for sname in page_sheets[:3]
        ]
        return _matches_crystal_reports_workbook(sheets, sample_dfs)
    finally:
        if td is not None:
            td.cleanup()


def parse_crystal_reports_precinct_workbook(
    raw_or_path: Path | str | bytes | bytearray,
    *,
    source_r2_key: str = "",
    source_sha256: str = "",
) -> pd.DataFrame:
    """Parse Crystal Reports paginated Excel workbooks (``Document map`` + ``Sheet1..N``).

    Reads sheets strictly via ``python-calamine`` with ``dtype=str``, extracts ``Document map``
    bookmark labels for unit/precinct recognition, tracks contest/precinct/column-header context
    across page breaks, and emits a flat relational DataFrame with columns:
    ``(page_sheet, contest_name, precinct_or_unit, choice_or_metric, raw_value, row_type)``
    preserving 100% of numeric contest and turnout values.
    """
    _ = (source_r2_key, source_sha256)
    path, td = _resolve_excel_path_ctx(raw_or_path)
    try:
        sheets = list_excel_sheets_calamine(path)
        if not sheets:
            return pd.DataFrame(columns=list(CRYSTAL_REPORTS_COLUMNS))

        doc_map_sheets = [s for s in sheets if s.strip().lower() == "document map"]
        page_sheets = [s for s in sheets if s.strip().lower() != "document map"]
        if not page_sheets:
            return pd.DataFrame(columns=list(CRYSTAL_REPORTS_COLUMNS))

        # Collect Document map bookmarks (e.g. precinct headings in Crystal Reports).
        doc_map_labels: set[str] = set()
        for dm_sheet in doc_map_sheets:
            dm_df = read_excel_calamine(path, sheet_name=dm_sheet, header=None, dtype=str)
            for i in range(len(dm_df)):
                for val in dm_df.iloc[i].tolist():
                    s = _cell_str(val)
                    if s and not _is_crystal_num_or_pct(s):
                        doc_map_labels.add(s.lower())

        # Verify Crystal Reports layout cues on the first few page sheets.
        cached_sheets: dict[str, pd.DataFrame] = {}
        for sname in page_sheets[:3]:
            cached_sheets[sname] = read_excel_calamine(
                path, sheet_name=sname, header=None, dtype=str
            )

        if not _matches_crystal_reports_workbook(
            sheets, [cached_sheets[s] for s in page_sheets[:3]]
        ):
            return pd.DataFrame(columns=list(CRYSTAL_REPORTS_COLUMNS))

        rows: list[dict[str, str]] = []
        current_precinct = ""
        current_contest = ""
        col_headers: dict[int, str] = {}

        for sname in page_sheets:
            raw_df = cached_sheets.get(sname)
            if raw_df is None:
                raw_df = read_excel_calamine(path, sheet_name=sname, header=None, dtype=str)
            if raw_df.empty:
                continue

            for i in range(len(raw_df)):
                cells = [_cell_str(v) for v in raw_df.iloc[i].tolist()]
                populated = [(j, c) for j, c in enumerate(cells) if c]
                if not populated:
                    continue

                # Skip pure Crystal Reports page headers/footers (Run Date, Page N of M, etc.).
                non_empty_texts = [c for _, c in populated]
                if len(populated) <= 2 and all(
                    _CRYSTAL_BOILERPLATE_RE.match(c) for c in non_empty_texts
                ):
                    continue
                # Filter inline boilerplate cells (e.g., "Run Date: ..." alongside "Page 1 of 4").
                if all(
                    _CRYSTAL_BOILERPLATE_RE.match(c)
                    or re.match(r"^\d{1,2}/\d{1,2}/\d{2,4}(?:\s+\d{1,2}:\d{2}.*)?$", c)
                    for c in non_empty_texts
                ):
                    continue

                num_cells = [(j, c) for j, c in populated if _is_crystal_num_or_pct(c)]
                text_cells = [(j, c) for j, c in populated if not _is_crystal_num_or_pct(c)]

                # Detect column header rows (e.g. Choice | Early Voting | Election Day | Total | %).
                if not num_cells and len(text_cells) >= 2:
                    hdr_hits = sum(
                        1 for _, c in text_cells if c.strip().lower() in _CRYSTAL_COL_HEADER_TOKENS
                    )
                    if hdr_hits >= 2 or (hdr_hits >= 1 and any(c == "%" for _, c in text_cells)):
                        col_headers = {j: c for j, c in text_cells}
                        continue

                # Single or pure-text heading row -> Precinct header or Contest header.
                if not num_cells and text_cells:
                    joined = " ".join(c for _, c in text_cells).strip()
                    if _CRYSTAL_BOILERPLATE_RE.match(joined):
                        continue
                    j_low = joined.lower()
                    if _CRYSTAL_PRECINCT_RE.match(joined) or (
                        j_low in doc_map_labels and not _CRYSTAL_TURNOUT_RE.search(joined)
                    ):
                        current_precinct = joined
                        current_contest = ""
                        col_headers = {}
                        continue
                    # Otherwise treat as contest heading (skip very short punctuation/labels).
                    if len(joined) >= 2 and j_low not in _CRYSTAL_COL_HEADER_TOKENS:
                        current_contest = joined
                        continue

                # Data row with numeric/percentage values: preserve 100% of numeric values!
                if num_cells:
                    label_parts = [c for _, c in text_cells if not _CRYSTAL_BOILERPLATE_RE.match(c)]
                    base_label = " ".join(label_parts).strip()
                    if not base_label:
                        base_label = current_contest or "metric"

                    if _CRYSTAL_TURNOUT_RE.search(base_label) or (
                        not current_contest
                        and _CRYSTAL_TURNOUT_RE.search(" ".join(non_empty_texts))
                    ):
                        row_type = "turnout"
                    elif _CRYSTAL_CONTEST_STAT_RE.match(base_label):
                        row_type = "contest_stat"
                    else:
                        row_type = "contest_choice"

                    eff_contest = "" if row_type == "turnout" else current_contest
                    multi_num = len(num_cells) > 1
                    for col_idx, raw_val in num_cells:
                        col_hdr = col_headers.get(col_idx, "")
                        if multi_num and col_hdr:
                            metric_label = f"{base_label} | {col_hdr}"
                        elif multi_num:
                            metric_label = f"{base_label} | col_{col_idx}"
                        else:
                            metric_label = base_label
                        rows.append(
                            {
                                "page_sheet": sname,
                                "contest_name": eff_contest,
                                "precinct_or_unit": current_precinct,
                                "choice_or_metric": metric_label,
                                "raw_value": raw_val,
                                "row_type": row_type,
                            }
                        )

        if not rows:
            return pd.DataFrame(columns=list(CRYSTAL_REPORTS_COLUMNS))
        return pd.DataFrame(rows, columns=list(CRYSTAL_REPORTS_COLUMNS), dtype=str)
    finally:
        if td is not None:
            td.cleanup()


_UNSAFE_XML_DTD_RE = re.compile(rb"<!\s*(?:ENTITY|DOCTYPE)\b", re.IGNORECASE)
_UNSAFE_XML_DTD_TEXT_RE = re.compile(r"<!\s*(?:ENTITY|DOCTYPE)\b", re.IGNORECASE)
_CAMEL_TO_SNAKE_1 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_TO_SNAKE_2 = re.compile(r"([a-z0-9])([A-Z])")
_EVAG_STATE_KEY_RE = re.compile(
    r"(?:^|[/\\_\-])([A-Za-z]{2})_(?:ballot_rules|election_offices|evag)\b",
    re.IGNORECASE,
)


def _xml_strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _to_snake_case(name: str) -> str:
    s = _CAMEL_TO_SNAKE_1.sub(r"\1_\2", name.strip())
    s = _CAMEL_TO_SNAKE_2.sub(r"\1_\2", s)
    s = re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()
    return s or "field"


def _flatten_xml_element(elem: ET.Element, prefix: str = "") -> dict[str, str]:
    """Recursively flatten XML element attributes and child elements into snake_case keys."""
    out: dict[str, list[str]] = {}

    def _add(key: str, val: str) -> None:
        cleaned = re.sub(r"\s+", " ", val).strip()
        if not cleaned:
            return
        bucket = out.setdefault(key, [])
        if cleaned not in bucket:
            bucket.append(cleaned)

    for attr_k, attr_v in elem.attrib.items():
        k_snake = _to_snake_case(_xml_strip_ns(attr_k))
        full_k = f"{prefix}_{k_snake}" if prefix else k_snake
        _add(full_k, attr_v)

    children = list(elem)
    if not children:
        txt = (elem.text or "").strip()
        if txt:
            key = prefix or _to_snake_case(_xml_strip_ns(elem.tag))
            _add(key, txt)
    else:
        txt = (elem.text or "").strip()
        if txt:
            key = f"{prefix}_text" if prefix else "text"
            _add(key, txt)
        for ch in children:
            ch_tag = _to_snake_case(_xml_strip_ns(ch.tag))
            ch_prefix = f"{prefix}_{ch_tag}" if prefix else ch_tag
            sub = _flatten_xml_element(ch, ch_prefix)
            for sk, sv in sub.items():
                _add(sk, sv)

    return {k: " | ".join(vals) for k, vals in out.items()}


def _find_evag_record_elements(root: ET.Element) -> tuple[list[ET.Element], dict[str, str]]:
    """Locate repeating EVAG XML record nodes and collect ancestor scalar metadata."""
    ancestor_meta: dict[str, str] = {}
    for ak, av in root.attrib.items():
        v = re.sub(r"\s+", " ", av).strip()
        if v:
            ancestor_meta[_to_snake_case(_xml_strip_ns(ak))] = v

    record_tag_hints = {
        "election_office",
        "office",
        "local_election_office",
        "jurisdiction",
        "ballot_rule",
        "rule",
        "deadline",
        "election",
        "voter_type",
        "record",
        "item",
        "row",
    }

    def _descend(node: ET.Element, meta: dict[str, str]) -> tuple[list[ET.Element], dict[str, str]]:
        children = list(node)
        if not children:
            return [], meta
        local_meta = dict(meta)
        tag_groups: dict[str, list[ET.Element]] = {}
        for ch in children:
            ch_tag = _to_snake_case(_xml_strip_ns(ch.tag))
            if not list(ch) and not ch.attrib and (ch.text or "").strip():
                local_meta.setdefault(ch_tag, re.sub(r"\s+", " ", ch.text or "").strip())
            else:
                tag_groups.setdefault(ch_tag, []).append(ch)

        # Prefer a direct group matching known EVAG record tags (even if count == 1).
        for hint_tag in record_tag_hints:
            if hint_tag in tag_groups:
                return tag_groups[hint_tag], local_meta

        # Prefer the largest repeating child group (>= 2 elements sharing a tag).
        repeating = [grp for grp in tag_groups.values() if len(grp) >= 2]
        if repeating:
            best = max(repeating, key=len)
            return best, local_meta

        # Single wrapper container (e.g. <State><Offices><Office>...</Office></Offices></State>):
        # descend into it while preserving sibling scalar metadata.
        if len(tag_groups) == 1:
            only_elem = next(iter(tag_groups.values()))[0]
            for ak, av in only_elem.attrib.items():
                v = re.sub(r"\s+", " ", av).strip()
                if v:
                    local_meta.setdefault(_to_snake_case(_xml_strip_ns(ak)), v)
            sub_recs, sub_meta = _descend(only_elem, local_meta)
            if sub_recs:
                return sub_recs, sub_meta

        # Multiple distinct structured sections (e.g. <ballot_rules><registration><deadlines>):
        # treat each structured child section as one row with section_name.
        struct_children = [ch for ch in children if list(ch) or ch.attrib]
        if struct_children:
            return struct_children, local_meta
        return [], local_meta

    return _descend(root, ancestor_meta)


def parse_fvap_evag_xml_bytes(
    raw_bytes: bytes,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    source_group: str = "fvap_evag",
    source_trust: str = "official_or_primary",
    max_decompressed_bytes: int = MAX_DECOMPRESSED_XML_BYTES,
) -> pd.DataFrame:
    """Parse FVAP EVAG XML (``*_ballot_rules.xml``, ``*_election_offices.xml``) fail-closed.

    Rejects any ``<!ENTITY`` or ``<!DOCTYPE`` declaration on BOTH raw bytes and decoded Unicode
    text (blocking UTF-16LE/BE XXE/DTD bypasses), bounds ``.gz`` decompression to prevent zip
    bombs, flattens XML records into clean ``snake_case`` columns, attaches ``state_abbr`` and
    provenance columns, and normalizes empty strings to SQL ``NULL``.
    """
    if not raw_bytes:
        return pd.DataFrame()
    data = _decompress_gzip_bounded(
        raw_bytes, max_bytes=max_decompressed_bytes, context=source_r2_key
    )
    if _UNSAFE_XML_DTD_RE.search(data):
        raise ValueError(
            f"unsafe_xml_entity_or_doctype_blocked: refusing DTD/ENTITY in {source_r2_key!r}"
        )

    text = decode_text_bytes(data).strip()
    if not text:
        return pd.DataFrame()
    if _UNSAFE_XML_DTD_TEXT_RE.search(text):
        raise ValueError(
            f"unsafe_xml_entity_or_doctype_blocked: refusing DTD/ENTITY in {source_r2_key!r}"
        )
    root = ET.fromstring(text)
    root_tag = _to_snake_case(_xml_strip_ns(root.tag))

    rk_low = source_r2_key.lower()
    if "ballot_rules" in rk_low or "ballot_rule" in root_tag:
        doc_type = "ballot_rules"
    elif "election_offices" in rk_low or "office" in root_tag:
        doc_type = "election_offices"
    else:
        doc_type = root_tag

    rec_elems, ancestor_meta = _find_evag_record_elements(root)
    eff_state = (state_abbr or "").strip().upper()
    if not eff_state:
        for cand_k in ("state_abbr", "state_code", "abbr", "abbreviation", "state"):
            val = ancestor_meta.get(cand_k, "").strip()
            if len(val) == 2 and val.isalpha():
                eff_state = val.upper()
                break
    if not eff_state:
        m_st = _EVAG_STATE_KEY_RE.search(source_r2_key)
        if m_st is not None:
            eff_state = m_st.group(1).upper()

    rows: list[dict[str, Any]] = []
    if rec_elems:
        distinct_tags = {_to_snake_case(_xml_strip_ns(el.tag)) for el in rec_elems}
        include_section_tag = len(distinct_tags) > 1
        for el in rec_elems:
            flat = _flatten_xml_element(el)
            row: dict[str, Any] = dict(ancestor_meta)
            if include_section_tag:
                row["evag_section"] = _to_snake_case(_xml_strip_ns(el.tag))
            row.update(flat)
            row["state_abbr"] = eff_state or str(row.get("state_abbr") or "").upper()
            row["evag_doc_type"] = doc_type
            rows.append(row)
    else:
        flat_root = _flatten_xml_element(root)
        if flat_root:
            flat_root["state_abbr"] = eff_state
            flat_root["evag_doc_type"] = doc_type
            rows.append(flat_root)

    if not rows:
        return pd.DataFrame()

    cols = list(dict.fromkeys(k for r in rows for k in r))
    df = pd.DataFrame([{c: r.get(c) for c in cols} for r in rows], columns=cols)
    df.columns = _make_unique_col_names([_to_snake_case(c) for c in df.columns])
    df = normalize_empty_strings_to_null(df)

    df["_source_r2_key"] = source_r2_key
    df["_source_sha256"] = source_sha256
    df["_source_group"] = source_group
    df["_source_trust"] = source_trust
    return df


# ---------------------------------------------------------------------------
# Generic .NET DataSet XML (<NewDataSet><Table> / <Table1>) flattener (W2A)
# ---------------------------------------------------------------------------

MAX_STATA_DTA_BYTES: int = 128 * 1024 * 1024  # 128 MiB cap for pandas.read_stata

_SUPERSEDED_STATA_DTA_TOKENS: tuple[str, ...] = (
    "hall_vbm/analysis.dta",
    "hall_vbm_analysis.dta",
)

ACS_20191_SEQ0178_23_HEADERS: tuple[str, ...] = (
    "fileid",
    "filetype",
    "stusab",
    "chariter",
    "sequence",
    "logrecno",
    "b29001_001",
    "b29001_002",
    "b29001_003",
    "b29001_004",
    "b29001_005",
    "b29002_001",
    "b29002_002",
    "b29002_003",
    "b29002_004",
    "b29002_005",
    "b29002_006",
    "b29002_007",
    "b29002_008",
    "b29003_001",
    "b29003_002",
    "b29003_003",
    "b29004_001",
)

_ACS_20191_SEQ0178_RE = re.compile(r"(?:^|/)[em]20191([a-z]{2})0178000\.txt$", re.IGNORECASE)
_ACS_20191_GEO_RE = re.compile(r"(?:^|/)g20191([a-z]{2})\.csv$", re.IGNORECASE)


def _decode_and_guard_xml_bytes(
    raw_bytes: bytes,
    *,
    source_r2_key: str,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_XML_BYTES,
) -> str:
    """Decompress optional gzip, reject UTF-8/UTF-16 DTD/XXE bombs, and decode XML text."""
    if not raw_bytes:
        return ""
    data = _decompress_gzip_bounded(
        raw_bytes, max_bytes=max_decompressed_bytes, context=source_r2_key
    )
    if _UNSAFE_XML_DTD_RE.search(data):
        raise ValueError(
            f"unsafe_xml_entity_or_doctype_blocked: refusing DTD/ENTITY in {source_r2_key!r}"
        )

    # Handle UTF-16LE/BE with OR without BOM explicitly before running text-level DTD guard.
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", errors="replace").lstrip("\ufeff")
    else:
        utf16_enc = detect_bomless_utf16(data)
        if utf16_enc is not None:
            text = data.decode(utf16_enc, errors="replace").lstrip("\ufeff")
        else:
            text = decode_text_bytes(data)

    if _UNSAFE_XML_DTD_TEXT_RE.search(text) or _UNSAFE_XML_DTD_TEXT_RE.search(
        text.replace("\x00", "")
    ):
        raise ValueError(
            f"unsafe_xml_entity_or_doctype_blocked: refusing DTD/ENTITY in {source_r2_key!r}"
        )
    return text.strip()


_UTF16_XML_DECL_RE = re.compile(
    r'^(<\?xml\b[^>]*?encoding=["\'])utf-16(?:le|be)?(["\'][^>]*?\?>)',
    re.IGNORECASE,
)


def prepare_xml_text_for_et(text: str) -> str:
    """Normalize UTF-16 XML encoding declaration after decoding to Python ``str``."""
    return _UTF16_XML_DECL_RE.sub(r"\1utf-8\2", text, count=1)


def parse_dotnet_dataset_xml_bytes(
    raw_bytes: bytes,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_group: str = "",
    source_trust: str = "official_or_primary",
    max_decompressed_bytes: int = MAX_DECOMPRESSED_XML_BYTES,
) -> pd.DataFrame:
    """Parse ``.NET`` DataSet XML (``<NewDataSet><Table>`` / ``<Table1>``) fail-closed.

    Reuses the DTD/XXE guard (blocking UTF-8 and UTF-16LE/BE ``<!DOCTYPE`` / ``<!ENTITY``
    declarations before ``ElementTree.fromstring``), bounds ``.gz`` decompression, flattens
    every structured child table element into clean ``snake_case`` columns (preserving an
    ``xml_table`` discriminator when multiple distinct table tags appear, e.g., Nebraska
    TotalVote ``<Table>`` race metadata + ``<Table1>`` candidate rows), and enforces the
    central PII column gate.
    """
    text = _decode_and_guard_xml_bytes(
        raw_bytes,
        source_r2_key=source_r2_key,
        max_decompressed_bytes=max_decompressed_bytes,
    )
    if not text:
        return pd.DataFrame()

    parse_text = prepare_xml_text_for_et(text)
    try:
        root = ET.fromstring(parse_text)
    except ET.ParseError as exc:
        raise ValueError(f"dotnet_dataset_xml_parse_error({source_r2_key}): {exc}") from exc

    children = [ch for ch in list(root) if list(ch) or ch.attrib]
    if not children:
        flat_root = _flatten_xml_element(root)
        if not flat_root:
            return pd.DataFrame()
        rows: list[dict[str, Any]] = [flat_root]
    else:
        distinct_tags = {_to_snake_case(_xml_strip_ns(ch.tag)) for ch in children}
        include_table_col = len(distinct_tags) > 1
        rows = []
        for ch in children:
            flat = _flatten_xml_element(ch)
            if not flat:
                continue
            row: dict[str, Any] = {}
            if include_table_col:
                row["xml_table"] = _to_snake_case(_xml_strip_ns(ch.tag))
            row.update(flat)
            rows.append(row)

    if not rows:
        return pd.DataFrame()

    cols = list(dict.fromkeys(k for r in rows for k in r))
    df = pd.DataFrame([{c: r.get(c) for c in cols} for r in rows], columns=cols)
    df.columns = _make_unique_col_names([_to_snake_case(c) for c in df.columns])
    df = normalize_empty_strings_to_null(df)

    pii_dec = classify_pii_columns(
        list(df.columns), r2_key=source_r2_key, enforce_license_gate=False
    )
    if not pii_dec.get("admissible"):
        raise ValueError(
            f"pii_col_gate_blocked({source_r2_key}): {pii_dec.get('reason')} "
            f"blocked={list(pii_dec.get('real_pii_cols') or [])}"
        )
    df, _ = sanitize_dataframe_for_silver(df, pii_dec, context=source_r2_key)

    df["_source_r2_key"] = source_r2_key
    df["_source_sha256"] = source_sha256
    df["_source_group"] = source_group
    df["_source_trust"] = source_trust
    return df


# ---------------------------------------------------------------------------
# Safe Stata .dta reader (non-superseded small files only, PII-gated)
# ---------------------------------------------------------------------------


def is_superseded_stata_dta(r2_key: str) -> bool:
    """Return True for Stata ``.dta`` files already superseded/normalized in silver."""
    low = (r2_key or "").replace("\\", "/").lower()
    return any(tok in low for tok in _SUPERSEDED_STATA_DTA_TOKENS)


def read_stata_dta_safe(
    path_or_bytes: Path | bytes,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_group: str = "",
    source_trust: str = "civic_or_academic_reference",
    max_bytes: int = MAX_STATA_DTA_BYTES,
) -> pd.DataFrame:
    """Safely load a non-superseded Stata ``.dta`` file with size cap and PII gate.

    Skips superseded files (e.g. ``hall_vbm/analysis.dta``) by returning an empty frame,
    handles optional ``.dta.gz`` decompression bounded by ``max_bytes``, normalizes columns
    to ``snake_case``, enforces ``classify_pii_columns`` fail-closed, and stamps provenance.
    """
    if is_superseded_stata_dta(source_r2_key):
        return pd.DataFrame()

    if isinstance(path_or_bytes, (bytes, bytearray)):
        raw = bytes(path_or_bytes)
        if not raw:
            return pd.DataFrame()
        if raw[:2] == b"\x1f\x8b":
            raw = _decompress_gzip_bounded(raw, max_bytes=max_bytes, context=source_r2_key)
        elif len(raw) > max_bytes:
            raise ValueError(f"stata_dta_size_exceeded({source_r2_key}): {len(raw)} > {max_bytes}")
        source_io: Any = io.BytesIO(raw)
    else:
        p = Path(path_or_bytes)
        sz = p.stat().st_size
        if sz == 0:
            return pd.DataFrame()
        if p.name.lower().endswith(".gz"):
            raw = _decompress_gzip_bounded(
                p.read_bytes(), max_bytes=max_bytes, context=source_r2_key
            )
            source_io = io.BytesIO(raw)
        else:
            if sz > max_bytes:
                raise ValueError(f"stata_dta_size_exceeded({source_r2_key}): {sz} > {max_bytes}")
            source_io = p

    try:
        df = pd.read_stata(source_io, convert_categoricals=False)
    except Exception as exc:
        raise ValueError(f"stata_dta_read_error({source_r2_key}): {exc}") from exc

    if df.empty:
        return pd.DataFrame()

    df.columns = _make_unique_col_names([_to_snake_case(str(c)) for c in df.columns])
    pii_dec = classify_pii_columns(
        list(df.columns), r2_key=source_r2_key, enforce_license_gate=False
    )
    if not pii_dec.get("admissible"):
        raise ValueError(
            f"pii_col_gate_blocked({source_r2_key}): {pii_dec.get('reason')} "
            f"blocked={list(pii_dec.get('real_pii_cols') or [])}"
        )
    df, _ = sanitize_dataframe_for_silver(df, pii_dec, context=source_r2_key)
    df = normalize_empty_strings_to_null(df)

    df["_source_r2_key"] = source_r2_key
    df["_source_sha256"] = source_sha256
    df["_source_group"] = source_group
    df["_source_trust"] = source_trust
    return df


# ---------------------------------------------------------------------------
# ACS 2019 1-year Summary File seq 0178 (23-col comma header + g20191<st> join)
# ---------------------------------------------------------------------------


def is_acs_20191_seq0178_member(member_name: str) -> bool:
    """Return True for headerless Census ACS 2019 1-year seq 0178 estimate/MOE text files."""
    norm = (member_name or "").replace("\\", "/")
    return _ACS_20191_SEQ0178_RE.search(norm) is not None


def _parse_acs_20191_geo_csv(geo_text: str) -> pd.DataFrame:
    """Extract key geographic metadata columns keyed by ``logrecno`` from ``g20191<st>.csv``."""
    rows: list[dict[str, str]] = []
    for row in csv.reader(io.StringIO(geo_text)):
        if len(row) < 50:
            continue
        logrecno = row[4].strip()
        if not logrecno:
            continue
        rows.append(
            {
                "logrecno": logrecno,
                "sumlevel": row[2].strip(),
                "component": row[3].strip(),
                "state_fips": row[9].strip(),
                "geoid": row[48].strip(),
                "geo_name": row[49].strip(),
            }
        )
    if not rows:
        return pd.DataFrame(
            columns=["logrecno", "sumlevel", "component", "state_fips", "geoid", "geo_name"]
        )
    return pd.DataFrame(rows).drop_duplicates(subset=["logrecno"], keep="first")


def parse_acs_20191_seq0178_csv(
    raw_bytes: bytes,
    *,
    member_name: str,
    geo_csv_bytes: bytes | None = None,
    source_r2_key: str = "",
    source_sha256: str = "",
    source_group: str = "census_cvap",
    source_trust: str = "official_or_primary",
) -> pd.DataFrame:
    """Parse headerless Census ACS 2019 1-year seq 0178 (``e20191<st>0178000.txt`` / ``m...``).

    Applies the explicit 23-column comma header (``FILEID``..``LOGRECNO`` + CVAP tables
    ``B29001``..``B29004``), tags ``measure_type`` (``estimate`` vs ``margin_of_error``),
    and left-joins optional sibling ``g20191<st>.csv`` geographic identifiers on ``LOGRECNO``.
    """
    text = decode_text_bytes(raw_bytes)
    if not text.strip():
        return pd.DataFrame()

    parsed_rows: list[list[str]] = []
    for row in csv.reader(io.StringIO(text)):
        if not any(cell.strip() for cell in row):
            continue
        if len(row) != len(ACS_20191_SEQ0178_23_HEADERS):
            raise ValueError(
                f"acs_20191_seq0178_col_count_mismatch({member_name}): "
                f"expected {len(ACS_20191_SEQ0178_23_HEADERS)}, got {len(row)}"
            )
        parsed_rows.append([cell.strip() for cell in row])

    if not parsed_rows:
        return pd.DataFrame()

    df = pd.DataFrame(parsed_rows, columns=list(ACS_20191_SEQ0178_23_HEADERS))
    base = (member_name or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    df["measure_type"] = "margin_of_error" if base.startswith("m20191") else "estimate"

    if geo_csv_bytes:
        geo_df = _parse_acs_20191_geo_csv(decode_text_bytes(geo_csv_bytes))
        if not geo_df.empty:
            df = df.merge(geo_df, on="logrecno", how="left")

    df = normalize_empty_strings_to_null(df)
    if source_r2_key:
        df["_source_r2_key"] = source_r2_key
        df["_source_sha256"] = source_sha256
        df["_source_group"] = source_group
        df["_source_trust"] = source_trust
    return df
