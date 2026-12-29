#!/usr/bin/env python3
"""Disk-safe streaming reassembler & Silver Parquet extractor for multi-part `.partNNN` archives.

Reads ``schema_catalog.parquet`` produced by ``probe_r2_archive.py``, groups eligible
``.partNNN`` chunk keys by logical archive, enforces fail-closed RIND, PII, quarantine,
contiguity, and disk-headroom (>= 25 GiB free) gates, streams one archive at a time into
an ephemeral temp workspace (immediately deleting raw parts and reassembled payloads
after Silver Parquet emission), and writes ZSTD Silver Parquets + ``.sha256.json``
receipts under ``silver/v1/``.
"""

from __future__ import annotations

import argparse
import bz2
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from typing import Any
import zipfile
import zlib

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    HEX_SHA256_RE,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._cvr_archive_helpers import (
    _SKIP_ARCHIVE_MEMBER_EXTS as _SKIP_ARCHIVE_MEMBER_EXTS,
)
from r2_silver_intake.cli._cvr_archive_helpers import (
    _detect_stream_encoding_and_validate as _detect_stream_encoding_and_validate,
)
from r2_silver_intake.cli._cvr_archive_helpers import (
    _iter_text_lines_from_binary_stream as _iter_text_lines_from_binary_stream,
)
from r2_silver_intake.cli._cvr_archive_helpers import (
    _PrefixBinaryStream as _PrefixBinaryStream,
)
from r2_silver_intake.cli._runner_common import (
    _PROVENANCE_NULL_EXCLUDE_COLS,
    ARCHIVE_COMPLETION_MANIFEST_VERSION,
    CsvStreamResult,
    _resolve_manifest_artifact_path,
    adapter_parser_version,
    add_selective_replay_args,
    archive_completion_manifest_path,
    are_archive_receipts_complete,
    assert_r2_keys_group_closure,
    build_pdf_source_urls,
    concat_parquet_files_streaming,
    duckdb_spatial_to_geojson_parquet,
    duckdb_stream_csv_to_parquet,
    emit_census_cd_pl_zip_parquets,
    is_output_fresh,
    load_r2_keys_file,
    load_verified_archive_completion_manifest,
    matches_selective_filters,
    merge_pdf_receipt_shas,
    parse_clusters_arg,
    redact_error,
    stamp_silver_receipt_v2,
    write_archive_completion_manifest,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    _BALLOT_ID_COOCCUR_COLS,
    _FORBIDDEN_TABULAR_CVR_COLS,
    _PROVENANCE_COLS,
    _coerce_frame_to_arrow_strings,
    _has_shifted_cvr_header,
    _infer_state_abbr,
    _read_delimited_bytes,
    _remapped_jurisdiction_and_cycle,
    _slug,
    _upload_silver_pair,
)
from r2_silver_intake.cli.probe_r2_archive import (
    load_extra_quarantine_keys,
    resolve_local_asset_path,
)
from r2_silver_intake.common import (
    EntityGrain,
    assert_disk_headroom,
    assert_entity_grain_pii_clean,
    receipt_path_for,
    verify_parquet_receipt,
)
from r2_silver_intake.compression_utils import (
    CorruptCompressedStreamError,
    read_decompressed_head,
)
from r2_silver_intake.intake.adapters.archive_unpacker import _text_sample_pii_columns
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
    _load_dominion_zip_lookups,
    _member_basename_lower,
    accumulate_dominion_json_cvr_into,
    accumulate_nist_or_hart_xml_into,
    aggregate_cvr_delimited_lines,
    aggregate_dominion_json_cvr,
    aggregate_ess_xlsx_cvr,
    aggregate_macomb_jsonl_cvr,
    aggregate_nist_or_hart_xml,
    assert_cvr_source_allowed,
    finalize_dominion_json_counts,
    finalize_nist_or_hart_xml_counts,
    is_cvr_meta_column,
    is_non_cvr_summary_or_log_csv,
    is_unlabeled_binary_cvr_rows,
    is_votekit_non_cvr_member,
    load_la_vsap_candidate_codes,
    parse_la_vsap_cvr_bytes,
    sniff_cvr_vendor_and_delimiter,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
)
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
    _NO_DATA_HEADER_RE,
    _SYNTH_HEADER_RE,
    _looks_like_delimited_text_bytes,
    detect_row0_header_inversion,
    drop_subtotal_rows,
    is_headerless_first_row,
    is_rla_audit_report,
    is_suspect_header_token,
    normalize_empty_strings_to_null,
    read_excel_workbook_calamine,
    strip_rla_ballot_serial_cols,
)
from r2_silver_intake.intake.archive_safety import (
    MAX_DECOMPRESSED_XML_BYTES,
    MAX_TAR_BUNDLE_TOTAL_BYTES,
    MAX_TAR_MEMBER_BYTES,
    PDF_SNIFF_BYTES,
    TarArchiveBudget,
    UnsafeElectionMember,
    ZipMemberBudget,
    check_ooxml_zip_budget,
    copy_stream_bounded,
    is_archive_safety_error,
    is_pdf_magic_bytes,
    is_real_pdf_bytes,
    is_real_pdf_path,
    is_real_pdf_zip_member,
    read_bounded_path,
    read_bounded_zip_member,
)
from r2_silver_intake.intake.gold_bridge import infer_source_trust
from r2_silver_intake.intake.json_pii_scan import is_pii_refusal_error
from r2_silver_intake.intake.oracle import (
    KNOWN_MANUAL_REVIEW_GATES,
    RemapDirective,
    detect_pii_zip_members,
    lookup_known_mirror_entry,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.pii_policy import (
    PRIVATE_RESTRICTED_LICENSE,
    check_catalog_record_pii_gate,
    is_license_restricted,
    is_path_hard_blocked,
)
from r2_silver_intake.intake.registry import (
    canonical_header_sig,
    detect_pii_columns,
    normalize_col_name,
)
from r2_silver_intake.intake.schema_probe import sniff_csv_header_and_dialect
from r2_silver_intake.intake.writers import write_parquet_with_receipt, write_silver_parquet
from r2_silver_intake.io_utils import apply_default_file_mode, file_sha256, write_text_atomic

# Public schema aliases aligned with intake adapters
GEOJSON_CANONICAL_COLUMNS: tuple[str, ...] = GEOJSON_FEATURES_COLUMNS
GEOJSON_CANONICAL_ARROW_SCHEMA: pa.Schema = GEOJSON_FEATURES_ARROW_SCHEMA

ALL_CATEGORIES: tuple[str, ...] = (
    "cvr",
    "gis",
    "sqlite",
    "canvass",
    "parquet",
    "other",
)

DEFAULT_MIN_FREE_GIB: float = 25.0
DEFAULT_MAX_ARCHIVE_GIB: float = 3.0
MAX_BZ2_UNPACKED_BYTES: int = 8 * (1024**3)
MAX_DRA_BLOB_BYTES: int = 256 * (1024**2)
MAX_PDF_CVR_BYTES: int = 512 * (1024**2)
DUCKDB_CSV_THRESHOLD_BYTES: int = 64 * (1024**2)

PART_KEY_RE = re.compile(r"^(?P<base>.+)\.part(?P<num>\d+)$", re.IGNORECASE)
_CENSUS_CD_ZIP_RE = re.compile(r"(?:^|/)[a-z]{2}2020\.cd\d+\.zip$", re.IGNORECASE)
_AZ_TIER20_TAR_RE = re.compile(r"az_202\d_.*tier20.*\.(?:tar(?:\.gz)?|tgz|zip)$", re.IGNORECASE)
_CTRL_OR_REPL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]")

# Fail-closed RIND exclusions: ballot scans, Postgres dumps, person-level Census DAS microdata.
RIND_EXCLUDED_ARCHIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rind_tarrant_ballot_images", re.compile(r"tarrant_2024g_ballots", re.IGNORECASE)),
    ("rind_openstates_pgdump", re.compile(r"openstates_pgdump", re.IGNORECASE)),
    (
        "rind_census_das_ppmf",
        re.compile(r"(?:das_ppmf_replicate|ppmf20_)", re.IGNORECASE),
    ),
)

_SKIP_REASON_PREFIXES: tuple[str, ...] = (
    "corrupt_zip_member",
    "csv_err",
    "xls_err",
    "cvr_err",
    "gis_err",
    "pdf_err",
    "text_err",
    "pii_col_gate",
    "quarantine_reason",
)

_LA_VSAP_CVR_SUFFIX: str = "ca/pre2024__los_angeles__la.csv.gz"
_LA_VSAP_CODEBOOK_LEAF: str = "pre2024__los_angeles__CandidateCodes.csv.gz"


def _la_vsap_codebook_key_for(r2_key: str) -> str | None:
    """Return the sibling ``CandidateCodes.csv.gz`` R2 key for LA VSAP ``la.csv.gz``."""
    base = PART_KEY_RE.sub(r"\g<base>", str(r2_key or "").strip())
    if not base.lower().endswith(_LA_VSAP_CVR_SUFFIX):
        return None
    parent = base.rsplit("/", 1)[0] if "/" in base else ""
    return f"{parent}/{_LA_VSAP_CODEBOOK_LEAF}" if parent else _LA_VSAP_CODEBOOK_LEAF


def _is_zip_archive_path(path: Path, declared_name: str, head: bytes) -> bool:
    """Return True for PK-magic ZIPs and zeroed-prefix `.zip` files with intact Central Dir."""
    if head[:4] in (b"PK\x03\x04", b"PK00"):
        return True
    return declared_name.lower().endswith(".zip") and zipfile.is_zipfile(path)


def _build_corrupt_zip_member_source_gaps(
    *,
    source_r2_key: str,
    corrupt_members: Sequence[Mapping[str, Any]],
    total_members: int,
    processed_members: int,
) -> list[dict[str, Any]]:
    """Build ``ddk.source_gaps``-compatible entries for skipped corrupt ZIP members."""
    if not corrupt_members:
        return []
    gaps: list[dict[str, Any]] = []
    for item in corrupt_members:
        mname = str(item.get("member") or "")
        err_detail = str(item.get("error") or item.get("reason") or "corrupt_zip_member")
        gaps.append(
            {
                "source_r2_key": source_r2_key,
                "member": mname,
                "gap_reason": "corrupt_member_skipped",
                "observed_status": "corrupt_member_skipped",
                "expected_count": int(total_members) if total_members > 0 else None,
                "observed_count": int(processed_members),
                "detail": (
                    f"Skipped corrupt ZIP member {mname!r} after opening intact Central "
                    f"Directory ({processed_members}/{total_members} intact members extracted): "
                    f"{err_detail}"
                ),
            }
        )
    return gaps


_SHARED_CANVASS_PDF_KEYS: frozenset[str] = frozenset(
    {
        "silver/v1/pdf_reports/chunk_canvass_pdf_summary.parquet",
        "silver/v1/pdf_reports/chunk_canvass_pdf_tables.parquet",
    }
)


def _normalize_skip_reason(raw_reason: Any) -> str:
    """Normalize a skipped-member reason to a stable, low-cardinality bucket key."""
    text = str(raw_reason or "").strip()
    if not text:
        return "unknown"
    if ":" in text:
        prefix = text.split(":", 1)[0].strip()
        if prefix in _SKIP_REASON_PREFIXES or re.fullmatch(r"[a-z][a-z0-9_]*", prefix):
            return prefix
    if re.fullmatch(r"[a-z][a-z0-9_]*", text):
        return text
    head = text.split(":", 1)[0].strip().lower()
    head_clean = re.sub(r"[^a-z0-9_]+", "_", head).strip("_")
    return head_clean[:48] if head_clean else "unknown"


def _summarize_skipped_members(
    skipped_members: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    """Count skipped archive members by normalized, deterministically sorted reason."""
    counts: Counter[str] = Counter()
    for item in skipped_members:
        reason = item.get("reason") if isinstance(item, Mapping) else item
        counts[_normalize_skip_reason(reason)] += 1
    return {k: counts[k] for k in sorted(counts)}


_CVR_SKIP_MEMBER_MARKERS: tuple[str, ...] = (
    "manifest",
    "electionevent",
    "readme",
    "codebook",
    "license",
    "checksum",
    "sha256",
    "sha512",
    "md5sum",
    "guide",
    "instructions",
)

# Strict voter-PII regex for SQLite column screening (fail-closed: never emit raw voter fields).
_SQLITE_PII_COL_RE = re.compile(
    r"^name$|"
    r"(^|_)(voter_?id|voter_?num|voter_?reg|fvrs|fvrs_?id|reg_?num|registration_?id|"
    r"ssn|social_?sec|dob|birth|age|gender|sex|race|"
    r"first_?name|last_?name|middle_?name|full_?name|voter_?name|name_?first|name_?last|"
    r"fname|lname|mname|surname|given_?name|suffix|"
    r"addr|address|street|house_?num|apt|residence|mailing|home_?addr|"
    r"email|e_?mail|phone|tel|telephone|mobile|cell|fax|"
    r"driver|dl_?num|license|signature|sig_?img|ip_?addr)($|_)",
    re.IGNORECASE,
)

SQLITE_AGG_COLUMNS: tuple[str, ...] = (
    "source_r2_key",
    "source_sha256",
    "source_table",
    "county",
    "location_or_precinct",
    "election_label",
    "time_bucket_5min",
    "status_label",
    "checkin_count",
)

SQLITE_AGG_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("source_r2_key", pa.string()),
        ("source_sha256", pa.string()),
        ("source_table", pa.string()),
        ("county", pa.string()),
        ("location_or_precinct", pa.string()),
        ("election_label", pa.string()),
        ("time_bucket_5min", pa.string()),
        ("status_label", pa.string()),
        ("checkin_count", pa.int64()),
    ]
)

SQLITE_SCHEMA_SUMMARY_COLUMNS: tuple[str, ...] = (
    "source_r2_key",
    "source_sha256",
    "table_name",
    "row_count",
    "total_col_count",
    "safe_col_count",
    "pii_col_excluded_count",
    "safe_columns_json",
    "aggregated_into_silver",
)

SQLITE_SCHEMA_SUMMARY_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("source_r2_key", pa.string()),
        ("source_sha256", pa.string()),
        ("table_name", pa.string()),
        ("row_count", pa.int64()),
        ("total_col_count", pa.int64()),
        ("safe_col_count", pa.int64()),
        ("pii_col_excluded_count", pa.int64()),
        ("safe_columns_json", pa.string()),
        ("aggregated_into_silver", pa.bool_()),
    ]
)

_CENSUS_2020_GEO_PREFIX_COLS: tuple[str, ...] = (
    "fileid",
    "stusab",
    "sumlev",
    "geovar",
    "geocomp",
    "chariter",
    "cifsn",
    "logrecno",
    "geoid",
    "geocode",
    "region",
    "division",
    "state",
    "statens",
    "county",
    "countycc",
    "countyns",
    "cousub",
    "cousubcc",
    "cousubns",
    "submcd",
    "submcdcc",
    "submcdns",
    "estate",
    "estatecc",
    "estatens",
    "concit",
    "concitcc",
    "concitns",
    "place",
    "placecc",
    "placens",
    "tract",
    "blkgrp",
    "block",
    "aianhh",
    "aihhtli",
    "aianhhfp",
    "aianhhcc",
    "aianhhns",
    "aits",
    "aitsfp",
    "aitscc",
    "aitsns",
    "ttract",
    "tblkgrp",
    "anrc",
    "anrccc",
    "anrcns",
    "cbsa",
    "memi",
    "csa",
    "metdiv",
    "necta",
    "nmemi",
    "cnecta",
    "nectadiv",
    "cbsapci",
    "nectapci",
    "ua",
    "uatype",
    "ur",
    "cd116",
    "cd118",
    "cd119",
    "cd120",
    "cd121",
    "sldu18",
    "sldu22",
    "sldu24",
    "sldu26",
    "sldu28",
    "sldl18",
    "sldl22",
    "sldl24",
    "sldl26",
    "sldl28",
    "vtd",
    "vtdi",
    "zcta",
    "sdelm",
    "sdsec",
    "sduni",
    "puma",
    "arealand",
    "areawatr",
    "basename",
    "name",
    "funcstat",
    "gcuni",
    "pop100",
    "hu100",
    "intptlat",
    "intptlon",
    "lsadc",
    "partflag",
    "uga",
)


@dataclass(frozen=True)
class ChunkPart:
    """Single `.partNNN` object belonging to a logical multi-part raw archive."""

    r2_key: str
    part_index: int
    sha256: str
    stored_bytes: int
    license_class: str
    quarantine_reason: str
    route: str
    source_group: str
    source_trust: str
    vendor_hint: str
    has_pii_columns: bool = False
    columns_json: str = ""
    pii_columns_json: str = ""


@dataclass(frozen=True)
class ChunkedArchive:
    """Validated logical multi-part archive ready for stream-and-delete normalization."""

    base_key: str
    slug: str
    category: str
    source_group: str
    source_trust: str
    parts: tuple[ChunkPart, ...]
    total_bytes: int
    remap_directive: RemapDirective | None = None


def _remap_extra_meta(archive: ChunkedArchive) -> dict[str, Any]:
    """Return S1 remap provenance metadata when ``archive`` is covered by a ``RemapDirective``."""
    rd = archive.remap_directive
    if rd is None:
        _, rd = lookup_mirror_quarantine_or_remap(archive.base_key)
    if rd is None:
        return {}
    out: dict[str, Any] = {
        "remapped_from_r2_key": rd.remapped_from_r2_key or archive.base_key,
        "remap_reason": rd.reason or "S1 audited metadata remap",
    }
    if rd.remap_state:
        out["remap_state"] = rd.remap_state
    if rd.remap_county:
        out["remap_county"] = rd.remap_county
    if rd.remap_cycle:
        out["remap_cycle"] = rd.remap_cycle
    if rd.remap_route:
        out["remap_route"] = rd.remap_route
    return out


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and pd.isna(val):
        return ""
    s = str(val).strip()
    return "" if s.lower() in ("nan", "none", "<na>") else s


def _clean_int(val: Any) -> int:
    if val is None:
        return 0
    if isinstance(val, float) and pd.isna(val):
        return 0
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def _infer_source_trust(base_key: str, source_group: str, raw_trust: str = "") -> str:
    return infer_source_trust(
        base_key,
        existing_trust=raw_trust or None,
        source_group=source_group,
    )


def archive_slug(base_key: str, max_len: int = 56) -> str:
    """Build a deterministic, collision-free filename stem from an archive's logical R2 key."""
    parts = [p for p in base_key.strip("/").split("/") if p]
    leaf = parts[-1] if parts else "archive"
    stem = re.sub(
        r"\.(?:tar\.gz|tgz|csv\.gz|csv\.bz2|tsv\.gz|tsv\.bz2|geojson\.gz|jsonl\.gz|json\.gz|"
        r"zip|tar|csv|tsv|xlsx|xls|pdf|geojson|json|sqlite3|sqlite|db|parquet|bz2|gz)$",
        "",
        leaf,
        flags=re.IGNORECASE,
    )
    parent = parts[-2] if len(parts) >= 2 else ""
    combined = f"{parent}_{stem}" if parent and parent.lower() not in stem.lower() else stem
    digest = hashlib.sha256(base_key.encode("utf-8")).hexdigest()[:8]
    body = _slug(combined, max_len=max(max_len - 9, 12))
    return f"{body}_{digest}"


def match_rind_exclusion(key: str) -> str:
    """Return RIND exclusion code if ``key`` matches any explicitly excluded raw-only archive."""
    for code, pat in RIND_EXCLUDED_ARCHIVE_PATTERNS:
        if pat.search(key):
            return code
    return ""


def classify_chunked_archive(base_key: str, source_group: str = "") -> str:
    """Classify a logical chunked archive into one of ``ALL_CATEGORIES`` deterministically."""
    low = base_key.lower()
    leaf = low.rsplit("/", 1)[-1]
    combined = f"{low} {source_group.lower()}"

    if (
        leaf.endswith((".sqlite", ".sqlite3", ".db"))
        or "evid-db" in low
        or "evid_5min_checkins" in low
    ):
        return "sqlite"

    if leaf.endswith(".parquet"):
        return "parquet"

    if (
        leaf.endswith((".geojson", ".geojson.gz", ".gpkg", ".shp.zip", "_shp.zip"))
        or _CENSUS_CD_ZIP_RE.search(low)
        or any(
            tok in low
            for tok in (
                "voting_districts",
                "precincts_censusblocks",
                "sbe_precincts",
                "dra2020_vtd",
                "tigerweb",
                "precinct_gis",
            )
        )
    ):
        return "gis"

    if leaf.endswith(".bz2") or any(
        tok in low
        for tok in (
            "dallas_pehca",
            "citation-map",
            "list_maintenance_replication",
            "kaplan_yuan",
            "aej_app",
        )
    ):
        return "other"

    is_explicit_cvr_path = (
        "votedatabase_cvr_mirror" in low
        or "_cvr" in leaf
        or "cvr_" in leaf
        or leaf.endswith("cvr.pdf")
        or leaf.endswith("cvr.zip")
        or leaf.endswith("cvr.csv")
        or leaf.endswith("cvr.csv.gz")
    )
    if not is_explicit_cvr_path and (
        _AZ_TIER20_TAR_RE.search(low)
        or any(
            tok in combined
            for tok in (
                "canvass",
                "auditcenter",
                "_audits",
                "official_results_and_audits",
                "statement_of_vote",
                "recount",
            )
        )
    ):
        return "canvass"

    if any(
        tok in combined
        for tok in (
            "cvr",
            "votedatabase",
            "cast_vote_record",
            "ballot_verifier",
            "nevada_ca_2020_pdf",
        )
    ):
        return "cvr"

    return "other"


def _check_part_contiguity(indices: Sequence[int]) -> tuple[bool, str]:
    """Verify part indices are strictly contiguous ``0..N-1`` or ``1..N`` with no gaps."""
    if not indices:
        return False, "empty_parts"
    if len(set(indices)) != len(indices):
        return False, "duplicate_part_index"
    start = indices[0]
    if start not in (0, 1):
        return False, f"non_contiguous_start:{start}"
    expected = list(range(start, start + len(indices)))
    if list(indices) != expected:
        actual_set = set(indices)
        full_range = range(start, max(indices) + 1)
        missing = [i for i in full_range if i not in actual_set]
        return False, f"missing_part_indices:{missing[:10]}"
    return True, ""


