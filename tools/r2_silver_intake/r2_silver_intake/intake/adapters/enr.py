"""Unified ENR adapter: EnhancedVoting JSON, Clarity detail.xml, and AZ cdn1.arizona.vote.

All three vendor formats emit the exact same canonical ``election_results_canonical``
Silver Parquet schema (including ballot-mode ``vote_type`` splits when published) and
verify internal sum-to-total vote conservation before writing.
"""

from __future__ import annotations

from collections.abc import Sequence
import hashlib
import io
import json
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

import pandas as pd
import pyarrow as pa

from r2_silver_intake.intake.oracle import STATE_NAME_TO_ABBR

ELECTION_RESULTS_COLUMNS: tuple[str, ...] = (
    "vendor",
    "source_r2_key",
    "source_sha256",
    "source_trust",
    "election_name",
    "election_date",
    "state_abbr",
    "jurisdiction_name",
    "precinct_name",
    "contest_id",
    "contest_name",
    "contest_type",
    "vote_for",
    "choice_id",
    "choice_name",
    "party",
    "vote_type",
    "votes",
    "precincts_participating",
    "precincts_reported",
    "vendor_total_votes",
    "is_virtual_precinct",
    "jurisdiction_level",
    "is_summary",
)

ELECTION_RESULTS_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("vendor", pa.string()),
        ("source_r2_key", pa.string()),
        ("source_sha256", pa.string()),
        ("source_trust", pa.string()),
        ("election_name", pa.string()),
        ("election_date", pa.string()),
        ("state_abbr", pa.string()),
        ("jurisdiction_name", pa.string()),
        ("precinct_name", pa.string()),
        ("contest_id", pa.string()),
        ("contest_name", pa.string()),
        ("contest_type", pa.string()),
        ("vote_for", pa.int64()),
        ("choice_id", pa.string()),
        ("choice_name", pa.string()),
        ("party", pa.string()),
        ("vote_type", pa.string()),
        ("votes", pa.int64()),
        ("precincts_participating", pa.int64()),
        ("precincts_reported", pa.int64()),
        ("vendor_total_votes", pa.int64()),
        ("is_virtual_precinct", pa.bool_()),
        ("jurisdiction_level", pa.string()),
        ("is_summary", pa.bool_()),
    ]
)

_TRAILING_PARTY_RE = re.compile(r"\s*\(([A-Z]{2,5})\)\s*$")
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
_ENR_STRIP_COLS: tuple[str, ...] = (
    "vendor",
    "source_r2_key",
    "election_name",
    "election_date",
    "state_abbr",
    "jurisdiction_name",
    "precinct_name",
    "contest_id",
    "contest_name",
    "contest_type",
    "choice_id",
    "choice_name",
    "party",
    "vote_type",
)


def _opt_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        try:
            return int(float(str(val).replace(",", "")))
        except (TypeError, ValueError):
            return None


def _split_trailing_party(choice_name: str) -> tuple[str, str]:
    m = _TRAILING_PARTY_RE.search(choice_name or "")
    if m:
        return choice_name[: m.start()].strip(), m.group(1).upper()
    return (choice_name or "").strip(), ""


def _empty_results_df() -> pd.DataFrame:
    return pd.DataFrame(columns=list(ELECTION_RESULTS_COLUMNS))


def _synthesize_choice_id(choice_name: str, party: str = "") -> str:
    """Synthesize a deterministic non-empty choice_id when upstream omits an option ID."""
    cname = (choice_name or "").strip()
    pnorm = (party or "").strip()
    low = cname.lower()
    digest = hashlib.sha256(f"{cname}|{pnorm}".encode("utf-8")).hexdigest()
    if "write" in low and ("in" in low or low.startswith("write")):
        slug = re.sub(r"[^a-z0-9]+", "-", low).strip("-") or "writein"
        if pnorm:
            pslug = re.sub(r"[^a-z0-9]+", "-", pnorm.lower()).strip("-")
            if pslug:
                return f"writein:{slug}:{pslug}:{digest[:8]}"
        return f"writein:{slug}:{digest[:8]}"
    return f"synth:{digest[:12]}"


