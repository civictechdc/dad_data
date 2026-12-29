"""Identify overlapping ENR results and assign stable choice IDs within each contest.

Silver uses the ODCS labels statewide/local. reporting_view exposes state/municipality to readers.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
import hashlib
import json
import re
from typing import Any

import pandas as pd

from r2_silver_intake.intake.adapters.cvr_vendor_fixes import WRITE_IN
from r2_silver_intake.intake.oracle import STATE_NAME_TO_ABBR

_NEW_ENGLAND_STATES: frozenset[str] = frozenset({"CT", "MA", "ME", "NH", "RI", "VT"})
_VALID_JURISDICTION_LEVELS: frozenset[str] = frozenset(
    {"statewide", "county", "local", "precinct", "unknown"}
)
_LOCAL_JUR_PREFIXES = ("city ", "town ", "township of ", "village ", "borough of ")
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
SUBORDINATE_LEVELS = {
    "statewide": {"county", "local", "precinct"},
    "county": {"local", "precinct"},
    "local": {"precinct"},
}


def reporting_view(frame: pd.DataFrame) -> pd.DataFrame:
    """Return reader-facing levels without changing the stored Silver schema or summary flags."""
    return frame.assign(jurisdiction_level=frame["jurisdiction_level"].replace(_REPORTING_LABELS))


def _boolean_flags(column: pd.Series, default: bool | pd.Series) -> pd.Series:
    """Use the vendor default only for missing flags. Reject unrecognized spellings."""
    if pd.api.types.is_bool_dtype(column):
        return column.fillna(default).astype(bool)
    if pd.api.types.is_numeric_dtype(column):
        # A missing cell can promote an integer 0/1 column to floating point.
        missing = column.isna()
        flags = column.map({1: True, 0: False})
    else:
        tokens = column.astype("string").str.strip().str.lower()
        missing = column.isna() | tokens.eq("")
        flags = tokens.map({"true": True, "1": True, "false": False, "0": False})
    if (~missing & flags.isna()).any():
        raise ValueError(f"Invalid {column.name} flag, expected true, false, 1 or 0")
    return flags.where(~missing, default).astype(bool)


def normalize_reporting_grain(df: pd.DataFrame) -> None:
    """Normalize reader aliases and fill missing flags using the vendor's reporting format."""
    levels = df["jurisdiction_level"].fillna("unknown").astype(str).str.strip().str.lower()
    levels = levels.replace({label: key for key, label in _REPORTING_LABELS.items()})
    df["jurisdiction_level"] = levels.where(levels.isin(_VALID_JURISDICTION_LEVELS), "unknown")
    df["is_summary"] = _boolean_flags(df["is_summary"], df["vendor"].isin(_SUMMARY_VENDORS))
    df["is_virtual_precinct"] = _boolean_flags(df["is_virtual_precinct"], False)


