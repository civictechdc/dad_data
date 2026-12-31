"""Compare source identities without changing the object names used for downloads."""

from __future__ import annotations

import posixpath
import re
from urllib.parse import unquote

from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path

_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")

# Verified Ring-1 individual voter/absentee/roster/pollbook raw prefixes (fail-closed enclave).
RING1_PERMANENT_RAW_PREFIXES: tuple[str, ...] = (
    "raw/fetched-tier-bc/d6_voter_panel/",
    "raw/fetched-tier-bc/pa_voter_file/",
    "raw/fetched-tier-bc/p2/5f_voter_roll_aggs/",
    "raw/fetched-tier-bc/browser_harvest/ga_absentee/",
    "raw/fetched-tier-bc/browser_harvest/oh_absentee/",
    "raw/fetched-tier-bc/tier1_pa/mail_ballots/",
    "raw/fetched-tier-bc/tier10_hcr_crm_ae/hcr_tx_dallas_pii/",
    "raw/fetched-tier-bc/tier2_me/me_2024_2025_ab_voter_files.tar.gz",
    "raw/fetched-tier-bc/tier2_me/me_2026_primary_special_ab_voter_files.tar.gz",
    "raw/fetched-tier-bc/tier4_serp_tx/tx_bandera_2026_voter_rosters_pii.tar.gz",
    "raw/fetched-tier-bc/tier4_serp_tx/tx_lubbock_2026_08_ev_rosters_pii.tar.gz",
    "raw/fetched-tier-bc/tier4_serp_tx/tx_tarrant_2026_voter_rosters_pii.tar.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__geauga__voterfile.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
    "pre2024__mercer__2022__Mercer_County_NJ_TENEX_ePollBook_",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/fl/"
    "2022_Primary_Election_-_City_of_Port_St._Lucie_Voter_List.xlsx",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/fl/"
    "osceola__Osceola_FL_Removed_Voters.xlsx",
)

_RING1_PREFIX_PAIRS: tuple[tuple[str, str, str], ...] = tuple(
    (pref, pref.lower(), pref.lower().removeprefix("raw/")) for pref in RING1_PERMANENT_RAW_PREFIXES
)


class InvalidSourceKey(ValueError):
    """A source path cannot be interpreted safely."""


def matches_ring1_prefix(path_lower: str, *, include_dir_boundary: bool = False) -> str | None:
    """Return the matched Ring-1 permanent prefix (with or without leading ``raw/``), else None."""
    with_slash = f"{path_lower}/" if include_dir_boundary and not path_lower.endswith("/") else ""
    for pref, pref_lower, pref_no_raw in _RING1_PREFIX_PAIRS:
        if path_lower.startswith(pref_lower) or path_lower.startswith(pref_no_raw):
            return pref
        if with_slash and (with_slash.startswith(pref_lower) or with_slash.startswith(pref_no_raw)):
            return pref
    return None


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


def _has_disallowed_traversal(raw: str, norm: str) -> bool:
    """Reject '..' traversals that drop a silver_private or Ring-1 enclave component."""
    raw_parts = raw.split("/")
    raw_lower_parts = [part.lower() for part in raw_parts]
    norm_lower = norm.lower()
    norm_lower_parts = norm_lower.split("/")

    if "silver_private" in raw_lower_parts and "silver_private" not in norm_lower_parts:
        return True

    if ".." in raw_parts:
        stack: list[str] = []
        for part in raw_parts:
            if not part or part == ".":
                continue
            if part == "..":
                if stack:
                    if any(item.lower() == "silver_private" for item in stack):
                        return True
                    traversed = "/".join(stack).lower()
                    if matches_ring1_prefix(
                        traversed, include_dir_boundary=True
                    ) and not matches_ring1_prefix(norm_lower):
                        return True
                    stack.pop()
            else:
                stack.append(part)
    return False


def canonical_source_key(value: str) -> str:
    """Resolve each member separately so '..' cannot escape an archive or bucket."""
    parts = []
    for segment in decode_source(value).split("::"):
        segment = segment.replace("\\", "/").strip()
        if segment.lower().startswith(("r2://", "s3://")):
            bucket, _, segment = segment[5:].partition("/")
            if not bucket.strip():
                raise InvalidSourceKey("Missing object storage bucket")
            if "silver_private" in bucket.lower():
                raise InvalidSourceKey("Cannot reference private Silver via bucket prefix")
        raw = normalize_r2_key_path(segment)
        path = posixpath.normpath(raw)
        if _has_disallowed_traversal(raw, path):
            raise InvalidSourceKey("Cannot leave the private Silver or Ring-1 prefix")
        if path in {".", ".."} or path.startswith("../"):
            raise InvalidSourceKey("Empty source or path outside source root")
        parts.append(path)
    return "::".join(parts)


def source_id(value: str) -> str:
    """Case-insensitive comparison key for catalog and lineage checks only."""
    return canonical_source_key(value).lower()
