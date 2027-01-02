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
        # Separate election_dt verifies safe zeros stay visible when no sibling leaks exist:
        _ncrow("S5", "D5", 100, 0, 100) | {"election_dt": "2020-11-03", "election_year": 2020},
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
    # Dual-complement closure hides accepted across the entire 2024 county (S4 unacc=2 unclosable).
    assert out["accepted_suppressed"][4] is True
    assert out["is_suppressed"][5] is False
    assert out["total_checkins"][5] == 20
    assert out["sdr_checkins"][5] is None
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
    with pytest.raises(ValueError, match="k_min must be an integer >= 11"):
        sanitize_sentinel_voter_churn(p, tmp_path / "out.parquet", k_min=True)  # type: ignore[arg-type]


def test_sentinel_attack_ab_off_by_one_rem_14_sum_lb_4(tmp_path: Path) -> None:
    # Two hidden transitions (max_lb=2 each -> sum_lb=4) with rem=14 -> max_cell=11 (leak!).
    # Must pull in companion transition (40) so rem=54 and rem - sum_lb >= 11.
    rows = [
        _srow("active_to_active", "overall", "ALL", 200, 254),
        _srow("active_to_inactive", "overall", "ALL", 40, 254),
        _srow("active_to_dropped_from_file", "overall", "ALL", None, 254, True),
        _srow("inactive_to_inactive", "overall", "ALL", None, 254, True),
        _srow("active_to_dropped_from_file", "party_bucket", "DEM", None, 254, True),
        _srow("active_to_dropped_from_file", "party_bucket", "REP", None, 254, True),
        _srow("inactive_to_inactive", "party_bucket", "DEM", None, 254, True),
        _srow("inactive_to_inactive", "party_bucket", "REP", None, 254, True),
    ]
    src = _write_pq(tmp_path / "sent_ab.parquet", rows, _SENTINEL_SCHEMA)
    dst = tmp_path / "sent_ab_clean.parquet"
    rec = sanitize_sentinel_voter_churn(src, dst)
    assert rec["t0_complementary_added"] == 1
    assert rec["grouped_gate_passed"] is True
    out = pq.read_table(dst).to_pydict()
    assert out["is_suppressed"][0] is False
    assert out["is_suppressed"][1] is True


def test_sentinel_rejects_null_flag_bad_rate_and_missing_overall(tmp_path: Path) -> None:
    bad_flag = [
        _srow("active_to_active", "overall", "ALL", 100, 100),
    ]
    bad_flag[0]["is_suppressed"] = None
    with pytest.raises(ValueError, match="expected non-null bool"):
        sanitize_sentinel_voter_churn(
            _write_pq(tmp_path / "bf.parquet", bad_flag, _SENTINEL_SCHEMA), tmp_path / "o1.parquet"
        )

    bad_rate = [_srow("active_to_active", "overall", "ALL", 100, 100)]
    bad_rate[0]["voter_churn_rate"] = 1.5
    with pytest.raises(ValueError, match="rate/share out of"):
        sanitize_sentinel_voter_churn(
            _write_pq(tmp_path / "br.parquet", bad_rate, _SENTINEL_SCHEMA), tmp_path / "o2.parquet"
        )

    bad_ent = [_srow("new_registrant", "overall", "ALL", 50, 100, cohort="t1_entrants")]
    bad_ent[0]["voter_churn_rate"] = 0.5
    with pytest.raises(ValueError, match="invalid non-null voter_churn_rate"):
        sanitize_sentinel_voter_churn(
            _write_pq(tmp_path / "be.parquet", bad_ent, _SENTINEL_SCHEMA), tmp_path / "o3.parquet"
        )

    miss_ov = [_srow("active_to_active", "party_bucket", "DEM", 50, 100)]
    with pytest.raises(ValueError, match="missing overall row"):
        sanitize_sentinel_voter_churn(
            _write_pq(tmp_path / "mo.parquet", miss_ov, _SENTINEL_SCHEMA), tmp_path / "o4.parquet"
        )


