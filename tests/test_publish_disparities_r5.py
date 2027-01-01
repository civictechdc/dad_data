"""Planted R5 privacy gate regression tests for >=11 companion reconstruction & funnel naming."""

from __future__ import annotations

from hashlib import sha256
import io

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from publish_gates import check_mail_disparities


def _parquet_bytes(rows: list[dict[str, object]]) -> bytes:
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), buf)
    return buf.getvalue()


def _disp_row(
    *,
    race_group: str,
    outcome_metric: str,
    geo_level: str = "county",
    geo_id: str = "37001",
    is_k11_suppressed: bool = False,
    denominator_n: int | None = 197,
    numerator_n: float | None = 12.0,
) -> dict[str, object]:
    rate = (
        (numerator_n / denominator_n)
        if (not is_k11_suppressed and denominator_n and numerator_n is not None)
        else None
    )
    return {
        "Year": 2024,
        "election_type": "general",
        "State_Abbr": "NC",
        "geo_level": geo_level,
        "geo_id": geo_id,
        "county_fips_2022": geo_id if geo_level == "county" else None,
        "return_channel_scope": "mail_only_excl_dropbox_uocava",
        "outcome_metric": outcome_metric,
        "race_group": race_group,
        "race_taxonomy_vintage": "state_voter_file_legacy",
        "estimator_method": "self_reported_exact",
        "control_for_first_time_vbm": False,
        "denominator_n": denominator_n,
        "numerator_n": numerator_n,
        "rate_est": rate,
        "rate_se_dual_bootstrap": 0.01 if not is_k11_suppressed else None,
        "rate_ci95_lo": 0.01 if not is_k11_suppressed else None,
        "rate_ci95_hi": 0.5 if not is_k11_suppressed else None,
        "disparity_vs_white_pp": None,
        "disparity_ci95_lo_pp": None,
        "disparity_ci95_hi_pp": None,
        "is_k11_suppressed": is_k11_suppressed,
        "suppression_reason": "k11_suppressed" if is_k11_suppressed else "none",
        "birdie_validation_mae_pp": None,
        "birdie_race_free_states_status": "gated_on_tract_bg_priors",
        "lost_votes_understatement_flag": True,
        "source_dataset_id": "nc_test",
    }


def _check_manifest(entries: list[tuple[dict[str, object], str, bytes]]) -> None:
    tables = [
        {**meta, "members": [{"remote_key": rk, "sha256": sha256(blob).hexdigest()}]}
        for meta, rk, blob in entries
    ]
    blobs = {rk: blob for _, rk, blob in entries}
    check_mail_disparities(tables, {}, blobs.__getitem__)


def test_r5_high1_gate_rejects_cure_plus_sig_reconstructing_ge11_suppressed_env() -> None:
    """R5-HIGH-1: cure (47, 20) + sig (12) reconstructs suppressed env=15 (>=11) -> FAIL."""
    birdie = _parquet_bytes(
        [
            # white_nh: complementary-suppressed env=15, visible sig=12 + cure(47, 20) -> leaks 15!
            _disp_row(
                race_group="white_nh",
                outcome_metric="cure_completion_rate",
                denominator_n=47,
                numerator_n=20.0,
            ),
            _disp_row(
                race_group="white_nh",
                outcome_metric="rej_signature_mismatch_rate",
                denominator_n=197,
                numerator_n=12.0,
            ),
            _disp_row(
                race_group="white_nh",
                outcome_metric="rej_objective_envelope_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
            ),
            # black_nh: primary-suppressed env=3, visible sig=14
            _disp_row(
                race_group="black_nh",
                outcome_metric="rej_signature_mismatch_rate",
                denominator_n=152,
                numerator_n=14.0,
            ),
            _disp_row(
                race_group="black_nh",
                outcome_metric="rej_objective_envelope_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
            ),
        ]
    )
    with pytest.raises(SystemExit, match="cross_measure_difference_below_k11"):
        _check_manifest(
            [({"contract_object": "mail_lifecycle_birdie_disparities_k11"}, "b", birdie)]
        )


