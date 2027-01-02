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

_SUPPRESSED = "k11_suppressed"
_SMALL_DENOMINATOR = "rate_total_lt_100"
VALID_SUPPRESSION_REASONS = frozenset({"", _SUPPRESSED, _SMALL_DENOMINATOR})

# One eligible contest can repeat the top total. Several can repeat it once
# per contest. Keep the numerators, denominators and rates private together.
CVR_RESIDUAL_PAIRS = (
    ("top_contest_residual_votes", "top_contest_residual_vote_rate"),
    ("all_contests_residual_votes", "all_contests_residual_vote_rate"),
)

CVR_TOTAL_MASK_COLUMNS = (
    *(name for pair in CVR_RESIDUAL_PAIRS for name in pair),
    "top_contest_ballots_evaluated",
    "writein_votes",
    "cvr_vs_official_ratio",
    # The benchmark is public elsewhere. Even a grade alone can bound the total.
    "official_benchmark_votes",
    "benchmark_eavs_turnout_tot",
    "reconciliation_grade",
    "all_contests_ballot_evaluations",
    "all_contests_undervotes",
    "all_contests_overvotes",
)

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


def _method_reason(suppressed: bool, total: int | None) -> str:
    if suppressed:
        return _SUPPRESSED
    return _SMALL_DENOMINATOR if total is not None and total < 100 else ""


