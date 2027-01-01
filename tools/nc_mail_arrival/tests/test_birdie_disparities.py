"""Unit and planted negative-control tests for native ``birdie_disparities.py``."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from birdie_cross_table import (
    county_metric_slack_violation,
    county_three_way_outside_totals,
    sibling_bucket_leaks,
    summarize_sibling_nc_race,
)
from birdie_disparities import (
    MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA,
    apply_k11_disparity_suppression,
    audit_k11_disparities_frame,
    build_mail_disparities_table,
    build_nc_self_reported_disparity_counts,
    classify_nc_status_series,
    map_nc_self_reported_race,
    run_build_birdie_disparities,
    validate_birdie_disparities_frame,
)
from nc_mail_aggregates import classify_nc_ballot_outcome


def _nc_panel_rows(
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


def test_issue_224_nc_status_parity_excludes_pending_from_rejections() -> None:
    statuses = [
        "ACCEPTED",
        "ACCEPTED - CURED",
        "ACCEPTED - EXCEPTION",
        "PENDING CURE",
        "PHOTO ID CURABLE",
        "UNDER REVIEW",
        "UNKNOWN",
        "WITNESS INFO INCOMPLETE",
        "SIGNATURE DIFFERENT",
        "RETURNED AFTER DEADLINE",
        "RETURNED UNDELIVERABLE",
        "SPOILED-EV",
    ]
    got = classify_nc_status_series(pd.Series(statuses)).tolist()
    expected = [classify_nc_ballot_outcome(s) for s in statuses]
    assert got == expected

    panel = pd.DataFrame(
        _nc_panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 100, "2024-10-01", "2024-10-20"),
                ("PENDING CURE", 15, "2024-10-01", "2024-10-25"),
                ("ACCEPTED - CURED", 12, "2024-10-01", "2024-10-26"),
                ("WITNESS INFO INCOMPLETE", 14, "2024-10-01", "2024-10-26"),
                ("RETURNED AFTER DEADLINE", 13, "2024-10-01", "2024-11-08"),
                ("DECEASED", 12, "2024-10-01", "2024-10-20"),
                ("UNKNOWN", 30, "2024-10-01", None),
            ],
        )
    )
    raw = build_nc_self_reported_disparity_counts(panel)
    county = raw[raw["geo_level"] == "county"].set_index("outcome_metric")
    # Returned includes accepted + cured + final rejections (incl. DECEASED) + returned PENDING
    # CURE (166), excluding unreturned UNKNOWN (30).
    assert int(county.loc["rej_objective_envelope_rate", "denominator_n"]) == 166
    # PENDING CURE and DECEASED (rej_other_admin) are excluded from envelope rej & curable denom.
    assert int(county.loc["rej_objective_envelope_rate", "numerator_n"]) == 14
    assert int(county.loc["rej_postal_late_rate", "numerator_n"]) == 13
    assert int(county.loc["cure_completion_rate", "denominator_n"]) == 26
    assert int(county.loc["cure_completion_rate", "numerator_n"]) == 12


def test_m13_undesignated_ethnicity_mapping_is_explicit_and_stable() -> None:
    mapped = map_nc_self_reported_race(
        pd.Series(["WHITE", "WHITE", "BLACK OR AFRICAN AMERICAN", "UNDESIGNATED"]),
        pd.Series(["UNDESIGNATED", "HISPANIC OR LATINO", "UNDESIGNATED", "UNDESIGNATED"]),
    )
    assert mapped.tolist() == ["white_nh", "hispanic", "black_nh", "unknown"]


def test_b1_shared_denominator_cross_outcome_union_closes_geo_and_state_county_leaks() -> None:
    """Planted B1: independent per-metric suppression would expose shared denominator_n."""
    # Three counties (37001, 37003, 37005) and two races (white_nh, black_nh).
    # In 37001 black_nh: denom = 5 (primary suppressed across all 3 rej metrics).
    # In 37003 black_nh: late = 4 (sup), sig = 0 (pub), env = 0 (pub) -> denom visible on sig/env!
    # In 37005 black_nh: late = 0 (pub), sig = 4 (sup), env = 0 (pub) -> denom visible on late/env!
    # Without shared-denom union collapsing, 37001 would be the ONLY county with hidden denom!
    rows: list[dict[str, object]] = []
    specs = [
        ("37001", "black_nh", 5, 1, 0, 0),
        ("37003", "black_nh", 40, 4, 0, 0),
        ("37005", "black_nh", 60, 0, 4, 0),
        ("37001", "white_nh", 100, 15, 0, 12),
        ("37003", "white_nh", 120, 18, 0, 14),
        ("37005", "white_nh", 140, 20, 0, 16),
    ]
    for fips, rg, den, late, sig, env in specs:
        for metric, num in (
            ("rej_postal_late_rate", late),
            ("rej_signature_mismatch_rate", sig),
            ("rej_objective_envelope_rate", env),
        ):
            rows.append(
                {
                    "Year": 2024,
                    "election_type": "general",
                    "State_Abbr": "NC",
                    "geo_level": "county",
                    "geo_id": fips,
                    "county_fips_2022": fips,
                    "return_channel_scope": "mail_only_excl_dropbox_uocava",
                    "outcome_metric": metric,
                    "race_group": rg,
                    "race_taxonomy_vintage": "state_voter_file_legacy",
                    "estimator_method": "self_reported_exact",
                    "control_for_first_time_vbm": False,
                    "denominator_n": den,
                    "numerator_n": float(num),
                    "birdie_validation_mae_pp": float("nan"),
                    "birdie_race_free_states_status": "gated_on_tract_bg_priors",
                    "lost_votes_understatement_flag": True,
                    "source_dataset_id": "nc_test",
                }
            )
    # Add state totals summing counties per race & metric.
    raw_df = pd.DataFrame(rows)
    state_agg = raw_df.groupby(["outcome_metric", "race_group"], as_index=False).agg(
        denominator_n=("denominator_n", "sum"),
        numerator_n=("numerator_n", "sum"),
    )
    for rec in state_agg.to_dict(orient="records"):
        rows.append(
            {
                "Year": 2024,
                "election_type": "general",
                "State_Abbr": "NC",
                "geo_level": "state",
                "geo_id": "NC",
                "county_fips_2022": None,
                "return_channel_scope": "mail_only_excl_dropbox_uocava",
                "outcome_metric": rec["outcome_metric"],
                "race_group": rec["race_group"],
                "race_taxonomy_vintage": "state_voter_file_legacy",
                "estimator_method": "self_reported_exact",
                "control_for_first_time_vbm": False,
                "denominator_n": int(rec["denominator_n"]),
                "numerator_n": float(rec["numerator_n"]),
                "birdie_validation_mae_pp": float("nan"),
                "birdie_race_free_states_status": "gated_on_tract_bg_priors",
                "lost_votes_understatement_flag": True,
                "source_dataset_id": "nc_test",
            }
        )

    suppressed = apply_k11_disparity_suppression(pd.DataFrame(rows))
    validated, audit = validate_birdie_disparities_frame(suppressed)
    assert audit["shared_denom_within_geo_leaks"] == 0
    assert audit["shared_denom_state_county_leaks"] == 0
    assert audit["state_county_residual_slack_leaks"] == 0
    assert len(validated) > 0


def test_b2a_cross_measure_differences_are_co_suppressed() -> None:
    """Planted B2a: ret_denom - arr_denom in 1..10 AND cure_denom - cure_num - env_num in 1..10."""
    panel_rows: list[dict[str, object]] = []
    for fips, mult in (("37001", 1), ("37003", 2), ("37005", 3)):
        for race in ("WHITE", "BLACK OR AFRICAN AMERICAN"):
            # 100 accepted with dates, 4 accepted missing send_dt (ret - arr = 4 in 1..10!),
            # 15 cured, 15 envelope rejected, 3 signature rejected (cure_denom - cured - env = 3!).
            panel_rows.extend(
                _nc_panel_rows(
                    fips,
                    race,
                    "NOT HISPANIC OR NOT LATINO",
                    [
                        ("ACCEPTED", 100 * mult, "2024-10-01", "2024-10-15"),
                        ("ACCEPTED", 20 * mult, "2024-10-01", "2024-11-03"),
                        ("ACCEPTED", 4, None, "2024-10-15"),
                        ("ACCEPTED - CURED", 15 * mult, "2024-10-01", "2024-10-20"),
                        ("WITNESS INFO INCOMPLETE", 15 * mult, "2024-10-01", "2024-10-20"),
                        ("SIGNATURE DIFFERENT", 3, "2024-10-01", "2024-10-20"),
                        ("RETURNED AFTER DEADLINE", 12 * mult, "2024-10-01", "2024-11-08"),
                    ],
                )
            )
    disp, audit = build_mail_disparities_table(nc_panel_df=pd.DataFrame(panel_rows))
    assert audit["cross_measure_ret_arr_leaks"] == 0
    assert audit["cross_measure_cure_outcome_leaks"] == 0
    assert audit["shared_denom_within_geo_leaks"] == 0
    assert audit["shared_denom_state_county_leaks"] == 0
    assert audit["state_county_residual_slack_leaks"] == 0
    # Verify late_arrival_t3_t0_share and cure_completion_rate were suppressed on leaky cells.
    arr_pub = disp[
        (disp["outcome_metric"] == "late_arrival_t3_t0_share") & (~disp["is_k11_suppressed"])
    ]
    cure_pub = disp[
        (disp["outcome_metric"] == "cure_completion_rate") & (~disp["is_k11_suppressed"])
    ]
    # County cells all have ret-arr=4 and sig=3, so none may stay published alongside rej_*.
    assert (arr_pub["geo_level"] == "county").sum() == 0
    assert (cure_pub["geo_level"] == "county").sum() == 0


def test_run_build_carries_non_nc_rows_and_writes_verified_artifacts(tmp_path: Path) -> None:
    panel = pd.DataFrame(
        _nc_panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 100, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 15, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "BLACK OR AFRICAN AMERICAN",
            "UNDESIGNATED",
            [
                ("ACCEPTED", 100, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 12, "2024-10-01", "2024-11-08"),
            ],
        )
    )
    nc_pq = tmp_path / "nc_panel.parquet"
    panel.to_parquet(nc_pq, index=False)

    # Carry a clean FL row pair (must be preserved while NC rows are replaced).
    fl_carry = pd.DataFrame(
        [
            {
                "Year": 2020,
                "election_type": "primary",
                "State_Abbr": "FL",
                "geo_level": "state",
                "geo_id": "FL",
                "county_fips_2022": None,
                "return_channel_scope": "all_mail_absentee_county_agg",
                "outcome_metric": "rej_total_mail_rate",
                "race_group": "white_nh",
                "race_taxonomy_vintage": "state_voter_file_legacy",
                "estimator_method": "self_reported_exact",
                "control_for_first_time_vbm": False,
                "denominator_n": 200,
                "numerator_n": 20.0,
                "rate_est": 0.1,
                "rate_se_dual_bootstrap": 0.021213,
                "rate_ci95_lo": 0.065642,
                "rate_ci95_hi": 0.149415,
                "disparity_vs_white_pp": float("nan"),
                "disparity_ci95_lo_pp": float("nan"),
                "disparity_ci95_hi_pp": float("nan"),
                "is_k11_suppressed": False,
                "suppression_reason": "none",
                "birdie_validation_mae_pp": float("nan"),
                "birdie_race_free_states_status": "gated_on_tract_bg_priors",
                "lost_votes_understatement_flag": True,
                "source_dataset_id": "fl_healthy_elections_2020p_mail",
            }
        ]
    )
    carry_pq = tmp_path / "carry.parquet"
    fl_carry.to_parquet(carry_pq, index=False)

    out_dir = tmp_path / "out"
    target_pq, audit = run_build_birdie_disparities(
        nc_panel_path=nc_pq,
        out_dir=out_dir,
        carry_non_nc_path=carry_pq,
    )
    assert target_pq.is_file()
    assert (out_dir / "mail_lifecycle_birdie_disparities_k11.odcs.json").is_file()
    assert audit["total_rows"] > 1
    out_df = pd.read_parquet(target_pq)
    assert set(out_df["State_Abbr"].unique()) == {"FL", "NC"}
    assert pq.read_schema(target_pq).names == MAIL_LIFECYCLE_BIRDIE_DISPARITIES_K11_SCHEMA.names


def test_audit_catches_planted_non_null_on_suppressed_and_small_complement() -> None:
    base = pd.DataFrame(
        [
            {
                "Year": 2024,
                "election_type": "general",
                "State_Abbr": "NC",
                "geo_level": "state",
                "geo_id": "NC",
                "county_fips_2022": None,
                "return_channel_scope": "mail_only_excl_dropbox_uocava",
                "outcome_metric": "rej_postal_late_rate",
                "race_group": "white_nh",
                "race_taxonomy_vintage": "state_voter_file_legacy",
                "estimator_method": "self_reported_exact",
                "control_for_first_time_vbm": False,
                "denominator_n": 25,
                "numerator_n": 20.0,
                "rate_est": 0.8,
                "rate_se_dual_bootstrap": 0.08,
                "rate_ci95_lo": 0.6087,
                "rate_ci95_hi": 0.9114,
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
    audit_comp = audit_k11_disparities_frame(base)
    assert audit_comp["unsuppressed_small_complement_cells"] == 1
    with pytest.raises(ValueError, match="unsuppressed_small_complement_cells"):
        validate_birdie_disparities_frame(base)


def test_high1_late_arrival_co_suppressed_with_rej_union_and_high2_county_total_slack() -> None:
    # HIGH-1: all 3 rej_* suppressed for black_nh (each has num=4 in 1..10) while
    # late_arrival_t3_t0_share would otherwise be safe (num=20 of 50). Must co-suppress
    # late_arrival_t3_t0_share and enforce 4-metric union complementarity.
    # HIGH-2: county total domestic returned = 250 + 50 + 3 (unknown) = 303; if white_nh (250)
    # and black_nh (50) were both visible, 303 - 300 = 3 in 1..10 would leak unknown!
    # Also test 2 hidden races summing to 8 (< 11) against county total.
    panel = pd.DataFrame(
        _nc_panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 200, "2024-10-01", "2024-10-15"),
                ("ACCEPTED", 30, "2024-10-01", "2024-11-03"),
                ("RETURNED AFTER DEADLINE", 20, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "BLACK OR AFRICAN AMERICAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 20, "2024-10-01", "2024-10-15"),
                ("ACCEPTED", 18, "2024-10-01", "2024-11-03"),
                ("RETURNED AFTER DEADLINE", 4, "2024-10-01", "2024-11-08"),
                ("SIGNATURE DIFFERENT", 4, "2024-10-01", "2024-10-20"),
                ("WITNESS INFO INCOMPLETE", 4, "2024-10-01", "2024-10-20"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "ASIAN",
            "NOT HISPANIC OR NOT LATINO",
            [("ACCEPTED", 3, "2024-10-01", "2024-10-15")],
        )
        + _nc_panel_rows(
            "37001",
            "OTHER",
            "NOT HISPANIC OR NOT LATINO",
            [("ACCEPTED", 4, "2024-10-01", "2024-10-15")],
        )
        + _nc_panel_rows(
            "37001",
            "UNDESIGNATED",
            "UNDESIGNATED",
            [("ACCEPTED", 2, "2024-10-01", "2024-10-15")],
        )
    )
    disp, audit = build_mail_disparities_table(nc_panel_df=panel)
    assert audit["shared_denom_within_geo_leaks"] == 0
    assert audit["shared_denom_state_county_leaks"] == 0
    assert audit["county_total_residual_slack_leaks"] == 0
    assert audit["cross_measure_ret_arr_leaks"] == 0
    # Black_nh had all 3 rej_* suppressed, so late_arrival_t3_t0_share must also be suppressed.
    blk_arr = disp[
        (disp["geo_id"] == "37001")
        & (disp["race_group"] == "black_nh")
        & (disp["outcome_metric"] == "late_arrival_t3_t0_share")
    ]
    assert blk_arr["is_k11_suppressed"].all()


def test_high3_sole_county_suppressed_suppresses_state_row() -> None:
    rows = []
    for fips, rg, den, num in (
        ("37001", "white_nh", 5, 1),
        ("37001", "black_nh", 6, 1),
    ):
        for gl, gid, cfips in (("county", fips, fips), ("state", "NC", None)):
            rows.append(
                {
                    "Year": 2024,
                    "election_type": "general",
                    "State_Abbr": "NC",
                    "geo_level": gl,
                    "geo_id": gid,
                    "county_fips_2022": cfips,
                    "return_channel_scope": "mail_only_excl_dropbox_uocava",
                    "outcome_metric": "rej_postal_late_rate",
                    "race_group": rg,
                    "race_taxonomy_vintage": "state_voter_file_legacy",
                    "estimator_method": "self_reported_exact",
                    "control_for_first_time_vbm": False,
                    "denominator_n": den,
                    "numerator_n": float(num),
                    "birdie_validation_mae_pp": float("nan"),
                    "birdie_race_free_states_status": "gated_on_tract_bg_priors",
                    "lost_votes_understatement_flag": True,
                    "source_dataset_id": "nc_test",
                }
            )
    # Give state white_nh a larger synthetic count so sole hidden county forces state masking.
    rows[1]["denominator_n"] = 100
    rows[1]["numerator_n"] = 20.0
    sup = apply_k11_disparity_suppression(pd.DataFrame(rows))
    validated, audit = validate_birdie_disparities_frame(sup)
    assert audit["single_cell_cross_county_leaks"] == 0
    assert audit["shared_denom_state_county_leaks"] == 0
    st_white = validated[
        (validated["geo_level"] == "state") & (validated["race_group"] == "white_nh")
    ]
    assert st_white["is_k11_suppressed"].all()


def test_r2_high1_county_total_numerator_and_complement_slack_enforced() -> None:
    """Planted R2-HIGH-1: county total numerator minus visible birdie numerators in 1..10."""
    # In county 37001:
    # - white_nh: 200 returned, 20 late (safe on its own)
    # - black_nh: 60 returned, 3 late (suppressed on late)
    # - asian_nh: 50 returned, 4 late (suppressed on late)
    # County total late = 20 + 3 + 4 = 27 -> 27 - 20 = 7 in 1..10!
    # Also unknown has 1 late -> 28 - 20 = 8 in 1..10!
    # County-total numerator slack MUST suppress white_nh's rej_postal_late_rate too!
    panel = pd.DataFrame(
        _nc_panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 180, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 20, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "BLACK OR AFRICAN AMERICAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 57, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 3, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "ASIAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 46, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 4, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "UNDESIGNATED",
            "UNDESIGNATED",
            [
                ("ACCEPTED", 20, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 1, "2024-10-01", "2024-11-08"),
            ],
        )
    )
    disp, audit = build_mail_disparities_table(nc_panel_df=panel)
    assert audit["county_total_residual_slack_leaks"] == 0
    w_late = disp[
        (disp["geo_id"] == "37001")
        & (disp["race_group"] == "white_nh")
        & (disp["outcome_metric"] == "rej_postal_late_rate")
    ]
    assert w_late["is_k11_suppressed"].all()


def test_r2_high2_sibling_nc_race_cross_table_differencing_blocked() -> None:
    """Planted R2-HIGH-2: birdie white_nh minus visible sibling WHITE x NOT HISPANIC = 4."""
    panel = pd.DataFrame(
        _nc_panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 180, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 20, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "WHITE",
            "UNDESIGNATED",
            [
                ("ACCEPTED", 4, "2024-10-01", "2024-10-15"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "BLACK OR AFRICAN AMERICAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 150, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 15, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "ASIAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 120, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 14, "2024-10-01", "2024-11-08"),
            ],
        )
    )
    sibling = pd.DataFrame(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "WHITE",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 200,
                "rej_postal_late": 20,
                "ballots_cured": 0,
                "rej_signature_witness_envelope": 0,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "WHITE",
                "ethnicity": "UNDESIGNATED",
                "k_suppressed": True,
                "ballots_returned": None,
                "rej_postal_late": None,
                "ballots_cured": None,
                "rej_signature_witness_envelope": None,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "BLACK OR AFRICAN AMERICAN",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 165,
                "rej_postal_late": 15,
                "ballots_cured": 0,
                "rej_signature_witness_envelope": 0,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "ASIAN",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 134,
                "rej_postal_late": 14,
                "ballots_cured": 0,
                "rej_signature_witness_envelope": 0,
            },
        ]
    )
    disp, audit = build_mail_disparities_table(nc_panel_df=panel, sibling_nc_race_df=sibling)
    assert audit["sibling_nc_race_cross_table_leaks"] == 0
    assert audit["shared_denom_within_geo_leaks"] == 0
    w_rows = disp[(disp["geo_id"] == "37001") & (disp["race_group"] == "white_nh")]
    assert w_rows["is_k11_suppressed"].all()


def test_r3_high1_three_way_funnel_birdie_nc_race_disclosure_blocked() -> None:
    """Planted R3-HIGH-1: funnel - birdie - nc_race(unknown) = 8 in 1..10 must suppress."""
    panel = pd.DataFrame(
        _nc_panel_rows(
            "37001",
            "WHITE",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 180, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 20, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "BLACK OR AFRICAN AMERICAN",
            "NOT HISPANIC OR NOT LATINO",
            [
                ("ACCEPTED", 85, "2024-10-01", "2024-10-15"),
                ("RETURNED AFTER DEADLINE", 15, "2024-10-01", "2024-11-08"),
            ],
        )
        + _nc_panel_rows(
            "37001",
            "ASIAN",
            "NOT HISPANIC OR NOT LATINO",
            [("ACCEPTED", 4, "2024-10-01", "2024-10-15")],
        )
        + _nc_panel_rows(
            "37001",
            "OTHER",
            "NOT HISPANIC OR NOT LATINO",
            [("ACCEPTED", 4, "2024-10-01", "2024-10-15")],
        )
        + _nc_panel_rows(
            "37001",
            "UNDESIGNATED",
            "UNDESIGNATED",
            [("ACCEPTED", 25, "2024-10-01", "2024-10-15")],
        )
    )
    # Without sibling unknown (25), 333 - (200+100) = 33 looks safe; with sibling unknown=25,
    # 333 - 300 - 25 = 8 in 1..10 exposes asian + other!
    sibling = pd.DataFrame(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "WHITE",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 200,
                "rej_postal_late": 20,
                "ballots_cured": 0,
                "rej_signature_witness_envelope": 0,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "BLACK OR AFRICAN AMERICAN",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 100,
                "rej_postal_late": 15,
                "ballots_cured": 0,
                "rej_signature_witness_envelope": 0,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "ASIAN",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": True,
                "ballots_returned": None,
                "rej_postal_late": None,
                "ballots_cured": None,
                "rej_signature_witness_envelope": None,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "OTHER",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": True,
                "ballots_returned": None,
                "rej_postal_late": None,
                "ballots_cured": None,
                "rej_signature_witness_envelope": None,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "UNDESIGNATED",
                "ethnicity": "UNDESIGNATED",
                "k_suppressed": False,
                "ballots_returned": 25,
                "rej_postal_late": 0,
                "ballots_cured": 0,
                "rej_signature_witness_envelope": 0,
            },
        ]
    )
    disp, audit = build_mail_disparities_table(nc_panel_df=panel, sibling_nc_race_df=sibling)
    assert audit["county_total_residual_slack_leaks"] == 0
    assert audit["sibling_nc_race_cross_table_leaks"] == 0
    # At least one of white_nh / black_nh must be suppressed so residual is not 8.
    pub_rgs = set(
        disp[(disp["geo_id"] == "37001") & (~disp["is_k11_suppressed"])]["race_group"].unique()
    )
    assert not {"white_nh", "black_nh"}.issubset(pub_rgs)


def test_r3_high2_zero_vis_multi_hidden_sibling_low_slack_blocked() -> None:
    """Planted R3-HIGH-2: vis_ret == 0 with hid_ret == 3 and ret_d == 12 (12-2=10<11) fails."""
    sib = {
        "vis_ret": 0.0,
        "hid_ret": 3,
        "vis_late": 0.0,
        "hid_late": 3,
        "vis_cured": 0.0,
        "hid_cured": 3,
        "vis_swe": 0.0,
        "hid_swe": 3,
        "vis_rej": 0.0,
        "hid_rej": 3,
        "vis_t2_t0": 0.0,
        "hid_t2_t0": 3,
        "vis_comp_late": 0.0,
        "hid_comp_late": 3,
        "has_rollover": False,
    }
    assert "ret" in sibling_bucket_leaks(
        sib=sib,
        ret_d=12.0,
        arr_d=None,
        arr_n=None,
        late_n=None,
        cured_n=None,
        sig_n=None,
        env_n=None,
        sig_suppressed=True,
        env_suppressed=True,
        late_suppressed=True,
        k_min=11,
    )
    assert "arr" in sibling_bucket_leaks(
        sib=sib,
        ret_d=None,
        arr_d=12.0,
        arr_n=None,
        late_n=None,
        cured_n=None,
        sig_n=None,
        env_n=None,
        sig_suppressed=True,
        env_suppressed=True,
        late_suppressed=True,
        k_min=11,
    )


def test_r3_high3_sibling_t2_t0_rej_total_and_neg_residual_blocked() -> None:
    """Planted R3-HIGH-3: t2_t0 day T-3 diff, ballots_rejected_total, and negative residual."""
    base_sib = {
        "vis_ret": 200.0,
        "hid_ret": 0,
        "vis_late": 20.0,
        "hid_late": 0,
        "vis_cured": 0.0,
        "hid_cured": 0,
        "vis_swe": 30.0,
        "hid_swe": 0,
        "vis_rej": 53.0,
        "hid_rej": 0,
        "vis_t2_t0": 40.0,
        "hid_t2_t0": 0,
        "vis_comp_late": 180.0,
        "hid_comp_late": 0,
        "has_rollover": False,
    }
    # (a) arr_n (44) - vis_t2_t0 (40) = 4 exposes day T-3 ballots even with hid_t2_t0 == 0.
    assert "arr" in sibling_bucket_leaks(
        sib=base_sib,
        ret_d=200.0,
        arr_d=200.0,
        arr_n=44.0,
        late_n=20.0,
        cured_n=None,
        sig_n=None,
        env_n=None,
        sig_suppressed=True,
        env_suppressed=True,
        late_suppressed=False,
        k_min=11,
    )
    # (b) (late 20 + sig 15 + env 15 = 50) vs vis_rej 53 -> diff=3 in 1..10 exposes rej_other_admin!
    assert "rej_sum" in sibling_bucket_leaks(
        sib=base_sib,
        ret_d=200.0,
        arr_d=None,
        arr_n=None,
        late_n=20.0,
        cured_n=None,
        sig_n=15.0,
        env_n=15.0,
        sig_suppressed=False,
        env_suppressed=False,
        late_suppressed=False,
        k_min=11,
    )
    # (c) Negative residual: vis_t3_t0 (44) - funnel ct t2_t0 (40) = 4 in 1..10!
    assert (
        county_metric_slack_violation(
            metric="late_arrival_t3_t0_share",
            ct={"dated_rtn": 200, "dated_valid": 200, "t3_t0": 60, "t2_t0": 40},
            vis_den=150.0,
            vis_num=44.0,
            n_hid=2,
            k_min=11,
        )
        == "num"
    )


def test_r3_low1_rollover_increments_hidden_once_in_three_way() -> None:
    """Planted R3-LOW-1: ALL_SUPPRESSED rollover adds +1 per bucket and +1 once county-wide."""
    sib_df = pd.DataFrame(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "WHITE",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "ballots_returned": 200,
                "rej_postal_late": 20,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "ASIAN",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "ballots_returned": 30,
                "rej_postal_late": 0,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "OTHER",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "ballots_returned": 25,
                "rej_postal_late": 0,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "ALL_SUPPRESSED",
                "ethnicity": "ALL_SUPPRESSED",
                "ballots_returned": None,
                "rej_postal_late": None,
            },
        ]
    )
    summary = summarize_sibling_nc_race(sib_df)
    assert summary[(2024, "37001", "white_nh")]["hid_ret"] == 1
    assert summary[(2024, "37001", "white_nh")]["has_rollover"] is True
    # Outside white_nh, asian_nh and aian_other_nh are both visible (0 named hidden),
    # so county-wide rollover contributes exactly +1 (NOT +2).
    outside = county_three_way_outside_totals(
        year=2024,
        county_fips="37001",
        visible_birdie_rgs={"white_nh"},
        sibling_nc_race=summary,
    )
    assert outside["hid_ret"] == 1
    assert outside["vis_ret"] == 55.0
