"""Fail-closed ``k >= 11`` small-cell disclosure verifier for Ring-1/H1 Parquet promotion.

Checks five disclosure-leak classes without touching network or DuckDB state:
1. Direct ``0 < value < threshold`` count cells (numeric and numeric-string columns).
2. Single-suppressed complementary strata (and insufficient residual slack) under known marginals.
3. Parent-child remainders where ``0 < parent - child < threshold``.
4. Exact integer denominator search on rounded ``p``-decimal rate/share columns beside visible
   parent totals ``N`` (plus Farey-unique small-numerator/denominator leaks when ``N`` is absent).
5. Named single-group suppressions recoverable from a separate aggregate.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
import math
import re
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from r2_silver_intake.cli._k11_mode2_groups import build_mode2_groups
from r2_silver_intake.cli.audit_silver_outputs import (
    _is_derived_count_column,
    _is_string_like_arrow_type,
    _small_cell_mask_and_array,
)
from r2_silver_intake.cli.normalize_r2_silver import _PROVENANCE_COLS
from r2_silver_intake.k11_strata import MAX_RELATIONAL_AUDIT_ROWS, check_grouped_disclosure

DEFAULT_K11_THRESHOLD = 11
DEFAULT_K11_MAX_SCAN_BYTES = 200 * 1024 * 1024
_MAX_FAREY_BOUND = 2_000
_MAX_RATE_DECIMAL_PLACES = 8

_PURE_NUMERIC_STR_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_SUPPRESSED_TOKEN_RE = re.compile(
    r"^(?:\*+|<\s*\d+|suppressed|redacted|masked)$",
    re.IGNORECASE,
)
_MARGINAL_ROW_LABEL_RE = re.compile(r"^(?:all|total|grand\s+total|overall|sum)$", re.IGNORECASE)
_EXPLICIT_MARGINAL_COL_RE = re.compile(
    r"(?:^|_)(?:total|tot|overall|all|grand)(?:$|_)",
    re.IGNORECASE,
)
_TOTAL_OR_PARENT_COL_RE = re.compile(
    r"(?:^|_)(?:total|tot|all|sent|returned|accepted|rejected_total|"
    r"ballots_cast|voters|registered|eligible|parent|denom|denominator)(?:$|_)",
    re.IGNORECASE,
)
_RATE_COL_RE = re.compile(
    r"(?:^|_)(?:rate|share|pct|percent|percentage|ratio|prop|proportion|frac|fraction)(?:$|_)",
    re.IGNORECASE,
)
# Statistical uncertainty / CI endpoints (e.g., Wilson rate_ci95_lo/hi, rate_se_*, disparity_ci95_*)
# are analytic intervals rather than exact k/d integer ratios and must not be inverted via Farey.
_UNCERTAINTY_COL_RE = re.compile(
    r"(?:^|_)(?:ci\d+|ci_(?:lo|hi|low|high|lower|upper)|se|stderr|std_err|moe|mae|rmse)(?:$|_)",
    re.IGNORECASE,
)
_PCT_COL_RE = re.compile(r"(?:^|_)(?:pct|percent|percentage)(?:$|_)", re.IGNORECASE)
_SUBCOUNT_TOKEN_RE = re.compile(
    r"(?:^|_)(?:accepted|rejected|rej|cured|returned|voted|valid|undervotes|overvotes|"
    r"writein|mail|early|eday|provisional|in_person|absentee|subset|child|part|sub|"
    r"numerator|num|count|with_dates|arrived|post_eday|after_t\d+)(?:$|_)",
    re.IGNORECASE,
)
# Non-population infrastructure, operational, and temporal stems are never population totals.
# Geographic grain nouns (`county`, `state`, `district`, `jurisdiction`) are excluded ONLY
# when used as entity counts (plurals like `counties`/`districts_total`/`total_jurisdictions`,
# or singular entity-count compounds like `county_count`/`n_county_total`), so grain-prefixed
# population totals (`county_t0_total`, `county_total_ballots`, `state_voters_total`) remain
# eligible as parent totals and parent-child denominators.
_EXCLUDED_NON_PARENT_STEM_RE = re.compile(
    r"(?:^|_)(?:"
    r"precincts?|poll(?:s|ing|place|places)?|stations?|machines?|scanners?|"
    r"files?|rows?|years?|months?|days?|ranks?|rounds?|batch(?:es)?|sheets?|pages?|"
    r"r2_keys?|key_(?:counts?|cnt|total|tot)|"
    r"counties|states|districts|jurisdictions|"
    r"(?:county|state|district|jurisdiction)_(?:counts?|cnt|num|n)|"
    r"(?:n|num|count|cnt|total|tot|all)_(?:county|state|district|jurisdiction)"
    r"(?:$|_(?:counts?|cnt|total|tot|n)$)"
    r")(?:$|_)",
    re.IGNORECASE,
)
_GENERIC_STEM_TOKENS: frozenset[str] = frozenset(
    {
        "total",
        "tot",
        "all",
        "n",
        "num",
        "count",
        "cnt",
        "parent",
        "child",
        "sub",
        "part",
        "denom",
        "denominator",
        "numerator",
        "cast",
        "sent",
        "returned",
        "accepted",
        "rejected",
    }
)
_SUPPRESSION_META_COLS: frozenset[str] = frozenset(
    {
        "is_suppressed",
        "is_k11_suppressed",
        "k_suppressed",
        "sdr_suppressed",
        "accepted_suppressed",
        "is_all_suppressed",
        "suppression_reason",
        "suppression_kind",
        "suppression_flag",
        "suppression_role",
        "demographic_suppressed",
        "demographic_suppressed_flag",
    }
)
_ROW_SUPPRESSION_FLAG_COLS: frozenset[str] = frozenset(
    {"is_suppressed", "is_k11_suppressed", "k_suppressed"}
)


def _decode_string_if_dict(arr: pa.Array | pa.ChunkedArray) -> pa.Array | pa.ChunkedArray:
    return arr.dictionary_decode() if pa.types.is_dictionary(arr.type) else arr


def _parse_numeric_cell(val: Any) -> tuple[float | None, bool]:
    """Return ``(numeric_value_or_None, is_explicit_suppression_token)``."""
    if val is None or isinstance(val, bool):
        return None, False
    if isinstance(val, (int, float)):
        fval = float(val)
        return (fval, False) if math.isfinite(fval) else (None, False)
    if isinstance(val, Decimal):
        fval = float(val)
        return (fval, False) if math.isfinite(fval) else (None, False)
    text = str(val).strip()
    if not text:
        return None, False
    if _SUPPRESSED_TOKEN_RE.match(text):
        return None, True
    cleaned = text.replace(",", "")
    if not _PURE_NUMERIC_STR_RE.match(cleaned):
        return None, False
    try:
        fval = float(cleaned)
    except ValueError:
        return None, False
    return (fval, False) if math.isfinite(fval) else (None, False)


def _as_exact_nonneg_int(val: float | None) -> int | None:
    if val is None or not math.isfinite(val) or val < 0:
        return None
    rounded = round(val)
    return int(rounded) if abs(val - rounded) <= 1e-9 else None


def _column_stem_tokens(name: str) -> set[str]:
    return {
        tok
        for tok in re.split(r"[^a-z0-9]+", name.lower())
        if tok and tok not in _GENERIC_STEM_TOKENS
    }


def _decimal_places_from_raw(raw: Any, *, shift: int = 0) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        text = raw.strip().replace(",", "").rstrip("%")
        if not text or not _PURE_NUMERIC_STR_RE.match(text):
            return None
        if "." not in text:
            return shift
        frac = text.split(".", 1)[1]
        return len(frac) + shift
    if isinstance(raw, Decimal):
        tup = raw.normalize().as_tuple()
        return max(0, -int(tup.exponent)) + shift
    if isinstance(raw, (int, float)):
        if not math.isfinite(float(raw)):
            return None
        try:
            dec = Decimal(str(raw)).normalize()
        except InvalidOperation:
            return None
        tup = dec.as_tuple()
        return max(0, -int(tup.exponent)) + shift
    return None


def _rate_matches_denom(rate: float, places: int, denom: int) -> bool:
    """Check whether ``rate`` is consistent with ``k / denom`` at ``places`` decimals.

    Uses the GRIM granularity consistency bound (Brown & Heathers 2016) rather than Python
    half-to-even ``round()`` so half-up ties (e.g., ``0.13`` vs ``1/8 = 0.125`` at 2 decimals)
    are caught alongside half-to-even values.
    """
    if denom <= 0 or places < 0:
        return False
    return abs(rate - round(rate * denom) / denom) <= 0.5 * (10.0**-places) + 1e-12


def _check_direct_small_cells(
    pf: pq.ParquetFile,
    *,
    count_cols: Sequence[str],
    string_count_cols: Sequence[str],
    threshold: int,
) -> tuple[int, list[dict[str, Any]], set[str]]:
    leak_count = 0
    leak_samples: list[dict[str, Any]] = []
    if count_cols:
        for batch in pf.iter_batches(columns=list(count_cols), batch_size=262_144):
            for col_idx, col_name in enumerate(count_cols):
                arr, mask = _small_cell_mask_and_array(batch.column(col_idx), threshold)
                hit_count = int(pc.sum(mask).as_py() or 0)
                if hit_count > 0:
                    leak_count += hit_count
                    if len(leak_samples) < 5:
                        bad_vals = pc.filter(arr, mask).slice(0, 5 - len(leak_samples)).to_pylist()
                        for v in bad_vals:
                            leak_samples.append({"col": col_name, "value": v})

    verified_string_cols: set[str] = set()
    if string_count_cols:
        for batch in pf.iter_batches(columns=list(string_count_cols), batch_size=262_144):
            for col_idx, col_name in enumerate(string_count_cols):
                arr = _decode_string_if_dict(batch.column(col_idx))
                for raw_val in arr.to_pylist():
                    num_val, _ = _parse_numeric_cell(raw_val)
                    if num_val is None:
                        continue
                    verified_string_cols.add(col_name)
                    if 0.0 < num_val < float(threshold):
                        leak_count += 1
                        if len(leak_samples) < 5:
                            leak_samples.append({"col": col_name, "value": raw_val})
    return leak_count, leak_samples, verified_string_cols


def _is_plausible_parent_child(p_col: str, c_col: str) -> bool:
    p_toks = set(re.split(r"[^a-z0-9]+", p_col.lower()))
    c_toks = set(re.split(r"[^a-z0-9]+", c_col.lower()))
    # Never treat disjoint ballot-outcome siblings (accepted vs rejected/sent/returned) as subsets.
    if "accepted" in p_toks and (c_toks & {"rejected", "rej", "sent", "returned"}):
        return False
    if (p_toks & {"rejected", "rej"}) and (c_toks & {"accepted", "cured", "sent", "returned"}):
        return False
    if "returned" in p_toks and "sent" in c_toks:
        return False
    return bool(_column_stem_tokens(p_col) & _column_stem_tokens(c_col)) or bool(
        _SUBCOUNT_TOKEN_RE.search(c_col)
    )


def _discover_parent_child_pairs(
    all_count_cols: Sequence[str],
    parsed_cols: dict[str, list[tuple[float | None, bool]]],
    explicit_pairs: Sequence[tuple[str, str]] | None,
) -> list[tuple[str, str]]:
    if explicit_pairs is not None:
        return [(p, c) for p, c in explicit_pairs if p in parsed_cols and c in parsed_cols]
    pairs: list[tuple[str, str]] = []
    parent_cands = [
        c
        for c in all_count_cols
        if _TOTAL_OR_PARENT_COL_RE.search(c) and not _EXCLUDED_NON_PARENT_STEM_RE.search(c)
    ]
    for p_col in parent_cands:
        p_vals = parsed_cols[p_col]
        for c_col in all_count_cols:
            if c_col == p_col or _EXCLUDED_NON_PARENT_STEM_RE.search(c_col):
                continue
            if not _is_plausible_parent_child(p_col, c_col):
                continue
            c_vals = parsed_cols[c_col]
            paired = 0
            has_pos_child = False
            valid_subset = True
            for (pv, _), (cv, _) in zip(p_vals, c_vals, strict=True):
                if pv is None or cv is None:
                    continue
                if cv < 0 or pv < 0 or cv > pv + 1e-9:
                    valid_subset = False
                    break
                paired += 1
                if cv > 0:
                    has_pos_child = True
            if valid_subset and paired > 0 and has_pos_child:
                pairs.append((p_col, c_col))
    return pairs


def _check_parent_child_remainders(
    pairs: Sequence[tuple[str, str]],
    parsed_cols: dict[str, list[tuple[float | None, bool]]],
    threshold: int,
) -> tuple[bool, str, dict[str, Any]]:
    for p_col, c_col in pairs:
        for row_idx, ((pv, _), (cv, _)) in enumerate(
            zip(parsed_cols[p_col], parsed_cols[c_col], strict=True)
        ):
            if pv is None or cv is None:
                continue
            rem = pv - cv
            if 0.0 < rem < float(threshold):
                return (
                    False,
                    "parent_child_remainder_below_k11",
                    {
                        "k_min_threshold": threshold,
                        "parent_col": p_col,
                        "child_col": c_col,
                        "row_index": row_idx,
                        "parent_value": pv,
                        "child_value": cv,
                        "remainder": round(rem, 6),
                    },
                )
    return True, "", {}


def _check_stratum_residual(
    *,
    col: str,
    stratum_col: str,
    marginal_total: float,
    entries: Sequence[tuple[float | None, bool]],
    threshold: int,
    marginal_source: str,
) -> tuple[bool, str, dict[str, Any]]:
    visible = [v for v, is_sup in entries if v is not None and not is_sup]
    missing = [(v, is_sup) for v, is_sup in entries if v is None or is_sup]
    if not missing:
        return True, "", {}
    has_explicit_sup = any(is_sup for _, is_sup in missing)
    # When all body cells are missing (n_vis == 0), still fail closed on Mode-1 explicit
    # marginal rows ("ALL"/"TOTAL") and on strata with explicit string suppression tokens
    # ("*", "<11", "suppressed", etc.). Mode-2 numeric-NULL columns without explicit string
    # suppression tokens stay skipped here to avoid false positives on uncollected optional
    # all-NULL columns; row-level boolean suppression flags (`is_suppressed`, `k_suppressed`,
    # `is_k11_suppressed`) are enforced separately in `k11_strata.check_grouped_disclosure`.
    if not visible and marginal_source != "marginal_row" and not has_explicit_sup:
        return True, "", {}
    rem = marginal_total - sum(visible)
    if rem < -1e-6:
        return True, "", {}
    sup_cnt = len(missing)
    if sup_cnt == 1 and (1e-9 < rem < float(threshold) - 1e-9 or (has_explicit_sup and rem > 1e-9)):
        return (
            False,
            "k11_complementary_suppression_leak",
            {
                "k_min_threshold": threshold,
                "col": col,
                "stratum_col": stratum_col,
                "marginal_source": marginal_source,
                "marginal_total": marginal_total,
                "visible_sum": sum(visible),
                "reconstructed_value": round(rem, 6),
            },
        )
    if sup_cnt >= 2 and rem > 1e-9 and (rem - (sup_cnt - 1)) <= float(threshold) + 1e-9:
        return (
            False,
            "k11_residual_slack_below_k11",
            {
                "k_min_threshold": threshold,
                "col": col,
                "stratum_col": stratum_col,
                "marginal_source": marginal_source,
                "marginal_total": marginal_total,
                "visible_sum": sum(visible),
                "suppressed_count": sup_cnt,
                "residual_slack": round(rem - (sup_cnt - 1), 6),
            },
        )
    return True, "", {}


def _check_complementary_strata(
    *,
    num_rows: int,
    dim_cols: Sequence[str],
    dim_values: dict[str, list[Any]],
    all_count_cols: Sequence[str],
    parsed_cols: dict[str, list[tuple[float | None, bool]]],
    threshold: int,
    row_sup: Sequence[bool] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    if num_rows < 2 or not dim_cols or not all_count_cols:
        return True, "", {}

    total_cands = [
        c
        for c in all_count_cols
        if _TOTAL_OR_PARENT_COL_RE.search(c) and not _EXCLUDED_NON_PARENT_STEM_RE.search(c)
    ]

    for stratum_col in dim_cols:
        other_dims = [d for d in dim_cols if d != stratum_col]
        groups: dict[tuple[Any, ...], list[int]] = defaultdict(list)
        for row_idx in range(num_rows):
            key = tuple(str(dim_values[d][row_idx]) for d in other_dims)
            groups[key].append(row_idx)
        s_vals = dim_values[stratum_col]
        multi_row_groups = [idxs for idxs in groups.values() if len(idxs) >= 2]

        # Mode 1: explicit "ALL" / "TOTAL" marginal row inside the stratum column.
        for idxs in multi_row_groups:
            marginal_idxs = [
                i
                for i in idxs
                if s_vals[i] is not None and _MARGINAL_ROW_LABEL_RE.match(str(s_vals[i]).strip())
            ]
            if len(marginal_idxs) == 1:
                m_idx = marginal_idxs[0]
                body_idxs = [i for i in idxs if i != m_idx]
                for col in all_count_cols:
                    m_val, m_sup = parsed_cols[col][m_idx]
                    if m_val is None or m_sup or m_val <= 0:
                        continue
                    ok, reason, detail = _check_stratum_residual(
                        col=col,
                        stratum_col=stratum_col,
                        marginal_total=m_val,
                        entries=[
                            (
                                parsed_cols[col][i][0],
                                parsed_cols[col][i][1] or bool(row_sup and row_sup[i]),
                            )
                            for i in body_idxs
                        ],
                        threshold=threshold,
                        marginal_source="marginal_row",
                    )
                    if not ok:
                        return False, reason, detail

        # Mode 2: explicit marginal column constant across visible multi-row groups in the stratum.
        for p_col in total_cands:
            p_low = p_col.lower()
            is_explicit_marginal = bool(_EXPLICIT_MARGINAL_COL_RE.search(p_col)) or p_low in {
                "parent",
                "denom",
                "denominator",
            }
            for c_col in all_count_cols:
                if c_col == p_col:
                    continue
                if not (is_explicit_marginal or c_col.lower().startswith(f"{p_low}_")):
                    continue
                group_totals = build_mode2_groups(
                    num_rows=num_rows,
                    stratum_col=stratum_col,
                    other_dims=other_dims,
                    dim_values=dim_values,
                    p_col=p_col,
                    c_col=c_col,
                    parsed_cols=parsed_cols,
                    row_sup=row_sup,
                )
                if not group_totals:
                    continue
                for idxs, p_tot in group_totals:
                    ok, reason, detail = _check_stratum_residual(
                        col=c_col,
                        stratum_col=stratum_col,
                        marginal_total=p_tot,
                        entries=[
                            (
                                parsed_cols[c_col][i][0],
                                parsed_cols[c_col][i][1] or bool(row_sup and row_sup[i]),
                            )
                            for i in idxs
                        ],
                        threshold=threshold,
                        marginal_source=f"parent_col:{p_col}",
                    )
                    if not ok:
                        return False, reason, detail
    return True, "", {}


def _check_rounded_rate_denominators(
    *,
    num_rows: int,
    rate_cols: Sequence[str],
    raw_rate_cols: dict[str, list[Any]],
    all_count_cols: Sequence[str],
    parent_total_cols: Sequence[str],
    parsed_count_cols: dict[str, list[tuple[float | None, bool]]],
    threshold: int,
) -> tuple[bool, str, dict[str, Any]]:
    if num_rows <= 0 or not rate_cols:
        return True, "", {}

    # Normalize each rate column into proportions in [0, 1] and infer max decimal precision.
    norm_rates: dict[str, list[float | None]] = {}
    col_places: dict[str, int] = {}
    for r_col in rate_cols:
        raw_vals = raw_rate_cols[r_col]
        parsed_nums = [_parse_numeric_cell(v)[0] for v in raw_vals]
        non_null = [v for v in parsed_nums if v is not None]
        if not non_null:
            continue
        is_pct = bool(_PCT_COL_RE.search(r_col)) and max(non_null) > 1.0 and max(non_null) <= 100.0
        scale = 100.0 if is_pct else 1.0
        shift = 2 if is_pct else 0
        if any(v < 0.0 or v > scale + 1e-9 for v in non_null):
            continue
        places_seen = [
            p
            for rv, nv in zip(raw_vals, parsed_nums, strict=True)
            if nv is not None and (p := _decimal_places_from_raw(rv, shift=shift)) is not None
        ]
        if not places_seen:
            continue
        p_max = min(max(places_seen), _MAX_RATE_DECIMAL_PLACES)
        if p_max <= 0:
            continue
        norm_rates[r_col] = [
            None if v is None else min(1.0, max(0.0, v / scale)) for v in parsed_nums
        ]
        col_places[r_col] = p_max

    if not norm_rates:
        return True, "", {}

    rate_names = list(norm_rates.keys())
    for row_idx in range(num_rows):
        row_rates = [
            (r_col, norm_rates[r_col][row_idx], col_places[r_col])
            for r_col in rate_names
            if norm_rates[r_col][row_idx] is not None
        ]
        if not row_rates:
            continue
        rate_specs = [(float(val), plc) for _, val, plc in row_rates if val is not None]
        p_row_max = max(plc for _, plc in rate_specs)
        # Skip rows where every rate is trivially 0.0 or 1.0 (matches every denominator).
        if all(val == 0.0 or val == 1.0 for val, _ in rate_specs):
            continue

        visible_parents = sorted(
            {
                n
                for p_col in parent_total_cols
                if (n := _as_exact_nonneg_int(parsed_count_cols[p_col][row_idx][0])) is not None
                and n >= threshold
            }
        )

        # Clear each rate column independently when an explicit visible count column D >= k
        # explains it with safe numerator, complement, and parent-child remainders.
        unexplained: list[tuple[str, float, int]] = []
        for r_col, val, plc in row_rates:
            if val is None or val == 0.0 or val == 1.0:
                continue
            fval = float(val)
            cleared = False
            if visible_parents:
                max_parent = max(visible_parents)
                for d_col in all_count_cols:
                    d_val = _as_exact_nonneg_int(parsed_count_cols[d_col][row_idx][0])
                    if d_val is None or d_val < threshold or d_val > max_parent:
                        continue
                    if any(0 < p - d_val < threshold for p in visible_parents if p >= d_val):
                        continue
                    if not _rate_matches_denom(fval, plc, d_val):
                        continue
                    k_val = round(fval * d_val)
                    if k_val == 0 or (
                        k_val >= threshold and (d_val - k_val == 0 or d_val - k_val >= threshold)
                    ):
                        cleared = True
                        break
            if not cleared:
                unexplained.append((r_col, fval, plc))

        if not unexplained:
            continue

        unexp_specs = [(fval, plc) for _, fval, plc in unexplained]
        p_row_max = max(plc for _, plc in unexp_specs)

        # Check 1 & 2 against visible parent totals N (do NOT skip Check 3 afterwards).
        if visible_parents:
            for n_val in visible_parents:
                for r_col, fval, plc in unexplained:
                    k_est = round(fval * n_val)
                    if _rate_matches_denom(fval, plc, n_val) and (
                        0 < k_est < threshold or 0 < n_val - k_est < threshold
                    ):
                        return (
                            False,
                            "rounded_rate_numerator_below_k11",
                            {
                                "k_min_threshold": threshold,
                                "row_index": row_idx,
                                "rate_col": r_col,
                                "parent_total": n_val,
                                "reconstructed_numerator": int(k_est),
                                "reconstructed_complement": int(n_val - k_est),
                            },
                        )

                lo_d = max(1, n_val - (threshold - 1))
                matching_near = [
                    d
                    for d in range(lo_d, n_val + 1)
                    if all(_rate_matches_denom(fval, plc, d) for fval, plc in unexp_specs)
                ]
                if matching_near and all(1 <= n_val - d < threshold for d in matching_near):
                    return (
                        False,
                        "rounded_rate_denominator_leak_below_k11",
                        {
                            "k_min_threshold": threshold,
                            "row_index": row_idx,
                            "parent_total": n_val,
                            "matching_denominators": matching_near[:5],
                            "rate_cols": [rc for rc, _, _ in unexplained],
                        },
                    )

        # Check 3: Farey / reduced-fraction denominator search. When visible_parents bounds
        # d <= N_max, flag only when NO safe integer multiple m*d_0 <= N_max can yield k >= 11.
        farey_bound = min(_MAX_FAREY_BOUND, int(math.isqrt((10**p_row_max) // 2)))
        if visible_parents:
            n_max = max(visible_parents)
            search_hi = min(farey_bound, n_max)
            if search_hi >= 2:
                matching_farey = [
                    d
                    for d in range(1, search_hi + 1)
                    if all(_rate_matches_denom(fval, plc, d) for fval, plc in unexp_specs)
                ]
                if matching_farey and all(d % matching_farey[0] == 0 for d in matching_farey):
                    d_hit = matching_farey[0]
                    for r_col, fval, _ in unexplained:
                        k_hit = round(fval * d_hit)
                        min_m = 1
                        if 0 < d_hit < threshold:
                            min_m = max(min_m, math.ceil(threshold / d_hit))
                        if 0 < k_hit < threshold:
                            min_m = max(min_m, math.ceil(threshold / k_hit))
                        if 0 < d_hit - k_hit < threshold:
                            min_m = max(min_m, math.ceil(threshold / (d_hit - k_hit)))
                        if min_m > 1 and min_m * d_hit > n_max:
                            return (
                                False,
                                "rounded_rate_farey_leak_below_k11",
                                {
                                    "k_min_threshold": threshold,
                                    "row_index": row_idx,
                                    "rate_col": r_col,
                                    "inferred_denominator": int(d_hit),
                                    "inferred_numerator": int(k_hit),
                                    "farey_bound": farey_bound,
                                    "parent_upper_bound": n_max,
                                    "min_safe_multiple": int(min_m),
                                },
                            )
        elif farey_bound >= 2:
            matching_farey = [
                d
                for d in range(1, farey_bound + 1)
                if all(_rate_matches_denom(fval, plc, d) for fval, plc in unexp_specs)
            ]
            if len(matching_farey) == 1:
                d_hit = matching_farey[0]
                for r_col, fval, _ in unexplained:
                    k_hit = round(fval * d_hit)
                    if (
                        0 < d_hit < threshold
                        or 0 < k_hit < threshold
                        or 0 < d_hit - k_hit < threshold
                    ):
                        return (
                            False,
                            "rounded_rate_farey_leak_below_k11",
                            {
                                "k_min_threshold": threshold,
                                "row_index": row_idx,
                                "rate_col": r_col,
                                "inferred_denominator": int(d_hit),
                                "inferred_numerator": int(k_hit),
                                "farey_bound": farey_bound,
                            },
                        )
    return True, "", {}


def audit_k11_small_cell_disclosure(
    pf: pq.ParquetFile,
    *,
    parquet_bytes: int,
    threshold: int = DEFAULT_K11_THRESHOLD,
    max_scan_bytes: int | None = None,
    require_verifiable_counts: bool = False,
    parent_child_pairs: Sequence[tuple[str, str]] | None = None,
    rate_parent_cols: Sequence[str] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Fail-closed ``k >= 11`` disclosure verifier across direct and relational leak classes."""
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, int)
        or threshold < DEFAULT_K11_THRESHOLD
    ):
        raise ValueError(
            f"k11 threshold must be an int >= {DEFAULT_K11_THRESHOLD}, got {threshold!r}"
        )
    eff_max_bytes = DEFAULT_K11_MAX_SCAN_BYTES if max_scan_bytes is None else max_scan_bytes
    if parquet_bytes > eff_max_bytes:
        return (
            False,
            "k11_disclosure_unverifiable_oversized",
            {"parquet_bytes": parquet_bytes, "max_scan_bytes": eff_max_bytes},
        )

    grouped = check_grouped_disclosure(pf)
    if not grouped[0]:
        return grouped

    num_rows = int(pf.metadata.num_rows)
    col_names = list(pf.schema_arrow.names)
    data_cols = [c for c in col_names if not c.startswith("_source_") and c not in _PROVENANCE_COLS]
    rate_cols = [
        c
        for c in data_cols
        if _RATE_COL_RE.search(c)
        and not _UNCERTAINTY_COL_RE.search(c)
        and (
            pa.types.is_floating(pf.schema_arrow.field(c).type)
            or pa.types.is_decimal(pf.schema_arrow.field(c).type)
            or _is_string_like_arrow_type(pf.schema_arrow.field(c).type)
        )
    ]
    rate_col_set = set(rate_cols)
    count_cols = [
        c
        for c in data_cols
        if c not in rate_col_set and _is_derived_count_column(c, pf.schema_arrow.field(c).type)
    ]
    string_count_cols = [
        c
        for c in data_cols
        if c not in rate_col_set
        and _is_string_like_arrow_type(pf.schema_arrow.field(c).type)
        and _is_derived_count_column(c, pa.float64())
    ]

    if num_rows <= 0 or (not count_cols and not string_count_cols and not rate_cols):
        if require_verifiable_counts:
            return (
                False,
                "k11_no_verifiable_count_columns",
                {"count_cols_checked": 0, "num_rows": num_rows},
            )
        return True, "", {"count_cols_checked": 0, "num_rows": num_rows}

    leak_count, leak_samples, verified_string_cols = _check_direct_small_cells(
        pf,
        count_cols=count_cols,
        string_count_cols=string_count_cols,
        threshold=threshold,
    )
    if leak_count > 0:
        return (
            False,
            "small_cell_disclosure_below_k11",
            {
                "k_min_threshold": threshold,
                "leak_count": leak_count,
                "samples": leak_samples[:5],
            },
        )

    all_count_cols = [*count_cols, *(c for c in string_count_cols if c in verified_string_cols)]
    total_checked = len(all_count_cols)
    if total_checked == 0 and not rate_cols:
        if require_verifiable_counts:
            return (
                False,
                "k11_no_verifiable_count_columns",
                {"count_cols_checked": 0, "num_rows": num_rows},
            )
        return True, "", {"count_cols_checked": 0, "num_rows": num_rows}

    # Keep string_count_cols that contained suppression tokens (even if all non-null were "*").
    audit_count_cols = list(dict.fromkeys([*count_cols, *string_count_cols]))
    excluded_dim_set = set(audit_count_cols) | rate_col_set
    dim_cols = [
        c
        for c in data_cols
        if c not in excluded_dim_set and c.casefold() not in _SUPPRESSION_META_COLS
    ]
    row_flag_cols = [
        c
        for c in data_cols
        if c.casefold() in _ROW_SUPPRESSION_FLAG_COLS
        and pa.types.is_boolean(pf.schema_arrow.field(c).type)
    ]
    has_relational_surface = (
        bool(rate_cols) or len(audit_count_cols) >= 2 or (bool(audit_count_cols) and bool(dim_cols))
    )
    if has_relational_surface:
        if num_rows > MAX_RELATIONAL_AUDIT_ROWS:
            return (
                False,
                "k11_relational_audit_row_limit_exceeded",
                {"num_rows": num_rows, "max_rows": MAX_RELATIONAL_AUDIT_ROWS},
            )
        cols_to_read = list(
            dict.fromkeys([*dim_cols, *row_flag_cols, *audit_count_cols, *rate_cols])
        )
        tbl = pf.read(columns=cols_to_read)
        parsed_count_cols: dict[str, list[tuple[float | None, bool]]] = {
            c: [_parse_numeric_cell(v) for v in _decode_string_if_dict(tbl[c]).to_pylist()]
            for c in audit_count_cols
        }
        dim_values = {c: _decode_string_if_dict(tbl[c]).to_pylist() for c in dim_cols}
        raw_rate_cols = {c: _decode_string_if_dict(tbl[c]).to_pylist() for c in rate_cols}
        row_flag_vals = [tbl[c].to_pylist() for c in row_flag_cols]
        row_sup = (
            [any(bool(col_vals[i]) for col_vals in row_flag_vals) for i in range(num_rows)]
            if row_flag_cols
            else None
        )

        ok_strata, s_reason, s_detail = _check_complementary_strata(
            num_rows=num_rows,
            dim_cols=dim_cols,
            dim_values=dim_values,
            all_count_cols=audit_count_cols,
            parsed_cols=parsed_count_cols,
            threshold=threshold,
            row_sup=row_sup,
        )
        if not ok_strata:
            return False, s_reason, s_detail

        pairs = _discover_parent_child_pairs(all_count_cols, parsed_count_cols, parent_child_pairs)
        ok_pc, pc_reason, pc_detail = _check_parent_child_remainders(
            pairs, parsed_count_cols, threshold
        )
        if not ok_pc:
            return False, pc_reason, pc_detail

        parent_total_cols = (
            [c for c in rate_parent_cols if c in parsed_count_cols]
            if rate_parent_cols is not None
            else [
                c
                for c in all_count_cols
                if _TOTAL_OR_PARENT_COL_RE.search(c) and not _EXCLUDED_NON_PARENT_STEM_RE.search(c)
            ]
        )
        ok_rate, r_reason, r_detail = _check_rounded_rate_denominators(
            num_rows=num_rows,
            rate_cols=rate_cols,
            raw_rate_cols=raw_rate_cols,
            all_count_cols=all_count_cols,
            parent_total_cols=parent_total_cols,
            parsed_count_cols=parsed_count_cols,
            threshold=threshold,
        )
        if not ok_rate:
            return False, r_reason, r_detail

    if total_checked == 0:
        if require_verifiable_counts:
            return (
                False,
                "k11_no_verifiable_count_columns",
                {"count_cols_checked": 0, "num_rows": num_rows},
            )
        return (
            True,
            "",
            {"count_cols_checked": 0, "num_rows": num_rows, "rate_cols_checked": len(rate_cols)},
        )

    return (
        True,
        "",
        {
            "count_cols_checked": total_checked,
            "rate_cols_checked": len(rate_cols),
            "k_min_verified": threshold,
        },
    )
