"""Shared gzip/bz2 decompression helpers with bounded reads and explicit errors."""

from __future__ import annotations

import bz2
import gzip
import io
from pathlib import Path
from typing import Any
import zlib

DEFAULT_MAX_DECOMPRESSED_BYTES: int = 256 * 1024 * 1024
_STREAM_CHUNK_BYTES: int = 64 * 1024
COMPRESSED_DECOMPRESS_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    EOFError,
    zlib.error,
    ValueError,
)
_GZIP_MAGIC = b"\x1f\x8b"
_BZ2_MAGIC = b"BZh"


class CorruptCompressedStreamError(OSError):
    """Raised when a gzip or bzip2 stream is corrupt, truncated, or exceeds ``max_bytes``."""


def is_gzip_bytes(raw: bytes | bytearray | memoryview) -> bool:
    """Return True when ``raw`` begins with the gzip magic header (``1f 8b``)."""
    return bytes(raw[:2]) == _GZIP_MAGIC


def is_bz2_bytes(raw: bytes | bytearray | memoryview) -> bool:
    """Return True when ``raw`` begins with the bzip2 magic header (``BZh``)."""
    return bytes(raw[:3]) == _BZ2_MAGIC


def _read_stream_bounded(stream: Any, max_bytes: int) -> bytes:
    """Read a decompressed stream in chunks, failing closed if output exceeds ``max_bytes``."""
    buf = bytearray()
    while True:
        chunk = stream.read(min(_STREAM_CHUNK_BYTES, (max_bytes - len(buf)) + 1))
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise CorruptCompressedStreamError(f"decompressed_size_exceeds_limit:{max_bytes}")


def decompress_bytes_if_needed(
    raw: bytes | bytearray | memoryview,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> bytes:
    """Decompress gzip or bzip2 payloads with a bounded output cap; pass raw bytes unchanged.

    Corrupt or truncated streams propagate their underlying error from
    :data:`COMPRESSED_DECOMPRESS_ERRORS`; payloads expanding past ``max_bytes`` raise
    :class:`CorruptCompressedStreamError`. Non-byte inputs (e.g., mistaken dicts) keep
    failing loudly on ``data[:2]``.
    """
    data = bytes(raw) if isinstance(raw, (bytearray, memoryview)) else raw
    if data[:2] == _GZIP_MAGIC:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz:
            return _read_stream_bounded(gz, max_bytes)
    if data[:3] == _BZ2_MAGIC:
        with bz2.BZ2File(io.BytesIO(data), mode="rb") as bz:
            return _read_stream_bounded(bz, max_bytes)
    return data


def decompress_member_bytes(
    raw: bytes | bytearray | memoryview,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> bytes:
    """Decompress an archive member, normalizing corrupt/oversized gzip & bz2 errors.

    Raises :class:`CorruptCompressedStreamError` (an ``OSError`` subclass) on corrupt,
    truncated, or bomb gzip/bzip2 streams so archive loops classify them without broadening
    ``except ValueError`` around downstream PII refusal gates.
    """
    data = bytes(raw) if isinstance(raw, (bytearray, memoryview)) else raw
    if data[:2] == _GZIP_MAGIC or data[:3] == _BZ2_MAGIC:
        try:
            return decompress_bytes_if_needed(data, max_bytes=max_bytes)
        except CorruptCompressedStreamError:
            raise
        except COMPRESSED_DECOMPRESS_ERRORS as exc:
            kind = "gzip" if data[:2] == _GZIP_MAGIC else "bz2"
            raise CorruptCompressedStreamError(
                f"corrupt_{kind}_stream:{type(exc).__name__}: {exc}"
            ) from exc
    return data


def try_decompress_bytes(
    raw: bytes | bytearray | memoryview,
    *,
    max_bytes: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
) -> bytes | None:
    """Decompress gzip/bz2 bytes up to ``max_bytes``, returning ``None`` on error or cap hit."""
    try:
        return decompress_bytes_if_needed(raw, max_bytes=max_bytes)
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
