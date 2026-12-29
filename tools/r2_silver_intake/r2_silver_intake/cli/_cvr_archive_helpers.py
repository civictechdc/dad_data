"""Shared CLI archive-stream decoding, payload sniffing, and bounded ZIP rescue helpers.

Dependency tier: stdlib, ``pandas``, and ``r2_silver_intake.intake`` adapters; zero R2 I/O.
Carved from CLI runners so ``normalize_r2_chunked.py``, ``normalize_r2_private_enclave.py``,
``normalize_r2_json_and_rescues.py``, and ``_runner_common.py`` honor the no-growth ratchet.
"""

from __future__ import annotations

import bz2
import codecs
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack
import gzip
import io
from pathlib import Path
import shutil
import tarfile
from typing import Any
import zipfile
import zlib

import pandas as pd

from r2_silver_intake.compression_utils import CorruptCompressedStreamError
from r2_silver_intake.intake.adapters.archive_unpacker import (
    MAX_ZIP_GZ_UNCOMPRESSED_BYTES,
    is_macos_junk_member,
    open_zip_or_zip_gz,
    read_zip_member_head_bytes,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    is_dominion_4row_header_lines,
    sniff_cvr_vendor_and_delimiter,
)
from r2_silver_intake.intake.archive_safety import (
    PDF_SNIFF_BYTES,
    UnsafeElectionMember,
    ZipMemberBudget,
    decompress_bounded_member_bytes,
    is_pdf_magic_bytes,
    is_real_pdf_path,
    read_bounded_zip_member,
    validate_member_name,
)
from r2_silver_intake.intake.json_pii_scan import is_pii_refusal_error
from r2_silver_intake.intake.schema_probe import probe_csv_dialect_and_header
from r2_silver_intake.io_utils import decode_text_bytes

_SKIP_ARCHIVE_MEMBER_EXTS: frozenset[str] = frozenset(
    {
        ".dta",
        ".rds",
        ".rdata",
        ".rda",
        ".sav",
        ".sas7bdat",
        ".r",
        ".rmd",
        ".do",
        ".ado",
        ".ipynb",
        ".py",
        ".pyc",
        ".js",
        ".ts",
        ".css",
        ".scss",
        ".html",
        ".htm",
        ".md",
        ".markdown",
        ".rst",
        ".sh",
        ".bash",
        ".yml",
        ".yaml",
        ".toml",
        ".lock",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".svg",
        ".eps",
        ".ps",
        ".tif",
        ".tiff",
        ".bmp",
        ".webp",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".mp4",
        ".mp3",
        ".wav",
        ".tex",
        ".bib",
        ".log",
        ".aux",
        ".out",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".o",
        ".a",
        ".class",
        ".jar",
        ".db",
        ".sqlite",
        ".sqlite3",
    }
)


class _PrefixBinaryStream(io.RawIOBase):
    """Stream adapter that replays an already-read prefix before continuing from ``rest``."""

    def __init__(self, prefix: bytes, rest: Any) -> None:
        self._prefix = prefix
        self._pos = 0
        self._rest = rest

    def readable(self) -> bool:
        return True

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        n = len(b)
        if self._pos < len(self._prefix):
            avail = len(self._prefix) - self._pos
            take = min(n, avail)
            b[:take] = self._prefix[self._pos : self._pos + take]
            self._pos += take
            return take
        chunk = self._rest.read(n)
        if not chunk:
            return 0
        k = len(chunk)
        b[:k] = chunk
        return k


def _detect_stream_encoding_and_validate(head: bytes, *, hint_encoding: str = "") -> str:
    """Validate text prefix fail-closed on binary magic/nulls/control bytes and return encoding."""
    if head[:4] in (b"PK\x03\x04", b"PK00", b"%PDF", b"PAR1"):
        raise ValueError("binary_container_not_text")
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("ole2_xls_not_text")

    if head[:2] in (b"\xff\xfe", b"\xfe\xff") or hint_encoding.lower().startswith("utf-16"):
        enc = "utf-16"
    elif head[:3] == b"\xef\xbb\xbf":
        enc = "utf-8-sig"
    else:
        try:
            codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
            enc = "utf-8"
        except UnicodeDecodeError:
            enc = "cp1252"

    probe = head.decode(enc, errors="replace").lstrip("\ufeff")[:8192]
    if probe:
        null_count = probe.count("\x00")
        if null_count > 0:
            if (null_count / len(probe)) >= 0.01:
                raise ValueError("binary_null_bytes_in_text")
            probe = probe.replace("\x00", "")
        ctrl = sum(
            1 for ch in probe if (ord(ch) < 32 and ch not in ("\n", "\r", "\t")) or ch == "\ufffd"
        )
        if probe and (ctrl / len(probe)) > 0.02:
            raise ValueError("binary_control_bytes_in_text")
    return enc


