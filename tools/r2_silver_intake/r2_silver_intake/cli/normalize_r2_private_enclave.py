#!/usr/bin/env python3
"""Wave 4E private-enclave Silver Parquet normalizer (``silver_private/v1/``).

Reads ``schema_catalog.parquet`` produced by ``probe_r2_archive.py``, selects all
terms-restricted and still-quarantined PII assets (both multi-part ``.partNNN`` chunked
archives and single objects, strictly excluding synthetic Census DAS ``PPMF20_*`` /
``das_ppmf_replicate``, mislabeled mirrors, ``skip_already_parquet``, and Wave 4C
already-rescued public false positives), and normalizes them into a **physically separate
private-enclave prefix ``silver_private/v1/``** inside private R2 bucket
``dad-spicygov-raw``.

Design & privacy invariants:
- Physical prefix isolation: every emitted Parquet and ``.sha256.json`` receipt lives
  strictly under ``silver_private/v1/{tabular,geojson,cvr_canonical,pdf_reports}/``.
- Explicit enclave stamp: every ``.sha256.json`` receipt and the output catalog JSON carry
  ``"enclave_classification": "private_enclave_do_not_publish_public"`` and
  ``"silver_prefix": "silver_private/v1"`` so downstream public Gold marts can never
  accidentally publish enclave data publicly.
- High-signal enclave fidelity: private voter/absentee/cure/RDH/SWDB/finance tables and
  private GIS layers retain their full source columns inside ``silver_private/v1/``; CVR
  sources remain strictly aggregated into ``CVR_CANONICAL_COLUMNS`` with
  ``reconciled_vs_official=False`` and zero raw ballot IDs.
- Bounded RAM & disk safety: large delimited files (> 15 MiB) and chunked voter-roll
  members stream directly through DuckDB CLI (``duckdb -no-init -dark-mode``) to ZSTD
  Parquet; GIS layers stream via DuckDB spatial ``ST_Read`` with
  ``SET geometry_always_xy = true;`` and WGS84 reprojection; ``assert_disk_headroom``
  (>= 25 GiB free) is enforced before every file/archive, and all temp files are deleted
  immediately in ``finally:`` blocks.
"""

from __future__ import annotations

import argparse
import bz2
import codecs
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
from typing import Any
import zipfile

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
from r2_silver_intake.cli._runner_common import (
    _PROVENANCE_NULL_EXCLUDE_COLS,
    CsvStreamResult,
    adapter_parser_version,
    add_selective_replay_args,
    are_archive_receipts_complete,
    assert_r2_keys_group_closure,
    build_pdf_source_urls,
    duckdb_spatial_to_geojson_parquet,
    duckdb_stream_csv_to_parquet,
    emit_census_cd_pl_zip_parquets,
    extract_df_gap_meta,
    is_output_fresh,
    load_r2_keys_file,
    matches_selective_filters,
    merge_pdf_receipt_shas,
    parse_clusters_arg,
    read_delimited_text_checked,
    resolve_canonical_header_override,
    resolve_override,
    stamp_silver_receipt_v2,
)
from r2_silver_intake.cli.normalize_r2_chunked import (
    _SKIP_ARCHIVE_MEMBER_EXTS,
    PART_KEY_RE,
    ChunkedArchive,
    ChunkPart,
    _check_part_contiguity,
    _collapse_cvr_frames,
    _concat_parquet_files_streaming,
    _infer_source_trust,
    _iter_text_lines_from_binary_stream,
    reassemble_archive_streaming,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    _coerce_frame_to_arrow_strings,
    _deduplicate_columns,
    _infer_state_abbr,
    _slug,
    _upload_silver_pair,
)
from r2_silver_intake.cli.probe_r2_archive import (
    load_extra_quarantine_keys,
    resolve_local_asset_path,
)
from r2_silver_intake.common import (
    assert_disk_headroom,
    receipt_path_for,
    verify_parquet_receipt,
)
from r2_silver_intake.intake.adapters.archive_unpacker import (
    PREFLIB_EXTS,
    _is_cvr_manifest_or_config_member,
    _is_non_cvr_summary_member,
    _looks_dominion_4row_lines,
    _merge_dominion_manifest_dict,
    _safe_rel_path,
    _sanitize_cvr_frame,
    _text_sample_looks_cvr,
    _write_stream_to_safe_path,
    inspect_and_classify_zip,
    is_ballot_level_cvr_dataframe,
    is_macos_junk_member,
    parse_cvr_path,
    parse_preflib_toi_bytes,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
    _member_basename_lower,
    accumulate_dominion_json_cvr_into,
    accumulate_nist_or_hart_xml_into,
    aggregate_dominion_4row_csv,
    aggregate_ess_flat_csv,
    aggregate_ess_xlsx_cvr,
    aggregate_macomb_jsonl_cvr,
    aggregate_nist_or_hart_xml,
    apply_candidacy_id_lookup,
    finalize_dominion_json_counts,
    finalize_nist_or_hart_xml_counts,
    is_cvr_lookup_member,
    is_excel_payload_bytes,
    load_candidacy_id_lookup,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
)
from r2_silver_intake.intake.adapters.json_structured import (
    classify_json_payload,
    is_control_metadata_json,
    parse_esri_json_to_geojson_df,
    parse_structured_json_table,
    parse_tally_enr_json,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    PdfExtractionResult,
    extract_pdf_document,
    extract_pdf_pages_poppler,
    parse_layout_table_rows,
    pdf_results_to_frames,
)
from r2_silver_intake.intake.adapters.tabular import (
    normalize_empty_strings_to_null,
    read_excel_workbook_calamine,
)
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MIRROR_INNER_DUPLICATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    extract_election_years,
    lookup_known_encrypted_archive_entry,
    lookup_known_mirror_entry,
)
from r2_silver_intake.intake.pii_policy import (
    PRIVATE_RESTRICTED_LICENSE,
    classify_pii_columns,
    is_license_restricted,
)
from r2_silver_intake.intake.registry import canonical_header_sig, normalize_col_name
from r2_silver_intake.intake.schema_probe import (
    probe_csv_dialect_and_header,
    sanitize_preview_text,
    sniff_csv_header_and_dialect,
)
from r2_silver_intake.intake.writers import write_silver_parquet
from r2_silver_intake.io_utils import (
    apply_arrow_schema,
    apply_default_file_mode,
    decode_text_bytes,
    detect_bomless_utf16,
    file_sha256,
    write_parquet_atomic,
    write_text_atomic,
)

PRIVATE_SILVER_PREFIX: str = "silver_private/v1"
ENCLAVE_CLASSIFICATION: str = "private_enclave_do_not_publish_public"

DEFAULT_MIN_FREE_GIB: float = 25.0
DEFAULT_MAX_ARCHIVE_GIB: float = 3.0
DUCKDB_LARGE_CSV_THRESHOLD_BYTES: int = 15 * 1024 * 1024
DUCKDB_LARGE_GIS_THRESHOLD_BYTES: int = 25 * 1024 * 1024
MAX_BZ2_UNPACKED_BYTES: int = 8 * (1024**3)
DUCKDB_MAX_LINE_SIZE: int = 10_485_760

_SIDECAR_SUFFIXES: tuple[str, ...] = (".parts.json", ".manifest.json", ".sha256.json")
_EXCLUDED_PPMF_RE = re.compile(r"(?:das_ppmf_replicate|ppmf20_)", re.IGNORECASE)
_EXCLUDED_RIND_RE = re.compile(r"(?:tarrant_2024g_ballots|openstates_pgdump)", re.IGNORECASE)
_MISLABEL_AUDIT_VERDICTS: frozenset[str] = frozenset(
    {
        "MISLABELED_STATE",
        "MISLABELED_CYCLE",
        "EMPTY_OR_CORRUPT",
        "DUPLICATE_MIRROR_CVR",
        "ENCRYPTED_ARCHIVE",
    }
)

_CENSUS_PL_ZIP_RE = re.compile(r"(?:^|/)[a-z]{2}2020\.(?:pl|cd\d+)\.zip$", re.IGNORECASE)
_CENSUS_GEO_MEMBER_RE = re.compile(r"geo2020\.(?:pl|cd\d+)$", re.IGNORECASE)
_STRIP_EXT_RE = re.compile(
    r"\.(?:tar\.gz|tar\.xz|tar\.bz2|tgz|csv\.gz|csv\.bz2|tsv\.gz|tsv\.bz2|txt\.gz|txt\.bz2|"
    r"geojson\.gz|esri\.json\.gz|jsonl\.gz|ndjson\.gz|json\.gz|gpkg\.gz|kml\.gz|xml\.gz|"
    r"zip|tar|csv|tsv|txt|dat|tab|xlsx|xls|xlsm|pdf|geojson|jsonl|ndjson|json|gpkg|shp|kml|"
    r"fgb|xml|parquet|bz2|gz|xz)$",
    re.IGNORECASE,
)

_VOTER_OR_ABSENTEE_PATH_MARKERS: tuple[str, ...] = (
    "voter_file",
    "voterfile",
    "ncvoter",
    "vr_snapshot",
    "voter_roll",
    "voter_list",
    "voter_history",
    "voter_reg",
    "removed_voters",
    "st_ca_swdb_svra",
    "_srprec",
    "vrdb",
    "absentee",
    "provisional_",
    "nc_provisional",
    "registrationrepair",
    "registration_repair",
    "cure_agg",
    "mail_cure",
    "nvra",
    "pdb2026",
    "ny_socrata",
    "mail_ballot",
    "early_voting_roster",
    "poll_book",
    "pollbook",
)

_EXPLICIT_CVR_PATH_MARKERS: tuple[str, ...] = (
    "ak_cvr_rcv_summary",
    "clark_nv_cvr_forensics",
    "travis_2020g_g20cvr",
    "tier7_hcr_gov_cvr",
    "minneapolis_rcv_cvr",
    "minneapolis_official_cvr",
    "votedatabase_cvr_mirror",
    "/cvr/",
    "_cvr",
    "cvr_",
    "g20cvr",
    "cast_vote_record",
    "castvoterecord",
)

_CVR_DOC_SKIP_MARKERS: tuple[str, ...] = (
    "readme",
    "codebook",
    "guide",
    "license",
    "instructions",
    "manifest",
    "checksum",
    "sha256",
    "md5sum",
)

_PROSE_TXT_MARKERS: tuple[str, ...] = (
    "readme",
    "license",
    "codebook",
    "notes",
    "metadata",
    "documentation",
    "changelog",
    "instructions",
    "about",
    "manifest",
    "copying",
)

_AGG_SUMMARY_METRIC_COLS: frozenset[str] = frozenset(
    {
        "votes",
        "total_votes",
        "vote_count",
        "ballots_cast",
        "total_ballots",
        "residual_votes",
        "overvotes",
        "undervotes",
        "turnout",
        "turnout_pct",
        "round_1",
        "round_2",
        "round1",
        "round2",
    }
)

_VOTER_ROLL_PII_COL_EXACT: frozenset[str] = frozenset(
    {
        "voter_id",
        "voterid",
        "voter_reg_num",
        "voter_registration_number",
        "voter_registration_num",
        "voter_reg_id",
        "state_voter_id",
        "county_voter_id",
        "sos_voterid",
        "sos_voter_id",
        "ncid",
        "vuid",
        "voter_record_num",
        "voter_record",
        "first_name",
        "firstname",
        "firstn",
        "fname",
        "last_name",
        "lastname",
        "lastn",
        "lname",
        "middle_name",
        "middlename",
        "middlen",
        "mname",
        "full_name",
        "voter_name",
        "name_suffix",
        "res_address",
        "residential_address",
        "residence_address",
        "res_addr",
        "mail_address",
        "mailing_address",
        "mail_addr",
        "ballot_address",
        "street_address",
        "home_address",
        "address_line1",
        "address_line_1",
        "res_city",
        "res_zip",
        "mailing_city",
        "mailing_zip",
        "mcity",
        "mzip",
        "stname",
        "street_name",
        "dob",
        "date_of_birth",
        "birth_date",
        "birthdate",
        "yob",
        "year_of_birth",
        "birth_year",
        "birthyear",
        "phone",
        "phone_number",
        "telephone",
        "email",
        "email_address",
        "ssn",
        "social_security",
        "drivers_license",
        "dl_number",
        "voterstat",
        "voterupdt",
        "lastvote",
        "mail_ballot_sent_date",
        "mail_ballot_receive_date",
        "in_person_vote_date",
        "ballot_sent_date",
        "ballot_return_date",
        "ballot_received_date",
    }
)

_VOTER_ROLL_PII_COL_SUBSTR_RE = re.compile(
    r"(?:^|_)(?:voter_?id|voter_?reg|first_?name|last_?name|middle_?name|"
    r"res_?addr|mail(?:ing)?_?addr|street_?addr|ballot_?addr|"
    r"date_?of_?birth|birth_?date|year_?of_?birth|birth_?year|"
    r"social_?sec|driver_?lic)(?:$|_)",
    re.IGNORECASE,
)

_CAMEL_SPLIT_1_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_SPLIT_2_RE = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_DATA_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)%?$")
_DATA_DATE_RE = re.compile(
    r"^(?:\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?)?)$"
)
_COUNTY_CODE_RE = re.compile(r"^[A-Z]{2,4}$")
_SYNTHETIC_COL_RE = re.compile(r"^col_(\d+)$")

_KNOWN_HEADER_TOKENS: frozenset[str] = frozenset(
    {
        "voter_id",
        "county",
        "county_code",
        "county_name",
        "county_desc",
        "precinct",
        "precinct_name",
        "first_name",
        "last_name",
        "middle_name",
        "votes",
        "total_votes",
        "candidate",
        "candidate_name",
        "contest",
        "contest_name",
        "office",
        "office_name",
        "party",
        "ballot",
        "ballot_style",
        "state",
        "state_abbr",
        "district",
        "geoid",
        "geoid20",
        "fips",
        "date",
        "status",
        "address",
        "res_address",
        "city",
        "zip",
        "email",
        "phone",
        "election",
        "election_name",
        "election_date",
        "name",
        "id",
        "code",
        "total",
        "registered",
        "registered_voters",
        "turnout",
        "ward",
        "municipality",
        "vuid",
        "srprec",
        "svprec",
        "fileid",
        "sumlev",
    }
)

_GIS_FEATURE_ID_CANDS: tuple[str, ...] = (
    "id",
    "feature_id",
    "fid",
    "objectid",
    "geoid",
    "geoid20",
    "geoid10",
    "srprec",
    "vtdst20",
    "pctkey",
)

_GIS_EXTS: frozenset[str] = frozenset(
    {".shp", ".dbf", ".shx", ".prj", ".cpg", ".sbn", ".sbx", ".gpkg", ".kml", ".fgb", ".geojson"}
)
_TABULAR_TEXT_EXTS: tuple[str, ...] = (
    ".csv",
    ".tsv",
    ".txt",
    ".dat",
    ".tab",
    ".csv.gz",
    ".tsv.gz",
    ".txt.gz",
    ".csv.bz2",
    ".tsv.bz2",
    ".txt.bz2",
)

_REDACT_PATH_RE = re.compile(
    r"(?:/(?:Users|home|private/tmp|tmp)/\S+|~/\S+|\.(?:gemini|anti" + r"gravity)\S*)"
)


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


def _redact_error(exc: Exception | str, *, max_len: int = 180) -> str:
    raw = str(exc)
    redacted = _REDACT_PATH_RE.sub("<REDACTED>", raw)
    return sanitize_preview_text(redacted)[:max_len]


def _assert_private_silver_key(silver_r2_key: str) -> None:
    if not silver_r2_key.startswith(f"{PRIVATE_SILVER_PREFIX}/"):
        raise ValueError(
            f"Refusing non-enclave output key {silver_r2_key!r}; "
            f"expected prefix {PRIVATE_SILVER_PREFIX}/"
        )


def private_slug(r2_key: str, source_group: str = "", max_len: int = 56) -> str:
    """Build a deterministic, collision-free filename stem for one private enclave asset."""
    parts = [p for p in r2_key.strip("/").split("/") if p]
    leaf = parts[-1] if parts else "item"
    stem = _STRIP_EXT_RE.sub("", leaf)
    grp = _slug(source_group, max_len=20) if source_group else ""
    leaf_slug = _slug(stem, max_len=28)
    h8 = hashlib.sha256(r2_key.encode("utf-8")).hexdigest()[:8]
    pieces = [p for p in (grp, leaf_slug) if p]
    if len(pieces) == 2 and pieces[0] in pieces[1]:
        pieces = [pieces[1]]
    body = "_".join(pieces)[: max(max_len - 9, 12)].rstrip("_") or "item"
    return f"{body}_{h8}"


def _parse_catalog_columns(row: Mapping[str, Any]) -> list[str]:
    cols: list[str] = []
    for field in ("columns_json", "pii_columns_json"):
        raw = row.get(field)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    for item in parsed:
                        s = str(item)
                        if s and s not in cols:
                            cols.append(s)
            except json.JSONDecodeError:
                pass
        elif isinstance(raw, list):
            for item in raw:
                s = str(item)
                if s and s not in cols:
                    cols.append(s)
    return cols


def load_skip_keys_json(skip_keys_path: Path | None) -> set[str]:
    """Load optional already-rescued or explicitly skipped R2 keys from a JSON file."""
    if skip_keys_path is None or not skip_keys_path.is_file():
        return set()
    doc = json.loads(skip_keys_path.read_text(encoding="utf-8"))
    out: set[str] = set()
    if isinstance(doc, list):
        for item in doc:
            if isinstance(item, str) and item.strip():
                out.add(item.strip())
            elif isinstance(item, dict) and item.get("r2_key"):
                out.add(str(item["r2_key"]).strip())
        return out
    if isinstance(doc, dict):
        for field in ("keys", "skip_keys", "rescued_keys", "r2_keys"):
            vals = doc.get(field)
            if isinstance(vals, list):
                out.update(str(v).strip() for v in vals if str(v).strip())
        # Also allow passing a Wave 4C catalog JSON directly to skip rescued keys.
        phases = doc.get("phases")
        if isinstance(phases, dict):
            for phase_val in phases.values():
                if not isinstance(phase_val, dict):
                    continue
                for art in phase_val.get("artifacts") or ():
                    if isinstance(art, dict) and art.get("source_r2_key"):
                        out.add(str(art["source_r2_key"]).strip())
    return out


# ---------------------------------------------------------------------------
# Selection & Chunked/Single Partitioning
# ---------------------------------------------------------------------------


def _always_excluded_reason(
    r2_key: str,
    row: Mapping[str, Any],
    *,
    extra_quarantine: Mapping[str, str],
    skip_keys: set[str],
) -> str:
    """Return a non-empty exclusion reason if ``r2_key`` must NEVER enter ``silver_private/v1/``."""
    if not r2_key:
        return "empty_r2_key"
    low = r2_key.lower()
    route = _clean_str(row.get("route")).lower()
    q_reason = _clean_str(row.get("quarantine_reason"))
    q_low = q_reason.lower()

    if r2_key in skip_keys:
        return "explicit_skip_key"
    if low.endswith(_SIDECAR_SUFFIXES):
        return "sidecar_metadata"
    if low.startswith(("manifests/", "silver/", "silver_private/", "companions-cache/")):
        return "control_or_cache_prefix"
    if low == "readme.md":
        return "control_or_cache_prefix"
    if route in ("skip_already_parquet", "skip_control_plane"):
        return route
    mislabel_entry = lookup_known_mirror_entry(r2_key, KNOWN_MISLABELED_MIRROR_KEYS)
    if mislabel_entry is not None:
        return f"known_mislabeled:{mislabel_entry[0]}"
    dup_entry = lookup_known_mirror_entry(r2_key, KNOWN_DUPLICATE_MIRROR_KEYS)
    if dup_entry is not None:
        return f"known_duplicate:{dup_entry[0]}"
    inner_dup_entry = lookup_known_mirror_entry(r2_key, KNOWN_MIRROR_INNER_DUPLICATES)
    if inner_dup_entry is not None:
        return f"known_duplicate:{inner_dup_entry[0]}"
    enc_entry = lookup_known_encrypted_archive_entry(r2_key)
    if enc_entry is not None:
        return f"known_encrypted:{enc_entry[0]}"
    if route == "quarantine_mislabel":
        return "quarantine_mislabel"
    if any(
        tok in q_low
        for tok in (
            "mislabeled_",
            "empty_or_corrupt",
            "duplicate_mirror_cvr",
            "exact_inner_duplicate",
            "encrypted_archive",
        )
    ):
        return f"quarantine_reason:{q_reason}"
    if extra_quarantine.get(r2_key) in _MISLABEL_AUDIT_VERDICTS:
        return f"audit_mislabel:{extra_quarantine[r2_key]}"
    if _EXCLUDED_PPMF_RE.search(r2_key):
        return "excluded_synthetic_ppmf"
    if _EXCLUDED_RIND_RE.search(r2_key):
        return "excluded_rind_raw_only"
    return ""


def _is_private_enclave_row(
    row: Mapping[str, Any],
    *,
    enforce_license_gate: bool = True,
) -> tuple[bool, str]:
    """Return ``(selected, reason)`` implementing the enclave inclusion policy."""
    rk = _clean_str(row.get("r2_key"))
    lic = _clean_str(row.get("license_class")).lower()
    route = _clean_str(row.get("route")).lower()
    s_group = _clean_str(row.get("source_group"))
    q_reason = _clean_str(row.get("quarantine_reason"))

    if enforce_license_gate and is_license_restricted(lic):
        return True, PRIVATE_RESTRICTED_LICENSE

    if route == "quarantine_pii_restricted" or is_license_restricted(lic):
        if rk in KNOWN_MANUAL_REVIEW_GATES:
            return True, f"quarantine_pii_manual_gate:{KNOWN_MANUAL_REVIEW_GATES[rk][0]}"
        if q_reason:
            return True, f"quarantine_pii_reason:{q_reason}"
        catalog_cols = _parse_catalog_columns(row)
        policy = classify_pii_columns(
            catalog_cols,
            r2_key=rk,
            license_class=lic,
            source_group=s_group,
            enforce_license_gate=enforce_license_gate,
        )
        if not policy["admissible"]:
            return True, f"quarantine_pii_inadmissible:{policy['reason']}"
        if not catalog_cols:
            # Wave 4C Phase B kept empty_catalog_columns_fail_closed quarantined.
            return True, "quarantine_pii_empty_catalog_cols"
        return False, "already_rescued_in_public_silver"

    return False, "not_private_enclave"


