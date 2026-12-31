"""Compare source identities without changing the object names used for downloads."""

from __future__ import annotations

import posixpath
import re
from urllib.parse import unquote

from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path

_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")


class InvalidSourceKey(ValueError):
    """A source path cannot be interpreted safely."""


def decode_source(value: str) -> str:
    """Unwrap repeated URL quoting, rejecting ambiguous or excessively nested inputs."""
    for _ in range(16):
        if "\x00" in value or _BAD_ESCAPE.search(value):
            raise InvalidSourceKey("Malformed source path")
        if "%" not in value:
            return value
        try:
            value = unquote(value, errors="strict")
        except UnicodeDecodeError as exc:
            raise InvalidSourceKey("Invalid source encoding") from exc
    raise InvalidSourceKey("Excessive source encoding depth")


def canonical_source_key(value: str) -> str:
    """Resolve each member separately so '..' cannot escape an archive or bucket."""
    parts = []
    for segment in decode_source(value).split("::"):
        segment = segment.strip()
        if segment.lower().startswith("r2://"):
            bucket, _, segment = segment[5:].partition("/")
            if not bucket.strip():
                raise InvalidSourceKey("Missing R2 bucket")
        raw = normalize_r2_key_path(segment)
        path = posixpath.normpath(raw)
        if raw.lower().startswith("silver_private/") and not path.lower().startswith(
            "silver_private/"
        ):
            raise InvalidSourceKey("Cannot leave the private Silver prefix")
        if path in {".", ".."} or path.startswith("../"):
            raise InvalidSourceKey("Empty source or path outside source root")
        parts.append(path)
    return "::".join(parts)


def source_id(value: str) -> str:
    """Case-insensitive comparison key for catalog and lineage checks only."""
    return canonical_source_key(value).lower()
