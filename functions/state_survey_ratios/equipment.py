"""Native state-year in-person turnout, poll worker, paperless DRE, and EPB rules.

Pure stdlib + numpy/pandas rules with zero eavs, loguru, network, R2, or PII side effects.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd

from functions._eavs_core.coverage import (
    MIN_COVERAGE_SHARE,
    combine_dual_voter_base_coverage,
    fallback_weight,
)
from functions._eavs_core.io_helpers import col_nonneg, safe_rate
from functions._eavs_core.sentinels import PURE_STRING_SENTINEL_RE
from functions._eavs_core.topic_helpers import (
    RateSpec,
    col_nonneg_cycle,
    col_sentinel,
    filter_ts_and_sentinels,
    group_cols_for,
    merge_rate_specs,
    sum_by_group,
)

_PWORKER_DIFFICULT: frozenset[str] = frozenset({"Somewhat difficult", "Very difficult"})
_PWORKER_LIKERT: frozenset[str] = frozenset(
    {
        "Very difficult",
        "Somewhat difficult",
        "Neither difficult nor easy",
        "Somewhat easy",
        "Very easy",
    }
)
_PWORKER_NO_INFO: str = "Not enough information to answer"


def _compute_in_person_turnout(
    sub: pd.DataFrame, *, sentinels: pd.DataFrame | None = None
) -> tuple[pd.Series, pd.Series]:
    """Compute in-person turnout (`turnout_ed + turnout_ev`) and its combined EAC sentinel."""
    ed = col_nonneg(sub, "turnout_ed").astype("float64")
    ev = col_nonneg(sub, "turnout_ev").astype("float64")
    sent_ed = col_sentinel(sub, "turnout_ed", sentinels)
    sent_ev = col_sentinel(sub, "turnout_ev", sentinels)
    ed_na, ev_na = sent_ed.isin([-88.0, -77.0]), sent_ev.isin([-88.0, -77.0])
    # Guard against material_blank withholding an entire state-year column: if a sibling column is
    # all-NULL for a state-year while non-sentinel offices have the other mode, do not fire the
    # -88/-77 fallback on a withheld state-year.
    gcols = group_cols_for(sub)
    if gcols and all(c in sub.columns for c in gcols):
        gkeys = [sub[c] for c in gcols]
        ed_withheld = ed.isna().groupby(gkeys, dropna=False).transform("all") & (
            ev.notna() & sent_ed.isna()
        ).groupby(gkeys, dropna=False).transform("any")
        ev_withheld = ev.isna().groupby(gkeys, dropna=False).transform("all") & (
            ed.notna() & sent_ev.isna()
        ).groupby(gkeys, dropna=False).transform("any")
        ed_na = ed_na & ~ed_withheld
        ev_na = ev_na & ~ev_withheld
    out = (
        pd.Series(np.nan, index=sub.index, dtype="float64")
        .mask(ed.notna() & ev.notna(), ed + ev)
        .mask(ed.notna() & ev.isna() & ev_na, ed)
        .mask(ed.isna() & ev.notna() & ed_na, ev)
    )
    both_inappl = (((sent_ed == -88.0) & ev_na) | ((sent_ev == -88.0) & ed_na)).fillna(False)
    any_dna = ((sent_ed == -99.0) | (sent_ev == -99.0)).fillna(False)
    comb = (
        pd.Series(np.nan, index=sub.index, dtype="float64")
        .mask(both_inappl, -88.0)
        .mask(any_dna, -99.0)
        .where(out.isna(), np.nan)
    )
    return out, comb


def _classify_pworker_recruit(series: pd.Series) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Vectorized pworker_recruit classification: (is_difficult, is_informative, is_ambiguous)."""
    s = series.astype("string").str.strip()
    non_empty = s.notna() & (s != "")
    sent_vals = {v for v in s[non_empty].unique().tolist() if PURE_STRING_SENTINEL_RE.match(str(v))}
    valid = non_empty & ~s.isin(sent_vals).fillna(False) & (s != _PWORKER_NO_INFO)
    in_likert = s.isin(_PWORKER_LIKERT).fillna(False)

    def _b(mask: pd.Series) -> pd.Series:
        return pd.Series(mask.fillna(False).to_numpy(dtype=bool), index=series.index, dtype="bool")

    return _b(valid & s.isin(_PWORKER_DIFFICULT)), _b(valid & in_likert), _b(valid & ~in_likert)