def _infer_jurisdiction_level(
    jname: str,
    *,
    state_abbr: str = "",
    section_key: str = "",
    precinct_name: str = "",
    fallback_level: str = "",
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
    state = STATE_NAME_TO_ABBR.get(stripped_state)
    if not is_local_section and ((state and (not st or state == st)) or jlow == st.lower()):
        return "statewide"
    if st == "AK" and _AK_DISTRICT_RE.match(jlow):
        return "local"
    # CT 9 Planning Regions are county-equivalents (check before New England town fallback).
    if _CT_PLANNING_REGION_RE.search(jlow):
        return "county"
    if not _LEGISLATIVE_DIST_RE.search(raw) and _PRECINCT_LABEL_RE.search(raw):
        return "precinct"
    if st == "AK" and "anchorage" in jlow:
        return "county"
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
    if jlow.endswith(" county") or " and county " in jlow:
        return "county"
    if jlow.startswith(_LOCAL_JUR_PREFIXES) or jlow.endswith(
        (" city", " township", " twp", " town", " village", " borough", " municipality")
    ):
        return "local"
    if fallback_level:
        return fallback_level
    if st in _NEW_ENGLAND_STATES:
        return "local"
    return "county"


def _norm(label: str) -> str:
    return " ".join(label.lower().split())


@dataclass
class ReportingSection:
    """Keep section boundaries until namesakes and geographic overlap are resolved."""

    name: str
    level: str
    rows: list[dict[str, Any]]
    county: str = ""
    municipality: str = ""
    from_local_results: bool = False

    @property
    def scope(self) -> tuple[str, str]:
        return self.level, _norm(self.name)


def _resolve_namesakes(sections: list[ReportingSection]) -> None:
    # Sum the emitted vote modes once. vendor_total_votes is repeated on every mode.
    states = [s for s in sections if s.level == "statewide"]
    if len(states) < 2:
        return
    rollup = max(states, key=lambda s: sum(row["votes"] for row in s.rows))
    for section in states:
        if section is not rollup and _norm(section.name) in STATE_NAME_TO_ABBR:
            section.level = "county"


def _parent_scopes(
    section: ReportingSection, names: dict[str, set[str]], *, multiple_results: bool
) -> Iterator[tuple[str, str]]:
    """A lone parent can cover unlabeled details. Multiple parents need a geographic link."""
    for level, subordinate in SUBORDINATE_LEVELS.items():
        if section.level not in subordinate or not names.get(level):
            continue
        candidates = names[level]
        if level != "statewide":
            explicit = section.county if level == "county" else section.municipality
            if explicit:
                candidates = candidates & {_norm(explicit)}
            elif len(candidates) > 1 or (section.from_local_results and multiple_results):
                # Prefer "Lake View" over "Lake" in "Lake View Precinct 1".
                label = _norm(section.name)
                while label and label not in candidates:
                    label = label.rpartition(" ")[0]
                candidates = {label} if label else set()
        for name in candidates:
            yield level, name


def _choice_keys(row: dict[str, Any]) -> Iterator[tuple[str, str, str]]:
    """County exports can omit or localize contest IDs. Keep IDs separate from titles."""
    choice = _norm(row["choice_name"])
    for field in ("contest_id", "contest_name"):
        contest = _norm(row[field])
        if contest:
            yield field, contest, choice


def mark_enhancedvoting_summaries(sections: list[ReportingSection]) -> None:
    """Match each rollup against subordinate choices, independent of vote mode and order."""
    _resolve_namesakes(sections)
    names: dict[str, set[str]] = defaultdict(set)
    for section in sections:
        names[section.level].add(_norm(section.name))

    # Index parties by geography and choice. A missing party can match either side,
    # but two different named fusion lines for a candidate are distinct votes.
    coverage: dict[tuple[str, str], dict[tuple[str, str, str], set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )

    def index_detail(scope: tuple[str, str], detail: ReportingSection) -> None:
        parties = coverage[scope]
        for row in detail.rows:
            party = _norm(row["party"])
            for key in _choice_keys(row):
                parties[key].add(party)

    def flag(section: ReportingSection) -> None:
        parties = coverage.get(section.scope, {})
        for row in section.rows:
            row["jurisdiction_level"] = section.level
            party = _norm(row["party"])
            row["is_summary"] = bool(parties) and any(
                key in parties and (not party or "" in parties[key] or party in parties[key])
                for key in _choice_keys(row)
            )

    results = [s for s in sections if not s.from_local_results]
    local = [s for s in sections if s.from_local_results]
    result_names: dict[str, set[str]] = defaultdict(set)
    for section in results:
        result_names[section.level].add(_norm(section.name))
    for section in results:
        for scope in _parent_scopes(section, result_names, multiple_results=len(results) > 1):
            index_detail(scope, section)
    for section in local:
        for scope in _parent_scopes(section, names, multiple_results=len(results) > 1):
            index_detail(scope, section)
    # A jurisdiction can be repeated verbatim in localResults. Only the copy in
    # results is a rollup, so finish flagging localResults before indexing those copies.
    for section in local:
        flag(section)
    if len(results) == 1:
        # In single-results EnhancedVoting exports, every localResults entry is subordinate.
        for section in local:
            index_detail(results[0].scope, section)
    else:
        result_scopes = {s.scope for s in results}
        for section in local:
            if section.scope in result_scopes:
                index_detail(section.scope, section)
    for section in results:
        flag(section)


def _synthesize_choice_id(contest: str, name: str, party: str) -> str:
    """Hash separate fields so punctuation in the ballot labels cannot merge identities."""
    key = json.dumps([contest, name, party], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    if WRITE_IN.search(name):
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