_HARD_QUARANTINE_TOKENS: tuple[str, ...] = (
    "pii",
    "ocr",
    "empty_or_corrupt",
    "encrypted_archive",
    "duplicate_",
    "non_cvr_",
    "probe_error",
    "manual",
    "pii_found",
    "pii_review_required",
    "ocr_required",
)


_KNOWN_MANUAL_REVIEW_GATES_LOWER: dict[str, tuple[str, str, str]] = {
    k.lower(): v for k, v in KNOWN_MANUAL_REVIEW_GATES.items()
}


def _lookup_manual_review_gate(r2_key: str) -> tuple[str, str, str] | None:
    """Look up a manual-review gate with ``.partNNN`` and case-insensitive fallback."""
    return lookup_known_mirror_entry(
        r2_key, KNOWN_MANUAL_REVIEW_GATES
    ) or lookup_known_mirror_entry(r2_key.lower(), _KNOWN_MANUAL_REVIEW_GATES_LOWER)


def _is_hard_quarantine_reason(reason: str | None) -> bool:
    """Return True if a quarantine reason encodes a non-bypassable hard-block verdict."""
    low = (reason or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in _HARD_QUARANTINE_TOKENS)


def _is_extra_quarantine_bypassable(
    reason: str,
    *,
    effective_remap_dir: RemapDirective | None,
    is_la_vsap: bool,
) -> bool:
    """Return True only for exact extra_quarantine verdicts cleared by S1 or LA VSAP."""
    q_low = (reason or "").strip().lower()
    if not q_low or _is_hard_quarantine_reason(q_low):
        return False
    if effective_remap_dir is not None and q_low in {"mislabeled_state", "mislabeled_cycle"}:
        return True
    return is_la_vsap and q_low == "unmapped_vsap_codebook"


def group_and_filter_chunked_archives(
    records: Sequence[Mapping[str, Any]],
    *,
    extra_quarantine: Mapping[str, str] | None = None,
    max_archive_gib: float = DEFAULT_MAX_ARCHIVE_GIB,
    categories: Sequence[str] | None = None,
    enforce_license_gate: bool = True,
) -> tuple[list[ChunkedArchive], list[dict[str, Any]]]:
    """Group `.partNNN` catalog rows into logical archives with strict fail-closed filtering."""
    extra_q = extra_quarantine or {}
    allowed_cats = set(categories) if categories is not None else set(ALL_CATEGORIES)
    max_archive_bytes = int(float(max_archive_gib) * (1024**3))

    grouped: dict[str, list[ChunkPart]] = defaultdict(list)
    single_la_vsap_rows: dict[str, ChunkPart] = {}
    seen_keys: set[str] = set()

    for row in records:
        rk = _clean_str(row.get("r2_key"))
        if not rk:
            continue
        low = rk.lower()
        # Explicitly ignore sidecar manifests/receipts as standalone targets.
        if low.endswith((".manifest.json", ".parts.json", ".sha256.json")):
            continue
        match = PART_KEY_RE.match(rk)
        if not match:
            if _la_vsap_codebook_key_for(rk) is not None and rk not in seen_keys:
                seen_keys.add(rk)
                single_la_vsap_rows[rk] = ChunkPart(
                    r2_key=rk,
                    part_index=0,
                    sha256=_clean_str(row.get("sha256")).lower(),
                    stored_bytes=_clean_int(row.get("stored_bytes") or row.get("bytes")),
                    license_class=_clean_str(row.get("license_class")),
                    quarantine_reason=_clean_str(row.get("quarantine_reason")),
                    route=_clean_str(row.get("route")),
                    source_group=_clean_str(row.get("source_group")),
                    source_trust=_clean_str(row.get("source_trust")),
                    vendor_hint=_clean_str(row.get("vendor_hint")),
                    has_pii_columns=(
                        False
                        if (raw_pii := row.get("has_pii_columns")) is None
                        or (isinstance(raw_pii, float) and pd.isna(raw_pii))
                        or raw_pii is pd.NA
                        else bool(raw_pii)
                    ),
                    columns_json=_clean_str(row.get("columns_json")),
                    pii_columns_json=_clean_str(row.get("pii_columns_json")),
                )
            continue
        if rk in seen_keys:
            continue
        seen_keys.add(rk)
        base_key = match.group("base")
        part_num = int(match.group("num"))
        grouped[base_key].append(
            ChunkPart(
                r2_key=rk,
                part_index=part_num,
                sha256=_clean_str(row.get("sha256")).lower(),
                stored_bytes=_clean_int(row.get("stored_bytes") or row.get("bytes")),
                license_class=_clean_str(row.get("license_class")),
                quarantine_reason=_clean_str(row.get("quarantine_reason")),
                route=_clean_str(row.get("route")),
                source_group=_clean_str(row.get("source_group")),
                source_trust=_clean_str(row.get("source_trust")),
                vendor_hint=_clean_str(row.get("vendor_hint")),
                has_pii_columns=(
                    False
                    if (raw_pii := row.get("has_pii_columns")) is None
                    or (isinstance(raw_pii, float) and pd.isna(raw_pii))
                    or raw_pii is pd.NA
                    else bool(raw_pii)
                ),
                columns_json=_clean_str(row.get("columns_json")),
                pii_columns_json=_clean_str(row.get("pii_columns_json")),
            )
        )

    for la_key, la_part in single_la_vsap_rows.items():
        if la_key not in grouped:
            grouped[la_key].append(la_part)

    admitted: list[ChunkedArchive] = []
    excluded: list[dict[str, Any]] = []

    for base_key in sorted(grouped.keys()):
        parts_sorted = sorted(grouped[base_key], key=lambda p: (p.part_index, p.r2_key))
        total_bytes = sum(p.stored_bytes for p in parts_sorted)
        s_group = next((p.source_group for p in parts_sorted if p.source_group), "")
        s_trust = _infer_source_trust(
            base_key,
            s_group,
            next((p.source_trust for p in parts_sorted if p.source_trust), ""),
        )
        cat = classify_chunked_archive(base_key, s_group)

        # Fail-closed gate 1: RIND exclusion patterns (checked on base_key & every part key).
        rind_hit = match_rind_exclusion(base_key) or next(
            (
                match_rind_exclusion(p.r2_key)
                for p in parts_sorted
                if match_rind_exclusion(p.r2_key)
            ),
            "",
        )
        if rind_hit:
            excluded.append(
                {
                    "base_key": base_key,
                    "category": cat,
                    "part_count": len(parts_sorted),
                    "total_bytes": total_bytes,
                    "reason": rind_hit,
                }
            )
            continue

        # Fail-closed gate 2: License class, quarantine_reason, oracle/S1 remap & audit quarantine.
        block_reason = ""
        is_la_vsap = _la_vsap_codebook_key_for(base_key) is not None
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(base_key)
        is_non_cvr_remap = (
            cat == "cvr"
            and remap_dir is not None
            and bool(remap_dir.remap_route)
            and remap_dir.remap_route != "cvr_canonical"
        )
        effective_remap_dir = None if is_non_cvr_remap else remap_dir
        la_vsap_override = (
            is_la_vsap and q_entry is not None and q_entry[0] == "UNMAPPED_VSAP_CODEBOOK"
        )
        if (manual_gate := _lookup_manual_review_gate(base_key)) is not None:
            block_reason = manual_gate[0]
        elif q_entry is not None and not la_vsap_override:
            block_reason = q_entry[0]
        elif is_non_cvr_remap and remap_dir is not None:
            block_reason = f"remapped_non_cvr_route:{remap_dir.remap_route}"
        elif base_key in extra_q and not _is_extra_quarantine_bypassable(
            str(extra_q[base_key]),
            effective_remap_dir=effective_remap_dir,
            is_la_vsap=is_la_vsap,
        ):
            block_reason = str(extra_q[base_key])
        elif enforce_license_gate and any(
            is_license_restricted(p.license_class) for p in parts_sorted
        ):
            block_reason = PRIVATE_RESTRICTED_LICENSE
        elif (base_hard := is_path_hard_blocked(base_key, s_group)) is not None:
            block_reason = base_hard
        else:
            for part in parts_sorted:
                part_q_reason = part.quarantine_reason
                part_q_low = part_q_reason.lower()
                is_hard_part_q = _is_hard_quarantine_reason(part_q_reason)
                is_remapped_mislabel_reason = (
                    not is_hard_part_q
                    and effective_remap_dir is not None
                    and ("mislabeled" in part_q_low or "quarantine_remap" in part_q_low)
                )
                is_vsap_deferred_reason = (
                    not is_hard_part_q
                    and is_la_vsap
                    and ("vsap" in part_q_low or "unmapped_vsap_codebook" in part_q_low)
                )
                effective_q_reason = (
                    ""
                    if (is_remapped_mislabel_reason or is_vsap_deferred_reason)
                    else part_q_reason
                )
                pii_ok, pii_reason = check_catalog_record_pii_gate(
                    {
                        "r2_key": part.r2_key,
                        "source_group": part.source_group or s_group,
                        "license_class": part.license_class,
                        "quarantine_reason": effective_q_reason,
                        "has_pii_columns": part.has_pii_columns,
                        "columns_json": part.columns_json,
                        "pii_columns_json": part.pii_columns_json,
                    },
                    enforce_license_gate=enforce_license_gate,
                )
                if not pii_ok:
                    block_reason = pii_reason
                    break
                if effective_q_reason:
                    block_reason = f"quarantine_reason:{effective_q_reason}"
                    break
                if part.route.startswith("quarantine_"):
                    is_allowed_remap_route = effective_remap_dir is not None and part.route in (
                        "quarantine_mislabel",
                        "quarantine_remap_state",
                        "quarantine_remap_county",
                        "quarantine_remap_cycle",
                    )
                    is_allowed_vsap_route = is_la_vsap and part.route in (
                        "quarantine_mislabel",
                        "quarantine_defer_vsap_parser",
                    )
                    is_allowed_license_bypass = (
                        not enforce_license_gate
                        and part.route == "quarantine_pii_restricted"
                        and is_license_restricted(part.license_class)
                    )
                    if not (
                        is_allowed_remap_route or is_allowed_vsap_route or is_allowed_license_bypass
                    ):
                        block_reason = part.route
                        break
                if (part_gate := _lookup_manual_review_gate(part.r2_key)) is not None:
                    block_reason = part_gate[0]
                    break
                part_q_entry, part_remap = lookup_mirror_quarantine_or_remap(part.r2_key)
                if (
                    part_q_entry is not None
                    and part_remap is None
                    and effective_remap_dir is None
                    and not (is_la_vsap and part_q_entry[0] == "UNMAPPED_VSAP_CODEBOOK")
                ):
                    block_reason = part_q_entry[0]
                    break
                if part.r2_key in extra_q and not _is_extra_quarantine_bypassable(
                    str(extra_q[part.r2_key]),
                    effective_remap_dir=effective_remap_dir,
                    is_la_vsap=is_la_vsap,
                ):
                    block_reason = str(extra_q[part.r2_key])
                    break
        if block_reason:
            excluded.append(
                {
                    "base_key": base_key,
                    "category": cat,
                    "part_count": len(parts_sorted),
                    "total_bytes": total_bytes,
                    "reason": block_reason,
                }
            )
            continue

        # Fail-closed gate 3: Contiguous numeric part numbering (0..N-1 or 1..N).
        contig_ok, contig_reason = _check_part_contiguity([p.part_index for p in parts_sorted])
        if not contig_ok:
            excluded.append(
                {
                    "base_key": base_key,
                    "category": cat,
                    "part_count": len(parts_sorted),
                    "total_bytes": total_bytes,
                    "reason": contig_reason,
                }
            )
            continue

        # Gate 4: Category filter.
        if cat not in allowed_cats:
            excluded.append(
                {
                    "base_key": base_key,
                    "category": cat,
                    "part_count": len(parts_sorted),
                    "total_bytes": total_bytes,
                    "reason": f"category_filtered:{cat}",
                }
            )
            continue

        # Gate 5: Archive byte-size cap.
        if max_archive_bytes > 0 and total_bytes > max_archive_bytes:
            excluded.append(
                {
                    "base_key": base_key,
                    "category": cat,
                    "part_count": len(parts_sorted),
                    "total_bytes": total_bytes,
                    "reason": "exceeds_max_archive_gib",
                }
            )
            continue

        admitted.append(
            ChunkedArchive(
                base_key=base_key,
                slug=archive_slug(base_key),
                category=cat,
                source_group=s_group,
                source_trust=s_trust,
                parts=tuple(parts_sorted),
                total_bytes=total_bytes,
                remap_directive=remap_dir,
            )
        )

    return admitted, excluded


def reassemble_archive_streaming(
    archive: ChunkedArchive,
    *,
    client: R2Client,
    tmp_root: Path,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    chunk_bytes: int = 4 * 1024 * 1024,
) -> tuple[Path, str, int]:
    """Stream-download one part at a time, verify size/SHA-256, concatenate, and delete part."""
    leaf_name = Path(archive.base_key).name or "reassembled.bin"
    safe_leaf = re.sub(r"[^A-Za-z0-9._\-]+", "_", leaf_name)
    out_path = tmp_root / f"reassembled_{safe_leaf}"
    part_tmp = tmp_root / "cur_part.bin"

    full_sha = hashlib.sha256()
    total_written = 0

    with out_path.open("wb") as out_fh:
        for part in archive.parts:
            local_asset = resolve_local_asset_path(
                part.r2_key,
                eavs_data_dir=eavs_data_dir,
                corpora_root=corpora_root,
            )
            use_local = local_asset is not None and (
                part.stored_bytes <= 0 or local_asset.stat().st_size == part.stored_bytes
            )
            src_path = local_asset if use_local else part_tmp
            assert src_path is not None
            try:
                if not use_local:
                    client.download_to_file(part.r2_key, part_tmp)
                part_sha = hashlib.sha256()
                part_len = 0
                with src_path.open("rb") as in_fh:
                    while True:
                        buf = in_fh.read(chunk_bytes)
                        if not buf:
                            break
                        out_fh.write(buf)
                        full_sha.update(buf)
                        part_sha.update(buf)
                        part_len += len(buf)
                if part.stored_bytes > 0 and part_len != part.stored_bytes:
                    raise ValueError(
                        f"Part size mismatch for {part.r2_key}: "
                        f"expected {part.stored_bytes}, got {part_len}"
                    )
                if part.sha256 and HEX_SHA256_RE.match(part.sha256):
                    actual_p_sha = part_sha.hexdigest()
                    if actual_p_sha != part.sha256:
                        raise ValueError(
                            f"Part SHA-256 mismatch for {part.r2_key}: "
                            f"expected {part.sha256}, got {actual_p_sha}"
                        )
                total_written += part_len
            finally:
                if not use_local:
                    part_tmp.unlink(missing_ok=True)

    return out_path, full_sha.hexdigest(), total_written


def _write_receipt_for_existing_parquet(
    pq_path: Path,
    *,
    source_urls: Sequence[str],
    entity_grain: EntityGrain,
    raw_sha256: str | Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    silver_r2_key: str | None = None,
    adapter_id: str = "chunked",
    conservation: Mapping[str, Any] | None = None,
) -> tuple[Path, Path]:
    """Verify entity-grain PII cleanliness on schema and emit unified ``silver_receipt.v2``."""
    apply_default_file_mode(pq_path)
    pf = pq.ParquetFile(pq_path)
    col_names = list(pf.schema_arrow.names)
    assert_entity_grain_pii_clean(
        pd.DataFrame(columns=col_names),
        entity_grain=entity_grain,
        context=pq_path.name,
    )
    row_count = int(pf.metadata.num_rows)
    eff_conservation = (
        dict(conservation)
        if conservation is not None
        else {"raw_rows": row_count, "silver_rows": row_count, "bad_rows": 0}
    )
    return stamp_silver_receipt_v2(
        pq_path,
        source_urls=source_urls,
        entity_grain=entity_grain,
        raw_sha256=raw_sha256,
        extra_meta=extra_meta,
        visibility="public",
        parser_version=adapter_parser_version(adapter_id),
        adapter_id=adapter_id,
        conservation=eff_conservation,
        silver_r2_key=silver_r2_key,
    )


def _part_raw_sha_map(archive: ChunkedArchive, reassembled_sha256: str) -> dict[str, str]:
    out = {archive.base_key: reassembled_sha256}
    for part in archive.parts[:50]:
        if part.sha256:
            out[part.r2_key] = part.sha256
    return out


def _source_urls_for(archive: ChunkedArchive, bucket: str) -> list[str]:
    return [f"r2://{bucket}/{archive.base_key}"] + [
        f"r2://{bucket}/{p.r2_key}" for p in archive.parts[:50]
    ]


# ---------------------------------------------------------------------------
# Streaming text / CVR helpers
# ---------------------------------------------------------------------------


def _collapse_cvr_frames(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """Groupby-sum canonical CVR frames and enforce P0 hygiene before Parquet emission."""
    non_empty = [f for f in frames if not f.empty]
    if not non_empty:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    df = pd.concat(non_empty, ignore_index=True)
    # Enforce P0 hygiene: strip control/replacement chars, drop meta contests, force unreconciled.
    df["contest_name"] = (
        df["contest_name"].astype(str).str.replace(_CTRL_OR_REPL_RE, "", regex=True)
    )
    df["selection_name"] = (
        df["selection_name"].astype(str).str.replace(_CTRL_OR_REPL_RE, "", regex=True)
    )
    df["precinct_name"] = (
        df["precinct_name"].astype(str).str.replace(_CTRL_OR_REPL_RE, "", regex=True)
    )
    df = df.loc[~df["contest_name"].map(is_cvr_meta_column)].copy()
    if df.empty:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    df["reconciled_vs_official"] = False
    df["votes"] = pd.to_numeric(df["votes"], errors="coerce").fillna(0).astype("int64")
    df = df.loc[df["votes"] > 0]
    if df.empty:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    group_cols = [c for c in CVR_CANONICAL_COLUMNS if c != "votes"]
    return df.groupby(group_cols, dropna=False, as_index=False)["votes"].sum()


def _aggregate_cvr_delimited_stream(
    raw_fh: Any,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    jurisdiction_name: str = "",
    require_dominion: bool = False,
) -> pd.DataFrame:
    """Stream-aggregate a CSV/TSV/JSONL CVR stream without materializing the full file in RAM."""
    line_iter = _iter_text_lines_from_binary_stream(raw_fh)
    head_lines: list[str] = []
    scanned = 0
    need_lines = 8 if require_dominion else 4
    while len(head_lines) < need_lines and scanned < 64:
        try:
            ln = next(line_iter)
        except StopIteration:
            break
        scanned += 1
        if ln.strip():
            head_lines.append(ln)
    if not head_lines:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    first_stripped = head_lines[0].lstrip()
    chained = itertools.chain(head_lines, line_iter)

    if not first_stripped.startswith("{"):
        pii_hits = _text_sample_pii_columns("".join(head_lines[:20]))
        if pii_hits:
            raise ValueError(f"pii_columns_in_cvr:{','.join(pii_hits[:3])}")

    if require_dominion and sniff_cvr_vendor_and_delimiter(head_lines)[0] != "dominion_csv_4row":
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    if first_stripped.startswith("{") and any(
        tok in head_lines[0] for tok in ("_record_type", "ballotInternalUuid", "votedFor")
    ):
        return aggregate_macomb_jsonl_cvr(
            chained,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name or "Macomb County, MI",
            reconciled_vs_official=False,
        )

    if is_non_cvr_summary_or_log_csv(head_lines):
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    try:
        # aggregate_cvr_delimited_lines peeks full RFC 4180 logical rows (safe even when a
        # multiline quoted Dominion header spans 270+ physical lines like El Dorado CA!).
        return aggregate_cvr_delimited_lines(
            chained,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name,
            reconciled_vs_official=False,
        )
    except ValueError as exc:
        if is_pii_refusal_error(exc) or is_archive_safety_error(exc):
            raise
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))


