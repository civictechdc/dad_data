"""Sanitize FL EViD 5-minute check-ins with k>=11 and county-hour complementary closure."""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Sequence
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.k11_wide_gate import (
    DEFAULT_K11_THRESHOLD,
    HourlyState,
    _load_hourly_state,
    _no_bucket_residual_leaks,
    _residual_leaks,
    check_wide_k11_disclosure,
)

EXPECTED_COLUMNS: tuple[str, ...] = tuple(
    "county_fips_2022 state_abbr county_code county_name election_year voting_date "
    "polling_location bucket_5min_local bucket_hour_local after_7pm_flag total_checkins "
    "after_7pm_checkins white_checkins_k11 black_checkins_k11 hispanic_checkins_k11 "
    "asian_other_unknown_checkins_k11 demographic_suppressed_flag".split()
)
DEMO_COLS = EXPECTED_COLUMNS[12:16]
JOIN_KEYS = ("county_fips_2022", "election_year", "voting_date", "bucket_hour_local")
_HOURLY_ERRORS = {
    "duplicate_hourly_key": "duplicate hourly county-date-hour key",
    "unsuppressed_hourly_small_total": "unsuppressed hourly total_checkins below k_min",
    "unsuppressed_hourly_small_after7pm": "unsuppressed hourly after_7pm_checkins below k_min",
}


def _file_sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _row_mask_stats(
    n_rows: int,
    tot_c: list[Any],
    aft_c: list[Any],
    demo_fc: list[Any],
    demo_data: list[list[Any]],
    k_min: int,
) -> tuple[int, int, int, int]:
    return (
        sum(1 for v in tot_c if v is not None and 0 < v < k_min),
        sum(1 for v in aft_c if v is not None and 0 < v < k_min),
        sum(f is False for f in demo_fc),
        sum(
            demo_fc[i] is False and sum((c[i] or 0) >= k_min for c in demo_data) < 2
            for i in range(n_rows)
        ),
    )


def _demo_row_safe(flag: bool | None, vals: list[int | None], total: int, k_min: int) -> bool:
    if flag is not False or any(v is None or isinstance(v, bool) or v < 0 for v in vals):
        return False
    ints = [int(v) for v in vals if v is not None]
    if any(0 < v < k_min for v in ints) or sum(v >= k_min for v in ints) < 2:
        return False
    dsum = sum(ints)
    return (
        dsum <= total
        and not (0 < total - dsum < k_min)
        and all(total - v == 0 or total - v >= k_min for v in ints)
    )


def _load_hourly_checked(hourly_parquet: Path, k_min: int) -> HourlyState:
    with pq.ParquetFile(hourly_parquet) as hpf:
        state, err = _load_hourly_state(hpf, k_min)
    if state is None:
        raise ValueError(_HOURLY_ERRORS.get(err, err.replace("_", " ")))
    return state


