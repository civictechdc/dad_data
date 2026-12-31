"""Independent zero-shared-code cross-snapshot & protected=12 attacker for Partner Kit.

Verifies without importing internal suppression helpers:
1. ``protected = 12 (11 + 1)`` cohort/status splits against EAVS ``A1a``/``A1b``/``A1c`` and
   ``T_full - A1a`` external margins across ``t0_panel`` and ``t1_entrants``.
2. Multi-snapshot ``(t0, t_i)`` vs ``(t0, t_j)`` cumulative hidden-delta differencing attacks
   (direct delta in ``1..10``, Wave 1C Repro A newly appearing rare transition, Wave 1C Repro B
   non-adjacent residual delta, asymmetric ``county_t0_total`` exposure, and 2D table deltas).
3. Randomized multi-snapshot adversarial fuzzing with zero leaks.
"""

from __future__ import annotations

import csv
from pathlib import Path
import random
from typing import Any

import pyarrow.parquet as pq
import pytest

from cross_snapshot_suppression import PartnerSnapshotInput, suppress_partner_snapshot_series
import export_partner_churn as kit


def _write_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    fields = ["voter_id", "county_fips_2022", "registration_status", "confidential_ind"]
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    return path


def _voter(vid: str, status: str, *, county: str = "49001", prot: bool = False) -> dict[str, str]:
    return {
        "voter_id": vid,
        "county_fips_2022": county,
        "registration_status": status,
        "confidential_ind": "Y" if prot else "N",
    }


def _check_external_margin_leak(
    *,
    label: str,
    rows: list[dict[str, Any]],
    t_ext: int,
    n_prot_margin: int,
    pred: Any,
    min_k: int = 11,
) -> list[str]:
    """Independent external-margin subtraction oracle."""
    if not (1 <= n_prot_margin < min_k):
        return []
    matched = [r for r in rows if pred(r)]
    if not matched:
        return [f"{label}:no_rows_blackout_missing(n_prot={n_prot_margin})"]
    pub_sum = sum(int(r["voter_count"]) for r in matched if r["voter_count"] is not None)
    hidden = [r for r in matched if r["is_suppressed"]]
    if not hidden:
        return [f"{label}:exact_leak={t_ext - pub_sum}(n_prot={n_prot_margin})"]
    # Conservative lower bound >= 1 per hidden row.
    slack = (t_ext - pub_sum) - len(hidden)
    if slack < min_k:
        return [f"{label}:slack_leak={slack}<{min_k}(n_prot={n_prot_margin})"]
    return []


def test_attacker_catches_prefixed_protected_12_split_oracle() -> None:
    """Negative control: verify our external-margin oracle flags unshielded 11+1 leaks."""
    unshielded = [
        {
            "cohort_group": "t0_panel",
            "status_transition": "active_to_active",
            "voter_count": 50,
            "is_suppressed": False,
        },
        {
            "cohort_group": "t0_panel",
            "status_transition": "inactive_to_inactive",
            "voter_count": 20,
            "is_suppressed": False,
        },
        {
            "cohort_group": "t0_panel",
            "status_transition": "removed_to_removed",
            "voter_count": 20,
            "is_suppressed": False,
        },
    ]
    leaks = _check_external_margin_leak(
        label="EAVS_A1a",
        rows=unshielded,
        t_ext=71,
        n_prot_margin=1,
        pred=lambda r: (
            r["cohort_group"] == "t0_panel"
            and r["status_transition"].startswith(("active_to_", "inactive_to_"))
        ),
    )
    assert leaks == ["EAVS_A1a:exact_leak=1(n_prot=1)"]