def _stream_cvr_zip_path(
    zip_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    tmp_root: Path,
    jurisdiction_name: str = "",
    outer_lookups: tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]
    | None = None,
    depth: int = 0,
    max_depth: int = 3,
    skipped_members: list[dict[str, Any]] | None = None,
    member_stats: dict[str, int] | None = None,
    budget: ZipMemberBudget | None = None,
) -> pd.DataFrame:
    """Stream one CVR ZIP archive from disk (including nested ZIPs) with bounded RAM & disk.

    If the ZIP's Central Directory is intact, per-member opening/decompression errors
    (``BadZipFile``, ``zlib.error``, ``EOFError``) are recorded as ``corrupt_zip_member`` skips
    so intact sibling members still extract cleanly. Fails closed if the Central Directory
    itself is corrupt OR if corrupt members exist and 0 members succeed.
    """
    eff_budget = budget if budget is not None else ZipMemberBudget(raise_unsafe=True)
    frames: list[pd.DataFrame] = []
    xml_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    dom_raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = (
        Counter()
    )
    dom_ranks_by_contest: dict[str, set[int]] = defaultdict(set)
    dom_election_hint = ""
    dom_jur_hint = ""
    corrupt_members: list[dict[str, Any]] = []
    eligible_members = 0
    succeeded_members = 0
    nested_succeeded = False

    def _record_corrupt(mname: str, exc: BaseException | str, *, exc_type: str = "") -> bool:
        detail = redact_error(exc, max_len=80)
        prefix = exc_type or (
            type(exc).__name__ if isinstance(exc, BaseException) else "CorruptManifest"
        )
        entry = {
            "member": mname,
            "reason": f"corrupt_zip_member:{detail}",
            "error": f"{prefix}:{detail}",
        }
        seen = skipped_members if skipped_members is not None else corrupt_members
        if any(
            existing.get("member") == mname and existing.get("reason") == entry["reason"]
            for existing in seen
        ):
            return False
        corrupt_members.append(entry)
        if skipped_members is not None:
            skipped_members.append(entry)
        return True

    # Do NOT swallow BadZipFile here: a corrupt Central Directory must fail closed.
    with zipfile.ZipFile(zip_path, "r") as zf:
        manifest_skips: list[dict[str, Any]] = []
        c_map, cand_map, p_map, cg_map = _load_dominion_zip_lookups(
            zf, skipped_members=manifest_skips
        )
        for ms in manifest_skips:
            m_name = str(ms.get("member") or "")
            m_err = str(ms.get("error") or "corrupt_manifest")
            if _record_corrupt(m_name, m_err):
                eligible_members += 1
        if outer_lookups is not None:
            oc, ocand, op, ocg = outer_lookups
            c_map = {**oc, **c_map}
            cand_map = {**ocand, **cand_map}
            p_map = {**op, **p_map}
            cg_map = {**ocg, **cg_map}
        merged_lookups = (c_map, cand_map, p_map, cg_map)

        for idx, info in enumerate(zf.infolist()):
            if info.is_dir():
                continue
            name = info.filename
            nl = name.replace("\\", "/").lower()
            base = _member_basename_lower(name)
            if nl.startswith("__macosx/") or base.startswith("."):
                continue
            if detect_pii_zip_members([name]):
                continue
            if any(m in base for m in _CVR_SKIP_MEMBER_MARKERS) and not nl.endswith(".zip"):
                continue
            if is_votekit_non_cvr_member(name):
                continue

            is_nested_zip = nl.endswith(".zip") and depth < max_depth
            is_pdf_ext = nl.endswith((".pdf", ".pdf.gz", ".pdf.bz2"))
            is_supported_ext = (
                is_nested_zip
                or is_pdf_ext
                or nl.endswith((".xlsx", ".xls"))
                or nl.endswith((".xml", ".xml.gz", ".xml.bz2"))
                or nl.endswith((".jsonl", ".jsonl.gz", ".jsonl.bz2"))
                or nl.endswith((".json", ".json.gz", ".json.bz2"))
                or nl.endswith(
                    (".csv", ".tsv", ".txt", ".csv.gz", ".tsv.gz", ".csv.bz2", ".tsv.bz2")
                )
            )
            if not is_supported_ext:
                continue
            if not is_nested_zip and not is_pdf_ext:
                eligible_members += 1

            part_df: pd.DataFrame | None = None
            try:
                if is_pdf_ext:
                    if is_real_pdf_zip_member(zf, info):
                        continue
                    eligible_members += 1
                    raw_pdf = eff_budget.read(zf, info, decompress=True)
                    part_df = _aggregate_cvr_delimited_stream(
                        io.BytesIO(raw_pdf),
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=jurisdiction_name,
                        require_dominion=True,
                    )
                    if part_df is not None and not part_df.empty:
                        succeeded_members += 1
                elif is_nested_zip:
                    nested_path = tmp_root / f"nested_cvr_{depth}_{idx}.zip"
                    try:
                        cap = eff_budget.reserve(info)
                        with zf.open(info, "r") as src_fh, nested_path.open("wb") as dst_fh:
                            copy_stream_bounded(
                                src_fh, dst_fh, max_bytes=cap, context=name, raise_unsafe=True
                            )
                        part_df = _stream_cvr_zip_path(
                            nested_path,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            tmp_root=tmp_root,
                            jurisdiction_name=jurisdiction_name,
                            outer_lookups=merged_lookups,
                            depth=depth + 1,
                            max_depth=max_depth,
                            skipped_members=skipped_members,
                            member_stats=member_stats,
                            budget=eff_budget,
                        )
                    finally:
                        nested_path.unlink(missing_ok=True)
                elif nl.endswith((".xlsx", ".xls")):
                    ext = ".xlsx" if nl.endswith(".xlsx") else ".xls"
                    xls_path = tmp_root / f"cvr_member_{depth}_{idx}{ext}"
                    try:
                        cap = eff_budget.reserve(info)
                        with zf.open(info, "r") as src_fh, xls_path.open("wb") as dst_fh:
                            copy_stream_bounded(
                                src_fh, dst_fh, max_bytes=cap, context=name, raise_unsafe=True
                            )
                        if ext == ".xlsx":
                            eff_budget.charge_expansion(
                                info,
                                check_ooxml_zip_budget(xls_path, max_bytes=cap, raise_unsafe=True),
                            )
                        part_df = aggregate_ess_xlsx_cvr(
                            xls_path,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                            reconciled_vs_official=False,
                        )
                    finally:
                        xls_path.unlink(missing_ok=True)
                    if part_df is not None and not part_df.empty:
                        succeeded_members += 1
                elif nl.endswith((".xml", ".xml.gz", ".xml.bz2")):
                    raw_xml = eff_budget.read(zf, info, decompress=True, xml_cap=True)
                    prev_xml_total = xml_counts.total()
                    accumulate_nist_or_hart_xml_into(raw_xml, xml_counts)
                    if xml_counts.total() > prev_xml_total:
                        succeeded_members += 1
                    continue
                elif nl.endswith((".jsonl", ".jsonl.gz", ".jsonl.bz2")):
                    with zf.open(info, "r") as member_fh:
                        part_df = _aggregate_cvr_delimited_stream(
                            member_fh,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                        )
                    if part_df is not None and not part_df.empty:
                        succeeded_members += 1
                elif nl.endswith((".json", ".json.gz", ".json.bz2")):
                    raw_json = eff_budget.read(zf, info, decompress=True)
                    if (
                        b'"_record_type"' in raw_json[:2048]
                        or b'"ballotInternalUuid"' in raw_json[:2048]
                    ):
                        part_df = aggregate_macomb_jsonl_cvr(
                            raw_json.decode("utf-8-sig", errors="replace").splitlines(),
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                            reconciled_vs_official=False,
                        )
                        if part_df is not None and not part_df.empty:
                            succeeded_members += 1
                    else:
                        prev_dom_total = dom_raw_counts.total()
                        hint_label, hint_jur = accumulate_dominion_json_cvr_into(
                            raw_json,
                            dom_raw_counts,
                            dom_ranks_by_contest,
                            contest_lookup=c_map,
                            candidate_lookup=cand_map,
                            precinct_lookup=p_map,
                            counting_group_lookup=cg_map,
                        )
                        if not dom_election_hint and hint_label:
                            dom_election_hint = hint_label
                        if not dom_jur_hint and hint_jur:
                            dom_jur_hint = hint_jur
                        if dom_raw_counts.total() > prev_dom_total:
                            succeeded_members += 1
                        continue
                elif nl.endswith(
                    (".csv", ".tsv", ".txt", ".csv.gz", ".tsv.gz", ".csv.bz2", ".tsv.bz2")
                ):
                    with zf.open(info, "r") as member_fh:
                        part_df = _aggregate_cvr_delimited_stream(
                            member_fh,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                        )
                    if part_df is not None and not part_df.empty:
                        succeeded_members += 1
            except UnsafeElectionMember:
                raise
            except (
                zipfile.BadZipFile,
                gzip.BadGzipFile,
                CorruptCompressedStreamError,
                zlib.error,
                EOFError,
            ) as exc:
                if is_nested_zip:
                    eligible_members += 1
                _record_corrupt(name, exc)
                continue
            except Exception as exc:
                if is_archive_safety_error(exc) or (
                    isinstance(exc, ValueError) and is_pii_refusal_error(exc)
                ):
                    raise
                if skipped_members is not None:
                    skipped_members.append(
                        {"member": name, "reason": f"cvr_err:{redact_error(exc, max_len=80)}"}
                    )
                continue

            if part_df is not None and not part_df.empty:
                if is_nested_zip:
                    nested_succeeded = True
                frames.append(part_df)
                if len(frames) >= 64:
                    frames = [_collapse_cvr_frames(frames)]

    if corrupt_members and succeeded_members == 0 and not nested_succeeded:
        raise zipfile.BadZipFile(
            f"all_zip_members_corrupt:{len(corrupt_members)}/{eligible_members}"
        )

    if member_stats is not None:
        member_stats["processed_members"] = (
            int(member_stats.get("processed_members", 0)) + succeeded_members
        )
        member_stats["total_members"] = int(member_stats.get("total_members", 0)) + eligible_members
        member_stats["corrupt_members_count"] = int(
            member_stats.get("corrupt_members_count", 0)
        ) + len(corrupt_members)

    if xml_counts:
        xml_df = finalize_nist_or_hart_xml_counts(
            xml_counts,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name,
            reconciled_vs_official=False,
        )
        if not xml_df.empty:
            frames.append(xml_df)
    if dom_raw_counts:
        dom_df = finalize_dominion_json_counts(
            dom_raw_counts,
            dom_ranks_by_contest,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name or dom_jur_hint,
            election_label=dom_election_hint,
            reconciled_vs_official=False,
        )
        if not dom_df.empty:
            frames.append(dom_df)
    return _collapse_cvr_frames(frames)