def select_private_enclave_targets(
    records: Sequence[Mapping[str, Any]],
    *,
    extra_quarantine: Mapping[str, str] | None = None,
    skip_keys: set[str] | frozenset[str] | None = None,
    max_archive_gib: float = DEFAULT_MAX_ARCHIVE_GIB,
    only: str = "all",
    limit: int = 0,
    enforce_license_gate: bool = True,
) -> tuple[list[ChunkedArchive], list[dict[str, Any]], list[dict[str, Any]]]:
    """Select private-enclave targets and partition cleanly into chunked archives & single files."""
    extra_q = dict(extra_quarantine or {})
    skip_set = set(skip_keys or ())
    max_archive_bytes = int(float(max_archive_gib) * (1024**3)) if max_archive_gib > 0 else 0

    part_groups: dict[str, list[tuple[ChunkPart, Mapping[str, Any]]]] = defaultdict(list)
    seen_part_keys: set[str] = set()
    single_candidates: list[dict[str, Any]] = []
    seen_single_keys: set[str] = set()
    excluded: list[dict[str, Any]] = []

    for row in records:
        rk = _clean_str(row.get("r2_key"))
        if not rk:
            continue
        low = rk.lower()
        lic = _clean_str(row.get("license_class")).lower()
        route = _clean_str(row.get("route")).lower()
        is_priv_or_pii = is_license_restricted(lic) or route == "quarantine_pii_restricted"

        # Always ignore sidecar manifests/receipts.
        if low.endswith(_SIDECAR_SUFFIXES):
            if is_priv_or_pii:
                excluded.append({"r2_key": rk, "kind": "sidecar", "reason": "sidecar_metadata"})
            continue

        part_match = PART_KEY_RE.match(rk)
        if part_match:
            if rk in seen_part_keys:
                continue
            seen_part_keys.add(rk)
            base_key = part_match.group("base")
            part_num = int(part_match.group("num"))
            part_groups[base_key].append(
                (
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
                    ),
                    row,
                )
            )
            continue

        if rk in seen_single_keys:
            continue
        seen_single_keys.add(rk)

        excl_reason = _always_excluded_reason(rk, row, extra_quarantine=extra_q, skip_keys=skip_set)
        if excl_reason:
            if (
                is_priv_or_pii
                or excl_reason
                in (
                    "excluded_synthetic_ppmf",
                    "excluded_rind_raw_only",
                    "explicit_skip_key",
                )
                or excl_reason.startswith(
                    ("known_mislabeled:", "known_duplicate:", "known_encrypted:")
                )
            ):
                excluded.append({"r2_key": rk, "kind": "single", "reason": excl_reason})
            continue

        selected, sel_reason = _is_private_enclave_row(
            row, enforce_license_gate=enforce_license_gate
        )
        if not selected:
            if sel_reason == "already_rescued_in_public_silver":
                excluded.append({"r2_key": rk, "kind": "single", "reason": sel_reason})
            continue

        entry = dict(row)
        entry["_enclave_selection_reason"] = sel_reason
        single_candidates.append(entry)

    # Evaluate grouped chunked archives.
    chunked_archives: list[ChunkedArchive] = []
    for base_key in sorted(part_groups.keys()):
        items = sorted(part_groups[base_key], key=lambda it: (it[0].part_index, it[0].r2_key))
        parts_sorted = [it[0] for it in items]
        part_rows = [it[1] for it in items]
        total_bytes = sum(p.stored_bytes for p in parts_sorted)

        any_enclave = False
        rescued_reason = ""
        for pr in part_rows:
            ok_sel, rsn = _is_private_enclave_row(pr, enforce_license_gate=enforce_license_gate)
            if ok_sel:
                any_enclave = True
                break
            if rsn == "already_rescued_in_public_silver":
                rescued_reason = rsn

        # Check hard exclusions on base_key and every part.
        hard_excl = ""
        if base_key in skip_set:
            hard_excl = "explicit_skip_key"
        elif (
            mislabel_entry := lookup_known_mirror_entry(base_key, KNOWN_MISLABELED_MIRROR_KEYS)
        ) is not None:
            hard_excl = f"known_mislabeled:{mislabel_entry[0]}"
        elif (
            dup_entry := lookup_known_mirror_entry(base_key, KNOWN_DUPLICATE_MIRROR_KEYS)
        ) is not None:
            hard_excl = f"known_duplicate:{dup_entry[0]}"
        elif (
            inner_dup_entry := lookup_known_mirror_entry(base_key, KNOWN_MIRROR_INNER_DUPLICATES)
        ) is not None:
            hard_excl = f"known_duplicate:{inner_dup_entry[0]}"
        elif (enc_entry := lookup_known_encrypted_archive_entry(base_key)) is not None:
            hard_excl = f"known_encrypted:{enc_entry[0]}"
        elif extra_q.get(base_key) in _MISLABEL_AUDIT_VERDICTS:
            hard_excl = f"audit_mislabel:{extra_q[base_key]}"
        elif _EXCLUDED_PPMF_RE.search(base_key):
            hard_excl = "excluded_synthetic_ppmf"
        elif _EXCLUDED_RIND_RE.search(base_key):
            hard_excl = "excluded_rind_raw_only"
        else:
            for part, pr in items:
                p_excl = _always_excluded_reason(
                    part.r2_key, pr, extra_quarantine=extra_q, skip_keys=skip_set
                )
                if p_excl:
                    hard_excl = p_excl
                    break

        if hard_excl:
            if (
                any_enclave
                or hard_excl
                in (
                    "excluded_synthetic_ppmf",
                    "excluded_rind_raw_only",
                    "explicit_skip_key",
                )
                or hard_excl.startswith(
                    ("known_mislabeled:", "known_duplicate:", "known_encrypted:")
                )
            ):
                excluded.append(
                    {
                        "r2_key": base_key,
                        "kind": "chunked",
                        "part_count": len(parts_sorted),
                        "total_bytes": total_bytes,
                        "reason": hard_excl,
                    }
                )
            continue

        if not any_enclave:
            if rescued_reason:
                excluded.append(
                    {
                        "r2_key": base_key,
                        "kind": "chunked",
                        "part_count": len(parts_sorted),
                        "total_bytes": total_bytes,
                        "reason": rescued_reason,
                    }
                )
            continue

        contig_ok, contig_reason = _check_part_contiguity([p.part_index for p in parts_sorted])
        if not contig_ok:
            excluded.append(
                {
                    "r2_key": base_key,
                    "kind": "chunked",
                    "part_count": len(parts_sorted),
                    "total_bytes": total_bytes,
                    "reason": contig_reason,
                }
            )
            continue

        if max_archive_bytes > 0 and total_bytes > max_archive_bytes:
            excluded.append(
                {
                    "r2_key": base_key,
                    "kind": "chunked",
                    "part_count": len(parts_sorted),
                    "total_bytes": total_bytes,
                    "reason": "exceeds_max_archive_gib",
                }
            )
            continue

        s_group = next((p.source_group for p in parts_sorted if p.source_group), "private_chunked")
        s_trust = _infer_source_trust(
            base_key,
            s_group,
            next((p.source_trust for p in parts_sorted if p.source_trust), ""),
        )
        chunked_archives.append(
            ChunkedArchive(
                base_key=base_key,
                slug=private_slug(base_key, s_group),
                category="private_enclave",
                source_group=s_group,
                source_trust=s_trust,
                parts=tuple(parts_sorted),
                total_bytes=total_bytes,
            )
        )

    single_candidates.sort(key=lambda r: _clean_str(r.get("r2_key")))

    if only == "chunked":
        single_candidates = []
    elif only == "singles":
        chunked_archives = []

    if limit > 0:
        kept_chunked = chunked_archives[:limit]
        rem = max(0, limit - len(kept_chunked))
        kept_singles = single_candidates[:rem]
        chunked_archives = kept_chunked
        single_candidates = kept_singles

    return chunked_archives, single_candidates, excluded


# ---------------------------------------------------------------------------
# Private-Enclave Receipt & Upload Helpers
# ---------------------------------------------------------------------------


def _write_private_enclave_receipt(
    pq_path: Path,
    *,
    silver_r2_key: str,
    source_urls: Sequence[str],
    entity_grain: str,
    raw_sha256: str | Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    adapter_id: str = "private_enclave",
    conservation: Mapping[str, Any] | None = None,
) -> tuple[Path, Path]:
    """Emit a unified ``silver_receipt.v2`` stamped for ``silver_private/v1/``."""
    _assert_private_silver_key(silver_r2_key)
    apply_default_file_mode(pq_path)
    row_count = int(pq.read_metadata(pq_path).num_rows)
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
        visibility="private",
        parser_version=adapter_parser_version(adapter_id),
        adapter_id=adapter_id,
        conservation=eff_conservation,
        silver_r2_key=silver_r2_key,
        enclave_classification=ENCLAVE_CLASSIFICATION,
    )


def _stamp_existing_receipt_enclave(rec_path: Path, *, silver_r2_key: str) -> None:
    """Stamp mandatory private-enclave v2 classification and leak-check an existing receipt."""
    _assert_private_silver_key(silver_r2_key)
    payload = json.loads(rec_path.read_text(encoding="utf-8"))
    for bad_key in ("local_path", "output_path", "parquet_path", "stage_dir"):
        payload.pop(bad_key, None)
    pq_path = rec_path.with_name(rec_path.name.removesuffix(".sha256.json"))
    if pq_path.is_file():
        sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
        payload["sha256"] = sha_hex
        payload["parquet_sha256"] = sha_hex
        payload["md5"] = md5_hex
        payload["bytes"] = int(size_bytes)
        payload["size_bytes"] = int(size_bytes)
        if "row_count" in payload:
            payload["rows"] = int(payload["row_count"])
    payload.setdefault("receipt_version", "silver_receipt.v2")
    payload["visibility"] = "private"
    payload.setdefault("parser_version", adapter_parser_version("private_enclave"))
    payload.setdefault("adapter_id", "private_enclave")
    payload.setdefault("raw_input_sha256", payload.get("raw_sha256"))
    payload["enclave_classification"] = ENCLAVE_CLASSIFICATION
    payload["silver_prefix"] = PRIVATE_SILVER_PREFIX
    payload["silver_r2_key"] = silver_r2_key
    extra = payload.get("extra_meta")
    if isinstance(extra, dict):
        extra["enclave_classification"] = ENCLAVE_CLASSIFICATION
        extra["silver_prefix"] = PRIVATE_SILVER_PREFIX
    else:
        payload["extra_meta"] = {
            "enclave_classification": ENCLAVE_CLASSIFICATION,
            "silver_prefix": PRIVATE_SILVER_PREFIX,
        }
    assert_no_private_leaks(payload, label=f"{silver_r2_key}.sha256.json")
    write_text_atomic(json.dumps(payload, indent=2, sort_keys=True) + "\n", rec_path)


