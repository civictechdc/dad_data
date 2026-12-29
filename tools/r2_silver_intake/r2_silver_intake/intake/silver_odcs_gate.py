"""DRY Silver ODCS v3.2.0 & DDK SQL counter quality gate for canonical Silver families."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
import importlib
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

from loguru import logger
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.intake.path_safety import is_safe_dir, run_checked_cli, safe_files
from r2_silver_intake.io_utils import write_text_atomic

CONTRACTS_DIR: Path = Path(__file__).resolve().parent / "contracts"
DEFAULT_MEMORY_LIMIT: str = "1GB"
DEFAULT_MAX_TEMP_DIRECTORY_SIZE: str = "1GB"
DEFAULT_THREADS: int = 2
DEFAULT_CLI_TIMEOUT_SECONDS: float = 120.0
SUPPORTED_ENGINES: frozenset[str] = frozenset(
    {"auto", "duckdb", "duckdb-python", "duckdb-cli", "docspec"}
)
_DUCKDB_COMPAT_MACROS: tuple[str, ...] = (
    "CREATE OR REPLACE TEMP MACRO regexp_like(s, p) AS regexp_matches(s, p);",
)
_SIZE_UNIT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?I?B|B)?\s*$", re.IGNORECASE)
_SIZE_UNITS: dict[str, int] = {
    **{k: 1000**i for i, k in enumerate(["B", "KB", "MB", "GB", "TB"])},
    **{k: 1024**i for i, k in enumerate(["", "KIB", "MIB", "GIB", "TIB"])},
}
_PRIVATE_PATH_RE = re.compile(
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


SILVER_FAMILY_TARGETS: tuple[SilverFamilyTarget, ...] = tuple(
    SilverFamilyTarget(fam, tid, tid.replace("_", "-"), fname, tid, subdir, glob)
    for fam, tid, fname, subdir, glob in (
        ("enr", "silver_enr", "silver_enr.odcs.json", "enr", "*.parquet"),
        (
            "cvr_canonical",
            "silver_cvr_canonical",
            "silver_cvr_canonical.odcs.json",
            "cvr_canonical",
            "*.parquet",
        ),
        ("geojson", "silver_geojson", "silver_geojson.odcs.json", "geojson", "*.parquet"),
        (
            "pdf_reports",
            "silver_pdf_document_summary",
            "silver_pdf_reports.odcs.json",
            "pdf_reports",
            "*summary*.parquet",
        ),
        (
            "pdf_reports",
            "silver_pdf_table_rows",
            "silver_pdf_reports.odcs.json",
            "pdf_reports",
            "*tables*.parquet",
        ),
        (
            "derived",
            "silver_derived",
            "silver_derived.odcs.json",
            "derived",
            "*.parquet",
        ),
    )
)
SILVER_FAMILIES: tuple[str, ...] = ("enr", "cvr_canonical", "geojson", "pdf_reports", "derived")


def _sanitize(value: str) -> str:
    return _PRIVATE_PATH_RE.sub("<REDACTED_LOCAL_PATH>", value)


def _fail(
    fam: str, table: str, check_id: str, kind: str, count: int | None, must_be: int, reason: str
) -> dict[str, Any]:
    return dict(
        family=fam,
        table=table,
        check_id=check_id,
        kind=kind,
        failure_count=count,
        must_be=must_be,
        reason=_sanitize(reason),
    )


def _parse_size_bytes(spec: str) -> int:
    match = _SIZE_UNIT_RE.match(str(spec))
    mult = _SIZE_UNITS[(match.group(2) or "B").upper()] if match else 0
    value = int(float(match.group(1)) * mult) if match else 0
    if value < 1:
        raise ValueError(f"Invalid positive size specification: {spec!r}")
    return value


def _view_sql(
    target: SilverFamilyTarget, paths: Sequence[Path], runner: Any, counters: Any
) -> tuple[str, str]:
    ident = counters.quote_sql_ident(target.table_name)
    opts = "hive_partitioning=false, can_have_nan=true"
    if len(paths) == 1:
        expr = f"read_parquet({runner._quote_sql_string(str(paths[0]))}, {opts})"
    else:
        items = ", ".join(runner._quote_sql_string(str(p)) for p in paths)
        expr = f"read_parquet([{items}], union_by_name=true, {opts})"
    return ident, f"CREATE OR REPLACE TEMP VIEW {ident} AS SELECT * FROM {expr};"


def _merged_column_types(
    paths: Sequence[Path], *, table_name: str, engine_name: str
) -> dict[str, pa.DataType]:
    """Read and unify Arrow schemas across ALL matched Parquet files; guard case collisions."""
    schemas: list[pa.Schema] = []
    for path in paths:
        try:
            schemas.append(pq.read_schema(path))
        except pa.ArrowInvalid as exc:
            raise ValueError(f"{path.name} is not valid Parquet for {table_name!r}: {exc}") from exc
    try:
        merged = pa.unify_schemas(schemas, promote_options="permissive")
    except (pa.ArrowTypeError, pa.ArrowInvalid) as exc:
        raise ValueError(f"Incompatible Parquet schemas for {table_name!r}: {exc}") from exc
    if engine_name != "docspec":
        seen: dict[str, str] = {}
        for name in merged.names:
            low = name.lower()
            if low in seen and seen[low] != name:
                raise ValueError(
                    f"Target {table_name!r} has case-colliding column names "
                    f"{seen[low]!r} and {name!r}, which DuckDB treats as one."
                )
            seen[low] = name
    return {field.name: field.type for field in merged}


def load_silver_contracts(contracts_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load canonical Silver ODCS v3.2.0 contracts keyed by filename."""
    root = Path(contracts_dir) if contracts_dir is not None else CONTRACTS_DIR
    loaded: dict[str, dict[str, Any]] = {}
    for t in SILVER_FAMILY_TARGETS:
        if t.contract_filename in loaded:
            continue
        path = root / t.contract_filename
        if not path.is_file():
            raise FileNotFoundError(f"Missing Silver ODCS contract: {t.contract_filename}")
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError(f"Contract {t.contract_filename} must be a JSON object.")
        loaded[t.contract_filename] = doc
    return loaded


