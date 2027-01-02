"""Wave 3B selective official PDF layout-table & text-density adapter (zero PDF Python deps).

Strictly uses Poppler CLI (``pdfinfo``, ``pdftotext -layout``) via ``subprocess`` so
packaged ``companions`` retains its 8-dependency allowlist. Scanned PDFs (< 50 chars/page)
are routed explicitly to ``needs_ocr=True`` (``pdf_needs_ocr``) instead of silently failing.
"""

from __future__ import annotations

import codecs
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import time
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

from r2_silver_intake.intake.adapters.pdf_integrity import (
    MAX_PDF_BYTES,
    assess_pdf_page_completeness,
    validate_pdf_file,
)
from r2_silver_intake.intake.oracle import extract_election_years

PDF_DOCUMENT_SUMMARY_COLUMNS: tuple[str, ...] = (
    "source_r2_key",
    "source_sha256",
    "source_group",
    "source_trust",
    "doc_category",
    "page_count",
    "extracted_pages",
    "mean_chars_per_page",
    "needs_ocr",
    "pii_flagged",
    "detected_years_json",
    "table_rows_extracted",
    "title_preview",
    "extractor_tool",
    "complete",
    "truncated",
    "pages_total",
    "pages_processed",
    "incomplete_pages",
    "timed_out_pages",
    "unreadable_pages",
    "page_failure_status",
)

PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("source_r2_key", pa.string()),
        ("source_sha256", pa.string()),
        ("source_group", pa.string()),
        ("source_trust", pa.string()),
        ("doc_category", pa.string()),
        ("page_count", pa.int64()),
        ("extracted_pages", pa.int64()),
        ("mean_chars_per_page", pa.float64()),
        ("needs_ocr", pa.bool_()),
        ("pii_flagged", pa.bool_()),
        ("detected_years_json", pa.string()),
        ("table_rows_extracted", pa.int64()),
        ("title_preview", pa.string()),
        ("extractor_tool", pa.string()),
        ("complete", pa.bool_()),
        ("truncated", pa.bool_()),
        ("pages_total", pa.int64()),
        ("pages_processed", pa.int64()),
        ("incomplete_pages", pa.list_(pa.field("element", pa.int64(), nullable=True))),
        ("timed_out_pages", pa.list_(pa.field("element", pa.int64(), nullable=True))),
        ("unreadable_pages", pa.list_(pa.field("element", pa.int64(), nullable=True))),
        ("page_failure_status", pa.string()),
    ]
)

PDF_TABLE_ROWS_COLUMNS: tuple[str, ...] = (
    "source_r2_key",
    "source_sha256",
    "source_group",
    "source_trust",
    "doc_category",
    "page_num",
    "row_index",
    "label_col",
    "cells_json",
    "numeric_values_json",
    "is_subtotal_row",
)

PDF_TABLE_ROWS_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("source_r2_key", pa.string()),
        ("source_sha256", pa.string()),
        ("source_group", pa.string()),
        ("source_trust", pa.string()),
        ("doc_category", pa.string()),
        ("page_num", pa.int64()),
        ("row_index", pa.int64()),
        ("label_col", pa.string()),
        ("cells_json", pa.string()),
        ("numeric_values_json", pa.string()),
        ("is_subtotal_row", pa.bool_()),
    ]
)

_PAGE_COUNT_RE = re.compile(r"^Pages:\s*(\d+)\s*$", re.MULTILINE)
_COL_SPLIT_RE = re.compile(r"\s{2,}")
_NUM_CELL_RE = re.compile(r"^[\$]?[\-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?$")
_SUBTOTAL_LABEL_RE = re.compile(
    r"^(?:grand\s+total|state(?:wide)?\s+total|county\s+total|total|subtotal)\b",
    re.IGNORECASE,
)
_PDF_PII_MARKER_RE = re.compile(
    r"\b(?:social\s+security|date\s+of\s+birth|exit\s+checklist|"
    r"residence\s+address\s+voter|residential\s+address|ssn|dob|e-?mail)\b"
    r"|\bvoter\s+(?:id\s*#|reg(?:istration)?\.?\s*(?:(?:number|no)\b|#))"
    r"|\b\d{3}-\d{2}-\d{4}\b",
    re.IGNORECASE,
)
_OCR_MIN_CHARS_PER_PAGE: float = 50.0
_CONTROL_OR_REPL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffd]")


def _scrub_pdf_text(text: str) -> str:
    """Remove ASCII control bytes and Unicode replacement characters (U+FFFD)."""
    return _CONTROL_OR_REPL_RE.sub("", text)


def _overlap_tail(text: str, overlap_chars: int) -> str:
    """Keep bounded scan context. A slice starting at -0 would retain the entire text."""
    return text[-overlap_chars:] if overlap_chars > 0 else ""


