"""Deterministic k>=11 sanitizers for legacy live companion Parquets (dd-9l5y).

Supports three companion schemas without inventing values or modifying non-leaky rows:
1. ``sentinel_voter_churn_k11``: strict ``<= k_min`` overall-vs-dim slack closure, overall
   suppression cascade, ``county_t0_total`` closure, and Attack A/B joint hidden-transition slack.
2. ``tx_sb1_mail_rejections_county``: delegated to ``_sanitize_tx_sb1``.
3. ``nc_2020_2026_early_vote_site_daily``: delegated to ``_sanitize_nc_early_vote``.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Sequence
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli._sanitize_nc_early_vote import (
    sanitize_nc_early_vote_site_daily as _sanitize_nc_impl,
)
from r2_silver_intake.cli._sanitize_tx_sb1 import (
    sanitize_tx_sb1_mail_rejections as _sanitize_tx_impl,
)
from r2_silver_intake.cli.k11_disclosure_audit import audit_k11_small_cell_disclosure
from r2_silver_intake.io_utils import apply_default_file_mode
from r2_silver_intake.k11_companion_gates import is_removal_transition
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


def _as_required_bool(val: Any, col: str, row_idx: int) -> bool:
    if not isinstance(val, bool):
        raise ValueError(f"{col} row {row_idx}: expected non-null bool, got {val!r}")
    return val


def _validate_unit_rate(val: Any, col: str, row_idx: int) -> float | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{col} row {row_idx}: expected float or null, got {val!r}")
    fval = float(val)
    if not math.isfinite(fval) or fval < 0.0 or fval > 1.0:
        raise ValueError(f"{col} row {row_idx}: rate/share out of [0, 1]: {val!r}")
    return fval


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
    sup = [_as_required_bool(v, "is_suppressed", i) for i, v in enumerate(data["is_suppressed"])]
    orig_sup_rows = sum(sup)
    counts = [_as_optional_int(v, "voter_count", i) for i, v in enumerate(data["voter_count"])]
    t0_vals = [
        _as_optional_int(v, "county_t0_total", i) for i, v in enumerate(data["county_t0_total"])
    ]
    rates = [
        _validate_unit_rate(v, "voter_churn_rate", i)
        for i, v in enumerate(data["voter_churn_rate"])
    ]
    dims = [str(v) for v in data["stratification_dim"]]
    strata = [str(v) for v in data["stratum_value"]]

    for i in range(n_rows):
        if rates[i] is not None and (
            sup[i] or t0_vals[i] is None or str(data["cohort_group"][i]) == "t1_entrants"
        ):
            raise ValueError(f"sentinel_voter_churn_k11 row {i}: invalid non-null voter_churn_rate")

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
        if casc := _propagate_hidden_overall():
            overall_cascaded += casc
            changed = True

        for (sk, _), idxs in sorted(dim_groups.items()):
            oi = overall_idx.get(sk)
            if oi is None:
                raise ValueError(f"sentinel_voter_churn_k11: missing overall row for slice {sk}")
            if sup[oi] or counts[oi] is None:
                continue
            ov_val = counts[oi]
            while (n_sup := sum(sup[i] for i in idxs)) > 0:
                pub_sum = sum(counts[i] or 0 for i in idxs if not sup[i])
                rem = ov_val - pub_sum
                if rem < 0:
                    raise ValueError(f"sentinel_voter_churn_k11: negative dim residual for {sk}")
                if rem == 0 and pub_sum > 0:
                    raise ValueError(f"sentinel_voter_churn_k11: zero dim residual for {sk}")
                if not _needs_strict_slack(rem, n_sup, k_min):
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

        if casc := _propagate_hidden_overall():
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
                pub_sum = sum(counts[i] or 0 for i in idxs if not sup[i])
                rem = t0 - pub_sum
                if rem < 0:
                    raise ValueError(f"sentinel_voter_churn_k11: negative t0 residual for {ck}")
                sum_lb = sum(_max_lb(slice_keys[i]) for i in hid)
                if (
                    not _needs_strict_slack(rem, len(hid), k_min)
                    and not _needs_strict_slack(rem, sum_lb, k_min)
                    and not (rem == 0 and pub_sum > 0)
                ):
                    break
                cands = [i for i in idxs if not sup[i] and (counts[i] or 0) > 0]
                if not cands:
                    masked_total_counties.add(ck)
                    changed = True
                    break
                pick = min(
                    cands,
                    key=lambda i: (
                        1 if is_removal_transition(str(data["status_transition"][i])) else 0,
                        counts[i] or 0,
                        str(data["status_transition"][i]),
                        i,
                    ),
                )
                sup[pick] = True
                t0_comp_added += 1
                changed = True
            if ck in masked_total_counties:
                continue
            rem_idxs = [i for i in idxs if is_removal_transition(str(data["status_transition"][i]))]
            non_rem_idxs = [
                i for i in idxs if not is_removal_transition(str(data["status_transition"][i]))
            ]
            for half_idxs, other_idxs in ((rem_idxs, non_rem_idxs), (non_rem_idxs, rem_idxs)):
                if ck in masked_total_counties:
                    break
                while sup_half := [i for i in half_idxs if sup[i]]:
                    other_sup = any(sup[i] for i in other_idxs)
                    pub_sum = sum(counts[i] or 0 for i in idxs if not sup[i])
                    half_lb = (
                        t0 - pub_sum
                        if not other_sup
                        else sum(counts[i] for i in sup_half if counts[i] is not None)
                    )
                    sum_lb = sum(_max_lb(slice_keys[i]) for i in sup_half)
                    if (
                        len(sup_half) >= 2
                        and half_lb > 0
                        and not _needs_strict_slack(half_lb, len(sup_half), k_min)
                        and not _needs_strict_slack(half_lb, sum_lb, k_min)
                    ):
                        break
                    half_cands = [i for i in half_idxs if not sup[i] and (counts[i] or 0) > 0]
                    if not half_cands:
                        masked_total_counties.add(ck)
                        changed = True
                        break
                    pick_half = min(
                        half_cands,
                        key=lambda i: (counts[i] or 0, str(data["status_transition"][i]), i),
                    )
                    sup[pick_half] = True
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
    """Sanitize TX SB1 mail rejection counts via ``_sanitize_tx_sb1``."""
    return _sanitize_tx_impl(
        input_parquet,
        output_parquet,
        k_min=k_min,
        validate_k_min=_validate_k_min,
        as_optional_int=_as_optional_int,
        as_required_bool=_as_required_bool,
        validate_unit_rate=_validate_unit_rate,
        write_parquet_atomic=_write_parquet_atomic,
        verify_flagged_and_audit=_verify_flagged_and_audit,
        file_sha256=_file_sha256,
    )


def sanitize_nc_early_vote_site_daily(
    input_parquet: Path, output_parquet: Path, *, k_min: int = DEFAULT_K11_THRESHOLD
) -> dict[str, Any]:
    """Sanitize NC daily early-vote counts via ``_sanitize_nc_early_vote``."""
    return _sanitize_nc_impl(
        input_parquet,
        output_parquet,
        k_min=k_min,
        validate_k_min=_validate_k_min,
        as_optional_int=_as_optional_int,
        write_parquet_atomic=_write_parquet_atomic,
        verify_flagged_and_audit=_verify_flagged_and_audit,
        file_sha256=_file_sha256,
    )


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
