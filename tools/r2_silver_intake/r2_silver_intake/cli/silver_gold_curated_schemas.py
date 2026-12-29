"""Schemas, curated allowlists, normalization helpers, and gates for 7 curated Gold rollups.

Dependency tier: stdlib + PyArrow + ``pii_policy`` + ``gold_bridge``; zero DuckDB or R2 network I/O.
"""

from __future__ import annotations

from collections import defaultdict
import math
from pathlib import Path
import re
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks, sha256_and_md5_file
from r2_silver_intake.cli.silver_gold_rollup_guards import DEFAULT_MIN_CELL_K
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    _EXTRA_LEAK_TOKENS,
    MAX_FULL_PARQUET_BYTES,
    MIRROR_KEY_RE,
)
from r2_silver_intake.intake.gold_bridge_geo_tables import VALID_STATE_ABBRS
from r2_silver_intake.intake.pii_policy import classify_pii_columns
from r2_silver_intake.io_utils import iter_table_rows

# Curated read-only R2 source selectors (zero overlap with existing live catalog tables;
# shadowdocketdata is intentionally excluded because supreme_court_election_orders ships it).
CES_STATE_YEAR_R2_KEY = (
    "companions-cache/eavs_big_harvests/w0_promoted_surveys/ces_spae_parquet/"
    "external/companions_local/benchmarks/ces_stream/ces_state_year.parquet"
)
GA_RLA_AUDIT_R2_KEY = (
    "companions-cache/eavs_big_harvests/w3_direct_sw/external/companions_local/"
    "state_admin/ga/ga_rla_audit_comparisons.parquet"
)
FL_EVID_SQLITE_R2_KEY = "silver/v1/tabular/chunk_fl_evid_checkins_agg.parquet"
FL_EVID_5MIN_R2_KEY = (
    "companions-cache/eavs_big_harvests/w7_zero_reinvention/w7d_wait_tenex/"
    "fl_2012_2016_evid_5min_checkins.parquet"
)
TX_2024_VTD_R2_KEY = (
    "silver/v1/tabular/arch_tab_tier10_crm_tx_2024_general_vtds_election_d_cab14a2f.parquet"
)

CURATED_OPENELECTIONS_GLOBS: tuple[str, ...] = (
    "openelections_dec24_delta_tx_2026__*.parquet",
    "openelections_dec24_delta_ca_2026__*.parquet",
    "openelections_dec24_delta_ut_2026__*.parquet",
    "openelections_2025_2026_delta__a841e878b890.parquet",
    "tier21d_open_mirrors_openelections_d__b371e3801b7c.parquet",
    "tier17_github_tally_ncs3_openelex_ky__79856c64ee06.parquet",
    "tier17_github_tally_ncs3_jcervas_202__b031b44897b2.parquet",
    "tier21d_open_mirrors_jcervas_2026_de__4cf160482e01.parquet",
)

CURATED_EXCEL_GLOBS: tuple[str, ...] = (
    "tier1_co__b05a59ce430e.parquet",
    "tier26a_cloud_unicorns__*.parquet",
    "tier12_chrome_beta_wi__e3ab147d0a6d.parquet",
    "tier12_chrome_beta_wi__0f4f89e1d448.parquet",
    "w3_nvra_terr__7592d97dae99.parquet",
    "tier4_serp_id__*.parquet",
    "tier29e_final_pickups__1187d335ff48.parquet",
)

CURATED_TOPIC_FILENAMES: dict[str, str] = {
    "silver_ces_state_year": "silver_ces_state_year.parquet",
    "silver_ga_rla_audit_summary": "silver_ga_rla_audit_summary.parquet",
    "silver_fl_evid_hourly_checkins": "silver_fl_evid_hourly_checkins.parquet",
    "silver_geojson_precinct_coverage": "silver_geojson_precinct_coverage.parquet",
    "silver_openelections_county_summary": "silver_openelections_county_summary.parquet",
    "silver_tx_2024_vtd_county_summary": "silver_tx_2024_vtd_county_summary.parquet",
    "silver_state_precinct_turnout_excel": "silver_state_precinct_turnout_excel.parquet",
}

