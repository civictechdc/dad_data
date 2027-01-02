"""Build receipts, input digests, and `--allow-missing` completeness summaries for `answers.py`.

Dependency tier: stdlib + `pyarrow` (zero DuckDB, HTTP, contract-loading, or `answers` imports).
Entrypoints: `recipe`, `finished`, `files_read`, `files_built`, `empty_tables`, `without_files`,
and `allow_missing_summary`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from hashlib import sha256
from pathlib import Path
import re
from typing import Any

import pyarrow.parquet as pq

from answers_io import file_sha256

_INPUT_FILE_RE = re.compile(r"(.+)_file_\d+")
_INPUT_SUFFIX_RE = re.compile(r"_file_\d+$")


def recipe(*, root: Path, here: Path) -> str:
    """A checksum of everything here that decides the numbers in the tables."""
    folders = (
        here / "tables",
        here / "assets",
        here / "contracts",
        root / "functions",
        root / "shared",
        root / "sources",
    )
    files = [
        root / "answers.py",
        root / "answers_io.py",
        root / "answers_receipts.py",
        root / "answers.ddk.json",
        here / "limits.json",
        root / "read.py",
        *sorted(root.glob("read_*.py")),
        root / "uv.lock",
        here / "sources.json",
    ]
    files += [path for folder in folders for path in folder.rglob("*") if path.suffix != ".pyc"]
    digest = sha256()
    for path in sorted(path for path in files if path.is_file()):
        digest.update(f"{path.relative_to(root).as_posix()} ".encode() + path.read_bytes())
    return digest.hexdigest()


def finished(
    folder: Path,
    *,
    contracts: Iterable[str],
    recipe_fn: Callable[[], str],
) -> dict[str, Any]:
    """What a finished build is made of: how it was made, and the checksum of each table."""
    tables = {name: file_sha256(folder / f"{name}.parquet") for name in contracts}
    return {"recipe": recipe_fn(), "tables": tables}


def _hash_input_paths(paths: list[Path]) -> dict[str, str]:
    unique = list(dict.fromkeys(path.resolve() for path in paths))
    counts = Counter(path.name for path in unique)
    return {
        (f"{path.parent.name}/{path.name}" if counts[path.name] > 1 else path.name): file_sha256(
            path
        )
        for path in unique
    }


def _non_asset_input_paths(
    planned: Mapping[str, Any], sources: Mapping[str, Mapping[str, Any]]
) -> list[Path]:
    non_asset = {name for name, source in sources.items() if "asset" not in source}
    paths: list[Path] = []
    for table in planned["inputs"]:
        match = _INPUT_FILE_RE.fullmatch(table["name"])
        if match and match.group(1) in non_asset:
            paths.append(Path(table["path"]))
    return paths


def _source_contract_stems(root: Path) -> set[str]:
    return {path.stem for path in (root / "sources").glob("*.json")}


def _is_local_built_input(path: Path, resolved_built: Path | None, stems: set[str]) -> bool:
    return (
        resolved_built is not None
        and path.resolve().is_relative_to(resolved_built)
        and path.stem in stems
    )


def files_read(
    planned: Mapping[str, Any],
    *,
    root: Path,
    sources: Mapping[str, Mapping[str, Any]],
    built_dir: Path | None = None,
    source_stems: set[str] | None = None,
) -> dict[str, str]:
    """The checksum of every non-asset input Parquet file not built from a local source contract."""
    resolved_built = built_dir.resolve() if built_dir is not None else None
    stems = _source_contract_stems(root) if source_stems is None else source_stems
    paths = [
        path
        for path in _non_asset_input_paths(planned, sources)
        if not _is_local_built_input(path, resolved_built, stems)
    ]
    return _hash_input_paths(paths)


def files_built(
    planned: Mapping[str, Any],
    *,
    root: Path,
    sources: Mapping[str, Mapping[str, Any]],
    built_dir: Path,
    source_stems: set[str] | None = None,
) -> dict[str, str]:
    """The checksum of every local `ddk run` input Parquet built in `built_dir` from `sources/`."""
    resolved_built = built_dir.resolve()
    stems = _source_contract_stems(root) if source_stems is None else source_stems
    paths = [
        path
        for path in _non_asset_input_paths(planned, sources)
        if _is_local_built_input(path, resolved_built, stems)
    ]
    return _hash_input_paths(paths)


def empty_tables(folder: Path, names: Iterable[str]) -> list[str]:
    """Contract tables that built with zero rows."""
    return [name for name in names if pq.read_metadata(folder / f"{name}.parquet").num_rows == 0]


def without_files(
    planned: Mapping[str, Any],
    *,
    sources: Mapping[str, Mapping[str, Any]],
    tables: Mapping[str, Path],
    reads_of: Callable[[str], Iterable[str]],
) -> set[str]:
    """The tables of a build that read a source without a file, themselves or through a table."""
    given = {_INPUT_SUFFIX_RE.sub("", table["name"]) for table in planned["inputs"]}
    found = {name for name in sources.keys() - given if "optional" not in sources[name]}
    for name in (step["name"] for step in planned["steps"]):  # each one after those it reads
        if name in tables and not found.isdisjoint(reads_of(name)):
            found.add(name)
    return found & tables.keys()


def allow_missing_summary(
    names: Iterable[str],
    empty: Iterable[str],
    lacking: set[str],
) -> list[str]:
    """Format the three `--allow-missing` status lines read by `scripts/new_wrong_rows.py`.

    `Built without a file:` stays a subset of `Tables with rows:` so a previously populated partial
    table is not exempted forever on subsequent PRs.
    """
    ordered = list(names)
    empty_set = set(empty)
    filled = [name for name in ordered if name not in empty_set]
    empty_missing = [name for name in empty if name in lacking]
    partly = [name for name in ordered if name in lacking and name not in empty_set]
    return [
        " ".join(["Tables with rows:", *filled]),
        " ".join(["Empty, since a file is missing:", *empty_missing]),
        " ".join(["Built without a file:", *partly]),
    ]
