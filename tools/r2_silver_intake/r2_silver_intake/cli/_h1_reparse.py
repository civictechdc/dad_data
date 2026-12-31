"""Detect header and subtotal errors and reparse supported enclave sources."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    R2Client,
)
from r2_silver_intake.cli._h1_sources import _NYC_EDLEVEL_RE, DEFAULT_SUBTOTAL_SCAN_ROWS
from r2_silver_intake.cli._runner_common import (
    resolve_canonical_header_override,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _is_headerless_data_as_header,
    _is_string_like_arrow_type,
)
from r2_silver_intake.cli.normalize_r2_silver import _PROVENANCE_COLS
from r2_silver_intake.cli.probe_r2_archive import resolve_local_asset_path
from r2_silver_intake.compression_utils import decompress_member_bytes
from r2_silver_intake.intake.adapters.geojson import (
    extract_geojson_crs,
    parse_geojson_features,
    reproject_geojson_geometries_duckdb,
)
from r2_silver_intake.intake.adapters.json_structured import (
    classify_json_payload,
    parse_esri_json_to_geojson_df,
)
from r2_silver_intake.intake.adapters.tabular import (
    _DIM_COL_NAME_RE,
    _SYNTH_HEADER_RE,
    drop_subtotal_rows,
    is_placeholder_header,
    subtotal_row_mask,
)
from r2_silver_intake.io_utils import write_parquet_atomic


def _default_cvr_reparse_fn(
    tmp_pq: Path,
    *,
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    source_group: str,
    local_corpora_root: Path | None,
    client: R2Client | None,
) -> bool:
    """Fail closed when a CVR Parquet still contains ``Unnamed:*`` columns or label values."""
    pf = pq.ParquetFile(tmp_pq)
    schema_cols = list(pf.schema_arrow.names)
    bad = [f"col:{c}" for c in schema_cols if re.match(r"^unnamed:\s*\d+$", str(c).strip(), re.I)]
    label_cols = [
        c for c in ("contest_name", "selection_name", "precinct_name") if c in schema_cols
    ]
    bad_val_cols: set[str] = set()
    if label_cols:
        for batch in pf.iter_batches(columns=label_cols, batch_size=65_536):
            for idx, col in enumerate(label_cols):
                if col in bad_val_cols or not _is_string_like_arrow_type(batch.column(idx).type):
                    continue
                if bool(
                    _arrow_str_array_to_pandas(batch.column(idx))
                    .astype(str)
                    .str.strip()
                    .str.match(r"^unnamed:\s*\d+$", case=False, na=False)
                    .any()
                ):
                    bad_val_cols.add(col)
    bad.extend(f"values:{c}" for c in label_cols if c in bad_val_cols)
    if bad:
        raise ValueError(
            f"cvr_unnamed_requires_source_reparse: {silver_r2_key} ({', '.join(bad)}); "
            "re-parse raw ES&S CVR source with multi-vote header forward-fill instead of "
            "nulling labels."
        )
    return False


def _default_geojson_reparse_fn(
    tmp_pq: Path,
    *,
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    source_group: str,
    local_corpora_root: Path | None,
    client: R2Client | None,
) -> bool:
    """Reproject invalid/non-WGS84 GeoJSON enclave artifacts from verified raw source if needed."""
    pf = pq.ParquetFile(tmp_pq)
    schema_cols = set(pf.schema_arrow.names)
    if not {"coords_valid", "lon_min", "lat_min", "geometry_json"}.issubset(schema_cols):
        return False
    needs_crs_fix = False
    for batch in pf.iter_batches(columns=["coords_valid", "lon_min", "lat_min"], batch_size=65_536):
        bdf = batch.to_pandas()
        if (~bdf["coords_valid"].fillna(False).astype(bool)).any():
            needs_crs_fix = True
            break
        lon_vals = pd.to_numeric(bdf["lon_min"], errors="coerce").dropna()
        lat_vals = pd.to_numeric(bdf["lat_min"], errors="coerce").dropna()
        if ((lon_vals.abs() > 180.0).any()) or ((lat_vals.abs() > 90.0).any()):
            needs_crs_fix = True
            break
    if not needs_crs_fix or not raw_r2_keys:
        return False
    rk = str(raw_r2_keys[0])
    local_raw = resolve_local_asset_path(rk, eavs_data_dir=None, corpora_root=local_corpora_root)
    with tempfile.TemporaryDirectory(prefix="h1_geo_fix_") as td:
        if local_raw is not None:
            raw_bytes = local_raw.read_bytes()
        elif client is not None:
            raw_dest = Path(td) / (Path(rk).name or "raw.geojson")
            client.download_to_file(rk, raw_dest)
            raw_bytes = raw_dest.read_bytes()
        else:
            return False
    raw_bytes = decompress_member_bytes(raw_bytes)
    try:
        kind = classify_json_payload(raw_bytes, r2_key=rk)
        if kind == "esri_gis":
            repaired_df = parse_esri_json_to_geojson_df(
                raw_bytes,
                source_r2_key=rk,
                source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
                source_group=source_group,
            )
        else:
            obj = json.loads(raw_bytes.decode("utf-8"))
            src_crs = extract_geojson_crs(obj)
            if src_crs and isinstance(obj.get("features"), list):
                geoms = [
                    (f.get("geometry") if isinstance(f, dict) else {}) or {}
                    for f in obj["features"]
                ]
                reproj = reproject_geojson_geometries_duckdb(geoms, src_crs)
                for f, g in zip(obj["features"], reproj, strict=True):
                    if isinstance(f, dict):
                        f["geometry"] = g
                obj.pop("crs", None)
                raw_bytes = json.dumps(obj).encode("utf-8")
            repaired_df = parse_geojson_features(
                raw_bytes,
                source_r2_key=rk,
                source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
            )
    except Exception:
        return False
    if repaired_df.empty or not bool(repaired_df["coords_valid"].fillna(False).all()):
        return False
    write_parquet_atomic(repaired_df, tmp_pq)
    return True


def _attempt_reparse_repair(
    tmp_pq: Path,
    *,
    family: str,
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    source_group: str,
    local_corpora_root: Path | None,
    client: R2Client | None,
    prior_conservation: Mapping[str, Any] | None = None,
    cvr_reparse_fn: Any | None = None,
    geojson_reparse_fn: Any | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Apply deterministic ``--repair-reparse`` fixes onto ``tmp_pq`` before public P0 gating.

    Handles:
    - FL DOS 19-col & NYC EDLevel 22-col synthetic headerless column renames (falling through
      to subtotal stripping so both defects are fixed in one pass)
    - Tabular subtotal row stripping across all detected subtotal columns (``key_col=sub_col``)
    - CVR ``Unnamed:*`` fail-closed check (never silently nulls labels; routes to ``needs_reparse``)
    - GeoJSON CRS re-projection repair hook (custom callback or DuckDB Spatial on raw source)
    """
    pf = pq.ParquetFile(tmp_pq)
    cols = list(pf.schema_arrow.names)
    orig_rows = int(pf.metadata.num_rows)
    base_cons: dict[str, Any] = {
        "banner_rows": int((prior_conservation or {}).get("banner_rows") or 0),
        "header_rows": int((prior_conservation or {}).get("header_rows") or 0),
        "blank_rows": int((prior_conservation or {}).get("blank_rows") or 0),
    }

    if family in ("tabular", "excel", "tar_bundle"):
        data_cols = [c for c in cols if not c.startswith("_source_") and c not in _PROVENANCE_COLS]
        synth_all = bool(data_cols) and all(_SYNTH_HEADER_RE.match(c.strip()) for c in data_cols)
        tags: list[str] = []
        df: pd.DataFrame | None = None
        if synth_all:
            for rk in raw_r2_keys:
                hdr_ov = resolve_canonical_header_override(rk, col_count=len(data_cols))
                if hdr_ov is not None:
                    df = pd.read_parquet(tmp_pq)
                    data_iter = iter(hdr_ov)
                    df.columns = [
                        c
                        if (c.startswith("_source_") or c in _PROVENANCE_COLS)
                        else next(data_iter)
                        for c in df.columns
                    ]
                    write_parquet_atomic(df, tmp_pq)
                    pf = pq.ParquetFile(tmp_pq)
                    data_cols = [
                        c
                        for c in pf.schema_arrow.names
                        if not c.startswith("_source_") and c not in _PROVENANCE_COLS
                    ]
                    tags.append(
                        "fl_dos_19_headers" if len(hdr_ov) == 19 else "nyc_edlevel_22_headers"
                    )
                    break

        dropped_total = 0
        stripped_cols: list[str] = []
        for _ in range(len(data_cols) + 2):
            sub_col, sub_hits = _scan_tabular_subtotals(pf, data_cols)
            if sub_hits <= 0 or sub_col is None:
                break
            if df is None:
                df = pd.read_parquet(tmp_pq)
            cleaned, dropped_n = drop_subtotal_rows(df, key_col=sub_col)
            if dropped_n <= 0 or cleaned.empty:
                break
            df = cleaned
            dropped_total += int(dropped_n)
            if sub_col not in stripped_cols:
                stripped_cols.append(sub_col)
            write_parquet_atomic(df, tmp_pq)
            pf = pq.ParquetFile(tmp_pq)
        if dropped_total > 0:
            tags.append(f"strip_subtotal_rows:{','.join(stripped_cols)}:{dropped_total}")

        if not tags:
            return False, "", None
        final_rows = int(pf.metadata.num_rows)
        return (
            True,
            "+".join(tags),
            {
                **base_cons,
                "raw_rows": orig_rows,
                "silver_rows": final_rows,
                "footer_rows": dropped_total,
                "bad_rows": 0,
            },
        )

    if family == "cvr_canonical":
        hook = cvr_reparse_fn if cvr_reparse_fn is not None else _default_cvr_reparse_fn
        repaired = hook(
            tmp_pq,
            silver_r2_key=silver_r2_key,
            raw_r2_keys=raw_r2_keys,
            source_group=source_group,
            local_corpora_root=local_corpora_root,
            client=client,
        )
        if repaired:
            new_rows = int(pq.read_metadata(tmp_pq).num_rows)
            tag = (
                "cvr_unnamed_reparse_hook" if cvr_reparse_fn is not None else "cvr_unnamed_cleanup"
            )
            return (
                True,
                tag,
                {
                    **base_cons,
                    "raw_rows": orig_rows,
                    "silver_rows": new_rows,
                    "footer_rows": 0,
                    "bad_rows": 0,
                },
            )
        return False, "", None

    if family == "geojson" and geojson_reparse_fn is not None:
        repaired = geojson_reparse_fn(
            tmp_pq,
            silver_r2_key=silver_r2_key,
            raw_r2_keys=raw_r2_keys,
            source_group=source_group,
            local_corpora_root=local_corpora_root,
            client=client,
        )
        if repaired:
            new_rows = int(pq.read_metadata(tmp_pq).num_rows)
            return (
                True,
                "geojson_crs_reparse_hook",
                {
                    **base_cons,
                    "raw_rows": orig_rows,
                    "silver_rows": new_rows,
                    "footer_rows": 0,
                    "bad_rows": 0,
                },
            )
    return False, "", None


