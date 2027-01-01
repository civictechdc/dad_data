"""NC domestic-mail panel classification, binomial CI math, and raw disparity counts."""

from __future__ import annotations

from datetime import date
import math
from typing import Any

import numpy as np
import pandas as pd

from birdie_audit import (
    BIRDIE_RACE_FREE_STATES_STATUS,
    RACE_TAXONOMY_VINTAGE_LEGACY,
)
from birdie_cross_table import (
    compute_nc_county_domestic_totals_from_prepared,
    map_nc_self_reported_race,
)
from nc_mail_aggregates import _REJECTIONS, classify_nc_ballot_outcome

Z_95: float = 1.959963984540054

NC_ELECTION_DATES: dict[int, date] = {
    2024: date(2024, 11, 5),
    2026: date(2026, 11, 3),
}


def wilson_ci95(num: float, denom: int, *, z: float = Z_95) -> tuple[float, float]:
    """Compute Wilson score 95% binomial proportion confidence interval in ``[0, 1]``."""
    if denom <= 0:
        return (float("nan"), float("nan"))
    p = min(max(float(num) / float(denom), 0.0), 1.0)
    n = float(denom)
    z2 = z * z
    center = (p + z2 / (2.0 * n)) / (1.0 + z2 / n)
    half = (z / (1.0 + z2 / n)) * math.sqrt((p * (1.0 - p) / n) + (z2 / (4.0 * n * n)))
    return (max(0.0, center - half), min(1.0, center + half))


def newcombe_diff_ci95_pp(
    p1: float,
    l1: float,
    u1: float,
    p0: float,
    l0: float,
    u0: float,
) -> tuple[float, float, float]:
    """Compute rate difference ``(p1 - p0) * 100`` and Newcombe-Wilson 95% CI in pp."""
    diff = p1 - p0
    lo = diff - math.sqrt((p1 - l1) ** 2 + (u0 - p0) ** 2)
    hi = diff + math.sqrt((u1 - p1) ** 2 + (p0 - l0) ** 2)
    return (diff * 100.0, lo * 100.0, hi * 100.0)


def classify_nc_status_series(status_s: pd.Series) -> pd.Series:
    """Classify NC ballot statuses via ``nc_mail_aggregates.classify_nc_ballot_outcome``."""
    raw = status_s.fillna("").astype(str)
    unique_vals = raw.unique().tolist()
    mapping = {val: classify_nc_ballot_outcome(val) for val in unique_vals}
    return raw.map(mapping).astype("object")


def _prepare_nc_domestic_mail(nc_panel_df: pd.DataFrame) -> pd.DataFrame:
    """Filter NC panel to domestic mail and classify outcomes, curability, and date validity."""
    if nc_panel_df.empty:
        return pd.DataFrame()

    vm = nc_panel_df["voting_method"].fillna("").astype(str).str.strip().str.upper()
    uo = nc_panel_df["uocava_flag"].astype("boolean").fillna(False)
    dom = nc_panel_df[(vm == "MAIL") & (~uo)].copy()
    if dom.empty:
        return pd.DataFrame()

    dom["race_group"] = map_nc_self_reported_race(dom["race"], dom["ethnicity"])
    dom["outcome"] = classify_nc_status_series(dom["ballot_status"])
    dom["Year"] = pd.to_numeric(dom["election_year"], errors="coerce").astype(int)
    dom["county_fips_2022"] = dom["county_fips_2022"].astype(str).str.strip().str.zfill(5)

    rtn_str = dom["ballot_rtn_dt"].fillna("").astype(str).str.strip()
    has_rtn_dt = rtn_str != ""
    is_final_ret = dom["outcome"].isin({"accepted", "accepted_cured"} | _REJECTIONS)
    dom["is_returned"] = is_final_ret | ((dom["outcome"] == "other_unresolved") & has_rtn_dt)
    dom["is_late"] = dom["outcome"] == "rej_postal_late"
    dom["is_sig_mm"] = dom["outcome"] == "rej_signature_mismatch"
    dom["is_env_obj"] = dom["outcome"].isin({"rej_envelope_objective", "rej_signature_missing"})
    dom["is_env_only"] = dom["outcome"] == "rej_envelope_objective"
    dom["is_cured"] = dom["outcome"] == "accepted_cured"
    # Statutorily curable NC mail defects only (excludes uncurable RETURNED AFTER DEADLINE,
    # administrative/ineligibility rej_other_admin such as DECEASED/FELON/MOVED, and PENDING).
    dom["is_curable_flagged"] = dom["is_cured"] | dom["is_sig_mm"] | dom["is_env_obj"]

    send_dt = pd.to_datetime(dom["ballot_send_dt"], format="%Y-%m-%d", errors="coerce")
    rtn_dt = pd.to_datetime(rtn_str.where(has_rtn_dt, None), format="%Y-%m-%d", errors="coerce")
    eday_ts = dom["Year"].map(
        {yr: pd.Timestamp(dt.isoformat()) for yr, dt in NC_ELECTION_DATES.items()}
    )
    delta_ed = (rtn_dt - eday_ts).dt.days
    lag_days = (rtn_dt - send_dt).dt.days
    # Funnel arrival_curve_n requires only valid return dates within +-180d of Election Day;
    # birdie late_arrival_t3_t0_share additionally requires send_dt.notna() and 0 <= lag <= 180
    # to guard against missing/corrupt send dates and negative/multi-year date-entry typos.
    dom["has_valid_rtn_date"] = dom["is_returned"] & rtn_dt.notna() & delta_ed.between(-180, 180)
    valid_dates = dom["has_valid_rtn_date"] & send_dt.notna() & lag_days.between(0, 180)
    dom["has_valid_dates"] = valid_dates
    dom["is_arrived_t3_t0"] = valid_dates & delta_ed.between(-3, 0)
    dom["is_arrived_t2_t0"] = dom["has_valid_rtn_date"] & delta_ed.between(-2, 0)
    return dom


