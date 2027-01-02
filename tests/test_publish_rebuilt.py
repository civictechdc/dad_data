"""Regression tests for rebuilt source tables (`catalog.json["rebuilt"]`)."""

from __future__ import annotations

from copy import deepcopy
from functools import partial
from hashlib import sha256
import json
from pathlib import Path

from ddk.catalog_access import CatalogError
from ddk.platform import LocalFilesystemStorageAdapter
from ddk.publication import ExpectedPointer, RemoteDestination, build_external_generation_bundle
import pytest
from test_publish_cas import stage_release, table_bytes

import answers
from catalog_links import columns_of, link
import publish


def _law_elections_bytes(*, version: str = "base") -> bytes:
    row = {
        "Year": 2024,
        "State_Abbr": "OH",
        "state_name": "Ohio",
        "election": "2024 General",
        "election_date": "2024-11-05",
        "options_offered": 10,
        "temporary_rules": None,
        "mail_eligibility": "no_excuse",
        "mail_automatic": "none",
        "mail_receipt_deadline": "postmark_grace",
        "mail_receipt_deadline_days": 4,
        "drop_boxes": "permitted",
        "ballot_return_assistance": "family_only",
        "voter_identification": "strict_photo",
        "student_id": "no",
        "early_voting": "available",
        "early_voting_days": 28,
        "same_day_registration": "no",
        "automatic_registration": "no",
        "online_registration": "yes",
        "felony_restoration": "upon_release",
        "no_dpoc": "yes",
        "mail_cure": "notice_and_cure",
        "mail_cure_days": 4,
        "no_witness": "yes",
        "permanent_mail_list": "none",
    }
    return table_bytes("law_in_force_elections", row, version=version)


def _law_master_panel_bytes(*, version: str = "base") -> bytes:
    row = {
        "State_Abbr": "OH",
        "Year": 2024,
        "election": "2024 General",
        "election_date": "2024-11-05",
        "effective_date": "2024-01-01",
        "end_date": None,
        "ends_kind": None,
        "source_type": "statute",
        "has_tpm_election_row": True,
        "has_covi_baseline_row": True,
        "has_covi_covid_snapshot": False,
        "has_verified_voting_row": True,
        "tpm_options_offered": 10,
        "tpm_temporary_rules": None,
        "tpm_mail_eligibility": "no_excuse",
        "tpm_mail_automatic": "none",
        "tpm_mail_receipt_deadline": "postmark_grace",
        "tpm_mail_receipt_deadline_days": 4,
        "tpm_drop_boxes": "permitted",
        "tpm_ballot_return_assistance": "family_only",
        "tpm_voter_identification": "strict_photo",
        "tpm_student_id": "no",
        "tpm_early_voting": "available",
        "tpm_early_voting_days": 28,
        "tpm_same_day_registration": "no",
        "tpm_automatic_registration": "no",
        "tpm_online_registration": "yes",
        "tpm_felony_restoration": "upon_release",
        "tpm_no_dpoc": "yes",
        "tpm_mail_cure": "notice_and_cure",
        "tpm_mail_cure_days": 4,
        "tpm_no_witness": "yes",
        "tpm_permanent_mail_list": "none",
        "tpm_ctx_mail_processing": None,
        "tpm_ctx_mail_checks": None,
        "tpm_ctx_state_vra": None,
        "tpm_ctx_eric_member": "yes",
        "tpm_ctx_line_warming": None,
        "tpm_ctx_removal_trigger": None,
        "covi_absentee_excuse_req": 0.0,
        "covi_no_all_mail_voting": 1.0,
        "covi_no_same_day_reg": 1.0,
        "covi_no_online_registration": 0.0,
        "covi_no_automatic_reg": 1.0,
        "covi_no_early_vote": 0.0,
        "covi_early_voting_days": 28.0,
        "covi_no_permanent_absentee": 1.0,
        "covi_voter_identification_tier": "strict_photo",
        "covi_covid_absentee_excuse_req": None,
        "covi_covid_no_early_vote": None,
        "covi_covid_early_voting_days": None,
        "covi_covid_changed_flag": False,
        "tpm_covi_compared_rules_count": 8,
        "tpm_covi_agreed_rules_count": 8,
        "tpm_covi_disagreement_count": 0,
        "tpm_covi_disagreement_rules": None,
        "vv_audit_statute_required_flag": True,
        "vv_rla_authorized_or_required_flag": False,
        "vv_recount_automatic_close_margin_flag": True,
        "vv_recount_candidate_initiated_flag": True,
        "vv_recount_voter_initiated_flag": False,
        "active_judicial_override_count": 0,
        "active_court_stay_count": 0,
        "active_temporary_rule_count": 0,
        "pre_election_judicial_events_count": 0,
        "pre_election_dd_cases_count": 0,
        "pre_election_dd_emergency_count": 0,
        "pre_election_he2020_cases_count": None,
        "pre_election_fjc_nos441_cases_count": 0,
        "pre_election_purcell_cases_count": 0,
        "pre_election_scotus_shadow_orders_count": 0,
        "pre_election_courtlistener_purcell_cites_count": 0,
        "post_election_90d_dd_cases_count": 0,
        "post_election_90d_he2020_cases_count": None,
        "post_election_90d_fjc_nos441_cases_count": 0,
        "post_election_90d_scotus_shadow_orders_count": 0,
        "data_license": "CC BY 4.0",
    }
    return table_bytes("law_in_force_master_panel", row, version=version)