def _arrow_str_array_to_pandas(arr: pa.Array | pa.ChunkedArray) -> pd.Series:
    if pa.types.is_dictionary(arr.type):
        arr = arr.dictionary_decode()
    return arr.to_pandas()


def _scan_tabular_subtotals(
    pf: pq.ParquetFile,
    data_cols: Sequence[str],
    *,
    max_rows: int = DEFAULT_SUBTOTAL_SCAN_ROWS,
) -> tuple[str | None, int]:
    """Scan leading + tail rows across dim and leading string columns for subtotal rows."""
    total_rows = int(pf.metadata.num_rows)
    if not data_cols or total_rows <= 0:
        return None, 0

    schema = pf.schema_arrow
    scan_cols: list[str] = []
    seen_cols: set[str] = set()
    leading_str_added = 0
    for idx, col in enumerate(data_cols):
        ft = schema.field(col).type
        if not _is_string_like_arrow_type(ft):
            continue
        is_dim = bool(_DIM_COL_NAME_RE.search(col))
        is_leading = idx < 3 or leading_str_added < 2 or bool(_SYNTH_HEADER_RE.match(col.strip()))
        if is_dim or is_leading:
            if col not in seen_cols:
                seen_cols.add(col)
                scan_cols.append(col)
            if idx < 3 or leading_str_added < 2:
                leading_str_added += 1

    if not scan_cols:
        return None, 0

    seen_rows = 0
    for batch in pf.iter_batches(columns=scan_cols, batch_size=min(50_000, max_rows)):
        remaining = max_rows - seen_rows
        if remaining <= 0:
            break
        take = min(batch.num_rows, remaining)
        for col_idx, col in enumerate(scan_cols):
            arr = batch.column(col_idx)
            if len(arr) > take:
                arr = arr.slice(0, take)
            hits = int(subtotal_row_mask(_arrow_str_array_to_pandas(arr), col).sum())
            if hits > 0:
                return col, hits
        seen_rows += take

    num_rgs = int(pf.metadata.num_row_groups)
    if total_rows > max_rows and num_rgs > 0:
        tail_table = pf.read_row_group(num_rgs - 1, columns=scan_cols)
        if tail_table.num_rows > max_rows:
            tail_table = tail_table.slice(tail_table.num_rows - max_rows, max_rows)
        for col_idx, col in enumerate(scan_cols):
            hits = int(
                subtotal_row_mask(_arrow_str_array_to_pandas(tail_table.column(col_idx)), col).sum()
            )
            if hits > 0:
                return col, hits
    return None, 0


