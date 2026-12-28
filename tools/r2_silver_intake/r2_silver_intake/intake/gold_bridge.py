"""Canonical Silver-to-Gold bridge: trust normalization, offline geo resolution, and CVR dedup.

Shared pure-Python module consumed by both Silver intake (``schema_probe``, ``normalize_r2_*``)
and downstream Gold rollup builders so source-trust tiers, geographic join keys, residual
reporting modes, partial-coverage flags, and 2-stage CVR deduplication follow a single source
of truth with zero R2 network calls.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
import functools
import json
from pathlib import Path
import re
from typing import Any
import unicodedata

import pandas as pd

from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_MIRROR_INNER_DUPLICATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    STATE_NAME_TO_ABBR,
    extract_election_years,
    lookup_known_mirror_entry,
    lookup_mirror_quarantine_or_remap,
    strip_part_suffix,
)
from r2_silver_intake.intake.overrides import IntakeOverride

# ---------------------------------------------------------------------------
# 1. Source trust normalization (ODCS 3-value enum + mirror reconciliation)
# ---------------------------------------------------------------------------

VALID_SOURCE_TRUST_VALUES: frozenset[str] = frozenset(
    {
        "official_or_primary",
        "civic_or_academic_reference",
        "unverified_third_party_mirror",
    }
)
LEGACY_SOURCE_TRUST_MAP: dict[str, str] = {
    "academic_or_research": "civic_or_academic_reference",
}

_ABBR_TO_STATE_NAME: dict[str, str] = {
    abbr: name.title() for name, abbr in STATE_NAME_TO_ABBR.items()
}
_ABBR_TO_STATE_NAME.update(
    {
        "AS": "American Samoa",
        "DC": "District of Columbia",
        "GU": "Guam",
        "MP": "Northern Mariana Islands",
        "PR": "Puerto Rico",
        "VI": "U.S. Virgin Islands",
    }
)
VALID_STATE_ABBRS: frozenset[str] = frozenset(_ABBR_TO_STATE_NAME.keys())

_STATE_NAME_KEY_TO_ABBR: dict[str, str] = {
    re.sub(r"[^a-z]+", "", name.lower()): abbr for name, abbr in STATE_NAME_TO_ABBR.items()
}
_STATE_NAME_KEY_TO_ABBR.update(
    {
        "districtofcolumbia": "DC",
        "puertorico": "PR",
        "guam": "GU",
        "americansamoa": "AS",
        "northernmarianaislands": "MP",
        "usvirginislands": "VI",
        "virginislands": "VI",
    }
)

_UNVERIFIED_MIRROR_SUBSTRINGS: tuple[str, ...] = (
    "votedatabase",
    "cvr_rcv_mirror",
    "tier29c_mirrors",
    "hcr_mirror",
    "activist",
    "unofficial_mirror",
    "third_party_results_mirror",
)
_CVR_MIRROR_SEG_RE = re.compile(r"(?:^|[/_])cvr_mirror(?:/|$|_)", re.IGNORECASE)
_VDB_LEAF_RE = re.compile(r"^vdb_", re.IGNORECASE)

_CIVIC_ACADEMIC_SUBSTRINGS: tuple[str, ...] = (
    "openelections",
    "medsl",
    "fairvote",
    "democracy_fund_voter_study_group",
    "democracy_fund",
    "nationscape",
    "harvard_dataverse",
    "dataverse",
    "academic_catalog",
    "voter_study",
    "voter_survey",
    "5b_policy_surveys_dv",
    "vest_",
    "alarm_fifty_states",
    "round2_wayback_and_faculty",
)
_CIVIC_ACADEMIC_TOKEN_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:rdh|census|eac|mit)(?:[^a-z0-9]|$)|(?:^|[^a-z0-9])acad_",
    re.IGNORECASE,
)
_DV_LEAF_RE = re.compile(r"^dv_", re.IGNORECASE)
_KEY_MIRROR_TOKEN_RE = re.compile(r"(?:^|_)mirror(?:_|$)", re.IGNORECASE)
_SAFE_MIRROR_CONTAINER_TOKENS: tuple[str, ...] = (
    "round1_open_mirrors",
    "round2_wayback_and_faculty",
    "github_2026",
)


def _normalize_path_text(r2_key: str) -> str:
    return (r2_key or "").replace("\\", "/").strip()


def _is_unverified_mirror_key(r2_key: str, source_group: str = "") -> bool:
    norm_key = _normalize_path_text(r2_key).lower()
    norm_group = _normalize_path_text(source_group).lower()
    combined = f"{norm_key} {norm_group}"
    if any(tok in combined for tok in _UNVERIFIED_MIRROR_SUBSTRINGS):
        return True
    if _CVR_MIRROR_SEG_RE.search(norm_key) or _CVR_MIRROR_SEG_RE.search(norm_group):
        return True
    leaf = norm_key.rsplit("/", 1)[-1]
    if _VDB_LEAF_RE.search(leaf):
        return True
    if "tier29e_final_pickups/" in norm_key and ("/vdb_" in norm_key or "mirror" in leaf):
        return True
    if (
        "minneapolis_official_cvr" not in combined
        and _KEY_MIRROR_TOKEN_RE.search(norm_key)
        and not any(safe in norm_key for safe in _SAFE_MIRROR_CONTAINER_TOKENS)
    ):
        return True
    return False


def _is_civic_or_academic_key(r2_key: str, source_group: str = "") -> bool:
    norm_key = _normalize_path_text(r2_key).lower()
    norm_group = _normalize_path_text(source_group).lower()
    combined = f"{norm_key} {norm_group}"
    if "minneapolis_official_cvr" in combined:
        return False
    if any(tok in combined for tok in _CIVIC_ACADEMIC_SUBSTRINGS):
        return True
    leaf = norm_key.rsplit("/", 1)[-1]
    if "5h_tier2_enrichment/" in norm_key and _DV_LEAF_RE.search(leaf):
        return True
    return bool(_CIVIC_ACADEMIC_TOKEN_RE.search(combined))


def infer_source_trust(
    r2_key: str,
    *,
    existing_trust: str | None = None,
    source_group: str = "",
) -> str:
    """Classify an artifact strictly into the 3-value ODCS ``source_trust`` enum.

    Third-party mirror patterns always demote even stale ``"official_or_primary"`` labels to
    ``"unverified_third_party_mirror"``. Legacy ``"academic_or_research"`` maps to
    ``"civic_or_academic_reference"``. Civic/academic sources (including Nationscape PDFs
    under ``democracy_fund_voter_study_group``) never receive ``"official_or_primary"``.
    """
    raw_existing = (existing_trust or "").strip().lower()
    mapped_existing = LEGACY_SOURCE_TRUST_MAP.get(raw_existing, raw_existing)

    if _is_unverified_mirror_key(r2_key, source_group):
        return "unverified_third_party_mirror"
    if mapped_existing == "unverified_third_party_mirror":
        return "unverified_third_party_mirror"
    if _is_civic_or_academic_key(r2_key, source_group):
        return "civic_or_academic_reference"
    if mapped_existing == "civic_or_academic_reference":
        return "civic_or_academic_reference"
    return "official_or_primary"


def enforce_trust_reconciliation(
    source_trust: str,
    reconciled_vs_official: bool,
) -> bool:
    """Enforce ODCS ``cvr-no-unverified-mirror-reconciled`` fail-closed."""
    if (source_trust or "").strip().lower() == "unverified_third_party_mirror":
        return False
    return bool(reconciled_vs_official)


def normalize_trust_columns(
    df: pd.DataFrame,
    *,
    source_key_col: str = "source_r2_key",
    source_group_col: str = "source_group",
    trust_col: str = "source_trust",
    reconciled_col: str = "reconciled_vs_official",
) -> pd.DataFrame:
    """Return a copy of ``df`` with normalized ODCS trust enum and mirror reconciliation guard."""
    if df.empty:
        return df.copy()
    out = df.copy()
    has_key = source_key_col in out.columns
    has_group = source_group_col in out.columns
    has_trust = trust_col in out.columns

    keys = out[source_key_col].fillna("").astype(str).tolist() if has_key else [""] * len(out)
    groups = out[source_group_col].fillna("").astype(str).tolist() if has_group else [""] * len(out)
    existing = out[trust_col].fillna("").astype(str).tolist() if has_trust else [""] * len(out)

    new_trusts = [
        infer_source_trust(rk, existing_trust=et or None, source_group=sg)
        for rk, sg, et in zip(keys, groups, existing, strict=False)
    ]
    out[trust_col] = new_trusts
    if reconciled_col in out.columns:
        is_mirror = pd.Series(
            [t == "unverified_third_party_mirror" for t in new_trusts],
            index=out.index,
            dtype=bool,
        )
        if is_mirror.any():
            out.loc[is_mirror, reconciled_col] = False
    return out


# ---------------------------------------------------------------------------
# 2. Offline county crosswalk & Silver geographic resolution
# ---------------------------------------------------------------------------

_DEFAULT_COUNTIES_JSON = Path(__file__).resolve().parent / "data" / "counties_2022.json"

_UNIT_SUFFIX_RE = re.compile(
    r"\s+(COUNTY|CTY|PARISH|BOROUGH|CENSUS AREA|MUNICIPALITY|MUNICIPIO|PLANNING REGION)\s*$"
)
_COUNTY_NAME_NOISE_RE = re.compile(r"[.'`\u2019]")
_SEP_RE = re.compile(r"[-_/\s]+")

_COUNTY_ALIASES: dict[tuple[str, str], str] = {
    ("CO", "JEFFCO"): "JEFFERSON",
    ("MI", "EU CLAIRE"): "EAU CLAIRE",
    ("WI", "EU CLAIRE"): "EAU CLAIRE",
    ("OH", "HARDEN"): "HARDIN",
    ("CA", "SFO"): "SAN FRANCISCO",
    ("CA", "SF"): "SAN FRANCISCO",
    ("UT", "SLCO"): "SALT LAKE",
    ("UT", "WASHCO"): "WASHINGTON",
    ("IN", "ST JOSEPH"): "ST JOSEPH",
    ("MO", "ST LOUIS"): "ST LOUIS",
    ("MO", "ST LOUIS CITY"): "ST LOUIS CITY",
    ("MD", "BALTIMORE CITY"): "BALTIMORE CITY",
    ("TX", "DEWITT"): "DEWITT",
    ("PA", "MCKEAN"): "MCKEAN",
    ("IL", "DUPAGE"): "DUPAGE",
    ("IL", "DEKALB"): "DEKALB",
    ("GA", "DEKALB"): "DEKALB",
    ("GA", "BLECKLY"): "BLECKLEY",
    ("GA", "CHATOOGA"): "CHATTOOGA",
    ("GA", "FORSYTHE"): "FORSYTH",
    ("GA", "GLASKCOCK"): "GLASCOCK",
    ("OH", "TUSCAWARAS"): "TUSCARAWAS",
    ("OH", "TUSCARWARAS"): "TUSCARAWAS",
    ("TX", "GUADELUPE"): "GUADALUPE",
    ("TX", "SHACKLEFORD"): "SHACKELFORD",
    ("WI", "LACROSS"): "LA CROSSE",
    ("WI", "OUTGAMIE"): "OUTAGAMIE",
    ("MI", "CHIPPEWAH"): "CHIPPEWA",
    ("MI", "DICKENSON"): "DICKINSON",
    ("MI", "EMMETT"): "EMMET",
    ("NM", "BERNALLILO"): "BERNALILLO",
    ("NM", "CHAVEZ"): "CHAVES",
    ("NJ", "OCEANS"): "OCEAN",
}

# Explicit misfiled path overrides complementing oracle.py/overrides.json remaps.
CURATED_GEO_PATH_OVERRIDES: dict[str, tuple[str, str, int | None, str]] = {
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/il/"
    "adams__Thomas_County_GA_CVR.csv.gz": ("GA", "Thomas", 2022, "primary"),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
    "pre2024__grand_traverse__Grand_Traverse_Nov_2020_Cast_Vote_Records_File.csv.gz": (
        "GA",
        "Fayette",
        2022,
        "primary",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.csv.gz": (
        "TX",
        "Andrews",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.xlsx": (
        "TX",
        "Andrews",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Erath__CVR_November_2020.zip": (
        "TX",
        "Galveston",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
    "pre2024__seneca__CVRArchive_1646_1583_0_510404.zip": ("TX", "Galveston", 2020, "general"),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
    "pre2024__cheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr_1.zip": (
        "WI",
        "Sheboygan",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
    "pre2024__cheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr_1_2.zip": (
        "WI",
        "Sheboygan",
        2020,
        "general",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/id/kootenai_nov2024_from_or_dir.csv.gz": (
        "ID",
        "Kootenai",
        2024,
        "general",
    ),
    "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_fayette_2024_cvr.csv": (
        "GA",
        "Forsyth",
        2024,
        "general",
    ),
}
for _wi_wood_name, _wi_wood_yr, _wi_wood_type in (
    ("Wood__CVR_11-2-2021.xlsx", 2021, "general"),
    ("Wood__CVR_11-3-2020.xlsx", 2020, "general"),
    ("Wood__CVR_11-5-2019.xlsx", 2019, "general"),
    ("Wood__CVR_3-17-2020.xlsx", 2020, "primary"),
    ("Wood__CVR_5-3-2022.xlsx", 2022, "primary"),
    ("Wood__CVR_5-4-2021.xlsx", 2021, "primary"),
    ("Wood__CVR_8-2-2022.xlsx", 2022, "special"),
):
    CURATED_GEO_PATH_OVERRIDES[
        f"raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/{_wi_wood_name}"
    ] = ("OH", "Erie", _wi_wood_yr, _wi_wood_type)

_SPECIAL_JURISDICTIONS: tuple[
    tuple[re.Pattern[str], str, str, str, str | None, str | None, str], ...
] = (
    (
        re.compile(r"(?:^|[^a-z])(?:nyc|new[_\s-]*york[_\s-]*city)(?:[^a-z]|$)", re.I),
        "multi_county_city",
        "NYC",
        "NY",
        None,
        None,
        "New York City, NY",
    ),
    (
        re.compile(
            r"(?:^|[^a-z])(?:san[_\s-]*francisco(?:ca)?|sfo|ca_sf)(?:[^a-z]|$)",
            re.I,
        ),
        "county",
        "06075",
        "CA",
        "06075",
        None,
        "San Francisco County, CA",
    ),
    (
        re.compile(r"(?:^|[^a-z])minneapolis(?:[^a-z]|$)", re.I),
        "city",
        "CITY:2743000",
        "MN",
        "27053",
        "2705",
        "City of Minneapolis, MN",
    ),
    (
        re.compile(r"(?:^|[^a-z])minnetonka(?:[^a-z]|$)", re.I),
        "city",
        "CITY:2743252",
        "MN",
        "27053",
        None,
        "City of Minnetonka, MN",
    ),
    (
        re.compile(r"(?:^|[^a-z])(?:portland|or_pdx)(?:[^a-z]|$)", re.I),
        "city",
        "CITY:4159000",
        "OR",
        None,
        None,
        "City of Portland, OR",
    ),
    (
        re.compile(r"(?:^|[^a-z])(?:vt_btv|burlington[_\s-]*vt)(?:[^a-z]|$)", re.I),
        "city",
        "CITY:5010675",
        "VT",
        "50007",
        None,
        "City of Burlington, VT",
    ),
    (
        re.compile(
            r"(?:^|[^a-z])(?:nm_saf|city[_\s_-]*of[_\s_-]*santa[_\s_-]*fe|"
            r"santa[_\s_-]*fe[_\s_-]*city)(?:[^a-z]|$)",
            re.I,
        ),
        "city",
        "CITY:3570500",
        "NM",
        "35049",
        None,
        "City of Santa Fe, NM",
    ),
    (
        re.compile(r"(?:^|[^a-z])chicago(?:[^a-z]|$)", re.I),
        "local",
        "CITY:1714000",
        "IL",
        None,
        None,
        "City of Chicago, IL",
    ),
    (
        re.compile(
            r"(?:^|[^a-z])(?:kceb|kansas[_\s-]*city[_\s-]*election[_\s-]*board)(?:[^a-z]|$)",
            re.I,
        ),
        "local",
        "LOCAL:MO:KCEB",
        "MO",
        None,
        None,
        "Kansas City Election Board, MO",
    ),
)

_EXPLICIT_STATE_SUFFIX_COUNTY_RE = re.compile(
    r"([A-Za-z][A-Za-z_.\s-]{1,40}?)[_\s]+County[_\s]+([A-Z]{2})(?:[_\s.]|$)",
    re.IGNORECASE,
)
_GA_LABEL_RE = re.compile(
    r"^([A-Za-z][A-Za-z.\s'-]+?)\s+(20\d{2})\s+\d{1,2}\s+\d{1,2}\b",
)
_JUR_COUNTY_STATE_RE = re.compile(
    r"^(.+?)(?:\s+(?:county|parish|borough|census\s+area))?\s*,\s*([A-Z]{2})$",
    re.IGNORECASE,
)
_CIVERA_PATH_RE = re.compile(
    r"civera_graphql/([a-z]{2})/([a-z0-9_'-]+)/",
    re.IGNORECASE,
)
_VDB_PATH_RE = re.compile(
    r"votedatabase_cvr_mirror/(?:2022_primaries/)?([a-z]{2})/"
    r"(?:pre2024__)?(?:20\d{2}__)?([a-z][a-z0-9_'-]*?)__",
    re.IGNORECASE,
)
_VDB_YEAR_SINGLE_RE = re.compile(
    r"votedatabase_cvr_mirror/(?:2022_primaries/)?([a-z]{2})/"
    r"20(?:20|22|24|26)_([a-z][a-z0-9_'-]*?)_(?:20\d{2}[a-z]*_|nov20\d{2}_|cvr)",
    re.IGNORECASE,
)
_VDB_2022_PRIM_RE = re.compile(
    r"votedatabase_cvr_mirror/2022_primaries/([a-z]{2})/"
    r"(?:\d+_)?([a-z][a-z0-9_'-]*?)_(?:[a-z]{2}_)?"
    r"(?:20\d{2}|22|primary|prim|june|may|aug|nov|cvr)",
    re.IGNORECASE,
)
_TIER4_SERP_RE = re.compile(
    r"tier4_serp_([a-z]{2})/(?:[^/]+/)*"
    r"([a-z]{2})_([a-z0-9_]+?)_(?:20\d{2}|cvr|gen|prim)",
    re.IGNORECASE,
)
_NV_2026_CVRS_RE = re.compile(
    r"nv_2026_cvrs/(?:general|primary)/([a-z0-9_]+)/",
    re.IGNORECASE,
)
_TIER2_ST_RE = re.compile(
    r"tier2_([a-z]{2})/(?:\1_)?([a-z][a-z0-9_'-]+?)_(?:20\d{2}|\d{2}[a-z]{1,2}|cvr)",
    re.IGNORECASE,
)
_TIER7_HCR_RE = re.compile(
    r"tier7_hcr_gov_cvr/([a-z]{2})/(?:\1_)?([a-z][a-z0-9_'-]+?)_(?:20\d{2}|cvr)",
    re.IGNORECASE,
)
_TIER12_CLARITY_RE = re.compile(
    r"tier12_chrome_beta/([a-z]{2})_([a-z0-9_]+?)_clarity/",
    re.IGNORECASE,
)
_TIER14_WP_RE = re.compile(
    r"tier14_greedy_wave5/([a-z]{2})_([a-z0-9_]+?)_wp/",
    re.IGNORECASE,
)
_TIER22B_RE = re.compile(
    r"tier22b_cvr_ny_fl_az_mo/([a-z]{2})/([a-z0-9_'-]+)/",
    re.IGNORECASE,
)
_TIER22C_RE = re.compile(
    r"tier22c[^/]*/([a-z]{2})/(?:cvr_mirror/|cvr_official/)?"
    r"(?:\1_)?([a-z][a-z0-9_'-]*?)_(?:20\d{2}|mi_|pa_|il_|tn_)",
    re.IGNORECASE,
)
_TIER24A_CLARITY_RE = re.compile(
    r"tier24a_offyear_law_fec/([a-z]{2})_\d{4}_clarity/"
    r"([a-z_]+?)_(?:(?:pri|gen|decspec|maymuni|spec|muni)_)?\d+_(?:detail|summary|electionsettings)",
    re.IGNORECASE,
)
_TIER24C_DIR_RE = re.compile(
    r"tier24c_wp_nr_civera_cvr/(?:civera_bulk|nextrequest)/([a-z]{2})/([a-z0-9_'-]+)/",
    re.IGNORECASE,
)
_TIER25B_SUB_RE = re.compile(
    r"tier25b_nr_offyear_gis/(?:nextrequest|gis_\d{4})/([a-z]{2})_([a-z0-9_'-]+?)(?:_20\d{2}|/|$)",
    re.IGNORECASE,
)
_TIER25B_RE = re.compile(
    r"tier25b_nr_offyear_gis/(?!nextrequest/|gis_)([a-z]{2})[^/]*/([a-z0-9_'-]+)/",
    re.IGNORECASE,
)
_TIER26A_RE = re.compile(
    r"tier26a_cloud_unicorns/([a-z]{2})\d{0,2}_\d{4}/([a-z0-9_]+)/",
    re.IGNORECASE,
)
_TIER26B_RE = re.compile(
    r"tier26b_cloud_cvr_12st/([a-z]{2})/(?:\1_)?([a-z][a-z0-9_'-]+?)_(?:20\d{2}|cvr)",
    re.IGNORECASE,
)
_TIER27_RE = re.compile(
    r"tier27_impossible_filename_hunt/([a-z]{2})/([a-z0-9_'-]+)/",
    re.IGNORECASE,
)
_TIER29B_RE = re.compile(
    r"tier29b_cms_fresh_cvr/([a-z]{2})/(?:\1_)?([a-z][a-z0-9_'-]+?)_(?:20\d{2}|cvr)",
    re.IGNORECASE,
)
_TIER29C_RE = re.compile(
    r"tier29c_mirrors[^/]*/([a-z]{2})/([a-z]{2})_([a-z][a-z0-9_'-]*?)_(?:20\d{2})",
    re.IGNORECASE,
)
_TIER29E_VDB_RE = re.compile(
    r"tier29e_final_pickups/([a-z]{2})/vdb_(?:2022primaries_)?([a-z]+?)_"
    r"(?:20\d{2}_)?(.+)$",
    re.IGNORECASE,
)
_PRE_ARCHIVE_BUCKET_RE = re.compile(r"pre20\d{2}__|\bpre20\d{2}\b", re.IGNORECASE)
_COMPACT_YYYYMMDD_RE = re.compile(
    r"(?<!\d)(20[0-3]\d)(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?:\d{6})?(?!\d)"
)
_EXPORT_TS_14_RE = re.compile(r"(?<!\d)20[0-3]\d{12}(?!\d)|20[0-3]\d{5}T\d{6}Z?", re.IGNORECASE)
_ISO_DATE_RE = re.compile(
    r"(?<!\d)(20[0-3]\d)[-_](0[1-9]|1[0-2])[-_](0[1-9]|[12]\d|3[01])(?!\d)(?!_?(?:am|pm)\b)",
    re.IGNORECASE,
)
_MDY_DATE_RE = re.compile(r"(?<!\d)(0?[1-9]|1[0-2])[-_](0?[1-9]|[12]\d|3[01])[-_](20[0-3]\d)(?!\d)")
_SPACED_DATE_RE = re.compile(
    r"(?<!\d)(20[0-3]\d)\s+(0?[1-9]|1[0-2])\s+(0?[1-9]|[12]\d|3[01])(?!\d)"
)
_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_MONTH_YEAR_TOKEN_RE = re.compile(
    r"(?:^|[^a-z])(january|february|march|april|june|july|august|september|october|"
    r"november|december|jan|feb|mar|apr|may|jun|jul|aug|sept|sep|oct|nov|dec)"
    r"[\s_-]*(20[0-3]\d)(?!\d)",
    re.IGNORECASE,
)
_YEAR_MONTH_TOKEN_RE = re.compile(
    r"(?<!\d)(20[0-3]\d)[\s_-]*"
    r"(january|february|march|april|june|july|august|september|october|"
    r"november|december|jan|feb|mar|apr|may|jun|jul|aug|sept|sep|oct|nov|dec)"
    r"(?:[^a-z]|$)",
    re.IGNORECASE,
)
_TIER5_COUNTY_RE = re.compile(
    r"tier5_county_([a-z]{2})/\1_([a-z0-9]+?)_",
    re.IGNORECASE,
)
_TIER18_POLLS_RE = re.compile(
    r"tier18_greedy_polls/([a-z]{2})_([a-z0-9]+?)_(?:kml|pdf)/",
    re.IGNORECASE,
)
_TIER10_HCR_COUNTY_RE = re.compile(
    r"tier10_hcr_crm_ae/hcr_([a-z]{2})_([a-z0-9]+?)/",
    re.IGNORECASE,
)
_ELECTION_YYYYMMDD_RE = re.compile(
    r"(?<!export_)(?<!exported_)(?<!created_)(?<!updated_)(?<!generated_)"
    r"(?<!\d)(20[0-3]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)",
    re.IGNORECASE,
)
_UPLOAD_STAMP_RE = re.compile(r"\.csv-20\d{2}-\d{1,2}-\d{1,2}_[0-9._-]+", re.IGNORECASE)
_TIER29E_DIRECT_RE = re.compile(
    r"tier29e_final_pickups/([a-z]{2})/(?:\1_)?([a-z][a-z0-9_'-]*?)_(?:20\d{2})",
    re.IGNORECASE,
)
_TIER24C_CIVERA_RE = re.compile(
    r"tier24c_wp_nr_civera_cvr_([a-z]{2})_([a-z0-9_]+)",
    re.IGNORECASE,
)
_GENERIC_ST_COUNTY_RE = re.compile(
    r"(?:^|/)([a-z]{2})_([a-z][a-z0-9_'-]+?)_"
    r"(?:20\d{2}[a-z]{0,2}|\d{8}|cvr|detail|summary)(?=[_.]|$|[^a-z0-9])",
    re.IGNORECASE,
)
_NON_COUNTY_STEMS: frozenset[str] = frozenset(
    {
        "cvr",
        "ballot",
        "ballots",
        "export",
        "file",
        "data",
        "results",
        "summary",
        "detail",
        "report",
        "statewide",
        "all",
        "general",
        "primary",
        "special",
        "nov",
        "november",
        "june",
        "may",
        "march",
        "august",
        "official",
        "public",
        "redacted",
        "pre2024",
        "2022",
        "2024",
        "2025",
        "2026",
        "rcv",
    }
)
_VDB_TOKEN_SKIP: frozenset[str] = _NON_COUNTY_STEMS | {
    "ga",
    "enr",
    "precinct",
    "cast",
    "vote",
    "record",
    "records",
}


@dataclass(frozen=True)
class SilverGeoResolution:
    """Deterministic offline geographic and election-cycle resolution for a Silver artifact."""

    geo_grain: str
    geo_code: str
    state_abbr: str
    county_fips_2022: str | None
    cd_geoid: str | None
    election_year: int | None
    election_type: str
    canonical_geo_label: str
    resolution_method: str
    election_date: str = ""


def normalize_county_key(name: str) -> str:
    """Normalize a county name matching ``functions/county_key/function.json``."""
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.upper().replace("&", "AND")
    s = _COUNTY_NAME_NOISE_RE.sub("", s)
    s = _SEP_RE.sub(" ", s).strip()
    s = _UNIT_SUFFIX_RE.sub("", s).strip()
    return s


@functools.lru_cache(maxsize=1)
def load_default_county_crosswalk() -> tuple[dict[tuple[str, str], str], dict[str, str]]:
    """Load packaged 3,235-row Census/TIGER 2022 county lookup (zero network calls)."""
    payload = json.loads(_DEFAULT_COUNTIES_JSON.read_text(encoding="utf-8"))
    by_state_key: dict[tuple[str, str], str] = {}
    label_by_fips: dict[str, str] = {}
    for st, ck, fips, label in payload["entries"]:
        st_u = str(st).upper()
        ck_u = str(ck).upper()
        fips_s = str(fips).zfill(5)
        by_state_key[(st_u, ck_u)] = fips_s
        label_by_fips[fips_s] = f"{label}, {st_u}"
    return by_state_key, label_by_fips


def _build_spaceless_index(
    lookup: Mapping[tuple[str, str], str],
) -> dict[tuple[str, str], str]:
    hits: dict[tuple[str, str], list[str]] = {}
    for (st, ck), fips in lookup.items():
        sk = (st.upper(), normalize_county_key(ck).replace(" ", ""))
        hits.setdefault(sk, []).append(fips)
    return {sk: vals[0] for sk, vals in hits.items() if len(set(vals)) == 1}


@functools.lru_cache(maxsize=1)
def _default_spaceless_index() -> dict[tuple[str, str], str]:
    by_state_key, _ = load_default_county_crosswalk()
    return _build_spaceless_index(by_state_key)


def _lookup_county_fips(
    state_abbr: str,
    raw_name: str,
    *,
    county_lookup: Mapping[tuple[str, str], str] | None = None,
    label_by_fips: Mapping[str, str] | None = None,
) -> tuple[str | None, str]:
    st = (state_abbr or "").strip().upper()
    if st not in VALID_STATE_ABBRS or not raw_name:
        return None, ""
    ck = normalize_county_key(raw_name)
    if not ck or ck.lower() in _NON_COUNTY_STEMS:
        return None, ""
    ck = _COUNTY_ALIASES.get((st, ck), ck)

    if county_lookup is not None:
        norm_lookup = {
            (k[0].upper(), normalize_county_key(k[1])): str(v).zfill(5)
            for k, v in county_lookup.items()
        }
        fips = norm_lookup.get((st, ck))
        if fips is None:
            sl_idx = _build_spaceless_index(norm_lookup)
            fips = sl_idx.get((st, ck.replace(" ", "")))
        if fips is None and ck.endswith(" COUNTY"):
            fips = norm_lookup.get((st, ck[:-7].strip()))
        if fips is None:
            return None, ""
        label = (
            label_by_fips.get(fips, "")
            if label_by_fips is not None
            else load_default_county_crosswalk()[1].get(fips, f"{raw_name.strip()}, {st}")
        )
        return fips, label

    default_lookup, default_labels = load_default_county_crosswalk()
    fips = default_lookup.get((st, ck))
    if fips is None:
        fips = _default_spaceless_index().get((st, ck.replace(" ", "")))
    if fips is None and ck.endswith(f" {st}"):
        stripped = ck[: -(len(st) + 1)].strip()
        if stripped:
            stripped = _COUNTY_ALIASES.get((st, stripped), stripped)
            fips = default_lookup.get((st, stripped))
            if fips is None:
                fips = _default_spaceless_index().get((st, stripped.replace(" ", "")))
    if fips is None:
        return None, ""
    return fips, default_labels.get(fips, f"{raw_name.strip()}, {st}")


def _extract_state_from_key(norm_key: str) -> str:
    low = norm_key.lower()
    if "portlandme" in low:
        return "ME"
    if "nv_2026_cvrs/" in low:
        return "NV"
    # Explicit directory patterns first.
    for pat in (
        _CIVERA_PATH_RE,
        _VDB_PATH_RE,
        _TIER2_ST_RE,
        _TIER5_COUNTY_RE,
        _TIER7_HCR_RE,
        _TIER10_HCR_COUNTY_RE,
        _TIER12_CLARITY_RE,
        _TIER14_WP_RE,
        _TIER18_POLLS_RE,
        _TIER22B_RE,
        _TIER22C_RE,
        _TIER24A_CLARITY_RE,
        _TIER24C_DIR_RE,
        _TIER25B_SUB_RE,
        _TIER25B_RE,
        _TIER26A_RE,
        _TIER26B_RE,
        _TIER27_RE,
        _TIER29B_RE,
        _TIER29C_RE,
        _TIER29E_DIRECT_RE,
        _TIER24C_CIVERA_RE,
    ):
        m = pat.search(norm_key)
        if m:
            cand = m.group(1).upper()
            if cand in VALID_STATE_ABBRS:
                return cand
    for dir_pat in (
        r"tier4_serp_([a-z]{2})(?:/|$)",
        r"tier2_([a-z]{2})(?:/|$)",
        r"tier12_chrome_beta/([a-z]{2})_",
        r"tier14_greedy_wave5/([a-z]{2})_[a-z0-9_]+_wp(?:/|$)",
        r"tier18_greedy_audits/r\d+_([a-z]{2})_"
        r"(?:post_election_audits|uconn|board_packets|sos|pima|2024|auditor|"
        r"municipal|legislature|comptroller|williamson)",
        r"tier19_audits_counties/([a-z]{2})_",
        r"tier19_final_retries_cvr/([a-z]{2})_",
        r"tier24a_offyear_law_fec/([a-z]{2})_\d{4}_clarity(?:/|$)",
        r"tier26a_cloud_unicorns/([a-z]{2})\d{0,2}_\d{4}(?:/|$)",
    ):
        m_dir = re.search(dir_pat, low)
        if m_dir and m_dir.group(1).upper() in VALID_STATE_ABBRS:
            return m_dir.group(1).upper()
    m_rcv = re.search(r"rcv_report_([A-Z]{2})_", norm_key)
    if m_rcv and m_rcv.group(1).upper() in VALID_STATE_ABBRS:
        return m_rcv.group(1).upper()
    # Fall back to last 2-letter USPS directory segment (ignoring raw/v1/p2/etc.).
    parts = [p for p in norm_key.split("/")[:-1] if p]
    for seg in reversed(parts):
        if len(seg) == 2 and seg.upper() in VALID_STATE_ABBRS:
            return seg.upper()
        m_pref = re.match(r"^([a-z]{2})_[a-z0-9]+", seg, re.IGNORECASE)
        if m_pref and m_pref.group(1).upper() in VALID_STATE_ABBRS:
            cand = m_pref.group(1).upper()
            if seg.lower().startswith(
                (
                    "az_",
                    "ar_",
                    "ca_",
                    "co_",
                    "fl_",
                    "ga_",
                    "il_",
                    "in_",
                    "md_",
                    "me_",
                    "mi_",
                    "mn_",
                    "mo_",
                    "nc_",
                    "nh_",
                    "nj_",
                    "nm_",
                    "nv_",
                    "ny_",
                    "oh_",
                    "or_",
                    "pa_",
                    "ri_",
                    "sc_",
                    "sd_",
                    "tn_",
                    "tx_",
                    "ut_",
                    "va_",
                    "vt_",
                    "wa_",
                    "wi_",
                    "wv_",
                    "wy_",
                    "ak_",
                )
            ):
                return cand
    leaf = norm_key.rsplit("/", 1)[-1]
    m_leaf = re.match(r"^([a-z]{2})_[a-z0-9]", leaf, re.IGNORECASE)
    if m_leaf and m_leaf.group(1).upper() in VALID_STATE_ABBRS:
        return m_leaf.group(1).upper()
    return ""


def _parse_election_year_and_type(
    source_r2_key: str,
    election_label: str = "",
    remap_cycle: str | None = None,
) -> tuple[int | None, str]:
    """Parse 4-digit election year and canonical ``election_type`` deterministically."""
    year: int | None = None
    cleaned_key = _PRE_ARCHIVE_BUCKET_RE.sub("", source_r2_key)
    leaf = _UPLOAD_STAMP_RE.sub("", cleaned_key.rsplit("/", 1)[-1])
    for text in (remap_cycle or "", election_label or "", leaf):
        yrs = extract_election_years(text)
        if yrs:
            year = int(yrs[0])
            break
        m_dt = _COMPACT_YYYYMMDD_RE.search(text)
        if m_dt:
            year = int(m_dt.group(1))
            break
    if year is None:
        yrs_path = extract_election_years(cleaned_key)
        if yrs_path:
            year = int(yrs_path[0])

    # Evaluate election type from highest-signal text first so a 2020 General bundle stored
    # inside a 2022_primaries directory keeps election_type="general".
    candidates = [t for t in (remap_cycle or "", election_label or "") if t.strip()]
    candidates.append(leaf)
    candidates.append(cleaned_key)

    def _classify_type(txt: str) -> str:
        low = txt.lower().replace("_", " ").replace("-", " ")
        if re.search(
            r"\b(?:primary\s+runoff|prim\s+runoff|pri\s+runoff|gen\s+prim\s+runoff|20\d{2}pr)\b",
            low,
        ):
            return "primary_runoff"
        if re.search(r"\b(?:special\s+runoff|special|recall|sp\s+gen)\b", low) or re.search(
            r"\b20\d{2}\s+07\s+28\b|\b20\d{2}\s+08\s+25\b", low
        ):
            return "special"
        if re.search(r"\bse\b", low) and "county" not in low:
            return "special"
        if re.search(
            r"\b(?:gen\s+prim|general\s+primary|preferential\s+primary|"
            r"presidential\s+primary|primary|prim)\b",
            low,
        ) or re.search(
            r"(?<!\d)20\d{2}(?:ppp|pp|p|prim|primary)(?![a-z0-9])|\bp\d{2}\b|\bprimaries\b",
            low,
        ):
            return "primary"
        if re.search(r"\b(?:coordinated|coord|20\d{2}c)\b", low):
            return "coordinated"
        if re.search(
            r"\b(?:municipal|maymuni|muni|mayoral|city\s+election|spring\s+election)\b",
            low,
        ):
            return "municipal"
        if (
            re.search(
                r"\b(?:general|gen|20\d{2}g|20\d{2}ge|2\dge|20falrec|20novgen|november|nov)\b",
                low,
            )
            or re.search(
                r"(?<![a-z])ge20\d{2}(?!\d)"
                r"|(?<!\d)20\d{2}(?:general|gen|novgen)(?![a-z0-9])"
                r"|\bnov\d{2}\b",
                low,
            )
            or re.search(r"20\d{2}\s+11\s+0[2-8]", low)
            or re.search(r"(?<!\d)20\d{2}11(?:0[1-9]|[12]\d|3[01])(?!\d)", low)
        ):
            return "general"
        return "unknown"

    for txt in candidates:
        etype = _classify_type(txt)
        if etype != "unknown":
            return year, etype
    if re.search(
        r"votedatabase_cvr_mirror/[a-z]{2}/20(?:20|22|24|26)__",
        cleaned_key,
        re.IGNORECASE,
    ) and not re.search(r"primar", cleaned_key, re.IGNORECASE):
        return year, "general"
    # Alaska statewide November general export carries a 14-digit timestamp without "general".
    if re.search(
        r"ak/ak_cvr_rcv_summary/cvr_export_20\d{2}11(?:0[1-9]|[12]\d|3[01])\d{6}\.zip$",
        cleaned_key,
        re.IGNORECASE,
    ):
        return year, "general"
    return year, "unknown"


def _extract_county_candidates_from_key(norm_key: str) -> list[tuple[str, str]]:
    """Return ``[(state_abbr, raw_county_candidate), ...]`` ordered highest-specificity first."""
    out: list[tuple[str, str]] = []
    leaf = norm_key.rsplit("/", 1)[-1]

    # Explicit "<County> County <ST>" in filename (e.g. adams__Thomas_County_GA).
    m_exp = _EXPLICIT_STATE_SUFFIX_COUNTY_RE.search(leaf)
    if m_exp:
        st_exp = m_exp.group(2).upper()
        if st_exp in VALID_STATE_ABBRS:
            tok = m_exp.group(1).strip(" _-.")
            if "__" in tok:
                tok = tok.rsplit("__", 1)[-1].strip(" _-.")
            out.append((st_exp, tok))

    m_civ = _CIVERA_PATH_RE.search(norm_key)
    if m_civ:
        out.append((m_civ.group(1).upper(), m_civ.group(2)))

    m_nv26 = _NV_2026_CVRS_RE.search(norm_key)
    if m_nv26:
        out.append(("NV", m_nv26.group(1)))

    m_vdb = _VDB_PATH_RE.search(norm_key)
    if m_vdb:
        out.append((m_vdb.group(1).upper(), m_vdb.group(2)))

    m_vdb_yr = _VDB_YEAR_SINGLE_RE.search(norm_key)
    if m_vdb_yr:
        out.append((m_vdb_yr.group(1).upper(), m_vdb_yr.group(2)))

    m_vdb_p22 = _VDB_2022_PRIM_RE.search(norm_key)
    if m_vdb_p22:
        out.append((m_vdb_p22.group(1).upper(), m_vdb_p22.group(2)))

    m_t4 = _TIER4_SERP_RE.search(norm_key)
    if m_t4:
        g2_up = m_t4.group(2).upper()
        st_t4 = g2_up if g2_up in VALID_STATE_ABBRS else m_t4.group(1).upper()
        out.append((st_t4, m_t4.group(3)))

    for pat_st_cty in (
        _TIER2_ST_RE,
        _TIER5_COUNTY_RE,
        _TIER7_HCR_RE,
        _TIER10_HCR_COUNTY_RE,
        _TIER12_CLARITY_RE,
        _TIER14_WP_RE,
        _TIER18_POLLS_RE,
        _TIER22B_RE,
        _TIER22C_RE,
        _TIER24A_CLARITY_RE,
        _TIER24C_DIR_RE,
        _TIER25B_SUB_RE,
        _TIER25B_RE,
        _TIER26A_RE,
        _TIER26B_RE,
        _TIER27_RE,
        _TIER29B_RE,
    ):
        m_sc = pat_st_cty.search(norm_key)
        if m_sc:
            out.append((m_sc.group(1).upper(), m_sc.group(2)))

    m_t29c = _TIER29C_RE.search(norm_key)
    if m_t29c:
        out.append((m_t29c.group(2).upper(), m_t29c.group(3)))

    m_t29e_vdb = _TIER29E_VDB_RE.search(norm_key)
    if m_t29e_vdb:
        st_e = m_t29e_vdb.group(1).upper()
        tail = re.sub(
            r"(?:\.(?:csv|xlsx|xls|zip|tar|json|jsonl|gz))+$",
            "",
            m_t29e_vdb.group(3),
            flags=re.I,
        )
        toks = [t for t in re.split(r"[_\s-]+", tail) if t and t.lower() not in _VDB_TOKEN_SKIP]
        # Longest-prefix first so multi-word counties (Clear Creek, Kit Carson) beat 1-word hits.
        # Keep unsplit form first so prefixes like McDuffie/DeKalb/DuPage aren't broken apart.
        for n in (3, 2, 1):
            if len(toks) >= n:
                cand_e = " ".join(toks[:n])
                out.append((st_e, cand_e))
                cand_split = re.sub(r"([a-z])([A-Z])", r"\1 \2", cand_e)
                if cand_split != cand_e:
                    out.append((st_e, cand_split))

    m_t29e = _TIER29E_DIRECT_RE.search(norm_key)
    if m_t29e and not leaf.lower().startswith("vdb_"):
        out.append((m_t29e.group(1).upper(), m_t29e.group(2)))

    m_t24c = _TIER24C_CIVERA_RE.search(norm_key)
    if m_t24c:
        out.append((m_t24c.group(1).upper(), m_t24c.group(2)))

    m_gen = _GENERIC_ST_COUNTY_RE.search(norm_key)
    if m_gen and m_gen.group(1).upper() in VALID_STATE_ABBRS:
        out.append((m_gen.group(1).upper(), m_gen.group(2)))

    return out


def _extract_election_date(
    source_r2_key: str,
    election_label: str = "",
    remap_cycle: str | None = None,
) -> str:
    """Extract canonical ``YYYY-MM-DD`` election date, ignoring export timestamps."""
    cleaned_key = _PRE_ARCHIVE_BUCKET_RE.sub("", source_r2_key)
    leaf = _UPLOAD_STAMP_RE.sub("", cleaned_key.rsplit("/", 1)[-1])
    leaf_no_ts = _EXPORT_TS_14_RE.sub(" ", leaf)
    for text in (remap_cycle or "", election_label or "", leaf_no_ts):
        if not text:
            continue
        m_iso = _ISO_DATE_RE.search(text)
        if m_iso:
            return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
        m_mdy = _MDY_DATE_RE.search(text)
        if m_mdy:
            return f"{m_mdy.group(3)}-{int(m_mdy.group(1)):02d}-{int(m_mdy.group(2)):02d}"
        m_sp = _SPACED_DATE_RE.search(text)
        if m_sp:
            return f"{m_sp.group(1)}-{int(m_sp.group(2)):02d}-{int(m_sp.group(3)):02d}"
        m_cmp = _ELECTION_YYYYMMDD_RE.search(text)
        if m_cmp:
            return f"{m_cmp.group(1)}-{m_cmp.group(2)}-{m_cmp.group(3)}"
    return ""


def _cycle_subkey(source_r2_key: str, geo: SilverGeoResolution) -> str:
    """Disambiguate distinct same-year elections lacking a full ``YYYY-MM-DD`` date."""
    if geo.election_date:
        return ""
    leaf = _UPLOAD_STAMP_RE.sub("", _PRE_ARCHIVE_BUCKET_RE.sub("", source_r2_key)).rsplit("/", 1)[
        -1
    ]
    low = leaf.lower()
    if re.search(r"(?:20\d{2}ppp|24ppp|pres(?:idential)?[_\s-]*prim)", low):
        return "ppp"
    m_my = _MONTH_YEAR_TOKEN_RE.search(low)
    if m_my:
        return f"m:{int(m_my.group(2)):04d}-{_MONTH_MAP[m_my.group(1).lower()]:02d}"
    m_ym = _YEAR_MONTH_TOKEN_RE.search(low)
    if m_ym:
        return f"m:{int(m_ym.group(1)):04d}-{_MONTH_MAP[m_ym.group(2).lower()]:02d}"
    return ""


def _state_fallback_resolution(
    state_abbr: str,
    election_year: int | None,
    election_type: str,
    method: str,
    election_date: str = "",
) -> SilverGeoResolution:
    st = state_abbr.upper()
    if st == "DC":
        return SilverGeoResolution(
            geo_grain="county",
            geo_code="11001",
            state_abbr="DC",
            county_fips_2022="11001",
            cd_geoid=None,
            election_year=election_year,
            election_type=election_type,
            canonical_geo_label="District of Columbia, DC",
            resolution_method=method,
            election_date=election_date,
        )
    sname = _ABBR_TO_STATE_NAME.get(st, st)
    return SilverGeoResolution(
        geo_grain="state",
        geo_code=f"STATE:{st}",
        state_abbr=st,
        county_fips_2022=None,
        cd_geoid=None,
        election_year=election_year,
        election_type=election_type,
        canonical_geo_label=f"{sname} (Statewide)",
        resolution_method=method,
        election_date=election_date,
    )


def resolve_silver_geo(
    source_r2_key: str,
    election_label: str = "",
    jurisdiction_name: str = "",
    state_abbr: str = "",
    *,
    county_lookup: Mapping[tuple[str, str], str] | None = None,
    overrides: Sequence[IntakeOverride] | None = None,
) -> SilverGeoResolution:
    """Resolve a Silver record to canonical geographic keys and election cycle offline."""
    norm_key = _normalize_path_text(source_r2_key)
    base_key = strip_part_suffix(norm_key)
    jname = (jurisdiction_name or "").strip()
    elabel = (election_label or "").strip()
    explicit_st = (state_abbr or "").strip().upper()
    if explicit_st not in VALID_STATE_ABBRS:
        explicit_st = ""

    # 1a. Curated path misfiling overrides (exact + .partNNN stripped).
    curated = CURATED_GEO_PATH_OVERRIDES.get(norm_key) or CURATED_GEO_PATH_OVERRIDES.get(base_key)
    if curated is not None:
        c_st, c_county, c_year, c_type = curated
        p_year, p_type = _parse_election_year_and_type(norm_key, elabel)
        edate = _extract_election_date(norm_key, elabel)
        yr = c_year if c_year is not None else p_year
        et = c_type if c_type != "unknown" else p_type
        fips, label = _lookup_county_fips(c_st, c_county, county_lookup=county_lookup)
        if fips is not None:
            return SilverGeoResolution(
                geo_grain="county",
                geo_code=fips,
                state_abbr=c_st,
                county_fips_2022=fips,
                cd_geoid=None,
                election_year=yr,
                election_type=et,
                canonical_geo_label=label,
                resolution_method="curated_path_override",
                election_date=edate,
            )
        return _state_fallback_resolution(c_st, yr, et, "curated_path_override_state", edate)

    # 1b. Oracle/overrides.json S1 remaps (dc/xyz -> MO Gasconade, Sauk -> TX Taylor, etc.).
    _, remap_dir = lookup_mirror_quarantine_or_remap(norm_key, overrides=overrides)
    remap_cycle = remap_dir.remap_cycle if remap_dir is not None else None
    yr, et = _parse_election_year_and_type(norm_key, elabel, remap_cycle=remap_cycle)
    edate = _extract_election_date(norm_key, elabel, remap_cycle=remap_cycle)

    if remap_dir is not None and remap_dir.remap_state:
        r_st = remap_dir.remap_state.strip().upper()
        r_county = (remap_dir.remap_county or "").strip()
        if r_county and r_county.lower() != "statewide":
            fips, label = _lookup_county_fips(r_st, r_county, county_lookup=county_lookup)
            if fips is not None:
                return SilverGeoResolution(
                    geo_grain="county",
                    geo_code=fips,
                    state_abbr=r_st,
                    county_fips_2022=fips,
                    cd_geoid=None,
                    election_year=yr,
                    election_type=et,
                    canonical_geo_label=label,
                    resolution_method="oracle_remap",
                    election_date=edate,
                )
        if r_st in VALID_STATE_ABBRS:
            return _state_fallback_resolution(r_st, yr, et, "oracle_remap_state", edate)

    # 2. Infer baseline state abbreviation from explicit arg, jurisdiction_name, or R2 path.
    j_county_part = jname
    j_st = ""
    if jname:
        m_jcs = _JUR_COUNTY_STATE_RE.match(jname)
        if m_jcs and m_jcs.group(2).upper() in VALID_STATE_ABBRS:
            j_county_part = m_jcs.group(1).strip()
            j_st = m_jcs.group(2).upper()
        elif len(jname) == 2 and jname.upper() in VALID_STATE_ABBRS:
            j_st = jname.upper()
            j_county_part = ""
        else:
            compact_j = re.sub(r"[^a-z]+", "", jname.lower())
            if compact_j in _STATE_NAME_KEY_TO_ABBR:
                j_st = _STATE_NAME_KEY_TO_ABBR[compact_j]
                j_county_part = ""

    path_st = _extract_state_from_key(norm_key)
    eff_st = explicit_st or j_st or path_st

    # 3. Special city / multi-county / independent municipal jurisdictions.
    special_haystack = f"{jname} | {elabel} | {norm_key}"
    for pat, grain, gcode, s_st, s_fips, s_cd, s_label in _SPECIAL_JURISDICTIONS:
        if pat.search(special_haystack):
            # Guard against e.g. "Portland, ME" matching Oregon's Portland regex.
            if s_st != eff_st and gcode == "CITY:4159000" and eff_st in VALID_STATE_ABBRS:
                continue
            return SilverGeoResolution(
                geo_grain=grain,
                geo_code=gcode,
                state_abbr=s_st,
                county_fips_2022=s_fips,
                cd_geoid=s_cd,
                election_year=yr,
                election_type=et,
                canonical_geo_label=s_label,
                resolution_method="special_jurisdiction",
                election_date=edate,
            )

    # 4a. Direct jurisdiction_name -> county FIPS (when non-empty and not state-only).
    if j_county_part and eff_st:
        fips, label = _lookup_county_fips(eff_st, j_county_part, county_lookup=county_lookup)
        if fips is not None:
            return SilverGeoResolution(
                geo_grain="county",
                geo_code=fips,
                state_abbr=eff_st,
                county_fips_2022=fips,
                cd_geoid=None,
                election_year=yr,
                election_type=et,
                canonical_geo_label=label,
                resolution_method="jurisdiction_name",
                election_date=edate,
            )

    # 4b. election_label parsing (e.g. GA "Appling 2024 11 05 Gen", "Fayette 2022 05 24 Gen Prim").
    if elabel and eff_st:
        m_ga = _GA_LABEL_RE.match(elabel)
        if m_ga:
            fips, label = _lookup_county_fips(eff_st, m_ga.group(1), county_lookup=county_lookup)
            if fips is not None:
                return SilverGeoResolution(
                    geo_grain="county",
                    geo_code=fips,
                    state_abbr=eff_st,
                    county_fips_2022=fips,
                    cd_geoid=None,
                    election_year=yr,
                    election_type=et,
                    canonical_geo_label=label,
                    resolution_method="election_label",
                    election_date=edate,
                )
        m_ecs = _JUR_COUNTY_STATE_RE.match(elabel)
        if m_ecs and m_ecs.group(2).upper() in VALID_STATE_ABBRS:
            e_st = m_ecs.group(2).upper()
            fips, label = _lookup_county_fips(e_st, m_ecs.group(1), county_lookup=county_lookup)
            if fips is not None:
                return SilverGeoResolution(
                    geo_grain="county",
                    geo_code=fips,
                    state_abbr=e_st,
                    county_fips_2022=fips,
                    cd_geoid=None,
                    election_year=yr,
                    election_type=et,
                    canonical_geo_label=label,
                    resolution_method="election_label",
                    election_date=edate,
                )

    # 4c. Full R2 path parsing (civera, votedatabase, tier4_serp, tier22c, tier29c, tier29e, etc.).
    for cand_st, cand_county in _extract_county_candidates_from_key(norm_key):
        use_st = cand_st if cand_st in VALID_STATE_ABBRS else eff_st
        if not use_st:
            continue
        fips, label = _lookup_county_fips(use_st, cand_county, county_lookup=county_lookup)
        if fips is not None:
            return SilverGeoResolution(
                geo_grain="county",
                geo_code=fips,
                state_abbr=use_st,
                county_fips_2022=fips,
                cd_geoid=None,
                election_year=yr,
                election_type=et,
                canonical_geo_label=label,
                resolution_method="r2_key_path",
                election_date=edate,
            )

    # 5. Statewide fallback (always non-null geo_code = STATE:<ST> when state is known).
    if eff_st in VALID_STATE_ABBRS:
        return _state_fallback_resolution(eff_st, yr, et, "state_fallback", edate)

    return SilverGeoResolution(
        geo_grain="unknown",
        geo_code="",
        state_abbr="",
        county_fips_2022=None,
        cd_geoid=None,
        election_year=yr,
        election_type=et,
        canonical_geo_label="",
        resolution_method="unresolved",
        election_date=edate,
    )


# ---------------------------------------------------------------------------
# 3. Partial coverage, residual reporting mode, and 2-stage CVR dedup
# ---------------------------------------------------------------------------

_PARTIAL_MARKER_RE = re.compile(r"(?:^|[^a-z0-9])partial(?:[^a-z0-9]|$)", re.IGNORECASE)
_PART_NUM_RE = re.compile(r"(?:_part_?|part)(\d+)(?:[^0-9]|$)", re.IGNORECASE)
_DALLAS_2024_PART_RE = re.compile(r"dallas.*2024", re.IGNORECASE)
_SPLIT_BALLOT_MODE_RE = re.compile(
    r"(?:e[-_\s]?day|election[-_\s]?day|mail[-_\s]?in|absentee|early[-_\s]?voting|"
    r"provisional|fed[-_\s]?pro|\d+_of_\d+)",
    re.IGNORECASE,
)
_ALLEGHENY_CONTEST_RE = re.compile(r"(alleghenycvr[a-z0-9]+)", re.IGNORECASE)
_MI_CONTEST_RE = re.compile(
    r"__cvr(hr\d+|presidential|president|senate|governor|"
    r"attorney[a-z]*|secretary[a-z]*|congress[a-z]*|staterep[a-z0-9]*|house[a-z0-9]*)"
    r"(?:\.|$|_)",
    re.IGNORECASE,
)
_BALLOT_REVIEW_RE = re.compile(
    r"(?:ballot[_\s-]*review|(?<![a-z0-9])br(?:[_-]br)?(?![a-z0-9]))",
    re.IGNORECASE,
)
_EXPLICIT_STATEWIDE_RE = re.compile(
    r"(?:^|[_-])(?:statewide|rest[_\s-]*of)(?:[_-]|$)|^all(?:[_-]|$)",
    re.IGNORECASE,
)
_DASH_SHARD_RE = re.compile(
    r"_-_\s*(\d+)(?:(?:\.(?:csv|xlsx|xls|zip|tar|json|jsonl|gz))+)?$",
    re.IGNORECASE,
)
_DASH_SHARD_MID_RE = re.compile(r"_-_(\d+)_-_", re.IGNORECASE)
_BR_SHARD_RE = re.compile(
    r"ballot[-_]?review[-_]?(\d+)(?:[_.-]|$)",
    re.IGNORECASE,
)
_NAMED_SHARD_RE = re.compile(
    r"(?:(?:^|[_-])(?:page|sheet|batch)[-_]?|cg)(\d+)(?:[_.-]|$)",
    re.IGNORECASE,
)
_CVR_NUM_SHARD_RE = re.compile(
    r"(?:cvr|nov\d{4}|primary)[-_](\d{1,2})(?:[_.-]|$)",
    re.IGNORECASE,
)
_EXPORT_SHARD_END_RE = re.compile(
    r"export[-_]?(\d{1,4})(?:(?:\.(?:csv|xlsx|xls|zip|tar|json|jsonl|gz))+)?$",
    re.IGNORECASE,
)
_EXPORT_SHARD_MID_RE = re.compile(r"(?:^|[_-])export_(\d{1,4})_", re.IGNORECASE)
_EXT_STRIP_RE = re.compile(r"(?:\.(?:csv|xlsx|xls|zip|tar|json|jsonl|gz))+$", re.IGNORECASE)
_NORM_CVR_GZ_RE = re.compile(r"__cvr\.csv\.gz$", re.IGNORECASE)

_CANDIDATE_ONLY_FORMATS: frozenset[str] = frozenset(
    {
        "dominion_csv_4row",
        "dominion_xlsx_4row",
        "clearballot_csv",
        "clearballot_2row_csv",
        "civera_graphql_jsonl",
    }
)
VALID_RESIDUAL_MODES: frozenset[str] = frozenset(
    {
        "separable_explicit",
        "combined_residual_only",
        "candidate_selections_only",
    }
)
_TRUST_RANK: dict[str, int] = {
    "official_or_primary": 3,
    "civic_or_academic_reference": 2,
    "unverified_third_party_mirror": 1,
}
_RESIDUAL_RANK: dict[str, int] = {
    "separable_explicit": 3,
    "combined_residual_only": 2,
    "candidate_selections_only": 1,
}


def is_partial_cvr_coverage(
    source_r2_key: str,
    *,
    extra_keys: Sequence[str] = (),
) -> tuple[bool, str]:
    """Flag partial CVR exports and incomplete multi-shard sets (e.g., Dallas TX 2024G)."""
    norm_key = _normalize_path_text(source_r2_key)
    leaf = norm_key.rsplit("/", 1)[-1]
    all_keys = [norm_key, *(_normalize_path_text(k) for k in extra_keys if k)]

    if _PARTIAL_MARKER_RE.search(leaf):
        return True, "filename_partial_marker"

    if _DALLAS_2024_PART_RE.search(norm_key) and (
        "h1_promoted" in norm_key.lower() or _PART_NUM_RE.search(leaf)
    ):
        has_part1 = any(
            (m := _PART_NUM_RE.search(k.rsplit("/", 1)[-1])) is not None
            and int(m.group(1)) == 1
            and _DALLAS_2024_PART_RE.search(k)
            for k in all_keys
        )
        if not has_part1:
            return True, "dallas_tx_2024g_missing_part1"

    m_part = _PART_NUM_RE.search(leaf)
    if m_part and int(m_part.group(1)) >= 2 and extra_keys:
        has_first = any(
            (m := _PART_NUM_RE.search(k.rsplit("/", 1)[-1])) is not None and int(m.group(1)) == 1
            for k in all_keys
        )
        if not has_first:
            return True, "missing_first_shard"

    m_dash = _DASH_SHARD_RE.search(leaf)
    if (
        m_dash
        and int(m_dash.group(1)) >= 2
        and (extra_keys or _DALLAS_2024_PART_RE.search(norm_key))
    ):
        folder_low = norm_key.rpartition("/")[0].lower()
        base_stem = leaf.lower()[: m_dash.start()].strip()
        same_folder = [
            _normalize_path_text(k)
            for k in all_keys
            if _normalize_path_text(k).rpartition("/")[0].lower() == folder_low
        ]
        has_first_dash = any(
            (mk := _DASH_SHARD_RE.search(k.rsplit("/", 1)[-1])) is not None
            and k.rsplit("/", 1)[-1].lower()[: mk.start()].strip() == base_stem
            and int(mk.group(1)) == 1
            for k in same_folder
        )
        has_unsharded = any(
            _EXT_STRIP_RE.sub("", k.rsplit("/", 1)[-1].lower()).strip() == base_stem
            for k in same_folder
        )
        if not has_first_dash and not has_unsharded:
            if _DALLAS_2024_PART_RE.search(norm_key):
                return True, "dallas_tx_2024g_missing_part1"
            return True, "missing_first_shard"

    return False, ""


def classify_residual_reporting_mode(
    vendor_format: str,
    source_r2_key: str = "",
    *,
    undervotes: int = 0,
    overvotes: int = 0,
    total_votes: int = 0,
    combined_residual_votes: int = 0,
) -> str:
    """Classify how a CVR export reports blank/overvote ballots (never fabricate 0.0%)."""
    vfmt = (vendor_format or "").strip().lower()
    low_key = _normalize_path_text(source_r2_key).lower()

    if vfmt in _CANDIDATE_ONLY_FORMATS:
        return "candidate_selections_only"
    if vfmt == "ess_cvr_csv" and "allegheny" in low_key:
        return "candidate_selections_only"
    if undervotes == 0 and overvotes == 0 and combined_residual_votes == 0 and total_votes >= 1000:
        return "candidate_selections_only"
    if combined_residual_votes > 0 and undervotes == 0 and overvotes == 0:
        return "combined_residual_only"
    return "separable_explicit"


def _trust_lane_for(source_trust: str) -> str:
    if source_trust == "official_or_primary":
        return "official"
    if source_trust == "civic_or_academic_reference":
        return "civic_reference"
    return "third_party_mirror"


def _effective_contest_scope(entry_scope: str, source_r2_key: str) -> str:
    scope = (entry_scope or "").strip().lower()
    if scope:
        return scope
    norm_key = _normalize_path_text(source_r2_key)
    low_key = norm_key.lower()
    leaf = norm_key.rsplit("/", 1)[-1]
    if _BALLOT_REVIEW_RE.search(leaf):
        return "ballot_review"
    if re.search(r"ballot[_\s-]*table", leaf, re.I):
        return "ballot_table"
    if re.search(r"batch[_\s-]*report", leaf, re.I):
        return "batch_report"
    if re.search(r"enr[_\s-]*precinct", leaf, re.I):
        return "enr_precinct"
    if re.search(r"(?:^|[_-])recount(?:[_.-]|$)", leaf, re.I):
        return "recount"
    if "minneapolis_official_cvr/" in low_key:
        stem = _EXT_STRIP_RE.sub("", leaf).lower()
        stem = re.sub(r"^20\d{2}[-_]+", "", stem)
        stem = re.sub(r"[-_\s]+", "-", stem).strip("-")
        if stem:
            return f"mpls:{stem}"
    m_all = _ALLEGHENY_CONTEST_RE.search(leaf)
    if m_all:
        return m_all.group(1).lower()
    if "/mi/" in low_key:
        m_mi = _MI_CONTEST_RE.search(leaf)
        if m_mi:
            return f"mi_contest:{m_mi.group(1).lower()}"
    return "all"


def _is_explicit_statewide_key(source_r2_key: str, geo: SilverGeoResolution) -> bool:
    if geo.geo_code == "11001":
        return True
    leaf = _normalize_path_text(source_r2_key).rsplit("/", 1)[-1]
    leaf_stem = _EXT_STRIP_RE.sub("", leaf)
    return bool(_EXPLICIT_STATEWIDE_RE.search(leaf_stem))


def _split_guard_token(
    source_r2_key: str,
    *,
    dash_shard_bases: frozenset[tuple[str, str]] = frozenset(),
) -> str:
    """Prevent merging complementary ballot-mode or multi-part shards in dedup."""
    norm_key = _normalize_path_text(source_r2_key)
    folder, _, leaf_raw = norm_key.rpartition("/")
    leaf = leaf_raw.lower()
    m_of = re.search(r"(\d+[-_]of[-_]\d+)", leaf)
    if m_of:
        return f"part:{m_of.group(1).replace('-', '_')}"
    m_p = _PART_NUM_RE.search(leaf)
    if m_p:
        return f"shard:{int(m_p.group(1))}"
    m_ds = _DASH_SHARD_RE.search(leaf)
    if m_ds:
        return f"dash_shard:{int(m_ds.group(1))}"
    m_dsm = _DASH_SHARD_MID_RE.search(leaf)
    if m_dsm:
        return f"dash_shard:{int(m_dsm.group(1))}"
    leaf_stem = _EXT_STRIP_RE.sub("", leaf)
    if (folder.lower(), leaf_stem) in dash_shard_bases:
        return "dash_shard:0"
    m_br = _BR_SHARD_RE.search(leaf)
    if m_br:
        return f"br_shard:{int(m_br.group(1))}"
    m_ns = _NAMED_SHARD_RE.search(leaf)
    if m_ns:
        return f"page_shard:{int(m_ns.group(1))}"
    m_ex = _EXPORT_SHARD_END_RE.search(leaf)
    if m_ex:
        return f"export_shard:{int(m_ex.group(1))}"
    m_ex_mid = _EXPORT_SHARD_MID_RE.search(leaf)
    if m_ex_mid:
        return f"export_shard:{int(m_ex_mid.group(1))}"
    m_cn = _CVR_NUM_SHARD_RE.search(leaf)
    if m_cn:
        return f"num_shard:{int(m_cn.group(1))}"
    if "by_mail" in leaf or "by-mail" in leaf:
        return "mode:by_mail"
    if "in_person" in leaf or "in-person" in leaf:
        return "mode:in_person"
    if "e-day" in leaf or "eday" in leaf or "election_day" in leaf or "election-day" in leaf:
        return "mode:eday"
    if "mail-in" in leaf or "mail_in" in leaf or "absentee" in leaf or "provisional" in leaf:
        return "mode:non_eday"
    return ""


@dataclass(frozen=True)
class CvrKeyCandidate:
    """Input metadata for 2-stage CVR deduplication."""

    source_r2_key: str
    source_sha256: str = ""
    source_trust: str = ""
    source_group: str = ""
    vendor_format: str = ""
    row_count: int = 0
    total_votes: int = 0
    undervotes: int = 0
    overvotes: int = 0
    combined_residual_votes: int = 0
    election_label: str = ""
    jurisdiction_name: str = ""
    state_abbr: str = ""
    contest_scope: str = ""
    bundle_key: str = ""
    is_h1_promoted: bool = False


@dataclass(frozen=True)
class CvrDedupDecision:
    """Deterministic keep/exclude decision with provenance for one CVR key."""

    source_r2_key: str
    keep: bool
    exclusion_reason: str
    canonical_keeper_key: str
    source_trust: str
    trust_lane: str
    geo_code: str
    election_year: int | None
    election_type: str
    contest_scope: str
    residual_reporting_mode: str
    partial_cvr_coverage: bool
    partial_reason: str
    stage: str
    election_date: str = ""


def _coerce_candidate(item: Mapping[str, Any] | CvrKeyCandidate) -> CvrKeyCandidate:
    if isinstance(item, CvrKeyCandidate):
        return item
    return CvrKeyCandidate(
        source_r2_key=str(item.get("source_r2_key") or item.get("r2_key") or ""),
        source_sha256=str(item.get("source_sha256") or item.get("sha256") or ""),
        source_trust=str(item.get("source_trust") or ""),
        source_group=str(item.get("source_group") or ""),
        vendor_format=str(item.get("vendor_format") or ""),
        row_count=int(item.get("row_count") or 0),
        total_votes=int(item.get("total_votes") or 0),
        undervotes=int(item.get("undervotes") or 0),
        overvotes=int(item.get("overvotes") or 0),
        combined_residual_votes=int(item.get("combined_residual_votes") or 0),
        election_label=str(item.get("election_label") or ""),
        jurisdiction_name=str(item.get("jurisdiction_name") or ""),
        state_abbr=str(item.get("state_abbr") or ""),
        contest_scope=str(item.get("contest_scope") or ""),
        bundle_key=str(item.get("bundle_key") or item.get("silver_file") or ""),
        is_h1_promoted=bool(
            item.get("is_h1_promoted")
            or ("h1_promoted" in str(item.get("source_r2_key") or "").lower())
        ),
    )


def select_canonical_cvr_keys(
    entries: Sequence[Mapping[str, Any] | CvrKeyCandidate],
    *,
    county_lookup: Mapping[tuple[str, str], str] | None = None,
    overrides: Sequence[IntakeOverride] | None = None,
) -> list[CvrDedupDecision]:
    """Run deterministic 2-stage CVR dedup (intra-bundle + cross-file by trust lane)."""
    candidates = [_coerce_candidate(e) for e in entries]
    if not candidates:
        return []
    all_keys = [c.source_r2_key for c in candidates]
    dash_shard_base_set: set[tuple[str, str]] = set()
    for rk in all_keys:
        norm_rk = _normalize_path_text(rk)
        folder, _, leaf_raw = norm_rk.rpartition("/")
        leaf_low = leaf_raw.lower()
        m_ds = _DASH_SHARD_RE.search(leaf_low)
        if m_ds:
            base_stem = leaf_low[: m_ds.start()].strip()
            if base_stem:
                dash_shard_base_set.add((folder.lower(), base_stem))
    dash_shard_bases = frozenset(dash_shard_base_set)

    enriched: list[dict[str, Any]] = []
    for c in candidates:
        trust = infer_source_trust(
            c.source_r2_key,
            existing_trust=c.source_trust or None,
            source_group=c.source_group,
        )
        lane = _trust_lane_for(trust)
        geo = resolve_silver_geo(
            c.source_r2_key,
            election_label=c.election_label,
            jurisdiction_name=c.jurisdiction_name,
            state_abbr=c.state_abbr,
            county_lookup=county_lookup,
            overrides=overrides,
        )
        res_mode = classify_residual_reporting_mode(
            c.vendor_format,
            c.source_r2_key,
            undervotes=c.undervotes,
            overvotes=c.overvotes,
            total_votes=c.total_votes,
            combined_residual_votes=c.combined_residual_votes,
        )
        is_partial, partial_reason = is_partial_cvr_coverage(c.source_r2_key, extra_keys=all_keys)
        inner_dup = lookup_known_mirror_entry(c.source_r2_key, KNOWN_MIRROR_INNER_DUPLICATES)
        dup_key = lookup_known_mirror_entry(c.source_r2_key, KNOWN_DUPLICATE_MIRROR_KEYS)
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(c.source_r2_key, overrides=overrides)
        is_mislabeled = (
            q_entry is not None
            and lookup_known_mirror_entry(c.source_r2_key, KNOWN_MISLABELED_MIRROR_KEYS) is not None
            and remap_dir is None
        )
        is_oracle_dup = (inner_dup is not None) or (dup_key is not None)
        bundle = c.bundle_key.strip() or _normalize_path_text(c.source_r2_key).rsplit("/", 1)[0]
        scope = _effective_contest_scope(c.contest_scope, c.source_r2_key)
        split_guard = _split_guard_token(c.source_r2_key, dash_shard_bases=dash_shard_bases)
        allow_geo_dedup = geo.resolution_method != "state_fallback" or _is_explicit_statewide_key(
            c.source_r2_key, geo
        )
        cycle_sub = _cycle_subkey(c.source_r2_key, geo)
        enriched.append(
            {
                "cand": c,
                "trust": trust,
                "lane": lane,
                "geo": geo,
                "cycle_sub": cycle_sub,
                "res_mode": res_mode,
                "is_partial": is_partial,
                "partial_reason": partial_reason,
                "is_inner_dup": inner_dup is not None,
                "is_oracle_dup": is_oracle_dup,
                "is_mislabeled": is_mislabeled,
                "bundle": bundle,
                "scope": scope,
                "split_guard": split_guard,
                "allow_geo_dedup": allow_geo_dedup,
                "is_norm_cvr_gz": bool(_NORM_CVR_GZ_RE.search(c.source_r2_key)),
                "keep": True,
                "exclusion_reason": "",
                "keeper": c.source_r2_key,
                "stage": "kept",
            }
        )

    def _rank_key(rec: dict[str, Any]) -> tuple[Any, ...]:
        c: CvrKeyCandidate = rec["cand"]
        return (
            0 if rec["is_mislabeled"] else 1,
            0 if rec["is_oracle_dup"] else 1,
            0 if rec["is_partial"] else 1,
            _TRUST_RANK.get(rec["trust"], 0),
            0 if c.is_h1_promoted else 1,
            _RESIDUAL_RANK.get(rec["res_mode"], 0),
            1 if rec["is_norm_cvr_gz"] else 0,
            c.total_votes,
            c.row_count,
            # Lexicographically smallest key wins ties deterministically.
            tuple(-ord(ch) for ch in c.source_r2_key),
        )

    # Hard quarantine for oracle-flagged inner duplicates and unremapped mislabels.
    for rec in enriched:
        if rec["is_inner_dup"]:
            rec["keep"] = False
            rec["exclusion_reason"] = "known_mirror_inner_duplicate"
            rec["stage"] = "oracle_quarantine"
        elif rec["is_oracle_dup"]:
            rec["keep"] = False
            rec["exclusion_reason"] = "known_mirror_duplicate"
            rec["stage"] = "oracle_quarantine"
        elif rec["is_mislabeled"]:
            rec["keep"] = False
            rec["exclusion_reason"] = "known_mislabeled_quarantine"
            rec["stage"] = "oracle_quarantine"

    # Stage 1: intra-bundle dedup (raw .xlsx/.csv/.zip + *__cvr.csv.gz OR exact SHA-256).
    stage1_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    stage1_sha_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    dated_by_bgs: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for rec in enriched:
        if not rec["keep"]:
            continue
        c: CvrKeyCandidate = rec["cand"]
        if c.source_sha256.strip():
            sha_k = (rec["bundle"], c.source_sha256.strip().lower())
            stage1_sha_groups.setdefault(sha_k, []).append(rec)
        geo: SilverGeoResolution = rec["geo"]
        if (
            rec["allow_geo_dedup"]
            and geo.geo_code
            and geo.election_year is not None
            and not rec["split_guard"]
        ):
            gkey = (
                rec["bundle"],
                geo.geo_code,
                geo.election_year,
                geo.election_type,
                geo.election_date,
                rec["cycle_sub"],
                rec["scope"],
            )
            stage1_groups.setdefault(gkey, []).append(rec)
            dated_by_bgs.setdefault((rec["bundle"], geo.geo_code, rec["scope"]), []).append(rec)

    for grp in stage1_sha_groups.values():
        if len(grp) <= 1:
            continue
        winner = max(grp, key=_rank_key)
        for rec in grp:
            if rec is winner or not rec["keep"]:
                continue
            rec["keep"] = False
            rec["exclusion_reason"] = "dedup_stage1_intra_bundle"
            rec["keeper"] = winner["cand"].source_r2_key
            rec["stage"] = "stage1_intra_bundle"

    # Fold undated normalized *__cvr.csv.gz siblings into a uniquely matched dated Stage 1
    # group within the same (bundle, geo_code, scope) so multi-year counties never collide.
    for rec in enriched:
        if (
            not rec["keep"]
            or not rec["is_norm_cvr_gz"]
            or rec["split_guard"]
            or not rec["allow_geo_dedup"]
        ):
            continue
        geo = rec["geo"]
        if not geo.geo_code or geo.election_year is not None:
            continue
        siblings = [
            s
            for s in dated_by_bgs.get((rec["bundle"], geo.geo_code, rec["scope"]), [])
            if s["keep"]
        ]
        if not siblings:
            continue
        rec_et = geo.election_type
        m_pre_bound = re.search(r"pre(20\d{2})(?:__|\b)", rec["cand"].source_r2_key, re.I)
        max_year_excl = int(m_pre_bound.group(1)) if m_pre_bound else None
        compat_sibs = [
            s
            for s in siblings
            if (
                max_year_excl is None
                or s["geo"].election_year is None
                or s["geo"].election_year < max_year_excl
            )
            and (
                rec_et == "unknown"
                or s["geo"].election_type == "unknown"
                or s["geo"].election_type == rec_et
            )
        ]
        if not compat_sibs:
            continue
        distinct_cycles = {
            (
                s["geo"].election_year,
                s["geo"].election_type,
                s["geo"].election_date,
                s["cycle_sub"],
            )
            for s in compat_sibs
        }
        target_cycle: tuple[int | None, str, str, str] | None = None
        if len(distinct_cycles) == 1:
            target_cycle = next(iter(distinct_cycles))
        else:
            c = rec["cand"]
            if c.row_count > 0 or c.total_votes > 0:
                vote_matches = [
                    s
                    for s in compat_sibs
                    if s["cand"].row_count == c.row_count and s["cand"].total_votes == c.total_votes
                ]
                match_cycles = {
                    (
                        s["geo"].election_year,
                        s["geo"].election_type,
                        s["geo"].election_date,
                        s["cycle_sub"],
                    )
                    for s in vote_matches
                }
                if len(match_cycles) == 1:
                    target_cycle = next(iter(match_cycles))
        if target_cycle is None:
            continue
        t_yr, t_et, t_edate, t_csub = target_cycle
        resolved_et = t_et if t_et != "unknown" else rec_et
        resolved_edate = t_edate or geo.election_date
        rec["geo"] = replace(
            geo,
            election_year=t_yr,
            election_type=resolved_et,
            election_date=resolved_edate,
        )
        rec["cycle_sub"] = t_csub
        gkey = (rec["bundle"], geo.geo_code, t_yr, t_et, t_edate, t_csub, rec["scope"])
        stage1_groups.setdefault(gkey, []).append(rec)

    for grp in stage1_groups.values():
        survivors = [r for r in grp if r["keep"]]
        if len(survivors) <= 1:
            continue
        has_norm_sibling = any(r["is_norm_cvr_gz"] for r in survivors)
        if not has_norm_sibling:
            # Also dedup exact same geo/year/type/date/scope within the same bundle even when
            # formats differ (.xlsx vs .csv vs .zip), keeping deterministic winner.
            exts = {
                r["cand"].source_r2_key.rsplit("/", 1)[-1].lower().split(".", 1)[-1]
                for r in survivors
            }
            if len(exts) <= 1:
                continue
        winner = max(survivors, key=_rank_key)
        for rec in survivors:
            if rec is winner:
                continue
            rec["keep"] = False
            rec["exclusion_reason"] = "dedup_stage1_intra_bundle"
            rec["keeper"] = winner["cand"].source_r2_key
            rec["stage"] = "stage1_intra_bundle"

    # Stage 2: cross-file dedup strictly separated by trust_lane.
    stage2_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for rec in enriched:
        if not rec["keep"] or not rec["allow_geo_dedup"]:
            continue
        geo = rec["geo"]
        if not geo.geo_code or geo.election_year is None or rec["split_guard"]:
            continue
        gkey = (
            rec["lane"],
            geo.geo_code,
            geo.election_year,
            geo.election_type,
            geo.election_date,
            rec["cycle_sub"],
            rec["scope"],
        )
        stage2_groups.setdefault(gkey, []).append(rec)

    for grp in stage2_groups.values():
        if len(grp) <= 1:
            continue
        winner = max(grp, key=_rank_key)
        for rec in grp:
            if rec is winner:
                continue
            rec["keep"] = False
            rec["exclusion_reason"] = "dedup_stage2_cross_file"
            rec["keeper"] = winner["cand"].source_r2_key
            rec["stage"] = "stage2_cross_file"

    # If a quarantined oracle dup shares a surviving canonical keeper in the same
    # (lane, geo, year, type, date, cycle_sub, scope), point canonical_keeper_key at that winner.
    keepers_by_group: dict[tuple[Any, ...], str] = {}
    for rec in enriched:
        if rec["keep"]:
            geo = rec["geo"]
            gkey = (
                rec["lane"],
                geo.geo_code,
                geo.election_year,
                geo.election_type,
                geo.election_date,
                rec["cycle_sub"],
                rec["scope"],
            )
            keepers_by_group[gkey] = rec["cand"].source_r2_key

    decisions: list[CvrDedupDecision] = []
    for rec in enriched:
        c = rec["cand"]
        geo = rec["geo"]
        keeper = rec["keeper"]
        if not rec["keep"] and keeper == c.source_r2_key:
            gkey = (
                rec["lane"],
                geo.geo_code,
                geo.election_year,
                geo.election_type,
                geo.election_date,
                rec["cycle_sub"],
                rec["scope"],
            )
            keeper = keepers_by_group.get(gkey, "")
        decisions.append(
            CvrDedupDecision(
                source_r2_key=c.source_r2_key,
                keep=bool(rec["keep"]),
                exclusion_reason=rec["exclusion_reason"],
                canonical_keeper_key=keeper,
                source_trust=rec["trust"],
                trust_lane=rec["lane"],
                geo_code=geo.geo_code,
                election_year=geo.election_year,
                election_type=geo.election_type,
                contest_scope=rec["scope"],
                residual_reporting_mode=rec["res_mode"],
                partial_cvr_coverage=bool(rec["is_partial"]),
                partial_reason=rec["partial_reason"],
                stage=rec["stage"],
                election_date=geo.election_date,
            )
        )
    return decisions


__all__ = [
    "CURATED_GEO_PATH_OVERRIDES",
    "CvrDedupDecision",
    "CvrKeyCandidate",
    "LEGACY_SOURCE_TRUST_MAP",
    "SilverGeoResolution",
    "VALID_RESIDUAL_MODES",
    "VALID_SOURCE_TRUST_VALUES",
    "classify_residual_reporting_mode",
    "enforce_trust_reconciliation",
    "infer_source_trust",
    "is_partial_cvr_coverage",
    "load_default_county_crosswalk",
    "normalize_county_key",
    "normalize_trust_columns",
    "resolve_silver_geo",
    "select_canonical_cvr_keys",
]