def _iter_text_lines_from_binary_stream(
    raw_fh: io.BufferedIOBase | Any,
    *,
    hint_encoding: str = "",
) -> Iterator[str]:
    """Lazily yield decoded text lines from plain, gzip, or bzip2 streams under bounded RAM."""
    head = raw_fh.read(8192)
    if not head:
        return
    chained = io.BufferedReader(_PrefixBinaryStream(head, raw_fh))
    is_gz, is_bz = head[:2] == b"\x1f\x8b", head[:3] == b"BZh"
    comp = (
        gzip.GzipFile(fileobj=chained, mode="rb")
        if is_gz
        else (bz2.BZ2File(chained, "rb") if is_bz else None)
    )
    src: Any = comp if comp is not None else chained
    label = "gzip" if is_gz else "bz2"
    try:
        try:
            sample = src.read(8192) if comp is not None else head
        except (OSError, EOFError, zlib.error, ValueError) as exc:
            raise CorruptCompressedStreamError(f"corrupt_{label}_stream:{exc}") from exc
        if not sample:
            return
        enc = _detect_stream_encoding_and_validate(sample, hint_encoding=hint_encoding)
        buf = io.BufferedReader(_PrefixBinaryStream(sample, src)) if comp is not None else chained
        wrapper = io.TextIOWrapper(buf, encoding=enc, errors="replace", newline="")
        try:
            for idx, line in enumerate(wrapper):
                yield (line.lstrip("\ufeff") if idx == 0 else line).replace("\x00", "")
        except (OSError, EOFError, zlib.error, ValueError) as exc:
            if comp is None or is_pii_refusal_error(exc):
                raise
            raise CorruptCompressedStreamError(f"corrupt_{label}_stream:{exc}") from exc
        finally:
            wrapper.detach()
    finally:
        if comp is not None:
            comp.close()


def _magic_sniff_kind(path: Path, *, declared_name: str) -> str:
    """Sniff true payload kind from magic bytes before trusting extensions (incl. ``.dat``)."""
    with path.open("rb") as fh:
        head = fh.read(PDF_SNIFF_BYTES)
    if not head:
        return "empty"
    low = declared_name.lower()

    if is_pdf_magic_bytes(head):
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
                inner = gzf.read(PDF_SNIFF_BYTES)
            if len(inner) >= 262 and inner[257:262] == b"ustar":
                return "tar"
            if is_pdf_magic_bytes(inner):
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
        if is_real_pdf_path(path):
            return "pdf"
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
    head_nobom = head[3:] if head.startswith(b"\xef\xbb\xbf") else head
    if head_nobom.lstrip().startswith((b"{", b"[")) and low.endswith(".dat"):
        return "json"
    return "delimited"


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
                validate_member_name(info.filename, raise_unsafe=True)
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
            validate_member_name(member.name, raise_unsafe=True)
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
                with fh, dest.open("wb") as dst_fh:
                    shutil.copyfileobj(fh, dst_fh, length=4 * 1024 * 1024)
                yield mname, dest
            finally:
                dest.unlink(missing_ok=True)


def sniff_cvr_format_from_lines(lines: Sequence[str], *, r2_key: str = "") -> tuple[str, str]:
    """Re-sniff downloaded CVR header lines at intake time -> ``(vendor_format, delimiter)``."""
    vfmt, eff_delim = sniff_cvr_vendor_and_delimiter(lines, r2_key=r2_key)
    if vfmt != "ess_cvr_csv":
        return vfmt, eff_delim
    non_empty = [ln[:16_384] for ln in lines[:12] if ln.strip()][:8]
    if is_dominion_4row_header_lines(lines, delimiter=eff_delim):
        return "dominion_csv_4row", eff_delim
    head = "\n".join(non_empty)
    probe = probe_csv_dialect_and_header(head, r2_key=r2_key)
    delim = probe.delimiter or eff_delim or ","
    if probe.vendor_hint == "dominion_csv_4row" or probe.header_row_span >= 3:
        return "dominion_csv_4row", delim
    return "ess_cvr_csv", delim


