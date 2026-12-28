"""Wave 4A streaming archive, PrefLib RCV, GIS (DuckDB spatial), and .bz2 adapters.

Zero forbidden Python dependencies: uses only Python stdlib, pandas, pyarrow,
python-calamine (via shared helpers), Poppler CLI (via ``pdf_tables``), and
DuckDB CLI (``duckdb -no-init -dark-mode`` + ``LOAD spatial;``) via subprocess.
"""

from __future__ import annotations

import bz2
import codecs
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from typing import Any
from urllib.parse import quote as _url_quote
import warnings
import xml.etree.ElementTree as ET
import zipfile
import zlib

import pandas as pd

from r2_silver_intake.common import assert_entity_grain_pii_clean
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_COLUMNS,
    _detect_delimiter,
    _member_basename_lower,
    _safe_parse_csv_prefix_line,
    accumulate_dominion_json_cvr_into,
    accumulate_nist_or_hart_xml_into,
    aggregate_cvr_delimited_lines,
    aggregate_dominion_4row_csv,
    aggregate_dominion_json_cvr,
    aggregate_ess_xlsx_cvr,
    aggregate_macomb_jsonl_cvr,
    aggregate_nist_or_hart_xml,
    assert_cvr_source_allowed,
    decode_text_bytes,
    finalize_dominion_json_counts,
    finalize_nist_or_hart_xml_counts,
    has_dominion_version_header_cue,
    is_cvr_meta_column,
    is_dominion_4row_header_lines,
    is_excel_payload_bytes,
    is_non_cvr_summary_or_log_csv,
    is_votekit_non_cvr_member,
    load_dominion_manifest_bundle_from_zip,
    strip_dominion_image_mask_fields,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_COLUMNS,
    _infer_jurisdiction_level,
    _opt_int,
    _split_trailing_party,
    finalize_enr_frame,
    parse_clarity_detail_xml,
    parse_clarity_summary_csv,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_COLUMNS,
    _iter_geom_coords,
    compute_antimeridian_safe_centroid,
    extract_source_crs_from_meta,
    parse_geojson_features,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    PdfExtractionResult,
    extract_pdf_document,
)
from r2_silver_intake.intake.adapters.tabular import (
    ACS_20191_SEQ0178_23_HEADERS,
    MAX_DECOMPRESSED_XML_BYTES,
    _decode_and_guard_xml_bytes,
    _looks_like_delimited_text_bytes,
    _looks_like_non_tabular_text_header,
    drop_subtotal_rows,
    is_acs_20191_seq0178_member,
    is_headerless_first_row,
    normalize_empty_strings_to_null,
    parse_acs_20191_seq0178_csv,
    prepare_xml_text_for_et,
    read_excel_workbook_calamine,
)
from r2_silver_intake.intake.oracle import detect_pii_zip_members, extract_election_years
from r2_silver_intake.intake.pii_policy import (
    classify_pii_columns,
    has_individual_pii,
    sanitize_dataframe_for_silver,
)
from r2_silver_intake.intake.registry import detect_pii_columns, normalize_col_name
from r2_silver_intake.intake.schema_probe import sanitize_preview_text, sniff_csv_header_and_dialect
from r2_silver_intake.io_utils import detect_bomless_utf16

# Re-export canonical GIS/GeoJSON schema alias matching silver/v1/geojson/.
GEOJSON_CANONICAL_COLUMNS: tuple[str, ...] = GEOJSON_FEATURES_COLUMNS

PREFLIB_EXTS: frozenset[str] = frozenset({".toi", ".toc", ".soi", ".soc"})
GIS_DIRECT_EXTS: frozenset[str] = frozenset({".gpkg", ".shp", ".kml", ".fgb", ".geojson"})
TABULAR_EXTS: frozenset[str] = frozenset(
    {".csv", ".tsv", ".xlsx", ".xls", ".dat", ".tab", ".parquet"}
)
COMPRESSED_TABULAR_SUFFIXES: tuple[str, ...] = (
    ".csv.gz",
    ".tsv.gz",
    ".txt.gz",
    ".csv.bz2",
    ".tsv.bz2",
    ".txt.bz2",
)

FORBIDDEN_TABULAR_CVR_COLS: frozenset[str] = frozenset(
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
BALLOT_ID_COOCCUR_COLS: frozenset[str] = frozenset(
    {"ballot_style", "ballot_style_id", "precinct_id", "tabulator", "batch", "choice_1_1"}
)
SHIFTED_CVR_TOKENS: tuple[str, ...] = (
    "cvrnumber",
    "tabulatornum",
    "imprintedid",
    "cast vote record",
)

_CTRL_OR_REPL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]")
_WRITEIN_RE = re.compile(r"\bwrite[\s\-]?in\b", re.IGNORECASE)
_PREFLIB_UNDERVOTE_TOKENS = frozenset(
    {"undervote", "undervotes", "under vote", "blank", "blank vote", "skipped", "none"}
)
_PREFLIB_OVERVOTE_TOKENS = frozenset({"overvote", "overvotes", "over vote", "multiple"})
_PREFLIB_ALT_RE = re.compile(r"^#\s*ALTERNATIVE\s+NAME\s+(\S+)\s*:\s*(.*)$", re.IGNORECASE)
_PREFLIB_TITLE_RE = re.compile(r"^#\s*TITLE\s*:\s*(.*)$", re.IGNORECASE)
_PREFLIB_DATE_RE = re.compile(
    r"^#\s*(?:PUBLICATION|MODIFICATION)\s+DATE\s*:\s*(.*)$", re.IGNORECASE
)
_CENSUS_CD_GEO_RE = re.compile(r"geo2020\.(?:cd\d+|pl)$", re.IGNORECASE)
_CENSUS_CD_SEGMENT_RE = re.compile(r"(\d{5})2020\.(?:cd\d+|pl)$", re.IGNORECASE)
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
_CVR_PATH_MARKERS: tuple[str, ...] = (
    "votedatabase",
    "/cvr",
    "_cvr",
    "cvr_",
    "cvr.",
    "cast_vote_record",
    "castvoterecord",
    "rcv",
)
_GIS_AUDIT_STRIP_COLS: frozenset[str] = frozenset(
    {
        "editor",
        "creator",
        "last_edited_user",
        "last_edit_user",
        "edit_user",
        "created_user",
        "create_user",
        "modified_by",
        "updated_by",
        "last_edited_by",
        "edited_by",
        "created_by",
    }
)
_GIS_FEATURE_ID_CANDS: tuple[str, ...] = (
    "id",
    "feature_id",
    "fid",
    "ogc_fid",
    "objectid",
    "geoid",
    "geoid20",
    "geoid10",
)
_DUCKDB_GEOM_TYPE_MAP: dict[str, str] = {
    "POINT": "Point",
    "LINESTRING": "LineString",
    "POLYGON": "Polygon",
    "MULTIPOINT": "MultiPoint",
    "MULTILINESTRING": "MultiLineString",
    "MULTIPOLYGON": "MultiPolygon",
    "GEOMETRYCOLLECTION": "GeometryCollection",
}
_CENSUS_GEO2020_HEAD_COLS: tuple[str, ...] = (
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
)
# Official 2020 Census P.L. 94-171 / CD118 / CD119 geo2020 97-column layout.
_CENSUS_2020_GEO_COLS: tuple[str, ...] = (
    "FILEID",
    "STUSAB",
    "SUMLEV",
    "GEOVAR",
    "GEOCOMP",
    "CHARITER",
    "CIFSN",
    "LOGRECNO",
    "GEOID",
    "GEOCODE",
    "REGION",
    "DIVISION",
    "STATE",
    "STATENS",
    "COUNTY",
    "COUNTYCC",
    "COUNTYNS",
    "COUSUB",
    "COUSUBCC",
    "COUSUBNS",
    "SUBMCD",
    "SUBMCDCC",
    "SUBMCDNS",
    "ESTATE",
    "ESTATECC",
    "ESTATENS",
    "CONCIT",
    "CONCITCC",
    "CONCITNS",
    "PLACE",
    "PLACECC",
    "PLACENS",
    "TRACT",
    "BLKGRP",
    "BLOCK",
    "AIANHH",
    "AIHHTLI",
    "AIANHHFP",
    "AIANHHCC",
    "AIANHHNS",
    "AITS",
    "AITSFP",
    "AITSCC",
    "AITSNS",
    "TTRACT",
    "TBLKGRP",
    "ANRC",
    "ANRCCC",
    "ANRCNS",
    "CBSA",
    "MEMI",
    "CSA",
    "METDIV",
    "NECTA",
    "NMEMI",
    "CNECTA",
    "NECTADIV",
    "CBSAPCI",
    "NECTAPCI",
    "UA",
    "UATYPE",
    "UR",
    "CD116",
    "CD118",
    "CD119",
    "CD120",
    "CD121",
    "SLDU18",
    "SLDU22",
    "SLDU24",
    "SLDU26",
    "SLDU28",
    "SLDL18",
    "SLDL22",
    "SLDL24",
    "SLDL26",
    "SLDL28",
    "VTD",
    "VTDI",
    "ZCTA",
    "SDELM",
    "SDSEC",
    "SDUNI",
    "PUMA",
    "AREALAND",
    "AREAWATR",
    "BASENAME",
    "NAME",
    "FUNCSTAT",
    "GCUNI",
    "POP100",
    "HU100",
    "INTPTLAT",
    "INTPTLON",
    "LSADC",
    "PARTFLAG",
    "UGA",
)
_CENSUS_2020_GEO_NUMERIC_TYPES: dict[int, str] = {
    _CENSUS_2020_GEO_COLS.index("AREALAND"): "BIGINT",
    _CENSUS_2020_GEO_COLS.index("AREAWATR"): "BIGINT",
    _CENSUS_2020_GEO_COLS.index("POP100"): "BIGINT",
    _CENSUS_2020_GEO_COLS.index("HU100"): "BIGINT",
    _CENSUS_2020_GEO_COLS.index("INTPTLAT"): "DOUBLE",
    _CENSUS_2020_GEO_COLS.index("INTPTLON"): "DOUBLE",
}
_CENSUS_2020_SEG_KEY_COLS: tuple[str, ...] = (
    "FILEID",
    "STUSAB",
    "CHARITER",
    "CIFSN",
    "LOGRECNO",
)
_KNOWN_NON_TABULAR_EXTS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".tif",
        ".tiff",
        ".webp",
        ".bmp",
        ".ico",
        ".svg",
        ".pdf",
        ".mp3",
        ".mp4",
        ".wav",
        ".mov",
        ".avi",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".pyc",
        ".pyo",
        ".o",
        ".a",
        ".doc",
        ".docx",
        ".ppt",
        ".pptx",
        ".md",
        ".markdown",
        ".rst",
        ".tex",
        ".bib",
        ".ipynb",
        ".html",
        ".htm",
        ".mhtml",
        ".mht",
        ".eml",
        ".yml",
        ".yaml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".lock",
        ".pub",
        ".pem",
        ".crt",
        ".key",
        ".gpg",
        ".sig",
        ".css",
        ".scss",
        ".less",
        ".js",
        ".tsx",
        ".jsx",
        ".py",
        ".r",
        ".sh",
        ".bat",
        ".ps1",
        ".sql",
        ".shp",
        ".shx",
        ".dbf",
        ".prj",
        ".cpg",
        ".sbn",
        ".sbx",
        ".gpkg",
        ".kml",
        ".kmz",
        ".fgb",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".rds",
        ".dta",
        ".sav",
        ".zip",
        ".tar",
        ".tgz",
        ".7z",
        ".rar",
    }
)
_CENSUS_CONGRESS_RE = re.compile(r"\.(cd(\d{2,3})|pl)(?:\.zip)?$", re.IGNORECASE)
_SSN_VALUE_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


_CVR_CONFIG_BASENAMES: frozenset[str] = frozenset(
    {
        "configuration.csv",
        "configuration.json",
        "configuration.tsv",
        "configuration.xlsx",
        "configuration.xls",
    }
)
_CVR_MANIFEST_OR_CONFIG_EXTS: tuple[str, ...] = (
    ".json",
    ".csv",
    ".tsv",
    ".txt",
    ".xlsx",
    ".xls",
)


def _is_cvr_manifest_or_config_member(member_name: str) -> bool:
    """Return True for vendor manifest or configuration sidecar archive members."""
    base = _member_basename_lower(member_name)
    base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
    return ("manifest" in base or base_no_comp in _CVR_CONFIG_BASENAMES) and base_no_comp.endswith(
        _CVR_MANIFEST_OR_CONFIG_EXTS
    )


_NON_CVR_SUMMARY_NAME_MARKERS: tuple[str, ...] = (
    "canvass results",
    "cumulative results",
    "precinct results",
    "detailed vote totals",
    "summary report",
    "statement of votes",
)
_NON_CVR_SUMMARY_MEMBER_EXTS: tuple[str, ...] = (
    ".csv",
    ".tsv",
    ".xlsx",
    ".xls",
)


def _is_non_cvr_summary_member(member_name: str) -> bool:
    """Return True for election-summary tabular/spreadsheet members lacking CVR markers."""
    raw_base = (member_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    raw_no_comp = re.sub(r"\.(?:gz|bz2)$", "", raw_base, flags=re.IGNORECASE)
    base_no_comp = raw_no_comp.lower()
    if not base_no_comp.endswith(_NON_CVR_SUMMARY_MEMBER_EXTS):
        return False
    stem = raw_no_comp.rsplit(".", 1)[0]
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", stem)
    camel_split = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", camel_split)
    norm_name = re.sub(r"[_\-.\s]+", " ", camel_split.lower()).strip()
    if "cvr" in norm_name or "cast vote" in norm_name or "castvote" in base_no_comp:
        return False
    return any(m in norm_name for m in _NON_CVR_SUMMARY_NAME_MARKERS)


_CVR_SKIP_NON_DATA_EXTS: tuple[str, ...] = (
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".md",
    ".html",
    ".htm",
    ".py",
    ".r",
    ".sh",
    ".doc",
    ".docx",
)
_CVR_DATA_MEMBER_EXTS: tuple[str, ...] = (
    ".csv",
    ".tsv",
    ".txt",
    ".lst",
    ".xlsx",
    ".xls",
    ".json",
    ".jsonl",
    ".ndjson",
    ".xml",
    ".cvr",
    *PREFLIB_EXTS,
)


def classify_empty_cvr_zip_reason(zip_path: Path, *, _depth: int = 0) -> str:
    """Distinguish summary-only mislabeled CVR ZIPs from truly empty CVR archives."""
    summary_hits = 0
    non_summary_data_hits = 0
    try:
        with open_zip_or_zip_gz(zip_path) as eff_zip_path, zipfile.ZipFile(eff_zip_path, "r") as zf:
            with tempfile.TemporaryDirectory(prefix="cvr_empty_cls_") as td:
                td_root = Path(td)
                for name in zf.namelist():
                    if is_macos_junk_member(name):
                        continue
                    base = _member_basename_lower(name)
                    base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
                    if _is_cvr_manifest_or_config_member(name):
                        continue
                    if _is_non_cvr_summary_member(name):
                        summary_hits += 1
                        continue
                    if base_no_comp.endswith(_CVR_SKIP_NON_DATA_EXTS):
                        continue
                    if is_votekit_non_cvr_member(name):
                        continue
                    if base_no_comp.endswith(".txt") and any(m in base for m in _PROSE_TXT_MARKERS):
                        continue
                    if _is_el155_non_ballot_log_name(name):
                        continue
                    if base_no_comp.endswith(".zip") and _depth < 2:
                        nested_tmp: Path | None = None
                        try:
                            _validate_archive_member_path(td_root, name)
                            with zf.open(name, "r") as zfh:
                                nested_tmp = _write_stream_to_safe_path(zfh, td_root, name)
                            nested_reason = classify_empty_cvr_zip_reason(
                                nested_tmp, _depth=_depth + 1
                            )
                            if nested_reason == "non_cvr_summary_zip":
                                summary_hits += 1
                            else:
                                non_summary_data_hits += 1
                        except Exception:
                            non_summary_data_hits += 1
                        finally:
                            if nested_tmp is not None:
                                nested_tmp.unlink(missing_ok=True)
                        continue
                    if not base_no_comp.endswith(_CVR_DATA_MEMBER_EXTS):
                        continue
                    if base_no_comp.endswith((".csv", ".tsv", ".txt")):
                        try:
                            raw_head = read_zip_member_head_bytes(zf, name)
                            txt = decode_text_bytes(raw_head)
                            if is_non_cvr_summary_or_log_csv(txt.splitlines(keepends=True)):
                                summary_hits += 1
                            else:
                                non_summary_data_hits += 1
                        except Exception:
                            non_summary_data_hits += 1
                        continue
                    non_summary_data_hits += 1
    except Exception:
        return "empty_cvr_zip"
    if summary_hits > 0 and non_summary_data_hits == 0:
        return "non_cvr_summary_zip"
    return "empty_cvr_zip"


def is_macos_junk_member(member_name: str) -> bool:
    """Return True for archive directories, ``__MACOSX/`` forks, and AppleDouble ``._*`` files."""
    if not member_name or member_name.endswith("/"):
        return True
    norm = member_name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    if any(p == "__MACOSX" for p in parts):
        return True
    base = parts[-1]
    if base.startswith("._") or base in (".DS_Store", "Thumbs.db", "desktop.ini"):
        return True
    return False


def _clean_text_token(text: str) -> str:
    """Strip control/replacement characters and collapse outer whitespace."""
    return _CTRL_OR_REPL_RE.sub("", text or "").strip()


def _safe_rel_path(member_name: str) -> Path:
    """Sanitize an archive member path to prevent zip-slip/tar-slip traversal."""
    norm = member_name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p not in ("", ".", "..")]
    if not parts:
        return Path("member.bin")
    safe_parts = [re.sub(r"[^A-Za-z0-9._\- ]+", "_", p) or "_" for p in parts]
    return Path(*safe_parts)


def _validate_archive_member_path(dest_dir: Path, member_name: str) -> None:
    """Reject traversal segments before reading or streaming an archive member."""
    norm = member_name.replace("\\", "/")
    if norm.startswith("/") or ".." in norm.split("/"):
        raise ValueError(f"Unsafe archive member path blocked: {member_name!r}")
    rel = _safe_rel_path(member_name)
    out = (dest_dir / rel).resolve()
    root = dest_dir.resolve()
    if root not in out.parents and out != root:
        raise ValueError(f"Unsafe archive member path blocked: {member_name!r}")


MAX_GIS_UNCOMPRESSED_BYTES: int = 512 * 1024 * 1024  # 512 MiB
MAX_TAR_BUNDLE_TOTAL_BYTES: int = 1024 * 1024 * 1024  # 1 GiB cumulative tar cap