def _resolve_silver_v1_root(silver_v1_root: Path | str) -> Path:
    root = Path(silver_v1_root).absolute()
    nested = root / "silver" / "v1"
    return (
        root
        if any(is_safe_dir(root / f) for f in SILVER_FAMILIES)
        else (nested if is_safe_dir(nested) else root)
    )


def silver_family_files(
    root: Path, targets: Sequence[SilverFamilyTarget] = SILVER_FAMILY_TARGETS
) -> dict[str, list[Path]]:
    """Use the same checked family inputs for release discovery and the quality gate."""
    files = {
        subdir: safe_files(root / subdir, recursive=False, missing_ok=True)
        for subdir in dict.fromkeys(t.subdir for t in targets)
    }
    return {
        t.target_id: [
            p for p in files[t.subdir] if not p.name.startswith("_") and p.match(t.file_glob)
        ]
        for t in targets
    }


def _build_ddk_catalog_documents(
    contracts: Mapping[str, dict[str, Any]], targets: Sequence[SilverFamilyTarget]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the local DDK project and product used to validate Silver contracts."""
    artifacts: dict[str, Any] = {
        "silver-canonical-intake": dict(kind="product", path="silver_canonical_intake.odps.json")
    }
    ports, output_ports = [], []
    for t in targets:
        cid = str(contracts[t.contract_filename].get("id") or f"urn:dad-data:odcs:{t.target_id}")
        artifacts[t.alias] = dict(
            kind="dataset",
            catalogId=f"urn:dad-data:silver:dataset:{t.alias}",
            path=t.contract_filename,
            object=t.table_name,
            role="derived",
            origin="rule",
        )
        ports.append(
            dict(
                product="silver-canonical-intake",
                port=t.alias,
                direction="output",
                version="1.0.0",
                dataset=t.alias,
            )
        )
        output_ports.append(dict(name=t.alias, version="1.0.0", contractId=cid))
    product_doc = dict(
        apiVersion="v1.1.0",
        kind="DataProduct",
        id="urn:dad-data:silver:product:canonical-intake",
        version="1.0.0",
        name="Silver Canonical Intake Product",
        domain="dad_data",
        status="active",
        description=dict(purpose="Validate canonical Silver ODCS contracts with DDK."),
        team=dict(
            name="dad_data maintainers",
            members=[dict(username="dad-data-maintainers", role="owner")],
        ),
        outputPorts=output_ports,
    )
    project_doc = dict(
        specVersion="0.1",
        kind="project",
        id="urn:dad-data:silver:project:canonical-intake",
        version="1.0.0",
        imports={},
        requiredChecks=["core.documents", "core.references", "core.datasets", "core.policies"],
        catalog=dict(
            id="urn:dad-data:silver:catalog:canonical-intake", ports=ports, relationships=[]
        ),
        artifacts=artifacts,
    )
    return project_doc, product_doc


def _verify_ddk_catalog_conformance(
    contracts: Mapping[str, dict[str, Any]], targets: Sequence[SilverFamilyTarget]
) -> dict[str, Any]:
    """Validate Silver ODCS contracts via ``ddk.core`` and ``ddk.conformance`` (fail-closed)."""
    conformance_mod = importlib.import_module("ddk.conformance")
    core_mod = importlib.import_module("ddk.core")
    project_doc, product_doc = _build_ddk_catalog_documents(contracts, targets)
    with tempfile.TemporaryDirectory(prefix="eavs_silver_ddk_conf_") as tmp:
        td = Path(tmp)
        for fname, doc in contracts.items():
            (td / fname).write_text(json.dumps(doc), encoding="utf-8")
        (td / "silver_canonical_intake.odps.json").write_text(
            json.dumps(product_doc), encoding="utf-8"
        )
        project_path = td / "project.ddk.json"
        project_path.write_text(json.dumps(project_doc), encoding="utf-8")
        report = core_mod.check_project(project_path)
    missing = sorted(conformance_mod.missing_catalog_check_ids(project_doc, report))
    non_passed = [
        dict(id=str(c.get("id") or ""), status=str(c.get("status") or ""))
        for c in (report.get("checks") or ())
        if isinstance(c, Mapping) and c.get("status") != "passed"
    ]
    op_errors = list(report.get("operationalErrors") or ())
    passed = report.get("decision") == "passed" and not missing and not non_passed and not op_errors
    return dict(
        available=True,
        decision="passed" if passed else "failed",
        missing_catalog_check_ids=missing,
        non_passed_check_count=len(non_passed) + len(op_errors),
        non_passed_checks=non_passed[:20],
    )


def _score_rule_rows(
    target: SilverFamilyTarget,
    compiled: Mapping[str, Any],
    query_rows: Mapping[str, list[dict[str, Any]]],
    runner: Any,
    counted_fn: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    checks, seen_ids = [], set()
    rules = list(compiled.get("rules") or ())
    for rule in rules:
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
                raw_val, found = row.get(col_name), col_name in row
            elif rid in row:
                raw_val, found = row[rid], True
            elif len(row) == 1:
                raw_val, found = next(iter(row.values())), True
            else:
                raw_val, found = None, False
            if not found:
                reason = f"Query {q_name!r} omitted counter column {col_name or rid!r}."
            else:
                status_word, reason = runner._classify_counter_value(rid, raw_val, must_be)
                status = "PASS" if status_word == "passed" else "FAIL"
                observed = counted_fn(raw_val)
        seen_ids.add(rid)
        checks.append(
            dict(
                id=rid,
                table=target.table_name,
                kind=kind,
                status=status,
                failure_count=observed,
                must_be=must_be,
                reason=_sanitize(reason),
            )
        )
    return checks, sorted({str(r["id"]) for r in rules} - seen_ids)


def _execute_duckdb_batch(
    active_runs: Sequence[tuple[SilverFamilyTarget, list[Path], Mapping[str, Any]]],
    *,
    engine_name: str,
    resources: Any,
    threads: int,
    runner: Any,
    counters: Any,
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    out: dict[str, dict[str, list[dict[str, Any]]]] = {t.target_id: {} for t, _, _ in active_runs}
    if not active_runs:
        return out
    if engine_name == "duckdb-python":
        duckdb = importlib.import_module("duckdb")
        with ExitStack() as stack:
            tmp_dir = Path(
                stack.enter_context(tempfile.TemporaryDirectory(prefix="eavs_silver_duckdb_"))
            )
            conn = duckdb.connect(":memory:")
            stack.callback(conn.close)
            for sql in (
                *runner._duckdb_session_pragmas(tmp_dir, resources=resources, threads=threads),
                *_DUCKDB_COMPAT_MACROS,
            ):
                runner._duckdb_execute_all(conn, sql)
            for target, paths, compiled in active_runs:
                ident, ddl = _view_sql(target, paths, runner, counters)
                runner._duckdb_execute_all(conn, ddl)
                try:
                    for q in compiled.get("queries") or ():
                        cols, rows = runner._duckdb_execute_all(
                            conn, runner._bounded_single_row_sql(str(q["sql"]))
                        )
                        out[target.target_id][str(q["name"])] = [
                            dict(zip(cols, row)) for row in rows
                        ]
                finally:
                    try:
                        runner._duckdb_execute_all(conn, f"DROP VIEW IF EXISTS {ident};")
                    except Exception as drop_exc:  # noqa: BLE001
                        logger.warning(f"Failed to drop temp view {ident}: {drop_exc}")
        return out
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
            keys: dict[str, tuple[str, str]] = {}
            for target, paths, compiled in active_runs:
                _, ddl = _view_sql(target, paths, runner, counters)
                preamble.append(ddl)
                for q in compiled.get("queries") or ():
                    q_name, bkey = str(q["name"]), f"{target.target_id}::{q['name']}"
                    keys[bkey] = (target.target_id, q_name)
                    blocks.append((bkey, (), str(q["sql"]), ()))
            for bkey, rows in runner._duckdb_cli_run_tagged_batch(
                preamble, blocks, duckdb_bin, resources=resources
            ).items():
                out[keys[bkey][0]][keys[bkey][1]] = rows
        return out
    raise ValueError(f"Unsupported batch engine {engine_name!r}.")


def _record_target(
    frep: dict[str, Any],
    all_failures: list[dict[str, Any]],
    target: SilverFamilyTarget,
    paths: Sequence[Path],
    checks: list[dict[str, Any]],
    missing_ids: Sequence[str] = (),
) -> None:
    rel = [f"{target.subdir}/{p.name}" for p in paths]
    t_fails = [
        _fail(
            target.family,
            target.table_name,
            c["id"],
            c["kind"],
            c["failure_count"],
            c["must_be"],
            c["reason"],
        )
        for c in checks
        if c["status"] != "PASS"
    ]
    all_failures.extend(t_fails)
    passed = len(checks) - len(t_fails)
    frep["parquet_files"].extend(rel)
    frep["checks"].extend(checks)
    frep["total_rule_count"] += len(checks)
    frep["passed_rule_count"] += passed
    frep["failed_rule_count"] += len(t_fails)
    frep["tables"][target.table_name] = dict(
        verdict="PASS" if not t_fails and not missing_ids else "FAIL",
        parquet_files=rel,
        total_rule_count=len(checks),
        passed_rule_count=passed,
        failed_rule_count=len(t_fails),
        checks=checks,
    )


def _record_unmapped(
    frep: dict[str, Any],
    unmapped_failures: list[dict[str, Any]],
    all_failures: list[dict[str, Any]],
    target: SilverFamilyTarget,
    items: Sequence[Mapping[str, Any]],
) -> None:
    t_unmapped = [
        _fail(
            target.family,
            target.table_name,
            str(i.get("id") or ""),
            "unmapped",
            None,
            0,
            str(i.get("reason") or "Unmapped ODCS rule."),
        )
        for i in items
    ]
    unmapped_failures.extend(t_unmapped)
    all_failures.extend(t_unmapped)
    frep["unmapped_rule_count"] += len(t_unmapped)


def _empty_stats() -> dict[str, Any]:
    return dict(
        verdict="SKIPPED",
        parquet_files=[],
        total_rule_count=0,
        passed_rule_count=0,
        failed_rule_count=0,
        checks=[],
    )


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
    include_curated: bool = False,
    heterogeneous_families: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run compiled ODCS v3.2.0 quality counters across canonical Silver v1 Parquet families."""
    if families is not None and (unknown := sorted(set(families) - set(SILVER_FAMILIES))):
        raise ValueError(
            f"Unknown Silver family filter(s): {unknown} (valid: {list(SILVER_FAMILIES)})"
        )
    selected = tuple(f for f in SILVER_FAMILIES if families is None or f in set(families))
    runner = importlib.import_module("ddk.odcs_sql_runner")
    counters = importlib.import_module("ddk.odcs_sql_counters")
    resources = runner.QualityResources(
        engineMemoryBytes=_parse_size_bytes(memory_limit),
        scratchBytes=_parse_size_bytes(max_temp_directory_size),
        readTimeoutSeconds=float(timeout),
    )
    targets = tuple(t for t in SILVER_FAMILY_TARGETS if t.family in selected)
    contracts = load_silver_contracts(contracts_dir=contracts_dir)
    conformance = _verify_ddk_catalog_conformance(contracts, targets)
    root = _resolve_silver_v1_root(silver_v1_root)
    engine_name = runner._resolve_engine(engine)
    dialect = runner._dialect_for_engine(engine_name)

    # Discover files BEFORE compiling so multi-file column_types cover every matched Parquet.
    paths_by_target = silver_family_files(root, targets)
    family_reports: dict[str, dict[str, Any]] = {
        fam: dict(
            **_empty_stats(),
            contract=next(t.contract_filename for t in targets if t.family == fam),
            unmapped_rule_count=0,
            tables={},
        )
        for fam in selected
    }
    all_failures: list[dict[str, Any]] = []
    unmapped_failures: list[dict[str, Any]] = []
    missing_rule_ids: list[str] = []
    targets_checked = 0

    if engine_name == "docspec":
        for t in (t for t in targets if paths_by_target[t.target_id]):
            paths = paths_by_target[t.target_id]
            _merged_column_types(paths, table_name=t.table_name, engine_name=engine_name)
            ds = runner.evaluate_parquet_quality(
                paths,
                contracts[t.contract_filename],
                engine="docspec",
                table_name=t.table_name,
                resources=resources,
                threads=threads,
            )["datasets"][0]
            _record_unmapped(
                family_reports[t.family],
                unmapped_failures,
                all_failures,
                t,
                ds.get("unmapped") or (),
            )
            checks = [
                dict(
                    id=str(r["id"]),
                    table=t.table_name,
                    kind=str(r.get("kind") or "rule"),
                    status="PASS" if r.get("status") == "passed" else "FAIL",
                    failure_count=r["observed"] if type(r.get("observed")) is int else None,
                    must_be=r.get("must_be", 0),
                    reason=_sanitize(str(r.get("reason") or "")),
                )
                for r in ds["results"]
            ]
            _record_target(family_reports[t.family], all_failures, t, paths, checks)
            targets_checked += 1
    else:
        active_runs: list[tuple[SilverFamilyTarget, list[Path], Mapping[str, Any]]] = []
        for t in targets:
            paths = paths_by_target[t.target_id]
            col_types = (
                _merged_column_types(paths, table_name=t.table_name, engine_name=engine_name)
                if paths
                else None
            )
            compiled = runner.compile_contract_quality_counters(
                contracts[t.contract_filename],
                table_name=t.table_name,
                table_schema=None,
                dialect=dialect,
                column_types=col_types,
            )
            _record_unmapped(
                family_reports[t.family],
                unmapped_failures,
                all_failures,
                t,
                compiled.get("unmapped") or (),
            )
            if paths:
                active_runs.append((t, paths, compiled))
        exec_rows = _execute_duckdb_batch(
            active_runs,
            engine_name=engine_name,
            resources=resources,
            threads=threads,
            runner=runner,
            counters=counters,
        )
        for t, paths, compiled in active_runs:
            checks, miss = _score_rule_rows(
                t, compiled, exec_rows[t.target_id], runner, counters.counted
            )
            missing_rule_ids.extend(f"{t.table_name}:{rid}" for rid in miss)
            _record_target(family_reports[t.family], all_failures, t, paths, checks, miss)
        targets_checked = len(active_runs)

    for t in targets:
        frep = family_reports[t.family]
        tbl = frep["tables"].setdefault(t.table_name, _empty_stats())
        if not paths_by_target[t.target_id] and require_all_families:
            tbl["verdict"], tbl["failed_rule_count"] = "FAIL", tbl["failed_rule_count"] + 1
            frep["failed_rule_count"] += 1
            all_failures.append(
                _fail(
                    t.family,
                    t.table_name,
                    f"{t.table_name}:missing-parquet-files",
                    "coverage",
                    1,
                    0,
                    f"No Parquet files matched target {t.table_name!r} ({t.file_glob}).",
                )
            )
    for frep in family_reports.values():
        frep["parquet_files"] = sorted(set(frep["parquet_files"]))
        frep["verdict"] = (
            "FAIL"
            if frep["failed_rule_count"] > 0 or frep["unmapped_rule_count"] > 0
            else ("PASS" if frep["parquet_files"] else "SKIPPED")
        )
    if targets_checked == 0:
        all_failures.append(
            _fail(
                "all",
                "all",
                "silver:no-parquet-files",
                "coverage",
                1,
                0,
                "No canonical Silver Parquet files found under silver_v1_root.",
            )
        )
    if conformance["decision"] != "passed":
        all_failures.append(
            _fail(
                "catalog",
                "catalog",
                "ddk:conformance",
                "conformance",
                len(conformance["missing_catalog_check_ids"])
                + int(conformance["non_passed_check_count"]),
                0,
                "DDK catalog conformance reported missing or non-passed checks.",
            )
        )
    curated_report: dict[str, Any] | None = None
    if include_curated or heterogeneous_families is not None:
        from r2_silver_intake.intake.silver_odcs_curated import (
            HETEROGENEOUS_SILVER_FAMILIES,
            run_curated_silver_odcs_gate,
        )

        curated_report = run_curated_silver_odcs_gate(
            root,
            engine=engine,
            memory_limit=memory_limit,
            threads=threads,
            max_temp_directory_size=max_temp_directory_size,
            timeout=timeout,
            include_sqlite_evid=include_curated,
            include_heterogeneous=True,
            heterogeneous_families=(
                tuple(heterogeneous_families)
                if heterogeneous_families is not None
                else HETEROGENEOUS_SILVER_FAMILIES
            ),
            contracts_dir=contracts_dir,
        )
        all_failures.extend(curated_report["failures"])
    total_rules = sum(f["total_rule_count"] for f in family_reports.values())
    passed_rules = sum(f["passed_rule_count"] for f in family_reports.values())
    failed_rules = sum(f["failed_rule_count"] for f in family_reports.values()) + (
        1 if targets_checked == 0 else 0
    )
    if curated_report is not None:
        sq = curated_report["sqlite_evid"]
        total_rules += int(sq["total_rule_count"])
        passed_rules += int(sq["passed_rule_count"])
        failed_rules += int(sq["failed_rule_count"]) + len(
            curated_report["heterogeneous"]["failures"]
        )
    verdict = (
        "PASS"
        if not failed_rules
        and not unmapped_failures
        and not missing_rule_ids
        and not all_failures
        and conformance["decision"] == "passed"
        else "FAIL"
    )
    receipt = dict(
        verdict=verdict,
        engine=engine_name,
        memory_limit=memory_limit,
        generated_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        contracts_checked=len({t.contract_filename for t in targets}),
        targets_checked=targets_checked,
        total_rule_count=total_rules,
        passed_rule_count=passed_rules,
        failed_rule_count=failed_rules,
        unmapped_rule_count=len(unmapped_failures),
        missing_rule_ids=sorted(missing_rule_ids),
        ddk_conformance=conformance,
        families=family_reports,
        failures=all_failures,
    )
    if curated_report is not None:
        receipt["curated"] = curated_report
    return receipt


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
        help="Fail closed if any selected Silver target has zero Parquet files.",
    )
    parser.add_argument(
        "--include-curated",
        action="store_true",
        help="Also validate curated silver_sqlite_evid ODCS and per-file heterogeneous families.",
    )
    parser.add_argument(
        "--heterogeneous-families",
        nargs="+",
        choices=["tabular", "excel", "tar_bundle"],
        help="Optional subset of heterogeneous Silver families to validate per file.",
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
        include_curated=args.include_curated,
        heterogeneous_families=args.heterogeneous_families,
    )
    rendered = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        from r2_silver_intake.cli import assert_no_private_leaks

        assert_no_private_leaks(receipt, label=args.out.name)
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
    run_checked_cli(main)
