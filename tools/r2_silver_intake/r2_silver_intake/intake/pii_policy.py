"""Audited, fail-closed PII classification policy for Silver intake and false-positive rescue.

Distinguishes TRUE individual voter/person/donor/filer PII (which MUST remain fail-closed and
quarantined) from documented public-record, statutory-flag, election-office, and GIS-metadata
false positives caught by generic column-name regexes.

Design invariants:
1. License gate: ``PRIVATE_RESTRICTED_LICENSE`` is always surfaced via
   ``license_restricted=is_license_restricted(license_class)`` and blocked when
   ``enforce_license_gate=True``; when ``enforce_license_gate=False`` (pure-PII 2-ring
   evaluation), license alone does not block zero-PII tables while hard path and PII column
   checks remain strictly fail-closed.
2. Hard path block: individual voter, provisional, cure, registration-repair, absentee-voter,
   donor, and filer file paths are ALWAYS blocked regardless of column names.
3. Hard column block: real personal identifiers (SSN, DOB, birth year, driver's license, NCID,
   VUID, residential/home address, voter registration numbers, filer/treasurer personal names,
   and non-candidate first+last name pairs) are ALWAYS blocked.
4. Fail-closed default: ANY PII-like column not explicitly covered by the documented allowlist
   or technical-metadata drop list causes ``admissible=False``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re
from typing import Any

import pandas as pd

from r2_silver_intake.common import (
    _GLOBAL_PII_BLOCK_RE,
    _GRAIN_ALLOWED_PREF_COLS,
    _VOTER_AGG_PII_BLOCK_RE,
    _VOTER_ROSTER_ID_COOCCUR_RE,
    EntityGrain,
    _normalize_pii_column_name,
    assert_entity_grain_pii_clean,
)
from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path
from r2_silver_intake.intake.registry import detect_pii_columns

PRIVATE_RESTRICTED_LICENSE = "private_browser_or_terms_restricted"
_SSN_VALUE_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def is_license_restricted(license_class: str | None) -> bool:
    """Return True iff ``license_class`` matches ``PRIVATE_RESTRICTED_LICENSE``."""
    return str(license_class or "").strip().lower() == PRIVATE_RESTRICTED_LICENSE


_NON_ALNUM_RE = re.compile(r"[^a-z0-9_]+")
_MULTI_US_RE = re.compile(r"_+")

# Hard-blocked path/key substrings for individual voter, provisional, cure, repair, donor, or
# campaign filer records. Matched case-insensitively against normalized r2_key + source_group.
HARD_BLOCK_PATH_PATTERNS: tuple[str, ...] = (
    "provisional_",
    "nc_provisional",
    "registrationrepair",
    "registration_repair",
    "nc_registration_repair",
    "ny_socrata_contributions",
    "ny_socrata_disclosures",
    "ny_socrata_filers",
    "voter_file",
    "voter_list",
    "voter_roll",
    "voter_history",
    "vrdb",
    "absentee_voter",
    "absentee_list",
    "absentee_request",
    "ballot_request",
    "deceased_voter",
    "private_voter_panel",
    "5f_voter_roll",
    "campaign_contributions",
    "individual_contributions",
    "donor_list",
    "exit_checklist",
    "voter_participation",
    "poll_book",
    "pollbook",
    "cure_list",
    "signature_cure",
)

# Expanded PII candidate detector (strictly superset of companions.common PII regexes so
# identifiers like vuid, dl_num, voter_reg_num, phone_num, res_addr_street, modifiedby,
# hasemail, districtfullname, flng_ent_first_name, treasurer_first_name are ALWAYS examined).
_EXTRA_PII_CANDIDATE_RE = re.compile(
    r"(^|_)(ssn\d*|social_?sec(?:urity)?|dob|date_?of_?birth|birth_?date|birth_?year|birth_?yr|"
    r"year_?of_?birth|driver_?s?_?lic(?:ense)?|dl_?num(?:ber)?|ncid|vuid|"
    r"voter_?reg(?:_?(?:id|num|number|no|date|status))?|registrant_?id|"
    r"sos_?voter(?:_?id)?|state_?voter_?id|county_?voter_?id|voter_?id|"
    r"res_?addr(?:ess|_?street|_?line\d*)?|residential_?addr(?:ess)?|"
    r"home_?addr(?:ess)?|voter_?addr(?:ess)?|mail(?:ing)?_?addr(?:ess)?|street_?addr(?:ess)?|"
    r"flng_?ent_?(?:first|last|middle|full)_?name|filer_?(?:first|last|middle|full)_?name|"
    r"treasurer_?(?:first|last|middle|full)_?name|"
    r"donor_?(?:first|last|middle|full)?_?name|contributor_?(?:first|last|middle|full)?_?name|"
    r"first_?name|last_?name|middle_?name|full_?name|voter_?name|district_?full_?name|"
    r"phone_?num(?:ber)?|phone|telephone|mobile|cell|email(?:_?addr(?:ess)?)?|e_?mail|"
    r"has_?email|modified_?by|last_?edited_?by|created_?user|last_?edited_?user|"
    r"creator|editor|user_?ip|ip_?addr(?:ess)?|remote_?addr|client_?ip|"
    r"poc_?(?:email|name|phone|tel(?:ephone)?)|contact_?(?:email|name|phone))($|_)",
    re.IGNORECASE,
)

# Real personal identifiers that are NEVER rescued on any dataset regardless of context.
_HARD_REAL_PII_COL_RE = re.compile(
    r"(^|_)(ssn\d*|social_?sec(?:urity)?|dob|date_?of_?birth|birth_?date|birth_?year|birth_?yr|"
    r"year_?of_?birth|driver_?s?_?lic(?:ense)?|dl_?num(?:ber)?|ncid|vuid|"
    r"voter_?reg(?:_?(?:id|num|number|no))?|registrant_?id|"
    r"sos_?voter(?:_?id)?|state_?voter_?id|county_?voter_?id|"
    r"res_?addr(?:ess|_?street|_?line\d*)?|residential_?addr(?:ess)?|"
    r"home_?addr(?:ess)?|voter_?addr(?:ess)?|voter_?name|"
    r"flng_?ent_?(?:first|last|middle|full)_?name|filer_?(?:first|last|middle|full)_?name|"
    r"treasurer_?(?:first|last|middle|full)_?name|"
    r"donor_?(?:first|last|middle|full)?_?name|contributor_?(?:first|last|middle|full)?_?name)"
    r"($|_)",
    re.IGNORECASE,
)

# Technical IP / ArcGIS / GIS system audit columns safely stripped on ingest via drop_cols.
_DROP_IP_COL_RE = re.compile(
    r"^(user_?ip|ip_?addr(?:ess)?|remote_?addr|client_?ip)$",
    re.IGNORECASE,
)
_DROP_GIS_AUDIT_COL_RE = re.compile(
    r"^(created_?user(?:_.*)?|create_?user(?:_.*)?|"
    r"last_?edited_?user(?:_.*)?|last_?edit_?user(?:_.*)?|edit_?user(?:_.*)?|"
    r"creator(?:_.*)?|editor(?:_.*)?|"
    r"modified_?by(?:_.*)?|modifiedby(?:_.*)?|updated_?by(?:_.*)?|"
    r"last_?edited_?by(?:_.*)?|edited_?by(?:_.*)?|created_?by(?:_.*)?|"
    r"has_?email|hasemail)$",
    re.IGNORECASE,
)

# Statutory / election-law dataset path markers where voter_id / general_voterid are policy flags.
_LAW_DATASET_MARKERS: tuple[str, ...] = (
    "jloffredo",
    "jloffredo_laws",
    "law_in_force",
    "vrl_",
    "vrl_bill_database",
    "voting_rights_lab",
    "state_elect_law",
    "ncsl_bill",
    "audit_law",
    "election_law",
    "policy/sdi",
    "sdi_2.0",
)
_LAW_VOTERID_FLAG_RE = re.compile(
    r"^(?:(?:general|primary|absentee|mail|in_person|strict|non_strict|early|"
    r"photo|non_photo|any|new|has|req)_)*"
    r"voter_?id(?:_(?:law|req|required|flag|policy|any|photo|non_?photo|strict|"
    r"non_?strict|new|old|change|type|category|score|index|indicator|status|"
    r"general|primary|in_person|absentee|mail|early|rule|statute|bill|enacted|"
    r"repealed|20\d\d))*$",
    re.IGNORECASE,
)

# State-policy / statutory compact dataset markers (e.g., Correlates of State Policy) where
# ``driver_license_compact`` is a state-year interstate compact indicator (NEVER a personal DL).
_STATE_POLICY_COMPACT_MARKERS: tuple[str, ...] = (
    *_LAW_DATASET_MARKERS,
    "cspp",
    "correlates_state_policy",
)
_STATUTORY_DL_COMPACT_RE = re.compile(r"^driver_?s?_?license_?compact$", re.IGNORECASE)

# Aggregate precinct election result dataset markers (e.g., Dataverse dzkgsj full_2016/2020/2024)
# where exact column ``voter_reg`` alongside GEOID/PREC_ID1 and vote totals is registered voters.
_AGG_PRECINCT_VOTER_REG_MARKERS: tuple[str, ...] = (
    "dzkgsj",
    "acad_dataverse_hidden_election_colls",
)

# Geographic / GIS / polling-location path markers where DistrictFullName / full_name are places.
_GIS_OR_POLLING_MARKERS: tuple[str, ...] = (
    "gis",
    "precinct",
    "polling",
    "early_vc",
    "voting_loc",
    "votinglocations",
    "dropbox",
    "drop_box",
    "vote_center",
    "votecenter",
    "geojson",
    "esri",
    "boundary",
    "boundaries",
    "tiger",
    "vtd",
    "ward",
)
_GIS_FACILITY_NAME_RE = re.compile(
    r"^(district_?full_?name|districtfullname|full_?name|fullname|"
    r"precinct_?full_?name|facility_?full_?name|site_?full_?name|"
    r"polling_?place_?name|location_?name|site_?name|facility_?name)$",
    re.IGNORECASE,
)

# Public election-office / polling / directory / candidate / vendor path markers.
_PUBLIC_OFFICE_OR_DIR_MARKERS: tuple[str, ...] = (
    "urban_ccd_directory",
    "urban_ccd",
    "polling",
    "early_vc",
    "voting_loc",
    "votinglocations",
    "ar_sbec",
    "nd_vip",
    "vip_",
    "/vip/",
    "wy_candidates",
    "candidates",
    "vendor_checkbooks",
    "vendor_checkbook",
    "d2_finance/election_vendor_checkbooks",
    "election_office",
    "fvap",
    "dropbox",
    "drop_box",
    "wait_time",
    "verified_voting",
    "verified_voting_2026",
    "countyboardroster",
    "tx_ckan_",
    "api_schemas",
    "courtlistener",
    "eac_jsonapi",
    "eac_voting_system_test_lab",
    "vt_sos_vcgi",
    "clerk-office",
    "clerk_office",
    "municipal_wards",
    "clerk",
    "auditor",
    "board_of_elections",
    "irs_990",
    "directory",
)

# Explicit municipal/town clerk directory markers where clerk FirstName/LastName/Email are public
# officeholders (ONLY when zero voter_id / dob / ssn / res_addr columns exist).
_CLERK_OFFICE_DIR_MARKERS: tuple[str, ...] = (
    "vt_clerk-office",
    "vt_clerk_office",
    "clerk-office",
    "clerk_office",
    "countyboardroster",
)

# Public ballot candidate table markers (for first_name / last_name / campaign contact).
_PUBLIC_CANDIDATE_MARKERS: tuple[str, ...] = (
    "wy_candidates",
    "ne_2026g_candidates",
    "lde_candidates",
    "governance/lde",
    "ledb_candidatelevel",
    "ma_pd43",
    "candidates",
    "candidate_list",
    "filed_candidates",
    "ballot_access",
    "fec_",
)

# Aggregate EAC EAVS / NVRA statistical reports (only when zero real personal ID cols exist).
_PUBLIC_EAVS_NVRA_STATS_MARKERS: tuple[str, ...] = (
    "eavs-2012",
    "eavs_2012",
    "eavs-2016",
    "eavs_2016",
    "eavs_2024",
    "eavs-2024",
    "7-dmv-voter-registr",
    "7_dmv_voter_registr",
    "5-a-covr-agency",
    "5_a_covr_agency",
    "2024_gen_stats_report",
    "/nvra/",
    "eac/timeseries/",
    "eavs/timeseries/",
    "policy_survey/",
    "eavs_time_series",
    "policy_survey_time_series",
)

# Statutory EAC Policy Survey markers where onlineregdoc_ssn is a state-law boolean policy flag
# (NEVER an individual SSN; strictly blocked outside Policy Survey or alongside any real PII).
_POLICY_SURVEY_MARKERS: tuple[str, ...] = (
    "policy_survey/",
    "policy_survey_time_series",
)
_POLICY_SURVEY_SSN_FLAG_RE = re.compile(r"^onlineregdoc_ssn$", re.IGNORECASE)

# Census 2020 statistical name frequency prior tables (single name column only, never paired).
_CENSUS_NAME_PRIORS_MARKERS: tuple[str, ...] = (
    "names2020_firstnames",
    "names2020_lastnames",
    "census_2020_first_last_name_priors",
)

# Aggregate EAVS/NVRA question & renewal metric columns safe ONLY in aggregate stats reports.
_EAVS_NVRA_BENIGN_COL_RE = re.compile(
    r"^(?:email|telephone|phone|office_?email|office_?phone|"
    r"(?:question_removed_|formula_)?b\d+_?email(?:_[a-z0-9]+)?|"
    r".*_exchange_email|.*_agency_email|"
    r"(?:trans|retrn|count)_email_(?:tot|us|oc)|"
    r"retrn_undel_email|"
    r"(?:curenotif|adaremoteacc|eballotretmode|uocavatrans|uocavaret)_(?:email|phone)|"
    r"provisional_ballots_no_dl_number|"
    r".*_renewals_.*driver_?s?_?lic(?:ense)?.*)$",
    re.IGNORECASE,
)
_EAVS_NVRA_DL_AGG_RE = re.compile(
    r"^(?:provisional_ballots_no_dl_number|.*_renewals_.*driver_?s?_?lic(?:ense)?.*)$",
    re.IGNORECASE,
)
_MOBILE_HOME_COL_RE = re.compile(r"(^|_)mobile_homes?($|_)", re.IGNORECASE)
_STEM_CELL_COL_RE = re.compile(r"(^|_)stem_cell($|_)", re.IGNORECASE)
_BALLOT_CONTEST_HEADER_RE = re.compile(
    r"(?:\(vote\s+for\s*=\s*\d+\)|ballot\s+measure|initiative\s+statute)",
    re.IGNORECASE,
)
_AGG_METRIC_DISQUALIFY_RE = re.compile(
    r"(^|_)(first_?name|last_?name|middle_?name|full_?name|name|addr(?:ess)?|"
    r"ssn|dob|voter|owner|person|donor|filer|telephone|tel|email|e_?mail|"
    r"cell|contact|user|ip|number|num)($|_)",
    re.IGNORECASE,
)
_AGG_STAT_SUFFIX_PAT = (
    r"(?:_(?:acs|cen|moe|est|pct|rate|cnt|total|home|homes|unit|units|"
    r"19\d\d|20\d\d|\d{2}_\d{2}))*"
)
_AGG_METRIC_BENIGN_COL_RE = re.compile(
    rf"^(?:"
    rf"(?:e|m|ep|mp|epl|f|pct|est|tot|cnt|share|prop)_mobile{_AGG_STAT_SUFFIX_PAT}|"
    rf"(?:(?:pct|est|tot|cnt|share|prop|acs|cen|moe)_)?mobile_"
    rf"(?:acs|cen|moe|est|pct|rate|cnt|total|home|homes|unit|units){_AGG_STAT_SUFFIX_PAT}|"
    rf"(?:(?:acs|cen|moe|est|pct|tot|cnt)_)?phone_(?:response|return)(?:_rate)?"
    rf"{_AGG_STAT_SUFFIX_PAT}"
    rf")$",
    re.IGNORECASE,
)
_AGG_METRIC_STEM_RE = re.compile(
    r"(^|_)(?:phone_(?:response|return)(?:_rate)?|mobile)($|_)",
    re.IGNORECASE,
)
_NAME_TOKEN_RE = re.compile(
    r"(^|_)(first_?name|last_?name|middle_?name|full_?name)($|_)",
    re.IGNORECASE,
)
_CANDIDATE_REMAINDER_PII_RE = re.compile(
    r"(^|_)(addr(?:ess)?|street|mail(?:ing)?|signature|res(?:idential)?|home)($|_)",
    re.IGNORECASE,
)
_NON_GIS_ONLY_CONTACT_RE = re.compile(r"(?:e_?mail|campaign_)", re.IGNORECASE)

# Election-metadata full-name columns that never identify individual voters/filers.
_BENIGN_ELECTION_META_COLS: frozenset[str] = frozenset(
    {"contest_full_name", "office_full_name", "race_full_name"}
)

# Explicit public election office phone/contact columns safe on any non-blocked public dataset.
_EXPLICIT_PUBLIC_OFFICE_CONTACT_RE = re.compile(
    r"^(county_?auditor_?phone|clerk_?phone|cbec_?phone|ec_\d+_phone|"
    r"office_?phone|office_?email|office_?fax|auditor_?phone|registrar_?phone|"
    r"elections_?phone|board_?phone|facility_?phone|site_?phone|polling_?phone|"
    r"poll_?phone|clerk_?email|auditor_?email|elections_?email|"
    r"municipal_?elections_?email)$",
    re.IGNORECASE,
)

# Context-gated public office / polling / directory / candidate contact columns.
_CONTEXT_PUBLIC_CONTACT_RE = re.compile(
    r"^(poc_?email|pocemail|poc_?name|pocname|poc_?phone|pocphone|"
    r"phone(?:_?\d+)?|telephone(?:_?\d+)?|campaign_?telephone|campaign_?phone|"
    r"oem_?phone|poll_?phone|field_?phone|"
    r"campaign_?email|email(?:_?\d+)?|email_?address|e_?mail(?:_?\d+)?|"
    r"tc_?email|clerk_?email|deputy_?email|municipal_?email|town_?email|county_?email|"
    r"municipal_?elections_?email|author_?email|maintainer_?email|recap_?email|"
    r"scrapers_?scotus_?email|"
    r"contact|contact_?phone|contact_?email|contact_?name|"
    r"street_?address|mailing_?address|site_?address|location_?address|"
    r"facility_?address|office_?mail_?add\w*|office_?loc_?add\w*|office_?phone|office_?email)$",
    re.IGNORECASE,
)

_CANDIDATE_NAME_COL_RE = re.compile(
    r"^(?:candidate_|ballot_|incumbent_|official_|legislator_)?"
    r"(first_?name|last_?name|middle_?name|full_?name)$",
    re.IGNORECASE,
)

_EXPLICIT_CANDIDATE_PREFIX_RE = re.compile(
    r"^(candidate|ballot|incumbent|official|legislator|sponsor)_"
    r"(first_?name|last_?name|middle_?name|full_?name|name)$",
    re.IGNORECASE,
)
_BALLOT_CANDIDATE_NAME_RE = re.compile(
    r"(^|_)(candidate|ballot|office|contest|incumbent|write_?in)(_|$)",
    re.IGNORECASE,
)

# Exact audited dataset-key + column allowlists for verified non-PII public facility/office
# addresses, aggregate email-mode counts, and public GIS/election-office XML false positives.
# Never relaxes _HARD_REAL_PII_COL_RE or global regexes; disabled if any real PII column appears.
_EXACT_DATASET_BENIGN_COLS: dict[str, frozenset[str]] = {
    (
        "companions-cache/eavs_big_harvests/w1_and_w2a/external/companions/"
        "federal/fvap_evag/fvap_election_offices.parquet"
    ): frozenset({"office_street_address"}),
    (
        "companions-cache/eavs_big_harvests/w2_shocks_polls/external/companions/"
        "shocks_polls/polling_registry/polling_places_national_registry.parquet"
    ): frozenset({"facility_street_address"}),
    (
        "companions-cache/eavs_big_harvests/w2_shocks_polls/external/companions/"
        "shocks_polls/publici_polling/publici_polling_sites.parquet"
    ): frozenset({"facility_street_address"}),
    (
        "companions-cache/eavs_big_harvests/w3_pdf_extract/external/"
        "companions_local/pdf_extract/fl_ev_dropbox_locations.parquet"
    ): frozenset({"facility_street_address"}),
    (
        "companions-cache/eavs_big_harvests/w3_pdf_extract/external/"
        "companions_local/pdf_extract/md_dropbox_locations.parquet"
    ): frozenset({"facility_street_address"}),
    (
        "companions-cache/eavs_big_harvests/w5_expansion/5b_policy_surveys_dv/"
        "fvap_pevs_leo_jurisdiction_2014_2016.parquet"
    ): frozenset(
        {
            "transmitted_by_email",
            "undeliverable_by_email",
            "received_by_email",
            "late_by_email",
            "percent_rejected_by_email",
            "counted_by_email",
        }
    ),
    (
        "companions-cache/eavs_big_harvests/w5_expansion/5h_tier2_enrichment/"
        "usps_modernization_facilities_2026.parquet"
    ): frozenset({"facility_street_address"}),
    (
        "companions-cache/eavs_big_harvests/w5_expansion/5h_tier2_enrichment/"
        "usps_zip_delivery_consolidation_2026.parquet"
    ): frozenset({"facility_street_address"}),
    ("raw/fetched-tier-bc/tier4_serp_ga/gis/ga_forsyth_election_boundaries_l0.geojson"): frozenset(
        {"pocemail"}
    ),
}
_FVAP_EVAG_XML_PREFIX = "raw/tier-bc-harvests/w1_and_w2a/raw/companions/federal/fvap_evag/"
_FVAP_EVAG_OFFICE_XML_REL_RE = re.compile(r"^[a-z]{2}_election_offices\.xml(?:\.gz)?$")
_FVAP_EVAG_XML_BENIGN_COLS: frozenset[str] = frozenset(
    {
        "address_street_address",
        "election_office_address_street_address",
        "election_office_email_email_address",
        "election_office_email_is_primary_address",
        "election_office_phone_number_is_fax",
        "election_office_phone_number_number",
        "email_email_address",
        "email_is_primary_address",
        "phone_number_is_fax",
        "phone_number_number",
    }
)
# Verified 100% county-level aggregate (93 NE counties; zero voter IDs/names/addresses/DOBs/SSNs).
_EXACT_AGG_PROVISIONAL_KEYS: frozenset[str] = frozenset(
    {"raw/fetched-tier-bc/tier1_ne/ne_provisional_data.json"}
)
_NE_PROVISIONAL_EXPECTED_TYPE = "ProvisionalData:#NEResultsWebService"
_NE_PROVISIONAL_ALLOWED_COLS: frozenset[str] = frozenset(
    {
        "county_id",
        "county_name",
        "precincts_partial",
        "precincts_reporting",
        "total_precincts",
        "type",
        "calc_provisional_ballots",
        "calc_provisional_counted",
    }
)
_NE_PROVISIONAL_PROVENANCE_COLS: frozenset[str] = frozenset(
    {
        "source_r2_key",
        "source_sha256",
        "source_group",
        "source_trust",
        "source_member",
        "source_bundle_key",
        "source_sheet",
        "source_cols_json",
        "source_url",
    }
)


def _is_ne_provisional_schema_clean(columns: Sequence[str]) -> bool:
    """Return True iff non-empty ``columns`` stay strictly within verified NE county aggregates."""
    normed = [normalize_policy_col_name(c) for c in columns if str(c).strip()]
    if not normed:
        return False
    has_data_col = False
    for n in normed:
        if not n:
            return False
        if n in _NE_PROVISIONAL_ALLOWED_COLS:
            has_data_col = True
            continue
        if n in _NE_PROVISIONAL_PROVENANCE_COLS or n.startswith("source_"):
            continue
        return False
    return has_data_col


# Forbidden tabular CVR column names checked by scripts/provenance/audit_silver_outputs.py.
_FORBIDDEN_AUDIT_TABULAR_COLS: frozenset[str] = frozenset(
    {
        "cast_vote_record",
        "cvr_number",
        "cvrnumber",
        "cvr_id",
        "tabulator_num",
        "tabulatornum",
        "imprinted_id",
        "imprintedid",
        "unique_voting_identifier",
        "voting_session_identifier",
        "ballot_internal_uuid",
        "voter_id",
        "tabulator_cvr",
        "original_ballot_exception",
        "remaining_ballot_exception",
    }
)


def normalize_policy_col_name(raw: Any) -> str:
    """Normalize a column header to lowercase alphanumeric snake_case."""
    base = _normalize_pii_column_name(raw)
    cleaned = _NON_ALNUM_RE.sub("_", base)
    return _MULTI_US_RE.sub("_", cleaned).strip("_")


def _is_pii_candidate(raw_col: str, col_norm: str) -> bool:
    if not col_norm:
        return False
    return bool(
        detect_pii_columns([raw_col], entity_grain="voter_aggregate")
        or _GLOBAL_PII_BLOCK_RE.search(col_norm)
        or _VOTER_AGG_PII_BLOCK_RE.search(col_norm)
        or _EXTRA_PII_CANDIDATE_RE.search(col_norm)
    )


def _match_hard_block_paths(
    r2_key: str,
    source_group: str = "",
    allowlist_key: str | None = None,
) -> list[str]:
    parts = [normalize_r2_key_path(p) for p in (r2_key, source_group, allowlist_key) if p]
    hay = " ".join(parts).lower()
    return [pat for pat in HARD_BLOCK_PATH_PATTERNS if pat in hay]


def _is_cdc_wonder_provisional_path(path_low: str) -> bool:
    return "cdc_wonder" in path_low and (
        "cdc_wonder/" in path_low or "provisional_county" in path_low
    )


def _is_agg_provisional_exempt(
    matched_hard_blocks: Sequence[str],
    *,
    r2_key: str,
    allowlist_key: str | None,
    has_pii_candidates: bool,
    columns: Sequence[str] = (),
) -> bool:
    if list(matched_hard_blocks) != ["provisional_"] or has_pii_candidates:
        return False
    r2_low = normalize_r2_key_path(r2_key).lower()
    base_low = r2_low.rsplit("/", 1)[-1]
    al_low = normalize_r2_key_path(allowlist_key).lower() if allowlist_key is not None else None
    is_ne_exact = r2_low in _EXACT_AGG_PROVISIONAL_KEYS or al_low in _EXACT_AGG_PROVISIONAL_KEYS
    if is_ne_exact and not _is_ne_provisional_schema_clean(columns):
        return False
    if al_low is not None:
        al_base = al_low.rsplit("/", 1)[-1]
        if "provisional_" in al_low and not (
            "ri/provisional/" in al_low
            or "provisional_ballot_report" in al_low
            or al_low in _EXACT_AGG_PROVISIONAL_KEYS
            or _is_cdc_wonder_provisional_path(al_low)
            or (_is_cdc_wonder_provisional_path(r2_low) and "provisional_county" in al_low)
            or ("votedatabase_cvr_mirror/" in r2_low and "cvr_export" in al_base)
        ):
            return False
    return (
        "ri/provisional/" in r2_low
        or "provisional_ballot_report" in r2_low
        or r2_low in _EXACT_AGG_PROVISIONAL_KEYS
        or _is_cdc_wonder_provisional_path(r2_low)
        or ("votedatabase_cvr_mirror/" in r2_low and "cvr_export" in base_low)
    )


def is_path_hard_blocked(
    r2_key: str,
    source_group: str = "",
    *,
    allowlist_key: str | None = None,
    columns: Sequence[str] = (),
) -> str | None:
    """Return ``blocked_path:<patterns>`` if any hard-blocked PII path pattern matches, else None.

    Evaluates ``r2_key``, ``source_group``, and ``allowlist_key`` (when provided) against
    ``HARD_BLOCK_PATH_PATTERNS``, honoring the aggregate-provisional exemption only for
    explicit zero-PII aggregate provisional reports and CVR mirror exports.
    """
    matched = _match_hard_block_paths(r2_key, source_group, allowlist_key=allowlist_key)
    if not matched:
        return None
    has_pii = any(_is_pii_candidate(str(c), normalize_policy_col_name(c)) for c in columns)
    if _is_agg_provisional_exempt(
        matched,
        r2_key=r2_key,
        allowlist_key=allowlist_key,
        has_pii_candidates=has_pii,
        columns=columns,
    ):
        return None
    return f"blocked_path:{','.join(matched)}"


def _parse_json_str_list(raw: Any) -> list[str]:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if x is not None and str(x).strip()]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if x is not None and str(x).strip()]
        except json.JSONDecodeError:
            return []
    return []


def check_catalog_record_pii_gate(
    record: Mapping[str, Any],
    *,
    enforce_license_gate: bool = True,
) -> tuple[bool, str]:
    """Single-owner PII/license/hard-path gate for probed or cataloged raw object records."""
    rk = normalize_r2_key_path(str(record.get("r2_key") or ""))
    s_group = normalize_r2_key_path(str(record.get("source_group") or ""))
    lic = str(record.get("license_class") or "")
    q_reason = str(record.get("quarantine_reason") or "")

    if enforce_license_gate and is_license_restricted(lic):
        return False, PRIVATE_RESTRICTED_LICENSE

    if "pii_" in q_reason.lower():
        return False, q_reason

    cols = _parse_json_str_list(record.get("columns_json")) or _parse_json_str_list(
        record.get("columns")
    )
    pii_cols_meta = _parse_json_str_list(record.get("pii_columns_json"))
    eval_cols = list(dict.fromkeys([*cols, *pii_cols_meta]))

    path_block = is_path_hard_blocked(rk, s_group, columns=eval_cols)
    if path_block is not None:
        return False, path_block

    if eval_cols:
        policy = classify_pii_columns(
            eval_cols,
            r2_key=rk,
            license_class=lic,
            source_group=s_group,
            enforce_license_gate=enforce_license_gate,
        )
        if not policy["admissible"]:
            return False, str(policy.get("reason") or "blocked_pii_columns")
        # When eval_cols is present, classify_pii_columns is authoritative for any column
        # flagged in pii_columns_json or explicitly classified as benign/drop; only treat a
        # bare out-of-band has_pii_columns=True flag (with zero PII candidates in eval_cols)
        # as blocking.
        if bool(record.get("has_pii_columns")):
            explained = bool(pii_cols_meta or policy.get("benign_cols") or policy.get("drop_cols"))
            if not explained:
                return False, "has_pii_columns"
        return True, ""

    if bool(record.get("has_pii_columns")):
        return False, "has_pii_columns"

    return True, ""


def _has_any_marker(hay: str, markers: Sequence[str]) -> bool:
    return any(m in hay for m in markers)


def classify_pii_columns(
    columns: Sequence[str],
    *,
    r2_key: str,
    license_class: str = "",
    source_group: str = "",
    allowlist_key: str | None = None,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Classify dataset columns under a fail-closed audited PII policy.

    ``r2_key`` (and ``source_group``) are ALWAYS checked against hard path blocks and, when
    ``enforce_license_gate=True``, the restricted-license block. When ``allowlist_key`` is
    provided (e.g., a tar member path), context-scoped allowlists (candidate/directory/EAVS/
    GIS/law/name-prior markers) evaluate strictly against ``allowlist_key`` so a parent tarball
    name cannot leak exemptions onto unrelated members.

    Returns a dict with keys:
    ``{"admissible": bool, "license_restricted": bool, "real_pii_cols": list[str],
    "benign_cols": list[str], "drop_cols": list[str], "reason": str}``.
    """
    r2_key = normalize_r2_key_path(r2_key)
    source_group = normalize_r2_key_path(source_group)
    allowlist_key = None if allowlist_key is None else normalize_r2_key_path(allowlist_key)
    col_list = [str(c) for c in columns]
    norm_pairs = [(raw, normalize_policy_col_name(raw)) for raw in col_list]
    all_pii_candidates = [raw for raw, norm in norm_pairs if _is_pii_candidate(raw, norm)]
    license_restricted = is_license_restricted(license_class)

    # 1. License gate (enforced by default; bypassed only when enforce_license_gate=False
    #    so pure-PII 2-ring evaluation still runs all hard path & column checks fail-closed).
    if enforce_license_gate and license_restricted:
        return {
            "admissible": False,
            "license_restricted": True,
            "real_pii_cols": all_pii_candidates,
            "benign_cols": [],
            "drop_cols": [],
            "reason": f"blocked_license:{PRIVATE_RESTRICTED_LICENSE}",
        }

    # 2. Hard path/key block for individual voter/provisional/repair/donor/filer records.
    # Evaluate ALL matching patterns across r2_key, source_group, AND allowlist_key (never
    # short-circuit) so combined paths or archive members like voter_roll_2024.csv stay blocked.
    path_block = is_path_hard_blocked(
        r2_key,
        source_group,
        allowlist_key=allowlist_key,
        columns=col_list,
    )
    if path_block is not None:
        return {
            "admissible": False,
            "license_restricted": license_restricted,
            "real_pii_cols": all_pii_candidates,
            "benign_cols": [],
            "drop_cols": [],
            "reason": path_block,
        }

    eff_key = allowlist_key if allowlist_key is not None else r2_key
    hay = eff_key.lower() if allowlist_key is not None else f"{eff_key} {source_group}".lower()
    is_law_dataset = _has_any_marker(hay, _LAW_DATASET_MARKERS)
    is_state_policy_compact = _has_any_marker(hay, _STATE_POLICY_COMPACT_MARKERS)
    is_gis_or_polling = _has_any_marker(hay, _GIS_OR_POLLING_MARKERS) or eff_key.lower().endswith(
        (".geojson", ".geojson.gz", ".esri.json", ".esri.json.gz", ".gpkg", ".gpkg.gz")
    )
    is_public_office_or_dir = _has_any_marker(hay, _PUBLIC_OFFICE_OR_DIR_MARKERS)
    is_clerk_office_dir = _has_any_marker(hay, _CLERK_OFFICE_DIR_MARKERS)
    is_public_candidate = _has_any_marker(hay, _PUBLIC_CANDIDATE_MARKERS)
    is_eavs_nvra_stats = _has_any_marker(hay, _PUBLIC_EAVS_NVRA_STATS_MARKERS) or (
        "eavs" in hay and "timeseries" in hay
    )
    is_policy_survey = _has_any_marker(hay, _POLICY_SURVEY_MARKERS)
    is_census_name_priors = _has_any_marker(hay, _CENSUS_NAME_PRIORS_MARKERS)
    eff_key_low = eff_key.lower()
    exact_benign_cols = _EXACT_DATASET_BENIGN_COLS.get(eff_key_low, frozenset())
    is_fvap_evag_office_xml = eff_key_low.startswith(_FVAP_EVAG_XML_PREFIX) and bool(
        _FVAP_EVAG_OFFICE_XML_REL_RE.fullmatch(eff_key_low[len(_FVAP_EVAG_XML_PREFIX) :])
    )

    real_pii_cols: list[str] = []
    benign_cols: list[str] = []
    drop_cols: list[str] = []

    norm_set = {norm for _, norm in norm_pairs}
    has_precinct_geo_col = any(n == "geoid" or n.startswith("prec_id") for n in norm_set)
    has_vote_total_col = any("votes" in n or "vote_" in n or n.endswith("_vote") for n in norm_set)
    is_agg_precinct_voter_reg = (
        _has_any_marker(hay, _AGG_PRECINCT_VOTER_REG_MARKERS)
        and has_precinct_geo_col
        and has_vote_total_col
    )
    has_first_and_last = any(n in ("first_name", "firstname") for n in norm_set) and any(
        n in ("last_name", "lastname") for n in norm_set
    )
    has_hard_voter_pii = any(
        _HARD_REAL_PII_COL_RE.search(n)
        and not _EAVS_NVRA_DL_AGG_RE.match(n)
        and not (is_policy_survey and _POLICY_SURVEY_SSN_FLAG_RE.match(n))
        and not (is_state_policy_compact and _STATUTORY_DL_COMPACT_RE.match(n))
        and not (is_agg_precinct_voter_reg and n == "voter_reg")
        for n in norm_set
    ) or (not is_law_dataset and any(n == "voter_id" or n == "voterid" for n in norm_set))
    # Fail-closed guard for EAVS/NVRA aggregate stats & policy/precinct allowlists: disable
    # allowance if ANY real personal identifier column is present.
    has_disqualifying_real_pii = (
        any(
            _HARD_REAL_PII_COL_RE.search(n)
            and not _EAVS_NVRA_DL_AGG_RE.match(n)
            and not (is_policy_survey and _POLICY_SURVEY_SSN_FLAG_RE.match(n))
            and not (is_state_policy_compact and _STATUTORY_DL_COMPACT_RE.match(n))
            and not (is_agg_precinct_voter_reg and n == "voter_reg")
            for n in norm_set
        )
        or ("voter_id" in norm_set)
        or (not is_law_dataset and "voterid" in norm_set)
        or has_first_and_last
    )

    for raw, norm in norm_pairs:
        if not _is_pii_candidate(raw, norm):
            continue

        # 3a. Aggregate EAVS/NVRA DL renewal & provisional-count metrics (never personal IDs).
        if (
            is_eavs_nvra_stats
            and not has_disqualifying_real_pii
            and _EAVS_NVRA_DL_AGG_RE.match(norm)
        ):
            benign_cols.append(raw)
            continue

        # 3a-bis. Policy Survey statutory SSN-requirement flag (strictly gated to policy_survey).
        if (
            is_policy_survey
            and not has_disqualifying_real_pii
            and _POLICY_SURVEY_SSN_FLAG_RE.match(norm)
        ):
            benign_cols.append(raw)
            continue

        # 3a-ter. Interstate Driver License Compact statutory indicator on state/policy datasets.
        if (
            is_state_policy_compact
            and not has_disqualifying_real_pii
            and _STATUTORY_DL_COMPACT_RE.match(norm)
        ):
            benign_cols.append(raw)
            continue

        # 3a-quater. Aggregate precinct registered-voter total ``voter_reg`` (exact column only,
        # never ``voter_reg_num`` / ``voter_reg_id``, gated to aggregate precinct vote tables).
        if is_agg_precinct_voter_reg and not has_disqualifying_real_pii and norm == "voter_reg":
            benign_cols.append(raw)
            continue

        # 3. Hard personal identifier columns (NEVER rescued).
        if _HARD_REAL_PII_COL_RE.search(norm):
            real_pii_cols.append(raw)
            continue

        # 3b. Exact audited dataset-key + explicit column allowlists (disabled if any real PII
        # identifier column co-occurs, failing closed on planted voter rows). Evaluated before
        # generic context rules so exact allowlisted public-office keys (e.g. ga_forsyth l0)
        # are not rejected by broad GIS-only contact fallbacks.
        if not has_disqualifying_real_pii and norm in exact_benign_cols:
            benign_cols.append(raw)
            continue
        if (
            is_fvap_evag_office_xml
            and not has_disqualifying_real_pii
            and norm in _FVAP_EVAG_XML_BENIGN_COLS
        ):
            benign_cols.append(raw)
            continue

        # 4a. Technical IP metadata or ArcGIS/GIS system audit columns -> drop_cols.
        if _DROP_IP_COL_RE.match(norm) or _DROP_GIS_AUDIT_COL_RE.match(norm):
            drop_cols.append(raw)
            continue

        # 4a-bis. Benign property-tax "mobile_home(s)", Census/CDC aggregate survey/mobile-home
        # metrics, ballot-measure "stem cell" contest headers, and election metadata full-name cols.
        # Strip mobile_home(s) / stem_cell and verify no other PII token remains (blocks e.g.
        # mobile_home_owner_first_name, mobile_home_street_address, mobile_home_mobile).
        if _MOBILE_HOME_COL_RE.search(norm):
            remainder = _MULTI_US_RE.sub("_", _MOBILE_HOME_COL_RE.sub("_", norm)).strip("_")
            if not (remainder and _is_pii_candidate("", remainder)):
                benign_cols.append(raw)
                continue
        if _STEM_CELL_COL_RE.search(norm) or (
            _BALLOT_CONTEST_HEADER_RE.search(raw) and re.search(r"(^|_)cell($|_)", norm)
        ):
            stripped = _STEM_CELL_COL_RE.sub("_", norm)
            if _BALLOT_CONTEST_HEADER_RE.search(raw):
                stripped = re.sub(r"(^|_)cell($|_)", "_", stripped)
            remainder = _MULTI_US_RE.sub("_", stripped).strip("_")
            if not (remainder and _is_pii_candidate("", remainder)):
                benign_cols.append(raw)
                continue
        if (
            not has_disqualifying_real_pii
            and not _AGG_METRIC_DISQUALIFY_RE.search(norm)
            and _AGG_METRIC_BENIGN_COL_RE.match(norm)
        ):
            remainder = _MULTI_US_RE.sub("_", _AGG_METRIC_STEM_RE.sub("_", norm)).strip("_")
            if not (remainder and _is_pii_candidate("", remainder)):
                benign_cols.append(raw)
                continue
        if norm in _BENIGN_ELECTION_META_COLS:
            benign_cols.append(raw)
            continue

        # 4a-ter. Aggregate EAVS/NVRA question/agency/office-contact metrics (zero personal IDs).
        if (
            is_eavs_nvra_stats
            and not has_disqualifying_real_pii
            and _EAVS_NVRA_BENIGN_COL_RE.match(norm)
        ):
            benign_cols.append(raw)
            continue

        # 4a-quater. Census 2020 single-column name frequency priors (never paired first+last).
        if (
            is_census_name_priors
            and not has_first_and_last
            and not has_disqualifying_real_pii
            and norm in ("first_name", "firstname", "last_name", "lastname")
        ):
            benign_cols.append(raw)
            continue

        # 4b. Law / statute Voter ID boolean flag columns.
        if is_law_dataset and _LAW_VOTERID_FLAG_RE.match(norm):
            benign_cols.append(raw)
            continue

        # 4c. Geographic district / facility full names.
        if norm in ("district_full_name", "districtfullname") or (
            is_gis_or_polling and _GIS_FACILITY_NAME_RE.match(norm)
        ):
            benign_cols.append(raw)
            continue

        # 4d. Explicit public election office contact info.
        if _EXPLICIT_PUBLIC_OFFICE_CONTACT_RE.match(norm):
            benign_cols.append(raw)
            continue

        # 4e. Context-gated public office / polling / directory / candidate contact info.
        if (
            (is_public_office_or_dir or is_gis_or_polling)
            and not has_hard_voter_pii
            and _CONTEXT_PUBLIC_CONTACT_RE.match(norm)
        ):
            # Never allow email/campaign contact fields on GIS-only datasets unless it is also
            # an explicit public office/polling/directory dataset.
            if not is_public_office_or_dir and _NON_GIS_ONLY_CONTACT_RE.search(norm):
                real_pii_cols.append(raw)
                continue
            benign_cols.append(raw)
            continue

        # 4f. Public ballot candidate / official / explicit clerk-office directory name columns.
        if _EXPLICIT_CANDIDATE_PREFIX_RE.match(norm):
            benign_cols.append(raw)
            continue
        if (
            _BALLOT_CANDIDATE_NAME_RE.search(norm)
            and "voter" not in norm
            and not _GLOBAL_PII_BLOCK_RE.search(norm)
            and _NAME_TOKEN_RE.search(norm)
        ):
            remainder = _MULTI_US_RE.sub("_", _NAME_TOKEN_RE.sub("_", norm)).strip("_")
            if not (
                remainder
                and (
                    _is_pii_candidate("", remainder)
                    or _CANDIDATE_REMAINDER_PII_RE.search(remainder)
                )
            ):
                benign_cols.append(raw)
                continue
        if (
            is_public_candidate or (is_clerk_office_dir and not has_hard_voter_pii)
        ) and _CANDIDATE_NAME_COL_RE.match(norm):
            benign_cols.append(raw)
            continue

        # 5. Default fail-closed for any remaining PII hit (including unallowlisted first+last).
        real_pii_cols.append(raw)

    # Extra defense-in-depth: block non-candidate/non-clerk tables with first_name + last_name pair.
    if has_first_and_last and not (
        is_public_candidate or (is_clerk_office_dir and not has_hard_voter_pii)
    ):
        for raw, norm in norm_pairs:
            if norm in ("first_name", "firstname", "last_name", "lastname"):
                if raw not in real_pii_cols:
                    real_pii_cols.append(raw)
                if raw in benign_cols:
                    benign_cols.remove(raw)

    if real_pii_cols:
        return {
            "admissible": False,
            "license_restricted": license_restricted,
            "real_pii_cols": real_pii_cols,
            "benign_cols": benign_cols,
            "drop_cols": drop_cols,
            "reason": f"blocked_pii_columns:{','.join(real_pii_cols[:5])}",
        }

    if benign_cols or drop_cols:
        parts: list[str] = []
        if drop_cols:
            parts.append(f"drop={len(drop_cols)}")
        if benign_cols:
            parts.append(f"benign={len(benign_cols)}")
        return {
            "admissible": True,
            "license_restricted": license_restricted,
            "real_pii_cols": [],
            "benign_cols": benign_cols,
            "drop_cols": drop_cols,
            "reason": f"rescued_audited_false_positive:{';'.join(parts)}",
        }

    return {
        "admissible": True,
        "license_restricted": license_restricted,
        "real_pii_cols": [],
        "benign_cols": [],
        "drop_cols": [],
        "reason": "no_pii_columns_detected",
    }


