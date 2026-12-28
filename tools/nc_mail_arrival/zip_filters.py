"""Pure filename filters for North Carolina absentee ZIP archive ingestion."""

from __future__ import annotations

from collections.abc import Sequence

NC_ABSENTEE_CSV_SUFFIXES: tuple[str, ...] = (".csv", ".txt")
_IGNORED_ZIP_BASENAMES: frozenset[str] = frozenset({".ds_store", "thumbs.db", "desktop.ini"})


def is_ignored_zip_member(member_name: str) -> bool:
    """Return True for directories, macOS AppleDouble forks, __MACOSX paths, and OS metadata."""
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
    """Return sorted valid CSV/TXT member names while preserving original archive paths."""
    selected: list[str] = []
    for name in sorted(namelist):
        if is_ignored_zip_member(name):
            continue
        if name.replace("\\", "/").lower().endswith(NC_ABSENTEE_CSV_SUFFIXES):
            selected.append(name)
    return selected
