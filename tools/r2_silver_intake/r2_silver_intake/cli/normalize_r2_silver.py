#!/usr/bin/env python3
"""Streaming DRY Silver Parquet normalizer for reconciled R2 raw archives.

Reads ``schema_catalog.parquet`` produced by ``probe_r2_archive.py``, streams eligible
unique SHA-256 raw objects per format family (ENR, GeoJSON, Tabular/Excel/Tar bundles,
CVR canonical counts, and selective official PDF reports), enforces fail-closed PII,
mislabel quarantine, and vote-conservation gates, writes ZSTD Silver Parquets with
``.sha256.json`` receipts, and optionally uploads them to private R2 under ``silver/v1/``.
"""

from __future__ import annotations

import argparse
import bz2
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import threading
from typing import Any
import zipfile
import zlib

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    find_forbidden_tokens,
    load_r2_token,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._runner_common import (
    adapter_parser_version,
    add_selective_replay_args,
    assert_r2_keys_group_closure,
    extract_df_gap_meta,
    is_output_fresh,
    load_r2_keys_file,
    matches_selective_filters,
    parse_clusters_arg,
    read_delimited_text_checked,
    redact_error,
    resolve_override,
    sniff_cvr_format_from_lines,
    sniff_cvr_zip_vendor_format,
)
from r2_silver_intake.cli.probe_r2_archive import (
    load_extra_quarantine_keys,
    resolve_local_asset_path,
)
from r2_silver_intake.common import (
    assert_disk_headroom,
    assert_entity_grain_pii_clean,
    verify_parquet_receipt,
)
from r2_silver_intake.compression_utils import decompress_bytes_if_needed
from r2_silver_intake.intake.adapters.archive_unpacker import (
    convert_gis_to_geojson_silver,
    parse_clarity_detail_txt,
    parse_clarity_detail_xls,
    unpack_sqlite_gz_to_frames,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
    aggregate_cvr_delimited_lines,
    aggregate_cvr_zip_bytes,
    aggregate_dominion_4row_csv,
    aggregate_dominion_json_cvr,
    aggregate_ess_xlsx_cvr,
    aggregate_macomb_jsonl_cvr,
    aggregate_nist_or_hart_xml,
    apply_clearballot_precinct_crosswalk,
    assert_cvr_source_allowed,
    decode_text_bytes,
    extract_dominion_manifest_name,
    extract_dominion_manifest_prefix,
    is_clearballot_sidecar_member,
    is_dominion_manifest_or_config_key,
    is_excel_payload_bytes,
    is_non_cvr_summary_or_log_csv,
    load_clearballot_precincts_csv,
    load_dominion_manifest_bundle_from_mapping,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
    finalize_enr_frame,
    parse_az_cdn_json,
    parse_clarity_detail_xml,
    parse_clarity_summary_csv,
    parse_enhancedvoting_json,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
    deduplicate_gis_features,
    parse_geojson_features,
    parse_geopackage_features,
    validate_state_bbox,
)
from r2_silver_intake.intake.adapters.json_structured import parse_tally_enr_json
from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    PdfExtractionResult,
    extract_pdf_document,
    pdf_results_to_frames,
)
from r2_silver_intake.intake.adapters.tabular import (
    drop_subtotal_rows,
    is_crystal_reports_precinct_workbook,
    is_rla_audit_report,
    is_superseded_stata_dta,
    normalize_empty_strings_to_null,
    parse_crystal_reports_precinct_workbook,
    parse_dotnet_dataset_xml_bytes,
    parse_fvap_evag_xml_bytes,
    read_csv_bytes_strict,
    read_excel_workbook_calamine,
    read_stata_dta_safe,
    stream_tar_csv_bundle,
    strip_rla_ballot_serial_cols,
    unwrap_dataframe_formula_literals,
)
from r2_silver_intake.intake.oracle import (
    RemapDirective,
    detect_pii_zip_members,
    lookup_mirror_quarantine_or_remap,
    strip_part_suffix,
)
from r2_silver_intake.intake.pii_policy import (
    _HARD_REAL_PII_COL_RE,
    PRIVATE_RESTRICTED_LICENSE,
    check_catalog_record_pii_gate,
    classify_pii_columns,
    has_individual_pii,
    is_path_hard_blocked,
    normalize_policy_col_name,
    sanitize_dataframe_for_silver,
)
from r2_silver_intake.intake.registry import (
    canonical_header_sig,
    normalize_col_name,
    should_suppress_remap_route,
)
from r2_silver_intake.intake.schema_probe import (
    MIN_INTAKE_FREE_DISK_GIB,
)
from r2_silver_intake.intake.writers import write_parquet_with_receipt, write_silver_parquet

ALL_FAMILIES: tuple[str, ...] = (
    "enr",
    "geojson",
    "tabular",
    "excel",
    "tar_bundle",
    "sqlite",
    "cvr_canonical",
    "pdf_report",
)
LARGE_EXCEL_CVR_SEQUENTIAL_BYTES: int = 50 * 1024 * 1024  # 50 MiB RAM guard

TABULAR_INDEX_COLUMNS: tuple[str, ...] = (
    "silver_r2_key",
    "family",
    "source_group",
    "header_sig",
    "source_file_count",
    "row_count",
    "col_count",
    "subtotals_dropped",
    "parquet_bytes",
    "parquet_sha256",
    "columns_json",
    "source_r2_keys_json",
)

TABULAR_INDEX_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("silver_r2_key", pa.string()),
        ("family", pa.string()),
        ("source_group", pa.string()),
        ("header_sig", pa.string()),
        ("source_file_count", pa.int64()),
        ("row_count", pa.int64()),
        ("col_count", pa.int64()),
        ("subtotals_dropped", pa.int64()),
        ("parquet_bytes", pa.int64()),
        ("parquet_sha256", pa.string()),
        ("columns_json", pa.string()),
        ("source_r2_keys_json", pa.string()),
    ]
)

