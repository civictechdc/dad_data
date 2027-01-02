"""Unit tests and planted negative controls for sanitize_live_companions."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.sanitize_live_companions import (
    sanitize_nc_early_vote_site_daily,
    sanitize_sentinel_voter_churn,
    sanitize_tx_sb1_mail_rejections,
)


def _write_pq(path: Path, rows: list[dict], schema: pa.Schema) -> Path:
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)
    return path


_SENTINEL_SCHEMA = pa.schema(
    [
        ("county_fips_2022", pa.string()),
        ("State_Abbr", pa.string()),
        ("snapshot_t0_date", pa.string()),
        ("snapshot_t1_date", pa.string()),
        ("eric_status", pa.string()),
        ("cohort_group", pa.string()),
        ("status_transition", pa.string()),
        ("stratification_dim", pa.string()),
        ("stratum_value", pa.string()),
        ("voter_count", pa.int64()),
        ("county_t0_total", pa.int64()),
        ("voter_churn_rate", pa.float64()),
        ("is_suppressed", pa.bool_()),
        ("race_taxonomy_vintage", pa.string()),
        ("data_license", pa.string()),
    ]
)


def _srow(
    tr: str,
    dim: str,
    val: str,
    cnt: int | None,
    t0: int,
    sup: bool = False,
    *,
    cohort: str = "t0_panel",
) -> dict:
    return {
        "county_fips_2022": "37001",
        "State_Abbr": "NC",
        "snapshot_t0_date": "2024-11-05",
        "snapshot_t1_date": "2026-12-14",
        "eric_status": "never_eric",
        "cohort_group": cohort,
        "status_transition": tr,
        "stratification_dim": dim,
        "stratum_value": val,
        "voter_count": cnt,
        "county_t0_total": t0,
        "voter_churn_rate": None if (sup or cnt is None or cohort != "t0_panel") else cnt / t0,
        "is_suppressed": sup,
        "race_taxonomy_vintage": None,
        "data_license": "CC0-1.0",
    }


def test_sentinel_closes_exact_pin_dim_slice_and_leaves_safe_rows_verbatim(tmp_path: Path) -> None:
    # (11, 1) -> rem=12, n_sup=2, slack=11 (exact pin!). Hiding 20 widens slack to 30 > 11.
    rows = [
        _srow("active_to_active", "overall", "ALL", 100, 132),
        _srow("inactive_to_active", "overall", "ALL", 32, 132),
        _srow("active_to_active", "party_bucket", "DEM", 100, 132),
        _srow("inactive_to_active", "party_bucket", "DEM", 20, 132),
        _srow("inactive_to_active", "party_bucket", "REP", None, 132, True),
        _srow("inactive_to_active", "party_bucket", "UNA", None, 132, True),
    ]
    src = _write_pq(tmp_path / "in.parquet", rows, _SENTINEL_SCHEMA)
    dst = tmp_path / "out.parquet"
    receipt = sanitize_sentinel_voter_churn(src, dst)
    assert receipt["dim_complementary_added"] == 1
    assert receipt["overall_cascaded"] == 0
    assert receipt["grouped_gate_passed"] is True
    assert receipt["audit_gate_passed"] is True

    out = pq.read_table(dst).to_pydict()
    idx_dem_act = 2
    idx_dem_inact = 3
    assert out["voter_count"][idx_dem_act] == 100
    assert out["is_suppressed"][idx_dem_act] is False
    assert out["voter_count"][idx_dem_inact] is None
    assert out["voter_churn_rate"][idx_dem_inact] is None
    assert out["is_suppressed"][idx_dem_inact] is True


def test_sentinel_cascades_unclosable_dim_slice_to_overall_and_t0_companion(tmp_path: Path) -> None:
    # overall inactive_to_inactive = 12 with 2 hidden dim rows -> slack=11 and no visible pos row.
    # Must suppress overall inactive_to_inactive AND companion active_to_inactive (50), cascading
    # all dim rows of both while leaving active_to_active (200) untouched.
    rows = [
        _srow("active_to_active", "overall", "ALL", 200, 262),
        _srow("active_to_inactive", "overall", "ALL", 50, 262),
        _srow("inactive_to_inactive", "overall", "ALL", 12, 262),
        _srow("active_to_active", "party_bucket", "DEM", 120, 262),
        _srow("active_to_active", "party_bucket", "REP", 80, 262),
        _srow("active_to_inactive", "party_bucket", "DEM", 30, 262),
        _srow("active_to_inactive", "party_bucket", "REP", 20, 262),
        _srow("inactive_to_inactive", "party_bucket", "DEM", None, 262, True),
        _srow("inactive_to_inactive", "party_bucket", "REP", None, 262, True),
    ]
    src = _write_pq(tmp_path / "in.parquet", rows, _SENTINEL_SCHEMA)
    dst = tmp_path / "out.parquet"
    receipt = sanitize_sentinel_voter_churn(src, dst)
    assert receipt["t0_complementary_added"] == 1
    assert receipt["masked_total_counties"] == 0
    assert receipt["grouped_gate_passed"] is True
    out = pq.read_table(dst).to_pydict()
    assert out["voter_count"][0] == 200
    assert out["is_suppressed"][0] is False
    assert out["is_suppressed"][1] is True
    assert out["is_suppressed"][2] is True
    assert out["is_suppressed"][5] is True
    assert out["is_suppressed"][6] is True
    assert out["voter_count"][3] == 120
    assert out["voter_count"][4] == 80


_TX_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("county_fips_2022", pa.string()),
        ("county_name", pa.string()),
        ("election_label", pa.string()),
        ("record_stage", pa.string()),
        ("reject_category", pa.string()),
        ("reject_reason", pa.string()),
        ("record_count", pa.int64()),
        ("county_stage_total", pa.int64()),
        ("share_of_stage_total", pa.float64()),
        ("is_k11_suppressed", pa.bool_()),
        ("suppression_reason", pa.string()),
        ("data_license", pa.string()),
    ]
)


def _txrow(
    fips: str,
    cat: str,
    cnt: int | None,
    tot: int | None,
    sup: bool,
    rsn: str = "none",
) -> dict:
    return {
        "Year": 2022,
        "State_Abbr": "TX",
        "county_fips_2022": fips,
        "county_name": "TEST",
        "election_label": "2022 PRIMARY",
        "record_stage": "ballot_rejected",
        "reject_category": cat,
        "reject_reason": cat.upper(),
        "record_count": cnt,
        "county_stage_total": tot,
        "share_of_stage_total": None if (sup or cnt is None or tot is None) else cnt / tot,
        "is_k11_suppressed": sup,
        "suppression_reason": rsn,
        "data_license": "CC0-1.0",
    }


def test_tx_sb1_closes_exact_pin_and_all_hidden_totals(tmp_path: Path) -> None:
    rows = [
        # Group A: slack == 11 with visible 14 -> suppress 14, then all-hidden? No, keep 40 visible.
        _txrow("48001", "A", None, 66, True, "k11_suppressed"),
        _txrow("48001", "B", None, 66, True, "k11_suppressed"),
        _txrow("48001", "C", 14, 66, False),
        _txrow("48001", "D", 40, 66, False),
        # Group B: all-hidden with total=22 -> mask county_stage_total.
        _txrow("48003", "A", None, 22, True, "k11_suppressed"),
        _txrow("48003", "B", None, 22, True, "k11_suppressed"),
        # Group C: completely safe, untouched.
        _txrow("48005", "A", 20, 50, False),
        _txrow("48005", "B", 30, 50, False),
        # Group D: planted direct small cell 5 -> suppressed + total masked.
        _txrow("48007", "A", 5, 5, False),
    ]
    src = _write_pq(tmp_path / "tx.parquet", rows, _TX_SCHEMA)
    dst = tmp_path / "tx_clean.parquet"
    receipt = sanitize_tx_sb1_mail_rejections(src, dst)
    assert receipt["primary_added"] == 1
    assert receipt["complementary_added"] == 1
    assert receipt["all_hidden_totals_masked"] == 2
    assert receipt["flagged_gate_passed"] is True
    assert receipt["audit_gate_passed"] is True

    out = pq.read_table(dst).to_pydict()
    # Group A: C suppressed, D kept verbatim with total=66
    assert out["is_k11_suppressed"][2] is True
    assert out["suppression_reason"][2] == "k11_suppressed"
    assert out["record_count"][2] is None
    assert out["share_of_stage_total"][2] is None
    assert out["record_count"][3] == 40
    assert out["county_stage_total"][3] == 66
    # Group B: total masked
    assert out["county_stage_total"][4] is None
    assert out["county_stage_total"][5] is None
    # Group C: untouched
    assert out["record_count"][6] == 20
    assert out["record_count"][7] == 30
    # Group D: direct small cell suppressed and total masked
    assert out["is_k11_suppressed"][8] is True
    assert out["county_stage_total"][8] is None


_NC_SCHEMA = pa.schema(
    [
        ("county_fips_2022", pa.string()),
        ("state_abbr", pa.string()),
        ("county_name", pa.string()),
        ("election_dt", pa.string()),
        ("election_year", pa.int64()),
        ("site_name", pa.string()),
        ("ballot_rtn_dt", pa.string()),
        ("voting_mode", pa.string()),
        ("raw_ballot_req_type", pa.string()),
        ("total_checkins", pa.int64()),
        ("sdr_checkins", pa.int64()),
        ("accepted_checkins", pa.int64()),
    ]
)


def _ncrow(site: str, day: str, tot: int, sdr: int, acc: int) -> dict:
    return {
        "county_fips_2022": "37001",
        "state_abbr": "NC",
        "county_name": "ALAMANCE",
        "election_dt": "2024-11-05",
        "election_year": 2024,
        "site_name": site,
        "ballot_rtn_dt": day,
        "voting_mode": "in_person_early_voting",
        "raw_ballot_req_type": "EARLY VOTING",
        "total_checkins": tot,
        "sdr_checkins": sdr,
        "accepted_checkins": acc,
    }


def test_nc_early_vote_masks_direct_within_row_complement_and_2d_margins(tmp_path: Path) -> None:
    rows = [
        # (S1, D1): total=5 (<11) -> hides all 3 + ripples across S1 and D1.
        _ncrow("S1", "D1", 5, 2, 5),
        _ncrow("S1", "D2", 25, 0, 25),
        _ncrow("S2", "D1", 20, 0, 20),
        _ncrow("S2", "D2", 500, 40, 480),
        # Separate day/site pair testing within-row complements while total stays visible:
        _ncrow("S3", "D3", 15, 5, 15),  # non_sdr=10 -> sdr masked, total kept!
        _ncrow("S4", "D4", 20, 0, 18),  # unaccepted=2 -> accepted masked, total kept!
        _ncrow("S5", "D5", 100, 0, 100),  # safe zeros for sdr/unaccepted!
    ]
    src = _write_pq(tmp_path / "nc.parquet", rows, _NC_SCHEMA)
    dst = tmp_path / "nc_clean.parquet"
    receipt = sanitize_nc_early_vote_site_daily(src, dst)
    assert receipt["total_small_before"] == 1
    assert receipt["total_partial_tight_margins_after"] == 0
    assert receipt["flagged_gate_passed"] is True
    assert receipt["audit_gate_passed"] is True

    out = pq.read_table(dst).to_pydict()
    assert out["is_suppressed"][:4] == [True, True, True, True]
    assert all(out["total_checkins"][i] is None for i in range(4))
    assert out["is_suppressed"][4] is False
    assert out["total_checkins"][4] == 15
    assert out["sdr_checkins"][4] is None
    assert out["sdr_suppressed"][4] is True
    assert out["accepted_checkins"][4] == 15
    assert out["is_suppressed"][5] is False
    assert out["total_checkins"][5] == 20
    assert out["sdr_checkins"][5] == 0
    assert out["accepted_checkins"][5] is None
    assert out["accepted_suppressed"][5] is True
    assert out["is_suppressed"][6] is False
    assert out["total_checkins"][6] == 100
    assert out["sdr_checkins"][6] == 0
    assert out["accepted_checkins"][6] == 100


def test_sanitizers_reject_k_min_below_11(tmp_path: Path) -> None:
    p = tmp_path / "dummy.parquet"
    with pytest.raises(ValueError, match="k_min must be an integer >= 11"):
        sanitize_tx_sb1_mail_rejections(p, tmp_path / "out.parquet", k_min=10)
