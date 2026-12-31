"""Require explicit public licensing and honor review holds before Silver promotion."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import Any

import numpy as np
import pandas as pd

from r2_silver_intake.cli._raw_pii_markers import scan_raw_pii_markers
from r2_silver_intake.cli._source_keys import InvalidSourceKey, canonical_source_key, source_id
from r2_silver_intake.cli.raw_disposition_taxonomy import classify_raw_object_disposition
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
    """A hold on any individual member or any enclosing archive blocks the source."""
    try:
        parts = canonical_source_key(key).split("::")
    except InvalidSourceKey:
        return "quarantine_unreviewed"
    checks = dict.fromkeys(parts)
    for depth in range(2, len(parts) + 1):
        checks["::".join(parts[:depth])] = None
    for source in checks:
        metadata = source_catalog.get(source.lower()) if source_catalog else None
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
    """Keep web links intact for checks on the host, path and query."""
    return {
        url
        for entry, _ in _metadata(*records)
        for field in ("source_urls", "derived_from", "raw_r2_keys", "source_r2_keys")
        for url in _source_values(entry, field)
        if url.lower().startswith(("https://", "http://"))
    }


def referenced_keys(*records: Mapping[str, Any] | None, include_silver: bool = False) -> set[str]:
    """Collect canonical inputs. Public Silver dependencies are needed during release merge."""
    keys: set[str] = set()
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
        )
        if source:
            fields += ("r2_key", "key")
        for field in fields:
            for value in _source_values(entry, field):
                if not value or value.lower().startswith(("http://", "https://")):
                    continue
                key = canonical_source_key(value)
                if (
                    field == "source_urls"
                    and not value.lower().startswith("r2://")
                    and not key.lower().startswith(("silver/v1/", "silver_private/", "raw/"))
                ):
                    continue
                if include_silver or not key.lower().startswith("silver/v1/"):
                    keys.add(key)
    return keys
