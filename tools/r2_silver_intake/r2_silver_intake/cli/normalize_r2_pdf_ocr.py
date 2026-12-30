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
from r2_silver_intake.cli._pdf_ocr_checkpoint import (
    CHECKPOINT_FILENAME,
    OcrBatchCheckpointWriter,
    ResumeKey,
    load_ocr_resume_state,
    make_resume_key,
)
from r2_silver_intake.cli._pdf_ocr_checkpoint import build_remap_meta as _build_remap_meta
from r2_silver_intake.cli._pdf_ocr_checkpoint import doc_checkpoint_event as _doc_checkpoint_event
from r2_silver_intake.cli._runner_common import adapter_parser_version
from r2_silver_intake.cli.probe_r2_archive import (
    load_extra_quarantine_keys,
    resolve_local_asset_path,
)
from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.intake.adapters.pdf_integrity import (
    MAX_PDF_BYTES,
    classify_pdf_error_reason,
    is_multipart_pdf_key,
    validate_pdf_file,
)
from r2_silver_intake.intake.adapters.pdf_ocr import (
    OCR_EXTRACTOR_TOOL,
    VALID_FAST_OCR_BACKENDS,
    VALID_OCR_ENGINES,
    PdfOcrJob,
    fast_ocr_extractor_tool,
    get_pdf_page_count,
    ocr_pdf_batch_fast_ocr,
    ocr_pdf_to_tables,
    resolve_ocr_engine,
)
from r2_silver_intake.intake.oracle import lookup_mirror_quarantine_or_remap

DEFAULT_MIN_FREE_DISK_GIB: float = 25.0
PDF_OCR_TABLES_R2_KEY: str = "silver/v1/pdf_reports/pdf_ocr_tables.parquet"
PDF_OCR_SUMMARY_R2_KEY: str = "silver/v1/pdf_reports/pdf_ocr_summary.parquet"
_PDF_REMAP_ROUTES: frozenset[str] = frozenset({"pdf_report", "pdf_reports"})
_HARD_REMAP_BLOCK_TOKENS: tuple[str, ...] = ("pii", "empty_or_corrupt", "probe_error")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _classify_error_reason(exc: Exception) -> str:
    """Return a coarse, path-free skip reason tag for catalog reporting."""
    return classify_pdf_error_reason(exc)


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


def _precheck_pdf_for_ocr(
    pdf_path: Path,
    *,
    max_pdf_bytes: int,
    max_pages: int,
) -> tuple[str, int]:
    """Validate integrity and page cap before GPU/CPU OCR; return ``(err_reason, pg_total)``."""
    try:
        validate_pdf_file(pdf_path, max_bytes=int(max_pdf_bytes))
        pg_total = get_pdf_page_count(pdf_path)
    except Exception as exc:
        return _classify_error_reason(exc), 0
    if pg_total > int(max_pages):
        return "pdf_exceeds_max_pages", int(pg_total)
    return "", int(pg_total)


def _truncated_deferred_event(rk: str, sha: str, pg_total: int, max_pages: int) -> dict[str, Any]:
    ev = _doc_checkpoint_event(
        source_r2_key=rk,
        source_sha256=sha,
        disposition="truncated_deferred",
        reason="pdf_exceeds_max_pages",
    )
    ev.update(
        {
            "truncated": True,
            "pages_total": int(pg_total),
            "pages_processed": 0,
            "max_pages": int(max_pages),
            "page_failure_status": "truncated",
        }
    )
    return ev


def _safe_str_field(val: Any) -> str:
    if val is None or pd.isna(val):
        return ""
    return str(val).strip()


