"""Shared archive safety primitives: bounded ZIP/TAR reads, PDF/CVR sniff, and wide-union fold.

Dependency tier: Python stdlib, ``compression_utils``, and ``pandas``; zero R2 or network I/O.
Main entrypoints: ``ZipMemberBudget``, ``TarArchiveBudget``, ``TarMemberBudget``,
``read_bounded_zip_member``, ``is_real_pdf_zip_member``, ``is_hart_or_nist_cvr_xml_head``,
and ``combine_or_fold_wide_frames``.
"""

from __future__ import annotations

import bz2
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import gzip
import io
import json
from pathlib import Path
import re
import tarfile
from typing import Any
import zipfile
import zlib

import pandas as pd

from r2_silver_intake.compression_utils import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    CorruptCompressedStreamError,
    decompress_member_bytes,
)

MAX_ARCHIVE_BYTES: int = 1024 * 1024 * 1024
MAX_DECOMPRESSED_XML_BYTES: int = 256 * 1024 * 1024
MAX_TAR_MEMBER_BYTES: int = DEFAULT_MAX_DECOMPRESSED_BYTES
MAX_TAR_BUNDLE_TOTAL_BYTES: int = MAX_ARCHIVE_BYTES
MAX_TABLE_CELLS: int = 15_000_000
WIDE_UNION_COL_THRESHOLD: int = 120
PDF_MAGIC_PREFIX: bytes = b"%PDF-"
PDF_SNIFF_BYTES: int = 1024
PDF_COMPRESSED_SNIFF_LIMIT: int = 1024 * 1024

_HART_NIST_CVR_TAG_RE = re.compile(
    r"<\s*(?:[A-Za-z_][\w.-]*:)?(?:castvoterecord(?:report)?|hartcvr|cvr)(?=[\s/>])",
    re.IGNORECASE,
)
_XML_COMMENT_OR_PI_RE = re.compile(r"<!--[\s\S]*?(?:-->|$)|<\?[\s\S]*?(?:\?>|$)")


class UnsafeElectionMember(ValueError):
    """Preserve guard refusals across archive handlers that skip corrupt members."""


class UnsafeElectionXML(UnsafeElectionMember):
    def __init__(self, reason: str) -> None:
        # The file-based archive reader propagates ValueErrors starting with "Unsafe".
        super().__init__(f"Unsafe election XML: {reason}")


def _limit_error(
    context: str,
    detail: str,
    *,
    cap: int,
    raise_unsafe: bool = False,
    kind: str = "ZIP",
    error_prefix: str = "decompression_limit_exceeded",
) -> ValueError:
    if raise_unsafe:
        return UnsafeElectionMember(f"Unsafe election {kind}: zip_member_size_exceeded:{cap}")
    return ValueError(f"{error_prefix}({context}): {detail}")


def _is_xml_member_name(name: str) -> bool:
    return name.lower().endswith((".xml", ".xml.gz", ".xml.bz2"))


def is_archive_safety_error(exc: BaseException) -> bool:
    """Return True for fail-closed archive budget, path traversal, or XML security refusals."""
    if isinstance(exc, UnsafeElectionMember):
        return True
    if isinstance(exc, ValueError):
        detail = str(exc)
        return (
            detail.startswith(("decompression_limit_exceeded", "Unsafe archive member path"))
            or "cell_limit" in detail
            or "zip bomb" in detail.lower().replace("_", " ")
        )
    return False


def validate_member_name(member_name: str, *, raise_unsafe: bool = False) -> None:
    """Reject absolute paths, traversal, drive letters, and NUL bytes for in-memory reads."""
    norm = member_name.replace("\\", "/")
    if (
        norm.startswith("/")
        or ".." in norm.split("/")
        or re.match(r"^[A-Za-z]:", norm)
        or "\x00" in norm
    ):
        msg = f"Unsafe archive member path blocked: {member_name!r}"
        raise UnsafeElectionMember(msg) if raise_unsafe else ValueError(msg)


