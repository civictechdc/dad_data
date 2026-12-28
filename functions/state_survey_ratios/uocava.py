"""Native state-year UOCAVA ratio, structural quarantine, and cross-item anomaly rules.

Pure stdlib + numpy/pandas rules with zero eavs, loguru, network, R2, or PII side effects.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Sequence
import logging

import numpy as np
import pandas as pd

from functions._eavs_core.coverage import MIN_COVERAGE_SHARE
from functions._eavs_core.fips_helpers import normalize_fips_scalar
from functions._eavs_core.io_helpers import col_nonneg, safe_rate
from functions._eavs_core.topic_helpers import (
    RateSpec,
    any_rate_exceeds_one,
    apply_active_sibling_joint_subset,
    col_nonneg_cycle,
    col_sentinel,
    filter_ts_and_sentinels,
    group_cols_for,
    merge_rate_specs,
    partition_sum_exceeds_one,
    sum_by_group,
)

logger = logging.getLogger(__name__)

UOCAVA_QUARANTINE_THRESHOLD: float = 0.5
UOCAVA_QUARANTINE_REASON: str = "trans_tot_equals_mail_trans_tot_with_missing_retrn"
_US_TERRITORY_ABBRS: frozenset[str] = frozenset({"AS", "GU", "MP", "PR", "VI"})
_UOCAVA_UNIT_INTERVAL_RATES: tuple[str, ...] = (
    "uocava_return_rate",
    "uocava_count_rate",
    "uocava_rejection_rate",
    "uocava_late_rejection_share",
    "uocava_signature_rejection_share",
    "fpca_rejection_rate",
)
_UOCAVA_REJ_SUBITEMS: tuple[tuple[str, str], ...] = (
    ("rej_late_tot", "rej_late_gt_rej_tot"),
    ("rej_sign_tot", "rej_sign_gt_rej_tot"),
    ("rej_postmark_tot", "rej_postmark_gt_rej_tot"),
    ("rej_oth_tot", "rej_oth_gt_rej_tot"),
)
_UOCAVA_RAW_SUM_COLS: tuple[str, ...] = (
    "trans_tot",
    "retrn_tot",
    "count_tot",
    "rej_tot",
    "rej_late_tot",
    "rej_sign_tot",
    "rej_postmark_tot",
    "rej_oth_tot",
    "fpca_tot",
    "fpca_rej_tot",
    "fwab_rec_tot",
    "fwab_count_tot",
    "fwab_rej_tot",
)
_ID_COLS: tuple[str, ...] = (
    "eavs_row_id",
    "Year",
    "State_Full",
    "State_Abbr",
    "FIPSCode",
    "county_fips",
    "Jurisdiction_Name",
)


def _is_statewide_uocava_geo(fips_code: object, state_abbr: object) -> bool:
    """Return True for statewide or territory-statewide EAVS FIPS geographies (incl. AK)."""
    st_up = (
        str(state_abbr).strip().upper()
        if state_abbr is not None and not pd.isna(state_abbr)
        else ""
    )
    if st_up in _US_TERRITORY_ABBRS or st_up == "AK":
        return True
    code = normalize_fips_scalar(fips_code)
    return (
        code is not None
        and code.isascii()
        and code.isdigit()
        and (
            len(code) == 2
            or (len(code) == 10 and code[2:5] == "000")
            or (len(code) == 5 and st_up != "WI" and (code[2:5] == "000" or code.startswith("000")))
        )
    )


def _uocava_statewide_unit_exempt_mask(
    sub: pd.DataFrame, group_cols: list[str], trans: pd.Series, regist_tot: pd.Series
) -> pd.Series:
    """Exempt municipal rows in state-years with a dedicated statewide UOCAVA unit (e.g. ME)."""
    if "Jurisdiction_Name" not in sub.columns:
        return pd.Series(False, index=sub.index, dtype="bool")
    is_name = (
        sub["Jurisdiction_Name"]
        .astype("string")
        .str.strip()
        .str.upper()
        .str.startswith("UOCAVA")
        .fillna(False)
    )
    if "FIPSCode" in sub.columns:
        states = sub["State_Abbr"].tolist() if "State_Abbr" in sub.columns else [None] * len(sub)
        is_fips = pd.Series(
            [
                _is_statewide_uocava_geo(code, st)
                for code, st in zip(sub["FIPSCode"].tolist(), states, strict=True)
            ],
            index=sub.index,
            dtype="bool",
        )
    else:
        is_fips = pd.Series(True, index=sub.index, dtype="bool")
    is_ded = (is_name & is_fips & (trans > 0) & regist_tot.isna()).astype("bool")
    gkeys = [sub[c] for c in group_cols]
    has_ded = is_ded.groupby(gkeys, dropna=False).transform("any").fillna(False)
    other_pos = (
        ((~is_ded) & (trans > 0)).groupby(gkeys, dropna=False).transform("any").fillna(False)
    )
    return (has_ded & (~other_pos) & (~is_ded)).astype("bool")


def detect_uocava_structural_quarantine(
    ts: pd.DataFrame, *, threshold: float = UOCAVA_QUARANTINE_THRESHOLD
) -> pd.DataFrame:
    """Detect state-years where UOCAVA trans_tot duplicates domestic mail_trans_tot (AL 2024)."""
    gcols = group_cols_for(ts)
    if ts.empty:
        return pd.DataFrame(
            columns=[
                *gcols,
                "uocava_pos_trans_jurisdictions",
                "uocava_eq_mail_missing_retrn_count",
                "uocava_eq_mail_missing_retrn_share",
                "uocava_structural_quarantine_flag",
                "uocava_quarantine_reason",
            ]
        )
    trans = col_nonneg(ts, "trans_tot").astype("float64")
    retrn = col_nonneg(ts, "retrn_tot").astype("float64")
    pos_trans = trans.notna() & (trans > 0)
    if "mail_trans_tot" in ts.columns:
        mail_trans = col_nonneg(ts, "mail_trans_tot").astype("float64")
        suspect = pos_trans & mail_trans.notna() & np.isclose(trans, mail_trans) & retrn.isna()
    else:
        suspect = pd.Series(False, index=ts.index, dtype="bool")

    agg = sum_by_group(
        ts,
        gcols,
        {
            "uocava_pos_trans_jurisdictions": pos_trans.astype(np.int64),
            "uocava_eq_mail_missing_retrn_count": suspect.astype(np.int64),
        },
    )
    share = (
        safe_rate(agg["uocava_eq_mail_missing_retrn_count"], agg["uocava_pos_trans_jurisdictions"])
        .astype("float64")
        .fillna(0.0)
    )
    flagged = (agg["uocava_pos_trans_jurisdictions"] > 0) & (share >= threshold)
    agg["uocava_eq_mail_missing_retrn_share"] = share
    agg["uocava_structural_quarantine_flag"] = flagged.astype("bool")
    agg["uocava_quarantine_reason"] = pd.Series(
        np.where(flagged, UOCAVA_QUARANTINE_REASON, None), index=agg.index, dtype="string"
    )
    return agg


def detect_uocava_cross_item_anomalies(ts: pd.DataFrame) -> pd.DataFrame:
    """Flag jurisdiction-years where UOCAVA sub-items exceed totals (e.g. Harris TX 2024)."""
    id_cols = [c for c in _ID_COLS if c in ts.columns]
    out_cols = [*id_cols, "anomaly_type", "subitem_value", "total_value"]
    if ts.empty:
        return pd.DataFrame(columns=out_cols)

    trans = col_nonneg(ts, "trans_tot").astype("float64")
    retrn = col_nonneg(ts, "retrn_tot").astype("float64")
    count = col_nonneg(ts, "count_tot").astype("float64")
    rej = col_nonneg(ts, "rej_tot").astype("float64")
    count_plus_rej = (count + rej).where(count.notna() & rej.notna())
    fpca_tot = col_nonneg(ts, "fpca_tot").astype("float64")
    fpca_rej = col_nonneg(ts, "fpca_rej_tot").astype("float64")
    fwab_rec = col_nonneg(ts, "fwab_rec_tot").astype("float64")
    fwab_count = col_nonneg(ts, "fwab_count_tot").astype("float64")
    fwab_rej = (
        col_nonneg_cycle(ts, "fwab_rej_tot", min_year=2008, max_year=2022, exclude_years=(2018,))
        if "Year" in ts.columns
        else col_nonneg(ts, "fwab_rej_tot").astype("float64")
    )
    fwab_count_plus_rej = (fwab_count + fwab_rej).where(fwab_count.notna() & fwab_rej.notna())
    sub_df = pd.DataFrame(
        {c: col_nonneg(ts, c).astype("float64") for c, _ in _UOCAVA_REJ_SUBITEMS},
        index=ts.index,
    )
    sub_sum = sub_df.fillna(0.0).sum(axis=1).where(sub_df.notna().any(axis=1))
    checks = [
        *[(name, sub_df[c], rej) for c, name in _UOCAVA_REJ_SUBITEMS],
        ("rej_subitems_sum_gt_rej_tot", sub_sum, rej),
        ("count_gt_retrn_tot", count, retrn),
        ("rej_gt_retrn_tot", rej, retrn),
        ("count_plus_rej_gt_retrn_tot", count_plus_rej, retrn),
        ("retrn_gt_trans_tot", retrn, trans),
        ("fpca_rej_gt_fpca_tot", fpca_rej, fpca_tot),
        ("fwab_count_gt_fwab_rec", fwab_count, fwab_rec),
        ("fwab_rej_gt_fwab_rec", fwab_rej, fwab_rec),
        ("fwab_count_plus_rej_gt_fwab_rec", fwab_count_plus_rej, fwab_rec),
    ]
    frames: list[pd.DataFrame] = []
    for anom_name, sub_vals, tot_vals in checks:
        m = (sub_vals.notna() & tot_vals.notna() & (sub_vals > tot_vals + 1e-9)).fillna(False)
        if m.any():
            chunk = ts.loc[m, id_cols].copy()
            chunk["anomaly_type"] = anom_name
            chunk["subitem_value"] = sub_vals.loc[m].astype("float64").to_numpy()
            chunk["total_value"] = tot_vals.loc[m].astype("float64").to_numpy()
            frames.append(chunk)
    if not frames:
        return pd.DataFrame(columns=out_cols)
    out = pd.concat(frames, ignore_index=True)
    out["anomaly_type"] = out["anomaly_type"].astype("string")
    return out[out_cols]


def compute_uocava_metrics(
    ts: pd.DataFrame,
    *,
    sentinels: pd.DataFrame | None = None,
    years: Sequence[int] | None = (2020, 2022, 2024),
    min_coverage_share: float = MIN_COVERAGE_SHARE,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Compute state-year UOCAVA metrics and jurisdiction-level cross-item anomalies."""
    sub, sentinels = filter_ts_and_sentinels(ts, sentinels, years)
    if sub.empty:
        return pd.DataFrame(), detect_uocava_cross_item_anomalies(sub)

    gcols = group_cols_for(sub)
    sent_cols = (
        "trans_tot",
        "retrn_tot",
        "count_tot",
        "rej_tot",
        "rej_late_tot",
        "rej_sign_tot",
        "fpca_tot",
        "fpca_rej_tot",
    )
    sent = {c: col_sentinel(sub, c, sentinels) for c in sent_cols}
    trans = col_nonneg(sub, "trans_tot").astype("float64")
    retrn = col_nonneg(sub, "retrn_tot").astype("float64")
    count = col_nonneg(sub, "count_tot").astype("float64")
    rej = col_nonneg(sub, "rej_tot").astype("float64")
    rej_late = col_nonneg(sub, "rej_late_tot").astype("float64")
    rej_sign = col_nonneg(sub, "rej_sign_tot").astype("float64")
    fpca_tot = col_nonneg(sub, "fpca_tot").astype("float64")
    fpca_rej = col_nonneg(sub, "fpca_rej_tot").astype("float64")
    exempt = _uocava_statewide_unit_exempt_mask(
        sub, gcols, trans, col_nonneg(sub, "regist_tot").astype("float64")
    )
    has_exempt = (
        exempt.groupby([sub[c] for c in gcols], dropna=False)
        .transform("any")
        .fillna(False)
        .astype("bool")
    )

    quarantine_df = detect_uocava_structural_quarantine(sub)
    anomalies_df = detect_uocava_cross_item_anomalies(sub)
    raw_sums = {
        f"{c}_raw": (
            col_nonneg_cycle(sub, c, min_year=2008, max_year=2022, exclude_years=(2018,))
            if c == "fwab_rej_tot"
            else col_nonneg(sub, c).astype("float64")
        )
        for c in _UOCAVA_RAW_SUM_COLS
    }
    state_df = sum_by_group(sub, gcols, raw_sums).merge(quarantine_df, on=gcols, how="left")

    z_tr, z_fpca = (trans == 0), (fpca_tot == 0)
    z_ret = z_tr | (retrn == 0)
    z_rej = z_ret | (rej == 0)

    uoc_joint = apply_active_sibling_joint_subset(
        sub,
        gcols,
        retrn,
        [("count", count, sent["count_tot"]), ("rej", rej, sent["rej_tot"])],
        base_vzd=z_ret,
        exempt_rows=exempt,
        min_coverage_share=min_coverage_share,
    )
    count_joint, s_count_joint, z_count_joint = uoc_joint["count"]
    rej_joint, s_rej_joint, z_rej_joint = uoc_joint["rej"]

    uoc_rej_joint = apply_active_sibling_joint_subset(
        sub,
        gcols,
        rej,
        [
            ("rej_late", rej_late, sent["rej_late_tot"]),
            ("rej_sign", rej_sign, sent["rej_sign_tot"]),
        ],
        base_vzd=z_rej,
        exempt_rows=exempt,
        min_coverage_share=min_coverage_share,
    )
    rej_late_joint, s_rej_late_joint, z_rej_late_joint = uoc_rej_joint["rej_late"]
    rej_sign_joint, s_rej_sign_joint, z_rej_sign_joint = uoc_rej_joint["rej_sign"]

    specs = (
        RateSpec(
            "uocava_return_rate",
            retrn,
            trans,
            vzd=z_tr,
            exempt=exempt,
            sent=sent["retrn_tot"],
            denom_sent=sent["trans_tot"],
        ),
        RateSpec(
            "uocava_count_rate",
            count_joint,
            retrn,
            vzd=z_count_joint,
            exempt=exempt,
            sent=s_count_joint,
            denom_sent=sent["retrn_tot"],
        ),
        RateSpec(
            "uocava_rejection_rate",
            rej_joint,
            retrn,
            vzd=z_rej_joint,
            exempt=exempt,
            sent=s_rej_joint,
            denom_sent=sent["retrn_tot"],
        ),
        RateSpec(
            "uocava_late_rejection_share",
            rej_late_joint,
            rej,
            vzd=z_rej_late_joint,
            exempt=exempt,
            sent=s_rej_late_joint,
            denom_sent=sent["rej_tot"],
        ),
        RateSpec(
            "uocava_signature_rejection_share",
            rej_sign_joint,
            rej,
            vzd=z_rej_sign_joint,
            exempt=exempt,
            sent=s_rej_sign_joint,
            denom_sent=sent["rej_tot"],
        ),
        RateSpec(
            "fpca_rejection_rate",
            fpca_rej,
            fpca_tot,
            vzd=z_fpca,
            exempt=exempt,
            sent=sent["fpca_rej_tot"],
            denom_sent=sent["fpca_tot"],
        ),
    )
    state_df = merge_rate_specs(
        state_df,
        sub,
        gcols,
        specs,
        min_coverage_share,
        default_fb=trans.where(has_exempt, np.nan),
    )

    q_mask = state_df["uocava_structural_quarantine_flag"].fillna(False).astype("bool")
    for base_col in ("trans_tot", "retrn_tot", "count_tot", "rej_tot"):
        state_df[f"{base_col}_clean"] = state_df[f"{base_col}_raw"].mask(q_mask, np.nan)
    if q_mask.any():
        labels = [
            f"{st} {int(yr)}"
            for st, yr in zip(
                state_df.loc[q_mask, "State_Abbr"], state_df.loc[q_mask, "Year"], strict=True
            )
        ]
        logger.warning(
            "Quarantined %d UOCAVA state-year(s) (%s): %s",
            int(q_mask.sum()),
            ", ".join(labels),
            UOCAVA_QUARANTINE_REASON,
        )
        for sp in specs:
            state_df[sp.name] = state_df[sp.name].mask(q_mask, np.nan)

    uocava_raw_flag = (
        any_rate_exceeds_one(state_df, _UOCAVA_UNIT_INTERVAL_RATES)
        | partition_sum_exceeds_one(state_df, ("uocava_count_rate", "uocava_rejection_rate"))
        | partition_sum_exceeds_one(
            state_df, ("uocava_late_rejection_share", "uocava_signature_rejection_share")
        )
    )
    uocava_present = [c for c in _UOCAVA_UNIT_INTERVAL_RATES if c in state_df.columns]
    uocava_any_obs = (
        state_df[uocava_present].notna().any(axis=1)
        if uocava_present
        else pd.Series(False, index=state_df.index, dtype="bool")
    )
    state_df["uocava_rate_exceeds_one_flag"] = uocava_raw_flag.astype("boolean").where(
        uocava_any_obs, pd.NA
    )

    anom_cols = ("uocava_cross_item_anomaly_count", "uocava_cross_item_anomaly_jurisdictions")
    if anomalies_df.empty:
        for col in anom_cols:
            state_df[col] = np.int64(0)
    else:
        akeys = [c for c in gcols if c in anomalies_df.columns]
        j_id = pd.Series(pd.NA, index=anomalies_df.index, dtype="string")
        for cand in ("eavs_row_id", "FIPSCode", "Jurisdiction_Name"):
            if cand in anomalies_df.columns:
                vals = anomalies_df[cand].astype("string").str.strip()
                j_id = j_id.fillna(vals.mask(vals == "", pd.NA))
        row_fallback = pd.Series(
            [f"__row_{i}" for i in range(len(anomalies_df))],
            index=anomalies_df.index,
            dtype="string",
        )
        anom_with_j = anomalies_df[akeys].assign(_j_id=j_id.fillna(row_fallback))
        grp = anom_with_j.groupby(akeys, as_index=False)
        acnt = grp.size().rename(columns={"size": anom_cols[0]})
        acnt[anom_cols[1]] = grp["_j_id"].nunique()["_j_id"]
        state_df = state_df.merge(acnt, on=akeys, how="left")
        for col in anom_cols:
            state_df[col] = state_df[col].fillna(0).astype(np.int64)
    return state_df, anomalies_df
