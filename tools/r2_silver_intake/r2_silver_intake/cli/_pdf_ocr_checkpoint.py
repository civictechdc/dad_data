"""Streaming batch checkpointing and composite ``--resume`` state for ``normalize_r2_pdf_ocr``.

Owns ``pdf_ocr_checkpoint.v1.jsonl`` persistence (written on both normal and ``--resume``
runs, covering ``fast-ocr``, ``tesseract``, and PII-blocked dispositions), composite
resume-key matching ``(source_r2_key, source_sha256, ocr_engine, ocr_version, dpi)``, and
bounded non-quadratic Parquet shard writing before single atomic final publication.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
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
from r2_silver_intake.intake.adapters.pdf_ocr import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    ocr_results_to_frames,
)
from r2_silver_intake.intake.oracle import RemapDirective, lookup_mirror_quarantine_or_remap
from r2_silver_intake.intake.writers import stamp_parquet_receipt
from r2_silver_intake.io_utils import apply_default_file_mode

CHECKPOINT_FILENAME: str = "pdf_ocr_checkpoint.v1.jsonl"
BATCH_SHARD_DIRNAME: str = "_ocr_batches"
PARQUET_BATCH_ROW_GROUP_SIZE: int = 16_384
PARQUET_COMPRESSION: str = "zstd"
PARQUET_COMPRESSION_LEVEL: int = 3

ResumeKey = tuple[str, str, str, str, int]

_TERMINAL_SKIP_DISPOSITIONS: frozenset[str] = frozenset(
    {"complete", "pii_blocked", "truncated_deferred"}
)


def make_resume_key(
    *,
    source_r2_key: str,
    source_sha256: str,
    ocr_engine: str,
    ocr_version: str,
    dpi: int,
) -> ResumeKey:
    """Build canonical composite resume key ``(r2_key, sha256, engine, version, dpi)``."""
    return (
        str(source_r2_key).strip(),
        str(source_sha256).strip().lower(),
        str(ocr_engine).strip(),
        str(ocr_version).strip(),
        int(dpi),
    )


def row_matches_resume_keys(
    *,
    source_r2_key: str,
    source_sha256: str,
    ocr_engine: str,
    ocr_version: str,
    dpi: int,
    completed_resume_keys: frozenset[ResumeKey] | set[ResumeKey],
) -> bool:
    """Return True iff the exact composite resume key was already completed or PII-blocked."""
    rk = make_resume_key(
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        ocr_engine=ocr_engine,
        ocr_version=ocr_version,
        dpi=dpi,
    )
    return rk in completed_resume_keys


def _write_parquet_bounded(
    df: pd.DataFrame,
    out_path: Path,
    arrow_schema: pa.Schema,
    *,
    row_group_size: int = PARQUET_BATCH_ROW_GROUP_SIZE,
) -> None:
    """Write a bounded ZSTD-3 Parquet shard without statistics or single-row-group bloat."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pandas(df, schema=arrow_schema, preserve_index=False, safe=False)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    try:
        pq.write_table(
            table,
            tmp_path,
            compression=PARQUET_COMPRESSION,
            compression_level=PARQUET_COMPRESSION_LEVEL,
            row_group_size=row_group_size,
            write_statistics=False,
        )
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, out_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class LoadedResumeState:
    """Validated ``--resume`` state filtered strictly to the active engine/version/DPI."""

    completed_resume_keys: set[ResumeKey]
    pii_blocked_keys: set[str]
    prev_sum_path: Path | None
    prev_tbl_path: Path | None
    existing_sum_shards: tuple[Path, ...]
    existing_tbl_shards: tuple[Path, ...]
    kept_summary_keys: set[str]
    next_batch_index: int
    prior_resume_records: tuple[dict[str, Any], ...] = ()
    previous_summary_keys: frozenset[str] = frozenset()


def _load_receipt_meta(receipt_path: Path) -> tuple[str, str, int | None]:
    """Read ``(extractor_tool, parser_version, dpi)`` from a staged receipt JSON, if valid."""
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


