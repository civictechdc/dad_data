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
from r2_silver_intake.k11_wide_gate import DEFAULT_K11_THRESHOLD, check_wide_k11_disclosure

EXPECTED_COLUMNS: tuple[str, ...] = tuple(
    "county_fips_2022 state_abbr county_code county_name election_year voting_date "
    "polling_location bucket_5min_local bucket_hour_local after_7pm_flag total_checkins "
    "after_7pm_checkins white_checkins_k11 black_checkins_k11 hispanic_checkins_k11 "
    "asian_other_unknown_checkins_k11 demographic_suppressed_flag".split()
)
DEMO_COLS = EXPECTED_COLUMNS[12:16]
JOIN_KEYS = ("county_fips_2022", "election_year", "voting_date", "bucket_hour_local")
HourlyInfo = dict[tuple[Any, ...], tuple[bool, int | None, int | None, int | None]]


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _needs_closure(residual: int, n_hid: int, k_min: int) -> bool:
    return n_hid > 0 and (n_hid == 1 or residual < k_min or residual - (n_hid - 1) < k_min)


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


def _load_hourly_info(hourly_parquet: Path) -> tuple[HourlyInfo, int]:
    with pq.ParquetFile(hourly_parquet) as hpf:
        avail = set(hpf.schema_arrow.names)
        if not all(k in avail for k in JOIN_KEYS) or "total_checkins" not in avail:
            raise ValueError("hourly parquet missing required county-date-hour or total columns")
        extra = [c for c in ("after_7pm_checkins", "n_5min_buckets", "k_suppressed") if c in avail]
        data = hpf.read(columns=[*JOIN_KEYS, "total_checkins", *extra]).to_pydict()
    info: HourlyInfo = {}
    sup_count = 0
    for i, t_val in enumerate(data["total_checkins"]):
        key = tuple(data[k][i] for k in JOIN_KEYS)
        sup = (bool(data["k_suppressed"][i]) if "k_suppressed" in data else False) or t_val is None
        a_val = data["after_7pm_checkins"][i] if "after_7pm_checkins" in data else None
        b_val = data["n_5min_buckets"][i] if "n_5min_buckets" in data else None
        info[key] = (
            sup,
            None if t_val is None else int(t_val),
            None if a_val is None else int(a_val),
            None if b_val is None else int(b_val),
        )
        sup_count += int(sup)
    return info, sup_count


def _close_group(
    idxs: list[int],
    hidden: set[int],
    data: dict[str, list[Any]],
    k_min: int,
) -> int:
    """Suppress smallest remaining rows in one county-date-hour until residual slack holds."""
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
        if _needs_closure(rem_aft, n_aft, k_min) and p_aft < len(c_aft):
            pick = c_aft[p_aft]
            used_aft.add(pick)
            rem_aft, n_aft = rem_aft + int(aft_c[pick] or 0), n_aft + 1
        elif _needs_closure(rem_tot, n_tot, k_min) and (p_aft < len(c_aft) or p_day < len(c_day)):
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


def _audit_pigeonhole(
    by_group: dict[tuple[Any, ...], list[int]],
    hidden: set[int],
    hourly_info: HourlyInfo,
    data: dict[str, list[Any]],
    k_min: int,
) -> tuple[int, int, int, int]:
    """Return ``(partial_leaks, tot_pigeonhole, aft_pigeonhole, suppressed_rows_in_ph)``."""
    tot_c, aft_c, flag_c = (
        data["total_checkins"],
        data["after_7pm_checkins"],
        data["after_7pm_flag"],
    )
    partial = tot_ph = aft_ph = ph_rows = 0
    for key, (is_sup, h_tot, h_aft, h_bkt) in hourly_info.items():
        if is_sup or h_tot is None:
            continue
        idxs = by_group.get(key, [])
        pub_tot = sum(int(tot_c[i] or 0) for i in idxs if i not in hidden)
        hid_tot = sum(i in hidden for i in idxs)
        n_drop = max(0, h_bkt - len(idxs)) if h_bkt is not None else 0
        rem_tot = h_tot - pub_tot
        bad_tot = rem_tot < 0 or (rem_tot > 0 and _needs_closure(rem_tot, hid_tot + n_drop, k_min))
        bad_aft = pub_aft = 0
        if h_aft is not None:
            pub_aft = sum(int(aft_c[i] or 0) for i in idxs if i not in hidden)
            hid_aft = sum(i in hidden and bool(flag_c[i]) for i in idxs)
            rem_aft = h_aft - pub_aft
            bad_aft = int(
                rem_aft < 0 or (rem_aft > 0 and _needs_closure(rem_aft, hid_aft + n_drop, k_min))
            )
        if bad_tot or bad_aft:
            if pub_tot > 0 or rem_tot < 0 or (bad_aft and pub_aft > 0):
                partial += 1
            else:
                tot_ph, aft_ph, ph_rows = (
                    tot_ph + int(bad_tot),
                    aft_ph + bad_aft,
                    ph_rows + len(idxs),
                )
    return partial, tot_ph, aft_ph, ph_rows


