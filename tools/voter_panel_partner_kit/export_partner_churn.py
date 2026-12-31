#!/usr/bin/env python3
"""Standalone offline Zero-PII Partner DuckDB Voter-Roll Churn Exporter.

Designed to run completely offline inside a partner organization's firewall over licensed
voter files (L2, Catalist, TargetSmart, or in-state restricted extracts) with:
- ZERO eavs_clc imports and ZERO outbound network calls.
- Dependencies limited to Python stdlib, ``duckdb``, ``pyarrow``, and the offline kit modules.
- Vendored hardened camelCase/dotted PII column guard (matching companions/common.py).
- Utah privacy-tier guardrail (MN2) excluding protected/at-risk/confidential voter records.
- Independent 1D/2D aggregate Parquets with exact fixed-point primary + complementary
  k >= 11 cell suppression preventing marginal subtraction or cross-table recovery.
- Minimal ODCS v3.2.0 (``urn:ddk:odcs:arrow-declaration:3``) Arrow-footer metadata &
  sibling ``.odcs.json`` + ``.sha256.json`` receipt emission.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import importlib
import json
from pathlib import Path
import tempfile

import duckdb

import cross_snapshot_suppression as xsnap
import linkage_diagnostics as diagnostics
from partner_mapping import PRESET_MAPPINGS as PRESET_MAPPINGS
from partner_mapping import ColumnMapping, available_presets, load_column_mapping
from partner_mapping import parse_simple_yaml_or_json as parse_simple_yaml_or_json
from partner_output import _CONCEPT_DEFS as _CONCEPT_DEFS
from partner_output import DDK_ARROW_EXACT_PROFILE as DDK_ARROW_EXACT_PROFILE
from partner_output import DDK_ARROW_OBSERVER_PROFILE as DDK_ARROW_OBSERVER_PROFILE
from partner_output import ODCS_API_VERSION as ODCS_API_VERSION
from partner_output import ODCS_CONTRACT_VERSION as ODCS_CONTRACT_VERSION
from partner_output import (
    PartnerExportResult,
    assert_voter_aggregate_pii_clean,
    write_aggregates,
)
from partner_output import arrow_type_to_odcs_minimal as arrow_type_to_odcs_minimal
from partner_output import build_partner_odcs_contract as build_partner_odcs_contract
from partner_output import normalize_pii_column_name as normalize_pii_column_name
from partner_sql import PROTECTED_REASON_TOKENS as PROTECTED_REASON_TOKENS
from partner_sql import _dob_year_sql as _dob_year_sql
from partner_sql import (
    _duckdb_read_expr,
    _extract_birth_year_sql,
    _normalize_age_band_sql,
    _normalize_county_fips_sql,
    _normalize_party_sql,
    _normalize_race_sql,
    _normalize_status_sql,
    _protected_filter_sql,
    _resolve_optional_col,
    _resolve_required_col,
    _sql_literal,
)
from partner_suppression import (
    SuppressionPlan,
    _stratum_needs_secondary,
    compute_leak_proof_suppression,
)
from validation import (
    DEFAULT_MIN_CELL_K,
    validate_iso_date,
    validate_local_snapshot_path,
    validate_memory_limit,
    validate_min_k,
    validate_state_abbr,
)

# ---------------------------------------------------------------------------
# Constants & Canonical Controlled Vocabularies
# ---------------------------------------------------------------------------

DEFAULT_DUCKDB_MEMORY_LIMIT: str = "2GB"
ALLOWED_DATA_LICENSES: frozenset[str] = frozenset({"CC0-1.0", "CC-BY-NC-4.0"})

CANONICAL_CORE_TRANSITIONS: tuple[tuple[str, str], ...] = (
    ("t0_panel", "active_to_active"),
    ("t0_panel", "active_to_inactive"),
    ("t0_panel", "active_to_removed"),
    ("t0_panel", "active_to_dropped_from_file"),
    ("t0_panel", "inactive_to_active"),
    ("t0_panel", "inactive_to_inactive"),
    ("t0_panel", "inactive_to_removed"),
    ("t0_panel", "inactive_to_dropped_from_file"),
    ("t1_entrants", "new_active"),
    ("t1_entrants", "new_inactive"),
)

ALLOWED_LINKAGE_ENGINES: frozenset[str] = frozenset({"exact", "splink", "fellegi_sunter_duckdb"})


def export_partner_churn(
    snapshot_t0: str | Path,
    snapshot_t1: str | Path,
    output_dir: str | Path,
    *,
    state_abbr: str,
    t0_date: str,
    t1_date: str,
    mapping: ColumnMapping | None = None,
    preset: str = "generic",
    mapping_file: Path | None = None,
    reggie_config_file: Path | None = None,
    min_cell_k: int = DEFAULT_MIN_CELL_K,
    data_license: str = "CC-BY-NC-4.0",
    allow_self_reported_race: bool = False,
    linkage_engine: str = "exact",
    splink_match_threshold: float = 0.90,
    splink_allow_duckdb_fallback: bool = False,
    duckdb_memory_limit: str = DEFAULT_DUCKDB_MEMORY_LIMIT,
    include_nc_temporary_as_active: bool = False,
    connect: Callable[[str], duckdb.DuckDBPyConnection] | None = None,
) -> PartnerExportResult:
    """Compute and suppress one pair of local snapshots."""
    snapshot, emit = _prepare_partner_churn(
        snapshot_t0,
        snapshot_t1,
        output_dir,
        state_abbr=state_abbr,
        t0_date=t0_date,
        t1_date=t1_date,
        mapping=mapping,
        preset=preset,
        mapping_file=mapping_file,
        reggie_config_file=reggie_config_file,
        min_cell_k=min_cell_k,
        data_license=data_license,
        allow_self_reported_race=allow_self_reported_race,
        linkage_engine=linkage_engine,
        splink_match_threshold=splink_match_threshold,
        splink_allow_duckdb_fallback=splink_allow_duckdb_fallback,
        duckdb_memory_limit=duckdb_memory_limit,
        include_nc_temporary_as_active=include_nc_temporary_as_active,
        connect=connect,
    )
    plan = compute_leak_proof_suppression(
        snapshot.t1_counts,
        snapshot.td_counts,
        snapshot.county_t0_totals,
        min_k=min_cell_k,
        protected_t0_counts=snapshot.protected_t0_counts,
        protected_t1_entrant_counts=snapshot.protected_t1_entrant_counts,
        protected_margin_counts=snapshot.protected_margin_counts,
    )
    return emit(plan)


def _prepare_partner_churn(
    snapshot_t0: str | Path,
    snapshot_t1: str | Path,
    output_dir: str | Path,
    *,
    state_abbr: str,
    t0_date: str,
    t1_date: str,
    mapping: ColumnMapping | None = None,
    preset: str = "generic",
    mapping_file: Path | None = None,
    reggie_config_file: Path | None = None,
    min_cell_k: int = DEFAULT_MIN_CELL_K,
    data_license: str = "CC-BY-NC-4.0",
    allow_self_reported_race: bool = False,
    linkage_engine: str = "exact",
    splink_match_threshold: float = 0.90,
    splink_allow_duckdb_fallback: bool = False,
    duckdb_memory_limit: str = DEFAULT_DUCKDB_MEMORY_LIMIT,
    include_nc_temporary_as_active: bool = False,
    connect: Callable[[str], duckdb.DuckDBPyConnection] | None = None,
    input_hashes: tuple[str, str] | None = None,
) -> tuple[xsnap.PartnerSnapshotInput, Callable[[SuppressionPlan], PartnerExportResult]]:
    """Keep only the aggregate counts and diagnostics needed after suppression."""
    st = validate_state_abbr(state_abbr)
    t0_date = validate_iso_date(t0_date, label="t0_date")
    t1_date = validate_iso_date(t1_date, label="t1_date")
    if t1_date < t0_date:
        raise ValueError(f"t1_date ({t1_date}) must be >= t0_date ({t0_date}).")
    if data_license not in ALLOWED_DATA_LICENSES:
        raise ValueError(
            f"Unsupported data_license {data_license!r}; "
            f"choose from {sorted(ALLOWED_DATA_LICENSES)}."
        )
    min_cell_k = validate_min_k(min_cell_k)
    if linkage_engine not in ALLOWED_LINKAGE_ENGINES:
        raise ValueError(
            f"Unsupported linkage_engine {linkage_engine!r}; "
            f"choose from {sorted(ALLOWED_LINKAGE_ENGINES)}."
        )
    mem_limit = validate_memory_limit(duckdb_memory_limit)

    p_t0 = validate_local_snapshot_path(snapshot_t0, label="snapshot_t0")
    p_t1 = validate_local_snapshot_path(snapshot_t1, label="snapshot_t1")
    if any(char in str(path) for path in (p_t0, p_t1) for char in "*?[]"):
        raise ValueError("Snapshot paths must identify one file without glob characters.")

    # The series runner pins and verifies all files together. For a single pair, bind
    # receipt hashes to the files read during this DuckDB session, including its mapping.
    pins = {}
    if input_hashes is None:
        paths = {p_t0, p_t1}
        if mapping is None:
            if mapping_file is not None:
                mapping_file = validate_local_snapshot_path(mapping_file, label="mapping_file")
                paths.add(mapping_file)
            if reggie_config_file is not None:
                reggie_config_file = validate_local_snapshot_path(
                    reggie_config_file, label="reggie_config"
                )
                paths.add(reggie_config_file)
        pins = {path: xsnap.fingerprint_input(path) for path in paths}
        input_hashes = pins[p_t0].sha256, pins[p_t1].sha256
    raw_hashes = {f"t0_{p_t0.name}": input_hashes[0], f"t1_{p_t1.name}": input_hashes[1]}

    col_map = mapping or load_column_mapping(
        preset=preset,
        mapping_file=mapping_file,
        reggie_config_file=reggie_config_file,
        include_nc_temporary_as_active=include_nc_temporary_as_active,
    )

    t0_year = int(t0_date[:4])
    t1_year = int(t1_date[:4])
    use_probabilistic = linkage_engine in {"splink", "fellegi_sunter_duckdb"}
    effective_backend = "exact_voter_key"
    pairs_sql = diagnostics.paired_snapshots_sql(use_probabilistic)

    with tempfile.TemporaryDirectory(prefix="partner_kit_duckdb_") as duckdb_tmp_dir:
        con = (connect or duckdb.connect)(":memory:")
        try:
            con.execute(f"SET temp_directory = {_sql_literal(duckdb_tmp_dir)}")
            con.execute(f"SET memory_limit = {_sql_literal(mem_limit)}")
            con.execute("CREATE TEMP VIEW raw_t0 AS SELECT * FROM " + _duckdb_read_expr(p_t0))
            con.execute("CREATE TEMP VIEW raw_t1 AS SELECT * FROM " + _duckdb_read_expr(p_t1))

            cols_t0 = {r[0] for r in con.execute("DESCRIBE raw_t0").fetchall()}
            cols_t1 = {r[0] for r in con.execute("DESCRIBE raw_t1").fetchall()}

            def _prepare_snapshot(view: str, cols: set[str], ref_yr: int, label: str) -> None:
                vid = _resolve_required_col(cols, col_map.voter_id, label=label)
                cfips = _resolve_required_col(cols, col_map.county_fips, label=label)
                status = _resolve_required_col(cols, col_map.status, label=label)
                reason = _resolve_optional_col(cols, col_map.status_reason)
                age_c = _resolve_optional_col(cols, col_map.age)
                byr_c = _resolve_optional_col(cols, col_map.birth_year)
                dob_c = _resolve_optional_col(cols, col_map.dob)
                party_c = _resolve_optional_col(cols, col_map.party)
                race_c = _resolve_optional_col(cols, col_map.race)
                eth_c = _resolve_optional_col(cols, col_map.ethnicity)
                conf_c = _resolve_optional_col(cols, col_map.confidential_ind)

                vid_norm = f"UPPER(TRIM(COALESCE(CAST({vid} AS VARCHAR), '')))"
                fips_sql = _normalize_county_fips_sql(
                    cfips,
                    col_map.county_fips_prefix,
                    county_code_map=col_map.county_code_map,
                    allow_fips_suffix_padding=col_map.allow_fips_suffix_padding,
                )
                stat_sql = _normalize_status_sql(status, col_map.status_map)
                age_sql = _normalize_age_band_sql(
                    age_expr=age_c, birth_year_expr=byr_c, dob_expr=dob_c, ref_year=ref_yr
                )
                party_sql = _normalize_party_sql(party_c, col_map.party_map)
                race_sql = _normalize_race_sql(race_c, eth_c, col_map.race_map)
                prot_sql = _protected_filter_sql(conf_c, reason, status)

                fn_c = _resolve_optional_col(cols, col_map.first_name) or _resolve_optional_col(
                    cols, "first_name"
                )
                ln_c = _resolve_optional_col(cols, col_map.last_name) or _resolve_optional_col(
                    cols, "last_name"
                )
                zp_c = _resolve_optional_col(cols, col_map.zip5) or _resolve_optional_col(
                    cols, "zip_code"
                )
                fn_sql = (
                    f"REGEXP_REPLACE(UPPER(TRIM(COALESCE(CAST({fn_c} AS VARCHAR), ''))), "
                    "'[^A-Z0-9 ]', '', 'g')"
                    if fn_c is not None
                    else "''"
                )
                ln_sql = (
                    f"REGEXP_REPLACE(UPPER(TRIM(COALESCE(CAST({ln_c} AS VARCHAR), ''))), "
                    "'[^A-Z0-9 ]', '', 'g')"
                    if ln_c is not None
                    else "''"
                )
                by_sql = _extract_birth_year_sql(
                    birth_year_expr=byr_c, dob_expr=dob_c, age_expr=age_c, ref_year=ref_yr
                )
                zp_sql = (
                    f"SUBSTR(REGEXP_REPLACE(COALESCE(CAST({zp_c} AS VARCHAR), ''), "
                    "'[^0-9]', '', 'g'), 1, 5)"
                    if zp_c is not None
                    else "''"
                )

                con.execute(f"""
                    CREATE TEMP TABLE prepared_{label} AS
                    SELECT {vid_norm} AS voter_key, {fips_sql} AS county_fips_2022,
                           {stat_sql} AS norm_status, {age_sql} AS age_band_5yr,
                           {party_sql} AS party_bucket, {race_sql} AS self_reported_race,
                           {prot_sql} AS is_protected, {fn_sql} AS first_name_norm,
                           {ln_sql} AS last_name_norm, {by_sql} AS birth_year_int,
                           {zp_sql} AS zip5_norm
                    FROM {view}
                """)
                tie_breakers = (
                    "norm_status ASC, county_fips_2022 ASC NULLS LAST, "
                    "age_band_5yr ASC NULLS LAST, party_bucket ASC NULLS LAST, "
                    "self_reported_race ASC NULLS LAST, prepared.is_protected DESC"
                )
                extra_prob_cols = ""
                if use_probabilistic:
                    tie_breakers += (
                        ", first_name_norm ASC, last_name_norm ASC, "
                        "birth_year_int ASC NULLS LAST, zip5_norm ASC"
                    )
                    extra_prob_cols = (
                        f", ROW_NUMBER() OVER (ORDER BY voter_key ASC, {tie_breakers})"
                        "::BIGINT AS row_uid, first_name_norm, last_name_norm, "
                        "birth_year_int, zip5_norm"
                    )
                con.execute(f"""
                    CREATE TEMP TABLE norm_{label} AS
                    SELECT voter_key, county_fips_2022, norm_status, age_band_5yr,
                           party_bucket, self_reported_race,
                           BOOL_OR(prepared.is_protected) OVER (PARTITION BY voter_key)
                               AS is_protected,
                           first_name_norm = '' OR last_name_norm = '' OR birth_year_int IS NULL
                               OR county_fips_2022 IS NULL AS missing_blocking_fields
                           {extra_prob_cols}
                    FROM prepared_{label} prepared
                    WHERE voter_key <> ''
                    QUALIFY ROW_NUMBER() OVER (PARTITION BY voter_key ORDER BY {tie_breakers}) = 1
                """)

            _prepare_snapshot("raw_t0", cols_t0, t0_year, "t0")
            _prepare_snapshot("raw_t1", cols_t1, t1_year, "t1")

            # Fail closed on malformed county FIPS on non-protected rows.
            bad_fips = con.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT county_fips_2022 FROM norm_t0 WHERE NOT is_protected
                    UNION ALL
                    SELECT county_fips_2022 FROM norm_t1 WHERE NOT is_protected
                ) WHERE county_fips_2022 IS NULL
                    OR NOT regexp_matches(county_fips_2022, '^[0-9]{5}$')
                """
            ).fetchone()[0]
            if bad_fips:
                raise ValueError(
                    f"Detected {bad_fips} row(s) with malformed or missing 5-digit "
                    "county_fips_2022."
                )

            if use_probabilistic:
                splink_mod = importlib.import_module("splink_linkage")
                link_summary = splink_mod.build_probabilistic_link_table(
                    con,
                    linkage_engine=linkage_engine,
                    match_threshold=splink_match_threshold,
                    allow_duckdb_fallback=splink_allow_duckdb_fallback,
                )
                effective_backend = link_summary.effective_backend

                match_counts = (
                    link_summary.exact_id_matches,
                    link_summary.probabilistic_matches,
                    link_summary.total_matched_pairs,
                )
            else:
                exact = con.execute(
                    "SELECT COUNT(*) FROM norm_t0 JOIN norm_t1 USING (voter_key)"
                ).fetchone()[0]
                match_counts = (exact, 0, exact)
            protected = diagnostics.protected_counts(con, pairs_sql)
            protected_t0_counts, protected_t1_entrant_counts, _ = protected
            protected_margin_counts = xsnap.collect_protected_margin_counts(con, pairs_sql)
            hygiene = {snap: diagnostics.snapshot_counts(con, snap) for snap in ("t0", "t1")}

            # Drop any voter flagged protected/at-risk/confidential in EITHER snapshot (MN2).
            con.execute(
                f"""
                CREATE TEMP TABLE panel_transitions AS
                WITH joined AS (
                    SELECT
                        COALESCE(t0.county_fips_2022, t1.county_fips_2022) AS county_fips_2022,
                        CASE
                            WHEN t0.voter_key IS NOT NULL THEN 't0_panel'
                            ELSE 't1_entrants'
                        END AS cohort_group,
                        CASE
                            WHEN t0.norm_status = 'ACTIVE' AND t1.norm_status = 'ACTIVE'
                                THEN 'active_to_active'
                            WHEN t0.norm_status = 'ACTIVE' AND t1.norm_status = 'INACTIVE'
                                THEN 'active_to_inactive'
                            WHEN t0.norm_status = 'ACTIVE' AND t1.norm_status = 'REMOVED'
                                THEN 'active_to_removed'
                            WHEN t0.norm_status = 'ACTIVE' AND t1.voter_key IS NULL
                                THEN 'active_to_dropped_from_file'
                            WHEN t0.norm_status = 'INACTIVE' AND t1.norm_status = 'ACTIVE'
                                THEN 'inactive_to_active'
                            WHEN t0.norm_status = 'INACTIVE' AND t1.norm_status = 'INACTIVE'
                                THEN 'inactive_to_inactive'
                            WHEN t0.norm_status = 'INACTIVE' AND t1.norm_status = 'REMOVED'
                                THEN 'inactive_to_removed'
                            WHEN t0.norm_status = 'INACTIVE' AND t1.voter_key IS NULL
                                THEN 'inactive_to_dropped_from_file'
                            WHEN t0.norm_status = 'REMOVED' AND t1.norm_status = 'ACTIVE'
                                THEN 'removed_to_active'
                            WHEN t0.norm_status = 'REMOVED' AND t1.norm_status = 'INACTIVE'
                                THEN 'removed_to_inactive'
                            WHEN t0.norm_status = 'REMOVED' AND t1.norm_status = 'REMOVED'
                                THEN 'removed_to_removed'
                            WHEN t0.norm_status = 'REMOVED' AND t1.voter_key IS NULL
                                THEN 'removed_to_dropped_from_file'
                            WHEN t0.voter_key IS NULL AND t1.norm_status = 'ACTIVE'
                                THEN 'new_active'
                            WHEN t0.voter_key IS NULL AND t1.norm_status = 'INACTIVE'
                                THEN 'new_inactive'
                            WHEN t0.voter_key IS NULL AND t1.norm_status = 'REMOVED'
                                THEN 'new_removed'
                            WHEN t0.voter_key IS NULL
                                THEN 'new_other'
                            ELSE 'other_transition'
                        END AS status_transition,
                        COALESCE(t0.age_band_5yr, t1.age_band_5yr, 'UNKNOWN') AS age_band_5yr,
                        COALESCE(t0.party_bucket, t1.party_bucket, 'UNK') AS party_bucket,
                        COALESCE(
                            t0.self_reported_race, t1.self_reported_race
                        ) AS self_reported_race,
                        COALESCE(t0.is_protected, FALSE)
                            OR COALESCE(t1.is_protected, FALSE) AS is_protected
                    FROM {pairs_sql}
                )
                SELECT
                    county_fips_2022,
                    cohort_group,
                    status_transition,
                    age_band_5yr,
                    party_bucket,
                    self_reported_race
                FROM joined
                WHERE NOT is_protected
                """
            )

            # Extract exact counts for Table 1 and 2D tables.
            counties = [
                r[0]
                for r in con.execute(
                    "SELECT DISTINCT county_fips_2022 FROM panel_transitions ORDER BY 1"
                ).fetchall()
            ]
            if not counties:
                raise ValueError("No eligible non-protected voter records found across snapshots.")

            t1_rows = con.execute(
                """
                SELECT county_fips_2022, cohort_group, status_transition, COUNT(*)::BIGINT
                FROM panel_transitions
                GROUP BY 1, 2, 3
                ORDER BY 1, 2, 3
                """
            ).fetchall()
            t1_counts: dict[tuple[str, str, str], int] = {}
            # Pre-seed canonical core transitions with 0 so 0 stays distinct from NULL.
            for county in counties:
                for cohort, trans in CANONICAL_CORE_TRANSITIONS:
                    t1_counts[(county, cohort, trans)] = 0
            for county, cohort, trans, cnt in t1_rows:
                t1_counts[(county, cohort, trans)] = int(cnt)

            county_t0_totals: dict[str, int] = {
                county: sum(
                    cnt
                    for (c, coh, _tr), cnt in t1_counts.items()
                    if c == county and coh == "t0_panel"
                )
                for county in counties
            }

            def _fetch_2d(dim_col: str) -> dict[tuple[str, str, str, str], int]:
                rows = con.execute(
                    f"""
                    SELECT
                        county_fips_2022,
                        cohort_group,
                        {dim_col},
                        status_transition,
                        COUNT(*)::BIGINT
                    FROM panel_transitions
                    GROUP BY 1, 2, 3, 4
                    ORDER BY 1, 2, 3, 4
                    """
                ).fetchall()
                return {(c, coh, str(dv), tr): int(cnt) for c, coh, dv, tr, cnt in rows}

            age_counts = _fetch_2d("age_band_5yr")
            party_counts = _fetch_2d("party_bucket")

            race_eligible = (
                (allow_self_reported_race or col_map.self_reported_race_certified)
                and col_map.race is not None
                and (
                    _resolve_optional_col(cols_t0, col_map.race) is not None
                    or _resolve_optional_col(cols_t1, col_map.race) is not None
                )
            )
            race_known_count = (
                con.execute(
                    "SELECT COUNT(*) FROM panel_transitions "
                    "WHERE self_reported_race IS NOT NULL AND self_reported_race <> 'UNKNOWN'"
                ).fetchone()[0]
                if race_eligible
                else 0
            )
            emit_race = bool(race_eligible and race_known_count > 0)
            race_counts: dict[tuple[str, str, str, str], int] = {}
            if emit_race:
                race_rows = con.execute(
                    """
                    SELECT
                        county_fips_2022,
                        cohort_group,
                        COALESCE(self_reported_race, 'UNKNOWN'),
                        status_transition,
                        COUNT(*)::BIGINT
                    FROM panel_transitions
                    GROUP BY 1, 2, 3, 4
                    ORDER BY 1, 2, 3, 4
                    """
                ).fetchall()
                race_counts = {(c, coh, str(dv), tr): int(cnt) for c, coh, dv, tr, cnt in race_rows}

            td_counts: dict[str, dict[tuple[str, str, str, str], int]] = {
                "age": age_counts,
                "party": party_counts,
            }
            if emit_race:
                td_counts["race"] = race_counts

            snapshot = xsnap.PartnerSnapshotInput(
                snapshot_t1_date=t1_date,
                t1_counts=t1_counts,
                td_counts=td_counts,
                county_t0_totals=county_t0_totals,
                protected_t0_counts=protected_t0_counts,
                protected_t1_entrant_counts=protected_t1_entrant_counts,
                protected_margin_counts=protected_margin_counts,
            )
            other_split = diagnostics.other_transition_split(
                t1_counts, match_counts[2], hygiene["t0"].normalized - match_counts[2]
            )
            subgroups = diagnostics.collect_subgroups(con, pairs_sql, emit_race=emit_race)
        finally:
            con.close()

    if pins:
        xsnap.verify_inputs_unchanged(pins)

    def emit(plan: SuppressionPlan) -> PartnerExportResult:
        linkage_receipt = diagnostics.build_receipt(
            hygiene,
            match_counts,
            lambda: subgroups,
            plan,
            protected,
            min_k=min_cell_k,
            needs_secondary=_stratum_needs_secondary,
            pii_guard=assert_voter_aggregate_pii_clean,
            other_split=other_split,
        )
        return write_aggregates(
            snapshot,
            plan,
            output_dir=output_dir,
            st=st,
            t0_date=t0_date,
            min_cell_k=min_cell_k,
            data_license=data_license,
            raw_hashes=raw_hashes,
            linkage_engine=linkage_engine,
            effective_backend=effective_backend,
            linkage_receipt=linkage_receipt,
            race_taxonomy_vintage=col_map.race_taxonomy_vintage,
        )

    return snapshot, emit


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "Offline zero-PII partner DuckDB exporter producing k >= 11 suppressed 1D/2D "
            "county voter-roll churn Parquets, ODCS v3.2.0 contracts, and SHA-256 receipts."
        )
    )
    p.add_argument(
        "--series-manifest",
        type=Path,
        default=None,
        help="JSON manifest for multi-snapshot (t0, t_i) series suppression.",
    )
    p.add_argument("--snapshot-t0", type=Path, default=None, help="Local CSV/Parquet at t0.")
    p.add_argument("--snapshot-t1", type=Path, default=None, help="Local CSV/Parquet at t1.")
    p.add_argument("--output-dir", type=Path, default=None, help="Output directory for Parquets.")
    p.add_argument("--state-abbr", type=str, default=None, help="2-letter state code (e.g. NC).")
    p.add_argument("--t0-date", type=str, default=None, help="ISO snapshot t0 date (YYYY-MM-DD).")
    p.add_argument("--t1-date", type=str, default=None, help="ISO snapshot t1 date (YYYY-MM-DD).")
    p.add_argument(
        "--preset",
        choices=available_presets(),
        default="generic",
        help="Built-in vendor or Voteshield/reggie state column mapping preset.",
    )
    p.add_argument(
        "--mapping-file",
        type=Path,
        default=None,
        help="Optional YAML or JSON file overriding column mappings.",
    )
    p.add_argument(
        "--reggie-config",
        type=Path,
        default=None,
        help="Optional local Voteshield/reggie configs/data/<state>.yaml metadata file.",
    )
    p.add_argument(
        "--linkage-engine",
        choices=sorted(ALLOWED_LINKAGE_ENGINES),
        default="exact",
        help=(
            "Record linkage mode: 'exact' (default deterministic voter_id), 'splink' (optional "
            "Splink v4 DuckDBAPI Fellegi-Sunter), or 'fellegi_sunter_duckdb' (zero-dep SQL)."
        ),
    )
    p.add_argument(
        "--splink-match-threshold",
        type=float,
        default=0.90,
        help="Minimum posterior match probability for probabilistic linkage (default 0.90).",
    )
    p.add_argument(
        "--splink-allow-duckdb-fallback",
        action="store_true",
        help="Allow pure-DuckDB Fellegi-Sunter SQL fallback if optional splink is not installed.",
    )
    p.add_argument(
        "--min-cell-k",
        type=int,
        default=DEFAULT_MIN_CELL_K,
        help="Minimum unsuppressed non-zero cell count (must be >= 11).",
    )
    p.add_argument(
        "--data-license",
        choices=sorted(ALLOWED_DATA_LICENSES),
        default="CC-BY-NC-4.0",
        help=(
            "Derived aggregate data license (CC-BY-NC-4.0 default for commercial-restricted rolls)."
        ),
    )
    p.add_argument(
        "--allow-self-reported-race",
        action="store_true",
        help="Emit county_race_transitions.parquet ONLY when genuine self-reported race exists.",
    )
    p.add_argument(
        "--duckdb-memory-limit",
        type=str,
        default=DEFAULT_DUCKDB_MEMORY_LIMIT,
        help="DuckDB memory_limit for out-of-core spill (default 2GB).",
    )
    p.add_argument(
        "--include-nc-temporary-as-active",
        action="store_true",
        help=(
            "Opt in to mapping NC SBE status 'S' (Temporary) to ACTIVE instead of OTHER "
            "(default maps 'S' to OTHER to keep active-voter denominators strict)."
        ),
    )
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    if args.series_manifest is not None:
        results = xsnap.run_series_from_manifest(
            args.series_manifest,
            prepare_fn=_prepare_partner_churn,
            single_snapshot_fn=compute_leak_proof_suppression,
        )
        print(json.dumps({"series_outputs": [str(r.output_dir) for r in results]}, indent=2))
        return 0
    for req in ("snapshot_t0", "snapshot_t1", "output_dir", "state_abbr", "t0_date", "t1_date"):
        if getattr(args, req) is None:
            raise SystemExit(
                f"Missing required argument --{req.replace('_', '-')} (or pass --series-manifest)."
            )
    res = export_partner_churn(
        snapshot_t0=args.snapshot_t0,
        snapshot_t1=args.snapshot_t1,
        output_dir=args.output_dir,
        state_abbr=args.state_abbr,
        t0_date=args.t0_date,
        t1_date=args.t1_date,
        preset=args.preset,
        mapping_file=args.mapping_file,
        reggie_config_file=args.reggie_config,
        min_cell_k=args.min_cell_k,
        data_license=args.data_license,
        allow_self_reported_race=args.allow_self_reported_race,
        linkage_engine=args.linkage_engine,
        splink_match_threshold=args.splink_match_threshold,
        splink_allow_duckdb_fallback=args.splink_allow_duckdb_fallback,
        duckdb_memory_limit=args.duckdb_memory_limit,
        include_nc_temporary_as_active=args.include_nc_temporary_as_active,
    )
    summary = {
        "output_dir": str(res.output_dir),
        "tables": sorted(res.parquets.keys()),
        "row_counts": res.row_counts,
        "suppressed_counts": res.suppressed_counts,
        "race_table_emitted": res.race_table_emitted,
        "data_license": res.data_license,
        "linkage_engine": res.linkage_engine,
        "effective_linkage_backend": res.effective_linkage_backend,
    }
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
