"""Wide-format k>=11 disclosure checks with cross-table hourly closure. PyArrow only, no I/O."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

DEFAULT_K11_THRESHOLD = 11
_JOIN_KEYS = ("county_fips_2022", "election_year", "voting_date", "bucket_hour_local")
_TOTAL_CANDIDATES = (
    "total_checkins",
    "total_voters",
    "total_ballots",
    "total_count",
    "total",
    "denominator_n",
    "voters",
)
_DEMO_FLAGS = (
    "demographic_suppressed_flag",
    "demographic_suppressed",
    "is_k11_suppressed",
    "is_suppressed",
)
_METADATA_COLS = frozenset(
    "county_fips_2022 county_fips_2020 county_fips state_fips fips geo_id geoid state_abbr state "
    "county_code county_name polling_location voting_date election_date bucket_5min_local "
    "bucket_hour_local hour election_year year suppression_kind k_suppressed after_7pm_flag "
    "n_polling_locations n_5min_buckets".split()
) | frozenset(_DEMO_FLAGS)
_METADATA_SUFFIXES = tuple(
    (
        "_year _hour _month _day _fips _fips_2022 _fips_2020 "
        "_code _flag _id _local _buckets _locations"
    ).split()
)
_ORDERED_CHECKS = (
    ("invalid_flag", "wide_k11_invalid_flag_value"),
    ("invalid_count", "wide_k11_invalid_count"),
    ("small_count", "wide_k11_small_count_below_k11"),
    ("suppressed_total_non_null", "wide_k11_suppressed_non_null_count"),
    ("unsuppressed_null_total", "wide_k11_unsuppressed_null_total"),
    ("hidden_total_leak", "wide_k11_hidden_total_leak"),
    ("after7_inconsistent", "wide_k11_after7pm_inconsistent"),
    ("small_after7_complement", "wide_k11_small_after7pm_complement"),
    ("suppressed_demo_non_null", "wide_k11_suppressed_non_null_demographic"),
    ("incomplete_demo", "wide_k11_incomplete_demographic_split"),
    ("demo_without_total", "wide_k11_demo_without_total"),
    ("single_group_demo", "wide_k11_single_group_disclosure"),
    ("demo_exceeds_total", "wide_k11_demo_exceeds_total"),
    ("small_demo_residual", "wide_k11_small_demo_residual"),
    ("small_demo_complement", "wide_k11_small_demo_complement"),
)
HourlyPublished = dict[tuple[Any, ...], tuple[float, float | None, int | None]]


@dataclass(frozen=True)
class HourlyState:
    """Validated hourly state for cross-table total, after-7pm, and demographic closure."""

    published: HourlyPublished
    suppressed: set[tuple[Any, ...]]
    cy_totals: dict[tuple[Any, Any], float]
    demo_cols: tuple[str, ...]
    demo_published: dict[tuple[Any, ...], dict[str, float]]
    demo_suppressed: set[tuple[Any, ...]]
    demo_suppressed_cols: set[tuple[tuple[Any, ...], str]]
    small_after7_complement: set[tuple[Any, ...]]


def wide_k11_columns(schema_names: Sequence[str]) -> tuple[str, ...]:
    """Return all columns ending with ``_k11`` (case-insensitive) in schema order."""
    return tuple(name for name in schema_names if name.casefold().endswith("_k11"))


def has_wide_k11_columns(schema_names: Sequence[str]) -> bool:
    """True when a table uses wide ``*_k11`` demographic count columns."""
    return bool(wide_k11_columns(schema_names))


def _resolve_total_column(by_name: dict[str, str]) -> str | None:
    return next((by_name[c] for c in _TOTAL_CANDIDATES if c in by_name), None)


def _paired_count_columns(schema: pa.Schema, k11_cols: tuple[str, ...]) -> tuple[str, ...]:
    k11_set = {c.casefold() for c in k11_cols}
    out = []
    for field in schema:
        cf, t = field.name.casefold(), field.type
        is_num = pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_decimal(t)
        if cf in k11_set or not is_num:
            continue
        if (
            cf in _TOTAL_CANDIDATES
            or cf == "after_7pm_checkins"
            or (cf not in _METADATA_COLS and not cf.endswith(_METADATA_SUFFIXES))
        ):
            out.append(field.name)
    return tuple(out)


def _parse_count(val: Any) -> tuple[bool, float | None]:
    if val is None:
        return True, None
    if isinstance(val, bool):
        return False, None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return False, None
    return (False, None) if (not math.isfinite(num) or num < 0.0) else (True, num)


def _is_small(val: float | None, k_min: int) -> bool:
    return val is not None and 0.0 < val < float(k_min) - 1e-9


def _residual_leaks(residual: float, n_hidden: int, k_min: int, vis_sum: float) -> bool:
    if residual < -1e-9:
        return True
    if residual <= 1e-9:
        return n_hidden >= 1 and vis_sum > 0.0
    if residual < float(k_min) - 1e-9 or n_hidden <= 1:
        return True
    return (residual - float(n_hidden - 1)) <= float(k_min) + 1e-9


def _county_year_leaks(rem_cy: float, n_rem_sup: int, vis_cy: float, k_min: int) -> bool:
    return (
        rem_cy < -1e-9
        or (abs(rem_cy) <= 1e-9 and n_rem_sup >= 1 and vis_cy > 0.0)
        or (
            rem_cy > 1e-9
            and (
                rem_cy < float(k_min) - 1e-9
                or n_rem_sup == 0
                or n_rem_sup == 1
                or (n_rem_sup >= 2 and (rem_cy - float(n_rem_sup - 1)) <= float(k_min) + 1e-9)
            )
        )
    )


def _no_bucket_residual_leaks(residual: float, n_hid: int, k_min: int, vis_sum: float) -> bool:
    if n_hid > 0:
        return _residual_leaks(residual, n_hid, k_min, vis_sum)
    if residual < -1e-9:
        return True
    if abs(residual) <= 1e-9:
        return False
    return residual < float(k_min) - 1e-9


def _load_hourly_state(hourly_pf: pq.ParquetFile, k_min: int) -> tuple[HourlyState | None, str]:
    schema = hourly_pf.schema_arrow
    by_name = {name.casefold(): name for name in schema.names}
    tot_c = _resolve_total_column(by_name)
    if not all(k in by_name for k in _JOIN_KEYS) or tot_c is None:
        return None, "missing_join_or_total_column"
    k_cols = [by_name[k] for k in _JOIN_KEYS]
    aft_c, bkt_c = by_name.get("after_7pm_checkins"), by_name.get("n_5min_buckets")
    sup_c, cy_c = by_name.get("k_suppressed"), by_name.get("sqlite_county_year_total")
    h_demo_cols = wide_k11_columns(schema.names)
    h_demo_fc = next((by_name[c] for c in _DEMO_FLAGS if c in by_name), None)
    if h_demo_fc is not None and not pa.types.is_boolean(schema.field(h_demo_fc).type):
        return None, "invalid_hourly_demographic_flag_type"
    cols = list(
        dict.fromkeys(
            [
                *k_cols,
                tot_c,
                *(c for c in (aft_c, bkt_c, sup_c, cy_c, h_demo_fc) if c),
                *h_demo_cols,
            ]
        )
    )
    published: HourlyPublished = {}
    suppressed: set[tuple[Any, ...]] = set()
    cy_totals: dict[tuple[Any, Any], float] = {}
    demo_published: dict[tuple[Any, ...], dict[str, float]] = {}
    demo_suppressed: set[tuple[Any, ...]] = set()
    demo_suppressed_cols: set[tuple[tuple[Any, ...], str]] = set()
    small_after7_complement: set[tuple[Any, ...]] = set()
    seen_keys: set[tuple[Any, ...]] = set()
    for rg in range(hourly_pf.num_row_groups):
        data = hourly_pf.read_row_group(rg, columns=cols).to_pydict()
        for i in range(len(data[tot_c])):
            key = tuple(data[c][i] for c in k_cols)
            if key in seen_keys:
                return None, "duplicate_hourly_key"
            seen_keys.add(key)
            if cy_c is not None and data[cy_c][i] is not None:
                ok_cy, cy_num = _parse_count(data[cy_c][i])
                if not ok_cy or cy_num is None:
                    return None, "invalid_hourly_county_year_total"
                cy_key = (key[0], key[1])
                if cy_key in cy_totals and abs(cy_totals[cy_key] - cy_num) > 1e-9:
                    return None, "conflicting_hourly_county_year_total"
                cy_totals[cy_key] = cy_num
            if h_demo_fc is not None and not isinstance(data[h_demo_fc][i], bool):
                return None, "invalid_hourly_demographic_flag"
            if sup_c is not None:
                if not isinstance(data[sup_c][i], bool):
                    return None, "invalid_hourly_k_suppressed"
                if data[sup_c][i]:
                    if any(
                        data[c][i] is not None for c in (tot_c, *(x for x in (aft_c, bkt_c) if x))
                    ):
                        return None, "suppressed_hourly_non_null_count"
                    if any(data[c][i] is not None for c in h_demo_cols):
                        return None, "suppressed_hourly_non_null_demographic"
                    suppressed.add(key)
                    if h_demo_cols:
                        demo_suppressed.add(key)
                    continue
            ok_t, h_tot = _parse_count(data[tot_c][i])
            if not ok_t:
                return None, "invalid_hourly_total"
            if h_tot is None:
                if sup_c is not None:
                    return None, "unsuppressed_hourly_null_total"
                if any(data[c][i] is not None for c in h_demo_cols):
                    return None, "suppressed_hourly_non_null_demographic"
                if h_demo_cols:
                    demo_suppressed.add(key)
                continue
            if _is_small(h_tot, k_min):
                return None, "unsuppressed_hourly_small_total"
            ok_a, h_aft = _parse_count(data[aft_c][i]) if aft_c is not None else (True, None)
            if not ok_a:
                return None, "invalid_hourly_after7pm"
            if aft_c is not None and h_aft is None:
                return None, "unsuppressed_hourly_null_after7pm"
            if _is_small(h_aft, k_min):
                return None, "unsuppressed_hourly_small_after7pm"
            if h_aft is not None:
                if h_aft > h_tot + 1e-9:
                    return None, "invalid_hourly_after7pm_exceeds_total"
                if _is_small(h_tot - h_aft, k_min):
                    small_after7_complement.add(key)
            h_bkt: int | None = None
            if bkt_c is not None and data[bkt_c][i] is not None:
                ok_b, bkt_num = _parse_count(data[bkt_c][i])
                if not ok_b or bkt_num is None:
                    return None, "invalid_hourly_bucket_count"
                h_bkt = int(bkt_num)
            published[key] = (h_tot, h_aft, h_bkt)
            if h_demo_cols:
                if h_demo_fc is not None and data[h_demo_fc][i]:
                    if any(data[c][i] is not None for c in h_demo_cols):
                        return None, "suppressed_hourly_non_null_demographic"
                    demo_suppressed.add(key)
                else:
                    row_demos: dict[str, float] = {}
                    for dcol in h_demo_cols:
                        ok_d, dval = _parse_count(data[dcol][i])
                        if not ok_d:
                            return None, "invalid_hourly_demographic"
                        if dval is None:
                            if h_demo_fc is not None:
                                return None, "unsuppressed_hourly_null_demographic"
                            demo_suppressed_cols.add((key, dcol.casefold()))
                            continue
                        if _is_small(dval, k_min):
                            return None, "unsuppressed_hourly_small_demographic"
                        row_demos[dcol.casefold()] = dval
                    if row_demos:
                        demo_published[key] = row_demos
    return (
        HourlyState(
            published=published,
            suppressed=suppressed,
            cy_totals=cy_totals,
            demo_cols=tuple(c.casefold() for c in h_demo_cols),
            demo_published=demo_published,
            demo_suppressed=demo_suppressed,
            demo_suppressed_cols=demo_suppressed_cols,
            small_after7_complement=small_after7_complement,
        ),
        "",
    )


def _check_hourly_closure(
    hourly_pf: pq.ParquetFile,
    groups: dict[tuple[Any, ...], list[float | int]],
    demo_groups: dict[tuple[Any, ...], dict[str, list[float | int]]],
    shared_demo_cf: tuple[str, ...],
    *,
    has_after7: bool,
    k_min: int,
) -> tuple[bool, str, str]:
    state, err = _load_hourly_state(hourly_pf, k_min)
    if state is None:
        return False, "wide_k11_unverifiable_hourly_join", f"detail={err}"
    published, suppressed, cy_totals = state.published, state.suppressed, state.cy_totals
    tot_leaks = aft_leaks = sup_unmask = cy_leaks = demo_leaks = demo_sup_unmask = 0
    for key, (h_tot, h_aft, h_bkt) in published.items():
        n_rows, sum_tot, n_hid_tot, sum_aft, n_hid_aft, _ = groups.get(key, [0, 0.0, 0, 0.0, 0, 0])
        rem_tot = h_tot - float(sum_tot)
        n_drop = max(0, h_bkt - int(n_rows)) if h_bkt is not None else 0
        if h_bkt is None:
            if _no_bucket_residual_leaks(rem_tot, int(n_hid_tot), k_min, float(sum_tot)):
                tot_leaks += 1
        elif _residual_leaks(rem_tot, int(n_hid_tot) + n_drop, k_min, float(sum_tot)):
            tot_leaks += 1
        if has_after7 and h_aft is not None:
            rem_aft = h_aft - float(sum_aft)
            if h_bkt is None:
                if _no_bucket_residual_leaks(rem_aft, int(n_hid_aft), k_min, float(sum_aft)):
                    aft_leaks += 1
            elif (
                rem_aft < -1e-9
                or (
                    rem_aft > 1e-9
                    and _residual_leaks(rem_aft, int(n_hid_aft) + n_drop, k_min, float(sum_aft))
                )
                or (abs(rem_aft) <= 1e-9 and int(n_hid_aft) >= 1 and float(sum_aft) > 0.0)
            ):
                aft_leaks += 1
        if shared_demo_cf and key in state.demo_published:
            h_demos = state.demo_published[key]
            g_demos = demo_groups.get(key, {})
            for dcol_cf in shared_demo_cf:
                if dcol_cf not in h_demos:
                    continue
                pub_d, n_hid_d, _ = g_demos.get(dcol_cf, [0.0, 0, 0])
                rem_d = h_demos[dcol_cf] - float(pub_d)
                leaks_d = (
                    _no_bucket_residual_leaks(rem_d, int(n_hid_d), k_min, float(pub_d))
                    if h_bkt is None
                    else _residual_leaks(rem_d, int(n_hid_d) + n_drop, k_min, float(pub_d))
                )
                if leaks_d:
                    demo_leaks += 1

    for key in suppressed:
        acc = groups.get(key)
        if acc is not None and (int(acc[5]) > 0 or float(acc[1]) > 0.0 or float(acc[3]) > 0.0):
            sup_unmask += 1
    if shared_demo_cf:
        for key in state.demo_suppressed:
            g_demos = demo_groups.get(key, {})
            if any(int(g_demos.get(dc, [0.0, 0, 0])[2]) > 0 for dc in shared_demo_cf):
                demo_sup_unmask += 1
        for key, dcol_cf in state.demo_suppressed_cols:
            if dcol_cf in shared_demo_cf:
                if int(demo_groups.get(key, {}).get(dcol_cf, [0.0, 0, 0])[2]) > 0:
                    demo_sup_unmask += 1

    for cy_key, h_cy in cy_totals.items():
        sum_hr = sum(ht for k, (ht, _, _) in published.items() if (k[0], k[1]) == cy_key)
        sup_in_cy = [k for k in suppressed if (k[0], k[1]) == cy_key]
        unmasked_keys = [
            k
            for k in sup_in_cy
            if k in groups and (int(groups[k][5]) > 0 or float(groups[k][1]) > 0.0)
        ]
        sum_5m_sup = sum(float(groups[k][1]) for k in unmasked_keys)
        n_rem_sup = len(sup_in_cy) - len(unmasked_keys)
        vis_cy = sum_hr + sum_5m_sup
        if _county_year_leaks(h_cy - vis_cy, n_rem_sup, vis_cy, k_min):
            cy_leaks += 1

    aft_comp_leaks = len(state.small_after7_complement)
    if (
        tot_leaks
        or aft_leaks
        or sup_unmask
        or cy_leaks
        or demo_leaks
        or demo_sup_unmask
        or aft_comp_leaks
    ):
        parts = [f"total_hour_leaks={tot_leaks}", f"after7pm_hour_leaks={aft_leaks}"]
        if aft_comp_leaks:
            parts.append(f"hourly_after7pm_complement_leaks={aft_comp_leaks}")
        if sup_unmask:
            parts.append(f"suppressed_hour_unmasking={sup_unmask}")
        if cy_leaks:
            parts.append(f"county_year_leaks={cy_leaks}")
        if demo_sup_unmask:
            parts.append(f"suppressed_demo_hour_unmasking={demo_sup_unmask}")
        if demo_leaks:
            parts.append(f"demo_hour_leaks={demo_leaks}")
        return False, "wide_k11_hourly_subtraction_leak", " ".join(parts)
    return True, "", ""


def check_wide_k11_disclosure(
    pf: pq.ParquetFile,
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
    hourly_pf: pq.ParquetFile | None = None,
    require_wide_columns: bool = False,
) -> tuple[bool, str, str]:
    """Enforce k>=11 cell, attribute, complement, and optional county-hour closure invariants."""
    schema = pf.schema_arrow
    by_name = {name.casefold(): name for name in schema.names}
    k11_cols = wide_k11_columns(schema.names)
    if require_wide_columns and not k11_cols:
        return False, "wide_k11_missing_columns", "k11_columns=0"
    paired_cols = _paired_count_columns(schema, k11_cols)
    demo_fc = next((by_name[c] for c in _DEMO_FLAGS if c in by_name), None)
    k_sup_c, tot_c = by_name.get("k_suppressed"), _resolve_total_column(by_name)
    aft_c, aft_fc = by_name.get("after_7pm_checkins"), by_name.get("after_7pm_flag")
    cy_c = by_name.get("sqlite_county_year_total") if hourly_pf is None else None
    cy_key_cols: list[str] = []
    if cy_c is not None:
        if tot_c is None or not all(k in by_name for k in ("county_fips_2022", "election_year")):
            return (
                False,
                "wide_k11_unverifiable_county_year_total",
                "detail=missing_county_year_column",
            )
        cy_key_cols = [by_name["county_fips_2022"], by_name["election_year"]]
    for fc in (demo_fc, k_sup_c):
        if fc is not None and not pa.types.is_boolean(schema.field(fc).type):
            return False, "wide_k11_invalid_flag_type", f"column={fc}"
    if hourly_pf is not None and (not all(k in by_name for k in _JOIN_KEYS) or tot_c is None):
        return False, "wide_k11_unverifiable_hourly_join", "detail=missing_5min_join_column"
    j_cols = [by_name[k] for k in _JOIN_KEYS] if hourly_pf is not None else []
    needed = list(
        dict.fromkeys(
            [
                *k11_cols,
                *paired_cols,
                *j_cols,
                *cy_key_cols,
                *(c for c in (demo_fc, k_sup_c, tot_c, aft_c, aft_fc, cy_c) if c),
            ]
        )
    )
    if not needed:
        return True, "", ""
    counts: dict[str, int] = {k: 0 for k, _ in _ORDERED_CHECKS}
    groups: dict[tuple[Any, ...], list[float | int]] = {}
    demo_groups: dict[tuple[Any, ...], dict[str, list[float | int]]] = {}
    standalone_cy_totals: dict[tuple[Any, Any], float] = {}
    standalone_cy_acc: dict[tuple[Any, Any], list[float | int]] = {}
    shared_demo_pairs: tuple[tuple[str, str], ...] = ()
    if hourly_pf is not None:
        h_k11_cf = {c.casefold() for c in wide_k11_columns(hourly_pf.schema_arrow.names)}
        shared_demo_pairs = tuple((c, c.casefold()) for c in k11_cols if c.casefold() in h_k11_cf)
    shared_demo_cf = tuple(cf for _, cf in shared_demo_pairs)
    has_after7 = hourly_pf is not None and aft_c is not None
    for rg in range(pf.num_row_groups):
        data = pf.read_row_group(rg, columns=needed).to_pydict()
        for i in range(len(data[needed[0]])):
            if any(fc and not isinstance(data[fc][i], bool) for fc in (demo_fc, k_sup_c)):
                counts["invalid_flag"] += 1
                continue
            bad = False
            for col in (*k11_cols, *paired_cols):
                ok_num, num = _parse_count(data[col][i])
                if not ok_num:
                    counts["invalid_count"] += 1
                    bad = True
                elif _is_small(num, k_min):
                    counts["small_count"] += 1
            if bad:
                continue
            tot = float(data[tot_c][i]) if (tot_c and data[tot_c][i] is not None) else None
            aft = float(data[aft_c][i]) if (aft_c and data[aft_c][i] is not None) else None
            demo_vals = [float(data[c][i]) if data[c][i] is not None else None for c in k11_cols]
            any_demo = any(v is not None for v in demo_vals)
            if k_sup_c:
                if data[k_sup_c][i] and (tot is not None or aft is not None or any_demo):
                    counts["suppressed_total_non_null"] += 1
                elif not data[k_sup_c][i] and tot_c and tot is None:
                    counts["unsuppressed_null_total"] += 1
            if tot_c and tot is None and (aft is not None or any_demo):
                counts["hidden_total_leak"] += 1
            if tot is not None and aft_c:
                if aft is None or aft > tot + 1e-9:
                    counts["after7_inconsistent"] += 1
                elif _is_small(tot - aft, k_min):
                    counts["small_after7_complement"] += 1
            if k11_cols:
                if demo_fc and data[demo_fc][i] and any_demo:
                    counts["suppressed_demo_non_null"] += 1
                elif (demo_fc and not data[demo_fc][i]) or any_demo:
                    if any(v is None for v in demo_vals):
                        counts["incomplete_demo"] += 1
                    elif tot_c and tot is None:
                        counts["demo_without_total"] += 1
                    else:
                        vals = [v for v in demo_vals if v is not None]
                        counts["single_group_demo"] += int(
                            sum(v >= float(k_min) - 1e-9 for v in vals) < 2
                        )
                        if tot is not None:
                            dsum = sum(vals)
                            counts["demo_exceeds_total"] += int(dsum > tot + 1e-9)
                            counts["small_demo_residual"] += int(
                                dsum <= tot + 1e-9 and _is_small(tot - dsum, k_min)
                            )
                            counts["small_demo_complement"] += int(
                                any(_is_small(tot - v, k_min) for v in vals)
                            )
            if hourly_pf is not None:
                key = tuple(data[c][i] for c in j_cols)
                acc = groups.setdefault(key, [0, 0.0, 0, 0.0, 0, 0])
                acc[0] += 1
                if tot is not None:
                    acc[1], acc[5] = acc[1] + tot, acc[5] + 1
                else:
                    acc[2] += 1
                if has_after7:
                    if aft is not None:
                        acc[3] += aft
                    elif aft_fc is None or bool(data[aft_fc][i]):
                        acc[4] += 1
                if shared_demo_pairs:
                    g_d = demo_groups.setdefault(key, {})
                    for col, cf in shared_demo_pairs:
                        d_acc = g_d.setdefault(cf, [0.0, 0, 0])
                        dv = data[col][i]
                        if dv is not None:
                            d_acc[0] = float(d_acc[0]) + float(dv)
                            d_acc[2] = int(d_acc[2]) + 1
                        else:
                            d_acc[1] = int(d_acc[1]) + 1
            elif cy_c is not None:
                cy_key = (data[cy_key_cols[0]][i], data[cy_key_cols[1]][i])
                if data[cy_c][i] is not None:
                    ok_cy, cy_num = _parse_count(data[cy_c][i])
                    if not ok_cy or cy_num is None:
                        return (
                            False,
                            "wide_k11_unverifiable_county_year_total",
                            "detail=invalid_county_year_total",
                        )
                    if (
                        cy_key in standalone_cy_totals
                        and abs(standalone_cy_totals[cy_key] - cy_num) > 1e-9
                    ):
                        return (
                            False,
                            "wide_k11_unverifiable_county_year_total",
                            "detail=conflicting_county_year_total",
                        )
                    standalone_cy_totals[cy_key] = cy_num
                cy_acc = standalone_cy_acc.setdefault(cy_key, [0.0, 0])
                is_sup_row = bool(k_sup_c and data[k_sup_c][i]) or tot is None
                if is_sup_row:
                    cy_acc[1] = int(cy_acc[1]) + 1
                elif tot is not None:
                    cy_acc[0] = float(cy_acc[0]) + tot

    hits = [(k, r) for k, r in _ORDERED_CHECKS if counts[k]]
    if hits:
        return False, hits[0][1], " ".join(f"{k}={counts[k]}" for k, _ in hits)
    if hourly_pf is not None:
        return _check_hourly_closure(
            hourly_pf,
            groups,
            demo_groups,
            shared_demo_cf,
            has_after7=has_after7,
            k_min=k_min,
        )
    if standalone_cy_totals:
        cy_leaks = 0
        for cy_key, h_cy in standalone_cy_totals.items():
            vis_cy, n_sup = standalone_cy_acc.get(cy_key, [0.0, 0])
            if _county_year_leaks(h_cy - float(vis_cy), int(n_sup), float(vis_cy), k_min):
                cy_leaks += 1
        if cy_leaks:
            return (
                False,
                "wide_k11_hourly_subtraction_leak",
                f"county_year_leaks={cy_leaks}",
            )
    return True, "", ""
