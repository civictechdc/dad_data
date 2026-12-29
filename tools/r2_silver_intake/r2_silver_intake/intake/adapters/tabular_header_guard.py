"""Decide delimited layouts from bounded record samples and split Arlo reports locally."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
import csv
from dataclasses import dataclass
from datetime import date
import re
from typing import Any

import pandas as pd

from r2_silver_intake.intake.pii_policy import normalize_policy_col_name

SAMPLE_ROWS = 20
_GHCN_COLUMNS = (
    "station_id",
    "obs_date",
    "element",
    "value",
    "m_flag",
    "q_flag",
    "s_flag",
    "obs_time",
)
_ZONE_RE = re.compile(r"[A-Z]{2}[0-9]+")
_ARLO_BANNER = re.compile(r"#{4,}(?:[ \t]+(.+?)[ \t]+#{4,})?")


_CENSUS_GEOID_RE = re.compile(r"^(?:\d{11,15}|\d{5})$")
_NOAA_STATION_RE = re.compile(r"^US(?=.*\d)[A-Z0-9]{9}$")
_PURE_NUMBER_RE = re.compile(
    r"^[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?)$"
)
_PLAIN_NONNEG_INT_RE = re.compile(r"^(?:0|[1-9]\d*)$")
_DATE_CELL_RE = re.compile(
    r"^(?:\d{4}[-_/]\d{2}[-_/]\d{2}|\d{1,2}[-_/]\d{1,2}[-_/]\d{4}|"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))$"
)
_NUMBERED_FORM_ITEM_RE = re.compile(r"^\d+[.)]$")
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
    if _ZONE_RE.fullmatch(s):
        return "zone"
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

    Recognizes complete GHCN-Daily records and matching data signatures, including
    state-zone codes. Other supported formats include:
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

    if _is_daily_observation(r0) or (r1 and _matches_data_signature([r0, r1])):
        return True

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


def _is_daily_observation(row: Sequence[str]) -> bool:
    """Match the complete GHCN-Daily record, including global station and element codes."""
    if len(row) != len(_GHCN_COLUMNS):
        return False
    station, day, element, value, *flags, time = (c.strip() for c in row)
    if not (
        re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}", station)
        and re.fullmatch(r"[0-9]{8}", day)
        and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{2}", element)
        and re.fullmatch(r"[+-]?[0-9]+", value)
        and all(len(flag) <= 1 for flag in flags)
        and (not time or re.fullmatch(r"[0-9]{4}", time))
    ):
        return False
    try:
        date.fromisoformat(day)
    except ValueError:
        return False
    return True


def _matches_data_signature(rows: Sequence[Sequence[str]]) -> bool:
    """Require a data token and agreement across sampled records, including narrow zone files."""
    first = rows[0]
    if len(first) < 2 or len(rows) < 2:
        return False
    kinds = [_coarse_val_type(c) for c in first]
    if not any(
        kind in {"zone", "geoid"} or (kind == "num" and not _is_year_header_token(cell))
        for kind, cell in zip(kinds, first, strict=True)
    ):
        return False
    if is_sequential_ordinal_header(first, rows[1]):
        return False
    return all(
        len(row) == len(first)
        and all(_coarse_val_type(cell) == k for cell, k in zip(row, kinds, strict=True))
        for row in rows[1:]
    )


@dataclass(frozen=True)
class HeaderlessLayout:
    """Output columns and, for repeated-label records, the exact source prefix to verify."""

    columns: tuple[str, ...]
    keys: tuple[str, ...] = ()


def detect_headerless_layout(rows: Sequence[Sequence[str]]) -> HeaderlessLayout | None:
    """Recognize named layouts before falling back to positional data columns."""
    sample = rows[:SAMPLE_ROWS]
    if not sample:
        return None
    first = sample[0]
    if _is_daily_observation(first):
        return HeaderlessLayout(_GHCN_COLUMNS)

    width = len(first)
    k = width // 2
    if k >= 2 and width == 2 * k and len(sample) > 1:
        keys = tuple(first[:k])
        labels = tuple(key.strip() for key in keys)
        if (
            all(any(c.isalpha() for c in key) and not _ZONE_RE.fullmatch(key) for key in labels)
            and len(set(labels)) == k
            and all(len(r) == width and tuple(r[:k]) == keys for r in sample[1:])
            and any(r[k:] != first[k:] for r in sample[1:])
        ):
            return HeaderlessLayout(labels, keys)
    if _matches_data_signature(sample):
        return HeaderlessLayout(tuple(f"col_{i}" for i in range(width)))
    return None


def decode_positional_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Apply known schemas when the pandas reader has already kept row zero as data."""
    if df.shape[1] < 4 or any(col != f"col_{i}" for i, col in enumerate(df.columns)):
        return df
    sample = df.head(SAMPLE_ROWS).astype("string").fillna("").values.tolist()
    layout = detect_headerless_layout(sample)
    if layout is None or list(layout.columns) == list(df.columns):
        return df
    for i, key in enumerate(layout.keys):
        if not df.iloc[:, i].eq(key).fillna(False).all():
            raise ValueError(f"csv_repeated_key_mismatch: column={i}")
    return df.iloc[:, len(layout.keys) :].set_axis(layout.columns, axis=1, copy=False)


