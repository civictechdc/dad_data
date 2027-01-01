"""Check grouped voter counts against totals available elsewhere. PyArrow only, no I/O."""

from __future__ import annotations

from collections import defaultdict
import math
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

MAX_RELATIONAL_AUDIT_ROWS = 200_000
DEFAULT_K11_THRESHOLD = 11
_GROUPS = ("race_group", "race", "ethnicity", "ethnicity_group", "demographic_group", "group")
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
    "mail_channel",
    "return_channel_scope",
    "outcome_metric",
    "estimator_method",
    "metric",
    "stratum",
    "stratum_id",
)
_BASES = ("denominator_n", "denominator", "ballots_sent", "voters", "n")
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
_WHITE_DISPARITY_COLS = (
    "disparity_vs_white_pp",
    "disparity_ci95_lo_pp",
    "disparity_ci95_hi_pp",
)
_OPAQUE_SUPPRESSION_REASONS: frozenset[str] = frozenset(
    {"k11_suppressed", "birdie_kill_gate_tripped"}
)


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
    if n_hidden >= 2 and (residual - float(n_hidden - 1)) < float(k_min) - 1e-9:
        return True
    return False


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
                                and abs(cure_d - cure_n - env_n) <= 1e-9
                            )
                        ):
                            bad_cell = True
                        if sig_n is not None and (
                            0.0 < (cure_d - cure_n - sig_n) < float(k_min)
                            or 0.0 < (cure_d - sig_n) < float(k_min)
                            or (
                                "rej_objective_envelope_rate" in present_m
                                and env_n is None
                                and abs(cure_d - cure_n - sig_n) <= 1e-9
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
    if not labels or (not flags and not require_disparities and not disparity):
        return True, "", {}
    rows = pf.metadata.num_rows
    if not flags or not keys or (require_disparities and not rows):
        return False, "k11_unverifiable_strata", {}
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
    return True, "", {}


def _map_nc_race_group(race_val: Any, eth_val: Any) -> str:
    r = str(race_val or "").strip().upper()
    e = str(eth_val or "").strip().upper()
    if r == "ALL_SUPPRESSED":
        return "ALL_SUPPRESSED"
    if e in {"HISPANIC OR LATINO", "HL"}:
        return "hispanic"
    if r in {"WHITE", "W"}:
        return "white_nh"
    if r.startswith("BLACK") or r == "B":
        return "black_nh"
    if r in {"ASIAN", "A"}:
        return "asian_nh"
    if r in {
        "INDIAN AMERICAN OR ALASKA NATIVE",
        "NATIVE HAWAIIAN OR PACIFIC ISLANDER",
        "TWO OR MORE RACES",
        "OTHER",
        "I",
        "M",
        "O",
        "P",
    }:
        return "aian_other_nh"
    return "unknown"


def _sibling_diff_leaks(total: float, vis_sub: float, n_hid: int, k_min: int) -> bool:
    rem = total - vis_sub
    if rem < -1e-9:
        return False
    if rem <= 1e-9:
        return n_hid >= 1 and vis_sub > 0.0
    if rem < float(k_min) - 1e-9:
        return True
    if n_hid == 1:
        return True
    return n_hid >= 2 and (rem - float(n_hid - 1)) < float(k_min) - 1e-9


def check_birdie_sibling_nc_race(
    birdie_pf: pq.ParquetFile,
    nc_race_pf: pq.ParquetFile,
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
) -> tuple[bool, str, dict[str, int]]:
    """Reject cross-table k<11 differencing between birdie and nc_mail_arrival_county_race_k11."""
    b_cols = {name.casefold(): name for name in birdie_pf.schema_arrow.names}
    s_cols = {name.casefold(): name for name in nc_race_pf.schema_arrow.names}
    b_req = {
        "year",
        "state_abbr",
        "geo_level",
        "geo_id",
        "outcome_metric",
        "race_group",
        "is_k11_suppressed",
        "denominator_n",
        "numerator_n",
    }
    s_req = {"year", "county_fips_2022", "race", "ethnicity", "ballots_returned"}
    if not b_req.issubset(b_cols) or not s_req.issubset(s_cols):
        return True, "", {}

    s_need = [
        s_cols[c]
        for c in (
            "year",
            "county_fips_2022",
            "mail_channel",
            "race",
            "ethnicity",
            "ballots_returned",
            "rej_postal_late",
            "ballots_cured",
            "rej_signature_witness_envelope",
        )
        if c in s_cols
    ]
    s_data = nc_race_pf.read(columns=s_need).to_pydict()
    n_sib = nc_race_pf.metadata.num_rows
    sib_buckets: dict[tuple[int, str, str], dict[str, float | int]] = {}
    for i in range(n_sib):
        if "mail_channel" in s_cols:
            if str(s_data[s_cols["mail_channel"]][i] or "").strip() != "domestic_mail":
                continue
        rg = _map_nc_race_group(s_data[s_cols["race"]][i], s_data[s_cols["ethnicity"]][i])
        if rg in {"unknown", "ALL_SUPPRESSED"}:
            continue
        yr = int(s_data[s_cols["year"]][i])
        cfips = str(s_data[s_cols["county_fips_2022"]][i] or "").strip().zfill(5)
        bkt = sib_buckets.setdefault(
            (yr, cfips, rg),
            {
                "vis_ret": 0.0,
                "hid_ret": 0,
                "vis_late": 0.0,
                "hid_late": 0,
                "vis_cured": 0.0,
                "hid_cured": 0,
                "vis_swe": 0.0,
                "hid_swe": 0,
                "vis_comp_late": 0.0,
                "hid_comp_late": 0,
            },
        )
        ret_v = _finite_float(s_data[s_cols["ballots_returned"]][i])
        late_v = (
            _finite_float(s_data[s_cols["rej_postal_late"]][i])
            if "rej_postal_late" in s_cols
            else None
        )
        cured_v = (
            _finite_float(s_data[s_cols["ballots_cured"]][i]) if "ballots_cured" in s_cols else None
        )
        swe_v = (
            _finite_float(s_data[s_cols["rej_signature_witness_envelope"]][i])
            if "rej_signature_witness_envelope" in s_cols
            else None
        )
        if ret_v is None:
            bkt["hid_ret"] = int(bkt["hid_ret"]) + 1
        else:
            bkt["vis_ret"] = float(bkt["vis_ret"]) + ret_v
        if late_v is None:
            bkt["hid_late"] = int(bkt["hid_late"]) + 1
        else:
            bkt["vis_late"] = float(bkt["vis_late"]) + late_v
        if cured_v is None:
            bkt["hid_cured"] = int(bkt["hid_cured"]) + 1
        else:
            bkt["vis_cured"] = float(bkt["vis_cured"]) + cured_v
        if swe_v is None:
            bkt["hid_swe"] = int(bkt["hid_swe"]) + 1
        else:
            bkt["vis_swe"] = float(bkt["vis_swe"]) + swe_v
        if ret_v is not None and late_v is not None:
            bkt["vis_comp_late"] = float(bkt["vis_comp_late"]) + (ret_v - late_v)
        else:
            bkt["hid_comp_late"] = int(bkt["hid_comp_late"]) + 1

    b_need = [b_cols[c] for c in b_req]
    b_data = birdie_pf.read(columns=b_need).to_pydict()
    by_bkt: dict[tuple[int, str, str], dict[str, tuple[bool, float | None, float | None]]] = (
        defaultdict(dict)
    )
    for i in range(birdie_pf.metadata.num_rows):
        if str(b_data[b_cols["state_abbr"]][i] or "").strip().upper() != "NC":
            continue
        if str(b_data[b_cols["geo_level"]][i] or "").strip().casefold() != "county":
            continue
        key = (
            int(b_data[b_cols["year"]][i]),
            str(b_data[b_cols["geo_id"]][i] or "").strip().zfill(5),
            str(b_data[b_cols["race_group"]][i] or "").strip().casefold(),
        )
        m = str(b_data[b_cols["outcome_metric"]][i] or "").strip()
        sup = bool(b_data[b_cols["is_k11_suppressed"]][i])
        d_val = _finite_float(b_data[b_cols["denominator_n"]][i])
        n_val = _finite_float(b_data[b_cols["numerator_n"]][i])
        by_bkt[key][m] = (sup, d_val, n_val)

    unsafe = 0
    for key, metrics in by_bkt.items():
        sib = sib_buckets.get(key)
        if sib is None:
            continue
        pub_rej_d = [
            metrics[m][1]
            for m in SHARED_REJECTION_BREAKDOWN_METRICS
            if m in metrics and not metrics[m][0] and metrics[m][1] is not None
        ]
        ret_d = max(pub_rej_d) if pub_rej_d else None
        arr_t = metrics.get("late_arrival_t3_t0_share")
        arr_d = arr_t[1] if arr_t and not arr_t[0] else None
        late_t = metrics.get("rej_postal_late_rate")
        late_n = late_t[2] if late_t and not late_t[0] else None
        cure_t = metrics.get("cure_completion_rate")
        cured_n = cure_t[2] if cure_t and not cure_t[0] else None
        sig_t = metrics.get("rej_signature_mismatch_rate")
        sig_n = sig_t[2] if sig_t and not sig_t[0] else None
        env_t = metrics.get("rej_objective_envelope_rate")
        env_n = env_t[2] if env_t and not env_t[0] else None

        vis_ret, hid_ret = float(sib["vis_ret"]), int(sib["hid_ret"])
        vis_late, hid_late = float(sib["vis_late"]), int(sib["hid_late"])
        vis_cured, hid_cured = float(sib["vis_cured"]), int(sib["hid_cured"])
        vis_swe, hid_swe = float(sib["vis_swe"]), int(sib["hid_swe"])
        vis_cl, hid_cl = float(sib["vis_comp_late"]), int(sib["hid_comp_late"])

        bad = False
        if ret_d is not None and (vis_ret > 0.0 or hid_ret == 1):
            bad |= _sibling_diff_leaks(ret_d, vis_ret, hid_ret, k_min)
        if arr_d is not None and (vis_ret > 0.0 or hid_ret == 1):
            bad |= 0.0 < abs(arr_d - vis_ret) < float(k_min) - 1e-9 or (
                arr_d >= vis_ret - 1e-9 and _sibling_diff_leaks(arr_d, vis_ret, hid_ret, k_min)
            )
        if late_n is not None and (vis_late > 0.0 or hid_late >= 1):
            bad |= _sibling_diff_leaks(late_n, vis_late, hid_late, k_min) or (
                hid_late >= 1 and abs(late_n - vis_late) <= 1e-9
            )
        if ret_d is not None and late_n is not None and (vis_cl > 0.0 or hid_cl == 1):
            bad |= _sibling_diff_leaks(ret_d - late_n, vis_cl, hid_cl, k_min)
        if cured_n is not None and (vis_cured > 0.0 or hid_cured >= 1):
            bad |= _sibling_diff_leaks(cured_n, vis_cured, hid_cured, k_min) or (
                hid_cured >= 1 and abs(cured_n - vis_cured) <= 1e-9
            )
        if sig_n is not None and env_n is not None and (vis_swe > 0.0 or hid_swe >= 1):
            bad |= _sibling_diff_leaks(sig_n + env_n, vis_swe, hid_swe, k_min) or (
                hid_swe >= 1 and abs((sig_n + env_n) - vis_swe) <= 1e-9
            )
        elif env_n is not None and sig_t is not None and sig_t[0] and hid_swe == 0:
            rem_sig = vis_swe - env_n
            bad |= -1e-9 <= rem_sig < float(k_min) - 1e-9
        elif sig_n is not None and env_t is not None and env_t[0] and hid_swe == 0:
            rem_env = vis_swe - sig_n
            bad |= -1e-9 <= rem_env < float(k_min) - 1e-9
        if bad:
            unsafe += 1

    if unsafe:
        return (
            False,
            "birdie_sibling_nc_race_disclosure",
            {"unsafe_cross_table_buckets": unsafe},
        )
    return True, "", {}
