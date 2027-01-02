"""Cross-table NC county-total, sibling ``nc_mail_arrival_county_race_k11``, and 3-way guards.

Shared by both ``birdie_disparities.py`` (fixed-point suppression) and ``birdie_audit.py``
(post-suppression audit) so county-total denom/num/complement slack (``R2-HIGH-1``),
sibling sub-cell differencing (``R2-HIGH-2``, ``R3-HIGH-2``, ``R3-HIGH-3``), and 3-way
``funnel - birdie - nc_race`` protection (``R3-HIGH-1``) obey one single source of truth.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pandas as pd


def needs_margin_slack(residual: float, n_hidden: int, k_min: int) -> bool:
    """Return True when a positive state/county residual violates k>=11 or exact-pin slack."""
    if residual <= 1e-9:
        return False
    if residual < float(k_min) - 1e-9:
        return True
    if n_hidden >= 2 and (residual - float(n_hidden - 1)) <= float(k_min) + 1e-9:
        return True
    return False


COUNTY_METRIC_TOTAL_SPEC: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # outcome_metric -> (denominator_total_keys, numerator_total_keys)
    "rej_postal_late_rate": (("returned",), ("late",)),
    "rej_signature_mismatch_rate": (("returned",), ("sig_mm",)),
    "rej_objective_envelope_rate": (("returned",), ("env_obj", "env_only")),
    "late_arrival_t3_t0_share": (("dated_rtn", "dated_valid"), ("t3_t0", "t2_t0")),
    "cure_completion_rate": (("curable",), ("cured",)),
}

# outcome_metric -> (sib_den_vis_key, sib_den_hid_key, sib_num_vis_key, sib_num_hid_key)
THREE_WAY_SIBLING_SPEC: dict[str, tuple[str | None, str | None, str | None, str | None]] = {
    "rej_postal_late_rate": ("vis_ret", "hid_ret", "vis_late", "hid_late"),
    "rej_signature_mismatch_rate": ("vis_ret", "hid_ret", None, None),
    "rej_objective_envelope_rate": ("vis_ret", "hid_ret", None, None),
    "late_arrival_t3_t0_share": ("vis_ret", "hid_ret", "vis_t2_t0", "hid_t2_t0"),
    "cure_completion_rate": (None, None, "vis_cured", "hid_cured"),
}


def map_nc_self_reported_race(race_s: pd.Series, eth_s: pd.Series) -> pd.Series:
    """Map NC voter file self-reported race + ethnicity into canonical 5-category groups.

    ``*_nh`` categories mean not recorded as Hispanic (includes records with UNDESIGNATED
    ethnicity in NC voter files), preserving existing schema contracts while documented
    explicitly in table metadata and visitor wording.
    """
    r = race_s.fillna("").astype(str).str.strip().str.upper()
    e = eth_s.fillna("").astype(str).str.strip().str.upper()
    out = pd.Series("unknown", index=race_s.index, dtype="object")
    out.loc[r.isin(["WHITE", "W"])] = "white_nh"
    out.loc[r.str.startswith("BLACK") | (r == "B")] = "black_nh"
    out.loc[r.isin(["ASIAN", "A"])] = "asian_nh"
    out.loc[
        r.isin(
            [
                "INDIAN AMERICAN OR ALASKA NATIVE",
                "NATIVE HAWAIIAN OR PACIFIC ISLANDER",
                "TWO OR MORE RACES",
                "OTHER",
                "I",
                "M",
                "O",
                "P",
            ]
        )
    ] = "aian_other_nh"
    out.loc[e.isin(["HISPANIC OR LATINO", "HL"])] = "hispanic"
    return out


def compute_nc_county_domestic_totals_from_prepared(
    dom: pd.DataFrame,
) -> dict[tuple[int, str], dict[str, int]]:
    """Aggregate full county domestic-mail denominator & numerator totals (including unknown)."""
    if dom.empty:
        return {}
    agg = dom.groupby(["Year", "county_fips_2022"], as_index=False).agg(
        returned=("is_returned", "sum"),
        dated_rtn=("has_valid_rtn_date", "sum"),
        dated_valid=("has_valid_dates", "sum"),
        curable=("is_curable_flagged", "sum"),
        late=("is_late", "sum"),
        sig_mm=("is_sig_mm", "sum"),
        env_obj=("is_env_obj", "sum"),
        env_only=("is_env_only", "sum"),
        cured=("is_cured", "sum"),
        t3_t0=("is_arrived_t3_t0", "sum"),
        t2_t0=("is_arrived_t2_t0", "sum"),
    )
    return {
        (int(rec["Year"]), str(rec["county_fips_2022"])): {
            **{
                key: int(rec[key])
                for key in (
                    "returned",
                    "dated_rtn",
                    "dated_valid",
                    "curable",
                    "late",
                    "sig_mm",
                    "env_obj",
                    "env_only",
                    "cured",
                    "t3_t0",
                    "t2_t0",
                )
            },
            "swe": int(rec["sig_mm"]) + int(rec["env_obj"]),
        }
        for rec in agg.to_dict(orient="records")
    }


def county_zero_vis_presence_violation(
    *,
    metric: str,
    ct: Mapping[str, int],
    n_hid: int,
    k_min: int,
    unknown_sib: Mapping[str, Any] | None = None,
) -> bool:
    """Return True when ``n_vis == 0`` placeholder rows expose ``denom_h in 1..k-1``."""
    if n_hid < 1:
        return False
    spec = COUNTY_METRIC_TOTAL_SPEC.get(metric)
    if spec is None:
        return False
    den_keys, _ = spec
    unk_ret = float(unknown_sib["vis_ret"]) if unknown_sib is not None else 0.0
    unk_cur = (
        float(unknown_sib["vis_cured"]) + float(unknown_sib["vis_swe"])
        if unknown_sib is not None
        else 0.0
    )
    for dk in den_keys:
        ct_d = float(ct.get(dk, 0))
        if ct_d > 0.0 and needs_margin_slack(ct_d, n_hid, k_min):
            return True
        sub = unk_cur if metric == "cure_completion_rate" else unk_ret
        if sub > 0.0 and ct_d - sub > 0.0 and needs_margin_slack(ct_d - sub, n_hid, k_min):
            return True
    if metric == "cure_completion_rate":
        ct_cured = float(ct.get("cured", 0))
        ct_swe = float(ct.get("swe", 0))
        for cand in (ct_cured + ct_swe, ct_cured if ct_swe == 0.0 else 0.0):
            if cand > 0.0 and needs_margin_slack(cand, n_hid, k_min):
                return True
            if unk_cur > 0.0 and cand - unk_cur > 0.0:
                if needs_margin_slack(cand - unk_cur, n_hid, k_min):
                    return True
    return False


def county_metric_slack_violation(
    *,
    metric: str,
    ct: Mapping[str, int],
    vis_den: float,
    vis_num: float,
    n_hid: int,
    k_min: int,
) -> str | None:
    """Return ``'denom'``, ``'num'``, ``'comp'``, or ``None`` for a county-metric residual check."""
    spec = COUNTY_METRIC_TOTAL_SPEC.get(metric)
    if spec is None:
        return None
    den_keys, num_keys = spec
    for dk in den_keys:
        ct_d = float(ct.get(dk, 0))
        if ct_d > 0.0 and (
            needs_margin_slack(ct_d - vis_den, n_hid, k_min)
            or 0.0 < (vis_den - ct_d) < float(k_min) - 1e-9
        ):
            return "denom"
    for nk in num_keys:
        ct_n = float(ct.get(nk, 0))
        if ct_n > 0.0 and (
            needs_margin_slack(ct_n - vis_num, n_hid, k_min)
            or 0.0 < (vis_num - ct_n) < float(k_min) - 1e-9
        ):
            return "num"
    for dk in den_keys:
        ct_d = float(ct.get(dk, 0))
        if ct_d <= 0.0:
            continue
        for nk in num_keys:
            ct_n = float(ct.get(nk, 0))
            if ct_n > ct_d:
                continue
            rem_c = (ct_d - ct_n) - (vis_den - vis_num)
            if needs_margin_slack(rem_c, n_hid, k_min):
                return "comp"
    return None


def summarize_sibling_nc_race(
    sibling_df: pd.DataFrame,
) -> dict[tuple[int, str, str], dict[str, Any]]:
    """Summarize sibling ``nc_mail_arrival_county_race_k11`` domestic-mail buckets by birdie race.

    Includes ``"unknown"`` buckets for 3-way ``funnel - birdie - nc_race`` protection.
    Mixed ``ALL_SUPPRESSED`` rollover rows increment hidden-subcell counts by ``+1`` (never 0).
    """
    if sibling_df.empty:
        return {}
    work = sibling_df.copy()
    if "mail_channel" in work.columns:
        work = work[work["mail_channel"].astype(str).str.strip() == "domestic_mail"].copy()
    if work.empty:
        return {}

    work["Year"] = pd.to_numeric(work["Year"], errors="coerce").astype(int)
    work["county_fips_2022"] = work["county_fips_2022"].astype(str).str.strip().str.zfill(5)
    race_upper = work["race"].fillna("").astype(str).str.strip().str.upper()
    work["is_rollover"] = race_upper == "ALL_SUPPRESSED"
    work["rg"] = map_nc_self_reported_race(work["race"], work["ethnicity"])

    rollover_counties: set[tuple[int, str]] = {
        (int(yr), str(cfips))
        for yr, cfips in work.loc[work["is_rollover"], ["Year", "county_fips_2022"]]
        .drop_duplicates()
        .itertuples(index=False, name=None)
    }

    def _num_col(frame: pd.DataFrame, name: str) -> pd.Series:
        if name in frame.columns:
            return pd.to_numeric(frame[name], errors="coerce")
        return pd.Series([float("nan")] * len(frame), index=frame.index)

    named = work[~work["is_rollover"]].copy()
    buckets: dict[tuple[int, str, str], dict[str, Any]] = {}
    for (yr, cfips, rg), grp in named.groupby(
        ["Year", "county_fips_2022", "rg"], sort=False, dropna=False
    ):
        yr_i, cf_s, rg_s = int(yr), str(cfips), str(rg)
        has_ro = (yr_i, cf_s) in rollover_counties
        ro_add = 1 if has_ro else 0

        ret_s = _num_col(grp, "ballots_returned")
        late_s = _num_col(grp, "rej_postal_late")
        cured_s = _num_col(grp, "ballots_cured")
        swe_s = _num_col(grp, "rej_signature_witness_envelope")
        rej_s = _num_col(grp, "ballots_rejected_total")
        t0_s = _num_col(grp, "share_arrived_by_t0")
        t3_s = _num_col(grp, "share_arrived_by_t3")

        both_ret_late = ret_s.notna() & late_s.notna()
        has_t2 = ret_s.notna() & t0_s.notna() & t3_s.notna()
        t2_vals = ((t0_s[has_t2] - t3_s[has_t2]) * ret_s[has_t2]).round()

        buckets[(yr_i, cf_s, rg_s)] = {
            "sib_rows": int(len(grp)),
            "vis_ret": float(ret_s.dropna().sum()),
            "hid_ret": int(ret_s.isna().sum()) + ro_add,
            "vis_late": float(late_s.dropna().sum()),
            "hid_late": int(late_s.isna().sum()) + ro_add,
            "vis_cured": float(cured_s.dropna().sum()),
            "hid_cured": int(cured_s.isna().sum()) + ro_add,
            "vis_swe": float(swe_s.dropna().sum()),
            "hid_swe": int(swe_s.isna().sum()) + ro_add,
            "vis_rej": float(rej_s.dropna().sum()),
            "hid_rej": int(rej_s.isna().sum()) + ro_add,
            "vis_t2_t0": float(t2_vals.sum()),
            "hid_t2_t0": int((~has_t2).sum()) + ro_add,
            "vis_comp_late": float((ret_s[both_ret_late] - late_s[both_ret_late]).sum()),
            "hid_comp_late": int((~both_ret_late).sum()) + ro_add,
            "has_rollover": has_ro,
        }

    # R4-MED-1: Preserve county-only ALL_SUPPRESSED rollover rows (even with 0 named rows).
    for yr_i, cf_s in rollover_counties:
        buckets[(yr_i, cf_s, "ALL_SUPPRESSED")] = {
            "sib_rows": 1,
            "vis_ret": 0.0,
            "hid_ret": 1,
            "vis_late": 0.0,
            "hid_late": 1,
            "vis_cured": 0.0,
            "hid_cured": 1,
            "vis_swe": 0.0,
            "hid_swe": 1,
            "vis_rej": 0.0,
            "hid_rej": 1,
            "vis_t2_t0": 0.0,
            "hid_t2_t0": 1,
            "vis_comp_late": 0.0,
            "hid_comp_late": 1,
            "has_rollover": True,
        }
    return buckets


def _diff_leaks(total: float, vis_sub: float, n_hid: int, k_min: int) -> bool:
    """Return True if ``total - vis_sub`` exposes 1..k-1, a lone hidden sub-cell, or low slack."""
    rem = total - vis_sub
    if rem < -1e-9:
        return False
    if rem <= 1e-9:
        return n_hid >= 1 and vis_sub > 0.0
    if rem < float(k_min) - 1e-9:
        return True
    if n_hid == 1:
        return True
    return n_hid >= 2 and (rem - float(n_hid - 1)) <= float(k_min) + 1e-9


def _three_way_residual_leaks(
    ct_val: float,
    vis_birdie: float,
    s_out_vis: float,
    s_out_hid: int,
    n_hid_birdie: int,
    k_min: int,
) -> bool:
    """Return True if ``ct_val - vis_birdie - s_out_vis`` leaks against hidden sub-cells."""
    rem = ct_val - vis_birdie - s_out_vis
    if 0.0 < -rem < float(k_min) - 1e-9:
        return True
    if rem < -1e-9:
        return False
    if rem <= 1e-9:
        return s_out_hid >= 1 and (vis_birdie > 0.0 or s_out_vis > 0.0)
    if rem < float(k_min) - 1e-9:
        return True
    if s_out_hid == 1:
        return True
    if s_out_hid >= 2 and (rem - float(s_out_hid - 1)) <= float(k_min) + 1e-9:
        return True
    return n_hid_birdie >= 2 and (rem - float(n_hid_birdie - 1)) <= float(k_min) + 1e-9


def county_three_way_outside_totals(
    *,
    year: int,
    county_fips: str,
    visible_birdie_rgs: set[str],
    sibling_nc_race: Mapping[tuple[int, str, str], Mapping[str, Any]],
) -> dict[str, float | int]:
    """Sum sibling visible/hidden totals across all race groups outside ``visible_birdie_rgs``."""
    out: dict[str, float | int] = {
        "vis_ret": 0.0,
        "hid_ret": 0,
        "vis_late": 0.0,
        "hid_late": 0,
        "vis_cured": 0.0,
        "hid_cured": 0,
        "vis_swe": 0.0,
        "hid_swe": 0,
        "vis_t2_t0": 0.0,
        "hid_t2_t0": 0,
        "vis_comp_late": 0.0,
        "hid_comp_late": 0,
    }
    has_any_ro = False
    for (yr, cfips, rg), sib in sibling_nc_race.items():
        if yr != year or cfips != county_fips:
            continue
        if bool(sib.get("has_rollover")):
            has_any_ro = True
        if rg == "ALL_SUPPRESSED" or rg in visible_birdie_rgs:
            continue
        ro_sub = 1 if bool(sib.get("has_rollover")) else 0
        for k in ("vis_ret", "vis_late", "vis_cured", "vis_swe", "vis_t2_t0", "vis_comp_late"):
            out[k] = float(out[k]) + float(sib[k])
        for k in ("hid_ret", "hid_late", "hid_cured", "hid_swe", "hid_t2_t0", "hid_comp_late"):
            out[k] = int(out[k]) + max(0, int(sib[k]) - ro_sub)
    if has_any_ro:
        for k in ("hid_ret", "hid_late", "hid_cured", "hid_swe", "hid_t2_t0", "hid_comp_late"):
            out[k] = int(out[k]) + 1
    return out


def county_three_way_slack_violation(
    *,
    metric: str,
    year: int,
    county_fips: str,
    ct: Mapping[str, int],
    visible_birdie_rgs: set[str],
    vis_den: float,
    vis_num: float,
    n_hid_birdie: int,
    sibling_nc_race: Mapping[tuple[int, str, str], Mapping[str, Any]],
    k_min: int,
) -> str | None:
    """Return ``'denom'``, ``'num'``, ``'comp'``, or ``None`` for 3-way county checks."""
    spec = COUNTY_METRIC_TOTAL_SPEC.get(metric)
    sib_spec = THREE_WAY_SIBLING_SPEC.get(metric)
    if spec is None or sib_spec is None or not visible_birdie_rgs:
        return None
    den_keys, num_keys = spec
    sd_v, sd_h, sn_v, sn_h = sib_spec
    out = county_three_way_outside_totals(
        year=year,
        county_fips=county_fips,
        visible_birdie_rgs=visible_birdie_rgs,
        sibling_nc_race=sibling_nc_race,
    )
    if sd_v and sd_h:
        s_den, h_den = float(out[sd_v]), int(out[sd_h])
        for dk in den_keys:
            ct_d = float(ct.get(dk, 0))
            if ct_d > 0.0 and _three_way_residual_leaks(
                ct_d, vis_den, s_den, h_den, n_hid_birdie, k_min
            ):
                return "denom"
    if sn_v and sn_h:
        s_num, h_num = float(out[sn_v]), int(out[sn_h])
        for nk in num_keys:
            ct_n = float(ct.get(nk, 0))
            if ct_n > 0.0 and _three_way_residual_leaks(
                ct_n, vis_num, s_num, h_num, n_hid_birdie, k_min
            ):
                return "num"
    if metric == "rej_postal_late_rate":
        s_cl, h_cl = float(out["vis_comp_late"]), int(out["hid_comp_late"])
        ct_c = float(ct.get("returned", 0) - ct.get("late", 0))
        if ct_c > 0.0 and _three_way_residual_leaks(
            ct_c, vis_den - vis_num, s_cl, h_cl, n_hid_birdie, k_min
        ):
            return "comp"
    return None


def county_two_way_swe_violation(
    *,
    ct: Mapping[str, int],
    vis_swe: float,
    n_hid_birdie: int,
    k_min: int,
) -> bool:
    """Return True if 2-way county effective SWE leaks against county total ``ct['swe']``."""
    ct_swe = float(ct.get("swe", 0))
    if ct_swe <= 0.0:
        return False
    return needs_margin_slack(ct_swe - vis_swe, n_hid_birdie, k_min) or (
        0.0 < (vis_swe - ct_swe) < float(k_min) - 1e-9
    )


def county_three_way_swe_violation(
    *,
    year: int,
    county_fips: str,
    ct: Mapping[str, int],
    visible_swe_rgs: set[str],
    vis_swe: float,
    n_hid_birdie: int,
    sibling_nc_race: Mapping[tuple[int, str, str], Mapping[str, Any]],
    k_min: int,
) -> bool:
    """Return True if 3-way county ``swe = sig_mm + env_obj`` leaks against funnel + nc_race."""
    ct_swe = float(ct.get("swe", 0))
    if ct_swe <= 0.0 or not visible_swe_rgs:
        return False
    out = county_three_way_outside_totals(
        year=year,
        county_fips=county_fips,
        visible_birdie_rgs=visible_swe_rgs,
        sibling_nc_race=sibling_nc_race,
    )
    return _three_way_residual_leaks(
        ct_swe, vis_swe, float(out["vis_swe"]), int(out["hid_swe"]), n_hid_birdie, k_min
    )


def sibling_bucket_leaks(
    *,
    sib: Mapping[str, Any],
    ret_d: float | None,
    arr_d: float | None,
    arr_n: float | None,
    late_n: float | None,
    cured_n: float | None,
    sig_n: float | None,
    env_n: float | None,
    late_suppressed: bool,
    sig_suppressed: bool,
    env_suppressed: bool,
    k_min: int,
    cure_d: float | None = None,
) -> set[str]:
    """Return birdie metric groups that leak against sibling ``nc_mail_arrival_county_race_k11``.

    Tags: ``'ret'``, ``'arr'``, ``'late'``, ``'cured'``, ``'swe'``, ``'cure_swe'``,
    ``'sig_only'``, ``'env_only'``, ``'rej_sum'``, ``'cure_rej_sum'``, ``'rej_part'``,
    ``'cure_rej_part'``.
    """
    leaks: set[str] = set()
    vis_ret, hid_ret = float(sib["vis_ret"]), int(sib["hid_ret"])
    vis_late, hid_late = float(sib["vis_late"]), int(sib["hid_late"])
    vis_cured, hid_cured = float(sib["vis_cured"]), int(sib["hid_cured"])
    vis_swe, hid_swe = float(sib["vis_swe"]), int(sib["hid_swe"])
    vis_rej, hid_rej = float(sib["vis_rej"]), int(sib["hid_rej"])
    vis_t2, hid_t2 = float(sib["vis_t2_t0"]), int(sib["hid_t2_t0"])
    vis_comp_late, hid_comp_late = float(sib["vis_comp_late"]), int(sib["hid_comp_late"])

    # R3-HIGH-2: hid_ret >= 1 (not just == 1) enforces low slack even when vis_ret == 0.
    if ret_d is not None and (vis_ret > 0.0 or hid_ret >= 1):
        if _diff_leaks(ret_d, vis_ret, hid_ret, k_min):
            leaks.add("ret")

    if arr_d is not None and (vis_ret > 0.0 or hid_ret >= 1):
        if 0.0 < abs(arr_d - vis_ret) < float(k_min) - 1e-9:
            leaks.add("arr")
        elif arr_d >= vis_ret - 1e-9 and _diff_leaks(arr_d, vis_ret, hid_ret, k_min):
            leaks.add("arr")

    # R3-HIGH-3(a): birdie t3_t0 numerator vs sibling t2_t0 = round((by_t0 - by_t3) * ret).
    if arr_n is not None and (vis_t2 > 0.0 or hid_t2 >= 1):
        if 0.0 < abs(arr_n - vis_t2) < float(k_min) - 1e-9:
            leaks.add("arr")
        elif hid_t2 >= 1 and arr_n >= vis_t2 - 1e-9:
            if _diff_leaks(arr_n, vis_t2, hid_t2, k_min) or abs(arr_n - vis_t2) <= 1e-9:
                leaks.add("arr")

    if late_n is not None and (vis_late > 0.0 or hid_late >= 1):
        if _diff_leaks(late_n, vis_late, hid_late, k_min) or (
            hid_late >= 1 and abs(late_n - vis_late) <= 1e-9
        ):
            leaks.add("late")
    if ret_d is not None and late_n is not None and (vis_comp_late > 0.0 or hid_comp_late >= 1):
        if _diff_leaks(ret_d - late_n, vis_comp_late, hid_comp_late, k_min):
            leaks.add("late")

    if cured_n is not None and (vis_cured > 0.0 or hid_cured >= 1):
        if _diff_leaks(cured_n, vis_cured, hid_cured, k_min) or (
            hid_cured >= 1 and abs(cured_n - vis_cured) <= 1e-9
        ):
            leaks.add("cured")

    # R4-HIGH-1: effective SWE = sig_n + env_n if both published, else cure_d - cured_n.
    sig_env_swe = (sig_n + env_n) if (sig_n is not None and env_n is not None) else None
    cure_swe = (cure_d - cured_n) if (cure_d is not None and cured_n is not None) else None
    eff_swe = sig_env_swe if sig_env_swe is not None else cure_swe

    if eff_swe is not None:
        if (vis_swe > 0.0 or hid_swe >= 1) and (
            0.0 < abs(eff_swe - vis_swe) < float(k_min) - 1e-9
            or _diff_leaks(eff_swe, vis_swe, hid_swe, k_min)
            or (hid_swe >= 1 and abs(eff_swe - vis_swe) <= 1e-9)
        ):
            if sig_env_swe is not None:
                leaks.add("swe")
            if cure_swe is not None:
                leaks.add("cure_swe")
    # R5-HIGH-1: If nc_race exposes exact bucket SWE (hid_swe == 0) alongside one visible
    # and one suppressed {sig, env} metric, subtracting reveals the suppressed companion
    # regardless of whether its value is 0, 1..10, or >=11.
    if sig_env_swe is None and hid_swe == 0:
        if env_n is not None and sig_suppressed and vis_swe >= env_n - 1e-9:
            leaks.add("env_only")
        if sig_n is not None and env_suppressed and vis_swe >= sig_n - 1e-9:
            leaks.add("sig_only")

    # R3-HIGH-3(b) + R4-HIGH-1: birdie (late + eff_swe) vs sibling ballots_rejected_total.
    if late_n is not None and eff_swe is not None:
        b_rej = late_n + eff_swe
        if (vis_rej > 0.0 or hid_rej >= 1) and (
            0.0 < abs(b_rej - vis_rej) < float(k_min) - 1e-9
            or _diff_leaks(b_rej, vis_rej, hid_rej, k_min)
            or (hid_rej >= 1 and abs(b_rej - vis_rej) <= 1e-9)
        ):
            if sig_env_swe is not None:
                leaks.add("rej_sum")
            if cure_swe is not None:
                leaks.add("cure_rej_sum")
    elif eff_swe is not None:
        # R6-MED-1: When hid_rej == 0 and late is the sole suppressed component,
        # vis_rej - eff_swe reveals the companion unconditionally (even >= k_min).
        if hid_rej == 0 and late_suppressed and vis_rej >= eff_swe - 1e-9:
            if sig_env_swe is not None:
                leaks.add("rej_part")
            if cure_swe is not None:
                leaks.add("cure_rej_part")
    else:
        vis_parts = [v for v in (late_n, sig_n, env_n) if v is not None]
        sup_count = sum(bool(x) for x in (late_suppressed, sig_suppressed, env_suppressed))
        if vis_parts and hid_rej == 0 and sup_count >= 1 and vis_rej >= sum(vis_parts) - 1e-9:
            rem_rej = vis_rej - sum(vis_parts)
            if sup_count == 1 or rem_rej <= 1e-9 or needs_margin_slack(rem_rej, sup_count, k_min):
                leaks.add("rej_part")

    return leaks
