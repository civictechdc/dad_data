"""Native state-year curing, drop-box, SDR, and confirmation-notice rules.

Pure stdlib + numpy/pandas rules with zero eavs, loguru, network, R2, or PII side effects.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd

from functions._eavs_core.coverage import (
    MIN_COVERAGE_SHARE,
    fallback_weight,
    weighted_sentinel_shares,
)
from functions._eavs_core.io_helpers import col_nonneg
from functions._eavs_core.topic_helpers import (
    LIST_MAINTENANCE_METHODOLOGY_NOTE,
    RateSpec,
    any_rate_exceeds_one,
    apply_active_sibling_joint_subset,
    col_nonneg_cycle,
    col_sentinel,
    filter_ts_and_sentinels,
    group_cols_for,
    index_by_year_state,
    merge_rate_specs,
    partition_sum_exceeds_one,
    propagate_parent_not_applicable,
    sum_by_group,
)

_CONFNOTC_BASES: tuple[str, ...] = (
    "confnotc_rate_of_registered",
    "confnotc_unreturned_share",
    "confnotc_undeliverable_share",
    "confnotc_update_share",
    "confnotc_nochange_share",
    "active_share_of_registered",
)
_RATE_SUFFIXES: tuple[str, ...] = (
    "",
    "_coverage_share",
    "_not_available_share",
    "_not_applicable_share",
)
CONFIRMATION_NOTICE_STATE_RATIO_COLUMNS: tuple[str, ...] = (
    *(f"{b}{sfx}" for b in _CONFNOTC_BASES for sfx in _RATE_SUFFIXES),
    "confnotc_share_sum_exceeds_one_flag",
)
_SDR_UNIT_RATES: tuple[str, ...] = (
    "sdr_share_of_turnout",
    "sdr_election_day_share",
    "sdr_non_election_day_share",
)
_CONFNOTC_SHARES: tuple[str, ...] = (
    "confnotc_unreturned_share",
    "confnotc_undeliverable_share",
    "confnotc_nochange_share",
    "confnotc_update_share",
)


def _child_sent(
    sub: pd.DataFrame,
    col: str,
    sentinels: pd.DataFrame | None,
    parent: pd.Series,
    min_year: int | None = None,
) -> pd.Series:
    return propagate_parent_not_applicable(
        col_sentinel(sub, col, sentinels, min_year=min_year), parent
    )


def _where_mail_fits(sub: pd.DataFrame, part: pd.Series) -> pd.Series:
    """A part of the returned ballots, without offices whose mail counts contradict each other."""
    return part.where(sub["mail_impossible"].eq(False))


def _sum_and_rates(
    sub: pd.DataFrame,
    gcols: list[str],
    sums: Mapping[str, pd.Series],
    specs: Sequence[RateSpec],
    min_coverage_share: float,
    default_fb: pd.Series | None = None,
) -> pd.DataFrame:
    state_df = sum_by_group(sub, gcols, sums)
    return merge_rate_specs(state_df, sub, gcols, specs, min_coverage_share, default_fb=default_fb)


def _merge_sentinel_shares(
    state_df: pd.DataFrame,
    sub: pd.DataFrame,
    gcols: list[str],
    sentinel: pd.Series,
    fb_w: pd.Series,
    prefix: str,
    *,
    min_year: int | None = None,
) -> pd.DataFrame:
    cols = (f"{prefix}_not_available_share", f"{prefix}_not_applicable_share")
    sent_df = weighted_sentinel_shares(sub, gcols, sentinel, fb_w).rename(
        columns={"not_available_share": cols[0], "not_applicable_share": cols[1]}
    )
    if min_year is not None:
        inactive = pd.to_numeric(sent_df["Year"], errors="coerce") < min_year
        for col in cols:
            sent_df[col] = sent_df[col].mask(inactive, np.nan)
    return state_df.merge(sent_df, on=gcols, how="left")


def compute_mail_curing_metrics(
    ts: pd.DataFrame,
    *,
    sentinels: pd.DataFrame | None = None,
    years: Sequence[int] | None = (2022, 2024),
    min_coverage_share: float = MIN_COVERAGE_SHARE,
) -> pd.DataFrame:
    """Compute cycle-guarded state-year mail ballot curing metrics (2022/2024)."""
    sub, sentinels = filter_ts_and_sentinels(ts, sentinels, years)
    if sub.empty:
        return pd.DataFrame()
    gcols = group_cols_for(sub)
    s_tot = col_sentinel(sub, "mail_cure_tot", sentinels, min_year=2024)
    s_cnt = col_sentinel(sub, "mail_cure_count", sentinels, min_year=2022)
    s_mail_ret = col_sentinel(sub, "mail_ret", sentinels)
    eff_cnt = propagate_parent_not_applicable(s_cnt, s_tot)
    eff_rej = _child_sent(sub, "mail_cure_rej", sentinels, s_tot, min_year=2024)
    cure_tot = col_nonneg_cycle(sub, "mail_cure_tot", min_year=2024)
    cure_cnt = col_nonneg_cycle(sub, "mail_cure_count", min_year=2022)
    cure_rej = col_nonneg_cycle(sub, "mail_cure_rej", min_year=2024)
    mail_ret = col_nonneg(sub, "mail_ret").astype("float64")
    fb_w = fallback_weight(sub, gcols, ("mail_ret", "regist_tot", "turnout_tot"))
    is_24 = (pd.to_numeric(sub["Year"], errors="coerce") >= 2024).fillna(False).astype("bool")
    joint = apply_active_sibling_joint_subset(
        sub,
        gcols,
        cure_tot,
        [("cnt", cure_cnt, eff_cnt), ("rej", cure_rej, eff_rej)],
        base_vzd=(cure_tot == 0),
        min_coverage_share=min_coverage_share,
        active_year_masks={"cnt": is_24, "rej": is_24},
        exclude_numer_gt_denom=True,
    )
    cnt_j, eff_cnt_j, cnt_vzd = joint["cnt"]
    rej_j, eff_rej_j, rej_vzd = joint["rej"]
    specs = (
        RateSpec(
            "mail_cure_success_rate",
            cnt_j,
            cure_tot,
            vzd=cnt_vzd,
            sent=eff_cnt_j,
            denom_sent=s_tot,
            min_year=2024,
            exclude_numer_gt_denom=True,
        ),
        RateSpec(
            "mail_cure_rejection_rate",
            rej_j,
            cure_tot,
            vzd=rej_vzd,
            sent=eff_rej_j,
            denom_sent=s_tot,
            min_year=2024,
            exclude_numer_gt_denom=True,
        ),
        RateSpec(
            "cured_share_of_returned_mail",
            _where_mail_fits(sub, cure_cnt),
            mail_ret,
            zd_kind="mail",
            sent=eff_cnt,
            denom_sent=s_mail_ret,
            min_year=2022,
            exclude_numer_gt_denom=True,
        ),
    )
    sums = {"mail_cure_tot": cure_tot, "mail_cure_count": cure_cnt, "mail_cure_rej": cure_rej}
    state_df = _sum_and_rates(sub, gcols, sums, specs, min_coverage_share, default_fb=fb_w)
    out = _merge_sentinel_shares(
        state_df, sub, gcols, s_tot.where(is_24, s_cnt), fb_w, "mail_cure", min_year=2022
    )
    out["mail_cure_share_sum_exceeds_one_flag"] = partition_sum_exceeds_one(
        out, ("mail_cure_success_rate", "mail_cure_rejection_rate")
    )
    return out


def compute_dropbox_metrics(
    ts: pd.DataFrame,
    *,
    sentinels: pd.DataFrame | None = None,
    years: Sequence[int] | None = (2022, 2024),
    min_coverage_share: float = MIN_COVERAGE_SHARE,
) -> pd.DataFrame:
    """Compute cycle-guarded state-year ballot drop box metrics (active 2022+; -66 in 2020)."""
    sub, sentinels = filter_ts_and_sentinels(ts, sentinels, years)
    if sub.empty:
        return pd.DataFrame()
    gcols = group_cols_for(sub)
    s_ret = col_sentinel(sub, "mail_ret_dropbox_tot", sentinels, min_year=2022)
    s_tot = col_sentinel(sub, "dropbox_tot", sentinels, min_year=2022)
    s_mail_ret = col_sentinel(sub, "mail_ret", sentinels)
    s_reg = col_sentinel(sub, "regist_tot", sentinels)
    db_tot = col_nonneg_cycle(sub, "dropbox_tot", min_year=2022)
    db_ret = col_nonneg_cycle(sub, "mail_ret_dropbox_tot", min_year=2022)
    mail_ret = col_nonneg(sub, "mail_ret").astype("float64")
    regist_tot = col_nonneg(sub, "regist_tot").astype("float64")
    fb_mail = fallback_weight(sub, gcols, ("mail_ret", "regist_tot", "turnout_tot"))
    fb_reg = fallback_weight(sub, gcols, ("regist_tot", "turnout_tot"))
    sums = {
        "dropbox_tot": db_tot,
        "dropbox_ed_tot": col_nonneg_cycle(sub, "dropbox_ed_tot", min_year=2022),
        "dropbox_ev_tot": col_nonneg_cycle(sub, "dropbox_ev_tot", min_year=2022),
        "mail_ret_dropbox_tot": db_ret,
    }
    specs = (
        RateSpec(
            "dropbox_mail_return_share",
            _where_mail_fits(sub, db_ret),
            mail_ret,
            w=mail_ret,
            zd_kind="mail",
            sent=s_ret,
            denom_sent=s_mail_ret,
            fb=fb_mail,
            min_year=2022,
            exclude_numer_gt_denom=True,
        ),
        RateSpec(
            "dropboxes_per_100k_registered",
            db_tot,
            regist_tot,
            sent=s_tot,
            denom_sent=s_reg,
            fb=fb_reg,
            scale=100_000.0,
            min_year=2022,
        ),
    )
    return _sum_and_rates(sub, gcols, sums, specs, min_coverage_share)


def compute_sdr_metrics(
    ts: pd.DataFrame,
    *,
    sentinels: pd.DataFrame | None = None,
    years: Sequence[int] | None = (2020, 2022, 2024),
    min_coverage_share: float = MIN_COVERAGE_SHARE,
) -> pd.DataFrame:
    """Compute state-year Same-Day Registration (SDR) metrics preserving -99 vs -88."""
    sub, sentinels = filter_ts_and_sentinels(ts, sentinels, years)
    if sub.empty:
        return pd.DataFrame()
    gcols = group_cols_for(sub)
    s_tot = col_sentinel(sub, "sdr_tot", sentinels)
    s_turn = col_sentinel(sub, "turnout_tot", sentinels)
    eff_ed = _child_sent(sub, "sdr_ed", sentinels, s_tot)
    eff_noed = _child_sent(sub, "sdr_noed", sentinels, s_tot, min_year=2020)
    sdr_tot = col_nonneg(sub, "sdr_tot").astype("float64")
    sdr_ed = col_nonneg(sub, "sdr_ed").astype("float64")
    sdr_noed = col_nonneg_cycle(sub, "sdr_noed", min_year=2020)
    turnout_tot = col_nonneg(sub, "turnout_tot").astype("float64")
    fb_w = fallback_weight(sub, gcols, ("turnout_tot", "regist_tot"))
    is_20 = (pd.to_numeric(sub["Year"], errors="coerce") >= 2020).fillna(False).astype("bool")
    joint = apply_active_sibling_joint_subset(
        sub,
        gcols,
        sdr_tot,
        [("sdr_ed", sdr_ed, eff_ed), ("sdr_noed", sdr_noed, eff_noed)],
        base_vzd=(sdr_tot == 0),
        min_coverage_share=min_coverage_share,
        active_year_masks={"sdr_noed": is_20},
    )
    ed_j, eff_ed_j, ed_vzd = joint["sdr_ed"]
    noed_j, eff_noed_j, noed_vzd = joint["sdr_noed"]
    specs = (
        RateSpec("sdr_share_of_turnout", sdr_tot, turnout_tot, sent=s_tot, denom_sent=s_turn),
        RateSpec(
            "sdr_election_day_share", ed_j, sdr_tot, vzd=ed_vzd, sent=eff_ed_j, denom_sent=s_tot
        ),
        RateSpec(
            "sdr_non_election_day_share",
            noed_j,
            sdr_tot,
            vzd=noed_vzd,
            sent=eff_noed_j,
            denom_sent=s_tot,
            min_year=2020,
        ),
    )
    sums = {"sdr_tot": sdr_tot, "sdr_ed": sdr_ed, "sdr_noed": sdr_noed}
    state_df = _sum_and_rates(sub, gcols, sums, specs, min_coverage_share, default_fb=fb_w)
    out = _merge_sentinel_shares(state_df, sub, gcols, s_tot, fb_w, "sdr")
    raw_flag = any_rate_exceeds_one(out, _SDR_UNIT_RATES) | partition_sum_exceeds_one(
        out, ("sdr_election_day_share", "sdr_non_election_day_share")
    )
    present = [c for c in _SDR_UNIT_RATES if c in out.columns]
    any_obs = (
        out[present].notna().any(axis=1)
        if present
        else pd.Series(False, index=out.index, dtype="bool")
    )
    out["sdr_rate_exceeds_one_flag"] = raw_flag.astype("boolean").where(any_obs, pd.NA)
    return out


def _build_confirmation_notice_state_df(
    sub: pd.DataFrame,
    gcols: list[str],
    min_coverage_share: float,
    *,
    sentinels: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Build state-year confirmation-notice ratios plus shared denominator sentinel & fallback."""
    reg_tot = col_nonneg(sub, "regist_tot").astype("float64")
    reg_actv = col_nonneg(sub, "regist_actv").astype("float64")
    c_tot = col_nonneg(sub, "confnotc_tot").astype("float64")
    c_udel = col_nonneg(sub, "confnotc_udeliv").astype("float64")
    c_unret = col_nonneg(sub, "confnotc_unret").astype("float64")
    c_nochg = col_nonneg(sub, "confnotc_nochange").astype("float64")
    c_upd = col_nonneg_cycle(sub, "confnotc_update", min_year=2024)
    s_tot = col_sentinel(sub, "confnotc_tot", sentinels)
    s_reg = col_sentinel(sub, "regist_tot", sentinels)
    s_actv = col_sentinel(sub, "regist_actv", sentinels)
    s_unret = _child_sent(sub, "confnotc_unret", sentinels, s_tot)
    s_udel = _child_sent(sub, "confnotc_udeliv", sentinels, s_tot)
    s_upd = _child_sent(sub, "confnotc_update", sentinels, s_tot, min_year=2024)
    s_nochg = _child_sent(sub, "confnotc_nochange", sentinels, s_tot)
    fb_w = fallback_weight(sub, gcols, ("regist_tot", "turnout_tot"))
    is_24 = (pd.to_numeric(sub["Year"], errors="coerce") >= 2024).fillna(False).astype("bool")
    joint = apply_active_sibling_joint_subset(
        sub,
        gcols,
        c_tot,
        [
            ("unret", c_unret, s_unret),
            ("udel", c_udel, s_udel),
            ("nochg", c_nochg, s_nochg),
            ("upd", c_upd, s_upd),
        ],
        base_vzd=(c_tot == 0),
        min_coverage_share=min_coverage_share,
        active_year_masks={"upd": is_24},
    )
    unret_j, s_unret_j, v_unret = joint["unret"]
    udel_j, s_udel_j, v_udel = joint["udel"]
    nochg_j, s_nochg_j, v_nochg = joint["nochg"]
    upd_j, s_upd_j, v_upd = joint["upd"]
    sums = {
        "confnotc_tot": c_tot,
        "confnotc_udeliv": c_udel,
        "confnotc_unret": c_unret,
        "confnotc_nochange": c_nochg,
        "confnotc_update": c_upd,
        "confnotc_invalid": col_nonneg(sub, "confnotc_invalid").astype("float64"),
    }
    specs = (
        RateSpec("confnotc_rate_of_registered", c_tot, reg_tot, sent=s_tot, denom_sent=s_reg),
        RateSpec(
            "confnotc_unreturned_share",
            unret_j,
            c_tot,
            vzd=v_unret,
            sent=s_unret_j,
            denom_sent=s_tot,
        ),
        RateSpec(
            "confnotc_undeliverable_share",
            udel_j,
            c_tot,
            vzd=v_udel,
            sent=s_udel_j,
            denom_sent=s_tot,
        ),
        RateSpec(
            "confnotc_update_share",
            upd_j,
            c_tot,
            vzd=v_upd,
            sent=s_upd_j,
            denom_sent=s_tot,
            min_year=2024,
        ),
        RateSpec(
            "confnotc_nochange_share", nochg_j, c_tot, vzd=v_nochg, sent=s_nochg_j, denom_sent=s_tot
        ),
        RateSpec("active_share_of_registered", reg_actv, reg_tot, sent=s_actv, denom_sent=s_reg),
    )
    notices = _sum_and_rates(sub, gcols, sums, specs, min_coverage_share, default_fb=fb_w)
    notices["confnotc_share_sum_exceeds_one_flag"] = any_rate_exceeds_one(
        notices, _CONFNOTC_SHARES
    ) | partition_sum_exceeds_one(notices, _CONFNOTC_SHARES)
    notices.attrs["methodology_note"] = LIST_MAINTENANCE_METHODOLOGY_NOTE
    return notices, s_tot, fb_w


def compute_confirmation_notice_state_ratios(
    ts: pd.DataFrame,
    *,
    sentinels: pd.DataFrame | None = None,
    years: Sequence[int] | None = (2020, 2022, 2024),
    min_coverage_share: float = MIN_COVERAGE_SHARE,
) -> pd.DataFrame:
    """Return coverage-gated confirmation-notice ratios indexed by `(Year, State_Abbr)`."""
    sub, sent_sub = filter_ts_and_sentinels(ts, sentinels, years)
    if sub.empty:
        empty = pd.DataFrame()
        empty.attrs["methodology_note"] = LIST_MAINTENANCE_METHODOLOGY_NOTE
        return index_by_year_state(
            empty,
            CONFIRMATION_NOTICE_STATE_RATIO_COLUMNS,
            context="confirmation_notice_state_ratios",
        )
    notices, _, _ = _build_confirmation_notice_state_df(
        sub, group_cols_for(sub), min_coverage_share, sentinels=sent_sub
    )
    return index_by_year_state(
        notices, CONFIRMATION_NOTICE_STATE_RATIO_COLUMNS, context="confirmation_notice_state_ratios"
    )