def _stream_cvr_tar_path(
    tar_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    tmp_root: Path,
    jurisdiction_name: str = "",
    max_total_bytes: int = MAX_TAR_BUNDLE_TOTAL_BYTES,
    max_member_bytes: int = MAX_TAR_MEMBER_BYTES,
) -> pd.DataFrame:
    """Stream one `.tar` / `.tar.gz` CVR archive member-by-member."""
    frames: list[pd.DataFrame] = []
    c_map: dict[str, str] = {}
    cand_map: dict[str, str] = {}
    p_map: dict[str, str] = {}
    cg_map: dict[str, str] = {}
    xml_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    dom_raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = (
        Counter()
    )
    dom_ranks_by_contest: dict[str, set[int]] = defaultdict(set)
    dom_election_hint = ""
    dom_jur_hint = ""
    tar_budget = TarArchiveBudget(max_total_bytes, max_member_bytes, raise_unsafe=True)
    manifest_targets = {
        "contestmanifest.json": c_map,
        "candidatemanifest.json": cand_map,
        "precinctportionmanifest.json": p_map,
        "countinggroupmanifest.json": cg_map,
        "ballottypemanifest.json": cg_map,
    }

    def _merge_manifest(raw_m: bytes, target: dict[str, str]) -> None:
        try:
            doc = json.loads(raw_m.decode("utf-8-sig", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return
        items = doc.get("List") if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
        for it in items or ():
            if isinstance(it, dict) and it.get("Id") is not None:
                target[str(it["Id"])] = str(it.get("Description") or it.get("Name") or it["Id"])

    with tarfile.open(tar_path, "r:*") as tf:
        for idx, member in enumerate(tf):
            mbudget = tar_budget.reserve(member)
            if not member.isfile():
                continue
            nl = member.name.replace("\\", "/").lower()
            base = _member_basename_lower(member.name)
            if base.startswith(".") or detect_pii_zip_members([member.name]):
                continue
            if base in manifest_targets:
                try:
                    raw_m = tar_budget.read_member(tf, member, mbudget, decompress=False)
                    if raw_m is not None:
                        _merge_manifest(raw_m, manifest_targets[base])
                except UnsafeElectionMember:
                    raise
                except Exception:
                    continue
                continue
            if any(m in base for m in _CVR_SKIP_MEMBER_MARKERS) and not nl.endswith(".zip"):
                continue
            if is_votekit_non_cvr_member(member.name):
                continue
            ext = Path(base).suffix
            if ext in _SKIP_ARCHIVE_MEMBER_EXTS:
                continue
            if nl.endswith((".pdf", ".pdf.gz", ".pdf.bz2")):
                try:
                    raw_pdf = tar_budget.read_member(
                        tf,
                        member,
                        mbudget,
                        decompress=True,
                        sniff_head_fn=lambda head: not is_real_pdf_bytes(head),
                        sniff_bytes=PDF_SNIFF_BYTES,
                    )
                    if raw_pdf is not None and not is_pdf_magic_bytes(raw_pdf):
                        part_df = _aggregate_cvr_delimited_stream(
                            io.BytesIO(raw_pdf),
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                            require_dominion=True,
                        )
                        if not part_df.empty:
                            frames.append(part_df)
                except UnsafeElectionMember:
                    raise
                except Exception as exc:
                    if isinstance(exc, ValueError) and is_pii_refusal_error(exc):
                        raise
                continue
            if nl.endswith((".xml", ".xml.gz", ".xml.bz2")):
                try:
                    raw_xml = tar_budget.read_member(
                        tf, member, mbudget, decompress=True, xml_cap=True
                    )
                    if raw_xml is not None:
                        accumulate_nist_or_hart_xml_into(raw_xml, xml_counts)
                except UnsafeElectionMember:
                    raise
                except Exception as exc:
                    if isinstance(exc, ValueError) and is_pii_refusal_error(exc):
                        raise
                continue
            if nl.endswith((".json", ".json.gz", ".json.bz2")) and not nl.endswith(
                (".jsonl", ".jsonl.gz", ".jsonl.bz2")
            ):
                try:
                    raw_json = tar_budget.read_member(tf, member, mbudget, decompress=True)
                    if raw_json is None:
                        continue
                    if (
                        b'"_record_type"' in raw_json[:2048]
                        or b'"ballotInternalUuid"' in raw_json[:2048]
                    ):
                        part_df = aggregate_macomb_jsonl_cvr(
                            raw_json.decode("utf-8-sig", errors="replace").splitlines(),
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                            reconciled_vs_official=False,
                        )
                        if not part_df.empty:
                            frames.append(part_df)
                            if len(frames) >= 64:
                                frames = [_collapse_cvr_frames(frames)]
                    else:
                        hint_label, hint_jur = accumulate_dominion_json_cvr_into(
                            raw_json,
                            dom_raw_counts,
                            dom_ranks_by_contest,
                            contest_lookup=c_map,
                            candidate_lookup=cand_map,
                            precinct_lookup=p_map,
                            counting_group_lookup=cg_map,
                        )
                        if not dom_election_hint and hint_label:
                            dom_election_hint = hint_label
                        if not dom_jur_hint and hint_jur:
                            dom_jur_hint = hint_jur
                except UnsafeElectionMember:
                    raise
                except Exception as exc:
                    if isinstance(exc, ValueError) and is_pii_refusal_error(exc):
                        raise
                continue
            extracted = tmp_root / f"tar_cvr_{idx}{ext or '.bin'}"
            try:
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                with fh, extracted.open("wb") as out_fh:
                    copy_stream_bounded(
                        fh,
                        out_fh,
                        max_bytes=mbudget.cap,
                        context=member.name,
                        raise_unsafe=True,
                        kind="TAR",
                    )
                part_df = _parse_cvr_file_path(
                    extracted,
                    declared_name=member.name,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    tmp_root=tmp_root,
                    jurisdiction_name=jurisdiction_name,
                )
                if not part_df.empty:
                    frames.append(part_df)
                    if len(frames) >= 64:
                        frames = [_collapse_cvr_frames(frames)]
            except UnsafeElectionMember:
                raise
            except Exception as exc:
                if isinstance(exc, ValueError) and is_pii_refusal_error(exc):
                    raise
                continue
            finally:
                extracted.unlink(missing_ok=True)
    if xml_counts:
        xml_df = finalize_nist_or_hart_xml_counts(
            xml_counts,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name,
            reconciled_vs_official=False,
        )
        if not xml_df.empty:
            frames.append(xml_df)
    if dom_raw_counts:
        dom_df = finalize_dominion_json_counts(
            dom_raw_counts,
            dom_ranks_by_contest,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name or dom_jur_hint,
            election_label=dom_election_hint,
            reconciled_vs_official=False,
        )
        if not dom_df.empty:
            frames.append(dom_df)
    return _collapse_cvr_frames(frames)


def _parse_cvr_file_path(
    path: Path,
    *,
    declared_name: str,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    tmp_root: Path,
    jurisdiction_name: str = "",
    skipped_members: list[dict[str, Any]] | None = None,
    member_stats: dict[str, int] | None = None,
) -> pd.DataFrame:
    """Dispatch a single reassembled CVR file on disk by magic bytes + filename."""
    with path.open("rb") as fh:
        head = fh.read(PDF_SNIFF_BYTES)
    nl = declared_name.lower()
    if is_real_pdf_path(path):
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    if head[:4] in (b"PK\x03\x04", b"PK00") or nl.endswith(".zip"):
        is_xlsx = nl.endswith((".xlsx", ".xlsm"))
        if not is_xlsx:
            # Opens Central Directory directly (succeeds even on zeroed-prefix ZIPs like
            # Miami-Dade `.part000` where bytes 0..1.1MB are 0x00, and fails closed with
            # BadZipFile if the Central Directory itself is corrupt!).
            with zipfile.ZipFile(path, "r") as zf:
                is_xlsx = "xl/workbook.xml" in set(zf.namelist())
        if is_xlsx:
            return _collapse_cvr_frames(
                [
                    aggregate_ess_xlsx_cvr(
                        path,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=jurisdiction_name,
                        reconciled_vs_official=False,
                    )
                ]
            )
        return _stream_cvr_zip_path(
            path,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            tmp_root=tmp_root,
            jurisdiction_name=jurisdiction_name,
            skipped_members=skipped_members,
            member_stats=member_stats,
        )

    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return _collapse_cvr_frames(
            [
                aggregate_ess_xlsx_cvr(
                    path,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    reconciled_vs_official=False,
                )
            ]
        )

    if (len(head) >= 262 and head[257:262] == b"ustar") or nl.endswith((".tar", ".tar.gz", ".tgz")):
        return _stream_cvr_tar_path(
            path,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            tmp_root=tmp_root,
            jurisdiction_name=jurisdiction_name,
        )

    if nl.endswith((".xml", ".xml.gz", ".xml.bz2")) or head.lstrip().startswith(b"<"):
        raw_xml = read_bounded_path(path, max_bytes=MAX_DECOMPRESSED_XML_BYTES, raise_unsafe=True)
        return _collapse_cvr_frames(
            [
                aggregate_nist_or_hart_xml(
                    raw_xml,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    reconciled_vs_official=False,
                )
            ]
        )

    if nl.endswith((".json", ".json.gz", ".json.bz2")) and not nl.endswith(
        (".jsonl", ".jsonl.gz", ".jsonl.bz2")
    ):
        raw_json = read_bounded_path(path, raise_unsafe=True)
        if b'"_record_type"' in raw_json[:2048] or b'"ballotInternalUuid"' in raw_json[:2048]:
            return _collapse_cvr_frames(
                [
                    aggregate_macomb_jsonl_cvr(
                        raw_json.decode("utf-8-sig", errors="replace").splitlines(),
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=jurisdiction_name,
                        reconciled_vs_official=False,
                    )
                ]
            )
        return _collapse_cvr_frames(
            [
                aggregate_dominion_json_cvr(
                    raw_json,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    reconciled_vs_official=False,
                )
            ]
        )

    with path.open("rb") as raw_fh:
        return _collapse_cvr_frames(
            [
                _aggregate_cvr_delimited_stream(
                    raw_fh,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    require_dominion=nl.endswith((".pdf", ".pdf.gz", ".pdf.bz2")),
                )
            ]
        )


def extract_cvr_archive(
    archive: ChunkedArchive,
    raw_path: Path,
    raw_sha256: str,
    *,
    tmp_root: Path,
    stage_dir: Path,
    client: R2Client | None,
    bucket: str,
    upload: bool,
    keep_local: bool,
    extra_quarantine: Mapping[str, str],
    enforce_license_gate: bool = True,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
) -> dict[str, Any]:
    """Category 1 (`cvr`): stream-aggregate chunked CVR archives to `CVR_CANONICAL_COLUMNS`."""
    part_license = (
        PRIVATE_RESTRICTED_LICENSE
        if any(is_license_restricted(p.license_class) for p in archive.parts)
        else next(
            (p.license_class for p in archive.parts if p.license_class),
            "open_academic_civic",
        )
    )
    caller_remap_dir = archive.remap_directive
    _, auth_remap_dir = lookup_mirror_quarantine_or_remap(archive.base_key)
    remap_dir = caller_remap_dir if caller_remap_dir is not None else auth_remap_dir
    remap_meta = _remap_extra_meta(archive)
    codebook_key = _la_vsap_codebook_key_for(archive.base_key)

    for candidate_dir in (caller_remap_dir, auth_remap_dir):
        if (
            candidate_dir is not None
            and candidate_dir.remap_route
            and candidate_dir.remap_route != "cvr_canonical"
        ):
            raise ValueError(
                f"Refusing non-CVR remapped CVR input {archive.base_key!r}: "
                f"remap_route={candidate_dir.remap_route!r}"
            )
    if (manual_gate := _lookup_manual_review_gate(archive.base_key)) is not None:
        raise ValueError(f"Refusing manual-review gated key {archive.base_key!r}: {manual_gate[0]}")
    for part in archive.parts:
        if (part_gate := _lookup_manual_review_gate(part.r2_key)) is not None:
            raise ValueError(
                f"Refusing manual-review gated CVR part {part.r2_key!r}: {part_gate[0]}"
            )
        if _is_hard_quarantine_reason(part.quarantine_reason):
            raise ValueError(
                f"Refusing hard-blocked CVR part {part.r2_key!r}: {part.quarantine_reason}"
            )
    for q_key in (archive.base_key, *(p.r2_key for p in archive.parts)):
        if q_key in extra_quarantine and _is_hard_quarantine_reason(str(extra_quarantine[q_key])):
            raise ValueError(
                f"Refusing hard-blocked audit-quarantined CVR input {archive.base_key!r}: "
                f"{extra_quarantine[q_key]}"
            )
    assert_cvr_source_allowed(
        archive.base_key,
        license_class=part_license,
        allow_la_vsap_codebook=(codebook_key is not None),
        extra_quarantine_keys=extra_quarantine,
        enforce_license_gate=enforce_license_gate,
        source_group=archive.source_group,
    )
    for part in archive.parts:
        assert_cvr_source_allowed(
            part.r2_key,
            license_class=part.license_class or part_license,
            quarantine_reason=part.quarantine_reason,
            allow_la_vsap_codebook=(codebook_key is not None),
            extra_quarantine_keys=extra_quarantine,
            enforce_license_gate=enforce_license_gate,
            source_group=part.source_group or archive.source_group,
        )
    # Route genuine PDF-format CVRs safely to pdf_reports (never misroute disguised CSV .pdf!).
    if is_real_pdf_path(raw_path):
        sz = raw_path.stat().st_size
        if sz > MAX_PDF_CVR_BYTES:
            return {
                "base_key": archive.base_key,
                "category": "cvr",
                "status": "skipped",
                "reason": "oversized_pdf_cvr_skipped",
                "skipped_members": 0,
                "skipped_members_by_reason": {},
                "artifacts": [],
            }
        try:
            res = extract_pdf_document(
                raw_path,
                source_r2_key=archive.base_key,
                source_sha256=raw_sha256,
                source_group=archive.source_group or "chunked_cvr_pdf",
                source_trust=archive.source_trust,
                max_pages=40,
                timeout=60.0,
            )
        except Exception as exc:
            return {
                "base_key": archive.base_key,
                "category": "cvr",
                "status": "skipped",
                "reason": f"pdf_cvr_err:{redact_error(exc, max_len=90)}",
                "skipped_members": 0,
                "skipped_members_by_reason": {},
                "artifacts": [],
            }
        if res.pii_flagged:
            return {
                "base_key": archive.base_key,
                "category": "cvr",
                "status": "skipped",
                "reason": "pdf_pii_marker_blocked",
                "skipped_members": 0,
                "skipped_members_by_reason": {},
                "artifacts": [],
            }
        df_sum, df_rows = pdf_results_to_frames([res])
        out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        artifacts: list[dict[str, Any]] = []
        src_urls = _source_urls_for(archive, bucket)
        raw_shas = _part_raw_sha_map(archive, raw_sha256)

        sum_key = f"silver/v1/pdf_reports/chunk_cvr_pdf_{archive.slug}_summary.parquet"
        pq_s, rec_s = write_silver_parquet(
            df_sum,
            out_dir / f"chunk_cvr_pdf_{archive.slug}_summary.parquet",
            expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
            arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
            source_urls=src_urls,
            entity_grain="voter_aggregate",
            raw_sha256=raw_shas,
            visibility="public",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key=sum_key,
            conservation={"raw_rows": len(df_sum), "silver_rows": len(df_sum), "bad_rows": 0},
            extra_meta={
                "chunked_base_key": archive.base_key,
                "part_count": len(archive.parts),
                **remap_meta,
            },
        )
        artifacts.append(
            _upload_silver_pair(client, pq_s, rec_s, sum_key, upload=upload, keep_local=keep_local)
        )

        if not df_rows.empty:
            tbl_key = f"silver/v1/pdf_reports/chunk_cvr_pdf_{archive.slug}_tables.parquet"
            pq_t, rec_t = write_silver_parquet(
                df_rows,
                out_dir / f"chunk_cvr_pdf_{archive.slug}_tables.parquet",
                expected_columns=PDF_TABLE_ROWS_COLUMNS,
                arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
                source_urls=src_urls,
                entity_grain="voter_aggregate",
                raw_sha256=raw_shas,
                visibility="public",
                parser_version=adapter_parser_version("pdf_report"),
                adapter_id="pdf_report",
                silver_r2_key=tbl_key,
                conservation={"raw_rows": len(df_rows), "silver_rows": len(df_rows), "bad_rows": 0},
                extra_meta={
                    "chunked_base_key": archive.base_key,
                    "part_count": len(archive.parts),
                    **remap_meta,
                },
            )
            artifacts.append(
                _upload_silver_pair(
                    client, pq_t, rec_t, tbl_key, upload=upload, keep_local=keep_local
                )
            )

        return {
            "base_key": archive.base_key,
            "category": "cvr",
            "status": "processed_pdf_cvr",
            "needs_ocr": bool(res.needs_ocr),
            "skipped_members": 0,
            "skipped_members_by_reason": {},
            "artifacts": artifacts,
        }

    src_urls = _source_urls_for(archive, bucket)
    raw_shas = _part_raw_sha_map(archive, raw_sha256)
    skipped_members: list[dict[str, Any]] = []
    member_stats: dict[str, int] = {}
    vsap_meta: dict[str, Any] = {}

    if codebook_key is not None:
        # LA VSAP handler: fetch sibling CandidateCodes.csv.gz, decode CVR, attach provenance.
        local_cb = resolve_local_asset_path(
            codebook_key,
            eavs_data_dir=eavs_data_dir,
            corpora_root=corpora_root,
        )
        cb_tmp: Path | None = None
        try:
            if local_cb is not None and local_cb.is_file():
                cb_path = local_cb
            else:
                if client is None:
                    raise RuntimeError(
                        f"Missing R2Client to fetch LA VSAP sibling codebook {codebook_key!r}"
                    )
                cb_tmp = tmp_root / "la_vsap_CandidateCodes.csv.gz"
                client.download_to_file(codebook_key, cb_tmp)
                cb_path = cb_tmp
            cb_bytes = cb_path.read_bytes()
        finally:
            if cb_tmp is not None:
                cb_tmp.unlink(missing_ok=True)

        cb_sha256 = hashlib.sha256(cb_bytes).hexdigest()
        candidate_codes = load_la_vsap_candidate_codes(cb_bytes)
        if not candidate_codes:
            raise ValueError("la_vsap_empty_candidate_codes")
        df = _collapse_cvr_frames(
            [
                parse_la_vsap_cvr_bytes(
                    raw_path.read_bytes(),
                    candidate_codes,
                    source_r2_key=archive.base_key,
                    source_sha256=raw_sha256,
                    source_trust=archive.source_trust,
                    jurisdiction_name="Los Angeles County, CA",
                    reconciled_vs_official=False,
                )
            ]
        )
        raw_shas[codebook_key] = cb_sha256
        cb_url = f"r2://{bucket}/{codebook_key}"
        if cb_url not in src_urls:
            src_urls.append(cb_url)
        vsap_meta = {
            "la_vsap_codebook_r2_key": codebook_key,
            "la_vsap_codebook_sha256": cb_sha256,
            "la_vsap_codebook_entries": len(candidate_codes),
        }
    else:
        remap_jur, remap_cycle = _remapped_jurisdiction_and_cycle(remap_dir)
        jurisdiction = remap_jur or _infer_state_abbr(archive.base_key)
        df = _parse_cvr_file_path(
            raw_path,
            declared_name=archive.base_key,
            source_r2_key=archive.base_key,
            source_sha256=raw_sha256,
            source_trust=archive.source_trust,
            tmp_root=tmp_root,
            jurisdiction_name=jurisdiction,
            skipped_members=skipped_members,
            member_stats=member_stats,
        )
        if remap_dir is not None and not df.empty and (remap_jur or remap_cycle):
            df = df.copy()
            if remap_jur:
                df["jurisdiction_name"] = remap_jur
            if remap_cycle:
                df["election_label"] = remap_cycle
            df = _collapse_cvr_frames([df])

    skipped_summary = _summarize_skipped_members(skipped_members)
    corrupt_skips = [
        item
        for item in skipped_members
        if _normalize_skip_reason(item.get("reason")) == "corrupt_zip_member"
    ]
    source_gaps = _build_corrupt_zip_member_source_gaps(
        source_r2_key=archive.base_key,
        corrupt_members=corrupt_skips,
        total_members=int(member_stats.get("total_members", 0)),
        processed_members=int(member_stats.get("processed_members", 0)),
    )

    if df.empty:
        return {
            "base_key": archive.base_key,
            "category": "cvr",
            "status": "skipped",
            "reason": "empty_cvr",
            "processed_members": int(member_stats.get("processed_members", 0)),
            "skipped_members": len(skipped_members),
            "skipped_members_by_reason": skipped_summary,
            **({"source_gaps": source_gaps} if source_gaps else {}),
            "artifacts": [],
        }

    out_dir = stage_dir / "silver" / "v1" / "cvr_canonical"
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = f"chunk_cvr_{archive.slug}.parquet"
    silver_key = f"silver/v1/cvr_canonical/{fname}"
    cvr_extra_meta: dict[str, Any] = {
        "chunked_base_key": archive.base_key,
        "part_count": len(archive.parts),
        "total_votes_aggregated": int(df["votes"].sum()),
        "vendor_formats": sorted(set(df["vendor_format"].astype(str))),
        **vsap_meta,
        **remap_meta,
    }
    if skipped_members:
        cvr_extra_meta["skipped_members"] = len(skipped_members)
        cvr_extra_meta["skipped_members_by_reason"] = skipped_summary
    if source_gaps:
        cvr_extra_meta["source_gaps"] = source_gaps

    pq_path, rec_path = write_silver_parquet(
        df,
        out_dir / fname,
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=src_urls,
        entity_grain="voter_aggregate",
        raw_sha256=raw_shas,
        visibility="public",
        parser_version=adapter_parser_version("cvr_canonical"),
        adapter_id="cvr_canonical",
        silver_r2_key=silver_key,
        conservation={"raw_rows": len(df), "silver_rows": len(df), "bad_rows": 0},
        extra_meta=cvr_extra_meta,
    )
    art = _upload_silver_pair(
        client, pq_path, rec_path, silver_key, upload=upload, keep_local=keep_local
    )
    return {
        "base_key": archive.base_key,
        "category": "cvr",
        "status": "processed",
        "total_votes_aggregated": int(df["votes"].sum()),
        "processed_members": int(member_stats.get("processed_members", 0)),
        "skipped_members": len(skipped_members),
        "skipped_members_by_reason": skipped_summary,
        **({"source_gaps": source_gaps} if source_gaps else {}),
        "artifacts": [art],
    }


# ---------------------------------------------------------------------------
# Category 2: SQLite fail-closed zero-PII aggregation
# ---------------------------------------------------------------------------


def _is_sqlite_pii_col(col_name: str) -> bool:
    norm = normalize_col_name(col_name)
    if not norm:
        return True
    if detect_pii_columns([col_name], entity_grain="voter_aggregate"):
        return True
    return bool(_SQLITE_PII_COL_RE.search(norm))


def _quote_sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _pick_first_matching_col(
    safe_cols: Sequence[str],
    patterns: Sequence[str],
    *,
    exclude: Sequence[str] = (),
) -> str | None:
    excluded = set(exclude)
    normed = [(c, normalize_col_name(c)) for c in safe_cols if c not in excluded]
    for pat in patterns:
        for orig, nm in normed:
            if nm == pat:
                return orig
    for pat in patterns:
        tok_re = re.compile(rf"(?:^|_){re.escape(pat)}(?:_|$)")
        for orig, nm in normed:
            if tok_re.search(nm):
                return orig
    return None


def _build_sqlite_time_bucket_expr(
    conn: sqlite3.Connection,
    table_name: str,
    ts_col: str,
    bucket_seconds: int = 300,
) -> str:
    """Build a SQLite 5-min/15-min timestamp bucketing expression for ISO or epoch timestamps."""
    q_tbl = _quote_sql_ident(table_name)
    q_col = _quote_sql_ident(ts_col)
    samples = [
        r[0]
        for r in conn.execute(
            f"SELECT {q_col} FROM {q_tbl} WHERE {q_col} IS NOT NULL LIMIT 10"
        ).fetchall()
    ]
    numeric_samples = [v for v in samples if isinstance(v, (int, float))]
    if numeric_samples and len(numeric_samples) >= len(samples) / 2:
        med = sorted(numeric_samples)[len(numeric_samples) // 2]
        if med > 1e11:
            return (
                f"datetime(((CAST({q_col} / 1000 AS INTEGER) / {bucket_seconds}) * "
                f"{bucket_seconds}), 'unixepoch')"
            )
        return (
            f"datetime(((CAST({q_col} AS INTEGER) / {bucket_seconds}) * "
            f"{bucket_seconds}), 'unixepoch')"
        )

    # ISO-8601 (`YYYY-MM-DD HH:MM:SS` / `YYYY-MM-DDTHH:MM:SS`) with fallback for non-ISO text.
    norm_iso = f"replace(substr(CAST({q_col} AS TEXT), 1, 19), 'T', ' ')"
    return (
        f"CASE "
        f"WHEN strftime('%s', {norm_iso}) IS NOT NULL THEN "
        f"datetime(((CAST(strftime('%s', {norm_iso}) AS INTEGER) / {bucket_seconds}) * "
        f"{bucket_seconds}), 'unixepoch') "
        f"ELSE COALESCE(substr(CAST({q_col} AS TEXT), 1, 16), '') "
        f"END"
    )


def extract_sqlite_archive(
    archive: ChunkedArchive,
    raw_path: Path,
    raw_sha256: str,
    *,
    stage_dir: Path,
    client: R2Client | None,
    bucket: str,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    """Category 2 (`sqlite`): fail-closed read-only GROUP BY check-in counts + schema summary."""
    uri = f"file:{raw_path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    agg_rows: list[dict[str, Any]] = []
    schema_rows: list[dict[str, Any]] = []

    try:
        tables = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            ).fetchall()
        ]
        for tbl in tables:
            q_tbl = _quote_sql_ident(tbl)
            tbl_info = conn.execute(f"PRAGMA table_info({q_tbl})").fetchall()
            cols = [str(r[1]) for r in tbl_info]
            col_types = {str(r[1]): str(r[2] or "").upper() for r in tbl_info}
            row_count = int(conn.execute(f"SELECT COUNT(*) FROM {q_tbl}").fetchone()[0])
            safe_cols = [c for c in cols if not _is_sqlite_pii_col(c)]
            pii_excluded = len(cols) - len(safe_cols)

            county_col = _pick_first_matching_col(
                safe_cols,
                ("county", "county_code", "county_name", "cnty", "jurisdiction"),
            )
            loc_col = _pick_first_matching_col(
                safe_cols,
                (
                    "precinct",
                    "precinct_id",
                    "precinct_code",
                    "precinct_split",
                    "location",
                    "location_id",
                    "site",
                    "site_id",
                    "polling_place",
                    "ev_site",
                    "station",
                    "evid_station",
                ),
                exclude=[c for c in (county_col,) if c],
            )
            elec_col = _pick_first_matching_col(
                safe_cols,
                (
                    "election",
                    "election_id",
                    "election_date",
                    "election_code",
                    "election_name",
                    "year",
                    "cycle",
                ),
                exclude=[c for c in (county_col, loc_col) if c],
            )
            ts_col = _pick_first_matching_col(
                safe_cols,
                (
                    "checkin_time",
                    "check_in_time",
                    "timestamp",
                    "event_time",
                    "voted_at",
                    "created_at",
                    "datetime",
                    "date_time",
                    "action_time",
                    "checkin_dt",
                    "time",
                    "date",
                ),
                exclude=[c for c in (county_col, loc_col, elec_col) if c],
            )
            status_col = _pick_first_matching_col(
                safe_cols,
                (
                    "status",
                    "vote_type",
                    "voting_method",
                    "ballot_type",
                    "check_in_type",
                    "method",
                    "party",
                ),
                exclude=[c for c in (county_col, loc_col, elec_col, ts_col) if c],
            )
            used_dims = [c for c in (county_col, loc_col, elec_col, ts_col, status_col) if c]
            numeric_safe_cols = [
                c
                for c in safe_cols
                if c not in used_dims
                and any(t in col_types.get(c, "") for t in ("INT", "NUM", "REAL", "DEC", "FLOAT"))
            ]
            count_col = _pick_first_matching_col(
                numeric_safe_cols,
                ("checkin_count", "checkins", "check_ins", "n_checkins", "count", "cnt", "total"),
            )

            # Aggregate only tables with at least one safe analytical grouping dimension.
            can_aggregate = row_count > 0 and any((county_col, loc_col, elec_col, ts_col))
            if can_aggregate:
                c_expr = (
                    f"COALESCE(CAST({_quote_sql_ident(county_col)} AS TEXT), '')"
                    if county_col
                    else "''"
                )
                l_expr = (
                    f"COALESCE(CAST({_quote_sql_ident(loc_col)} AS TEXT), '')" if loc_col else "''"
                )
                e_expr = (
                    f"COALESCE(CAST({_quote_sql_ident(elec_col)} AS TEXT), '')"
                    if elec_col
                    else "''"
                )
                t_expr = (
                    _build_sqlite_time_bucket_expr(conn, tbl, ts_col, bucket_seconds=300)
                    if ts_col
                    else "''"
                )
                s_expr = (
                    f"COALESCE(CAST({_quote_sql_ident(status_col)} AS TEXT), '')"
                    if status_col
                    else "''"
                )
                metric_expr = (
                    f"COALESCE(SUM(CAST({_quote_sql_ident(count_col)} AS INTEGER)), COUNT(*))"
                    if count_col
                    else "COUNT(*)"
                )
                sql = (
                    f"SELECT {c_expr}, {l_expr}, {e_expr}, {t_expr}, {s_expr}, {metric_expr} "
                    f"FROM {q_tbl} "
                    f"GROUP BY 1, 2, 3, 4, 5"
                )
                for c_val, l_val, e_val, t_val, s_val, cnt_val in conn.execute(sql):
                    agg_rows.append(
                        {
                            "source_r2_key": archive.base_key,
                            "source_sha256": raw_sha256,
                            "source_table": tbl,
                            "county": str(c_val or ""),
                            "location_or_precinct": str(l_val or ""),
                            "election_label": str(e_val or ""),
                            "time_bucket_5min": str(t_val or ""),
                            "status_label": str(s_val or ""),
                            "checkin_count": int(cnt_val or 0),
                        }
                    )

            schema_rows.append(
                {
                    "source_r2_key": archive.base_key,
                    "source_sha256": raw_sha256,
                    "table_name": tbl,
                    "row_count": row_count,
                    "total_col_count": len(cols),
                    "safe_col_count": len(safe_cols),
                    "pii_col_excluded_count": pii_excluded,
                    "safe_columns_json": json.dumps(safe_cols),
                    "aggregated_into_silver": bool(can_aggregate),
                }
            )
    finally:
        conn.close()

    out_dir = stage_dir / "silver" / "v1" / "tabular"
    out_dir.mkdir(parents=True, exist_ok=True)
    is_fl_evid = "evid" in archive.base_key.lower()
    agg_fname = (
        "chunk_fl_evid_checkins_agg.parquet"
        if is_fl_evid
        else f"chunk_sqlite_{archive.slug}_agg.parquet"
    )
    schema_fname = (
        "chunk_fl_evid_schema_summary.parquet"
        if is_fl_evid
        else f"chunk_sqlite_{archive.slug}_schema_summary.parquet"
    )
    src_urls = _source_urls_for(archive, bucket)
    raw_shas = _part_raw_sha_map(archive, raw_sha256)
    artifacts: list[dict[str, Any]] = []

    if agg_rows:
        agg_df = pd.DataFrame(agg_rows, columns=list(SQLITE_AGG_COLUMNS))
        agg_key = f"silver/v1/tabular/{agg_fname}"
        pq_a, rec_a = write_silver_parquet(
            agg_df,
            out_dir / agg_fname,
            expected_columns=SQLITE_AGG_COLUMNS,
            arrow_schema=SQLITE_AGG_ARROW_SCHEMA,
            source_urls=src_urls,
            entity_grain="voter_aggregate",
            raw_sha256=raw_shas,
            visibility="public",
            parser_version=adapter_parser_version("chunked_sqlite"),
            adapter_id="chunked_sqlite",
            silver_r2_key=agg_key,
            conservation={"raw_rows": len(agg_df), "silver_rows": len(agg_df), "bad_rows": 0},
            extra_meta={
                "chunked_base_key": archive.base_key,
                "part_count": len(archive.parts),
                "tables_inspected": len(schema_rows),
                "total_checkins_aggregated": int(agg_df["checkin_count"].sum()),
                "pii_columns_excluded": sum(r["pii_col_excluded_count"] for r in schema_rows),
            },
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_a,
                rec_a,
                agg_key,
                upload=upload,
                keep_local=keep_local,
            )
        )

    if schema_rows:
        sch_df = pd.DataFrame(schema_rows, columns=list(SQLITE_SCHEMA_SUMMARY_COLUMNS))
        sch_key = f"silver/v1/tabular/{schema_fname}"
        pq_s, rec_s = write_silver_parquet(
            sch_df,
            out_dir / schema_fname,
            expected_columns=SQLITE_SCHEMA_SUMMARY_COLUMNS,
            arrow_schema=SQLITE_SCHEMA_SUMMARY_ARROW_SCHEMA,
            source_urls=src_urls,
            entity_grain="voter_aggregate",
            raw_sha256=raw_shas,
            visibility="public",
            parser_version=adapter_parser_version("chunked_sqlite"),
            adapter_id="chunked_sqlite",
            silver_r2_key=sch_key,
            conservation={"raw_rows": len(sch_df), "silver_rows": len(sch_df), "bad_rows": 0},
            extra_meta={
                "chunked_base_key": archive.base_key,
                "part_count": len(archive.parts),
                "tables_inspected": len(schema_rows),
            },
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_s,
                rec_s,
                sch_key,
                upload=upload,
                keep_local=keep_local,
            )
        )

    return {
        "base_key": archive.base_key,
        "category": "sqlite",
        "status": "processed" if artifacts else "skipped",
        "tables_inspected": len(schema_rows),
        "pii_columns_excluded": sum(r["pii_col_excluded_count"] for r in schema_rows),
        "skipped_members": 0,
        "skipped_members_by_reason": {},
        "artifacts": artifacts,
    }


# ---------------------------------------------------------------------------
# DuckDB streaming helpers (GIS spatial + large CSV/BZ2)
# ---------------------------------------------------------------------------


def _run_duckdb_json(sql: str, *, timeout: float = 300.0) -> list[dict[str, Any]]:
    duckdb_bin = shutil.which("duckdb")
    if not duckdb_bin:
        raise RuntimeError("duckdb CLI not found on PATH.")
    proc = subprocess.run(
        [duckdb_bin, "-no-init", "-dark-mode", "-json"],
        input=sql,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"DuckDB CLI failed (exit {proc.returncode}): {proc.stderr.strip()[:400]}"
        )
    out = (proc.stdout or "").strip()
    if not out:
        return []
    return json.loads(out)


