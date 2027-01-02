"""Require explicit public licensing and honor review holds before Silver promotion."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
import re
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


_PART_INDEX_RE = re.compile(r"[0-9]+$", re.ASCII)
_MULTIPART_KEY_RE = re.compile(
    r"(?:\.(?:parts|manifest)\.json|\.part[0-9]+)$", re.IGNORECASE | re.ASCII
)
_BLOCK_SEVERITY: dict[str, int] = {
    "ring1_enclave_permanent": 5,
    "individual_pii_detected": 4,
    "restricted_license": 3,
    "quarantine_unreviewed": 2,
    "unreviewed_license": 1,
}
_EMPTY_JSON_SENTINELS = frozenset({"", "[]", "null", "none", "nan"})
_FAIL_CLOSED_ENTRY: dict[str, str] = {"disposition": "quarantine_unreviewed"}


def _clean_scalar_str(value: Any) -> str:
    """Safely normalize nullable/pandas scalars to stripped lowercase strings."""
    if value is None:
        return ""
    if pd.api.types.is_scalar(value) and pd.isna(value):
        return ""
    return str(value).strip().lower()


def _is_blocked_status(value: Any) -> bool:
    status = _clean_scalar_str(value)
    return status in {"permanent_rind_skip", "hold", "ring1"} or status.startswith(
        ("quarantine", "ring1_", "hold_", "skip_permanent")
    )


def _has_detected_pii_columns(entry: Mapping[str, Any]) -> bool:
    """Return True when catalog or manifest metadata lists detected PII columns."""
    raw_json = _clean_scalar_str(entry.get("pii_columns_json"))
    if raw_json not in _EMPTY_JSON_SENTINELS:
        return True
    detected = entry.get("pii_columns_detected")
    if isinstance(detected, str):
        return _clean_scalar_str(detected) not in _EMPTY_JSON_SENTINELS
    if isinstance(detected, (list, tuple, set, frozenset, np.ndarray)):
        return len(detected) > 0
    return False


def has_explicit_pii_or_quarantine(entry: Mapping[str, Any] | None) -> bool:
    """Return True when metadata carries an explicit PII, Ring-1, or quarantine hold."""
    if not isinstance(entry, Mapping):
        return False
    if _has_detected_pii_columns(entry):
        return True
    if not _flag(entry.get("allow_public_silver"), default=True):
        return True
    if _present(entry.get("quarantine_reason")):
        return True
    if _flag(entry.get("quarantined"), default=False) or _flag(
        entry.get("ring1_enclave_permanent"), default=False
    ):
        return True
    if any(_is_blocked_status(entry.get(field)) for field in ("disposition", "route", "status")):
        return True
    signals = scan_raw_pii_markers("", entry)
    return bool(signals.enclave_marker or signals.unreviewed)


def _extract_expected_part_index(item: Any, part_prefix_folded: str) -> int | None:
    if isinstance(item, Mapping):
        if "part_index" in item:
            raw_idx = item["part_index"]
            if isinstance(raw_idx, bool) or not isinstance(raw_idx, (int, np.integer)):
                return None
            return int(raw_idx) if int(raw_idx) >= 0 else None
        raw_key = item.get("r2_key") or item.get("key")
    else:
        raw_key = item
    if not isinstance(raw_key, str):
        return None
    folded = fold_security_text(raw_key)
    if not folded.startswith(part_prefix_folded):
        return None
    suffix = folded[len(part_prefix_folded) :]
    return int(suffix) if _PART_INDEX_RE.fullmatch(suffix) else None


def _manifest_parts_complete(
    manifest_entry: Mapping[str, Any],
    part_prefix_folded: str,
    actual_indices: set[int],
) -> bool:
    """Verify declared ``part_count`` / ``expected_parts`` / ``parts`` match catalog slices."""
    for count_field in ("part_count", "expected_parts"):
        if count_field not in manifest_entry:
            continue
        raw_val = manifest_entry[count_field]
        if raw_val is None or (pd.api.types.is_scalar(raw_val) and pd.isna(raw_val)):
            continue
        if isinstance(raw_val, (list, tuple, set, frozenset, np.ndarray)):
            if count_field == "part_count" or len(raw_val) == 0:
                return False
            declared: set[int] = set()
            for item in raw_val:
                if isinstance(item, (int, np.integer)) and not isinstance(item, bool):
                    if int(item) < 0:
                        return False
                    declared.add(int(item))
                else:
                    parsed = _extract_expected_part_index(item, part_prefix_folded)
                    if parsed is None:
                        return False
                    declared.add(parsed)
            if not declared.issubset(actual_indices):
                return False
            continue
        if isinstance(raw_val, bool):
            return False
        if isinstance(raw_val, str):
            raw_s = raw_val.strip()
            if not raw_s:
                continue
            if not _PART_INDEX_RE.fullmatch(raw_s):
                return False
            expected_count = int(raw_s)
        elif isinstance(raw_val, (int, np.integer)):
            expected_count = int(raw_val)
        else:
            return False
        if expected_count <= 0 or len(actual_indices) != expected_count:
            return False

    if "parts" in manifest_entry:
        raw_parts = manifest_entry["parts"]
        if raw_parts is None or (pd.api.types.is_scalar(raw_parts) and pd.isna(raw_parts)):
            return True
        if not isinstance(raw_parts, (list, tuple, np.ndarray)) or len(raw_parts) == 0:
            return False
        declared_parts: set[int] = set()
        for item in raw_parts:
            parsed = _extract_expected_part_index(item, part_prefix_folded)
            if parsed is None:
                return False
            declared_parts.add(parsed)
        if not declared_parts.issubset(actual_indices):
            return False
    return True


def _screen_sibling_entry(
    parent_key: str,
    cand_key: str,
    cand_entry: Mapping[str, Any],
) -> tuple[int, Mapping[str, Any]]:
    reason = promotion_block(cand_key, cand_entry)
    effective_entry: Mapping[str, Any] = cand_entry
    if _flag(cand_entry.get("ring1_enclave_permanent"), default=False):
        reason = "ring1_enclave_permanent"
        effective_entry = {**cand_entry, "disposition": "ring1_enclave_permanent"}
    elif (
        _has_detected_pii_columns(cand_entry)
        and _BLOCK_SEVERITY.get(reason or "", 0) < _BLOCK_SEVERITY["individual_pii_detected"]
    ):
        reason = "individual_pii_detected"
        effective_entry = {**cand_entry, "pii_status": "confirmed"}
    elif reason in {"ring1_enclave_permanent", "individual_pii_detected"}:
        # Propagate part-key path/PII blocks so parent-key callers cannot miss them.
        parent_reason = promotion_block(parent_key, effective_entry)
        if _BLOCK_SEVERITY.get(parent_reason or "", 0) < _BLOCK_SEVERITY[reason]:
            marker = (
                {"disposition": "ring1_enclave_permanent"}
                if reason == "ring1_enclave_permanent"
                else {"pii_status": "confirmed"}
            )
            effective_entry = {**effective_entry, **marker}
    return _BLOCK_SEVERITY.get(reason or "", 0), effective_entry


def resolve_source_catalog_entry(
    source_catalog: Mapping[str, Mapping[str, Any]] | None,
    key: str,
) -> Mapping[str, Any] | None:
    """Resolve an exact catalog entry or fail-closed virtual parent from multipart siblings.

    Looks up ``key`` directly first. When absent (and ``key`` is not itself a ``.parts.json``,
    ``.manifest.json``, or ``.part<digits>`` key), matches case-insensitive siblings via
    ``fold_security_text``. Returns the strictest failing sibling if any sibling is restricted,
    PII-flagged, or unreviewed; returns a quarantine sentinel for corrupt non-Mapping entries;
    and requires a manifest plus contiguous ``0..N-1`` part indices matching any declared
    ``part_count`` / ``expected_parts`` / ``parts`` before returning the manifest entry.
    """
    if not isinstance(source_catalog, Mapping) or not isinstance(key, str) or not key:
        return None
    if key in source_catalog:
        exact = source_catalog[key]
        return exact if isinstance(exact, Mapping) else dict(_FAIL_CLOSED_ENTRY)
    target_folded = fold_security_text(key)
    if _MULTIPART_KEY_RE.search(target_folded):
        return None

    manifest_keys = {f"{target_folded}.parts.json", f"{target_folded}.manifest.json"}
    part_prefix = f"{target_folded}.part"
    manifest_candidates: list[tuple[str, Mapping[str, Any]]] = []
    part_candidates: list[tuple[str, Mapping[str, Any], int]] = []
    for cand_key, cand_entry in source_catalog.items():
        if not isinstance(cand_key, str):
            continue
        cand_folded = fold_security_text(cand_key)
        is_manifest = cand_folded in manifest_keys
        part_idx: int | None = None
        if not is_manifest and cand_folded.startswith(part_prefix):
            suffix = cand_folded[len(part_prefix) :]
            if _PART_INDEX_RE.fullmatch(suffix):
                part_idx = int(suffix)
        if not is_manifest and part_idx is None:
            continue
        if not isinstance(cand_entry, Mapping):
            return dict(_FAIL_CLOSED_ENTRY)
        if is_manifest:
            manifest_candidates.append((cand_key, cand_entry))
        else:
            part_candidates.append((cand_key, cand_entry, part_idx))

    all_siblings = sorted(
        [*manifest_candidates, *((k, e) for k, e, _ in part_candidates)],
        key=lambda item: item[0],
    )
    if not all_siblings:
        return None

    worst_rank = 0
    worst_entry: Mapping[str, Any] | None = None
    for cand_key, cand_entry in all_siblings:
        rank, effective_entry = _screen_sibling_entry(key, cand_key, cand_entry)
        if rank > worst_rank:
            worst_rank = rank
            worst_entry = effective_entry
    if worst_entry is not None:
        return worst_entry

    if not manifest_candidates or not part_candidates:
        return None
    indices = [idx for _, _, idx in part_candidates]
    unique_indices = set(indices)
    if len(indices) != len(unique_indices) or unique_indices != set(range(max(unique_indices) + 1)):
        return None
    manifest_candidates.sort(key=lambda item: item[0])
    if any(
        not _manifest_parts_complete(entry, part_prefix, unique_indices)
        for _, entry in manifest_candidates
    ):
        return None
    return manifest_candidates[0][1]


def parent_manifest_license_state(
    parent_key: str,
    *sources: Mapping[str, Any] | None,
    fallback_license: str = "",
) -> dict[str, Any]:
    """Compute authoritative ``.parts.json`` license inheritance metadata (fail-closed)."""
    explicit_lics: list[str] = []
    for src in sources:
        if not isinstance(src, Mapping):
            continue
        for field in ("license_class", "license_tag"):
            lic = _clean_scalar_str(src.get(field))
            if lic:
                explicit_lics.append(lic)
    restricted = next((lic for lic in explicit_lics if is_license_restricted(lic)), None)
    non_public = next((lic for lic in explicit_lics if lic not in PUBLIC_LICENSE_CLASSES), None)
    parent_lic = (
        restricted
        or non_public
        or (explicit_lics[0] if explicit_lics else _clean_scalar_str(fallback_license))
    )
    parent_lic_explicit = bool(explicit_lics)
    combined_disp = classify_raw_object_disposition(
        parent_key,
        entry_metadata=sources[0] if len(sources) > 0 and isinstance(sources[0], Mapping) else None,
        report_metadata=(
            sources[1] if len(sources) > 1 and isinstance(sources[1], Mapping) else None
        ),
    )
    all_allow_public = combined_disp.allow_public_silver and all(
        classify_raw_object_disposition(parent_key, entry_metadata=src).allow_public_silver
        for src in sources[2:]
        if isinstance(src, Mapping)
    )
    can_inherit = (
        parent_lic_explicit
        and all(lic in PUBLIC_LICENSE_CLASSES for lic in explicit_lics)
        and parent_lic in PUBLIC_LICENSE_CLASSES
        and all_allow_public
        and not any(has_explicit_pii_or_quarantine(src) for src in sources)
    )
    return {
        "license_class": parent_lic,
        "license_class_explicit": parent_lic_explicit,
        "parent_can_inherit": can_inherit,
    }


def expand_parts_slice_entries(
    manifest_key: str,
    parts_doc: Mapping[str, Any],
    data_objects: Mapping[str, Any],
    parent_manifest: Mapping[str, Any] | None,
    parent_report: Mapping[str, Any] | None,
    *,
    parent_lineage_keys: list[str],
    fallback_license: str = "",
    parent_lic_info: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build per-slice manifest metadata with fail-closed license inheritance."""
    resolved_lic_info = (
        dict(parent_lic_info)
        if parent_lic_info is not None
        else parent_manifest_license_state(
            manifest_key,
            parent_manifest,
            parent_report,
            parts_doc,
            fallback_license=fallback_license,
        )
    )
    parent_url = str((parent_report or {}).get("url") or "")
    parent_artifact = str((parent_report or {}).get("parquet_artifact") or "")
    parent_slug = str((parent_report or {}).get("source_slug") or "")
    slices: dict[str, dict[str, Any]] = {}
    for part in parts_doc.get("parts") or []:
        prk = str(part.get("r2_key") or "")
        live_part = data_objects.get(prk) if prk else None
        if live_part is None:
            continue
        pbytes = int(part.get("bytes") or 0)
        if pbytes != live_part.size:
            raise ValueError(
                f"Slice byte mismatch in {manifest_key} for {prk}: {pbytes} != {live_part.size}"
            )
        slices[prk] = {
            "bytes": live_part.size,
            "sha256": str(part.get("sha256") or "").lower(),
            "etag": live_part.etag,
            "parent_parts_key": manifest_key,
            **resolved_lic_info,
            "lineage_keys": parent_lineage_keys,
            "url": parent_url,
            "parquet_artifact": parent_artifact,
            "source_slug": parent_slug,
        }
    return slices


