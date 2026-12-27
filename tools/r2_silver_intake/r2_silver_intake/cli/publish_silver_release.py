#!/usr/bin/env python3
"""Fail-closed atomic Silver Parquet publisher & live readback verifier for private R2.

Refuses to upload until the Phase 3 pre-pin blind audit receipt passes with zero P0
failures, rebuilds clean family cluster indexes matching exact post-audit Parquet files,
uploads all Silver Parquets + leak-scrubbed `.sha256.json` receipts idempotently under
`silver/v1/`, publishes `manifests/schema_catalog.parquet` and
`manifests/silver_catalog.v1.json`, and verifies live R2 readback.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import contextlib
from datetime import datetime, timezone
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    MAX_SINGLE_PUT_BYTES,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
    verify_etag_and_size,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
    audit_silver_directory,
    check_schema_catalog_no_leaks,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    TABULAR_INDEX_ARROW_SCHEMA,
    TABULAR_INDEX_COLUMNS,
)
from r2_silver_intake.intake.registry import canonical_header_sig
from r2_silver_intake.intake.silver_odcs_gate import (
    SILVER_FAMILY_TARGETS,
    run_silver_odcs_quality_gate,
)
from r2_silver_intake.intake.writers import write_silver_parquet

DEFAULT_SHARD_MAX_BYTES = 180 * 1024 * 1024
DEFAULT_SHARD_TARGET_BYTES = 135 * 1024 * 1024
PRIVATE_ENCLAVE_CLASSIFICATION = "private_enclave_do_not_publish_public"
PRE_NORMALIZED_SCHEMA_VERSION = "eavs_pre_normalized_parquets.v1"
CLUSTER_INDEX_ADAPTER_ID = "cluster_index"
CLUSTER_INDEX_PARSER_VERSION = "silver_cluster_index.v2"
LIVE_RECEIPT_CAPTURE_MAX_BYTES = 8 * 1024 * 1024
DERIVED_FAMILY_NAMES: frozenset[str] = frozenset({"derived"})
_SHARDED_KEY_RE = re.compile(r"^(.*?)__part\d{3,}\.parquet$")
_SEAL_KEY_RE = re.compile(r"^manifests/seals/silver_release\.(\d+)\.[^/]+\.seal\.json$")
_R2_URL_KEY_RE = re.compile(r"^r2://[^/]+/(.+)$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _call_audit_silver_directory(
    silver_root: Path,
    *,
    schema_catalog_path: Path | None = None,
    audit_json_path: Path | None = None,
    visibility: str = "public",
    require_receipts: bool = False,
    require_documented_provenance: bool | None = None,
) -> dict[str, Any]:
    """Call ``audit_silver_directory`` passing Wave 2C kwargs only when supported."""
    params = inspect.signature(audit_silver_directory).parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {
        "schema_catalog_path": schema_catalog_path,
        "audit_json_path": audit_json_path,
    }
    if "visibility" in params or has_var_kw:
        kwargs["visibility"] = visibility
    if "require_receipts" in params or has_var_kw:
        kwargs["require_receipts"] = require_receipts
    if require_documented_provenance is not None and (
        "require_documented_provenance" in params or has_var_kw
    ):
        kwargs["require_documented_provenance"] = require_documented_provenance
    return audit_silver_directory(silver_root, **kwargs)


def _read_env_file_map(env_file: Path | None) -> dict[str, str]:
    """Parse key=value pairs from an optional ``.env`` file without echoing values."""
    if env_file is None or not env_file.is_file():
        return {}
    out: dict[str, str] = {}
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cleaned = v.strip().strip('"').strip("'")
        if cleaned:
            out[k.strip()] = cleaned
    return out


def _try_build_verified_s3_cas_adapter(
    *,
    bucket: str,
    account_id: str,
    catalog_key: str,
    env_file: Path | None = None,
    s3_endpoint_url: str | None = None,
    require_s3_cas: bool = False,
) -> Any | None:
    """Build and HEAD-verify ``R2S3StorageAdapter`` only for explicit bucket-matched creds.

    Checks ``DAD_RAW_R2_ACCESS_KEY_ID`` + ``DAD_RAW_R2_SECRET_ACCESS_KEY``, or
    ``R2_ACCESS_KEY_ID`` + ``R2_SECRET_ACCESS_KEY`` ONLY when ``R2_BUCKET_NAME == bucket``.
    Never reads ``REFSPEC_R2_*`` or falls back to ambient ``AWS_*`` credentials.
    """
    file_env = _read_env_file_map(env_file)
    sources: list[dict[str, str]] = [dict(os.environ)]
    if file_env:
        sources.append(file_env)

    access_key = ""
    secret_key = ""
    for src in sources:
        ak = src.get("DAD_RAW_R2_ACCESS_KEY_ID", "").strip()
        sk = src.get("DAD_RAW_R2_SECRET_ACCESS_KEY", "").strip()
        if ak and sk:
            access_key, secret_key = ak, sk
            break
        if src.get("R2_BUCKET_NAME", "").strip() == bucket:
            ak = src.get("R2_ACCESS_KEY_ID", "").strip()
            sk = src.get("R2_SECRET_ACCESS_KEY", "").strip()
            if ak and sk:
                access_key, secret_key = ak, sk
                break

    if not (access_key and secret_key):
        if require_s3_cas:
            raise RuntimeError(
                f"S3 CAS required for bucket {bucket!r}, but no bucket-matching S3 credentials "
                f"were provided (expected DAD_RAW_R2_* or R2_* with R2_BUCKET_NAME={bucket!r})."
            )
        return None

    try:
        from ddk.platform import R2S3StorageAdapter
    except ImportError as exc:
        if require_s3_cas:
            raise RuntimeError(
                "S3 CAS required, but ddk.platform.R2S3StorageAdapter/boto3 is unavailable."
            ) from exc
        print(
            "[publish_silver] WARNING: ddk.platform.R2S3StorageAdapter unavailable; "
            "falling back to REST v4 snapshot + ETag guard.",
            file=sys.stderr,
            flush=True,
        )
        return None

    adapter = R2S3StorageAdapter(
        bucket=bucket,
        account_id=account_id,
        endpoint_url=s3_endpoint_url,
        access_key_id=access_key,
        secret_access_key=secret_key,
        timeout_seconds=120.0,
    )
    try:
        adapter.head_object(catalog_key)
    except Exception as exc:
        err_code = getattr(exc, "code", None)
        if err_code == "CATALOG-OBJECT-MISSING" or "CATALOG-OBJECT-MISSING" in str(exc):
            return adapter
        if require_s3_cas:
            raise RuntimeError(
                f"S3 CAS verification HEAD failed for {bucket}/{catalog_key}: {exc}"
            ) from exc
        print(
            f"[publish_silver] WARNING: S3 CAS HEAD probe denied/failed for "
            f"{bucket}/{catalog_key} ({err_code or type(exc).__name__}); "
            "falling back to REST v4 snapshot + ETag guard.",
            file=sys.stderr,
            flush=True,
        )
        return None
    return adapter


def _normalize_etag(etag: str | None) -> str | None:
    if etag is None:
        return None
    cleaned = str(etag).strip().strip('"').lower()
    return cleaned or None


def _base_unsharded_key(silver_r2_key: str) -> str | None:
    m = _SHARDED_KEY_RE.match(silver_r2_key)
    if not m:
        return None
    return f"{m.group(1)}.parquet"


def _compute_staged_base_keys(staged_keys: set[str]) -> set[str]:
    """Return canonical unsharded base keys for all non-index staged Parquet keys."""
    return {(_base_unsharded_key(k) or k) for k in staged_keys if not Path(k).name.startswith("_")}


def _compute_superseded_live_keys(
    *,
    candidate_keys: Sequence[str] | set[str],
    staged_keys: set[str],
    staged_base_keys: set[str],
) -> set[str]:
    """Return non-staged live Parquet keys replaced via shard transitions.

    Handles ``unsharded -> sharded``, ``sharded -> unsharded``, and ``N -> M < N`` shards.
    """
    superseded: set[str] = set()
    for key in candidate_keys:
        if key.endswith(".sha256.json") or key in staged_keys or Path(key).name.startswith("_"):
            continue
        if (_base_unsharded_key(key) or key) in staged_base_keys:
            superseded.add(key)
    return superseded


def _load_prune_keys_file(path: Path | None, *, allowed_prefix: str) -> set[str]:
    """Load explicit orphan-prune R2 keys (newline text or JSON) scoped to ``allowed_prefix``."""
    if path is None:
        return set()
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return set()
    items: list[str] = []
    if raw.startswith(("[", "{")):
        doc = json.loads(raw)
        if isinstance(doc, list):
            items = [str(x).strip() for x in doc if str(x).strip()]
        elif isinstance(doc, dict):
            seq = doc.get("prune_keys") or doc.get("r2_keys") or doc.get("keys") or []
            items = [str(x).strip() for x in seq if str(x).strip()]
        else:
            raise ValueError(f"Unsupported prune-keys JSON structure in {path}")
    else:
        for line in raw.splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                items.append(s)
    out: set[str] = set()
    for key in items:
        if not key.startswith(allowed_prefix):
            raise ValueError(
                f"Refusing to prune key {key!r} outside allowed prefix {allowed_prefix!r}"
            )
        out.add(key)
    return out


def _fetch_live_catalog(
    client: R2Client,
    catalog_key: str,
    pre_manifests: dict[str, Any],
) -> tuple[dict[str, Any] | None, bytes | None]:
    """Fetch raw bytes and parsed JSON for the live catalog if present in ``pre_manifests``."""
    if catalog_key not in pre_manifests:
        return None, None
    res = client.stream_verify_object(catalog_key, capture_max_bytes=50 * 1024 * 1024)
    if res.body is None:
        raise RuntimeError(f"Live catalog {catalog_key} exceeded 50 MiB capture bound.")
    doc = json.loads(res.body.decode("utf-8"))
    if not isinstance(doc, dict):
        raise RuntimeError(f"Live catalog {catalog_key} is not a JSON object.")
    return doc, res.body


def _iter_catalog_family_entries(
    catalog: Mapping[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    """Return sorted ``(family, entry)`` pairs across both raw-normalized and derived families."""
    out: list[tuple[str, dict[str, Any]]] = []
    for section in ("families", "derived_families"):
        sec_map = catalog.get(section)
        if isinstance(sec_map, Mapping):
            for fam, f_entry in sorted(sec_map.items()):
                if isinstance(f_entry, dict):
                    out.append((str(fam), f_entry))
    return out


def _collect_derived_artifact_sha256s(catalog: Mapping[str, Any]) -> dict[str, str]:
    """Return sorted ``{silver_r2_key: parquet_sha256}`` map for all derived artifacts."""
    out: dict[str, str] = {}
    derived_sec = catalog.get("derived_families")
    if isinstance(derived_sec, Mapping):
        for _fam, f_entry in sorted(derived_sec.items()):
            if not isinstance(f_entry, Mapping):
                continue
            for art in f_entry.get("artifacts") or ():
                if not isinstance(art, Mapping):
                    continue
                rk = str(art.get("silver_r2_key") or "")
                sha = str(art.get("parquet_sha256") or "")
                if rk and sha:
                    out[rk] = sha
    return dict(sorted(out.items()))


def _compute_next_release_ordinal(
    pre_manifests: Mapping[str, Any],
    live_catalog: Mapping[str, Any] | None = None,
) -> int:
    """Compute strictly monotonic next seal ordinal from live seals and prior catalog."""
    existing_ordinals: list[int] = []
    for key in pre_manifests:
        m = _SEAL_KEY_RE.match(str(key))
        if m:
            existing_ordinals.append(int(m.group(1)))
    if isinstance(live_catalog, Mapping):
        for field in ("release_ordinal", "prior_seal_ordinal"):
            val = live_catalog.get(field)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                existing_ordinals.append(val)
    return max(existing_ordinals, default=0) + 1


def _build_release_seal(
    *,
    catalog: Mapping[str, Any],
    catalog_r2_key: str,
    catalog_sha256: str,
    release_ordinal: int,
    snapshot_r2_key: str | None,
    prior_snapshot_r2_key: str | None,
    generated_at_utc: str | None = None,
    label: str = "silver_release.seal.json",
) -> dict[str, Any]:
    """Build deterministic leak-checked ``eavs_silver_release_seal.v1`` payload."""
    seal: dict[str, Any] = {
        "schema_version": "eavs_silver_release_seal.v1",
        "release_ordinal": int(release_ordinal),
        "generated_at_utc": generated_at_utc or _utc_now(),
        "catalog_r2_key": catalog_r2_key,
        "catalog_sha256": catalog_sha256,
        "snapshot_r2_key": snapshot_r2_key,
        "prior_snapshot_r2_key": prior_snapshot_r2_key,
        "odcs_gate": catalog.get("silver_odcs_quality_gate"),
        "pre_pin_blind_audit": catalog.get("pre_pin_blind_audit"),
        "derived_artifact_sha256s": _collect_derived_artifact_sha256s(catalog),
        "summary": catalog.get("summary"),
    }
    assert_no_private_leaks(seal, label=label)
    return seal


def _recompute_catalog_totals(catalog: dict[str, Any]) -> None:
    """Recompute per-family and top-level summary totals deterministically from artifacts."""
    total_parquets = 0
    total_rows = 0
    total_bytes = 0
    derived_parquets = 0
    derived_rows = 0
    derived_bytes = 0

    families = catalog.get("families") or {}
    for _fam, f_entry in families.items():
        arts = sorted(
            f_entry.get("artifacts") or [],
            key=lambda a: str(a.get("silver_r2_key") or ""),
        )
        f_entry["artifacts"] = arts
        f_entry["parquet_count"] = len(arts)
        f_entry["row_count"] = sum(int(a.get("row_count") or 0) for a in arts)
        f_entry["parquet_bytes"] = sum(int(a.get("parquet_bytes") or 0) for a in arts)
        total_parquets += f_entry["parquet_count"]
        total_rows += f_entry["row_count"]
        total_bytes += f_entry["parquet_bytes"]
    catalog["families"] = dict(sorted(families.items()))

    derived_families = catalog.get("derived_families") or {}
    for _fam, f_entry in derived_families.items():
        arts = sorted(
            f_entry.get("artifacts") or [],
            key=lambda a: str(a.get("silver_r2_key") or ""),
        )
        f_entry["artifacts"] = arts
        f_entry["parquet_count"] = len(arts)
        f_entry["row_count"] = sum(int(a.get("row_count") or 0) for a in arts)
        f_entry["parquet_bytes"] = sum(int(a.get("parquet_bytes") or 0) for a in arts)
        derived_parquets += f_entry["parquet_count"]
        derived_rows += f_entry["row_count"]
        derived_bytes += f_entry["parquet_bytes"]
    if "derived_families" in catalog or derived_families:
        catalog["derived_families"] = dict(sorted(derived_families.items()))

    summary = dict(catalog.get("summary") or {})
    summary["total_silver_parquets"] = total_parquets + derived_parquets
    summary["total_silver_rows"] = total_rows + derived_rows
    summary["total_silver_bytes"] = total_bytes + derived_bytes
    summary["families"] = sorted(families.keys())
    if "derived_families" in catalog or derived_families:
        summary["derived_families"] = sorted(derived_families.keys())
        summary["derived_silver_parquets"] = derived_parquets
        summary["derived_silver_rows"] = derived_rows
        summary["derived_silver_bytes"] = derived_bytes
    pre_norm = catalog.get("pre_normalized_parquets")
    if isinstance(pre_norm, Mapping):
        pre_entries = pre_norm.get("entries") or ()
        summary["pre_normalized_parquet_count"] = len(pre_entries)
        summary["pre_normalized_row_count"] = sum(
            int(e.get("row_count") or 0) for e in pre_entries if isinstance(e, Mapping)
        )
        summary["pre_normalized_bytes"] = sum(
            int(e.get("parquet_bytes") or 0) for e in pre_entries if isinstance(e, Mapping)
        )
    summary["provenance_coverage"] = compute_catalog_provenance_coverage(catalog)
    catalog["summary"] = summary


def _is_table_artifact_documented(art: Mapping[str, Any], *, require_receipt: bool) -> list[str]:
    """Return list of missing mandatory provenance fields for one catalog table entry."""
    missing: list[str] = []
    raw_keys = art.get("raw_r2_keys")
    src_urls = art.get("source_urls")
    has_raw_keys = isinstance(raw_keys, list) and any(
        isinstance(k, str) and k.strip() for k in raw_keys
    )
    has_src_urls = isinstance(src_urls, list) and any(
        isinstance(u, str) and u.strip() for u in src_urls
    )
    if not (has_raw_keys or has_src_urls):
        missing.append("raw_r2_keys_or_source_urls")
    if require_receipt and not str(art.get("receipt_r2_key") or "").strip():
        missing.append("receipt_r2_key")
    if not str(art.get("parquet_sha256") or "").strip():
        missing.append("parquet_sha256")
    if not str(art.get("adapter_id") or "").strip():
        missing.append("adapter_id")
    if not str(art.get("parser_version") or "").strip():
        missing.append("parser_version")
    return missing


def _audit_catalog_provenance(
    catalog: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compute provenance coverage and offending undocumented tables across all catalog sections."""
    total_tables = 0
    documented_tables = 0
    undocumented: list[dict[str, Any]] = []

    for sec_name in ("families", "derived_families"):
        sec_map = catalog.get(sec_name)
        if not isinstance(sec_map, Mapping):
            continue
        for _fam, f_entry in sorted(sec_map.items()):
            if not isinstance(f_entry, Mapping):
                continue
            for art in f_entry.get("artifacts") or ():
                if not isinstance(art, Mapping):
                    continue
                total_tables += 1
                missing = _is_table_artifact_documented(art, require_receipt=True)
                if not missing:
                    documented_tables += 1
                else:
                    undocumented.append(
                        {
                            "section": sec_name,
                            "key": str(art.get("silver_r2_key") or ""),
                            "missing": missing,
                        }
                    )

    pre_norm = catalog.get("pre_normalized_parquets")
    if isinstance(pre_norm, Mapping):
        for entry in pre_norm.get("entries") or ():
            if not isinstance(entry, Mapping):
                continue
            total_tables += 1
            missing = _is_table_artifact_documented(entry, require_receipt=False)
            if not missing:
                documented_tables += 1
            else:
                undocumented.append(
                    {
                        "section": "pre_normalized_parquets",
                        "key": str(entry.get("r2_key") or ""),
                        "missing": missing,
                    }
                )

    undocumented_count = total_tables - documented_tables
    coverage_pct = (
        round((documented_tables / total_tables) * 100.0, 2) if total_tables > 0 else 100.0
    )
    coverage = {
        "total_tables": total_tables,
        "documented_tables": documented_tables,
        "undocumented_tables": undocumented_count,
        "coverage_pct": coverage_pct,
    }
    return coverage, undocumented


