"""Check source evidence for public Silver carry-forward without publishing raw key names."""

from __future__ import annotations

from collections.abc import Mapping
import numbers
from typing import Any

from r2_silver_intake.cli._audit_context import _contains_silver_private
from r2_silver_intake.cli._h1_pre_normalized import _is_pre_agg_public_summary
from r2_silver_intake.cli._ring0_clearance import (
    promotion_block,
    public_denial,
    public_raw_denial,
    referenced_keys,
    referenced_keys_with_origin,
    referenced_urls,
    screen_url_info,
)
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    extract_raw_subpath,
    extract_silver_v1_keys,
    fold_security_text,
    inspect_non_bucket_url,
    is_silver_namespace_key,
    source_id,
    text_contains_silver_private,
)

_R2_STORAGE_PREFIXES: tuple[str, ...] = (
    "raw/",
    "companions-cache/",
    "silver/",
    "silver_private/",
    "manifests/",
    "gold/",
    "fetched-tier-bc/",
    "tier-bc-harvests/",
    "core-and-tier-a/",
)


def _parse_expected_key_count(record: Mapping[str, Any]) -> int | None:
    raw = record.get("raw_r2_key_count")
    if raw is None:
        return 0
    if isinstance(raw, (bool, float)) or type(raw).__name__ == "bool_":
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return 0
        try:
            val = int(text)
        except ValueError:
            return None
        return val if val >= 0 else None
    if isinstance(raw, numbers.Integral):
        val = int(raw)
        return val if val >= 0 else None
    return None


def incomplete_keys(art: Mapping[str, Any]) -> bool:
    """Count distinct source identities, even if an older catalog omitted the truncation flag."""
    keys = art.get("raw_r2_keys", [])
    if art.get("raw_r2_keys_truncated", False) is not False or not isinstance(keys, list):
        return True
    if any(not isinstance(k, str) or not k.strip() for k in keys):
        return True
    expected = _parse_expected_key_count(art)
    if expected is None:
        return True
    try:
        return expected > len({source_id(k) for k in keys})
    except InvalidSourceKey:
        return True


def carry_forward_denial(
    art: Mapping[str, Any],
    prior: Mapping[str, Any] | None,
    receipt: Mapping[str, Any] | None,
    *,
    source_catalog: Mapping[str, Mapping[str, Any]] | None,
    upstream: set[str] | None = None,
) -> str | None:
    """Check every representation and retain upstream Silver identities for the merge."""
    original = receipt["original_entry"] if receipt else art
    evidence = receipt["receipt_evidence"] if receipt else None
    records = (art, prior, evidence)
    if _contains_silver_private(records) or _contains_silver_private(original):
        return "silver_private_provenance"
    for record in records:
        if record is None:
            continue
        raw_keys = record.get("raw_r2_keys", [])
        if not isinstance(raw_keys, list) or any(
            not isinstance(k, str) or not k.strip() for k in raw_keys
        ):
            return "invalid_raw_r2_keys"

    urls = referenced_urls(*records)
    try:
        keys = referenced_keys(*records, include_silver=True)
        for record in records:
            if record and (remap := record.get("remapped_from_r2_key")):
                keys.add(canonical_source_key(str(remap)))
        full = {canonical_source_key(k) for k in receipt["raw_r2_keys_full"]} if receipt else set()
        keys.update(full)
        paths: set[str] = set()
        url_upstream: set[str] = set()
        for url in sorted(urls):
            url_info = inspect_non_bucket_url(url)
            if url_info is None:
                return "quarantine_unreviewed"
            if reason := screen_url_info(url_info):
                return reason
            paths.update(url_info.catalog_candidates)
            url_upstream.update(url_info.silver_v1_keys)
    except ValueError:
        return "quarantine_unreviewed"
    for key in sorted(keys | paths):
        if reason := public_raw_denial(key, source_catalog=source_catalog):
            return reason
        if upstream is not None:
            upstream.update(extract_silver_v1_keys(key))
    if upstream is not None:
        upstream.update(url_upstream)
    if reason := public_denial("", *records):
        return reason

    if evidence and evidence.get("raw_r2_keys_truncated"):
        return "raw_r2_keys_truncated"
    if incomplete_keys(original) or (prior and incomplete_keys(prior)) or incomplete_keys(art):
        # A preview or sidecar alone cannot establish completeness. Verify identity and coverage.
        if not receipt or not receipt.get("receipt_bound"):
            return "raw_r2_keys_truncated"
        counts = [_parse_expected_key_count(r) for r in (original, prior, art) if r]
        if any(c is None for c in counts):
            return "raw_r2_keys_truncated"
        expected = max((c for c in counts if c is not None), default=0)
        full_ids = {k.lower() for k in full}
        if not expected or len(full_ids) != expected or not {k.lower() for k in keys} <= full_ids:
            return "raw_r2_keys_truncated"
        if original.get("raw_r2_keys_truncated") and len(full_ids) <= len(
            original.get("raw_r2_keys") or []
        ):
            return "raw_r2_keys_truncated"
    if not keys and not urls:
        return "missing_raw_sources"
    return None


