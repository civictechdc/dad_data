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
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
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
    return f"read_parquet([{quoted}], union_by_name=true)"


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

    con = duckdb.connect(":memory:")
    try:
        con.execute(
            f"SET memory_limit = {_sql_quote(memory_limit)};\n"
            f"SET threads = {int(threads)};\n"
            f"SET max_temp_directory_size = {_sql_quote(_DUCKDB_MAX_TEMP_DIR_SIZE)};\n"
            "SET preserve_insertion_order = false;\n"
        )
        base_src = _duckdb_source_sql(base_paths)
        cand_src = _duckdb_source_sql(cand_paths)

        if base_rows > 0 and cand_rows == 0:
            findings.append(Finding("IMPACT-DATA-ROWS", "The new table has no rows."))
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
    finally:
        con.close()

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

    # Tier 1: Single Parquet per side within DDK_MAX_ROWS.
    if (
        len(base_paths) == 1
        and len(cand_paths) == 1
        and base_rows <= DDK_MAX_ROWS
        and cand_rows <= DDK_MAX_ROWS
    ):
        try:
            comp = compare_tables(
                base_paths[0],
                cand_paths[0],
                groups=groups,
                keys=keys,
                limits=eff_limits,
                acceptances=acc_doc,
            )
            base_cols = _parquet_schema_map(base_paths)
            cand_cols = _parquet_schema_map(cand_paths)
            removed = tuple(sorted(set(base_cols) - set(cand_cols)))
            findings = tuple(_serialize_finding(f) for f in comp.findings)
            result = ReplayDiffResult(
                mode="ddk_direct",
                table_name=label,
                base_files=(base_paths[0].name,),
                candidate_files=(cand_paths[0].name,),
                base_rows=base_rows,
                candidate_rows=cand_rows,
                verdict="PASS" if not findings else "FAIL",
                findings=findings,
                added_columns=tuple(sorted(comp.added_columns)),
                removed_columns=removed,
                ddk_records=(comparison_record(comp),),
            )
            assert_no_private_leaks(result.to_dict(), label=f"replay_diff:{label}")
            return result
        except ResourceLimit:
            pass

    # Tier 2: Matching multi-shard filenames, each shard <= DDK_MAX_ROWS.
    if (
        len(base_paths) > 1
        and [p.name for p in base_paths] == [p.name for p in cand_paths]
        and all(n <= DDK_MAX_ROWS for n in base_counts)
        and all(n <= DDK_MAX_ROWS for n in cand_counts)
    ):
        all_findings: list[dict[str, Any]] = []
        all_records: list[dict[str, Any]] = []
        added_set: set[str] = set()
        removed_set: set[str] = set()
        hit_limit = False
        for b_path, c_path in zip(base_paths, cand_paths, strict=True):
            try:
                comp = compare_tables(
                    b_path,
                    c_path,
                    groups=groups,
                    keys=keys,
                    limits=eff_limits,
                    acceptances=_shard_acceptances(acc_doc, b_path.name),
                )
            except ResourceLimit:
                hit_limit = True
                break
            b_cols = _parquet_schema_map([b_path])
            c_cols = _parquet_schema_map([c_path])
            added_set.update(comp.added_columns)
            removed_set.update(set(b_cols) - set(c_cols))
            all_findings.extend(_serialize_finding(f, shard=b_path.name) for f in comp.findings)
            rec = comparison_record(comp)
            rec["shard"] = b_path.name
            all_records.append(rec)
        if not hit_limit:
            result = ReplayDiffResult(
                mode="ddk_per_shard",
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
            assert_no_private_leaks(result.to_dict(), label=f"replay_diff:{label}")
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
    assert_no_private_leaks(result.to_dict(), label=f"replay_diff:{label}")
    return result


__all__ = [
    "DDK_MAX_ROWS",
    "ReplayDiffMode",
    "ReplayDiffResult",
    "compare_silver_tables",
]
