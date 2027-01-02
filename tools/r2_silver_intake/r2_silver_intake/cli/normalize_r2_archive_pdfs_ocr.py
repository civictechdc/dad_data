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
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import stat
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
    resolve_catalog_row_source_trust,
)
from r2_silver_intake.cli._archive_pdf_ocr_checkpoint import (
    ArchiveResumeKey,
    append_archive_checkpoint_batch,
    append_archive_checkpoint_events,
    archive_checkpoint_paths,
    finalize_archive_silver_pair,
    load_archive_resume_state,
    make_archive_resume_key,
    row_etag,
    safe_str_field,
    split_archive_member_key,
)
from r2_silver_intake.cli._pdf_ocr_checkpoint import doc_checkpoint_event
from r2_silver_intake.cli._pdf_ocr_selection import (
    PII_DENIALS,
    load_source_catalog,
    public_ocr_denials,
)
from r2_silver_intake.cli._runner_common import adapter_parser_version
from r2_silver_intake.cli._source_keys import InvalidSourceKey, source_id
from r2_silver_intake.cli.probe_r2_archive import (
    load_extra_quarantine_keys,
    resolve_local_asset_path,
)
from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.intake.adapters.pdf_integrity import validate_pdf_zip_size
from r2_silver_intake.intake.adapters.pdf_ocr import (
    OCR_EXTRACTOR_TOOL,
    VALID_FAST_OCR_BACKENDS,
    VALID_OCR_ENGINES,
    PdfOcrJob,
    fast_ocr_extractor_tool,
    ocr_pdf_batch_fast_ocr,
    ocr_pdf_to_tables,
    resolve_ocr_engine,
)
from r2_silver_intake.intake.archive_safety import (
    MAX_TAR_BUNDLE_TOTAL_BYTES,
    MAX_TAR_MEMBER_BYTES,
    TarArchiveBudget,
    UnsafeElectionMember,
    ZipMemberBudget,
    copy_stream_bounded,
    is_archive_safety_error,
    validate_member_name,
)
from r2_silver_intake.intake.oracle import KNOWN_MANUAL_REVIEW_GATES, KNOWN_MISLABELED_MIRROR_KEYS

