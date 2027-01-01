"""Shared cross-axis identity extraction and SHA-256/ETag collision classifier.

Pure-stdlib + local oracle/path helpers. Used by both ``raw_disposition_taxonomy``
(dedup dry-run planning) and ``reconcile_raw_archive`` (via ``build_etag_duplicate_summary``)
so identical-byte raw objects that disagree on jurisdiction (state/county), election
cycle/date/type, or party—or that represent distinct per-state ODCS sidecars or schema
header dictionaries—never classify as ``confirmed_canonical_duplicate``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
import re
from typing import Literal

from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path
from r2_silver_intake.intake.oracle import STATE_NAME_TO_ABBR, strip_part_suffix

CollisionAxis = Literal["county", "election", "party"]
DuplicateGroupKind = Literal[
    "mislabeled_cross_county_collision",
    "protected_distinct_metadata",
    "confirmed_canonical_duplicate",
]

US_STATE_CODES: frozenset[str] = frozenset(STATE_NAME_TO_ABBR.values()) | frozenset(
    {"AS", "GU", "MP", "PR", "VI"}
)

_TIER_STATE_RE = re.compile(r"(?:^|/)(?:tier\d+_(?:serp_|county_)?|aud_)([a-z]{2})(?:/|_|$)", re.I)
_MIRROR_STATE_RE = re.compile(
    r"votedatabase_cvr_mirror/(?:20\d{2}_primaries/)?([a-z]{2})/([^/]+)$",
    re.I,
)
_MIRROR_COUNTY_RE = re.compile(r"^(?:(?:20\d{2}|pre20\d{2})__)?([a-z][a-z0-9_-]{1,30})__", re.I)
_STATE_COUNTY_LEAF_RE = re.compile(r"^([a-z]{2})_([a-z]{3,24})_(?:20\d\d|cvr|gen|pri)", re.I)
_STATE_COUNTY_DIR_RE = re.compile(r"(?:^|/)tier\d+_[a-z_]+/([a-z]{2})_([a-z]{3,24})/", re.I)
_NV_CVR_DIR_RE = re.compile(
    r"/nv_20\d{2}_cvrs/(?:general|primary|runoff|special)/([a-z][a-z0-9_-]{1,30})/",
    re.I,
)
_NV_BALLOTS_LEAF_RE = re.compile(r"^nv_ballots_by_county_([a-z][a-z0-9_-]{1,30})\.", re.I)
_UPPER_PREFIX_STATE_RE = re.compile(r"(?:^|/)(?:db|p\d+)_([A-Z]{2})(?:_\d+|_alt)?(?:/|$)")
_PDF_EXTRACT_STATE_RE = re.compile(r"/pdf_extract/([a-z]{2})_[a-z]", re.I)
_STATE_PARTITION_RE = re.compile(r"(?:^|/)state=([a-z]{2})(?:/|\.|$)", re.I)
_STATE_YEAR_LEAF_RE = re.compile(r"^([a-z]{2})_(?:20\d{2}|19\d{2})(?:[a-z_]|$)", re.I)
_HEADER_FILE_RE = re.compile(r"^([a-z0-9_]+)_header(?:_file)?\.(?:csv|tsv|txt|json)$", re.I)

_HEX_PREFIX_RE = re.compile(r"^(?:[0-9a-f]{6,8}_)+", re.I)
_ARCHIVE_BUCKET_PREFIX_RE = re.compile(r"^pre(?:19|20)\d{2}__", re.I)
_YEAR_RANGE_RE = re.compile(
    r"(?<![a-z0-9])((?:19|20)\d{2})[-_]((?:19|20)\d{2})(?![a-z0-9])",
    re.I,
)
_CAMEL_LOWER_UPPER_RE = re.compile(r"([a-z])([A-Z])")
_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_YEAR_TITLE_WORD_RE = re.compile(r"((?:19|20)\d{2})([A-Z][a-z])")
_EXPORT_TIMESTAMP_RE = re.compile(
    r"(?:export|upload|generated|snapshot)[_-]?20\d{6,12}",
    re.I,
)
_ISO_DATE_RE = re.compile(
    r"(?<![0-9])(19\d{2}|20\d{2})[-_]?(0[1-9]|1[0-2])[-_](0[1-9]|[12]\d|3[01])(?![0-9])"
)
_COMPACT_YMD_RE = re.compile(
    r"(?<![0-9])(19\d{2}|20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?![0-9])"
)
_COMPACT_MDY_RE = re.compile(
    r"(?<![0-9])(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(19\d{2}|20\d{2})(?![0-9])"
)
_YEAR_MONTH_RE = re.compile(r"(?<![0-9])(19\d{2}|20\d{2})[-_](0[1-9]|1[0-2])(?![0-9])")
_MONTH_MAP: dict[str, str] = {
    "jan": "01",
    "january": "01",
    "feb": "02",
    "february": "02",
    "mar": "03",
    "march": "03",
    "apr": "04",
    "april": "04",
    "may": "05",
    "jun": "06",
    "june": "06",
    "jul": "07",
    "july": "07",
    "aug": "08",
    "august": "08",
    "sep": "09",
    "sept": "09",
    "september": "09",
    "oct": "10",
    "october": "10",
    "nov": "11",
    "november": "11",
    "dec": "12",
    "december": "12",
}
_MONTH_ALT = "|".join(sorted(_MONTH_MAP, key=len, reverse=True))
_MONTH_YEAR_RE = re.compile(
    rf"(?<![a-z])({_MONTH_ALT})[-_\s]*(?:\d{{1,2}}[-_,\s]+)?((?:19|20)\d{{2}}|\d{{2}})"
    r"(?![a-z0-9]|[-_,\s]\d{4})",
    re.I,
)
_DAY_MONTH_YEAR_RE = re.compile(
    rf"(?<![0-9])(?:0?[1-9]|[12]\d|3[01])({_MONTH_ALT})((?:19|20)\d{{2}})(?![a-z0-9])",
    re.I,
)
_YEAR_CODE_RE = re.compile(
    r"(?<![a-z0-9])(19\d{2}|20\d{2})(sge|sg|gen|ge|g|pri|pr|p|runoff|ro|r|sp)(?![a-z0-9])",
    re.I,
)
_SHORT_YEAR_CODE_RE = re.compile(
    r"(?<![a-z0-9])([0-2]\d|3[0-5])(sge|sg|ge|g|pri|p|r)(?![a-z0-9])",
    re.I,
)
_CODE_YEAR_RE = re.compile(
    r"(?<![a-z0-9])(sge|sg|gen|ge|pri|pr|sp)(19\d{2}|20\d{2})(?![a-z0-9])",
    re.I,
)
_STANDALONE_YEAR_RE = re.compile(r"(?<![0-9])(19\d{2}|20\d{2})(?![0-9])")

_TYPE_CODE_MAP: dict[str, tuple[str, ...]] = {
    "g": ("general",),
    "ge": ("general",),
    "gen": ("general",),
    "p": ("primary",),
    "pri": ("primary",),
    "r": ("runoff",),
    "ro": ("runoff",),
    "runoff": ("runoff",),
    "pr": ("primary", "runoff"),
    "sp": ("primary", "special"),
    "sg": ("general", "special"),
    "sge": ("general", "special"),
}
_TYPE_WORD_MAP: dict[str, tuple[str, ...]] = {
    "general": ("general",),
    "gen": ("general",),
    "ge": ("general",),
    "primary": ("primary",),
    "primaries": ("primary",),
    "pri": ("primary",),
    "runoff": ("runoff",),
    "special": ("special",),
    "sge": ("general", "special"),
    "spring": ("spring",),
    "municipal": ("municipal",),
}
_EXACT_TYPE_DIRS: frozenset[str] = frozenset({"general", "primary", "runoff", "special", "spring"})
_DIR_CYCLE_YEAR_RE = re.compile(
    r"(?<![a-z0-9])(19\d{2}|20\d{2})(?:[_-](?:primar(?:y|ies)|general|runoff|special|spring|cvrs?|"
    r"election|\d{2}(?:[_-]\d{2})?)|(?:g|ge|gen|p|pri|r|sge|sg|sp)(?![a-z0-9])|$)",
    re.I,
)
_DIR_NOISE_RE = re.compile(r"^(?:raw|dad_data_mirrors|tier\d+.*|pre(?:19|20)\d{2}.*)$", re.I)
_PARTY_TOKEN_MAP: dict[str, str] = {
    "rep": "rep",
    "republican": "rep",
    "gop": "rep",
    "dem": "dem",
    "democratic": "dem",
    "democrat": "dem",
    "lib": "lib",
    "libertarian": "lib",
    "grn": "grn",
    "green": "grn",
}
_NON_COUNTY_PREFIXES: frozenset[str] = frozenset(
    (
        "2020 2022 2024 2026 absentee admin all audit audits ballot ballots boe box bulk "
        "canvass certified ckan counties county cvr data dropbox early enr export final "
        "general gis mail media mirror official poll polling polls precinct precincts "
        "primary provisional reconcil reconciliation recount report results runoff sos "
        "sovc special spring ssvr state statewide summary ted turnout unofficial voter "
        "voters ward wards"
    ).split()
)
_MULTI_EXTENSION_RE = re.compile(
    r"(?:\.(?:zip|gz|tgz|tar|zst|csv|tsv|xlsx|xls|pdf|json|geojson|xml|bin|txt|parquet|odcs))+$",
    re.I,
)


@dataclass(frozen=True)
class KeyIdentity:
    """Normalized cross-axis identity extracted deterministically from an R2 object key."""

    state: str | None = None
    county: str | None = None
    election_years: tuple[str, ...] = ()
    election_months: tuple[str, ...] = ()
    election_types: tuple[str, ...] = ()
    parties: tuple[str, ...] = ()
    schema_header_prefix: str | None = None
    odcs_state_partition: str | None = None


@dataclass(frozen=True)
class DuplicateGroupClassification:
    """Fail-closed classification result for one identical-byte duplicate group."""

    group_kind: DuplicateGroupKind
    collision_disposition: str
    mismatch_axes: tuple[CollisionAxis, ...]
    reasons: tuple[str, ...]


def extract_state_and_county(r2_key: str) -> tuple[str | None, str | None]:
    """Extract normalized ``(STATE, county)`` from an R2 key when deterministically present."""
    norm = normalize_r2_key_path(r2_key)
    leaf_name = norm.rsplit("/", 1)[-1]

    m_part = _STATE_PARTITION_RE.search(norm)
    if m_part and m_part.group(1).upper() in US_STATE_CODES:
        return m_part.group(1).upper(), None

    m_mir = _MIRROR_STATE_RE.search(norm)
    if m_mir:
        st = m_mir.group(1).upper()
        leaf = m_mir.group(2)
        if st in US_STATE_CODES:
            cm = _MIRROR_COUNTY_RE.match(leaf)
            county = cm.group(1).lower() if cm else None
            if county in _NON_COUNTY_PREFIXES:
                county = None
            return st, county

    m_nv = _NV_CVR_DIR_RE.search(norm)
    if m_nv:
        return "NV", m_nv.group(1).lower().replace("-", "_")

    m_nvb = _NV_BALLOTS_LEAF_RE.match(leaf_name)
    if m_nvb:
        return "NV", m_nvb.group(1).lower().replace("-", "_")

    m_sc_dir = _STATE_COUNTY_DIR_RE.search(norm)
    if m_sc_dir and m_sc_dir.group(1).upper() in US_STATE_CODES:
        county = m_sc_dir.group(2).lower()
        return m_sc_dir.group(1).upper(), None if county in _NON_COUNTY_PREFIXES else county

    m_leaf = _STATE_COUNTY_LEAF_RE.match(leaf_name)
    if m_leaf and m_leaf.group(1).upper() in US_STATE_CODES:
        county = m_leaf.group(2).lower()
        return m_leaf.group(1).upper(), None if county in _NON_COUNTY_PREFIXES else county

    m_up = _UPPER_PREFIX_STATE_RE.search(norm)
    if m_up and m_up.group(1) in US_STATE_CODES:
        return m_up.group(1), None

    m_pdf = _PDF_EXTRACT_STATE_RE.search(norm)
    if m_pdf and m_pdf.group(1).upper() in US_STATE_CODES:
        return m_pdf.group(1).upper(), None

    m_syl = _STATE_YEAR_LEAF_RE.match(leaf_name)
    if m_syl and m_syl.group(1).upper() in US_STATE_CODES:
        return m_syl.group(1).upper(), None

    m_tier = _TIER_STATE_RE.search(norm)
    if m_tier and m_tier.group(1).upper() in US_STATE_CODES:
        return m_tier.group(1).upper(), None

    return None, None


def _clean_leaf_stem(r2_key: str) -> str:
    base = strip_part_suffix(normalize_r2_key_path(r2_key))
    leaf = base.rsplit("/", 1)[-1]
    leaf = _MULTI_EXTENSION_RE.sub("", leaf)
    leaf = _ARCHIVE_BUCKET_PREFIX_RE.sub("", leaf)
    leaf = _HEX_PREFIX_RE.sub("", leaf)
    return leaf


def _scrub_year_range(match: re.Match[str]) -> str:
    y1, y2 = match.group(1), match.group(2)
    return f" {y1} " if y1 == y2 else " "


def _split_camel_boundaries(text: str) -> str:
    text = _CAMEL_ACRONYM_RE.sub(r"\1 \2", text)
    text = _CAMEL_LOWER_UPPER_RE.sub(r"\1 \2", text)
    text = _YEAR_TITLE_WORD_RE.sub(r"\1 \2", text)
    return text


def _extract_election_axes(
    norm: str,
    cleaned_stem: str,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    years: set[str] = set()
    months: set[str] = set()
    types: set[str] = set()

    scrubbed = _EXPORT_TIMESTAMP_RE.sub(" ", cleaned_stem)
    scrubbed = _YEAR_RANGE_RE.sub(_scrub_year_range, scrubbed)
    scrubbed = _split_camel_boundaries(scrubbed)

    for m in _ISO_DATE_RE.finditer(scrubbed):
        years.add(m.group(1))
        months.add(m.group(2))
    scrubbed_nodate = _ISO_DATE_RE.sub(" ", scrubbed)

    for m in _COMPACT_YMD_RE.finditer(scrubbed_nodate):
        years.add(m.group(1))
        months.add(m.group(2))
    scrubbed_nodate = _COMPACT_YMD_RE.sub(" ", scrubbed_nodate)

    for m in _COMPACT_MDY_RE.finditer(scrubbed_nodate):
        months.add(m.group(1))
        years.add(m.group(3))
    scrubbed_nodate = _COMPACT_MDY_RE.sub(" ", scrubbed_nodate)

    for m in _DAY_MONTH_YEAR_RE.finditer(scrubbed_nodate):
        months.add(_MONTH_MAP[m.group(1).lower()])
        years.add(m.group(2))
    scrubbed_nodate = _DAY_MONTH_YEAR_RE.sub(" ", scrubbed_nodate)

    has_four_digit_year = bool(years or _STANDALONE_YEAR_RE.search(scrubbed_nodate))

    for m in _MONTH_YEAR_RE.finditer(scrubbed_nodate):
        months.add(_MONTH_MAP[m.group(1).lower()])
        yr = m.group(2)
        if len(yr) == 2:
            if not has_four_digit_year and int(yr) <= 35:
                years.add(f"20{yr}")
        else:
            years.add(yr)
    scrubbed_nodate = _MONTH_YEAR_RE.sub(" ", scrubbed_nodate)

    for m in _YEAR_MONTH_RE.finditer(scrubbed_nodate):
        years.add(m.group(1))
        months.add(m.group(2))

    for m in _YEAR_CODE_RE.finditer(scrubbed_nodate):
        years.add(m.group(1))
        types.update(_TYPE_CODE_MAP[m.group(2).lower()])

    for m in _CODE_YEAR_RE.finditer(scrubbed_nodate):
        types.update(_TYPE_CODE_MAP[m.group(1).lower()])
        years.add(m.group(2))

    for m in _STANDALONE_YEAR_RE.finditer(scrubbed_nodate):
        years.add(m.group(1))

    if not years:
        for m in _SHORT_YEAR_CODE_RE.finditer(scrubbed_nodate):
            years.add(f"20{m.group(1)}")
            types.update(_TYPE_CODE_MAP[m.group(2).lower()])

    tokens = [t for t in re.split(r"[^a-z0-9]+", scrubbed_nodate.lower()) if t]
    for tok in tokens:
        if tok in _TYPE_WORD_MAP:
            types.update(_TYPE_WORD_MAP[tok])

    dir_parts = [p for p in norm.split("/")[:-1] if not _DIR_NOISE_RE.match(p)]
    for seg in dir_parts:
        seg_low = seg.lower()
        if seg_low in _EXACT_TYPE_DIRS:
            types.add(seg_low)

    # Fall back to directory-encoded election cycle years/types only when the leaf omits them.
    if not years or not types:
        for seg in reversed(dir_parts):
            seg_clean = _YEAR_RANGE_RE.sub(_scrub_year_range, seg)
            if not years:
                for ym in _DIR_CYCLE_YEAR_RE.finditer(seg_clean):
                    years.add(ym.group(1))
            if not types:
                for tok in re.split(r"[^a-z0-9]+", seg_clean.lower()):
                    if tok in _TYPE_WORD_MAP and tok not in {"ge", "gen", "pri", "sge"}:
                        types.update(_TYPE_WORD_MAP[tok])
            if years and types:
                break

    return tuple(sorted(years)), tuple(sorted(months)), tuple(sorted(types))


def extract_key_identity(r2_key: str) -> KeyIdentity:
    """Extract normalized jurisdiction, election, party, and metadata axes from an R2 key."""
    norm = normalize_r2_key_path(r2_key)
    leaf_name = norm.rsplit("/", 1)[-1]
    state, county = extract_state_and_county(norm)
    cleaned_stem = _clean_leaf_stem(norm)
    years, months, types = _extract_election_axes(norm, cleaned_stem)

    tokens = [t for t in re.split(r"[^a-z0-9]+", cleaned_stem.lower()) if t]
    parties = tuple(sorted({_PARTY_TOKEN_MAP[t] for t in tokens if t in _PARTY_TOKEN_MAP}))

    header_match = _HEADER_FILE_RE.match(leaf_name)
    schema_header_prefix = header_match.group(1).lower() if header_match else None

    odcs_state_partition: str | None = None
    if norm.lower().endswith(".odcs.json"):
        m_part = _STATE_PARTITION_RE.search(norm)
        if m_part and m_part.group(1).upper() in US_STATE_CODES:
            odcs_state_partition = m_part.group(1).upper()

    return KeyIdentity(
        state=state,
        county=county,
        election_years=years,
        election_months=months,
        election_types=types,
        parties=parties,
        schema_header_prefix=schema_header_prefix,
        odcs_state_partition=odcs_state_partition,
    )


def classify_duplicate_group(
    keys: Sequence[str],
    *,
    oracle_mislabeled_keys: Iterable[str] = (),
) -> DuplicateGroupClassification:
    """Classify an identical-byte duplicate group fail-closed across all identity axes."""
    identities = [extract_key_identity(k) for k in keys]
    oracle_list = list(oracle_mislabeled_keys)

    states = sorted({i.state for i in identities if i.state})
    counties_by_state: dict[str, set[str]] = defaultdict(set)
    for ident in identities:
        if ident.state and ident.county:
            counties_by_state[ident.state].add(ident.county)

    year_sets = sorted({i.election_years for i in identities if i.election_years})
    type_sets = sorted({i.election_types for i in identities if i.election_types})
    month_sets = sorted({i.election_months for i in identities if i.election_months})
    party_sets = sorted({i.parties for i in identities if i.parties})

    cross_state = len(states) > 1
    cross_county = any(len(cs) > 1 for cs in counties_by_state.values())
    year_conflict = len(year_sets) > 1
    type_conflict = len(type_sets) > 1
    month_conflict = len(month_sets) > 1 and not year_conflict
    party_conflict = len(party_sets) > 1

    has_any_axis_conflict = any(
        (cross_state, cross_county, year_conflict, type_conflict, month_conflict, party_conflict)
    )

    # Guard distinct per-state ODCS contract sidecars (never overrides oracle/election/party).
    odcs_states = sorted({i.odcs_state_partition for i in identities if i.odcs_state_partition})
    if (
        not oracle_list
        and not (year_conflict or type_conflict or month_conflict or party_conflict)
        and all(normalize_r2_key_path(k).lower().endswith(".odcs.json") for k in keys)
        and len(odcs_states) > 1
    ):
        return DuplicateGroupClassification(
            group_kind="protected_distinct_metadata",
            collision_disposition="retain_distinct_sidecar",
            mismatch_axes=(),
            reasons=(f"per_state_odcs_contract_sidecar:{','.join(odcs_states)}",),
        )

    # Guard distinct schema/header dictionary files (all keys must be headers with no conflicts).
    header_prefixes = sorted({i.schema_header_prefix for i in identities if i.schema_header_prefix})
    if (
        not oracle_list
        and not has_any_axis_conflict
        and all(i.schema_header_prefix is not None for i in identities)
        and len(header_prefixes) > 1
    ):
        return DuplicateGroupClassification(
            group_kind="protected_distinct_metadata",
            collision_disposition="retain_distinct_metadata",
            mismatch_axes=(),
            reasons=(f"distinct_schema_header_file:{'!='.join(header_prefixes)}",),
        )

    mismatch_axes: list[CollisionAxis] = []
    reasons: list[str] = []

    if oracle_list:
        reasons.append("oracle_known_mislabeled")
    if cross_state or cross_county:
        mismatch_axes.append("county")
    if cross_state:
        reasons.append(f"cross_state_conflict:{','.join(states)}")
    if cross_county:
        conflict_desc = [
            f"{st}:{'!='.join(sorted(cs))}"
            for st, cs in sorted(counties_by_state.items())
            if len(cs) > 1
        ]
        reasons.append(f"cross_county_conflict:{';'.join(conflict_desc)}")

    if year_conflict or type_conflict or month_conflict:
        mismatch_axes.append("election")
        el_parts: list[str] = []
        if year_conflict:
            el_parts.append(f"years={'!='.join('+'.join(ys) for ys in year_sets)}")
        if month_conflict:
            el_parts.append(f"months={'!='.join('+'.join(ms) for ms in month_sets)}")
        if type_conflict:
            el_parts.append(f"types={'!='.join('+'.join(ts) for ts in type_sets)}")
        reasons.append(f"cross_election_conflict:{';'.join(el_parts)}")

    if party_conflict:
        mismatch_axes.append("party")
        reasons.append(f"cross_party_conflict:{'!='.join('+'.join(ps) for ps in party_sets)}")

    if oracle_list or mismatch_axes:
        return DuplicateGroupClassification(
            group_kind="mislabeled_cross_county_collision",
            collision_disposition="quarantine_misfiled",
            mismatch_axes=tuple(mismatch_axes),
            reasons=tuple(reasons),
        )

    return DuplicateGroupClassification(
        group_kind="confirmed_canonical_duplicate",
        collision_disposition="canonical_duplicate_candidate",
        mismatch_axes=(),
        reasons=("exact_etag_and_size_same_scope_duplicate",),
    )


__all__ = [
    "CollisionAxis",
    "DuplicateGroupClassification",
    "DuplicateGroupKind",
    "KeyIdentity",
    "US_STATE_CODES",
    "classify_duplicate_group",
    "extract_key_identity",
    "extract_state_and_county",
]