@pytest.mark.parametrize(
    ("case_id", "prot_pairs", "check_label", "n_prot_margin", "t_ext", "pred"),
    [
        # P1: 11 protected REMOVED + 1 protected ACTIVE (total protected t0 = 12)
        (
            "p1_11rem_1act",
            [("REMOVED", "REMOVED")] * 11 + [("ACTIVE", "ACTIVE")],
            "EAVS_A1a_t0_reg",
            1,
            71,
            lambda r: (
                r["cohort_group"] == "t0_panel"
                and r["status_transition"].startswith(("active_to_", "inactive_to_"))
            ),
        ),
        # P2: 11 protected ACTIVE + 1 protected REMOVED (total protected t0 = 12)
        (
            "p2_11act_1rem",
            [("ACTIVE", "ACTIVE")] * 11 + [("REMOVED", "REMOVED")],
            "file_minus_A1a_t0_rem",
            1,
            21,
            lambda r: (
                r["cohort_group"] == "t0_panel" and r["status_transition"].startswith("removed_to_")
            ),
        ),
        # P3: 11 protected ACTIVE + 1 protected INACTIVE (total protected t0 = 12)
        (
            "p3_11act_1inact",
            [("ACTIVE", "ACTIVE")] * 11 + [("INACTIVE", "INACTIVE")],
            "EAVS_A1c_t0_inact",
            1,
            21,
            lambda r: (
                r["cohort_group"] == "t0_panel"
                and r["status_transition"].startswith("inactive_to_")
            ),
        ),
        # P3b: 11 protected active->active + 1 protected active->inactive (t1 status split!)
        (
            "p3b_11aa_1ai",
            [("ACTIVE", "ACTIVE")] * 11 + [("ACTIVE", "INACTIVE")],
            "EAVS_A1c_t1_inact",
            1,
            21,
            lambda r: (
                r["cohort_group"] == "t0_panel" and r["status_transition"].endswith("_to_inactive")
            ),
        ),
    ],
)
def test_protected_12_split_subcohorts_zero_external_margin_leaks(
    tmp_path: Path,
    case_id: str,
    prot_pairs: list[tuple[str, str]],
    check_label: str,
    n_prot_margin: int,
    t_ext: int,
    pred: Any,
) -> None:
    """Close protected = 12 (11 + 1) across EAVS A1a/A1b/A1c and removed margins."""
    t0: list[dict[str, str]] = (
        [_voter(f"PA{i}", "ACTIVE") for i in range(50)]
        + [_voter(f"PI{i}", "INACTIVE") for i in range(20)]
        + [_voter(f"PR{i}", "REMOVED") for i in range(20)]
    )
    t1: list[dict[str, str]] = list(t0)
    for idx, (s0, s1) in enumerate(prot_pairs):
        t0.append(_voter(f"PROT{idx}", s0, prot=True))
        t1.append(_voter(f"PROT{idx}", s1, prot=True))

    res = kit.export_partner_churn(
        _write_csv(tmp_path / f"{case_id}_t0.csv", t0),
        _write_csv(tmp_path / f"{case_id}_t1.csv", t1),
        tmp_path / f"out_{case_id}",
        state_abbr="UT",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
    )
    rows = pq.read_table(res.parquets["county_status_transitions"]).to_pylist()
    assert all(r["county_t0_total"] is None for r in rows), f"{case_id} leaked county_t0_total"
    if case_id == "p3b_11aa_1ai":
        # 11 AA + 1 AI with zero public flow transitions must black out t0_panel completely.
        assert [r for r in rows if r["cohort_group"] == "t0_panel"] == []
        return
    leaks = _check_external_margin_leak(
        label=check_label,
        rows=rows,
        t_ext=t_ext,
        n_prot_margin=n_prot_margin,
        pred=pred,
    )
    assert not leaks, f"{case_id} leaked: {leaks}"


def test_protected_12_t1_entrants_split_blocks_inactive_entrant_leak(tmp_path: Path) -> None:
    """11 protected new_active + 1 protected new_inactive must shield new_inactive."""
    t0 = [_voter(f"BASE{i}", "ACTIVE") for i in range(40)]
    t1 = (
        list(t0)
        + [_voter(f"EA{i}", "ACTIVE") for i in range(20)]
        + [_voter(f"EI{i}", "INACTIVE") for i in range(20)]
        + [_voter(f"PA{i}", "ACTIVE", prot=True) for i in range(11)]
        + [_voter("PI0", "INACTIVE", prot=True)]
    )
    res = kit.export_partner_churn(
        _write_csv(tmp_path / "ent_t0.csv", t0),
        _write_csv(tmp_path / "ent_t1.csv", t1),
        tmp_path / "out_ent",
        state_abbr="UT",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
    )
    rows = pq.read_table(res.parquets["county_status_transitions"]).to_pylist()
    leaks = _check_external_margin_leak(
        label="t1_entrants_new_inactive",
        rows=rows,
        t_ext=21,
        n_prot_margin=1,
        pred=lambda r: (
            r["cohort_group"] == "t1_entrants" and r["status_transition"] == "new_inactive"
        ),
    )
    assert not leaks, leaks