DEFAULT_MIN_FREE_DISK_GIB: float = 25.0
_BALLOT_IMAGE_ARCHIVE_MARKERS: tuple[str, ...] = (
    "/mitchell.zip",
    "ballot_images",
    "tarrant_2024g_ballots",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_archive_pdf_ocr_job(row: Mapping[str, Any], pdf_path: Path) -> PdfOcrJob:
    """Construct a ``PdfOcrJob`` with normalized ODCS ``source_trust``."""
    rk = str(row["source_r2_key"])
    source_group = str(row.get("source_group") or "")
    return PdfOcrJob(
        pdf_path=pdf_path,
        source_r2_key=rk,
        source_sha256=str(row.get("source_sha256") or ""),
        source_group=source_group,
        source_trust=resolve_catalog_row_source_trust(rk, row=row, source_group=source_group),
        doc_category=str(row.get("doc_category") or "official_election_pdf"),
    )


def is_ballot_image_archive_key(r2_key: str) -> bool:
    """Return True for raw individual ballot-image scan containers excluded from PDF OCR."""
    low = r2_key.lower()
    return any(tok in low for tok in _BALLOT_IMAGE_ARCHIVE_MARKERS)


def _normalize_member_relpath(raw: str) -> str:
    while raw.startswith("./"):
        raw = raw[2:]
    return raw


def _cleanup_paths(paths: Sequence[Path]) -> None:
    for p in paths:
        p.unlink(missing_ok=True)


def _extract_selected_members(
    archive_path: Path,
    member_paths: Sequence[str],
    *,
    extract_dir: Path,
    max_member_bytes: int = MAX_TAR_MEMBER_BYTES,
    max_total_bytes: int = MAX_TAR_BUNDLE_TOTAL_BYTES,
) -> dict[str, Path]:
    """Safely extract only requested PDF members with path, member-type, and byte caps."""
    wanted_by_norm: dict[str, str] = {}
    for mpath in sorted(set(member_paths)):
        validate_member_name(mpath, raise_unsafe=True)
        norm = _normalize_member_relpath(mpath)
        if not norm:
            raise UnsafeElectionMember(f"Unsafe empty archive member path blocked: {mpath!r}")
        wanted_by_norm[norm] = mpath

    extract_root = extract_dir.resolve()
    extracted: dict[str, Path] = {}
    created_paths: list[Path] = []
    low = archive_path.name.lower()

    if low.endswith(".zip") or zipfile.is_zipfile(archive_path):
        try:
            validate_pdf_zip_size(archive_path, max_bytes=int(max_total_bytes))
        except ValueError as exc:
            raise UnsafeElectionMember(f"Unsafe election ZIP: {exc}") from exc
        zip_budget = ZipMemberBudget(
            remaining=int(max_total_bytes),
            member_limit=int(max_member_bytes),
            raise_unsafe=True,
        )
        try:
            with zipfile.ZipFile(archive_path) as zf:
                info_by_norm: dict[str, zipfile.ZipInfo] = {}
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    info_by_norm[_normalize_member_relpath(info.filename)] = info
                for idx, norm_mpath in enumerate(sorted(wanted_by_norm)):
                    orig_mpath = wanted_by_norm[norm_mpath]
                    info = info_by_norm.get(norm_mpath)
                    if info is None:
                        continue
                    ftype = stat.S_IFMT(info.external_attr >> 16)
                    if ftype and ftype != stat.S_IFREG:
                        raise UnsafeElectionMember(
                            "Unsafe election ZIP member type blocked (non-regular file): "
                            f"{info.filename!r}"
                        )
                    cap = zip_budget.reserve(info, raise_unsafe=True)
                    out_pdf = extract_dir / f"mem_{idx:05d}.pdf"
                    if not out_pdf.resolve().is_relative_to(extract_root):
                        raise UnsafeElectionMember(
                            f"Unsafe archive extraction target blocked: {orig_mpath!r}"
                        )
                    created_paths.append(out_pdf)
                    written = 0
                    try:
                        with zf.open(info, "r") as src, out_pdf.open("wb") as dst:
                            written = copy_stream_bounded(
                                src,
                                dst,
                                max_bytes=cap,
                                context=info.filename,
                                raise_unsafe=True,
                                kind="ZIP",
                            )
                    finally:
                        zip_budget.charge_expansion(info, written)
                    extracted[orig_mpath] = out_pdf
        except BaseException:
            _cleanup_paths(created_paths)
            raise
        return extracted

    tar_budget = TarArchiveBudget(
        remaining=int(max_total_bytes),
        member_limit=int(max_member_bytes),
        raise_unsafe=True,
    )
    remaining_norms = set(wanted_by_norm)
    idx_by_norm = {norm: idx for idx, norm in enumerate(sorted(wanted_by_norm))}
    try:
        with tarfile.open(archive_path, "r:*") as tf:
            for mem in tf:
                if not remaining_norms:
                    break
                norm_name = _normalize_member_relpath(mem.name)
                if norm_name not in remaining_norms:
                    continue
                orig_mpath = wanted_by_norm[norm_name]
                validate_member_name(mem.name, raise_unsafe=True)
                if not mem.isfile():
                    raise UnsafeElectionMember(
                        f"Unsafe election TAR member type blocked (non-regular file): {mem.name!r}"
                    )
                mem_budget = tar_budget.reserve(mem)
                src = tf.extractfile(mem)
                if src is None:
                    raise UnsafeElectionMember(
                        f"Unsafe election TAR unreadable member: {mem.name!r}"
                    )
                out_pdf = extract_dir / f"mem_{idx_by_norm[norm_name]:05d}.pdf"
                if not out_pdf.resolve().is_relative_to(extract_root):
                    raise UnsafeElectionMember(
                        f"Unsafe archive extraction target blocked: {orig_mpath!r}"
                    )
                created_paths.append(out_pdf)
                written = 0
                try:
                    with src, out_pdf.open("wb") as dst:
                        written = copy_stream_bounded(
                            src,
                            dst,
                            max_bytes=mem_budget.cap,
                            context=mem.name,
                            raise_unsafe=True,
                            kind="TAR",
                        )
                    mem_budget.expanded = max(mem_budget.expanded, written)
                finally:
                    tar_budget.charge(mem, mem_budget)
                extracted[orig_mpath] = out_pdf
                remaining_norms.discard(norm_name)
    except BaseException:
        _cleanup_paths(created_paths)
        raise
    return extracted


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

    try:
        parts = chunk_parts_map.get(source_id(parent_key))
    except InvalidSourceKey:
        parts = chunk_parts_map.get(parent_key.lower())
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


def _canonical_key_set(keys: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for key in keys:
        out.add(key)
        try:
            out.add(source_id(key))
        except InvalidSourceKey:
            pass
    return out


def _build_chunk_parts_map(keys: Mapping[str, Any]) -> dict[str, list[str]]:
    """Index chunked ``.partNNN`` keys by logical archive base key from ``schema_catalog``."""
    grouped: dict[str, list[str]] = defaultdict(list)
    for rk in keys:
        if ".part" in rk:
            base, suffix = rk.rsplit(".part", 1)
            if suffix.isdigit():
                grouped[base].append(keys[rk]["r2_key"])
    return {k: sorted(v) for k, v in grouped.items()}


def run_archive_pdfs_ocr(
    summary_df: pd.DataFrame,
    *,
    out_dir: Path,
    summary_filename: str,
    tables_filename: str,
    client: R2Client | None,
    schema_catalog_path: Path | None = None,
    source_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    allow_empty_catalog: bool = False,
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
    ocr_version: str | None = None,
    max_member_bytes: int = MAX_TAR_MEMBER_BYTES,
    max_total_bytes: int = MAX_TAR_BUNDLE_TOTAL_BYTES,
) -> dict[str, Any]:
    """Run ``fast-ocr`` across archive-embedded or enclave PDFs grouped by parent archive."""
    if source_catalog is not None:
        eff_catalog: Mapping[str, Mapping[str, Any]] = source_catalog
    elif schema_catalog_path is not None:
        eff_catalog = load_source_catalog(schema_catalog_path, client=client)
    elif private_enclave or allow_empty_catalog:
        eff_catalog = {}
    else:
        eff_catalog = load_source_catalog(None, client=client)
    if not private_enclave and not eff_catalog and not allow_empty_catalog:
        raise ValueError(
            "source_catalog must be non-empty for public archive PDF OCR "
            "(pass --schema-catalog, an R2 client with manifests/schema_catalog.parquet, "
            "or allow_empty_catalog=True in tests)."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(out_dir, min_free_gib=min_free_gib)

    resolved_engine, resolved_bin = resolve_ocr_engine(engine, fast_ocr_bin=fast_ocr_bin)
    extractor_tool = (
        fast_ocr_extractor_tool(fast_ocr_backend)
        if resolved_engine == "fast-ocr"
        else OCR_EXTRACTOR_TOOL
    )
    parser_ver = str(ocr_version or adapter_parser_version("archive_pdf_ocr"))
    ckpt_path, shard_dir = archive_checkpoint_paths(out_dir, summary_filename)

    if resume:
        rstate = load_archive_resume_state(
            out_dir=out_dir,
            summary_filename=summary_filename,
            tables_filename=tables_filename,
            ocr_engine=extractor_tool,
            ocr_version=parser_ver,
            dpi=int(dpi),
            max_pages=int(max_pages),
            private_enclave=private_enclave,
        )
        completed_resume: set[ArchiveResumeKey] = rstate["completed"]
        pii_blocked: set[str] = rstate["pii_blocked"]
        kept_summary_keys: set[str] = rstate["kept_summary_keys"]
        prev_sum_path: Path | None = rstate["prev_sum_path"]
        prev_tbl_path: Path | None = rstate["prev_tbl_path"]
        prior_sum_shards: list[Path] = rstate["prior_sum_shards"]
        prior_tbl_shards: list[Path] = rstate["prior_tbl_shards"]
        next_batch_idx: int = rstate["next_batch_index"]
    else:
        shutil.rmtree(shard_dir, ignore_errors=True)
        ckpt_path.unlink(missing_ok=True)
        completed_resume = set()
        pii_blocked = set()
        kept_summary_keys = set()
        prev_sum_path = None
        prev_tbl_path = None
        prior_sum_shards = []
        prior_tbl_shards = []
        next_batch_idx = 1

    shard_dir.mkdir(parents=True, exist_ok=True)
    new_sum_shards: list[Path] = []
    new_tbl_shards: list[Path] = []
    reprocessed_keys: set[str] = set()
    batch_shards_written = 0
    blocked_extra_keys = _canonical_key_set(extra_quarantine or ())
    mislabeled_keys = _canonical_key_set(KNOWN_MISLABELED_MIRROR_KEYS)
    manual_gate_keys = _canonical_key_set(KNOWN_MANUAL_REVIEW_GATES)
    chunk_parts_map = _build_chunk_parts_map(eff_catalog)

    # Group eligible rows by parent archive key. Run PII, ballot-image, and quarantine checks
    # BEFORE --resume short-circuiting so newly flagged keys always evict prior public outputs.
    by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pre_blocked_events: list[dict[str, Any]] = []
    seen_input_keys: set[str] = set()

    raw_records = sorted(
        summary_df.to_dict(orient="records"),
        key=lambda r: str(r.get("source_r2_key") or ""),
    )
    denied = (
        {}
        if private_enclave
        else public_ocr_denials(
            raw_records,
            prior_keys=rstate["previous_summary_keys"] if resume else (),
            source_catalog=eff_catalog,
            parts=chunk_parts_map,
        )
    )
    evict_keys = set(denied)
    if resume and not private_enclave:
        quarantine_all = mislabeled_keys | manual_gate_keys | blocked_extra_keys
        for prev_rk in rstate["previous_summary_keys"]:
            if not prev_rk or prev_rk in evict_keys:
                continue
            prev_parent, _ = split_archive_member_key(prev_rk)
            if is_ballot_image_archive_key(prev_parent):
                evict_keys.add(prev_rk)
                continue
            try:
                prev_check = {prev_rk, prev_parent, source_id(prev_rk), source_id(prev_parent)}
            except InvalidSourceKey:
                evict_keys.add(prev_rk)
                continue
            if prev_check & quarantine_all:
                evict_keys.add(prev_rk)
    pii_blocked.update(k for k, reason in denied.items() if reason in PII_DENIALS)
    pre_skipped = [{"r2_key": k, "reason": denied[k]} for k in sorted(denied)]
    skipped = list(pre_skipped)
    for row in raw_records:
        rk = safe_str_field(row.get("source_r2_key"))
        if not rk or rk in seen_input_keys:
            continue
        seen_input_keys.add(rk)
        parent_key, _ = split_archive_member_key(rk)
        if rk in denied:
            if denied[rk] in PII_DENIALS:
                ev = doc_checkpoint_event(
                    source_r2_key=rk,
                    source_sha256=safe_str_field(row.get("source_sha256")),
                    disposition="pii_blocked",
                    reason=denied[rk],
                )
                ev["source_etag"] = row_etag(row)
                pre_blocked_events.append(ev)
            continue
        if is_ballot_image_archive_key(parent_key):
            evict_keys.add(rk)
            skipped.append({"r2_key": rk, "reason": "excluded_ballot_image_archive"})
            continue
        if not private_enclave:
            try:
                check_keys = {rk, parent_key, source_id(rk), source_id(parent_key)}
            except InvalidSourceKey:
                evict_keys.add(rk)
                skipped.append({"r2_key": rk, "reason": "quarantine_unreviewed"})
                continue
            if check_keys & mislabeled_keys:
                evict_keys.add(rk)
                skipped.append({"r2_key": rk, "reason": "known_mislabeled"})
                continue
            if check_keys & manual_gate_keys:
                evict_keys.add(rk)
                skipped.append({"r2_key": rk, "reason": "manual_review_gate"})
                continue
            if check_keys & blocked_extra_keys:
                evict_keys.add(rk)
                skipped.append({"r2_key": rk, "reason": "audit_quarantine"})
                continue
        ark = make_archive_resume_key(
            source_r2_key=rk,
            source_sha256=safe_str_field(row.get("source_sha256")),
            source_etag=row_etag(row),
            ocr_engine=extractor_tool,
            ocr_version=parser_ver,
            dpi=int(dpi),
        )
        if ark in completed_resume:
            continue
        by_parent[parent_key].append(row)

    if pre_blocked_events:
        append_archive_checkpoint_events(
            events=pre_blocked_events,
            ckpt_path=ckpt_path,
            batch_id=f"b{next_batch_idx:05d}",
            ocr_engine=extractor_tool,
            ocr_version=parser_ver,
            dpi=int(dpi),
        )
        next_batch_idx += 1

    total_parents = len(by_parent)
    processed_docs = 0

    for p_idx, parent_key in enumerate(sorted(by_parent), start=1):
        assert_disk_headroom(out_dir, min_free_gib=min_free_gib)
        rows = by_parent[parent_key]
        etag_by_key = {safe_str_field(r.get("source_r2_key")): row_etag(r) for r in rows}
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
                member_rows: dict[str, dict[str, Any]] = {}
                for r in rows:
                    m_rel = _normalize_member_relpath(
                        split_archive_member_key(str(r["source_r2_key"]))[1]
                    )
                    member_rows.setdefault(m_rel, r)
                ext_dir = tmp_root / "members"
                ext_dir.mkdir(parents=True, exist_ok=True)
                try:
                    extracted = _extract_selected_members(
                        local_parent,
                        list(member_rows.keys()),
                        extract_dir=ext_dir,
                        max_member_bytes=int(max_member_bytes),
                        max_total_bytes=int(max_total_bytes),
                    )
                except Exception as exc:
                    if is_archive_safety_error(exc):
                        raise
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
                    jobs.append(_build_archive_pdf_ocr_job(row, pdf_p))
            else:
                for row in rows:
                    jobs.append(_build_archive_pdf_ocr_job(row, local_parent))

            parent_accepted: list[tuple[pd.DataFrame, dict[str, Any]]] = []
            parent_events: list[dict[str, Any]] = []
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
                        ev = doc_checkpoint_event(
                            source_r2_key=job.source_r2_key,
                            source_sha256=job.source_sha256,
                            disposition="pii_blocked",
                            reason="pdf_ocr_pii_marker_blocked",
                            summary=sdict,
                        )
                        ev["source_etag"] = etag_by_key.get(job.source_r2_key, "")
                        parent_events.append(ev)
                        continue
                    pii_blocked.discard(job.source_r2_key)
                    parent_accepted.append((tdf, sdict))
                    reprocessed_keys.add(job.source_r2_key)
                    disp = "needs_ocr_retry" if bool(sdict.get("needs_ocr")) else "complete"
                    ev = doc_checkpoint_event(
                        source_r2_key=job.source_r2_key,
                        source_sha256=job.source_sha256,
                        disposition=disp,
                        summary=sdict,
                    )
                    ev["source_etag"] = etag_by_key.get(job.source_r2_key, "")
                    parent_events.append(ev)
                    processed_docs += 1

            if parent_accepted or parent_events:
                batch_id = f"b{next_batch_idx:05d}"
                next_batch_idx += 1
                sum_shard, tbl_shard = append_archive_checkpoint_batch(
                    batch_id=batch_id,
                    parent_accepted=parent_accepted,
                    parent_events=parent_events,
                    shard_dir=shard_dir,
                    ckpt_path=ckpt_path,
                    ocr_engine=extractor_tool,
                    ocr_version=parser_ver,
                    dpi=int(dpi),
                )
                if sum_shard is not None:
                    new_sum_shards.append(sum_shard)
                    batch_shards_written += 1
                if tbl_shard is not None:
                    new_tbl_shards.append(tbl_shard)

        print(
            f"[archive_pdf_ocr:{extractor_tool}] parent {p_idx}/{total_parents} "
            f"({Path(parent_key).name}) docs_done={processed_docs} "
            f"shards={batch_shards_written} skip={len(skipped)}",
            flush=True,
        )

    total_sum_rows, total_tbl_rows = finalize_archive_silver_pair(
        out_dir=out_dir,
        summary_filename=summary_filename,
        tables_filename=tables_filename,
        bucket=bucket,
        extractor_tool=extractor_tool,
        parser_version=parser_ver,
        dpi=int(dpi),
        max_pages=int(max_pages),
        private_enclave=private_enclave,
        pii_blocked_keys=pii_blocked,
        evict_keys=evict_keys,
        reprocessed_keys=reprocessed_keys,
        prev_sum_path=prev_sum_path,
        prev_tbl_path=prev_tbl_path,
        prior_sum_shards=prior_sum_shards,
        prior_tbl_shards=prior_tbl_shards,
        new_sum_shards=new_sum_shards,
        new_tbl_shards=new_tbl_shards,
        kept_summary_keys=kept_summary_keys,
        shard_dir=shard_dir,
    )

    catalog = {
        "schema_version": "eavs_archive_pdf_ocr_catalog.v1",
        "generated_at_utc": _utc_now(),
        "bucket": bucket,
        "engine": resolved_engine,
        "extractor_tool": extractor_tool,
        "ocr_version": parser_ver,
        "dpi": int(dpi),
        "private_enclave": bool(private_enclave),
        "checkpoint_file": ckpt_path.name,
        "summary": {
            "input_rows": int(len(summary_df)),
            "parents_processed": int(total_parents),
            "documents_processed_this_run": int(processed_docs),
            "total_silver_documents": int(total_sum_rows),
            "total_table_rows": int(total_tbl_rows),
            "batch_shards_written": int(batch_shards_written),
            "skipped_count": int(len(skipped)),
            "pii_blocked_count": int(len(pii_blocked)),
        },
        "pii_blocked_keys": sorted(pii_blocked),
        "pre_skipped": pre_skipped,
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
    if args.schema_catalog is not None:
        source_catalog: Mapping[str, Mapping[str, Any]] | None = load_source_catalog(
            args.schema_catalog
        )
    else:
        source_catalog = None
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        max_rps=float(args.max_rps),
    )
    if source_catalog is None and not args.private_enclave:
        source_catalog = load_source_catalog(None, client=client)
    catalog = run_archive_pdfs_ocr(
        summary_df,
        out_dir=args.out_dir,
        summary_filename=args.summary_filename,
        tables_filename=args.tables_filename,
        client=client,
        schema_catalog_path=args.schema_catalog,
        source_catalog=source_catalog,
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
