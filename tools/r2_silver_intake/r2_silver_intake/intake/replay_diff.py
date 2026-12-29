"""50M-row-safe wrapper around ``ddk.table_compare`` with bounded DuckDB fallback.

Dispatches automatically across three modes:
1. ``ddk_direct``: single Parquet per side with ``num_rows <= DDK_MAX_ROWS`` -> calls
   ``ddk.table_compare.compare_tables`` directly.
2. ``ddk_per_shard``: matching multi-shard file names where every shard fits under
   ``DDK_MAX_ROWS`` -> runs ``compare_tables`` shard-by-shard in bounded RAM.
3. ``duckdb_aggregate``: fallback when any file exceeds ``DDK_MAX_ROWS``, shard layout
   changes across replay, or ``ddk.table_compare`` raises ``ResourceLimit``. Runs
   bounded DuckDB SQL (default ``memory_limit='1GB'``, ``threads=2``) over
   ``read_parquet([...], union_by_name=true)``.

The opt-in audit also checks exact schemas and full rows, including duplicate counts.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import stat
from typing import Any, Literal

from ddk.table_compare import (
    MAX_ROWS,
    Accepted,
    CodedError,
    Finding,
    ResourceLimit,
    Tolerance,
    compare_tables,
    comparison_record,
    read_acceptances,
    table_sha256,
)
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.io_utils import open_bounded_duckdb

DDK_MAX_ROWS: int = MAX_ROWS
_DUCKDB_MAX_GROUP_DRIFTS: int = 500
_DUCKDB_MAX_TEMP_DIR_SIZE: str = "10GB"

ReplayDiffMode = Literal["ddk_direct", "ddk_per_shard", "duckdb_aggregate"]


@dataclass(frozen=True)
class ReplayDiffResult:
    """Serialized, leak-checked comparison result across two Silver table snapshots."""

    mode: ReplayDiffMode
    table_name: str
    base_files: tuple[str, ...]
    candidate_files: tuple[str, ...]
    base_rows: int
    candidate_rows: int
    verdict: Literal["PASS", "FAIL"]
    findings: tuple[dict[str, Any], ...]
    added_columns: tuple[str, ...]
    removed_columns: tuple[str, ...]
    ddk_records: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict verified free of private host paths/secrets."""
        payload: dict[str, Any] = {
            "mode": self.mode,
            "table_name": self.table_name,
            "base_files": list(self.base_files),
            "candidate_files": list(self.candidate_files),
            "base_rows": self.base_rows,
            "candidate_rows": self.candidate_rows,
            "verdict": self.verdict,
            "findings": list(self.findings),
            "added_columns": list(self.added_columns),
            "removed_columns": list(self.removed_columns),
            "ddk_records": list(self.ddk_records),
        }
        assert_no_private_leaks(payload, label=f"replay_diff:{self.table_name or 'table'}")
        return payload


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _resolve_parquet_paths(source: Path | Sequence[Path]) -> list[Path]:
    if isinstance(source, (str, Path)):
        p = Path(source)
        if not p.exists():
            raise FileNotFoundError(f"Parquet path does not exist: {p}")
        if p.is_dir():
            paths = sorted(p.glob("*.parquet"), key=lambda item: (item.name, str(item)))
            if not paths:
                raise FileNotFoundError(f"No .parquet files found under directory: {p}")
            return paths
        return [p]
    paths = [Path(item) for item in source]
    if not paths:
        raise ValueError("Parquet path sequence must be non-empty.")
    for p in paths:
        if not p.is_file():
            raise FileNotFoundError(f"Parquet file does not exist: {p}")
    return sorted(paths, key=lambda item: (item.name, str(item)))


def _parquet_row_counts(paths: Sequence[Path]) -> list[int]:
    return [int(pq.read_metadata(p).num_rows) for p in paths]


def _parquet_schema_map(paths: Sequence[Path]) -> dict[str, pa.DataType]:
    schema_map: dict[str, pa.DataType] = {}
    for p in paths:
        for field in pq.read_schema(p):
            schema_map.setdefault(field.name, field.type)
    return schema_map


def _type_family(kind: pa.DataType) -> str:
    if pa.types.is_dictionary(kind):
        return _type_family(kind.value_type)
    if pa.types.is_integer(kind) or pa.types.is_floating(kind) or pa.types.is_decimal(kind):
        return "number"
    if pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_string_view(kind):
        return "text"
    return str(kind)


