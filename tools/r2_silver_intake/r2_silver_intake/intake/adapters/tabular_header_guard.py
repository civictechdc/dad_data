"""Decide delimited layouts from bounded record samples and split Arlo reports locally."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
import csv
from dataclasses import dataclass
from datetime import date
import re
from typing import Any

import pandas as pd

from r2_silver_intake.intake.gold_bridge_geo_tables import VALID_STATE_ABBRS
from r2_silver_intake.intake.pii_policy import normalize_policy_col_name
from r2_silver_intake.intake.schema_probe import probe_csv_dialect_and_header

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
NYC_EDLEVEL_FIELDS = (
    "ad",
    "ed",
    "county",
    "edad_status",
    "event",
    "party_independent_body",
    "office_position_title",
    "district_key",
    "vote_for",
    "unit_name",
    "tally",
)
_EDLEVEL_LABELS = frozenset(NYC_EDLEVEL_FIELDS) | {"status", "party", "office", "district", "unit"}
_ZONE_RE = re.compile(r"[A-Z]{2}[0-9]{3}")
_ARLO_BANNER = re.compile(r'#{4,}([^#"\r\n]*)(?:#{4,})?')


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
        "jurisdiction",
        "town",
        "ward",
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
    if _ZONE_RE.fullmatch(s) and s[:2] in VALID_STATE_ABBRS:
        return "zone"
    if _CENSUS_GEOID_RE.match(s):
        return "geoid"
    if _NOAA_STATION_RE.match(s):
        return "station"
    if _is_pure_number_cell(s):
        return "num"
    return "text"


_NUMBERED_HEADER_DATA_VALUES: frozenset[str] = frozenset(
    {"democratic", "republican", "undeclared", "total", "totals"}
)
_NUMBERED_HEADER_LABELS: frozenset[str] = _SEMANTIC_HEADER_TOKENS - _NUMBERED_HEADER_DATA_VALUES
_SHORT_CODE_RE = re.compile(r"^(?:[A-Z]{2})?\d{1,4}$")


def _is_plausible_header_code(token: str) -> bool:
    if token.isdigit():
        return _is_year_header_token(token) or int(token) <= 200
    # Reject 5-char US state + 3-digit NWS forecast zone codes (e.g. NM201, AZ204).
    return not (len(token) == 5 and token[:2] in VALID_STATE_ABBRS)


def is_numbered_header(row: Sequence[str], row1: Sequence[str] | None = None) -> bool:
    """Keep schema labels paired with distinct short codes without eating vote/zone rows."""
    cells = [c.strip() for c in row if c.strip()]
    codes = [c for c in cells if _SHORT_CODE_RE.fullmatch(c)]
    labels = [c for c in cells if not _SHORT_CODE_RE.fullmatch(c)]
    if not (
        0 < len(labels) < len(cells)
        and len(set(codes)) == len(codes)
        and all(normalize_policy_col_name(c) in _NUMBERED_HEADER_LABELS for c in labels)
        and all(_is_plausible_header_code(c) for c in codes)
    ):
        return False
    if row1 is not None:
        r0 = [str(c).strip() for c in row]
        r1 = [str(c).strip() for c in row1]
        if r0 and r1 and r0[0] and r0[0] == r1[0]:
            return False
        m = min(len(r0), len(r1))
        repeated_non_num = sum(
            1 for i in range(m) if r0[i] and not _is_pure_number_cell(r0[i]) and r0[i] == r1[i]
        )
        if repeated_non_num >= 2:
            return False
    return True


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
    - Wide records with at least four populated cells and dense or aligned numbers.
      A sparse row with a single count needs two repeated dimensions and an aligned count.

    Guards against false positives on year-indexed column headers like
    ``County, State, 2018, 2020, 2022, 2024``.
    """
    r0 = ["" if (v is None or pd.isna(v)) else str(v).strip() for v in row0]
    r1: list[str] | None = None
    if row1 is not None:
        r1 = ["" if (v is None or pd.isna(v)) else str(v).strip() for v in row1]
    if len(r0) < 2 or is_numbered_header(r0, r1):
        return False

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

    num_flags0 = [_is_pure_number_cell(c) for c in r0]
    num_cells0 = [c for c, flag in zip(r0, num_flags0, strict=True) if flag]
    num_count0 = len(num_cells0)
    # A sparse record with a lone count still needs two repeated dimensions
    # and the same numeric column below. Density alone cannot establish it.
    if num_count0 == 0 or (num_count0 > 1 and sum(bool(c) for c in r0) < 4):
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
    """Require strong data evidence and matching, nonempty observations per column."""
    first = rows[0]
    if len(first) < 2 or len(rows) < 2 or any(len(r) != len(first) for r in rows[1:]):
        return False
    kinds = [_coarse_val_type(c) for c in first]
    numbers = [
        c.strip()
        for c, kind in zip(first, kinds, strict=True)
        if kind == "num" and not _is_year_header_token(c)
    ]
    strong_token = any(k in {"zone", "geoid", "station"} for k in kinds) or any(
        _DATE_CELL_RE.fullmatch(c) or re.fullmatch(r"[+-]?\d+\.\d+|\d{5,}", c) for c in numbers
    )
    if not strong_token and (len(numbers) < 2 or len(numbers) * 5 < len(first) * 2):
        return False
    if is_numbered_header(first, rows[1]) or is_sequential_ordinal_header(first, rows[1]):
        return False
    for i, kind in enumerate(kinds):
        if kind != "empty":
            observed = {_coarse_val_type(row[i]) for row in rows[1:] if row[i].strip()}
            if observed != {kind}:
                return False
    return True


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
        fields = tuple(map(normalize_policy_col_name, labels))
        # A sorted export can repeat every dimension for the entire sample. Require
        # actual EDLevel labels, or the exact two-label AD/ED numeric lookup.
        known_keys = (k >= 4 and set(fields) <= _EDLEVEL_LABELS) or (
            fields == ("ad", "ed") and all(c.strip().isdigit() for r in sample for c in r[k:])
        )
        if (
            known_keys
            and len(set(fields)) == k
            and all(len(r) == width and tuple(r[:k]) == keys for r in sample[1:])
            and any(r[k:] != first[k:] for r in sample[1:])
        ):
            return HeaderlessLayout(labels, keys)
    if _matches_data_signature(sample):
        return HeaderlessLayout(tuple(f"col_{i}" for i in range(width)))
    return None