def _read_stream_bounded(
    src_fh: Any,
    *,
    max_bytes: int,
    context: str = "",
) -> bytes:
    """Read a binary stream in bounded 1 MiB chunks, failing closed above ``max_bytes``."""
    if max_bytes <= 0:
        raise ValueError(f"decompression_limit_exceeded({context}): budget exhausted")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = src_fh.read(min(1 << 20, max_bytes - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"decompression_limit_exceeded({context}): > {max_bytes}")
        chunks.append(chunk)
    return b"".join(chunks)


def _copy_stream_bounded(
    src_fh: Any,
    dst_fh: Any,
    *,
    max_bytes: int,
    context: str = "",
    error_prefix: str = "decompression_limit_exceeded",
) -> int:
    """Copy binary stream to ``dst_fh`` bounded by ``max_bytes``; return bytes written."""
    if max_bytes <= 0:
        raise ValueError(f"{error_prefix}({context}): budget exhausted")
    written = 0
    while True:
        chunk = src_fh.read(min(1 << 20, max_bytes - written + 1))
        if not chunk:
            break
        written += len(chunk)
        if written > max_bytes:
            raise ValueError(f"{error_prefix}({context}): > {max_bytes}")
        dst_fh.write(chunk)
    return written


def _decompress_member_bytes(
    raw: bytes,
    *,
    max_bytes: int = 256 * 1024 * 1024,
    context: str = "",
) -> bytes:
    """Stream-decompress gzip or bzip2 member bytes bounded by ``max_bytes``."""
    if raw[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as gzf:
            return _read_stream_bounded(gzf, max_bytes=max_bytes, context=context or "gzip_member")
    if raw[:3] == b"BZh":
        with bz2.BZ2File(io.BytesIO(raw), mode="rb") as bzf:
            return _read_stream_bounded(bzf, max_bytes=max_bytes, context=context or "bz2_member")
    if len(raw) > max_bytes:
        raise ValueError(f"decompression_limit_exceeded({context}): {len(raw)} > {max_bytes}")
    return raw


def _write_stream_to_safe_path(
    src_fh: Any,
    dest_dir: Path,
    member_name: str,
    *,
    max_bytes: int = 1024 * 1024 * 1024,
) -> Path:
    """Validate path safety and stream an archive member boundedly inside ``dest_dir``."""
    _validate_archive_member_path(dest_dir, member_name)
    rel = _safe_rel_path(member_name)
    out = (dest_dir / rel).resolve()
    root = dest_dir.resolve()
    if root not in out.parents and out != root:
        raise ValueError(f"Unsafe archive member path blocked: {member_name!r}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as dst:
        _copy_stream_bounded(src_fh, dst, max_bytes=max_bytes, context=member_name)
    return out


def has_shifted_cvr_header(df: pd.DataFrame) -> bool:
    """Detect shifted Dominion/ES&S CVR headers hiding inside data rows 0..4."""
    head = df.head(5)
    for _, row in head.iterrows():
        cells = " ".join(str(v).strip().lower() for v in list(row.values)[:14])
        hits = sum(1 for tok in SHIFTED_CVR_TOKENS if tok in cells)
        if hits >= 2 or ("cvrnumber" in cells and "batchid" in cells):
            return True
    return False


def is_ballot_level_cvr_dataframe(df: pd.DataFrame) -> bool:
    """Return True when a DataFrame looks like unaggregated ballot-level CVR rows."""
    if df.empty and len(df.columns) == 0:
        return False
    norm_cols = {normalize_col_name(str(c)) for c in df.columns}
    if norm_cols & FORBIDDEN_TABULAR_CVR_COLS:
        return True
    if "ballot_id" in norm_cols and (norm_cols & BALLOT_ID_COOCCUR_COLS):
        return True
    if has_shifted_cvr_header(df):
        return True
    return False


def _looks_dominion_4row_lines(lines: Sequence[str], *, delimiter: str = ",") -> bool:
    """Check whether leading CSV lines match Dominion's 4-row multi-header CVR layout."""
    non_empty = [ln[:16_384] for ln in lines[:12] if ln.strip()][:8]
    if len(non_empty) < 4:
        return False
    if is_dominion_4row_header_lines(
        non_empty, delimiter=delimiter or _detect_delimiter(non_empty)
    ):
        return True
    det_delim, _, hdr_span, _, vendor = sniff_csv_header_and_dialect("\n".join(non_empty))
    eff_delim = delimiter or det_delim or ","
    if hdr_span >= 3 or vendor == "dominion_csv_4row":
        return True
    if is_dominion_4row_header_lines(non_empty, delimiter=eff_delim):
        return True
    if has_dominion_version_header_cue(non_empty, delimiter=eff_delim):
        return True
    parsed = [_safe_parse_csv_prefix_line(ln, eff_delim) for ln in non_empty[:6]]
    if len(parsed) >= 4:
        r1_low = " ".join(c.lower() for c in parsed[1][:12])
        if "vote for=" in r1_low:
            return True
        for i in range(2, min(6, len(parsed))):
            low = " ".join(c.lower() for c in parsed[i][:12])
            if any(tok in low for tok in SHIFTED_CVR_TOKENS):
                if sum(1 for c in parsed[0] if c.strip()) <= 5:
                    return True
    return False


def _text_sample_pii_columns(text: str) -> list[str]:
    """Return any voter-aggregate PII columns detected in the sniffed header of ``text``."""
    if not text.strip():
        return []
    _, _, _, cols, _ = sniff_csv_header_and_dialect(text)
    if not cols:
        return []
    return detect_pii_columns(cols, entity_grain="voter_aggregate")


def _text_sample_looks_cvr(text: str) -> bool:
    """Inspect a decoded CSV/TSV text head for Dominion or ES&S ballot-level CVR signatures."""
    if not text.strip():
        return False
    if _text_sample_pii_columns(text):
        return False
    delim, hdr_idx, hdr_span, cols, vendor = sniff_csv_header_and_dialect(text)
    if hdr_span >= 3 or vendor in ("dominion_csv_4row", "ess_cvr_csv", "dominion_csv_flat"):
        return True
    norm_cols = {normalize_col_name(c) for c in cols}
    if norm_cols & FORBIDDEN_TABULAR_CVR_COLS:
        return True
    if "ballot_id" in norm_cols and (norm_cols & BALLOT_ID_COOCCUR_COLS):
        return True
    lines = [ln for ln in text.splitlines()[:12] if ln.strip()]
    if _looks_dominion_4row_lines(lines):
        return True
    # Also inspect raw data lines 0..5 after header for shifted CVR headers.
    for ln in lines[hdr_idx : hdr_idx + 6]:
        try:
            cells = " ".join(
                c.strip().lower() for c in next(csv.reader([ln], delimiter=delim))[:14]
            )
        except csv.Error:
            cells = ln.lower()
        hits = sum(1 for tok in SHIFTED_CVR_TOKENS if tok in cells)
        if hits >= 2 or ("cvrnumber" in cells and "batchid" in cells):
            return True
    return False


def _dataframe_has_ssn_values(df: pd.DataFrame, *, sample_rows: int = 200) -> bool:
    """Spot-check sampled rows for literal ``NNN-NN-NNNN`` SSN strings."""
    if df.empty:
        return False
    sub = df.head(sample_rows)
    for col in sub.columns:
        ser = sub[col].dropna().astype(str)
        if ser.str.contains(_SSN_VALUE_RE, regex=True).any():
            return True
    return False


def _split_preflib_ranks(ranking_str: str) -> list[str]:
    """Split a PrefLib ranking list by commas outside ``{...}`` tie braces."""
    s = ranking_str.strip()
    if not s:
        return []
    out: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in s:
        if ch == "{":
            depth += 1
            buf.append(ch)
        elif ch == "}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf).strip())
    return out


def _format_jurisdiction(county_or_jurisdiction: str, state_abbr: str) -> str:
    jur = _clean_text_token(county_or_jurisdiction)
    st = _clean_text_token(state_abbr).upper()
    if jur and st and not jur.upper().endswith(f", {st}") and jur.upper() != st:
        return f"{jur}, {st}"
    return jur or st


def _parse_positive_int_count(raw_count: str) -> int:
    s = raw_count.strip()
    if not s:
        return 0
    try:
        val = int(s)
        return val if val > 0 else 0
    except ValueError:
        try:
            fval = float(s)
        except ValueError:
            return 0
        if fval > 0 and abs(fval - round(fval)) < 1e-6:
            return int(round(fval))
        return 0


def parse_preflib_toi_bytes(
    raw: bytes,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    county_or_jurisdiction: str = "",
    cycle: int = 0,
    source_trust: str = "unverified_third_party_mirror",
    max_rank: int | None = None,
    default_contest_name: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Parse PrefLib ``.toi``/``.toc``/``.soi``/``.soc`` RCV files into ``CVR_CANONICAL_COLUMNS``.

    Supports both PrefLib 2022+ (``# TITLE:``, ``# ALTERNATIVE NAME k:``, ``count: r1,r2,...``)
    and legacy numeric-header PrefLib files. Preserves every ranking position via
    ``ballot_type="rcv_rank_{pos}"`` so rank-1 vote totals conserve exact voter counts while
    retaining higher-choice rankings. Empty rankings (``11:``) emit ``UNDERVOTE`` at
    ``rcv_rank_1``; tied ranks ``{a,b}`` emit ``OVERVOTE`` at that rank position.
    """
    if raw[:3] == b"BZh":
        raw = bz2.decompress(raw)
    text = decode_text_bytes(raw)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    alt_names: dict[str, str] = {}
    title = ""
    pub_date = ""
    order_lines: list[tuple[int, str]] = []

    is_modern = any(ln.startswith("#") for ln in lines[:20]) or any(
        ":" in ln for ln in lines[:40] if not ln.startswith("#")
    )

    if is_modern:
        for ln in lines:
            if ln.startswith("#"):
                m_title = _PREFLIB_TITLE_RE.match(ln)
                if m_title and not title:
                    title = _clean_text_token(m_title.group(1))
                    continue
                m_alt = _PREFLIB_ALT_RE.match(ln)
                if m_alt:
                    alt_id = _clean_text_token(m_alt.group(1))
                    alt_label = _clean_text_token(m_alt.group(2))
                    if alt_id:
                        alt_names[alt_id] = alt_label or f"Candidate {alt_id}"
                    continue
                m_dt = _PREFLIB_DATE_RE.match(ln)
                if m_dt and not pub_date:
                    pub_date = _clean_text_token(m_dt.group(1))
                continue
            if ":" not in ln:
                continue
            cnt_part, rank_part = ln.split(":", 1)
            cnt = _parse_positive_int_count(cnt_part)
            if cnt > 0:
                order_lines.append((cnt, rank_part.strip()))
    else:
        # Legacy pre-2022 PrefLib format:
        # Line 0: <num_alternatives>
        # Lines 1..N: <alt_id>,<alt_name>
        # Line N+1: <num_voters>,<sum_votes>,<num_unique_orders>
        # Remaining: <count>,<rank1>,<rank2>,...
        try:
            n_alts = int(lines[0])
        except ValueError:
            return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
        idx = 1
        for _ in range(min(n_alts, max(0, len(lines) - 1))):
            if "," in lines[idx]:
                aid, aname = lines[idx].split(",", 1)
                alt_names[_clean_text_token(aid)] = _clean_text_token(aname)
            idx += 1
        if idx < len(lines) and len(lines[idx].split(",")) == 3:
            idx += 1
        for ln in lines[idx:]:
            if "," in ln:
                cnt_part, rank_part = ln.split(",", 1)
            else:
                cnt_part, rank_part = ln, ""
            cnt = _parse_positive_int_count(cnt_part)
            if cnt > 0:
                order_lines.append((cnt, rank_part.strip()))

    if not order_lines:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    contest = title or _clean_text_token(default_contest_name)
    if not contest:
        stem = Path(source_r2_key).name
        for ext in PREFLIB_EXTS:
            if stem.lower().endswith(ext):
                stem = stem[: -len(ext)]
                break
        contest = _clean_text_token(stem) or "RCV Contest"
    if is_cvr_meta_column(contest):
        contest = f"RCV Contest: {contest}"

    if cycle > 0:
        eff_label = str(int(cycle))
    else:
        years = extract_election_years(f"{title} {pub_date} {default_contest_name} {source_r2_key}")
        eff_label = years[0] if years else ""

    jurisdiction = _format_jurisdiction(county_or_jurisdiction, state_abbr)
    eff_reconciled = (
        False if source_trust == "unverified_third_party_mirror" else bool(reconciled_vs_official)
    )

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for cnt, rank_str in order_lines:
        tokens = _split_preflib_ranks(rank_str)
        if not tokens or all(not t for t in tokens):
            counts[("", "rcv_rank_1", contest, "UNDERVOTE", "", False, True, False)] += cnt
            continue

        if max_rank is not None and max_rank > 0:
            tokens = tokens[: int(max_rank)]

        for pos, raw_tok in enumerate(tokens, start=1):
            btype = f"rcv_rank_{pos}"
            tok = raw_tok.strip()
            if not tok:
                if pos == 1:
                    counts[("", btype, contest, "UNDERVOTE", "", False, True, False)] += cnt
                continue

            # Curly-brace tie handling: {1,2} -> OVERVOTE at this rank; {1} -> unwrap alt 1.
            if tok.startswith("{") and tok.endswith("}"):
                inner = [p.strip() for p in tok[1:-1].split(",") if p.strip()]
                if len(inner) == 0:
                    if pos == 1:
                        counts[("", btype, contest, "UNDERVOTE", "", False, True, False)] += cnt
                    continue
                if len(inner) > 1:
                    counts[("", btype, contest, "OVERVOTE", "", True, False, False)] += cnt
                    continue
                tok = inner[0]

            sel_raw = _clean_text_token(alt_names.get(tok, f"Candidate {tok}"))
            low = sel_raw.lower()
            is_under = low in _PREFLIB_UNDERVOTE_TOKENS
            is_over = low in _PREFLIB_OVERVOTE_TOKENS
            is_wi = bool(_WRITEIN_RE.search(sel_raw))
            sel = "UNDERVOTE" if is_under else ("OVERVOTE" if is_over else sel_raw)
            counts[("", btype, contest, sel, "", is_over, is_under, is_wi)] += cnt

    if not counts:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    rows = [
        {
            "vendor_format": "preflib_rcv",
            "source_r2_key": source_r2_key,
            "source_sha256": source_sha256,
            "source_trust": source_trust,
            "reconciled_vs_official": eff_reconciled,
            "jurisdiction_name": jurisdiction,
            "election_label": eff_label,
            "precinct_name": k[0],
            "ballot_type": k[1],
            "contest_name": k[2],
            "selection_name": k[3],
            "party": k[4],
            "is_overvote": k[5],
            "is_undervote": k[6],
            "is_writein": k[7],
            "votes": int(v),
        }
        for k, v in counts.items()
        if int(v) > 0
    ]
    return pd.DataFrame(rows, columns=list(CVR_CANONICAL_COLUMNS))


def _iter_decoded_text_lines_from_path(path: Path) -> tuple[list[str], Iterable[str]]:
    """Verify non-binary text encoding on the first 64 KiB; return ``(head_lines, lines)``."""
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
        max_lines = 10
        line_limit = 16_384
        max_drain_per_line = 2_097_152
        try:
            probe = bfh.read(4096)
        except (EOFError, OSError, zlib.error):
            probe = b""
        if not probe:
            sample = b""
        else:
            utf16_enc = _detect_utf16_encoding(probe)
            if utf16_enc is not None:
                sample = _read_bounded_utf16_lines_fh(
                    bfh,
                    encoding=utf16_enc,
                    prefix=probe,
                    max_lines=max_lines,
                    line_limit=line_limit,
                    max_drain_per_line=max_drain_per_line,
                )
            else:
                sample = _read_bounded_lines_fh(
                    bfh,
                    prefix=probe,
                    max_lines=max_lines,
                    line_limit=line_limit,
                    max_drain_per_line=max_drain_per_line,
                )

    # Validate non-binary & decode sample via shared strict guard.
    sample_text = decode_text_bytes(sample)
    head_lines = sample_text.splitlines()

    if sample[:2] in (b"\xff\xfe", b"\xfe\xff"):
        enc = "utf-16"
    elif (bomless_enc := detect_bomless_utf16(sample)) is not None:
        enc = bomless_enc
    elif sample[:3] == b"\xef\xbb\xbf":
        enc = "utf-8-sig"
    else:
        try:
            sample.decode("utf-8")
            enc = "utf-8"
        except UnicodeDecodeError:
            enc = "cp1252"

    def _line_gen() -> Iterable[str]:
        with _open_bin() as bfh:
            wrapper = io.TextIOWrapper(bfh, encoding=enc, errors="replace", newline="")
            try:
                first = True
                for line in wrapper:
                    if first:
                        line = line.lstrip("\ufeff")
                        first = False
                    if "\x00" in line:
                        line = line.replace("\x00", "")
                    yield line
            finally:
                wrapper.detach()

    return head_lines, _line_gen()


def _sanitize_cvr_frame(df: pd.DataFrame, *, source_trust: str) -> pd.DataFrame:
    """Enforce P0 CVR invariants: exact columns, positive votes, no meta-contests or ctrl chars."""
    if df.empty:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    out = df.loc[:, list(CVR_CANONICAL_COLUMNS)].copy()
    for col in (
        "vendor_format",
        "source_r2_key",
        "source_sha256",
        "source_trust",
        "jurisdiction_name",
        "election_label",
        "precinct_name",
        "ballot_type",
        "contest_name",
        "selection_name",
        "party",
    ):
        out[col] = out[col].fillna("").astype(str).map(_clean_text_token)
    out = out.loc[out["votes"] > 0]
    out = out.loc[~out["contest_name"].map(is_cvr_meta_column)]
    if source_trust == "unverified_third_party_mirror":
        out["reconciled_vs_official"] = False
    if out.empty:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    return (
        out.groupby(
            [c for c in CVR_CANONICAL_COLUMNS if c != "votes"],
            dropna=False,
            as_index=False,
        )["votes"]
        .sum()
        .loc[:, list(CVR_CANONICAL_COLUMNS)]
    )


def _merge_dominion_manifest_dict(
    raw_bytes: bytes,
    target: dict[str, str],
) -> None:
    try:
        doc = json.loads(raw_bytes.decode("utf-8-sig", errors="replace"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return
    items = doc.get("List") if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
    for it in items or ():
        if isinstance(it, dict) and it.get("Id") is not None:
            target[str(it["Id"])] = _clean_text_token(
                str(it.get("Description") or it.get("Name") or it["Id"])
            )


def parse_cvr_path(
    cvr_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    county_or_jurisdiction: str = "",
    cycle: int = 0,
    source_trust: str = "unverified_third_party_mirror",
    reconciled_vs_official: bool = False,
    contest_lookup: dict[str, str] | None = None,
    candidate_lookup: dict[str, str] | None = None,
    precinct_lookup: dict[str, str] | None = None,
    counting_group_lookup: dict[str, str] | None = None,
    default_contest_name: str = "",
    extra_quarantine_keys: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Dispatch a single local CVR/RCV file to the appropriate canonical CVR aggregator."""
    assert_cvr_source_allowed(
        source_r2_key,
        extra_quarantine_keys=extra_quarantine_keys,
    )
    p = Path(cvr_path)
    low_name = p.name.lower()
    eff_jur = _format_jurisdiction(county_or_jurisdiction, state_abbr)
    eff_label = str(int(cycle)) if cycle > 0 else ""
    eff_reconciled = (
        False if source_trust == "unverified_third_party_mirror" else bool(reconciled_vs_official)
    )

    # 1. PrefLib RCV ranking files
    base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", low_name)
    if any(base_no_comp.endswith(ext) for ext in PREFLIB_EXTS):
        raw = p.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        elif raw[:3] == b"BZh":
            raw = bz2.decompress(raw)
        df = parse_preflib_toi_bytes(
            raw,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            state_abbr=state_abbr,
            county_or_jurisdiction=county_or_jurisdiction,
            cycle=cycle,
            source_trust=source_trust,
            default_contest_name=default_contest_name or p.stem,
            reconciled_vs_official=eff_reconciled,
        )
        return _sanitize_cvr_frame(df, source_trust=source_trust)

    with p.open("rb") as fh:
        magic = fh.read(8)

    # 2. Excel workbooks (.xlsx / .xls / .xlsm) — require magic bytes before calamine
    if (
        low_name.endswith((".xlsx", ".xls", ".xlsm"))
        and is_excel_payload_bytes(magic, r2_key=source_r2_key)
    ) or magic[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        df = aggregate_ess_xlsx_cvr(
            p,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=eff_jur,
            election_label=eff_label,
            reconciled_vs_official=eff_reconciled,
        )
        return _sanitize_cvr_frame(df, source_trust=source_trust)

    # 3. Nested ZIP or gzipped ZIP (.zip / .zip.gz)
    if low_name.endswith((".zip", ".zip.gz")) or (
        magic[:4] in (b"PK\x03\x04", b"PK00") and not low_name.endswith(".xlsx")
    ):
        return parse_cvr_zip(
            p,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            state_abbr=state_abbr,
            county_or_jurisdiction=county_or_jurisdiction,
            cycle=cycle,
            source_trust=source_trust,
            reconciled_vs_official=eff_reconciled,
            extra_quarantine_keys=extra_quarantine_keys,
        )

    # 3b. ES&S iVotronic EL155 / TX .LST fixed-width ballot stream
    if base_no_comp.endswith(".lst") or _is_el155_non_ballot_log_name(low_name):
        if _is_el155_non_ballot_log_name(low_name):
            return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
        raw_lst = _decompress_member_bytes(p.read_bytes())
        txt_lst = decode_text_bytes(raw_lst)
        if not is_ivotronic_el155_text(txt_lst):
            return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
        df = parse_ivotronic_el155_stream(
            txt_lst.splitlines(),
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=eff_jur,
            election_label=eff_label,
            reconciled_vs_official=eff_reconciled,
        )
        return _sanitize_cvr_frame(df, source_trust=source_trust)

    # 4. XML CVR (Hart Verity / NIST SP 1500-103)
    if base_no_comp.endswith(".xml"):
        raw = p.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        elif raw[:3] == b"BZh":
            raw = bz2.decompress(raw)
        df = aggregate_nist_or_hart_xml(
            raw,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=eff_jur,
            election_label=eff_label,
            reconciled_vs_official=eff_reconciled,
        )
        return _sanitize_cvr_frame(df, source_trust=source_trust)

    # 5. JSON / JSONL CVR (Dominion JSON or Macomb Ballot Verifier JSONL)
    if base_no_comp.endswith((".json", ".jsonl", ".ndjson")):
        if "manifest" in base_no_comp:
            return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
        raw = p.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        elif raw[:3] == b"BZh":
            raw = bz2.decompress(raw)
        head_txt = raw[:8192].decode("utf-8-sig", errors="replace")
        if (
            base_no_comp.endswith((".jsonl", ".ndjson"))
            or "ballotInternalUuid" in head_txt
            or '"_record_type"' in head_txt
        ):
            text = decode_text_bytes(raw)
            df = aggregate_macomb_jsonl_cvr(
                text.splitlines(),
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                jurisdiction_name=eff_jur or "Macomb County, MI",
                election_label=eff_label,
                reconciled_vs_official=eff_reconciled,
            )
        else:
            df = aggregate_dominion_json_cvr(
                raw,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                jurisdiction_name=eff_jur,
                election_label=eff_label,
                contest_lookup=contest_lookup,
                candidate_lookup=candidate_lookup,
                precinct_lookup=precinct_lookup,
                counting_group_lookup=counting_group_lookup,
                reconciled_vs_official=eff_reconciled,
            )
        return _sanitize_cvr_frame(df, source_trust=source_trust)

    # 6. Delimited CSV/TSV/TXT (streaming line-by-line for bounded RAM)
    head_lines, line_stream = _iter_decoded_text_lines_from_path(p)
    if not head_lines:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    head_block = "\n".join(head_lines[:20])
    pii_hits = _text_sample_pii_columns(head_block)
    if pii_hits:
        raise ValueError(f"pii_columns_in_cvr:{','.join(pii_hits[:3])}")
    if is_non_cvr_summary_or_log_csv(head_lines):
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    delim, _, hdr_span, _, vendor = sniff_csv_header_and_dialect(head_block)
    if (
        hdr_span >= 3
        or vendor == "dominion_csv_4row"
        or _looks_dominion_4row_lines(head_lines, delimiter=delim)
    ):
        df = aggregate_dominion_4row_csv(
            line_stream,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=eff_jur,
            election_label=eff_label,
            delimiter=delim,
            reconciled_vs_official=eff_reconciled,
        )
    else:
        df = aggregate_cvr_delimited_lines(
            line_stream,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=eff_jur,
            election_label=eff_label,
            delimiter=delim,
            reconciled_vs_official=eff_reconciled,
        )
    return _sanitize_cvr_frame(df, source_trust=source_trust)


def parse_cvr_zip(
    zip_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    county_or_jurisdiction: str = "",
    cycle: int = 0,
    source_trust: str = "unverified_third_party_mirror",
    reconciled_vs_official: bool = False,
    extra_quarantine_keys: dict[str, str] | None = None,
    members: Sequence[str] | None = None,
    external_dominion_lookups: tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]
    | None = None,
    external_election_meta: tuple[str, str] | None = None,
    _depth: int = 0,
    _outer_lookups: tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]
    | None = None,
) -> pd.DataFrame:
    """Stream-aggregate CVR/RCV members inside a ZIP archive (incl. bounded nested ZIPs)."""
    if _depth == 0:
        assert_cvr_source_allowed(
            source_r2_key,
            extra_quarantine_keys=extra_quarantine_keys,
        )
    frames: list[pd.DataFrame] = []
    contests: dict[str, str] = {}
    candidates: dict[str, str] = {}
    precincts: dict[str, str] = {}
    groups: dict[str, str] = {}
    if external_dominion_lookups is not None:
        ec, ecand, ep, ecg = external_dominion_lookups
        contests.update(ec)
        candidates.update(ecand)
        precincts.update(ep)
        groups.update(ecg)
    if _outer_lookups is not None:
        oc, ocand, op, ocg = _outer_lookups
        contests.update(oc)
        candidates.update(ocand)
        precincts.update(op)
        groups.update(ocg)
    ext_label, ext_jur = external_election_meta or ("", "")
    eff_jur = _format_jurisdiction(county_or_jurisdiction, state_abbr) or ext_jur
    eff_label = (str(int(cycle)) if cycle > 0 else "") or ext_label
    eff_reconciled = (
        False if source_trust == "unverified_third_party_mirror" else bool(reconciled_vs_official)
    )
    xml_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    dom_raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = (
        Counter()
    )
    dom_ranks_by_contest: dict[str, set[int]] = defaultdict(set)
    dom_election_hint = ""
    dom_jur_hint = ""

    with open_zip_or_zip_gz(zip_path) as eff_zip_path, zipfile.ZipFile(eff_zip_path, "r") as zf:
        all_names = [n for n in zf.namelist() if not is_macos_junk_member(n)]
        pii_hits = detect_pii_zip_members(all_names)
        if pii_hits:
            raise ValueError(f"pii_zip_members_blocked:{','.join(pii_hits[:3])}")

        # Pass 1: recursively load Dominion JSON manifest lookups across root & nested ZIPs
        # so manifests in sibling nested archives (e.g., Archive 2/57.zip) resolve Archive 3/55!
        (lc, lcand, lp, lcg), (ev_label, ev_jur) = load_dominion_manifest_bundle_from_zip(
            zf, _depth=_depth, _max_depth=2
        )
        contests.update(lc)
        candidates.update(lcand)
        precincts.update(lp)
        groups.update(lcg)
        if ev_label and not dom_election_hint:
            dom_election_hint = ev_label
        if ev_jur and not dom_jur_hint:
            dom_jur_hint = ev_jur

        target_names = list(members) if members is not None else all_names
        with tempfile.TemporaryDirectory(prefix="cvr_zip_mem_") as td:
            td_root = Path(td)
            for name in target_names:
                if is_macos_junk_member(name):
                    continue
                base = _member_basename_lower(name)
                base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
                if _is_cvr_manifest_or_config_member(name) or _is_non_cvr_summary_member(name):
                    continue
                if any(
                    base_no_comp.endswith(skip_ext)
                    for skip_ext in (
                        ".pdf",
                        ".png",
                        ".jpg",
                        ".jpeg",
                        ".tif",
                        ".tiff",
                        ".md",
                        ".html",
                        ".htm",
                        ".py",
                        ".r",
                        ".sh",
                        ".doc",
                        ".docx",
                    )
                ):
                    continue
                if is_votekit_non_cvr_member(name):
                    continue
                if base_no_comp.endswith(".txt") and any(m in base for m in _PROSE_TXT_MARKERS):
                    continue
                if base_no_comp.endswith(".zip") and _depth < 2:
                    nested_tmp: Path | None = None
                    try:
                        _validate_archive_member_path(td_root, name)
                        with zf.open(name, "r") as zfh:
                            nested_tmp = _write_stream_to_safe_path(zfh, td_root, name)
                        nested_df = parse_cvr_zip(
                            nested_tmp,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            state_abbr=state_abbr,
                            county_or_jurisdiction=county_or_jurisdiction,
                            cycle=cycle,
                            source_trust=source_trust,
                            reconciled_vs_official=reconciled_vs_official,
                            extra_quarantine_keys=extra_quarantine_keys,
                            _depth=_depth + 1,
                            _outer_lookups=(contests, candidates, precincts, groups),
                            external_election_meta=(
                                dom_election_hint or ext_label,
                                dom_jur_hint or ext_jur,
                            ),
                        )
                        if not nested_df.empty:
                            frames.append(nested_df)
                    except ValueError as exc:
                        if any(tok in str(exc) for tok in ("pii", "Refusing", "Unsafe")):
                            raise
                        continue
                    except Exception:
                        continue
                    finally:
                        if nested_tmp is not None:
                            nested_tmp.unlink(missing_ok=True)
                    continue
                if _is_el155_non_ballot_log_name(name):
                    continue
                if not any(
                    base_no_comp.endswith(ext)
                    for ext in (
                        ".csv",
                        ".tsv",
                        ".txt",
                        ".lst",
                        ".xlsx",
                        ".xls",
                        ".json",
                        ".jsonl",
                        ".ndjson",
                        ".xml",
                        ".cvr",
                        *PREFLIB_EXTS,
                    )
                ):
                    continue

                tmp_member: Path | None = None
                try:
                    _validate_archive_member_path(td_root, name)
                    if base_no_comp.endswith(".xml"):
                        raw_xml = _decompress_member_bytes(zf.read(name))
                        accumulate_nist_or_hart_xml_into(raw_xml, xml_counts)
                        continue
                    if base_no_comp.endswith((".json", ".jsonl", ".ndjson")):
                        if "manifest" in base_no_comp:
                            continue
                        raw_j = _decompress_member_bytes(zf.read(name))
                        head_txt = raw_j[:8192].decode("utf-8-sig", errors="replace")
                        if (
                            base_no_comp.endswith((".jsonl", ".ndjson"))
                            or "ballotInternalUuid" in head_txt
                            or '"_record_type"' in head_txt
                        ):
                            part = aggregate_macomb_jsonl_cvr(
                                decode_text_bytes(raw_j).splitlines(),
                                source_r2_key=source_r2_key,
                                source_sha256=source_sha256,
                                source_trust=source_trust,
                                jurisdiction_name=eff_jur or "Macomb County, MI",
                                election_label=eff_label,
                                reconciled_vs_official=eff_reconciled,
                            )
                            if not part.empty:
                                frames.append(part)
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

                    with zf.open(name, "r") as zfh:
                        tmp_member = _write_stream_to_safe_path(zfh, td_root, name)
                    part = parse_cvr_path(
                        tmp_member,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        state_abbr=state_abbr,
                        county_or_jurisdiction=county_or_jurisdiction,
                        cycle=cycle,
                        source_trust=source_trust,
                        reconciled_vs_official=reconciled_vs_official,
                        contest_lookup=contests,
                        candidate_lookup=candidates,
                        precinct_lookup=precincts,
                        counting_group_lookup=groups,
                        default_contest_name=Path(name).stem,
                        extra_quarantine_keys=extra_quarantine_keys,
                    )
                    if not part.empty:
                        frames.append(part)
                except ValueError as exc:
                    msg = str(exc)
                    if any(tok in msg for tok in ("pii", "Refusing", "Unsafe")):
                        raise
                    continue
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
            jurisdiction_name=eff_jur,
            election_label=eff_label,
            reconciled_vs_official=eff_reconciled,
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
            jurisdiction_name=eff_jur or dom_jur_hint,
            election_label=eff_label or dom_election_hint,
            reconciled_vs_official=eff_reconciled,
        )
        if not dom_df.empty:
            frames.append(dom_df)
    if not frames:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    return _sanitize_cvr_frame(pd.concat(frames, ignore_index=True), source_trust=source_trust)


def parse_rcv_tar_xz(
    tar_xz_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    county_or_jurisdiction: str = "",
    cycle: int = 0,
    source_trust: str = "unverified_third_party_mirror",
    reconciled_vs_official: bool = False,
    extra_quarantine_keys: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Stream a ``.tar.xz`` RCV/CVR archive, dispatching PrefLib and vendor CVR members."""
    assert_cvr_source_allowed(
        source_r2_key,
        extra_quarantine_keys=extra_quarantine_keys,
    )
    frames: list[pd.DataFrame] = []
    contests: dict[str, str] = {}
    candidates: dict[str, str] = {}
    precincts: dict[str, str] = {}
    groups: dict[str, str] = {}
    eff_jur = _format_jurisdiction(county_or_jurisdiction, state_abbr)
    eff_label = str(int(cycle)) if cycle > 0 else ""
    eff_reconciled = (
        False if source_trust == "unverified_third_party_mirror" else bool(reconciled_vs_official)
    )
    xml_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    dom_raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = (
        Counter()
    )
    dom_ranks_by_contest: dict[str, set[int]] = defaultdict(set)
    dom_election_hint = ""
    dom_jur_hint = ""

    open_mode = "r:xz" if str(tar_xz_path).lower().endswith(".xz") else "r:*"
    with (
        tarfile.open(tar_xz_path, open_mode) as tf,
        tempfile.TemporaryDirectory(prefix="rcv_tar_mem_") as td,
    ):
        td_root = Path(td)
        for member in tf:
            if not member.isfile():
                continue
            if is_macos_junk_member(member.name):
                continue
            base = _member_basename_lower(member.name)
            if detect_pii_zip_members([member.name]):
                raise ValueError(f"pii_tar_member_blocked:{member.name}")

            # Capture Dominion lookup manifests if embedded sequentially.
            if base in (
                "contestmanifest.json",
                "candidatemanifest.json",
                "precinctportionmanifest.json",
                "countinggroupmanifest.json",
                "ballottypemanifest.json",
            ):
                try:
                    fh = tf.extractfile(member)
                    if fh is not None:
                        raw_m = fh.read()
                        if base == "contestmanifest.json":
                            _merge_dominion_manifest_dict(raw_m, contests)
                        elif base == "candidatemanifest.json":
                            _merge_dominion_manifest_dict(raw_m, candidates)
                        elif base == "precinctportionmanifest.json":
                            _merge_dominion_manifest_dict(raw_m, precincts)
                        else:
                            _merge_dominion_manifest_dict(raw_m, groups)
                except Exception:
                    continue
                continue

            base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
            if _is_cvr_manifest_or_config_member(member.name) or _is_non_cvr_summary_member(
                member.name
            ):
                continue
            if any(base_no_comp.endswith(ext) for ext in PREFLIB_EXTS):
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                raw_toi = fh.read()
                if raw_toi[:2] == b"\x1f\x8b":
                    raw_toi = gzip.decompress(raw_toi)
                elif raw_toi[:3] == b"BZh":
                    raw_toi = bz2.decompress(raw_toi)
                part = parse_preflib_toi_bytes(
                    raw_toi,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    state_abbr=state_abbr,
                    county_or_jurisdiction=county_or_jurisdiction,
                    cycle=cycle,
                    source_trust=source_trust,
                    default_contest_name=Path(member.name).stem,
                    reconciled_vs_official=reconciled_vs_official,
                )
                if not part.empty:
                    frames.append(part)
                continue

            if base_no_comp.endswith(".txt") and any(m in base for m in _PROSE_TXT_MARKERS):
                continue
            if not any(
                base_no_comp.endswith(ext)
                for ext in (
                    ".csv",
                    ".tsv",
                    ".txt",
                    ".xlsx",
                    ".xls",
                    ".json",
                    ".jsonl",
                    ".ndjson",
                    ".xml",
                    ".cvr",
                )
            ):
                continue

            fh = tf.extractfile(member)
            if fh is None:
                continue
            tmp_member: Path | None = None
            try:
                _validate_archive_member_path(td_root, member.name)
                if base_no_comp.endswith(".xml"):
                    raw_xml = _decompress_member_bytes(fh.read())
                    accumulate_nist_or_hart_xml_into(raw_xml, xml_counts)
                    continue
                if base_no_comp.endswith((".json", ".jsonl", ".ndjson")):
                    if "manifest" in base_no_comp:
                        continue
                    raw_j = _decompress_member_bytes(fh.read())
                    head_txt = raw_j[:8192].decode("utf-8-sig", errors="replace")
                    if (
                        base_no_comp.endswith((".jsonl", ".ndjson"))
                        or "ballotInternalUuid" in head_txt
                        or '"_record_type"' in head_txt
                    ):
                        part = aggregate_macomb_jsonl_cvr(
                            decode_text_bytes(raw_j).splitlines(),
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=eff_jur or "Macomb County, MI",
                            election_label=eff_label,
                            reconciled_vs_official=eff_reconciled,
                        )
                        if not part.empty:
                            frames.append(part)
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

                tmp_member = _write_stream_to_safe_path(fh, td_root, member.name)
                part = parse_cvr_path(
                    tmp_member,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    state_abbr=state_abbr,
                    county_or_jurisdiction=county_or_jurisdiction,
                    cycle=cycle,
                    source_trust=source_trust,
                    reconciled_vs_official=reconciled_vs_official,
                    contest_lookup=contests,
                    candidate_lookup=candidates,
                    precinct_lookup=precincts,
                    counting_group_lookup=groups,
                    default_contest_name=Path(member.name).stem,
                    extra_quarantine_keys=extra_quarantine_keys,
                )
                if not part.empty:
                    frames.append(part)
            except ValueError as exc:
                msg = str(exc)
                if any(tok in msg for tok in ("pii", "Refusing", "Unsafe")):
                    raise
                continue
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
            jurisdiction_name=eff_jur,
            election_label=eff_label,
            reconciled_vs_official=eff_reconciled,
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
            jurisdiction_name=eff_jur or dom_jur_hint,
            election_label=eff_label or dom_election_hint,
            reconciled_vs_official=eff_reconciled,
        )
        if not dom_df.empty:
            frames.append(dom_df)
    if not frames:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    return _sanitize_cvr_frame(pd.concat(frames, ignore_index=True), source_trust=source_trust)


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _run_duckdb_json(duckdb_bin: str, sql: str, *, timeout: float = 120.0) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [duckdb_bin, "-no-init", "-dark-mode", "-json"],
        input=sql,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        err = sanitize_preview_text(proc.stderr.strip())[:300]
        raise RuntimeError(f"DuckDB spatial query failed (exit {proc.returncode}): {err}")
    out = proc.stdout.strip()
    if not out:
        return []
    parsed = json.loads(out)
    return parsed if isinstance(parsed, list) else []


def _extract_source_crs_from_meta(layer_meta: dict[str, Any]) -> str:
    """Resolve source CRS string for ``ST_Transform``; return ``''`` when already WGS84."""
    return extract_source_crs_from_meta(layer_meta)


def _convert_single_gis_file_duckdb(
    file_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    layer_name: str = "",
    memory_limit: str = "2GB",
    threads: int = 4,
    timeout: float = 180.0,
) -> pd.DataFrame:
    """Read one ``.gpkg``, ``.shp``, ``.kml``, or ``.fgb`` file via DuckDB spatial CLI."""
    if file_path.suffix.lower() == ".kml":
        with file_path.open("rb") as kfh:
            kml_raw = _read_stream_bounded(
                kfh,
                max_bytes=MAX_DECOMPRESSED_XML_BYTES,
                context=source_r2_key or file_path.name,
            )
        _decode_and_guard_xml_bytes(
            kml_raw,
            source_r2_key=source_r2_key or file_path.name,
            max_decompressed_bytes=MAX_DECOMPRESSED_XML_BYTES,
        )

    duckdb_bin = shutil.which("duckdb")
    if not duckdb_bin:
        raise RuntimeError("duckdb CLI not found on PATH.")

    src_sql = _sql_quote(str(file_path.resolve()))
    meta_sql = (
        f"LOAD spatial;\nSET geometry_always_xy = true;\nSELECT * FROM ST_Read_Meta({src_sql});\n"
    )
    meta_rows = _run_duckdb_json(duckdb_bin, meta_sql, timeout=60.0)
    if not meta_rows:
        raise RuntimeError(f"DuckDB ST_Read_Meta returned no metadata for {file_path.name}")

    raw_layers = meta_rows[0].get("layers") or []
    spatial_layers = [
        ly for ly in raw_layers if isinstance(ly, dict) and (ly.get("geometry_fields") or [])
    ]
    if not spatial_layers:
        raise RuntimeError(f"No spatial geometry layer found in {file_path.name}")

    if layer_name:
        selected_layers = [ly for ly in spatial_layers if str(ly.get("name") or "") == layer_name]
        if not selected_layers:
            raise RuntimeError(f"Requested GIS layer {layer_name!r} not found in {file_path.name}")
    else:
        selected_layers = spatial_layers

    frames: list[pd.DataFrame] = []
    with tempfile.TemporaryDirectory(prefix="gis_duckdb_") as td:
        td_root = Path(td)
        for ly_idx, ly in enumerate(selected_layers):
            ly_name = str(ly.get("name") or "")
            layer_arg = f", layer={_sql_quote(ly_name)}" if ly_name else ""
            read_expr = f"ST_Read({src_sql}{layer_arg})"

            desc_sql = (
                "LOAD spatial;\n"
                "SET geometry_always_xy = true;\n"
                f"DESCRIBE SELECT * FROM {read_expr};\n"
            )
            desc_rows = _run_duckdb_json(duckdb_bin, desc_sql, timeout=60.0)
            if not desc_rows:
                continue

            geom_col = ""
            attr_cols: list[tuple[str, str]] = []
            for drow in desc_rows:
                cname = str(drow.get("column_name") or "")
                ctype = str(drow.get("column_type") or "").upper()
                if not geom_col and (
                    ctype.startswith("GEOMETRY") or ctype in ("WKB_BLOB", "GEOMETRY")
                ):
                    geom_col = cname
                elif ctype.startswith("GEOMETRY") or ctype in ("BLOB", "WKB_BLOB"):
                    continue
                else:
                    attr_cols.append((cname, ctype))

            if not geom_col:
                continue

            # Fail closed on voter/person PII columns; strip benign ArcGIS audit metadata cols.
            kept_attr_names: list[str] = []
            for cname, _ in attr_cols:
                norm_c = normalize_col_name(cname)
                if norm_c in _GIS_AUDIT_STRIP_COLS:
                    continue
                kept_attr_names.append(cname)

            pii_hits = detect_pii_columns(kept_attr_names, entity_grain="public_facility")
            if pii_hits:
                raise ValueError(f"pii_columns_in_gis_layer:{','.join(pii_hits[:5])}")
            assert_entity_grain_pii_clean(
                pd.DataFrame(columns=kept_attr_names),
                entity_grain="public_facility",
                context=source_r2_key,
            )

            # Pick canonical feature_id column if available.
            lower_attr_map = {c.lower(): c for c in kept_attr_names}
            fid_col = next(
                (lower_attr_map[cand] for cand in _GIS_FEATURE_ID_CANDS if cand in lower_attr_map),
                None,
            )
            fid_expr = f"COALESCE(CAST({_sql_ident(fid_col)} AS VARCHAR), '')" if fid_col else "''"

            # Pack non-geometry attributes cleanly to JSON string.
            if kept_attr_names:
                pack_items = ", ".join(
                    f"{_sql_ident(c)} := {_sql_ident(c)}" for c in kept_attr_names
                )
                if len(selected_layers) > 1 and ly_name:
                    pack_items += f', "_gis_layer" := {_sql_quote(ly_name)}'
                props_expr = f"CAST(to_json(struct_pack({pack_items})) AS VARCHAR)"
            elif len(selected_layers) > 1 and ly_name:
                props_expr = (
                    f'CAST(to_json(struct_pack("_gis_layer" := {_sql_quote(ly_name)})) AS VARCHAR)'
                )
            else:
                props_expr = "'{}'"

            src_crs = _extract_source_crs_from_meta(ly)
            g_ident = _sql_ident(geom_col)
            if src_crs:
                g_expr = (
                    f"CASE WHEN {g_ident} IS NULL OR ST_IsEmpty({g_ident}) THEN NULL "
                    f"ELSE ST_Transform(ST_Force2D({g_ident}), "
                    f"{_sql_quote(src_crs)}, 'EPSG:4326', true) END"
                )
            else:
                g_expr = (
                    f"CASE WHEN {g_ident} IS NULL OR ST_IsEmpty({g_ident}) THEN NULL "
                    f"ELSE ST_Force2D({g_ident}) END"
                )

            out_pq = td_root / f"layer_{ly_idx}.parquet"
            copy_sql = (
                f"SET memory_limit = '{memory_limit}';\n"
                f"SET threads = {int(threads)};\n"
                "LOAD spatial;\n"
                "SET geometry_always_xy = true;\n"
                "COPY (\n"
                f"  WITH src AS (SELECT * FROM {read_expr}),\n"
                f"  norm AS (SELECT *, {g_expr} AS __g FROM src)\n"
                "  SELECT\n"
                f"    {_sql_quote(source_r2_key)} AS source_r2_key,\n"
                f"    {_sql_quote(source_sha256)} AS source_sha256,\n"
                "    (ROW_NUMBER() OVER () - 1)::BIGINT AS feature_index,\n"
                f"    {fid_expr} AS feature_id,\n"
                "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN '' "
                "ELSE CAST(ST_GeometryType(__g) AS VARCHAR) END AS geometry_type,\n"
                "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                "ELSE ST_XMin(__g) END AS lon_min,\n"
                "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                "ELSE ST_YMin(__g) END AS lat_min,\n"
                "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                "ELSE ST_XMax(__g) END AS lon_max,\n"
                "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                "ELSE ST_YMax(__g) END AS lat_max,\n"
                "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                "ELSE ST_X(ST_Centroid(__g)) END AS centroid_lon,\n"
                "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                "ELSE ST_Y(ST_Centroid(__g)) END AS centroid_lat,\n"
                "    CASE\n"
                "      WHEN __g IS NULL OR ST_IsEmpty(__g) THEN FALSE\n"
                "      ELSE (\n"
                "        ST_XMin(__g) BETWEEN -180.0 AND 180.0\n"
                "        AND ST_XMax(__g) BETWEEN -180.0 AND 180.0\n"
                "        AND ST_YMin(__g) BETWEEN -90.0 AND 90.0\n"
                "        AND ST_YMax(__g) BETWEEN -90.0 AND 90.0\n"
                "      )\n"
                "    END AS coords_valid,\n"
                f"    {props_expr} AS properties_json,\n"
                "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN '{}' "
                "ELSE CAST(ST_AsGeoJSON(__g) AS VARCHAR) END AS geometry_json\n"
                "  FROM norm\n"
                f") TO {_sql_quote(str(out_pq.resolve()))} (FORMAT PARQUET);\n"
            )
            proc = subprocess.run(
                [duckdb_bin, "-no-init", "-dark-mode"],
                input=copy_sql,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if proc.returncode != 0:
                err = sanitize_preview_text(proc.stderr.strip())[:300]
                raise RuntimeError(
                    f"DuckDB spatial ST_Read/COPY failed on {file_path.name} "
                    f"(layer={ly_name!r}, exit {proc.returncode}): {err}"
                )
            part_df = pd.read_parquet(out_pq)
            out_pq.unlink(missing_ok=True)
            if not part_df.empty:
                part_df["geometry_type"] = (
                    part_df["geometry_type"]
                    .fillna("")
                    .astype(str)
                    .map(lambda t: _DUCKDB_GEOM_TYPE_MAP.get(t.upper(), t))
                )
                # Recompute centroid in [0, 360) for antimeridian-crossing features
                # (e.g., Alaska Aleutians West spanning +172°..-176°).
                for ridx in part_df.index:
                    lo0 = part_df.at[ridx, "lon_min"]
                    lo1 = part_df.at[ridx, "lon_max"]
                    if pd.isna(lo0) or pd.isna(lo1):
                        part_df.at[ridx, "geometry_type"] = ""
                        part_df.at[ridx, "coords_valid"] = False
                        continue
                    if (float(lo1) - float(lo0)) > 180.0:
                        gjson = part_df.at[ridx, "geometry_json"]
                        try:
                            geom_obj = json.loads(str(gjson)) if gjson else {}
                        except (TypeError, ValueError):
                            geom_obj = {}
                        coords = _iter_geom_coords(geom_obj)
                        if coords:
                            c_lon, c_lat = compute_antimeridian_safe_centroid(
                                [p[0] for p in coords],
                                [p[1] for p in coords],
                            )
                            part_df.at[ridx, "centroid_lon"] = c_lon
                            part_df.at[ridx, "centroid_lat"] = c_lat
                frames.append(part_df)

    if not frames:
        return pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))
    combined = pd.concat(frames, ignore_index=True)
    combined["feature_index"] = range(len(combined))
    return combined.loc[:, list(GEOJSON_FEATURES_COLUMNS)]


def convert_gis_to_geojson_silver(
    gis_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_group: str = "",
    source_trust: str = "official_or_primary",
    layer_name: str = "",
) -> pd.DataFrame:
    """Convert ``.gpkg``, ``.gpkg.gz``, ``.shp``, shapefile ``.zip``, or ``.kml`` to Silver GeoJSON.

    Emits exact ``GEOJSON_FEATURES_COLUMNS`` matching ``silver/v1/geojson/``. Reprojects
    non-WGS84 layers to ``EPSG:4326`` via DuckDB spatial ``ST_Transform`` and enforces
    WGS84 ``coords_valid`` bounds and public-facility PII column gates.
    """
    _ = (source_group, source_trust)
    p = Path(gis_path)
    low = p.name.lower()

    # Handle .geojson / .geojson.gz directly via pure-Python parser with PII gate.
    if low.endswith((".geojson", ".geojson.gz")):
        raw = p.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        obj = json.loads(raw.decode("utf-8-sig", errors="replace"))
        feats = obj.get("features") if isinstance(obj, dict) else []
        if feats and isinstance(feats[0], dict):
            prop_keys = [
                str(k)
                for k in (feats[0].get("properties") or {}).keys()
                if normalize_col_name(str(k)) not in _GIS_AUDIT_STRIP_COLS
            ]
            pii_hits = detect_pii_columns(prop_keys, entity_grain="public_facility")
            if pii_hits:
                raise ValueError(f"pii_columns_in_geojson:{','.join(pii_hits[:5])}")
            assert_entity_grain_pii_clean(
                pd.DataFrame(columns=prop_keys),
                entity_grain="public_facility",
                context=source_r2_key,
            )
        return parse_geojson_features(obj, source_r2_key=source_r2_key, source_sha256=source_sha256)

    # Handle gzipped GIS payloads (.gpkg.gz, .kml.gz, .fgb.gz, .zip.gz) via bounded temp unpack.
    if low.endswith(".gz"):
        inner_name = p.name[:-3] or "layer.gpkg"
        with tempfile.TemporaryDirectory(prefix="gis_gz_") as td:
            inner_path = Path(td) / _safe_rel_path(inner_name).name
            with gzip.open(p, "rb") as gzf, inner_path.open("wb") as out_fh:
                _copy_stream_bounded(
                    gzf,
                    out_fh,
                    max_bytes=MAX_GIS_UNCOMPRESSED_BYTES,
                    context=source_r2_key or p.name,
                )
            if inner_path.suffix.lower() in (".zip", ".geojson"):
                return convert_gis_to_geojson_silver(
                    inner_path,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    layer_name=layer_name,
                )
            return _convert_single_gis_file_duckdb(
                inner_path,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                layer_name=layer_name,
            )

    # Handle ZIP containing .shp + sidecars (.dbf/.shx/.prj/.cpg) or .gpkg/.kml/.kml.gz.
    if low.endswith(".zip"):
        with (
            zipfile.ZipFile(p, "r") as zf,
            tempfile.TemporaryDirectory(prefix="gis_zip_") as td,
        ):
            td_root = Path(td)
            clean_members = [m for m in zf.namelist() if not is_macos_junk_member(m)]
            pii_hits = detect_pii_zip_members(clean_members)
            if pii_hits:
                raise ValueError(f"pii_zip_members_blocked:{','.join(pii_hits[:3])}")

            gis_exts = (
                ".shp",
                ".dbf",
                ".shx",
                ".prj",
                ".cpg",
                ".sbn",
                ".sbx",
                ".gpkg",
                ".gpkg.gz",
                ".kml",
                ".kml.gz",
                ".fgb",
                ".geojson",
                ".geojson.gz",
            )
            extracted_targets: list[Path] = []
            remaining_bytes = MAX_GIS_UNCOMPRESSED_BYTES
            for m in clean_members:
                _validate_archive_member_path(td_root, m)
                if not m.lower().endswith(gis_exts):
                    continue
                with zf.open(m, "r") as zfh:
                    ep = _write_stream_to_safe_path(zfh, td_root, m, max_bytes=remaining_bytes)
                remaining_bytes -= ep.stat().st_size
                ep_low = ep.name.lower()
                if ep_low.endswith(
                    (
                        ".shp",
                        ".gpkg",
                        ".gpkg.gz",
                        ".kml",
                        ".kml.gz",
                        ".fgb",
                        ".geojson",
                        ".geojson.gz",
                    )
                ):
                    extracted_targets.append(ep)

            if not extracted_targets:
                raise RuntimeError(f"No GIS vector layers (.shp/.gpkg/.kml) found in {p.name}")

            frames: list[pd.DataFrame] = []
            for tgt in sorted(extracted_targets):
                tgt_low = tgt.name.lower()
                if tgt_low.endswith((".geojson", ".gz")):
                    part = convert_gis_to_geojson_silver(
                        tgt,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        layer_name=layer_name,
                    )
                else:
                    part = _convert_single_gis_file_duckdb(
                        tgt,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        layer_name=layer_name,
                    )
                if not part.empty:
                    frames.append(part)
            if not frames:
                return pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))
            combined = pd.concat(frames, ignore_index=True)
            combined["feature_index"] = range(len(combined))
            return combined.loc[:, list(GEOJSON_FEATURES_COLUMNS)]

    return _convert_single_gis_file_duckdb(
        p,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        layer_name=layer_name,
    )


def sniff_member_format_by_magic(data: bytes, member_name: str = "") -> str:
    """Detect archive member format using magic bytes when POSIX 100-char names truncate extensions.

    Returns one of: ``parquet``, ``xlsx``, ``xls``, ``zip``, ``pdf``, ``gzip``, ``bz2``,
    ``geojson``, ``json``, ``xml``, ``text``, or ``binary``.
    """
    head = data[:65_536]
    if head[:4] == b"PAR1":
        return "parquet"
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "xls"
    if head[:4] == b"%PDF":
        return "pdf"
    if head[:2] == b"\x1f\x8b":
        return "gzip"
    if head[:3] == b"BZh":
        return "bz2"
    if head[:4] in (b"PK\x03\x04", b"PK00"):
        low_name = (member_name or "").lower()
        if low_name.endswith(".xlsx") or b"xl/workbook" in data[:16_384] or b"xl/" in data[:16_384]:
            return "xlsx"
        return "zip"
    if not head.strip():
        return "binary"
    # Check UTF-8/UTF-16/ASCII text content.
    try:
        text = decode_text_bytes(head)
    except ValueError:
        return "binary"
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        if '"FeatureCollection"' in stripped[:2048] or '"Topology"' in stripped[:2048]:
            return "geojson"
        return "json"
    if stripped.startswith("<?xml") or stripped.startswith("<"):
        return "xml"
    return "text"


def detect_fixed_width_colspecs(
    lines: Sequence[str],
    *,
    min_lines: int = 3,
    min_cols: int = 2,
    space_ratio: float = 0.9,
) -> list[tuple[int, int]]:
    """Detect clean fixed-width column spans ``[(start, end), ...]`` from aligned sample lines."""
    non_empty = [ln.rstrip("\r\n") for ln in lines[:40] if ln.strip()]
    if len(non_empty) < min_lines:
        return []
    lengths = [len(ln) for ln in non_empty]
    max_len = max(lengths)
    min_len = min(lengths)
    if max_len < 6 or (max_len - min_len) > max(4, int(max_len * 0.25)):
        return []
    # Reject clearly delimited CSV/TSV/pipe files so fixed-width detection doesn't steal them.
    for delim in (",", "\t", "|"):
        dcounts = [ln.count(delim) for ln in non_empty[:10]]
        if dcounts and min(dcounts) >= 2 and (max(dcounts) - min(dcounts)) <= 1:
            return []

    padded = [ln.ljust(max_len) for ln in non_empty]
    n_rows = len(padded)
    is_gutter = [
        (sum(1 for ln in padded if ln[col_i] == " ") / n_rows) >= space_ratio
        for col_i in range(max_len)
    ]
    # Require at least one clear interior whitespace gutter.
    colspecs: list[tuple[int, int]] = []
    in_col = False
    start = 0
    for idx, g in enumerate(is_gutter):
        if not g and not in_col:
            start = idx
            in_col = True
        elif g and in_col:
            colspecs.append((start, idx))
            in_col = False
    if in_col:
        colspecs.append((start, max_len))

    if len(colspecs) < min_cols:
        return []
    # Verify gutters genuinely separate non-empty tokens on at least 80% of lines.
    multi_nonempty = 0
    for ln in padded:
        vals = [ln[a:b].strip() for a, b in colspecs]
        if sum(1 for v in vals if v) >= min_cols:
            multi_nonempty += 1
    if (multi_nonempty / n_rows) < 0.8:
        return []
    # Ensure final column extends to max_len so trailing right-aligned values aren't clipped.
    colspecs[-1] = (colspecs[-1][0], max_len)
    return colspecs


_NON_TABULAR_BASENAMES: frozenset[str] = frozenset(
    {
        "readme",
        "license",
        "notice",
        "changelog",
        "copying",
        "authors",
        "hash",
        "manifest",
        "makefile",
        "gemfile",
        "dockerfile",
        "procfile",
        "cname",
        "sha256sums",
        "sha512sums",
        "md5sums",
        "owners",
        "codeowners",
    }
)


def _is_non_tabular_member_name(name: str, base: str, base_no_comp: str, ext: str) -> bool:
    """Return True for dotfiles/dotdirs, config/code/MIME exts (incl. gz/bz2), or repo metadata."""
    parts = [p for p in name.replace("\\", "/").lower().split("/") if p]
    if any(p.startswith(".") and p not in (".", "..") for p in parts):
        return True
    ext_no_comp = ("." + base_no_comp.rsplit(".", 1)[1]) if "." in base_no_comp else ""
    return (
        ext in _KNOWN_NON_TABULAR_EXTS
        or ext_no_comp in _KNOWN_NON_TABULAR_EXTS
        or base in _NON_TABULAR_BASENAMES
        or base_no_comp in _NON_TABULAR_BASENAMES
    )


def _sniff_unknown_member_magic_format(zf: zipfile.ZipFile, name: str) -> str:
    """Return magic format for an unknown-extension member, or ``''`` if non-tabular prose/MIME."""
    try:
        with zf.open(name, "r") as fh:
            head_b = fh.read(32_768)
        mfmt = sniff_member_format_by_magic(head_b, member_name=name)
        sniff_b = head_b
        if mfmt in ("gzip", "bz2"):
            orig_fmt = mfmt
            mfmt = _peek_compressed_member_format(head_b, mfmt, member_name=name)
            if mfmt == "text":
                if orig_fmt == "gzip":
                    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    sniff_b = dec.decompress(head_b, 32_768)
                else:
                    dec_b = bz2.BZ2Decompressor()
                    sniff_b = dec_b.decompress(head_b, max_length=32_768)
        if mfmt == "text" and not _looks_like_delimited_text_bytes(sniff_b):
            return ""
        return mfmt
    except Exception:
        return ""


class _DecompressLineReader:
    """Streaming line reader over ``zlib`` or ``bz2`` decompressors (never raises ``EOFError``)."""

    def __init__(self, raw_fh: Any, *, kind: str, initial: bytes = b"") -> None:
        self._raw_fh = raw_fh
        self._kind = kind
        self._dec: Any = (
            zlib.decompressobj(16 + zlib.MAX_WBITS) if kind == "gzip" else bz2.BZ2Decompressor()
        )
        self._buf = bytearray()
        self._tail = b""
        self._eof = False
        if initial:
            self._feed(initial)

    def _feed(self, data: bytes) -> None:
        if self._eof:
            return
        try:
            if self._kind == "gzip":
                out = self._dec.decompress(data, 65_536)
                self._tail = self._dec.unconsumed_tail
                if out:
                    self._buf.extend(out)
                if self._dec.eof:
                    self._eof = True
            else:
                out = self._dec.decompress(data, max_length=65_536)
                if out:
                    self._buf.extend(out)
                if self._dec.eof:
                    self._eof = True
        except (EOFError, OSError, zlib.error):
            self._eof = True

    def _pump(self) -> None:
        if self._eof:
            return
        if self._kind == "gzip":
            if self._tail:
                self._feed(self._tail)
                return
            more = self._raw_fh.read(65_536)
            if not more:
                self._eof = True
                return
            self._feed(more)
        else:
            if not self._dec.needs_input:
                self._feed(b"")
                return
            more = self._raw_fh.read(65_536)
            if not more:
                self._eof = True
                return
            self._feed(more)

    def readline(self, size: int = -1) -> bytes:
        cap = size if size and size > 0 else 65_536
        while True:
            nl_idx = self._buf.find(b"\n", 0, cap)
            if nl_idx >= 0:
                line = bytes(self._buf[: nl_idx + 1])
                del self._buf[: nl_idx + 1]
                return line
            if len(self._buf) >= cap or self._eof:
                take = min(cap, len(self._buf))
                line = bytes(self._buf[:take])
                del self._buf[:take]
                return line
            self._pump()

    def read(self, size: int = -1) -> bytes:
        cap = size if size and size > 0 else 524_288
        while len(self._buf) < cap and not self._eof:
            self._pump()
        take = min(cap, len(self._buf))
        data = bytes(self._buf[:take])
        del self._buf[:take]
        return data


def _trim_incomplete_utf8_tail(data: bytes) -> bytes:
    """Drop 1..3 trailing bytes of a split multi-byte UTF-8 sequence at a byte cut."""
    if not data:
        return data
    for trim in range(min(4, len(data))):
        cand = data[: len(data) - trim] if trim else data
        try:
            cand.decode("utf-8")
            return cand
        except UnicodeDecodeError as exc:
            if exc.end == len(cand) and exc.reason == "unexpected end of data":
                continue
            return data
    return data


def _detect_utf16_encoding(prefix: bytes) -> str | None:
    """Detect UTF-16LE/BE from BOM or alternating-NUL BOM-less heuristic."""
    if prefix[:2] == b"\xff\xfe":
        return "utf-16-le"
    if prefix[:2] == b"\xfe\xff":
        return "utf-16-be"
    return detect_bomless_utf16(prefix)


def _find_aligned_seq(buf: bytes | bytearray, needle: bytes, start: int = 0) -> int:
    """Find ``needle`` strictly at an even byte offset inside UTF-16 byte buffers."""
    pos = start if (start % 2 == 0) else start + 1
    while True:
        idx = buf.find(needle, pos)
        if idx < 0:
            return -1
        if idx % 2 == 0:
            return idx
        pos = idx + 1


def _read_bounded_utf16_lines_fh(
    bfh: Any,
    *,
    encoding: str,
    prefix: bytes = b"",
    max_lines: int = 10,
    line_limit: int = 16_384,
    max_drain_per_line: int = 2_097_152,
) -> bytes:
    """Read up to ``max_lines`` 2-byte-aligned UTF-16LE/BE lines with bounded draining."""
    nl = b"\n\x00" if encoding == "utf-16-le" else b"\x00\n"
    cr = b"\r\x00" if encoding == "utf-16-le" else b"\x00\r"
    even_limit = max(2, line_limit - (line_limit % 2))
    out: list[bytes] = []
    carry = b""
    buf = bytearray()

    if prefix[:2] in (b"\xff\xfe", b"\xfe\xff"):
        out.append(prefix[:2])
        rem = prefix[2:]
    else:
        rem = prefix
    if len(rem) % 2 == 1:
        carry = rem[-1:]
        buf.extend(rem[:-1])
    else:
        buf.extend(rem)

    eof = False

    def _refill() -> bool:
        nonlocal carry, eof
        if eof:
            return False
        try:
            chunk = bfh.read(65_536)
        except (EOFError, OSError, zlib.error):
            eof = True
            return False
        if not chunk:
            eof = True
            return False
        data = carry + chunk
        if len(data) % 2 == 1:
            carry = data[-1:]
            buf.extend(data[:-1])
        else:
            carry = b""
            buf.extend(data)
        return True

    lines_done = 0
    while lines_done < max_lines:
        kept = bytearray()
        drained = 0
        hit_nl = False
        while True:
            if not buf and not _refill():
                break
            nl_idx = _find_aligned_seq(buf, nl)
            if nl_idx >= 0:
                seg_end = nl_idx + 2
                if len(kept) < even_limit:
                    need = even_limit - len(kept)
                    if seg_end <= need:
                        kept.extend(buf[:seg_end])
                    else:
                        kept.extend(buf[:need])
                del buf[:seg_end]
                hit_nl = True
                break
            # No newline yet: consume whole even-aligned buffer into kept / drain counter.
            take_bytes = len(buf)
            if len(kept) < even_limit:
                need = even_limit - len(kept)
                if take_bytes <= need:
                    kept.extend(buf)
                else:
                    kept.extend(buf[:need])
                    drained += take_bytes - need
            else:
                drained += take_bytes
            buf.clear()
            if drained >= max_drain_per_line:
                break
        if kept:
            if hit_nl and not (len(kept) >= 2 and kept[-2:] == nl):
                while len(kept) >= 2 and kept[-2:] in (cr, nl):
                    del kept[-2:]
                kept.extend(nl)
            out.append(bytes(kept))
            lines_done += 1
        elif eof:
            break
        if not hit_nl:
            break
    return b"".join(out)


def _read_bounded_lines_fh(
    bfh: Any,
    *,
    prefix: bytes = b"",
    max_lines: int = 10,
    line_limit: int = 16_384,
    max_drain_per_line: int = 2_097_152,
) -> bytes:
    """Read up to ``max_lines`` logical lines, keeping ``line_limit`` bytes per line.

    Drains any remainder of an ultra-wide line in bounded chunks (capped at
    ``max_drain_per_line``) so subsequent header rows are always reached.
    Trims incomplete trailing UTF-8 sequences when truncating mid-line so
    ``sample.decode("utf-8")`` never falls back to ``cp1252`` mojibake.
    """
    out: list[bytes] = []
    buf = prefix
    lines_done = 0
    while lines_done < max_lines:
        nl_idx = buf.find(b"\n")
        if nl_idx >= 0:
            raw_line = buf[: nl_idx + 1]
            buf = buf[nl_idx + 1 :]
            if len(raw_line) > line_limit:
                trimmed = _trim_incomplete_utf8_tail(raw_line[:line_limit].rstrip(b"\r\n"))
                raw_line = trimmed + b"\n"
            out.append(raw_line)
            lines_done += 1
            continue
        kept = bytearray(buf[:line_limit])
        drained = max(0, len(buf) - line_limit)
        buf = b""
        hit_eof = False
        hit_nl = False
        while True:
            if len(kept) < line_limit:
                chunk_cap = min(line_limit - len(kept), 65_536)
            else:
                chunk_cap = min(65_536, max_drain_per_line - drained)
                if chunk_cap <= 0:
                    break
            try:
                part = bfh.readline(chunk_cap)
            except (EOFError, OSError, zlib.error):
                hit_eof = True
                break
            if not part:
                hit_eof = True
                break
            if len(kept) < line_limit:
                need = line_limit - len(kept)
                kept.extend(part[:need])
                if len(part) > need:
                    drained += len(part) - need
            else:
                drained += len(part)
            if part.endswith(b"\n"):
                hit_nl = True
                break
        if kept:
            if hit_nl and not kept.endswith(b"\n"):
                trimmed = _trim_incomplete_utf8_tail(bytes(kept).rstrip(b"\r\n"))
                out.append(trimmed + b"\n")
            elif not hit_nl and len(kept) >= line_limit:
                out.append(_trim_incomplete_utf8_tail(bytes(kept)))
            else:
                out.append(bytes(kept))
            lines_done += 1
        if hit_eof or not hit_nl:
            break
    return b"".join(out)


def read_zip_member_head_bytes(
    zf: zipfile.ZipFile,
    member_name: str,
    *,
    max_lines: int = 10,
    max_bytes: int = 524_288,
    line_limit: int = 16_384,
    max_drain_per_line: int = 2_097_152,
) -> bytes:
    """Read up to ``max_lines`` logical lines (``line_limit`` bytes each) from a ZIP member.

    Handles plain, gzip, bz2, and UTF-16LE/BE (BOM and BOM-less) streams safely so
    ultra-wide multi-row Dominion CVR headers (>260 KiB per line) always reach Row 3
    without raising ``EOFError`` or shifting UTF-16 byte alignment.
    """
    del max_bytes  # Kept in signature for backwards compatibility.
    with zf.open(member_name, "r") as raw_fh:
        magic = raw_fh.read(3)
        if not magic:
            return b""
        if magic[:2] == b"\x1f\x8b" or magic[:3] == b"BZh":
            kind = "gzip" if magic[:2] == b"\x1f\x8b" else "bz2"
            reader: Any = _DecompressLineReader(raw_fh, kind=kind, initial=magic)
            probe = reader.read(4096)
            stream: Any = reader
        else:
            probe = magic + raw_fh.read(4093)
            stream = raw_fh
        if not probe:
            return b""
        utf16_enc = _detect_utf16_encoding(probe)
        if utf16_enc is not None:
            return _read_bounded_utf16_lines_fh(
                stream,
                encoding=utf16_enc,
                prefix=probe,
                max_lines=max_lines,
                line_limit=line_limit,
                max_drain_per_line=max_drain_per_line,
            )
        return _read_bounded_lines_fh(
            stream,
            prefix=probe,
            max_lines=max_lines,
            line_limit=line_limit,
            max_drain_per_line=max_drain_per_line,
        )


def _peek_compressed_member_format(raw_head: bytes, magic_fmt: str, member_name: str = "") -> str:
    """Decompress a prefix of a gzip/bz2 stream and sniff its inner format."""
    decompressed = b""
    try:
        if magic_fmt == "gzip":
            dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
            decompressed = dec.decompress(raw_head, 32_768)
        elif magic_fmt == "bz2":
            dec_b = bz2.BZ2Decompressor()
            decompressed = dec_b.decompress(raw_head, max_length=32_768)
    except Exception:
        return "binary"
    if not decompressed:
        return "binary"
    inner = sniff_member_format_by_magic(decompressed, member_name=member_name)
    return inner if inner not in ("gzip", "bz2") else "binary"


def _read_fixed_width_text_to_df(
    text: str,
    colspecs: Sequence[tuple[int, int]],
) -> pd.DataFrame:
    """Parse aligned fixed-width text lines into a string DataFrame using ``colspecs``."""
    raw_lines = [ln.rstrip("\r\n") for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return pd.DataFrame()
    max_end = max(b for _, b in colspecs)
    rows = [[ln.ljust(max_end)[a:b].strip() for a, b in colspecs] for ln in raw_lines]
    row0 = rows[0]
    row1 = rows[1] if len(rows) >= 2 else None
    if is_headerless_first_row(row0, row1):
        cols = [f"col_{i}" for i in range(len(colspecs))]
        data_rows = rows
    else:
        cols = [c or f"col_{i}" for i, c in enumerate(row0)]
        data_rows = rows[1:]
    df = pd.DataFrame(data_rows, columns=cols, dtype=str)
    df.attrs["bad_rows"] = 0
    return df


def _zip_txt_member_looks_tabular(zf: zipfile.ZipFile, member_name: str) -> bool:
    """Return True when a ``.txt`` zip member is delimited or cleanly fixed-width data."""
    base = member_name.rsplit("/", 1)[-1].lower()
    if any(marker in base for marker in _PROSE_TXT_MARKERS):
        return False
    try:
        with zf.open(member_name, "r") as fh:
            raw = fh.read(16_384)
        text = decode_text_bytes(raw)
    except Exception:
        return False
    lines = [ln for ln in text.splitlines()[:20] if ln.strip()]
    if len(lines) < 2:
        return False
    delim, _, _, cols, _ = sniff_csv_header_and_dialect(text)
    if len(cols) >= 2:
        counts = []
        for ln in lines[:8]:
            try:
                counts.append(len(next(csv.reader([ln], delimiter=delim))))
            except csv.Error:
                counts.append(0)
        modal_n, freq = Counter(counts).most_common(1)[0]
        if modal_n >= 2 and freq >= min(3, len(lines)):
            return True
    return len(detect_fixed_width_colspecs(lines)) >= 2


_DOMINION_MANIFEST_BASENAMES = frozenset(
    {
        "contestmanifest.json",
        "candidatemanifest.json",
        "precinctportionmanifest.json",
        "countinggroupmanifest.json",
        "ballottypemanifest.json",
        "electioneventmanifest.json",
    }
)
_CVR_JSON_MARKERS = (
    '"Sessions"',
    '"CastVoteRecords"',
    '"PrecinctPortionId"',
    '"ballotInternalUuid"',
)
_CVR_XML_MARKERS = ("<CastVoteRecord", "<CVR", "<HartCVR")


def _nested_zip_looks_like_cvr(raw_zip_bytes: bytes) -> tuple[bool, bool]:
    """Return ``(has_cvr_payload, has_dominion_manifest)`` for 1-level nested ZIP bytes."""
    has_cvr = False
    has_manifest = False
    delim_peeks = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw_zip_bytes), "r") as nzf:
            inner_clean = [m for m in nzf.namelist() if not is_macos_junk_member(m)]
            for iname in inner_clean[:40]:
                ibase = _member_basename_lower(iname)
                ibase_nc = re.sub(r"\.(?:gz|bz2)$", "", ibase)
                if ibase in _DOMINION_MANIFEST_BASENAMES:
                    has_manifest = True
                elif ibase_nc.endswith((".json", ".jsonl", ".ndjson")):
                    if "cvrexport" in ibase or "cvr" in ibase:
                        has_cvr = True
                    else:
                        try:
                            head_s = decode_text_bytes(
                                read_zip_member_head_bytes(
                                    nzf, iname, max_lines=25, line_limit=8192
                                )
                            )
                            if any(tok in head_s for tok in _CVR_JSON_MARKERS):
                                has_cvr = True
                        except Exception:
                            pass
                elif ibase_nc.endswith(".xml"):
                    if "cvr" in ibase or "castvote" in ibase:
                        has_cvr = True
                    else:
                        try:
                            head_s = decode_text_bytes(
                                read_zip_member_head_bytes(
                                    nzf, iname, max_lines=25, line_limit=8192
                                )
                            )
                            if any(tok in head_s for tok in _CVR_XML_MARKERS):
                                has_cvr = True
                        except Exception:
                            pass
                elif any(ibase_nc.endswith(pe) for pe in PREFLIB_EXTS) or ibase.endswith(".cvr"):
                    has_cvr = True
                elif (
                    any(ibase.endswith(te) for te in TABULAR_EXTS)
                    or any(ibase.endswith(ce) for ce in COMPRESSED_TABULAR_SUFFIXES)
                    or ibase.endswith(".txt")
                ) and delim_peeks < 5:
                    if not ibase.endswith((".xlsx", ".xls")):
                        delim_peeks += 1
                        try:
                            txt = decode_text_bytes(read_zip_member_head_bytes(nzf, iname))
                            if _text_sample_looks_cvr(txt) and not is_non_cvr_summary_or_log_csv(
                                txt.splitlines(keepends=True)
                            ):
                                has_cvr = True
                        except Exception:
                            pass
                if has_cvr and has_manifest:
                    break
    except Exception:
        return False, False
    return has_cvr, has_manifest


def inspect_and_classify_zip(zip_path: Path, *, r2_key: str) -> dict[str, Any]:
    """Inspect a ZIP archive cleanly and classify it into one canonical Wave 4A route.

    Returns one of: ``cvr_zip``, ``shapefile_zip``, ``census_cd_pl_zip``,
    ``non_cvr_summary_zip``, ``pdf_bundle_zip``, ``tabular_zip``, ``json_zip``,
    or ``other_unparsed``.
    """
    low_key = (r2_key or "").lower()
    with open_zip_or_zip_gz(zip_path) as eff_zip_path, zipfile.ZipFile(eff_zip_path, "r") as zf:
        clean_members = [m for m in zf.namelist() if not is_macos_junk_member(m)]
        pii_member_hits = detect_pii_zip_members(clean_members)

        ext_counts: Counter[str] = Counter()
        shp_members: list[str] = []
        dbf_members: list[str] = []
        gpkg_members: list[str] = []
        kml_members: list[str] = []
        census_cd_members: list[str] = []
        census_segment_members: list[str] = []
        pdf_members: list[str] = []
        tabular_members: list[str] = []
        json_members: list[str] = []
        geojson_members: list[str] = []
        xml_members: list[str] = []
        preflib_members: list[str] = []
        cvr_members: list[str] = []
        nested_zip_members: list[str] = []
        has_dominion_manifest = False

        for name in clean_members:
            low = name.lower()
            base = low.rsplit("/", 1)[-1]
            base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
            ext = ("." + base.rsplit(".", 1)[1]) if "." in base else ""
            ext_counts[ext] += 1

            if _CENSUS_CD_GEO_RE.search(base):
                census_cd_members.append(name)
            elif _CENSUS_CD_SEGMENT_RE.search(base):
                census_segment_members.append(name)
            if base.endswith(".shp"):
                shp_members.append(name)
            elif base.endswith(".dbf"):
                dbf_members.append(name)
            elif base_no_comp.endswith(".gpkg"):
                gpkg_members.append(name)
            elif base_no_comp.endswith(".kml"):
                kml_members.append(name)
            elif base.endswith(".pdf"):
                pdf_members.append(name)
            elif base_no_comp.endswith(".geojson"):
                geojson_members.append(name)
            elif base_no_comp.endswith((".json", ".jsonl", ".ndjson")):
                json_members.append(name)
                if base in _DOMINION_MANIFEST_BASENAMES:
                    has_dominion_manifest = True
                if "cvrexport" in base or "cvr" in base:
                    cvr_members.append(name)
            elif base_no_comp.endswith(".xml"):
                xml_members.append(name)
                if "cvr" in base or "castvote" in base:
                    cvr_members.append(name)
            elif any(base_no_comp.endswith(pe) for pe in PREFLIB_EXTS) or base.endswith(".cvr"):
                preflib_members.append(name)
                cvr_members.append(name)
            elif any(base.endswith(te) for te in TABULAR_EXTS) or any(
                base.endswith(ce) for ce in COMPRESSED_TABULAR_SUFFIXES
            ):
                tabular_members.append(name)
                if "cvrexport" in base or "_cvr" in base or base.startswith("cvr"):
                    cvr_members.append(name)
            elif base_no_comp.endswith(".lst"):
                if not _is_el155_non_ballot_log_name(name):
                    try:
                        raw_lst_head = read_zip_member_head_bytes(zf, name, max_lines=40)
                        if is_ivotronic_el155_text(decode_text_bytes(raw_lst_head)):
                            cvr_members.append(name)
                    except Exception:
                        pass
            elif base.endswith(".txt"):
                if not _is_el155_non_ballot_log_name(name):
                    try:
                        raw_txt_head = read_zip_member_head_bytes(zf, name, max_lines=40)
                        if is_ivotronic_el155_text(decode_text_bytes(raw_txt_head)):
                            cvr_members.append(name)
                            continue
                    except Exception:
                        pass
                if _zip_txt_member_looks_tabular(zf, name):
                    tabular_members.append(name)
            elif base.endswith((".zip", ".zip.gz")):
                nested_zip_members.append(name)
            elif not _is_non_tabular_member_name(name, base, base_no_comp, ext):
                # Truncated POSIX 100-char names / unknown exts: sniff magic bytes (incl. gz/bz2).
                mfmt = _sniff_unknown_member_magic_format(zf, name)
                if mfmt in ("parquet", "xlsx", "xls", "text"):
                    tabular_members.append(name)
                elif mfmt == "geojson":
                    geojson_members.append(name)
                elif mfmt == "json":
                    json_members.append(name)
                elif mfmt == "pdf":
                    pdf_members.append(name)

        # Peek up to 5 delimited tabular members (including filename-matched cvr_members!)
        # so non-CVR summaries/ENR/GEMS/adjudication logs/RLA sheets are dropped from cvr_members.
        peeked_tab = 0
        summary_tab_hits = 0
        summary_name_hits: set[str] = set()
        summary_peek_hits: set[str] = set()
        confirmed_tab_cvr: list[str] = []
        cvr_set = set(cvr_members)
        for name in tabular_members:
            if _is_non_cvr_summary_member(name):
                summary_name_hits.add(name)
                cvr_set.discard(name)
                continue
            if peeked_tab >= 5:
                continue
            low = name.lower()
            if low.endswith((".xlsx", ".xls")):
                continue
            peeked_tab += 1
            try:
                raw_head = read_zip_member_head_bytes(zf, name)
                txt = decode_text_bytes(raw_head)
                if is_non_cvr_summary_or_log_csv(txt.splitlines(keepends=True)):
                    summary_tab_hits += 1
                    summary_peek_hits.add(name)
                    cvr_set.discard(name)
                    continue
                if _text_sample_looks_cvr(txt):
                    confirmed_tab_cvr.append(name)
                    cvr_set.add(name)
            except Exception:
                continue
        cvr_members = [m for m in cvr_members if m in cvr_set] + [
            m for m in confirmed_tab_cvr if m not in cvr_members
        ]
        summary_tab_set = summary_name_hits | summary_peek_hits
        all_tab_are_summary_by_name = bool(tabular_members) and (
            len(summary_name_hits) == len(tabular_members)
        )
        all_tab_are_summary = bool(tabular_members) and len(summary_tab_set) == len(tabular_members)
        all_peeked_are_summary = all_tab_are_summary or (
            peeked_tab > 0 and summary_tab_hits == peeked_tab and not confirmed_tab_cvr
        )
        # Drop filename-matched CVR candidates if every peeked tabular member is a summary/GEMS.
        if all_peeked_are_summary:
            cvr_members = []

        # Peek up to 3 JSON / XML members for Dominion JSON or Hart/NIST XML CVRs.
        for name in json_members[:3]:
            if name in cvr_members or "manifest" in name.lower():
                continue
            try:
                with zf.open(name, "r") as fh:
                    head_b = fh.read(8192)
                head_s = head_b.decode("utf-8-sig", errors="replace")
                if any(
                    tok in head_s
                    for tok in (
                        '"Sessions"',
                        '"CastVoteRecords"',
                        '"PrecinctPortionId"',
                        '"ballotInternalUuid"',
                    )
                ):
                    cvr_members.append(name)
                elif '"FeatureCollection"' in head_s and name not in geojson_members:
                    geojson_members.append(name)
            except Exception:
                continue

        for name in xml_members[:3]:
            if name in cvr_members:
                continue
            try:
                with zf.open(name, "r") as fh:
                    head_s = fh.read(8192).decode("utf-8-sig", errors="replace")
                if any(tok in head_s for tok in _CVR_XML_MARKERS):
                    cvr_members.append(name)
            except Exception:
                continue

        if nested_zip_members:
            nested_has_cvr = False
            nested_has_manifest = False
            max_nested_bytes = 200 * 1024 * 1024
            for nname in nested_zip_members[:6]:
                try:
                    info = zf.getinfo(nname)
                    if info.file_size > max_nested_bytes:
                        continue
                    with zf.open(nname, "r") as nfh:
                        raw_nested = nfh.read(max_nested_bytes + 1)
                    if len(raw_nested) > max_nested_bytes:
                        continue
                    ncvr, nman = _nested_zip_looks_like_cvr(raw_nested)
                    if nman:
                        nested_has_manifest = True
                        has_dominion_manifest = True
                    if ncvr:
                        nested_has_cvr = True
                    if nested_has_cvr and nested_has_manifest:
                        break
                except Exception:
                    continue
            if nested_has_cvr or (nested_has_manifest and not tabular_members):
                cvr_members.extend(nested_zip_members)

    is_cvr_key = any(tok in low_key for tok in _CVR_PATH_MARKERS) and not any(
        tok in low_key.rsplit("/", 1)[-1] for tok in ("guide", "readme", "codebook")
    )
    has_cvr_payload = bool(
        cvr_members
        or preflib_members
        or (has_dominion_manifest and (json_members or xml_members))
        or (
            is_cvr_key
            and not all_peeked_are_summary
            and (tabular_members or json_members or xml_members or preflib_members)
        )
    )

    selected_members: list[str] = []
    if census_cd_members:
        kind = "census_cd_pl_zip"
        selected_members = sorted(census_cd_members)
    elif (shp_members and dbf_members) or gpkg_members or kml_members:
        kind = "shapefile_zip"
        selected_members = sorted(shp_members or gpkg_members or kml_members)
    elif has_cvr_payload and (
        bool(preflib_members)
        or is_cvr_key
        or has_dominion_manifest
        or (tabular_members and len(cvr_members) >= len(tabular_members))
        or (not tabular_members and bool(cvr_members))
    ):
        kind = "cvr_zip"
        selected_members = sorted(
            set(cvr_members or preflib_members or tabular_members or json_members or xml_members)
        )
    elif json_members and (
        len(json_members) >= 10 and len(json_members) > 5 * len(tabular_members)
    ):
        kind = "json_zip"
        selected_members = sorted(geojson_members or json_members)
    elif (
        is_cvr_key
        and not has_cvr_payload
        and (all_tab_are_summary_by_name or (bool(summary_name_hits) and all_tab_are_summary))
        and not geojson_members
        and not json_members
        and not xml_members
    ):
        kind = "non_cvr_summary_zip"
        selected_members = sorted(summary_tab_set)
    elif tabular_members:
        kind = "tabular_zip"
        selected_members = sorted(tabular_members)
    elif geojson_members or json_members:
        kind = "json_zip"
        selected_members = sorted(geojson_members or json_members)
    elif pdf_members:
        kind = "pdf_bundle_zip"
        selected_members = sorted(pdf_members)
    else:
        kind = "other_unparsed"

    return {
        "kind": kind,
        "r2_key": r2_key,
        "member_count": len(clean_members),
        "members": clean_members[:200],
        "pii_member_hits": pii_member_hits,
        "selected_members": selected_members,
        "census_segment_members": sorted(census_segment_members),
        "census_all_members": sorted(census_cd_members) + sorted(census_segment_members),
        "cvr_members": sorted(set(cvr_members)),
        "tabular_members": sorted(tabular_members),
        "pdf_members": sorted(pdf_members),
        "shp_members": sorted(shp_members),
        "gpkg_members": sorted(gpkg_members),
        "json_members": sorted(json_members),
        "geojson_members": sorted(geojson_members),
        "preflib_members": sorted(preflib_members),
        "ext_counts": dict(ext_counts),
    }


def _dedupe_norm_cols(raw_cols: Sequence[Any]) -> list[str]:
    seen: Counter[str] = Counter()
    out: list[str] = []
    for idx, col in enumerate(raw_cols):
        base = normalize_col_name(str(col)) or f"col_{idx}"
        seen[base] += 1
        out.append(base if seen[base] == 1 else f"{base}_{seen[base]}")
    return out


def _prepare_clean_tabular_df(
    df: pd.DataFrame,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_member: str = "",
    row_source_members: Sequence[str] | None = None,
) -> tuple[pd.DataFrame | None, int, str]:
    """Apply all P0 tabular guards (no CVRs, no PII, no corrupted headers, strip subtotals).

    Returns ``(clean_df_or_None, subtotals_dropped, block_reason)``.
    ``block_reason == "route_to_cvr"`` signals the caller to aggregate as CVR instead.
    """
    if df.empty:
        return None, 0, "empty_table"

    raw_cols = [str(c) for c in df.columns]
    if any("\ufffd" in c or "\x00" in c for c in raw_cols):
        return None, 0, "corrupted_utf_header"

    clean = df.copy()
    clean.columns = _dedupe_norm_cols(raw_cols)
    for col in clean.columns:
        if pd.api.types.is_object_dtype(clean[col]) or pd.api.types.is_string_dtype(clean[col]):
            clean[col] = clean[col].map(lambda v: "" if pd.isna(v) else str(v))

    pii_hits = detect_pii_columns(list(clean.columns), entity_grain="voter_aggregate")
    if pii_hits:
        return None, 0, f"pii_col_gate:{','.join(pii_hits[:3])}"
    pii_policy = classify_pii_columns(
        list(clean.columns),
        r2_key=source_r2_key,
        allowlist_key=source_member or None,
        enforce_license_gate=False,
    )
    if not pii_policy.get("admissible"):
        blocked_cols = list(pii_policy.get("real_pii_cols") or [])
        tag = ",".join(blocked_cols[:3]) if blocked_cols else str(pii_policy.get("reason") or "")
        return None, 0, f"pii_col_gate:{tag}"
    try:
        assert_entity_grain_pii_clean(
            clean,
            entity_grain="voter_aggregate",
            context=f"{source_r2_key}:{source_member}",
        )
    except ValueError:
        return None, 0, "pii_entity_grain_gate"

    if _dataframe_has_ssn_values(clean):
        return None, 0, "pii_ssn_value_gate"

    if is_ballot_level_cvr_dataframe(clean):
        return None, 0, "route_to_cvr"

    clean, dropped_n = drop_subtotal_rows(clean)
    if clean.empty:
        return None, dropped_n, "only_subtotal_rows"

    kept_idx = list(clean.index)
    clean = clean.reset_index(drop=True)
    prov: dict[str, Any] = {
        "_source_r2_key": [source_r2_key] * len(clean),
        "_source_sha256": [source_sha256] * len(clean),
    }
    if row_source_members is not None and len(row_source_members) == len(df):
        prov["_source_member"] = [row_source_members[i] for i in kept_idx]
    elif source_member:
        prov["_source_member"] = [source_member] * len(clean)
    clean = pd.concat([clean, pd.DataFrame(prov)], axis=1)
    return clean, dropped_n, ""


def _parse_delimited_strict(
    text: str,
    *,
    sep: str,
    skiprows: int = 0,
    has_header: bool = True,
    bad_rows_allowed: int = 0,
) -> tuple[pd.DataFrame, int]:
    """Parse delimited text strictly in a single pass, failing closed on excess ragged rows.

    When ``bad_rows_allowed == 0``, delegates directly to
    ``pandas.read_csv(..., on_bad_lines="error")`` in a single pass. When
    ``bad_rows_allowed > 0``, parses in a single ``csv.reader`` pass and counts ragged rows up
    to the allowed limit.
    """
    if bad_rows_allowed == 0:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", pd.errors.ParserWarning)
                df = pd.read_csv(
                    io.StringIO(text),
                    sep=sep,
                    header=0 if has_header else None,
                    skiprows=skiprows,
                    dtype=str,
                    keep_default_na=False,
                    index_col=False,
                    on_bad_lines="error",
                )
        except pd.errors.EmptyDataError:
            return pd.DataFrame(), 0
        except (pd.errors.ParserError, pd.errors.ParserWarning) as exc:
            raise ValueError(f"csv_bad_rows_exceeded:parser_error:{exc}") from exc
        if not has_header and len(df.columns) > 0:
            df.columns = [f"col_{i}" for i in range(len(df.columns))]
        df.attrs["bad_rows"] = 0
        return df, 0

    reader = csv.reader(io.StringIO(text), delimiter=sep)
    cols: list[str] | None = None
    expected_width = 0
    data: list[list[str]] = []
    bad_rows = 0
    for row_idx, row in enumerate(reader):
        if row_idx < skiprows:
            continue
        if not row or (len(row) == 1 and not row[0].strip()):
            continue
        if cols is None:
            expected_width = len(row)
            if has_header:
                cols = row
                continue
            cols = [f"col_{i}" for i in range(expected_width)]
            data.append(row)
            continue
        if len(row) != expected_width:
            bad_rows += 1
            if bad_rows > bad_rows_allowed:
                raise ValueError(
                    f"csv_bad_rows_exceeded:{bad_rows}>{bad_rows_allowed}:"
                    f"expected_cols={expected_width}:got_cols={len(row)}"
                )
            continue
        data.append(row)

    if cols is None:
        return pd.DataFrame(), 0
    df = pd.DataFrame(data, columns=cols, dtype=str)
    df.attrs["bad_rows"] = bad_rows
    return df, bad_rows


def _read_delimited_text_to_df(
    text: str,
    *,
    is_census_geo: bool = False,
    bad_rows_allowed: int = 0,
) -> pd.DataFrame:
    """Parse decoded delimited/fixed-width text (or headerless pipe-delimited Census geo2020)."""
    stripped = text.lstrip()
    if not stripped or _looks_like_non_tabular_text_header(stripped):
        raise ValueError("non_tabular_prose_or_html")

    if is_census_geo:
        first_line = stripped.splitlines()[0]
        delim = "|" if "|" in first_line else ","
        first_cells = next(csv.reader([first_line], delimiter=delim))
        has_header = bool(first_cells and first_cells[0].strip().upper() == "FILEID")
        df, bad_rows = _parse_delimited_strict(
            text,
            sep=delim,
            skiprows=0,
            has_header=has_header,
            bad_rows_allowed=bad_rows_allowed,
        )
        if not has_header:
            col_names = [
                _CENSUS_GEO2020_HEAD_COLS[i]
                if i < len(_CENSUS_GEO2020_HEAD_COLS)
                else f"geo_col_{i}"
                for i in range(len(df.columns))
            ]
            df.columns = col_names
        df.attrs["bad_rows"] = bad_rows
        return df

    delim, hdr_idx, hdr_span, _, vendor = sniff_csv_header_and_dialect(text[:16_384])
    if hdr_span >= 3 or vendor in ("dominion_csv_4row", "ess_cvr_csv", "dominion_csv_flat"):
        raise ValueError("route_to_cvr")

    eff_delim = delim or ","
    sample_lines = [ln for ln in text[:16_384].splitlines() if ln.strip()]
    # Check fixed-width text when delimiter sniffing found a single column or inconsistent commas.
    if sample_lines:
        try:
            row0 = next(csv.reader([sample_lines[0]], delimiter=eff_delim))
            row1 = (
                next(csv.reader([sample_lines[1]], delimiter=eff_delim))
                if len(sample_lines) >= 2
                else None
            )
        except csv.Error:
            row0, row1 = [], None
        if len(row0) <= 1:
            fw_cols = detect_fixed_width_colspecs(sample_lines)
            if len(fw_cols) >= 2:
                return _read_fixed_width_text_to_df(text, fw_cols)
        if (hdr_span == 0) or (row0 and is_headerless_first_row(row0, row1)):
            df, bad_rows = _parse_delimited_strict(
                text,
                sep=eff_delim,
                skiprows=0,
                has_header=False,
                bad_rows_allowed=bad_rows_allowed,
            )
            df.attrs["bad_rows"] = bad_rows
            return df

    df, bad_rows = _parse_delimited_strict(
        text,
        sep=eff_delim,
        skiprows=max(int(hdr_idx), 0),
        has_header=True,
        bad_rows_allowed=bad_rows_allowed,
    )
    df.attrs["bad_rows"] = bad_rows
    return df


def _infer_census_congress_vintage(source_r2_key: str, member_name: str = "") -> str:
    """Infer Census PL/CD vintage string (e.g. ``cd119``, ``cd118``, ``pl94_171``)."""
    for candidate in (member_name, source_r2_key):
        m = _CENSUS_CONGRESS_RE.search(candidate or "")
        if not m:
            continue
        tok = m.group(1).lower()
        if tok == "pl":
            return "pl94_171"
        num = m.group(2)
        if num and len(num) == 2:
            return f"cd1{num}"
        return tok
    return ""


_CP1252_UNDEFINED_BYTES: tuple[bytes, ...] = (
    b"\x81",
    b"\x8d",
    b"\x8f",
    b"\x90",
    b"\x9d",
)


def _has_undefined_cp1252_byte(chunk: bytes) -> bool:
    return any(tok in chunk for tok in _CP1252_UNDEFINED_BYTES)


def _detect_census_member_encoding(path: Path, *, chunk_size: int = 1 << 20) -> str:
    """Detect DuckDB ``read_csv`` encoding for a Census delimited member in O(1) RAM.

    Streams ``chunk_size`` byte chunks through a strict incremental UTF-8 decoder while
    checking for the 5 byte values undefined in Windows-1252 (``0x81, 0x8d, 0x8f, 0x90,
    0x9d``). DuckDB 2.x's ``latin-1`` rejects ``0x80..0x9F`` whereas ``cp1252`` accepts
    all 27 defined CP1252 characters (e.g. ``0x92`` ``’``, ``0x96`` ``–``) plus
    ``0xA0..0xFF``, and ``iso-8859-1`` accepts all 256 byte values.

    Returns ``"utf-8"`` when the entire file decodes strictly as UTF-8, ``"iso-8859-1"``
    when non-UTF-8 and any undefined CP1252 byte appears, else ``"cp1252"``.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    utf8_ok = True
    saw_undef_cp1252 = False
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            if not saw_undef_cp1252 and _has_undefined_cp1252_byte(chunk):
                saw_undef_cp1252 = True
            if utf8_ok:
                try:
                    decoder.decode(chunk, final=False)
                except UnicodeDecodeError:
                    utf8_ok = False
            if not utf8_ok and saw_undef_cp1252:
                return "iso-8859-1"
        if utf8_ok:
            try:
                decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                utf8_ok = False
    if utf8_ok:
        return "utf-8"
    return "iso-8859-1" if saw_undef_cp1252 else "cp1252"


def census_segment_column_names(
    n_cols: int,
    *,
    is_geo: bool,
    segment_id: str = "",
) -> list[str]:
    """Return official Census column names for 97-col geo2020 or seg00001..00044 files."""
    if n_cols <= 0:
        return []
    if is_geo:
        return list(_CENSUS_2020_GEO_COLS) if n_cols == len(_CENSUS_2020_GEO_COLS) else []
    digits = re.sub(r"\D+", "", segment_id or "")
    seg_tag = f"seg{int(digits):02d}" if digits else "seg"
    return [
        (
            _CENSUS_2020_SEG_KEY_COLS[i]
            if i < len(_CENSUS_2020_SEG_KEY_COLS)
            else f"{seg_tag}_c{i:03d}"
        )
        for i in range(n_cols)
    ]


def _build_census_varchar_types(
    member_path: Path,
    *,
    is_geo: bool,
    segment_id: str = "",
    delim: str = "|",
    sample_lines: int = 1000,
) -> tuple[int, dict[str, str], bool, list[str]]:
    """Build explicit DuckDB names and type map for headerless Census CD/PL pipe-delimited members.

    - For ``is_geo=True`` and ``n_cols == 97``: assigns official ``_CENSUS_2020_GEO_COLS`` names
      and types ALL 97 columns — ``VARCHAR`` on every FIPS/code/text column (preventing
      ``"ZZ"``/``"ZZZZZZ"`` crashes and leading-zero stripping) and numeric types on the 6
      numeric columns (``AREALAND``, ``AREAWATR``, ``POP100``, ``HU100`` -> ``BIGINT``;
      ``INTPTLAT``, ``INTPTLON`` -> ``DOUBLE``).
    - For ``is_geo=True`` and ``n_cols != 97``: signals ``use_all_varchar=True`` fallback.
    - For ``is_geo=False`` (segments ``00001..00044``): assigns ``FILEID, STUSAB, CHARITER,
      CIFSN, LOGRECNO`` (forced ``VARCHAR``) plus ``seg{NN}_c{i:03d}`` for measure columns.
    """
    n_cols = 0
    with member_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        for line_idx, raw_line in enumerate(fh):
            if line_idx >= sample_lines:
                break
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            n_cols = len(line.split(delim))
            break

    if n_cols == 0:
        return 0, {}, False, []

    names = census_segment_column_names(n_cols, is_geo=is_geo, segment_id=segment_id)
    if is_geo:
        if not names:
            return n_cols, {}, True, []
        types_map = {
            names[i]: _CENSUS_2020_GEO_NUMERIC_TYPES.get(i, "VARCHAR") for i in range(n_cols)
        }
        return n_cols, types_map, False, names

    types_map = {names[i]: "VARCHAR" for i in range(min(5, n_cols))}
    return n_cols, types_map, False, names


def stream_census_cd_pl_zip_duckdb(
    zip_path: Path,
    *,
    out_dir: Path,
    source_r2_key: str,
    source_sha256: str = "",
    delim: str = "|",
    sample_size: int = -1,
    memory_limit: str = "1GB",
    threads: int = 2,
    max_temp_directory_size: str = "10GB",
    compression_level: int = 3,
) -> dict[str, Any]:
    """Stream ALL Census CD118/CD119/PL members (geo2020 + 00001..00044) via bounded DuckDB.

    Processes strictly **1 state archive x 1 segment member at a time**: extracts one member
    to a scratch temp directory, runs DuckDB ``read_csv(..., delim='|', header=false,
    sample_size=-1, nullstr=['', '.', '-'], types=...)`` (explicit 97-col geo2020 schema or
    ``all_varchar=true`` fallback when col count differs) into a ZSTD-3 Parquet, and immediately
    unlinks the extracted member and DuckDB spill directory before moving to the next segment.
    """
    import duckdb

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    emitted: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    zip_congress_vintage = _infer_census_congress_vintage(source_r2_key)

    with open_zip_or_zip_gz(zip_path) as eff_zip_path, zipfile.ZipFile(eff_zip_path, "r") as zf:
        all_clean = [m for m in zf.namelist() if not is_macos_junk_member(m)]
        zip_pii = detect_pii_zip_members(all_clean)
        if zip_pii:
            raise ValueError(f"pii_zip_members_blocked:{','.join(zip_pii[:3])}")

        geo_members: list[str] = []
        seg_members: list[str] = []
        for name in all_clean:
            base = name.rsplit("/", 1)[-1].lower()
            if _CENSUS_CD_GEO_RE.search(base):
                geo_members.append(name)
            elif _CENSUS_CD_SEGMENT_RE.search(base):
                seg_members.append(name)
        targets = sorted(geo_members) + sorted(seg_members)

        for member_name in targets:
            base = member_name.rsplit("/", 1)[-1]
            is_geo = bool(_CENSUS_CD_GEO_RE.search(base.lower()))
            seg_match = _CENSUS_CD_SEGMENT_RE.search(base.lower())
            seg_id = "geo2020" if is_geo else (f"seg{seg_match.group(1)}" if seg_match else base)
            congress_vintage = (
                _infer_census_congress_vintage(source_r2_key, base) or zip_congress_vintage
            )
            extra_meta = {
                "census_vintage": "2020",
                "congress_vintage": congress_vintage,
                "has_das_noise": True,
            }
            safe_stem = re.sub(r"[^A-Za-z0-9._\-]+", "_", base)
            out_pq = out_dir / f"{safe_stem}.parquet"

            member_td = Path(tempfile.mkdtemp(prefix="census_seg_"))
            spill_dir = member_td / "spill"
            spill_dir.mkdir(parents=True, exist_ok=True)
            tmp_member: Path | None = None
            con = None
            try:
                info = zf.getinfo(member_name)
                raw_uncompressed = int(info.file_size)
                with zf.open(member_name, "r") as zfh:
                    tmp_member = _write_stream_to_safe_path(zfh, member_td, member_name)

                n_cols, types_map, use_all_varchar, col_names = _build_census_varchar_types(
                    tmp_member, is_geo=is_geo, segment_id=seg_id, delim=delim
                )
                if n_cols == 0:
                    skipped.append({"member": member_name, "reason": "empty_member"})
                    continue

                con = duckdb.connect(":memory:")
                con.execute(
                    f"SET memory_limit = {_sql_quote(memory_limit)};\n"
                    f"SET threads = {int(threads)};\n"
                    f"SET max_temp_directory_size = {_sql_quote(max_temp_directory_size)};\n"
                    f"SET temp_directory = {_sql_quote(str(spill_dir.resolve()))};\n"
                    "SET preserve_insertion_order = false;\n"
                )
                src_sql = _sql_quote(str(tmp_member.resolve()))
                dst_sql = _sql_quote(str(out_pq.resolve()))
                enc = _detect_census_member_encoding(tmp_member)
                if use_all_varchar:
                    csv_opts = (
                        f"    delim={_sql_quote(delim)},\n"
                        "    header=false,\n"
                        "    quote='',\n"
                        "    escape='',\n"
                        "    all_varchar=true,\n"
                        f"    sample_size={int(sample_size)},\n"
                        f"    encoding={_sql_quote(enc)},\n"
                        "    nullstr=['', '.', '-']\n"
                    )
                else:
                    names_sql = "[" + ", ".join(_sql_quote(c) for c in col_names) + "]"
                    types_sql = (
                        "{"
                        + ", ".join(
                            f"{_sql_quote(col)}: {_sql_quote(typ)}"
                            for col, typ in types_map.items()
                        )
                        + "}"
                    )
                    csv_opts = (
                        f"    delim={_sql_quote(delim)},\n"
                        "    header=false,\n"
                        "    quote='',\n"
                        "    escape='',\n"
                        "    auto_detect=true,\n"
                        f"    sample_size={int(sample_size)},\n"
                        f"    encoding={_sql_quote(enc)},\n"
                        "    nullstr=['', '.', '-'],\n"
                        f"    names={names_sql},\n"
                        f"    types={types_sql}\n"
                    )
                con.execute(
                    f"COPY (\n"
                    f"  SELECT * FROM read_csv(\n"
                    f"    {src_sql},\n"
                    f"{csv_opts}"
                    f"  )\n"
                    f") TO {dst_sql} (\n"
                    f"  FORMAT PARQUET,\n"
                    f"  COMPRESSION ZSTD,\n"
                    f"  COMPRESSION_LEVEL {int(compression_level)}\n"
                    f");\n"
                )
                desc = con.execute(f"DESCRIBE SELECT * FROM read_parquet({dst_sql})").fetchall()
                row_count = int(
                    con.execute(f"SELECT COUNT(*) FROM read_parquet({dst_sql})").fetchone()[0]
                )
                col_types = [(str(r[0]), str(r[1])) for r in desc]
                type_hist = dict(Counter(t for _, t in col_types))
                schema_sig = hashlib.sha256(
                    "|".join(f"{c}:{t}" for c, t in col_types).encode("utf-8")
                ).hexdigest()[:16]
                emitted.append(
                    {
                        "member": member_name,
                        "segment_id": seg_id,
                        "is_geo": is_geo,
                        "parquet_path": str(out_pq),
                        "row_count": row_count,
                        "col_count": len(col_types),
                        "size_bytes": int(out_pq.stat().st_size),
                        "raw_uncompressed_bytes": raw_uncompressed,
                        "schema_sig": schema_sig,
                        "types_histogram": type_hist,
                        "forced_varchar_cols": len(col_types)
                        if use_all_varchar
                        else sum(1 for t in types_map.values() if t == "VARCHAR"),
                        "all_varchar_fallback": use_all_varchar,
                        "detected_encoding": enc,
                        "census_vintage": "2020",
                        "congress_vintage": congress_vintage,
                        "has_das_noise": True,
                        "extra_meta": extra_meta,
                    }
                )
            except Exception as exc:
                out_pq.unlink(missing_ok=True)
                skipped.append(
                    {
                        "member": member_name,
                        "reason": sanitize_preview_text(str(exc))[:180],
                    }
                )
            finally:
                if con is not None:
                    con.close()
                if tmp_member is not None:
                    tmp_member.unlink(missing_ok=True)
                shutil.rmtree(member_td, ignore_errors=True)

    return {
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
        "census_vintage": "2020",
        "congress_vintage": zip_congress_vintage,
        "has_das_noise": True,
        "extra_meta": {
            "census_vintage": "2020",
            "congress_vintage": zip_congress_vintage,
            "has_das_noise": True,
        },
        "archive_members_total": len(targets),
        "archive_members_ingested": len(emitted),
        "archive_members_skipped": len(skipped),
        "skipped_members": skipped,
        "member_conservation_ok": len(emitted) == len(targets) and len(skipped) == 0,
        "outputs": emitted,
    }


def unpack_bz2_tabular_or_cvr(
    bz2_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    source_trust: str = "official_or_primary",
) -> tuple[str, pd.DataFrame, int, str]:
    """Unpack a ``.csv.bz2``/``.tsv.bz2``/``.bz2`` file safely into ``tabular`` or ``cvr``.

    Returns ``(target_family, dataframe, subtotals_dropped, skip_reason)`` where
    ``target_family`` is ``"tabular"``, ``"cvr_canonical"``, or ``"skipped"``.
    """
    with bz2.open(bz2_path, "rb") as fh:
        head_raw = fh.read(65_536)
    if not head_raw.strip():
        return "skipped", pd.DataFrame(), 0, "empty_bz2"
    try:
        head_txt = decode_text_bytes(head_raw)
    except ValueError as exc:
        return "skipped", pd.DataFrame(), 0, str(exc)

    pii_hits = _text_sample_pii_columns(head_txt)
    if pii_hits:
        return "skipped", pd.DataFrame(), 0, f"pii_col_gate:{','.join(pii_hits[:3])}"

    if _text_sample_looks_cvr(head_txt):
        cvr_df = parse_cvr_path(
            bz2_path,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            state_abbr=state_abbr,
            source_trust=source_trust,
        )
        if cvr_df.empty:
            return "skipped", pd.DataFrame(), 0, "empty_cvr"
        return "cvr_canonical", cvr_df, 0, ""

    with bz2.open(bz2_path, "rb") as fh:
        full_raw = fh.read()
    text = decode_text_bytes(full_raw)
    try:
        df = _read_delimited_text_to_df(text)
    except ValueError as exc:
        if str(exc) == "route_to_cvr":
            cvr_df = parse_cvr_path(
                bz2_path,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                state_abbr=state_abbr,
                source_trust=source_trust,
            )
            if cvr_df.empty:
                return "skipped", pd.DataFrame(), 0, "empty_cvr"
            return "cvr_canonical", cvr_df, 0, ""
        return "skipped", pd.DataFrame(), 0, str(exc)

    clean, dropped_n, reason = _prepare_clean_tabular_df(
        df,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
    )
    if reason == "route_to_cvr":
        cvr_df = parse_cvr_path(
            bz2_path,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            state_abbr=state_abbr,
            source_trust=source_trust,
        )
        if cvr_df.empty:
            return "skipped", pd.DataFrame(), 0, "empty_cvr"
        return "cvr_canonical", cvr_df, 0, ""
    if clean is None:
        return "skipped", pd.DataFrame(), dropped_n, reason
    return "tabular", clean, dropped_n, ""


def unpack_tabular_zip(
    zip_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    source_trust: str = "official_or_primary",
    members: Sequence[str] | None = None,
    is_census_geo: bool = False,
    bad_rows_allowed: int = 0,
) -> dict[str, Any]:
    """Unpack tabular members from a ZIP, failing closed on PII/bad rows and rerouting CVRs.

    Supports ``.csv``, ``.tsv``, ``.xlsx``, ``.xls``, ``.parquet``, fixed-width ``.txt``, and
    truncated POSIX 100-char member names detected via magic bytes. Returns ``tabular_df``,
    ``cvr_df``, ``subtotals_dropped``, ``bad_rows``, ``pii_blocked_members``,
    ``cvr_rerouted_members``, ``skipped_members``, and ``conservation``.
    """
    tabular_frames: list[pd.DataFrame] = []
    cvr_frames: list[pd.DataFrame] = []
    subtotals_dropped = 0
    bad_rows_total = 0
    pii_blocked: list[str] = []
    cvr_rerouted: list[str] = []
    skipped_members: list[dict[str, str]] = []
    members_total = 0
    members_ingested = 0

    with (
        open_zip_or_zip_gz(zip_path) as eff_zip_path,
        zipfile.ZipFile(eff_zip_path, "r") as zf,
        tempfile.TemporaryDirectory(prefix="tab_zip_mem_") as td,
    ):
        td_root = Path(td)
        all_clean = [m for m in zf.namelist() if not is_macos_junk_member(m)]
        zip_pii = detect_pii_zip_members(all_clean)
        if zip_pii:
            raise ValueError(f"pii_zip_members_blocked:{','.join(zip_pii[:3])}")

        targets = list(members) if members is not None else all_clean
        for name in targets:
            if is_macos_junk_member(name):
                continue
            _validate_archive_member_path(td_root, name)
            low = name.lower()
            base = low.rsplit("/", 1)[-1]
            ext = ("." + base.rsplit(".", 1)[1]) if "." in base else ""
            magic_fmt = ""
            if not is_census_geo:
                if (
                    base.endswith(".txt")
                    and not is_acs_20191_seq0178_member(name)
                    and not _zip_txt_member_looks_tabular(zf, name)
                ):
                    continue
                known_ext = (
                    any(base.endswith(e) for e in TABULAR_EXTS)
                    or any(base.endswith(e) for e in COMPRESSED_TABULAR_SUFFIXES)
                    or base.endswith(".txt")
                )
                if not known_ext:
                    # POSIX 100-char truncated names (incl. early dots or extensionless):
                    # skip dotfiles/dirs, non-tabular exts (incl. gz/bz2), & non-delimited text.
                    base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
                    if _is_non_tabular_member_name(name, base, base_no_comp, ext):
                        continue
                    magic_fmt = _sniff_unknown_member_magic_format(zf, name)
                    if magic_fmt not in ("parquet", "xlsx", "xls", "text"):
                        continue
            members_total += 1

            tmp_member: Path | None = None
            try:
                with zf.open(name, "r") as zfh:
                    tmp_member = _write_stream_to_safe_path(zfh, td_root, name)

                if not magic_fmt:
                    with tmp_member.open("rb") as mfh:
                        head_b = mfh.read(32_768)
                    magic_fmt = sniff_member_format_by_magic(head_b, member_name=name)
                    if magic_fmt in ("gzip", "bz2"):
                        magic_fmt = _peek_compressed_member_format(
                            head_b, magic_fmt, member_name=name
                        )

                if base.endswith(".parquet") or magic_fmt == "parquet":
                    pq_df = pd.read_parquet(tmp_member)
                    clean_pq, dropped_pq, reason_pq = _prepare_clean_tabular_df(
                        pq_df,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_member=name,
                    )
                    subtotals_dropped += dropped_pq
                    if reason_pq == "route_to_cvr":
                        cvr_rerouted.append(name)
                        skipped_members.append({"member": name, "reason": "parquet_cvr_rerouted"})
                    elif reason_pq.startswith("pii_"):
                        pii_blocked.append(name)
                        skipped_members.append({"member": name, "reason": reason_pq})
                    elif clean_pq is not None:
                        tabular_frames.append(clean_pq)
                        members_ingested += 1
                    else:
                        skipped_members.append({"member": name, "reason": reason_pq})
                    continue

                if base.endswith((".xlsx", ".xls")) or magic_fmt in ("xlsx", "xls"):
                    sheets = read_excel_workbook_calamine(tmp_member)
                    is_cvr_wb = False
                    sheet_frames: list[pd.DataFrame] = []
                    wb_pii_reasons: list[str] = []
                    wb_skip_reasons: list[str] = []
                    for sname, sdf in sheets.items():
                        if sdf.empty:
                            continue
                        pii_s = detect_pii_columns(
                            [str(c) for c in sdf.columns], entity_grain="voter_aggregate"
                        )
                        if pii_s:
                            pii_blocked.append(f"{name}::{sname}")
                            wb_pii_reasons.append(f"pii_col_gate:{','.join(pii_s[:3])}")
                            continue
                        buf = io.StringIO()
                        sdf.head(8).to_csv(buf, index=False)
                        if is_ballot_level_cvr_dataframe(sdf) or _looks_dominion_4row_lines(
                            buf.getvalue().splitlines()
                        ):
                            is_cvr_wb = True
                            break
                        clean_s, dropped_s, reason_s = _prepare_clean_tabular_df(
                            sdf,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_member=f"{name}::{sname}",
                        )
                        subtotals_dropped += dropped_s
                        if reason_s == "route_to_cvr":
                            is_cvr_wb = True
                            break
                        if reason_s.startswith("pii_"):
                            pii_blocked.append(f"{name}::{sname}")
                            wb_pii_reasons.append(reason_s)
                            continue
                        if clean_s is not None:
                            sheet_frames.append(clean_s)
                        elif reason_s:
                            wb_skip_reasons.append(reason_s)
                    if is_cvr_wb:
                        cvr_df = aggregate_ess_xlsx_cvr(
                            tmp_member,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=state_abbr,
                        )
                        cvr_df = _sanitize_cvr_frame(cvr_df, source_trust=source_trust)
                        if not cvr_df.empty:
                            cvr_frames.append(cvr_df)
                            cvr_rerouted.append(name)
                            members_ingested += 1
                        else:
                            skipped_members.append({"member": name, "reason": "empty_cvr"})
                    elif sheet_frames:
                        tabular_frames.extend(sheet_frames)
                        members_ingested += 1
                    elif wb_pii_reasons:
                        skipped_members.append({"member": name, "reason": wb_pii_reasons[0]})
                    else:
                        skipped_members.append(
                            {
                                "member": name,
                                "reason": wb_skip_reasons[0]
                                if wb_skip_reasons
                                else "empty_workbook",
                            }
                        )
                    continue

                # Delimited or fixed-width text member (.csv, .tsv, .txt, .gz, .bz2, or Census geo)
                raw_bytes = tmp_member.read_bytes()
                if raw_bytes[:2] == b"\x1f\x8b":
                    raw_bytes = gzip.decompress(raw_bytes)
                elif raw_bytes[:3] == b"BZh":
                    raw_bytes = bz2.decompress(raw_bytes)
                text = decode_text_bytes(raw_bytes)

                pii_head = _text_sample_pii_columns(text[:32_768])
                if pii_head:
                    pii_blocked.append(name)
                    skipped_members.append(
                        {"member": name, "reason": f"pii_col_gate:{','.join(pii_head[:3])}"}
                    )
                    continue

                # ACS 2019 1-year seq 0178 (exact 23-col headerless CVAP file + optional g20191)
                if is_acs_20191_seq0178_member(name):
                    first_nonempty = next((ln for ln in text.splitlines() if ln.strip()), "")
                    first_cells = next(csv.reader([first_nonempty]), []) if first_nonempty else []
                    if len(first_cells) == len(ACS_20191_SEQ0178_23_HEADERS):
                        m_st_acs = re.search(
                            r"[em]20191([a-z]{2})0178000\.txt$", base, re.IGNORECASE
                        )
                        geo_bytes: bytes | None = None
                        if m_st_acs is not None:
                            st_code = m_st_acs.group(1).lower()
                            geo_cand = next(
                                (
                                    cand_m
                                    for cand_m in all_clean
                                    if cand_m.lower().rsplit("/", 1)[-1] == f"g20191{st_code}.csv"
                                ),
                                None,
                            )
                            if geo_cand is not None:
                                _validate_archive_member_path(td_root, geo_cand)
                                with zf.open(geo_cand, "r") as gfh:
                                    geo_bytes = _read_stream_bounded(
                                        gfh,
                                        max_bytes=MAX_TAR_MEMBER_BYTES,
                                        context=geo_cand,
                                    )
                        acs_df = parse_acs_20191_seq0178_csv(
                            raw_bytes,
                            member_name=name,
                            geo_csv_bytes=geo_bytes,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                        )
                        if not acs_df.empty:
                            acs_df["_source_member"] = name
                            tabular_frames.append(acs_df)
                            members_ingested += 1
                        continue

                if not is_census_geo and is_ivotronic_el155_text(text[:32_768]):
                    cvr_df = parse_ivotronic_el155_stream(
                        text.splitlines(),
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=state_abbr,
                    )
                    cvr_df = _sanitize_cvr_frame(cvr_df, source_trust=source_trust)
                    if not cvr_df.empty:
                        cvr_frames.append(cvr_df)
                        cvr_rerouted.append(name)
                        members_ingested += 1
                    continue

                if not is_census_geo and _text_sample_looks_cvr(text[:32_768]):
                    cvr_df = parse_cvr_path(
                        tmp_member,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        state_abbr=state_abbr,
                        source_trust=source_trust,
                    )
                    if not cvr_df.empty:
                        cvr_frames.append(cvr_df)
                        cvr_rerouted.append(name)
                        members_ingested += 1
                    continue

                raw_df = _read_delimited_text_to_df(
                    text,
                    is_census_geo=is_census_geo,
                    bad_rows_allowed=bad_rows_allowed,
                )
                bad_rows_total += int(raw_df.attrs.get("bad_rows", 0))
                clean_df, dropped_n, reason = _prepare_clean_tabular_df(
                    raw_df,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_member=name,
                )
                subtotals_dropped += dropped_n
                if reason == "route_to_cvr":
                    cvr_df = parse_cvr_path(
                        tmp_member,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        state_abbr=state_abbr,
                        source_trust=source_trust,
                    )
                    if not cvr_df.empty:
                        cvr_frames.append(cvr_df)
                        cvr_rerouted.append(name)
                        members_ingested += 1
                elif reason.startswith("pii_"):
                    pii_blocked.append(name)
                    skipped_members.append({"member": name, "reason": reason})
                elif clean_df is not None:
                    tabular_frames.append(clean_df)
                    members_ingested += 1
                else:
                    skipped_members.append({"member": name, "reason": reason})
            except Exception as exc:
                skipped_members.append(
                    {"member": name, "reason": sanitize_preview_text(str(exc))[:120]}
                )
            finally:
                if tmp_member is not None:
                    tmp_member.unlink(missing_ok=True)

    if tabular_frames:
        union_cols = set().union(*(f.columns for f in tabular_frames))
        total_rows = sum(len(f) for f in tabular_frames)
        if len(tabular_frames) > 1 and (
            len(union_cols) > 120 or (len(union_cols) * total_rows) > 15_000_000
        ):
            # Heterogeneous multi-schema ZIP (e.g. GitHub repo dumps): avoid O(rows * union_cols)
            # sparse NaN explosion by packing each member's rows into lossless JSON payloads.
            folded_rows: list[dict[str, str]] = []
            prov_cols = {"_source_r2_key", "_source_sha256", "_source_member"}
            for frame in tabular_frames:
                data_cols = [c for c in frame.columns if c not in prov_cols]
                cols_json = json.dumps(data_cols, ensure_ascii=False)
                src_rk = str(frame["_source_r2_key"].iloc[0]) if "_source_r2_key" in frame else ""
                src_sha = str(frame["_source_sha256"].iloc[0]) if "_source_sha256" in frame else ""
                src_mem = str(frame["_source_member"].iloc[0]) if "_source_member" in frame else ""
                for rec in frame[data_cols].fillna("").astype(str).to_dict(orient="records"):
                    folded_rows.append(
                        {
                            "_source_r2_key": src_rk,
                            "_source_sha256": src_sha,
                            "_source_member": src_mem,
                            "source_cols_json": cols_json,
                            "row_json": json.dumps(rec, ensure_ascii=False),
                        }
                    )
            tab_out = pd.DataFrame(folded_rows)
        else:
            tab_out = pd.concat(tabular_frames, ignore_index=True, sort=False)
            for col in tab_out.columns:
                if pd.api.types.is_object_dtype(tab_out[col]) or pd.api.types.is_string_dtype(
                    tab_out[col]
                ):
                    tab_out[col] = tab_out[col].fillna("").astype(str)
    else:
        tab_out = pd.DataFrame()
    cvr_out = (
        _sanitize_cvr_frame(pd.concat(cvr_frames, ignore_index=True), source_trust=source_trust)
        if cvr_frames
        else pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    )
    return {
        "tabular_df": tab_out,
        "cvr_df": cvr_out,
        "subtotals_dropped": subtotals_dropped,
        "bad_rows": bad_rows_total,
        "pii_blocked_members": pii_blocked,
        "cvr_rerouted_members": cvr_rerouted,
        "skipped_members": skipped_members,
        "conservation": {
            "archive_members_total": members_total,
            "archive_members_ingested": members_ingested,
            "archive_members_skipped": len(skipped_members),
            "bad_rows": bad_rows_total,
            "skipped_members_summary": [
                f"{s['member']}:{s['reason']}" for s in skipped_members[:20]
            ],
        },
    }


def _flatten_json_record(obj: dict[str, Any]) -> dict[str, str]:
    """Flatten a single JSON object (unwrapping 1-key wrappers like ``{"bill": {...}}``)."""
    target = obj
    if len(obj) == 1:
        sole_val = next(iter(obj.values()))
        if isinstance(sole_val, dict):
            target = sole_val
    out: dict[str, str] = {}
    for k, v in target.items():
        if v is None:
            out[str(k)] = ""
        elif isinstance(v, (dict, list)):
            out[str(k)] = json.dumps(v, sort_keys=True)
        else:
            out[str(k)] = str(v)
    return out


def _is_legiscan_people_member(member_name: str) -> bool:
    norm = "/" + member_name.replace("\\", "/").lstrip("/").lower()
    return "/people/" in norm and norm.endswith((".json", ".json.gz", ".json.bz2"))


def _classify_json_member_partition(member_name: str, obj: Any) -> str:
    """Partition LegiScan-style JSON members into ``bills``, ``rollcalls``, or ``other``."""
    norm = "/" + member_name.replace("\\", "/").lstrip("/").lower()
    if "/rollcall/" in norm or "/vote/" in norm:
        return "rollcalls"
    if "/bill/" in norm:
        return "bills"
    if isinstance(obj, dict) and len(obj) == 1:
        sole_key = next(iter(obj.keys())).lower()
        if sole_key in ("roll_call", "rollcall", "vote"):
            return "rollcalls"
        if sole_key == "bill":
            return "bills"
    return "other"


def _collect_nested_dict_keys(val: Any, out: set[str]) -> None:
    """Collect stringified keys from any nested dicts inside ``val`` iteratively."""
    stack = [val]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                out.add(str(k))
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(cur, list):
            for item in cur:
                if isinstance(item, (dict, list)):
                    stack.append(item)


def _is_adjacency_graph_dict(obj: Any) -> bool:
    """Return True for DRA2020-style ``{node_id: [neighbor_id, ...]}`` adjacency dicts."""
    if not isinstance(obj, dict) or len(obj) < 50:
        return False
    list_ok = 0
    has_non_empty = False
    for val in obj.values():
        if isinstance(val, list) and all(
            isinstance(x, (str, int)) and not isinstance(x, bool) for x in val[:5]
        ):
            list_ok += 1
            if val:
                has_non_empty = True
    return has_non_empty and (list_ok / len(obj)) >= 0.85


def unpack_json_zip(
    zip_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    max_members: int | None = None,
) -> dict[str, Any]:
    """Unpack GeoJSON or flat JSON members from a ZIP with no default member cap.

    Filters LegiScan ``/people/*.json`` members BEFORE counting any optional ``max_members``
    limit and partitions heterogeneous ``bills`` vs ``rollcalls`` vs ``other`` schemas cleanly.
    """
    geo_frames: list[pd.DataFrame] = []
    partition_rows: dict[str, list[dict[str, str]]] = {
        "bills": [],
        "rollcalls": [],
        "other": [],
    }
    partition_members: dict[str, list[str]] = {
        "bills": [],
        "rollcalls": [],
        "other": [],
    }
    pii_blocked: list[str] = []
    skipped_members: list[dict[str, str]] = []
    people_filtered = 0
    members_total = 0
    members_ingested = 0

    with (
        open_zip_or_zip_gz(zip_path) as eff_zip_path,
        zipfile.ZipFile(eff_zip_path, "r") as zf,
        tempfile.TemporaryDirectory(prefix="json_zip_chk_") as td_chk,
    ):
        td_chk_root = Path(td_chk)
        clean_members = [m for m in zf.namelist() if not is_macos_junk_member(m)]
        zip_pii = detect_pii_zip_members(clean_members)
        if zip_pii:
            raise ValueError(f"pii_zip_members_blocked:{','.join(zip_pii[:3])}")

        seen = 0
        for name in clean_members:
            _validate_archive_member_path(td_chk_root, name)
            low = name.lower()
            base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", low.rsplit("/", 1)[-1])
            if not base_no_comp.endswith((".json", ".geojson")):
                continue
            members_total += 1
            # Filter LegiScan /people/*.json BEFORE counting any limit!
            if _is_legiscan_people_member(name):
                people_filtered += 1
                skipped_members.append({"member": name, "reason": "legiscan_people_filtered"})
                continue
            if max_members is not None and max_members > 0 and seen >= max_members:
                skipped_members.append({"member": name, "reason": "max_members_limit"})
                continue
            seen += 1
            try:
                raw = zf.read(name)
                if raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                elif raw[:3] == b"BZh":
                    raw = bz2.decompress(raw)
                obj = json.loads(raw.decode("utf-8-sig", errors="replace"))
                obj = strip_dominion_image_mask_fields(obj)
            except Exception as exc:
                skipped_members.append(
                    {"member": name, "reason": sanitize_preview_text(str(exc))[:100]}
                )
                continue

            if (
                isinstance(obj, dict)
                and obj.get("type") == "Topology"
                and isinstance(obj.get("objects"), dict)
            ):
                from r2_silver_intake.intake.adapters.json_structured import topojson_to_geojson

                obj = topojson_to_geojson(obj)

            if isinstance(obj, dict) and obj.get("type") == "FeatureCollection":
                feats = obj.get("features") or []
                all_pkeys: set[str] = set()
                for feat in feats:
                    if isinstance(feat, dict) and isinstance(feat.get("properties"), dict):
                        all_pkeys.update(
                            str(k)
                            for k in feat["properties"]
                            if normalize_col_name(str(k)) not in _GIS_AUDIT_STRIP_COLS
                        )
                pkeys = sorted(all_pkeys)
                if pkeys:
                    pii_hits = detect_pii_columns(pkeys, entity_grain="public_facility")
                    if pii_hits:
                        pii_blocked.append(name)
                        skipped_members.append(
                            {"member": name, "reason": f"pii_col_gate:{','.join(pii_hits[:3])}"}
                        )
                        continue
                    try:
                        assert_entity_grain_pii_clean(
                            pd.DataFrame(columns=pkeys),
                            entity_grain="public_facility",
                            context=f"{source_r2_key}:{name}",
                        )
                    except ValueError:
                        pii_blocked.append(name)
                        skipped_members.append({"member": name, "reason": "pii_entity_grain_gate"})
                        continue
                gdf = parse_geojson_features(
                    obj, source_r2_key=source_r2_key, source_sha256=source_sha256
                )
                if not gdf.empty:
                    geo_frames.append(gdf)
                    members_ingested += 1
                else:
                    skipped_members.append({"member": name, "reason": "empty_geojson"})
                continue

            part_name = _classify_json_member_partition(name, obj)
            # Buffer ALL records of this member locally so a PII hit on record N
            # atomically rejects records 0..N-1 as well.
            member_rows: list[dict[str, str]] = []
            member_blocked_reason = ""
            if isinstance(obj, dict) and _is_adjacency_graph_dict(obj):
                part_name = "other"
                top_keys = [str(k) for k in obj]
                top_key_set = set(top_keys)
                nested_keys: set[str] = set()
                for v in obj.values():
                    if isinstance(v, (dict, list)):
                        _collect_nested_dict_keys(v, nested_keys)
                extra_keys = sorted(nested_keys - top_key_set)
                key_pii = detect_pii_columns(top_keys + extra_keys, entity_grain="voter_aggregate")
                if key_pii:
                    member_blocked_reason = f"pii_col_gate:{','.join(key_pii[:3])}"
                else:
                    for k, v in obj.items():
                        row = {
                            "node_id": str(k),
                            "neighbor_count": str(len(v) if isinstance(v, list) else 0),
                            "neighbors_json": json.dumps(v, ensure_ascii=False, sort_keys=False),
                        }
                        if any(_SSN_VALUE_RE.search(val) for val in row.values() if val):
                            member_blocked_reason = "pii_ssn_value_gate"
                            break
                        member_rows.append(row)
            else:
                records: list[dict[str, Any]] = []
                if isinstance(obj, dict):
                    records = [obj]
                elif isinstance(obj, list):
                    records = [r for r in obj if isinstance(r, dict)]
                for rec in records:
                    flat = _flatten_json_record(rec)
                    if not flat:
                        continue
                    pii_hits = detect_pii_columns(list(flat.keys()), entity_grain="voter_aggregate")
                    if pii_hits:
                        member_blocked_reason = f"pii_col_gate:{','.join(pii_hits[:3])}"
                        break
                    if any(_SSN_VALUE_RE.search(v) for v in flat.values() if v):
                        member_blocked_reason = "pii_ssn_value_gate"
                        break
                    member_rows.append(flat)
            if member_blocked_reason:
                pii_blocked.append(name)
                skipped_members.append({"member": name, "reason": member_blocked_reason})
            elif member_rows:
                partition_rows[part_name].extend(member_rows)
                partition_members[part_name].extend([name] * len(member_rows))
                members_ingested += 1
            else:
                skipped_members.append({"member": name, "reason": "empty_json_records"})

    geo_out = (
        pd.concat(geo_frames, ignore_index=True)
        if geo_frames
        else pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))
    )
    if not geo_out.empty:
        geo_out["feature_index"] = range(len(geo_out))

    partitioned_tables: dict[str, pd.DataFrame] = {}
    for pname in ("bills", "rollcalls", "other"):
        rows_p = partition_rows[pname]
        if not rows_p:
            partitioned_tables[pname] = pd.DataFrame()
            continue
        raw_tab = pd.DataFrame(rows_p)
        clean_tab, _, reason = _prepare_clean_tabular_df(
            raw_tab,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            row_source_members=partition_members[pname],
        )
        if clean_tab is not None:
            partitioned_tables[pname] = clean_tab
        else:
            partitioned_tables[pname] = pd.DataFrame()
            if reason.startswith("pii_"):
                pii_blocked.append(f"{source_r2_key}:{pname}")

    bills_df = partitioned_tables["bills"]
    rollcalls_df = partitioned_tables["rollcalls"]
    other_df = partitioned_tables["other"]
    non_empty_parts = [p for p in (bills_df, rollcalls_df, other_df) if not p.empty]
    if len(non_empty_parts) == 1:
        tab_out = non_empty_parts[0]
    elif not bills_df.empty:
        tab_out = bills_df
    elif not rollcalls_df.empty:
        tab_out = rollcalls_df
    else:
        tab_out = other_df

    return {
        "geojson_df": geo_out,
        "tabular_df": tab_out,
        "bills_df": bills_df,
        "rollcalls_df": rollcalls_df,
        "other_df": other_df,
        "partitioned_tables": {k: v for k, v in partitioned_tables.items() if not v.empty},
        "pii_blocked_members": pii_blocked,
        "people_filtered_count": people_filtered,
        "skipped_members": skipped_members,
        "conservation": {
            "archive_members_total": members_total,
            "archive_members_ingested": members_ingested,
            "archive_members_skipped": len(skipped_members),
            "people_filtered_count": people_filtered,
            "skipped_members_summary": [
                f"{s['member']}:{s['reason']}" for s in skipped_members[:20]
            ],
        },
    }


def extract_pdf_bundle_archive(
    archive_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_group: str = "",
    source_trust: str = "official_or_primary",
    max_pages: int = 80,
) -> dict[str, Any]:
    """Stream PDFs one-by-one from a ``.zip`` or ``.tar.gz`` bundle into ``pdf_tables`` results."""
    results: list[PdfExtractionResult] = []
    pii_blocked: list[str] = []
    ocr_queue: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    low = archive_path.name.lower()
    is_zip = low.endswith((".zip", ".zip.gz"))

    with tempfile.TemporaryDirectory(prefix="pdf_bundle_mem_") as td:
        td_root = Path(td)

        def _handle_pdf_member(member_name: str, src_fh: Any) -> None:
            if is_macos_junk_member(member_name) or not member_name.lower().endswith(".pdf"):
                return
            if detect_pii_zip_members([member_name]):
                pii_blocked.append(member_name)
                return
            clean_mem = _safe_rel_path(member_name).as_posix()
            tmp_pdf: Path | None = None
            try:
                tmp_pdf = _write_stream_to_safe_path(src_fh, td_root, member_name)
                res = extract_pdf_document(
                    tmp_pdf,
                    source_r2_key=f"{source_r2_key}::{clean_mem}",
                    source_sha256=source_sha256,
                    source_group=source_group,
                    source_trust=source_trust,
                    max_pages=max_pages,
                )
            except Exception as exc:
                skipped.append(
                    {
                        "member": clean_mem,
                        "reason": sanitize_preview_text(str(exc))[:120],
                    }
                )
                return
            finally:
                if tmp_pdf is not None:
                    tmp_pdf.unlink(missing_ok=True)

            if res.pii_flagged:
                pii_blocked.append(clean_mem)
                return
            if res.needs_ocr:
                ocr_queue.append(
                    {
                        "source_r2_key": res.summary["source_r2_key"],
                        "page_count": res.summary["page_count"],
                        "mean_chars_per_page": res.summary["mean_chars_per_page"],
                    }
                )
            results.append(res)

        if is_zip:
            with (
                open_zip_or_zip_gz(archive_path) as eff_zip,
                zipfile.ZipFile(eff_zip, "r") as zf,
            ):
                clean_names = [m for m in zf.namelist() if not is_macos_junk_member(m)]
                zip_pii = detect_pii_zip_members(clean_names)
                if zip_pii:
                    raise ValueError(f"pii_zip_members_blocked:{','.join(zip_pii[:3])}")
                for m in clean_names:
                    if not m.lower().endswith(".pdf"):
                        continue
                    with zf.open(m, "r") as zfh:
                        _handle_pdf_member(m, zfh)
        else:
            with tarfile.open(archive_path, "r:*") as tf:
                for member in tf:
                    if not member.isfile():
                        continue
                    if is_macos_junk_member(member.name):
                        continue
                    if not member.name.lower().endswith(".pdf"):
                        continue
                    fh = tf.extractfile(member)
                    if fh is not None:
                        _handle_pdf_member(member.name, fh)

    return {
        "results": results,
        "pii_blocked": pii_blocked,
        "ocr_queue": ocr_queue,
        "skipped": skipped,
    }


# ---------------------------------------------------------------------------
# Wave 2A: .zip.gz transparent opener, ES&S iVotronic EL155 / TX .LST parser,
# Clarity tar bundle unpacker, compact OpenElections tar unpacker, and
# fail-closed read-only SQLite3 extractor
# ---------------------------------------------------------------------------

MAX_ZIP_GZ_UNCOMPRESSED_BYTES: int = 1024 * 1024 * 1024  # 1 GiB
MAX_SQLITE_DECOMPRESSED_BYTES: int = 256 * 1024 * 1024  # 256 MiB
MAX_TAR_MEMBER_BYTES: int = 256 * 1024 * 1024  # 256 MiB per tar member


@contextmanager
def open_zip_or_zip_gz(
    zip_path: Path,
    *,
    max_uncompressed_bytes: int = MAX_ZIP_GZ_UNCOMPRESSED_BYTES,
) -> Iterator[Path]:
    """Yield a readable ``.zip`` path, transparently decompressing ``.zip.gz`` boundedly."""
    p = Path(zip_path)
    with p.open("rb") as fh:
        magic = fh.read(4)
    if magic[:2] != b"\x1f\x8b" and not p.name.lower().endswith(".zip.gz"):
        yield p
        return
    with tempfile.TemporaryDirectory(prefix="zip_gz_") as td:
        inner_name = p.name[:-3] if p.name.lower().endswith(".gz") else f"{p.stem}.zip"
        if not inner_name.lower().endswith(".zip"):
            inner_name = f"{inner_name}.zip"
        out_path = Path(td) / _safe_rel_path(inner_name).name
        with gzip.open(p, "rb") as gzf, out_path.open("wb") as out_fh:
            _copy_stream_bounded(
                gzf,
                out_fh,
                max_bytes=max_uncompressed_bytes,
                context=p.name,
                error_prefix="zip_gz_decompression_limit_exceeded",
            )
        yield out_path


# ---- Shared ES&S iVotronic EL155 / TX .LST ballot stream parser -----------

_EL155_NON_BALLOT_LOG_RE = re.compile(
    r"(?:^|[/_\-.])(?:el152|el30a?|el45a?|el68a?)(?:[/_\-.]|\d*$|\.[a-z0-9]+$|$)",
    re.IGNORECASE,
)
_EL152_HEADER_RE = re.compile(
    r"\bVotronic\s+PEB#\s+Type\s+Date\s+Time\s+Event\b",
    re.IGNORECASE,
)
_EL152_LINE_RE = re.compile(
    r"^\s*\d{6,8}\s+\d{4,6}\s+(?:SUP|VOT|OPEN|CLOS|AUD|ERR)\s+\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2}:\d{2}\b"
)
_EL155_RUN_DATE_PRECINCT_RE = re.compile(
    r"RUN\s+DATE:.*?PRECINCT\s+(.+?)(?:\s+ELECTION\s+ID:\s*(\S+))?\s*$",
    re.IGNORECASE,
)
_EL155_PRECINCT_ONLY_RE = re.compile(
    r"^\s*PRECINCT\s+(.+?)(?:\s+ELECTION\s+ID:\s*(\S+))?\s*$",
    re.IGNORECASE,
)
_EL155_TOTALS_BANNER_RE = re.compile(
    r"(?:PRECINCT\s+TOTALS|GRAND\s+TOTALS|ELECTION\s+TOTALS|^\s*CAND\s+VOTES\b)",
    re.IGNORECASE,
)
_EL155_HEADER_COL_RE = re.compile(
    r"\bVOTR\.\s+B/I\s+CANDIDATES\s+RECEIVING\s+A\s+VOTE\b",
    re.IGNORECASE,
)
_EL155_MARK_FALLBACK_RE = re.compile(
    r"^(?P<serial>\d{6,8})\s+(?P<bseq>\d{1,5})\s*(?P<star>\*?)\s+(?P<rseq>\d{1,5})\s+(?P<rest>.+)$"
)
_PCL_ESCAPE_RE = re.compile(r"\x1b(?:E|&[a-zA-Z0-9.+_-]+|\([a-zA-Z0-9.+_-]+|\[[0-9;?]*[A-Za-z])")
_EL155_WRITEIN_PREFIX_RE = re.compile(r"^(?:W/I\b|WRITE[\s-]*IN\b)", re.IGNORECASE)


def _is_el155_non_ballot_log_name(member_name: str) -> bool:
    """Return True for ES&S non-ballot event logs and summary reports (EL152/EL30/EL45/EL68)."""
    norm = (member_name or "").replace("\\", "/")
    base = norm.rsplit("/", 1)[-1]
    return _EL155_NON_BALLOT_LOG_RE.search(base) is not None


def _strip_pcl_escapes(line: str) -> str:
    if "\x1b" not in line and "\x0c" not in line:
        return line
    cleaned = _PCL_ESCAPE_RE.sub("", line)
    return cleaned.replace("\x0c", "").replace("\x1b", "")


def _parse_el155_mark_line(raw_line: str) -> tuple[str, str] | None:
    """Parse one ES&S iVotronic EL155 / TX .LST ballot-mark line -> ``(candidate, contest)``.

    Verifies fixed-width column slices ``[0:7]`` terminal serial (discarded — NEVER emitted),
    ``[7:12]`` ballot sequence, ``[12:14]`` ``*`` ballot-start flag, ``[14:19]`` race/choice seq,
    ``[20:60]`` 40-char candidate name, and ``[60:]`` contest name, with a bounded fallback for
    compact spacing. Returns ``None`` for headers, blank lines, and non-ballot log lines.
    """
    if not raw_line or _EL152_LINE_RE.match(raw_line):
        return None
    line = raw_line.rstrip("\r\n")
    if len(line) < 22:
        return None
    if len(line) >= 61:
        serial_s = line[0:7].strip()
        bseq_s = line[7:12].strip()
        star_s = line[12:14].strip()
        rseq_s = line[14:19].strip()
        if (
            serial_s.isdigit()
            and len(serial_s) >= 6
            and bseq_s.isdigit()
            and star_s in ("", "*")
            and rseq_s.isdigit()
        ):
            cand = re.sub(r"\s+", " ", line[20:60]).strip()
            contest = re.sub(r"\s+", " ", line[60:]).strip()
            if cand and contest:
                return cand, contest

    m = _EL155_MARK_FALLBACK_RE.match(line)
    if m is None:
        return None
    rest = m.group("rest").strip()
    parts = re.split(r"\s{2,}", rest, maxsplit=1)
    if len(parts) != 2:
        return None
    cand = re.sub(r"\s+", " ", parts[0]).strip()
    contest = re.sub(r"\s+", " ", parts[1]).strip()
    if not cand or not contest:
        return None
    # Reject EL152-like timestamps leaking into fallback.
    if re.match(r"^\d{2}/\d{2}/\d{4}\b", cand):
        return None
    return cand, contest


def is_ivotronic_el155_text(text: str) -> bool:
    """Return True if text sample is an ES&S iVotronic EL155 / TX .LST ballot image stream."""
    if not text:
        return False
    head = text[:32_768]
    lines = [_strip_pcl_escapes(ln) for ln in head.splitlines()[:120]]
    if any(_EL155_HEADER_COL_RE.search(ln) for ln in lines):
        return True
    if _EL152_HEADER_RE.search(head):
        return False
    el152_hits = sum(1 for ln in lines if _EL152_LINE_RE.match(ln))
    if el152_hits >= 2:
        return False
    mark_hits = sum(1 for ln in lines if _parse_el155_mark_line(ln) is not None)
    if mark_hits >= 2:
        return True
    has_run_prec = any(_EL155_RUN_DATE_PRECINCT_RE.search(ln) for ln in lines)
    return has_run_prec and mark_hits >= 1


def parse_ivotronic_el155_stream(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "official_or_primary",
    jurisdiction_name: str = "",
    election_label: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Stream-aggregate an ES&S iVotronic ``EL155`` or TX ``.LST`` ballot image stream.

    Explicitly skips ``EL152`` event-log sections/lines and ``PRECINCT TOTALS`` summary
    footers, flags ``W/I ...`` write-ins, NEVER emits machine terminal serials (``VOTR.``),
    and asserts exact vote conservation (``sum(votes) == parsed_ballot_marks``).
    """
    counts: Counter[tuple[str, str, str, str, bool, bool, bool]] = Counter()
    current_precinct = ""
    current_election_id = ""
    in_precinct_totals = False
    in_el152_section = False
    parsed_ballot_marks = 0

    for raw in lines:
        line = _strip_pcl_escapes(raw).rstrip("\r\n")
        if not line.strip():
            continue
        if _EL152_HEADER_RE.search(line):
            in_el152_section = True
            continue
        if _EL152_LINE_RE.match(line):
            continue
        m_hdr = _EL155_RUN_DATE_PRECINCT_RE.search(line)
        if m_hdr is not None:
            current_precinct = re.sub(r"\s+", " ", m_hdr.group(1)).strip()
            if m_hdr.group(2):
                current_election_id = m_hdr.group(2).strip()
            in_precinct_totals = False
            in_el152_section = False
            continue
        if _EL155_HEADER_COL_RE.search(line):
            in_precinct_totals = False
            in_el152_section = False
            continue
        m_prec = _EL155_PRECINCT_ONLY_RE.match(line)
        if m_prec is not None:
            current_precinct = re.sub(r"\s+", " ", m_prec.group(1)).strip()
            if m_prec.group(2):
                current_election_id = m_prec.group(2).strip()
            in_precinct_totals = False
            in_el152_section = False
            continue
        if _EL155_TOTALS_BANNER_RE.search(line):
            in_precinct_totals = True
            continue
        if in_precinct_totals or in_el152_section:
            continue

        parsed = _parse_el155_mark_line(line)
        if parsed is None:
            continue
        cand, contest = parsed
        low_c = cand.lower()
        is_over = low_c in ("overvote", "over vote", "overvoted")
        is_under = low_c in ("undervote", "under vote", "no vote", "blank")
        is_wi = bool(_EL155_WRITEIN_PREFIX_RE.search(cand))
        sel = "OVERVOTE" if is_over else ("UNDERVOTE" if is_under else cand)
        counts[(current_precinct, contest, sel, "", is_over, is_under, is_wi)] += 1
        parsed_ballot_marks += 1

    if not counts:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    eff_label = election_label or current_election_id
    eff_reconciled = (
        False if source_trust == "unverified_third_party_mirror" else bool(reconciled_vs_official)
    )
    rows: list[dict[str, Any]] = []
    for (prec, contest, sel, party, is_over, is_under, is_wi), vcnt in sorted(counts.items()):
        rows.append(
            {
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "vendor_format": "ess_ivotronic_el155",
                "jurisdiction_name": jurisdiction_name,
                "election_label": eff_label,
                "precinct_name": prec,
                "ballot_type": "",
                "contest_name": contest,
                "selection_name": sel,
                "party": party,
                "is_overvote": bool(is_over),
                "is_undervote": bool(is_under),
                "is_writein": bool(is_wi),
                "votes": int(vcnt),
                "source_trust": source_trust,
                "reconciled_vs_official": eff_reconciled,
            }
        )
    df = pd.DataFrame(rows, columns=list(CVR_CANONICAL_COLUMNS))
    df["votes"] = df["votes"].astype("int64")
    total_votes = int(df["votes"].sum())
    if total_votes != parsed_ballot_marks:
        raise ValueError(
            f"el155_vote_conservation_mismatch({source_r2_key}): "
            f"sum(votes)={total_votes} != parsed_ballot_marks={parsed_ballot_marks}"
        )
    return _sanitize_cvr_frame(df, source_trust=source_trust)


def unpack_el155_tar_bundle(
    tar_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    county_or_jurisdiction: str = "",
    cycle: int = 0,
    source_trust: str = "official_or_primary",
    reconciled_vs_official: bool = False,
    max_total_bytes: int = MAX_TAR_BUNDLE_TOTAL_BYTES,
) -> dict[str, Any]:
    """Unpack ES&S iVotronic EL155 tar / tar.gz bundles (including nested ZIPs).

    Skips ``EL152`` event logs, ``EL30``/``EL45``/``EL68`` reports, and empty /
    ``invalid_empty_payload`` archives cleanly while enforcing cumulative byte caps and
    exact vote conservation.
    """
    p = Path(tar_path)
    eff_jur = _format_jurisdiction(county_or_jurisdiction, state_abbr)
    eff_label = str(int(cycle)) if cycle > 0 else ""
    frames: list[pd.DataFrame] = []
    skipped_members: list[dict[str, str]] = []
    members_ingested = 0
    total_marks = 0
    cumulative_bytes = 0

    if not p.is_file() or p.stat().st_size == 0:
        return {
            "cvr_df": pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS)),
            "members_ingested": 0,
            "parsed_marks": 0,
            "skipped_members": [],
            "status_reason": "invalid_empty_payload",
        }

    def _consume_text_bytes(member_label: str, raw_b: bytes) -> None:
        nonlocal members_ingested, total_marks, cumulative_bytes
        if _is_el155_non_ballot_log_name(member_label):
            skipped_members.append({"member": member_label, "reason": "non_ballot_el_log"})
            return
        if not raw_b:
            skipped_members.append({"member": member_label, "reason": "empty_member"})
            return
        rem = max_total_bytes - cumulative_bytes
        raw_dec = _decompress_member_bytes(
            raw_b,
            max_bytes=min(MAX_TAR_MEMBER_BYTES, rem),
            context=member_label,
        )
        cumulative_bytes += len(raw_dec)
        txt = decode_text_bytes(raw_dec)
        if not is_ivotronic_el155_text(txt):
            skipped_members.append({"member": member_label, "reason": "non_el155_text"})
            return
        part = parse_ivotronic_el155_stream(
            txt.splitlines(),
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=eff_jur,
            election_label=eff_label,
            reconciled_vs_official=reconciled_vs_official,
        )
        if not part.empty:
            frames.append(part)
            total_marks += int(part["votes"].sum())
            members_ingested += 1

    try:
        tf_obj = tarfile.open(p, "r:*")
    except (tarfile.TarError, EOFError, gzip.BadGzipFile, OSError):
        return {
            "cvr_df": pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS)),
            "members_ingested": 0,
            "parsed_marks": 0,
            "skipped_members": [],
            "status_reason": "invalid_empty_payload",
        }

    with tf_obj as tf, tempfile.TemporaryDirectory(prefix="el155_tar_") as td:
        td_root = Path(td)
        members = [m for m in tf.getmembers() if m.isfile()]
        if not members:
            return {
                "cvr_df": pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS)),
                "members_ingested": 0,
                "parsed_marks": 0,
                "skipped_members": [],
                "status_reason": "invalid_empty_payload",
            }
        for member in members:
            mname = member.name
            if is_macos_junk_member(mname):
                continue
            _validate_archive_member_path(td_root, mname)
            if member.size > MAX_TAR_MEMBER_BYTES:
                skipped_members.append({"member": mname, "reason": "member_exceeds_limit"})
                continue
            if _is_el155_non_ballot_log_name(mname):
                skipped_members.append({"member": mname, "reason": "non_ballot_el_log"})
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue
            rem_tar = max_total_bytes - cumulative_bytes
            raw_m = _read_stream_bounded(
                fh, max_bytes=min(MAX_TAR_MEMBER_BYTES, rem_tar), context=mname
            )
            base_low = mname.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if base_low.endswith(".zip") or raw_m[:4] in (b"PK\x03\x04", b"PK00"):
                try:
                    with zipfile.ZipFile(io.BytesIO(raw_m), "r") as nzf:
                        for inner in nzf.namelist():
                            if is_macos_junk_member(inner) or inner.endswith("/"):
                                continue
                            _validate_archive_member_path(td_root, inner)
                            full_label = f"{mname}::{inner}"
                            if _is_el155_non_ballot_log_name(inner):
                                skipped_members.append(
                                    {"member": full_label, "reason": "non_ballot_el_log"}
                                )
                                continue
                            inner_low = inner.lower()
                            if inner_low.endswith((".pdf", ".png", ".jpg", ".gif", ".html")):
                                skipped_members.append(
                                    {"member": full_label, "reason": "non_ballot_artifact"}
                                )
                                continue
                            rem_zip = max_total_bytes - cumulative_bytes
                            with nzf.open(inner, "r") as nfh:
                                inner_raw = _read_stream_bounded(
                                    nfh,
                                    max_bytes=min(MAX_TAR_MEMBER_BYTES, rem_zip),
                                    context=full_label,
                                )
                            _consume_text_bytes(full_label, inner_raw)
                except zipfile.BadZipFile:
                    skipped_members.append({"member": mname, "reason": "bad_nested_zip"})
                continue
            if base_low.endswith((".json", ".md", ".html", ".pdf", ".xml")):
                skipped_members.append({"member": mname, "reason": "non_ballot_metadata"})
                continue
            _consume_text_bytes(mname, raw_m)

    if not frames:
        return {
            "cvr_df": pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS)),
            "members_ingested": 0,
            "parsed_marks": 0,
            "skipped_members": skipped_members,
            "status_reason": "no_el155_ballot_rows",
        }

    group_cols = [c for c in CVR_CANONICAL_COLUMNS if c != "votes"]
    combined = (
        pd.concat(frames, ignore_index=True)
        .groupby(group_cols, dropna=False, as_index=False)["votes"]
        .sum()
    )
    combined["votes"] = combined["votes"].astype("int64")
    if int(combined["votes"].sum()) != total_marks:
        raise ValueError(
            f"el155_tar_conservation_mismatch({source_r2_key}): "
            f"{int(combined['votes'].sum())} != {total_marks}"
        )
    return {
        "cvr_df": combined.loc[:, list(CVR_CANONICAL_COLUMNS)],
        "members_ingested": members_ingested,
        "parsed_marks": total_marks,
        "skipped_members": skipped_members,
        "status_reason": "",
    }


# ---- Clarity tar bundles, fixed-width detail.txt, detail.xls, summary.json --

_CLARITY_SKIP_BASENAMES: frozenset[str] = frozenset(
    {
        "current_ver.txt",
        "manifest.json",
        "electionsettings.json",
        "readme.md",
        "readme.txt",
    }
)
_CLARITY_TXT_UNIT_HDR_RE = re.compile(
    r"^(County|Precinct|Jurisdiction|Parish|Borough|Municipality|Ward|"
    r"Election\s+District|Voting\s+District|District|Pct\.?|E\.?D\.?)\b",
    re.IGNORECASE,
)
_CLARITY_SUMMARY_COL_TOKENS: frozenset[str] = frozenset(
    {
        "registered voters",
        "ballots cast",
        "times cast",
        "total votes",
        "turnout",
        "undervotes",
        "overvotes",
        "precincts reporting",
        "reporting",
    }
)
_CLARITY_CHOICE_TOTAL_TOKENS: frozenset[str] = frozenset(
    {"choice total", "total", "total votes", "votes"}
)
_CLARITY_SUBHEADER_SKIP_TOKENS: frozenset[str] = (
    _CLARITY_SUMMARY_COL_TOKENS - _CLARITY_CHOICE_TOTAL_TOKENS
)
_CLARITY_XLS_LEADING_SUMMARY_TOKENS: frozenset[str] = frozenset(
    {"registered voters", "ballots cast", "times cast"}
)
_CLARITY_XLS_VOTE_TYPE_SUB_TOKENS: frozenset[str] = frozenset(
    {
        "absentee",
        "absentee/mail",
        "mail",
        "by mail",
        "election",
        "election day",
        "in person",
        "polls",
        "early",
        "early voting",
        "advance",
        "advance voting",
        "one stop",
        "provisional",
        "total votes",
        "choice total",
        "total",
        "votes",
    }
)
_MAX_SPREADSHEETML_MERGE_ACROSS: int = 16_384
_MAX_SPREADSHEETML_COL_INDEX: int = 16_384


def _split_fixed_or_multispace_spans(line: str) -> list[tuple[int, int, str]]:
    """Split a header/subheader line into ``[(start, end, label), ...]`` using 2+ space gutters."""
    out: list[tuple[int, int, str]] = []
    for m in re.finditer(r"\S(?:[^\s]|\s(?!\s))*", line):
        out.append((m.start(), m.end(), m.group(0).strip()))
    return out


def _normalize_clarity_vote_type(label: str) -> str:
    low = re.sub(r"\s+", " ", (label or "").strip().lower())
    if low in _CLARITY_CHOICE_TOTAL_TOKENS or not low:
        return "total"
    if "election day" in low or "in person" in low or "polls" in low:
        return "election_day"
    if "absentee" in low or "mail" in low or "by mail" in low:
        return "absentee_mail"
    if "early" in low or "advance" in low or "one stop" in low:
        return "early"
    if "provisional" in low:
        return "provisional"
    return re.sub(r"[^a-z0-9]+", "_", low).strip("_") or "total"


def _is_clarity_txt_subheader_line(line: str) -> tuple[str, list[tuple[int, int, str]]] | None:
    """Return ``(unit_kind, spans)`` if ``line`` is a Clarity unit/vote-type subheader row."""
    m_unit = _CLARITY_TXT_UNIT_HDR_RE.match(line.lstrip())
    if m_unit is None:
        return None
    spans = _split_fixed_or_multispace_spans(line)
    if len(spans) < 2:
        return None
    # Distinguish subheader labels ("Precinct  Election Day  Absentee") from data rows
    # ("Precinct 01  100  50"): subheader columns after col 0 are never integer counts.
    if any(_opt_int(tok) is not None for _, _, tok in spans[1:]):
        return None
    return (m_unit.group(1).strip().lower(), spans)


def _extract_clarity_zip_member(
    raw_bytes: bytes,
    *,
    exts: tuple[str, ...],
    max_bytes: int,
    context: str,
) -> bytes | None:
    """Safely validate and boundedly read the first matching Clarity nested ZIP member."""
    try:
        with (
            zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf,
            tempfile.TemporaryDirectory(prefix="clarity_zip_chk_") as td_chk,
        ):
            td_root = Path(td_chk)
            target = next(
                (
                    n
                    for n in zf.namelist()
                    if not n.endswith("/")
                    and not is_macos_junk_member(n)
                    and n.lower().endswith(exts)
                ),
                None,
            )
            if target is None:
                return None
            _validate_archive_member_path(td_root, target)
            with zf.open(target, "r") as mfh:
                return _read_stream_bounded(
                    mfh,
                    max_bytes=max_bytes,
                    context=f"{context}::{target}",
                )
    except zipfile.BadZipFile:
        return None


def parse_clarity_detail_txt(
    raw_bytes_or_text: bytes | str,
    *,
    source_r2_key: str,
    state_abbr: str = "",
    election_date: str = "",
    source_trust: str = "official_or_primary",
    source_sha256: str = "",
    max_member_bytes: int = MAX_TAR_MEMBER_BYTES,
) -> pd.DataFrame:
    """Parse Clarity fixed-width ``detail.txt`` reports into canonical ENR rows.

    Handles 30-char fixed-width blocks (contest title -> candidate header -> ``County``/``Precinct``
    vote-type subheader -> jurisdiction rows -> ``Totals:`` footer), omitting ``Totals:`` rows and
    preferring individual vote-type breakdown columns over redundant ``Choice Total`` totals so
    votes are never double-counted.
    """
    if isinstance(raw_bytes_or_text, (bytes, bytearray)):
        raw_b = bytes(raw_bytes_or_text)
        if raw_b[:4] in (b"PK\x03\x04", b"PK00"):
            extracted = _extract_clarity_zip_member(
                raw_b,
                exts=(".txt",),
                max_bytes=max_member_bytes,
                context=source_r2_key,
            )
            if extracted is None:
                return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
            raw_b = extracted
        text = decode_text_bytes(raw_b)
    else:
        text = str(raw_bytes_or_text)

    if not text.strip():
        return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))

    lines = [ln.rstrip("\r\n") for ln in text.splitlines()]
    records: list[dict[str, Any]] = []
    i = 0
    n_lines = len(lines)

    while i < n_lines:
        ln = lines[i]
        hdr_match = _is_clarity_txt_subheader_line(ln)
        if hdr_match is None:
            i += 1
            continue

        unit_kind, sub_spans = hdr_match

        # Look backward for candidate header line and contest title line.
        cand_line = ""
        contest_name = ""
        back = i - 1
        while back >= 0 and not lines[back].strip():
            back -= 1
        if back >= 0:
            cand_line = lines[back]
            back -= 1
            while back >= 0 and not lines[back].strip():
                back -= 1
            while back >= 0 and re.match(r"^\s*(?:vote\s+for\b|[-=]{3,})", lines[back], re.I):
                back -= 1
            if back >= 0:
                contest_name = re.sub(r"\s+", " ", lines[back]).strip()
        if not contest_name or not cand_line.strip():
            i += 1
            continue

        cand_spans = _split_fixed_or_multispace_spans(cand_line)
        if len(sub_spans) < 2 or not cand_spans:
            i += 1
            continue

        cand_intervals: list[tuple[int, int, str]] = []
        for idx_c, (cs, _ce, clabel) in enumerate(cand_spans):
            if clabel.lower() in _CLARITY_SUMMARY_COL_TOKENS:
                continue
            next_start = cand_spans[idx_c + 1][0] if idx_c + 1 < len(cand_spans) else 10_000
            cand_intervals.append((cs, next_start, clabel))

        if not cand_intervals:
            i += 1
            continue

        col_bounds: list[tuple[int, int, str]] = []
        for idx_s, (ss, _se, slabel) in enumerate(sub_spans):
            next_s = sub_spans[idx_s + 1][0] if idx_s + 1 < len(sub_spans) else 10_000
            col_bounds.append((ss, next_s, slabel))

        cand_cols: dict[str, list[tuple[int, str, bool]]] = defaultdict(list)
        for col_idx in range(1, len(col_bounds)):
            ss, _ns, slabel = col_bounds[col_idx]
            s_low = slabel.lower()
            if not s_low or s_low in _CLARITY_SUBHEADER_SKIP_TOKENS:
                continue
            owner_cand = ""
            for cs, next_cs, clabel in cand_intervals:
                if cs <= ss < next_cs:
                    owner_cand = clabel
                    break
            if not owner_cand and len(cand_intervals) == len(col_bounds) - 1:
                owner_cand = cand_intervals[col_idx - 1][2]
            if not owner_cand:
                continue
            is_choice_tot = s_low in _CLARITY_CHOICE_TOTAL_TOKENS
            cand_cols[owner_cand].append(
                (col_idx, _normalize_clarity_vote_type(slabel), is_choice_tot)
            )

        active_cols: list[tuple[int, str, str]] = []
        for cname_raw, col_list in cand_cols.items():
            non_tot = [(ci, vt) for ci, vt, is_t in col_list if not is_t]
            chosen = non_tot if non_tot else [(ci, vt) for ci, vt, _ in col_list[:1]]
            for ci, vt in chosen:
                active_cols.append((ci, cname_raw, vt))

        if not active_cols:
            i += 1
            continue

        j = i + 1
        while j < n_lines:
            dln = lines[j]
            if not dln.strip():
                break
            if re.match(r"^\s*totals?\s*:?", dln, re.IGNORECASE):
                j += 1
                break
            if _is_clarity_txt_subheader_line(dln) is not None:
                break

            u0_start, u0_end, _ = col_bounds[0]
            unit_name = re.sub(r"\s+", " ", dln[u0_start : min(len(dln), u0_end)]).strip()
            if not unit_name or re.match(r"^[-=]{3,}$", unit_name):
                j += 1
                continue

            row_vals: list[str] = []
            for cs, ns, _ in col_bounds:
                row_vals.append(dln[cs : min(len(dln), ns)].strip() if cs < len(dln) else "")
            if sum(1 for v in row_vals[1:] if _opt_int(v) is not None) == 0:
                ms_parts = [tok for _, _, tok in _split_fixed_or_multispace_spans(dln)]
                if len(ms_parts) >= len(col_bounds):
                    unit_name = ms_parts[0]
                    row_vals = ms_parts[: len(col_bounds)]

            jur_level, jur_name, prec_name = _resolve_clarity_unit_fields(
                unit_kind, unit_name, state_abbr
            )
            for col_idx, cname_raw, vtype in active_cols:
                if col_idx >= len(row_vals):
                    continue
                votes_val = _opt_int(row_vals[col_idx])
                if votes_val is None:
                    continue
                cand_clean, party = _split_trailing_party(cname_raw)
                records.append(
                    _build_clarity_enr_row(
                        vendor="clarity_detail_txt",
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        election_date=election_date,
                        state_abbr=state_abbr,
                        jurisdiction_name=jur_name,
                        precinct_name=prec_name,
                        contest_name=contest_name,
                        choice_name=cand_clean or cname_raw,
                        party=party,
                        vote_type=vtype,
                        votes=int(votes_val),
                        jurisdiction_level=jur_level,
                        is_summary=False,
                    )
                )
            j += 1
        i = j

    if not records:
        return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
    return finalize_enr_frame(records)


def _resolve_clarity_unit_fields(
    unit_kind: str,
    unit_name: str,
    state_abbr: str,
) -> tuple[str, str, str]:
    """Map Clarity unit kind + label to ``(jurisdiction_level, jurisdiction_name, precinct)``."""
    uk = re.sub(r"\s+", " ", (unit_kind or "").strip().lower())
    st = (state_abbr or "").strip().upper()
    if uk in ("precinct", "pct", "pct.", "election district", "voting district", "ed", "e.d."):
        return ("precinct", st, unit_name)
    inferred = _infer_jurisdiction_level(unit_name, state_abbr=st)
    if inferred == "precinct":
        return ("precinct", st, unit_name)
    if uk == "district":
        if inferred == "local":
            return ("local", unit_name, "")
        return ("precinct", st, unit_name)
    if uk in ("county", "parish"):
        return ("county", unit_name, "")
    if uk in ("municipality", "ward", "town", "city"):
        return ("local", unit_name, "")
    return (inferred, unit_name, "")


def _build_clarity_enr_row(
    *,
    vendor: str,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    election_date: str,
    state_abbr: str,
    jurisdiction_name: str,
    precinct_name: str,
    contest_name: str,
    choice_name: str,
    party: str,
    vote_type: str,
    votes: int,
    jurisdiction_level: str,
    is_summary: bool,
    contest_id: str = "",
    precincts_participating: int | None = None,
    precincts_reported: int | None = None,
) -> dict[str, Any]:
    """Build a complete 24-column canonical ENR dict matching ``ELECTION_RESULTS_COLUMNS``."""
    return {
        "vendor": vendor,
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
        "source_trust": source_trust,
        "election_name": "",
        "election_date": election_date,
        "state_abbr": state_abbr.upper(),
        "jurisdiction_name": jurisdiction_name,
        "precinct_name": precinct_name,
        "contest_id": contest_id,
        "contest_name": contest_name,
        "contest_type": "",
        "vote_for": None,
        "choice_id": "",
        "choice_name": choice_name,
        "party": party,
        "vote_type": vote_type,
        "votes": int(votes),
        "precincts_participating": precincts_participating,
        "precincts_reported": precincts_reported,
        "vendor_total_votes": None,
        "is_virtual_precinct": False,
        "jurisdiction_level": jurisdiction_level,
        "is_summary": bool(is_summary),
    }


def _payload_looks_like_spreadsheetml_xml(payload: bytes) -> bool:
    """Detect UTF-8 or UTF-16LE/BE (BOM or BOM-less) SpreadsheetML XML or XML DTDs."""
    if not payload:
        return False
    head = payload[:512]
    stripped_utf8 = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped_utf8.startswith(
        (b"<?xml", b"<Workbook", b"<s:Workbook", b"<ss:Workbook", b"<!DOCTYPE", b"<!ENTITY")
    ):
        return True
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        decoded = head.decode("utf-16", errors="ignore").lstrip("\ufeff \t\r\n")
    else:
        u16_enc = detect_bomless_utf16(head)
        if u16_enc is None:
            return False
        decoded = head.decode(u16_enc, errors="ignore").lstrip("\ufeff \t\r\n")
    return decoded.startswith(
        ("<?xml", "<Workbook", "<s:Workbook", "<ss:Workbook", "<!DOCTYPE", "<!ENTITY")
    )


def _match_clarity_xls_subheader_unit(row: Sequence[str]) -> str | None:
    """Return Clarity unit kind for a ``detail.xls`` vote-type subheader row, or ``None``."""
    if len(row) < 2:
        return None
    col0 = row[0].strip()
    if col0:
        m_u = _CLARITY_TXT_UNIT_HDR_RE.match(col0)
        if m_u is None:
            return None
        rest_vals = [c.strip() for c in row[1:] if c.strip()]
        if not rest_vals or any(_opt_int(c) is not None for c in rest_vals):
            return None
        return m_u.group(1).strip().lower()
    if len(row) < 3:
        return None
    col1_low = re.sub(r"\s+", " ", row[1].strip().lower())
    if col1_low not in _CLARITY_XLS_LEADING_SUMMARY_TOKENS:
        return None
    rest_vals = [c.strip() for c in row[2:] if c.strip()]
    if not rest_vals:
        return None
    if any(_opt_int(c) is not None for c in row[1:] if c.strip()):
        return None
    rest_lows = [re.sub(r"\s+", " ", c.lower()) for c in rest_vals]
    if any(tok in _CLARITY_XLS_VOTE_TYPE_SUB_TOKENS for tok in rest_lows):
        return "precinct"
    return None


def _parse_spreadsheetml_xml_sheets(
    raw_bytes: bytes, *, source_r2_key: str
) -> dict[str, list[list[str]]]:
    """Parse Excel 2003 SpreadsheetML XML (UTF-8 or UTF-16) with DTD/XXE guard."""
    text = _decode_and_guard_xml_bytes(raw_bytes, source_r2_key=source_r2_key)
    if not text:
        return {}
    parse_text = prepare_xml_text_for_et(text)
    root = ET.fromstring(parse_text)
    sheets: dict[str, list[list[str]]] = {}
    for ws in root.iter():
        if ws.tag.rsplit("}", 1)[-1] != "Worksheet":
            continue
        sname = ""
        for ak, av in ws.attrib.items():
            if ak.rsplit("}", 1)[-1] == "Name":
                sname = av
                break
        sname = sname or f"sheet_{len(sheets) + 1}"
        rows_out: list[list[str]] = []
        for row_el in ws.iter():
            if row_el.tag.rsplit("}", 1)[-1] != "Row":
                continue
            row_cells: list[str] = []
            col_cursor = 0
            for cell_el in row_el:
                if cell_el.tag.rsplit("}", 1)[-1] != "Cell":
                    continue
                idx_attr = None
                merge_across = 0
                for ak, av in cell_el.attrib.items():
                    aname = ak.rsplit("}", 1)[-1]
                    if aname == "Index":
                        idx_attr = _opt_int(av)
                    elif aname == "MergeAcross":
                        ma = _opt_int(av)
                        if ma is not None and 0 < ma <= _MAX_SPREADSHEETML_MERGE_ACROSS:
                            merge_across = ma
                if (
                    idx_attr is not None
                    and col_cursor < idx_attr - 1 <= _MAX_SPREADSHEETML_COL_INDEX
                ):
                    row_cells.extend([""] * (idx_attr - 1 - col_cursor))
                    col_cursor = idx_attr - 1
                data_txt = ""
                for ch in cell_el:
                    if ch.tag.rsplit("}", 1)[-1] == "Data":
                        data_txt = (ch.text or "").strip()
                        break
                row_cells.append(data_txt)
                col_cursor += 1
                if merge_across > 0:
                    row_cells.extend([""] * merge_across)
                    col_cursor += merge_across
            if any(c for c in row_cells):
                rows_out.append(row_cells)
        if rows_out:
            sheets[sname] = rows_out
    return sheets


def parse_clarity_detail_xls(
    raw_bytes: bytes,
    *,
    source_r2_key: str,
    state_abbr: str = "",
    election_date: str = "",
    source_trust: str = "official_or_primary",
    source_sha256: str = "",
    max_member_bytes: int = MAX_TAR_MEMBER_BYTES,
) -> pd.DataFrame:
    """Parse Clarity ``detail.xls`` (SpreadsheetML XML or OLE2/OOXML via calamine)."""
    if not raw_bytes:
        return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
    payload = raw_bytes
    if payload[:4] in (b"PK\x03\x04", b"PK00") and b"xl/workbook.xml" not in payload[:8192]:
        extracted = _extract_clarity_zip_member(
            payload,
            exts=(".xls", ".xlsx"),
            max_bytes=max_member_bytes,
            context=source_r2_key,
        )
        if extracted is None:
            return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
        payload = extracted

    sheets: dict[str, list[list[str]]] = {}
    if _payload_looks_like_spreadsheetml_xml(payload):
        sheets = _parse_spreadsheetml_xml_sheets(payload, source_r2_key=source_r2_key)
    else:
        with tempfile.TemporaryDirectory(prefix="clarity_xls_") as td:
            ext = ".xlsx" if payload[:4] in (b"PK\x03\x04", b"PK00") else ".xls"
            tmp_xls = Path(td) / f"detail{ext}"
            tmp_xls.write_bytes(payload)
            from r2_silver_intake.excel_helpers import (
                list_excel_sheets_calamine,
                read_excel_calamine,
            )

            for sname in list_excel_sheets_calamine(tmp_xls):
                sdf = read_excel_calamine(tmp_xls, sheet_name=sname, header=None, dtype=str)
                if sdf.empty:
                    continue
                sheets[str(sname)] = [
                    ["" if pd.isna(v) else str(v).strip() for v in row]
                    for row in sdf.values.tolist()
                ]

    records: list[dict[str, Any]] = []
    for sname, srows in sheets.items():
        sn_low = sname.strip().lower()
        if sn_low in ("registered voters", "table of contents", "toc", "summary"):
            continue
        if len(srows) < 4:
            continue
        hdr_match = next(
            (
                (idx, uk)
                for idx, r in enumerate(srows[1:6], start=1)
                if (uk := _match_clarity_xls_subheader_unit(r)) is not None
            ),
            None,
        )
        if hdr_match is None:
            continue
        hdr_idx, unit_kind = hdr_match
        sub_row = srows[hdr_idx]
        cand_row = srows[hdr_idx - 1]
        contest_name = next((c for c in srows[0] if c), sname)

        width = max(len(sub_row), len(cand_row))
        ff_cand: list[str] = []
        last_c = ""
        for ci in range(width):
            cell = cand_row[ci].strip() if ci < len(cand_row) else ""
            if cell:
                last_c = cell
            ff_cand.append(last_c)

        cand_cols: dict[str, list[tuple[int, str, bool]]] = defaultdict(list)
        for ci in range(1, len(sub_row)):
            slabel = sub_row[ci].strip()
            s_low = re.sub(r"\s+", " ", slabel.lower())
            cand_cell = cand_row[ci].strip() if ci < len(cand_row) else ""
            cname = ff_cand[ci] if ci < len(ff_cand) else ""
            if not cname or cname.lower() in _CLARITY_SUMMARY_COL_TOKENS:
                continue
            if not s_low or s_low in _CLARITY_SUBHEADER_SKIP_TOKENS:
                continue
            if s_low == "total" and not cand_cell and cname in cand_cols:
                continue
            is_tot = s_low in _CLARITY_CHOICE_TOTAL_TOKENS
            cand_cols[cname].append((ci, _normalize_clarity_vote_type(slabel), is_tot))

        active_cols: list[tuple[int, str, str]] = []
        for cname_raw, col_list in cand_cols.items():
            non_tot = [(ci, vt) for ci, vt, is_t in col_list if not is_t]
            chosen = non_tot if non_tot else [(ci, vt) for ci, vt, _ in col_list[:1]]
            for ci, vt in chosen:
                active_cols.append((ci, cname_raw, vt))
        if not active_cols:
            continue

        for drow in srows[hdr_idx + 1 :]:
            if not drow or not drow[0].strip():
                continue
            unit_name = drow[0].strip()
            if re.match(r"^totals?\s*:?$", unit_name, re.IGNORECASE):
                continue
            jur_level, jur_name, prec_name = _resolve_clarity_unit_fields(
                unit_kind, unit_name, state_abbr
            )
            for ci, cname_raw, vtype in active_cols:
                if ci >= len(drow):
                    continue
                votes_val = _opt_int(drow[ci])
                if votes_val is None:
                    continue
                cand_clean, party = _split_trailing_party(cname_raw)
                records.append(
                    _build_clarity_enr_row(
                        vendor="clarity_detail_xls",
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        election_date=election_date,
                        state_abbr=state_abbr,
                        jurisdiction_name=jur_name,
                        precinct_name=prec_name,
                        contest_id=sname.strip(),
                        contest_name=contest_name,
                        choice_name=cand_clean or cname_raw,
                        party=party,
                        vote_type=vtype,
                        votes=int(votes_val),
                        jurisdiction_level=jur_level,
                        is_summary=False,
                    )
                )

    if not records:
        return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
    return finalize_enr_frame(records)


def parse_clarity_summary_json(
    raw_bytes: bytes,
    *,
    source_r2_key: str,
    state_abbr: str = "",
    election_date: str = "",
    source_trust: str = "official_or_primary",
    source_sha256: str = "",
) -> pd.DataFrame:
    """Parse Clarity ``_summary.json`` / ``summary.json`` into canonical ENR rows."""
    if not raw_bytes:
        return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
    try:
        obj = json.loads(raw_bytes.decode("utf-8-sig", errors="replace"))
    except json.JSONDecodeError:
        return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))

    contests_list: list[dict[str, Any]] = []
    if isinstance(obj, list):
        contests_list = [x for x in obj if isinstance(x, dict)]
    elif isinstance(obj, dict):
        for k in ("Contests", "contests", "Results", "results"):
            if isinstance(obj.get(k), list):
                contests_list = [x for x in obj[k] if isinstance(x, dict)]
                break

    records: list[dict[str, Any]] = []
    for item in contests_list:
        cname = str(item.get("C") or item.get("Name") or item.get("contest") or "").strip()
        if not cname:
            continue
        choices = item.get("CH") or item.get("Choices") or item.get("candidates") or []
        votes = item.get("V") or item.get("Votes") or []
        parties = item.get("P") or item.get("Parties") or []
        raw_pr = item.get("PR")
        if raw_pr is None:
            raw_pr = item.get("PrecinctsReporting")
        prec_rep = _opt_int(raw_pr)
        raw_tp = item.get("TP")
        if raw_tp is None:
            raw_tp = item.get("TotalPrecincts")
        prec_tot = _opt_int(raw_tp)
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            for ch in choices:
                cand = str(ch.get("Name") or ch.get("name") or ch.get("candidate") or "").strip()
                v_raw = ch.get("Votes")
                if v_raw is None:
                    v_raw = ch.get("votes")
                if v_raw is None:
                    v_raw = ch.get("TotalVotes")
                v_int = _opt_int(v_raw)
                if not cand or v_int is None:
                    continue
                cand_clean, p_trail = _split_trailing_party(cand)
                party = str(ch.get("Party") or ch.get("party") or p_trail or "").strip()
                records.append(
                    _build_clarity_enr_row(
                        vendor="clarity_summary_json",
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        election_date=election_date,
                        state_abbr=state_abbr,
                        jurisdiction_name=state_abbr.upper() or "Statewide",
                        precinct_name="",
                        contest_name=cname,
                        choice_name=cand_clean or cand,
                        party=party,
                        vote_type="total",
                        votes=int(v_int),
                        jurisdiction_level="statewide",
                        is_summary=True,
                        precincts_participating=prec_tot,
                        precincts_reported=prec_rep,
                    )
                )
        elif isinstance(choices, list) and isinstance(votes, list):
            for idx_ch, cand_raw in enumerate(choices):
                cand = str(cand_raw or "").strip()
                v_int = _opt_int(votes[idx_ch]) if idx_ch < len(votes) else None
                if not cand or v_int is None:
                    continue
                cand_clean, p_trail = _split_trailing_party(cand)
                p_val = (
                    str(parties[idx_ch]).strip()
                    if isinstance(parties, list) and idx_ch < len(parties) and parties[idx_ch]
                    else p_trail
                )
                records.append(
                    _build_clarity_enr_row(
                        vendor="clarity_summary_json",
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        election_date=election_date,
                        state_abbr=state_abbr,
                        jurisdiction_name=state_abbr.upper() or "Statewide",
                        precinct_name="",
                        contest_name=cname,
                        choice_name=cand_clean or cand,
                        party=p_val,
                        vote_type="total",
                        votes=int(v_int),
                        jurisdiction_level="statewide",
                        is_summary=True,
                        precincts_participating=prec_tot,
                        precincts_reported=prec_rep,
                    )
                )

    if not records:
        return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
    return finalize_enr_frame(records)


def _guard_clarity_detail_xml_payload(
    raw_bytes: bytes,
    *,
    source_r2_key: str,
    max_bytes: int = MAX_DECOMPRESSED_XML_BYTES,
) -> bytes:
    """Validate Clarity ``detail.xml`` or ``detailxml.zip`` against DTD/XXE and zip bombs."""
    if raw_bytes[:4] in (b"PK\x03\x04", b"PK00"):
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            xml_names = [
                n
                for n in zf.namelist()
                if not n.endswith("/")
                and not is_macos_junk_member(n)
                and n.lower().endswith(".xml")
            ]
            if not xml_names:
                return b""
            first_xml: bytes = b""
            remaining = max_bytes
            with tempfile.TemporaryDirectory(prefix="clarity_xml_chk_") as td_chk:
                td_root = Path(td_chk)
                for idx_x, xname in enumerate(xml_names):
                    _validate_archive_member_path(td_root, xname)
                    with zf.open(xname, "r") as xfh:
                        xbytes = _read_stream_bounded(
                            xfh, max_bytes=remaining, context=f"{source_r2_key}::{xname}"
                        )
                    remaining -= len(xbytes)
                    _decode_and_guard_xml_bytes(
                        xbytes,
                        source_r2_key=f"{source_r2_key}::{xname}",
                        max_decompressed_bytes=max_bytes,
                    )
                    if idx_x == 0:
                        first_xml = xbytes
            return first_xml
    _decode_and_guard_xml_bytes(
        raw_bytes, source_r2_key=source_r2_key, max_decompressed_bytes=max_bytes
    )
    return raw_bytes


def unpack_clarity_tar_bundle(
    tar_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    election_date: str = "",
    source_trust: str = "official_or_primary",
    max_total_bytes: int = MAX_TAR_BUNDLE_TOTAL_BYTES,
) -> dict[str, Any]:
    """Unpack Clarity tar/tar.gz bundles with nested ``<eid>`` ZIPs and ``_summary.json``.

    Deduplicates per ``<eid>`` directory by selecting the highest-fidelity format
    (``detailxml > detailtxt > detailxls > summary_csv > summary_json``), skips
    ``current_ver.txt`` / ``manifest.json`` / ``*_electionsettings.json``, and validates
    archive paths fail-closed.
    """
    p = Path(tar_path)
    skipped_members: list[dict[str, str]] = []
    conservation_mismatches: list[dict[str, Any]] = []
    frames: list[pd.DataFrame] = []
    elections_ingested = 0

    if not p.is_file() or p.stat().st_size == 0:
        return {
            "enr_df": pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS)),
            "elections_ingested": 0,
            "skipped_members": [],
            "conservation_mismatches": [],
        }

    _PRIORITY = {
        "detailxml": 1,
        "detailtxt": 2,
        "detailxls": 3,
        "summary_csv": 4,
        "summary_json": 5,
    }

    def _classify_clarity_member(member_name: str) -> str | None:
        base = member_name.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if (
            base in _CLARITY_SKIP_BASENAMES
            or base.endswith("_electionsettings.json")
            or base.endswith((".md", ".html", ".htm", ".png", ".jpg"))
        ):
            return None
        if base in ("detailxml.zip", "detail.xml") or base.endswith("_detailxml.zip"):
            return "detailxml"
        if base in ("detailtxt.zip", "detail.txt") or base.endswith("_detailtxt.zip"):
            return "detailtxt"
        if base in ("detailxls.zip", "detail.xls", "detail.xlsx") or base.endswith(
            "_detailxls.zip"
        ):
            return "detailxls"
        if base in ("summary.zip", "summary.csv") or base.endswith("_summary.zip"):
            return "summary_csv"
        if base.endswith("_summary.json") or base == "summary.json":
            return "summary_json"
        return None

    with tarfile.open(p, "r:*") as tf, tempfile.TemporaryDirectory(prefix="clarity_tar_") as td:
        td_root = Path(td)
        by_eid: dict[str, list[tuple[int, str, str, tarfile.TarInfo]]] = defaultdict(list)
        for member in tf.getmembers():
            if not member.isfile() or is_macos_junk_member(member.name):
                continue
            _validate_archive_member_path(td_root, member.name)
            kind_tok = _classify_clarity_member(member.name)
            if kind_tok is None:
                skipped_members.append({"member": member.name, "reason": "clarity_metadata_skip"})
                continue
            if member.size > MAX_TAR_MEMBER_BYTES:
                skipped_members.append({"member": member.name, "reason": "member_exceeds_limit"})
                continue
            norm = member.name.replace("\\", "/").strip("/")
            parent_dir = norm.rsplit("/", 1)[0] if "/" in norm else "__root__"
            by_eid[parent_dir].append((_PRIORITY[kind_tok], kind_tok, member.name, member))

        cumulative_bytes = 0
        for eid_dir, candidates in sorted(by_eid.items()):
            candidates.sort(key=lambda t: (t[0], t[2]))
            ingested_this_eid = False
            for _prio, kind_tok, mname, minfo in candidates:
                if ingested_this_eid:
                    skipped_members.append(
                        {"member": mname, "reason": f"dedup_lower_priority_in_{eid_dir}"}
                    )
                    continue
                fh = tf.extractfile(minfo)
                if fh is None:
                    continue
                rem_budget = max_total_bytes - cumulative_bytes
                raw_m = _read_stream_bounded(
                    fh,
                    max_bytes=min(MAX_TAR_MEMBER_BYTES, rem_budget),
                    context=mname,
                )
                mem_key = f"{source_r2_key}::{mname}"
                try:
                    if kind_tok == "detailxml":
                        safe_xml = _guard_clarity_detail_xml_payload(
                            raw_m,
                            source_r2_key=mem_key,
                            max_bytes=min(MAX_DECOMPRESSED_XML_BYTES, rem_budget),
                        )
                        cumulative_bytes += max(len(raw_m), len(safe_xml))
                        if not safe_xml:
                            part = pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
                        else:
                            part = parse_clarity_detail_xml(
                                safe_xml,
                                source_r2_key=mem_key,
                                state_abbr=state_abbr,
                                source_trust=source_trust,
                                source_sha256=source_sha256,
                            )
                            if election_date and not part.empty:
                                blank_dt = part["election_date"].fillna("").astype(str).eq("")
                                if blank_dt.any():
                                    part.loc[blank_dt, "election_date"] = election_date
                    elif kind_tok == "detailtxt":
                        eff_txt: bytes | None = raw_m
                        if raw_m[:4] in (b"PK\x03\x04", b"PK00"):
                            eff_txt = _extract_clarity_zip_member(
                                raw_m,
                                exts=(".txt",),
                                max_bytes=min(MAX_TAR_MEMBER_BYTES, rem_budget),
                                context=mem_key,
                            )
                        cumulative_bytes += max(len(raw_m), len(eff_txt or b""))
                        if eff_txt is None:
                            part = pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
                        else:
                            part = parse_clarity_detail_txt(
                                eff_txt,
                                source_r2_key=mem_key,
                                state_abbr=state_abbr,
                                election_date=election_date,
                                source_trust=source_trust,
                                source_sha256=source_sha256,
                            )
                    elif kind_tok == "detailxls":
                        eff_xls: bytes | None = raw_m
                        if (
                            raw_m[:4] in (b"PK\x03\x04", b"PK00")
                            and b"xl/workbook.xml" not in raw_m[:8192]
                        ):
                            eff_xls = _extract_clarity_zip_member(
                                raw_m,
                                exts=(".xls", ".xlsx"),
                                max_bytes=min(MAX_TAR_MEMBER_BYTES, rem_budget),
                                context=mem_key,
                            )
                        cumulative_bytes += max(len(raw_m), len(eff_xls or b""))
                        if eff_xls is None:
                            part = pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
                        else:
                            part = parse_clarity_detail_xls(
                                eff_xls,
                                source_r2_key=mem_key,
                                state_abbr=state_abbr,
                                election_date=election_date,
                                source_trust=source_trust,
                                source_sha256=source_sha256,
                            )
                    elif kind_tok == "summary_csv":
                        eff_csv: bytes | None = raw_m
                        if raw_m[:4] in (b"PK\x03\x04", b"PK00"):
                            eff_csv = _extract_clarity_zip_member(
                                raw_m,
                                exts=(".csv",),
                                max_bytes=min(MAX_TAR_MEMBER_BYTES, rem_budget),
                                context=mem_key,
                            )
                        cumulative_bytes += max(len(raw_m), len(eff_csv or b""))
                        if eff_csv is None:
                            part = pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))
                        else:
                            part = parse_clarity_summary_csv(
                                eff_csv,
                                source_r2_key=mem_key,
                                state_abbr=state_abbr,
                                source_trust=source_trust,
                                source_sha256=source_sha256,
                            )
                            if election_date and not part.empty:
                                blank_dt = part["election_date"].fillna("").astype(str).eq("")
                                if blank_dt.any():
                                    part.loc[blank_dt, "election_date"] = election_date
                    else:
                        cumulative_bytes += len(raw_m)
                        part = parse_clarity_summary_json(
                            raw_m,
                            source_r2_key=mem_key,
                            state_abbr=state_abbr,
                            election_date=election_date,
                            source_trust=source_trust,
                            source_sha256=source_sha256,
                        )
                except ValueError as exc:
                    if any(
                        tok in str(exc)
                        for tok in (
                            "unsafe_xml",
                            "decompression_limit_exceeded",
                            "Unsafe archive member path",
                        )
                    ):
                        raise
                    skipped_members.append(
                        {"member": mname, "reason": sanitize_preview_text(str(exc))[:100]}
                    )
                    continue
                except Exception as exc:
                    skipped_members.append(
                        {"member": mname, "reason": sanitize_preview_text(str(exc))[:100]}
                    )
                    continue

                if part is not None and not part.empty:
                    mm = reconcile_vote_type_totals(part)
                    if mm:
                        conservation_mismatches.append({"member": mname, "mismatch_count": len(mm)})
                    frames.append(part)
                    elections_ingested += 1
                    ingested_this_eid = True
                else:
                    skipped_members.append({"member": mname, "reason": "empty_clarity_member"})

    if not frames:
        return {
            "enr_df": pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS)),
            "elections_ingested": 0,
            "skipped_members": skipped_members,
            "conservation_mismatches": conservation_mismatches,
        }
    combined = finalize_enr_frame(pd.concat(frames, ignore_index=True))
    return {
        "enr_df": combined,
        "elections_ingested": elections_ingested,
        "skipped_members": skipped_members,
        "conservation_mismatches": conservation_mismatches,
    }


# ---- Compact OpenElections CSV tar bundles (oe_sources_* gated) -----------

_OE_GATED_MEGA_TAR_RE = re.compile(
    r"(?:^|/)(?:oe_sources_|openelections[-_]sources[-_])",
    re.IGNORECASE,
)
_OE_SUMMARY_ROW_RE = re.compile(
    r"^(?:ballots?\s+cast|registered\s+voters?|over\s*votes?|under\s*votes?|"
    r"total\s+ballots?(?:\s+cast)?|blank\s+ballots?|spoiled\s+ballots?)$",
    re.IGNORECASE,
)


def is_gated_oe_sources_tar(r2_key: str) -> bool:
    """Return True for ``oe_sources_*`` mega-tars gated per A2."""
    norm = (r2_key or "").replace("\\", "/")
    return _OE_GATED_MEGA_TAR_RE.search(norm) is not None


def tag_openelections_summary_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Tag OpenElections summary rows with ``is_summary_row`` to prevent double-counting."""
    out = df.copy()
    mask = pd.Series(False, index=out.index, dtype=bool)
    for col in out.columns:
        low_c = normalize_col_name(str(col))
        if low_c in ("office", "contest", "contest_name", "candidate", "candidate_name", "choice"):
            vals = out[col].fillna("").astype(str).str.strip()
            mask = mask | vals.str.match(_OE_SUMMARY_ROW_RE)
    out["is_summary_row"] = mask
    return out


def unpack_openelections_tar_bundle(
    tar_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "open_academic_civic",
    max_total_bytes: int = MAX_TAR_BUNDLE_TOTAL_BYTES,
) -> dict[str, Any]:
    """Unpack compact OpenElections CSV tar bundles (skipping ``.md``, gating ``oe_sources_*``).

    Explicitly tags summary rows (``Ballots Cast``, ``Registered Voters``, ``Over Votes``,
    ``Under Votes``) with ``is_summary_row=True`` and enforces cumulative byte caps and
    PII column gating fail-closed.
    """
    if is_gated_oe_sources_tar(source_r2_key):
        raise ValueError(f"oe_sources_mega_tar_gated: refusing {source_r2_key!r}")

    p = Path(tar_path)
    frames: list[pd.DataFrame] = []
    pii_blocked: list[str] = []
    skipped_members: list[dict[str, str]] = []
    members_ingested = 0
    cumulative_bytes = 0

    with tarfile.open(p, "r:*") as tf, tempfile.TemporaryDirectory(prefix="oe_tar_") as td:
        td_root = Path(td)
        for member in tf.getmembers():
            if not member.isfile() or is_macos_junk_member(member.name):
                continue
            _validate_archive_member_path(td_root, member.name)
            base = member.name.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if base.endswith((".md", ".rst", ".txt", ".json", ".yml", ".yaml", ".py", ".sh")) or (
                base in ("readme", "license", "notice") or base.startswith(".")
            ):
                skipped_members.append({"member": member.name, "reason": "oe_non_csv_doc"})
                continue
            if not base.endswith((".csv", ".csv.gz")):
                skipped_members.append({"member": member.name, "reason": "oe_unsupported_ext"})
                continue
            if member.size > MAX_TAR_MEMBER_BYTES:
                skipped_members.append({"member": member.name, "reason": "member_exceeds_limit"})
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue
            rem = max_total_bytes - cumulative_bytes
            raw_m = _read_stream_bounded(
                fh, max_bytes=min(MAX_TAR_MEMBER_BYTES, rem), context=member.name
            )
            raw_b = _decompress_member_bytes(
                raw_m,
                max_bytes=min(MAX_TAR_MEMBER_BYTES, rem),
                context=member.name,
            )
            cumulative_bytes += len(raw_b)
            text = decode_text_bytes(raw_b)
            if not text.strip():
                skipped_members.append({"member": member.name, "reason": "empty_csv"})
                continue
            try:
                raw_df = pd.read_csv(
                    io.StringIO(text),
                    dtype=str,
                    keep_default_na=False,
                )
            except Exception as exc:
                skipped_members.append(
                    {"member": member.name, "reason": sanitize_preview_text(str(exc))[:100]}
                )
                continue
            if raw_df.empty:
                skipped_members.append({"member": member.name, "reason": "empty_csv"})
                continue
            raw_df.columns = [
                normalize_col_name(str(c)) or f"col_{i}" for i, c in enumerate(raw_df.columns)
            ]
            pii_dec = classify_pii_columns(
                list(raw_df.columns),
                r2_key=source_r2_key,
                allowlist_key=member.name,
                enforce_license_gate=False,
            )
            indiv_pii = has_individual_pii(
                list(raw_df.columns),
                r2_key=source_r2_key,
                allowlist_key=member.name,
                enforce_license_gate=False,
            )
            if not pii_dec.get("admissible") or indiv_pii.get("has_pii"):
                blocked_c = list(pii_dec.get("real_pii_cols") or indiv_pii.get("pii_columns") or [])
                pii_blocked.append(member.name)
                skipped_members.append(
                    {
                        "member": member.name,
                        "reason": f"pii_col_gate:{','.join(blocked_c[:3])}",
                    }
                )
                continue
            raw_df, _ = sanitize_dataframe_for_silver(
                raw_df, pii_dec, context=f"{source_r2_key}::{member.name}"
            )
            raw_df = tag_openelections_summary_rows(raw_df)
            raw_df = normalize_empty_strings_to_null(raw_df, exclude_cols=["is_summary_row"])
            raw_df["_source_r2_key"] = source_r2_key
            raw_df["_source_sha256"] = source_sha256
            raw_df["_source_member"] = member.name
            raw_df["_source_trust"] = source_trust
            frames.append(raw_df)
            members_ingested += 1

    combined = pd.concat(frames, ignore_index=True, sort=False) if frames else pd.DataFrame()
    return {
        "tabular_df": combined,
        "members_ingested": members_ingested,
        "pii_blocked_members": pii_blocked,
        "skipped_members": skipped_members,
    }


# ---- Read-only SQLite3 (.sqlite3.gz / .sqlite) extractor ------------------


def _quote_sqlite_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def unpack_sqlite_gz_to_frames(
    sqlite_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "official_or_primary",
    max_decompressed_bytes: int = MAX_SQLITE_DECOMPRESSED_BYTES,
    max_rows_per_table: int = 2_000_000,
) -> dict[str, Any]:
    """Decompress ``.sqlite3.gz``/``.sqlite`` boundedly, open read-only, and PII-gate each table.

    Uses ``sqlite3.connect(f"file:{path}?mode=ro", uri=True)`` with ``PRAGMA query_only = ON``.
    Inspects every user table's columns via ``pii_policy`` (``has_individual_pii`` and
    ``classify_pii_columns``); fails closed by skipping any PII-tainted table while emitting
    clean tables.
    """
    p = Path(sqlite_path)
    if not p.is_file():
        raise FileNotFoundError(f"SQLite source not found: {p.name}")
    for seg in Path(p.name).parts:
        if seg in ("..", "") or "/" in seg or "\\" in seg:
            raise ValueError(f"Unsafe SQLite filename: {p.name!r}")

    tables: dict[str, pd.DataFrame] = {}
    pii_blocked_tables: list[dict[str, Any]] = []
    skipped_tables: list[dict[str, str]] = []

    with tempfile.TemporaryDirectory(prefix="sqlite_ro_") as td:
        td_root = Path(td).resolve()
        with p.open("rb") as fh:
            magic = fh.read(16)
        if magic[:2] == b"\x1f\x8b":
            db_path = (td_root / "payload.sqlite3").resolve()
            if db_path.parent != td_root:
                raise ValueError("Unsafe SQLite temp extraction path")
            with gzip.open(p, "rb") as gzf, db_path.open("wb") as out_fh:
                _copy_stream_bounded(
                    gzf,
                    out_fh,
                    max_bytes=max_decompressed_bytes,
                    context=source_r2_key,
                    error_prefix="sqlite_decompression_limit_exceeded",
                )
        else:
            if p.stat().st_size > max_decompressed_bytes:
                raise ValueError(
                    f"sqlite_size_limit_exceeded({source_r2_key}): "
                    f"{p.stat().st_size} > {max_decompressed_bytes}"
                )
            db_path = p.resolve()

        with db_path.open("rb") as check_fh:
            db_magic = check_fh.read(16)
        if db_magic != b"SQLite format 3\x00":
            raise ValueError(f"invalid_sqlite_magic({source_r2_key})")

        uri = f"file:{_url_quote(str(db_path), safe='/')}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            conn.execute("PRAGMA query_only = ON")
            cur = conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            table_names = [str(r[0]) for r in cur.fetchall() if r and r[0]]
            for tname in table_names:
                q_tname = _quote_sqlite_ident(tname)
                col_rows = conn.execute(f"PRAGMA table_info({q_tname})").fetchall()
                cols = [str(r[1]) for r in col_rows if len(r) >= 2]
                if not cols:
                    skipped_tables.append({"table": tname, "reason": "no_columns"})
                    continue

                table_key = f"{source_r2_key}::{tname}"
                pii_dec = classify_pii_columns(
                    cols,
                    r2_key=source_r2_key,
                    allowlist_key=tname,
                    enforce_license_gate=False,
                )
                indiv_pii = has_individual_pii(
                    cols,
                    r2_key=source_r2_key,
                    allowlist_key=tname,
                    enforce_license_gate=False,
                )
                if not pii_dec.get("admissible") or indiv_pii.get("has_pii"):
                    blocked_c = list(
                        pii_dec.get("real_pii_cols") or indiv_pii.get("pii_columns") or []
                    )
                    pii_blocked_tables.append(
                        {
                            "table": tname,
                            "reason": str(pii_dec.get("reason") or "pii_col_gate"),
                            "blocked_columns": blocked_c,
                        }
                    )
                    continue

                cnt_row = conn.execute(f"SELECT COUNT(*) FROM {q_tname}").fetchone()
                row_cnt = int(cnt_row[0]) if cnt_row else 0
                if row_cnt == 0:
                    skipped_tables.append({"table": tname, "reason": "empty_table"})
                    continue
                if row_cnt > max_rows_per_table:
                    skipped_tables.append({"table": tname, "reason": f"exceeds_max_rows:{row_cnt}"})
                    continue

                data_cur = conn.execute(f"SELECT * FROM {q_tname}")
                raw_rows = data_cur.fetchall()
                df = pd.DataFrame(raw_rows, columns=cols)
                df.columns = [
                    normalize_col_name(str(c)) or f"col_{i}" for i, c in enumerate(df.columns)
                ]
                if _dataframe_has_ssn_values(df):
                    pii_blocked_tables.append(
                        {
                            "table": tname,
                            "reason": "pii_ssn_value_gate",
                            "blocked_columns": [],
                        }
                    )
                    continue
                if is_ballot_level_cvr_dataframe(df):
                    skipped_tables.append({"table": tname, "reason": "ballot_level_cvr_blocked"})
                    continue
                df, _ = sanitize_dataframe_for_silver(df, pii_dec, context=table_key)
                df = normalize_empty_strings_to_null(df)
                df["_source_r2_key"] = source_r2_key
                df["_source_sha256"] = source_sha256
                df["_source_table"] = tname
                df["_source_trust"] = source_trust
                tables[tname] = df
        finally:
            conn.close()

    return {
        "tables": tables,
        "pii_blocked_tables": pii_blocked_tables,
        "skipped_tables": skipped_tables,
    }
