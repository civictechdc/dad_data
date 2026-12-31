"""Require explicit public licensing and honor review holds before Silver promotion."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import Any
from urllib.parse import urlsplit

import numpy as np
import pandas as pd

from r2_silver_intake.cli._raw_pii_markers import scan_raw_pii_markers
from r2_silver_intake.cli.raw_disposition_taxonomy import classify_raw_object_disposition
from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path
from r2_silver_intake.intake.oracle import lookup_mirror_quarantine_or_remap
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
                    elif inputs and isinstance(item, str) and item.startswith(("raw/", "r2://")):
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


def public_denial(key: str, *records: Mapping[str, Any] | None) -> str | None:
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
    signals = scan_raw_pii_markers(key, *entries)
    if signals.enclave_marker:
        return "individual_pii_detected"
    if signals.unreviewed:
        return "quarantine_unreviewed"
    return None


def public_raw_denial(
    key: str,
    record: Mapping[str, Any] | None = None,
    *,
    source_catalog: Mapping[str, Mapping[str, Any]] | None = None,
) -> str | None:
    """Apply raw routing and nested review evidence to both an archive and its member."""
    if key.startswith("r2://"):
        key = urlsplit(key).path
    key = normalize_r2_key_path(key)
    parent = key.partition("::")[0].strip()
    if not parent or parent.startswith("silver_private/"):
        return "quarantine_unreviewed"
    for source in (parent, key) if parent != key else (key,):
        metadata = source_catalog.get(source) if source_catalog else None
        decision = classify_raw_object_disposition(
            source, entry_metadata=metadata, report_metadata=record
        )
        if not decision.allow_public_silver:
            # A reviewed geographic correction can resolve only a misfiling. The
            # independent scan below still enforces license, PII and review holds.
            if (
                decision.disposition != "quarantine_misfiled"
                or not lookup_mirror_quarantine_or_remap(source)[1]
            ):
                return decision.disposition
        if reason := public_denial(source, metadata, record):
            return reason
    return None


def promotion_block(
    key: str,
    record: Mapping[str, Any] | None,
    *evidence: Mapping[str, Any] | None,
) -> str | None:
    """Promotions additionally require a reviewed public license for each source."""
    if denial := public_denial(key, record, *evidence):
        return denial
    if not record or "license_class" not in record:
        return "unreviewed_license"
    for entry, _ in _metadata(record, *evidence):
        for field in ("license_class", "license_tag"):
            if field in entry and str(entry[field]).strip().lower() not in PUBLIC_LICENSE_CLASSES:
                return "unreviewed_license"
    return None


def referenced_keys(*records: Mapping[str, Any] | None) -> set[str]:
    """Collect every source referenced in a receipt, excluding Silver output keys."""
    keys: set[str] = set()

    def add(value: Any) -> None:
        if not isinstance(value, str):
            return
        key = value.strip()
        if key.startswith("r2://"):
            key = urlsplit(key).path.lstrip("/")
        if key and not key.startswith(("silver/v1/", "silver_private/")):
            keys.add(key)

    for entry, source in _metadata(*records):
        add(entry.get("source_r2_key"))
        add(entry.get("raw_r2_key"))
        if source:
            add(entry.get("r2_key"))
            add(entry.get("key"))
        for field in ("source_r2_keys", "raw_r2_keys", "raw_sha256", "raw_input_sha256"):
            values = entry.get(field)
            if isinstance(values, (list, tuple, Mapping, np.ndarray)):
                for value in values:
                    add(value)
        urls = entry.get("source_urls")
        if isinstance(urls, (list, tuple, np.ndarray)):
            for url in urls:
                if isinstance(url, str) and url.strip().startswith("r2://"):
                    add(url)
    return keys