def _upload_private_pair(
    client: R2Client | None,
    pq_path: Path,
    rec_path: Path,
    silver_r2_key: str,
    *,
    family: str,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    """Verify private-enclave prefix + leak guard, optionally upload to R2, and return metadata."""
    _assert_private_silver_key(silver_r2_key)
    rec_payload = json.loads(rec_path.read_text(encoding="utf-8"))
    if rec_payload.get("enclave_classification") != ENCLAVE_CLASSIFICATION:
        raise ValueError(f"Missing enclave_classification stamp in {rec_path.name}")
    assert_no_private_leaks(rec_payload, label=f"{silver_r2_key}.sha256.json")
    info = _upload_silver_pair(
        client,
        pq_path,
        rec_path,
        silver_r2_key,
        upload=upload,
        keep_local=keep_local,
    )
    info["family"] = family
    info["enclave_classification"] = ENCLAVE_CLASSIFICATION
    info["silver_prefix"] = PRIVATE_SILVER_PREFIX
    return info


def _coerce_private_tabular_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize data columns to snake_case strings while preserving ``_source_*`` names."""
    clean = df.copy()
    raw_cols = [str(c) for c in clean.columns]
    data_cols = [c for c in raw_cols if not c.startswith("_source_")]
    norm_data = _deduplicate_columns(data_cols)
    data_iter = iter(norm_data)
    used: set[str] = set()
    new_cols: list[str] = []
    for col in raw_cols:
        cand = col if col.startswith("_source_") else next(data_iter)
        final = cand
        suffix = 2
        while final in used:
            final = f"{cand}_{suffix}"
            suffix += 1
        used.add(final)
        new_cols.append(final)
    clean.columns = new_cols
    prov_excl: list[str] = []
    for idx in range(clean.shape[1]):
        col_name = str(clean.columns[idx])
        ser = clean.iloc[:, idx]
        is_prov = col_name.startswith("_source_") or col_name in _PROVENANCE_NULL_EXCLUDE_COLS
        if is_prov:
            prov_excl.append(col_name)
            if pd.api.types.is_object_dtype(ser.dtype) or pd.api.types.is_string_dtype(ser.dtype):
                clean.iloc[:, idx] = ser.map(lambda v: "" if pd.isna(v) else str(v))
        elif pd.api.types.is_object_dtype(ser.dtype) or pd.api.types.is_string_dtype(ser.dtype):
            clean.iloc[:, idx] = pd.Series(
                [pd.NA if pd.isna(v) else str(v) for v in ser.tolist()],
                index=clean.index,
                dtype=pd.StringDtype(),
                name=col_name,
            )
    return normalize_empty_strings_to_null(clean, exclude_cols=prov_excl)


def _emit_private_tabular_df(
    df: pd.DataFrame,
    *,
    stage_dir: Path,
    fname: str,
    source_urls: Sequence[str],
    raw_sha256: str | Mapping[str, str] | None,
    extra_meta: Mapping[str, Any],
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    conservation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    out_dir = stage_dir / "silver_private" / "v1" / "tabular"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pq = out_dir / fname
    silver_key = f"{PRIVATE_SILVER_PREFIX}/tabular/{fname}"
    clean = _coerce_private_tabular_frame(df)
    write_parquet_atomic(clean, out_pq, single_row_group=True)
    pq_p, rec_p = _write_private_enclave_receipt(
        out_pq,
        silver_r2_key=silver_key,
        source_urls=source_urls,
        entity_grain="private_enclave_tabular",
        raw_sha256=raw_sha256,
        extra_meta=extra_meta,
        conservation=conservation,
    )
    return _upload_private_pair(
        client,
        pq_p,
        rec_p,
        silver_key,
        family="tabular",
        upload=upload,
        keep_local=keep_local,
    )


def _emit_private_gis_df(
    df: pd.DataFrame,
    *,
    stage_dir: Path,
    fname: str,
    source_urls: Sequence[str],
    raw_sha256: str | Mapping[str, str] | None,
    extra_meta: Mapping[str, Any],
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    out_dir = stage_dir / "silver_private" / "v1" / "geojson"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pq = out_dir / fname
    silver_key = f"{PRIVATE_SILVER_PREFIX}/geojson/{fname}"
    ordered = df.loc[:, list(GEOJSON_FEATURES_COLUMNS)].copy()
    typed = apply_arrow_schema(ordered, GEOJSON_FEATURES_ARROW_SCHEMA)
    write_parquet_atomic(typed, out_pq, single_row_group=True)
    pq_p, rec_p = _write_private_enclave_receipt(
        out_pq,
        silver_r2_key=silver_key,
        source_urls=source_urls,
        entity_grain="private_enclave_gis",
        raw_sha256=raw_sha256,
        extra_meta={
            **dict(extra_meta),
            "invalid_coord_rows": int((~df["coords_valid"]).sum()),
        },
    )
    return _upload_private_pair(
        client,
        pq_p,
        rec_p,
        silver_key,
        family="geojson",
        upload=upload,
        keep_local=keep_local,
    )


def _emit_private_cvr_df(
    df: pd.DataFrame,
    *,
    stage_dir: Path,
    fname: str,
    source_urls: Sequence[str],
    raw_sha256: str | Mapping[str, str] | None,
    extra_meta: Mapping[str, Any],
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any]:
    out_dir = stage_dir / "silver_private" / "v1" / "cvr_canonical"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pq = out_dir / fname
    silver_key = f"{PRIVATE_SILVER_PREFIX}/cvr_canonical/{fname}"
    # CVRs are ALWAYS strictly aggregated (zero raw ballot IDs, reconciled_vs_official=False).
    final_df = _collapse_cvr_frames([df])
    final_df["reconciled_vs_official"] = False
    pq_p, rec_p = write_silver_parquet(
        final_df,
        out_pq,
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        raw_sha256=raw_sha256,
        visibility="private",
        parser_version=adapter_parser_version("private_cvr"),
        adapter_id="private_cvr",
        silver_r2_key=silver_key,
        enclave_classification=ENCLAVE_CLASSIFICATION,
        conservation={
            "raw_rows": len(final_df),
            "silver_rows": len(final_df),
            "bad_rows": 0,
        },
        extra_meta={
            **dict(extra_meta),
            "enclave_classification": ENCLAVE_CLASSIFICATION,
            "silver_prefix": PRIVATE_SILVER_PREFIX,
            "total_votes_aggregated": int(final_df["votes"].sum()),
            "vendor_formats": sorted(set(final_df["vendor_format"].astype(str))),
        },
    )
    _stamp_existing_receipt_enclave(rec_p, silver_r2_key=silver_key)
    return _upload_private_pair(
        client,
        pq_p,
        rec_p,
        silver_key,
        family="cvr_canonical",
        upload=upload,
        keep_local=keep_local,
    )


# ---------------------------------------------------------------------------
# DuckDB Streaming Helpers (Large CSV/TXT Voter Rolls & Private GIS)
# ---------------------------------------------------------------------------


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _run_duckdb_json(sql: str, *, timeout: float = 600.0) -> list[dict[str, Any]]:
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
            f"DuckDB CLI failed (exit {proc.returncode}): {_redact_error(proc.stderr)}"
        )
    out = (proc.stdout or "").strip()
    if not out:
        return []
    parsed = json.loads(out)
    return parsed if isinstance(parsed, list) else []


_CP1252_UNDEF_TO_CP850: dict[int, str] = {
    0x81: "ü",
    0x8D: "ì",
    0x8F: "Å",
    0x90: "É",
    0x9D: "Ø",
}


def _cp850_undef5_error_handler(exc: UnicodeError) -> tuple[str | bytes, int]:
    """Repair only the 5 bytes undefined in cp1252 using their cp850 glyphs."""
    if isinstance(exc, UnicodeDecodeError) and isinstance(exc.object, (bytes, bytearray)):
        ch = _CP1252_UNDEF_TO_CP850.get(exc.object[exc.start])
        if ch is not None:
            return ch, exc.start + 1
    raise exc


codecs.register_error("_cp850_undef5", _cp850_undef5_error_handler)


def _decode_mixed_line_utf8_cp1252(raw_line: bytes) -> str:
    """Decode one raw byte line: UTF-8, cp1252, targeted 5-byte CP850 repair, UTF-8 replace."""
    try:
        return raw_line.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return raw_line.decode("cp1252")
    except UnicodeDecodeError:
        pass
    try:
        return raw_line.decode("cp1252", errors="_cp850_undef5")
    except UnicodeDecodeError:
        return raw_line.decode("utf-8", errors="replace")


def _decode_private_text_bytes(raw: bytes, *, hint_encoding: str = "") -> str:
    """Decode private text via ``io_utils.decode_text_bytes`` (UTF-16 NUL + cp1252 support).

    Handles:
    - GZIP / BZIP2 unwrapping and fail-closed binary container rejection.
    - UTF-16 (BOM, explicit hint, or BOM-less alternating-NUL) with SQL Server isolated
      ``\\t\\x00\\t`` NULLs (such as NC ``provisional_*.txt(.gz)`` exports).
    - Mixed UTF-8 / cp1252 line-preserving decoding
      (``utf-8 -> cp1252 -> targeted 5-byte CP850 repair -> utf-8(errors="replace")``)
      without mojibake on valid UTF-8 lines or silent row drops.
    """
    payload = raw
    if payload[:2] == b"\x1f\x8b":
        payload = gzip.decompress(payload)
    elif payload[:3] == b"BZh":
        payload = bz2.decompress(payload)
    if not payload:
        return ""
    if payload[:4] in (b"PK\x03\x04", b"PK00", b"%PDF", b"PAR1"):
        raise ValueError("binary_container_not_text")
    if payload[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("ole2_xls_not_text")

    hint_low = hint_encoding.lower().strip()
    utf16_enc: str | None = None
    if payload[:2] in (b"\xff\xfe", b"\xfe\xff"):
        utf16_enc = "utf-16"
    elif hint_low.startswith(("utf-16", "utf_16")):
        if "le" in hint_low:
            utf16_enc = "utf-16-le"
        elif "be" in hint_low:
            utf16_enc = "utf-16-be"
        else:
            utf16_enc = detect_bomless_utf16(payload) or "utf-16"
    elif (bomless_enc := detect_bomless_utf16(payload)) is not None:
        utf16_enc = bomless_enc

    if utf16_enc is not None:
        return decode_text_bytes(payload, hint_encoding=utf16_enc)

    # Non-UTF-16: fast-path pure UTF-8 directly into io_utils.decode_text_bytes;
    # for mixed UTF-8 + cp1252 streams, transcode line-by-line preserving UTF-8 rows cleanly.
    try:
        payload.decode("utf-8")
        return decode_text_bytes(payload, hint_encoding=hint_encoding)
    except UnicodeDecodeError:
        decoded_lines = [
            _decode_mixed_line_utf8_cp1252(ln) for ln in payload.splitlines(keepends=True)
        ]
        joined = "".join(decoded_lines).lstrip("\ufeff")
        return decode_text_bytes(joined.encode("utf-8"), hint_encoding="utf-8")


def _probe_text_stream_encoding(
    path: Path,
    *,
    hint_encoding: str = "",
    scan_bytes: int = 2 * 1024 * 1024,
) -> tuple[str, bool, bool, bool]:
    """Inspect a delimited file for compression, UTF-16 BOM, stray NULs, and UTF-8 vs cp1252.

    Returns ``(encoding, needs_utf8_transcode, is_gz, is_bz2)``.
    """
    with path.open("rb") as fh:
        magic = fh.read(8)
    is_gz = magic[:2] == b"\x1f\x8b"
    is_bz2 = magic[:3] == b"BZh"

    def _open_bin() -> Any:
        if is_gz:
            return gzip.open(path, "rb")
        if is_bz2:
            return bz2.open(path, "rb")
        return path.open("rb")

    with _open_bin() as bfh:
        sample = bfh.read(scan_bytes)

    if not sample:
        return "utf-8", False, is_gz, is_bz2

    hint_low = hint_encoding.lower().strip()
    if sample[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16", True, is_gz, is_bz2

    if hint_low.startswith(("utf-16", "utf_16")):
        if "le" in hint_low:
            return "utf-16-le", True, is_gz, is_bz2
        if "be" in hint_low:
            return "utf-16-be", True, is_gz, is_bz2
        bomless_enc = detect_bomless_utf16(sample)
        return (bomless_enc or "utf-16"), True, is_gz, is_bz2

    if (bomless_enc := detect_bomless_utf16(sample)) is not None:
        return bomless_enc, True, is_gz, is_bz2

    if b"\x00" in sample:
        null_ratio = sample.count(b"\x00") / max(len(sample), 1)
        if null_ratio >= 0.15:
            raise ValueError("binary_null_bytes_in_text")
        # Rare stray NUL bytes inside valid text -> strip via streaming transcode.
        try:
            sample.replace(b"\x00", b"").decode("utf-8")
            return "utf-8", True, is_gz, is_bz2
        except UnicodeDecodeError:
            return "mixed_utf8_cp1252", True, is_gz, is_bz2

    if hint_encoding.lower() in ("latin-1", "latin1", "iso-8859-1", "cp1252", "windows-1252"):
        try:
            codecs.getincrementaldecoder("utf-8")().decode(sample, final=False)
        except UnicodeDecodeError:
            return "mixed_utf8_cp1252", True, is_gz, is_bz2

    try:
        dec = codecs.getincrementaldecoder("utf-8")()
        dec.decode(sample, final=(len(sample) < scan_bytes))
        return "utf-8", False, is_gz, is_bz2
    except UnicodeDecodeError:
        return "mixed_utf8_cp1252", True, is_gz, is_bz2


def _check_control_bytes_probe(probe: str) -> None:
    """Fail closed when >2% of a NUL-stripped probe is non-whitespace control, DEL, or U+FFFD."""
    if not probe:
        return
    ctrl = sum(
        1
        for ch in probe
        if (ord(ch) < 32 and ch not in ("\n", "\r", "\t")) or ch in ("\x7f", "\ufffd")
    )
    if (ctrl / len(probe)) > 0.02:
        raise ValueError("binary_control_bytes_in_text")


def _transcode_mixed_utf8_cp1252_to_utf8_file(
    src_path: Path,
    dest_path: Path,
    *,
    is_gz: bool,
    is_bz2: bool,
) -> Path:
    """Stream-transcode mixed UTF-8 / cp1252 files line-by-line into clean UTF-8 on disk.

    Preserves 100% of rows under bounded O(line) RAM by decoding each line with
    ``utf-8 -> cp1252 -> targeted 5-byte CP850 repair -> utf-8(errors="replace")``, stripping
    BOM/NUL/DOS-EOF artifacts, and enforcing fail-closed NUL and control/DEL/U+FFFD guards
    matching ``decode_text_bytes``.
    """

    def _open_bin() -> Any:
        if is_gz:
            return gzip.open(src_path, "rb")
        if is_bz2:
            return bz2.open(src_path, "rb")
        return src_path.open("rb")

    prev_tail = ""
    total_chars = 0
    total_nulls = 0
    total_non_null_chars = 0
    probe_buf: list[str] = []
    probe_len = 0
    clean_probe_buf: list[str] = []
    clean_probe_len = 0

    try:
        with (
            _open_bin() as bfh,
            dest_path.open("w", encoding="utf-8", newline="") as out_fh,
        ):
            for idx, raw_line in enumerate(bfh):
                line = _decode_mixed_line_utf8_cp1252(raw_line)
                if idx == 0:
                    line = line.lstrip("\ufeff")
                if not line:
                    continue
                if "\x00\x00\x00\x00" in (prev_tail + line):
                    raise ValueError("binary_null_bytes_in_text")
                prev_tail = (prev_tail + line)[-3:]
                total_chars += len(line)
                if "\x00" in line:
                    total_nulls += line.count("\x00")
                if probe_len < 8192:
                    need = 8192 - probe_len
                    piece = line[:need]
                    probe_buf.append(piece)
                    probe_len += len(piece)
                if "\x00" in line:
                    line = line.replace("\x00", "")
                total_non_null_chars += len(line)
                if clean_probe_len < 8192:
                    need_clean = 8192 - clean_probe_len
                    piece_clean = line[:need_clean]
                    clean_probe_buf.append(piece_clean)
                    clean_probe_len += len(piece_clean)
                if "\x1a" in line:
                    line = line.replace("\x1a", "")
                out_fh.write(line)

        if total_chars > 0 and total_nulls > 0:
            probe_str = "".join(probe_buf)
            probe_nulls = probe_str.count("\x00")
            probe_ratio = (probe_nulls / len(probe_str)) if probe_str else 0.0
            total_ratio = total_nulls / total_chars
            if probe_ratio >= 0.01 or total_ratio >= 0.01:
                raise ValueError("binary_null_bytes_in_text")

        clean_probe = "".join(clean_probe_buf)
        if total_non_null_chars <= 8192 and clean_probe.endswith("\x1a"):
            clean_probe = clean_probe.rstrip("\x1a")
        _check_control_bytes_probe(clean_probe)
    except BaseException:
        dest_path.unlink(missing_ok=True)
        raise
    return dest_path


def _transcode_stream_to_utf8_file(
    src_path: Path,
    dest_path: Path,
    *,
    encoding: str,
    is_gz: bool,
    is_bz2: bool,
) -> Path:
    """Stream-transcode UTF-16, mixed cp1252, or stray-NUL text files to clean UTF-8 on disk."""
    if encoding == "mixed_utf8_cp1252":
        return _transcode_mixed_utf8_cp1252_to_utf8_file(
            src_path, dest_path, is_gz=is_gz, is_bz2=is_bz2
        )

    def _open_bin() -> Any:
        if is_gz:
            return gzip.open(src_path, "rb")
        if is_bz2:
            return bz2.open(src_path, "rb")
        return src_path.open("rb")

    is_utf16 = encoding.lower().startswith(("utf-16", "utf_16"))
    prev_tail = ""
    total_chars = 0
    total_nulls = 0
    total_non_null_chars = 0
    probe_buf: list[str] = []
    probe_len = 0
    clean_probe_buf: list[str] = []
    clean_probe_len = 0

    try:
        with (
            _open_bin() as bfh,
            dest_path.open("w", encoding="utf-8", newline="") as out_fh,
        ):
            wrapper = io.TextIOWrapper(bfh, encoding=encoding, errors="replace", newline="")
            try:
                first = True
                while True:
                    chunk = wrapper.read(1 << 20)
                    if not chunk:
                        break
                    if first:
                        chunk = chunk.lstrip("\ufeff")
                        first = False
                    if not chunk:
                        continue
                    if "\x00\x00\x00\x00" in (prev_tail + chunk):
                        raise ValueError("binary_null_bytes_in_text")
                    prev_tail = (prev_tail + chunk)[-3:]
                    total_chars += len(chunk)
                    if "\x00" in chunk:
                        total_nulls += chunk.count("\x00")
                    if probe_len < 8192:
                        need = 8192 - probe_len
                        piece = chunk[:need]
                        probe_buf.append(piece)
                        probe_len += len(piece)
                    if "\x00" in chunk:
                        chunk = chunk.replace("\x00", "")
                    total_non_null_chars += len(chunk)
                    if clean_probe_len < 8192:
                        need_clean = 8192 - clean_probe_len
                        piece_clean = chunk[:need_clean]
                        clean_probe_buf.append(piece_clean)
                        clean_probe_len += len(piece_clean)
                    if "\x1a" in chunk:
                        chunk = chunk.replace("\x1a", "")
                    out_fh.write(chunk)
            finally:
                wrapper.detach()

        if total_chars > 0 and total_nulls > 0:
            probe_str = "".join(probe_buf)
            probe_nulls = probe_str.count("\x00")
            probe_ratio = (probe_nulls / len(probe_str)) if probe_str else 0.0
            total_ratio = total_nulls / total_chars
            if is_utf16:
                if probe_ratio > 0.05 or total_ratio > 0.05:
                    raise ValueError("binary_null_bytes_in_text")
            elif probe_ratio >= 0.01 or total_ratio >= 0.01:
                raise ValueError("binary_null_bytes_in_text")

        clean_probe = "".join(clean_probe_buf)
        if total_non_null_chars <= 8192 and clean_probe.endswith("\x1a"):
            clean_probe = clean_probe.rstrip("\x1a")
        _check_control_bytes_probe(clean_probe)
    except BaseException:
        dest_path.unlink(missing_ok=True)
        raise
    return dest_path


def _transcode_delimited_strict_to_rfc4180_csv(
    src_utf8_path: Path,
    dest_csv_path: Path,
    *,
    delimiter: str = "",
    has_header: bool | None = None,
    skip_rows: int = 0,
    bad_rows_allowed: int = 0,
    r2_key: str = "",
    out_delimiter: str = ",",
) -> tuple[bool, int, int]:
    """Stream-normalize clean UTF-8 delimited text via strict ``csv.reader`` to RFC-4180 CSV.

    Enforces exact column count parity across every non-empty row (never silently drops rows).
    Returns ``(effective_has_header, written_data_rows, bad_rows)``.
    """
    with src_utf8_path.open("r", encoding="utf-8", newline="") as peek_fh:
        head_sample = peek_fh.read(32_768)
    ov = resolve_override(r2_key) if r2_key else None
    delim_hint = (
        ov.delimiter if (ov is not None and ov.delimiter is not None) else delimiter
    ) or None
    probe = probe_csv_dialect_and_header(head_sample, r2_key=r2_key, delimiter=delim_hint)
    eff_delim = (
        ov.delimiter
        if (not delimiter and ov is not None and ov.delimiter is not None)
        else (delimiter or probe.delimiter or ",")
    )
    if has_header is not None:
        eff_has_hdr = bool(has_header)
    elif ov is not None and ov.has_header is not None:
        eff_has_hdr = bool(ov.has_header)
    else:
        eff_has_hdr = bool(probe.has_header)

    eff_skip = max(int(skip_rows), 0)
    use_quote_none = eff_delim == "\t" and not _sample_has_quoted_fields(head_sample, eff_delim)
    quoting_mode = csv.QUOTE_NONE if use_quote_none else csv.QUOTE_MINIMAL
    write_delim = out_delimiter or ","
    write_quoting = csv.QUOTE_ALL if write_delim == "\t" else csv.QUOTE_MINIMAL

    width: int | None = None
    bad_rows = 0
    data_rows = 0
    skipped = 0

    with (
        src_utf8_path.open("r", encoding="utf-8", newline="") as in_fh,
        dest_csv_path.open("w", encoding="utf-8", newline="") as out_fh,
    ):
        reader = csv.reader(in_fh, delimiter=eff_delim, quoting=quoting_mode)
        writer = csv.writer(
            out_fh, delimiter=write_delim, quoting=write_quoting, lineterminator="\n"
        )
        for row in reader:
            if skipped < eff_skip:
                skipped += 1
                continue
            if not row or not any(cell.strip() for cell in row):
                continue
            if width is None:
                width = len(row)
                writer.writerow(row)
                if not eff_has_hdr:
                    data_rows += 1
                continue
            if len(row) != width:
                bad_rows += 1
                if bad_rows > bad_rows_allowed:
                    raise ValueError(f"csv_rejects_exceeded:{bad_rows}>{bad_rows_allowed}")
                continue
            writer.writerow(row)
            data_rows += 1

    return eff_has_hdr, data_rows, bad_rows


def _duckdb_private_csv_to_parquet(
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
    hint_encoding: str = "",
    tmp_root: Path | None = None,
    memory_limit: str = "2GB",
    threads: int = 4,
    timeout: float = 600.0,
) -> CsvStreamResult:
    """Stream any delimited voter/absentee/tabular file directly to ZSTD Parquet via DuckDB CLI.

    Preserves 100% of enclave columns (zero PII blocking), attaches ``_source_r2_key`` and
    ``_source_sha256`` directly inside the DuckDB ``SELECT`` clause, handles UTF-16/stray-NUL
    streaming transcoding, deep ``cp1252`` line-preserving
    ``utf-8 -> cp1252 -> targeted 5-byte CP850 repair -> utf-8(errors="replace")`` fallback,
    and strict Python ``csv.reader`` -> RFC-4180 fallback (with ``rfc4180_quoting=True``)
    enforcing zero silent row drops.
    """
    enc, needs_transcode, is_gz, is_bz2 = _probe_text_stream_encoding(
        csv_path, hint_encoding=hint_encoding
    )

    work_dir = tmp_root if tmp_root is not None else out_parquet.parent
    key_h10 = hashlib.sha256(csv_path.name.encode()).hexdigest()[:10]
    ephemeral_inputs: list[Path] = []
    effective_src = csv_path
    is_utf16_src = enc.startswith("utf-16")
    already_mixed_transcoded = False
    ov = resolve_override(source_r2_key)
    bad_rows_allowed = int(ov.bad_rows_allowed) if ov is not None else 0

    try:
        if needs_transcode:
            transcoded = work_dir / f".transcode_{key_h10}.csv"
            _transcode_stream_to_utf8_file(
                csv_path, transcoded, encoding=enc, is_gz=is_gz, is_bz2=is_bz2
            )
            ephemeral_inputs.append(transcoded)
            effective_src = transcoded
            already_mixed_transcoded = enc == "mixed_utf8_cp1252"
            enc = "utf-8"
        elif is_bz2:
            # DuckDB read_csv handles .gz natively, but unpack .bz2 cleanly in bounded chunks.
            unpacked = work_dir / f".unbz2_{key_h10}.csv"
            written = 0
            with bz2.open(csv_path, "rb") as bz_in, unpacked.open("wb") as out_fh:
                while True:
                    block = bz_in.read(4 * 1024 * 1024)
                    if not block:
                        break
                    written += len(block)
                    if written > MAX_BZ2_UNPACKED_BYTES:
                        raise RuntimeError("bz2_unpacked_exceeds_safety_cap")
                    out_fh.write(block)
            ephemeral_inputs.append(unpacked)
            effective_src = unpacked

        try:
            return duckdb_stream_csv_to_parquet(
                effective_src,
                out_parquet,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_member=source_member,
                delimiter=delimiter,
                has_header=has_header,
                header_override=header_override,
                skip_rows=skip_rows,
                encoding=enc,
                visibility="private",
                filter_subtotals=False,
                memory_limit=memory_limit,
                threads=threads,
                timeout=timeout,
            )
        except (RuntimeError, ValueError) as first_exc:
            if isinstance(first_exc, ValueError) and str(first_exc).startswith(
                (
                    "binary_container_not_text",
                    "ole2_xls_not_text",
                    "binary_null_bytes_in_text",
                    "binary_control_bytes_in_text",
                )
            ):
                raise
            last_exc: Exception = first_exc
            # Fallback 1: deep cp1252 / non-UTF-8 bytes past the 2 MiB probe window
            # (tripping either DuckDB 'File is not latin-1 encoded' / 'Invalid unicode'
            # or store_rejects csv_rejects_exceeded on valid cp1252 rows).
            if not already_mixed_transcoded and not is_utf16_src:
                mixed_utf8 = work_dir / f".transcode_mixed_{key_h10}.csv"
                _transcode_mixed_utf8_cp1252_to_utf8_file(
                    csv_path, mixed_utf8, is_gz=is_gz, is_bz2=is_bz2
                )
                ephemeral_inputs.append(mixed_utf8)
                effective_src = mixed_utf8
                already_mixed_transcoded = True
                enc = "utf-8"
                try:
                    return duckdb_stream_csv_to_parquet(
                        effective_src,
                        out_parquet,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_member=source_member,
                        delimiter=delimiter,
                        has_header=has_header,
                        header_override=header_override,
                        skip_rows=skip_rows,
                        encoding="utf-8",
                        visibility="private",
                        filter_subtotals=False,
                        memory_limit=memory_limit,
                        threads=threads,
                        timeout=timeout,
                    )
                except (RuntimeError, ValueError) as second_exc:
                    last_exc = second_exc

            # Fallback 2: strict Python csv.reader -> canonical RFC-4180 UTF-8 CSV -> DuckDB.
            # Never drops rows silently; fails closed if bad_rows > bad_rows_allowed.
            utf8_plain = effective_src
            if utf8_plain == csv_path and is_gz:
                unpacked_gz = work_dir / f".ungz_{key_h10}.csv"
                _transcode_mixed_utf8_cp1252_to_utf8_file(
                    csv_path, unpacked_gz, is_gz=True, is_bz2=False
                )
                ephemeral_inputs.append(unpacked_gz)
                utf8_plain = unpacked_gz

            rfc_csv = work_dir / f".strict_rfc4180_{key_h10}.csv"
            ephemeral_inputs.append(rfc_csv)
            out_delim_fb2 = ov.delimiter if (ov is not None and ov.delimiter is not None) else ","
            try:
                eff_has_hdr, _n_rows, _n_bad = _transcode_delimited_strict_to_rfc4180_csv(
                    utf8_plain,
                    rfc_csv,
                    delimiter=delimiter,
                    has_header=has_header,
                    skip_rows=skip_rows,
                    bad_rows_allowed=bad_rows_allowed,
                    r2_key=source_r2_key,
                    out_delimiter=out_delim_fb2,
                )
                res = duckdb_stream_csv_to_parquet(
                    rfc_csv,
                    out_parquet,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_member=source_member,
                    delimiter=out_delim_fb2,
                    has_header=eff_has_hdr,
                    header_override=header_override,
                    skip_rows=0,
                    encoding="utf-8",
                    visibility="private",
                    filter_subtotals=False,
                    rfc4180_quoting=True,
                    memory_limit=memory_limit,
                    threads=threads,
                    timeout=timeout,
                )
                total_bad = res.bad_rows + _n_bad
                if total_bad > bad_rows_allowed:
                    out_parquet.unlink(missing_ok=True)
                    raise ValueError(f"csv_rejects_exceeded:{total_bad}>{bad_rows_allowed}")
                return CsvStreamResult(
                    silver_rows=res.silver_rows,
                    bad_rows=total_bad,
                    header_rows=res.header_rows,
                    banner_rows=res.banner_rows + max(int(skip_rows), 0),
                    raw_rows=res.raw_rows + _n_bad,
                    columns=res.columns,
                    bad_rows_allowed=bad_rows_allowed,
                )
            except ValueError as fb2_val_exc:
                if str(fb2_val_exc).startswith(
                    (
                        "csv_rejects_exceeded:",
                        "binary_null_bytes_in_text",
                        "binary_control_bytes_in_text",
                    )
                ):
                    raise
                raise last_exc from None
            except Exception:
                raise last_exc from None
    finally:
        for ep in ephemeral_inputs:
            ep.unlink(missing_ok=True)


def _duckdb_private_gis_to_parquet(
    gis_path: Path,
    out_parquet: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    tmp_root: Path,
    memory_limit: str = "2GB",
    threads: int = 4,
    timeout: float = 600.0,
) -> int:
    """Stream any GIS layer via shared DuckDB spatial reader preserving all enclave columns."""
    return duckdb_spatial_to_geojson_parquet(
        gis_path,
        out_parquet,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        visibility="private",
        tmp_root=tmp_root,
        memory_limit=memory_limit,
        threads=threads,
        timeout=timeout,
    )


def _extract_private_shapefile_zip_to_parquet(
    zf: zipfile.ZipFile,
    *,
    source_r2_key: str,
    source_sha256: str,
    tmp_root: Path,
    out_parquet: Path,
) -> int:
    """Extract all ``.shp``/``.gpkg``/``.kml``/``.fgb`` layers in ``zf`` via DuckDB ST_Read."""
    clean_names = [m for m in zf.namelist() if not is_macos_junk_member(m)]
    shp_members = sorted(n for n in clean_names if n.lower().endswith(".shp"))
    direct_gis = sorted(n for n in clean_names if n.lower().endswith((".gpkg", ".kml", ".fgb")))
    part_pqs: list[Path] = []

    try:
        for s_idx, shp_name in enumerate(shp_members):
            shp_stem = shp_name[:-4].lower()
            layer_dir = tmp_root / f"priv_shp_layer_{s_idx}"
            layer_dir.mkdir(parents=True, exist_ok=True)
            extracted_shp: Path | None = None
            try:
                for member in clean_names:
                    ml = member.lower()
                    if ml.rsplit(".", 1)[0] == shp_stem and ml.endswith(
                        (".shp", ".dbf", ".shx", ".prj", ".cpg", ".sbn", ".sbx")
                    ):
                        dest = layer_dir / _safe_rel_path(member).name
                        with zf.open(member, "r") as src_fh, dest.open("wb") as dst_fh:
                            shutil.copyfileobj(src_fh, dst_fh, length=4 * 1024 * 1024)
                        if ml.endswith(".shp"):
                            extracted_shp = dest
                if extracted_shp is not None:
                    part_pq = tmp_root / f"priv_shp_part_{s_idx}.parquet"
                    n_rows = _duckdb_private_gis_to_parquet(
                        extracted_shp,
                        part_pq,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        tmp_root=tmp_root,
                    )
                    if n_rows > 0:
                        part_pqs.append(part_pq)
            finally:
                shutil.rmtree(layer_dir, ignore_errors=True)

        for g_idx, g_name in enumerate(direct_gis):
            g_dest = tmp_root / f"priv_vec_{g_idx}{Path(g_name).suffix.lower()}"
            try:
                with zf.open(g_name, "r") as src_fh, g_dest.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, length=4 * 1024 * 1024)
                part_pq = tmp_root / f"priv_vec_part_{g_idx}.parquet"
                n_rows = _duckdb_private_gis_to_parquet(
                    g_dest,
                    part_pq,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    tmp_root=tmp_root,
                )
                if n_rows > 0:
                    part_pqs.append(part_pq)
            finally:
                g_dest.unlink(missing_ok=True)

        if not part_pqs:
            return 0
        return _concat_parquet_files_streaming(part_pqs, out_parquet)
    finally:
        for p in part_pqs:
            p.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Private CVR, PDF, & Tabular Helpers
# ---------------------------------------------------------------------------


def _is_voter_or_absentee_path(r2_key: str, source_group: str = "") -> bool:
    hay = f"{r2_key} {source_group}".lower()
    return any(tok in hay for tok in _VOTER_OR_ABSENTEE_PATH_MARKERS)


def _is_explicit_cvr_key(
    r2_key: str,
    *,
    source_group: str = "",
    vendor_hint: str = "",
    route: str = "",
) -> bool:
    if _is_voter_or_absentee_path(r2_key, source_group):
        return False
    low_key = r2_key.lower()
    leaf = low_key.rsplit("/", 1)[-1]
    if leaf.endswith((".pdf", ".shp", ".gpkg", ".geojson", ".geojson.gz")):
        return False
    if any(tok in leaf for tok in _CVR_DOC_SKIP_MARKERS):
        return False
    if route.lower() == "cvr_canonical":
        return True
    if vendor_hint.lower().startswith(
        (
            "dominion_",
            "ess_",
            "hart_verity_",
            "clearballot_",
            "normalized_cvr",
            "macomb_ballot_verifier",
        )
    ):
        return True
    base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", leaf)
    if any(base_no_comp.endswith(ext) for ext in PREFLIB_EXTS):
        return True
    hay = f"{low_key} {source_group.lower()}"
    return any(tok in hay for tok in _EXPLICIT_CVR_PATH_MARKERS)


def _normalize_pii_check_col(col: Any) -> str:
    s = str(col).strip()
    if not s:
        return ""
    s = _CAMEL_SPLIT_1_RE.sub(r"\1_\2", s)
    s = _CAMEL_SPLIT_2_RE.sub(r"\1_\2", s)
    return _NON_ALNUM_RE.sub("_", s.lower()).strip("_")


def _columns_indicate_voter_roll_pii(columns: Sequence[Any]) -> bool:
    """Return True when column headers indicate an individual voter roll / ballot-return log."""
    norm_cols = [_normalize_pii_check_col(c) for c in columns]
    norm_set = {c for c in norm_cols if c and not c.startswith("_source_")}
    if not norm_set:
        return False
    if norm_set & _VOTER_ROLL_PII_COL_EXACT:
        return True
    if any(_VOTER_ROLL_PII_COL_SUBSTR_RE.search(c) for c in norm_set):
        return True
    has_party = bool(norm_set & {"party_affiliation", "party", "voted_party", "voter_party"})
    has_status_or_reg = bool(
        norm_set
        & {
            "voter_status",
            "status_reason",
            "registration_date",
            "reg_date",
            "uocava",
            "uocava_type",
        }
    )
    return has_party and has_status_or_reg


def _columns_indicate_non_cvr_table(columns: Sequence[Any]) -> bool:
    """Return True when columns prove a file is a voter roll or voter-reg aggregate, never a CVR."""
    if _columns_indicate_voter_roll_pii(columns):
        return True
    norm_set = {
        _normalize_pii_check_col(c)
        for c in columns
        if str(c).strip() and not str(c).startswith("_source_")
    }
    # CA SWDB County Voter Registration (CVR) demographic aggregate tables by SRPREC.
    if ({"srprec", "totreg"} <= norm_set) or ({"demf1824", "demm1824"} <= norm_set):
        return True
    if {"chidem", "chirep", "chidcl"} <= norm_set:
        return True
    return False


def _sample_has_quoted_fields(head_text: str, delim: str) -> bool:
    """Return True if delimited sample lines actually wrap fields in matching double quotes."""
    checked = 0
    for ln in head_text.splitlines():
        if not ln.strip():
            continue
        for field in ln.split(delim):
            f = field.strip()
            if len(f) >= 2 and f[0] == '"' and f[-1] == '"':
                return True
        checked += 1
        if checked >= 20:
            break
    return False


def _split_delimited_sample_lines(
    head_text: str,
    delim: str,
    *,
    max_lines: int = 8,
) -> list[list[str]]:
    """Split the first ``max_lines`` non-empty lines of ``head_text`` using ``delim``."""
    non_empty = [ln for ln in head_text.splitlines() if ln.strip()][:max_lines]
    if not non_empty:
        return []
    if delim == "\t" and not _sample_has_quoted_fields(head_text, delim):
        return [ln.split("\t") for ln in non_empty]
    rows: list[list[str]] = []
    for ln in non_empty:
        try:
            parsed = next(csv.reader([ln], delimiter=delim))
        except csv.Error:
            parsed = ln.split(delim)
        rows.append(parsed)
    return rows


def _is_data_like_token(tok: str) -> bool:
    s = tok.strip()
    if not s:
        return False
    return bool(_DATA_NUM_RE.match(s) or _DATA_DATE_RE.match(s))


def _is_headerless_delimited_sample(head_text: str, delim: str) -> bool:
    """Detect headerless CSV/TSV data files whose row 0 is a data record, not column names."""
    rows = _split_delimited_sample_lines(head_text, delim, max_lines=6)
    if not rows:
        return False
    row0 = [c.strip() for c in rows[0]]
    if len(row0) < 2:
        return False

    non_empty = [c for c in row0 if c]
    if not non_empty:
        return False

    # Strong negative guard: recognizable header column names in row 0 mean it IS a header!
    norm_row0 = {_normalize_pii_check_col(c) for c in non_empty}
    if len(norm_row0 & _KNOWN_HEADER_TOKENS) >= 2 or _columns_indicate_voter_roll_pii(non_empty):
        return False

    n_data = sum(1 for c in non_empty if _is_data_like_token(c))
    n_date = sum(1 for c in non_empty if _DATA_DATE_RE.match(c))
    n_non_year_data = sum(
        1
        for c in non_empty
        if _is_data_like_token(c) and not (len(c) == 4 and c.isdigit() and 1900 <= int(c) <= 2100)
    )
    ratio = n_data / max(len(non_empty), 1)

    if len(rows) >= 2 and len(rows[1]) == len(row0):
        row1 = [c.strip() for c in rows[1]]
        same_val_cols = sum(1 for a, b in zip(row0, row1, strict=True) if a and a == b)
        same_data_type_cols = sum(
            1
            for a, b in zip(row0, row1, strict=True)
            if _is_data_like_token(a) and _is_data_like_token(b)
        )
        # Rule 1: >= 30% numeric/date tokens in row 0 (not merely a 4-digit year-column matrix).
        if ratio >= 0.30 and (
            n_non_year_data >= 2 or n_date >= 1 or same_data_type_cols >= 2 or same_val_cols >= 2
        ):
            return True
        # Rule 2: 2-4 letter uppercase county/entity code in col 0 + date/integer matching row 1.
        if (
            len(row0) >= 4
            and _COUNTY_CODE_RE.match(row0[0])
            and _COUNTY_CODE_RE.match(row1[0])
            and (n_date >= 1 or n_non_year_data >= 2)
            and (same_data_type_cols >= 1 or same_val_cols >= 1)
        ):
            return True
        return False

    return ratio >= 0.30 and (n_non_year_data >= 2 or n_date >= 1)


def _detect_delim_and_header_state(
    head_text: str,
    *,
    delimiter: str = "",
    header_row_index: int = 0,
    r2_key: str = "",
) -> tuple[str, int, bool]:
    """Return ``(effective_delimiter, skip_rows, is_headerless)`` without skipping row 0 data."""
    probe = probe_csv_dialect_and_header(
        head_text,
        r2_key=r2_key,
        delimiter=delimiter or None,
    )
    eff_delim = delimiter or probe.delimiter or ","
    if not delimiter:
        non_empty = [ln for ln in head_text.splitlines() if ln.strip()][:5]
        if len(non_empty) >= 2:
            tab_counts = [ln.count("\t") for ln in non_empty]
            if min(tab_counts) >= 2 and len(set(tab_counts)) == 1:
                eff_delim = "\t"
    if (not probe.has_header) or _is_headerless_delimited_sample(head_text, eff_delim):
        return eff_delim, 0, True
    eff_hdr = header_row_index if delimiter else probe.header_row_index
    return eff_delim, max(int(eff_hdr), 0), False


def _resolve_header_override_from_head(
    head_text: str,
    delimiter: str,
    r2_key: str,
) -> tuple[str, ...] | None:
    """Resolve verified canonical FL-19 / NYC-22 headers when sample column count matches."""
    if not head_text.strip():
        return resolve_canonical_header_override(r2_key, col_count=0)
    non_empty = [ln for ln in head_text.splitlines() if ln.strip()]
    if not non_empty:
        return None
    sample_rows = _split_delimited_sample_lines(non_empty[0], delimiter or ",", max_lines=1)
    ncols = len(sample_rows[0]) if sample_rows else 0
    return resolve_canonical_header_override(r2_key, col_count=ncols) if ncols > 0 else None


def _peek_delimited_columns(head_text: str, *, delimiter: str = "") -> list[str]:
    """Extract header column names from a delimited text sample (or ``[]`` if headerless)."""
    if not head_text.strip():
        return []
    eff_delim, skip_rows, is_headerless = _detect_delim_and_header_state(
        head_text, delimiter=delimiter
    )
    if is_headerless:
        return []
    non_empty = [ln for ln in head_text.splitlines() if ln.strip()]
    if skip_rows >= len(non_empty):
        return []
    rows = _split_delimited_sample_lines(
        "\n".join(non_empty[skip_rows : skip_rows + 2]),
        eff_delim,
        max_lines=1,
    )
    return [c.strip() for c in rows[0]] if rows else []


def _peek_xlsx_columns(path: Path) -> list[str]:
    """Read header candidates from the first few rows of an Excel workbook without full load."""
    try:
        import python_calamine  # type: ignore[import-not-found]

        wb = python_calamine.CalamineWorkbook.from_path(str(path))
        for sname in wb.sheet_names[:2]:
            rows = wb.get_sheet_by_name(sname).to_python(skip_empty_area=True)
            for row in rows[:5]:
                vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if len(vals) >= 2:
                    return vals
    except Exception:
        pass
    return []


def _zip_looks_like_voter_roll_or_non_cvr(zip_path: Path) -> bool:
    """Return True if any delimited/Excel member of ``zip_path`` has voter-roll/non-CVR headers."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            inspected = 0
            for mname in zf.namelist():
                if mname.endswith("/") or is_macos_junk_member(mname):
                    continue
                low = mname.lower()
                base = low.rsplit("/", 1)[-1]
                if base.startswith("."):
                    continue
                if any(base.endswith(ext) for ext in _TABULAR_TEXT_EXTS):
                    with zf.open(mname, "r") as zfh:
                        sample = zfh.read(32_768)
                    if sample[:2] == b"\x1f\x8b":
                        try:
                            sample = gzip.decompress(sample)
                        except Exception:
                            with zf.open(mname, "r") as zfh2, gzip.open(zfh2, "rb") as gzf:
                                sample = gzf.read(32_768)
                    elif sample[:3] == b"BZh":
                        with zf.open(mname, "r") as zfh2, bz2.open(zfh2, "rb") as bzf:
                            sample = bzf.read(32_768)
                    head_txt = _decode_private_text_bytes(sample)
                    if _columns_indicate_non_cvr_table(_peek_delimited_columns(head_txt)):
                        return True
                    inspected += 1
                    if inspected >= 5:
                        break
    except Exception:
        return False
    return False


def _looks_like_aggregated_summary_table(head_text: str) -> bool:
    """Return True when a CSV under a CVR folder is actually an already-aggregated summary table."""
    if not head_text.strip():
        return False
    if _text_sample_looks_cvr(head_text):
        return False
    _, _, hdr_span, cols, vendor = sniff_csv_header_and_dialect(head_text)
    if hdr_span >= 3 or vendor in ("dominion_csv_4row", "ess_cvr_csv", "dominion_csv_flat"):
        return False
    norm_cols = {normalize_col_name(c) for c in cols}
    return bool(norm_cols & _AGG_SUMMARY_METRIC_COLS)


def _aggregate_private_cvr_delimited_file(
    path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    jurisdiction_name: str,
    election_label: str,
) -> pd.DataFrame:
    """Stream-aggregate one CSV/TSV/TXT/JSONL CVR file cleanly under bounded RAM."""
    with path.open("rb") as raw_fh:
        line_iter = _iter_text_lines_from_binary_stream(raw_fh)
        head_lines: list[str] = []
        for _ in range(12):
            try:
                ln = next(line_iter)
            except StopIteration:
                break
            if ln.strip():
                head_lines.append(ln)
        if not head_lines:
            return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
        head_block = "\n".join(head_lines)
        chained = iter(head_lines)

        def _full_iter() -> Iterator[str]:
            yield from chained
            yield from line_iter

        first_stripped = head_lines[0].lstrip()
        if first_stripped.startswith("{") and any(
            tok in head_lines[0] for tok in ("_record_type", "ballotInternalUuid", "votedFor")
        ):
            return aggregate_macomb_jsonl_cvr(
                _full_iter(),
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                jurisdiction_name=jurisdiction_name,
                election_label=election_label,
                reconciled_vs_official=False,
            )

        delim, _, hdr_span, _, vendor = sniff_csv_header_and_dialect(head_block)
        if hdr_span >= 3 or vendor == "dominion_csv_4row" or _looks_dominion_4row_lines(head_lines):
            return aggregate_dominion_4row_csv(
                _full_iter(),
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                jurisdiction_name=jurisdiction_name,
                election_label=election_label,
                delimiter=delim,
                reconciled_vs_official=False,
            )
        return aggregate_ess_flat_csv(
            _full_iter(),
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name,
            election_label=election_label,
            delimiter=delim,
            reconciled_vs_official=False,
        )


def _load_nyc_candidacy_lookup(xlsx_path: Path) -> dict[str, str]:
    """Load NYC BOE ``CandidacyID -> DefaultBallotName`` lookup with ``dtype=str`` via calamine."""
    return load_candidacy_id_lookup(Path(xlsx_path))


def _apply_candidate_lookup(
    df: pd.DataFrame,
    lookup: Mapping[str, str] | None,
) -> tuple[pd.DataFrame, int]:
    """Substitute numeric candidacy IDs with names (never under/overvote) and re-collapse votes."""
    if df.empty or not lookup or "selection_name" not in df.columns:
        return df, 0
    is_under = (
        df["is_undervote"].astype(bool)
        if "is_undervote" in df.columns
        else pd.Series(False, index=df.index)
    )
    is_over = (
        df["is_overvote"].astype(bool)
        if "is_overvote" in df.columns
        else pd.Series(False, index=df.index)
    )
    eligible = ~(is_under | is_over)
    if not eligible.any():
        return df, 0
    before = df["selection_name"].astype(str).copy()
    mapped_all = apply_candidacy_id_lookup(df.loc[eligible].copy(), dict(lookup))
    resolved_count = int((mapped_all["selection_name"].astype(str) != before.loc[eligible]).sum())
    if resolved_count <= 0:
        return df, 0
    out = df.copy()
    out.loc[eligible, "selection_name"] = mapped_all["selection_name"].values
    if "is_writein" in out.columns and "is_writein" in mapped_all.columns:
        out.loc[eligible, "is_writein"] = mapped_all["is_writein"].values
    return _collapse_cvr_frames([out]), resolved_count


def _parse_private_cvr_zip(
    zip_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    state_abbr: str,
    cycle: int,
    source_trust: str,
    tmp_root: Path,
    outer_lookups: tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]
    | None = None,
    extra_candidate_lookup: Mapping[str, str] | None = None,
    lookup_stats: dict[str, int] | None = None,
    depth: int = 0,
    max_depth: int = 3,
) -> pd.DataFrame:
    """Stream-aggregate CVR/RCV members inside a private ZIP (supporting nested ZIPs)."""
    frames: list[pd.DataFrame] = []
    contests: dict[str, str] = dict(outer_lookups[0]) if outer_lookups else {}
    candidates: dict[str, str] = dict(outer_lookups[1]) if outer_lookups else {}
    if extra_candidate_lookup:
        candidates.update({str(k): str(v) for k, v in extra_candidate_lookup.items()})
    precincts: dict[str, str] = dict(outer_lookups[2]) if outer_lookups else {}
    groups: dict[str, str] = dict(outer_lookups[3]) if outer_lookups else {}
    eff_label = str(cycle) if cycle > 0 else ""
    xml_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    dom_raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = (
        Counter()
    )
    dom_ranks_by_contest: dict[str, set[int]] = defaultdict(set)
    dom_election_hint = ""
    dom_jur_hint = ""

    with zipfile.ZipFile(zip_path, "r") as zf:
        clean_names = [m for m in zf.namelist() if not is_macos_junk_member(m)]
        for name in clean_names:
            base = _member_basename_lower(name)
            if base == "contestmanifest.json":
                _merge_dominion_manifest_dict(zf.read(name), contests)
            elif base == "candidatemanifest.json":
                _merge_dominion_manifest_dict(zf.read(name), candidates)
            elif base == "precinctportionmanifest.json":
                _merge_dominion_manifest_dict(zf.read(name), precincts)
            elif base in ("countinggroupmanifest.json", "ballottypemanifest.json"):
                _merge_dominion_manifest_dict(zf.read(name), groups)
            elif is_cvr_lookup_member(name):
                if base.endswith((".xlsx", ".xls", ".xlsm", ".xlsb", ".ods")):
                    tmp_lu: Path | None = None
                    try:
                        with zf.open(name, "r") as zfh:
                            tmp_lu = _write_stream_to_safe_path(
                                zfh, tmp_root, f"nyc_lu_{depth}_{Path(base).name}"
                            )
                        candidates.update(_load_nyc_candidacy_lookup(tmp_lu))
                    except Exception:
                        pass
                    finally:
                        if tmp_lu is not None:
                            tmp_lu.unlink(missing_ok=True)
                else:
                    try:
                        candidates.update(load_candidacy_id_lookup(zf.read(name)))
                    except Exception:
                        pass

        merged_lookups = (contests, candidates, precincts, groups)
        for idx, name in enumerate(clean_names):
            low = name.replace("\\", "/").lower()
            base = _member_basename_lower(name)
            base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
            if _is_cvr_manifest_or_config_member(name) or _is_non_cvr_summary_member(name):
                continue
            if is_cvr_lookup_member(name):
                continue
            if base_no_comp.endswith(".txt") and any(m in base for m in _PROSE_TXT_MARKERS):
                continue
            if any(m in base for m in _CVR_DOC_SKIP_MARKERS) and not low.endswith(".zip"):
                continue

            tmp_member: Path | None = None
            try:
                if low.endswith(".zip") and depth < max_depth:
                    with zf.open(name, "r") as zfh:
                        tmp_member = _write_stream_to_safe_path(
                            zfh, tmp_root, f"cvr_nest_{depth}_{idx}.zip"
                        )
                    part = _parse_private_cvr_zip(
                        tmp_member,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        state_abbr=state_abbr,
                        cycle=cycle,
                        source_trust=source_trust,
                        tmp_root=tmp_root,
                        outer_lookups=merged_lookups,
                        extra_candidate_lookup=candidates,
                        depth=depth + 1,
                        max_depth=max_depth,
                    )
                elif any(base_no_comp.endswith(ext) for ext in PREFLIB_EXTS):
                    raw_toi = zf.read(name)
                    if raw_toi[:2] == b"\x1f\x8b":
                        raw_toi = gzip.decompress(raw_toi)
                    elif raw_toi[:3] == b"BZh":
                        raw_toi = bz2.decompress(raw_toi)
                    part = parse_preflib_toi_bytes(
                        raw_toi,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        state_abbr=state_abbr,
                        cycle=cycle,
                        source_trust=source_trust,
                        default_contest_name=Path(name).stem,
                        reconciled_vs_official=False,
                    )
                elif base_no_comp.endswith((".xlsx", ".xls", ".xlsm")):
                    member_suffix = Path(base_no_comp).suffix or ".xlsx"
                    if low.endswith((".gz", ".bz2")):
                        raw_x = zf.read(name)
                        if raw_x[:2] == b"\x1f\x8b":
                            raw_x = gzip.decompress(raw_x)
                        elif raw_x[:3] == b"BZh":
                            raw_x = bz2.decompress(raw_x)
                        tmp_member = tmp_root / f"cvr_xls_{depth}_{idx}{member_suffix}"
                        tmp_member.write_bytes(raw_x)
                    else:
                        with zf.open(name, "r") as zfh:
                            tmp_member = _write_stream_to_safe_path(
                                zfh, tmp_root, f"cvr_xls_{depth}_{idx}{member_suffix}"
                            )
                    with tmp_member.open("rb") as mfh:
                        member_head8 = mfh.read(8)
                    if is_excel_payload_bytes(member_head8, r2_key=name):
                        part = aggregate_ess_xlsx_cvr(
                            tmp_member,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=state_abbr,
                            election_label=eff_label,
                            reconciled_vs_official=False,
                        )
                    else:
                        part = _aggregate_private_cvr_delimited_file(
                            tmp_member,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=state_abbr,
                            election_label=eff_label,
                        )
                elif base_no_comp.endswith(".xml"):
                    raw_xml = zf.read(name)
                    if raw_xml[:2] == b"\x1f\x8b":
                        raw_xml = gzip.decompress(raw_xml)
                    elif raw_xml[:3] == b"BZh":
                        raw_xml = bz2.decompress(raw_xml)
                    accumulate_nist_or_hart_xml_into(raw_xml, xml_counts)
                    continue
                elif base_no_comp.endswith((".json", ".jsonl", ".ndjson")):
                    raw_j = zf.read(name)
                    if raw_j[:2] == b"\x1f\x8b":
                        raw_j = gzip.decompress(raw_j)
                    elif raw_j[:3] == b"BZh":
                        raw_j = bz2.decompress(raw_j)
                    head_txt = raw_j[:4096].decode("utf-8-sig", errors="replace")
                    if (
                        base_no_comp.endswith((".jsonl", ".ndjson"))
                        or "ballotInternalUuid" in head_txt
                        or '"_record_type"' in head_txt
                    ):
                        part = aggregate_macomb_jsonl_cvr(
                            _decode_private_text_bytes(raw_j).splitlines(),
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=state_abbr,
                            election_label=eff_label,
                            reconciled_vs_official=False,
                        )
                    else:
                        hint_label, hint_jur = accumulate_dominion_json_cvr_into(
                            raw_j,
                            dom_raw_counts,
                            dom_ranks_by_contest,
                            contest_lookup=contests,
                            candidate_lookup=candidates,
                            precinct_lookup=precincts,
                            counting_group_lookup=groups,
                        )
                        if not dom_election_hint and hint_label:
                            dom_election_hint = hint_label
                        if not dom_jur_hint and hint_jur:
                            dom_jur_hint = hint_jur
                        continue
                elif base_no_comp.endswith((".csv", ".tsv", ".txt", ".cvr")):
                    with zf.open(name, "r") as zfh:
                        tmp_member = _write_stream_to_safe_path(
                            zfh, tmp_root, f"cvr_txt_{depth}_{idx}{Path(base).suffix or '.csv'}"
                        )
                    part = _aggregate_private_cvr_delimited_file(
                        tmp_member,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=state_abbr,
                        election_label=eff_label,
                    )
                else:
                    continue

                if not part.empty:
                    frames.append(part)
                    if len(frames) >= 32:
                        frames = [_collapse_cvr_frames(frames)]
            except Exception:
                continue
            finally:
                if tmp_member is not None:
                    tmp_member.unlink(missing_ok=True)

    if xml_counts:
        xml_df = finalize_nist_or_hart_xml_counts(
            xml_counts,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=state_abbr,
            election_label=eff_label,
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
            jurisdiction_name=state_abbr or dom_jur_hint,
            election_label=eff_label or dom_election_hint,
            reconciled_vs_official=False,
        )
        if not dom_df.empty:
            frames.append(dom_df)
    if not frames:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    collapsed = _collapse_cvr_frames(frames)
    if candidates:
        collapsed, resolved_n = _apply_candidate_lookup(collapsed, candidates)
        if lookup_stats is not None:
            lookup_stats["nyc_candidacy_lookup_size"] = len(candidates)
            lookup_stats["nyc_candidacy_ids_resolved"] = max(
                int(lookup_stats.get("nyc_candidacy_ids_resolved", 0)),
                resolved_n,
            )
    return collapsed


