"""Planted exact-pin (<= min_k) boundary parity tests for voter_panel_partner_kit."""

from __future__ import annotations

from pathlib import Path
import sys

import pyarrow as pa
import pyarrow.parquet as pq

KIT_ROOT = Path(__file__).resolve().parents[1]
if str(KIT_ROOT) not in sys.path:
    sys.path.insert(0, str(KIT_ROOT))

import cross_snapshot_suppression as xsnap  # noqa: E402
import export_partner_churn as kit  # noqa: E402
import partner_suppression as psup  # noqa: E402


def test_stratum_needs_secondary_exact_pin_boundary() -> None:
    """Block R - (|S| - 1) <= min_k (e.g. (2, 12), (3, 13)) while allowing min_k + 1."""
    assert psup._stratum_needs_secondary([5, 7], min_k=11) is True
    assert psup._stratum_needs_secondary([1, 11], min_k=11) is True
    assert psup._stratum_needs_secondary([6, 7], min_k=11) is False
    assert psup._stratum_needs_secondary([5, 8], min_k=11) is False

    assert psup._stratum_needs_secondary([4, 4, 5], min_k=11) is True
    assert psup._stratum_needs_secondary([4, 4, 6], min_k=11) is False


def test_county_t0_total_exact_pin_pair_suppressed_vs_13_allowed() -> None:
    """Cross-table county_t0_total closure suppresses (5, 7)=12 exact-pin and keeps (6, 7)=13."""
    t1_12 = {
        ("37001", "t0_panel", "active_to_active"): 88,
        ("37001", "t0_panel", "active_to_inactive"): 7,
        ("37001", "t0_panel", "active_to_removed"): 5,
    }
    plan_12 = psup.compute_leak_proof_suppression(t1_12, {}, {"37001": 100}, min_k=11)
    assert ("37001", "t0_panel", "active_to_active") in plan_12.t1_roles or (
        "37001" in plan_12.suppressed_county_t0_totals
    )

    t1_13 = {
        ("37002", "t0_panel", "active_to_active"): 87,
        ("37002", "t0_panel", "active_to_inactive"): 7,
        ("37002", "t0_panel", "active_to_removed"): 6,
    }
    plan_13 = psup.compute_leak_proof_suppression(t1_13, {}, {"37002": 100}, min_k=11)
    assert ("37002", "t0_panel", "active_to_active") not in plan_13.t1_roles
    assert "37002" not in plan_13.suppressed_county_t0_totals
    assert ("37002", "t0_panel", "active_to_inactive") in plan_13.t1_roles
    assert ("37002", "t0_panel", "active_to_removed") in plan_13.t1_roles


def test_within_dim_2d_slice_exact_pin_pair_suppressed_vs_13_allowed() -> None:
    """Within-dim 2D slice suppresses (5, 7)=12 exact-pin and preserves (6, 7)=13."""
    t1_12 = {("37003", "t0_panel", "active_to_active"): 100}
    td_12 = {
        "age": {
            ("37003", "t0_panel", "18-19", "active_to_active"): 5,
            ("37003", "t0_panel", "20-24", "active_to_active"): 7,
            ("37003", "t0_panel", "30-34", "active_to_active"): 88,
        }
    }
    plan_12 = psup.compute_leak_proof_suppression(t1_12, td_12, {"37003": 100}, min_k=11)
    assert ("37003", "t0_panel", "30-34", "active_to_active") in plan_12.td_roles["age"]

    t1_13 = {("37004", "t0_panel", "active_to_active"): 100}
    td_13 = {
        "age": {
            ("37004", "t0_panel", "18-19", "active_to_active"): 6,
            ("37004", "t0_panel", "20-24", "active_to_active"): 7,
            ("37004", "t0_panel", "30-34", "active_to_active"): 87,
        }
    }
    plan_13 = psup.compute_leak_proof_suppression(t1_13, td_13, {"37004": 100}, min_k=11)
    assert ("37004", "t0_panel", "30-34", "active_to_active") not in plan_13.td_roles["age"]
    assert ("37004", "t0_panel", "18-19", "active_to_active") in plan_13.td_roles["age"]
    assert ("37004", "t0_panel", "20-24", "active_to_active") in plan_13.td_roles["age"]