def _find_cross_snapshot_leaks(
    snapshots: list[PartnerSnapshotInput],
    plans: list[Any],
    *,
    min_k: int = 11,
) -> list[str]:
    """Independent pairwise (t_a, t_b) visible-delta, hidden-residual, and 2D-delta auditor."""
    leaks: list[str] = []
    # Check asymmetric county_t0_total suppression and pairwise total / visible-sum deltas.
    all_counties = sorted({c for s in snapshots for c in s.county_t0_totals})
    for county in all_counties:
        sup_flags = {county in p.suppressed_county_t0_totals for p in plans}
        if len(sup_flags) > 1:
            leaks.append(f"asymmetric_total_supp:{county}")
        present = [
            (i, snapshots[i].county_t0_totals[county])
            for i in range(len(snapshots))
            if county in snapshots[i].county_t0_totals
        ]
        for pos_a in range(len(present)):
            for pos_b in range(pos_a + 1, len(present)):
                ia, ta = present[pos_a]
                ib, tb = present[pos_b]
                if not (0 < abs(tb - ta) < min_k):
                    continue
                if (
                    county not in plans[ia].suppressed_county_t0_totals
                    or county not in plans[ib].suppressed_county_t0_totals
                ):
                    leaks.append(f"county_t0_total_delta:{county}:t{ia}={ta}->t{ib}={tb}")
                if (
                    county not in plans[ia].blackout_t0_counties
                    and county not in plans[ib].blackout_t0_counties
                ):
                    ck = sorted(
                        {
                            k
                            for s in snapshots
                            for k in s.t1_counts
                            if k[0] == county and k[1] == "t0_panel"
                        }
                    )
                    no_hid_a = not any(
                        k in plans[ia].t1_roles and snapshots[ia].t1_counts.get(k, 0) > 0
                        for k in ck
                    )
                    no_hid_b = not any(
                        k in plans[ib].t1_roles and snapshots[ib].t1_counts.get(k, 0) > 0
                        for k in ck
                    )
                    if no_hid_a and no_hid_b:
                        leaks.append(f"visible_sum_delta:{county}:t{ia}={ta}->t{ib}={tb}")

    # Pairwise Table 1 visible cell delta
    all_keys = sorted({k for s in snapshots for k in s.t1_counts})
    for key in all_keys:
        county, cohort, _tr = key
        vis: list[tuple[int, int]] = []
        for i, (snap, plan) in enumerate(zip(snapshots, plans, strict=True)):
            if cohort == "t0_panel" and county in plan.blackout_t0_counties:
                continue
            if cohort == "t1_entrants" and county in plan.blackout_t1_entrant_counties:
                continue
            if key not in plan.t1_roles:
                if key in snap.t1_counts or (
                    cohort == "t0_panel" and county in snap.county_t0_totals
                ):
                    vis.append((i, snap.t1_counts.get(key, 0)))
        for pos_a in range(len(vis)):
            for pos_b in range(pos_a + 1, len(vis)):
                ia, va = vis[pos_a]
                ib, vb = vis[pos_b]
                if 0 < abs(vb - va) < min_k:
                    leaks.append(f"t1_cell_delta:{key}:t{ia}={va}->t{ib}={vb}")

    # Pairwise Table 1 hidden-delta residual across ALL pairs (t_a, t_b), incl. non-adjacent
    for county in all_counties:
        ckeys = sorted(
            {k for s in snapshots for k in s.t1_counts if k[0] == county and k[1] == "t0_panel"}
        )
        for ia in range(len(snapshots)):
            if (
                county in plans[ia].suppressed_county_t0_totals
                or county in plans[ia].blackout_t0_counties
            ):
                continue
            if county not in snapshots[ia].county_t0_totals:
                continue
            vis_a = [
                k
                for k in ckeys
                if k not in plans[ia].t1_roles and snapshots[ia].t1_counts.get(k, 0) > 0
            ]
            hid_a = snapshots[ia].county_t0_totals[county] - sum(
                snapshots[ia].t1_counts.get(k, 0) for k in vis_a
            )
            if hid_a == 0:
                continue
            for ib in range(len(snapshots)):
                if ib == ia or county not in snapshots[ib].county_t0_totals:
                    continue
                hid_b = snapshots[ib].county_t0_totals[county] - sum(
                    snapshots[ib].t1_counts.get(k, 0) for k in vis_a
                )
                if 0 < abs(hid_a - hid_b) < min_k:
                    leaks.append(
                        f"t1_hidden_delta:{county}:t{ia}_vs_t{ib}:diff={abs(hid_a - hid_b)}"
                    )

    # Pairwise 2D table visible cell delta
    all_dims = sorted({d for s in snapshots for d in s.td_counts})
    for dim in all_dims:
        dkeys = sorted({k for s in snapshots for k in s.td_counts.get(dim, {})})
        for key in dkeys:
            county, cohort, _dv, tr = key
            vis = []
            for i, (snap, plan) in enumerate(zip(snapshots, plans, strict=True)):
                if cohort == "t0_panel" and county in plan.blackout_t0_counties:
                    continue
                if cohort == "t1_entrants" and county in plan.blackout_t1_entrant_counties:
                    continue
                if (county, cohort, tr) in plan.t1_roles:
                    continue
                if key not in plan.td_roles.get(dim, {}):
                    vis.append((i, snap.td_counts.get(dim, {}).get(key, 0)))
            for pos_a in range(len(vis)):
                for pos_b in range(pos_a + 1, len(vis)):
                    ia, va = vis[pos_a]
                    ib, vb = vis[pos_b]
                    if 0 < abs(vb - va) < min_k:
                        leaks.append(f"td_cell_delta:{dim}:{key}:t{ia}={va}->t{ib}={vb}")

        # Pairwise 2D-slice hidden-delta residual check (pub_t1_t - sum(visible_2d_t))
        slice_union: dict[tuple[str, str, str], list[tuple[str, str, str, str]]] = {}
        for k in dkeys:
            slice_union.setdefault((k[0], k[1], k[3]), []).append(k)
        for tk, skeys in sorted(slice_union.items()):
            county, cohort, _tr = tk
            for ia in range(len(snapshots)):
                if cohort == "t0_panel" and county in plans[ia].blackout_t0_counties:
                    continue
                if cohort == "t1_entrants" and county in plans[ia].blackout_t1_entrant_counties:
                    continue
                t1_a = snapshots[ia].t1_counts.get(tk, 0)
                if t1_a <= 0 or tk in plans[ia].t1_roles:
                    continue
                d_a = snapshots[ia].td_counts.get(dim, {})
                roles_a = plans[ia].td_roles.get(dim, {})
                vis_a = [k for k in skeys if k not in roles_a and d_a.get(k, 0) > 0]
                hid_a = t1_a - sum(d_a.get(k, 0) for k in vis_a)
                if hid_a == 0 or not vis_a:
                    continue
                for ib in range(len(snapshots)):
                    if ib == ia:
                        continue
                    t1_b = snapshots[ib].t1_counts.get(tk, 0)
                    if t1_b <= 0 or tk in plans[ib].t1_roles:
                        continue
                    d_b = snapshots[ib].td_counts.get(dim, {})
                    hid_b = t1_b - sum(d_b.get(k, 0) for k in vis_a)
                    if 0 < abs(hid_a - hid_b) < min_k:
                        leaks.append(
                            f"td_hidden_delta:{dim}:{tk}:t{ia}_vs_t{ib}:diff={abs(hid_a - hid_b)}"
                        )
    return leaks


