"""Screen public PDF summaries and previously completed OCR keys before scheduling any work."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
import tempfile
from typing import Any

import numpy as np
import pandas as pd

from r2_silver_intake.cli._archive_pdf_ocr_checkpoint import safe_str_field
from r2_silver_intake.cli._pdf_ocr_checkpoint import (
    ResumeKey,
    make_resume_key,
)
from r2_silver_intake.cli._pdf_ocr_checkpoint import doc_checkpoint_event as _doc_checkpoint_event
from r2_silver_intake.cli._ring0_clearance import catalog_by_key, public_raw_denial
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    fold_security_text,
    is_non_bucket_url,
    source_id,
)
from r2_silver_intake.intake.adapters.pdf_integrity import (
    classify_pdf_error_reason,
    is_multipart_pdf_key,
    validate_pdf_file,
)
from r2_silver_intake.intake.adapters.pdf_ocr import get_pdf_page_count
from r2_silver_intake.intake.oracle import lookup_mirror_quarantine_or_remap
from r2_silver_intake.intake.path_safety import is_safe_file
from r2_silver_intake.intake.registry import SCHEMA_CATALOG_COLUMNS

SCHEMA_CATALOG_R2_KEY = "manifests/schema_catalog.parquet"
REQUIRED_SCHEMA_CATALOG_COLUMNS: tuple[str, ...] = tuple(
    c
    for c in ("r2_key", "license_class", "route", "quarantine_reason")
    if c in SCHEMA_CATALOG_COLUMNS
)
_PDF_REMAP_ROUTES = frozenset({"pdf_report", "pdf_reports"})
_HARD_REMAP_BLOCK_TOKENS = ("pii", "empty_or_corrupt", "probe_error")
PII_DENIALS = frozenset({"prior_pii_flagged", "ring1_enclave_permanent", "individual_pii_detected"})


def _parse_source_catalog_parquet(path: Path, *, label: str) -> dict[str, dict[str, Any]]:
    df = pd.read_parquet(path)
    missing_cols = sorted(set(REQUIRED_SCHEMA_CATALOG_COLUMNS) - set(df.columns))
    if missing_cols:
        raise ValueError(f"{label} missing required schema_catalog columns: {missing_cols}")
    lookup = catalog_by_key(df.to_dict("records"))
    if not lookup:
        raise ValueError(f"{label} is empty.")
    return lookup


def load_source_catalog(
    schema_catalog_path: Path | None = None,
    *,
    client: Any = None,
) -> dict[str, dict[str, Any]]:
    """Load validated, non-empty ``schema_catalog.parquet`` from disk or R2 fail-closed."""
    if schema_catalog_path is not None:
        path = Path(schema_catalog_path)
        if not is_safe_file(path):
            raise FileNotFoundError(f"schema_catalog not found: {path.name}")
        return _parse_source_catalog_parquet(path, label=f"schema_catalog {path.name}")
    if client is not None:
        with tempfile.TemporaryDirectory(prefix="pdf_ocr_schema_") as folder:
            cat_path = Path(folder) / "schema_catalog.parquet"
            client.download_to_file(SCHEMA_CATALOG_R2_KEY, cat_path)
            return _parse_source_catalog_parquet(cat_path, label=f"R2 {SCHEMA_CATALOG_R2_KEY}")
    raise ValueError(
        f"Public PDF OCR requires --schema-catalog or an R2 client to load {SCHEMA_CATALOG_R2_KEY}."
    )


def _is_pii_catalog_entry(
    key: str,
    source_catalog: Mapping[str, Mapping[str, Any]] | None,
) -> bool:
    """Return True when catalog metadata marks ``key`` (or any parent) PII-restricted."""
    if not source_catalog:
        return False
    try:
        parts = canonical_source_key(key).split("::")
    except InvalidSourceKey:
        return False
    checks = dict.fromkeys(parts)
    for depth in range(2, len(parts) + 1):
        checks["::".join(parts[:depth])] = None
    for src in checks:
        meta = source_catalog.get(fold_security_text(src))
        if not meta:
            continue
        if str(meta.get("route") or "").strip().lower().startswith("quarantine_pii"):
            return True
        pii_raw = str(meta.get("pii_columns_json") or "").strip()
        if pii_raw and pii_raw.lower() not in {"[]", "null", "none"}:
            return True
    return False


def _ocr_queue_catalog(
    source_catalog: Mapping[str, Mapping[str, Any]] | None,
) -> Mapping[str, Mapping[str, Any]] | None:
    """Clear exact ``quarantine_reason='ocr_required'`` strictly for OCR-queue screening.

    License restrictions, PII columns, ``quarantine_pii_*`` routes, path blocks, and any
    compound or non-``ocr_required`` quarantine reason remain fail-closed.
    """
    if not source_catalog:
        return source_catalog
    return {
        key: (
            {**entry, "quarantine_reason": ""}
            if str(entry.get("quarantine_reason") or "").strip().lower() == "ocr_required"
            else entry
        )
        for key, entry in source_catalog.items()
    }


def precheck_pdf_for_ocr(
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
        return classify_pdf_error_reason(exc), 0
    if pg_total > int(max_pages):
        return "pdf_exceeds_max_pages", int(pg_total)
    return "", int(pg_total)


def truncated_deferred_event(rk: str, sha: str, pg_total: int, max_pages: int) -> dict[str, Any]:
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


def public_ocr_denials(
    rows: Sequence[dict[str, Any]],
    *,
    prior_keys: Collection[str] = (),
    source_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    parts: Mapping[str, list[str]] | None = None,
) -> dict[str, str]:
    """Any denial wins across duplicate summaries, including rows outside this run's limit."""
    eff_catalog = _ocr_queue_catalog(source_catalog)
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
        elif reason := public_raw_denial(key, row, source_catalog=eff_catalog):
            denied[key] = (
                "ring1_enclave_permanent"
                if reason == "quarantine_unreviewed" and _is_pii_catalog_entry(key, eff_catalog)
                else reason
            )
        elif is_non_bucket_url(key):
            denied[key] = "quarantine_unreviewed"
    for key in unchecked:
        if reason := public_raw_denial(key, source_catalog=eff_catalog):
            denied[key] = (
                "ring1_enclave_permanent"
                if reason == "quarantine_unreviewed" and _is_pii_catalog_entry(key, eff_catalog)
                else reason
            )
        elif is_non_bucket_url(key):
            denied[key] = "quarantine_unreviewed"
    if parts:
        part_denials: dict[str, str] = {}
        for parent, members in parts.items():
            for part in members:
                if reason := public_raw_denial(part, source_catalog=eff_catalog):
                    try:
                        part_denials[source_id(parent)] = (
                            "ring1_enclave_permanent"
                            if reason == "quarantine_unreviewed"
                            and _is_pii_catalog_entry(part, eff_catalog)
                            else reason
                        )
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
    source_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    allow_empty_catalog: bool = False,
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
    if source_catalog is None:
        raise ValueError(
            "source_catalog is required for public OCR candidate selection "
            "(pass --schema-catalog or a loaded schema_catalog.parquet mapping)."
        )
    if not source_catalog and not allow_empty_catalog:
        raise ValueError(
            "source_catalog must be non-empty for public OCR candidate selection "
            "(pass a populated schema_catalog.parquet or allow_empty_catalog=True in tests)."
        )
    required = {"source_r2_key", "source_sha256", "needs_ocr", "pii_flagged"}
    missing = sorted(required - set(summary_df.columns))
    if missing:
        raise ValueError(f"pdf_document_summary missing required columns: {missing}")

    rows = summary_df.to_dict(orient="records")
    denied = public_ocr_denials(rows, prior_keys=prior_keys, source_catalog=source_catalog)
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