def test_r5_high1_gate_rejects_nc_race_swe_minus_sig_reconstructing_ge11_suppressed_env() -> None:
    """R5-HIGH-1: nc_race.swe (27, hid_swe=0) - sig (12) reconstructs suppressed env=15 -> FAIL."""
    birdie = _parquet_bytes(
        [
            _disp_row(
                race_group="white_nh",
                outcome_metric="rej_signature_mismatch_rate",
                denominator_n=197,
                numerator_n=12.0,
            ),
            _disp_row(
                race_group="white_nh",
                outcome_metric="rej_objective_envelope_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
            ),
            _disp_row(
                race_group="black_nh",
                outcome_metric="rej_signature_mismatch_rate",
                denominator_n=152,
                numerator_n=14.0,
            ),
            _disp_row(
                race_group="black_nh",
                outcome_metric="rej_objective_envelope_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
            ),
        ]
    )
    nc_race = _parquet_bytes(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "WHITE",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 197,
                "rej_signature_witness_envelope": 27,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "BLACK OR AFRICAN AMERICAN",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 152,
                "rej_signature_witness_envelope": 17,
            },
        ]
    )
    with pytest.raises(SystemExit, match="birdie_sibling_nc_race_disclosure"):
        _check_manifest(
            [
                ({"contract_object": "mail_lifecycle_birdie_disparities_k11"}, "b", birdie),
                ({"contract_object": "nc_mail_arrival_county_race_k11"}, "s", nc_race),
            ]
        )


def test_r5_low1_publish_gates_matches_underscore_funnel_table_name() -> None:
    """R5-LOW-1: table_name='mail_lifecycle_funnel_7state' (underscore) is matched and gated."""
    birdie = _parquet_bytes(
        [
            _disp_row(
                race_group="white_nh",
                outcome_metric="cure_completion_rate",
                denominator_n=30,
                numerator_n=15.0,
            )
        ]
    )
    funnel = _parquet_bytes(
        [
            {
                "Year": 2024,
                "State_Abbr": "NC",
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "stage_4_returned": 300,
                "rej_signature_mismatch": 11,
                "rej_envelope_objective": 12,
                "rej_signature_missing": 0,
            }
        ]
    )
    with pytest.raises(SystemExit, match="birdie_funnel_county_total_disclosure"):
        _check_manifest(
            [
                ({"table_name": "mail_lifecycle_birdie_disparities_k11"}, "b", birdie),
                ({"table_name": "mail_lifecycle_funnel_7state"}, "f", funnel),
            ]
        )


def test_r6_high1_gate_rejects_zero_vis_cure_placeholder_rows() -> None:
    """R6-HIGH-1: 5 suppressed cure rows with funnel stage_8=0 & stage_6a=14 (14-4=10<11) FAIL."""
    birdie = _parquet_bytes(
        [
            _disp_row(
                race_group=rg,
                outcome_metric="cure_completion_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
            )
            for rg in ("white_nh", "black_nh", "asian_nh", "aian_other_nh", "hispanic")
        ]
    )
    funnel = _parquet_bytes(
        [
            {
                "Year": 2024,
                "State_Abbr": "NC",
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "stage_4_returned": 200,
                "stage_6a_cured_accepted": 14,
                "stage_8_rejected_total": 0,
            }
        ]
    )
    with pytest.raises(SystemExit, match="birdie_funnel_county_total_disclosure"):
        _check_manifest(
            [
                ({"contract_object": "mail_lifecycle_birdie_disparities_k11"}, "b", birdie),
                ({"contract_object": "mail_lifecycle_funnel_7state"}, "f", funnel),
            ]
        )


