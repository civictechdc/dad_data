"""Strict k>=11 dual-complement 5-margin sanitizer for NC early-vote site daily data."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.k11_strata import DEFAULT_K11_THRESHOLD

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


def _pos_slack_bad(vals: Sequence[int], hid_ids: Sequence[int], k_min: int) -> bool:
    """True when positive hidden cells leave ``<= k_min`` slack (or form a singleton)."""
    pos = [vals[i] for i in hid_ids if vals[i] > 0]
    if not pos:
        return False
    return len(pos) == 1 or (sum(pos) - (len(pos) - 1)) <= k_min


def _build_nc_margins(
    data: dict[str, list[Any]], n_rows: int
) -> list[tuple[str, dict[Any, list[int]]]]:
    specs: tuple[tuple[str, Callable[[int], Any]], ...] = (
        (
            "site",
            lambda i: (data["county_fips_2022"][i], data["election_dt"][i], data["site_name"][i]),
        ),
        (
            "day",
            lambda i: (
                data["county_fips_2022"][i],
                data["election_dt"][i],
                data["ballot_rtn_dt"][i],
            ),
        ),
        ("county_elec", lambda i: (data["county_fips_2022"][i], data["election_dt"][i])),
        ("state_day", lambda i: (data["election_dt"][i], data["ballot_rtn_dt"][i])),
        ("state_elec", lambda i: (data["election_dt"][i],)),
    )
    out: list[tuple[str, dict[Any, list[int]]]] = []
    for name, key_fn in specs:
        grp: dict[Any, list[int]] = defaultdict(list)
        for i in range(n_rows):
            grp[key_fn(i)].append(i)
        out.append((name, grp))
    return out


def _close_total_margins(
    tot: list[int],
    margins: Sequence[tuple[str, dict[Any, list[int]]]],
    initial_hidden: set[int],
    *,
    k_min: int,
) -> set[int]:
    """Close ``total_checkins`` using positive-only companions across all 5 margins."""
    hidden = set(initial_hidden)
    changed = True
    while changed:
        changed = False
        for _, grp in margins:
            for idxs in grp.values():
                while True:
                    hid = [i for i in idxs if i in hidden]
                    if not hid or not _pos_slack_bad(tot, hid, k_min):
                        break
                    cands = [i for i in idxs if i not in hidden and tot[i] > 0]
                    if not cands:
                        break
                    hidden.add(min(cands, key=lambda i: (tot[i], i)))
                    changed = True
    return hidden


def _close_dual_sub_margins(
    sub: list[int],
    comp: list[int],
    hid_tot: set[int],
    margins: Sequence[tuple[str, dict[Any, list[int]]]],
    initial_hidden: set[int],
    *,
    k_min: int,
) -> set[int]:
    """Close ``(sub, tot - sub)`` jointly; hide whole margin if unclosable."""
    hidden = set(initial_hidden)
    changed = True
    while changed:
        changed = False
        for _, grp in margins:
            for idxs in grp.values():
                while True:
                    hid = [i for i in idxs if i in hidden]
                    if not hid or len(hid) == len(idxs) or not _pos_slack_bad(sub, hid, k_min):
                        break
                    cands = [i for i in idxs if i not in hidden and sub[i] > 0]
                    if not cands:
                        hidden.update(idxs)
                        changed = True
                        break
                    hidden.add(min(cands, key=lambda i: (sub[i], i)))
                    changed = True
                while True:
                    hid = [i for i in idxs if i in hidden]
                    if not hid or len(hid) == len(idxs):
                        break
                    vis_hid = [i for i in hid if i not in hid_tot]
                    if not _pos_slack_bad(comp, hid, k_min) and not _pos_slack_bad(
                        comp, vis_hid, k_min
                    ):
                        break
                    cands = [i for i in idxs if i not in hidden and comp[i] > 0]
                    if not cands:
                        hidden.update(idxs)
                        changed = True
                        break
                    hidden.add(min(cands, key=lambda i: (comp[i], sub[i], i)))
                    changed = True
    return hidden


def _audit_partial_nc_margins(
    vals: list[int],
    hidden: set[int],
    margins: Sequence[tuple[str, dict[Any, list[int]]]],
    *,
    k_min: int,
    comp: list[int] | None = None,
    hid_tot: set[int] | None = None,
) -> tuple[int, int, int]:
    sub_bad = comp_bad = vis_comp_bad = 0
    for _, grp in margins:
        for idxs in grp.values():
            hid = [i for i in idxs if i in hidden]
            if not hid or len(hid) == len(idxs):
                continue
            if _pos_slack_bad(vals, hid, k_min):
                sub_bad += 1
            if comp is not None:
                if _pos_slack_bad(comp, hid, k_min):
                    comp_bad += 1
                if hid_tot is not None:
                    vis_hid = [i for i in hid if i not in hid_tot]
                    if _pos_slack_bad(comp, vis_hid, k_min):
                        vis_comp_bad += 1
    return sub_bad, comp_bad, vis_comp_bad


def _audit_nc_parent_whole_margins(
    tot: list[int],
    hidden: set[int],
    margins: Sequence[tuple[str, dict[Any, list[int]]]],
    *,
    k_min: int,
    parent_names: frozenset[str] = frozenset({"county_elec", "state_elec"}),
) -> int:
    return sum(
        1
        for name, grp in margins
        if name in parent_names
        for idxs in grp.values()
        if (hid := [i for i in idxs if i in hidden]) and _pos_slack_bad(tot, hid, k_min)
    )


def sanitize_nc_early_vote_site_daily(
    input_parquet: Path,
    output_parquet: Path,
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
    validate_k_min: Callable[[int], int],
    as_optional_int: Callable[[Any, str, int], int | None],
    write_parquet_atomic: Callable[[pa.Table, Path], None],
    verify_flagged_and_audit: Callable[..., tuple[bool, bool]],
    file_sha256: Callable[[Path], str],
) -> dict[str, Any]:
    """Apply direct, within-row, and 5-margin dual-complement k>=11 closure to NC daily rows."""
    k_min = validate_k_min(k_min)
    in_table = pq.read_table(input_parquet)
    missing = [c for c in _NC_REQUIRED_COLS if c not in in_table.column_names]
    if missing:
        raise ValueError(f"nc_2020_2026_early_vote_site_daily: missing required columns {missing}")
    n_rows, data = in_table.num_rows, in_table.to_pydict()
    for c in _NC_FLAG_COLS:
        if c in data:
            raise ValueError(f"nc_2020_2026_early_vote_site_daily: flag column {c!r} exists")
    parsed = {c: [as_optional_int(v, c, i) for i, v in enumerate(data[c])] for c in _NC_COUNT_COLS}
    if any(v is None for vals in parsed.values() for v in vals):
        raise ValueError("nc_2020_2026_early_vote_site_daily: expected unsuppressed integer inputs")
    tot_i, sdr_i, acc_i = ([int(v) for v in parsed[c] if v is not None] for c in _NC_COUNT_COLS)
    for i in range(n_rows):
        if sdr_i[i] > tot_i[i] or acc_i[i] > tot_i[i]:
            raise ValueError(f"nc_2020_2026_early_vote_site_daily row {i}: subcount > total")

    nsdr_i = [tot_i[i] - sdr_i[i] for i in range(n_rows)]
    uacc_i = [tot_i[i] - acc_i[i] for i in range(n_rows)]
    margins = _build_nc_margins(data, n_rows)

    prim_tot = {i for i in range(n_rows) if 0 < tot_i[i] < k_min}
    prim_sdr = {i for i in range(n_rows) if 0 < sdr_i[i] < k_min or 0 < nsdr_i[i] < k_min}
    prim_acc = {i for i in range(n_rows) if 0 < acc_i[i] < k_min or 0 < uacc_i[i] < k_min}

    hid_tot = _close_total_margins(tot_i, margins, prim_tot, k_min=k_min)
    hid_sdr = _close_dual_sub_margins(
        sdr_i, nsdr_i, hid_tot, margins, hid_tot | prim_sdr, k_min=k_min
    )
    hid_acc = _close_dual_sub_margins(
        acc_i, uacc_i, hid_tot, margins, hid_tot | prim_acc, k_min=k_min
    )

    tot_tight, _, _ = _audit_partial_nc_margins(tot_i, hid_tot, margins, k_min=k_min)
    tot_parent_bad = _audit_nc_parent_whole_margins(tot_i, hid_tot, margins, k_min=k_min)
    sdr_sub_bad, sdr_comp_bad, sdr_vis_bad = _audit_partial_nc_margins(
        sdr_i, hid_sdr, margins, k_min=k_min, comp=nsdr_i, hid_tot=hid_tot
    )
    acc_sub_bad, acc_comp_bad, acc_vis_bad = _audit_partial_nc_margins(
        acc_i, hid_acc, margins, k_min=k_min, comp=uacc_i, hid_tot=hid_tot
    )
    if (
        tot_tight
        or tot_parent_bad
        or sdr_sub_bad
        or sdr_comp_bad
        or sdr_vis_bad
        or acc_sub_bad
        or acc_comp_bad
        or acc_vis_bad
    ):
        raise RuntimeError(
            "nc_2020_2026_early_vote_site_daily: unclosed margins "
            f"(tot={tot_tight}/{tot_parent_bad}, "
            f"sdr={sdr_sub_bad}/{sdr_comp_bad}/{sdr_vis_bad}, "
            f"acc={acc_sub_bad}/{acc_comp_bad}/{acc_vis_bad})"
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
    out_table = pa.Table.from_arrays(
        [pa.array(out_data[f.name], type=f.type) for f in out_fields], schema=pa.schema(out_fields)
    )
    write_parquet_atomic(out_table, output_parquet)
    f_ok, a_ok = verify_flagged_and_audit(
        output_parquet,
        label="nc_2020_2026_early_vote_site_daily",
        flag_cols=_NC_FLAG_COLS,
        k_min=k_min,
    )
    return {
        "table": "nc_2020_2026_early_vote_site_daily",
        "k_min": k_min,
        "input_sha256": file_sha256(input_parquet),
        "output_sha256": file_sha256(output_parquet),
        "rows": n_rows,
        "total_small_before": len(prim_tot),
        "total_suppressed_after": len(hid_tot),
        "total_partial_tight_margins_after": tot_tight,
        "total_parent_whole_tight_margins_after": tot_parent_bad,
        "sdr_primary_before": len(prim_sdr),
        "sdr_suppressed_after": len(hid_sdr),
        "sdr_partial_tight_margins_after": sdr_sub_bad,
        "sdr_complement_tight_margins_after": sdr_comp_bad,
        "sdr_visible_total_complement_tight_margins_after": sdr_vis_bad,
        "accepted_primary_before": len(prim_acc),
        "accepted_suppressed_after": len(hid_acc),
        "accepted_partial_tight_margins_after": acc_sub_bad,
        "accepted_complement_tight_margins_after": acc_comp_bad,
        "accepted_visible_total_complement_tight_margins_after": acc_vis_bad,
        "flagged_gate_passed": f_ok,
        "audit_gate_passed": a_ok,
    }