def _parse_private_cvr_file(
    cvr_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    state_abbr: str,
    cycle: int,
    source_trust: str,
    tmp_root: Path,
    extra_candidate_lookup: Mapping[str, str] | None = None,
    lookup_stats: dict[str, int] | None = None,
) -> pd.DataFrame:
    """Aggregate one CVR file or archive into strictly aggregated ``CVR_CANONICAL_COLUMNS``."""
    with cvr_path.open("rb") as fh:
        magic = fh.read(8)
    low = cvr_path.name.lower()

    if magic[:4] in (b"PK\x03\x04", b"PK00"):
        is_xlsx = low.endswith((".xlsx", ".xlsm"))
        if not is_xlsx:
            try:
                with zipfile.ZipFile(cvr_path, "r") as zf:
                    is_xlsx = "xl/workbook.xml" in set(zf.namelist())
            except zipfile.BadZipFile:
                is_xlsx = False
        if not is_xlsx:
            return _parse_private_cvr_zip(
                cvr_path,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                state_abbr=state_abbr,
                cycle=cycle,
                source_trust=source_trust,
                tmp_root=tmp_root,
                extra_candidate_lookup=extra_candidate_lookup,
                lookup_stats=lookup_stats,
            )

    df = parse_cvr_path(
        cvr_path,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        state_abbr=state_abbr,
        cycle=cycle,
        source_trust=source_trust,
        reconciled_vs_official=False,
    )
    sanitized = _sanitize_cvr_frame(df, source_trust=source_trust)
    if extra_candidate_lookup and not sanitized.empty:
        sanitized, resolved_n = _apply_candidate_lookup(sanitized, extra_candidate_lookup)
        if lookup_stats is not None:
            lookup_stats["nyc_candidacy_lookup_size"] = len(extra_candidate_lookup)
            lookup_stats["nyc_candidacy_ids_resolved"] = resolved_n
    return sanitized


def _extract_private_pdf_document(
    pdf_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str,
    source_trust: str,
    max_pages: int = 80,
) -> PdfExtractionResult:
    """Extract PDF summary + layout tables for ``silver_private/v1/pdf_reports/``.

    Records ``pii_flagged`` accurately in the summary WITHOUT blocking enclave table extraction
    when selectable text is present.
    """
    res = extract_pdf_document(
        pdf_path,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_group=source_group,
        source_trust=source_trust,
        max_pages=max_pages,
    )
    if res.pii_flagged and not res.needs_ocr and not res.table_rows:
        pages, _ = extract_pdf_pages_poppler(pdf_path, max_pages=max_pages)
        rows = parse_layout_table_rows(
            pages,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_group=source_group,
            source_trust=source_trust,
            doc_category=str(res.summary.get("doc_category") or "official_election_pdf"),
        )
        summary = dict(res.summary)
        summary["table_rows_extracted"] = len(rows)
        return PdfExtractionResult(
            summary=summary,
            table_rows=rows,
            needs_ocr=res.needs_ocr,
            pii_flagged=True,
        )
    return res


def _read_small_delimited_private(
    raw: bytes,
    *,
    delimiter: str = "",
    header_row_index: int = 0,
    encoding: str = "",
    r2_key: str = "",
    return_stats: bool = False,
) -> pd.DataFrame | tuple[pd.DataFrame, dict[str, Any]]:
    """Parse a small (<= 15 MiB) private CSV/TSV/TXT/DAT file strictly via shared helper.

    Decodes via ``io_utils.decode_text_bytes`` (with UTF-16 SQL Server isolated NUL &
    line-preserving ``utf-8 -> cp1252 -> utf-8(replace)`` support) before strict parsing.
    """
    clean_text = _decode_private_text_bytes(raw, hint_encoding=encoding)
    if not clean_text.strip():
        empty = pd.DataFrame()
        stats = {"bad_rows": 0, "header_rows": 0, "banner_rows": 0, "raw_rows": 0}
        return (empty, stats) if return_stats else empty

    clean_utf8 = clean_text.encode("utf-8")
    try:
        return read_delimited_text_checked(
            clean_utf8,
            delimiter=delimiter,
            header_row_index=header_row_index,
            encoding="utf-8",
            r2_key=r2_key,
            return_stats=return_stats,
        )
    except ValueError as exc:
        err_msg = str(exc)
        if any(
            sentinel in err_msg
            for sentinel in (
                "non_tabular_prose_or_html",
                "multirow_or_cvr_header",
                "binary_null_bytes_in_text",
                "binary_control_bytes_in_text",
            )
        ):
            raise
        # Strict Python csv.reader fallback for tab-delimited text with sporadic unescaped quotes;
        # enforces exact column count on every row (zero silent row drops).
        eff_delim, eff_skip, is_headerless = _detect_delim_and_header_state(
            clean_text[:32_768],
            delimiter=delimiter,
            header_row_index=header_row_index,
            r2_key=r2_key,
        )
        if eff_delim != "\t":
            raise
        ov = resolve_override(r2_key)
        bad_allowed = int(ov.bad_rows_allowed) if ov is not None else 0
        reader = csv.reader(io.StringIO(clean_text), delimiter="\t", quoting=csv.QUOTE_NONE)
        non_empty_rows = [
            row
            for idx, row in enumerate(reader)
            if idx >= eff_skip and row and any(c.strip() for c in row)
        ]
        if not non_empty_rows:
            raise exc from None
        if is_headerless:
            width = len(non_empty_rows[0])
            cols = [f"col_{i}" for i in range(width)]
            body = non_empty_rows
            hdr_rows = 0
        else:
            raw_cols = [c.strip() or f"col_{i}" for i, c in enumerate(non_empty_rows[0])]
            cols = _deduplicate_columns(raw_cols)
            width = len(cols)
            body = non_empty_rows[1:]
            hdr_rows = 1
        good_rows: list[list[str]] = []
        bad_rows = 0
        for row in body:
            if len(row) != width:
                bad_rows += 1
                continue
            good_rows.append(row)
        if bad_rows > bad_allowed:
            raise exc from None
        df = pd.DataFrame(good_rows, columns=cols, dtype=str).reset_index(drop=True)
        stats = {
            "bad_rows": bad_rows,
            "bad_rows_allowed": bad_allowed,
            "header_rows": hdr_rows,
            "banner_rows": eff_skip,
            "raw_rows": len(df) + bad_rows,
        }
        return (df, stats) if return_stats else df


def _read_private_excel_df(
    path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_member: str = "",
) -> pd.DataFrame:
    """Read all non-empty sheets of an Excel workbook via ``python-calamine`` with provenance."""
    sheets = read_excel_workbook_calamine(path)
    frames: list[pd.DataFrame] = []
    for sname, sdf in sheets.items():
        if sdf.empty:
            continue
        clean = _coerce_frame_to_arrow_strings(sdf)
        prov: dict[str, Any] = {
            "_source_r2_key": [source_r2_key] * len(clean),
            "_source_sha256": [source_sha256] * len(clean),
            "_source_sheet": [str(sname)] * len(clean),
        }
        if source_member:
            prov["_source_member"] = [f"{source_member}::{sname}"] * len(clean)
        for pcol in prov:
            if pcol in clean.columns:
                clean = clean.drop(columns=[pcol])
        frames.append(pd.concat([clean.reset_index(drop=True), pd.DataFrame(prov)], axis=1))
    if not frames:
        return pd.DataFrame()
    return _coerce_private_tabular_frame(pd.concat(frames, ignore_index=True, sort=False))