CES_STATE_YEAR_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("county_fips_coverage_share", pa.float64()),
        ("unweighted_n", pa.int64()),
        ("weighted_n", pa.float64()),
        ("effective_n", pa.float64()),
        ("vv_turnout_valid_n", pa.int64()),
        ("vv_turnout_rate", pa.float64()),
        ("vv_turnout_matched_rate", pa.float64()),
        ("vv_file_match_share", pa.float64()),
        ("vv_reg_active_share", pa.float64()),
        ("self_turnout_valid_n", pa.int64()),
        ("self_turnout_rate", pa.float64()),
        ("mode_valid_n", pa.int64()),
        ("mode_in_person_ed_share", pa.float64()),
        ("mode_early_in_person_share", pa.float64()),
        ("mode_mail_absentee_share", pa.float64()),
        ("pid3_dem_share", pa.float64()),
        ("pid3_rep_share", pa.float64()),
        ("pid3_ind_share", pa.float64()),
        ("race_white_share", pa.float64()),
        ("race_black_share", pa.float64()),
        ("race_hispanic_share", pa.float64()),
        ("race_asian_share", pa.float64()),
        ("race_other_share", pa.float64()),
        ("gender_female_share", pa.float64()),
        ("educ_ba_plus_share", pa.float64()),
        ("mean_age", pa.float64()),
    ]
)

CES_SHARE_RATE_COLUMNS: tuple[str, ...] = tuple(
    f.name for f in CES_STATE_YEAR_SCHEMA if f.name.endswith(("_share", "_rate"))
)

GA_RLA_AUDIT_SUMMARY_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("county_fips_2022", pa.string()),
        ("report_scope", pa.string()),
        ("contest_name", pa.string()),
        ("n_batches", pa.int64()),
        ("sum_original", pa.int64()),
        ("sum_audit", pa.int64()),
        ("abs_diff", pa.int64()),
        ("net_diff", pa.int64()),
        ("ballots_cast_original", pa.int64()),
        ("ballots_cast_audit", pa.int64()),
    ]
)

FL_EVID_HOURLY_CHECKINS_SCHEMA = pa.schema(
    [
        ("election_year", pa.int64()),
        ("state_abbr", pa.string()),
        ("county_fips_2022", pa.string()),
        ("county_code", pa.string()),
        ("county_name", pa.string()),
        ("voting_date", pa.string()),
        ("bucket_hour_local", pa.int64()),
        ("n_polling_locations", pa.int64()),
        ("n_5min_buckets", pa.int64()),
        ("total_checkins", pa.int64()),
        ("after_7pm_checkins", pa.int64()),
        ("k_suppressed", pa.bool_()),
        ("suppression_kind", pa.string()),
        ("demographic_suppressed", pa.bool_()),
        ("white_checkins_k11", pa.int64()),
        ("black_checkins_k11", pa.int64()),
        ("hispanic_checkins_k11", pa.int64()),
        ("asian_other_unknown_checkins_k11", pa.int64()),
        ("sqlite_county_year_total", pa.int64()),
    ]
)

GEOJSON_PRECINCT_COVERAGE_SCHEMA = pa.schema(
    [
        ("state_abbr", pa.string()),
        ("cohort", pa.string()),
        ("source_r2_key", pa.string()),
        ("geometry_type", pa.string()),
        ("feature_count", pa.int64()),
        ("valid_coords_count", pa.int64()),
        ("invalid_coords_count", pa.int64()),
        ("min_lon", pa.float64()),
        ("min_lat", pa.float64()),
        ("max_lon", pa.float64()),
        ("max_lat", pa.float64()),
        ("centroid_lon_mean", pa.float64()),
        ("centroid_lat_mean", pa.float64()),
    ]
)