def resolve_part_license_class(
    old_obj: Mapping[str, Any] | None,
    rep_obj: Mapping[str, Any] | None,
    sinfo: Mapping[str, Any] | None,
    *,
    allow_public_silver: bool,
    fallback_license: str,
) -> str:
    """Resolve a slice/manifest license class, inheriting verified public manifests safely."""
    base_lic = (
        _clean_scalar_str((old_obj or {}).get("license_class"))
        or _clean_scalar_str((rep_obj or {}).get("license_class"))
        or _clean_scalar_str((sinfo or {}).get("license_class"))
        or _clean_scalar_str(fallback_license)
    )
    if not sinfo:
        return base_lic
    parent_lic = _clean_scalar_str(sinfo.get("license_class"))
    if sinfo.get("license_class_explicit") and parent_lic not in PUBLIC_LICENSE_CLASSES:
        if is_license_restricted(parent_lic) or not is_license_restricted(base_lic):
            return parent_lic
        return base_lic
    if (
        sinfo.get("parent_can_inherit")
        and parent_lic in PUBLIC_LICENSE_CLASSES
        and is_license_restricted(base_lic)
        and allow_public_silver
        and not has_explicit_pii_or_quarantine(old_obj)
        and not has_explicit_pii_or_quarantine(rep_obj)
    ):
        return parent_lic
    return base_lic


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
            if _is_blocked_status(entry.get(field)):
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
        metadata = (
            resolve_source_catalog_entry(source_catalog, fold_security_text(source))
            if source_catalog
            else None
        )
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
