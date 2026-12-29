"""Identify overlapping ENR results and assign stable choice IDs within each contest.

Silver uses the ODCS labels statewide/local. reporting_view exposes state/municipality to readers.
"""

from __future__ import annotations

from functools import cache
import hashlib
import json
import re
from typing import Any

import pandas as pd

from r2_silver_intake.intake.oracle import STATE_NAME_TO_ABBR

_NEW_ENGLAND_STATES: frozenset[str] = frozenset({"CT", "MA", "ME", "NH", "RI", "VT"})
_VALID_JURISDICTION_LEVELS: frozenset[str] = frozenset(
    {"statewide", "county", "local", "precinct", "unknown"}
)
_LOCAL_JUR_PREFIXES: tuple[str, ...] = ("city of ", "town of ", "village of ", "borough of ")
_STATEWIDE_PREFIX_RE = re.compile(r"^(?:state|commonwealth)\s+of\s+", re.IGNORECASE)
_CT_PLANNING_REGION_RE = re.compile(r"\bplanning\s+region\b", re.IGNORECASE)
_AK_DISTRICT_RE = re.compile(r"^(?:house\s+district|district)\s+\d+", re.IGNORECASE)
_LEGISLATIVE_DIST_RE = re.compile(
    r"\b(?:house|senate|congressional|legislative|council|board|school|assembly|"
    r"commissioner|supervisor|judicial|fire|water|utility|hospital|library|park|"
    r"community\s+college)\s+district\b",
    re.IGNORECASE,
)
_PRECINCT_LABEL_RE = re.compile(
    r"(?:^(?:precinct|pct\.?|election\s+district|e\.?d\.?|voting\s+district)\b[\s#:.-]*\d*)"
    r"|(?:^ward\b[\s#:.-]*\d+[a-z]?)"
    r"|(?:\b(?:precinct|pct\.?|election\s+district|voting\s+district)\s*#?\s*[a-z0-9-]+)"
    r"|(?:\bward\s+\d+\s+(?:district|dist\.?|precinct|pct\.?)\s*\d+)"
    r"|(?:\b(?:twp|township|borough|city|town)\s+\d+[a-z]?$)"
    r"|(?:^[a-z][a-z .'-]+?\s+(?:north|south|east|west|central)?"
    r"\s*(?:dist(?:rict)?\s*)?\d{1,4}[a-z]?$)"
    r"|(?:^[a-z][a-z .'-]+?\s+provisional$)",
    re.IGNORECASE,
)
_IL_MO_INDEP_BOARDS: frozenset[str] = frozenset(
    {
        "chicago",
        "bloomington",
        "danville",
        "east st. louis",
        "east st louis",
        "galesburg",
        "rockford",
        "kceb",
        "kansas city election board",
        "kansas city board of election commissioners",
    }
)
_NY_BOROUGHS: frozenset[str] = frozenset(
    {"bronx", "kings", "new york", "queens", "richmond", "manhattan", "brooklyn", "staten island"}
)
_COUNTY_EQUIV_CITIES: frozenset[str] = frozenset(
    {"baltimore city", "st. louis city", "st louis city", "saint louis city", "carson city"}
)
_SUMMARY_VENDORS: frozenset[str] = frozenset({"clarity_summary_csv", "clarity_summary_json"})
_REPORTING_LABELS = {"statewide": "state", "local": "municipality"}


def reporting_view(frame: pd.DataFrame) -> pd.DataFrame:
    """Return reader-facing levels without changing the stored Silver schema or summary flags."""
    return frame.assign(jurisdiction_level=frame["jurisdiction_level"].replace(_REPORTING_LABELS))


def normalize_reporting_grain(df: pd.DataFrame) -> None:
    """Normalize reader aliases and fill missing flags using the vendor's reporting format."""
    levels = df["jurisdiction_level"].fillna("unknown").astype(str).str.strip().str.lower()
    levels = levels.replace({label: key for key, label in _REPORTING_LABELS.items()})
    df["jurisdiction_level"] = levels.where(levels.isin(_VALID_JURISDICTION_LEVELS), "unknown")
    summary = df["is_summary"]
    df["is_summary"] = summary.where(summary.notna(), df["vendor"].isin(_SUMMARY_VENDORS)).astype(
        bool
    )


