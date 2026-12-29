"""Per-file heterogeneous Silver validation and curated SQLite ODCS quality gate.

Dependency tier: PyArrow + DuckDB + DDK + ``pii_policy``; zero R2 network side effects.
Avoids cross-file ``pa.unify_schemas()`` on heterogeneous families (``tabular``, ``excel``,
``tar_bundle``) where hundreds of unrelated schemas cannot be unified without crashing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
import fnmatch
import importlib
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from r2_silver_intake.intake.path_safety import is_safe_dir, safe_files
from r2_silver_intake.intake.pii_policy import classify_pii_columns
from r2_silver_intake.intake.silver_odcs_gate import (
    CONTRACTS_DIR,
    DEFAULT_CLI_TIMEOUT_SECONDS,
    DEFAULT_MAX_TEMP_DIRECTORY_SIZE,
    DEFAULT_MEMORY_LIMIT,
    DEFAULT_THREADS,
    SilverFamilyTarget,
    _build_ddk_catalog_documents,
    _execute_duckdb_batch,
    _fail,
    _merged_column_types,
    _parse_size_bytes,
    _sanitize,
    _score_rule_rows,
    _verify_ddk_catalog_conformance,
)

HETEROGENEOUS_SILVER_FAMILIES: tuple[str, ...] = ("tabular", "excel", "tar_bundle")

SQLITE_EVID_TARGET = SilverFamilyTarget(
    family="sqlite_evid",
    target_id="silver_sqlite_evid",
    alias="silver-sqlite-evid",
    contract_filename="silver_sqlite_evid.odcs.json",
    table_name="silver_sqlite_evid",
    subdir="tabular",
    file_glob="chunk_fl_evid_checkins_agg.parquet",
)

SQLITE_ENVELOPE_GLOBS: tuple[str, ...] = (
    "chunk_fl_evid_*.parquet",
    "chunk_sqlite_*.parquet",
    "sqlite_*.parquet",
)

CURATED_SILVER_TARGETS: tuple[SilverFamilyTarget, ...] = (SQLITE_EVID_TARGET,)
CURATED_SILVER_FAMILIES: tuple[str, ...] = ("sqlite_evid",)

# Accepted provenance column pairs emitted by Silver adapters (standard, archive tabular, bundle).
_PROVENANCE_KEY_PAIRS: tuple[tuple[str, str], ...] = (
    ("source_r2_key", "source_sha256"),
    ("_source_r2_key", "_source_sha256"),
    ("source_bundle_key", "source_r2_key"),
)


@dataclass(frozen=True)
class HeterogeneousFileResult:
    """Validation outcome for one Parquet file inside a heterogeneous Silver family."""

    family: str
    filename: str
    verdict: str
    row_count: int
    col_count: int
    provenance_cols: tuple[str, ...]
    failures: tuple[dict[str, Any], ...]


def load_curated_silver_contracts(
    contracts_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load curated ODCS v3.2.0 Silver contracts (e.g., ``silver_sqlite_evid.odcs.json``)."""
    root = Path(contracts_dir) if contracts_dir is not None else CONTRACTS_DIR
    loaded: dict[str, dict[str, Any]] = {}
    for target in CURATED_SILVER_TARGETS:
        if target.contract_filename in loaded:
            continue
        path = root / target.contract_filename
        if not path.is_file():
            raise FileNotFoundError(f"Missing curated Silver ODCS contract: {path.name}")
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError(f"Curated contract {path.name} must be a JSON object.")
        loaded[target.contract_filename] = doc
    return loaded


def _resolve_silver_root(silver_v1_root: Path | str) -> Path:
    root = Path(silver_v1_root).absolute()
    nested = root / "silver" / "v1"
    probe_dirs = (*HETEROGENEOUS_SILVER_FAMILIES, "enr", "cvr_canonical", "geojson", "derived")
    if any(is_safe_dir(root / d) for d in probe_dirs):
        return root
    return nested if is_safe_dir(nested) else root


def _detect_provenance_columns(col_names: Sequence[str]) -> tuple[str, ...]:
    col_set = set(col_names)
    for pair in _PROVENANCE_KEY_PAIRS:
        if all(c in col_set for c in pair):
            return pair
    return ()


