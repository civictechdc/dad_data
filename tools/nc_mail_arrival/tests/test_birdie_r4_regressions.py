"""Planted negative-control regression tests for R4 privacy review findings."""

from __future__ import annotations

import pandas as pd
import pytest

from birdie_audit import audit_k11_disparities_frame, validate_birdie_disparities_frame
from birdie_cross_table import (
    county_three_way_outside_totals,
    sibling_bucket_leaks,
    summarize_sibling_nc_race,
)
from birdie_disparities import build_mail_disparities_table


def _panel_rows(
    county_fips: str,
    race: str,
    ethnicity: str,
    counts: list[tuple[str, int, str | None, str | None]],
    *,
    year: int = 2024,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for status, n, send_dt, rtn_dt in counts:
        for _ in range(n):
            rows.append(
                {
                    "election_year": year,
                    "county_fips_2022": county_fips,
                    "race": race,
                    "ethnicity": ethnicity,
                    "voting_method": "MAIL",
                    "ballot_status": status,
                    "ballot_send_dt": send_dt,
                    "ballot_rtn_dt": rtn_dt,
                    "uocava_flag": False,
                }
            )
    return rows


def test_r4_high1_cure_derived_swe_blocked_in_two_way_and_sibling() -> None:
    """R4-HIGH-1: cure_d - cure_n exposes exact sig_mm + env_obj even when sig/env suppressed."""
    # Plant a county where white_nh has cure_d=30, cure_n=15 -> cure_d - cure_n = 15 (swe=15),
    # while sig=8 and env=7 are individually suppressed (in 1..10)!
    # County total swe = 15 (white) + 4 (black) + 4 (asian) = 23 -> 23 - 15 = 8 in 1..10!
    panel = pd.DataFrame(
        _panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 170, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 15, "2024-10-01", "2024-10-18"),
                ("SIGNATURE DIFFERENT", 8, "2024-10-01", "2024-10-20"),
                ("WITNESS INFO INCOMPLETE", 7, "2024-10-01", "2024-10-20"),
            ],
        )
        + _panel_rows(
            "37001",
            "BLACK OR AFRICAN AMERICAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 96, "2024-10-01", "2024-10-15"),
                ("SIGNATURE DIFFERENT", 2, "2024-10-01", "2024-10-20"),
                ("WITNESS INFO INCOMPLETE", 2, "2024-10-01", "2024-10-20"),
            ],
        )
        + _panel_rows(
            "37001",
            "ASIAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 76, "2024-10-01", "2024-10-15"),
                ("SIGNATURE DIFFERENT", 2, "2024-10-01", "2024-10-20"),
                ("WITNESS INFO INCOMPLETE", 2, "2024-10-01", "2024-10-20"),
            ],
        )
    )
    # Standalone build (NO sibling_nc_race): 2-way county SWE check MUST suppress white_nh cure!
    disp, audit = build_mail_disparities_table(nc_panel_df=panel)
    assert audit["county_total_residual_slack_leaks"] == 0
    w_cure = disp[
        (disp["geo_id"] == "37001")
        & (disp["race_group"] == "white_nh")
        & (disp["outcome_metric"] == "cure_completion_rate")
    ]
    assert w_cure["is_k11_suppressed"].all()

    # Sibling check: late_n (20) + (cure_d 30 - cured_n 15 = 15) = 35 vs vis_rej 38 -> diff 3!
    sib = {
        "vis_ret": 200.0,
        "hid_ret": 0,
        "vis_late": 20.0,
        "hid_late": 0,
        "vis_cured": 15.0,
        "hid_cured": 0,
        "vis_swe": 15.0,
        "hid_swe": 0,
        "vis_rej": 38.0,
        "hid_rej": 0,
        "vis_t2_t0": 0.0,
        "hid_t2_t0": 0,
        "vis_comp_late": 180.0,
        "hid_comp_late": 0,
        "has_rollover": False,
    }
    leaks = sibling_bucket_leaks(
        sib=sib,
        ret_d=200.0,
        arr_d=None,
        arr_n=None,
        late_n=20.0,
        cured_n=15.0,
        cure_d=30.0,
        sig_n=None,
        env_n=None,
        late_suppressed=False,
        sig_suppressed=True,
        env_suppressed=True,
        k_min=11,
    )
    assert "cure_rej_sum" in leaks

    # Planted standalone audit negative control: published cure_completion_rate leaking ct["swe"].
    planted_bad = pd.DataFrame(
        [
            {
                "Year": 2024,
                "election_type": "general",
                "State_Abbr": "NC",
                "geo_level": "county",
                "geo_id": "37001",
                "county_fips_2022": "37001",
                "return_channel_scope": "mail_only_excl_dropbox_uocava",
                "outcome_metric": "cure_completion_rate",
                "race_group": "white_nh",
                "race_taxonomy_vintage": "state_voter_file_legacy",
                "estimator_method": "self_reported_exact",
                "control_for_first_time_vbm": False,
                "denominator_n": 30,
                "numerator_n": 15.0,
                "rate_est": 0.5,
                "rate_se_dual_bootstrap": 0.091287,
                "rate_ci95_lo": 0.3315,
                "rate_ci95_hi": 0.6685,
                "disparity_vs_white_pp": float("nan"),
                "disparity_ci95_lo_pp": float("nan"),
                "disparity_ci95_hi_pp": float("nan"),
                "is_k11_suppressed": False,
                "suppression_reason": "none",
                "birdie_validation_mae_pp": float("nan"),
                "birdie_race_free_states_status": "gated_on_tract_bg_priors",
                "lost_votes_understatement_flag": True,
                "source_dataset_id": "nc_test",
            }
        ]
    )
    aud_bad = audit_k11_disparities_frame(planted_bad, county_totals={(2024, "37001"): {"swe": 23}})
    assert aud_bad["county_total_residual_slack_leaks"] == 1
    with pytest.raises(ValueError, match="county_total_residual_slack_leaks"):
        validate_birdie_disparities_frame(planted_bad, county_totals={(2024, "37001"): {"swe": 23}})


