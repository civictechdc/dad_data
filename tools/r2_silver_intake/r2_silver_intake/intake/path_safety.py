"""Check local intake paths and list regular files without following symlinks.

Validate the entire selection before a caller can read or rewrite its first artifact.
"""

from __future__ import annotations

from collections.abc import Callable
from fnmatch import fnmatchcase
from pathlib import Path
import stat
from typing import NoReturn


class IntakePathError(ValueError):
    """A traversal failure suitable for a receipt or a command-line diagnostic."""


class UnsafePathError(IntakePathError):
    """A path crosses a symlink, escapes its root, or names a special file."""


def run_checked_cli(main: Callable[[], int | None]) -> NoReturn:
    """Report a traversal failure without a traceback exposing the local checkout."""
    try:
        status = main()
    except IntakePathError as exc:
        raise SystemExit(str(exc)) from None
    raise SystemExit(status)


def _mode(path: Path) -> int:
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        raise UnsafePathError("Refusing symlink in intake path")
    if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
        raise UnsafePathError("Expected a directory or regular intake file")
    return mode


def _root_mode(path: Path) -> int | None:
    # lstat on the leaf alone follows parent links. Check from the filesystem
    # root down, before resolve() or any test for a missing optional directory.
    try:
        absolute = path.absolute()
        for parent in reversed(absolute.parents):
            _mode(parent)
        return _mode(absolute)
    except FileNotFoundError:
        return None
    except OSError:
        raise IntakePathError("Cannot inspect intake path") from None


def is_safe_dir(path: Path) -> bool:
    """Check even the ancestors of a missing optional input."""
    mode = _root_mode(path)
    return mode is not None and stat.S_ISDIR(mode)


def is_safe_file(path: Path) -> bool:
    """Check an individually supplied input, including all its parents."""
    mode = _root_mode(path)
    return mode is not None and stat.S_ISREG(mode)


def safe_files(
    root: Path, pattern: str = "*", *, recursive: bool = True, missing_ok: bool = False
) -> list[Path]:
    """Return sorted files matching a basename pattern, checking nonmatches too.

    Missing optional roots are distinct from broken links and unreadable directories.
    Retain the supplied path spelling for callers computing relative artifact keys.
    """
    mode = _root_mode(root)
    if mode is None:
        if missing_ok:
            return []
        raise IntakePathError("Missing intake directory")
    if not stat.S_ISDIR(mode):
        raise IntakePathError("Expected an intake directory")

    paths = []
    directories = [root]
    try:
        boundary = root.resolve(strict=True)
        while directories:
            for path in directories.pop().iterdir():
                mode = _mode(path)
                if not path.resolve(strict=True).is_relative_to(boundary):
                    raise UnsafePathError("Intake path escaped its directory")
                if stat.S_ISDIR(mode):
                    if recursive:
                        directories.append(path)
                elif fnmatchcase(path.name, pattern):
                    paths.append(path)
    except (OSError, RuntimeError):
        # Native filesystem exceptions include the absolute filename, even in
        # their chained traceback. Never forward them to a CLI or receipt.
        raise IntakePathError("Cannot walk intake directory") from None
    return sorted(paths)