def finalize_enr_frame(rows_or_df: pd.DataFrame | Sequence[dict[str, Any]]) -> pd.DataFrame:
    """Normalize, fill fallback IDs, strip whitespace, dedup blank zeros, and align to 24 cols."""
    if isinstance(rows_or_df, pd.DataFrame):
        if rows_or_df.empty:
            return _empty_results_df()
        df = rows_or_df.copy()
    else:
        if not rows_or_df:
            return _empty_results_df()
        df = pd.DataFrame(rows_or_df)

    has_is_summary_col = "is_summary" in df.columns
    for col in ELECTION_RESULTS_COLUMNS:
        if col not in df.columns:
            if col == "jurisdiction_level":
                df[col] = "unknown"
            elif col == "is_summary":
                df[col] = None
            elif col == "is_virtual_precinct":
                df[col] = False
            elif col in (
                "vote_for",
                "precincts_participating",
                "precincts_reported",
                "vendor_total_votes",
            ):
                df[col] = None
            elif col == "votes":
                df[col] = 0
            else:
                df[col] = ""

    for col in _ENR_STRIP_COLS:
        df[col] = df[col].fillna("").astype(str).str.strip()

    df["jurisdiction_level"] = (
        df["jurisdiction_level"]
        .fillna("unknown")
        .astype(str)
        .str.strip()
        .str.lower()
        .map(lambda v: v if v in _VALID_JURISDICTION_LEVELS else "unknown")
    )
    if has_is_summary_col:
        missing_summary = df["is_summary"].isna()
        if missing_summary.any():
            df.loc[missing_summary, "is_summary"] = df.loc[missing_summary, "vendor"].isin(
                _SUMMARY_VENDORS
            )
    else:
        df["is_summary"] = df["vendor"].isin(_SUMMARY_VENDORS)
    df["is_summary"] = df["is_summary"].fillna(False).astype(bool)
    df["is_virtual_precinct"] = df["is_virtual_precinct"].fillna(False).astype(bool)

    empty_choice = df["choice_name"].fillna("").astype(str).str.strip() == ""
    if empty_choice.any():
        drop_blank_zero = empty_choice & (df["votes"].fillna(0) == 0)
        if drop_blank_zero.any():
            df = df.loc[~drop_blank_zero].reset_index(drop=True)
            empty_choice = df["choice_name"].fillna("").astype(str).str.strip() == ""
        if empty_choice.any():
            df.loc[empty_choice, "choice_name"] = "(unspecified choice)"

    empty_choice_id = df["choice_id"] == ""
    if empty_choice_id.any():
        df.loc[empty_choice_id, "choice_id"] = [
            _synthesize_choice_id(cn, pt)
            for cn, pt in zip(
                df.loc[empty_choice_id, "choice_name"],
                df.loc[empty_choice_id, "party"],
                strict=False,
            )
        ]

    df = df.reindex(columns=list(ELECTION_RESULTS_COLUMNS))

    # Deterministically disambiguate duplicate (choice_id, choice_name, party) within the same
    # reporting grain + vote_type using #dup2, #dup3, ... suffixes.
    disambig_key = [
        "source_r2_key",
        "jurisdiction_level",
        "is_summary",
        "jurisdiction_name",
        "precinct_name",
        "contest_id",
        "contest_name",
        "vote_type",
        "choice_id",
        "choice_name",
        "party",
    ]
    dup_rank = df.groupby(disambig_key, dropna=False, sort=False).cumcount()
    has_dup = dup_rank > 0
    if has_dup.any():
        df.loc[has_dup, "choice_id"] = [
            f"{cid}#dup{r + 1}"
            for cid, r in zip(
                df.loc[has_dup, "choice_id"],
                dup_rank.loc[has_dup],
                strict=False,
            )
        ]
    return df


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


def _infer_enhancedvoting_grain(
    *,
    section_key: str,
    has_local_results: bool,
    state_abbr: str,
    jurisdiction_name: str,
    precinct_name: str = "",
) -> tuple[str, bool]:
    j_level = _infer_jurisdiction_level(
        jurisdiction_name,
        state_abbr=state_abbr,
        section_key=section_key,
        has_local_results=has_local_results,
        precinct_name=precinct_name,
    )
    is_summary = section_key == "results" and has_local_results
    return j_level, is_summary