def test_r4_med1_county_only_all_suppressed_rollover_preserved() -> None:
    """R4-MED-1: county with ONLY ALL_SUPPRESSED rollover row emits hid=1 in 2-way and 3-way."""
    sib_df = pd.DataFrame(
        [
            {
                "Year": 2026,
                "county_fips_2022": "37099",
                "mail_channel": "domestic_mail",
                "race": "ALL_SUPPRESSED",
                "ethnicity": "ALL_SUPPRESSED",
                "k_suppressed": True,
                "ballots_returned": None,
                "rej_postal_late": None,
                "ballots_cured": None,
                "rej_signature_witness_envelope": None,
                "ballots_rejected_total": None,
            }
        ]
    )
    summary = summarize_sibling_nc_race(sib_df)
    assert (2026, "37099", "ALL_SUPPRESSED") in summary
    assert summary[(2026, "37099", "ALL_SUPPRESSED")]["hid_ret"] == 1
    outside = county_three_way_outside_totals(
        year=2026,
        county_fips="37099",
        visible_birdie_rgs={"white_nh"},
        sibling_nc_race=summary,
    )
    assert outside["hid_ret"] == 1
    assert outside["vis_ret"] == 0.0


def test_r5_high1_complementary_companion_ge11_blocked_via_cure_and_sibling_swe() -> None:
    """R5-HIGH-1: 4-group PoC with k=3 primary env + 15 complementary env companion.

    Neither published cure_completion_rate nor nc_race.swe (hid_swe == 0) may coexist
    with visible sig + suppressed env (value 15 >= 11) to reconstruct the companion!
    """
    panel = pd.DataFrame(
        _panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 150, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 20, "2024-10-01", "2024-10-18"),
                ("SIGNATURE DIFFERENT", 12, "2024-10-01", "2024-10-20"),
                ("WITNESS INFO INCOMPLETE", 15, "2024-10-01", "2024-10-20"),
            ],
        )
        + _panel_rows(
            "37001",
            "BLACK OR AFRICAN AMERICAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 120, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 15, "2024-10-01", "2024-10-18"),
                ("SIGNATURE DIFFERENT", 14, "2024-10-01", "2024-10-20"),
                ("WITNESS INFO INCOMPLETE", 3, "2024-10-01", "2024-10-20"),
            ],
        )
        + _panel_rows(
            "37001",
            "ASIAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 100, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 18, "2024-10-01", "2024-10-18"),
                ("SIGNATURE DIFFERENT", 16, "2024-10-01", "2024-10-20"),
                ("WITNESS INFO INCOMPLETE", 20, "2024-10-01", "2024-10-20"),
            ],
        )
        + _panel_rows(
            "37001",
            "OTHER",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 100, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 19, "2024-10-01", "2024-10-18"),
                ("SIGNATURE DIFFERENT", 18, "2024-10-01", "2024-10-20"),
                ("WITNESS INFO INCOMPLETE", 22, "2024-10-01", "2024-10-20"),
            ],
        )
    )
    sibling = pd.DataFrame(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": race,
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": ret,
                "rej_postal_late": 0,
                "ballots_cured": cured,
                "rej_signature_witness_envelope": swe,
                "ballots_rejected_total": swe,
            }
            for race, ret, cured, swe in (
                ("WHITE", 197, 20, 27),
                ("BLACK OR AFRICAN AMERICAN", 152, 15, 17),
                ("ASIAN", 154, 18, 36),
                ("OTHER", 159, 19, 40),
            )
        ]
    )
    disp, audit = build_mail_disparities_table(nc_panel_df=panel, sibling_nc_race_df=sibling)
    assert audit["cross_measure_cure_outcome_leaks"] == 0
    assert audit["sibling_nc_race_cross_table_leaks"] == 0
    assert audit["state_county_residual_slack_leaks"] == 0

    # Verify white_nh (complementary-suppressed env=15) never exposes cure + visible sig
    # OR visible sig alongside nc_race.swe (hid_swe == 0)!
    w = disp[(disp["geo_id"] == "37001") & (disp["race_group"] == "white_nh")].set_index(
        "outcome_metric"
    )
    if bool(w.at["rej_objective_envelope_rate", "is_k11_suppressed"]):
        assert not (
            not bool(w.at["rej_signature_mismatch_rate", "is_k11_suppressed"])
            and not bool(w.at["cure_completion_rate", "is_k11_suppressed"])
        )
        assert bool(w.at["rej_signature_mismatch_rate", "is_k11_suppressed"])

    # Planted negative control 1: audit_k11_disparities_frame catches cure + sig with env=15 hidden.
    def _row(metric: str, *, sup: bool, d: int | None, n: float | None) -> dict[str, object]:
        return {
            "Year": 2024,
            "election_type": "general",
            "State_Abbr": "NC",
            "geo_level": "county",
            "geo_id": "37001",
            "county_fips_2022": "37001",
            "return_channel_scope": "mail_only_excl_dropbox_uocava",
            "outcome_metric": metric,
            "race_group": "white_nh",
            "race_taxonomy_vintage": "state_voter_file_legacy",
            "estimator_method": "self_reported_exact",
            "control_for_first_time_vbm": False,
            "denominator_n": d,
            "numerator_n": n,
            "rate_est": (n / d) if (not sup and d and n is not None) else float("nan"),
            "rate_se_dual_bootstrap": 0.01 if not sup else float("nan"),
            "rate_ci95_lo": 0.01 if not sup else float("nan"),
            "rate_ci95_hi": 0.5 if not sup else float("nan"),
            "disparity_vs_white_pp": float("nan"),
            "disparity_ci95_lo_pp": float("nan"),
            "disparity_ci95_hi_pp": float("nan"),
            "is_k11_suppressed": sup,
            "suppression_reason": "k11_suppressed" if sup else "none",
            "birdie_validation_mae_pp": float("nan"),
            "birdie_race_free_states_status": "gated_on_tract_bg_priors",
            "lost_votes_understatement_flag": True,
            "source_dataset_id": "nc_test",
        }

    planted = pd.DataFrame(
        [
            _row("cure_completion_rate", sup=False, d=47, n=20.0),
            _row("rej_signature_mismatch_rate", sup=False, d=197, n=12.0),
            _row("rej_objective_envelope_rate", sup=True, d=None, n=None),
        ]
    )
    aud_cure = audit_k11_disparities_frame(planted)
    assert aud_cure["cross_measure_cure_outcome_leaks"] == 1

    # Planted negative control 2: sibling_bucket_leaks catches vis_swe(27) - sig(12) = 15 >= 11!
    sib_rec = {
        "vis_ret": 197.0,
        "hid_ret": 0,
        "vis_late": 0.0,
        "hid_late": 0,
        "vis_cured": 20.0,
        "hid_cured": 0,
        "vis_swe": 27.0,
        "hid_swe": 0,
        "vis_rej": 27.0,
        "hid_rej": 0,
        "vis_t2_t0": 0.0,
        "hid_t2_t0": 0,
        "vis_comp_late": 197.0,
        "hid_comp_late": 0,
        "has_rollover": False,
    }
    leaks = sibling_bucket_leaks(
        sib=sib_rec,
        ret_d=197.0,
        arr_d=None,
        arr_n=None,
        late_n=None,
        cured_n=None,
        cure_d=None,
        sig_n=12.0,
        env_n=None,
        late_suppressed=False,
        sig_suppressed=False,
        env_suppressed=True,
        k_min=11,
    )
    assert "sig_only" in leaks


