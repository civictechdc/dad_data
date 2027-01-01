"""Check source evidence for public Silver carry-forward without publishing raw key names."""

from __future__ import annotations

from collections.abc import Mapping
import numbers
from typing import Any

from r2_silver_intake.cli._audit_context import _contains_silver_private
from r2_silver_intake.cli._ring0_clearance import (
    public_denial,
    public_raw_denial,
    referenced_keys,
    referenced_urls,
    screen_url_info,
)
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    extract_silver_v1_keys,
    inspect_non_bucket_url,
    source_id,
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
