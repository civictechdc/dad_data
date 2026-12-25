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
    dup_key = [
        "source_r2_key",
        "jurisdiction_name",
        "jurisdiction_level",
        "is_summary",
        "contest_id",
        "choice_id",
        "choice_name",
    ]
    is_blank_zero = (df["choice_name"] == "") & (df["votes"] == 0)
    if is_blank_zero.any():
        df = pd.concat(
            [
                df.loc[~is_blank_zero],
                df.loc[is_blank_zero].drop_duplicates(subset=dup_key, keep="first"),
            ],
            ignore_index=True,
        )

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
    if not is_local_section and stripped_state in STATE_NAME_TO_ABBR:
        return "statewide"
    if st == "AK" and _AK_DISTRICT_RE.match(jlow):
        return "local"
    # CT 9 Planning Regions are county-equivalents (check before New England town fallback).
    if _CT_PLANNING_REGION_RE.search(jlow):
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