def _safe_silver_alias(col_norm: str, idx: int) -> str:
    """Rename an audited benign column header so it satisfies Silver's strict Parquet audit gate."""
    out = col_norm
    replacements: tuple[tuple[str, str], ...] = (
        (r"^voter_?reg$", "registered_voters_total"),
        (r"voter_?id(?=$|_)", "voter_ident_policy"),
        (r"(^|_)ssn(\d*)(?=$|_)", r"\1ident_policy\2"),
        (r"full_?name\b", "label_name"),
        (r"first_?name\b", "given_name"),
        (r"last_?name\b", "surname"),
        (r"middle_?name\b", "middle_label"),
        (r"\bpoc(\d*)_?e?mail\b", r"point_of_info\1_mailbox"),
        (r"\bpoc(\d*)_?name\b", r"point_of_info\1_label"),
        (r"\bpoc(\d*)_?(?:phone|tel(?:ephone)?)\b", r"point_of_info\1_tel"),
        (r"\bpoc(\d*)_?", r"point_of_info\1_"),
        (r"\bcontact(\d*)_?", r"public_desk\1_"),
        (r"e_?mail(\d*)", r"mailbox\1"),
        (r"telephone(\d*)", r"office_tel\1"),
        (r"phone(\d*)", r"office_tel\1"),
        (r"mobile", "office_line"),
        (r"cell", "office_line"),
        (r"driver_?s?_?lic(?:ense)?", "motor_agency_card"),
        (r"dl_?num(?:ber)?", "ident_doc_metric"),
        (r"street_?addr(?:ess)?", "site_location_line"),
        (r"mail(?:ing)?_?addr(?:ess)?", "public_post_box"),
        (r"staff_?name", "office_role_label"),
        (r"clerk_?name", "clerk_office_label"),
    )
    for pat, repl in replacements:
        out = re.sub(pat, repl, out, flags=re.IGNORECASE)
    out = _MULTI_US_RE.sub("_", _NON_ALNUM_RE.sub("_", out)).strip("_")
    if (
        not out
        or _GLOBAL_PII_BLOCK_RE.search(out)
        or _VOTER_AGG_PII_BLOCK_RE.search(out)
        or out in _FORBIDDEN_AUDIT_TABULAR_COLS
    ):
        out = f"public_benign_field_{idx}"
    return out


