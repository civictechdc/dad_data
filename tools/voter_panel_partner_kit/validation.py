"""Check what goes into a Partner Kit export; anything that is not plainly valid is a ValueError.

Standard library only. The text checks use `fullmatch` because `$` lets a final line break through.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from pathlib import Path
import re
from typing import Any

DEFAULT_MIN_CELL_K: int = 11


def validate_state_abbr(value: Any) -> str:
    """Return a 2-letter state code in upper case."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]{2}", value):
        raise ValueError(f"Invalid state_abbr {value!r}; expected a 2-letter state code.")
    return value.upper()


def validate_iso_date(value: Any, *, label: str) -> str:
    """Return a day that exists. `fromisoformat` alone would also take 20241105 or 2024-W45-2."""
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (TypeError, ValueError):
        pass
    raise ValueError(f"Invalid {label} {value!r}; expected an ISO YYYY-MM-DD string.")


def validate_memory_limit(value: Any) -> str:
    size = r"\d+(\.\d+)? *(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)"
    if not isinstance(value, str) or not re.fullmatch(size, value, re.IGNORECASE):
        raise ValueError(f"Invalid duckdb_memory_limit {value!r}; expected e.g. '2GB' or '512MB'.")
    return value


def validate_local_snapshot_path(path: str | Path, *, label: str) -> Path:
    raw = str(path).strip()
    if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:/", raw):
        raise ValueError(
            f"Partner Kit forbids remote/network URIs ({label}={raw!r}); "
            "pass a local file path inside your firewall."
        )
    resolved = Path(raw).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Missing local {label} snapshot file: {resolved}")
    return resolved


def _is_whole_number(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_min_k(value: Any) -> int:
    """Return the smallest count that may be shown. No caller can go below 11."""
    if not _is_whole_number(value) or value < DEFAULT_MIN_CELL_K:
        raise ValueError(
            f"Partner Kit enforces minimum cell threshold k >= {DEFAULT_MIN_CELL_K} as a whole "
            f"number (got {value!r})."
        )
    return value


def validate_counts(counts_by_name: Mapping[str, Mapping[Any, Any]]) -> None:
    """Refuse a count like NaN, True or 5.0: `1 <= NaN < 11` is False, so it would be shown."""
    for name, counts in counts_by_name.items():
        for key, count in counts.items():
            if not _is_whole_number(count) or count < 0:
                raise ValueError(
                    f"Invalid count {count!r} in {name} for {key}; expected a whole number >= 0."
                )
