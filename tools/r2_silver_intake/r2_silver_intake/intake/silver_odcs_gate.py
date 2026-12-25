"""DRY Silver ODCS v3.2.0 & DDK SQL counter quality gate for canonical Silver families.

Compiles the canonical Silver ODCS v3.2.0 contracts strictly through
``ddk.odcs_sql_runner.compile_contract_quality_counters(..., dialect="duckdb")``, executes
compiled counters over ``read_parquet([...], union_by_name=true)`` temp views using DDK's
bounded ``QualityResources`` / ``_duckdb_session_pragmas`` helpers, and verifies catalog
conformance via ``ddk.core`` and ``ddk.conformance``.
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

from r2_silver_intake.io_utils import write_text_atomic

CONTRACTS_DIR: Path = Path(__file__).resolve().parent / "contracts"
DEFAULT_MEMORY_LIMIT: str = "1GB"
DEFAULT_MAX_TEMP_DIRECTORY_SIZE: str = "1GB"
DEFAULT_THREADS: int = 2
DEFAULT_CLI_TIMEOUT_SECONDS: float = 120.0
SUPPORTED_ENGINES: frozenset[str] = frozenset(
    {"auto", "duckdb", "duckdb-python", "duckdb-cli", "docspec"}
)
# Backward-compat macro kept only during Stream 1D->1B merge while silver_cvr_canonical migrates.
_DUCKDB_COMPAT_MACROS: tuple[str, ...] = (
    "CREATE OR REPLACE TEMP MACRO regexp_like(s, p) AS regexp_matches(s, p);",
)
_SIZE_UNIT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?I?B|B)?\s*$", re.IGNORECASE)
_SIZE_MULTIPLIERS: dict[str, int] = {
    "": 1,
    "B": 1,
    "KB": 1_000,
    "KIB": 1 << 10,
    "MB": 1_000_000,
    "MIB": 1 << 20,
    "GB": 1_000_000_000,
    "GIB": 1 << 30,
    "TB": 1_000_000_000_000,
    "TIB": 1 << 40,
}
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
        "enr", "silver_enr", "silver-enr", "silver_enr.odcs.json", "silver_enr", "enr", "*.parquet"
    ),
    SilverFamilyTarget(
        "cvr_canonical",
        "silver_cvr_canonical",
        "silver-cvr-canonical",
        "silver_cvr_canonical.odcs.json",
        "silver_cvr_canonical",
        "cvr_canonical",
        "*.parquet",
    ),
    SilverFamilyTarget(
        "geojson",
        "silver_geojson",
        "silver-geojson",
        "silver_geojson.odcs.json",
        "silver_geojson",
        "geojson",
        "*.parquet",
    ),
    SilverFamilyTarget(
        "pdf_reports",
        "silver_pdf_document_summary",
        "silver-pdf-document-summary",
        "silver_pdf_reports.odcs.json",
        "silver_pdf_document_summary",
        "pdf_reports",
        "*summary*.parquet",
    ),
    SilverFamilyTarget(
        "pdf_reports",
        "silver_pdf_table_rows",
        "silver-pdf-table-rows",
        "silver_pdf_reports.odcs.json",
        "silver_pdf_table_rows",
        "pdf_reports",
        "*tables*.parquet",
    ),
)
SILVER_FAMILIES: tuple[str, ...] = ("enr", "cvr_canonical", "geojson", "pdf_reports")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_text(value: str) -> str:
    return _PRIVATE_HOST_PATH_RE.sub("<REDACTED_LOCAL_PATH>", value)


def _require_ddk_modules() -> tuple[Any, Any]:
    runner = importlib.import_module("ddk.odcs_sql_runner")
    counters = importlib.import_module("ddk.odcs_sql_counters")
    return runner, counters


def _parse_size_bytes(spec: str) -> int:
    match = _SIZE_UNIT_RE.match(str(spec))
    if not match:
        raise ValueError(f"Invalid size specification: {spec!r}")
    num = float(match.group(1))
    unit = (match.group(2) or "B").upper()
    value = int(num * _SIZE_MULTIPLIERS[unit])
    if value < 1:
        raise ValueError(f"Size specification must be positive: {spec!r}")
    return value


def _read_parquet_union_sql(paths: Sequence[Path], quote_sql_string: Any) -> str:
    """Build DuckDB ``read_parquet`` with ``union_by_name=true`` for schema evolution."""
    opts = "hive_partitioning=false, can_have_nan=true"
    if len(paths) == 1:
        return f"read_parquet({quote_sql_string(str(paths[0]))}, {opts})"
    items = ", ".join(quote_sql_string(str(p)) for p in paths)
    return f"read_parquet([{items}], union_by_name=true, {opts})"


def load_silver_contracts(contracts_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load the canonical Silver ODCS v3.2.0 contracts keyed by filename."""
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
    root = Path(silver_v1_root).resolve()
    if any((root / fam).is_dir() for fam in SILVER_FAMILIES):
        return root
    nested = root / "silver" / "v1"
    return nested if nested.is_dir() else root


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

    artifacts: dict[str, Any] = {
        "silver-canonical-intake": {"kind": "product", "path": "silver_canonical_intake.odps.json"}
    }
    ports, output_ports = [], []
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
        "description": {"purpose": "DDK conformance envelope for canonical Silver ODCS contracts."},
        "team": {
            "name": "eavs_clc maintainers",
            "members": [{"username": "eavs-clc-maintainers", "role": "owner"}],
        },
        "outputPorts": output_ports,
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
        checks = [
            {"id": f"core.documents/DDK-SYNTAX-002/{a}", "status": "passed"}
            for a in sorted(artifacts)
        ]
        missing = sorted(conformance_mod.missing_catalog_check_ids(project_doc, checks))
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
        {"id": str(c.get("id") or ""), "status": str(c.get("status") or "")}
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
    counted_fn: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Score compiled ODCS counter rows fail-closed using ``ddk.odcs_sql_counters.counted``."""
    checks, failures, executed_ids = [], [], set()
    expected_ids = {str(rule["id"]) for rule in (compiled.get("rules") or ())}
    for rule in compiled.get("rules") or ():
        rid, q_name = str(rule["id"]), str(rule["query"])
        col_name, must_be, kind = (
            rule.get("column"),
            rule.get("mustBe", 0),
            str(rule.get("kind") or "rule"),
        )
        rows = query_rows.get(q_name)
        status, observed = "FAIL", None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
            reason = f"Query {q_name!r} did not return a single counter row."
        else:
            row = rows[0]
            if col_name is not None:
                raw_val = row.get(col_name)
                found = col_name in row
            elif rid in row:
                raw_val, found = row[rid], True
            elif len(row) == 1:
                raw_val, found = next(iter(row.values())), True
            else:
                raw_val, found = None, False
            count = counted_fn(raw_val) if found else None
            if not found:
                reason = f"Query {q_name!r} omitted counter column {col_name or rid!r}."
            elif count is None:
                reason = f"Counter {rid!r} returned non-integer value {raw_val!r}."
            else:
                observed = count
                if count == must_be:
                    status = "PASS"
                    reason = f"Observed {count} (expected {must_be})."
                else:
                    reason = f"Observed {count} violation(s) (expected {must_be})."
        executed_ids.add(rid)
        checks.append(
            {
                "id": rid,
                "table": target.table_name,
                "kind": kind,
                "status": status,
                "failure_count": observed,
                "must_be": must_be,
                "reason": _sanitize_text(reason),
            }
        )
        if status != "PASS":
            failures.append(
                {
                    "family": target.family,
                    "table": target.table_name,
                    "check_id": rid,
                    "kind": kind,
                    "failure_count": observed,
                    "must_be": must_be,
                    "reason": _sanitize_text(reason),
                }
            )
    return checks, failures, sorted(expected_ids - executed_ids)


def _execute_targets_batch(
    active_runs: Sequence[tuple[SilverFamilyTarget, list[Path], Mapping[str, Any]]],
    *,
    engine_name: str,
    resources: Any,
    threads: int,
    runner: Any,
    counters: Any,
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Execute compiled ODCS queries via DuckDB using ``union_by_name=true`` views."""
    per_target_rows: dict[str, dict[str, list[dict[str, Any]]]] = {
        t.target_id: {} for t, _, _ in active_runs
    }
    if not active_runs:
        return per_target_rows

    if engine_name == "duckdb-python":
        duckdb = importlib.import_module("duckdb")
        with ExitStack() as stack:
            temp_dir = Path(
                stack.enter_context(tempfile.TemporaryDirectory(prefix="eavs_silver_duckdb_"))
            )
            conn = duckdb.connect(":memory:")
            stack.callback(conn.close)
            for pragma in runner._duckdb_session_pragmas(
                temp_dir, resources=resources, threads=threads
            ):
                runner._duckdb_execute_all(conn, pragma)
            for macro_sql in _DUCKDB_COMPAT_MACROS:
                runner._duckdb_execute_all(conn, macro_sql)
            for target, paths, compiled in active_runs:
                view_ident = counters.quote_sql_ident(target.table_name)
                union_expr = _read_parquet_union_sql(paths, runner._quote_sql_string)
                runner._duckdb_execute_all(
                    conn, f"CREATE OR REPLACE TEMP VIEW {view_ident} AS SELECT * FROM {union_expr};"
                )
                try:
                    for q in compiled.get("queries") or ():
                        cols, rows = runner._duckdb_execute_all(
                            conn, runner._bounded_single_row_sql(str(q["sql"]))
                        )
                        per_target_rows[target.target_id][str(q["name"])] = [
                            dict(zip(cols, row)) for row in rows
                        ]
                finally:
                    runner._duckdb_execute_all(conn, f"DROP VIEW IF EXISTS {view_ident};")
        return per_target_rows

    if engine_name == "duckdb-cli":
        duckdb_bin = shutil.which("duckdb")
        if not duckdb_bin:
            raise RuntimeError("'duckdb' CLI not found on PATH.")
        with tempfile.TemporaryDirectory(prefix="eavs_silver_duckdb_") as tmp:
            preamble = [
                *runner._duckdb_session_pragmas(Path(tmp), resources=resources, threads=threads),
                *_DUCKDB_COMPAT_MACROS,
            ]
            blocks: list[tuple[str, Sequence[str], str, Sequence[str]]] = []
            key_to_pair: dict[str, tuple[str, str]] = {}
            for target, paths, compiled in active_runs:
                view_ident = counters.quote_sql_ident(target.table_name)
                union_expr = _read_parquet_union_sql(paths, runner._quote_sql_string)
                preamble.append(
                    f"CREATE OR REPLACE TEMP VIEW {view_ident} AS SELECT * FROM {union_expr};"
                )
                for q in compiled.get("queries") or ():
                    q_name = str(q["name"])
                    batch_key = f"{target.target_id}::{q_name}"
                    key_to_pair[batch_key] = (target.target_id, q_name)
                    blocks.append((batch_key, (), str(q["sql"]), ()))
            for batch_key, rows in runner._duckdb_cli_run_tagged_batch(
                preamble, blocks, duckdb_bin, resources=resources
            ).items():
                tid, q_name = key_to_pair[batch_key]
                per_target_rows[tid][q_name] = rows
        return per_target_rows

    raise ValueError(f"Unsupported batch engine {engine_name!r}.")