def _close_group(idxs: list[int], hidden: set[int], data: dict[str, list[Any]], k_min: int) -> int:
    """Suppress smallest remaining rows in one county-date-hour until residual slack holds."""

    def _need(res: int, n_hid: int) -> bool:
        return n_hid > 0 and (n_hid == 1 or res < k_min or res - (n_hid - 1) <= k_min)

    tot_c, aft_c, flag_c = (
        data["total_checkins"],
        data["after_7pm_checkins"],
        data["after_7pm_flag"],
    )
    loc_c, bkt_c = data["polling_location"], data["bucket_5min_local"]
    key_fn = lambda i: (int(tot_c[i] or 0), str(loc_c[i] or ""), str(bkt_c[i] or ""))  # noqa: E731
    rem_tot = sum(int(tot_c[i] or 0) for i in hidden)
    n_tot, n_aft = len(hidden), sum(1 for i in hidden if flag_c[i])
    rem_aft = sum(int(aft_c[i] or 0) for i in hidden if flag_c[i])
    c_aft = sorted((i for i in idxs if i not in hidden and flag_c[i]), key=key_fn)
    c_day = sorted((i for i in idxs if i not in hidden and not flag_c[i]), key=key_fn)
    used_aft, used_day = set(), set()
    p_aft = p_day = added = 0
    while True:
        while p_aft < len(c_aft) and c_aft[p_aft] in used_aft:
            p_aft += 1
        while p_day < len(c_day) and c_day[p_day] in used_day:
            p_day += 1
        if _need(rem_aft, n_aft) and p_aft < len(c_aft):
            pick = c_aft[p_aft]
            used_aft.add(pick)
            rem_aft, n_aft = rem_aft + int(aft_c[pick] or 0), n_aft + 1
        elif _need(rem_tot, n_tot) and (p_aft < len(c_aft) or p_day < len(c_day)):
            ba = c_aft[p_aft] if p_aft < len(c_aft) else None
            bd = c_day[p_day] if p_day < len(c_day) else None
            if bd is None or (ba is not None and key_fn(ba) < key_fn(bd)):
                pick = ba  # type: ignore[assignment]
                used_aft.add(pick)
                rem_aft, n_aft = rem_aft + int(aft_c[pick] or 0), n_aft + 1
            else:
                pick = bd
                used_day.add(pick)
        else:
            break
        hidden.add(pick)
        rem_tot, n_tot, added = rem_tot + int(tot_c[pick] or 0), n_tot + 1, added + 1
    return added


def _close_demo_group(
    idxs: list[int],
    hidden: set[int],
    demo_open: set[int],
    h_demos: dict[str, float],
    h_bkt: int | None,
    data: dict[str, list[Any]],
    k_min: int,
    *,
    dropped: bool,
) -> int:
    """Suppress smallest demo-open rows in one county-date-hour until demo residuals hold."""
    shared = [c for c in DEMO_COLS if c.casefold() in h_demos]
    if not shared or not demo_open:
        return 0
    loc_c, bkt_c = data["polling_location"], data["bucket_5min_local"]
    denom_rows = sum(i not in hidden for i in idxs) if dropped else len(idxs)
    n_drop = max(0, h_bkt - denom_rows) if h_bkt is not None else 0
    ordered = sorted(
        demo_open,
        key=lambda i: (
            sum(int(data[c][i] or 0) for c in DEMO_COLS),
            str(loc_c[i] or ""),
            str(bkt_c[i] or ""),
        ),
    )
    removed = 0
    pos = 0
    while demo_open:
        leaking = False
        n_hid_d = denom_rows - len(demo_open)
        for col in shared:
            pub_d = float(sum(int(data[col][i] or 0) for i in demo_open))
            rem_d = h_demos[col.casefold()] - pub_d
            if (
                _no_bucket_residual_leaks(rem_d, n_hid_d, k_min, pub_d)
                if h_bkt is None
                else _residual_leaks(rem_d, n_hid_d + n_drop, k_min, pub_d)
            ):
                leaking = True
                break
        if not leaking:
            break
        while pos < len(ordered) and ordered[pos] not in demo_open:
            pos += 1
        if pos >= len(ordered):
            break
        demo_open.remove(ordered[pos])
        pos += 1
        removed += 1
    return removed