def parse_enhancedvoting_json(
    payload: bytes | dict[str, Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    jurisdiction_name: str = "",
    source_trust: str = "official_or_primary",
) -> pd.DataFrame:
    """Normalize an EnhancedVoting ``export-*.json`` payload (with ballot-mode splits)."""
    obj = json.loads(payload) if isinstance(payload, (bytes, bytearray, str)) else payload
    if not isinstance(obj, dict):
        return _empty_results_df()

    e_name = str(obj.get("electionName") or "").strip()
    e_date = str(obj.get("electionDate") or "").strip()
    local_raw = obj.get("localResults")
    if isinstance(local_raw, dict):
        has_local_results = bool(local_raw.get("ballotItems"))
    elif isinstance(local_raw, list):
        has_local_results = any(
            isinstance(sec, dict) and bool(sec.get("ballotItems")) for sec in local_raw
        )
    else:
        has_local_results = False
    rows: list[dict[str, Any]] = []

    for section_key in ("results", "localResults"):
        section = obj.get(section_key)
        if isinstance(section, dict):
            sections: Sequence[dict[str, Any]] = [section]
        elif isinstance(section, list):
            sections = section
        else:
            sections = []
        for sec in sections:
            if not isinstance(sec, dict):
                continue
            if section_key == "localResults":
                jname = str(sec.get("name") or "").strip() or jurisdiction_name.strip()
            else:
                jname = (jurisdiction_name or str(sec.get("name") or "")).strip()
            j_level, is_summary = _infer_enhancedvoting_grain(
                section_key=section_key,
                has_local_results=has_local_results,
                state_abbr=state_abbr,
                jurisdiction_name=jname,
                precinct_name="",
            )
            for item in sec.get("ballotItems") or []:
                if not isinstance(item, dict):
                    continue
                c_id = str(item.get("id") or "")
                c_name = str(item.get("name") or "")
                c_type = str(item.get("contestType") or item.get("type") or "")
                vote_for = _opt_int(item.get("voteFor"))
                p_part = _opt_int(item.get("precinctsParticipating"))
                p_rep = _opt_int(item.get("precinctsReporting"))
                for opt in item.get("ballotOptions") or []:
                    if not isinstance(opt, dict):
                        continue
                    ch_id = str(opt.get("id") or "").strip()
                    ch_name = str(opt.get("name") or "").strip()
                    party = str(opt.get("politicalParty") or "").strip()
                    if not ch_id:
                        ch_id = _synthesize_choice_id(ch_name, party)
                    total_v = _opt_int(opt.get("voteCount"))
                    group_res = opt.get("groupResults") or []
                    group_sum = sum(
                        _opt_int(gr.get("voteCount")) or 0
                        for gr in group_res
                        if isinstance(gr, dict)
                    )
                    # Guard against counties that emit all-zero placeholder groupResults while
                    # reporting actual votes only on top-level voteCount (e.g., GA Bartow County).
                    if group_res and (group_sum > 0 or (total_v or 0) == 0):
                        for gr in group_res:
                            if not isinstance(gr, dict):
                                continue
                            rows.append(
                                {
                                    "vendor": "enhancedvoting",
                                    "source_r2_key": source_r2_key,
                                    "source_sha256": source_sha256,
                                    "source_trust": source_trust,
                                    "election_name": e_name,
                                    "election_date": e_date,
                                    "state_abbr": state_abbr,
                                    "jurisdiction_name": jname,
                                    "precinct_name": "",
                                    "contest_id": c_id,
                                    "contest_name": c_name,
                                    "contest_type": c_type,
                                    "vote_for": vote_for,
                                    "choice_id": ch_id,
                                    "choice_name": ch_name,
                                    "party": party,
                                    "vote_type": str(gr.get("groupName") or "UNKNOWN"),
                                    "votes": _opt_int(gr.get("voteCount")) or 0,
                                    "precincts_participating": p_part,
                                    "precincts_reported": p_rep,
                                    "vendor_total_votes": total_v,
                                    "is_virtual_precinct": bool(gr.get("isFromVirtualPrecinct")),
                                    "jurisdiction_level": j_level,
                                    "is_summary": is_summary,
                                }
                            )
                    else:
                        rows.append(
                            {
                                "vendor": "enhancedvoting",
                                "source_r2_key": source_r2_key,
                                "source_sha256": source_sha256,
                                "source_trust": source_trust,
                                "election_name": e_name,
                                "election_date": e_date,
                                "state_abbr": state_abbr,
                                "jurisdiction_name": jname,
                                "precinct_name": "",
                                "contest_id": c_id,
                                "contest_name": c_name,
                                "contest_type": c_type,
                                "vote_for": vote_for,
                                "choice_id": ch_id,
                                "choice_name": ch_name,
                                "party": party,
                                "vote_type": "TOTAL",
                                "votes": total_v or 0,
                                "precincts_participating": p_part,
                                "precincts_reported": p_rep,
                                "vendor_total_votes": total_v,
                                "is_virtual_precinct": False,
                                "jurisdiction_level": j_level,
                                "is_summary": is_summary,
                            }
                        )
    return finalize_enr_frame(rows)


def parse_clarity_detail_xml(
    payload: bytes,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    source_trust: str = "official_or_primary",
) -> pd.DataFrame:
    """Normalize a Clarity ENR ``detail.xml`` or ``detailxml.zip`` payload."""
    xml_bytes = payload
    if payload[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            xml_name = next((n for n in zf.namelist() if n.lower().endswith(".xml")), None)
            if xml_name is None:
                return _empty_results_df()
            xml_bytes = zf.read(xml_name)

    root = ET.fromstring(xml_bytes)
    e_name = (root.findtext("ElectionName") or "").strip()
    e_date = (root.findtext("ElectionDate") or "").strip()
    region = (root.findtext("Region") or "").strip()
    rows: list[dict[str, Any]] = []

    for contest in root.findall("Contest"):
        c_id = contest.attrib.get("key", "")
        c_name = contest.attrib.get("text", "")
        c_type = "BallotMeasure" if contest.attrib.get("isQuestion") == "true" else "Candidate"
        vote_for = _opt_int(contest.attrib.get("voteFor"))
        p_part = _opt_int(contest.attrib.get("precinctsParticipating")) or _opt_int(
            contest.attrib.get("precinctsReporting")
        )
        p_rep = _opt_int(contest.attrib.get("precinctsReported"))
        for choice in contest.findall("Choice"):
            ch_id = choice.attrib.get("key", "")
            ch_name = choice.attrib.get("text", "")
            party = choice.attrib.get("party", "")
            total_v = _opt_int(choice.attrib.get("totalVotes"))
            vote_types = choice.findall("VoteType")
            vt_sum = sum(_opt_int(vt.attrib.get("votes")) or 0 for vt in vote_types)
            if vote_types and (vt_sum > 0 or (total_v or 0) == 0):
                for vt in vote_types:
                    rows.append(
                        {
                            "vendor": "clarity_xml",
                            "source_r2_key": source_r2_key,
                            "source_sha256": source_sha256,
                            "source_trust": source_trust,
                            "election_name": e_name,
                            "election_date": e_date,
                            "state_abbr": state_abbr,
                            "jurisdiction_name": region,
                            "precinct_name": "",
                            "contest_id": c_id,
                            "contest_name": c_name,
                            "contest_type": c_type,
                            "vote_for": vote_for,
                            "choice_id": ch_id,
                            "choice_name": ch_name,
                            "party": party,
                            "vote_type": vt.attrib.get("name", "UNKNOWN"),
                            "votes": _opt_int(vt.attrib.get("votes")) or 0,
                            "precincts_participating": p_part,
                            "precincts_reported": p_rep,
                            "vendor_total_votes": total_v,
                            "is_virtual_precinct": False,
                            "jurisdiction_level": _infer_jurisdiction_level(
                                region, state_abbr=state_abbr, precinct_name=""
                            ),
                            "is_summary": False,
                        }
                    )
            else:
                rows.append(
                    {
                        "vendor": "clarity_xml",
                        "source_r2_key": source_r2_key,
                        "source_sha256": source_sha256,
                        "source_trust": source_trust,
                        "election_name": e_name,
                        "election_date": e_date,
                        "state_abbr": state_abbr,
                        "jurisdiction_name": region,
                        "precinct_name": "",
                        "contest_id": c_id,
                        "contest_name": c_name,
                        "contest_type": c_type,
                        "vote_for": vote_for,
                        "choice_id": ch_id,
                        "choice_name": ch_name,
                        "party": party,
                        "vote_type": "TOTAL",
                        "votes": total_v or 0,
                        "precincts_participating": p_part,
                        "precincts_reported": p_rep,
                        "vendor_total_votes": total_v,
                        "is_virtual_precinct": False,
                        "jurisdiction_level": _infer_jurisdiction_level(
                            region, state_abbr=state_abbr, precinct_name=""
                        ),
                        "is_summary": False,
                    }
                )
    return finalize_enr_frame(rows)


def parse_clarity_summary_csv(
    payload: bytes,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    source_trust: str = "official_or_primary",
) -> pd.DataFrame:
    """Normalize a Clarity ENR ``summary.zip`` or ``summary.csv`` payload."""
    csv_bytes = payload
    if payload[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            cname = next((n for n in zf.namelist() if n.lower().endswith(".csv")), None)
            if cname is None:
                return _empty_results_df()
            csv_bytes = zf.read(cname)
    try:
        df = pd.read_csv(io.BytesIO(csv_bytes), dtype=str, keep_default_na=False, index_col=False)
    except Exception:
        return _empty_results_df()
    norm_map = {
        re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_"): c for c in df.columns
    }
    contest_col = norm_map.get("contest_name") or norm_map.get("contest")
    choice_col = norm_map.get("choice_name") or norm_map.get("candidate") or norm_map.get("choice")
    votes_col = norm_map.get("total_votes") or norm_map.get("votes")
    if not (contest_col and choice_col and votes_col):
        return _empty_results_df()
    party_col = norm_map.get("party_name") or norm_map.get("party")
    p_part_col = (
        norm_map.get("num_area_total")
        or norm_map.get("precincts_participating")
        or norm_map.get("total_precincts")
    )
    p_rep_col = (
        norm_map.get("num_area_rptg")
        or norm_map.get("precincts_reported")
        or norm_map.get("precincts_reporting")
    )
    rows: list[dict[str, Any]] = []
    for _, rec in df.iterrows():
        votes = _opt_int(rec[votes_col])
        if votes is None:
            continue
        rows.append(
            {
                "vendor": "clarity_summary_csv",
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "source_trust": source_trust,
                "election_name": "",
                "election_date": "",
                "state_abbr": state_abbr,
                "jurisdiction_name": "",
                "precinct_name": "",
                "contest_id": "",
                "contest_name": str(rec[contest_col]).strip(),
                "contest_type": "",
                "vote_for": None,
                "choice_id": "",
                "choice_name": str(rec[choice_col]).strip(),
                "party": str(rec[party_col]).strip() if party_col else "",
                "vote_type": "TOTAL",
                "votes": votes,
                "precincts_participating": _opt_int(rec[p_part_col]) if p_part_col else None,
                "precincts_reported": _opt_int(rec[p_rep_col]) if p_rep_col else None,
                "vendor_total_votes": votes,
                "is_virtual_precinct": False,
                "jurisdiction_level": "statewide" if state_abbr.strip() else "unknown",
                "is_summary": True,
            }
        )
    return finalize_enr_frame(rows)


_AZ_VOTE_MODE_FIELDS: tuple[tuple[str, str], ...] = (
    ("PollingPlaceVotes", "Polling Place"),
    ("EarlyVotes", "Early"),
    ("ProvisionalVotes", "Provisional"),
    ("MaricopaVotes", "Maricopa"),
)


def parse_az_cdn_json(
    payload: bytes | list[dict[str, Any]],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    election_name: str = "",
    election_date: str = "",
    source_trust: str = "official_or_primary",
) -> pd.DataFrame:
    """Normalize an AZ SOS ``cdn1.arizona.vote`` flat or nested-``Choices`` JSON array.

    Handles both flat choice rows (``all_county_races_*.json.gz``) and contest objects
    with nested ``Choices`` lists (``featured_races_*.json.gz``, ``all_races_*.json.gz``),
    preserving ballot-mode splits (Polling Place / Early / Provisional / Maricopa) whenever
    they conserve ``ChoiceTotalVotes`` and falling back to ``TOTAL`` otherwise.
    """
    items = json.loads(payload) if isinstance(payload, (bytes, bytearray, str)) else payload
    if not isinstance(items, list):
        return _empty_results_df()

    rows: list[dict[str, Any]] = []
    is_featured = "featured_races" in source_r2_key.lower()
    for it in items:
        if not isinstance(it, dict) or "ContestName" not in it:
            continue
        has_county = bool(str(it.get("CountyName") or "").strip())
        jurisdiction = str(it.get("CountyName") or "STATEWIDE").strip()
        j_level = (
            _infer_jurisdiction_level(jurisdiction, state_abbr="AZ", precinct_name="")
            if has_county
            else "statewide"
        )
        is_summary = bool(is_featured or not has_county)
        # Prefer MatchId variants because AZ retention races share ContestId.
        c_id = str(
            it.get("StateContestMatchId")
            or it.get("CountyContestMatchId")
            or it.get("ContestMatchId")
            or it.get("ContestId")
            or ""
        )
        c_name = str(it.get("ContestName") or "")
        c_type = str(it.get("ContestTypeId") or it.get("ContestType") or "")
        vote_for = _opt_int(it.get("NumberToElect"))
        p_part = _opt_int(it.get("PrecinctsParticipating"))
        p_rep = _opt_int(it.get("PrecinctsReported"))

        nested_choices = it.get("Choices")
        if isinstance(nested_choices, list):
            for ch in nested_choices:
                if not isinstance(ch, dict):
                    continue
                raw_choice = str(ch.get("ChoiceName") or "")
                ch_clean, trailing_party = _split_trailing_party(raw_choice)
                party = str(ch.get("PartyShortName") or "").strip().upper() or trailing_party
                ch_id = str(ch.get("ChoiceMatchId") or ch.get("ChoiceId") or "")
                total_v = _opt_int(ch.get("ChoiceTotalVotes"))

                mode_rows: list[tuple[str, int]] = []
                for raw_key, mode_label in _AZ_VOTE_MODE_FIELDS:
                    if raw_key not in ch:
                        continue
                    mode_v = _opt_int(ch.get(raw_key)) or 0
                    if raw_key == "MaricopaVotes" and mode_v == 0:
                        continue
                    mode_rows.append((mode_label, mode_v))
                mode_sum = sum(v for _, v in mode_rows)

                if mode_rows and total_v is not None and mode_sum == total_v:
                    for mode_label, mode_v in mode_rows:
                        rows.append(
                            {
                                "vendor": "az_cdn",
                                "source_r2_key": source_r2_key,
                                "source_sha256": source_sha256,
                                "source_trust": source_trust,
                                "election_name": election_name,
                                "election_date": election_date,
                                "state_abbr": "AZ",
                                "jurisdiction_name": jurisdiction,
                                "precinct_name": "",
                                "contest_id": c_id,
                                "contest_name": c_name,
                                "contest_type": c_type,
                                "vote_for": vote_for,
                                "choice_id": ch_id,
                                "choice_name": ch_clean,
                                "party": party,
                                "vote_type": mode_label,
                                "votes": mode_v,
                                "precincts_participating": p_part,
                                "precincts_reported": p_rep,
                                "vendor_total_votes": total_v,
                                "is_virtual_precinct": False,
                                "jurisdiction_level": j_level,
                                "is_summary": is_summary,
                            }
                        )
                else:
                    rows.append(
                        {
                            "vendor": "az_cdn",
                            "source_r2_key": source_r2_key,
                            "source_sha256": source_sha256,
                            "source_trust": source_trust,
                            "election_name": election_name,
                            "election_date": election_date,
                            "state_abbr": "AZ",
                            "jurisdiction_name": jurisdiction,
                            "precinct_name": "",
                            "contest_id": c_id,
                            "contest_name": c_name,
                            "contest_type": c_type,
                            "vote_for": vote_for,
                            "choice_id": ch_id,
                            "choice_name": ch_clean,
                            "party": party,
                            "vote_type": "TOTAL",
                            "votes": total_v or 0,
                            "precincts_participating": p_part,
                            "precincts_reported": p_rep,
                            "vendor_total_votes": total_v,
                            "is_virtual_precinct": False,
                            "jurisdiction_level": j_level,
                            "is_summary": is_summary,
                        }
                    )
            continue

        raw_choice = str(it.get("ChoiceName") or "")
        ch_clean, trailing_party = _split_trailing_party(raw_choice)
        party = str(it.get("PartyShortName") or "").strip().upper() or trailing_party
        total_v = _opt_int(it.get("ChoiceTotalVotes"))
        rows.append(
            {
                "vendor": "az_cdn",
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "source_trust": source_trust,
                "election_name": election_name,
                "election_date": election_date,
                "state_abbr": "AZ",
                "jurisdiction_name": jurisdiction,
                "precinct_name": "",
                "contest_id": c_id,
                "contest_name": c_name,
                "contest_type": c_type,
                "vote_for": vote_for,
                "choice_id": str(it.get("ChoiceMatchId") or it.get("ChoiceId") or ""),
                "choice_name": ch_clean,
                "party": party,
                "vote_type": "TOTAL",
                "votes": total_v or 0,
                "precincts_participating": p_part,
                "precincts_reported": p_rep,
                "vendor_total_votes": total_v,
                "is_virtual_precinct": False,
                "jurisdiction_level": j_level,
                "is_summary": is_summary,
            }
        )
    return finalize_enr_frame(rows)


def reconcile_vote_type_totals(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Verify sum(votes) across ballot-mode rows matches vendor_total_votes per choice.

    Returns a list of mismatch dicts (empty list == exact conservation).
    """
    if df.empty:
        return []
    key_cols = [
        "vendor",
        "source_r2_key",
        "jurisdiction_name",
        "jurisdiction_level",
        "is_summary",
        "precinct_name",
        "contest_id",
        "contest_name",
        "choice_id",
        "choice_name",
        "party",
    ]
    key_cols = [c for c in key_cols if c in df.columns]
    sub = df.dropna(subset=["vendor_total_votes"])
    if sub.empty:
        return []
    grouped = (
        sub.groupby(key_cols, dropna=False)
        .agg(sum_votes=("votes", "sum"), vendor_total=("vendor_total_votes", "first"))
        .reset_index()
    )
    bad = grouped[grouped["sum_votes"] != grouped["vendor_total"]]
    return bad.to_dict(orient="records")


_VT_SUMMARY_JUR_TOKENS: frozenset[str] = frozenset(
    {"total", "totals", "statewide", "all towns", "all counties", "state total", "summary"}
)
MAX_DECOMPRESSED_ENR_JSON_BYTES: int = 256 * 1024 * 1024


def _decompress_gzip_bounded(
    raw: bytes,
    *,
    max_bytes: int,
    context: str = "",
) -> bytes:
    """Decompress gzip bytes with a hard streaming byte cap (fail-closed on zip bombs)."""
    if raw[:2] != b"\x1f\x8b":
        return bytes(raw)
    import gzip

    chunks: list[bytes] = []
    total = 0
    chunk_size = 1 << 20
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gzf:
        while True:
            remaining = max_bytes - total
            to_read = min(chunk_size, remaining + 1)
            buf = gzf.read(to_read)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError(
                    f"decompressed_gzip_size_exceeded: exceeded {max_bytes} bytes"
                    + (f" in {context!r}" if context else "")
                )
            chunks.append(buf)
    return b"".join(chunks)


def _vt_ci_get(d: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    low = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        val = low.get(k.lower())
        if val is not None:
            return val
    return None


def parse_vt_electionresults_json(
    payload: bytes | dict[str, Any] | list[Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    election_name: str = "",
    election_date: str = "",
    source_trust: str = "official_or_primary",
    max_decompressed_bytes: int = MAX_DECOMPRESSED_ENR_JSON_BYTES,
) -> pd.DataFrame:
    """Normalize Vermont SOS ``electionresults.vermont.gov`` JSON into canonical 24-col ENR.

    Handles both nested ``offices[]`` / ``contests[]`` (with direct ``candidates[]`` and/or
    nested ``towns[]`` / ``counties[]`` / ``results[]``) and flat lists of
    ``{office, town/county, candidate, party, votes}`` records, marking higher-level rollups
    ``is_summary=True`` when subordinate town/county rows exist for zero double-counting.
    """
    if isinstance(payload, (bytes, bytearray)):
        raw = _decompress_gzip_bounded(
            bytes(payload), max_bytes=max_decompressed_bytes, context=source_r2_key
        )
        obj = json.loads(raw.decode("utf-8-sig", errors="replace"))
    elif isinstance(payload, str):
        obj = json.loads(payload)
    else:
        obj = payload

    rows: list[dict[str, Any]] = []
    e_name = election_name.strip()
    e_date = election_date.strip()

    def _add_vt_row(
        *,
        contest_id: str,
        contest_name: str,
        contest_type: str,
        vote_for: int | None,
        choice_id: str,
        choice_name: str,
        party: str,
        votes: int,
        town_name: str = "",
        county_name: str = "",
        precinct_name: str = "",
        p_part: int | None = None,
        p_rep: int | None = None,
    ) -> None:
        t_clean = (town_name or "").strip()
        c_clean = (county_name or "").strip()
        p_clean = (precinct_name or "").strip()

        if p_clean:
            jname = t_clean or c_clean
            j_level = "precinct"
        elif t_clean and t_clean.lower() not in _VT_SUMMARY_JUR_TOKENS:
            jname = t_clean
            j_level = "local"
        elif c_clean and c_clean.lower() not in _VT_SUMMARY_JUR_TOKENS:
            jname = c_clean if "county" in c_clean.lower() else f"{c_clean} County"
            j_level = "county"
        else:
            jname = "STATEWIDE"
            j_level = "statewide"

        if party:
            ch_clean = choice_name.strip()
            eff_party = party.strip()
        else:
            ch_clean, eff_party = _split_trailing_party(choice_name)

        rows.append(
            {
                "vendor": "vt_electionresults",
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "source_trust": source_trust,
                "election_name": e_name,
                "election_date": e_date,
                "state_abbr": "VT",
                "jurisdiction_name": jname,
                "precinct_name": p_clean,
                "contest_id": contest_id,
                "contest_name": contest_name.strip(),
                "contest_type": contest_type.strip(),
                "vote_for": vote_for,
                "choice_id": choice_id.strip(),
                "choice_name": ch_clean,
                "party": eff_party,
                "vote_type": "TOTAL",
                "votes": votes,
                "precincts_participating": p_part,
                "precincts_reported": p_rep,
                "vendor_total_votes": votes,
                "is_virtual_precinct": False,
                "jurisdiction_level": j_level,
                "is_summary": False,
            }
        )

    def _consume_flat_records(records: Sequence[Any]) -> None:
        for idx, rec in enumerate(records):
            if not isinstance(rec, dict):
                continue
            cname = str(
                _vt_ci_get(
                    rec,
                    "office_name",
                    "officeName",
                    "office",
                    "contest_name",
                    "contestName",
                    "contest",
                    "race",
                )
                or ""
            ).strip()
            ch_name = str(
                _vt_ci_get(
                    rec,
                    "candidate_name",
                    "candidateName",
                    "candidate",
                    "choice_name",
                    "choiceName",
                    "choice",
                    "name",
                )
                or ""
            ).strip()
            votes = _opt_int(
                _vt_ci_get(
                    rec, "votes", "total_votes", "totalVotes", "vote_count", "voteCount", "total"
                )
            )
            if not cname or not ch_name or votes is None:
                continue
            cid = str(
                _vt_ci_get(rec, "office_id", "officeId", "contest_id", "contestId", "race_id") or ""
            ).strip()
            ch_id = str(
                _vt_ci_get(rec, "candidate_id", "candidateId", "choice_id", "choiceId") or ""
            ).strip()
            party = str(_vt_ci_get(rec, "party", "party_name", "partyName", "party_abbr") or "")
            town = str(
                _vt_ci_get(rec, "town_name", "townName", "town", "municipality", "city_town") or ""
            )
            county = str(_vt_ci_get(rec, "county_name", "countyName", "county") or "")
            prec = str(_vt_ci_get(rec, "precinct_name", "precinctName", "precinct") or "")
            district = str(
                _vt_ci_get(rec, "district_name", "districtName", "district") or ""
            ).strip()
            eff_cname = (
                f"{cname} - {district}"
                if (district and district.lower() not in cname.lower())
                else cname
            )
            _add_vt_row(
                contest_id=cid,
                contest_name=eff_cname,
                contest_type=str(_vt_ci_get(rec, "office_type", "contest_type", "type") or ""),
                vote_for=_opt_int(_vt_ci_get(rec, "vote_for", "voteFor", "seats")),
                choice_id=ch_id,
                choice_name=ch_name,
                party=party,
                votes=votes,
                town_name=town,
                county_name=county,
                precinct_name=prec,
            )

    if isinstance(obj, list):
        _consume_flat_records(obj)
    elif isinstance(obj, dict):
        el_meta = _vt_ci_get(obj, "election", "electionInfo", "election_info")
        if isinstance(el_meta, dict):
            e_name = (
                e_name
                or str(
                    _vt_ci_get(el_meta, "electionName", "election_name", "name", "title") or ""
                ).strip()
            )
            e_date = (
                e_date
                or str(_vt_ci_get(el_meta, "electionDate", "election_date", "date") or "").strip()
            )
        e_name = (
            e_name or str(_vt_ci_get(obj, "electionName", "election_name", "title") or "").strip()
        )
        e_date = (
            e_date or str(_vt_ci_get(obj, "electionDate", "election_date", "date") or "").strip()
        )

        offices_raw = _vt_ci_get(
            obj, "offices", "officeData", "contests", "races", "election_results"
        )
        if isinstance(offices_raw, dict):
            offices_iter: list[Any] = list(offices_raw.values())
        elif isinstance(offices_raw, list):
            offices_iter = offices_raw
        else:
            offices_iter = []

        if offices_iter and isinstance(offices_iter[0], dict):
            # Detect if list is already flat rows vs nested office/contest dicts.
            first_item = offices_iter[0]
            has_nested_children = any(
                _vt_ci_get(first_item, k) is not None
                for k in (
                    "candidates",
                    "choices",
                    "towns",
                    "counties",
                    "townResults",
                    "countyResults",
                    "municipalities",
                    "results",
                )
            )
            if (
                not has_nested_children
                and _vt_ci_get(first_item, "votes", "total_votes", "totalVotes", "vote_count")
                is not None
            ):
                _consume_flat_records(offices_iter)
            else:
                for office in offices_iter:
                    if not isinstance(office, dict):
                        continue
                    raw_cid = _vt_ci_get(
                        office, "office_id", "officeId", "contest_id", "contestId", "id"
                    )
                    c_id = (
                        str(raw_cid).strip() if raw_cid is not None and str(raw_cid).strip() else ""
                    )
                    base_name = str(
                        _vt_ci_get(
                            office,
                            "office_name",
                            "officeName",
                            "contest_name",
                            "contestName",
                            "name",
                            "title",
                        )
                        or ""
                    ).strip()
                    district = str(
                        _vt_ci_get(office, "district_name", "districtName", "district") or ""
                    ).strip()
                    c_name = (
                        f"{base_name} - {district}"
                        if (base_name and district and district.lower() not in base_name.lower())
                        else base_name
                    )
                    if not c_name:
                        continue
                    c_type = str(_vt_ci_get(office, "office_type", "contest_type", "type") or "")
                    vf = _opt_int(_vt_ci_get(office, "vote_for", "voteFor", "seats"))
                    p_part = _opt_int(
                        _vt_ci_get(
                            office, "precincts_participating", "total_towns", "total_precincts"
                        )
                    )
                    p_rep = _opt_int(
                        _vt_ci_get(office, "precincts_reported", "towns_reporting", "reporting")
                    )
                    o_town = str(_vt_ci_get(office, "town_name", "townName", "town") or "")
                    o_county = str(_vt_ci_get(office, "county_name", "countyName", "county") or "")

                    # 1. Direct office-level candidates (statewide or single-unit totals)
                    direct_cands = _vt_ci_get(office, "candidates", "choices", "options")
                    if isinstance(direct_cands, dict):
                        direct_cands = list(direct_cands.values())
                    if isinstance(direct_cands, list):
                        for cand in direct_cands:
                            if not isinstance(cand, dict):
                                continue
                            ch_name = str(
                                _vt_ci_get(
                                    cand, "candidate_name", "candidateName", "choice_name", "name"
                                )
                                or ""
                            ).strip()
                            ch_id = str(
                                _vt_ci_get(cand, "candidate_id", "candidateId", "choice_id", "id")
                                or ""
                            ).strip()
                            party = str(
                                _vt_ci_get(cand, "party", "party_name", "partyName", "party_abbr")
                                or ""
                            )
                            votes = _opt_int(
                                _vt_ci_get(
                                    cand,
                                    "total_votes",
                                    "totalVotes",
                                    "votes",
                                    "vote_count",
                                    "voteCount",
                                    "total",
                                )
                            )
                            if ch_name and votes is not None:
                                _add_vt_row(
                                    contest_id=c_id,
                                    contest_name=c_name,
                                    contest_type=c_type,
                                    vote_for=vf,
                                    choice_id=ch_id,
                                    choice_name=ch_name,
                                    party=party,
                                    votes=votes,
                                    town_name=str(
                                        _vt_ci_get(cand, "town_name", "townName", "town") or o_town
                                    ),
                                    county_name=str(
                                        _vt_ci_get(cand, "county_name", "countyName", "county")
                                        or o_county
                                    ),
                                    p_part=p_part,
                                    p_rep=p_rep,
                                )

                    # 2. Nested town / county / municipality / results breakdowns.
                    # Read generic "results" ONLY if no more-specific town/county bucket yielded
                    # rows for this office (prevents 2x double-counting), and check explicit
                    # county_name/county before generic "name" so county rows stay county grain.
                    specific_sub_rows_added = 0
                    for sub_key, bucket_kind in (
                        ("towns", "town"),
                        ("townResults", "town"),
                        ("town_results", "town"),
                        ("municipalities", "town"),
                        ("counties", "county"),
                        ("countyResults", "county"),
                        ("county_results", "county"),
                        ("results", "generic"),
                    ):
                        if bucket_kind == "generic" and specific_sub_rows_added > 0:
                            continue
                        sub_raw = _vt_ci_get(office, sub_key)
                        if isinstance(sub_raw, dict):
                            sub_list = list(sub_raw.values())
                        elif isinstance(sub_raw, list):
                            sub_list = sub_raw
                        else:
                            continue
                        rows_before = len(rows)
                        for sub in sub_list:
                            if not isinstance(sub, dict):
                                continue
                            explicit_town = str(
                                _vt_ci_get(
                                    sub,
                                    "town_name",
                                    "townName",
                                    "town",
                                    "municipality",
                                    "city_town",
                                )
                                or ""
                            ).strip()
                            explicit_county = str(
                                _vt_ci_get(sub, "county_name", "countyName", "county") or ""
                            ).strip()
                            generic_name = str(
                                _vt_ci_get(sub, "name", "jurisdiction_name") or ""
                            ).strip()
                            sub_cands = _vt_ci_get(
                                sub, "candidates", "choices", "options", "results"
                            )
                            if isinstance(sub_cands, dict):
                                sub_cands = list(sub_cands.values())
                            has_sub_cands = isinstance(sub_cands, list) and bool(sub_cands)

                            if bucket_kind == "town":
                                s_town = (
                                    explicit_town
                                    or (generic_name if has_sub_cands else "")
                                    or o_town
                                )
                                s_county = explicit_county or o_county
                            elif bucket_kind == "county":
                                s_town = explicit_town or o_town
                                s_county = (
                                    explicit_county
                                    or (generic_name if has_sub_cands else "")
                                    or o_county
                                )
                            else:
                                if explicit_town:
                                    s_town = explicit_town
                                    s_county = explicit_county or o_county
                                elif explicit_county:
                                    s_town = o_town
                                    s_county = explicit_county
                                elif has_sub_cands and generic_name:
                                    if "county" in generic_name.lower():
                                        s_town = o_town
                                        s_county = generic_name
                                    else:
                                        s_town = generic_name
                                        s_county = o_county
                                else:
                                    s_town = o_town
                                    s_county = o_county

                            if has_sub_cands:
                                for cand in sub_cands:
                                    if not isinstance(cand, dict):
                                        continue
                                    ch_name = str(
                                        _vt_ci_get(
                                            cand,
                                            "candidate_name",
                                            "candidateName",
                                            "choice_name",
                                            "name",
                                        )
                                        or ""
                                    ).strip()
                                    votes = _opt_int(
                                        _vt_ci_get(
                                            cand,
                                            "total_votes",
                                            "totalVotes",
                                            "votes",
                                            "vote_count",
                                            "voteCount",
                                            "total",
                                        )
                                    )
                                    if not ch_name or votes is None:
                                        continue
                                    _add_vt_row(
                                        contest_id=c_id,
                                        contest_name=c_name,
                                        contest_type=c_type,
                                        vote_for=vf,
                                        choice_id=str(
                                            _vt_ci_get(
                                                cand,
                                                "candidate_id",
                                                "candidateId",
                                                "choice_id",
                                                "id",
                                            )
                                            or ""
                                        ),
                                        choice_name=ch_name,
                                        party=str(
                                            _vt_ci_get(
                                                cand,
                                                "party",
                                                "party_name",
                                                "partyName",
                                                "party_abbr",
                                            )
                                            or ""
                                        ),
                                        votes=votes,
                                        town_name=s_town,
                                        county_name=s_county,
                                    )
                            else:
                                # Flat result entry directly inside office["results"]
                                ch_name = str(
                                    _vt_ci_get(
                                        sub,
                                        "candidate_name",
                                        "candidateName",
                                        "candidate",
                                        "choice",
                                    )
                                    or ""
                                ).strip()
                                votes = _opt_int(
                                    _vt_ci_get(
                                        sub, "votes", "total_votes", "totalVotes", "vote_count"
                                    )
                                )
                                if ch_name and votes is not None:
                                    _add_vt_row(
                                        contest_id=c_id,
                                        contest_name=c_name,
                                        contest_type=c_type,
                                        vote_for=vf,
                                        choice_id=str(
                                            _vt_ci_get(
                                                sub, "candidate_id", "candidateId", "choice_id"
                                            )
                                            or ""
                                        ),
                                        choice_name=ch_name,
                                        party=str(
                                            _vt_ci_get(sub, "party", "party_name", "partyName")
                                            or ""
                                        ),
                                        votes=votes,
                                        town_name=s_town,
                                        county_name=s_county,
                                    )
                        if bucket_kind != "generic":
                            specific_sub_rows_added += len(rows) - rows_before
        else:
            flat_cand = _vt_ci_get(obj, "results", "data", "rows", "items")
            if isinstance(flat_cand, list) and flat_cand:
                _consume_flat_records(flat_cand)

    if not rows:
        return _empty_results_df()

    # Mark higher-level rollups is_summary=True when subordinate rows exist in the same contest.
    levels_by_cid_name: dict[tuple[str, str], set[str]] = {}
    levels_by_name: dict[str, set[str]] = {}
    has_empty_cid_for_name: set[str] = set()
    for r in rows:
        cid = str(r["contest_id"] or "").strip()
        cname_norm = re.sub(r"\s+", " ", str(r["contest_name"] or "").strip()).lower()
        lvl = str(r["jurisdiction_level"])
        levels_by_cid_name.setdefault((cid, cname_norm), set()).add(lvl)
        levels_by_name.setdefault(cname_norm, set()).add(lvl)
        if not cid:
            has_empty_cid_for_name.add(cname_norm)
    for r in rows:
        cid = str(r["contest_id"] or "").strip()
        cname_norm = re.sub(r"\s+", " ", str(r["contest_name"] or "").strip()).lower()
        if not cid or cname_norm in has_empty_cid_for_name:
            lvls = levels_by_name[cname_norm]
        else:
            lvls = levels_by_cid_name[(cid, cname_norm)]
        lvl = str(r["jurisdiction_level"])
        if lvl == "statewide" and (lvls & {"county", "local", "precinct"}):
            r["is_summary"] = True
        elif lvl == "county" and (lvls & {"local", "precinct"}):
            r["is_summary"] = True
        elif lvl == "local" and ("precinct" in lvls):
            r["is_summary"] = True

    raw_df = pd.DataFrame(rows)
    if (raw_df["votes"] < 0).any():
        raise ValueError("Negative vote count encountered while parsing VT ElectionResults JSON.")
    if int(raw_df["votes"].sum()) <= 0:
        return _empty_results_df()
    return finalize_enr_frame(raw_df)