def _law_events_bytes(*, version: str = "base") -> bytes:
    row = {
        "event_id": "oh-db-2024",
        "State_Abbr": "OH",
        "policy": "drop_boxes",
        "value": "permitted",
        "days": None,
        "effective_date": "2024-01-01",
        "effective_precision": "exact",
        "end_date": None,
        "ends_kind": None,
        "is_temporary": False,
        "is_judicial_override": False,
        "source_type": "statute",
        "citation_raw": "ORC 3509.05",
        "source_url": "https://codes.ohio.gov/ohio-revised-code/section-3509.05",
        "enacted_date": "2023-01-06",
        "first_election": "2024-general",
        "supersedes_event_id": None,
        "direction": "neutral",
        "locations": None,
        "notes": "Baseline drop box rule.",
        "source_name": "HB 458",
    }
    return table_bytes("law_in_force_events", row, version=version)


def _descriptor_for_law_relationship(
    root: Path,
) -> tuple[dict, LocalFilesystemStorageAdapter, Path]:
    storage = LocalFilesystemStorageAdapter(root / "origin")
    pointer = json.dumps(
        {
            "release_id": "a" * 64,
            "federation": {"url": "https://public.example/federation/current.json"},
        }
    ).encode()
    storage.put_bytes(publish.POINTER, pointer)

    panel_bytes = _law_master_panel_bytes()
    panel_sha = sha256(panel_bytes).hexdigest()
    panel_key = f"data/objects/{panel_sha}/law_in_force_master_panel.parquet"
    storage.put_bytes(panel_key, panel_bytes)

    old_elections_bytes = _law_elections_bytes(version="old")
    old_elections_sha = sha256(old_elections_bytes).hexdigest()
    old_elections_key = f"data/objects/{old_elections_sha}/law_in_force_elections.parquet"
    storage.put_bytes(old_elections_key, old_elections_bytes)

    panel_contract = publish.public_contract("law_in_force_master_panel")
    elections_contract = publish.public_contract("law_in_force_elections")

    descriptor = {
        "dataset": "test",
        "catalog_id": "urn:ddk:catalog:test",
        "project_id": "urn:ddk:project:test",
        "version": "1.0.0",
        "audience": "public",
        "base_url": publish.SITE,
        "tables": [
            {
                "table_name": "law-in-force-master-panel",
                "catalog_id": "urn:ddk:dataset:law-in-force-master-panel",
                "contract": panel_contract,
                "contract_object": "law_in_force_master_panel",
                "title": panel_contract["name"],
                "description": panel_contract["description"]["purpose"],
                "role": "derived",
                "origin": "rule",
                "layer": "answers",
                "row_meaning": panel_contract["schema"][0]["dataGranularityDescription"],
                "partition_keys": [],
                "members": [
                    {
                        "remote_key": panel_key,
                        "url": f"{publish.SITE}/{panel_key}",
                        "sha256": panel_sha,
                        "size": len(panel_bytes),
                        "rows": 1,
                    }
                ],
            },
            {
                "table_name": "law-in-force-elections",
                "catalog_id": "urn:ddk:dataset:law-in-force-elections",
                "contract": elections_contract,
                "contract_object": "law_in_force_elections",
                "title": elections_contract["name"],
                "description": elections_contract["description"]["purpose"],
                "role": "source_record",
                "origin": "publisher",
                "layer": "source",
                "row_meaning": elections_contract["schema"][0]["dataGranularityDescription"],
                "partition_keys": [],
                "members": [
                    {
                        "remote_key": old_elections_key,
                        "url": f"{publish.SITE}/{old_elections_key}",
                        "sha256": old_elections_sha,
                        "size": len(old_elections_bytes),
                        "rows": 1,
                    }
                ],
            },
        ],
        "identities": [
            {
                "dataset": "law-in-force-master-panel",
                "kind": "key",
                "scope": "dataset_version",
                "meaning": "One state in one election year.",
                "fields": [
                    {"path": [{"field": "Year"}], "physicalType": "Int64", "virtual": False},
                    {"path": [{"field": "State_Abbr"}], "physicalType": "Utf8", "virtual": False},
                ],
            },
            {
                "dataset": "law-in-force-elections",
                "kind": "key",
                "scope": "dataset_version",
                "meaning": "One state on one Election Day.",
                "fields": [
                    {"path": [{"field": "State_Abbr"}], "physicalType": "Utf8", "virtual": False},
                    {
                        "path": [{"field": "election_date"}],
                        "physicalType": "Utf8",
                        "virtual": False,
                    },
                ],
            },
        ],
        "relationships": [
            link(
                "urn:ddk:project:test:relationship:law-in-force-master-panel-to-law-in-force-elections",
                "many_to_one",
                "The state's rules on that Election Day.",
                columns_of("law-in-force-master-panel", ["State_Abbr", "election_date"]),
                columns_of("law-in-force-elections", ["State_Abbr", "election_date"]),
            )
        ],
        "series": [],
        "derivations": [],
        "extensions": {},
        "products": {
            "laws": {
                "apiVersion": "v1.1.0",
                "kind": "DataProduct",
                "id": "urn:test:product:laws",
                "name": "Laws",
                "version": "1.0.0",
                "status": "active",
                "outputPorts": [
                    {
                        "name": "laws",
                        "version": "1.0.0",
                        "contractId": panel_contract["id"],
                    }
                ],
            }
        },
    }

    new_elections = root / "law_in_force_elections.parquet"
    new_elections.write_bytes(_law_elections_bytes(version="rebuilt"))
    return descriptor, storage, new_elections