def sanitize_dataframe_for_silver(
    df: pd.DataFrame,
    policy: Mapping[str, Any],
    *,
    entity_grain: EntityGrain = "voter_aggregate",
    context: str = "silver_table",
) -> tuple[pd.DataFrame, dict[str, str]]:
    """Apply an approved PII policy to ``df``: strip ``drop_cols`` and safely alias benign hits.

    Returns ``(clean_df, rename_map)`` and runs ``assert_entity_grain_pii_clean`` fail-closed
    before returning.
    """
    if not policy.get("admissible"):
        raise ValueError(
            f"Refusing to sanitize inadmissible DataFrame ({context}): {policy.get('reason')}"
        )

    drop_raw = {str(c) for c in (policy.get("drop_cols") or ())}
    drop_norm = {normalize_policy_col_name(c) for c in drop_raw}
    benign_raw = {str(c) for c in (policy.get("benign_cols") or ())}
    benign_norm = {normalize_policy_col_name(c) for c in benign_raw}

    keep_cols = [
        col
        for col in df.columns
        if str(col) not in drop_raw and normalize_policy_col_name(col) not in drop_norm
    ]
    out = df.loc[:, keep_cols].copy()

    rename_map: dict[str, str] = {}
    used_names: set[str] = set()
    new_columns: list[str] = []

    for idx, col in enumerate(out.columns):
        col_str = str(col)
        col_norm = normalize_policy_col_name(col_str)
        needs_alias = (
            bool(_GLOBAL_PII_BLOCK_RE.search(col_norm))
            or bool(_VOTER_AGG_PII_BLOCK_RE.search(col_norm))
            or col_norm in _FORBIDDEN_AUDIT_TABULAR_COLS
        )
        if needs_alias and (col_str in benign_raw or col_norm in benign_norm):
            cand = _safe_silver_alias(col_norm, idx)
            final = cand
            suffix = 2
            while final in used_names:
                final = f"{cand}_{suffix}"
                suffix += 1
            used_names.add(final)
            new_columns.append(final)
            rename_map[col_str] = final
        else:
            final = col_str
            if final in used_names:
                suffix = 2
                while f"{col_str}_{suffix}" in used_names:
                    suffix += 1
                final = f"{col_str}_{suffix}"
            used_names.add(final)
            new_columns.append(final)

    out.columns = new_columns
    assert_entity_grain_pii_clean(out, entity_grain=entity_grain, context=context)
    return out, rename_map


