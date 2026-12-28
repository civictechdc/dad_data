#!/usr/bin/env python3
"""Wave 4D local OCR CLI for scanned official PDFs (``fast-ocr`` primary + ``tesseract`` fallback).

Reads one or more ``pdf_document_summary``-compatible Parquets (via repeatable
``--pdf-summary-parquet``), filters strictly to scanned official PDFs (``needs_ocr == True``
and ``pii_flagged == False``), optionally resumes past already-OCR'd keys (``--resume``),
fetches or reuses local raw PDFs politely under an ``R2Client`` rate limit, runs batched
Apple Silicon ``fast-ocr`` (so ``ovisocr3-x4v`` loads once per batch) or parallel
``tesseract`` fallback, enforces fail-closed PII and quarantine gates, deletes temporary
PDFs immediately after each batch/document finishes, and writes ZSTD Silver Parquets plus
``.sha256.json`` receipts:
- ``silver/v1/pdf_reports/pdf_ocr_tables.parquet``
- ``silver/v1/pdf_reports/pdf_ocr_summary.parquet``
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    resolve_catalog_row_source_trust,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._runner_common import adapter_parser_version
from r2_silver_intake.cli.probe_r2_archive import (
    load_extra_quarantine_keys,
    resolve_local_asset_path,
)
from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.intake.adapters.pdf_ocr import (
    OCR_EXTRACTOR_TOOL,
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    VALID_FAST_OCR_BACKENDS,
    VALID_OCR_ENGINES,
    PdfOcrJob,
    fast_ocr_extractor_tool,
    ocr_pdf_batch_fast_ocr,
    ocr_pdf_to_tables,
    ocr_results_to_frames,
    resolve_ocr_engine,
)
from r2_silver_intake.intake.oracle import (
    RemapDirective,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.writers import write_silver_parquet

DEFAULT_MIN_FREE_DISK_GIB: float = 25.0
PDF_OCR_TABLES_R2_KEY: str = "silver/v1/pdf_reports/pdf_ocr_tables.parquet"
PDF_OCR_SUMMARY_R2_KEY: str = "silver/v1/pdf_reports/pdf_ocr_summary.parquet"
_PDF_REMAP_ROUTES: frozenset[str] = frozenset({"pdf_report", "pdf_reports"})
_HARD_REMAP_BLOCK_TOKENS: tuple[str, ...] = ("pii", "empty_or_corrupt", "probe_error")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _classify_error_reason(exc: Exception) -> str:
    """Return a coarse, path-free skip reason tag for catalog reporting."""
    msg = str(exc).lower()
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
    if "%pdf-" in msg:
        return "invalid_pdf_header"
    return f"ocr_err_{type(exc).__name__.lower()}"


def load_pdf_summary_frames(paths: Sequence[Path]) -> pd.DataFrame:
    """Load and concatenate one or more ``pdf_document_summary``-compatible Parquets."""
    if not paths:
        raise ValueError("At least one --pdf-summary-parquet path is required.")
    frames = [pd.read_parquet(Path(p)) for p in paths]
    non_empty = [df for df in frames if not df.empty]
    if not non_empty:
        return frames[0]
    if len(non_empty) == 1:
        return non_empty[0]
    return pd.concat(non_empty, ignore_index=True, sort=False)


def select_ocr_candidates(
    summary_df: pd.DataFrame,
    *,
    extra_quarantine: dict[str, str] | None = None,
    already_processed_keys: set[str] | frozenset[str] | None = None,
    include_all_pdfs: bool = False,
    limit: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Filter ``pdf_document_summary`` to eligible non-PII PDFs for OCR.

    By default (``include_all_pdfs=False``) selects only ``needs_ocr==True`` and
    ``pii_flagged==False`` rows. When ``include_all_pdfs=True``, selects every
    ``pii_flagged==False`` PDF so digital and scanned PDFs share one unified OCR engine.

    Also enforces fail-closed quarantine checks against ``KNOWN_MISLABELED_MIRROR_KEYS``,
    ``KNOWN_MANUAL_REVIEW_GATES``, and optional audit quarantine keys, skips any keys in
    ``already_processed_keys`` (for ``--resume``), and returns ``(candidates, pre_skipped)``
    in deterministic sorted ``source_r2_key`` order.
    """
    required = {"source_r2_key", "source_sha256", "needs_ocr", "pii_flagged"}
    missing = sorted(required - set(summary_df.columns))
    if missing:
        raise ValueError(f"pdf_document_summary missing required columns: {missing}")

    if summary_df.empty:
        return [], []

    needs_ocr_mask = pd.Series(
        [bool(v) if pd.notna(v) else False for v in summary_df["needs_ocr"].tolist()],
        index=summary_df.index,
        dtype=bool,
    )
    pii_mask = pd.Series(
        [bool(v) if pd.notna(v) else False for v in summary_df["pii_flagged"].tolist()],
        index=summary_df.index,
        dtype=bool,
    )
    if include_all_pdfs:
        eligible_df = summary_df.loc[~pii_mask].copy()
    else:
        eligible_df = summary_df.loc[needs_ocr_mask & (~pii_mask)].copy()

    blocked_extra = dict(extra_quarantine or {})
    done_keys = set(already_processed_keys or ())
    seen_keys: set[str] = set()
    candidates: list[dict[str, Any]] = []
    pre_skipped: list[dict[str, str]] = []

    for row in sorted(
        eligible_df.to_dict(orient="records"),
        key=lambda r: str(r.get("source_r2_key") or ""),
    ):
        rk = str(row.get("source_r2_key") or "").strip()
        if not rk or rk in seen_keys:
            continue
        seen_keys.add(rk)
        if rk in done_keys:
            continue
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        if q_entry is not None:
            pre_skipped.append({"r2_key": rk, "reason": q_entry[0]})
            continue
        if (
            remap_dir is not None
            and remap_dir.remap_route
            and remap_dir.remap_route not in _PDF_REMAP_ROUTES
        ):
            pre_skipped.append(
                {"r2_key": rk, "reason": f"remapped_non_pdf_route:{remap_dir.remap_route}"}
            )
            continue
        if rk in blocked_extra:
            ext_q = str(blocked_extra[rk])
            if remap_dir is None or any(tok in ext_q.lower() for tok in _HARD_REMAP_BLOCK_TOKENS):
                pre_skipped.append({"r2_key": rk, "reason": ext_q})
                continue
        candidates.append(row)

    if limit > 0:
        candidates = candidates[: int(limit)]
    return candidates, pre_skipped


