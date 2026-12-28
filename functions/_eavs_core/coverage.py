"""Shared dual-coverage gating and sentinel-aware state-rate builders.

Pure stdlib + numpy/pandas utilities with zero eavs, loguru, network, R2, or PII side effects.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import logging

import numpy as np
import pandas as pd

from functions._eavs_core.io_helpers import col_nonneg, nonneg_float, safe_rate

logger = logging.getLogger(__name__)

MIN_COVERAGE_SHARE: float = 0.80
_GROUP_COLS: tuple[str, ...] = ("State_Full", "State_Abbr", "Year")


@dataclass(frozen=True)
class MatchedCoverage:
    """Shared dual-coverage and 3-way zero-denominator accounting for matched rates."""

    group: pd.DataFrame
    both_ok: pd.Series
    zero_denom_anomaly: pd.Series
    numer_gt_denom_anomaly: pd.Series
    verified_zero: pd.Series
    row_coverage_share: pd.Series
    row_meets_coverage_threshold: pd.Series


def combine_dual_voter_base_coverage(
    primary_cov: pd.Series,
    rt_cov: pd.Series,
    rt_tot: pd.Series,
    tt_cov: pd.Series,
    tt_tot: pd.Series,
) -> tuple[pd.Series, pd.Series]:
    """Combine primary coverage with `min(regist_tot_cov, turnout_tot_cov)` dual gate.

    Takes `np.fmin` across whichever voter-base columns have positive group sum, falling back to
    `primary_cov` ONLY when neither `regist_tot` nor `turnout_tot` sums > 0 (minimal synthetic
    fixtures). Returns `(voter_base_cov, effective_cov)`.
    """
    cov_rt = safe_rate(rt_cov.fillna(0.0), rt_tot).astype("float64")
    cov_tt = safe_rate(tt_cov.fillna(0.0), tt_tot).astype("float64")
    vb_raw = pd.Series(np.fmin(cov_rt, cov_tt), index=primary_cov.index, dtype="float64")
    vb_cov = vb_raw.where(vb_raw.notna(), primary_cov)
    eff_cov = pd.Series(np.minimum(primary_cov, vb_cov), index=primary_cov.index, dtype="float64")
    return vb_cov, eff_cov


def fallback_weight(
    df: pd.DataFrame,
    group_cols: Sequence[str],
    candidates: Sequence[str],
) -> pd.Series:
    """Pick per-group positive row weight from `candidates`, falling back to `1.0`."""
    weight = pd.Series(np.nan, index=df.index, dtype="float64")
    assigned = pd.Series(False, index=df.index, dtype="bool")
    gkeys = [df[c] for c in group_cols]
    for col in candidates:
        if col not in df.columns:
            continue
        cand = col_nonneg(df, col).astype("float64")
        grp_pos = cand.groupby(gkeys, dropna=False).transform("sum", min_count=1)
        use = (~assigned) & grp_pos.notna() & (grp_pos > 0)
        if use.any():
            weight = weight.where(~use, cand)
            assigned |= use
    return weight.where(assigned, 1.0)


def combine_rate_sentinels(
    numer_sentinel: pd.Series | None,
    denom_sentinel: pd.Series | None,
) -> pd.Series | None:
    """Combine numerator and denominator EAC sentinel codes for ratio missingness accounting.

    Prioritizes `-88` (Does Not Apply) whenever `denom_sentinel == -88`, keeps `numer_sentinel`
    where present (preferring `-99` from `denom_sentinel` over child `-77` valid skips), and
    fills remaining gaps from `denom_sentinel`.
    """
    if numer_sentinel is None and denom_sentinel is None:
        return None
    if denom_sentinel is None:
        assert numer_sentinel is not None
        arr = pd.to_numeric(numer_sentinel, errors="coerce").to_numpy(
            dtype="float64", na_value=np.nan
        )
        return pd.Series(arr, index=numer_sentinel.index, dtype="float64")
    if numer_sentinel is None:
        arr = pd.to_numeric(denom_sentinel, errors="coerce").to_numpy(
            dtype="float64", na_value=np.nan
        )
        return pd.Series(arr, index=denom_sentinel.index, dtype="float64")

    n_arr = pd.to_numeric(numer_sentinel, errors="coerce").to_numpy(
        dtype="float64", na_value=np.nan
    )
    d_arr = pd.to_numeric(denom_sentinel, errors="coerce").to_numpy(
        dtype="float64", na_value=np.nan
    )
    n_s = pd.Series(n_arr, index=numer_sentinel.index, dtype="float64")
    d_s = pd.Series(d_arr, index=denom_sentinel.index, dtype="float64").reindex(n_s.index)
    out = n_s.fillna(d_s)
    # If the child numerator was skipped (-77) while the denominator itself is -99 (DNA),
    # attribute missingness to -99 rather than a valid skip.
    out = out.mask(((n_s == -77.0) & (d_s == -99.0)).fillna(False), -99.0)
    # Legal denominator inapplicability (-88) makes the entire ratio inapplicable.
    out = out.mask((d_s == -88.0).fillna(False), -88.0)
    return out.astype("float64")


def weighted_sentinel_shares(
    df: pd.DataFrame,
    group_cols: Sequence[str],
    sentinel: pd.Series,
    weight: pd.Series,
) -> pd.DataFrame:
    """Compute group-level weighted shares of `-99` (not available) and `-88` (not applicable)."""
    gcols = list(group_cols)
    sent_num = pd.Series(
        pd.to_numeric(sentinel, errors="coerce").to_numpy(dtype="float64", na_value=np.nan),
        index=df.index,
        dtype="float64",
    )
    w = pd.Series(
        pd.to_numeric(weight, errors="coerce").to_numpy(dtype="float64", na_value=np.nan),
        index=df.index,
        dtype="float64",
    )
    w_ok = w.notna() & (w >= 0)
    agg = (
        df[gcols]
        .assign(
            _w_tot=w.where(w_ok),
            _w_99=w.where(w_ok & (sent_num == -99.0)),
            _w_88=w.where(w_ok & (sent_num == -88.0)),
        )
        .groupby(gcols, as_index=False)[["_w_tot", "_w_99", "_w_88"]]
        .sum(min_count=1)
    )
    return agg[gcols].assign(
        not_available_share=safe_rate(agg["_w_99"].fillna(0.0), agg["_w_tot"]).astype("float64"),
        not_applicable_share=safe_rate(agg["_w_88"].fillna(0.0), agg["_w_tot"]).astype("float64"),
    )


def _resolve_sentinel_fallback_weight(
    ts: pd.DataFrame,
    gcols: Sequence[str],
    sent_row: pd.Series,
    preferred: pd.Series | None,
) -> pd.Series:
    """Pick per-group fallback weight covering active sentinel rows (falling back to 1.0)."""
    cands: list[pd.Series] = []
    if preferred is not None:
        cands.append(nonneg_float(preferred).astype("float64"))
    for col in ("regist_tot", "turnout_tot"):
        if col in ts.columns:
            cands.append(col_nonneg(ts, col).astype("float64"))

    gkeys = [ts[c] for c in gcols]
    weight = pd.Series(np.nan, index=ts.index, dtype="float64")
    assigned = pd.Series(False, index=ts.index, dtype="bool")

    for cand in cands:
        grp_pos = cand.groupby(gkeys, dropna=False).transform("sum", min_count=1)
        miss_sent = (
            (sent_row & (cand.isna() | (cand <= 0)))
            .groupby(gkeys, dropna=False)
            .transform("any")
            .fillna(False)
            .to_numpy(dtype=bool)
        )
        use = (~assigned) & grp_pos.notna() & (grp_pos > 0) & (~miss_sent)
        if use.any():
            weight = weight.where(~use, cand)
            assigned |= use

    if (~assigned).any():
        best_cov = pd.Series(-1, index=ts.index, dtype="int64")
        best_weight = pd.Series(np.nan, index=ts.index, dtype="float64")
        best_found = pd.Series(False, index=ts.index, dtype="bool")
        for cand in cands:
            grp_pos = cand.groupby(gkeys, dropna=False).transform("sum", min_count=1)
            pos_ok = (~assigned) & grp_pos.notna() & (grp_pos > 0)
            if not pos_ok.any():
                continue
            cov_cnt = (
                (sent_row & cand.notna() & (cand > 0))
                .astype(np.int64)
                .groupby(gkeys, dropna=False)
                .transform("sum")
            )
            better = pos_ok & (cov_cnt > best_cov)
            if better.any():
                best_cov = best_cov.where(~better, cov_cnt)
                best_weight = best_weight.where(~better, cand)
                best_found |= better
        weight = weight.where(~best_found, best_weight)
        assigned |= best_found

    return weight.where(assigned, 1.0)


def _sentinel_bad_mask(
    index: pd.Index,
    numer: pd.Series,
    clean_numer: pd.Series,
    numer_sentinel: pd.Series | None,
) -> pd.Series:
    """Return True where `numer` carries raw `-88`/`-99` or is NA with `-88`/`-99` sentinel."""
    raw_n = pd.to_numeric(numer, errors="coerce").reindex(index).astype("float64")
    sent_bad = raw_n.isin([-88.0, -99.0]).fillna(False).astype("bool")
    if numer_sentinel is not None:
        s_num = pd.to_numeric(numer_sentinel, errors="coerce").reindex(index).astype("float64")
        sent_bad = (
            sent_bad
            | (clean_numer.reindex(index).isna() & s_num.isin([-88.0, -99.0]).fillna(False))
        ).astype("bool")
    return sent_bad


def verified_zero_denom_mask(
    ts: pd.DataFrame,
    zero_denom_kind: str | None,
    denom: pd.Series,
    numer: pd.Series,
    numer_sent: pd.Series | None = None,
) -> pd.Series:
    """Identify verified zero-activity jurisdictions counted as covered in voter-base share.

    Excludes rows whose numerator is missing and carries an explicit `-88` (Does Not Apply) or
    `-99` (Data Not Available) sentinel (either via `numer_sent` or raw `numer`), so statutory
    inapplicability and missing numerators are never erased as verified zeros.
    """
    d = nonneg_float(denom).astype("float64")
    n = nonneg_float(numer).astype("float64")
    not_sent_excluded = ~_sentinel_bad_mask(ts.index, numer, n, numer_sent)
    if zero_denom_kind == "mail":
        turnout_mail = col_nonneg(ts, "turnout_mail").astype("float64")
        return ((d == 0) & (turnout_mail == 0) & ~(n > 0) & not_sent_excluded).astype("bool")
    if zero_denom_kind == "prov":
        prov_tot = col_nonneg(ts, "prov_tot").astype("float64")
        return ((d.isna() | (d == 0)) & (prov_tot == 0) & ~(n > 0) & not_sent_excluded).astype(
            "bool"
        )
    if zero_denom_kind == "reg":
        reg_tot = col_nonneg(ts, "reg_tot").astype("float64")
        return ((d.isna() | (d == 0)) & (reg_tot == 0) & ~(n > 0) & not_sent_excluded).astype(
            "bool"
        )
    return pd.Series(False, index=ts.index, dtype="bool")


def compute_matched_coverage(
    ts: pd.DataFrame,
    numer: pd.Series,
    denom: pd.Series,
    *,
    group_cols: Sequence[str] = _GROUP_COLS,
    coverage_weight: pd.Series | None = None,
    zero_denom_kind: str | None = None,
    verified_zero_denom: pd.Series | None = None,
    exempt_rows: pd.Series | None = None,
    numer_sentinel: pd.Series | None = None,
    min_coverage_share: float = MIN_COVERAGE_SHARE,
    exclude_numer_gt_denom: bool = False,
) -> MatchedCoverage:
    """Compute dual-coverage (metric weight + voter-base weight) with 3-way denom==0 partition.

    3-way denominator partition:
    1. denom == 0 & numer > 0: excluded anomaly (not in sums, not counted as covered).
    2. denom == 0 & (numer == 0 | numer.isna()): excluded from matched rate sums (no 0/0 rows);
       counted as covered in voter_base_coverage_share iff verified_zero_denom holds AND the
       missing numerator does NOT carry an explicit `-88`/`-99` sentinel (unless `exempt_rows`
       is explicitly True, e.g. Maine domestic municipalities for `UOCAVA-ME`).
    3. denom > 0 & numer.notna(): normal matched valid row (both_ok = True), except when
       `exclude_numer_gt_denom=True` excludes strict-binomial `numer > denom` anomalies.
    """
    gcols = list(group_cols)
    n = nonneg_float(numer).astype("float64")
    d = nonneg_float(denom).astype("float64")
    w = d if coverage_weight is None else nonneg_float(coverage_weight).astype("float64")

    numer_gt_denom_anomaly = (d.notna() & (d > 0) & n.notna() & (n > d)).astype("bool")
    both_ok = (d.notna() & (d > 0) & n.notna() & (n >= 0)).astype("bool")
    if exclude_numer_gt_denom:
        if numer_gt_denom_anomaly.any():
            logger.warning(
                "Excluded %d strict-binomial row(s) with Numerator > Denominator from matched "
                "sums and coverage.",
                int(numer_gt_denom_anomaly.sum()),
            )
        both_ok = (both_ok & ~numer_gt_denom_anomaly).astype("bool")
    zero_denom_anomaly = ((d == 0) & (n > 0)).astype("bool")
    sent_bad = _sentinel_bad_mask(ts.index, numer, n, numer_sentinel)
    exempt = (
        exempt_rows.reindex(ts.index).fillna(False).astype("bool")
        if exempt_rows is not None
        else pd.Series(False, index=ts.index, dtype="bool")
    )
    if verified_zero_denom is not None:
        vzd_raw = verified_zero_denom.reindex(ts.index).fillna(False).astype("bool")
    else:
        vzd_raw = verified_zero_denom_mask(ts, zero_denom_kind, d, numer, numer_sent=numer_sentinel)
    excl_anom = zero_denom_anomaly | (
        numer_gt_denom_anomaly
        if exclude_numer_gt_denom
        else pd.Series(False, index=ts.index, dtype="bool")
    )
    verified_zero = ((~both_ok) & (~excl_anom) & ((vzd_raw & ~sent_bad) | exempt)).astype("bool")
    vb_covered = both_ok | verified_zero

    w_ok = w.notna() & (w >= 0)
    rt = col_nonneg(ts, "regist_tot").astype("float64")
    tt = col_nonneg(ts, "turnout_tot").astype("float64")

    vb_agg = (
        ts[gcols]
        .assign(rt_tot=rt, tt_tot=tt)
        .groupby(gcols, as_index=False)[["rt_tot", "tt_tot"]]
        .sum(min_count=1)
    )
    vb_row = ts[gcols].reset_index(drop=True).merge(vb_agg, on=gcols, how="left")
    rt_tot_row = pd.Series(vb_row["rt_tot"].to_numpy(dtype="float64"), index=ts.index)
    tt_tot_row = pd.Series(vb_row["tt_tot"].to_numpy(dtype="float64"), index=ts.index)
    rt_share = safe_rate(rt, rt_tot_row).astype("float64")
    tt_share = safe_rate(tt, tt_tot_row).astype("float64")
    row_vb_share = rt_share.where(rt_share.notna(), tt_share).clip(lower=0.0, upper=1.0)
    miss_vb_share = row_vb_share.where(~vb_covered, np.nan)

    tmp = ts[gcols].assign(
        tot_w=w.where(w_ok),
        mat_w=w.where(both_ok & w_ok),
        mat_d=d.where(both_ok),
        mat_n=n.where(both_ok),
        n_ok=both_ok.astype(np.int64),
        rt_cov=rt.where(vb_covered),
        tt_cov=tt.where(vb_covered),
        miss_vb_share=miss_vb_share,
    )
    sum_cols = ["tot_w", "mat_w", "mat_d", "mat_n", "n_ok", "rt_cov", "tt_cov"]
    if numer_sentinel is not None:
        sent_num = pd.to_numeric(numer_sentinel, errors="coerce").astype("float64")
        missing_numer = w_ok & ~both_ok & ~verified_zero
        tmp = tmp.assign(
            w_99=w.where(missing_numer & (sent_num == -99)),
            w_88=w.where(missing_numer & (sent_num == -88)),
        )
        sum_cols.extend(["w_99", "w_88"])

    agg = tmp.groupby(gcols, as_index=False)[sum_cols].sum(min_count=1)
    agg = agg.merge(vb_agg, on=gcols, how="left")
    miss_max_agg = (
        tmp.groupby(gcols, as_index=False)["miss_vb_share"]
        .max()
        .rename(columns={"miss_vb_share": "_miss_max"})
    )
    agg = agg.merge(miss_max_agg, on=gcols, how="left")
    has_vb = (agg["rt_tot"].fillna(0.0) > 0.0) | (agg["tt_tot"].fillna(0.0) > 0.0)
    agg["max_missing_jurisdiction_voter_share"] = (
        agg.pop("_miss_max").fillna(0.0).where(has_vb, np.nan).astype("float64")
    )
    metric_cov = safe_rate(agg["mat_w"].fillna(0.0), agg["tot_w"]).astype("float64")
    vb_cov, eff_cov = combine_dual_voter_base_coverage(
        metric_cov, agg["rt_cov"], agg["rt_tot"], agg["tt_cov"], agg["tt_tot"]
    )
    meets = (eff_cov.notna() & (eff_cov >= min_coverage_share)).astype("bool")
    agg["metric_coverage_share"] = metric_cov
    agg["voter_base_coverage_share"] = vb_cov
    agg["coverage_share"] = eff_cov
    agg["meets_coverage_threshold"] = meets

    row_cov_df = (
        ts[gcols]
        .reset_index(drop=True)
        .merge(agg[[*gcols, "coverage_share", "meets_coverage_threshold"]], on=gcols, how="left")
    )
    return MatchedCoverage(
        group=agg,
        both_ok=both_ok,
        zero_denom_anomaly=zero_denom_anomaly,
        numer_gt_denom_anomaly=numer_gt_denom_anomaly,
        verified_zero=verified_zero,
        row_coverage_share=pd.Series(
            row_cov_df["coverage_share"].to_numpy(dtype="float64"), index=ts.index, dtype="float64"
        ),
        row_meets_coverage_threshold=pd.Series(
            row_cov_df["meets_coverage_threshold"]
            .astype("boolean")
            .fillna(False)
            .to_numpy(dtype="bool"),
            index=ts.index,
            dtype="bool",
        ),
    )


def build_matched_state_rate(
    ts: pd.DataFrame,
    group_cols: Sequence[str],
    name: str,
    numer: pd.Series,
    denom: pd.Series,
    *,
    coverage_weight: pd.Series | None = None,
    zero_denom_kind: str | None = "none",
    verified_zero_denom: pd.Series | None = None,
    exempt_rows: pd.Series | None = None,
    numer_sentinel: pd.Series | None = None,
    denom_sentinel: pd.Series | None = None,
    fallback_sentinel_weight: pd.Series | None = None,
    min_coverage_share: float = MIN_COVERAGE_SHARE,
    scale: float = 1.0,
    min_year: int | None = None,
    max_year: int | None = None,
    exclude_numer_gt_denom: bool = False,
    _include_missing_jur_share: bool = False,
) -> pd.DataFrame:
    """Compute a dual-coverage-gated matched state-year rate with sentinel fallback & -66 guard.

    - Combines numerator and denominator sentinels via `combine_rate_sentinels`.
    - Defaults `fallback_sentinel_weight` to voter-base `fallback_weight(ts, group_cols,
      ("regist_tot", "turnout_tot"))` when metric weight sums to 0/NA (all-`-88`/all-`-99` states).
    - Enforces `-66` active-cycle windows (`min_year`/`max_year`) cleanly before verified-zero
      accounting and after grouping so inactive cycles emit `NaN` for rate, coverage, and sentinel
      shares with `reporting_jurisdictions = 0`.
    """
    gcols = list(group_cols)
    has_cycle_guard = (min_year is not None or max_year is not None) and ("Year" in ts.columns)
    active_row = pd.Series(True, index=ts.index, dtype="bool")
    if has_cycle_guard:
        yr_row = pd.to_numeric(ts["Year"], errors="coerce")
        if min_year is not None:
            active_row &= (yr_row >= min_year).fillna(False).to_numpy(dtype=bool)
        if max_year is not None:
            active_row &= (yr_row <= max_year).fillna(False).to_numpy(dtype=bool)

    eff_numer = numer.where(active_row, np.nan) if has_cycle_guard else numer
    eff_denom = denom.where(active_row, np.nan) if has_cycle_guard else denom
    eff_cov_w = (
        None
        if coverage_weight is None
        else (coverage_weight.where(active_row, np.nan) if has_cycle_guard else coverage_weight)
    )
    eff_numer_sent = (
        numer_sentinel.where(active_row, np.nan)
        if numer_sentinel is not None and has_cycle_guard
        else numer_sentinel
    )
    zd_kind = None if zero_denom_kind in (None, "none") else zero_denom_kind
    if verified_zero_denom is not None:
        eff_vzd: pd.Series | None = (
            verified_zero_denom.reindex(ts.index).fillna(False).astype("bool") & active_row
            if has_cycle_guard
            else verified_zero_denom
        )
    elif zd_kind is not None:
        vzd_base = verified_zero_denom_mask(
            ts, zd_kind, eff_denom, eff_numer, numer_sent=eff_numer_sent
        )
        eff_vzd = (vzd_base & active_row).astype("bool") if has_cycle_guard else vzd_base
    else:
        eff_vzd = None

    eff_exempt = (
        exempt_rows.reindex(ts.index).fillna(False).astype("bool") & active_row
        if exempt_rows is not None and has_cycle_guard
        else exempt_rows
    )
    combined_sent = combine_rate_sentinels(numer_sentinel, denom_sentinel)
    if combined_sent is not None and has_cycle_guard:
        combined_sent = combined_sent.where(active_row, np.nan)

    mc = compute_matched_coverage(
        ts,
        eff_numer,
        eff_denom,
        group_cols=gcols,
        coverage_weight=eff_cov_w,
        zero_denom_kind=None if eff_vzd is not None else zd_kind,
        verified_zero_denom=eff_vzd,
        exempt_rows=eff_exempt,
        numer_sentinel=combined_sent,
        min_coverage_share=min_coverage_share,
        exclude_numer_gt_denom=exclude_numer_gt_denom,
    )
    agg = mc.group
    rate = safe_rate(agg["mat_n"], agg["mat_d"]).astype("float64") * scale
    suppressed = ~agg["meets_coverage_threshold"]

    inactive_grp = pd.Series(False, index=agg.index, dtype="bool")
    if has_cycle_guard and "Year" in agg.columns:
        yr_grp = pd.to_numeric(agg["Year"], errors="coerce")
        if min_year is not None:
            inactive_grp |= (yr_grp < min_year).fillna(False).to_numpy(dtype=bool)
        if max_year is not None:
            inactive_grp |= (yr_grp > max_year).fillna(False).to_numpy(dtype=bool)

    active_suppressed = rate.notna() & suppressed & (~inactive_grp)
    if active_suppressed.any():
        logger.warning(
            "Suppressed %d row(s) for '%s' (coverage < %.0f%%)",
            int(active_suppressed.sum()),
            name,
            min_coverage_share * 100.0,
        )

    out = agg[gcols].copy()
    out[name] = rate.where((~suppressed) & (~inactive_grp), np.nan)
    out[f"{name}_coverage_share"] = agg["coverage_share"].where(~inactive_grp, np.nan)
    out[f"{name}_metric_coverage_share"] = agg["metric_coverage_share"].where(~inactive_grp, np.nan)
    out[f"{name}_voter_base_coverage_share"] = agg["voter_base_coverage_share"].where(
        ~inactive_grp, np.nan
    )
    out[f"{name}_reporting_jurisdictions"] = agg["n_ok"].where(~inactive_grp, 0).astype(np.int64)
    if _include_missing_jur_share:
        out[f"__{name}_max_missing_jur_share"] = agg["max_missing_jurisdiction_voter_share"].where(
            (~suppressed) & (~inactive_grp), np.nan
        )
    if combined_sent is not None:
        s99 = safe_rate(agg["w_99"].fillna(0.0), agg["tot_w"]).astype("float64")
        s88 = safe_rate(agg["w_88"].fillna(0.0), agg["tot_w"]).astype("float64")
        eff_w = (
            nonneg_float(eff_denom).astype("float64")
            if eff_cov_w is None
            else nonneg_float(eff_cov_w).astype("float64")
        )
        sent_row = (
            (~mc.both_ok) & (~mc.verified_zero) & active_row & combined_sent.isin([-99.0, -88.0])
        )
        unw_df = (
            ts[gcols]
            .assign(_unweighted_sent=(sent_row & (eff_w.isna() | (eff_w <= 0))).astype("bool"))
            .groupby(gcols, as_index=False)["_unweighted_sent"]
            .any()
        )
        has_unweighted_sent = (
            out[gcols]
            .merge(unw_df, on=gcols, how="left")["_unweighted_sent"]
            .fillna(False)
            .to_numpy(dtype=bool)
        )
        fb_w = _resolve_sentinel_fallback_weight(ts, gcols, sent_row, fallback_sentinel_weight)
        fb = out[gcols].merge(
            weighted_sentinel_shares(
                ts, gcols, combined_sent.mask(mc.both_ok | mc.verified_zero, np.nan), fb_w
            ),
            on=gcols,
            how="left",
        )
        s99 = s99.where(
            ~(s99.isna() | has_unweighted_sent),
            fb["not_available_share"].to_numpy(dtype="float64"),
        )
        s88 = s88.where(
            ~(s88.isna() | has_unweighted_sent),
            fb["not_applicable_share"].to_numpy(dtype="float64"),
        )
        out[f"{name}_not_available_share"] = s99.where(~inactive_grp, np.nan)
        out[f"{name}_not_applicable_share"] = s88.where(~inactive_grp, np.nan)
    return out
