"""Bounded 64 KiB peek-and-hash schema profiler and DRY router for raw R2 archives.

Reuses existing eavs_clc primitives:
- ``companions.common.assert_disk_headroom``
- ``companions.intake.registry`` (PII regexes, normalized column signatures, adapter routing)
- ``companions.intake.oracle`` (KNOWN_MISLABELED_MIRROR_KEYS, PII zip members)
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from dataclasses import asdict, dataclass
import gzip
import io
import json
from pathlib import Path
import re
import struct
import subprocess
from typing import Any
import zipfile
import zlib

import pandas as pd

from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.intake.oracle import (
    detect_pii_zip_members,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.pii_policy import check_catalog_record_pii_gate
from r2_silver_intake.intake.registry import (
    AdapterRoute,
    canonical_header_sig,
    default_adapter_specs,
    detect_pii_columns,
    route_probe_record,
    should_suppress_remap_route,
)
from r2_silver_intake.intake.writers import write_schema_catalog
from r2_silver_intake.io_utils import detect_bomless_utf16

DEFAULT_PEEK_BYTES: int = 65_536
MIN_INTAKE_FREE_DISK_GIB: float = 22.0
_XML_ROOT_RE = re.compile(r"<([A-Za-z_][A-Za-z0-9_:\-]*)\b")
_HTML_GATE_RE = re.compile(r"<!doctype\s+html|<html\b", re.I)
_DOMINION_4ROW_TOKENS = ("cast vote record", "tabulator", "batch", "record id", "precinct")
_ESS_HEADER_TOKENS = ("cast vote record", "precinct", "ballot style")
_SUBTOTAL_RE = re.compile(r"^(total|subtotal|grand\s+total)\b", re.I)
_ARLO_SECTION_RE = re.compile(r"^\s*#{4,}")
_NOAA_STATION_RE = re.compile(r"^US(?=.*\d)[A-Z0-9]{9}$")
_CENSUS_GEOID_RE = re.compile(r"^(?:\d{11,15}|\d{5})$")
_YYYYMMDD_RE = re.compile(r"^(?:18|19|20|21)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SLASH_DATE_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$")
_INT_CELL_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_CELL_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?$")
_COMMA_NUM_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_BOOL_CELL_RE = re.compile(r"^(?:true|false|yes|no|y|n)$", re.I)
_CODE_CELL_RE = re.compile(r"^[A-Za-z0-9_\-\.]+$")
_DATA_TYPES_FOR_HEADER_CHECK: frozenset[str] = frozenset(
    {"int", "float", "comma_num", "date", "station_id"}
)
_CANDIDATE_DELIMITERS: tuple[str, ...] = (",", "\t", "|", ";")


@dataclass(frozen=True)
class CsvDialectProbe:
    """Pure-Python CleverCSV pattern×type dialect and header discrimination result."""

    delimiter: str
    header_row_index: int
    header_row_span: int
    has_header: bool
    columns: tuple[str, ...]
    vendor_hint: str
    pattern_score: float
    type_score: float
    runner_up_margin: float
    is_ambiguous: bool
    is_multi_section: bool
    has_trailing_comma: bool


@dataclass(frozen=True)
class ProbeResult:
    """One deterministic schema-catalog row per raw object (zero raw voter data)."""

    r2_key: str
    sha256: str
    source_group: str
    source_slug: str
    license_class: str
    stored_bytes: int
    raw_bytes: int
    declared_ext: str
    detected_format: str
    encoding: str
    delimiter: str
    has_bom: bool
    header_row_index: int
    header_row_span: int
    col_count: int
    header_sig: str
    columns_json: str
    vendor_hint: str
    quarantine_reason: str
    pii_columns_json: str
    route: AdapterRoute
    source_trust: str
    sample_preview: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _declared_ext(key: str) -> str:
    name = key.rsplit("/", 1)[-1].lower()
    if name.endswith(".tar.gz"):
        return ".tar.gz"
    if name.endswith(".gz"):
        base = name[:-3]
        if "." in base:
            return "." + base.rsplit(".", 1)[1] + ".gz"
        return ".gz"
    if ".part" in name:
        return ".partNNN"
    if "." in name:
        return "." + name.rsplit(".", 1)[1]
    return ""


def _infer_source_trust(r2_key: str, source_group: str) -> str:
    low = f"{r2_key} {source_group}".lower()
    if "votedatabase" in low or "hcr_mirror" in low or "activist" in low:
        return "unverified_third_party_mirror"
    if any(t in low for t in ("openelections", "medsl", "fairvote", "rdh", "census", "eac")):
        return "civic_or_academic_reference"
    return "official_or_primary"


def _decompress_gzip_prefix(raw: bytes, max_out: int = DEFAULT_PEEK_BYTES) -> bytes:
    """Decompress the start of a possibly-truncated gzip stream cleanly."""
    try:
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out = dec.decompress(raw, max_out)
        if out:
            return out
    except zlib.error:
        pass
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
            return gz.read(max_out)
    except (OSError, EOFError, zlib.error):
        return b""


_NON_TABULAR_TEXT_EXTS: frozenset[str] = frozenset(
    {
        ".qmd",
        ".md",
        ".markdown",
        ".log",
        ".py",
        ".yml",
        ".yaml",
        ".js",
        ".css",
        ".sh",
        ".sql",
        ".r",
        ".png",
        ".jpg",
        ".tex",
    }
)
_NON_TABULAR_BASENAMES: frozenset[str] = frozenset(
    {
        "license",
        "license.txt",
        "license.md",
        "copying",
        "copying.txt",
        "notice",
        "notice.txt",
        "partial_movie_file_list.txt",
        "enr_pr26.txt",
        "readme.txt",
        "readme.md",
    }
)
_PROSE_KEY_MARKERS = ("documentation", "codebook", "_doc.txt", "readme", "write_up", "write-up")
_SANITIZE_HOME_RE = re.compile("/" + "(?:Users|home)" + r"/[^\s\"'<>]+")
_SANITIZE_TMP_RE = re.compile("/" + "(?:private/)?" + "tmp" + r"(?:/[^\s\"'<>]*)?")
_SANITIZE_DOT_RE = re.compile(r"\." + "(?:gemini|anti" + "gravity)" + r"(?:\b|/[^\s\"'<>]*)")
_SANITIZE_TILDE_RE = re.compile("~" + r"/[^\s\"'<>]*")
_SANITIZE_SECRET_RE = re.compile(r"(?:R2_ADMIN_TOKEN|API_GOV)\s*=\s*\S+")


def sanitize_preview_text(text: str) -> str:
    """Redact any local host paths or inline secrets from probed preview strings."""
    if not text:
        return ""
    out = _SANITIZE_HOME_RE.sub("<REDACTED_LOCAL_PATH>", text)
    out = _SANITIZE_TMP_RE.sub("<REDACTED_TMP_PATH>", out)
    out = _SANITIZE_DOT_RE.sub("<REDACTED_DOT_DIR>", out)
    out = _SANITIZE_TILDE_RE.sub("<REDACTED_HOME_PATH>", out)
    out = _SANITIZE_SECRET_RE.sub("<REDACTED_SECRET>", out)
    return out


_R_SERIALIZATION_EXTS: tuple[str, ...] = (".rds", ".rda", ".rdata")
_R_SERIALIZATION_MAGIC: tuple[bytes, ...] = (
    b"RDX2",
    b"RDX3",
    b"RDA2",
    b"RDA3",
    b"RDB2",
    b"RDB3",
    b"X\n\x00\x00",
    b"B\n\x02\x00\x00\x00",
    b"B\n\x03\x00\x00\x00",
)
_STATA_LEGACY_RELEASES: frozenset[int] = frozenset({105, 108, 110, 111, 113, 114, 115})
_KML_TAG_RE = re.compile(rb"<(?:[A-Za-z0-9_.-]+:)?kml\b", re.IGNORECASE)
_ZIP_LFH_SIG = b"PK\x03\x04"
_ZIP_LFH_STRUCT = struct.Struct("<4sHHHHHIIIHH")


def _strip_compression_exts(low_key: str) -> str:
    s = low_key
    for ext in (".gz", ".bz2", ".xz"):
        if s.endswith(ext):
            s = s[: -len(ext)]
    return s


def _is_r_serialization_payload(data: bytes, low_key: str) -> bool:
    """Detect R ``.rds`` / ``.rda`` / ``.rdata`` binary serialization payloads."""
    if _strip_compression_exts(low_key).endswith(_R_SERIALIZATION_EXTS):
        return True
    return any(data.startswith(sig) for sig in _R_SERIALIZATION_MAGIC)


def _is_stata_dta_payload(data: bytes, low_key: str) -> bool:
    """Detect Stata ``.dta`` payloads (XML ``<stata_dta>`` 117+ and legacy binary <=115)."""
    stripped = data[:128].lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<stata_dta>"):
        return True
    if (
        len(data) >= 16
        and data[0] in _STATA_LEGACY_RELEASES
        and data[1] in (1, 2)
        and data[2] == 1
        and data[3] == 0
    ):
        return True
    return _strip_compression_exts(low_key).endswith(".dta") and len(data) >= 4 and data[0] == 0x73


def _extract_zip_lfh_filenames(data: bytes, *, max_names: int = 12) -> list[str]:
    """Boundedly extract visible filenames from ZIP Local File Headers (``PK\\x03\\x04``).

    Operates strictly on the already-fetched byte prefix without seeking the Central
    Directory or performing additional network I/O.
    """
    names: list[str] = []
    seen: set[str] = set()
    n = len(data)
    pos = 0
    steps = 0
    while pos < n and len(names) < max_names and steps < 256:
        steps += 1
        idx = data.find(_ZIP_LFH_SIG, pos)
        if idx < 0 or idx + _ZIP_LFH_STRUCT.size > n:
            break
        (
            _sig,
            _ver,
            flags,
            _method,
            _mtime,
            _mdate,
            _crc,
            comp_size,
            _uncomp_size,
            fname_len,
            extra_len,
        ) = _ZIP_LFH_STRUCT.unpack_from(data, idx)
        name_start = idx + _ZIP_LFH_STRUCT.size
        name_end = name_start + fname_len
        if fname_len == 0 or fname_len > 512 or name_end > n:
            pos = idx + 4
            continue
        raw_name = data[name_start:name_end]
        try:
            member = raw_name.decode("utf-8" if (flags & 0x0800) else "cp437", errors="replace")
        except LookupError:
            member = raw_name.decode("utf-8", errors="replace")
        member = member.strip()
        if member and not any(ord(ch) < 32 for ch in member) and member not in seen:
            seen.add(member)
            names.append(member)
        next_pos = name_end + extra_len
        if not (flags & 0x0008) and comp_size > 0 and next_pos + comp_size <= n:
            next_pos += comp_size
        pos = max(idx + 4, next_pos)
    return names


def sniff_magic_format(data: bytes, r2_key: str = "") -> str:
    """Detect true container/payload format from magic bytes before trusting extensions."""
    low_key = r2_key.lower()
    if low_key.endswith((".odcs.json", ".odcs.json.gz")):
        return "control"
    if low_key.endswith(".parquet") or data[:4] == b"PAR1":
        return "parquet"
    if _is_r_serialization_payload(data, low_key):
        return "binary"
    if _is_stata_dta_payload(data, low_key):
        return "stata_dta"
    if data[:4] == b"%PDF":
        return "pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:6] == b"\xfd7zXZ\x00":
        return "xz"
    if data[:3] == b"BZh":
        return "bzip2"
    if data[:16] == b"SQLite format 3\x00":
        if low_key.endswith((".gpkg", ".gpkg.gz")) or (len(data) >= 72 and data[68:72] == b"GPKG"):
            return "gpkg"
        return "sqlite"
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "xls"
    if data[:4] in (b"PK\x03\x04", b"PK00"):
        # Distinguish OOXML (.xlsx/.docx) from generic/spanned ZIP via ZipFile when available.
        if low_key.endswith((".xlsx", ".xlsm")):
            return "xlsx"
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
                if "xl/workbook.xml" in names:
                    return "xlsx"
                if "word/document.xml" in names:
                    return "docx"
        except zipfile.BadZipFile:
            pass
        return "zip"
    if data[:2] == b"\x1f\x8b":
        if low_key.endswith(".tar.gz") or low_key.endswith(".tgz"):
            return "tar.gz"
        inner = _decompress_gzip_prefix(data, max_out=8192)
        if len(inner) >= 262 and inner[257:262] == b"ustar":
            return "tar.gz"
        if inner:
            inner_key = low_key[:-3] if low_key.endswith(".gz") else low_key
            return sniff_magic_format(inner, inner_key)
        return "gzip"
    if len(data) >= 262 and data[257:262] == b"ustar":
        return "tar"

    # Guard against raw binary payloads (e.g., .rds, .dta), while permitting UTF-16 text
    # both with explicit BOM and BOM-less alternating-NUL streams (e.g., HI UTF-16LE exports).
    is_utf16_bom = data[:2] in (b"\xff\xfe", b"\xfe\xff")
    bomless_utf16 = None if is_utf16_bom else detect_bomless_utf16(data)
    sample_head = data[:4096]
    if (
        not is_utf16_bom
        and bomless_utf16 is None
        and sample_head
        and (sample_head.count(b"\x00") / len(sample_head)) > 0.005
    ):
        return "binary"

    if is_utf16_bom or bomless_utf16 is not None:
        enc = "utf-16" if is_utf16_bom else bomless_utf16
        try:
            decoded_head = (
                sample_head.decode(enc, errors="ignore")
                .lstrip("\ufeff")
                .replace("\x00", "")
                .encode("utf-8")
            )
            sample_head = decoded_head
        except UnicodeDecodeError:
            return "binary"

    # Reject control-plane JSON summaries and non-tabular text docs/logs before payload sniffing.
    raw_basename = low_key.rsplit("/", 1)[-1]
    base_no_gz = raw_basename[:-3] if raw_basename.endswith(".gz") else raw_basename
    if base_no_gz.startswith("harvest_summary") and base_no_gz.endswith(".json"):
        return "control"
    if base_no_gz in _NON_TABULAR_BASENAMES:
        return "text_doc"

    # Text-based formats
    stripped = sample_head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped[:1] in (b"{", b"["):
        if b'"FeatureCollection"' in sample_head or b"'FeatureCollection'" in sample_head:
            return "geojson"
        return "json"
    if stripped.startswith(b"<?xml") or (
        stripped[:1] == b"<" and not _HTML_GATE_RE.search(stripped[:256].decode("utf-8", "ignore"))
    ):
        if _KML_TAG_RE.search(stripped[:2048]):
            return "kml"
        return "xml"
    if _HTML_GATE_RE.search(stripped[:512].decode("utf-8", "ignore")):
        return "html"

    # Do not misclassify Markdown/Quarto prose, LaTeX, codebooks, logs, or source code as CSV.
    dec_ext = _declared_ext(r2_key)
    if dec_ext in _NON_TABULAR_TEXT_EXTS:
        return "text_doc"
    if any(m in low_key for m in _PROSE_KEY_MARKERS) or stripped.startswith(
        (b"\\section", b"\\subsection")
    ):
        return "text_doc"

    if b"," in sample_head or b"\t" in sample_head or b"|" in sample_head or b";" in sample_head:
        if sample_head.count(b"\t") > sample_head.count(b",") and sample_head.count(b"\t") >= 2:
            return "tsv"
        return "csv"
    return "binary"


def _classify_cell_type(cell: str) -> str:
    """Classify a stripped cell string into a coarse CleverCSV type token."""
    s = cell.strip()
    if not s:
        return "empty"
    if _NOAA_STATION_RE.match(s):
        return "station_id"
    if _YYYYMMDD_RE.match(s) or _ISO_DATE_RE.match(s) or _SLASH_DATE_RE.match(s):
        return "date"
    if _INT_CELL_RE.match(s):
        return "int"
    if _FLOAT_CELL_RE.match(s):
        return "float"
    if _COMMA_NUM_RE.match(s):
        return "comma_num"
    if _BOOL_CELL_RE.match(s):
        return "bool"
    if _CODE_CELL_RE.match(s):
        return "code"
    return "text"


def _is_year_header_token(cell: str) -> bool:
    s = cell.strip()
    return len(s) == 4 and s.isdigit() and 1900 <= int(s) <= 2099


def _parse_sample_rows(
    lines: Sequence[str],
    delimiter: str,
    *,
    max_rows: int = 30,
) -> list[list[str]]:
    """Parse non-empty sample lines with ``csv.reader`` handling quoted fields cleanly."""
    rows: list[list[str]] = []
    for ln in lines:
        if not ln.strip():
            continue
        try:
            row = next(csv.reader([ln], delimiter=delimiter))
        except csv.Error:
            row = []
        if not any(c.strip() for c in row):
            continue
        rows.append(row)
        if len(rows) >= max_rows:
            break
    return rows


def _clevercsv_scores(rows: Sequence[Sequence[str]]) -> tuple[float, float, float]:
    """Compute pure-Python CleverCSV pattern score ``P``, type score ``T``, and ``Q``."""
    valid = [r for r in rows if r]
    if not valid:
        return (0.0, 0.0, 0.0)

    has_trailing_comma = (
        len(valid) >= 2 and len(valid[0]) >= 2 and _detect_trailing_comma(valid[0], valid[1:])
    )
    if has_trailing_comma:
        hdr_len = len(valid[0])
        eval_rows: list[Sequence[str]] = [
            r[:-1] if (idx > 0 and len(r) == hdr_len + 1 and not r[-1].strip()) else r
            for idx, r in enumerate(valid)
        ]
    else:
        eval_rows = list(valid)

    lengths = [len(r) for r in eval_rows]
    counts = Counter(lengths)
    modal_len, modal_freq = counts.most_common(1)[0]
    if modal_len < 2:
        return (0.0, 0.0, 0.0)

    n_rows = len(eval_rows)
    n_distinct = len(counts)
    len_factor = (modal_len - 1) / float(modal_len)
    consistency = modal_freq / float(n_rows)
    # Gently penalize extra row-length buckets without letting a uniform trailing-comma
    # N vs N+1 header/body pair collapse below a spurious 2-col delimiter.
    pattern_score = consistency * len_factor / (1.0 + 0.25 * (n_distinct - 1))

    # Exclude a header-like Row 0 from column-type scoring on short tables so text column
    # names do not dilute body homogeneity below a bogus delimiter split.
    type_rows = (
        eval_rows[1:]
        if (
            len(valid) >= 2
            and len(valid[0]) >= 2
            and _row_looks_header(valid[0]) > 1.5
            and not _detect_headerless_row0(valid[0], valid[1:])
        )
        else eval_rows
    )

    # Compute column-wise modal cell-type homogeneity across non-empty cells.
    max_cols = max(lengths)
    total_non_empty = 0
    modal_matches = 0
    for col_idx in range(max_cols):
        type_counts: Counter[str] = Counter()
        for r in type_rows:
            if col_idx >= len(r):
                continue
            ctype = _classify_cell_type(r[col_idx])
            if ctype == "empty":
                continue
            type_counts[ctype] += 1
        if type_counts:
            col_total = sum(type_counts.values())
            col_modal = type_counts.most_common(1)[0][1]
            total_non_empty += col_total
            modal_matches += col_modal

    type_score = (modal_matches / float(total_non_empty)) if total_non_empty > 0 else 0.0
    combined = pattern_score * max(1e-10, type_score)
    return (pattern_score, type_score, combined)


def _row_looks_header(cells: Sequence[str]) -> float:
    """Score a candidate row as a table header (inspired by CleverCSV row-pattern scoring)."""
    non_empty = [c.strip() for c in cells if c.strip()]
    if len(non_empty) < 2:
        return -1.0
    alpha = sum(1 for c in non_empty if any(ch.isalpha() for ch in c))
    numeric = sum(1 for c in non_empty if re.fullmatch(r"[\-+]?[\d,]+(\.\d+)?%?", c) is not None)
    unique_ratio = len(set(c.lower() for c in non_empty)) / len(non_empty)
    fill_ratio = len(non_empty) / max(len(cells), 1)
    return (
        (alpha / len(non_empty)) * 2.0
        + unique_ratio
        + fill_ratio
        - (numeric / len(non_empty)) * 2.0
    )


def _detect_headerless_row0(
    row0: Sequence[str],
    data_rows: Sequence[Sequence[str]],
) -> bool:
    """Return True when ``row0`` clearly represents data rather than column names.

    Catches:
    - NOAA GHCN station IDs (``US[A-Z0-9]{9}``) and ``YYYYMMDD`` dates in row 0.
    - Pure-numeric rows (all non-empty cells numeric, or >= 40% non-year numeric tokens).
    - NYC repeated key-value prefixes (``row0[:k] == row1[:k]`` for ``k >= 3``) or repeated
      key columns paired with aligned numeric values.
    - Row-0 type signature matching the data body when row 0 contains data-typed tokens
      (int/float/comma_num/date/station_id/bool, excluding standalone 4-digit year headers).
    """
    r0 = [c.strip() for c in row0]
    non_empty0 = [c for c in r0 if c]
    if not non_empty0:
        return True

    types0 = [_classify_cell_type(c) for c in r0]

    # NOAA station IDs or YYYYMMDD dates in row 0 are unambiguous data tokens.
    for val, ctype in zip(r0, types0, strict=True):
        if ctype == "station_id":
            return True
        if ctype == "date" and _YYYYMMDD_RE.match(val):
            return True

    # Pure-numeric checks (guarding distinct 4-digit calendar year headers like 2018, 2020, 2024).
    non_empty_types0 = [t for t in types0 if t != "empty"]
    num_tokens0 = [
        val for val, t in zip(r0, types0, strict=True) if t in ("int", "float", "comma_num")
    ]
    all_distinct_years = (
        bool(num_tokens0)
        and all(_is_year_header_token(v) for v in num_tokens0)
        and len(set(num_tokens0)) == len(num_tokens0)
    )
    if num_tokens0:
        if len(num_tokens0) == len(non_empty_types0) and not all_distinct_years:
            return True
        if len(r0) >= 4 and (len(num_tokens0) / len(r0)) >= 0.40 and not all_distinct_years:
            return True

    if not data_rows:
        return False

    r1 = [c.strip() for c in data_rows[0]]
    m = min(len(r0), len(r1))

    # NYC EDLevel / repeated key-value prefix: row0[:k] == row1[:k] for k >= 3 (non-empty).
    if m >= 3:
        prefix_match = 0
        for i in range(m):
            if r0[i] and r0[i] == r1[i]:
                prefix_match += 1
            else:
                break
        if prefix_match >= 3:
            return True

    # Repeated literal non-empty cells across >=3 positions alongside aligned numeric data.
    if m >= 4:
        types1 = [_classify_cell_type(r1[i]) for i in range(m)]
        repeated_literals = sum(1 for i in range(m) if r0[i] and r0[i] == r1[i])
        aligned_nums = sum(
            1
            for i in range(m)
            if types0[i] in ("int", "float", "comma_num", "date") and types1[i] == types0[i]
        )
        if repeated_literals >= 3 and (aligned_nums >= 1 or repeated_literals >= (m * 0.5)):
            return True

    # Census 2-3 column headerless exports (e.g., HI Block Equivalency "150010201001000,2").
    if 2 <= len(r0) <= 3 and _CENSUS_GEOID_RE.match(r0[0]) and _CENSUS_GEOID_RE.match(r1[0]):
        return True

    # Type-signature match against rows 1..k (requires >=1 non-year data-typed cell in row 0
    # matching its actual column's modal body type).
    has_non_year_data_cell = any(
        t in _DATA_TYPES_FOR_HEADER_CHECK and not (t == "int" and _is_year_header_token(v))
        for v, t in zip(r0, types0, strict=True)
    )
    if has_non_year_data_cell and m >= 2:
        sample_body = data_rows[:10]
        compared = 0
        matched = 0
        matched_data_cols = 0
        for col_idx in range(len(r0)):
            t0 = types0[col_idx]
            if t0 == "empty":
                continue
            col_types = Counter(
                _classify_cell_type(dr[col_idx])
                for dr in sample_body
                if col_idx < len(dr) and dr[col_idx].strip()
            )
            if not col_types:
                continue
            modal_t = col_types.most_common(1)[0][0]
            compared += 1
            if t0 == modal_t:
                matched += 1
                if t0 in _DATA_TYPES_FOR_HEADER_CHECK and not (
                    t0 == "int" and _is_year_header_token(r0[col_idx])
                ):
                    matched_data_cols += 1
        if compared >= 2 and matched_data_cols >= 1 and (matched / float(compared)) >= 0.80:
            return True

    return False


def _detect_trailing_comma(header_row: Sequence[str], data_rows: Sequence[Sequence[str]]) -> bool:
    """Detect uniform ``N+1`` data rows (ending in empty field) against ``N`` header fields."""
    if len(header_row) < 2 or not data_rows:
        return False
    if not header_row[-1].strip():
        return False
    non_empty_data = [r for r in data_rows if any(c.strip() for c in r)]
    if not non_empty_data:
        return False
    expected_len = len(header_row) + 1
    matches = sum(1 for r in non_empty_data if len(r) == expected_len and r[-1].strip() == "")
    return (matches / float(len(non_empty_data))) >= 0.80


def probe_csv_dialect_and_header(
    text: str,
    *,
    r2_key: str = "",
    delimiter: str | None = None,
) -> CsvDialectProbe:
    """Probe CSV/TSV/pipe dialect, header presence, multi-section banners, and trailing commas.

    Uses pure-Python CleverCSV pattern×type scoring (``Q = P * max(1e-10, T)``) plus García
    runner-up margin (``delta = (Q1 - Q2) / Q1 < 0.05`` ambiguity flag).
    """
    _ = r2_key
    sample_head = text[:65_536]
    all_lines = [ln for ln in sample_head.splitlines() if ln.strip()]
    if not all_lines:
        return CsvDialectProbe(
            delimiter=delimiter if delimiter is not None else ",",
            header_row_index=0,
            header_row_span=0,
            has_header=False,
            columns=(),
            vendor_hint="",
            pattern_score=0.0,
            type_score=0.0,
            runner_up_margin=0.0,
            is_ambiguous=True,
            is_multi_section=False,
            has_trailing_comma=False,
        )

    is_multi_section = any(_ARLO_SECTION_RE.match(ln) for ln in all_lines[:40])
    scoring_lines = (
        [ln for ln in all_lines if not _ARLO_SECTION_RE.match(ln)]
        if is_multi_section
        else all_lines
    )
    if not scoring_lines:
        return CsvDialectProbe(
            delimiter=delimiter if delimiter is not None else ",",
            header_row_index=0,
            header_row_span=0,
            has_header=False,
            columns=(),
            vendor_hint="multi_section_csv" if is_multi_section else "",
            pattern_score=0.0,
            type_score=0.0,
            runner_up_margin=0.0,
            is_ambiguous=True,
            is_multi_section=is_multi_section,
            has_trailing_comma=False,
        )

    candidate_delims: tuple[str, ...] = (
        (delimiter,) if delimiter is not None else _CANDIDATE_DELIMITERS
    )
    scored: list[tuple[str, float, float, float, list[list[str]]]] = []
    for delim in candidate_delims:
        rows = _parse_sample_rows(scoring_lines, delim, max_rows=30)
        p_score, t_score, q_score = _clevercsv_scores(rows)
        scored.append((delim, p_score, t_score, q_score, rows))

    # Deterministic tie-break prefers delimiter order (",", "\t", "|", ";").
    scored.sort(key=lambda item: item[3], reverse=True)
    best_delim, best_p, best_t, best_q, parsed_rows = scored[0]
    if not parsed_rows:
        return CsvDialectProbe(
            delimiter=best_delim,
            header_row_index=0,
            header_row_span=0,
            has_header=False,
            columns=(),
            vendor_hint="multi_section_csv" if is_multi_section else "",
            pattern_score=0.0,
            type_score=0.0,
            runner_up_margin=0.0,
            is_ambiguous=True,
            is_multi_section=is_multi_section,
            has_trailing_comma=False,
        )
    if delimiter is not None:
        runner_up_margin = 1.0 if best_q > 0.0 else 0.0
        is_ambiguous = best_q <= 0.0
    else:
        second_q = scored[1][3] if len(scored) > 1 else 0.0
        runner_up_margin = ((best_q - second_q) / best_q) if best_q > 0.0 else 0.0
        is_ambiguous = best_q <= 0.0 or runner_up_margin < 0.05

    # Map parsed rows back to line indices in all_lines when multi-section banners are present.
    # Both whitespace-only and all-empty-cell (delimiter-only, e.g. ",,,") lines are excluded
    # consistently with read_csv_text_strict so header_row_index never desyncs.
    header_source_rows = parsed_rows[:15]
    if is_multi_section:
        non_banner_indices: list[int] = []
        filtered_line_idx = 0
        for ln in all_lines:
            if _ARLO_SECTION_RE.match(ln):
                filtered_line_idx += 1
                continue
            try:
                parsed = next(csv.reader([ln], delimiter=best_delim))
            except csv.Error:
                parsed = []
            if any(c.strip() for c in parsed):
                non_banner_indices.append(filtered_line_idx)
                filtered_line_idx += 1
    else:
        non_banner_indices = list(range(len(parsed_rows)))

    # Detect Dominion 4-row CVR CSV export across rows 2..5 (some exports start CvrNumber on row 3
    # or row 4, e.g., NV Clark/Washoe/Mariposa CA). Guard against Clarity summary CSVs.
    if not is_multi_section and len(header_source_rows) >= 4:
        r1_low = " ".join(c.lower() for c in header_source_rows[1][:12])
        r0_non_empty = sum(1 for c in header_source_rows[0] if c.strip())
        r1_has_vote_for_eq = "vote for=" in r1_low
        r1_has_numeric = sum(
            1 for c in header_source_rows[1][:12] if re.fullmatch(r"[\d,]+(\.\d+)?", c.strip())
        )
        cvr_meta_row_idx = next(
            (
                idx
                for idx in range(2, min(6, len(header_source_rows)))
                if any(
                    tok in " ".join(c.lower() for c in header_source_rows[idx][:12])
                    for tok in ("cast vote record", "cvrnumber", "tabulatornum", "imprintedid")
                )
            ),
            None,
        )
        if (r1_has_vote_for_eq and r1_has_numeric <= 1) or (
            cvr_meta_row_idx is not None and r0_non_empty <= 5 and r1_has_numeric <= 1
        ):
            meta_row = (
                header_source_rows[cvr_meta_row_idx]
                if cvr_meta_row_idx is not None
                else header_source_rows[4]
            )
            r4_cols = [c.strip() for c in meta_row if c.strip()][:8]
            cols = [c.strip() for c in header_source_rows[1] if c.strip()][:64]
            if not cols:
                cols = r4_cols
            return CsvDialectProbe(
                delimiter=best_delim,
                header_row_index=0,
                header_row_span=max(cvr_meta_row_idx or 4, 3),
                has_header=True,
                columns=tuple(cols),
                vendor_hint="dominion_csv_4row",
                pattern_score=best_p,
                type_score=best_t,
                runner_up_margin=runner_up_margin,
                is_ambiguous=is_ambiguous,
                is_multi_section=False,
                has_trailing_comma=False,
            )

    # First check whether row 0 itself is unambiguously headerless data (RC1).
    # Skip narrow 1-cell date/numeric banners above wider tables so they fall through
    # to header selection instead of locking expected_width=1.
    modal_len = Counter(len(r) for r in parsed_rows if r).most_common(1)[0][0] if parsed_rows else 0
    if parsed_rows and not is_multi_section and (modal_len < 2 or len(parsed_rows[0]) >= modal_len):
        row0 = parsed_rows[0]
        body_rows = parsed_rows[1:]
        if _detect_headerless_row0(row0, body_rows):
            width = max((len(r) for r in parsed_rows if r), default=len(row0))
            synth_cols = tuple(f"col_{i}" for i in range(width))
            return CsvDialectProbe(
                delimiter=best_delim,
                header_row_index=0,
                header_row_span=0,
                has_header=False,
                columns=synth_cols,
                vendor_hint="",
                pattern_score=best_p,
                type_score=best_t,
                runner_up_margin=runner_up_margin,
                is_ambiguous=is_ambiguous,
                is_multi_section=False,
                has_trailing_comma=False,
            )

    # Otherwise pick the best-scoring header row in lines 0..11 (for multi-section, skip banners).
    best_rel_idx = 0
    best_hdr_score = -999.0
    for idx, row in enumerate(header_source_rows[:12]):
        sc = _row_looks_header(row)
        # Mild preference for earlier rows on ties.
        sc -= idx * 0.02
        if sc > best_hdr_score:
            best_hdr_score = sc
            best_rel_idx = idx

    best_abs_idx = (
        non_banner_indices[best_rel_idx] if best_rel_idx < len(non_banner_indices) else best_rel_idx
    )
    hdr_row = header_source_rows[best_rel_idx]
    body_after_hdr = parsed_rows[best_rel_idx + 1 :]
    has_trailing_comma = _detect_trailing_comma(hdr_row, body_after_hdr)

    cols = [c.strip() for c in hdr_row if c.strip()]
    joined_low = " ".join(c.lower() for c in cols[:15])
    vendor = ""
    if is_multi_section:
        vendor = "multi_section_csv"
    elif (
        all(tok in joined_low for tok in ("cast vote record", "precinct"))
        and "ballot style" in joined_low
    ) or (
        len(cols) >= 2
        and cols[0].lower() == "cast vote record"
        and not any(tok in joined_low for tok in ("tabulator", "batch"))
    ):
        vendor = "ess_cvr_csv"
    elif "cast vote record" in joined_low and any(
        tok in joined_low for tok in ("tabulator", "batch")
    ):
        vendor = "dominion_csv_flat"
    elif all(tok in joined_low for tok in ("county", "precinct", "office", "votes")):
        vendor = "openelections_or_precinct_csv"
    elif _SUBTOTAL_RE.match(cols[0]) if cols else False:
        vendor = "subtotal_preamble"

    return CsvDialectProbe(
        delimiter=best_delim,
        header_row_index=best_abs_idx,
        header_row_span=1,
        has_header=True,
        columns=tuple(cols),
        vendor_hint=vendor,
        pattern_score=best_p,
        type_score=best_t,
        runner_up_margin=runner_up_margin,
        is_ambiguous=is_ambiguous,
        is_multi_section=is_multi_section,
        has_trailing_comma=has_trailing_comma,
    )


def sniff_csv_header_and_dialect(
    text: str,
) -> tuple[str, int, int, list[str], str]:
    """Detect delimiter, header row index, header span (0, 1, or 4), columns, and vendor hint.

    Legacy 5-tuple wrapper over :func:`probe_csv_dialect_and_header`. Returns
    ``(delimiter, header_row_index, header_row_span, columns, vendor_hint)``.
    """
    probe = probe_csv_dialect_and_header(text)
    return (
        probe.delimiter,
        probe.header_row_index,
        probe.header_row_span,
        list(probe.columns),
        probe.vendor_hint,
    )


def _sniff_json(text: str) -> tuple[list[str], str]:
    """Extract top-level JSON keys or array-of-objects keys + vendor hint."""
    stripped = text.lstrip("\ufeff \t\r\n")
    # Try exact parse first; fallback to regex key peek on truncated samples.
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        keys = sorted(set(re.findall(r'"([A-Za-z_][A-Za-z0-9_]{1,40})"\s*:', stripped[:8192])))[:40]
        low = " ".join(k.lower() for k in keys)
        vendor = _infer_json_vendor(low)
        return (keys, vendor)

    if isinstance(obj, dict):
        keys = [str(k) for k in list(obj.keys())[:64]]
        if obj.get("type") == "FeatureCollection" and "features" in obj:
            props = []
            feats = obj.get("features") or []
            if feats and isinstance(feats[0], dict):
                props = [str(k) for k in list((feats[0].get("properties") or {}).keys())[:48]]
            return (props or keys, "geojson")
        vendor = _infer_json_vendor(" ".join(k.lower() for k in keys))
        return (keys, vendor)
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        keys = [str(k) for k in list(obj[0].keys())[:64]]
        vendor = _infer_json_vendor(" ".join(k.lower() for k in keys))
        return (keys, vendor)
    return ([], "")


def _infer_json_vendor(keys_low: str) -> str:
    if all(t in keys_low for t in ("countyname", "contestname", "choicetotalvotes")):
        return "az_cdn_json"
    if any(t in keys_low for t in ("ballotinternaluuid", "expected_ballots")):
        return "macomb_ballot_verifier_jsonl"
    # Check Dominion JSON CVRs before EnhancedVoting because Dominion cards also carry "Contests".
    if any(
        t in keys_low for t in ("sessions", "tabulatorid", "castvoterecords", "precinctportionid")
    ):
        return "dominion_json_cvr"
    if any(
        t in keys_low
        for t in ("ballotitems", "groupresults", "precinctsreporting", "electoralgroups")
    ):
        return "enhancedvoting_json"
    if "featurecollection" in keys_low or ("geometry" in keys_low and "properties" in keys_low):
        return "geojson"
    return ""


def _sniff_xml(text: str) -> tuple[list[str], str]:
    m = _XML_ROOT_RE.search(text.lstrip("\ufeff \t\r\n")[:2048].replace("<?xml", "   "))
    root = m.group(1) if m else ""
    rl = root.lower().rsplit(":", 1)[-1]
    if rl == "electionresult":
        return ([root], "clarity_xml")
    if rl == "kml":
        return ([root], "kml")
    if rl == "newdataset":
        return ([root], "dotnet_dataset_xml")
    if "castvoterecord" in rl or rl in ("cvr", "batch", "hartcvr"):
        return ([root], "hart_verity_xml")
    return ([root] if root else [], "")


def _detect_encoding_bytes(data: bytes) -> tuple[str, bool]:
    if data.startswith(b"\xef\xbb\xbf"):
        return ("utf-8-sig", True)
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return ("utf-16", True)
    bomless_utf16 = detect_bomless_utf16(data)
    if bomless_utf16 is not None:
        return (bomless_utf16, False)
    try:
        data.decode("utf-8")
        return ("utf-8", False)
    except UnicodeDecodeError:
        return ("cp1252", False)


def _known_quarantine_reason(
    r2_key: str,
    extra_quarantine_keys: Mapping[str, str] | None = None,
) -> str:
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(r2_key)
    if remap_dir is not None:
        if extra_quarantine_keys and r2_key in extra_quarantine_keys:
            ext_q = str(extra_quarantine_keys[r2_key])
            if any(
                tok in ext_q.lower()
                for tok in ("pii", "ocr", "probe_error", "empty_or_corrupt", "encrypted_archive")
            ):
                return ext_q
        return ""
    if q_entry is not None:
        return q_entry[0]
    if extra_quarantine_keys and r2_key in extra_quarantine_keys:
        return str(extra_quarantine_keys[r2_key])
    return ""


def probe_bytes_sample(
    data: bytes,
    *,
    r2_key: str,
    sha256: str,
    source_group: str = "",
    source_slug: str = "",
    license_class: str = "open_academic_civic",
    stored_bytes: int | None = None,
    raw_bytes: int | None = None,
    local_pdf_path: Path | None = None,
    extra_quarantine_keys: Mapping[str, str] | None = None,
) -> ProbeResult:
    """Profile one raw object from a bounded sample (never decodes multi-GB payloads)."""
    s_bytes = len(data) if stored_bytes is None else int(stored_bytes)
    r_bytes = s_bytes if raw_bytes is None else int(raw_bytes)
    dec_ext = _declared_ext(r2_key)
    trust = _infer_source_trust(r2_key, source_group)
    quarantine = _known_quarantine_reason(r2_key, extra_quarantine_keys)

    detected_fmt = sniff_magic_format(data, r2_key)
    encoding = ""
    has_bom = False
    delim = ""
    hdr_idx = 0
    hdr_span = 1
    cols: list[str] = []
    vendor = ""
    preview = ""

    # Unwrap gzip prefix for text sniffing
    inspect_bytes = data
    if data[:2] == b"\x1f\x8b" and detected_fmt not in ("tar.gz", "parquet"):
        unpacked = _decompress_gzip_prefix(data, max_out=DEFAULT_PEEK_BYTES)
        if unpacked:
            inspect_bytes = unpacked

    if detected_fmt in ("csv", "tsv"):
        encoding, has_bom = _detect_encoding_bytes(inspect_bytes)
        text = inspect_bytes.decode(encoding, errors="replace")
        delim, hdr_idx, hdr_span, cols, vendor = sniff_csv_header_and_dialect(text)
        preview = " | ".join(text.splitlines()[:2])[:240]
    elif detected_fmt == "gpkg":
        vendor = "geopackage"
        preview = "geopackage"
    elif detected_fmt == "kml":
        encoding, has_bom = _detect_encoding_bytes(inspect_bytes)
        text = inspect_bytes.decode(encoding, errors="replace")
        cols, vendor = _sniff_xml(text)
        vendor = vendor or "kml"
        if not cols:
            cols = ["kml"]
        preview = text.lstrip("\ufeff \t\r\n")[:240].replace("\n", " ")
    elif detected_fmt == "sqlite":
        vendor = "sqlite_structured"
        preview = "sqlite"
    elif detected_fmt == "stata_dta":
        vendor = "stata_dta"
        preview = "stata_dta"
    elif detected_fmt in ("json", "geojson"):
        encoding, has_bom = _detect_encoding_bytes(inspect_bytes)
        text = inspect_bytes.decode(encoding, errors="replace")
        cols, vendor = _sniff_json(text)
        low_key = r2_key.lower()
        if not vendor:
            if "az_cdn" in low_key:
                vendor = "az_cdn_json"
            elif any(tok in low_key for tok in ("ar_tally_enr/", "mo_tally_enr/")):
                vendor = "tally_enr_json"
            elif "vt_electionresults/" in low_key:
                vendor = "vt_electionresults_json"
        if vendor == "geojson":
            detected_fmt = "geojson"
        preview = text.lstrip("\ufeff \t\r\n")[:240].replace("\n", " ")
    elif detected_fmt == "xml":
        encoding, has_bom = _detect_encoding_bytes(inspect_bytes)
        text = inspect_bytes.decode(encoding, errors="replace")
        cols, vendor = _sniff_xml(text)
        if not vendor and "fvap_evag" in r2_key.lower():
            vendor = "fvap_evag_xml"
        preview = text.lstrip("\ufeff \t\r\n")[:240].replace("\n", " ")
    elif detected_fmt == "zip":
        low_key = r2_key.lower()
        try:
            with zipfile.ZipFile(io.BytesIO(inspect_bytes)) as zf:
                names = zf.namelist()
                pii_mem = detect_pii_zip_members(names)
                if pii_mem and not quarantine:
                    quarantine = f"PII_REVIEW_REQUIRED:{','.join(pii_mem[:3])}"
                preview = f"zip({len(names)}): " + ", ".join(names[:5])[:200]
                for n in names:
                    nl = n.lower()
                    if nl.endswith(".xml") and "detail.xml" in nl:
                        vendor = "clarity_xml"
                        cols = ["ElectionResult"]
                        break
                    if nl.endswith("detail.txt") or nl.endswith("detail.xls"):
                        vendor = "clarity_detail_zip"
                        cols = [nl]
                        break
                    if nl.endswith(".csv"):
                        with zf.open(n) as f:
                            txt = f.read(16_384).decode("utf-8", errors="replace")
                        delim, hdr_idx, hdr_span, cols, vendor = sniff_csv_header_and_dialect(txt)
                        if "clarity" in low_key and "summary" in low_key:
                            vendor = "clarity_summary_csv"
                        break
        except zipfile.BadZipFile:
            lfh_names = _extract_zip_lfh_filenames(inspect_bytes)
            if lfh_names:
                pii_mem = detect_pii_zip_members(lfh_names)
                if pii_mem and not quarantine:
                    quarantine = f"PII_REVIEW_REQUIRED:{','.join(pii_mem[:3])}"
                preview = f"zip_prefix_only({len(lfh_names)}+): " + ", ".join(lfh_names[:5])[:200]
            else:
                preview = "zip_prefix_only"
            if "detailxml" in low_key or any(n.lower().endswith("detail.xml") for n in lfh_names):
                vendor = "clarity_xml"
                cols = ["ElectionResult"]
            elif "clarity" in low_key and "summary" in low_key:
                vendor = "clarity_summary_csv"
            elif ("clarity" in low_key and ("detailtxt" in low_key or "detailxls" in low_key)) or (
                any(n.lower().endswith(("detail.txt", "detail.xls")) for n in lfh_names)
            ):
                vendor = "clarity_detail_zip"
    elif detected_fmt == "pdf":
        preview = "pdf"
        if local_pdf_path is not None and local_pdf_path.is_file():
            try:
                proc = subprocess.run(
                    ["pdftotext", "-l", "3", str(local_pdf_path), "-"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                txt = (proc.stdout or "").strip()
                if len(txt) < 150:
                    vendor = "pdf_scanned_needs_ocr"
                else:
                    vendor = "pdf_text"
                    preview = txt[:240].replace("\n", " ")
            except (FileNotFoundError, subprocess.TimeoutExpired):
                vendor = "pdf_unprobed"

    pii_cols = detect_pii_columns(cols, entity_grain="voter_aggregate")
    sig = canonical_header_sig(cols)
    cols_json = json.dumps([sanitize_preview_text(c) for c in cols])
    pii_cols_json = json.dumps(pii_cols)
    _, remap_dir = lookup_mirror_quarantine_or_remap(r2_key)

    route_input: dict[str, object] = {
        "r2_key": r2_key,
        "source_group": source_group,
        "detected_format": detected_fmt,
        "license_class": license_class,
        "quarantine_reason": quarantine,
        "vendor_hint": vendor,
        "header_row_span": hdr_span,
        "columns_json": cols_json,
        "pii_columns_json": pii_cols_json,
        "remap_active": remap_dir is not None,
        "remap_route": (remap_dir.remap_route or "") if remap_dir is not None else "",
    }
    if should_suppress_remap_route(route_input):
        route_input["remap_route"] = ""
    pii_ok, _ = check_catalog_record_pii_gate(route_input)
    route_input["has_pii_columns"] = not pii_ok
    route = route_probe_record(route_input)

    return ProbeResult(
        r2_key=r2_key,
        sha256=sha256,
        source_group=source_group,
        source_slug=source_slug,
        license_class=license_class,
        stored_bytes=s_bytes,
        raw_bytes=r_bytes,
        declared_ext=dec_ext,
        detected_format=detected_fmt,
        encoding=encoding,
        delimiter=delim,
        has_bom=has_bom,
        header_row_index=hdr_idx,
        header_row_span=hdr_span,
        col_count=len(cols),
        header_sig=sig,
        columns_json=cols_json,
        vendor_hint=vendor,
        quarantine_reason=sanitize_preview_text(quarantine),
        pii_columns_json=pii_cols_json,
        route=route,
        source_trust=trust,
        sample_preview=sanitize_preview_text(preview),
    )


def probe_local_file(
    path: Path,
    *,
    r2_key: str | None = None,
    sha256: str = "",
    source_group: str = "",
    source_slug: str = "",
    license_class: str = "open_academic_civic",
) -> ProbeResult:
    """Probe a local file by reading at most ``DEFAULT_PEEK_BYTES`` (or full ZIP central dir)."""
    p = Path(path)
    sz = p.stat().st_size
    with p.open("rb") as f:
        head = f.read(DEFAULT_PEEK_BYTES)
    # For modest ZIPs (<= 5 MiB), pass full bytes so central directory + first CSV member peek work.
    if head[:4] == b"PK\x03\x04" and sz <= 5 * 1024 * 1024:
        head = p.read_bytes()
    return probe_bytes_sample(
        head,
        r2_key=r2_key or p.name,
        sha256=sha256,
        source_group=source_group,
        source_slug=source_slug,
        license_class=license_class,
        stored_bytes=sz,
        raw_bytes=sz,
        local_pdf_path=p if head[:4] == b"%PDF" else None,
    )


def probe_manifest_entries(
    entries: Sequence[Mapping[str, Any]],
    *,
    fetch_sample_fn: Any,
    out_parquet: Path,
    unmapped_json: Path | None = None,
    min_free_gib: float = MIN_INTAKE_FREE_DISK_GIB,
    max_workers: int = 1,
    checkpoint_jsonl: Path | None = None,
    extra_quarantine_keys: Mapping[str, str] | None = None,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Deduplicate manifest entries by SHA-256, skip non-intake tiers, emit schema catalog."""
    assert_disk_headroom(out_parquet.parent, min_free_gib=min_free_gib)
    specs = default_adapter_specs()
    seen_sha: set[str] = set()
    rows_by_idx: dict[int, dict[str, Any]] = {}
    route_counts: Counter[str] = Counter()

    cached_by_key_sha: dict[tuple[str, str], dict[str, Any]] = {}
    if checkpoint_jsonl is not None and checkpoint_jsonl.is_file():
        for raw_line in checkpoint_jsonl.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            ck = (str(obj.get("r2_key") or ""), str(obj.get("sha256") or ""))
            if ck[0] and obj.get("detected_format") not in ("probe_error", "skipped"):
                cached_by_key_sha[ck] = obj

    to_fetch: list[tuple[int, str, str, str, str, str, int, int]] = []

    for idx, entry in enumerate(entries):
        r2_key = str(entry.get("r2_key") or "")
        sha = str(entry.get("sha256") or "")
        s_group = str(entry.get("source_group") or "")
        s_slug = str(entry.get("source_slug") or "")
        lic = str(entry.get("license_class") or "open_academic_civic")
        s_bytes = int(entry.get("bytes") or 0)
        r_bytes = int(entry.get("raw_bytes") or s_bytes)
        is_chunked = bool(entry.get("chunked_manifest"))
        _, remap_dir = lookup_mirror_quarantine_or_remap(r2_key)
        q_reason = _known_quarantine_reason(r2_key, extra_quarantine_keys)

        # Cheap metadata-only skip check BEFORE fetching any bytes!
        pre_route = route_probe_record(
            {
                "r2_key": r2_key,
                "source_group": s_group,
                "detected_format": "parquet" if r2_key.lower().endswith(".parquet") else "",
                "license_class": lic,
                "quarantine_reason": q_reason,
                "vendor_hint": "",
                "header_row_span": 1,
                "has_pii_columns": False,
                "chunked_manifest": is_chunked,
                "remap_active": remap_dir is not None,
            },
            specs=specs,
        )
        if pre_route in (
            "skip_control_plane",
            "skip_already_parquet",
            "skip_ballot_image_parts",
            "quarantine_mislabel",
            "quarantine_pii_restricted",
            "pdf_needs_ocr",
        ):
            rec = ProbeResult(
                r2_key=r2_key,
                sha256=sha,
                source_group=s_group,
                source_slug=s_slug,
                license_class=lic,
                stored_bytes=s_bytes,
                raw_bytes=r_bytes,
                declared_ext=_declared_ext(r2_key),
                detected_format=(
                    "parquet"
                    if pre_route == "skip_already_parquet"
                    else ("pdf" if pre_route == "pdf_needs_ocr" else "skipped")
                ),
                encoding="",
                delimiter="",
                has_bom=False,
                header_row_index=0,
                header_row_span=1,
                col_count=0,
                header_sig="",
                columns_json="[]",
                vendor_hint="pdf_scanned_needs_ocr" if pre_route == "pdf_needs_ocr" else "",
                quarantine_reason=q_reason,
                pii_columns_json="[]",
                route=pre_route,
                source_trust=_infer_source_trust(r2_key, s_group),
                sample_preview="",
            )
            rows_by_idx[idx] = rec.to_dict()
            continue

        if sha and sha in seen_sha:
            continue
        if sha:
            seen_sha.add(sha)

        cached = cached_by_key_sha.get((r2_key, sha))
        if cached is not None:
            rows_by_idx[idx] = cached
            continue

        to_fetch.append((idx, r2_key, sha, s_group, s_slug, lic, s_bytes, r_bytes))

    def _fetch_and_probe(
        task: tuple[int, str, str, str, str, str, int, int],
    ) -> tuple[int, dict[str, Any]]:
        idx, r2_key, sha, s_group, s_slug, lic, s_bytes, r_bytes = task
        try:
            sample = fetch_sample_fn(r2_key, DEFAULT_PEEK_BYTES)
            rec = probe_bytes_sample(
                sample,
                r2_key=r2_key,
                sha256=sha,
                source_group=s_group,
                source_slug=s_slug,
                license_class=lic,
                stored_bytes=s_bytes,
                raw_bytes=r_bytes,
                extra_quarantine_keys=extra_quarantine_keys,
            )
            return idx, rec.to_dict()
        except Exception as exc:
            err_rec = ProbeResult(
                r2_key=r2_key,
                sha256=sha,
                source_group=s_group,
                source_slug=s_slug,
                license_class=lic,
                stored_bytes=s_bytes,
                raw_bytes=r_bytes,
                declared_ext=_declared_ext(r2_key),
                detected_format="probe_error",
                encoding="",
                delimiter="",
                has_bom=False,
                header_row_index=0,
                header_row_span=1,
                col_count=0,
                header_sig="",
                columns_json="[]",
                vendor_hint="",
                quarantine_reason=f"PROBE_ERROR:{type(exc).__name__}:{str(exc)[:120]}",
                pii_columns_json="[]",
                route="unmapped",
                source_trust=_infer_source_trust(r2_key, s_group),
                sample_preview="",
            )
            return idx, err_rec.to_dict()

    if to_fetch:
        ckpt_fh = None
        if checkpoint_jsonl is not None:
            checkpoint_jsonl.parent.mkdir(parents=True, exist_ok=True)
            ckpt_fh = checkpoint_jsonl.open("a", encoding="utf-8")
        try:
            if max_workers <= 1:
                for task in to_fetch:
                    idx, row_dict = _fetch_and_probe(task)
                    rows_by_idx[idx] = row_dict
                    if ckpt_fh is not None:
                        ckpt_fh.write(json.dumps(row_dict, sort_keys=True) + "\n")
                        ckpt_fh.flush()
            else:
                workers = max(1, min(int(max_workers), len(to_fetch)))
                done_n = 0
                total_n = len(to_fetch)
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    # Submit in bounded batches so pool shutdown never stalls on giant queues.
                    batch_sz = max(workers * 16, 128)
                    for start in range(0, total_n, batch_sz):
                        batch = to_fetch[start : start + batch_sz]
                        futs = [pool.submit(_fetch_and_probe, task) for task in batch]
                        for fut in as_completed(futs):
                            idx, row_dict = fut.result()
                            rows_by_idx[idx] = row_dict
                            done_n += 1
                            if ckpt_fh is not None:
                                ckpt_fh.write(json.dumps(row_dict, sort_keys=True) + "\n")
                                ckpt_fh.flush()
                        if done_n % 500 < batch_sz or done_n == total_n:
                            print(
                                f"[schema_probe] {done_n}/{total_n} fetched "
                                f"({len(cached_by_key_sha)} cached)",
                                flush=True,
                            )
        finally:
            if ckpt_fh is not None:
                ckpt_fh.close()

    rows = [rows_by_idx[i] for i in sorted(rows_by_idx)]
    for r in rows:
        r["sample_preview"] = sanitize_preview_text(str(r.get("sample_preview") or ""))
        r["quarantine_reason"] = sanitize_preview_text(str(r.get("quarantine_reason") or ""))
        r["columns_json"] = sanitize_preview_text(str(r.get("columns_json") or "[]"))
        route_counts[str(r["route"])] += 1

    df = pd.DataFrame(rows)
    write_schema_catalog(df, out_parquet)

    if unmapped_json is not None:
        unmapped_clusters: Counter[tuple[str, str, str]] = Counter()
        for r in rows:
            if r["route"] == "unmapped" or not r["vendor_hint"]:
                if r["route"] in ("tabular", "json_enr", "json_tabular", "excel", "unmapped"):
                    unmapped_clusters[(r["route"], r["detected_format"], r["header_sig"])] += 1
        payload = {
            "total_probed": len(rows),
            "by_route": dict(sorted(route_counts.items())),
            "top_header_clusters": [
                {"route": k[0], "detected_format": k[1], "header_sig": k[2], "count": v}
                for k, v in unmapped_clusters.most_common(50)
            ],
        }
        unmapped_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    return df, dict(route_counts)