def _load_resume_state(
    stage_dir: Path,
    *,
    prior_catalog_path: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, set[str]]:
    """Load previously staged Silver OCR Parquets and PII-blocked keys for ``--resume``."""
    out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    sum_pq = out_dir / "pdf_ocr_summary.parquet"
    tbl_pq = out_dir / "pdf_ocr_tables.parquet"

    prev_sum = (
        pd.read_parquet(sum_pq).loc[:, list(PDF_DOCUMENT_SUMMARY_COLUMNS)]
        if sum_pq.is_file()
        else pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
    )
    prev_tbl = (
        pd.read_parquet(tbl_pq).loc[:, list(PDF_TABLE_ROWS_COLUMNS)]
        if tbl_pq.is_file()
        else pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))
    )

    prev_pii_blocked: set[str] = set()
    cat_candidates = [
        p
        for p in (prior_catalog_path, stage_dir / "pdf_ocr_catalog.v1.json")
        if p is not None and p.is_file()
    ]
    for cat_path in cat_candidates:
        try:
            doc = json.loads(cat_path.read_text(encoding="utf-8"))
            for key in doc.get("pii_blocked_keys") or ():
                if isinstance(key, str) and key.strip():
                    prev_pii_blocked.add(key.strip())
        except Exception:
            continue

    return prev_sum, prev_tbl, prev_pii_blocked


def _merge_resume_frames(
    prev_sum: pd.DataFrame,
    prev_tbl: pd.DataFrame,
    new_sum: pd.DataFrame,
    new_tbl: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Deterministically merge prior resumed Silver frames with newly OCR'd frames."""
    sum_parts = [df for df in (prev_sum, new_sum) if not df.empty]
    if sum_parts:
        merged_sum = pd.concat(sum_parts, ignore_index=True).loc[
            :, list(PDF_DOCUMENT_SUMMARY_COLUMNS)
        ]
        merged_sum = (
            merged_sum.drop_duplicates(subset=["source_r2_key"], keep="last")
            .sort_values("source_r2_key", kind="mergesort")
            .reset_index(drop=True)
        )
    else:
        merged_sum = pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))

    tbl_parts = [df for df in (prev_tbl, new_tbl) if not df.empty]
    if tbl_parts:
        new_keys = set(new_sum["source_r2_key"].astype(str)) if not new_sum.empty else set()
        cleaned_parts: list[pd.DataFrame] = []
        if not prev_tbl.empty:
            keep_prev = prev_tbl.loc[~prev_tbl["source_r2_key"].astype(str).isin(new_keys)]
            if not keep_prev.empty:
                cleaned_parts.append(keep_prev)
        if not new_tbl.empty:
            cleaned_parts.append(new_tbl)
        merged_tbl = (
            pd.concat(cleaned_parts, ignore_index=True)
            .loc[:, list(PDF_TABLE_ROWS_COLUMNS)]
            .sort_values(["source_r2_key", "page_num", "row_index"], kind="mergesort")
            .reset_index(drop=True)
            if cleaned_parts
            else pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))
        )
    else:
        merged_tbl = pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))

    return merged_sum, merged_tbl


