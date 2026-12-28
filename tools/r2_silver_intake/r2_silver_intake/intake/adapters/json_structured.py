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

from collections.abc import Sequence
import json
import math
import re
from typing import Any

import pandas as pd

from r2_silver_intake.compression_utils import decompress_member_bytes
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    _empty_results_df,
    _opt_int,
    _split_trailing_party,
    finalize_enr_frame,
    parse_enhancedvoting_json,
    parse_vt_electionresults_json,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
    _iter_geom_coords,
    compute_antimeridian_safe_centroid,
    detect_arcgis_truncation,
    extract_geojson_crs,
    normalize_crs_string,
    validate_and_repair_geojson_geometries_duckdb,
)
from r2_silver_intake.intake.oracle import STATE_NAME_TO_ABBR
from r2_silver_intake.intake.pii_policy import normalize_policy_col_name
from r2_silver_intake.intake.registry import normalize_col_name

_ABBR_TO_STATE_NAME: dict[str, str] = {abbr: name for name, abbr in STATE_NAME_TO_ABBR.items()}

GEOJSON_CANONICAL_COLUMNS = GEOJSON_FEATURES_COLUMNS
GEOJSON_CANONICAL_ARROW_SCHEMA = GEOJSON_FEATURES_ARROW_SCHEMA

MAX_SINGLE_ROW_JSON_CELL_BYTES: int = 10_240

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
    "_harvest_summary.json",
    "appconfig.json",
    "getelectioninfo.json",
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
        "harvest_summary.json",
        "_harvest_summary.json",
        "appconfig.json",
        "getelectioninfo.json",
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
    "history",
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
    if name.startswith("harvest_summary") and name.endswith(".json"):
        return True
    return any(name.endswith(suf) for suf in _CONTROL_SUFFIXES)


def _decompress_and_decode(raw: bytes) -> str:
    data = decompress_member_bytes(raw)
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


_NEW_ENGLAND_STATES: frozenset[str] = frozenset({"CT", "ME", "MA", "NH", "RI", "VT"})
_DISTRICT_LEVEL_RE = re.compile(
    r"\b(?:house\s+district|senate\s+district|assembly\s+district|congressional\s+district"
    r"|state\s+(?:house|senate)|legislative\s+district|district|hd|sd|ad|cd)\s*[\-#]?\s*[a-z0-9]+",
    re.IGNORECASE,
)
_ARCGIS_SERVICE_TYPES: frozenset[str] = frozenset(
    {
        "feature service",
        "map service",
        "featureserver",
        "mapserver",
        "image service",
        "imageserver",
        "vector tile service",
        "vectortileserver",
        "wms",
        "wfs",
        "wmts",
    }
)


def _infer_jurisdiction_level(
    jurisdiction_name: str,
    precinct_name: str,
    *,
    state_abbr: str = "",
    state_name: str = "",
    default_level: str = "unknown",
) -> str:
    if (precinct_name or "").strip():
        return "precinct"
    j_raw = (jurisdiction_name or "").strip()
    j_low = j_raw.lower()
    if not j_low:
        return default_level
    st = (state_abbr or "").strip().upper()
    st_name_low = (state_name or "").strip().lower()
    st_expected_name = _ABBR_TO_STATE_NAME.get(st, "")
    is_subordinate_bucket = default_level in ("county", "local", "precinct")

    if (
        j_low in ("statewide", "state", "state total", "all counties")
        or j_low.startswith(("state of ", "commonwealth of "))
        or (not is_subordinate_bucket and st_name_low and j_low == st_name_low)
        or (not is_subordinate_bucket and st_expected_name and j_low == st_expected_name)
    ):
        return "statewide"

    # Legislative/congressional districts (e.g., AK House District 1, District 12, HD 12)
    # map to "local" to strictly satisfy silver_enr.odcs.json's 5-value enum.
    if _DISTRICT_LEVEL_RE.search(j_raw):
        return "local"

    # CT Planning Regions (county-equivalent COGs) vs CT towns.
    if "planning region" in j_low:
        return "county"

    # Alaska organized boroughs, city-and-boroughs, municipality of anchorage, and census areas
    # are county-equivalents.
    if st == "AK" and any(
        tok in j_low for tok in ("borough", "census area", "municipality of anchorage", "anchorage")
    ):
        return "county"

    # IL/MO (and similar) municipal election boards vs county election commissions.
    if "election commission" in j_low or "board of election" in j_low or "election board" in j_low:
        if "county" in j_low:
            return "county"
        return "local"

    # Standard counties and LA parishes.
    if "county" in j_low or "parish" in j_low:
        return "county"

    # Virginia independent cities are county-equivalents.
    if st == "VA" and (j_low.startswith("city of ") or j_low.endswith(" city")):
        return "county"

    # New England MCDs (towns, cities, plantations) and trailing local-government designations.
    if st in _NEW_ENGLAND_STATES and (
        j_low.startswith(("town of ", "city of "))
        or j_low.endswith((" town", " city", " plantation"))
    ):
        return "local"

    if j_low.startswith(("city of ", "town of ", "village of ", "township of ")) or j_low.endswith(
        (" city", " town", " township", " twp", " village", " borough", " municipality")
    ):
        return "local"
    if "municipality" in j_low or "borough" in j_low or "village" in j_low:
        return "local"
    return default_level


