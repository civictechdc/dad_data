"""Map structured JSON buckets onto the shared ENR geography and contest rules."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
import re
from typing import Any

from r2_silver_intake.intake.adapters.enr_grain import (
    _LEGISLATIVE_DIST_RE,
    SUBORDINATE_LEVELS,
    ReportingSection,
    _infer_jurisdiction_level,
    _norm,
    _resolve_namesakes,
)
from r2_silver_intake.intake.oracle import STATE_NAME_TO_ABBR

# A letter needs a separator so "AD A" is a district and "Ada County" is not.
_DISTRICT_CODE_RE = re.compile(
    r"(?:^district|\b(?:state\s+(?:house|senate)|hd|sd|ad|cd))(?:[\s#-]*\d+[a-z]?|[\s#-]+[a-z])\b",
    re.IGNORECASE,
)


def infer_json_jurisdiction_level(
    jurisdiction_name: str,
    precinct_name: str,
    *,
    state_abbr: str = "",
    state_name: str = "",
    default_level: str = "unknown",
) -> str:
    """Preserve Tally's explicit bucket and district hints for the shared classifier."""
    if precinct_name.strip() or default_level == "precinct":
        return "precinct"
    if not jurisdiction_name.strip():
        return default_level
    label = _norm(jurisdiction_name)
    if _LEGISLATIVE_DIST_RE.search(label) or _DISTRICT_CODE_RE.search(label):
        return "local"
    municipal_board = "county" not in label and any(
        token in label for token in ("election commission", "board of election", "election board")
    )
    bucket_level = default_level if default_level in ("statewide", "county", "local") else ""
    return _infer_jurisdiction_level(
        jurisdiction_name,
        state_abbr=state_abbr or STATE_NAME_TO_ABBR.get(_norm(state_name), ""),
        section_key="localResults" if default_level in ("county", "local") else "",
        fallback_level="local" if municipal_board else bucket_level,
    )


def mark_contest_summaries(buckets: Sequence[list[dict[str, Any]]]) -> None:
    """Compare only sections of the same contest, falling back to title for missing IDs."""
    by_title_only = {
        _norm(row["contest_name"]) for bucket in buckets for row in bucket if not row["contest_id"]
    }
    contests: dict[tuple[str, str], list[ReportingSection]] = defaultdict(list)
    for bucket in buckets:
        # Keep separate source buckets even when both were filed as "New York".
        # Choices and vote modes within a bucket belong to the same reporting unit.
        units: dict[tuple[str, str, str, str], ReportingSection] = {}
        for row in bucket:
            title = _norm(row["contest_name"])
            cid = "" if title in by_title_only else row["contest_id"]
            name, level = row["jurisdiction_name"], row["jurisdiction_level"]
            key = (title, cid, name, level)
            if key not in units:
                units[key] = ReportingSection(name, level, [])
                contests[title, cid].append(units[key])
            units[key].rows.append(row)

    for sections in contests.values():
        _resolve_namesakes(sections)
        levels = {section.level for section in sections}
        for section in sections:
            summary = bool(levels & SUBORDINATE_LEVELS.get(section.level, set()))
            for row in section.rows:
                row["jurisdiction_level"] = section.level
                if summary:
                    row["is_summary"] = True
