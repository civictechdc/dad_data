"""Names the rows that look wrong in one build of the answer tables, but not in the one before it.

Without the sources that aren't public, `answers.py --allow-missing` names rows on every build that
only look wrong for that reason. A row or header-only count growth that is new came with the change.
The one exception is a table that lacks a file and had no rows before: it is new, and its first
build can't fill it. It may be empty, it may lack states or counties, and its newest numbers may be
far above the years that it has.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys

START = "These rows look wrong:"
FILLED = "Tables with rows:"
EMPTY = "Empty, since a file is missing:"
PARTLY = "Built without a file:"
_COUNT_SUFFIX = re.compile(r" \((\d+)\)$")
_DECIMAL = re.compile(r" -?\d+\.\d+")


def _format_header(header: str, count: int | None) -> str:
    return f"{header} ({count})" if count is not None else header


def parse_blocks(output: str) -> dict[str, tuple[int | None, list[str]]]:
    """Parse violation output into `{rule_header: (count, normalized_detail_rows)}`.

    Decimal numbers inside indented detail rows are stripped so float drift without a new row
    stays quiet, while rule counts are kept for header-only checks and detail rows stay scoped to
    their parent rule header.
    """
    _, _, listed = output.partition(START)
    blocks: dict[str, tuple[int | None, list[str]]] = {}
    current: str | None = None
    for raw in listed.splitlines():
        if not raw.strip():
            continue
        if raw.startswith(" ") and current is not None:
            blocks[current][1].append(_DECIMAL.sub("", raw))
            continue
        match = _COUNT_SUFFIX.search(raw)
        header = raw[: match.start()] if match else raw
        count = int(match.group(1)) if match else None
        if header not in blocks:
            blocks[header] = (count, [])
        else:
            prev_count, prev_rows = blocks[header]
            merged = (
                max(c for c in (prev_count, count) if c is not None)
                if prev_count is not None or count is not None
                else None
            )
            blocks[header] = (merged, prev_rows)
        current = header
    return blocks


def tables(output: str, start: str) -> set[str]:
    """The tables that the build named on the line that begins with `start`."""
    lines = (line for line in output.splitlines() if line.startswith(start))
    return set(next(lines, start).removeprefix(start).split())


def new_and_partly_built(before: str, after: str) -> set[str]:
    """New tables with only some of their rows. The rules in `needs_all_rows` can't judge them yet."""
    filled = tables(before, FILLED)
    return tables(after, PARTLY) - filled if filled else set()


def needs_all_rows(header: str) -> bool:
    """Whether a rule looks for a table's missing places or compares it with its earlier years."""
    return ".every_" in header or header.endswith(".not_far_above_before")


def new_rows(before: str, after: str) -> list[str]:
    """Return rule headers and detail rows that are new or grew relative to `before`."""
    before_blocks = parse_blocks(before)
    after_blocks = parse_blocks(after)
    for table in tables(after, EMPTY) - tables(before, FILLED):
        after_blocks.pop(f"{table}.row_count", None)
    for table in new_and_partly_built(before, after):
        for header in [header for header in after_blocks if needs_all_rows(header)]:
            count, rows = after_blocks.pop(header)
            kept = [row for row in rows if not row.startswith(f"  table {table},")]
            if kept or not rows:
                left = count if count is None else count - len(rows) + len(kept)
                after_blocks[header] = (left, kept)
    found: list[str] = []

    for header, (after_count, after_rows) in after_blocks.items():
        unique_after = list(dict.fromkeys(after_rows))
        if header not in before_blocks:
            found.append(_format_header(header, after_count))
            found.extend(unique_after)
            continue

        before_count, before_rows = before_blocks[header]
        if unique_after and before_rows:
            known = set(before_rows)
            unseen = [row for row in unique_after if row not in known]
            if unseen:
                found.append(_format_header(header, after_count))
                found.extend(unseen)
            elif (
                after_count is not None and before_count is not None and after_count > before_count
            ):
                found.append(f"{header} ({before_count} -> {after_count})")
        elif unique_after and not before_rows:
            # Rule transitioned from header-only to detail rows; fail closed so rows are visible.
            found.append(_format_header(header, after_count))
            found.extend(unique_after)
        elif not unique_after and before_rows:
            # Rule lost detail-row visibility; flag so future regressions cannot hide silently.
            if after_count is not None and before_count is not None and after_count > before_count:
                found.append(f"{header} ({before_count} -> {after_count})")
            else:
                found.append(_format_header(header, after_count))
        elif after_count is not None and before_count is not None:
            if after_count > before_count:
                found.append(f"{header} ({before_count} -> {after_count})")
        elif after_count is not None and before_count is None:
            found.append(_format_header(header, after_count))

    return found


if __name__ == "__main__":
    outputs = [Path(name).read_text() for name in sys.argv[1:3]]
    if waiting := sorted(new_and_partly_built(*outputs)):
        print(
            "New, and not checked for missing places or against earlier years, since a file is missing:",
            *waiting,
        )
    if found := new_rows(*outputs):
        print("These rows look wrong since this change:", *found, sep="\n")
        sys.exit("Correct each one, or give the reason in answers/checked_answers.csv.")
