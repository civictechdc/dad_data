"""Require explicit public licensing and honor review holds before Silver promotion."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import Any

import numpy as np
import pandas as pd

from r2_silver_intake.cli._raw_pii_markers import scan_raw_pii_markers
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    ParsedSourceUrl,
    canonical_source_key,
    classify_uri_scheme,
    extract_embedded_bucket_uris,
    fold_security_text,
    inspect_non_bucket_url,
    is_non_bucket_url,
    matches_ring1_prefix,
    source_id,
    text_contains_silver_private,
)
from r2_silver_intake.cli.raw_disposition_taxonomy import classify_raw_object_disposition
from r2_silver_intake.intake.oracle import lookup_mirror_quarantine_or_remap
from r2_silver_intake.intake.pii_policy import is_license_restricted, is_path_hard_blocked

_URL_FIELDS = (
    "source_urls",
    "source_url",
    "url",
    "derived_from",
    "raw_r2_keys",
    "source_r2_keys",
    "source_r2_key",
    "raw_r2_key",
    "r2_key",
    "key",
    "raw_sha256",
    "raw_input_sha256",
)

# Only reviewed public catalog classes qualify. Never infer permission from a filename.
PUBLIC_LICENSE_CLASSES = frozenset(
    {
        "cc_by_4_0",
        "open_academic_civic",
        "open_public_gov",
        "public_domain",
        "public_domain_county",
        "public_domain_federal",
        "public_domain_local",
        "public_domain_state",
        "public_domain_territory",
    }
)


def catalog_by_key(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """A duplicate cannot supersede an earlier license or review decision."""
    lookup = {}
    for row in rows:
        key = str(row.get("r2_key") or "").strip()
        if not key:
            continue
        key = source_id(key)
        if key in lookup:
            raise ValueError("Ambiguous Silver promotion catalog. Resolve duplicate source keys.")
        lookup[key] = row
    return lookup


def _metadata(
    *records: Mapping[str, Any] | None, source: bool = False
) -> Iterator[tuple[Mapping[str, Any], bool]]:
    """Distinguish input records from the output artifact that describes them."""
    for entry in records:
        if not isinstance(entry, Mapping):
            continue
        yield entry, source
        for field, nested in entry.items():
            inputs = field in ("raw_sources", "direct_inputs", "raw_inputs")
            if isinstance(nested, Mapping):
                yield from _metadata(nested, source=source or inputs)
            elif isinstance(nested, (list, tuple, np.ndarray)):
                for item in nested:
                    if isinstance(item, Mapping):
                        yield from _metadata(item, source=source or inputs)
                    elif inputs and isinstance(item, str):
                        yield {"raw_r2_key": item}, True


def _present(value: Any) -> bool:
    """Optional review fields can contain a nullable pandas scalar or whitespace."""
    if pd.api.types.is_scalar(value) and pd.isna(value):
        return False
    return bool(str(value).strip())


def _flag(value: Any, *, default: bool) -> bool:
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if not default and isinstance(value, (int, float, np.number)) and value == 0:
        return False
    # An unrecognized, populated flag cannot grant permission.
    return not default if _present(value) else default


def screen_url_info(
    url_info: ParsedSourceUrl, *, allow_hard_blocked_path: bool = False
) -> str | None:
    """Screen decoded URL host, path, query values, and fragment fail-closed."""
    candidates = [
        url_info.decoded_url,
        url_info.host_and_path,
        url_info.canonical_path,
        url_info.fragment,
        *url_info.nested_texts,
    ]
    for qk, qv in url_info.query_items:
        candidates.append(qk)
        candidates.append(qv)
    for text in candidates:
        if not text:
            continue
        if text_contains_silver_private(text):
            return "ring1_enclave_permanent"
        if matches_ring1_prefix(text):
            return "ring1_enclave_permanent"
        if not allow_hard_blocked_path and is_path_hard_blocked(fold_security_text(text)):
            return "ring1_enclave_permanent"
    if url_info.scheme == "file" or not url_info.hostname or url_info.has_invalid_nested_url:
        return "quarantine_unreviewed"
    for _, qv in url_info.query_items:
        if not qv:
            continue
        if is_non_bucket_url(qv):
            nested_scheme, _ = classify_uri_scheme(qv)
            if nested_scheme == "file":
                return "quarantine_unreviewed"
    for text in (
        url_info.decoded_url,
        *url_info.nested_texts,
        *(qv for _, qv in url_info.query_items if qv),
    ):
        for variant in dict.fromkeys((text, fold_security_text(text))):
            signals = scan_raw_pii_markers(variant)
            if signals.enclave_marker:
                return "individual_pii_detected"
            if signals.unreviewed:
                return "quarantine_unreviewed"
    return None


def _key_path_denial(key: str, *, allow_hard_blocked_path: bool = False) -> tuple[str | None, str]:
    """Canonicalize a non-empty key or URL and enforce fail-closed path blocks."""
    cleaned = key.strip()
    if not cleaned:
        return None, ""
    if text_contains_silver_private(cleaned):
        return "ring1_enclave_permanent", cleaned
    try:
        url_info = inspect_non_bucket_url(cleaned)
    except InvalidSourceKey:
        return "quarantine_unreviewed", cleaned
    if url_info is not None:
        return (
            screen_url_info(url_info, allow_hard_blocked_path=allow_hard_blocked_path),
            url_info.decoded_url,
        )

    try:
        canonical = canonical_source_key(cleaned)
    except InvalidSourceKey:
        return "quarantine_unreviewed", cleaned
    for part in canonical.split("::"):
        part_folded = fold_security_text(part)
        if "silver_private" in part_folded or matches_ring1_prefix(part_folded):
            return "ring1_enclave_permanent", canonical
        if not allow_hard_blocked_path and is_path_hard_blocked(part_folded):
            return "ring1_enclave_permanent", canonical
    return None, canonical


def public_denial(
    key: str,
    *records: Mapping[str, Any] | None,
    allow_hard_blocked_path: bool = False,
) -> str | None:
    """Honor explicit denials even on ordinary public files with no promotion stamp."""
    entries = [entry for entry, _ in _metadata(*records)]
    for entry in entries:
        for field in ("license_class", "license_tag"):
            if is_license_restricted(str(entry.get(field, ""))):
                return "restricted_license"
        if not _flag(entry.get("allow_public_silver"), default=True):
            return "quarantine_unreviewed"
        if _present(entry.get("quarantine_reason")) or _flag(
            entry.get("quarantined"), default=False
        ):
            return "quarantine_unreviewed"
        for field in ("disposition", "route", "status"):
            status = str(entry.get(field, "")).strip().lower()
            if status in {"permanent_rind_skip", "hold", "ring1"} or status.startswith(
                ("quarantine", "ring1_", "hold_", "skip_permanent")
            ):
                return "quarantine_unreviewed"
    denial, canonical_key = _key_path_denial(key, allow_hard_blocked_path=allow_hard_blocked_path)
    if denial:
        return denial
    for url in sorted(referenced_urls(*records)):
        url_denial, _ = _key_path_denial(url)
        if url_denial:
            return url_denial
    signals = scan_raw_pii_markers(canonical_key, *entries)
    if signals.enclave_marker:
        return "individual_pii_detected"
    if signals.unreviewed:
        return "quarantine_unreviewed"
    folded_key = fold_security_text(canonical_key)
    if folded_key != canonical_key.lower():
        folded_signals = scan_raw_pii_markers(folded_key)
        if folded_signals.enclave_marker:
            return "individual_pii_detected"
        if folded_signals.unreviewed:
            return "quarantine_unreviewed"
    return None


def public_raw_denial(
    key: str,
    record: Mapping[str, Any] | None = None,
    *,
    source_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    allow_hard_blocked_path: bool = False,
) -> str | None:
    """A hold on any individual member, enclosing archive, or URL target blocks the source."""
    try:
        url_info = inspect_non_bucket_url(key)
    except InvalidSourceKey:
        return "quarantine_unreviewed"
    if url_info is not None:
        decision = classify_raw_object_disposition(key, report_metadata=record)
        if not decision.allow_public_silver:
            return decision.disposition
        if reason := public_denial(key, record):
            return reason
        for cand in url_info.catalog_candidates:
            if reason := public_raw_denial(cand, record, source_catalog=source_catalog):
                return reason
        return None

    try:
        embedded_bucket_uris = extract_embedded_bucket_uris(key)
        canonical_full = canonical_source_key(key)
    except InvalidSourceKey:
        return "quarantine_unreviewed"
    parts = canonical_full.split("::")
    checks = dict.fromkeys(parts)
    for depth in range(2, len(parts) + 1):
        checks["::".join(parts[:depth])] = None
    for emb_uri in embedded_bucket_uris:
        try:
            emb_key = canonical_source_key(emb_uri)
        except InvalidSourceKey:
            return "quarantine_unreviewed"
        checks[emb_key] = None
        for sub in emb_key.split("::"):
            checks[sub] = None
    for source in checks:
        allow_this_hard = allow_hard_blocked_path and source == canonical_full and len(parts) == 1
        metadata = source_catalog.get(fold_security_text(source)) if source_catalog else None
        decision = classify_raw_object_disposition(
            source,
            entry_metadata=metadata,
            report_metadata=record,
            allow_hard_blocked_path=allow_this_hard,
        )
        if not decision.allow_public_silver:
            # A reviewed geographic correction can resolve only a misfiling. The
            # independent scan below still enforces license, PII and review holds.
            if (
                decision.disposition != "quarantine_misfiled"
                or not lookup_mirror_quarantine_or_remap(source)[1]
            ):
                return decision.disposition
        if reason := public_denial(
            source, metadata, record, allow_hard_blocked_path=allow_this_hard
        ):
            return reason
    return None


def promotion_block(
    key: str,
    record: Mapping[str, Any] | None,
    *evidence: Mapping[str, Any] | None,
    allow_hard_blocked_path: bool = False,
) -> str | None:
    """Promotions additionally require a reviewed public license for each source."""
    if denial := public_denial(
        key, record, *evidence, allow_hard_blocked_path=allow_hard_blocked_path
    ):
        return denial
    if not record or "license_class" not in record:
        return "unreviewed_license"
    for entry, _ in _metadata(record, *evidence):
        for field in ("license_class", "license_tag"):
            if field in entry and str(entry[field]).strip().lower() not in PUBLIC_LICENSE_CLASSES:
                return "unreviewed_license"
    return None


def _source_values(entry: Mapping[str, Any], field: str) -> Iterator[str]:
    values = entry.get(field)
    if isinstance(values, str):
        if field not in {"raw_sha256", "raw_input_sha256"}:
            yield values.strip()
    elif isinstance(values, (list, tuple, Mapping, np.ndarray)):
        for value in values:
            if isinstance(value, str):
                yield value.strip()


def referenced_urls(*records: Mapping[str, Any] | None) -> set[str]:
    """Keep non-bucket URI links (including %-encoded schemes) intact for full URL screening."""
    return {
        url
        for entry, _ in _metadata(*records)
        for field in _URL_FIELDS
        for url in _source_values(entry, field)
        if is_non_bucket_url(url)
    }


def referenced_keys_with_origin(
    *records: Mapping[str, Any] | None, include_silver: bool = False
) -> dict[str, bool]:
    """Collect canonical inputs mapped to whether any reference used an R2/S3 bucket URI."""
    keys: dict[str, bool] = {}
    for entry, source in _metadata(*records):
        fields = (
            "source_r2_key",
            "raw_r2_key",
            "source_r2_keys",
            "raw_r2_keys",
            "raw_sha256",
            "raw_input_sha256",
            "derived_from",
            "source_urls",
            "source_url",
            "url",
        )
        if source:
            fields += ("r2_key", "key")
        for field in fields:
            for value in _source_values(entry, field):
                if not value or is_non_bucket_url(value):
                    continue
                embedded_uris = extract_embedded_bucket_uris(value)
                bucket_uri = bool(embedded_uris)
                key = canonical_source_key(value)
                if include_silver or not key.lower().startswith("silver/v1/"):
                    keys[key] = keys.get(key, False) or bucket_uri
                for emb_uri in embedded_uris:
                    emb_key = canonical_source_key(emb_uri)
                    if emb_key != key and (
                        include_silver or not emb_key.lower().startswith("silver/v1/")
                    ):
                        keys[emb_key] = True
    return keys


def referenced_keys(*records: Mapping[str, Any] | None, include_silver: bool = False) -> set[str]:
    """Collect canonical inputs. Public Silver dependencies are needed during release merge."""
    return set(referenced_keys_with_origin(*records, include_silver=include_silver))