def _finalize_enr_df(rows: list[dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        return _empty_results_df()
    # Mark higher-level rollup rows as is_summary=True when subordinate rows exist in the
    # same contest (statewide > county/local/precinct; county > local/precinct; local > precinct).
    # Group by (contest_id, norm_contest_name) when all rows for a contest carry explicit IDs,
    # and fall back cleanly to norm_contest_name whenever ContestId was omitted.
    levels_by_cid_name: dict[tuple[str, str], set[str]] = {}
    levels_by_name: dict[str, set[str]] = {}
    has_empty_cid_for_name: set[str] = set()
    for r in rows:
        cid = str(r.get("contest_id") or "").strip()
        cname_norm = re.sub(r"\s+", " ", str(r.get("contest_name") or "").strip()).lower()
        lvl = str(r.get("jurisdiction_level") or "unknown")
        levels_by_cid_name.setdefault((cid, cname_norm), set()).add(lvl)
        levels_by_name.setdefault(cname_norm, set()).add(lvl)
        if not cid:
            has_empty_cid_for_name.add(cname_norm)
    for r in rows:
        cid = str(r.get("contest_id") or "").strip()
        cname_norm = re.sub(r"\s+", " ", str(r.get("contest_name") or "").strip()).lower()
        if not cid or cname_norm in has_empty_cid_for_name:
            lvls = levels_by_name[cname_norm]
        else:
            lvls = levels_by_cid_name[(cid, cname_norm)]
        lvl = str(r.get("jurisdiction_level") or "unknown")
        if lvl == "statewide" and (lvls & {"county", "local", "precinct"}):
            r["is_summary"] = True
        elif lvl == "county" and (lvls & {"local", "precinct"}):
            r["is_summary"] = True
        elif lvl == "local" and ("precinct" in lvls):
            r["is_summary"] = True

    raw_df = pd.DataFrame(rows)
    if raw_df.empty:
        return _empty_results_df()
    # Reject negative vote totals and skip zero-vote pre-election stubs before finalizing.
    if (raw_df["votes"] < 0).any():
        raise ValueError("Negative vote count encountered while parsing ENR JSON.")
    if int(raw_df["votes"].sum()) <= 0:
        return _empty_results_df()

    df = finalize_enr_frame(raw_df)
    if df.empty:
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
    jurisdiction_level: str = "",
    state_name: str = "",
    is_summary: bool = False,
) -> None:
    if raw_party:
        ch_clean = raw_choice_name.strip()
        party = raw_party.strip()
    else:
        ch_clean, party = _split_trailing_party(raw_choice_name)

    eff_level = jurisdiction_level or _infer_jurisdiction_level(
        jurisdiction_name, precinct_name, state_abbr=state_abbr, state_name=state_name
    )
    eff_choice_id = (choice_id or "").strip()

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
                    "election_name": election_name.strip(),
                    "election_date": election_date.strip(),
                    "state_abbr": state_abbr,
                    "jurisdiction_name": jurisdiction_name.strip(),
                    "precinct_name": precinct_name,
                    "contest_id": contest_id,
                    "contest_name": contest_name,
                    "contest_type": contest_type,
                    "vote_for": vote_for,
                    "choice_id": eff_choice_id,
                    "choice_name": ch_clean,
                    "party": party,
                    "vote_type": vt_name,
                    "votes": vt_cnt,
                    "precincts_participating": precincts_participating,
                    "precincts_reported": precincts_reported,
                    "vendor_total_votes": eff_total,
                    "is_virtual_precinct": False,
                    "jurisdiction_level": eff_level,
                    "is_summary": bool(is_summary),
                }
            )
    elif total_votes is not None:
        rows.append(
            {
                "vendor": vendor,
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "source_trust": source_trust,
                "election_name": election_name.strip(),
                "election_date": election_date.strip(),
                "state_abbr": state_abbr,
                "jurisdiction_name": jurisdiction_name.strip(),
                "precinct_name": precinct_name,
                "contest_id": contest_id,
                "contest_name": contest_name,
                "contest_type": contest_type,
                "vote_for": vote_for,
                "choice_id": eff_choice_id,
                "choice_name": ch_clean,
                "party": party,
                "vote_type": "TOTAL",
                "votes": total_votes,
                "precincts_participating": precincts_participating,
                "precincts_reported": precincts_reported,
                "vendor_total_votes": total_votes,
                "is_virtual_precinct": False,
                "jurisdiction_level": eff_level,
                "is_summary": bool(is_summary),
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
                else ""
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
                is_summary=True,
            )
    return _finalize_enr_df(rows)


def is_enhancedvoting_payload(obj: Any) -> bool:
    """Return True when ``obj`` matches EnhancedVoting ``export.json`` (``results.ballotItems``)."""
    if not isinstance(obj, dict):
        return False
    res = _extract_dict_ci(obj, "results")
    if not isinstance(res, dict):
        return False
    ballot_items = _extract_dict_ci(res, "ballotItems", "ballot_items")
    return isinstance(ballot_items, list)


def _is_enr_config_metadata(obj: Any) -> bool:
    """Return True for Tally/ENR config metadata JSONs (``GetElectionInfo``, ``appConfig``)."""
    if not isinstance(obj, dict) or not obj:
        return False
    low_keys = {str(k).lower() for k in obj}
    result_keys = {
        "fulldatafile",
        "contestdata",
        "contests",
        "races",
        "offices",
        "officedata",
        "ballotitems",
        "sum",
        "racetitle",
        "countydata",
        "countyresults",
        "results",
        "features",
    }
    if low_keys & result_keys:
        return False
    if "appconfig" in low_keys or "getelectioninfo" in low_keys:
        return True
    if low_keys & {"apiurl", "defaultelectionid", "baseurl", "apibaseurl"} and len(low_keys) <= 25:
        return True
    if low_keys & {
        "electioninfo",
        "currentelection",
        "availableelections",
        "electionlist",
    } and not (low_keys & {"candidates", "ballot_measures", "scraped_datetime"}):
        return True
    # Pure election metadata stub (e.g. GetElectionInfo returning only ElectionId/Name/Date).
    info_only = {
        "electionid",
        "electionname",
        "electiondate",
        "electiontype",
        "statename",
        "state",
        "clientname",
        "jurisdictionname",
        "lastupdated",
        "status",
        "isactive",
        "elections",
        "theme",
        "branding",
        "version",
        "locale",
        "timezone",
    }
    if low_keys <= info_only and bool(
        low_keys & {"electionid", "electionname", "electiondate", "elections"}
    ):
        return True
    return False


def _looks_like_vt_electionresults(obj: Any, *, source_r2_key: str = "") -> bool:
    """Detect Vermont SOS ``electionresults.vermont.gov`` nested or flat JSON shapes."""
    is_vt_key = (
        "vt_electionresults" in source_r2_key.lower() or "/vt_" in f"/{source_r2_key.lower()}"
    )
    if isinstance(obj, dict):
        offices = _extract_dict_ci(obj, "offices", "officeData")
        if isinstance(offices, list) and offices and isinstance(offices[0], dict):
            o0 = offices[0]
            if any(
                _extract_dict_ci(o0, k) is not None
                for k in (
                    "candidates",
                    "towns",
                    "counties",
                    "townResults",
                    "countyResults",
                    "votes",
                )
            ):
                return True
        if is_vt_key:
            res = _extract_dict_ci(obj, "results", "data", "election_results")
            if isinstance(res, list) and res and isinstance(res[0], dict):
                r0 = res[0]
                if _extract_dict_ci(r0, "office", "office_name", "contest") is not None and (
                    _extract_dict_ci(r0, "votes", "total_votes", "vote_count") is not None
                ):
                    return True
    elif isinstance(obj, list) and obj and isinstance(obj[0], dict):
        r0 = obj[0]
        has_office = _extract_dict_ci(r0, "office", "office_name", "officeName") is not None
        has_cand = _extract_dict_ci(r0, "candidate", "candidate_name", "candidateName") is not None
        has_votes = _extract_dict_ci(r0, "votes", "total_votes", "totalVotes") is not None
        has_town = _extract_dict_ci(r0, "town", "town_name", "townName") is not None
        if has_office and has_cand and has_votes and (has_town or is_vt_key):
            return True
    return False


def parse_tally_enr_json(
    raw: bytes | dict[str, Any] | list[Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    state_abbr: str = "",
    source_trust: str = "official_or_primary",
) -> pd.DataFrame:
    """Parse EnhancedVoting, MO/AR Tally, Clarity, VT/CA, or generic ENR JSON into Silver ENR."""
    obj = _load_json_payload(raw)

    # 0a. Non-result ENR config metadata (GetElectionInfo / appConfig) -> clean empty frame.
    if _is_enr_config_metadata(obj):
        return _empty_results_df()

    # 0b. Vermont SOS electionresults JSON (offices/towns/counties or flat VT result rows).
    if _looks_like_vt_electionresults(obj, source_r2_key=source_r2_key):
        return parse_vt_electionresults_json(
            obj,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
        )

    # 0c. EnhancedVoting export.json (results.ballotItems)
    if is_enhancedvoting_payload(obj):
        ev_raw = (
            json.dumps(obj).encode("utf-8")
            if isinstance(raw, (dict, list))
            else (
                _decompress_and_decode(raw).encode("utf-8")
                if isinstance(raw, (bytes, bytearray))
                else str(raw).encode("utf-8")
            )
        )
        return parse_enhancedvoting_json(
            ev_raw,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            state_abbr=state_abbr,
            source_trust=source_trust,
        )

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
        ca_state_name = str(_extract_dict_ci(obj, "StateName") or "").strip()
        ca_juris = str(
            _extract_dict_ci(obj, "JurisdictionName", "CountyName", "County", "StateName") or ""
        ).strip()
        if not ca_juris and obj.get("isStatewide") is True:
            ca_juris = "STATEWIDE"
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
                jurisdiction_name=ca_juris,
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
                state_name=ca_state_name,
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
    meta_state_name = str(
        _extract_dict_ci(el_meta, "StateName") or _extract_dict_ci(turnout_meta, "StateName") or ""
    ).strip()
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

    is_tally = any(
        k in root
        for k in ("ElectionData", "TurnoutData", "ContestData", "CountyData", "CountyResults")
    )
    vendor = "tally_enr_json" if is_tally else "enr_json"

    contests_raw = _extract_dict_ci(
        root,
        "ContestData",
        "Contests",
        "Races",
        "RaceData",
        "BallotContests",
        "Offices",
        "OfficeData",
        "StateContests",
        "CountyContests",
        "LocalContests",
    )
    contests_iter: list[Any] = []
    root_contests_count = 0
    if isinstance(contests_raw, dict):
        contests_iter = [dict(c) if isinstance(c, dict) else c for c in contests_raw.values()]
        root_contests_count = len(contests_iter)
    elif isinstance(contests_raw, list):
        contests_iter = [dict(c) if isinstance(c, dict) else c for c in contests_raw]
        root_contests_count = len(contests_iter)

    # Also support Tally FullDataFile partitioned by CountyData / CountyResults containing Contests.
    county_blocks = _extract_dict_ci(root, "CountyData", "CountyResults", "Counties")
    if isinstance(county_blocks, dict):
        county_blocks = list(county_blocks.values())
    has_root_county_contests = False
    if isinstance(county_blocks, list):
        for cblk in county_blocks:
            if not isinstance(cblk, dict):
                continue
            blk_j = str(
                _extract_dict_ci(cblk, "CountyName", "JurisdictionName", "County", "Name") or ""
            ).strip()
            blk_contests = _extract_dict_ci(
                cblk, "ContestData", "Contests", "Races", "Offices", "BallotContests"
            )
            if isinstance(blk_contests, dict):
                blk_contests = list(blk_contests.values())
            if isinstance(blk_contests, list):
                for bc in blk_contests:
                    if isinstance(bc, dict):
                        tagged = dict(bc)
                        if blk_j and not _extract_dict_ci(
                            tagged, "JurisdictionName", "CountyName", "County"
                        ):
                            tagged["CountyName"] = blk_j
                        tagged["_default_level"] = "county"
                        contests_iter.append(tagged)
                        has_root_county_contests = True

    if has_root_county_contests and root_contests_count > 0:
        for rc in contests_iter[:root_contests_count]:
            if isinstance(rc, dict) and not rc.get("_default_level"):
                if not _extract_dict_ci(
                    rc, "CountyName", "County", "Town", "PrecinctName", "Precinct"
                ):
                    rc["_default_level"] = "statewide"

    if not contests_iter:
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
    for contest in contests_iter:
        if not isinstance(contest, dict):
            continue
        raw_cid = _extract_dict_ci(contest, "ContestId", "Id", "ContestKey", "Key", "RaceId")
        c_id = str(raw_cid).strip() if raw_cid is not None and str(raw_cid).strip() else ""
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
        c_juris = str(
            _extract_dict_ci(contest, "JurisdictionName", "CountyName", "County", "Town", "Region")
            or default_juris
            or ("STATEWIDE" if contest.get("isStatewide") is True else "")
        ).strip()
        c_precinct = str(_extract_dict_ci(contest, "PrecinctName", "Precinct") or "").strip()
        contest_default_level = str(contest.get("_default_level") or "").strip()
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

        # Support BOTH direct Choices/Candidates (statewide summary) AND nested County/Town/
        # Precinct sub-buckets on the same contest; _finalize_enr_df marks higher-level rollups
        # is_summary=True when subordinate levels exist, preventing double-counting.
        nested_buckets: list[tuple[str, str, list[Any], str]] = []
        for nested_key, bucket_level in (
            ("Counties", "county"),
            ("CountyData", "county"),
            ("CountyResults", "county"),
            ("Jurisdictions", "local"),
            ("ReportingUnits", "local"),
            ("Towns", "local"),
            ("TownResults", "local"),
            ("Municipalities", "local"),
            ("Precincts", "precinct"),
            ("PrecinctResults", "precinct"),
        ):
            nested_raw = _extract_dict_ci(contest, nested_key)
            if not nested_raw:
                continue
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
                        _extract_dict_ci(
                            sub, "CountyName", "JurisdictionName", "TownName", "Town", "Name"
                        )
                        or c_juris
                    ).strip()
                    or c_juris
                )
                sp = str(_extract_dict_ci(sub, "PrecinctName", "Precinct") or c_precinct).strip()
                sc = _extract_dict_ci(
                    sub,
                    "Choices",
                    "ChoiceData",
                    "Candidates",
                    "CandidateData",
                    "CandidateResults",
                    "Options",
                    "Results",
                    "Selections",
                )
                sc_list = (
                    list(sc.values())
                    if isinstance(sc, dict)
                    else (sc if isinstance(sc, list) else [])
                )
                if sc_list:
                    nested_buckets.append((sj, sp, sc_list, bucket_level))

        sub_juris_buckets: list[tuple[str, str, list[Any], str]] = []
        choices_raw = _extract_dict_ci(
            contest,
            "Choices",
            "ChoiceData",
            "Candidates",
            "CandidateData",
            "CandidateResults",
            "Options",
            "BallotOptions",
            "Results",
            "Selections",
        )
        direct_default_level = contest_default_level
        if not direct_default_level and nested_buckets:
            sub_levels = {bl for _, _, _, bl in nested_buckets if bl}
            if "county" in sub_levels or "local" in sub_levels:
                direct_default_level = "statewide"
            elif "precinct" in sub_levels:
                direct_default_level = "county"
        if isinstance(choices_raw, dict):
            sub_juris_buckets.append(
                (c_juris, c_precinct, list(choices_raw.values()), direct_default_level)
            )
        elif isinstance(choices_raw, list) and choices_raw:
            sub_juris_buckets.append((c_juris, c_precinct, choices_raw, direct_default_level))
        sub_juris_buckets.extend(nested_buckets)

        for bucket_juris, bucket_prec, choices_iter, bucket_level in sub_juris_buckets:
            for choice in choices_iter:
                if not isinstance(choice, dict):
                    continue
                ch_id = str(
                    _extract_dict_ci(choice, "ChoiceId", "CandidateId", "Id", "Key") or ""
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
                    _extract_dict_ci(
                        choice,
                        "TotalVotes",
                        "VoteTotal",
                        "VotesCast",
                        "Votes",
                        "VoteCount",
                        "Total",
                        "Count",
                    )
                )
                vt_pairs = _extract_choice_vote_types(choice)
                if total_v is None and not vt_pairs:
                    continue
                eff_j = str(
                    _extract_dict_ci(choice, "CountyName", "JurisdictionName", "Town")
                    or bucket_juris
                ).strip()
                eff_p = str(
                    _extract_dict_ci(choice, "PrecinctName", "Precinct") or bucket_prec
                ).strip()
                _append_choice_rows(
                    rows,
                    vendor=vendor,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    election_name=e_name,
                    election_date=e_date,
                    state_abbr=state_abbr,
                    jurisdiction_name=eff_j,
                    precinct_name=eff_p,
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
                    jurisdiction_level=_infer_jurisdiction_level(
                        eff_j,
                        eff_p,
                        state_abbr=state_abbr,
                        state_name=meta_state_name,
                        default_level=bucket_level or "unknown",
                    ),
                    state_name=meta_state_name,
                )

    return _finalize_enr_df(rows)