def _first_non_null_str(pf: pq.ParquetFile, col: str) -> str:
    if pf.metadata.num_rows == 0 or pf.metadata.num_row_groups == 0:
        return ""
    tbl = pf.read_row_group(0, columns=[col])
    for batch in tbl.to_batches(max_chunksize=1024):
        arr = batch.column(0)
        for val in arr.slice(0, min(len(arr), 16)).to_pylist():
            if val is not None and str(val).strip():
                return str(val).strip()
    return ""


def _count_null_or_blank_strings(pf: pq.ParquetFile, col: str) -> int:
    """Count NULL or whitespace-only rows in ``col`` using columnar Arrow compute."""
    bad = 0
    for batch in pf.iter_batches(batch_size=65536, columns=[col]):
        arr = batch.column(0)
        bad += int(arr.null_count)
        if arr.null_count < len(arr):
            str_arr = (
                arr
                if pa.types.is_string(arr.type) or pa.types.is_large_string(arr.type)
                else pc.cast(arr, pa.string())
            )
            trimmed = pc.utf8_trim_whitespace(str_arr)
            empty_mask = pc.equal(trimmed, "")
            empty_cnt = pc.sum(empty_mask).as_py()
            if empty_cnt:
                bad += int(empty_cnt)
    return bad


def validate_single_silver_parquet(
    path: Path,
    *,
    family: str,
    check_provenance: bool = True,
    r2_key_override: str | None = None,
) -> HeterogeneousFileResult:
    """Validate one Parquet file independently without unifying schemas across siblings."""
    fname = path.name
    failures: list[dict[str, Any]] = []
    try:
        pf = pq.ParquetFile(path)
        schema = pf.schema_arrow
        row_count = int(pf.metadata.num_rows)
    except (pa.ArrowInvalid, OSError, ValueError) as exc:
        failures.append(
            _fail(
                family,
                fname,
                "hetero:parquet-readable",
                "readability",
                1,
                0,
                f"{fname} is not valid readable Parquet: {exc}",
            )
        )
        return HeterogeneousFileResult(
            family=family,
            filename=fname,
            verdict="FAIL",
            row_count=0,
            col_count=0,
            provenance_cols=(),
            failures=tuple(failures),
        )

    col_names = list(schema.names)
    if not col_names:
        failures.append(
            _fail(
                family,
                fname,
                "hetero:non-empty-schema",
                "schema",
                1,
                0,
                f"{fname} has zero columns.",
            )
        )

    # 1. Per-file case-collision check (DuckDB treats differently cased names as colliding).
    seen_lower: dict[str, str] = {}
    for name in col_names:
        low = name.lower()
        if low in seen_lower and seen_lower[low] != name:
            failures.append(
                _fail(
                    family,
                    fname,
                    "hetero:no-case-collision",
                    "schema",
                    1,
                    0,
                    f"{fname} has case-colliding columns {seen_lower[low]!r} and {name!r}.",
                )
            )
        else:
            seen_lower[low] = name

    # 2. Provenance / lineage presence and non-null check.
    prov_cols = _detect_provenance_columns(col_names)
    effective_r2_key = r2_key_override or ""
    if prov_cols:
        if not effective_r2_key:
            key_col = next((c for c in prov_cols if "r2_key" in c), prov_cols[0])
            effective_r2_key = _first_non_null_str(pf, key_col)
        if check_provenance and row_count > 0:
            for pcol in prov_cols:
                bad_cnt = _count_null_or_blank_strings(pf, pcol)
                if bad_cnt > 0:
                    failures.append(
                        _fail(
                            family,
                            fname,
                            f"hetero:non-null-{pcol}",
                            "provenance",
                            bad_cnt,
                            0,
                            f"{fname} has {bad_cnt} NULL or blank value(s) in {pcol!r}.",
                        )
                    )
    elif check_provenance:
        failures.append(
            _fail(
                family,
                fname,
                "hetero:provenance-columns-present",
                "provenance",
                1,
                0,
                f"{fname} lacks required provenance columns "
                "(expected source_r2_key+source_sha256, _source_r2_key+_source_sha256, "
                "or source_bundle_key+source_r2_key).",
            )
        )

    # 3. Fail-closed PII check via pii_policy.py (pure-PII Ring-0 check: license_gate=False).
    pii_r2_key = effective_r2_key or f"silver/v1/{family}/{fname}"
    policy = classify_pii_columns(
        col_names,
        r2_key=pii_r2_key,
        source_group=family,
        enforce_license_gate=False,
    )
    if not policy["admissible"]:
        real_pii = list(policy.get("real_pii_cols") or ())
        failures.append(
            _fail(
                family,
                fname,
                "hetero:zero-pii-columns",
                "privacy",
                max(1, len(real_pii)),
                0,
                f"{fname} failed pii_policy gate ({policy.get('reason')}): "
                f"real_pii_cols={real_pii}",
            )
        )

    return HeterogeneousFileResult(
        family=family,
        filename=fname,
        verdict="PASS" if not failures else "FAIL",
        row_count=row_count,
        col_count=len(col_names),
        provenance_cols=prov_cols,
        failures=tuple(failures),
    )


