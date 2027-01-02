"""Strict k>=11 stage, pre-masked singleton, all-hidden total, and cross-stage TX SB1 sanitizer."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.k11_strata import DEFAULT_K11_THRESHOLD

_TX_CE_KEYS = ("Year", "county_fips_2022", "election_label")
_TX_GROUP_KEYS = ("Year", "county_fips_2022", "election_label", "record_stage")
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


def _needs_strict_slack(residual: int, n_sup: int, k_min: int) -> bool:
    if n_sup == 0:
        return False
    if n_sup == 1:
        return True
    return residual > 0 and (residual - (n_sup - 1)) <= k_min


def _close_tx_cross_stage_funnels(
    data: dict[str, list[Any]],
    groups: dict[tuple[Any, ...], list[int]],
    counts: list[int | None],
    totals: list[int | None],
    sup: list[bool],
    mask_total_rows: list[bool],
    *,
    k_min: int,
) -> int:
    """Mask TX funnel stages when cross-stage diffs or suppressed bounds leak <k_min."""
    by_ce: dict[tuple[Any, ...], dict[str, list[int]]] = defaultdict(dict)
    for idxs in groups.values():
        first = idxs[0]
        by_ce[tuple(data[k][first] for k in _TX_CE_KEYS)][str(data["record_stage"][first])] = idxs

    def _vis_tot(stage_map: dict[str, list[int]], stage: str) -> int | None:
        idxs = stage_map.get(stage)
        if not idxs or mask_total_rows[idxs[0]]:
            return None
        return totals[idxs[0]]

    def _mask_stage(stage_map: dict[str, list[int]], stage: str) -> bool:
        idxs = stage_map.get(stage)
        if not idxs:
            return False
        hit = False
        for i in idxs:
            if not mask_total_rows[i] or not sup[i]:
                mask_total_rows[i] = True
                sup[i] = True
                hit = True
        return hit

    masked_stages = 0
    changed = True
    while changed:
        changed = False
        for stage_map in by_ce.values():
            req = _vis_tot(stage_map, "application_requested")
            acc = _vis_tot(stage_map, "ballot_accepted")
            arej = _vis_tot(stage_map, "application_rejected")
            brej = _vis_tot(stage_map, "ballot_rejected")
            if req is None:
                continue
            if acc is not None:
                diff = req - acc
                if 0 < diff < k_min and _mask_stage(stage_map, "ballot_accepted"):
                    masked_stages += 1
                    changed = True
                    continue
                for rej_s, oth_v in (("application_rejected", brej), ("ballot_rejected", arej)):
                    r_idxs = stage_map.get(rej_s)
                    if not r_idxs or _vis_tot(stage_map, rej_s) is not None:
                        continue
                    n_sup_r = sum(sup[i] for i in r_idxs)
                    pub_r = sum(counts[i] or 0 for i in r_idxs if not sup[i])
                    upper = diff - (oth_v or 0) - pub_r
                    if n_sup_r > 0 and upper > 0 and _needs_strict_slack(upper, n_sup_r, k_min):
                        if _mask_stage(stage_map, "ballot_accepted"):
                            masked_stages += 1
                            changed = True
                            break
                if changed:
                    continue
                masked_rej = [
                    s
                    for s in ("application_rejected", "ballot_rejected")
                    if s in stage_map and _vis_tot(stage_map, s) is None
                ]
                n_sup_joint = sum(sum(sup[i] for i in stage_map[s]) for s in masked_rej)
                pub_joint = sum(
                    counts[i] or 0 for s in masked_rej for i in stage_map[s] if not sup[i]
                )
                upper_joint = diff - (arej or 0) - (brej or 0) - pub_joint
                if (
                    n_sup_joint > 0
                    and upper_joint > 0
                    and _needs_strict_slack(upper_joint, n_sup_joint, k_min)
                ):
                    if _mask_stage(stage_map, "ballot_accepted"):
                        masked_stages += 1
                        changed = True
                        continue
            for rej_s, rej_v in (("application_rejected", arej), ("ballot_rejected", brej)):
                if rej_v is not None and 0 < req - rej_v < k_min:
                    if _mask_stage(stage_map, rej_s):
                        masked_stages += 1
                        changed = True
                        break
            if changed:
                continue
            for parts, target in (
                ((acc, arej, brej), "ballot_accepted"),
                ((acc, brej), "ballot_accepted"),
                ((acc, arej), "ballot_accepted"),
                ((arej, brej), "ballot_rejected"),
            ):
                if all(v is not None for v in parts):
                    rem = req - sum(int(v) for v in parts if v is not None)
                    if 0 < rem < k_min and _mask_stage(stage_map, target):
                        masked_stages += 1
                        changed = True
                        break
            if changed:
                continue
            downstream = ("ballot_accepted", "ballot_rejected", "application_rejected")
            n_sup_down = sum(sup[i] for s in downstream for i in stage_map.get(s, ()))
            if n_sup_down > 0:
                vis_down = sum(
                    vt
                    if (vt := _vis_tot(stage_map, s)) is not None
                    else sum(counts[i] or 0 for i in stage_map[s] if not sup[i])
                    for s in downstream
                    if s in stage_map
                )
                upper_down = req - vis_down
                if upper_down <= 0 or _needs_strict_slack(upper_down, n_sup_down, k_min):
                    vis_stage = next(
                        (s for s in downstream if _vis_tot(stage_map, s) is not None), None
                    )
                    target = vis_stage if vis_stage is not None else "application_requested"
                    if _mask_stage(stage_map, target):
                        masked_stages += 1
                        changed = True
                        continue
    return masked_stages


def sanitize_tx_sb1_mail_rejections(
    input_parquet: Path,
    output_parquet: Path,
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
    validate_k_min: Callable[[int], int],
    as_optional_int: Callable[[Any, str, int], int | None],
    as_required_bool: Callable[[Any, str, int], bool],
    validate_unit_rate: Callable[[Any, str, int], float | None],
    write_parquet_atomic: Callable[[pa.Table, Path], None],
    verify_flagged_and_audit: Callable[..., tuple[bool, bool]],
    file_sha256: Callable[[Path], str],
) -> dict[str, Any]:
    """Close strict ``<= k_min`` slack, pre-masked singletons, totals, and cross-stage leaks."""
    k_min = validate_k_min(k_min)
    in_table = pq.read_table(input_parquet)
    missing = [c for c in _TX_REQUIRED_COLS if c not in in_table.column_names]
    if missing:
        raise ValueError(f"tx_sb1_mail_rejections_county: missing required columns {missing}")
    n_rows, data = in_table.num_rows, in_table.to_pydict()
    sup = [
        as_required_bool(v, "is_k11_suppressed", i) for i, v in enumerate(data["is_k11_suppressed"])
    ]
    orig_sup_rows = sum(sup)
    counts = [as_optional_int(v, "record_count", i) for i, v in enumerate(data["record_count"])]
    totals = [
        as_optional_int(v, "county_stage_total", i)
        for i, v in enumerate(data["county_stage_total"])
    ]
    shares = [
        validate_unit_rate(v, "share_of_stage_total", i)
        for i, v in enumerate(data["share_of_stage_total"])
    ]
    reasons = [str(v) if v is not None else "none" for v in data["suppression_reason"]]

    groups: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for i in range(n_rows):
        groups[tuple(data[k][i] for k in _TX_GROUP_KEYS)].append(i)

    def _pick_key(i: int) -> tuple[int, str, str, int]:
        return (counts[i] or 0, str(data["reject_category"][i]), str(data["reject_reason"][i]), i)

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
        elif tot is None:
            if sum(sup[i] for i in idxs) == 1:
                cands = [i for i in idxs if not sup[i] and (counts[i] or 0) > 0]
                if cands:
                    sup[min(cands, key=_pick_key)] = True
                    comp_added += 1
        else:
            while (n_sup := sum(sup[i] for i in idxs)) > 0:
                pub_sum = sum(counts[i] or 0 for i in idxs if not sup[i])
                rem = tot - pub_sum
                if rem < 0:
                    raise ValueError(f"tx_sb1_mail_rejections_county: negative residual for {gk}")
                if not _needs_strict_slack(rem, n_sup, k_min) and not (rem == 0 and pub_sum > 0):
                    break
                cands = [i for i in idxs if not sup[i] and (counts[i] or 0) > 0]
                if not cands:
                    hide_total = True
                    break
                sup[min(cands, key=_pick_key)] = True
                comp_added += 1

        if tot is not None and all(sup[i] for i in idxs):
            hide_total = True
            all_hidden_totals_masked += 1
        if hide_total and tot is not None:
            newly_masked_total_groups += 1
            for i in idxs:
                mask_total_rows[i] = True

    cross_stage_masked = _close_tx_cross_stage_funnels(
        data, groups, counts, totals, sup, mask_total_rows, k_min=k_min
    )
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
    out_table = pa.Table.from_arrays(
        [pa.array(out_data[f.name], type=f.type) for f in in_table.schema], schema=in_table.schema
    )
    write_parquet_atomic(out_table, output_parquet)
    f_ok, a_ok = verify_flagged_and_audit(
        output_parquet,
        label="tx_sb1_mail_rejections_county",
        flag_cols=("is_k11_suppressed",),
        k_min=k_min,
    )
    return {
        "table": "tx_sb1_mail_rejections_county",
        "k_min": k_min,
        "input_sha256": file_sha256(input_parquet),
        "output_sha256": file_sha256(output_parquet),
        "rows": n_rows,
        "suppressed_rows_before": orig_sup_rows,
        "suppressed_rows_after": sum(sup),
        "newly_suppressed_rows": sum(sup) - orig_sup_rows,
        "primary_added": primary_added,
        "complementary_added": comp_added,
        "cross_stage_masked": cross_stage_masked,
        "masked_total_groups_before": orig_masked_groups,
        "newly_masked_total_groups": newly_masked_total_groups + cross_stage_masked,
        "all_hidden_totals_masked": all_hidden_totals_masked,
        "flagged_gate_passed": f_ok,
        "audit_gate_passed": a_ok,
    }
