"""Mode-2 parent-total stratum grouping helper for ``k11_disclosure_audit``."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
import re
from typing import Any

# Protected slice-identity dimensions must never be collapsed when uniting sibling
# rollup columns (e.g., ``reject_category`` alongside ``reject_reason``).
_PROTECTED_SLICE_DIM_RE = re.compile(
    r"(?:^|_)(?:year|state|county|fips|geo|geoid|district|jurisdiction|precinct|site|"
    r"election|date|dt|stage|snapshot|eric|cohort|transition|channel|metric|method|"
    r"estimator|trust_lane|license)(?:$|_)",
    re.IGNORECASE,
)


_GRAIN_SCOPE_TOKENS: frozenset[str] = frozenset(
    {
        "year",
        "state",
        "county",
        "fips",
        "geo",
        "geoid",
        "district",
        "jurisdiction",
        "precinct",
        "site",
        "election",
        "date",
        "dt",
        "stage",
        "snapshot",
    }
)


def _stratum_matches_parent_grain(stratum_col: str, p_col: str) -> bool:
    s_toks = {t for t in re.split(r"[^a-z0-9]+", stratum_col.lower()) if t in _GRAIN_SCOPE_TOKENS}
    p_toks = {t for t in re.split(r"[^a-z0-9]+", p_col.lower()) if t in _GRAIN_SCOPE_TOKENS}
    return bool(s_toks & p_toks)


def _is_functional_rollup(stratum_vals: Sequence[Any], cand_vals: Sequence[Any]) -> bool:
    """True when every ``stratum_col`` value maps to at most one ``cand`` value."""
    mapping: dict[str, str] = {}
    for s_raw, c_raw in zip(stratum_vals, cand_vals, strict=True):
        s_key = str(s_raw)
        c_key = str(c_raw)
        prev = mapping.get(s_key)
        if prev is not None and prev != c_key:
            return False
        mapping[s_key] = c_key
    return True


def _group_has_unique_stratum_and_varied_cand(
    *,
    groups: dict[tuple[Any, ...], list[int]],
    stratum_vals: Sequence[Any],
    cand_vals: Sequence[Any],
) -> bool:
    """True when at least one group spans multiple ``cand`` values with distinct ``stratum``."""
    saw_varied = False
    for idxs in groups.values():
        if len(idxs) < 2:
            continue
        cands = {str(cand_vals[i]) for i in idxs}
        if len(cands) < 2:
            continue
        saw_varied = True
        strata = [str(stratum_vals[i]) for i in idxs]
        if len(set(strata)) != len(strata):
            return False
    return saw_varied


def build_mode2_groups(
    *,
    num_rows: int,
    stratum_col: str,
    other_dims: Sequence[str],
    dim_values: dict[str, list[Any]],
    p_col: str,
    c_col: str,
    parsed_cols: dict[str, list[tuple[float | None, bool]]],
    row_sup: Sequence[bool] | None,
) -> list[tuple[list[int], float]] | None:
    """Group rows for Mode-2 ``p_col`` checks, tolerating partial nulls and sibling rollups."""
    if _stratum_matches_parent_grain(stratum_col, p_col):
        return None
    eff_dims = list(other_dims)

    def _skip_sub_dim_slice(dims: Sequence[str]) -> bool:
        return (
            "stratification_dim" in dims
            and "stratum_value" in dims
            and any(
                str(v or "").strip().casefold() == "overall"
                for v in dim_values["stratification_dim"]
            )
        )

    def _collect(
        dims: Sequence[str],
    ) -> tuple[list[tuple[list[int], float]] | None, int, bool, dict[tuple[Any, ...], list[int]]]:
        groups: dict[tuple[Any, ...], list[int]] = defaultdict(list)
        skip_sub = _skip_sub_dim_slice(dims)
        for row_idx in range(num_rows):
            if (
                skip_sub
                and str(dim_values["stratification_dim"][row_idx] or "").strip().casefold()
                != "overall"
            ):
                continue
            groups[tuple(str(dim_values[d][row_idx]) for d in dims)].append(row_idx)
        totals: list[tuple[list[int], float]] = []
        short = 0
        exact = False
        for idxs in groups.values():
            if len(idxs) < 2:
                continue
            # Use visible constant parent total even when sibling rows in the group have NULL.
            vals = [parsed_cols[p_col][i] for i in idxs]
            vis_p = [float(v) for v, is_sup in vals if v is not None and not is_sup]
            if not vis_p:
                continue
            uniq = set(vis_p)
            if len(uniq) != 1:
                return None, 0, False, groups
            tot_v = next(iter(uniq))
            if tot_v <= 0:
                continue
            entries = [
                (parsed_cols[c_col][i][0], parsed_cols[c_col][i][1] or bool(row_sup and row_sup[i]))
                for i in idxs
            ]
            vis_sum = sum(v for v, s in entries if v is not None and not s)
            if vis_sum > tot_v + 1e-6:
                return None, 0, False, groups
            if all(v is not None and not s for v, s in entries):
                if abs(vis_sum - tot_v) <= 1e-6:
                    exact = True
                elif vis_sum < tot_v - 1e-6:
                    short += 1
            totals.append((idxs, tot_v))
        return totals, short, exact, groups

    totals, short, _, _ = _collect(eff_dims)
    if totals is None:
        return None
    if short > 0:
        for cand in list(eff_dims):
            if len(eff_dims) <= 1:
                break
            reduced = [d for d in eff_dims if d != cand]
            r_totals, r_short, r_exact, _ = _collect(reduced)
            if r_totals is not None and r_exact and r_short < short:
                eff_dims, totals, short = reduced, r_totals, r_short
                if short == 0:
                    break
    if short == 0:
        stratum_vals = dim_values[stratum_col]
        for cand in list(eff_dims):
            if (
                len(eff_dims) <= 1
                or _PROTECTED_SLICE_DIM_RE.search(cand)
                or not _is_functional_rollup(stratum_vals, dim_values[cand])
            ):
                continue
            reduced = [d for d in eff_dims if d != cand]
            r_totals, r_short, _, r_groups = _collect(reduced)
            if (
                r_totals is not None
                and r_short == 0
                and _group_has_unique_stratum_and_varied_cand(
                    groups=r_groups,
                    stratum_vals=stratum_vals,
                    cand_vals=dim_values[cand],
                )
            ):
                eff_dims, totals = reduced, r_totals
    if short > 0 or not totals:
        return None
    return totals
