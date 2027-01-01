"""Native self-reported race mail-disparity builder with hardened k>=11 suppression.

Rebuilds NC 2024 & 2026 rows strictly from ``nc_absentee_panel.parquet`` using Issue #224's
exact NC final-decision classification (``nc_mail_aggregates.classify_nc_ballot_outcome``,
excluding ``PENDING`` / non-final ballots from rejections), while optionally carrying forward
public aggregate FL (2016/2020 primary) and SC (2026 general) rows from an existing verified
``mail_lifecycle_birdie_disparities_k11.parquet``.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import math
import os
from pathlib import Path
from typing import Any

from loguru import logger
import numpy as np
import pandas as pd

from birdie_audit import (
    BIRDIE_DISPARITIES_ALLOWLIST,
    BIRDIE_DISPARITIES_PARQUET_NAME,
    BIRDIE_DISPARITIES_SPEC,
    BIRDIE_RACE_FREE_STATES_STATUS,
    ENTITY_GRAIN,
    MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA,
    RACE_TAXONOMY_VINTAGE_LEGACY,
    RETURNED_DENOM_UNION_METRICS,
    SHARED_REJECTION_BREAKDOWN_METRICS,
    audit_k11_disparities_frame,
    validate_birdie_disparities_frame,
)
from birdie_cross_table import (
    _three_way_residual_leaks,
    county_metric_slack_violation,
    county_three_way_outside_totals,
    county_three_way_slack_violation,
    county_three_way_swe_violation,
    county_two_way_swe_violation,
    county_zero_vis_presence_violation,
    map_nc_self_reported_race,
    needs_margin_slack,
    sibling_bucket_leaks,
    summarize_sibling_nc_race,
)
from birdie_nc_counts import (
    NC_ELECTION_DATES,
    Z_95,
    _prepare_nc_domestic_mail,
    build_nc_self_reported_disparity_counts,
    classify_nc_status_series,
    compute_nc_county_domestic_totals,
    newcombe_diff_ci95_pp,
    wilson_ci95,
)
from helpers import (
    apply_arrow_schema,
    assert_odcs_arrow_parity,
    build_odcs_contract_from_parquet,
    file_sha256,
    project_allowlist_columns,
    verify_parquet_receipt,
    write_odcs_contract,
    write_parquet_with_receipt,
)
from suppression import K_SUPPRESSION_THRESHOLD, validate_k_threshold

__all__ = [
    "NC_ELECTION_DATES",
    "Z_95",
    "_prepare_nc_domestic_mail",
    "apply_k11_disparity_suppression",
    "build_mail_disparities_table",
    "build_nc_self_reported_disparity_counts",
    "classify_nc_status_series",
    "compute_nc_county_domestic_totals",
    "map_nc_self_reported_race",
    "newcombe_diff_ci95_pp",
    "run_build_birdie_disparities",
    "wilson_ci95",
]


def apply_k11_disparity_suppression(
    raw_df: pd.DataFrame,
    *,
    k_min: int = K_SUPPRESSION_THRESHOLD,
    county_totals: dict[tuple[int, str], dict[str, int]] | None = None,
    sibling_nc_race: dict[tuple[int, str, str], dict[str, Any]] | None = None,
) -> pd.DataFrame:
    """Compute rates, CIs, disparities, and enforce B1 + B2a + county-total + sibling guards."""
    k_min = validate_k_threshold(k_min)
    if raw_df.empty:
        return apply_arrow_schema(
            pd.DataFrame(columns=MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA.names),
            MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA,
        )

    out = raw_df.copy().reset_index(drop=True)
    n_rows = len(out)
    denoms_f = pd.to_numeric(out["denominator_n"], errors="coerce").to_numpy(dtype=float)
    nums = pd.to_numeric(out["numerator_n"], errors="coerce").to_numpy(dtype=float)

    suppressed = np.zeros(n_rows, dtype=bool)
    dropped = np.zeros(n_rows, dtype=bool)

    for i in range(n_rows):
        d_f = float(denoms_f[i])
        n_i = float(nums[i])
        if not np.isfinite(d_f) or not np.isfinite(n_i):
            continue
        d_i = int(d_f)
        comp_i = float(d_i) - n_i
        if (
            (0 < d_i < k_min)
            or (0.0 < n_i < float(k_min))
            or (0.0 < comp_i < float(k_min))
            or (d_i > 0 and n_i >= float(d_i))
        ):
            suppressed[i] = True

    def _is_pub(idx: int) -> bool:
        return bool(not suppressed[idx] and not dropped[idx])

    def _pick_row(candidates: list[int], *, prefer_positive_num: bool = False) -> int:
        pool = list(candidates)
        if prefer_positive_num:
            pos = [i for i in pool if np.isfinite(nums[i]) and nums[i] > 0.0]
            if pos:
                pool = pos
        pool.sort(
            key=lambda idx: (
                float(nums[idx]) if np.isfinite(nums[idx]) else float("inf"),
                float(denoms_f[idx]) if np.isfinite(denoms_f[idx]) else float("inf"),
                str(out.at[idx, "geo_id"]),
                str(out.at[idx, "race_group"]),
                str(out.at[idx, "outcome_metric"]),
            )
        )
        return pool[0]

    def _pick_row_by_denom(candidates: list[int]) -> int:
        return min(
            candidates,
            key=lambda idx: (
                float(denoms_f[idx]) if np.isfinite(denoms_f[idx]) else float("inf"),
                float(nums[idx]) if np.isfinite(nums[idx]) else float("inf"),
                str(out.at[idx, "geo_id"]),
                str(out.at[idx, "race_group"]),
            ),
        )

    within_metric_cols = [
        "Year",
        "election_type",
        "State_Abbr",
        "geo_level",
        "geo_id",
        "return_channel_scope",
        "outcome_metric",
        "estimator_method",
    ]
    within_metric_groups: list[list[int]] = [
        list(idxs)
        for idxs in out.groupby(within_metric_cols, sort=False, dropna=False).indices.values()
    ]

    geo_race_cols = [
        "Year",
        "election_type",
        "State_Abbr",
        "geo_level",
        "geo_id",
        "return_channel_scope",
        "race_group",
        "estimator_method",
    ]
    geo_race_groups: list[list[int]] = [
        list(idxs) for idxs in out.groupby(geo_race_cols, sort=False, dropna=False).indices.values()
    ]

    state_metric_race_cols = [
        "Year",
        "election_type",
        "State_Abbr",
        "return_channel_scope",
        "outcome_metric",
        "race_group",
        "estimator_method",
    ]
    state_metric_race_groups: list[list[int]] = [
        list(idxs)
        for idxs in out.groupby(state_metric_race_cols, sort=False, dropna=False).indices.values()
    ]

    is_union_mask = out["outcome_metric"].astype(str).isin(RETURNED_DENOM_UNION_METRICS)
    union_df = out[is_union_mask]
    shared_unit_by_key: dict[tuple[Any, ...], list[int]] = {
        key: [int(union_df.index[pos]) for pos in idxs]
        for key, idxs in union_df.groupby(geo_race_cols, sort=False, dropna=False).indices.items()
    }
    is_rej_mask = out["outcome_metric"].astype(str).isin(SHARED_REJECTION_BREAKDOWN_METRICS)
    rej_df = out[is_rej_mask]
    rej_only_unit_by_key: dict[tuple[Any, ...], list[int]] = {
        key: [int(rej_df.index[pos]) for pos in idxs]
        for key, idxs in rej_df.groupby(geo_race_cols, sort=False, dropna=False).indices.items()
    }
    shared_by_geo: dict[tuple[Any, ...], list[tuple[Any, ...]]] = {}
    shared_by_state_race: dict[tuple[Any, ...], list[tuple[Any, ...]]] = {}
    for uk in shared_unit_by_key:
        shared_by_geo.setdefault((uk[0], uk[1], uk[2], uk[3], uk[4], uk[5], uk[7]), []).append(uk)
        shared_by_state_race.setdefault((uk[0], uk[1], uk[2], uk[5], uk[6], uk[7]), []).append(uk)

    def _unit_denom(uk: tuple[Any, ...]) -> float:
        vals = [float(denoms_f[i]) for i in shared_unit_by_key[uk] if np.isfinite(denoms_f[i])]
        return max(vals) if vals else 0.0

    def _unit_visible(uk: tuple[Any, ...]) -> bool:
        return any(_is_pub(i) for i in shared_unit_by_key[uk])

    def _unit_has_active(uk: tuple[Any, ...]) -> bool:
        return any(not dropped[i] for i in shared_unit_by_key[uk])

    def _suppress_unit(uk: tuple[Any, ...]) -> bool:
        did = False
        for i in shared_unit_by_key[uk]:
            if not suppressed[i]:
                suppressed[i] = True
                did = True
        return did

    def _pick_unit_by_denom(uks: list[tuple[Any, ...]]) -> tuple[Any, ...]:
        return min(
            uks,
            key=lambda uk: (
                _unit_denom(uk),
                sum(float(nums[i]) for i in shared_unit_by_key[uk] if np.isfinite(nums[i])),
                str(uk[4]),
                str(uk[6]),
            ),
        )

    swe_by_county: dict[tuple[int, str], list[tuple[str, int | None, int | None, int | None]]] = {}
    swe_by_state_race: dict[
        tuple[Any, ...], list[tuple[str, str, int | None, int | None, int | None]]
    ] = {}
    for idxs in geo_race_groups:
        rep = idxs[0]
        m2i = {str(out.at[i, "outcome_metric"]): i for i in idxs}
        sig_i = m2i.get("rej_signature_mismatch_rate")
        env_i = m2i.get("rej_objective_envelope_rate")
        cure_i = m2i.get("cure_completion_rate")
        if sig_i is None and env_i is None and cure_i is None:
            continue
        gl_s = str(out.at[rep, "geo_level"])
        gid_s = str(out.at[rep, "geo_id"])
        rg_s = str(out.at[rep, "race_group"])
        if gl_s == "county":
            swe_by_county.setdefault((int(out.at[rep, "Year"]), gid_s), []).append(
                (rg_s, sig_i, env_i, cure_i)
            )
        sr_key = (
            int(out.at[rep, "Year"]),
            str(out.at[rep, "election_type"]),
            str(out.at[rep, "State_Abbr"]),
            str(out.at[rep, "return_channel_scope"]),
            rg_s,
            str(out.at[rep, "estimator_method"]),
        )
        swe_by_state_race.setdefault(sr_key, []).append((gl_s, gid_s, sig_i, env_i, cure_i))

    converged = False
    for _ in range(100):
        changed = False

        # B2a + HIGH-1 + R2-HIGH-2 + R3-HIGH-2/3: Cross-measure & sibling nc_race differencing.
        for idxs in geo_race_groups:
            m2i = {str(out.at[i, "outcome_metric"]): i for i in idxs}
            rej_present = [m2i[m] for m in SHARED_REJECTION_BREAKDOWN_METRICS if m in m2i]
            pub_rej = [i for i in rej_present if _is_pub(i)]
            ret_d = float(denoms_f[pub_rej[0]]) if pub_rej else None

            arr_idx = m2i.get("late_arrival_t3_t0_share")
            cure_idx = m2i.get("cure_completion_rate")
            # HIGH-1: when all present rej_* metrics are hidden, co-suppress arrival and cure.
            if rej_present and not pub_rej:
                for dep_idx in (arr_idx, cure_idx):
                    if dep_idx is not None and _is_pub(dep_idx):
                        suppressed[dep_idx] = True
                        changed = True

            # R2-HIGH-2 + R3-HIGH-2/3: Cross-table differencing vs nc_mail_arrival_county_race_k11.
            rep = idxs[0]
            if (
                sibling_nc_race is not None
                and str(out.at[rep, "State_Abbr"]) == "NC"
                and str(out.at[rep, "geo_level"]) == "county"
            ):
                yr_r, cf_r, rg_r = (
                    int(out.at[rep, "Year"]),
                    str(out.at[rep, "geo_id"]),
                    str(out.at[rep, "race_group"]),
                )
                sib = sibling_nc_race.get((yr_r, cf_r, rg_r)) or sibling_nc_race.get(
                    (yr_r, cf_r, "ALL_SUPPRESSED")
                )
                if sib is not None:
                    late_idx = m2i.get("rej_postal_late_rate")
                    sig_idx = m2i.get("rej_signature_mismatch_rate")
                    env_idx = m2i.get("rej_objective_envelope_rate")
                    arr_vis = arr_idx is not None and _is_pub(arr_idx)
                    cure_vis = cure_idx is not None and _is_pub(cure_idx)
                    sib_leaks = sibling_bucket_leaks(
                        sib=sib,
                        ret_d=ret_d,
                        arr_d=float(denoms_f[arr_idx]) if arr_vis and arr_idx is not None else None,
                        arr_n=float(nums[arr_idx]) if arr_vis and arr_idx is not None else None,
                        late_n=float(nums[late_idx])
                        if late_idx is not None and _is_pub(late_idx)
                        else None,
                        cured_n=float(nums[cure_idx])
                        if cure_vis and cure_idx is not None
                        else None,
                        cure_d=float(denoms_f[cure_idx])
                        if cure_vis and cure_idx is not None
                        else None,
                        sig_n=float(nums[sig_idx])
                        if sig_idx is not None and _is_pub(sig_idx)
                        else None,
                        env_n=float(nums[env_idx])
                        if env_idx is not None and _is_pub(env_idx)
                        else None,
                        late_suppressed=late_idx is not None and not _is_pub(late_idx),
                        sig_suppressed=sig_idx is not None and not _is_pub(sig_idx),
                        env_suppressed=env_idx is not None and not _is_pub(env_idx),
                        k_min=k_min,
                    )
                    if "ret" in sib_leaks:
                        for ri in (*rej_present, arr_idx, cure_idx):
                            if ri is not None and _is_pub(ri):
                                suppressed[ri] = True
                                changed = True
                    if "arr" in sib_leaks and arr_idx is not None and _is_pub(arr_idx):
                        suppressed[arr_idx] = True
                        changed = True
                    if "late" in sib_leaks and late_idx is not None and _is_pub(late_idx):
                        suppressed[late_idx] = True
                        changed = True
                    if (
                        sib_leaks & {"cured", "cure_swe", "cure_rej_sum", "cure_rej_part"}
                        and cure_idx is not None
                        and _is_pub(cure_idx)
                    ):
                        suppressed[cure_idx] = True
                        changed = True
                    if "swe" in sib_leaks and sig_idx is not None and env_idx is not None:
                        target_swe = _pick_row([sig_idx, env_idx], prefer_positive_num=True)
                        if _is_pub(target_swe):
                            suppressed[target_swe] = True
                            changed = True
                    if "env_only" in sib_leaks and env_idx is not None and _is_pub(env_idx):
                        suppressed[env_idx] = True
                        changed = True
                    if "sig_only" in sib_leaks and sig_idx is not None and _is_pub(sig_idx):
                        suppressed[sig_idx] = True
                        changed = True
                    if "rej_sum" in sib_leaks or "rej_part" in sib_leaks:
                        pub_parts = [i for i in rej_present if _is_pub(i)]
                        if pub_parts:
                            suppressed[_pick_row(pub_parts, prefer_positive_num=True)] = True
                            changed = True
                    pub_rej = [i for i in rej_present if _is_pub(i)]
                    ret_d = float(denoms_f[pub_rej[0]]) if pub_rej else None

            arr_d = float(denoms_f[arr_idx]) if arr_idx is not None and _is_pub(arr_idx) else None
            if (
                ret_d is not None
                and arr_d is not None
                and arr_idx is not None
                and 0.0 < abs(ret_d - arr_d) < float(k_min)
            ):
                suppressed[arr_idx] = True
                arr_d = None
                changed = True

            if cure_idx is not None and _is_pub(cure_idx):
                cd, cn = float(denoms_f[cure_idx]), float(nums[cure_idx])
                sig_idx = m2i.get("rej_signature_mismatch_rate")
                env_idx = m2i.get("rej_objective_envelope_rate")
                sig_n = float(nums[sig_idx]) if sig_idx is not None and _is_pub(sig_idx) else None
                env_n = float(nums[env_idx]) if env_idx is not None and _is_pub(env_idx) else None
                cure_leak = (
                    (ret_d is not None and 0.0 < abs(ret_d - cd) < float(k_min))
                    or (arr_d is not None and 0.0 < abs(arr_d - cd) < float(k_min))
                    or (
                        env_n is not None
                        and (
                            0.0 < (cd - cn - env_n) < float(k_min)
                            or 0.0 < (cd - env_n) < float(k_min)
                            or (sig_idx is not None and sig_n is None and cd - cn - env_n >= -1e-9)
                        )
                    )
                    or (
                        sig_n is not None
                        and (
                            0.0 < (cd - cn - sig_n) < float(k_min)
                            or 0.0 < (cd - sig_n) < float(k_min)
                            or (env_idx is not None and env_n is None and cd - cn - sig_n >= -1e-9)
                        )
                    )
                    or (
                        sig_n is not None
                        and env_n is not None
                        and (
                            0.0 < (cd - cn - sig_n - env_n) < float(k_min)
                            or 0.0 < (cd - sig_n - env_n) < float(k_min)
                        )
                    )
                )
                if cure_leak:
                    suppressed[cure_idx] = True
                    changed = True

        # B1 + HIGH-1 + HIGH-2: 4-metric union across races within geography + county total slack.
        for geo_key, uks in shared_by_geo.items():
            active_u = [uk for uk in uks if _unit_has_active(uk)]
            if len(active_u) >= 2:
                hid_u = [uk for uk in active_u if not _unit_visible(uk)]
                vis_u = [uk for uk in active_u if _unit_visible(uk)]
                if len(hid_u) == 1 and vis_u and _suppress_unit(_pick_unit_by_denom(vis_u)):
                    changed = True
            if county_totals is not None and geo_key[3] == "county":
                yr_i, cf_s = int(geo_key[0]), str(geo_key[4])
                ct = county_totals.get((yr_i, cf_s))
                if ct is not None:
                    vis_u = [uk for uk in active_u if _unit_visible(uk)]
                    n_hid = len(active_u) - len(vis_u)
                    if vis_u:
                        vis_sum = sum(_unit_denom(uk) for uk in vis_u)
                        union_bad = any(
                            float(ct.get(tk, 0)) > 0
                            and needs_margin_slack(float(ct[tk]) - vis_sum, n_hid, k_min)
                            for tk in ("returned", "dated_rtn", "dated_valid")
                        )
                        if not union_bad and sibling_nc_race is not None:
                            vis_rgs = {str(uk[6]) for uk in vis_u}
                            out_sib = county_three_way_outside_totals(
                                year=yr_i,
                                county_fips=cf_s,
                                visible_birdie_rgs=vis_rgs,
                                sibling_nc_race=sibling_nc_race,
                            )
                            union_bad = any(
                                float(ct.get(tk, 0)) > 0
                                and _three_way_residual_leaks(
                                    float(ct[tk]),
                                    vis_sum,
                                    float(out_sib["vis_ret"]),
                                    int(out_sib["hid_ret"]),
                                    n_hid,
                                    k_min,
                                )
                                for tk in ("returned", "dated_rtn", "dated_valid")
                            )
                        if union_bad and _suppress_unit(_pick_unit_by_denom(vis_u)):
                            changed = True

        # B1 + HIGH-1 + HIGH-3: 4-metric union across counties + state-vs-county slack.
        for uks in shared_by_state_race.values():
            c_units = [uk for uk in uks if uk[3] == "county"]
            s_units = [uk for uk in uks if uk[3] == "state"]
            s_unit = s_units[0] if s_units else None
            vis_c = [uk for uk in c_units if _unit_visible(uk)]
            unpub_c = [uk for uk in c_units if not _unit_visible(uk)]
            active_hid_c = [uk for uk in unpub_c if _unit_has_active(uk)]

            if (
                len(c_units) == 1
                and len(unpub_c) == 1
                and s_unit is not None
                and _unit_visible(s_unit)
            ):
                if _suppress_unit(s_unit):
                    changed = True
            elif len(c_units) >= 2 and (len(unpub_c) == 1 or len(active_hid_c) == 1):
                if vis_c and _suppress_unit(_pick_unit_by_denom(vis_c)):
                    changed = True
                    vis_c = [uk for uk in c_units if _unit_visible(uk)]
                    unpub_c = [uk for uk in c_units if not _unit_visible(uk)]
                    active_hid_c = [uk for uk in unpub_c if _unit_has_active(uk)]

            if s_unit is not None and _unit_visible(s_unit) and unpub_c:
                rem_d = _unit_denom(s_unit) - sum(_unit_denom(uk) for uk in vis_c)
                if needs_margin_slack(rem_d, max(len(unpub_c), len(active_hid_c)), k_min):
                    if vis_c:
                        if _suppress_unit(_pick_unit_by_denom(vis_c)):
                            changed = True
                    elif _suppress_unit(s_unit):
                        changed = True

        # Dim 1 + HIGH-2: Within (geo, metric) across race_group + county-total slack.
        for idxs in within_metric_groups:
            active = [i for i in idxs if not dropped[i]]
            if not active:
                continue
            if len(active) == 1:
                if suppressed[active[0]]:
                    dropped[active[0]] = True
                    changed = True
                continue
            sup_in = [i for i in active if suppressed[i]]
            pub_in = [i for i in active if not suppressed[i]]
            if len(sup_in) == 1 and pub_in:
                suppressed[_pick_row(pub_in, prefer_positive_num=True)] = True
                changed = True
                pub_in = [i for i in active if not suppressed[i]]
                sup_in = [i for i in active if suppressed[i]]
            if county_totals is not None and str(out.at[active[0], "geo_level"]) == "county":
                metric = str(out.at[active[0], "outcome_metric"])
                yr_i, cf_s = int(out.at[active[0], "Year"]), str(out.at[active[0], "geo_id"])
                ct = county_totals.get((yr_i, cf_s))
                if ct is not None and not pub_in:
                    unk_sib = (
                        sibling_nc_race.get((yr_i, cf_s, "unknown"))
                        if sibling_nc_race is not None
                        else None
                    )
                    if county_zero_vis_presence_violation(
                        metric=metric, ct=ct, n_hid=len(sup_in), k_min=k_min, unknown_sib=unk_sib
                    ):
                        for i in active:
                            dropped[i] = True
                        changed = True
                elif ct is not None and pub_in:
                    vis_den = sum(float(denoms_f[i]) for i in pub_in)
                    vis_num = sum(float(nums[i]) for i in pub_in)
                    viol = county_metric_slack_violation(
                        metric=metric,
                        ct=ct,
                        vis_den=vis_den,
                        vis_num=vis_num,
                        n_hid=len(sup_in),
                        k_min=k_min,
                    )
                    if viol is None and sibling_nc_race is not None:
                        viol = county_three_way_slack_violation(
                            metric=metric,
                            year=yr_i,
                            county_fips=cf_s,
                            ct=ct,
                            visible_birdie_rgs={str(out.at[i, "race_group"]) for i in pub_in},
                            vis_den=vis_den,
                            vis_num=vis_num,
                            n_hid_birdie=len(sup_in),
                            sibling_nc_race=sibling_nc_race,
                            k_min=k_min,
                        )
                    if viol == "denom":
                        suppressed[_pick_row_by_denom(pub_in)] = True
                        changed = True
                    elif viol == "num":
                        pos_n = [i for i in pub_in if np.isfinite(nums[i]) and nums[i] > 0.0]
                        if pos_n:
                            suppressed[_pick_row(pos_n, prefer_positive_num=True)] = True
                        else:
                            for i in pub_in:
                                suppressed[i] = True
                        changed = True
                    elif viol == "comp":
                        pos_c = [i for i in pub_in if (float(denoms_f[i]) - float(nums[i])) > 0.0]
                        if pos_c:
                            suppressed[_pick_row_by_denom(pos_c)] = True
                        else:
                            for i in pub_in:
                                suppressed[i] = True
                        changed = True

        def _eff_swe(
            label: str, si: int | None, ei: int | None, ci: int | None
        ) -> tuple[str, float, int | None, int | None, int | None] | None:
            se_pub = si is not None and ei is not None and _is_pub(si) and _is_pub(ei)
            c_pub = ci is not None and _is_pub(ci)
            if se_pub and si is not None and ei is not None:
                return (label, float(nums[si]) + float(nums[ei]), si, ei, ci if c_pub else None)
            if c_pub and ci is not None:
                return (label, float(denoms_f[ci]) - float(nums[ci]), None, None, ci)
            return None

        def _hide_swe(si: int | None, ei: int | None, ci: int | None) -> bool:
            did_h = False
            if ci is not None and _is_pub(ci):
                suppressed[ci] = True
                did_h = True
            if si is not None and ei is not None:
                t_idx = _pick_row([si, ei], prefer_positive_num=True)
                if _is_pub(t_idx):
                    suppressed[t_idx] = True
                    did_h = True
            return did_h

        # R3-HIGH-1 + R4-HIGH-1: 2-way & 3-way county effective SWE (sig+env or cure_d-cure_n).
        if county_totals is not None:
            for (yr_i, cf_s), entries in swe_by_county.items():
                ct = county_totals.get((yr_i, cf_s))
                if ct is None:
                    continue
                active_e = [
                    e for e in entries if any(i is not None and not dropped[i] for i in e[1:])
                ]
                pub_swe = [x for rg, si, ei, ci in active_e if (x := _eff_swe(rg, si, ei, ci))]
                if not pub_swe:
                    continue
                vis_swe_sum = sum(x[1] for x in pub_swe)
                n_hid_swe = len(active_e) - len(pub_swe)
                swe_bad = county_two_way_swe_violation(
                    ct=ct, vis_swe=vis_swe_sum, n_hid_birdie=n_hid_swe, k_min=k_min
                ) or (
                    sibling_nc_race is not None
                    and county_three_way_swe_violation(
                        year=yr_i,
                        county_fips=cf_s,
                        ct=ct,
                        visible_swe_rgs={x[0] for x in pub_swe},
                        vis_swe=vis_swe_sum,
                        n_hid_birdie=n_hid_swe,
                        sibling_nc_race=sibling_nc_race,
                        k_min=k_min,
                    )
                )
                if swe_bad:
                    pos_e = [x for x in pub_swe if x[1] > 0.0]
                    _, _, si_c, ei_c, ci_c = min(pos_e or pub_swe, key=lambda x: (x[1], x[0]))
                    if _hide_swe(si_c, ei_c, ci_c):
                        changed = True

        # R5-HIGH-1: State-vs-county effective SWE (sig+env or cure_d-cure_n) slack guard.
        for entries_sr in swe_by_state_race.values():
            c_ent = [e for e in entries_sr if e[0] == "county"]
            s_ent = [e for e in entries_sr if e[0] == "state"]
            if not s_ent or not c_ent:
                continue
            s_eff = _eff_swe("state", s_ent[0][2], s_ent[0][3], s_ent[0][4])
            if s_eff is None:
                continue
            vis_c_swe = [x for _, gid_c, si, ei, ci in c_ent if (x := _eff_swe(gid_c, si, ei, ci))]
            n_hid_c = len(c_ent) - len(vis_c_swe)
            rem_swe = s_eff[1] - sum(x[1] for x in vis_c_swe)
            if n_hid_c > 0 and (n_hid_c == 1 or needs_margin_slack(rem_swe, n_hid_c, k_min)):
                pos_c = [x for x in vis_c_swe if x[1] > 0.0]
                target_e = min(pos_c, key=lambda x: (x[1], x[0])) if pos_c else s_eff
                if _hide_swe(target_e[2], target_e[3], target_e[4]):
                    changed = True

        # Dim 2 + HIGH-3 + LOW-1: Across counties per metric + state-vs-county slack.
        for idxs in state_metric_race_groups:
            c_idxs = [i for i in idxs if str(out.at[i, "geo_level"]) == "county"]
            s_idxs = [i for i in idxs if str(out.at[i, "geo_level"]) == "state"]
            s_idx = s_idxs[0] if s_idxs else None
            pub_c = [i for i in c_idxs if _is_pub(i)]
            unpub_all = [i for i in c_idxs if not _is_pub(i)]
            sup_vis = [i for i in c_idxs if suppressed[i] and not dropped[i]]

            if len(c_idxs) == 1 and len(unpub_all) == 1 and s_idx is not None and _is_pub(s_idx):
                suppressed[s_idx] = True
                changed = True
            elif len(c_idxs) >= 2 and (len(unpub_all) == 1 or len(sup_vis) == 1) and pub_c:
                suppressed[_pick_row(pub_c, prefer_positive_num=True)] = True
                changed = True
                pub_c = [i for i in c_idxs if _is_pub(i)]
                unpub_all = [i for i in c_idxs if not _is_pub(i)]

            if s_idx is not None and _is_pub(s_idx) and unpub_all:
                n_unpub = len(unpub_all)
                st_d, st_n = float(denoms_f[s_idx]), float(nums[s_idx])
                rem_d = st_d - sum(float(denoms_f[i]) for i in pub_c)
                rem_n = st_n - sum(float(nums[i]) for i in pub_c)
                rem_c = (st_d - st_n) - sum(float(denoms_f[i]) - float(nums[i]) for i in pub_c)
                if needs_margin_slack(rem_d, n_unpub, k_min):
                    suppressed[_pick_row_by_denom(pub_c) if pub_c else s_idx] = True
                    changed = True
                elif needs_margin_slack(rem_n, n_unpub, k_min):
                    pos_n = [i for i in pub_c if np.isfinite(nums[i]) and nums[i] > 0.0]
                    suppressed[_pick_row(pos_n, prefer_positive_num=True) if pos_n else s_idx] = (
                        True
                    )
                    changed = True
                elif needs_margin_slack(rem_c, n_unpub, k_min):
                    pos_c = [i for i in pub_c if (float(denoms_f[i]) - float(nums[i])) > 0.0]
                    target = _pick_row_by_denom(pos_c) if pos_c else s_idx
                    suppressed[target] = True
                    changed = True

        # Dim 3: Across shared-denominator rejection metrics within each (geo, race).
        for unit_idxs in rej_only_unit_by_key.values():
            active = [i for i in unit_idxs if not dropped[i]]
            if len(active) < 2:
                continue
            sup_in = [i for i in active if suppressed[i]]
            pub_in = [i for i in active if not suppressed[i]]
            if len(sup_in) == 1 and pub_in:
                suppressed[_pick_row(pub_in, prefer_positive_num=True)] = True
                changed = True

        if not changed:
            converged = True
            break

    if not converged:
        raise RuntimeError("k11 complementary suppression did not converge")

    rate_est = np.full(n_rows, np.nan, dtype=float)
    rate_se = np.full(n_rows, np.nan, dtype=float)
    rate_lo = np.full(n_rows, np.nan, dtype=float)
    rate_hi = np.full(n_rows, np.nan, dtype=float)
    disp_pp = np.full(n_rows, np.nan, dtype=float)
    disp_lo = np.full(n_rows, np.nan, dtype=float)
    disp_hi = np.full(n_rows, np.nan, dtype=float)

    for i in range(n_rows):
        if (
            not _is_pub(i)
            or not np.isfinite(denoms_f[i])
            or denoms_f[i] <= 0.0
            or not np.isfinite(nums[i])
        ):
            continue
        d_i = int(denoms_f[i])
        p = min(max(nums[i] / float(d_i), 0.0), 1.0)
        lo, hi = wilson_ci95(nums[i], d_i)
        rate_est[i] = round(p, 6)
        rate_se[i] = round(math.sqrt(p * (1.0 - p) / float(d_i)), 6)
        rate_lo[i] = round(lo, 6)
        rate_hi[i] = round(hi, 6)

    for idxs in within_metric_groups:
        white_idx = next(
            (i for i in idxs if str(out.at[i, "race_group"]) == "white_nh"),
            None,
        )
        if white_idx is None or not _is_pub(white_idx) or not np.isfinite(rate_est[white_idx]):
            continue
        p0, l0, u0 = (
            float(rate_est[white_idx]),
            float(rate_lo[white_idx]),
            float(rate_hi[white_idx]),
        )
        for i in idxs:
            if i == white_idx or not _is_pub(i) or not np.isfinite(rate_est[i]):
                continue
            d_pp, d_lo, d_hi = newcombe_diff_ci95_pp(
                float(rate_est[i]), float(rate_lo[i]), float(rate_hi[i]), p0, l0, u0
            )
            disp_pp[i] = round(d_pp, 4)
            disp_lo[i] = round(d_lo, 4)
            disp_hi[i] = round(d_hi, 4)

    out["denominator_n"] = pd.Series(
        [
            pd.NA if (suppressed[i] or not np.isfinite(denoms_f[i])) else int(denoms_f[i])
            for i in range(n_rows)
        ],
        dtype="Int64",
    )
    out["numerator_n"] = np.where(suppressed, np.nan, nums)
    out["rate_est"] = rate_est
    out["rate_se_dual_bootstrap"] = rate_se
    out["rate_ci95_lo"] = rate_lo
    out["rate_ci95_hi"] = rate_hi
    out["disparity_vs_white_pp"] = disp_pp
    out["disparity_ci95_lo_pp"] = disp_lo
    out["disparity_ci95_hi_pp"] = disp_hi
    out["is_k11_suppressed"] = suppressed
    out["suppression_reason"] = np.where(suppressed, "k11_suppressed", "none")

    out = out[~dropped].copy()
    out = out.sort_values(
        [
            "State_Abbr",
            "Year",
            "election_type",
            "geo_level",
            "geo_id",
            "outcome_metric",
            "race_group",
        ],
        kind="mergesort",
    ).reset_index(drop=True)
    return apply_arrow_schema(out, MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA)


def build_mail_disparities_table(
    *,
    nc_panel_df: pd.DataFrame | None = None,
    carry_non_nc_df: pd.DataFrame | None = None,
    sibling_nc_race_df: pd.DataFrame | None = None,
    k_min: int = K_SUPPRESSION_THRESHOLD,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Rebuild NC from panel and combine with carried-forward non-NC (FL/SC) aggregate rows."""
    frames: list[pd.DataFrame] = []
    county_totals: dict[tuple[int, str], dict[str, int]] | None = None
    sibling_summary: dict[tuple[int, str, str], dict[str, Any]] | None = (
        summarize_sibling_nc_race(sibling_nc_race_df)
        if sibling_nc_race_df is not None and not sibling_nc_race_df.empty
        else None
    )
    if nc_panel_df is not None and not nc_panel_df.empty:
        county_totals = compute_nc_county_domestic_totals(nc_panel_df)
        nc_raw = build_nc_self_reported_disparity_counts(nc_panel_df)
        if not nc_raw.empty:
            frames.append(
                apply_k11_disparity_suppression(
                    nc_raw,
                    k_min=k_min,
                    county_totals=county_totals,
                    sibling_nc_race=sibling_summary,
                )
            )

    if carry_non_nc_df is not None and not carry_non_nc_df.empty:
        non_nc = carry_non_nc_df[carry_non_nc_df["State_Abbr"].astype(str) != "NC"].copy()
        if not non_nc.empty:
            non_nc = project_allowlist_columns(non_nc, BIRDIE_DISPARITIES_ALLOWLIST, strict=True)
            frames.append(apply_arrow_schema(non_nc, MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA))

    if not frames:
        empty_df = apply_arrow_schema(
            pd.DataFrame(columns=MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA.names),
            MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA,
        )
        return empty_df, audit_k11_disparities_frame(
            empty_df,
            k_min=k_min,
            county_totals=county_totals,
            sibling_nc_race=sibling_summary,
        )

    combined = pd.concat(frames, ignore_index=True)
    combined = combined.sort_values(
        [
            "State_Abbr",
            "Year",
            "election_type",
            "geo_level",
            "geo_id",
            "outcome_metric",
            "race_group",
        ],
        kind="mergesort",
    ).reset_index(drop=True)
    return validate_birdie_disparities_frame(
        combined,
        k_min=k_min,
        county_totals=county_totals,
        sibling_nc_race=sibling_summary,
    )