OPENELECTIONS_COUNTY_SUMMARY_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("county_name", pa.string()),
        ("office_canonical", pa.string()),
        ("party_canonical", pa.string()),
        ("source_trust", pa.string()),
        ("general_votes", pa.int64()),
        ("primary_votes", pa.int64()),
        ("special_votes", pa.int64()),
        ("total_votes", pa.int64()),
        ("n_elections", pa.int64()),
        ("n_source_members", pa.int64()),
        ("source_r2_key_count", pa.int64()),
    ]
)

TX_2024_VTD_COUNTY_SUMMARY_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("county_fips_2022", pa.string()),
        ("office_canonical", pa.string()),
        ("party_canonical", pa.string()),
        ("geo_vtd_votes", pa.int64()),
        ("non_geo_early_mail_votes", pa.int64()),
        ("total_votes", pa.int64()),
        ("n_geo_vtds", pa.int64()),
        ("n_non_geo_vtds", pa.int64()),
        ("n_candidates", pa.int64()),
    ]
)

STATE_PRECINCT_TURNOUT_EXCEL_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("election_type", pa.string()),
        ("State_Abbr", pa.string()),
        ("county_name", pa.string()),
        ("county_fips_2022", pa.string()),
        ("n_precincts_or_wards", pa.int64()),
        ("registered_voters", pa.int64()),
        ("ballots_cast", pa.int64()),
        ("turnout_rate", pa.float64()),
        ("source_r2_key_count", pa.int64()),
        ("deduplicated_duplicate_files", pa.int64()),
    ]
)

CURATED_TOPIC_SPECS: dict[str, tuple[str, pa.Schema, tuple[str, ...]]] = {
    "silver_ces_state_year": (
        CURATED_TOPIC_FILENAMES["silver_ces_state_year"],
        CES_STATE_YEAR_SCHEMA,
        ("Year", "State_Abbr"),
    ),
    "silver_ga_rla_audit_summary": (
        CURATED_TOPIC_FILENAMES["silver_ga_rla_audit_summary"],
        GA_RLA_AUDIT_SUMMARY_SCHEMA,
        ("Year", "State_Abbr", "geo_code", "report_scope", "contest_name"),
    ),
    "silver_fl_evid_hourly_checkins": (
        CURATED_TOPIC_FILENAMES["silver_fl_evid_hourly_checkins"],
        FL_EVID_HOURLY_CHECKINS_SCHEMA,
        ("election_year", "state_abbr", "county_fips_2022", "voting_date", "bucket_hour_local"),
    ),
    "silver_geojson_precinct_coverage": (
        CURATED_TOPIC_FILENAMES["silver_geojson_precinct_coverage"],
        GEOJSON_PRECINCT_COVERAGE_SCHEMA,
        ("state_abbr", "cohort", "source_r2_key", "geometry_type"),
    ),
    "silver_openelections_county_summary": (
        CURATED_TOPIC_FILENAMES["silver_openelections_county_summary"],
        OPENELECTIONS_COUNTY_SUMMARY_SCHEMA,
        (
            "Year",
            "State_Abbr",
            "county_name",
            "office_canonical",
            "party_canonical",
            "source_trust",
        ),
    ),
    "silver_tx_2024_vtd_county_summary": (
        CURATED_TOPIC_FILENAMES["silver_tx_2024_vtd_county_summary"],
        TX_2024_VTD_COUNTY_SUMMARY_SCHEMA,
        ("Year", "State_Abbr", "county_fips_2022", "office_canonical", "party_canonical"),
    ),
    "silver_state_precinct_turnout_excel": (
        CURATED_TOPIC_FILENAMES["silver_state_precinct_turnout_excel"],
        STATE_PRECINCT_TURNOUT_EXCEL_SCHEMA,
        ("Year", "election_type", "State_Abbr", "county_name"),
    ),
}