def validate_heterogeneous_silver_families(
    silver_v1_root: Path | str,
    *,
    families: Sequence[str] = HETEROGENEOUS_SILVER_FAMILIES,
    check_provenance: bool = True,
    file_globs: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Validate heterogeneous Silver families per file (never calls ``pa.unify_schemas``)."""
    unknown = sorted(set(families) - set(HETEROGENEOUS_SILVER_FAMILIES))
    if unknown:
        raise ValueError(
            f"Unknown heterogeneous Silver family filter(s): {unknown} "
            f"(valid: {list(HETEROGENEOUS_SILVER_FAMILIES)})"
        )
    root = _resolve_silver_root(silver_v1_root)
    family_reports: dict[str, dict[str, Any]] = {}
    all_failures: list[dict[str, Any]] = []
    total_files = 0
    passed_files = 0

    for fam in families:
        raw_files = [
            p
            for p in safe_files(root / fam, recursive=False, missing_ok=True)
            if not p.name.startswith("_") and p.suffix == ".parquet"
        ]
        if file_globs and fam in file_globs:
            patterns = tuple(file_globs[fam])
            raw_files = [
                p for p in raw_files if any(fnmatch.fnmatch(p.name, pat) for pat in patterns)
            ]
        file_results: list[dict[str, Any]] = []
        fam_failures: list[dict[str, Any]] = []
        fam_passed = 0
        for p in sorted(raw_files):
            res = validate_single_silver_parquet(p, family=fam, check_provenance=check_provenance)
            total_files += 1
            if res.verdict == "PASS":
                fam_passed += 1
                passed_files += 1
            fam_failures.extend(res.failures)
            all_failures.extend(res.failures)
            file_results.append(
                {
                    "file": f"{fam}/{res.filename}",
                    "verdict": res.verdict,
                    "row_count": res.row_count,
                    "col_count": res.col_count,
                    "provenance_cols": list(res.provenance_cols),
                    "failure_count": len(res.failures),
                }
            )
        family_reports[fam] = {
            "verdict": ("FAIL" if fam_failures else ("PASS" if file_results else "SKIPPED")),
            "files_checked": len(file_results),
            "files_passed": fam_passed,
            "files_failed": len(file_results) - fam_passed,
            "files": file_results,
            "failures": fam_failures,
        }

    return {
        "verdict": "PASS" if not all_failures else "FAIL",
        "files_checked": total_files,
        "files_passed": passed_files,
        "files_failed": total_files - passed_files,
        "families": family_reports,
        "failures": all_failures,
    }


def _match_sqlite_envelope_files(root: Path) -> tuple[list[Path], list[Path]]:
    """Split tabular/ SQLite outputs into EViD ODCS agg files vs general sqlite envelope files."""
    tabular_files = [
        p
        for p in safe_files(root / "tabular", recursive=False, missing_ok=True)
        if not p.name.startswith("_") and p.suffix == ".parquet"
    ]
    evid_agg: list[Path] = []
    other_sqlite: list[Path] = []
    for p in sorted(tabular_files):
        if fnmatch.fnmatch(p.name, "chunk_fl_evid_checkins_agg.parquet") or fnmatch.fnmatch(
            p.name, "chunk_sqlite_*_agg.parquet"
        ):
            evid_agg.append(p)
        elif any(fnmatch.fnmatch(p.name, pat) for pat in SQLITE_ENVELOPE_GLOBS):
            other_sqlite.append(p)
    return evid_agg, other_sqlite


def run_curated_silver_odcs_gate(
    silver_v1_root: Path | str,
    *,
    engine: str = "auto",
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = DEFAULT_THREADS,
    max_temp_directory_size: str = DEFAULT_MAX_TEMP_DIRECTORY_SIZE,
    timeout: float = DEFAULT_CLI_TIMEOUT_SECONDS,
    include_sqlite_evid: bool = True,
    include_heterogeneous: bool = True,
    heterogeneous_families: Sequence[str] = HETEROGENEOUS_SILVER_FAMILIES,
    check_provenance: bool = True,
    require_sqlite_evid: bool = False,
    contracts_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate curated ``silver_sqlite_evid`` ODCS rules and per-file heterogeneous families."""
    root = _resolve_silver_root(silver_v1_root)
    all_failures: list[dict[str, Any]] = []
    sqlite_report: dict[str, Any] = {
        "verdict": "SKIPPED",
        "contract": SQLITE_EVID_TARGET.contract_filename,
        "odcs_files": [],
        "envelope_files": [],
        "total_rule_count": 0,
        "passed_rule_count": 0,
        "failed_rule_count": 0,
        "unmapped_rule_count": 0,
        "checks": [],
    }
    conformance: dict[str, Any] = {"available": False, "decision": "skipped"}

    if include_sqlite_evid:
        runner = importlib.import_module("ddk.odcs_sql_runner")
        counters = importlib.import_module("ddk.odcs_sql_counters")
        resources = runner.QualityResources(
            engineMemoryBytes=_parse_size_bytes(memory_limit),
            scratchBytes=_parse_size_bytes(max_temp_directory_size),
            readTimeoutSeconds=float(timeout),
        )
        contracts = load_curated_silver_contracts(contracts_dir=contracts_dir)
        conformance = _verify_ddk_catalog_conformance(contracts, CURATED_SILVER_TARGETS)
        if conformance["decision"] != "passed":
            all_failures.append(
                _fail(
                    "sqlite_evid",
                    "catalog",
                    "ddk:conformance",
                    "conformance",
                    len(conformance["missing_catalog_check_ids"])
                    + int(conformance["non_passed_check_count"]),
                    0,
                    "DDK catalog conformance failed for silver_sqlite_evid.",
                )
            )
        engine_name = runner._resolve_engine(engine)
        dialect = runner._dialect_for_engine(engine_name)
        evid_agg_paths, other_sqlite_paths = _match_sqlite_envelope_files(root)

        if evid_agg_paths:
            col_types = _merged_column_types(
                evid_agg_paths,
                table_name=SQLITE_EVID_TARGET.table_name,
                engine_name=engine_name,
            )
            compiled = runner.compile_contract_quality_counters(
                contracts[SQLITE_EVID_TARGET.contract_filename],
                table_name=SQLITE_EVID_TARGET.table_name,
                table_schema=None,
                dialect=dialect,
                column_types=col_types,
            )
            unmapped = list(compiled.get("unmapped") or ())
            sqlite_report["unmapped_rule_count"] = len(unmapped)
            for item in unmapped:
                all_failures.append(
                    _fail(
                        "sqlite_evid",
                        SQLITE_EVID_TARGET.table_name,
                        str(item.get("id") or ""),
                        "unmapped",
                        None,
                        0,
                        str(item.get("reason") or "Unmapped ODCS rule."),
                    )
                )
            if engine_name == "docspec":
                ds = runner.evaluate_parquet_quality(
                    evid_agg_paths,
                    contracts[SQLITE_EVID_TARGET.contract_filename],
                    engine="docspec",
                    table_name=SQLITE_EVID_TARGET.table_name,
                    resources=resources,
                    threads=threads,
                )["datasets"][0]
                checks = [
                    {
                        "id": str(r["id"]),
                        "table": SQLITE_EVID_TARGET.table_name,
                        "kind": str(r.get("kind") or "rule"),
                        "status": "PASS" if r.get("status") == "passed" else "FAIL",
                        "failure_count": r["observed"] if type(r.get("observed")) is int else None,
                        "must_be": r.get("must_be", 0),
                        "reason": _sanitize(str(r.get("reason") or "")),
                    }
                    for r in ds["results"]
                ]
                miss: list[str] = []
            else:
                exec_rows = _execute_duckdb_batch(
                    [(SQLITE_EVID_TARGET, evid_agg_paths, compiled)],
                    engine_name=engine_name,
                    resources=resources,
                    threads=threads,
                    runner=runner,
                    counters=counters,
                )
                checks, miss = _score_rule_rows(
                    SQLITE_EVID_TARGET,
                    compiled,
                    exec_rows[SQLITE_EVID_TARGET.target_id],
                    runner,
                    counters.counted,
                )
            failed_checks = [c for c in checks if c["status"] != "PASS"]
            for fc in failed_checks:
                all_failures.append(
                    _fail(
                        "sqlite_evid",
                        SQLITE_EVID_TARGET.table_name,
                        fc["id"],
                        fc["kind"],
                        fc["failure_count"],
                        fc["must_be"],
                        fc["reason"],
                    )
                )
            sqlite_report["odcs_files"] = [f"tabular/{p.name}" for p in evid_agg_paths]
            sqlite_report["checks"] = checks
            sqlite_report["total_rule_count"] = len(checks)
            sqlite_report["passed_rule_count"] = len(checks) - len(failed_checks)
            sqlite_report["failed_rule_count"] = len(failed_checks) + len(miss)
            if miss:
                all_failures.append(
                    _fail(
                        "sqlite_evid",
                        SQLITE_EVID_TARGET.table_name,
                        "sqlite_evid:missing-rules",
                        "coverage",
                        len(miss),
                        0,
                        f"Missing ODCS rule results: {miss}",
                    )
                )
        elif require_sqlite_evid:
            sqlite_report["failed_rule_count"] += 1
            all_failures.append(
                _fail(
                    "sqlite_evid",
                    SQLITE_EVID_TARGET.table_name,
                    "silver_sqlite_evid:missing-parquet-files",
                    "coverage",
                    1,
                    0,
                    "No Parquet files matched silver_sqlite_evid.",
                )
            )

        # Validate remaining sqlite_*.parquet / chunk_fl_evid_*.parquet envelopes per file.
        env_failures = 0
        for p in other_sqlite_paths:
            res = validate_single_silver_parquet(
                p, family="tabular", check_provenance=check_provenance
            )
            sqlite_report["envelope_files"].append(f"tabular/{p.name}")
            if res.failures:
                env_failures += len(res.failures)
                all_failures.extend(res.failures)
        sqlite_report["failed_rule_count"] += env_failures
        has_sqlite_files = bool(evid_agg_paths or other_sqlite_paths)
        sqlite_report["verdict"] = (
            "FAIL"
            if sqlite_report["failed_rule_count"] > 0 or sqlite_report["unmapped_rule_count"] > 0
            else ("PASS" if has_sqlite_files else "SKIPPED")
        )

    hetero_report: dict[str, Any] = {
        "verdict": "SKIPPED",
        "files_checked": 0,
        "files_passed": 0,
        "files_failed": 0,
        "families": {},
        "failures": [],
    }
    if include_heterogeneous and heterogeneous_families:
        hetero_report = validate_heterogeneous_silver_families(
            root,
            families=heterogeneous_families,
            check_provenance=check_provenance,
        )
        all_failures.extend(hetero_report["failures"])

    return {
        "verdict": "PASS" if not all_failures else "FAIL",
        "generated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ddk_conformance": conformance,
        "sqlite_evid": sqlite_report,
        "heterogeneous": hetero_report,
        "failures": all_failures,
    }


__all__ = [
    "CURATED_SILVER_FAMILIES",
    "CURATED_SILVER_TARGETS",
    "HETEROGENEOUS_SILVER_FAMILIES",
    "SQLITE_ENVELOPE_GLOBS",
    "SQLITE_EVID_TARGET",
    "HeterogeneousFileResult",
    "_build_ddk_catalog_documents",
    "load_curated_silver_contracts",
    "run_curated_silver_odcs_gate",
    "validate_heterogeneous_silver_families",
    "validate_single_silver_parquet",
]