def is_r2_storage_key(canonical_key: str, *, has_bucket_scheme: bool = False) -> bool:
    """Return True when ``canonical_key`` targets bucket/R2 storage rather than a bare filename."""
    if has_bucket_scheme:
        return True
    for segment in canonical_key.split("::"):
        folded = fold_security_text(segment)
        if (
            folded.startswith(_R2_STORAGE_PREFIXES)
            or "silver_private" in folded
            or bool(extract_silver_v1_keys(folded))
            or extract_raw_subpath(folded) is not None
        ):
            return True
    return False


def pre_normalized_entry_denial(
    item: Mapping[str, Any],
    *,
    schema_lookup: Mapping[str, Mapping[str, Any]],
    manifest_lookup: Mapping[str, Mapping[str, Any]] | None = None,
    combined_catalog: Mapping[str, Mapping[str, Any]] | None = None,
) -> str | None:
    """Screen one ``pre_normalized_parquets`` entry and its referenced provenance fail-closed.

    Requires reviewed public clearance for the entry itself and for every referenced source that
    appears in ``schema_lookup`` or looks like an R2 storage key. Bare non-R2 upstream filenames
    absent from ``schema_lookup`` are still screened via ``public_raw_denial`` (catching Ring-1
    prefixes, ``silver_private``, hard-blocked PII paths, misfiled/mislabeled keys, manifest
    holds, and PII markers) without failing as ``unreviewed_license`` once the entry's own
    ``license_class`` and catalog row pass Ring-0 clearance.
    """
    if _contains_silver_private(item):
        return "ring1_enclave_permanent"
    item_key = str(item.get("r2_key") or "").strip()
    if not item_key:
        return "invalid_pre_normalized_prefix"
    if is_silver_namespace_key(item_key):
        return (
            "ring1_enclave_permanent"
            if text_contains_silver_private(item_key)
            else "invalid_pre_normalized_prefix"
        )
    try:
        item_sid = source_id(item_key)
    except InvalidSourceKey:
        return "quarantine_unreviewed"

    item_is_pre_agg = _is_pre_agg_public_summary(item_key)
    item_schema_row = schema_lookup.get(item_sid)
    item_manifest_row = manifest_lookup.get(item_sid) if manifest_lookup else None
    if combined_catalog is None:
        if manifest_lookup:
            merged: dict[str, Mapping[str, Any]] = dict(schema_lookup)
            for key, record in manifest_lookup.items():
                merged[key] = {**record, "schema_record": merged.get(key)}
            combined_catalog = merged
        else:
            combined_catalog = schema_lookup

    # 1. Entry's own license_class, schema_catalog record, and manifest holds.
    if reason := promotion_block(
        item_key,
        item_schema_row,
        item,
        allow_hard_blocked_path=item_is_pre_agg,
    ):
        return reason
    if not item_is_pre_agg:
        if reason := public_raw_denial(item_key, item_schema_row, source_catalog=combined_catalog):
            return reason
    elif item_manifest_row is not None:
        if str(item_manifest_row.get("disposition") or "").strip() == "ring1_enclave_permanent":
            return "ring1_enclave_permanent"
        if reason := public_denial(item_key, item_manifest_row, allow_hard_blocked_path=True):
            return reason

    # 2. Screen all non-bucket URLs fail-closed against Ring-1, PII, and catalog holds.
    for url in sorted(referenced_urls(item)):
        if reason := public_raw_denial(url, source_catalog=combined_catalog):
            return reason

    # 3. Screen all referenced source keys (bare filenames vs R2 storage keys).
    try:
        ref_origins = referenced_keys_with_origin(item, include_silver=True)
    except InvalidSourceKey:
        return "quarantine_unreviewed"
    for source in sorted(ref_origins):
        try:
            src_sid = source_id(source)
        except InvalidSourceKey:
            return "quarantine_unreviewed"
        if src_sid == item_sid:
            continue
        src_schema_row = schema_lookup.get(src_sid)
        if reason := public_raw_denial(source, src_schema_row, source_catalog=combined_catalog):
            return reason
        if src_schema_row is not None or is_r2_storage_key(
            source, has_bucket_scheme=ref_origins[source]
        ):
            if reason := promotion_block(source, src_schema_row):
                return reason
    return None
