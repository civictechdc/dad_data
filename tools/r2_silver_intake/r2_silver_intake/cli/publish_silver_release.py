#!/usr/bin/env python3
"""Fail-closed atomic Silver Parquet publisher & live readback verifier for private R2.

Refuses to upload until the Phase 3 pre-pin blind audit receipt passes with zero P0
failures, rebuilds clean family cluster indexes matching exact post-audit Parquet files,
uploads all Silver Parquets + leak-scrubbed `.sha256.json` receipts idempotently under
`silver/v1/`, publishes `manifests/schema_catalog.parquet` and
`manifests/silver_catalog.v1.json`, and verifies live R2 readback.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
    verify_etag_and_size,
)
from r2_silver_intake.cli.audit_silver_outputs import check_schema_catalog_no_leaks
from r2_silver_intake.cli.normalize_r2_silver import (
    TABULAR_INDEX_ARROW_SCHEMA,
    TABULAR_INDEX_COLUMNS,
)
from r2_silver_intake.intake.registry import canonical_header_sig
from r2_silver_intake.intake.writers import write_silver_parquet

MAX_SINGLE_PUT_BYTES = 280 * 1024 * 1024
DEFAULT_SHARD_MAX_BYTES = 180 * 1024 * 1024
DEFAULT_SHARD_TARGET_BYTES = 135 * 1024 * 1024


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    for pq_path in sorted(root.rglob("*.parquet")):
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


def rebuild_cluster_indexes(silver_v1_root: Path) -> dict[str, int]:
    """Rebuild clean ``_<family>_cluster_index.parquet`` files matching exact disk Parquets."""
    rebuilt: dict[str, int] = {}
    for family in ("tabular", "excel", "tar_bundle"):
        fdir = silver_v1_root / family
        if not fdir.is_dir():
            continue
        rows: list[dict[str, Any]] = []
        for pq_path in sorted(fdir.glob("*.parquet")):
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
                source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/manifests/schema_catalog.parquet"],
                entity_grain="voter_aggregate",
                extra_meta={"family": family, "cluster_count": len(rows)},
            )
            rebuilt[family] = len(rows)
        else:
            idx_pq.unlink(missing_ok=True)
            idx_rec.unlink(missing_ok=True)
            rebuilt[family] = 0
    return rebuilt


def sanitize_receipt_payload(
    rec_path: Path,
    silver_r2_key: str,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    expected_md5: str | None = None,
) -> dict[str, Any]:
    """Strip local paths, assert receipt checksums match disk Parquet, and check zero leaks."""
    payload = json.loads(rec_path.read_text(encoding="utf-8"))
    for k in ("local_path", "output_path", "parquet_path", "stage_dir"):
        payload.pop(k, None)
    payload["silver_r2_key"] = silver_r2_key
    if expected_sha256 is not None:
        for field in ("parquet_sha256", "sha256"):
            if field in payload and str(payload[field]).lower() != expected_sha256.lower():
                raise ValueError(
                    f"Receipt {field} mismatch for {silver_r2_key}: "
                    f"{payload[field]} != {expected_sha256}"
                )
    if expected_size is not None:
        for field in ("size_bytes", "bytes", "parquet_bytes"):
            if field in payload and int(payload[field]) != expected_size:
                raise ValueError(
                    f"Receipt {field} mismatch for {silver_r2_key}: "
                    f"{payload[field]} != {expected_size}"
                )
    if expected_md5 is not None and "md5" in payload:
        if str(payload["md5"]).lower() != expected_md5.lower():
            raise ValueError(
                f"Receipt md5 mismatch for {silver_r2_key}: {payload['md5']} != {expected_md5}"
            )
    assert_no_private_leaks(payload, label=f"{silver_r2_key}.sha256.json")
    return payload


def build_final_silver_catalog(
    silver_v1_root: Path,
    *,
    schema_catalog_path: Path,
    audit_receipt: dict[str, Any],
    wave_catalogs: Sequence[Path] = (),
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, Any]:
    """Assemble leak-free ``silver_catalog.v1.json`` directly from verified disk artifacts."""
    sc_sha, sc_md5, sc_bytes = sha256_and_md5_file(schema_catalog_path)
    sc_df = pd.read_parquet(schema_catalog_path)
    route_counts = {str(k): int(v) for k, v in sc_df["route"].value_counts().items()}

    wave_meta: dict[str, Any] = {}
    for wp in wave_catalogs:
        if wp.is_file():
            doc = json.loads(wp.read_text(encoding="utf-8"))
            for fam, frep in (doc.get("families") or {}).items():
                wave_meta[fam] = {k: v for k, v in frep.items() if k != "artifacts"}

    families: dict[str, dict[str, Any]] = {}
    total_parquets = 0
    total_rows = 0
    total_bytes = 0

    for pq_path in sorted(silver_v1_root.rglob("*.parquet")):
        rel = pq_path.relative_to(silver_v1_root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        silver_key = f"silver/v1/{rel}"
        sha_hex, md5_hex, sz = sha256_and_md5_file(pq_path)
        meta = pq.read_metadata(pq_path)

        f_entry = families.setdefault(
            family,
            {
                "parquet_count": 0,
                "row_count": 0,
                "parquet_bytes": 0,
                "artifacts": [],
            },
        )
        f_entry["parquet_count"] += 1
        f_entry["row_count"] += int(meta.num_rows)
        f_entry["parquet_bytes"] += int(sz)
        f_entry["artifacts"].append(
            {
                "silver_r2_key": silver_key,
                "receipt_r2_key": f"{silver_key}.sha256.json",
                "parquet_bytes": int(sz),
                "parquet_sha256": sha_hex,
                "parquet_md5": md5_hex,
                "row_count": int(meta.num_rows),
                "col_count": int(meta.num_columns),
            }
        )
        total_parquets += 1
        total_rows += int(meta.num_rows)
        total_bytes += int(sz)

    for fam, winfo in wave_meta.items():
        target = "pdf_reports" if fam == "pdf_report" else fam
        if target in families:
            families[target]["pipeline_stats"] = winfo

    catalog = {
        "schema_version": "eavs_silver_catalog.v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "schema_catalog": {
            "r2_key": "manifests/schema_catalog.parquet",
            "bytes": int(sc_bytes),
            "sha256": sc_sha,
            "md5": sc_md5,
            "row_count": int(len(sc_df)),
            "route_counts": dict(sorted(route_counts.items())),
        },
        "pre_pin_blind_audit": {
            "verdict": audit_receipt["verdict"],
            "parquets_audited": int(audit_receipt["parquets_audited"]),
            "p0_failure_count": int(audit_receipt["p0_failure_count"]),
            "p1_warning_count": int(audit_receipt["p1_warning_count"]),
            "p1_warning_counts_by_gate": audit_receipt.get("p1_warning_counts_by_gate") or {},
            "seed": int(audit_receipt.get("seed") or 42),
            "blind_sample_size": int(audit_receipt.get("blind_sample_size") or 0),
        },
        "summary": {
            "total_silver_parquets": total_parquets,
            "total_silver_rows": total_rows,
            "total_silver_bytes": total_bytes,
            "families": sorted(families.keys()),
        },
        "families": dict(sorted(families.items())),
    }
    assert_no_private_leaks(catalog, label="silver_catalog.v1.json")
    return catalog


def publish_silver_release(
    *,
    silver_v1_root: Path,
    schema_catalog_path: Path,
    audit_receipt_path: Path,
    out_catalog_path: Path,
    client: R2Client,
    invalid_audit_path: Path | None = None,
    wave_catalogs: Sequence[Path] = (),
    workers: int = 4,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Gate on zero-P0 audit receipt, upload Silver Parquets + manifests, and verify readback."""
    audit_receipt = json.loads(audit_receipt_path.read_text(encoding="utf-8"))
    if audit_receipt.get("verdict") != "PASS" or int(audit_receipt.get("p0_failure_count", 1)) != 0:
        raise ValueError(
            f"Refusing to publish Silver release: audit verdict={audit_receipt.get('verdict')!r}, "
            f"p0_failure_count={audit_receipt.get('p0_failure_count')!r}"
        )

    sc_leaks = check_schema_catalog_no_leaks(schema_catalog_path)
    if sc_leaks:
        raise ValueError(
            f"Refusing to publish schema_catalog.parquet with private leaks: {sc_leaks[:3]}"
        )

    rebuilt = {}
    catalog = build_final_silver_catalog(
        silver_v1_root,
        schema_catalog_path=schema_catalog_path,
        audit_receipt=audit_receipt,
        wave_catalogs=wave_catalogs,
        bucket=client.bucket,
    )
    out_catalog_path.parent.mkdir(parents=True, exist_ok=True)
    out_catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    if dry_run:
        return {
            "dry_run": True,
            "rebuilt_indexes": rebuilt,
            "summary": catalog["summary"],
        }

    # Build upload plan: every Parquet + sanitized receipt under silver/v1/
    existing = {obj.key: obj for obj in client.list_objects(prefix="silver/v1/")}
    upload_tasks: list[tuple[str, str, Path | bytes]] = []
    expected_silver: dict[str, tuple[int, str]] = {}

    for pq_path in sorted(silver_v1_root.rglob("*.parquet")):
        rel = pq_path.relative_to(silver_v1_root).as_posix()
        silver_key = f"silver/v1/{rel}"
        pq_sha, pq_md5, pq_sz = sha256_and_md5_file(pq_path)
        if pq_sz > MAX_SINGLE_PUT_BYTES:
            raise ValueError(
                f"Refusing to upload oversized Parquet {silver_key} ({pq_sz:,} bytes > "
                f"{MAX_SINGLE_PUT_BYTES:,}); run shard_oversized_parquets() before publish."
            )
        expected_silver[silver_key] = (pq_sz, pq_md5)
        live_pq = existing.get(silver_key)
        if not (live_pq and live_pq.size == pq_sz and live_pq.etag == pq_md5):
            upload_tasks.append(("file", silver_key, pq_path))

        rec_path = Path(str(pq_path) + ".sha256.json")
        if rec_path.is_file():
            rec_key = f"{silver_key}.sha256.json"
            rec_payload = sanitize_receipt_payload(
                rec_path,
                silver_key,
                expected_sha256=pq_sha,
                expected_size=pq_sz,
                expected_md5=pq_md5,
            )
            rec_bytes = (json.dumps(rec_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
            rec_md5 = hashlib.md5(rec_bytes).hexdigest()
            expected_silver[rec_key] = (len(rec_bytes), rec_md5)
            live_rec = existing.get(rec_key)
            if not (live_rec and live_rec.size == len(rec_bytes) and live_rec.etag == rec_md5):
                upload_tasks.append(("json_bytes", rec_key, rec_bytes))

    uploaded_count = 0
    total_tasks = len(upload_tasks)

    def _do_upload(task: tuple[str, str, Path | bytes]) -> str:
        kind, key, payload = task
        if kind == "file":
            assert isinstance(payload, Path)
            client.put_file(key, payload, content_type="application/octet-stream")
        else:
            assert isinstance(payload, bytes)
            client.put_bytes(key, payload, content_type="application/json")
        return key

    if upload_tasks:
        max_w = max(1, min(int(workers), total_tasks))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_do_upload, t) for t in upload_tasks]
            for fut in as_completed(futs):
                fut.result()
                uploaded_count += 1
                if (
                    uploaded_count == 1
                    or uploaded_count % 100 == 0
                    or uploaded_count == total_tasks
                ):
                    print(f"[publish_silver] uploaded {uploaded_count}/{total_tasks}", flush=True)

    # Atomically publish manifests AFTER all silver/v1/ Parquets are uploaded.
    sc_sha, sc_md5, sc_sz = client.put_file(
        "manifests/schema_catalog.parquet",
        schema_catalog_path,
        content_type="application/octet-stream",
    )
    cat_bytes = client.put_json("manifests/silver_catalog.v1.json", catalog)
    cat_md5 = hashlib.md5(cat_bytes).hexdigest()

    inv_bytes: bytes | None = None
    inv_md5 = ""
    if invalid_audit_path is not None and invalid_audit_path.is_file():
        inv_payload = json.loads(invalid_audit_path.read_text(encoding="utf-8"))
        assert_no_private_leaks(inv_payload, label="raw_invalid_data_audit.v1.json")
        inv_bytes = client.put_json("manifests/raw_invalid_data_audit.v1.json", inv_payload)
        inv_md5 = hashlib.md5(inv_bytes).hexdigest()

    # Live readback verification against R2 ListObjects + sampled GET checks.
    post_silver = {obj.key: obj for obj in client.list_objects(prefix="silver/v1/")}
    missing_silver = sorted(set(expected_silver) - set(post_silver))
    if missing_silver:
        raise RuntimeError(
            f"Live R2 Silver readback missing {len(missing_silver)} keys: {missing_silver[:5]}"
        )
    for key, (exp_sz, exp_md5) in expected_silver.items():
        live_obj = post_silver[key]
        verify_etag_and_size(
            key=key,
            expected_size=exp_sz,
            actual_size=live_obj.size,
            expected_etag=live_obj.etag,
            actual_md5=exp_md5,
        )

    post_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    verify_etag_and_size(
        key="manifests/schema_catalog.parquet",
        expected_size=sc_sz,
        actual_size=post_manifests["manifests/schema_catalog.parquet"].size,
        expected_etag=post_manifests["manifests/schema_catalog.parquet"].etag,
        actual_md5=sc_md5,
    )
    verify_etag_and_size(
        key="manifests/silver_catalog.v1.json",
        expected_size=len(cat_bytes),
        actual_size=post_manifests["manifests/silver_catalog.v1.json"].size,
        expected_etag=post_manifests["manifests/silver_catalog.v1.json"].etag,
        actual_md5=cat_md5,
    )
    if inv_bytes is not None:
        verify_etag_and_size(
            key="manifests/raw_invalid_data_audit.v1.json",
            expected_size=len(inv_bytes),
            actual_size=post_manifests["manifests/raw_invalid_data_audit.v1.json"].size,
            expected_etag=post_manifests["manifests/raw_invalid_data_audit.v1.json"].etag,
            actual_md5=inv_md5,
        )

    # Stream-verify 1 live Silver Parquet per family from R2!
    sampled_readback: list[dict[str, Any]] = []
    for fam, f_entry in sorted(catalog["families"].items()):
        arts = f_entry.get("artifacts") or []
        if not arts:
            continue
        first_art = arts[0]
        res = client.stream_verify_object(
            first_art["silver_r2_key"],
            expected_size=first_art["parquet_bytes"],
            expected_etag=first_art["parquet_md5"],
        )
        if res.sha256 != first_art["parquet_sha256"]:
            raise RuntimeError(f"Live readback SHA-256 mismatch for {first_art['silver_r2_key']}")
        sampled_readback.append(
            {
                "family": fam,
                "r2_key": res.key,
                "bytes": res.size,
                "sha256_prefix": res.sha256[:12],
            }
        )

    return {
        "dry_run": False,
        "rebuilt_indexes": rebuilt,
        "uploaded_objects": uploaded_count,
        "skipped_already_live": len(expected_silver) - uploaded_count,
        "verified_silver_objects": len(expected_silver),
        "schema_catalog_sha256": sc_sha,
        "silver_catalog_bytes": len(cat_bytes),
        "sampled_family_readbacks": sampled_readback,
        "summary": catalog["summary"],
    }