def _magic_sniff_kind(path: Path, *, declared_name: str) -> str:
    """Sniff true payload kind from magic bytes before trusting extensions (incl. ``.dat``)."""
    with path.open("rb") as fh:
        head = fh.read(512)
    if not head:
        return "empty"
    low = declared_name.lower()

    if head[:4] == b"%PDF":
        return "pdf"
    if head[:4] == b"PAR1":
        return "parquet"
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "xls"
    if head[:4] in (b"PK\x03\x04", b"PK00"):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
            if "xl/workbook.xml" in names or any(n.startswith("xl/worksheets/") for n in names):
                return "xlsx"
        except zipfile.BadZipFile:
            pass
        return "zip"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "tar"
    if head[:2] == b"\x1f\x8b":
        if low.endswith((".tar.gz", ".tgz")):
            return "tar"
        try:
            with gzip.open(path, "rb") as gzf:
                inner = gzf.read(512)
            if len(inner) >= 262 and inner[257:262] == b"ustar":
                return "tar"
            if inner[:4] == b"%PDF":
                return "pdf"
            if inner[:4] in (b"PK\x03\x04", b"PK00"):
                return "zip_gz"
            if low.endswith((".gpkg.gz", ".kml.gz", ".fgb.gz")):
                return "gis_gz"
            if low.endswith(
                (".geojson.gz", ".esri.json.gz", ".json.gz", ".jsonl.gz", ".ndjson.gz")
            ):
                return "json"
            if inner.lstrip().startswith((b"{", b"[")):
                return "json"
        except Exception:
            pass
        return "delimited"
    if head[:3] == b"BZh":
        if low.endswith(".tar.bz2"):
            return "tar"
        return "delimited"
    if low.endswith((".tar.xz", ".xz")):
        return "tar"
    if low.endswith((".gpkg", ".shp", ".kml", ".fgb")):
        return "gis"
    if low.endswith((".geojson", ".esri.json")):
        return "json"
    if low.endswith((".json", ".jsonl", ".ndjson")):
        return "json"
    if low.endswith(".xml") or head.lstrip().startswith(b"<?xml"):
        return "xml"
    # Check whether an untyped / `.dat` file starts with JSON object/array.
    head_nobom = head[3:] if head.startswith(b"\xef\xbb\xbf") else head
    if head_nobom.lstrip().startswith((b"{", b"[")) and low.endswith(".dat"):
        return "json"
    return "delimited"


# ---------------------------------------------------------------------------
# Unified Private-Enclave Archive & Single-File Processors
# ---------------------------------------------------------------------------


def _iter_private_archive_members(
    archive_path: Path,
    *,
    tmp_root: Path,
    prefix: str = "pmem",
) -> Iterator[tuple[str, Path]]:
    """Yield ``(member_name, temp_path)`` one member at a time from ZIP/TAR, cleaning up each."""
    with archive_path.open("rb") as fh:
        head = fh.read(512)

    if head[:4] in (b"PK\x03\x04", b"PK00"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for idx, info in enumerate(zf.infolist()):
                if info.is_dir():
                    continue
                mname = info.filename
                if is_macos_junk_member(mname):
                    continue
                ml = mname.lower()
                base = ml.rsplit("/", 1)[-1]
                if "/.git/" in ml or ml.startswith(".git/") or base.startswith("."):
                    continue
                ext = Path(base).suffix
                if ext in _SKIP_ARCHIVE_MEMBER_EXTS:
                    continue
                dest = tmp_root / f"{prefix}_z_{idx}{ext or '.bin'}"
                try:
                    with zf.open(info, "r") as src_fh, dest.open("wb") as dst_fh:
                        shutil.copyfileobj(src_fh, dst_fh, length=4 * 1024 * 1024)
                    yield mname, dest
                finally:
                    dest.unlink(missing_ok=True)
        return

    with tarfile.open(archive_path, "r:*") as tf:
        for idx, member in enumerate(tf):
            if not member.isfile():
                continue
            mname = member.name
            if is_macos_junk_member(mname):
                continue
            ml = mname.lower()
            base = ml.rsplit("/", 1)[-1]
            if "/.git/" in ml or ml.startswith(".git/") or base.startswith("."):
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


def _process_census_pl_zip(
    zip_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    slug: str,
    source_urls: Sequence[str],
    raw_sha256: str | Mapping[str, str] | None,
    source_group: str,
    tmp_root: Path,
    stage_dir: Path,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
) -> list[dict[str, Any]]:
    """Stream ALL Census PL/CD118/CD119 segments via bounded DuckDB into enclave Parquets."""
    _ = tmp_root
    out_dir = stage_dir / "silver_private" / "v1" / "tabular"
    seg_results, _stream_res = emit_census_cd_pl_zip_parquets(
        zip_path,
        out_dir=out_dir,
        file_prefix=f"priv_tab_{slug}",
        silver_dir_prefix=f"{PRIVATE_SILVER_PREFIX}/tabular",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_urls=source_urls,
        raw_sha256=raw_sha256,
        visibility="private",
        entity_grain="private_enclave_tabular",
        adapter_id="census_cd_pl_zip",
        parser_version=adapter_parser_version("census_cd_pl_zip"),
        extra_meta_base={
            "source_group": source_group,
            "extractor": "stream_census_cd_pl_zip_duckdb",
        },
    )
    return [
        _upload_private_pair(
            client,
            pq_p,
            rec_p,
            silver_key,
            family="tabular",
            upload=upload,
            keep_local=keep_local,
        )
        for pq_p, rec_p, silver_key, _item in seg_results
    ]


def _process_private_archive(
    archive_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    slug: str,
    source_group: str,
    source_trust: str,
    source_urls: Sequence[str],
    raw_sha256: str | Mapping[str, str] | None,
    is_chunked: bool,
    tmp_root: Path,
    stage_dir: Path,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    max_pdf_pages: int,
    min_free_gib: float,
    duckdb_csv_threshold_bytes: int,
    extra_meta_base: Mapping[str, Any] | None = None,
    extra_candidate_lookup: Mapping[str, str] | None = None,
    apply_canonical_headers: bool = False,
) -> tuple[list[dict[str, Any]], list[PdfExtractionResult], list[dict[str, str]]]:
    """Process a private ZIP or TAR archive cleanly into enclave Silver Parquets + PDF results."""
    state_abbr = _infer_state_abbr(source_r2_key)
    years = extract_election_years(source_r2_key)
    cycle = int(years[0]) if years else 0
    base_meta = {"source_group": source_group, **dict(extra_meta_base or {})}
    is_voter_path = _is_voter_or_absentee_path(source_r2_key, source_group)

    with archive_path.open("rb") as fh:
        magic = fh.read(8)
    is_zip = magic[:4] in (b"PK\x03\x04", b"PK00")

    # Fast-path specialized ZIP dispatch (Census PL, Shapefile/GIS, explicit CVR)
    if is_zip:
        with zipfile.ZipFile(archive_path, "r") as zf:
            clean_names = [m for m in zf.namelist() if not is_macos_junk_member(m)]
            has_census_geo = any(_CENSUS_GEO_MEMBER_RE.search(m) for m in clean_names)
            has_shp = any(m.lower().endswith(".shp") for m in clean_names)
            has_dbf = any(m.lower().endswith(".dbf") for m in clean_names)
            has_vec = any(m.lower().endswith((".gpkg", ".kml", ".fgb")) for m in clean_names)

            # 1. Census PL/CD ZIP (*2020.pl.zip): ONLY *geo2020.pl!
            if _CENSUS_PL_ZIP_RE.search(source_r2_key) or has_census_geo:
                arts = _process_census_pl_zip(
                    archive_path,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    slug=slug,
                    source_urls=source_urls,
                    raw_sha256=raw_sha256,
                    source_group=source_group,
                    tmp_root=tmp_root,
                    stage_dir=stage_dir,
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                )
                return arts, [], []

            # 2. Shapefile / GIS ZIP (RDH 2024/2026, CA SWDB srprec, SBE_PRECINCTS, tl_2020_*!)
            if (has_shp and has_dbf) or has_vec:
                assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)
                out_dir = stage_dir / "silver_private" / "v1" / "geojson"
                out_dir.mkdir(parents=True, exist_ok=True)
                fname = f"priv_gis_{slug}.parquet"
                out_pq = out_dir / fname
                silver_key = f"{PRIVATE_SILVER_PREFIX}/geojson/{fname}"
                n_rows = _extract_private_shapefile_zip_to_parquet(
                    zf,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    tmp_root=tmp_root,
                    out_parquet=out_pq,
                )
                if n_rows > 0:
                    pq_p, rec_p = _write_private_enclave_receipt(
                        out_pq,
                        silver_r2_key=silver_key,
                        source_urls=source_urls,
                        entity_grain="private_enclave_gis",
                        raw_sha256=raw_sha256,
                        extra_meta={**base_meta, "extractor": "duckdb_st_read"},
                    )
                    art = _upload_private_pair(
                        client,
                        pq_p,
                        rec_p,
                        silver_key,
                        family="geojson",
                        upload=upload,
                        keep_local=keep_local,
                    )
                    return [art], [], []
                out_pq.unlink(missing_ok=True)
                return [], [], [{"member": source_r2_key, "reason": "empty_shapefile_zip"}]

        # 3. CVR ZIP (travis_2020g_G20CVR_h.zip, clark_nv_cvr_forensics, ak_cvr, minneapolis_rcv)
        if not is_voter_path and not _zip_looks_like_voter_roll_or_non_cvr(archive_path):
            is_cvr = _is_explicit_cvr_key(source_r2_key, source_group=source_group)
            if not is_cvr:
                try:
                    zinfo = inspect_and_classify_zip(archive_path, r2_key=source_r2_key)
                    is_cvr = zinfo.get("kind") == "cvr_zip"
                except Exception:
                    is_cvr = False
            if is_cvr:
                lu_stats: dict[str, int] = {}
                cvr_df = _parse_private_cvr_zip(
                    archive_path,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    state_abbr=state_abbr,
                    cycle=cycle,
                    source_trust=source_trust,
                    tmp_root=tmp_root,
                    extra_candidate_lookup=extra_candidate_lookup,
                    lookup_stats=lu_stats,
                )
                if not cvr_df.empty:
                    cvr_meta = {**base_meta, **lu_stats}
                    art = _emit_private_cvr_df(
                        cvr_df,
                        stage_dir=stage_dir,
                        fname=f"priv_cvr_{slug}.parquet",
                        source_urls=source_urls,
                        raw_sha256=raw_sha256,
                        extra_meta=cvr_meta,
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                    )
                    return [art], [], []

    # 4. General streaming member-by-member handler (voter ZIPs, mixed audit TAR/ZIPs, etc.)
    schema_pq_groups: dict[tuple[str, ...], list[Path]] = defaultdict(list)
    schema_member_counts: dict[tuple[str, ...], int] = defaultdict(int)
    schema_conservation: dict[tuple[str, ...], dict[str, int]] = {}
    small_tab_frames: dict[str, list[pd.DataFrame]] = defaultdict(list)
    small_tab_stats: dict[str, dict[str, int]] = {}
    cvr_frames: list[pd.DataFrame] = []
    archive_candidate_lookup: dict[str, str] = (
        {str(k): str(v) for k, v in extra_candidate_lookup.items()}
        if extra_candidate_lookup
        else {}
    )
    archive_lookup_resolved = 0
    gis_part_pqs: list[Path] = []
    archive_gis_exceeded = False
    archive_gis_gaps: list[dict[str, Any]] = []
    pdf_results: list[PdfExtractionResult] = []
    skipped_members: list[dict[str, str]] = []
    member_counter = 0
    small_flush_counter = 0

    def _merge_cons(col_key: tuple[str, ...], stats: Mapping[str, Any]) -> None:
        acc = schema_conservation.setdefault(
            col_key,
            {
                "raw_rows": 0,
                "silver_rows": 0,
                "banner_rows": 0,
                "header_rows": 0,
                "footer_rows": 0,
                "blank_rows": 0,
                "bad_rows": 0,
                "bad_rows_allowed": 0,
            },
        )
        for k in tuple(acc.keys()):
            acc[k] += int(stats.get(k) or 0)

    def _flush_small_cluster_to_pq(sig: str) -> None:
        nonlocal small_flush_counter
        frames = small_tab_frames.pop(sig, [])
        c_stats = small_tab_stats.pop(sig, None)
        if not frames:
            return
        small_flush_counter += 1
        combined = _coerce_private_tabular_frame(pd.concat(frames, ignore_index=True, sort=False))
        part_pq = tmp_root / f"priv_small_{sig}_{small_flush_counter}.parquet"
        write_parquet_atomic(combined, part_pq, single_row_group=True)
        col_key = tuple(pq.ParquetFile(part_pq).schema_arrow.names)
        schema_pq_groups[col_key].append(part_pq)
        schema_member_counts[col_key] += len(frames)
        if c_stats is not None:
            _merge_cons(col_key, c_stats)
        else:
            _merge_cons(col_key, {"raw_rows": len(combined), "silver_rows": len(combined)})

    def _handle_member(mname: str, mpath: Path, depth: int = 0) -> None:
        nonlocal member_counter, archive_lookup_resolved, archive_gis_exceeded
        member_counter += 1
        ml = mname.lower()
        base = ml.rsplit("/", 1)[-1]
        kind = _magic_sniff_kind(mpath, declared_name=mname)

        # Nested ZIP (up to depth 2)
        if kind == "zip" and depth < 2:
            # Check if nested ZIP is a shapefile ZIP first.
            try:
                with zipfile.ZipFile(mpath, "r") as nzf:
                    n_names = [n for n in nzf.namelist() if not is_macos_junk_member(n)]
                    if any(n.lower().endswith(".shp") for n in n_names) and any(
                        n.lower().endswith(".dbf") for n in n_names
                    ):
                        part_pq = tmp_root / f"priv_nest_shp_{member_counter}.parquet"
                        n_rows = _extract_private_shapefile_zip_to_parquet(
                            nzf,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            tmp_root=tmp_root,
                            out_parquet=part_pq,
                        )
                        if n_rows > 0:
                            gis_part_pqs.append(part_pq)
                        return
            except Exception:
                pass
            for sub_name, sub_path in _iter_private_archive_members(
                mpath, tmp_root=tmp_root, prefix=f"pnest_{depth}_{member_counter}"
            ):
                _handle_member(f"{mname}::{sub_name}", sub_path, depth=depth + 1)
            return

        if kind == "pdf":
            try:
                msha = file_sha256(mpath)
                res = _extract_private_pdf_document(
                    mpath,
                    source_r2_key=f"{source_r2_key}::{mname}",
                    source_sha256=msha,
                    source_group=source_group,
                    source_trust=source_trust,
                    max_pages=max_pdf_pages,
                )
                pdf_results.append(res)
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"pdf_err:{_redact_error(exc, max_len=80)}"}
                )
            return

        if kind in ("gis", "gis_gz"):
            part_pq = tmp_root / f"priv_mem_gis_{member_counter}.parquet"
            target_gis = mpath
            unpacked: Path | None = None
            try:
                if kind == "gis_gz":
                    unpacked = tmp_root / f"priv_mem_gis_{member_counter}_{base[:-3]}"
                    with gzip.open(mpath, "rb") as gi, unpacked.open("wb") as go:
                        shutil.copyfileobj(gi, go, length=4 * 1024 * 1024)
                    target_gis = unpacked
                n_rows = _duckdb_private_gis_to_parquet(
                    target_gis,
                    part_pq,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    tmp_root=tmp_root,
                )
                if n_rows > 0:
                    gis_part_pqs.append(part_pq)
                else:
                    part_pq.unlink(missing_ok=True)
            except Exception as exc:
                part_pq.unlink(missing_ok=True)
                skipped_members.append(
                    {"member": mname, "reason": f"gis_err:{_redact_error(exc, max_len=80)}"}
                )
            finally:
                if unpacked is not None:
                    unpacked.unlink(missing_ok=True)
            return

        if kind in ("xlsx", "xls"):
            # Ensure calamine sees a valid spreadsheet suffix even if original member was `.dat`.
            xls_path = mpath
            alias_path: Path | None = None
            if mpath.suffix.lower() not in (".xlsx", ".xls", ".xlsm"):
                alias_path = tmp_root / f"priv_xls_{member_counter}.{kind}"
                shutil.copyfile(mpath, alias_path)
                xls_path = alias_path
            try:
                xls_is_non_cvr = _columns_indicate_non_cvr_table(_peek_xlsx_columns(xls_path))
                if (
                    not is_voter_path
                    and not xls_is_non_cvr
                    and any(tok in ml for tok in ("_cvr", "cvr_", "cast_vote_record"))
                ):
                    cdf = aggregate_ess_xlsx_cvr(
                        xls_path,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=state_abbr,
                        reconciled_vs_official=False,
                    )
                    if not cdf.empty:
                        cvr_frames.append(cdf)
                        return
                edf = _read_private_excel_df(
                    xls_path,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_member=mname,
                )
                if not edf.empty:
                    if (
                        not is_voter_path
                        and not xls_is_non_cvr
                        and not _columns_indicate_non_cvr_table(edf.columns)
                        and is_ballot_level_cvr_dataframe(edf)
                    ):
                        cdf = aggregate_ess_xlsx_cvr(
                            xls_path,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=state_abbr,
                            reconciled_vs_official=False,
                        )
                        if not cdf.empty:
                            cvr_frames.append(cdf)
                            return
                    sig = (
                        canonical_header_sig(
                            [c for c in edf.columns if not c.startswith("_source_")]
                        )
                        or "xlsx"
                    )
                    small_tab_frames[sig].append(edf)
                    if len(small_tab_frames[sig]) >= 16:
                        _flush_small_cluster_to_pq(sig)
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"xls_err:{_redact_error(exc, max_len=80)}"}
                )
            finally:
                if alias_path is not None:
                    alias_path.unlink(missing_ok=True)
            return

        if kind == "json":
            if is_control_metadata_json(mname):
                return
            try:
                raw_j = mpath.read_bytes()
                jkind = classify_json_payload(raw_j, r2_key=mname)
                if jkind == "esri_gis":
                    gdf = parse_esri_json_to_geojson_df(
                        raw_j,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_group=source_group,
                        source_trust=source_trust,
                        drop_cols=(),
                    )
                    if not gdf.empty:
                        gmeta = extract_df_gap_meta(gdf)
                        if gmeta.get("exceeded_transfer_limit"):
                            archive_gis_exceeded = True
                        archive_gis_gaps.extend(gmeta.get("source_gaps") or [])
                        part_pq = tmp_root / f"priv_jgis_{member_counter}.parquet"
                        typed = apply_arrow_schema(
                            gdf.loc[:, list(GEOJSON_FEATURES_COLUMNS)],
                            GEOJSON_FEATURES_ARROW_SCHEMA,
                        )
                        write_parquet_atomic(typed, part_pq, single_row_group=True)
                        gis_part_pqs.append(part_pq)
                elif jkind in ("tabular", "tally_enr"):
                    tdf = parse_structured_json_table(
                        raw_j,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_group=source_group,
                        source_trust=source_trust,
                        drop_cols=(),
                    )
                    if not tdf.empty:
                        tdf["_source_member"] = mname
                        sig = (
                            canonical_header_sig(
                                [c for c in tdf.columns if not c.startswith("_source_")]
                            )
                            or "json"
                        )
                        small_tab_frames[sig].append(tdf)
                        if len(small_tab_frames[sig]) >= 16:
                            _flush_small_cluster_to_pq(sig)
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"json_err:{_redact_error(exc, max_len=80)}"}
                )
            return

        if kind == "xml":
            if ml.endswith(".shp.xml"):
                return
            if not is_voter_path:
                try:
                    raw_xml = mpath.read_bytes()
                    if raw_xml[:2] == b"\x1f\x8b":
                        raw_xml = gzip.decompress(raw_xml)
                    if any(
                        tok in raw_xml[:4096] for tok in (b"<CastVoteRecord", b"<CVR", b"<HartCVR")
                    ):
                        cdf = aggregate_nist_or_hart_xml(
                            raw_xml,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=state_abbr,
                            reconciled_vs_official=False,
                        )
                        if not cdf.empty:
                            cvr_frames.append(cdf)
                except Exception:
                    pass
            return

        if kind == "parquet":
            part_pq = tmp_root / f"priv_mem_pq_{member_counter}.parquet"
            shutil.copyfile(mpath, part_pq)
            col_key = tuple(pq.ParquetFile(part_pq).schema_arrow.names)
            schema_pq_groups[col_key].append(part_pq)
            schema_member_counts[col_key] += 1
            return

        # Delimited text member (.csv, .tsv, .txt, .dat, .tab, .gz, .bz2)
        if base.endswith(".txt") and any(tok in base for tok in _PROSE_TXT_MARKERS):
            return
        if not (
            any(base.endswith(ext) for ext in _TABULAR_TEXT_EXTS)
            or base.endswith(tuple(PREFLIB_EXTS))
        ):
            return

        # Check PrefLib RCV inside archive
        base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
        if any(base_no_comp.endswith(ext) for ext in PREFLIB_EXTS):
            try:
                raw_p = mpath.read_bytes()
                if raw_p[:2] == b"\x1f\x8b":
                    raw_p = gzip.decompress(raw_p)
                elif raw_p[:3] == b"BZh":
                    raw_p = bz2.decompress(raw_p)
                cdf = parse_preflib_toi_bytes(
                    raw_p,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    state_abbr=state_abbr,
                    cycle=cycle,
                    source_trust=source_trust,
                    default_contest_name=Path(mname).stem,
                    reconciled_vs_official=False,
                )
                if not cdf.empty:
                    cvr_frames.append(cdf)
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"preflib_err:{_redact_error(exc, max_len=80)}"}
                )
            return

        sz = mpath.stat().st_size
        if sz == 0:
            return

        # Peek text head for CVR detection (when not a voter/absentee file) & prose check.
        try:
            with mpath.open("rb") as pf:
                head_raw = pf.read(32_768)
            if head_raw[:2] == b"\x1f\x8b":
                with gzip.open(mpath, "rb") as gzf:
                    head_raw = gzf.read(32_768)
            elif head_raw[:3] == b"BZh":
                with bz2.open(mpath, "rb") as bzf:
                    head_raw = bzf.read(32_768)
            head_txt = _decode_private_text_bytes(head_raw)
        except Exception as exc:
            skipped_members.append(
                {"member": mname, "reason": f"decode_err:{_redact_error(exc, max_len=80)}"}
            )
            return

        head_cols = _peek_delimited_columns(head_txt)
        head_is_non_cvr = _columns_indicate_non_cvr_table(head_cols)
        if is_cvr_lookup_member(mname):
            return
        if not is_voter_path and not head_is_non_cvr and _text_sample_looks_cvr(head_txt):
            try:
                cdf = _aggregate_private_cvr_delimited_file(
                    mpath,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=state_abbr,
                    election_label=str(cycle) if cycle > 0 else "",
                )
                if not cdf.empty:
                    if archive_candidate_lookup:
                        cdf, res_n = _apply_candidate_lookup(cdf, archive_candidate_lookup)
                        archive_lookup_resolved += res_n
                    cvr_frames.append(cdf)
                    if len(cvr_frames) >= 32:
                        cvr_frames[:] = [_collapse_cvr_frames(cvr_frames)]
            except Exception as exc:
                skipped_members.append(
                    {"member": mname, "reason": f"cvr_err:{_redact_error(exc, max_len=80)}"}
                )
            return

        # CRITICAL SPEED & MEMORY RULE: Stream large CSV/TXT (> 15 MiB) AND chunked voter archives
        # directly via DuckDB CLI to ZSTD Parquet (zero pandas RAM!).
        ov_r2_key = f"{source_r2_key}::{mname}"
        if resolve_override(ov_r2_key) is None:
            ov_r2_key = source_r2_key
        use_duckdb = sz > duckdb_csv_threshold_bytes or is_chunked
        if use_duckdb:
            assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)
            delim, hdr_idx, is_headerless = _detect_delim_and_header_state(
                head_txt,
                r2_key=ov_r2_key,
            )
            # Keep col_0..col_N on zip members so sibling recount members carrying official
            # named headers unify cleanly; canonical FL-19/NYC-22 renames apply post-merge via
            # apply_canonical_headers=True or promote_h1_ring0 --repair-reparse.
            part_pq = tmp_root / f"priv_duck_mem_{member_counter}.parquet"
            try:
                csv_res = _duckdb_private_csv_to_parquet(
                    mpath,
                    part_pq,
                    source_r2_key=ov_r2_key,
                    source_sha256=source_sha256,
                    source_member=mname,
                    delimiter=delim,
                    has_header=False if is_headerless else None,
                    skip_rows=0 if is_headerless else hdr_idx,
                    tmp_root=tmp_root,
                )
                if csv_res.silver_rows > 0:
                    col_key = tuple(pq.ParquetFile(part_pq).schema_arrow.names)
                    schema_pq_groups[col_key].append(part_pq)
                    schema_member_counts[col_key] += 1
                    _merge_cons(col_key, csv_res.to_conservation_dict())
                else:
                    part_pq.unlink(missing_ok=True)
            except Exception as exc:
                part_pq.unlink(missing_ok=True)
                skipped_members.append(
                    {"member": mname, "reason": f"duckdb_csv_err:{_redact_error(exc, max_len=80)}"}
                )
            return

        try:
            df, read_stats = _read_small_delimited_private(
                mpath.read_bytes(),
                r2_key=ov_r2_key,
                return_stats=True,
            )
            if df.empty:
                return
            df = _coerce_frame_to_arrow_strings(df)
            if (
                not is_voter_path
                and not head_is_non_cvr
                and not _columns_indicate_non_cvr_table(df.columns)
                and is_ballot_level_cvr_dataframe(df)
            ):
                cdf = _aggregate_private_cvr_delimited_file(
                    mpath,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=state_abbr,
                    election_label=str(cycle) if cycle > 0 else "",
                )
                if not cdf.empty:
                    if archive_candidate_lookup:
                        cdf, res_n = _apply_candidate_lookup(cdf, archive_candidate_lookup)
                        archive_lookup_resolved += res_n
                    cvr_frames.append(cdf)
                return
            prov = pd.DataFrame(
                {
                    "_source_r2_key": [source_r2_key] * len(df),
                    "_source_sha256": [source_sha256] * len(df),
                    "_source_member": [mname] * len(df),
                }
            )
            for pcol in prov.columns:
                if pcol in df.columns:
                    df = df.drop(columns=[pcol])
            df = pd.concat([df.reset_index(drop=True), prov], axis=1)
            sig = (
                canonical_header_sig([c for c in df.columns if not c.startswith("_source_")])
                or "tab"
            )
            small_tab_frames[sig].append(df)
            s_acc = small_tab_stats.setdefault(
                sig,
                {
                    "raw_rows": 0,
                    "silver_rows": 0,
                    "banner_rows": 0,
                    "header_rows": 0,
                    "footer_rows": 0,
                    "blank_rows": 0,
                    "bad_rows": 0,
                    "bad_rows_allowed": 0,
                },
            )
            s_acc["raw_rows"] += int(read_stats.get("raw_rows") or len(df))
            s_acc["silver_rows"] += len(df)
            s_acc["banner_rows"] += int(read_stats.get("banner_rows") or 0)
            s_acc["header_rows"] += int(read_stats.get("header_rows") or 0)
            s_acc["bad_rows"] += int(read_stats.get("bad_rows") or 0)
            s_acc["bad_rows_allowed"] += int(read_stats.get("bad_rows_allowed") or 0)
            if len(small_tab_frames[sig]) >= 16:
                _flush_small_cluster_to_pq(sig)
        except Exception as exc:
            skipped_members.append(
                {"member": mname, "reason": f"csv_err:{_redact_error(exc, max_len=80)}"}
            )

    try:
        # Pre-load NYC CandidacyID_To_Name lookup members inside ZIPs before CVR parsing.
        if is_zip:
            try:
                with zipfile.ZipFile(archive_path, "r") as zf_lu:
                    for mname_lu in zf_lu.namelist():
                        if is_macos_junk_member(mname_lu) or not is_cvr_lookup_member(mname_lu):
                            continue
                        base_lu = mname_lu.rsplit("/", 1)[-1].lower()
                        if base_lu.endswith((".xlsx", ".xls", ".xlsm", ".xlsb", ".ods")):
                            tmp_lu: Path | None = None
                            try:
                                with zf_lu.open(mname_lu, "r") as zfh_lu:
                                    tmp_lu = _write_stream_to_safe_path(
                                        zfh_lu, tmp_root, f"sec4_lu_{Path(base_lu).name}"
                                    )
                                archive_candidate_lookup.update(_load_nyc_candidacy_lookup(tmp_lu))
                            except Exception:
                                pass
                            finally:
                                if tmp_lu is not None:
                                    tmp_lu.unlink(missing_ok=True)
                        else:
                            try:
                                archive_candidate_lookup.update(
                                    load_candidacy_id_lookup(zf_lu.read(mname_lu))
                                )
                            except Exception:
                                pass
            except zipfile.BadZipFile:
                pass

        for mname, mpath in _iter_private_archive_members(
            archive_path, tmp_root=tmp_root, prefix="parch"
        ):
            _handle_member(mname, mpath)

        # Flush remaining small tabular clusters into temp Parquets.
        for sig in list(small_tab_frames.keys()):
            _flush_small_cluster_to_pq(sig)

        # Merge compatible headerless synthetic-column groups:
        # (a) If a ZIP has 1 named-header schema of width W plus headerless col_0..col_{W-1}
        #     siblings (e.g. FL 2016gen where 1 recount file includes the 19-col header and 67
        #     county files omit it), adopt the named header so all counties merge into one table!
        # (b) If all groups are synthetic col_0..col_{k-1} within 4 columns of each other (e.g.
        #     one county has a stray trailing tab), pad narrower files and merge into one table.
        if len(schema_pq_groups) > 1:
            synth_groups: dict[tuple[str, ...], tuple[int, tuple[str, ...]]] = {}
            named_groups: dict[tuple[str, ...], tuple[list[str], tuple[str, ...]]] = {}
            for col_tuple in schema_pq_groups:
                data_cols = [c for c in col_tuple if not c.startswith("_source_")]
                src_cols = tuple(c for c in col_tuple if c.startswith("_source_"))
                if data_cols and all(_SYNTHETIC_COL_RE.match(c) for c in data_cols):
                    synth_groups[col_tuple] = (len(data_cols), src_cols)
                else:
                    named_groups[col_tuple] = (data_cols, src_cols)

            if synth_groups and len(named_groups) == 1:
                named_tuple = next(iter(named_groups))
                named_data, named_src = named_groups[named_tuple]
                target_w = len(named_data)
                if all(w == target_w for w, _ in synth_groups.values()):
                    all_src_cols = tuple(
                        dict.fromkeys(
                            list(named_src) + [sc for _, scs in synth_groups.values() for sc in scs]
                        )
                    )
                    unified_cols = tuple(named_data) + all_src_cols
                    unified_pqs: list[Path] = []
                    unified_members = 0
                    pad_idx = 0
                    merged_cons_a: dict[str, int] = {}
                    for col_tuple, pqs in sorted(schema_pq_groups.items()):
                        if col_tuple in schema_conservation:
                            for ck, cv in schema_conservation[col_tuple].items():
                                merged_cons_a[ck] = merged_cons_a.get(ck, 0) + int(cv)
                        unified_members += schema_member_counts.get(col_tuple, len(pqs))
                        if col_tuple == unified_cols:
                            unified_pqs.extend(pqs)
                            continue
                        is_synth = col_tuple in synth_groups
                        for sp in pqs:
                            pad_idx += 1
                            tbl = pq.read_table(sp)
                            n_rows = tbl.num_rows
                            arrays: list[pa.Array] = []
                            for idx_d, cname in enumerate(named_data):
                                src_name = f"col_{idx_d}" if is_synth else cname
                                arrays.append(tbl.column(src_name).cast(pa.string()))
                            for sc in all_src_cols:
                                if sc in tbl.schema.names:
                                    arrays.append(tbl.column(sc).cast(pa.string()))
                                else:
                                    arrays.append(pa.array([""] * n_rows, type=pa.string()))
                            aligned = pa.Table.from_arrays(arrays, names=list(unified_cols))
                            pad_pq = tmp_root / f"priv_align_{pad_idx}.parquet"
                            pq.write_table(aligned, pad_pq, compression="zstd")
                            sp.unlink(missing_ok=True)
                            unified_pqs.append(pad_pq)
                    schema_pq_groups.clear()
                    schema_member_counts.clear()
                    schema_conservation.clear()
                    schema_pq_groups[unified_cols] = unified_pqs
                    schema_member_counts[unified_cols] = unified_members
                    if merged_cons_a:
                        schema_conservation[unified_cols] = merged_cons_a
            elif synth_groups and not named_groups:
                max_w = max(w for w, _ in synth_groups.values())
                min_w = min(w for w, _ in synth_groups.values())
                all_src_cols = tuple(
                    dict.fromkeys(sc for _, scs in synth_groups.values() for sc in scs)
                )
                if max_w - min_w <= 4:
                    unified_cols = tuple(f"col_{i}" for i in range(max_w)) + all_src_cols
                    unified_pqs = []
                    unified_members = 0
                    pad_idx = 0
                    merged_cons_b: dict[str, int] = {}
                    for col_tuple, pqs in sorted(schema_pq_groups.items()):
                        if col_tuple in schema_conservation:
                            for ck, cv in schema_conservation[col_tuple].items():
                                merged_cons_b[ck] = merged_cons_b.get(ck, 0) + int(cv)
                        unified_members += schema_member_counts.get(col_tuple, len(pqs))
                        if col_tuple == unified_cols:
                            unified_pqs.extend(pqs)
                            continue
                        for sp in pqs:
                            pad_idx += 1
                            tbl = pq.read_table(sp)
                            n_rows = tbl.num_rows
                            arrays = []
                            for cname in unified_cols:
                                if cname in tbl.schema.names:
                                    arrays.append(tbl.column(cname).cast(pa.string()))
                                elif cname.startswith("_source_"):
                                    arrays.append(pa.array([""] * n_rows, type=pa.string()))
                                else:
                                    arrays.append(pa.nulls(n_rows, type=pa.string()))
                            padded = pa.Table.from_arrays(arrays, names=list(unified_cols))
                            pad_pq = tmp_root / f"priv_pad_{pad_idx}.parquet"
                            pq.write_table(padded, pad_pq, compression="zstd")
                            sp.unlink(missing_ok=True)
                            unified_pqs.append(pad_pq)
                    schema_pq_groups.clear()
                    schema_member_counts.clear()
                    schema_conservation.clear()
                    schema_pq_groups[unified_cols] = unified_pqs
                    schema_member_counts[unified_cols] = unified_members
                    if merged_cons_b:
                        schema_conservation[unified_cols] = merged_cons_b

        # Post-merge canonical rename for known headerless FL DOS 19-col / NYC EDLevel 22-col
        # archives (applies to both multi-schema unified and uniform single-schema archives).
        if apply_canonical_headers and len(schema_pq_groups) == 1:
            only_cols = next(iter(schema_pq_groups))
            only_data = [c for c in only_cols if not c.startswith("_source_")]
            if only_data and all(
                re.match(r"^(?:col_\d+|unnamed:\s*\d+)$", str(c).strip(), re.I) for c in only_data
            ):
                canon_ov = resolve_canonical_header_override(
                    source_r2_key, col_count=len(only_data)
                )
                if canon_ov is not None:
                    data_iter = iter(canon_ov)
                    new_cols = tuple(
                        c if c.startswith("_source_") else next(data_iter) for c in only_cols
                    )
                    renamed_pqs: list[Path] = []
                    for r_idx, sp in enumerate(schema_pq_groups[only_cols]):
                        tbl = pq.read_table(sp).rename_columns(list(new_cols))
                        rpq = tmp_root / f"priv_canon_{r_idx}.parquet"
                        pq.write_table(tbl, rpq, compression="zstd")
                        sp.unlink(missing_ok=True)
                        renamed_pqs.append(rpq)
                    m_cnt = schema_member_counts.pop(only_cols)
                    m_cons = schema_conservation.pop(only_cols, None)
                    schema_pq_groups.pop(only_cols)
                    schema_pq_groups[new_cols] = renamed_pqs
                    schema_member_counts[new_cols] = m_cnt
                    if m_cons is not None:
                        schema_conservation[new_cols] = m_cons

        artifacts: list[dict[str, Any]] = []

        # Emit tabular enclave Parquets grouped cleanly by exact Arrow column schema.
        if schema_pq_groups:
            tab_dir = stage_dir / "silver_private" / "v1" / "tabular"
            tab_dir.mkdir(parents=True, exist_ok=True)
            single_group = len(schema_pq_groups) == 1
            for col_tuple, part_pqs in sorted(schema_pq_groups.items()):
                sig8 = (
                    canonical_header_sig([c for c in col_tuple if not c.startswith("_source_")])[:8]
                    or hashlib.sha256("|".join(col_tuple).encode("utf-8")).hexdigest()[:8]
                )
                fname = (
                    f"priv_tab_{slug}.parquet"
                    if single_group
                    else f"priv_tab_{slug}__{sig8}.parquet"
                )
                out_pq = tab_dir / fname
                silver_key = f"{PRIVATE_SILVER_PREFIX}/tabular/{fname}"
                _concat_parquet_files_streaming(part_pqs, out_pq)
                pq_p, rec_p = _write_private_enclave_receipt(
                    out_pq,
                    silver_r2_key=silver_key,
                    source_urls=source_urls,
                    entity_grain="private_enclave_tabular",
                    raw_sha256=raw_sha256,
                    conservation=schema_conservation.get(col_tuple),
                    extra_meta={
                        **base_meta,
                        "extractor": "duckdb_read_csv" if is_chunked else "enclave_archive_tabular",
                        "member_parts_merged": int(
                            schema_member_counts.get(col_tuple, len(part_pqs))
                        ),
                    },
                )
                artifacts.append(
                    _upload_private_pair(
                        client,
                        pq_p,
                        rec_p,
                        silver_key,
                        family="tabular",
                        upload=upload,
                        keep_local=keep_local,
                    )
                )

        # Emit GIS enclave Parquet if any GIS members were found.
        if gis_part_pqs:
            gis_dir = stage_dir / "silver_private" / "v1" / "geojson"
            gis_dir.mkdir(parents=True, exist_ok=True)
            fname = f"priv_gis_{slug}.parquet"
            out_pq = gis_dir / fname
            silver_key = f"{PRIVATE_SILVER_PREFIX}/geojson/{fname}"
            _concat_parquet_files_streaming(gis_part_pqs, out_pq)
            gis_meta: dict[str, Any] = {**base_meta, "extractor": "duckdb_st_read"}
            if archive_gis_exceeded:
                gis_meta["exceeded_transfer_limit"] = True
            if archive_gis_gaps:
                gis_meta["source_gaps"] = archive_gis_gaps
            pq_p, rec_p = _write_private_enclave_receipt(
                out_pq,
                silver_r2_key=silver_key,
                source_urls=source_urls,
                entity_grain="private_enclave_gis",
                raw_sha256=raw_sha256,
                extra_meta=gis_meta,
            )
            artifacts.append(
                _upload_private_pair(
                    client,
                    pq_p,
                    rec_p,
                    silver_key,
                    family="geojson",
                    upload=upload,
                    keep_local=keep_local,
                )
            )

        # Emit CVR canonical Parquet if any CVR members were found.
        collapsed_cvr = _collapse_cvr_frames(cvr_frames)
        if not collapsed_cvr.empty:
            cvr_meta = dict(base_meta)
            if archive_candidate_lookup:
                cvr_meta["nyc_candidacy_lookup_size"] = len(archive_candidate_lookup)
                cvr_meta["nyc_candidacy_ids_resolved"] = archive_lookup_resolved
            artifacts.append(
                _emit_private_cvr_df(
                    collapsed_cvr,
                    stage_dir=stage_dir,
                    fname=f"priv_cvr_{slug}.parquet",
                    source_urls=source_urls,
                    raw_sha256=raw_sha256,
                    extra_meta=cvr_meta,
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                )
            )

        return artifacts, pdf_results, skipped_members
    finally:
        for pqs in schema_pq_groups.values():
            for p in pqs:
                p.unlink(missing_ok=True)
        for gp in gis_part_pqs:
            gp.unlink(missing_ok=True)