def test_rebuilt_law_in_force_elections_matches_master_panel_relationship_key_type(tmp_path):
    """`replace_carried` + DDK bundle assembly passes CATALOG-KEY-TYPE and rejects Date32 drift."""
    descriptor, storage, rebuilt_file = _descriptor_for_law_relationship(tmp_path)
    publish.replace_carried(descriptor, [rebuilt_file])

    pointer_raw = storage.get_bytes(publish.POINTER)
    pointer_etag = storage.head_object(publish.POINTER)["etag"]
    expected_pointer = ExpectedPointer.present(
        pointer_etag, sha256(pointer_raw).hexdigest(), len(pointer_raw)
    )

    bundle = build_external_generation_bundle(
        descriptor=descriptor,
        destination=RemoteDestination(**publish.DESTINATION),
        output_dir=tmp_path / "release-ok",
        storage=storage,
        expected_pointer=expected_pointer,
        expected_prior_release_id="a" * 64,
        federation_url="https://public.example/federation/current.json",
        synthesize_iceberg=False,
        verify_schema_parity=False,
    )
    catalog = json.loads((bundle.catalog_dir / "catalog.ddk.json").read_text(encoding="utf-8"))
    defs = catalog["extensions"][publish.ASSEMBLY]["datasetDefinitions"]
    panel_col = next(
        p for p in defs["law-in-force-master-panel"]["properties"] if p["name"] == "election_date"
    )
    elections_col = next(
        p for p in defs["law-in-force-elections"]["properties"] if p["name"] == "election_date"
    )
    assert (panel_col["logicalType"], panel_col["physicalType"]) == ("string", "Utf8")
    assert (elections_col["logicalType"], elections_col["physicalType"]) == ("string", "Utf8")

    # Planted negative control: reverting election_date to Date32 must fail closed with CATALOG-KEY-TYPE.
    broken = deepcopy(descriptor)
    elections_table = next(
        t for t in broken["tables"] if t["contract_object"] == "law_in_force_elections"
    )
    for prop in elections_table["contract"]["schema"][0]["properties"]:
        if prop["name"] == "election_date":
            prop["logicalType"] = "date"
            prop["physicalType"] = "Date32"
            prop.pop("logicalTypeOptions", None)
    with pytest.raises(CatalogError, match="CATALOG-KEY-TYPE") as error:
        build_external_generation_bundle(
            descriptor=broken,
            destination=RemoteDestination(**publish.DESTINATION),
            output_dir=tmp_path / "release-broken",
            storage=storage,
            expected_pointer=expected_pointer,
            expected_prior_release_id="a" * 64,
            federation_url="https://public.example/federation/current.json",
            synthesize_iceberg=False,
            verify_schema_parity=False,
        )
    assert error.value.code == "CATALOG-PUBLICATION"
    assert "DDK-CATALOG-004" in str(error.value)


