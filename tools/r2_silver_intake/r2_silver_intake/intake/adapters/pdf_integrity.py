"""Shared PDF integrity, byte-cap, multipart detection, and page-completeness guards.

Pure-stdlib + ``archive_safety``/``oracle`` helpers (zero subprocess or R2 side effects).
Reused by ``pdf_ocr.py``, ``pdf_tables.py``, and ``normalize_r2_pdf_ocr.py`` so truncated,
header-invalid, oversized, or incomplete PDFs always fail closed consistently.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from r2_silver_intake.intake.archive_safety import MAX_ARCHIVE_BYTES
from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path
from r2_silver_intake.intake.oracle import strip_part_suffix

MAX_PDF_BYTES: int = 512 * 1024 * 1024  # 512 MiB explicit single-PDF ceiling.
MAX_PDF_ZIP_BYTES: int = MAX_ARCHIVE_BYTES  # Reuse 1 GiB archive safety ceiling.
PDF_HEADER_SCAN_BYTES: int = 1024
PDF_EOF_TAIL_BYTES: int = 4096


def validate_pdf_file(
    pdf_path: Path,
    *,
    max_bytes: int = MAX_PDF_BYTES,
    eof_tail_bytes: int = PDF_EOF_TAIL_BYTES,
) -> int:
    """Validate PDF presence, size cap, ``%PDF-`` header, and ``%%EOF`` tail marker.

    Raises ``FileNotFoundError`` when missing and ``ValueError`` when empty, exceeding
    ``max_bytes``, missing a ``%PDF-`` header in the leading window, or missing ``%%EOF``
    within the trailing ``eof_tail_bytes`` window (catching truncated downloads/reads).
    """
    if max_bytes <= 0:
        raise ValueError(f"max_bytes must be positive, got {max_bytes}")
    if eof_tail_bytes <= 0:
        raise ValueError(f"eof_tail_bytes must be positive, got {eof_tail_bytes}")

    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF file not found: {path.name}")

    size = path.stat().st_size
    if size <= 0:
        raise ValueError(f"PDF file {path.name} is empty (0 bytes).")
    if size > max_bytes:
        raise ValueError(
            f"PDF file {path.name} exceeds max_pdf_bytes cap ({size} > {max_bytes} bytes)."
        )

    with path.open("rb") as fh:
        head = fh.read(min(size, PDF_HEADER_SCAN_BYTES))
        if b"%PDF-" not in head:
            raise ValueError(f"File {path.name} does not contain a valid %PDF- header.")
        tail_offset = max(0, size - eof_tail_bytes)
        fh.seek(tail_offset)
        tail = fh.read(eof_tail_bytes)
        if b"%%EOF" not in tail:
            raise ValueError(
                f"PDF file {path.name} is truncated or missing %%EOF trailer "
                f"within last {min(size, eof_tail_bytes)} bytes."
            )
    return size


def validate_pdf_zip_size(zip_path: Path, *, max_bytes: int = MAX_PDF_ZIP_BYTES) -> int:
    """Fail closed when a PDF-bearing ZIP archive is missing, empty, or exceeds ``max_bytes``."""
    if max_bytes <= 0:
        raise ValueError(f"max_bytes must be positive, got {max_bytes}")
    path = Path(zip_path)
    if not path.is_file():
        raise FileNotFoundError(f"ZIP archive not found: {path.name}")
    size = path.stat().st_size
    if size <= 0:
        raise ValueError(f"ZIP archive {path.name} is empty (0 bytes).")
    if size > max_bytes:
        raise ValueError(
            f"ZIP archive {path.name} exceeds max_zip_bytes cap ({size} > {max_bytes} bytes)."
        )
    return size


def is_multipart_pdf_key(r2_key: str) -> bool:
    """Return True when ``r2_key`` refers to a split ``.pdf.partNNN`` chunk object."""
    norm = normalize_r2_key_path(r2_key)
    base = strip_part_suffix(norm)
    return base != norm and base.lower().endswith(".pdf")


def assess_pdf_page_completeness(
    *,
    total_pages: int,
    extracted_pages: int,
    max_pages: int,
    mean_chars: float,
    min_chars_per_page: float,
    incomplete_pages: Sequence[int] = (),
    timed_out_pages: Sequence[int] = (),
    unreadable_pages: Sequence[int] = (),
    force_needs_ocr_on_truncation: bool = False,
) -> dict[str, Any]:
    """Compute fail-closed completeness, truncation, and ``needs_ocr`` metadata for one PDF.

    Any truncated page range (``total_pages > max_pages`` or ``extracted_pages < total_pages``),
    incomplete page, or timed-out page forces ``complete=False``. Decoder/timeout/missing-page
    failures always force ``needs_ocr=True``; deterministic ``unreadable`` blank/image pages
    are recorded separately without wiping healthy sibling tables. Born-digital callers set
    ``force_needs_ocr_on_truncation=False`` so high-text PDFs keep ``needs_ocr=False`` while
    recording ``truncated=True`` and ``complete=False``.
    """
    pages_total = max(int(total_pages), 0)
    pages_processed = max(int(extracted_pages), 0)
    eff_max = int(max_pages)
    incomplete_sorted = sorted({int(p) for p in incomplete_pages if int(p) > 0})
    timed_out_sorted = sorted({int(p) for p in timed_out_pages if int(p) > 0})
    unreadable_sorted = sorted({int(p) for p in unreadable_pages if int(p) > 0})

    truncated = bool(
        (eff_max > 0 and pages_total > eff_max)
        or (pages_total > 0 and pages_processed < pages_total)
    )
    has_incomplete = bool(incomplete_sorted)
    has_timeouts = bool(timed_out_sorted)
    has_page_failures = has_incomplete or has_timeouts
    text_sparse = bool(pages_processed == 0 or mean_chars < float(min_chars_per_page))

    if has_incomplete and has_timeouts:
        page_failure_status = "incomplete_and_timed_out"
    elif has_timeouts:
        page_failure_status = "timed_out"
    elif has_incomplete:
        page_failure_status = "incomplete"
    elif truncated:
        page_failure_status = "truncated"
    elif unreadable_sorted:
        page_failure_status = "unreadable"
    else:
        page_failure_status = "none"

    complete = bool(
        pages_total > 0
        and not truncated
        and not has_page_failures
        and pages_processed == pages_total
    )
    needs_ocr = bool(
        text_sparse or has_page_failures or (force_needs_ocr_on_truncation and truncated)
    )

    return {
        "needs_ocr": needs_ocr,
        "complete": complete,
        "truncated": truncated,
        "pages_total": pages_total,
        "pages_processed": pages_processed,
        "incomplete_pages": incomplete_sorted,
        "timed_out_pages": timed_out_sorted,
        "unreadable_pages": unreadable_sorted,
        "page_failure_status": page_failure_status,
    }


def classify_pdf_error_reason(exc: Exception) -> str:
    """Return a coarse, path-free error reason tag for PDF/OCR failures."""
    msg = str(exc).lower()
    if "max_pdf_bytes" in msg:
        return "pdf_exceeds_max_bytes"
    if "max_zip_bytes" in msg:
        return "zip_exceeds_max_bytes"
    if "is empty (0 bytes)" in msg:
        return "empty_pdf"
    if "missing %%eof" in msg or "is truncated" in msg or "truncated_pdf" in msg:
        return "truncated_pdf_missing_eof"
    if "%pdf-" in msg:
        return "invalid_pdf_header"
    if "max_pages" in msg:
        return "pdf_exceeds_max_pages"
    if "fast-ocr" in msg:
        return "fast_ocr_err"
    if "pdfinfo" in msg:
        return "pdfinfo_err"
    if "pdftoppm" in msg:
        return "pdftoppm_err"
    if "tesseract" in msg:
        return "tesseract_err"
    if "trim" in msg or "qpdf" in msg:
        return "pdf_trim_err"
    return f"ocr_err_{type(exc).__name__.lower()}"


__all__ = [
    "MAX_PDF_BYTES",
    "MAX_PDF_ZIP_BYTES",
    "PDF_EOF_TAIL_BYTES",
    "PDF_HEADER_SCAN_BYTES",
    "assess_pdf_page_completeness",
    "classify_pdf_error_reason",
    "is_multipart_pdf_key",
    "validate_pdf_file",
    "validate_pdf_zip_size",
]
