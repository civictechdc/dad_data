"""Archive streaming, gzip-wrapped ZIP wildcard discovery, and safe handle ownership.

Dependency tier: stdlib only (zero Arrow/Parquet, DuckDB, HTTP, or `read` imports).
Main entrypoints: `GZIP`, `unpacked`, `files_inside`, `_is_ignored_zip_member`,
and `_matching_zip_members`.
"""

from __future__ import annotations

from contextlib import ExitStack
import fnmatch
import gzip
import io
from pathlib import Path
from typing import Any, BinaryIO, cast
import zipfile

GZIP = b"\x1f\x8b"


class _OwnedStream(io.BufferedIOBase):
    """Stream proxy that closes every owned archive, gzip, and file handle on close or exit."""

    def __init__(self, stream: BinaryIO, stack: ExitStack) -> None:
        super().__init__()
        self._stream = stream
        self._stack = stack
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def readable(self) -> bool:
        return self._stream.readable()

    def writable(self) -> bool:
        return False

    def seekable(self) -> bool:
        return self._stream.seekable()

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def read1(self, size: int = -1) -> bytes:
        read1 = getattr(self._stream, "read1", None)
        return read1(size) if read1 is not None else self._stream.read(size)

    def readinto(self, buffer: Any) -> int:
        readinto = getattr(self._stream, "readinto", None)
        if readinto is not None:
            return readinto(buffer)
        data = self._stream.read(len(buffer))
        length = len(data)
        buffer[:length] = data
        return length

    def readline(self, size: int = -1) -> bytes:
        return self._stream.readline(size)

    def tell(self) -> int:
        return self._stream.tell()

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        return self._stream.seek(offset, whence)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._stack.close()
            finally:
                super().close()


def _open_source_stream(content: bytes | Path, stack: ExitStack) -> BinaryIO:
    """Open raw bytes or a Path, unwrapping a single gzip layer when magic bytes match."""
    raw: BinaryIO = (
        stack.enter_context(content.open("rb"))
        if isinstance(content, Path)
        else stack.enter_context(io.BytesIO(content))
    )
    head = raw.read(len(GZIP))
    raw.seek(0)
    if head == GZIP:
        return stack.enter_context(gzip.GzipFile(fileobj=raw))
    return raw


def unpacked(content: bytes | Path, read: dict) -> BinaryIO:
    """The file, unzipped a piece at a time. Closes all underlying handles on close/exit."""
    stack = ExitStack()
    try:
        file = _open_source_stream(content, stack)
        if "member" in read:
            archive = stack.enter_context(zipfile.ZipFile(file))
            member = stack.enter_context(archive.open(read["member"]))
            return cast(BinaryIO, _OwnedStream(member, stack))
        return cast(BinaryIO, _OwnedStream(file, stack))
    except BaseException:
        stack.close()
        raise


def _is_ignored_zip_member(name: str) -> bool:
    """True for directory entries, `__MACOSX/` trees, and macOS AppleDouble/Finder metadata."""
    norm = name.replace("\\", "/")
    parts = [part for part in norm.split("/") if part]
    return (
        not parts
        or norm.endswith("/")
        or any(part.upper() == "__MACOSX" for part in parts)
        or parts[-1].startswith("._")
        or parts[-1] == ".DS_Store"
    )


def _matching_zip_members(archive: zipfile.ZipFile, pattern: str) -> list[str]:
    """Return sorted non-metadata archive members matching `pattern`, or fail closed."""
    found = sorted(
        name
        for name in archive.namelist()
        if not _is_ignored_zip_member(name) and fnmatch.fnmatchcase(name, pattern)
    )
    if not found:
        raise ValueError(f"no file inside it is named {pattern}")
    return found


def files_inside(content: bytes | Path, read: dict) -> list[dict]:
    """The settings for each file to read. A `*` in `member` matches files in plain or gzip zips."""
    if "*" not in read.get("member", ""):
        return [read]
    with ExitStack() as stack:
        source = _open_source_stream(content, stack)
        archive = stack.enter_context(zipfile.ZipFile(source))
        found = _matching_zip_members(archive, read["member"])
    return [{**read, "member": name} for name in found]
