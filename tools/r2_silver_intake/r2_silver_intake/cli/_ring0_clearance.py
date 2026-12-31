"""Require explicit public licensing and honor review holds before Silver promotion."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import Any
from urllib.parse import urlsplit

from r2_silver_intake.cli._raw_pii_markers import scan_raw_pii_markers
from r2_silver_intake.intake.pii_policy import is_license_restricted

# Only reviewed public catalog classes qualify. Never infer permission from a filename.
PUBLIC_LICENSE_CLASSES = frozenset(
    {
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
        if key in lookup:
            raise ValueError("Ambiguous Silver promotion catalog. Resolve duplicate source keys.")
        lookup[key] = row
    return lookup


def _metadata(*records: Mapping[str, Any] | None) -> Iterator[Mapping[str, Any]]:
    """Inspect the same source lists the lineage reader uses, including nested review holds."""
    for entry in records:
        if not isinstance(entry, Mapping):
            continue
        yield entry
        for field in ("extra", "extra_meta", "record"):
            nested = entry.get(field)
            if isinstance(nested, Mapping):
                yield from _metadata(nested)
        for field in ("raw_sources", "direct_inputs", "raw_inputs"):
            sources = entry.get(field)
            if isinstance(sources, list):
                yield from _metadata(*sources)


def promotion_block(
    key: str,
    record: Mapping[str, Any] | None,
    *evidence: Mapping[str, Any] | None,
) -> str | None:
    """Require a licensed record. A denial in any other source takes precedence."""
    entries = list(_metadata(record, *evidence))
    for entry in entries:
        for field in ("license_class", "license_tag"):
            if field not in entry:
                continue
            value = str(entry[field]).strip().lower()
            if is_license_restricted(value):
                return "restricted_license"
            if value not in PUBLIC_LICENSE_CLASSES:
                return "unreviewed_license"
        if "allow_public_silver" in entry and entry["allow_public_silver"] is not True:
            return "quarantine_unreviewed"
        if entry.get("quarantine_reason") or entry.get("quarantined") is True:
            return "quarantine_unreviewed"
        for field in ("disposition", "route", "status"):
            status = str(entry.get(field, "")).strip().lower()
            if status.startswith(("quarantine", "ring1_", "hold_", "skip_permanent")):
                return "quarantine_unreviewed"
    if not record or "license_class" not in record:
        return "unreviewed_license"
    signals = scan_raw_pii_markers(key, *entries)
    if signals.enclave_marker:
        return "individual_pii_detected"
    if signals.unreviewed:
        return "quarantine_unreviewed"
    return None


def referenced_keys(*records: Mapping[str, Any] | None) -> set[str]:
    """Include all declared source keys, even when a sibling list omits one."""
    keys = set()
    for entry in _metadata(*records):
        if key := entry.get("source_r2_key"):
            keys.add(str(key).strip())
        for field in ("source_r2_keys", "raw_r2_keys", "raw_sha256", "raw_input_sha256"):
            values = entry.get(field)
            if isinstance(values, (list, tuple, Mapping)):
                keys.update(str(k).strip() for k in values if k)
        for url in entry.get("source_urls") or ():
            parts = urlsplit(str(url))
            if parts.scheme == "r2":
                keys.add(parts.path.lstrip("/"))
    return keys