_SAFE_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_STATE_ABBR_SET = frozenset(
    {
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "DC",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
        "PR",
        "GU",
        "VI",
        "AS",
        "MP",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_FORBIDDEN_TABULAR_CVR_COLS: frozenset[str] = frozenset(
    {
        "cast_vote_record",
        "tabulator_cvr",
        "cvr_number",
        "cvrnumber",
        "cvr_id",
        "tabulator_num",
        "tabulatornum",
        "imprinted_id",
        "imprintedid",
        "unique_voting_identifier",
        "voting_session_identifier",
        "ballot_internal_uuid",
        "original_ballot_exception",
        "remaining_ballot_exception",
    }
)
_BALLOT_ID_COOCCUR_COLS: frozenset[str] = frozenset(
    {"ballot_style", "ballot_style_id", "precinct_id", "tabulator", "batch", "choice_1_1"}
)
_SHIFTED_CVR_TOKENS = ("cvrnumber", "tabulatornum", "imprintedid", "cast vote record")
_PROVENANCE_COLS: frozenset[str] = frozenset(
    {
        "source_r2_key",
        "source_sha256",
        "source_sheet",
        "source_bundle_key",
        "source_member",
        "source_cols_json",
        "source_group",
        "source_trust",
    }
)


def _has_shifted_cvr_header(df: pd.DataFrame) -> bool:
    """Detect shifted Dominion/ES&S CVR headers hiding inside data rows 0..4."""
    head = df.head(5)
    for _, row in head.iterrows():
        cells = " ".join(str(v).strip().lower() for v in list(row.values)[:14])
        hits = sum(1 for tok in _SHIFTED_CVR_TOKENS if tok in cells)
        if hits >= 2 or ("cvrnumber" in cells and "batchid" in cells):
            return True
    return False


def _slug(val: str, max_len: int = 48) -> str:
    cleaned = _SAFE_SLUG_RE.sub("_", (val or "").lower()).strip("_")
    return (cleaned or "misc")[:max_len]


_MULTI_STATE_TIER_SEG_RE = re.compile(r"^tier\d+[a-z]?_", re.IGNORECASE)


def _infer_state_abbr(r2_key: str) -> str:
    """Infer 2-letter US state/territory code honoring S1 remaps before path heuristics."""
    _, remap_dir = lookup_mirror_quarantine_or_remap(r2_key)
    if remap_dir is not None and remap_dir.remap_state:
        st = remap_dir.remap_state.strip().upper()
        if st in _STATE_ABBR_SET:
            return st

    path_segs = [s for s in r2_key.split("/") if s]
    if not path_segs:
        return ""
    dir_segs = path_segs[:-1]
    filename = path_segs[-1]

    # 1. Exact 2-letter directory segment (rightmost / deepest wins).
    for seg in reversed(dir_segs):
        up = seg.upper()
        if len(up) == 2 and up in _STATE_ABBR_SET:
            return up

    # 2. Filename sub-tokens (e.g. rcv_report_CA_sfo_2024_11.tar.xz, ga_fulton_2024.csv).
    for tok in re.split(r"[_\-.]+", filename):
        up = tok.upper()
        if len(up) == 2 and up in _STATE_ABBR_SET:
            return up

    # 3. Parent folder sub-tokens (rightmost first), skipping multi-state tier umbrella folders.
    for seg in reversed(dir_segs):
        sub_matches = [
            tok.upper()
            for tok in re.split(r"[_\-.]+", seg)
            if len(tok) == 2 and tok.upper() in _STATE_ABBR_SET
        ]
        if _MULTI_STATE_TIER_SEG_RE.match(seg) and len(set(sub_matches)) > 1:
            continue
        if sub_matches:
            return sub_matches[0]
    return ""


def _is_superseded_skip(r2_key: str) -> bool:
    """Return True when declarative ``overrides.json`` marks ``r2_key`` as ``superseded_skip``."""
    ov = resolve_override(r2_key)
    return ov is not None and (ov.format or "").strip().lower() == "superseded_skip"


def _remapped_jurisdiction_and_cycle(
    remap_dir: RemapDirective | None,
) -> tuple[str, str]:
    """Build canonical ``(jurisdiction_name, election_label)`` overrides from ``RemapDirective``."""
    if remap_dir is None:
        return "", ""
    state = (remap_dir.remap_state or "").strip().upper()
    county = (remap_dir.remap_county or "").strip()
    cycle = (remap_dir.remap_cycle or "").strip()
    if county and state:
        jur = f"{county}, {state}"
    elif state:
        jur = state
    else:
        jur = county
    return jur, cycle


def _collect_remap_extra_meta(remaps: Sequence[RemapDirective]) -> dict[str, Any]:
    """Build Gate-2-compliant ``remapped_from_r2_key`` and ``remap_reason`` receipt metadata."""
    deduped: dict[str, RemapDirective] = {}
    for item in remaps:
        key = item.remapped_from_r2_key or item.r2_key
        if key:
            deduped[key] = item
    if not deduped:
        return {}
    ordered = [deduped[k] for k in sorted(deduped)]
    entries: list[dict[str, Any]] = []
    for item in ordered:
        src_key = item.remapped_from_r2_key or item.r2_key
        reason = (item.reason or "").strip() or f"S1 override remap for {src_key}"
        entry: dict[str, Any] = {
            "r2_key": item.r2_key,
            "remapped_from_r2_key": src_key,
            "remap_reason": reason,
        }
        if item.remap_state:
            entry["remap_state"] = item.remap_state
        if item.remap_county:
            entry["remap_county"] = item.remap_county
        if item.remap_cycle:
            entry["remap_cycle"] = item.remap_cycle
        if item.remap_route:
            entry["remap_route"] = item.remap_route
        entries.append(entry)
    if len(entries) == 1:
        only = entries[0]
        meta: dict[str, Any] = {
            "remapped_from_r2_key": only["remapped_from_r2_key"],
            "remap_reason": only["remap_reason"],
            "remapped_inputs": entries,
        }
        for k in ("remap_state", "remap_county", "remap_cycle", "remap_route"):
            if k in only:
                meta[k] = only[k]
        return meta
    return {
        "remapped_from_r2_key": "; ".join(e["remapped_from_r2_key"] for e in entries),
        "remap_reason": "; ".join(
            f"{e['remapped_from_r2_key']}: {e['remap_reason']}" for e in entries
        ),
        "remapped_inputs": entries,
    }


def _is_geopackage_row(row: Mapping[str, Any], raw_head: bytes = b"") -> bool:
    """Detect GeoPackage (``.gpkg`` / ``.gpkg.gz``) inputs via catalog metadata or magic bytes."""
    rk_low = str(row.get("r2_key") or "").lower()
    fmt = str(row.get("detected_format") or "").strip().lower()
    vhint = str(row.get("vendor_hint") or "").strip().lower()
    if fmt == "gpkg" or vhint == "geopackage" or rk_low.endswith((".gpkg", ".gpkg.gz")):
        return True
    return (
        len(raw_head) >= 72
        and raw_head[:16] == b"SQLite format 3\x00"
        and raw_head[68:72] == b"GPKG"
    )


def _is_fvap_evag_xml_row(row: Mapping[str, Any]) -> bool:
    """Detect FVAP EVAG XML inputs routed into the tabular family (aligned with registry.py)."""
    rk_low = str(row.get("r2_key") or "").lower()
    fmt = str(row.get("detected_format") or "").strip().lower()
    vhint = str(row.get("vendor_hint") or "").strip().lower()
    if vhint == "fvap_evag_xml":
        return True
    return "fvap_evag" in rk_low and (fmt == "xml" or rk_low.endswith((".xml", ".xml.gz")))


def sanitize_geojson_properties_for_public(
    df: pd.DataFrame,
    *,
    r2_key: str,
    license_class: str = "",
    source_group: str = "",
    enforce_license_gate: bool = True,
) -> tuple[pd.DataFrame | None, str]:
    """Enforce public PII column policy on ``properties_json`` for GeoJSON & GeoPackage frames."""
    if df.empty or "properties_json" not in df.columns:
        return df, ""
    prop_keys_set: set[str] = set()
    for pj in df["properties_json"].dropna():
        try:
            pobj = json.loads(pj)
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(pobj, dict):
            prop_keys_set.update(str(k) for k in pobj.keys())
    geo_policy = classify_pii_columns(
        sorted(prop_keys_set),
        r2_key=r2_key,
        license_class=license_class,
        source_group=source_group,
        enforce_license_gate=enforce_license_gate,
    )
    if not geo_policy["admissible"]:
        return None, f"pii_col_gate:{geo_policy['reason']}"
    drop_raw = {str(c) for c in (geo_policy.get("drop_cols") or ())}
    if not drop_raw:
        return df, ""
    drop_norm = {normalize_policy_col_name(c) for c in drop_raw}

    def _strip_geo_drop_cols(pj_val: Any) -> Any:
        if not isinstance(pj_val, str) or not pj_val:
            return pj_val
        try:
            pobj = json.loads(pj_val)
        except json.JSONDecodeError:
            return pj_val
        if not isinstance(pobj, dict):
            return pj_val
        cleaned = {
            k: v
            for k, v in pobj.items()
            if str(k) not in drop_raw and normalize_policy_col_name(k) not in drop_norm
        }
        return json.dumps(cleaned, sort_keys=True)

    out = df.copy()
    out["properties_json"] = out["properties_json"].map(_strip_geo_drop_cols)
    return out, ""


def _gunzip_if_needed(raw: bytes) -> bytes:
    return decompress_bytes_if_needed(raw)


def _fetch_or_reuse_raw(
    client: R2Client,
    r2_key: str,
    dest_path: Path,
    *,
    expected_size: int = 0,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
) -> Path:
    """Reuse matching local disk asset when available; otherwise stream from R2."""
    local_path = resolve_local_asset_path(
        r2_key,
        eavs_data_dir=eavs_data_dir,
        corpora_root=corpora_root,
    )
    if local_path is not None and (
        expected_size <= 0 or local_path.stat().st_size == expected_size
    ):
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(local_path.read_bytes())
        return dest_path
    client.download_to_file(r2_key, dest_path)
    return dest_path


_HARD_BLOCK_QUARANTINE_TOKENS: tuple[str, ...] = (
    "pii",
    "ocr",
    "probe_error",
    "empty_or_corrupt",
    "exact_inner_duplicate",
)


def _is_hard_block_quarantine_reason(reason: str) -> bool:
    low = (reason or "").lower()
    return any(tok in low for tok in _HARD_BLOCK_QUARANTINE_TOKENS)


_DEFERRED_PDF_CVR_TAR_BASENAMES: frozenset[str] = frozenset(
    {
        "ct_town_tabulator_pdfs.tar.gz",
        "harrison__cvr_pdfs.tar.gz",
        "shackleford__cvr_pdfs.tar.gz",
    }
)
_MAX_TAR_CVR_MEMBER_BYTES: int = 512 * 1024 * 1024
_MAX_TAR_CVR_TOTAL_BYTES: int = 1024 * 1024 * 1024
_TAR_CVR_SKIP_DOC_TOKENS: tuple[str, ...] = ("readme", "codebook", "guide", "license")


def _member_headers_contain_pii(
    headers: Sequence[str],
    *,
    source_r2_key: str,
    member_name: str,
) -> bool:
    """Return True if any inspected CVR member header hits hard or individual PII gates."""
    clean_hdrs = [str(h or "").strip() for h in headers if str(h or "").strip()]
    if not clean_hdrs:
        return False
    for h in clean_hdrs:
        norm = normalize_policy_col_name(h)
        if norm and _HARD_REAL_PII_COL_RE.search(norm):
            return True
    pii_res = has_individual_pii(
        clean_hdrs,
        r2_key=source_r2_key,
        allowlist_key=member_name,
        enforce_license_gate=False,
    )
    if pii_res["has_pii"]:
        return True
    pol = classify_pii_columns(
        clean_hdrs,
        r2_key=source_r2_key,
        allowlist_key=member_name,
        enforce_license_gate=False,
    )
    return not pol["admissible"]


def _collect_json_keys_bounded(obj: Any, *, max_nodes: int = 200) -> list[str]:
    """Collect dict keys across a JSON payload up to ``max_nodes`` containers."""
    keys: set[str] = set()
    stack: list[Any] = [obj]
    seen = 0
    while stack and seen < max_nodes:
        cur = stack.pop()
        seen += 1
        if isinstance(cur, dict):
            for k, v in cur.items():
                keys.add(str(k))
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(cur, list):
            for item in cur[:10]:
                if isinstance(item, (dict, list)):
                    stack.append(item)
    return sorted(keys)


def _stream_extract_tar_member_capped(
    src_fh: Any,
    dest: Path,
    *,
    member_cap: int,
    remaining_total: int,
) -> int:
    """Copy a tar member in chunks while strictly enforcing per-member and cumulative byte caps."""
    written = 0
    limit = min(member_cap, remaining_total)
    with dest.open("wb") as out_fh:
        while True:
            chunk = src_fh.read(1 << 20)
            if not chunk:
                break
            written += len(chunk)
            if written > limit:
                raise OverflowError("tar_extracted_size_exceeded")
            out_fh.write(chunk)
    return written


_LOG = logging.getLogger(__name__)


def _isolate_cross_state_remap_slug(
    base_slug: str,
    remap_dir: RemapDirective | None,
    *,
    group_size: int,
    max_len: int = 40,
) -> str:
    """Split cross-state remapped rows out of multi-file clusters, keeping siblings intact."""
    if remap_dir is None or not remap_dir.remap_state or group_size <= 1:
        return base_slug
    parts = ["remapped", remap_dir.remap_state]
    if remap_dir.remap_county:
        parts.append(remap_dir.remap_county)
    if remap_dir.remap_cycle:
        parts.append(remap_dir.remap_cycle)
    return _slug("_".join(parts), max_len=max_len)


def _aggregate_cvr_tar_bundle(
    tar_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    jurisdiction_name: str = "",
    election_label: str = "",
    license_class: str = "open_academic_civic",
    quarantine_reason: str = "",
    extra_quarantine_keys: Mapping[str, str] | None = None,
    enforce_license_gate: bool = True,
    max_tar_extracted_bytes: int = _MAX_TAR_CVR_TOTAL_BYTES,
) -> tuple[pd.DataFrame | None, str]:
    """Safely unpack structured CVR tar bundles while explicitly deferring PDF CVR tars."""
    tar_base = Path(source_r2_key).name.lower()
    if tar_base in _DEFERRED_PDF_CVR_TAR_BASENAMES:
        return None, "tar_pdf_deferred"

    frames: list[pd.DataFrame] = []
    saw_pdf = False
    saw_structured = False
    total_extracted = 0
    manifest_raw: dict[str, bytes] = {}
    member_entries: list[tuple[str, Path]] = []

    with tempfile.TemporaryDirectory(prefix="cvr_tar_") as td:
        td_root = Path(td)
        with tarfile.open(tar_path, mode="r:*") as tf:
            for m_idx, member in enumerate(tf.getmembers()):
                if not member.isfile():
                    continue
                mname = member.name.replace("\\", "/")
                if mname.startswith("/") or ".." in mname.split("/"):
                    continue
                ml = mname.lower()
                base = ml.rsplit("/", 1)[-1]
                if ml.startswith("__macosx/") or "/__macosx/" in ml or base.startswith("._"):
                    continue
                # Fail closed BEFORE extraction on any PII path or member filename hit.
                if is_path_hard_blocked(
                    source_r2_key, allowlist_key=mname
                ) is not None or detect_pii_zip_members([mname]):
                    return None, "pii_member_blocked"
                if member.size <= 0 or member.size > _MAX_TAR_CVR_MEMBER_BYTES:
                    continue
                if total_extracted + member.size > max_tar_extracted_bytes:
                    return None, "tar_extracted_size_exceeded"
                if base.endswith(".pdf"):
                    saw_pdf = True
                    continue
                if is_clearballot_sidecar_member(mname):
                    continue
                if any(tok in base for tok in _TAR_CVR_SKIP_DOC_TOKENS):
                    continue
                src_fh = tf.extractfile(member)
                if src_fh is None:
                    continue
                safe_ext = "".join(Path(base).suffixes)[-16:]
                dest = td_root / f"m_{m_idx}{safe_ext}"
                try:
                    with src_fh:
                        copied = _stream_extract_tar_member_capped(
                            src_fh,
                            dest,
                            member_cap=_MAX_TAR_CVR_MEMBER_BYTES,
                            remaining_total=max_tar_extracted_bytes - total_extracted,
                        )
                except OverflowError:
                    dest.unlink(missing_ok=True)
                    return None, "tar_extracted_size_exceeded"
                total_extracted += copied
                if is_dominion_manifest_or_config_key(mname):
                    dm_name = _dominion_manifest_suffix_name(mname)
                    if dm_name in _DOMINION_SIBLING_MANIFEST_FILENAMES:
                        try:
                            raw_m = dest.read_bytes()
                            decoded_m = (
                                bz2.decompress(raw_m)
                                if raw_m[:3] == b"BZh"
                                else _gunzip_if_needed(raw_m)
                            )
                            obj = json.loads(decode_text_bytes(decoded_m))
                            if isinstance(obj, dict):
                                manifest_raw[dm_name] = raw_m
                        except (
                            OSError,
                            EOFError,
                            zlib.error,
                            ValueError,
                            UnicodeDecodeError,
                        ) as exc:
                            _LOG.warning(
                                "Skipping invalid Dominion manifest %s in %s: %s",
                                mname,
                                source_r2_key,
                                redact_error(exc),
                            )
                    continue
                member_entries.append((mname, dest))

        bundle_c: dict[str, str] = {}
        bundle_cand: dict[str, str] = {}
        bundle_p: dict[str, str] = {}
        bundle_cg: dict[str, str] = {}
        bundle_label = ""
        bundle_jur = ""
        if manifest_raw:
            try:
                (
                    (bundle_c, bundle_cand, bundle_p, bundle_cg),
                    (bundle_label, bundle_jur),
                ) = load_dominion_manifest_bundle_from_mapping(manifest_raw)
            except (OSError, EOFError, zlib.error, ValueError) as exc:
                _LOG.warning(
                    "Failed to decode Dominion manifest bundle for %s: %s",
                    source_r2_key,
                    redact_error(exc),
                )

        for mname, dest in member_entries:
            ml = mname.lower()
            mem_key = f"{source_r2_key}::{mname}"
            if ml.endswith(".zip"):
                saw_structured = True
                zbytes = dest.read_bytes()
                try:
                    import io as _io

                    with zipfile.ZipFile(_io.BytesIO(zbytes)) as nzf:
                        z_names = [n for n in nzf.namelist() if not n.endswith("/")]
                        for zn in z_names:
                            if is_path_hard_blocked(
                                source_r2_key, allowlist_key=zn
                            ) is not None or detect_pii_zip_members([zn]):
                                return None, "pii_member_blocked"
                        if sum(zi.file_size for zi in nzf.infolist()) > max_tar_extracted_bytes:
                            return None, "tar_extracted_size_exceeded"
                except zipfile.BadZipFile:
                    continue
                vfmt = sniff_cvr_zip_vendor_format(zbytes)
                mdf = aggregate_cvr_zip_bytes(
                    zbytes,
                    source_r2_key=mem_key,
                    vendor_format=vfmt,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    election_label=election_label,
                    license_class=license_class,
                    quarantine_reason=quarantine_reason,
                    extra_quarantine_keys=extra_quarantine_keys,
                    enforce_license_gate=enforce_license_gate,
                )
            elif ml.endswith((".xlsx", ".xls", ".xlsm")):
                saw_structured = True
                with dest.open("rb") as mfh:
                    member_head8 = mfh.read(8)
                if is_excel_payload_bytes(member_head8, r2_key=mname):
                    try:
                        peek_sheets = read_excel_workbook_calamine(dest)
                    except Exception:
                        peek_sheets = {}
                    for sdf in peek_sheets.values():
                        if _member_headers_contain_pii(
                            list(sdf.columns), source_r2_key=source_r2_key, member_name=mname
                        ):
                            return None, "pii_member_blocked"
                        for _, srow in sdf.head(4).iterrows():
                            if _member_headers_contain_pii(
                                [str(v) for v in srow.tolist()],
                                source_r2_key=source_r2_key,
                                member_name=mname,
                            ):
                                return None, "pii_member_blocked"
                    mdf = aggregate_ess_xlsx_cvr(
                        dest,
                        source_r2_key=mem_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                    )
                else:
                    raw_m = dest.read_bytes()
                    raw_m = _gunzip_if_needed(raw_m) if raw_m[:2] == b"\x1f\x8b" else raw_m
                    lines = decode_text_bytes(raw_m).splitlines(keepends=True)
                    if is_non_cvr_summary_or_log_csv(lines):
                        continue
                    vfmt, sniff_delim = sniff_cvr_format_from_lines(lines, r2_key=mem_key)
                    if vfmt == "non_cvr_summary":
                        continue
                    head_lines = [ln for ln in lines[:12] if ln.strip()][:5]
                    delim_chk = sniff_delim or ","
                    for hln in head_lines:
                        try:
                            h_fields = next(csv.reader([hln], delimiter=delim_chk), [])
                        except csv.Error:
                            h_fields = hln.split(delim_chk)
                        if _member_headers_contain_pii(
                            h_fields, source_r2_key=source_r2_key, member_name=mname
                        ):
                            return None, "pii_member_blocked"
                    if vfmt == "dominion_csv_4row":
                        mdf = aggregate_dominion_4row_csv(
                            lines,
                            source_r2_key=mem_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            delimiter=sniff_delim,
                        )
                    else:
                        mdf = aggregate_cvr_delimited_lines(
                            lines,
                            source_r2_key=mem_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            delimiter=sniff_delim,
                        )
            elif ml.endswith((".json", ".json.gz")):
                saw_structured = True
                raw_j = dest.read_bytes()
                try:
                    j_obj = json.loads(decode_text_bytes(_gunzip_if_needed(raw_j)))
                    j_keys = _collect_json_keys_bounded(j_obj)
                    if _member_headers_contain_pii(
                        j_keys, source_r2_key=source_r2_key, member_name=mname
                    ):
                        return None, "pii_member_blocked"
                except Exception:
                    pass
                mdf = aggregate_dominion_json_cvr(
                    raw_j,
                    source_r2_key=mem_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name or bundle_jur,
                    election_label=election_label or bundle_label,
                    contest_lookup=bundle_c or None,
                    candidate_lookup=bundle_cand or None,
                    precinct_lookup=bundle_p or None,
                    counting_group_lookup=bundle_cg or None,
                )
            elif ml.endswith((".xml", ".xml.gz")):
                saw_structured = True
                mdf = aggregate_nist_or_hart_xml(
                    _gunzip_if_needed(dest.read_bytes()),
                    source_r2_key=mem_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                )
            elif ml.endswith((".csv", ".csv.gz", ".tsv", ".tsv.gz", ".txt", ".txt.gz")):
                saw_structured = True
                raw_m = dest.read_bytes()
                raw_m = _gunzip_if_needed(raw_m) if raw_m[:2] == b"\x1f\x8b" else raw_m
                lines = decode_text_bytes(raw_m).splitlines(keepends=True)
                if is_non_cvr_summary_or_log_csv(lines):
                    continue
                vfmt, sniff_delim = sniff_cvr_format_from_lines(lines, r2_key=mem_key)
                if vfmt == "non_cvr_summary":
                    continue
                # Inspect the first 5 non-empty lines (covers Dominion 4-row headers) BEFORE pivot.
                head_lines = [ln for ln in lines[:12] if ln.strip()][:5]
                delim_chk = sniff_delim or ","
                for hln in head_lines:
                    try:
                        h_fields = next(csv.reader([hln], delimiter=delim_chk), [])
                    except csv.Error:
                        h_fields = hln.split(delim_chk)
                    if _member_headers_contain_pii(
                        h_fields, source_r2_key=source_r2_key, member_name=mname
                    ):
                        return None, "pii_member_blocked"
                if vfmt == "dominion_csv_4row":
                    mdf = aggregate_dominion_4row_csv(
                        lines,
                        source_r2_key=mem_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        delimiter=sniff_delim,
                    )
                else:
                    mdf = aggregate_cvr_delimited_lines(
                        lines,
                        source_r2_key=mem_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        delimiter=sniff_delim,
                    )
            else:
                continue
            if mdf is not None and not mdf.empty:
                frames.append(mdf)

    if not saw_structured and saw_pdf:
        return None, "tar_pdf_deferred"
    if not frames:
        return None, "empty_tar_cvr"
    return pd.concat(frames, ignore_index=True), ""


def _effective_cvr_quarantine_args(
    rk: str,
    row: Mapping[str, Any],
    extra_quarantine: dict[str, str],
    remap_dir: RemapDirective | None,
) -> tuple[str, dict[str, str]]:
    """Preserve hard-block quarantine reasons while clearing remapped mislabel annotations."""
    raw_q = str(row.get("quarantine_reason") or "")
    if remap_dir is None:
        return raw_q, extra_quarantine
    eff_q = raw_q if _is_hard_block_quarantine_reason(raw_q) else ""
    if not extra_quarantine:
        return eff_q, extra_quarantine
    base_key = strip_part_suffix(rk)
    if rk not in extra_quarantine and base_key not in extra_quarantine:
        return eff_q, extra_quarantine
    filtered_extra = dict(extra_quarantine)
    for key in (rk, base_key):
        if key in filtered_extra and not _is_hard_block_quarantine_reason(str(filtered_extra[key])):
            filtered_extra.pop(key, None)
    return eff_q, filtered_extra


def _is_row_admissible(
    row: dict[str, Any],
    extra_quarantine: dict[str, str],
    *,
    enforce_license_gate: bool = True,
) -> tuple[bool, str]:
    """Fail-closed admission gate enforced before ANY raw object enters Silver."""
    rk = str(row.get("r2_key") or "")
    route = str(row.get("route") or "")
    q_reason = str(row.get("quarantine_reason") or "")
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
    if q_entry is not None:
        return False, q_entry[0]
    if rk in extra_quarantine:
        ext_q = str(extra_quarantine[rk])
        if remap_dir is None or _is_hard_block_quarantine_reason(ext_q):
            return False, ext_q
    pii_ok, pii_reason = check_catalog_record_pii_gate(
        row, enforce_license_gate=enforce_license_gate
    )
    if not pii_ok:
        return False, pii_reason
    if route == "pdf_needs_ocr" or route.startswith("skip_"):
        return False, route
    if route.startswith("quarantine_") and (
        remap_dir is None
        or "pii" in route.lower()
        or "empty_or_corrupt" in route.lower()
        or "corrupt" in route.lower()
    ):
        return False, route
    if q_reason:
        if remap_dir is None or _is_hard_block_quarantine_reason(q_reason):
            return False, q_reason
    return True, ""


_PUBLIC_FORBIDDEN_EXCL_REASON_TOKENS: tuple[str, ...] = (
    PRIVATE_RESTRICTED_LICENSE,
    "silver_private/",
    "private_enclave_do_not_publish_public",
    "private_enclave_restricted",
)


_CVR_ERROR_TELEMETRY_EXACT: frozenset[str] = frozenset(
    {
        "error",
        "exception",
        "corrupt",
        "failed",
        "non_cvr_summary_zip",
        "non_cvr_summary_or_log",
        "empty_cvr",
        "tar_pdf_deferred",
        "empty_tar_cvr",
        "exceeds_max_file_mib",
        "cvr_gate",
    }
)


def _is_cvr_error_telemetry_reason(reason: str) -> bool:
    """Return True for CVR skip reasons emitted into ``families.cvr_canonical.errors``."""
    prefix = str(reason or "").strip().lower().split(":", 1)[0]
    if not prefix:
        return False
    return (
        prefix.startswith(("parse_err", "pii_", "pdf_pii"))
        or prefix.endswith(("_err", "_error"))
        or prefix in _CVR_ERROR_TELEMETRY_EXACT
    )


def _sanitize_public_skip_reason(reason: str) -> str:
    """Scrub host paths, private tokens, and secrets from public catalog/receipt skip reasons."""
    clean_reason = redact_error(reason, max_len=160)
    low = clean_reason.lower()
    if any(tok in low for tok in _PUBLIC_FORBIDDEN_EXCL_REASON_TOKENS):
        return "blocked_private_policy"
    if find_forbidden_tokens(clean_reason):
        clean_reason = clean_reason.split(":", 1)[0].strip() or "redacted_runtime_error"
        if find_forbidden_tokens(clean_reason):
            return "redacted_runtime_error"
    return clean_reason


def _record_excluded_input(
    excluded_shas: dict[str, str],
    excluded_reasons: dict[str, str],
    row: Mapping[str, Any],
    reason: str,
) -> None:
    """Record a runtime-skipped pre-admitted input for public excluded-input freshness parity."""
    rk = str(row.get("r2_key") or "").strip()
    sha = str(row.get("sha256") or "").strip().lower()
    if not rk or not sha:
        return
    excluded_shas[rk] = sha
    excluded_reasons[rk] = _sanitize_public_skip_reason(reason)


def _disjoint_excluded(
    excluded_shas: dict[str, str],
    excluded_reasons: dict[str, str],
    emitted_shas: Mapping[str, str],
) -> tuple[dict[str, str] | None, dict[str, str] | None]:
    """Strip any emitted key from excluded-input maps so receipts never overlap."""
    rem_shas = {k: v for k, v in excluded_shas.items() if k not in emitted_shas}
    rem_reasons = {k: v for k, v in excluded_reasons.items() if k in rem_shas}
    return (rem_shas or None), (rem_reasons or None)


def _deduplicate_columns(raw_cols: Sequence[Any]) -> list[str]:
    """Normalize and deduplicate column names cleanly without dropping or colliding."""
    used: set[str] = set()
    out: list[str] = []
    for idx, col in enumerate(raw_cols):
        base = normalize_col_name(str(col)) or f"col_{idx}"
        cand = base
        if cand in used:
            suffix = 2
            while f"{base}_{suffix}" in used:
                suffix += 1
            cand = f"{base}_{suffix}"
        used.add(cand)
        out.append(cand)
    return out


def _coerce_frame_to_arrow_strings(df: pd.DataFrame) -> pd.DataFrame:
    """Safely prepare heterogeneous tabular columns for ZSTD Parquet emission."""
    clean = df.copy()
    clean.columns = _deduplicate_columns(list(clean.columns))
    for col in clean.columns:
        if pd.api.types.is_object_dtype(clean[col]) or pd.api.types.is_string_dtype(clean[col]):
            clean[col] = clean[col].map(lambda v: "" if pd.isna(v) else str(v))
    return clean


def _upload_silver_pair(
    client: R2Client | None,
    pq_path: Path,
    rec_path: Path,
    silver_r2_key: str,
    *,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    """Record SHA-256/row metadata, optionally upload Parquet + receipt to R2, and cleanup."""
    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
    meta = pq.read_metadata(pq_path)
    rec_r2_key = f"{silver_r2_key}.sha256.json"
    uploaded = False
    if upload and client is not None:
        client.put_file(silver_r2_key, pq_path, content_type="application/octet-stream")
        rec_payload = json.loads(rec_path.read_text(encoding="utf-8"))
        # Strip any local filesystem path inside receipt before private R2 upload.
        rec_payload.pop("local_path", None)
        rec_payload["silver_r2_key"] = silver_r2_key
        client.put_json(rec_r2_key, rec_payload)
        uploaded = True
        if not keep_local:
            pq_path.unlink(missing_ok=True)
            rec_path.unlink(missing_ok=True)
    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": rec_r2_key,
        "parquet_bytes": int(size_bytes),
        "parquet_sha256": sha_hex,
        "parquet_md5": md5_hex,
        "row_count": int(meta.num_rows),
        "col_count": int(meta.num_columns),
        "uploaded": uploaded,
    }


def _parse_clarity_summary_csv(
    raw: bytes,
    *,
    source_r2_key: str,
    source_sha256: str,
    state_abbr: str,
    source_trust: str,
) -> pd.DataFrame:
    """Normalize Clarity ``summary.zip`` / CSVs via ``enr.parse_clarity_summary_csv``."""
    return parse_clarity_summary_csv(
        raw,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        state_abbr=state_abbr,
        source_trust=source_trust,
    )


def run_enr_family(
    rows: list[dict[str, Any]],
    *,
    client: R2Client,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    extra_quarantine: dict[str, str],
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    only_stale: bool = False,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Normalize all eligible Clarity XML/summary, EnhancedVoting, and AZ cdn1 ENR files."""
    enr_out_pq = stage_dir / "silver" / "v1" / "enr" / "election_results_canonical.parquet"
    enr_silver_key = "silver/v1/enr/election_results_canonical.parquet"
    if only_stale:
        exp_enr_shas: dict[str, str] = {}
        for row in rows:
            ok, _ = _is_row_admissible(
                row, extra_quarantine, enforce_license_gate=enforce_license_gate
            )
            if not ok or int(row.get("stored_bytes") or 0) > max_bytes:
                continue
            rk_chk = str(row["r2_key"])
            vhint = str(row.get("vendor_hint") or "")
            route = str(row.get("route") or "")
            if (
                not _is_superseded_skip(rk_chk)
                and route == "json_enr"
                and vhint not in ("enhancedvoting_json", "az_cdn_json", "tally_enr_json")
            ):
                continue
            exp_enr_shas[rk_chk] = str(row.get("sha256") or "")
        if exp_enr_shas and is_output_fresh(
            enr_out_pq,
            expected_raw_shas=exp_enr_shas,
            parser_version=adapter_parser_version("enr"),
            visibility="public",
        ):
            art = _upload_silver_pair(
                client,
                enr_out_pq,
                enr_out_pq.with_name(enr_out_pq.name + ".sha256.json"),
                enr_silver_key,
                upload=False,
                keep_local=True,
            )
            return {
                "family": "enr",
                "candidates": len(rows),
                "processed_files": len(exp_enr_shas),
                "fresh_skipped": 1,
                "skipped_files": 0,
                "conservation_mismatch_files": 0,
                "conservation_mismatches_sample": [],
                "artifacts": [art],
                "skipped_reasons": {},
            }
    frames: list[pd.DataFrame] = []
    processed: list[str] = []
    skipped: list[dict[str, Any]] = []
    conservation_mismatches: list[dict[str, Any]] = []
    source_shas: dict[str, str] = {}
    excluded_shas: dict[str, str] = {}
    excluded_reasons: dict[str, str] = {}
    enr_remaps: list[RemapDirective] = []

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix="enr_raw_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, row in enumerate(rows, start=1):
            if idx == 1 or idx % 50 == 0 or idx == len(rows):
                print(
                    f"[silver:enr] {idx}/{len(rows)} ok={len(processed)} skip={len(skipped)}",
                    flush=True,
                )
            ok, reason = _is_row_admissible(
                row, extra_quarantine, enforce_license_gate=enforce_license_gate
            )
            rk = str(row["r2_key"])
            if not ok:
                skipped.append({"r2_key": rk, "reason": reason})
                continue
            if int(row.get("stored_bytes") or 0) > max_bytes:
                skipped.append({"r2_key": rk, "reason": "exceeds_max_file_mib"})
                continue
            if _is_superseded_skip(rk):
                skipped.append({"r2_key": rk, "reason": "superseded_skip"})
                _record_excluded_input(excluded_shas, excluded_reasons, row, "superseded_skip")
                continue
            vhint = str(row.get("vendor_hint") or "")
            route = str(row.get("route") or "")
            if route == "json_enr" and vhint not in (
                "enhancedvoting_json",
                "az_cdn_json",
                "tally_enr_json",
            ):
                skipped.append({"r2_key": rk, "reason": "non_enr_json_metadata"})
                continue

            raw_path = tmp_root / f"obj_{len(processed)}.bin"
            try:
                _fetch_or_reuse_raw(
                    client,
                    rk,
                    raw_path,
                    expected_size=int(row.get("stored_bytes") or 0),
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                )
                raw = raw_path.read_bytes()
            except Exception as exc:
                reason = f"download_err:{str(exc)[:80]}"
                skipped.append({"r2_key": rk, "reason": reason})
                _record_excluded_input(excluded_shas, excluded_reasons, row, reason)
                continue
            finally:
                raw_path.unlink(missing_ok=True)

            sha = str(row.get("sha256") or "") or hashlib.sha256(raw).hexdigest()
            trust = str(row.get("source_trust") or "official_or_primary")
            st = _infer_state_abbr(rk)
            _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
            try:
                if vhint == "clarity_xml":
                    payload = _gunzip_if_needed(raw) if raw[:2] == b"\x1f\x8b" else raw
                    df = parse_clarity_detail_xml(
                        payload,
                        source_r2_key=rk,
                        source_sha256=sha,
                        state_abbr=st,
                        source_trust=trust,
                    )
                elif vhint == "clarity_summary_csv":
                    df = _parse_clarity_summary_csv(
                        raw,
                        source_r2_key=rk,
                        source_sha256=sha,
                        state_abbr=st,
                        source_trust=trust,
                    )
                elif vhint == "clarity_detail_zip":
                    rk_low = rk.lower()
                    if "detailxls" in rk_low or rk_low.endswith((".xls", ".xlsx")):
                        df = parse_clarity_detail_xls(
                            raw,
                            source_r2_key=rk,
                            source_sha256=sha,
                            state_abbr=st,
                            source_trust=trust,
                        )
                    else:
                        df = parse_clarity_detail_txt(
                            raw,
                            source_r2_key=rk,
                            source_sha256=sha,
                            state_abbr=st,
                            source_trust=trust,
                        )
                        if df.empty:
                            df = parse_clarity_detail_xls(
                                raw,
                                source_r2_key=rk,
                                source_sha256=sha,
                                state_abbr=st,
                                source_trust=trust,
                            )
                elif vhint == "enhancedvoting_json":
                    df = parse_enhancedvoting_json(
                        _gunzip_if_needed(raw),
                        source_r2_key=rk,
                        source_sha256=sha,
                        state_abbr=st,
                        source_trust=trust,
                    )
                elif vhint == "az_cdn_json":
                    df = parse_az_cdn_json(
                        _gunzip_if_needed(raw),
                        source_r2_key=rk,
                        source_sha256=sha,
                        source_trust=trust,
                    )
                elif vhint == "tally_enr_json":
                    df = parse_tally_enr_json(
                        _gunzip_if_needed(raw),
                        source_r2_key=rk,
                        source_sha256=sha,
                        state_abbr=st,
                        source_trust=trust,
                    )
                else:
                    reason = f"unsupported_enr_hint:{vhint}"
                    skipped.append({"r2_key": rk, "reason": reason})
                    _record_excluded_input(excluded_shas, excluded_reasons, row, reason)
                    continue
            except Exception as exc:
                reason = f"parse_err:{str(exc)[:100]}"
                skipped.append({"r2_key": rk, "reason": reason})
                _record_excluded_input(excluded_shas, excluded_reasons, row, reason)
                continue

            if df.empty:
                skipped.append({"r2_key": rk, "reason": "empty_parsed_enr"})
                _record_excluded_input(excluded_shas, excluded_reasons, row, "empty_parsed_enr")
                continue

            if remap_dir is not None:
                enr_remaps.append(remap_dir)
            mismatches = reconcile_vote_type_totals(df)
            if mismatches:
                conservation_mismatches.append(
                    {
                        "r2_key": rk,
                        "mismatch_count": len(mismatches),
                        "sample": mismatches[:3],
                    }
                )
            frames.append(df)
            processed.append(rk)
            source_shas[rk] = sha

    artifacts: list[dict[str, Any]] = []
    if frames:
        non_empty_frames = [f.dropna(axis=1, how="all") for f in frames if not f.empty]
        non_empty_frames = [f for f in non_empty_frames if len(f.columns) > 0]
        combined_raw = (
            pd.concat(non_empty_frames, ignore_index=True) if non_empty_frames else pd.DataFrame()
        )
        combined = finalize_enr_frame(combined_raw)
        out_dir = stage_dir / "silver" / "v1" / "enr"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_pq = out_dir / "election_results_canonical.parquet"
        silver_key = "silver/v1/enr/election_results_canonical.parquet"
        enr_excl_shas, enr_excl_reasons = _disjoint_excluded(
            excluded_shas, excluded_reasons, source_shas
        )
        enr_extra_meta: dict[str, Any] = {
            "source_file_count": len(processed),
            "conservation_mismatch_files": len(conservation_mismatches),
            "vendors": sorted(set(combined["vendor"].astype(str))),
        }
        enr_extra_meta.update(_collect_remap_extra_meta(enr_remaps))
        pq_path, rec_path = write_silver_parquet(
            combined,
            out_pq,
            expected_columns=ELECTION_RESULTS_COLUMNS,
            arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
            source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{k}" for k in processed],
            entity_grain="voter_aggregate",
            raw_sha256=source_shas,
            excluded_input_sha256=enr_excl_shas,
            excluded_input_reasons=enr_excl_reasons,
            visibility="public",
            parser_version=adapter_parser_version("enr"),
            adapter_id="enr",
            silver_r2_key=silver_key,
            conservation={"raw_rows": len(combined), "silver_rows": len(combined), "bad_rows": 0},
            extra_meta=enr_extra_meta,
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_path,
                rec_path,
                silver_key,
                upload=upload,
                keep_local=keep_local,
            )
        )

    return {
        "family": "enr",
        "candidates": len(rows),
        "processed_files": len(processed),
        "skipped_files": len(skipped),
        "conservation_mismatch_files": len(conservation_mismatches),
        "conservation_mismatches_sample": conservation_mismatches[:10],
        "artifacts": artifacts,
        "skipped_reasons": dict(Counter(s["reason"].split(":", 1)[0] for s in skipped)),
    }


def run_geojson_family(
    rows: list[dict[str, Any]],
    *,
    client: R2Client,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    extra_quarantine: dict[str, str],
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    only_stale: bool = False,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Normalize GeoJSON FeatureCollections partitioned cleanly by ``source_group``."""
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped: list[dict[str, Any]] = []
    admitted_geo_rows: list[tuple[dict[str, Any], RemapDirective | None, str]] = []
    orig_geo_counts: Counter[str] = Counter()
    for row in rows:
        rk = str(row["r2_key"])
        ok, reason = _is_row_admissible(
            row, extra_quarantine, enforce_license_gate=enforce_license_gate
        )
        if not ok:
            skipped.append({"r2_key": rk, "reason": reason})
            continue
        if int(row.get("stored_bytes") or 0) > max_bytes:
            skipped.append({"r2_key": rk, "reason": "exceeds_max_file_mib"})
            continue
        _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        base_slug = _slug(str(row.get("source_group") or "misc"))
        orig_geo_counts[base_slug] += 1
        admitted_geo_rows.append((row, remap_dir, base_slug))
    for row, remap_dir, base_slug in admitted_geo_rows:
        target_slug = _isolate_cross_state_remap_slug(
            base_slug,
            remap_dir,
            group_size=orig_geo_counts[base_slug],
            max_len=48,
        )
        by_group[target_slug].append(row)

    artifacts: list[dict[str, Any]] = []
    processed_total = 0
    invalid_coord_rows = 0
    total_features = 0

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix="geo_raw_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for g_idx, (group_slug, grp_rows) in enumerate(sorted(by_group.items()), start=1):
            if g_idx == 1 or g_idx % 10 == 0 or g_idx == len(by_group):
                print(
                    f"[silver:geojson] grp {g_idx}/{len(by_group)} ({group_slug}, "
                    f"files={len(grp_rows)}) ok={processed_total}",
                    flush=True,
                )
            out_dir = stage_dir / "silver" / "v1" / "geojson"
            out_pq = out_dir / f"{group_slug}.parquet"
            silver_key = f"silver/v1/geojson/{group_slug}.parquet"
            expected_shas = {str(r["r2_key"]): str(r.get("sha256") or "") for r in grp_rows}
            if only_stale and is_output_fresh(
                out_pq,
                expected_raw_shas=expected_shas,
                parser_version=adapter_parser_version("geojson"),
                visibility="public",
            ):
                artifacts.append(
                    _upload_silver_pair(
                        client,
                        out_pq,
                        out_pq.with_name(out_pq.name + ".sha256.json"),
                        silver_key,
                        upload=False,
                        keep_local=True,
                    )
                )
                processed_total += len(grp_rows)
                continue
            frames: list[pd.DataFrame] = []
            grp_keys: list[str] = []
            grp_shas: dict[str, str] = {}
            grp_excl_shas: dict[str, str] = {}
            grp_excl_reasons: dict[str, str] = {}
            grp_gaps: list[dict[str, Any]] = []
            grp_remaps: list[RemapDirective] = []
            grp_states: set[str] = set()
            grp_exceeded = False
            grp_dropped_empty_null_geoms = 0
            for row in grp_rows:
                rk = str(row["r2_key"])
                sha = str(row.get("sha256") or "")
                if _is_superseded_skip(rk):
                    skipped.append({"r2_key": rk, "reason": "superseded_skip"})
                    _record_excluded_input(grp_excl_shas, grp_excl_reasons, row, "superseded_skip")
                    continue
                is_gpkg_meta = _is_geopackage_row(row)
                is_kml_meta = _is_kml_row(row)
                raw_suffix = (
                    ".gpkg.gz"
                    if rk.lower().endswith(".gpkg.gz")
                    else (
                        ".gpkg"
                        if is_gpkg_meta
                        else (
                            ".kml.gz"
                            if rk.lower().endswith(".kml.gz")
                            else (".kml" if is_kml_meta else ".bin")
                        )
                    )
                )
                raw_path = tmp_root / f"geo{raw_suffix}"
                try:
                    _fetch_or_reuse_raw(
                        client,
                        rk,
                        raw_path,
                        expected_size=int(row.get("stored_bytes") or 0),
                        eavs_data_dir=eavs_data_dir,
                        corpora_root=corpora_root,
                    )
                    raw_disk_bytes = raw_path.read_bytes()
                    if not sha:
                        sha = hashlib.sha256(raw_disk_bytes).hexdigest()
                    if is_kml_meta or _is_kml_row(row, raw_disk_bytes[:2048]):
                        kml_path = raw_path
                        if not kml_path.name.lower().endswith((".kml", ".kml.gz")):
                            kml_path = tmp_root / (
                                "geo.kml.gz" if raw_disk_bytes[:2] == b"\x1f\x8b" else "geo.kml"
                            )
                            kml_path.write_bytes(raw_disk_bytes)
                        df = convert_gis_to_geojson_silver(
                            kml_path,
                            source_r2_key=rk,
                            source_sha256=sha,
                            source_group=str(row.get("source_group") or ""),
                            source_trust=str(row.get("source_trust") or "official_or_primary"),
                        )
                    elif is_gpkg_meta:
                        df = parse_geopackage_features(
                            raw_disk_bytes,
                            source_r2_key=rk,
                            source_sha256=sha,
                        )
                    else:
                        raw = _gunzip_if_needed(raw_disk_bytes)
                        if _is_geopackage_row(row, raw[:100]):
                            df = parse_geopackage_features(
                                raw,
                                source_r2_key=rk,
                                source_sha256=sha,
                            )
                        elif _is_kml_row(row, raw[:2048]):
                            kml_p = tmp_root / "geo_unpacked.kml"
                            kml_p.write_bytes(raw)
                            df = convert_gis_to_geojson_silver(
                                kml_p,
                                source_r2_key=rk,
                                source_sha256=sha,
                                source_group=str(row.get("source_group") or ""),
                                source_trust=str(row.get("source_trust") or "official_or_primary"),
                            )
                        else:
                            df = parse_geojson_features(
                                raw,
                                source_r2_key=rk,
                                source_sha256=sha,
                            )
                except Exception as exc:
                    reason = f"parse_err:{str(exc)[:80]}"
                    skipped.append({"r2_key": rk, "reason": reason})
                    _record_excluded_input(grp_excl_shas, grp_excl_reasons, row, reason)
                    continue
                finally:
                    raw_path.unlink(missing_ok=True)
                if df.empty:
                    skipped.append({"r2_key": rk, "reason": "empty_geojson"})
                    _record_excluded_input(grp_excl_shas, grp_excl_reasons, row, "empty_geojson")
                    continue
                dropped_ghosts = int(df.attrs.get("dropped_empty_null_geometry_features") or 0)
                sanitized_df, pii_err = sanitize_geojson_properties_for_public(
                    df,
                    r2_key=rk,
                    license_class=str(row.get("license_class") or ""),
                    source_group=str(row.get("source_group") or ""),
                    enforce_license_gate=enforce_license_gate,
                )
                if sanitized_df is None:
                    skipped.append({"r2_key": rk, "reason": pii_err})
                    _record_excluded_input(grp_excl_shas, grp_excl_reasons, row, pii_err)
                    continue
                df = sanitized_df

                _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
                eff_state = (
                    remap_dir.remap_state.strip().upper()
                    if (remap_dir is not None and remap_dir.remap_state)
                    else _infer_state_abbr(rk)
                )
                file_bb = validate_state_bbox(df, state_abbr=eff_state)
                if not file_bb["valid"]:
                    reason = f"bbox_invalid:{file_bb['reason']}"
                    skipped.append({"r2_key": rk, "reason": reason})
                    _record_excluded_input(grp_excl_shas, grp_excl_reasons, row, reason)
                    continue
                if eff_state:
                    grp_states.add(eff_state)
                if remap_dir is not None:
                    grp_remaps.append(remap_dir)
                gmeta = extract_df_gap_meta(df)
                if gmeta.get("exceeded_transfer_limit"):
                    grp_exceeded = True
                grp_gaps.extend(gmeta.get("source_gaps") or [])
                grp_dropped_empty_null_geoms += dropped_ghosts
                frames.append(df)
                grp_keys.append(rk)
                grp_shas[rk] = sha

            if not frames:
                continue
            combined = pd.concat(frames, ignore_index=True)
            raw_feature_count = len(combined)
            combined, dedup_removed = deduplicate_gis_features(combined)
            total_features += len(combined)
            invalid_coord_rows += int((~combined["coords_valid"]).sum())
            processed_total += len(grp_keys)

            group_state = next(iter(grp_states)) if len(grp_states) == 1 else ""
            bb_res = validate_state_bbox(combined, state_abbr=group_state)
            geo_extra_meta: dict[str, Any] = {
                "source_group": group_slug,
                "source_file_count": len(grp_keys),
                "invalid_coord_rows": int((~combined["coords_valid"]).sum()),
            }
            if group_state:
                geo_extra_meta["validated_state"] = group_state
            if dedup_removed > 0:
                geo_extra_meta["dedup_removed"] = int(dedup_removed)
            if grp_dropped_empty_null_geoms > 0:
                geo_extra_meta["dropped_empty_null_geometry_features"] = int(
                    grp_dropped_empty_null_geoms
                )
            if bb_res.get("out_of_us_rows", 0) > 0:
                geo_extra_meta["out_of_us_rows"] = int(bb_res["out_of_us_rows"])
                geo_extra_meta["sample_out_of_us"] = list(bb_res.get("sample_out_of_us") or [])
            if grp_exceeded:
                geo_extra_meta["exceeded_transfer_limit"] = True
            if grp_gaps:
                geo_extra_meta["source_gaps"] = grp_gaps
            geo_extra_meta.update(_collect_remap_extra_meta(grp_remaps))

            out_dir = stage_dir / "silver" / "v1" / "geojson"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_pq = out_dir / f"{group_slug}.parquet"
            silver_key = f"silver/v1/geojson/{group_slug}.parquet"
            geo_excl_shas, geo_excl_reasons = _disjoint_excluded(
                grp_excl_shas, grp_excl_reasons, grp_shas
            )
            pq_path, rec_path = write_silver_parquet(
                combined,
                out_pq,
                expected_columns=GEOJSON_FEATURES_COLUMNS,
                arrow_schema=GEOJSON_FEATURES_ARROW_SCHEMA,
                source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{k}" for k in grp_keys],
                entity_grain="public_facility",
                raw_sha256=grp_shas,
                excluded_input_sha256=geo_excl_shas,
                excluded_input_reasons=geo_excl_reasons,
                visibility="public",
                parser_version=adapter_parser_version("geojson"),
                adapter_id="geojson",
                silver_r2_key=silver_key,
                conservation={
                    "raw_rows": raw_feature_count + grp_dropped_empty_null_geoms,
                    "silver_rows": len(combined),
                    "bad_rows": 0,
                },
                extra_meta=geo_extra_meta,
            )
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_path,
                    rec_path,
                    silver_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )

    return {
        "family": "geojson",
        "candidates": len(rows),
        "processed_files": processed_total,
        "skipped_files": len(skipped),
        "total_features": total_features,
        "invalid_coord_rows": invalid_coord_rows,
        "artifacts": artifacts,
        "skipped_reasons": dict(Counter(s["reason"].split(":", 1)[0] for s in skipped)),
    }


def _read_delimited_bytes(
    raw: bytes,
    delimiter: str,
    header_row_index: int,
    *,
    encoding: str = "",
    r2_key: str = "",
    return_stats: bool = False,
) -> pd.DataFrame | tuple[pd.DataFrame, dict[str, Any]]:
    ov = resolve_override(r2_key)
    strict_delim = (
        ov.delimiter if ov is not None and ov.delimiter is not None else delimiter
    ) or None
    strict_has_hdr = ov.has_header if ov is not None else None
    strict_max_bad = int(ov.bad_rows_allowed) if ov is not None else 0
    strict_hdr_idx = (
        max(int(ov.header_rows[0]), 0)
        if (ov is not None and ov.header_rows)
        else (int(header_row_index) if header_row_index and int(header_row_index) > 0 else None)
    )

    if "ledb_candidatelevel" in (r2_key or "").lower():
        df, stats = read_csv_bytes_strict(
            raw,
            r2_key=r2_key,
            encoding=encoding,
            delimiter=strict_delim,
            has_header=strict_has_hdr,
            header_row_index=strict_hdr_idx,
            max_bad_rows=strict_max_bad,
        )
        return (df, stats) if return_stats else df

    try:
        return read_delimited_text_checked(
            raw,
            delimiter=delimiter,
            header_row_index=header_row_index,
            encoding=encoding,
            r2_key=r2_key,
            return_stats=return_stats,
        )
    except (ValueError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        err_s = str(exc)
        if any(
            tok in err_s
            for tok in (
                "non_tabular_prose_or_html",
                "multirow_or_cvr_header",
                "csv_rejects_exceeded",
            )
        ):
            raise
        df, stats = read_csv_bytes_strict(
            raw,
            r2_key=r2_key,
            encoding=encoding,
            delimiter=strict_delim,
            has_header=strict_has_hdr,
            header_row_index=strict_hdr_idx,
            max_bad_rows=strict_max_bad,
        )
        return (df, stats) if return_stats else df


def run_tabular_cluster_family(
    rows: list[dict[str, Any]],
    *,
    family: str,
    client: R2Client,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    extra_quarantine: dict[str, str],
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    only_stale: bool = False,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Normalize ``tabular``, ``excel``, or ``tar_bundle`` objects grouped by schema cluster."""
    assert family in ("tabular", "excel", "tar_bundle")
    clusters: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    skipped: list[dict[str, Any]] = []

    for row in rows:
        ok, reason = _is_row_admissible(
            row, extra_quarantine, enforce_license_gate=enforce_license_gate
        )
        rk = str(row["r2_key"])
        if not ok:
            skipped.append({"r2_key": rk, "reason": reason})
            continue
        if int(row.get("stored_bytes") or 0) > max_bytes:
            skipped.append({"r2_key": rk, "reason": "exceeds_max_file_mib"})
            continue
        grp = _slug(str(row.get("source_group") or "misc"), max_len=36)
        sig = str(row.get("header_sig") or "")
        if not sig:
            sig = hashlib.sha256(rk.encode("utf-8")).hexdigest()[:12]
        clusters[(grp, sig)].append(row)

    artifacts: list[dict[str, Any]] = []
    index_rows: list[dict[str, Any]] = []
    processed_total = 0
    subtotals_dropped_total = 0
    pii_quarantined_runtime: list[str] = []

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix=f"{family}_raw_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for c_idx, ((grp, sig), c_rows) in enumerate(sorted(clusters.items()), start=1):
            if c_idx == 1 or c_idx % 25 == 0 or c_idx == len(clusters):
                print(
                    f"[silver:{family}] cluster {c_idx}/{len(clusters)} ({grp}__{sig}) "
                    f"ok={processed_total} skip={len(skipped)}",
                    flush=True,
                )
            assert_disk_headroom(stage_dir, min_free_gib=MIN_INTAKE_FREE_DISK_GIB)
            out_dir = stage_dir / "silver" / "v1" / family
            fname = f"{grp}__{sig}.parquet"
            out_pq = out_dir / fname
            silver_key = f"silver/v1/{family}/{fname}"
            expected_shas = {str(r["r2_key"]): str(r.get("sha256") or "") for r in c_rows}
            cluster_adapter_id = (
                "fvap_evag_xml"
                if (
                    family == "tabular" and c_rows and all(_is_fvap_evag_xml_row(r) for r in c_rows)
                )
                else family
            )
            p_ver = adapter_parser_version(cluster_adapter_id)
            if only_stale and is_output_fresh(
                out_pq,
                expected_raw_shas=expected_shas,
                parser_version=p_ver,
                visibility="public",
            ):
                rec_path = out_pq.with_name(out_pq.name + ".sha256.json")
                rec_meta = verify_parquet_receipt(out_pq)
                extra_m = (
                    rec_meta.get("extra_meta")
                    if isinstance(rec_meta.get("extra_meta"), dict)
                    else {}
                )
                pf_cols = list(pq.ParquetFile(out_pq).schema_arrow.names)
                art = _upload_silver_pair(
                    client,
                    out_pq,
                    rec_path,
                    silver_key,
                    upload=False,
                    keep_local=True,
                )
                artifacts.append(art)
                rec_raw = rec_meta.get("raw_input_sha256")
                if rec_raw is None:
                    rec_raw = rec_meta.get("raw_sha256")
                c_keys_fresh = (
                    sorted(str(k) for k in rec_raw.keys())
                    if isinstance(rec_raw, Mapping) and rec_raw
                    else [str(r["r2_key"]) for r in c_rows]
                )
                c_subtotals_fresh = int(extra_m.get("subtotals_dropped") or 0)
                subtotals_dropped_total += c_subtotals_fresh
                processed_total += len(c_keys_fresh)
                index_rows.append(
                    {
                        "silver_r2_key": silver_key,
                        "family": family,
                        "source_group": grp,
                        "header_sig": str(extra_m.get("header_sig") or sig),
                        "source_file_count": int(
                            extra_m.get("source_file_count") or len(c_keys_fresh)
                        ),
                        "row_count": art["row_count"],
                        "col_count": art["col_count"],
                        "subtotals_dropped": c_subtotals_fresh,
                        "parquet_bytes": art["parquet_bytes"],
                        "parquet_sha256": art["parquet_sha256"],
                        "columns_json": json.dumps(pf_cols),
                        "source_r2_keys_json": json.dumps(c_keys_fresh),
                    }
                )
                continue

            frames: list[pd.DataFrame] = []
            c_keys: list[str] = []
            c_shas: dict[str, str] = {}
            c_excl_shas: dict[str, str] = {}
            c_excl_reasons: dict[str, str] = {}
            c_remaps: list[RemapDirective] = []
            c_subtotals = 0
            c_bad_rows = 0

            for row in c_rows:
                rk = str(row["r2_key"])
                sha = str(row.get("sha256") or "")
                if _is_superseded_skip(rk):
                    skipped.append({"r2_key": rk, "reason": "superseded_skip"})
                    _record_excluded_input(c_excl_shas, c_excl_reasons, row, "superseded_skip")
                    continue
                suffix = ".bin"
                for ext in (
                    ".tar.gz",
                    ".xml.gz",
                    ".xml",
                    ".xlsx",
                    ".xls",
                    ".csv.gz",
                    ".csv",
                    ".tsv",
                    ".txt",
                ):
                    if rk.lower().endswith(ext):
                        suffix = ext
                        break
                raw_path = tmp_root / f"item{suffix}"
                file_subtotals = 0
                tar_skipped: list[dict[str, Any]] = []
                try:
                    _fetch_or_reuse_raw(
                        client,
                        rk,
                        raw_path,
                        expected_size=int(row.get("stored_bytes") or 0),
                        eavs_data_dir=eavs_data_dir,
                        corpora_root=corpora_root,
                    )
                    if not sha:
                        sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
                    if family == "tabular":
                        raw_tab = raw_path.read_bytes()
                        if _is_fvap_evag_xml_row(row):
                            df = parse_fvap_evag_xml_bytes(
                                raw_tab,
                                source_r2_key=rk,
                                source_sha256=sha,
                                state_abbr=_infer_state_abbr(rk),
                                source_group=str(row.get("source_group") or "fvap_evag"),
                                source_trust=str(row.get("source_trust") or "official_or_primary"),
                            )
                            df = df.drop(
                                columns=[
                                    c
                                    for c in ("_source_r2_key", "_source_sha256")
                                    if c in df.columns
                                ]
                            )
                        elif _is_dotnet_dataset_xml_row(row, raw_tab[:4096]):
                            df = parse_dotnet_dataset_xml_bytes(
                                raw_tab,
                                source_r2_key=rk,
                                source_sha256=sha,
                                source_group=str(row.get("source_group") or ""),
                                source_trust=str(row.get("source_trust") or "official_or_primary"),
                            )
                            df = df.drop(
                                columns=[
                                    c
                                    for c in ("_source_r2_key", "_source_sha256")
                                    if c in df.columns
                                ]
                            )
                        elif _is_stata_dta_row(row, raw_tab[:64]):
                            if is_superseded_stata_dta(rk):
                                skipped.append({"r2_key": rk, "reason": "superseded_skip"})
                                _record_excluded_input(
                                    c_excl_shas, c_excl_reasons, row, "superseded_skip"
                                )
                                continue
                            df = read_stata_dta_safe(
                                raw_tab,
                                source_r2_key=rk,
                                source_sha256=sha,
                                source_group=str(row.get("source_group") or ""),
                                source_trust=str(
                                    row.get("source_trust") or "civic_or_academic_reference"
                                ),
                            )
                            df = df.drop(
                                columns=[
                                    c
                                    for c in ("_source_r2_key", "_source_sha256")
                                    if c in df.columns
                                ]
                            )
                        else:
                            df, read_stats = _read_delimited_bytes(
                                raw_tab,
                                delimiter=str(row.get("delimiter") or ""),
                                header_row_index=int(row.get("header_row_index") or 0),
                                encoding=str(row.get("encoding") or ""),
                                r2_key=rk,
                                return_stats=True,
                            )
                            c_bad_rows += int(read_stats.get("bad_rows") or 0)
                    elif family == "excel":
                        if is_crystal_reports_precinct_workbook(raw_path):
                            df = parse_crystal_reports_precinct_workbook(
                                raw_path,
                                source_r2_key=rk,
                                source_sha256=sha,
                            )
                        else:
                            sheets = read_excel_workbook_calamine(raw_path)
                            s_frames: list[pd.DataFrame] = []
                            for sname, sdf in sheets.items():
                                if sdf.empty:
                                    continue
                                sdf = _coerce_frame_to_arrow_strings(sdf)
                                sdf, sheet_dropped = drop_subtotal_rows(sdf)
                                file_subtotals += sheet_dropped
                                if sdf.empty:
                                    continue
                                sdf = pd.concat(
                                    [sdf, pd.DataFrame({"_source_sheet": [str(sname)] * len(sdf)})],
                                    axis=1,
                                )
                                s_frames.append(sdf)
                            df = (
                                pd.concat(s_frames, ignore_index=True, sort=False)
                                if s_frames
                                else pd.DataFrame()
                            )
                    else:
                        tar_stats: dict[str, int] = {}
                        df, tar_skipped = stream_tar_csv_bundle(
                            raw_path,
                            source_r2_key=rk,
                            stats_out=tar_stats,
                        )
                        file_subtotals += int(tar_stats.get("subtotals_dropped") or 0)
                except Exception as exc:
                    reason = f"parse_err:{str(exc)[:90]}"
                    skipped.append({"r2_key": rk, "reason": reason})
                    _record_excluded_input(c_excl_shas, c_excl_reasons, row, reason)
                    continue
                finally:
                    raw_path.unlink(missing_ok=True)

                if df.empty:
                    if file_subtotals > 0:
                        reason = "only_subtotal_rows"
                    elif any(s.get("reason") == "pii_member_blocked" for s in tar_skipped):
                        pii_quarantined_runtime.append(rk)
                        reason = "pii_col_gate"
                    elif any(
                        str(s.get("reason") or "").startswith("ballot_level_cvr_")
                        for s in tar_skipped
                    ):
                        reason = "cvr_ballot_level_blocked"
                    else:
                        reason = "empty_table"
                    skipped.append({"r2_key": rk, "reason": reason})
                    _record_excluded_input(c_excl_shas, c_excl_reasons, row, reason)
                    continue

                df = unwrap_dataframe_formula_literals(df)
                df = _coerce_frame_to_arrow_strings(df)
                if is_rla_audit_report(list(df.columns), source_name=rk):
                    df = strip_rla_ballot_serial_cols(df)
                col_set = set(df.columns)
                if (
                    (col_set & _FORBIDDEN_TABULAR_CVR_COLS)
                    or ("ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS))
                    or _has_shifted_cvr_header(df)
                ):
                    skipped.append({"r2_key": rk, "reason": "cvr_ballot_level_blocked"})
                    _record_excluded_input(
                        c_excl_shas, c_excl_reasons, row, "cvr_ballot_level_blocked"
                    )
                    continue
                pii_cls = classify_pii_columns(
                    list(df.columns),
                    r2_key=rk,
                    license_class=str(row.get("license_class") or ""),
                    source_group=str(row.get("source_group") or ""),
                    enforce_license_gate=enforce_license_gate,
                )
                if not pii_cls["admissible"]:
                    pii_quarantined_runtime.append(rk)
                    pii_hits = list(pii_cls.get("real_pii_cols") or [])
                    reason_tok = (
                        ",".join(pii_hits[:3])
                        if pii_hits
                        else str(pii_cls.get("reason") or "blocked")
                    )
                    reason = f"pii_col_gate:{reason_tok}"
                    skipped.append({"r2_key": rk, "reason": reason})
                    _record_excluded_input(c_excl_shas, c_excl_reasons, row, reason)
                    continue
                try:
                    df, _ = sanitize_dataframe_for_silver(
                        df,
                        pii_cls,
                        entity_grain="voter_aggregate",
                        context=rk,
                    )
                except ValueError as exc:
                    pii_quarantined_runtime.append(rk)
                    reason = f"pii_col_gate:{str(exc)[:80]}"
                    skipped.append({"r2_key": rk, "reason": reason})
                    _record_excluded_input(c_excl_shas, c_excl_reasons, row, reason)
                    continue
                if df.empty or len(df.columns) == 0:
                    skipped.append({"r2_key": rk, "reason": "empty_table"})
                    _record_excluded_input(c_excl_shas, c_excl_reasons, row, "empty_table")
                    continue

                if family not in ("tar_bundle", "excel"):
                    df, dropped_n = drop_subtotal_rows(df)
                    file_subtotals += dropped_n
                    if df.empty:
                        skipped.append({"r2_key": rk, "reason": "only_subtotal_rows"})
                        _record_excluded_input(
                            c_excl_shas, c_excl_reasons, row, "only_subtotal_rows"
                        )
                        continue
                c_subtotals += file_subtotals
                df = df.reset_index(drop=True)
                df = df.drop(
                    columns=[
                        c
                        for c in (
                            "_source_r2_key",
                            "_source_sha256",
                            "source_r2_key",
                            "source_sha256",
                        )
                        if c in df.columns
                    ]
                )
                df = pd.concat(
                    [
                        df,
                        pd.DataFrame(
                            {
                                "_source_r2_key": [rk] * len(df),
                                "_source_sha256": [sha] * len(df),
                            }
                        ),
                    ],
                    axis=1,
                )
                _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
                if remap_dir is not None:
                    c_remaps.append(remap_dir)
                frames.append(df)
                c_keys.append(rk)
                c_shas[rk] = sha

            if not frames:
                continue
            combined = pd.concat(frames, ignore_index=True, sort=False)
            pre_source_cols = {
                normalize_col_name(str(c))
                for c in combined.columns
                if str(c).startswith("_source_")
            }
            combined = _coerce_frame_to_arrow_strings(combined)
            excl_null_cols = tuple(
                sorted(
                    _PROVENANCE_COLS
                    | pre_source_cols
                    | {str(c) for c in combined.columns if str(c).startswith("_source_")}
                )
            )
            combined = normalize_empty_strings_to_null(combined, exclude_cols=excl_null_cols)
            try:
                assert_entity_grain_pii_clean(
                    combined,
                    entity_grain="voter_aggregate",
                    context=f"{family}/{grp}__{sig}",
                )
            except ValueError:
                pii_quarantined_runtime.extend(c_keys)
                for rk in c_keys:
                    skipped.append({"r2_key": rk, "reason": "pii_entity_grain_gate"})
                continue

            subtotals_dropped_total += c_subtotals
            processed_total += len(c_keys)
            eff_sig = (
                canonical_header_sig(
                    [
                        c
                        for c in combined.columns
                        if not c.startswith("_source_") and c not in _PROVENANCE_COLS
                    ]
                )
                or sig
            )
            tab_excl_shas, tab_excl_reasons = _disjoint_excluded(
                c_excl_shas, c_excl_reasons, c_shas
            )
            tab_extra_meta: dict[str, Any] = {
                "family": family,
                "source_group": grp,
                "header_sig": eff_sig,
                "source_file_count": len(c_keys),
                "subtotals_dropped": c_subtotals,
            }
            tab_extra_meta.update(_collect_remap_extra_meta(c_remaps))
            out_dir.mkdir(parents=True, exist_ok=True)
            pq_path, rec_path = write_parquet_with_receipt(
                combined,
                out_pq,
                source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{k}" for k in c_keys],
                entity_grain="voter_aggregate",
                tier="C",
                raw_sha256=c_shas,
                excluded_input_sha256=tab_excl_shas,
                excluded_input_reasons=tab_excl_reasons,
                visibility="public",
                parser_version=p_ver,
                adapter_id=cluster_adapter_id,
                silver_r2_key=silver_key,
                conservation={
                    "raw_rows": len(combined) + c_subtotals + c_bad_rows,
                    "silver_rows": len(combined),
                    "footer_rows": c_subtotals,
                    "bad_rows": c_bad_rows,
                },
                extra_meta=tab_extra_meta,
            )
            art = _upload_silver_pair(
                client,
                pq_path,
                rec_path,
                silver_key,
                upload=upload,
                keep_local=keep_local,
            )
            artifacts.append(art)
            index_rows.append(
                {
                    "silver_r2_key": silver_key,
                    "family": family,
                    "source_group": grp,
                    "header_sig": eff_sig,
                    "source_file_count": len(c_keys),
                    "row_count": art["row_count"],
                    "col_count": art["col_count"],
                    "subtotals_dropped": c_subtotals,
                    "parquet_bytes": art["parquet_bytes"],
                    "parquet_sha256": art["parquet_sha256"],
                    "columns_json": json.dumps(list(combined.columns)),
                    "source_r2_keys_json": json.dumps(sorted(c_keys)),
                }
            )

    if index_rows:
        idx_df = pd.DataFrame(index_rows, columns=list(TABULAR_INDEX_COLUMNS))
        idx_dir = stage_dir / "silver" / "v1" / family
        idx_dir.mkdir(parents=True, exist_ok=True)
        idx_pq = idx_dir / f"_{family}_cluster_index.parquet"
        idx_raw_shas = {
            str(r["silver_r2_key"]): str(r["parquet_sha256"])
            for r in index_rows
            if r.get("silver_r2_key") and r.get("parquet_sha256")
        }
        pq_path, rec_path = write_silver_parquet(
            idx_df,
            idx_pq,
            expected_columns=TABULAR_INDEX_COLUMNS,
            arrow_schema=TABULAR_INDEX_ARROW_SCHEMA,
            source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/manifests/schema_catalog.parquet"],
            entity_grain="voter_aggregate",
            raw_sha256=idx_raw_shas,
            visibility="public",
            parser_version=adapter_parser_version(f"{family}_index"),
            adapter_id=f"{family}_index",
            silver_r2_key=f"silver/v1/{family}/_{family}_cluster_index.parquet",
            conservation={"raw_rows": len(idx_df), "silver_rows": len(idx_df), "bad_rows": 0},
            extra_meta={"family": family, "cluster_count": len(index_rows)},
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_path,
                rec_path,
                f"silver/v1/{family}/_{family}_cluster_index.parquet",
                upload=upload,
                keep_local=keep_local,
            )
        )

    return {
        "family": family,
        "candidates": len(rows),
        "processed_files": processed_total,
        "skipped_files": len(skipped),
        "clusters_emitted": len(index_rows),
        "subtotals_dropped": subtotals_dropped_total,
        "pii_quarantined_runtime_count": len(pii_quarantined_runtime),
        "pii_quarantined_runtime_sample": pii_quarantined_runtime[:10],
        "artifacts": artifacts,
        "skipped_reasons": dict(Counter(s["reason"].split(":", 1)[0] for s in skipped)),
    }


_NON_CVR_SUMMARY_REROUTE_TABULAR_KEYS: frozenset[str] = frozenset(
    {
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/pre2024__essex__2020_Cast_Vote_Records_for_Essex_County_NJ.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__marquette__results__State_ENR.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/LaCross__20FALREC_EXPORT.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/LaCross__20NOVGEN_EXPORT.CSV.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/pre2024__mercer__2022__Mercer_County_NJ_2022_General_Election-_Adj_Activity_Log-_MIB_EV_Fed_Pro.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/pre2024__mercer__2022__Mercer_County_NJ_Election_Day_2022_General_Election-Adjudication_Activity_Log.csv.gz",
    }
)
_NON_CVR_SUMMARY_REROUTE_EXCEL_KEYS: frozenset[str] = frozenset(
    {
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__placer__PlacerCoCATabulators.xlsx",
    }
)


def _gunzip_prefix_safe(head_bytes: bytes, *, max_out: int = 4096) -> bytes:
    """Safely decompress a truncated gzip prefix without raising EOFError."""
    if head_bytes[:2] != b"\x1f\x8b":
        return head_bytes[:max_out]
    try:
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(head_bytes, max_out)
    except zlib.error:
        return b""


def _is_kml_row(row: Mapping[str, Any], head_bytes: bytes = b"") -> bool:
    rk = str(row.get("r2_key") or "").lower()
    fmt = str(row.get("detected_format") or "").lower()
    vhint = str(row.get("vendor_hint") or "").lower()
    if fmt == "kml" or vhint == "kml" or rk.endswith((".kml", ".kml.gz")):
        return True
    if head_bytes:
        head = _gunzip_prefix_safe(head_bytes, max_out=2048)
        return bool(re.search(rb"<(?:[A-Za-z0-9_.-]+:)?kml\b", head[:2048], re.IGNORECASE))
    return False


def _is_dotnet_dataset_xml_row(row: Mapping[str, Any], head_bytes: bytes = b"") -> bool:
    rk = str(row.get("r2_key") or "").lower()
    vhint = str(row.get("vendor_hint") or "").lower()
    if vhint == "dotnet_dataset_xml" or "ne_totalvote_results" in rk:
        return True
    if head_bytes:
        head = _gunzip_prefix_safe(head_bytes, max_out=2048)
        return b"<NewDataSet" in head[:2048]
    return False


def _is_stata_dta_row(row: Mapping[str, Any], head_bytes: bytes = b"") -> bool:
    rk = str(row.get("r2_key") or "").lower()
    fmt = str(row.get("detected_format") or "").lower()
    vhint = str(row.get("vendor_hint") or "").lower()
    if fmt == "stata_dta" or vhint == "stata_dta" or rk.endswith((".dta", ".dta.gz")):
        return True
    if head_bytes:
        head = _gunzip_prefix_safe(head_bytes, max_out=128)
        if head.lstrip()[:11] == b"<stata_dta>":
            return True
        if (
            len(head) >= 4
            and head[0] in (105, 108, 110, 111, 113, 114, 115)
            and head[1] in (1, 2)
            and head[2] == 1
            and head[3] == 0
        ):
            return True
    return False


def _is_sqlite_structured_row(row: Mapping[str, Any]) -> bool:
    rk = str(row.get("r2_key") or "").lower()
    if rk.endswith((".gpkg", ".gpkg.gz")):
        return False
    fmt = str(row.get("detected_format") or "").lower()
    vhint = str(row.get("vendor_hint") or "").lower()
    return (
        fmt == "sqlite"
        or vhint == "sqlite_structured"
        or rk.endswith((".sqlite", ".sqlite3", ".sqlite.gz", ".sqlite3.gz"))
    )


def _select_cvr_worker_count(grp_rows: Sequence[Mapping[str, Any]]) -> int:
    """Enforce sequential ``max_workers=1`` RAM guard whenever a group has a >= 50 MiB Excel CVR."""
    for row in grp_rows:
        rk = str(row.get("r2_key") or "").lower()
        fmt = str(row.get("detected_format") or "").lower()
        stored = int(row.get("stored_bytes") or 0)
        if stored >= LARGE_EXCEL_CVR_SEQUENTIAL_BYTES and (
            fmt in ("xlsx", "xls") or rk.endswith((".xlsx", ".xls"))
        ):
            return 1
    return min(4, max(1, len(grp_rows)))


_ARCHIVE_OWNED_COMPACT_OE_RE = re.compile(r"(?:^|/)oe_[a-z]{2}_\d{4}", re.IGNORECASE)
_ARCHIVE_OWNED_OE_MEGA_RE = re.compile(
    r"(?:^|/)(?:oe_sources_|openelections[-_]sources[-_])", re.IGNORECASE
)
_KY_RECAP_TAR_KEY = "raw/fetched-tier-bc/tier2_ky/ky_recap_pdfs_2022G_h2b.tar.gz"


def _is_archive_runner_owned_tar(rk: str) -> bool:
    """Return True for tar bundles owned exclusively by ``normalize_r2_archives``."""
    low = (rk or "").replace("\\", "/").lower()
    if not low.endswith((".tar", ".tar.gz", ".tgz")):
        return False
    if rk == _KY_RECAP_TAR_KEY:
        return True
    base = low.rsplit("/", 1)[-1]
    if (
        "tier29a_sc_el155_all" in low
        or ("tier26b_cloud_cvr_12st" in low and "el155" in low)
        or "_el155" in low
    ):
        return True
    if "tier11_highroi_clarity" in low or base.startswith("clarity_") or "_clarity_" in low:
        return True
    if _ARCHIVE_OWNED_OE_MEGA_RE.search(low) is not None:
        return True
    return _ARCHIVE_OWNED_COMPACT_OE_RE.search(low) is not None or "openelections" in low


def _effective_silver_route(row: dict[str, Any]) -> str:
    """Reroute S1 remaps, ClearBallot sidecars, non-CVR summaries, W2A formats, and CVR JSONs."""
    route = str(row.get("route") or "")
    rk = str(row.get("r2_key") or "")
    rk_low = rk.lower()
    rk_base = rk_low.rsplit("/", 1)[-1]
    if _is_archive_runner_owned_tar(rk):
        return "skip_archive_runner_owned"
    q_reason_low = str(row.get("quarantine_reason") or "").lower()
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
    if (
        q_entry is None
        and remap_dir is not None
        and remap_dir.remap_route
        and route != "pdf_needs_ocr"
        and not route.startswith("skip_")
        and "pii" not in route.lower()
        and "empty_or_corrupt" not in route.lower()
        and "empty_or_corrupt" not in q_reason_low
        and not should_suppress_remap_route(row)
    ):
        return remap_dir.remap_route
    if (
        is_clearballot_sidecar_member(rk)
        and route != "pdf_needs_ocr"
        and not route.startswith(("skip_", "quarantine_"))
    ):
        return "tabular"
    if route == "cvr_canonical":
        if rk in _NON_CVR_SUMMARY_REROUTE_TABULAR_KEYS:
            return "tabular"
        if rk in _NON_CVR_SUMMARY_REROUTE_EXCEL_KEYS:
            return "excel"
    if not route.startswith(("skip_", "quarantine_")) and route != "pdf_needs_ocr":
        if rk_low.endswith((".rds", ".rda", ".rdata", ".rds.gz", ".rda.gz", ".rdata.gz")):
            return "unmapped"
        if _is_kml_row(row):
            return "geojson"
        if _is_sqlite_structured_row(row):
            return "sqlite"
        if _is_dotnet_dataset_xml_row(row):
            return "tabular"
        if _is_stata_dta_row(row) and not is_superseded_stata_dta(rk):
            return "tabular"
        if (
            route == "excel"
            and rk_low.endswith((".xlsx", ".xls"))
            and any(
                tok in rk_low
                for tok in (
                    "_cvr_redacted",
                    "cast_vote_record",
                    "cast-vote-record",
                    "castvoterecord",
                )
            )
            and not any(
                skip_tok in rk_base
                for skip_tok in (
                    "manifest",
                    "guide",
                    "readme",
                    "codebook",
                    "summary",
                    "sovc",
                    "statement_of_votes",
                )
            )
        ):
            return "cvr_canonical"
    if (
        rk.startswith("raw/fetched-tier-bc/votedatabase_cvr_mirror/")
        and "cvrexport" in rk.rsplit("/", 1)[-1].lower()
        and rk.lower().endswith((".json", ".json.gz"))
    ):
        return "cvr_canonical"
    return route


_DOMINION_SIBLING_MANIFEST_FILENAMES: frozenset[str] = frozenset(
    {
        "contestmanifest.json",
        "candidatemanifest.json",
        "precinctportionmanifest.json",
        "precinctmanifest.json",
        "countinggroupmanifest.json",
        "ballottypemanifest.json",
        "electioneventmanifest.json",
    }
)
_US_STATE_TERR_ABBRS_LOWER: frozenset[str] = frozenset(s.lower() for s in _STATE_ABBR_SET)
_CLEARBALLOT_PRECINCTS_SIDECAR_RE = re.compile(
    r"(?:^|\.|__|_)precincts(?:_\d+_?)?\.csv(?:\.(?:gz|bz2))?$",
    re.IGNORECASE,
)
_CLEARBALLOT_PREFIX_SKIP_RE = re.compile(
    r"^(?:pre\d{4}|\d{4}[a-z]?|cvr|export|general|primary|special|runoff|municipal|"
    r"official|unofficial|election|precincts?|ballots?|results?|canvass|"
    r"jan|january|feb|february|apr|april|sep|sept|september|oct|october|nov|november|dec|december)$"
)
_CLEARBALLOT_YEAR_TOKEN_RE = re.compile(r"^(19\d{2}|20\d{2})([gp])?$")
_CLEARBALLOT_ETYPE_ALIASES: dict[str, str] = {
    "general": "general",
    "gen": "general",
    "g": "general",
    "primary": "primary",
    "prim": "primary",
    "p": "primary",
    "special": "special",
    "runoff": "runoff",
    "municipal": "municipal",
}


def _is_clearballot_precincts_sidecar(r2_key: str) -> bool:
    base = (r2_key or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return bool(base and _CLEARBALLOT_PRECINCTS_SIDECAR_RE.search(base))


def _strip_clearballot_file_ext(name: str) -> str:
    stem = _CLEARBALLOT_PRECINCTS_SIDECAR_RE.sub("", name).strip("._-")
    if not stem:
        return ""
    for ext in (
        ".csv.gz",
        ".csv.bz2",
        ".tsv.gz",
        ".json.gz",
        ".tar.gz",
        ".csv",
        ".tsv",
        ".zip",
        ".xlsx",
        ".xls",
        ".gz",
    ):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    return stem.strip("._-")


def _is_clearballot_leading_state_tok(
    raw_tok: str,
    *,
    parent_dir_state: str,
    is_sole_tok: bool,
) -> bool:
    low = raw_tok.lower()
    if low not in _US_STATE_TERR_ABBRS_LOWER:
        return False
    if is_sole_tok:
        return True
    if low in ("la", "de") and raw_tok != raw_tok.upper() and parent_dir_state != low:
        return False
    return True


def _clearballot_county_prefix(r2_key: str) -> str:
    """Extract normalized county prefix token from a ClearBallot CVR or precinct sidecar key."""
    norm_path = (r2_key or "").replace("\\", "/")
    path_parts = [p for p in norm_path.split("/") if p]
    if not path_parts:
        return ""
    raw_base = path_parts[-1].strip()
    parent_dir_state = path_parts[-2].strip().lower() if len(path_parts) >= 2 else ""
    if not raw_base:
        return ""
    raw_stem = _strip_clearballot_file_ext(raw_base)
    if not raw_stem:
        return ""

    raw_parts = [p.strip("._-") for p in raw_stem.split("__") if p.strip("._-")]
    if not raw_parts:
        return ""

    if len(raw_parts) >= 2:
        for raw_part in raw_parts:
            raw_toks = [t for t in re.split(r"[._\-\s]+", raw_part) if t]
            if not raw_toks:
                continue
            idx = 0
            while idx < len(raw_toks):
                low = raw_toks[idx].lower()
                if _CLEARBALLOT_PREFIX_SKIP_RE.match(low) or _is_clearballot_leading_state_tok(
                    raw_toks[idx],
                    parent_dir_state=parent_dir_state,
                    is_sole_tok=(len(raw_toks) - idx == 1),
                ):
                    idx += 1
                    continue
                break
            if idx >= len(raw_toks):
                continue
            kept: list[str] = []
            for tok in raw_toks[idx:]:
                low = tok.lower()
                if _CLEARBALLOT_PREFIX_SKIP_RE.match(low):
                    break
                kept.append(low)
            if kept:
                return "_".join(kept)
        return ""

    raw_toks = [t for t in re.split(r"[._\-\s]+", raw_parts[0]) if t]
    idx = 0
    while idx < len(raw_toks):
        low = raw_toks[idx].lower()
        if _CLEARBALLOT_PREFIX_SKIP_RE.match(low) or _is_clearballot_leading_state_tok(
            raw_toks[idx],
            parent_dir_state=parent_dir_state,
            is_sole_tok=(len(raw_toks) - idx == 1),
        ):
            idx += 1
            continue
        break
    kept = []
    for tok in raw_toks[idx:]:
        low = tok.lower()
        if _CLEARBALLOT_PREFIX_SKIP_RE.match(low):
            break
        kept.append(low)
    return "_".join(kept)


def _clearballot_election_tokens(r2_key: str) -> tuple[str, str]:
    """Extract normalized ``(year, election_type)`` tokens from a ClearBallot filename."""
    base = (r2_key or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    if not base:
        return "", ""
    stem = _strip_clearballot_file_ext(base)
    toks = [t for t in re.split(r"[._\-\s]+", stem) if t]
    year = ""
    etype = ""
    for tok in toks:
        if tok.startswith("pre") and tok[3:].isdigit():
            continue
        m_yr = _CLEARBALLOT_YEAR_TOKEN_RE.match(tok)
        if m_yr:
            if not year:
                year = m_yr.group(1)
            if m_yr.group(2) and not etype:
                etype = _CLEARBALLOT_ETYPE_ALIASES.get(m_yr.group(2), "")
            continue
        if not etype and tok in ("general", "primary", "special", "runoff", "municipal"):
            etype = tok
    return year, etype


def _select_matching_clearballot_sidecar_rows(
    cvr_rk: str,
    dir_rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Select non-empty county-prefix and election-compatible ClearBallot precinct sidecars."""
    cvr_prefix = _clearballot_county_prefix(cvr_rk)
    if not cvr_prefix:
        return []
    prefix_matched = [
        dict(mrow)
        for mrow in dir_rows
        if _clearballot_county_prefix(str(mrow.get("r2_key") or "")) == cvr_prefix
    ]
    if not prefix_matched:
        return []

    cvr_year, cvr_etype = _clearballot_election_tokens(cvr_rk)
    compatible: list[tuple[int, str, str, dict[str, Any]]] = []
    for mrow in prefix_matched:
        mrk = str(mrow.get("r2_key") or "")
        s_year, s_etype = _clearballot_election_tokens(mrk)
        if cvr_year and s_year and cvr_year != s_year:
            continue
        if cvr_etype and s_etype and cvr_etype != s_etype:
            continue
        score = 0
        if cvr_year and s_year == cvr_year:
            score += 2
        if cvr_etype and s_etype == cvr_etype:
            score += 1
        compatible.append((score, s_year, s_etype, mrow))

    if not compatible:
        return []
    best_score = max(item[0] for item in compatible)
    best = [item for item in compatible if item[0] == best_score]

    distinct_years = {item[1] for item in best if item[1]}
    distinct_etypes = {item[2] for item in best if item[2]}
    if len(distinct_years) > 1 or len(distinct_etypes) > 1:
        return []

    return sorted((item[3] for item in best), key=lambda r: str(r.get("r2_key") or ""))


def _expected_clearballot_sidecar_shas_for_stale_check(
    out_pq: Path,
    grp_rows: Sequence[Mapping[str, Any]],
    precinct_sidecars_by_dir: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, str]:
    """Compute expected ClearBallot sidecar SHA-256s for ``--only-stale`` freshness checks."""
    if not out_pq.is_file():
        return {}
    try:
        rec = verify_parquet_receipt(out_pq)
    except Exception:
        return {}
    em = rec.get("extra_meta") if isinstance(rec.get("extra_meta"), Mapping) else {}
    vfmts = em.get("vendor_formats")
    prior_sidecar_keys = em.get("clearballot_precinct_sidecar_keys")
    has_clearballot = (
        isinstance(vfmts, Sequence)
        and not isinstance(vfmts, (str, bytes))
        and any("clearballot" in str(v).lower() for v in vfmts)
    ) or bool(prior_sidecar_keys)
    if not has_clearballot:
        return {}

    sidecar_sha_by_key: dict[str, str] = {}
    for d_rows in precinct_sidecars_by_dir.values():
        for srow in d_rows:
            srk = str(srow.get("r2_key") or "")
            if srk:
                sidecar_sha_by_key[srk] = str(srow.get("sha256") or "")

    expected_sc: dict[str, str] = {}
    if isinstance(prior_sidecar_keys, Sequence) and not isinstance(
        prior_sidecar_keys, (str, bytes)
    ):
        for sk in prior_sidecar_keys:
            sk_s = str(sk)
            if sk_s in sidecar_sha_by_key:
                expected_sc[sk_s] = sidecar_sha_by_key[sk_s]
    for row in grp_rows:
        rk = str(row.get("r2_key") or "")
        if "/" not in rk:
            continue
        dir_rows = precinct_sidecars_by_dir.get(rk.rsplit("/", 1)[0])
        if not dir_rows:
            continue
        for mrow in _select_matching_clearballot_sidecar_rows(rk, dir_rows):
            mrk = str(mrow.get("r2_key") or "")
            if mrk:
                expected_sc[mrk] = str(mrow.get("sha256") or "")
    return expected_sc


def _dominion_manifest_suffix_name(r2_key: str) -> str:
    return extract_dominion_manifest_name(r2_key) or ""


def run_cvr_family(
    rows: list[dict[str, Any]],
    *,
    client: R2Client,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    extra_quarantine: dict[str, str],
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    only_stale: bool = False,
    catalog_rows: Sequence[Mapping[str, Any]] | None = None,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Stream-aggregate CVRs to precinct/ballot_type/contest/selection counts (zero ballot rows)."""
    manifest_rows_by_dir: dict[str, list[dict[str, Any]]] = defaultdict(list)
    precinct_sidecars_by_dir: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for crow in catalog_rows if catalog_rows is not None else rows:
        crk = str(crow.get("r2_key") or "")
        if not crk or "/" not in crk:
            continue
        parent_d = crk.rsplit("/", 1)[0]
        if is_dominion_manifest_or_config_key(crk):
            if _dominion_manifest_suffix_name(crk) in _DOMINION_SIBLING_MANIFEST_FILENAMES:
                manifest_rows_by_dir[parent_d].append(dict(crow))
        elif _is_clearballot_precincts_sidecar(crk):
            precinct_sidecars_by_dir[parent_d].append(dict(crow))
    sib_manifest_cache: dict[
        str,
        tuple[
            tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]],
            tuple[str, str],
        ],
    ] = {}
    sib_manifest_lock = threading.Lock()
    sib_precinct_cache: dict[str, tuple[dict[str, tuple[str, str]], dict[str, str]]] = {}
    sib_precinct_lock = threading.Lock()

    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped: list[dict[str, Any]] = []

    admitted_cvr_rows: list[tuple[dict[str, Any], RemapDirective | None, str]] = []
    orig_cvr_counts: Counter[str] = Counter()
    for row in rows:
        rk = str(row["r2_key"])
        ok, reason = _is_row_admissible(
            row, extra_quarantine, enforce_license_gate=enforce_license_gate
        )
        if not ok:
            skipped.append({"r2_key": rk, "reason": reason})
            continue
        _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        eff_q_reason, eff_extra_q = _effective_cvr_quarantine_args(
            rk, row, extra_quarantine, remap_dir
        )
        try:
            assert_cvr_source_allowed(
                rk,
                license_class=str(row.get("license_class") or "open_academic_civic"),
                quarantine_reason=eff_q_reason,
                extra_quarantine_keys=eff_extra_q,
                enforce_license_gate=enforce_license_gate,
                source_group=str(row.get("source_group") or ""),
            )
        except ValueError as exc:
            skipped.append({"r2_key": rk, "reason": f"cvr_gate:{str(exc)[:80]}"})
            continue
        if int(row.get("stored_bytes") or 0) > max_bytes:
            skipped.append({"r2_key": rk, "reason": "exceeds_max_file_mib"})
            continue
        base_slug = _slug(str(row.get("source_group") or "cvr"), max_len=40)
        orig_cvr_counts[base_slug] += 1
        admitted_cvr_rows.append((row, remap_dir, base_slug))
    for row, remap_dir, base_slug in admitted_cvr_rows:
        target_slug = _isolate_cross_state_remap_slug(
            base_slug,
            remap_dir,
            group_size=orig_cvr_counts[base_slug],
            max_len=40,
        )
        by_group[target_slug].append(row)

    artifacts: list[dict[str, Any]] = []
    processed_total = 0
    total_votes_summed = 0

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix="cvr_raw_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for g_idx, (grp_slug, grp_rows) in enumerate(sorted(by_group.items()), start=1):
            print(
                f"[silver:cvr] grp {g_idx}/{len(by_group)} ({grp_slug}, files={len(grp_rows)}) "
                f"ok={processed_total}",
                flush=True,
            )
            out_dir = stage_dir / "silver" / "v1" / "cvr_canonical"
            out_pq = out_dir / f"{grp_slug}.parquet"
            silver_key = f"silver/v1/cvr_canonical/{grp_slug}.parquet"
            expected_shas = {str(r["r2_key"]): str(r.get("sha256") or "") for r in grp_rows}
            if only_stale:
                expected_shas.update(
                    _expected_clearballot_sidecar_shas_for_stale_check(
                        out_pq, grp_rows, precinct_sidecars_by_dir
                    )
                )
            if only_stale and is_output_fresh(
                out_pq,
                expected_raw_shas=expected_shas,
                parser_version=adapter_parser_version("cvr_canonical"),
                visibility="public",
            ):
                rec_path = out_pq.with_name(out_pq.name + ".sha256.json")
                if rec_path.is_file():
                    try:
                        rec_doc = json.loads(rec_path.read_text(encoding="utf-8"))
                        excl_reasons = rec_doc.get("excluded_input_reasons")
                        if isinstance(excl_reasons, Mapping):
                            for e_rk, e_reason in sorted(excl_reasons.items()):
                                e_rk_s = str(e_rk or "").strip()
                                e_rsn_s = _sanitize_public_skip_reason(str(e_reason or ""))
                                if e_rk_s and e_rsn_s:
                                    skipped.append({"r2_key": e_rk_s, "reason": e_rsn_s})
                    except Exception:
                        pass
                artifacts.append(
                    _upload_silver_pair(
                        client,
                        out_pq,
                        rec_path,
                        silver_key,
                        upload=False,
                        keep_local=True,
                    )
                )
                processed_total += len(grp_rows)
                continue
            assert_disk_headroom(stage_dir, min_free_gib=MIN_INTAKE_FREE_DISK_GIB)
            frames: list[pd.DataFrame] = []
            grp_keys: list[str] = []
            grp_shas: dict[str, str] = {}
            grp_excl_shas: dict[str, str] = {}
            grp_excl_reasons: dict[str, str] = {}
            grp_remaps: list[RemapDirective] = []
            grp_cb_sidecar_shas: dict[str, str] = {}

            def _load_sibling_r2_dominion_manifests(
                cvr_rk: str,
            ) -> tuple[
                tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]],
                tuple[str, str],
            ]:
                if "/" not in cvr_rk:
                    return ({}, {}, {}, {}), ("", "")
                parent_dir, fname = cvr_rk.rsplit("/", 1)
                dir_rows = manifest_rows_by_dir.get(parent_dir)
                if not dir_rows:
                    return ({}, {}, {}, {}), ("", "")
                cvr_fname = fname.lower()
                cvr_has_dunder = "__" in cvr_fname
                cvr_stem = cvr_fname.rsplit("__", 1)[0] if cvr_has_dunder else ""
                matched_by_dm: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for mrow in dir_rows:
                    mrk = str(mrow["r2_key"])
                    m_fname = mrk.rsplit("/", 1)[-1].lower()
                    parsed = extract_dominion_manifest_prefix(mrk)
                    if parsed is None:
                        continue
                    mrk_prefix, dm_name = parsed
                    if "__" in m_fname:
                        mrk_stem = m_fname.rsplit("__", 1)[0]
                        if not cvr_has_dunder or cvr_stem != mrk_stem:
                            continue
                    elif mrk_prefix:
                        if not cvr_fname.startswith(f"{mrk_prefix}_"):
                            continue
                    else:
                        if cvr_has_dunder:
                            continue
                    matched_by_dm[dm_name].append(mrow)
                if not matched_by_dm:
                    return ({}, {}, {}, {}), ("", "")
                selected_rows: list[tuple[str, dict[str, Any]]] = []
                for dm_name, candidates in sorted(matched_by_dm.items()):
                    if len(candidates) > 1:
                        _LOG.warning(
                            "Ambiguous sibling Dominion manifest %s for %s in %s; dropping %d "
                            "conflicting matches",
                            dm_name,
                            cvr_rk,
                            parent_dir,
                            len(candidates),
                        )
                        continue
                    mrow = candidates[0]
                    selected_rows.append((str(mrow["r2_key"]), mrow))
                if not selected_rows:
                    return ({}, {}, {}, {}), ("", "")
                cache_key = f"{parent_dir}|{','.join(sorted(mrk for mrk, _ in selected_rows))}"
                with sib_manifest_lock:
                    cached = sib_manifest_cache.get(cache_key)
                    if cached is not None:
                        return cached
                    named_bytes: dict[str, bytes] = {}
                    with tempfile.TemporaryDirectory(dir=tmp_root, prefix="dom_manifest_") as mdir:
                        mdir_p = Path(mdir)
                        for m_idx, (mrk, mrow) in enumerate(selected_rows):
                            m_dest = mdir_p / f"m_{m_idx}.json.gz"
                            try:
                                _fetch_or_reuse_raw(
                                    client,
                                    mrk,
                                    m_dest,
                                    expected_size=int(mrow.get("stored_bytes") or 0),
                                    eavs_data_dir=eavs_data_dir,
                                    corpora_root=corpora_root,
                                )
                                named_bytes[mrk] = m_dest.read_bytes()
                            except Exception:
                                continue
                    loaded = (
                        load_dominion_manifest_bundle_from_mapping(named_bytes)
                        if named_bytes
                        else (({}, {}, {}, {}), ("", ""))
                    )
                    sib_manifest_cache[cache_key] = loaded
                    return loaded

            def _load_sibling_clearballot_precincts(
                cvr_rk: str,
            ) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
                if "/" not in cvr_rk:
                    return {}, {}
                parent_dir = cvr_rk.rsplit("/", 1)[0]
                dir_rows = precinct_sidecars_by_dir.get(parent_dir)
                if not dir_rows:
                    return {}, {}
                matched_rows = _select_matching_clearballot_sidecar_rows(cvr_rk, dir_rows)
                if not matched_rows:
                    return {}, {}
                cache_key = (
                    f"{parent_dir}|{','.join(sorted(str(r['r2_key']) for r in matched_rows))}"
                )
                with sib_precinct_lock:
                    cached = sib_precinct_cache.get(cache_key)
                    if cached is not None:
                        return cached
                    merged_lookup: dict[str, tuple[str, str]] = {}
                    conflicted_keys: set[str] = set()
                    parsed_sidecars: list[tuple[str, str, dict[str, tuple[str, str]]]] = []
                    with tempfile.TemporaryDirectory(dir=tmp_root, prefix="cb_precincts_") as pdir:
                        pdir_p = Path(pdir)
                        for p_idx, mrow in enumerate(matched_rows):
                            mrk = str(mrow["r2_key"])
                            msha = str(mrow.get("sha256") or "")
                            p_dest = pdir_p / f"p_{p_idx}.csv.gz"
                            try:
                                _fetch_or_reuse_raw(
                                    client,
                                    mrk,
                                    p_dest,
                                    expected_size=int(mrow.get("stored_bytes") or 0),
                                    eavs_data_dir=eavs_data_dir,
                                    corpora_root=corpora_root,
                                )
                                raw_sc = p_dest.read_bytes()
                                if not msha:
                                    msha = hashlib.sha256(raw_sc).hexdigest()
                                parsed = load_clearballot_precincts_csv(raw_sc)
                                if parsed:
                                    parsed_sidecars.append((mrk, msha, parsed))
                            except Exception:
                                continue
                    for _, _, parsed in parsed_sidecars:
                        for k, val in parsed.items():
                            if k in conflicted_keys:
                                continue
                            existing = merged_lookup.get(k)
                            if existing is None:
                                merged_lookup[k] = val
                            elif existing != val:
                                merged_lookup.pop(k, None)
                                conflicted_keys.add(k)
                    used_sidecars = {
                        mrk: msha
                        for mrk, msha, parsed in parsed_sidecars
                        if any(k in merged_lookup for k in parsed)
                    }
                    result = (merged_lookup, used_sidecars)
                    sib_precinct_cache[cache_key] = result
                    return result

            def _process_one_cvr(
                item: tuple[int, dict[str, Any]],
            ) -> tuple[str, str, pd.DataFrame | None, str, RemapDirective | None, dict[str, str]]:
                f_idx, row = item
                rk = str(row["r2_key"])
                sha = str(row.get("sha256") or "")
                if _is_superseded_skip(rk):
                    return rk, sha, None, "superseded_skip", None, {}
                if is_dominion_manifest_or_config_key(rk):
                    return rk, sha, None, "dominion_manifest_sidecar", None, {}
                if is_clearballot_sidecar_member(rk):
                    return rk, sha, None, "clearballot_sidecar_lookup", None, {}
                _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
                eff_q_reason, eff_extra_q = _effective_cvr_quarantine_args(
                    rk, row, extra_quarantine, remap_dir
                )
                remap_jur, remap_cycle = _remapped_jurisdiction_and_cycle(remap_dir)
                trust = str(row.get("source_trust") or "unverified_third_party_mirror")
                vhint = str(row.get("vendor_hint") or "")
                fmt = str(row.get("detected_format") or "")
                raw_path = tmp_root / f"cvr_{g_idx}_{f_idx}.bin"
                try:
                    _fetch_or_reuse_raw(
                        client,
                        rk,
                        raw_path,
                        expected_size=int(row.get("stored_bytes") or 0),
                        eavs_data_dir=eavs_data_dir,
                        corpora_root=corpora_root,
                    )
                    raw_bytes = raw_path.read_bytes()
                    if not sha:
                        sha = hashlib.sha256(raw_bytes).hexdigest()
                    if not raw_bytes:
                        return rk, sha, None, "empty_cvr", None, {}
                    head4 = raw_bytes[:4]
                    head8 = raw_bytes[:8]
                    rk_low = rk.lower()
                    if vhint == "macomb_ballot_verifier_jsonl":
                        text = decode_text_bytes(raw_bytes)
                        df = aggregate_macomb_jsonl_cvr(
                            text.splitlines(),
                            source_r2_key=rk,
                            source_sha256=sha,
                            source_trust="official_or_primary",
                        )
                    elif (
                        (
                            fmt in ("xlsx", "xls", "xlsm")
                            or rk_low.endswith((".xlsx", ".xls", ".xlsm"))
                        )
                        and is_excel_payload_bytes(head8, detected_format=fmt, r2_key=rk)
                    ) or head8 == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
                        df = aggregate_ess_xlsx_cvr(
                            raw_path,
                            source_r2_key=rk,
                            source_sha256=sha,
                            source_trust=trust,
                        )
                    elif (
                        fmt == "zip" or head4 in (b"PK\x03\x04", b"PK00") or rk_low.endswith(".zip")
                    ):
                        # Re-sniff downloaded ZIP contents rather than trusting stale vendor_hint.
                        vfmt = sniff_cvr_zip_vendor_format(raw_bytes)
                        df = aggregate_cvr_zip_bytes(
                            raw_bytes,
                            source_r2_key=rk,
                            vendor_format=vfmt,
                            source_sha256=sha,
                            source_trust=trust,
                            jurisdiction_name=remap_jur,
                            election_label=remap_cycle,
                            license_class=str(row.get("license_class") or "open_academic_civic"),
                            quarantine_reason=eff_q_reason,
                            extra_quarantine_keys=eff_extra_q,
                            enforce_license_gate=enforce_license_gate,
                        )
                    elif fmt == "parquet" or head4 == b"PAR1" or rk_low.endswith(".parquet"):
                        pq_df = pd.read_parquet(raw_path)
                        if all(c in pq_df.columns for c in CVR_CANONICAL_COLUMNS):
                            df = pq_df.loc[:, list(CVR_CANONICAL_COLUMNS)].copy()
                        else:
                            csv_buf = pq_df.astype(str).to_csv(index=False)
                            pq_lines = csv_buf.splitlines(keepends=True)
                            if is_non_cvr_summary_or_log_csv(pq_lines):
                                return rk, sha, None, "non_cvr_summary_or_log", None, {}
                            vfmt, pq_delim = sniff_cvr_format_from_lines(pq_lines, r2_key=rk)
                            if vfmt == "non_cvr_summary":
                                return rk, sha, None, "non_cvr_summary_or_log", None, {}
                            df = aggregate_cvr_delimited_lines(
                                pq_lines,
                                source_r2_key=rk,
                                source_sha256=sha,
                                source_trust=trust,
                                delimiter=pq_delim,
                            )
                    elif fmt in ("tar.gz", "tar") or rk_low.endswith((".tar.gz", ".tgz", ".tar")):
                        df, tar_skip = _aggregate_cvr_tar_bundle(
                            raw_path,
                            source_r2_key=rk,
                            source_sha256=sha,
                            source_trust=trust,
                            jurisdiction_name=remap_jur,
                            election_label=remap_cycle,
                            license_class=str(row.get("license_class") or "open_academic_civic"),
                            quarantine_reason=eff_q_reason,
                            extra_quarantine_keys=eff_extra_q,
                            enforce_license_gate=enforce_license_gate,
                        )
                        if df is None:
                            return rk, sha, None, tar_skip, None, {}
                    elif (
                        vhint == "dominion_json_cvr"
                        or fmt == "json"
                        or rk_low.endswith((".json", ".json.gz"))
                    ):
                        (sib_c, sib_cand, sib_p, sib_cg), (sib_ev_label, sib_ev_jur) = (
                            _load_sibling_r2_dominion_manifests(rk)
                        )
                        df = aggregate_dominion_json_cvr(
                            raw_bytes,
                            source_r2_key=rk,
                            source_sha256=sha,
                            source_trust=trust,
                            jurisdiction_name=remap_jur or sib_ev_jur,
                            election_label=remap_cycle or sib_ev_label,
                            contest_lookup=sib_c or None,
                            candidate_lookup=sib_cand or None,
                            precinct_lookup=sib_p or None,
                            counting_group_lookup=sib_cg or None,
                        )
                    elif vhint == "hart_verity_xml" or fmt == "xml":
                        df = aggregate_nist_or_hart_xml(
                            _gunzip_if_needed(raw_bytes),
                            source_r2_key=rk,
                            source_sha256=sha,
                            source_trust=trust,
                        )
                    else:
                        text = decode_text_bytes(
                            raw_bytes,
                            hint_encoding=str(row.get("encoding") or ""),
                        )
                        lines = text.splitlines(keepends=True)
                        if is_non_cvr_summary_or_log_csv(lines):
                            return rk, sha, None, "non_cvr_summary_or_log", None, {}
                        # Re-sniff CVR headers at intake time rather than trusting stale metadata.
                        vfmt, sniff_delim = sniff_cvr_format_from_lines(lines, r2_key=rk)
                        delim = str(row.get("delimiter") or "") or sniff_delim
                        if vfmt == "non_cvr_summary":
                            return rk, sha, None, "non_cvr_summary_or_log", None, {}
                        if vfmt == "dominion_csv_4row":
                            df = aggregate_dominion_4row_csv(
                                lines,
                                source_r2_key=rk,
                                source_sha256=sha,
                                source_trust=trust,
                                delimiter=delim,
                            )
                        else:
                            df = aggregate_cvr_delimited_lines(
                                lines,
                                source_r2_key=rk,
                                source_sha256=sha,
                                source_trust=trust,
                                delimiter=delim,
                            )
                except Exception as exc:
                    return rk, sha, None, f"parse_err:{str(exc)[:90]}", None, {}
                finally:
                    raw_path.unlink(missing_ok=True)
                if df.empty:
                    return rk, sha, None, "empty_cvr", None, {}
                used_cb_sidecars: dict[str, str] = {}
                if "vendor_format" in df.columns:
                    cb_mask = (
                        df["vendor_format"]
                        .fillna("")
                        .astype(str)
                        .str.lower()
                        .str.contains("clearballot", regex=False)
                    )
                    if bool(cb_mask.any()):
                        cb_precincts, used_cb_sidecars = _load_sibling_clearballot_precincts(rk)
                        if cb_precincts:
                            if bool(cb_mask.all()):
                                df = apply_clearballot_precinct_crosswalk(df, cb_precincts)
                            else:
                                cb_repaired = apply_clearballot_precinct_crosswalk(
                                    df.loc[cb_mask], cb_precincts
                                )
                                df = pd.concat([df.loc[~cb_mask], cb_repaired], ignore_index=True)
                if remap_dir is not None:
                    df = df.copy()
                    if remap_jur:
                        df["jurisdiction_name"] = remap_jur
                    if remap_cycle:
                        df["election_label"] = remap_cycle
                return rk, sha, df, "", remap_dir, used_cb_sidecars

            cvr_workers = _select_cvr_worker_count(grp_rows)
            if cvr_workers <= 1:
                results_iter = [_process_one_cvr((fi, r)) for fi, r in enumerate(grp_rows)]
            else:
                results_iter = []
                with ThreadPoolExecutor(max_workers=cvr_workers) as pool:
                    futs = [pool.submit(_process_one_cvr, (fi, r)) for fi, r in enumerate(grp_rows)]
                    for fut in as_completed(futs):
                        results_iter.append(fut.result())

            for rk, sha, df, skip_reason, remap_dir, used_cb_sc in sorted(
                results_iter, key=lambda x: x[0]
            ):
                if df is None:
                    clean_skip_reason = _sanitize_public_skip_reason(skip_reason)
                    skipped.append({"r2_key": rk, "reason": clean_skip_reason})
                    _record_excluded_input(
                        grp_excl_shas,
                        grp_excl_reasons,
                        {"r2_key": rk, "sha256": sha},
                        clean_skip_reason,
                    )
                    continue
                if remap_dir is not None:
                    grp_remaps.append(remap_dir)
                frames.append(df)
                grp_keys.append(rk)
                grp_shas[rk] = sha
                for sc_key, sc_sha in used_cb_sc.items():
                    grp_cb_sidecar_shas[sc_key] = sc_sha
                    grp_shas[sc_key] = sc_sha

            if not frames:
                continue
            combined = pd.concat(frames, ignore_index=True)
            total_votes_summed += int(combined["votes"].sum())
            processed_total += len(grp_keys)

            cvr_excl_shas, cvr_excl_reasons = _disjoint_excluded(
                grp_excl_shas, grp_excl_reasons, grp_shas
            )
            cvr_extra_meta: dict[str, Any] = {
                "source_group": grp_slug,
                "source_file_count": len(grp_keys),
                "total_votes_aggregated": int(combined["votes"].sum()),
                "vendor_formats": sorted(set(combined["vendor_format"].astype(str))),
            }
            if grp_cb_sidecar_shas:
                cvr_extra_meta["clearballot_precinct_sidecar_keys"] = sorted(grp_cb_sidecar_shas)
                cvr_extra_meta["clearballot_precinct_sidecar_sha256s"] = dict(
                    sorted(grp_cb_sidecar_shas.items())
                )
            cvr_extra_meta.update(_collect_remap_extra_meta(grp_remaps))
            out_dir = stage_dir / "silver" / "v1" / "cvr_canonical"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_pq = out_dir / f"{grp_slug}.parquet"
            silver_key = f"silver/v1/cvr_canonical/{grp_slug}.parquet"
            all_source_keys = list(dict.fromkeys([*grp_keys, *sorted(grp_cb_sidecar_shas)]))
            pq_path, rec_path = write_silver_parquet(
                combined,
                out_pq,
                expected_columns=CVR_CANONICAL_COLUMNS,
                arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
                source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{k}" for k in all_source_keys],
                entity_grain="voter_aggregate",
                raw_sha256=grp_shas,
                excluded_input_sha256=cvr_excl_shas,
                excluded_input_reasons=cvr_excl_reasons,
                visibility="public",
                parser_version=adapter_parser_version("cvr_canonical"),
                adapter_id="cvr_canonical",
                silver_r2_key=silver_key,
                conservation={
                    "raw_rows": len(combined),
                    "silver_rows": len(combined),
                    "bad_rows": 0,
                },
                extra_meta=cvr_extra_meta,
            )
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_path,
                    rec_path,
                    silver_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )

    return {
        "family": "cvr_canonical",
        "candidates": len(rows),
        "processed_files": processed_total,
        "skipped_files": len(skipped),
        "total_votes_aggregated": total_votes_summed,
        "artifacts": artifacts,
        "skipped_reasons": dict(Counter(s["reason"].split(":", 1)[0] for s in skipped)),
        "errors": [
            {"r2_key": s["r2_key"], "reason": _sanitize_public_skip_reason(str(s["reason"]))}
            for s in skipped
            if _is_cvr_error_telemetry_reason(str(s.get("reason") or ""))
        ],
    }


def run_pdf_family(
    rows: list[dict[str, Any]],
    *,
    client: R2Client,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    extra_quarantine: dict[str, str],
    max_pages: int = 80,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    only_stale: bool = False,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Extract layout-aligned numeric tables & OCR queue from official text-selectable PDFs."""
    out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    sum_pq = out_dir / "pdf_document_summary.parquet"
    tbl_pq = out_dir / "pdf_layout_tables.parquet"
    if only_stale and rows:
        admissible_rows = [
            r
            for r in rows
            if _is_row_admissible(r, extra_quarantine, enforce_license_gate=enforce_license_gate)[0]
            and int(r.get("stored_bytes") or 0) <= max_bytes
        ]
        exp_shas = {str(r["r2_key"]): str(r.get("sha256") or "") for r in admissible_rows}
        pdf_pver = adapter_parser_version("pdf_report")
        if (
            exp_shas
            and all(exp_shas.values())
            and is_output_fresh(
                sum_pq,
                expected_raw_shas=exp_shas,
                parser_version=pdf_pver,
                visibility="public",
            )
            and (
                not tbl_pq.is_file()
                or is_output_fresh(
                    tbl_pq,
                    expected_raw_shas=exp_shas,
                    parser_version=pdf_pver,
                    visibility="public",
                )
            )
        ):
            resumed_arts = [
                _upload_silver_pair(
                    client,
                    sum_pq,
                    sum_pq.with_name(sum_pq.name + ".sha256.json"),
                    "silver/v1/pdf_reports/pdf_document_summary.parquet",
                    upload=False,
                    keep_local=True,
                )
            ]
            if tbl_pq.is_file():
                resumed_arts.append(
                    _upload_silver_pair(
                        client,
                        tbl_pq,
                        tbl_pq.with_name(tbl_pq.name + ".sha256.json"),
                        "silver/v1/pdf_reports/pdf_layout_tables.parquet",
                        upload=False,
                        keep_local=True,
                    )
                )
            return {
                "family": "pdf_report",
                "candidates": len(rows),
                "processed_files": len(admissible_rows),
                "resumed_files": len(admissible_rows),
                "skipped_files": len(rows) - len(admissible_rows),
                "text_pdfs_with_tables": 0,
                "table_rows_extracted": 0,
                "ocr_queue_count": 0,
                "ocr_queue_sample": [],
                "pii_blocked_count": 0,
                "artifacts": resumed_arts,
                "skipped_reasons": {},
            }

    results: list[PdfExtractionResult] = []
    skipped: list[dict[str, Any]] = []
    ocr_queue: list[dict[str, Any]] = []
    pii_blocked: list[str] = []
    source_shas: dict[str, str] = {}
    excluded_shas: dict[str, str] = {}
    excluded_reasons: dict[str, str] = {}
    pdf_remaps: list[RemapDirective] = []

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix="pdf_raw_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for p_idx, row in enumerate(rows, start=1):
            if p_idx == 1 or p_idx % 100 == 0 or p_idx == len(rows):
                print(
                    f"[silver:pdf] {p_idx}/{len(rows)} ok={len(results)} "
                    f"ocr={len(ocr_queue)} skip={len(skipped)}",
                    flush=True,
                )
            rk = str(row["r2_key"])
            ok, reason = _is_row_admissible(
                row, extra_quarantine, enforce_license_gate=enforce_license_gate
            )
            if not ok:
                skipped.append({"r2_key": rk, "reason": reason})
                continue
            if int(row.get("stored_bytes") or 0) > max_bytes:
                skipped.append({"r2_key": rk, "reason": "exceeds_max_file_mib"})
                continue
            if _is_superseded_skip(rk):
                skipped.append({"r2_key": rk, "reason": "superseded_skip"})
                _record_excluded_input(excluded_shas, excluded_reasons, row, "superseded_skip")
                continue
            sha = str(row.get("sha256") or "")
            raw_path = tmp_root / "doc.pdf"
            try:
                _fetch_or_reuse_raw(
                    client,
                    rk,
                    raw_path,
                    expected_size=int(row.get("stored_bytes") or 0),
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                )
                if not sha:
                    sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
                res = extract_pdf_document(
                    raw_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_group=str(row.get("source_group") or ""),
                    source_trust=str(row.get("source_trust") or "official_or_primary"),
                    max_pages=max_pages,
                )
            except Exception as exc:
                reason = f"pdf_err:{str(exc)[:90]}"
                skipped.append({"r2_key": rk, "reason": reason})
                _record_excluded_input(excluded_shas, excluded_reasons, row, reason)
                continue
            finally:
                raw_path.unlink(missing_ok=True)

            if res.pii_flagged:
                pii_blocked.append(rk)
                skipped.append({"r2_key": rk, "reason": "pdf_pii_marker_blocked"})
                _record_excluded_input(
                    excluded_shas, excluded_reasons, row, "pdf_pii_marker_blocked"
                )
                continue
            if res.needs_ocr:
                ocr_queue.append(
                    {
                        "r2_key": rk,
                        "sha256": sha,
                        "page_count": res.summary["page_count"],
                        "mean_chars_per_page": res.summary["mean_chars_per_page"],
                    }
                )
            _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
            if remap_dir is not None:
                pdf_remaps.append(remap_dir)
            results.append(res)
            source_shas[rk] = sha

    artifacts: list[dict[str, Any]] = []
    df_sum, df_rows = pdf_results_to_frames(results)
    out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    out_dir.mkdir(parents=True, exist_ok=True)

    pdf_excl_shas, pdf_excl_reasons = _disjoint_excluded(
        excluded_shas, excluded_reasons, source_shas
    )
    pdf_remap_meta = _collect_remap_extra_meta(pdf_remaps)
    if not df_sum.empty:
        sum_extra_meta: dict[str, Any] = {
            "documents_extracted": len(df_sum),
            "ocr_queue_count": len(ocr_queue),
            "pii_blocked_count": len(pii_blocked),
        }
        sum_extra_meta.update(pdf_remap_meta)
        pq_path, rec_path = write_silver_parquet(
            df_sum,
            out_dir / "pdf_document_summary.parquet",
            expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
            arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
            source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{k}" for k in list(source_shas)],
            entity_grain="voter_aggregate",
            raw_sha256=source_shas,
            excluded_input_sha256=pdf_excl_shas,
            excluded_input_reasons=pdf_excl_reasons,
            visibility="public",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key="silver/v1/pdf_reports/pdf_document_summary.parquet",
            conservation={"raw_rows": len(df_sum), "silver_rows": len(df_sum), "bad_rows": 0},
            extra_meta=sum_extra_meta,
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_path,
                rec_path,
                "silver/v1/pdf_reports/pdf_document_summary.parquet",
                upload=upload,
                keep_local=keep_local,
            )
        )

    if not df_rows.empty:
        rows_extra_meta: dict[str, Any] = {"table_rows_extracted": len(df_rows)}
        rows_extra_meta.update(pdf_remap_meta)
        pq_path, rec_path = write_silver_parquet(
            df_rows,
            out_dir / "pdf_layout_tables.parquet",
            expected_columns=PDF_TABLE_ROWS_COLUMNS,
            arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
            source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{k}" for k in list(source_shas)],
            entity_grain="voter_aggregate",
            raw_sha256=source_shas,
            excluded_input_sha256=pdf_excl_shas,
            excluded_input_reasons=pdf_excl_reasons,
            visibility="public",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key="silver/v1/pdf_reports/pdf_layout_tables.parquet",
            conservation={"raw_rows": len(df_rows), "silver_rows": len(df_rows), "bad_rows": 0},
            extra_meta=rows_extra_meta,
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_path,
                rec_path,
                "silver/v1/pdf_reports/pdf_layout_tables.parquet",
                upload=upload,
                keep_local=keep_local,
            )
        )

    return {
        "family": "pdf_report",
        "candidates": len(rows),
        "processed_files": len(results),
        "skipped_files": len(skipped),
        "text_pdfs_with_tables": int((df_sum["table_rows_extracted"] > 0).sum())
        if not df_sum.empty
        else 0,
        "table_rows_extracted": len(df_rows),
        "ocr_queue_count": len(ocr_queue),
        "ocr_queue_sample": ocr_queue[:25],
        "pii_blocked_count": len(pii_blocked),
        "artifacts": artifacts,
        "skipped_reasons": dict(Counter(s["reason"].split(":", 1)[0] for s in skipped)),
    }


def run_sqlite_family(
    rows: list[dict[str, Any]],
    *,
    client: R2Client,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    extra_quarantine: dict[str, str],
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    only_stale: bool = False,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Normalize read-only SQLite3 databases (``.sqlite3.gz``/``.sqlite``) with PII gating."""
    artifacts: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    processed = 0
    resumed = 0
    pii_blocked_tables_total = 0

    out_dir = stage_dir / "silver" / "v1" / "tabular"
    out_dir.mkdir(parents=True, exist_ok=True)
    sqlite_parser_ver = adapter_parser_version("tabular")

    with tempfile.TemporaryDirectory(prefix="silver_sqlite_") as td:
        tmp_root = Path(td)
        for idx, row in enumerate(rows):
            rk = str(row.get("r2_key") or "")
            sha = str(row.get("sha256") or "")
            admissible, skip_reason = _is_row_admissible(
                row,
                extra_quarantine,
                enforce_license_gate=enforce_license_gate,
            )
            if not admissible:
                skipped.append({"r2_key": rk, "reason": skip_reason})
                continue
            if int(row.get("stored_bytes") or 0) > max_bytes:
                skipped.append({"r2_key": rk, "reason": "exceeds_max_file_mib"})
                continue
            if _is_superseded_skip(rk):
                skipped.append({"r2_key": rk, "reason": "superseded_skip"})
                continue

            grp_slug = _slug(str(row.get("source_group") or "sqlite"), max_len=28)
            key_h8 = hashlib.sha256(rk.encode("utf-8")).hexdigest()[:8]
            if only_stale and sha:
                existing_pqs = sorted(out_dir.glob(f"sqlite_{grp_slug}_{key_h8}__*.parquet"))
                if existing_pqs:
                    all_fresh = all(
                        is_output_fresh(
                            epq,
                            expected_raw_shas={rk: sha},
                            parser_version=sqlite_parser_ver,
                            visibility="public",
                        )
                        for epq in existing_pqs
                    )
                    if all_fresh:
                        expected_cnt: int | None = None
                        try:
                            first_rec = verify_parquet_receipt(existing_pqs[0])
                            raw_cnt = (first_rec.get("extra_meta") or {}).get("sqlite_table_count")
                            if isinstance(raw_cnt, int) and raw_cnt > 0:
                                expected_cnt = raw_cnt
                        except Exception:
                            expected_cnt = None
                        if expected_cnt is not None and len(existing_pqs) == expected_cnt:
                            for epq in existing_pqs:
                                silver_key = f"silver/v1/tabular/{epq.name}"
                                artifacts.append(
                                    _upload_silver_pair(
                                        client,
                                        epq,
                                        epq.with_name(epq.name + ".sha256.json"),
                                        silver_key,
                                        upload=False,
                                        keep_local=True,
                                    )
                                )
                            resumed += 1
                            processed += 1
                            continue

            suffix = ".sqlite3.gz" if rk.lower().endswith(".gz") else ".sqlite3"
            raw_path = tmp_root / f"db_{idx}{suffix}"
            try:
                _fetch_or_reuse_raw(
                    client,
                    rk,
                    raw_path,
                    expected_size=int(row.get("stored_bytes") or 0),
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                )
                if not sha:
                    sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
                res = unpack_sqlite_gz_to_frames(
                    raw_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_trust=str(row.get("source_trust") or "official_or_primary"),
                )
            except Exception as exc:
                skipped.append({"r2_key": rk, "reason": f"parse_err:{str(exc)[:90]}"})
                continue
            finally:
                raw_path.unlink(missing_ok=True)

            pii_blocked_tables_total += len(res["pii_blocked_tables"])
            tables = res["tables"]
            if not tables:
                skipped.append(
                    {
                        "r2_key": rk,
                        "reason": "pii_col_gate" if res["pii_blocked_tables"] else "empty_sqlite",
                    }
                )
                continue

            table_count = len(tables)
            for tname, tdf in sorted(tables.items()):
                t_h6 = hashlib.sha256(tname.encode("utf-8")).hexdigest()[:6]
                t_slug = f"{_slug(tname, max_len=24)}_{t_h6}"
                fname = f"sqlite_{grp_slug}_{key_h8}__{t_slug}.parquet"
                out_pq = out_dir / fname
                silver_key = f"silver/v1/tabular/{fname}"
                prov_exclude = [c for c in tdf.columns if str(c).startswith("_source_")]
                norm_df = normalize_empty_strings_to_null(tdf, exclude_cols=prov_exclude)
                data_cols = [c for c in norm_df.columns if not str(c).startswith("_source_")]
                hdr_sig = canonical_header_sig(data_cols) or t_h6
                pq_path, rec_path = write_silver_parquet(
                    norm_df,
                    out_pq,
                    expected_columns=list(norm_df.columns),
                    arrow_schema=None,
                    source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{rk}"],
                    entity_grain="voter_aggregate",
                    raw_sha256={rk: sha} if sha else None,
                    visibility="public",
                    parser_version=sqlite_parser_ver,
                    adapter_id="sqlite",
                    silver_r2_key=silver_key,
                    conservation={
                        "raw_rows": len(norm_df),
                        "silver_rows": len(norm_df),
                        "bad_rows": 0,
                    },
                    extra_meta={
                        "family": "tabular",
                        "source_group": str(row.get("source_group") or ""),
                        "header_sig": hdr_sig,
                        "sqlite_table": tname,
                        "sqlite_table_count": table_count,
                        "source_file_count": 1,
                        "pii_blocked_tables_count": len(res["pii_blocked_tables"]),
                    },
                )
                artifacts.append(
                    _upload_silver_pair(
                        client,
                        pq_path,
                        rec_path,
                        silver_key,
                        upload=upload,
                        keep_local=keep_local,
                    )
                )
            processed += 1

    return {
        "family": "sqlite",
        "candidates": len(rows),
        "processed_files": processed,
        "resumed_files": resumed,
        "skipped_files": len(skipped),
        "pii_blocked_tables": pii_blocked_tables_total,
        "artifacts": artifacts,
        "skipped_reasons": dict(Counter(s["reason"].split(":", 1)[0] for s in skipped)),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--schema-catalog", type=Path, required=True)
    p.add_argument("--stage-dir", type=Path, required=True)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--eavs-data-dir", type=Path, default=None)
    p.add_argument("--corpora-root", type=Path, default=None)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument("--max-rps", type=float, default=3.5)
    p.add_argument(
        "--families",
        default="all",
        help=f"Comma-separated subset of {','.join(ALL_FAMILIES)} or 'all'.",
    )
    p.add_argument("--max-file-mib", type=int, default=256)
    p.add_argument("--limit-per-family", type=int, default=0)
    p.add_argument("--upload", action="store_true")
    p.add_argument("--keep-local", action="store_true")
    p.add_argument("--out-catalog", type=Path, default=None)
    p.add_argument(
        "--allow-license-restricted-zero-pii",
        action="store_true",
        help=(
            "Allow zero-PII restricted-license inputs into public Ring-0 "
            "(hard path/PII checks still fail closed)."
        ),
    )
    add_selective_replay_args(p)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(args.stage_dir, min_free_gib=MIN_INTAKE_FREE_DISK_GIB)

    if args.families.strip().lower() == "all":
        selected = list(ALL_FAMILIES)
    else:
        selected = [f.strip() for f in args.families.split(",") if f.strip()]
        invalid = [f for f in selected if f not in ALL_FAMILIES]
        if invalid:
            raise ValueError(f"Invalid families {invalid}; valid={ALL_FAMILIES}")

    allowed_r2_keys = load_r2_keys_file(args.r2_keys_file)
    allowed_clusters = parse_clusters_arg(args.clusters)

    cat_df = pd.read_parquet(args.schema_catalog)
    all_catalog_rows = cat_df.to_dict(orient="records")
    extra_quarantine = load_extra_quarantine_keys(args.audit_json)
    enforce_license_gate = not bool(args.allow_license_restricted_zero_pii)
    if allowed_r2_keys is not None:
        cluster_groups: dict[str, list[str]] = defaultdict(list)
        raw_geo_counts: Counter[str] = Counter()
        geo_entries: list[tuple[str, str, RemapDirective | None]] = []
        raw_cvr_counts: Counter[str] = Counter()
        cvr_entries: list[tuple[str, str, RemapDirective | None]] = []
        for r in all_catalog_rows:
            rk_c = str(r.get("r2_key") or "")
            if not rk_c:
                continue
            ok_c, _ = _is_row_admissible(
                r, extra_quarantine, enforce_license_gate=enforce_license_gate
            )
            if not ok_c:
                continue
            eff_route = _effective_silver_route(r)
            vh_c = str(r.get("vendor_hint") or "")
            sg_c = str(r.get("source_group") or "")
            _, rem_c = lookup_mirror_quarantine_or_remap(rk_c)
            if eff_route == "clarity_xml" or (
                eff_route == "json_enr"
                and vh_c in ("enhancedvoting_json", "az_cdn_json", "tally_enr_json")
            ):
                if "enr" in selected:
                    cluster_groups["enr_canonical"].append(rk_c)
            elif eff_route == "geojson" and "geojson" in selected:
                bs = _slug(sg_c or "misc")
                raw_geo_counts[bs] += 1
                geo_entries.append((rk_c, bs, rem_c))
            elif eff_route in ("tabular", "excel", "tar_bundle") and eff_route in selected:
                grp_c = _slug(sg_c or "misc", max_len=36)
                sig_c = (
                    str(r.get("header_sig") or "")
                    or hashlib.sha256(rk_c.encode("utf-8")).hexdigest()[:12]
                )
                cluster_groups[f"{eff_route}:{grp_c}__{sig_c}"].append(rk_c)
            elif eff_route == "sqlite" and "sqlite" in selected:
                cluster_groups[f"sqlite:{rk_c}"].append(rk_c)
            elif eff_route == "cvr_canonical" and "cvr_canonical" in selected:
                bs = _slug(sg_c or "cvr", max_len=40)
                raw_cvr_counts[bs] += 1
                cvr_entries.append((rk_c, bs, rem_c))
            elif (
                eff_route == "pdf_report" and sg_c != "w3_pdf_extract" and "pdf_report" in selected
            ):
                cluster_groups["pdf_report"].append(rk_c)
        for rk_c, bs, rem_c in geo_entries:
            ts = _isolate_cross_state_remap_slug(
                bs, rem_c, group_size=raw_geo_counts[bs], max_len=48
            )
            cluster_groups[f"geojson:{ts}"].append(rk_c)
        for rk_c, bs, rem_c in cvr_entries:
            ts = _isolate_cross_state_remap_slug(
                bs, rem_c, group_size=raw_cvr_counts[bs], max_len=40
            )
            cluster_groups[f"cvr_canonical:{ts}"].append(rk_c)
        assert_r2_keys_group_closure(allowed_r2_keys, cluster_groups=cluster_groups)
    records = list(all_catalog_rows)
    if allowed_r2_keys is not None or allowed_clusters:
        records = [
            r
            for r in records
            if matches_selective_filters(
                r2_keys=str(r.get("r2_key") or ""),
                source_group=str(r.get("source_group") or ""),
                header_sig=str(r.get("header_sig") or ""),
                slug=_slug(str(r.get("source_group") or ""), max_len=40),
                allowed_r2_keys=allowed_r2_keys,
                allowed_clusters=allowed_clusters,
            )
        ]
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        max_rps=float(args.max_rps),
    )
    max_bytes = int(args.max_file_mib) * 1024 * 1024

    force_single_family = (
        allowed_r2_keys is not None
        and args.families.strip().lower() != "all"
        and len(selected) == 1
    )
    routed_r2_keys: set[str] = set()

    def _apply_limit(matched: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if args.limit_per_family > 0:
            matched = matched[: args.limit_per_family]
        routed_r2_keys.update(str(r.get("r2_key") or "") for r in matched)
        return matched

    def _slice_for(routes: tuple[str, ...]) -> list[dict[str, Any]]:
        if force_single_family:
            if "cvr_canonical" in routes:
                rerouted = (
                    _NON_CVR_SUMMARY_REROUTE_TABULAR_KEYS | _NON_CVR_SUMMARY_REROUTE_EXCEL_KEYS
                )
                return _apply_limit(
                    [r for r in records if str(r.get("r2_key") or "") not in rerouted]
                )
            return _apply_limit(list(records))
        matched = [r for r in records if _effective_silver_route(r) in routes]
        return _apply_limit(matched)

    def _slice_enr() -> list[dict[str, Any]]:
        if force_single_family:
            return _apply_limit(list(records))
        matched = [
            r
            for r in records
            if str(r.get("route") or "") == "clarity_xml"
            or (
                str(r.get("route") or "") == "json_enr"
                and str(r.get("vendor_hint") or "")
                in ("enhancedvoting_json", "az_cdn_json", "tally_enr_json")
            )
        ]
        return _apply_limit(matched)

    def _slice_pdf() -> list[dict[str, Any]]:
        if force_single_family:
            return _apply_limit(list(records))
        # Skip w3_pdf_extract PDFs already extracted into verified Tier C companions-cache Parquets.
        matched = [
            r
            for r in records
            if _effective_silver_route(r) == "pdf_report"
            and str(r.get("source_group") or "") != "w3_pdf_extract"
        ]
        return _apply_limit(matched)

    family_reports: dict[str, Any] = {}
    for fam in selected:
        if fam == "enr":
            family_reports[fam] = run_enr_family(
                _slice_enr(),
                client=client,
                stage_dir=args.stage_dir,
                max_bytes=max_bytes,
                upload=args.upload,
                keep_local=args.keep_local,
                extra_quarantine=extra_quarantine,
                eavs_data_dir=args.eavs_data_dir,
                corpora_root=args.corpora_root,
                only_stale=bool(args.only_stale),
                enforce_license_gate=enforce_license_gate,
            )
        elif fam == "geojson":
            family_reports[fam] = run_geojson_family(
                _slice_for(("geojson",)),
                client=client,
                stage_dir=args.stage_dir,
                max_bytes=max_bytes,
                upload=args.upload,
                keep_local=args.keep_local,
                extra_quarantine=extra_quarantine,
                eavs_data_dir=args.eavs_data_dir,
                corpora_root=args.corpora_root,
                only_stale=bool(args.only_stale),
                enforce_license_gate=enforce_license_gate,
            )
        elif fam in ("tabular", "excel", "tar_bundle"):
            family_reports[fam] = run_tabular_cluster_family(
                _slice_for((fam,)),
                family=fam,
                client=client,
                stage_dir=args.stage_dir,
                max_bytes=max_bytes,
                upload=args.upload,
                keep_local=args.keep_local,
                extra_quarantine=extra_quarantine,
                eavs_data_dir=args.eavs_data_dir,
                corpora_root=args.corpora_root,
                only_stale=bool(args.only_stale),
                enforce_license_gate=enforce_license_gate,
            )
        elif fam == "sqlite":
            family_reports[fam] = run_sqlite_family(
                _slice_for(("sqlite",)),
                client=client,
                stage_dir=args.stage_dir,
                max_bytes=max_bytes,
                upload=args.upload,
                keep_local=args.keep_local,
                extra_quarantine=extra_quarantine,
                eavs_data_dir=args.eavs_data_dir,
                corpora_root=args.corpora_root,
                only_stale=bool(args.only_stale),
                enforce_license_gate=enforce_license_gate,
            )
        elif fam == "cvr_canonical":
            family_reports[fam] = run_cvr_family(
                _slice_for(("cvr_canonical",)),
                client=client,
                stage_dir=args.stage_dir,
                max_bytes=max_bytes,
                upload=args.upload,
                keep_local=args.keep_local,
                extra_quarantine=extra_quarantine,
                eavs_data_dir=args.eavs_data_dir,
                corpora_root=args.corpora_root,
                only_stale=bool(args.only_stale),
                catalog_rows=all_catalog_rows,
                enforce_license_gate=enforce_license_gate,
            )
        elif fam == "pdf_report":
            family_reports[fam] = run_pdf_family(
                _slice_pdf(),
                client=client,
                stage_dir=args.stage_dir,
                max_bytes=max_bytes,
                upload=args.upload,
                keep_local=args.keep_local,
                extra_quarantine=extra_quarantine,
                eavs_data_dir=args.eavs_data_dir,
                corpora_root=args.corpora_root,
                only_stale=bool(args.only_stale),
                enforce_license_gate=enforce_license_gate,
            )

    if allowed_r2_keys is not None:
        unrouted = sorted(k for k in allowed_r2_keys if k not in routed_r2_keys)
        if unrouted:
            print(
                f"WARNING: {len(unrouted)} explicit --r2-keys-file entries were not routed to "
                f"selected families {selected}: {unrouted[:10]}",
                file=sys.stderr,
                flush=True,
            )

    all_artifacts = [art for rep in family_reports.values() for art in (rep.get("artifacts") or ())]
    silver_catalog = {
        "schema_version": "eavs_silver_catalog.v1",
        "bucket": args.bucket,
        "generated_at_utc": _utc_now(),
        "families_run": selected,
        "summary": {
            "total_silver_parquets": len(all_artifacts),
            "total_silver_rows": sum(int(a["row_count"]) for a in all_artifacts),
            "total_silver_bytes": sum(int(a["parquet_bytes"]) for a in all_artifacts),
            "total_raw_files_processed": sum(
                int(r.get("processed_files") or 0) for r in family_reports.values()
            ),
            "total_raw_files_skipped": sum(
                int(r.get("skipped_files") or 0) for r in family_reports.values()
            ),
            "uploaded_to_r2": bool(args.upload),
        },
        "families": family_reports,
    }
    assert_no_private_leaks(silver_catalog, label="silver_catalog.v1.json")

    out_cat = args.out_catalog or (args.stage_dir / "silver_catalog.v1.json")
    out_cat.parent.mkdir(parents=True, exist_ok=True)
    out_cat.write_text(
        json.dumps(silver_catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(silver_catalog["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
