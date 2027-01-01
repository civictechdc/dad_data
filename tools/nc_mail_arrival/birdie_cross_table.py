"""Cross-table NC county-total and sibling ``nc_mail_arrival_county_race_k11`` k>=11 guards.

Shared by both ``birdie_disparities.py`` (fixed-point suppression) and ``birdie_audit.py``
(post-suppression audit) so county-total numerator/complement slack (``R2-HIGH-1``) and
sibling sub-cell differencing (``R2-HIGH-2``) obey one single source of truth.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pandas as pd


def needs_margin_slack(residual: float, n_hidden: int, k_min: int) -> bool:
    """Return True when a positive state/county residual violates k>=11 or slack."""
    if residual <= 0.0:
        return False
    if residual < float(k_min):
        return True
    if n_hidden >= 2 and (residual - float(n_hidden - 1)) < float(k_min):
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
        }
        for rec in agg.to_dict(orient="records")
    }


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
        if ct_d > 0.0 and needs_margin_slack(ct_d - vis_den, n_hid, k_min):
            return "denom"
    for nk in num_keys:
        ct_n = float(ct.get(nk, 0))
        if ct_n > 0.0 and needs_margin_slack(ct_n - vis_num, n_hid, k_min):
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

    Maps each ``(race, ethnicity)`` row to its canonical ``birdie`` ``race_group``.
    ``ALL_SUPPRESSED`` rollover rows are recorded explicitly as hidden county-level sub-cells
    (never treated as zero).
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

    # Track counties whose domestic_mail stratum rolled over to ALL_SUPPRESSED.
    rollover_counties: set[tuple[int, str]] = {
        (int(yr), str(cfips))
        for yr, cfips in work.loc[work["is_rollover"], ["Year", "county_fips_2022"]]
        .drop_duplicates()
        .itertuples(index=False, name=None)
    }

    named = work[(~work["is_rollover"]) & (work["rg"] != "unknown")].copy()
    buckets: dict[tuple[int, str, str], dict[str, Any]] = {}
    for (yr, cfips, rg), grp in named.groupby(
        ["Year", "county_fips_2022", "rg"], sort=False, dropna=False
    ):
        ret_s = pd.to_numeric(grp["ballots_returned"], errors="coerce")
        late_s = (
            pd.to_numeric(grp["rej_postal_late"], errors="coerce")
            if "rej_postal_late" in grp.columns
            else pd.Series([float("nan")] * len(grp), index=grp.index)
        )
        cured_s = (
            pd.to_numeric(grp["ballots_cured"], errors="coerce")
            if "ballots_cured" in grp.columns
            else pd.Series([float("nan")] * len(grp), index=grp.index)
        )
        swe_s = (
            pd.to_numeric(grp["rej_signature_witness_envelope"], errors="coerce")
            if "rej_signature_witness_envelope" in grp.columns
            else pd.Series([float("nan")] * len(grp), index=grp.index)
        )

        both_ret_late = ret_s.notna() & late_s.notna()
        buckets[(int(yr), str(cfips), str(rg))] = {
            "sib_rows": int(len(grp)),
            "vis_ret": float(ret_s.dropna().sum()),
            "hid_ret": int(ret_s.isna().sum()),
            "vis_late": float(late_s.dropna().sum()),
            "hid_late": int(late_s.isna().sum()),
            "vis_cured": float(cured_s.dropna().sum()),
            "hid_cured": int(cured_s.isna().sum()),
            "vis_swe": float(swe_s.dropna().sum()),
            "hid_swe": int(swe_s.isna().sum()),
            "vis_comp_late": float((ret_s[both_ret_late] - late_s[both_ret_late]).sum()),
            "hid_comp_late": int((~both_ret_late).sum()),
            "has_rollover": (int(yr), str(cfips)) in rollover_counties,
        }
    return buckets


def _diff_leaks(total: float, vis_sub: float, n_hid: int, k_min: int) -> bool:
    """Return True if ``total - vis_sub`` exposes 1..k-1, a lone hidden sub-cell, or low slack."""
    rem = total - vis_sub
    if rem < -1e-9:
        return False
    if rem <= 1e-9:
        # Exact zero residual with hidden sub-cell(s) reveals every hidden sub-cell == 0.
        return n_hid >= 1 and vis_sub > 0.0
    if rem < float(k_min) - 1e-9:
        return True
    if n_hid == 1:
        return True
    if n_hid >= 2 and (rem - float(n_hid - 1)) < float(k_min) - 1e-9:
        return True
    return False


def sibling_bucket_leaks(
    *,
    sib: Mapping[str, Any],
    ret_d: float | None,
    arr_d: float | None,
    late_n: float | None,
    cured_n: float | None,
    sig_n: float | None,
    env_n: float | None,
    sig_suppressed: bool,
    env_suppressed: bool,
    k_min: int,
) -> set[str]:
    """Return birdie metric groups that leak against sibling ``nc_mail_arrival_county_race_k11``.

    Possible returned tags: ``'ret'``, ``'arr'``, ``'late'``, ``'cured'``, ``'swe'``,
    ``'sig_only'``, ``'env_only'``.
    """
    leaks: set[str] = set()
    vis_ret = float(sib["vis_ret"])
    hid_ret = int(sib["hid_ret"])
    vis_late = float(sib["vis_late"])
    hid_late = int(sib["hid_late"])
    vis_cured = float(sib["vis_cured"])
    hid_cured = int(sib["hid_cured"])
    vis_swe = float(sib["vis_swe"])
    hid_swe = int(sib["hid_swe"])
    vis_comp_late = float(sib["vis_comp_late"])
    hid_comp_late = int(sib["hid_comp_late"])

    if ret_d is not None and (vis_ret > 0.0 or hid_ret == 1):
        if _diff_leaks(ret_d, vis_ret, hid_ret, k_min):
            leaks.add("ret")

    if arr_d is not None and (vis_ret > 0.0 or hid_ret == 1):
        if 0.0 < abs(arr_d - vis_ret) < float(k_min) - 1e-9:
            leaks.add("arr")
        elif arr_d >= vis_ret - 1e-9 and _diff_leaks(arr_d, vis_ret, hid_ret, k_min):
            leaks.add("arr")

    if late_n is not None and (vis_late > 0.0 or hid_late >= 1):
        if _diff_leaks(late_n, vis_late, hid_late, k_min) or (
            hid_late >= 1 and abs(late_n - vis_late) <= 1e-9
        ):
            leaks.add("late")
    if ret_d is not None and late_n is not None and (vis_comp_late > 0.0 or hid_comp_late == 1):
        if _diff_leaks(ret_d - late_n, vis_comp_late, hid_comp_late, k_min):
            leaks.add("late")

    if cured_n is not None and (vis_cured > 0.0 or hid_cured >= 1):
        if _diff_leaks(cured_n, vis_cured, hid_cured, k_min) or (
            hid_cured >= 1 and abs(cured_n - vis_cured) <= 1e-9
        ):
            leaks.add("cured")

    if sig_n is not None and env_n is not None:
        if (vis_swe > 0.0 or hid_swe >= 1) and (
            _diff_leaks(sig_n + env_n, vis_swe, hid_swe, k_min)
            or (hid_swe >= 1 and abs((sig_n + env_n) - vis_swe) <= 1e-9)
        ):
            leaks.add("swe")
    elif env_n is not None and sig_suppressed and hid_swe == 0 and vis_swe >= env_n - 1e-9:
        rem_sig = vis_swe - env_n
        if rem_sig <= 1e-9 or rem_sig < float(k_min) - 1e-9:
            leaks.add("env_only")
    elif sig_n is not None and env_suppressed and hid_swe == 0 and vis_swe >= sig_n - 1e-9:
        rem_env = vis_swe - sig_n
        if rem_env <= 1e-9 or rem_env < float(k_min) - 1e-9:
            leaks.add("sig_only")

    return leaks
