"""Shard Silver tables and rebuild cluster indexes."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    assert_no_private_leaks,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._release_common import (
    CLUSTER_INDEX_ADAPTER_ID,
    CLUSTER_INDEX_PARSER_VERSION,
    DEFAULT_SHARD_MAX_BYTES,
    DEFAULT_SHARD_TARGET_BYTES,
    _utc_now,
)
from r2_silver_intake.cli._release_merge import _verify_cluster_index_parquet
from r2_silver_intake.cli.normalize_r2_silver import (
    TABULAR_INDEX_ARROW_SCHEMA,
    TABULAR_INDEX_COLUMNS,
)
from r2_silver_intake.intake.path_safety import is_safe_dir, safe_files
from r2_silver_intake.intake.registry import canonical_header_sig
from r2_silver_intake.intake.writers import write_silver_parquet


def _write_table_shards(
    src_path: Path,
    *,
    stem_dir: Path,
    base_stem: str,
    n_shards: int,
    batch_size: int,
) -> list[tuple[Path, int]]:
    """Stream ``src_path`` into ``n_shards`` temporary ZSTD Parquet files with exact row counts."""
    pf = pq.ParquetFile(src_path)
    total_rows = int(pf.metadata.num_rows)
    schema = pf.schema_arrow
    if total_rows <= 0 or n_shards < 2:
        return []
    rows_per_shard = max(1, math.ceil(total_rows / n_shards))
    created: list[tuple[Path, int]] = []
    shard_idx = 0
    written_in_shard = 0
    writer: pq.ParquetWriter | None = None
    cur_path: Path | None = None

    def _open_next() -> None:
        nonlocal shard_idx, written_in_shard, writer, cur_path
        if writer is not None:
            writer.close()
            assert cur_path is not None
            created.append((cur_path, written_in_shard))
            shard_idx += 1
        cur_path = stem_dir / f"{base_stem}__part{shard_idx:03d}.parquet.tmp"
        writer = pq.ParquetWriter(
            cur_path,
            schema,
            compression="zstd",
            compression_level=6,
            use_dictionary=True,
        )
        written_in_shard = 0

    try:
        _open_next()
        for batch in pf.iter_batches(batch_size=batch_size):
            offset = 0
            b_len = batch.num_rows
            while offset < b_len:
                assert writer is not None
                room = rows_per_shard - written_in_shard
                if room <= 0 and shard_idx + 1 < n_shards:
                    _open_next()
                    room = rows_per_shard
                take = b_len - offset if shard_idx + 1 >= n_shards else min(b_len - offset, room)
                sub = batch.slice(offset, take)
                writer.write_table(pa.Table.from_batches([sub], schema=schema))
                written_in_shard += take
                offset += take
        if writer is not None:
            writer.close()
            assert cur_path is not None
            created.append((cur_path, written_in_shard))
    except Exception:
        if writer is not None:
            writer.close()
        for tmp_p, _ in created:
            tmp_p.unlink(missing_ok=True)
        if cur_path is not None:
            cur_path.unlink(missing_ok=True)
        raise

    if sum(n for _, n in created) != total_rows:
        for tmp_p, _ in created:
            tmp_p.unlink(missing_ok=True)
        raise RuntimeError(
            f"Shard row-count mismatch for {src_path.name}: "
            f"{sum(n for _, n in created)} != {total_rows}"
        )
    return created


def shard_oversized_parquets(
    root: Path,
    *,
    max_bytes: int = DEFAULT_SHARD_MAX_BYTES,
    target_bytes: int = DEFAULT_SHARD_TARGET_BYTES,
) -> dict[str, Any]:
    """Losslessly shard any Silver Parquet above ``max_bytes`` into standalone ZSTD shards.

    Preserves exact Arrow schemas, exact total row counts, and `.sha256.json` provenance
    receipts (including ``enclave_classification``) so every uploaded Parquet stays safely
    below Cloudflare R2 REST API v4's single-PUT ceiling with single-part MD5 verification.
    """
    sharded: list[dict[str, Any]] = []
    for pq_path in safe_files(root, "*.parquet"):
        if pq_path.name.startswith("_"):
            continue
        orig_sz = pq_path.stat().st_size
        if orig_sz <= max_bytes:
            continue
        pf = pq.ParquetFile(pq_path)
        orig_rows = int(pf.metadata.num_rows)
        if orig_rows < 2:
            continue

        rel = pq_path.relative_to(root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        batch_size = 4_096 if family == "geojson" else 65_536
        n_shards = max(2, math.ceil(orig_sz / max(target_bytes, 1)))

        created: list[tuple[Path, int]] = []
        for _attempt in range(5):
            created = _write_table_shards(
                pq_path,
                stem_dir=pq_path.parent,
                base_stem=pq_path.stem,
                n_shards=n_shards,
                batch_size=batch_size,
            )
            max_shard_sz = max(p.stat().st_size for p, _ in created)
            if max_shard_sz <= max_bytes or n_shards >= orig_rows:
                break
            for tmp_p, _ in created:
                tmp_p.unlink(missing_ok=True)
            scale = math.ceil(max_shard_sz / max(target_bytes, 1))
            n_shards = min(orig_rows, max(n_shards + 1, n_shards * max(scale, 2)))
        else:
            max_shard_sz = max(p.stat().st_size for p, _ in created)
            if max_shard_sz > max_bytes:
                for tmp_p, _ in created:
                    tmp_p.unlink(missing_ok=True)
                raise RuntimeError(
                    f"Unable to shard {rel} below {max_bytes} bytes "
                    f"(max shard {max_shard_sz} bytes after {n_shards} shards)"
                )

        orig_rec_path = Path(str(pq_path) + ".sha256.json")
        orig_rec = (
            json.loads(orig_rec_path.read_text(encoding="utf-8"))
            if orig_rec_path.is_file()
            else None
        )
        final_shards: list[dict[str, Any]] = []
        shard_count = len(created)
        for idx, (tmp_p, shard_rows) in enumerate(created):
            final_p = pq_path.parent / f"{pq_path.stem}__part{idx:03d}.parquet"
            tmp_p.replace(final_p)
            sha_hex, md5_hex, sz = sha256_and_md5_file(final_p)
            if orig_rec is not None:
                rec = json.loads(json.dumps(orig_rec))
                for k in ("local_path", "output_path", "parquet_path", "stage_dir"):
                    rec.pop(k, None)
                rec["artifact"] = final_p.name
                rec["bytes"] = int(sz)
                rec["size_bytes"] = int(sz)
                rec["sha256"] = sha_hex
                rec["parquet_sha256"] = sha_hex
                rec["md5"] = md5_hex
                rec["rows"] = int(shard_rows)
                if "row_count" in rec:
                    rec["row_count"] = int(shard_rows)
                rec["generated_at_utc"] = _utc_now()
                if "silver_r2_key" in rec and isinstance(rec["silver_r2_key"], str):
                    prefix = rec["silver_r2_key"].rsplit("/", 1)[0]
                    rec["silver_r2_key"] = f"{prefix}/{final_p.name}"
                extra = dict(rec.get("extra_meta") or {})
                extra["sharded_from"] = pq_path.name
                extra["shard_index"] = idx
                extra["shard_count"] = shard_count
                rec["extra_meta"] = extra
                assert_no_private_leaks(rec, label=f"{final_p.name}.sha256.json")
                Path(str(final_p) + ".sha256.json").write_text(
                    json.dumps(rec, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
            final_shards.append(
                {
                    "name": final_p.name,
                    "bytes": int(sz),
                    "rows": int(shard_rows),
                    "sha256": sha_hex,
                }
            )

        pq_path.unlink()
        orig_rec_path.unlink(missing_ok=True)
        sharded.append(
            {
                "original_rel": rel,
                "original_bytes": int(orig_sz),
                "original_rows": int(orig_rows),
                "shard_count": shard_count,
                "shards": final_shards,
            }
        )
    return {
        "sharded_source_count": len(sharded),
        "total_shards_written": sum(s["shard_count"] for s in sharded),
        "sharded_files": sharded,
    }


def rebuild_cluster_indexes(
    silver_v1_root: Path,
    *,
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, int]:
    """Rebuild clean ``_<family>_cluster_index.parquet`` files matching exact disk Parquets."""
    rebuilt: dict[str, int] = {}
    for family in ("tabular", "excel", "tar_bundle"):
        fdir = silver_v1_root / family
        if not is_safe_dir(fdir):
            continue
        rows: list[dict[str, Any]] = []
        for pq_path in safe_files(fdir, "*.parquet", recursive=False):
            if pq_path.name.startswith("_"):
                continue
            sha_hex, _, sz = sha256_and_md5_file(pq_path)
            meta = pq.read_metadata(pq_path)
            cols = list(pq.read_schema(pq_path).names)
            rec_path = Path(str(pq_path) + ".sha256.json")
            rec = json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.is_file() else {}
            extra = rec.get("extra_meta") or {}
            raw_shas = rec.get("raw_sha256")
            src_keys = sorted(raw_shas.keys()) if isinstance(raw_shas, dict) else []
            grp = str(extra.get("source_group") or pq_path.stem.split("__", 1)[0])
            sig = str(
                extra.get("header_sig")
                or canonical_header_sig(
                    [
                        c
                        for c in cols
                        if not c.startswith("_source_")
                        and c
                        not in {
                            "source_r2_key",
                            "source_sha256",
                            "source_sheet",
                            "source_bundle_key",
                            "source_member",
                            "source_cols_json",
                        }
                    ]
                )
            )
            rows.append(
                {
                    "silver_r2_key": f"silver/v1/{family}/{pq_path.name}",
                    "family": family,
                    "source_group": grp,
                    "header_sig": sig,
                    "source_file_count": int(extra.get("source_file_count") or len(src_keys) or 1),
                    "row_count": int(meta.num_rows),
                    "col_count": int(meta.num_columns),
                    "subtotals_dropped": int(extra.get("subtotals_dropped") or 0),
                    "parquet_bytes": int(sz),
                    "parquet_sha256": sha_hex,
                    "columns_json": json.dumps(cols),
                    "source_r2_keys_json": json.dumps(src_keys),
                }
            )
        idx_pq = fdir / f"_{family}_cluster_index.parquet"
        idx_rec = Path(str(idx_pq) + ".sha256.json")
        if rows:
            idx_df = pd.DataFrame(rows, columns=list(TABULAR_INDEX_COLUMNS))
            write_silver_parquet(
                idx_df,
                idx_pq,
                expected_columns=TABULAR_INDEX_COLUMNS,
                arrow_schema=TABULAR_INDEX_ARROW_SCHEMA,
                source_urls=[f"r2://{bucket}/manifests/schema_catalog.parquet"],
                entity_grain="voter_aggregate",
                adapter_id=CLUSTER_INDEX_ADAPTER_ID,
                parser_version=CLUSTER_INDEX_PARSER_VERSION,
                silver_r2_key=f"silver/v1/{family}/_{family}_cluster_index.parquet",
                extra_meta={
                    "family": family,
                    "cluster_count": len(rows),
                    "source_r2_keys": ["manifests/schema_catalog.parquet"],
                },
            )
            _verify_cluster_index_parquet(idx_pq, family=family)
            rebuilt[family] = len(rows)
        else:
            idx_pq.unlink(missing_ok=True)
            idx_rec.unlink(missing_ok=True)
            rebuilt[family] = 0
    return rebuilt
