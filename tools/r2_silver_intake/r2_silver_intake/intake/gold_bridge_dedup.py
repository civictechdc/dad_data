"""Partial-coverage detection, residual reporting modes, and 2-stage CVR deduplication.

Enforces fail-closed oracle quarantine gates and ``overrides.json`` ``superseded_skip`` rules
offline with zero R2 network calls.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
import re
from typing import Any

from r2_silver_intake.intake.gold_bridge_cycle import is_multi_year_cvr_bundle
from r2_silver_intake.intake.gold_bridge_geo import (
    SilverGeoResolution,
    _cycle_subkey,
    resolve_silver_geo,
)
from r2_silver_intake.intake.gold_bridge_trust import _normalize_path_text, infer_source_trust
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MIRROR_INNER_DUPLICATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    _get_default_overrides,
    lookup_known_mirror_entry,
    lookup_mirror_quarantine_or_remap,
    strip_part_suffix,
)
from r2_silver_intake.intake.overrides import IntakeOverride, match_intake_override

_PARTIAL_MARKER_RE = re.compile(r"(?:^|[^a-z0-9])partial(?:[^a-z0-9]|$)", re.IGNORECASE)
_PART_NUM_RE = re.compile(
    r"(?:[_-](?i:part)[_-]?|(?<![A-Za-z0-9])(?i:part)[_-]?|(?<=[A-Za-z0-9])Part[_-]?)(\d+)(?![0-9])"
)
_DALLAS_2024_PART_RE = re.compile(r"dallas.*2024", re.IGNORECASE)
_ALLEGHENY_CONTEST_RE = re.compile(r"(alleghenycvr[a-z0-9]+)", re.IGNORECASE)
_MI_CONTEST_RE = re.compile(
    r"__cvr(hr\d+|presidential|president|senate|governor|"
    r"attorney[a-z]*|secretary[a-z]*|congress[a-z]*|staterep[a-z0-9]*|house[a-z0-9]*)"
    r"(?:\.|$|_)",
    re.IGNORECASE,
)
_BALLOT_REVIEW_RE = re.compile(
    r"(?:ballot[_\s-]*review|(?<![a-z0-9])br(?:[_-]br)?(?![a-z0-9]))",
    re.IGNORECASE,
)
_EXPLICIT_STATEWIDE_RE = re.compile(
    r"(?:^|[_-])(?:statewide|rest[_\s-]*of)(?:[_-]|$)|^all(?:[_-]|$)",
    re.IGNORECASE,
)
_DASH_SHARD_RE = re.compile(
    r"_-_\s*(\d+)(?:(?:\.(?:csv|xlsx|xls|zip|tar|json|jsonl|gz))+)?$",
    re.IGNORECASE,
)
_DASH_SHARD_MID_RE = re.compile(r"_-_(\d+)_-_", re.IGNORECASE)
_BR_SHARD_RE = re.compile(r"ballot[-_]?review[-_]?(\d+)(?:[_.-]|$)", re.IGNORECASE)
_NAMED_SHARD_RE = re.compile(
    r"(?:(?:^|[_-])(?:page|sheet|batch)[-_]?|cg)(\d+)(?:[_.-]|$)",
    re.IGNORECASE,
)
_CVR_NUM_SHARD_RE = re.compile(r"(?:cvr|nov\d{4}|primary)[-_](\d{1,2})(?:[_.-]|$)", re.IGNORECASE)
_EXPORT_SHARD_END_RE = re.compile(
    r"export[-_]?(\d{1,4})(?:(?:\.(?:csv|xlsx|xls|zip|tar|json|jsonl|gz))+)?$",
    re.IGNORECASE,
)
_EXPORT_SHARD_MID_RE = re.compile(r"(?:^|[_-])export_(\d{1,4})_", re.IGNORECASE)
_EXT_STRIP_RE = re.compile(r"(?:\.(?:csv|xlsx|xls|zip|tar|json|jsonl|gz))+$", re.IGNORECASE)
_NORM_CVR_GZ_RE = re.compile(r"__cvr\.csv\.gz$", re.IGNORECASE)

_CANDIDATE_ONLY_FORMATS: frozenset[str] = frozenset(
    {
        "dominion_csv_4row",
        "dominion_xlsx_4row",
        "clearballot_csv",
        "clearballot_2row_csv",
        "civera_graphql_jsonl",
    }
)
VALID_RESIDUAL_MODES: frozenset[str] = frozenset(
    {
        "separable_explicit",
        "combined_residual_only",
        "candidate_selections_only",
    }
)
_TRUST_RANK: dict[str, int] = {
    "official_or_primary": 3,
    "civic_or_academic_reference": 2,
    "unverified_third_party_mirror": 1,
}
_RESIDUAL_RANK: dict[str, int] = {
    "separable_explicit": 3,
    "combined_residual_only": 2,
    "candidate_selections_only": 1,
}
_LINKABLE_EXCLUSION_REASONS: frozenset[str] = frozenset(
    {
        "known_mirror_inner_duplicate",
        "known_mirror_duplicate",
        "known_mislabeled_quarantine",
        "override_superseded_skip",
    }
)


def _logical_part_leaf(norm_key: str) -> str:
    leaf_raw = norm_key.rsplit("/", 1)[-1]
    stripped = strip_part_suffix(leaf_raw)
    if stripped != leaf_raw and _PART_NUM_RE.search(_EXT_STRIP_RE.sub("", stripped)):
        return stripped
    return leaf_raw


def _part_series_key(r2_key: str) -> tuple[str, str] | None:
    norm = _normalize_path_text(r2_key)
    folder = norm.rpartition("/")[0]
    stem_raw = _EXT_STRIP_RE.sub("", _logical_part_leaf(norm))
    if not _PART_NUM_RE.search(stem_raw):
        return None
    return (folder.lower(), _PART_NUM_RE.sub("<part>", stem_raw).lower())


def is_partial_cvr_coverage(
    source_r2_key: str,
    *,
    extra_keys: Sequence[str] = (),
) -> tuple[bool, str]:
    """Flag partial CVR exports and incomplete same-series multi-shard sets."""
    norm_key = _normalize_path_text(source_r2_key)
    my_folder = norm_key.rpartition("/")[0].lower()
    leaf_raw = _logical_part_leaf(norm_key)
    all_keys = [norm_key, *(_normalize_path_text(k) for k in extra_keys if k)]

    if _PARTIAL_MARKER_RE.search(leaf_raw):
        return True, "filename_partial_marker"

    m_part = _PART_NUM_RE.search(leaf_raw)
    my_series = _part_series_key(norm_key)

    if _DALLAS_2024_PART_RE.search(norm_key) and (
        "h1_promoted" in norm_key.lower() or m_part is not None
    ):
        has_part1 = any(
            (m := _PART_NUM_RE.search(_logical_part_leaf(k))) is not None
            and int(m.group(1)) == 1
            and _DALLAS_2024_PART_RE.search(k)
            and (
                _part_series_key(k) == my_series
                if my_series is not None
                else k.rpartition("/")[0].lower() == my_folder
            )
            for k in all_keys
        )
        if not has_part1:
            return True, "dallas_tx_2024g_missing_part1"

    if m_part and int(m_part.group(1)) >= 2:
        has_first = any(
            _part_series_key(k) == my_series
            and (m := _PART_NUM_RE.search(_logical_part_leaf(k))) is not None
            and int(m.group(1)) == 1
            for k in all_keys
        )
        if not has_first:
            return True, "missing_first_shard"

    m_dash = _DASH_SHARD_RE.search(leaf_raw)
    if (
        m_dash
        and int(m_dash.group(1)) >= 2
        and (extra_keys or _DALLAS_2024_PART_RE.search(norm_key))
    ):
        base_stem = leaf_raw.lower()[: m_dash.start()].strip()
        same_folder = [k for k in all_keys if k.rpartition("/")[0].lower() == my_folder]
        has_first_dash = any(
            (mk := _DASH_SHARD_RE.search(k.rsplit("/", 1)[-1])) is not None
            and k.rsplit("/", 1)[-1].lower()[: mk.start()].strip() == base_stem
            and int(mk.group(1)) == 1
            for k in same_folder
        )
        has_unsharded = any(
            _EXT_STRIP_RE.sub("", k.rsplit("/", 1)[-1].lower()).strip() == base_stem
            for k in same_folder
        )
        if not has_first_dash and not has_unsharded:
            if _DALLAS_2024_PART_RE.search(norm_key):
                return True, "dallas_tx_2024g_missing_part1"
            return True, "missing_first_shard"

    return False, ""


def classify_residual_reporting_mode(
    vendor_format: str,
    source_r2_key: str = "",
    *,
    undervotes: int = 0,
    overvotes: int = 0,
    total_votes: int = 0,
    combined_residual_votes: int = 0,
) -> str:
    """Classify how a CVR export reports blank/overvote ballots (never fabricate 0.0%)."""
    vfmt = (vendor_format or "").strip().lower()
    low_key = _normalize_path_text(source_r2_key).lower()

    if vfmt in _CANDIDATE_ONLY_FORMATS:
        return "candidate_selections_only"
    if vfmt == "ess_cvr_csv" and "allegheny" in low_key:
        return "candidate_selections_only"
    if undervotes == 0 and overvotes == 0 and combined_residual_votes == 0 and total_votes >= 1000:
        return "candidate_selections_only"
    if combined_residual_votes > 0 and undervotes == 0 and overvotes == 0:
        return "combined_residual_only"
    return "separable_explicit"


def _trust_lane_for(source_trust: str) -> str:
    if source_trust == "official_or_primary":
        return "official"
    if source_trust == "civic_or_academic_reference":
        return "civic_reference"
    return "third_party_mirror"


def _effective_contest_scope(entry_scope: str, source_r2_key: str) -> str:
    scope = (entry_scope or "").strip().lower()
    if scope:
        return scope
    norm_key = _normalize_path_text(source_r2_key)
    low_key = norm_key.lower()
    leaf = norm_key.rsplit("/", 1)[-1]
    if _BALLOT_REVIEW_RE.search(leaf):
        return "ballot_review"
    if re.search(r"ballot[_\s-]*table", leaf, re.I):
        return "ballot_table"
    if re.search(r"batch[_\s-]*report", leaf, re.I):
        return "batch_report"
    if re.search(r"enr[_\s-]*precinct", leaf, re.I):
        return "enr_precinct"
    if re.search(r"(?:^|[_-])recount(?:[_.-]|$)", leaf, re.I):
        return "recount"
    if "minneapolis_official_cvr/" in low_key:
        stem = _EXT_STRIP_RE.sub("", leaf).lower()
        stem = re.sub(r"^20\d{2}[-_]+", "", stem)
        stem = re.sub(r"[-_\s]+", "-", stem).strip("-")
        if stem:
            return f"mpls:{stem}"
    m_all = _ALLEGHENY_CONTEST_RE.search(leaf)
    if m_all:
        return m_all.group(1).lower()
    if "/mi/" in low_key:
        m_mi = _MI_CONTEST_RE.search(leaf)
        if m_mi:
            return f"mi_contest:{m_mi.group(1).lower()}"
    return "all"


def _is_explicit_statewide_key(source_r2_key: str, geo: SilverGeoResolution) -> bool:
    if geo.geo_code == "11001":
        return True
    leaf = _normalize_path_text(source_r2_key).rsplit("/", 1)[-1]
    leaf_stem = _EXT_STRIP_RE.sub("", leaf)
    return bool(_EXPLICIT_STATEWIDE_RE.search(leaf_stem))


def _split_guard_token(
    source_r2_key: str,
    *,
    dash_shard_bases: frozenset[tuple[str, str]] = frozenset(),
) -> str:
    """Prevent merging complementary ballot-mode or multi-part shards in dedup."""
    norm_key = _normalize_path_text(source_r2_key)
    folder, _, leaf_raw = norm_key.rpartition("/")
    leaf = leaf_raw.lower()
    m_of = re.search(r"(\d+[-_]of[-_]\d+)", leaf)
    if m_of:
        return f"part:{m_of.group(1).replace('-', '_')}"
    m_p = _PART_NUM_RE.search(leaf_raw)
    if m_p:
        return f"shard:{int(m_p.group(1))}"
    m_ds = _DASH_SHARD_RE.search(leaf)
    if m_ds:
        return f"dash_shard:{int(m_ds.group(1))}"
    m_dsm = _DASH_SHARD_MID_RE.search(leaf)
    if m_dsm:
        return f"dash_shard:{int(m_dsm.group(1))}"
    leaf_stem = _EXT_STRIP_RE.sub("", leaf)
    if (folder.lower(), leaf_stem) in dash_shard_bases:
        return "dash_shard:0"
    m_br = _BR_SHARD_RE.search(leaf)
    if m_br:
        return f"br_shard:{int(m_br.group(1))}"
    m_ns = _NAMED_SHARD_RE.search(leaf)
    if m_ns:
        return f"page_shard:{int(m_ns.group(1))}"
    m_ex = _EXPORT_SHARD_END_RE.search(leaf)
    if m_ex:
        return f"export_shard:{int(m_ex.group(1))}"
    m_ex_mid = _EXPORT_SHARD_MID_RE.search(leaf)
    if m_ex_mid:
        return f"export_shard:{int(m_ex_mid.group(1))}"
    m_cn = _CVR_NUM_SHARD_RE.search(leaf)
    if m_cn:
        return f"num_shard:{int(m_cn.group(1))}"
    if "by_mail" in leaf or "by-mail" in leaf:
        return "mode:by_mail"
    if "in_person" in leaf or "in-person" in leaf:
        return "mode:in_person"
    if "e-day" in leaf or "eday" in leaf or "election_day" in leaf or "election-day" in leaf:
        return "mode:eday"
    if "mail-in" in leaf or "mail_in" in leaf or "absentee" in leaf or "provisional" in leaf:
        return "mode:non_eday"
    return ""


def _resolve_quarantine_reason(
    r2_key: str,
    *,
    overrides: Sequence[IntakeOverride] | None,
    active_overrides: Sequence[IntakeOverride],
) -> str:
    """Classify fail-closed oracle quarantine gates and ``superseded_skip`` overrides."""
    norm_key = _normalize_path_text(r2_key)
    if lookup_known_mirror_entry(norm_key, KNOWN_MIRROR_INNER_DUPLICATES) is not None:
        return "known_mirror_inner_duplicate"

    dup_key = lookup_known_mirror_entry(norm_key, KNOWN_DUPLICATE_MIRROR_KEYS)
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(norm_key, overrides=overrides)
    if q_entry is not None and remap_dir is None:
        q_code, q_action = q_entry[0], q_entry[1]
        if (
            q_code in ("PII_REVIEW_REQUIRED", "OCR_REQUIRED")
            or lookup_known_mirror_entry(norm_key, KNOWN_MANUAL_REVIEW_GATES) is not None
        ):
            return f"oracle_manual_review_gate:{q_action}"
        if q_code == "ENCRYPTED_ARCHIVE":
            return "oracle_encrypted_archive"
        if q_code == "OPAQUE_UUID_ENR":
            return "oracle_opaque_uuid_enr"

    if dup_key is not None:
        return "known_mirror_duplicate"

    ov = match_intake_override(norm_key, active_overrides)
    if ov is None:
        base_key = strip_part_suffix(norm_key)
        if base_key != norm_key:
            ov = match_intake_override(base_key, active_overrides)
    if ov is not None and ov.format == "superseded_skip":
        return "override_superseded_skip"

    if q_entry is not None and remap_dir is None:
        q_code, q_action = q_entry[0], q_entry[1]
        if q_code.startswith("DUPLICATE"):
            return "known_mirror_duplicate"
        if (
            q_code.startswith("MISLABELED")
            and lookup_known_mirror_entry(norm_key, KNOWN_MISLABELED_MIRROR_KEYS) is not None
        ):
            return "known_mislabeled_quarantine"
        return f"oracle_quarantine:{q_action}"

    return ""


@dataclass(frozen=True)
class CvrKeyCandidate:
    """Input metadata for 2-stage CVR deduplication."""

    source_r2_key: str
    source_sha256: str = ""
    source_trust: str = ""
    source_group: str = ""
    vendor_format: str = ""
    row_count: int = 0
    total_votes: int = 0
    undervotes: int = 0
    overvotes: int = 0
    combined_residual_votes: int = 0
    election_label: str = ""
    jurisdiction_name: str = ""
    state_abbr: str = ""
    contest_scope: str = ""
    bundle_key: str = ""
    is_h1_promoted: bool = False


@dataclass(frozen=True)
class CvrDedupDecision:
    """Deterministic keep/exclude decision with provenance for one CVR key."""

    source_r2_key: str
    keep: bool
    exclusion_reason: str
    canonical_keeper_key: str
    source_trust: str
    trust_lane: str
    geo_code: str
    election_year: int | None
    election_type: str
    contest_scope: str
    residual_reporting_mode: str
    partial_cvr_coverage: bool
    partial_reason: str
    stage: str
    election_date: str = ""


def _coerce_candidate(item: Mapping[str, Any] | CvrKeyCandidate) -> CvrKeyCandidate:
    if isinstance(item, CvrKeyCandidate):
        return item
    return CvrKeyCandidate(
        source_r2_key=str(item.get("source_r2_key") or item.get("r2_key") or ""),
        source_sha256=str(item.get("source_sha256") or item.get("sha256") or ""),
        source_trust=str(item.get("source_trust") or ""),
        source_group=str(item.get("source_group") or ""),
        vendor_format=str(item.get("vendor_format") or ""),
        row_count=int(item.get("row_count") or 0),
        total_votes=int(item.get("total_votes") or 0),
        undervotes=int(item.get("undervotes") or 0),
        overvotes=int(item.get("overvotes") or 0),
        combined_residual_votes=int(item.get("combined_residual_votes") or 0),
        election_label=str(item.get("election_label") or ""),
        jurisdiction_name=str(item.get("jurisdiction_name") or ""),
        state_abbr=str(item.get("state_abbr") or ""),
        contest_scope=str(item.get("contest_scope") or ""),
        bundle_key=str(item.get("bundle_key") or item.get("silver_file") or ""),
        is_h1_promoted=bool(
            item.get("is_h1_promoted")
            or ("h1_promoted" in str(item.get("source_r2_key") or "").lower())
        ),
    )


def _find_unique_compatible_keeper(
    rec: dict[str, Any],
    keepers: Sequence[dict[str, Any]],
) -> str:
    """Link an undated duplicate/superseded exclusion to a unique compatible keeper."""
    q_reason = rec["quarantine_reason"]
    if (
        not rec["allow_geo_dedup"]
        or rec["split_guard"]
        or not (q_reason == "override_superseded_skip" or rec["is_norm_cvr_gz"])
    ):
        return ""
    geo: SilverGeoResolution = rec["geo"]
    if not geo.geo_code:
        return ""
    m_pre_bound = re.search(r"pre(20\d{2})(?:__|\b)", rec["norm_key"], re.I)
    max_year_excl = int(m_pre_bound.group(1)) if m_pre_bound else None
    matches: set[str] = set()
    for k in keepers:
        if k["lane"] != rec["lane"] or k["scope"] != rec["scope"] or k["split_guard"]:
            continue
        k_geo: SilverGeoResolution = k["geo"]
        if k_geo.geo_code != geo.geo_code:
            continue
        if geo.election_year is not None:
            if k_geo.election_year != geo.election_year:
                continue
        elif (
            max_year_excl is not None
            and k_geo.election_year is not None
            and k_geo.election_year >= max_year_excl
        ):
            continue
        if (
            geo.election_type != "unknown"
            and k_geo.election_type != "unknown"
            and k_geo.election_type != geo.election_type
        ):
            continue
        if geo.election_date and k_geo.election_date and k_geo.election_date != geo.election_date:
            continue
        if rec["cycle_sub"] and k["cycle_sub"] and k["cycle_sub"] != rec["cycle_sub"]:
            continue
        matches.add(k["cand"].source_r2_key)
    return next(iter(matches)) if len(matches) == 1 else ""


def select_canonical_cvr_keys(
    entries: Sequence[Mapping[str, Any] | CvrKeyCandidate],
    *,
    county_lookup: Mapping[tuple[str, str], str] | None = None,
    overrides: Sequence[IntakeOverride] | None = None,
    max_election_year: int | None = None,
) -> list[CvrDedupDecision]:
    """Run deterministic 2-stage CVR dedup (intra-bundle + cross-file by trust lane)."""
    candidates = [_coerce_candidate(e) for e in entries]
    if not candidates:
        return []
    active_overrides: Sequence[IntakeOverride] = (
        _get_default_overrides() if overrides is None else overrides
    )
    all_keys = [c.source_r2_key for c in candidates]
    dash_shard_base_set: set[tuple[str, str]] = set()
    for rk in all_keys:
        norm_rk = _normalize_path_text(rk)
        folder, _, leaf_raw = norm_rk.rpartition("/")
        leaf_low = leaf_raw.lower()
        m_ds = _DASH_SHARD_RE.search(leaf_low)
        if m_ds:
            base_stem = leaf_low[: m_ds.start()].strip()
            if base_stem:
                dash_shard_base_set.add((folder.lower(), base_stem))
    dash_shard_bases = frozenset(dash_shard_base_set)

    enriched: list[dict[str, Any]] = []
    for c in candidates:
        trust = infer_source_trust(
            c.source_r2_key,
            existing_trust=c.source_trust or None,
            source_group=c.source_group,
        )
        lane = _trust_lane_for(trust)
        geo = resolve_silver_geo(
            c.source_r2_key,
            election_label=c.election_label,
            jurisdiction_name=c.jurisdiction_name,
            state_abbr=c.state_abbr,
            county_lookup=county_lookup,
            overrides=overrides,
            max_election_year=max_election_year,
        )
        res_mode = classify_residual_reporting_mode(
            c.vendor_format,
            c.source_r2_key,
            undervotes=c.undervotes,
            overvotes=c.overvotes,
            total_votes=c.total_votes,
            combined_residual_votes=c.combined_residual_votes,
        )
        is_partial, partial_reason = is_partial_cvr_coverage(c.source_r2_key, extra_keys=all_keys)
        quarantine_reason = _resolve_quarantine_reason(
            c.source_r2_key,
            overrides=overrides,
            active_overrides=active_overrides,
        )
        if not quarantine_reason and is_multi_year_cvr_bundle(
            c.source_r2_key, max_election_year=max_election_year
        ):
            quarantine_reason = "multi_year_cvr_bundle"
        norm_rk = _normalize_path_text(c.source_r2_key)
        bundle = c.bundle_key.strip() or norm_rk.rsplit("/", 1)[0]
        scope = _effective_contest_scope(c.contest_scope, c.source_r2_key)
        split_guard = _split_guard_token(c.source_r2_key, dash_shard_bases=dash_shard_bases)
        allow_geo_dedup = geo.resolution_method != "state_fallback" or _is_explicit_statewide_key(
            c.source_r2_key, geo
        )
        cycle_sub = _cycle_subkey(c.source_r2_key, geo)
        enriched.append(
            {
                "cand": c,
                "norm_key": norm_rk,
                "trust": trust,
                "lane": lane,
                "geo": geo,
                "cycle_sub": cycle_sub,
                "res_mode": res_mode,
                "is_partial": is_partial,
                "partial_reason": partial_reason,
                "quarantine_reason": quarantine_reason,
                "bundle": bundle,
                "scope": scope,
                "split_guard": split_guard,
                "allow_geo_dedup": allow_geo_dedup,
                "is_norm_cvr_gz": bool(_NORM_CVR_GZ_RE.search(norm_rk)),
                "keep": True,
                "exclusion_reason": "",
                "keeper": c.source_r2_key,
                "stage": "kept",
            }
        )

    def _rank_key(rec: dict[str, Any]) -> tuple[Any, ...]:
        c: CvrKeyCandidate = rec["cand"]
        return (
            0 if rec["quarantine_reason"] else 1,
            0 if rec["is_partial"] else 1,
            _TRUST_RANK.get(rec["trust"], 0),
            0 if c.is_h1_promoted else 1,
            _RESIDUAL_RANK.get(rec["res_mode"], 0),
            1 if rec["is_norm_cvr_gz"] else 0,
            c.total_votes,
            c.row_count,
            tuple(-ord(ch) for ch in c.source_r2_key),
        )

    # Hard fail-closed quarantine for oracle gates, duplicates, mislabels, and superseded skips.
    for rec in enriched:
        if rec["quarantine_reason"]:
            rec["keep"] = False
            rec["exclusion_reason"] = rec["quarantine_reason"]
            rec["stage"] = "oracle_quarantine"

    # Stage 1: intra-bundle dedup (raw .xlsx/.csv/.zip + *__cvr.csv.gz OR exact SHA-256).
    stage1_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    stage1_sha_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    dated_by_bgs: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for rec in enriched:
        if not rec["keep"]:
            continue
        c = rec["cand"]
        if c.source_sha256.strip():
            sha_k = (rec["bundle"], c.source_sha256.strip().lower())
            stage1_sha_groups.setdefault(sha_k, []).append(rec)
        geo = rec["geo"]
        if (
            rec["allow_geo_dedup"]
            and geo.geo_code
            and geo.election_year is not None
            and not rec["split_guard"]
        ):
            gkey = (
                rec["bundle"],
                geo.geo_code,
                geo.election_year,
                geo.election_type,
                geo.election_date,
                rec["cycle_sub"],
                rec["scope"],
            )
            stage1_groups.setdefault(gkey, []).append(rec)
            dated_by_bgs.setdefault((rec["bundle"], geo.geo_code, rec["scope"]), []).append(rec)

    for grp in stage1_sha_groups.values():
        if len(grp) <= 1:
            continue
        winner = max(grp, key=_rank_key)
        for rec in grp:
            if rec is winner or not rec["keep"]:
                continue
            rec["keep"] = False
            rec["exclusion_reason"] = "dedup_stage1_intra_bundle"
            rec["keeper"] = winner["cand"].source_r2_key
            rec["stage"] = "stage1_intra_bundle"

    # Fold undated normalized *__cvr.csv.gz siblings into a uniquely matched dated Stage 1 group.
    for rec in enriched:
        if (
            not rec["keep"]
            or not rec["is_norm_cvr_gz"]
            or rec["split_guard"]
            or not rec["allow_geo_dedup"]
        ):
            continue
        geo = rec["geo"]
        if not geo.geo_code or geo.election_year is not None:
            continue
        siblings = [
            s
            for s in dated_by_bgs.get((rec["bundle"], geo.geo_code, rec["scope"]), [])
            if s["keep"]
        ]
        if not siblings:
            continue
        rec_et = geo.election_type
        m_pre_bound = re.search(r"pre(20\d{2})(?:__|\b)", rec["norm_key"], re.I)
        max_year_excl = int(m_pre_bound.group(1)) if m_pre_bound else None
        compat_sibs = [
            s
            for s in siblings
            if (
                max_year_excl is None
                or s["geo"].election_year is None
                or s["geo"].election_year < max_year_excl
            )
            and (
                rec_et == "unknown"
                or s["geo"].election_type == "unknown"
                or s["geo"].election_type == rec_et
            )
        ]
        if not compat_sibs:
            continue
        distinct_cycles = {
            (
                s["geo"].election_year,
                s["geo"].election_type,
                s["geo"].election_date,
                s["cycle_sub"],
            )
            for s in compat_sibs
        }
        target_cycle: tuple[int | None, str, str, str] | None = None
        if len(distinct_cycles) == 1:
            target_cycle = next(iter(distinct_cycles))
        else:
            c = rec["cand"]
            if c.row_count > 0 or c.total_votes > 0:
                vote_matches = [
                    s
                    for s in compat_sibs
                    if s["cand"].row_count == c.row_count and s["cand"].total_votes == c.total_votes
                ]
                match_cycles = {
                    (
                        s["geo"].election_year,
                        s["geo"].election_type,
                        s["geo"].election_date,
                        s["cycle_sub"],
                    )
                    for s in vote_matches
                }
                if len(match_cycles) == 1:
                    target_cycle = next(iter(match_cycles))
        if target_cycle is None:
            continue
        t_yr, t_et, t_edate, t_csub = target_cycle
        rec["geo"] = replace(
            geo,
            election_year=t_yr,
            election_type=t_et if t_et != "unknown" else rec_et,
            election_date=t_edate or geo.election_date,
        )
        rec["cycle_sub"] = t_csub
        gkey = (rec["bundle"], geo.geo_code, t_yr, t_et, t_edate, t_csub, rec["scope"])
        stage1_groups.setdefault(gkey, []).append(rec)

    for grp in stage1_groups.values():
        survivors = [r for r in grp if r["keep"]]
        if len(survivors) <= 1:
            continue
        has_norm_sibling = any(r["is_norm_cvr_gz"] for r in survivors)
        if not has_norm_sibling:
            exts = {r["norm_key"].rsplit("/", 1)[-1].lower().split(".", 1)[-1] for r in survivors}
            if len(exts) <= 1:
                continue
        winner = max(survivors, key=_rank_key)
        for rec in survivors:
            if rec is winner:
                continue
            rec["keep"] = False
            rec["exclusion_reason"] = "dedup_stage1_intra_bundle"
            rec["keeper"] = winner["cand"].source_r2_key
            rec["stage"] = "stage1_intra_bundle"

    # Stage 2: cross-file dedup strictly separated by trust_lane.
    stage2_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for rec in enriched:
        if not rec["keep"] or not rec["allow_geo_dedup"]:
            continue
        geo = rec["geo"]
        if not geo.geo_code or geo.election_year is None or rec["split_guard"]:
            continue
        gkey = (
            rec["lane"],
            geo.geo_code,
            geo.election_year,
            geo.election_type,
            geo.election_date,
            rec["cycle_sub"],
            rec["scope"],
        )
        stage2_groups.setdefault(gkey, []).append(rec)

    for grp in stage2_groups.values():
        if len(grp) <= 1:
            continue
        winner = max(grp, key=_rank_key)
        for rec in grp:
            if rec is winner:
                continue
            rec["keep"] = False
            rec["exclusion_reason"] = "dedup_stage2_cross_file"
            rec["keeper"] = winner["cand"].source_r2_key
            rec["stage"] = "stage2_cross_file"

    # Link only duplicate/mislabeled/superseded exclusions to a unique surviving group keeper.
    surviving = [rec for rec in enriched if rec["keep"]]
    keepers_by_group: dict[tuple[Any, ...], list[str]] = {}
    for rec in surviving:
        geo = rec["geo"]
        if not (rec["allow_geo_dedup"] and geo.geo_code and not rec["split_guard"]):
            continue
        gkey = (
            rec["lane"],
            geo.geo_code,
            geo.election_year,
            geo.election_type,
            geo.election_date,
            rec["cycle_sub"],
            rec["scope"],
        )
        keepers_by_group.setdefault(gkey, []).append(rec["cand"].source_r2_key)

    decisions: list[CvrDedupDecision] = []
    for rec in enriched:
        c, geo, keeper = rec["cand"], rec["geo"], rec["keeper"]
        if not rec["keep"] and keeper == c.source_r2_key:
            if rec["exclusion_reason"] in _LINKABLE_EXCLUSION_REASONS:
                keeper = ""
                if rec["allow_geo_dedup"] and geo.geo_code and not rec["split_guard"]:
                    gkey = (
                        rec["lane"],
                        geo.geo_code,
                        geo.election_year,
                        geo.election_type,
                        geo.election_date,
                        rec["cycle_sub"],
                        rec["scope"],
                    )
                    bucket = keepers_by_group.get(gkey, [])
                    keeper = bucket[0] if len(bucket) == 1 else ""
                if not keeper:
                    keeper = _find_unique_compatible_keeper(rec, surviving)
            else:
                keeper = ""
        decisions.append(
            CvrDedupDecision(
                source_r2_key=c.source_r2_key,
                keep=bool(rec["keep"]),
                exclusion_reason=rec["exclusion_reason"],
                canonical_keeper_key=keeper,
                source_trust=rec["trust"],
                trust_lane=rec["lane"],
                geo_code=geo.geo_code,
                election_year=geo.election_year,
                election_type=geo.election_type,
                contest_scope=rec["scope"],
                residual_reporting_mode=rec["res_mode"],
                partial_cvr_coverage=bool(rec["is_partial"]),
                partial_reason=rec["partial_reason"],
                stage=rec["stage"],
                election_date=geo.election_date,
            )
        )
    return decisions