def select_ocr_candidates(
    summary_df: pd.DataFrame,
    *,
    extra_quarantine: dict[str, str] | None = None,
    already_processed_keys: set[str] | frozenset[str] | None = None,
    completed_resume_keys: set[ResumeKey] | frozenset[ResumeKey] | None = None,
    ocr_engine: str = "",
    ocr_version: str = "",
    dpi: int = 180,
    include_all_pdfs: bool = False,
    limit: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Filter ``pdf_document_summary`` to eligible non-PII PDFs for OCR.

    Skips keys matching ``completed_resume_keys`` keyed on
    ``(source_r2_key, source_sha256, ocr_engine, ocr_version, dpi)`` (or legacy
    ``already_processed_keys`` when composite keys are not supplied), explicitly
    classifies split ``.pdf.partNNN`` objects as ``multipart_pdf_unsupported``, and
    enforces fail-closed quarantine checks in deterministic sorted order.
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
    done_resume = set(completed_resume_keys or ())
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
        if is_multipart_pdf_key(rk):
            pre_skipped.append({"r2_key": rk, "reason": "multipart_pdf_unsupported"})
            continue
        if done_resume and ocr_engine and ocr_version:
            rkey = make_resume_key(
                source_r2_key=rk,
                source_sha256=_safe_str_field(row.get("source_sha256")),
                ocr_engine=ocr_engine,
                ocr_version=ocr_version,
                dpi=int(dpi),
            )
            if rkey in done_resume:
                continue
        elif rk in done_keys:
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
    sha = _safe_str_field(row.get("source_sha256"))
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
    ocr_version: str | None = None,
    batch_size: int = 16,
    workers: int = 6,
    max_pages: int = 60,
    dpi: int = 180,
    triage_dpi: int = 100,
    page_timeout_sec: float = 30.0,
    max_pdf_bytes: int = MAX_PDF_BYTES,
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
    """Run local OCR across eligible scanned official PDFs with O(N) batch checkpointing."""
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
    eff_ocr_version = str(ocr_version or adapter_parser_version("pdf_ocr")).strip()

    resume_state = (
        load_ocr_resume_state(
            stage_dir,
            ocr_engine=extractor_tool,
            ocr_version=eff_ocr_version,
            dpi=int(dpi),
            max_pages=int(max_pages),
            prior_catalog_path=prior_catalog_path,
        )
        if resume
        else None
    )
    completed_resume_keys = resume_state.completed_resume_keys if resume_state else set()
    prev_pii_blocked = resume_state.pii_blocked_keys if resume_state else set()
    resumed_existing_count = len(completed_resume_keys)

    candidates, pre_skipped = select_ocr_candidates(
        summary_df,
        extra_quarantine=extra_quarantine,
        completed_resume_keys=completed_resume_keys,
        ocr_engine=extractor_tool,
        ocr_version=eff_ocr_version,
        dpi=int(dpi),
        include_all_pdfs=include_all_pdfs,
        limit=limit,
    )

    writer = OcrBatchCheckpointWriter(
        stage_dir=stage_dir,
        ocr_engine=extractor_tool,
        ocr_version=eff_ocr_version,
        dpi=int(dpi),
        resume=resume,
        resume_state=resume_state,
    )

    skipped: list[dict[str, str]] = list(pre_skipped)
    pii_blocked: set[str] = set(prev_pii_blocked)
    processed_files = 0
    truncated_count = 0
    incomplete_or_timed_out_count = 0
    local_reused_count = 0
    r2_downloaded_count = 0

    def _classify_doc_disposition(summary: dict[str, Any]) -> str:
        nonlocal truncated_count, incomplete_or_timed_out_count
        if summary.get("truncated"):
            truncated_count += 1
            return "truncated"
        if summary.get("incomplete_pages") or summary.get("timed_out_pages"):
            incomplete_or_timed_out_count += 1
            return "needs_ocr_retry"
        if summary.get("needs_ocr"):
            return "needs_ocr_retry"
        return "complete"

    if resolved_engine == "fast-ocr":
        n_batches = (len(candidates) + int(batch_size) - 1) // int(batch_size) if candidates else 0
        for b_idx in range(n_batches):
            assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)
            start_i = b_idx * int(batch_size)
            batch_rows = candidates[start_i : start_i + int(batch_size)]
            batch_accepted: list[tuple[str, str, pd.DataFrame, dict[str, Any]]] = []
            batch_events: list[dict[str, Any]] = []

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
                        sha = _safe_str_field(row.get("source_sha256"))
                        if reused_local:
                            local_reused_count += 1
                        elif not fetch_err:
                            r2_downloaded_count += 1
                        if tmp_pdf is not None:
                            downloaded_tmps.append(tmp_pdf)
                        if fetch_err or job is None:
                            reason = fetch_err or "download_err"
                            skipped.append({"r2_key": rk, "reason": reason})
                            batch_events.append(
                                _doc_checkpoint_event(
                                    source_r2_key=rk,
                                    source_sha256=sha,
                                    disposition="skipped",
                                    reason=reason,
                                )
                            )
                            continue
                        pre_reason, pg_total = _precheck_pdf_for_ocr(
                            job.pdf_path,
                            max_pdf_bytes=int(max_pdf_bytes),
                            max_pages=int(max_pages),
                        )
                        if pre_reason == "pdf_exceeds_max_pages":
                            truncated_count += 1
                            skipped.append({"r2_key": rk, "reason": pre_reason})
                            batch_events.append(
                                _truncated_deferred_event(rk, sha, pg_total, int(max_pages))
                            )
                            continue
                        if pre_reason:
                            skipped.append({"r2_key": rk, "reason": pre_reason})
                            batch_events.append(
                                _doc_checkpoint_event(
                                    source_r2_key=rk,
                                    source_sha256=sha,
                                    disposition="skipped",
                                    reason=pre_reason,
                                )
                            )
                            continue
                        batch_jobs.append(job)

                    if batch_jobs:
                        batch_outputs: dict[str, tuple[pd.DataFrame, dict[str, Any]]] = {}
                        job_err_reasons: dict[str, str] = {}
                        try:
                            batch_outputs = ocr_pdf_batch_fast_ocr(
                                batch_jobs,
                                fast_ocr_bin=resolved_fast_ocr,
                                backend=fast_ocr_backend,
                                max_pages=int(max_pages),
                                dpi=int(dpi),
                                triage_dpi=int(triage_dpi),
                                max_pdf_bytes=int(max_pdf_bytes),
                            )
                        except Exception as batch_exc:
                            if len(batch_jobs) == 1:
                                job_err_reasons[batch_jobs[0].source_r2_key] = (
                                    _classify_error_reason(batch_exc)
                                )
                            else:
                                for single_job in batch_jobs:
                                    try:
                                        one = ocr_pdf_batch_fast_ocr(
                                            [single_job],
                                            fast_ocr_bin=resolved_fast_ocr,
                                            backend=fast_ocr_backend,
                                            max_pages=int(max_pages),
                                            dpi=int(dpi),
                                            triage_dpi=int(triage_dpi),
                                            max_pdf_bytes=int(max_pdf_bytes),
                                        )
                                        batch_outputs.update(one)
                                    except Exception as single_exc:
                                        job_err_reasons[single_job.source_r2_key] = (
                                            _classify_error_reason(single_exc)
                                        )

                        for job in batch_jobs:
                            pair = batch_outputs.get(job.source_r2_key)
                            if pair is None:
                                reason = job_err_reasons.get(job.source_r2_key, "fast_ocr_missing")
                                skipped.append({"r2_key": job.source_r2_key, "reason": reason})
                                batch_events.append(
                                    _doc_checkpoint_event(
                                        source_r2_key=job.source_r2_key,
                                        source_sha256=job.source_sha256,
                                        disposition="skipped",
                                        reason=reason,
                                    )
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
                                batch_events.append(
                                    _doc_checkpoint_event(
                                        source_r2_key=job.source_r2_key,
                                        source_sha256=job.source_sha256,
                                        disposition="pii_blocked",
                                        reason="pdf_ocr_pii_marker_blocked",
                                        summary=summary,
                                    )
                                )
                                continue
                            disp = _classify_doc_disposition(summary)
                            pii_blocked.discard(job.source_r2_key)
                            batch_accepted.append(
                                (job.source_r2_key, job.source_sha256, tables_df, summary)
                            )
                            processed_files += 1
                            batch_events.append(
                                _doc_checkpoint_event(
                                    source_r2_key=job.source_r2_key,
                                    source_sha256=job.source_sha256,
                                    disposition=disp,
                                    summary=summary,
                                )
                            )
                finally:
                    for tmp_pdf in downloaded_tmps:
                        tmp_pdf.unlink(missing_ok=True)

            writer.record_batch(accepted=batch_accepted, checkpoint_events=batch_events)
            print(
                f"[silver:pdf_ocr:{extractor_tool}] batch {b_idx + 1}/{n_batches} "
                f"ok={processed_files} pii_blocked={len(pii_blocked)} skip={len(skipped)}",
                flush=True,
            )
    else:
        n_batches = (len(candidates) + int(batch_size) - 1) // int(batch_size) if candidates else 0
        with tempfile.TemporaryDirectory(dir=stage_dir, prefix="pdf_ocr_raw_") as tmp_dir:
            tmp_root = Path(tmp_dir)

            def _process_one_tesseract(
                idx_row: tuple[int, dict[str, Any]],
            ) -> tuple[str, str, pd.DataFrame | None, dict[str, Any] | None, str, bool, int]:
                idx, row = idx_row
                rk = str(row["source_r2_key"])
                sha = _safe_str_field(row.get("source_sha256"))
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
                        return rk, sha, None, None, fetch_err or "download_err", reused_local, 0
                    pre_reason, pg_total = _precheck_pdf_for_ocr(
                        job.pdf_path,
                        max_pdf_bytes=int(max_pdf_bytes),
                        max_pages=int(max_pages),
                    )
                    if pre_reason:
                        return rk, sha, None, None, pre_reason, reused_local, pg_total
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
                        max_pdf_bytes=int(max_pdf_bytes),
                    )
                    return rk, sha, tables_df, summary, "", reused_local, pg_total
                except Exception as exc:
                    return rk, sha, None, None, _classify_error_reason(exc), reused_local, 0
                finally:
                    if tmp_pdf is not None:
                        tmp_pdf.unlink(missing_ok=True)

            eff_workers = max(1, min(int(workers), max(len(candidates), 1)))
            completed_count = 0
            for b_idx in range(n_batches):
                assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)
                start_i = b_idx * int(batch_size)
                batch_rows = candidates[start_i : start_i + int(batch_size)]
                if len(batch_rows) <= 1 or eff_workers == 1:
                    raw_results = [
                        _process_one_tesseract((start_i + off, row))
                        for off, row in enumerate(batch_rows)
                    ]
                else:
                    raw_results = []
                    with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                        futs = [
                            pool.submit(_process_one_tesseract, (start_i + off, row))
                            for off, row in enumerate(batch_rows)
                        ]
                        for fut in as_completed(futs):
                            raw_results.append(fut.result())

                batch_accepted = []
                batch_events = []
                for rk, sha, tables_df, summary, err_reason, reused_local, pg_total in sorted(
                    raw_results, key=lambda item: item[0]
                ):
                    completed_count += 1
                    if reused_local:
                        local_reused_count += 1
                    elif err_reason not in ("missing_r2_client", "download_err"):
                        r2_downloaded_count += 1
                    if err_reason == "pdf_exceeds_max_pages":
                        truncated_count += 1
                        skipped.append({"r2_key": rk, "reason": err_reason})
                        batch_events.append(
                            _truncated_deferred_event(rk, sha, pg_total, int(max_pages))
                        )
                        continue
                    if err_reason or summary is None or tables_df is None:
                        reason = err_reason or "ocr_err"
                        skipped.append({"r2_key": rk, "reason": reason})
                        batch_events.append(
                            _doc_checkpoint_event(
                                source_r2_key=rk,
                                source_sha256=sha,
                                disposition="skipped",
                                reason=reason,
                            )
                        )
                        continue
                    if summary["pii_flagged"]:
                        pii_blocked.add(rk)
                        skipped.append({"r2_key": rk, "reason": "pdf_ocr_pii_marker_blocked"})
                        batch_events.append(
                            _doc_checkpoint_event(
                                source_r2_key=rk,
                                source_sha256=sha,
                                disposition="pii_blocked",
                                reason="pdf_ocr_pii_marker_blocked",
                                summary=summary,
                            )
                        )
                        continue
                    disp = _classify_doc_disposition(summary)
                    pii_blocked.discard(rk)
                    batch_accepted.append((rk, sha, tables_df, summary))
                    processed_files += 1
                    batch_events.append(
                        _doc_checkpoint_event(
                            source_r2_key=rk,
                            source_sha256=sha,
                            disposition=disp,
                            summary=summary,
                        )
                    )

                writer.record_batch(accepted=batch_accepted, checkpoint_events=batch_events)
                print(
                    f"[silver:pdf_ocr:{extractor_tool}] "
                    f"{completed_count}/{len(candidates)} completed",
                    flush=True,
                )

    assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

    out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    remap_keys = [k for k in writer.source_shas if k not in pii_blocked]
    if resume_state and resume_state.kept_summary_keys:
        remap_keys.extend(sorted(k for k in resume_state.kept_summary_keys if k not in pii_blocked))
    (pq_sum_path, rec_sum_path), (pq_tbl_path, rec_tbl_path), pair_stats = (
        writer.finalize_silver_pair(
            out_dir=out_dir,
            bucket=bucket,
            max_pages=int(max_pages),
            pii_blocked_count=len(pii_blocked),
            summary_r2_key=PDF_OCR_SUMMARY_R2_KEY,
            tables_r2_key=PDF_OCR_TABLES_R2_KEY,
            remap_meta=_build_remap_meta(remap_keys),
            pii_blocked_keys=pii_blocked,
        )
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

    total_silver_docs = pair_stats["summary_rows"]
    still_needs_ocr_count = pair_stats["documents_still_needs_ocr"]

    catalog: dict[str, Any] = {
        "schema_version": "eavs_pdf_ocr_catalog.v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "engine": resolved_engine,
        "extractor_tool": extractor_tool,
        "ocr_version": eff_ocr_version,
        "checkpoint_file": CHECKPOINT_FILENAME,
        "config": {
            "engine_requested": engine,
            "fast_ocr_backend": fast_ocr_backend if resolved_engine == "fast-ocr" else "",
            "ocr_version": eff_ocr_version,
            "batch_size": int(batch_size),
            "workers": int(workers),
            "max_pages": int(max_pages),
            "dpi": int(dpi),
            "triage_dpi": int(triage_dpi),
            "page_timeout_sec": float(page_timeout_sec),
            "max_pdf_bytes": int(max_pdf_bytes),
            "limit": int(limit),
            "include_all_pdfs": bool(include_all_pdfs),
            "resume": bool(resume),
            "uploaded_to_r2": bool(upload),
        },
        "summary": {
            "input_summary_rows": int(len(summary_df)),
            "resumed_existing_keys": int(resumed_existing_count),
            "eligible_candidates": int(len(candidates)),
            "processed_files": int(processed_files),
            "total_silver_documents": int(total_silver_docs),
            "skipped_files": int(len(skipped)),
            "pii_blocked_count": int(len(pii_blocked)),
            "truncated_documents": int(truncated_count),
            "incomplete_or_timed_out_documents": int(incomplete_or_timed_out_count),
            "documents_resolved_text": int(total_silver_docs - still_needs_ocr_count),
            "documents_still_needs_ocr": int(still_needs_ocr_count),
            "documents_with_tables": int(pair_stats["documents_with_tables"]),
            "table_rows_extracted": int(pair_stats["table_rows"]),
            "batch_shards_written": int(pair_stats["batch_shards_written"]),
            "summary_rows_sharded": int(pair_stats["summary_rows_sharded"]),
            "table_rows_sharded": int(pair_stats["table_rows_sharded"]),
            "checkpoint_records_written": int(pair_stats["checkpoint_records_written"]),
            "local_reused_files": int(local_reused_count),
            "r2_downloaded_files": int(r2_downloaded_count),
        },
        "skipped_reasons": dict(Counter(s["reason"] for s in skipped)),
        "pii_blocked_keys": sorted(pii_blocked),
        "resume_records": writer.resume_records,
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

    completed_resume_keys: set[ResumeKey] = set()
    eff_engine = ""
    eff_ver = adapter_parser_version("pdf_ocr")
    if args.resume:
        resolved_engine, _ = resolve_ocr_engine(str(args.engine), fast_ocr_bin=args.fast_ocr_bin)
        eff_engine = (
            fast_ocr_extractor_tool(str(args.fast_ocr_backend))
            if resolved_engine == "fast-ocr"
            else OCR_EXTRACTOR_TOOL
        )
        rstate = load_ocr_resume_state(
            args.stage_dir,
            ocr_engine=eff_engine,
            ocr_version=eff_ver,
            dpi=int(args.dpi),
            max_pages=int(args.max_pages),
            prior_catalog_path=out_cat,
        )
        completed_resume_keys = rstate.completed_resume_keys

    candidates, _ = select_ocr_candidates(
        summary_df,
        extra_quarantine=extra_quarantine,
        completed_resume_keys=completed_resume_keys,
        ocr_engine=eff_engine,
        ocr_version=eff_ver,
        dpi=int(args.dpi),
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