def _process_single_private_file(
    raw_path: Path,
    *,
    row: Mapping[str, Any],
    slug: str,
    tmp_root: Path,
    stage_dir: Path,
    bucket: str,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    max_pdf_pages: int,
    min_free_gib: float,
    duckdb_csv_threshold_bytes: int,
    extra_candidate_lookup: Mapping[str, str] | None = None,
    apply_canonical_headers: bool = False,
) -> tuple[list[dict[str, Any]], list[PdfExtractionResult], str]:
    """Dispatch a single local/downloaded private-enclave raw file by magic bytes + format."""
    rk = _clean_str(row.get("r2_key"))
    sha = _clean_str(row.get("sha256")) or file_sha256(raw_path)
    source_group = _clean_str(row.get("source_group")) or "private_enclave"
    source_trust = _infer_source_trust(rk, source_group, _clean_str(row.get("source_trust")))
    vendor_hint = _clean_str(row.get("vendor_hint"))
    route = _clean_str(row.get("route"))
    delim_hint = _clean_str(row.get("delimiter"))
    hdr_idx_hint = _clean_int(row.get("header_row_index"))
    enc_hint = _clean_str(row.get("encoding"))

    src_urls = [f"r2://{bucket}/{rk}"]
    raw_shas = {rk: sha} if sha else None
    state_abbr = _infer_state_abbr(rk)
    years = extract_election_years(rk)
    cycle = int(years[0]) if years else 0
    base_meta = {
        "source_group": source_group,
        "source_r2_key": rk,
        "selection_reason": _clean_str(row.get("_enclave_selection_reason")),
    }

    kind = _magic_sniff_kind(raw_path, declared_name=rk)
    if kind == "empty":
        return [], [], "empty_file"

    # 1. ZIP / TAR archives (RDH shapefiles, Census PL zips, Bandera tar.gz, voter zips, CVR zips)
    if kind in ("zip", "tar", "zip_gz"):
        target_archive = raw_path
        unpacked_zip: Path | None = None
        try:
            if kind == "zip_gz":
                unpacked_zip = tmp_root / "unpacked_archive.zip"
                with gzip.open(raw_path, "rb") as gi, unpacked_zip.open("wb") as go:
                    shutil.copyfileobj(gi, go, length=4 * 1024 * 1024)
                target_archive = unpacked_zip
            arts, pdfs, skipped_m = _process_private_archive(
                target_archive,
                source_r2_key=rk,
                source_sha256=sha,
                slug=slug,
                source_group=source_group,
                source_trust=source_trust,
                source_urls=src_urls,
                raw_sha256=raw_shas,
                is_chunked=False,
                tmp_root=tmp_root,
                stage_dir=stage_dir,
                client=client,
                upload=upload,
                keep_local=keep_local,
                max_pdf_pages=max_pdf_pages,
                min_free_gib=min_free_gib,
                duckdb_csv_threshold_bytes=duckdb_csv_threshold_bytes,
                extra_meta_base=base_meta,
                extra_candidate_lookup=extra_candidate_lookup,
                apply_canonical_headers=apply_canonical_headers,
            )
        finally:
            if unpacked_zip is not None:
                unpacked_zip.unlink(missing_ok=True)
        if not arts and not pdfs:
            reason = skipped_m[0]["reason"] if skipped_m else "empty_archive"
            return [], [], reason
        return arts, pdfs, ""

    # 2. PDF document (individual private PDF or `.dat` whose magic is %PDF)
    if kind == "pdf":
        res = _extract_private_pdf_document(
            raw_path,
            source_r2_key=rk,
            source_sha256=sha,
            source_group=source_group,
            source_trust=source_trust,
            max_pages=max_pdf_pages,
        )
        return [], [res], ""

    # 3. Direct vector GIS (.gpkg/.shp/.kml/.fgb or gzipped)
    if kind in ("gis", "gis_gz"):
        out_dir = stage_dir / "silver_private" / "v1" / "geojson"
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"priv_gis_{slug}.parquet"
        out_pq = out_dir / fname
        silver_key = f"{PRIVATE_SILVER_PREFIX}/geojson/{fname}"
        target_gis = raw_path
        unpacked: Path | None = None
        try:
            if kind == "gis_gz":
                inner_name = Path(rk).name[:-3] if rk.lower().endswith(".gz") else "layer.gpkg"
                unpacked = tmp_root / _safe_rel_path(inner_name).name
                with gzip.open(raw_path, "rb") as gi, unpacked.open("wb") as go:
                    shutil.copyfileobj(gi, go, length=4 * 1024 * 1024)
                target_gis = unpacked
            n_rows = _duckdb_private_gis_to_parquet(
                target_gis,
                out_pq,
                source_r2_key=rk,
                source_sha256=sha,
                tmp_root=tmp_root,
            )
        finally:
            if unpacked is not None:
                unpacked.unlink(missing_ok=True)
        if n_rows <= 0:
            out_pq.unlink(missing_ok=True)
            return [], [], "empty_gis"
        pq_p, rec_p = _write_private_enclave_receipt(
            out_pq,
            silver_r2_key=silver_key,
            source_urls=src_urls,
            entity_grain="private_enclave_gis",
            raw_sha256=raw_shas,
            extra_meta={**base_meta, "extractor": "duckdb_st_read"},
        )
        return (
            [
                _upload_private_pair(
                    client,
                    pq_p,
                    rec_p,
                    silver_key,
                    family="geojson",
                    upload=upload,
                    keep_local=keep_local,
                )
            ],
            [],
            "",
        )

    # 4. JSON / Esri JSON / GeoJSON / JSONL (WV precincts, ny_socrata_*, Dominion JSON)
    if kind == "json":
        if is_control_metadata_json(rk):
            return [], [], "control_metadata_json"
        # Check large GeoJSON via DuckDB ST_Read to bound RAM.
        sz = raw_path.stat().st_size
        if sz > DUCKDB_LARGE_GIS_THRESHOLD_BYTES and rk.lower().endswith(
            (".geojson", ".geojson.gz")
        ):
            out_dir = stage_dir / "silver_private" / "v1" / "geojson"
            out_dir.mkdir(parents=True, exist_ok=True)
            fname = f"priv_gis_{slug}.parquet"
            out_pq = out_dir / fname
            silver_key = f"{PRIVATE_SILVER_PREFIX}/geojson/{fname}"
            target_gj = raw_path
            unpacked_gj: Path | None = None
            try:
                if rk.lower().endswith(".gz"):
                    unpacked_gj = tmp_root / "large_layer.geojson"
                    with gzip.open(raw_path, "rb") as gi, unpacked_gj.open("wb") as go:
                        shutil.copyfileobj(gi, go, length=4 * 1024 * 1024)
                    target_gj = unpacked_gj
                n_rows = _duckdb_private_gis_to_parquet(
                    target_gj,
                    out_pq,
                    source_r2_key=rk,
                    source_sha256=sha,
                    tmp_root=tmp_root,
                )
            finally:
                if unpacked_gj is not None:
                    unpacked_gj.unlink(missing_ok=True)
            if n_rows > 0:
                pq_p, rec_p = _write_private_enclave_receipt(
                    out_pq,
                    silver_r2_key=silver_key,
                    source_urls=src_urls,
                    entity_grain="private_enclave_gis",
                    raw_sha256=raw_shas,
                    extra_meta={**base_meta, "extractor": "duckdb_st_read"},
                )
                return (
                    [
                        _upload_private_pair(
                            client,
                            pq_p,
                            rec_p,
                            silver_key,
                            family="geojson",
                            upload=upload,
                            keep_local=keep_local,
                        )
                    ],
                    [],
                    "",
                )
            out_pq.unlink(missing_ok=True)

        # Check explicit CVR JSON / JSONL before generic tabular JSON.
        if _is_explicit_cvr_key(
            rk, source_group=source_group, vendor_hint=vendor_hint, route=route
        ):
            try:
                lu_stats_j: dict[str, int] = {}
                cdf = _parse_private_cvr_file(
                    raw_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    state_abbr=state_abbr,
                    cycle=cycle,
                    source_trust=source_trust,
                    tmp_root=tmp_root,
                    extra_candidate_lookup=extra_candidate_lookup,
                    lookup_stats=lu_stats_j,
                )
                if not cdf.empty:
                    return (
                        [
                            _emit_private_cvr_df(
                                cdf,
                                stage_dir=stage_dir,
                                fname=f"priv_cvr_{slug}.parquet",
                                source_urls=src_urls,
                                raw_sha256=raw_shas,
                                extra_meta={**base_meta, **lu_stats_j},
                                client=client,
                                upload=upload,
                                keep_local=keep_local,
                            )
                        ],
                        [],
                        "",
                    )
            except Exception:
                pass

        raw_bytes = raw_path.read_bytes()
        jkind = classify_json_payload(raw_bytes, r2_key=rk)
        if jkind == "control_metadata":
            return [], [], "control_metadata_json"
        if jkind == "unreadable":
            return [], [], "unreadable_json"
        if jkind == "esri_gis":
            gdf = parse_esri_json_to_geojson_df(
                raw_bytes,
                source_r2_key=rk,
                source_sha256=sha,
                source_group=source_group,
                source_trust=source_trust,
                drop_cols=(),
            )
            if gdf.empty:
                return [], [], "empty_esri_gis"
            return (
                [
                    _emit_private_gis_df(
                        gdf,
                        stage_dir=stage_dir,
                        fname=f"priv_gis_{slug}.parquet",
                        source_urls=src_urls,
                        raw_sha256=raw_shas,
                        extra_meta={
                            **base_meta,
                            "extractor": "esri_json",
                            **extract_df_gap_meta(gdf),
                        },
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                    )
                ],
                [],
                "",
            )
        if jkind == "tally_enr":
            enr_df = parse_tally_enr_json(
                raw_bytes,
                source_r2_key=rk,
                source_sha256=sha,
                state_abbr=state_abbr,
                source_trust=source_trust,
            )
            if not enr_df.empty:
                return (
                    [
                        _emit_private_tabular_df(
                            enr_df,
                            stage_dir=stage_dir,
                            fname=f"priv_tab_{slug}.parquet",
                            source_urls=src_urls,
                            raw_sha256=raw_shas,
                            extra_meta={**base_meta, "extractor": "tally_enr_json"},
                            client=client,
                            upload=upload,
                            keep_local=keep_local,
                        )
                    ],
                    [],
                    "",
                )
        tdf = parse_structured_json_table(
            raw_bytes,
            source_r2_key=rk,
            source_sha256=sha,
            source_group=source_group,
            source_trust=source_trust,
            drop_cols=(),
        )
        if tdf.empty:
            return [], [], "empty_json_table"
        return (
            [
                _emit_private_tabular_df(
                    tdf,
                    stage_dir=stage_dir,
                    fname=f"priv_tab_{slug}.parquet",
                    source_urls=src_urls,
                    raw_sha256=raw_shas,
                    extra_meta={
                        **base_meta,
                        "extractor": "structured_json",
                        **extract_df_gap_meta(tdf),
                    },
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                )
            ],
            [],
            "",
        )

    # 5. Excel workbooks (.xlsx / .xls, including `.dat` sniffed as XLSX/OLE2!)
    if kind in ("xlsx", "xls"):
        xls_path = raw_path
        alias_path: Path | None = None
        if raw_path.suffix.lower() not in (".xlsx", ".xls", ".xlsm"):
            alias_path = tmp_root / f"sniffed_workbook.{kind}"
            shutil.copyfile(raw_path, alias_path)
            xls_path = alias_path
        try:
            xls_is_non_cvr = _columns_indicate_non_cvr_table(_peek_xlsx_columns(xls_path))
            is_cvr = not xls_is_non_cvr and _is_explicit_cvr_key(
                rk, source_group=source_group, vendor_hint=vendor_hint, route=route
            )
            if is_cvr:
                cdf = aggregate_ess_xlsx_cvr(
                    xls_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_trust=source_trust,
                    jurisdiction_name=state_abbr,
                    election_label=str(cycle) if cycle > 0 else "",
                    reconciled_vs_official=False,
                )
                cdf = _collapse_cvr_frames([cdf])
                if not cdf.empty:
                    return (
                        [
                            _emit_private_cvr_df(
                                cdf,
                                stage_dir=stage_dir,
                                fname=f"priv_cvr_{slug}.parquet",
                                source_urls=src_urls,
                                raw_sha256=raw_shas,
                                extra_meta=base_meta,
                                client=client,
                                upload=upload,
                                keep_local=keep_local,
                            )
                        ],
                        [],
                        "",
                    )
            edf = _read_private_excel_df(
                xls_path,
                source_r2_key=rk,
                source_sha256=sha,
            )
            if edf.empty:
                return [], [], "empty_excel"
            if (
                not _is_voter_or_absentee_path(rk, source_group)
                and not xls_is_non_cvr
                and not _columns_indicate_non_cvr_table(edf.columns)
                and is_ballot_level_cvr_dataframe(edf)
            ):
                cdf = aggregate_ess_xlsx_cvr(
                    xls_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_trust=source_trust,
                    jurisdiction_name=state_abbr,
                    election_label=str(cycle) if cycle > 0 else "",
                    reconciled_vs_official=False,
                )
                cdf = _collapse_cvr_frames([cdf])
                if not cdf.empty:
                    return (
                        [
                            _emit_private_cvr_df(
                                cdf,
                                stage_dir=stage_dir,
                                fname=f"priv_cvr_{slug}.parquet",
                                source_urls=src_urls,
                                raw_sha256=raw_shas,
                                extra_meta=base_meta,
                                client=client,
                                upload=upload,
                                keep_local=keep_local,
                            )
                        ],
                        [],
                        "",
                    )
            return (
                [
                    _emit_private_tabular_df(
                        edf,
                        stage_dir=stage_dir,
                        fname=f"priv_tab_{slug}.parquet",
                        source_urls=src_urls,
                        raw_sha256=raw_shas,
                        extra_meta={**base_meta, "extractor": "calamine_excel"},
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                    )
                ],
                [],
                "",
            )
        finally:
            if alias_path is not None:
                alias_path.unlink(missing_ok=True)

    # 6. XML CVR (Hart / NIST)
    if kind == "xml":
        if not _is_voter_or_absentee_path(rk, source_group):
            lu_stats_x: dict[str, int] = {}
            cdf = _parse_private_cvr_file(
                raw_path,
                source_r2_key=rk,
                source_sha256=sha,
                state_abbr=state_abbr,
                cycle=cycle,
                source_trust=source_trust,
                tmp_root=tmp_root,
                extra_candidate_lookup=extra_candidate_lookup,
                lookup_stats=lu_stats_x,
            )
            if not cdf.empty:
                return (
                    [
                        _emit_private_cvr_df(
                            cdf,
                            stage_dir=stage_dir,
                            fname=f"priv_cvr_{slug}.parquet",
                            source_urls=src_urls,
                            raw_sha256=raw_shas,
                            extra_meta={**base_meta, **lu_stats_x},
                            client=client,
                            upload=upload,
                            keep_local=keep_local,
                        )
                    ],
                    [],
                    "",
                )
        return [], [], "unsupported_non_cvr_xml"

    # 7. Already Parquet file inside raw prefix (e.g. misrouted raw parquet)
    if kind == "parquet":
        out_dir = stage_dir / "silver_private" / "v1" / "tabular"
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"priv_tab_{slug}.parquet"
        out_pq = out_dir / fname
        silver_key = f"{PRIVATE_SILVER_PREFIX}/tabular/{fname}"
        _concat_parquet_files_streaming([raw_path], out_pq)
        pq_p, rec_p = _write_private_enclave_receipt(
            out_pq,
            silver_r2_key=silver_key,
            source_urls=src_urls,
            entity_grain="private_enclave_tabular",
            raw_sha256=raw_shas,
            extra_meta={**base_meta, "extractor": "parquet_recompress"},
        )
        return (
            [
                _upload_private_pair(
                    client,
                    pq_p,
                    rec_p,
                    silver_key,
                    family="tabular",
                    upload=upload,
                    keep_local=keep_local,
                )
            ],
            [],
            "",
        )

    # 8. Delimited text / CSV / TSV / TXT / DAT / PrefLib RCV
    base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", rk.lower().rsplit("/", 1)[-1])
    if any(base_no_comp.endswith(ext) for ext in PREFLIB_EXTS):
        lu_stats_p: dict[str, int] = {}
        cdf = _parse_private_cvr_file(
            raw_path,
            source_r2_key=rk,
            source_sha256=sha,
            state_abbr=state_abbr,
            cycle=cycle,
            source_trust=source_trust,
            tmp_root=tmp_root,
            extra_candidate_lookup=extra_candidate_lookup,
            lookup_stats=lu_stats_p,
        )
        if cdf.empty:
            return [], [], "empty_preflib_cvr"
        return (
            [
                _emit_private_cvr_df(
                    cdf,
                    stage_dir=stage_dir,
                    fname=f"priv_cvr_{slug}.parquet",
                    source_urls=src_urls,
                    raw_sha256=raw_shas,
                    extra_meta={**base_meta, **lu_stats_p},
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                )
            ],
            [],
            "",
        )

    # Peek text head to check CVR vs tabular without loading multi-GB files into RAM.
    with raw_path.open("rb") as pf:
        head_raw = pf.read(32_768)
    if head_raw[:2] == b"\x1f\x8b":
        with gzip.open(raw_path, "rb") as gzf:
            head_raw = gzf.read(32_768)
    elif head_raw[:3] == b"BZh":
        with bz2.open(raw_path, "rb") as bzf:
            head_raw = bzf.read(32_768)
    head_txt = _decode_private_text_bytes(head_raw, hint_encoding=enc_hint)

    is_voter_path = _is_voter_or_absentee_path(rk, source_group)
    head_cols = _peek_delimited_columns(head_txt, delimiter=delim_hint)
    head_is_non_cvr = _columns_indicate_non_cvr_table(head_cols)
    is_explicit_cvr = _is_explicit_cvr_key(
        rk, source_group=source_group, vendor_hint=vendor_hint, route=route
    )
    if (
        not is_voter_path
        and not head_is_non_cvr
        and (
            _text_sample_looks_cvr(head_txt)
            or (is_explicit_cvr and not _looks_like_aggregated_summary_table(head_txt))
        )
    ):
        cdf = _aggregate_private_cvr_delimited_file(
            raw_path,
            source_r2_key=rk,
            source_sha256=sha,
            source_trust=source_trust,
            jurisdiction_name=state_abbr,
            election_label=str(cycle) if cycle > 0 else "",
        )
        cdf = _collapse_cvr_frames([cdf])
        cvr_meta = dict(base_meta)
        if extra_candidate_lookup and not cdf.empty:
            cdf, resolved_n = _apply_candidate_lookup(cdf, extra_candidate_lookup)
            cvr_meta["nyc_candidacy_lookup_size"] = len(extra_candidate_lookup)
            cvr_meta["nyc_candidacy_ids_resolved"] = resolved_n
        if not cdf.empty:
            return (
                [
                    _emit_private_cvr_df(
                        cdf,
                        stage_dir=stage_dir,
                        fname=f"priv_cvr_{slug}.parquet",
                        source_urls=src_urls,
                        raw_sha256=raw_shas,
                        extra_meta=cvr_meta,
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                    )
                ],
                [],
                "",
            )

    # CRITICAL SPEED & MEMORY RULE: Files > 15 MiB stream directly via DuckDB CLI!
    sz = raw_path.stat().st_size
    if sz > duckdb_csv_threshold_bytes:
        out_dir = stage_dir / "silver_private" / "v1" / "tabular"
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"priv_tab_{slug}.parquet"
        out_pq = out_dir / fname
        silver_key = f"{PRIVATE_SILVER_PREFIX}/tabular/{fname}"
        eff_delim, eff_skip, is_headerless = _detect_delim_and_header_state(
            head_txt,
            delimiter=delim_hint,
            header_row_index=hdr_idx_hint,
            r2_key=rk,
        )
        hdr_ov = (
            _resolve_header_override_from_head(head_txt, eff_delim, rk)
            if (is_headerless and apply_canonical_headers)
            else None
        )
        csv_res = _duckdb_private_csv_to_parquet(
            raw_path,
            out_pq,
            source_r2_key=rk,
            source_sha256=sha,
            delimiter=eff_delim,
            has_header=False if is_headerless else None,
            header_override=hdr_ov,
            skip_rows=0 if is_headerless else eff_skip,
            hint_encoding=enc_hint,
            tmp_root=tmp_root,
        )
        if csv_res.silver_rows <= 0:
            out_pq.unlink(missing_ok=True)
            return [], [], "empty_csv"
        pq_p, rec_p = _write_private_enclave_receipt(
            out_pq,
            silver_r2_key=silver_key,
            source_urls=src_urls,
            entity_grain="private_enclave_tabular",
            raw_sha256=raw_shas,
            conservation=csv_res.to_conservation_dict(),
            extra_meta={**base_meta, "extractor": "duckdb_read_csv"},
        )
        return (
            [
                _upload_private_pair(
                    client,
                    pq_p,
                    rec_p,
                    silver_key,
                    family="tabular",
                    upload=upload,
                    keep_local=keep_local,
                )
            ],
            [],
            "",
        )

    # Small delimited file (<= 15 MiB): decode_text_bytes + pandas (handles UTF-16 & stray NULs).
    df, read_stats = _read_small_delimited_private(
        raw_path.read_bytes(),
        delimiter=delim_hint,
        header_row_index=hdr_idx_hint,
        encoding=enc_hint,
        r2_key=rk,
        return_stats=True,
    )
    if df.empty:
        return [], [], "empty_csv"
    df = _coerce_frame_to_arrow_strings(df)
    small_hdr_ov = (
        resolve_canonical_header_override(rk, col_count=len(df.columns))
        if apply_canonical_headers
        else None
    )
    if small_hdr_ov is not None and all(
        re.match(r"^(?:col_\d+|unnamed:\s*\d+)$", str(c).strip(), re.I) for c in df.columns
    ):
        df.columns = list(small_hdr_ov)
    if (
        not is_voter_path
        and not head_is_non_cvr
        and not _columns_indicate_non_cvr_table(df.columns)
        and is_ballot_level_cvr_dataframe(df)
    ):
        cdf = _aggregate_private_cvr_delimited_file(
            raw_path,
            source_r2_key=rk,
            source_sha256=sha,
            source_trust=source_trust,
            jurisdiction_name=state_abbr,
            election_label=str(cycle) if cycle > 0 else "",
        )
        cdf = _collapse_cvr_frames([cdf])
        cvr_meta = dict(base_meta)
        if extra_candidate_lookup and not cdf.empty:
            cdf, resolved_n = _apply_candidate_lookup(cdf, extra_candidate_lookup)
            cvr_meta["nyc_candidacy_lookup_size"] = len(extra_candidate_lookup)
            cvr_meta["nyc_candidacy_ids_resolved"] = resolved_n
        if not cdf.empty:
            return (
                [
                    _emit_private_cvr_df(
                        cdf,
                        stage_dir=stage_dir,
                        fname=f"priv_cvr_{slug}.parquet",
                        source_urls=src_urls,
                        raw_sha256=raw_shas,
                        extra_meta=cvr_meta,
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                    )
                ],
                [],
                "",
            )
    prov = pd.DataFrame(
        {
            "_source_r2_key": [rk] * len(df),
            "_source_sha256": [sha] * len(df),
        }
    )
    for pcol in prov.columns:
        if pcol in df.columns:
            df = df.drop(columns=[pcol])
    df = pd.concat([df.reset_index(drop=True), prov], axis=1)
    return (
        [
            _emit_private_tabular_df(
                df,
                stage_dir=stage_dir,
                fname=f"priv_tab_{slug}.parquet",
                source_urls=src_urls,
                raw_sha256=raw_shas,
                conservation={
                    "raw_rows": int(read_stats.get("raw_rows") or len(df)),
                    "silver_rows": len(df),
                    "banner_rows": int(read_stats.get("banner_rows") or 0),
                    "header_rows": int(read_stats.get("header_rows") or 0),
                    "footer_rows": 0,
                    "blank_rows": 0,
                    "bad_rows": int(read_stats.get("bad_rows") or 0),
                    "bad_rows_allowed": int(read_stats.get("bad_rows_allowed") or 0),
                },
                extra_meta={**base_meta, "extractor": "pandas_delimited"},
                client=client,
                upload=upload,
                keep_local=keep_local,
            )
        ],
        [],
        "",
    )