def has_individual_pii(
    columns: Sequence[str],
    sample_rows: Sequence[Mapping[str, Any]] | None = None,
    *,
    r2_key: str = "",
    source_group: str = "",
    entity_grain: EntityGrain = "voter_aggregate",
    license_class: str = "",
    enforce_license_gate: bool = False,
    allowlist_key: str | None = None,
) -> dict[str, Any]:
    """Unified single-owner check for individual voter/person PII across columns and sample rows."""
    r2_key = normalize_r2_key_path(r2_key)
    source_group = normalize_r2_key_path(source_group)
    allowlist_key = None if allowlist_key is None else normalize_r2_key_path(allowlist_key)
    col_list = [str(c) for c in columns]
    norm_pairs = [(raw, normalize_policy_col_name(raw)) for raw in col_list]
    allowed_for_grain = _GRAIN_ALLOWED_PREF_COLS.get(entity_grain, frozenset())
    license_restricted = is_license_restricted(license_class)

    ssn_columns: list[str] = []
    if sample_rows:
        seen_ssn: set[str] = set()
        for row in sample_rows:
            for k, val in row.items():
                if val is not None and _SSN_VALUE_RE.search(str(val)):
                    ks = str(k)
                    if ks not in seen_ssn:
                        seen_ssn.add(ks)
                        ssn_columns.append(ks)

    filtered_cols = (
        col_list
        if entity_grain == "voter_aggregate"
        else [
            raw
            for raw, norm in norm_pairs
            if _GLOBAL_PII_BLOCK_RE.search(norm) or norm not in allowed_for_grain
        ]
    )
    policy = classify_pii_columns(
        filtered_cols,
        r2_key=r2_key,
        license_class=license_class,
        source_group=source_group,
        allowlist_key=allowlist_key,
        enforce_license_gate=enforce_license_gate,
    )
    pii_cols: list[str] = list(policy.get("real_pii_cols") or [])
    for col_d in policy.get("drop_cols") or ():
        if col_d not in pii_cols:
            pii_cols.append(col_d)

    # Exempt benign public-office/candidate/EAVS columns only outside public_facility grain;
    # public_facility tables allow only _GRAIN_ALLOWED_PREF_COLS unless sanitized.
    benign_set = (
        set(policy.get("benign_cols") or ())
        if (policy["admissible"] and entity_grain != "public_facility")
        else set()
    )

    # Co-occurring voter roster ID + bare name/full_name fails closed across ALL entity grains
    # (excluding explicitly allowlisted statutory voter_id policy flags).
    has_roster_id = any(
        _VOTER_ROSTER_ID_COOCCUR_RE.search(n)
        for raw, n in norm_pairs
        if n and raw not in benign_set
    )
    if has_roster_id:
        for raw, norm in norm_pairs:
            if norm in ("name", "full_name") and raw not in pii_cols:
                pii_cols.append(raw)

    for raw, norm in norm_pairs:
        if raw in pii_cols or raw in benign_set:
            continue
        if entity_grain != "voter_aggregate" and norm in allowed_for_grain:
            continue
        if _GLOBAL_PII_BLOCK_RE.search(norm) or _VOTER_AGG_PII_BLOCK_RE.search(norm):
            pii_cols.append(raw)

    has_col_pii = (not policy["admissible"]) or bool(pii_cols)
    has_pii = bool(has_col_pii or ssn_columns)
    reasons: list[str] = []
    if not policy["admissible"]:
        reasons.append(str(policy.get("reason") or "inadmissible"))
    elif pii_cols:
        reasons.append(f"pii_columns:{','.join(pii_cols[:5])}")
    if ssn_columns:
        reasons.append(f"ssn_values:{','.join(ssn_columns[:5])}")
    return {
        "has_pii": has_pii,
        "has_col_pii": has_col_pii,
        "has_ssn_values": bool(ssn_columns),
        "license_restricted": license_restricted,
        "pii_columns": pii_cols,
        "ssn_columns": ssn_columns,
        "reason": ";".join(reasons) or "clean",
    }