def compute_catalog_provenance_coverage(catalog: Mapping[str, Any]) -> dict[str, Any]:
    """Return universal provenance coverage summary across families, derived, and pre-normalized."""
    coverage, _ = _audit_catalog_provenance(catalog)
    return coverage


def assert_catalog_provenance_complete(catalog: dict[str, Any]) -> dict[str, Any]:
    """Fail closed if ANY catalog table lacks documented source, adapter, parser, or hash."""
    coverage, undocumented = _audit_catalog_provenance(catalog)
    summary = dict(catalog.get("summary") or {})
    summary["provenance_coverage"] = coverage
    catalog["summary"] = summary
    if undocumented:
        sample = "; ".join(
            f"{u['section']}:{u['key']} missing={','.join(u['missing'])}" for u in undocumented[:10]
        )
        raise ValueError(
            f"Refusing to publish catalog with {len(undocumented)} undocumented table(s) "
            f"(coverage={coverage['coverage_pct']}%): {sample}"
        )
    return coverage


def _validate_pre_normalized_payload(
    raw_doc: Any,
    *,
    label: str = "pre_normalized_parquets.v1.json",
) -> dict[str, Any]:
    """Validate and normalize ``eavs_pre_normalized_parquets.v1`` for Ring-0 catalog inclusion."""
    if not isinstance(raw_doc, Mapping):
        raise ValueError(f"Invalid {label}: expected a JSON object.")
    schema_ver = str(raw_doc.get("schema_version") or "").strip()
    if schema_ver != PRE_NORMALIZED_SCHEMA_VERSION:
        raise ValueError(
            f"Invalid {label}: schema_version={schema_ver!r} != {PRE_NORMALIZED_SCHEMA_VERSION!r}"
        )
    assert_no_private_leaks(raw_doc, label=label)

    raw_entries = raw_doc.get("entries") if "entries" in raw_doc else raw_doc.get("admitted")
    if not isinstance(raw_entries, list):
        raise ValueError(f"Invalid {label}: expected 'admitted' or 'entries' list.")

    cleaned_entries: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for item in raw_entries:
        if not isinstance(item, Mapping):
            raise ValueError(f"Invalid {label}: entry must be an object.")
        rk = str(item.get("r2_key") or "").strip()
        if not rk:
            raise ValueError(f"Invalid {label}: entry missing r2_key.")
        if rk.startswith(("silver/v1/", "silver_private/")) or "silver_private" in rk.lower():
            raise ValueError(
                f"Refusing to attach pre_normalized_parquets key {rk!r} inside {label}: "
                "must stay outside silver/v1/ and silver_private/ namespaces."
            )
        if rk in seen_keys:
            raise ValueError(f"Duplicate pre_normalized_parquets r2_key in {label}: {rk!r}")
        seen_keys.add(rk)
        for list_field in ("columns", "source_urls", "raw_r2_keys"):
            raw_list = item.get(list_field)
            if raw_list is not None and not isinstance(raw_list, list):
                raise ValueError(
                    f"Invalid {label}: entry {rk!r} field {list_field!r} must be a list, "
                    f"got {type(raw_list).__name__}"
                )
        entry: dict[str, Any] = {
            "r2_key": rk,
            "source_group": str(item.get("source_group") or ""),
            "row_count": int(item.get("row_count") or 0),
            "col_count": int(item.get("col_count") or 0),
            "columns": [str(c) for c in (item.get("columns") or [])],
            "parquet_bytes": int(item.get("parquet_bytes") or 0),
            "parquet_sha256": str(item.get("parquet_sha256") or ""),
            "parquet_md5": str(item.get("parquet_md5") or ""),
            "adapter_id": str(item.get("adapter_id") or ""),
            "parser_version": str(item.get("parser_version") or ""),
            "source_urls": [
                u.strip()
                for u in (item.get("source_urls") or [])
                if isinstance(u, str) and u.strip()
            ],
            "raw_r2_keys": [
                k.strip()
                for k in (item.get("raw_r2_keys") or [])
                if isinstance(k, str) and k.strip()
            ],
            "raw_input_sha256_count": int(item.get("raw_input_sha256_count") or 0),
            "trace_status": str(item.get("trace_status") or ""),
            "license_class": str(item.get("license_class") or ""),
            "source_trust": str(item.get("source_trust") or ""),
            "lineage_dataset_key": str(item.get("lineage_dataset_key") or ""),
            "entity_grain": str(item.get("entity_grain") or ""),
        }
        if item.get("receipt_r2_key"):
            entry["receipt_r2_key"] = str(item["receipt_r2_key"])
        if item.get("source_slug"):
            entry["source_slug"] = str(item["source_slug"])
        if item.get("disclosure_k_min_verified") is not None:
            entry["disclosure_k_min_verified"] = int(item["disclosure_k_min_verified"])
        missing_prov = _is_table_artifact_documented(entry, require_receipt=False)
        if missing_prov:
            raise ValueError(
                f"Invalid {label}: entry {rk!r} missing mandatory provenance fields: "
                f"{','.join(missing_prov)}"
            )
        cleaned_entries.append(entry)

    cleaned_entries.sort(key=lambda e: str(e["r2_key"]))
    raw_summary = raw_doc.get("summary") if isinstance(raw_doc.get("summary"), Mapping) else {}
    raw_excl_by = raw_summary.get("excluded_by_reason")
    excluded_by_reason = (
        {str(k): int(v) for k, v in sorted(raw_excl_by.items())}
        if isinstance(raw_excl_by, Mapping)
        else {}
    )
    normalized: dict[str, Any] = {
        "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
        "generated_at_utc": str(raw_doc.get("generated_at_utc") or ""),
        "summary": {
            "admitted_count": len(cleaned_entries),
            "admitted_rows": sum(int(e["row_count"]) for e in cleaned_entries),
            "admitted_bytes": sum(int(e["parquet_bytes"]) for e in cleaned_entries),
            "excluded_count": int(raw_summary.get("excluded_count") or 0),
            "excluded_by_reason": excluded_by_reason,
        },
        "entries": cleaned_entries,
    }
    assert_no_private_leaks(normalized, label=label)
    if "silver_private" in json.dumps(normalized).lower():
        raise ValueError(f"Refusing to attach {label}: silver_private token detected.")
    return normalized


def _load_and_validate_pre_normalized_index(path: Path) -> dict[str, Any]:
    raw_doc = json.loads(path.read_text(encoding="utf-8"))
    return _validate_pre_normalized_payload(raw_doc, label=path.name)


def _needs_live_receipt_hydration(art: Mapping[str, Any]) -> bool:
    has_adapter = bool(str(art.get("adapter_id") or "").strip())
    has_parser = bool(str(art.get("parser_version") or "").strip())
    raw_keys = art.get("raw_r2_keys")
    src_urls = art.get("source_urls")
    has_sources = (
        isinstance(raw_keys, list) and any(isinstance(k, str) and k.strip() for k in raw_keys)
    ) or (isinstance(src_urls, list) and any(isinstance(u, str) and u.strip() for u in src_urls))
    return not (has_adapter and has_parser and has_sources)


def _merge_hydrated_lineage_nondestructive(
    art_ref: dict[str, Any],
    lin: Mapping[str, Any],
) -> None:
    """Merge hydrated receipt lineage into ``art_ref`` without clobbering existing values."""
    str_fields = (
        "adapter_id",
        "parser_version",
        "entity_grain",
        "source_trust",
        "promoted_from_enclave_sha256",
        "remapped_from_r2_key",
    )
    for field_name in str_fields:
        existing_str = str(art_ref.get(field_name) or "").strip()
        new_str = str(lin.get(field_name) or "").strip()
        if not existing_str:
            if new_str or field_name not in art_ref or art_ref.get(field_name) is None:
                art_ref[field_name] = new_str

    existing_raw_keys = art_ref.get("raw_r2_keys")
    has_existing_raw = isinstance(existing_raw_keys, list) and any(
        isinstance(k, str) and k.strip() for k in existing_raw_keys
    )
    if not has_existing_raw:
        art_ref["raw_r2_keys"] = list(lin.get("raw_r2_keys") or [])
        art_ref["raw_r2_key_count"] = int(lin.get("raw_r2_key_count") or 0)
        art_ref["raw_r2_keys_truncated"] = bool(lin.get("raw_r2_keys_truncated"))
    else:
        art_ref["raw_r2_key_count"] = max(
            int(art_ref.get("raw_r2_key_count") or 0),
            len(existing_raw_keys),
        )
        if "raw_r2_keys_truncated" not in art_ref:
            art_ref["raw_r2_keys_truncated"] = bool(lin.get("raw_r2_keys_truncated"))

    existing_urls = art_ref.get("source_urls")
    has_existing_urls = isinstance(existing_urls, list) and any(
        isinstance(u, str) and u.strip() for u in existing_urls
    )
    if not has_existing_urls:
        art_ref["source_urls"] = list(lin.get("source_urls") or [])

    art_ref["raw_input_sha256_count"] = max(
        int(art_ref.get("raw_input_sha256_count") or 0),
        int(lin.get("raw_input_sha256_count") or 0),
    )


