"""Wave 4D local OCR adapter: Apple Silicon ``fast-ocr`` primary + ``tesseract`` fallback.

Strictly invokes external CLIs (``fast-ocr``, ``qpdf``/``pdfseparate``/``pdfunite``,
``pdfinfo``, ``pdftoppm``, ``tesseract``) via ``subprocess`` so packaged ``companions``
remains within its 8-dependency runtime allowlist. Enforces fail-closed PII screening
across all OCR'd pages, parses GFM Markdown and HTML tables before falling back to
``pdf_tables.parse_layout_table_rows``, and emits canonical Silver table/summary schemas.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

import pandas as pd

from r2_silver_intake.intake.adapters.pdf_integrity import (
    MAX_PDF_BYTES,
    assess_pdf_page_completeness,
    validate_pdf_file,
)
from r2_silver_intake.intake.adapters.pdf_ocr_tables import (
    _scrub_control_chars,
    extract_ocr_table_rows,
    parse_gfm_markdown_tables,
    parse_html_tables,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    _OCR_MIN_CHARS_PER_PAGE,
    _PAGE_COUNT_RE,
    _PDF_PII_MARKER_RE,
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    infer_pdf_doc_category,
)
from r2_silver_intake.intake.oracle import extract_election_years

# Public aliases matching both pdf_tables.py canonical names and concise OCR names.
PDF_TABLE_COLUMNS: tuple[str, ...] = PDF_TABLE_ROWS_COLUMNS
PDF_SUMMARY_COLUMNS: tuple[str, ...] = PDF_DOCUMENT_SUMMARY_COLUMNS
OCR_EXTRACTOR_TOOL: str = "tesseract-ocr-psm6"
VALID_OCR_ENGINES: tuple[str, ...] = ("auto", "fast-ocr", "tesseract")
VALID_FAST_OCR_BACKENDS: tuple[str, ...] = ("auto", "apple-vision", "ovis")

_FALLBACK_BIN_DIRS: tuple[str, ...] = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")
_PAGE_SUFFIX_RE = re.compile(r"-(\d+)$")
_OCR_PII_EXTRA_RE = re.compile(
    r"\b(?:ssn|voter\s+registration\s+(?:number|no\.?|#)|residential\s+address)\b|"
    r"\b\d{3}-\d{2}-\d{4}\b",
    re.IGNORECASE,
)
_SENSITIVE_PATH_RE = re.compile(r"(?:/(?:Users|home|private|var|tmp)/[^\s\"'<>]+)")


@dataclass(frozen=True)
class PdfOcrJob:
    """Single PDF document input descriptor for batch OCR."""

    pdf_path: Path
    source_r2_key: str
    source_sha256: str
    source_group: str = ""
    source_trust: str = "official_or_primary"
    doc_category: str = "official_election_pdf"


def fast_ocr_extractor_tool(backend: str) -> str:
    """Return canonical ``extractor_tool`` identifier for a ``fast-ocr`` backend."""
    clean = str(backend).strip().lower()
    if clean not in VALID_FAST_OCR_BACKENDS:
        raise ValueError(
            f"Unsupported fast-ocr backend {backend!r}; expected one of {VALID_FAST_OCR_BACKENDS}"
        )
    return f"fast-ocr-{clean}"


def _find_cli_binary(name: str) -> str:
    """Locate an external CLI binary on ``PATH`` or standard Homebrew/POSIX directories."""
    found = shutil.which(name)
    if found:
        return found
    for bin_dir in _FALLBACK_BIN_DIRS:
        candidate = Path(bin_dir) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise RuntimeError(f"Required CLI binary '{name}' not found on PATH.")


def _find_optional_cli_binary(name: str) -> str | None:
    """Locate an optional CLI binary without raising when absent."""
    try:
        return _find_cli_binary(name)
    except RuntimeError:
        return None


def resolve_fast_ocr_binary(fast_ocr_bin: Path | str | None = None) -> str | None:
    """Resolve ``fast-ocr`` executable via explicit arg -> ``FAST_OCR_BIN`` env -> ``PATH``.

    Returns ``None`` when unavailable (allowing automatic Tesseract fallback under
    ``engine="auto"``). Raises ``FileNotFoundError`` if an explicit ``fast_ocr_bin``
    argument is provided but does not point to an executable file.
    """
    if fast_ocr_bin is not None and str(fast_ocr_bin).strip():
        cand = Path(fast_ocr_bin).expanduser()
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
        raise FileNotFoundError(
            f"Configured fast-ocr binary is missing or not executable: {cand.name}"
        )

    env_bin = os.environ.get("FAST_OCR_BIN", "").strip()
    if env_bin:
        cand = Path(env_bin).expanduser()
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)

    return shutil.which("fast-ocr")


def resolve_ocr_engine(
    engine: str = "auto",
    *,
    fast_ocr_bin: Path | str | None = None,
) -> tuple[str, str | None]:
    """Resolve effective OCR engine ``('fast-ocr' | 'tesseract', fast_ocr_bin_or_none)``."""
    eff = str(engine).strip().lower()
    if eff not in VALID_OCR_ENGINES:
        raise ValueError(f"Unsupported OCR engine {engine!r}; expected one of {VALID_OCR_ENGINES}")
    if eff == "tesseract":
        return "tesseract", None
    resolved = resolve_fast_ocr_binary(fast_ocr_bin)
    if resolved is not None:
        return "fast-ocr", resolved
    if eff == "fast-ocr":
        raise RuntimeError(
            "fast-ocr CLI not found (set --fast-ocr-bin, FAST_OCR_BIN, or install on PATH)."
        )
    return "tesseract", None


def _clean_title_preview(text: str, *, max_len: int = 240) -> str:
    """Build a single-line, control-character-free preview string."""
    cleaned = _scrub_control_chars(text)
    return " ".join(cleaned.split())[:max_len]


def _sanitize_stderr(text: str, *, max_len: int = 160) -> str:
    """Scrub control characters and local filesystem paths from CLI error messages."""
    redacted = _SENSITIVE_PATH_RE.sub("<path>", text)
    return _clean_title_preview(redacted, max_len=max_len)


def _page_image_sort_key(path: Path) -> tuple[int, str]:
    """Sort ``pdftoppm`` output PNGs numerically by page suffix."""
    match = _PAGE_SUFFIX_RE.search(path.stem)
    return (int(match.group(1)), path.name) if match else (0, path.name)


def detect_ocr_pii_markers(pages: Sequence[str]) -> bool:
    """Run fail-closed PII marker detection across all OCR'd page texts.

    Reuses ``pdf_tables._PDF_PII_MARKER_RE`` and extends it with high-signal voter-list
    markers (``SSN``, ``Voter Registration Number``, ``Residential Address``, and literal
    ``NNN-NN-NNNN`` SSN patterns) on both raw and whitespace-normalized OCR text.
    """
    if not pages:
        return False
    combined = "\n".join(pages)
    normalized = " ".join(combined.split())
    return bool(
        _PDF_PII_MARKER_RE.search(combined)
        or _PDF_PII_MARKER_RE.search(normalized)
        or _OCR_PII_EXTRA_RE.search(combined)
        or _OCR_PII_EXTRA_RE.search(normalized)
    )


def get_pdf_page_count(pdf_path: Path, *, timeout: float = 15.0) -> int:
    """Return total PDF page count via Poppler ``pdfinfo``."""
    pdfinfo_bin = _find_cli_binary("pdfinfo")
    proc = subprocess.run(
        [pdfinfo_bin, str(pdf_path)],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    match = _PAGE_COUNT_RE.search(proc.stdout or "")
    if match:
        return int(match.group(1))
    if proc.returncode != 0:
        err = _sanitize_stderr(proc.stderr or "")
        raise RuntimeError(f"pdfinfo failed for {pdf_path.name} (exit {proc.returncode}): {err}")
    return 0


def _trim_pdf_to_max_pages(
    pdf_path: Path,
    *,
    max_pages: int,
    out_pdf: Path,
    timeout: float = 45.0,
) -> Path:
    """Slice a PDF cleanly to pages ``1..max_pages`` via ``qpdf`` or Poppler CLI tools."""
    qpdf_bin = _find_optional_cli_binary("qpdf")
    if qpdf_bin is not None:
        proc = subprocess.run(
            [
                qpdf_bin,
                "--empty",
                "--pages",
                str(pdf_path),
                f"1-{int(max_pages)}",
                "--",
                str(out_pdf),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        # qpdf exits 0 on success and 3 on recoverable syntax warnings with valid output.
        if proc.returncode in (0, 3) and out_pdf.is_file() and out_pdf.stat().st_size > 0:
            return out_pdf
        out_pdf.unlink(missing_ok=True)

    pdfseparate_bin = _find_optional_cli_binary("pdfseparate")
    pdfunite_bin = _find_optional_cli_binary("pdfunite")
    if pdfseparate_bin is not None and pdfunite_bin is not None:
        split_dir = Path(tempfile.mkdtemp(dir=out_pdf.parent, prefix="pdf_trim_"))
        try:
            sep_proc = subprocess.run(
                [
                    pdfseparate_bin,
                    "-f",
                    "1",
                    "-l",
                    str(int(max_pages)),
                    str(pdf_path),
                    str(split_dir / "p-%d.pdf"),
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            page_files = sorted(split_dir.glob("p-*.pdf"), key=_page_image_sort_key)
            if sep_proc.returncode == 0 and page_files:
                if len(page_files) == 1:
                    shutil.copyfile(page_files[0], out_pdf)
                    return out_pdf
                unite_proc = subprocess.run(
                    [pdfunite_bin, *[str(p) for p in page_files], str(out_pdf)],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
                if unite_proc.returncode == 0 and out_pdf.is_file() and out_pdf.stat().st_size > 0:
                    return out_pdf
        finally:
            shutil.rmtree(split_dir, ignore_errors=True)

    raise RuntimeError(
        f"Failed to trim {pdf_path.name} to first {max_pages} pages (qpdf/pdfseparate unavailable)."
    )


def _build_ocr_document_output(
    *,
    usable_pages: Sequence[tuple[int, str]],
    pii_scan_texts: Sequence[str],
    total_pages: int,
    extracted_pages: int,
    source_r2_key: str,
    source_sha256: str,
    source_group: str,
    source_trust: str,
    doc_category: str,
    extractor_tool: str,
    max_pages: int = 0,
    incomplete_pages: Sequence[int] = (),
    timed_out_pages: Sequence[int] = (),
    unreadable_pages: Sequence[int] = (),
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Apply fail-closed PII gate, completeness/truncation check, table extract, and summary."""
    total_chars = sum(len(text.strip()) for _, text in usable_pages)
    mean_chars = float(total_chars) / max(extracted_pages, 1)
    comp = assess_pdf_page_completeness(
        total_pages=total_pages,
        extracted_pages=extracted_pages,
        max_pages=max_pages,
        mean_chars=mean_chars,
        min_chars_per_page=_OCR_MIN_CHARS_PER_PAGE,
        incomplete_pages=incomplete_pages,
        timed_out_pages=timed_out_pages,
        unreadable_pages=unreadable_pages,
        force_needs_ocr_on_truncation=True,
    )
    needs_ocr = bool(comp["needs_ocr"])

    full_preview = "\n".join(text for _, text in usable_pages[:3])
    pii_flagged = detect_ocr_pii_markers(pii_scan_texts)

    inferred_cat = infer_pdf_doc_category(source_r2_key, "" if pii_flagged else full_preview)
    eff_doc_category = (
        inferred_cat
        if (not doc_category or doc_category == "official_election_pdf")
        else doc_category
    )

    if pii_flagged:
        title_preview = ""
        years: list[str] = []
        table_rows: list[dict[str, Any]] = []
    else:
        title_preview = _clean_title_preview(full_preview, max_len=240)
        years = extract_election_years("\n".join(text for _, text in usable_pages[:5])[:8192])
        table_rows = (
            []
            if needs_ocr
            else extract_ocr_table_rows(
                [text for _, text in usable_pages],
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_group=source_group,
                source_trust=source_trust,
                doc_category=eff_doc_category,
                page_numbers=[pnum for pnum, _ in usable_pages],
            )
        )

    tables_df = (
        pd.DataFrame(table_rows, columns=list(PDF_TABLE_ROWS_COLUMNS))
        if table_rows
        else pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))
    )
    summary: dict[str, Any] = {
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
        "source_group": source_group,
        "source_trust": source_trust,
        "doc_category": eff_doc_category,
        "page_count": int(total_pages),
        "extracted_pages": int(extracted_pages),
        "mean_chars_per_page": round(mean_chars, 2),
        "needs_ocr": needs_ocr,
        "pii_flagged": bool(pii_flagged),
        "detected_years_json": json.dumps(years),
        "table_rows_extracted": int(len(tables_df)),
        "title_preview": title_preview,
        "extractor_tool": extractor_tool,
        **{k: comp[k] for k in comp if k != "needs_ocr"},
    }
    return tables_df, summary