def test_tx_sb1_cross_stage_funnel_and_premasked_singleton(tmp_path: Path) -> None:
    def _t(fips: str, stage: str, cat: str, cnt: int | None, tot: int | None, sup: bool) -> dict:
        r = _txrow(fips, cat, cnt, tot, sup, "k11_suppressed" if sup else "none")
        r["record_stage"] = stage
        return r

    rows = [
        # 48001: req=48, acc=47 -> diff=1 (cross-stage leak!) -> must mask ballot_accepted.
        _t("48001", "application_requested", "Requested", 48, 48, False),
        _t("48001", "ballot_accepted", "Accepted", 47, 47, False),
        # 48003: req=17, acc=15, suppressed ballot_rejected -> diff=2 traps rejected!
        _t("48003", "application_requested", "Requested", 17, 17, False),
        _t("48003", "ballot_accepted", "Accepted", 15, 15, False),
        _t("48003", "ballot_rejected", "Sig", None, None, True),
        # 48005: pre-masked total (None) with n_sup==1 and visible 30 -> must suppress 30!
        _t("48005", "ballot_rejected", "A", None, None, True),
        _t("48005", "ballot_rejected", "B", 30, None, False),
        # 48007: safe funnel (req=100, acc=80, diff=20 >= 11) -> untouched!
        _t("48007", "application_requested", "Requested", 100, 100, False),
        _t("48007", "ballot_accepted", "Accepted", 80, 80, False),
    ]
    src = _write_pq(tmp_path / "tx_cs.parquet", rows, _TX_SCHEMA)
    dst = tmp_path / "tx_cs_clean.parquet"
    rec = sanitize_tx_sb1_mail_rejections(src, dst)
    assert rec["cross_stage_masked"] >= 2
    assert rec["complementary_added"] == 1
    assert rec["flagged_gate_passed"] is True
    assert rec["audit_gate_passed"] is True
    out = pq.read_table(dst).to_pydict()
    # 48001 leaves n_sup_downstream=1 (ballot_accepted only) under req=48 -> req also masked.
    assert out["is_k11_suppressed"][0] is True
    assert out["is_k11_suppressed"][1] is True
    assert out["county_stage_total"][1] is None
    assert out["is_k11_suppressed"][3] is True
    assert out["is_k11_suppressed"][6] is True
    assert out["record_count"][7] == 100
    assert out["record_count"][8] == 80


def test_nc_dual_complement_statewide_day_and_zero_companion_rejection(tmp_path: Path) -> None:
    # Old Fort Depot style complement leak: site has unacc=1 on D2 while tot is visible everywhere.
    # D1/D2 have zero unacc on D1 and 1 unacc on D2; whole site must hide accepted_checkins.
    rows = [
        _ncrow("OLD_FORT", "D1", 93, 0, 93),
        _ncrow("OLD_FORT", "D2", 99, 0, 98),  # unacc=1
        _ncrow("SAFE_SITE", "D1", 200, 20, 180),  # unacc=20, sdr=20
        _ncrow("SAFE_SITE", "D2", 200, 25, 175),  # unacc=25, sdr=25
        # Small statewide day row (total=5) on D3 must trigger companion on D3 or election.
        _ncrow("TINY_SITE", "D3", 5, 0, 5),
        _ncrow("OTHER_SITE", "D3", 20, 0, 20),
    ]
    # Add second election day so county_elec/state_elec remain safe while D1/D2 stay distinct.
    src = _write_pq(tmp_path / "nc_dc.parquet", rows, _NC_SCHEMA)
    dst = tmp_path / "nc_dc_clean.parquet"
    rec = sanitize_nc_early_vote_site_daily(src, dst)
    assert rec["accepted_complement_tight_margins_after"] == 0
    assert rec["accepted_visible_total_complement_tight_margins_after"] == 0
    assert rec["sdr_complement_tight_margins_after"] == 0
    assert rec["total_partial_tight_margins_after"] == 0
    assert rec["flagged_gate_passed"] is True
    assert rec["audit_gate_passed"] is True
    out = pq.read_table(dst).to_pydict()
    # Both OLD_FORT rows must have accepted_suppressed=True (no partial 192-191=1 leak).
    assert out["accepted_suppressed"][0] is True
    assert out["accepted_suppressed"][1] is True
    # TINY_SITE (5) and OTHER_SITE (20) on D3 both suppressed for total_checkins.
    assert out["is_suppressed"][4] is True
    assert out["is_suppressed"][5] is True