def test_cross_snapshot_series_blocks_direct_repro_a_repro_b_and_2d_deltas() -> None:
    """Block direct delta=3, Wave 1C Repro A (new rare category), Repro B (non-adjacent), and 2D."""

    # t1: active_to_active=150, active_to_inactive=35, active_to_removed=15 (tot=200)
    # t2: aa=147 (-3!), ai=35, ar=15, ad=3 (new rare transition)
    # t3: aa=135 (-15 from t1), ai=35, ar=27 (+12), ad=3
    # Non-adjacent hidden-delta test on 37002:
    # t1: aa=150, ai=20, ar=20 -> hidden=0
    # t2: aa=147, ai=23 -> diff=3
    # t3: aa=130, ai=40 -> diff=20
    def _snap(dt: str, aa: int, ai: int, ar: int, ad: int = 0) -> PartnerSnapshotInput:
        t1_c = {
            ("37001", "t0_panel", "active_to_active"): aa,
            ("37001", "t0_panel", "active_to_inactive"): ai,
            ("37001", "t0_panel", "active_to_removed"): ar,
        }
        if ad > 0:
            t1_c[("37001", "t0_panel", "active_to_dropped_from_file")] = ad
        td_c = {
            "age": {
                ("37001", "t0_panel", "25-29", "active_to_active"): aa // 2,
                ("37001", "t0_panel", "30-34", "active_to_active"): aa - aa // 2,
                ("37001", "t0_panel", "25-29", "active_to_inactive"): ai,
                ("37001", "t0_panel", "25-29", "active_to_removed"): ar,
                **(
                    {("37001", "t0_panel", "25-29", "active_to_dropped_from_file"): ad}
                    if ad
                    else {}
                ),
            }
        }
        return PartnerSnapshotInput(dt, t1_c, td_c, {"37001": aa + ai + ar + ad})

    snaps = [
        _snap("2025-01-15", 150, 35, 15, 0),
        _snap("2025-02-15", 147, 35, 15, 3),
        _snap("2025-03-15", 135, 35, 27, 3),
    ]
    # Negative control: single-snapshot suppression alone leaks cross-snapshot delta=3!
    naive_plans = [
        kit.compute_leak_proof_suppression(s.t1_counts, s.td_counts, s.county_t0_totals, min_k=11)
        for s in snaps
    ]
    assert _find_cross_snapshot_leaks(snaps, naive_plans)

    # Hardened cross-snapshot series suppression: ZERO leaks!
    hardened_plans = suppress_partner_snapshot_series(
        snaps,
        single_snapshot_fn=kit.compute_leak_proof_suppression,
        min_k=11,
    )
    assert not _find_cross_snapshot_leaks(snaps, hardened_plans)


