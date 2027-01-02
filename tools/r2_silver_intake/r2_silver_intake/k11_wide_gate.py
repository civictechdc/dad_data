"""Wide-format k>=11 disclosure checks with cross-table hourly closure. PyArrow only, no I/O."""

from __future__ import annotations

from collections.abc import Sequence
import math
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

DEFAULT_K11_THRESHOLD = 11
_JOIN_KEYS = ("county_fips_2022", "election_year", "voting_date", "bucket_hour_local")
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
_METADATA_SUFFIXES = (
    "_year _hour _month _day _fips _fips_2022 _fips_2020 _code _flag _id _local _buckets _locations"
).split()
_ORDERED_CHECKS = (
    ("invalid_flag", "wide_k11_invalid_flag_value"),
    ("invalid_count", "wide_k11_invalid_count"),
    ("small_count", "wide_k11_small_count_below_k11"),
    ("suppressed_total_non_null", "wide_k11_suppressed_non_null_count"),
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


def wide_k11_columns(schema_names: Sequence[str]) -> tuple[str, ...]:
    """Return all columns ending with ``_k11`` (case-insensitive) in schema order."""
    return tuple(name for name in schema_names if name.casefold().endswith("_k11"))


def has_wide_k11_columns(schema_names: Sequence[str]) -> bool:
    """True when a table uses wide ``*_k11`` demographic count columns."""
    return bool(wide_k11_columns(schema_names))


def _paired_count_columns(schema: pa.Schema, k11_cols: tuple[str, ...]) -> tuple[str, ...]:
    k11_set = {c.casefold() for c in k11_cols}
    suf = tuple(_METADATA_SUFFIXES)
    out = []
    for field in schema:
        cf, t = field.name.casefold(), field.type
        if cf in k11_set or not (
            pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_decimal(t)
        ):
            continue
        if cf in ("total_checkins", "after_7pm_checkins") or (
            cf not in _METADATA_COLS and not cf.endswith(suf)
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
    return (
        residual < float(k_min) - 1e-9
        or n_hidden <= 1
        or (residual - float(n_hidden - 1)) < float(k_min) - 1e-9
    )


def _load_hourly_published(
    hourly_pf: pq.ParquetFile,
) -> tuple[dict[tuple[Any, ...], tuple[float, float | None, int | None]] | None, str]:
    by_name = {name.casefold(): name for name in hourly_pf.schema_arrow.names}
    if not all(k in by_name for k in _JOIN_KEYS) or "total_checkins" not in by_name:
        return None, "missing_join_or_total_column"
    k_cols = [by_name[k] for k in _JOIN_KEYS]
    tot_c, aft_c = by_name["total_checkins"], by_name.get("after_7pm_checkins")
    bkt_c, sup_c = by_name.get("n_5min_buckets"), by_name.get("k_suppressed")
    cols = list(dict.fromkeys([*k_cols, tot_c, *(c for c in (aft_c, bkt_c, sup_c) if c)]))
    published: dict[tuple[Any, ...], tuple[float, float | None, int | None]] = {}
    for rg in range(hourly_pf.num_row_groups):
        data = hourly_pf.read_row_group(rg, columns=cols).to_pydict()
        for i in range(len(data[tot_c])):
            if sup_c is not None:
                if not isinstance(data[sup_c][i], bool):
                    return None, "invalid_hourly_k_suppressed"
                if data[sup_c][i]:
                    continue
            ok_t, h_tot = _parse_count(data[tot_c][i])
            if not ok_t:
                return None, "invalid_hourly_total"
            if h_tot is None:
                if sup_c is not None:
                    return None, "unsuppressed_hourly_null_total"
                continue
            ok_a, h_aft = _parse_count(data[aft_c][i]) if aft_c is not None else (True, None)
            if not ok_a:
                return None, "invalid_hourly_after7pm"
            h_bkt: int | None = None
            if bkt_c is not None and data[bkt_c][i] is not None:
                ok_b, bkt_num = _parse_count(data[bkt_c][i])
                if not ok_b or bkt_num is None:
                    return None, "invalid_hourly_bucket_count"
                h_bkt = int(bkt_num)
            key = tuple(data[c][i] for c in k_cols)
            if key in published:
                return None, "duplicate_hourly_key"
            published[key] = (h_tot, h_aft, h_bkt)
    return published, ""


def _check_hourly_closure(
    hourly_pf: pq.ParquetFile,
    groups: dict[tuple[Any, ...], list[float | int]],
    *,
    has_after7: bool,
    k_min: int,
) -> tuple[bool, str, str]:
    published, err = _load_hourly_published(hourly_pf)
    if published is None:
        return False, "wide_k11_unverifiable_hourly_join", f"detail={err}"
    tot_leaks = aft_leaks = 0
    for key, (h_tot, h_aft, h_bkt) in published.items():
        n_rows, sum_tot, n_hid_tot, sum_aft, n_hid_aft = groups.get(key, [0, 0.0, 0, 0.0, 0])
        n_drop = max(0, h_bkt - int(n_rows)) if h_bkt is not None else 0
        if _residual_leaks(h_tot - float(sum_tot), int(n_hid_tot) + n_drop, k_min, float(sum_tot)):
            tot_leaks += 1
        if has_after7 and h_aft is not None:
            rem_aft = h_aft - float(sum_aft)
            if (
                rem_aft < -1e-9
                or (
                    rem_aft > 1e-9
                    and _residual_leaks(rem_aft, int(n_hid_aft) + n_drop, k_min, float(sum_aft))
                )
                or (abs(rem_aft) <= 1e-9 and int(n_hid_aft) >= 1 and float(sum_aft) > 0.0)
            ):
                aft_leaks += 1
    if tot_leaks or aft_leaks:
        return (
            False,
            "wide_k11_hourly_subtraction_leak",
            f"total_hour_leaks={tot_leaks} after7pm_hour_leaks={aft_leaks}",
        )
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
    k_sup_c, tot_c = by_name.get("k_suppressed"), by_name.get("total_checkins")
    aft_c, aft_fc = by_name.get("after_7pm_checkins"), by_name.get("after_7pm_flag")
    for fc in (demo_fc, k_sup_c):
        if fc is not None and not pa.types.is_boolean(schema.field(fc).type):
            return False, "wide_k11_invalid_flag_type", f"column={fc}"
    if hourly_pf is not None and (not all(k in by_name for k in _JOIN_KEYS) or tot_c is None):
        return False, "wide_k11_unverifiable_hourly_join", "detail=missing_5min_join_column"
    join_cols = [by_name[k] for k in _JOIN_KEYS] if hourly_pf is not None else []
    needed = list(
        dict.fromkeys(
            [
                *k11_cols,
                *paired_cols,
                *join_cols,
                *(c for c in (demo_fc, k_sup_c, tot_c, aft_c, aft_fc) if c),
            ]
        )
    )
    if not needed:
        return True, "", ""

    counts: dict[str, int] = {k: 0 for k, _ in _ORDERED_CHECKS}
    groups: dict[tuple[Any, ...], list[float | int]] = {}
    has_after7 = hourly_pf is not None and aft_c is not None
    for rg in range(pf.num_row_groups):
        data = pf.read_row_group(rg, columns=needed).to_pydict()
        for i in range(len(data[needed[0]])):
            if any(
                fc is not None and not isinstance(data[fc][i], bool) for fc in (demo_fc, k_sup_c)
            ):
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
            if k_sup_c and data[k_sup_c][i] and (tot is not None or aft is not None or any_demo):
                counts["suppressed_total_non_null"] += 1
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
                            sum(1 for v in vals if v >= float(k_min) - 1e-9) < 2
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
                acc = groups.setdefault(tuple(data[c][i] for c in join_cols), [0, 0.0, 0, 0.0, 0])
                acc[0] += 1
                acc[1 if tot is not None else 2] += tot if tot is not None else 1
                if has_after7:
                    if aft is not None:
                        acc[3] += aft
                    elif aft_fc is None or bool(data[aft_fc][i]):
                        acc[4] += 1

    hits = [(k, r) for k, r in _ORDERED_CHECKS if counts[k]]
    if hits:
        return False, hits[0][1], " ".join(f"{k}={counts[k]}" for k, _ in hits)
    if hourly_pf is not None:
        return _check_hourly_closure(hourly_pf, groups, has_after7=has_after7, k_min=k_min)
    return True, "", ""
