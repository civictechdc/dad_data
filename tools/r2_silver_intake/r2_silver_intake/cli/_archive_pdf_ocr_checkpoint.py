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
    stream_deduped_parquet_sources,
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


def _load_receipt_meta(receipt_path: Path) -> tuple[str, str, int | None]:
    if not receipt_path.is_file():
        return "", "", None
    try:
        rec = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "", "", None
    extra = rec.get("extra_meta") if isinstance(rec.get("extra_meta"), dict) else {}
    engine = str(extra.get("extractor_tool") or "").strip()
    version = str(rec.get("parser_version") or "").strip()
    raw_dpi = extra.get("dpi")
    dpi = int(raw_dpi) if isinstance(raw_dpi, (int, str)) and str(raw_dpi).isdigit() else None
    return engine, version, dpi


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
    """Load content-addressed resume state matching ``(engine, version, dpi)``."""
    ckpt_path, shard_dir = archive_checkpoint_paths(out_dir, summary_filename)
    sum_pq = out_dir / summary_filename
    tbl_pq = out_dir / tables_filename
    sum_rec = out_dir / f"{summary_filename}.sha256.json"

    completed: set[ArchiveResumeKey] = set()
    pii_blocked: set[str] = set()
    kept_summary_keys: set[str] = set()
    matching_batch_ids: set[str] = set()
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
            sha_s = str(rec.get("source_sha256") or "").strip().lower()
            etag_s = str(rec.get("source_etag") or "").strip().lower()
            eng = str(rec.get("ocr_engine") or "").strip()
            ver = str(rec.get("ocr_version") or "").strip()
            rec_dpi = rec.get("dpi")
            if not rk_s or not isinstance(rec_dpi, int):
                continue
            if (eng, ver, rec_dpi) != (ocr_engine, ocr_version, int(dpi)):
                continue
            ark = make_archive_resume_key(
                source_r2_key=rk_s,
                source_sha256=sha_s,
                source_etag=etag_s,
                ocr_engine=eng,
                ocr_version=ver,
                dpi=rec_dpi,
            )
            disp = str(rec.get("disposition") or "")
            if _is_terminal(disp, rec):
                completed.add(ark)
                if disp == "pii_blocked":
                    pii_blocked.add(rk_s)
                    kept_summary_keys.discard(rk_s)
                elif disp == "complete":
                    pii_blocked.discard(rk_s)
                    kept_summary_keys.add(rk_s)
                    if bid:
                        matching_batch_ids.add(bid)
            else:
                completed.discard(ark)

    sum_shards: list[Path] = []
    tbl_shards: list[Path] = []
    if shard_dir.is_dir():
        for sh in sorted(shard_dir.glob("sum_b*.parquet")):
            stem = sh.stem
            if stem.startswith("sum_b") and stem[5:].isdigit():
                max_batch_idx = max(max_batch_idx, int(stem[5:]))
            if stem.removeprefix("sum_") in matching_batch_ids:
                sum_shards.append(sh)
        for sh in sorted(shard_dir.glob("tbl_b*.parquet")):
            if sh.stem.removeprefix("tbl_") in matching_batch_ids:
                tbl_shards.append(sh)

    rec_eng, rec_ver, rec_dpi = _load_receipt_meta(sum_rec)
    receipt_matches = (rec_eng, rec_ver, rec_dpi) == (ocr_engine, ocr_version, int(dpi))
    prev_sum_path = sum_pq if (sum_pq.is_file() and receipt_matches) else None
    prev_tbl_path = tbl_pq if (tbl_pq.is_file() and receipt_matches) else None
    if prev_sum_path is not None:
        prev_df = pd.read_parquet(
            prev_sum_path, columns=["source_r2_key", "source_sha256", "needs_ocr"]
        )
        for row in prev_df.itertuples(index=False):
            if bool(row.needs_ocr):
                continue
            rk_s = safe_str_field(row.source_r2_key)
            sha_s = safe_str_field(row.source_sha256).lower()
            if rk_s and (private_enclave or rk_s not in pii_blocked):
                completed.add(
                    make_archive_resume_key(
                        source_r2_key=rk_s,
                        source_sha256=sha_s,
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
        lines: list[str] = []
        for ev in parent_events:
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
    return sum_shard, tbl_shard


def _dedup_and_stream_parquet(
    *,
    prev_path: Path | None,
    prior_shards: Sequence[Path],
    new_shards: Sequence[Path],
    schema: pa.Schema,
    out_path: Path,
    always_drop_prior: set[str] | frozenset[str],
    always_drop_new: set[str] | frozenset[str],
    keep_only_prior_shards: set[str] | None,
    sort_by_source_key: bool,
) -> int:
    ordered_sources: list[Path] = []
    is_prior: list[bool] = []
    keep_only: list[set[str] | None] = []
    if prev_path is not None and prev_path.is_file():
        ordered_sources.append(prev_path)
        is_prior.append(True)
        keep_only.append(None)
    for sh in prior_shards:
        if sh.is_file():
            ordered_sources.append(sh)
            is_prior.append(True)
            keep_only.append(keep_only_prior_shards)
    for sh in new_shards:
        if sh.is_file():
            ordered_sources.append(sh)
            is_prior.append(False)
            keep_only.append(None)

    seen_later: set[str] = set()
    drop_reversed: list[set[str]] = []
    for idx in range(len(ordered_sources) - 1, -1, -1):
        extra_drop = always_drop_prior if is_prior[idx] else always_drop_new
        drop_reversed.append(set(seen_later) | extra_drop)
        col = pq.read_table(ordered_sources[idx], columns=["source_r2_key"]).column("source_r2_key")
        seen_later.update(str(k) for k in col.to_pylist())

    rows_written, _ = stream_deduped_parquet_sources(
        sources=ordered_sources,
        schema=schema,
        out_path=out_path,
        drop_keys_per_source=list(reversed(drop_reversed)),
        keep_only_per_source=keep_only,
    )
    if sort_by_source_key and rows_written > 1:
        sorted_tbl = pq.read_table(out_path).sort_by([("source_r2_key", "ascending")])
        with tempfile.NamedTemporaryFile(
            dir=out_path.parent,
            prefix=f".{out_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
        try:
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
            tmp_path.unlink(missing_ok=True)
            raise
    return rows_written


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
    reprocessed_keys: set[str],
    prev_sum_path: Path | None,
    prev_tbl_path: Path | None,
    prior_sum_shards: Sequence[Path],
    prior_tbl_shards: Sequence[Path],
    new_sum_shards: Sequence[Path],
    new_tbl_shards: Sequence[Path],
    kept_summary_keys: set[str],
    shard_dir: Path,
) -> tuple[int, int]:
    """Stream-publish final archive Silver Parquets + receipts once in O(N) memory/I/O."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sum_out = out_dir / summary_filename
    tbl_out = out_dir / tables_filename

    pii_drop = set() if private_enclave else set(pii_blocked_keys)
    prior_allow = set(kept_summary_keys) - pii_drop
    sum_rows = _dedup_and_stream_parquet(
        prev_path=prev_sum_path,
        prior_shards=prior_sum_shards,
        new_shards=new_sum_shards,
        schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        out_path=sum_out,
        always_drop_prior=pii_drop,
        always_drop_new=pii_drop,
        keep_only_prior_shards=prior_allow,
        sort_by_source_key=True,
    )
    tbl_rows = _dedup_and_stream_parquet(
        prev_path=prev_tbl_path,
        prior_shards=prior_tbl_shards,
        new_shards=new_tbl_shards,
        schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        out_path=tbl_out,
        always_drop_prior=pii_drop | reprocessed_keys,
        always_drop_new=pii_drop,
        keep_only_prior_shards=prior_allow,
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
        rec_path.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    shutil.rmtree(shard_dir, ignore_errors=True)
    return int(sum_rows), int(tbl_rows)


__all__ = [
    "ENCLAVE_CLASSIFICATION",
    "ArchiveResumeKey",
    "append_archive_checkpoint_batch",
    "archive_checkpoint_paths",
    "finalize_archive_silver_pair",
    "load_archive_resume_state",
    "make_archive_resume_key",
    "row_etag",
    "safe_str_field",
    "split_archive_member_key",
]