def _write_and_verify(
    out_table: pa.Table,
    output_parquet: Path,
    *,
    hourly_parquet: Path | None,
    k_min: int,
    allow_ph: bool,
    ph: tuple[int, int, int, int] | None,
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
        if not ok and not (allow_ph and ph is not None and ph[0] == 0):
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
    drop_suppressed_rows: bool = False,
    allow_upstream_pigeonhole: bool = False,
) -> dict[str, Any]:
    """Sanitize FL EViD 5-minute check-ins, verify with the wide k>=11 gate, and return stats."""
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
    tot_c, aft_c, demo_fc = (
        data["total_checkins"],
        data["after_7pm_checkins"],
        data["demographic_suppressed_flag"],
    )
    demo_data = [data[c] for c in DEMO_COLS]
    in_small_tot = sum(1 for v in tot_c if v is not None and 0 < v < k_min)
    in_small_aft = sum(1 for v in aft_c if v is not None and 0 < v < k_min)
    in_demo_unsup = sum(f is False for f in demo_fc)
    in_single = sum(
        demo_fc[i] is False and sum((c[i] or 0) >= k_min for c in demo_data) < 2
        for i in range(n_rows)
    )
    hourly_info, hourly_sup_count = (
        _load_hourly_info(hourly_parquet) if hourly_parquet else (None, 0)
    )

    by_group: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    primary_hidden: set[int] = set()
    for i in range(n_rows):
        key = tuple(data[k][i] for k in JOIN_KEYS)
        by_group[key].append(i)
        tv, av = tot_c[i], aft_c[i]
        if hourly_info is not None and tv is None and not hourly_info.get(key, (True,))[0]:
            raise ValueError("input already has null total_checkins under published hourly row")
        if tv is None or av is None or 0 < tv < k_min or 0 < av < k_min or 0 < tv - av < k_min:
            primary_hidden.add(i)

    hidden = set(primary_hidden)
    comp_added = groups_checked = groups_with_hidden = 0
    for key, idxs in by_group.items():
        grp_hidden = {i for i in idxs if i in primary_hidden}
        groups_with_hidden += int(bool(grp_hidden))
        if hourly_info is not None and (key not in hourly_info or hourly_info[key][0]):
            continue
        groups_checked += 1
        comp_added += _close_group(idxs, grp_hidden, data, k_min)
        hidden.update(grp_hidden)

    new_tot, new_aft = list(tot_c), list(aft_c)
    new_df = [bool(f) if f is not None else True for f in demo_fc]
    new_demo = [list(c) for c in demo_data]
    comp_demo_sup = out_demo_unsup = 0
    for i in range(n_rows):
        if i in hidden:
            new_tot[i] = new_aft[i] = None
            new_df[i] = True
            for col in new_demo:
                col[i] = None
        elif _demo_row_safe(demo_fc[i], [c[i] for c in new_demo], int(new_tot[i] or 0), k_min):
            new_df[i] = False
            out_demo_unsup += 1
        else:
            comp_demo_sup += int(demo_fc[i] is False)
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
    ph = _audit_pigeonhole(by_group, hidden, hourly_info, data, k_min) if hourly_info else None
    gate_ok, row_ok, hourly_ok, reason, detail = _write_and_verify(
        out_table,
        output_parquet,
        hourly_parquet=hourly_parquet,
        k_min=k_min,
        allow_ph=allow_upstream_pigeonhole,
        ph=ph,
    )
    return {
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
        "hourly_groups_suppressed_upstream": hourly_sup_count,
        "hourly_groups_with_hidden_5min": groups_with_hidden,
        "partial_hourly_leaks": ph[0] if ph else 0,
        "upstream_hourly_pigeonhole_total_hours": ph[1] if ph else 0,
        "upstream_hourly_pigeonhole_after7pm_hours": ph[2] if ph else 0,
        "upstream_hourly_pigeonhole_5min_rows_suppressed": ph[3] if ph else 0,
        "row_gate_passed": row_ok,
        "hourly_gate_passed": hourly_ok,
        "gate_passed": gate_ok,
        "gate_reason": reason,
        "gate_detail": detail,
    }


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Sanitize FL EViD 5-min check-ins with k>=11 closure.")
    for flag, kw in (
        ("--input", {"type": Path, "required": True, "help": "Live 5-min Parquet path."}),
        ("--output", {"type": Path, "required": True, "help": "Sanitized output Parquet path."}),
        ("--hourly", {"type": Path, "default": None, "help": "Optional hourly silver Parquet."}),
        ("--receipt", {"type": Path, "default": None, "help": "Optional JSON receipt path."}),
        ("--k-min", {"type": int, "default": DEFAULT_K11_THRESHOLD, "help": "Minimum k."}),
        ("--drop-suppressed-rows", {"action": "store_true", "help": "Drop suppressed rows."}),
        ("--allow-upstream-pigeonhole", {"action": "store_true", "help": "Stage if 100%% ph."}),
    ):
        p.add_argument(flag, **kw)
    args = p.parse_args(argv)
    receipt = sanitize_fl_evid_5min(
        args.input,
        args.output,
        hourly_parquet=args.hourly,
        k_min=args.k_min,
        drop_suppressed_rows=args.drop_suppressed_rows,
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
