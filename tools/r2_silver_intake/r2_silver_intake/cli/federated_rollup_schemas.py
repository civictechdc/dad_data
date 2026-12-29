"""Schemas, constants, forbidden-dataset/PII guards, and statutory FJC court mappings.

Dependency tier 1: stdlib + PyArrow only (zero DuckDB/network/R2 side effects).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
import re

import pyarrow as pa

DEFAULT_SPICYGOV_CURRENT_URL = "https://data.spicygov.ai/ddk-catalogs/spicy-regs/current.json"
DEFAULT_SPICYGOV_BASE_URL = "https://data.spicygov.ai"
DEFAULT_USER_AGENT = "civictechdc/dad_data (+https://vote.civictechdc.org)"
DEFAULT_OUTPUT_DIR = Path.home() / ".cache" / "dad-data-wave3b"

DUCKDB_MEMORY_LIMIT = "1536MB"
DUCKDB_MAX_TEMP_SIZE = "8GB"
MAX_MIRROR_PARQUET_BYTES = 5_000_000
MIRROR_KEY_RE = re.compile(r"\Araw/dad_data_mirrors/([0-9a-f]{64})/[A-Za-z0-9][A-Za-z0-9._-]*\Z")

FEC_MIRROR_NAME = "federated_fec_election_summary"
IRS_MIRROR_NAME = "federated_irs_election_finance"
FJC_MIRROR_NAME = "federated_fjc_judges"
VALID_MIRROR_TARGETS: frozenset[str] = frozenset(
    {FEC_MIRROR_NAME, IRS_MIRROR_NAME, FJC_MIRROR_NAME}
)

FEC_MIRROR_FILENAME = f"{FEC_MIRROR_NAME}.parquet"
IRS_MIRROR_FILENAME = f"{IRS_MIRROR_NAME}.parquet"
FJC_MIRROR_FILENAME = f"{FJC_MIRROR_NAME}.parquet"

# Strictly forbidden from being resolved, opened, or copied into CC BY 4.0 Gold mirrors:
# - irs990-officers (1.83 GiB raw person/officer rows) & irs527-directors (personal PII)
# - fec-inaugural-donations (raw donor PII) & fec-election-workbook-rows (raw sheets)
# - scdb-cases & scdb-justice-votes (CC BY-NC 3.0 US noncommercial; federated-only!)
FORBIDDEN_UPSTREAM_DATASETS: frozenset[str] = frozenset(
    {
        "irs990-officers",
        "irs527-directors",
        "fec-inaugural-donations",
        "fec-election-workbook-rows",
        "scdb-cases",
        "scdb-justice-votes",
    }
)

FORBIDDEN_PII_SUBSTRINGS: tuple[str, ...] = (
    "street",
    "address",
    "email",
    "custodian",
    "contact_person",
    "phone",
)

# Aligned with read.py:PRIVATE token boundaries for short PII identifiers.
FORBIDDEN_PII_TOKEN_RE = re.compile(r"(^|[^a-z])(dob|ssn|phone)([^a-z]|$)", re.IGNORECASE)

FORBIDDEN_PII_EXACT: frozenset[str] = frozenset(
    {
        "in_care_of_name",
        "treasurer_name",
        "contributor_first_name",
        "contributor_last_name",
        "contributor_name",
        "payee_first_name",
        "payee_last_name",
        "payee_name",
        "recipient_name",
        "donor_name",
        "officer_name",
        "director_name",
        "candidate_name",
        "completing_first_name",
        "completing_last_name",
        "person_name",
        "native_entry_json",
        "first_name",
        "last_name",
        "raw_fields_json",
        "raw_appointment_json",
        "raw_service_json",
    }
)

# Anchored to sources/election_grants_990.json (4 named election-grant foundations).
ANCHOR_ELECTION_FUNDER_EINS: tuple[tuple[str, str], ...] = (
    ("472158694", "Center for Tech and Civic Life"),
    ("383926408", "Democracy Fund"),
    ("813815137", "Center for Election Innovation and Research"),
    ("200765743", "Verified Voting Foundation"),
)

# Curated NTEE prefixes: W24 (Citizen Participation), R22 (Minority/Voting Civil Rights).
CURATED_CIVIC_NTEE_PREFIXES: tuple[str, ...] = ("W24", "R22")

FJC_START_YEAR = 1988
FJC_END_YEAR = 2026
PUBLIC_DOMAIN_LICENSE = "Public domain, as a U.S. government work"

# Statutory U.S. state/territory names and 28 U.S.C. § 41 judicial circuit assignments.
_STATE_ROWS: tuple[tuple[str, str, str], ...] = (
    ("Alabama", "AL", "11"),
    ("Alaska", "AK", "9"),
    ("Arizona", "AZ", "9"),
    ("Arkansas", "AR", "8"),
    ("California", "CA", "9"),
    ("Colorado", "CO", "10"),
    ("Connecticut", "CT", "2"),
    ("Delaware", "DE", "3"),
    ("District of Columbia", "DC", "DC"),
    ("Florida", "FL", "11"),
    ("Georgia", "GA", "11"),
    ("Guam", "GU", "9"),
    ("Hawaii", "HI", "9"),
    ("Idaho", "ID", "9"),
    ("Illinois", "IL", "7"),
    ("Indiana", "IN", "7"),
    ("Iowa", "IA", "8"),
    ("Kansas", "KS", "10"),
    ("Kentucky", "KY", "6"),
    ("Louisiana", "LA", "5"),
    ("Maine", "ME", "1"),
    ("Maryland", "MD", "4"),
    ("Massachusetts", "MA", "1"),
    ("Michigan", "MI", "6"),
    ("Minnesota", "MN", "8"),
    ("Mississippi", "MS", "5"),
    ("Missouri", "MO", "8"),
    ("Montana", "MT", "9"),
    ("Nebraska", "NE", "8"),
    ("Nevada", "NV", "9"),
    ("New Hampshire", "NH", "1"),
    ("New Jersey", "NJ", "3"),
    ("New Mexico", "NM", "10"),
    ("New York", "NY", "2"),
    ("North Carolina", "NC", "4"),
    ("North Dakota", "ND", "8"),
    ("Northern Mariana Islands", "MP", "9"),
    ("Ohio", "OH", "6"),
    ("Oklahoma", "OK", "10"),
    ("Oregon", "OR", "9"),
    ("Pennsylvania", "PA", "3"),
    ("Puerto Rico", "PR", "1"),
    ("Rhode Island", "RI", "1"),
    ("South Carolina", "SC", "4"),
    ("South Dakota", "SD", "8"),
    ("Tennessee", "TN", "6"),
    ("Texas", "TX", "5"),
    ("Utah", "UT", "10"),
    ("Vermont", "VT", "2"),
    ("Virgin Islands", "VI", "3"),
    ("Virginia", "VA", "4"),
    ("Washington", "WA", "9"),
    ("West Virginia", "WV", "4"),
    ("Wisconsin", "WI", "7"),
    ("Wyoming", "WY", "10"),
)
US_STATE_NAME_TO_ABBR: Mapping[str, str] = {name: abbr for name, abbr, _ in _STATE_ROWS}
STATUTORY_STATE_TO_CIRCUIT: Mapping[str, str] = {abbr: circ for _, abbr, circ in _STATE_ROWS}

APPELLATE_CIRCUIT_WORDS: Mapping[str, str] = {
    "First Circuit": "1",
    "Second Circuit": "2",
    "Third Circuit": "3",
    "Fourth Circuit": "4",
    "Fifth Circuit": "5",
    "Sixth Circuit": "6",
    "Seventh Circuit": "7",
    "Eighth Circuit": "8",
    "Ninth Circuit": "9",
    "Tenth Circuit": "10",
    "Eleventh Circuit": "11",
    "District of Columbia Circuit": "DC",
    "Federal Circuit": "FED",
}

FEC_SUMMARY_PK: tuple[str, ...] = ("source_cycle", "State_Abbr", "office", "district")
IRS_FINANCE_PK: tuple[str, ...] = ("ein", "tax_year", "record_stream")
FJC_JUDGES_PK: tuple[str, ...] = ("Year", "federal_circuit", "State_Abbr", "court_level")

FEC_REQUIRED_DATASETS: tuple[str, ...] = (
    "fec-election-results",
    "fec-independent-expenditures",
    "fec-electioneering-communications",
    "fec-committees",
    "fec-financial-profiles",
    "fec-outside-spending-profiles",
    "fec-legal-matters",
    "fec-audit-findings",
)
IRS_REQUIRED_DATASETS: tuple[str, ...] = (
    "irs-eo-bmf",
    "irs990-filings",
    "irs990-grants",
    "irs527-form8871",
    "irs527-form8872",
    "irs527-contributions",
    "irs527-expenditures",
)
FJC_REQUIRED_DATASETS: tuple[str, ...] = (
    "fjc-judges",
    "fjc-appointments",
    "fjc-courts",
    "fjc-service-terms",
)

FEC_SUMMARY_SCHEMA = pa.schema(
    [
        ("source_cycle", pa.int64()),
        ("State_Abbr", pa.string()),
        ("office", pa.string()),
        ("district", pa.string()),
        ("general_votes_total", pa.int64()),
        ("general_full_term_votes", pa.int64()),
        ("general_candidate_count", pa.int64()),
        ("ie_support_usd", pa.float64()),
        ("ie_oppose_usd", pa.float64()),
        ("ie_filing_count", pa.int64()),
        ("ie_distinct_spender_count", pa.int64()),
        ("ie_has_extreme_outlier_filing", pa.bool_()),
        ("ec_allocated_disbursements_usd", pa.float64()),
        ("ec_reported_disbursements_usd", pa.float64()),
        ("ec_filing_count", pa.int64()),
        ("outside_spending_profile_support_usd", pa.float64()),
        ("outside_spending_profile_oppose_usd", pa.float64()),
        ("candidate_profile_receipts_usd", pa.float64()),
        ("candidate_profile_disbursements_usd", pa.float64()),
        ("state_active_committee_count", pa.int64()),
        ("state_committee_receipts_usd", pa.float64()),
        ("state_committee_disbursements_usd", pa.float64()),
        ("state_fec_legal_matter_count", pa.int64()),
        ("state_fec_audit_finding_count", pa.int64()),
        ("state_fec_fine_amount_usd", pa.float64()),
    ]
)

IRS_FINANCE_SCHEMA = pa.schema(
    [
        ("ein", pa.string()),
        ("tax_year", pa.int64()),
        ("record_stream", pa.string()),
        ("org_name", pa.string()),
        ("State_Abbr", pa.string()),
        ("seed_tier", pa.string()),
        ("subsection_code", pa.string()),
        ("ntee_code", pa.string()),
        ("bmf_revenue_usd", pa.float64()),
        ("bmf_asset_usd", pa.float64()),
        ("form990_return_type", pa.string()),
        ("form990_submission_year", pa.int64()),
        ("form990_revenue_usd", pa.float64()),
        ("form990_expenses_usd", pa.float64()),
        ("form990_grants_paid_usd", pa.float64()),
        ("form990_schedule_i_grant_count", pa.int64()),
        ("form990_schedule_i_cash_usd", pa.float64()),
        ("form990_schedule_i_noncash_usd", pa.float64()),
        ("form8871_filing_count", pa.int64()),
        ("form8872_filing_count", pa.int64()),
        ("form8872_sched_a_reported_usd", pa.float64()),
        ("form8872_sched_b_reported_usd", pa.float64()),
        ("irs527_contrib_count", pa.int64()),
        ("irs527_contrib_usd", pa.float64()),
        ("irs527_expend_count", pa.int64()),
        ("irs527_expend_usd", pa.float64()),
    ]
)

FJC_JUDGES_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("federal_circuit", pa.string()),
        ("State_Abbr", pa.string()),
        ("court_level", pa.string()),
        ("is_federal_election_year", pa.bool_()),
        ("as_of_election_day", pa.string()),
        ("active_judge_count", pa.int64()),
        ("senior_judge_count", pa.int64()),
        ("total_serving_judge_count", pa.int64()),
        ("active_dem_appointed_count", pa.int64()),
        ("active_rep_appointed_count", pa.int64()),
        ("active_other_party_appointed_count", pa.int64()),
        ("active_dem_appointed_share", pa.float64()),
        ("active_rep_appointed_share", pa.float64()),
        ("serving_dem_appointed_share", pa.float64()),
        ("serving_rep_appointed_share", pa.float64()),
        ("senior_status_transitions_in_year", pa.int64()),
        ("vacancy_events_in_year", pa.int64()),
        ("new_commissions_in_year", pa.int64()),
        ("data_license", pa.string()),
    ]
)


class FederatedRollupError(ValueError):
    """Fail-closed domain, privacy, size, or catalog-resolution error."""


@dataclass(frozen=True)
class MirrorArtifact:
    """Verified local Gold mirror Parquet receipt."""

    table_name: str
    filename: str
    path: Path
    sha256: str
    md5: str
    size_bytes: int
    row_count: int
    mirror_key: str
    inputs_read: tuple[str, ...]


def find_forbidden_pii_columns(column_names: Sequence[str]) -> list[str]:
    """Return any column names violating the zero-PII output contract."""
    bad: list[str] = []
    for name in column_names:
        low = name.strip().lower()
        if (
            low in FORBIDDEN_PII_EXACT
            or any(sub in low for sub in FORBIDDEN_PII_SUBSTRINGS)
            or FORBIDDEN_PII_TOKEN_RE.search(low)
        ):
            bad.append(name)
    return sorted(set(bad))


def assert_zero_pii_columns(column_names: Sequence[str], *, table_name: str) -> None:
    """Fail closed if any output column matches forbidden PII names or substrings."""
    bad = find_forbidden_pii_columns(column_names)
    if bad:
        raise FederatedRollupError(
            f"Refusing to emit {table_name}: forbidden PII column(s) detected: {bad}"
        )


def map_fjc_court(court_type_raw: str, court_name_raw: str) -> tuple[str, str, str] | None:
    """Map an FJC court record to ``(court_level, federal_circuit, State_Abbr)`` or ``None``."""
    ctype = (court_type_raw or "").strip()
    cname = (court_name_raw or "").strip()
    if ctype == "Supreme Court":
        return ("scotus", "SCOTUS", "US")
    if ctype == "U.S. Court of Appeals":
        for phrase, circuit in APPELLATE_CIRCUIT_WORDS.items():
            if phrase in cname:
                return ("federal_appellate", circuit, "US")
        return None
    if ctype == "U.S. District Court":
        if "District of Columbia" in cname:
            return ("federal_district", "DC", "DC")
        for state_name in sorted(US_STATE_NAME_TO_ABBR, key=len, reverse=True):
            if f"of {state_name}" in cname:
                abbr = US_STATE_NAME_TO_ABBR[state_name]
                return ("federal_district", STATUTORY_STATE_TO_CIRCUIT[abbr], abbr)
        return None
    return None