def read_stream_bounded(
    src_fh: Any,
    *,
    max_bytes: int,
    context: str = "",
    raise_unsafe: bool = False,
    kind: str = "ZIP",
    limit_label: int | None = None,
) -> bytes:
    """Read a binary stream in bounded chunks, failing closed above ``max_bytes``."""
    cap = max_bytes if limit_label is None else limit_label
    if max_bytes < 0:
        raise _limit_error(
            context, "budget exhausted", cap=cap, raise_unsafe=raise_unsafe, kind=kind
        )
    if max_bytes == 0:
        if src_fh.read(1):
            raise _limit_error(context, "> 0", cap=cap, raise_unsafe=raise_unsafe, kind=kind)
        return b""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = src_fh.read(min(1 << 20, max_bytes - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise _limit_error(
                context, f"> {max_bytes}", cap=cap, raise_unsafe=raise_unsafe, kind=kind
            )
        chunks.append(chunk)
    return b"".join(chunks)


def copy_stream_bounded(
    src_fh: Any,
    dst_fh: Any,
    *,
    max_bytes: int,
    context: str = "",
    error_prefix: str = "decompression_limit_exceeded",
    raise_unsafe: bool = False,
    kind: str = "ZIP",
) -> int:
    """Copy a binary stream to ``dst_fh`` bounded by ``max_bytes``; return bytes written."""
    if max_bytes <= 0:
        if max_bytes == 0 and not src_fh.read(1):
            return 0
        raise _limit_error(
            context,
            "budget exhausted",
            cap=max(0, max_bytes),
            raise_unsafe=raise_unsafe,
            kind=kind,
            error_prefix=error_prefix,
        )
    written = 0
    while True:
        chunk = src_fh.read(min(1 << 20, max_bytes - written + 1))
        if not chunk:
            break
        written += len(chunk)
        if written > max_bytes:
            raise _limit_error(
                context,
                f"> {max_bytes}",
                cap=max_bytes,
                raise_unsafe=raise_unsafe,
                kind=kind,
                error_prefix=error_prefix,
            )
        dst_fh.write(chunk)
    return written


def decompress_bounded_member_bytes(
    raw: bytes,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    context: str = "",
    raise_unsafe: bool = False,
    kind: str = "ZIP",
) -> bytes:
    """Decompress gzip/bz2 member bytes within ``max_bytes``; preserve corrupt-stream errors."""
    if len(raw) > max_bytes:
        raise _limit_error(
            context,
            f"{len(raw)} > {max_bytes}",
            cap=max_bytes,
            raise_unsafe=raise_unsafe,
            kind=kind,
        )
    try:
        return decompress_member_bytes(raw, max_bytes=max_bytes)
    except CorruptCompressedStreamError as exc:
        if "exceeds_limit" in str(exc):
            raise _limit_error(
                context, f"> {max_bytes}", cap=max_bytes, raise_unsafe=raise_unsafe, kind=kind
            ) from exc
        raise


def _decompress_gzip_bounded(raw: bytes, *, max_bytes: int, context: str = "") -> bytes:
    """Decompress gzip bytes with a hard streaming byte cap (fail-closed on zip bombs)."""
    if raw[:2] != b"\x1f\x8b":
        return bytes(raw)
    chunks: list[bytes] = []
    total = 0
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gzf:
        while True:
            buf = gzf.read(min(1 << 20, max_bytes - total + 1))
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError(
                    f"decompressed_gzip_size_exceeded: exceeded {max_bytes} bytes"
                    + (f" in {context!r}" if context else "")
                )
            chunks.append(buf)
    out = b"".join(chunks)
    if out[:2] == b"\x1f\x8b":
        raise ValueError(
            "nested_gzip_not_allowed: refusing nested gzip stream"
            + (f" in {context!r}" if context else "")
        )
    return out


def read_bounded_path(
    path: Path,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    decompress: bool = True,
    raise_unsafe: bool = False,
) -> bytes:
    """Read and optionally decompress a local file within ``max_bytes``."""
    with path.open("rb") as stream:
        raw = read_stream_bounded(
            stream, max_bytes=max_bytes, context=path.name, raise_unsafe=raise_unsafe
        )
    if not decompress:
        return raw
    return decompress_bounded_member_bytes(
        raw, max_bytes=max_bytes, context=path.name, raise_unsafe=raise_unsafe
    )


@dataclass
class ZipMemberBudget:
    """Charge both the ZIP layer and any inner compression to a per-archive byte budget."""

    remaining: int = MAX_ARCHIVE_BYTES
    member_limit: int = DEFAULT_MAX_DECOMPRESSED_BYTES
    raise_unsafe: bool = False

    def reserve(
        self,
        info: zipfile.ZipInfo,
        *,
        limit: int | None = None,
        xml_cap: bool = False,
        raise_unsafe: bool | None = None,
    ) -> int:
        """Validate path, check outer size before opening, and return expansion cap."""
        unsafe = self.raise_unsafe if raise_unsafe is None else raise_unsafe
        validate_member_name(info.filename, raise_unsafe=unsafe)
        eff_limit = self.member_limit if limit is None else min(limit, self.member_limit)
        if xml_cap and _is_xml_member_name(info.filename):
            eff_limit = min(eff_limit, MAX_DECOMPRESSED_XML_BYTES)
        cap = min(eff_limit, self.remaining, DEFAULT_MAX_DECOMPRESSED_BYTES)
        if info.file_size > cap:
            raise _limit_error(
                info.filename, f"{info.file_size} > {cap}", cap=cap, raise_unsafe=unsafe, kind="ZIP"
            )
        self.remaining -= info.file_size
        return cap

    def charge_expansion(self, info: zipfile.ZipInfo, expanded: int) -> None:
        self.remaining -= max(0, expanded - info.file_size)

    def read(
        self,
        archive: zipfile.ZipFile,
        name: str | zipfile.ZipInfo,
        *,
        decompress: bool = True,
        limit: int | None = None,
        xml_cap: bool = False,
        raise_unsafe: bool | None = None,
    ) -> bytes:
        return read_bounded_zip_member(
            archive,
            name,
            limit=self.member_limit if limit is None else limit,
            decompress=decompress,
            budget=self,
            xml_cap=xml_cap,
            raise_unsafe=self.raise_unsafe if raise_unsafe is None else raise_unsafe,
        )


def read_bounded_zip_member(
    zf: zipfile.ZipFile,
    name_or_info: str | zipfile.ZipInfo,
    *,
    limit: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    decompress: bool = False,
    budget: ZipMemberBudget | None = None,
    xml_cap: bool = False,
    raise_unsafe: bool = False,
) -> bytes:
    """Read one ZIP member with path validation, declared-size check, and stream/inner caps."""
    info = name_or_info if isinstance(name_or_info, zipfile.ZipInfo) else zf.getinfo(name_or_info)
    name = info.filename
    validate_member_name(name, raise_unsafe=raise_unsafe)
    if budget is not None:
        cap = budget.reserve(info, limit=limit, xml_cap=xml_cap, raise_unsafe=raise_unsafe)
    else:
        cap = (
            min(limit, MAX_DECOMPRESSED_XML_BYTES)
            if (xml_cap and _is_xml_member_name(name))
            else limit
        )
        if info.file_size > cap:
            raise _limit_error(
                name, f"{info.file_size} > {cap}", cap=cap, raise_unsafe=raise_unsafe, kind="ZIP"
            )
    with zf.open(info, "r") as stream:
        data = read_stream_bounded(
            stream,
            max_bytes=cap,
            context=name,
            raise_unsafe=raise_unsafe,
            kind="ZIP",
            limit_label=cap,
        )
    if not decompress:
        if budget is not None:
            budget.charge_expansion(info, len(data))
        return data
    expanded = len(data)
    try:
        raw = decompress_bounded_member_bytes(
            data, max_bytes=cap, context=name, raise_unsafe=raise_unsafe, kind="ZIP"
        )
        expanded = len(raw)
        return raw
    finally:
        if budget is not None:
            budget.charge_expansion(info, expanded)


@dataclass
class TarMemberBudget:
    """Keep expansion charges for one tar member even when a subsequent parse fails."""

    cap: int = MAX_TAR_MEMBER_BYTES
    expanded: int = 0

    def read(
        self,
        src_fh: Any,
        *,
        name: str,
        size: int,
        decompress: bool = False,
        xml_cap: bool = False,
        raise_unsafe: bool = False,
        prefix: bytes = b"",
    ) -> bytes:
        eff_cap = (
            min(self.cap, MAX_DECOMPRESSED_XML_BYTES)
            if (xml_cap and _is_xml_member_name(name))
            else self.cap
        )
        if size > eff_cap:
            raise _limit_error(
                name, f"{size} > {eff_cap}", cap=eff_cap, raise_unsafe=raise_unsafe, kind="TAR"
            )
        rest = (
            read_stream_bounded(
                src_fh,
                max_bytes=eff_cap - len(prefix),
                context=name,
                raise_unsafe=raise_unsafe,
                kind="TAR",
                limit_label=eff_cap,
            )
            if len(prefix) < size
            else b""
        )
        data = prefix + rest
        self.expanded = max(self.expanded, len(data))
        if not decompress:
            return data
        raw = decompress_bounded_member_bytes(
            data, max_bytes=eff_cap, context=name, raise_unsafe=raise_unsafe, kind="TAR"
        )
        self.expanded = max(self.expanded, len(raw))
        return raw


@dataclass
class TarArchiveBudget:
    """Enforce per-member and cumulative byte budgets across a streaming tar archive."""

    remaining: int = MAX_TAR_BUNDLE_TOTAL_BYTES
    member_limit: int = MAX_TAR_MEMBER_BYTES
    raise_unsafe: bool = False

    def reserve(self, member: tarfile.TarInfo) -> TarMemberBudget:
        """Validate member path, reject negative size, and charge outer tar size to budget."""
        validate_member_name(member.name, raise_unsafe=self.raise_unsafe)
        if member.size < 0:
            raise _limit_error(
                member.name,
                f"negative_size:{member.size}",
                cap=self.remaining,
                raise_unsafe=self.raise_unsafe,
                kind="TAR",
            )
        if member.size > self.remaining:
            raise _limit_error(
                member.name,
                f"{member.size} > {self.remaining}",
                cap=self.remaining,
                raise_unsafe=self.raise_unsafe,
                kind="TAR",
            )
        cap = min(MAX_TAR_MEMBER_BYTES, self.member_limit, self.remaining)
        self.remaining -= member.size
        return TarMemberBudget(cap=cap)

    def charge(self, member: tarfile.TarInfo, budget: TarMemberBudget) -> None:
        """Charge any inner expansion beyond the outer tar stream size."""
        self.remaining -= max(0, budget.expanded - member.size)

    def read_member(
        self,
        tf: tarfile.TarFile,
        member: tarfile.TarInfo,
        budget: TarMemberBudget,
        *,
        decompress: bool = False,
        xml_cap: bool = False,
        sniff_head_fn: Callable[[bytes], bool] | None = None,
        sniff_bytes: int = 4096,
    ) -> bytes | None:
        """Extract and boundedly read one tar member, always charging expansion in ``finally``."""
        fh = tf.extractfile(member)
        if fh is None:
            return None
        try:
            with fh:
                head = b""
                if sniff_head_fn is not None:
                    head = fh.read(min(sniff_bytes, member.size))
                    if not sniff_head_fn(head):
                        return None
                return budget.read(
                    fh,
                    name=member.name,
                    size=member.size,
                    decompress=decompress,
                    xml_cap=xml_cap,
                    raise_unsafe=self.raise_unsafe,
                    prefix=head,
                )
        finally:
            self.charge(member, budget)

    def charge_extra(self, member: tarfile.TarInfo, budget: TarMemberBudget, expanded: int) -> None:
        """Charge additional post-read expansion (Parquet/OOXML) beyond ``budget.expanded``."""
        prev = max(member.size, budget.expanded)
        if expanded > prev:
            self.remaining -= expanded - prev
            budget.expanded = expanded


def check_ooxml_zip_budget(
    path: Path,
    *,
    max_bytes: int,
    raise_unsafe: bool = False,
) -> int:
    """Reject path traversal and oversized OOXML packages before handing them to Calamine."""
    total = 0
    with zipfile.ZipFile(path) as book:
        infos = book.infolist()
        for info in infos:
            validate_member_name(info.filename, raise_unsafe=raise_unsafe)
            if info.is_dir():
                continue
            total += info.file_size
            if total > max_bytes:
                raise _limit_error(
                    "xlsx", f"> {max_bytes}", cap=max_bytes, raise_unsafe=raise_unsafe, kind="ZIP"
                )
        if not any(info.filename.startswith("xl/") for info in infos):
            raise zipfile.BadZipFile("missing Excel workbook contents")
    return total


def is_pdf_magic_bytes(head: bytes) -> bool:
    """Return True when ``head`` carries ``%PDF-`` within the first 1024 bytes."""
    return PDF_MAGIC_PREFIX in head[:PDF_SNIFF_BYTES]


def is_real_pdf_stream(fh: Any, *, max_compressed_bytes: int = PDF_COMPRESSED_SNIFF_LIMIT) -> bool:
    """Sniff a binary stream (plain, gzip, or bzip2) for ``%PDF-`` with bounded reads.

    Feeds compressed blocks in 64 KiB chunks (up to ``max_compressed_bytes``) into
    ``zlib`` / ``bz2`` decompressors capped to ``PDF_SNIFF_BYTES`` of output so >1 KiB
    ``.pdf.bz2`` blocks decompress enough output to inspect while bombs stay bounded.
    """
    first = fh.read(PDF_SNIFF_BYTES)
    if not first:
        return False
    if is_pdf_magic_bytes(first):
        return True
    is_gz = first[:2] == b"\x1f\x8b"
    is_bz = first[:3] == b"BZh"
    if not (is_gz or is_bz):
        return False
    try:
        dec: Any = zlib.decompressobj(16 + zlib.MAX_WBITS) if is_gz else bz2.BZ2Decompressor()
        out = bytearray()
        chunk = first
        consumed = len(first)
        while chunk and len(out) < PDF_SNIFF_BYTES:
            need = PDF_SNIFF_BYTES - len(out)
            piece = dec.decompress(chunk, need) if is_gz else dec.decompress(chunk, max_length=need)
            if piece:
                out.extend(piece)
                if is_pdf_magic_bytes(bytes(out)):
                    return True
            if dec.eof or len(out) >= PDF_SNIFF_BYTES or consumed >= max_compressed_bytes:
                break
            to_read = min(65_536, max_compressed_bytes - consumed)
            chunk = fh.read(to_read)
            consumed += len(chunk)
        return is_pdf_magic_bytes(bytes(out))
    except (OSError, EOFError, zlib.error, ValueError):
        return False


def is_real_pdf_bytes(head: bytes) -> bool:
    """Detect genuine PDF payloads (including gzip/bz2-wrapped PDFs) without full expansion."""
    return is_real_pdf_stream(io.BytesIO(head))


def is_real_pdf_path(path: Path) -> bool:
    """Sniff a local file (plain, gzip, or bzip2) to separate genuine PDFs from disguised text."""
    with path.open("rb") as fh:
        return is_real_pdf_stream(fh)


def is_real_pdf_zip_member(zf: zipfile.ZipFile, name: str | zipfile.ZipInfo) -> bool:
    """Peek a ZIP member (plain, gzip, or bzip2) without expanding genuine PDF attachments."""
    with zf.open(name, "r") as member:
        return is_real_pdf_stream(member)


def is_hart_or_nist_cvr_xml_head(raw_xml: bytes, *, scan_bytes: int = 16_384) -> bool:
    """Detect Hart Verity / NIST SP 1500-103 CVR XML roots case- and namespace-insensitively."""
    head = raw_xml[:scan_bytes]
    if not head:
        return False
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = head.decode("utf-16", errors="ignore")
    elif b"\x00" in head[:64]:
        sample = head[:64]
        even_nulls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        text = head.decode("utf-16-be" if even_nulls > odd_nulls else "utf-16-le", errors="ignore")
    else:
        text = head.decode("utf-8", errors="ignore")
    cleaned = _XML_COMMENT_OR_PI_RE.sub(" ", text)
    return bool(_HART_NIST_CVR_TAG_RE.search(cleaned))


def combine_or_fold_wide_frames(
    frames: Sequence[pd.DataFrame],
    *,
    provenance_cols: Sequence[str] = ("_source_r2_key", "_source_sha256", "_source_member"),
    carry_row_cols: Sequence[str] = (),
    cols_json_col: str = "source_cols_json",
    existing_cols_json_col: str | None = None,
    wide_col_threshold: int = WIDE_UNION_COL_THRESHOLD,
    max_table_cells: int = MAX_TABLE_CELLS,
    coerce_str_nulls: bool = False,
) -> pd.DataFrame:
    """Concatenate narrow/homogeneous frames or losslessly fold wide heterogeneous unions."""
    non_empty = [f for f in frames if not f.empty]
    if not non_empty:
        return pd.DataFrame()

    actual_cells = sum(len(f) * len(f.columns) for f in non_empty)
    if actual_cells > max_table_cells:
        raise ValueError("tar_bundle_exceeds_cell_limit")

    union_cols = set().union(*(f.columns for f in non_empty))
    total_rows = sum(len(f) for f in non_empty)

    if len(non_empty) > 1 and (
        len(union_cols) > wide_col_threshold or (len(union_cols) * total_rows) > max_table_cells
    ):
        excluded = set(provenance_cols) | set(carry_row_cols)
        if existing_cols_json_col:
            excluded.add(existing_cols_json_col)
        active_prov = [c for c in provenance_cols if c in union_cols]
        active_carry = [c for c in carry_row_cols if c in union_cols]
        folded_rows: list[dict[str, Any]] = []
        for frame in non_empty:
            data_cols = [c for c in frame.columns if c not in excluded]
            cols_json = (
                str(frame[existing_cols_json_col].iloc[0])
                if (existing_cols_json_col and existing_cols_json_col in frame.columns)
                else json.dumps(data_cols, ensure_ascii=False)
            )
            prov_vals = {
                col: (frame[col].iloc[0] if col in frame.columns else None) for col in active_prov
            }
            carry_iters = {
                col: (frame[col].tolist() if col in frame.columns else [None] * len(frame))
                for col in active_carry
            }
            str_data = (
                frame[data_cols].astype(object).where(frame[data_cols].notna(), "").astype(str)
                if data_cols
                else None
            )
            row_iter = (
                str_data.itertuples(index=False, name=None)
                if str_data is not None
                else (() for _ in range(len(frame)))
            )
            for row_idx, vals in enumerate(row_iter):
                out_row: dict[str, Any] = dict(prov_vals)
                for col in active_carry:
                    out_row[col] = carry_iters[col][row_idx]
                out_row[cols_json_col] = cols_json
                out_row["row_json"] = json.dumps(
                    dict(zip(data_cols, vals, strict=True)), ensure_ascii=False
                )
                folded_rows.append(out_row)
        return pd.DataFrame(folded_rows)

    out = pd.concat(non_empty, ignore_index=True, sort=False)
    if coerce_str_nulls:
        for col in out.columns:
            if pd.api.types.is_object_dtype(out[col]) or pd.api.types.is_string_dtype(out[col]):
                out[col] = out[col].fillna("").astype(str)
    return out