def _residual_slack(residual: int, hidden: int) -> int:
    """Leave one ballot for every other hidden method, even if it had zero."""
    return residual - max(0, hidden - 1)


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
        counts = [r["raw_ballots_cast"] for r in grp]
        total = sum(counts)
        suppressed = [0 < n < min_k or 0 < total - n < min_k for n in counts]
        while any(suppressed) and not all(suppressed):
            sup_cnt = sum(suppressed)
            hidden_sum = sum(n for n, hidden in zip(counts, suppressed, strict=True) if hidden)
            if sup_cnt > 1 and _residual_slack(hidden_sum, sup_cnt) > min_k:
                break
            # Prefer the smallest positive companion, breaking ties in method order.
            candidates = [(n, i) for i, n in enumerate(counts) if n > 0 and not suppressed[i]]
            if not candidates:
                suppressed = [True] * len(grp)
                break
            _, idx = min(candidates)
            suppressed[idx] = True

        # With nothing published to subtract, the total itself is the residual.
        hide_total = 0 < total < min_k or (
            all(suppressed) and total > 0 and _residual_slack(total, len(grp)) <= min_k
        )
        out_total = None if hide_total else total
        for r, n, is_sup in zip(grp, counts, suppressed, strict=True):
            out.append(
                {
                    "Year": int(r["Year"]),
                    "State_Abbr": str(r["State_Abbr"]),
                    "geo_code": str(r["geo_code"]),
                    "election_type": str(r["election_type"]),
                    "trust_lane": str(r["trust_lane"]),
                    "voting_method_group": str(r["voting_method_group"]),
                    "county_fips_2022": r["county_fips_2022"],
                    "ballots_cast": None if is_sup else n,
                    "county_total_ballots": out_total,
                    "ballot_share": None if is_sup or total < 100 else n / total,
                    "is_suppressed": is_sup,
                    "suppression_reason": _method_reason(is_sup, total),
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
    """Check method counts, residual slack and matching forensics rows on readback."""
    if isinstance(min_k, bool) or not isinstance(min_k, int) or min_k < DEFAULT_MIN_CELL_K:
        raise ValueError(f"min_k must be an integer >= {DEFAULT_MIN_CELL_K}, got {min_k!r}")

    g6_errors: list[str] = []
    hidden_totals: set[tuple[Any, ...]] = set()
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
            if tot is None:
                hidden_totals.add(gk)
            if sup_cnt == 1 and (n_pub > 0 or tot is not None):
                g6_errors.append(f"ballot_method single-suppressed cell with exposed total in {gk}")
                break
            grp_failed = False
            pub_sum = 0
            for r in grp:
                bc = r["ballots_cast"]
                bs = r["ballot_share"]
                sr = r["suppression_reason"]
                is_sup = r["is_suppressed"]
                if sr != _method_reason(is_sup, tot):
                    g6_errors.append(f"invalid suppression_reason={sr!r} in {gk}")
                    grp_failed = True
                    break
                if is_sup:
                    if bc is not None or bs is not None:
                        g6_errors.append(f"suppressed row in {gk} leaks count/share")
                        grp_failed = True
                        break
                else:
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
                if sup_cnt > 0:
                    residual = tot - pub_sum
                    if residual < 0:
                        g6_errors.append(
                            f"published sum {pub_sum} exceeds county_total_ballots {tot} in {gk}"
                        )
                        break
                    if residual < min_k:
                        g6_errors.append(
                            f"ballot_method residual {residual} < {min_k} in {gk} "
                            f"with {sup_cnt} suppressed rows"
                        )
                        break
                    slack = _residual_slack(residual, sup_cnt)
                    if slack <= min_k:
                        g6_errors.append(
                            f"ballot_method residual slack {slack} <= {min_k} "
                            f"across {sup_cnt} suppressed rows in {gk}"
                        )
                        break
    if ftbl is not None:
        g6_errors.extend(_forensics_privacy_errors(ftbl, hidden_totals, group_cols, min_k))
    return g6_errors


def _forensics_privacy_errors(
    table: pa.Table,
    hidden_totals: set[tuple[Any, ...]],
    group_cols: Sequence[str],
    min_k: int,
) -> list[str]:
    """A null top count signals a privacy mask even without the method table."""
    top = "top_contest_ballots_evaluated"
    columns = ["writein_votes", top]
    if hidden_totals or (top in table.column_names and table[top].null_count):
        columns = [*CVR_TOTAL_MASK_COLUMNS, "reconciled_vs_official"]
    if "all_contests_overvotes" in table.column_names and "all_contests_overvotes" not in columns:
        columns.extend(["all_contests_overvotes", "all_contests_undervotes"])
        columns.extend(name for pair in CVR_RESIDUAL_PAIRS for name in pair)
    if "residual_reporting_mode" in table.column_names and "residual_reporting_mode" not in columns:
        columns.append("residual_reporting_mode")
    if hidden_totals:
        columns.extend(group_cols)
    missing = [c for c in columns if c not in table.column_names]
    if missing:
        return [f"forensics table missing required columns {missing}"]

    missing_keys = hidden_totals.copy()
    for idx, row in enumerate(iter_table_rows(table.select(columns))):
        key = tuple(row[c] for c in group_cols) if hidden_totals else ()
        if key in hidden_totals or row[top] is None:
            missing_keys.discard(key)
            leaks = [c for c in CVR_TOTAL_MASK_COLUMNS if row[c] is not None]
            if row["reconciled_vs_official"] is not False:
                leaks.append("reconciled_vs_official")
            if leaks:
                return [f"forensics row {idx} leaks {leaks} for hidden total"]
            continue
        over = row.get("all_contests_overvotes")
        if over is not None and (not math.isfinite(over) or (over != 0 and over < min_k)):
            return [f"forensics row {idx} has unmasked all_contests_overvotes"]
        if over is None and "all_contests_overvotes" in row:
            if row["all_contests_undervotes"] is not None:
                return [f"forensics row {idx} exposes the all_contests_overvotes complement"]
            for count, rate in CVR_RESIDUAL_PAIRS:
                votes = row[count]
                max_bad = min_k + 1 if count == "all_contests_residual_votes" else min_k - 1
                if votes is None:
                    if row[rate] is not None:
                        return [f"forensics row {idx} exposes {rate} without {count}"]
                elif (
                    not math.isfinite(votes)
                    or (votes != 0 and votes <= max_bad)
                    or (
                        votes == 0
                        and count == "all_contests_residual_votes"
                        and row.get("residual_reporting_mode") == "separable_explicit"
                    )
                ):
                    return [f"forensics row {idx} has unmasked {count}"]
        wi = row["writein_votes"]
        if wi is not None and mask_writein_votes_k11(wi, row[top], min_k=min_k) is None:
            return [f"forensics row {idx} unmasked writein_votes={wi} vs denom={row[top]}"]
    if missing_keys:
        return [f"missing forensics rows for {len(missing_keys)} hidden totals"]
    return []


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
    "CVR_TOTAL_MASK_COLUMNS",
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