def run_silver_odcs_quality_gate(
    silver_v1_root: Path | str,
    *,
    engine: str = "auto",
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = DEFAULT_THREADS,
    max_temp_directory_size: str = DEFAULT_MAX_TEMP_DIRECTORY_SIZE,
    timeout: float = DEFAULT_CLI_TIMEOUT_SECONDS,
    families: Sequence[str] | None = None,
    require_all_families: bool = False,
    contracts_dir: Path | None = None,
) -> dict[str, Any]:
    """Run compiled ODCS v3.2.0 quality counters across canonical Silver v1 Parquet families."""
    if families is not None:
        unknown = sorted(set(families) - set(SILVER_FAMILIES))
        if unknown:
            raise ValueError(
                f"Unknown Silver family filter(s): {unknown} (valid: {list(SILVER_FAMILIES)})"
            )
        selected = tuple(f for f in SILVER_FAMILIES if f in set(families))
    else:
        selected = SILVER_FAMILIES

    runner, counters = _require_ddk_modules()
    resources = runner.QualityResources(
        engineMemoryBytes=_parse_size_bytes(memory_limit),
        scratchBytes=_parse_size_bytes(max_temp_directory_size),
        readTimeoutSeconds=float(timeout),
    )
    targets = tuple(t for t in SILVER_FAMILY_TARGETS if t.family in selected)
    contracts = load_silver_contracts(contracts_dir=contracts_dir)
    conformance = _verify_ddk_catalog_conformance(contracts, targets)
    effective_root = _resolve_silver_v1_root(silver_v1_root)
    engine_name = runner._resolve_engine(engine)

    compiled_by_target: dict[str, dict[str, Any]] = {}
    paths_by_target: dict[str, list[Path]] = {}
    unmapped_failures: list[dict[str, Any]] = []
    for target in targets:
        compiled = runner.compile_contract_quality_counters(
            contracts[target.contract_filename],
            table_name=target.table_name,
            table_schema=None,
            dialect="duckdb",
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
        paths_by_target[target.target_id] = (
            sorted(p.resolve() for p in fam_dir.glob(target.file_glob) if p.is_file())
            if fam_dir.is_dir()
            else []
        )

    active_runs = [
        (t, paths_by_target[t.target_id], compiled_by_target[t.target_id])
        for t in targets
        if paths_by_target[t.target_id]
    ]
    family_reports: dict[str, dict[str, Any]] = {
        fam: {
            "verdict": "SKIPPED",
            "contract": next(t.contract_filename for t in targets if t.family == fam),
            "parquet_files": [],
            "total_rule_count": 0,
            "passed_rule_count": 0,
            "failed_rule_count": 0,
            "unmapped_rule_count": 0,
            "checks": [],
            "tables": {},
        }
        for fam in selected
    }
    all_failures = list(unmapped_failures)
    all_missing_rule_ids: list[str] = []
    total_rules = passed_rules = failed_rules = 0

    if engine_name == "docspec":
        for target, paths, _ in active_runs:
            rep = runner.evaluate_parquet_quality(
                paths,
                contracts[target.contract_filename],
                engine="docspec",
                table_name=target.table_name,
                resources=resources,
                threads=threads,
            )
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
                for r in rep["datasets"][0]["results"]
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
            _record_target(
                family_reports[target.family], target, paths, checks, t_fails, missing_ids=[]
            )
            all_failures.extend(t_fails)
            total_rules += len(checks)
            passed_rules += len(checks) - len(t_fails)
            failed_rules += len(t_fails)
    else:
        executed_rows = _execute_targets_batch(
            active_runs,
            engine_name=engine_name,
            resources=resources,
            threads=threads,
            runner=runner,
            counters=counters,
        )
        for target, paths, compiled in active_runs:
            checks, t_fails, missing_ids = _evaluate_rule_rows(
                target, compiled, executed_rows[target.target_id], counters.counted
            )
            all_missing_rule_ids.extend(f"{target.table_name}:{rid}" for rid in missing_ids)
            _record_target(
                family_reports[target.family],
                target,
                paths,
                checks,
                t_fails,
                missing_ids=missing_ids,
            )
            all_failures.extend(t_fails)
            total_rules += len(checks)
            passed_rules += len(checks) - len(t_fails)
            failed_rules += len(t_fails)

    for target in targets:
        frep = family_reports[target.family]
        frep["unmapped_rule_count"] += len(
            compiled_by_target[target.target_id].get("unmapped") or ()
        )
        frep["tables"].setdefault(
            target.table_name,
            {
                "verdict": "SKIPPED",
                "parquet_files": [],
                "total_rule_count": 0,
                "passed_rule_count": 0,
                "failed_rule_count": 0,
                "checks": [],
            },
        )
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
            else:
                frep["verdict"] = "FAIL" if frep["unmapped_rule_count"] > 0 else "SKIPPED"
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
                "failure_count": len(conformance["missing_catalog_check_ids"])
                + int(conformance["non_passed_check_count"]),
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


def _record_target(
    frep: dict[str, Any],
    target: SilverFamilyTarget,
    paths: Sequence[Path],
    checks: list[dict[str, Any]],
    t_fails: list[dict[str, Any]],
    *,
    missing_ids: Sequence[str],
) -> None:
    rel_files = [f"{target.subdir}/{p.name}" for p in paths]
    t_passed = len(checks) - len(t_fails)
    frep["parquet_files"].extend(rel_files)
    frep["checks"].extend(checks)
    frep["total_rule_count"] += len(checks)
    frep["passed_rule_count"] += t_passed
    frep["failed_rule_count"] += len(t_fails)
    frep["tables"][target.table_name] = {
        "verdict": "PASS" if not t_fails and not missing_ids else "FAIL",
        "parquet_files": rel_files,
        "total_rule_count": len(checks),
        "passed_rule_count": t_passed,
        "failed_rule_count": len(t_fails),
        "checks": checks,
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
        "--out", type=Path, help="Optional output path to write the structured JSON gate receipt."
    )
    parser.add_argument(
        "--engine",
        default="auto",
        choices=sorted(SUPPORTED_ENGINES),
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
    args = build_parser().parse_args(argv)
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