def test_cross_snapshot_series_fuzz_50_counties_zero_leaks() -> None:
    """Randomized 50-county x 3-snapshot cumulative series with zero cross-snapshot leaks."""
    rng = random.Random(20261229)
    snaps_by_idx: list[dict[str, Any]] = [
        {"t1": {}, "age": {}, "party": {}, "tot": {}} for _ in range(3)
    ]
    for c_idx in range(50):
        county = f"37{c_idx:03d}"
        aa = rng.randint(80, 200)
        ai = rng.choice([0, rng.randint(1, 12), rng.randint(13, 40)])
        ar = rng.choice([0, rng.randint(1, 12), rng.randint(13, 30)])
        ad = 0
        total = aa + ai + ar + ad
        for t in range(3):
            if t > 0:
                move_ai = min(aa, rng.choice([0, 0, rng.randint(1, 10), rng.randint(11, 20)]))
                aa -= move_ai
                ai += move_ai
                move_ar = min(aa, rng.choice([0, 0, rng.randint(1, 10), rng.randint(11, 15)]))
                aa -= move_ar
                ar += move_ar
                move_ad = min(aa, rng.choice([0, 0, rng.randint(1, 5)]))
                aa -= move_ad
                ad += move_ad
            b = snaps_by_idx[t]
            b["tot"][county] = total
            for tr, cnt in (
                ("active_to_active", aa),
                ("active_to_inactive", ai),
                ("active_to_removed", ar),
                ("active_to_dropped_from_file", ad),
            ):
                if cnt > 0 or tr != "active_to_dropped_from_file":
                    b["t1"][(county, "t0_panel", tr)] = cnt
                if cnt > 0:
                    half = cnt // 2
                    b["age"][(county, "t0_panel", "25-29", tr)] = half
                    if cnt - half > 0:
                        b["age"][(county, "t0_panel", "30-34", tr)] = cnt - half
                    b["party"][(county, "t0_panel", "DEM", tr)] = cnt

    snaps = [
        PartnerSnapshotInput(
            f"2025-0{t + 1}-15",
            b["t1"],
            {"age": b["age"], "party": b["party"]},
            b["tot"],
        )
        for t, b in enumerate(snaps_by_idx)
    ]
    plans = suppress_partner_snapshot_series(
        snaps,
        single_snapshot_fn=kit.compute_leak_proof_suppression,
        min_k=11,
    )
    leaks = _find_cross_snapshot_leaks(snaps, plans)
    assert not leaks, f"Cross-snapshot fuzz leaks: {leaks[:5]}"


