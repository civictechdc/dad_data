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
    # Check asymmetric county_t0_total suppression
    all_counties = sorted({c for s in snapshots for c in s.county_t0_totals})
    for county in all_counties:
        sup_flags = {county in p.suppressed_county_t0_totals for p in plans}
        if len(sup_flags) > 1:
            leaks.append(f"asymmetric_total_supp:{county}")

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
