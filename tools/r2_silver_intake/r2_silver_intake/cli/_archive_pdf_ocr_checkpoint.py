"""Content-addressed resume state, bounded sharding, and atomic publish for archive PDF OCR.

Dependency tier: stdlib, ``pandas``, ``pyarrow``, and local ``_pdf_ocr_checkpoint`` / ``writers``
helpers; zero R2 network side effects.
Main entrypoints: ``make_archive_resume_key``, ``archive_checkpoint_paths``,
``load_archive_resume_state``, ``append_archive_checkpoint_batch``, and
``finalize_archive_silver_pair``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli._pdf_ocr_checkpoint import (
    PARQUET_BATCH_ROW_GROUP_SIZE,
    PARQUET_COMPRESSION,
    PARQUET_COMPRESSION_LEVEL,
    ResumeKey,
    make_resume_key,
    write_parquet_bounded,
)
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION
from r2_silver_intake.intake.adapters.pdf_ocr import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    ocr_results_to_frames,
)
from r2_silver_intake.intake.writers import stamp_parquet_receipt
from r2_silver_intake.io_utils import apply_default_file_mode

ArchiveResumeKey = tuple[ResumeKey, str]


def safe_str_field(val: Any) -> str:
    if val is None or pd.isna(val):
        return ""
    return str(val).strip()


def row_etag(row: Mapping[str, Any]) -> str:
    return (safe_str_field(row.get("source_etag")) or safe_str_field(row.get("etag"))).lower()


def split_archive_member_key(source_r2_key: str) -> tuple[str, str]:
    """Split ``<parent_r2_key>::<member_path>`` into ``(parent_key, member_path)``."""
    if "::" in source_r2_key:
        parent, member = source_r2_key.split("::", 1)
        return parent.strip(), member.strip()
    return source_r2_key.strip(), ""


def make_archive_resume_key(
    *,
    source_r2_key: str,
    source_sha256: str,
    source_etag: str,
    ocr_engine: str,
    ocr_version: str,
    dpi: int,
) -> ArchiveResumeKey:
    """Build composite resume key ``((r2_key, sha256, engine, version, dpi), etag)``."""
    return (
        make_resume_key(
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            ocr_engine=ocr_engine,
            ocr_version=ocr_version,
            dpi=dpi,
        ),
        str(source_etag or "").strip().lower(),
    )


def archive_checkpoint_paths(out_dir: Path, summary_filename: str) -> tuple[Path, Path]:
    """Return per-output-file ``(checkpoint_jsonl_path, shard_dir_path)``."""
    stem = Path(summary_filename).stem
    return out_dir / f".{stem}.checkpoint.v1.jsonl", out_dir / f".{stem}.ocr_batches"


def _load_receipt_meta(receipt_path: Path) -> tuple[str, str, int | None, str]:
    """Read ``(extractor_tool, parser_version, dpi, visibility)`` from a receipt JSON."""
    if not receipt_path.is_file():
        return "", "", None, ""
    try:
        rec = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "", "", None, ""
    extra = rec.get("extra_meta") if isinstance(rec.get("extra_meta"), dict) else {}
    engine = str(extra.get("extractor_tool") or "").strip()
    version = str(rec.get("parser_version") or "").strip()
    raw_dpi = extra.get("dpi")
    dpi = int(raw_dpi) if isinstance(raw_dpi, (int, str)) and str(raw_dpi).isdigit() else None
    visibility = str(rec.get("visibility") or "").strip().lower()
    return engine, version, dpi, visibility


def _parse_batch_ordinal(path: Path, prefix: str) -> int:
    stem = path.stem.removeprefix(prefix)
    if stem.startswith("b") and stem[1:].isdigit():
        return int(stem[1:])
    return 0


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    """Write formatted JSON atomically via temp file + ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
        mode="w",
        encoding="utf-8",
    ) as tmp_fh:
        tmp_path = Path(tmp_fh.name)
        tmp_fh.write(json.dumps(dict(payload), indent=2, sort_keys=True) + "\n")
        tmp_fh.flush()
        os.fsync(tmp_fh.fileno())
    try:
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def load_archive_resume_state(
    *,
    out_dir: Path,
    summary_filename: str,
    tables_filename: str,
    ocr_engine: str,
    ocr_version: str,
    dpi: int,
    max_pages: int,
    private_enclave: bool,
) -> dict[str, Any]:
    """Load content-addressed resume state matching ``(engine, version, dpi, visibility)``."""
    ckpt_path, shard_dir = archive_checkpoint_paths(out_dir, summary_filename)
    sum_pq = out_dir / summary_filename
    tbl_pq = out_dir / tables_filename
    sum_rec = out_dir / f"{summary_filename}.sha256.json"
    expected_vis = "private" if private_enclave else "public"

    completed: set[ArchiveResumeKey] = set()
    pii_blocked: set[str] = set()
    kept_summary_keys: set[str] = set()
    matching_batch_ids: set[str] = set()
    latest_by_key: dict[str, dict[str, Any]] = {}
    max_batch_idx = 0

    def _is_terminal(disp: str, rec: Mapping[str, Any]) -> bool:
        if disp == "pii_blocked":
            return not private_enclave
        if disp == "complete":
            return not bool(rec.get("truncated"))
        if disp == "truncated_deferred":
            return int(max_pages) > 0 and int(rec.get("max_pages") or 0) == int(max_pages)
        return False

    if ckpt_path.is_file():
        for raw_line in ckpt_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            bid = str(rec.get("batch_id") or "")
            if bid.startswith("b") and bid[1:].isdigit():
                max_batch_idx = max(max_batch_idx, int(bid[1:]))
            rk_s = str(rec.get("source_r2_key") or "").strip()
            eng = str(rec.get("ocr_engine") or "").strip()
            ver = str(rec.get("ocr_version") or "").strip()
            rec_dpi = rec.get("dpi")
            if not rk_s or not isinstance(rec_dpi, int):
                continue
            if (eng, ver, rec_dpi) != (ocr_engine, ocr_version, int(dpi)):
                continue
            latest_by_key[rk_s] = rec

    # Derive terminal state strictly from each key's latest matching checkpoint record so
    # rollbacks (v1 -> v2 -> v1) and complete -> needs_ocr_retry transitions stay exact.
    for rk_s, rec in latest_by_key.items():
        disp = str(rec.get("disposition") or "")
        if not _is_terminal(disp, rec):
            continue
        ark = make_archive_resume_key(
            source_r2_key=rk_s,
            source_sha256=str(rec.get("source_sha256") or "").strip().lower(),
            source_etag=str(rec.get("source_etag") or "").strip().lower(),
            ocr_engine=ocr_engine,
            ocr_version=ocr_version,
            dpi=int(dpi),
        )
        completed.add(ark)
        if disp == "pii_blocked":
            pii_blocked.add(rk_s)
        elif disp == "complete":
            kept_summary_keys.add(rk_s)
            bid = str(rec.get("batch_id") or "")
            if bid:
                matching_batch_ids.add(bid)

    sum_shards: list[Path] = []
    tbl_shards: list[Path] = []
    if shard_dir.is_dir():
        for sh in sorted(shard_dir.glob("sum_b*.parquet")):
            ord_idx = _parse_batch_ordinal(sh, "sum_")
            if ord_idx > 0:
                max_batch_idx = max(max_batch_idx, ord_idx)
            if sh.stem.removeprefix("sum_") in matching_batch_ids:
                sum_shards.append(sh)
        for sh in sorted(shard_dir.glob("tbl_b*.parquet")):
            if sh.stem.removeprefix("tbl_") in matching_batch_ids:
                tbl_shards.append(sh)

    rec_eng, rec_ver, rec_dpi, rec_vis = _load_receipt_meta(sum_rec)
    receipt_matches = (rec_eng, rec_ver, rec_dpi, rec_vis) == (
        ocr_engine,
        ocr_version,
        int(dpi),
        expected_vis,
    )
    prev_sum_path = sum_pq if (sum_pq.is_file() and receipt_matches) else None
    prev_tbl_path = tbl_pq if (tbl_pq.is_file() and receipt_matches) else None
    previous_summary_keys: set[str] = set()
    if prev_sum_path is not None:
        pf = pq.ParquetFile(prev_sum_path)
        cols = ["source_r2_key", "source_sha256", "needs_ocr"]
        has_pii_col = "pii_flagged" in pf.schema_arrow.names
        if has_pii_col:
            cols.append("pii_flagged")
        prev_df = pd.read_parquet(prev_sum_path, columns=cols)
        for row in prev_df.itertuples(index=False):
            rk_s = safe_str_field(row.source_r2_key)
            if not rk_s:
                continue
            previous_summary_keys.add(rk_s)
            if not private_enclave and (
                not has_pii_col or pd.isna(row.pii_flagged) or row.pii_flagged
            ):
                pii_blocked.add(rk_s)
                kept_summary_keys.discard(rk_s)
                continue
            if rk_s in latest_by_key or bool(row.needs_ocr):
                continue
            if private_enclave or rk_s not in pii_blocked:
                completed.add(
                    make_archive_resume_key(
                        source_r2_key=rk_s,
                        source_sha256=safe_str_field(row.source_sha256).lower(),
                        source_etag="",
                        ocr_engine=ocr_engine,
                        ocr_version=ocr_version,
                        dpi=dpi,
                    )
                )
                kept_summary_keys.add(rk_s)

    return {
        "completed": completed,
        "pii_blocked": pii_blocked,
        "kept_summary_keys": kept_summary_keys,
        "previous_summary_keys": previous_summary_keys | kept_summary_keys,
        "prev_sum_path": prev_sum_path,
        "prev_tbl_path": prev_tbl_path,
        "prior_sum_shards": sum_shards,
        "prior_tbl_shards": tbl_shards,
        "next_batch_index": max_batch_idx + 1,
    }