def test_r6_high1_zero_vis_cure_placeholder_stratum_dropped_and_audited() -> None:
    """R6-HIGH-1: 5 suppressed cure rows when ct['curable']=14 (14-4=10<11) must be dropped."""
    # 5 race groups, each has >=20 returned (so returned rows are published), 0 rejections,
    # and 2..4 cured ballots (sum=14, so all 5 cure rows are primary-suppressed, n_vis=0).
    panel = pd.DataFrame(
        _panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 50, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 4, "2024-10-01", "2024-10-18"),
            ],
        )
        + _panel_rows(
            "37001",
            "BLACK OR AFRICAN AMERICAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 40, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 3, "2024-10-01", "2024-10-18"),
            ],
        )
        + _panel_rows(
            "37001",
            "ASIAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 30, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 3, "2024-10-01", "2024-10-18"),
            ],
        )
        + _panel_rows(
            "37001",
            "OTHER",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 30, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 2, "2024-10-01", "2024-10-18"),
            ],
        )
        + _panel_rows(
            "37001",
            "WHITE",
            "HISPANIC OR LATINO",
            [
                ("ACCEPTED", 30, "2024-10-01", "2024-10-15"),
                ("ACCEPTED - CURED", 2, "2024-10-01", "2024-10-18"),
            ],
        )
    )
    disp, audit = build_mail_disparities_table(nc_panel_df=panel)
    assert audit["county_total_residual_slack_leaks"] == 0
    # County 37001 cure_completion_rate placeholder rows MUST be dropped completely!
    c_cure = disp[(disp["geo_id"] == "37001") & (disp["outcome_metric"] == "cure_completion_rate")]
    assert c_cure.empty
    # Published returned-denominator rows are NOT lost!
    c_late = disp[
        (disp["geo_id"] == "37001")
        & (disp["outcome_metric"] == "rej_postal_late_rate")
        & (~disp["is_k11_suppressed"])
    ]
    assert len(c_late) == 5

    # Planted negative control: keeping 5 suppressed cure rows when curable=14 fails audit!
    planted_placeholders = pd.DataFrame(
        [
            {
                "Year": 2024,
                "election_type": "general",
                "State_Abbr": "NC",
                "geo_level": "county",
                "geo_id": "37001",
                "county_fips_2022": "37001",
                "return_channel_scope": "mail_only_excl_dropbox_uocava",
                "outcome_metric": "cure_completion_rate",
                "race_group": rg,
                "race_taxonomy_vintage": "state_voter_file_legacy",
                "estimator_method": "self_reported_exact",
                "control_for_first_time_vbm": False,
                "denominator_n": pd.NA,
                "numerator_n": float("nan"),
                "rate_est": float("nan"),
                "rate_se_dual_bootstrap": float("nan"),
                "rate_ci95_lo": float("nan"),
                "rate_ci95_hi": float("nan"),
                "disparity_vs_white_pp": float("nan"),
                "disparity_ci95_lo_pp": float("nan"),
                "disparity_ci95_hi_pp": float("nan"),
                "is_k11_suppressed": True,
                "suppression_reason": "k11_suppressed",
                "birdie_validation_mae_pp": float("nan"),
                "birdie_race_free_states_status": "gated_on_tract_bg_priors",
                "lost_votes_understatement_flag": True,
                "source_dataset_id": "nc_test",
            }
            for rg in ("white_nh", "black_nh", "asian_nh", "aian_other_nh", "hispanic")
        ]
    )
    aud_bad = audit_k11_disparities_frame(
        planted_placeholders,
        county_totals={(2024, "37001"): {"curable": 14, "cured": 14, "swe": 0}},
    )
    assert aud_bad["county_total_residual_slack_leaks"] == 1