def _sql_literal(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _duckdb_spatial_to_geojson_parquet(
    src_path: Path,
    out_parquet: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    memory_limit: str = "3GB",
    threads: int = 4,
    timeout: float = 600.0,
) -> int:
    """Stream GeoJSON/Shapefile/GPKG to canonical WGS84 GeoJSON Parquet via shared helper."""
    return duckdb_spatial_to_geojson_parquet(
        src_path,
        out_parquet,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        visibility="public",
        memory_limit=memory_limit,
        threads=threads,
        timeout=timeout,
    )


def _concat_parquet_files_streaming(
    src_parquets: Sequence[Path],
    out_parquet: Path,
) -> int:
    """Combine multiple identically-schema'd Parquets by streaming row groups (bounded RAM)."""
    return concat_parquet_files_streaming(src_parquets, out_parquet)


def _duckdb_csv_to_silver_parquet(
    csv_path: Path,
    out_parquet: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_member: str = "",
    delimiter: str = "",
    has_header: bool | None = None,
    header_override: Sequence[str] | None = None,
    skip_rows: int = 0,
    memory_limit: str = "2GB",
    threads: int = 4,
    timeout: float = 300.0,
) -> CsvStreamResult:
    """Validate zero PII/CVR columns and stream delimited text via DuckDB ``store_rejects=true``."""
    return duckdb_stream_csv_to_parquet(
        csv_path,
        out_parquet,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_member=source_member,
        delimiter=delimiter,
        has_header=has_header,
        header_override=header_override,
        skip_rows=skip_rows,
        visibility="public",
        filter_subtotals=True,
        memory_limit=memory_limit,
        threads=threads,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# Category 3: GIS (GeoJSON, Shapefile ZIP, Census CD geo2020.cd, DRA2020 VTD)
# ---------------------------------------------------------------------------


def _extract_shapefile_zip_to_geojson_parquet(
    zf: zipfile.ZipFile,
    *,
    source_r2_key: str,
    source_sha256: str,
    tmp_root: Path,
    out_parquet: Path,
) -> int:
    """Extract each `.shp` + sidecars inside ``zf`` one at a time -> DuckDB ST_Read -> Parquet."""
    names = [
        n for n in zf.namelist() if not n.endswith("/") and not n.lower().startswith("__macosx/")
    ]
    shp_members = sorted(n for n in names if n.lower().endswith(".shp"))
    if not shp_members:
        return 0

    part_pqs: list[Path] = []
    for s_idx, shp_name in enumerate(shp_members):
        shp_stem = shp_name[:-4].lower()
        layer_dir = tmp_root / f"shp_layer_{s_idx}"
        layer_dir.mkdir(parents=True, exist_ok=True)
        extracted_shp: Path | None = None
        try:
            for member in names:
                ml = member.lower()
                if ml.rsplit(".", 1)[0] == shp_stem and ml.endswith(
                    (".shp", ".dbf", ".shx", ".prj", ".cpg", ".sbn", ".sbx")
                ):
                    dest = layer_dir / Path(member).name
                    with zf.open(member, "r") as src_fh, dest.open("wb") as dst_fh:
                        shutil.copyfileobj(src_fh, dst_fh, length=4 * 1024 * 1024)
                    if ml.endswith(".shp"):
                        extracted_shp = dest
            if extracted_shp is not None:
                part_pq = tmp_root / f"shp_part_{s_idx}.parquet"
                n_rows = _duckdb_spatial_to_geojson_parquet(
                    extracted_shp,
                    part_pq,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                )
                if n_rows > 0:
                    part_pqs.append(part_pq)
        finally:
            shutil.rmtree(layer_dir, ignore_errors=True)

    if not part_pqs:
        return 0
    try:
        return _concat_parquet_files_streaming(part_pqs, out_parquet)
    finally:
        for p in part_pqs:
            p.unlink(missing_ok=True)


def extract_gis_archive(
    archive: ChunkedArchive,
    raw_path: Path,
    raw_sha256: str,
    *,
    tmp_root: Path,
    stage_dir: Path,
    client: R2Client | None,
    bucket: str,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    """Category 3 (`gis`): DuckDB ST_Read streaming GeoJSON/Shapefile + Census CD + DRA VTD."""
    low_key = archive.base_key.lower()
    src_urls = _source_urls_for(archive, bucket)
    raw_shas = _part_raw_sha_map(archive, raw_sha256)
    artifacts: list[dict[str, Any]] = []

    with raw_path.open("rb") as fh:
        head4 = fh.read(4)

    # 3a. Census 2020 CD118/CD119 ZIPs: stream ALL segments via DuckDB!
    if _CENSUS_CD_ZIP_RE.search(low_key) and head4 in (b"PK\x03\x04", b"PK00"):
        out_dir = stage_dir / "silver" / "v1" / "tabular"
        seg_results, stream_res = emit_census_cd_pl_zip_parquets(
            raw_path,
            out_dir=out_dir,
            file_prefix=f"chunk_tab_{archive.slug}",
            silver_dir_prefix="silver/v1/tabular",
            source_r2_key=archive.base_key,
            source_sha256=raw_sha256,
            source_urls=src_urls,
            raw_sha256=raw_shas,
            visibility="public",
            entity_grain="voter_aggregate",
            adapter_id="census_cd_pl_zip",
            parser_version=adapter_parser_version("census_cd_pl_zip"),
            extra_meta_base={
                "chunked_base_key": archive.base_key,
                "part_count": len(archive.parts),
            },
        )
        for pq_p, rec_p, silver_key, _item in seg_results:
            artifacts.append(
                _upload_silver_pair(
                    client, pq_p, rec_p, silver_key, upload=upload, keep_local=keep_local
                )
            )
        census_skipped = stream_res.get("skipped_members") or []
        return {
            "base_key": archive.base_key,
            "category": "gis",
            "status": "processed" if artifacts else "skipped",
            "archive_members_total": int(stream_res["archive_members_total"]),
            "archive_members_ingested": int(stream_res["archive_members_ingested"]),
            "archive_members_skipped": int(stream_res["archive_members_skipped"]),
            "skipped_members": int(stream_res["archive_members_skipped"]),
            "skipped_members_by_reason": _summarize_skipped_members(census_skipped),
            "member_conservation_ok": bool(stream_res["member_conservation_ok"]),
            "detected_encodings": sorted(
                {
                    str(o.get("detected_encoding") or "")
                    for o in stream_res["outputs"]
                    if o.get("detected_encoding")
                }
            ),
            "artifacts": artifacts,
        }

    # 3b. ZIP GIS archive (Shapefile ZIPs like SBE_PRECINCTS/tigerweb, or DRA2020 VTD ZIP)
    if _is_zip_archive_path(raw_path, archive.base_key, head4):
        geo_out_dir = stage_dir / "silver" / "v1" / "geojson"
        tab_out_dir = stage_dir / "silver" / "v1" / "tabular"
        geo_out_dir.mkdir(parents=True, exist_ok=True)
        tab_out_dir.mkdir(parents=True, exist_ok=True)

        geo_part_pqs: list[Path] = []
        tab_frames: list[pd.DataFrame] = []
        skipped_members: list[dict[str, Any]] = []

        with zipfile.ZipFile(raw_path, "r") as zf:
            names = [
                n
                for n in zf.namelist()
                if not n.endswith("/") and not n.lower().startswith("__macosx/")
            ]
            # Handle any `.shp` layers first via DuckDB ST_Read.
            if any(n.lower().endswith(".shp") for n in names):
                shp_pq = tmp_root / "all_shp.parquet"
                n_shp = _extract_shapefile_zip_to_geojson_parquet(
                    zf,
                    source_r2_key=archive.base_key,
                    source_sha256=raw_sha256,
                    tmp_root=tmp_root,
                    out_parquet=shp_pq,
                )
                if n_shp > 0:
                    geo_part_pqs.append(shp_pq)

            # Handle `.geojson` / `.json` / `.csv` / `.tsv` members (e.g., dra2020_vtd_data.zip).
            for idx, info in enumerate(zf.infolist()):
                if info.is_dir():
                    continue
                mname = info.filename
                ml = mname.lower()
                base = ml.rsplit("/", 1)[-1]
                if ml.startswith("__macosx/") or base.startswith("."):
                    continue
                if detect_pii_zip_members([mname]):
                    skipped_members.append({"member": mname, "reason": "member_pii_filename"})
                    continue
                if ml.endswith((".geojson", ".geojson.gz")):
                    ext = ".geojson.gz" if ml.endswith(".geojson.gz") else ".geojson"
                    mem_path = tmp_root / f"gis_mem_{idx}{ext}"
                    unpacked_gj = tmp_root / f"gis_mem_{idx}_unpacked.geojson"
                    try:
                        with zf.open(info, "r") as src_fh, mem_path.open("wb") as dst_fh:
                            shutil.copyfileobj(src_fh, dst_fh, length=4 * 1024 * 1024)
                        target_gj = mem_path
                        if ext == ".geojson.gz":
                            with (
                                gzip.open(mem_path, "rb") as gz_in,
                                unpacked_gj.open("wb") as gz_out,
                            ):
                                shutil.copyfileobj(gz_in, gz_out, length=4 * 1024 * 1024)
                            mem_path.unlink(missing_ok=True)
                            target_gj = unpacked_gj
                        part_pq = tmp_root / f"gis_gj_{idx}.parquet"
                        n_rows = _duckdb_spatial_to_geojson_parquet(
                            target_gj,
                            part_pq,
                            source_r2_key=archive.base_key,
                            source_sha256=raw_sha256,
                        )
                        if n_rows > 0:
                            geo_part_pqs.append(part_pq)
                    except Exception as exc:
                        skipped_members.append(
                            {"member": mname, "reason": f"gis_err:{redact_error(exc, max_len=80)}"}
                        )
                    finally:
                        mem_path.unlink(missing_ok=True)
                        unpacked_gj.unlink(missing_ok=True)
                elif ml.endswith(".json"):
                    if info.file_size > MAX_DRA_BLOB_BYTES:
                        skipped_members.append({"member": mname, "reason": "oversized_block_blob"})
                        continue
                    # Peek to check if it is a GeoJSON FeatureCollection.
                    with zf.open(info, "r") as peek_fh:
                        head_b = peek_fh.read(2048)
                    if b'"FeatureCollection"' in head_b:
                        mem_path = tmp_root / f"gis_json_{idx}.geojson"
                        try:
                            with zf.open(info, "r") as src_fh, mem_path.open("wb") as dst_fh:
                                shutil.copyfileobj(src_fh, dst_fh, length=4 * 1024 * 1024)
                            part_pq = tmp_root / f"gis_json_{idx}.parquet"
                            n_rows = _duckdb_spatial_to_geojson_parquet(
                                mem_path,
                                part_pq,
                                source_r2_key=archive.base_key,
                                source_sha256=raw_sha256,
                            )
                            if n_rows > 0:
                                geo_part_pqs.append(part_pq)
                        except Exception as exc:
                            skipped_members.append(
                                {
                                    "member": mname,
                                    "reason": f"gis_err:{redact_error(exc, max_len=80)}",
                                }
                            )
                        finally:
                            mem_path.unlink(missing_ok=True)
                elif ml.endswith((".csv", ".tsv")):
                    if info.file_size > MAX_DRA_BLOB_BYTES:
                        skipped_members.append({"member": mname, "reason": "oversized_block_blob"})
                        continue
                    try:
                        raw_csv = read_bounded_zip_member(
                            zf, info, limit=MAX_DRA_BLOB_BYTES, decompress=False
                        )
                        df = _read_delimited_bytes(raw_csv, delimiter="", header_row_index=0)
                        df = _coerce_frame_to_arrow_strings(df)
                        if df.empty or detect_pii_columns(
                            list(df.columns), entity_grain="voter_aggregate"
                        ):
                            continue
                        df, _ = drop_subtotal_rows(df)
                        if not df.empty:
                            df["_source_r2_key"] = archive.base_key
                            df["_source_sha256"] = raw_sha256
                            df["_source_member"] = mname
                            tab_frames.append(df)
                    except Exception as exc:
                        if is_archive_safety_error(exc):
                            raise
                        skipped_members.append(
                            {"member": mname, "reason": f"csv_err:{redact_error(exc, max_len=80)}"}
                        )

        skipped_summary = _summarize_skipped_members(skipped_members)
        if geo_part_pqs:
            gis_fname = f"chunk_gis_{archive.slug}.parquet"
            gis_pq = geo_out_dir / gis_fname
            try:
                _concat_parquet_files_streaming(geo_part_pqs, gis_pq)
            finally:
                for p in geo_part_pqs:
                    p.unlink(missing_ok=True)
            gis_key = f"silver/v1/geojson/{gis_fname}"
            pq_g, rec_g = _write_receipt_for_existing_parquet(
                gis_pq,
                source_urls=src_urls,
                entity_grain="public_facility",
                raw_sha256=raw_shas,
                silver_r2_key=gis_key,
                adapter_id="chunked_gis",
                extra_meta={
                    "chunked_base_key": archive.base_key,
                    "part_count": len(archive.parts),
                    "skipped_members": len(skipped_members),
                    "skipped_members_by_reason": skipped_summary,
                    **_remap_extra_meta(archive),
                },
            )
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_g,
                    rec_g,
                    gis_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )

        if tab_frames:
            combined = _coerce_frame_to_arrow_strings(
                pd.concat(tab_frames, ignore_index=True, sort=False)
            )
            prov_excl = [
                c
                for c in combined.columns
                if str(c).startswith("_source_")
                or str(c) in _PROVENANCE_COLS
                or str(c) in _PROVENANCE_NULL_EXCLUDE_COLS
            ]
            combined = normalize_empty_strings_to_null(combined, exclude_cols=prov_excl)
            tab_fname = f"chunk_tab_{archive.slug}.parquet"
            tab_key = f"silver/v1/tabular/{tab_fname}"
            pq_t, rec_t = write_parquet_with_receipt(
                combined,
                tab_out_dir / tab_fname,
                source_urls=src_urls,
                entity_grain="voter_aggregate",
                tier="C",
                raw_sha256=raw_shas,
                visibility="public",
                parser_version=adapter_parser_version("chunked_tabular"),
                adapter_id="chunked_tabular",
                silver_r2_key=tab_key,
                conservation={
                    "raw_rows": len(combined),
                    "silver_rows": len(combined),
                    "bad_rows": 0,
                },
                extra_meta={
                    "chunked_base_key": archive.base_key,
                    "part_count": len(archive.parts),
                    "skipped_members": len(skipped_members),
                    "skipped_members_by_reason": skipped_summary,
                    **_remap_extra_meta(archive),
                },
            )
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_t,
                    rec_t,
                    tab_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )

        return {
            "base_key": archive.base_key,
            "category": "gis",
            "status": "processed" if artifacts else "skipped",
            "skipped_members": len(skipped_members),
            "skipped_members_by_reason": skipped_summary,
            "artifacts": artifacts,
        }

    # 3c. Standalone GeoJSON (incl. 1.88 GiB `co_voting_districts_v1.geojson` or `.geojson.gz`)
    unpacked_path = tmp_root / "unpacked_layer.geojson"
    target_src = raw_path
    try:
        if head4[:2] == b"\x1f\x8b":
            with gzip.open(raw_path, "rb") as gz_in, unpacked_path.open("wb") as gz_out:
                shutil.copyfileobj(gz_in, gz_out, length=4 * 1024 * 1024)
            target_src = unpacked_path
        elif not raw_path.name.lower().endswith((".geojson", ".json", ".gpkg", ".shp")):
            # Ensure GDAL recognizes GeoJSON files regardless of filename suffix.
            target_src = tmp_root / "layer.geojson"
            os.link(raw_path, target_src)

        geo_out_dir = stage_dir / "silver" / "v1" / "geojson"
        geo_out_dir.mkdir(parents=True, exist_ok=True)
        gis_fname = f"chunk_gis_{archive.slug}.parquet"
        gis_pq = geo_out_dir / gis_fname
        n_rows = _duckdb_spatial_to_geojson_parquet(
            target_src,
            gis_pq,
            source_r2_key=archive.base_key,
            source_sha256=raw_sha256,
        )
        if n_rows > 0:
            gis_key = f"silver/v1/geojson/{gis_fname}"
            pq_g, rec_g = _write_receipt_for_existing_parquet(
                gis_pq,
                source_urls=src_urls,
                entity_grain="public_facility",
                raw_sha256=raw_shas,
                silver_r2_key=gis_key,
                adapter_id="chunked_gis",
                extra_meta={
                    "chunked_base_key": archive.base_key,
                    "part_count": len(archive.parts),
                    "extractor": "duckdb_st_read",
                    **_remap_extra_meta(archive),
                },
            )
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_g,
                    rec_g,
                    gis_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )
    finally:
        unpacked_path.unlink(missing_ok=True)
        if target_src != raw_path:
            target_src.unlink(missing_ok=True)

    return {
        "base_key": archive.base_key,
        "category": "gis",
        "status": "processed" if artifacts else "skipped",
        "skipped_members": 0,
        "skipped_members_by_reason": {},
        "artifacts": artifacts,
    }


# ---------------------------------------------------------------------------
# Shared archive-member streamer for Category 4 (canvass) & Category 6 (other)
# ---------------------------------------------------------------------------


def _member_looks_like_cvr(member_name: str, sample_text: str) -> bool:
    if is_non_cvr_summary_or_log_csv(sample_text.splitlines(keepends=True)):
        return False
    _, _, hdr_span, cols, vendor = sniff_csv_header_and_dialect(sample_text)
    norm_set = {normalize_col_name(c) for c in cols}
    if is_rla_audit_report(cols, source_name=member_name):
        return False
    if hdr_span >= 3 or vendor in ("dominion_csv_4row", "ess_cvr_csv", "dominion_csv_flat"):
        return True
    if (norm_set & _FORBIDDEN_TABULAR_CVR_COLS) or (
        "ballot_id" in norm_set and (norm_set & _BALLOT_ID_COOCCUR_COLS)
    ):
        return True
    ml = member_name.lower()
    if any(tok in ml for tok in ("_cvr", "cvr_", "cast_vote_record", "castvoterecord")):
        return True
    return False


def _iter_archive_members(
    archive_path: Path,
    *,
    tmp_root: Path,
    prefix: str = "mem",
    skipped_members: list[dict[str, Any]] | None = None,
    declared_name: str = "",
) -> Iterator[tuple[str, Path]]:
    """Yield ``(member_name, extracted_temp_path)`` one member at a time, cleaning up each.

    After opening an intact ZIP Central Directory, per-member opening/decompression errors
    (``BadZipFile``, ``zlib.error``, ``EOFError``) are recorded as ``corrupt_zip_member`` and
    skipped so intact sibling members still extract cleanly. Fails closed if the Central
    Directory itself is corrupt OR if corrupt members exist and 0 members succeed.
    """
    with archive_path.open("rb") as fh:
        head = fh.read(512)

    eff_name = declared_name or archive_path.name
    if _is_zip_archive_path(archive_path, eff_name, head) or eff_name.lower().endswith(".zip"):
        corrupt_count = 0
        yielded_count = 0
        with zipfile.ZipFile(archive_path, "r") as zf:
            for idx, info in enumerate(zf.infolist()):
                if info.is_dir():
                    continue
                mname = info.filename
                ml = mname.lower()
                base = ml.rsplit("/", 1)[-1]
                if (
                    ml.startswith("__macosx/")
                    or "/.git/" in ml
                    or ml.startswith(".git/")
                    or base.startswith(".")
                ):
                    continue
                ext = Path(base).suffix
                if ext in _SKIP_ARCHIVE_MEMBER_EXTS:
                    continue
                dest = tmp_root / f"{prefix}_z_{idx}{ext or '.bin'}"
                try:
                    try:
                        with zf.open(info, "r") as src_fh, dest.open("wb") as dst_fh:
                            shutil.copyfileobj(src_fh, dst_fh, length=4 * 1024 * 1024)
                    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
                        corrupt_count += 1
                        detail = redact_error(exc, max_len=80)
                        if skipped_members is not None:
                            skipped_members.append(
                                {
                                    "member": mname,
                                    "reason": f"corrupt_zip_member:{detail}",
                                    "error": f"{type(exc).__name__}:{detail}",
                                }
                            )
                        continue
                    yielded_count += 1
                    yield mname, dest
                finally:
                    dest.unlink(missing_ok=True)
        if corrupt_count > 0 and yielded_count == 0:
            raise zipfile.BadZipFile(f"all_zip_members_corrupt:{corrupt_count}")
        return

    with tarfile.open(archive_path, "r:*") as tf:
        for idx, member in enumerate(tf):
            if not member.isfile():
                continue
            mname = member.name
            ml = mname.lower()
            base = ml.rsplit("/", 1)[-1]
            if (
                ml.startswith("__macosx/")
                or "/.git/" in ml
                or ml.startswith(".git/")
                or base.startswith(".")
            ):
                continue
            ext = Path(base).suffix
            if ext in _SKIP_ARCHIVE_MEMBER_EXTS:
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue
            dest = tmp_root / f"{prefix}_t_{idx}{ext or '.bin'}"
            try:
                with dest.open("wb") as dst_fh:
                    shutil.copyfileobj(fh, dst_fh, length=4 * 1024 * 1024)
                yield mname, dest
            finally:
                dest.unlink(missing_ok=True)