def _extract_esri_sr_crs(sr: Any) -> str:
    """Resolve an Esri ``spatialReference`` dict to a normalized CRS string ('' for WGS84)."""
    if not isinstance(sr, dict):
        return ""
    for key in ("latestWkid", "wkid"):
        val = sr.get(key)
        if val is not None:
            try:
                return normalize_crs_string(int(val))
            except (TypeError, ValueError):
                pass
    for key in ("wkt", "name"):
        val = sr.get(key)
        if val:
            return normalize_crs_string(str(val))
    return ""


def _ring_signed_area(ring: Sequence[Sequence[float]]) -> float:
    if len(ring) < 3:
        return 0.0
    area = 0.0
    for i in range(len(ring) - 1):
        x1, y1 = float(ring[i][0]), float(ring[i][1])
        x2, y2 = float(ring[i + 1][0]), float(ring[i + 1][1])
        area += (x1 * y2) - (x2 * y1)
    return 0.5 * area


def _esri_geom_to_geojson_raw(geom: Any) -> tuple[dict[str, Any], str]:
    """Convert an Esri/GeoJSON geometry dict to raw GeoJSON + optional per-geometry CRS."""
    if not isinstance(geom, dict) or not geom:
        return {}, ""
    geom_crs = _extract_esri_sr_crs(geom.get("spatialReference"))

    # Already a GeoJSON geometry object (incl. GeometryCollection)
    if "type" in geom and "coordinates" in geom:
        return {"type": str(geom["type"]), "coordinates": geom["coordinates"]}, geom_crs
    if geom.get("type") == "GeometryCollection" and isinstance(geom.get("geometries"), list):
        sub_geoms: list[dict[str, Any]] = []
        for sub in geom["geometries"]:
            conv_sub, _ = _esri_geom_to_geojson_raw(sub)
            if conv_sub:
                sub_geoms.append(conv_sub)
        return ({"type": "GeometryCollection", "geometries": sub_geoms}, geom_crs)

    # Esri Point
    if "x" in geom and "y" in geom:
        x_raw, y_raw = geom.get("x"), geom.get("y")
        if isinstance(x_raw, (int, float)) and isinstance(y_raw, (int, float)):
            x, y = float(x_raw), float(y_raw)
            if math.isfinite(x) and math.isfinite(y):
                return {"type": "Point", "coordinates": [x, y]}, geom_crs
        return {}, geom_crs

    # Esri MultiPoint
    if isinstance(geom.get("points"), list):
        return {"type": "MultiPoint", "coordinates": geom["points"]}, geom_crs

    # Esri Polyline
    if isinstance(geom.get("paths"), list):
        paths = geom["paths"]
        if not paths:
            return {}, geom_crs
        if len(paths) == 1:
            return {"type": "LineString", "coordinates": paths[0]}, geom_crs
        return {"type": "MultiLineString", "coordinates": paths}, geom_crs

    # Esri Polygon (rings)
    if isinstance(geom.get("rings"), list):
        rings = geom["rings"]
        if not rings:
            return {}, geom_crs
        if len(rings) == 1:
            return {"type": "Polygon", "coordinates": rings}, geom_crs
        # In Esri JSON, exterior shells are clockwise (negative signed area) and holes CCW (> 0).
        polygons: list[list[Any]] = []
        for ring in rings:
            if _ring_signed_area(ring) <= 0.0 or not polygons:
                polygons.append([ring])
            else:
                polygons[-1].append(ring)
        if len(polygons) == 1:
            return {"type": "Polygon", "coordinates": polygons[0]}, geom_crs
        return {"type": "MultiPolygon", "coordinates": polygons}, geom_crs

    return {}, geom_crs


def _decode_topojson_arc(
    arc: Sequence[Any],
    transform: dict[str, Any] | None,
) -> list[list[float]]:
    scale = transform.get("scale") if isinstance(transform, dict) else None
    translate = transform.get("translate") if isinstance(transform, dict) else None
    use_xf = (
        isinstance(scale, (list, tuple))
        and len(scale) >= 2
        and isinstance(translate, (list, tuple))
        and len(translate) >= 2
    )
    sx, sy = (float(scale[0]), float(scale[1])) if use_xf else (1.0, 1.0)
    tx, ty = (float(translate[0]), float(translate[1])) if use_xf else (0.0, 0.0)
    pts: list[list[float]] = []
    acc_x = 0.0
    acc_y = 0.0
    for pt in arc:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            continue
        if use_xf:
            acc_x += float(pt[0])
            acc_y += float(pt[1])
            pts.append([acc_x * sx + tx, acc_y * sy + ty])
        else:
            pts.append([float(pt[0]), float(pt[1])])
    return pts


def _resolve_topojson_ring(
    arc_indices: Sequence[Any],
    decoded_arcs: Sequence[list[list[float]]],
) -> list[list[float]]:
    ring: list[list[float]] = []
    for raw_idx in arc_indices:
        if not isinstance(raw_idx, int):
            continue
        if raw_idx >= 0:
            pts = decoded_arcs[raw_idx] if raw_idx < len(decoded_arcs) else []
        else:
            pos_idx = ~raw_idx
            pts = list(reversed(decoded_arcs[pos_idx])) if pos_idx < len(decoded_arcs) else []
        if not pts:
            continue
        ring.extend(pts[1:] if ring else pts)
    return ring