def append_archive_checkpoint_batch(
    *,
    batch_id: str,
    parent_accepted: Sequence[tuple[pd.DataFrame, dict[str, Any]]],
    parent_events: Sequence[dict[str, Any]],
    shard_dir: Path,
    ckpt_path: Path,
    ocr_engine: str,
    ocr_version: str,
    dpi: int,
) -> tuple[Path | None, Path | None]:
    """Write bounded ZSTD-3 Parquet shards for one parent and fsync checkpoint JSONL events."""
    sum_shard: Path | None = None
    tbl_shard: Path | None = None
    if parent_accepted:
        new_sum, new_tbl = ocr_results_to_frames(parent_accepted)
        if not new_sum.empty:
            sum_shard = shard_dir / f"sum_{batch_id}.parquet"
            write_parquet_bounded(new_sum, sum_shard, PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA)
        if not new_tbl.empty:
            tbl_shard = shard_dir / f"tbl_{batch_id}.parquet"
            write_parquet_bounded(new_tbl, tbl_shard, PDF_TABLE_ROWS_ARROW_SCHEMA)
    if parent_events:
        append_archive_checkpoint_events(
            events=parent_events,
            ckpt_path=ckpt_path,
            batch_id=batch_id,
            ocr_engine=ocr_engine,
            ocr_version=ocr_version,
            dpi=dpi,
        )
    return sum_shard, tbl_shard