def scan_pages_for_pii(pages: Sequence[str], *, overlap_chars: int = 128) -> bool:
    """Scan all extracted PDF pages for PII markers in bounded extra memory with early exit.

    Checks both control-stripped (catches ``So\\x00cial Security``) and control-spaced
    (catches ``Date\\x0bof\\x0bBirth``) text while retaining rolling overlap across consecutive
    (including blank or short) pages so markers spanning page boundaries are still caught.
    """
    prev_tail_stripped = ""
    prev_tail_spaced = ""
    for page in pages:
        stripped = _scrub_pdf_text(page)
        spaced = _CONTROL_OR_REPL_RE.sub(" ", page)
        win_stripped = f"{prev_tail_stripped}\n{stripped}" if prev_tail_stripped else stripped
        win_spaced = f"{prev_tail_spaced}\n{spaced}" if prev_tail_spaced else spaced
        if _PDF_PII_MARKER_RE.search(win_stripped) or _PDF_PII_MARKER_RE.search(win_spaced):
            return True
        prev_tail_stripped = _overlap_tail(win_stripped, overlap_chars)
        prev_tail_spaced = _overlap_tail(win_spaced, overlap_chars)
    return False


def _require_poppler(name: str) -> str:
    binary = shutil.which(name)
    if not binary:
        raise RuntimeError(f"Poppler '{name}' CLI not found on PATH.")
    return binary


def pdf_page_count(pdf_path: Path, *, binary: str, timeout: float = 15.0) -> int:
    """A failed count can hide unscanned pages beyond the layout extraction limit."""
    info = subprocess.run(
        [binary, str(pdf_path)], capture_output=True, text=True, timeout=timeout, check=False
    )
    match = _PAGE_COUNT_RE.search(info.stdout or "")
    if info.returncode or not match or int(match.group(1)) <= 0:
        raise RuntimeError(f"pdfinfo failed to verify page count (exit {info.returncode})")
    return int(match.group(1))


def _scan_remaining_pdf_pages_for_pii(
    pdf_path: Path,
    *,
    first_page: int,
    expected_pages: int | None = None,
    initial_tail: str = "",
    timeout: float = 45.0,
    overlap_chars: int = 256,
    chunk_bytes: int = 65_536,
    read_chunk: Callable[[int, int], bytes] = os.read,
) -> bool:
    """Stream text-only ``pdftotext`` over truncated tail pages fail-closed for PII.

    Uses ``selectors`` + ``os.read`` with an incremental UTF-8 decoder so wall-clock
    timeouts never block on ``stdout.read()``; raises ``TimeoutExpired`` on timeout and
    ``RuntimeError`` on non-zero ``pdftotext`` exit.
    """
    pdftotext_bin = _require_poppler("pdftotext")
    if first_page <= 0:
        raise ValueError("first_page must be positive")
    pages_scanned = 0
    cmd = [pdftotext_bin, "-f", str(int(first_page)), str(pdf_path), "-"]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + float(timeout)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    initial = f"{initial_tail}\n" if initial_tail else ""
    tail_stripped = _overlap_tail(_scrub_pdf_text(initial), overlap_chars)
    tail_spaced = _overlap_tail(_CONTROL_OR_REPL_RE.sub(" ", initial), overlap_chars)
    selector = selectors.DefaultSelector()
    found_pii = False
    timed_out = False
    try:
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        os.set_blocking(fd, False)
        selector.register(fd, selectors.EVENT_READ)

        def _check_text(chunk: str) -> bool:
            nonlocal tail_stripped, tail_spaced
            if not chunk:
                return False
            win_stripped = f"{tail_stripped}{_scrub_pdf_text(chunk)}"
            win_spaced = f"{tail_spaced}{_CONTROL_OR_REPL_RE.sub(' ', chunk)}"
            if _PDF_PII_MARKER_RE.search(win_stripped) or _PDF_PII_MARKER_RE.search(win_spaced):
                return True
            tail_stripped = _overlap_tail(win_stripped, overlap_chars)
            tail_spaced = _overlap_tail(win_spaced, overlap_chars)
            return False

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            events = selector.select(timeout=remaining)
            if not events:
                timed_out = True
                break
            try:
                raw = read_chunk(fd, chunk_bytes)
            except BlockingIOError:
                # Readiness can be transient. Wait again under the original deadline.
                continue
            if not raw:
                if _check_text(decoder.decode(b"", final=True)):
                    found_pii = True
                break
            pages_scanned += raw.count(b"\f")
            if _check_text(decoder.decode(raw, final=False)):
                found_pii = True
                break
        if timed_out or found_pii:
            proc.kill()
    finally:
        selector.close()
        if proc.stdout is not None:
            proc.stdout.close()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
    if timed_out:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)
    if found_pii:
        return True
    if proc.returncode != 0:
        raise RuntimeError(
            f"pdftotext tail PII scan failed (exit {proc.returncode}) for {pdf_path.name}"
        )
    if expected_pages is not None and pages_scanned != expected_pages:
        raise RuntimeError(f"pdftotext scanned {pages_scanned} of {expected_pages} tail pages")
    return False