def sniff_cvr_zip_vendor_format(
    zip_path_or_bytes: Path | bytes,
    *,
    _depth: int = 0,
    _max_depth: int = 2,
    max_nested_bytes: int = 64 * 1024 * 1024,
    max_zip_gz_bytes: int = MAX_ZIP_GZ_UNCOMPRESSED_BYTES,
) -> str:
    """Re-sniff CVR archive member contents at intake time (ignores stale ``vendor_hint``)."""
    try:
        with ExitStack() as stack:
            if isinstance(zip_path_or_bytes, (bytes, bytearray)):
                raw_z = bytes(zip_path_or_bytes)
                if raw_z[:2] == b"\x1f\x8b":
                    raw_z = decompress_bounded_member_bytes(
                        raw_z,
                        max_bytes=max_zip_gz_bytes,
                        context="sniff_cvr_zip",
                        raise_unsafe=True,
                    )
                zf = stack.enter_context(zipfile.ZipFile(io.BytesIO(raw_z), "r"))
            else:
                eff_zip = stack.enter_context(open_zip_or_zip_gz(Path(zip_path_or_bytes)))
                zf = stack.enter_context(zipfile.ZipFile(eff_zip, "r"))
            names = [
                n
                for n in zf.namelist()
                if not n.endswith("/")
                and not n.lower().startswith("__macosx/")
                and not n.replace("\\", "/").rsplit("/", 1)[-1].startswith("._")
            ]
            low_names = [n.lower() for n in names]
            if any(n.endswith("manifest.json") or n.endswith("cvrexport.json") for n in low_names):
                return "dominion_json_cvr"
            if any(n.endswith(".xml") for n in low_names):
                return "hart_or_nist_xml"
            delim_names = [
                n
                for n in names
                if n.lower().endswith((".csv", ".tsv", ".txt", ".csv.gz", ".csv.bz2"))
            ]
            for name in delim_names[:15]:
                try:
                    sample = read_zip_member_head_bytes(zf, name)
                    txt = decode_text_bytes(sample)
                    vfmt, _ = sniff_cvr_format_from_lines(
                        txt.splitlines(keepends=True), r2_key=name
                    )
                    if vfmt in (
                        "dominion_csv_4row",
                        "clearballot_csv",
                        "clearballot_2row_csv",
                        "dominion_long_csv",
                        "hart_tx_5col_csv",
                    ):
                        return vfmt
                except Exception:
                    continue
            if _depth < _max_depth:
                nested_zips = [n for n in names if n.lower().endswith(".zip")]
                for name in nested_zips[:3]:
                    try:
                        info = zf.getinfo(name)
                        if info.file_size <= max_nested_bytes:
                            nested_vfmt = sniff_cvr_zip_vendor_format(
                                read_bounded_zip_member(
                                    zf,
                                    info,
                                    limit=max_nested_bytes,
                                    decompress=False,
                                    raise_unsafe=True,
                                ),
                                _depth=_depth + 1,
                                _max_depth=_max_depth,
                                max_nested_bytes=max_nested_bytes,
                            )
                            if nested_vfmt != "ess_cvr_csv":
                                return nested_vfmt
                    except UnsafeElectionMember:
                        raise
                    except Exception:
                        continue
            if any(n.endswith(".json") for n in low_names):
                return "dominion_json_cvr"
    except UnsafeElectionMember:
        raise
    except (zipfile.BadZipFile, OSError, ValueError):
        pass
    return "ess_cvr_csv"


def read_rescued_zip_payload(
    raw_path: Path,
    *,
    r2_key: str,
    sha256: str,
    source_group: str,
    source_trust: str,
    pre_drop_cols: Sequence[str],
    max_member_bytes: int,
    max_total_bytes: int,
    is_appledouble: Callable[[str], bool],
    detect_pii_members: Callable[[Sequence[str]], Sequence[str]],
    read_delimited: Callable[..., pd.DataFrame],
    coerce_strings: Callable[[pd.DataFrame], pd.DataFrame],
    parse_json_table: Callable[..., pd.DataFrame],
) -> tuple[str, pd.DataFrame | bytes, bytes | None]:
    """Read rescued ZIP members under a shared ``ZipMemberBudget`` (zero unbounded ``zf.read``)."""
    with zipfile.ZipFile(raw_path) as zf:
        names = [m for m in zf.namelist() if not is_appledouble(m)]
        pii_mem = detect_pii_members(names)
        if pii_mem:
            raise PermissionError(f"pii_zip_members:{','.join(pii_mem[:3])}")
        budget = ZipMemberBudget(max_total_bytes, max_member_bytes)
        for name in names:
            if name.lower().endswith((".geojson", ".esri.json")):
                return ("gis", budget.read(zf, name, decompress=False), None)
        frames: list[pd.DataFrame] = []
        for name in names:
            nl = name.lower()
            if nl.endswith((".csv", ".tsv", ".txt")):
                member_bytes = budget.read(zf, name, decompress=False)
                mdf = read_delimited(member_bytes, delimiter="", header_row_index=0, r2_key=r2_key)
                if not mdf.empty:
                    mdf = coerce_strings(mdf)
                    mdf["_source_member"] = name
                    frames.append(mdf)
            elif nl.endswith((".json", ".jsonl")):
                member_bytes = budget.read(zf, name, decompress=False)
                mdf = parse_json_table(
                    member_bytes,
                    source_r2_key=r2_key,
                    source_sha256=sha256,
                    source_group=source_group,
                    source_trust=source_trust,
                    drop_cols=pre_drop_cols,
                )
                if not mdf.empty:
                    frames.append(mdf)
        combined = pd.concat(frames, ignore_index=True, sort=False) if frames else pd.DataFrame()
        return ("tab", combined, None)
