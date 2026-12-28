"""Shared gzip/bz2 decompression helpers with bounded head reads and explicit errors."""

from __future__ import annotations

import bz2
import gzip
from pathlib import Path
import zlib

COMPRESSED_DECOMPRESS_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    EOFError,
    zlib.error,
    ValueError,
)
_GZIP_MAGIC = b"\x1f\x8b"
_BZ2_MAGIC = b"BZh"


def is_gzip_bytes(raw: bytes | bytearray | memoryview) -> bool:
    """Return True when ``raw`` begins with the gzip magic header (``1f 8b``)."""
    return bytes(raw[:2]) == _GZIP_MAGIC


def is_bz2_bytes(raw: bytes | bytearray | memoryview) -> bool:
    """Return True when ``raw`` begins with the bzip2 magic header (``BZh``)."""
    return bytes(raw[:3]) == _BZ2_MAGIC


def decompress_bytes_if_needed(raw: bytes | bytearray | memoryview) -> bytes:
    """Decompress full gzip or bzip2 payloads; return non-compressed bytes unchanged.

    Corrupt or truncated streams propagate their underlying error from
    :data:`COMPRESSED_DECOMPRESS_ERRORS` rather than failing silently.
    """
    data = bytes(raw) if isinstance(raw, (bytearray, memoryview)) else raw
    if data[:2] == _GZIP_MAGIC:
        return gzip.decompress(data)
    if data[:3] == _BZ2_MAGIC:
        return bz2.decompress(data)
    return data


def decompress_member_bytes(raw: bytes | bytearray | memoryview) -> bytes:
    """Decompress an archive member, normalizing corrupt gzip/bz2 errors to ``OSError`` subclasses.

    Truncated bzip2 streams raise ``ValueError`` in stdlib ``bz2.decompress``; mapping
    compression failures to ``gzip.BadGzipFile`` (for gzip) or ``OSError`` (for bzip2)
    lets archive loops classify corrupt members without broadening ``except ValueError``
    around downstream PII refusal gates.
    """
    data = bytes(raw) if isinstance(raw, (bytearray, memoryview)) else raw
    if data[:2] == _GZIP_MAGIC:
        try:
            return gzip.decompress(data)
        except COMPRESSED_DECOMPRESS_ERRORS as exc:
            raise gzip.BadGzipFile(f"corrupt_gzip_stream:{type(exc).__name__}: {exc}") from exc
    if data[:3] == _BZ2_MAGIC:
        try:
            return bz2.decompress(data)
        except COMPRESSED_DECOMPRESS_ERRORS as exc:
            raise OSError(f"corrupt_bz2_stream:{type(exc).__name__}: {exc}") from exc
    return data


def try_decompress_bytes(raw: bytes | bytearray | memoryview) -> bytes | None:
    """Decompress gzip/bz2 bytes, returning ``None`` on corrupt or truncated streams."""
    try:
        return decompress_bytes_if_needed(raw)
    except COMPRESSED_DECOMPRESS_ERRORS:
        return None


def read_decompressed_head(path: Path, max_bytes: int = 16_384) -> bytes:
    """Read up to ``max_bytes`` of logical content from a plain, gzip, or bzip2 file.

    Streams directly through :func:`gzip.open` / :func:`bz2.open` when magic bytes match
    so valid compressed files larger than ``max_bytes`` never fail with truncated ``EOFError``.
    """
    with path.open("rb") as pf:
        head_raw = pf.read(max_bytes)
    if head_raw[:2] == _GZIP_MAGIC:
        with gzip.open(path, "rb") as gz:
            return gz.read(max_bytes)
    if head_raw[:3] == _BZ2_MAGIC:
        with bz2.open(path, "rb") as bz:
            return bz.read(max_bytes)
    return head_raw