def _process_mixed_archive_members(
    archive: ChunkedArchive,
    raw_path: Path,
    raw_sha256: str,
    *,
    tab_prefix: str,
    cvr_prefix: str,
    gis_prefix: str,
    pdf_prefix: str | None,
    pdf_accumulator: list[PdfExtractionResult] | None,
    tmp_root: Path,
    stage_dir: Path,
    client: R2Client | None,
    bucket: str,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    """Stream `.tar`/`.tar.gz`/`.zip` members into tabular, CVR, GIS, and PDF Silver outputs."""
    src_urls = _source_urls_for(archive, bucket)
    raw_shas = _part_raw_sha_map(archive, raw_sha256)

    tab_clusters: dict[str, list[pd.DataFrame]] = defaultdict(list)
    large_tab_artifacts: list[dict[str, Any]] = []
    cvr_frames: list[pd.DataFrame] = []
    gis_part_pqs: list[Path] = []
    local_pdfs: list[PdfExtractionResult] = []
    skipped_members: list[dict[str, Any]] = []
    processed_members = 0

    def _handle_one_member(mname: str, mpath: Path, depth: int = 0) -> None:
        nonlocal processed_members
        ml = mname.lower()
        if detect_pii_zip_members([mname]):
            skipped_members.append({"member": mname, "reason": "member_pii_filename"})
            return

        with mpath.open("rb") as mf:
            mhead = mf.read(16)

        # Nested ZIP (up to depth 2)
        if _is_zip_archive_path(mpath, mname, mhead) and ml.endswith(".zip") and depth < 2:
            for sub_name, sub_path in _iter_archive_members(
                mpath,
                tmp_root=tmp_root,
                prefix=f"nest_{depth}",
                skipped_members=skipped_members,
                declared_name=mname,
            ):
                _handle_one_member(f"{mname}::{sub_name}", sub_path, depth=depth + 1)
            return

        # PDF member
        if mhead[:4] == b"%PDF" or ml.endswith(".pdf"):
            try:
                msha = file_sha256(mpath)
                res = extract_pdf_document(
                    mpath,
                    source_r2_key=f"{archive.base_key}::{mname}",
                    source_sha256=msha,
                    source_group=archive.source_group or archive.category,
                    source_trust=archive.source_trust,
                    max_pages=80,
                    timeout=45.0,
                )
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"pdf_err:{redact_error(exc, max_len=80)}"}
                )
                return
            if res.pii_flagged:
                skipped_members.append({"member": mname, "reason": "pdf_pii_marker_blocked"})
                return
            if pdf_accumulator is not None:
                pdf_accumulator.append(res)
            else:
                local_pdfs.append(res)
            processed_members += 1
            return

        # GeoJSON member
        if ml.endswith(".geojson"):
            part_pq = tmp_root / f"mix_gis_{processed_members}.parquet"
            try:
                n_rows = _duckdb_spatial_to_geojson_parquet(
                    mpath,
                    part_pq,
                    source_r2_key=archive.base_key,
                    source_sha256=raw_sha256,
                )
                if n_rows > 0:
                    gis_part_pqs.append(part_pq)
                    processed_members += 1
            except Exception as exc:
                part_pq.unlink(missing_ok=True)
                skipped_members.append(
                    {"member": mname, "reason": f"gis_err:{redact_error(exc, max_len=80)}"}
                )
            return

        # Excel member (.xlsx / .xls)
        if ml.endswith((".xlsx", ".xls")) or mhead[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            try:
                tried_xlsx_cvr = False
                if not is_rla_audit_report((), source_name=ml) and any(
                    tok in ml for tok in ("_cvr", "cvr_", "cast_vote_record")
                ):
                    tried_xlsx_cvr = True
                    cdf = aggregate_ess_xlsx_cvr(
                        mpath,
                        source_r2_key=archive.base_key,
                        source_sha256=raw_sha256,
                        source_trust=archive.source_trust,
                        reconciled_vs_official=False,
                    )
                    if not cdf.empty:
                        cvr_frames.append(cdf)
                        processed_members += 1
                        return
                sheets = read_excel_workbook_calamine(mpath)
                for sname, sdf in sheets.items():
                    if sdf.empty:
                        continue
                    sdf = _coerce_frame_to_arrow_strings(sdf)
                    col_set = set(sdf.columns)
                    is_rla_sheet = is_rla_audit_report(list(sdf.columns), source_name=ml)
                    if is_rla_sheet:
                        sdf = strip_rla_ballot_serial_cols(sdf)
                        col_set = set(sdf.columns)
                        if (col_set & _FORBIDDEN_TABULAR_CVR_COLS) or (
                            "ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS)
                        ):
                            skipped_members.append(
                                {"member": f"{mname}:{sname}", "reason": "rla_forbidden_cvr_col"}
                            )
                            continue
                    elif (
                        (col_set & _FORBIDDEN_TABULAR_CVR_COLS)
                        or ("ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS))
                        or _has_shifted_cvr_header(sdf)
                    ):
                        if tried_xlsx_cvr:
                            skipped_members.append(
                                {
                                    "member": f"{mname}:{sname}",
                                    "reason": "cvr_xlsx_empty_forbidden_col",
                                }
                            )
                            continue
                        cdf = aggregate_ess_xlsx_cvr(
                            mpath,
                            source_r2_key=archive.base_key,
                            source_sha256=raw_sha256,
                            source_trust=archive.source_trust,
                            reconciled_vs_official=False,
                        )
                        if not cdf.empty:
                            cvr_frames.append(cdf)
                            processed_members += 1
                        return
                    data_cols_sheet = [
                        c
                        for c in sdf.columns
                        if not str(c).startswith("_source_") and c not in _PROVENANCE_COLS
                    ]
                    row0_vals = (
                        sdf[data_cols_sheet].iloc[0].tolist()
                        if (not sdf.empty and data_cols_sheet)
                        else None
                    )
                    no_data_cols = [
                        c for c in data_cols_sheet if _NO_DATA_HEADER_RE.match(str(c).strip())
                    ]
                    if (
                        any(is_suspect_header_token(c) for c in data_cols_sheet)
                        or len(no_data_cols) >= 2
                        or detect_row0_header_inversion(data_cols_sheet, row0_vals)
                    ):
                        skipped_members.append(
                            {
                                "member": f"{mname}:{sname}",
                                "reason": "non_cvr_summary_banner_sheet",
                            }
                        )
                        continue
                    if tried_xlsx_cvr and not is_rla_sheet:
                        is_all_synth = bool(data_cols_sheet) and all(
                            _SYNTH_HEADER_RE.match(str(c).strip()) for c in data_cols_sheet
                        )
                        head_rows_mat = (
                            [[str(c) for c in data_cols_sheet]]
                            + [
                                [str(v or "") for v in r]
                                for r in sdf[data_cols_sheet]
                                .head(5)
                                .itertuples(index=False, name=None)
                            ]
                            if data_cols_sheet
                            else []
                        )
                        body_rows_mat = head_rows_mat[1:]
                        if (
                            is_all_synth
                            or (
                                len(head_rows_mat) >= 2
                                and is_unlabeled_binary_cvr_rows(head_rows_mat)
                            )
                            or (
                                len(body_rows_mat) >= 2
                                and is_unlabeled_binary_cvr_rows(body_rows_mat)
                            )
                            or is_headerless_first_row(data_cols_sheet, row1=row0_vals)
                        ):
                            skipped_members.append(
                                {
                                    "member": f"{mname}:{sname}",
                                    "reason": "unlabeled_binary_cvr_blocked",
                                }
                            )
                            continue
                    if detect_pii_columns(list(sdf.columns), entity_grain="voter_aggregate"):
                        skipped_members.append({"member": f"{mname}:{sname}", "reason": "pii_col"})
                        continue
                    sdf, _ = drop_subtotal_rows(sdf)
                    if sdf.empty:
                        continue
                    sdf["_source_r2_key"] = archive.base_key
                    sdf["_source_sha256"] = raw_sha256
                    sdf["_source_member"] = f"{mname}::{sname}"
                    sig = canonical_header_sig(
                        [c for c in sdf.columns if not c.startswith("_source_")]
                    )
                    tab_clusters[sig or "misc"].append(sdf)
                    processed_members += 1
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"xls_err:{redact_error(exc, max_len=80)}"}
                )
            return

        # Delimited CSV / TSV / TXT member
        if ml.endswith((".csv", ".tsv", ".txt", ".csv.gz", ".tsv.gz", ".csv.bz2", ".tsv.bz2")):
            base_ml = ml.rsplit("/", 1)[-1]
            if any(m in base_ml for m in _CVR_SKIP_MEMBER_MARKERS) or base_ml.endswith("sums.txt"):
                skipped_members.append({"member": mname, "reason": "skip_marker_member"})
                return
            try:
                sz = mpath.stat().st_size
                head_raw = read_decompressed_head(mpath, 16_384)
                if ml.endswith(".txt") and not _looks_like_delimited_text_bytes(head_raw):
                    skipped_members.append({"member": mname, "reason": "non_tabular_text_member"})
                    return
                enc = _detect_stream_encoding_and_validate(head_raw)
                head_txt = head_raw.decode(enc, errors="replace")
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"text_err:{redact_error(exc, max_len=80)}"}
                )
                return

            if not is_rla_audit_report((), source_name=ml) and _member_looks_like_cvr(
                mname, head_txt
            ):
                try:
                    with mpath.open("rb") as cfh:
                        cdf = _aggregate_cvr_delimited_stream(
                            cfh,
                            source_r2_key=archive.base_key,
                            source_sha256=raw_sha256,
                            source_trust=archive.source_trust,
                        )
                    if not cdf.empty:
                        cvr_frames.append(cdf)
                        if len(cvr_frames) >= 32:
                            cvr_frames[:] = [_collapse_cvr_frames(cvr_frames)]
                        processed_members += 1
                except Exception as exc:
                    skipped_members.append(
                        {"member": mname, "reason": f"cvr_err:{redact_error(exc, max_len=80)}"}
                    )
                return

            # Stream large CSV members (> 64 MiB) via DuckDB directly to Parquet to bound RAM!
            if sz > DUCKDB_CSV_THRESHOLD_BYTES:
                delim, hdr_idx, _, _, _ = sniff_csv_header_and_dialect(head_txt)
                out_dir = stage_dir / "silver" / "v1" / "tabular"
                out_dir.mkdir(parents=True, exist_ok=True)
                mslug = _slug(Path(mname).stem, max_len=24)
                mhash = hashlib.sha256(mname.encode("utf-8")).hexdigest()[:6]
                fname = f"{tab_prefix}_{archive.slug}__{mslug}_{mhash}.parquet"
                out_pq = out_dir / fname
                try:
                    csv_res = _duckdb_csv_to_silver_parquet(
                        mpath,
                        out_pq,
                        source_r2_key=archive.base_key,
                        source_sha256=raw_sha256,
                        source_member=mname,
                        delimiter=delim,
                        has_header=None,
                        skip_rows=0,
                    )
                    if csv_res.silver_rows > 0:
                        tab_key = f"silver/v1/tabular/{fname}"
                        pq_p, rec_p = _write_receipt_for_existing_parquet(
                            out_pq,
                            source_urls=src_urls,
                            entity_grain="voter_aggregate",
                            raw_sha256=raw_shas,
                            silver_r2_key=tab_key,
                            adapter_id="chunked_tabular",
                            conservation=csv_res.to_conservation_dict(),
                            extra_meta={
                                "chunked_base_key": archive.base_key,
                                "source_member": mname,
                                **_remap_extra_meta(archive),
                            },
                        )
                        large_tab_artifacts.append(
                            _upload_silver_pair(
                                client,
                                pq_p,
                                rec_p,
                                tab_key,
                                upload=upload,
                                keep_local=keep_local,
                            )
                        )
                        processed_members += 1
                except Exception as exc:
                    out_pq.unlink(missing_ok=True)
                    skipped_members.append(
                        {"member": mname, "reason": f"csv_err:{redact_error(exc, max_len=80)}"}
                    )
                return

            try:
                df = _read_delimited_bytes(mpath.read_bytes(), delimiter="", header_row_index=0)
                if df.empty:
                    return
                df = _coerce_frame_to_arrow_strings(df)
                col_set = set(df.columns)
                if is_rla_audit_report(list(df.columns), source_name=ml):
                    df = strip_rla_ballot_serial_cols(df)
                    col_set = set(df.columns)
                    if (col_set & _FORBIDDEN_TABULAR_CVR_COLS) or (
                        "ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS)
                    ):
                        skipped_members.append({"member": mname, "reason": "rla_forbidden_cvr_col"})
                        return
                elif (
                    (col_set & _FORBIDDEN_TABULAR_CVR_COLS)
                    or ("ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS))
                    or _has_shifted_cvr_header(df)
                ):
                    with mpath.open("rb") as cfh:
                        cdf = _aggregate_cvr_delimited_stream(
                            cfh,
                            source_r2_key=archive.base_key,
                            source_sha256=raw_sha256,
                            source_trust=archive.source_trust,
                        )
                    if not cdf.empty:
                        cvr_frames.append(cdf)
                        processed_members += 1
                    return
                if detect_pii_columns(list(df.columns), entity_grain="voter_aggregate"):
                    skipped_members.append({"member": mname, "reason": "pii_col_gate"})
                    return
                df, _ = drop_subtotal_rows(df)
                if df.empty:
                    return
                df["_source_r2_key"] = archive.base_key
                df["_source_sha256"] = raw_sha256
                df["_source_member"] = mname
                sig = canonical_header_sig(
                    [
                        c
                        for c in df.columns
                        if not c.startswith("_source_") and c not in _PROVENANCE_COLS
                    ]
                )
                tab_clusters[sig or "misc"].append(df)
                processed_members += 1
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"csv_err:{redact_error(exc, max_len=80)}"}
                )

    for mname, mpath in _iter_archive_members(
        raw_path,
        tmp_root=tmp_root,
        prefix="arch",
        skipped_members=skipped_members,
        declared_name=archive.base_key,
    ):
        _handle_one_member(mname, mpath)

    remap_meta = _remap_extra_meta(archive)
    skipped_summary = _summarize_skipped_members(skipped_members)
    corrupt_skips = [
        item
        for item in skipped_members
        if _normalize_skip_reason(item.get("reason")) == "corrupt_zip_member"
    ]
    source_gaps = _build_corrupt_zip_member_source_gaps(
        source_r2_key=archive.base_key,
        corrupt_members=corrupt_skips,
        total_members=processed_members + len(skipped_members),
        processed_members=processed_members,
    )
    shared_gap_meta: dict[str, Any] = {
        **remap_meta,
        **(
            {
                "skipped_members": len(skipped_members),
                "skipped_members_by_reason": skipped_summary,
            }
            if skipped_members
            else {}
        ),
        **({"source_gaps": source_gaps} if source_gaps else {}),
    }

    artifacts: list[dict[str, Any]] = list(large_tab_artifacts)

    # Emit tabular Silver outputs
    if tab_clusters:
        tab_dir = stage_dir / "silver" / "v1" / "tabular"
        tab_dir.mkdir(parents=True, exist_ok=True)
        single_cluster = len(tab_clusters) == 1 and not large_tab_artifacts
        for sig, frames in sorted(tab_clusters.items()):
            combined = _coerce_frame_to_arrow_strings(
                pd.concat(frames, ignore_index=True, sort=False)
            )
            prov_excl = [
                c
                for c in combined.columns
                if str(c).startswith("_source_")
                or str(c) in _PROVENANCE_COLS
                or str(c) in _PROVENANCE_NULL_EXCLUDE_COLS
            ]
            combined = normalize_empty_strings_to_null(combined, exclude_cols=prov_excl)
            try:
                assert_entity_grain_pii_clean(
                    combined,
                    entity_grain="voter_aggregate",
                    context=f"{archive.base_key}:{sig}",
                )
            except ValueError:
                skipped_members.append({"member": sig, "reason": "pii_entity_grain_gate"})
                continue
            fname = (
                f"{tab_prefix}_{archive.slug}.parquet"
                if single_cluster
                else f"{tab_prefix}_{archive.slug}__{sig[:8]}.parquet"
            )
            tab_key = f"silver/v1/tabular/{fname}"
            pq_p, rec_p = write_parquet_with_receipt(
                combined,
                tab_dir / fname,
                source_urls=src_urls,
                entity_grain="voter_aggregate",
                tier="C",
                raw_sha256=raw_shas,
                visibility="public",
                parser_version=adapter_parser_version("chunked_tabular"),
                adapter_id="chunked_tabular",
                silver_r2_key=tab_key,
                conservation={
                    "raw_rows": len(combined),
                    "silver_rows": len(combined),
                    "bad_rows": 0,
                },
                extra_meta={
                    "chunked_base_key": archive.base_key,
                    "part_count": len(archive.parts),
                    "header_sig": sig,
                    **shared_gap_meta,
                },
            )
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_p,
                    rec_p,
                    tab_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )

    # Emit CVR Silver output if any CVR members were found inside the bundle
    collapsed_cvr = _collapse_cvr_frames(cvr_frames)
    if not collapsed_cvr.empty:
        cvr_dir = stage_dir / "silver" / "v1" / "cvr_canonical"
        cvr_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{cvr_prefix}_{archive.slug}.parquet"
        cvr_key = f"silver/v1/cvr_canonical/{fname}"
        pq_c, rec_c = write_silver_parquet(
            collapsed_cvr,
            cvr_dir / fname,
            expected_columns=CVR_CANONICAL_COLUMNS,
            arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
            source_urls=src_urls,
            entity_grain="voter_aggregate",
            raw_sha256=raw_shas,
            visibility="public",
            parser_version=adapter_parser_version("cvr_canonical"),
            adapter_id="cvr_canonical",
            silver_r2_key=cvr_key,
            conservation={
                "raw_rows": len(collapsed_cvr),
                "silver_rows": len(collapsed_cvr),
                "bad_rows": 0,
            },
            extra_meta={
                "chunked_base_key": archive.base_key,
                "part_count": len(archive.parts),
                "total_votes_aggregated": int(collapsed_cvr["votes"].sum()),
                **shared_gap_meta,
            },
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_c,
                rec_c,
                cvr_key,
                upload=upload,
                keep_local=keep_local,
            )
        )

    # Emit GIS Silver output if any GeoJSON members were found inside the bundle
    if gis_part_pqs:
        gis_dir = stage_dir / "silver" / "v1" / "geojson"
        gis_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{gis_prefix}_{archive.slug}.parquet"
        gis_key = f"silver/v1/geojson/{fname}"
        gis_pq = gis_dir / fname
        try:
            _concat_parquet_files_streaming(gis_part_pqs, gis_pq)
        finally:
            for p in gis_part_pqs:
                p.unlink(missing_ok=True)
        pq_g, rec_g = _write_receipt_for_existing_parquet(
            gis_pq,
            source_urls=src_urls,
            entity_grain="public_facility",
            raw_sha256=raw_shas,
            silver_r2_key=gis_key,
            adapter_id="chunked_gis",
            extra_meta={
                "chunked_base_key": archive.base_key,
                "part_count": len(archive.parts),
                **shared_gap_meta,
            },
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_g,
                rec_g,
                gis_key,
                upload=upload,
                keep_local=keep_local,
            )
        )

    # Emit per-archive PDF reports when not using shared canvass PDF accumulator
    if local_pdfs and pdf_prefix:
        df_sum, df_rows = pdf_results_to_frames(local_pdfs)
        pdf_dir = stage_dir / "silver" / "v1" / "pdf_reports"
        pdf_dir.mkdir(parents=True, exist_ok=True)
        if not df_sum.empty:
            s_name = f"{pdf_prefix}_{archive.slug}_summary.parquet"
            s_key = f"silver/v1/pdf_reports/{s_name}"
            pq_s, rec_s = write_silver_parquet(
                df_sum,
                pdf_dir / s_name,
                expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
                arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
                source_urls=src_urls,
                entity_grain="voter_aggregate",
                raw_sha256=raw_shas,
                visibility="public",
                parser_version=adapter_parser_version("pdf_report"),
                adapter_id="pdf_report",
                silver_r2_key=s_key,
                conservation={"raw_rows": len(df_sum), "silver_rows": len(df_sum), "bad_rows": 0},
                extra_meta={"chunked_base_key": archive.base_key, **shared_gap_meta},
            )
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_s,
                    rec_s,
                    s_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )
        if not df_rows.empty:
            t_name = f"{pdf_prefix}_{archive.slug}_tables.parquet"
            t_key = f"silver/v1/pdf_reports/{t_name}"
            pq_t, rec_t = write_silver_parquet(
                df_rows,
                pdf_dir / t_name,
                expected_columns=PDF_TABLE_ROWS_COLUMNS,
                arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
                source_urls=src_urls,
                entity_grain="voter_aggregate",
                raw_sha256=raw_shas,
                visibility="public",
                parser_version=adapter_parser_version("pdf_report"),
                adapter_id="pdf_report",
                silver_r2_key=t_key,
                conservation={"raw_rows": len(df_rows), "silver_rows": len(df_rows), "bad_rows": 0},
                extra_meta={"chunked_base_key": archive.base_key, **shared_gap_meta},
            )
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_t,
                    rec_t,
                    t_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )

    return {
        "base_key": archive.base_key,
        "category": archive.category,
        "status": "processed" if (artifacts or processed_members > 0) else "skipped",
        "processed_members": processed_members,
        "skipped_members": len(skipped_members),
        "skipped_members_by_reason": _summarize_skipped_members(skipped_members),
        **({"source_gaps": source_gaps} if source_gaps else {}),
        "artifacts": artifacts,
    }


def extract_canvass_archive(
    archive: ChunkedArchive,
    raw_path: Path,
    raw_sha256: str,
    *,
    tmp_root: Path,
    stage_dir: Path,
    client: R2Client | None,
    bucket: str,
    upload: bool,
    keep_local: bool,
    pdf_accumulator: list[PdfExtractionResult],
) -> dict[str, Any]:
    """Category 4 (`canvass`): stream tar/tar.gz/zip members into PDF, tabular, and CVR Silver."""
    return _process_mixed_archive_members(
        archive,
        raw_path,
        raw_sha256,
        tab_prefix="chunk_canvass",
        cvr_prefix="chunk_canvass_cvr",
        gis_prefix="chunk_canvass_gis",
        pdf_prefix=None,
        pdf_accumulator=pdf_accumulator,
        tmp_root=tmp_root,
        stage_dir=stage_dir,
        client=client,
        bucket=bucket,
        upload=upload,
        keep_local=keep_local,
    )


