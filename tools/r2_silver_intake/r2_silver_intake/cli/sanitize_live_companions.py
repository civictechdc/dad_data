"""Deterministic k>=11 sanitizers for legacy live companion Parquets (dd-9l5y).

Supports three companion schemas without inventing values or modifying non-leaky rows:
1. ``sentinel_voter_churn_k11``: strict ``<= k_min`` overall-vs-dim slack closure, overall
   suppression cascade, ``county_t0_total`` closure, and Attack A/B joint hidden-transition slack.
2. ``tx_sb1_mail_rejections_county``: strict ``<= k_min`` stage slack closure plus all-hidden
   ``county_stage_total`` closure with opaque ``k11_suppressed`` reasons.
3. ``nc_2020_2026_early_vote_site_daily``: direct, within-row complement, and 2D
   site/day/county-election complementary slack closure for ``total_checkins``,
   ``sdr_checkins``, and ``accepted_checkins`` with explicit boolean suppression flags.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Sequence
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli.k11_disclosure_audit import audit_k11_small_cell_disclosure
from r2_silver_intake.io_utils import apply_default_file_mode
from r2_silver_intake.k11_strata import (
    DEFAULT_K11_THRESHOLD,
    check_flagged_suppression_margins,
    check_grouped_disclosure,
)

_SENTINEL_COUNTY_KEYS = (
    "State_Abbr",
    "county_fips_2022",
    "snapshot_t0_date",
    "snapshot_t1_date",
    "eric_status",
)
_SENTINEL_SLICE_KEYS = (*_SENTINEL_COUNTY_KEYS, "cohort_group", "status_transition")
_SENTINEL_REQUIRED_COLS = (
    *_SENTINEL_SLICE_KEYS,
    "stratification_dim",
    "stratum_value",
    "voter_count",
    "county_t0_total",
    "voter_churn_rate",
    "is_suppressed",
)
_TX_GROUP_KEYS = ("county_fips_2022", "election_label", "record_stage")
_TX_REQUIRED_COLS = (
    *_TX_GROUP_KEYS,
    "reject_category",
    "reject_reason",
    "record_count",
    "county_stage_total",
    "share_of_stage_total",
    "is_k11_suppressed",
    "suppression_reason",
)
_NC_REQUIRED_COLS = (
    "county_fips_2022",
    "election_dt",
    "site_name",
    "ballot_rtn_dt",
    "total_checkins",
    "sdr_checkins",
    "accepted_checkins",
)
_NC_COUNT_COLS = ("total_checkins", "sdr_checkins", "accepted_checkins")
_NC_FLAG_COLS = ("is_suppressed", "sdr_suppressed", "accepted_suppressed")


def _file_sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _validate_k_min(k_min: int) -> int:
    if isinstance(k_min, bool) or not isinstance(k_min, int) or k_min < DEFAULT_K11_THRESHOLD:
        raise ValueError(f"k_min must be an integer >= {DEFAULT_K11_THRESHOLD}, got {k_min!r}")
    return k_min


def _require_columns(table: pa.Table, required: Sequence[str], label: str) -> None:
    missing = [c for c in required if c not in table.column_names]
    if missing:
        raise ValueError(f"{label}: missing required columns {missing}")


def _write_parquet_atomic(table: pa.Table, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out_path.parent, prefix=f".{out_path.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = Path(fh.name)
        pq.write_table(
            table,
            tmp_path,
            compression="zstd",
            compression_level=3,
            write_statistics=True,
            row_group_size=max(table.num_rows, 1),
        )
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, out_path)
        tmp_path = None
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _needs_strict_slack(residual: int, n_sup: int, k_min: int) -> bool:
    """True when ``n_sup`` hidden cells leave ``<= k_min`` slack."""
    if n_sup == 0:
        return False
    if n_sup == 1:
        return True
    return residual > 0 and (residual - (n_sup - 1)) <= k_min


def _table_from_pydict(data: dict[str, list[Any]], schema: pa.Schema) -> pa.Table:
    return pa.Table.from_arrays(
        [pa.array(data[field.name], type=field.type) for field in schema], schema=schema
    )


def _as_optional_int(val: Any, col: str, row_idx: int) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{col} row {row_idx}: expected integer or null, got {val!r}")
    if val < 0:
        raise ValueError(f"{col} row {row_idx}: negative count {val}")
    return val


def _verify_flagged_and_audit(
    out_path: Path, *, label: str, flag_cols: tuple[str, ...], k_min: int
) -> tuple[bool, bool]:
    with pq.ParquetFile(out_path) as pf:
        f_ok, f_reason, f_detail = check_flagged_suppression_margins(
            pf, flag_cols=flag_cols, k_min=k_min
        )
        a_ok, a_reason, a_detail = audit_k11_small_cell_disclosure(
            pf, parquet_bytes=out_path.stat().st_size, threshold=k_min
        )
    if not (f_ok and a_ok):
        raise RuntimeError(
            f"{label} failed post-sanitization gate: "
            f"flagged=({f_ok}, {f_reason}, {f_detail}) audit=({a_ok}, {a_reason}, {a_detail})"
        )
    return f_ok, a_ok


def sanitize_sentinel_voter_churn(
    input_parquet: Path, output_parquet: Path, *, k_min: int = DEFAULT_K11_THRESHOLD
) -> dict[str, Any]:
    """Close strict ``<= k_min`` dim, cascade, ``county_t0_total``, and Attack A/B leaks."""
    k_min = _validate_k_min(k_min)
    in_table = pq.read_table(input_parquet)
    _require_columns(in_table, _SENTINEL_REQUIRED_COLS, "sentinel_voter_churn_k11")
    n_rows, data = in_table.num_rows, in_table.to_pydict()
    sup = [bool(v) for v in data["is_suppressed"]]
    orig_sup_rows = sum(sup)
    counts = [_as_optional_int(v, "voter_count", i) for i, v in enumerate(data["voter_count"])]
    t0_vals = [
        _as_optional_int(v, "county_t0_total", i) for i, v in enumerate(data["county_t0_total"])
    ]
    rates = list(data["voter_churn_rate"])
    dims = [str(v) for v in data["stratification_dim"]]
    strata = [str(v) for v in data["stratum_value"]]

    primary_added = 0
    for i in range(n_rows):
        if not sup[i] and counts[i] is not None and 0 < counts[i] < k_min:
            sup[i] = True
            primary_added += 1

    overall_idx: dict[tuple[Any, ...], int] = {}
    dim_groups: dict[tuple[tuple[Any, ...], str], list[int]] = defaultdict(list)
    dim_by_slice: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    overall_t0_by_county: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    county_t0_map: dict[tuple[Any, ...], int | None] = {}
    county_keys = [tuple(data[k][i] for k in _SENTINEL_COUNTY_KEYS) for i in range(n_rows)]
    slice_keys = [tuple(data[k][i] for k in _SENTINEL_SLICE_KEYS) for i in range(n_rows)]

    for i in range(n_rows):
        ck, sk = county_keys[i], slice_keys[i]
        if ck not in county_t0_map:
            county_t0_map[ck] = t0_vals[i]
        elif county_t0_map[ck] != t0_vals[i]:
            raise ValueError(f"sentinel_voter_churn_k11: non-uniform county_t0_total for {ck}")
        if dims[i] == "overall":
            if sk in overall_idx:
                raise ValueError(f"sentinel_voter_churn_k11: duplicate overall slice {sk}")
            overall_idx[sk] = i
            if str(data["cohort_group"][i]) == "t0_panel":
                overall_t0_by_county[ck].append(i)
        else:
            dim_groups[(sk, dims[i])].append(i)
            dim_by_slice[sk].append(i)

    def _max_lb(sk: tuple[Any, ...]) -> int:
        by_d: dict[str, int] = defaultdict(int)
        for idx in dim_by_slice.get(sk, ()):
            if sup[idx]:
                by_d[dims[idx]] += 1
        return max([1, *by_d.values()])

    def _propagate_hidden_overall() -> int:
        added = 0
        for sk, oi in overall_idx.items():
            if not sup[oi]:
                continue
            for di in dim_by_slice.get(sk, ()):
                if not sup[di]:
                    sup[di] = True
                    added += 1
        return added

    dim_comp_added = overall_cascaded = t0_comp_added = 0
    masked_total_counties: set[tuple[Any, ...]] = set()
    changed = True
    while changed:
        changed = False
        casc = _propagate_hidden_overall()
        if casc:
            overall_cascaded += casc
            changed = True

        for (sk, _), idxs in sorted(dim_groups.items()):
            oi = overall_idx.get(sk)
            if oi is None or sup[oi] or counts[oi] is None:
                continue
            ov_val = counts[oi]
            while (n_sup := sum(sup[i] for i in idxs)) > 0:
                pub_sum = sum(counts[i] or 0 for i in idxs if not sup[i])
                if not _needs_strict_slack(ov_val - pub_sum, n_sup, k_min):
                    break
                cands = [i for i in idxs if not sup[i] and (counts[i] or 0) > 0]
                if not cands:
                    sup[oi] = True
                    overall_cascaded += 1
                    changed = True
                    break
                sup[min(cands, key=lambda i: (counts[i] or 0, strata[i], i))] = True
                dim_comp_added += 1
                changed = True

        casc = _propagate_hidden_overall()
        if casc:
            overall_cascaded += casc
            changed = True

        for ck, idxs in sorted(overall_t0_by_county.items()):
            t0 = county_t0_map[ck]
            if t0 is None or ck in masked_total_counties:
                continue
            if 0 < t0 < k_min:
                for i in idxs:
                    if not sup[i]:
                        sup[i] = True
                        t0_comp_added += 1
                masked_total_counties.add(ck)
                changed = True
                continue
            while hid := [i for i in idxs if sup[i]]:
                rem = t0 - sum(counts[i] or 0 for i in idxs if not sup[i])
                sum_lb = sum(_max_lb(slice_keys[i]) for i in hid)
                if not _needs_strict_slack(rem, len(hid), k_min) and rem - sum_lb >= (k_min - 1):
                    break
                cands = [i for i in idxs if not sup[i] and (counts[i] or 0) > 0]
                if not cands:
                    masked_total_counties.add(ck)
                    changed = True
                    break
                pick = min(
                    cands, key=lambda i: (counts[i] or 0, str(data["status_transition"][i]), i)
                )
                sup[pick] = True
                t0_comp_added += 1
                changed = True

    out_data = dict(
        data,
        voter_count=[None if sup[i] else counts[i] for i in range(n_rows)],
        county_t0_total=[
            None if county_keys[i] in masked_total_counties else t0_vals[i] for i in range(n_rows)
        ],
        voter_churn_rate=[
            None if sup[i] or county_keys[i] in masked_total_counties else rates[i]
            for i in range(n_rows)
        ],
        is_suppressed=sup,
    )
    _write_parquet_atomic(_table_from_pydict(out_data, in_table.schema), output_parquet)
    with pq.ParquetFile(output_parquet) as pf:
        g_ok, g_reason, g_detail = check_grouped_disclosure(pf, require_grouped=True, k_min=k_min)
        a_ok, a_reason, a_detail = audit_k11_small_cell_disclosure(
            pf, parquet_bytes=output_parquet.stat().st_size, threshold=k_min
        )
    if not (g_ok and a_ok):
        raise RuntimeError(
            f"sentinel_voter_churn_k11 failed post-sanitization gate: "
            f"grouped=({g_ok}, {g_reason}, {g_detail}) audit=({a_ok}, {a_reason}, {a_detail})"
        )
    return {
        "table": "sentinel_voter_churn_k11",
        "k_min": k_min,
        "input_sha256": _file_sha256(input_parquet),
        "output_sha256": _file_sha256(output_parquet),
        "rows": n_rows,
        "suppressed_rows_before": orig_sup_rows,
        "suppressed_rows_after": sum(sup),
        "newly_suppressed_rows": sum(sup) - orig_sup_rows,
        "primary_added": primary_added,
        "dim_complementary_added": dim_comp_added,
        "overall_cascaded": overall_cascaded,
        "t0_complementary_added": t0_comp_added,
        "masked_total_counties": len(masked_total_counties),
        "grouped_gate_passed": g_ok,
        "audit_gate_passed": a_ok,
    }


def sanitize_tx_sb1_mail_rejections(
    input_parquet: Path, output_parquet: Path, *, k_min: int = DEFAULT_K11_THRESHOLD
) -> dict[str, Any]:
    """Close strict ``<= k_min`` slack and mask ``county_stage_total`` on all-hidden TX groups."""
    k_min = _validate_k_min(k_min)
    in_table = pq.read_table(input_parquet)
    _require_columns(in_table, _TX_REQUIRED_COLS, "tx_sb1_mail_rejections_county")
    n_rows, data = in_table.num_rows, in_table.to_pydict()
    sup = [bool(v) for v in data["is_k11_suppressed"]]
    orig_sup_rows = sum(sup)
    counts = [_as_optional_int(v, "record_count", i) for i, v in enumerate(data["record_count"])]
    totals = [
        _as_optional_int(v, "county_stage_total", i)
        for i, v in enumerate(data["county_stage_total"])
    ]
    shares = list(data["share_of_stage_total"])
    reasons = [str(v) if v is not None else "none" for v in data["suppression_reason"]]

    groups: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in range(n_rows):
        groups[tuple(data[k][i] for k in _TX_GROUP_KEYS)].append(i)

    primary_added = comp_added = orig_masked_groups = 0
    newly_masked_total_groups = all_hidden_totals_masked = 0
    mask_total_rows = [False] * n_rows

    for gk, idxs in sorted(groups.items()):
        tset = {totals[i] for i in idxs}
        if len(tset) != 1:
            raise ValueError(f"tx_sb1_mail_rejections_county: non-uniform stage total for {gk}")
        tot = next(iter(tset))
        if tot is None:
            orig_masked_groups += 1
        for i in idxs:
            if not sup[i] and counts[i] is not None and 0 < counts[i] < k_min:
                sup[i] = True
                primary_added += 1

        hide_total = tot is not None and (0 < tot < k_min)
        if hide_total:
            for i in idxs:
                if not sup[i] and (counts[i] or 0) > 0:
                    sup[i] = True
                    primary_added += 1
        elif tot is not None:
            while (n_sup := sum(sup[i] for i in idxs)) > 0:
                pub_sum = sum(counts[i] or 0 for i in idxs if not sup[i])
                if not _needs_strict_slack(tot - pub_sum, n_sup, k_min):
                    break
                cands = [i for i in idxs if not sup[i] and (counts[i] or 0) > 0]
                if not cands:
                    hide_total = True
                    break
                pick = min(
                    cands,
                    key=lambda i: (
                        counts[i] or 0,
                        str(data["reject_category"][i]),
                        str(data["reject_reason"][i]),
                        i,
                    ),
                )
                sup[pick] = True
                comp_added += 1

        if tot is not None and all(sup[i] for i in idxs):
            hide_total = True
            all_hidden_totals_masked += 1
        if hide_total and tot is not None:
            newly_masked_total_groups += 1
            for i in idxs:
                mask_total_rows[i] = True

    out_totals = [None if mask_total_rows[i] else totals[i] for i in range(n_rows)]
    out_data = dict(
        data,
        record_count=[None if sup[i] else counts[i] for i in range(n_rows)],
        county_stage_total=out_totals,
        share_of_stage_total=[
            None if (sup[i] or out_totals[i] is None) else shares[i] for i in range(n_rows)
        ],
        is_k11_suppressed=sup,
        suppression_reason=["k11_suppressed" if sup[i] else reasons[i] for i in range(n_rows)],
    )
    _write_parquet_atomic(_table_from_pydict(out_data, in_table.schema), output_parquet)
    f_ok, a_ok = _verify_flagged_and_audit(
        output_parquet,
        label="tx_sb1_mail_rejections_county",
        flag_cols=("is_k11_suppressed",),
        k_min=k_min,
    )
    return {
        "table": "tx_sb1_mail_rejections_county",
        "k_min": k_min,
        "input_sha256": _file_sha256(input_parquet),
        "output_sha256": _file_sha256(output_parquet),
        "rows": n_rows,
        "suppressed_rows_before": orig_sup_rows,
        "suppressed_rows_after": sum(sup),
        "newly_suppressed_rows": sum(sup) - orig_sup_rows,
        "primary_added": primary_added,
        "complementary_added": comp_added,
        "masked_total_groups_before": orig_masked_groups,
        "newly_masked_total_groups": newly_masked_total_groups,
        "all_hidden_totals_masked": all_hidden_totals_masked,
        "flagged_gate_passed": f_ok,
        "audit_gate_passed": a_ok,
    }


def _close_2d_margins(
    vals: list[int],
    margins: Sequence[dict[tuple[Any, ...], list[int]]],
    initial_hidden: set[int],
    *,
    k_min: int,
) -> set[int]:
    """Add smallest companion cells until every partial margin has strict ``> k_min`` slack."""
    hidden = set(initial_hidden)
    changed = True
    while changed:
        changed = False
        for grp in margins:
            for idxs in grp.values():
                while True:
                    hid = [i for i in idxs if i in hidden]
                    if not hid or len(hid) == len(idxs):
                        break
                    if not _needs_strict_slack(sum(vals[i] for i in hid), len(hid), k_min):
                        break
                    cands = [i for i in idxs if i not in hidden]
                    if not cands:
                        break
                    hidden.add(min(cands, key=lambda i: (vals[i], i)))
                    changed = True
    return hidden


def _count_partial_tight_margins(
    vals: list[int],
    hidden: set[int],
    margins: Sequence[dict[tuple[Any, ...], list[int]]],
    *,
    k_min: int,
) -> int:
    return sum(
        1
        for grp in margins
        for idxs in grp.values()
        if (hid := [i for i in idxs if i in hidden])
        and len(hid) < len(idxs)
        and _needs_strict_slack(sum(vals[i] for i in hid), len(hid), k_min)
    )


def sanitize_nc_early_vote_site_daily(
    input_parquet: Path, output_parquet: Path, *, k_min: int = DEFAULT_K11_THRESHOLD
) -> dict[str, Any]:
    """Apply direct, within-row, and 2D site/day/county k>=11 closure to NC daily rows."""
    k_min = _validate_k_min(k_min)
    in_table = pq.read_table(input_parquet)
    _require_columns(in_table, _NC_REQUIRED_COLS, "nc_2020_2026_early_vote_site_daily")
    n_rows, data = in_table.num_rows, in_table.to_pydict()
    for c in _NC_FLAG_COLS:
        if c in data:
            raise ValueError(f"nc_2020_2026_early_vote_site_daily: flag column {c!r} exists")
    parsed = {c: [_as_optional_int(v, c, i) for i, v in enumerate(data[c])] for c in _NC_COUNT_COLS}
    if any(v is None for vals in parsed.values() for v in vals):
        raise ValueError("nc_2020_2026_early_vote_site_daily: expected unsuppressed integer inputs")
    tot_i, sdr_i, acc_i = ([int(v) for v in parsed[c] if v is not None] for c in _NC_COUNT_COLS)
    for i in range(n_rows):
        if sdr_i[i] > tot_i[i] or acc_i[i] > tot_i[i]:
            raise ValueError(f"nc_2020_2026_early_vote_site_daily row {i}: subcount > total")

    site_grp: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    day_grp: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    county_grp: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in range(n_rows):
        f, ed = data["county_fips_2022"][i], data["election_dt"][i]
        site_grp[(f, ed, data["site_name"][i])].append(i)
        day_grp[(f, ed, data["ballot_rtn_dt"][i])].append(i)
        county_grp[(f, ed)].append(i)
    margins = (site_grp, day_grp, county_grp)

    prim_tot = {i for i in range(n_rows) if 0 < tot_i[i] < k_min}
    prim_sdr = {i for i in range(n_rows) if 0 < sdr_i[i] < k_min or 0 < tot_i[i] - sdr_i[i] < k_min}
    prim_acc = {i for i in range(n_rows) if 0 < acc_i[i] < k_min or 0 < tot_i[i] - acc_i[i] < k_min}
    hid_tot = _close_2d_margins(tot_i, margins, prim_tot, k_min=k_min)
    hid_sdr = _close_2d_margins(sdr_i, margins, hid_tot | prim_sdr, k_min=k_min)
    hid_acc = _close_2d_margins(acc_i, margins, hid_tot | prim_acc, k_min=k_min)

    tot_tight = _count_partial_tight_margins(tot_i, hid_tot, margins, k_min=k_min)
    sdr_tight = _count_partial_tight_margins(sdr_i, hid_sdr, margins, k_min=k_min)
    acc_tight = _count_partial_tight_margins(acc_i, hid_acc, margins, k_min=k_min)
    if tot_tight or sdr_tight or acc_tight:
        raise RuntimeError(
            "nc_2020_2026_early_vote_site_daily: unclosed margins "
            f"(total={tot_tight}, sdr={sdr_tight}, accepted={acc_tight})"
        )

    out_fields = [
        pa.field(f.name, f.type, f.name in _NC_COUNT_COLS or f.nullable) for f in in_table.schema
    ] + [pa.field(name, pa.bool_(), False) for name in _NC_FLAG_COLS]
    out_data = dict(data)
    for col, hid, flg in zip(
        _NC_COUNT_COLS, (hid_tot, hid_sdr, hid_acc), _NC_FLAG_COLS, strict=True
    ):
        vals = parsed[col]
        out_data[col] = [None if i in hid else vals[i] for i in range(n_rows)]
        out_data[flg] = [i in hid for i in range(n_rows)]
    _write_parquet_atomic(_table_from_pydict(out_data, pa.schema(out_fields)), output_parquet)
    f_ok, a_ok = _verify_flagged_and_audit(
        output_parquet,
        label="nc_2020_2026_early_vote_site_daily",
        flag_cols=("is_suppressed",),
        k_min=k_min,
    )
    return {
        "table": "nc_2020_2026_early_vote_site_daily",
        "k_min": k_min,
        "input_sha256": _file_sha256(input_parquet),
        "output_sha256": _file_sha256(output_parquet),
        "rows": n_rows,
        "total_small_before": len(prim_tot),
        "total_suppressed_after": len(hid_tot),
        "total_partial_tight_margins_after": tot_tight,
        "sdr_primary_before": len(prim_sdr),
        "sdr_suppressed_after": len(hid_sdr),
        "sdr_partial_tight_margins_after": sdr_tight,
        "accepted_primary_before": len(prim_acc),
        "accepted_suppressed_after": len(hid_acc),
        "accepted_partial_tight_margins_after": acc_tight,
        "flagged_gate_passed": f_ok,
        "audit_gate_passed": a_ok,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sanitize live companion Parquets (k>=11).")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("sentinel", "tx-sb1", "nc-early-vote"):
        sp = sub.add_parser(name)
        sp.add_argument("--input", type=Path, required=True)
        sp.add_argument("--output", type=Path, required=True)
        sp.add_argument("--receipt", type=Path, default=None)
        sp.add_argument("--k-min", type=int, default=DEFAULT_K11_THRESHOLD)
    args = parser.parse_args(argv)
    dispatch = {
        "sentinel": sanitize_sentinel_voter_churn,
        "tx-sb1": sanitize_tx_sb1_mail_rejections,
        "nc-early-vote": sanitize_nc_early_vote_site_daily,
    }
    receipt = dispatch[args.command](args.input, args.output, k_min=args.k_min)
    assert_no_private_leaks(receipt, label=f"{args.command}_sanitization_receipt.json")
    if args.receipt is not None:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", "utf-8")
        apply_default_file_mode(args.receipt)
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