def compute_nc_county_domestic_totals(
    nc_panel_df: pd.DataFrame,
) -> dict[tuple[int, str], dict[str, int]]:
    """Compute full county domestic-mail denom & numerator totals (including unknown race)."""
    return compute_nc_county_domestic_totals_from_prepared(_prepare_nc_domestic_mail(nc_panel_df))


def build_nc_self_reported_disparity_counts(nc_panel_df: pd.DataFrame) -> pd.DataFrame:
    """Aggregate NC domestic-mail panel into raw state/county x race numerator/denominator rows."""
    dom = _prepare_nc_domestic_mail(nc_panel_df)
    if dom.empty:
        return pd.DataFrame()
    dom = dom[dom["race_group"] != "unknown"].copy()
    if dom.empty:
        return pd.DataFrame()

    metric_specs: tuple[tuple[str, str, str], ...] = (
        ("rej_postal_late_rate", "is_late", "is_returned"),
        ("rej_signature_mismatch_rate", "is_sig_mm", "is_returned"),
        ("rej_objective_envelope_rate", "is_env_obj", "is_returned"),
        ("cure_completion_rate", "is_cured", "is_curable_flagged"),
        ("late_arrival_t3_t0_share", "is_arrived_t3_t0", "has_valid_dates"),
    )
    agg_spec = {
        col: (col, "sum")
        for col in (
            "is_returned",
            "is_late",
            "is_sig_mm",
            "is_env_obj",
            "is_cured",
            "is_curable_flagged",
            "has_valid_dates",
            "is_arrived_t3_t0",
        )
    }

    raw_rows: list[dict[str, Any]] = []
    for geo_level, group_cols in (
        ("county", ["Year", "county_fips_2022", "race_group"]),
        ("state", ["Year", "race_group"]),
    ):
        agg = dom.groupby(group_cols, as_index=False).agg(**agg_spec)
        for rec in agg.to_dict(orient="records"):
            yr = int(rec["Year"])
            rg = str(rec["race_group"])
            cfips = str(rec["county_fips_2022"]) if geo_level == "county" else None
            gid = cfips if cfips is not None else "NC"
            for metric_name, num_col, den_col in metric_specs:
                den = int(rec[den_col])
                if den <= 0:
                    continue
                raw_rows.append(
                    {
                        "Year": yr,
                        "election_type": "general",
                        "State_Abbr": "NC",
                        "geo_level": geo_level,
                        "geo_id": gid,
                        "county_fips_2022": cfips,
                        "return_channel_scope": "mail_only_excl_dropbox_uocava",
                        "outcome_metric": metric_name,
                        "race_group": rg,
                        "race_taxonomy_vintage": RACE_TAXONOMY_VINTAGE_LEGACY,
                        "estimator_method": "self_reported_exact",
                        "control_for_first_time_vbm": False,
                        "denominator_n": den,
                        "numerator_n": float(int(rec[num_col])),
                        "birdie_validation_mae_pp": np.nan,
                        "birdie_race_free_states_status": BIRDIE_RACE_FREE_STATES_STATUS,
                        "lost_votes_understatement_flag": True,
                        "source_dataset_id": f"nc_absentee_panel_{yr}g_domestic_mail",
                    }
                )
    return pd.DataFrame(raw_rows)
