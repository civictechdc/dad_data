"""Validate source documentation and pre-normalized Ring-0 index entries."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from r2_silver_intake.cli import (
    assert_no_private_leaks,
)
from r2_silver_intake.cli._audit_context import _contains_silver_private
from r2_silver_intake.cli._h1_pre_normalized import _is_pre_agg_public_summary
from r2_silver_intake.cli._release_common import PRE_NORMALIZED_SCHEMA_VERSION
from r2_silver_intake.cli._ring0_clearance import promotion_block, public_denial, referenced_keys
from r2_silver_intake.cli._source_keys import InvalidSourceKey, is_silver_namespace_key, source_id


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
        if is_silver_namespace_key(rk):
            raise ValueError(
                f"Refusing to attach pre_normalized_parquets key {rk!r} inside {label}: "
                "must stay outside silver/v1/ and silver_private/ namespaces."
            )
        try:
            source_id(rk)
        except InvalidSourceKey as exc:
            raise ValueError(
                f"Invalid pre_normalized_parquets r2_key {rk!r} inside {label}: "
                "must be a valid R2 object key."
            ) from exc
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
        if reason := promotion_block(
            rk, item, allow_hard_blocked_path=_is_pre_agg_public_summary(rk)
        ):
            raise ValueError(f"Missing Ring-0 clearance in {label}: {reason}")
        try:
            item_sources = sorted(referenced_keys(item))
        except InvalidSourceKey as exc:
            raise ValueError(f"Missing Ring-0 clearance in {label}: quarantine_unreviewed") from exc
        for source in item_sources:
            if source == rk and _is_pre_agg_public_summary(rk):
                continue
            if reason := public_denial(source):
                raise ValueError(f"Missing Ring-0 clearance in {label}: {reason}")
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
    if _contains_silver_private(normalized):
        raise ValueError(f"Refusing to attach {label}: silver_private token detected.")
    return normalized


def _load_and_validate_pre_normalized_index(path: Path) -> dict[str, Any]:
    raw_doc = json.loads(path.read_text(encoding="utf-8"))
    return _validate_pre_normalized_payload(raw_doc, label=path.name)
