"""Cross-snapshot and protected-subcohort k>=11 suppression helpers for Partner Kit.

Pure Python stdlib + ``validation`` (zero pandas, zero network calls). Closes two classes of
differencing attacks that single-count thresholds miss:
1. ``protected = 12 (11 + 1)`` cohort/status splits where total protected voters >= min_k
   but an externally observable EAVS/file margin (``ACTIVE``, ``INACTIVE``, ``REMOVED``,
   ``OTHER``, ``registered``) holds ``1 <= n_prot < min_k``.
2. Multi-snapshot cumulative ``(t0, t_i)`` vs ``(t0, t_j)`` hidden-delta differencing across
   both visible cells and stratum hidden residuals (mirroring Wave 1C ``87c77b3``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from validation import DEFAULT_MIN_CELL_K, validate_counts, validate_min_k

T0Key = tuple[str, str, str]
TDKey = tuple[str, str, str, str]

_T0_BUCKETS: tuple[tuple[str, Callable[[str], bool]], ...] = (
    ("t0_registered", lambda tr: tr.startswith(("active_to_", "inactive_to_"))),
    ("t0_active", lambda tr: tr.startswith("active_to_")),
    ("t0_inactive", lambda tr: tr.startswith("inactive_to_")),
    ("t0_removed", lambda tr: tr.startswith("removed_to_")),
    ("t0_other", lambda tr: tr == "other_transition"),
    ("t0_t1_registered", lambda tr: tr.endswith(("_to_active", "_to_inactive"))),
    ("t0_t1_active", lambda tr: tr.endswith("_to_active")),
    ("t0_t1_inactive", lambda tr: tr.endswith("_to_inactive")),
    ("t0_total", lambda _tr: True),
)

_ENT_BUCKETS: tuple[tuple[str, Callable[[str], bool]], ...] = (
    ("ent_registered", lambda tr: tr in ("new_active", "new_inactive")),
    ("ent_active", lambda tr: tr == "new_active"),
    ("ent_inactive", lambda tr: tr == "new_inactive"),
    ("ent_removed", lambda tr: tr == "new_removed"),
    ("ent_other", lambda tr: tr == "new_other"),
    ("ent_total", lambda _tr: True),
)


def collect_protected_margin_counts(
    con: Any,
    pairs_sql: str,
) -> dict[str, dict[str, int]]:
    """Count excluded protected voters by county and externally observable status margins."""
    rows = con.execute(
        f"""
        SELECT
            t0.voter_key IS NULL AS is_entrant,
            CASE WHEN t0.voter_key IS NULL THEN t1.county_fips_2022
                 ELSE t0.county_fips_2022 END AS county,
            COALESCE(t0.norm_status, '') AS t0_status,
            COALESCE(t1.norm_status, 'DROPPED') AS t1_status,
            COUNT(*)::BIGINT AS n
        FROM {pairs_sql}
        WHERE COALESCE(t0.is_protected, FALSE) OR COALESCE(t1.is_protected, FALSE)
        GROUP BY 1, 2, 3, 4
        """
    ).fetchall()
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for is_entrant, county, t0_status, t1_status, raw_n in rows:
        if county is None:
            continue
        n = int(raw_n)
        if n <= 0:
            continue
        b = out[str(county)]
        t0_s = str(t0_status).upper()
        t1_s = str(t1_status).upper()
        if is_entrant:
            b["ent_total"] += n
            if t1_s in ("ACTIVE", "INACTIVE"):
                b["ent_registered"] += n
            if t1_s == "ACTIVE":
                b["ent_active"] += n
            elif t1_s == "INACTIVE":
                b["ent_inactive"] += n
            elif t1_s == "REMOVED":
                b["ent_removed"] += n
            else:
                b["ent_other"] += n
        else:
            b["t0_total"] += n
            if t0_s in ("ACTIVE", "INACTIVE"):
                b["t0_registered"] += n
            if t0_s == "ACTIVE":
                b["t0_active"] += n
            elif t0_s == "INACTIVE":
                b["t0_inactive"] += n
            elif t0_s == "REMOVED":
                b["t0_removed"] += n
            else:
                b["t0_other"] += n
            if t1_s in ("ACTIVE", "INACTIVE"):
                b["t0_t1_registered"] += n
            if t1_s == "ACTIVE":
                b["t0_t1_active"] += n
            elif t1_s == "INACTIVE":
                b["t0_t1_inactive"] += n
    return {county: dict(counts) for county, counts in out.items()}


def _shield_bucket(
    *,
    county: str,
    cohort: str,
    grp_keys: Sequence[T0Key],
    match_fn: Callable[[str], bool],
    t1_counts: Mapping[T0Key, int],
    t1_roles: dict[T0Key, str],
    transition_lb: Callable[[T0Key], int],
    mark_t1: Callable[[T0Key, str], bool],
    blackout_counties: set[str],
    min_k: int,
) -> bool:
    """Enforce slack >= min_k over one protected margin bucket, else blackout the cohort."""
    if county in blackout_counties:
        return False
    changed = False
    target_keys = [tk for tk in grp_keys if match_fn(tk[2])]
    if not target_keys:
        blackout_counties.add(county)
        for tk in grp_keys:
            if mark_t1(tk, "secondary_protected_margin"):
                changed = True
        return changed
    hidden = [tk for tk in target_keys if tk in t1_roles]
    r_h = sum(t1_counts[tk] for tk in hidden)
    sum_lb = sum(transition_lb(tk) for tk in hidden)
    while len(hidden) == 0 or (r_h - sum_lb) < min_k:
        cands = sorted(
            (
                tk
                for tk in target_keys
                if tk not in t1_roles and (t1_counts[tk] - transition_lb(tk)) > 0
            ),
            key=lambda tk: (t1_counts[tk], tk),
        )
        if not cands:
            blackout_counties.add(county)
            for tk in grp_keys:
                if mark_t1(tk, "secondary_protected_margin"):
                    changed = True
            break
        pick = cands[0]
        if mark_t1(pick, "secondary_protected_margin"):
            hidden.append(pick)
            r_h += t1_counts[pick]
            sum_lb += transition_lb(pick)
            changed = True
        else:
            break
    return changed


def shield_protected_margins(
    *,
    t1_by_county_cohort: Mapping[tuple[str, str], Sequence[T0Key]],
    t1_counts: Mapping[T0Key, int],
    t1_roles: dict[T0Key, str],
    suppressed_t0_totals: set[str],
    blackout_t0_counties: set[str],
    blackout_t1_entrant_counties: set[str],
    transition_lb: Callable[[T0Key], int],
    mark_t1: Callable[[T0Key, str], bool],
    min_k: int,
    protected_t0_counts: Mapping[str, int] | None = None,
    protected_t1_entrant_counts: Mapping[str, int] | None = None,
    protected_margin_counts: Mapping[str, Mapping[str, int]] | None = None,
) -> bool:
    """Apply MN2 shielding for total protected counts and every observable status sub-cohort."""
    changed = False
    if protected_t0_counts:
        for county in sorted(protected_t0_counts):
            if 1 <= int(protected_t0_counts.get(county, 0)) < min_k:
                if county not in suppressed_t0_totals:
                    suppressed_t0_totals.add(county)
                    changed = True
                changed = (
                    _shield_bucket(
                        county=county,
                        cohort="t0_panel",
                        grp_keys=t1_by_county_cohort.get((county, "t0_panel"), ()),
                        match_fn=lambda tr: tr.startswith(("active_to_", "inactive_to_")),
                        t1_counts=t1_counts,
                        t1_roles=t1_roles,
                        transition_lb=transition_lb,
                        mark_t1=mark_t1,
                        blackout_counties=blackout_t0_counties,
                        min_k=min_k,
                    )
                    or changed
                )

    if protected_t1_entrant_counts:
        for county in sorted(protected_t1_entrant_counts):
            if 1 <= int(protected_t1_entrant_counts.get(county, 0)) < min_k:
                changed = (
                    _shield_bucket(
                        county=county,
                        cohort="t1_entrants",
                        grp_keys=t1_by_county_cohort.get((county, "t1_entrants"), ()),
                        match_fn=lambda tr: tr in ("new_active", "new_inactive"),
                        t1_counts=t1_counts,
                        t1_roles=t1_roles,
                        transition_lb=transition_lb,
                        mark_t1=mark_t1,
                        blackout_counties=blackout_t1_entrant_counties,
                        min_k=min_k,
                    )
                    or changed
                )

    if protected_margin_counts:
        for county in sorted(protected_margin_counts):
            validate_counts({"protected_margin_counts": protected_margin_counts[county]})
            margins = protected_margin_counts[county]
            t0_grp = t1_by_county_cohort.get((county, "t0_panel"), ())
            t0_total_prot = int(margins.get("t0_total", 0))
            has_t0_other = any(tk[2] == "other_transition" for tk in t0_grp)
            for bucket, match_fn in _T0_BUCKETS:
                if bucket == "t0_other" and not has_t0_other and t0_total_prot < min_k:
                    continue
                if 1 <= int(margins.get(bucket, 0)) < min_k:
                    if county not in suppressed_t0_totals:
                        suppressed_t0_totals.add(county)
                        changed = True
                    changed = (
                        _shield_bucket(
                            county=county,
                            cohort="t0_panel",
                            grp_keys=t0_grp,
                            match_fn=match_fn,
                            t1_counts=t1_counts,
                            t1_roles=t1_roles,
                            transition_lb=transition_lb,
                            mark_t1=mark_t1,
                            blackout_counties=blackout_t0_counties,
                            min_k=min_k,
                        )
                        or changed
                    )
            ent_grp = t1_by_county_cohort.get((county, "t1_entrants"), ())
            for bucket, match_fn in _ENT_BUCKETS:
                if 1 <= int(margins.get(bucket, 0)) < min_k:
                    changed = (
                        _shield_bucket(
                            county=county,
                            cohort="t1_entrants",
                            grp_keys=ent_grp,
                            match_fn=match_fn,
                            t1_counts=t1_counts,
                            t1_roles=t1_roles,
                            transition_lb=transition_lb,
                            mark_t1=mark_t1,
                            blackout_counties=blackout_t1_entrant_counties,
                            min_k=min_k,
                        )
                        or changed
                    )
    return changed


@dataclass(frozen=True)
class PartnerSnapshotInput:
    """One ``(t0, t1_date)`` snapshot pair inside a cumulative multi-snapshot partner series."""

    snapshot_t1_date: str
    t1_counts: Mapping[T0Key, int]
    td_counts: Mapping[str, Mapping[TDKey, int]]
    county_t0_totals: Mapping[str, int]
    protected_t0_counts: Mapping[str, int] = field(default_factory=dict)
    protected_t1_entrant_counts: Mapping[str, int] = field(default_factory=dict)
    protected_margin_counts: Mapping[str, Mapping[str, int]] = field(default_factory=dict)


def suppress_partner_snapshot_series(
    snapshots: Sequence[PartnerSnapshotInput],
    *,
    single_snapshot_fn: Callable[..., Any],
    min_k: int = DEFAULT_MIN_CELL_K,
) -> list[Any]:
    """Enforce Wave 1C (87c77b3) cross-snapshot k>=11 suppression across a cumulative series.

    Closes:
    - Pairwise ``(t_a, t_b)`` visible cell deltas in ``[1, min_k - 1]`` on Table 1 and all 2D
      tables (suppressing the later snapshot cell and re-closing all within-snapshot constraints).
    - Pairwise ``(t_a, t_b)`` stratum hidden-delta residuals in ``[1, min_k - 1]`` using exact
      pre-suppression totals and cell values (including newly appearing rare categories and
      non-adjacent snapshot pairs).
    - Asymmetric ``county_t0_total`` and MN2 cohort-blackout exposure across snapshots sharing
      the same baseline ``t0_date``.
    """
    min_k = validate_min_k(min_k)
    if not snapshots:
        return []
    ordered = sorted(snapshots, key=lambda s: s.snapshot_t1_date)
    if len({s.snapshot_t1_date for s in ordered}) != len(ordered):
        raise ValueError("Duplicate snapshot_t1_date in cumulative partner snapshot series.")

    plans = [
        single_snapshot_fn(
            snap.t1_counts,
            snap.td_counts,
            snap.county_t0_totals,
            min_k=min_k,
            protected_t0_counts=snap.protected_t0_counts,
            protected_t1_entrant_counts=snap.protected_t1_entrant_counts,
            protected_margin_counts=snap.protected_margin_counts,
        )
        for snap in ordered
    ]

    all_t1_keys = sorted({k for s in ordered for k in s.t1_counts})
    all_dims = sorted({d for s in ordered for d in s.td_counts})
    all_td_keys = {
        d: sorted({k for s in ordered for k in s.td_counts.get(d, {})}) for d in all_dims
    }
    all_counties = sorted({c for s in ordered for c in s.county_t0_totals})

    def _reclose_snapshot(idx: int) -> bool:
        """Re-run single-snapshot 2D, marginal, and cross-table invariants over seeded roles."""
        snap = ordered[idx]
        plan = plans[idx]
        changed_local = False

        # Index non-zero keys.
        t1_by_grp: dict[tuple[str, str], list[T0Key]] = defaultdict(list)
        for k, v in sorted(snap.t1_counts.items()):
            if v > 0:
                t1_by_grp[(k[0], k[1])].append(k)
        td_by_slice: dict[str, dict[T0Key, list[TDKey]]] = {d: defaultdict(list) for d in all_dims}
        for d in all_dims:
            for k, v in sorted(snap.td_counts.get(d, {}).items()):
                if v > 0:
                    td_by_slice[d][(k[0], k[1], k[3])].append(k)

        def _lb(tk: T0Key) -> int:
            return max([1] + [len(td_by_slice[d].get(tk, ())) for d in all_dims])

        def _needs_sec(vals: Sequence[int]) -> bool:
            n = len(vals)
            return n > 0 and (n < 2 or (sum(vals) - (n - 1)) < min_k)

        def _mark_t1(k: T0Key, role: str) -> bool:
            nonlocal changed_local
            if k not in plan.t1_roles and snap.t1_counts.get(k, 0) > 0:
                plan.t1_roles[k] = role
                changed_local = True
                return True
            return False

        def _mark_td(d: str, k: TDKey, role: str) -> bool:
            nonlocal changed_local
            plan.td_roles.setdefault(d, {})
            if k not in plan.td_roles[d] and snap.td_counts.get(d, {}).get(k, 0) > 0:
                plan.td_roles[d][k] = role
                changed_local = True
                return True
            return False

        while True:
            step = False
            for d in all_dims:
                counts_d = snap.td_counts.get(d, {})
                roles_d = plan.td_roles.setdefault(d, {})
                for tk, skeys in td_by_slice[d].items():
                    if tk in plan.t1_roles:
                        continue
                    svals = [counts_d[k] for k in skeys if k in roles_d]
                    if not _needs_sec(svals):
                        continue
                    for cand in sorted(
                        (k for k in skeys if k not in roles_d),
                        key=lambda k: (counts_d[k], k),
                    ):
                        if not _needs_sec(svals):
                            break
                        if _mark_td(d, cand, "secondary_slice"):
                            svals.append(counts_d[cand])
                            step = True
                    if _needs_sec(svals):
                        step = _mark_t1(tk, "secondary_cross_table") or step

            for (county, cohort), gkeys in t1_by_grp.items():
                svals = [snap.t1_counts[k] for k in gkeys if k in plan.t1_roles]
                if not _needs_sec(svals):
                    continue
                for cand in sorted(
                    (k for k in gkeys if k not in plan.t1_roles),
                    key=lambda k: (snap.t1_counts[k], k),
                ):
                    if not _needs_sec(svals):
                        break
                    if _mark_t1(cand, "secondary_county"):
                        svals.append(snap.t1_counts[cand])
                        step = True
                if (
                    cohort == "t0_panel"
                    and _needs_sec(svals)
                    and county not in plan.suppressed_county_t0_totals
                ):
                    plan.suppressed_county_t0_totals.add(county)
                    changed_local = True
                    step = True

            for tk in list(plan.t1_roles):
                for d in all_dims:
                    for sk in td_by_slice[d].get(tk, ()):
                        step = _mark_td(d, sk, "secondary_cross_table") or step

            for county in sorted(snap.county_t0_totals):
                if county in plan.suppressed_county_t0_totals:
                    continue
                gkeys = t1_by_grp.get((county, "t0_panel"), ())
                hidden = [tk for tk in gkeys if tk in plan.t1_roles]
                if not hidden:
                    continue
                r_h = sum(snap.t1_counts[tk] for tk in hidden)
                sum_lb = sum(_lb(tk) for tk in hidden)
                while len(hidden) < 2 or (r_h - sum_lb) < (min_k - 1):
                    cands = sorted(
                        (
                            tk
                            for tk in gkeys
                            if tk not in plan.t1_roles and (snap.t1_counts[tk] - _lb(tk)) > 0
                        ),
                        key=lambda tk: (snap.t1_counts[tk], tk),
                    )
                    if not cands:
                        plan.suppressed_county_t0_totals.add(county)
                        changed_local = True
                        step = True
                        break
                    pick = cands[0]
                    if _mark_t1(pick, "secondary_county"):
                        hidden.append(pick)
                        r_h += snap.t1_counts[pick]
                        sum_lb += _lb(pick)
                        step = True
                    else:
                        break
            if not step:
                break
        return changed_local

    # Outer cross-snapshot fixed-point loop.
    changed = True
    while changed:
        changed = False

        # 1. Propagate baseline county_t0_total suppression and MN2 blackouts across snapshots.
        sup_totals_union = set().union(*(p.suppressed_county_t0_totals for p in plans))
        bo_t0_union = set().union(*(p.blackout_t0_counties for p in plans))
        bo_ent_union = set().union(*(p.blackout_t1_entrant_counties for p in plans))
        for idx, p in enumerate(plans):
            new_tot = sup_totals_union - p.suppressed_county_t0_totals
            if new_tot:
                p.suppressed_county_t0_totals.update(new_tot)
                changed = True
            new_bo_t0 = bo_t0_union - p.blackout_t0_counties
            if new_bo_t0:
                p.blackout_t0_counties.update(new_bo_t0)
                for k, v in ordered[idx].t1_counts.items():
                    if k[1] == "t0_panel" and k[0] in new_bo_t0 and v > 0:
                        p.t1_roles.setdefault(k, "secondary_protected_margin")
                changed = True
            new_bo_ent = bo_ent_union - p.blackout_t1_entrant_counties
            if new_bo_ent:
                p.blackout_t1_entrant_counties.update(new_bo_ent)
                for k, v in ordered[idx].t1_counts.items():
                    if k[1] == "t1_entrants" and k[0] in new_bo_ent and v > 0:
                        p.t1_roles.setdefault(k, "secondary_protected_margin")
                changed = True

        # 2. Pairwise Table 1 visible-cell delta suppression (0 < |v_b - v_a| < min_k).
        for key in all_t1_keys:
            if key[1] == "t0_panel" and key[0] in bo_t0_union:
                continue
            if key[1] == "t1_entrants" and key[0] in bo_ent_union:
                continue
            vis_pairs = [
                (i, ordered[i].t1_counts.get(key, 0))
                for i in range(len(ordered))
                if key not in plans[i].t1_roles and ordered[i].t1_counts.get(key, 0) > 0
            ]
            # Treat explicit published 0 as visible too (0 -> 3 leaks 3!).
            vis_all = [
                (i, ordered[i].t1_counts.get(key, 0))
                for i in range(len(ordered))
                if key not in plans[i].t1_roles
                and (
                    key in ordered[i].t1_counts
                    or (
                        key[1] == "t0_panel"
                        and key[0] in ordered[i].county_t0_totals
                        and key[0] not in bo_t0_union
                    )
                )
            ]
            if not vis_pairs:
                continue
            kept: list[tuple[int, int]] = []
            for curr_i, curr_v in vis_all:
                if any(0 < abs(curr_v - prev_v) < min_k for _, prev_v in kept):
                    if curr_v > 0:
                        plans[curr_i].t1_roles[key] = "secondary_snapshot_diff"
                        changed = True
                    else:
                        # Suppress the earlier positive snapshot cell if curr_v is 0!
                        for prev_i, prev_v in kept:
                            if 0 < prev_v < min_k or 0 < abs(curr_v - prev_v) < min_k:
                                if prev_v > 0 and key not in plans[prev_i].t1_roles:
                                    plans[prev_i].t1_roles[key] = "secondary_snapshot_diff"
                                    changed = True
                else:
                    kept.append((curr_i, curr_v))

        # 3. Pairwise Table 1 stratum hidden-delta residual check (Wave 1C Step 2b).
        for county in all_counties:
            if county in sup_totals_union or county in bo_t0_union:
                continue
            county_keys = sorted(
                {k for s in ordered for k in s.t1_counts if k[0] == county and k[1] == "t0_panel"}
            )
            for curr_i in range(len(ordered)):
                curr_snap = ordered[curr_i]
                curr_plan = plans[curr_i]
                if county not in curr_snap.county_t0_totals:
                    continue
                curr_vis = [
                    k
                    for k in county_keys
                    if k not in curr_plan.t1_roles and curr_snap.t1_counts.get(k, 0) > 0
                ]
                curr_tot = curr_snap.county_t0_totals[county]
                curr_vis_sum = sum(curr_snap.t1_counts.get(k, 0) for k in curr_vis)
                curr_hid = curr_tot - curr_vis_sum
                if curr_hid == 0 or not curr_vis:
                    continue
                for other_i in range(len(ordered)):
                    if other_i == curr_i:
                        continue
                    other_snap = ordered[other_i]
                    if county not in other_snap.county_t0_totals:
                        continue
                    other_tot = other_snap.county_t0_totals[county]
                    other_hid = other_tot - sum(other_snap.t1_counts.get(k, 0) for k in curr_vis)
                    if 0 < abs(curr_hid - other_hid) < min_k:
                        cands = sorted(
                            (
                                abs(curr_snap.t1_counts.get(k, 0) - other_snap.t1_counts.get(k, 0)),
                                curr_snap.t1_counts.get(k, 0),
                                k,
                            )
                            for k in curr_vis
                        )
                        pos = [c for c in cands if c[0] > 0]
                        pick = (pos or cands)[0][2]
                        curr_plan.t1_roles[pick] = "secondary_snapshot_diff"
                        changed = True
                        break

        # 4. Pairwise 2D table visible-cell delta suppression (0 < |v_b - v_a| < min_k).
        for d in all_dims:
            for key in all_td_keys[d]:
                if key[1] == "t0_panel" and key[0] in bo_t0_union:
                    continue
                if key[1] == "t1_entrants" and key[0] in bo_ent_union:
                    continue
                vis_all = [
                    (i, ordered[i].td_counts.get(d, {}).get(key, 0))
                    for i in range(len(ordered))
                    if key not in plans[i].td_roles.get(d, {})
                    and (key[0], key[1], key[3]) not in plans[i].t1_roles
                ]
                kept = []
                for curr_i, curr_v in vis_all:
                    if any(0 < abs(curr_v - prev_v) < min_k for _, prev_v in kept):
                        if curr_v > 0:
                            plans[curr_i].td_roles.setdefault(d, {})[key] = (
                                "secondary_snapshot_diff"
                            )
                            changed = True
                        else:
                            for prev_i, prev_v in kept:
                                if prev_v > 0 and 0 < abs(curr_v - prev_v) < min_k:
                                    plans[prev_i].td_roles.setdefault(d, {})[key] = (
                                        "secondary_snapshot_diff"
                                    )
                                    changed = True
                    else:
                        kept.append((curr_i, curr_v))

        # 5. Re-close every snapshot's internal 1D/2D/marginal/cross-table invariants.
        for idx in range(len(ordered)):
            if _reclose_snapshot(idx):
                changed = True

    return plans