def test_split_brain_built_digest_for_rebuilt_table_is_refused(tmp_path):
    """`publish.py` refuses a release when `finished.json['built']` disagrees with the released rebuilt table."""
    storage, built, inputs = stage_release(tmp_path)
    prior_id = "a" * 64
    prefix = f"{publish.RELEASES}/{prior_id}/catalog"
    manifest = json.loads(storage.online.get_bytes(f"{prefix}/release.manifest.json"))
    catalog = json.loads(storage.online.get_bytes(f"{prefix}/catalog.ddk.json"))

    live_events = _law_events_bytes(version="live")
    live_sha = sha256(live_events).hexdigest()
    live_key = f"data/objects/{live_sha}/law_in_force_events.parquet"
    storage.online.put_bytes(live_key, live_events)

    events_contract = publish.public_contract("law_in_force_events")
    events_id = "urn:ddk:dataset:law-in-force-events"
    manifest["logical_tables"].append(
        {
            "table_name": "law-in-force-events",
            "partition_keys": [],
            "members": [
                {
                    "remote_key": live_key,
                    "url": f"{publish.SITE}/{live_key}",
                    "sha256": live_sha,
                    "size": len(live_events),
                    "rows": 1,
                }
            ],
        }
    )
    catalog["datasets"].append(
        {
            "alias": "law-in-force-events",
            "id": events_id,
            "status": "active",
            "title": events_contract["name"],
            "role": "source_record",
            "origin": "publisher",
            "definition": {
                "object": "law_in_force_events",
                "contractId": events_contract["id"],
                "version": "1.0.0",
            },
            "contract": {"description": events_contract["description"]},
        }
    )
    catalog["extensions"][publish.ASSEMBLY]["datasetDefinitions"]["law-in-force-events"] = (
        events_contract["schema"][0]
    )
    disc_key = "urn:ddk:publisher:discovery"
    discovery = catalog["extensions"][publish.ASSEMBLY]["projectExtensions"][0]["extensions"][
        disc_key
    ]
    discovery["records"].append(
        {
            "target": {
                "kind": "dataset",
                "datasetId": events_id,
                "definition": {
                    "object": "law_in_force_events",
                    "contractId": events_contract["id"],
                    "version": "1.0.0",
                    "sourceSha256": "a" * 64,
                },
            },
            "topics": [],
        }
    )
    storage.online.put_bytes(f"{prefix}/release.manifest.json", json.dumps(manifest).encode())
    storage.online.put_bytes(f"{prefix}/catalog.ddk.json", json.dumps(catalog).encode())

    review = discovery | {"defaults": {"terms": [{"label": "Review required", "scope": "data"}]}}
    raw_review = json.dumps(review).encode()
    (tmp_path / "eavs-clc.discovery.json").write_bytes(raw_review)
    settings = deepcopy(inputs.settings)
    settings["discovery_sha256"] = sha256(raw_review).hexdigest()
    settings["linked"].append(
        {
            "table": "law_in_force_events",
            "to": "dim_state",
            "cardinality": "many_to_one",
            "meaning": "The state.",
            "column": "State_Abbr",
            "to_column": "State_Abbr",
        }
    )
    inputs = publish.PublishInputs(
        root=inputs.root,
        settings=settings,
        contracts=inputs.contracts,
        check_rows=inputs.check_rows,
    )

    rebuilt_events = tmp_path / "law_in_force_events.parquet"
    rebuilt_bytes = _law_events_bytes(version="rebuilt")
    rebuilt_events.write_bytes(rebuilt_bytes)
    rebuilt_sha = sha256(rebuilt_bytes).hexdigest()
    assert rebuilt_sha != live_sha

    # finished.json records that answers were built from `rebuilt_sha`, while the candidate omits it.
    made = answers.finished(built, contracts=inputs.contracts)
    made["built"] = {"law_in_force_events.parquet": rebuilt_sha}
    (built / answers.FINISHED).write_text(json.dumps(made), encoding="utf-8")

    run = partial(publish.publish, storage, built, tmp_path / "release", inputs=inputs)
    with pytest.raises(SystemExit, match="read another version of a table") as exc:
        run([])
    assert "law_in_force_events.parquet" in str(exc.value)
    assert not list(storage.root.iterdir())

    # Supplying the matching rebuilt file resolves the split-brain check and publishes cleanly.
    assert run([rebuilt_events]) == prior_id