def infer_csv_header(
    rows: Sequence[Sequence[str]], *, probe_has_header: bool
) -> tuple[bool, HeaderlessLayout | None]:
    """Recheck the physical-line probe against complete records before promoting row zero."""
    if not rows:
        return probe_has_header, None
    row1 = rows[1] if len(rows) >= 2 else None
    if is_numbered_header(rows[0], row1):
        return True, None
    layout = detect_headerless_layout(rows)
    if layout is not None or not probe_has_header:
        return False, layout
    if (
        len(rows) >= 2
        and len(rows[0]) >= 4
        and len(rows[0]) == len(rows[1])
        and is_headerless_first_row(rows[0], rows[1])
    ):
        return False, None
    return True, None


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


def _arlo_markers(text: str, delimiter: str, **options: Any) -> Iterator[tuple[int, int, str]]:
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
    for row in csv.reader(lines(), delimiter=delimiter, **options):
        if row and row[0].lstrip().startswith("####"):
            # A banner may contain the delimiter. Match the whole physical line
            # at a CSV record boundary, excluding quoted and multiline records.
            match = _ARLO_BANNER.fullmatch(text[start:end].strip())
            if match:
                name = re.sub(r"[^A-Za-z0-9_-]+", "_", match[1]).strip("_")
                yield start, end, name
        start = end


def iter_arlo_sections(text: str, delimiter: str, **options: Any) -> Iterator[tuple[str, str]]:
    """Yield a preamble and successive bodies only when there is a real section marker."""
    start = 0
    name = ""
    for i, (pos, end, label) in enumerate(_arlo_markers(text, delimiter, **options), start=1):
        yield name, text[start:pos]
        name = label or f"section_{i}"
        start = end
    if start:
        yield name, text[start:]


def split_arlo_sections(text: str) -> list[tuple[str, str]]:
    """Return nonempty named CSV sections for callers that handle provenance per member."""
    delimiter = probe_csv_dialect_and_header(text).delimiter if "####" in text else ","
    sections = list(iter_arlo_sections(text, delimiter))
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
    index_sections: bool = False,
    **options: Any,
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    """Parse heterogeneous sections independently, with one file-wide rejection budget."""
    delimiter = delimiter or probe_csv_dialect_and_header(text).delimiter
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
    section_col = "_section_index" if index_sections else "_section"
    for name, body in iter_arlo_sections(text, delimiter, **options):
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
        if section_col in frame:
            raise ValueError(f"arlo_section_column_conflict: source already contains {section_col}")
        frame[section_col] = str(len(frames)) if index_sections else section
        frames.append(frame)
    if not counts["banner_rows"]:
        return None
    data = pd.concat(frames, ignore_index=True, sort=False) if frames else pd.DataFrame()
    return data, {
        **counts,
        "delimiter": delimiter,
        "has_header": counts["header_rows"] > 0,
        "has_trailing_comma": trailing,
        "is_multi_section": True,
    }
