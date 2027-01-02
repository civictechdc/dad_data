"""Plan primary and complementary suppression across partner churn tables."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import importlib

from validation import (
    DEFAULT_MIN_CELL_K,
    validate_counts,
    validate_min_k,
)

# ---------------------------------------------------------------------------
# Fixed-Point Primary + Complementary k >= 11 Multi-Table Suppression Engine
# ---------------------------------------------------------------------------


def _stratum_needs_secondary(
    suppressed_counts: Sequence[int],
    *,
    min_k: int,
) -> bool:
    """Return True if a suppressed set can be recovered or tightly bounded (<= min_k).

    Given residual sum ``R = sum(c_i for i in S)`` and ``|S|`` positive suppressed cells
    (each ``c_i >= 1`` because 0 is kept distinct from suppressed), the tightest upper bound
    deducible for any cell in ``S`` is ``R - (|S| - 1)``. We require BOTH ``|S| >= 2``
    (preventing exact subtraction recovery) AND ``R - (|S| - 1) > min_k`` (preventing
    exact-pin algebraic proof that every suppressed cell is at most ``min_k``, matching
    ``k11_strata``).
    """
    n_supp = len(suppressed_counts)
    if n_supp == 0:
        return False
    if n_supp < 2:
        return True
    residual = sum(suppressed_counts)
    return (residual - (n_supp - 1)) <= min_k


@dataclass
class SuppressionPlan:
    """Complete multi-table primary + complementary k >= 11 suppression assignments."""

    t1_roles: dict[tuple[str, str, str], str]
    td_roles: dict[str, dict[tuple[str, str, str, str], str]]
    suppressed_county_t0_totals: set[str]
    blackout_t0_counties: set[str] = field(default_factory=set)
    blackout_t1_entrant_counties: set[str] = field(default_factory=set)


def compute_leak_proof_suppression(
    t1_counts: Mapping[tuple[str, str, str], int],
    td_counts: Mapping[str, Mapping[tuple[str, str, str, str], int]],
    county_t0_totals: Mapping[str, int],
    *,
    min_k: int = DEFAULT_MIN_CELL_K,
    protected_t0_counts: Mapping[str, int] | None = None,
    protected_t1_entrant_counts: Mapping[str, int] | None = None,
    protected_margin_counts: Mapping[str, Mapping[str, int]] | None = None,
) -> SuppressionPlan:
    """Compute fixed-point primary + complementary k >= 11 suppression across all tables.

    Keys:
    - ``t1_counts``: ``(county_fips, cohort_group, status_transition) -> exact_int_count``
    - ``td_counts[dim_name]``: ``(county_fips, cohort_group, dim_val, status_transition) -> count``
    - ``county_t0_totals``: ``county_fips -> total_t0_voters``
    - ``protected_t0_counts``: optional ``county_fips -> excluded_protected_t0_voters`` (strictly
      in-memory; when ``1 <= count < min_k``, ``county_t0_total`` is suppressed so subtraction from
      external public county totals cannot reveal small protected/DV voter counts).

    Guarantees at convergence:
    1. Every cell with ``1 <= count < min_k`` is suppressed (``role="primary"``).
    2. Zero cells (``count == 0``) are NEVER suppressed (cleanly distinct from ``< min_k``).
    3. For every published Table 1 ``(county, cohort_group, transition)`` total, every 2D table
       slice has either 0 suppressed cells or ``>= 2`` suppressed cells with
       ``R - (|S| - 1) > min_k``.
    4. For every suppressed Table 1 ``(county, cohort_group, transition)``, ALL non-zero cells in
       that slice across every 2D table are also suppressed so no 2D table can leak the hidden
       Table 1 total.
    5. For every county with published ``county_t0_total`` and non-empty hidden ``t0_panel``
       Table 1 transition set ``H``, letting
       ``LB(tk) = max(1, max_{dim} |S_dim(tk)|)`` and ``R_H = sum_{tk in H} count(tk)``,
       enforces ``|H| >= 2`` AND ``R_H - sum_{tk in H} LB(tk) >= min_k``. If unsatisfied,
       suppresses the smallest unsuppressed ``t0_panel`` transition with ``count(tk) - LB(tk) > 0``
       (or suppresses ``county_t0_total`` if none exists), closing both single-dimension and
       multi-dimension cross-table lower-bound differencing attacks.
    6. For every county with ``1 <= n_prot < min_k`` excluded protected voters (Utah MN2),
       suppresses ``county_t0_total`` AND enforces ``|H_reg| >= 1`` and
       ``R_H_reg - sum_{tk in H_reg} LB(tk) >= min_k`` over the registered ``t0_panel``
       sub-cohort (``active_to_*`` + ``inactive_to_*``, excluding ``removed_to_*`` decoys so
       EAVS ``A1a`` external-total differencing is blocked alongside full ``T_public``). When
       no registered ``t0_panel`` transitions exist or full suppression still has slack < ``min_k``,
       adds the county to ``blackout_t0_counties`` so all ``t0_panel`` rows (1D, 2D, and
       pre-seeded zeros) are omitted on disk, preventing row-existence lower-bound leaks.
    """
    min_k = validate_min_k(min_k)
    validate_counts(td_counts)
    validate_counts(
        {
            "t1_counts": t1_counts,
            "county_t0_totals": county_t0_totals,
            "protected_t0_counts": protected_t0_counts or {},
            "protected_t1_entrant_counts": protected_t1_entrant_counts or {},
        }
    )

    t1_roles: dict[tuple[str, str, str], str] = {}
    td_roles: dict[str, dict[tuple[str, str, str, str], str]] = {name: {} for name in td_counts}
    suppressed_t0_totals: set[str] = {
        county for county, total in county_t0_totals.items() if total < min_k
    }
    blackout_t0_counties: set[str] = set()
    blackout_t1_entrant_counties: set[str] = set()
    if protected_t0_counts:
        for county, n_prot in protected_t0_counts.items():
            if 1 <= n_prot < min_k:
                suppressed_t0_totals.add(county)

    # Index non-zero keys for fast deterministic traversal.
    t1_by_county_cohort: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    for key, cnt in sorted(t1_counts.items()):
        if cnt > 0:
            t1_by_county_cohort[(key[0], key[1])].append(key)
            if cnt < min_k:
                t1_roles[key] = "primary"

    td_by_slice: dict[str, dict[tuple[str, str, str], list[tuple[str, str, str, str]]]] = {
        name: defaultdict(list) for name in td_counts
    }

    for dim_name, counts in td_counts.items():
        for key, cnt in sorted(counts.items()):
            if cnt > 0:
                county, cohort, _dim_val, trans = key
                td_by_slice[dim_name][(county, cohort, trans)].append(key)
                if cnt < min_k:
                    td_roles[dim_name][key] = "primary"

    def _mark_t1(key: tuple[str, str, str], role: str) -> bool:
        if key not in t1_roles and t1_counts.get(key, 0) > 0:
            t1_roles[key] = role
            return True
        return False

    def _mark_td(dim_name: str, key: tuple[str, str, str, str], role: str) -> bool:
        if key not in td_roles[dim_name] and td_counts[dim_name].get(key, 0) > 0:
            td_roles[dim_name][key] = role
            return True
        return False

    def _transition_lb(tk: tuple[str, str, str]) -> int:
        return max([1] + [len(td_by_slice[dim_name].get(tk, ())) for dim_name in td_by_slice])

    xsnap = (
        importlib.import_module("cross_snapshot_suppression")
        if (protected_t0_counts or protected_t1_entrant_counts or protected_margin_counts)
        else None
    )

    # Monotone fixed-point iteration.
    changed = True
    while changed:
        changed = False

        # Step 1: Within-slice 2D complementary suppression for published Table 1 cells.
        for dim_name, slice_map in td_by_slice.items():
            counts = td_counts[dim_name]
            roles = td_roles[dim_name]
            for t1_key, slice_keys in slice_map.items():
                if t1_key in t1_roles:
                    continue
                supp_vals = [counts[k] for k in slice_keys if k in roles]
                if not _stratum_needs_secondary(supp_vals, min_k=min_k):
                    continue
                unsupp = sorted(
                    (k for k in slice_keys if k not in roles),
                    key=lambda k: (counts[k], k),
                )
                for cand in unsupp:
                    if not _stratum_needs_secondary(supp_vals, min_k=min_k):
                        break
                    if _mark_td(dim_name, cand, "secondary_slice"):
                        supp_vals.append(counts[cand])
                        changed = True
                # If even suppressing the entire slice cannot achieve slack >= min_k against
                # Table 1's slice marginal, back-suppress the Table 1 cell itself!
                if _stratum_needs_secondary(supp_vals, min_k=min_k):
                    if _mark_t1(t1_key, "secondary_cross_table"):
                        changed = True

        # Step 2: Table 1 complementary suppression within every (county, cohort_group).
        for (county, cohort), grp_keys in t1_by_county_cohort.items():
            supp_vals = [t1_counts[k] for k in grp_keys if k in t1_roles]
            if not _stratum_needs_secondary(supp_vals, min_k=min_k):
                continue
            unsupp = sorted(
                (k for k in grp_keys if k not in t1_roles),
                key=lambda k: (t1_counts[k], k),
            )
            for cand in unsupp:
                if not _stratum_needs_secondary(supp_vals, min_k=min_k):
                    break
                if _mark_t1(cand, "secondary_county"):
                    supp_vals.append(t1_counts[cand])
                    changed = True
            if cohort == "t0_panel" and _stratum_needs_secondary(supp_vals, min_k=min_k):
                if county not in suppressed_t0_totals:
                    suppressed_t0_totals.add(county)
                    changed = True

        # Step 3: Propagate every Table 1 suppression to ALL 2D tables so no 2D table can
        # sum up a slice and reconstruct the hidden Table 1 total.
        for t1_key in list(t1_roles.keys()):
            for dim_name, slice_map in td_by_slice.items():
                for sk in slice_map.get(t1_key, ()):
                    if _mark_td(dim_name, sk, "secondary_cross_table"):
                        changed = True

        # Step 4: Exact hidden-transition joint slack invariant across ALL 2D dimensions.
        # For every county with published county_t0_total and hidden t0_panel transitions H,
        # enforce |H| >= 2 AND R_H - sum(LB(tk) for tk in H) >= min_k, where
        # LB(tk) = max(1, max_{dim} len(td_by_slice[dim].get(tk, []))).
        for county in sorted(county_t0_totals.keys()):
            if county in suppressed_t0_totals:
                continue
            grp_keys = t1_by_county_cohort.get((county, "t0_panel"), ())
            hidden = [tk for tk in grp_keys if tk in t1_roles]
            if not hidden:
                continue
            r_h = sum(t1_counts[tk] for tk in hidden)
            sum_lb = sum(_transition_lb(tk) for tk in hidden)
            while len(hidden) < 2 or (r_h - sum_lb) < min_k:
                cands = sorted(
                    (
                        tk
                        for tk in grp_keys
                        if tk not in t1_roles and (t1_counts[tk] - _transition_lb(tk)) > 0
                    ),
                    key=lambda tk: (t1_counts[tk], tk),
                )
                if not cands:
                    suppressed_t0_totals.add(county)
                    changed = True
                    break
                pick = cands[0]
                if _mark_t1(pick, "secondary_county"):
                    hidden.append(pick)
                    r_h += t1_counts[pick]
                    sum_lb += _transition_lb(pick)
                    changed = True
                else:
                    break

        # Steps 4b/4c: Utah MN2 external-total & status-subcohort shielding (incl. 11+1 splits).
        if xsnap is not None and xsnap.shield_protected_margins(
            t1_by_county_cohort=t1_by_county_cohort,
            t1_counts=t1_counts,
            t1_roles=t1_roles,
            suppressed_t0_totals=suppressed_t0_totals,
            blackout_t0_counties=blackout_t0_counties,
            blackout_t1_entrant_counties=blackout_t1_entrant_counties,
            transition_lb=_transition_lb,
            mark_t1=_mark_t1,
            min_k=min_k,
            protected_t0_counts=protected_t0_counts,
            protected_t1_entrant_counts=protected_t1_entrant_counts,
            protected_margin_counts=protected_margin_counts,
        ):
            changed = True

    return SuppressionPlan(
        t1_roles=t1_roles,
        td_roles=td_roles,
        suppressed_county_t0_totals=suppressed_t0_totals,
        blackout_t0_counties=blackout_t0_counties,
        blackout_t1_entrant_counties=blackout_t1_entrant_counties,
    )
