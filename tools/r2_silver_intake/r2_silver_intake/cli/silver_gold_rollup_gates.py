"""Fail-closed 10-gate validator and leak checks for Silver-to-Gold mirror Parquets.

Dependency tier 3: delegates Gates 6 & 9 to ``silver_gold_rollup_guards``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks, sha256_and_md5_file
from r2_silver_intake.cli.silver_gold_rollup_guards import (
    DEFAULT_MIN_CELL_K,
    validate_gate_06_k11_and_complementary_suppression,
    validate_gate_09_private_enclave_and_nationscape,
)
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    _ENR_DATE_RE,
    _EXTRA_LEAK_TOKENS,
    _TRUST_TO_LANE,
    COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
    COVERAGE_TABLE,
    CVR_BALLOT_METHOD_TABLE,
    CVR_FORENSICS_TABLE,
    ENR_ALL_PRECINCTS_REPORTED_COL,
    ENR_BALLOT_MODE_TABLE,
    LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
    LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL,
    MAX_CANARY_PARQUET_BYTES,
    MAX_FULL_PARQUET_BYTES,
    MIRROR_KEY_RE,
    TABLE_SPECS,
    RollupGateError,
)
from r2_silver_intake.intake.gold_bridge import VALID_RESIDUAL_MODES, VALID_SOURCE_TRUST_VALUES
from r2_silver_intake.intake.gold_bridge_cycle import (
    MIN_ELECTION_YEAR,
    default_max_election_year,
    is_us_presidential_contest,
)
from r2_silver_intake.io_utils import iter_table_rows


def _contains_forbidden_path_token(text: str) -> str | None:
    for tok in _EXTRA_LEAK_TOKENS:
        if tok in text:
            return tok
    return None


def _check_value_leaks(val: Any, label: str) -> list[str]:
    hits: list[str] = []
    try:
        assert_no_private_leaks(val, label=label)
    except ValueError as exc:
        hits.append(str(exc))
    try:
        raw = val if isinstance(val, str) else json.dumps(val, sort_keys=True)
    except TypeError:
        # Keep malformed metrics in the structured gate report without echoing their values.
        hits.append(f"{label} cannot be serialized as JSON")
        return hits
    tok = _contains_forbidden_path_token(raw)
    if tok is not None:
        hits.append(f"{label} contains forbidden host-path token {tok!r}")
    return hits


def _public_rcv_count(value: Any) -> bool:
    return type(value) is int and (value == 0 or value >= DEFAULT_MIN_CELL_K)


def _matching_schema_columns(
    table_name: str,
    actual_cols: Sequence[str],
    expected_cols: Sequence[str],
    *,
    allow_legacy_reporting_columns: bool,
) -> bool:
    actual = list(actual_cols)
    expected = list(expected_cols)
    if actual == expected:
        return True
    if not allow_legacy_reporting_columns:
        return False
    if table_name == ENR_BALLOT_MODE_TABLE:
        legacy_expected = [
            LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL if c == ENR_ALL_PRECINCTS_REPORTED_COL else c
            for c in expected
        ]
        return actual == legacy_expected
    if table_name == COVERAGE_TABLE:
        legacy_expected = [
            LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL
            if c == COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL
            else c
            for c in expected
        ]
        return actual == legacy_expected
    return False


def _resolve_enr_reporting_column(
    columns: Sequence[str],
    *,
    allow_legacy_reporting_columns: bool,
) -> str | None:
    has_primary = ENR_ALL_PRECINCTS_REPORTED_COL in columns
    has_legacy = LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL in columns
    if has_primary and has_legacy:
        return None
    if has_primary:
        return ENR_ALL_PRECINCTS_REPORTED_COL
    if allow_legacy_reporting_columns and has_legacy:
        return LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL
    return None


def validate_rollups_and_gates(
    stage_dir: Path,
    manifest: Mapping[str, Any],
    *,
    build_metrics: Mapping[str, Any],
    canary_targets: bool = False,
    max_full_parquet_bytes: int = MAX_FULL_PARQUET_BYTES,
    max_canary_parquet_bytes: int = MAX_CANARY_PARQUET_BYTES,
    max_election_year: int | None = None,
    allow_legacy_reporting_columns: bool = False,
) -> dict[str, dict[str, Any]]:
    """Run all 10 fail-closed gates on staged Parquets and manifest; raise ``RollupGateError``."""
    eff_max_year = default_max_election_year() if max_election_year is None else max_election_year
    gates: dict[str, dict[str, Any]] = {}
    max_bytes = max_canary_parquet_bytes if canary_targets else max_full_parquet_bytes
    tables_by_name: dict[str, pa.Table] = {}
    entries_by_name = {str(e.get("table_name")): e for e in (manifest.get("artifacts") or [])}

    # Gate 1: Schema & non-null unique PKs.
    g1_errors: list[str] = []
    for tname, fname, expected_schema, pk_cols in TABLE_SPECS:
        pq_path = stage_dir / fname
        if not pq_path.is_file():
            g1_errors.append(f"missing parquet {fname}")
            continue
        try:
            tbl = pq.read_table(pq_path)
        except (pa.ArrowInvalid, OSError) as exc:
            g1_errors.append(f"unreadable parquet {fname}: {type(exc).__name__}")
            continue
        tables_by_name[tname] = tbl
        if not _matching_schema_columns(
            tname,
            tbl.column_names,
            expected_schema.names,
            allow_legacy_reporting_columns=allow_legacy_reporting_columns,
        ):
            g1_errors.append(
                f"{fname} columns mismatch: got {tbl.column_names}, "
                f"expected {expected_schema.names}"
            )
            continue
        for col in tbl.column_names:
            if col.startswith("eavs_"):
                g1_errors.append(f"{fname} contains forbidden eavs_ column {col}")
            if col in ("precinct_name", "ballot_type"):
                g1_errors.append(f"{fname} contains forbidden raw grain column {col}")
        seen_pks: set[tuple[Any, ...]] = set()
        extra_cols = ["election_date"] if tname == ENR_BALLOT_MODE_TABLE else []
        check_cols = list(dict.fromkeys([*pk_cols, *extra_cols]))
        for idx, r in enumerate(iter_table_rows(tbl.select(check_cols))):
            pk_vals = tuple(r[c] for c in pk_cols)
            if any(
                v is None or (isinstance(v, str) and not v.strip())
                for c, v in zip(pk_cols, pk_vals, strict=True)
            ):
                pk_map = dict(zip(pk_cols, pk_vals, strict=True))
                g1_errors.append(f"{fname} row {idx} has null/blank PK {pk_map}")
                break
            if "Year" in r and not (MIN_ELECTION_YEAR <= int(r["Year"]) <= eff_max_year):
                g1_errors.append(
                    f"{fname} row {idx} out-of-range Year={r['Year']} "
                    f"(expected {MIN_ELECTION_YEAR}..{eff_max_year})"
                )
                break
            if tname == ENR_BALLOT_MODE_TABLE and not _ENR_DATE_RE.fullmatch(
                str(r["election_date"])
            ):
                g1_errors.append(f"{fname} row {idx} invalid election_date={r['election_date']!r}")
                break
            if pk_vals in seen_pks:
                g1_errors.append(f"{fname} duplicate PK {pk_vals}")
                break
            seen_pks.add(pk_vals)
    gates["gate_01_schema_and_pks"] = {"passed": not g1_errors, "errors": g1_errors}

    # Gate 2: Single-file size & host-path leak guard.
    g2_errors: list[str] = []
    for tname, fname, _, _ in TABLE_SPECS:
        pq_path = stage_dir / fname
        if not pq_path.is_file():
            continue
        sz = pq_path.stat().st_size
        if sz > max_bytes:
            g2_errors.append(f"{fname} size {sz} exceeds limit {max_bytes}")
        tbl = tables_by_name.get(tname)
        if tbl is not None:
            for field in tbl.schema:
                if pa.types.is_string(field.type) or pa.types.is_large_string(field.type):
                    found_leak = False
                    for batch in tbl.select([field.name]).to_batches(max_chunksize=4096):
                        for val in batch.column(0).unique().to_pylist():
                            if val is not None:
                                hits = _check_value_leaks(str(val), f"{fname}.{field.name}")
                                if hits:
                                    g2_errors.extend(hits[:2])
                                    found_leak = True
                                    break
                        if found_leak:
                            break
    manifest_leaks = _check_value_leaks(manifest, "mirror_manifest.json")
    g2_errors.extend(manifest_leaks[:5])
    gates["gate_02_size_and_leak_guard"] = {"passed": not g2_errors, "errors": g2_errors}

    # Gate 3: ODCS source_trust & non-pooling.
    g3_errors: list[str] = []
    for tname in (CVR_FORENSICS_TABLE, ENR_BALLOT_MODE_TABLE):
        tbl = tables_by_name.get(tname)
        if tbl is None:
            continue
        g3_cols = (
            ["source_trust", "trust_lane", "reconciled_vs_official"]
            if tname == CVR_FORENSICS_TABLE
            else ["source_trust"]
        )
        missing_g3 = [c for c in g3_cols if c not in tbl.column_names]
        if missing_g3:
            g3_errors.append(f"{tname} missing required columns {missing_g3}")
            continue
        for idx, r in enumerate(iter_table_rows(tbl.select(g3_cols))):
            st = r["source_trust"]
            if st not in VALID_SOURCE_TRUST_VALUES:
                g3_errors.append(f"{tname} row {idx} invalid source_trust={st!r}")
                break
            if tname == CVR_FORENSICS_TABLE:
                expected_lane = _TRUST_TO_LANE.get(st)
                if r["trust_lane"] != expected_lane:
                    g3_errors.append(
                        f"{tname} row {idx} pooled trust_lane={r['trust_lane']!r} vs {st!r}"
                    )
                    break
                if st == "unverified_third_party_mirror" and r["reconciled_vs_official"]:
                    g3_errors.append(
                        f"{tname} row {idx} unverified mirror has reconciled_vs_official=True"
                    )
                    break
        if tname == CVR_FORENSICS_TABLE and "top_contest_name" in tbl.column_names:
            for idx, r in enumerate(iter_table_rows(tbl.select(["Year", "top_contest_name"]))):
                if int(r["Year"]) % 4 != 0 and is_us_presidential_contest(
                    str(r["top_contest_name"] or "")
                ):
                    g3_errors.append(
                        f"{tname} row {idx} impossible presidential Year={r['Year']} "
                        f"for top_contest_name={r['top_contest_name']!r}"
                    )
                    break
    gates["gate_03_trust_and_non_pooling"] = {"passed": not g3_errors, "errors": g3_errors}

    # Gate 4: Zero fake 0.0% residual fabrication.
    g4_errors: list[str] = []
    ftbl = tables_by_name.get(CVR_FORENSICS_TABLE)
    if ftbl is not None:
        g4_cols = [
            "residual_reporting_mode",
            "top_contest_residual_votes",
            "top_contest_residual_vote_rate",
            "all_contests_undervotes",
            "all_contests_overvotes",
            "all_contests_residual_votes",
            "all_contests_residual_vote_rate",
        ]
        missing_g4 = [c for c in g4_cols if c not in ftbl.column_names]
        if missing_g4:
            g4_errors.append(f"{CVR_FORENSICS_TABLE} missing required columns {missing_g4}")
        else:
            for idx, r in enumerate(iter_table_rows(ftbl.select(g4_cols))):
                mode = r["residual_reporting_mode"]
                if mode not in VALID_RESIDUAL_MODES:
                    g4_errors.append(f"row {idx} invalid residual_reporting_mode={mode!r}")
                    break
                if mode == "candidate_selections_only":
                    for col in (
                        "top_contest_residual_votes",
                        "top_contest_residual_vote_rate",
                        "all_contests_undervotes",
                        "all_contests_overvotes",
                        "all_contests_residual_votes",
                        "all_contests_residual_vote_rate",
                    ):
                        if r[col] is not None:
                            g4_errors.append(
                                f"row {idx} candidate_selections_only has non-null {col}"
                            )
                            break
                elif mode == "combined_residual_only":
                    for col in ("all_contests_undervotes", "all_contests_overvotes"):
                        if r[col] is not None:
                            g4_errors.append(f"row {idx} combined_residual_only has non-null {col}")
                            break
    gates["gate_04_no_fake_zero_residual"] = {"passed": not g4_errors, "errors": g4_errors}

    # Gate 5: RCV rank-1 conservation & multi-seat isolation.
    g5_errors: list[str] = []
    persisted_metrics = manifest.get("metrics")
    persisted_mask = (
        persisted_metrics.get("rcv_k11_masked") if isinstance(persisted_metrics, Mapping) else None
    )
    rcv_masked = build_metrics.get("rcv_k11_masked") or persisted_mask
    raw_votes = build_metrics.get("rcv_rank1_raw_votes")
    retained_votes = build_metrics.get("rcv_rank1_retained_votes")
    if type(raw_votes) is not int or type(retained_votes) is not int:
        g5_errors.append("RCV rank-1 conservation requires exact in-memory integer counts")
    elif raw_votes != retained_votes:
        message = "RCV rank-1 conservation mismatch"
        if not rcv_masked and _public_rcv_count(raw_votes) and _public_rcv_count(retained_votes):
            message += f": raw={raw_votes} vs retained={retained_votes}"
        g5_errors.append(message)
    if int(build_metrics.get("multiseat_violations", 0)) > 0:
        g5_errors.append(f"multiseat_violations={build_metrics.get('multiseat_violations')}")
    gates["gate_05_rcv_conservation_and_multiseat"] = {"passed": not g5_errors, "errors": g5_errors}

    # Gate 6: Two-sided k>=11 + multi-row complementary suppression.
    mtbl = tables_by_name.get(CVR_BALLOT_METHOD_TABLE)
    g6_errors = validate_gate_06_k11_and_complementary_suppression(mtbl, ftbl)
    if not isinstance(persisted_metrics, Mapping):
        g6_errors.append("Manifest metrics must be an object")
    else:
        if build_metrics.get("rcv_k11_masked") and persisted_mask is not True:
            g6_errors.append("Manifest omits or contradicts the RCV suppression flag")
        for key, value in persisted_metrics.items():
            if value is None or not isinstance(key, str):
                continue
            if not (key.startswith("rcv_rank1_") and key.endswith("_votes")):
                continue
            if rcv_masked or not _public_rcv_count(value):
                g6_errors.append("Manifest exposes masked or invalid RCV rank-1 vote counts")
                break
    gates["gate_06_k11_and_complementary_suppression"] = {
        "passed": not g6_errors,
        "errors": g6_errors,
    }

    # Gate 7: Reconciliation bounds & zero EAVS fanout.
    g7_errors: list[str] = []
    bench_metrics = build_metrics.get("benchmarks") or {}
    for dup_key in (
        "eavs_county_dups",
        "medsl_county_dups",
        "medsl_state_dups",
        "medsl_special_dups",
        "medsl_mixed_statewide_county_dups",
        "state_dups",
    ):
        if int(bench_metrics.get(dup_key, 0)) > 0:
            g7_errors.append(
                f"benchmark duplicate key detected: {dup_key}={bench_metrics[dup_key]}"
            )
    if int(build_metrics.get("benchmark_pre_join_rows", 0)) != int(
        build_metrics.get("benchmark_post_join_rows", 0)
    ):
        g7_errors.append(
            "benchmark join fanout: "
            f"pre={build_metrics.get('benchmark_pre_join_rows')} "
            f"vs post={build_metrics.get('benchmark_post_join_rows')}"
        )
    if ftbl is not None:
        g7_cols = [
            "reconciliation_grade",
            "top_contest_residual_vote_rate",
            "all_contests_residual_vote_rate",
            "top_contest_residual_votes",
            "all_contests_undervotes",
            "all_contests_overvotes",
            "all_contests_residual_votes",
            "reconciled_vs_official",
        ]
        missing_g7 = [c for c in g7_cols if c not in ftbl.column_names]
        if missing_g7:
            g7_errors.append(f"{CVR_FORENSICS_TABLE} missing required columns {missing_g7}")
        else:
            for idx, r in enumerate(iter_table_rows(ftbl.select(g7_cols))):
                grade = r["reconciliation_grade"]
                if grade in ("partial_cvr", "undercount_partial_masked", "overcount_quarantined"):
                    if r["top_contest_residual_vote_rate"] is not None:
                        g7_errors.append(
                            f"row {idx} grade={grade} leaks top_contest_residual_vote_rate"
                        )
                        break
                    if r["all_contests_residual_vote_rate"] is not None:
                        g7_errors.append(
                            f"row {idx} grade={grade} leaks all_contests_residual_vote_rate"
                        )
                        break
                if grade == "overcount_quarantined":
                    for col in (
                        "top_contest_residual_votes",
                        "all_contests_undervotes",
                        "all_contests_overvotes",
                        "all_contests_residual_votes",
                    ):
                        if r[col] is not None:
                            g7_errors.append(f"row {idx} overcount_quarantined leaks {col}")
                            break
                    if r["reconciled_vs_official"]:
                        g7_errors.append(f"row {idx} overcount_quarantined marked reconciled")
                        break
    gates["gate_07_reconciliation_and_no_eavs_fanout"] = {
        "passed": not g7_errors,
        "errors": g7_errors,
    }

    # Gate 8: ENR no-double-count & precinct reporting consistency.
    g8_errors: list[str] = []
    if int(build_metrics.get("summary_rows_retained", 0)) > 0:
        g8_errors.append(f"ENR retained is_summary rows: {build_metrics['summary_rows_retained']}")
    if int(build_metrics.get("coexisting_total_and_split_count", 0)) > 0:
        g8_errors.append(
            "ENR TOTAL coexists with split modes: "
            f"{build_metrics['coexisting_total_and_split_count']}"
        )
    if int(build_metrics.get("fusion_party_double_count_violations", 0)) > 0:
        g8_errors.append(
            "ENR fusion party double-count violations: "
            f"{build_metrics['fusion_party_double_count_violations']}"
        )
    etbl = tables_by_name.get(ENR_BALLOT_MODE_TABLE)
    if etbl is not None:
        flag_col = _resolve_enr_reporting_column(
            etbl.column_names,
            allow_legacy_reporting_columns=allow_legacy_reporting_columns,
        )
        g8_cols = [
            "precincts_participating",
            "precincts_reported",
            flag_col or ENR_ALL_PRECINCTS_REPORTED_COL,
        ]
        missing_g8 = [c for c in g8_cols if c not in etbl.column_names]
        if flag_col is None or missing_g8:
            g8_errors.append(
                f"{ENR_BALLOT_MODE_TABLE} missing or conflicting reporting columns "
                f"{missing_g8 or [ENR_ALL_PRECINCTS_REPORTED_COL]}"
            )
        else:
            for idx, r in enumerate(iter_table_rows(etbl.select(g8_cols))):
                pp = r["precincts_participating"]
                pr = r["precincts_reported"]
                all_reported = bool(r[flag_col])
                expected_reported = (
                    pp is not None and int(pp) > 0 and pr is not None and int(pr) >= int(pp)
                )
                if all_reported != expected_reported:
                    g8_errors.append(
                        f"ENR row {idx} bad {flag_col}={all_reported} for pp={pp}, pr={pr}"
                    )
                    break
    gates["gate_08_enr_no_double_count_and_cert"] = {
        "passed": not g8_errors,
        "errors": g8_errors,
    }

    # Gate 9: Private-enclave & Nationscape/layout-tables zero leakage.
    g9_errors = validate_gate_09_private_enclave_and_nationscape(build_metrics)
    gates["gate_09_private_enclave_and_nationscape_exclusion"] = {
        "passed": not g9_errors,
        "errors": g9_errors,
    }

    # Gate 10: Determinism contract & MIRROR_KEY_RE compliance.
    g10_errors: list[str] = []
    if len(entries_by_name) != len(TABLE_SPECS):
        g10_errors.append(f"manifest artifact count {len(entries_by_name)} != {len(TABLE_SPECS)}")
    for tname, fname, _, _ in TABLE_SPECS:
        ent = entries_by_name.get(tname)
        if not ent:
            g10_errors.append(f"manifest missing entry for {tname}")
            continue
        mkey = str(ent.get("mirror_key") or "")
        if not MIRROR_KEY_RE.fullmatch(mkey):
            g10_errors.append(f"invalid mirror_key {mkey!r}")
        pq_path = stage_dir / fname
        if pq_path.is_file():
            sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
            if (
                ent.get("sha256") != sha_hex
                or ent.get("md5") != md5_hex
                or ent.get("size_bytes") != size_bytes
            ):
                g10_errors.append(f"manifest hash/size mismatch for {fname}")
            if mkey != f"raw/dad_data_mirrors/{sha_hex}/{fname}":
                g10_errors.append(f"mirror_key mismatch for {fname}: {mkey!r}")
    if build_metrics.get("determinism_mismatches"):
        g10_errors.append(f"determinism mismatches: {build_metrics['determinism_mismatches']}")
    gates["gate_10_determinism_and_mirror_key_re"] = {
        "passed": not g10_errors,
        "errors": g10_errors,
    }

    failed = [name for name, res in gates.items() if not res["passed"]]
    if failed:
        raise RollupGateError(f"Fail-closed gates failed: {', '.join(failed)}", gates)
    return gates
