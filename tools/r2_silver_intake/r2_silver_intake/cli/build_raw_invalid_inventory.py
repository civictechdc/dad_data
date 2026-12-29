#!/usr/bin/env python3
"""Compile byte-verified raw invalid/corrupt/mislabeled archive inventory across Waves 2-4E.

Produces three leak-checked outputs from ``schema_catalog.parquet``, staged Silver/Private
outputs (receipts, GeoJSON coordinate flags, PDF summaries), ``votedatabase_mirror_audit.json``,
and Wave 2-4E catalog JSONs:
1. A deterministic machine-readable JSON ledger (``raw_invalid_data_audit.v1.json``).
2. An enriched copy of ``schema_catalog.parquet`` with ``data_validity_status`` and
   ``invalid_data_reason`` columns written atomically.
3. An optional human-readable Markdown summary report (``--out-md``).
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Literal

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    FORBIDDEN_TEXT_RE,
    assert_no_private_leaks,
    iter_unique_preserve_order,
)
from r2_silver_intake.cli.audit_silver_outputs import check_schema_catalog_no_leaks
from r2_silver_intake.intake.oracle import KNOWN_MANUAL_REVIEW_GATES, KNOWN_MISLABELED_MIRROR_KEYS
from r2_silver_intake.intake.path_safety import run_checked_cli, safe_files
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE

SCHEMA_VERSION = "raw_invalid_data_audit.v1"

ValidityStatus = Literal[
    "valid",
    "invalid_mislabeled",
    "invalid_encrypted_archive",
    "invalid_corrupt_or_truncated",
    "invalid_html_error_page",
    "invalid_empty_payload",
    "invalid_geometry_or_crs",
    "recoverable_format_quirk",
    "unverified_rind_or_deferred",
]

VALIDITY_STATUSES: tuple[ValidityStatus, ...] = (
    "valid",
    "invalid_mislabeled",
    "invalid_encrypted_archive",
    "invalid_corrupt_or_truncated",
    "invalid_html_error_page",
    "invalid_empty_payload",
    "invalid_geometry_or_crs",
    "recoverable_format_quirk",
    "unverified_rind_or_deferred",
)

INVALID_STATUSES: frozenset[str] = frozenset(
    {
        "invalid_mislabeled",
        "invalid_encrypted_archive",
        "invalid_corrupt_or_truncated",
        "invalid_html_error_page",
        "invalid_empty_payload",
        "invalid_geometry_or_crs",
    }
)

_STATUS_PRIORITY: dict[str, int] = {
    "invalid_mislabeled": 100,
    "invalid_encrypted_archive": 90,
    "invalid_html_error_page": 80,
    "invalid_corrupt_or_truncated": 75,
    "invalid_empty_payload": 70,
    "invalid_geometry_or_crs": 65,
    "recoverable_format_quirk": 50,
    "unverified_rind_or_deferred": 20,
    "valid": 10,
}

_CHUNK_PART_RE = re.compile(r"\.part\d+$", re.IGNORECASE)
_CHUNK_SIDECAR_RE = re.compile(r"\.(?:parts|manifest)\.json$", re.IGNORECASE)
_CHUNK_ANY_SUFFIX_RE = re.compile(r"\.(?:part\d+|(?:parts|manifest)\.json)$", re.IGNORECASE)
_NC_PROVISIONAL_DATE_RE = re.compile(r"(?:^|/)provisional_\d{8}\.txt(?:\.gz)?$", re.IGNORECASE)
_EMPTY_GEOJSON_FEATURES_RE = re.compile(r'"features"\s*:\s*\[\s*\]')
_WHITESPACE_RE = re.compile(r"\s+")

_ENCRYPTED_MARKERS = (
    "password required",
    "is encrypted",
    "encrypted_archive",
    "password_protected",
)

_HTML_ERROR_MARKERS = (
    "non_tabular_prose_or_html",
    "html_error_page",
    "html_portal_page",
)

_EMPTY_PAYLOAD_MARKERS = (
    "empty_csv",
    "empty_geojson",
    "empty_parsed_enr",
    "empty_cvr",
    "empty_table",
    "empty_tar_cvr",
    "empty_rcv",
    "empty_gis",
    "empty_json_zip",
    "empty_payload",
    "zero_byte",
)

_CORRUPT_MARKERS = (
    "pdftotext",
    "pdfinfo",
    "pdftoppm_err",
    "syntax error",
    "invalid xref",
    "couldn't find trailer",
    "may not be a pdf",
    "missing 'endstream'",
    "pdf_err",
    "badzipfile",
    "pk00",
    "binary_container_not_text",
    "unreadable_json",
    "jsondecodeerror",
    "empty_or_corrupt",
    "corrupt",
    "eoferror",
    "badgzipfile",
    "lzmaerror",
    "truncated",
    "binary_null_bytes_in_text",
    "not a zip file",
    "parse_err",
)

_DEFERRED_MARKERS = (
    "control_metadata_json",
    "sidecar_metadata",
    "control_or_cache_prefix",
    "already_rescued_in_public_silver",
    "rind_",
    "excluded_rind",
    "excluded_synthetic_ppmf",
    PRIVATE_RESTRICTED_LICENSE,
    "pii_col_gate",
    "pii_columns_in_gis_layer",
    "pii_entity_grain_gate",
    "pii_review_required",
    "pdf_pii_marker_blocked",
    "pdf_ocr_pii_marker_blocked",
    "pdf_pii_or_empty",
    "still_quarantined_pii",
    "blocked_path",
    "ocr_required",
    "exceeds_max_file_mib",
    "other_unparsed_zip",
    "skipped_members",
    "tar_pdf_deferred",
)


@dataclass
class GeoJsonIssue:
    """Aggregated invalid coordinate/CRS counts for one raw GIS/GeoJSON object."""

    r2_key: str
    invalid_features: int = 0
    total_features: int = 0
    silver_parquets: list[str] = field(default_factory=list)
    silver_tiers: list[str] = field(default_factory=list)

    def add(self, invalid: int, total: int, parquet_name: str, tier: str) -> None:
        self.invalid_features += int(invalid)
        self.total_features += int(total)
        if parquet_name and parquet_name not in self.silver_parquets:
            self.silver_parquets.append(parquet_name)
        if tier and tier not in self.silver_tiers:
            self.silver_tiers.append(tier)

    @property
    def invalid_ratio(self) -> float:
        if self.total_features <= 0:
            return 0.0
        return round(self.invalid_features / self.total_features, 6)

    def reason_string(self) -> str:
        pct = 100.0 * self.invalid_features / max(self.total_features, 1)
        pq_label = ", ".join(sorted(self.silver_parquets)[:3])
        return sanitize_reason(
            f"geojson_invalid_coords: {self.invalid_features}/{self.total_features} "
            f"features invalid ({pct:.1f}%) in {pq_label}"
        )


@dataclass
class SilverScanResult:
    """Evidence gathered from scanning Silver and Private-Enclave output directories."""

    verified_public_keys: set[str] = field(default_factory=set)
    verified_private_keys: set[str] = field(default_factory=set)
    geojson_issues: dict[str, GeoJsonIssue] = field(default_factory=dict)
    pdf_needs_ocr_keys: set[str] = field(default_factory=set)
    pdf_ocr_resolved_keys: set[str] = field(default_factory=set)
    public_receipts_scanned: int = 0
    private_receipts_scanned: int = 0
    geojson_parquets_scanned: int = 0
    pdf_summary_rows_scanned: int = 0

    @property
    def all_verified_keys(self) -> set[str]:
        return self.verified_public_keys | self.verified_private_keys


@dataclass(frozen=True)
class WaveKeyObservation:
    """Single wave-catalog observation for a raw R2 key (or chunked base key)."""

    status: ValidityStatus
    reason: str
    source: str
    raw_status: str = ""
    raw_reason: str = ""


@dataclass
class WaveCatalogEvidence:
    """Structured evidence extracted from all provided Wave 2-4E JSON catalogs."""

    catalogs_loaded: list[str] = field(default_factory=list)
    verified_keys: set[str] = field(default_factory=set)
    verified_chunked_bases: set[str] = field(default_factory=set)
    observations_by_key: dict[str, list[WaveKeyObservation]] = field(
        default_factory=lambda: defaultdict(list)
    )
    chunked_observations_by_base: dict[str, list[WaveKeyObservation]] = field(
        default_factory=lambda: defaultdict(list)
    )
    skipped_summaries: list[dict[str, Any]] = field(default_factory=list)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt_bytes(num_bytes: int) -> str:
    val = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(val) < 1024.0 or unit == "TiB":
            return f"{val:.2f} {unit}" if unit != "B" else f"{int(val):,} B"
        val /= 1024.0
    return f"{num_bytes:,} B"


def sanitize_reason(text: str, max_len: int = 240) -> str:
    """Collapse whitespace, strip private path tokens if any, and truncate cleanly."""
    cleaned = _WHITESPACE_RE.sub(" ", str(text or "")).strip()
    if not cleaned:
        return ""
    cleaned = FORBIDDEN_TEXT_RE.sub("<redacted>", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def is_chunk_part_key(r2_key: str) -> bool:
    """Return True when ``r2_key`` is a multi-part archive data chunk (``.partNNN``)."""
    return bool(_CHUNK_PART_RE.search(r2_key))


def is_chunk_sidecar_key(r2_key: str) -> bool:
    """Return True when ``r2_key`` is a chunked-archive manifest/parts JSON sidecar."""
    return bool(_CHUNK_SIDECAR_RE.search(r2_key))


def strip_chunk_part_suffix(r2_key: str) -> str:
    """Return the logical archive base key by stripping ``.partNNN`` or sidecar suffixes."""
    return _CHUNK_ANY_SUFFIX_RE.sub("", r2_key)


def is_nc_provisional_utf16_key(r2_key: str) -> bool:
    """Return True for valid NC ENRS UTF-16LE (BOM-less) ``provisional_*.txt(.gz)`` files."""
    low = r2_key.lower()
    if _NC_PROVISIONAL_DATE_RE.search(low):
        return True
    name = low.rsplit("/", 1)[-1]
    if name.startswith("provisional_") and name.endswith((".txt", ".txt.gz")):
        if any(tok in low for tok in ("tier1_nc", "race_nc", "/nc_", "_nc/", "nc_provisional")):
            return True
    return False


def is_rind_pointer_key(r2_key: str) -> tuple[bool, str]:
    """Identify heavy pointer-only RIND objects intentionally excluded from Silver parsing."""
    low = r2_key.lower()
    if "tarrant_2024g_ballots" in low:
        return (
            True,
            "rind_tarrant_ballot_images: pointer-only multi-part ballot image archive",
        )
    if "openstates_pgdump" in low:
        return (True, "rind_openstates_pgdump: pointer-only PostgreSQL database dump")
    if "ppmf20_" in low and "_per" in low:
        return (
            True,
            "rind_census_das_ppmf: pointer-only Census DAS PPMF synthetic person file",
        )
    return (False, "")


def classify_error_reason(
    r2_key: str,
    reason: str,
    *,
    route: str = "",
    detected_format: str = "",
) -> tuple[ValidityStatus, str]:
    """Map an observed raw error/skip reason + key to a canonical validity status and reason."""
    clean = sanitize_reason(reason)
    low = clean.lower()

    # 1. Mislabeled upstream state/cycle/county files (incl. summary-only CVR ZIPs)
    if any(
        tok in low
        for tok in (
            "mislabeled",
            "mislabel",
            "wrong_state",
            "wrong_cycle",
            "non_cvr_summary_zip",
            "non_cvr_summary_or_log",
            "non_cvr_summary_banner_sheet",
        )
    ):
        return "invalid_mislabeled", clean or "mislabeled_raw_file"

    # 2. Password-protected / encrypted archives
    if any(tok in low for tok in _ENCRYPTED_MARKERS):
        return "invalid_encrypted_archive", clean or "encrypted_archive_password_required"

    # 3. Known valid-file parser quirks (must precede generic corruption checks!)
    if "binary_null_bytes_in_text" in low and is_nc_provisional_utf16_key(r2_key):
        return (
            "recoverable_format_quirk",
            "utf16le_without_bom: valid NC ENRS UTF-16LE text without BOM "
            "(tripped UTF-8 null-byte guard)",
        )
    if (
        "parallel scanner does not support null_padding" in low
        or "duckdb_parallel_null_padding" in low
    ):
        return (
            "recoverable_format_quirk",
            "duckdb_parallel_null_padding_quirk: valid CSV requires single-threaded "
            "DuckDB null_padding scan",
        )
    if "file is not latin-1 encoded" in low or "is not utf-8 encoded" in low:
        return (
            "recoverable_format_quirk",
            f"duckdb_encoding_sniffer_quirk: {clean}",
        )
    if "tar_cvr_deferred" in low:
        return (
            "recoverable_format_quirk",
            "tar_cvr_deferred: valid tar-wrapped CVR bundle deferred from CSV/ZIP CVR parser",
        )
    if "unsupported_enr_hint" in low:
        return (
            "recoverable_format_quirk",
            f"unsupported_enr_hint: {clean}",
        )

    # 4. HTML error/portal pages captured instead of tabular/data exports
    if any(tok in low for tok in _HTML_ERROR_MARKERS):
        return (
            "invalid_html_error_page",
            f"html_error_or_portal_page: {clean}",
        )

    # 5. Empty payloads (0 rows / 0 features / 0 bytes)
    if any(tok in low for tok in _EMPTY_PAYLOAD_MARKERS):
        return "invalid_empty_payload", clean or "empty_payload"

    # 5b. Explicit PII-gate or deferred-policy markers (e.g. parse_err:pii_columns_in_gis_layer)
    # must precede generic corruption/parse_err matching so valid gated files stay deferred.
    if any(tok in low for tok in _DEFERRED_MARKERS):
        return "unverified_rind_or_deferred", clean or "deferred_or_control_plane"

    # 6. Corrupt or truncated raw files (PDFs, ZIPs, JSONs, GZIP/LZMA, binary nulls)
    if any(tok in low for tok in _CORRUPT_MARKERS):
        return "invalid_corrupt_or_truncated", clean or "corrupt_or_truncated_payload"

    # 8. Generic exception fallback
    if any(
        tok in low
        for tok in (
            "runtimeerror",
            "valueerror",
            "oserror",
            "ioerror",
            "unicodedecodeerror",
            "duckdb_csv_err",
        )
    ):
        return "invalid_corrupt_or_truncated", clean or "unclassified_parse_error"

    if route == "skip_control_plane":
        return "unverified_rind_or_deferred", clean or "skip_control_plane"
    return (
        "unverified_rind_or_deferred",
        clean or f"deferred_unverified: route={route} format={detected_format}",
    )


def _best_observation(observations: Sequence[WaveKeyObservation]) -> WaveKeyObservation | None:
    if not observations:
        return None
    # Ignore Wave 4B private-license exclusion if any more specific observation exists.
    filtered = [
        obs for obs in observations if PRIVATE_RESTRICTED_LICENSE not in obs.raw_reason.lower()
    ]
    pool = filtered if filtered else list(observations)
    return max(pool, key=lambda o: (_STATUS_PRIORITY.get(o.status, 0), len(o.reason)))


def load_audit_evidence(
    audit_json_path: Path | None,
) -> dict[str, tuple[ValidityStatus, str, str]]:
    """Extract mislabel / corruption verdicts from ``votedatabase_mirror_audit.json``."""
    out: dict[str, tuple[ValidityStatus, str, str]] = {}
    if audit_json_path is None or not audit_json_path.is_file():
        return out
    payload = json.loads(audit_json_path.read_text(encoding="utf-8"))
    source_name = audit_json_path.name

    candidate_lists: list[Any] = []
    if isinstance(payload, dict):
        for field_name in (
            "adjudicated_critical_findings",
            "flagged_findings",
            "all_files",
            "verdicts",
        ):
            val = payload.get(field_name)
            if isinstance(val, list):
                candidate_lists.append(val)
    elif isinstance(payload, list):
        candidate_lists.append(payload)

    for entries in candidate_lists:
        for item in entries:
            if not isinstance(item, dict):
                continue
            rk = str(item.get("r2_key") or "").strip()
            if not rk:
                continue
            verdict = str(item.get("adjudicated_verdict") or item.get("verdict") or "").strip()
            v_up = verdict.upper()
            raw_reason = str(
                item.get("adjudicated_reason")
                or item.get("verdict_reason")
                or ("; ".join(str(x) for x in item.get("reasons") or ()))
                or verdict
            )
            detail = sanitize_reason(f"{verdict}: {raw_reason}" if verdict else raw_reason)
            if "MISLABEL" in v_up:
                out[rk] = ("invalid_mislabeled", detail, source_name)
            elif "EMPTY_OR_CORRUPT" in v_up or "CORRUPT" in v_up:
                out.setdefault(rk, ("invalid_corrupt_or_truncated", detail, source_name))
    return out


def _extract_keys_from_receipt(receipt: dict[str, Any]) -> set[str]:
    """Extract base raw R2 keys credited by a Silver ``.sha256.json`` receipt."""
    keys: set[str] = set()
    raw_sha = receipt.get("raw_sha256")
    if isinstance(raw_sha, dict):
        for k in raw_sha.keys():
            s = str(k).split("::", 1)[0].strip()
            if s and not s.startswith("manifests/"):
                keys.add(s)
    elif isinstance(raw_sha, list):
        for item in raw_sha:
            if isinstance(item, dict):
                s = str(item.get("r2_key") or item.get("name") or "").split("::", 1)[0].strip()
                if s and not s.startswith("manifests/"):
                    keys.add(s)

    for url in receipt.get("source_urls") or ():
        if isinstance(url, str) and url.startswith("r2://"):
            rest = url[5:]
            parts = rest.split("/", 1)
            if len(parts) == 2:
                s = parts[1].split("::", 1)[0].strip()
                if s and not s.startswith("manifests/"):
                    keys.add(s)
    return keys


def _scan_one_silver_root(
    root: Path | None,
    *,
    tier: str,
    result: SilverScanResult,
) -> None:
    if root is None:
        return
    files = safe_files(root, missing_ok=True)
    target_set = result.verified_public_keys if tier == "public" else result.verified_private_keys

    for rec_path in (p for p in files if p.name.endswith(".sha256.json")):
        try:
            receipt = json.loads(rec_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(receipt, dict):
            continue
        if tier == "public":
            result.public_receipts_scanned += 1
        else:
            result.private_receipts_scanned += 1
        target_set.update(_extract_keys_from_receipt(receipt))

    for pq_path in (p for p in files if p.name.endswith(".parquet")):
        rel_parts = pq_path.relative_to(root).parts
        if "geojson" in rel_parts:
            try:
                pf = pq.ParquetFile(pq_path)
            except Exception:
                continue
            col_names = set(pf.schema_arrow.names)
            if "source_r2_key" not in col_names:
                continue
            result.geojson_parquets_scanned += 1
            read_cols = ["source_r2_key"]
            has_valid_col = "coords_valid" in col_names
            if has_valid_col:
                read_cols.append("coords_valid")
            tot_by_key: Counter[str] = Counter()
            inv_by_key: Counter[str] = Counter()
            for batch in pf.iter_batches(columns=read_cols, batch_size=262_144):
                bdf = batch.to_pandas()
                if bdf.empty:
                    continue
                keys_ser = (
                    bdf["source_r2_key"]
                    .dropna()
                    .astype(str)
                    .map(lambda s: s.split("::", 1)[0].strip())
                )
                for k, cnt in keys_ser.value_counts().items():
                    if k:
                        tot_by_key[str(k)] += int(cnt)
                        target_set.add(str(k))
                if has_valid_col:
                    invalid_mask = ~bdf["coords_valid"].fillna(False).astype(bool)
                    bad_keys = (
                        bdf.loc[invalid_mask, "source_r2_key"]
                        .dropna()
                        .astype(str)
                        .map(lambda s: s.split("::", 1)[0].strip())
                    )
                    for k, cnt in bad_keys.value_counts().items():
                        if k:
                            inv_by_key[str(k)] += int(cnt)
            for k, inv_cnt in inv_by_key.items():
                if inv_cnt > 0:
                    issue = result.geojson_issues.setdefault(k, GeoJsonIssue(r2_key=k))
                    issue.add(inv_cnt, tot_by_key[k], pq_path.name, tier)

        # Scan PDF summary Parquets for verified PDFs and OCR queue state
        elif "pdf_reports" in rel_parts and pq_path.name.endswith("summary.parquet"):
            try:
                pf = pq.ParquetFile(pq_path)
            except Exception:
                continue
            col_names = set(pf.schema_arrow.names)
            if "source_r2_key" not in col_names:
                continue
            read_cols = ["source_r2_key"]
            if "needs_ocr" in col_names:
                read_cols.append("needs_ocr")
            pdf_df = pd.read_parquet(pq_path, columns=read_cols)
            result.pdf_summary_rows_scanned += len(pdf_df)
            is_ocr_summary = "ocr_summary" in pq_path.name
            for row in pdf_df.itertuples(index=False):
                rk = str(getattr(row, "source_r2_key", "") or "").split("::", 1)[0].strip()
                if not rk:
                    continue
                target_set.add(rk)
                if "needs_ocr" in col_names:
                    needs = bool(getattr(row, "needs_ocr", False))
                    if is_ocr_summary and not needs:
                        result.pdf_ocr_resolved_keys.add(rk)
                    elif needs:
                        result.pdf_needs_ocr_keys.add(rk)


def scan_silver_outputs(
    silver_root: Path | None,
    silver_private_root: Path | None = None,
) -> SilverScanResult:
    """Scan public and optional private-enclave Silver directories for receipts and checks."""
    result = SilverScanResult()
    _scan_one_silver_root(silver_root, tier="public", result=result)
    _scan_one_silver_root(silver_private_root, tier="private", result=result)
    return result


def _record_wave_obs(
    evidence: WaveCatalogEvidence,
    *,
    key: str,
    raw_reason: str,
    source: str,
    raw_status: str = "",
    is_chunked_base: bool = False,
) -> None:
    rk = str(key or "").strip()
    if not rk:
        return
    status, clean_reason = classify_error_reason(rk, raw_reason)
    obs = WaveKeyObservation(
        status=status,
        reason=clean_reason,
        source=source,
        raw_status=raw_status,
        raw_reason=sanitize_reason(raw_reason),
    )
    target = (
        evidence.chunked_observations_by_base[rk]
        if is_chunked_base
        else evidence.observations_by_key[rk]
    )
    dedup_key = (obs.status, obs.reason, obs.source, obs.raw_reason)
    if any((o.status, o.reason, o.source, o.raw_reason) == dedup_key for o in target):
        return
    target.append(obs)


def _ingest_wave_catalog_doc(
    doc: dict[str, Any],
    source_name: str,
    evidence: WaveCatalogEvidence,
) -> None:
    schema_ver = str(doc.get("schema_version") or "unknown")

    # Top-level skipped_reasons summary (Wave 4A, Wave 4D, etc.)
    if isinstance(doc.get("skipped_reasons"), dict) and doc["skipped_reasons"]:
        evidence.skipped_summaries.append(
            {
                "catalog": source_name,
                "schema_version": schema_ver,
                "scope": "top_level",
                "skipped_reasons": {
                    str(k): int(v) for k, v in sorted(doc["skipped_reasons"].items())
                },
            }
        )

    # Top-level skipped_sample / skipped_files / skipped lists (Wave 4A, generic)
    for list_field in ("skipped_sample", "skipped_files", "skipped", "errors", "failed_files"):
        entries = doc.get(list_field)
        if isinstance(entries, list):
            for item in entries:
                if isinstance(item, dict) and item.get("r2_key"):
                    _record_wave_obs(
                        evidence,
                        key=str(item["r2_key"]),
                        raw_reason=str(
                            item.get("reason") or item.get("error") or item.get("status") or ""
                        ),
                        source=source_name,
                        raw_status=str(item.get("status") or list_field),
                    )

    # Top-level pii_blocked_keys (Wave 4D) & still_quarantined_pii (Wave 4C)
    for k in doc.get("pii_blocked_keys") or ():
        if isinstance(k, str) and k.strip():
            _record_wave_obs(
                evidence,
                key=k,
                raw_reason="pdf_ocr_pii_marker_blocked",
                source=source_name,
                raw_status="pii_blocked",
            )
    for item in doc.get("still_quarantined_pii") or ():
        if isinstance(item, dict) and item.get("r2_key"):
            _record_wave_obs(
                evidence,
                key=str(item["r2_key"]),
                raw_reason=f"still_quarantined_pii:{item.get('reason') or 'pii_restricted'}",
                source=source_name,
                raw_status="still_quarantined_pii",
            )

    # Families map (Wave 2, Wave 3, Wave 3 CVR rebuilt, UTF-16 rebuilds, Wave 4A)
    families = doc.get("families")
    if isinstance(families, dict):
        for fam_name, fam_val in sorted(families.items()):
            if not isinstance(fam_val, dict):
                continue
            sr_map = fam_val.get("skipped_reasons")
            if isinstance(sr_map, dict) and sr_map:
                evidence.skipped_summaries.append(
                    {
                        "catalog": source_name,
                        "schema_version": schema_ver,
                        "scope": f"families.{fam_name}",
                        "skipped_reasons": {str(k): int(v) for k, v in sorted(sr_map.items())},
                    }
                )
            for k in fam_val.get("pii_quarantined_runtime_sample") or ():
                if isinstance(k, str) and k.strip():
                    _record_wave_obs(
                        evidence,
                        key=k,
                        raw_reason="pii_col_gate:runtime_quarantined",
                        source=source_name,
                        raw_status="pii_quarantined",
                    )
            for list_field in ("skipped_sample", "skipped_files", "skipped", "errors"):
                entries = fam_val.get(list_field)
                if isinstance(entries, list):
                    for item in entries:
                        if isinstance(item, dict) and item.get("r2_key"):
                            _record_wave_obs(
                                evidence,
                                key=str(item["r2_key"]),
                                raw_reason=str(
                                    item.get("reason")
                                    or item.get("error")
                                    or item.get("status")
                                    or ""
                                ),
                                source=source_name,
                                raw_status=str(item.get("status") or list_field),
                            )

    # Phases map (Wave 4C)
    phases = doc.get("phases")
    if isinstance(phases, dict):
        for phase_name, phase_val in sorted(phases.items()):
            if not isinstance(phase_val, dict):
                continue
            sr_map = phase_val.get("skipped_reasons")
            if isinstance(sr_map, dict) and sr_map:
                evidence.skipped_summaries.append(
                    {
                        "catalog": source_name,
                        "schema_version": schema_ver,
                        "scope": f"phases.{phase_name}",
                        "skipped_reasons": {str(k): int(v) for k, v in sorted(sr_map.items())},
                    }
                )
            for item in phase_val.get("pii_blocked") or ():
                if isinstance(item, str) and item.strip():
                    _record_wave_obs(
                        evidence,
                        key=item,
                        raw_reason="pii_col_gate:wave4c_blocked",
                        source=source_name,
                        raw_status="pii_blocked",
                    )
                elif isinstance(item, dict) and item.get("r2_key"):
                    _record_wave_obs(
                        evidence,
                        key=str(item["r2_key"]),
                        raw_reason=f"pii_col_gate:{item.get('reason') or 'wave4c_blocked'}",
                        source=source_name,
                        raw_status="pii_blocked",
                    )
            for item in phase_val.get("still_quarantined_pii") or ():
                if isinstance(item, dict) and item.get("r2_key"):
                    _record_wave_obs(
                        evidence,
                        key=str(item["r2_key"]),
                        raw_reason=(
                            f"still_quarantined_pii:{item.get('reason') or 'pii_restricted'}"
                        ),
                        source=source_name,
                        raw_status="still_quarantined_pii",
                    )

    # Chunked archives (Wave 4B ``archives`` and Wave 4E ``chunked_archives``)
    for arch_field in ("archives", "chunked_archives"):
        arch_list = doc.get(arch_field)
        if not isinstance(arch_list, list):
            continue
        for item in arch_list:
            if not isinstance(item, dict):
                continue
            base_key = str(item.get("base_key") or item.get("r2_key") or "").strip()
            if not base_key:
                continue
            st = str(item.get("status") or "").strip().lower()
            if st.startswith(("processed", "resumed")) or st == "ok":
                evidence.verified_chunked_bases.add(base_key)
                evidence.verified_keys.add(base_key)
            else:
                reason = str(
                    item.get("error") or item.get("reason") or item.get("skip_reason") or ""
                ).strip()
                if not reason:
                    sm = item.get("skipped_members")
                    if isinstance(sm, int) and sm > 0:
                        reason = f"skipped_members: {sm} member(s) skipped without Silver output"
                    elif isinstance(sm, list) and sm:
                        first = sm[0]
                        reason = (
                            str(first.get("reason") if isinstance(first, dict) else first)
                            or f"skipped_members: {len(sm)} member(s) skipped"
                        )
                    else:
                        reason = st or "chunked_archive_skipped"
                _record_wave_obs(
                    evidence,
                    key=base_key,
                    raw_reason=reason,
                    source=source_name,
                    raw_status=st,
                    is_chunked_base=True,
                )

    # Single files (Wave 4E ``single_files``)
    single_files = doc.get("single_files")
    if isinstance(single_files, list):
        for item in single_files:
            if not isinstance(item, dict):
                continue
            rk = str(item.get("r2_key") or "").strip()
            if not rk:
                continue
            st = str(item.get("status") or "").strip().lower()
            if st.startswith(("processed", "resumed")) or st == "ok":
                evidence.verified_keys.add(rk)
            else:
                reason = str(
                    item.get("error") or item.get("reason") or item.get("skip_reason") or st
                ).strip()
                _record_wave_obs(
                    evidence,
                    key=rk,
                    raw_reason=reason,
                    source=source_name,
                    raw_status=st,
                )

    # Excluded lists (Wave 4B / Wave 4E)
    excluded = doc.get("excluded")
    if isinstance(excluded, list):
        for item in excluded:
            if not isinstance(item, dict):
                continue
            reason = str(item.get("reason") or "excluded").strip()
            if item.get("base_key"):
                _record_wave_obs(
                    evidence,
                    key=str(item["base_key"]),
                    raw_reason=reason,
                    source=source_name,
                    raw_status="excluded",
                    is_chunked_base=True,
                )
            elif item.get("r2_key"):
                _record_wave_obs(
                    evidence,
                    key=str(item["r2_key"]),
                    raw_reason=reason,
                    source=source_name,
                    raw_status="excluded",
                )


def load_wave_catalogs(wave_catalog_paths: Sequence[Path]) -> WaveCatalogEvidence:
    """Load and parse all Wave 2-4E JSON catalogs into unified per-key evidence."""
    evidence = WaveCatalogEvidence()
    for path in sorted(wave_catalog_paths, key=lambda p: p.name):
        if not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            continue
        evidence.catalogs_loaded.append(path.name)
        _ingest_wave_catalog_doc(doc, path.name, evidence)
    return evidence


def classify_catalog_row(
    row: dict[str, Any],
    *,
    audit_evidence: dict[str, tuple[ValidityStatus, str, str]],
    silver_scan: SilverScanResult,
    wave_evidence: WaveCatalogEvidence,
) -> tuple[ValidityStatus, str, list[str], GeoJsonIssue | None]:
    """Classify one ``schema_catalog.parquet`` row deterministically."""
    rk = str(row.get("r2_key") or "").strip()
    route = str(row.get("route") or "").strip()
    fmt = str(row.get("detected_format") or "").strip()
    q_reason = str(row.get("quarantine_reason") or "").strip()
    preview = str(row.get("sample_preview") or "")
    stored_bytes = int(row.get("stored_bytes") or 0)
    base_key = strip_chunk_part_suffix(rk)
    is_part = is_chunk_part_key(rk)
    is_sidecar = is_chunk_sidecar_key(rk)

    # 1. Mislabel oracle & mirror audit always win (even if file is parseable CSV/PDF)
    if rk in KNOWN_MISLABELED_MIRROR_KEYS:
        verdict, _action, note = KNOWN_MISLABELED_MIRROR_KEYS[rk]
        return (
            "invalid_mislabeled",
            sanitize_reason(f"{verdict}: {note}"),
            ["r2_silver_intake.intake.oracle.KNOWN_MISLABELED_MIRROR_KEYS"],
            None,
        )
    if rk in audit_evidence and audit_evidence[rk][0] == "invalid_mislabeled":
        st, reason, src = audit_evidence[rk]
        return st, reason, [src], None
    if "MISLABEL" in q_reason.upper():
        return (
            "invalid_mislabeled",
            sanitize_reason(f"schema_catalog_quarantine: {q_reason}"),
            ["schema_catalog.quarantine_reason"],
            None,
        )
    direct_obs = list(wave_evidence.observations_by_key.get(rk, ()))
    chunk_obs = (
        list(wave_evidence.chunked_observations_by_base.get(base_key, ())) if is_part else []
    )
    all_obs = direct_obs + chunk_obs
    for obs in all_obs:
        if obs.status == "invalid_mislabeled":
            return obs.status, obs.reason, [obs.source], None

    # 2. Control plane & chunk sidecar metadata (.parts.json / .manifest.json)
    if route == "skip_control_plane":
        return (
            "unverified_rind_or_deferred",
            "skip_control_plane: archive manifest or control-plane file",
            ["schema_catalog.route"],
            None,
        )
    if is_sidecar:
        return (
            "unverified_rind_or_deferred",
            "chunk_sidecar_metadata: multi-part archive descriptor",
            ["schema_catalog.chunk_sidecar"],
            None,
        )

    # 3. GeoJSON invalid geometry / CRS (takes precedence over generic "valid")
    geo_issue = silver_scan.geojson_issues.get(rk)
    if geo_issue is None and is_part:
        geo_issue = silver_scan.geojson_issues.get(base_key)
    if geo_issue is not None:
        sources = sorted(geo_issue.silver_parquets)
        return "invalid_geometry_or_crs", geo_issue.reason_string(), sources, geo_issue

    # 4. Verified in Silver / Private Enclave or skip_already_parquet
    verified_all = silver_scan.all_verified_keys | wave_evidence.verified_keys
    if route == "skip_already_parquet":
        return "valid", "", ["schema_catalog.skip_already_parquet"], None
    if rk in verified_all:
        return "valid", "", ["silver_verified"], None
    if is_part and (base_key in verified_all or base_key in wave_evidence.verified_chunked_bases):
        return "valid", "", ["silver_verified_chunked_archive"], None

    # 5. Explicit per-key / chunked-archive wave or audit error/skip evidence
    if rk in audit_evidence:
        st, reason, src = audit_evidence[rk]
        return st, reason, [src], None
    best_obs = _best_observation(all_obs)
    if best_obs is not None:
        sources = iter_unique_preserve_order(obs.source for obs in all_obs if obs.source)
        return best_obs.status, best_obs.reason, sources, None

    # 6. Byte-verified raw catalog signatures for uncovered rows
    if preview.startswith("PK00"):
        return (
            "invalid_corrupt_or_truncated",
            "pk00_spanned_zip_header: non-standard PK00 spanned ZIP container",
            ["schema_catalog.sample_preview"],
            None,
        )
    if route == "geojson" and _EMPTY_GEOJSON_FEATURES_RE.search(preview):
        return (
            "invalid_empty_payload",
            "empty_geojson: FeatureCollection contains zero features",
            ["schema_catalog.sample_preview"],
            None,
        )
    if stored_bytes == 0:
        return (
            "invalid_empty_payload",
            "zero_byte_raw_file: raw object has 0 stored bytes",
            ["schema_catalog.stored_bytes"],
            None,
        )
    if route == "cvr_canonical" and fmt in ("tar.gz", "tar"):
        return (
            "recoverable_format_quirk",
            "tar_cvr_deferred: valid tar-wrapped CVR bundle deferred from CSV/ZIP CVR parser",
            ["schema_catalog.route"],
            None,
        )

    # 7. Known manual review gates & heavy RIND pointer-only objects
    if rk in KNOWN_MANUAL_REVIEW_GATES:
        verdict, _action, note = KNOWN_MANUAL_REVIEW_GATES[rk]
        return (
            "unverified_rind_or_deferred",
            sanitize_reason(f"manual_review_gate:{verdict}: {note}"),
            ["r2_silver_intake.intake.oracle.KNOWN_MANUAL_REVIEW_GATES"],
            None,
        )
    is_rind, rind_reason = is_rind_pointer_key(rk)
    if is_rind:
        return "unverified_rind_or_deferred", rind_reason, ["rind_pointer_pattern"], None
    if q_reason:
        return (
            "unverified_rind_or_deferred",
            sanitize_reason(f"quarantined:{q_reason}"),
            ["schema_catalog.quarantine_reason"],
            None,
        )
    if route == "unmapped":
        return (
            "unverified_rind_or_deferred",
            sanitize_reason(f"unmapped_format:{fmt or 'unknown'}"),
            ["schema_catalog.route"],
            None,
        )
    return (
        "unverified_rind_or_deferred",
        sanitize_reason(f"unverified_not_in_silver: route={route or 'unknown'} format={fmt}"),
        ["silver_cross_check"],
        None,
    )


def build_raw_invalid_inventory(
    *,
    schema_catalog_path: Path,
    silver_root: Path,
    silver_private_root: Path | None = None,
    audit_json_path: Path | None = None,
    wave_catalog_paths: Sequence[Path] = (),
    bucket: str = DEFAULT_RAW_BUCKET,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Build enriched schema_catalog DataFrame and leak-checked JSON audit ledger."""
    sc_df = pd.read_parquet(schema_catalog_path)
    audit_evidence = load_audit_evidence(audit_json_path)
    silver_scan = scan_silver_outputs(silver_root, silver_private_root)
    wave_evidence = load_wave_catalogs(wave_catalog_paths)

    statuses: list[str] = []
    reasons: list[str] = []
    invalid_records: list[dict[str, Any]] = []
    quirk_records: list[dict[str, Any]] = []

    counts_by_status: Counter[str] = Counter({s: 0 for s in VALIDITY_STATUSES})
    bytes_by_status: Counter[str] = Counter({s: 0 for s in VALIDITY_STATUSES})
    invalid_by_source_group: Counter[str] = Counter()
    deferred_by_reason: dict[str, dict[str, Any]] = {}
    rind_archives: dict[str, dict[str, Any]] = {}
    chunked_invalid_rollup: dict[tuple[str, str], dict[str, Any]] = {}

    records = sc_df.to_dict(orient="records")
    for row in records:
        rk = str(row.get("r2_key") or "")
        sha = str(row.get("sha256") or "")
        sg = str(row.get("source_group") or "")
        route = str(row.get("route") or "")
        fmt = str(row.get("detected_format") or "")
        stored_bytes = int(row.get("stored_bytes") or 0)

        status, reason, sources, geo_issue = classify_catalog_row(
            row,
            audit_evidence=audit_evidence,
            silver_scan=silver_scan,
            wave_evidence=wave_evidence,
        )
        if status == "valid":
            reason = ""

        statuses.append(status)
        reasons.append(reason)
        counts_by_status[status] += 1
        bytes_by_status[status] += stored_bytes

        if status in INVALID_STATUSES:
            invalid_by_source_group[sg or "unknown"] += 1
            rec: dict[str, Any] = {
                "r2_key": rk,
                "sha256": sha,
                "source_group": sg,
                "stored_bytes": stored_bytes,
                "route": route,
                "detected_format": fmt,
                "data_validity_status": status,
                "invalid_data_reason": reason,
                "evidence_sources": sources,
            }
            if geo_issue is not None:
                rec["geojson_invalid_features"] = geo_issue.invalid_features
                rec["geojson_total_features"] = geo_issue.total_features
                rec["geojson_invalid_ratio"] = geo_issue.invalid_ratio
            invalid_records.append(rec)

            if is_chunk_part_key(rk):
                bkey = strip_chunk_part_suffix(rk)
                agg = chunked_invalid_rollup.setdefault(
                    (bkey, status),
                    {
                        "base_key": bkey,
                        "data_validity_status": status,
                        "invalid_data_reason": reason,
                        "part_count": 0,
                        "total_stored_bytes": 0,
                    },
                )
                agg["part_count"] += 1
                agg["total_stored_bytes"] += stored_bytes

        elif status == "recoverable_format_quirk":
            quirk_records.append(
                {
                    "r2_key": rk,
                    "sha256": sha,
                    "source_group": sg,
                    "stored_bytes": stored_bytes,
                    "route": route,
                    "detected_format": fmt,
                    "data_validity_status": status,
                    "invalid_data_reason": reason,
                    "evidence_sources": sources,
                }
            )

        elif status == "unverified_rind_or_deferred":
            bucket_key = reason.split(":", 1)[0].strip() if ":" in reason else reason
            d_agg = deferred_by_reason.setdefault(
                bucket_key,
                {"reason_bucket": bucket_key, "count": 0, "stored_bytes": 0, "sample_keys": []},
            )
            d_agg["count"] += 1
            d_agg["stored_bytes"] += stored_bytes
            if len(d_agg["sample_keys"]) < 10:
                d_agg["sample_keys"].append(rk)

            is_rind, rind_desc = is_rind_pointer_key(rk)
            if is_rind or reason.startswith(("rind_", "excluded_rind", "excluded_synthetic_ppmf")):
                bkey = strip_chunk_part_suffix(rk) if is_chunk_part_key(rk) else rk
                r_agg = rind_archives.setdefault(
                    bkey,
                    {
                        "base_key": bkey,
                        "reason": rind_desc or reason,
                        "object_count": 0,
                        "total_stored_bytes": 0,
                    },
                )
                r_agg["object_count"] += 1
                r_agg["total_stored_bytes"] += stored_bytes

    enriched_df = sc_df.copy()
    enriched_df["data_validity_status"] = pd.Series(statuses, dtype="string")
    enriched_df["invalid_data_reason"] = pd.Series(reasons, dtype="string")

    invalid_records.sort(key=lambda r: (r["data_validity_status"], r["r2_key"]))
    quirk_records.sort(key=lambda r: r["r2_key"])

    geojson_issues_list = [
        {
            "r2_key": issue.r2_key,
            "invalid_features": issue.invalid_features,
            "total_features": issue.total_features,
            "invalid_ratio": issue.invalid_ratio,
            "silver_parquets": sorted(issue.silver_parquets),
            "silver_tiers": sorted(issue.silver_tiers),
        }
        for _, issue in sorted(silver_scan.geojson_issues.items())
    ]

    total_raw_objects = len(enriched_df)
    total_raw_bytes = int(sum(bytes_by_status.values()))
    invalid_total_count = sum(counts_by_status[s] for s in INVALID_STATUSES)
    invalid_total_bytes = sum(bytes_by_status[s] for s in INVALID_STATUSES)

    ledger: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": _utc_now(),
        "bucket": bucket,
        "inputs": {
            "schema_catalog_name": schema_catalog_path.name,
            "audit_json_loaded": bool(audit_json_path and audit_json_path.is_file()),
            "audit_json_name": (
                audit_json_path.name if (audit_json_path and audit_json_path.is_file()) else ""
            ),
            "wave_catalogs_loaded": list(wave_evidence.catalogs_loaded),
            "silver_receipts_scanned": silver_scan.public_receipts_scanned,
            "silver_private_receipts_scanned": silver_scan.private_receipts_scanned,
            "geojson_parquets_scanned": silver_scan.geojson_parquets_scanned,
            "pdf_summary_rows_scanned": silver_scan.pdf_summary_rows_scanned,
        },
        "summary": {
            "total_raw_objects": total_raw_objects,
            "total_raw_bytes": total_raw_bytes,
            "valid_count": int(counts_by_status["valid"]),
            "valid_bytes": int(bytes_by_status["valid"]),
            "invalid_total_count": int(invalid_total_count),
            "invalid_total_bytes": int(invalid_total_bytes),
            "recoverable_format_quirk_count": int(counts_by_status["recoverable_format_quirk"]),
            "recoverable_format_quirk_bytes": int(bytes_by_status["recoverable_format_quirk"]),
            "unverified_rind_or_deferred_count": int(
                counts_by_status["unverified_rind_or_deferred"]
            ),
            "unverified_rind_or_deferred_bytes": int(
                bytes_by_status["unverified_rind_or_deferred"]
            ),
            "counts_by_status": {s: int(counts_by_status[s]) for s in VALIDITY_STATUSES},
            "bytes_by_status": {s: int(bytes_by_status[s]) for s in VALIDITY_STATUSES},
            "invalid_counts_by_source_group": dict(
                sorted(invalid_by_source_group.items(), key=lambda kv: (-kv[1], kv[0]))
            ),
            "geojson_invalid_feature_summary": {
                "affected_raw_keys": len(geojson_issues_list),
                "total_invalid_features": sum(
                    item["invalid_features"] for item in geojson_issues_list
                ),
                "total_features_in_affected_keys": sum(
                    item["total_features"] for item in geojson_issues_list
                ),
            },
        },
        "invalid_records": invalid_records,
        "chunked_invalid_archive_rollup": sorted(
            chunked_invalid_rollup.values(),
            key=lambda x: (x["data_validity_status"], x["base_key"]),
        ),
        "geojson_geometry_issues": geojson_issues_list,
        "recoverable_format_quirk_records": quirk_records,
        "unverified_rind_or_deferred_by_reason": sorted(
            deferred_by_reason.values(),
            key=lambda x: (-x["count"], x["reason_bucket"]),
        ),
        "rind_pointer_archives": sorted(
            rind_archives.values(),
            key=lambda x: (-x["total_stored_bytes"], x["base_key"]),
        ),
        "wave_catalog_skipped_summaries": wave_evidence.skipped_summaries,
    }

    assert_no_private_leaks(ledger, label=f"{SCHEMA_VERSION}.json")
    return enriched_df, ledger


