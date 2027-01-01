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