def test_r6_med1_ballots_rejected_total_reconstructs_ge11_companion_blocked() -> None:
    """R6-MED-1: hid_rej == 0 with 1 suppressed rejection part flags even when rem >= 11."""
    sib = {
        "vis_ret": 250.0,
        "hid_ret": 0,
        "vis_late": 20.0,
        "hid_late": 0,
        "vis_cured": 20.0,
        "hid_cured": 0,
        "vis_swe": 27.0,
        "hid_swe": 1,  # swe hidden, so only rej_total exposes the companion!
        "vis_rej": 47.0,
        "hid_rej": 0,
        "vis_t2_t0": 0.0,
        "hid_t2_t0": 0,
        "vis_comp_late": 230.0,
        "hid_comp_late": 0,
        "has_rollover": False,
    }
    # Case A: eff_swe=27 visible (via sig+env), late suppressed (47 - 27 = 20 >= 11) -> rej_part!
    assert "rej_part" in sibling_bucket_leaks(
        sib=sib,
        ret_d=250.0,
        arr_d=None,
        arr_n=None,
        late_n=None,
        cured_n=None,
        cure_d=None,
        sig_n=12.0,
        env_n=15.0,
        late_suppressed=True,
        sig_suppressed=False,
        env_suppressed=False,
        k_min=11,
    )
    # Case B: late=20 + sig=12 visible, env suppressed (47 - 32 = 15 >= 11) -> rej_part!
    assert "rej_part" in sibling_bucket_leaks(
        sib=sib,
        ret_d=250.0,
        arr_d=None,
        arr_n=None,
        late_n=20.0,
        cured_n=None,
        cure_d=None,
        sig_n=12.0,
        env_n=None,
        late_suppressed=False,
        sig_suppressed=False,
        env_suppressed=True,
        k_min=11,
    )