def render_markdown_report(ledger: dict[str, Any]) -> str:
    """Render a clean, leak-free Markdown inventory report from the JSON audit ledger."""
    summary = ledger["summary"]
    total_objs = max(int(summary["total_raw_objects"]), 1)
    counts = summary["counts_by_status"]
    by_bytes = summary["bytes_by_status"]

    lines: list[str] = [
        "# Raw Archive Invalid-Data Audit Inventory",
        "",
        f"- **Schema version:** `{ledger['schema_version']}`",
        f"- **Generated (UTC):** `{ledger['generated_at_utc']}`",
        f"- **Bucket:** `{ledger['bucket']}`",
        f"- **Total raw objects:** {summary['total_raw_objects']:,} "
        f"({_fmt_bytes(summary['total_raw_bytes'])})",
        f"- **Byte-verified invalid objects:** {summary['invalid_total_count']:,} "
        f"({_fmt_bytes(summary['invalid_total_bytes'])})",
        f"- **Recoverable format quirks (valid raw data):** "
        f"{summary['recoverable_format_quirk_count']:,} "
        f"({_fmt_bytes(summary['recoverable_format_quirk_bytes'])})",
        f"- **Unverified RIND / deferred / control-plane:** "
        f"{summary['unverified_rind_or_deferred_count']:,} "
        f"({_fmt_bytes(summary['unverified_rind_or_deferred_bytes'])})",
        "",
        "## Status Breakdown",
        "",
        "| `data_validity_status` | Objects | % of Archive | Stored Size | Exact Bytes |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]

    for status in VALIDITY_STATUSES:
        cnt = int(counts.get(status, 0))
        b = int(by_bytes.get(status, 0))
        pct = 100.0 * cnt / total_objs
        lines.append(f"| `{status}` | {cnt:,} | {pct:.2f}% | {_fmt_bytes(b)} | {b:,} |")

    # Group invalid records by category
    by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in ledger.get("invalid_records") or ():
        by_cat[str(rec["data_validity_status"])].append(rec)

    cat_titles = [
        ("invalid_mislabeled", "Mislabeled Raw Files (Wrong State / Cycle / County)"),
        ("invalid_encrypted_archive", "Encrypted / Password-Protected Archives"),
        ("invalid_corrupt_or_truncated", "Corrupt or Truncated Raw Payloads"),
        ("invalid_html_error_page", "HTML Error or Portal Pages Captured as Data"),
        ("invalid_empty_payload", "Empty Raw Payloads (Zero Rows / Zero Features)"),
    ]

    for cat_key, heading in cat_titles:
        recs = by_cat.get(cat_key, [])
        lines.extend(["", f"## {heading} (`{cat_key}`: {len(recs):,})", ""])
        if not recs:
            lines.append("_None detected._")
            continue
        lines.append("| R2 Key | Stored Size | Reason |")
        lines.append("| --- | ---: | --- |")
        for rec in recs[:100]:
            reason_esc = str(rec["invalid_data_reason"]).replace("|", "\\|")
            lines.append(
                f"| `{rec['r2_key']}` | {_fmt_bytes(int(rec['stored_bytes']))} | {reason_esc} |"
            )
        if len(recs) > 100:
            lines.append(f"| _... {len(recs) - 100:,} additional rows in JSON ledger_ | | |")

    # GeoJSON invalid geometry / CRS section
    geo_issues = ledger.get("geojson_geometry_issues") or []
    geo_sum = summary.get("geojson_invalid_feature_summary") or {}
    lines.extend(
        [
            "",
            f"## Invalid Geometry or Projected CRS (`invalid_geometry_or_crs`: "
            f"{len(geo_issues):,} raw keys, "
            f"{int(geo_sum.get('total_invalid_features', 0)):,} invalid features)",
            "",
        ]
    )
    if not geo_issues:
        lines.append("_None detected._")
    else:
        lines.append("| R2 Key | Invalid / Total Features | Invalid % | Silver Parquet(s) |")
        lines.append("| --- | ---: | ---: | --- |")
        for item in geo_issues[:100]:
            pct = 100.0 * float(item["invalid_ratio"])
            pqs = ", ".join(f"`{p}`" for p in item["silver_parquets"][:2])
            lines.append(
                f"| `{item['r2_key']}` | {item['invalid_features']:,} / "
                f"{item['total_features']:,} | {pct:.1f}% | {pqs} |"
            )

    # Recoverable format quirks
    quirks = ledger.get("recoverable_format_quirk_records") or []
    lines.extend(
        [
            "",
            f"## Recoverable Format Quirks — Valid Raw Data (`recoverable_format_quirk`: "
            f"{len(quirks):,})",
            "",
        ]
    )
    if not quirks:
        lines.append("_None detected._")
    else:
        lines.append("| R2 Key | Stored Size | Quirk Reason |")
        lines.append("| --- | ---: | --- |")
        for rec in quirks[:100]:
            reason_esc = str(rec["invalid_data_reason"]).replace("|", "\\|")
            lines.append(
                f"| `{rec['r2_key']}` | {_fmt_bytes(int(rec['stored_bytes']))} | {reason_esc} |"
            )

    # Unverified RIND / deferred summary
    deferred_rows = ledger.get("unverified_rind_or_deferred_by_reason") or []
    lines.extend(["", "## Unverified RIND, Control Plane & Deferred Summary", ""])
    if not deferred_rows:
        lines.append("_None._")
    else:
        lines.append("| Reason Bucket | Objects | Stored Size |")
        lines.append("| --- | ---: | ---: |")
        for item in deferred_rows[:30]:
            lines.append(
                f"| `{item['reason_bucket']}` | {int(item['count']):,} | "
                f"{_fmt_bytes(int(item['stored_bytes']))} |"
            )

    # Wave catalog aggregate skip summaries
    wave_skips = ledger.get("wave_catalog_skipped_summaries") or []
    if wave_skips:
        lines.extend(["", "## Wave Catalog Aggregate Skip Summaries", ""])
        lines.append("| Catalog | Scope | Skipped Reasons |")
        lines.append("| --- | --- | --- |")
        for item in wave_skips:
            pairs = ", ".join(f"`{k}`={v}" for k, v in sorted(item["skipped_reasons"].items()))
            lines.append(f"| `{item['catalog']}` | `{item['scope']}` | {pairs} |")

    text = "\n".join(lines) + "\n"
    assert_no_private_leaks(text, label="raw_invalid_inventory.md")
    return text


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def write_enriched_schema_catalog_atomic(df: pd.DataFrame, out_path: Path) -> None:
    """Atomically write enriched ``schema_catalog.parquet`` and fail closed on private leaks."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    table = pa.Table.from_pandas(df, preserve_index=False)
    pq.write_table(table, tmp_path, compression="zstd")
    leaks = check_schema_catalog_no_leaks(tmp_path)
    if leaks:
        tmp_path.unlink(missing_ok=True)
        raise ValueError(f"Private path leak detected in enriched schema catalog: {leaks[:5]}")
    tmp_path.replace(out_path)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--schema-catalog",
        type=Path,
        required=True,
        help="Input schema_catalog.parquet path (read-only).",
    )
    p.add_argument(
        "--silver-root",
        type=Path,
        required=True,
        help="Root directory of staged public Silver outputs (e.g. .../silver/v1).",
    )
    p.add_argument(
        "--silver-private-root",
        type=Path,
        default=None,
        help="Optional root directory of staged private-enclave Silver outputs.",
    )
    p.add_argument(
        "--audit-json",
        type=Path,
        default=None,
        help="Optional votedatabase_mirror_audit.json path.",
    )
    p.add_argument(
        "--wave-catalog",
        action="append",
        type=Path,
        default=[],
        help="Repeatable Wave 2-4E catalog JSON path.",
    )
    p.add_argument(
        "--out-json",
        type=Path,
        required=True,
        help="Output path for leak-free raw_invalid_data_audit.v1.json.",
    )
    p.add_argument(
        "--out-schema-catalog",
        type=Path,
        required=True,
        help="Output path for enriched schema_catalog.parquet (written atomically).",
    )
    p.add_argument(
        "--out-md",
        type=Path,
        default=None,
        help="Optional output path for human-readable Markdown inventory report.",
    )
    p.add_argument(
        "--bucket",
        default=DEFAULT_RAW_BUCKET,
        help=f"Raw R2 bucket name recorded in ledger metadata (default: {DEFAULT_RAW_BUCKET}).",
    )
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    enriched_df, ledger = build_raw_invalid_inventory(
        schema_catalog_path=args.schema_catalog,
        silver_root=args.silver_root,
        silver_private_root=args.silver_private_root,
        audit_json_path=args.audit_json,
        wave_catalog_paths=args.wave_catalog,
        bucket=str(args.bucket),
    )

    assert_no_private_leaks(ledger, label=args.out_json.name)
    json_text = json.dumps(ledger, indent=2, sort_keys=True) + "\n"
    _write_text_atomic(args.out_json, json_text)

    write_enriched_schema_catalog_atomic(enriched_df, args.out_schema_catalog)

    if args.out_md is not None:
        md_text = render_markdown_report(ledger)
        assert_no_private_leaks(md_text, label=args.out_md.name)
        _write_text_atomic(args.out_md, md_text)

    print(
        json.dumps(
            {
                "schema_version": ledger["schema_version"],
                "total_raw_objects": ledger["summary"]["total_raw_objects"],
                "invalid_total_count": ledger["summary"]["invalid_total_count"],
                "recoverable_format_quirk_count": ledger["summary"][
                    "recoverable_format_quirk_count"
                ],
                "counts_by_status": ledger["summary"]["counts_by_status"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    run_checked_cli(main)
