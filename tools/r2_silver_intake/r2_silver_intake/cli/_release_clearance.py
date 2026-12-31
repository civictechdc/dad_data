"""Check source evidence for public Silver carry-forward without publishing raw key names."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from r2_silver_intake.cli._audit_context import _contains_silver_private
from r2_silver_intake.cli._ring0_clearance import (
    public_denial,
    public_raw_denial,
    referenced_keys,
    referenced_urls,
)
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    decode_source,
    source_id,
)
from r2_silver_intake.intake.pii_policy import is_path_hard_blocked


def incomplete_keys(art: Mapping[str, Any]) -> bool:
    """Count distinct source identities, even if an older catalog omitted the truncation flag."""
    keys = art.get("raw_r2_keys", [])
    if art.get("raw_r2_keys_truncated", False) is not False or not isinstance(keys, list):
        return True
    if any(not isinstance(k, str) or not k.strip() for k in keys):
        return True
    try:
        return int(art.get("raw_r2_key_count") or 0) > len({source_id(k) for k in keys})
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
        for url in sorted(urls):
            parsed = urlsplit(url.replace("\\", "/"))
            if not parsed.hostname:
                return "quarantine_unreviewed"
            # Check the host and query too. Canonical paths below also get catalog checks.
            for text in (url, decode_source(url)):
                if is_path_hard_blocked(text):
                    return "ring1_enclave_permanent"
                if reason := public_denial(text):
                    return reason
            if parsed.path.strip("/"):
                paths.add(canonical_source_key(parsed.path))
    except ValueError:
        return "quarantine_unreviewed"
    for key in sorted(keys | paths):
        if reason := public_raw_denial(key, source_catalog=source_catalog):
            return reason
        if upstream is not None and key.lower().startswith("silver/v1/"):
            upstream.add(key.lower())
    if reason := public_denial("", *records):
        return reason

    if evidence and evidence.get("raw_r2_keys_truncated"):
        return "raw_r2_keys_truncated"
    if incomplete_keys(original) or (prior and incomplete_keys(prior)) or incomplete_keys(art):
        # A preview or sidecar alone cannot establish completeness. Verify identity and coverage.
        if not receipt or not receipt.get("receipt_bound"):
            return "raw_r2_keys_truncated"
        expected = max(int(r.get("raw_r2_key_count") or 0) for r in (original, prior, art) if r)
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
