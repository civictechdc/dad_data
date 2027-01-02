"""Planted exact-pin (<= k_min) boundary parity tests for tools/nc_mail_arrival."""

from __future__ import annotations

from pathlib import Path
import sys

import pandas as pd
import pytest

TOOL_ROOT = Path(__file__).resolve().parents[1]
if str(TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOL_ROOT))

import birdie_audit  # noqa: E402
import birdie_cross_table as bct  # noqa: E402
import birdie_disparities as bd  # noqa: E402
import suppression  # noqa: E402


def _race_row(
    *,
    fips: str,
    race: str,
    sent: int,
    returned: int,
    accepted: int,
) -> dict[str, object]:
    return {
        "Year": 2024,
        "election_date": "2024-11-05",
        "State_Abbr": "NC",
        "county_fips_2022": fips,
        "county_name": "TEST",
        "mail_channel": "domestic_mail",
        "race": race,
        "ethnicity": "NOT HISPANIC OR NOT LATINO",
        "race_taxonomy_vintage": "state_voter_file_legacy",
        "ballots_sent": sent,
        "ballots_returned": returned,
        "ballots_accepted": accepted,
        "ballots_cured": 0,
        "ballots_rejected_total": returned - accepted,
        "rej_postal_late": 0,
        "rej_signature_witness_envelope": returned - accepted,
        "returned_with_dates": returned,
        "arrived_post_eday": 0,
        "share_arrived_by_t7": 1.0 if returned > 0 else None,
        "share_arrived_by_t3": 1.0 if returned > 0 else None,
        "share_arrived_by_t1": 1.0 if returned > 0 else None,
        "share_arrived_by_t0": 1.0 if returned > 0 else None,
        "late_rejection_rate": 0.0 if returned > 0 else None,
        "signature_witness_defect_rate": (
            round((returned - accepted) / returned, 6) if returned > 0 else None
        ),
    }


def _disp_row(
    *,
    geo_level: str,
    geo_id: str,
    metric: str,
    race_group: str,
    denom: int,
    num: float,
    sup: bool = False,
) -> dict[str, object]:
    return {
        "Year": 2024,
        "election_type": "general",
        "State_Abbr": "NC",
        "geo_level": geo_level,
        "geo_id": geo_id,
        "county_fips_2022": geo_id if geo_level == "county" else None,
        "return_channel_scope": "mail_only_excl_dropbox_uocava",
        "outcome_metric": metric,
        "race_group": race_group,
        "race_taxonomy_vintage": "state_voter_file_legacy",
        "estimator_method": "self_reported_exact",
        "control_for_first_time_vbm": False,
        "denominator_n": None if sup else denom,
        "numerator_n": None if sup else num,
        "rate_est": None if sup else round(num / denom, 6),
        "rate_se_dual_bootstrap": None if sup else 0.01,
        "rate_ci95_lo": None if sup else 0.0,
        "rate_ci95_hi": None if sup else 1.0,
        "disparity_vs_white_pp": None,
        "disparity_ci95_lo_pp": None,
        "disparity_ci95_hi_pp": None,
        "is_k11_suppressed": sup,
        "suppression_reason": "k11_suppressed" if sup else "none",
        "birdie_validation_mae_pp": None,
        "birdie_race_free_states_status": "gated_on_tract_bg_priors",
        "lost_votes_understatement_flag": True,
        "source_dataset_id": "test",
    }


def test_birdie_cross_table_exact_pin_helpers() -> None:
    """Match k11_birdie_gate: reject R - (|S| - 1) <= k_min, allow k_min + 1."""
    assert bct.needs_margin_slack(12.0, 2, 11) is True
    assert bct.needs_margin_slack(13.0, 2, 11) is False
    assert bct.needs_margin_slack(13.0, 3, 11) is True
    assert bct.needs_margin_slack(14.0, 3, 11) is False

    assert bct._diff_leaks(12.0, 0.0, 2, 11) is True
    assert bct._diff_leaks(13.0, 0.0, 2, 11) is False

    assert bct._three_way_residual_leaks(12.0, 0.0, 0.0, 2, 0, 11) is True
    assert bct._three_way_residual_leaks(13.0, 0.0, 0.0, 2, 0, 11) is False
    assert bct._three_way_residual_leaks(12.0, 0.0, 0.0, 0, 2, 11) is True
    assert bct._three_way_residual_leaks(13.0, 0.0, 0.0, 0, 2, 11) is False

    # rej_part branch when hid_rej == 0 and >=2 rejection metrics are suppressed.
    base_sib = {
        "vis_ret": 200.0,
        "hid_ret": 0,
        "vis_late": 0.0,
        "hid_late": 2,
        "vis_cured": 0.0,
        "hid_cured": 0,
        "vis_swe": 0.0,
        "hid_swe": 2,
        "vis_rej": 27.0,  # 27 - 15 = 12 across 2 hidden metrics -> exact-pin!
        "hid_rej": 0,
        "vis_t2_t0": 0.0,
        "hid_t2_t0": 0,
        "vis_comp_late": 200.0,
        "hid_comp_late": 0,
    }
    assert "rej_part" in bct.sibling_bucket_leaks(
        sib=base_sib,
        ret_d=None,
        arr_d=None,
        arr_n=None,
        late_n=None,
        cured_n=None,
        sig_n=None,
        env_n=15.0,
        late_suppressed=True,
        sig_suppressed=True,
        env_suppressed=False,
        k_min=11,
    )
    ok_sib = {**base_sib, "vis_rej": 28.0}  # 28 - 15 = 13 -> slack 12 > 11
    assert "rej_part" not in bct.sibling_bucket_leaks(
        sib=ok_sib,
        ret_d=None,
        arr_d=None,
        arr_n=None,
        late_n=None,
        cured_n=None,
        sig_n=None,
        env_n=15.0,
        late_suppressed=True,
        sig_suppressed=True,
        env_suppressed=False,
        k_min=11,
    )


