"""The catalog must check the exact disparity file it will carry forward, even if unchanged."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from publish_gates import check_mail_disparities


def disparity_bytes(groups: list[str]) -> bytes:
    out = pa.BufferOutputStream()
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "geo_id": "37001",
                    "Year": 2024,
                    "race_group": group,
                    "outcome_metric": "cure_completion_rate",
                    "is_k11_suppressed": True,
                }
                for group in groups
            ]
        ),
        out,
    )
    return out.getvalue().to_pybytes()


def test_existing_single_race_blocks_release_until_checked_replacement(tmp_path: Path):
    name = "mail_lifecycle_birdie_disparities_k11"
    old = disparity_bytes(["A"])
    member = {"remote_key": "live", "sha256": sha256(old).hexdigest()}
    table = {"contract_object": name, "members": [member]}
    with pytest.raises(SystemExit, match="single_group_stratum_disclosure"):
        check_mail_disparities([table], {}, {"live": old}.__getitem__)

    # The verified rollback manifest carries the alias without a contract object.
    prior = {"table_name": "mail-lifecycle-birdie-disparities-k11", "members": [member]}
    with pytest.raises(SystemExit, match="single_group_stratum_disclosure"):
        check_mail_disparities([prior], {}, {"live": old}.__getitem__)

    replacement = tmp_path / f"{name}.parquet"
    safe = disparity_bytes(["A", "B"])
    replacement.write_bytes(safe)
    member.update(remote_key="new", sha256=sha256(safe).hexdigest())
    check_mail_disparities([table], {"new": replacement}, {}.__getitem__)
    replacement.write_bytes(old)
    with pytest.raises(SystemExit, match="digest"):
        check_mail_disparities([table], {"new": replacement}, {}.__getitem__)


def test_publish_stops_before_writing_anything_for_unsafe_carried_file(tmp_path: Path):
    import json

    from test_publish_cas import stage_release

    import publish
    from publish_catalog import ASSEMBLY

    store, built, inputs = stage_release(tmp_path)
    origin = store.online  # the fixture's local filesystem
    release_id = json.loads(origin.get_bytes(publish.POINTER))["release_id"]
    manifest, catalog = publish.release(origin, release_id)
    name = "mail_lifecycle_birdie_disparities_k11"
    alias = name.replace("_", "-")
    raw = disparity_bytes(["A"])
    key = f"data/external/{name}.parquet"
    origin.put_bytes(key, raw)
    member = {
        "remote_key": key,
        "sha256": sha256(raw).hexdigest(),
        "size": len(raw),
        "url": f"{publish.SITE}/{key}",
        "rows": 1,
    }
    manifest["logical_tables"].append(
        {"table_name": alias, "members": [member], "partition_keys": []}
    )
    catalog["datasets"].append(
        catalog["datasets"][0]
        | {
            "alias": alias,
            "id": f"urn:ddk:dataset:{alias}",
            "definition": {"object": name, "contractId": f"urn:test:{alias}", "version": "1.0.0"},
        }
    )
    catalog["extensions"][ASSEMBLY]["datasetDefinitions"][alias] = {"name": name, "properties": []}
    prefix = f"{publish.RELEASES}/{release_id}/catalog"
    origin.put_bytes(f"{prefix}/catalog.ddk.json", json.dumps(catalog).encode())
    origin.put_bytes(f"{prefix}/release.manifest.json", json.dumps(manifest).encode())

    with pytest.raises(SystemExit, match="single_group_stratum_disclosure"):
        publish.publish_copies(store, built, tmp_path / "out", [], {}, inputs=inputs)
    assert not list(store.root.iterdir())


def _table_bytes(rows: list[dict]) -> bytes:
    out = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pylist(rows), out)
    return out.getvalue().to_pybytes()


def _disp_row(**overrides: object) -> dict:
    base = {
        "Year": 2024,
        "election_type": "general",
        "State_Abbr": "NC",
        "geo_level": "county",
        "geo_id": "37001",
        "return_channel_scope": "mail_only_excl_dropbox_uocava",
        "outcome_metric": "rej_postal_late_rate",
        "race_group": "white_nh",
        "estimator_method": "self_reported_exact",
        "denominator_n": 100,
        "numerator_n": 15.0,
        "rate_est": 0.15,
        "is_k11_suppressed": False,
    }
    return base | overrides


def _check_bytes(raw: bytes, tmp_path: Path | None = None) -> None:
    name = "mail_lifecycle_birdie_disparities_k11"
    member = {"remote_key": "k", "sha256": sha256(raw).hexdigest()}
    table = {"contract_object": name, "members": [member]}
    if tmp_path is None:
        check_mail_disparities([table], {}, {"k": raw}.__getitem__)
    else:
        p = tmp_path / f"{name}.parquet"
        p.write_bytes(raw)
        check_mail_disparities([table], {"k": p}, {}.__getitem__)


@pytest.mark.parametrize("carried", [True, False])
def test_publish_gates_rejects_all_four_disparity_attack_patterns(
    tmp_path: Path, carried: bool
) -> None:
    target = None if carried else tmp_path

    # 1. Directly visible 1..10 numerator.
    raw_num = _table_bytes([_disp_row(numerator_n=4.0, rate_est=0.04)])
    with pytest.raises(SystemExit, match="disparity_small_numerator_below_k11"):
        _check_bytes(raw_num, target)

    # 2. Directly visible 1..10 binary complement (denom - num = 5).
    raw_comp = _table_bytes([_disp_row(denominator_n=25, numerator_n=20.0, rate_est=0.8)])
    with pytest.raises(SystemExit, match="disparity_small_complement_below_k11"):
        _check_bytes(raw_comp, target)

    # 3. Non-null protected value on is_k11_suppressed=True row.
    raw_sup = _table_bytes(
        [
            _disp_row(
                race_group="a",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=0.1,
            ),
            _disp_row(
                race_group="b",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
        ]
    )
    with pytest.raises(SystemExit, match="disparity_suppressed_non_null_value"):
        _check_bytes(raw_sup, target)

    # 4a. Shared-denominator cross-outcome union recovery (state-vs-county 1..10 residual).
    raw_shared_sc = _table_bytes(
        [
            # County 37001 hidden across all 3 shared rejection outcomes (true denom = 5).
            _disp_row(
                geo_id="37001",
                race_group="black_nh",
                outcome_metric="rej_postal_late_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            _disp_row(
                geo_id="37001",
                race_group="black_nh",
                outcome_metric="rej_signature_mismatch_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            _disp_row(
                geo_id="37001",
                race_group="black_nh",
                outcome_metric="rej_objective_envelope_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            # County 37001 second hidden race so within-geo single-group check passes.
            _disp_row(
                geo_id="37001",
                race_group="asian_nh",
                outcome_metric="rej_postal_late_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            _disp_row(
                geo_id="37001",
                race_group="asian_nh",
                outcome_metric="rej_signature_mismatch_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            _disp_row(
                geo_id="37001",
                race_group="asian_nh",
                outcome_metric="rej_objective_envelope_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            # County 37003 suppressed on late, visible on sig -> exposes denom=40!
            _disp_row(
                geo_id="37003",
                race_group="black_nh",
                outcome_metric="rej_postal_late_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            _disp_row(
                geo_id="37003",
                race_group="black_nh",
                outcome_metric="rej_signature_mismatch_rate",
                is_k11_suppressed=False,
                denominator_n=40,
                numerator_n=0.0,
                rate_est=0.0,
            ),
            _disp_row(
                geo_id="37003",
                race_group="asian_nh",
                outcome_metric="rej_postal_late_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            _disp_row(
                geo_id="37003",
                race_group="asian_nh",
                outcome_metric="rej_signature_mismatch_rate",
                is_k11_suppressed=False,
                denominator_n=50,
                numerator_n=0.0,
                rate_est=0.0,
            ),
            # State total visible on sig -> 45 - 40 = 5 recovers county 37001!
            _disp_row(
                geo_level="state",
                geo_id="NC",
                race_group="black_nh",
                outcome_metric="rej_signature_mismatch_rate",
                is_k11_suppressed=False,
                denominator_n=45,
                numerator_n=0.0,
                rate_est=0.0,
            ),
        ]
    )
    with pytest.raises(SystemExit, match="shared_denominator_state_county_disclosure"):
        _check_bytes(raw_shared_sc, target)

    # 4b. Cross-measure 1..10 difference (returned vs arrival-date base differs by 3).
    raw_cross = _table_bytes(
        [
            _disp_row(
                geo_level="state",
                geo_id="NC",
                outcome_metric="rej_postal_late_rate",
                denominator_n=100,
                numerator_n=15.0,
                rate_est=0.15,
            ),
            _disp_row(
                geo_level="state",
                geo_id="NC",
                outcome_metric="late_arrival_t3_t0_share",
                denominator_n=97,
                numerator_n=25.0,
                rate_est=0.257732,
            ),
        ]
    )
    with pytest.raises(SystemExit, match="cross_measure_difference_below_k11"):
        _check_bytes(raw_cross, target)

    # Clean control passes on both carried-forward and replacement paths.
    raw_clean = _table_bytes(
        [
            _disp_row(
                geo_level="state",
                geo_id="NC",
                outcome_metric="rej_postal_late_rate",
                denominator_n=100,
                numerator_n=15.0,
                rate_est=0.15,
            ),
            _disp_row(
                geo_level="state",
                geo_id="NC",
                outcome_metric="late_arrival_t3_t0_share",
                denominator_n=100,
                numerator_n=25.0,
                rate_est=0.25,
            ),
        ]
    )
    _check_bytes(raw_clean, target)


def test_publish_gates_high3_white_ref_opaque_reason_zero_reveal_and_other_k11_tables(
    tmp_path: Path,
) -> None:
    # 1. Suppressed white_nh with non-null sibling disparity_vs_white_pp MUST fail.
    raw_white_leak = _table_bytes(
        [
            _disp_row(
                race_group="white_nh",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
                disparity_vs_white_pp=None,
            ),
            _disp_row(
                race_group="asian_nh",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
                disparity_vs_white_pp=None,
            ),
            _disp_row(
                race_group="black_nh",
                is_k11_suppressed=False,
                denominator_n=100,
                numerator_n=20.0,
                rate_est=0.2,
                disparity_vs_white_pp=5.0,
            ),
        ]
    )
    with pytest.raises(SystemExit, match="disparity_suppressed_white_reference_leak"):
        _check_bytes(raw_white_leak)

    # 2. Non-opaque suppression_reason on suppressed row MUST fail.
    raw_non_opaque = _table_bytes(
        [
            _disp_row(
                race_group="a",
                is_k11_suppressed=True,
                suppression_reason="primary_small_cell",
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            _disp_row(
                race_group="b",
                is_k11_suppressed=True,
                suppression_reason="k11_suppressed",
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
        ]
    )
    with pytest.raises(SystemExit, match="disparity_non_opaque_suppression_reason"):
        _check_bytes(raw_non_opaque)

    # 3. Zero-reveal cure_d - cure_n - env_n == 0 while rej_signature_mismatch_rate is suppressed.
    raw_zero_reveal = _table_bytes(
        [
            _disp_row(
                geo_level="state",
                geo_id="NC",
                race_group="white_nh",
                outcome_metric="cure_completion_rate",
                denominator_n=30,
                numerator_n=15.0,
                rate_est=0.5,
            ),
            _disp_row(
                geo_level="state",
                geo_id="NC",
                race_group="white_nh",
                outcome_metric="rej_objective_envelope_rate",
                denominator_n=200,
                numerator_n=15.0,
                rate_est=0.075,
            ),
            _disp_row(
                geo_level="state",
                geo_id="NC",
                race_group="white_nh",
                outcome_metric="rej_signature_mismatch_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
            _disp_row(
                geo_level="state",
                geo_id="NC",
                race_group="black_nh",
                outcome_metric="rej_objective_envelope_rate",
                denominator_n=180,
                numerator_n=15.0,
                rate_est=0.083333,
            ),
            _disp_row(
                geo_level="state",
                geo_id="NC",
                race_group="black_nh",
                outcome_metric="rej_signature_mismatch_rate",
                is_k11_suppressed=True,
                denominator_n=None,
                numerator_n=None,
                rate_est=None,
            ),
        ]
    )
    with pytest.raises(SystemExit, match="cross_measure_difference_below_k11"):
        _check_bytes(raw_zero_reveal)

    # 4. nc_mail_arrival_county_race_k11 and sentinel_voter_churn_k11 are also gated.
    bad_nc_race = _table_bytes(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "race": "WHITE",
                "ethnicity": "NOT HISPANIC",
                "k_suppressed": True,
                "ballots_sent": None,
            }
        ]
    )
    nc_member = {"remote_key": "nc", "sha256": sha256(bad_nc_race).hexdigest()}
    with pytest.raises(SystemExit, match="single_group_stratum_disclosure"):
        check_mail_disparities(
            [{"contract_object": "nc_mail_arrival_county_race_k11", "members": [nc_member]}],
            {},
            {"nc": bad_nc_race}.__getitem__,
        )

    bad_churn = _table_bytes(
        [
            {
                "county_fips_2022": "37001",
                "State_Abbr": "NC",
                "stratum_id": "s1",
                "demographic_group": "A",
                "is_suppressed": True,
                "voters": None,
            }
        ]
    )
    churn_member = {"remote_key": "ch", "sha256": sha256(bad_churn).hexdigest()}
    with pytest.raises(SystemExit, match="single_group_stratum_disclosure"):
        check_mail_disparities(
            [{"table_name": "sentinel-voter-churn-k11", "members": [churn_member]}],
            {},
            {"ch": bad_churn}.__getitem__,
        )

    # 5. R2-HIGH-2: cross-table differencing between birdie and nc_mail_arrival_county_race_k11
    #    (birdie white_nh=204 minus visible sibling WHITE/NOT_HISPANIC=200 leaks hidden 4).
    birdie_pair = _table_bytes(
        [
            _disp_row(
                geo_id="37001",
                race_group="white_nh",
                outcome_metric="rej_postal_late_rate",
                denominator_n=204,
                numerator_n=20.0,
                rate_est=0.098039,
            )
        ]
    )
    sibling_pair = _table_bytes(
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
                "race": "ASIAN",
                "ethnicity": "UNDESIGNATED",
                "k_suppressed": True,
                "ballots_returned": None,
                "rej_postal_late": None,
                "ballots_cured": None,
                "rej_signature_witness_envelope": None,
            },
        ]
    )
    with pytest.raises(SystemExit, match="birdie_sibling_nc_race_disclosure"):
        check_mail_disparities(
            [
                {
                    "contract_object": "mail_lifecycle_birdie_disparities_k11",
                    "members": [{"remote_key": "b", "sha256": sha256(birdie_pair).hexdigest()}],
                },
                {
                    "contract_object": "nc_mail_arrival_county_race_k11",
                    "members": [{"remote_key": "s", "sha256": sha256(sibling_pair).hexdigest()}],
                },
            ],
            {},
            {"b": birdie_pair, "s": sibling_pair}.__getitem__,
        )
