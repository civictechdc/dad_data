"""Cross-table k>=11 gate for birdie disparities vs nc_race and funnel tables (PyArrow only)."""

from __future__ import annotations

from collections import defaultdict
import math
from typing import Any

import pyarrow.parquet as pq

DEFAULT_K11_THRESHOLD = 11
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


def _needs_margin_slack(residual: float, n_hidden: int, k_min: int) -> bool:
    if residual <= 1e-9:
        return False
    if residual < float(k_min) - 1e-9:
        return True
    if n_hidden >= 2 and (residual - float(n_hidden - 1)) <= float(k_min) + 1e-9:
        return True
    return False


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
    if rem < float(k_min) - 1e-9 or n_hid == 1:
        return True
    return n_hid >= 2 and (rem - float(n_hid - 1)) <= float(k_min) + 1e-9


def _two_way_funnel_leaks(ct_val: float, vis_b: float, n_hid_b: int, k_min: int) -> bool:
    if ct_val <= 0.0:
        return False
    if 0.0 < (vis_b - ct_val) < float(k_min) - 1e-9:
        return True
    return _needs_margin_slack(ct_val - vis_b, n_hid_b, k_min)


def _three_way_leaks(
    ct_val: float,
    vis_b: float,
    s_out: float,
    h_out: int,
    n_hid_b: int,
    k_min: int,
) -> bool:
    rem = ct_val - vis_b - s_out
    if 0.0 < -rem < float(k_min) - 1e-9:
        return True
    if rem < -1e-9:
        return False
    if rem <= 1e-9:
        return h_out >= 1 and (vis_b > 0.0 or s_out > 0.0)
    if rem < float(k_min) - 1e-9 or h_out == 1:
        return True
    if h_out >= 2 and (rem - float(h_out - 1)) <= float(k_min) + 1e-9:
        return True
    return n_hid_b >= 2 and (rem - float(n_hid_b - 1)) <= float(k_min) + 1e-9


