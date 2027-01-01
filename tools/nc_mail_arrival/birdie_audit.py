"""Schema, ODCS spec, and hardened k>=11 audit/validation for mail race disparities."""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

from birdie_cross_table import (
    _three_way_residual_leaks,
    county_metric_slack_violation,
    county_three_way_outside_totals,
    county_three_way_slack_violation,
    county_three_way_swe_violation,
    county_two_way_swe_violation,
    county_zero_vis_presence_violation,
    needs_margin_slack,
    sibling_bucket_leaks,
)
from helpers import (
    DatasetSpec,
    RelationshipSpec,
    apply_arrow_schema,
    assert_entity_grain_pii_clean,
    project_allowlist_columns,
)
from nc_mail_aggregates import MEREDITH_UNDERSTATEMENT_NOTE
from suppression import K_SUPPRESSION_THRESHOLD, validate_k_threshold

BIRDIE_DISPARITIES_PARQUET_NAME: str = "mail_lifecycle_birdie_disparities_k11.parquet"
BIRDIE_RACE_FREE_STATES_STATUS: str = "gated_on_tract_bg_priors"
RACE_TAXONOMY_VINTAGE_LEGACY: str = "state_voter_file_legacy"
ENTITY_GRAIN = "voter_aggregate"

_FIPS5_RE = re.compile(r"^\d{5}$")

SHARED_REJECTION_BREAKDOWN_METRICS: frozenset[str] = frozenset(
    {
        "rej_postal_late_rate",
        "rej_signature_mismatch_rate",
        "rej_objective_envelope_rate",
    }
)
RETURNED_DENOM_UNION_METRICS: frozenset[str] = SHARED_REJECTION_BREAKDOWN_METRICS | frozenset(
    {"late_arrival_t3_t0_share"}
)
VALID_OUTCOME_METRICS: frozenset[str] = frozenset(
    {
        "rej_postal_late_rate",
        "rej_signature_mismatch_rate",
        "rej_objective_envelope_rate",
        "cure_completion_rate",
        "late_arrival_t3_t0_share",
        "rej_total_mail_rate",
    }
)
VALID_RACE_GROUPS: frozenset[str] = frozenset(
    {"white_nh", "black_nh", "hispanic", "asian_nh", "aian_other_nh"}
)
VALID_ESTIMATOR_METHODS: frozenset[str] = frozenset(
    {"self_reported_exact", "birdie_mr_dual_bootstrap", "ebisg_birdie_dual_bootstrap"}
)
VALID_SUPPRESSION_REASONS: frozenset[str] = frozenset(
    {"none", "k11_suppressed", "birdie_kill_gate_tripped"}
)
VALID_DISPARITY_CHANNEL_SCOPES: frozenset[str] = frozenset(
    {"mail_only_excl_dropbox_uocava", "all_mail_absentee_county_agg"}
)
VALID_ELECTION_TYPES: frozenset[str] = frozenset({"general", "primary"})

PROTECTED_VALUE_COLS: tuple[str, ...] = (
    "denominator_n",
    "numerator_n",
    "rate_est",
    "rate_se_dual_bootstrap",
    "rate_ci95_lo",
    "rate_ci95_hi",
    "disparity_vs_white_pp",
    "disparity_ci95_lo_pp",
    "disparity_ci95_hi_pp",
)

MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA: pa.Schema = pa.schema(
    [
        ("Year", pa.int64()),
        ("election_type", pa.string()),
        ("State_Abbr", pa.string()),
        ("geo_level", pa.string()),
        ("geo_id", pa.string()),
        ("county_fips_2022", pa.string()),
        ("return_channel_scope", pa.string()),
        ("outcome_metric", pa.string()),
        ("race_group", pa.string()),
        ("race_taxonomy_vintage", pa.string()),
        ("estimator_method", pa.string()),
        ("control_for_first_time_vbm", pa.bool_()),
        ("denominator_n", pa.int64()),
        ("numerator_n", pa.float64()),
        ("rate_est", pa.float64()),
        ("rate_se_dual_bootstrap", pa.float64()),
        ("rate_ci95_lo", pa.float64()),
        ("rate_ci95_hi", pa.float64()),
        ("disparity_vs_white_pp", pa.float64()),
        ("disparity_ci95_lo_pp", pa.float64()),
        ("disparity_ci95_hi_pp", pa.float64()),
        ("is_k11_suppressed", pa.bool_()),
        ("suppression_reason", pa.string()),
        ("birdie_validation_mae_pp", pa.float64()),
        ("birdie_race_free_states_status", pa.string()),
        ("lost_votes_understatement_flag", pa.bool_()),
        ("source_dataset_id", pa.string()),
    ]
)

