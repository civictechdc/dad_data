#!/usr/bin/env python3
"""Wave 5B/5C local ``fast-ocr`` runner for archive-embedded, chunked-canvass, and enclave PDFs.

Groups ``<archive_r2_key>::<member_path>`` (and direct standalone PDF) entries from existing
``pdf_document_summary``-compatible Parquets by parent archive, reuses local disk or fetches
each parent archive (including chunked ``.partNNN`` archives) ONCE, extracts member PDFs in
bounded temporary directories, runs batched Apple Silicon ``fast-ocr`` (``ocr_pdf_batch_fast_ocr``)
or portable Tesseract fallback, deletes temp archives immediately after each archive finishes,
checkpoints cleanly with ``--resume``, and writes canonical ZSTD Silver Parquets + receipts.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import tarfile
import tempfile
from typing import Any
import zipfile

import pandas as pd

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
)
from r2_silver_intake.cli._runner_common import adapter_parser_version
from r2_silver_intake.cli.probe_r2_archive import (
    load_extra_quarantine_keys,
    resolve_local_asset_path,
)
from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.intake.adapters.pdf_ocr import (
    OCR_EXTRACTOR_TOOL,
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    VALID_FAST_OCR_BACKENDS,
    VALID_OCR_ENGINES,
    PdfOcrJob,
    fast_ocr_extractor_tool,
    ocr_pdf_batch_fast_ocr,
    ocr_pdf_to_tables,
    ocr_results_to_frames,
    resolve_ocr_engine,
)
from r2_silver_intake.intake.oracle import KNOWN_MANUAL_REVIEW_GATES, KNOWN_MISLABELED_MIRROR_KEYS
from r2_silver_intake.intake.writers import write_silver_parquet

DEFAULT_MIN_FREE_DISK_GIB: float = 25.0
ENCLAVE_CLASSIFICATION: str = "private_enclave_do_not_publish_public"
_BALLOT_IMAGE_ARCHIVE_MARKERS: tuple[str, ...] = (
    "/mitchell.zip",
    "ballot_images",
    "tarrant_2024g_ballots",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_ballot_image_archive_key(r2_key: str) -> bool:
    """Return True for raw individual ballot-image scan containers excluded from PDF OCR."""
    low = r2_key.lower()
    return any(tok in low for tok in _BALLOT_IMAGE_ARCHIVE_MARKERS)


def split_archive_member_key(source_r2_key: str) -> tuple[str, str]:
    """Split ``<parent_r2_key>::<member_path>`` into ``(parent_key, member_path)``."""
    if "::" in source_r2_key:
        parent, member = source_r2_key.split("::", 1)
        return parent.strip(), member.strip()
    return source_r2_key.strip(), ""


def _materialize_parent_object(
    parent_key: str,
    *,
    dest_path: Path,
    client: R2Client | None,
    chunk_parts_map: dict[str, list[str]],
    eavs_data_dir: Path | None,
    corpora_root: Path | None,
) -> Path:
    """Resolve parent archive locally, download directly, or stream-concat chunked ``.partNNN``."""
    local_p = resolve_local_asset_path(
        parent_key,
        eavs_data_dir=eavs_data_dir,
        corpora_root=corpora_root,
    )
    if local_p is not None and local_p.is_file():
        return local_p

    if client is None:
        raise RuntimeError(f"R2 client required to fetch {parent_key}")

    parts = chunk_parts_map.get(parent_key)
    if parts:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with dest_path.open("wb") as out_fh:
            for part_idx, part_key in enumerate(parts):
                part_tmp = dest_path.parent / f"{dest_path.name}.p{part_idx:03d}"
                try:
                    client.download_to_file(part_key, part_tmp)
                    with part_tmp.open("rb") as in_fh:
                        shutil.copyfileobj(in_fh, out_fh, length=4 << 20)
                finally:
                    part_tmp.unlink(missing_ok=True)
        return dest_path

    client.download_to_file(parent_key, dest_path)
    return dest_path


def _extract_selected_members(
    archive_path: Path,
    member_paths: Sequence[str],
    *,
    extract_dir: Path,
) -> dict[str, Path]:
    """Safely extract only the requested PDF member paths from a zip or tar archive."""
    wanted = set(member_paths)
    extracted: dict[str, Path] = {}
    low = archive_path.name.lower()

    if low.endswith(".zip") or zipfile.is_zipfile(archive_path):
        with zipfile.ZipFile(archive_path) as zf:
            info_by_name = {info.filename: info for info in zf.infolist() if not info.is_dir()}
            for idx, mpath in enumerate(sorted(wanted)):
                info = info_by_name.get(mpath)
                if info is None:
                    continue
                out_pdf = extract_dir / f"mem_{idx:05d}.pdf"
                with zf.open(info, "r") as src, out_pdf.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=1 << 20)
                extracted[mpath] = out_pdf
        return extracted

    with tarfile.open(archive_path, "r:*") as tf:
        members_by_name = {m.name: m for m in tf.getmembers() if m.isfile()}
        for idx, mpath in enumerate(sorted(wanted)):
            mem = members_by_name.get(mpath)
            if mem is None:
                mem = members_by_name.get(f"./{mpath}") or members_by_name.get(mpath.lstrip("./"))
            if mem is None:
                continue
            src = tf.extractfile(mem)
            if src is None:
                continue
            out_pdf = extract_dir / f"mem_{idx:05d}.pdf"
            with src, out_pdf.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
            extracted[mpath] = out_pdf
    return extracted


def _build_chunk_parts_map(schema_catalog_path: Path | None) -> dict[str, list[str]]:
    """Index chunked ``.partNNN`` keys by logical archive base key from ``schema_catalog``."""
    if schema_catalog_path is None or not schema_catalog_path.is_file():
        return {}
    df = pd.read_parquet(schema_catalog_path, columns=["r2_key"])
    grouped: dict[str, list[str]] = defaultdict(list)
    for rk in df["r2_key"].astype(str).tolist():
        if ".part" in rk:
            base, suffix = rk.rsplit(".part", 1)
            if suffix.isdigit():
                grouped[base].append(rk)
    return {k: sorted(v) for k, v in grouped.items()}


def _write_checkpoint(
    df_sum: pd.DataFrame,
    df_tbl: pd.DataFrame,
    *,
    out_dir: Path,
    summary_filename: str,
    tables_filename: str,
    bucket: str,
    extractor_tool: str,
    dpi: int,
    max_pages: int,
    private_enclave: bool,
    pii_blocked_count: int,
) -> tuple[tuple[Path, Path], tuple[Path, Path]]:
    """Atomically write summary + table Silver Parquets and receipts."""
    out_dir.mkdir(parents=True, exist_ok=True)
    source_shas: dict[str, str] = {}
    if not df_sum.empty:
        for rk, sha in zip(
            df_sum["source_r2_key"].astype(str),
            df_sum["source_sha256"].astype(str),
            strict=True,
        ):
            parent_key, _ = split_archive_member_key(rk)
            clean_sha = sha.strip()
            if parent_key and clean_sha:
                source_shas.setdefault(parent_key, clean_sha)

    silver_prefix = "silver_private/v1" if private_enclave else "silver/v1"
    visibility = "private" if private_enclave else "public"
    sum_silver_r2_key = f"{silver_prefix}/pdf_reports/{summary_filename}"
    tbl_silver_r2_key = f"{silver_prefix}/pdf_reports/{tables_filename}"
    fallback_lineage_key = f"{silver_prefix}/pdf_reports/pdf_document_summary.parquet"

    source_urls = [f"r2://{bucket}/{rk}" for rk in sorted(source_shas)[:200]] or [
        f"r2://{bucket}/{fallback_lineage_key}"
    ]
    extra_base: dict[str, Any] = {
        "extractor_tool": extractor_tool,
        "dpi": int(dpi),
        "max_pages": int(max_pages),
        "documents_processed": int(len(df_sum)),
        "table_rows_extracted": int(len(df_tbl)),
        "pii_blocked_count": int(pii_blocked_count),
    }
    if not source_shas:
        extra_base["derived_from"] = [fallback_lineage_key]
    if private_enclave:
        extra_base["enclave_classification"] = ENCLAVE_CLASSIFICATION

    parser_ver = adapter_parser_version("archive_pdf_ocr")
    enclave_cls = ENCLAVE_CLASSIFICATION if private_enclave else None

    sum_pair = write_silver_parquet(
        df_sum,
        out_dir / summary_filename,
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        raw_sha256=source_shas or None,
        visibility=visibility,
        adapter_id="archive_pdf_ocr",
        parser_version=parser_ver,
        silver_r2_key=sum_silver_r2_key,
        enclave_classification=enclave_cls,
        extra_meta=dict(extra_base),
    )
    tbl_pair = write_silver_parquet(
        df_tbl,
        out_dir / tables_filename,
        expected_columns=PDF_TABLE_ROWS_COLUMNS,
        arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        raw_sha256=source_shas or None,
        visibility=visibility,
        adapter_id="archive_pdf_ocr",
        parser_version=parser_ver,
        silver_r2_key=tbl_silver_r2_key,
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
        rec_path.write_text(
            json.dumps(rec, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return sum_pair, tbl_pair


def _merge_frames(
    prev_sum: pd.DataFrame,
    prev_tbl: pd.DataFrame,
    new_sum: pd.DataFrame,
    new_tbl: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    sum_parts = [d for d in (prev_sum, new_sum) if not d.empty]
    if sum_parts:
        m_sum = (
            pd.concat(sum_parts, ignore_index=True)
            .loc[:, list(PDF_DOCUMENT_SUMMARY_COLUMNS)]
            .drop_duplicates(subset=["source_r2_key"], keep="last")
            .sort_values("source_r2_key", kind="mergesort")
            .reset_index(drop=True)
        )
    else:
        m_sum = pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))

    new_keys = set(new_sum["source_r2_key"].astype(str)) if not new_sum.empty else set()
    tbl_parts: list[pd.DataFrame] = []
    if not prev_tbl.empty:
        keep = prev_tbl.loc[~prev_tbl["source_r2_key"].astype(str).isin(new_keys)]
        if not keep.empty:
            tbl_parts.append(keep)
    if not new_tbl.empty:
        tbl_parts.append(new_tbl)
    if tbl_parts:
        m_tbl = (
            pd.concat(tbl_parts, ignore_index=True)
            .loc[:, list(PDF_TABLE_ROWS_COLUMNS)]
            .sort_values(["source_r2_key", "page_num", "row_index"], kind="mergesort")
            .reset_index(drop=True)
        )
    else:
        m_tbl = pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))
    return m_sum, m_tbl


def run_archive_pdfs_ocr(
    summary_df: pd.DataFrame,
    *,
    out_dir: Path,
    summary_filename: str,
    tables_filename: str,
    client: R2Client | None,
    schema_catalog_path: Path | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
    engine: str = "auto",
    fast_ocr_bin: Path | str | None = None,
    fast_ocr_backend: str = "auto",
    batch_size: int = 48,
    max_pages: int = 40,
    dpi: int = 180,
    triage_dpi: int = 100,
    min_free_gib: float = DEFAULT_MIN_FREE_DISK_GIB,
    resume: bool = False,
    private_enclave: bool = False,
    extra_quarantine: dict[str, str] | None = None,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
) -> dict[str, Any]:
    """Run ``fast-ocr`` across archive-embedded or enclave PDFs grouped by parent archive."""
    out_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(out_dir, min_free_gib=min_free_gib)

    resolved_engine, resolved_bin = resolve_ocr_engine(engine, fast_ocr_bin=fast_ocr_bin)
    extractor_tool = (
        fast_ocr_extractor_tool(fast_ocr_backend)
        if resolved_engine == "fast-ocr"
        else OCR_EXTRACTOR_TOOL
    )

    sum_pq = out_dir / summary_filename
    tbl_pq = out_dir / tables_filename
    prev_sum = (
        pd.read_parquet(sum_pq).loc[:, list(PDF_DOCUMENT_SUMMARY_COLUMNS)]
        if resume and sum_pq.is_file()
        else pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
    )
    prev_tbl = (
        pd.read_parquet(tbl_pq).loc[:, list(PDF_TABLE_ROWS_COLUMNS)]
        if resume and tbl_pq.is_file()
        else pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS))
    )
    done_keys: set[str] = (
        set(prev_sum["source_r2_key"].astype(str)) if not prev_sum.empty else set()
    )
    blocked_extra = dict(extra_quarantine or {})
    chunk_parts_map = _build_chunk_parts_map(schema_catalog_path)

    # Group eligible rows by parent archive key.
    by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped: list[dict[str, str]] = []
    pii_blocked: set[str] = set()

    for row in sorted(
        summary_df.to_dict(orient="records"),
        key=lambda r: str(r.get("source_r2_key") or ""),
    ):
        rk = str(row.get("source_r2_key") or "").strip()
        if not rk or rk in done_keys:
            continue
        parent_key, _ = split_archive_member_key(rk)
        if is_ballot_image_archive_key(parent_key):
            skipped.append({"r2_key": rk, "reason": "excluded_ballot_image_archive"})
            continue
        if not private_enclave:
            if bool(row.get("pii_flagged")):
                pii_blocked.add(rk)
                skipped.append({"r2_key": rk, "reason": "prior_pii_flagged"})
                continue
            if parent_key in KNOWN_MISLABELED_MIRROR_KEYS or rk in KNOWN_MISLABELED_MIRROR_KEYS:
                skipped.append({"r2_key": rk, "reason": "known_mislabeled"})
                continue
            if parent_key in KNOWN_MANUAL_REVIEW_GATES or rk in KNOWN_MANUAL_REVIEW_GATES:
                skipped.append({"r2_key": rk, "reason": "manual_review_gate"})
                continue
            if parent_key in blocked_extra or rk in blocked_extra:
                skipped.append({"r2_key": rk, "reason": "audit_quarantine"})
                continue
        by_parent[parent_key].append(row)

    cur_sum = prev_sum
    cur_tbl = prev_tbl
    total_parents = len(by_parent)
    processed_docs = 0

    for p_idx, parent_key in enumerate(sorted(by_parent), start=1):
        assert_disk_headroom(out_dir, min_free_gib=min_free_gib)
        rows = by_parent[parent_key]
        is_archive = any("::" in str(r["source_r2_key"]) for r in rows)

        with tempfile.TemporaryDirectory(dir=out_dir, prefix="arch_ocr_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            try:
                parent_dest = tmp_root / Path(parent_key).name
                local_parent = _materialize_parent_object(
                    parent_key,
                    dest_path=parent_dest,
                    client=client,
                    chunk_parts_map=chunk_parts_map,
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                )
            except Exception as exc:
                for r in rows:
                    skipped.append(
                        {
                            "r2_key": str(r["source_r2_key"]),
                            "reason": f"fetch_err:{type(exc).__name__}",
                        }
                    )
                continue

            jobs: list[PdfOcrJob] = []
            if is_archive:
                member_rows = {
                    split_archive_member_key(str(r["source_r2_key"]))[1]: r for r in rows
                }
                ext_dir = tmp_root / "members"
                ext_dir.mkdir(parents=True, exist_ok=True)
                try:
                    extracted = _extract_selected_members(
                        local_parent, list(member_rows.keys()), extract_dir=ext_dir
                    )
                except Exception as exc:
                    for r in rows:
                        skipped.append(
                            {
                                "r2_key": str(r["source_r2_key"]),
                                "reason": f"extract_err:{type(exc).__name__}",
                            }
                        )
                    continue
                for mpath, row in sorted(member_rows.items()):
                    pdf_p = extracted.get(mpath)
                    if pdf_p is None:
                        skipped.append(
                            {"r2_key": str(row["source_r2_key"]), "reason": "missing_member"}
                        )
                        continue
                    jobs.append(
                        PdfOcrJob(
                            pdf_path=pdf_p,
                            source_r2_key=str(row["source_r2_key"]),
                            source_sha256=str(row.get("source_sha256") or ""),
                            source_group=str(row.get("source_group") or ""),
                            source_trust=str(row.get("source_trust") or "official_or_primary"),
                            doc_category=str(row.get("doc_category") or "official_election_pdf"),
                        )
                    )
            else:
                for row in rows:
                    jobs.append(
                        PdfOcrJob(
                            pdf_path=local_parent,
                            source_r2_key=str(row["source_r2_key"]),
                            source_sha256=str(row.get("source_sha256") or ""),
                            source_group=str(row.get("source_group") or ""),
                            source_trust=str(row.get("source_trust") or "official_or_primary"),
                            doc_category=str(row.get("doc_category") or "official_election_pdf"),
                        )
                    )

            parent_accepted: list[tuple[pd.DataFrame, dict[str, Any]]] = []
            for start in range(0, len(jobs), max(1, int(batch_size))):
                chunk = jobs[start : start + max(1, int(batch_size))]
                if resolved_engine == "fast-ocr":
                    outputs: dict[str, tuple[pd.DataFrame, dict[str, Any]]] = {}
                    try:
                        outputs = ocr_pdf_batch_fast_ocr(
                            chunk,
                            fast_ocr_bin=resolved_bin,
                            backend=fast_ocr_backend,
                            max_pages=int(max_pages),
                            dpi=int(dpi),
                            triage_dpi=int(triage_dpi),
                        )
                    except Exception:
                        for single in chunk:
                            try:
                                outputs.update(
                                    ocr_pdf_batch_fast_ocr(
                                        [single],
                                        fast_ocr_bin=resolved_bin,
                                        backend=fast_ocr_backend,
                                        max_pages=int(max_pages),
                                        dpi=int(dpi),
                                        triage_dpi=int(triage_dpi),
                                    )
                                )
                            except Exception as exc:
                                skipped.append(
                                    {
                                        "r2_key": single.source_r2_key,
                                        "reason": f"ocr_err:{type(exc).__name__}",
                                    }
                                )
                else:
                    outputs = {}
                    for single in chunk:
                        try:
                            outputs[single.source_r2_key] = ocr_pdf_to_tables(
                                single.pdf_path,
                                source_r2_key=single.source_r2_key,
                                source_sha256=single.source_sha256,
                                source_group=single.source_group,
                                source_trust=single.source_trust,
                                doc_category=single.doc_category,
                                max_pages=int(max_pages),
                                dpi=int(dpi),
                                engine="tesseract",
                            )
                        except Exception as exc:
                            skipped.append(
                                {
                                    "r2_key": single.source_r2_key,
                                    "reason": f"ocr_err:{type(exc).__name__}",
                                }
                            )

                for job in chunk:
                    res = outputs.get(job.source_r2_key)
                    if res is None:
                        continue
                    tdf, sdict = res
                    if sdict["pii_flagged"] and not private_enclave:
                        pii_blocked.add(job.source_r2_key)
                        skipped.append(
                            {"r2_key": job.source_r2_key, "reason": "pdf_ocr_pii_marker_blocked"}
                        )
                        continue
                    parent_accepted.append((tdf, sdict))
                    processed_docs += 1

            if parent_accepted:
                new_sum, new_tbl = ocr_results_to_frames(parent_accepted)
                cur_sum, cur_tbl = _merge_frames(cur_sum, cur_tbl, new_sum, new_tbl)
                _write_checkpoint(
                    cur_sum,
                    cur_tbl,
                    out_dir=out_dir,
                    summary_filename=summary_filename,
                    tables_filename=tables_filename,
                    bucket=bucket,
                    extractor_tool=extractor_tool,
                    dpi=int(dpi),
                    max_pages=int(max_pages),
                    private_enclave=private_enclave,
                    pii_blocked_count=len(pii_blocked),
                )

        print(
            f"[archive_pdf_ocr:{extractor_tool}] parent {p_idx}/{total_parents} "
            f"({Path(parent_key).name}) docs_done={processed_docs} "
            f"total_sum={len(cur_sum)} total_tbl={len(cur_tbl)} skip={len(skipped)}",
            flush=True,
        )

    if total_parents == 0:
        _write_checkpoint(
            cur_sum,
            cur_tbl,
            out_dir=out_dir,
            summary_filename=summary_filename,
            tables_filename=tables_filename,
            bucket=bucket,
            extractor_tool=extractor_tool,
            dpi=int(dpi),
            max_pages=int(max_pages),
            private_enclave=private_enclave,
            pii_blocked_count=len(pii_blocked),
        )

    catalog = {
        "schema_version": "eavs_archive_pdf_ocr_catalog.v1",
        "generated_at_utc": _utc_now(),
        "bucket": bucket,
        "engine": resolved_engine,
        "extractor_tool": extractor_tool,
        "private_enclave": bool(private_enclave),
        "summary": {
            "input_rows": int(len(summary_df)),
            "parents_processed": int(total_parents),
            "documents_processed_this_run": int(processed_docs),
            "total_silver_documents": int(len(cur_sum)),
            "total_table_rows": int(len(cur_tbl)),
            "skipped_count": int(len(skipped)),
            "pii_blocked_count": int(len(pii_blocked)),
        },
        "skipped_reasons": dict(Counter(s["reason"] for s in skipped)),
    }
    assert_no_private_leaks(catalog, label="archive_pdf_ocr_catalog.v1.json")
    return catalog


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pdf-summary-parquet", type=Path, action="append", required=True)
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--summary-filename", required=True)
    p.add_argument("--tables-filename", required=True)
    p.add_argument("--out-catalog", type=Path, required=True)
    p.add_argument("--schema-catalog", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--eavs-data-dir", type=Path, default=None)
    p.add_argument("--corpora-root", type=Path, default=None)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument("--engine", choices=VALID_OCR_ENGINES, default="auto")
    p.add_argument("--fast-ocr-bin", type=Path, default=None)
    p.add_argument("--fast-ocr-backend", choices=VALID_FAST_OCR_BACKENDS, default="auto")
    p.add_argument("--batch-size", type=int, default=48)
    p.add_argument("--max-pages", type=int, default=40)
    p.add_argument("--dpi", type=int, default=180)
    p.add_argument("--triage-dpi", type=int, default=100)
    p.add_argument("--max-rps", type=float, default=2.0)
    p.add_argument("--min-free-gib", type=float, default=DEFAULT_MIN_FREE_DISK_GIB)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--private-enclave", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    frames = [pd.read_parquet(p) for p in args.pdf_summary_parquet]
    summary_df = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    extra_q = load_extra_quarantine_keys(args.audit_json)
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        max_rps=float(args.max_rps),
    )
    catalog = run_archive_pdfs_ocr(
        summary_df,
        out_dir=args.out_dir,
        summary_filename=args.summary_filename,
        tables_filename=args.tables_filename,
        client=client,
        schema_catalog_path=args.schema_catalog,
        bucket=args.bucket,
        engine=args.engine,
        fast_ocr_bin=args.fast_ocr_bin,
        fast_ocr_backend=args.fast_ocr_backend,
        batch_size=int(args.batch_size),
        max_pages=int(args.max_pages),
        dpi=int(args.dpi),
        triage_dpi=int(args.triage_dpi),
        min_free_gib=float(args.min_free_gib),
        resume=bool(args.resume),
        private_enclave=bool(args.private_enclave),
        extra_quarantine=extra_q,
        eavs_data_dir=args.eavs_data_dir,
        corpora_root=args.corpora_root,
    )
    args.out_catalog.parent.mkdir(parents=True, exist_ok=True)
    args.out_catalog.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(catalog["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
