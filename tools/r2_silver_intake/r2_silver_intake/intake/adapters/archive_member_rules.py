"""Safe archive paths, expansion budgets and member selection for the Silver archive runner.
Local streams only. Check inner workbook and Parquet sizes before parsing data pages.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
import csv
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Any
import zipfile

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.compression_utils import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    CorruptCompressedStreamError,
    decompress_member_bytes,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    accumulate_nist_or_hart_xml_into,
    decode_text_bytes,
)
from r2_silver_intake.intake.adapters.json_wrapper_explode import MAX_TABLE_CELLS
from r2_silver_intake.intake.adapters.tabular import (
    _BINARY_MAGIC_PREFIXES,
    _NON_TABULAR_TAR_EXTS,
    _frame_to_str_cells,
    _looks_like_non_tabular_text_header,
    read_csv_text_strict,
    read_excel_workbook_calamine,
)
from r2_silver_intake.intake.pii_policy import classify_pii_columns

MAX_JSON_MEMBERS = 100_000
MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
MAX_PARQUET_ROWS = 250_000
TAR_SNIFF_BYTES = 64 * 1024
_CENSUS_CD_GEO_RE = re.compile(r"geo2020\.(?:cd\d+|pl)$", re.IGNORECASE)
_CENSUS_CD_SEGMENT_RE = re.compile(r"(\d{5})2020\.(?:cd\d+|pl)$", re.IGNORECASE)


def _safe_rel_path(member_name: str) -> Path:
    """Sanitize an archive member path to prevent zip-slip/tar-slip traversal."""
    norm = member_name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p not in ("", ".", "..")]
    if not parts:
        return Path("member.bin")
    safe_parts = [re.sub(r"[^A-Za-z0-9._\- ]+", "_", p) or "_" for p in parts]
    return Path(*safe_parts)


def validate_member_name(member_name: str) -> None:
    """Reject absolute paths, traversal and NUL bytes even when reading only in memory."""
    norm = member_name.replace("\\", "/")
    if (
        norm.startswith("/")
        or ".." in norm.split("/")
        or re.match(r"^[A-Za-z]:", norm)
        or "\x00" in norm
    ):
        raise ValueError(f"Unsafe archive member path blocked: {member_name!r}")


def _validate_archive_member_path(dest_dir: Path, member_name: str) -> Path:
    """Also check the resolved destination against symlink escapes before any disk write."""
    validate_member_name(member_name)
    rel = _safe_rel_path(member_name)
    out = (dest_dir / rel).resolve()
    root = dest_dir.resolve()
    if root not in out.parents and out != root:
        raise ValueError(f"Unsafe archive member path blocked: {member_name!r}")
    return out


def is_macos_junk_member(member_name: str) -> bool:
    """Return True for archive directories, ``__MACOSX/`` forks, and AppleDouble ``._*`` files."""
    if not member_name or member_name.endswith(("/", "\\")):
        return True
    norm = member_name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    if any(p.upper() == "__MACOSX" for p in parts):
        return True
    base = parts[-1]
    if base.startswith("._") or base in (".DS_Store", "Thumbs.db", "desktop.ini"):
        return True
    return False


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
    raw: bytes, *, max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES, context: str = ""
) -> bytes:
    """Keep the archive error type for exhausted budgets at either compression layer."""
    if len(raw) > max_bytes:
        raise ValueError(f"decompression_limit_exceeded({context}): {len(raw)} > {max_bytes}")
    try:
        return decompress_member_bytes(raw, max_bytes=max_bytes)
    except CorruptCompressedStreamError as exc:
        if "exceeds_limit" in str(exc):
            raise ValueError(f"decompression_limit_exceeded({context}): > {max_bytes}") from exc
        raise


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


def _is_legiscan_people_member(member_name: str) -> bool:
    norm = "/" + member_name.replace("\\", "/").lstrip("/").lower()
    return "/people/" in norm and norm.endswith((".json", ".json.gz", ".json.bz2"))


def _classify_json_member_partition(member_name: str, obj: Any) -> str:
    """Partition LegiScan-style JSON members into ``bills``, ``rollcalls``, or ``other``."""
    norm = "/" + member_name.replace("\\", "/").lstrip("/").lower()
    if any(part in norm for part in ("/rollcall/", "/vote/", "/rollcalls/", "/votes/")):
        return "rollcalls"
    if "/bill/" in norm or "/bills/" in norm:
        return "bills"
    if isinstance(obj, dict) and len(obj) == 1:
        sole_key = next(iter(obj.keys())).lower()
        if sole_key in ("roll_call", "rollcall", "vote"):
            return "rollcalls"
        if sole_key == "bill":
            return "bills"
    return "other"


def is_json_sidecar(name: str) -> bool:
    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    base = re.sub(r"\.(?:gz|bz2)$", "", base)
    return base.endswith(".json") and (
        base.startswith(("harvest_summary", "_harvest_summary"))
        or base.endswith(("_harvest_summary.json", ".receipt.json", ".sha256.json", ".odcs.json"))
    )


def census_members(names: Sequence[str]) -> tuple[list[str], list[str]]:
    """Keep the geography first and each demographic segment in stable filename order."""
    geo, segments = [], []
    for name in names:
        if _CENSUS_CD_GEO_RE.search(name):
            geo.append(name)
        elif _CENSUS_CD_SEGMENT_RE.search(name):
            segments.append(name)
    return sorted(geo), sorted(segments)


def read_bounded_path(path: Path, *, max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES) -> bytes:
    with path.open("rb") as stream:
        raw = _read_stream_bounded(stream, max_bytes=max_bytes, context=path.name)
    return _decompress_member_bytes(raw, max_bytes=max_bytes, context=path.name)


@dataclass
class ZipMemberBudget:
    """Charge both the ZIP layer and any inner compression to a per-archive byte budget."""

    remaining: int = MAX_ARCHIVE_BYTES
    member_limit: int = DEFAULT_MAX_DECOMPRESSED_BYTES

    def reserve(self, info: zipfile.ZipInfo) -> int:
        """Check the outer size before opening the member and return its expansion cap."""
        cap = min(self.member_limit, self.remaining, DEFAULT_MAX_DECOMPRESSED_BYTES)
        if info.file_size > cap:
            raise ValueError(
                f"decompression_limit_exceeded({info.filename}): {info.file_size} > {cap}"
            )
        self.remaining -= info.file_size
        return cap

    def charge_expansion(self, info: zipfile.ZipInfo, expanded: int) -> None:
        self.remaining -= max(0, expanded - info.file_size)

    def read(self, archive: zipfile.ZipFile, name: str) -> bytes:
        validate_member_name(name)
        info = archive.getinfo(name)
        cap = self.reserve(info)
        with archive.open(info) as stream:
            # Avoid a chunk list and a second read for the common small JSON/XML member.
            data = stream.read(cap + 1)
        raw = _decompress_member_bytes(data, max_bytes=cap, context=name)
        self.charge_expansion(info, len(raw))
        return raw


_VoteCounts = Counter[tuple[str, str, str, str, str, bool, bool, bool]]


class ArchiveXmlVotes:
    """Count every XML member, even when several ballots have identical contents.

    Keep only digests and parsed counts for a bounded set of small members in this ZIP.
    Large and high-cardinality exports continue to accumulate into the running total.
    """

    def __init__(self) -> None:
        self.totals: _VoteCounts = Counter()
        self._parsed: dict[bytes, _VoteCounts] = {}

    def add(self, raw: bytes) -> None:
        if len(raw) > 16 * 1024:
            accumulate_nist_or_hart_xml_into(raw, self.totals)
            return
        key = hashlib.sha256(raw).digest()
        counts = self._parsed.get(key)
        if counts is None:
            if len(self._parsed) >= 32:
                accumulate_nist_or_hart_xml_into(raw, self.totals)
                return
            counts = Counter()
            accumulate_nist_or_hart_xml_into(raw, counts)
            self._parsed[key] = counts
        self.totals.update(counts)


def check_workbook_members(path: Path, *, max_bytes: int) -> int:
    """Reject path traversal and oversized OOXML packages before handing them to Calamine."""
    total = 0
    with zipfile.ZipFile(path) as book:
        for info in book.infolist():
            _validate_archive_member_path(path.parent, info.filename)
            if info.is_dir():
                continue
            total += info.file_size
            if total > max_bytes:
                raise ValueError(f"decompression_limit_exceeded(xlsx): > {max_bytes}")
        if not any(info.filename.startswith("xl/") for info in book.infolist()):
            raise zipfile.BadZipFile("missing Excel workbook contents")
    return total


def read_member_parquet(
    path: Path, *, max_bytes: int, source_r2_key: str = "", member_name: str = ""
) -> tuple[pd.DataFrame, int]:
    """Bound row count and decoded pages before converting embedded Parquet to strings."""
    with pq.ParquetFile(path) as parquet:
        meta = parquet.metadata
        size = sum(meta.row_group(i).total_byte_size for i in range(meta.num_row_groups))
        if (
            size > max_bytes
            or meta.num_rows > MAX_PARQUET_ROWS
            or meta.num_rows * meta.num_columns > MAX_TABLE_CELLS
        ):
            raise ValueError(
                f"decompression_limit_exceeded(parquet): {size}B, {meta.num_rows} rows"
            )
        # Leaf names alone miss struct parents such as voter_id.code. Exclude audit
        # fields before reading data pages so they cannot leak into serialized structs.
        paths = [column.path for column in parquet.schema]
        parts = {part for path_name in paths for part in path_name.split(".")}
        # A literal field name such as "voter.id" must also be checked as a whole.
        parts.update(parquet.schema.names)
        policy = classify_pii_columns(
            sorted(parts),
            r2_key=source_r2_key,
            allowlist_key=member_name or path.name,
            enforce_license_gate=False,
        )
        if not policy["admissible"]:
            raise ValueError("pii_col_gate:parquet")
        drops = set(policy["drop_cols"])
        columns = None
        if drops:
            columns = [
                col.path
                for col in parquet.schema
                if col.name not in drops and drops.isdisjoint(col.path.split("."))
            ]
            if not columns:
                return pd.DataFrame(), size
        frames = []
        decoded = 0
        for batch in parquet.iter_batches(batch_size=8192, columns=columns, use_threads=False):
            decoded += batch.nbytes
            if decoded > max_bytes:
                raise ValueError(f"decompression_limit_exceeded(parquet): > {max_bytes}")
            frames.append(_frame_to_str_cells(batch.to_pandas()))
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return df, max(size, decoded)


def sniff_member_format_by_magic(data: bytes, member_name: str = "") -> str:
    """Detect archive member format using magic bytes when POSIX 100-char names truncate extensions.

    Returns one of: ``parquet``, ``xlsx``, ``xls``, ``zip``, ``pdf``, ``gzip``, ``bz2``,
    ``geojson``, ``json``, ``xml``, ``text``, or ``binary``.
    """
    head = data[:TAR_SNIFF_BYTES]
    if head[:4] == b"PAR1":
        return "parquet"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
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


def tar_member_kind(name: str) -> str:
    """Only unknown names can fall back to sniffing. Never turn documentation into data."""
    parts = name.replace("\\", "/").lower().split("/")
    base = parts[-1]
    if any(p.startswith(".") and p != "." for p in parts):
        return ""
    if base.split(".", 1)[0] in {"license", "readme", "copying", "notice"}:
        return ""
    if base.startswith(("harvest_summary", "_harvest_summary", "ffmpeg", "ffconcat")):
        return ""
    if base.endswith((".csv", ".csv.gz", ".csv.bz2", ".tsv", ".tsv.gz", ".tsv.bz2")):
        return "delimited"
    if base.endswith(".parquet"):
        return "parquet"
    if base.endswith((".xlsx", ".xls", ".xlsm")):
        return "xlsx"
    if base.endswith(_NON_TABULAR_TAR_EXTS + (".txt", ".rst", ".yaml", ".yml")):
        return ""
    return "sniff"


def sniff_tar_delimiter(head: bytes, *, partial: bool = False, min_fields: int = 3) -> str:
    """Require at least two complete, printable lines with a consistent field count."""
    if head.startswith(_BINARY_MAGIC_PREFIXES):
        return ""
    if partial:
        head = head[: max(head.rfind(b"\n"), head.rfind(b"\r")) + 1]
    try:
        text = decode_text_bytes(head).lstrip()
    except ValueError:
        return ""
    if _looks_like_non_tabular_text_header(text) or text.lower().startswith(
        ("<", "{", "[", "# ", "```", "file ", "ffconcat ", "license", "copyright")
    ):
        return ""
    if any(not c.isprintable() and c not in "\t\r\n" for c in text):
        return ""
    lines = [line for line in text.splitlines() if line.strip()][:5]
    if len(lines) < 2 or any(re.fullmatch(r"[ |:\-]+", line) for line in lines):
        return ""
    for sep in (",", "\t", "|"):
        try:
            widths = {len(next(csv.reader([line], delimiter=sep, strict=True))) for line in lines}
        except csv.Error:
            continue
        if len(widths) == 1 and min(widths) >= min_fields:
            return sep
    return ""


def is_file_list(text: str) -> bool:
    """Recognize ffmpeg concat inputs even if a filename contains delimiters."""
    return text.lstrip().lower().startswith(("file '", 'file "', "ffconcat version "))


@dataclass
class TarMemberBudget:
    """Keep expansion charges even when a subsequent parse fails."""

    cap: int
    expanded: int = 0


def read_tar_tables(
    stream: Any,
    *,
    kind: str,
    name: str,
    size: int,
    scratch: Path,
    budget: TarMemberBudget,
    source_r2_key: str,
) -> dict[str, pd.DataFrame]:
    """Route one member by content before relying on a possibly truncated suffix."""
    cap = budget.cap
    head = stream.read(min(TAR_SNIFF_BYTES, size))
    fmt = sniff_member_format_by_magic(head, member_name=name)
    if fmt not in ("parquet", "xlsx", "xls", "zip", "text", "gzip", "bz2"):
        return {}
    sep = "\t" if ".tsv" in name.lower().rsplit("/", 1)[-1] else ","
    if kind != "delimited" and fmt == "text":
        sep = sniff_tar_delimiter(
            head, partial=len(head) < size, min_fields=3 if kind == "sniff" else 2
        )
        if not sep:
            return {}
    if size > cap:
        raise ValueError(f"decompression_limit_exceeded({name}): {size} > {cap}")
    if fmt in ("parquet", "xlsx", "xls", "zip"):
        # Validate the complete ZIP directory even if xl/ falls outside the head.
        path = scratch / ("member.xlsx" if fmt == "zip" else f"member.{fmt}")
        with path.open("wb") as out:
            out.write(head)
            if len(head) < size:
                _copy_stream_bounded(stream, out, max_bytes=cap - len(head), context=name)
        if fmt == "parquet":
            frame, budget.expanded = read_member_parquet(
                path, max_bytes=cap, source_r2_key=source_r2_key, member_name=name
            )
            return {"": frame}
        if fmt != "xls":
            budget.expanded = check_workbook_members(path, max_bytes=cap)
        try:
            return read_excel_workbook_calamine(path)
        except (KeyError, SyntaxError, OSError) as exc:
            # The OOXML fallback reports missing ZIP entries and invalid workbook XML.
            if isinstance(exc, OSError) and exc.errno is not None:
                raise
            raise ValueError("invalid_workbook") from exc

    if len(head) < size:
        head += _read_stream_bounded(stream, max_bytes=cap - len(head), context=name)
    raw = _decompress_member_bytes(head, max_bytes=cap, context=name)
    budget.expanded = len(raw)
    if not raw or raw.startswith(_BINARY_MAGIC_PREFIXES):
        return {}
    if kind != "delimited" and fmt in ("gzip", "bz2"):
        sep = sniff_tar_delimiter(
            raw[:TAR_SNIFF_BYTES], partial=len(raw) > TAR_SNIFF_BYTES, min_fields=2
        )
        if not sep:
            return {}
    text = decode_text_bytes(raw)
    if is_file_list(text[:4096]) or _looks_like_non_tabular_text_header(text[:4096].lstrip()):
        return {}
    frame, _ = read_csv_text_strict(text, r2_key=name, delimiter=sep)
    return {"": frame}


class JsonPartition:
    """Build bounded batches of row dicts. Keep each source member aligned through filtering."""

    def __init__(self) -> None:
        self.members: list[str] = []
        self._pending: list[dict[str, str]] = []
        self._frames: list[pd.DataFrame] = []
        self._columns: set[str] = set()

    def add(self, name: str, rows: list[dict[str, str]]) -> None:
        for row in rows:
            self._columns.update(row)
            self.members.append(name)
            # Same sparse-table ceiling as the tabular archive adapter.
            if len(self.members) * len(self._columns) > MAX_TABLE_CELLS:
                raise ValueError("json_partition_exceeds_cell_limit")
            self._pending.append(row)
            if len(self._pending) >= 1024:
                self._flush()

    def _flush(self) -> None:
        if self._pending:
            self._frames.append(pd.DataFrame(self._pending))
            self._pending.clear()

    def finish(self) -> pd.DataFrame:
        self._flush()
        result = pd.concat(self._frames, ignore_index=True) if self._frames else pd.DataFrame()
        self._frames.clear()
        return result