BIRDIE_DISPARITIES_ALLOWLIST: tuple[str, ...] = tuple(
    MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA.names
)

BIRDIE_DISPARITIES_SPEC = DatasetSpec(
    dataset_id="state_admin_mail_lifecycle_birdie_disparities_k11",
    table_name="mail_lifecycle_birdie_disparities_k11",
    tier="C",
    origin="rule",
    entity_grain="voter_aggregate",
    primary_key=(
        "Year",
        "election_type",
        "State_Abbr",
        "geo_level",
        "geo_id",
        "outcome_metric",
        "race_group",
        "estimator_method",
    ),
    relationships=(
        RelationshipSpec(
            from_columns=("county_fips_2022",),
            to_dataset="dim_county_2022",
            to_columns=("county_fips_2022",),
            relationship_type="foreignKey",
            cardinality="many_to_one",
            description=(
                "Nullable foreign key to dim_county_2022 for county-level rows "
                "(NULL for geo_level='state' rows)."
            ),
        ),
    ),
    concept_tags={
        "Year": "election-year",
        "State_Abbr": "state-abbr",
        "county_fips_2022": "county-fips-2022",
        "race_taxonomy_vintage": "race-taxonomy-vintage",
    },
    caveats=(
        "Computed strictly from self-reported race ground truth: NC 2024/2026 general "
        "domestic mail (return_channel_scope='mail_only_excl_dropbox_uocava'), FL 2016/2020 "
        "presidential primary mail ('all_mail_absentee_county_agg'), and SC 2026 general "
        "preliminary Nov 4 Election Day absentee counts ('all_mail_absentee_county_agg'). "
        "Race-free states remain excluded (birdie_race_free_states_status="
        "'gated_on_tract_bg_priors').",
        "In North Carolina, *_nh race groups (white_nh, black_nh, asian_nh, aian_other_nh) "
        "mean not recorded as Hispanic (includes records with UNDESIGNATED ethnicity in the "
        "state voter file).",
        "NC rejections follow Issue #224 final-decision classification (matching "
        "nc_mail_aggregates.classify_nc_ballot_outcome): PENDING / CURABLE / non-final ballots "
        "are excluded from rejections and from cure_completion_rate denominators.",
        "NC cure_completion_rate restricts its denominator strictly to statutorily curable "
        "final mail defects, excluding statutorily uncurable RETURNED AFTER DEADLINE ballots "
        "under N.C.G.S. 163-231 / SB 747.",
        "Enforces k >= 11 primary suppression (denominator, numerator, binary complement, and "
        "100% attribute disclosure), shared-denominator cross-outcome union suppression across "
        "the three rejection measures, cross-measure 1..10 difference protection (returned vs. "
        "dated-arrival bases and curable cases vs. visible outcomes), state-vs-county residual "
        "slack suppression, and opaque suppression_reason='k11_suppressed'.",
        MEREDITH_UNDERSTATEMENT_NOTE,
    ),
    description=(
        "k >= 11 primary, shared-denominator, cross-measure, and 3D complementary suppressed "
        "state and county mail-ballot rejection, late-arrival, and curable-defect cure "
        "disparities by self-reported race/ethnicity."
    ),
    physical_name=BIRDIE_DISPARITIES_PARQUET_NAME,
    tags=("mail_lifecycle", "race_disparity", "k11_suppressed", "dream4"),
)