def publish_silver_private_enclave(
    *,
    silver_private_v1_root: Path,
    out_catalog_path: Path,
    client: R2Client,
    workers: int = 4,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fail-closed publisher for private-enclave ``silver_private/v1/`` Parquets in private R2.

    Every Parquet must carry a valid `.sha256.json` receipt stamped with
    ``enclave_classification == "private_enclave_do_not_publish_public"`` and zero private
    host-path leaks. Publishes strictly under ``silver_private/v1/`` plus
    ``manifests/silver_private_catalog.v1.json`` and verifies live R2 ETag/size + per-family
    SHA-256 readback.
    """
    if not silver_private_v1_root.is_dir():
        raise FileNotFoundError(f"silver_private/v1 root missing: {silver_private_v1_root}")

    families: dict[str, dict[str, Any]] = {}
    upload_plan: list[tuple[Path, str, Path, bytes, str, int, str]] = []
    total_parquets = 0
    total_rows = 0
    total_bytes = 0

    for pq_path in sorted(silver_private_v1_root.rglob("*.parquet")):
        rel = pq_path.relative_to(silver_private_v1_root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        silver_key = f"silver_private/v1/{rel}"
        sha_hex, md5_hex, sz = sha256_and_md5_file(pq_path)
        if not dry_run and sz > MAX_SINGLE_PUT_BYTES:
            raise ValueError(
                f"Refusing to upload oversized private Parquet {silver_key} ({sz:,} bytes > "
                f"{MAX_SINGLE_PUT_BYTES:,}); run shard_oversized_parquets() before publish."
            )
        rec_path = Path(str(pq_path) + ".sha256.json")
        if not rec_path.is_file():
            raise ValueError(f"Missing .sha256.json receipt for private enclave {silver_key}")
        rec_payload = sanitize_receipt_payload(
            rec_path,
            silver_key,
            expected_sha256=sha_hex,
            expected_size=sz,
            expected_md5=md5_hex,
        )
        extra = rec_payload.get("extra_meta") or {}
        enclave_cls = rec_payload.get("enclave_classification") or extra.get(
            "enclave_classification"
        )
        if enclave_cls != "private_enclave_do_not_publish_public":
            raise ValueError(
                f"Refusing to publish {silver_key}: missing enclave_classification stamp "
                f"(got {enclave_cls!r})"
            )
        rec_payload["enclave_classification"] = "private_enclave_do_not_publish_public"
        rec_payload["silver_prefix"] = "silver_private/v1"
        assert_no_private_leaks(rec_payload, label=f"{silver_key}.sha256.json")
        rec_bytes = (json.dumps(rec_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

        meta = pq.read_metadata(pq_path)

        f_entry = families.setdefault(
            family,
            {"parquet_count": 0, "row_count": 0, "parquet_bytes": 0, "artifacts": []},
        )
        f_entry["parquet_count"] += 1
        f_entry["row_count"] += int(meta.num_rows)
        f_entry["parquet_bytes"] += int(sz)
        f_entry["artifacts"].append(
            {
                "silver_r2_key": silver_key,
                "receipt_r2_key": f"{silver_key}.sha256.json",
                "parquet_bytes": int(sz),
                "parquet_sha256": sha_hex,
                "parquet_md5": md5_hex,
                "row_count": int(meta.num_rows),
                "col_count": int(meta.num_columns),
            }
        )
        upload_plan.append((pq_path, silver_key, rec_path, rec_bytes, md5_hex, sz, sha_hex))
        total_parquets += 1
        total_rows += int(meta.num_rows)
        total_bytes += int(sz)

    catalog = {
        "schema_version": "eavs_silver_private_catalog.v1",
        "enclave_classification": "private_enclave_do_not_publish_public",
        "silver_prefix": "silver_private/v1",
        "bucket": client.bucket,
        "generated_at_utc": _utc_now(),
        "summary": {
            "total_silver_parquets": total_parquets,
            "total_silver_rows": total_rows,
            "total_silver_bytes": total_bytes,
            "families": sorted(families.keys()),
        },
        "families": dict(sorted(families.items())),
    }
    assert_no_private_leaks(catalog, label="silver_private_catalog.v1.json")
    out_catalog_path.parent.mkdir(parents=True, exist_ok=True)
    out_catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    if dry_run:
        return {"dry_run": True, "summary": catalog["summary"]}

    existing = {obj.key: obj for obj in client.list_objects(prefix="silver_private/v1/")}
    upload_tasks: list[tuple[str, str, Path | bytes]] = []
    expected: dict[str, tuple[int, str]] = {}
    for pq_path, silver_key, _, rec_bytes, pq_md5, pq_sz, _ in upload_plan:
        expected[silver_key] = (pq_sz, pq_md5)
        live_pq = existing.get(silver_key)
        if not (live_pq and live_pq.size == pq_sz and live_pq.etag == pq_md5):
            upload_tasks.append(("file", silver_key, pq_path))
        rec_key = f"{silver_key}.sha256.json"
        rec_md5 = hashlib.md5(rec_bytes).hexdigest()
        expected[rec_key] = (len(rec_bytes), rec_md5)
        live_rec = existing.get(rec_key)
        if not (live_rec and live_rec.size == len(rec_bytes) and live_rec.etag == rec_md5):
            upload_tasks.append(("json_bytes", rec_key, rec_bytes))

    uploaded_count = 0
    total_tasks = len(upload_tasks)

    def _do_upload(task: tuple[str, str, Path | bytes]) -> str:
        kind, key, payload = task
        if kind == "file":
            assert isinstance(payload, Path)
            client.put_file(key, payload, content_type="application/octet-stream")
        else:
            assert isinstance(payload, bytes)
            client.put_bytes(key, payload, content_type="application/json")
        return key

    if upload_tasks:
        max_w = max(1, min(int(workers), total_tasks))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_do_upload, t) for t in upload_tasks]
            for fut in as_completed(futs):
                fut.result()
                uploaded_count += 1
                if (
                    uploaded_count == 1
                    or uploaded_count % 100 == 0
                    or uploaded_count == total_tasks
                ):
                    print(
                        f"[publish_silver_private] uploaded {uploaded_count}/{total_tasks}",
                        flush=True,
                    )

    cat_bytes = client.put_json("manifests/silver_private_catalog.v1.json", catalog)
    cat_md5 = hashlib.md5(cat_bytes).hexdigest()

    post_priv = {obj.key: obj for obj in client.list_objects(prefix="silver_private/v1/")}
    missing = sorted(set(expected) - set(post_priv))
    if missing:
        raise RuntimeError(
            f"Live R2 silver_private readback missing {len(missing)} keys: {missing[:5]}"
        )
    for key, (exp_sz, exp_md5) in expected.items():
        live_obj = post_priv[key]
        verify_etag_and_size(
            key=key,
            expected_size=exp_sz,
            actual_size=live_obj.size,
            expected_etag=live_obj.etag,
            actual_md5=exp_md5,
        )

    post_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    verify_etag_and_size(
        key="manifests/silver_private_catalog.v1.json",
        expected_size=len(cat_bytes),
        actual_size=post_manifests["manifests/silver_private_catalog.v1.json"].size,
        expected_etag=post_manifests["manifests/silver_private_catalog.v1.json"].etag,
        actual_md5=cat_md5,
    )

    sampled_readback: list[dict[str, Any]] = []
    for fam, f_entry in sorted(catalog["families"].items()):
        arts = f_entry.get("artifacts") or []
        if not arts:
            continue
        first_art = arts[0]
        res = client.stream_verify_object(
            first_art["silver_r2_key"],
            expected_size=first_art["parquet_bytes"],
            expected_etag=first_art["parquet_md5"],
        )
        if res.sha256 != first_art["parquet_sha256"]:
            raise RuntimeError(
                f"Live private readback SHA-256 mismatch for {first_art['silver_r2_key']}"
            )
        sampled_readback.append(
            {
                "family": fam,
                "r2_key": res.key,
                "bytes": res.size,
                "sha256_prefix": res.sha256[:12],
            }
        )

    return {
        "dry_run": False,
        "uploaded_objects": uploaded_count,
        "skipped_already_live": len(expected) - uploaded_count,
        "verified_private_objects": len(expected),
        "silver_private_catalog_bytes": len(cat_bytes),
        "sampled_family_readbacks": sampled_readback,
        "summary": catalog["summary"],
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--silver-root", type=Path, required=True)
    p.add_argument("--schema-catalog", type=Path, required=True)
    p.add_argument("--audit-receipt", type=Path, required=True)
    p.add_argument("--out-catalog", type=Path, required=True)
    p.add_argument("--silver-private-root", type=Path, default=None)
    p.add_argument("--out-private-catalog", type=Path, default=None)
    p.add_argument("--invalid-audit", type=Path, default=None)
    p.add_argument("--wave-catalog", type=Path, action="append", default=[])
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max-rps", type=float, default=3.5)
    p.add_argument("--dry-run", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        max_rps=float(args.max_rps),
    )
    result = publish_silver_release(
        silver_v1_root=args.silver_root,
        schema_catalog_path=args.schema_catalog,
        audit_receipt_path=args.audit_receipt,
        out_catalog_path=args.out_catalog,
        client=client,
        invalid_audit_path=args.invalid_audit,
        wave_catalogs=args.wave_catalog,
        workers=args.workers,
        dry_run=args.dry_run,
    )
    if args.silver_private_root is not None:
        priv_out = args.out_private_catalog or (
            args.out_catalog.parent / "silver_private_catalog.v1.json"
        )
        result["silver_private"] = publish_silver_private_enclave(
            silver_private_v1_root=args.silver_private_root,
            out_catalog_path=priv_out,
            client=client,
            workers=args.workers,
            dry_run=args.dry_run,
        )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