def test_r6_high2_k11_strata_rejects_state_vs_county_eff_swe_residual_slack() -> None:
    """R6-HIGH-2: state eff_swe=50, cty A sig+env=24, cty B cure_d-cure_n=20, 2 hidden -> rem=6."""
    # Each metric individually has >=2 hidden counties and large per-metric slack,
    # ONLY the combined effective SWE (sig+env on 37001 + cure on 37003) leaves rem=6!
    rows: list[dict[str, object]] = [
        # State row: sig=25, env=25 (eff_swe=50), cure suppressed
        _disp_row(
            geo_level="state",
            geo_id="NC",
            race_group="white_nh",
            outcome_metric="rej_signature_mismatch_rate",
            denominator_n=1000,
            numerator_n=25.0,
        ),
        _disp_row(
            geo_level="state",
            geo_id="NC",
            race_group="white_nh",
            outcome_metric="rej_objective_envelope_rate",
            denominator_n=1000,
            numerator_n=25.0,
        ),
        # County A (37001): sig=12, env=12 -> eff_swe=24 (per-metric rem: sig=13, env=13 across 3 hid)
        _disp_row(
            geo_id="37001",
            race_group="white_nh",
            outcome_metric="rej_signature_mismatch_rate",
            denominator_n=300,
            numerator_n=12.0,
        ),
        _disp_row(
            geo_id="37001",
            race_group="white_nh",
            outcome_metric="rej_objective_envelope_rate",
            denominator_n=300,
            numerator_n=12.0,
        ),
        # County B (37003): sig/env suppressed, cure_d=35, cure_n=15 -> eff_swe=20!
        # Plus a visible rej_postal_late_rate so HIGH-1 all-rej-suppressed rule doesn't fire.
        _disp_row(
            geo_id="37003",
            race_group="white_nh",
            outcome_metric="rej_postal_late_rate",
            denominator_n=300,
            numerator_n=20.0,
        ),
        _disp_row(
            geo_id="37003",
            race_group="white_nh",
            outcome_metric="rej_signature_mismatch_rate",
            is_k11_suppressed=True,
            denominator_n=None,
            numerator_n=None,
        ),
        _disp_row(
            geo_id="37003",
            race_group="white_nh",
            outcome_metric="rej_objective_envelope_rate",
            is_k11_suppressed=True,
            denominator_n=None,
            numerator_n=None,
        ),
        _disp_row(
            geo_id="37003",
            race_group="white_nh",
            outcome_metric="cure_completion_rate",
            denominator_n=35,
            numerator_n=15.0,
        ),
    ]
    # Counties C (37005) & D (37007): sig/env suppressed (2 hidden counties, eff_swe rem = 50-44 = 6!)
    # Add black_nh companions so within-county single-group suppression passes.
    for c_id in ("37005", "37007"):
        for m in ("rej_signature_mismatch_rate", "rej_objective_envelope_rate"):
            rows.append(
                _disp_row(
                    geo_id=c_id,
                    race_group="white_nh",
                    outcome_metric=m,
                    is_k11_suppressed=True,
                    denominator_n=None,
                    numerator_n=None,
                )
            )
    # Add black_nh companions so within-county single-group & 4-metric-union checks pass.
    rows.append(
        _disp_row(
            geo_id="37003",
            race_group="black_nh",
            outcome_metric="rej_postal_late_rate",
            denominator_n=200,
            numerator_n=15.0,
        )
    )
    for c_id in ("37003", "37005", "37007"):
        for m in ("rej_signature_mismatch_rate", "rej_objective_envelope_rate"):
            rows.append(
                _disp_row(
                    geo_id=c_id,
                    race_group="black_nh",
                    outcome_metric=m,
                    is_k11_suppressed=True,
                    denominator_n=None,
                    numerator_n=None,
                )
            )
    birdie = _parquet_bytes(rows)
    with pytest.raises(
        SystemExit, match="state_county_margin_disclosure.*unsafe_state_eff_swe_strata"
    ):
        _check_manifest(
            [({"contract_object": "mail_lifecycle_birdie_disparities_k11"}, "b", birdie)]
        )


def test_r6_med1_gate_rejects_ballots_rejected_total_ge11_companion() -> None:
    """R6-MED-1: hid_rej=0 with late=20 + sig=12 visible & env=15 suppressed -> FAIL."""
    birdie = _parquet_bytes(
        [
            _disp_row(
                race_group="white_nh",
                outcome_metric="rej_postal_late_rate",
                denominator_n=250,
                numerator_n=20.0,
            ),
            _disp_row(
                race_group="white_nh",
                outcome_metric="rej_signature_mismatch_rate",
                denominator_n=250,
                numerator_n=12.0,
            ),
            _disp_row(
                race_group="white_nh",
                outcome_metric="rej_objective_envelope_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
            ),
            _disp_row(
                race_group="black_nh",
                outcome_metric="rej_postal_late_rate",
                denominator_n=200,
                numerator_n=18.0,
            ),
            _disp_row(
                race_group="black_nh",
                outcome_metric="rej_signature_mismatch_rate",
                denominator_n=200,
                numerator_n=14.0,
            ),
            _disp_row(
                race_group="black_nh",
                outcome_metric="rej_objective_envelope_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
            ),
        ]
    )
    # swe is NULL (hid_swe=1) so ONLY ballots_rejected_total (hid_rej=0, vis_rej=47) exposes env=15!
    nc_race = _parquet_bytes(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "WHITE",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 250,
                "rej_postal_late": 20,
                "rej_signature_witness_envelope": None,
                "ballots_rejected_total": 47,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "BLACK OR AFRICAN AMERICAN",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "k_suppressed": False,
                "ballots_returned": 200,
                "rej_postal_late": 18,
                "rej_signature_witness_envelope": None,
                "ballots_rejected_total": 35,
            },
        ]
    )
    with pytest.raises(SystemExit, match="birdie_sibling_nc_race_disclosure"):
        _check_manifest(
            [
                ({"contract_object": "mail_lifecycle_birdie_disparities_k11"}, "b", birdie),
                ({"contract_object": "nc_mail_arrival_county_race_k11"}, "s", nc_race),
            ]
        )