def test_cross_snapshot_reclose_blocks_exact_pin_12_pair() -> None:
    """cross_snapshot_suppression._reclose_snapshot matches <= min_k exact-pin parity."""
    # Snapshot 1 has healthy counts; Snapshot 2 delta forces a hidden cell into a (5, 7)=12 pair
    # if _reclose_snapshot used the old < min_k boundary.
    snap1 = xsnap.PartnerSnapshotInput(
        snapshot_t1_date="2026-01-01",
        t1_counts={
            ("37005", "t0_panel", "active_to_active"): 88,
            ("37005", "t0_panel", "active_to_inactive"): 7,
            ("37005", "t0_panel", "active_to_removed"): 5,
        },
        td_counts={},
        county_t0_totals={"37005": 100},
    )
    snap2 = xsnap.PartnerSnapshotInput(
        snapshot_t1_date="2026-02-01",
        t1_counts={
            ("37005", "t0_panel", "active_to_active"): 87,
            ("37005", "t0_panel", "active_to_inactive"): 7,
            ("37005", "t0_panel", "active_to_removed"): 6,
        },
        td_counts={},
        county_t0_totals={"37005": 100},
    )

    def _no_op_seed(t1, td, tot, *, min_k, **_kw):
        # Seed only the two small transitions so _reclose_snapshot itself must catch (5, 7)=12.
        return psup.SuppressionPlan(
            t1_roles={k: "primary" for k, v in t1.items() if 0 < v < min_k},
            td_roles={d: {} for d in td},
            suppressed_county_t0_totals=set(),
        )

    plans = xsnap.suppress_partner_snapshot_series(
        [snap1, snap2],
        single_snapshot_fn=_no_op_seed,
        min_k=11,
    )
    assert ("37005", "t0_panel", "active_to_active") in plans[0].t1_roles or (
        "37005" in plans[0].suppressed_county_t0_totals
    )


def test_export_partner_churn_exact_pin_pair_and_control(tmp_path: Path) -> None:
    """End-to-end export suppresses 37001's (5, 7)=12 pair while keeping 37002's (6, 7)=13."""
    t0_rows: list[dict[str, object]] = []
    t1_rows: list[dict[str, object]] = []
    vid = 0
    for county, n_aa, n_ai, n_ar in (("37001", 88, 7, 5), ("37002", 87, 7, 6)):
        for st1, cnt in (("A", n_aa), ("I", n_ai), ("R", n_ar)):
            for _ in range(cnt):
                vid += 1
                t0_rows.append(
                    {
                        "voter_id": f"V{vid}",
                        "county_fips_2022": county,
                        "registration_status": "A",
                        "age": 35,
                        "party": "DEM",
                    }
                )
                t1_rows.append(
                    {
                        "voter_id": f"V{vid}",
                        "county_fips_2022": county,
                        "registration_status": st1,
                        "age": 35,
                        "party": "DEM",
                    }
                )
    p0 = tmp_path / "t0.parquet"
    p1 = tmp_path / "t1.parquet"
    pq.write_table(pa.Table.from_pylist(t0_rows), p0)
    pq.write_table(pa.Table.from_pylist(t1_rows), p1)
    out = tmp_path / "out"
    kit.export_partner_churn(
        p0,
        p1,
        out,
        state_abbr="NC",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
        min_cell_k=11,
    )
    rows = pq.read_table(out / "county_status_transitions.parquet").to_pylist()
    c1_aa = next(
        r
        for r in rows
        if r["county_fips_2022"] == "37001" and r["status_transition"] == "active_to_active"
    )
    c2_aa = next(
        r
        for r in rows
        if r["county_fips_2022"] == "37002" and r["status_transition"] == "active_to_active"
    )
    assert c1_aa["is_suppressed"] is True or c1_aa["county_t0_total"] is None
    assert c2_aa["is_suppressed"] is False and c2_aa["county_t0_total"] == 100
