"""Check grouped voter counts against totals available elsewhere. PyArrow only, no I/O."""

from __future__ import annotations

from collections import defaultdict
import math
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from .k11_birdie_gate import (
    DEFAULT_K11_THRESHOLD,
    RETURNED_DENOM_UNION_METRICS,
    SHARED_REJECTION_BREAKDOWN_METRICS,
    check_birdie_sibling_nc_race,
)

MAX_RELATIONAL_AUDIT_ROWS = 200_000
_GROUPS = (
    "race_group",
    "race",
    "ethnicity",
    "ethnicity_group",
    "demographic_group",
    "group",
    "stratum_value",
)
_FLAGS = ("is_k11_suppressed", "k_suppressed", "is_suppressed")
# Suppression reasons, rates, provenance and group-specific fields cannot separate strata.
_KEYS = (
    "state_abbr",
    "state",
    "geo_level",
    "geo_id",
    "geoid",
    "geo",
    "county",
    "county_fips_2022",
    "county_fips_2020",
    "county_fips",
    "fips",
    "year",
    "election_year",
    "election_id",
    "election_type",
    "election_date",
    "snapshot_t0_date",
    "snapshot_t1_date",
    "eric_status",
    "cohort_group",
    "status_transition",
    "mail_channel",
    "return_channel_scope",
    "outcome_metric",
    "estimator_method",
    "metric",
    "stratification_dim",
    "stratum",
    "stratum_id",
)
_BASES = (
    "denominator_n",
    "denominator",
    "ballots_sent",
    "ballots_returned",
    "voter_count",
    "voters",
    "n",
)
_NUMERATORS = ("numerator_n", "numerator")
_PROTECTED_DISPARITY_COLS = (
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
_WHITE_DISPARITY_COLS = (
    "disparity_vs_white_pp",
    "disparity_ci95_lo_pp",
    "disparity_ci95_hi_pp",
)
_OPAQUE_SUPPRESSION_REASONS: frozenset[str] = frozenset(
    {"k11_suppressed", "birdie_kill_gate_tripped"}
)
__all__ = [
    "DEFAULT_K11_THRESHOLD",
    "MAX_RELATIONAL_AUDIT_ROWS",
    "RETURNED_DENOM_UNION_METRICS",
    "SHARED_REJECTION_BREAKDOWN_METRICS",
    "check_birdie_sibling_nc_race",
    "check_grouped_disclosure",
]


def _columns(names: list[str]) -> tuple[list[str], list[str], list[str], list[str]]:
    by_name = {name.casefold(): name for name in names}

    def present(options: tuple[str, ...]) -> list[str]:
        return [by_name[key] for key in options if key in by_name]

    return present(_GROUPS), present(_FLAGS), present(_KEYS), present(_BASES)


def _finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _is_present_value(val: Any) -> bool:
    if val is None:
        return False
    if isinstance(val, float) and math.isnan(val):
        return False
    return True


def _needs_margin_slack(residual: float, n_hidden: int, k_min: int) -> bool:
    if residual <= 1e-9:
        return False
    if residual < float(k_min) - 1e-9:
        return True
    if n_hidden >= 2 and (residual - float(n_hidden - 1)) <= float(k_min) + 1e-9:
        return True
    return False


_TOTAL_LABELS = frozenset({"all", "total", "overall"})


def _has_unrecognized_numeric_col(schema: pa.Schema, known: set[str]) -> bool:
    for field in schema:
        if field.name.casefold() in known:
            continue
        t = field.type
        if pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_decimal(t):
            return True
    return False


def _row_labels(data: dict[str, list[Any]], labels: list[str], i: int) -> tuple[str, ...]:
    return tuple(str(data[name][i] or "").strip().casefold() for name in labels)


def _is_rollover(lbls: tuple[str, ...]) -> bool:
    return bool(lbls) and all(lbl == "all_suppressed" for lbl in lbls)


def _margin_violation(rem: float, n_sup: int, pub_sum: float, k_min: int) -> bool:
    return (
        rem < -1e-9
        or (n_sup == 1 and rem >= -1e-9)
        or (n_sup == 0 and rem > 1e-9)
        or (abs(rem) <= 1e-9 and n_sup >= 1 and pub_sum > 0.0)
        or (n_sup >= 2 and _needs_margin_slack(rem, n_sup, k_min))
    )


def _check_grouped_base_counts(
    table: pa.Table,
    *,
    labels: list[str],
    flags: list[str],
    keys: list[str],
    bases: list[str],
    k_min: int,
) -> tuple[bool, str, dict[str, int]]:
    """Enforce direct k>=k_min, suppressed-null, and non-null total checks on grouped bases."""
    if not bases or not flags or table.num_rows == 0:
        return True, "", {}
    dim_col = next((k for k in keys if k.casefold() == "stratification_dim"), None)
    needed = list(dict.fromkeys([*flags, *bases, *labels, *([dim_col] if dim_col else [])]))
    data = table.select(needed).to_pydict()
    sup_non_null = small_cnt = null_overall = neg_cnt = 0
    for i in range(table.num_rows):
        sup = any(bool(data[fc][i]) for fc in flags)
        is_total_row = (
            dim_col is not None and str(data[dim_col][i] or "").strip().casefold() == "overall"
        ) or any(lbl in _TOTAL_LABELS for lbl in _row_labels(data, labels, i))
        for bcol in bases:
            raw_val = data[bcol][i]
            if sup:
                if _is_present_value(raw_val):
                    sup_non_null += 1
                continue
            val = _finite_float(raw_val)
            if raw_val is None or val is None:
                if is_total_row:
                    null_overall += 1
            elif val < -1e-9:
                neg_cnt += 1
            elif 0.0 < val < float(k_min) - 1e-9:
                small_cnt += 1
    if sup_non_null:
        return False, "suppressed_non_null_base_count", {"suppressed_non_null_cells": sup_non_null}
    if null_overall:
        return False, "k11_unverifiable_strata", {"null_overall_base_rows": null_overall}
    if neg_cnt:
        return False, "k11_unverifiable_strata", {"negative_base_rows": neg_cnt}
    if small_cnt:
        return False, "grouped_small_count_below_k11", {"small_count_rows": small_cnt}
    return True, "", {}


def _check_overall_dim_margin_slack(
    table: pa.Table,
    *,
    keys: list[str],
    flags: list[str],
    bases: list[str],
    k_min: int,
    labels: list[str] | None = None,
) -> tuple[bool, str, dict[str, int]]:
    """Block exact-pin / small-residual subtraction against ``overall`` or ``ALL``/``total``."""
    if not bases or not flags or table.num_rows == 0:
        return True, "", {}
    base_col = bases[0]
    eff_labels = list(labels) if labels is not None else _columns(table.column_names)[0]
    dim_col = next((k for k in keys if k.casefold() == "stratification_dim"), None)
    if dim_col is not None:
        margin_keys = [k for k in keys if k != dim_col]
        cols = list(dict.fromkeys([*margin_keys, dim_col, base_col, *flags, *eff_labels]))
        data = table.select(cols).to_pydict()
        overall_vals: dict[tuple[Any, ...], float] = {}
        dim_slices: dict[tuple[tuple[Any, ...], str], list[tuple[bool, float | None, bool]]] = (
            defaultdict(list)
        )
        for i in range(table.num_rows):
            mk = tuple(data[k][i] for k in margin_keys)
            dim = str(data[dim_col][i] or "").strip().casefold()
            sup = any(bool(data[fc][i]) for fc in flags)
            val = _finite_float(data[base_col][i])
            if dim == "overall":
                if not sup and val is not None:
                    if mk in overall_vals and abs(overall_vals[mk] - val) > 1e-9:
                        return False, "k11_unverifiable_strata", {}
                    overall_vals[mk] = val
            elif dim:
                is_ro = _is_rollover(_row_labels(data, eff_labels, i))
                dim_slices[(mk, dim)].append((sup, val, is_ro))
        unsafe = 0
        for (mk, _), rows in dim_slices.items():
            if mk not in overall_vals:
                continue
            # Exempt sole/pure ALL_SUPPRESSED whole-stratum rollover (no visible or real rows).
            if rows and all(sup and is_ro for sup, _, is_ro in rows):
                continue
            ov_val = overall_vals[mk]
            n_sup = sum(sup for sup, _, _ in rows)
            pub_sum = sum(v for sup, v, _ in rows if not sup and v is not None)
            if _margin_violation(ov_val - pub_sum, n_sup, pub_sum, k_min):
                unsafe += 1
        if unsafe:
            return False, "exact_pin_margin_slack_disclosure", {"unsafe_margin_slices": unsafe}
        return True, "", {}

    if not eff_labels:
        return True, "", {}
    cols = list(dict.fromkeys([*keys, base_col, *flags, *eff_labels]))
    data = table.select(cols).to_pydict()
    strata: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in range(table.num_rows):
        strata[tuple(data[k][i] for k in keys)].append(i)
    unsafe = 0
    for idxs in strata.values():
        ov_val: float | None = None
        detail_rows: list[tuple[bool, float | None, bool]] = []
        for i in idxs:
            lbls = _row_labels(data, eff_labels, i)
            sup = any(bool(data[fc][i]) for fc in flags)
            val = _finite_float(data[base_col][i])
            if any(lbl in _TOTAL_LABELS for lbl in lbls):
                if not sup and val is not None:
                    if ov_val is not None and abs(ov_val - val) > 1e-9:
                        return False, "k11_unverifiable_strata", {}
                    ov_val = val
            else:
                detail_rows.append((sup, val, _is_rollover(lbls)))
        if ov_val is None or not detail_rows:
            continue
        if all(sup and is_ro for sup, _, is_ro in detail_rows):
            continue
        n_sup = sum(sup for sup, _, _ in detail_rows)
        pub_sum = sum(v for sup, v, _ in detail_rows if not sup and v is not None)
        if _margin_violation(ov_val - pub_sum, n_sup, pub_sum, k_min):
            unsafe += 1
    if unsafe:
        return False, "exact_pin_margin_slack_disclosure", {"unsafe_margin_slices": unsafe}
    return True, "", {}


def _sparse_rows(table: pa.Table, *, before_export: bool) -> tuple[set[int], int]:
    """Find strata without two distinct nonempty groups, across all row groups."""
    labels, flags, keys, bases = _columns(table.column_names)
    if not labels or not keys or (not before_export and not flags):
        raise ValueError("Missing group, stratum or suppression column")
    data = table.select([*labels, *flags, *keys, *bases]).to_pydict()
    strata = defaultdict(list)
    for i in range(table.num_rows):
        strata[tuple(data[name][i] for name in keys)].append(i)

    unsafe: set[int] = set()
    failures = 0
    for indices in strata.values():
        groups = set()
        hidden_groups = set()
        has_hidden = False
        for i in indices:
            group = tuple(str(data[name][i] or "").strip().casefold() for name in labels)
            # A whole-stratum rollover discloses no group identity.
            if all(label == "all_suppressed" for label in group):
                continue
            suppressed = any(data[name][i] for name in flags)
            has_hidden |= suppressed
            if not all(group) or any(
                label in {"all", "total", "all_suppressed"} for label in group
            ):
                continue
            # A hidden denominator is unknown. A published zero is not a companion.
            if bases:
                base = data[bases[0]][i]
                if base in (0, "0") or (base is None and not suppressed):
                    continue
            groups.add(group)
            if suppressed:
                hidden_groups.add(group)
        # A reader can subtract visible groups from a published total.
        if (has_hidden and len(hidden_groups) < 2) or (before_export and len(groups) < 2):
            unsafe.update(indices)
            failures += 1
    return unsafe, failures


def _check_disparity_k11_invariants(
    table: pa.Table, *, k_min: int = DEFAULT_K11_THRESHOLD
) -> tuple[bool, str, dict[str, int]]:
    """Enforce direct, suppressed-null, B1 shared-denom, state-county, and B2a cross-measure rules.

    Returns aggregate violation counts only — never individual cell values, counties, or groups.
    """
    by_name = {name.casefold(): name for name in table.column_names}
    flag_cols = [by_name[f] for f in _FLAGS if f in by_name]
    if not flag_cols or table.num_rows == 0:
        return True, "", {}

    denom_col = next((by_name[c] for c in ("denominator_n", "denominator") if c in by_name), None)
    num_col = next((by_name[c] for c in _NUMERATORS if c in by_name), None)
    metric_col = by_name.get("outcome_metric")
    race_col = by_name.get("race_group")
    geo_level_col = by_name.get("geo_level")
    reason_col = by_name.get("suppression_reason")
    white_disp_cols = [by_name[c] for c in _WHITE_DISPARITY_COLS if c in by_name]
    protected_cols = [by_name[c] for c in _PROTECTED_DISPARITY_COLS if c in by_name]

    key_names_order = (
        "year",
        "election_year",
        "election_type",
        "state_abbr",
        "state",
        "geo_level",
        "geo_id",
        "county_fips_2022",
        "return_channel_scope",
        "outcome_metric",
        "race_group",
        "estimator_method",
    )
    needed = list(
        dict.fromkeys(
            [
                *flag_cols,
                *(
                    c
                    for c in (denom_col, num_col, metric_col, race_col, geo_level_col, reason_col)
                    if c
                ),
                *protected_cols,
                *(by_name[k] for k in key_names_order if k in by_name),
            ]
        )
    )
    data = table.select(needed).to_pydict()
    n_rows = table.num_rows
    sup_arr = [any(bool(data[fc][i]) for fc in flag_cols) for i in range(n_rows)]

    # 1. Direct 1..10 denom/num/complement, 100% attribute, suppressed non-nulls, opaque reason.
    small_denom = 0
    small_num = 0
    small_comp = 0
    attr_100 = 0
    sup_non_null = 0
    non_opaque = 0
    for i in range(n_rows):
        if reason_col is not None:
            rsn = str(data[reason_col][i] or "").strip()
            if sup_arr[i] and rsn not in _OPAQUE_SUPPRESSION_REASONS:
                non_opaque += 1
            elif not sup_arr[i] and rsn != "none":
                non_opaque += 1
        if sup_arr[i]:
            for col in protected_cols:
                if _is_present_value(data[col][i]):
                    sup_non_null += 1
            continue
        d_val = _finite_float(data[denom_col][i]) if denom_col else None
        n_val = _finite_float(data[num_col][i]) if num_col else None
        if d_val is not None and 0.0 < d_val < float(k_min):
            small_denom += 1
        if n_val is not None and 0.0 < n_val < float(k_min):
            small_num += 1
        if d_val is not None and n_val is not None:
            comp = d_val - n_val
            if 0.0 < comp < float(k_min):
                small_comp += 1
            if d_val > 0.0 and n_val >= d_val:
                attr_100 += 1

    if sup_non_null:
        return (
            False,
            "disparity_suppressed_non_null_value",
            {"suppressed_non_null_cells": sup_non_null},
        )
    if non_opaque:
        return (
            False,
            "disparity_non_opaque_suppression_reason",
            {"non_opaque_reason_rows": non_opaque},
        )
    if small_denom:
        return (
            False,
            "disparity_small_denominator_below_k11",
            {"small_denominator_rows": small_denom},
        )
    if small_num:
        return False, "disparity_small_numerator_below_k11", {"small_numerator_rows": small_num}
    if small_comp:
        return False, "disparity_small_complement_below_k11", {"small_complement_rows": small_comp}
    if attr_100:
        return False, "disparity_100pct_attribute_disclosure", {"full_attribute_rows": attr_100}

    if not metric_col:
        return True, "", {}

    def _cols_for(names: tuple[str, ...]) -> list[str]:
        return [by_name[n] for n in names if n in by_name]

    base_geo_cols = _cols_for(
        (
            "year",
            "election_year",
            "election_type",
            "state_abbr",
            "state",
            "geo_level",
            "geo_id",
            "return_channel_scope",
            "estimator_method",
        )
    )
    within_metric_cols = [*base_geo_cols, metric_col]
    geo_race_cols = [*base_geo_cols, *([race_col] if race_col else [])]
    state_race_cols = _cols_for(
        (
            "year",
            "election_year",
            "election_type",
            "state_abbr",
            "state",
            "return_channel_scope",
            "race_group",
            "estimator_method",
        )
    )
    state_metric_race_cols = _cols_for(
        (
            "year",
            "election_year",
            "election_type",
            "state_abbr",
            "state",
            "return_channel_scope",
            "outcome_metric",
            "race_group",
            "estimator_method",
        )
    )

    # 1b. HIGH-3: Reject non-null disparity_vs_white_* whenever white_nh is suppressed/absent.
    if white_disp_cols and race_col and within_metric_cols:
        by_wm: dict[tuple[Any, ...], list[int]] = defaultdict(list)
        for i in range(n_rows):
            by_wm[tuple(data[c][i] for c in within_metric_cols)].append(i)
        white_leaks = 0
        for idxs in by_wm.values():
            white_idxs = [
                i for i in idxs if str(data[race_col][i] or "").strip().casefold() == "white_nh"
            ]
            white_hidden = not white_idxs or any(sup_arr[i] for i in white_idxs)
            if white_hidden:
                for i in idxs:
                    if any(_is_present_value(data[wc][i]) for wc in white_disp_cols):
                        white_leaks += 1
        if white_leaks:
            return (
                False,
                "disparity_suppressed_white_reference_leak",
                {"unsafe_white_disparity_rows": white_leaks},
            )

    # 2. B1 + HIGH-1: 4-metric returned-denominator union (within-geo race & state-vs-county).
    rej_units: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in range(n_rows):
        metric = str(data[metric_col][i] or "").strip()
        if metric in RETURNED_DENOM_UNION_METRICS:
            rej_units[tuple(data[c][i] for c in geo_race_cols)].append(i)

    if rej_units:
        unit_info: dict[tuple[Any, ...], tuple[bool, float | None, int]] = {}
        for ukey, idxs in rej_units.items():
            pub_idxs = [i for i in idxs if not sup_arr[i]]
            vis = bool(pub_idxs)
            v_den: float | None = None
            if vis and denom_col:
                d_vals = [
                    v for i in pub_idxs if (v := _finite_float(data[denom_col][i])) is not None
                ]
                v_den = max(d_vals) if d_vals else None
            unit_info[ukey] = (vis, v_den, idxs[0])

        # B1a: Within geography across race groups.
        if race_col and base_geo_cols:
            by_geo: dict[tuple[Any, ...], list[bool]] = defaultdict(list)
            for _, (vis, _, rep_i) in unit_info.items():
                gkey = tuple(data[c][rep_i] for c in base_geo_cols)
                by_geo[gkey].append(vis)
            unsafe_geo = sum(1 for vis_list in by_geo.values() if sum(not v for v in vis_list) == 1)
            if unsafe_geo:
                return (
                    False,
                    "shared_denominator_single_group_disclosure",
                    {"unsafe_geo_strata": unsafe_geo},
                )

        # B1b: Across counties & state-vs-county residual/slack on collapsed 4-metric union.
        if geo_level_col and state_race_cols:
            by_sr: dict[tuple[Any, ...], list[tuple[str, bool, float | None]]] = defaultdict(list)
            for _, (vis, v_den, rep_i) in unit_info.items():
                sr_key = tuple(data[c][rep_i] for c in state_race_cols)
                gl = str(data[geo_level_col][rep_i] or "").strip().casefold()
                by_sr[sr_key].append((gl, vis, v_den))
            unsafe_sr = 0
            for entries in by_sr.values():
                counties = [(vis, vd) for gl, vis, vd in entries if gl == "county"]
                states = [(vis, vd) for gl, vis, vd in entries if gl == "state"]
                n_hid = sum(not vis for vis, _ in counties)
                state_vis = bool(states and states[0][0])
                if n_hid == 1 and (len(counties) >= 2 or state_vis):
                    unsafe_sr += 1
                    continue
                if state_vis and states[0][1] is not None:
                    st_d = states[0][1]
                    c_sum = sum(vd for vis, vd in counties if vis and vd is not None)
                    if _needs_margin_slack(st_d - c_sum, n_hid, k_min):
                        unsafe_sr += 1
            if unsafe_sr:
                return (
                    False,
                    "shared_denominator_state_county_disclosure",
                    {"unsafe_state_race_strata": unsafe_sr},
                )

    # 3. Per-metric cross-county & state-vs-county margin recovery and residual slack.
    if geo_level_col and state_metric_race_cols:
        by_smr: dict[tuple[Any, ...], list[int]] = defaultdict(list)
        for i in range(n_rows):
            by_smr[tuple(data[c][i] for c in state_metric_race_cols)].append(i)
        unsafe_smr = 0
        for idxs in by_smr.values():
            counties = [
                i for i in idxs if str(data[geo_level_col][i] or "").strip().casefold() == "county"
            ]
            states = [
                i for i in idxs if str(data[geo_level_col][i] or "").strip().casefold() == "state"
            ]
            n_hid = sum(sup_arr[i] for i in counties)
            state_vis = bool(states and not sup_arr[states[0]])
            if n_hid == 1 and (len(counties) >= 2 or state_vis):
                unsafe_smr += 1
                continue
            if state_vis and denom_col:
                st_i = states[0]
                st_d = _finite_float(data[denom_col][st_i])
                if st_d is not None:
                    pub_c = [i for i in counties if not sup_arr[i]]
                    pub_d = sum(
                        v for i in pub_c if (v := _finite_float(data[denom_col][i])) is not None
                    )
                    bad_margin = _needs_margin_slack(st_d - pub_d, n_hid, k_min)
                    if not bad_margin and num_col:
                        st_n = _finite_float(data[num_col][st_i])
                        if st_n is not None:
                            pub_n = sum(
                                v
                                for i in pub_c
                                if (v := _finite_float(data[num_col][i])) is not None
                            )
                            rem_n = st_n - pub_n
                            rem_c = (st_d - st_n) - (pub_d - pub_n)
                            bad_margin = _needs_margin_slack(
                                rem_n, n_hid, k_min
                            ) or _needs_margin_slack(rem_c, n_hid, k_min)
                    if bad_margin:
                        unsafe_smr += 1
        if unsafe_smr:
            return (
                False,
                "state_county_margin_disclosure",
                {"unsafe_state_metric_strata": unsafe_smr},
            )

    # 3b. R6-HIGH-2: State-vs-county effective SWE (sig+env else cure_d - cure_n) slack guard.
    geo_id_col = by_name.get("geo_id")
    if geo_level_col and geo_id_col and denom_col and num_col and state_race_cols:
        swe_metrics = {
            "rej_signature_mismatch_rate",
            "rej_objective_envelope_rate",
            "cure_completion_rate",
        }
        by_sr_geo: dict[
            tuple[Any, ...], dict[tuple[str, str], dict[str, tuple[float | None, float | None]]]
        ] = defaultdict(lambda: defaultdict(dict))
        sr_geos_present: dict[tuple[Any, ...], set[tuple[str, str]]] = defaultdict(set)
        for i in range(n_rows):
            m = str(data[metric_col][i] or "").strip()
            if m not in swe_metrics:
                continue
            sr_key = tuple(data[c][i] for c in state_race_cols)
            gl_k = str(data[geo_level_col][i] or "").strip().casefold()
            gid_k = str(data[geo_id_col][i] or "").strip()
            sr_geos_present[sr_key].add((gl_k, gid_k))
            if not sup_arr[i]:
                by_sr_geo[sr_key][(gl_k, gid_k)][m] = (
                    _finite_float(data[denom_col][i]),
                    _finite_float(data[num_col][i]),
                )
        unsafe_eff_swe = 0
        for sr_key, geos in sr_geos_present.items():
            st_swe_val: float | None = None
            c_vals: list[float | None] = []
            for gl_k, gid_k in geos:
                m_map = by_sr_geo[sr_key].get((gl_k, gid_k), {})
                eff: float | None = None
                sig_t = m_map.get("rej_signature_mismatch_rate")
                env_t = m_map.get("rej_objective_envelope_rate")
                cure_t = m_map.get("cure_completion_rate")
                if sig_t and env_t and sig_t[1] is not None and env_t[1] is not None:
                    eff = sig_t[1] + env_t[1]
                elif cure_t and cure_t[0] is not None and cure_t[1] is not None:
                    eff = cure_t[0] - cure_t[1]
                if gl_k == "state":
                    st_swe_val = eff
                elif gl_k == "county":
                    c_vals.append(eff)
            if st_swe_val is not None and c_vals:
                n_hid_c = sum(1 for v in c_vals if v is None)
                rem_swe = st_swe_val - sum(v for v in c_vals if v is not None)
                if n_hid_c > 0 and (n_hid_c == 1 or _needs_margin_slack(rem_swe, n_hid_c, k_min)):
                    unsafe_eff_swe += 1
        if unsafe_eff_swe:
            return (
                False,
                "state_county_margin_disclosure",
                {"unsafe_state_eff_swe_strata": unsafe_eff_swe},
            )

    # 4. B2a + HIGH-1 + HIGH-3: Cross-measure 1..10 differences & zero-reveal checks.
    if denom_col and geo_race_cols:
        by_gr: dict[tuple[Any, ...], dict[str, tuple[float | None, float | None]]] = defaultdict(
            dict
        )
        present_gr: dict[tuple[Any, ...], set[str]] = defaultdict(set)
        for i in range(n_rows):
            gkey = tuple(data[c][i] for c in geo_race_cols)
            metric = str(data[metric_col][i] or "").strip()
            present_gr[gkey].add(metric)
            if sup_arr[i]:
                continue
            d_val = _finite_float(data[denom_col][i])
            n_val = _finite_float(data[num_col][i]) if num_col else None
            by_gr[gkey][metric] = (d_val, n_val)

        cross_leaks = 0
        for gkey, metrics in by_gr.items():
            present_m = present_gr[gkey]
            ret_vals = [
                metrics[m][0]
                for m in SHARED_REJECTION_BREAKDOWN_METRICS
                if m in metrics and metrics[m][0] is not None
            ]
            ret_d = max(ret_vals) if ret_vals else None
            arr_d = (
                metrics["late_arrival_t3_t0_share"][0]
                if "late_arrival_t3_t0_share" in metrics
                else None
            )
            bad_cell = False
            if (present_m & SHARED_REJECTION_BREAKDOWN_METRICS) and not ret_vals:
                if "late_arrival_t3_t0_share" in metrics or "cure_completion_rate" in metrics:
                    bad_cell = True
            if (
                not bad_cell
                and ret_d is not None
                and arr_d is not None
                and 0.0 < abs(ret_d - arr_d) < float(k_min)
            ):
                bad_cell = True
            if not bad_cell and "cure_completion_rate" in metrics:
                cure_d, cure_n = metrics["cure_completion_rate"]
                if cure_d is not None:
                    sig_n = (
                        metrics["rej_signature_mismatch_rate"][1]
                        if "rej_signature_mismatch_rate" in metrics
                        else None
                    )
                    env_n = (
                        metrics["rej_objective_envelope_rate"][1]
                        if "rej_objective_envelope_rate" in metrics
                        else None
                    )
                    if ret_d is not None and 0.0 < abs(ret_d - cure_d) < float(k_min):
                        bad_cell = True
                    if arr_d is not None and 0.0 < abs(arr_d - cure_d) < float(k_min):
                        bad_cell = True
                    if cure_n is not None:
                        if env_n is not None and (
                            0.0 < (cure_d - cure_n - env_n) < float(k_min)
                            or 0.0 < (cure_d - env_n) < float(k_min)
                            or (
                                "rej_signature_mismatch_rate" in present_m
                                and sig_n is None
                                and (cure_d - cure_n - env_n) >= -1e-9
                            )
                        ):
                            bad_cell = True
                        if sig_n is not None and (
                            0.0 < (cure_d - cure_n - sig_n) < float(k_min)
                            or 0.0 < (cure_d - sig_n) < float(k_min)
                            or (
                                "rej_objective_envelope_rate" in present_m
                                and env_n is None
                                and (cure_d - cure_n - sig_n) >= -1e-9
                            )
                        ):
                            bad_cell = True
                        if (
                            sig_n is not None
                            and env_n is not None
                            and (
                                0.0 < (cure_d - cure_n - sig_n - env_n) < float(k_min)
                                or 0.0 < (cure_d - sig_n - env_n) < float(k_min)
                            )
                        ):
                            bad_cell = True
            if bad_cell:
                cross_leaks += 1
        if cross_leaks:
            return (
                False,
                "cross_measure_difference_below_k11",
                {"unsafe_cross_measure_cells": cross_leaks},
            )

    return True, "", {}


def suppress_sparse_strata(table: pa.Table) -> pa.Table:
    """Withhold whole sparse strata before export. Never invent rows for unobserved races."""
    unsafe, _ = _sparse_rows(table, before_export=True)
    return table.filter(pa.array([i not in unsafe for i in range(table.num_rows)], type=pa.bool_()))


def check_grouped_disclosure(
    pf: pq.ParquetFile,
    *,
    require_disparities: bool = False,
    require_grouped: bool = False,
    k_min: int = DEFAULT_K11_THRESHOLD,
) -> tuple[bool, str, dict[str, int]]:
    """Reject hidden singletons and disparity k>=11, shared-denom, and cross-measure leaks."""
    labels, flags, keys, bases = _columns(pf.schema_arrow.names)
    by_name = {name.casefold(): name for name in pf.schema_arrow.names}
    fields = {name.casefold(): name for name in [*keys, *labels]}
    disparity = {"race_group", "outcome_metric"}.issubset(fields)
    required = {"geo_id", "year", "outcome_metric", "race_group"}
    if require_disparities and not required.issubset(fields):
        return False, "k11_unverifiable_strata", {}
    if not labels:
        if require_grouped or require_disparities or disparity:
            return False, "k11_unrecognized_grouped_schema", {}
        return True, "", {}
    if not flags and not require_disparities and not disparity and not require_grouped:
        return True, "", {}
    rows = pf.metadata.num_rows
    if not flags or not keys or (require_disparities and not rows):
        return False, "k11_unverifiable_strata", {}
    dim_col = next((k for k in keys if k.casefold() == "stratification_dim"), None)
    if dim_col is not None and not bases:
        return False, "k11_unrecognized_grouped_schema", {}
    known_cols = {c.casefold() for c in (*labels, *flags, *keys)}
    if require_grouped and not bases and _has_unrecognized_numeric_col(pf.schema_arrow, known_cols):
        return False, "k11_unrecognized_grouped_schema", {}
    if rows > MAX_RELATIONAL_AUDIT_ROWS:
        return (
            False,
            "k11_relational_audit_row_limit_exceeded",
            {
                "num_rows": rows,
                "max_rows": MAX_RELATIONAL_AUDIT_ROWS,
            },
        )
    extra_cols = [
        by_name[c]
        for c in (*_NUMERATORS, *_PROTECTED_DISPARITY_COLS, "suppression_reason")
        if c in by_name
    ]
    cols_to_read = list(dict.fromkeys([*labels, *flags, *keys, *bases, *extra_cols]))
    table = pf.read(columns=cols_to_read)
    if require_disparities and any(table[fields[name]].null_count for name in required):
        return False, "k11_unverifiable_strata", {}
    if any(not pa.types.is_boolean(table[name].type) or table[name].null_count for name in flags):
        return False, "k11_unverifiable_strata", {}
    _, failures = _sparse_rows(table, before_export=False)
    if failures:
        return False, "single_group_stratum_disclosure", {"unsafe_strata": failures}
    if disparity or require_disparities:
        ok_disp, d_reason, d_detail = _check_disparity_k11_invariants(table, k_min=k_min)
        if not ok_disp:
            return False, d_reason, d_detail
    ok_base, b_reason, b_detail = _check_grouped_base_counts(
        table, labels=labels, flags=flags, keys=keys, bases=bases, k_min=k_min
    )
    if not ok_base:
        return False, b_reason, b_detail
    ok_margin, m_reason, m_detail = _check_overall_dim_margin_slack(
        table, keys=keys, flags=flags, bases=bases, k_min=k_min, labels=labels
    )
    if not ok_margin:
        return False, m_reason, m_detail
    return True, "", {}
