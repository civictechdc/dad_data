"""Schemas, constants, regexes, rank tables, and canary patterns for Silver-to-Gold rollups.

Dependency tier 1: imports only ``CVR_FORENSICS_PK`` from ``silver_gold_rollup_guards``.
"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

import pyarrow as pa

from r2_silver_intake.cli.silver_gold_rollup_guards import CVR_FORENSICS_PK

DEFAULT_BENCHMARK_CATALOG_URL = "https://dad.spicygov.ai/ddk-catalogs/eavs-clc/current.json"
DEFAULT_BENCHMARK_BASE_URL = "https://dad.spicygov.ai"
DEFAULT_BENCHMARK_USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"

BENCHMARK_TABLE_NAMES: tuple[str, ...] = (
    "mart-4-polling-access-voter-exp",
    "mart-1-turnout-residual-votes",
    "medsl-countypres-clean",
)

MIN_CATALOG_RELEASE_ORDINAL = 3
MAX_FULL_PARQUET_BYTES = 5_000_000
MAX_CANARY_PARQUET_BYTES = 2_000_000

MIRROR_KEY_RE = re.compile(r"\Araw/dad_data_mirrors/([0-9a-f]{64})/[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_ENR_DATE_RE = re.compile(r"\A(?:\d{4}-\d{2}-\d{2}|unknown)\Z")
_OVERLAPPING_FULL_SCOPES: frozenset[str] = frozenset({"recount", "ballot_review", "batch_report"})

CVR_FORENSICS_FILENAME = "silver_cvr_county_forensics_rollup.parquet"
CVR_BALLOT_METHOD_FILENAME = "silver_cvr_ballot_method_rollup.parquet"
ENR_BALLOT_MODE_FILENAME = "silver_enr_ballot_mode_rollup.parquet"
COVERAGE_FILENAME = "silver_coverage_rollup.parquet"

ENR_ALL_PRECINCTS_REPORTED_COL = "all_precincts_reported"
COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL = "enr_all_precincts_reported"
# Read-only legacy aliases for previously published historical Tier-C mirror Parquets (dwg-s565).
LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL = "is_certified_complete"
LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL = "enr_is_certified_complete"


def read_reporting_flag(
    row: Mapping[str, Any],
    primary_col: str,
    legacy_col: str,
) -> bool:
    """Read a precinct-reporting flag with fail-closed fallback for historical Parquets."""
    has_primary = primary_col in row
    has_legacy = legacy_col in row
    if has_primary and has_legacy:
        primary_val = row[primary_col] is True
        legacy_val = row[legacy_col] is True
        if primary_val != legacy_val:
            raise ValueError(
                f"Conflicting {primary_col}={primary_val} and legacy {legacy_col}={legacy_val}"
            )
        return primary_val
    if has_primary:
        return row[primary_col] is True
    if has_legacy:
        return row[legacy_col] is True
    raise KeyError(f"Row missing {primary_col!r} (and legacy fallback {legacy_col!r})")


CVR_FORENSICS_TABLE = "silver_cvr_county_forensics_rollup"
CVR_BALLOT_METHOD_TABLE = "silver_cvr_ballot_method_rollup"
ENR_BALLOT_MODE_TABLE = "silver_enr_ballot_mode_rollup"
COVERAGE_TABLE = "silver_coverage_rollup"

CVR_BALLOT_METHOD_PK: tuple[str, ...] = (
    "Year",
    "State_Abbr",
    "geo_code",
    "election_type",
    "trust_lane",
    "voting_method_group",
)
ENR_BALLOT_MODE_PK: tuple[str, ...] = (
    "Year",
    "State_Abbr",
    "geo_code",
    "election_date",
    "election_type",
    "contest_category",
    "vote_type_canonical",
    "source_trust",
)
COVERAGE_PK: tuple[str, ...] = (
    "Year",
    "State_Abbr",
    "geo_code",
    "election_type",
)

CVR_FORENSICS_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("election_type", pa.string()),
        ("trust_lane", pa.string()),
        ("county_fips_2022", pa.string()),
        ("geo_grain", pa.string()),
        ("canonical_geo_label", pa.string()),
        ("election_label", pa.string()),
        ("source_trust", pa.string()),
        ("reconciled_vs_official", pa.bool_()),
        ("canonical_source_group", pa.string()),
        ("residual_reporting_mode", pa.string()),
        ("cvr_contest_scope", pa.string()),
        ("partial_cvr_coverage", pa.bool_()),
        ("partial_reason", pa.string()),
        ("top_contest_name", pa.string()),
        ("top_contest_ballots_evaluated", pa.float64()),
        ("top_contest_residual_votes", pa.float64()),
        ("top_contest_residual_vote_rate", pa.float64()),
        ("all_contests_ballot_evaluations", pa.float64()),
        ("all_contests_undervotes", pa.float64()),
        ("all_contests_overvotes", pa.float64()),
        ("all_contests_residual_votes", pa.float64()),
        ("all_contests_residual_vote_rate", pa.float64()),
        ("writein_votes", pa.float64()),
        ("n_contests", pa.int64()),
        ("official_benchmark_votes", pa.float64()),
        ("benchmark_eavs_turnout_tot", pa.float64()),
        ("reconciliation_grade", pa.string()),
        ("cvr_vs_official_ratio", pa.float64()),
        ("source_r2_key_count", pa.int64()),
    ]
)

CVR_BALLOT_METHOD_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("election_type", pa.string()),
        ("trust_lane", pa.string()),
        ("voting_method_group", pa.string()),
        ("county_fips_2022", pa.string()),
        ("ballots_cast", pa.int64()),
        ("county_total_ballots", pa.int64()),
        ("ballot_share", pa.float64()),
        ("is_suppressed", pa.bool_()),
        ("suppression_reason", pa.string()),
    ]
)

ENR_BALLOT_MODE_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("election_date", pa.string()),
        ("election_type", pa.string()),
        ("contest_category", pa.string()),
        ("vote_type_canonical", pa.string()),
        ("source_trust", pa.string()),
        ("county_fips_2022", pa.string()),
        ("geo_grain", pa.string()),
        ("canonical_geo_label", pa.string()),
        ("total_votes", pa.int64()),
        ("n_contests", pa.int64()),
        ("precincts_participating", pa.int64()),
        ("precincts_reported", pa.int64()),
        (ENR_ALL_PRECINCTS_REPORTED_COL, pa.bool_()),
        ("source_r2_key_count", pa.int64()),
        ("n_contests_all_methods", pa.int64()),
        ("top_contest_votes", pa.int64()),
    ]
)

COVERAGE_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("election_type", pa.string()),
        ("county_fips_2022", pa.string()),
        ("geo_grain", pa.string()),
        ("canonical_geo_label", pa.string()),
        ("has_official_cvr", pa.bool_()),
        ("has_mirror_cvr", pa.bool_()),
        ("cvr_residual_reporting_mode", pa.string()),
        ("cvr_reconciliation_grade", pa.string()),
        ("has_enr", pa.bool_()),
        (COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL, pa.bool_()),
        ("enr_has_ballot_modes", pa.bool_()),
        ("official_pdf_doc_count", pa.int64()),
        ("official_audit_pdf_count", pa.int64()),
        ("official_canvass_pdf_count", pa.int64()),
    ]
)

TABLE_SPECS: tuple[tuple[str, str, pa.Schema, tuple[str, ...]], ...] = (
    (CVR_FORENSICS_TABLE, CVR_FORENSICS_FILENAME, CVR_FORENSICS_SCHEMA, CVR_FORENSICS_PK),
    (
        CVR_BALLOT_METHOD_TABLE,
        CVR_BALLOT_METHOD_FILENAME,
        CVR_BALLOT_METHOD_SCHEMA,
        CVR_BALLOT_METHOD_PK,
    ),
    (ENR_BALLOT_MODE_TABLE, ENR_BALLOT_MODE_FILENAME, ENR_BALLOT_MODE_SCHEMA, ENR_BALLOT_MODE_PK),
    (COVERAGE_TABLE, COVERAGE_FILENAME, COVERAGE_SCHEMA, COVERAGE_PK),
)

_TRUST_TO_LANE: dict[str, str] = {
    "official_or_primary": "official",
    "civic_or_academic_reference": "civic_reference",
    "unverified_third_party_mirror": "third_party_mirror",
}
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
_RECON_RANK: dict[str, int] = {
    "reconciled_strict_1pct": 5,
    "reconciled_within_5pct": 4,
    "unbenchmarked": 3,
    "partial_cvr": 2,
    "undercount_partial_masked": 1,
    "overcount_quarantined": 0,
}

# Construct literal scan tokens dynamically so this file never triggers self-leak scans.
_EXTRA_LEAK_TOKENS: tuple[str, ...] = (
    "/" + "Users" + "/",
    "/" + "home" + "/",
    "." + "gemini",
    "anti" + "gravity",
)

_EXPLICIT_VOTE_FOR_1_RE = re.compile(
    r"\(\s*vote\s+for[\s=]+1\s*\)|\bvote\s+for[\s=]+1\b",
    re.IGNORECASE,
)
_MULTI_SEAT_CONTEST_RE = re.compile(
    r"(?:vote\s+for[\s=]+(?:[2-9]|\d{2,})|choose[\s=]+(?:[2-9]|\d{2,})|"
    r"pick[\s=]+(?:[2-9]|\d{2,})|select[\s=]+(?:[2-9]|\d{2,})|"
    r"up\s+to[\s=]+(?:[2-9]|\d{2,})|multi[- ]?seat|"
    r"\(vote\s+for[\s=]+(?:[2-9]|\d{2,})\)|"
    r"\bdelegates?\s+to\s+(?:county|state)\s+convention\b|"
    r"\bcounty\s+central\s+committee\b|"
    r"\bmembers\s+of\s+(?:the\s+)?county\s+board\b|"
    r"\beducational\s+service\s+center\b|\bcounty\s+esc\b|\bgoverning\s+board\s+of\s+esc\b)",
    re.IGNORECASE,
)
_METADATA_CONTEST_NAMES_SQL = (
    "('blankballot', 'machineserial', 'reportinggroup', 'candidate', "
    "'contest', 'party', 'ballotstyle', 'ballot style', 'precinct', "
    "'counting', 'district', 'write-in type', 'tabulator', 'batch')"
)
_NUMERIC_VERSION_CONTEST_RE_SQL = r"^\d+(?:\.\d+)*$"
_NYC_CHOICE_NON1_RE_SQL = r"(?i)\b(?:choice|rank)\s+(?:[2-9]|[1-9]\d+)(?:\s+of\s+\d+|\b)"

_ISO_DATE_PREFIX_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_MDY_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_EXCLUDED_SURVEY_MARKERS: tuple[str, ...] = (
    "democracy_fund_voter_study_group",
    "democracy_fund",
    "nationscape",
)
_YEAR_IN_JSON_RE = re.compile(r"(20[0-3]\d)")

# Bounded 12-target canary patterns covering MI, CO, NV, GA, NYC, TN Shelby, NJ Mercer,
# Allegheny PA, Dallas TX, AK, OR, and Orange NY.
CANARY_CVR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "mi",
        re.compile(
            r"(?:votedatabase_cvr_mirror_mi\.parquet|tier22c_cvr_il_mi_pa_tn_mi\.parquet|"
            r"mi_allegan_2022p|oakland[-_]|pre2024__wayne__cvr_export)",
            re.IGNORECASE,
        ),
    ),
    (
        "co",
        re.compile(
            r"(?:votedatabase_cvr_mirror_co\.parquet|tier29c_mirrors_cloud_cvr\.parquet|"
            r"official_county_cvr\.parquet)",
            re.IGNORECASE,
        ),
    ),
    (
        "nv",
        re.compile(
            r"(?:nv_2026_cvrs_(?:general|primary)\.parquet|tier2_nv\.parquet|"
            r"nv_clark_24g_cvr|2024__washoe__cvr_export)",
            re.IGNORECASE,
        ),
    ),
    (
        "ga",
        re.compile(
            r"(?:chunk_cvr_ga_cvr_forensics_2024_11_05_general|"
            r"chunk_cvr_ga_cvr_forensics_2026_05_19_primary|"
            r"arch_cvr_tier4_serp_ga_ga_fulton_2024_cvr)",
            re.IGNORECASE,
        ),
    ),
    (
        "nyc",
        re.compile(
            r"(?:arch_cvr_nyc_2025_primary_off|rcv_report_ny_nyc_202[135]_|"
            r"cvr_nyc_nyc_rcv_cvr_exha)",
            re.IGNORECASE,
        ),
    ),
    (
        "tn_shelby",
        re.compile(r"(?:tier22c_cvr_il_mi_pa_tn_tn\.parquet|shelby)", re.IGNORECASE),
    ),
    ("nj_mercer", re.compile(r"votedatabase_cvr_mirror_nj\.parquet", re.IGNORECASE)),
    ("allegheny_pa", re.compile(r"tier22c_cvr_il_mi_pa_tn_pa\.parquet", re.IGNORECASE)),
    (
        "dallas_tx",
        re.compile(
            r"(?:cvr_tier7_hcr_gov_cvr_tx_dallas_2024_|chunk_cvr_tx_dallas_)",
            re.IGNORECASE,
        ),
    ),
    ("ak", re.compile(r"(?:cvr_ak_|tier3_ak)", re.IGNORECASE)),
    (
        "or",
        re.compile(r"(?:votedatabase_cvr_mirror_or\.parquet|w5_expansion\.parquet)", re.IGNORECASE),
    ),
    ("orange_ny", re.compile(r"orange.*ny|ny.*orange", re.IGNORECASE)),
)


class RollupGateError(RuntimeError):
    """Raised when one or more fail-closed Silver-to-Gold gates fail."""

    def __init__(self, message: str, gates_report: Mapping[str, Any]) -> None:
        super().__init__(message)
        self.gates_report = dict(gates_report)