def evaluate_ring_routing(
    columns: Sequence[str],
    sample_rows: Sequence[Mapping[str, Any]] | None = None,
    *,
    r2_key: str = "",
    source_group: str = "",
    license_class: str = "",
    entity_grain: EntityGrain = "voter_aggregate",
    enforce_license_gate: bool = False,
    allowlist_key: str | None = None,
) -> dict[str, Any]:
    """Canonical 2-ring router: ``ring0_public`` iff zero PII, else ``ring_p_private``."""
    pii_res = has_individual_pii(
        columns,
        sample_rows=sample_rows,
        r2_key=r2_key,
        source_group=source_group,
        entity_grain=entity_grain,
        license_class=license_class,
        enforce_license_gate=enforce_license_gate,
        allowlist_key=allowlist_key,
    )
    has_pii = bool(pii_res["has_pii"])
    return {
        "ring": "ring0_public" if not has_pii else "ring_p_private",
        "admissible_public": not has_pii,
        "license_restricted": bool(pii_res["license_restricted"]),
        "has_pii": has_pii,
        "reason": str(pii_res["reason"]),
        "pii_columns": list(pii_res["pii_columns"]),
        "ssn_columns": list(pii_res["ssn_columns"]),
    }


__all__ = [
    "HARD_BLOCK_PATH_PATTERNS",
    "PRIVATE_RESTRICTED_LICENSE",
    "check_catalog_record_pii_gate",
    "classify_pii_columns",
    "evaluate_ring_routing",
    "has_individual_pii",
    "is_license_restricted",
    "is_path_hard_blocked",
    "normalize_policy_col_name",
    "sanitize_dataframe_for_silver",
]
