"""Pure GFM Markdown, HTML ``<table>``, and layout fallback parsers for OCR page text.

Zero subprocess, network, or filesystem side effects. Extracted from ``pdf_ocr.py`` so
table parsing stays cohesive and ``pdf_ocr.py`` remains comfortably under 1,000 lines.
"""

from __future__ import annotations

from collections.abc import Sequence
from html.parser import HTMLParser
import json
import re
from typing import Any

from r2_silver_intake.intake.adapters.pdf_tables import (
    _SUBTOTAL_LABEL_RE,
    _parse_numeric_cell,
    parse_layout_table_rows,
)

_CONTROL_OR_REPL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffd]")
_GFM_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")
_MD_WRAPPER_RE = re.compile(r"^\s*(?:\*\*|__|[*_`])+|(?:\*\*|__|[*_`])+\s*$")
_HTML_TABLE_BLOCK_RE = re.compile(r"<table\b[^>]*>.*?</table>", re.IGNORECASE | re.DOTALL)


def _scrub_control_chars(text: str) -> str:
    """Remove ASCII control characters (except standard whitespace) and Unicode U+FFFD."""
    return _CONTROL_OR_REPL_RE.sub("", text)


class _HtmlTableParser(HTMLParser):
    """Pure-stdlib HTML ``<table><tr><td>`` extractor for hybrid OCR table blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._table_depth = 0
        self._cur_table: list[list[str]] | None = None
        self._cur_row: list[str] | None = None
        self._cur_cell_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low == "table":
            self._table_depth += 1
            if self._table_depth == 1:
                self._cur_table = []
        elif low == "tr" and self._table_depth == 1 and self._cur_table is not None:
            self._cur_row = []
        elif low in ("td", "th") and self._table_depth == 1 and self._cur_row is not None:
            self._cur_cell_parts = []
        elif low == "br" and self._cur_cell_parts is not None:
            self._cur_cell_parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in ("td", "th") and self._table_depth == 1 and self._cur_cell_parts is not None:
            if self._cur_row is not None:
                cell_text = " ".join("".join(self._cur_cell_parts).split())
                self._cur_row.append(cell_text)
            self._cur_cell_parts = None
        elif low == "tr" and self._table_depth == 1 and self._cur_row is not None:
            if self._cur_table is not None and any(c for c in self._cur_row):
                self._cur_table.append(self._cur_row)
            self._cur_row = None
        elif low == "table" and self._table_depth > 0:
            if self._table_depth == 1 and self._cur_table is not None:
                if self._cur_table:
                    self.tables.append(self._cur_table)
                self._cur_table = None
                self._cur_row = None
                self._cur_cell_parts = None
            self._table_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._cur_cell_parts is not None:
            self._cur_cell_parts.append(data)


def _clean_md_cell(cell: str) -> str:
    """Strip Markdown emphasis wrappers and normalize inner whitespace for one table cell."""
    text = _scrub_control_chars(cell).replace("\\|", "|").strip()
    prev = None
    while text != prev:
        prev = text
        text = _MD_WRAPPER_RE.sub("", text).strip()
    return " ".join(text.split())


def _split_gfm_row(line: str) -> list[str]:
    """Split a Markdown pipe-table row on unescaped ``|`` characters."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    parts = re.split(r"(?<!\\)\|", stripped)
    return [_clean_md_cell(p) for p in parts]


def _is_gfm_separator_cells(cells: Sequence[str]) -> bool:
    """Return True when every cell is a GFM table alignment separator like ``---`` or ``---:``."""
    non_empty = [c.strip() for c in cells if c.strip()]
    return bool(non_empty) and all(_GFM_SEP_CELL_RE.match(c) for c in non_empty)


def _cells_to_table_row(
    raw_cells: Sequence[str],
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str,
    source_trust: str,
    doc_category: str,
    page_num: int,
    row_index: int,
) -> dict[str, Any] | None:
    """Convert cleaned cell values into a ``PDF_TABLE_ROWS_COLUMNS`` dict or ``None``."""
    cells = [c.strip() for c in raw_cells if c and c.strip()]
    if len(cells) < 2:
        return None
    label = cells[0]
    if _parse_numeric_cell(label) is not None:
        return None
    if label.lower().startswith(("page ", "run date", "printed ")):
        return None
    nums = [_parse_numeric_cell(c) for c in cells[1:]]
    valid_nums = [n for n in nums if n is not None]
    if not valid_nums:
        return None
    return {
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
        "source_group": source_group,
        "source_trust": source_trust,
        "doc_category": doc_category,
        "page_num": int(page_num),
        "row_index": int(row_index),
        "label_col": label,
        "cells_json": json.dumps(cells),
        "numeric_values_json": json.dumps(valid_nums),
        "is_subtotal_row": bool(_SUBTOTAL_LABEL_RE.match(label)),
    }