def _pworker_recruit_summary(
    sub: pd.DataFrame,
    gcols: list[str],
    reg_tot: pd.Series,
    turnout_tot: pd.Series,
    fb_reg: pd.Series,
    min_coverage_share: float,
) -> pd.DataFrame:
    if "pworker_recruit" in sub.columns:
        is_diff, is_info, is_ambig = _classify_pworker_recruit(sub["pworker_recruit"])
    else:
        is_diff = is_info = is_ambig = pd.Series(False, index=sub.index, dtype="bool")
    w_ok = fb_reg.notna() & (fb_reg >= 0)
    rec = sum_by_group(
        sub,
        gcols,
        {
            "_n": pd.Series(1, index=sub.index, dtype=np.int64),
            "_d": is_diff.astype(np.int64),
            "pworker_recruit_responding_jurisdictions": is_info.astype(np.int64),
            "pworker_recruit_ambiguous_count": is_ambig.astype(np.int64),
            "_rt": reg_tot,
            "_ri": reg_tot.where(is_info),
            "_tt": turnout_tot,
            "_ti": turnout_tot.where(is_info),
            "_wi": fb_reg.where(w_ok & is_info),
            "_wd": fb_reg.where(w_ok & is_diff),
        },
    )
    resp = safe_rate(rec["pworker_recruit_responding_jurisdictions"], rec["_n"]).astype("float64")
    v_resp, eff = combine_dual_voter_base_coverage(
        resp, rec["_ri"], rec["_rt"], rec["_ti"], rec["_tt"]
    )
    ok = eff.notna() & (eff >= min_coverage_share)
    d_jur = safe_rate(rec["_d"], rec["pworker_recruit_responding_jurisdictions"]).astype("float64")
    d_vot = safe_rate(rec["_wd"].fillna(0.0), rec["_wi"]).astype("float64")
    return rec[
        [*gcols, "pworker_recruit_responding_jurisdictions", "pworker_recruit_ambiguous_count"]
    ].assign(
        pworker_recruit_response_share=resp,
        pworker_recruit_voter_response_share=v_resp,
        pworker_recruit_difficult_jurisdiction_share=d_jur.where(ok, np.nan),
        pworker_recruit_difficult_voter_share=d_vot.where(ok, np.nan),
    )


