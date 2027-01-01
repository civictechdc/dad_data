"""Names each survey number on the live website that this build changes and that has no mark.

The website takes its numbers from the last release and its marks from this repository. So a wrong number that is put
right here stays on the website until the next release, and until then its mark waits in
`answers/assets/until_release/`. Run it after `ddk run` has built `timeseries`.
"""

from __future__ import annotations

from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from answers import SOURCES, find_files, newest, published, published_files

ASSETS = ROOT / "answers" / "assets"
MARKS = [ASSETS / "corrections.csv", ASSETS / "until_release" / "corrections.csv"]
PLACE = ["Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"]


def unmarked(live: pd.DataFrame, built: pd.DataFrame, marks: pd.DataFrame) -> list[str]:
    """A number that the live table lacks is no reason for a mark: the website shows nothing wrong there."""
    rows = marks[marks["level"] == "row"]
    marked = {
        (*place, question)
        for *place, questions in rows[[*PLACE, "columns"]].itertuples(index=False)
        for question in questions.split(";")
    }
    live = live.astype({"Year": str}).set_index("eavs_row_id")
    built = built.set_index("eavs_row_id").reindex(live.index)
    found = []
    for question in live.select_dtypes("number").columns.intersection(built.columns):
        changed = live[question].notna() & ~live[question].eq(built[question]).fillna(False)
        for *place, before, after in zip(
            *(live.loc[changed, column] for column in [*PLACE, question]),
            built.loc[changed, question],
            strict=True,
        ):
            if (*place, question) not in marked:
                now = "nothing" if pd.isna(after) else f"{after:,.0f}"
                found.append(f"{' '.join(place)}: {question} {before:,.0f}, now {now}")
    return sorted(found)


def main() -> int:
    live = published(newest(SOURCES["timeseries"], published_files())[-1])
    built = find_files("timeseries", None)[-1]
    marks = pd.concat(pd.read_csv(path, dtype=str, keep_default_na=False) for path in MARKS)
    found = unmarked(pd.read_parquet(live), pd.read_parquet(built), marks)
    if found:
        print("The website shows these numbers without a mark until the next release:")
        print("\n".join(found))
        print("Add their marks in answers/assets/until_release/. The README says how.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