def test_nc_rejects_subcount_gt_total_and_cli_main(tmp_path: Path) -> None:
    from r2_silver_intake.cli.sanitize_live_companions import main

    bad_nc = [_ncrow("S1", "D1", 10, 11, 10)]
    with pytest.raises(ValueError, match="subcount > total"):
        sanitize_nc_early_vote_site_daily(
            _write_pq(tmp_path / "bnc.parquet", bad_nc, _NC_SCHEMA), tmp_path / "out.parquet"
        )

    good_tx = [_txrow("48001", "A", 20, 50, False), _txrow("48001", "B", 30, 50, False)]
    src = _write_pq(tmp_path / "cli_tx.parquet", good_tx, _TX_SCHEMA)
    dst = tmp_path / "cli_tx_out.parquet"
    rec_path = tmp_path / "cli_rec.json"
    assert (
        main(["tx-sb1", "--input", str(src), "--output", str(dst), "--receipt", str(rec_path)]) == 0
    )
    assert dst.is_file() and rec_path.is_file()


def test_tx_sb1_joint_both_suppressed_rejection_bound_and_multiyear_keys(tmp_path: Path) -> None:
    def _t(
        yr: int, fips: str, stage: str, cat: str, cnt: int | None, tot: int | None, sup: bool
    ) -> dict:
        r = _txrow(fips, cat, cnt, tot, sup, "k11_suppressed" if sup else "none")
        r["Year"] = yr
        r["record_stage"] = stage
        return r

    rows = [
        # 48017 style: req=48, acc=35 -> diff=13 across 4 suppressed rejection rows (13-3=10<=11).
        _t(2022, "48017", "application_requested", "Requested", 48, 48, False),
        _t(2022, "48017", "ballot_accepted", "Accepted", 35, 35, False),
        _t(2022, "48017", "application_rejected", "A1", None, None, True),
        _t(2022, "48017", "application_rejected", "A2", None, None, True),
        _t(2022, "48017", "ballot_rejected", "B1", None, None, True),
        _t(2022, "48017", "ballot_rejected", "B2", None, None, True),
        # Same county + election_label across two years must stay isolated via Year in group key.
        _t(2024, "48017", "application_requested", "Requested", 100, 100, False),
        _t(2024, "48017", "ballot_accepted", "Accepted", 80, 80, False),
    ]
    src = _write_pq(tmp_path / "tx_joint.parquet", rows, _TX_SCHEMA)
    dst = tmp_path / "tx_joint_clean.parquet"
    rec = sanitize_tx_sb1_mail_rejections(src, dst)
    assert rec["cross_stage_masked"] == 1
    out = pq.read_table(dst).to_pydict()
    assert out["is_k11_suppressed"][1] is True
    assert out["county_stage_total"][1] is None
    assert out["record_count"][6] == 100
    assert out["record_count"][7] == 80


def test_flagged_margins_rejects_total_checkins_small_and_suppressed_nonnull(
    tmp_path: Path,
) -> None:
    from r2_silver_intake.k11_strata import check_flagged_suppression_margins

    small_row = [
        _ncrow("S1", "D1", 5, 0, 5)
        | {"is_suppressed": False, "sdr_suppressed": False, "accepted_suppressed": False}
    ]
    small_p = tmp_path / "nc_small_tot.parquet"
    pq.write_table(pa.Table.from_pylist(small_row), small_p)
    with pq.ParquetFile(small_p) as pf:
        ok, reason, _ = check_flagged_suppression_margins(
            pf, flag_cols=("is_suppressed", "sdr_suppressed", "accepted_suppressed")
        )
    assert not ok and reason == "grouped_small_count_below_k11"

    leaked_row = [
        _ncrow("S1", "D1", 50, 0, 50)
        | {"is_suppressed": True, "sdr_suppressed": True, "accepted_suppressed": True}
    ]
    leaked_p = tmp_path / "nc_sup_tot.parquet"
    pq.write_table(pa.Table.from_pylist(leaked_row), leaked_p)
    with pq.ParquetFile(leaked_p) as pf:
        ok, reason, _ = check_flagged_suppression_margins(
            pf, flag_cols=("is_suppressed", "sdr_suppressed", "accepted_suppressed")
        )
    assert not ok and reason == "suppressed_non_null_base_count"