@pytest.mark.parametrize(
    ("case_id", "pub_counts", "prot_pairs", "check_label", "n_prot_margin", "t_ext", "pred"),
    [
        # P0-1a: 11 ACTIVE->ACTIVE + 1 ACTIVE->REMOVED (net_reg=1, reg_exited=1, net_active=1)
        (
            "p01_11aa_1ar_simple",
            {"ACTIVE->ACTIVE": 50, "INACTIVE->INACTIVE": 20, "REMOVED->REMOVED": 20},
            [("ACTIVE", "ACTIVE")] * 11 + [("ACTIVE", "REMOVED")],
            "t0_reg_minus_t1_reg",
            1,
            1,
            lambda r: (
                r["cohort_group"] == "t0_panel"
                and r["status_transition"].startswith(("active_to_", "inactive_to_"))
            ),
        ),
        # P0-1b: 11 ACTIVE->ACTIVE + 1 ACTIVE->REMOVED with public A->I and A->R
        (
            "p01_11aa_1ar_with_flows",
            {
                "ACTIVE->ACTIVE": 50,
                "ACTIVE->INACTIVE": 15,
                "ACTIVE->REMOVED": 15,
                "INACTIVE->INACTIVE": 20,
                "REMOVED->REMOVED": 20,
            },
            [("ACTIVE", "ACTIVE")] * 11 + [("ACTIVE", "REMOVED")],
            "t0_reg_exit_flow",
            1,
            16,
            lambda r: (
                r["cohort_group"] == "t0_panel"
                and r["status_transition"] in ("active_to_removed", "active_to_dropped_from_file")
            ),
        ),
        # P0-1c: 11 ACTIVE->ACTIVE + 1 ACTIVE->DROPPED
        (
            "p01_11aa_1ad",
            {"ACTIVE->ACTIVE": 50, "INACTIVE->INACTIVE": 20, "REMOVED->REMOVED": 20},
            [("ACTIVE", "ACTIVE")] * 11 + [("ACTIVE", "DROPPED")],
            "t0_active_net_drop",
            1,
            51,
            lambda r: (
                r["cohort_group"] == "t0_panel" and r["status_transition"].startswith("active_to_")
            ),
        ),
        # P0-1d: 11 ACTIVE->ACTIVE + 11 INACTIVE->INACTIVE + 1 ACTIVE->INACTIVE (no public A->I)
        (
            "p01_11aa_11ii_1ai_simple",
            {"ACTIVE->ACTIVE": 50, "INACTIVE->INACTIVE": 20, "REMOVED->REMOVED": 20},
            [("ACTIVE", "ACTIVE")] * 11
            + [("INACTIVE", "INACTIVE")] * 11
            + [("ACTIVE", "INACTIVE")],
            "t0_active_net_shift",
            1,
            62,
            lambda r: (
                r["cohort_group"] == "t0_panel" and r["status_transition"].startswith("active_to_")
            ),
        ),
        # P0-1e: 11 ACTIVE->ACTIVE + 11 INACTIVE->INACTIVE + 1 ACTIVE->INACTIVE (with public A->I)
        (
            "p01_11aa_11ii_1ai_with_flow",
            {
                "ACTIVE->ACTIVE": 50,
                "ACTIVE->INACTIVE": 15,
                "INACTIVE->INACTIVE": 20,
                "REMOVED->REMOVED": 20,
            },
            [("ACTIVE", "ACTIVE")] * 11
            + [("INACTIVE", "INACTIVE")] * 11
            + [("ACTIVE", "INACTIVE")],
            "active_to_inactive_flow",
            1,
            16,
            lambda r: (
                r["cohort_group"] == "t0_panel" and r["status_transition"] == "active_to_inactive"
            ),
        ),
    ],
)
def test_p01_protected_net_flow_splits_zero_leaks(
    tmp_path: Path,
    case_id: str,
    pub_counts: dict[str, int],
    prot_pairs: list[tuple[str, str]],
    check_label: str,
    n_prot_margin: int,
    t_ext: int,
    pred: Any,
) -> None:
    """Close 11+1 and 11+11+1 protected net-flow bypasses reproduced by blind review."""
    t0: list[dict[str, str]] = []
    t1: list[dict[str, str]] = []
    seq = 0
    for spec, count in pub_counts.items():
        s0, s1 = spec.split("->")
        for _ in range(count):
            vid = f"PUB{seq}"
            seq += 1
            t0.append(_voter(vid, s0))
            if s1 != "DROPPED":
                t1.append(_voter(vid, s1))
    for idx, (s0, s1) in enumerate(prot_pairs):
        vid = f"PROT{idx}"
        t0.append(_voter(vid, s0, prot=True))
        if s1 != "DROPPED":
            t1.append(_voter(vid, s1, prot=True))

    res = kit.export_partner_churn(
        _write_csv(tmp_path / f"{case_id}_t0.csv", t0),
        _write_csv(tmp_path / f"{case_id}_t1.csv", t1),
        tmp_path / f"out_{case_id}",
        state_abbr="UT",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
    )
    rows = pq.read_table(res.parquets["county_status_transitions"]).to_pylist()
    assert all(r["county_t0_total"] is None for r in rows), f"{case_id} leaked county_t0_total"
    # True flow-equation oracle: self-transitions (aa/ii) cancel in EAVS(t0) - EAVS(t1).
    # Either t0_panel is blacked out (no pre-seeded 0 flow rows on disk) OR non-self flow
    # transitions carry hidden slack >= min_k.
    rows_t0 = [r for r in rows if r["cohort_group"] == "t0_panel"]
    if case_id in ("p01_11aa_1ar_simple", "p01_11aa_1ad", "p01_11aa_11ii_1ai_simple"):
        assert rows_t0 == [], f"{case_id} failed to black out t0_panel (zero flow rows leak net=1)"
    else:
        assert rows_t0, f"{case_id} unexpectedly blacked out t0_panel with healthy flows"
        non_self = [
            r
            for r in rows_t0
            if r["status_transition"] not in ("active_to_active", "inactive_to_inactive")
            and pred(r)
        ]
        hid_flow = [r for r in non_self if r["is_suppressed"]]
        assert hid_flow, f"{case_id} exposed all non-self flow transitions"
        pub_flow_sum = sum(int(r["voter_count"]) for r in non_self if r["voter_count"] is not None)
        assert (t_ext - pub_flow_sum) - len(hid_flow) >= 11, f"{case_id} non-self flow slack < 11"


def test_p02_2d_slice_hidden_delta_residual_18_vs_15_blocked() -> None:
    """Block 2D-slice hidden-delta residual delta=3 (18 - 15 = 3) with published Table 1."""
    s1 = PartnerSnapshotInput(
        "2025-01-15",
        {("37001", "t0_panel", "active_to_active"): 100},
        {
            "age": {
                ("37001", "t0_panel", "25-29", "active_to_active"): 10,
                ("37001", "t0_panel", "30-34", "active_to_active"): 8,
                ("37001", "t0_panel", "35-39", "active_to_active"): 82,
            }
        },
        {"37001": 100},
    )
    s2 = PartnerSnapshotInput(
        "2025-02-15",
        {("37001", "t0_panel", "active_to_active"): 112},
        {
            "age": {
                ("37001", "t0_panel", "25-29", "active_to_active"): 7,
                ("37001", "t0_panel", "30-34", "active_to_active"): 8,
                ("37001", "t0_panel", "35-39", "active_to_active"): 97,
            }
        },
        {"37001": 112},
    )
    naive = [
        kit.compute_leak_proof_suppression(s.t1_counts, s.td_counts, s.county_t0_totals, min_k=11)
        for s in (s1, s2)
    ]
    assert any("td_hidden_delta:age" in lk for lk in _find_cross_snapshot_leaks([s1, s2], naive))
    hardened = suppress_partner_snapshot_series(
        [s1, s2], single_snapshot_fn=kit.compute_leak_proof_suppression, min_k=11
    )
    assert not _find_cross_snapshot_leaks([s1, s2], hardened)