def _load_sibling_buckets(
    nc_race_pf: pq.ParquetFile,
) -> tuple[dict[tuple[int, str, str], dict[str, float | int]], set[tuple[int, str]]] | None:
    s_cols = {name.casefold(): name for name in nc_race_pf.schema_arrow.names}
    s_req = {"year", "county_fips_2022", "race", "ethnicity", "ballots_returned"}
    if not s_req.issubset(s_cols):
        return None
    s_opt = (
        "year",
        "county_fips_2022",
        "mail_channel",
        "race",
        "ethnicity",
        "ballots_returned",
        "rej_postal_late",
        "ballots_cured",
        "rej_signature_witness_envelope",
        "ballots_rejected_total",
        "share_arrived_by_t0",
        "share_arrived_by_t3",
    )
    s_data = nc_race_pf.read(columns=[s_cols[c] for c in s_opt if c in s_cols]).to_pydict()
    rollover_counties: set[tuple[int, str]] = set()
    sib_rows_filtered: list[int] = []
    for i in range(nc_race_pf.metadata.num_rows):
        if "mail_channel" in s_cols and (
            str(s_data[s_cols["mail_channel"]][i] or "").strip() != "domestic_mail"
        ):
            continue
        yr = int(s_data[s_cols["year"]][i])
        cfips = str(s_data[s_cols["county_fips_2022"]][i] or "").strip().zfill(5)
        if (
            _map_nc_race_group(s_data[s_cols["race"]][i], s_data[s_cols["ethnicity"]][i])
            == "ALL_SUPPRESSED"
        ):
            rollover_counties.add((yr, cfips))
        else:
            sib_rows_filtered.append(i)

    def _sfloat(col: str, idx: int) -> float | None:
        return _finite_float(s_data[s_cols[col]][idx]) if col in s_cols else None

    sib_buckets: dict[tuple[int, str, str], dict[str, float | int]] = {}
    for i in sib_rows_filtered:
        yr = int(s_data[s_cols["year"]][i])
        cfips = str(s_data[s_cols["county_fips_2022"]][i] or "").strip().zfill(5)
        rg = _map_nc_race_group(s_data[s_cols["race"]][i], s_data[s_cols["ethnicity"]][i])
        ro = 1 if (yr, cfips) in rollover_counties else 0
        bkt = sib_buckets.setdefault(
            (yr, cfips, rg),
            {
                "vis_ret": 0.0,
                "hid_ret": ro,
                "vis_late": 0.0,
                "hid_late": ro,
                "vis_cured": 0.0,
                "hid_cured": ro,
                "vis_swe": 0.0,
                "hid_swe": ro,
                "vis_rej": 0.0,
                "hid_rej": ro,
                "vis_t2": 0.0,
                "hid_t2": ro,
                "vis_cl": 0.0,
                "hid_cl": ro,
            },
        )
        ret_v, late_v = _sfloat("ballots_returned", i), _sfloat("rej_postal_late", i)
        cured_v, swe_v = _sfloat("ballots_cured", i), _sfloat("rej_signature_witness_envelope", i)
        rej_v = _sfloat("ballots_rejected_total", i)
        t0_v, t3_v = _sfloat("share_arrived_by_t0", i), _sfloat("share_arrived_by_t3", i)
        for val, vk, hk in (
            (ret_v, "vis_ret", "hid_ret"),
            (late_v, "vis_late", "hid_late"),
            (cured_v, "vis_cured", "hid_cured"),
            (swe_v, "vis_swe", "hid_swe"),
            (rej_v, "vis_rej", "hid_rej"),
        ):
            if val is None:
                bkt[hk] = int(bkt[hk]) + 1
            else:
                bkt[vk] = float(bkt[vk]) + val
        if ret_v is not None and late_v is not None:
            bkt["vis_cl"] = float(bkt["vis_cl"]) + (ret_v - late_v)
        else:
            bkt["hid_cl"] = int(bkt["hid_cl"]) + 1
        if ret_v is not None and t0_v is not None and t3_v is not None:
            bkt["vis_t2"] = float(bkt["vis_t2"]) + round((t0_v - t3_v) * ret_v)
        else:
            bkt["hid_t2"] = int(bkt["hid_t2"]) + 1

    # R4-MED-1: Preserve county-only ALL_SUPPRESSED rollover entries (0 named rows).
    for yr, cfips in rollover_counties:
        sib_buckets[(yr, cfips, "ALL_SUPPRESSED")] = {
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
            "vis_t2": 0.0,
            "hid_t2": 1,
            "vis_cl": 0.0,
            "hid_cl": 1,
        }
    return sib_buckets, rollover_counties