def append_archive_checkpoint_events(
    *,
    events: Sequence[dict[str, Any]],
    ckpt_path: Path,
    batch_id: str,
    ocr_engine: str,
    ocr_version: str,
    dpi: int,
) -> None:
    """Persist sanitized JSONL checkpoint events with immediate ``fsync``."""
    if not events:
        return
    ckpt_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for ev in events:
        payload = dict(ev)
        payload["ocr_engine"] = ocr_engine
        payload["ocr_version"] = ocr_version
        payload["dpi"] = int(dpi)
        payload["batch_id"] = batch_id
        assert_no_private_leaks(payload, label=ckpt_path.name)
        lines.append(json.dumps(payload, sort_keys=True))
    with ckpt_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _stream_latest_parquet_sources(
    *,
    sources: Sequence[tuple[Path, bool, set[str] | None, int]],
    schema: pa.Schema,
    out_path: Path,
    always_drop_prior: set[str] | frozenset[str],
    always_drop_new: set[str] | frozenset[str],
    min_ordinal_by_key: Mapping[str, int] | None = None,
    sort_by_source_key: bool = False,
) -> int:
    """Stream deduplicated Parquet sources in O(K) RAM (last source wins per key)."""
    active = [entry for entry in sources if entry[0].is_file()]
    latest_source_idx: dict[str, int] = {}
    for src_idx, (src, is_prior, keep_only, ordinal) in enumerate(active):
        drop_set = always_drop_prior if is_prior else always_drop_new
        pf = pq.ParquetFile(src)
        for batch in pf.iter_batches(
            columns=["source_r2_key"], batch_size=PARQUET_BATCH_ROW_GROUP_SIZE
        ):
            for raw_k in batch.column("source_r2_key").to_pylist():
                k = str(raw_k)
                if (
                    k not in drop_set
                    and (keep_only is None or k in keep_only)
                    and (min_ordinal_by_key is None or ordinal >= min_ordinal_by_key.get(k, -1))
                ):
                    latest_source_idx[k] = src_idx

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=out_path.parent,
        prefix=f".{out_path.name}.",
        suffix=".tmp",
        delete=False,
    ) as tmp_fh:
        tmp_path = Path(tmp_fh.name)

    rows_written = 0
    writer: pq.ParquetWriter | None = None
    try:
        writer = pq.ParquetWriter(
            tmp_path,
            schema,
            compression=PARQUET_COMPRESSION,
            compression_level=PARQUET_COMPRESSION_LEVEL,
            write_statistics=False,
        )
        for src_idx, (src, is_prior, keep_only, ordinal) in enumerate(active):
            drop_set = always_drop_prior if is_prior else always_drop_new
            pf = pq.ParquetFile(src)
            for batch in pf.iter_batches(batch_size=PARQUET_BATCH_ROW_GROUP_SIZE):
                if batch.num_rows == 0:
                    continue
                tbl = pa.Table.from_batches([batch], schema=pf.schema_arrow).select(schema.names)
                if tbl.schema != schema:
                    tbl = tbl.cast(schema)
                keys_col = tbl.column("source_r2_key").to_pylist()
                keep_idx = [
                    i
                    for i, raw_k in enumerate(keys_col)
                    if (k := str(raw_k)) not in drop_set
                    and latest_source_idx.get(k) == src_idx
                    and (keep_only is None or k in keep_only)
                    and (min_ordinal_by_key is None or ordinal >= min_ordinal_by_key.get(k, -1))
                ]
                if not keep_idx:
                    continue
                if len(keep_idx) < tbl.num_rows:
                    tbl = tbl.take(pa.array(keep_idx, type=pa.int64()))
                writer.write_table(tbl, row_group_size=PARQUET_BATCH_ROW_GROUP_SIZE)
                rows_written += tbl.num_rows
        writer.close()
        writer = None
        if sort_by_source_key and rows_written > 1:
            sorted_tbl = pq.read_table(tmp_path).sort_by([("source_r2_key", "ascending")])
            pq.write_table(
                sorted_tbl,
                tmp_path,
                compression=PARQUET_COMPRESSION,
                compression_level=PARQUET_COMPRESSION_LEVEL,
                row_group_size=PARQUET_BATCH_ROW_GROUP_SIZE,
                write_statistics=False,
            )
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, out_path)
    except BaseException:
        if writer is not None:
            writer.close()
        tmp_path.unlink(missing_ok=True)
        raise
    return rows_written


