"""Screen public PDF summaries and previously completed OCR keys before scheduling any work."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

from r2_silver_intake.cli._archive_pdf_ocr_checkpoint import safe_str_field
from r2_silver_intake.cli._pdf_ocr_checkpoint import ResumeKey, make_resume_key
from r2_silver_intake.cli._ring0_clearance import public_raw_denial
from r2_silver_intake.cli._source_keys import InvalidSourceKey, is_non_bucket_url, source_id
from r2_silver_intake.intake.adapters.pdf_integrity import is_multipart_pdf_key
from r2_silver_intake.intake.oracle import lookup_mirror_quarantine_or_remap

_PDF_REMAP_ROUTES = frozenset({"pdf_report", "pdf_reports"})
_HARD_REMAP_BLOCK_TOKENS = ("pii", "empty_or_corrupt", "probe_error")
PII_DENIALS = frozenset({"prior_pii_flagged", "ring1_enclave_permanent", "individual_pii_detected"})


def public_ocr_denials(
    rows: Sequence[dict[str, Any]],
    *,
    prior_keys: Collection[str] = (),
    source_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    parts: Mapping[str, list[str]] | None = None,
) -> dict[str, str]:
    """Any denial wins across duplicate summaries, including rows outside this run's limit."""
    denied: dict[str, str] = {}
    unchecked = set(prior_keys)
    for row in rows:
        key = safe_str_field(row.get("source_r2_key"))
        if not key:
            continue
        unchecked.discard(key)
        flag = row.get("pii_flagged")
        if not isinstance(flag, (bool, np.bool_)):
            denied[key] = "quarantine_unreviewed"
        elif flag:
            denied[key] = "prior_pii_flagged"
        elif reason := public_raw_denial(key, row, source_catalog=source_catalog):
            denied[key] = reason
        elif is_non_bucket_url(key):
            denied[key] = "quarantine_unreviewed"
    for key in unchecked:
        if reason := public_raw_denial(key, source_catalog=source_catalog):
            denied[key] = reason
        elif is_non_bucket_url(key):
            denied[key] = "quarantine_unreviewed"
    if parts:
        part_denials: dict[str, str] = {}
        for parent, members in parts.items():
            for part in members:
                if reason := public_raw_denial(part, source_catalog=source_catalog):
                    try:
                        part_denials[source_id(parent)] = reason
                    except InvalidSourceKey:
                        pass
                    break
        for key in {safe_str_field(r.get("source_r2_key")) for r in rows} | set(prior_keys):
            if key and key not in denied:
                try:
                    parent = source_id(key).partition("::")[0].strip()
                except InvalidSourceKey:
                    denied[key] = "quarantine_unreviewed"
                    continue
                if reason := part_denials.get(parent):
                    denied[key] = reason
    return denied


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
    prior_keys: Collection[str] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Screen all input and retained sources before deduplication and composite resume checks."""
    required = {"source_r2_key", "source_sha256", "needs_ocr", "pii_flagged"}
    missing = sorted(required - set(summary_df.columns))
    if missing:
        raise ValueError(f"pdf_document_summary missing required columns: {missing}")

    rows = summary_df.to_dict(orient="records")
    denied = public_ocr_denials(rows, prior_keys=prior_keys)
    eligible: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = safe_str_field(row.get("source_r2_key"))
        needs_ocr = row["needs_ocr"]
        if key and (include_all_pdfs or (pd.notna(needs_ocr) and needs_ocr)):
            eligible.setdefault(key, row)

    blocked_extra: dict[str, str] = {}
    for raw_k, reason in (extra_quarantine or {}).items():
        blocked_extra[raw_k] = str(reason)
        try:
            blocked_extra[source_id(raw_k)] = str(reason)
        except InvalidSourceKey:
            pass
    candidates: list[dict[str, Any]] = []
    for rk in sorted(eligible.keys() | set(prior_keys)):
        if rk in denied:
            continue
        if is_multipart_pdf_key(rk):
            denied[rk] = "multipart_pdf_unsupported"
            continue
        q_entry, remap = lookup_mirror_quarantine_or_remap(rk)
        if q_entry is not None:
            denied[rk] = q_entry[0]
            continue
        if remap and remap.remap_route and remap.remap_route not in _PDF_REMAP_ROUTES:
            denied[rk] = f"remapped_non_pdf_route:{remap.remap_route}"
            continue
        try:
            rk_id = source_id(rk)
        except InvalidSourceKey:
            denied[rk] = "quarantine_unreviewed"
            continue
        if rk in blocked_extra or rk_id in blocked_extra:
            reason = blocked_extra.get(rk) or blocked_extra[rk_id]
            if remap is None or any(tok in reason.lower() for tok in _HARD_REMAP_BLOCK_TOKENS):
                denied[rk] = reason
                continue
        if rk not in eligible:
            continue
        row = eligible[rk]
        if completed_resume_keys and ocr_engine and ocr_version:
            rkey = make_resume_key(
                source_r2_key=rk,
                source_sha256=safe_str_field(row.get("source_sha256")),
                ocr_engine=ocr_engine,
                ocr_version=ocr_version,
                dpi=int(dpi),
            )
            if rkey in completed_resume_keys:
                continue
        elif already_processed_keys and rk in already_processed_keys:
            continue
        candidates.append(row)

    skipped = [{"r2_key": key, "reason": denied[key]} for key in sorted(denied)]
    return candidates[:limit] if limit > 0 else candidates, skipped