def _bucket_sibling_bad(
    metrics: dict[str, tuple[bool, float | None, float | None]],
    sib: dict[str, float | int],
    k_min: int,
) -> bool:
    pub_rej_d = [
        metrics[m][1]
        for m in SHARED_REJECTION_BREAKDOWN_METRICS
        if m in metrics and not metrics[m][0] and metrics[m][1] is not None
    ]
    ret_d = max(pub_rej_d) if pub_rej_d else None
    arr_t = metrics.get("late_arrival_t3_t0_share")
    arr_d = arr_t[1] if arr_t and not arr_t[0] else None
    arr_n = arr_t[2] if arr_t and not arr_t[0] else None
    late_t = metrics.get("rej_postal_late_rate")
    late_n = late_t[2] if late_t and not late_t[0] else None
    cure_t = metrics.get("cure_completion_rate")
    cure_d = cure_t[1] if cure_t and not cure_t[0] else None
    cured_n = cure_t[2] if cure_t and not cure_t[0] else None
    sig_t = metrics.get("rej_signature_mismatch_rate")
    sig_n = sig_t[2] if sig_t and not sig_t[0] else None
    env_t = metrics.get("rej_objective_envelope_rate")
    env_n = env_t[2] if env_t and not env_t[0] else None

    vis_ret, hid_ret = float(sib["vis_ret"]), int(sib["hid_ret"])
    vis_late, hid_late = float(sib["vis_late"]), int(sib["hid_late"])
    vis_cured, hid_cured = float(sib["vis_cured"]), int(sib["hid_cured"])
    vis_swe, hid_swe = float(sib["vis_swe"]), int(sib["hid_swe"])
    vis_rej, hid_rej = float(sib["vis_rej"]), int(sib["hid_rej"])
    vis_t2, hid_t2 = float(sib["vis_t2"]), int(sib["hid_t2"])
    vis_cl, hid_cl = float(sib["vis_cl"]), int(sib["hid_cl"])

    bad = False
    if ret_d is not None and (vis_ret > 0.0 or hid_ret >= 1):
        bad |= _sibling_diff_leaks(ret_d, vis_ret, hid_ret, k_min)
    if arr_d is not None and (vis_ret > 0.0 or hid_ret >= 1):
        bad |= 0.0 < abs(arr_d - vis_ret) < float(k_min) - 1e-9 or (
            arr_d >= vis_ret - 1e-9 and _sibling_diff_leaks(arr_d, vis_ret, hid_ret, k_min)
        )
    if arr_n is not None and (vis_t2 > 0.0 or hid_t2 >= 1):
        bad |= 0.0 < abs(arr_n - vis_t2) < float(k_min) - 1e-9 or (
            hid_t2 >= 1
            and arr_n >= vis_t2 - 1e-9
            and (_sibling_diff_leaks(arr_n, vis_t2, hid_t2, k_min) or abs(arr_n - vis_t2) <= 1e-9)
        )
    if late_n is not None and (vis_late > 0.0 or hid_late >= 1):
        bad |= _sibling_diff_leaks(late_n, vis_late, hid_late, k_min) or (
            hid_late >= 1 and abs(late_n - vis_late) <= 1e-9
        )
    if ret_d is not None and late_n is not None and (vis_cl > 0.0 or hid_cl >= 1):
        bad |= _sibling_diff_leaks(ret_d - late_n, vis_cl, hid_cl, k_min)
    if cured_n is not None and (vis_cured > 0.0 or hid_cured >= 1):
        bad |= _sibling_diff_leaks(cured_n, vis_cured, hid_cured, k_min) or (
            hid_cured >= 1 and abs(cured_n - vis_cured) <= 1e-9
        )

    # R4-HIGH-1: effective SWE = sig_n + env_n if both visible, else cure_d - cured_n.
    eff_swe: float | None = None
    if sig_n is not None and env_n is not None:
        eff_swe = sig_n + env_n
    elif cure_d is not None and cured_n is not None:
        eff_swe = cure_d - cured_n

    if eff_swe is not None:
        if vis_swe > 0.0 or hid_swe >= 1:
            bad |= (
                0.0 < abs(eff_swe - vis_swe) < float(k_min) - 1e-9
                or _sibling_diff_leaks(eff_swe, vis_swe, hid_swe, k_min)
                or (hid_swe >= 1 and abs(eff_swe - vis_swe) <= 1e-9)
            )
    # R5-HIGH-1: Unconditionally reject nc_race.swe minus one visible {sig, env} metric
    # when hid_swe == 0 and the paired metric is suppressed (prevents >=11 companion bypass).
    if (sig_n is None or env_n is None) and hid_swe == 0:
        if env_n is not None and sig_t is not None and sig_t[0]:
            bad |= (vis_swe - env_n) >= -1e-9
        if sig_n is not None and env_t is not None and env_t[0]:
            bad |= (vis_swe - sig_n) >= -1e-9

    if late_n is not None and eff_swe is not None:
        b_rej = late_n + eff_swe
        if vis_rej > 0.0 or hid_rej >= 1:
            bad |= (
                0.0 < abs(b_rej - vis_rej) < float(k_min) - 1e-9
                or _sibling_diff_leaks(b_rej, vis_rej, hid_rej, k_min)
                or (hid_rej >= 1 and abs(b_rej - vis_rej) <= 1e-9)
            )
    elif eff_swe is not None:
        # R6-MED-1: When hid_rej == 0 and late is the sole suppressed component,
        # vis_rej - eff_swe reveals the companion unconditionally (even >= k_min).
        if hid_rej == 0 and late_t is not None and late_t[0]:
            bad |= (vis_rej - eff_swe) >= -1e-9
    else:
        v_parts = [v for v in (late_n, sig_n, env_n) if v is not None]
        sup_cnt = sum(1 for t in (late_t, sig_t, env_t) if t is not None and t[0])
        if v_parts and hid_rej == 0 and sup_cnt >= 1 and vis_rej >= sum(v_parts) - 1e-9:
            rem_rej = vis_rej - sum(v_parts)
            bad |= sup_cnt == 1 or rem_rej <= 1e-9 or _needs_margin_slack(rem_rej, sup_cnt, k_min)
    return bad


