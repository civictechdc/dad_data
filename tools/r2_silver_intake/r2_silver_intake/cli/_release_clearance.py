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
    resolve_source_catalog_entry,
    screen_url_info,
)
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    decode_source,
    extract_embedded_bucket_uris,
    extract_raw_subpath,
    extract_raw_subpaths,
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
    "dad-spicygov-raw/",
    "silver/",
    "silver_private/",
    "manifests/",
    "gold/",
    "fetched-tier-bc/",
    "tier-bc-harvests/",
    "core-and-tier-a/",
)
_EMBEDDED_R2_STORAGE_PREFIXES: tuple[str, ...] = (
    "companions-cache/",
    "dad-spicygov-raw/",
    "fetched-tier-bc/",
    "tier-bc-harvests/",
    "core-and-tier-a/",
)
_CODE_HOSTING_DOMAINS: frozenset[str] = frozenset(
    {
        "github.com",
        "raw.githubusercontent.com",
        "gitlab.com",
        "codeberg.org",
        "bitbucket.org",
    }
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
        paths: set[str] = set()
        for record in records:
            if record and (remap := record.get("remapped_from_r2_key")):
                decoded_remap = decode_source(str(remap))
                remap_parts = (
                    [p.strip() for p in decoded_remap.split(";")]
                    if ";" in decoded_remap
                    else [decoded_remap.strip()]
                )
                if any(not p for p in remap_parts):
                    return "quarantine_unreviewed"
                for remap_part in remap_parts:
                    keys.add(canonical_source_key(remap_part))
                    for emb_uri in extract_embedded_bucket_uris(remap_part):
                        paths.add(canonical_source_key(emb_uri))
        full: set[str] = set()
        if receipt:
            for raw_k in receipt["raw_r2_keys_full"]:
                full.add(canonical_source_key(raw_k))
                for emb_uri in extract_embedded_bucket_uris(raw_k):
                    paths.add(canonical_source_key(emb_uri))
        keys.update(full)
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


def is_r2_storage_key(
    canonical_key: str,
    *,
    has_bucket_scheme: bool = False,
    allow_embedded_raw: bool = True,
) -> bool:
    """Return True when ``canonical_key`` targets bucket/R2 storage rather than a bare filename."""
    if has_bucket_scheme:
        return True
    for segment in canonical_key.split("::"):
        folded = fold_security_text(segment)
        if (
            folded.startswith(_R2_STORAGE_PREFIXES)
            or "silver_private" in folded
            or bool(extract_silver_v1_keys(folded))
            or any(f"/{pref}" in folded for pref in _EMBEDDED_R2_STORAGE_PREFIXES)
            or (allow_embedded_raw and extract_raw_subpath(folded) is not None)
        ):
            return True
    return False


def _silver_ref_denial(
    key: str,
    *,
    excluded_silver_ids: frozenset[str],
) -> str | None:
    """Deny any Silver namespace reference inside pre-normalized provenance."""
    if text_contains_silver_private(key):
        return "ring1_enclave_permanent"
    silver_keys = extract_silver_v1_keys(key)
    try:
        sid = source_id(key)
    except InvalidSourceKey:
        sid = ""
    if sid:
        silver_keys |= extract_silver_v1_keys(sid)
    if is_silver_namespace_key(key) or silver_keys:
        if (silver_keys & excluded_silver_ids) or (sid and sid in excluded_silver_ids):
            return "excluded_upstream_silver_input"
        return "invalid_silver_source_ref"
    return None


def _archive_parts(key: str) -> tuple[str, ...]:
    """Split a canonical archive member key (normalizing ``!/`` -> ``::``) into parts & prefixes."""
    try:
        canonical = canonical_source_key(key)
    except InvalidSourceKey:
        canonical = key
    parts = canonical.split("::")
    checks = dict.fromkeys(parts)
    for depth in range(2, len(parts) + 1):
        checks["::".join(parts[:depth])] = None
    return tuple(checks)


def _screen_candidate_parts(
    cand: str,
    *,
    schema_lookup: Mapping[str, Mapping[str, Any]],
    excluded_silver_ids: frozenset[str],
    allow_embedded_raw: bool = True,
    is_bucket_uri: bool = False,
    skip_sid: str | None = None,
) -> str | None:
    """Screen every archive segment & prefix for Silver refs, catalog hits, and R2 storage keys."""
    for part_key in _archive_parts(cand):
        if reason := _silver_ref_denial(part_key, excluded_silver_ids=excluded_silver_ids):
            return reason
        try:
            part_sid = source_id(part_key)
        except InvalidSourceKey:
            return "quarantine_unreviewed"
        if skip_sid is not None and part_sid == skip_sid:
            continue
        part_row = resolve_source_catalog_entry(schema_lookup, part_sid)
        part_is_r2 = is_r2_storage_key(
            part_key,
            has_bucket_scheme=(is_bucket_uri and part_key == cand),
            allow_embedded_raw=allow_embedded_raw,
        )
        if part_row is not None or part_is_r2:
            if reason := promotion_block(part_key, part_row):
                return reason
    return None


def _screen_pre_normalized_url(
    url: str,
    *,
    schema_lookup: Mapping[str, Mapping[str, Any]],
    combined_catalog: Mapping[str, Mapping[str, Any]],
    excluded_silver_ids: frozenset[str],
) -> str | None:
    """Screen a non-bucket provenance URL for Ring-1, Silver refs, and R2 license clearance."""
    if reason := public_raw_denial(url, source_catalog=combined_catalog):
        return reason
    try:
        url_info = inspect_non_bucket_url(url)
    except InvalidSourceKey:
        return "quarantine_unreviewed"
    if url_info is None:
        return "quarantine_unreviewed"
    if url_info.silver_v1_keys:
        if url_info.silver_v1_keys & excluded_silver_ids:
            return "excluded_upstream_silver_input"
        return "invalid_silver_source_ref"

    # Exempt the single leading /raw/ branch marker ONLY on the outer canonical_path of known
    # code-hosting domains without archive delimiters or bucket URIs (never query/fragment/nested).
    path_is_bucket_uri = url_info.canonical_path in url_info.bucket_uri_candidates
    is_code_host_path = (
        url_info.scheme in {"http", "https"}
        and url_info.hostname.lower() in _CODE_HOSTING_DOMAINS
        and bool(url_info.canonical_path)
        and "::" not in url_info.canonical_path
        and not path_is_bucket_uri
        and not is_r2_storage_key(url_info.canonical_path, allow_embedded_raw=False)
    )
    raw_subs = extract_raw_subpaths(url_info.canonical_path) if url_info.canonical_path else ()
    code_host_raw_sub = raw_subs[0] if (is_code_host_path and raw_subs) else None

    if url_info.canonical_path:
        if reason := _screen_candidate_parts(
            url_info.canonical_path,
            schema_lookup=schema_lookup,
            excluded_silver_ids=excluded_silver_ids,
            allow_embedded_raw=not is_code_host_path,
            is_bucket_uri=path_is_bucket_uri,
        ):
            return reason
        for raw_sub in raw_subs:
            if raw_sub != code_host_raw_sub:
                if reason := _screen_candidate_parts(
                    raw_sub,
                    schema_lookup=schema_lookup,
                    excluded_silver_ids=excluded_silver_ids,
                    allow_embedded_raw=True,
                    is_bucket_uri=(raw_sub in url_info.bucket_uri_candidates),
                ):
                    return reason
            else:
                # Still enforce Silver refs & explicit schema_catalog rows on code-host /raw/ paths.
                for part_key in _archive_parts(raw_sub):
                    if reason := _silver_ref_denial(
                        part_key, excluded_silver_ids=excluded_silver_ids
                    ):
                        return reason
                    try:
                        part_sid = source_id(part_key)
                    except InvalidSourceKey:
                        return "quarantine_unreviewed"
                    if (
                        part_row := resolve_source_catalog_entry(schema_lookup, part_sid)
                    ) is not None:
                        if reason := promotion_block(part_key, part_row):
                            return reason

    for cand in url_info.non_path_candidates:
        if reason := _screen_candidate_parts(
            cand,
            schema_lookup=schema_lookup,
            excluded_silver_ids=excluded_silver_ids,
            allow_embedded_raw=True,
            is_bucket_uri=(cand in url_info.bucket_uri_candidates),
        ):
            return reason

    if url_info.scheme not in {"http", "https"} and url_info.host_and_path:
        if reason := _screen_candidate_parts(
            url_info.host_and_path,
            schema_lookup=schema_lookup,
            excluded_silver_ids=excluded_silver_ids,
            allow_embedded_raw=True,
        ):
            return reason
    return None


def pre_normalized_entry_denial(
    item: Mapping[str, Any],
    *,
    schema_lookup: Mapping[str, Mapping[str, Any]],
    manifest_lookup: Mapping[str, Mapping[str, Any]] | None = None,
    combined_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    excluded_silver_keys: set[str] | frozenset[str] = frozenset(),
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

    excluded_silver_ids_set: set[str] = set()
    for ex_key in excluded_silver_keys:
        try:
            excluded_silver_ids_set.add(source_id(ex_key))
        except InvalidSourceKey:
            continue
    excluded_silver_ids = frozenset(excluded_silver_ids_set)

    item_is_pre_agg = _is_pre_agg_public_summary(item_key)
    item_schema_row = resolve_source_catalog_entry(schema_lookup, item_sid)
    if combined_catalog is None:
        if manifest_lookup:
            merged: dict[str, Mapping[str, Any]] = dict(schema_lookup)
            for key, record in manifest_lookup.items():
                merged[key] = {**record, "schema_record": merged.get(key)}
            combined_catalog = merged
        else:
            combined_catalog = schema_lookup

    # 1. Entry's own license_class, schema_catalog record, rind/archive/manifest holds.
    if reason := promotion_block(
        item_key,
        item_schema_row,
        item,
        allow_hard_blocked_path=item_is_pre_agg,
    ):
        return reason
    if reason := public_raw_denial(
        item_key,
        item_schema_row,
        source_catalog=combined_catalog,
        allow_hard_blocked_path=item_is_pre_agg,
    ):
        return reason

    # 2. Screen all non-bucket URLs fail-closed for Ring-1, Silver refs, and R2 license clearance.
    for url in sorted(referenced_urls(item)):
        if reason := _screen_pre_normalized_url(
            url,
            schema_lookup=schema_lookup,
            combined_catalog=combined_catalog,
            excluded_silver_ids=excluded_silver_ids,
        ):
            return reason

    # 3. Screen all referenced source keys (including :: archive segments/prefixes).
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
        if reason := public_raw_denial(
            source,
            resolve_source_catalog_entry(schema_lookup, src_sid),
            source_catalog=combined_catalog,
        ):
            return reason
        if reason := _screen_candidate_parts(
            source,
            schema_lookup=schema_lookup,
            excluded_silver_ids=excluded_silver_ids,
            allow_embedded_raw=True,
            is_bucket_uri=ref_origins[source],
            skip_sid=item_sid,
        ):
            return reason
    return None