def _record_and_maybe_upload_silver(
    client: R2Client | None,
    pq_path: Path,
    rec_path: Path,
    silver_r2_key: str,
    *,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    """Validate receipt for private leaks, optionally upload Parquet + receipt, and return meta."""
    rec_payload = json.loads(rec_path.read_text(encoding="utf-8"))
    rec_payload.pop("local_path", None)
    assert_no_private_leaks(rec_payload, label=rec_path.name)

    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
    meta = pq.read_metadata(pq_path)
    rec_r2_key = f"{silver_r2_key}.sha256.json"
    uploaded = False

    if upload and client is not None:
        client.put_file(silver_r2_key, pq_path, content_type="application/octet-stream")
        upload_receipt = dict(rec_payload)
        upload_receipt["silver_r2_key"] = silver_r2_key
        client.put_json(rec_r2_key, upload_receipt)
        uploaded = True
        if not keep_local:
            pq_path.unlink(missing_ok=True)
            rec_path.unlink(missing_ok=True)

    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": rec_r2_key,
        "parquet_bytes": int(size_bytes),
        "parquet_sha256": sha_hex,
        "parquet_md5": md5_hex,
        "row_count": int(meta.num_rows),
        "col_count": int(meta.num_columns),
        "uploaded": uploaded,
    }


def _write_staged_silver_pair(
    df_summary: pd.DataFrame,
    df_tables: pd.DataFrame,
    *,
    stage_dir: Path,
    bucket: str,
    extractor_tool: str,
    dpi: int,
    max_pages: int,
    pii_blocked_count: int,
) -> tuple[tuple[Path, Path], tuple[Path, Path]]:
    """Atomically write ``pdf_ocr_summary.parquet`` + ``pdf_ocr_tables.parquet`` and receipts."""
    out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    out_dir.mkdir(parents=True, exist_ok=True)

    source_shas: dict[str, str] = {}
    if not df_summary.empty:
        for rk, sha in zip(
            df_summary["source_r2_key"].astype(str),
            df_summary["source_sha256"].astype(str),
            strict=True,
        ):
            source_shas[rk] = sha

    source_urls = [f"r2://{bucket}/{rk}" for rk in sorted(source_shas)]
    fallback_derived_from: list[str] = []
    if not source_urls:
        source_urls = [f"r2://{bucket}/silver/v1/pdf_reports/pdf_document_summary.parquet"]
        fallback_derived_from = ["silver/v1/pdf_reports/pdf_document_summary.parquet"]

    remap_entries: list[dict[str, Any]] = []
    for rk in sorted(source_shas):
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        if q_entry is None and isinstance(remap_dir, RemapDirective):
            src_key = remap_dir.remapped_from_r2_key or remap_dir.r2_key
            reason = (remap_dir.reason or "").strip() or f"S1 override remap for {src_key}"
            entry: dict[str, Any] = {
                "r2_key": remap_dir.r2_key,
                "remapped_from_r2_key": src_key,
                "remap_reason": reason,
            }
            if remap_dir.remap_state:
                entry["remap_state"] = remap_dir.remap_state
            if remap_dir.remap_county:
                entry["remap_county"] = remap_dir.remap_county
            if remap_dir.remap_cycle:
                entry["remap_cycle"] = remap_dir.remap_cycle
            if remap_dir.remap_route:
                entry["remap_route"] = remap_dir.remap_route
            remap_entries.append(entry)

    remap_meta: dict[str, Any] = {}
    if len(remap_entries) == 1:
        only = remap_entries[0]
        remap_meta = {
            "remapped_from_r2_key": only["remapped_from_r2_key"],
            "remap_reason": only["remap_reason"],
            "remapped_inputs": remap_entries,
        }
        for k in ("remap_state", "remap_county", "remap_cycle", "remap_route"):
            if k in only:
                remap_meta[k] = only[k]
    elif len(remap_entries) > 1:
        remap_meta = {
            "remapped_from_r2_key": "; ".join(e["remapped_from_r2_key"] for e in remap_entries),
            "remap_reason": "; ".join(
                f"{e['remapped_from_r2_key']}: {e['remap_reason']}" for e in remap_entries
            ),
            "remapped_inputs": remap_entries,
        }

    still_needs_ocr_count = int(df_summary["needs_ocr"].sum()) if not df_summary.empty else 0
    pdfs_with_tables_count = (
        int((df_summary["table_rows_extracted"] > 0).sum()) if not df_summary.empty else 0
    )
    ocr_parser_version = adapter_parser_version("pdf_ocr")

    sum_extra: dict[str, Any] = {
        "extractor_tool": extractor_tool,
        "dpi": int(dpi),
        "max_pages": int(max_pages),
        "documents_processed": len(df_summary),
        "documents_still_needs_ocr": still_needs_ocr_count,
        "documents_with_tables": pdfs_with_tables_count,
        "pii_blocked_count": int(pii_blocked_count),
        **remap_meta,
    }
    tbl_extra: dict[str, Any] = {
        "extractor_tool": extractor_tool,
        "dpi": int(dpi),
        "max_pages": int(max_pages),
        "table_rows_extracted": len(df_tables),
        "documents_with_tables": pdfs_with_tables_count,
        "pii_blocked_count": int(pii_blocked_count),
        **remap_meta,
    }
    if fallback_derived_from:
        sum_extra["derived_from"] = list(fallback_derived_from)
        tbl_extra["derived_from"] = list(fallback_derived_from)

    sum_pair = write_silver_parquet(
        df_summary,
        out_dir / "pdf_ocr_summary.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        raw_sha256=source_shas,
        visibility="public",
        adapter_id="pdf_ocr",
        parser_version=ocr_parser_version,
        silver_r2_key=PDF_OCR_SUMMARY_R2_KEY,
        extra_meta=sum_extra,
    )
    tbl_pair = write_silver_parquet(
        df_tables,
        out_dir / "pdf_ocr_tables.parquet",
        expected_columns=PDF_TABLE_ROWS_COLUMNS,
        arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        raw_sha256=source_shas,
        visibility="public",
        adapter_id="pdf_ocr",
        parser_version=ocr_parser_version,
        silver_r2_key=PDF_OCR_TABLES_R2_KEY,
        extra_meta=tbl_extra,
    )
    return sum_pair, tbl_pair