def _check_tabular_needs_reparse(
    pf: pq.ParquetFile,
    *,
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    family: str,
    sample_rows: Sequence[Mapping[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """Detect headerless / NYC EDLevel / subtotal triggers requiring reparse."""
    if family not in ("tabular", "excel", "tar_bundle"):
        return None
    col_names = list(pf.schema_arrow.names)
    data_cols = [c for c in col_names if not c.startswith("_source_") and c not in _PROVENANCE_COLS]
    if not data_cols:
        return ("empty_data_columns", {"col_names": col_names[:10]})

    row0 = sample_rows[0] if sample_rows else {}
    row1 = [row0.get(c) for c in data_cols] if sample_rows else None

    synth_count = sum(1 for c in data_cols if _SYNTH_HEADER_RE.match(c.strip()))
    if len(data_cols) >= 2 and (
        synth_count == len(data_cols) or (synth_count >= 2 and synth_count * 2 >= len(data_cols))
    ):
        return (
            "headerless_synthetic_columns",
            {
                "cols": data_cols[:8],
                "col_count": len(data_cols),
                "synthetic_col_count": synth_count,
            },
        )

    hay = " ".join([silver_r2_key, *raw_r2_keys])
    if _NYC_EDLEVEL_RE.search(hay) and (
        any(_SYNTH_HEADER_RE.match(c.strip()) for c in data_cols)
        or any(is_placeholder_header(c) for c in data_cols)
    ):
        return (
            "nyc_edlevel_headerless",
            {"cols": data_cols[:8], "col_count": len(data_cols)},
        )

    if _is_headerless_data_as_header(data_cols, row1=row1):
        return (
            "headerless_data_as_header",
            {"cols": data_cols[:8], "col_count": len(data_cols)},
        )

    sub_col, sub_hits = _scan_tabular_subtotals(pf, data_cols)
    if sub_hits > 0 and sub_col is not None:
        return (
            "tabular_subtotal_rows_present",
            {"subtotal_col": sub_col, "subtotal_hits": sub_hits},
        )
    return None