def _flush_canvass_pdf_accumulator(
    pdf_results: Sequence[PdfExtractionResult],
    *,
    stage_dir: Path,
    client: R2Client | None,
    bucket: str,
    upload: bool,
    keep_local: bool,
    resume: bool,
) -> list[dict[str, Any]]:
    """Write accumulated canvass PDF summary + layout tables (merging existing on ``--resume``)."""
    if not pdf_results:
        return []
    df_sum, df_rows = pdf_results_to_frames(pdf_results)
    pdf_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    sum_path = pdf_dir / "chunk_canvass_pdf_summary.parquet"
    tbl_path = pdf_dir / "chunk_canvass_pdf_tables.parquet"

    incoming_keys = set(df_sum["source_r2_key"].astype(str))

    if resume and sum_path.is_file():
        old_sum = pd.read_parquet(sum_path)
        old_sum = old_sum.loc[~old_sum["source_r2_key"].astype(str).isin(incoming_keys)]
        df_sum = pd.concat([old_sum, df_sum], ignore_index=True)

    if resume and tbl_path.is_file() and not df_rows.empty:
        old_tbl = pd.read_parquet(tbl_path)
        old_tbl = old_tbl.loc[~old_tbl["source_r2_key"].astype(str).isin(incoming_keys)]
        df_rows = pd.concat([old_tbl, df_rows], ignore_index=True)

    artifacts: list[dict[str, Any]] = []
    all_sum_keys = set(df_sum["source_r2_key"].astype(str)) if not df_sum.empty else set()
    all_tbl_keys = set(df_rows["source_r2_key"].astype(str)) if not df_rows.empty else set()
    src_urls = build_pdf_source_urls(
        all_sum_keys | {str(r.summary["source_r2_key"]) for r in pdf_results},
        bucket=bucket,
    )
    sum_raw_shas = merge_pdf_receipt_shas(
        sum_path,
        pdf_results,
        all_sum_keys,
        resume=resume,
        fallback_df=df_sum,
    )
    tbl_raw_shas = merge_pdf_receipt_shas(
        tbl_path,
        pdf_results,
        all_tbl_keys,
        resume=resume,
        fallback_df=df_rows,
    )

    if not df_sum.empty:
        sum_key = "silver/v1/pdf_reports/chunk_canvass_pdf_summary.parquet"
        pq_s, rec_s = write_silver_parquet(
            df_sum,
            sum_path,
            expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
            arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
            source_urls=src_urls,
            entity_grain="voter_aggregate",
            raw_sha256=sum_raw_shas,
            visibility="public",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key=sum_key,
            conservation={"raw_rows": len(df_sum), "silver_rows": len(df_sum), "bad_rows": 0},
            extra_meta={"documents_extracted": len(df_sum), "source_category": "canvass"},
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_s,
                rec_s,
                sum_key,
                upload=upload,
                keep_local=keep_local,
            )
        )

    if not df_rows.empty:
        tbl_key = "silver/v1/pdf_reports/chunk_canvass_pdf_tables.parquet"
        pq_t, rec_t = write_silver_parquet(
            df_rows,
            tbl_path,
            expected_columns=PDF_TABLE_ROWS_COLUMNS,
            arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
            source_urls=src_urls,
            entity_grain="voter_aggregate",
            raw_sha256=tbl_raw_shas,
            visibility="public",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key=tbl_key,
            conservation={"raw_rows": len(df_rows), "silver_rows": len(df_rows), "bad_rows": 0},
            extra_meta={"table_rows_extracted": len(df_rows), "source_category": "canvass"},
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_t,
                rec_t,
                tbl_key,
                upload=upload,
                keep_local=keep_local,
            )
        )

    return artifacts


# ---------------------------------------------------------------------------
# Category 5: Chunked Parquet (`ookla_county_broadband_speeds_2026q3`)
# ---------------------------------------------------------------------------


def extract_parquet_archive(
    archive: ChunkedArchive,
    raw_path: Path,
    raw_sha256: str,
    *,
    stage_dir: Path,
    client: R2Client | None,
    bucket: str,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    """Category 5 (`parquet`): validate ParquetFile + zero PII, stream-rewrite ZSTD + receipt."""
    pf = pq.ParquetFile(raw_path)
    schema = pf.schema_arrow
    col_names = list(schema.names)

    # Fail closed on PII, CVR ballot-level columns, or corrupt headers.
    pii_hits = detect_pii_columns(col_names, entity_grain="voter_aggregate")
    if pii_hits:
        return {
            "base_key": archive.base_key,
            "category": "parquet",
            "status": "skipped",
            "reason": f"pii_col_gate:{','.join(pii_hits[:3])}",
            "skipped_members": 0,
            "skipped_members_by_reason": {},
            "artifacts": [],
        }
    assert_entity_grain_pii_clean(
        pd.DataFrame(columns=col_names),
        entity_grain="voter_aggregate",
        context=archive.base_key,
    )
    norm_set = {normalize_col_name(c) for c in col_names}
    if norm_set & _FORBIDDEN_TABULAR_CVR_COLS:
        return {
            "base_key": archive.base_key,
            "category": "parquet",
            "status": "skipped",
            "reason": "cvr_ballot_level_blocked",
            "skipped_members": 0,
            "skipped_members_by_reason": {},
            "artifacts": [],
        }

    out_dir = stage_dir / "silver" / "v1" / "tabular"
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = (
        "chunk_ookla_broadband_2026q3.parquet"
        if "ookla" in archive.base_key.lower()
        else f"chunk_parquet_{archive.slug}.parquet"
    )
    out_pq = out_dir / fname
    tmp_pq = out_pq.with_suffix(".parquet.tmp")

    writer = pq.ParquetWriter(tmp_pq, schema, compression="zstd", compression_level=3)
    try:
        for rg_idx in range(pf.num_row_groups):
            writer.write_table(pf.read_row_group(rg_idx))
    except BaseException:
        writer.close()
        tmp_pq.unlink(missing_ok=True)
        raise
    else:
        writer.close()
        apply_default_file_mode(tmp_pq)
        os.replace(tmp_pq, out_pq)

    pq_key = f"silver/v1/tabular/{fname}"
    pq_p, rec_p = _write_receipt_for_existing_parquet(
        out_pq,
        source_urls=_source_urls_for(archive, bucket),
        entity_grain="voter_aggregate",
        raw_sha256=_part_raw_sha_map(archive, raw_sha256),
        silver_r2_key=pq_key,
        adapter_id="chunked_parquet",
        extra_meta={
            "chunked_base_key": archive.base_key,
            "part_count": len(archive.parts),
            "recompressed_zstd": True,
            **_remap_extra_meta(archive),
        },
    )
    art = _upload_silver_pair(
        client,
        pq_p,
        rec_p,
        pq_key,
        upload=upload,
        keep_local=keep_local,
    )
    return {
        "base_key": archive.base_key,
        "category": "parquet",
        "status": "processed",
        "skipped_members": 0,
        "skipped_members_by_reason": {},
        "artifacts": [art],
    }


# ---------------------------------------------------------------------------
# Category 6: Other (`.csv.bz2`, mixed replication/runoff `.zip`s)
# ---------------------------------------------------------------------------


def extract_other_archive(
    archive: ChunkedArchive,
    raw_path: Path,
    raw_sha256: str,
    *,
    tmp_root: Path,
    stage_dir: Path,
    client: R2Client | None,
    bucket: str,
    upload: bool,
    keep_local: bool,
    min_free_gib: float = DEFAULT_MIN_FREE_GIB,
) -> dict[str, Any]:
    """Category 6 (`other`): handle `.csv.bz2` via streaming bz2 + DuckDB, and `.zip`/`.tar`s."""
    with raw_path.open("rb") as fh:
        magic = fh.read(8)
    low = archive.base_key.lower()

    # 6a. Bzip2 delimited table (e.g., `citation-map-2026-09-30.csv.bz2`)
    if magic[:3] == b"BZh" or low.endswith(".bz2"):
        assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)
        with bz2.open(raw_path, "rb") as bz_peek:
            sample = bz_peek.read(65_536)
        enc = _detect_stream_encoding_and_validate(sample)
        head_txt = sample.decode(enc, errors="replace")
        delim, hdr_idx, _, cols, _ = sniff_csv_header_and_dialect(head_txt)
        pii_hits = detect_pii_columns(cols, entity_grain="voter_aggregate")
        if pii_hits:
            return {
                "base_key": archive.base_key,
                "category": "other",
                "status": "skipped",
                "reason": f"pii_col_gate:{','.join(pii_hits[:3])}",
                "skipped_members": 0,
                "skipped_members_by_reason": {},
                "artifacts": [],
            }

        unpacked_csv = tmp_root / "unpacked_bz2.csv"
        written = 0
        try:
            with bz2.open(raw_path, "rb") as bz_in, unpacked_csv.open("wb") as out_fh:
                while True:
                    chunk = bz_in.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_BZ2_UNPACKED_BYTES:
                        raise RuntimeError("bz2_unpacked_exceeds_safety_cap")
                    out_fh.write(chunk)
            # Delete compressed `.bz2` before DuckDB runs to minimize peak disk footprint.
            raw_path.unlink(missing_ok=True)
            out_dir = stage_dir / "silver" / "v1" / "tabular"
            out_dir.mkdir(parents=True, exist_ok=True)
            fname = f"chunk_other_{archive.slug}.parquet"
            out_pq = out_dir / fname
            csv_res = _duckdb_csv_to_silver_parquet(
                unpacked_csv,
                out_pq,
                source_r2_key=archive.base_key,
                source_sha256=raw_sha256,
                delimiter=delim,
                has_header=None,
                skip_rows=0,
            )
        finally:
            unpacked_csv.unlink(missing_ok=True)

        if csv_res.silver_rows <= 0:
            out_pq.unlink(missing_ok=True)
            return {
                "base_key": archive.base_key,
                "category": "other",
                "status": "skipped",
                "reason": "empty_bz2_csv",
                "skipped_members": 0,
                "skipped_members_by_reason": {},
                "artifacts": [],
            }

        tab_key = f"silver/v1/tabular/{fname}"
        pq_p, rec_p = _write_receipt_for_existing_parquet(
            out_pq,
            source_urls=_source_urls_for(archive, bucket),
            entity_grain="voter_aggregate",
            raw_sha256=_part_raw_sha_map(archive, raw_sha256),
            silver_r2_key=tab_key,
            adapter_id="chunked_tabular",
            conservation=csv_res.to_conservation_dict(),
            extra_meta={
                "chunked_base_key": archive.base_key,
                "part_count": len(archive.parts),
                "unpacked_csv_bytes": written,
                **_remap_extra_meta(archive),
            },
        )
        art = _upload_silver_pair(
            client,
            pq_p,
            rec_p,
            tab_key,
            upload=upload,
            keep_local=keep_local,
        )
        return {
            "base_key": archive.base_key,
            "category": "other",
            "status": "processed",
            "skipped_members": 0,
            "skipped_members_by_reason": {},
            "artifacts": [art],
        }

    # 6b. ZIP / TAR archive (e.g., Dallas runoff, WI List Maintenance, Kaplan-Yuan replication)
    if magic[:4] in (b"PK\x03\x04", b"PK00") or low.endswith((".zip", ".tar", ".tar.gz", ".tgz")):
        return _process_mixed_archive_members(
            archive,
            raw_path,
            raw_sha256,
            tab_prefix="chunk_other",
            cvr_prefix="chunk_other_cvr",
            gis_prefix="chunk_other_gis",
            pdf_prefix="chunk_other_pdf",
            pdf_accumulator=None,
            tmp_root=tmp_root,
            stage_dir=stage_dir,
            client=client,
            bucket=bucket,
            upload=upload,
            keep_local=keep_local,
        )

    # 6c. Standalone CSV/TSV fallback
    out_dir = stage_dir / "silver" / "v1" / "tabular"
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = f"chunk_other_{archive.slug}.parquet"
    out_pq = out_dir / fname
    csv_res = _duckdb_csv_to_silver_parquet(
        raw_path,
        out_pq,
        source_r2_key=archive.base_key,
        source_sha256=raw_sha256,
    )
    if csv_res.silver_rows <= 0:
        out_pq.unlink(missing_ok=True)
        return {
            "base_key": archive.base_key,
            "category": "other",
            "status": "skipped",
            "reason": "empty_other_csv",
            "skipped_members": 0,
            "skipped_members_by_reason": {},
            "artifacts": [],
        }
    tab_key = f"silver/v1/tabular/{fname}"
    pq_p, rec_p = _write_receipt_for_existing_parquet(
        out_pq,
        source_urls=_source_urls_for(archive, bucket),
        entity_grain="voter_aggregate",
        raw_sha256=_part_raw_sha_map(archive, raw_sha256),
        silver_r2_key=tab_key,
        adapter_id="chunked_tabular",
        conservation=csv_res.to_conservation_dict(),
        extra_meta={
            "chunked_base_key": archive.base_key,
            "part_count": len(archive.parts),
            **_remap_extra_meta(archive),
        },
    )
    art = _upload_silver_pair(
        client,
        pq_p,
        rec_p,
        tab_key,
        upload=upload,
        keep_local=keep_local,
    )
    return {
        "base_key": archive.base_key,
        "category": "other",
        "status": "processed",
        "skipped_members": 0,
        "skipped_members_by_reason": {},
        "artifacts": [art],
    }


# ---------------------------------------------------------------------------
# Resumability detection (`--resume`)
# ---------------------------------------------------------------------------


def _artifact_record_from_disk(pq_path: Path, silver_v1_root: Path) -> dict[str, Any]:
    rel = pq_path.relative_to(silver_v1_root).as_posix()
    silver_key = f"silver/v1/{rel}"
    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
    meta = pq.read_metadata(pq_path)
    return {
        "silver_r2_key": silver_key,
        "receipt_r2_key": f"{silver_key}.sha256.json",
        "parquet_bytes": int(size_bytes),
        "parquet_sha256": sha_hex,
        "parquet_md5": md5_hex,
        "row_count": int(meta.num_rows),
        "col_count": int(meta.num_columns),
        "uploaded": False,
        "resumed": True,
    }


def _expected_parser_version_for_chunked_artifact(
    silver_r2_key: str,
    archive: ChunkedArchive,
) -> str:
    """Return the deterministic expected ``parser_version`` stamped for a chunked artifact."""
    if "/cvr_canonical/" in silver_r2_key:
        return adapter_parser_version("cvr_canonical")
    if "/pdf_reports/" in silver_r2_key:
        return adapter_parser_version("pdf_report")
    if "/geojson/" in silver_r2_key:
        return adapter_parser_version("chunked_gis")
    if archive.category == "sqlite":
        return adapter_parser_version("chunked_sqlite")
    if archive.category == "parquet":
        return adapter_parser_version("chunked_parquet")
    if archive.category == "gis" and _CENSUS_CD_ZIP_RE.search(archive.base_key.lower()):
        return adapter_parser_version("census_cd_pl_zip")
    return adapter_parser_version("chunked_tabular")


def _find_existing_resume_artifacts(
    archive: ChunkedArchive,
    stage_dir: Path,
) -> list[dict[str, Any]]:
    """Return verified existing Silver artifacts for ``archive`` when ``--resume`` is set."""
    silver_root = stage_dir / "silver" / "v1"
    if not silver_root.is_dir():
        return []

    candidates: list[Path] = []
    if archive.category == "cvr":
        if archive.base_key.lower().endswith(".pdf"):
            candidates.append(
                silver_root / "pdf_reports" / f"chunk_cvr_pdf_{archive.slug}_summary.parquet"
            )
            candidates.append(
                silver_root / "pdf_reports" / f"chunk_cvr_pdf_{archive.slug}_tables.parquet"
            )
        else:
            candidates.append(silver_root / "cvr_canonical" / f"chunk_cvr_{archive.slug}.parquet")
    elif archive.category == "sqlite":
        is_evid = "evid" in archive.base_key.lower()
        candidates.append(
            silver_root
            / "tabular"
            / (
                "chunk_fl_evid_checkins_agg.parquet"
                if is_evid
                else f"chunk_sqlite_{archive.slug}_agg.parquet"
            )
        )
        candidates.append(
            silver_root
            / "tabular"
            / (
                "chunk_fl_evid_schema_summary.parquet"
                if is_evid
                else f"chunk_sqlite_{archive.slug}_schema_summary.parquet"
            )
        )
    elif archive.category == "gis":
        candidates.append(silver_root / "geojson" / f"chunk_gis_{archive.slug}.parquet")
        candidates.append(silver_root / "tabular" / f"chunk_tab_{archive.slug}.parquet")
        tab_dir = silver_root / "tabular"
        if tab_dir.is_dir():
            candidates.extend(sorted(tab_dir.glob(f"chunk_tab_{archive.slug}__*.parquet")))
    elif archive.category == "parquet":
        fname = (
            "chunk_ookla_broadband_2026q3.parquet"
            if "ookla" in archive.base_key.lower()
            else f"chunk_parquet_{archive.slug}.parquet"
        )
        candidates.append(silver_root / "tabular" / fname)
    elif archive.category == "canvass":
        tab_dir = silver_root / "tabular"
        if tab_dir.is_dir():
            candidates.extend(sorted(tab_dir.glob(f"chunk_canvass_{archive.slug}*.parquet")))
        candidates.append(
            silver_root / "cvr_canonical" / f"chunk_canvass_cvr_{archive.slug}.parquet"
        )
        candidates.append(silver_root / "geojson" / f"chunk_canvass_gis_{archive.slug}.parquet")
    else:
        tab_dir = silver_root / "tabular"
        if tab_dir.is_dir():
            candidates.extend(sorted(tab_dir.glob(f"chunk_other_{archive.slug}*.parquet")))
        candidates.append(silver_root / "cvr_canonical" / f"chunk_other_cvr_{archive.slug}.parquet")
        candidates.append(silver_root / "geojson" / f"chunk_other_gis_{archive.slug}.parquet")
        candidates.append(
            silver_root / "pdf_reports" / f"chunk_other_pdf_{archive.slug}_summary.parquet"
        )

    verified: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    for p in candidates:
        if p.is_file() and receipt_path_for(p).is_file():
            try:
                rec = verify_parquet_receipt(p)
                verified.append(_artifact_record_from_disk(p, silver_root))
                receipts.append(rec)
            except Exception:
                continue

    if verified:
        if not are_archive_receipts_complete(receipts):
            return []
        return verified

    # For PDF-only canvass archives, check if base_key already exists in chunk_canvass_pdf_summary.
    if archive.category == "canvass":
        pdf_sum = silver_root / "pdf_reports" / "chunk_canvass_pdf_summary.parquet"
        if pdf_sum.is_file() and receipt_path_for(pdf_sum).is_file():
            try:
                verify_parquet_receipt(pdf_sum)
                s_df = pd.read_parquet(pdf_sum, columns=["source_r2_key"])
                prefix = f"{archive.base_key}::"
                if any(str(k).startswith(prefix) for k in s_df["source_r2_key"].tolist()):
                    return [_artifact_record_from_disk(pdf_sum, silver_root)]
            except Exception:
                pass
    return []


def _archive_part_sha_map(archive: ChunkedArchive) -> dict[str, str]:
    """Return deterministic ``{part.r2_key: sha256}`` for completion manifest parity."""
    return {
        p.r2_key: p.sha256.strip().lower()
        for p in archive.parts
        if p.r2_key and p.sha256 and p.sha256.strip()
    }


def _archive_completion_parser_version(archive: ChunkedArchive) -> str:
    """Return the deterministic archive-level parser version for completion manifests."""
    if archive.category == "cvr":
        if archive.base_key.lower().endswith(".pdf"):
            return adapter_parser_version("pdf_report")
        return adapter_parser_version("cvr_canonical")
    if archive.category == "sqlite":
        return adapter_parser_version("chunked_sqlite")
    if archive.category == "parquet":
        return adapter_parser_version("chunked_parquet")
    if archive.category == "gis":
        if _CENSUS_CD_ZIP_RE.search(archive.base_key.lower()):
            return adapter_parser_version("census_cd_pl_zip")
        return adapter_parser_version("chunked_gis")
    if archive.category == "canvass":
        return adapter_parser_version("chunked_canvass")
    return adapter_parser_version("chunked_other")


def _verify_manifest_artifacts_fresh(
    manifest: Mapping[str, Any],
    archive: ChunkedArchive,
    silver_root: Path,
    part_shas: Mapping[str, str],
) -> list[dict[str, Any]] | None:
    """Verify every artifact in a loaded completion manifest via ``is_output_fresh``."""
    raw_arts = manifest.get("artifacts")
    if not isinstance(raw_arts, list):
        return None
    if not raw_arts:
        return [] if int(manifest.get("processed_members") or 0) > 0 else None

    manifest_excl_raw = manifest.get("excluded_input_sha256")
    manifest_excl: dict[str, str] | None = None
    if isinstance(manifest_excl_raw, Mapping):
        manifest_excl = {
            str(k).strip(): str(v).strip().lower() for k, v in manifest_excl_raw.items()
        }

    verified_arts: list[dict[str, Any]] = []
    for art in raw_arts:
        if not isinstance(art, Mapping):
            return None
        resolved = _resolve_manifest_artifact_path(
            silver_root,
            art,
            visibility="public",
        )
        if resolved is None:
            return None
        skey, _norm_rel, pq_f = resolved
        rec_f = receipt_path_for(pq_f)
        if not pq_f.is_file() or not rec_f.is_file():
            return None
        try:
            rec_data = verify_parquet_receipt(pq_f)
        except Exception:
            return None
        actual_shas = rec_data.get("raw_input_sha256")
        if actual_shas is None:
            actual_shas = rec_data.get("raw_sha256")
        if not isinstance(actual_shas, Mapping):
            return None
        norm_actual = {str(ak): str(av).strip().lower() for ak, av in actual_shas.items()}
        rec_excl_raw = rec_data.get("excluded_input_sha256")
        rec_excl: dict[str, str] | None = None
        if rec_excl_raw is not None:
            if not isinstance(rec_excl_raw, Mapping):
                return None
            rec_excl = {str(ek).strip(): str(ev).strip().lower() for ek, ev in rec_excl_raw.items()}
            if any(not ek or not ev for ek, ev in rec_excl.items()):
                return None
            if manifest_excl is not None and not all(
                manifest_excl.get(ek) == ev for ek, ev in rec_excl.items()
            ):
                return None
        if skey in _SHARED_CANVASS_PDF_KEYS:
            prefix = f"{archive.base_key}::"
            if not any(k.startswith(prefix) for k in norm_actual):
                return None
        else:
            if not part_shas or not all(norm_actual.get(pk) == pv for pk, pv in part_shas.items()):
                return None
        exp_pver = _expected_parser_version_for_chunked_artifact(skey, archive)
        if not is_output_fresh(
            pq_f,
            expected_raw_shas=norm_actual,
            expected_excluded_sha256=rec_excl,
            parser_version=exp_pver,
            visibility="public",
        ):
            return None
        verified_arts.append(_artifact_record_from_disk(pq_f, silver_root))
    return verified_arts