@dataclass(frozen=True)
class PdfExtractionResult:
    """Result of extracting layout text and structured numeric table rows from one PDF."""

    summary: dict[str, Any]
    table_rows: list[dict[str, Any]]
    needs_ocr: bool
    pii_flagged: bool


def infer_pdf_doc_category(r2_key: str, text_preview: str = "") -> str:
    """Classify an official PDF report into a coarse analytical family."""
    low = f"{r2_key} {text_preview[:600]}".lower()
    if any(t in low for t in ("rla", "risk-limiting", "risk limiting", "hand count", "audit")):
        return "post_election_audit"
    if any(t in low for t in ("reject", "nvra", "list_maintenance", "purge", "provisional")):
        return "rejection_or_nvra_report"
    if any(t in low for t in ("section_203", "sec203", "language", "bilingual")):
        return "language_access_sec203"
    if any(t in low for t in ("drop_box", "dropbox", "polling", "vote_center", "early_voting")):
        return "polling_or_dropbox_list"
    if any(t in low for t in ("reconcil", "statement_of_vote", "canvass", "official_results")):
        return "canvass_or_reconciliation"
    return "official_election_pdf"


def extract_pdf_pages_poppler(
    pdf_path: Path,
    *,
    max_pages: int = 80,
    timeout: float = 45.0,
    max_pdf_bytes: int = MAX_PDF_BYTES,
) -> tuple[list[str], int]:
    """Run ``pdfinfo`` + ``pdftotext -layout`` via subprocess and return ``(pages, total)``."""
    validate_pdf_file(Path(pdf_path), max_bytes=max_pdf_bytes)
    pdftotext_bin = _require_poppler("pdftotext")
    total_pages = pdf_page_count(pdf_path, binary=_require_poppler("pdfinfo"))

    cmd = [pdftotext_bin, "-layout"]
    if max_pages > 0:
        cmd.extend(["-l", str(int(max_pages))])
    cmd.extend([str(pdf_path), "-"])
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pdftotext failed (exit {proc.returncode})")

    raw_pages = (proc.stdout or "").split("\f")
    # pdftotext emits a trailing form-feed after the last page.
    if raw_pages and not raw_pages[-1].strip():
        raw_pages = raw_pages[:-1]
    expected = min(total_pages, max_pages) if max_pages > 0 else total_pages
    if len(raw_pages) != expected:
        raise RuntimeError(f"pdftotext extracted {len(raw_pages)} of {expected} layout pages")
    return raw_pages, total_pages


def _parse_numeric_cell(cell: str) -> float | None:
    s = cell.strip()
    if not _NUM_CELL_RE.match(s):
        return None
    cleaned = s.replace("$", "").replace(",", "").rstrip("%")
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_layout_table_rows(
    pages: Sequence[str],
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str = "",
    source_trust: str = "official_or_primary",
    doc_category: str = "official_election_pdf",
    max_rows: int = 5000,
) -> list[dict[str, Any]]:
    """Extract aligned multi-column numeric data rows from ``pdftotext -layout`` pages."""
    rows: list[dict[str, Any]] = []
    for p_idx, page_text in enumerate(pages, start=1):
        row_idx = 0
        for raw_line in page_text.splitlines():
            stripped = _scrub_pdf_text(raw_line).strip()
            if not stripped or len(stripped) < 4:
                continue
            cells = [c.strip() for c in _COL_SPLIT_RE.split(stripped) if c.strip()]
            if len(cells) < 2:
                continue
            nums = [_parse_numeric_cell(c) for c in cells[1:]]
            valid_nums = [n for n in nums if n is not None]
            # Require at least one numeric column and a non-numeric leading label.
            if not valid_nums or _parse_numeric_cell(cells[0]) is not None:
                continue
            label = cells[0]
            if label.lower().startswith(("page ", "run date", "printed ")):
                continue
            row_idx += 1
            rows.append(
                {
                    "source_r2_key": source_r2_key,
                    "source_sha256": source_sha256,
                    "source_group": source_group,
                    "source_trust": source_trust,
                    "doc_category": doc_category,
                    "page_num": p_idx,
                    "row_index": row_idx,
                    "label_col": label,
                    "cells_json": json.dumps(cells),
                    "numeric_values_json": json.dumps(valid_nums),
                    "is_subtotal_row": bool(_SUBTOTAL_LABEL_RE.match(label)),
                }
            )
            if len(rows) >= max_rows:
                return rows
    return rows