def test_birdie_disparities_exact_pin_audit_and_suppressor() -> None:
    """Audit rejects (n_hidden=2, residual=12) and suppressor pulls an extra cell; 13 passes."""
    bad_df = pd.DataFrame(
        [
            _disp_row(
                geo_level="county",
                geo_id="37001",
                metric="rej_postal_late_rate",
                race_group="white_nh",
                denom=100,
                num=20.0,
            ),
            _disp_row(
                geo_level="county",
                geo_id="37001",
                metric="rej_postal_late_rate",
                race_group="black_nh",
                denom=7,
                num=0.0,
                sup=True,
            ),
            _disp_row(
                geo_level="county",
                geo_id="37001",
                metric="rej_postal_late_rate",
                race_group="asian_nh",
                denom=5,
                num=0.0,
                sup=True,
            ),
        ]
    )
    ct_12 = {(2024, "37001"): {"returned": 112, "late": 20}}
    aud_bad = birdie_audit.audit_k11_disparities_frame(bad_df, k_min=11, county_totals=ct_12)
    assert aud_bad["county_total_residual_slack_leaks"] >= 1
    with pytest.raises(ValueError, match="county_total_residual_slack_leaks"):
        birdie_audit.validate_birdie_disparities_frame(bad_df, k_min=11, county_totals=ct_12)

    raw_12 = pd.DataFrame(
        [
            _disp_row(
                geo_level="county",
                geo_id="37001",
                metric="rej_postal_late_rate",
                race_group="white_nh",
                denom=100,
                num=20.0,
            ),
            _disp_row(
                geo_level="county",
                geo_id="37001",
                metric="rej_postal_late_rate",
                race_group="black_nh",
                denom=7,
                num=0.0,
            ),
            _disp_row(
                geo_level="county",
                geo_id="37001",
                metric="rej_postal_late_rate",
                race_group="asian_nh",
                denom=5,
                num=0.0,
            ),
        ]
    )
    sup_12 = bd.apply_k11_disparity_suppression(raw_12, k_min=11, county_totals=ct_12)
    assert bool(sup_12["is_k11_suppressed"].all()) is True
    aud_12 = birdie_audit.audit_k11_disparities_frame(sup_12, k_min=11, county_totals=ct_12)
    assert aud_12["county_total_residual_slack_leaks"] == 0

    raw_13 = raw_12.copy()
    raw_13.loc[raw_13["race_group"] == "asian_nh", "denominator_n"] = 6
    ct_13 = {(2024, "37001"): {"returned": 113, "late": 20}}
    sup_13 = bd.apply_k11_disparity_suppression(raw_13, k_min=11, county_totals=ct_13)
    white_13 = sup_13.loc[sup_13["race_group"] == "white_nh"].iloc[0]
    assert bool(white_13["is_k11_suppressed"]) is False
    aud_13 = birdie_audit.audit_k11_disparities_frame(sup_13, k_min=11, county_totals=ct_13)
    assert aud_13["county_total_residual_slack_leaks"] == 0


def test_suppression_stratum_exact_pin_12_vs_13() -> None:
    """_column_stratum_needs_suppression and suppress_nc_mail_race_k11 reject 11 and allow 12."""
    assert (
        suppression._column_stratum_needs_suppression(
            [5, 7], threshold=11, require_all_rows_min_one=True
        )
        is True
    )
    assert (
        suppression._column_stratum_needs_suppression(
            [6, 7], threshold=11, require_all_rows_min_one=True
        )
        is False
    )
    assert (
        suppression._column_stratum_needs_suppression(
            [4, 4, 5], threshold=11, require_all_rows_min_one=True
        )
        is True
    )
    assert (
        suppression._column_stratum_needs_suppression(
            [4, 4, 6], threshold=11, require_all_rows_min_one=True
        )
        is False
    )

    df = pd.DataFrame(
        [
            # 37015 exact-pin: unreturned 4 + 5 + 4 = 13 across 3 rows -> 13 - 2 = 11 <= 11.
            _race_row(fips="37015", race="INDIGENOUS", sent=4, returned=0, accepted=0),
            _race_row(fips="37015", race="TWO_OR_MORE", sent=5, returned=0, accepted=0),
            _race_row(fips="37015", race="BLACK", sent=16, returned=12, accepted=12),
            _race_row(fips="37015", race="WHITE", sent=100, returned=80, accepted=80),
            # 37017 safe: unreturned 4 + 5 + 5 = 14 across 3 rows -> 14 - 2 = 12 > 11.
            _race_row(fips="37017", race="INDIGENOUS", sent=4, returned=0, accepted=0),
            _race_row(fips="37017", race="TWO_OR_MORE", sent=5, returned=0, accepted=0),
            _race_row(fips="37017", race="BLACK", sent=17, returned=12, accepted=12),
            _race_row(fips="37017", race="WHITE", sent=100, returned=80, accepted=80),
        ]
    )
    sup = suppression.suppress_nc_mail_race_k11(df)
    c15 = sup[sup["county_fips_2022"] == "37015"].set_index("race")
    c17 = sup[sup["county_fips_2022"] == "37017"].set_index("race")
    assert int(c15["k_suppressed"].sum()) == 4
    assert int(c17["k_suppressed"].sum()) == 3
    assert int(c17.loc["WHITE", "ballots_sent"]) == 100