def _materialize_pdf_for_row(
    row: dict[str, Any],
    *,
    idx: int,
    tmp_root: Path,
    client: R2Client | None,
    eavs_data_dir: Path | None,
    corpora_root: Path | None,
) -> tuple[PdfOcrJob | None, Path | None, bool, str]:
    """Resolve local PDF or fetch from R2 into ``tmp_root``; return ``(job, tmp, local, err)``."""
    rk = str(row["source_r2_key"])
    sha = str(row.get("source_sha256") or "")
    source_group = str(row.get("source_group") or "")
    source_trust = resolve_catalog_row_source_trust(rk, row=row, source_group=source_group)
    doc_category = str(row.get("doc_category") or "official_election_pdf")

    local_path = resolve_local_asset_path(
        rk, eavs_data_dir=eavs_data_dir, corpora_root=corpora_root
    )
    if local_path is not None:
        job = PdfOcrJob(
            pdf_path=local_path,
            source_r2_key=rk,
            source_sha256=sha,
            source_group=source_group,
            source_trust=source_trust,
            doc_category=doc_category,
        )
        return job, None, True, ""

    if client is None:
        return None, None, False, "missing_r2_client"

    tmp_pdf = tmp_root / f"doc_{idx:05d}.pdf"
    try:
        client.download_to_file(rk, tmp_pdf)
    except Exception:
        tmp_pdf.unlink(missing_ok=True)
        return None, None, False, "download_err"

    job = PdfOcrJob(
        pdf_path=tmp_pdf,
        source_r2_key=rk,
        source_sha256=sha,
        source_group=source_group,
        source_trust=source_trust,
        doc_category=doc_category,
    )
    return job, tmp_pdf, False, ""