def _extract_gfm_from_page(
    page_text: str,
    *,
    page_num: int,
    source_r2_key: str,
    source_sha256: str,
    source_group: str,
    source_trust: str,
    doc_category: str,
    max_rows: int,
) -> tuple[list[dict[str, Any]], str]:
    """Extract GFM pipe-table rows from one page and return ``(rows, remaining_text)``."""
    lines = page_text.splitlines()
    consumed: set[int] = set()
    rows: list[dict[str, Any]] = []
    n_lines = len(lines)
    idx = 0

    while idx < n_lines:
        line = lines[idx]
        if "|" not in line:
            idx += 1
            continue
        cells = _split_gfm_row(line)
        has_sep_next = (
            idx + 1 < n_lines
            and "|" in lines[idx + 1]
            and _is_gfm_separator_cells(_split_gfm_row(lines[idx + 1]))
        )
        is_bordered = (
            line.strip().startswith("|") and line.strip().endswith("|") and len(cells) >= 2
        )
        if not (has_sep_next or is_bordered):
            idx += 1
            continue

        block_end = idx
        while block_end < n_lines and "|" in lines[block_end] and lines[block_end].strip():
            block_end += 1

        for line_i in range(idx, block_end):
            consumed.add(line_i)
            row_cells = _split_gfm_row(lines[line_i])
            if _is_gfm_separator_cells(row_cells):
                continue
            row_dict = _cells_to_table_row(
                row_cells,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_group=source_group,
                source_trust=source_trust,
                doc_category=doc_category,
                page_num=page_num,
                row_index=len(rows) + 1,
            )
            if row_dict is not None:
                rows.append(row_dict)
                if len(rows) >= max_rows:
                    remaining = "\n".join(ln for li, ln in enumerate(lines) if li not in consumed)
                    return rows, remaining
        idx = block_end

    remaining = "\n".join(ln for li, ln in enumerate(lines) if li not in consumed)
    return rows, remaining


def parse_gfm_markdown_tables(
    pages: Sequence[str],
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str = "",
    source_trust: str = "official_or_primary",
    doc_category: str = "official_election_pdf",
    max_rows: int = 5000,
    page_numbers: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    """Parse GFM Markdown pipe tables into canonical ``PDF_TABLE_ROWS_COLUMNS`` dicts."""
    rows: list[dict[str, Any]] = []
    nums = list(page_numbers) if page_numbers is not None else list(range(1, len(pages) + 1))
    for page_num, page_text in zip(nums, pages, strict=True):
        budget = max_rows - len(rows)
        if budget <= 0:
            break
        page_rows, _ = _extract_gfm_from_page(
            page_text,
            page_num=page_num,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_group=source_group,
            source_trust=source_trust,
            doc_category=doc_category,
            max_rows=budget,
        )
        rows.extend(page_rows)
    return rows


def parse_html_tables(
    pages: Sequence[str],
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str = "",
    source_trust: str = "official_or_primary",
    doc_category: str = "official_election_pdf",
    max_rows: int = 5000,
    page_numbers: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    """Parse HTML ``<table><tr><td>`` blocks into canonical ``PDF_TABLE_ROWS_COLUMNS`` dicts."""
    rows: list[dict[str, Any]] = []
    nums = list(page_numbers) if page_numbers is not None else list(range(1, len(pages) + 1))
    for page_num, page_text in zip(nums, pages, strict=True):
        if "<table" not in page_text.lower():
            continue
        parser = _HtmlTableParser()
        parser.feed(page_text)
        parser.close()
        page_row_idx = 0
        for table in parser.tables:
            for raw_cells in table:
                cleaned = [_clean_md_cell(c) for c in raw_cells]
                row_dict = _cells_to_table_row(
                    cleaned,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_group=source_group,
                    source_trust=source_trust,
                    doc_category=doc_category,
                    page_num=page_num,
                    row_index=page_row_idx + 1,
                )
                if row_dict is not None:
                    page_row_idx += 1
                    rows.append(row_dict)
                    if len(rows) >= max_rows:
                        return rows
    return rows


def extract_ocr_table_rows(
    pages: Sequence[str],
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str = "",
    source_trust: str = "official_or_primary",
    doc_category: str = "official_election_pdf",
    max_rows: int = 5000,
    page_numbers: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    """Extract table rows from OCR pages: GFM pipe tables -> HTML tables -> layout fallback."""
    rows: list[dict[str, Any]] = []
    nums = list(page_numbers) if page_numbers is not None else list(range(1, len(pages) + 1))

    for page_num, page_text in zip(nums, pages, strict=True):
        budget = max_rows - len(rows)
        if budget <= 0:
            break
        page_rows: list[dict[str, Any]] = []

        gfm_rows, remaining = _extract_gfm_from_page(
            page_text,
            page_num=page_num,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_group=source_group,
            source_trust=source_trust,
            doc_category=doc_category,
            max_rows=budget,
        )
        page_rows.extend(gfm_rows)

        if len(page_rows) < budget and "<table" in remaining.lower():
            html_rows = parse_html_tables(
                [remaining],
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_group=source_group,
                source_trust=source_trust,
                doc_category=doc_category,
                max_rows=budget - len(page_rows),
                page_numbers=[page_num],
            )
            page_rows.extend(html_rows)
            remaining = _HTML_TABLE_BLOCK_RE.sub("\n", remaining)

        if len(page_rows) < budget and remaining.strip():
            layout_rows = parse_layout_table_rows(
                [remaining],
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_group=source_group,
                source_trust=source_trust,
                doc_category=doc_category,
                max_rows=budget - len(page_rows),
            )
            for row in layout_rows:
                row["page_num"] = int(page_num)
                page_rows.append(row)

        for idx, row in enumerate(page_rows, start=1):
            row["row_index"] = idx
        rows.extend(page_rows)

    return rows[:max_rows]


__all__ = [
    "_scrub_control_chars",
    "extract_ocr_table_rows",
    "parse_gfm_markdown_tables",
    "parse_html_tables",
]
