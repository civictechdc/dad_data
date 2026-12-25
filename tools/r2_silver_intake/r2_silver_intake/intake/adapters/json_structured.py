"""Reusable Wave 4C adapters for structured JSON, Tally/Clarity ENR JSON, and Esri GIS JSON.

Harvests non-EnhancedVoting / non-AZ-CDN JSON/JSONL/Esri-JSON archives into exact canonical
Silver Parquet schemas while skipping control-plane metadata cleanly:
- Tally ENR (MO/AR ``FullDataFile``), Clarity ``summary.json``, VT/CA/generic ENR JSON ->
  ``ELECTION_RESULTS_COLUMNS`` (verified via ``reconcile_vote_type_totals``).
- Esri ArcGIS JSON (FeatureSet or bare feature list, incl. Web Mercator ``wkid=3857``/``102100``
  inverse projection to WGS84 lon/lat), GeoJSON/``.geojson.gz``, and Socrata ``the_geom`` ->
  ``GEOJSON_FEATURES_COLUMNS``.
- Tabular JSON/JSONL (JSONL/``.jsonl.gz``, Census array-of-arrays, BEA ``BEAAPI.Results.Data``,
  HUD ``data.results``, Socrata/OpenStates/VerifiedVoting/IRS-990/Wait-Time/CKAN) ->
  Arrow-clean tabular DataFrame with provenance columns and recursive ``drop_cols`` scrubbing.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
import gzip
import json
import math
import re
from typing import Any

import pandas as pd

from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_COLUMNS,
    _empty_results_df,
    _opt_int,
    _split_trailing_party,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
)
from r2_silver_intake.intake.pii_policy import normalize_policy_col_name
from r2_silver_intake.intake.registry import normalize_col_name

GEOJSON_CANONICAL_COLUMNS = GEOJSON_FEATURES_COLUMNS
GEOJSON_CANONICAL_ARROW_SCHEMA = GEOJSON_FEATURES_ARROW_SCHEMA

_EARTH_RADIUS_M: float = 6_378_137.0
_HALF_WORLD_M: float = math.pi * _EARTH_RADIUS_M
_WEB_MERCATOR_WKIDS: frozenset[int] = frozenset({3857, 102100, 102113, 900913})
_WEB_MERCATOR_CRS_TOKENS: tuple[str, ...] = ("3857", "102100", "102113", "900913")

_CONTROL_SUFFIXES: tuple[str, ...] = (
    ".odcs.json",
    ".sha256.json",
    "_receipt.json",
    ".receipt.json",
    "manifest.json",
    "_fetch_state.json",
    "fetch_state.json",
    "_dataset_list.json",
    "dataset_list.json",
    "last-updated.json",
    "last_updated.json",
    "parts.json",
)
_CONTROL_EXACT_NAMES: frozenset[str] = frozenset(
    {
        "manifest.json",
        "receipt.json",
        "parts.json",
        "last-updated.json",
        "last_updated.json",
        "_fetch_state.json",
        "_dataset_list.json",
    }
)

_TABULAR_WRAPPER_KEYS: tuple[str, ...] = (
    "results",
    "data",
    "items",
    "records",
    "rows",
    "features",
    "filings",
    "bills",
    "locations",
    "elections",
    "candidates",
    "entries",
    "objects",
    "values",
    "output",
    "d",
    "feeds",
    "grants",
    "awards",
    "organizations",
    "sites",
    "dropboxes",
    "polling_places",
    "precincts",
    "counties",
    "states",
    "jurisdictions",
    "planning_region_index",
    "docs",
)

_ESRI_FEATURE_ID_KEYS: tuple[str, ...] = (
    "OBJECTID",
    "objectid",
    "ObjectId",
    "FID",
    "fid",
    "GlobalID",
    "globalid",
    "GEOID",
    "GEOID20",
    "geoid",
    "geoid20",
    "id",
    "ID",
)

_SOCRATA_GEOM_KEYS: tuple[str, ...] = (
    "the_geom",
    "geometry",
    "geom",
    "shape",
    "geocoded_column",
)

_VOTE_METHOD_FIELD_MAP: tuple[tuple[str, str], ...] = (
    ("ElectionDayVotes", "Election Day"),
    ("election_day_votes", "Election Day"),
    ("EarlyVotes", "Early Voting"),
    ("EarlyVotingVotes", "Early Voting"),
    ("early_votes", "Early Voting"),
    ("AbsenteeVotes", "Absentee"),
    ("absentee_votes", "Absentee"),
    ("MailVotes", "Mail"),
    ("mail_votes", "Mail"),
    ("ProvisionalVotes", "Provisional"),
    ("provisional_votes", "Provisional"),
    ("MachineVotes", "Machine"),
    ("machinevotessum", "Machine"),
    ("earlyvotessum", "Early Voting"),
    ("absenteevotessum", "Absentee"),
)

_REPORTING_PRECINCT_RE = re.compile(r"([\d,]+)\s+of\s+([\d,]+)", re.IGNORECASE)


def is_control_metadata_json(r2_key: str) -> bool:
    """Return True when ``r2_key`` is a control-plane, schema, manifest, or receipt JSON file."""
    low = (r2_key or "").strip().lower()
    if not low:
        return False
    if "/api_schemas/" in f"/{low}" or low.startswith("api_schemas/"):
        return True
    name = low.rsplit("/", 1)[-1]
    if name.endswith(".gz"):
        name = name[:-3]
    if name in _CONTROL_EXACT_NAMES:
        return True
    return any(name.endswith(suf) for suf in _CONTROL_SUFFIXES)


def _decompress_and_decode(raw: bytes) -> str:
    data = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
    return data.decode("utf-8-sig", errors="replace")


def _load_json_payload(raw: bytes | str | dict[str, Any] | list[Any]) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    text = _decompress_and_decode(raw) if isinstance(raw, (bytes, bytearray)) else str(raw)
    return json.loads(text)


def _extract_dict_ci(d: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    low_map = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        val = low_map.get(k.lower())
        if val is not None:
            return val
    return None


def _finalize_enr_df(rows: list[dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        return _empty_results_df()
    df = pd.DataFrame(rows, columns=list(ELECTION_RESULTS_COLUMNS))
    if df.empty:
        return _empty_results_df()
    # Reject empty/negative vote totals and ensure clean integer votes.
    if (df["votes"] < 0).any():
        raise ValueError("Negative vote count encountered while parsing ENR JSON.")
    if int(df["votes"].sum()) <= 0:
        return _empty_results_df()
    mismatches = reconcile_vote_type_totals(df)
    if mismatches:
        raise ValueError(
            f"ENR vote-type conservation failed ({len(mismatches)} mismatches): {mismatches[:2]}"
        )
    return df


def _extract_choice_vote_types(choice: dict[str, Any]) -> list[tuple[str, int]]:
    """Extract ballot-mode ``(vote_type, votes)`` pairs from a Tally/ENR choice dict."""
    for key in (
        "VoteTypes",
        "VoteTypeData",
        "VoteMethods",
        "GroupResults",
        "BallotModes",
        "VoteBreakdown",
        "voteTypes",
        "groupResults",
    ):
        vt_raw = _extract_dict_ci(choice, key)
        if isinstance(vt_raw, list) and vt_raw:
            out: list[tuple[str, int]] = []
            for item in vt_raw:
                if not isinstance(item, dict):
                    continue
                vname = str(
                    _extract_dict_ci(item, "Name", "VoteType", "GroupName", "Type", "Label")
                    or "UNKNOWN"
                ).strip()
                vcnt = _opt_int(
                    _extract_dict_ci(item, "Votes", "VoteCount", "Count", "TotalVotes", "Total")
                )
                if vcnt is not None:
                    out.append((vname or "UNKNOWN", vcnt))
            if out:
                return out
        elif isinstance(vt_raw, dict) and vt_raw:
            out_dict: list[tuple[str, int]] = []
            for k, v in vt_raw.items():
                vcnt = _opt_int(v)
                if vcnt is not None:
                    out_dict.append((str(k).strip() or "UNKNOWN", vcnt))
            if out_dict:
                return out_dict

    method_hits: list[tuple[str, int]] = []
    for field_name, label in _VOTE_METHOD_FIELD_MAP:
        val = _extract_dict_ci(choice, field_name)
        vcnt = _opt_int(val)
        if vcnt is not None:
            method_hits.append((label, vcnt))
    return method_hits


def _append_choice_rows(
    rows: list[dict[str, Any]],
    *,
    vendor: str,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    election_name: str,
    election_date: str,
    state_abbr: str,
    jurisdiction_name: str,
    precinct_name: str,
    contest_id: str,
    contest_name: str,
    contest_type: str,
    vote_for: int | None,
    precincts_participating: int | None,
    precincts_reported: int | None,
    choice_id: str,
    raw_choice_name: str,
    raw_party: str,
    total_votes: int | None,
    vote_types: Sequence[tuple[str, int]] = (),
) -> None:
    if raw_party:
        ch_clean = raw_choice_name.strip()
        party = raw_party.strip()
    else:
        ch_clean, party = _split_trailing_party(raw_choice_name)

    vt_list = list(vote_types)
    vt_sum = sum(v for _, v in vt_list)
    if vt_list and (
        (total_votes is None and vt_sum > 0)
        or (total_votes is not None and vt_sum == total_votes and (vt_sum > 0 or total_votes == 0))
    ):
        eff_total = total_votes if total_votes is not None else vt_sum
        for vt_name, vt_cnt in vt_list:
            rows.append(
                {
                    "vendor": vendor,
                    "source_r2_key": source_r2_key,
                    "source_sha256": source_sha256,
                    "source_trust": source_trust,
                    "election_name": election_name,
                    "election_date": election_date,
                    "state_abbr": state_abbr,
                    "jurisdiction_name": jurisdiction_name,
                    "precinct_name": precinct_name,
                    "contest_id": contest_id,
                    "contest_name": contest_name,
                    "contest_type": contest_type,
                    "vote_for": vote_for,
                    "choice_id": choice_id,
                    "choice_name": ch_clean,
                    "party": party,
                    "vote_type": vt_name,
                    "votes": vt_cnt,
                    "precincts_participating": precincts_participating,
                    "precincts_reported": precincts_reported,
                    "vendor_total_votes": eff_total,
                    "is_virtual_precinct": False,
                }
            )
    elif total_votes is not None:
        rows.append(
            {
                "vendor": vendor,
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "source_trust": source_trust,
                "election_name": election_name,
                "election_date": election_date,
                "state_abbr": state_abbr,
                "jurisdiction_name": jurisdiction_name,
                "precinct_name": precinct_name,
                "contest_id": contest_id,
                "contest_name": contest_name,
                "contest_type": contest_type,
                "vote_for": vote_for,
                "choice_id": choice_id,
                "choice_name": ch_clean,
                "party": party,
                "vote_type": "TOTAL",
                "votes": total_votes,
                "precincts_participating": precincts_participating,
                "precincts_reported": precincts_reported,
                "vendor_total_votes": total_votes,
                "is_virtual_precinct": False,
            }
        )


def _parse_clarity_summary_list(
    contests: list[Any],
    *,
    source_r2_key: str,
    source_sha256: str,
    state_abbr: str,
    source_trust: str,
    election_name: str = "",
    election_date: str = "",
    jurisdiction_name: str = "",
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for c_idx, item in enumerate(contests):
        if not isinstance(item, dict):
            continue
        c_name = str(_extract_dict_ci(item, "C", "ContestName", "Contest") or "").strip()
        ch_list = _extract_dict_ci(item, "CH", "Candidates", "Choices")
        v_list = _extract_dict_ci(item, "V", "Votes")
        if not (c_name and isinstance(ch_list, list) and isinstance(v_list, list)):
            continue
        p_list = _extract_dict_ci(item, "P", "Parties")
        id_list = _extract_dict_ci(item, "CHID", "ChoiceIds", "CHAggId")
        c_id = str(_extract_dict_ci(item, "K", "CATKEY", "ContestId") or c_idx).strip()
        c_type = str(_extract_dict_ci(item, "CAT", "ContestType") or "").strip()
        vf = _opt_int(_extract_dict_ci(item, "VF", "VoteFor"))
        tp = _opt_int(_extract_dict_ci(item, "TP", "PrecinctsParticipating"))
        pr = _opt_int(_extract_dict_ci(item, "PR", "PrecinctsReported"))

        for i, ch_raw in enumerate(ch_list):
            if i >= len(v_list):
                break
            votes = _opt_int(v_list[i])
            if votes is None:
                continue
            ch_id = (
                str(id_list[i])
                if isinstance(id_list, list) and i < len(id_list) and id_list[i] is not None
                else str(i)
            )
            party = (
                str(p_list[i] or "")
                if isinstance(p_list, list) and i < len(p_list) and p_list[i] is not None
                else ""
            )
            _append_choice_rows(
                rows,
                vendor="clarity_summary_json",
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                election_name=election_name,
                election_date=election_date,
                state_abbr=state_abbr,
                jurisdiction_name=jurisdiction_name,
                precinct_name="",
                contest_id=c_id,
                contest_name=c_name,
                contest_type=c_type,
                vote_for=vf,
                precincts_participating=tp,
                precincts_reported=pr,
                choice_id=ch_id,
                raw_choice_name=str(ch_raw or ""),
                raw_party=party,
                total_votes=votes,
            )
    return _finalize_enr_df(rows)


def parse_tally_enr_json(
    raw: bytes | dict[str, Any] | list[Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    source_trust: str = "official_or_primary",
) -> pd.DataFrame:
    """Parse MO/AR Tally ENR, Clarity ``summary.json``, VT/CA/generic ENR JSON into Silver ENR."""
    obj = _load_json_payload(raw)

    # 1. Clarity summary.json: top-level list of {"C", "CH", "V"} or {"sum": [...]}
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        if "C" in obj[0] and "CH" in obj[0] and "V" in obj[0]:
            return _parse_clarity_summary_list(
                obj,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                state_abbr=state_abbr,
                source_trust=source_trust,
            )
    if isinstance(obj, dict):
        clarity_sum = obj.get("sum")
        if (
            isinstance(clarity_sum, list)
            and clarity_sum
            and isinstance(clarity_sum[0], dict)
            and "C" in clarity_sum[0]
            and "CH" in clarity_sum[0]
            and "V" in clarity_sum[0]
        ):
            settings = obj.get("settings") if isinstance(obj.get("settings"), dict) else {}
            seq = (
                settings.get("sequoiaelectiondetails")
                if isinstance(settings.get("sequoiaelectiondetails"), dict)
                else {}
            )
            e_name = str(seq.get("electionname") or settings.get("electionname") or "")
            e_date = str(seq.get("electiondate") or settings.get("electiondate") or "")
            j_name = str(seq.get("clientname") or settings.get("clientname") or "")
            return _parse_clarity_summary_list(
                clarity_sum,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                state_abbr=state_abbr,
                source_trust=source_trust,
                election_name=e_name,
                election_date=e_date,
                jurisdiction_name=j_name,
            )

    # 2. CA SOS single-race JSON ({"raceTitle": ..., "Reporting": ..., "candidates": [...]})
    if isinstance(obj, dict) and "raceTitle" in obj and isinstance(obj.get("candidates"), list):
        rep_txt = str(obj.get("Reporting") or "")
        m = _REPORTING_PRECINCT_RE.search(rep_txt)
        p_rep = _opt_int(m.group(1)) if m else None
        p_part = _opt_int(m.group(2)) if m else None
        rows: list[dict[str, Any]] = []
        for idx, cand in enumerate(obj["candidates"]):
            if not isinstance(cand, dict):
                continue
            votes = _opt_int(_extract_dict_ci(cand, "Votes", "VoteCount", "TotalVotes"))
            if votes is None:
                continue
            _append_choice_rows(
                rows,
                vendor="state_enr_json",
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                election_name=str(obj.get("electionName") or ""),
                election_date=str(obj.get("electionDate") or ""),
                state_abbr=state_abbr,
                jurisdiction_name="STATEWIDE",
                precinct_name="",
                contest_id=str(obj.get("raceId") or "0"),
                contest_name=str(obj.get("raceTitle") or "").strip(),
                contest_type="Candidate",
                vote_for=1,
                precincts_participating=p_part,
                precincts_reported=p_rep,
                choice_id=str(cand.get("id") or idx),
                raw_choice_name=str(_extract_dict_ci(cand, "Name", "CandidateName") or ""),
                raw_party=str(_extract_dict_ci(cand, "Party", "PartyName") or ""),
                total_votes=votes,
            )
        return _finalize_enr_df(rows)

    # 3. MO/AR Tally FullDataFile + VT ElectionResults + Clarity Contests JSON
    root = obj
    if isinstance(root, dict):
        for wrap in ("FullDataFile", "ElectionResults", "ElectionResult", "Result"):
            if isinstance(root.get(wrap), dict):
                root = root[wrap]
                break

    if not isinstance(root, dict):
        return _empty_results_df()

    el_meta = _extract_dict_ci(root, "ElectionData", "Election", "ElectionInfo")
    if isinstance(el_meta, list) and el_meta and isinstance(el_meta[0], dict):
        el_meta = el_meta[0]
    if not isinstance(el_meta, dict):
        el_meta = root
    turnout_meta = _extract_dict_ci(root, "TurnoutData", "Turnout")
    if isinstance(turnout_meta, list) and turnout_meta and isinstance(turnout_meta[0], dict):
        turnout_meta = turnout_meta[0]
    if not isinstance(turnout_meta, dict):
        turnout_meta = {}

    e_name = str(
        _extract_dict_ci(el_meta, "ElectionName", "Name", "Title", "Description") or ""
    ).strip()
    e_date = str(_extract_dict_ci(el_meta, "ElectionDate", "Date", "ElectionDay") or "").strip()
    default_juris = str(
        _extract_dict_ci(el_meta, "JurisdictionName", "CountyName", "County", "StateName", "Region")
        or _extract_dict_ci(turnout_meta, "JurisdictionName", "CountyName", "StateName")
        or ""
    ).strip()
    default_p_part = _opt_int(
        _extract_dict_ci(turnout_meta, "PrecinctsParticipating", "TotalPrecincts", "PrecinctsTotal")
        or _extract_dict_ci(el_meta, "PrecinctsParticipating", "TotalPrecincts")
    )
    default_p_rep = _opt_int(
        _extract_dict_ci(turnout_meta, "PrecinctsReported", "PrecinctsReporting")
        or _extract_dict_ci(el_meta, "PrecinctsReported", "PrecinctsReporting")
    )

    is_tally = any(k in root for k in ("ElectionData", "TurnoutData", "ContestData"))
    vendor = "tally_enr_json" if is_tally else "enr_json"

    contests_raw = _extract_dict_ci(root, "ContestData", "Contests", "Races", "BallotContests")
    if isinstance(contests_raw, dict):
        contests_iter: list[Any] = list(contests_raw.values())
    elif isinstance(contests_raw, list):
        contests_iter = contests_raw
    else:
        return _empty_results_df()

    # Check if contests are Clarity short-key dicts (C/CH/V) wrapped inside {"Contests": [...]}.
    if (
        contests_iter
        and isinstance(contests_iter[0], dict)
        and "C" in contests_iter[0]
        and "CH" in contests_iter[0]
        and "V" in contests_iter[0]
    ):
        return _parse_clarity_summary_list(
            contests_iter,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            state_abbr=state_abbr,
            source_trust=source_trust,
            election_name=e_name,
            election_date=e_date,
            jurisdiction_name=default_juris,
        )

    rows = []
    for c_idx, contest in enumerate(contests_iter):
        if not isinstance(contest, dict):
            continue
        c_id = str(
            _extract_dict_ci(contest, "ContestId", "Id", "ContestKey", "Key", "RaceId") or c_idx
        ).strip()
        c_name = str(
            _extract_dict_ci(
                contest, "ContestName", "Title", "Name", "ContestTitle", "RaceName", "Text"
            )
            or ""
        ).strip()
        if not c_name:
            continue
        c_type = str(
            _extract_dict_ci(contest, "ContestType", "Type", "Category", "OfficeType") or ""
        ).strip()
        vf = _opt_int(
            _extract_dict_ci(contest, "VoteFor", "NumberToElect", "Seats", "MaxSelections")
        )
        c_juris = (
            str(
                _extract_dict_ci(
                    contest, "JurisdictionName", "CountyName", "County", "Town", "Region"
                )
                or default_juris
            ).strip()
            or "STATEWIDE"
        )
        c_precinct = str(_extract_dict_ci(contest, "PrecinctName", "Precinct") or "").strip()
        p_part = (
            _opt_int(
                _extract_dict_ci(
                    contest, "PrecinctsParticipating", "TotalPrecincts", "PrecinctsTotal", "TP"
                )
            )
            or default_p_part
        )
        p_rep = (
            _opt_int(_extract_dict_ci(contest, "PrecinctsReported", "PrecinctsReporting", "PR"))
            or default_p_rep
        )

        # Support direct Choices/Candidates OR nested County/Jurisdiction sub-buckets.
        sub_juris_buckets: list[tuple[str, str, list[Any]]] = []
        choices_raw = _extract_dict_ci(
            contest, "Choices", "ChoiceData", "Candidates", "Options", "BallotOptions", "Results"
        )
        if isinstance(choices_raw, dict):
            sub_juris_buckets.append((c_juris, c_precinct, list(choices_raw.values())))
        elif isinstance(choices_raw, list) and choices_raw:
            sub_juris_buckets.append((c_juris, c_precinct, choices_raw))
        else:
            nested_raw = _extract_dict_ci(
                contest, "Counties", "Jurisdictions", "Precincts", "Towns"
            )
            nested_list = (
                list(nested_raw.values())
                if isinstance(nested_raw, dict)
                else (nested_raw if isinstance(nested_raw, list) else [])
            )
            for sub in nested_list:
                if not isinstance(sub, dict):
                    continue
                sj = (
                    str(
                        _extract_dict_ci(sub, "CountyName", "JurisdictionName", "Town", "Name")
                        or c_juris
                    ).strip()
                    or c_juris
                )
                sp = str(_extract_dict_ci(sub, "PrecinctName", "Precinct") or c_precinct).strip()
                sc = _extract_dict_ci(
                    sub, "Choices", "ChoiceData", "Candidates", "Options", "Results"
                )
                sc_list = (
                    list(sc.values())
                    if isinstance(sc, dict)
                    else (sc if isinstance(sc, list) else [])
                )
                if sc_list:
                    sub_juris_buckets.append((sj, sp, sc_list))

        for bucket_juris, bucket_prec, choices_iter in sub_juris_buckets:
            for ch_idx, choice in enumerate(choices_iter):
                if not isinstance(choice, dict):
                    continue
                ch_id = str(
                    _extract_dict_ci(choice, "ChoiceId", "CandidateId", "Id", "Key") or ch_idx
                ).strip()
                ch_name = str(
                    _extract_dict_ci(
                        choice, "ChoiceName", "CandidateName", "Name", "DisplayName", "Text"
                    )
                    or ""
                ).strip()
                raw_party = str(
                    _extract_dict_ci(choice, "Party", "PartyName", "PartyAbbr", "PoliticalParty")
                    or ""
                ).strip()
                total_v = _opt_int(
                    _extract_dict_ci(choice, "TotalVotes", "Votes", "VoteCount", "Total", "Count")
                )
                vt_pairs = _extract_choice_vote_types(choice)
                if total_v is None and not vt_pairs:
                    continue
                _append_choice_rows(
                    rows,
                    vendor=vendor,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    election_name=e_name,
                    election_date=e_date,
                    state_abbr=state_abbr,
                    jurisdiction_name=str(
                        _extract_dict_ci(choice, "CountyName", "JurisdictionName", "Town")
                        or bucket_juris
                    ).strip(),
                    precinct_name=str(
                        _extract_dict_ci(choice, "PrecinctName", "Precinct") or bucket_prec
                    ).strip(),
                    contest_id=c_id,
                    contest_name=c_name,
                    contest_type=c_type,
                    vote_for=vf,
                    precincts_participating=p_part,
                    precincts_reported=p_rep,
                    choice_id=ch_id,
                    raw_choice_name=ch_name,
                    raw_party=raw_party,
                    total_votes=total_v,
                    vote_types=vt_pairs,
                )

    return _finalize_enr_df(rows)


def _is_web_mercator_sr(sr: Any) -> bool:
    if not isinstance(sr, dict):
        return False
    for key in ("latestWkid", "wkid"):
        val = sr.get(key)
        if val is not None:
            try:
                if int(val) in _WEB_MERCATOR_WKIDS:
                    return True
            except (TypeError, ValueError):
                pass
    wkt = str(sr.get("wkt") or sr.get("name") or "")
    return any(tok in wkt for tok in ("3857", "102100", "Web_Mercator", "Pseudo_Mercator"))


def _is_web_mercator_geojson_crs(obj: dict[str, Any]) -> bool:
    if _is_web_mercator_sr(obj.get("spatialReference")):
        return True
    crs = obj.get("crs")
    if isinstance(crs, dict):
        props = crs.get("properties")
        name = str(props.get("name") if isinstance(props, dict) else crs.get("name") or "")
        return any(tok in name for tok in _WEB_MERCATOR_CRS_TOKENS)
    return False


def _web_mercator_to_wgs84(x: float, y: float) -> tuple[float, float]:
    """Convert Web Mercator (EPSG:3857 / Esri 102100) meters to WGS84 (lon, lat) degrees."""
    lon = (x / _HALF_WORLD_M) * 180.0
    lat = math.degrees(2.0 * math.atan(math.exp(y / _EARTH_RADIUS_M)) - (math.pi / 2.0))
    return (lon, lat)


def _transform_coords_recursive(node: Any, *, invert_mercator: bool) -> Any:
    if not isinstance(node, (list, tuple)):
        return node
    if len(node) >= 2 and isinstance(node[0], (int, float)) and isinstance(node[1], (int, float)):
        x, y = float(node[0]), float(node[1])
        if invert_mercator:
            lon, lat = _web_mercator_to_wgs84(x, y)
            return [lon, lat, *list(node[2:])]
        return [x, y, *list(node[2:])]
    return [_transform_coords_recursive(child, invert_mercator=invert_mercator) for child in node]


def _ring_signed_area(ring: Sequence[Sequence[float]]) -> float:
    if len(ring) < 3:
        return 0.0
    area = 0.0
    for i in range(len(ring) - 1):
        x1, y1 = float(ring[i][0]), float(ring[i][1])
        x2, y2 = float(ring[i + 1][0]), float(ring[i + 1][1])
        area += (x1 * y2) - (x2 * y1)
    return 0.5 * area


def _esri_geom_to_geojson(geom: Any, *, top_mercator: bool) -> dict[str, Any]:
    if not isinstance(geom, dict) or not geom:
        return {}
    inv_merc = top_mercator or _is_web_mercator_sr(geom.get("spatialReference"))

    # Already a GeoJSON geometry object
    if "type" in geom and "coordinates" in geom:
        coords = (
            _transform_coords_recursive(geom["coordinates"], invert_mercator=True)
            if inv_merc
            else geom["coordinates"]
        )
        return {"type": str(geom["type"]), "coordinates": coords}

    # Esri Point
    if "x" in geom and "y" in geom:
        x_raw, y_raw = geom.get("x"), geom.get("y")
        if isinstance(x_raw, (int, float)) and isinstance(y_raw, (int, float)):
            x, y = float(x_raw), float(y_raw)
            if math.isfinite(x) and math.isfinite(y):
                lon, lat = _web_mercator_to_wgs84(x, y) if inv_merc else (x, y)
                return {"type": "Point", "coordinates": [lon, lat]}
        return {}

    # Esri MultiPoint
    if isinstance(geom.get("points"), list):
        pts = _transform_coords_recursive(geom["points"], invert_mercator=inv_merc)
        return {"type": "MultiPoint", "coordinates": pts}

    # Esri Polyline
    if isinstance(geom.get("paths"), list):
        paths = _transform_coords_recursive(geom["paths"], invert_mercator=inv_merc)
        if not paths:
            return {}
        if len(paths) == 1:
            return {"type": "LineString", "coordinates": paths[0]}
        return {"type": "MultiLineString", "coordinates": paths}

    # Esri Polygon (rings)
    if isinstance(geom.get("rings"), list):
        rings = _transform_coords_recursive(geom["rings"], invert_mercator=inv_merc)
        if not rings:
            return {}
        if len(rings) == 1:
            return {"type": "Polygon", "coordinates": rings}
        # In Esri JSON, exterior shells are clockwise (negative signed area) and holes CCW (> 0).
        polygons: list[list[Any]] = []
        for ring in rings:
            if _ring_signed_area(ring) <= 0.0 or not polygons:
                polygons.append([ring])
            else:
                polygons[-1].append(ring)
        if len(polygons) == 1:
            return {"type": "Polygon", "coordinates": polygons[0]}
        return {"type": "MultiPolygon", "coordinates": polygons}

    return {}


def _iter_xy(node: Any) -> list[tuple[float, float]]:
    if not isinstance(node, (list, tuple)):
        return []
    if len(node) >= 2 and isinstance(node[0], (int, float)) and isinstance(node[1], (int, float)):
        x, y = float(node[0]), float(node[1])
        if math.isfinite(x) and math.isfinite(y):
            return [(x, y)]
        return []
    pts: list[tuple[float, float]] = []
    for child in node:
        pts.extend(_iter_xy(child))
    return pts


def _scrub_nested_drop_keys(value: Any, drop_norm: frozenset[str]) -> Any:
    if not drop_norm:
        return value
    if isinstance(value, dict):
        return {
            k: _scrub_nested_drop_keys(v, drop_norm)
            for k, v in value.items()
            if normalize_policy_col_name(k) not in drop_norm
        }
    if isinstance(value, list):
        return [_scrub_nested_drop_keys(item, drop_norm) for item in value]
    return value


def _extract_feature_id(feat: dict[str, Any], props: dict[str, Any]) -> str:
    if feat.get("id") is not None and str(feat.get("id")).strip():
        return str(feat["id"])
    for key in _ESRI_FEATURE_ID_KEYS:
        val = props.get(key)
        if val is not None and str(val).strip():
            return str(val)
    return ""


def _detect_socrata_geom_key(items: Sequence[Any]) -> str | None:
    for item in items[:10]:
        if not isinstance(item, dict):
            continue
        for gk in _SOCRATA_GEOM_KEYS:
            val = item.get(gk)
            if isinstance(val, dict) and "type" in val and "coordinates" in val:
                return gk
    return None


def parse_esri_json_to_geojson_df(
    raw: bytes | dict[str, Any] | list[Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_group: str = "",
    source_trust: str = "official_or_primary",
    drop_cols: Sequence[str] = (),
) -> pd.DataFrame:
    """Convert Esri ArcGIS JSON, GeoJSON/``.geojson.gz``, or Socrata ``the_geom`` to Silver GIS."""
    _ = (source_group, source_trust)
    obj = _load_json_payload(raw)
    drop_norm = frozenset(normalize_policy_col_name(c) for c in drop_cols if str(c).strip())

    features: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    top_mercator = False

    if isinstance(obj, dict):
        top_mercator = _is_web_mercator_geojson_crs(obj)
        if obj.get("type") == "FeatureCollection" and isinstance(obj.get("features"), list):
            for feat in obj["features"]:
                if not isinstance(feat, dict):
                    continue
                props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
                geom = feat.get("geometry") if isinstance(feat.get("geometry"), dict) else {}
                features.append((feat, props, geom))
        elif isinstance(obj.get("features"), list):
            for feat in obj["features"]:
                if not isinstance(feat, dict):
                    continue
                props = (
                    feat.get("attributes")
                    if isinstance(feat.get("attributes"), dict)
                    else (
                        feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
                    )
                )
                geom = feat.get("geometry") if isinstance(feat.get("geometry"), dict) else {}
                features.append((feat, props, geom))
    elif isinstance(obj, list) and obj:
        first = next((it for it in obj if isinstance(it, dict)), None)
        if first is not None and ("attributes" in first or "geometry" in first):
            has_any_geom = any(
                isinstance(it, dict)
                and isinstance(it.get("geometry"), dict)
                and bool(it["geometry"])
                for it in obj[:50]
            )
            if has_any_geom:
                for feat in obj:
                    if not isinstance(feat, dict):
                        continue
                    props = (
                        feat.get("attributes")
                        if isinstance(feat.get("attributes"), dict)
                        else (
                            feat.get("properties")
                            if isinstance(feat.get("properties"), dict)
                            else {}
                        )
                    )
                    geom = feat.get("geometry") if isinstance(feat.get("geometry"), dict) else {}
                    features.append((feat, props, geom))
        else:
            socrata_gk = _detect_socrata_geom_key(obj)
            if socrata_gk is not None:
                for row in obj:
                    if not isinstance(row, dict):
                        continue
                    geom = row.get(socrata_gk) if isinstance(row.get(socrata_gk), dict) else {}
                    props = {k: v for k, v in row.items() if k != socrata_gk}
                    features.append((row, props, geom))

    if not features:
        return pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))

    rows: list[dict[str, Any]] = []
    for idx, (raw_feat, raw_props, raw_geom) in enumerate(features):
        clean_props = _scrub_nested_drop_keys(raw_props, drop_norm)
        geojson_geom = _esri_geom_to_geojson(raw_geom, top_mercator=top_mercator)
        gtype = str(geojson_geom.get("type") or "")
        coords = _iter_xy(geojson_geom.get("coordinates")) if geojson_geom else []
        if coords:
            lons = [p[0] for p in coords]
            lats = [p[1] for p in coords]
            lon_min, lon_max = min(lons), max(lons)
            lat_min, lat_max = min(lats), max(lats)
            c_lon = sum(lons) / len(lons)
            c_lat = sum(lats) / len(lats)
            valid = (
                (-180.0 <= lon_min <= 180.0)
                and (-180.0 <= lon_max <= 180.0)
                and (-90.0 <= lat_min <= 90.0)
                and (-90.0 <= lat_max <= 90.0)
            )
        else:
            lon_min = lat_min = lon_max = lat_max = c_lon = c_lat = None
            valid = False

        rows.append(
            {
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "feature_index": idx,
                "feature_id": _extract_feature_id(raw_feat, raw_props),
                "geometry_type": gtype,
                "lon_min": lon_min,
                "lat_min": lat_min,
                "lon_max": lon_max,
                "lat_max": lat_max,
                "centroid_lon": c_lon,
                "centroid_lat": c_lat,
                "coords_valid": valid,
                "properties_json": json.dumps(clean_props, ensure_ascii=False, sort_keys=True),
                "geometry_json": json.dumps(geojson_geom, ensure_ascii=False),
            }
        )

    return pd.DataFrame(rows, columns=list(GEOJSON_FEATURES_COLUMNS))


def _dedup_table_columns(raw_cols: Sequence[Any]) -> list[str]:
    seen: Counter[str] = Counter()
    out: list[str] = []
    for idx, col in enumerate(raw_cols):
        base = normalize_col_name(str(col)) or f"col_{idx}"
        seen[base] += 1
        out.append(base if seen[base] == 1 else f"{base}_{seen[base]}")
    return out


def _serialize_cell(val: Any, drop_norm: frozenset[str]) -> str:
    if val is None:
        return ""
    if isinstance(val, (dict, list)):
        cleaned = _scrub_nested_drop_keys(val, drop_norm)
        return json.dumps(cleaned, ensure_ascii=False, sort_keys=True)
    if isinstance(val, float) and math.isnan(val):
        return ""
    return str(val)


def _flatten_row_dicts(
    records: Sequence[dict[str, Any]],
    *,
    drop_norm: frozenset[str],
) -> list[dict[str, Any]]:
    """Unwrap Esri/JSON:API ``attributes`` dicts when rows are wrapper envelopes."""
    out: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if isinstance(rec.get("attributes"), dict) and set(rec.keys()).issubset(
            {"attributes", "geometry", "id", "type", "links", "relationships"}
        ):
            flat: dict[str, Any] = {}
            if "id" in rec:
                flat["id"] = rec["id"]
            if "type" in rec:
                flat["type"] = rec["type"]
            flat.update(rec["attributes"])
            if "relationships" in rec:
                flat["relationships"] = rec["relationships"]
            out.append(_scrub_nested_drop_keys(flat, drop_norm))
        else:
            out.append(_scrub_nested_drop_keys(rec, drop_norm))
    return out


def _extract_tabular_records(
    obj: Any, *, drop_norm: frozenset[str]
) -> tuple[list[str], list[dict[str, Any]]]:
    """Extract ``(columns, rows)`` from Census, BEA, HUD, Socrata, JSON:API, or generic JSON."""
    # 1. Census API array-of-arrays: [["NAME", "B01001_001E"], ["Alabama", "5024279"], ...]
    if (
        isinstance(obj, list)
        and len(obj) >= 2
        and all(isinstance(r, list) for r in obj[: min(5, len(obj))])
        and obj[0]
        and all(isinstance(h, str) and h.strip() for h in obj[0])
    ):
        headers = [str(h).strip() for h in obj[0]]
        rows: list[dict[str, Any]] = []
        for raw_row in obj[1:]:
            if not isinstance(raw_row, list):
                continue
            row_dict = {
                headers[i]: (raw_row[i] if i < len(raw_row) else "")
                for i in range(len(headers))
                if normalize_policy_col_name(headers[i]) not in drop_norm
            }
            rows.append(row_dict)
        kept_headers = [h for h in headers if normalize_policy_col_name(h) not in drop_norm]
        return kept_headers, rows

    # 2. Direct list of dicts
    if isinstance(obj, list):
        dict_rows = [r for r in obj if isinstance(r, dict)]
        if dict_rows:
            cleaned = _flatten_row_dicts(dict_rows, drop_norm=drop_norm)
            cols = list(dict.fromkeys(k for r in cleaned for k in r))
            return cols, cleaned
        return [], []

    if not isinstance(obj, dict):
        return [], []

    cleaned_obj = _scrub_nested_drop_keys(obj, drop_norm)

    # 3. BEA API JSON: {"BEAAPI": {"Results": {"Data": [...]}}}
    bea = cleaned_obj.get("BEAAPI")
    if isinstance(bea, dict):
        res = bea.get("Results")
        if isinstance(res, dict) and isinstance(res.get("Data"), list):
            dict_rows = [r for r in res["Data"] if isinstance(r, dict)]
            if dict_rows:
                cols = list(dict.fromkeys(k for r in dict_rows for k in r))
                return cols, dict_rows
        elif isinstance(res, list):
            bea_rows: list[dict[str, Any]] = []
            for block in res:
                if isinstance(block, dict) and isinstance(block.get("Data"), list):
                    bea_rows.extend(r for r in block["Data"] if isinstance(r, dict))
            if bea_rows:
                cols = list(dict.fromkeys(k for r in bea_rows for k in r))
                return cols, bea_rows

    # 4. HUD USPS crosswalk / nested envelopes: data.results or result.records.
    for outer_k, inner_k in (
        ("data", "results"),
        ("data", "records"),
        ("data", "items"),
        ("data", "rows"),
        ("result", "records"),
        ("result", "resources"),
        ("result", "results"),
        ("response", "docs"),
        ("response", "results"),
    ):
        outer = cleaned_obj.get(outer_k)
        if isinstance(outer, dict) and isinstance(outer.get(inner_k), list):
            dict_rows = [r for r in outer[inner_k] if isinstance(r, dict)]
            if dict_rows:
                flat_rows = _flatten_row_dicts(dict_rows, drop_norm=drop_norm)
                cols = list(dict.fromkeys(k for r in flat_rows for k in r))
                return cols, flat_rows

    # 5. Dominant named list[dict] wrapper
    for key in _TABULAR_WRAPPER_KEYS:
        val = cleaned_obj.get(key)
        if isinstance(val, list) and val and isinstance(val[0], dict):
            dict_rows = [r for r in val if isinstance(r, dict)]
            flat_rows = _flatten_row_dicts(dict_rows, drop_norm=drop_norm)
            cols = list(dict.fromkeys(k for r in flat_rows for k in r))
            return cols, flat_rows

    # 6. Largest arbitrary top-level list[dict]
    best_list: list[dict[str, Any]] = []
    for val in cleaned_obj.values():
        if isinstance(val, list) and len(val) > len(best_list):
            cand = [r for r in val if isinstance(r, dict)]
            if cand and len(cand) >= len(val) // 2 and len(cand) > len(best_list):
                best_list = cand
    if best_list:
        flat_rows = _flatten_row_dicts(best_list, drop_norm=drop_norm)
        cols = list(dict.fromkeys(k for r in flat_rows for k in r))
        return cols, flat_rows

    # 7. Map-of-records dict (e.g. {"006": {"area": "4G", ...}, "007": {...}})
    dict_vals = [(k, v) for k, v in cleaned_obj.items() if isinstance(v, dict) and v]
    if len(dict_vals) >= 2 and (len(dict_vals) / max(len(cleaned_obj), 1)) >= 0.8:
        first_keys = set(dict_vals[0][1].keys())
        overlap = sum(1 for _, v in dict_vals[1:10] if set(v.keys()) & first_keys)
        if overlap >= max(1, min(len(dict_vals) - 1, 9) // 2):
            map_rows = [{"_record_key": str(k), **v} for k, v in dict_vals]
            cols = list(dict.fromkeys(k for r in map_rows for k in r))
            return cols, map_rows

    # 8. Single-record flat/nested JSON object fallback
    if cleaned_obj:
        return list(cleaned_obj.keys()), [cleaned_obj]
    return [], []


def parse_structured_json_table(
    raw: bytes | str | dict[str, Any] | list[Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_group: str = "",
    source_trust: str = "official_or_primary",
    drop_cols: Sequence[str] = (),
) -> pd.DataFrame:
    """Parse JSONL, Census, BEA, HUD, Socrata, OpenStates, IRS-990, or generic JSON to a table."""
    drop_norm = frozenset(normalize_policy_col_name(c) for c in drop_cols if str(c).strip())
    low_key = source_r2_key.lower()
    is_jsonl_ext = low_key.endswith((".jsonl", ".jsonl.gz", ".ndjson", ".ndjson.gz"))

    obj: Any = None
    if isinstance(raw, (dict, list)):
        obj = raw
    else:
        text = _decompress_and_decode(raw) if isinstance(raw, (bytes, bytearray)) else str(raw)
        stripped = text.strip()
        if not stripped:
            return pd.DataFrame()
        if is_jsonl_ext:
            parsed_lines: list[dict[str, Any]] = []
            for line in stripped.splitlines():
                ln = line.strip()
                if not ln:
                    continue
                item = json.loads(ln)
                if isinstance(item, dict):
                    parsed_lines.append(item)
                elif isinstance(item, list):
                    parsed_lines.extend(x for x in item if isinstance(x, dict))
            obj = parsed_lines
        else:
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                # Fallback to line-delimited JSON when extension was generic .json
                parsed_lines = []
                for line in stripped.splitlines():
                    ln = line.strip()
                    if not ln:
                        continue
                    item = json.loads(ln)
                    if isinstance(item, dict):
                        parsed_lines.append(item)
                obj = parsed_lines

    raw_cols, records = _extract_tabular_records(obj, drop_norm=drop_norm)
    if not records or not raw_cols:
        return pd.DataFrame()

    serialized_rows = [
        {col: _serialize_cell(rec.get(col), drop_norm) for col in raw_cols} for rec in records
    ]
    df = pd.DataFrame(serialized_rows, columns=raw_cols)
    df.columns = _dedup_table_columns(list(df.columns))

    # Attach standardized provenance columns cleanly without overwriting data columns.
    prov = pd.DataFrame(
        {
            "_source_r2_key": [source_r2_key] * len(df),
            "_source_sha256": [source_sha256] * len(df),
            "_source_group": [source_group] * len(df),
            "_source_trust": [source_trust] * len(df),
        }
    )
    existing_prov = [c for c in prov.columns if c in df.columns]
    if existing_prov:
        df = df.drop(columns=existing_prov)
    return pd.concat([df.reset_index(drop=True), prov], axis=1)


def classify_json_payload(raw: bytes, *, r2_key: str = "") -> str:
    """Route a raw JSON/JSONL/GeoJSON payload to ``control_metadata``, ``tally_enr``,
    ``esri_gis``, ``tabular``, or ``unreadable``.
    """
    if is_control_metadata_json(r2_key):
        return "control_metadata"
    low_key = r2_key.lower()
    if low_key.endswith((".jsonl", ".jsonl.gz", ".ndjson", ".ndjson.gz")):
        return "tabular"
    try:
        obj = _load_json_payload(raw)
    except Exception:
        # Check if valid multi-line JSONL despite .json extension
        try:
            text = _decompress_and_decode(raw).strip()
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if len(lines) >= 2 and isinstance(json.loads(lines[0]), dict):
                return "tabular"
        except Exception:
            pass
        return "unreadable"

    if isinstance(obj, dict):
        if obj.get("type") == "FeatureCollection" and isinstance(obj.get("features"), list):
            return "esri_gis"
        feats = obj.get("features")
        if isinstance(feats, list) and feats:
            if any(
                isinstance(f, dict) and isinstance(f.get("geometry"), dict) and bool(f["geometry"])
                for f in feats[:25]
            ):
                return "esri_gis"
        # Tally / Clarity / CA SOS / VT ElectionResults ENR checks
        root = obj
        for wrap in ("FullDataFile", "ElectionResults", "ElectionResult"):
            if isinstance(root.get(wrap), dict):
                root = root[wrap]
                break
        if any(k in root for k in ("ContestData", "ElectionData", "TurnoutData")):
            if _extract_dict_ci(root, "ContestData", "Contests", "Races") is not None:
                return "tally_enr"
        if isinstance(obj.get("sum"), list) and obj["sum"] and isinstance(obj["sum"][0], dict):
            if "C" in obj["sum"][0] and "CH" in obj["sum"][0] and "V" in obj["sum"][0]:
                return "tally_enr"
        if "raceTitle" in obj and isinstance(obj.get("candidates"), list):
            return "tally_enr"
        contests = _extract_dict_ci(root, "Contests", "Races", "BallotContests")
        if isinstance(contests, list) and contests and isinstance(contests[0], dict):
            c0 = contests[0]
            if ("C" in c0 and "CH" in c0 and "V" in c0) or (
                _extract_dict_ci(c0, "Choices", "Candidates", "Options", "ChoiceData") is not None
            ):
                return "tally_enr"
        return "tabular"

    if isinstance(obj, list) and obj:
        first = next((it for it in obj if isinstance(it, dict)), None)
        if first is not None:
            if "C" in first and "CH" in first and "V" in first:
                return "tally_enr"
            if ("attributes" in first or "geometry" in first) and any(
                isinstance(it, dict)
                and isinstance(it.get("geometry"), dict)
                and bool(it["geometry"])
                for it in obj[:25]
            ):
                return "esri_gis"
            if _detect_socrata_geom_key(obj) is not None:
                return "esri_gis"
        return "tabular"

    return "unreadable"


def extract_json_property_keys(raw: bytes | dict[str, Any] | list[Any]) -> list[str]:
    """Collect the union of property/attribute keys across all GeoJSON/Esri/Socrata GIS features."""
    obj = _load_json_payload(raw)
    keys: set[str] = set()
    items: list[Any] = []
    if isinstance(obj, dict) and isinstance(obj.get("features"), list):
        items = obj["features"]
        if "user_ip" in obj:
            keys.add("user_ip")
    elif isinstance(obj, list):
        items = obj
    socrata_gk = _detect_socrata_geom_key(items) if isinstance(obj, list) else None
    for feat in items:
        if not isinstance(feat, dict):
            continue
        if isinstance(feat.get("properties"), dict):
            keys.update(str(k) for k in feat["properties"])
        elif isinstance(feat.get("attributes"), dict):
            keys.update(str(k) for k in feat["attributes"])
        elif socrata_gk is not None:
            keys.update(str(k) for k in feat if k != socrata_gk)
    return sorted(keys)


__all__ = [
    "GEOJSON_CANONICAL_ARROW_SCHEMA",
    "GEOJSON_CANONICAL_COLUMNS",
    "classify_json_payload",
    "extract_json_property_keys",
    "is_control_metadata_json",
    "parse_esri_json_to_geojson_df",
    "parse_structured_json_table",
    "parse_tally_enr_json",
]