# ---------------------------------------------------------------------------
# Resumability (`--resume`) & PDF Flush
# ---------------------------------------------------------------------------


def _artifact_record_from_disk(pq_path: Path, enclave_root: Path) -> dict[str, Any]:
    rel = pq_path.relative_to(enclave_root).as_posix()
    family = rel.split("/", 1)[0] if "/" in rel else "tabular"
    silver_key = f"{PRIVATE_SILVER_PREFIX}/{rel}"
    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
    meta = pq.read_metadata(pq_path)
    return {
        "silver_r2_key": silver_key,
        "receipt_r2_key": f"{silver_key}.sha256.json",
        "family": family,
        "enclave_classification": ENCLAVE_CLASSIFICATION,
        "silver_prefix": PRIVATE_SILVER_PREFIX,
        "parquet_bytes": int(size_bytes),
        "parquet_sha256": sha_hex,
        "parquet_md5": md5_hex,
        "row_count": int(meta.num_rows),
        "col_count": int(meta.num_columns),
        "uploaded": False,
        "resumed": True,
    }


def _find_verified_resume_artifacts(stage_dir: Path, slug: str) -> list[dict[str, Any]]:
    """Return verified existing enclave Parquets for ``slug`` via ``verify_parquet_receipt``."""
    enclave_root = stage_dir / "silver_private" / "v1"
    if not enclave_root.is_dir():
        return []
    candidates: list[Path] = [
        enclave_root / "cvr_canonical" / f"priv_cvr_{slug}.parquet",
        enclave_root / "geojson" / f"priv_gis_{slug}.parquet",
        enclave_root / "tabular" / f"priv_tab_{slug}.parquet",
    ]
    tab_dir = enclave_root / "tabular"
    if tab_dir.is_dir():
        candidates.extend(sorted(tab_dir.glob(f"priv_tab_{slug}__*.parquet")))

    verified: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for p in candidates:
        if p in seen or not (p.is_file() and receipt_path_for(p).is_file()):
            continue
        seen.add(p)
        try:
            rec = verify_parquet_receipt(p)
            if rec.get("enclave_classification") != ENCLAVE_CLASSIFICATION:
                continue
            if rec.get("silver_prefix") != PRIVATE_SILVER_PREFIX:
                continue
            verified.append(_artifact_record_from_disk(p, enclave_root))
            receipts.append(rec)
        except Exception:
            continue
    if verified and not are_archive_receipts_complete(receipts):
        return []
    return verified


def _load_verified_pdf_parent_keys(stage_dir: Path) -> set[str]:
    """Read verified parent ``source_r2_key`` prefixes from ``priv_pdf_summary.parquet``."""
    sum_pq = stage_dir / "silver_private" / "v1" / "pdf_reports" / "priv_pdf_summary.parquet"
    if not (sum_pq.is_file() and receipt_path_for(sum_pq).is_file()):
        return set()
    try:
        rec = verify_parquet_receipt(sum_pq)
        if rec.get("enclave_classification") != ENCLAVE_CLASSIFICATION:
            return set()
        df = pd.read_parquet(sum_pq, columns=["source_r2_key"])
    except Exception:
        return set()
    return {str(k).split("::", 1)[0] for k in df["source_r2_key"].dropna().astype(str)}


def _flush_private_pdf_accumulator(
    pdf_results: Sequence[PdfExtractionResult],
    *,
    stage_dir: Path,
    bucket: str,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    resume: bool,
) -> list[dict[str, Any]]:
    """Write ``priv_pdf_summary.parquet`` + ``priv_pdf_tables.parquet`` with enclave receipts."""
    if not pdf_results:
        return []
    df_sum, df_rows = pdf_results_to_frames(pdf_results)
    pdf_dir = stage_dir / "silver_private" / "v1" / "pdf_reports"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    sum_path = pdf_dir / "priv_pdf_summary.parquet"
    tbl_path = pdf_dir / "priv_pdf_tables.parquet"

    incoming_keys = set(df_sum["source_r2_key"].astype(str))
    if resume and sum_path.is_file() and receipt_path_for(sum_path).is_file():
        try:
            verify_parquet_receipt(sum_path)
            old_sum = pd.read_parquet(sum_path)
            old_sum = old_sum.loc[~old_sum["source_r2_key"].astype(str).isin(incoming_keys)]
            df_sum = pd.concat([old_sum, df_sum], ignore_index=True)
        except Exception:
            pass
    if resume and tbl_path.is_file() and receipt_path_for(tbl_path).is_file() and not df_rows.empty:
        try:
            verify_parquet_receipt(tbl_path)
            old_tbl = pd.read_parquet(tbl_path)
            old_tbl = old_tbl.loc[~old_tbl["source_r2_key"].astype(str).isin(incoming_keys)]
            df_rows = pd.concat([old_tbl, df_rows], ignore_index=True)
        except Exception:
            pass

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

    artifacts: list[dict[str, Any]] = []
    if not df_sum.empty:
        sum_key = f"{PRIVATE_SILVER_PREFIX}/pdf_reports/priv_pdf_summary.parquet"
        pq_s, rec_s = write_silver_parquet(
            df_sum,
            sum_path,
            expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
            arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
            source_urls=src_urls,
            entity_grain="voter_aggregate",
            raw_sha256=sum_raw_shas,
            visibility="private",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key=sum_key,
            enclave_classification=ENCLAVE_CLASSIFICATION,
            conservation={"raw_rows": len(df_sum), "silver_rows": len(df_sum), "bad_rows": 0},
            extra_meta={
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_prefix": PRIVATE_SILVER_PREFIX,
                "documents_extracted": int(len(df_sum)),
                "pii_flagged_documents": int(df_sum["pii_flagged"].sum()),
                "needs_ocr_documents": int(df_sum["needs_ocr"].sum()),
            },
        )
        _stamp_existing_receipt_enclave(rec_s, silver_r2_key=sum_key)
        artifacts.append(
            _upload_private_pair(
                client,
                pq_s,
                rec_s,
                sum_key,
                family="pdf_reports",
                upload=upload,
                keep_local=keep_local,
            )
        )

    if not df_rows.empty:
        tbl_key = f"{PRIVATE_SILVER_PREFIX}/pdf_reports/priv_pdf_tables.parquet"
        pq_t, rec_t = write_silver_parquet(
            df_rows,
            tbl_path,
            expected_columns=PDF_TABLE_ROWS_COLUMNS,
            arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
            source_urls=src_urls,
            entity_grain="voter_aggregate",
            raw_sha256=tbl_raw_shas,
            visibility="private",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key=tbl_key,
            enclave_classification=ENCLAVE_CLASSIFICATION,
            conservation={"raw_rows": len(df_rows), "silver_rows": len(df_rows), "bad_rows": 0},
            extra_meta={
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_prefix": PRIVATE_SILVER_PREFIX,
                "table_rows_extracted": int(len(df_rows)),
            },
        )
        _stamp_existing_receipt_enclave(rec_t, silver_r2_key=tbl_key)
        artifacts.append(
            _upload_private_pair(
                client,
                pq_t,
                rec_t,
                tbl_key,
                family="pdf_reports",
                upload=upload,
                keep_local=keep_local,
            )
        )

    return artifacts


# ---------------------------------------------------------------------------
# End-to-End Orchestrator & CLI
# ---------------------------------------------------------------------------


def _resolve_or_download_single(
    client: R2Client | None,
    *,
    r2_key: str,
    dest_dir: Path,
    expected_size: int = 0,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
) -> tuple[Path, bool]:
    """Reuse verified local disk asset when present; otherwise download to ``dest_dir``."""
    local_path = resolve_local_asset_path(
        r2_key,
        eavs_data_dir=eavs_data_dir,
        corpora_root=corpora_root,
    )
    if local_path is not None and (
        expected_size <= 0 or local_path.stat().st_size == expected_size
    ):
        return local_path, False
    if client is None:
        raise RuntimeError(f"No R2Client configured to download missing asset {r2_key}")
    safe_leaf = re.sub(r"[^A-Za-z0-9._\-]+", "_", Path(r2_key).name) or "raw.bin"
    dest_path = dest_dir / safe_leaf
    client.download_to_file(r2_key, dest_path)
    return dest_path, True


def _expected_parser_version_for_private_artifact(
    silver_r2_key: str,
    source_r2_key: str = "",
) -> str:
    """Return the deterministic expected ``parser_version`` stamped for a private artifact."""
    if "/cvr_canonical/" in silver_r2_key:
        return adapter_parser_version("private_cvr")
    if "/pdf_reports/" in silver_r2_key:
        return adapter_parser_version("pdf_report")
    if source_r2_key and _CENSUS_PL_ZIP_RE.search(source_r2_key):
        return adapter_parser_version("census_cd_pl_zip")
    return adapter_parser_version("private_enclave")