def test_p03_county_t0_total_delta_100_vs_99_blocked() -> None:
    """Block county_t0_total and visible-sum delta=1 (100 -> 99) across snapshots."""
    s1 = PartnerSnapshotInput(
        "2025-01-15",
        {
            ("37001", "t0_panel", "active_to_active"): 60,
            ("37001", "t0_panel", "active_to_inactive"): 40,
        },
        {},
        {"37001": 100},
    )
    s2 = PartnerSnapshotInput(
        "2025-02-15",
        {
            ("37001", "t0_panel", "active_to_active"): 48,
            ("37001", "t0_panel", "active_to_inactive"): 51,
        },
        {},
        {"37001": 99},
    )
    naive = [
        kit.compute_leak_proof_suppression(s.t1_counts, s.td_counts, s.county_t0_totals, min_k=11)
        for s in (s1, s2)
    ]
    assert any("county_t0_total_delta" in lk for lk in _find_cross_snapshot_leaks([s1, s2], naive))
    hardened = suppress_partner_snapshot_series(
        [s1, s2], single_snapshot_fn=kit.compute_leak_proof_suppression, min_k=11
    )
    assert not _find_cross_snapshot_leaks([s1, s2], hardened)


def test_series_manifest_cli_end_to_end(tmp_path: Path) -> None:
    """Run export_partner_churn.py --series-manifest end-to-end and prove delta=3 is masked."""
    import json

    t0 = [_voter(f"V{i}", "ACTIVE", county="37001") for i in range(100)]
    t1_jan = [
        _voter(f"V{i}", "ACTIVE" if i < 80 else "INACTIVE", county="37001") for i in range(100)
    ]
    t1_feb = [
        _voter(f"V{i}", "ACTIVE" if i < 77 else "INACTIVE", county="37001") for i in range(100)
    ]
    p0 = _write_csv(tmp_path / "t0.csv", t0)
    p1 = _write_csv(tmp_path / "t1_jan.csv", t1_jan)
    p2 = _write_csv(tmp_path / "t1_feb.csv", t1_feb)
    out1 = tmp_path / "out_jan"
    out2 = tmp_path / "out_feb"
    manifest = {
        "state_abbr": "NC",
        "t0_date": "2024-11-05",
        "snapshot_t0": str(p0),
        "snapshots": [
            {"t1_date": "2025-01-15", "snapshot_t1": str(p1), "output_dir": str(out1)},
            {"t1_date": "2025-02-15", "snapshot_t1": str(p2), "output_dir": str(out2)},
        ],
    }
    mpath = tmp_path / "series.json"
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    assert kit.main(["--series-manifest", str(mpath)]) == 0
    r1 = {
        r["status_transition"]: r
        for r in pq.read_table(out1 / "county_status_transitions.parquet").to_pylist()
    }
    r2 = {
        r["status_transition"]: r
        for r in pq.read_table(out2 / "county_status_transitions.parquet").to_pylist()
    }
    # At least one of the delta=3 cells (80->77 / 20->23) must be suppressed on Feb!
    assert r2["active_to_active"]["is_suppressed"] or r2["active_to_inactive"]["is_suppressed"]
    assert r1["active_to_active"]["voter_count"] == 80

    # P2 manifest validations: non-int min_cell_k and duplicate output_dir must fail closed.
    for bad_k in (11.9, "11", True):
        bad_m = tmp_path / "bad_k.json"
        bad_m.write_text(json.dumps({**manifest, "min_cell_k": bad_k}), encoding="utf-8")
        with pytest.raises(ValueError, match="minimum cell threshold k >= 11"):
            kit.main(["--series-manifest", str(bad_m)])
    dup_out = tmp_path / "dup_out.json"
    dup_manifest = {
        **manifest,
        "snapshots": [
            {"t1_date": "2025-01-15", "snapshot_t1": str(p1), "output_dir": str(out1)},
            {"t1_date": "2025-02-15", "snapshot_t1": str(p2), "output_dir": str(out1)},
        ],
    }
    dup_out.write_text(json.dumps(dup_manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate output_dir"):
        kit.main(["--series-manifest", str(dup_out)])


def test_cross_snapshot_suppression_imports_nothing_but_these() -> None:
    """cross_snapshot_suppression.py stays strictly offline (stdlib + validation only)."""
    import ast
    import sys

    src_path = Path(kit.__file__).with_name("cross_snapshot_suppression.py")
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    allowed = (set(sys.stdlib_module_names) | {"validation"}) - {
        "importlib",
        "socket",
        "http",
        "urllib",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name.split(".")[0] in allowed for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module is not None
            assert node.module.split(".")[0] in allowed


def _make_unchanged_series(tmp_path: Path) -> Path:
    import json

    rows = [_voter(f"V{i}", "ACTIVE") for i in range(22)]
    baseline = _write_csv(tmp_path / "baseline.csv", rows)
    snapshots = []
    for month, label in ((2, "first"), (3, "last")):
        path = _write_csv(tmp_path / f"{label}.csv", rows)
        snapshots.append(
            {
                "t1_date": f"2025-{month:02d}-01",
                "snapshot_t1": str(path),
                "output_dir": str(tmp_path / f"out_{label}"),
            }
        )
    manifest = tmp_path / "series.json"
    data = {
        "state_abbr": "UT",
        "t0_date": "2025-01-01",
        "snapshot_t0": str(baseline),
        "snapshots": snapshots,
    }
    manifest.write_text(json.dumps(data), encoding="utf-8")
    return manifest


def test_series_keeps_counts_and_receipt_pinned_once_writing_starts(tmp_path: Path) -> None:
    import hashlib
    import json

    import cross_snapshot_suppression as series

    manifest = _make_unchanged_series(tmp_path)
    last = tmp_path / "last.csv"
    digest = hashlib.sha256(last.read_bytes()).hexdigest()

    def prepare(**kwargs: Any) -> Any:
        snapshot, emit = kit._prepare_partner_churn(**kwargs)

        def write(plan: kit.SuppressionPlan) -> kit.PartnerExportResult:
            result = emit(plan)
            if result.output_dir.name == "out_first":
                _write_csv(last, [_voter("V0", "ACTIVE")])
            return result

        return snapshot, write

    series.run_series_from_manifest(
        manifest, prepare_fn=prepare, single_snapshot_fn=kit.compute_leak_proof_suppression
    )
    assert hashlib.sha256(last.read_bytes()).hexdigest() != digest
    table = tmp_path / "out_last" / "county_status_transitions.parquet"
    counts = {r["status_transition"]: r["voter_count"] for r in pq.read_table(table).to_pylist()}
    assert counts["active_to_active"] == 22
    assert counts["active_to_dropped_from_file"] == 0
    receipt = json.loads(table.with_suffix(".parquet.sha256.json").read_text(encoding="utf-8"))
    assert receipt["raw_sha256"]["t1_last.csv"] == digest

    for file in table.parent.glob("*.parquet"):
        rows = pq.read_table(file).to_pylist()
        assert rows and all(r["voter_count"] in (None, 0, 22) for r in rows)
        assert (
            json.loads(file.with_suffix(".parquet.sha256.json").read_text(encoding="utf-8"))[
                "raw_sha256"
            ]["t1_last.csv"]
            == digest
        )


@pytest.mark.parametrize("changed", ["baseline.csv", "last.csv", "series.json", "mapping.json"])
def test_series_refuses_same_size_changes_before_any_output(tmp_path: Path, changed: str) -> None:
    import json
    import os

    import cross_snapshot_suppression as series

    manifest = _make_unchanged_series(tmp_path)
    mapping = tmp_path / "mapping.json"
    mapping.write_text('{"status":"registration_status"}', encoding="utf-8")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["mapping_file"] = str(mapping)
    manifest.write_text(json.dumps(data), encoding="utf-8")

    def replace_after_plan(*args: Any, **kwargs: Any) -> list[Any]:
        plans = series.suppress_partner_snapshot_series(*args, **kwargs)
        target = tmp_path / changed
        before = target.stat()
        old = target.read_bytes()
        new = old.replace(b"V0,", b"Z0,", 1) if changed.endswith(".csv") else old.swapcase()
        assert old != new
        target.write_bytes(new)
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert target.stat().st_size == before.st_size
        assert target.stat().st_mtime_ns == before.st_mtime_ns
        return plans

    with pytest.raises(ValueError, match="input changed"):
        series.run_series_from_manifest(
            manifest,
            prepare_fn=kit._prepare_partner_churn,
            single_snapshot_fn=kit.compute_leak_proof_suppression,
            planner=replace_after_plan,
        )
    assert not list(tmp_path.glob("out_*"))


@pytest.mark.parametrize("changed", ["baseline.csv", "last.csv", "mapping.json"])
def test_single_pair_refuses_input_change_during_duckdb_read(tmp_path: Path, changed: str) -> None:
    import os

    import duckdb

    _make_unchanged_series(tmp_path)
    mapping = tmp_path / "mapping.json"
    mapping.write_text('{"status":"registration_status"}', encoding="utf-8")
    output = tmp_path / "out"

    def connect(database: str):
        connection = duckdb.connect(database)
        target = tmp_path / changed
        stat = target.stat()
        before = target.read_bytes()
        after = before.swapcase() if target == mapping else before.replace(b"V0,", b"Z0,", 1)
        assert before != after and len(before) == len(after)
        target.write_bytes(after)
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        return connection

    with pytest.raises(ValueError, match="input changed"):
        kit.export_partner_churn(
            tmp_path / "baseline.csv",
            tmp_path / "last.csv",
            output,
            state_abbr="UT",
            t0_date="2025-01-01",
            t1_date="2025-03-01",
            mapping_file=mapping,
            connect=connect,
        )
    assert not output.exists()