def _audit_hourly(
    by_group: dict[tuple[Any, ...], list[int]],
    hidden: set[int],
    demo_kept: set[int],
    hourly_state: HourlyState,
    data: dict[str, list[Any]],
    k_min: int,
    *,
    dropped: bool,
) -> tuple[int, int, int, int, int, int, int, int, int]:
    """Return total, after-7pm, county-year, and demo leak/pigeonhole summary counts."""
    published = hourly_state.published
    suppressed = hourly_state.suppressed
    cy_totals = hourly_state.cy_totals
    tot_c, aft_c, flag_c = (
        data["total_checkins"],
        data["after_7pm_checkins"],
        data["after_7pm_flag"],
    )
    partial = tot_ph = aft_ph = ph_rows = sup_unmask = cy_leaks = 0
    demo_partial = demo_ph = demo_sup_unmask = 0
    for key, (h_tot, h_aft, h_bkt) in published.items():
        idxs = by_group.get(key, [])
        pub_tot = float(sum(int(tot_c[i] or 0) for i in idxs if i not in hidden))
        pub_rows = sum(i not in hidden for i in idxs)
        n_drop = max(0, h_bkt - (pub_rows if dropped else len(idxs))) if h_bkt is not None else 0
        hid_tot = 0 if dropped else sum(i in hidden for i in idxs)
        rem_tot = h_tot - pub_tot
        bad_tot = (
            _no_bucket_residual_leaks(rem_tot, hid_tot, k_min, pub_tot)
            if h_bkt is None
            else _residual_leaks(rem_tot, hid_tot + n_drop, k_min, pub_tot)
        )
        bad_aft, pub_aft, rem_aft = False, 0.0, 0.0
        if h_aft is not None:
            pub_aft = float(sum(int(aft_c[i] or 0) for i in idxs if i not in hidden))
            hid_aft = 0 if dropped else sum(i in hidden and bool(flag_c[i]) for i in idxs)
            rem_aft = h_aft - pub_aft
            bad_aft = (
                _no_bucket_residual_leaks(rem_aft, hid_aft, k_min, pub_aft)
                if h_bkt is None
                else rem_aft < -1e-9
                or (rem_aft > 1e-9 and _residual_leaks(rem_aft, hid_aft + n_drop, k_min, pub_aft))
                or (abs(rem_aft) <= 1e-9 and hid_aft >= 1 and pub_aft > 0.0)
            )
        if bad_tot or bad_aft:
            if pub_tot > 0.0 or rem_tot < -1e-9 or (bad_aft and (pub_aft > 0.0 or rem_aft < -1e-9)):
                partial += 1
            else:
                tot_ph, aft_ph, ph_rows = (
                    tot_ph + int(bad_tot),
                    aft_ph + int(bad_aft),
                    ph_rows + len(idxs),
                )
        if key in hourly_state.demo_published:
            h_demos = hourly_state.demo_published[key]
            pub_d_idxs = [i for i in idxs if i in demo_kept]
            hid_d = (pub_rows - len(pub_d_idxs)) if dropped else (len(idxs) - len(pub_d_idxs))
            for col in DEMO_COLS:
                cf = col.casefold()
                if cf not in h_demos:
                    continue
                pub_d = float(sum(int(data[col][i] or 0) for i in pub_d_idxs))
                rem_d = h_demos[cf] - pub_d
                bad_d = (
                    _no_bucket_residual_leaks(rem_d, hid_d, k_min, pub_d)
                    if h_bkt is None
                    else _residual_leaks(rem_d, hid_d + n_drop, k_min, pub_d)
                )
                if bad_d:
                    if pub_d > 0.0 or rem_d < -1e-9:
                        demo_partial += 1
                    else:
                        demo_ph += 1
    for key in suppressed:
        sup_unmask += int(any(i not in hidden for i in by_group.get(key, [])))
    for key in hourly_state.demo_suppressed:
        demo_sup_unmask += int(any(i in demo_kept for i in by_group.get(key, [])))
    for key, _ in hourly_state.demo_suppressed_cols:
        demo_sup_unmask += int(any(i in demo_kept for i in by_group.get(key, [])))
    for cy_key, h_cy in cy_totals.items():
        pub_hr = sum(ht for k, (ht, _, _) in published.items() if (k[0], k[1]) == cy_key)
        sup_keys = [k for k in suppressed if (k[0], k[1]) == cy_key]
        unmasked = [k for k in sup_keys if any(i not in hidden for i in by_group.get(k, []))]
        pub_sup = sum(
            int(tot_c[i] or 0) for k in unmasked for i in by_group.get(k, []) if i not in hidden
        )
        n_rem, vis_cy = len(sup_keys) - len(unmasked), pub_hr + pub_sup
        rem_cy = h_cy - vis_cy
        bad_pos = rem_cy < k_min - 1e-9 or n_rem == 0 or (n_rem == 1 and vis_cy > 0.0)
        bad_pos = bad_pos or (n_rem >= 2 and rem_cy - (n_rem - 1) <= k_min + 1e-9)
        cy_leaks += int(
            rem_cy < -1e-9
            or (abs(rem_cy) <= 1e-9 and n_rem >= 1 and vis_cy > 0.0)
            or (rem_cy > 1e-9 and bad_pos)
        )
    return (
        partial,
        tot_ph,
        aft_ph,
        ph_rows,
        sup_unmask,
        cy_leaks,
        demo_partial,
        demo_ph,
        demo_sup_unmask,
    )