def _check_birdie_vs_funnel(
    by_bkt: dict[tuple[int, str, str], dict[str, tuple[bool, float | None, float | None]]],
    funnel_pf: pq.ParquetFile,
    sib_buckets: dict[tuple[int, str, str], dict[str, float | int]] | None,
    rollover_counties: set[tuple[int, str]],
    k_min: int,
) -> tuple[bool, str, dict[str, int]]:
    f_cols = {name.casefold(): name for name in funnel_pf.schema_arrow.names}
    if not {"year", "state_abbr", "county_fips_2022", "mail_channel", "stage_4_returned"}.issubset(
        f_cols
    ):
        return True, "", {}
    f_opt = (
        "year",
        "state_abbr",
        "county_fips_2022",
        "mail_channel",
        "stage_4_returned",
        "stage_5_flagged_defect",
        "stage_8_rejected_total",
        "arrival_curve_n",
        "rej_postal_late",
        "stage_6a_cured_accepted",
        "rej_signature_mismatch",
        "rej_envelope_objective",
        "rej_signature_missing",
        "arrival_share_by_t0",
        "arrival_share_by_t3",
    )
    f_data = funnel_pf.read(columns=[f_cols[c] for c in f_opt if c in f_cols]).to_pydict()
    by_cnty: dict[
        tuple[int, str], dict[str, dict[str, tuple[bool, float | None, float | None]]]
    ] = defaultdict(dict)
    for (yr, cfips, rg), mdict in by_bkt.items():
        by_cnty[(yr, cfips)][rg] = mdict

    has_sib = sib_buckets is not None
    unsafe = 0
    for i in range(funnel_pf.metadata.num_rows):
        if str(f_data[f_cols["state_abbr"]][i] or "").strip().upper() != "NC":
            continue
        if str(f_data[f_cols["mail_channel"]][i] or "").strip() != "domestic_mail":
            continue
        yr = int(f_data[f_cols["year"]][i])
        cfips = str(f_data[f_cols["county_fips_2022"]][i] or "").strip().zfill(5)
        rgs_map = by_cnty.get((yr, cfips))
        if not rgs_map:
            continue

        def _ff(col: str) -> float | None:
            return _finite_float(f_data[f_cols[col]][i]) if col in f_cols else None

        def _sib_out(vis_rgs: set[str], vk: str, hk: str) -> tuple[float, int]:
            if sib_buckets is None:
                return 0.0, 0
            ro = 1 if (yr, cfips) in rollover_counties else 0
            sv = sum(
                float(s[vk])
                for (y, c, r), s in sib_buckets.items()
                if y == yr and c == cfips and r != "ALL_SUPPRESSED" and r not in vis_rgs
            )
            sh = ro + sum(
                max(0, int(s[hk]) - ro)
                for (y, c, r), s in sib_buckets.items()
                if y == yr and c == cfips and r != "ALL_SUPPRESSED" and r not in vis_rgs
            )
            return sv, sh

        def _leaks(
            ct_val: float | None,
            vis_b: float,
            n_hid_b: int,
            vis_rgs: set[str],
            vk: str | None = None,
            hk: str | None = None,
        ) -> bool:
            if ct_val is None or ct_val <= 0.0 or not vis_rgs:
                return False
            if _two_way_funnel_leaks(ct_val, vis_b, n_hid_b, k_min):
                return True
            if has_sib and vk is not None and hk is not None:
                sv, sh = _sib_out(vis_rgs, vk, hk)
                if _three_way_leaks(ct_val, vis_b, sv, sh, n_hid_b, k_min):
                    return True
            return False

        county_bad = False

        # 1. 4-metric union returned & arrival_curve_n.
        all_u = {
            rg for rg, md in rgs_map.items() if any(m in md for m in RETURNED_DENOM_UNION_METRICS)
        }
        vis_u_rgs, vis_u_sum = set(), 0.0
        for rg in all_u:
            md = rgs_map[rg]
            ds = [
                md[m][1]
                for m in RETURNED_DENOM_UNION_METRICS
                if m in md and not md[m][0] and md[m][1] is not None
            ]
            if ds:
                vis_u_rgs.add(rg)
                vis_u_sum += max(ds)
        n_hid_u = len(all_u) - len(vis_u_rgs)
        if _leaks(_ff("stage_4_returned"), vis_u_sum, n_hid_u, vis_u_rgs, "vis_ret", "hid_ret"):
            county_bad = True
        if _leaks(_ff("arrival_curve_n"), vis_u_sum, n_hid_u, vis_u_rgs, "vis_ret", "hid_ret"):
            county_bad = True

        # 2. Per-metric returned denominators + R6-HIGH-1 n_vis==0 row-presence slack.
        unk_bkt = sib_buckets.get((yr, cfips, "unknown")) if sib_buckets is not None else None
        unk_ret = float(unk_bkt["vis_ret"]) if unk_bkt is not None else 0.0
        unk_cur = (
            float(unk_bkt["vis_cured"]) + float(unk_bkt["vis_swe"]) if unk_bkt is not None else 0.0
        )
        for m_name in RETURNED_DENOM_UNION_METRICS:
            all_m = {rg for rg, md in rgs_map.items() if m_name in md}
            vr = {
                rg
                for rg in all_m
                if not rgs_map[rg][m_name][0] and rgs_map[rg][m_name][1] is not None
            }
            f_dk = "arrival_curve_n" if m_name == "late_arrival_t3_t0_share" else "stage_4_returned"
            fv = _ff(f_dk)
            if vr:
                vd = sum(float(rgs_map[rg][m_name][1] or 0.0) for rg in vr)
                if _leaks(fv, vd, len(all_m) - len(vr), vr, "vis_ret", "hid_ret"):
                    county_bad = True
            elif all_m and fv is not None and fv > 0.0:
                if _needs_margin_slack(fv, len(all_m), k_min) or (
                    unk_ret > 0.0
                    and fv - unk_ret > 0.0
                    and _needs_margin_slack(fv - unk_ret, len(all_m), k_min)
                ):
                    county_bad = True

        # 2b. R6-HIGH-1: cure_completion_rate n_vis == 0 row-presence denominator slack.
        all_c = {rg for rg, md in rgs_map.items() if "cure_completion_rate" in md}
        vr_c = {
            rg
            for rg in all_c
            if not rgs_map[rg]["cure_completion_rate"][0]
            and rgs_map[rg]["cure_completion_rate"][1] is not None
        }
        if all_c and not vr_c:
            f_s5 = _ff("stage_5_flagged_defect")
            f_s6a = _ff("stage_6a_cured_accepted")
            f_s8 = _ff("stage_8_rejected_total")
            f_sig0, f_env0 = _ff("rej_signature_mismatch"), _ff("rej_envelope_objective")
            f_swe0 = (
                f_sig0 + f_env0 + (_ff("rej_signature_missing") or 0.0)
                if (f_sig0 is not None and f_env0 is not None)
                else None
            )
            cure_bounds: list[float] = []
            if f_s5 is not None and f_s5 > 0.0:
                cure_bounds.append(f_s5)
            if f_s6a is not None and f_swe0 is not None and (f_s6a + f_swe0) > 0.0:
                cure_bounds.append(f_s6a + f_swe0)
            if (
                f_s6a is not None
                and f_s6a > 0.0
                and ((f_s8 is not None and f_s8 == 0.0) or (f_swe0 is not None and f_swe0 == 0.0))
            ):
                cure_bounds.append(f_s6a)
            for b_val in cure_bounds:
                if _needs_margin_slack(b_val, len(all_c), k_min) or (
                    unk_cur > 0.0
                    and b_val - unk_cur > 0.0
                    and _needs_margin_slack(b_val - unk_cur, len(all_c), k_min)
                ):
                    county_bad = True
                    break

        # 3. Per-metric numerators (late, cured, sig_mm, env_obj).
        for m_name, f_col, vk, hk in (
            ("rej_postal_late_rate", "rej_postal_late", "vis_late", "hid_late"),
            ("cure_completion_rate", "stage_6a_cured_accepted", "vis_cured", "hid_cured"),
            ("rej_signature_mismatch_rate", "rej_signature_mismatch", None, None),
            ("rej_objective_envelope_rate", "rej_envelope_objective", None, None),
        ):
            all_m = {rg for rg, md in rgs_map.items() if m_name in md}
            vr = {
                rg
                for rg in all_m
                if not rgs_map[rg][m_name][0] and rgs_map[rg][m_name][2] is not None
            }
            if vr:
                vn = sum(float(rgs_map[rg][m_name][2] or 0.0) for rg in vr)
                if _leaks(_ff(f_col), vn, len(all_m) - len(vr), vr, vk, hk):
                    county_bad = True
                if m_name == "rej_objective_envelope_rate":
                    fe, fsm = _ff("rej_envelope_objective"), _ff("rej_signature_missing")
                    if (
                        fe is not None
                        and fsm is not None
                        and _leaks(fe + fsm, vn, len(all_m) - len(vr), vr)
                    ):
                        county_bad = True

        # 4. 2-way & 3-way returned - late complement (R4-MED-2).
        f_ret, f_late = _ff("stage_4_returned"), _ff("rej_postal_late")
        if f_ret is not None and f_late is not None and f_ret >= f_late:
            all_m = {rg for rg, md in rgs_map.items() if "rej_postal_late_rate" in md}
            vr = {
                rg
                for rg in all_m
                if not rgs_map[rg]["rej_postal_late_rate"][0]
                and rgs_map[rg]["rej_postal_late_rate"][1] is not None
                and rgs_map[rg]["rej_postal_late_rate"][2] is not None
            }
            if vr:
                vc = sum(
                    float(rgs_map[rg]["rej_postal_late_rate"][1] or 0.0)
                    - float(rgs_map[rg]["rej_postal_late_rate"][2] or 0.0)
                    for rg in vr
                )
                if _leaks(f_ret - f_late, vc, len(all_m) - len(vr), vr, "vis_cl", "hid_cl"):
                    county_bad = True

        # 5. 2-way & 3-way late_arrival_t3_t0_share vs funnel t2_t0 (R4-MED-2).
        f_arr, f_t0, f_t3 = (
            _ff("arrival_curve_n"),
            _ff("arrival_share_by_t0"),
            _ff("arrival_share_by_t3"),
        )
        if f_arr is not None and f_t0 is not None and f_t3 is not None:
            f_t2 = round((f_t0 - f_t3) * f_arr)
            all_m = {rg for rg, md in rgs_map.items() if "late_arrival_t3_t0_share" in md}
            vr = {
                rg
                for rg in all_m
                if not rgs_map[rg]["late_arrival_t3_t0_share"][0]
                and rgs_map[rg]["late_arrival_t3_t0_share"][2] is not None
            }
            if vr:
                vn = sum(float(rgs_map[rg]["late_arrival_t3_t0_share"][2] or 0.0) for rg in vr)
                if _leaks(float(f_t2), vn, len(all_m) - len(vr), vr, "vis_t2", "hid_t2"):
                    county_bad = True

        # 6. 2-way & 3-way effective SWE = sig+env else cure_d - cure_n (R4-HIGH-1).
        f_sig, f_env = _ff("rej_signature_mismatch"), _ff("rej_envelope_objective")
        if f_sig is not None and f_env is not None:
            f_swe = f_sig + f_env + (_ff("rej_signature_missing") or 0.0)
            swe_keys = {
                "rej_signature_mismatch_rate",
                "rej_objective_envelope_rate",
                "cure_completion_rate",
            }
            all_swe = {rg for rg, md in rgs_map.items() if any(k in md for k in swe_keys)}
            vr_swe, vis_swe_sum = set(), 0.0
            for rg in all_swe:
                md = rgs_map[rg]
                s_t = md.get("rej_signature_mismatch_rate")
                e_t = md.get("rej_objective_envelope_rate")
                c_t = md.get("cure_completion_rate")
                if (
                    s_t
                    and e_t
                    and not s_t[0]
                    and not e_t[0]
                    and s_t[2] is not None
                    and e_t[2] is not None
                ):
                    vr_swe.add(rg)
                    vis_swe_sum += s_t[2] + e_t[2]
                elif c_t and not c_t[0] and c_t[1] is not None and c_t[2] is not None:
                    vr_swe.add(rg)
                    vis_swe_sum += c_t[1] - c_t[2]
            if _leaks(f_swe, vis_swe_sum, len(all_swe) - len(vr_swe), vr_swe, "vis_swe", "hid_swe"):
                county_bad = True

        if county_bad:
            unsafe += 1

    if unsafe:
        if has_sib:
            return (
                False,
                "birdie_three_way_funnel_nc_race_disclosure",
                {"unsafe_three_way_counties": unsafe},
            )
        return (
            False,
            "birdie_funnel_county_total_disclosure",
            {"unsafe_funnel_counties": unsafe},
        )
    return True, "", {}


