"""Read local partner column mappings and state presets."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import importlib
import json
from pathlib import Path
import re
from typing import Any

# ---------------------------------------------------------------------------
# Pure-Stdlib Column Mapping Presets & Minimal YAML/JSON Loader
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ColumnMapping:
    """Flexible snapshot column mapping for L2, Catalist, TargetSmart, or state rolls."""

    voter_id: str
    county_fips: str
    status: str
    status_reason: str | None = None
    age: str | None = None
    birth_year: str | None = None
    dob: str | None = None
    party: str | None = None
    race: str | None = None
    ethnicity: str | None = None
    confidential_ind: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    zip5: str | None = None
    self_reported_race_certified: bool = False
    race_taxonomy_vintage: str = "state_voter_file_legacy"
    county_fips_prefix: str | None = None
    county_code_map: Mapping[str, str] = field(default_factory=dict)
    allow_fips_suffix_padding: bool = True
    status_map: Mapping[str, str] = field(default_factory=dict)
    party_map: Mapping[str, str] = field(default_factory=dict)
    race_map: Mapping[str, str] = field(default_factory=dict)


PRESET_MAPPINGS: dict[str, dict[str, Any]] = {
    "generic": {
        "voter_id": "voter_id",
        "county_fips": "county_fips_2022",
        "status": "registration_status",
        "status_reason": "status_reason",
        "age": "age",
        "birth_year": "birth_year",
        "dob": "dob",
        "party": "party",
        "race": None,
        "ethnicity": None,
        "confidential_ind": "confidential_ind",
        "self_reported_race_certified": False,
        "race_taxonomy_vintage": "state_voter_file_legacy",
    },
    "l2": {
        "voter_id": "LALVOTERID",
        "county_fips": "County_FIPS",
        "status": "Voters_Active",
        "status_reason": None,
        "age": "Voters_Age",
        "birth_year": None,
        "dob": "Voters_BirthDate",
        "party": "Parties_Description",
        # L2 ethnic fields are modeled, NOT self-reported: omit race by default.
        "race": None,
        "ethnicity": None,
        "confidential_ind": None,
        "self_reported_race_certified": False,
        "race_taxonomy_vintage": "state_voter_file_legacy",
        "status_map": {"A": "ACTIVE", "I": "INACTIVE", "TRUE": "ACTIVE", "FALSE": "INACTIVE"},
    },
    "catalist": {
        "voter_id": "DWID",
        "county_fips": "COUNTY_FIPS",
        "status": "VOTERSTATUS",
        "status_reason": None,
        "age": "AGE",
        "birth_year": None,
        "dob": "BIRTHDATE",
        "party": "PARTY",
        # Catalist race is modeled unless partner explicitly maps state self-reported race.
        "race": None,
        "ethnicity": None,
        "confidential_ind": None,
        "self_reported_race_certified": False,
        "race_taxonomy_vintage": "state_voter_file_legacy",
    },
    "targetsmart": {
        "voter_id": "voterbase_id",
        "county_fips": "county_fips",
        "status": "vb_vf_voter_status",
        "status_reason": None,
        "age": "vb_voterbase_age",
        "birth_year": None,
        "dob": "vb_voterbase_dob",
        "party": "vb_vf_party",
        "race": None,
        "ethnicity": None,
        "confidential_ind": None,
        "self_reported_race_certified": False,
        "race_taxonomy_vintage": "state_voter_file_legacy",
    },
    "nc_sbe": {
        "voter_id": "ncid",
        "county_fips": "county_fips_2022",
        "status": "status_cd",
        "status_reason": "voter_status_reason_desc",
        "age": "age_at_year_end",
        "birth_year": "birth_year",
        "dob": None,
        "party": "party_cd",
        "race": "race_code",
        "ethnicity": "ethnic_code",
        "confidential_ind": "confidential_ind",
        "self_reported_race_certified": True,
        "race_taxonomy_vintage": "state_voter_file_legacy",
        # NC SBE status 'S' (Temporary) maps to OTHER by default so strict active-voter
        # denominators are not inflated; opt in via include_nc_temporary_as_active=True
        # or mapping_file status_map override.
        "status_map": {
            "A": "ACTIVE",
            "I": "INACTIVE",
            "R": "REMOVED",
            "D": "REMOVED",
            "S": "OTHER",
        },
    },
}


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val or val.lower() in {"null", "~", "none"}:
        return None
    if val.lower() == "true":
        return True
    if val.lower() == "false":
        return False
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def parse_simple_yaml_or_json(text: str) -> dict[str, Any]:
    """Parse JSON or flat/nested YAML mapping files using pure Python stdlib."""
    stripped = text.lstrip()
    if stripped.startswith("{"):
        loaded = json.loads(text)
        if not isinstance(loaded, dict):
            raise ValueError("Mapping file root must be a JSON/YAML object.")
        return loaded

    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        if "\t" in cleaned[:indent]:
            raise ValueError(f"Tab indentation is unsupported in YAML mapping (line {lineno}).")
        body = cleaned.strip()
        if ":" not in body:
            raise ValueError(f"Malformed YAML mapping line {lineno}: {raw_line!r}")
        key_part, val_part = body.split(":", 1)
        key = str(_parse_yaml_scalar(key_part) or "").strip()
        if not key:
            raise ValueError(f"Empty YAML key at line {lineno}.")
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if not val_part.strip():
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _parse_yaml_scalar(val_part)
    return root


def _load_reggie_presets_module() -> Any | None:
    """Lazily load sibling pure-stdlib ``state_schema_presets`` module if present."""
    try:
        return importlib.import_module("state_schema_presets")
    except ImportError:
        return None


def available_presets() -> list[str]:
    """Return sorted list of built-in vendor + Voteshield/reggie state schema presets."""
    names = set(PRESET_MAPPINGS.keys())
    mod = _load_reggie_presets_module()
    if mod is not None:
        names.update(mod.list_reggie_presets())
    return sorted(names)


def load_column_mapping(
    *,
    preset: str = "generic",
    mapping_file: Path | None = None,
    reggie_config_file: Path | None = None,
    include_nc_temporary_as_active: bool = False,
) -> ColumnMapping:
    """Resolve column mapping from a built-in/reggie preset and optional YAML/JSON overlay."""
    merged: dict[str, Any]
    if reggie_config_file is not None:
        mod = _load_reggie_presets_module()
        if mod is None:
            raise RuntimeError("state_schema_presets module is required for reggie_config_file.")
        merged = dict(mod.load_reggie_yaml_file(reggie_config_file))
    elif preset in PRESET_MAPPINGS:
        merged = dict(PRESET_MAPPINGS[preset])
        if preset == "nc_sbe" and include_nc_temporary_as_active:
            status_map_copy = dict(merged.get("status_map") or {})
            status_map_copy["S"] = "ACTIVE"
            merged["status_map"] = status_map_copy
    else:
        mod = _load_reggie_presets_module()
        if mod is not None and preset in mod.REGGIE_STATE_PRESETS:
            merged = dict(
                mod.resolve_state_preset(
                    preset,
                    include_nc_temporary_as_active=include_nc_temporary_as_active,
                )
            )
        else:
            raise ValueError(f"Unknown preset {preset!r}; choose from {available_presets()}.")
    if mapping_file is not None:
        raw = parse_simple_yaml_or_json(Path(mapping_file).read_text(encoding="utf-8"))
        # Support either flat keys or nested under `columns:` section.
        cols_section = raw.get("columns")
        if isinstance(cols_section, dict):
            merged.update(cols_section)
        for k, v in raw.items():
            if k == "columns":
                continue
            if k in {"status_map", "party_map", "race_map"} and isinstance(v, dict):
                merged[k] = {**(merged.get(k) or {}), **v}
            else:
                merged[k] = v

    for req in ("voter_id", "county_fips", "status"):
        if not merged.get(req):
            raise ValueError(f"Column mapping missing required key {req!r}.")

    raw_county_code_map = merged.get("county_code_map") or {}
    county_code_map: dict[str, str] = {}
    for raw_k, raw_v in raw_county_code_map.items():
        k_norm = str(raw_k).strip().upper()
        if re.fullmatch(r"0+[0-9]+", k_norm):
            k_norm = k_norm.lstrip("0") or "0"
        v_norm = str(raw_v).strip()
        if not re.fullmatch(r"\d{5}", v_norm):
            raise ValueError(
                f"Invalid 5-digit county FIPS target {raw_v!r} for county_code_map[{raw_k!r}]."
            )
        county_code_map[k_norm] = v_norm
    allow_pad = bool(merged.get("allow_fips_suffix_padding", not bool(county_code_map)))

    return ColumnMapping(
        voter_id=str(merged["voter_id"]),
        county_fips=str(merged["county_fips"]),
        status=str(merged["status"]),
        status_reason=str(merged["status_reason"]) if merged.get("status_reason") else None,
        age=str(merged["age"]) if merged.get("age") else None,
        birth_year=str(merged["birth_year"]) if merged.get("birth_year") else None,
        dob=str(merged["dob"]) if merged.get("dob") else None,
        party=str(merged["party"]) if merged.get("party") else None,
        race=str(merged["race"]) if merged.get("race") else None,
        ethnicity=str(merged["ethnicity"]) if merged.get("ethnicity") else None,
        confidential_ind=(
            str(merged["confidential_ind"]) if merged.get("confidential_ind") else None
        ),
        first_name=str(merged["first_name"]) if merged.get("first_name") else None,
        last_name=str(merged["last_name"]) if merged.get("last_name") else None,
        zip5=str(merged["zip5"]) if merged.get("zip5") else None,
        self_reported_race_certified=bool(merged.get("self_reported_race_certified", False)),
        race_taxonomy_vintage=str(merged.get("race_taxonomy_vintage") or "state_voter_file_legacy"),
        county_fips_prefix=(
            str(merged["county_fips_prefix"]).zfill(2)
            if merged.get("county_fips_prefix") is not None
            else None
        ),
        county_code_map=county_code_map,
        allow_fips_suffix_padding=allow_pad,
        status_map={
            str(k).strip().upper(): str(v).strip().upper()
            for k, v in (merged.get("status_map") or {}).items()
        },
        party_map={
            str(k).strip().upper(): str(v).strip().upper()
            for k, v in (merged.get("party_map") or {}).items()
        },
        race_map={
            str(k).strip().upper(): str(v).strip().upper()
            for k, v in (merged.get("race_map") or {}).items()
        },
    )
