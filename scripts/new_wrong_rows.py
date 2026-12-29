"""Names the rows that look wrong in one build of the answer tables, but not in the one before it.

Without the sources that aren't public, `answers.py --allow-missing` names rows on every build that
only look wrong for that reason. A row that is new came with the change.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys

START = "These rows look wrong:"


def named_rows(output: str) -> list[str]:
    """The rows that `answers.py` printed. Decimal numbers and counts change without a new row."""
    _, _, listed = output.partition(START)
    rows = (re.sub(r" -?\d+\.\d+| \(\d+\)$", "", line) for line in listed.splitlines())
    return [row for row in rows if row.strip()]


def new_rows(before: str, after: str) -> list[str]:
    known = set(named_rows(before))
    return [row for row in dict.fromkeys(named_rows(after)) if row not in known]


if __name__ == "__main__":
    if found := new_rows(*(Path(name).read_text() for name in sys.argv[1:3])):
        print("These rows look wrong since this change:", *found, sep="\n")
        sys.exit("Correct each one, or give the reason in answers/checked_answers.csv.")
