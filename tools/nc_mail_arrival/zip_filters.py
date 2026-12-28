"""Pure filename filters for North Carolina absentee ZIP archive ingestion."""

from __future__ import annotations

from collections.abc import Sequence
import re

NC_ABSENTEE_CSV_SUFFIXES: tuple[str, ...] = (".csv", ".txt")
_IGNORED_ZIP_BASENAMES: frozenset[str] = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
_WINDOWS_DRIVE_PREFIX_RE = re.compile(r"\A[A-Za-z]:")


def is_unsafe_zip_member(member_name: str) -> bool:
    """Return True for absolute paths, drive prefixes, NUL bytes, or '..' traversal segments."""
    if "\x00" in member_name:
        return True
    normalized = member_name.replace("\\", "/")
    if normalized.startswith("/") or _WINDOWS_DRIVE_PREFIX_RE.match(normalized):
        return True
    return any(seg == ".." for seg in normalized.split("/"))


def is_ignored_zip_member(member_name: str) -> bool:
    """Return True for unsafe paths, directories, AppleDouble forks, __MACOSX, and OS metadata."""
    if is_unsafe_zip_member(member_name):
        return True
    normalized = member_name.replace("\\", "/")
    if not normalized or normalized.endswith("/"):
        return True
    segments = [seg for seg in normalized.split("/") if seg]
    if not segments:
        return True
    if any(seg.upper() == "__MACOSX" for seg in segments):
        return True
    basename = segments[-1]
    if basename.startswith("._"):
        return True
    return basename.lower() in _IGNORED_ZIP_BASENAMES


def select_nc_zip_csv_members(namelist: Sequence[str]) -> list[str]:
    """Return sorted valid CSV/TXT member names; fail closed on traversal or absolute paths."""
    selected: list[str] = []
    for name in sorted(namelist):
        if is_unsafe_zip_member(name):
            raise ValueError(f"Unsafe ZIP member path rejected: {name!r}")
        if is_ignored_zip_member(name):
            continue
        if name.replace("\\", "/").lower().endswith(NC_ABSENTEE_CSV_SUFFIXES):
            selected.append(name)
    return selected
