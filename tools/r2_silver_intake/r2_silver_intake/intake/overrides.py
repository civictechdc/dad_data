"""Stdlib-only declarative intake override loader and matcher (zero third-party deps)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import fnmatch
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path

SheetRole = Literal["data", "doc"]
DEFAULT_OVERRIDES_PATH: Path = Path(__file__).with_name("overrides.json")
_VALID_SHEET_ROLES: frozenset[str] = frozenset({"data", "doc"})
_ALLOWED_ENTRY_KEYS: frozenset[str] = frozenset(
    {
        "match_r2_key",
        "match_glob",
        "format",
        "delimiter",
        "has_header",
        "header_rows",
        "skip_sheets",
        "sheet_roles",
        "fixed_widths",
        "json_record_path",
        "bad_rows_allowed",
        "remap_state",
        "remap_county",
        "remap_cycle",
        "remap_route",
        "reason",
    }
)


@dataclass(frozen=True)
class IntakeOverride:
    """Versioned per-key or glob override pinned for an ambiguous raw input."""

    reason: str
    match_r2_key: str | None = None
    match_glob: str | None = None
    format: str | None = None
    delimiter: str | None = None
    has_header: bool | None = None
    header_rows: tuple[int, ...] | None = None
    skip_sheets: tuple[str, ...] | None = None
    sheet_roles: Mapping[str, SheetRole] | None = None
    fixed_widths: tuple[tuple[str, int, int], ...] | None = None
    json_record_path: tuple[str, ...] | None = None
    bad_rows_allowed: int = 0
    remap_state: str | None = None
    remap_county: str | None = None
    remap_cycle: str | None = None
    remap_route: str | None = None

    def __post_init__(self) -> None:
        if self.sheet_roles is not None and not isinstance(self.sheet_roles, MappingProxyType):
            object.__setattr__(self, "sheet_roles", MappingProxyType(dict(self.sheet_roles)))


def _opt_str(raw: Mapping[str, Any], key: str, idx: int, *, strip: bool = False) -> str | None:
    val = raw.get(key)
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"override[{idx}].{key} must be a non-empty string.")
    return val.strip() if strip else val


def _parse_entry(raw: Any, idx: int) -> IntakeOverride:
    if not isinstance(raw, Mapping):
        raise ValueError(f"override[{idx}] must be a JSON object.")
    unknown = sorted(set(raw.keys()) - _ALLOWED_ENTRY_KEYS)
    if unknown:
        raise ValueError(f"override[{idx}] contains unknown field(s): {unknown}")

    reason = raw.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"override[{idx}].reason is required and must be non-empty.")

    match_r2_key = _opt_str(raw, "match_r2_key", idx)
    match_glob = _opt_str(raw, "match_glob", idx)
    if match_r2_key is None and match_glob is None:
        raise ValueError(f"override[{idx}] must set match_r2_key and/or match_glob.")

    raw_delim = raw.get("delimiter")
    if raw_delim is not None and (not isinstance(raw_delim, str) or len(raw_delim) == 0):
        raise ValueError(f"override[{idx}].delimiter must be a non-empty string.")
    delimiter = raw_delim

    has_header = raw.get("has_header")
    if has_header is not None and not isinstance(has_header, bool):
        raise ValueError(f"override[{idx}].has_header must be a boolean.")

    bad_rows_allowed = raw.get("bad_rows_allowed", 0)
    if (
        isinstance(bad_rows_allowed, bool)
        or not isinstance(bad_rows_allowed, int)
        or bad_rows_allowed < 0
    ):
        raise ValueError(f"override[{idx}].bad_rows_allowed must be a non-negative integer.")

    header_rows: tuple[int, ...] | None = None
    if raw.get("header_rows") is not None:
        hr = raw["header_rows"]
        if not isinstance(hr, list) or not all(
            isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in hr
        ):
            raise ValueError(f"override[{idx}].header_rows must be a list of non-negative ints.")
        header_rows = tuple(hr)

    skip_sheets: tuple[str, ...] | None = None
    if raw.get("skip_sheets") is not None:
        ss = raw["skip_sheets"]
        if not isinstance(ss, list) or not all(isinstance(v, str) and v.strip() for v in ss):
            raise ValueError(f"override[{idx}].skip_sheets must be a list of non-empty strings.")
        skip_sheets = tuple(ss)

    sheet_roles: Mapping[str, SheetRole] | None = None
    if raw.get("sheet_roles") is not None:
        sr = raw["sheet_roles"]
        if not isinstance(sr, Mapping):
            raise ValueError(f"override[{idx}].sheet_roles must be a mapping.")
        parsed_roles: dict[str, SheetRole] = {}
        for sname, role in sr.items():
            if not isinstance(sname, str) or not sname.strip() or role not in _VALID_SHEET_ROLES:
                raise ValueError(
                    f"override[{idx}].sheet_roles entry {sname!r}: {role!r} is invalid."
                )
            parsed_roles[sname] = role
        sheet_roles = MappingProxyType(parsed_roles)

    fixed_widths: tuple[tuple[str, int, int], ...] | None = None
    if raw.get("fixed_widths") is not None:
        fw = raw["fixed_widths"]
        if not isinstance(fw, list):
            raise ValueError(f"override[{idx}].fixed_widths must be a list of [name, start, end].")
        parsed_fw: list[tuple[str, int, int]] = []
        for spec in fw:
            if (
                not isinstance(spec, (list, tuple))
                or len(spec) != 3
                or not isinstance(spec[0], str)
                or not spec[0].strip()
                or isinstance(spec[1], bool)
                or isinstance(spec[2], bool)
                or not isinstance(spec[1], int)
                or not isinstance(spec[2], int)
                or spec[1] < 0
                or spec[2] <= spec[1]
            ):
                raise ValueError(f"override[{idx}].fixed_widths entry {spec!r} is invalid.")
            parsed_fw.append((spec[0], spec[1], spec[2]))
        fixed_widths = tuple(parsed_fw)

    json_record_path: tuple[str, ...] | None = None
    if raw.get("json_record_path") is not None:
        jp = raw["json_record_path"]
        if not isinstance(jp, list) or not all(isinstance(v, str) and v.strip() for v in jp):
            raise ValueError(
                f"override[{idx}].json_record_path must be a list of non-empty strings."
            )
        json_record_path = tuple(jp)

    return IntakeOverride(
        reason=reason.strip(),
        match_r2_key=match_r2_key,
        match_glob=match_glob,
        format=_opt_str(raw, "format", idx),
        delimiter=delimiter,
        has_header=has_header,
        header_rows=header_rows,
        skip_sheets=skip_sheets,
        sheet_roles=sheet_roles,
        fixed_widths=fixed_widths,
        json_record_path=json_record_path,
        bad_rows_allowed=bad_rows_allowed,
        remap_state=_opt_str(raw, "remap_state", idx, strip=True),
        remap_county=_opt_str(raw, "remap_county", idx, strip=True),
        remap_cycle=_opt_str(raw, "remap_cycle", idx, strip=True),
        remap_route=_opt_str(raw, "remap_route", idx, strip=True),
    )


def load_intake_overrides(path: Path | str | None = None) -> tuple[IntakeOverride, ...]:
    """Load and validate declarative intake overrides from JSON."""
    if path is None:
        if not DEFAULT_OVERRIDES_PATH.is_file():
            return ()
        target = DEFAULT_OVERRIDES_PATH
    else:
        target = Path(path)
        if not target.is_file():
            raise FileNotFoundError(f"Overrides file not found: {target}")
    payload = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        entries = payload
    elif isinstance(payload, Mapping) and isinstance(payload.get("overrides"), list):
        entries = payload["overrides"]
    else:
        raise ValueError(
            "Overrides JSON must be a list or an object containing an 'overrides' list."
        )
    return tuple(_parse_entry(entry, idx) for idx, entry in enumerate(entries))


def match_intake_override(
    r2_key: str,
    overrides: Sequence[IntakeOverride],
) -> IntakeOverride | None:
    """Return the first exact ``match_r2_key`` (or CI) override, else first ``match_glob``."""
    norm_key = normalize_r2_key_path(r2_key)
    norm_low = norm_key.lower()
    for ov in overrides:
        if ov.match_r2_key is not None and normalize_r2_key_path(ov.match_r2_key) == norm_key:
            return ov
    for ov in overrides:
        if (
            ov.match_r2_key is not None
            and normalize_r2_key_path(ov.match_r2_key).lower() == norm_low
        ):
            return ov
    for ov in overrides:
        if ov.match_glob is not None and fnmatch.fnmatchcase(
            norm_key, normalize_r2_key_path(ov.match_glob)
        ):
            return ov
    for ov in overrides:
        if ov.match_glob is not None and fnmatch.fnmatchcase(
            norm_low, normalize_r2_key_path(ov.match_glob).lower()
        ):
            return ov
    return None
