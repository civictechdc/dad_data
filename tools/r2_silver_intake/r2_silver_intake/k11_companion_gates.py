"""PyArrow-only k>=11 gates for NC early-vote daily and Sentinel anomaly cross-table checks."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from ._k11_strata_margins import _finite_float, _is_present_value, _needs_margin_slack

DEFAULT_K11_THRESHOLD = 11
_NC_REQUIRED_COLS = (
    "county_fips_2022",
    "election_dt",
    "site_name",
    "ballot_rtn_dt",
    "total_checkins",
    "sdr_checkins",
    "accepted_checkins",
)
_NC_COUNT_FLAG_PAIRS = (
    ("total_checkins", "is_suppressed"),
    ("sdr_checkins", "sdr_suppressed"),
    ("accepted_checkins", "accepted_suppressed"),
)
_NC_FLAG_COLS = ("is_suppressed", "sdr_suppressed", "accepted_suppressed")
_NC_SUB_PAIRS = (
    ("sdr_checkins", "sdr_suppressed"),
    ("accepted_checkins", "accepted_suppressed"),
)
_CHURN_REQUIRED_COLS = (
    "county_fips_2022",
    "snapshot_t0_date",
    "snapshot_t1_date",
    "cohort_group",
    "status_transition",
    "stratification_dim",
    "voter_count",
    "county_t0_total",
    "is_suppressed",
)
_ANOMALY_REQUIRED_COLS = (
    "Year",
    "county_fips_2022",
    "data_source_tier",
    "observed_removal_rate",
)


def _validate_k_min(k_min: int) -> int:
    if isinstance(k_min, bool) or not isinstance(k_min, int) or k_min < DEFAULT_K11_THRESHOLD:
        raise ValueError(f"k_min must be an int >= {DEFAULT_K11_THRESHOLD}, got {k_min!r}")
    return k_min


def is_removal_transition(transition: str) -> bool:
    """True for voter-list removal transitions summed into ``observed_removal_rate``."""
    t = transition.strip().casefold()
    return t.endswith(("_to_removed", "_to_dropped_from_file"))


def _snapshot_days(t0: Any, t1: Any) -> int | None:
    try:
        return (date.fromisoformat(str(t1)[:10]) - date.fromisoformat(str(t0)[:10])).days
    except (TypeError, ValueError):
        return None


def _snapshot_year(t1: Any) -> int | None:
    try:
        return int(str(t1)[:4])
    except (TypeError, ValueError):
        return None


def check_sentinel_anomaly_cross_table(
    churn_pf: pq.ParquetFile,
    anomaly_pf: pq.ParquetFile,
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
) -> tuple[bool, str, dict[str, Any]]:
    """Fail closed when ``observed_removal_rate * county_t0_total`` exposes either half."""
    k_min = _validate_k_min(k_min)
    churn_by_cf = {n.casefold(): n for n in churn_pf.schema_arrow.names}
    anom_by_cf = {n.casefold(): n for n in anomaly_pf.schema_arrow.names}
    missing_c = [c for c in _CHURN_REQUIRED_COLS if c.casefold() not in churn_by_cf]
    missing_a = [c for c in _ANOMALY_REQUIRED_COLS if c.casefold() not in anom_by_cf]
    if missing_c or missing_a:
        return (
            False,
            "sentinel_anomaly_unverifiable_schema",
            {"missing_churn": missing_c, "missing_anomaly": missing_a},
        )
    if churn_pf.metadata.num_rows == 0 or anomaly_pf.metadata.num_rows == 0:
        return True, "", {}

    c_cols = [churn_by_cf[c.casefold()] for c in _CHURN_REQUIRED_COLS]
    opt_c = [churn_by_cf[c] for c in ("state_abbr", "eric_status") if c in churn_by_cf]
    c_tbl = churn_pf.read(columns=list(dict.fromkeys([*c_cols, *opt_c])))
    sup_col = churn_by_cf["is_suppressed"]
    if not pa.types.is_boolean(c_tbl[sup_col].type) or c_tbl[sup_col].null_count:
        return False, "sentinel_anomaly_invalid_suppression_flags", {}
    cd = c_tbl.to_pydict()

    # Index overall t0_panel rows by (year, fips, t0, t1, eric_status) and suppressed dim counts.
    groups: dict[tuple[int, str, str, str, str], list[int]] = defaultdict(list)
    by_yr_fips: dict[tuple[int, str], list[tuple[int, str, str, str, str]]] = defaultdict(list)
    dim_sup_by_gt: dict[tuple[tuple[int, str, str, str, str], str], dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    cohort_col = churn_by_cf["cohort_group"]
    dim_col = churn_by_cf["stratification_dim"]
    tr_col = churn_by_cf["status_transition"]
    vc_col = churn_by_cf["voter_count"]
    t0_col = churn_by_cf["county_t0_total"]
    eric_col = churn_by_cf.get("eric_status")
    for i in range(c_tbl.num_rows):
        if str(cd[cohort_col][i] or "").strip().casefold() != "t0_panel":
            continue
        yr = _snapshot_year(cd[churn_by_cf["snapshot_t1_date"]][i])
        if yr is None:
            continue
        fips = str(cd[churn_by_cf["county_fips_2022"]][i] or "").strip()
        t0_s = str(cd[churn_by_cf["snapshot_t0_date"]][i] or "").strip()
        t1_s = str(cd[churn_by_cf["snapshot_t1_date"]][i] or "").strip()
        eric = str(cd[eric_col][i] or "").strip() if eric_col else ""
        gk = (yr, fips, t0_s, t1_s, eric)
        dim_val = str(cd[dim_col][i] or "").strip().casefold()
        if dim_val == "overall":
            if gk not in groups:
                by_yr_fips[(yr, fips)].append(gk)
            groups[gk].append(i)
        elif dim_val and bool(cd[sup_col][i]):
            dim_sup_by_gt[(gk, str(cd[tr_col][i] or ""))][dim_val] += 1

    a_cols = [anom_by_cf[c.casefold()] for c in _ANOMALY_REQUIRED_COLS]
    win_col = anom_by_cf.get("window_days")
    if win_col:
        a_cols.append(win_col)
    a_tbl = anomaly_pf.read(columns=list(dict.fromkeys(a_cols)))
    ad = a_tbl.to_pydict()

    leaks = 0
    for i in range(a_tbl.num_rows):
        tier = str(ad[anom_by_cf["data_source_tier"]][i] or "").strip()
        if tier != "sentinel_roll_panel":
            continue
        rate = _finite_float(ad[anom_by_cf["observed_removal_rate"]][i])
        if rate is None:
            continue
        if rate < -1e-9 or rate > 1.0 + 1e-9:
            return False, "sentinel_anomaly_invalid_removal_rate", {"row_index": i}
        yr_f = _finite_float(ad[anom_by_cf["year"]][i])
        if yr_f is None:
            continue
        yr = int(round(yr_f))
        fips = str(ad[anom_by_cf["county_fips_2022"]][i] or "").strip()
        win_days = _finite_float(ad[win_col][i]) if win_col else None
        cand_keys = by_yr_fips.get((yr, fips), ())
        if win_days is not None:
            matched = [
                gk
                for gk in cand_keys
                if (sd := _snapshot_days(gk[2], gk[3])) is not None and abs(sd - win_days) <= 0.5
            ]
        elif len(cand_keys) == 1:
            matched = list(cand_keys)
        elif len(cand_keys) > 1:
            return (
                False,
                "sentinel_anomaly_ambiguous_window",
                {"year": yr, "county_fips": fips, "candidate_windows": len(cand_keys)},
            )
        else:
            matched = []

        for gk in matched:
            idxs = groups[gk]
            t0_vals = [_finite_float(cd[t0_col][j]) for j in idxs if cd[t0_col][j] is not None]
            if not t0_vals:
                continue
            t0 = t0_vals[0]
            if t0 <= 0.0 or any(abs(v - t0) > 1e-9 for v in t0_vals[1:]):
                return False, "sentinel_anomaly_unverifiable_t0_total", {"county_fips": fips}
            rem_idxs = [j for j in idxs if is_removal_transition(str(cd[tr_col][j] or ""))]
            non_rem_idxs = [j for j in idxs if not is_removal_transition(str(cd[tr_col][j] or ""))]
            for half_idxs, half_total in (
                (rem_idxs, rate * t0),
                (non_rem_idxs, (1.0 - rate) * t0),
            ):
                sup_half = [j for j in half_idxs if bool(cd[sup_col][j])]
                if not sup_half:
                    continue
                if len(sup_half) == 1:
                    leaks += 1
                    break
                vis_half = sum(
                    v
                    for j in half_idxs
                    if not bool(cd[sup_col][j]) and (v := _finite_float(cd[vc_col][j])) is not None
                )
                half_diff = half_total - vis_half
                sum_lb = sum(
                    max([1, *dim_sup_by_gt.get((gk, str(cd[tr_col][j] or "")), {}).values()])
                    for j in sup_half
                )
                if (
                    half_diff <= 0.5
                    or _needs_margin_slack(half_diff, len(sup_half), k_min)
                    or _needs_margin_slack(half_diff, sum_lb, k_min)
                ):
                    leaks += 1
                    break

    if leaks:
        return (
            False,
            "sentinel_anomaly_removal_rate_leak",
            {"unsafe_county_slices": leaks, "k_min_threshold": k_min},
        )
    return True, "", {}


def check_nc_early_vote_disclosure(
    pf: pq.ParquetFile,
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
) -> tuple[bool, str, dict[str, Any]]:
    """Fail closed on missing flags, direct/within-row leaks, and 5-margin NC singletons."""
    k_min = _validate_k_min(k_min)
    by_cf = {n.casefold(): n for n in pf.schema_arrow.names}
    missing_flags = [f for f in _NC_FLAG_COLS if f not in by_cf]
    if missing_flags:
        return (
            False,
            "nc_early_vote_missing_suppression_flags",
            {"missing_flags": missing_flags},
        )
    missing_cols = [c for c in _NC_REQUIRED_COLS if c not in by_cf]
    if missing_cols:
        return (
            False,
            "nc_early_vote_unverifiable_schema",
            {"missing_cols": missing_cols},
        )
    if pf.metadata.num_rows == 0:
        return True, "", {}

    needed = list(dict.fromkeys([by_cf[c] for c in (*_NC_REQUIRED_COLS, *_NC_FLAG_COLS)]))
    tbl = pf.read(columns=needed)
    for fc in _NC_FLAG_COLS:
        col_name = by_cf[fc]
        if not pa.types.is_boolean(tbl[col_name].type) or tbl[col_name].null_count:
            return (
                False,
                "nc_early_vote_invalid_suppression_flags",
                {"flag_col": fc},
            )
    d = tbl.to_pydict()
    n_rows = tbl.num_rows
    sup_nn = small_cnt = unsup_null = neg_cnt = sub_gt_tot = within_comp = partial_tot_sup = 0
    for i in range(n_rows):
        if bool(d[by_cf["is_suppressed"]][i]) and (
            not bool(d[by_cf["sdr_suppressed"]][i]) or not bool(d[by_cf["accepted_suppressed"]][i])
        ):
            partial_tot_sup += 1
        for cc, fc in _NC_COUNT_FLAG_PAIRS:
            raw = d[by_cf[cc]][i]
            if bool(d[by_cf[fc]][i]):
                if _is_present_value(raw):
                    sup_nn += 1
                continue
            if raw is None:
                unsup_null += 1
                continue
            val = _finite_float(raw)
            if val is None or val < -1e-9:
                neg_cnt += 1
            elif 0.0 < val < float(k_min) - 1e-9:
                small_cnt += 1
        if not bool(d[by_cf["is_suppressed"]][i]):
            tot = _finite_float(d[by_cf["total_checkins"]][i])
            if tot is not None:
                for sc, sfc in _NC_SUB_PAIRS:
                    if bool(d[by_cf[sfc]][i]):
                        continue
                    sval = _finite_float(d[by_cf[sc]][i])
                    if sval is None:
                        continue
                    if sval > tot + 1e-9:
                        sub_gt_tot += 1
                    elif 1e-9 < (tot - sval) < float(k_min) - 1e-9:
                        within_comp += 1

    if partial_tot_sup:
        return (
            False,
            "nc_early_vote_unsuppressed_subcount_on_suppressed_total",
            {"unsafe_rows": partial_tot_sup},
        )
    if sup_nn:
        return False, "suppressed_non_null_base_count", {"suppressed_non_null_cells": sup_nn}
    if unsup_null:
        return (
            False,
            "nc_early_vote_unsuppressed_null_count",
            {"unsuppressed_null_cells": unsup_null},
        )
    if neg_cnt:
        return False, "nc_early_vote_invalid_count", {"invalid_count_cells": neg_cnt}
    if small_cnt:
        return False, "nc_early_vote_small_count_below_k11", {"small_count_cells": small_cnt}
    if sub_gt_tot:
        return False, "nc_early_vote_subcount_gt_total", {"subcount_gt_total_rows": sub_gt_tot}
    if within_comp:
        return (
            False,
            "nc_early_vote_within_row_complement_below_k11",
            {"within_row_complement_rows": within_comp},
        )

    fips = d[by_cf["county_fips_2022"]]
    edt = d[by_cf["election_dt"]]
    site = d[by_cf["site_name"]]
    bdt = d[by_cf["ballot_rtn_dt"]]
    margins = (
        ("site", [((site[i], fips[i], edt[i])) for i in range(n_rows)]),
        ("day", [((fips[i], edt[i], bdt[i])) for i in range(n_rows)]),
        ("county_elec", [((fips[i], edt[i])) for i in range(n_rows)]),
        ("state_day", [((edt[i], bdt[i])) for i in range(n_rows)]),
        ("state_elec", [((edt[i],)) for i in range(n_rows)]),
    )
    for m_name, keys in margins:
        grp: dict[tuple[Any, ...], list[int]] = defaultdict(list)
        for i, k in enumerate(keys):
            grp[k].append(i)
        for cc, fc in _NC_COUNT_FLAG_PAIRS:
            flags = d[by_cf[fc]]
            single = sum(
                1
                for idxs in grp.values()
                if 0 < (ns := sum(bool(flags[i]) for i in idxs)) < len(idxs) and ns == 1
            )
            if single:
                return (
                    False,
                    "nc_early_vote_single_suppressed_margin",
                    {"margin": m_name, "column": cc, "unsafe_margins": single},
                )
    return True, "", {}