def _build_source_entries(
    *,
    prev_path: Path | None,
    prior_shards: Sequence[Path],
    new_shards: Sequence[Path],
    shard_prefix: str,
    keep_only_prior_shards: set[str] | None,
) -> list[tuple[Path, bool, set[str] | None, int]]:
    entries: list[tuple[Path, bool, set[str] | None, int]] = []
    if prev_path is not None and prev_path.is_file():
        entries.append((prev_path, True, None, 0))
    for sh in prior_shards:
        if sh.is_file():
            entries.append(
                (sh, True, keep_only_prior_shards, _parse_batch_ordinal(sh, shard_prefix))
            )
    for sh in new_shards:
        if sh.is_file():
            entries.append((sh, False, None, _parse_batch_ordinal(sh, shard_prefix)))
    return entries


def finalize_archive_silver_pair(
    *,
    out_dir: Path,
    summary_filename: str,
    tables_filename: str,
    bucket: str,
    extractor_tool: str,
    parser_version: str,
    dpi: int,
    max_pages: int,
    private_enclave: bool,
    pii_blocked_keys: set[str],
    evict_keys: set[str] | frozenset[str] = frozenset(),
    reprocessed_keys: set[str] | frozenset[str] = frozenset(),
    prev_sum_path: Path | None,
    prev_tbl_path: Path | None,
    prior_sum_shards: Sequence[Path],
    prior_tbl_shards: Sequence[Path],
    new_sum_shards: Sequence[Path],
    new_tbl_shards: Sequence[Path],
    kept_summary_keys: set[str],
    shard_dir: Path,
) -> tuple[int, int]:
    """Stream-publish final archive Silver Parquets + receipts once in O(N) I/O and O(K) RAM."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sum_out = out_dir / summary_filename
    tbl_out = out_dir / tables_filename

    pii_drop = set(evict_keys) if private_enclave else (set(pii_blocked_keys) | set(evict_keys))
    prior_allow = set(kept_summary_keys) - pii_drop

    sum_entries = _build_source_entries(
        prev_path=prev_sum_path,
        prior_shards=prior_sum_shards,
        new_shards=new_sum_shards,
        shard_prefix="sum_",
        keep_only_prior_shards=prior_allow,
    )
    tbl_entries = _build_source_entries(
        prev_path=prev_tbl_path,
        prior_shards=prior_tbl_shards,
        new_shards=new_tbl_shards,
        shard_prefix="tbl_",
        keep_only_prior_shards=prior_allow,
    )

    # Track the latest summary batch ordinal per key so a doc reprocessed to 0 tables (including
    # across a crash-after-shard + resume) drops all stale table rows from strictly earlier batches.
    latest_sum_ord: dict[str, int] = {}
    for src, _, keep_only, ordinal in sum_entries:
        if not src.is_file():
            continue
        pf = pq.ParquetFile(src)
        for batch in pf.iter_batches(
            columns=["source_r2_key"], batch_size=PARQUET_BATCH_ROW_GROUP_SIZE
        ):
            for raw_k in batch.column("source_r2_key").to_pylist():
                k = str(raw_k)
                if keep_only is None or k in keep_only:
                    if ordinal >= latest_sum_ord.get(k, -1):
                        latest_sum_ord[k] = ordinal

    sum_rows = _stream_latest_parquet_sources(
        sources=sum_entries,
        schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        out_path=sum_out,
        always_drop_prior=pii_drop,
        always_drop_new=pii_drop,
        sort_by_source_key=True,
    )
    tbl_rows = _stream_latest_parquet_sources(
        sources=tbl_entries,
        schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        out_path=tbl_out,
        always_drop_prior=pii_drop | set(reprocessed_keys),
        always_drop_new=pii_drop,
        min_ordinal_by_key=latest_sum_ord,
        sort_by_source_key=False,
    )

    source_shas: dict[str, str] = {}
    if sum_rows > 0:
        pf = pq.ParquetFile(sum_out)
        for batch in pf.iter_batches(
            columns=["source_r2_key", "source_sha256"],
            batch_size=PARQUET_BATCH_ROW_GROUP_SIZE,
        ):
            for rk, sha in zip(
                batch.column("source_r2_key").to_pylist(),
                batch.column("source_sha256").to_pylist(),
                strict=True,
            ):
                parent_key, _ = split_archive_member_key(str(rk or ""))
                clean_sha = str(sha or "").strip()
                if parent_key and clean_sha:
                    source_shas.setdefault(parent_key, clean_sha)

    silver_prefix = "silver_private/v1" if private_enclave else "silver/v1"
    visibility = "private" if private_enclave else "public"
    fallback_lineage_key = f"{silver_prefix}/pdf_reports/pdf_document_summary.parquet"
    source_urls = [f"r2://{bucket}/{rk}" for rk in sorted(source_shas)] or [
        f"r2://{bucket}/{fallback_lineage_key}"
    ]
    extra_base: dict[str, Any] = {
        "extractor_tool": extractor_tool,
        "dpi": int(dpi),
        "max_pages": int(max_pages),
        "documents_processed": int(sum_rows),
        "table_rows_extracted": int(tbl_rows),
        "pii_blocked_count": int(len(pii_blocked_keys)),
    }
    if not source_shas:
        extra_base["derived_from"] = [fallback_lineage_key]
    if private_enclave:
        extra_base["enclave_classification"] = ENCLAVE_CLASSIFICATION

    enclave_cls = ENCLAVE_CLASSIFICATION if private_enclave else None
    sum_pair = stamp_parquet_receipt(
        sum_out,
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        raw_sha256=source_shas or None,
        visibility=visibility,
        adapter_id="archive_pdf_ocr",
        parser_version=parser_version,
        silver_r2_key=f"{silver_prefix}/pdf_reports/{summary_filename}",
        enclave_classification=enclave_cls,
        extra_meta=dict(extra_base),
    )
    tbl_pair = stamp_parquet_receipt(
        tbl_out,
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        raw_sha256=source_shas or None,
        visibility=visibility,
        adapter_id="archive_pdf_ocr",
        parser_version=parser_version,
        silver_r2_key=f"{silver_prefix}/pdf_reports/{tables_filename}",
        enclave_classification=enclave_cls,
        extra_meta=dict(extra_base),
    )
    for _, rec_path in (sum_pair, tbl_pair):
        rec = json.loads(rec_path.read_text(encoding="utf-8"))
        if private_enclave:
            rec["enclave_classification"] = ENCLAVE_CLASSIFICATION
            rec["silver_prefix"] = "silver_private/v1"
        rec.pop("local_path", None)
        assert_no_private_leaks(rec, label=rec_path.name)
        _write_json_atomic(rec_path, rec)

    shutil.rmtree(shard_dir, ignore_errors=True)
    return int(sum_rows), int(tbl_rows)


__all__ = [
    "ArchiveResumeKey",
    "append_archive_checkpoint_batch",
    "append_archive_checkpoint_events",
    "archive_checkpoint_paths",
    "finalize_archive_silver_pair",
    "load_archive_resume_state",
    "make_archive_resume_key",
    "row_etag",
    "safe_str_field",
    "split_archive_member_key",
]