def _topojson_geom_to_geojson(
    geom: dict[str, Any],
    decoded_arcs: Sequence[list[list[float]]],
    transform: dict[str, Any] | None,
) -> dict[str, Any]:
    gtype = str(geom.get("type") or "")
    if gtype == "Point":
        coords = geom.get("coordinates")
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            if isinstance(transform, dict):
                scale = transform.get("scale")
                translate = transform.get("translate")
                if (
                    isinstance(scale, (list, tuple))
                    and len(scale) >= 2
                    and isinstance(translate, (list, tuple))
                    and len(translate) >= 2
                ):
                    return {
                        "type": "Point",
                        "coordinates": [
                            float(coords[0]) * float(scale[0]) + float(translate[0]),
                            float(coords[1]) * float(scale[1]) + float(translate[1]),
                        ],
                    }
            return {"type": "Point", "coordinates": [float(coords[0]), float(coords[1])]}
        return {}
    if gtype == "MultiPoint":
        raw_pts = geom.get("coordinates") or []
        out_pts = []
        for p in raw_pts:
            sub = _topojson_geom_to_geojson(
                {"type": "Point", "coordinates": p}, decoded_arcs, transform
            )
            if sub:
                out_pts.append(sub["coordinates"])
        return {"type": "MultiPoint", "coordinates": out_pts} if out_pts else {}
    if gtype == "LineString":
        line = _resolve_topojson_ring(geom.get("arcs") or [], decoded_arcs)
        return {"type": "LineString", "coordinates": line} if line else {}
    if gtype == "MultiLineString":
        lines = [
            _resolve_topojson_ring(a, decoded_arcs)
            for a in (geom.get("arcs") or [])
            if isinstance(a, list)
        ]
        lines = [ln for ln in lines if ln]
        return {"type": "MultiLineString", "coordinates": lines} if lines else {}
    if gtype == "Polygon":
        rings = [
            _resolve_topojson_ring(r, decoded_arcs)
            for r in (geom.get("arcs") or [])
            if isinstance(r, list)
        ]
        rings = [r for r in rings if r]
        return {"type": "Polygon", "coordinates": rings} if rings else {}
    if gtype == "MultiPolygon":
        polys = []
        for poly_arcs in geom.get("arcs") or []:
            if not isinstance(poly_arcs, list):
                continue
            rings = [
                _resolve_topojson_ring(r, decoded_arcs) for r in poly_arcs if isinstance(r, list)
            ]
            rings = [r for r in rings if r]
            if rings:
                polys.append(rings)
        return {"type": "MultiPolygon", "coordinates": polys} if polys else {}
    if gtype == "GeometryCollection":
        geoms = [
            _topojson_geom_to_geojson(g, decoded_arcs, transform)
            for g in (geom.get("geometries") or [])
            if isinstance(g, dict)
        ]
        geoms = [g for g in geoms if g]
        return {"type": "GeometryCollection", "geometries": geoms} if geoms else {}
    return {}


def topojson_to_geojson(obj: dict[str, Any]) -> dict[str, Any]:
    """Convert a TopoJSON ``Topology`` dict into a GeoJSON ``FeatureCollection``."""
    raw_arcs = obj.get("arcs") if isinstance(obj.get("arcs"), list) else []
    transform = obj.get("transform") if isinstance(obj.get("transform"), dict) else None
    decoded_arcs = [_decode_topojson_arc(a, transform) for a in raw_arcs if isinstance(a, list)]
    objects = obj.get("objects") if isinstance(obj.get("objects"), dict) else {}
    features: list[dict[str, Any]] = []
    for obj_name, obj_node in objects.items():
        if not isinstance(obj_node, dict):
            continue
        geoms_iter = (
            obj_node.get("geometries")
            if obj_node.get("type") == "GeometryCollection"
            and isinstance(obj_node.get("geometries"), list)
            else [obj_node]
        )
        for gnode in geoms_iter:
            if not isinstance(gnode, dict):
                continue
            props = dict(gnode.get("properties") or {})
            if len(objects) > 1 and "_topo_object" not in props:
                props["_topo_object"] = str(obj_name)
            feat: dict[str, Any] = {
                "type": "Feature",
                "properties": props,
                "geometry": _topojson_geom_to_geojson(gnode, decoded_arcs, transform),
            }
            if gnode.get("id") is not None:
                feat["id"] = gnode["id"]
            features.append(feat)
    fc: dict[str, Any] = {"type": "FeatureCollection", "features": features}
    if "crs" in obj:
        fc["crs"] = obj["crs"]
    return fc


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
            if (
                isinstance(val, dict)
                and "type" in val
                and (
                    "coordinates" in val
                    or (
                        val.get("type") == "GeometryCollection"
                        and isinstance(val.get("geometries"), list)
                    )
                )
            ):
                return gk
    return None