def _write_and_verify(
    out_table: pa.Table,
    output_parquet: Path,
    *,
    hourly_parquet: Path | None,
    k_min: int,
    allow_ph: bool,
    ph: tuple[int, int, int, int, int, int, int, int, int] | None,
) -> tuple[bool, bool, bool, str, str]:
    output_parquet.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_parquet.parent / f".{output_parquet.name}.{os.getpid()}.tmp"
    pq.write_table(out_table, tmp_path, compression="zstd")
    try:
        with pq.ParquetFile(tmp_path) as out_pf:
            row_ok, row_r, row_d = check_wide_k11_disclosure(
                out_pf, k_min=k_min, require_wide_columns=True
            )
            if not row_ok:
                raise ValueError(f"sanitized output failed row gate: {row_r} {row_d}")
            if hourly_parquet is None:
                os.replace(tmp_path, output_parquet)
                return True, True, True, "", ""
            with pq.ParquetFile(hourly_parquet) as h_pf:
                ok, reason, detail = check_wide_k11_disclosure(
                    out_pf, k_min=k_min, hourly_pf=h_pf, require_wide_columns=True
                )
        expected = ""
        if ph is not None:
            parts = [f"total_hour_leaks={ph[1]}", f"after7pm_hour_leaks={ph[2]}"]
            if ph[7]:
                parts.append(f"demo_hour_leaks={ph[7]}")
            expected = " ".join(parts)
        only_ph = (
            allow_ph
            and ph is not None
            and reason == "wide_k11_hourly_subtraction_leak"
            and ph[0] == 0
            and ph[4] == 0
            and ph[5] == 0
            and ph[6] == 0
            and ph[8] == 0
            and detail == expected
        )
        if not ok and not only_ph:
            raise ValueError(f"sanitized output failed gate: {reason} {detail}")
        os.replace(tmp_path, output_parquet)
        return ok, True, ok, reason, detail
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def sanitize_fl_evid_5min(
    input_parquet: Path,
    output_parquet: Path,
    *,
    hourly_parquet: Path | None = None,
    k_min: int = DEFAULT_K11_THRESHOLD,
    drop_suppressed_rows: bool = True,
    allow_upstream_pigeonhole: bool = False,
) -> dict[str, Any]:
    """Sanitize FL EViD 5-minute check-ins (dropping suppressed rows by default) and verify."""
    if k_min < 2:
        raise ValueError("k_min must be >= 2")
    in_table = pq.read_table(input_parquet)
    if tuple(in_table.column_names) != EXPECTED_COLUMNS:
        raise ValueError(f"unexpected schema order: got {in_table.column_names}")
    nn = {"total_checkins", "after_7pm_checkins"} if drop_suppressed_rows else set()
    out_schema = pa.schema(
        [pa.field(f.name, f.type, f.name not in nn and f.nullable) for f in in_table.schema]
    )
    data = in_table.to_pydict()
    n_rows = in_table.num_rows
    tot_c, aft_c = data["total_checkins"], data["after_7pm_checkins"]
    demo_fc, demo_data = data["demographic_suppressed_flag"], [data[c] for c in DEMO_COLS]
    in_small_tot, in_small_aft, in_demo_unsup, in_single = _row_mask_stats(
        n_rows, tot_c, aft_c, demo_fc, demo_data, k_min
    )
    hourly_state = _load_hourly_checked(hourly_parquet, k_min) if hourly_parquet else None
    published = hourly_state.published if hourly_state else None
    suppressed = hourly_state.suppressed if hourly_state else set()
    by_group: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    primary_hidden: set[int] = set()
    sup_hour_rows = 0
    for i in range(n_rows):
        key = tuple(data[k][i] for k in JOIN_KEYS)
        by_group[key].append(i)
        tv, av = tot_c[i], aft_c[i]
        in_sup_hr = key in suppressed
        if published is not None and tv is None and not in_sup_hr:
            raise ValueError("input already has null total_checkins under published hourly row")
        if in_sup_hr:
            sup_hour_rows += 1
            primary_hidden.add(i)
        elif tv is None or av is None or 0 < tv < k_min or 0 < av < k_min or 0 < tv - av < k_min:
            primary_hidden.add(i)

    hidden = set(primary_hidden)
    comp_added = groups_checked = groups_with_hidden = 0
    for key, idxs in by_group.items():
        grp_hidden = {i for i in idxs if i in primary_hidden}
        groups_with_hidden += int(bool(grp_hidden))
        if published is not None and key not in published:
            continue
        groups_checked += 1
        comp_added += _close_group(idxs, grp_hidden, data, k_min)
        hidden.update(grp_hidden)

    new_tot, new_aft = list(tot_c), list(aft_c)
    new_df = [bool(f) if f is not None else True for f in demo_fc]
    new_demo = [list(c) for c in demo_data]
    demo_kept: set[int] = set()
    demo_sup_keys = hourly_state.demo_suppressed if hourly_state else set()
    demo_sup_col_keys = {k for k, _ in hourly_state.demo_suppressed_cols} if hourly_state else set()
    comp_demo_sup = 0
    for key, idxs in by_group.items():
        key_demo_blocked = key in demo_sup_keys or key in demo_sup_col_keys
        demo_open: set[int] = set()
        for i in idxs:
            if i in hidden:
                continue
            if not key_demo_blocked and _demo_row_safe(
                demo_fc[i], [c[i] for c in new_demo], int(new_tot[i] or 0), k_min
            ):
                demo_open.add(i)
            else:
                comp_demo_sup += int(demo_fc[i] is False)
        if hourly_state is not None and key in hourly_state.demo_published and key in published:
            comp_demo_sup += _close_demo_group(
                idxs,
                hidden,
                demo_open,
                hourly_state.demo_published[key],
                published[key][2],
                data,
                k_min,
                dropped=drop_suppressed_rows,
            )
        demo_kept.update(demo_open)

    out_demo_unsup = len(demo_kept)
    for i in range(n_rows):
        if i in hidden:
            new_tot[i] = new_aft[i] = None
            new_df[i] = True
            for col in new_demo:
                col[i] = None
        elif i in demo_kept:
            new_df[i] = False
        else:
            new_df[i] = True
            for col in new_demo:
                col[i] = None

    out_data = dict(
        data, total_checkins=new_tot, after_7pm_checkins=new_aft, demographic_suppressed_flag=new_df
    )
    out_data.update(zip(DEMO_COLS, new_demo, strict=True))
    keep = [i for i in range(n_rows) if i not in hidden] if drop_suppressed_rows else None
    arrays = [
        pa.array(
            out_data[f.name] if keep is None else [out_data[f.name][i] for i in keep], type=f.type
        )
        for f in out_schema
    ]
    out_table = pa.Table.from_arrays(arrays, schema=out_schema)
    ph = (
        _audit_hourly(
            by_group,
            hidden,
            demo_kept,
            hourly_state,
            data,
            k_min,
            dropped=drop_suppressed_rows,
        )
        if hourly_state is not None
        else None
    )
    gate_ok, row_ok, hourly_ok, reason, detail = _write_and_verify(
        out_table,
        output_parquet,
        hourly_parquet=hourly_parquet,
        k_min=k_min,
        allow_ph=allow_upstream_pigeonhole,
        ph=ph,
    )
    ph_vals = ph or (0, 0, 0, 0, 0, 0, 0, 0, 0)
    r: dict[str, Any] = {
        "schema_version": "fl_evid_5min_sanitization_receipt.v1",
        "k_min": k_min,
        "mode": "drop_suppressed" if drop_suppressed_rows else "null_suppressed",
        "input_file": input_parquet.name,
        "output_file": output_parquet.name,
        "hourly_file": hourly_parquet.name if hourly_parquet else None,
        "input_sha256": _file_sha256(input_parquet),
        "output_sha256": _file_sha256(output_parquet),
        "hourly_sha256": _file_sha256(hourly_parquet) if hourly_parquet else None,
        "columns": list(out_table.column_names),
        "input_rows": n_rows,
        "output_rows": out_table.num_rows,
        "rows_dropped": n_rows - out_table.num_rows,
        "suppressed_hour_rows_hidden": sup_hour_rows,
        "primary_total_suppressed": len(primary_hidden),
        "complementary_total_suppressed": comp_added,
        "total_suppressed_rows": len(hidden),
        "published_total_rows": n_rows - len(hidden),
        "input_small_total_rows": in_small_tot,
        "output_small_total_rows": 0,
        "input_small_after7pm_rows": in_small_aft,
        "output_small_after7pm_rows": 0,
        "input_single_race_rows": in_single,
        "output_single_race_rows": 0,
        "input_demo_unsuppressed_rows": in_demo_unsup,
        "output_demo_unsuppressed_rows": out_demo_unsup,
        "complementary_demo_suppressed_rows": comp_demo_sup,
        "hourly_cross_check_enabled": hourly_parquet is not None,
        "hourly_groups_checked": groups_checked,
        "hourly_groups_suppressed_upstream": len(suppressed),
        "hourly_groups_with_hidden_5min": groups_with_hidden,
        "partial_hourly_leaks": ph_vals[0],
        "upstream_hourly_pigeonhole_total_hours": ph_vals[1],
        "upstream_hourly_pigeonhole_after7pm_hours": ph_vals[2],
        "upstream_hourly_pigeonhole_5min_rows_suppressed": ph_vals[3],
        "suppressed_hour_unmasking_leaks": ph_vals[4],
        "county_year_leaks": ph_vals[5],
        "partial_demo_hourly_leaks": ph_vals[6],
        "upstream_hourly_pigeonhole_demo_hours": ph_vals[7],
        "suppressed_demo_hour_unmasking_leaks": ph_vals[8],
        "row_gate_passed": row_ok,
        "hourly_gate_passed": hourly_ok,
        "gate_passed": gate_ok,
        "gate_reason": reason,
        "gate_detail": detail,
    }
    return r


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Sanitize FL EViD 5-min check-ins with k>=11 closure.")
    for flag, kw in (
        ("--input", {"type": Path, "required": True, "help": "Live 5-min Parquet path."}),
        ("--output", {"type": Path, "required": True, "help": "Sanitized output Parquet path."}),
        ("--hourly", {"type": Path, "default": None, "help": "Optional hourly silver Parquet."}),
        ("--receipt", {"type": Path, "default": None, "help": "Optional JSON receipt path."}),
        ("--k-min", {"type": int, "default": DEFAULT_K11_THRESHOLD, "help": "Minimum k."}),
        ("--allow-upstream-pigeonhole", {"action": "store_true", "help": "Stage if 100%% ph."}),
    ):
        p.add_argument(flag, **kw)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--drop-suppressed-rows", action="store_true", default=True)
    mode.add_argument("--null-suppressed-rows", action="store_true", default=False)
    args = p.parse_args(argv)
    receipt = sanitize_fl_evid_5min(
        args.input,
        args.output,
        hourly_parquet=args.hourly,
        k_min=args.k_min,
        drop_suppressed_rows=not args.null_suppressed_rows,
        allow_upstream_pigeonhole=args.allow_upstream_pigeonhole,
    )
    assert_no_private_leaks(receipt, label="fl_evid_5min_sanitization_receipt.json")
    if args.receipt is not None:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", "utf-8")
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