def _load_acceptances_doc(
    acceptances: Mapping[str, Any] | Path | None,
) -> Mapping[str, Any] | None:
    if acceptances is None:
        return None
    if isinstance(acceptances, (str, Path)):
        raw = json.loads(Path(acceptances).read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise ValueError("Acceptances JSON file must contain a JSON object.")
        return raw
    return dict(acceptances)


def _shard_acceptances(
    acc_doc: Mapping[str, Any] | None,
    shard_name: str,
) -> Mapping[str, Any] | None:
    if acc_doc is None:
        return None
    if "base" in acc_doc and "accept" in acc_doc:
        return acc_doc
    nested = acc_doc.get(shard_name)
    return nested if isinstance(nested, Mapping) else None


def _serialize_finding(item: Finding, *, shard: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "rule": item.rule,
        "column": item.column,
        "message": item.message,
        "group": {str(k): str(v) for k, v in item.group.items()},
    }
    if shard is not None:
        out["shard"] = shard
    return out


def _combined_base_digest(base_paths: Sequence[Path]) -> str:
    if len(base_paths) == 1:
        return table_sha256(base_paths[0])
    hasher = hashlib.sha256()
    for p in base_paths:
        hasher.update(f"{p.name}:{table_sha256(p)}\n".encode("utf-8"))
    return hasher.hexdigest()


def _validate_limits(limits: Tolerance) -> None:
    for name in ("rows", "filled", "values"):
        if not 0 <= getattr(limits, name) < 1:
            raise CodedError(
                "IMPACT-DATA-TOLERANCE",
                f"The {name} tolerance must be at least 0 and below 1.",
            )


def _filter_with_acceptances(
    findings: Sequence[Finding],
    base_paths: Sequence[Path],
    acc_doc: Mapping[str, Any] | None,
) -> tuple[list[Finding], bool]:
    if acc_doc is None:
        return list(findings), False
    expected_base, rules = read_acceptances(acc_doc)
    actual_base = _combined_base_digest(base_paths)
    if expected_base != actual_base:
        return list(findings), True
    kept: list[Finding] = []
    for finding in findings:
        matched: Accepted | None = next((r for r in rules if r.covers(finding)), None)
        if matched is None:
            kept.append(finding)
    return kept, False


def _duckdb_source_sql(paths: Sequence[Path]) -> str:
    quoted = ", ".join(_sql_quote(str(p)) for p in paths)
    return f"read_parquet([{quoted}], union_by_name=true, hive_partitioning=false)"


def _run_duckdb_aggregate(
    base_paths: Sequence[Path],
    cand_paths: Sequence[Path],
    *,
    table_name: str,
    base_rows: int,
    cand_rows: int,
    groups: Sequence[str],
    limits: Tolerance,
    acc_doc: Mapping[str, Any] | None,
    memory_limit: str,
    threads: int,
) -> ReplayDiffResult:
    _validate_limits(limits)
    base_cols = _parquet_schema_map(base_paths)
    cand_cols = _parquet_schema_map(cand_paths)
    added_cols = tuple(sorted(set(cand_cols) - set(base_cols)))
    removed_cols = tuple(sorted(set(base_cols) - set(cand_cols)))
    findings: list[Finding] = []

    for col in removed_cols:
        findings.append(Finding("IMPACT-DATA-COLUMN-LOST", "is gone", column=col))

    shared_cols = [c for c in base_cols if c in cand_cols]
    for col in shared_cols:
        b_fam = _type_family(base_cols[col])
        c_fam = _type_family(cand_cols[col])
        if b_fam != c_fam:
            findings.append(
                Finding(
                    "IMPACT-DATA-TYPE",
                    f"was {base_cols[col]} and is now {cand_cols[col]}",
                    column=col,
                )
            )

    with open_bounded_duckdb(
        memory_limit=memory_limit,
        threads=int(threads),
        max_temp_directory_size=_DUCKDB_MAX_TEMP_DIR_SIZE,
        preserve_insertion_order=False,
        spill_prefix="replay_diff_duckdb_",
    ) as con:
        base_src = _duckdb_source_sql(base_paths)
        cand_src = _duckdb_source_sql(cand_paths)

        if base_rows > 0 and cand_rows == 0:
            findings.append(Finding("IMPACT-DATA-ROWS", "The new table has no rows."))
        elif base_rows == 0 and cand_rows > 0:
            # A fractional tolerance on zero permits no growth, even with group keys.
            findings.append(Finding("IMPACT-DATA-ROWS", f"had 0 rows and now has {cand_rows:,}"))
        else:
            missing_groups = [g for g in groups if g not in base_cols or g not in cand_cols]
            if missing_groups:
                raise ValueError(
                    f"Group column(s) missing from base or candidate table: {missing_groups}"
                )
            if groups:
                g_idents = [_sql_ident(g) for g in groups]
                g_aliases = [f"__g_{i}" for i in range(len(groups))]
                g_group_by = ", ".join(g_aliases)
                b_proj = ", ".join(
                    f"CAST({gi} AS VARCHAR) AS {ga}"
                    for gi, ga in zip(g_idents, g_aliases, strict=True)
                )
                join_cond = " AND ".join(f"b.{ga} IS NOT DISTINCT FROM c.{ga}" for ga in g_aliases)
                key_exprs = ", ".join(f"COALESCE(b.{ga}, c.{ga})" for ga in g_aliases)
                grp_sql = (
                    f"WITH b AS (SELECT {b_proj}, COUNT(*)::BIGINT AS __ddk_cnt FROM {base_src} "
                    f"GROUP BY {g_group_by}), "
                    f"c AS (SELECT {b_proj}, COUNT(*)::BIGINT AS __ddk_cnt FROM {cand_src} "
                    f"GROUP BY {g_group_by}) "
                    f"SELECT {key_exprs}, COALESCE(b.__ddk_cnt, 0)::BIGINT, c.__ddk_cnt "
                    f"FROM b FULL OUTER JOIN c ON {join_cond} "
                    "WHERE b.__ddk_cnt IS NOT NULL AND ("
                    "  c.__ddk_cnt IS NULL OR ABS(c.__ddk_cnt - b.__ddk_cnt) > ? * b.__ddk_cnt"
                    ") "
                    "ORDER BY CASE WHEN c.__ddk_cnt IS NULL THEN b.__ddk_cnt "
                    "ELSE ABS(c.__ddk_cnt - b.__ddk_cnt) END DESC "
                    f"LIMIT {_DUCKDB_MAX_GROUP_DRIFTS}"
                )
                for row in con.execute(grp_sql, [float(limits.rows)]).fetchall():
                    grp_map = {
                        g: ("" if val is None else str(val))
                        for g, val in zip(groups, row[: len(groups)], strict=True)
                    }
                    b_cnt = int(row[len(groups)])
                    c_cnt = row[len(groups) + 1]
                    if c_cnt is None:
                        findings.append(
                            Finding(
                                "IMPACT-DATA-GROUP-LOST",
                                f"had {b_cnt:,} rows and is gone",
                                group=grp_map,
                            )
                        )
                    else:
                        findings.append(
                            Finding(
                                "IMPACT-DATA-ROWS",
                                f"had {b_cnt:,} rows and now has {int(c_cnt):,}",
                                group=grp_map,
                            )
                        )
            elif base_rows > 0 and abs(cand_rows - base_rows) > limits.rows * base_rows:
                findings.append(
                    Finding(
                        "IMPACT-DATA-ROWS",
                        f"had {base_rows:,} rows and now has {cand_rows:,}",
                    )
                )

            # Column-level filled / zero / mean-shift stats across shared compatible columns.
            stat_cols = [
                c
                for c in shared_cols
                if c not in groups and _type_family(base_cols[c]) == _type_family(cand_cols[c])
            ]
            if stat_cols and base_rows > 0 and cand_rows > 0:

                def _col_stats_sql(
                    src_sql: str, cols: Sequence[str]
                ) -> dict[str, tuple[int, int, float, float]]:
                    exprs: list[str] = []
                    meta: list[tuple[str, str]] = []
                    for idx, col in enumerate(cols):
                        ident = _sql_ident(col)
                        fam = _type_family(base_cols[col])
                        is_bool = pa.types.is_boolean(base_cols[col])
                        if fam == "text":
                            exprs.append(
                                f"COUNT(*) FILTER (WHERE {ident} IS NOT NULL "
                                f"AND CAST({ident} AS VARCHAR) <> '')::BIGINT AS f_{idx}"
                            )
                            meta.append((col, "text"))
                        elif fam == "number" or is_bool:
                            num_expr = (
                                f"CASE WHEN {ident} IS NULL THEN NULL "
                                f"WHEN {ident} THEN 1.0 ELSE 0.0 END"
                                if is_bool
                                else f"TRY_CAST({ident} AS DOUBLE)"
                            )
                            valid_expr = f"({num_expr}) IS NOT NULL AND NOT isnan({num_expr})"
                            exprs.append(f"COUNT(*) FILTER (WHERE {valid_expr})::BIGINT AS f_{idx}")
                            exprs.append(
                                f"COUNT(*) FILTER (WHERE ({valid_expr}) AND ({num_expr}) = 0.0)"
                                f"::BIGINT AS z_{idx}"
                            )
                            exprs.append(
                                f"COALESCE(AVG({num_expr}) FILTER (WHERE {valid_expr}), 0.0)"
                                f"::DOUBLE AS m_{idx}"
                            )
                            exprs.append(
                                f"COALESCE(AVG(ABS({num_expr})) FILTER (WHERE {valid_expr}), 0.0)"
                                f"::DOUBLE AS s_{idx}"
                            )
                            meta.append((col, "number"))
                        else:
                            exprs.append(
                                f"COUNT(*) FILTER (WHERE {ident} IS NOT NULL)::BIGINT AS f_{idx}"
                            )
                            meta.append((col, "other"))
                    row = con.execute(f"SELECT {', '.join(exprs)} FROM {src_sql}").fetchone()
                    out: dict[str, tuple[int, int, float, float]] = {}
                    pos = 0
                    for col, kind in meta:
                        if kind == "number":
                            out[col] = (
                                int(row[pos]),
                                int(row[pos + 1]),
                                float(row[pos + 2]),
                                float(row[pos + 3]),
                            )
                            pos += 4
                        else:
                            out[col] = (int(row[pos]), 0, 0.0, 0.0)
                            pos += 1
                    return out

                b_stats = _col_stats_sql(base_src, stat_cols)
                c_stats = _col_stats_sql(cand_src, stat_cols)
                for col in stat_cols:
                    b_fill, b_zero, b_mean, b_size = b_stats[col]
                    c_fill, c_zero, c_mean, _c_size = c_stats[col]
                    if b_fill > 0 and c_fill == 0:
                        findings.append(
                            Finding(
                                "IMPACT-DATA-BLANK",
                                f"had {b_fill:,} values and now has none",
                                column=col,
                            )
                        )
                        continue
                    fb = b_fill / base_rows
                    fa = c_fill / cand_rows
                    if fb - fa > limits.filled:
                        findings.append(
                            Finding(
                                "IMPACT-DATA-BLANK",
                                f"was filled in {fb:.0%} of rows and now {fa:.0%}",
                                column=col,
                            )
                        )
                    zb = b_zero / base_rows
                    za = c_zero / cand_rows
                    if za - zb > limits.filled:
                        findings.append(
                            Finding(
                                "IMPACT-DATA-ZERO",
                                f"was zero in {zb:.0%} of rows and now {za:.0%}",
                                column=col,
                            )
                        )
                    if fa - fb > limits.filled:
                        findings.append(
                            Finding(
                                "IMPACT-DATA-FILLED",
                                f"was filled in {fb:.0%} of rows and now {fa:.0%}",
                                column=col,
                            )
                        )
                    if b_fill > 0 and abs(c_mean - b_mean) > limits.values * b_size:
                        findings.append(
                            Finding(
                                "IMPACT-DATA-SHIFT",
                                f"averaged {b_mean:,.4g} and now averages {c_mean:,.4g}",
                                column=col,
                            )
                        )

    kept, _expired = _filter_with_acceptances(findings, base_paths, acc_doc)
    serialized = tuple(_serialize_finding(f) for f in kept)
    return ReplayDiffResult(
        mode="duckdb_aggregate",
        table_name=table_name,
        base_files=tuple(p.name for p in base_paths),
        candidate_files=tuple(p.name for p in cand_paths),
        base_rows=base_rows,
        candidate_rows=cand_rows,
        verdict="PASS" if not serialized else "FAIL",
        findings=serialized,
        added_columns=added_cols,
        removed_columns=removed_cols,
        ddk_records=(),
    )


def compare_silver_tables(
    base: Path | Sequence[Path],
    candidate: Path | Sequence[Path],
    *,
    table_name: str = "",
    groups: Sequence[str] = (),
    keys: Sequence[str] = (),
    limits: Tolerance | None = None,
    acceptances: Mapping[str, Any] | Path | None = None,
    memory_limit: str = "1GB",
    threads: int = 2,
) -> ReplayDiffResult:
    """Compare two Silver Parquet table snapshots safely across >50M-row & multi-shard layouts."""
    eff_limits = limits if limits is not None else Tolerance()
    _validate_limits(eff_limits)
    acc_doc = _load_acceptances_doc(acceptances)

    base_paths = _resolve_parquet_paths(base)
    cand_paths = _resolve_parquet_paths(candidate)
    base_counts = _parquet_row_counts(base_paths)
    cand_counts = _parquet_row_counts(cand_paths)
    base_rows = sum(base_counts)
    cand_rows = sum(cand_counts)
    label = table_name or base_paths[0].stem

    # DDK reads one file pair at a time. Its aggregate stats require a nonempty base.
    single = len(base_paths) == len(cand_paths) == 1
    if (
        (single or [p.name for p in base_paths] == [p.name for p in cand_paths])
        and all(0 < n <= DDK_MAX_ROWS for n in base_counts)
        and all(n <= DDK_MAX_ROWS for n in cand_counts)
    ):
        all_findings: list[dict[str, Any]] = []
        all_records: list[dict[str, Any]] = []
        added_set: set[str] = set()
        removed_set: set[str] = set()
        for b_path, c_path in zip(base_paths, cand_paths, strict=True):
            try:
                comp = compare_tables(
                    b_path,
                    c_path,
                    groups=groups,
                    keys=keys,
                    limits=eff_limits,
                    acceptances=acc_doc if single else _shard_acceptances(acc_doc, b_path.name),
                )
            except ResourceLimit:
                break
            b_cols = _parquet_schema_map([b_path])
            c_cols = _parquet_schema_map([c_path])
            added_set.update(comp.added_columns)
            removed_set.update(set(b_cols) - set(c_cols))
            shard = None if single else b_path.name
            all_findings.extend(_serialize_finding(f, shard=shard) for f in comp.findings)
            rec = comparison_record(comp)
            if shard is not None:
                rec["shard"] = shard
            all_records.append(rec)
        else:
            result = ReplayDiffResult(
                mode="ddk_direct" if single else "ddk_per_shard",
                table_name=label,
                base_files=tuple(p.name for p in base_paths),
                candidate_files=tuple(p.name for p in cand_paths),
                base_rows=base_rows,
                candidate_rows=cand_rows,
                verdict="PASS" if not all_findings else "FAIL",
                findings=tuple(all_findings),
                added_columns=tuple(sorted(added_set)),
                removed_columns=tuple(sorted(removed_set)),
                ddk_records=tuple(all_records),
            )
            result.to_dict()  # Validate the complete record before returning it.
            return result

    # Tier 3: Bounded DuckDB aggregate diff fallback (>50M rows, ResourceLimit, or layout change).
    result = _run_duckdb_aggregate(
        base_paths,
        cand_paths,
        table_name=label,
        base_rows=base_rows,
        cand_rows=cand_rows,
        groups=groups,
        limits=eff_limits,
        acc_doc=acc_doc,
        memory_limit=memory_limit,
        threads=threads,
    )
    result.to_dict()
    return result


def _unmatched_rows(base: Sequence[Path], candidate: Sequence[Path]) -> int:
    """Count missing row occurrences without returning any cell values to the audit."""
    # With equal row counts, a one-way EXCEPT ALL proves equality in both directions.
    with open_bounded_duckdb(
        memory_limit="1GB",
        max_temp_directory_size=_DUCKDB_MAX_TEMP_DIR_SIZE,
        preserve_insertion_order=False,
        spill_prefix="replay_diff_rows_",
    ) as con:
        return con.execute(
            f"SELECT count(*) FROM (SELECT * FROM {_duckdb_source_sql(base)} "
            f"EXCEPT ALL SELECT * FROM {_duckdb_source_sql(candidate)})"
        ).fetchone()[0]


def _audit_table(name: str, base: Sequence[Path], candidate: Sequence[Path]) -> dict[str, Any]:
    diff = compare_silver_tables(base, candidate, table_name=name, limits=Tolerance(rows=0))
    # DDK permits added columns and type widening. A replay must preserve every field.
    schema = pq.read_schema(base[0])
    schema_changed = any(not schema.equals(pq.read_schema(p)) for p in (*base[1:], *candidate))
    unmatched = None
    if not schema_changed and diff.base_rows == diff.candidate_rows and diff.verdict == "PASS":
        # Reuse DDK's digests for identical files. Otherwise compare complete rows so
        # a key substitution or swapped values cannot hide behind unchanged totals.
        identical = diff.ddk_records and all(
            r["base"]["sha256"] == r["candidate"]["sha256"] for r in diff.ddk_records
        )
        unmatched = 0 if identical else _unmatched_rows(base, candidate)
    return {
        "verdict": "PASS" if unmatched == 0 else "FAIL",
        "mode": diff.mode,
        "base_rows": diff.base_rows,
        "candidate_rows": diff.candidate_rows,
        "schema_changed": schema_changed,
        "added_columns": list(diff.added_columns),
        "removed_columns": list(diff.removed_columns),
        "unmatched_rows": unmatched,
        "finding_rules": sorted({f["rule"] for f in diff.findings}),
    }


def audit_replay(
    baseline: Mapping[str, Sequence[Path]],
    candidate: Mapping[str, Sequence[Path]],
    *,
    allow_added_tables: bool = False,
) -> dict[str, Any]:
    """Check each baseline table in turn, keeping only relative names and diff metrics."""
    tables: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    missing = sorted(baseline.keys() - candidate.keys())
    added = sorted(candidate.keys() - baseline.keys())
    for name in sorted(baseline.keys() & candidate.keys()):
        try:
            tables[name] = _audit_table(name, baseline[name], candidate[name])
        except (OSError, ValueError, pa.ArrowException, duckdb.Error) as exc:
            # Engine error text can contain absolute paths and raw data.
            errors[name] = type(exc).__name__
    passed = (
        bool(tables)
        and not missing
        and (allow_added_tables or not added)
        and not errors
        and all(t["verdict"] == "PASS" for t in tables.values())
    )
    return {
        "verdict": "PASS" if passed else "FAIL",
        "tables_compared": len(tables),
        "missing_tables": missing,
        "added_tables": added,
        "allow_added_tables": allow_added_tables,
        "comparison_errors": errors,
        "tables": tables,
    }


class _UnsafeReplayPath(Exception):
    """A replay input would cross a symlink or leave the selected directory."""


def _replay_tables(root: Path, shard_pattern: re.Pattern[str]) -> dict[str, list[Path]]:
    """Check each directory before descending and group shards by relative table path."""
    if root.is_symlink():
        raise _UnsafeReplayPath
    if not root.exists():
        return {}
    boundary = root.resolve(strict=True)
    tables: dict[str, list[Path]] = defaultdict(list)
    directories = [root]
    while directories:
        for path in sorted(directories.pop().iterdir()):
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise _UnsafeReplayPath
            if stat.S_ISDIR(mode):
                directories.append(path)
            elif path.name.endswith(".parquet"):
                if not stat.S_ISREG(mode) or not path.resolve(strict=True).is_relative_to(boundary):
                    raise _UnsafeReplayPath
                rel = path.relative_to(root).as_posix()
                tables[shard_pattern.sub(r"\1.parquet", rel)].append(path)
    return tables


def audit_replay_directories(
    baseline_dir: Path,
    candidate_dir: Path,
    *,
    shard_pattern: re.Pattern[str],
    allow_added_tables: bool = False,
) -> tuple[list[Path], dict[str, Any]]:
    """Return the checked candidate files for the blind audit and a path-safe replay report."""
    candidate: dict[str, list[Path]] = {}
    try:
        candidate = _replay_tables(candidate_dir, shard_pattern)
        baseline = _replay_tables(baseline_dir, shard_pattern)
    except (_UnsafeReplayPath, OSError, RuntimeError) as exc:
        reason = (
            "symlink_or_path_escape_rejected"
            if isinstance(exc, _UnsafeReplayPath)
            else "unreadable_replay_path"
        )
        report = {"verdict": "FAIL", "tables_compared": 0, "reason": reason}
    else:
        report = audit_replay(baseline, candidate, allow_added_tables=allow_added_tables)
        if report["verdict"] != "PASS":
            report["reason"] = (
                "empty_or_missing_baseline" if not baseline else "table_comparison_failed"
            )
    return sorted(p for paths in candidate.values() for p in paths), report


__all__ = [
    "DDK_MAX_ROWS",
    "ReplayDiffMode",
    "ReplayDiffResult",
    "audit_replay",
    "audit_replay_directories",
    "compare_silver_tables",
]