def _extract_nested_area_feature_collection(
    obj: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Extract a nested ``area`` GeoJSON FeatureCollection (dict or JSON string).

    Supports Verified Voting ``voteEquip_ppEquip_*.json`` files where ``obj["area"]`` is a
    JSON-encoded FeatureCollection string whose ``features`` field is a dict keyed by ordinal
    string (``{"0": {"type": "Feature", ...}, ...}``). Returns ``(normalized_fc, meta)``.
    """
    if not isinstance(obj, dict) or "area" not in obj:
        return None, {}
    area_raw = obj.get("area")
    if isinstance(area_raw, str):
        stripped = area_raw.strip()
        if not stripped.startswith("{"):
            return None, {}
        try:
            area_obj = json.loads(stripped)
        except json.JSONDecodeError:
            return None, {}
    elif isinstance(area_raw, dict):
        area_obj = area_raw
    else:
        return None, {}

    if not isinstance(area_obj, dict) or area_obj.get("type") != "FeatureCollection":
        return None, {}
    feats_raw = area_obj.get("features")
    if isinstance(feats_raw, dict):
        feat_list = [v for v in feats_raw.values() if isinstance(v, dict)]
    elif isinstance(feats_raw, list):
        feat_list = [v for v in feats_raw if isinstance(v, dict)]
    else:
        return None, {}
    if not feat_list:
        return None, {}

    # Preserve compact top-level metadata without duplicating the multi-MB area/map blobs.
    meta: dict[str, Any] = {}
    for k, v in obj.items():
        if k in ("area", "map", "legend_codes", "popover_codes", "header"):
            continue
        if v is None or isinstance(v, (str, int, float, bool)):
            meta[k] = v
    normalized_fc: dict[str, Any] = {"type": "FeatureCollection", "features": feat_list}
    if "crs" in area_obj:
        normalized_fc["crs"] = area_obj["crs"]
    return normalized_fc, meta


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
    top_crs = ""
    truncation_gap: dict[str, Any] | None = None

    nested_fc, nested_meta = _extract_nested_area_feature_collection(obj)
    if nested_fc is not None:
        clean_meta = _scrub_nested_drop_keys(nested_meta, drop_norm)
        top_crs = extract_geojson_crs(nested_fc)
        for feat in nested_fc["features"]:
            raw_p = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
            merged_p = {**clean_meta, **raw_p} if isinstance(clean_meta, dict) else dict(raw_p)
            geom = feat.get("geometry") if isinstance(feat.get("geometry"), dict) else {}
            features.append((feat, merged_p, geom))
        obj = nested_fc
    elif (
        isinstance(obj, dict)
        and obj.get("type") == "Topology"
        and isinstance(obj.get("objects"), dict)
    ):
        obj = topojson_to_geojson(obj)

    if isinstance(obj, dict) and not features:
        top_crs = extract_geojson_crs(obj)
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
        truncation_gap = detect_arcgis_truncation(
            obj, source_r2_key=source_r2_key, feature_count=len(features)
        )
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
        empty_df = pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))
        if truncation_gap is not None:
            empty_df.attrs["source_gaps"] = [truncation_gap]
            empty_df.attrs["exceeded_transfer_limit"] = True
        return empty_df

    # Convert Esri/GeoJSON geometries to raw GeoJSON dicts and validate/repair/reproject via
    # vectorized DuckDB Spatial (supports EPSG:3857, 26915, 26986, 6428, 2264, 2868, 3424, etc.).
    raw_geoms: list[dict[str, Any]] = []
    crs_buckets: dict[str, list[int]] = {}
    had_non_empty_geom: list[bool] = []
    for idx, (_, _, raw_geom) in enumerate(features):
        gj, geom_crs = _esri_geom_to_geojson_raw(raw_geom)
        raw_geoms.append(gj)
        non_empty = bool(isinstance(gj, dict) and gj.get("type") and _iter_geom_coords(gj))
        had_non_empty_geom.append(non_empty)
        if non_empty:
            eff_crs = geom_crs or top_crs
            crs_buckets.setdefault(eff_crs, []).append(idx)

    total_repaired = 0
    total_unrepairable = 0
    for src_crs, indices in crs_buckets.items():
        subset = [raw_geoms[i] for i in indices]
        repaired_sub, rstats = validate_and_repair_geojson_geometries_duckdb(
            subset,
            source_crs=src_crs,
            repair_invalid=True,
        )
        total_repaired += rstats["repaired_count"]
        total_unrepairable += rstats["unrepairable_count"]
        for i, new_g in zip(indices, repaired_sub, strict=True):
            raw_geoms[i] = new_g

    rows: list[dict[str, Any]] = []
    for idx, ((raw_feat, raw_props, _), geojson_geom, was_non_empty) in enumerate(
        zip(features, raw_geoms, had_non_empty_geom, strict=True)
    ):
        if was_non_empty and not geojson_geom:
            continue
        clean_props = _scrub_nested_drop_keys(raw_props, drop_norm)
        gtype = str(geojson_geom.get("type") or "")
        coords = _iter_geom_coords(geojson_geom) if geojson_geom else []
        if coords:
            lons = [p[0] for p in coords]
            lats = [p[1] for p in coords]
            lon_min, lon_max = min(lons), max(lons)
            lat_min, lat_max = min(lats), max(lats)
            c_lon, c_lat = compute_antimeridian_safe_centroid(lons, lats)
            valid = (
                all(math.isfinite(v) for v in (lon_min, lon_max, lat_min, lat_max))
                and (-180.0 <= lon_min <= lon_max <= 180.0)
                and (-90.0 <= lat_min <= lat_max <= 90.0)
            )
        else:
            gtype = ""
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

    out_df = pd.DataFrame(rows, columns=list(GEOJSON_FEATURES_COLUMNS))
    if total_repaired > 0:
        out_df.attrs["repaired_invalid_geometries"] = total_repaired
    if total_unrepairable > 0:
        out_df.attrs["dropped_unrepairable_geometries"] = total_unrepairable
    if truncation_gap is not None:
        out_df.attrs["source_gaps"] = [truncation_gap]
        out_df.attrs["exceeded_transfer_limit"] = True
    return out_df


def _dedup_table_columns(raw_cols: Sequence[Any]) -> list[str]:
    used: set[str] = set()
    out: list[str] = []
    for idx, col in enumerate(raw_cols):
        base = normalize_col_name(str(col)) or f"col_{idx}"
        cand = base
        if cand in used:
            n = 2
            while f"{base}_{n}" in used:
                n += 1
            cand = f"{base}_{n}"
        used.add(cand)
        out.append(cand)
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


def _maybe_parse_json_cell(val: Any) -> Any:
    """Decode JSON-encoded dict/list string values cleanly, leaving other values unchanged."""
    if not isinstance(val, str):
        return val
    stripped = val.strip()
    if len(stripped) < 2 or stripped[0] not in ("{", "["):
        return val
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return val


def _unwrap_nested_dict_to_rows(
    val: dict[str, Any],
    *,
    drop_norm: frozenset[str],
    _depth: int,
) -> list[dict[str, Any]] | None:
    """Unwrap a nested dict that is a map-of-records, dict-of-lists, or wrapper dict."""
    if not val or _depth >= 4:
        return None
    # 1. Map-of-records: {"SITE_1": {"name": ...}, "SITE_2": {"name": ...}}
    dict_vals = [(k, v) for k, v in val.items() if isinstance(v, dict) and v]
    if len(dict_vals) >= 2 and (len(dict_vals) / max(len(val), 1)) >= 0.6:
        first_keys = set(dict_vals[0][1].keys())
        overlap = sum(1 for _, v in dict_vals[1:12] if set(v.keys()) & first_keys)
        if overlap >= max(1, min(len(dict_vals) - 1, 11) // 2):
            return _flatten_row_dicts(
                [{"_record_key": str(k), **v} for k, v in dict_vals],
                drop_norm=drop_norm,
            )

    # 2. Homogeneous dict-of-list[dict] partitions: {"Kent": [{...}], "Sussex": [{...}]}
    list_entries: list[tuple[str, list[dict[str, Any]]]] = []
    for k, v in val.items():
        if isinstance(v, list) and v:
            dict_items = [r for r in v if isinstance(r, dict)]
            if dict_items and len(dict_items) >= len(v) // 2:
                list_entries.append((str(k), dict_items))
    if len(list_entries) >= 2:
        ref_keys = set(list_entries[0][1][0].keys())
        compat = [
            entry
            for entry in list_entries
            if ref_keys
            and (
                len(ref_keys & set(entry[1][0].keys()))
                / max(len(ref_keys | set(entry[1][0].keys())), 1)
            )
            >= 0.5
        ]
        if len(compat) >= 2:
            merged: list[dict[str, Any]] = []
            for part_k, items in compat:
                for rec in _flatten_row_dicts(items, drop_norm=drop_norm):
                    merged.append(
                        {"_partition_key": part_k, **rec} if "_partition_key" not in rec else rec
                    )
            if len(merged) >= 2:
                return merged

    # 3. Recursive wrapper dict (e.g. {"meta": ..., "payload": {"history": [...]}})
    rec = _try_unwrap_singleton_row([val], drop_norm=drop_norm, _depth=_depth + 1)
    if rec is not None and len(rec[1]) >= 2:
        return rec[1]
    return None


def _try_unwrap_singleton_row(
    flat_rows: list[dict[str, Any]],
    *,
    drop_norm: frozenset[str],
    _depth: int,
) -> tuple[list[str], list[dict[str, Any]]] | None:
    """Unwrap a 1-row wrapper dict by selecting its largest nested relational child table.

    Evaluates ALL candidate nested ``list[dict]``, array-of-arrays, map-of-records ``dict``,
    nested wrapper ``dict``, and JSON-stringified collection keys in ``only_row`` (never
    short-circuiting on ``_TABULAR_WRAPPER_KEYS`` order) and breaks ties by
    ``_TABULAR_WRAPPER_KEYS`` rank, then dict order. Attaches scalar parent fields onto each
    child row (prefixing ``parent_`` on key collision). Leaves plain ``list[scalar]`` and
    unstructured scalar dicts untouched so oversized blobs still fail closed.
    """
    if len(flat_rows) != 1 or not isinstance(flat_rows[0], dict) or _depth >= 4:
        return None
    only_row = flat_rows[0]
    wrapper_rank_map = {k: idx for idx, k in enumerate(_TABULAR_WRAPPER_KEYS)}
    fallback_rank = len(_TABULAR_WRAPPER_KEYS)

    best_score: tuple[int, int, int] | None = None
    best_rows: list[dict[str, Any]] | None = None

    for ord_idx, (k, raw_val) in enumerate(only_row.items()):
        val = (
            _scrub_nested_drop_keys(_maybe_parse_json_cell(raw_val), drop_norm)
            if isinstance(raw_val, str)
            else raw_val
        )
        cand_rows: list[dict[str, Any]] | None = None

        if isinstance(val, list) and val:
            dict_items = [r for r in val if isinstance(r, dict)]
            if dict_items and len(dict_items) >= len(val) // 2:
                flat_cand = _flatten_row_dicts(dict_items, drop_norm=drop_norm)
                if len(flat_cand) == 1:
                    rec = _try_unwrap_singleton_row(
                        flat_cand, drop_norm=drop_norm, _depth=_depth + 1
                    )
                    if rec is not None:
                        cand_rows = rec[1]
                elif len(flat_cand) >= 2:
                    cand_rows = flat_cand
            elif (
                len(val) >= 3
                and all(isinstance(r, list) for r in val[: min(5, len(val))])
                and val[0]
                and all(isinstance(h, str) and h.strip() for h in val[0])
            ):
                headers = [str(h).strip() for h in val[0]]
                cand_rows = [
                    {
                        headers[i]: (row[i] if i < len(row) else "")
                        for i in range(len(headers))
                        if normalize_policy_col_name(headers[i]) not in drop_norm
                    }
                    for row in val[1:]
                    if isinstance(row, list)
                ]
        elif isinstance(val, dict) and val:
            cand_rows = _unwrap_nested_dict_to_rows(val, drop_norm=drop_norm, _depth=_depth)

        if cand_rows is None or len(cand_rows) < 2:
            continue
        rank = wrapper_rank_map.get(str(k), fallback_rank)
        score = (len(cand_rows), -rank, -ord_idx)
        if best_score is None or score > best_score:
            best_score = score
            best_rows = cand_rows

    if best_rows is None:
        return None

    parent_scalars = {
        k: v
        for k, v in only_row.items()
        if not isinstance(v, (dict, list))
        and not (isinstance(v, str) and v.lstrip().startswith(("{", "[")))
    }
    if not parent_scalars:
        cols = list(dict.fromkeys(k for r in best_rows for k in r))
        return cols, best_rows
    enriched: list[dict[str, Any]] = []
    for child in best_rows:
        merged = dict(child)
        for pk, pv in parent_scalars.items():
            dest_k = pk if pk not in merged else f"parent_{pk}"
            if dest_k not in merged:
                merged[dest_k] = pv
        enriched.append(merged)
    cols = list(dict.fromkeys(k for r in enriched for k in r))
    return cols, enriched


def _is_big_local_snapshot_dict(rec: dict[str, Any]) -> bool:
    """Return True when a dict matches a Big Local News election results snapshot."""
    if not isinstance(rec, dict) or not rec:
        return False
    low_map = {str(k).lower(): v for k, v in rec.items()}
    # Exclude standard Tally ENR FullDataFile payloads.
    if any(k in low_map for k in ("fulldatafile", "contestdata", "turnoutdata")):
        return False

    has_races = "races" in low_map
    has_measures = "ballot_measures" in low_map
    has_cands = "candidates" in low_map
    has_election = "election" in low_map
    has_scraped = "scraped_datetime" in low_map

    if has_measures:
        parsed_m = _maybe_parse_json_cell(low_map["ballot_measures"])
        if isinstance(parsed_m, list) and (not parsed_m or isinstance(parsed_m[0], dict)):
            return True
    if has_races:
        parsed_r = _maybe_parse_json_cell(low_map["races"])
        if isinstance(parsed_r, list) and parsed_r and isinstance(parsed_r[0], dict):
            if has_scraped or has_election or has_cands or isinstance(low_map["races"], str):
                return True
            r0 = parsed_r[0]
            if any(
                k in {str(rk).lower() for rk in r0}
                for k in ("race_name", "race_id", "ballot_measures", "precincts_reporting")
            ):
                return True
    if has_election and has_cands:
        parsed_e = _maybe_parse_json_cell(low_map["election"])
        parsed_c = _maybe_parse_json_cell(low_map["candidates"])
        if isinstance(parsed_e, dict) and isinstance(parsed_c, list):
            return True
    return False


def _is_big_local_election_results(obj: Any) -> bool:
    if isinstance(obj, dict):
        return _is_big_local_snapshot_dict(obj)
    if isinstance(obj, list) and obj:
        dict_items = [r for r in obj[:20] if isinstance(r, dict)]
        if dict_items and sum(1 for r in dict_items if _is_big_local_snapshot_dict(r)) >= max(
            1, len(dict_items) // 2
        ):
            return True
    return False


def _explode_big_local_records(
    snapshots: Sequence[dict[str, Any]],
    *,
    drop_norm: frozenset[str],
) -> list[dict[str, Any]]:
    """Explode Big Local News snapshot dicts into normalized race/candidate/measure rows."""
    out_rows: list[dict[str, Any]] = []
    nested_struct_keys = {"races", "candidates", "ballot_measures", "election"}

    for snap in snapshots:
        if not isinstance(snap, dict):
            continue
        clean_snap = _scrub_nested_drop_keys(snap, drop_norm)
        low_lookup = {str(k).lower(): v for k, v in clean_snap.items()}

        base_meta: dict[str, Any] = {}
        for k, v in clean_snap.items():
            kl = str(k).lower()
            if kl in nested_struct_keys:
                continue
            if not isinstance(v, (dict, list)):
                base_meta[k] = v

        # Flatten election metadata scalars with election_ prefix (avoiding election_election_*).
        el_raw = _scrub_nested_drop_keys(
            _maybe_parse_json_cell(low_lookup.get("election")), drop_norm
        )
        if isinstance(el_raw, dict):
            for ek, ev in el_raw.items():
                if isinstance(ev, (dict, list)):
                    continue
                ek_s = str(ek).strip()
                dest = ek_s if ek_s.lower().startswith("election_") else f"election_{ek_s}"
                stripped_ek = (
                    ek_s[len("election_") :] if ek_s.lower().startswith("election_") else ek_s
                )
                if (
                    normalize_policy_col_name(ek_s) not in drop_norm
                    and normalize_policy_col_name(dest) not in drop_norm
                    and normalize_policy_col_name(stripped_ek) not in drop_norm
                ):
                    base_meta.setdefault(dest, ev)

        def _extract_cand_fields(cand: dict[str, Any]) -> dict[str, Any]:
            first = str(_extract_dict_ci(cand, "first_name", "firstName") or "").strip()
            last = str(_extract_dict_ci(cand, "last_name", "lastName") or "").strip()
            cname = str(
                _extract_dict_ci(
                    cand, "candidate_name", "candidateName", "full_name", "fullName", "name"
                )
                or f"{first} {last}".strip()
            ).strip()
            row_part: dict[str, Any] = {
                "candidate_name": cname,
                "party": _extract_dict_ci(cand, "party", "party_name", "partyAbbr") or "",
                "votes": _extract_dict_ci(cand, "votes", "vote_count", "total_votes", "totalVotes"),
                "pct": _extract_dict_ci(
                    cand, "pct", "percent", "vote_pct", "votePct", "percentage"
                ),
            }
            for ck, cv in cand.items():
                if isinstance(cv, (dict, list)):
                    continue
                ckl = str(ck).lower()
                if ckl in (
                    "candidate_name",
                    "candidatename",
                    "full_name",
                    "fullname",
                    "name",
                    "party",
                    "party_name",
                    "partyabbr",
                    "votes",
                    "vote_count",
                    "total_votes",
                    "totalvotes",
                    "pct",
                    "percent",
                    "vote_pct",
                    "votepct",
                    "percentage",
                ):
                    continue
                row_part.setdefault(ck, cv)
            return row_part

        # 1. Explode races[].candidates[]
        races_val = _scrub_nested_drop_keys(
            _maybe_parse_json_cell(low_lookup.get("races")), drop_norm
        )
        if isinstance(races_val, list):
            for race in races_val:
                if not isinstance(race, dict):
                    continue
                race_meta: dict[str, Any] = dict(base_meta)
                race_meta["record_kind"] = "race_candidate"
                r_name = str(
                    _extract_dict_ci(race, "race_name", "raceName", "title", "name", "office") or ""
                ).strip()
                race_meta["race_name"] = r_name
                for rk, rv in race.items():
                    if str(rk).lower() in ("candidates", "choices", "options"):
                        continue
                    if not isinstance(rv, (dict, list)):
                        if str(rk).lower() in ("race_name", "racename"):
                            continue
                        if normalize_policy_col_name(str(rk)) in drop_norm:
                            continue
                        race_meta.setdefault(rk, rv)
                cands_raw = _scrub_nested_drop_keys(
                    _maybe_parse_json_cell(
                        _extract_dict_ci(race, "candidates", "choices", "options")
                    ),
                    drop_norm,
                )
                if isinstance(cands_raw, list) and cands_raw:
                    for cand in cands_raw:
                        if not isinstance(cand, dict):
                            continue
                        out_rows.append({**race_meta, **_extract_cand_fields(cand)})
                else:
                    out_rows.append(
                        {
                            **race_meta,
                            "candidate_name": "",
                            "party": "",
                            "votes": None,
                            "pct": None,
                        }
                    )

        # 2. Explode top-level candidates[]
        top_cands = _scrub_nested_drop_keys(
            _maybe_parse_json_cell(low_lookup.get("candidates")), drop_norm
        )
        if isinstance(top_cands, list):
            for cand in top_cands:
                if not isinstance(cand, dict):
                    continue
                row_d: dict[str, Any] = dict(base_meta)
                row_d["record_kind"] = "candidate"
                r_name = str(
                    _extract_dict_ci(cand, "race_name", "raceName", "office", "contest") or ""
                ).strip()
                row_d["race_name"] = r_name
                row_d.update(_extract_cand_fields(cand))
                out_rows.append(row_d)

        # 3. Explode ballot_measures[]
        measures_val = _scrub_nested_drop_keys(
            _maybe_parse_json_cell(low_lookup.get("ballot_measures")), drop_norm
        )
        if isinstance(measures_val, list):
            for meas in measures_val:
                if not isinstance(meas, dict):
                    continue
                m_meta: dict[str, Any] = dict(base_meta)
                m_meta["record_kind"] = "ballot_measure"
                m_name = str(
                    _extract_dict_ci(
                        meas, "measure_name", "measureName", "title", "name", "question"
                    )
                    or ""
                ).strip()
                m_meta["race_name"] = m_name
                m_meta["measure_name"] = m_name
                for mk, mv in meas.items():
                    mkl = str(mk).lower()
                    if mkl in (
                        "choices",
                        "options",
                        "candidates",
                        "yes_votes",
                        "no_votes",
                        "yes_pct",
                        "no_pct",
                    ):
                        continue
                    if not isinstance(mv, (dict, list)):
                        if normalize_policy_col_name(str(mk)) in drop_norm:
                            continue
                        m_meta.setdefault(mk, mv)
                m_choices = _scrub_nested_drop_keys(
                    _maybe_parse_json_cell(
                        _extract_dict_ci(meas, "choices", "options", "candidates")
                    ),
                    drop_norm,
                )
                if isinstance(m_choices, list) and m_choices:
                    for ch in m_choices:
                        if not isinstance(ch, dict):
                            continue
                        out_rows.append({**m_meta, **_extract_cand_fields(ch)})
                else:
                    yv = _extract_dict_ci(meas, "yes_votes", "yesVotes")
                    nv = _extract_dict_ci(meas, "no_votes", "noVotes")
                    yp = _extract_dict_ci(meas, "yes_pct", "yesPct")
                    np_ = _extract_dict_ci(meas, "no_pct", "noPct")
                    if yv is not None or nv is not None:
                        if yv is not None:
                            out_rows.append(
                                {
                                    **m_meta,
                                    "candidate_name": "Yes",
                                    "party": "",
                                    "votes": yv,
                                    "pct": yp,
                                }
                            )
                        if nv is not None:
                            out_rows.append(
                                {
                                    **m_meta,
                                    "candidate_name": "No",
                                    "party": "",
                                    "votes": nv,
                                    "pct": np_,
                                }
                            )
                    else:
                        out_rows.append(
                            {
                                **m_meta,
                                "candidate_name": "",
                                "party": "",
                                "votes": _extract_dict_ci(meas, "votes", "total_votes"),
                                "pct": _extract_dict_ci(meas, "pct", "percent"),
                            }
                        )

    return out_rows


def explode_big_local_election_results(
    obj: bytes | str | dict[str, Any] | list[Any] | pd.DataFrame,
    *,
    source_r2_key: str = "",
    source_sha256: str = "",
    source_group: str = "big_local_election_results",
    source_trust: str = "civic_or_academic_reference",
    drop_cols: Sequence[str] = (),
) -> pd.DataFrame:
    """Explode Big Local News election-result snapshots into normalized relational rows.

    Accepts a single JSON snapshot dict, a list/JSONL of snapshot dicts, raw JSON bytes/str, or a
    tabular ``pd.DataFrame`` whose ``races``, ``candidates``, ``ballot_measures``, or ``election``
    columns hold nested JSON arrays/objects or JSON-encoded strings. Preserves ``scraped_datetime``,
    flattened ``election_*`` metadata, ``race_name``/``measure_name``, ``candidate_name``,
    ``party``, ``votes``, and ``pct``.
    """
    drop_norm = frozenset(normalize_policy_col_name(c) for c in drop_cols if str(c).strip())
    if isinstance(obj, pd.DataFrame):
        snapshots: list[dict[str, Any]] = obj.to_dict(orient="records")
    else:
        loaded = _load_json_payload(obj)
        if isinstance(loaded, dict):
            snapshots = [loaded]
        elif isinstance(loaded, list):
            snapshots = [r for r in loaded if isinstance(r, dict)]
        else:
            return pd.DataFrame()

    records = _explode_big_local_records(snapshots, drop_norm=drop_norm)
    if not records:
        return pd.DataFrame()

    raw_cols = [
        k
        for k in dict.fromkeys(k for r in records for k in r)
        if normalize_policy_col_name(k) not in drop_norm
    ]
    if not raw_cols:
        return pd.DataFrame()
    serialized_rows = [
        {col: _serialize_cell(rec.get(col), drop_norm) for col in raw_cols} for rec in records
    ]
    df = pd.DataFrame(serialized_rows, columns=raw_cols)
    df.columns = _dedup_table_columns(list(df.columns))
    if source_r2_key:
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
        df = pd.concat([df.reset_index(drop=True), prov], axis=1)
    return df


def _extract_tabular_records(
    obj: Any, *, drop_norm: frozenset[str], _depth: int = 0
) -> tuple[list[str], list[dict[str, Any]], bool]:
    """Extract ``(columns, rows, used_fallback)`` from Census, BEA, HUD, FVAP, TopoJSON, or JSON."""
    # 1. Census API / Wayback CDX array-of-arrays:
    #    [["NAME", "B01001_001E"], ["Alabama", "5024279"], ...] or headerless rows.
    if (
        isinstance(obj, list)
        and len(obj) >= 2
        and all(isinstance(r, list) for r in obj[: min(5, len(obj))])
        and obj[0]
        and all(not isinstance(c, (dict, list)) for c in obj[0])
        and any(c is not None and str(c).strip() for c in obj[0])
    ):
        from r2_silver_intake.intake.adapters.tabular import is_headerless_first_row

        all_nonempty_str_hdr = all(isinstance(h, str) and h.strip() for h in obj[0])
        headers = ["" if h is None else str(h).strip() for h in obj[0]]
        row1 = (
            ["" if c is None else str(c) for c in obj[1]]
            if len(obj) > 1 and isinstance(obj[1], list)
            else None
        )
        if not all_nonempty_str_hdr or is_headerless_first_row(headers, row1=row1):
            max_w = max((len(r) for r in obj if isinstance(r, list)), default=len(headers))
            headers = [f"col_{i}" for i in range(max_w)]
            data_rows = obj
        else:
            data_rows = obj[1:]
        rows: list[dict[str, Any]] = []
        for raw_row in data_rows:
            if not isinstance(raw_row, list):
                continue
            row_dict = {
                headers[i]: (raw_row[i] if i < len(raw_row) else "")
                for i in range(len(headers))
                if normalize_policy_col_name(headers[i]) not in drop_norm
            }
            rows.append(row_dict)
        kept_headers = [h for h in headers if normalize_policy_col_name(h) not in drop_norm]
        return kept_headers, rows, False

    # 2. Direct list of dicts
    if isinstance(obj, list):
        dict_rows = [r for r in obj if isinstance(r, dict)]
        if dict_rows:
            cleaned = _flatten_row_dicts(dict_rows, drop_norm=drop_norm)
            unwrapped = _try_unwrap_singleton_row(cleaned, drop_norm=drop_norm, _depth=_depth)
            if unwrapped is not None:
                return unwrapped[0], unwrapped[1], False
            cols = list(dict.fromkeys(k for r in cleaned for k in r))
            return cols, cleaned, False
        return [], [], False

    if not isinstance(obj, dict):
        return [], [], False

    cleaned_obj = _scrub_nested_drop_keys(obj, drop_norm)

    # 2b. TopoJSON Topology -> unpack objects/geometries as tabular rows (never 1-row wrapper).
    if cleaned_obj.get("type") == "Topology" and isinstance(cleaned_obj.get("objects"), dict):
        fc = topojson_to_geojson(cleaned_obj)
        topo_rows: list[dict[str, Any]] = []
        for feat in fc.get("features") or []:
            if not isinstance(feat, dict):
                continue
            props = dict(feat.get("properties") or {})
            if feat.get("id") is not None and "id" not in props:
                props["id"] = feat["id"]
            geom = feat.get("geometry")
            if isinstance(geom, dict) and geom:
                props["_geometry_type"] = str(geom.get("type") or "")
            topo_rows.append(props)
        if topo_rows:
            cols = list(dict.fromkeys(k for r in topo_rows for k in r))
            return cols, topo_rows, False

    # 3. BEA API JSON: {"BEAAPI": {"Results": {"Data"|"ParamValue": [...] | {...}}}}
    bea = cleaned_obj.get("BEAAPI")
    if isinstance(bea, dict):
        res = bea.get("Results")
        if isinstance(res, dict):
            for bea_key in ("Data", "ParamValue"):
                raw_bea = res.get(bea_key)
                if isinstance(raw_bea, dict):
                    raw_bea = [raw_bea]
                if isinstance(raw_bea, list):
                    dict_rows = [r for r in raw_bea if isinstance(r, dict)]
                    if dict_rows:
                        cols = list(dict.fromkeys(k for r in dict_rows for k in r))
                        return cols, dict_rows, False
        elif isinstance(res, list):
            bea_rows: list[dict[str, Any]] = []
            for block in res:
                if isinstance(block, dict):
                    for bea_key in ("Data", "ParamValue"):
                        raw_bea = block.get(bea_key)
                        if isinstance(raw_bea, dict):
                            raw_bea = [raw_bea]
                        if isinstance(raw_bea, list):
                            bea_rows.extend(r for r in raw_bea if isinstance(r, dict))
            if bea_rows:
                cols = list(dict.fromkeys(k for r in bea_rows for k in r))
                return cols, bea_rows, False

    # 4. Nested envelopes: HUD USPS crosswalk, FVAP reportsData.data, CKAN, Solr, etc.
    for outer_k, inner_k in (
        ("data", "results"),
        ("data", "records"),
        ("data", "items"),
        ("data", "rows"),
        ("reportsData", "data"),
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
                unwrapped = _try_unwrap_singleton_row(flat_rows, drop_norm=drop_norm, _depth=_depth)
                if unwrapped is not None:
                    return unwrapped[0], unwrapped[1], False
                cols = list(dict.fromkeys(k for r in flat_rows for k in r))
                return cols, flat_rows, False

    # 5. Dominant named list[dict] wrapper (incl. "history" for DE traffic)
    for key in _TABULAR_WRAPPER_KEYS:
        val = cleaned_obj.get(key)
        if isinstance(val, list) and val and isinstance(val[0], dict):
            dict_rows = [r for r in val if isinstance(r, dict)]
            flat_rows = _flatten_row_dicts(dict_rows, drop_norm=drop_norm)
            unwrapped = _try_unwrap_singleton_row(flat_rows, drop_norm=drop_norm, _depth=_depth)
            if unwrapped is not None:
                return unwrapped[0], unwrapped[1], False
            cols = list(dict.fromkeys(k for r in flat_rows for k in r))
            return cols, flat_rows, False

    # 5b. Concatenate homogeneous multi-state / partitioned dicts of list[dict]
    # (groups ALL compatible entries by schema Jaccard >= 0.5 and picks the largest group,
    # never anchoring only on list_entries[0]).
    list_entries: list[tuple[str, list[dict[str, Any]]]] = []
    for k, val in cleaned_obj.items():
        if isinstance(val, list) and val:
            cand = [r for r in val if isinstance(r, dict)]
            if cand and len(cand) >= len(val) // 2:
                list_entries.append((str(k), cand))
    if len(list_entries) >= 2:
        groups: list[tuple[set[str], list[tuple[str, list[dict[str, Any]]]]]] = []
        for entry in list_entries:
            ekeys = set(entry[1][0].keys())
            if not ekeys:
                continue
            placed = False
            for ref_keys, grp in groups:
                jacc = len(ref_keys & ekeys) / max(len(ref_keys | ekeys), 1)
                if jacc >= 0.5:
                    grp.append(entry)
                    placed = True
                    break
            if not placed:
                groups.append((ekeys, [entry]))
        best_grp = max(
            (grp for _, grp in groups),
            key=lambda g: (len(g), sum(len(r) for _, r in g)),
            default=[],
        )
        if len(best_grp) >= 2:
            merged_rows: list[dict[str, Any]] = []
            for part_k, rows_l in best_grp:
                for rec in _flatten_row_dicts(rows_l, drop_norm=drop_norm):
                    if "_partition_key" not in rec:
                        merged_rows.append({"_partition_key": part_k, **rec})
                    else:
                        merged_rows.append(rec)
            cols = list(dict.fromkeys(k for r in merged_rows for k in r))
            return cols, merged_rows, False

    # 5c. Dict-of-envelopes unwinding (e.g. OpenStates {"states": {"Arizona": {"results": [...]}}})
    # Groups compatible envelopes by schema Jaccard >= 0.5 (matching 5b).
    for outer_k, outer_v in cleaned_obj.items():
        if not isinstance(outer_v, dict) or len(outer_v) < 2:
            continue
        env_entries: list[tuple[str, list[dict[str, Any]]]] = []
        for part_k, env_v in outer_v.items():
            if not isinstance(env_v, dict):
                continue
            inner_list: list[dict[str, Any]] | None = None
            for ik in ("results", "data", "items", "records", "rows", "bills", "entries"):
                cand_l = env_v.get(ik)
                if isinstance(cand_l, list) and cand_l:
                    dict_l = [r for r in cand_l if isinstance(r, dict)]
                    if dict_l and len(dict_l) >= len(cand_l) // 2:
                        inner_list = dict_l
                        break
            if inner_list is not None:
                env_entries.append((str(part_k), inner_list))
        if len(env_entries) < 2:
            continue
        env_groups: list[tuple[set[str], list[tuple[str, list[dict[str, Any]]]]]] = []
        for entry in env_entries:
            ekeys = set(entry[1][0].keys())
            if not ekeys:
                continue
            placed = False
            for ref_keys, grp in env_groups:
                jacc = len(ref_keys & ekeys) / max(len(ref_keys | ekeys), 1)
                if jacc >= 0.5:
                    grp.append(entry)
                    placed = True
                    break
            if not placed:
                env_groups.append((ekeys, [entry]))
        best_env_grp = max(
            (grp for _, grp in env_groups),
            key=lambda g: (len(g), sum(len(r) for _, r in g)),
            default=[],
        )
        if len(best_env_grp) >= 2:
            env_rows: list[dict[str, Any]] = []
            for part_k, inner_list in best_env_grp:
                for rec in _flatten_row_dicts(inner_list, drop_norm=drop_norm):
                    if "_partition_key" not in rec:
                        env_rows.append({"_partition_key": part_k, **rec})
                    else:
                        env_rows.append(rec)
            _ = outer_k
            cols = list(dict.fromkeys(k for r in env_rows for k in r))
            return cols, env_rows, False

    # 6. Largest arbitrary top-level list[dict]
    best_list: list[dict[str, Any]] = []
    for val in cleaned_obj.values():
        if isinstance(val, list) and len(val) > len(best_list):
            cand = [r for r in val if isinstance(r, dict)]
            if cand and len(cand) >= len(val) // 2 and len(cand) > len(best_list):
                best_list = cand
    if best_list:
        flat_rows = _flatten_row_dicts(best_list, drop_norm=drop_norm)
        unwrapped = _try_unwrap_singleton_row(flat_rows, drop_norm=drop_norm, _depth=_depth)
        if unwrapped is not None:
            return unwrapped[0], unwrapped[1], False
        cols = list(dict.fromkeys(k for r in flat_rows for k in r))
        return cols, flat_rows, False

    # 7. Map-of-records dict (e.g. {"006": {"area": "4G", ...}, "007": {...}})
    dict_vals = [(k, v) for k, v in cleaned_obj.items() if isinstance(v, dict) and v]
    if len(dict_vals) >= 2 and (len(dict_vals) / max(len(cleaned_obj), 1)) >= 0.8:
        first_keys = set(dict_vals[0][1].keys())
        overlap = sum(1 for _, v in dict_vals[1:10] if set(v.keys()) & first_keys)
        if overlap >= max(1, min(len(dict_vals) - 1, 9) // 2):
            map_rows = [{"_record_key": str(k), **v} for k, v in dict_vals]
            cols = list(dict.fromkeys(k for r in map_rows for k in r))
            return cols, map_rows, False

    # 8. Recursive singleton-dict unwrapping before 1-row fallback (handles nested map-of-records
    # and deeply nested wrapper dicts such as de_totalv, suffolk_ny, vt_sos_vcgi, tn_shelby).
    if cleaned_obj:
        unwrapped = _try_unwrap_singleton_row([cleaned_obj], drop_norm=drop_norm, _depth=_depth)
        if unwrapped is not None:
            return unwrapped[0], unwrapped[1], False
        return list(cleaned_obj.keys()), [cleaned_obj], True
    return [], [], False


def parse_structured_json_table(
    raw: bytes | str | dict[str, Any] | list[Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_group: str = "",
    source_trust: str = "official_or_primary",
    drop_cols: Sequence[str] = (),
    reject_oversized_single_row_bytes: int | None = MAX_SINGLE_ROW_JSON_CELL_BYTES,
) -> pd.DataFrame:
    """Parse JSONL, Census, BEA, HUD, FVAP, TopoJSON, Socrata, OpenStates, or generic JSON."""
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

    if _is_big_local_election_results(obj):
        snaps = [obj] if isinstance(obj, dict) else [r for r in obj if isinstance(r, dict)]
        records = _explode_big_local_records(snaps, drop_norm=drop_norm)
        raw_cols = (
            [
                k
                for k in dict.fromkeys(k for r in records for k in r)
                if normalize_policy_col_name(k) not in drop_norm
            ]
            if records
            else []
        )
    else:
        raw_cols, records, _ = _extract_tabular_records(obj, drop_norm=drop_norm)
        if drop_norm and raw_cols:
            raw_cols = [k for k in raw_cols if normalize_policy_col_name(k) not in drop_norm]
    if not records or not raw_cols:
        return pd.DataFrame()

    serialized_rows = [
        {col: _serialize_cell(rec.get(col), drop_norm) for col in raw_cols} for rec in records
    ]
    if (
        len(serialized_rows) == 1
        and reject_oversized_single_row_bytes is not None
        and reject_oversized_single_row_bytes > 0
    ):
        for col, cell_val in serialized_rows[0].items():
            rec_val = records[0].get(col)
            if isinstance(rec_val, (dict, list)):
                byte_len = len(cell_val.encode("utf-8"))
                if byte_len > reject_oversized_single_row_bytes:
                    raise ValueError(
                        f"oversized_single_row_json_blob:col={col}:bytes={byte_len}"
                        f">{reject_oversized_single_row_bytes}:{source_r2_key}"
                    )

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
    out_df = pd.concat([df.reset_index(drop=True), prov], axis=1)
    truncation_gap = detect_arcgis_truncation(
        obj, source_r2_key=source_r2_key, feature_count=len(out_df)
    )
    if truncation_gap is not None:
        out_df.attrs["source_gaps"] = [truncation_gap]
        out_df.attrs["exceeded_transfer_limit"] = True
    return out_df


def _is_arcgis_service_catalog(obj: Any) -> bool:
    """Return True for ArcGIS/OGC Feature or Map Service URL catalog metadata JSON."""
    if isinstance(obj, dict):
        if isinstance(obj.get("features"), list) and obj["features"]:
            return False
        obj_type = str(obj.get("type") or "").strip().lower()
        if obj_type in _ARCGIS_SERVICE_TYPES and obj.get("url"):
            return True
        services = obj.get("services")
        if isinstance(services, list) and services:
            svc_hits = sum(
                1
                for item in services[:20]
                if isinstance(item, dict)
                and (
                    str(item.get("type") or "").strip().lower() in _ARCGIS_SERVICE_TYPES
                    or (isinstance(item.get("url"), str) and "service" in item["url"].lower())
                )
            )
            if svc_hits > 0:
                return True
        if (
            ("serviceDescription" in obj or "capabilities" in obj)
            and isinstance(obj.get("layers"), list)
            and "features" not in obj
        ):
            return True
        return False
    if isinstance(obj, list) and obj:
        dict_items = [it for it in obj[:20] if isinstance(it, dict)]
        if dict_items and all(
            str(it.get("type") or "").strip().lower() in _ARCGIS_SERVICE_TYPES
            and isinstance(it.get("url"), str)
            and "geometry" not in it
            for it in dict_items
        ):
            return True
    return False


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

    if _is_arcgis_service_catalog(obj) or _is_enr_config_metadata(obj):
        return "control_metadata"

    if _is_big_local_election_results(obj):
        return "tabular"

    if _looks_like_vt_electionresults(obj, source_r2_key=r2_key):
        return "tally_enr"

    if isinstance(obj, dict):
        if obj.get("type") == "FeatureCollection" and isinstance(obj.get("features"), list):
            return "esri_gis"
        nested_fc, _ = _extract_nested_area_feature_collection(obj)
        if nested_fc is not None:
            return "esri_gis"
        if obj.get("type") == "Topology" and isinstance(obj.get("objects"), dict):
            return "esri_gis"
        feats = obj.get("features")
        if isinstance(feats, list) and feats:
            if any(
                isinstance(f, dict) and isinstance(f.get("geometry"), dict) and bool(f["geometry"])
                for f in feats[:25]
            ):
                return "esri_gis"
        # EnhancedVoting export.json (results.ballotItems)
        if is_enhancedvoting_payload(obj):
            return "tally_enr"
        # Tally / Clarity / CA SOS / VT ElectionResults ENR checks
        root = obj
        for wrap in ("FullDataFile", "ElectionResults", "ElectionResult"):
            if isinstance(root.get(wrap), dict):
                root = root[wrap]
                break
        if any(
            k in root
            for k in ("ContestData", "ElectionData", "TurnoutData", "CountyData", "CountyResults")
        ):
            if (
                _extract_dict_ci(
                    root,
                    "ContestData",
                    "Contests",
                    "Races",
                    "Offices",
                    "CountyData",
                    "CountyResults",
                )
                is not None
            ):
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
    """Collect the union of property/attribute keys across GeoJSON/TopoJSON/Esri/Socrata GIS."""
    obj = _load_json_payload(raw)
    nested_fc, nested_meta = _extract_nested_area_feature_collection(obj)
    extra_keys: set[str] = set()
    if nested_fc is not None:
        extra_keys.update(str(k) for k in nested_meta)
        obj = nested_fc
    elif (
        isinstance(obj, dict)
        and obj.get("type") == "Topology"
        and isinstance(obj.get("objects"), dict)
    ):
        obj = topojson_to_geojson(obj)
    keys: set[str] = set(extra_keys)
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
    "ELECTION_RESULTS_ARROW_SCHEMA",
    "GEOJSON_CANONICAL_ARROW_SCHEMA",
    "GEOJSON_CANONICAL_COLUMNS",
    "MAX_SINGLE_ROW_JSON_CELL_BYTES",
    "classify_json_payload",
    "detect_arcgis_truncation",
    "explode_big_local_election_results",
    "extract_json_property_keys",
    "is_control_metadata_json",
    "is_enhancedvoting_payload",
    "parse_esri_json_to_geojson_df",
    "parse_structured_json_table",
    "parse_tally_enr_json",
    "parse_vt_electionresults_json",
    "topojson_to_geojson",
]