def extract_pdf_document(
    pdf_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_group: str = "",
    source_trust: str = "official_or_primary",
    max_pages: int = 80,
    min_chars_per_page: float = _OCR_MIN_CHARS_PER_PAGE,
    timeout: float = 45.0,
    max_pdf_bytes: int = MAX_PDF_BYTES,
) -> PdfExtractionResult:
    """Extract summary metadata + layout-table rows from one official PDF file."""
    pages, total_pages = extract_pdf_pages_poppler(
        pdf_path,
        max_pages=max_pages,
        timeout=timeout,
        max_pdf_bytes=max_pdf_bytes,
    )
    extracted_pages = len(pages)
    total_chars = sum(len(p.strip()) for p in pages)
    mean_chars = float(total_chars) / max(extracted_pages, 1)
    eff_max_pages = max_pages if max_pages > 0 else max(total_pages, extracted_pages)
    comp = assess_pdf_page_completeness(
        total_pages=total_pages,
        extracted_pages=extracted_pages,
        max_pages=eff_max_pages,
        mean_chars=mean_chars,
        min_chars_per_page=min_chars_per_page,
        force_needs_ocr_on_truncation=False,
    )
    # A clean cover or long introduction must not dilute a garbled appendix.
    needs_ocr = bool(comp["needs_ocr"]) or any(
        len(_CONTROL_OR_REPL_RE.findall(page)) >= 0.02 * max(len(page.strip()), 1) for page in pages
    )
    pii_flagged = scan_pages_for_pii(pages)
    if not pii_flagged and comp["truncated"] and max_pages > 0 and total_pages > extracted_pages:
        pii_flagged = _scan_remaining_pdf_pages_for_pii(
            Path(pdf_path),
            first_page=extracted_pages + 1,
            expected_pages=total_pages - extracted_pages,
            initial_tail=pages[-1] if pages else "",
            timeout=timeout,
        )
    if pii_flagged:
        title_preview = ""
        doc_cat = infer_pdf_doc_category(source_r2_key, "")
        years: list[str] = []
    else:
        full_preview = _scrub_pdf_text("\n".join(pages[:3]))
        title_preview = " ".join(full_preview.split())[:240]
        doc_cat = infer_pdf_doc_category(source_r2_key, full_preview)
        years = extract_election_years(full_preview[:4096])

    if needs_ocr or pii_flagged:
        table_rows: list[dict[str, Any]] = []
    else:
        table_rows = parse_layout_table_rows(
            pages,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_group=source_group,
            source_trust=source_trust,
            doc_category=doc_cat,
        )

    summary = {
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
        "source_group": source_group,
        "source_trust": source_trust,
        "doc_category": doc_cat,
        "page_count": int(total_pages),
        "extracted_pages": int(extracted_pages),
        "mean_chars_per_page": round(mean_chars, 2),
        "needs_ocr": bool(needs_ocr),
        "pii_flagged": bool(pii_flagged),
        "detected_years_json": json.dumps(years),
        "table_rows_extracted": len(table_rows),
        "title_preview": title_preview,
        "extractor_tool": "poppler-pdftotext-layout",
        **{k: comp[k] for k in comp if k != "needs_ocr"},
    }
    return PdfExtractionResult(
        summary=summary,
        table_rows=table_rows,
        needs_ocr=needs_ocr,
        pii_flagged=pii_flagged,
    )


_SUMMARY_INT_LIST_COLUMNS: tuple[str, ...] = (
    "incomplete_pages",
    "timed_out_pages",
    "unreadable_pages",
)


def _normalize_int_list_cell(val: Any) -> list[int] | None:
    if isinstance(val, (list, tuple)):
        return [int(x) for x in val]
    if isinstance(val, np.ndarray) and val.ndim > 0:
        return [int(x) for x in val.tolist()]
    return None


def build_pdf_summary_frame(summaries: Sequence[dict[str, Any]]) -> pd.DataFrame:
    """Build a canonical 22-column PDF summary frame without float64-NaN list crashes."""
    cols = list(PDF_DOCUMENT_SUMMARY_COLUMNS)
    if not summaries:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(summaries, columns=cols)
    for col in _SUMMARY_INT_LIST_COLUMNS:
        df[col] = pd.Series(
            [_normalize_int_list_cell(v) for v in df[col].tolist()],
            index=df.index,
            dtype=object,
        )
    return df


def pdf_results_to_frames(
    results: Sequence[PdfExtractionResult],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Convert a batch of :class:`PdfExtractionResult` objects into typed Silver DataFrames."""
    summaries = [r.summary for r in results]
    table_rows = [row for r in results for row in r.table_rows]
    df_sum = build_pdf_summary_frame(summaries)
    df_rows = (
        pd.DataFrame(table_rows, columns=list(PDF_TABLE_ROWS_COLUMNS))
        if table_rows
        else pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))
    )
    return df_sum, df_rows
