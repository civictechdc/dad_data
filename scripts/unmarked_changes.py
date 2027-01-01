"""Names each survey number on the live website that this build changes and that has no mark.

The website takes its numbers from the last release and its marks from this repository. So a wrong number that is put
right here stays on the website until the next release, and until then its mark waits in
`answers/assets/until_release/`. Run it after `ddk run` has built `timeseries`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
import fnmatch
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from answers import OUT, SOURCES, newest, published, published_files

ASSETS = ROOT / "answers" / "assets"
MARKS = (ASSETS / "corrections.csv", ASSETS / "until_release" / "corrections.csv")
PLACE = ["Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"]


def _normalize_place(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize PLACE columns to plain strings, treating missing or 'NA' FIPSCode as ''."""
    normalized = frame.copy()
    for column in PLACE:
        if column not in normalized.columns:
            continue
        series = normalized[column]
        if column == "Year":
            if pd.api.types.is_float_dtype(series):
                non_null = series.dropna()
                if non_null.eq(non_null.round()).all():
                    series = series.astype("Int64")
            values = series.astype("string").fillna("").str.strip()
            if series.dtype == object:
                values = values.str.replace(r"^(\d+)\.0$", r"\1", regex=True)
            normalized[column] = values.astype(str)
        elif column == "FIPSCode":
            values = series.astype("string").fillna("").str.strip()
            normalized[column] = values.where(values.str.upper() != "NA", "").astype(str)
        else:
            normalized[column] = series.astype("string").fillna("").astype(str)
    return normalized


def _index_marks(marks: pd.DataFrame) -> dict[tuple[str, str, str, str], list[str]]:
    """Index row-level column patterns by normalized (Year, State_Abbr, FIPSCode, Jurisdiction_Name)."""
    rows = _normalize_place(marks[marks["level"] == "row"])
    by_place: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    for year, state, fips, name, questions in rows[[*PLACE, "columns"]].itertuples(index=False):
        patterns = [pattern.strip() for pattern in str(questions).split(";") if pattern.strip()]
        if patterns:
            by_place[(year, state, fips, name)].extend(patterns)
    return by_place


def _is_marked(
    place: tuple[str, str, str, str],
    question: str,
    by_place: dict[tuple[str, str, str, str], list[str]],
) -> bool:
    """Match literal names and `*` globs for the exact normalized place key."""
    return any(fnmatch.fnmatchcase(question, pattern) for pattern in by_place.get(place, ()))


def unmarked(live: pd.DataFrame, built: pd.DataFrame, marks: pd.DataFrame) -> list[str]:
    """A number that the live table lacks is no reason for a mark: the website shows nothing wrong there."""
    by_place = _index_marks(marks)
    live = _normalize_place(live).set_index("eavs_row_id")
    built = _normalize_place(built).set_index("eavs_row_id").reindex(live.index)
    found = []
    for question in live.select_dtypes("number").columns.intersection(built.columns):
        changed = live[question].notna() & ~live[question].eq(built[question]).fillna(False)
        for *place, before, after in zip(
            *(live.loc[changed, column] for column in [*PLACE, question]),
            built.loc[changed, question],
            strict=True,
        ):
            place_key = (place[0], place[1], place[2], place[3])
            if not _is_marked(place_key, question, by_place):
                now = "nothing" if pd.isna(after) else f"{after:,.0f}"
                label = " ".join(part for part in place_key if part)
                found.append(f"{label}: {question} {before:,.0f}, now {now}")
    return sorted(found)


def resolve_built_timeseries(out_dir: Path = OUT) -> Path:
    """Resolve locally built `timeseries` parquet from `out/data`, failing closed if absent or failed."""
    failed = newest(SOURCES["timeseries"], sorted((out_dir / "failed").glob("*.parquet")))
    if failed:
        raise ValueError(
            f"{failed[-1]} failed its checks. Correct it, or delete it before comparing."
        )
    built = newest(SOURCES["timeseries"], sorted((out_dir / "data").glob("*.parquet")))
    if not built:
        raise FileNotFoundError(
            f"No locally built timeseries parquet found in {out_dir / 'data'}. "
            "Run `ddk run project.ddk.json timeseries ... --output out` first."
        )
    return built[-1]


def main(
    *,
    out_dir: Path = OUT,
    live_path: Path | None = None,
    built_path: Path | None = None,
    marks_paths: Sequence[Path] = MARKS,
) -> int:
    try:
        if live_path is None:
            live_files = newest(SOURCES["timeseries"], published_files())
            if not live_files:
                raise FileNotFoundError("No published timeseries parquet found in live catalog.")
            live = published(live_files[-1])
        else:
            live = live_path
        built = resolve_built_timeseries(out_dir) if built_path is None else built_path
        if not live.is_file():
            raise FileNotFoundError(f"Live timeseries parquet not found: {live}")
        if not built.is_file():
            raise FileNotFoundError(f"Built timeseries parquet not found: {built}")
        if built.resolve() == live.resolve():
            raise ValueError(f"Refusing to compare timeseries against itself: {built.resolve()}")
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    marks = pd.concat(
        (pd.read_csv(path, dtype=str, keep_default_na=False) for path in marks_paths),
        ignore_index=True,
    )
    found = unmarked(pd.read_parquet(live), pd.read_parquet(built), marks)
    if found:
        print("The website shows these numbers without a mark until the next release:")
        print("\n".join(found))
        print("Add their marks in answers/assets/until_release/. The README says how.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