def run_build_birdie_disparities(
    *,
    nc_panel_path: Path,
    out_dir: Path,
    carry_non_nc_path: Path | None = None,
    sibling_nc_race_path: Path | None = None,
    k_min: int = K_SUPPRESSION_THRESHOLD,
) -> tuple[Path, dict[str, int]]:
    """Build verified ``mail_lifecycle_birdie_disparities_k11.parquet`` + receipt + ODCS."""
    if not nc_panel_path.is_file():
        raise FileNotFoundError(f"Missing NC absentee panel: {nc_panel_path}")

    raw_shas: dict[str, str] = {"nc_absentee_panel.parquet": file_sha256(nc_panel_path)}
    nc_df = pd.read_parquet(
        nc_panel_path,
        columns=[
            "election_year",
            "county_fips_2022",
            "race",
            "ethnicity",
            "voting_method",
            "ballot_status",
            "ballot_send_dt",
            "ballot_rtn_dt",
            "uocava_flag",
        ],
    )

    carry_df: pd.DataFrame | None = None
    if carry_non_nc_path is not None:
        if not carry_non_nc_path.is_file():
            raise FileNotFoundError(f"Missing carry-non-NC Parquet: {carry_non_nc_path}")
        raw_shas["carry_non_nc_birdie.parquet"] = file_sha256(carry_non_nc_path)
        carry_df = pd.read_parquet(carry_non_nc_path)

    sibling_df: pd.DataFrame | None = None
    if sibling_nc_race_path is not None:
        if not sibling_nc_race_path.is_file():
            raise FileNotFoundError(f"Missing sibling NC race Parquet: {sibling_nc_race_path}")
        raw_shas["nc_mail_arrival_county_race_k11.parquet"] = file_sha256(sibling_nc_race_path)
        sibling_df = pd.read_parquet(sibling_nc_race_path)

    disp_df, audit = build_mail_disparities_table(
        nc_panel_df=nc_df,
        carry_non_nc_df=carry_df,
        sibling_nc_race_df=sibling_df,
        k_min=k_min,
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    out_pq = out_dir / BIRDIE_DISPARITIES_PARQUET_NAME
    target_pq, _ = write_parquet_with_receipt(
        disp_df,
        out_pq,
        source_urls=[
            "https://s3.amazonaws.com/dl.ncsbe.gov/ENRS/",
            "https://github.com/MEDSL/healthy_elections",
            "https://scvotes.gov/",
        ],
        entity_grain=ENTITY_GRAIN,
        tier="C",
        raw_sha256=raw_shas,
        extra_meta={
            "states_covered": sorted(disp_df["State_Abbr"].unique().tolist()),
            "race_taxonomy_vintage": RACE_TAXONOMY_VINTAGE_LEGACY,
            "birdie_race_free_states_status": BIRDIE_RACE_FREE_STATES_STATUS,
            "lost_votes_understatement_flag": True,
            "k11_audit": audit,
        },
    )
    verify_parquet_receipt(target_pq)

    odcs_contract = build_odcs_contract_from_parquet(target_pq, BIRDIE_DISPARITIES_SPEC)
    assert_odcs_arrow_parity(target_pq, odcs_contract)
    write_odcs_contract(odcs_contract, out_dir / "mail_lifecycle_birdie_disparities_k11.odcs.json")

    states_list = sorted(disp_df["State_Abbr"].unique().tolist())
    logger.success(
        f"Wrote {BIRDIE_DISPARITIES_PARQUET_NAME}: {len(disp_df):,} rows across {states_list}, "
        f"published={audit['published_rows']:,}, suppressed={audit['suppressed_rows']:,}, "
        "zero_leaks_verified=True"
    )
    return target_pq, audit


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Build native hardened k>=11 mail_lifecycle_birdie_disparities_k11 Parquet."
    )
    corpora_root = Path.home() / "Work" / "corpora"
    parser.add_argument(
        "--nc-panel",
        type=Path,
        default=Path(
            os.environ.get(
                "NC_ABSENTEE_PANEL_PATH",
                str(corpora_root / "private_voter_panel" / "nc_absentee_panel.parquet"),
            )
        ),
        help="Path to private nc_absentee_panel.parquet.",
    )
    parser.add_argument(
        "--carry-non-nc",
        type=Path,
        default=None,
        help="Optional verified birdie disparities Parquet to carry FL/SC rows.",
    )
    parser.add_argument(
        "--sibling-nc-race",
        type=Path,
        default=None,
        help="Optional sibling nc_mail_arrival_county_race_k11 Parquet for cross-table guard.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Output directory for mail_lifecycle_birdie_disparities_k11.parquet + receipt + ODCS.",
    )
    args = parser.parse_args(argv)
    run_build_birdie_disparities(
        nc_panel_path=args.nc_panel,
        out_dir=args.out_dir,
        carry_non_nc_path=args.carry_non_nc,
        sibling_nc_race_path=args.sibling_nc_race,
    )


if __name__ == "__main__":
    main()
