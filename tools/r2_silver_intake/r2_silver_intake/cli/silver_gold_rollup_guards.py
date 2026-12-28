"""Pure classification, disclosure-control, and fail-closed gate helpers for Silver-to-Gold rollups.

Carved from ``build_silver_gold_rollups.py`` to keep path/artifact guards, underscore-safe token
normalization, multi-row ``k >= 11`` complementary suppression, and Gates 6 & 9 testable in
isolation without touching DuckDB or network state.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import Any

import pyarrow as pa

from r2_silver_intake.io_utils import iter_table_rows

DEFAULT_MIN_CELL_K = 11

_SUPPRESSED_REASONS: frozenset[str] = frozenset({"k11_small_cell", "k11_complement"})
_UNSUPPRESSED_REASONS: frozenset[str] = frozenset({"", "rate_total_lt_100"})
VALID_SUPPRESSION_REASONS: frozenset[str] = _SUPPRESSED_REASONS | _UNSUPPRESSED_REASONS

CVR_FORENSICS_PK: tuple[str, ...] = (
    "Year",
    "State_Abbr",
    "geo_code",
    "election_type",
    "trust_lane",
)

_PRES_TITLE_RE = re.compile(r"\bpresident(?:ial)?\b", re.IGNORECASE)
_PRES_EXCLUDE_RE = re.compile(
    r"(?:\bborough\s+president\b|\bcounty\s+president\b|\bparty\s+president\b|"
    r"\bcommittee\b|\bschool\b|\bstudent\b)",
    re.IGNORECASE,
)
_US_SENATE_RE = re.compile(r"\bu\.?\s*s\.?\s*senat|\bunited\s+states\s+senat", re.IGNORECASE)
_GOVERNOR_RE = re.compile(r"\bgovernor\b", re.IGNORECASE)
_LT_GOV_ONLY_RE = re.compile(r"\b(?:lieutenant|lt\.?)\s+governor\b", re.IGNORECASE)
_GOV_AND_LT_RE = re.compile(r"governor\s*(?:/|and)\s*(?:lieutenant|lt\.?)", re.IGNORECASE)
_US_HOUSE_RE = re.compile(
    r"\bu\.?\s*s\.?\s*(?:house|rep)|\bcongress|\brepresentative\s+(?:in|to)\s+congress",
    re.IGNORECASE,
)
_EXEC_MAYOR_SENATE_RE = re.compile(
    r"\b(?:attorney\s+general|secretary\s+of\s+state|mayor|comptroller|"
    r"treasurer|auditor\s+general|state\s+senat|senate)\b",
    re.IGNORECASE,
)


def _normalize_r2_key_for_guard(key: str) -> str:
    return (key or "").replace("\\", "/").strip().lower()


def is_private_enclave_r2_key(key: str) -> bool:
    """Return True if any normalized path segment equals ``silver_private``."""
    return "silver_private" in _normalize_r2_key_for_guard(key).split("/")


def is_pdf_tables_parquet_key(key: str) -> bool:
    """Return True if a normalized key ends with ``_tables.parquet`` (case-insensitive)."""
    return _normalize_r2_key_for_guard(key).endswith("_tables.parquet")


def is_pdf_summary_parquet_key(key: str) -> bool:
    """Return True if a normalized key ends with ``_summary.parquet`` (case-insensitive)."""
    return _normalize_r2_key_for_guard(key).endswith("_summary.parquet")


def _normalize_token_boundaries(text: str) -> str:
    """Replace underscores with spaces and collapse whitespace for word-boundary regexes."""
    return re.sub(r"\s+", " ", re.sub(r"_+", " ", (text or "").strip()))


def _top_of_ticket_priority(contest_name: str) -> int:
    name = _normalize_token_boundaries(contest_name)
    if _PRES_TITLE_RE.search(name) and not _PRES_EXCLUDE_RE.search(name):
        return 5
    if _US_SENATE_RE.search(name):
        return 4
    if _GOVERNOR_RE.search(name):
        has_lt = bool(_LT_GOV_ONLY_RE.search(name))
        if not has_lt or _GOV_AND_LT_RE.search(name):
            return 3
    if _US_HOUSE_RE.search(name):
        return 2
    if _EXEC_MAYOR_SENATE_RE.search(name):
        return 1
    return 0


def _map_voting_method_group(ballot_type: str) -> str:
    low = _normalize_token_boundaries(ballot_type).lower()
    if not low:
        return "other_or_all"
    if re.search(r"(?:provisional|provionsal|affidavit|failsafe|conditional|challenged)", low):
        return "provisional"
    if re.search(
        r"(?:absentee|mail|vbm|abm|uocava|overseas|evbm|av\s*counting|drop\s*box|\babs\b)",
        low,
    ):
        return "mail_absentee"
    if re.search(r"(?:early|advance|evip|one[-\s]*stop)", low):
        return "early_in_person"
    if re.search(
        r"(?:election[-\s]*day|e[-\s]*day|\beday\b|polling|\bpolls\b|vote\s*center|machine|"
        r"in[-\s]*person)",
        low,
    ):
        return "in_person_ed"
    return "other_or_all"


def _map_enr_vote_type(raw_vote_type: str) -> tuple[bool, str]:
    s = (raw_vote_type or "").strip()
    tok_low = _normalize_token_boundaries(s).lower()
    if not s or tok_low in {"total", "total votes"}:
        return True, "all_modes_unsplit"
    if re.search(
        r"(?:absentee|mail|vbm|overseas|evbm|pre[-\s]*process|av\s*counting|^abs\b)", tok_low
    ):
        return False, "mail_absentee"
    if re.search(r"(?:provisional|provionsal|affidavit|failsafe|limited)", tok_low):
        return False, "provisional"
    if re.search(r"(?:early|advance)", tok_low):
        return False, "early_in_person"
    if re.search(
        r"(?:election\s*day|^election$|polling|polls|vote\s*center|"
        r"icp|icx|in\s*person|emergency|federal|state|maricopa)",
        tok_low,
    ):
        return False, "in_person_ed"
    return False, "other_mode"


def mask_writein_votes_k11(
    raw_wi: float | None,
    top_ballots: float | None,
    *,
    min_k: int = DEFAULT_MIN_CELL_K,
) -> float | None:
    """Apply finite-checked two-sided ``k >= 11`` masking to write-in votes."""
    if isinstance(min_k, bool) or not isinstance(min_k, int) or min_k < DEFAULT_MIN_CELL_K:
        raise ValueError(f"min_k must be an integer >= {DEFAULT_MIN_CELL_K}, got {min_k!r}")
    if raw_wi is None or isinstance(raw_wi, bool):
        return None
    wi_f = float(raw_wi)
    if not math.isfinite(wi_f):
        return None
    if wi_f == 0.0:
        return 0.0
    if top_ballots is None or isinstance(top_ballots, bool):
        return None
    denom = float(top_ballots)
    if not math.isfinite(denom):
        return None
    if wi_f < 0 or wi_f < min_k or denom <= 0 or (denom - wi_f) < min_k or wi_f >= denom:
        return None
    return wi_f


def _apply_k11_and_complementary_suppression(
    rows: list[dict[str, Any]],
    *,
    min_k: int = DEFAULT_MIN_CELL_K,
    group_cols: Sequence[str] = CVR_FORENSICS_PK,
) -> list[dict[str, Any]]:
    """Apply two-sided ``k >= 11``, multi-row complementary closure, and ``total < 100`` mask."""
    if isinstance(min_k, bool) or not isinstance(min_k, int) or min_k < DEFAULT_MIN_CELL_K:
        raise ValueError(f"min_k must be an integer >= {DEFAULT_MIN_CELL_K}, got {min_k!r}")

    by_group: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in rows:
        raw_n = row["raw_ballots_cast"]
        if isinstance(raw_n, bool) or not isinstance(raw_n, int) or raw_n < 0:
            raise ValueError(f"raw_ballots_cast must be a non-negative integer, got {raw_n!r}")
        gk = tuple(row[col] for col in group_cols)
        by_group.setdefault(gk, []).append(row)

    out: list[dict[str, Any]] = []
    for gk in sorted(by_group.keys()):
        grp = sorted(by_group[gk], key=lambda r: str(r["voting_method_group"]))
        total = sum(int(r["raw_ballots_cast"]) for r in grp)
        primary_flags: list[tuple[bool, str]] = []
        for r in grp:
            n = int(r["raw_ballots_cast"])
            comp = total - n
            if 0 < n < min_k:
                primary_flags.append((True, "k11_small_cell"))
            elif 0 < comp < min_k:
                primary_flags.append((True, "k11_complement"))
            else:
                primary_flags.append((False, ""))

        suppressed = [flag for flag, _ in primary_flags]
        reasons = [reason for _, reason in primary_flags]
        while any(suppressed):
            sup_indices = [i for i, f in enumerate(suppressed) if f]
            sup_cnt = len(sup_indices)
            hidden_sum = sum(int(grp[i]["raw_ballots_cast"]) for i in sup_indices)
            n_pub = len(grp) - sup_cnt
            single_sup_leak = len(grp) >= 2 and sup_cnt == 1
            residual_or_slack_leak = (
                n_pub > 0
                and hidden_sum > 0
                and (hidden_sum < min_k or (hidden_sum - max(0, sup_cnt - 1)) < min_k)
            )
            if not (single_sup_leak or residual_or_slack_leak):
                break
            candidates = [
                (int(grp[i]["raw_ballots_cast"]), str(grp[i]["voting_method_group"]), i)
                for i in range(len(grp))
                if not suppressed[i] and int(grp[i]["raw_ballots_cast"]) > 0
            ]
            if candidates:
                _, _, idx = min(candidates)
                suppressed[idx] = True
                reasons[idx] = "k11_complement"
            else:
                for i in range(len(grp)):
                    if not suppressed[i]:
                        suppressed[i] = True
                        reasons[i] = "k11_complement"
                break

        out_total: int | None = None if 0 < total < min_k else int(total)
        for r, is_sup, reason in zip(grp, suppressed, reasons, strict=True):
            n = int(r["raw_ballots_cast"])
            if is_sup:
                ballots_cast: int | None = None
                ballot_share: float | None = None
                eff_reason = reason
            else:
                ballots_cast = n
                if total < 100:
                    ballot_share = None
                    eff_reason = "rate_total_lt_100"
                else:
                    ballot_share = float(n) / float(total)
                    eff_reason = ""
            out.append(
                {
                    "Year": int(r["Year"]),
                    "State_Abbr": str(r["State_Abbr"]),
                    "geo_code": str(r["geo_code"]),
                    "election_type": str(r["election_type"]),
                    "trust_lane": str(r["trust_lane"]),
                    "voting_method_group": str(r["voting_method_group"]),
                    "county_fips_2022": r["county_fips_2022"],
                    "ballots_cast": ballots_cast,
                    "county_total_ballots": out_total,
                    "ballot_share": ballot_share,
                    "is_suppressed": bool(is_sup),
                    "suppression_reason": eff_reason,
                }
            )
    return out


def validate_gate_06_k11_and_complementary_suppression(
    mtbl: pa.Table | None,
    ftbl: pa.Table | None,
    *,
    min_k: int = DEFAULT_MIN_CELL_K,
    group_cols: Sequence[str] = CVR_FORENSICS_PK,
) -> list[str]:
    """Validate Gate 6: two-sided ``k >= 11``, multi-row residual/slack, and write-in denom."""
    if isinstance(min_k, bool) or not isinstance(min_k, int) or min_k < DEFAULT_MIN_CELL_K:
        raise ValueError(f"min_k must be an integer >= {DEFAULT_MIN_CELL_K}, got {min_k!r}")

    g6_errors: list[str] = []
    if mtbl is not None:
        m_cols = list(
            dict.fromkeys(
                [
                    *group_cols,
                    "county_total_ballots",
                    "is_suppressed",
                    "ballots_cast",
                    "ballot_share",
                    "suppression_reason",
                ]
            )
        )
        by_gk: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        missing_m = [c for c in m_cols if c not in mtbl.column_names]
        if missing_m:
            g6_errors.append(f"ballot_method table missing required columns {missing_m}")
        else:
            for r in iter_table_rows(mtbl.select(m_cols)):
                gk = tuple(r[c] for c in group_cols)
                by_gk.setdefault(gk, []).append(r)
        for gk, grp in by_gk.items():
            if any(isinstance(r["county_total_ballots"], bool) for r in grp):
                g6_errors.append(f"boolean county_total_ballots in group {gk}")
                break
            raw_totals = {r["county_total_ballots"] for r in grp}
            if len(raw_totals) != 1:
                g6_errors.append(
                    f"inconsistent county_total_ballots across group {gk}: "
                    f"{sorted(str(t) for t in raw_totals)}"
                )
                break
            tot_raw = next(iter(raw_totals))
            if tot_raw is not None and (
                not isinstance(tot_raw, int) or tot_raw < 0 or 0 < tot_raw < min_k
            ):
                g6_errors.append(
                    f"invalid or unmasked county_total_ballots={tot_raw!r} in group {gk}"
                )
                break
            tot: int | None = tot_raw
            if any(not isinstance(r["is_suppressed"], bool) for r in grp):
                g6_errors.append(f"non-boolean is_suppressed flag in group {gk}")
                break
            sup_cnt = sum(1 for r in grp if r["is_suppressed"])
            n_pub = len(grp) - sup_cnt
            if tot is None and n_pub > 0:
                g6_errors.append(
                    f"null county_total_ballots with {n_pub} unsuppressed rows in group {gk}"
                )
                break
            if len(grp) >= 2 and sup_cnt == 1:
                g6_errors.append(f"ballot_method single-suppressed cell in multi-method group {gk}")
                break
            grp_failed = False
            pub_sum = 0
            for r in grp:
                bc = r["ballots_cast"]
                bs = r["ballot_share"]
                sr = r["suppression_reason"]
                is_sup = r["is_suppressed"]
                if not isinstance(sr, str) or sr not in VALID_SUPPRESSION_REASONS:
                    g6_errors.append(f"invalid suppression_reason={sr!r} in {gk}")
                    grp_failed = True
                    break
                if is_sup:
                    if sr not in _SUPPRESSED_REASONS:
                        g6_errors.append(
                            f"suppressed row has non-suppression reason={sr!r} in {gk}"
                        )
                        grp_failed = True
                        break
                    if bc is not None or bs is not None:
                        g6_errors.append(f"suppressed row in {gk} leaks count/share")
                        grp_failed = True
                        break
                else:
                    if sr not in _UNSUPPRESSED_REASONS:
                        g6_errors.append(f"unsuppressed row has suppression reason={sr!r} in {gk}")
                        grp_failed = True
                        break
                    if bc is None:
                        g6_errors.append(f"unsuppressed row in {gk} has null ballots_cast")
                        grp_failed = True
                        break
                    if isinstance(bc, bool) or not isinstance(bc, int):
                        g6_errors.append(f"invalid ballots_cast={bc!r} in {gk}")
                        grp_failed = True
                        break
                    if bc < 0:
                        g6_errors.append(f"negative ballots_cast={bc} in {gk}")
                        grp_failed = True
                        break
                    assert tot is not None
                    if 0 < bc < min_k or 0 < (tot - bc) < min_k:
                        g6_errors.append(
                            f"unmasked k<{min_k} cell in {gk}: ballots={bc}, total={tot}"
                        )
                        grp_failed = True
                        break
                    if tot < 100 and bs is not None:
                        g6_errors.append(f"ballot_share emitted when total={tot} < 100 in {gk}")
                        grp_failed = True
                        break
                    pub_sum += bc
            if grp_failed:
                break
            if tot is not None:
                if sup_cnt == 0 and pub_sum != tot:
                    g6_errors.append(
                        f"unsuppressed sum {pub_sum} != county_total_ballots {tot} in {gk}"
                    )
                    break
                if sup_cnt > 0 and n_pub > 0:
                    residual = tot - pub_sum
                    if residual < 0:
                        g6_errors.append(
                            f"published sum {pub_sum} exceeds county_total_ballots {tot} in {gk}"
                        )
                        break
                    if residual > 0:
                        if residual < min_k:
                            g6_errors.append(
                                f"ballot_method residual {residual} < {min_k} in {gk} "
                                f"with {sup_cnt} suppressed rows"
                            )
                            break
                        if sup_cnt >= 2 and (residual - (sup_cnt - 1)) < min_k:
                            slack = residual - (sup_cnt - 1)
                            g6_errors.append(
                                f"ballot_method residual slack {slack} < {min_k} "
                                f"across {sup_cnt} suppressed rows in {gk}"
                            )
                            break
    if ftbl is not None:
        f_cols = ["writein_votes", "top_contest_ballots_evaluated"]
        missing_f = [c for c in f_cols if c not in ftbl.column_names]
        if missing_f:
            g6_errors.append(f"forensics table missing required columns {missing_f}")
        else:
            for idx, r in enumerate(iter_table_rows(ftbl.select(f_cols))):
                wi = r["writein_votes"]
                if wi is None:
                    continue
                if isinstance(wi, bool):
                    g6_errors.append(f"forensics row {idx} boolean writein_votes={wi!r}")
                    break
                wi_f = float(wi)
                if not math.isfinite(wi_f):
                    g6_errors.append(f"forensics row {idx} non-finite writein_votes={wi!r}")
                    break
                if wi_f == 0.0:
                    continue
                denom_raw = r["top_contest_ballots_evaluated"]
                if denom_raw is None or isinstance(denom_raw, bool):
                    g6_errors.append(
                        f"forensics row {idx} unmasked writein_votes={wi} vs denom=0.0"
                    )
                    break
                denom = float(denom_raw)
                if (
                    not math.isfinite(denom)
                    or wi_f < 0
                    or wi_f < min_k
                    or denom <= 0
                    or (denom - wi_f) < min_k
                    or wi_f >= denom
                ):
                    g6_errors.append(
                        f"forensics row {idx} unmasked writein_votes={wi} vs denom={denom}"
                    )
                    break
    return g6_errors


def validate_gate_09_private_enclave_and_nationscape(
    build_metrics: Mapping[str, Any],
) -> list[str]:
    """Validate Gate 9: zero private-enclave, PDF-tables, or Nationscape leakage."""
    g9_errors: list[str] = []
    input_keys = [str(k) for k in (build_metrics.get("input_silver_r2_keys") or [])]
    for k in input_keys:
        if is_private_enclave_r2_key(k):
            g9_errors.append(f"private enclave key read: {k}")
        if is_pdf_tables_parquet_key(k):
            g9_errors.append(f"pdf tables parquet read: {k}")
    if int(build_metrics.get("nationscape_rows_retained", 0)) > 0:
        g9_errors.append(f"nationscape rows retained: {build_metrics['nationscape_rows_retained']}")
    return g9_errors


__all__ = [
    "CVR_FORENSICS_PK",
    "DEFAULT_MIN_CELL_K",
    "VALID_SUPPRESSION_REASONS",
    "_apply_k11_and_complementary_suppression",
    "_map_enr_vote_type",
    "_map_voting_method_group",
    "_normalize_token_boundaries",
    "_top_of_ticket_priority",
    "is_pdf_summary_parquet_key",
    "is_pdf_tables_parquet_key",
    "is_private_enclave_r2_key",
    "mask_writein_votes_k11",
    "validate_gate_06_k11_and_complementary_suppression",
    "validate_gate_09_private_enclave_and_nationscape",
]