def _merge_live_catalog_entries(
    catalog: dict[str, Any],
    *,
    live_catalog: dict[str, Any] | None,
    existing_objects: dict[str, Any],
    staged_keys: set[str],
    staged_base_keys: set[str],
    explicit_prune_keys: set[str],
    client: R2Client | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
    hydrate_workers: int = 8,
    visibility: str = "public",
) -> list[str]:
    """Carry forward untouched verified live catalog artifacts, hydrating legacy receipts."""
    if live_catalog is None:
        return []
    carried: list[str] = []
    hydrate_targets: list[tuple[str, str, dict[str, Any]]] = []
    families = dict(catalog.get("families") or {})
    derived_families = dict(catalog.get("derived_families") or {})
    has_derived_section = "derived_families" in catalog or "derived_families" in live_catalog

    for sec_name in ("families", "derived_families"):
        for fam, live_f in sorted((live_catalog.get(sec_name) or {}).items()):
            target_map = (
                derived_families
                if (
                    (sec_name == "derived_families" or fam in DERIVED_FAMILY_NAMES)
                    and has_derived_section
                )
                else families
            )
            for art in live_f.get("artifacts") or []:
                ark = str(art.get("silver_r2_key") or "")
                if not ark:
                    continue
                if ark in staged_keys or ark in explicit_prune_keys:
                    continue
                if (
                    not Path(ark).name.startswith("_")
                    and (_base_unsharded_key(ark) or ark) in staged_base_keys
                ):
                    continue
                live_obj = existing_objects.get(ark)
                if live_obj is None:
                    raise RuntimeError(
                        f"--merge-live cannot carry forward missing live object: {ark}"
                    )
                verify_etag_and_size(
                    key=ark,
                    expected_size=int(art["parquet_bytes"])
                    if art.get("parquet_bytes") is not None
                    else None,
                    actual_size=live_obj.size,
                    expected_etag=live_obj.etag,
                    actual_md5=str(art.get("parquet_md5") or ""),
                )
                f_entry = target_map.setdefault(
                    fam,
                    {"parquet_count": 0, "row_count": 0, "parquet_bytes": 0, "artifacts": []},
                )
                copied_art = dict(art)
                f_entry["artifacts"].append(copied_art)
                carried.append(ark)
                if _needs_live_receipt_hydration(copied_art):
                    hydrate_targets.append((str(fam), ark, copied_art))
            if fam in target_map:
                if "pipeline_stats" not in target_map[fam] and live_f.get("pipeline_stats"):
                    target_map[fam]["pipeline_stats"] = live_f["pipeline_stats"]
                live_runners = live_f.get("pipeline_stats_by_runner")
                if isinstance(live_runners, Mapping) and live_runners:
                    merged_runners = dict(live_runners)
                    existing_runners = target_map[fam].get("pipeline_stats_by_runner")
                    if isinstance(existing_runners, Mapping):
                        merged_runners.update(existing_runners)
                    target_map[fam]["pipeline_stats_by_runner"] = merged_runners

    if hydrate_targets and client is not None and hasattr(client, "stream_verify_object"):

        def _hydrate_one(
            item: tuple[str, str, dict[str, Any]],
        ) -> tuple[dict[str, Any], dict[str, Any] | None]:
            fam_name, ark_key, art_ref = item
            rec_key = str(art_ref.get("receipt_r2_key") or f"{ark_key}.sha256.json").strip()
            rec_obj = existing_objects.get(rec_key) if existing_objects else None
            if existing_objects and rec_obj is None:
                return art_ref, None
            res = client.stream_verify_object(
                rec_key,
                expected_size=rec_obj.size if rec_obj is not None else None,
                expected_etag=rec_obj.etag if rec_obj is not None else None,
                capture_max_bytes=LIVE_RECEIPT_CAPTURE_MAX_BYTES,
            )
            if res.body is None:
                raise RuntimeError(
                    f"Live receipt {rec_key} exceeded {LIVE_RECEIPT_CAPTURE_MAX_BYTES} byte "
                    f"capture bound (size={res.size})."
                )
            loaded = json.loads(res.body.decode("utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError(f"Live receipt {rec_key} is not a JSON object.")
            rec_pq_sha = (
                str(loaded.get("parquet_sha256") or loaded.get("sha256") or "").strip().lower()
            )
            art_pq_sha = str(art_ref.get("parquet_sha256") or "").strip().lower()
            if rec_pq_sha and art_pq_sha and rec_pq_sha != art_pq_sha:
                raise ValueError(
                    f"Live receipt parquet_sha256 mismatch for {ark_key}: "
                    f"receipt={rec_pq_sha} != catalog={art_pq_sha}"
                )
            lin = _extract_receipt_lineage_from_dict(
                loaded,
                silver_r2_key=ark_key,
                family=fam_name,
                bucket=bucket,
                visibility=visibility,
            )
            return art_ref, lin

        max_w = max(1, min(int(hydrate_workers), len(hydrate_targets)))
        if max_w == 1:
            hydrated_pairs = [_hydrate_one(t) for t in hydrate_targets]
        else:
            with ThreadPoolExecutor(max_workers=max_w) as pool:
                hydrated_pairs = list(pool.map(_hydrate_one, hydrate_targets))
        for art_ref, lin in hydrated_pairs:
            if lin is None:
                continue
            _merge_hydrated_lineage_nondestructive(art_ref, lin)
            if not art_ref.get("receipt_r2_key") and art_ref.get("silver_r2_key"):
                art_ref["receipt_r2_key"] = f"{art_ref['silver_r2_key']}.sha256.json"
            assert_no_private_leaks(art_ref, label=f"hydrated:{art_ref.get('silver_r2_key')}")
            if visibility == "public" and _contains_silver_private(art_ref):
                raise ValueError(
                    f"Refusing public live hydration with silver_private leak: "
                    f"{art_ref.get('silver_r2_key')}"
                )

    catalog["families"] = families
    if has_derived_section or derived_families:
        catalog["derived_families"] = derived_families
    _recompute_catalog_totals(catalog)
    return sorted(carried)


def _infer_legacy_adapter_id(
    rec: Mapping[str, Any],
    *,
    silver_r2_key: str,
    family: str,
) -> str:
    if Path(silver_r2_key).name.endswith("_cluster_index.parquet"):
        return CLUSTER_INDEX_ADAPTER_ID
    extra = rec.get("extra_meta")
    extra_map = extra if isinstance(extra, Mapping) else {}
    extractor = str(extra_map.get("extractor") or "").strip()
    if extractor:
        return extractor
    vformats = extra_map.get("vendor_formats")
    if isinstance(vformats, str) and vformats.strip():
        return vformats.strip()
    if isinstance(vformats, (list, tuple)):
        cleaned = [str(v).strip() for v in vformats if str(v).strip()]
        if cleaned:
            return ",".join(cleaned[:5])
    fam_extra = str(extra_map.get("family") or "").strip()
    if fam_extra:
        return fam_extra
    return str(family or "").strip()


def _extract_receipt_lineage_from_dict(
    rec: Mapping[str, Any] | None,
    *,
    silver_r2_key: str = "",
    family: str = "",
    bucket: str = DEFAULT_RAW_BUCKET,
    visibility: str = "public",
    include_full: bool = False,
) -> dict[str, Any]:
    """Extract normalized universal provenance fields from a parsed receipt dict."""
    if visibility not in ("public", "private"):
        raise ValueError(f"Invalid visibility {visibility!r}; expected 'public' or 'private'.")
    allow_private_refs = visibility == "private"

    def _is_disallowed_private_ref(val: str) -> bool:
        return (not allow_private_refs) and ("silver_private" in val.lower())

    rec_map = rec if isinstance(rec, Mapping) else {}
    extra = rec_map.get("extra_meta")
    extra_map = extra if isinstance(extra, Mapping) else {}
    is_cluster_index = Path(silver_r2_key).name.endswith("_cluster_index.parquet")

    raw_shas = rec_map.get("raw_sha256")
    if not isinstance(raw_shas, Mapping) or not raw_shas:
        raw_shas = rec_map.get("raw_input_sha256")
    raw_input_sha256_count = len(raw_shas) if isinstance(raw_shas, Mapping) else 0

    src_keys_set: set[str] = set()
    if isinstance(raw_shas, Mapping):
        src_keys_set.update(str(k).strip() for k in raw_shas.keys() if str(k).strip())
    single_rk = extra_map.get("source_r2_key")
    if isinstance(single_rk, str) and single_rk.strip():
        src_keys_set.add(single_rk.strip())
    many_rks = extra_map.get("source_r2_keys")
    if isinstance(many_rks, (list, tuple)):
        src_keys_set.update(str(k).strip() for k in many_rks if str(k).strip())

    clean_urls: list[str] = []
    seen_urls: set[str] = set()
    raw_urls = rec_map.get("source_urls")
    if isinstance(raw_urls, (list, tuple)):
        for item in raw_urls:
            s = str(item or "").strip()
            if not s or _is_disallowed_private_ref(s):
                continue
            try:
                assert_no_private_leaks(s, label="receipt_source_url")
            except ValueError:
                continue
            if s not in seen_urls:
                seen_urls.add(s)
                clean_urls.append(s)
            m = _R2_URL_KEY_RE.match(s)
            if m:
                extracted_k = m.group(1).strip().lstrip("/")
                if extracted_k and not _is_disallowed_private_ref(extracted_k):
                    src_keys_set.add(extracted_k)

    for derived_val in (rec_map.get("derived_from"), extra_map.get("derived_from")):
        derived_items: list[str] = []
        if isinstance(derived_val, str):
            derived_items.append(derived_val)
        elif isinstance(derived_val, (list, tuple)):
            derived_items.extend(str(item or "") for item in derived_val)
        elif isinstance(derived_val, Mapping):
            derived_items.extend(str(k or "") for k in derived_val.keys())
        for raw_item in derived_items:
            d_s = raw_item.strip()
            if not d_s or _is_disallowed_private_ref(d_s):
                continue
            m = _R2_URL_KEY_RE.match(d_s)
            if m:
                extracted_k = m.group(1).strip().lstrip("/")
                if extracted_k and not _is_disallowed_private_ref(extracted_k):
                    src_keys_set.add(extracted_k)
            elif d_s.startswith(("http://", "https://")):
                try:
                    assert_no_private_leaks(d_s, label="receipt_derived_from")
                except ValueError:
                    continue
                if d_s not in seen_urls:
                    seen_urls.add(d_s)
                    clean_urls.append(d_s)
            else:
                src_keys_set.add(d_s)

    if is_cluster_index:
        if not src_keys_set:
            src_keys_set.add("manifests/schema_catalog.parquet")
        if not clean_urls:
            clean_urls.append(f"r2://{bucket}/manifests/schema_catalog.parquet")

    raw_r2_keys = sorted(k for k in src_keys_set if k and not _is_disallowed_private_ref(k))
    clean_urls_full = list(clean_urls)
    if not clean_urls_full and raw_r2_keys:
        clean_urls_full = [f"r2://{bucket}/{rk}" for rk in raw_r2_keys]
    clean_urls = clean_urls_full[:200]

    has_source_prov = bool(raw_r2_keys or clean_urls_full)
    adapter_id = str(rec_map.get("adapter_id") or "").strip()
    parser_version = str(rec_map.get("parser_version") or "").strip()
    if not adapter_id and has_source_prov:
        adapter_id = _infer_legacy_adapter_id(
            rec_map,
            silver_r2_key=silver_r2_key,
            family=family,
        )
    if not parser_version and has_source_prov:
        if is_cluster_index:
            parser_version = CLUSTER_INDEX_PARSER_VERSION
        elif str(rec_map.get("receipt_version") or "").strip() == "silver_receipt.v2":
            parser_version = "silver_receipt.v2"
        else:
            parser_version = "legacy_receipt_v1"

    promoted_sha = str(
        rec_map.get("promoted_from_enclave_sha256")
        or extra_map.get("promoted_from_enclave_sha256")
        or ""
    ).strip()
    remapped_from = str(
        rec_map.get("remapped_from_r2_key") or extra_map.get("remapped_from_r2_key") or ""
    ).strip()
    entity_grain = str(rec_map.get("entity_grain") or "").strip()
    source_trust = str(rec_map.get("source_trust") or extra_map.get("source_trust") or "").strip()

    out_lin: dict[str, Any] = {
        "adapter_id": adapter_id,
        "parser_version": parser_version,
        "raw_r2_key_count": len(raw_r2_keys),
        "raw_r2_keys": raw_r2_keys[:200],
        "raw_r2_keys_truncated": len(raw_r2_keys) > 200,
        "source_urls": clean_urls[:200],
        "entity_grain": entity_grain,
        "source_trust": source_trust,
        "promoted_from_enclave_sha256": promoted_sha,
        "remapped_from_r2_key": remapped_from,
        "raw_input_sha256_count": raw_input_sha256_count,
    }
    if include_full:
        out_lin["raw_r2_keys_full"] = raw_r2_keys
        out_lin["source_urls_full"] = clean_urls_full
        out_lin["source_urls_truncated"] = len(clean_urls_full) > 200
    return out_lin


def _extract_receipt_lineage(
    pq_path: Path,
    *,
    silver_r2_key: str = "",
    family: str = "",
    bucket: str = DEFAULT_RAW_BUCKET,
    visibility: str = "public",
    include_full: bool = False,
) -> dict[str, Any]:
    """Read normalized lineage fields from a sibling ``.sha256.json`` receipt."""
    rec_path = Path(str(pq_path) + ".sha256.json")
    rec: dict[str, Any] = {}
    if rec_path.is_file():
        try:
            loaded = json.loads(rec_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                rec = loaded
        except Exception:
            rec = {}
    eff_key = silver_r2_key or pq_path.name
    eff_family = family or pq_path.parent.name
    return _extract_receipt_lineage_from_dict(
        rec,
        silver_r2_key=eff_key,
        family=eff_family,
        bucket=bucket,
        visibility=visibility,
        include_full=include_full,
    )


def _lineage_entry_from_parts(
    *,
    silver_r2_key: str,
    receipt_r2_key: str,
    family: str,
    lineage: Mapping[str, Any],
) -> dict[str, Any]:
    raw_full = list(lineage.get("raw_r2_keys_full") or lineage.get("raw_r2_keys") or [])
    urls_full = list(lineage.get("source_urls_full") or lineage.get("source_urls") or [])
    eff_count = max(int(lineage.get("raw_r2_key_count") or 0), len(raw_full))
    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": receipt_r2_key,
        "family": family,
        "adapter_id": str(lineage.get("adapter_id") or ""),
        "parser_version": str(lineage.get("parser_version") or ""),
        "raw_r2_key_count": eff_count,
        "raw_r2_keys": raw_full,
        "raw_r2_keys_truncated": len(raw_full) < eff_count,
        "truncated_in_catalog": bool(lineage.get("raw_r2_keys_truncated")) or len(raw_full) > 200,
        "source_urls": urls_full,
        "source_urls_count": len(urls_full),
        "raw_input_sha256_count": int(lineage.get("raw_input_sha256_count") or 0),
        "entity_grain": str(lineage.get("entity_grain") or ""),
        "source_trust": str(lineage.get("source_trust") or ""),
        "promoted_from_enclave_sha256": str(lineage.get("promoted_from_enclave_sha256") or ""),
        "remapped_from_r2_key": str(lineage.get("remapped_from_r2_key") or ""),
    }


def _entry_is_lineage_complete(
    entry: Mapping[str, Any] | None,
    art: Mapping[str, Any],
) -> bool:
    if not isinstance(entry, Mapping):
        return False
    if bool(entry.get("raw_r2_keys_truncated")):
        return False
    raw_keys = entry.get("raw_r2_keys")
    if not isinstance(raw_keys, list):
        return False
    expected = max(
        int(entry.get("raw_r2_key_count") or 0),
        int(art.get("raw_r2_key_count") or 0),
    )
    return len(raw_keys) >= expected


def _hydrate_carried_forward_lineage_entries(
    *,
    family_items: Sequence[tuple[str, Mapping[str, Any]]],
    carried_keys: set[str],
    lineage_entries: dict[str, dict[str, Any]],
    prior_lineage_map: Mapping[str, Mapping[str, Any]],
    existing_objects: Mapping[str, Any],
    client: R2Client | None,
    bucket: str,
    hydrate_workers: int,
    visibility: str,
) -> None:
    """Populate untruncated lineage entries for carried-forward artifacts during ``merge_live``."""
    hydrate_targets: list[tuple[str, str, str, Mapping[str, Any], Mapping[str, Any] | None]] = []
    for fam, f_entry in family_items:
        for art in f_entry.get("artifacts") or []:
            ark = str(art.get("silver_r2_key") or "")
            if not ark or ark not in carried_keys or ark in lineage_entries:
                continue
            rec_key = str(art.get("receipt_r2_key") or f"{ark}.sha256.json").strip()
            prior_entry = prior_lineage_map.get(ark)
            if _entry_is_lineage_complete(prior_entry, art):
                assert prior_entry is not None
                lineage_entries[ark] = dict(prior_entry)
                continue
            art_raw_keys = (
                art.get("raw_r2_keys") if isinstance(art.get("raw_r2_keys"), list) else []
            )
            art_expected = int(art.get("raw_r2_key_count") or 0)
            needs_receipt_hydrate = (
                bool(art.get("raw_r2_keys_truncated"))
                or len(art_raw_keys) < art_expected
                or (prior_entry is not None and bool(prior_entry.get("raw_r2_keys_truncated")))
            )
            if (
                needs_receipt_hydrate
                and client is not None
                and hasattr(client, "stream_verify_object")
            ):
                hydrate_targets.append((fam, ark, rec_key, art, prior_entry))
            elif prior_entry is not None:
                lineage_entries[ark] = dict(prior_entry)
            else:
                lineage_entries[ark] = _lineage_entry_from_parts(
                    silver_r2_key=ark,
                    receipt_r2_key=rec_key,
                    family=fam,
                    lineage=art,
                )

    if not hydrate_targets:
        return

    assert client is not None

    def _hydrate_full_one(
        item: tuple[str, str, str, Mapping[str, Any], Mapping[str, Any] | None],
    ) -> tuple[str, dict[str, Any]]:
        fam_name, ark_key, rec_key, art_ref, prior_entry = item
        rec_obj = existing_objects.get(rec_key) if existing_objects else None
        if existing_objects and rec_obj is None:
            fallback = (
                dict(prior_entry)
                if prior_entry is not None
                else _lineage_entry_from_parts(
                    silver_r2_key=ark_key,
                    receipt_r2_key=rec_key,
                    family=fam_name,
                    lineage=art_ref,
                )
            )
            return ark_key, fallback
        res = client.stream_verify_object(
            rec_key,
            expected_size=rec_obj.size if rec_obj is not None else None,
            expected_etag=rec_obj.etag if rec_obj is not None else None,
            capture_max_bytes=LIVE_RECEIPT_CAPTURE_MAX_BYTES,
        )
        if res.body is None:
            raise RuntimeError(
                f"Live receipt {rec_key} exceeded {LIVE_RECEIPT_CAPTURE_MAX_BYTES} byte "
                f"capture bound (size={res.size})."
            )
        loaded = json.loads(res.body.decode("utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"Live receipt {rec_key} is not a JSON object.")
        rec_pq_sha = str(loaded.get("parquet_sha256") or loaded.get("sha256") or "").strip().lower()
        art_pq_sha = str(art_ref.get("parquet_sha256") or "").strip().lower()
        if rec_pq_sha and art_pq_sha and rec_pq_sha != art_pq_sha:
            raise ValueError(
                f"Live receipt parquet_sha256 mismatch for {ark_key}: "
                f"receipt={rec_pq_sha} != catalog={art_pq_sha}"
            )
        lin = _extract_receipt_lineage_from_dict(
            loaded,
            silver_r2_key=ark_key,
            family=fam_name,
            bucket=bucket,
            visibility=visibility,
            include_full=True,
        )
        entry = _lineage_entry_from_parts(
            silver_r2_key=ark_key,
            receipt_r2_key=rec_key,
            family=fam_name,
            lineage=lin,
        )
        assert_no_private_leaks(entry, label=f"hydrated_lineage:{ark_key}")
        if visibility == "public" and _contains_silver_private(entry):
            raise ValueError(
                f"Refusing public lineage hydration with silver_private leak: {ark_key}"
            )
        return ark_key, entry

    max_w = max(1, min(int(hydrate_workers), len(hydrate_targets)))
    if max_w == 1:
        pairs = [_hydrate_full_one(t) for t in hydrate_targets]
    else:
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            pairs = list(pool.map(_hydrate_full_one, hydrate_targets))
    for ark_key, entry in pairs:
        lineage_entries[ark_key] = entry


def _build_silver_lineage_sidecar(
    entries_by_key: Mapping[str, Mapping[str, Any]],
    *,
    catalog_r2_key: str,
    sidecar_r2_key: str,
    visibility: str = "public",
) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    """Build untruncated ``eavs_silver_lineage.v1`` sidecar document + catalog pointer."""
    ordered = {k: dict(entries_by_key[k]) for k in sorted(entries_by_key)}
    trunc_in_cat = sum(1 for e in ordered.values() if e.get("truncated_in_catalog"))
    doc: dict[str, Any] = {
        "schema_version": "eavs_silver_lineage.v1",
        "catalog_r2_key": catalog_r2_key,
        "generated_at_utc": _utc_now(),
        "visibility": visibility,
        "artifact_count": len(ordered),
        "truncated_in_catalog_count": trunc_in_cat,
        "entries": ordered,
    }
    assert_no_private_leaks(doc, label=sidecar_r2_key)
    raw_bytes = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if visibility == "public" and b"silver_private" in raw_bytes.lower():
        raise ValueError(f"Refusing public lineage sidecar {sidecar_r2_key}: silver_private leak.")
    pointer = {
        "r2_key": sidecar_r2_key,
        "schema_version": "eavs_silver_lineage.v1",
        "artifact_count": len(ordered),
        "truncated_in_catalog_count": trunc_in_cat,
        "bytes": len(raw_bytes),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "md5": hashlib.md5(raw_bytes).hexdigest(),
    }
    return doc, raw_bytes, pointer


def _fetch_live_lineage_entries(
    client: R2Client | None,
    sidecar_key: str,
    pre_manifests: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    if client is None or sidecar_key not in pre_manifests:
        return {}
    if not hasattr(client, "stream_verify_object"):
        return {}
    obj = pre_manifests[sidecar_key]
    res = client.stream_verify_object(
        sidecar_key,
        expected_size=obj.size,
        expected_etag=obj.etag,
        capture_max_bytes=128 * 1024 * 1024,
    )
    if res.body is None:
        return {}
    try:
        loaded = json.loads(res.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    raw_entries = loaded.get("entries") if isinstance(loaded, dict) else None
    if not isinstance(raw_entries, dict):
        return {}
    return {str(k): dict(v) for k, v in raw_entries.items() if isinstance(v, Mapping)}


def _verify_cluster_index_parquet(idx_pq: Path, *, family: str) -> None:
    """Assert merged cluster index fits TABULAR_INDEX_ARROW_SCHEMA with unique keys and no leaks."""
    schema = pq.read_schema(idx_pq)
    if list(schema.names) != list(TABULAR_INDEX_ARROW_SCHEMA.names):
        raise ValueError(
            f"Merged cluster index schema mismatch for {family}: "
            f"{list(schema.names)} != {list(TABULAR_INDEX_ARROW_SCHEMA.names)}"
        )
    df = pd.read_parquet(idx_pq)
    if "silver_r2_key" in df.columns:
        if df["silver_r2_key"].isna().any():
            raise ValueError(f"Merged cluster index for {family} contains null silver_r2_key.")
        keys = df["silver_r2_key"].astype(str).tolist()
        if any(not k.strip() for k in keys) or len(keys) != len(set(keys)):
            raise ValueError(f"Merged cluster index for {family} contains blank or duplicate keys.")
    records = df.to_dict(orient="records")
    assert_no_private_leaks(records, label=f"_{family}_cluster_index.parquet")
    if _contains_silver_private(records):
        raise ValueError(
            f"Merged cluster index for {family} contains restricted silver_private reference."
        )


def _pick_family_readback_artifact(
    artifacts: Sequence[dict[str, Any]],
    *,
    newly_uploaded_keys: set[str],
) -> dict[str, Any] | None:
    """Prefer a newly uploaded Parquet artifact when selecting per-family live readback sample."""
    if not artifacts:
        return None
    for art in artifacts:
        if str(art.get("silver_r2_key") or "") in newly_uploaded_keys:
            return art
    return artifacts[0]


def _merge_live_cluster_indexes(
    silver_v1_root: Path,
    *,
    client: R2Client,
    existing_objects: dict[str, Any],
    staged_keys: set[str],
    staged_base_keys: set[str],
    explicit_prune_keys: set[str],
) -> list[str]:
    """Preserve untouched cluster rows from live ``_<family>_cluster_index.parquet`` files."""
    merged_families: list[str] = []
    for family in ("tabular", "excel", "tar_bundle"):
        fdir = silver_v1_root / family
        if not fdir.is_dir():
            continue
        idx_pq = fdir / f"_{family}_cluster_index.parquet"
        idx_key = f"silver/v1/{family}/_{family}_cluster_index.parquet"
        if idx_key not in existing_objects:
            continue
        if not idx_pq.is_file():
            if any(p.name != idx_pq.name for p in fdir.glob("*.parquet")):
                raise ValueError(
                    f"Cannot merge live cluster index for {family}: staged Parquets exist "
                    f"and {idx_key} is live, but local {idx_pq.name} is missing."
                )
            continue
        with tempfile.TemporaryDirectory() as td:
            live_idx_path = Path(td) / idx_pq.name
            live_obj = existing_objects[idx_key]
            client.download_to_file(
                idx_key,
                live_idx_path,
                expected_size=live_obj.size,
                expected_etag=live_obj.etag,
            )
            live_df = pd.read_parquet(live_idx_path)
        local_df = pd.read_parquet(idx_pq)
        if "silver_r2_key" in live_df.columns:
            live_keys = live_df["silver_r2_key"].astype(str)
            superseded_in_idx = _compute_superseded_live_keys(
                candidate_keys=live_keys.tolist(),
                staged_keys=staged_keys,
                staged_base_keys=staged_base_keys,
            )
            drop_keys = set(staged_keys) | set(superseded_in_idx) | set(explicit_prune_keys)
            kept_live = live_df[~live_keys.isin(drop_keys)].copy()
        else:
            kept_live = live_df.iloc[0:0].copy()
        if kept_live.empty:
            _verify_cluster_index_parquet(idx_pq, family=family)
            continue
        combined = pd.concat([kept_live, local_df], ignore_index=True)
        if "silver_r2_key" in combined.columns:
            combined = combined.drop_duplicates(subset=["silver_r2_key"], keep="last")
            combined = combined.sort_values("silver_r2_key", kind="mergesort").reset_index(
                drop=True
            )
        combined = combined.reindex(columns=list(TABULAR_INDEX_COLUMNS))
        bucket_name = getattr(client, "bucket", DEFAULT_RAW_BUCKET)
        write_silver_parquet(
            combined,
            idx_pq,
            expected_columns=TABULAR_INDEX_COLUMNS,
            arrow_schema=TABULAR_INDEX_ARROW_SCHEMA,
            source_urls=[f"r2://{bucket_name}/manifests/schema_catalog.parquet"],
            entity_grain="voter_aggregate",
            adapter_id=CLUSTER_INDEX_ADAPTER_ID,
            parser_version=CLUSTER_INDEX_PARSER_VERSION,
            silver_r2_key=idx_key,
            extra_meta={
                "family": family,
                "cluster_count": int(len(combined)),
                "source_r2_keys": ["manifests/schema_catalog.parquet"],
            },
        )
        _verify_cluster_index_parquet(idx_pq, family=family)
        merged_families.append(family)
    return merged_families


def _delete_orphan_keys(
    client: R2Client,
    orphan_keys: Sequence[str],
    *,
    workers: int,
    label: str,
) -> list[str]:
    """Delete post-commit orphan keys concurrently under the client's rate limiter."""
    keys = sorted(orphan_keys)
    if not keys:
        return []
    total = len(keys)
    max_w = max(1, min(int(workers), total))
    done = 0
    if max_w == 1:
        for key in keys:
            client.delete_object(key)
            done += 1
            if done == 1 or done % 200 == 0 or done == total:
                print(f"[{label}] pruned {done}/{total}", flush=True)
        return keys
    with ThreadPoolExecutor(max_workers=max_w) as pool:
        futs = [pool.submit(client.delete_object, key) for key in keys]
        for fut in as_completed(futs):
            fut.result()
            done += 1
            if done == 1 or done % 200 == 0 or done == total:
                print(f"[{label}] pruned {done}/{total}", flush=True)
    return keys


def _compute_orphan_keys(
    *,
    existing_objects: dict[str, Any],
    expected_keys: set[str],
    superseded_keys: set[str],
    explicit_prune_keys: set[str],
    merge_live: bool,
    prune_orphans: bool,
) -> list[str]:
    """Compute sorted orphan R2 keys eligible for deletion strictly post-commit."""
    candidates: set[str] = set()
    for key in explicit_prune_keys:
        if key in existing_objects and key not in expected_keys:
            candidates.add(key)
        if key.endswith(".parquet"):
            rec = f"{key}.sha256.json"
            if rec in existing_objects and rec not in expected_keys:
                candidates.add(rec)
    if prune_orphans:
        for superseded in superseded_keys:
            if superseded in existing_objects and superseded not in expected_keys:
                candidates.add(superseded)
            if superseded.endswith(".parquet"):
                rec = f"{superseded}.sha256.json"
                if rec in existing_objects and rec not in expected_keys:
                    candidates.add(rec)
        if not merge_live:
            candidates |= set(existing_objects.keys()) - expected_keys
    return sorted(candidates)


def _assert_live_catalog_unchanged(
    *,
    client: R2Client,
    s3_adapter: Any | None,
    catalog_key: str,
    prior_etag: str | None,
) -> None:
    """Abort before mutating supporting manifests if live ``catalog_key`` drifted."""
    if s3_adapter is not None:
        try:
            raw_cur = s3_adapter.head_object(catalog_key).get("etag")
            cur_s3_etag = str(raw_cur).strip() or None if raw_cur is not None else None
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-OBJECT-MISSING" or "CATALOG-OBJECT-MISSING" in str(exc):
                cur_s3_etag = None
            else:
                raise
        if cur_s3_etag != prior_etag:
            raise RuntimeError(
                f"Concurrent S3 CAS conflict detected on {catalog_key} "
                f"(expected etag={prior_etag!r}, found {cur_s3_etag!r})."
            )
        return
    mid_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    cur_etag = (
        _normalize_etag(mid_manifests[catalog_key].etag) if catalog_key in mid_manifests else None
    )
    if cur_etag != _normalize_etag(prior_etag):
        raise RuntimeError(
            f"Concurrent modification detected on {catalog_key}: "
            f"expected etag={prior_etag!r}, found {cur_etag!r}"
        )


def _commit_catalog_manifest(
    *,
    client: R2Client,
    s3_adapter: Any | None,
    catalog_key: str,
    catalog: dict[str, Any],
    prior_etag: str | None,
    prior_catalog_bytes: bytes | None,
    pre_manifests: dict[str, Any],
    label: str,
) -> tuple[str, str, str | None, bytes, str]:
    """Archive prior live catalog (if any), write immutable snapshot, and commit live pointer."""
    assert_no_private_leaks(catalog, label=label)
    catalog_bytes = (json.dumps(catalog, indent=2, sort_keys=True) + "\n").encode("utf-8")
    cat_sha = hashlib.sha256(catalog_bytes).hexdigest()
    cat_md5 = hashlib.md5(catalog_bytes).hexdigest()
    catalog_stem = Path(catalog_key).stem
    snapshot_key = f"manifests/snapshots/{catalog_stem}.{_utc_compact()}.json"
    if snapshot_key in pre_manifests:
        snapshot_key = f"manifests/snapshots/{catalog_stem}.{_utc_compact()}.{cat_sha[:8]}.json"

    has_prior_live = (
        prior_catalog_bytes is not None or prior_etag is not None or catalog_key in pre_manifests
    )
    prior_snapshot_key: str | None = None
    prior_bytes: bytes | None = prior_catalog_bytes
    if has_prior_live and prior_bytes is None:
        res = client.stream_verify_object(catalog_key, capture_max_bytes=50 * 1024 * 1024)
        if res.body is None:
            raise RuntimeError(f"Live catalog {catalog_key} exceeded 50 MiB capture bound.")
        prior_bytes = res.body

    if prior_bytes is not None:
        prior_sha = hashlib.sha256(prior_bytes).hexdigest()
        prior_tag = (_normalize_etag(prior_etag) or prior_sha)[:8]
        prior_snapshot_key = (
            f"manifests/snapshots/{catalog_stem}.prior.{prior_tag}.{_utc_compact()}.json"
        )
        if prior_snapshot_key in pre_manifests:
            prior_snapshot_key = (
                f"manifests/snapshots/{catalog_stem}.prior.{prior_tag}."
                f"{_utc_compact()}.{prior_sha[:8]}.json"
            )

    if s3_adapter is not None:
        if prior_snapshot_key is not None and prior_bytes is not None:
            try:
                s3_adapter.put_bytes(
                    prior_snapshot_key,
                    prior_bytes,
                    content_type="application/json",
                    if_none_match=True,
                )
            except Exception as exc:
                err_code = getattr(exc, "code", None)
                if err_code == "CATALOG-REMOTE-CONFLICT" or "CATALOG-REMOTE-CONFLICT" in str(exc):
                    prior_sha = hashlib.sha256(prior_bytes).hexdigest()
                    prior_tag = (_normalize_etag(prior_etag) or prior_sha)[:8]
                    prior_snapshot_key = (
                        f"manifests/snapshots/{catalog_stem}.prior.{prior_tag}."
                        f"{_utc_compact()}.{prior_sha[:8]}.json"
                    )
                    s3_adapter.put_bytes(
                        prior_snapshot_key,
                        prior_bytes,
                        content_type="application/json",
                        if_none_match=True,
                    )
                else:
                    raise
        try:
            s3_adapter.put_bytes(
                snapshot_key,
                catalog_bytes,
                content_type="application/json",
                if_none_match=True,
            )
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-REMOTE-CONFLICT" or "CATALOG-REMOTE-CONFLICT" in str(exc):
                snapshot_key = (
                    f"manifests/snapshots/{catalog_stem}.{_utc_compact()}.{cat_sha[:8]}.json"
                )
                s3_adapter.put_bytes(
                    snapshot_key,
                    catalog_bytes,
                    content_type="application/json",
                    if_none_match=True,
                )
            else:
                raise
        try:
            if prior_etag is not None:
                s3_adapter.put_bytes(
                    catalog_key,
                    catalog_bytes,
                    content_type="application/json",
                    if_match=prior_etag,
                )
            else:
                s3_adapter.put_bytes(
                    catalog_key,
                    catalog_bytes,
                    content_type="application/json",
                    if_none_match=True,
                )
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-REMOTE-CONFLICT" or "CATALOG-REMOTE-CONFLICT" in str(exc):
                raise RuntimeError(
                    f"Concurrent S3 CAS conflict detected on {catalog_key} "
                    f"(expected etag={prior_etag!r})."
                ) from exc
            raise
        readback = client.stream_verify_object(
            catalog_key,
            expected_size=len(catalog_bytes),
            expected_etag=cat_md5,
        )
        if readback.sha256 != cat_sha:
            raise RuntimeError(
                f"Live catalog readback SHA-256 mismatch for {catalog_key}: "
                f"{readback.sha256} != {cat_sha}"
            )
        return "s3_cas", snapshot_key, prior_snapshot_key, catalog_bytes, cat_md5

    # Mode B: REST v4 immutable snapshots + pre-write ETag guard (never send fake If-Match).
    if prior_snapshot_key is not None and prior_bytes is not None:
        client.put_bytes(prior_snapshot_key, prior_bytes, content_type="application/json")
    client.put_json(snapshot_key, catalog)
    mid_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    cur_etag = (
        _normalize_etag(mid_manifests[catalog_key].etag) if catalog_key in mid_manifests else None
    )
    if cur_etag != _normalize_etag(prior_etag):
        raise RuntimeError(
            f"Concurrent modification detected on {catalog_key}: "
            f"expected etag={prior_etag!r}, found {cur_etag!r}"
        )
    written_bytes = client.put_json(catalog_key, catalog)
    written_sha = hashlib.sha256(written_bytes).hexdigest()
    written_md5 = hashlib.md5(written_bytes).hexdigest()
    post_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    verify_etag_and_size(
        key=catalog_key,
        expected_size=len(written_bytes),
        actual_size=post_manifests[catalog_key].size,
        expected_etag=post_manifests[catalog_key].etag,
        actual_md5=written_md5,
    )
    readback = client.stream_verify_object(
        catalog_key,
        expected_size=len(written_bytes),
        expected_etag=written_md5,
    )
    if readback.sha256 != written_sha:
        raise RuntimeError(
            f"Live catalog readback SHA-256 mismatch for {catalog_key}: "
            f"{readback.sha256} != {written_sha}"
        )
    return (
        "rest_v4_snapshot_etag_guard",
        snapshot_key,
        prior_snapshot_key,
        written_bytes,
        written_md5,
    )


def _has_odcs_family_parquets(silver_v1_root: Path) -> bool:
    for target in SILVER_FAMILY_TARGETS:
        subdir = silver_v1_root / target.subdir
        if subdir.is_dir() and any(
            p.is_file() and not p.name.startswith("_") for p in subdir.glob(target.file_glob)
        ):
            return True
    return False


def _write_table_shards(
    src_path: Path,
    *,
    stem_dir: Path,
    base_stem: str,
    n_shards: int,
    batch_size: int,
) -> list[tuple[Path, int]]:
    """Stream ``src_path`` into ``n_shards`` temporary ZSTD Parquet files with exact row counts."""
    pf = pq.ParquetFile(src_path)
    total_rows = int(pf.metadata.num_rows)
    schema = pf.schema_arrow
    if total_rows <= 0 or n_shards < 2:
        return []
    rows_per_shard = max(1, math.ceil(total_rows / n_shards))
    created: list[tuple[Path, int]] = []
    shard_idx = 0
    written_in_shard = 0
    writer: pq.ParquetWriter | None = None
    cur_path: Path | None = None

    def _open_next() -> None:
        nonlocal shard_idx, written_in_shard, writer, cur_path
        if writer is not None:
            writer.close()
            assert cur_path is not None
            created.append((cur_path, written_in_shard))
            shard_idx += 1
        cur_path = stem_dir / f"{base_stem}__part{shard_idx:03d}.parquet.tmp"
        writer = pq.ParquetWriter(
            cur_path,
            schema,
            compression="zstd",
            compression_level=6,
            use_dictionary=True,
        )
        written_in_shard = 0

    try:
        _open_next()
        for batch in pf.iter_batches(batch_size=batch_size):
            offset = 0
            b_len = batch.num_rows
            while offset < b_len:
                assert writer is not None
                room = rows_per_shard - written_in_shard
                if room <= 0 and shard_idx + 1 < n_shards:
                    _open_next()
                    room = rows_per_shard
                take = b_len - offset if shard_idx + 1 >= n_shards else min(b_len - offset, room)
                sub = batch.slice(offset, take)
                writer.write_table(pa.Table.from_batches([sub], schema=schema))
                written_in_shard += take
                offset += take
        if writer is not None:
            writer.close()
            assert cur_path is not None
            created.append((cur_path, written_in_shard))
    except Exception:
        if writer is not None:
            writer.close()
        for tmp_p, _ in created:
            tmp_p.unlink(missing_ok=True)
        if cur_path is not None:
            cur_path.unlink(missing_ok=True)
        raise

    if sum(n for _, n in created) != total_rows:
        for tmp_p, _ in created:
            tmp_p.unlink(missing_ok=True)
        raise RuntimeError(
            f"Shard row-count mismatch for {src_path.name}: "
            f"{sum(n for _, n in created)} != {total_rows}"
        )
    return created


def shard_oversized_parquets(
    root: Path,
    *,
    max_bytes: int = DEFAULT_SHARD_MAX_BYTES,
    target_bytes: int = DEFAULT_SHARD_TARGET_BYTES,
) -> dict[str, Any]:
    """Losslessly shard any Silver Parquet above ``max_bytes`` into standalone ZSTD shards.

    Preserves exact Arrow schemas, exact total row counts, and `.sha256.json` provenance
    receipts (including ``enclave_classification``) so every uploaded Parquet stays safely
    below Cloudflare R2 REST API v4's single-PUT ceiling with single-part MD5 verification.
    """
    sharded: list[dict[str, Any]] = []
    for pq_path in sorted(root.rglob("*.parquet")):
        if pq_path.name.startswith("_"):
            continue
        orig_sz = pq_path.stat().st_size
        if orig_sz <= max_bytes:
            continue
        pf = pq.ParquetFile(pq_path)
        orig_rows = int(pf.metadata.num_rows)
        if orig_rows < 2:
            continue

        rel = pq_path.relative_to(root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        batch_size = 4_096 if family == "geojson" else 65_536
        n_shards = max(2, math.ceil(orig_sz / max(target_bytes, 1)))

        created: list[tuple[Path, int]] = []
        for _attempt in range(5):
            created = _write_table_shards(
                pq_path,
                stem_dir=pq_path.parent,
                base_stem=pq_path.stem,
                n_shards=n_shards,
                batch_size=batch_size,
            )
            max_shard_sz = max(p.stat().st_size for p, _ in created)
            if max_shard_sz <= max_bytes or n_shards >= orig_rows:
                break
            for tmp_p, _ in created:
                tmp_p.unlink(missing_ok=True)
            scale = math.ceil(max_shard_sz / max(target_bytes, 1))
            n_shards = min(orig_rows, max(n_shards + 1, n_shards * max(scale, 2)))
        else:
            max_shard_sz = max(p.stat().st_size for p, _ in created)
            if max_shard_sz > max_bytes:
                for tmp_p, _ in created:
                    tmp_p.unlink(missing_ok=True)
                raise RuntimeError(
                    f"Unable to shard {rel} below {max_bytes} bytes "
                    f"(max shard {max_shard_sz} bytes after {n_shards} shards)"
                )

        orig_rec_path = Path(str(pq_path) + ".sha256.json")
        orig_rec = (
            json.loads(orig_rec_path.read_text(encoding="utf-8"))
            if orig_rec_path.is_file()
            else None
        )
        final_shards: list[dict[str, Any]] = []
        shard_count = len(created)
        for idx, (tmp_p, shard_rows) in enumerate(created):
            final_p = pq_path.parent / f"{pq_path.stem}__part{idx:03d}.parquet"
            tmp_p.replace(final_p)
            sha_hex, md5_hex, sz = sha256_and_md5_file(final_p)
            if orig_rec is not None:
                rec = json.loads(json.dumps(orig_rec))
                for k in ("local_path", "output_path", "parquet_path", "stage_dir"):
                    rec.pop(k, None)
                rec["artifact"] = final_p.name
                rec["bytes"] = int(sz)
                rec["size_bytes"] = int(sz)
                rec["sha256"] = sha_hex
                rec["parquet_sha256"] = sha_hex
                rec["md5"] = md5_hex
                rec["rows"] = int(shard_rows)
                if "row_count" in rec:
                    rec["row_count"] = int(shard_rows)
                rec["generated_at_utc"] = _utc_now()
                if "silver_r2_key" in rec and isinstance(rec["silver_r2_key"], str):
                    prefix = rec["silver_r2_key"].rsplit("/", 1)[0]
                    rec["silver_r2_key"] = f"{prefix}/{final_p.name}"
                extra = dict(rec.get("extra_meta") or {})
                extra["sharded_from"] = pq_path.name
                extra["shard_index"] = idx
                extra["shard_count"] = shard_count
                rec["extra_meta"] = extra
                assert_no_private_leaks(rec, label=f"{final_p.name}.sha256.json")
                Path(str(final_p) + ".sha256.json").write_text(
                    json.dumps(rec, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
            final_shards.append(
                {
                    "name": final_p.name,
                    "bytes": int(sz),
                    "rows": int(shard_rows),
                    "sha256": sha_hex,
                }
            )

        pq_path.unlink()
        orig_rec_path.unlink(missing_ok=True)
        sharded.append(
            {
                "original_rel": rel,
                "original_bytes": int(orig_sz),
                "original_rows": int(orig_rows),
                "shard_count": shard_count,
                "shards": final_shards,
            }
        )
    return {
        "sharded_source_count": len(sharded),
        "total_shards_written": sum(s["shard_count"] for s in sharded),
        "sharded_files": sharded,
    }


def rebuild_cluster_indexes(
    silver_v1_root: Path,
    *,
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, int]:
    """Rebuild clean ``_<family>_cluster_index.parquet`` files matching exact disk Parquets."""
    rebuilt: dict[str, int] = {}
    for family in ("tabular", "excel", "tar_bundle"):
        fdir = silver_v1_root / family
        if not fdir.is_dir():
            continue
        rows: list[dict[str, Any]] = []
        for pq_path in sorted(fdir.glob("*.parquet")):
            if pq_path.name.startswith("_"):
                continue
            sha_hex, _, sz = sha256_and_md5_file(pq_path)
            meta = pq.read_metadata(pq_path)
            cols = list(pq.read_schema(pq_path).names)
            rec_path = Path(str(pq_path) + ".sha256.json")
            rec = json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.is_file() else {}
            extra = rec.get("extra_meta") or {}
            raw_shas = rec.get("raw_sha256")
            src_keys = sorted(raw_shas.keys()) if isinstance(raw_shas, dict) else []
            grp = str(extra.get("source_group") or pq_path.stem.split("__", 1)[0])
            sig = str(
                extra.get("header_sig")
                or canonical_header_sig(
                    [
                        c
                        for c in cols
                        if not c.startswith("_source_")
                        and c
                        not in {
                            "source_r2_key",
                            "source_sha256",
                            "source_sheet",
                            "source_bundle_key",
                            "source_member",
                            "source_cols_json",
                        }
                    ]
                )
            )
            rows.append(
                {
                    "silver_r2_key": f"silver/v1/{family}/{pq_path.name}",
                    "family": family,
                    "source_group": grp,
                    "header_sig": sig,
                    "source_file_count": int(extra.get("source_file_count") or len(src_keys) or 1),
                    "row_count": int(meta.num_rows),
                    "col_count": int(meta.num_columns),
                    "subtotals_dropped": int(extra.get("subtotals_dropped") or 0),
                    "parquet_bytes": int(sz),
                    "parquet_sha256": sha_hex,
                    "columns_json": json.dumps(cols),
                    "source_r2_keys_json": json.dumps(src_keys),
                }
            )
        idx_pq = fdir / f"_{family}_cluster_index.parquet"
        idx_rec = Path(str(idx_pq) + ".sha256.json")
        if rows:
            idx_df = pd.DataFrame(rows, columns=list(TABULAR_INDEX_COLUMNS))
            write_silver_parquet(
                idx_df,
                idx_pq,
                expected_columns=TABULAR_INDEX_COLUMNS,
                arrow_schema=TABULAR_INDEX_ARROW_SCHEMA,
                source_urls=[f"r2://{bucket}/manifests/schema_catalog.parquet"],
                entity_grain="voter_aggregate",
                adapter_id=CLUSTER_INDEX_ADAPTER_ID,
                parser_version=CLUSTER_INDEX_PARSER_VERSION,
                silver_r2_key=f"silver/v1/{family}/_{family}_cluster_index.parquet",
                extra_meta={
                    "family": family,
                    "cluster_count": len(rows),
                    "source_r2_keys": ["manifests/schema_catalog.parquet"],
                },
            )
            _verify_cluster_index_parquet(idx_pq, family=family)
            rebuilt[family] = len(rows)
        else:
            idx_pq.unlink(missing_ok=True)
            idx_rec.unlink(missing_ok=True)
            rebuilt[family] = 0
    return rebuilt


def sanitize_receipt_payload(
    rec_path: Path,
    silver_r2_key: str,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    expected_md5: str | None = None,
) -> dict[str, Any]:
    """Strip local paths, assert receipt checksums match disk Parquet, and check zero leaks."""
    payload = json.loads(rec_path.read_text(encoding="utf-8"))
    for k in ("local_path", "output_path", "parquet_path", "stage_dir"):
        payload.pop(k, None)
    payload["silver_r2_key"] = silver_r2_key
    if expected_sha256 is not None:
        for field in ("parquet_sha256", "sha256"):
            if field in payload and str(payload[field]).lower() != expected_sha256.lower():
                raise ValueError(
                    f"Receipt {field} mismatch for {silver_r2_key}: "
                    f"{payload[field]} != {expected_sha256}"
                )
    if expected_size is not None:
        for field in ("size_bytes", "bytes", "parquet_bytes"):
            if field in payload and int(payload[field]) != expected_size:
                raise ValueError(
                    f"Receipt {field} mismatch for {silver_r2_key}: "
                    f"{payload[field]} != {expected_size}"
                )
    if expected_md5 is not None and "md5" in payload:
        if str(payload["md5"]).lower() != expected_md5.lower():
            raise ValueError(
                f"Receipt md5 mismatch for {silver_r2_key}: {payload['md5']} != {expected_md5}"
            )
    assert_no_private_leaks(payload, label=f"{silver_r2_key}.sha256.json")
    return payload


def build_final_silver_catalog(
    silver_v1_root: Path,
    *,
    schema_catalog_path: Path,
    audit_receipt: dict[str, Any],
    odcs_receipt: dict[str, Any] | None = None,
    pre_normalized_parquets: dict[str, Any] | None = None,
    wave_catalogs: Sequence[Path] = (),
    bucket: str = DEFAULT_RAW_BUCKET,
    lineage_entries_out: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble leak-free ``silver_catalog.v1.json`` directly from verified disk artifacts."""
    sc_sha, sc_md5, sc_bytes = sha256_and_md5_file(schema_catalog_path)
    sc_df = pd.read_parquet(schema_catalog_path)
    route_counts = {str(k): int(v) for k, v in sc_df["route"].value_counts().items()}

    wave_meta: dict[str, Any] = {}
    for wp in wave_catalogs:
        if wp.is_file():
            doc = json.loads(wp.read_text(encoding="utf-8"))
            for sec in ("families", "derived_families"):
                for fam, frep in (doc.get(sec) or {}).items():
                    wave_meta[fam] = {k: v for k, v in frep.items() if k != "artifacts"}

    families: dict[str, dict[str, Any]] = {}
    derived_families: dict[str, dict[str, Any]] = {}
    lineage_entries: dict[str, dict[str, Any]] = {}
    total_parquets = 0
    total_rows = 0
    total_bytes = 0
    derived_parquets = 0
    derived_rows = 0
    derived_bytes = 0

    for pq_path in sorted(silver_v1_root.rglob("*.parquet")):
        rel = pq_path.relative_to(silver_v1_root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        silver_key = f"silver/v1/{rel}"
        sha_hex, md5_hex, sz = sha256_and_md5_file(pq_path)
        meta = pq.read_metadata(pq_path)

        is_derived = family in DERIVED_FAMILY_NAMES
        target_map = derived_families if is_derived else families
        f_entry = target_map.setdefault(
            family,
            {
                "parquet_count": 0,
                "row_count": 0,
                "parquet_bytes": 0,
                "artifacts": [],
            },
        )
        f_entry["parquet_count"] += 1
        f_entry["row_count"] += int(meta.num_rows)
        f_entry["parquet_bytes"] += int(sz)
        lineage = _extract_receipt_lineage(
            pq_path,
            silver_r2_key=silver_key,
            family=family,
            bucket=bucket,
            visibility="public",
            include_full=True,
        )
        lineage_entries[silver_key] = _lineage_entry_from_parts(
            silver_r2_key=silver_key,
            receipt_r2_key=f"{silver_key}.sha256.json",
            family=family,
            lineage=lineage,
        )
        art_entry = {
            "silver_r2_key": silver_key,
            "receipt_r2_key": f"{silver_key}.sha256.json",
            "adapter_id": lineage["adapter_id"],
            "parser_version": lineage["parser_version"],
            "raw_r2_key_count": lineage["raw_r2_key_count"],
            "raw_r2_keys": lineage["raw_r2_keys"],
            "raw_r2_keys_truncated": lineage["raw_r2_keys_truncated"],
            "source_urls": lineage["source_urls"],
            "entity_grain": lineage["entity_grain"],
            "source_trust": lineage["source_trust"],
            "promoted_from_enclave_sha256": lineage["promoted_from_enclave_sha256"],
            "remapped_from_r2_key": lineage["remapped_from_r2_key"],
            "raw_input_sha256_count": lineage["raw_input_sha256_count"],
            "parquet_bytes": int(sz),
            "parquet_sha256": sha_hex,
            "parquet_md5": md5_hex,
            "row_count": int(meta.num_rows),
            "col_count": int(meta.num_columns),
        }
        assert_no_private_leaks(art_entry, label=f"catalog:{silver_key}")
        f_entry["artifacts"].append(art_entry)
        total_parquets += 1
        total_rows += int(meta.num_rows)
        total_bytes += int(sz)
        if is_derived:
            derived_parquets += 1
            derived_rows += int(meta.num_rows)
            derived_bytes += int(sz)

    for fam, winfo in wave_meta.items():
        if fam == "sqlite":
            if "tabular" in families:
                runners = families["tabular"].setdefault("pipeline_stats_by_runner", {})
                runners["sqlite"] = winfo
            continue
        target = "pdf_reports" if fam == "pdf_report" else fam
        if target in families:
            families[target]["pipeline_stats"] = winfo
        elif target in derived_families:
            derived_families[target]["pipeline_stats"] = winfo

    catalog = {
        "schema_version": "eavs_silver_catalog.v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "schema_catalog": {
            "r2_key": "manifests/schema_catalog.parquet",
            "bytes": int(sc_bytes),
            "sha256": sc_sha,
            "md5": sc_md5,
            "row_count": int(len(sc_df)),
            "route_counts": dict(sorted(route_counts.items())),
        },
        "pre_pin_blind_audit": {
            "verdict": audit_receipt["verdict"],
            "parquets_audited": int(audit_receipt["parquets_audited"]),
            "p0_failure_count": int(audit_receipt["p0_failure_count"]),
            "p1_warning_count": int(audit_receipt["p1_warning_count"]),
            "p1_warning_counts_by_gate": audit_receipt.get("p1_warning_counts_by_gate") or {},
            "seed": int(audit_receipt.get("seed") or 42),
            "blind_sample_size": int(audit_receipt.get("blind_sample_size") or 0),
        },
        "summary": {
            "total_silver_parquets": total_parquets,
            "total_silver_rows": total_rows,
            "total_silver_bytes": total_bytes,
            "families": sorted(families.keys()),
            "derived_families": sorted(derived_families.keys()),
            "derived_silver_parquets": derived_parquets,
            "derived_silver_rows": derived_rows,
            "derived_silver_bytes": derived_bytes,
        },
        "families": dict(sorted(families.items())),
        "derived_families": dict(sorted(derived_families.items())),
    }
    if odcs_receipt is not None:
        catalog["silver_odcs_quality_gate"] = {
            "verdict": str(odcs_receipt.get("verdict") or ""),
            "engine": str(odcs_receipt.get("engine") or ""),
            "targets_checked": int(odcs_receipt.get("targets_checked") or 0),
            "passed_rule_count": int(odcs_receipt.get("passed_rule_count") or 0),
            "failed_rule_count": int(odcs_receipt.get("failed_rule_count") or 0),
            "ddk_conformance_decision": str(
                (odcs_receipt.get("ddk_conformance") or {}).get("decision") or ""
            ),
        }
    if pre_normalized_parquets is not None:
        validated_pre = _validate_pre_normalized_payload(
            pre_normalized_parquets, label="silver_catalog.pre_normalized_parquets"
        )
        catalog["pre_normalized_parquets"] = validated_pre
        catalog["summary"]["pre_normalized_parquet_count"] = int(
            validated_pre["summary"]["admitted_count"]
        )
        catalog["summary"]["pre_normalized_row_count"] = int(
            validated_pre["summary"]["admitted_rows"]
        )
        catalog["summary"]["pre_normalized_bytes"] = int(validated_pre["summary"]["admitted_bytes"])
    catalog["summary"]["provenance_coverage"] = compute_catalog_provenance_coverage(catalog)
    _, _, lineage_pointer = _build_silver_lineage_sidecar(
        lineage_entries,
        catalog_r2_key="manifests/silver_catalog.v1.json",
        sidecar_r2_key="manifests/silver_lineage.v1.json",
        visibility="public",
    )
    catalog["lineage_sidecar"] = lineage_pointer
    if lineage_entries_out is not None:
        lineage_entries_out.clear()
        lineage_entries_out.update(lineage_entries)
    assert_no_private_leaks(catalog, label="silver_catalog.v1.json")
    return catalog


def _stage_dry_run_silver_tree(src_root: Path, dst_root: Path) -> None:
    """Mirror ``src_root`` into a temp directory without allowing mutation of source files.

    Cluster index Parquets (and their receipts) are copied so simulated index merges can
    overwrite them freely; all other files are symlinked (falling back to copy on OS error)
    so dry-run merge simulations stay lightweight on large Silver trees.
    """
    dst_root.mkdir(parents=True, exist_ok=True)
    for src_path in sorted(src_root.rglob("*")):
        rel = src_path.relative_to(src_root)
        dst_path = dst_root / rel
        if src_path.is_dir():
            dst_path.mkdir(parents=True, exist_ok=True)
            continue
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        is_cluster_idx = src_path.name.startswith("_") and (
            src_path.name.endswith("_cluster_index.parquet")
            or src_path.name.endswith("_cluster_index.parquet.sha256.json")
        )
        if is_cluster_idx:
            shutil.copy2(src_path, dst_path)
            continue
        try:
            dst_path.symlink_to(src_path.resolve())
        except OSError:
            shutil.copy2(src_path, dst_path)


def _build_catalog_with_optional_live_merge(
    *,
    effective_root: Path,
    schema_catalog_path: Path,
    audit_for_catalog: dict[str, Any],
    odcs_receipt: dict[str, Any] | None,
    pre_normalized_payload: dict[str, Any] | None,
    wave_catalogs: Sequence[Path],
    bucket: str,
    release_ordinal: int,
    merge_live: bool,
    live_catalog: dict[str, Any] | None,
    existing_objects: dict[str, Any],
    staged_keys: set[str],
    staged_base_keys: set[str],
    explicit_prune_keys: set[str],
    pre_manifests: Mapping[str, Any],
    lineage_key: str,
    client: R2Client,
    workers: int,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[str]]:
    """Build catalog + lineage map, optionally carrying forward verified live state (read-only)."""
    effective_pre_normalized = pre_normalized_payload
    if (
        effective_pre_normalized is None
        and merge_live
        and isinstance(live_catalog, Mapping)
        and live_catalog.get("pre_normalized_parquets") is not None
    ):
        effective_pre_normalized = _validate_pre_normalized_payload(
            live_catalog["pre_normalized_parquets"],
            label="live_catalog.pre_normalized_parquets",
        )

    lineage_entries: dict[str, dict[str, Any]] = {}
    catalog = build_final_silver_catalog(
        effective_root,
        schema_catalog_path=schema_catalog_path,
        audit_receipt=audit_for_catalog,
        odcs_receipt=odcs_receipt,
        pre_normalized_parquets=effective_pre_normalized,
        wave_catalogs=wave_catalogs,
        bucket=bucket,
        lineage_entries_out=lineage_entries,
    )
    catalog["release_ordinal"] = release_ordinal
    carried_forward_keys: list[str] = []
    if merge_live:
        carried_forward_keys = _merge_live_catalog_entries(
            catalog,
            live_catalog=live_catalog,
            existing_objects=existing_objects,
            staged_keys=staged_keys,
            staged_base_keys=staged_base_keys,
            explicit_prune_keys=explicit_prune_keys,
            client=client,
            bucket=bucket,
            hydrate_workers=workers,
            visibility="public",
        )
        prior_lineage_map = _fetch_live_lineage_entries(client, lineage_key, pre_manifests)
        _hydrate_carried_forward_lineage_entries(
            family_items=list(_iter_catalog_family_entries(catalog)),
            carried_keys=set(carried_forward_keys),
            lineage_entries=lineage_entries,
            prior_lineage_map=prior_lineage_map,
            existing_objects=existing_objects,
            client=client,
            bucket=bucket,
            hydrate_workers=workers,
            visibility="public",
        )
    return catalog, lineage_entries, carried_forward_keys


def publish_silver_release(
    *,
    silver_v1_root: Path,
    schema_catalog_path: Path,
    audit_receipt_path: Path | None = None,
    audit_json_path: Path | None = None,
    out_catalog_path: Path,
    client: R2Client,
    invalid_audit_path: Path | None = None,
    pre_normalized_index_path: Path | None = None,
    wave_catalogs: Sequence[Path] = (),
    workers: int = 4,
    dry_run: bool = False,
    auto_shard: bool = True,
    auto_rebuild_indexes: bool = True,
    run_odcs_gate: bool = True,
    merge_live: bool = False,
    prune_orphans: bool = False,
    prune_keys_file: Path | None = None,
    require_s3_cas: bool = False,
    env_file: Path | None = None,
    s3_endpoint_url: str | None = None,
    require_documented_provenance: bool | None = None,
) -> dict[str, Any]:
    """Gate on inline audit + ODCS quality gate, upload Silver Parquets + snapshot/CAS catalog."""
    if not dry_run and require_documented_provenance is False:
        raise ValueError("Refusing live Silver publish with require_documented_provenance=False.")
    enforce_provenance = (
        True
        if not dry_run
        else (
            pre_normalized_index_path is not None
            if require_documented_provenance is None
            else bool(require_documented_provenance)
        )
    )
    audit_require_prov: bool | None = True if enforce_provenance else require_documented_provenance
    catalog_key = "manifests/silver_catalog.v1.json"
    bucket = getattr(client, "bucket", DEFAULT_RAW_BUCKET)
    account_id = getattr(client, "account_id", DEFAULT_ACCOUNT_ID)

    # 1. Optional external audit receipt pre-check (preserved negative-control order).
    external_audit: dict[str, Any] | None = None
    if audit_receipt_path is not None:
        external_audit = json.loads(audit_receipt_path.read_text(encoding="utf-8"))
        if (
            external_audit.get("verdict") != "PASS"
            or int(external_audit.get("p0_failure_count", 1)) != 0
        ):
            raise ValueError(
                "Refusing to publish Silver release: "
                f"audit verdict={external_audit.get('verdict')!r}, "
                f"p0_failure_count={external_audit.get('p0_failure_count')!r}"
            )

    # 2. schema_catalog.parquet private leak guard (preserved negative-control order).
    sc_leaks = check_schema_catalog_no_leaks(schema_catalog_path)
    if sc_leaks:
        raise ValueError(
            f"Refusing to publish schema_catalog.parquet with private leaks: {sc_leaks[:3]}"
        )

    # 2b. Validate optional prune-keys & pre-normalized index BEFORE mutating disk.
    explicit_prune_keys = _load_prune_keys_file(prune_keys_file, allowed_prefix="silver/v1/")
    pre_normalized_payload: dict[str, Any] | None = (
        _load_and_validate_pre_normalized_index(pre_normalized_index_path)
        if pre_normalized_index_path is not None
        else None
    )

    # Simulate dry-run --merge-live in an isolated temp directory so silver_v1_root
    # is never mutated and zero R2 writes/deletes are performed.
    lineage_key = "manifests/silver_lineage.v1.json"
    with contextlib.ExitStack() as stack:
        effective_root = silver_v1_root
        if dry_run and merge_live:
            sim_td = stack.enter_context(
                tempfile.TemporaryDirectory(prefix="silver_dry_run_merge_")
            )
            effective_root = Path(sim_td) / "silver_v1"
            _stage_dry_run_silver_tree(silver_v1_root, effective_root)

        # 3. Auto-shard oversized Parquets and rebuild family cluster indexes.
        sharding_report: dict[str, Any] = {
            "sharded_source_count": 0,
            "total_shards_written": 0,
            "sharded_files": [],
        }
        if auto_shard:
            sharding_report = shard_oversized_parquets(effective_root)
        rebuilt: dict[str, int] = {}
        if auto_rebuild_indexes:
            rebuilt = rebuild_cluster_indexes(effective_root, bucket=bucket)

        # 4. Inline visibility-aware blind audit.
        inline_audit = _call_audit_silver_directory(
            effective_root,
            schema_catalog_path=schema_catalog_path,
            audit_json_path=audit_json_path,
            visibility="public",
            require_receipts=(not dry_run) or enforce_provenance,
            require_documented_provenance=audit_require_prov,
        )
        if (
            inline_audit.get("verdict") != "PASS"
            or int(inline_audit.get("p0_failure_count", 1)) != 0
        ):
            raise ValueError(
                f"Refusing to publish Silver release: inline public audit FAIL "
                f"(p0={inline_audit.get('p0_failure_count')}): "
                f"{(inline_audit.get('p0_failures') or [])[:3]}"
            )

        # 5. Inline Silver ODCS v3.2.0 quality gate when canonical ODCS families are present.
        odcs_receipt: dict[str, Any] | None = None
        if run_odcs_gate and _has_odcs_family_parquets(effective_root):
            odcs_receipt = run_silver_odcs_quality_gate(effective_root, require_all_families=False)
            if odcs_receipt.get("verdict") != "PASS":
                raise ValueError(
                    f"Refusing to publish Silver release: Silver ODCS quality gate FAIL "
                    f"(failed_rules={odcs_receipt.get('failed_rule_count')}): "
                    f"{(odcs_receipt.get('failures') or [])[:3]}"
                )

        audit_for_catalog = inline_audit

        if dry_run:
            dry_pre_manifests: dict[str, Any] = {}
            dry_existing: dict[str, Any] = {}
            dry_live_catalog: dict[str, Any] | None = None
            dry_staged_keys: set[str] = set()
            dry_staged_base_keys: set[str] = set()
            dry_merged_index_families: list[str] = []
            dry_release_ordinal = 1
            if merge_live:
                dry_pre_manifests = {
                    obj.key: obj for obj in client.list_objects(prefix="manifests/")
                }
                dry_existing = {obj.key: obj for obj in client.list_objects(prefix="silver/v1/")}
                dry_staged_keys = {
                    f"silver/v1/{p.relative_to(effective_root).as_posix()}"
                    for p in sorted(effective_root.rglob("*.parquet"))
                }
                dry_staged_base_keys = _compute_staged_base_keys(dry_staged_keys)
                if catalog_key in dry_pre_manifests:
                    dry_live_catalog, _ = _fetch_live_catalog(
                        client, catalog_key, dry_pre_manifests
                    )
                dry_merged_index_families = _merge_live_cluster_indexes(
                    effective_root,
                    client=client,
                    existing_objects=dry_existing,
                    staged_keys=dry_staged_keys,
                    staged_base_keys=dry_staged_base_keys,
                    explicit_prune_keys=explicit_prune_keys,
                )
                dry_release_ordinal = _compute_next_release_ordinal(
                    dry_pre_manifests, dry_live_catalog
                )

            catalog, lineage_entries_dry, dry_carried_keys = (
                _build_catalog_with_optional_live_merge(
                    effective_root=effective_root,
                    schema_catalog_path=schema_catalog_path,
                    audit_for_catalog=audit_for_catalog,
                    odcs_receipt=odcs_receipt,
                    pre_normalized_payload=pre_normalized_payload,
                    wave_catalogs=wave_catalogs,
                    bucket=bucket,
                    release_ordinal=dry_release_ordinal,
                    merge_live=merge_live,
                    live_catalog=dry_live_catalog,
                    existing_objects=dry_existing,
                    staged_keys=dry_staged_keys,
                    staged_base_keys=dry_staged_base_keys,
                    explicit_prune_keys=explicit_prune_keys,
                    pre_manifests=dry_pre_manifests,
                    lineage_key=lineage_key,
                    client=client,
                    workers=workers,
                )
            )
            _, lineage_bytes_dry, lineage_ptr_dry = _build_silver_lineage_sidecar(
                lineage_entries_dry,
                catalog_r2_key=catalog_key,
                sidecar_r2_key=lineage_key,
                visibility="public",
            )
            catalog["lineage_sidecar"] = lineage_ptr_dry
            if enforce_provenance:
                assert_catalog_provenance_complete(catalog)
            catalog_text = json.dumps(catalog, indent=2, sort_keys=True) + "\n"
            out_catalog_path.parent.mkdir(parents=True, exist_ok=True)
            out_catalog_path.write_text(catalog_text, encoding="utf-8")
            out_lineage_path = out_catalog_path.parent / "silver_lineage.v1.json"
            out_lineage_path.write_bytes(lineage_bytes_dry)
            cat_sha_preview = hashlib.sha256(catalog_text.encode("utf-8")).hexdigest()
            seal_preview = _build_release_seal(
                catalog=catalog,
                catalog_r2_key=catalog_key,
                catalog_sha256=cat_sha_preview,
                release_ordinal=dry_release_ordinal,
                snapshot_r2_key=None,
                prior_snapshot_r2_key=None,
                label="silver_release.seal.preview.json",
            )
            return {
                "dry_run": True,
                "merge_live": bool(merge_live),
                "release_ordinal": dry_release_ordinal,
                "sharding": sharding_report,
                "rebuilt_indexes": rebuilt,
                "merged_index_families": dry_merged_index_families,
                "carried_forward_count": len(dry_carried_keys),
                "odcs_gate": catalog.get("silver_odcs_quality_gate"),
                "lineage_sidecar": lineage_ptr_dry,
                "seal_preview": seal_preview,
                "summary": catalog["summary"],
            }

    # Capture live manifest/ETag state and optional S3-CAS adapter before uploading.
    s3_adapter = _try_build_verified_s3_cas_adapter(
        bucket=bucket,
        account_id=account_id,
        catalog_key=catalog_key,
        env_file=env_file,
        s3_endpoint_url=s3_endpoint_url,
        require_s3_cas=require_s3_cas,
    )
    pre_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    prior_etag: str | None = (
        str(pre_manifests[catalog_key].etag).strip() or None
        if catalog_key in pre_manifests
        else None
    )
    if s3_adapter is not None:
        try:
            raw_etag = s3_adapter.head_object(catalog_key).get("etag")
            prior_etag = str(raw_etag).strip() or None if raw_etag is not None else None
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-OBJECT-MISSING" or "CATALOG-OBJECT-MISSING" in str(exc):
                prior_etag = None
            else:
                raise

    existing = {obj.key: obj for obj in client.list_objects(prefix="silver/v1/")}
    staged_keys = {
        f"silver/v1/{p.relative_to(silver_v1_root).as_posix()}"
        for p in sorted(silver_v1_root.rglob("*.parquet"))
    }
    staged_base_keys = _compute_staged_base_keys(staged_keys)

    live_catalog: dict[str, Any] | None = None
    prior_catalog_bytes: bytes | None = None
    merged_index_families: list[str] = []
    if catalog_key in pre_manifests:
        live_catalog, prior_catalog_bytes = _fetch_live_catalog(client, catalog_key, pre_manifests)
    if merge_live:
        merged_index_families = _merge_live_cluster_indexes(
            silver_v1_root,
            client=client,
            existing_objects=existing,
            staged_keys=staged_keys,
            staged_base_keys=staged_base_keys,
            explicit_prune_keys=explicit_prune_keys,
        )

    release_ordinal = _compute_next_release_ordinal(pre_manifests, live_catalog)

    catalog, lineage_entries_live, carried_forward_keys = _build_catalog_with_optional_live_merge(
        effective_root=silver_v1_root,
        schema_catalog_path=schema_catalog_path,
        audit_for_catalog=audit_for_catalog,
        odcs_receipt=odcs_receipt,
        pre_normalized_payload=pre_normalized_payload,
        wave_catalogs=wave_catalogs,
        bucket=bucket,
        release_ordinal=release_ordinal,
        merge_live=merge_live,
        live_catalog=live_catalog,
        existing_objects=existing,
        staged_keys=staged_keys,
        staged_base_keys=staged_base_keys,
        explicit_prune_keys=explicit_prune_keys,
        pre_manifests=pre_manifests,
        lineage_key=lineage_key,
        client=client,
        workers=workers,
    )

    _, lineage_bytes, lineage_pointer = _build_silver_lineage_sidecar(
        lineage_entries_live,
        catalog_r2_key=catalog_key,
        sidecar_r2_key=lineage_key,
        visibility="public",
    )
    catalog["lineage_sidecar"] = lineage_pointer
    assert_catalog_provenance_complete(catalog)

    out_catalog_path.parent.mkdir(parents=True, exist_ok=True)
    out_catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_catalog_path.parent / "silver_lineage.v1.json").write_bytes(lineage_bytes)

    # Build upload plan: every staged Parquet + sanitized receipt under silver/v1/
    upload_tasks: list[tuple[str, str, Path | bytes]] = []
    expected_silver: dict[str, tuple[int, str]] = {}

    for pq_path in sorted(silver_v1_root.rglob("*.parquet")):
        rel = pq_path.relative_to(silver_v1_root).as_posix()
        silver_key = f"silver/v1/{rel}"
        pq_sha, pq_md5, pq_sz = sha256_and_md5_file(pq_path)
        if pq_sz > MAX_SINGLE_PUT_BYTES:
            raise ValueError(
                f"Refusing to upload oversized Parquet {silver_key} ({pq_sz:,} bytes > "
                f"{MAX_SINGLE_PUT_BYTES:,}); run shard_oversized_parquets() before publish."
            )
        expected_silver[silver_key] = (pq_sz, pq_md5)
        live_pq = existing.get(silver_key)
        if not (live_pq and live_pq.size == pq_sz and _normalize_etag(live_pq.etag) == pq_md5):
            upload_tasks.append(("file", silver_key, pq_path))

        rec_path = Path(str(pq_path) + ".sha256.json")
        if rec_path.is_file():
            rec_key = f"{silver_key}.sha256.json"
            rec_payload = sanitize_receipt_payload(
                rec_path,
                silver_key,
                expected_sha256=pq_sha,
                expected_size=pq_sz,
                expected_md5=pq_md5,
            )
            rec_bytes = (json.dumps(rec_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
            rec_md5 = hashlib.md5(rec_bytes).hexdigest()
            expected_silver[rec_key] = (len(rec_bytes), rec_md5)
            live_rec = existing.get(rec_key)
            if not (
                live_rec
                and live_rec.size == len(rec_bytes)
                and _normalize_etag(live_rec.etag) == rec_md5
            ):
                upload_tasks.append(("json_bytes", rec_key, rec_bytes))

    # Include carried-forward live artifacts in expected keys so orphan pruning never touches them.
    expected_catalog_keys: set[str] = set(expected_silver.keys())
    for art_key in carried_forward_keys:
        expected_catalog_keys.add(art_key)
        rec_key = f"{art_key}.sha256.json"
        if rec_key in existing:
            expected_catalog_keys.add(rec_key)

    uploaded_count = 0
    total_tasks = len(upload_tasks)

    def _do_upload(task: tuple[str, str, Path | bytes]) -> str:
        kind, key, payload = task
        if kind == "file":
            assert isinstance(payload, Path)
            client.put_file(key, payload, content_type="application/octet-stream")
        else:
            assert isinstance(payload, bytes)
            client.put_bytes(key, payload, content_type="application/json")
        return key

    if upload_tasks:
        max_w = max(1, min(int(workers), total_tasks))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_do_upload, t) for t in upload_tasks]
            for fut in as_completed(futs):
                fut.result()
                uploaded_count += 1
                if (
                    uploaded_count == 1
                    or uploaded_count % 100 == 0
                    or uploaded_count == total_tasks
                ):
                    print(f"[publish_silver] uploaded {uploaded_count}/{total_tasks}", flush=True)

    # Verify uploaded Silver objects exist with matching size/ETag BEFORE touching live manifests.
    post_silver = {obj.key: obj for obj in client.list_objects(prefix="silver/v1/")}
    missing_silver = sorted(set(expected_silver) - set(post_silver))
    if missing_silver:
        raise RuntimeError(
            f"Live R2 Silver readback missing {len(missing_silver)} keys: {missing_silver[:5]}"
        )
    for key, (exp_sz, exp_md5) in expected_silver.items():
        live_obj = post_silver[key]
        verify_etag_and_size(
            key=key,
            expected_size=exp_sz,
            actual_size=live_obj.size,
            expected_etag=live_obj.etag,
            actual_md5=exp_md5,
        )

    # Check whether supporting live manifests need uploading; skip redundant identical uploads.
    sc_sha, sc_md5, sc_sz = sha256_and_md5_file(schema_catalog_path)
    live_sc = pre_manifests.get("manifests/schema_catalog.parquet")
    sc_needs_upload = not (
        live_sc and live_sc.size == sc_sz and _normalize_etag(live_sc.etag) == sc_md5
    )

    inv_payload: Any = None
    inv_bytes: bytes | None = None
    inv_md5 = ""
    inv_needs_upload = False
    if invalid_audit_path is not None and invalid_audit_path.is_file():
        inv_payload = json.loads(invalid_audit_path.read_text(encoding="utf-8"))
        assert_no_private_leaks(inv_payload, label="raw_invalid_data_audit.v1.json")
        inv_bytes = (json.dumps(inv_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        inv_md5 = hashlib.md5(inv_bytes).hexdigest()
        live_inv = pre_manifests.get("manifests/raw_invalid_data_audit.v1.json")
        inv_needs_upload = not (
            live_inv
            and live_inv.size == len(inv_bytes)
            and _normalize_etag(live_inv.etag) == inv_md5
        )

    live_lin = pre_manifests.get(lineage_key)
    lin_needs_upload = not (
        live_lin
        and live_lin.size == len(lineage_bytes)
        and _normalize_etag(live_lin.etag) == lineage_pointer["md5"]
    )
    # Guard live catalog state BEFORE mutating any supporting live manifest.
    if sc_needs_upload or inv_needs_upload or lin_needs_upload:
        _assert_live_catalog_unchanged(
            client=client,
            s3_adapter=s3_adapter,
            catalog_key=catalog_key,
            prior_etag=prior_etag,
        )
        if sc_needs_upload:
            sc_sha, sc_md5, sc_sz = client.put_file(
                "manifests/schema_catalog.parquet",
                schema_catalog_path,
                content_type="application/octet-stream",
            )
        if inv_needs_upload:
            inv_bytes = client.put_json("manifests/raw_invalid_data_audit.v1.json", inv_payload)
            inv_md5 = hashlib.md5(inv_bytes).hexdigest()
        if lin_needs_upload:
            client.put_bytes(lineage_key, lineage_bytes, content_type="application/json")

        post_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
        verify_etag_and_size(
            key="manifests/schema_catalog.parquet",
            expected_size=sc_sz,
            actual_size=post_manifests["manifests/schema_catalog.parquet"].size,
            expected_etag=post_manifests["manifests/schema_catalog.parquet"].etag,
            actual_md5=sc_md5,
        )
        if inv_bytes is not None:
            verify_etag_and_size(
                key="manifests/raw_invalid_data_audit.v1.json",
                expected_size=len(inv_bytes),
                actual_size=post_manifests["manifests/raw_invalid_data_audit.v1.json"].size,
                expected_etag=post_manifests["manifests/raw_invalid_data_audit.v1.json"].etag,
                actual_md5=inv_md5,
            )
        if lin_needs_upload:
            verify_etag_and_size(
                key=lineage_key,
                expected_size=len(lineage_bytes),
                actual_size=post_manifests[lineage_key].size,
                expected_etag=post_manifests[lineage_key].etag,
                actual_md5=lineage_pointer["md5"],
            )

    # Dual-mode prior archive + immutable snapshot + live catalog commit.
    commit_mode, snapshot_key, prior_snapshot_key, cat_bytes, _cat_md5 = _commit_catalog_manifest(
        client=client,
        s3_adapter=s3_adapter,
        catalog_key=catalog_key,
        catalog=catalog,
        prior_etag=prior_etag,
        prior_catalog_bytes=prior_catalog_bytes,
        pre_manifests=pre_manifests,
        label="silver_catalog.v1.json",
    )

    # Emit monotonic detached sibling release seal after catalog commit + verify live readback.
    cat_sha = hashlib.sha256(cat_bytes).hexdigest()
    seal_key = f"manifests/seals/silver_release.{release_ordinal:06d}.{_utc_compact()}.seal.json"
    if seal_key in pre_manifests:
        seal_key = (
            f"manifests/seals/silver_release.{release_ordinal:06d}."
            f"{_utc_compact()}.{cat_sha[:8]}.seal.json"
        )
    seal_payload = _build_release_seal(
        catalog=catalog,
        catalog_r2_key=catalog_key,
        catalog_sha256=cat_sha,
        release_ordinal=release_ordinal,
        snapshot_r2_key=snapshot_key,
        prior_snapshot_r2_key=prior_snapshot_key,
        label=seal_key,
    )
    seal_bytes = client.put_json(seal_key, seal_payload)
    seal_sha = hashlib.sha256(seal_bytes).hexdigest()
    seal_md5 = hashlib.md5(seal_bytes).hexdigest()
    seal_readback = client.stream_verify_object(
        seal_key,
        expected_size=len(seal_bytes),
        expected_etag=seal_md5,
    )
    if seal_readback.sha256 != seal_sha:
        raise RuntimeError(
            f"Live seal readback SHA-256 mismatch for {seal_key}: "
            f"{seal_readback.sha256} != {seal_sha}"
        )

    # Stream-verify 1 newly-uploaded (or fallback first) live Silver Parquet per family from R2!
    uploaded_pq_keys = {key for kind, key, _ in upload_tasks if kind == "file"}
    sampled_readback: list[dict[str, Any]] = []
    for fam, f_entry in _iter_catalog_family_entries(catalog):
        arts = f_entry.get("artifacts") or []
        first_art = _pick_family_readback_artifact(arts, newly_uploaded_keys=uploaded_pq_keys)
        if first_art is None:
            continue
        res = client.stream_verify_object(
            first_art["silver_r2_key"],
            expected_size=first_art["parquet_bytes"],
            expected_etag=first_art["parquet_md5"],
        )
        if res.sha256 != first_art["parquet_sha256"]:
            raise RuntimeError(f"Live readback SHA-256 mismatch for {first_art['silver_r2_key']}")
        sampled_readback.append(
            {
                "family": fam,
                "r2_key": res.key,
                "bytes": res.size,
                "sha256_prefix": res.sha256[:12],
            }
        )

    # Delete orphaned/superseded keys STRICTLY AFTER snapshot + live catalog commit succeed.
    superseded_keys = _compute_superseded_live_keys(
        candidate_keys=set(existing.keys()) | set(post_silver.keys()),
        staged_keys=staged_keys,
        staged_base_keys=staged_base_keys,
    )
    orphan_keys = _compute_orphan_keys(
        existing_objects=post_silver,
        expected_keys=expected_catalog_keys,
        superseded_keys=superseded_keys,
        explicit_prune_keys=explicit_prune_keys,
        merge_live=merge_live,
        prune_orphans=prune_orphans,
    )
    pruned_orphan_keys = _delete_orphan_keys(
        client,
        orphan_keys,
        workers=workers,
        label="publish_silver",
    )

    return {
        "dry_run": False,
        "commit_mode": commit_mode,
        "release_ordinal": release_ordinal,
        "seal_r2_key": seal_key,
        "snapshot_r2_key": snapshot_key,
        "prior_snapshot_r2_key": prior_snapshot_key,
        "sharding": sharding_report,
        "rebuilt_indexes": rebuilt,
        "merged_index_families": merged_index_families,
        "carried_forward_count": len(carried_forward_keys),
        "pruned_orphan_keys": pruned_orphan_keys,
        "odcs_gate": catalog.get("silver_odcs_quality_gate"),
        "uploaded_objects": uploaded_count,
        "skipped_already_live": len(expected_silver) - uploaded_count,
        "verified_silver_objects": len(expected_silver),
        "schema_catalog_sha256": sc_sha,
        "silver_catalog_bytes": len(cat_bytes),
        "sampled_family_readbacks": sampled_readback,
        "summary": catalog["summary"],
    }


def publish_silver_private_enclave(
    *,
    silver_private_v1_root: Path,
    out_catalog_path: Path,
    client: R2Client,
    schema_catalog_path: Path | None = None,
    audit_json_path: Path | None = None,
    workers: int = 4,
    dry_run: bool = False,
    auto_shard: bool = True,
    merge_live: bool = False,
    prune_orphans: bool = False,
    prune_keys_file: Path | None = None,
    require_s3_cas: bool = False,
    env_file: Path | None = None,
    s3_endpoint_url: str | None = None,
) -> dict[str, Any]:
    """Fail-closed publisher for private-enclave ``silver_private/v1/`` Parquets in private R2.

    Every Parquet must carry a valid `.sha256.json` receipt stamped with
    ``enclave_classification == "private_enclave_do_not_publish_public"`` and zero private
    host-path or ``silver/v1/`` prefix leaks. Publishes strictly under ``silver_private/v1/``
    plus snapshot + CAS/ETag-guarded ``manifests/silver_private_catalog.v1.json`` and verifies
    live R2 ETag/size + per-family SHA-256 readback.
    """
    if not silver_private_v1_root.is_dir():
        raise FileNotFoundError(f"silver_private/v1 root missing: {silver_private_v1_root}")

    catalog_key = "manifests/silver_private_catalog.v1.json"
    bucket = getattr(client, "bucket", DEFAULT_RAW_BUCKET)
    account_id = getattr(client, "account_id", DEFAULT_ACCOUNT_ID)

    sharding_report: dict[str, Any] = {
        "sharded_source_count": 0,
        "total_shards_written": 0,
        "sharded_files": [],
    }
    if auto_shard:
        sharding_report = shard_oversized_parquets(silver_private_v1_root)

    priv_audit = _call_audit_silver_directory(
        silver_private_v1_root,
        schema_catalog_path=schema_catalog_path,
        audit_json_path=audit_json_path,
        visibility="private",
        require_receipts=True,
        require_documented_provenance=True,
    )
    if priv_audit.get("verdict") != "PASS" or int(priv_audit.get("p0_failure_count", 1)) != 0:
        raise ValueError(
            f"Refusing to publish private enclave: inline private audit FAIL "
            f"(p0={priv_audit.get('p0_failure_count')}): "
            f"{(priv_audit.get('p0_failures') or [])[:3]}"
        )

    explicit_prune_keys = _load_prune_keys_file(
        prune_keys_file, allowed_prefix="silver_private/v1/"
    )

    families: dict[str, dict[str, Any]] = {}
    priv_lineage_entries: dict[str, dict[str, Any]] = {}
    upload_plan: list[tuple[Path, str, Path, bytes, str, int, str]] = []
    total_parquets = 0
    total_rows = 0
    total_bytes = 0

    for pq_path in sorted(silver_private_v1_root.rglob("*.parquet")):
        rel = pq_path.relative_to(silver_private_v1_root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        silver_key = f"silver_private/v1/{rel}"
        sha_hex, md5_hex, sz = sha256_and_md5_file(pq_path)
        if not dry_run and sz > MAX_SINGLE_PUT_BYTES:
            raise ValueError(
                f"Refusing to upload oversized private Parquet {silver_key} ({sz:,} bytes > "
                f"{MAX_SINGLE_PUT_BYTES:,}); run shard_oversized_parquets() before publish."
            )
        rec_path = Path(str(pq_path) + ".sha256.json")
        if not rec_path.is_file():
            raise ValueError(f"Missing .sha256.json receipt for private enclave {silver_key}")
        raw_rec = json.loads(rec_path.read_text(encoding="utf-8"))
        raw_srk = str(raw_rec.get("silver_r2_key") or "")
        if raw_srk.startswith("silver/v1/"):
            raise ValueError(
                f"Refusing to publish {silver_key}: public silver/v1/ prefix leak in receipt "
                f"silver_r2_key={raw_srk!r}"
            )
        raw_pref = str(raw_rec.get("silver_prefix") or "")
        if raw_pref.startswith("silver/v1"):
            raise ValueError(
                f"Refusing to publish {silver_key}: public silver/v1/ prefix leak in receipt "
                f"silver_prefix={raw_pref!r}"
            )
        rec_payload = sanitize_receipt_payload(
            rec_path,
            silver_key,
            expected_sha256=sha_hex,
            expected_size=sz,
            expected_md5=md5_hex,
        )
        extra = rec_payload.get("extra_meta") or {}
        enclave_cls = rec_payload.get("enclave_classification") or extra.get(
            "enclave_classification"
        )
        if enclave_cls != PRIVATE_ENCLAVE_CLASSIFICATION:
            raise ValueError(
                f"Refusing to publish {silver_key}: missing enclave_classification stamp "
                f"(got {enclave_cls!r})"
            )
        rec_payload["enclave_classification"] = PRIVATE_ENCLAVE_CLASSIFICATION
        rec_payload["silver_prefix"] = "silver_private/v1"
        assert_no_private_leaks(rec_payload, label=f"{silver_key}.sha256.json")
        rec_bytes = (json.dumps(rec_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

        meta = pq.read_metadata(pq_path)

        f_entry = families.setdefault(
            family,
            {"parquet_count": 0, "row_count": 0, "parquet_bytes": 0, "artifacts": []},
        )
        f_entry["parquet_count"] += 1
        f_entry["row_count"] += int(meta.num_rows)
        f_entry["parquet_bytes"] += int(sz)
        lineage = _extract_receipt_lineage(
            pq_path,
            silver_r2_key=silver_key,
            family=family,
            bucket=bucket,
            visibility="private",
            include_full=True,
        )
        priv_lineage_entries[silver_key] = _lineage_entry_from_parts(
            silver_r2_key=silver_key,
            receipt_r2_key=f"{silver_key}.sha256.json",
            family=family,
            lineage=lineage,
        )
        art_entry = {
            "silver_r2_key": silver_key,
            "receipt_r2_key": f"{silver_key}.sha256.json",
            "adapter_id": lineage["adapter_id"],
            "parser_version": lineage["parser_version"],
            "raw_r2_key_count": lineage["raw_r2_key_count"],
            "raw_r2_keys": lineage["raw_r2_keys"],
            "raw_r2_keys_truncated": lineage["raw_r2_keys_truncated"],
            "source_urls": lineage["source_urls"],
            "entity_grain": lineage["entity_grain"],
            "source_trust": lineage["source_trust"],
            "promoted_from_enclave_sha256": lineage["promoted_from_enclave_sha256"],
            "remapped_from_r2_key": lineage["remapped_from_r2_key"],
            "raw_input_sha256_count": lineage["raw_input_sha256_count"],
            "parquet_bytes": int(sz),
            "parquet_sha256": sha_hex,
            "parquet_md5": md5_hex,
            "row_count": int(meta.num_rows),
            "col_count": int(meta.num_columns),
        }
        assert_no_private_leaks(art_entry, label=f"private_catalog:{silver_key}")
        f_entry["artifacts"].append(art_entry)
        upload_plan.append((pq_path, silver_key, rec_path, rec_bytes, md5_hex, sz, sha_hex))
        total_parquets += 1
        total_rows += int(meta.num_rows)
        total_bytes += int(sz)

    catalog: dict[str, Any] = {
        "schema_version": "eavs_silver_private_catalog.v1",
        "enclave_classification": PRIVATE_ENCLAVE_CLASSIFICATION,
        "silver_prefix": "silver_private/v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "pre_pin_blind_audit": {
            "verdict": priv_audit["verdict"],
            "parquets_audited": int(priv_audit["parquets_audited"]),
            "p0_failure_count": int(priv_audit["p0_failure_count"]),
            "p1_warning_count": int(priv_audit["p1_warning_count"]),
        },
        "summary": {
            "total_silver_parquets": total_parquets,
            "total_silver_rows": total_rows,
            "total_silver_bytes": total_bytes,
            "families": sorted(families.keys()),
        },
        "families": dict(sorted(families.items())),
    }
    priv_lineage_key = "manifests/silver_private_lineage.v1.json"
    catalog["summary"]["provenance_coverage"] = compute_catalog_provenance_coverage(catalog)
    _, priv_lineage_bytes, priv_lineage_ptr = _build_silver_lineage_sidecar(
        priv_lineage_entries,
        catalog_r2_key=catalog_key,
        sidecar_r2_key=priv_lineage_key,
        visibility="private",
    )
    catalog["lineage_sidecar"] = priv_lineage_ptr
    assert_no_private_leaks(catalog, label="silver_private_catalog.v1.json")
    assert_catalog_provenance_complete(catalog)
    out_catalog_path.parent.mkdir(parents=True, exist_ok=True)
    out_catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_catalog_path.parent / "silver_private_lineage.v1.json").write_bytes(priv_lineage_bytes)
    if dry_run:
        return {
            "dry_run": True,
            "sharding": sharding_report,
            "lineage_sidecar": priv_lineage_ptr,
            "summary": catalog["summary"],
        }

    s3_adapter = _try_build_verified_s3_cas_adapter(
        bucket=bucket,
        account_id=account_id,
        catalog_key=catalog_key,
        env_file=env_file,
        s3_endpoint_url=s3_endpoint_url,
        require_s3_cas=require_s3_cas,
    )
    pre_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    prior_etag = (
        str(pre_manifests[catalog_key].etag).strip() or None
        if catalog_key in pre_manifests
        else None
    )
    if s3_adapter is not None:
        try:
            raw_etag = s3_adapter.head_object(catalog_key).get("etag")
            prior_etag = str(raw_etag).strip() or None if raw_etag is not None else None
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-OBJECT-MISSING" or "CATALOG-OBJECT-MISSING" in str(exc):
                prior_etag = None
            else:
                raise

    existing = {obj.key: obj for obj in client.list_objects(prefix="silver_private/v1/")}
    staged_keys = {sk for _, sk, _, _, _, _, _ in upload_plan}
    staged_base_keys = _compute_staged_base_keys(staged_keys)
    prior_catalog_bytes: bytes | None = None
    carried_forward_keys: list[str] = []
    if merge_live:
        live_catalog, prior_catalog_bytes = _fetch_live_catalog(client, catalog_key, pre_manifests)
        carried_forward_keys = _merge_live_catalog_entries(
            catalog,
            live_catalog=live_catalog,
            existing_objects=existing,
            staged_keys=staged_keys,
            staged_base_keys=staged_base_keys,
            explicit_prune_keys=explicit_prune_keys,
            client=client,
            bucket=bucket,
            hydrate_workers=workers,
            visibility="private",
        )
        prior_priv_lin = _fetch_live_lineage_entries(client, priv_lineage_key, pre_manifests)
        _hydrate_carried_forward_lineage_entries(
            family_items=sorted((catalog.get("families") or {}).items()),
            carried_keys=set(carried_forward_keys),
            lineage_entries=priv_lineage_entries,
            prior_lineage_map=prior_priv_lin,
            existing_objects=existing,
            client=client,
            bucket=bucket,
            hydrate_workers=workers,
            visibility="private",
        )
        _, priv_lineage_bytes, priv_lineage_ptr = _build_silver_lineage_sidecar(
            priv_lineage_entries,
            catalog_r2_key=catalog_key,
            sidecar_r2_key=priv_lineage_key,
            visibility="private",
        )
        catalog["lineage_sidecar"] = priv_lineage_ptr
    assert_catalog_provenance_complete(catalog)
    out_catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_catalog_path.parent / "silver_private_lineage.v1.json").write_bytes(priv_lineage_bytes)

    upload_tasks: list[tuple[str, str, Path | bytes]] = []
    expected: dict[str, tuple[int, str]] = {}
    for pq_path, silver_key, _, rec_bytes, pq_md5, pq_sz, _ in upload_plan:
        expected[silver_key] = (pq_sz, pq_md5)
        live_pq = existing.get(silver_key)
        if not (live_pq and live_pq.size == pq_sz and _normalize_etag(live_pq.etag) == pq_md5):
            upload_tasks.append(("file", silver_key, pq_path))
        rec_key = f"{silver_key}.sha256.json"
        rec_md5 = hashlib.md5(rec_bytes).hexdigest()
        expected[rec_key] = (len(rec_bytes), rec_md5)
        live_rec = existing.get(rec_key)
        if not (
            live_rec
            and live_rec.size == len(rec_bytes)
            and _normalize_etag(live_rec.etag) == rec_md5
        ):
            upload_tasks.append(("json_bytes", rec_key, rec_bytes))

    expected_catalog_keys: set[str] = set(expected.keys())
    for art_key in carried_forward_keys:
        expected_catalog_keys.add(art_key)
        rec_key = f"{art_key}.sha256.json"
        if rec_key in existing:
            expected_catalog_keys.add(rec_key)

    uploaded_count = 0
    total_tasks = len(upload_tasks)

    def _do_upload(task: tuple[str, str, Path | bytes]) -> str:
        kind, key, payload = task
        if kind == "file":
            assert isinstance(payload, Path)
            client.put_file(key, payload, content_type="application/octet-stream")
        else:
            assert isinstance(payload, bytes)
            client.put_bytes(key, payload, content_type="application/json")
        return key

    if upload_tasks:
        max_w = max(1, min(int(workers), total_tasks))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_do_upload, t) for t in upload_tasks]
            for fut in as_completed(futs):
                fut.result()
                uploaded_count += 1
                if (
                    uploaded_count == 1
                    or uploaded_count % 100 == 0
                    or uploaded_count == total_tasks
                ):
                    print(
                        f"[publish_silver_private] uploaded {uploaded_count}/{total_tasks}",
                        flush=True,
                    )

    post_priv = {obj.key: obj for obj in client.list_objects(prefix="silver_private/v1/")}
    missing = sorted(set(expected) - set(post_priv))
    if missing:
        raise RuntimeError(
            f"Live R2 silver_private readback missing {len(missing)} keys: {missing[:5]}"
        )
    for key, (exp_sz, exp_md5) in expected.items():
        live_obj = post_priv[key]
        verify_etag_and_size(
            key=key,
            expected_size=exp_sz,
            actual_size=live_obj.size,
            expected_etag=live_obj.etag,
            actual_md5=exp_md5,
        )

    live_priv_lin = pre_manifests.get(priv_lineage_key)
    priv_lin_needs_upload = not (
        live_priv_lin
        and live_priv_lin.size == len(priv_lineage_bytes)
        and _normalize_etag(live_priv_lin.etag) == priv_lineage_ptr["md5"]
    )
    if priv_lin_needs_upload:
        _assert_live_catalog_unchanged(
            client=client,
            s3_adapter=s3_adapter,
            catalog_key=catalog_key,
            prior_etag=prior_etag,
        )
        client.put_bytes(priv_lineage_key, priv_lineage_bytes, content_type="application/json")
        post_priv_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
        verify_etag_and_size(
            key=priv_lineage_key,
            expected_size=len(priv_lineage_bytes),
            actual_size=post_priv_manifests[priv_lineage_key].size,
            expected_etag=post_priv_manifests[priv_lineage_key].etag,
            actual_md5=priv_lineage_ptr["md5"],
        )

    commit_mode, snapshot_key, prior_snapshot_key, cat_bytes, _cat_md5 = _commit_catalog_manifest(
        client=client,
        s3_adapter=s3_adapter,
        catalog_key=catalog_key,
        catalog=catalog,
        prior_etag=prior_etag,
        prior_catalog_bytes=prior_catalog_bytes,
        pre_manifests=pre_manifests,
        label="silver_private_catalog.v1.json",
    )

    uploaded_priv_pq_keys = {key for kind, key, _ in upload_tasks if kind == "file"}
    sampled_readback: list[dict[str, Any]] = []
    for fam, f_entry in sorted(catalog["families"].items()):
        arts = f_entry.get("artifacts") or []
        first_art = _pick_family_readback_artifact(arts, newly_uploaded_keys=uploaded_priv_pq_keys)
        if first_art is None:
            continue
        res = client.stream_verify_object(
            first_art["silver_r2_key"],
            expected_size=first_art["parquet_bytes"],
            expected_etag=first_art["parquet_md5"],
        )
        if res.sha256 != first_art["parquet_sha256"]:
            raise RuntimeError(
                f"Live private readback SHA-256 mismatch for {first_art['silver_r2_key']}"
            )
        sampled_readback.append(
            {
                "family": fam,
                "r2_key": res.key,
                "bytes": res.size,
                "sha256_prefix": res.sha256[:12],
            }
        )

    superseded_keys = _compute_superseded_live_keys(
        candidate_keys=set(existing.keys()) | set(post_priv.keys()),
        staged_keys=staged_keys,
        staged_base_keys=staged_base_keys,
    )
    orphan_keys = _compute_orphan_keys(
        existing_objects=post_priv,
        expected_keys=expected_catalog_keys,
        superseded_keys=superseded_keys,
        explicit_prune_keys=explicit_prune_keys,
        merge_live=merge_live,
        prune_orphans=prune_orphans,
    )
    pruned_orphan_keys = _delete_orphan_keys(
        client,
        orphan_keys,
        workers=workers,
        label="publish_silver_private",
    )

    return {
        "dry_run": False,
        "commit_mode": commit_mode,
        "snapshot_r2_key": snapshot_key,
        "prior_snapshot_r2_key": prior_snapshot_key,
        "sharding": sharding_report,
        "carried_forward_count": len(carried_forward_keys),
        "pruned_orphan_keys": pruned_orphan_keys,
        "uploaded_objects": uploaded_count,
        "skipped_already_live": len(expected) - uploaded_count,
        "verified_private_objects": len(expected),
        "silver_private_catalog_bytes": len(cat_bytes),
        "sampled_family_readbacks": sampled_readback,
        "summary": catalog["summary"],
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--silver-root", type=Path, required=True)
    p.add_argument("--schema-catalog", type=Path, required=True)
    p.add_argument("--audit-receipt", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--out-catalog", type=Path, required=True)
    p.add_argument("--silver-private-root", type=Path, default=None)
    p.add_argument("--out-private-catalog", type=Path, default=None)
    p.add_argument("--invalid-audit", type=Path, default=None)
    p.add_argument("--pre-normalized-index", type=Path, default=None)
    p.add_argument("--wave-catalog", type=Path, action="append", default=[])
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument("--s3-endpoint-url", default=None)
    p.add_argument("--require-s3-cas", action="store_true")
    p.add_argument("--merge-live", action="store_true")
    p.add_argument("--prune-orphans", action="store_true")
    p.add_argument("--prune-keys-file", type=Path, default=None)
    p.add_argument("--private-prune-keys-file", type=Path, default=None)
    p.add_argument("--no-auto-shard", action="store_true")
    p.add_argument("--no-auto-rebuild-indexes", action="store_true")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max-rps", type=float, default=3.5)
    p.add_argument("--dry-run", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        max_rps=float(args.max_rps),
    )
    result = publish_silver_release(
        silver_v1_root=args.silver_root,
        schema_catalog_path=args.schema_catalog,
        audit_receipt_path=args.audit_receipt,
        audit_json_path=args.audit_json,
        out_catalog_path=args.out_catalog,
        client=client,
        invalid_audit_path=args.invalid_audit,
        pre_normalized_index_path=args.pre_normalized_index,
        wave_catalogs=args.wave_catalog,
        workers=args.workers,
        dry_run=args.dry_run,
        auto_shard=not args.no_auto_shard,
        auto_rebuild_indexes=not args.no_auto_rebuild_indexes,
        merge_live=args.merge_live,
        prune_orphans=args.prune_orphans,
        prune_keys_file=args.prune_keys_file,
        require_s3_cas=args.require_s3_cas,
        env_file=args.env_file,
        s3_endpoint_url=args.s3_endpoint_url,
    )
    if args.silver_private_root is not None:
        priv_out = args.out_private_catalog or (
            args.out_catalog.parent / "silver_private_catalog.v1.json"
        )
        result["silver_private"] = publish_silver_private_enclave(
            silver_private_v1_root=args.silver_private_root,
            out_catalog_path=priv_out,
            client=client,
            schema_catalog_path=args.schema_catalog,
            audit_json_path=args.audit_json,
            workers=args.workers,
            dry_run=args.dry_run,
            auto_shard=not args.no_auto_shard,
            merge_live=args.merge_live,
            prune_orphans=args.prune_orphans,
            prune_keys_file=args.private_prune_keys_file,
            require_s3_cas=args.require_s3_cas,
            env_file=args.env_file,
            s3_endpoint_url=args.s3_endpoint_url,
        )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