def _hourly_k11_bytes(*, total_checkins: int, group_a: int, group_b: int) -> bytes:
    import pyarrow as pa
    import pyarrow.parquet as pq

    buf = pa.BufferOutputStream()
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "State_Abbr": "FL",
                    "county_fips_2022": "12001",
                    "election_year": 2024,
                    "voting_date": "2024-11-05",
                    "bucket_hour_local": 8,
                    "total_checkins": total_checkins,
                    "group_a_k11": group_a,
                    "group_b_k11": group_b,
                }
            ]
        ),
        buf,
    )
    return buf.getvalue().to_pybytes()


def test_rehearse_allows_legacy_before_disclosure_leak_while_gating_candidate_and_restore(
    tmp_path: Path,
) -> None:
    """`rehearse()` breaks the Catch-22 on a leaking legacy `before` release without weakening `publish()` or operator `restore()`."""
    from dataclasses import replace

    from ddk.publication import publish_and_verify_remote_publication

    import publish_gates

    storage, built, inputs = stage_release(tmp_path)
    online = storage.online
    # Seed a valid baseline release so live catalog/lock/pointer metadata match DDK contracts.
    publish.publish(online, built, tmp_path / "seed_base", inputs=inputs)
    base_ptr_raw = online.get_bytes(publish.POINTER)
    base_ptr_etag = online.head_object(publish.POINTER)["etag"]
    base_id = json.loads(base_ptr_raw)["release_id"]
    base_manifest, base_catalog = publish.release(online, base_id)
    descriptor = publish.live_descriptor(base_manifest, base_catalog)

    leaked_bytes = _hourly_k11_bytes(total_checkins=5, group_a=5, group_b=0)
    leaked_sha = sha256(leaked_bytes).hexdigest()
    leaked_key = f"data/objects/{leaked_sha}/county_hourly_activity.parquet"
    online.put_bytes(leaked_key, leaked_bytes)
    hourly_contract = {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": "urn:test:contract:county-hourly-activity",
        "version": "1.0.0",
        "name": "County hourly activity",
        "status": "active",
        "description": {"purpose": "Test wide k>=11 table."},
        "schema": [
            {
                "id": "county_hourly_activity",
                "name": "county_hourly_activity",
                "physicalName": "county_hourly_activity.parquet",
                "logicalType": "object",
                "physicalType": "parquet",
                "properties": [
                    {"name": "State_Abbr", "logicalType": "string", "physicalType": "Utf8"},
                    {"name": "county_fips_2022", "logicalType": "string", "physicalType": "Utf8"},
                    {"name": "election_year", "logicalType": "integer", "physicalType": "Int64"},
                    {"name": "voting_date", "logicalType": "string", "physicalType": "Utf8"},
                    {
                        "name": "bucket_hour_local",
                        "logicalType": "integer",
                        "physicalType": "Int64",
                    },
                    {"name": "total_checkins", "logicalType": "integer", "physicalType": "Int64"},
                    {"name": "group_a_k11", "logicalType": "integer", "physicalType": "Int64"},
                    {"name": "group_b_k11", "logicalType": "integer", "physicalType": "Int64"},
                ],
            }
        ],
    }
    descriptor["tables"].append(
        {
            "table_name": "county-hourly-activity",
            "catalog_id": "urn:ddk:dataset:county-hourly-activity",
            "contract_object": "county_hourly_activity",
            "contract": hourly_contract,
            "title": "County hourly activity",
            "description": "Test wide k>=11 table.",
            "role": "source_record",
            "origin": "publisher",
            "partition_keys": [],
            "members": [
                {
                    "remote_key": leaked_key,
                    "url": f"{publish.SITE}/{leaked_key}",
                    "sha256": leaked_sha,
                    "size": len(leaked_bytes),
                    "rows": 1,
                }
            ],
        }
    )
    settings = deepcopy(inputs.settings)
    settings["linked"].append(
        {
            "table": "county_hourly_activity",
            "to": "dim_state",
            "cardinality": "many_to_one",
            "meaning": "The state.",
            "column": "State_Abbr",
            "to_column": "State_Abbr",
        }
    )
    descriptor["extensions"]["urn:ddk:publisher:discovery"]["records"].append(
        {
            "target": {
                "kind": "dataset",
                "datasetId": "urn:ddk:dataset:county-hourly-activity",
                "definition": {
                    "object": "county_hourly_activity",
                    "contractId": hourly_contract["id"],
                    "version": "1.0.0",
                },
            },
            "topics": [],
        }
    )
    # Publish legacy `before` directly with DDK bundle builder (bypassing publish()'s gate).
    leaked_bundle = build_external_generation_bundle(
        descriptor=descriptor,
        destination=RemoteDestination(**publish.DESTINATION),
        output_dir=tmp_path / "seed_leaked",
        storage=online,
        expected_pointer=ExpectedPointer.present(
            base_ptr_etag, sha256(base_ptr_raw).hexdigest(), len(base_ptr_raw)
        ),
        expected_prior_release_id=base_id,
        federation_url=json.loads(base_ptr_raw)["federation"]["url"],
        synthesize_iceberg=False,
        verify_schema_parity=False,
    )
    publish_and_verify_remote_publication(
        leaked_bundle,
        storage=online,
        expected_prior_release_id=base_id,
        anonymous_fetch=publish.reader(online),
    )
    before_id = leaked_bundle.release_id
    before_ptr = online.get_bytes(publish.POINTER)
    publish.put_once(online, publish.saved_pointer(before_id), before_ptr, "application/json")
    from test_publish_tombstones import _entry, _write_registry

    clean_reg = _write_registry(
        tmp_path / "clean_tombstones.json",
        [_entry(remote_key="data/objects/" + "0" * 64 + "/unused.parquet", digest="0" * 64)],
    )
    rehearse_inputs = replace(
        inputs,
        settings=settings,
        tombstones_path=clean_reg,
        require_fl_evid_hourly_companion=False,
    )

    # 1. Operator restore() (default _verify_prior_disclosure=True) STILL fails closed on `before`.
    with pytest.raises(SystemExit, match="wide_k11_small_count_below_k11"):
        publish.restore(storage, before_id, tombstones_path=clean_reg)

    # 2. rehearse() STILL fails closed when the new candidate carries the leaking table forward.
    with pytest.raises(SystemExit, match="wide_k11_small_count_below_k11"):
        publish.rehearse(storage, built, tmp_path / "out_fail", inputs=rehearse_inputs)

    # 3. rehearse() succeeds when the candidate replaces the leaking table with clean data.
    clean_bytes = _hourly_k11_bytes(total_checkins=30, group_a=15, group_b=15)
    clean_file = tmp_path / "county_hourly_activity.parquet"
    clean_file.write_bytes(clean_bytes)
    wording = json.loads((publish.ROOT / "wording.json").read_text(encoding="utf-8"))
    wording["county_hourly_activity"] = {
        "title": "Hourly check-in counts by county",
        "description": "Synthetic hourly check-in counts used to test rollback disclosure checks.",
        "row_meaning": "One county in one election hour.",
        "limitations": ["Synthetic fixture for rehearsal rollback tests."],
        "publishers": [],
    }
    (tmp_path / "wording.json").write_text(json.dumps(wording), encoding="utf-8")
    (tmp_path / "expected_changes.json").write_text(
        json.dumps(
            {
                "county_hourly_activity": {
                    "base": leaked_sha,
                    "file": sha256(clean_bytes).hexdigest(),
                    "accept": [
                        {
                            "rule": "IMPACT-DATA-SHIFT",
                            "column": col,
                            "group": {"State_Abbr": "FL"},
                            "reason": "Replace legacy k<11 fixture with clean counts.",
                        }
                        for col in ("total_checkins", "group_a_k11", "group_b_k11")
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    publish.rehearse(storage, built, tmp_path / "out_ok", [clean_file], inputs=rehearse_inputs)
    note = json.loads((storage.root / publish_gates.REHEARSED).read_text(encoding="utf-8"))
    assert note["prior_release_id"] == before_id
    assert json.loads(storage.get_bytes(publish.POINTER))["release_id"] == note["release_id"]
    assert note["release_id"] != before_id
    assert json.loads(online.get_bytes(publish.POINTER))["release_id"] == before_id

    # 4. rehearse() STILL fails closed if `before` references a tombstoned privacy object.
    tomb_reg = _write_registry(
        tmp_path / "tombstones_before.json",
        [
            _entry(
                remote_key=leaked_key,
                digest=leaked_sha,
                table="county_hourly_activity",
                reason="test_legacy_tombstone",
            )
        ],
    )
    tomb_storage = publish.Rehearsal(tmp_path / "rehearsal_tomb", online=online)
    with pytest.raises(SystemExit, match="Nothing was restored. Release references tombstoned"):
        publish.rehearse(
            tomb_storage,
            built,
            tmp_path / "out_tomb",
            [clean_file],
            inputs=replace(rehearse_inputs, tombstones_path=tomb_reg),
        )


def test_restore_refuses_skip_prior_disclosure_on_non_local_storage() -> None:
    """`_verify_prior_disclosure=False` is forbidden on remote storage adapters."""
    from ddk.platform import R2S3StorageAdapter

    remote = R2S3StorageAdapter(
        bucket="dad-spicygov",
        endpoint_url="https://r2.example.invalid",
        access_key_id="dummy-key",
        secret_access_key="dummy-secret",
    )
    with pytest.raises(ValueError, match="LocalFilesystemStorageAdapter"):
        publish.restore(remote, "a" * 64, _verify_prior_disclosure=False)