def test_tx_sb1_masks_req_when_acc_already_masked_or_cascades(tmp_path: Path) -> None:
    def _t(fips: str, stage: str, cat: str, cnt: int | None, tot: int | None, sup: bool) -> dict:
        r = _txrow(fips, cat, cnt, tot, sup, "k11_suppressed" if sup else "none")
        r["record_stage"] = stage
        return r

    rows = [
        # 48153: req=11, acc(1)+brej(1) -> slack=10 -> must mask req.
        _t("48153", "application_requested", "Requested", 11, 11, False),
        _t("48153", "ballot_accepted", "Accepted", None, None, True),
        _t("48153", "ballot_rejected", "B1", None, None, True),
        # 48163: req=14, acc(1)+arej(2)+brej(2)=5 -> slack=10 -> must mask req.
        _t("48163", "application_requested", "Requested", 14, 14, False),
        _t("48163", "ballot_accepted", "Accepted", None, None, True),
        _t("48163", "application_rejected", "A1", None, None, True),
        _t("48163", "application_rejected", "A2", None, None, True),
        _t("48163", "ballot_rejected", "B1", None, None, True),
        _t("48163", "ballot_rejected", "B2", None, None, True),
        # 48137: req=13, acc(1)+arej(1)+brej(1)=3 -> slack=11 exact-pin -> must mask req.
        _t("48137", "application_requested", "Requested", 13, 13, False),
        _t("48137", "ballot_accepted", "Accepted", None, None, True),
        _t("48137", "application_rejected", "A1", None, None, True),
        _t("48137", "ballot_rejected", "B1", None, None, True),
        # Planted cascade: req=12, acc=11, brej=sup -> iter 1 masks acc, iter 2 masks req!
        _t("48901", "application_requested", "Requested", 12, 12, False),
        _t("48901", "ballot_accepted", "Accepted", 11, 11, False),
        _t("48901", "ballot_rejected", "B1", None, None, True),
        # Visible downstream stage (arej=15) leaves upper=5 -> masks arej, keeps req=20 visible.
        _t("48903", "application_requested", "Requested", 20, 20, False),
        _t("48903", "ballot_accepted", "Accepted", None, None, True),
        _t("48903", "ballot_rejected", "B1", None, None, True),
        _t("48903", "application_rejected", "A1", 15, 15, False),
        # Safe control: req=100, acc(1)+brej(1) -> slack=99 -> req stays visible.
        _t("48905", "application_requested", "Requested", 100, 100, False),
        _t("48905", "ballot_accepted", "Accepted", None, None, True),
        _t("48905", "ballot_rejected", "B1", None, None, True),
        # upper <= 0 control: req=50, acc=50, brej=sup -> masks acc, keeps req=50 visible.
        _t("48907", "application_requested", "Requested", 50, 50, False),
        _t("48907", "ballot_accepted", "Accepted", 50, 50, False),
        _t("48907", "ballot_rejected", "B1", None, None, True),
    ]
    src = _write_pq(tmp_path / "tx_b1.parquet", rows, _TX_SCHEMA)
    dst = tmp_path / "tx_b1_clean.parquet"
    rec = sanitize_tx_sb1_mail_rejections(src, dst)
    assert rec["flagged_gate_passed"] is True
    assert rec["audit_gate_passed"] is True
    out = pq.read_table(dst).to_pydict()
    req_tot = {
        out["county_fips_2022"][i]: out["county_stage_total"][i]
        for i in range(len(out["Year"]))
        if out["record_stage"][i] == "application_requested"
    }
    assert req_tot["48153"] is None
    assert req_tot["48163"] is None
    assert req_tot["48137"] is None
    assert req_tot["48901"] is None
    assert req_tot["48903"] == 20
    assert out["county_stage_total"][19] is None  # 48903 arej masked
    assert req_tot["48905"] == 100
    assert req_tot["48907"] == 50
    assert out["county_stage_total"][24] is None  # 48907 acc masked