def compute_equipment_and_pollworker_metrics(
    ts: pd.DataFrame,
    *,
    sentinels: pd.DataFrame | None = None,
    years: Sequence[int] | None = (2020, 2022, 2024),
    min_coverage_share: float = MIN_COVERAGE_SHARE,
) -> pd.DataFrame:
    """Compute state-year poll worker, paperless DRE, and electronic poll book metrics."""
    sub, sentinels = filter_ts_and_sentinels(ts, sentinels, years)
    if sub.empty:
        return pd.DataFrame()
    gcols = group_cols_for(sub)
    s = {
        c: col_sentinel(sub, c, sentinels, min_year=my)
        for c, my in (
            ("pworker_tot", None),
            ("pworker_new", 2022),
            ("drenovvpat_use", None),
            ("epb_use", 2024),
            ("regist_tot", None),
            ("turnout_tot", None),
        )
    }
    reg_tot = col_nonneg(sub, "regist_tot").astype("float64")
    turnout_tot = col_nonneg(sub, "turnout_tot").astype("float64")
    in_person, s_ip = _compute_in_person_turnout(sub, sentinels=sentinels)
    pw_tot = col_nonneg(sub, "pworker_tot").astype("float64")
    pw_new = col_nonneg_cycle(sub, "pworker_new", min_year=2022)
    dre_use = (
        col_nonneg(sub, "drenovvpat_use")
        .astype("float64")
        .where(lambda x: x.isin([0.0, 1.0]), np.nan)
    )
    epb_use = col_nonneg_cycle(sub, "epb_use", min_year=2024).where(
        lambda x: x.isin([0.0, 1.0]), np.nan
    )
    fb_turn = fallback_weight(sub, gcols, ("turnout_tot", "regist_tot"))
    fb_reg = fallback_weight(sub, gcols, ("regist_tot", "turnout_tot"))
    gkeys = [sub[c] for c in gcols]
    reg_pos = reg_tot.groupby(gkeys, dropna=False).transform("sum", min_count=1).gt(0).fillna(False)
    turn_pos = (
        turnout_tot.groupby(gkeys, dropna=False).transform("sum", min_count=1).gt(0).fillna(False)
    )
    s_fb_reg = (
        pd.Series(np.nan, index=sub.index, dtype="float64")
        .where(~reg_pos, s["regist_tot"])
        .where(~((~reg_pos) & turn_pos), s["turnout_tot"])
    )
    dre_v = reg_tot.where(dre_use == 1.0, 0.0).where(dre_use.notna() & reg_tot.notna())
    epb_v = reg_tot.where(epb_use == 1.0, 0.0).where(epb_use.notna() & reg_tot.notna())
    dre_w = fb_reg.where(dre_use == 1.0, 0.0).where(dre_use.notna() & fb_reg.notna())
    epb_w = fb_reg.where(epb_use == 1.0, 0.0).where(epb_use.notna() & fb_reg.notna())
    sums = {
        "in_person_turnout": in_person,
        "pworker_tot": pw_tot,
        "pworker_ed": col_nonneg(sub, "pworker_ed").astype("float64"),
        "pworker_ev": col_nonneg(sub, "pworker_ev").astype("float64"),
        "pworker_new": pw_new,
        "paperless_dre_jurisdictions": dre_use,
        "paperless_dre_registered_voters": dre_v,
        "epb_jurisdictions": epb_use,
        "epb_registered_voters": epb_v,
    }
    state_df = sum_by_group(sub, gcols, sums)
    for int_col in ("paperless_dre_jurisdictions", "epb_jurisdictions"):
        state_df[int_col] = pd.to_numeric(state_df[int_col], errors="coerce").astype("Int64")
    rec = _pworker_recruit_summary(sub, gcols, reg_tot, turnout_tot, fb_reg, min_coverage_share)
    state_df = state_df.merge(rec, on=gcols, how="left")
    specs = (
        RateSpec(
            "in_person_voters_per_pollworker",
            in_person,
            pw_tot,
            w=fb_turn,
            sent=s_ip,
            denom_sent=s["pworker_tot"],
            fb=fb_turn,
        ),
        RateSpec(
            "new_pollworker_share",
            pw_new,
            pw_tot,
            vzd=(pw_tot == 0),
            sent=s["pworker_new"],
            denom_sent=s["pworker_tot"],
            fb=fb_turn,
            min_year=2022,
            exclude_numer_gt_denom=True,
        ),
        RateSpec(
            "paperless_dre_voter_share",
            dre_w,
            fb_reg,
            sent=s["drenovvpat_use"],
            denom_sent=s_fb_reg,
            fb=fb_reg,
        ),
        RateSpec(
            "epb_voter_share",
            epb_w,
            fb_reg,
            sent=s["epb_use"],
            denom_sent=s_fb_reg,
            fb=fb_reg,
            min_year=2024,
        ),
    )
    return merge_rate_specs(state_df, sub, gcols, specs, min_coverage_share)