def has_uniform_trailer(width: int, rows: Sequence[Sequence[str]]) -> bool:
    """Only complete, nonblank CSV records count toward the 90% alignment threshold."""
    sample = rows[:SAMPLE_ROWS]
    matches = sum(len(row) == width + 1 and row[-1] == "" for row in sample)
    return bool(sample) and matches * 10 >= len(sample) * 9


def iter_csv_lines(text: str) -> Iterator[str]:
    """Yield original physical lines without copying the entire input into a list or buffer."""
    start = 0
    for match in re.finditer(r"\r\n?|\n", text):
        yield text[start : match.end()]
        start = match.end()
    if start < len(text):
        yield text[start:]


def _arlo_markers(text: str, delimiter: str) -> Iterator[tuple[int, int, str]]:
    """Yield source offsets only for unquoted, whole-record section markers."""
    if "####" not in text:
        return
    end = 0

    def lines() -> Iterator[str]:
        nonlocal end
        for line in iter_csv_lines(text):
            end += len(line)
            yield line

    start = 0
    for row in csv.reader(lines(), delimiter=delimiter):
        if len(row) == 1 and row[0].lstrip().startswith("####"):
            # Match the source record so that even a quoted single-field comment is safe.
            match = _ARLO_BANNER.fullmatch(text[start:end].strip())
            if match:
                name = re.sub(r"[^A-Za-z0-9_-]+", "_", match[1] or "").strip("_")
                yield start, end, name
        start = end


def iter_arlo_sections(text: str, delimiter: str) -> Iterator[tuple[str, str]]:
    """Yield a preamble and successive bodies only when there is a real section marker."""
    start = 0
    name = ""
    for i, (pos, end, label) in enumerate(_arlo_markers(text, delimiter), start=1):
        yield name, text[start:pos]
        name = label or f"section_{i}"
        start = end
    if start:
        yield name, text[start:]


def split_arlo_sections(text: str) -> list[tuple[str, str]]:
    """Return nonempty named CSV sections for callers that handle provenance per member."""
    sections = list(iter_arlo_sections(text, ","))
    if not sections and text.strip():
        return [("section_0", text)]
    return [(n or "section_0", body) for n, body in sections if body.strip()]


def read_arlo_sections(
    text: str,
    *,
    read_section: Callable[..., tuple[pd.DataFrame, dict[str, Any]]],
    r2_key: str,
    delimiter: str | None,
    has_header: bool | None,
    max_bad_rows: int,
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    """Parse heterogeneous sections independently, with one file-wide rejection budget."""
    counts = dict.fromkeys(
        (
            "raw_rows",
            "silver_rows",
            "banner_rows",
            "header_rows",
            "blank_rows",
            "bad_rows",
            "orphan_footer_rows_dropped",
        ),
        0,
    )
    frames: list[pd.DataFrame] = []
    trailing = False
    for name, body in iter_arlo_sections(text, delimiter or ","):
        counts["banner_rows"] += int(bool(name))
        if not body.strip():
            counts["blank_rows"] += sum(1 for _ in iter_csv_lines(body))
            continue
        section = name or "section_0"
        frame, stats = read_section(
            body,
            r2_key=f"{r2_key}::{section}",
            delimiter=delimiter,
            has_header=has_header,
            max_bad_rows=max_bad_rows - counts["bad_rows"],
        )
        for key in counts:
            counts[key] += stats.get(key, 0)
        trailing |= stats["has_trailing_comma"]
        if "_section" in frame:
            raise ValueError("arlo_section_column_conflict: source already contains _section")
        frame["_section"] = section
        frames.append(frame)
    if not counts["banner_rows"]:
        return None
    data = pd.concat(frames, ignore_index=True, sort=False) if frames else pd.DataFrame()
    return data, {
        **counts,
        "delimiter": delimiter or ",",
        "has_header": counts["header_rows"] > 0,
        "has_trailing_comma": trailing,
        "is_multi_section": True,
    }