def check_birdie_sibling_nc_race(
    birdie_pf: pq.ParquetFile,
    nc_race_pf: pq.ParquetFile | None = None,
    *,
    funnel_pf: pq.ParquetFile | None = None,
    k_min: int = DEFAULT_K11_THRESHOLD,
) -> tuple[bool, str, dict[str, int]]:
    """Reject 2-way (birdie vs nc_race / funnel) and 3-way (funnel - birdie - nc_race) leaks."""
    b_cols = {name.casefold(): name for name in birdie_pf.schema_arrow.names}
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
    if not b_req.issubset(b_cols):
        return True, "", {}

    b_data = birdie_pf.read(columns=[b_cols[c] for c in b_req]).to_pydict()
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
        by_bkt[key][m] = (
            bool(b_data[b_cols["is_k11_suppressed"]][i]),
            _finite_float(b_data[b_cols["denominator_n"]][i]),
            _finite_float(b_data[b_cols["numerator_n"]][i]),
        )

    sib_buckets: dict[tuple[int, str, str], dict[str, float | int]] | None = None
    rollover_counties: set[tuple[int, str]] = set()
    if nc_race_pf is not None:
        loaded = _load_sibling_buckets(nc_race_pf)
        if loaded is not None:
            sib_buckets, rollover_counties = loaded
            unsafe = 0
            for key, metrics in by_bkt.items():
                sib = sib_buckets.get(key) or sib_buckets.get((key[0], key[1], "ALL_SUPPRESSED"))
                if sib is not None and _bucket_sibling_bad(metrics, sib, k_min):
                    unsafe += 1
            if unsafe:
                return (
                    False,
                    "birdie_sibling_nc_race_disclosure",
                    {"unsafe_cross_table_buckets": unsafe},
                )

    if funnel_pf is not None:
        return _check_birdie_vs_funnel(by_bkt, funnel_pf, sib_buckets, rollover_counties, k_min)
    return True, "", {}