def test_sentinel_prefers_non_removal_t0_companion_and_guards_suppressed_removals(
    tmp_path: Path,
) -> None:
    # NC 37029 pattern: inactive_to_inactive=19 cascades -> MUST pick inactive_to_active=188
    # instead of removal transition active_to_dropped_from_file=50!
    rows_37029 = [
        _srow("active_to_active", "overall", "ALL", 6647, 8798),
        _srow("active_to_dropped_from_file", "overall", "ALL", 50, 8798),
        _srow("active_to_inactive", "overall", "ALL", 747, 8798),
        _srow("active_to_removed", "overall", "ALL", 200, 8798),
        _srow("inactive_to_active", "overall", "ALL", 188, 8798),
        _srow("inactive_to_dropped_from_file", "overall", "ALL", 631, 8798),
        _srow("inactive_to_inactive", "overall", "ALL", 19, 8798),
        _srow("inactive_to_removed", "overall", "ALL", 316, 8798),
        *[
            _srow("inactive_to_inactive", "age_band_5yr", f"B{j}", None, 8798, True)
            for j in range(9)
        ],
    ]
    src = _write_pq(tmp_path / "nc37029.parquet", rows_37029, _SENTINEL_SCHEMA)
    dst = tmp_path / "nc37029_clean.parquet"
    rec = sanitize_sentinel_voter_churn(src, dst)
    assert rec["grouped_gate_passed"] is True
    assert rec["masked_total_counties"] == 0
    out = pq.read_table(dst).to_pydict()
    by_tr = {
        out["status_transition"][i]: out["is_suppressed"][i]
        for i in range(len(out["status_transition"]))
        if out["stratification_dim"][i] == "overall"
    }
    assert by_tr["inactive_to_inactive"] is True
    assert by_tr["inactive_to_active"] is True
    for rem_tr in (
        "active_to_dropped_from_file",
        "active_to_removed",
        "inactive_to_dropped_from_file",
        "inactive_to_removed",
    ):
        assert by_tr[rem_tr] is False

    # NC 37041: already-suppressed single removal + single non-removal -> suppress 2nd removal
    # (inactive_to_removed=227) AND 2nd non-removal (inactive_to_active=187) so BOTH halves clear!
    rows_37041 = [
        _srow("active_to_active", "overall", "ALL", 8120, 10666),
        _srow("active_to_dropped_from_file", "overall", "ALL", None, 10666, True),
        _srow("active_to_inactive", "overall", "ALL", 781, 10666),
        _srow("active_to_removed", "overall", "ALL", 448, 10666),
        _srow("inactive_to_active", "overall", "ALL", 187, 10666),
        _srow("inactive_to_dropped_from_file", "overall", "ALL", 736, 10666),
        _srow("inactive_to_inactive", "overall", "ALL", None, 10666, True),
        _srow("inactive_to_removed", "overall", "ALL", 227, 10666),
    ]
    src41 = _write_pq(tmp_path / "nc37041.parquet", rows_37041, _SENTINEL_SCHEMA)
    dst41 = tmp_path / "nc37041_clean.parquet"
    rec41 = sanitize_sentinel_voter_churn(src41, dst41)
    assert rec41["masked_total_counties"] == 0
    out41 = pq.read_table(dst41).to_pydict()
    by_tr41 = dict(zip(out41["status_transition"], out41["is_suppressed"], strict=True))
    assert by_tr41["active_to_dropped_from_file"] is True
    assert by_tr41["inactive_to_removed"] is True
    assert by_tr41["inactive_to_inactive"] is True
    assert by_tr41["inactive_to_active"] is True
    assert by_tr41["active_to_removed"] is False
    assert by_tr41["inactive_to_dropped_from_file"] is False
    assert by_tr41["active_to_active"] is False
    assert by_tr41["active_to_inactive"] is False

    # Unclosable single removal transition (no sibling removal) -> MUST mask county_t0_total.
    rows_solo = [
        _srow("active_to_active", "overall", "ALL", 200, 250),
        _srow("active_to_dropped_from_file", "overall", "ALL", None, 250, True),
        _srow("inactive_to_inactive", "overall", "ALL", None, 250, True),
    ]
    src_s = _write_pq(tmp_path / "solo.parquet", rows_solo, _SENTINEL_SCHEMA)
    dst_s = tmp_path / "solo_clean.parquet"
    rec_s = sanitize_sentinel_voter_churn(src_s, dst_s)
    assert rec_s["masked_total_counties"] == 1
    assert all(v is None for v in pq.read_table(dst_s).to_pydict()["county_t0_total"])