def ocr_pdf_batch_fast_ocr(
    jobs: Sequence[PdfOcrJob],
    *,
    fast_ocr_bin: Path | str | None = None,
    backend: str = "auto",
    max_pages: int = 60,
    dpi: int = 180,
    triage_dpi: int = 100,
    timeout_sec: float | None = None,
    max_pdf_bytes: int = MAX_PDF_BYTES,
) -> dict[str, tuple[pd.DataFrame, dict[str, Any]]]:
    """Run a batch of PDFs through a single ``fast-ocr run`` subprocess invocation.

    Pre-trims any PDF exceeding ``max_pages`` using ``qpdf``/Poppler so VLM weights
    load once per batch without processing unbounded page counts. Handles exit code ``0``
    and exit code ``2`` (partial/unreadable pages) cleanly by inspecting each page's
    ``complete`` flag in the emitted JSON payload.
    """
    if max_pages <= 0:
        raise ValueError(f"max_pages must be positive, got {max_pages}")
    if dpi <= 0:
        raise ValueError(f"dpi must be positive, got {dpi}")
    if triage_dpi <= 0:
        raise ValueError(f"triage_dpi must be positive, got {triage_dpi}")

    extractor_tool = fast_ocr_extractor_tool(backend)
    resolved_bin = resolve_fast_ocr_binary(fast_ocr_bin)
    if resolved_bin is None:
        raise RuntimeError(
            "fast-ocr CLI not found (set fast_ocr_bin, FAST_OCR_BIN, or install on PATH)."
        )
    if not jobs:
        return {}

    results_by_key: dict[str, tuple[pd.DataFrame, dict[str, Any]]] = {}
    tmp_dir = Path(tempfile.mkdtemp(prefix="fast_ocr_batch_"))
    try:
        active_entries: list[tuple[PdfOcrJob, Path, int]] = []
        total_capped_pages = 0

        for idx, job in enumerate(jobs):
            path = Path(job.pdf_path)
            validate_pdf_file(path, max_bytes=max_pdf_bytes)
            total_pages = get_pdf_page_count(path)
            if total_pages <= 0:
                results_by_key[job.source_r2_key] = _build_ocr_document_output(
                    usable_pages=[],
                    pii_scan_texts=[],
                    total_pages=0,
                    extracted_pages=0,
                    source_r2_key=job.source_r2_key,
                    source_sha256=job.source_sha256,
                    source_group=job.source_group,
                    source_trust=job.source_trust,
                    doc_category=job.doc_category,
                    extractor_tool=extractor_tool,
                    max_pages=int(max_pages),
                )
                continue

            if total_pages > int(max_pages):
                trimmed_path = _trim_pdf_to_max_pages(
                    path,
                    max_pages=int(max_pages),
                    out_pdf=tmp_dir / f"trim_{idx:04d}.pdf",
                )
                run_path = trimmed_path
                total_capped_pages += int(max_pages)
            else:
                run_path = path
                total_capped_pages += total_pages

            active_entries.append((job, run_path, total_pages))

        if not active_entries:
            return results_by_key

        out_json = tmp_dir / "batch_out.json"
        eff_triage_dpi = min(int(triage_dpi), int(dpi))
        cmd = [
            resolved_bin,
            "run",
            *[str(run_path) for _, run_path, _ in active_entries],
            "--backend",
            backend,
            "--dpi",
            str(int(dpi)),
            "--triage-dpi",
            str(eff_triage_dpi),
            "--format",
            "markdown",
            "--table-mode",
            "gfm",
            "--latin-only",
            "--json",
            "--out",
            str(out_json),
        ]
        eff_timeout = (
            float(timeout_sec)
            if timeout_sec is not None
            else max(180.0, float(total_capped_pages) * 20.0)
        )
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=eff_timeout,
            check=False,
        )
        # fast-ocr returns 0 on full completion and 2 when >=1 page is incomplete/unreadable
        # while still writing the full structured JSON payload.
        if proc.returncode not in (0, 2):
            err = _sanitize_stderr(proc.stderr or proc.stdout or "")
            raise RuntimeError(f"fast-ocr failed (exit {proc.returncode}): {err}")

        payload: dict[str, Any] | None = None
        if out_json.is_file() and out_json.stat().st_size > 0:
            payload = json.loads(out_json.read_text(encoding="utf-8"))
        elif (proc.stdout or "").strip():
            payload = json.loads(proc.stdout)

        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise RuntimeError("fast-ocr completed without producing a valid JSON results list.")

        # Map input paths cleanly (handling macOS /var vs /private/var symlinks).
        by_resolved: dict[str, str] = {}
        by_raw: dict[str, str] = {}
        by_name: dict[str, list[str]] = {}
        for job, run_path, _ in active_entries:
            by_resolved[str(run_path.resolve())] = job.source_r2_key
            by_raw[str(run_path)] = job.source_r2_key
            by_name.setdefault(run_path.name, []).append(job.source_r2_key)

        grouped_pages: dict[str, list[dict[str, Any]]] = {
            job.source_r2_key: [] for job, _, _ in active_entries
        }
        for item in payload["results"]:
            if not isinstance(item, dict):
                continue
            inp_str = str(item.get("input") or "")
            if not inp_str:
                continue
            matched_key = by_raw.get(inp_str)
            if matched_key is None:
                try:
                    matched_key = by_resolved.get(str(Path(inp_str).resolve()))
                except OSError:
                    matched_key = None
            if matched_key is None:
                cands = by_name.get(Path(inp_str).name, [])
                if len(cands) == 1:
                    matched_key = cands[0]
            if matched_key is not None:
                grouped_pages[matched_key].append(item)

        for job, _, total_pages in active_entries:

            def _safe_page_sort(rec: dict[str, Any]) -> int:
                raw_idx = rec.get("page_index")
                if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
                    return 10**9
                return raw_idx

            page_items = sorted(
                grouped_pages.get(job.source_r2_key, []),
                key=_safe_page_sort,
            )[: int(max_pages)]

            usable_pages: list[tuple[int, str]] = []
            pii_scan_texts: list[str] = []
            incomplete_pages: list[int] = []
            timed_out_pages: list[int] = []
            unreadable_pages: list[int] = []

            for fallback_idx, rec in enumerate(page_items):
                raw_idx = rec.get("page_index")
                valid_idx = isinstance(raw_idx, int) and not isinstance(raw_idx, bool)
                page_num = (raw_idx + 1) if valid_idx else (fallback_idx + 1)
                text = _scrub_control_chars(str(rec.get("text") or ""))
                raw_text = _scrub_control_chars(str(rec.get("raw_text") or ""))
                # Always scan BOTH text and raw_text (even on incomplete pages) for PII!
                if text:
                    pii_scan_texts.append(text)
                if raw_text and raw_text != text:
                    pii_scan_texts.append(raw_text)
                is_complete = valid_idx and (rec.get("complete") is True)
                if not is_complete:
                    reason_low = str(rec.get("finish_reason") or "").strip().lower()
                    inc_raw = rec.get("incomplete_reason")
                    inc_low = None if inc_raw is None else str(inc_raw).strip().lower()
                    if (
                        valid_idx
                        and reason_low == "unreadable"
                        and not text.strip()
                        and inc_low in (None, "", "unreadable")
                    ):
                        unreadable_pages.append(page_num)
                    elif "timeout" in reason_low or "timed_out" in reason_low:
                        timed_out_pages.append(page_num)
                    else:
                        incomplete_pages.append(page_num)
                usable_pages.append((page_num, text if is_complete else ""))

            expected_pages = min(total_pages, int(max_pages))
            seen_pages = {pnum for pnum, _ in usable_pages}
            for missing_p in range(1, expected_pages + 1):
                if missing_p not in seen_pages:
                    incomplete_pages.append(missing_p)

            results_by_key[job.source_r2_key] = _build_ocr_document_output(
                usable_pages=usable_pages,
                pii_scan_texts=pii_scan_texts,
                total_pages=total_pages,
                extracted_pages=len(page_items),
                source_r2_key=job.source_r2_key,
                source_sha256=job.source_sha256,
                source_group=job.source_group,
                source_trust=job.source_trust,
                doc_category=job.doc_category,
                extractor_tool=extractor_tool,
                max_pages=int(max_pages),
                incomplete_pages=incomplete_pages,
                timed_out_pages=timed_out_pages,
                unreadable_pages=unreadable_pages,
            )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return results_by_key