def _refresh_untouched_shared_canvass_manifests(
    stage_dir: Path,
    *,
    silver_root: Path,
    flushed_pdf_keys: set[str],
    already_handled_paths: set[Path],
) -> None:
    """Refresh untouched canvass manifests after selective replay updates shared PDF Parquets."""
    manifests_dir = stage_dir / "_completion_manifests"
    if not manifests_dir.is_dir() or not flushed_pdf_keys:
        return

    # Read raw_sha256 keys from each flushed shared PDF receipt once.
    flushed_receipt_keys: dict[str, set[str]] = {}
    for skey in flushed_pdf_keys:
        resolved = _resolve_manifest_artifact_path(
            silver_root,
            {"silver_r2_key": skey},
            visibility="public",
        )
        if resolved is None:
            continue
        _ckey, _rel, pq_f = resolved
        if not pq_f.is_file() or not receipt_path_for(pq_f).is_file():
            continue
        try:
            rec = verify_parquet_receipt(pq_f)
        except Exception:
            continue
        raw_map = rec.get("raw_input_sha256")
        if raw_map is None:
            raw_map = rec.get("raw_sha256")
        if isinstance(raw_map, Mapping):
            flushed_receipt_keys[skey] = {str(k) for k in raw_map}

    if not flushed_receipt_keys:
        return

    for mpath in sorted(manifests_dir.glob("*.complete.json")):
        if mpath.resolve() in already_handled_paths:
            continue
        try:
            doc = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            not isinstance(doc, dict)
            or doc.get("manifest_version") != ARCHIVE_COMPLETION_MANIFEST_VERSION
            or doc.get("category") != "canvass"
            or doc.get("visibility") != "public"
        ):
            continue
        raw_arts = doc.get("artifacts")
        if not isinstance(raw_arts, list) or not raw_arts:
            continue
        referenced_shared = [
            str(a.get("silver_r2_key") or "")
            for a in raw_arts
            if isinstance(a, Mapping) and str(a.get("silver_r2_key") or "") in flushed_receipt_keys
        ]
        if not referenced_shared:
            continue
        m_base_key = str(doc.get("base_key") or "").strip()
        if not m_base_key:
            continue
        prefix = f"{m_base_key}::"
        # Require untouched archive's rows to still exist in every referenced flushed PDF receipt.
        if not all(
            any(k.startswith(prefix) for k in flushed_receipt_keys[skey])
            for skey in referenced_shared
        ):
            continue
        # Fail closed: verify every non-shared artifact on disk matches its recorded hash & size.
        non_shared_ok = True
        for art in raw_arts:
            if not isinstance(art, Mapping):
                non_shared_ok = False
                break
            skey = str(art.get("silver_r2_key") or "")
            if skey in flushed_receipt_keys:
                continue
            resolved = _resolve_manifest_artifact_path(
                silver_root,
                art,
                visibility="public",
            )
            if resolved is None:
                non_shared_ok = False
                break
            _ckey, _rel, pq_f = resolved
            if not pq_f.is_file() or not receipt_path_for(pq_f).is_file():
                non_shared_ok = False
                break
            exp_bytes = art.get("parquet_bytes")
            exp_sha = str(art.get("parquet_sha256") or "").strip().lower()
            if (
                isinstance(exp_bytes, bool)
                or not isinstance(exp_bytes, int)
                or not HEX_SHA256_RE.match(exp_sha)
            ):
                non_shared_ok = False
                break
            try:
                actual_sha, _actual_md5, actual_bytes = sha256_and_md5_file(pq_f)
                if int(actual_bytes) != exp_bytes or actual_sha.lower() != exp_sha:
                    non_shared_ok = False
                    break
                verify_parquet_receipt(pq_f)
            except Exception:
                non_shared_ok = False
                break
        if not non_shared_ok:
            continue
        try:
            write_archive_completion_manifest(
                mpath,
                base_key=m_base_key,
                category="canvass",
                raw_sha256=doc["raw_sha256"],
                parser_version=str(doc.get("parser_version") or ""),
                visibility="public",
                silver_v1_root=silver_root,
                artifacts=raw_arts,
                skipped_members_by_reason=doc.get("skipped_members_by_reason"),
                processed_members=int(doc.get("processed_members") or 0),
                skipped_members=int(doc.get("skipped_members") or 0),
                excluded_input_sha256=doc.get("excluded_input_sha256"),
                excluded_input_reasons=doc.get("excluded_input_reasons"),
                extra_meta=doc.get("extra_meta"),
            )
        except Exception:
            continue


def _write_chunked_completion_manifest(
    archive: ChunkedArchive,
    *,
    stage_dir: Path,
    part_shas: Mapping[str, str],
    artifacts: Sequence[Mapping[str, Any]],
    processed_members: int,
    skipped_members: int,
    skipped_members_by_reason: Mapping[str, int],
    reassembled_sha256: str = "",
    source_gaps: Sequence[Mapping[str, Any]] | None = None,
) -> Path | None:
    """Atomically write the verified per-archive completion manifest after all flushes."""
    if not part_shas:
        return None
    manifest_path = archive_completion_manifest_path(stage_dir, archive.slug)
    extra_meta: dict[str, Any] = {}
    if reassembled_sha256:
        extra_meta["reassembled_sha256"] = reassembled_sha256
    if source_gaps:
        extra_meta["source_gaps"] = [dict(g) for g in source_gaps]
    remap_meta = _remap_extra_meta(archive)
    if remap_meta:
        extra_meta.update(remap_meta)
    return write_archive_completion_manifest(
        manifest_path,
        base_key=archive.base_key,
        category=archive.category,
        raw_sha256=part_shas,
        parser_version=_archive_completion_parser_version(archive),
        visibility="public",
        silver_v1_root=stage_dir / "silver" / "v1",
        artifacts=artifacts,
        skipped_members_by_reason=skipped_members_by_reason,
        processed_members=processed_members,
        skipped_members=skipped_members,
        extra_meta=extra_meta or None,
    )


# ---------------------------------------------------------------------------
# End-to-end orchestrator & CLI
# ---------------------------------------------------------------------------


def run_chunked_normalization(
    records: Sequence[Mapping[str, Any]],
    *,
    client: R2Client,
    stage_dir: Path,
    bucket: str = DEFAULT_RAW_BUCKET,
    categories: Sequence[str] | None = None,
    max_archive_gib: float = DEFAULT_MAX_ARCHIVE_GIB,
    min_free_gib: float = DEFAULT_MIN_FREE_GIB,
    upload: bool = False,
    keep_local: bool = True,
    resume: bool = False,
    only_stale: bool = False,
    limit: int = 0,
    extra_quarantine: Mapping[str, str] | None = None,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    allowed_r2_keys: frozenset[str] | None = None,
    allowed_clusters: Sequence[str] = (),
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Process all admitted multi-part chunked archives with strict stream-and-delete safety."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

    extra_q = dict(extra_quarantine or {})
    admitted, excluded = group_and_filter_chunked_archives(
        records,
        extra_quarantine=extra_q,
        max_archive_gib=max_archive_gib,
        categories=categories,
        enforce_license_gate=enforce_license_gate,
    )
    if allowed_r2_keys is not None or allowed_clusters:
        if allowed_r2_keys is not None:
            assert_r2_keys_group_closure(
                allowed_r2_keys,
                part_groups={arch.base_key: [p.r2_key for p in arch.parts] for arch in admitted},
            )
        admitted = [
            arch
            for arch in admitted
            if matches_selective_filters(
                r2_keys=[arch.base_key, *(p.r2_key for p in arch.parts)],
                source_group=arch.source_group,
                slug=arch.slug,
                allowed_r2_keys=allowed_r2_keys,
                allowed_clusters=allowed_clusters,
            )
        ]
    if limit > 0:
        admitted = admitted[:limit]

    archive_reports: list[dict[str, Any]] = []
    all_artifacts: list[dict[str, Any]] = []
    canvass_pdf_acc: list[PdfExtractionResult] = []
    pending_canvass_manifests: list[tuple[ChunkedArchive, dict[str, Any], str, bool]] = []
    resumed_canvass_shared: list[tuple[ChunkedArchive, dict[str, Any]]] = []
    resumed_count = 0
    processed_count = 0
    failed_count = 0
    skipped_runtime = 0
    silver_root = stage_dir / "silver" / "v1"
    can_write_local_manifest = bool(keep_local or not upload)

    for idx, archive in enumerate(admitted, start=1):
        print(
            f"[silver:chunked] {idx}/{len(admitted)} cat={archive.category} "
            f"parts={len(archive.parts)} mib={archive.total_bytes / (1024**2):.1f} "
            f"key={archive.base_key}",
            flush=True,
        )

        part_shas = _archive_part_sha_map(archive)
        if only_stale or resume:
            manifest_path = archive_completion_manifest_path(stage_dir, archive.slug)
            verified_manifest = (
                load_verified_archive_completion_manifest(
                    manifest_path,
                    base_key=archive.base_key,
                    raw_sha256=part_shas,
                    parser_version=_archive_completion_parser_version(archive),
                    visibility="public",
                    silver_v1_root=silver_root,
                )
                if part_shas
                else None
            )
            if verified_manifest is not None:
                resumed_arts = _verify_manifest_artifacts_fresh(
                    verified_manifest,
                    archive,
                    silver_root,
                    part_shas,
                )
                if resumed_arts is not None:
                    resumed_count += 1
                    all_artifacts.extend(resumed_arts)
                    archive_reports.append(
                        {
                            "base_key": archive.base_key,
                            "category": archive.category,
                            "part_count": len(archive.parts),
                            "total_bytes": archive.total_bytes,
                            "status": "resumed_fresh" if only_stale else "resumed_existing",
                            "processed_members": int(
                                verified_manifest.get("processed_members") or 0
                            ),
                            "skipped_members": int(verified_manifest.get("skipped_members") or 0),
                            "skipped_members_by_reason": dict(
                                verified_manifest.get("skipped_members_by_reason") or {}
                            ),
                            "artifacts": resumed_arts,
                        }
                    )
                    if archive.category == "canvass" and any(
                        str(a.get("silver_r2_key") or "") in _SHARED_CANVASS_PDF_KEYS
                        for a in resumed_arts
                    ):
                        resumed_canvass_shared.append((archive, verified_manifest))
                    continue

        # Enforce strict disk floor BEFORE every single archive!
        assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

        with tempfile.TemporaryDirectory(dir=stage_dir, prefix="chunk_tmp_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            raw_path: Path | None = None
            try:
                raw_path, raw_sha256, raw_bytes = reassemble_archive_streaming(
                    archive,
                    client=client,
                    tmp_root=tmp_root,
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                )
                pdf_acc_before = len(canvass_pdf_acc)
                if archive.category == "cvr":
                    rep = extract_cvr_archive(
                        archive,
                        raw_path,
                        raw_sha256,
                        tmp_root=tmp_root,
                        stage_dir=stage_dir,
                        client=client,
                        bucket=bucket,
                        upload=upload,
                        keep_local=keep_local,
                        extra_quarantine=extra_q,
                        enforce_license_gate=enforce_license_gate,
                        eavs_data_dir=eavs_data_dir,
                        corpora_root=corpora_root,
                    )
                elif archive.category == "sqlite":
                    rep = extract_sqlite_archive(
                        archive,
                        raw_path,
                        raw_sha256,
                        stage_dir=stage_dir,
                        client=client,
                        bucket=bucket,
                        upload=upload,
                        keep_local=keep_local,
                    )
                elif archive.category == "gis":
                    rep = extract_gis_archive(
                        archive,
                        raw_path,
                        raw_sha256,
                        tmp_root=tmp_root,
                        stage_dir=stage_dir,
                        client=client,
                        bucket=bucket,
                        upload=upload,
                        keep_local=keep_local,
                    )
                elif archive.category == "canvass":
                    rep = extract_canvass_archive(
                        archive,
                        raw_path,
                        raw_sha256,
                        tmp_root=tmp_root,
                        stage_dir=stage_dir,
                        client=client,
                        bucket=bucket,
                        upload=upload,
                        keep_local=keep_local,
                        pdf_accumulator=canvass_pdf_acc,
                    )
                elif archive.category == "parquet":
                    rep = extract_parquet_archive(
                        archive,
                        raw_path,
                        raw_sha256,
                        stage_dir=stage_dir,
                        client=client,
                        bucket=bucket,
                        upload=upload,
                        keep_local=keep_local,
                    )
                else:
                    rep = extract_other_archive(
                        archive,
                        raw_path,
                        raw_sha256,
                        tmp_root=tmp_root,
                        stage_dir=stage_dir,
                        client=client,
                        bucket=bucket,
                        upload=upload,
                        keep_local=keep_local,
                        min_free_gib=min_free_gib,
                    )

                rep["part_count"] = len(archive.parts)
                rep["reassembled_bytes"] = raw_bytes
                rep["reassembled_sha256"] = raw_sha256
                arts = rep.get("artifacts") or []
                all_artifacts.extend(arts)
                added_pdfs = canvass_pdf_acc[pdf_acc_before:]
                if str(rep.get("status") or "").startswith("processed"):
                    processed_count += 1
                    if can_write_local_manifest:
                        if added_pdfs:
                            # Defer manifest until shared canvass PDF accumulator flushes.
                            has_pdf_tables = any(bool(r.table_rows) for r in added_pdfs)
                            pending_canvass_manifests.append(
                                (archive, rep, raw_sha256, has_pdf_tables)
                            )
                        else:
                            _write_chunked_completion_manifest(
                                archive,
                                stage_dir=stage_dir,
                                part_shas=part_shas,
                                artifacts=arts,
                                processed_members=int(rep.get("processed_members") or 0),
                                skipped_members=int(rep.get("skipped_members") or 0),
                                skipped_members_by_reason=dict(
                                    rep.get("skipped_members_by_reason") or {}
                                ),
                                reassembled_sha256=raw_sha256,
                                source_gaps=rep.get("source_gaps"),
                            )
                else:
                    skipped_runtime += 1
                archive_reports.append(rep)
            except Exception as exc:
                failed_count += 1
                err_msg = redact_error(exc, max_len=180)
                archive_reports.append(
                    {
                        "base_key": archive.base_key,
                        "category": archive.category,
                        "part_count": len(archive.parts),
                        "total_bytes": archive.total_bytes,
                        "status": "error",
                        "error": f"{type(exc).__name__}:{err_msg}",
                        "skipped_members": 0,
                        "skipped_members_by_reason": {},
                        "artifacts": [],
                    }
                )
            finally:
                # Explicitly delete reassembled raw payload before leaving temp workspace.
                if raw_path is not None:
                    raw_path.unlink(missing_ok=True)

    # Flush accumulated canvass PDF summary + layout tables once all canvass archives finish.
    pdf_arts: list[dict[str, Any]] = []
    if canvass_pdf_acc:
        pdf_arts = _flush_canvass_pdf_accumulator(
            canvass_pdf_acc,
            stage_dir=stage_dir,
            client=client,
            bucket=bucket,
            upload=upload,
            keep_local=keep_local,
            resume=resume or only_stale,
        )
        all_artifacts.extend(pdf_arts)

    # Write deferred canvass completion manifests strictly AFTER shared PDF accumulator flushes.
    if can_write_local_manifest and pdf_arts:
        pdf_arts_by_key = {str(a["silver_r2_key"]): a for a in pdf_arts}
        sum_art = pdf_arts_by_key.get("silver/v1/pdf_reports/chunk_canvass_pdf_summary.parquet")
        tbl_art = pdf_arts_by_key.get("silver/v1/pdf_reports/chunk_canvass_pdf_tables.parquet")
        handled_manifest_paths: set[Path] = set()
        for archive, rep, raw_sha256, has_pdf_tables in pending_canvass_manifests:
            manifest_arts = list(rep.get("artifacts") or [])
            if sum_art is not None:
                manifest_arts.append(sum_art)
            if has_pdf_tables and tbl_art is not None:
                manifest_arts.append(tbl_art)
            written_mp = _write_chunked_completion_manifest(
                archive,
                stage_dir=stage_dir,
                part_shas=_archive_part_sha_map(archive),
                artifacts=manifest_arts,
                processed_members=int(rep.get("processed_members") or 0),
                skipped_members=int(rep.get("skipped_members") or 0),
                skipped_members_by_reason=dict(rep.get("skipped_members_by_reason") or {}),
                reassembled_sha256=raw_sha256,
                source_gaps=rep.get("source_gaps"),
            )
            if written_mp is not None:
                handled_manifest_paths.add(written_mp.resolve())
        # Refresh resumed canvass manifests whose shared PDF accumulator parquet legitimately grew.
        for archive, old_manifest in resumed_canvass_shared:
            refreshed_arts = list(old_manifest.get("artifacts") or [])
            written_mp = _write_chunked_completion_manifest(
                archive,
                stage_dir=stage_dir,
                part_shas=_archive_part_sha_map(archive),
                artifacts=refreshed_arts,
                processed_members=int(old_manifest.get("processed_members") or 0),
                skipped_members=int(old_manifest.get("skipped_members") or 0),
                skipped_members_by_reason=dict(old_manifest.get("skipped_members_by_reason") or {}),
                reassembled_sha256=str(
                    (old_manifest.get("extra_meta") or {}).get("reassembled_sha256") or ""
                ),
            )
            if written_mp is not None:
                handled_manifest_paths.add(written_mp.resolve())
        # Also refresh untouched sibling canvass manifests during selective replay so they aren't
        # falsely invalidated when the shared PDF Parquet grows with another cluster/archive.
        if resume or only_stale:
            _refresh_untouched_shared_canvass_manifests(
                stage_dir,
                silver_root=silver_root,
                flushed_pdf_keys=set(pdf_arts_by_key.keys()) & _SHARED_CANVASS_PDF_KEYS,
                already_handled_paths=handled_manifest_paths,
            )

    # Deduplicate artifact listing by silver_r2_key (preserving latest).
    dedup_arts = {a["silver_r2_key"]: a for a in all_artifacts}
    final_artifacts = [dedup_arts[k] for k in sorted(dedup_arts.keys())]

    skipped_members_totals: Counter[str] = Counter()
    for rep in archive_reports:
        by_reason = rep.get("skipped_members_by_reason")
        if isinstance(by_reason, Mapping):
            for rk, rv in by_reason.items():
                skipped_members_totals[str(rk)] += int(rv)

    catalog = {
        "schema_version": "eavs_chunked_silver_catalog.v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "categories_requested": sorted(categories) if categories else list(ALL_CATEGORIES),
        "max_archive_gib": float(max_archive_gib),
        "min_free_gib": float(min_free_gib),
        "resume_enabled": bool(resume),
        "summary": {
            "admitted_archives": len(admitted),
            "excluded_archives": len(excluded),
            "processed_archives": processed_count,
            "resumed_archives": resumed_count,
            "skipped_runtime_archives": skipped_runtime,
            "failed_archives": failed_count,
            "total_silver_parquets": len(final_artifacts),
            "total_silver_rows": sum(int(a["row_count"]) for a in final_artifacts),
            "total_silver_bytes": sum(int(a["parquet_bytes"]) for a in final_artifacts),
            "admitted_by_category": dict(Counter(a.category for a in admitted)),
            "excluded_by_reason": dict(
                Counter(str(e["reason"]).split(":", 1)[0] for e in excluded)
            ),
            "skipped_members_by_reason": {
                k: skipped_members_totals[k] for k in sorted(skipped_members_totals)
            },
        },
        "artifacts": final_artifacts,
        "archives": archive_reports,
        "excluded": excluded,
    }
    assert_no_private_leaks(catalog, label="chunked_silver_catalog.v1.json")
    return catalog


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--schema-catalog", type=Path, required=True)
    p.add_argument("--stage-dir", type=Path, required=True)
    p.add_argument("--out-catalog", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--eavs-data-dir", type=Path, default=None)
    p.add_argument("--corpora-root", type=Path, default=None)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument("--max-rps", type=float, default=1.2)
    p.add_argument(
        "--categories",
        default="all",
        help=f"Comma-separated subset of {','.join(ALL_CATEGORIES)} or 'all'.",
    )
    p.add_argument("--max-archive-gib", type=float, default=DEFAULT_MAX_ARCHIVE_GIB)
    p.add_argument("--min-free-gib", type=float, default=DEFAULT_MIN_FREE_GIB)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--upload", action="store_true")
    p.add_argument("--keep-local", action="store_true")
    p.add_argument(
        "--allow-license-restricted-zero-pii",
        action="store_true",
        help=(
            "Allow zero-PII restricted-license chunked archives into public Ring-0 "
            "(hard path/PII checks still fail closed)."
        ),
    )
    add_selective_replay_args(p)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.categories.strip().lower() == "all":
        selected_cats: list[str] = list(ALL_CATEGORIES)
    else:
        selected_cats = [c.strip().lower() for c in args.categories.split(",") if c.strip()]
        invalid = [c for c in selected_cats if c not in ALL_CATEGORIES]
        if invalid:
            raise ValueError(f"Invalid categories {invalid}; valid={ALL_CATEGORIES}")

    allowed_r2_keys = load_r2_keys_file(args.r2_keys_file)
    allowed_clusters = parse_clusters_arg(args.clusters)

    cat_df = pd.read_parquet(args.schema_catalog)
    records = cat_df.to_dict(orient="records")
    extra_quarantine = load_extra_quarantine_keys(args.audit_json)
    if allowed_r2_keys is not None:
        admitted_preview, _ = group_and_filter_chunked_archives(
            records,
            extra_quarantine=extra_quarantine,
            max_archive_gib=float(args.max_archive_gib),
            categories=selected_cats,
            enforce_license_gate=not bool(args.allow_license_restricted_zero_pii),
        )
        assert_r2_keys_group_closure(
            allowed_r2_keys,
            part_groups={
                arch.base_key: [p.r2_key for p in arch.parts] for arch in admitted_preview
            },
        )
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        max_rps=float(args.max_rps),
    )

    catalog = run_chunked_normalization(
        records,
        client=client,
        stage_dir=args.stage_dir,
        bucket=args.bucket,
        categories=selected_cats,
        max_archive_gib=float(args.max_archive_gib),
        min_free_gib=float(args.min_free_gib),
        upload=bool(args.upload),
        keep_local=bool(args.keep_local or not args.upload),
        resume=bool(args.resume),
        only_stale=bool(args.only_stale),
        limit=int(args.limit),
        extra_quarantine=extra_quarantine,
        eavs_data_dir=args.eavs_data_dir,
        corpora_root=args.corpora_root,
        allowed_r2_keys=allowed_r2_keys,
        allowed_clusters=allowed_clusters,
        enforce_license_gate=not bool(args.allow_license_restricted_zero_pii),
    )

    out_cat = args.out_catalog or (args.stage_dir / "chunked_silver_catalog.v1.json")
    out_cat.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(json.dumps(catalog, indent=2, sort_keys=True) + "\n", out_cat)
    print(json.dumps(catalog["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