def run_pdf_ocr_batch(
    summary_df: pd.DataFrame,
    *,
    client: R2Client | None,
    stage_dir: Path,
    bucket: str = DEFAULT_RAW_BUCKET,
    engine: str = "auto",
    fast_ocr_bin: Path | str | None = None,
    fast_ocr_backend: str = "auto",
    batch_size: int = 16,
    workers: int = 6,
    max_pages: int = 60,
    dpi: int = 180,
    triage_dpi: int = 100,
    page_timeout_sec: float = 30.0,
    min_free_gib: float = DEFAULT_MIN_FREE_DISK_GIB,
    include_all_pdfs: bool = False,
    limit: int = 0,
    resume: bool = False,
    prior_catalog_path: Path | None = None,
    upload: bool = False,
    keep_local: bool = True,
    extra_quarantine: dict[str, str] | None = None,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
) -> dict[str, Any]:
    """Run local OCR across eligible scanned official PDFs (``fast-ocr`` primary + fallback)."""
    if batch_size <= 0:
        raise ValueError(f"batch_size must be positive, got {batch_size}")

    stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

    resolved_engine, resolved_fast_ocr = resolve_ocr_engine(engine, fast_ocr_bin=fast_ocr_bin)
    extractor_tool = (
        fast_ocr_extractor_tool(fast_ocr_backend)
        if resolved_engine == "fast-ocr"
        else OCR_EXTRACTOR_TOOL
    )

    prev_sum = pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
    prev_tbl = pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))
    prev_pii_blocked: set[str] = set()
    resumed_existing_count = 0
    already_done_keys: set[str] = set()

    if resume:
        prev_sum, prev_tbl, prev_pii_blocked = _load_resume_state(
            stage_dir,
            prior_catalog_path=prior_catalog_path,
        )
        already_done_keys = set(prev_sum["source_r2_key"].astype(str)) | prev_pii_blocked
        resumed_existing_count = len(already_done_keys)

    candidates, pre_skipped = select_ocr_candidates(
        summary_df,
        extra_quarantine=extra_quarantine,
        already_processed_keys=already_done_keys,
        include_all_pdfs=include_all_pdfs,
        limit=limit,
    )

    skipped: list[dict[str, str]] = list(pre_skipped)
    pii_blocked: set[str] = set(prev_pii_blocked)
    accepted: list[tuple[str, str, pd.DataFrame, dict[str, Any]]] = []
    local_reused_count = 0
    r2_downloaded_count = 0

    if resolved_engine == "fast-ocr":
        n_batches = (len(candidates) + int(batch_size) - 1) // int(batch_size) if candidates else 0
        for b_idx in range(n_batches):
            assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)
            start_i = b_idx * int(batch_size)
            batch_rows = candidates[start_i : start_i + int(batch_size)]

            with tempfile.TemporaryDirectory(dir=stage_dir, prefix="pdf_ocr_raw_") as tmp_dir:
                tmp_root = Path(tmp_dir)
                downloaded_tmps: list[Path] = []
                batch_jobs: list[PdfOcrJob] = []

                try:
                    fetch_workers = max(1, min(int(workers), len(batch_rows)))
                    if fetch_workers == 1:
                        fetched = [
                            (
                                row,
                                _materialize_pdf_for_row(
                                    row,
                                    idx=start_i + off,
                                    tmp_root=tmp_root,
                                    client=client,
                                    eavs_data_dir=eavs_data_dir,
                                    corpora_root=corpora_root,
                                ),
                            )
                            for off, row in enumerate(batch_rows)
                        ]
                    else:
                        fetched = []
                        with ThreadPoolExecutor(max_workers=fetch_workers) as pool:
                            fut_map = {
                                pool.submit(
                                    _materialize_pdf_for_row,
                                    row,
                                    idx=start_i + off,
                                    tmp_root=tmp_root,
                                    client=client,
                                    eavs_data_dir=eavs_data_dir,
                                    corpora_root=corpora_root,
                                ): row
                                for off, row in enumerate(batch_rows)
                            }
                            for fut in as_completed(fut_map):
                                fetched.append((fut_map[fut], fut.result()))

                    for row, (job, tmp_pdf, reused_local, fetch_err) in sorted(
                        fetched, key=lambda pair: str(pair[0]["source_r2_key"])
                    ):
                        rk = str(row["source_r2_key"])
                        if reused_local:
                            local_reused_count += 1
                        elif not fetch_err:
                            r2_downloaded_count += 1
                        if tmp_pdf is not None:
                            downloaded_tmps.append(tmp_pdf)
                        if fetch_err or job is None:
                            skipped.append({"r2_key": rk, "reason": fetch_err or "download_err"})
                            continue
                        batch_jobs.append(job)

                    if batch_jobs:
                        batch_outputs: dict[str, tuple[pd.DataFrame, dict[str, Any]]] = {}
                        try:
                            batch_outputs = ocr_pdf_batch_fast_ocr(
                                batch_jobs,
                                fast_ocr_bin=resolved_fast_ocr,
                                backend=fast_ocr_backend,
                                max_pages=int(max_pages),
                                dpi=int(dpi),
                                triage_dpi=int(triage_dpi),
                            )
                        except Exception as batch_exc:
                            if len(batch_jobs) == 1:
                                skipped.append(
                                    {
                                        "r2_key": batch_jobs[0].source_r2_key,
                                        "reason": _classify_error_reason(batch_exc),
                                    }
                                )
                            else:
                                # Isolate any malformed PDF without dropping healthy siblings.
                                for single_job in batch_jobs:
                                    try:
                                        one = ocr_pdf_batch_fast_ocr(
                                            [single_job],
                                            fast_ocr_bin=resolved_fast_ocr,
                                            backend=fast_ocr_backend,
                                            max_pages=int(max_pages),
                                            dpi=int(dpi),
                                            triage_dpi=int(triage_dpi),
                                        )
                                        batch_outputs.update(one)
                                    except Exception as single_exc:
                                        skipped.append(
                                            {
                                                "r2_key": single_job.source_r2_key,
                                                "reason": _classify_error_reason(single_exc),
                                            }
                                        )

                        for job in batch_jobs:
                            pair = batch_outputs.get(job.source_r2_key)
                            if pair is None:
                                if not any(s["r2_key"] == job.source_r2_key for s in skipped):
                                    skipped.append(
                                        {"r2_key": job.source_r2_key, "reason": "fast_ocr_missing"}
                                    )
                                continue
                            tables_df, summary = pair
                            if summary["pii_flagged"]:
                                pii_blocked.add(job.source_r2_key)
                                skipped.append(
                                    {
                                        "r2_key": job.source_r2_key,
                                        "reason": "pdf_ocr_pii_marker_blocked",
                                    }
                                )
                                continue
                            accepted.append(
                                (job.source_r2_key, job.source_sha256, tables_df, summary)
                            )
                finally:
                    for tmp_pdf in downloaded_tmps:
                        tmp_pdf.unlink(missing_ok=True)

            print(
                f"[silver:pdf_ocr:{extractor_tool}] batch {b_idx + 1}/{n_batches} "
                f"ok={len(accepted)} pii_blocked={len(pii_blocked)} skip={len(skipped)}",
                flush=True,
            )
            if resume and (b_idx + 1) < n_batches:
                cur_new_sum, cur_new_tbl = ocr_results_to_frames(
                    [(tdf, sdict) for _, _, tdf, sdict in accepted]
                )
                ckpt_sum, ckpt_tbl = _merge_resume_frames(
                    prev_sum, prev_tbl, cur_new_sum, cur_new_tbl
                )
                _write_staged_silver_pair(
                    ckpt_sum,
                    ckpt_tbl,
                    stage_dir=stage_dir,
                    bucket=bucket,
                    extractor_tool=extractor_tool,
                    dpi=int(dpi),
                    max_pages=int(max_pages),
                    pii_blocked_count=len(pii_blocked),
                )
    else:
        with tempfile.TemporaryDirectory(dir=stage_dir, prefix="pdf_ocr_raw_") as tmp_dir:
            tmp_root = Path(tmp_dir)

            def _process_one_tesseract(
                idx_row: tuple[int, dict[str, Any]],
            ) -> tuple[str, str, pd.DataFrame | None, dict[str, Any] | None, str, bool]:
                idx, row = idx_row
                rk = str(row["source_r2_key"])
                sha = str(row.get("source_sha256") or "")
                job, tmp_pdf, reused_local, fetch_err = _materialize_pdf_for_row(
                    row,
                    idx=idx,
                    tmp_root=tmp_root,
                    client=client,
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                )
                try:
                    if fetch_err or job is None:
                        return rk, sha, None, None, fetch_err or "download_err", reused_local
                    tables_df, summary = ocr_pdf_to_tables(
                        job.pdf_path,
                        source_r2_key=job.source_r2_key,
                        source_sha256=job.source_sha256,
                        source_group=job.source_group,
                        source_trust=job.source_trust,
                        doc_category=job.doc_category,
                        max_pages=int(max_pages),
                        dpi=int(dpi),
                        page_timeout_sec=float(page_timeout_sec),
                        engine="tesseract",
                    )
                    return rk, sha, tables_df, summary, "", reused_local
                except Exception as exc:
                    return rk, sha, None, None, _classify_error_reason(exc), reused_local
                finally:
                    if tmp_pdf is not None:
                        tmp_pdf.unlink(missing_ok=True)

            eff_workers = max(1, min(int(workers), max(len(candidates), 1)))
            completed_count = 0
            raw_results: list[
                tuple[str, str, pd.DataFrame | None, dict[str, Any] | None, str, bool]
            ] = []

            if len(candidates) <= 1 or eff_workers == 1:
                for idx, row in enumerate(candidates):
                    raw_results.append(_process_one_tesseract((idx, row)))
                    completed_count += 1
                    if completed_count % 25 == 0 or completed_count == len(candidates):
                        assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)
                        print(
                            f"[silver:pdf_ocr:{extractor_tool}] "
                            f"{completed_count}/{len(candidates)} completed",
                            flush=True,
                        )
            else:
                with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                    futs = [
                        pool.submit(_process_one_tesseract, (idx, row))
                        for idx, row in enumerate(candidates)
                    ]
                    for fut in as_completed(futs):
                        raw_results.append(fut.result())
                        completed_count += 1
                        if completed_count % 25 == 0 or completed_count == len(candidates):
                            assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)
                            print(
                                f"[silver:pdf_ocr:{extractor_tool}] "
                                f"{completed_count}/{len(candidates)} completed",
                                flush=True,
                            )

        for rk, sha, tables_df, summary, err_reason, reused_local in sorted(
            raw_results, key=lambda item: item[0]
        ):
            if reused_local:
                local_reused_count += 1
            elif err_reason not in ("missing_r2_client", "download_err"):
                r2_downloaded_count += 1

            if err_reason or summary is None or tables_df is None:
                skipped.append({"r2_key": rk, "reason": err_reason or "ocr_err"})
                continue
            if summary["pii_flagged"]:
                pii_blocked.add(rk)
                skipped.append({"r2_key": rk, "reason": "pdf_ocr_pii_marker_blocked"})
                continue
            accepted.append((rk, sha, tables_df, summary))

    assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

    new_sum, new_tbl = ocr_results_to_frames(
        [(tables_df, summary) for _, _, tables_df, summary in accepted]
    )
    df_summary, df_tables = _merge_resume_frames(prev_sum, prev_tbl, new_sum, new_tbl)

    (pq_sum_path, rec_sum_path), (pq_tbl_path, rec_tbl_path) = _write_staged_silver_pair(
        df_summary,
        df_tables,
        stage_dir=stage_dir,
        bucket=bucket,
        extractor_tool=extractor_tool,
        dpi=int(dpi),
        max_pages=int(max_pages),
        pii_blocked_count=len(pii_blocked),
    )

    artifacts = [
        _record_and_maybe_upload_silver(
            client,
            pq_sum_path,
            rec_sum_path,
            PDF_OCR_SUMMARY_R2_KEY,
            upload=upload,
            keep_local=keep_local,
        ),
        _record_and_maybe_upload_silver(
            client,
            pq_tbl_path,
            rec_tbl_path,
            PDF_OCR_TABLES_R2_KEY,
            upload=upload,
            keep_local=keep_local,
        ),
    ]

    still_needs_ocr_count = int(df_summary["needs_ocr"].sum()) if not df_summary.empty else 0
    pdfs_with_tables_count = (
        int((df_summary["table_rows_extracted"] > 0).sum()) if not df_summary.empty else 0
    )

    catalog: dict[str, Any] = {
        "schema_version": "eavs_pdf_ocr_catalog.v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "engine": resolved_engine,
        "extractor_tool": extractor_tool,
        "config": {
            "engine_requested": engine,
            "fast_ocr_backend": fast_ocr_backend if resolved_engine == "fast-ocr" else "",
            "batch_size": int(batch_size),
            "workers": int(workers),
            "max_pages": int(max_pages),
            "dpi": int(dpi),
            "triage_dpi": int(triage_dpi),
            "page_timeout_sec": float(page_timeout_sec),
            "limit": int(limit),
            "include_all_pdfs": bool(include_all_pdfs),
            "resume": bool(resume),
            "uploaded_to_r2": bool(upload),
        },
        "summary": {
            "input_summary_rows": int(len(summary_df)),
            "resumed_existing_keys": int(resumed_existing_count),
            "eligible_candidates": int(len(candidates)),
            "processed_files": int(len(accepted)),
            "total_silver_documents": int(len(df_summary)),
            "skipped_files": int(len(skipped)),
            "pii_blocked_count": int(len(pii_blocked)),
            "documents_resolved_text": int(len(df_summary) - still_needs_ocr_count),
            "documents_still_needs_ocr": int(still_needs_ocr_count),
            "documents_with_tables": int(pdfs_with_tables_count),
            "table_rows_extracted": int(len(df_tables)),
            "local_reused_files": int(local_reused_count),
            "r2_downloaded_files": int(r2_downloaded_count),
        },
        "skipped_reasons": dict(Counter(s["reason"] for s in skipped)),
        "pii_blocked_keys": sorted(pii_blocked),
        "artifacts": artifacts,
    }
    assert_no_private_leaks(catalog, label="pdf_ocr_catalog.v1.json")
    return catalog


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--pdf-summary-parquet",
        type=Path,
        action="append",
        required=True,
        help=(
            "Path to a pdf_document_summary-compatible Parquet file. "
            "Pass multiple times to combine scanned PDFs across waves."
        ),
    )
    p.add_argument(
        "--stage-dir",
        type=Path,
        required=True,
        help="Staging root where silver/v1/pdf_reports/pdf_ocr_*.parquet will be written.",
    )
    p.add_argument(
        "--out-catalog",
        type=Path,
        default=None,
        help="Output JSON catalog receipt path (default: <stage-dir>/pdf_ocr_catalog.v1.json).",
    )
    p.add_argument(
        "--audit-json",
        type=Path,
        default=None,
        help="Optional votedatabase_mirror_audit.json for extra fail-closed quarantine keys.",
    )
    p.add_argument(
        "--eavs-data-dir",
        type=Path,
        default=None,
        help="Optional local eavs_clc/data directory to reuse before downloading from R2.",
    )
    p.add_argument(
        "--corpora-root",
        type=Path,
        default=None,
        help="Optional local corpora root containing eavs_big_harvests/ to reuse locally.",
    )
    p.add_argument("--env-file", type=Path, default=None, help="Optional .env with R2 token.")
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument(
        "--engine",
        choices=VALID_OCR_ENGINES,
        default="auto",
        help="OCR engine: 'auto' prefers fast-ocr and falls back to tesseract if unavailable.",
    )
    p.add_argument(
        "--fast-ocr-bin",
        type=Path,
        default=None,
        help="Explicit path to local fast-ocr executable (else FAST_OCR_BIN env or PATH).",
    )
    p.add_argument(
        "--fast-ocr-backend",
        choices=VALID_FAST_OCR_BACKENDS,
        default="auto",
        help="fast-ocr routing backend ('auto', 'apple-vision', or 'ovis').",
    )
    p.add_argument(
        "--batch-size",
        type=int,
        default=16,
        help="PDFs processed per single fast-ocr batch invocation (default: 16).",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=6,
        help="Parallel fetch workers (fast-ocr) or parallel OCR workers (tesseract).",
    )
    p.add_argument(
        "--max-pages",
        type=int,
        default=60,
        help="Maximum pages OCR'd per PDF (default: 60).",
    )
    p.add_argument("--dpi", type=int, default=180, help="Rasterization DPI (default: 180).")
    p.add_argument(
        "--triage-dpi",
        type=int,
        default=100,
        help="Apple Vision triage DPI for fast-ocr (default: 100).",
    )
    p.add_argument(
        "--page-timeout-sec",
        type=float,
        default=30.0,
        help="Per-page timeout in seconds (default: 30.0).",
    )
    p.add_argument(
        "--max-rps",
        type=float,
        default=1.5,
        help="Polite R2 REST v4 request rate limit.",
    )
    p.add_argument(
        "--min-free-gib",
        type=float,
        default=DEFAULT_MIN_FREE_DISK_GIB,
        help="Fail-closed free disk floor in GiB.",
    )
    p.add_argument(
        "--include-all-pdfs",
        action="store_true",
        help=(
            "Process all non-PII PDFs in summary Parquet (digital and scanned), "
            "not only needs_ocr==True."
        ),
    )
    p.add_argument(
        "--resume",
        action="store_true",
        help="Skip already-OCR'd or PII-blocked keys in existing staged outputs and merge cleanly.",
    )
    p.add_argument("--upload", action="store_true", help="Upload Silver outputs + receipts to R2.")
    p.add_argument(
        "--keep-local",
        action="store_true",
        help="Keep staged local Silver Parquets even when --upload is enabled.",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Process at most N remaining scanned official PDFs (0 = all).",
    )
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(args.stage_dir, min_free_gib=float(args.min_free_gib))

    summary_df = load_pdf_summary_frames(args.pdf_summary_parquet)
    extra_quarantine = load_extra_quarantine_keys(args.audit_json)
    out_cat = args.out_catalog or (args.stage_dir / "pdf_ocr_catalog.v1.json")

    already_done: set[str] = set()
    if args.resume:
        prev_sum, _, prev_pii = _load_resume_state(args.stage_dir, prior_catalog_path=out_cat)
        already_done = set(prev_sum["source_r2_key"].astype(str)) | prev_pii

    candidates, _ = select_ocr_candidates(
        summary_df,
        extra_quarantine=extra_quarantine,
        already_processed_keys=already_done,
        include_all_pdfs=bool(args.include_all_pdfs),
        limit=int(args.limit),
    )
    needs_remote_r2 = bool(args.upload) or any(
        resolve_local_asset_path(
            str(row["source_r2_key"]),
            eavs_data_dir=args.eavs_data_dir,
            corpora_root=args.corpora_root,
        )
        is None
        for row in candidates
    )

    client: R2Client | None = None
    if needs_remote_r2:
        token = load_r2_token(env_file=args.env_file)
        client = R2Client(
            account_id=args.account_id,
            bucket=args.bucket,
            token=token,
            max_rps=float(args.max_rps),
        )

    catalog = run_pdf_ocr_batch(
        summary_df,
        client=client,
        stage_dir=args.stage_dir,
        bucket=args.bucket,
        engine=str(args.engine),
        fast_ocr_bin=args.fast_ocr_bin,
        fast_ocr_backend=str(args.fast_ocr_backend),
        batch_size=int(args.batch_size),
        workers=int(args.workers),
        max_pages=int(args.max_pages),
        dpi=int(args.dpi),
        triage_dpi=int(args.triage_dpi),
        page_timeout_sec=float(args.page_timeout_sec),
        min_free_gib=float(args.min_free_gib),
        include_all_pdfs=bool(args.include_all_pdfs),
        limit=int(args.limit),
        resume=bool(args.resume),
        prior_catalog_path=out_cat,
        upload=bool(args.upload),
        keep_local=bool(args.keep_local) or not bool(args.upload),
        extra_quarantine=extra_quarantine,
        eavs_data_dir=args.eavs_data_dir,
        corpora_root=args.corpora_root,
    )

    out_cat.parent.mkdir(parents=True, exist_ok=True)
    out_cat.write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(catalog["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