def _infer_jurisdiction_level(
    jname: str,
    *,
    state_abbr: str = "",
    section_key: str = "",
    has_local_results: bool = False,
    precinct_name: str = "",
) -> str:
    """Infer institutional geographic reporting level within the canonical ENR enum."""
    if (precinct_name or "").strip():
        return "precinct"
    raw = re.sub(r"\s+", " ", (jname or "").strip())
    if not raw:
        return "unknown"
    st = (state_abbr or "").strip().upper()
    jlow = raw.lower()
    stripped_state = _STATEWIDE_PREFIX_RE.sub("", jlow).strip()
    is_local_section = section_key == "localResults"

    if stripped_state in ("statewide", "state total", "all counties", "state"):
        return "statewide"
    # Never infer "statewide" on localResults matching state name (guards ID/UT/HI/IA/NY/AR/OK).
    if not is_local_section and (
        stripped_state in STATE_NAME_TO_ABBR or (st and jlow == st.lower())
    ):
        return "statewide"
    if st == "AK" and _AK_DISTRICT_RE.match(jlow):
        return "local"
    # CT 9 Planning Regions are county-equivalents (check before New England town fallback).
    if _CT_PLANNING_REGION_RE.search(jlow):
        return "county"
    if not _LEGISLATIVE_DIST_RE.search(raw) and _PRECINCT_LABEL_RE.search(raw):
        return "precinct"
    if " borough" in jlow or " census area" in jlow:
        if st == "AK" or jlow.endswith(" census area"):
            return "county"
        if st in ("PA", "NJ", "CT") or jlow.startswith("borough of "):
            return "local"
        if jlow.endswith(" borough"):
            return "county" if not st else "local"
    if (
        jlow.endswith(" parish")
        or jlow.endswith(" municipio")
        or (st == "PR" and jlow.startswith("municipio de "))
    ):
        return "county"
    if jlow in _COUNTY_EQUIV_CITIES:
        return "county"
    if st == "VA" and (jlow.endswith(" city") or jlow.startswith("city of ")):
        return "county"
    if st == "NY" and jlow in _NY_BOROUGHS:
        return "county"
    if jlow == "new york city":
        return "local"
    board_key = re.sub(r"^(?:city\s+of\s+)", "", jlow)
    board_key = re.sub(
        r"\s+(?:board\s+of\s+election(?:\s+commissioners)?|election\s+board|city)$",
        "",
        board_key,
    ).strip()
    if st in ("IL", "MO") and (jlow in _IL_MO_INDEP_BOARDS or board_key in _IL_MO_INDEP_BOARDS):
        return "local"
    if jlow.startswith(_LOCAL_JUR_PREFIXES) or jlow.endswith(
        (" city", " township", " town", " village", " borough")
    ):
        return "local"
    if jlow.endswith(" county"):
        return "county"
    if st in _NEW_ENGLAND_STATES:
        return "local"
    return "county"


def mark_enhancedvoting_summaries(rows: list[dict[str, Any]], parent_count: int) -> None:
    """Flag overlapping parent choices only. Vote modes may differ between levels."""
    if not parent_count:
        return

    def key(row: dict[str, Any]) -> tuple[str, str, str]:
        return (
            row["contest_id"] or row["contest_name"].strip(),
            row["choice_name"],
            row["party"],
        )

    # Most exports separate results from localResults. Some list all jurisdictions in results.
    local = set()
    breakdown = set()
    for i, row in enumerate(rows):
        if i >= parent_count:
            local.add(key(row))
        elif row["jurisdiction_level"] in ("county", "local", "precinct"):
            breakdown.add(key(row))
    for i in range(parent_count):
        row = rows[i]
        choice = key(row)
        row["is_summary"] = choice in local or (
            row["jurisdiction_level"] == "statewide" and choice in breakdown
        )


def _synthesize_choice_id(contest: str, name: str, party: str) -> str:
    """Hash separate fields so punctuation in the ballot labels cannot merge identities."""
    key = json.dumps([contest, name, party], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    if re.search(r"\bwrite[\s-]?in\b", name, re.I):
        slug = re.sub(r"[^a-z0-9]+", "-", f"{name} {party}".lower()).strip("-")
        return f"writein:{slug}:{digest[:8]}"
    return f"synth:{digest[:16]}"


def assign_choice_ids(df: pd.DataFrame) -> None:
    """Resolve distinct candidates before separating repeated rows within one reporting unit."""
    if df.empty:
        return
    # Group across counties and vote modes. A repeated ID for the same candidate is normal.
    contest = ["vendor", "source_r2_key", "contest_id", "contest_name"]
    by_id = df.groupby([*contest, "choice_id"], sort=False)
    ambiguous = by_id[["choice_name", "party"]].transform("nunique").gt(1).any(axis=1)
    needs_id = df["choice_id"].eq("") | ambiguous
    if needs_id.any():
        # Cache only for this export, not across successive input files.
        make_id = cache(_synthesize_choice_id)
        fields = ["contest_id", "contest_name", "choice_name", "party"]
        df.loc[needs_id, "choice_id"] = [
            make_id(cid or title, name, party)
            for cid, title, name, party in df.loc[needs_id, fields].itertuples(
                index=False, name=None
            )
        ]

    grain = [
        *contest,
        "jurisdiction_level",
        "is_summary",
        "jurisdiction_name",
        "precinct_name",
        "vote_type",
        "choice_id",
    ]
    rank = df.groupby(grain, dropna=False, sort=False).cumcount()
    repeated = rank.gt(0)
    if repeated.any():
        # Reserve existing vendor IDs such as "wi#dup2" when numbering repeated rows.
        suffix = "#dup"
        while df["choice_id"].str.contains(suffix, regex=False).any():
            suffix = "#" + suffix
        df.loc[repeated, "choice_id"] += suffix + (rank.loc[repeated] + 1).astype(str)
