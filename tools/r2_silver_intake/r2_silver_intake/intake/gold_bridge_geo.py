"""Offline geographic and election-cycle resolution for Silver R2 artifacts.

Parses catalog keys, labels, and oracle remaps into canonical FIPS/state/cycle keys with
zero R2 network calls.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
import re

from r2_silver_intake.intake.gold_bridge_geo_tables import (
    _ABBR_TO_STATE_NAME,
    _SPECIAL_JURISDICTIONS,
    _STATE_NAME_KEY_TO_ABBR,
    _VDB_TOKEN_SKIP,
    CURATED_GEO_PATH_OVERRIDES,
    VALID_STATE_ABBRS,
    _lookup_county_fips,
)
from r2_silver_intake.intake.gold_bridge_trust import _normalize_path_text
from r2_silver_intake.intake.oracle import (
    extract_election_years,
    lookup_mirror_quarantine_or_remap,
    strip_part_suffix,
)
from r2_silver_intake.intake.overrides import IntakeOverride

_EXPLICIT_STATE_SUFFIX_COUNTY_RE = re.compile(
    r"([A-Za-z][A-Za-z_.\s-]{1,40}?)[_\s]+County[_\s]+([A-Z]{2})(?:[_\s.]|$)",
    re.IGNORECASE,
)
_GA_LABEL_RE = re.compile(
    r"^([A-Za-z][A-Za-z.\s'-]+?)\s*"
    r"(?:(20\d{2})\s+(?:\d{1,2}|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\s+\d{1,2}"
    r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\s+\d{1,2}\s+(20\d{2})"
    r"|\d{1,2}\s+\d{1,2}\s+(20\d{2}))\b",
    re.IGNORECASE,
)
_LABEL_COUNTY_CYCLE_RE = re.compile(
    r"^(?:20\d{2}\s+)?([A-Za-z][A-Za-z.\s'-]{1,30}?)\s+"
    r"(?:County\s+)?(?:20\d{2}\s+)?"
    r"(?:Primary|General|Nov\s+20\d{2}|Jan\s+20\d{2}|Election)\b",
    re.IGNORECASE,
)
_JUR_COUNTY_STATE_RE = re.compile(
    r"^(.+?)(?:\s+(?:county|parish|borough|census\s+area))?\s*,\s*([A-Z]{2})$",
    re.IGNORECASE,
)
_CLARK_NV_RE = re.compile(r"(?:^|/)clark_nv/", re.IGNORECASE)
_HAYS_TX_RE = re.compile(r"tier29d_hays_tx_chrome/tx/hays_", re.IGNORECASE)
_TIER12_COUNTY_DIR_RE = re.compile(
    r"tier12_(?:chrome_beta|greedy_extras)/([a-z]{2})_([a-z0-9_]+?)(?:_clarity)?/",
    re.IGNORECASE,
)
_RCV_REPORT_COUNTY_RE = re.compile(r"rcv_report_([A-Z]{2})_([a-z][a-z0-9]+)_", re.IGNORECASE)
_W3_PROTOCOLS_COUNTY_RE = re.compile(
    r"w3_protocols/enhanced_voting/([A-Za-z][A-Za-z_ ]+?)_County\.xlsx$",
    re.IGNORECASE,
)
_VDB_COUNTY_YEAR_PREFIX_RE = re.compile(
    r"votedatabase_cvr_mirror/([a-z]{2})/([A-Za-z][A-Za-z_'-]+?)_20\d{2}__",
    re.IGNORECASE,
)
_VDB_2022_PRIM_COUNTY_RE = re.compile(
    r"votedatabase_cvr_mirror/2022_primaries/([a-z]{2})/"
    r"(?:(?:nevada|oregon|ohio|georgia|florida|texas|colorado)_)?([A-Za-z][A-Za-z_'-]+?)"
    r"(?:_County|_Co\.|CVR|_Oregon|\.zip)",
    re.IGNORECASE,
)
_CIVERA_PATH_RE = re.compile(r"civera_graphql/([a-z]{2})/([a-z0-9_'-]+)/", re.IGNORECASE)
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
    r"([a-z]{2})_([a-z0-9_]+?)_(?:20\d{2}|11[-_]2\d|cvr|gen|prim)",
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
_TIER5_COUNTY_RE = re.compile(r"tier5_county_([a-z]{2})/\1_([a-z0-9]+?)_", re.IGNORECASE)
_TIER18_POLLS_RE = re.compile(
    r"tier18_greedy_polls/([a-z]{2})_([a-z0-9]+?)_(?:kml|pdf)/",
    re.IGNORECASE,
)
_TIER10_HCR_COUNTY_RE = re.compile(r"tier10_hcr_crm_ae/hcr_([a-z]{2})_([a-z0-9]+?)/", re.IGNORECASE)
_ELECTION_YYYYMMDD_RE = re.compile(
    r"(?<!export_)(?<!exported_)(?<!created_)(?<!updated_)(?<!generated_)"
    r"(?<!\d)(20[0-3]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)",
    re.IGNORECASE,
)
MIN_ELECTION_YEAR = 2000


def default_max_election_year(today: date | None = None) -> int:
    """Return the clock-derived upper bound for valid election years (injected for tests)."""
    return (today or date.today()).year


_UPLOAD_STAMP_RE = re.compile(
    r"(?:\.(?:csv|xlsx|xls|zip))?-20\d{2}-\d{1,2}-\d{1,2}_[0-9._-]+"
    r"|[-_]20\d{2}-?(?:0[1-9]|1[0-2])-?(?:0[1-9]|[12]\d|3[01])T\d{6}Z?(?:-\d{3})?"
    r"|cvr[_ ]?export[-_](?:\d{14}|\d{1,2}[-_]\d{1,2}[-_]20\d{2}"
    r"(?:[_-]\d{1,2}[-_]\d{2}[-_]\d{2}(?:[_-](?:am|pm))?)?)"
    r"|-(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01])-20\d{2}(?=[._]|$)",
    re.IGNORECASE,
)
_AK_EXPORT_YEAR_RE = re.compile(
    r"ak/ak_cvr_rcv_summary/cvr_export_(20\d{2})11(?:0[1-9]|[12]\d|3[01])\d{6}\.zip$",
    re.IGNORECASE,
)
_MM_YY_GENERAL_RE = re.compile(r"(?:^|[_-])11[-_](2\d)(?:[_.-]|$)")
_BALLOT_IMAGE_FILE_RE = re.compile(r"^\d{1,5}[ci]\.(?:pdf|tif|tiff|jpg|jpeg|png)$", re.IGNORECASE)
_US_PRESIDENTIAL_CONTEST_RE = re.compile(
    r"\b(?:"
    r"(?:u\.?\s*s\.?|united\s+states)\s+president\b"
    r"|(?:u\.?\s*s\.?\s+|united\s+states\s+)?president(?:"
    r"ial\s+electors"
    r"|\s*(?:(?:and|/|&|-|,)\s*)?vice[- ]?president"
    r"|\s+of\s+the\s+united\s+states"
    r")\b"
    r")",
    re.IGNORECASE,
)
_NON_US_PRESIDENT_RE = re.compile(
    r"\b(?:council|village|forest|school|board|borough|town|commission|police\s+jury)\b",
    re.IGNORECASE,
)
# Only Alaska administers elections purely statewide without county election offices.
_EXPLICIT_STATEWIDE_STATES: frozenset[str] = frozenset({"AK"})
_EXPLICIT_STATEWIDE_KEY_RE = re.compile(
    r"(?:^|[/_-])(?:"
    r"statewide(?!.*disclosure_controlled)"
    r"|rest_of_vermont|nealmcb_auditcenter|me_2026_06_rcv|rcv_report_me_"
    r"|me_2026p_dem_gov|rcv_report_wy_dem"
    r"|r1_de_post_election_audits|r2_ct_uconn|ok_post_election_audits|r2_audit_results_refs"
    r"|al_democratic_party_primary|alabama_democrat_party_primary|nh_2024_ge_names_on_checklist"
    r")(?:[/_.-]|$)",
    re.IGNORECASE,
)


def is_us_presidential_contest(contest_name: str) -> bool:
    """Return True when ``contest_name`` names a U.S. Presidential general-ballot contest."""
    text = (contest_name or "").strip()
    if not text or _NON_US_PRESIDENT_RE.search(text):
        return False
    return bool(_US_PRESIDENTIAL_CONTEST_RE.search(text))


def _strip_archive_member(key: str) -> tuple[str, str]:
    """Split ``archive.zip::inner/member`` into ``(outer, inner)``."""
    outer, sep, inner = key.partition("::")
    return (outer, inner) if sep else (key, "")


def _extract_valid_years(text: str, *, max_year: int | None = None) -> list[int]:
    if not text:
        return []
    eff_max = default_max_election_year() if max_year is None else max_year
    out: list[int] = []
    for raw in extract_election_years(text):
        yr = int(raw)
        if MIN_ELECTION_YEAR <= yr <= eff_max and yr not in out:
            out.append(yr)
    return out


def _is_explicit_statewide(
    norm_key: str,
    eff_st: str,
    jname: str,
    elabel: str,
    j_county_part: str = "",
) -> bool:
    if eff_st in _EXPLICIT_STATEWIDE_STATES:
        return True
    if jname.strip().upper() == "STATEWIDE":
        return True
    if j_county_part:
        return False
    if _EXPLICIT_STATEWIDE_KEY_RE.search(norm_key):
        return True
    return "statewide" in (elabel or "").lower() and "direct primary" not in (elabel or "").lower()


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

_STATE_PREFIX_SEG_ALLOW: tuple[str, ...] = (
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
_NON_STATE_PREFIX_RE = re.compile(
    r"^(?:in_person|in_county|in_state|as_filed|as_of|de_dup|id_map|id_lookup|co_op)(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)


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


def _extract_state_from_key(norm_key: str) -> str:
    low = norm_key.lower()
    if "portlandme" in low:
        return "ME"
    if "nv_2026_cvrs/" in low:
        return "NV"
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
        if m and m.group(1).upper() in VALID_STATE_ABBRS:
            return m.group(1).upper()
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
    m_rcv = re.search(r"rcv_report_([A-Z]{2})_", norm_key, re.IGNORECASE)
    if m_rcv and m_rcv.group(1).upper() in VALID_STATE_ABBRS:
        return m_rcv.group(1).upper()
    parts = [p for p in norm_key.split("/")[:-1] if p]
    for seg in reversed(parts):
        if len(seg) == 2 and seg.upper() in VALID_STATE_ABBRS:
            return seg.upper()
        m_pref = re.match(r"^([a-z]{2})_[a-z0-9]+", seg, re.IGNORECASE)
        if (
            not _NON_STATE_PREFIX_RE.search(seg)
            and m_pref
            and m_pref.group(1).upper() in VALID_STATE_ABBRS
            and seg.lower().startswith(_STATE_PREFIX_SEG_ALLOW)
        ):
            return m_pref.group(1).upper()
    leaf = norm_key.rsplit("/", 1)[-1]
    if _NON_STATE_PREFIX_RE.search(leaf):
        return ""
    m_leaf = re.match(r"^([a-z]{2})_[a-z0-9]", leaf, re.IGNORECASE)
    if m_leaf and m_leaf.group(1).upper() in VALID_STATE_ABBRS:
        return m_leaf.group(1).upper()
    return ""


def _parse_election_year_and_type(
    source_r2_key: str,
    election_label: str = "",
    remap_cycle: str | None = None,
    *,
    max_election_year: int | None = None,
) -> tuple[int | None, str]:
    """Parse 4-digit election year and canonical ``election_type`` deterministically."""
    eff_max = default_max_election_year() if max_election_year is None else max_election_year
    year: int | None = None
    cleaned_key = _PRE_ARCHIVE_BUCKET_RE.sub("", source_r2_key)
    outer_key, member_path = _strip_archive_member(cleaned_key)
    m_ak = _AK_EXPORT_YEAR_RE.search(outer_key)
    if m_ak:
        ak_yr = int(m_ak.group(1))
        if MIN_ELECTION_YEAR <= ak_yr <= eff_max:
            return ak_yr, "general"

    outer_dir, _, raw_leaf = outer_key.rpartition("/")
    leaf = _UPLOAD_STAMP_RE.sub(" ", raw_leaf)
    stripped_key = f"{outer_dir}/{leaf}" if outer_dir else leaf
    member_leaf = member_path.rsplit("/", 1)[-1] if member_path else ""
    safe_member_leaf = "" if _BALLOT_IMAGE_FILE_RE.match(member_leaf) else member_leaf

    search_texts = [remap_cycle or "", election_label or "", leaf]
    if safe_member_leaf:
        search_texts.append(safe_member_leaf)
    for text in search_texts:
        yrs = _extract_valid_years(text, max_year=eff_max)
        if yrs:
            year = yrs[0]
            break
        m_dt = _COMPACT_YYYYMMDD_RE.search(text)
        if m_dt:
            cand_yr = int(m_dt.group(1))
            if MIN_ELECTION_YEAR <= cand_yr <= eff_max:
                year = cand_yr
                break
        m_my = _MM_YY_GENERAL_RE.search(text)
        if m_my:
            cand_yr = 2000 + int(m_my.group(1))
            if MIN_ELECTION_YEAR <= cand_yr <= eff_max:
                year = cand_yr
                break
    if year is None and outer_dir:
        yrs_path = _extract_valid_years(outer_dir, max_year=eff_max)
        if yrs_path:
            year = yrs_path[0]

    candidates = [t for t in (remap_cycle or "", election_label or "") if t.strip()]
    candidates.append(leaf)
    if outer_dir:
        candidates.append(outer_dir)
    if safe_member_leaf:
        candidates.append(safe_member_leaf)

    def _classify_type(txt: str) -> str:
        low = txt.lower().replace("_", " ").replace("-", " ")
        if re.search(
            r"\b(?:primary\s+runoff|prim\s+runoff|pri\s+runoff|gen\s+prim\s+runoff|20\d{2}pr)\b",
            low,
        ):
            return "primary_runoff"
        if re.search(
            r"\b(?:gen\s+prim|general\s+primary|preferential\s+primary|"
            r"presidential\s+primary|primary|prim)\b",
            low,
        ) or re.search(
            r"(?<!\d)20\d{2}(?:ppp|pp|p|prim|primary)(?![a-z0-9])|\bp\d{2}\b|\bprimaries\b",
            low,
        ):
            return "primary"
        if re.search(r"\b(?:special\s+runoff|recall|sp\s+gen)\b", low) or re.search(
            r"\b20\d{2}\s+07\s+28\b|\b20\d{2}\s+08\s+25\b", low
        ):
            return "special"
        # Explicit general-election tokens win over secondary "& Special" / "and Municipal" labels.
        if re.search(
            r"\b(?:general|gen|20\d{2}g|20\d{2}ge|2\dge|20falrec|20novgen)\b",
            low,
        ) or re.search(
            r"(?<![a-z])ge20\d{2}(?!\d)|(?<!\d)20\d{2}(?:general|gen|novgen)(?![a-z0-9])",
            low,
        ):
            return "general"
        if re.search(r"\bspecial\b", low):
            return "special"
        if re.search(r"\bse\b", low) and "county" not in low:
            return "special"
        if re.search(r"\b(?:coordinated|coord)\b", low) or re.search(
            r"(?<!\d)20[0-2]\dc(?![a-z0-9]|\.(?:pdf|tif|tiff|jpg|png)\b)", low
        ):
            return "coordinated"
        if re.search(
            r"\b(?:municipal|maymuni|muni|mayoral|city\s+election|spring\s+election)\b",
            low,
        ):
            return "municipal"
        # November date heuristics apply only when no explicit election type was stated.
        if (
            re.search(r"\b(?:november|nov)\b|\bnov\d{2}\b", low)
            or re.search(r"20\d{2}\s+11\s+0[2-8]", low)
            or re.search(r"(?<!\d)20\d{2}11(?:0[1-9]|[12]\d|3[01])(?!\d)", low)
            or _MM_YY_GENERAL_RE.search(txt) is not None
        ):
            return "general"
        return "unknown"

    for txt in candidates:
        etype = _classify_type(txt)
        if etype != "unknown":
            return year, etype
    if re.search(
        r"votedatabase_cvr_mirror/[a-z]{2}/20\d{2}__",
        stripped_key,
        re.IGNORECASE,
    ) and not re.search(r"primar", stripped_key, re.IGNORECASE):
        return year, "general"
    return year, "unknown"


def _extract_county_candidates_from_key(norm_key: str) -> list[tuple[str, str]]:
    """Return ``[(state_abbr, raw_county_candidate), ...]`` ordered highest-specificity first."""
    out: list[tuple[str, str]] = []
    outer_key, _ = _strip_archive_member(norm_key)
    leaf = outer_key.rsplit("/", 1)[-1]

    if _CLARK_NV_RE.search(outer_key):
        out.append(("NV", "Clark"))
    if _HAYS_TX_RE.search(outer_key):
        out.append(("TX", "Hays"))
    m_t12 = _TIER12_COUNTY_DIR_RE.search(outer_key)
    if m_t12 and m_t12.group(1).upper() in VALID_STATE_ABBRS:
        out.append((m_t12.group(1).upper(), m_t12.group(2)))
    m_rcv = _RCV_REPORT_COUNTY_RE.search(outer_key)
    if m_rcv and m_rcv.group(1).upper() in VALID_STATE_ABBRS:
        out.append((m_rcv.group(1).upper(), m_rcv.group(2)))
    m_w3 = _W3_PROTOCOLS_COUNTY_RE.search(outer_key)
    if m_w3:
        out.append(("", m_w3.group(1)))
    m_vdb_yr = _VDB_COUNTY_YEAR_PREFIX_RE.search(outer_key)
    if m_vdb_yr and m_vdb_yr.group(1).upper() in VALID_STATE_ABBRS:
        out.append((m_vdb_yr.group(1).upper(), m_vdb_yr.group(2)))
    m_vdb_p = _VDB_2022_PRIM_COUNTY_RE.search(outer_key)
    if m_vdb_p and m_vdb_p.group(1).upper() in VALID_STATE_ABBRS:
        out.append((m_vdb_p.group(1).upper(), m_vdb_p.group(2)))

    m_exp = _EXPLICIT_STATE_SUFFIX_COUNTY_RE.search(leaf)
    if m_exp:
        st_exp = m_exp.group(2).upper()
        if st_exp in VALID_STATE_ABBRS:
            tok = m_exp.group(1).strip(" _-.")
            if "__" in tok:
                tok = tok.rsplit("__", 1)[-1].strip(" _-.")
            out.append((st_exp, tok))

    for pat_single in (_CIVERA_PATH_RE, _VDB_PATH_RE, _VDB_YEAR_SINGLE_RE, _VDB_2022_PRIM_RE):
        m_s = pat_single.search(norm_key)
        if m_s:
            out.append((m_s.group(1).upper(), m_s.group(2)))
        if pat_single is _CIVERA_PATH_RE:
            m_nv26 = _NV_2026_CVRS_RE.search(norm_key)
            if m_nv26:
                out.append(("NV", m_nv26.group(1)))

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
    outer_key, _ = _strip_archive_member(cleaned_key)
    leaf = _UPLOAD_STAMP_RE.sub(" ", outer_key.rsplit("/", 1)[-1])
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
    max_election_year: int | None = None,
) -> SilverGeoResolution:
    """Resolve a Silver record to canonical geographic keys and election cycle offline."""
    eff_max_year = default_max_election_year() if max_election_year is None else max_election_year
    norm_key = _normalize_path_text(source_r2_key)
    base_key = strip_part_suffix(norm_key)
    jname = (jurisdiction_name or "").strip()
    elabel = (election_label or "").strip()
    explicit_st = (state_abbr or "").strip().upper()
    if explicit_st not in VALID_STATE_ABBRS:
        explicit_st = ""

    curated = CURATED_GEO_PATH_OVERRIDES.get(norm_key) or CURATED_GEO_PATH_OVERRIDES.get(base_key)
    if curated is not None:
        c_st, c_county, c_year, c_type = curated
        p_year, p_type = _parse_election_year_and_type(
            norm_key, elabel, max_election_year=eff_max_year
        )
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

    _, remap_dir = lookup_mirror_quarantine_or_remap(norm_key, overrides=overrides)
    remap_cycle = remap_dir.remap_cycle if remap_dir is not None else None
    yr, et = _parse_election_year_and_type(
        norm_key, elabel, remap_cycle=remap_cycle, max_election_year=eff_max_year
    )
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

    special_haystack = f"{jname} | {elabel} | {norm_key}"
    for pat, grain, gcode, s_st, s_fips, s_cd, s_label in _SPECIAL_JURISDICTIONS:
        if pat.search(special_haystack):
            if eff_st in VALID_STATE_ABBRS and s_st != eff_st:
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

    if elabel and eff_st:
        m_ga = _GA_LABEL_RE.match(elabel) or _LABEL_COUNTY_CYCLE_RE.match(elabel)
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

    if eff_st in VALID_STATE_ABBRS:
        method = (
            "statewide_explicit"
            if _is_explicit_statewide(norm_key, eff_st, jname, elabel, j_county_part)
            else "state_fallback"
        )
        return _state_fallback_resolution(eff_st, yr, et, method, edate)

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
