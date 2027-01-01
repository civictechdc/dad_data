"""Check tabular Silver files for malformed headers, formulas and duplicate totals."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
import json
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli._audit_context import (
    _CONTROL_PLANE_INDEX_FILENAMES,
    _EXCEL_FORMULA_LITERAL_RE,
    _JSON_BLOB_MIN_BYTES,
    _JSON_BLOB_MULTIROW_MAX_ROWS,
    _SYNTH_COL_RE,
    ParquetInspectContext,
    _is_cluster_index_filename,
    _is_headerless_data_as_header,
    _is_string_like_arrow_type,
)
from r2_silver_intake.cli._audit_election import _FORBIDDEN_CVR_BALLOT_COLS, _SHIFTED_CVR_TOKENS
from r2_silver_intake.cli.normalize_r2_silver import _PROVENANCE_COLS
from r2_silver_intake.intake.adapters.tabular import (
    _NO_DATA_HEADER_RE,
    detect_early_voting_multigrain,
    detect_row0_header_inversion,
    is_placeholder_header,
    is_suspect_header_token,
    subtotal_row_mask,
)
from r2_silver_intake.intake.registry import normalize_col_name

# In private enclave voter-roll tables, `voter_id` is expected; ballot-ID columns stay forbidden.
_FORBIDDEN_PRIVATE_TABULAR_BALLOT_COLS = _FORBIDDEN_CVR_BALLOT_COLS - {"voter_id"}


def _collect_tar_member_col0_sources(
    pf: pq.ParquetFile,
    *,
    cols_json_col: str,
    data_col_set: set[str],
) -> tuple[dict[tuple[str, str], set[str]], set[str]]:
    """Map ``(physical_col, logical_col)`` pairs to exact ``source_cols_json`` strings."""
    unique_json: set[str] = set()
    for batch in pf.iter_batches(columns=[cols_json_col], batch_size=262_144):
        for raw_val in batch.column(0).unique().to_pylist():
            if isinstance(raw_val, str) and raw_val.strip():
                unique_json.add(raw_val)

    sibling_cache: dict[str, list[str]] = {}
    col0_sources: dict[tuple[str, str], set[str]] = defaultdict(set)
    valid_member_json: set[str] = set()
    for raw_s in unique_json:
        try:
            parsed = json.loads(raw_s)
        except (ValueError, TypeError):
            continue
        if not isinstance(parsed, list) or not parsed or not isinstance(parsed[0], str):
            continue
        raw_c0 = parsed[0]
        if not raw_c0 or raw_c0.startswith("_source_"):
            continue
        norm_c0 = normalize_col_name(raw_c0)
        if norm_c0 and not norm_c0.startswith("_source_") and norm_c0 not in _PROVENANCE_COLS:
            if norm_c0 in data_col_set:
                valid_member_json.add(raw_s)
                col0_sources[(norm_c0, norm_c0)].add(raw_s)
                dup_count = sum(
                    1 for c in parsed if isinstance(c, str) and normalize_col_name(c) == norm_c0
                )
                if dup_count == 1:
                    if norm_c0 not in sibling_cache:
                        prefix = f"{norm_c0}_"
                        sibling_cache[norm_c0] = sorted(
                            col
                            for col in data_col_set
                            if col.startswith(prefix)
                            and col[len(prefix) :].isascii()
                            and col[len(prefix) :].isdigit()
                            and int(col[len(prefix) :]) >= 2
                        )
                    for sib in sibling_cache[norm_c0]:
                        col0_sources[(sib, norm_c0)].add(raw_s)
                continue
        if raw_c0 in data_col_set:
            valid_member_json.add(raw_s)
            logical = norm_c0 if norm_c0 and norm_c0 not in _PROVENANCE_COLS else raw_c0
            col0_sources[(raw_c0, logical)].add(raw_s)
    return dict(col0_sources), valid_member_json


def _check_tabular_formula_literals(
    pf: pq.ParquetFile,
    *,
    data_cols: Sequence[str],
    rel: str,
    p0_failures: list[dict[str, Any]],
    p1_warnings: list[dict[str, Any]] | None = None,
    num_rows: int = 0,
) -> None:
    if not data_cols or pf.num_row_groups == 0:
        return
    data_col_set = set(data_cols)
    str_cols: list[str] = []
    truncated = False
    for arrow_field in pf.schema_arrow:
        if arrow_field.name not in data_col_set:
            continue
        if str(arrow_field.type) in ("string", "large_string", "string_view"):
            if len(str_cols) < 512:
                str_cols.append(arrow_field.name)
            else:
                truncated = True
                break
    if not str_cols:
        return
    if truncated and p1_warnings is not None and num_rows > 1:
        p1_warnings.append(
            {
                "gate": "tabular_formula_check_truncated",
                "file": rel,
                "checked_cols": len(str_cols),
                "total_data_cols": len(data_cols),
                "num_rows": num_rows,
            }
        )

    chunks: list[dict[str, list[Any]]] = []
    rg0 = pf.read_row_group(0, columns=str_cols)
    chunks.append(rg0.slice(0, min(256, rg0.num_rows)).to_pydict())
    if pf.num_row_groups > 1:
        extra_rgs = list(range(1, pf.num_row_groups))
        step = max(len(extra_rgs) // 8, 1)
        for rg_idx in extra_rgs[::step][:8]:
            tbl = pf.read_row_group(rg_idx, columns=str_cols)
            if tbl.num_rows > 0:
                chunks.append(tbl.slice(0, min(32, tbl.num_rows)).to_pydict())

    for col in str_cols:
        non_empty = 0
        hits = 0
        sample = ""
        for chunk in chunks:
            for val in chunk.get(col) or ():
                if val is None:
                    continue
                s = str(val).strip()
                if not s:
                    continue
                non_empty += 1
                if _EXCEL_FORMULA_LITERAL_RE.match(s):
                    hits += 1
                    if not sample:
                        sample = s[:60]
        if hits >= 3 or (non_empty > 0 and (hits / non_empty) >= 0.05):
            p0_failures.append(
                {
                    "gate": "tabular_excel_formula_literal",
                    "file": rel,
                    "col": col,
                    "hits": hits,
                    "sampled_non_empty": non_empty,
                    "sample": sample,
                }
            )


def _check_tabular_family(ctx: ParquetInspectContext) -> None:
    """Rules 2, 4, and 8 for tabular, excel, tar_bundle, and root Parquets."""
    if (
        ctx.family not in ("tabular", "excel", "tar_bundle", "root")
        or _is_cluster_index_filename(ctx.rel)
        or ctx.pq_path.name in _CONTROL_PLANE_INDEX_FILENAMES
    ):
        return

    bad_utf_cols = [c for c in ctx.col_names if "\ufffd" in c or "\x00" in c]
    if bad_utf_cols:
        ctx.p0_failures.append(
            {
                "gate": "tabular_utf16_header_corruption",
                "file": ctx.rel,
                "cols": bad_utf_cols[:5],
            }
        )

    data_cols = ctx.data_cols
    is_extreme_wide_singleton = ctx.num_rows == 1 and len(data_cols) >= 500
    if is_extreme_wide_singleton:
        ctx.p0_failures.append(
            {
                "gate": "tabular_extreme_wide_singleton",
                "file": ctx.rel,
                "col_count": len(data_cols),
            }
        )
    head_rows = ctx.head_rows
    row0 = head_rows[0] if head_rows else {}
    row1 = [row0.get(c) for c in data_cols] if head_rows else None

    suspect_cols = [c for c in data_cols if is_suspect_header_token(c)]
    no_data_cols = [c for c in data_cols if _NO_DATA_HEADER_RE.match(c.strip())]
    if suspect_cols or len(no_data_cols) >= 2 or detect_row0_header_inversion(data_cols, row1):
        ctx.p0_failures.append(
            {
                "gate": "tabular_banner_or_checksum_header",
                "file": ctx.rel,
                "cols": (suspect_cols or no_data_cols or data_cols)[:8],
            }
        )
    elif (
        data_cols
        and not all(_SYNTH_COL_RE.match(c.strip()) for c in data_cols)
        and (sum(1 for c in data_cols if is_placeholder_header(c)) / len(data_cols)) >= 0.40
    ):
        ctx.p1_warnings.append(
            {
                "gate": "tabular_high_placeholder_header_ratio",
                "file": ctx.rel,
                "cols": [c for c in data_cols if is_placeholder_header(c)][:8],
                "col_count": len(data_cols),
            }
        )

    if _is_headerless_data_as_header(data_cols, row1=row1):
        ctx.p0_failures.append(
            {
                "gate": "tabular_headerless_data_as_header",
                "file": ctx.rel,
                "cols": data_cols[:8],
            }
        )

    for hrow in head_rows:
        cells = " ".join(str(v or "").strip().lower() for v in list(hrow.values())[:14])
        if sum(1 for tok in _SHIFTED_CVR_TOKENS if tok in cells) >= 2:
            ctx.p0_failures.append({"gate": "tabular_shifted_cvr_header_leak", "file": ctx.rel})
            break

    if not is_extreme_wide_singleton:
        _check_tabular_formula_literals(
            ctx.pf,
            data_cols=data_cols,
            rel=ctx.rel,
            p0_failures=ctx.p0_failures,
            p1_warnings=ctx.p1_warnings,
            num_rows=ctx.num_rows,
        )

    row0_source_group = str(row0.get("_source_group") or "").strip().lower()
    receipt_legiscan = any(
        k.lower().startswith("raw/fetched-tier-bc/legiscan") or "/legiscan/" in k.lower()
        for k in ctx.receipt_keys
    )
    key_legiscan = (
        ctx.pii_r2_key.lower().startswith("raw/fetched-tier-bc/legiscan")
        or "/legiscan/" in ctx.pii_r2_key.lower()
    )
    is_legiscan = (
        ctx.source_group.lower() == "legiscan"
        or receipt_legiscan
        or "legiscan" in ctx.rel.lower()
        or (ctx.receipt is None and key_legiscan)
        or (
            not ctx.strict_receipt_context
            and ctx.receipt is None
            and not ctx.keys_present
            and row0_source_group == "legiscan"
        )
    )
    if not ctx.allow_json_blob and not is_legiscan:
        if ctx.num_rows == 1:
            for col_k in data_cols:
                val = row0.get(col_k)
                if isinstance(val, str):
                    nbytes = len(val.encode("utf-8"))
                    if nbytes > _JSON_BLOB_MIN_BYTES and val.lstrip().startswith(("{", "[")):
                        ctx.p0_failures.append(
                            {
                                "gate": "tabular_oversized_json_blob_row",
                                "file": ctx.rel,
                                "col": col_k,
                                "cell_bytes": nbytes,
                            }
                        )
        elif 2 <= ctx.num_rows <= _JSON_BLOB_MULTIROW_MAX_ROWS:
            blob_col = None
            blob_bytes = 0
            for hrow in head_rows:
                for col_k in data_cols:
                    val = hrow.get(col_k)
                    if isinstance(val, str) and val.lstrip().startswith(("{", "[")):
                        nbytes = len(val.encode("utf-8"))
                        if nbytes > _JSON_BLOB_MIN_BYTES and nbytes > blob_bytes:
                            blob_col = col_k
                            blob_bytes = nbytes
            if blob_col is not None:
                ctx.p1_warnings.append(
                    {
                        "gate": "tabular_multirow_json_blob",
                        "file": ctx.rel,
                        "col": blob_col,
                        "row_count": ctx.num_rows,
                        "cell_bytes": blob_bytes,
                    }
                )

    # Rule 8: Empty-string "" null masking across bounded row-group sample (rg0 + up to 8 RGs).
    if data_cols and ctx.num_rows > 0 and ctx.pf.num_row_groups > 0:
        str_data_cols = [
            col_k
            for col_k in data_cols
            if _is_string_like_arrow_type(ctx.pf.schema_arrow.field(col_k).type)
        ]
        if str_data_cols:
            sample_cols_subset = str_data_cols[:512]
            masked_cols_set: set[str] = set()
            masked_row_count = 0
            rg0 = ctx.pf.read_row_group(0, columns=sample_cols_subset)
            sample_tbls = [rg0.slice(0, min(256, rg0.num_rows))]
            if ctx.pf.num_row_groups > 1:
                extra_rgs = list(range(1, ctx.pf.num_row_groups))
                step = max(len(extra_rgs) // 8, 1)
                for rg_idx in extra_rgs[::step][:8]:
                    tbl = ctx.pf.read_row_group(rg_idx, columns=sample_cols_subset)
                    if tbl.num_rows > 0:
                        sample_tbls.append(tbl.slice(0, min(32, tbl.num_rows)))
            for tbl in sample_tbls:
                tdict = tbl.to_pydict()
                n_t = tbl.num_rows
                row_has_empty = [False] * n_t
                for col_k, vals in tdict.items():
                    for r_i, v in enumerate(vals):
                        if v == "":
                            masked_cols_set.add(col_k)
                            row_has_empty[r_i] = True
                masked_row_count += sum(1 for flag in row_has_empty if flag)
            if masked_cols_set:
                masked_cols = [c for c in sample_cols_subset if c in masked_cols_set]
                ctx.p1_warnings.append(
                    {
                        "gate": "tabular_empty_string_null_masking",
                        "file": ctx.rel,
                        "masked_cols_count": len(masked_cols),
                        "masked_row_count": masked_row_count,
                        "sample_cols": masked_cols[:5],
                    }
                )

    if data_cols:
        _check_tabular_subtotals(ctx)
        if "row_grain" not in data_cols and ctx.num_rows >= 2 and ctx.num_rows <= 50_000:
            ev_probe_cols = [
                c
                for c in data_cols
                if normalize_col_name(c)
                in (
                    "jurisdiction",
                    "county",
                    "county_name",
                    "poll_place",
                    "polling_place",
                    "polling_location",
                    "early_voting_site",
                    "site_name",
                    "ev_site",
                )
            ]
            if len(ev_probe_cols) >= 2:
                ev_df = pd.read_parquet(ctx.pq_path, columns=ev_probe_cols)
                if detect_early_voting_multigrain(ev_df):
                    ctx.p0_failures.append(
                        {
                            "gate": "tabular_multigrain_missing_row_grain",
                            "file": ctx.rel,
                            "cols": ev_probe_cols[:6],
                            "row_count": ctx.num_rows,
                        }
                    )


def _check_tabular_subtotals(ctx: ParquetInspectContext) -> None:
    data_cols = ctx.data_cols
    first_col = data_cols[0]
    cols_json_col = next(
        (c for c in ("source_cols_json", "_source_cols_json") if c in ctx.col_names), None
    )
    member_col0: dict[tuple[str, str], set[str]] = {}
    valid_member_json: set[str] = set()
    if cols_json_col is not None:
        member_col0, valid_member_json = _collect_tar_member_col0_sources(
            ctx.pf, cols_json_col=cols_json_col, data_col_set=set(data_cols)
        )

    sub_hit_counts: dict[str, int] = {}
    if cols_json_col is not None and member_col0:
        targets_by_col: dict[str, list[tuple[str, set[str]]]] = defaultdict(list)
        for (phys_col, logical_col), srcs in sorted(member_col0.items()):
            targets_by_col[phys_col].append((logical_col, srcs))
        check_cols = sorted(set(targets_by_col) | {first_col})
        for chunk_start in range(0, len(check_cols), 64):
            chunk_cols = check_cols[chunk_start : chunk_start + 64]
            for batch in ctx.pf.iter_batches(
                columns=[cols_json_col, *chunk_cols], batch_size=262_144
            ):
                src_series = batch.column(0).to_pandas().fillna("").astype(str)
                fallback_mask = (
                    ~src_series.isin(valid_member_json) if first_col in chunk_cols else None
                )
                for offset, phys_col in enumerate(chunk_cols, start=1):
                    col_series = batch.column(offset).to_pandas()
                    col_mask_total = pd.Series(False, index=col_series.index)
                    col_targets = targets_by_col.get(phys_col, [])
                    for logical_col, srcs in col_targets:
                        row_mask = src_series.isin(srcs)
                        if phys_col == first_col and fallback_mask is not None:
                            row_mask = row_mask | fallback_mask
                        if not bool(row_mask.any()):
                            continue
                        hit_mask = subtotal_row_mask(col_series.loc[row_mask], logical_col)
                        col_mask_total.loc[row_mask] = col_mask_total.loc[row_mask] | hit_mask
                    if (
                        not col_targets
                        and phys_col == first_col
                        and fallback_mask is not None
                        and bool(fallback_mask.any())
                    ):
                        hit_mask = subtotal_row_mask(col_series.loc[fallback_mask], first_col)
                        col_mask_total.loc[fallback_mask] = (
                            col_mask_total.loc[fallback_mask] | hit_mask
                        )
                    hits = int(col_mask_total.sum())
                    if hits > 0:
                        sub_hit_counts[phys_col] = sub_hit_counts.get(phys_col, 0) + hits
    else:
        first_hits = 0
        for batch in ctx.pf.iter_batches(columns=[first_col], batch_size=262_144):
            first_hits += int(subtotal_row_mask(batch.column(0).to_pandas(), first_col).sum())
        if first_hits > 0:
            sub_hit_counts[first_col] = first_hits

    for sub_col, sub_hits in sub_hit_counts.items():
        ctx.p1_warnings.append(
            {
                "gate": "tabular_subtotal_residual",
                "file": ctx.rel,
                "col": sub_col,
                "rows": sub_hits,
            }
        )
        ctx.slices["subtotal_edge_hits"].append(
            {"file": ctx.rel, "col": sub_col, "subtotal_rows": sub_hits}
        )
