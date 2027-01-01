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
        "geo_level": "county",
        "geo_id": "37001",
        "county_fips_2022": "37001",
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
