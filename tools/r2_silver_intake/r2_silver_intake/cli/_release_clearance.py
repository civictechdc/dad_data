"""Check source evidence for public Silver carry-forward without publishing raw key names."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from r2_silver_intake.cli._ring0_clearance import public_denial, public_raw_denial, referenced_keys


def incomplete_keys(art: Mapping[str, Any]) -> bool:
    """A short list is incomplete even if an older catalog omitted the truncation flag."""
    keys = art.get("raw_r2_keys", [])
    return (
        art.get("raw_r2_keys_truncated", False) is not False
        or not isinstance(keys, list)
        or any(not isinstance(k, str) or not k.strip() for k in keys)
        or int(art.get("raw_r2_key_count") or 0) > len(set(keys))
    )


def carry_forward_denial(
    art: Mapping[str, Any],
    prior: Mapping[str, Any] | None,
    receipt: Mapping[str, Any] | None,
    *,
    source_catalog: Mapping[str, Mapping[str, Any]] | None,
) -> str | None:
    """No source or hold in one record may be masked by another record's clean list."""
    original = receipt["original_entry"] if receipt else art
    evidence = receipt["receipt_evidence"] if receipt else None
    records = (art, prior, evidence)
    keys = referenced_keys(*records)
    for record in records:
        if record is None:
            continue
        raw_keys = record.get("raw_r2_keys", [])
        if not isinstance(raw_keys, list) or any(
            not isinstance(k, str) or not k.strip() for k in raw_keys
        ):
            return "invalid_raw_r2_keys"
        keys.update(raw_keys)
        if remap := record.get("remapped_from_r2_key"):
            keys.add(str(remap))
    if receipt:
        keys.update(receipt["raw_r2_keys_full"])
    for key in sorted(keys):
        if reason := public_raw_denial(key, source_catalog=source_catalog):
            return reason
    if reason := public_denial("", *records):
        return reason

    if evidence and evidence.get("raw_r2_keys_truncated"):
        return "raw_r2_keys_truncated"
    if incomplete_keys(original) or (prior and incomplete_keys(prior)) or incomplete_keys(art):
        # A preview, or a sidecar from another release, cannot establish completeness.
        # Require a receipt bound to this Parquet and covering every advertised source.
        if not receipt or not receipt.get("receipt_bound"):
            return "raw_r2_keys_truncated"
        expected = max(int(r.get("raw_r2_key_count") or 0) for r in (original, prior, art) if r)
        full = set(receipt["raw_r2_keys_full"])
        if not expected or len(full) != expected or not keys.issubset(full):
            return "raw_r2_keys_truncated"
        if original.get("raw_r2_keys_truncated") and len(full) <= len(
            original.get("raw_r2_keys") or []
        ):
            return "raw_r2_keys_truncated"
    if not keys and not any(
        isinstance(url, str) and url.startswith(("https://", "http://"))
        for url in art.get("source_urls") or []
    ):
        return "missing_raw_sources"
    return None