def _ocr_single_png_tesseract(
    png_path: Path,
    *,
    tesseract_bin: str,
    ocr_env: dict[str, str],
    page_timeout_sec: float,
) -> tuple[str, bool]:
    """Run ``tesseract`` with ``OMP_THREAD_LIMIT=1``; return ``(text, timed_out)``."""
    cmd = [
        tesseract_bin,
        str(png_path),
        "stdout",
        "--psm",
        "6",
        "-l",
        "eng",
        "-c",
        "preserve_interword_spaces=1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=page_timeout_sec,
            env=ocr_env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "", True
    if proc.returncode != 0:
        err = _sanitize_stderr(proc.stderr or "")
        raise RuntimeError(f"tesseract failed on {png_path.name} (exit {proc.returncode}): {err}")
    return _scrub_control_chars(proc.stdout or ""), False


def _ocr_pdf_tesseract(
    pdf_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str = "",
    source_trust: str = "official_or_primary",
    doc_category: str = "official_election_pdf",
    max_pages: int = 40,
    dpi: int = 180,
    page_timeout_sec: float = 30.0,
    max_pdf_bytes: int = MAX_PDF_BYTES,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Fallback Poppler + Tesseract OCR adapter for hosts without Apple Silicon ``fast-ocr``."""
    path = Path(pdf_path)
    validate_pdf_file(path, max_bytes=max_pdf_bytes)

    pdftoppm_bin = _find_cli_binary("pdftoppm")
    tesseract_bin = _find_cli_binary("tesseract")
    total_pages = get_pdf_page_count(path)
    page_limit = min(total_pages, int(max_pages)) if total_pages > 0 else int(max_pages)

    ocr_env = dict(os.environ)
    ocr_env["OMP_THREAD_LIMIT"] = "1"

    pages: list[tuple[int, str]] = []
    timed_out_pages: list[int] = []
    incomplete_pages: list[int] = []
    if total_pages > 0:
        tmp_dir = Path(tempfile.mkdtemp(prefix="pdf_ocr_pages_"))
        try:
            prefix = tmp_dir / "page"
            raster_timeout = max(30.0, float(page_limit) * 5.0)
            raster_proc = subprocess.run(
                [
                    pdftoppm_bin,
                    "-png",
                    "-r",
                    str(int(dpi)),
                    "-f",
                    "1",
                    "-l",
                    str(int(page_limit)),
                    str(path),
                    str(prefix),
                ],
                capture_output=True,
                text=True,
                timeout=raster_timeout,
                check=False,
            )
            if raster_proc.returncode != 0:
                err = _sanitize_stderr(raster_proc.stderr or "")
                raise RuntimeError(
                    f"pdftoppm failed for {path.name} (exit {raster_proc.returncode}): {err}"
                )

            png_paths = sorted(tmp_dir.glob("page-*.png"), key=_page_image_sort_key)
            for page_idx, png_path in enumerate(png_paths[:page_limit], start=1):
                try:
                    page_text, timed_out = _ocr_single_png_tesseract(
                        png_path,
                        tesseract_bin=tesseract_bin,
                        ocr_env=ocr_env,
                        page_timeout_sec=float(page_timeout_sec),
                    )
                    if timed_out:
                        timed_out_pages.append(page_idx)
                    pages.append((page_idx, "" if timed_out else page_text))
                finally:
                    png_path.unlink(missing_ok=True)
            if len(png_paths) < page_limit:
                incomplete_pages.extend(range(len(png_paths) + 1, page_limit + 1))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return _build_ocr_document_output(
        usable_pages=pages,
        pii_scan_texts=[text for _, text in pages],
        total_pages=total_pages,
        extracted_pages=len(pages),
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_group=source_group,
        source_trust=source_trust,
        doc_category=doc_category,
        extractor_tool=OCR_EXTRACTOR_TOOL,
        max_pages=int(max_pages),
        incomplete_pages=incomplete_pages,
        timed_out_pages=timed_out_pages,
    )


def ocr_pdf_to_tables(
    pdf_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str = "",
    source_trust: str = "official_or_primary",
    doc_category: str = "official_election_pdf",
    max_pages: int = 40,
    dpi: int = 180,
    page_timeout_sec: float = 30.0,
    engine: str = "auto",
    fast_ocr_bin: Path | str | None = None,
    fast_ocr_backend: str = "auto",
    triage_dpi: int = 100,
    max_pdf_bytes: int = MAX_PDF_BYTES,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """OCR a single scanned PDF into Silver table rows + document summary metadata.

    Defaults to ``engine="auto"`` which selects Apple Silicon ``fast-ocr`` when available
    (via ``fast_ocr_bin``, ``FAST_OCR_BIN``, or ``PATH``) and automatically falls back to
    local ``tesseract`` on non-macOS / CI hosts.
    """
    if max_pages <= 0:
        raise ValueError(f"max_pages must be positive, got {max_pages}")
    if dpi <= 0:
        raise ValueError(f"dpi must be positive, got {dpi}")
    if page_timeout_sec <= 0:
        raise ValueError(f"page_timeout_sec must be positive, got {page_timeout_sec}")

    resolved_engine, resolved_fast_ocr = resolve_ocr_engine(engine, fast_ocr_bin=fast_ocr_bin)
    if resolved_engine == "fast-ocr":
        job = PdfOcrJob(
            pdf_path=Path(pdf_path),
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_group=source_group,
            source_trust=source_trust,
            doc_category=doc_category,
        )
        batch_out = ocr_pdf_batch_fast_ocr(
            [job],
            fast_ocr_bin=resolved_fast_ocr,
            backend=fast_ocr_backend,
            max_pages=max_pages,
            dpi=dpi,
            triage_dpi=triage_dpi,
            timeout_sec=max(120.0, float(max_pages) * float(page_timeout_sec)),
            max_pdf_bytes=max_pdf_bytes,
        )
        return batch_out[source_r2_key]

    return _ocr_pdf_tesseract(
        pdf_path,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_group=source_group,
        source_trust=source_trust,
        doc_category=doc_category,
        max_pages=max_pages,
        dpi=dpi,
        page_timeout_sec=page_timeout_sec,
        max_pdf_bytes=max_pdf_bytes,
    )


def ocr_results_to_frames(
    results: Sequence[tuple[pd.DataFrame, dict[str, Any]]],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Assemble a batch of ``(tables_df, summary)`` OCR outputs into canonical Silver frames."""
    summaries = [summary for _, summary in results]
    non_empty_tables = [df for df, _ in results if not df.empty]
    df_sum = (
        pd.DataFrame(summaries, columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
        if summaries
        else pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
    )
    df_tables = (
        pd.concat(non_empty_tables, ignore_index=True).loc[:, list(PDF_TABLE_ROWS_COLUMNS)]
        if non_empty_tables
        else pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))
    )
    return df_sum, df_tables


__all__ = [
    "OCR_EXTRACTOR_TOOL",
    "PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA",
    "PDF_DOCUMENT_SUMMARY_COLUMNS",
    "PDF_SUMMARY_COLUMNS",
    "PDF_TABLE_COLUMNS",
    "PDF_TABLE_ROWS_ARROW_SCHEMA",
    "PDF_TABLE_ROWS_COLUMNS",
    "PdfOcrJob",
    "VALID_FAST_OCR_BACKENDS",
    "VALID_OCR_ENGINES",
    "detect_ocr_pii_markers",
    "extract_ocr_table_rows",
    "fast_ocr_extractor_tool",
    "get_pdf_page_count",
    "ocr_pdf_batch_fast_ocr",
    "ocr_pdf_to_tables",
    "ocr_results_to_frames",
    "parse_gfm_markdown_tables",
    "parse_html_tables",
    "resolve_fast_ocr_binary",
    "resolve_ocr_engine",
]