_NON_CONTEST_OFFICE_RE = re.compile(
    r"^(?:registered\s+voters?|ballots?\s+cast|voter\s+turnout|total\s+ballots|"
    r"precincts?\s+reporting|turnout)\b",
    re.IGNORECASE,
)
_SUBTOTAL_LABEL_RE = re.compile(
    r"(?:^\s*(?:countywide|electionwide|statewide|grand\s+total|county\s+totals?:?|"
    r"office\s+totals?:?|precinct\s+totals?:?|total|totals|end\s+of\s+worksheet)\s*$|"
    r"\b(?:county|office|state|grand)\s+totals?:?\s*$)",
    re.IGNORECASE,
)
_NON_GEO_VTD_RE = re.compile(
    r"(?:^0{3,6}$|^9{3,6}$|\b(?:ev|early|abs|absentee|mail|prov|provisional|"
    r"unassigned|limited|federal|overseas|uocava|countywide|total)\b)",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")
_NUMERIC_INT_STR_RE = re.compile(r"^-?\d+$")
_NUMERIC_FLOAT_INT_RE = re.compile(r"^-?(\d+)\.0+$")


def coerce_precinct_id(raw: Any) -> str:
    """Coerce float-formatted Excel precinct codes (e.g., ``4215601243.0``) to exact string IDs."""
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return ""
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return ""
        if raw == math.trunc(raw):
            return str(int(raw))
        return f"{raw:g}"
    text = str(raw).strip()
    if not text or text.lower() in {"nan", "none", "null", "na", "n/a"}:
        return ""
    m = _NUMERIC_FLOAT_INT_RE.fullmatch(text)
    if m:
        return m.group(1)
    return text


def is_subtotal_label(label: Any) -> bool:
    """Return True when a county/precinct/ward label is a workbook subtotal or footer line."""
    text = str(label or "").strip()
    if not text:
        return True
    if text.startswith("*"):
        return True
    return bool(_SUBTOTAL_LABEL_RE.search(text))


def is_non_contest_office(office: Any) -> bool:
    """Return True for metadata/turnout rows like ``Registered Voters`` or ``Ballots Cast``."""
    text = _WHITESPACE_RE.sub(" ", str(office or "").strip())
    if not text:
        return True
    return bool(_NON_CONTEST_OFFICE_RE.search(text))


def parse_clean_votes(raw: Any) -> int | None:
    """Parse UTF-8 vote count strings; return None for blank/NA/anomaly, raise on negatives."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError(f"Negative vote count rejected: {raw}")
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return None
        if raw < 0:
            raise ValueError(f"Negative vote count rejected: {raw}")
        if raw != math.trunc(raw):
            return None
        return int(raw)
    text = str(raw).strip().replace(",", "")
    if not text or text.lower() in {"na", "n/a", "null", "none", "-", "--", ".", "ethncity_desc"}:
        return None
    m_int = _NUMERIC_INT_STR_RE.fullmatch(text)
    if m_int:
        val = int(text)
        if val < 0:
            raise ValueError(f"Negative vote count rejected: {val}")
        return val
    m_fl = _NUMERIC_FLOAT_INT_RE.fullmatch(text)
    if m_fl:
        val = int(m_fl.group(1))
        if text.startswith("-"):
            raise ValueError(f"Negative vote count rejected: -{val}")
        return val
    return None


def is_non_geo_vtd_bucket(vtd: Any, vtdkeyvalue: Any = None) -> bool:
    """Classify non-geographic / early / mail / unassigned VTD buckets."""
    vtd_s = str(vtd or "").strip()
    vk_s = "" if vtdkeyvalue is None else str(vtdkeyvalue).strip()
    if not vtd_s:
        return True
    if _NON_GEO_VTD_RE.search(vtd_s):
        return True
    if vtdkeyvalue is not None and not vk_s:
        return True
    return False


def normalize_office_canonical(raw_office: Any) -> str:
    """Map heterogeneous state/county contest titles into clean canonical office buckets."""
    raw = _WHITESPACE_RE.sub(" ", str(raw_office or "").strip())
    low = raw.lower()
    if not low or low in {"0", "ethncity_desc"}:
        return "UNKNOWN"
    if "president" in low and "vice" not in low.split("president")[0]:
        if not any(tok in low for tok in ("board", "council", "school", "village", "borough")):
            return "PRESIDENT"
    if re.search(r"\b(?:u\.?\s*s\.?|united\s+states)\s+sen", low):
        return "US_SENATE"
    if re.search(
        r"\b(?:u\.?\s*s\.?|united\s+states)\s+(?:house|rep)|^congress\b|representative\s+in\s+congress",
        low,
    ):
        return "US_HOUSE"
    if re.search(r"\b(?:lieutenant|lt\.?)\s+governor\b", low):
        return "LT_GOVERNOR"
    if re.search(r"\bgovernor\b", low):
        return "GOVERNOR"
    if re.search(r"\battorney\s+general\b", low):
        return "ATTORNEY_GENERAL"
    if re.search(r"\bsecretary\s+of\s+state\b", low):
        return "SECRETARY_OF_STATE"
    if re.search(r"\bstate\s+senat", low):
        return "STATE_SENATE"
    if re.search(r"\bstate\s+(?:house|rep|assembly)\b", low):
        return "STATE_HOUSE"
    if re.search(r"\b(?:treasurer|comptroller|auditor|chief\s+financial\s+officer)\b", low):
        return "STATE_FISCAL"
    if re.search(r"\b(?:supreme\s+court|court\s+of|judge|justice|magistrate)\b", low):
        return "JUDICIAL"
    if re.search(r"\b(?:amendment|proposition|measure|question|referendum|bond)\b", low):
        return "BALLOT_MEASURE"
    if re.search(r"\b(?:rr\s+comm|railroad\s+comm|land\s+comm|ag\s+comm|commissioner)\b", low):
        return "STATE_COMMISSIONER"
    if re.search(r"\b(?:sheriff|clerk|mayor|county|district\s+attorney|assessor|coroner)\b", low):
        return "LOCAL_OFFICE"
    return "OTHER_CONTEST"


def normalize_party_canonical(raw_party: Any) -> str:
    """Normalize heterogeneous party codes to a compact canonical token."""
    raw = _WHITESPACE_RE.sub(" ", str(raw_party or "").strip())
    up = raw.upper()
    if not up or up in {"NA", "N/A", "NONE", "NULL", "0", "ETHNCITY_DESC"}:
        return "UNKNOWN"
    if up in {"D", "DEM", "DEMOCRAT", "DEMOCRATIC", "DFL"} or up.startswith("DEMOCRAT"):
        return "DEM"
    if up in {"R", "REP", "REPUBLICAN", "GOP"} or up.startswith("REPUBLICAN"):
        return "REP"
    if up in {"L", "LIB", "LIBERTARIAN"} or up.startswith("LIBERTAR"):
        return "LIB"
    if up in {"G", "GRN", "GRE", "GREEN"} or up.startswith("GREEN"):
        return "GRN"
    if up in {"I", "IND", "INDEPENDENT", "UNA", "U", "NPA", "NOP", "NO PARTY PREFERENCE"}:
        return "IND_OR_UNA"
    if up in {"NP", "NON", "NONPARTISAN", "NON-PARTISAN", "NON PARTISAN"}:
        return "NONPARTISAN"
    if up in {"W", "WI", "WRITEIN", "WRITE-IN", "WRITE IN"}:
        return "WRITEIN"
    if up in {"UNDER", "UNDERVOTE", "UNDERVOTES", "OVER", "OVERVOTE", "OVERVOTES"}:
        return "RESIDUAL"
    return "OTHER"


def infer_geojson_state_and_cohort(silver_r2_key: str, raw_r2_key: str) -> tuple[str, str]:
    """Infer ``(state_abbr, cohort)`` deterministically from GeoJSON Silver/raw R2 keys."""
    raw_norm = (raw_r2_key or "").replace("\\", "/").strip()
    sil_norm = (silver_r2_key or "").replace("\\", "/").strip()
    low = f"{sil_norm} {raw_norm}".lower()

    # Cohort from canonical raw path structure.
    if "dra2020_vtd" in low:
        cohort = "dra2020_vtd"
    elif "jcervas_2026" in low:
        cohort = "jcervas_2026_precincts"
    elif "swdb" in low or "srprec" in low or "mprec" in low:
        cohort = "ca_swdb_precincts"
    elif "tabblock20" in low or "censusblocks" in low or "tigerweb" in low:
        cohort = "census_tiger_blocks"
    elif "cb_2022_us_county" in low:
        cohort = "census_cb_counties"
    elif "ar_sbec" in low:
        cohort = "ar_sbec_voting_sites"
    elif "rdh" in low:
        cohort = "rdh_precinct_boundaries"
    elif "gis_official" in low or "voting_districts" in low or "precinct" in low:
        cohort = "state_local_precinct_gis"
    else:
        parts = [p for p in raw_norm.split("/") if p]
        cohort = parts[2] if len(parts) >= 3 else (parts[0] if parts else "geojson_other")

    # State abbreviation extraction with strict USPS allowlist.
    state = "US"
    # 1. Explicit FIPS in Census tl_2020_SS_tabblock20
    m_tl = re.search(r"tl_20\d{2}_(\d{2})_", low)
    if m_tl:
        fips_to_abbr = {
            "01": "AL",
            "02": "AK",
            "04": "AZ",
            "05": "AR",
            "06": "CA",
            "08": "CO",
            "09": "CT",
            "10": "DE",
            "11": "DC",
            "12": "FL",
            "13": "GA",
            "15": "HI",
            "16": "ID",
            "17": "IL",
            "18": "IN",
            "19": "IA",
            "20": "KS",
            "21": "KY",
            "22": "LA",
            "23": "ME",
            "24": "MD",
            "25": "MA",
            "26": "MI",
            "27": "MN",
            "28": "MS",
            "29": "MO",
            "30": "MT",
            "31": "NE",
            "32": "NV",
            "33": "NH",
            "34": "NJ",
            "35": "NM",
            "36": "NY",
            "37": "NC",
            "38": "ND",
            "39": "OH",
            "40": "OK",
            "41": "OR",
            "42": "PA",
            "44": "RI",
            "45": "SC",
            "46": "SD",
            "47": "TN",
            "48": "TX",
            "49": "UT",
            "50": "VT",
            "51": "VA",
            "53": "WA",
            "54": "WV",
            "55": "WI",
            "56": "WY",
            "72": "PR",
        }
        state = fips_to_abbr.get(m_tl.group(1), "US")
        return state, cohort

    # 2. Explicit patterns like /XX/, Geojson_XX, _xx_, xx_sbec, tier1_xx
    for pat in (
        r"geojson_([a-z]{2})\b",
        r"/([A-Z]{2})/",
        r"/([a-z]{2})/",
        r"tier\d+_(?:serp_|county_)?([a-z]{2})(?:[/_.])",
        r"(?:^|[/_])([a-z]{2})_(?:sbec|20\d{2}|voting|precinct|vtd|sf_|eday|swdb)",
        r"gis_([a-z]{2})_",
        r"swdb_.*?(ca)",
    ):
        m = re.search(pat, raw_norm if "[A-Z]" in pat else low)
        if m:
            cand = m.group(1).upper()
            if cand in VALID_STATE_ABBRS:
                return cand, cohort
    if "swdb" in low:
        return "CA", cohort
    if "sbe_precincts_censusblocks" in low:
        return "NC", cohort
    return state, cohort


def validate_curated_topic_parquet(
    table_name: str,
    pq_path: Path,
    *,
    max_bytes: int = MAX_FULL_PARQUET_BYTES,
) -> dict[str, Any]:
    """Fail-closed validation for one curated Gold mirror Parquet."""
    fname, expected_schema, pk_cols = CURATED_TOPIC_SPECS[table_name]
    errors: list[str] = []
    if not pq_path.is_file():
        raise ValueError(f"Missing curated mirror Parquet: {pq_path}")

    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
    if size_bytes > max_bytes:
        errors.append(f"{fname} size {size_bytes} exceeds limit {max_bytes}")

    tbl = pq.read_table(pq_path)
    if tbl.column_names != expected_schema.names:
        errors.append(
            f"{fname} columns mismatch: got {tbl.column_names}, expected {expected_schema.names}"
        )
    if tbl.num_rows < 1:
        errors.append(f"{fname} has zero rows")

    # PII policy gate
    policy = classify_pii_columns(
        tbl.column_names,
        r2_key=f"raw/dad_data_mirrors/{sha_hex}/{fname}",
        source_group="curated_gold_rollup",
        enforce_license_gate=False,
    )
    if not policy["admissible"]:
        errors.append(f"{fname} failed PII policy gate: {policy.get('reason')}")

    # Unique non-null PK check
    seen_pks: set[tuple[Any, ...]] = set()
    for idx, row in enumerate(iter_table_rows(tbl.select(list(pk_cols)))):
        pk = tuple(row[c] for c in pk_cols)
        if any(v is None or (isinstance(v, str) and not v.strip()) for v in pk):
            errors.append(f"{fname} row {idx} has null/blank PK {pk}")
            break
        if pk in seen_pks:
            errors.append(f"{fname} duplicate PK {pk}")
            break
        seen_pks.add(pk)

    # Host-path / secret leak check on string columns
    for field in tbl.schema:
        if pa.types.is_string(field.type) or pa.types.is_large_string(field.type):
            for batch in tbl.select([field.name]).to_batches(max_chunksize=4096):
                for val in batch.column(0).unique().to_pylist():
                    if val is None:
                        continue
                    sval = str(val)
                    try:
                        assert_no_private_leaks(sval, label=f"{fname}.{field.name}")
                    except ValueError as exc:
                        errors.append(str(exc))
                        break
                    for tok in _EXTRA_LEAK_TOKENS:
                        if tok in sval:
                            errors.append(f"{fname}.{field.name} contains leak token {tok!r}")
                            break

    # Topic-specific mathematical invariants
    if table_name == "silver_ces_state_year":
        for col in CES_SHARE_RATE_COLUMNS:
            for val in tbl[col].to_pylist():
                if val is not None and (not math.isfinite(val) or val < 0.0 or val > 1.0):
                    errors.append(f"{fname}.{col} out of [0, 1]: {val}")
                    break
    elif table_name == "silver_fl_evid_hourly_checkins":
        day_counts: dict[tuple[int, str, str], list[bool]] = defaultdict(list)
        cy_counts: dict[tuple[int, str], list[bool]] = defaultdict(list)
        for idx, row in enumerate(
            iter_table_rows(
                tbl.select(
                    [
                        "election_year",
                        "county_fips_2022",
                        "voting_date",
                        "n_5min_buckets",
                        "k_suppressed",
                        "total_checkins",
                        "after_7pm_checkins",
                        "demographic_suppressed",
                        "white_checkins_k11",
                        "black_checkins_k11",
                        "hispanic_checkins_k11",
                        "asian_other_unknown_checkins_k11",
                    ]
                )
            )
        ):
            is_sup = bool(row["k_suppressed"])
            day_counts[
                (int(row["election_year"]), str(row["county_fips_2022"]), str(row["voting_date"]))
            ].append(is_sup)
            cy_counts[(int(row["election_year"]), str(row["county_fips_2022"]))].append(is_sup)
            if is_sup:
                if (
                    row["total_checkins"] is not None
                    or row["after_7pm_checkins"] is not None
                    or row["n_5min_buckets"] is not None
                ):
                    errors.append(
                        f"{fname} row {idx} suppressed cell leaks check-in counts or n_5min_buckets"
                    )
                    break
            else:
                tot = row["total_checkins"]
                if tot is None or (0 < tot < DEFAULT_MIN_CELL_K):
                    errors.append(f"{fname} row {idx} unmasked k<{DEFAULT_MIN_CELL_K}: {tot}")
                    break
                a7 = row["after_7pm_checkins"]
                if a7 is not None:
                    if 0 < int(a7) < DEFAULT_MIN_CELL_K:
                        errors.append(f"{fname} row {idx} leaks small after_7pm_checkins={a7}")
                        break
                    rem = int(tot) - int(a7)
                    if 0 < rem < DEFAULT_MIN_CELL_K:
                        errors.append(f"{fname} row {idx} leaks small (total-after_7pm)={rem}")
                        break
            for dcol in (
                "white_checkins_k11",
                "black_checkins_k11",
                "hispanic_checkins_k11",
                "asian_other_unknown_checkins_k11",
            ):
                dv = row[dcol]
                if dv is not None and (
                    0 < dv < DEFAULT_MIN_CELL_K or row["demographic_suppressed"]
                ):
                    errors.append(f"{fname} row {idx} leaks suppressed {dcol}={dv}")
                    break
        for cy_key, flags in cy_counts.items():
            if sum(flags) == 1:
                errors.append(f"{fname} county-year {cy_key} has single suppressed hour (n_sup=1)")
                break
        for day_key, flags in day_counts.items():
            if len(flags) > 1 and sum(flags) == 1:
                errors.append(f"{fname} county-day {day_key} has single suppressed hour (n_sup=1)")
                break
    elif table_name == "silver_ga_rla_audit_summary":
        for idx, row in enumerate(iter_table_rows(tbl.select(["n_batches", "abs_diff"]))):
            if int(row["n_batches"]) < 1 or int(row["abs_diff"]) < 0:
                errors.append(f"{fname} row {idx} invalid n_batches/abs_diff")
                break
    elif table_name in ("silver_openelections_county_summary", "silver_tx_2024_vtd_county_summary"):
        for idx, row in enumerate(iter_table_rows(tbl.select(["total_votes"]))):
            if row["total_votes"] is None or int(row["total_votes"]) < 0:
                errors.append(f"{fname} row {idx} negative/null total_votes")
                break
    elif table_name == "silver_state_precinct_turnout_excel":
        for idx, row in enumerate(iter_table_rows(tbl.select(["county_name", "ballots_cast"]))):
            if is_subtotal_label(row["county_name"]):
                errors.append(f"{fname} row {idx} leaked subtotal label {row['county_name']!r}")
                break
            if row["ballots_cast"] is None or int(row["ballots_cast"]) < 0:
                errors.append(f"{fname} row {idx} negative/null ballots_cast")
                break

    mirror_key = f"raw/dad_data_mirrors/{sha_hex}/{fname}"
    if not MIRROR_KEY_RE.fullmatch(mirror_key):
        errors.append(f"Invalid mirror_key {mirror_key!r}")

    if errors:
        raise ValueError(f"Curated mirror gate failed for {table_name}: {'; '.join(errors[:5])}")

    return {
        "table_name": table_name,
        "filename": fname,
        "row_count": int(tbl.num_rows),
        "size_bytes": int(size_bytes),
        "sha256": sha_hex,
        "md5": md5_hex,
        "mirror_key": mirror_key,
    }


__all__ = [
    "CES_SHARE_RATE_COLUMNS",
    "CES_STATE_YEAR_R2_KEY",
    "CES_STATE_YEAR_SCHEMA",
    "CURATED_EXCEL_GLOBS",
    "CURATED_OPENELECTIONS_GLOBS",
    "CURATED_TOPIC_FILENAMES",
    "CURATED_TOPIC_SPECS",
    "FL_EVID_5MIN_R2_KEY",
    "FL_EVID_SQLITE_R2_KEY",
    "FL_EVID_HOURLY_CHECKINS_SCHEMA",
    "GA_RLA_AUDIT_R2_KEY",
    "GA_RLA_AUDIT_SUMMARY_SCHEMA",
    "GEOJSON_PRECINCT_COVERAGE_SCHEMA",
    "OPENELECTIONS_COUNTY_SUMMARY_SCHEMA",
    "STATE_PRECINCT_TURNOUT_EXCEL_SCHEMA",
    "TX_2024_VTD_COUNTY_SUMMARY_SCHEMA",
    "TX_2024_VTD_R2_KEY",
    "coerce_precinct_id",
    "infer_geojson_state_and_cohort",
    "is_non_contest_office",
    "is_non_geo_vtd_bucket",
    "is_subtotal_label",
    "normalize_office_canonical",
    "normalize_party_canonical",
    "parse_clean_votes",
    "validate_curated_topic_parquet",
]
