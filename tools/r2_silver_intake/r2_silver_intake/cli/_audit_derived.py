"""Verify disclosure controls and provenance for public derived Silver tables."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
import math
import re
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from r2_silver_intake.cli import find_forbidden_tokens
from r2_silver_intake.cli._audit_context import (
    _CONTROL_PLANE_INDEX_FILENAMES,
    ParquetInspectContext,
    _contains_silver_private,
    _is_string_like_arrow_type,
)
from r2_silver_intake.k11_strata import check_grouped_disclosure

_DERIVED_K_MIN_FLOOR = 11
_DERIVED_NON_COUNT_EXACT: frozenset[str] = frozenset(
    {
        "k_min",
        "year",
        "election_year",
        "fiscal_year",
        "p25",
        "p50",
        "p75",
        "p90",
        "version",
        "fips",
        "geoid",
        "zip",
        "zcta",
        "cd",
        "rank",
        "index",
        "ordinal",
        "tier",
    }
)
_DERIVED_NON_COUNT_GEO_RE = re.compile(r"^(?:zcta|cd)\d*$")
_DERIVED_NON_COUNT_SUFFIXES: tuple[str, ...] = (
    "_share",
    "_rate",
    "_pct",
    "_ratio",
    "_days",
    "_flag",
    "_year",
    "_id",
    "_fips",
    "_code",
    "_rank",
    "_index",
    "_ordinal",
    "_tier",
    "_version",
    "_zip",
)
_DERIVED_FLOAT_COUNT_EXACT: frozenset[str] = frozenset({"count", "n", "votes", "ballots", "voters"})
_DERIVED_FLOAT_COUNT_PREFIXES: tuple[str, ...] = (
    "stage_",
    "rej_",
    "attrition_",
    "excluded_",
    "n_",
    "ballots_",
    "voters_",
    "total_",
)
_DERIVED_FLOAT_COUNT_SUFFIXES: tuple[str, ...] = (
    "_n",
    "_count",
    "_total",
    "_tot",
    "_votes",
    "_ballots",
    "_voters",
    "_returns",
)


def _collect_present_values(sources: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> list[Any]:
    vals: list[Any] = []
    for src in sources:
        for k in keys:
            if k in src and src[k] is not None:
                vals.append(src[k])
    return vals


def _parse_finite_number(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return f


def _is_derived_count_column(col_name: str, arrow_type: pa.DataType) -> bool:
    low = col_name.strip().lower()
    if not low or low in _DERIVED_NON_COUNT_EXACT or _DERIVED_NON_COUNT_GEO_RE.match(low):
        return False
    if low.startswith("is_") or low.endswith(_DERIVED_NON_COUNT_SUFFIXES):
        return False
    # Fail closed on all non-excluded integer columns in derived tables.
    if pa.types.is_integer(arrow_type):
        return True
    if pa.types.is_floating(arrow_type) or pa.types.is_decimal(arrow_type):
        return (
            low in _DERIVED_FLOAT_COUNT_EXACT
            or low.startswith(_DERIVED_FLOAT_COUNT_PREFIXES)
            or low.endswith(_DERIVED_FLOAT_COUNT_SUFFIXES)
        )
    return False


def _small_cell_mask_and_array(
    arr: pa.Array | pa.ChunkedArray, threshold: int
) -> tuple[pa.Array | pa.ChunkedArray, pa.Array | pa.ChunkedArray]:
    """Build typed PyArrow boolean mask for ``0 < val < threshold`` without int64 overflow."""
    if pa.types.is_decimal(arr.type):
        arr = pc.cast(arr, pa.float64())
    if pa.types.is_floating(arr.type):
        zero = pa.scalar(0.0, type=arr.type)
        hi = pa.scalar(float(threshold), type=arr.type)
        mask = pc.and_(pc.and_(pc.greater(arr, zero), pc.less(arr, hi)), pc.is_finite(arr))
        return arr, mask
    if pa.types.is_unsigned_integer(arr.type):
        max_val = (1 << arr.type.bit_width) - 1
        if threshold > max_val and arr.type.bit_width < 64:
            arr = pc.cast(arr, pa.uint64())
            max_val = (1 << 64) - 1
        zero = pa.scalar(0, type=arr.type)
        if threshold > max_val:
            return arr, pc.greater(arr, zero)
        hi = pa.scalar(threshold, type=arr.type)
        return arr, pc.and_(pc.greater(arr, zero), pc.less(arr, hi))
    max_val = (1 << (arr.type.bit_width - 1)) - 1
    if threshold > max_val and arr.type.bit_width < 64:
        arr = pc.cast(arr, pa.int64())
        max_val = (1 << 63) - 1
    zero = pa.scalar(0, type=arr.type)
    if threshold > max_val:
        return arr, pc.greater(arr, zero)
    hi = pa.scalar(threshold, type=arr.type)
    return arr, pc.and_(pc.greater(arr, zero), pc.less(arr, hi))


def _nonnegative_count(values: pa.Array) -> pa.Array:
    """Use exact signed subtraction and ignore invalid inputs before the decimal cast."""
    valid = pc.greater_equal(values, pa.scalar(0, type=values.type))
    if pa.types.is_floating(values.type):
        # The upper bound is exclusive. 10**20 - 1 rounds up to 10**20 as a float.
        valid = pc.and_(valid, pc.and_(pc.is_finite(values), pc.less(values, 1e20)))
    return pc.cast(pc.if_else(valid, values, None), pa.decimal128(20, 0))


def _visible_counts(batch: pa.RecordBatch) -> Iterator[tuple[str, pa.Array]]:
    """Include mail counts a reader can recover by subtraction. Skip missing inputs."""
    columns = dict(zip(batch.schema.names, batch.columns, strict=True))
    yield from columns.items()
    for name, whole, parts in (
        (
            "remaining_attrition",
            "stage_2_issued",
            ("stage_4_returned", "stage_6b_substituted_in_person"),
        ),
        ("accepted_without_cure", "stage_7_counted", ("stage_6a_cured_accepted",)),
    ):
        if whole not in columns or any(part not in columns for part in parts):
            continue

        residual = _nonnegative_count(columns[whole])
        for part in parts:
            residual = pc.subtract_checked(residual, _nonnegative_count(columns[part]))
        yield name, residual


def _check_derived_family(ctx: ParquetInspectContext) -> None:
    """Gate 6 fail-closed disclosure-control & provenance checks for ``silver/v1/derived/``."""
    if ctx.family != "derived" or ctx.pq_path.name in _CONTROL_PLANE_INDEX_FILENAMES:
        return
    rec = ctx.receipt or {}
    extra = rec.get("extra_meta") if isinstance(rec.get("extra_meta"), Mapping) else {}
    rec_has_asserted = "asserted" in rec and rec.get("asserted") is not None
    extra_has_asserted = "asserted" in extra and extra.get("asserted") is not None
    rec_asserted = rec.get("asserted")
    extra_asserted = extra.get("asserted")
    asserted_ok = (
        (rec_has_asserted or extra_has_asserted)
        and (not rec_has_asserted or rec_asserted is False)
        and (not extra_has_asserted or extra_asserted is False)
    )
    if not asserted_ok:
        ctx.p0_failures.append({"gate": "derived_asserted_must_be_false", "file": ctx.rel})

    dc_top = (
        rec.get("disclosure_control") if isinstance(rec.get("disclosure_control"), Mapping) else {}
    )
    dc_extra = (
        extra.get("disclosure_control")
        if isinstance(extra.get("disclosure_control"), Mapping)
        else {}
    )
    dc_sources = (dc_top, rec, extra, dc_extra)
    reg_sources = (rec, extra, dc_top, dc_extra)

    k_min_vals = _collect_present_values(dc_sources, ("k_min",))
    k_min_parsed = [_parse_finite_number(v) for v in k_min_vals]
    k_min_valid_nums = [v for v in k_min_parsed if v is not None]
    k_min_meta_ok = (
        bool(k_min_vals)
        and all(v is not None for v in k_min_parsed)
        and len(set(k_min_valid_nums)) == 1
    )
    k_min_num: float | None = k_min_valid_nums[0] if k_min_meta_ok else None

    reg_vals = _collect_present_values(reg_sources, ("rule_registry", "rule_registry_version"))
    rule_reg_ok = (
        bool(reg_vals)
        and all(isinstance(v, str) and bool(v.strip()) for v in reg_vals)
        and len({v.strip() for v in reg_vals}) == 1
    )

    supp_vals = _collect_present_values(dc_sources, ("suppressed_record_share",))
    supp_parsed = [_parse_finite_number(v) for v in supp_vals]
    supp_ok = (
        bool(supp_vals)
        and all(v is not None and 0.0 <= v <= 1.0 for v in supp_parsed)
        and len({v for v in supp_parsed if v is not None}) == 1
    )

    missing_meta: list[str] = []
    if not k_min_meta_ok:
        missing_meta.append("k_min")
    if not rule_reg_ok:
        missing_meta.append("rule_registry")
    if not supp_ok:
        missing_meta.append("suppressed_record_share")
    if missing_meta:
        ctx.p0_failures.append(
            {
                "gate": "derived_missing_disclosure_metadata",
                "file": ctx.rel,
                "missing_or_invalid": missing_meta,
            }
        )
    low_k_mins = [
        raw
        for raw, parsed in zip(k_min_vals, k_min_parsed, strict=True)
        if parsed is not None and parsed < _DERIVED_K_MIN_FLOOR
    ]
    if low_k_mins:
        ctx.p0_failures.append(
            {
                "gate": "derived_k_min_below_11",
                "file": ctx.rel,
                "k_min": min(low_k_mins, key=float),
            }
        )

    ok, reason, detail = check_grouped_disclosure(ctx.pf)
    if not ok:
        ctx.p0_failures.append({"gate": reason, "file": ctx.rel, **detail})

    # Streaming small-cell disclosure scan across count columns (0 < val < effective_k_min).
    effective_k_min = (
        max(_DERIVED_K_MIN_FLOOR, int(math.ceil(k_min_num)))
        if (k_min_num is not None and k_min_num >= _DERIVED_K_MIN_FLOOR)
        else _DERIVED_K_MIN_FLOOR
    )
    count_cols = [
        c for c in ctx.data_cols if _is_derived_count_column(c, ctx.pf.schema_arrow.field(c).type)
    ]
    if count_cols and ctx.num_rows > 0:
        leak_count = 0
        leak_samples: list[dict[str, Any]] = []
        for batch in ctx.pf.iter_batches(columns=count_cols, batch_size=262_144):
            for col_name, values in _visible_counts(batch):
                arr, mask = _small_cell_mask_and_array(values, effective_k_min)
                hit_count = int(pc.sum(mask).as_py() or 0)
                if hit_count > 0:
                    leak_count += hit_count
                    if len(leak_samples) < 5:
                        bad_vals = pc.filter(arr, mask).slice(0, 5 - len(leak_samples)).to_pylist()
                        for v in bad_vals:
                            leak_samples.append({"col": col_name, "value": v})
        if leak_count > 0:
            ctx.p0_failures.append(
                {
                    "gate": "derived_small_cell_disclosure_leak",
                    "file": ctx.rel,
                    "k_min_threshold": effective_k_min,
                    "leak_count": leak_count,
                    "samples": leak_samples[:5],
                }
            )

    # Zero forbidden tokens or "silver_private" substrings in receipt OR sampled string columns.
    rec_leaks = find_forbidden_tokens(rec, path=f"$.derived[{ctx.rel}]")
    rec_has_priv = _contains_silver_private(rec)
    data_leaks: list[str] = []
    data_has_priv = False
    str_cols = [
        name
        for name in ctx.col_names
        if _is_string_like_arrow_type(ctx.pf.schema_arrow.field(name).type)
    ]
    if str_cols and ctx.num_rows > 0 and ctx.pf.num_row_groups > 0:
        sample_chunks: list[dict[str, list[Any]]] = []
        rg0 = ctx.pf.read_row_group(0, columns=str_cols)
        sample_chunks.append(rg0.slice(0, min(256, rg0.num_rows)).to_pydict())
        if ctx.pf.num_row_groups > 1:
            extra_rgs = list(range(1, ctx.pf.num_row_groups))
            step = max(len(extra_rgs) // 8, 1)
            for rg_idx in extra_rgs[::step][:8]:
                tbl = ctx.pf.read_row_group(rg_idx, columns=str_cols)
                if tbl.num_rows > 0:
                    sample_chunks.append(tbl.slice(0, min(32, tbl.num_rows)).to_pydict())
        for chunk in sample_chunks:
            for col_name, vals in chunk.items():
                for idx, val in enumerate(vals):
                    if not isinstance(val, str) or not val:
                        continue
                    if "silver_private" in val.lower():
                        data_has_priv = True
                        if len(data_leaks) < 5:
                            data_leaks.append(f"$.{col_name}[{idx}]:silver_private")
                    toks = find_forbidden_tokens(val, path=f"$.{col_name}[{idx}]")
                    if toks and len(data_leaks) < 5:
                        data_leaks.extend(toks[: 5 - len(data_leaks)])
    if rec_leaks or rec_has_priv or data_leaks or data_has_priv:
        ctx.p0_failures.append(
            {
                "gate": "derived_provenance_path_leak",
                "file": ctx.rel,
                "receipt_silver_private": rec_has_priv,
                "data_silver_private": data_has_priv,
                "hits": (rec_leaks + data_leaks)[:5],
            }
        )