def load_ocr_resume_state(
    stage_dir: Path,
    *,
    ocr_engine: str,
    ocr_version: str,
    dpi: int,
    max_pages: int = 0,
    prior_catalog_path: Path | None = None,
) -> LoadedResumeState:
    """Load checkpoint and prior Parquet metadata matching ``(engine, version, dpi)``."""
    out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    sum_pq = out_dir / "pdf_ocr_summary.parquet"
    tbl_pq = out_dir / "pdf_ocr_tables.parquet"
    sum_rec = out_dir / "pdf_ocr_summary.parquet.sha256.json"
    ckpt_path = stage_dir / CHECKPOINT_FILENAME
    shard_dir = stage_dir / BATCH_SHARD_DIRNAME

    completed: set[ResumeKey] = set()
    pii_blocked: set[str] = set()
    kept_summary_keys: set[str] = set()
    matching_complete_batch_ids: set[str] = set()
    prior_resume_by_key: dict[str, dict[str, Any]] = {}
    max_batch_idx = 0

    def _entry_is_terminal(disp: str, rec: dict[str, Any]) -> bool:
        if disp == "pii_blocked":
            return True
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
            disp = str(rec.get("disposition") or "")
            rkey_str = str(rec.get("source_r2_key") or "").strip()
            sha_str = str(rec.get("source_sha256") or "").strip().lower()
            eng = str(rec.get("ocr_engine") or "").strip()
            ver = str(rec.get("ocr_version") or "").strip()
            rec_dpi = rec.get("dpi")
            if not rkey_str or not isinstance(rec_dpi, int):
                continue
            if (eng, ver, rec_dpi) != (ocr_engine, ocr_version, int(dpi)):
                continue
            if _entry_is_terminal(disp, rec):
                rkey = make_resume_key(
                    source_r2_key=rkey_str,
                    source_sha256=sha_str,
                    ocr_engine=eng,
                    ocr_version=ver,
                    dpi=rec_dpi,
                )
                completed.add(rkey)
                rec_out: dict[str, Any] = {
                    "source_r2_key": rkey_str,
                    "source_sha256": sha_str,
                    "ocr_engine": eng,
                    "ocr_version": ver,
                    "dpi": rec_dpi,
                    "disposition": disp,
                }
                if disp == "truncated_deferred":
                    rec_out["max_pages"] = int(rec.get("max_pages") or 0)
                prior_resume_by_key[rkey_str] = rec_out
                if disp == "pii_blocked":
                    pii_blocked.add(rkey_str)
                    kept_summary_keys.discard(rkey_str)
                elif disp == "complete":
                    pii_blocked.discard(rkey_str)
                    kept_summary_keys.add(rkey_str)
                    if bid:
                        matching_complete_batch_ids.add(bid)
            else:
                rkey = make_resume_key(
                    source_r2_key=rkey_str,
                    source_sha256=sha_str,
                    ocr_engine=eng,
                    ocr_version=ver,
                    dpi=rec_dpi,
                )
                completed.discard(rkey)
                prior_resume_by_key.pop(rkey_str, None)

    # Match prior shards strictly by checkpoint batch_id from matching terminal entries.
    sum_shards_all = tuple(sorted(shard_dir.glob("sum_b*.parquet"))) if shard_dir.is_dir() else ()
    tbl_shards_all = tuple(sorted(shard_dir.glob("tbl_b*.parquet"))) if shard_dir.is_dir() else ()
    sum_shards: list[Path] = []
    for sh in sum_shards_all:
        stem = sh.stem
        if stem.startswith("sum_b") and stem[5:].isdigit():
            max_batch_idx = max(max_batch_idx, int(stem[5:]))
        bid = stem.removeprefix("sum_")
        if bid in matching_complete_batch_ids:
            sum_shards.append(sh)
    tbl_shards = [
        sh for sh in tbl_shards_all if sh.stem.removeprefix("tbl_") in matching_complete_batch_ids
    ]

    # Only carry prior staged Parquets when their receipt strictly matches (engine, version, dpi).
    rec_eng, rec_ver, rec_dpi = _load_receipt_meta(sum_rec)
    receipt_matches = (rec_eng, rec_ver, rec_dpi) == (ocr_engine, ocr_version, int(dpi))
    prev_sum_path = sum_pq if (sum_pq.is_file() and receipt_matches) else None
    prev_tbl_path = tbl_pq if (tbl_pq.is_file() and receipt_matches) else None
    # Unfinished rows also survive the staged-file merge. Screen them independently
    # of the set of completed keys eligible for checkpoint reuse.
    previous_summary_keys: set[str] = set()
    if prev_sum_path is not None:
        cols = ["source_r2_key", "source_sha256", "needs_ocr", "pii_flagged"]
        prev_df = pd.read_parquet(prev_sum_path, columns=cols)
        for row in prev_df.itertuples(index=False):
            rk_s = str(row.source_r2_key).strip()
            previous_summary_keys.add(rk_s)
            if pd.isna(row.pii_flagged) or row.pii_flagged:
                pii_blocked.add(rk_s)
                kept_summary_keys.discard(rk_s)
                continue
            if bool(row.needs_ocr):
                continue
            sha_s = str(row.source_sha256).strip().lower()
            if rk_s and rk_s not in pii_blocked:
                completed.add(
                    make_resume_key(
                        source_r2_key=rk_s,
                        source_sha256=sha_s,
                        ocr_engine=ocr_engine,
                        ocr_version=ocr_version,
                        dpi=dpi,
                    )
                )
                kept_summary_keys.add(rk_s)
                prior_resume_by_key.setdefault(
                    rk_s,
                    {
                        "source_r2_key": rk_s,
                        "source_sha256": sha_s,
                        "ocr_engine": ocr_engine,
                        "ocr_version": ocr_version,
                        "dpi": int(dpi),
                        "disposition": "complete",
                    },
                )

    # Also honor matching composite resume records from prior catalog JSON, if present.
    cat_paths = [
        p
        for p in (prior_catalog_path, stage_dir / "pdf_ocr_catalog.v1.json")
        if p is not None and p.is_file()
    ]
    for cat_path in cat_paths:
        try:
            doc = json.loads(cat_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(doc, dict):
            continue
        for entry in doc.get("resume_records") or ():
            if not isinstance(entry, dict):
                continue
            eng = str(entry.get("ocr_engine") or "").strip()
            ver = str(entry.get("ocr_version") or "").strip()
            rec_dpi = entry.get("dpi")
            disp = str(entry.get("disposition") or "")
            rk_s = str(entry.get("source_r2_key") or "").strip()
            sha_s = str(entry.get("source_sha256") or "").strip().lower()
            if (
                rk_s
                and isinstance(rec_dpi, int)
                and (eng, ver, rec_dpi) == (ocr_engine, ocr_version, int(dpi))
                and _entry_is_terminal(disp, entry)
                and rk_s not in prior_resume_by_key
            ):
                completed.add(
                    make_resume_key(
                        source_r2_key=rk_s,
                        source_sha256=sha_s,
                        ocr_engine=eng,
                        ocr_version=ver,
                        dpi=rec_dpi,
                    )
                )
                rec_out = {
                    "source_r2_key": rk_s,
                    "source_sha256": sha_s,
                    "ocr_engine": eng,
                    "ocr_version": ver,
                    "dpi": rec_dpi,
                    "disposition": disp,
                }
                if disp == "truncated_deferred":
                    rec_out["max_pages"] = int(entry.get("max_pages") or 0)
                prior_resume_by_key.setdefault(rk_s, rec_out)
                if disp == "pii_blocked":
                    pii_blocked.add(rk_s)
                    kept_summary_keys.discard(rk_s)

    return LoadedResumeState(
        completed_resume_keys=completed,
        pii_blocked_keys=pii_blocked,
        prev_sum_path=prev_sum_path,
        prev_tbl_path=prev_tbl_path,
        existing_sum_shards=tuple(sum_shards),
        existing_tbl_shards=tuple(tbl_shards),
        kept_summary_keys=kept_summary_keys,
        previous_summary_keys=frozenset(previous_summary_keys | kept_summary_keys),
        next_batch_index=max_batch_idx + 1,
        prior_resume_records=tuple(prior_resume_by_key[k] for k in sorted(prior_resume_by_key)),
    )


def align_table_to_schema(tbl: pa.Table, schema: pa.Schema) -> pa.Table:
    """Align a Parquet batch table to ``schema``, filling missing nullable fields with nulls."""
    existing = set(tbl.schema.names)
    for field in schema:
        if field.name not in existing:
            if not field.nullable or field.name in {"source_r2_key", "source_sha256"}:
                raise KeyError(f"Missing required column: {field.name!r}")
            tbl = tbl.append_column(field, pa.nulls(tbl.num_rows, type=field.type))
    tbl = tbl.select(schema.names)
    if tbl.schema != schema:
        tbl = tbl.cast(schema)
    return tbl


def _stream_deduped_parquet_sources(
    *,
    sources: Sequence[Path],
    schema: pa.Schema,
    out_path: Path,
    drop_keys_per_source: Sequence[set[str]] | None = None,
    keep_only_per_source: Sequence[set[str] | None] | None = None,
    row_group_size: int = PARQUET_BATCH_ROW_GROUP_SIZE,
) -> tuple[int, int]:
    """Stream prior + shard Parquets into one atomic ZSTD-3 output in O(N) memory/I/O.

    Uses ``ParquetWriter`` with ``write_statistics=False`` and bounded row groups so large
    runs never blow memory or rewrite cumulative outputs quadratically. ``os.replace`` keeps
    in-place overwrites safe even when ``out_path`` is one of ``sources``.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=out_path.parent,
        prefix=f".{out_path.name}.",
        suffix=".tmp",
        delete=False,
    ) as tmp_fh:
        tmp_path = Path(tmp_fh.name)

    rows_written = 0
    row_groups_written = 0
    writer: pq.ParquetWriter | None = None
    try:
        writer = pq.ParquetWriter(
            tmp_path,
            schema,
            compression=PARQUET_COMPRESSION,
            compression_level=PARQUET_COMPRESSION_LEVEL,
            write_statistics=False,
        )
        for src_idx, src in enumerate(sources):
            if not src.is_file():
                continue
            drop_keys = (
                drop_keys_per_source[src_idx]
                if drop_keys_per_source is not None and src_idx < len(drop_keys_per_source)
                else set()
            )
            keep_only = (
                keep_only_per_source[src_idx]
                if keep_only_per_source is not None and src_idx < len(keep_only_per_source)
                else None
            )
            pf = pq.ParquetFile(src)
            for batch in pf.iter_batches(batch_size=row_group_size):
                if batch.num_rows == 0:
                    continue
                tbl = align_table_to_schema(
                    pa.Table.from_batches([batch], schema=pf.schema_arrow), schema
                )
                if drop_keys or keep_only is not None:
                    keys_col = tbl.column("source_r2_key").to_pylist()
                    keep_idx = [
                        i
                        for i, k in enumerate(keys_col)
                        if str(k) not in drop_keys and (keep_only is None or str(k) in keep_only)
                    ]
                    if not keep_idx:
                        continue
                    if len(keep_idx) < tbl.num_rows:
                        tbl = tbl.take(pa.array(keep_idx, type=pa.int64()))
                writer.write_table(tbl, row_group_size=row_group_size)
                rows_written += tbl.num_rows
                row_groups_written += 1
        writer.close()
        writer = None
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, out_path)
    except BaseException:
        if writer is not None:
            writer.close()
        tmp_path.unlink(missing_ok=True)
        raise
    return rows_written, row_groups_written


class OcrBatchCheckpointWriter:
    """Append-only JSONL checkpoint + O(N) bounded Parquet batch-shard writer."""

    def __init__(
        self,
        *,
        stage_dir: Path,
        ocr_engine: str,
        ocr_version: str,
        dpi: int,
        resume: bool,
        resume_state: LoadedResumeState | None = None,
    ) -> None:
        self.stage_dir = stage_dir
        self.ocr_engine = ocr_engine
        self.ocr_version = ocr_version
        self.dpi = int(dpi)
        self.checkpoint_path = stage_dir / CHECKPOINT_FILENAME
        self.shard_dir = stage_dir / BATCH_SHARD_DIRNAME
        self.shard_dir.mkdir(parents=True, exist_ok=True)

        self._batch_index = resume_state.next_batch_index if (resume and resume_state) else 1
        self._prev_sum_path = resume_state.prev_sum_path if (resume and resume_state) else None
        self._prev_tbl_path = resume_state.prev_tbl_path if (resume and resume_state) else None
        self._prior_sum_shards: list[Path] = (
            list(resume_state.existing_sum_shards) if (resume and resume_state) else []
        )
        self._prior_tbl_shards: list[Path] = (
            list(resume_state.existing_tbl_shards) if (resume and resume_state) else []
        )
        self._new_sum_shards: list[Path] = []
        self._new_tbl_shards: list[Path] = []
        self._kept_summary_keys: set[str] = (
            set(resume_state.kept_summary_keys) if (resume and resume_state) else set()
        )
        self._prior_resume_by_key: dict[str, dict[str, Any]] = (
            {r["source_r2_key"]: dict(r) for r in resume_state.prior_resume_records}
            if (resume and resume_state)
            else {}
        )

        if not resume:
            # Start clean shards/checkpoint on non-resume runs while still persisting every batch.
            shutil.rmtree(self.shard_dir, ignore_errors=True)
            self.shard_dir.mkdir(parents=True, exist_ok=True)
            if self.checkpoint_path.exists():
                self.checkpoint_path.unlink()
            self._prior_sum_shards = []
            self._prior_tbl_shards = []
            self._kept_summary_keys = set()
            self._prior_resume_by_key = {}

        self.batch_shards_written: int = 0
        self.summary_rows_sharded: int = 0
        self.table_rows_sharded: int = 0
        self.checkpoint_records_written: int = 0
        self.reprocessed_keys: set[str] = set()
        self.source_shas: dict[str, str] = {}
        self.still_needs_ocr_count: int = 0
        self.docs_with_tables_count: int = 0
        self.resume_records: list[dict[str, Any]] = []

    def record_batch(
        self,
        *,
        accepted: Sequence[tuple[str, str, pd.DataFrame, dict[str, Any]]],
        checkpoint_events: Iterable[dict[str, Any]],
    ) -> str:
        """Flush one batch's Parquet shards and JSONL checkpoint entries immediately."""
        batch_id = f"b{self._batch_index:05d}"
        self._batch_index += 1

        if accepted:
            batch_sum, batch_tbl = ocr_results_to_frames(
                [(tdf, sdict) for _, _, tdf, sdict in accepted]
            )
            if not batch_sum.empty:
                sum_shard = self.shard_dir / f"sum_{batch_id}.parquet"
                _write_parquet_bounded(batch_sum, sum_shard, PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA)
                self._new_sum_shards.append(sum_shard)
                self.batch_shards_written += 1
                self.summary_rows_sharded += len(batch_sum)
                for rk, sha, _, sdict in accepted:
                    self.reprocessed_keys.add(rk)
                    self.source_shas[rk] = sha
                    if bool(sdict.get("needs_ocr")):
                        self.still_needs_ocr_count += 1
                    if int(sdict.get("table_rows_extracted") or 0) > 0:
                        self.docs_with_tables_count += 1
            if not batch_tbl.empty:
                tbl_shard = self.shard_dir / f"tbl_{batch_id}.parquet"
                _write_parquet_bounded(batch_tbl, tbl_shard, PDF_TABLE_ROWS_ARROW_SCHEMA)
                self._new_tbl_shards.append(tbl_shard)
                self.table_rows_sharded += len(batch_tbl)

        events = list(checkpoint_events)
        if events:
            sanitized_lines: list[str] = []
            for ev in events:
                payload = dict(ev)
                payload.setdefault("ocr_engine", self.ocr_engine)
                payload.setdefault("ocr_version", self.ocr_version)
                payload.setdefault("dpi", self.dpi)
                payload["batch_id"] = batch_id
                assert_no_private_leaks(payload, label=CHECKPOINT_FILENAME)
                sanitized_lines.append(json.dumps(payload, sort_keys=True))
                disp = str(payload.get("disposition") or "")
                rk_s = str(payload["source_r2_key"])
                if disp == "pii_blocked" or (disp == "complete" and not payload.get("truncated")):
                    rec_out: dict[str, Any] = {
                        "source_r2_key": rk_s,
                        "source_sha256": payload["source_sha256"],
                        "ocr_engine": payload["ocr_engine"],
                        "ocr_version": payload["ocr_version"],
                        "dpi": int(payload["dpi"]),
                        "disposition": disp,
                    }
                    self._prior_resume_by_key[rk_s] = rec_out
                elif disp == "truncated_deferred":
                    rec_out = {
                        "source_r2_key": rk_s,
                        "source_sha256": payload["source_sha256"],
                        "ocr_engine": payload["ocr_engine"],
                        "ocr_version": payload["ocr_version"],
                        "dpi": int(payload["dpi"]),
                        "disposition": disp,
                        "max_pages": int(payload.get("max_pages") or 0),
                    }
                    self._prior_resume_by_key[rk_s] = rec_out
                else:
                    self._prior_resume_by_key.pop(rk_s, None)
            self.resume_records = [
                self._prior_resume_by_key[k] for k in sorted(self._prior_resume_by_key)
            ]
            with self.checkpoint_path.open("a", encoding="utf-8") as fh:
                fh.write("\n".join(sanitized_lines) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self.checkpoint_records_written += len(sanitized_lines)
        return batch_id

    def finalize_silver_pair(
        self,
        *,
        out_dir: Path,
        bucket: str,
        max_pages: int,
        pii_blocked_count: int,
        summary_r2_key: str,
        tables_r2_key: str,
        remap_meta: dict[str, Any],
        pii_blocked_keys: Iterable[str] = (),
        keep_shards: bool = False,
    ) -> tuple[tuple[Path, Path], tuple[Path, Path], dict[str, int]]:
        """Atomically stream-publish final Silver Parquets + v2 receipts and clear shards."""
        out_dir.mkdir(parents=True, exist_ok=True)
        sum_out = out_dir / "pdf_ocr_summary.parquet"
        tbl_out = out_dir / "pdf_ocr_tables.parquet"

        pii_drop = {str(k).strip() for k in pii_blocked_keys if str(k).strip()}
        prior_shard_allow = set(self._kept_summary_keys) - pii_drop
        stale_tbl_drop = pii_drop | set(self.reprocessed_keys)
        self.resume_records = [
            self._prior_resume_by_key[k] for k in sorted(self._prior_resume_by_key)
        ]

        sum_final_rows, sum_rgs = self._write_final_parquet(
            prev_path=self._prev_sum_path,
            prior_shards=self._prior_sum_shards,
            new_shards=self._new_sum_shards,
            schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
            out_path=sum_out,
            always_drop_prior=pii_drop,
            always_drop_new=pii_drop,
            keep_only_prior_shards=prior_shard_allow,
            sort_by_source_key=True,
        )
        tbl_final_rows, tbl_rgs = self._write_final_parquet(
            prev_path=self._prev_tbl_path,
            prior_shards=self._prior_tbl_shards,
            new_shards=self._new_tbl_shards,
            schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
            out_path=tbl_out,
            always_drop_prior=stale_tbl_drop,
            always_drop_new=pii_drop,
            keep_only_prior_shards=prior_shard_allow,
            sort_by_source_key=False,
        )

        # Unconditionally derive receipt provenance from finalized summary so resumed
        # crash-recovery shards (even when prev_sum_path is None) stay 100% represented.
        all_shas: dict[str, str] = {}
        still_needs = 0
        docs_with_tbl = 0
        if sum_final_rows > 0:
            pf = pq.ParquetFile(sum_out)
            for batch in pf.iter_batches(
                columns=[
                    "source_r2_key",
                    "source_sha256",
                    "needs_ocr",
                    "table_rows_extracted",
                ],
                batch_size=PARQUET_BATCH_ROW_GROUP_SIZE,
            ):
                bdf = batch.to_pandas()
                for row in bdf.itertuples(index=False):
                    all_shas[str(row.source_r2_key)] = str(row.source_sha256)
                    if bool(row.needs_ocr):
                        still_needs += 1
                    if int(row.table_rows_extracted or 0) > 0:
                        docs_with_tbl += 1

        source_urls = [f"r2://{bucket}/{rk}" for rk in sorted(all_shas)]
        fallback_derived_from: list[str] = []
        if not source_urls:
            source_urls = [f"r2://{bucket}/silver/v1/pdf_reports/pdf_document_summary.parquet"]
            fallback_derived_from = ["silver/v1/pdf_reports/pdf_document_summary.parquet"]

        sum_extra: dict[str, Any] = {
            "extractor_tool": self.ocr_engine,
            "dpi": self.dpi,
            "max_pages": int(max_pages),
            "documents_processed": int(sum_final_rows),
            "documents_still_needs_ocr": int(still_needs),
            "documents_with_tables": int(docs_with_tbl),
            "pii_blocked_count": int(pii_blocked_count),
            **remap_meta,
        }
        tbl_extra: dict[str, Any] = {
            "extractor_tool": self.ocr_engine,
            "dpi": self.dpi,
            "max_pages": int(max_pages),
            "table_rows_extracted": int(tbl_final_rows),
            "documents_with_tables": int(docs_with_tbl),
            "pii_blocked_count": int(pii_blocked_count),
            **remap_meta,
        }
        if fallback_derived_from:
            sum_extra["derived_from"] = list(fallback_derived_from)
            tbl_extra["derived_from"] = list(fallback_derived_from)

        sum_pair = stamp_parquet_receipt(
            sum_out,
            source_urls=source_urls,
            entity_grain="voter_aggregate",
            raw_sha256=all_shas,
            visibility="public",
            adapter_id="pdf_ocr",
            parser_version=self.ocr_version,
            silver_r2_key=summary_r2_key,
            extra_meta=sum_extra,
        )
        tbl_pair = stamp_parquet_receipt(
            tbl_out,
            source_urls=source_urls,
            entity_grain="voter_aggregate",
            raw_sha256=all_shas,
            visibility="public",
            adapter_id="pdf_ocr",
            parser_version=self.ocr_version,
            silver_r2_key=tables_r2_key,
            extra_meta=tbl_extra,
        )

        if not keep_shards:
            shutil.rmtree(self.shard_dir, ignore_errors=True)

        stats = {
            "summary_rows": int(sum_final_rows),
            "table_rows": int(tbl_final_rows),
            "summary_row_groups": int(sum_rgs),
            "table_row_groups": int(tbl_rgs),
            "documents_still_needs_ocr": int(still_needs),
            "documents_with_tables": int(docs_with_tbl),
            "batch_shards_written": int(self.batch_shards_written),
            "summary_rows_sharded": int(self.summary_rows_sharded),
            "table_rows_sharded": int(self.table_rows_sharded),
            "checkpoint_records_written": int(self.checkpoint_records_written),
        }
        return sum_pair, tbl_pair, stats

    def _write_final_parquet(
        self,
        *,
        prev_path: Path | None,
        prior_shards: Sequence[Path],
        new_shards: Sequence[Path],
        schema: pa.Schema,
        out_path: Path,
        always_drop_prior: set[str] | frozenset[str] = frozenset(),
        always_drop_new: set[str] | frozenset[str] = frozenset(),
        keep_only_prior_shards: set[str] | None = None,
        sort_by_source_key: bool = False,
    ) -> tuple[int, int]:
        """Deduplicate across prior + shard files (last write wins) and stream-publish."""
        ordered_sources: list[Path] = []
        is_prior_flags: list[bool] = []
        keep_only_flags: list[set[str] | None] = []
        if prev_path is not None and prev_path.is_file():
            ordered_sources.append(prev_path)
            is_prior_flags.append(True)
            keep_only_flags.append(None)
        for sh in prior_shards:
            if sh.is_file():
                ordered_sources.append(sh)
                is_prior_flags.append(True)
                keep_only_flags.append(keep_only_prior_shards)
        for sh in new_shards:
            if sh.is_file():
                ordered_sources.append(sh)
                is_prior_flags.append(False)
                keep_only_flags.append(None)

        # Compute per-source keys superseded by any later source so each key appears once.
        seen_later: set[str] = set()
        drop_reversed: list[set[str]] = []
        for idx in range(len(ordered_sources) - 1, -1, -1):
            src = ordered_sources[idx]
            extra_drop = always_drop_prior if is_prior_flags[idx] else always_drop_new
            drop_reversed.append(set(seen_later) | extra_drop)
            col = pq.read_table(src, columns=["source_r2_key"]).column("source_r2_key")
            seen_later.update(str(k) for k in col.to_pylist())
        drop_per_source = list(reversed(drop_reversed))

        rows_written, rgs_written = _stream_deduped_parquet_sources(
            sources=ordered_sources,
            schema=schema,
            out_path=out_path,
            drop_keys_per_source=drop_per_source,
            keep_only_per_source=keep_only_flags,
        )
        # Keep the compact 1-row-per-document summary deterministically sorted by key while
        # leaving the large tables Parquet purely streaming O(N).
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
        return rows_written, rgs_written


def build_remap_meta(source_keys: Sequence[str]) -> dict[str, Any]:
    """Assemble S1 remap lineage metadata for receipts across all processed keys."""
    remap_entries: list[dict[str, Any]] = []
    for rk in sorted(set(source_keys)):
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        if q_entry is None and isinstance(remap_dir, RemapDirective):
            src_key = remap_dir.remapped_from_r2_key or remap_dir.r2_key
            reason = (remap_dir.reason or "").strip() or f"S1 override remap for {src_key}"
            entry: dict[str, Any] = {
                "r2_key": remap_dir.r2_key,
                "remapped_from_r2_key": src_key,
                "remap_reason": reason,
            }
            for attr, field in (
                ("remap_state", "remap_state"),
                ("remap_county", "remap_county"),
                ("remap_cycle", "remap_cycle"),
                ("remap_route", "remap_route"),
            ):
                val = getattr(remap_dir, attr, "")
                if val:
                    entry[field] = val
            remap_entries.append(entry)
    if len(remap_entries) == 1:
        only = remap_entries[0]
        meta: dict[str, Any] = {
            "remapped_from_r2_key": only["remapped_from_r2_key"],
            "remap_reason": only["remap_reason"],
            "remapped_inputs": remap_entries,
        }
        for k in ("remap_state", "remap_county", "remap_cycle", "remap_route"):
            if k in only:
                meta[k] = only[k]
        return meta
    if len(remap_entries) > 1:
        return {
            "remapped_from_r2_key": "; ".join(e["remapped_from_r2_key"] for e in remap_entries),
            "remap_reason": "; ".join(
                f"{e['remapped_from_r2_key']}: {e['remap_reason']}" for e in remap_entries
            ),
            "remapped_inputs": remap_entries,
        }
    return {}


def doc_checkpoint_event(
    *,
    source_r2_key: str,
    source_sha256: str,
    disposition: str,
    reason: str = "",
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize one per-document checkpoint event dict for ``pdf_ocr_checkpoint.v1.jsonl``."""
    s = summary or {}
    return {
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
        "disposition": disposition,
        "reason": reason,
        "truncated": bool(s.get("truncated", False)),
        "pages_total": int(s.get("pages_total", s.get("page_count", 0)) or 0),
        "pages_processed": int(s.get("pages_processed", s.get("extracted_pages", 0)) or 0),
        "incomplete_pages": list(s.get("incomplete_pages") or ()),
        "timed_out_pages": list(s.get("timed_out_pages") or ()),
        "unreadable_pages": list(s.get("unreadable_pages") or ()),
        "page_failure_status": str(s.get("page_failure_status") or "none"),
    }


write_parquet_bounded = _write_parquet_bounded
stream_deduped_parquet_sources = _stream_deduped_parquet_sources


__all__ = [
    "BATCH_SHARD_DIRNAME",
    "CHECKPOINT_FILENAME",
    "PARQUET_BATCH_ROW_GROUP_SIZE",
    "PARQUET_COMPRESSION",
    "PARQUET_COMPRESSION_LEVEL",
    "LoadedResumeState",
    "OcrBatchCheckpointWriter",
    "ResumeKey",
    "build_remap_meta",
    "doc_checkpoint_event",
    "load_ocr_resume_state",
    "make_resume_key",
    "row_matches_resume_keys",
    "stream_deduped_parquet_sources",
    "write_parquet_bounded",
]