def audit_k11_disparities_frame(
    df: pd.DataFrame,
    *,
    k_min: int = K_SUPPRESSION_THRESHOLD,
    county_totals: dict[tuple[int, str], dict[str, int]] | None = None,
    sibling_nc_race: dict[tuple[int, str, str], dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Audit direct, B1 union, B2a cross-measure, county-total, sibling, and 3D+slack rules."""
    k_min = validate_k_threshold(k_min)
    zero_report: dict[str, int] = {
        "total_rows": 0,
        "suppressed_rows": 0,
        "published_rows": 0,
        "unsuppressed_small_denom_cells": 0,
        "unsuppressed_small_num_cells": 0,
        "unsuppressed_small_complement_cells": 0,
        "unsuppressed_100pct_attribute_cells": 0,
        "suppressed_non_null_value_leaks": 0,
        "single_cell_within_stratum_leaks": 0,
        "single_cell_cross_county_leaks": 0,
        "single_cell_cross_metric_leaks": 0,
        "shared_denom_within_geo_leaks": 0,
        "shared_denom_state_county_leaks": 0,
        "state_county_residual_slack_leaks": 0,
        "county_total_residual_slack_leaks": 0,
        "sibling_nc_race_cross_table_leaks": 0,
        "cross_measure_ret_arr_leaks": 0,
        "cross_measure_cure_outcome_leaks": 0,
        "suppressed_white_disparity_leaks": 0,
        "non_opaque_suppression_reason_leaks": 0,
        "unvalidated_birdie_race_free_rows": 0,
    }
    if df.empty:
        return zero_report

    sup = df["is_k11_suppressed"].astype("boolean").fillna(False).to_numpy(dtype=bool)
    denom = pd.to_numeric(df["denominator_n"], errors="coerce").to_numpy(
        dtype=float, na_value=np.nan
    )
    num = pd.to_numeric(df["numerator_n"], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    comp = denom - num

    small_denom = int(np.sum((~sup) & np.isfinite(denom) & (denom > 0.0) & (denom < k_min)))
    small_num = int(np.sum((~sup) & np.isfinite(num) & (num > 0.0) & (num < k_min)))
    small_comp = int(np.sum((~sup) & np.isfinite(comp) & (comp > 0.0) & (comp < k_min)))
    attr_100 = int(
        np.sum((~sup) & np.isfinite(denom) & np.isfinite(num) & (denom > 0.0) & (num >= denom))
    )

    sup_non_null = 0
    if sup.any():
        for col in PROTECTED_VALUE_COLS:
            if col in df.columns:
                sup_non_null += int(df.loc[sup, col].notna().sum())

    rsn = df["suppression_reason"].fillna("").astype(str).to_numpy()
    non_opaque = int(
        np.sum((~sup) & (rsn != "none"))
        + np.sum(sup & (~np.isin(rsn, ["k11_suppressed", "birdie_kill_gate_tripped"])))
    )

    est = df["estimator_method"].fillna("").astype(str)
    unval_birdie = int((est != "self_reported_exact").sum())

    within_cols = [
        "Year",
        "election_type",
        "State_Abbr",
        "geo_level",
        "geo_id",
        "return_channel_scope",
        "outcome_metric",
        "estimator_method",
    ]
    single_within = 0
    sup_white_leaks = 0
    for _, grp in df.groupby(within_cols, sort=False, dropna=False):
        g_sup = grp["is_k11_suppressed"].astype("boolean").fillna(False)
        if int(g_sup.sum()) == 1:
            single_within += 1
        white_rows = grp[grp["race_group"].astype(str) == "white_nh"]
        white_hidden = white_rows.empty or bool(
            white_rows["is_k11_suppressed"].astype("boolean").fillna(False).any()
        )
        if white_hidden:
            for dcol in ("disparity_vs_white_pp", "disparity_ci95_lo_pp", "disparity_ci95_hi_pp"):
                sup_white_leaks += int(grp[dcol].notna().sum())

    smr_cols = [
        "Year",
        "election_type",
        "State_Abbr",
        "return_channel_scope",
        "outcome_metric",
        "race_group",
        "estimator_method",
    ]
    single_county = 0
    margin_slack = 0
    for _, grp in df.groupby(smr_cols, sort=False, dropna=False):
        c_grp = grp[grp["geo_level"].astype(str) == "county"]
        s_grp = grp[grp["geo_level"].astype(str) == "state"]
        c_sup = c_grp["is_k11_suppressed"].astype("boolean").fillna(False)
        n_hid = int(c_sup.sum())
        state_vis = not s_grp.empty and not bool(s_grp.iloc[0]["is_k11_suppressed"])
        if n_hid == 1 and (len(c_grp) >= 2 or state_vis):
            single_county += 1
        if state_vis and pd.notna(s_grp.iloc[0]["denominator_n"]):
            s_row = s_grp.iloc[0]
            st_d = float(s_row["denominator_n"])
            st_n = float(s_row["numerator_n"]) if pd.notna(s_row["numerator_n"]) else 0.0
            c_pub = c_grp[~c_sup]
            pub_d = float(pd.to_numeric(c_pub["denominator_n"], errors="coerce").sum())
            pub_n = float(pd.to_numeric(c_pub["numerator_n"], errors="coerce").sum())
            rem_d = st_d - pub_d
            rem_n = st_n - pub_n
            rem_c = (st_d - st_n) - (pub_d - pub_n)
            if (
                needs_margin_slack(rem_d, n_hid, k_min)
                or needs_margin_slack(rem_n, n_hid, k_min)
                or needs_margin_slack(rem_c, n_hid, k_min)
            ):
                margin_slack += 1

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
    single_metric = 0
    ret_arr_leaks = 0
    cure_out_leaks = 0
    for _, grp in df.groupby(geo_race_cols, sort=False, dropna=False):
        rej_g = grp[grp["outcome_metric"].astype(str).isin(SHARED_REJECTION_BREAKDOWN_METRICS)]
        if len(rej_g) >= 2 and int(rej_g["is_k11_suppressed"].astype("boolean").sum()) == 1:
            single_metric += 1
        pub_g = grp[~grp["is_k11_suppressed"].astype("boolean").fillna(False)]
        by_m = {str(r["outcome_metric"]): r for _, r in pub_g.iterrows()}
        present_m = set(grp["outcome_metric"].astype(str))
        pub_rej_rows = [by_m[m] for m in SHARED_REJECTION_BREAKDOWN_METRICS if m in by_m]
        ret_d = float(pub_rej_rows[0]["denominator_n"]) if pub_rej_rows else None
        arr_d = (
            float(by_m["late_arrival_t3_t0_share"]["denominator_n"])
            if "late_arrival_t3_t0_share" in by_m
            else None
        )
        # HIGH-1: if all present rej_* metrics are suppressed, late_arrival and cure cannot leak.
        if (present_m & SHARED_REJECTION_BREAKDOWN_METRICS) and not pub_rej_rows:
            if "late_arrival_t3_t0_share" in by_m:
                ret_arr_leaks += 1
            if "cure_completion_rate" in by_m:
                cure_out_leaks += 1
        if ret_d is not None and arr_d is not None and 0.0 < abs(ret_d - arr_d) < float(k_min):
            ret_arr_leaks += 1
        if "cure_completion_rate" in by_m:
            cd = float(by_m["cure_completion_rate"]["denominator_n"])
            cn = float(by_m["cure_completion_rate"]["numerator_n"])
            sn = (
                float(by_m["rej_signature_mismatch_rate"]["numerator_n"])
                if "rej_signature_mismatch_rate" in by_m
                else None
            )
            en = (
                float(by_m["rej_objective_envelope_rate"]["numerator_n"])
                if "rej_objective_envelope_rate" in by_m
                else None
            )
            bad = False
            if en is not None and (
                0.0 < (cd - cn - en) < float(k_min)
                or 0.0 < (cd - en) < float(k_min)
                or (
                    "rej_signature_mismatch_rate" in present_m
                    and sn is None
                    and (cd - cn - en) >= -1e-9
                )
            ):
                bad = True
            if sn is not None and (
                0.0 < (cd - cn - sn) < float(k_min)
                or 0.0 < (cd - sn) < float(k_min)
                or (
                    "rej_objective_envelope_rate" in present_m
                    and en is None
                    and (cd - cn - sn) >= -1e-9
                )
            ):
                bad = True
            if (
                sn is not None
                and en is not None
                and (
                    0.0 < (cd - cn - sn - en) < float(k_min) or 0.0 < (cd - sn - en) < float(k_min)
                )
            ):
                bad = True
            if ret_d is not None and 0.0 < abs(ret_d - cd) < float(k_min):
                bad = True
            if arr_d is not None and 0.0 < abs(arr_d - cd) < float(k_min):
                bad = True
            if bad:
                cure_out_leaks += 1

    shared_geo_leaks = 0
    shared_sc_leaks = 0
    county_total_leaks = 0
    union_all = df[df["outcome_metric"].astype(str).isin(RETURNED_DENOM_UNION_METRICS)]
    if not union_all.empty:
        collapsed_rows: list[dict[str, Any]] = []
        for key, grp in union_all.groupby(geo_race_cols, sort=False, dropna=False):
            g_pub = grp[~grp["is_k11_suppressed"].astype("boolean").fillna(False)]
            vis = not g_pub.empty
            v_den = float(g_pub["denominator_n"].max()) if vis else np.nan
            collapsed_rows.append(
                {
                    "Year": key[0],
                    "election_type": key[1],
                    "State_Abbr": key[2],
                    "geo_level": key[3],
                    "geo_id": key[4],
                    "return_channel_scope": key[5],
                    "race_group": key[6],
                    "estimator_method": key[7],
                    "denom_visible": vis,
                    "vis_denom": v_den,
                }
            )
        col_df = pd.DataFrame(collapsed_rows)
        geo_cols = [
            "Year",
            "election_type",
            "State_Abbr",
            "geo_level",
            "geo_id",
            "return_channel_scope",
            "estimator_method",
        ]
        for _, grp in col_df.groupby(geo_cols, sort=False, dropna=False):
            if int((~grp["denom_visible"]).sum()) == 1:
                shared_geo_leaks += 1
            if county_totals is not None and str(grp.iloc[0]["geo_level"]) == "county":
                yr_i, cf_s = int(grp.iloc[0]["Year"]), str(grp.iloc[0]["geo_id"])
                ct = county_totals.get((yr_i, cf_s))
                if ct is not None:
                    n_vis = int(grp["denom_visible"].sum())
                    n_hid = int((~grp["denom_visible"]).sum())
                    if n_vis > 0:
                        vis_sum = float(grp.loc[grp["denom_visible"], "vis_denom"].sum())
                        if any(
                            float(ct.get(tk, 0)) > 0
                            and needs_margin_slack(float(ct[tk]) - vis_sum, n_hid, k_min)
                            for tk in ("returned", "dated_rtn", "dated_valid")
                        ):
                            county_total_leaks += 1
                        elif sibling_nc_race is not None:
                            vis_rgs = set(grp.loc[grp["denom_visible"], "race_group"].astype(str))
                            out_sib = county_three_way_outside_totals(
                                year=yr_i,
                                county_fips=cf_s,
                                visible_birdie_rgs=vis_rgs,
                                sibling_nc_race=sibling_nc_race,
                            )
                            if any(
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
                            ):
                                county_total_leaks += 1
        sr_cols = [
            "Year",
            "election_type",
            "State_Abbr",
            "return_channel_scope",
            "race_group",
            "estimator_method",
        ]
        for _, grp in col_df.groupby(sr_cols, sort=False, dropna=False):
            c_grp = grp[grp["geo_level"] == "county"]
            s_grp = grp[grp["geo_level"] == "state"]
            n_hid = int((~c_grp["denom_visible"]).sum())
            state_vis = not s_grp.empty and bool(s_grp.iloc[0]["denom_visible"])
            if n_hid == 1 and (len(c_grp) >= 2 or state_vis):
                shared_sc_leaks += 1
                continue
            if state_vis:
                st_d = float(s_grp.iloc[0]["vis_denom"])
                c_sum = float(c_grp.loc[c_grp["denom_visible"], "vis_denom"].sum())
                if needs_margin_slack(st_d - c_sum, n_hid, k_min):
                    shared_sc_leaks += 1

    # R5-HIGH-1: State-vs-county effective SWE (sig+env or cure_d-cure_n) slack audit.
    swe_all = df[
        df["outcome_metric"]
        .astype(str)
        .isin(
            {
                "rej_signature_mismatch_rate",
                "rej_objective_envelope_rate",
                "cure_completion_rate",
            }
        )
    ]
    if not swe_all.empty:
        swe_sr_cols = [
            "Year",
            "election_type",
            "State_Abbr",
            "return_channel_scope",
            "race_group",
            "estimator_method",
        ]
        for _, grp in swe_all.groupby(swe_sr_cols, sort=False, dropna=False):
            st_swe_val: float | None = None
            c_vals: list[float | None] = []
            for (gl_k, _), ggrp in grp.groupby(["geo_level", "geo_id"], sort=False, dropna=False):
                gpub = ggrp[~ggrp["is_k11_suppressed"].astype("boolean").fillna(False)]
                by_m = {
                    str(r["outcome_metric"]): (float(r["denominator_n"]), float(r["numerator_n"]))
                    for _, r in gpub.iterrows()
                }
                eff: float | None = None
                if "rej_signature_mismatch_rate" in by_m and "rej_objective_envelope_rate" in by_m:
                    eff = (
                        by_m["rej_signature_mismatch_rate"][1]
                        + by_m["rej_objective_envelope_rate"][1]
                    )
                elif "cure_completion_rate" in by_m:
                    eff = by_m["cure_completion_rate"][0] - by_m["cure_completion_rate"][1]
                if str(gl_k) == "state":
                    st_swe_val = eff
                elif str(gl_k) == "county":
                    c_vals.append(eff)
            if st_swe_val is not None and c_vals:
                n_hid_c = sum(1 for v in c_vals if v is None)
                rem_swe = st_swe_val - sum(v for v in c_vals if v is not None)
                if n_hid_c > 0 and (n_hid_c == 1 or needs_margin_slack(rem_swe, n_hid_c, k_min)):
                    margin_slack += 1

    # HIGH-2 + R2-HIGH-1 + R3-HIGH-1: Per-metric & 3-way county denom/num/comp/swe slack checks.
    if county_totals is not None:
        c_only = df[df["geo_level"].astype(str) == "county"]
        for _, grp in c_only.groupby(within_cols, sort=False, dropna=False):
            metric = str(grp.iloc[0]["outcome_metric"])
            yr_i, cf_s = int(grp.iloc[0]["Year"]), str(grp.iloc[0]["geo_id"])
            ct = county_totals.get((yr_i, cf_s))
            if ct is None:
                continue
            g_sup = grp["is_k11_suppressed"].astype("boolean").fillna(False)
            n_vis = int((~g_sup).sum())
            n_hid = int(g_sup.sum())
            if n_vis == 0:
                unk_sib = (
                    sibling_nc_race.get((yr_i, cf_s, "unknown"))
                    if sibling_nc_race is not None
                    else None
                )
                if county_zero_vis_presence_violation(
                    metric=metric, ct=ct, n_hid=n_hid, k_min=k_min, unknown_sib=unk_sib
                ):
                    county_total_leaks += 1
                continue
            vis_den = float(pd.to_numeric(grp.loc[~g_sup, "denominator_n"], errors="coerce").sum())
            vis_num = float(pd.to_numeric(grp.loc[~g_sup, "numerator_n"], errors="coerce").sum())
            if (
                county_metric_slack_violation(
                    metric=metric,
                    ct=ct,
                    vis_den=vis_den,
                    vis_num=vis_num,
                    n_hid=n_hid,
                    k_min=k_min,
                )
                is not None
            ):
                county_total_leaks += 1
            elif sibling_nc_race is not None:
                vis_rgs = set(grp.loc[~g_sup, "race_group"].astype(str))
                if (
                    county_three_way_slack_violation(
                        metric=metric,
                        year=yr_i,
                        county_fips=cf_s,
                        ct=ct,
                        visible_birdie_rgs=vis_rgs,
                        vis_den=vis_den,
                        vis_num=vis_num,
                        n_hid_birdie=n_hid,
                        sibling_nc_race=sibling_nc_race,
                        k_min=k_min,
                    )
                    is not None
                ):
                    county_total_leaks += 1

        nc_swe = c_only[
            c_only["outcome_metric"]
            .astype(str)
            .isin(
                {
                    "rej_signature_mismatch_rate",
                    "rej_objective_envelope_rate",
                    "cure_completion_rate",
                }
            )
        ]
        for (yr_k, cf_k), grp in nc_swe.groupby(["Year", "geo_id"], sort=False, dropna=False):
            yr_i, cf_s = int(yr_k), str(cf_k)
            ct = county_totals.get((yr_i, cf_s))
            if ct is None:
                continue
            vis_rgs: set[str] = set()
            vis_swe_sum = 0.0
            all_rgs = set(grp["race_group"].astype(str))
            for rg_s, rgrp in grp.groupby("race_group", sort=False, dropna=False):
                rpub = rgrp[~rgrp["is_k11_suppressed"].astype("boolean").fillna(False)]
                by_m = {
                    str(r["outcome_metric"]): (float(r["denominator_n"]), float(r["numerator_n"]))
                    for _, r in rpub.iterrows()
                }
                if "rej_signature_mismatch_rate" in by_m and "rej_objective_envelope_rate" in by_m:
                    vis_rgs.add(str(rg_s))
                    vis_swe_sum += (
                        by_m["rej_signature_mismatch_rate"][1]
                        + by_m["rej_objective_envelope_rate"][1]
                    )
                elif "cure_completion_rate" in by_m:
                    vis_rgs.add(str(rg_s))
                    vis_swe_sum += by_m["cure_completion_rate"][0] - by_m["cure_completion_rate"][1]
            if vis_rgs:
                n_hid_swe = len(all_rgs) - len(vis_rgs)
                if county_two_way_swe_violation(
                    ct=ct,
                    vis_swe=vis_swe_sum,
                    n_hid_birdie=n_hid_swe,
                    k_min=k_min,
                ):
                    county_total_leaks += 1
                elif sibling_nc_race is not None and county_three_way_swe_violation(
                    year=yr_i,
                    county_fips=cf_s,
                    ct=ct,
                    visible_swe_rgs=vis_rgs,
                    vis_swe=vis_swe_sum,
                    n_hid_birdie=n_hid_swe,
                    sibling_nc_race=sibling_nc_race,
                    k_min=k_min,
                ):
                    county_total_leaks += 1

    # R2-HIGH-2 + R3-HIGH-2/3 + R4-HIGH-1 + R4-MED-1: Cross-table check vs nc_race.
    sibling_leaks = 0
    if sibling_nc_race is not None:
        nc_c = df[
            (df["State_Abbr"].astype(str) == "NC") & (df["geo_level"].astype(str) == "county")
        ]
        for _, grp in nc_c.groupby(geo_race_cols, sort=False, dropna=False):
            yr = int(grp.iloc[0]["Year"])
            cfips = str(grp.iloc[0]["geo_id"])
            rg = str(grp.iloc[0]["race_group"])
            sib = sibling_nc_race.get((yr, cfips, rg)) or sibling_nc_race.get(
                (yr, cfips, "ALL_SUPPRESSED")
            )
            if sib is None:
                continue
            pub_g = grp[~grp["is_k11_suppressed"].astype("boolean").fillna(False)]
            by_m = {str(r["outcome_metric"]): r for _, r in pub_g.iterrows()}
            present_m = set(grp["outcome_metric"].astype(str))
            pub_rej = [by_m[m] for m in SHARED_REJECTION_BREAKDOWN_METRICS if m in by_m]
            ret_d = float(pub_rej[0]["denominator_n"]) if pub_rej else None
            arr_d = (
                float(by_m["late_arrival_t3_t0_share"]["denominator_n"])
                if "late_arrival_t3_t0_share" in by_m
                else None
            )
            arr_n = (
                float(by_m["late_arrival_t3_t0_share"]["numerator_n"])
                if "late_arrival_t3_t0_share" in by_m
                else None
            )
            late_n = (
                float(by_m["rej_postal_late_rate"]["numerator_n"])
                if "rej_postal_late_rate" in by_m
                else None
            )
            cured_n = (
                float(by_m["cure_completion_rate"]["numerator_n"])
                if "cure_completion_rate" in by_m
                else None
            )
            cure_d = (
                float(by_m["cure_completion_rate"]["denominator_n"])
                if "cure_completion_rate" in by_m
                else None
            )
            sig_n = (
                float(by_m["rej_signature_mismatch_rate"]["numerator_n"])
                if "rej_signature_mismatch_rate" in by_m
                else None
            )
            env_n = (
                float(by_m["rej_objective_envelope_rate"]["numerator_n"])
                if "rej_objective_envelope_rate" in by_m
                else None
            )
            leaks = sibling_bucket_leaks(
                sib=sib,
                ret_d=ret_d,
                arr_d=arr_d,
                arr_n=arr_n,
                late_n=late_n,
                cured_n=cured_n,
                cure_d=cure_d,
                sig_n=sig_n,
                env_n=env_n,
                late_suppressed="rej_postal_late_rate" in present_m and late_n is None,
                sig_suppressed="rej_signature_mismatch_rate" in present_m and sig_n is None,
                env_suppressed="rej_objective_envelope_rate" in present_m and env_n is None,
                k_min=k_min,
            )
            if leaks:
                sibling_leaks += len(leaks)

    return {
        "total_rows": int(len(df)),
        "suppressed_rows": int(sup.sum()),
        "published_rows": int((~sup).sum()),
        "unsuppressed_small_denom_cells": small_denom,
        "unsuppressed_small_num_cells": small_num,
        "unsuppressed_small_complement_cells": small_comp,
        "unsuppressed_100pct_attribute_cells": attr_100,
        "suppressed_non_null_value_leaks": sup_non_null,
        "single_cell_within_stratum_leaks": single_within,
        "single_cell_cross_county_leaks": single_county,
        "single_cell_cross_metric_leaks": single_metric,
        "shared_denom_within_geo_leaks": shared_geo_leaks,
        "shared_denom_state_county_leaks": shared_sc_leaks,
        "state_county_residual_slack_leaks": margin_slack,
        "county_total_residual_slack_leaks": county_total_leaks,
        "sibling_nc_race_cross_table_leaks": sibling_leaks,
        "cross_measure_ret_arr_leaks": ret_arr_leaks,
        "cross_measure_cure_outcome_leaks": cure_out_leaks,
        "suppressed_white_disparity_leaks": sup_white_leaks,
        "non_opaque_suppression_reason_leaks": non_opaque,
        "unvalidated_birdie_race_free_rows": unval_birdie,
    }


def validate_birdie_disparities_frame(
    df: pd.DataFrame,
    *,
    k_min: int = K_SUPPRESSION_THRESHOLD,
    county_totals: dict[tuple[int, str], dict[str, int]] | None = None,
    sibling_nc_race: dict[tuple[int, str, str], dict[str, Any]] | None = None,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Validate Arrow schema, PII, domain values, geo keys, and all k>=11 privacy invariants."""
    projected = project_allowlist_columns(df, BIRDIE_DISPARITIES_ALLOWLIST, strict=True)
    typed = apply_arrow_schema(projected, MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA)
    assert_entity_grain_pii_clean(typed, entity_grain=ENTITY_GRAIN)

    if typed.empty:
        return typed, audit_k11_disparities_frame(
            typed,
            k_min=k_min,
            county_totals=county_totals,
            sibling_nc_race=sibling_nc_race,
        )

    pk_cols = list(BIRDIE_DISPARITIES_SPEC.primary_key)
    for col in pk_cols:
        if typed[col].isna().any():
            raise ValueError(f"Primary key column {col!r} contains nulls.")
    dups = typed.duplicated(subset=pk_cols, keep=False)
    if dups.any():
        raise ValueError(f"Duplicate primary keys detected: {int(dups.sum())}")

    for col, allowed in (
        ("election_type", VALID_ELECTION_TYPES),
        ("return_channel_scope", VALID_DISPARITY_CHANNEL_SCOPES),
        ("geo_level", frozenset({"state", "county"})),
        ("outcome_metric", VALID_OUTCOME_METRICS),
        ("race_group", VALID_RACE_GROUPS),
        ("estimator_method", VALID_ESTIMATOR_METHODS),
        ("suppression_reason", VALID_SUPPRESSION_REASONS),
    ):
        bad = set(typed[col].dropna().astype(str)) - allowed
        if bad:
            raise ValueError(f"Invalid {col} values: {sorted(bad)}")

    is_state = typed["geo_level"].astype(str) == "state"
    if is_state.any():
        if typed.loc[is_state, "county_fips_2022"].notna().any():
            raise ValueError("State-level rows must have NULL county_fips_2022.")
        if (
            typed.loc[is_state, "geo_id"].astype(str)
            != typed.loc[is_state, "State_Abbr"].astype(str)
        ).any():
            raise ValueError("State-level rows must have geo_id == State_Abbr.")
    is_county = typed["geo_level"].astype(str) == "county"
    if is_county.any():
        cfips = typed.loc[is_county, "county_fips_2022"]
        if cfips.isna().any():
            raise ValueError("County-level rows must have non-null county_fips_2022.")
        cfips_s = cfips.astype(str)
        if (~cfips_s.str.match(_FIPS5_RE)).any() or cfips_s.str.startswith("00").any():
            raise ValueError("Invalid county_fips_2022 in county-level disparity rows.")
        if (cfips_s != typed.loc[is_county, "geo_id"].astype(str)).any():
            raise ValueError("County-level rows must have geo_id == county_fips_2022.")

    if typed["race_taxonomy_vintage"].isna().any():
        raise ValueError("race_taxonomy_vintage must be populated on all rows.")
    if not typed["lost_votes_understatement_flag"].astype("boolean").fillna(False).all():
        raise ValueError("lost_votes_understatement_flag must be True on all rows.")
    if typed["birdie_race_free_states_status"].isna().any():
        raise ValueError("birdie_race_free_states_status must be populated on all rows.")

    audit = audit_k11_disparities_frame(
        typed,
        k_min=k_min,
        county_totals=county_totals,
        sibling_nc_race=sibling_nc_race,
    )
    violation_keys = (
        "unsuppressed_small_denom_cells",
        "unsuppressed_small_num_cells",
        "unsuppressed_small_complement_cells",
        "unsuppressed_100pct_attribute_cells",
        "suppressed_non_null_value_leaks",
        "single_cell_within_stratum_leaks",
        "single_cell_cross_county_leaks",
        "single_cell_cross_metric_leaks",
        "shared_denom_within_geo_leaks",
        "shared_denom_state_county_leaks",
        "state_county_residual_slack_leaks",
        "county_total_residual_slack_leaks",
        "sibling_nc_race_cross_table_leaks",
        "cross_measure_ret_arr_leaks",
        "cross_measure_cure_outcome_leaks",
        "suppressed_white_disparity_leaks",
        "non_opaque_suppression_reason_leaks",
        "unvalidated_birdie_race_free_rows",
    )
    violations = {k: audit[k] for k in violation_keys if audit[k] > 0}
    if violations:
        raise ValueError(f"k>={k_min} suppression audit failed: {violations}")
    return typed, audit