def _run_one_single_row(
    row: Mapping[str, Any],
    *,
    client: R2Client | None,
    stage_dir: Path,
    bucket: str,
    upload: bool,
    keep_local: bool,
    resume: bool,
    resumed_pdf_parents: set[str],
    eavs_data_dir: Path | None,
    corpora_root: Path | None,
    max_file_bytes: int,
    max_pdf_pages: int,
    min_free_gib: float,
    duckdb_csv_threshold_bytes: int,
    extra_candidate_lookup: Mapping[str, str] | None = None,
    only_stale: bool = False,
    apply_canonical_headers: bool = False,
) -> dict[str, Any]:
    """Process one single private-enclave object inside an immediately cleaned temp directory."""
    rk = _clean_str(row.get("r2_key"))
    source_group = _clean_str(row.get("source_group")) or "private_enclave"
    slug = private_slug(rk, source_group)
    stored_bytes = _clean_int(row.get("stored_bytes") or row.get("bytes"))

    if max_file_bytes > 0 and stored_bytes > max_file_bytes:
        return {
            "r2_key": rk,
            "status": "skipped",
            "reason": "exceeds_max_file_mib",
            "artifacts": [],
            "pdf_results": [],
        }

    if only_stale:
        existing = _find_verified_resume_artifacts(stage_dir, slug)
        exp_sha = _clean_str(row.get("sha256")).lower()
        if existing and exp_sha:
            all_fresh = True
            for art in existing:
                skey = str(art["silver_r2_key"])
                rel = skey.removeprefix(f"{PRIVATE_SILVER_PREFIX}/")
                pq_f = stage_dir / "silver_private" / "v1" / rel
                exp_pver = _expected_parser_version_for_private_artifact(skey, rk)
                if not is_output_fresh(
                    pq_f,
                    expected_raw_shas={rk: exp_sha},
                    parser_version=exp_pver,
                    visibility="private",
                ):
                    all_fresh = False
                    break
            if all_fresh:
                return {
                    "r2_key": rk,
                    "status": "resumed_fresh",
                    "artifacts": existing,
                    "pdf_results": [],
                }
    elif resume:
        existing = _find_verified_resume_artifacts(stage_dir, slug)
        if existing:
            return {
                "r2_key": rk,
                "status": "resumed_existing",
                "artifacts": existing,
                "pdf_results": [],
            }
        if rk in resumed_pdf_parents:
            return {
                "r2_key": rk,
                "status": "resumed_existing_pdf",
                "artifacts": [],
                "pdf_results": [],
            }

    assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix="priv_single_") as td:
        td_root = Path(td)
        raw_path: Path | None = None
        is_temp_download = False
        try:
            raw_path, is_temp_download = _resolve_or_download_single(
                client,
                r2_key=rk,
                dest_dir=td_root,
                expected_size=stored_bytes,
                eavs_data_dir=eavs_data_dir,
                corpora_root=corpora_root,
            )
            arts, pdfs, skip_reason = _process_single_private_file(
                raw_path,
                row=row,
                slug=slug,
                tmp_root=td_root,
                stage_dir=stage_dir,
                bucket=bucket,
                client=client,
                upload=upload,
                keep_local=keep_local,
                max_pdf_pages=max_pdf_pages,
                min_free_gib=min_free_gib,
                duckdb_csv_threshold_bytes=duckdb_csv_threshold_bytes,
                extra_candidate_lookup=extra_candidate_lookup,
                apply_canonical_headers=apply_canonical_headers,
            )
            if arts or pdfs:
                return {
                    "r2_key": rk,
                    "status": "processed",
                    "artifacts": arts,
                    "pdf_results": pdfs,
                }
            return {
                "r2_key": rk,
                "status": "skipped",
                "reason": skip_reason or "no_output",
                "artifacts": [],
                "pdf_results": [],
            }
        except Exception as exc:
            return {
                "r2_key": rk,
                "status": "error",
                "error": f"{type(exc).__name__}:{_redact_error(exc)}",
                "artifacts": [],
                "pdf_results": [],
            }
        finally:
            if is_temp_download and raw_path is not None:
                raw_path.unlink(missing_ok=True)


def run_private_enclave_normalization(
    records: Sequence[Mapping[str, Any]],
    *,
    client: R2Client | None,
    stage_dir: Path,
    bucket: str = DEFAULT_RAW_BUCKET,
    max_archive_gib: float = DEFAULT_MAX_ARCHIVE_GIB,
    max_file_mib: int = 0,
    min_free_gib: float = DEFAULT_MIN_FREE_GIB,
    workers: int = 2,
    upload: bool = False,
    keep_local: bool = True,
    resume: bool = False,
    only_stale: bool = False,
    only: str = "all",
    limit: int = 0,
    max_pdf_pages: int = 80,
    duckdb_csv_threshold_bytes: int = DUCKDB_LARGE_CSV_THRESHOLD_BYTES,
    apply_canonical_headers: bool = False,
    extra_quarantine: Mapping[str, str] | None = None,
    skip_keys: set[str] | frozenset[str] | None = None,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    allowed_r2_keys: frozenset[str] | None = None,
    allowed_clusters: Sequence[str] = (),
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Normalize selected private-enclave archives and files into ``silver_private/v1/``."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

    chunked_archives, single_rows, excluded = select_private_enclave_targets(
        records,
        extra_quarantine=extra_quarantine,
        skip_keys=skip_keys,
        max_archive_gib=max_archive_gib,
        only=only,
        limit=limit,
        enforce_license_gate=enforce_license_gate,
    )
    unfiltered_single_rows = list(single_rows)
    if allowed_r2_keys is not None or allowed_clusters:
        if allowed_r2_keys is not None:
            assert_r2_keys_group_closure(
                allowed_r2_keys,
                part_groups={
                    arch.base_key: [p.r2_key for p in arch.parts] for arch in chunked_archives
                },
            )
        chunked_archives = [
            arch
            for arch in chunked_archives
            if matches_selective_filters(
                r2_keys=[arch.base_key, *(p.r2_key for p in arch.parts)],
                source_group=arch.source_group,
                slug=arch.slug,
                allowed_r2_keys=allowed_r2_keys,
                allowed_clusters=allowed_clusters,
            )
        ]
        single_rows = [
            row
            for row in single_rows
            if matches_selective_filters(
                r2_keys=_clean_str(row.get("r2_key")),
                source_group=_clean_str(row.get("source_group")),
                header_sig=_clean_str(row.get("header_sig")),
                slug=private_slug(
                    _clean_str(row.get("r2_key")),
                    _clean_str(row.get("source_group")) or "private_enclave",
                ),
                allowed_r2_keys=allowed_r2_keys,
                allowed_clusters=allowed_clusters,
            )
        ]
    # Pre-load sibling NYC CandidacyID_To_Name lookup tables once per parent directory
    # by scanning unfiltered single catalog rows sharing a parent directory with selected rows.
    selected_parent_dirs = {
        _clean_str(r.get("r2_key")).rsplit("/", 1)[0] if "/" in _clean_str(r.get("r2_key")) else ""
        for r in single_rows
    }
    sibling_lookups: dict[str, dict[str, str]] = {}
    lookup_keys: set[str] = set()
    for row in unfiltered_single_rows:
        rk = _clean_str(row.get("r2_key"))
        if is_cvr_lookup_member(rk):
            parent_dir = rk.rsplit("/", 1)[0] if "/" in rk else ""
            if parent_dir not in selected_parent_dirs:
                continue
            with tempfile.TemporaryDirectory(dir=stage_dir, prefix="priv_lu_") as lu_td:
                try:
                    lu_path, lu_is_tmp = _resolve_or_download_single(
                        client,
                        r2_key=rk,
                        dest_dir=Path(lu_td),
                        expected_size=_clean_int(row.get("stored_bytes") or row.get("bytes")),
                        eavs_data_dir=eavs_data_dir,
                        corpora_root=corpora_root,
                    )
                    loaded = _load_nyc_candidacy_lookup(lu_path)
                    if loaded:
                        sibling_lookups.setdefault(parent_dir, {}).update(loaded)
                        lookup_keys.add(rk)
                    if lu_is_tmp:
                        lu_path.unlink(missing_ok=True)
                except Exception:
                    pass
    if lookup_keys:
        single_rows = [r for r in single_rows if _clean_str(r.get("r2_key")) not in lookup_keys]
    resumed_pdf_parents = _load_verified_pdf_parent_keys(stage_dir) if resume else set()
    max_file_bytes = int(max_file_mib) * 1024 * 1024 if max_file_mib > 0 else 0

    all_artifacts: list[dict[str, Any]] = []
    pdf_accumulator: list[PdfExtractionResult] = []
    chunked_reports: list[dict[str, Any]] = []
    single_reports: list[dict[str, Any]] = []

    processed_chunked = 0
    resumed_chunked = 0
    failed_chunked = 0
    skipped_chunked = 0

    # Stage 1: Chunked multi-part archives — strictly sequential stream-and-delete!
    for idx, archive in enumerate(chunked_archives, start=1):
        print(
            f"[silver_private:chunked] {idx}/{len(chunked_archives)} "
            f"parts={len(archive.parts)} mib={archive.total_bytes / (1024**2):.1f} "
            f"key={archive.base_key}",
            flush=True,
        )
        if only_stale:
            existing = _find_verified_resume_artifacts(stage_dir, archive.slug)
            exp_shas = {p.r2_key: p.sha256.strip().lower() for p in archive.parts if p.sha256}
            if existing and exp_shas:
                all_fresh = True
                for art in existing:
                    skey = str(art["silver_r2_key"])
                    rel = skey.removeprefix(f"{PRIVATE_SILVER_PREFIX}/")
                    pq_f = stage_dir / "silver_private" / "v1" / rel
                    rec_f = receipt_path_for(pq_f)
                    if not rec_f.is_file():
                        all_fresh = False
                        break
                    try:
                        rec_data = json.loads(rec_f.read_text(encoding="utf-8"))
                    except (json.JSONDecodeError, OSError):
                        all_fresh = False
                        break
                    actual_shas = rec_data.get("raw_input_sha256")
                    if not isinstance(actual_shas, Mapping):
                        all_fresh = False
                        break
                    norm_actual = {
                        str(ak): str(av).strip().lower() for ak, av in actual_shas.items()
                    }
                    if not all(norm_actual.get(pk) == pv for pk, pv in exp_shas.items()):
                        all_fresh = False
                        break
                    exp_pver = _expected_parser_version_for_private_artifact(skey, archive.base_key)
                    if not is_output_fresh(
                        pq_f,
                        expected_raw_shas=norm_actual,
                        parser_version=exp_pver,
                        visibility="private",
                    ):
                        all_fresh = False
                        break
                if all_fresh:
                    resumed_chunked += 1
                    all_artifacts.extend(existing)
                    chunked_reports.append(
                        {
                            "base_key": archive.base_key,
                            "part_count": len(archive.parts),
                            "total_bytes": archive.total_bytes,
                            "status": "resumed_fresh",
                            "artifacts": existing,
                        }
                    )
                    continue
        elif resume:
            existing = _find_verified_resume_artifacts(stage_dir, archive.slug)
            if existing:
                resumed_chunked += 1
                all_artifacts.extend(existing)
                chunked_reports.append(
                    {
                        "base_key": archive.base_key,
                        "part_count": len(archive.parts),
                        "total_bytes": archive.total_bytes,
                        "status": "resumed_existing",
                        "artifacts": existing,
                    }
                )
                continue
            if archive.base_key in resumed_pdf_parents:
                resumed_chunked += 1
                chunked_reports.append(
                    {
                        "base_key": archive.base_key,
                        "part_count": len(archive.parts),
                        "total_bytes": archive.total_bytes,
                        "status": "resumed_existing_pdf",
                        "artifacts": [],
                    }
                )
                continue

        assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

        with tempfile.TemporaryDirectory(dir=stage_dir, prefix="priv_chunk_") as td:
            td_root = Path(td)
            raw_path: Path | None = None
            try:
                if client is None:
                    # Still allow reassembly when all parts exist locally.
                    raw_path, raw_sha256, raw_bytes = reassemble_archive_streaming(
                        archive,
                        client=client,  # type: ignore[arg-type]
                        tmp_root=td_root,
                        eavs_data_dir=eavs_data_dir,
                        corpora_root=corpora_root,
                    )
                else:
                    raw_path, raw_sha256, raw_bytes = reassemble_archive_streaming(
                        archive,
                        client=client,
                        tmp_root=td_root,
                        eavs_data_dir=eavs_data_dir,
                        corpora_root=corpora_root,
                    )
                src_urls = [f"r2://{bucket}/{archive.base_key}"] + [
                    f"r2://{bucket}/{p.r2_key}" for p in archive.parts[:50]
                ]
                raw_shas = {archive.base_key: raw_sha256}
                for p in archive.parts[:50]:
                    if p.sha256 and HEX_SHA256_RE.match(p.sha256):
                        raw_shas[p.r2_key] = p.sha256

                arts, pdfs, skipped_m = _process_private_archive(
                    raw_path,
                    source_r2_key=archive.base_key,
                    source_sha256=raw_sha256,
                    slug=archive.slug,
                    source_group=archive.source_group,
                    source_trust=archive.source_trust,
                    source_urls=src_urls,
                    raw_sha256=raw_shas,
                    is_chunked=True,
                    tmp_root=td_root,
                    stage_dir=stage_dir,
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                    max_pdf_pages=max_pdf_pages,
                    min_free_gib=min_free_gib,
                    duckdb_csv_threshold_bytes=duckdb_csv_threshold_bytes,
                    extra_meta_base={
                        "chunked_base_key": archive.base_key,
                        "part_count": len(archive.parts),
                    },
                    apply_canonical_headers=apply_canonical_headers,
                )
                all_artifacts.extend(arts)
                pdf_accumulator.extend(pdfs)
                if arts or pdfs:
                    processed_chunked += 1
                    status = "processed"
                else:
                    skipped_chunked += 1
                    status = "skipped"
                chunked_reports.append(
                    {
                        "base_key": archive.base_key,
                        "part_count": len(archive.parts),
                        "reassembled_bytes": raw_bytes,
                        "reassembled_sha256": raw_sha256,
                        "status": status,
                        "pdf_docs_extracted": len(pdfs),
                        "skipped_members": len(skipped_m),
                        "artifacts": arts,
                    }
                )
            except Exception as exc:
                failed_chunked += 1
                chunked_reports.append(
                    {
                        "base_key": archive.base_key,
                        "part_count": len(archive.parts),
                        "total_bytes": archive.total_bytes,
                        "status": "error",
                        "error": f"{type(exc).__name__}:{_redact_error(exc)}",
                        "artifacts": [],
                    }
                )
            finally:
                if raw_path is not None:
                    raw_path.unlink(missing_ok=True)

    # Stage 2: Single objects (bounded concurrent workers with polite R2 rate limiting)
    processed_singles = 0
    resumed_singles = 0
    skipped_singles = 0
    failed_singles = 0
    total_singles = len(single_rows)
    eff_workers = max(1, int(workers))

    def _record_single_result(done_idx: int, res: dict[str, Any]) -> None:
        nonlocal processed_singles, resumed_singles, skipped_singles, failed_singles
        st = str(res.get("status") or "")
        arts = res.get("artifacts") or []
        pdfs = res.get("pdf_results") or []
        all_artifacts.extend(arts)
        pdf_accumulator.extend(pdfs)
        if st == "processed":
            processed_singles += 1
        elif st.startswith("resumed"):
            resumed_singles += 1
        elif st == "error":
            failed_singles += 1
        else:
            skipped_singles += 1
        single_reports.append(
            {k: v for k, v in res.items() if k != "pdf_results"}
            | ({"pdf_docs_extracted": len(pdfs)} if pdfs else {})
        )
        if done_idx == 1 or done_idx % 20 == 0 or done_idx == total_singles:
            print(
                f"[silver_private:singles] {done_idx}/{total_singles} "
                f"ok={processed_singles} resumed={resumed_singles} "
                f"skip={skipped_singles} err={failed_singles}",
                flush=True,
            )

    if eff_workers == 1 or total_singles <= 1:
        for idx, row in enumerate(single_rows, start=1):
            rk_row = _clean_str(row.get("r2_key"))
            parent_dir = rk_row.rsplit("/", 1)[0] if "/" in rk_row else ""
            res = _run_one_single_row(
                row,
                client=client,
                stage_dir=stage_dir,
                bucket=bucket,
                upload=upload,
                keep_local=keep_local,
                resume=resume,
                resumed_pdf_parents=resumed_pdf_parents,
                eavs_data_dir=eavs_data_dir,
                corpora_root=corpora_root,
                max_file_bytes=max_file_bytes,
                max_pdf_pages=max_pdf_pages,
                min_free_gib=min_free_gib,
                duckdb_csv_threshold_bytes=duckdb_csv_threshold_bytes,
                extra_candidate_lookup=sibling_lookups.get(parent_dir),
                only_stale=only_stale,
                apply_canonical_headers=apply_canonical_headers,
            )
            _record_single_result(idx, res)
    else:
        with ThreadPoolExecutor(max_workers=eff_workers) as pool:
            futs = [
                pool.submit(
                    _run_one_single_row,
                    row,
                    client=client,
                    stage_dir=stage_dir,
                    bucket=bucket,
                    upload=upload,
                    keep_local=keep_local,
                    resume=resume,
                    resumed_pdf_parents=resumed_pdf_parents,
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                    max_file_bytes=max_file_bytes,
                    max_pdf_pages=max_pdf_pages,
                    min_free_gib=min_free_gib,
                    duckdb_csv_threshold_bytes=duckdb_csv_threshold_bytes,
                    extra_candidate_lookup=sibling_lookups.get(
                        _clean_str(row.get("r2_key")).rsplit("/", 1)[0]
                        if "/" in _clean_str(row.get("r2_key"))
                        else ""
                    ),
                    only_stale=only_stale,
                    apply_canonical_headers=apply_canonical_headers,
                )
                for row in single_rows
            ]
            for done_idx, fut in enumerate(as_completed(futs), start=1):
                _record_single_result(done_idx, fut.result())

    # Flush accumulated private PDF summary + layout tables once all archives/files finish.
    if pdf_accumulator:
        pdf_arts = _flush_private_pdf_accumulator(
            pdf_accumulator,
            stage_dir=stage_dir,
            bucket=bucket,
            client=client,
            upload=upload,
            keep_local=keep_local,
            resume=resume,
        )
        all_artifacts.extend(pdf_arts)

    single_reports.sort(key=lambda r: str(r.get("r2_key") or ""))
    dedup_arts = {a["silver_r2_key"]: a for a in all_artifacts}
    final_artifacts = [dedup_arts[k] for k in sorted(dedup_arts.keys())]

    catalog = {
        "schema_version": "eavs_private_enclave_silver_catalog.v1",
        "enclave_classification": ENCLAVE_CLASSIFICATION,
        "silver_prefix": PRIVATE_SILVER_PREFIX,
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "max_archive_gib": float(max_archive_gib),
        "min_free_gib": float(min_free_gib),
        "resume_enabled": bool(resume),
        "summary": {
            "selected_chunked_archives": len(chunked_archives),
            "selected_single_files": len(single_rows),
            "excluded_entries": len(excluded),
            "processed_chunked_archives": processed_chunked,
            "resumed_chunked_archives": resumed_chunked,
            "skipped_chunked_archives": skipped_chunked,
            "failed_chunked_archives": failed_chunked,
            "processed_single_files": processed_singles,
            "resumed_single_files": resumed_singles,
            "skipped_single_files": skipped_singles,
            "failed_single_files": failed_singles,
            "total_silver_parquets": len(final_artifacts),
            "total_silver_rows": sum(int(a["row_count"]) for a in final_artifacts),
            "total_silver_bytes": sum(int(a["parquet_bytes"]) for a in final_artifacts),
            "artifacts_by_family": dict(Counter(a["family"] for a in final_artifacts)),
            "excluded_by_reason": dict(
                Counter(str(e["reason"]).split(":", 1)[0] for e in excluded)
            ),
            "uploaded_to_r2": bool(upload),
        },
        "artifacts": final_artifacts,
        "chunked_archives": chunked_reports,
        "single_files": single_reports,
        "excluded": excluded,
    }
    assert_no_private_leaks(catalog, label="private_enclave_silver_catalog.v1.json")
    return catalog


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--schema-catalog", type=Path, required=True)
    p.add_argument("--stage-dir", type=Path, required=True)
    p.add_argument("--out-catalog", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--skip-keys-json", type=Path, default=None)
    p.add_argument("--eavs-data-dir", type=Path, default=None)
    p.add_argument("--corpora-root", type=Path, default=None)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument("--max-rps", type=float, default=1.2)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--max-archive-gib", type=float, default=DEFAULT_MAX_ARCHIVE_GIB)
    p.add_argument("--max-file-mib", type=int, default=0, help="0 = no per-file MiB cap.")
    p.add_argument("--min-free-gib", type=float, default=DEFAULT_MIN_FREE_GIB)
    p.add_argument("--max-pdf-pages", type=int, default=80)
    p.add_argument(
        "--only",
        choices=("all", "chunked", "singles"),
        default="all",
        help="Run both chunked archives and single files, or restrict to one subset.",
    )
    p.add_argument("--limit", type=int, default=0, help="0 = process all selected items.")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--upload", action="store_true")
    p.add_argument("--keep-local", action="store_true")
    p.add_argument(
        "--allow-license-restricted-zero-pii",
        action="store_true",
        help=(
            "Exclude zero-PII restricted-license inputs from private enclave "
            "(route only true-PII items to Ring-P)."
        ),
    )
    p.add_argument(
        "--canonical-headers",
        action="store_true",
        help=(
            "Supply verified canonical FL DOS 19-col / NYC EDLevel 22-col headers "
            "after member header unification on headerless archives."
        ),
    )
    add_selective_replay_args(p)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(args.stage_dir, min_free_gib=float(args.min_free_gib))

    allowed_r2_keys = load_r2_keys_file(args.r2_keys_file)
    allowed_clusters = parse_clusters_arg(args.clusters)

    cat_df = pd.read_parquet(args.schema_catalog)
    records = cat_df.to_dict(orient="records")
    extra_quarantine = load_extra_quarantine_keys(args.audit_json)
    skip_keys = load_skip_keys_json(args.skip_keys_json)

    enforce_license_gate = not bool(args.allow_license_restricted_zero_pii)
    chunked_preview, single_preview, _ = select_private_enclave_targets(
        records,
        extra_quarantine=extra_quarantine,
        skip_keys=skip_keys,
        max_archive_gib=float(args.max_archive_gib),
        only=str(args.only),
        limit=int(args.limit),
        enforce_license_gate=enforce_license_gate,
    )
    if allowed_r2_keys is not None:
        closure_chunked, _, _ = select_private_enclave_targets(
            records,
            extra_quarantine=extra_quarantine,
            skip_keys=skip_keys,
            max_archive_gib=float(args.max_archive_gib),
            only="chunked",
            limit=0,
            enforce_license_gate=enforce_license_gate,
        )
        assert_r2_keys_group_closure(
            allowed_r2_keys,
            part_groups={arch.base_key: [p.r2_key for p in arch.parts] for arch in closure_chunked},
        )

    needs_remote_r2 = bool(args.upload)
    if not needs_remote_r2:
        for arch in chunked_preview:
            for part in arch.parts:
                if (
                    resolve_local_asset_path(
                        part.r2_key,
                        eavs_data_dir=args.eavs_data_dir,
                        corpora_root=args.corpora_root,
                    )
                    is None
                ):
                    needs_remote_r2 = True
                    break
            if needs_remote_r2:
                break
    if not needs_remote_r2:
        for row in single_preview:
            if (
                resolve_local_asset_path(
                    _clean_str(row.get("r2_key")),
                    eavs_data_dir=args.eavs_data_dir,
                    corpora_root=args.corpora_root,
                )
                is None
            ):
                needs_remote_r2 = True
                break

    client: R2Client | None = None
    if needs_remote_r2:
        token = load_r2_token(env_file=args.env_file)
        client = R2Client(
            account_id=args.account_id,
            bucket=args.bucket,
            token=token,
            max_rps=float(args.max_rps),
        )

    catalog = run_private_enclave_normalization(
        records,
        client=client,
        stage_dir=args.stage_dir,
        bucket=args.bucket,
        max_archive_gib=float(args.max_archive_gib),
        max_file_mib=int(args.max_file_mib),
        min_free_gib=float(args.min_free_gib),
        workers=int(args.workers),
        upload=bool(args.upload),
        keep_local=bool(args.keep_local or not args.upload),
        resume=bool(args.resume),
        only_stale=bool(args.only_stale),
        only=str(args.only),
        limit=int(args.limit),
        max_pdf_pages=int(args.max_pdf_pages),
        extra_quarantine=extra_quarantine,
        skip_keys=skip_keys,
        eavs_data_dir=args.eavs_data_dir,
        corpora_root=args.corpora_root,
        allowed_r2_keys=allowed_r2_keys,
        allowed_clusters=allowed_clusters,
        enforce_license_gate=enforce_license_gate,
        apply_canonical_headers=bool(args.canonical_headers),
    )

    out_cat = args.out_catalog or (args.stage_dir / "private_enclave_silver_catalog.v1.json")
    out_cat.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(json.dumps(catalog, indent=2, sort_keys=True) + "\n", out_cat)
    print(json.dumps(catalog["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
