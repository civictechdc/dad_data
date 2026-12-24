"""DRY Silver ODCS v3.2.0 & DDK SQL counter quality gate for canonical Silver families.

Compiles the four canonical Silver ODCS v3.2.0 contracts under ``companions/intake/contracts/``
strictly through ``companions.ddk_quality.compile_contract_quality_counters`` (backed by
``ddk.odcs_sql_counters.compile_odcs_quality_counters`` with zero duplicated SQL compiler
logic), executes all compiled zero-counters over ``read_parquet([...], union_by_name=true)``
temp views in DuckDB (or DocSpec), and verifies catalog conformance via
``ddk.conformance.missing_catalog_check_ids`` when ``ddk`` is importable.

Keep ``ddk`` and ``duckdb`` optional/lazy-imported via ``importlib.import_module`` so packaged
``companions`` stays strictly within its 8-dependency runtime allowlist.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

from loguru import logger

from r2_silver_intake.ddk_quality import (
    _DEFAULT_CLI_TIMEOUT_SECONDS,
    _DEFAULT_MAX_TEMP_DIRECTORY_SIZE,
    _DEFAULT_THREADS,
    _DUCKDB_COMPAT_MACROS,
    _SUPPORTED_ENGINES,
    _duckdb_cli_run_tagged_batch,
    _duckdb_session_pragmas,
    _quote_sql_ident,
    _quote_sql_string,
    _resolve_engine,
    compile_contract_quality_counters,
    evaluate_parquet_quality,
)
from r2_silver_intake.io_utils import write_text_atomic

CONTRACTS_DIR: Path = Path(__file__).resolve().parent / "contracts"
DEFAULT_MEMORY_LIMIT: str = "1GB"

_PRIVATE_HOST_PATH_RE = re.compile(
    r"(?:/(?:Users|home|private/tmp|private/var)/[^\s\"'<>]+|~/(?:[^\s\"'<>]+))"
)


@dataclass(frozen=True)
class SilverFamilyTarget:
    """Declarative binding from a Silver directory glob to an ODCS contract schema object."""

    family: str
    target_id: str
    alias: str
    contract_filename: str
    table_name: str
    subdir: str
    file_glob: str


SILVER_FAMILY_TARGETS: tuple[SilverFamilyTarget, ...] = (
    SilverFamilyTarget(
        family="enr",
        target_id="silver_enr",
        alias="silver-enr",
        contract_filename="silver_enr.odcs.json",
        table_name="silver_enr",
        subdir="enr",
        file_glob="*.parquet",
    ),
    SilverFamilyTarget(
        family="cvr_canonical",
        target_id="silver_cvr_canonical",
        alias="silver-cvr-canonical",
        contract_filename="silver_cvr_canonical.odcs.json",
        table_name="silver_cvr_canonical",
        subdir="cvr_canonical",
        file_glob="*.parquet",
    ),
    SilverFamilyTarget(
        family="geojson",
        target_id="silver_geojson",
        alias="silver-geojson",
        contract_filename="silver_geojson.odcs.json",
        table_name="silver_geojson",
        subdir="geojson",
        file_glob="*.parquet",
    ),
    SilverFamilyTarget(
        family="pdf_reports",
        target_id="silver_pdf_document_summary",
        alias="silver-pdf-document-summary",
        contract_filename="silver_pdf_reports.odcs.json",
        table_name="silver_pdf_document_summary",
        subdir="pdf_reports",
        file_glob="*summary*.parquet",
    ),
    SilverFamilyTarget(
        family="pdf_reports",
        target_id="silver_pdf_table_rows",
        alias="silver-pdf-table-rows",
        contract_filename="silver_pdf_reports.odcs.json",
        table_name="silver_pdf_table_rows",
        subdir="pdf_reports",
        file_glob="*tables*.parquet",
    ),
)

SILVER_FAMILIES: tuple[str, ...] = ("enr", "cvr_canonical", "geojson", "pdf_reports")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_text(value: str) -> str:
    """Strip any local host filesystem paths before emitting receipt text."""
    return _PRIVATE_HOST_PATH_RE.sub("<REDACTED_LOCAL_PATH>", value)


def load_silver_contracts(contracts_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load the 4 canonical Silver ODCS v3.2.0 contracts keyed by filename."""
    root = Path(contracts_dir) if contracts_dir is not None else CONTRACTS_DIR
    loaded: dict[str, dict[str, Any]] = {}
    for target in SILVER_FAMILY_TARGETS:
        if target.contract_filename in loaded:
            continue
        contract_path = root / target.contract_filename
        if not contract_path.is_file():
            raise FileNotFoundError(f"Missing Silver ODCS contract: {target.contract_filename}")
        doc = json.loads(contract_path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError(f"Contract {target.contract_filename} must be a JSON object.")
        loaded[target.contract_filename] = doc
    return loaded


def _resolve_silver_v1_root(silver_v1_root: Path | str) -> Path:
    """Resolve ``silver_v1_root`` directly, or accept a staging root containing ``silver/v1``."""
    root = Path(silver_v1_root).resolve()
    if any((root / fam).is_dir() for fam in SILVER_FAMILIES):
        return root
    nested = root / "silver" / "v1"
    if nested.is_dir():
        return nested
    return root


def _read_parquet_union_sql(paths: Sequence[Path]) -> str:
    """Build a DuckDB ``read_parquet`` table function using ``union_by_name=true``."""
    if len(paths) == 1:
        return f"read_parquet({_quote_sql_string(str(paths[0]))}, hive_partitioning=false)"
    items = ", ".join(_quote_sql_string(str(p)) for p in paths)
    return f"read_parquet([{items}], union_by_name=true, hive_partitioning=false)"


def _verify_ddk_catalog_conformance(
    contracts: Mapping[str, dict[str, Any]],
    targets: Sequence[SilverFamilyTarget],
) -> dict[str, Any]:
    """Validate Silver ODCS contracts via ``ddk.core`` and ``ddk.conformance`` when available."""
    try:
        conformance_mod = importlib.import_module("ddk.conformance")
    except ImportError:
        return {
            "available": False,
            "decision": "skipped",
            "missing_catalog_check_ids": [],
            "non_passed_check_count": 0,
            "non_passed_checks": [],
        }

    try:
        core_mod = importlib.import_module("ddk.core")
    except ImportError:
        core_mod = None

    artifacts: dict[str, Any] = {}
    ports: list[dict[str, str]] = []
    output_ports: list[dict[str, str]] = []
    for target in targets:
        contract = contracts[target.contract_filename]
        artifacts[target.alias] = {
            "kind": "dataset",
            "catalogId": f"urn:eavs-clc:silver:dataset:{target.alias}",
            "path": target.contract_filename,
            "object": target.table_name,
            "role": "derived",
            "origin": "rule",
        }
        ports.append(
            {
                "product": "silver-canonical-intake",
                "port": target.alias,
                "direction": "output",
                "version": "1.0.0",
                "dataset": target.alias,
            }
        )
        output_ports.append(
            {
                "name": target.alias,
                "version": "1.0.0",
                "contractId": str(contract.get("id") or f"urn:eavs-clc:odcs:{target.target_id}"),
            }
        )

    product_doc = {
        "apiVersion": "v1.1.0",
        "kind": "DataProduct",
        "id": "urn:eavs-clc:silver:product:canonical-intake",
        "version": "1.0.0",
        "name": "Silver Canonical Intake Product",
        "status": "active",
        "description": {
            "purpose": "DDK conformance envelope for the 4 fixed-schema Silver ODCS contracts."
        },
        "team": {
            "name": "eavs_clc maintainers",
            "members": [{"username": "eavs-clc-maintainers", "role": "owner"}],
        },
        "outputPorts": output_ports,
    }
    artifacts["silver-canonical-intake"] = {
        "kind": "product",
        "path": "silver_canonical_intake.odps.json",
    }
    project_doc = {
        "specVersion": "0.1",
        "kind": "project",
        "id": "urn:eavs-clc:silver:project:canonical-intake",
        "version": "1.0.0",
        "imports": {},
        "requiredChecks": ["core.documents", "core.references", "core.datasets", "core.policies"],
        "catalog": {
            "id": "urn:eavs-clc:silver:catalog:canonical-intake",
            "ports": ports,
            "relationships": [],
        },
        "artifacts": artifacts,
    }

    if core_mod is None:
        # Fallback when only ddk.conformance is importable without ddk.core.
        synthetic_checks = [
            {"id": f"core.documents/DDK-SYNTAX-002/{alias}", "status": "passed"}
            for alias in sorted(artifacts)
        ]
        missing = sorted(conformance_mod.missing_catalog_check_ids(project_doc, synthetic_checks))
        return {
            "available": True,
            "decision": "passed" if not missing else "failed",
            "missing_catalog_check_ids": missing,
            "non_passed_check_count": 0,
            "non_passed_checks": [],
        }

    with tempfile.TemporaryDirectory(prefix="eavs_silver_ddk_conf_") as tmp:
        tmp_dir = Path(tmp)
        for fname, doc in contracts.items():
            (tmp_dir / fname).write_text(json.dumps(doc), encoding="utf-8")
        (tmp_dir / "silver_canonical_intake.odps.json").write_text(
            json.dumps(product_doc), encoding="utf-8"
        )
        project_path = tmp_dir / "project.ddk.json"
        project_path.write_text(json.dumps(project_doc), encoding="utf-8")
        report = core_mod.check_project(project_path)

    missing = sorted(conformance_mod.missing_catalog_check_ids(project_doc, report))
    non_passed = [
        {
            "id": str(c.get("id") or ""),
            "status": str(c.get("status") or ""),
        }
        for c in (report.get("checks") or ())
        if isinstance(c, Mapping) and c.get("status") != "passed"
    ]
    op_errors = list(report.get("operationalErrors") or ())
    passed = report.get("decision") == "passed" and not missing and not non_passed and not op_errors
    return {
        "available": True,
        "decision": "passed" if passed else "failed",
        "missing_catalog_check_ids": missing,
        "non_passed_check_count": len(non_passed) + len(op_errors),
        "non_passed_checks": non_passed[:20],
    }


def _evaluate_rule_rows(
    target: SilverFamilyTarget,
    compiled: Mapping[str, Any],
    query_rows: Mapping[str, list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Score compiled ODCS counter rows fail-closed and verify 100% rule execution coverage."""
    checks: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    executed_ids: set[str] = set()
    expected_ids = {str(rule["id"]) for rule in (compiled.get("rules") or ())}

    for rule in compiled.get("rules") or ():
        rid = str(rule["id"])
        q_name = str(rule["query"])
        col_name = rule.get("column")
        must_be = rule.get("mustBe", 0)
        kind = str(rule.get("kind") or "rule")
        rows = query_rows.get(q_name)

        status: str
        observed: Any = None
        reason: str
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
            status = "FAIL"
            reason = f"Query {q_name!r} did not return a single counter row."
        else:
            row = rows[0]
            if col_name is not None:
                if col_name not in row:
                    status = "FAIL"
                    reason = f"Query {q_name!r} omitted counter column {col_name!r}."
                else:
                    observed = row[col_name]
                    if type(observed) is not int:
                        status = "FAIL"
                        reason = f"Counter {rid!r} returned non-integer value {observed!r}."
                    elif observed == must_be:
                        status = "PASS"
                        reason = f"Observed {observed} (expected {must_be})."
                    else:
                        status = "FAIL"
                        reason = f"Observed {observed} violation(s) (expected {must_be})."
            else:
                if rid in row:
                    observed = row[rid]
                elif len(row) == 1:
                    observed = next(iter(row.values()))
                else:
                    observed = None
                if type(observed) is not int:
                    status = "FAIL"
                    reason = f"Standalone counter {rid!r} returned non-integer value {observed!r}."
                elif observed == must_be:
                    status = "PASS"
                    reason = f"Observed {observed} (expected {must_be})."
                else:
                    status = "FAIL"
                    reason = f"Observed {observed} violation(s) (expected {must_be})."

        executed_ids.add(rid)
        check_entry = {
            "id": rid,
            "table": target.table_name,
            "kind": kind,
            "status": status,
            "failure_count": observed if type(observed) is int else None,
            "must_be": must_be,
            "reason": _sanitize_text(reason),
        }
        checks.append(check_entry)
        if status != "PASS":
            failures.append(
                {
                    "family": target.family,
                    "table": target.table_name,
                    "check_id": rid,
                    "kind": kind,
                    "failure_count": observed if type(observed) is int else None,
                    "must_be": must_be,
                    "reason": _sanitize_text(reason),
                }
            )

    missing_rule_ids = sorted(expected_ids - executed_ids)
    return checks, failures, missing_rule_ids


def _execute_targets_batch(
    active_runs: Sequence[tuple[SilverFamilyTarget, list[Path], Mapping[str, Any]]],
    *,
    engine_name: str,
    memory_limit: str,
    threads: int,
    max_temp_directory_size: str,
    timeout: float,
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Execute compiled ODCS queries across all active Silver targets on the chosen engine."""
    if not active_runs:
        return {}

    per_target_rows: dict[str, dict[str, list[dict[str, Any]]]] = {
        target.target_id: {} for target, _, _ in active_runs
    }

    if engine_name == "duckdb-python":
        duckdb = importlib.import_module("duckdb")
        with ExitStack() as stack:
            temp_dir = Path(
                stack.enter_context(tempfile.TemporaryDirectory(prefix="eavs_silver_duckdb_"))
            )
            conn = duckdb.connect(":memory:")
            stack.callback(conn.close)
            for pragma in _duckdb_session_pragmas(
                temp_dir,
                memory_limit=memory_limit,
                threads=threads,
                max_temp_directory_size=max_temp_directory_size,
            ):
                conn.execute(pragma)
            for macro_sql in _DUCKDB_COMPAT_MACROS:
                conn.execute(macro_sql)

            for target, paths, compiled in active_runs:
                view_ident = _quote_sql_ident(target.table_name)
                conn.execute(
                    f"CREATE OR REPLACE TEMP VIEW {view_ident} "
                    f"AS SELECT * FROM {_read_parquet_union_sql(paths)};"
                )
                try:
                    for q in compiled.get("queries") or ():
                        cur = conn.execute(str(q["sql"]))
                        cols = [desc[0] for desc in (cur.description or ())]
                        per_target_rows[target.target_id][str(q["name"])] = [
                            dict(zip(cols, row)) for row in cur.fetchall()
                        ]
                finally:
                    conn.execute(f"DROP VIEW IF EXISTS {view_ident};")
        return per_target_rows

    if engine_name == "duckdb-cli":
        duckdb_bin = shutil.which("duckdb")
        if not duckdb_bin:
            raise RuntimeError("'duckdb' CLI not found on PATH.")
        with tempfile.TemporaryDirectory(prefix="eavs_silver_duckdb_") as tmp:
            temp_dir = Path(tmp)
            preamble_lines = [
                *_duckdb_session_pragmas(
                    temp_dir,
                    memory_limit=memory_limit,
                    threads=threads,
                    max_temp_directory_size=max_temp_directory_size,
                ),
                *_DUCKDB_COMPAT_MACROS,
            ]
            query_blocks: list[tuple[str, Sequence[str], str, Sequence[str]]] = []
            key_to_pair: dict[str, tuple[str, str]] = {}
            for target, paths, compiled in active_runs:
                view_ident = _quote_sql_ident(target.table_name)
                preamble_lines.append(
                    f"CREATE OR REPLACE TEMP VIEW {view_ident} "
                    f"AS SELECT * FROM {_read_parquet_union_sql(paths)};"
                )
                for q in compiled.get("queries") or ():
                    q_name = str(q["name"])
                    batch_key = f"{target.target_id}::{q_name}"
                    key_to_pair[batch_key] = (target.target_id, q_name)
                    query_blocks.append((batch_key, (), str(q["sql"]), ()))

            batch_out = _duckdb_cli_run_tagged_batch(
                preamble_lines,
                query_blocks,
                duckdb_bin,
                timeout=timeout,
            )
            for batch_key, rows in batch_out.items():
                tid, q_name = key_to_pair[batch_key]
                per_target_rows[tid][q_name] = rows
        return per_target_rows

    raise ValueError(f"Unsupported batch engine {engine_name!r}.")


def run_silver_odcs_quality_gate(
    silver_v1_root: Path | str,
    *,
    engine: str = "auto",
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = _DEFAULT_THREADS,
    max_temp_directory_size: str = _DEFAULT_MAX_TEMP_DIRECTORY_SIZE,
    timeout: float = _DEFAULT_CLI_TIMEOUT_SECONDS,
    families: Sequence[str] | None = None,
    require_all_families: bool = False,
    contracts_dir: Path | None = None,
) -> dict[str, Any]:
    """Run all compiled ODCS v3.2.0 quality counters across canonical Silver v1 Parquet families.

    Returns a structured JSON-serializable receipt containing ``verdict`` (``"PASS"`` or
    ``"FAIL"``), ``failed_rule_count``, per-family ``checks`` with exact failure counts and
    check IDs, and zero private host filesystem paths.
    """
    if families is not None:
        unknown_fams = sorted(set(families) - set(SILVER_FAMILIES))
        if unknown_fams:
            raise ValueError(
                f"Unknown Silver family filter(s): {unknown_fams} (valid: {list(SILVER_FAMILIES)})"
            )
        selected_families = tuple(f for f in SILVER_FAMILIES if f in set(families))
    else:
        selected_families = SILVER_FAMILIES

    targets = tuple(t for t in SILVER_FAMILY_TARGETS if t.family in selected_families)
    contracts = load_silver_contracts(contracts_dir=contracts_dir)
    conformance = _verify_ddk_catalog_conformance(contracts, targets)

    effective_root = _resolve_silver_v1_root(silver_v1_root)
    engine_name = _resolve_engine(engine)

    compiled_by_target: dict[str, dict[str, Any]] = {}
    paths_by_target: dict[str, list[Path]] = {}
    unmapped_failures: list[dict[str, Any]] = []

    for target in targets:
        contract = contracts[target.contract_filename]
        compiled = compile_contract_quality_counters(
            contract,
            table_name=target.table_name,
            table_schema=None,
        )
        compiled_by_target[target.target_id] = compiled
        for item in compiled.get("unmapped") or ():
            unmapped_failures.append(
                {
                    "family": target.family,
                    "table": target.table_name,
                    "check_id": str(item.get("id") or ""),
                    "kind": "unmapped",
                    "failure_count": None,
                    "must_be": 0,
                    "reason": _sanitize_text(str(item.get("reason") or "Unmapped ODCS rule.")),
                }
            )
        fam_dir = effective_root / target.subdir
        matched = (
            sorted(p.resolve() for p in fam_dir.glob(target.file_glob) if p.is_file())
            if fam_dir.is_dir()
            else []
        )
        paths_by_target[target.target_id] = matched

    active_runs = [
        (target, paths_by_target[target.target_id], compiled_by_target[target.target_id])
        for target in targets
        if paths_by_target[target.target_id]
    ]

    all_failures: list[dict[str, Any]] = list(unmapped_failures)
    all_missing_rule_ids: list[str] = []
    total_rules = 0
    passed_rules = 0
    failed_rules = 0

    family_reports: dict[str, dict[str, Any]] = {}
    for fam in selected_families:
        fam_targets = [t for t in targets if t.family == fam]
        family_reports[fam] = {
            "verdict": "SKIPPED",
            "contract": fam_targets[0].contract_filename,
            "parquet_files": [],
            "total_rule_count": 0,
            "passed_rule_count": 0,
            "failed_rule_count": 0,
            "unmapped_rule_count": 0,
            "checks": [],
            "tables": {},
        }

    if engine_name == "docspec":
        for target, paths, _ in active_runs:
            contract = contracts[target.contract_filename]
            rep = evaluate_parquet_quality(
                paths,
                contract,
                engine="docspec",
                table_name=target.table_name,
                table_schema=None,
                timeout=timeout,
                memory_limit=memory_limit,
                threads=threads,
                max_temp_directory_size=max_temp_directory_size,
            )
            ds = rep["datasets"][0]
            checks = [
                {
                    "id": str(r["id"]),
                    "table": target.table_name,
                    "kind": str(r.get("kind") or "rule"),
                    "status": "PASS" if r.get("status") == "passed" else "FAIL",
                    "failure_count": r["observed"] if type(r.get("observed")) is int else None,
                    "must_be": r.get("must_be", 0),
                    "reason": _sanitize_text(str(r.get("reason") or "")),
                }
                for r in ds["results"]
            ]
            t_fails = [
                {
                    "family": target.family,
                    "table": target.table_name,
                    "check_id": c["id"],
                    "kind": c["kind"],
                    "failure_count": c["failure_count"],
                    "must_be": c["must_be"],
                    "reason": c["reason"],
                }
                for c in checks
                if c["status"] != "PASS"
            ]
            rel_files = [f"{target.subdir}/{p.name}" for p in paths]
            frep = family_reports[target.family]
            frep["parquet_files"].extend(rel_files)
            frep["checks"].extend(checks)
            frep["total_rule_count"] += len(checks)
            frep["passed_rule_count"] += sum(1 for c in checks if c["status"] == "PASS")
            frep["failed_rule_count"] += len(t_fails)
            frep["tables"][target.table_name] = {
                "verdict": "PASS" if not t_fails else "FAIL",
                "parquet_files": rel_files,
                "total_rule_count": len(checks),
                "passed_rule_count": sum(1 for c in checks if c["status"] == "PASS"),
                "failed_rule_count": len(t_fails),
                "checks": checks,
            }
            all_failures.extend(t_fails)
            total_rules += len(checks)
            passed_rules += sum(1 for c in checks if c["status"] == "PASS")
            failed_rules += len(t_fails)
    else:
        executed_rows = _execute_targets_batch(
            active_runs,
            engine_name=engine_name,
            memory_limit=memory_limit,
            threads=threads,
            max_temp_directory_size=max_temp_directory_size,
            timeout=timeout,
        )
        for target, paths, compiled in active_runs:
            checks, t_fails, missing_ids = _evaluate_rule_rows(
                target,
                compiled,
                executed_rows[target.target_id],
            )
            all_missing_rule_ids.extend(f"{target.table_name}:{rid}" for rid in missing_ids)
            rel_files = [f"{target.subdir}/{p.name}" for p in paths]
            frep = family_reports[target.family]
            frep["parquet_files"].extend(rel_files)
            frep["checks"].extend(checks)
            t_passed = sum(1 for c in checks if c["status"] == "PASS")
            t_failed = len(t_fails)
            frep["total_rule_count"] += len(checks)
            frep["passed_rule_count"] += t_passed
            frep["failed_rule_count"] += t_failed
            frep["tables"][target.table_name] = {
                "verdict": "PASS" if t_failed == 0 and not missing_ids else "FAIL",
                "parquet_files": rel_files,
                "total_rule_count": len(checks),
                "passed_rule_count": t_passed,
                "failed_rule_count": t_failed,
                "checks": checks,
            }
            all_failures.extend(t_fails)
            total_rules += len(checks)
            passed_rules += t_passed
            failed_rules += t_failed

    for target in targets:
        frep = family_reports[target.family]
        unmapped_n = len(compiled_by_target[target.target_id].get("unmapped") or ())
        frep["unmapped_rule_count"] += unmapped_n
        if target.table_name not in frep["tables"]:
            frep["tables"][target.table_name] = {
                "verdict": "SKIPPED",
                "parquet_files": [],
                "total_rule_count": 0,
                "passed_rule_count": 0,
                "failed_rule_count": 0,
                "checks": [],
            }

    for fam, frep in family_reports.items():
        frep["parquet_files"] = sorted(set(frep["parquet_files"]))
        if not frep["parquet_files"]:
            if require_all_families:
                frep["verdict"] = "FAIL"
                all_failures.append(
                    {
                        "family": fam,
                        "table": fam,
                        "check_id": f"{fam}:missing-parquet-files",
                        "kind": "coverage",
                        "failure_count": 1,
                        "must_be": 0,
                        "reason": f"No Parquet files matched family {fam!r}.",
                    }
                )
                failed_rules += 1
            elif frep["unmapped_rule_count"] > 0:
                frep["verdict"] = "FAIL"
            else:
                frep["verdict"] = "SKIPPED"
        else:
            frep["verdict"] = (
                "PASS"
                if frep["failed_rule_count"] == 0 and frep["unmapped_rule_count"] == 0
                else "FAIL"
            )

    if not active_runs:
        all_failures.append(
            {
                "family": "all",
                "table": "all",
                "check_id": "silver:no-parquet-files",
                "kind": "coverage",
                "failure_count": 1,
                "must_be": 0,
                "reason": "No canonical Silver Parquet files found under silver_v1_root.",
            }
        )
        failed_rules += 1

    if conformance["available"] and conformance["decision"] != "passed":
        all_failures.append(
            {
                "family": "catalog",
                "table": "catalog",
                "check_id": "ddk:conformance",
                "kind": "conformance",
                "failure_count": (
                    len(conformance["missing_catalog_check_ids"])
                    + int(conformance["non_passed_check_count"])
                ),
                "must_be": 0,
                "reason": "DDK catalog conformance reported missing or non-passed checks.",
            }
        )

    verdict = (
        "PASS"
        if (
            failed_rules == 0
            and not unmapped_failures
            and not all_missing_rule_ids
            and not all_failures
            and (not conformance["available"] or conformance["decision"] == "passed")
        )
        else "FAIL"
    )

    return {
        "verdict": verdict,
        "engine": engine_name,
        "memory_limit": memory_limit,
        "generated_at_utc": _utc_now(),
        "contracts_checked": len({t.contract_filename for t in targets}),
        "targets_checked": len(active_runs),
        "total_rule_count": total_rules,
        "passed_rule_count": passed_rules,
        "failed_rule_count": failed_rules,
        "unmapped_rule_count": len(unmapped_failures),
        "missing_rule_ids": sorted(all_missing_rule_ids),
        "ddk_conformance": conformance,
        "families": family_reports,
        "failures": all_failures,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--silver-root",
        type=Path,
        required=True,
        help="Path to silver/v1/ directory (or staging root containing silver/v1/).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="Optional output path to write the structured JSON gate receipt.",
    )
    parser.add_argument(
        "--engine",
        default="auto",
        choices=sorted(_SUPPORTED_ENGINES),
        help="SQL execution engine (default: auto).",
    )
    parser.add_argument(
        "--memory-limit",
        default=DEFAULT_MEMORY_LIMIT,
        help=f"DuckDB session memory_limit pragma (default: {DEFAULT_MEMORY_LIMIT}).",
    )
    parser.add_argument(
        "--families",
        nargs="+",
        choices=list(SILVER_FAMILIES),
        help="Optional subset of Silver families to evaluate.",
    )
    parser.add_argument(
        "--require-all-families",
        action="store_true",
        help="Fail closed if any selected Silver family has zero Parquet files.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    receipt = run_silver_odcs_quality_gate(
        args.silver_root,
        engine=args.engine,
        memory_limit=args.memory_limit,
        families=args.families,
        require_all_families=args.require_all_families,
    )
    rendered = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        write_text_atomic(rendered, args.out, encoding="utf-8")
    else:
        print(rendered, end="")

    if receipt["verdict"] == "PASS":
        logger.success(
            f"Silver ODCS gate PASS ({receipt['engine']}): {receipt['targets_checked']} targets, "
            f"{receipt['passed_rule_count']}/{receipt['total_rule_count']} rules passed."
        )
        return

    logger.error(
        f"Silver ODCS gate FAIL ({receipt['engine']}): {receipt['failed_rule_count']} rule "
        f"failure(s), {receipt['unmapped_rule_count']} unmapped, "
        f"{len(receipt['failures'])} total failure(s)."
    )
    raise SystemExit(1)


if __name__ == "__main__":
    main()
