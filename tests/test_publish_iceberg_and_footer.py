"""Regression tests for T10-B1 (no synthetic Iceberg manifestList + footer_sha256) and T10-B2."""

from __future__ import annotations

import json
from pathlib import Path

from ddk.catalog_query import compute_parquet_footer_sha256
import pytest
from test_publish_cas import stage_release, state_bytes

import catalog_links
import publish
import publish_catalog


def test_publish_omits_iceberg_manifest_lists_and_preserves_footer_sha256(tmp_path: Path) -> None:
    storage, built, inputs = stage_release(tmp_path)
    release_dir = tmp_path / "release"
    built_file = built / "dim_state.parquet"
    expected_footer = compute_parquet_footer_sha256(built_file)

    captured_kwargs: list[dict] = []

    def capture_bundle(**kwargs):
        captured_kwargs.append(kwargs)
        return publish.build_external_generation_bundle(**kwargs)

    prior_id = publish.publish_copies(
        storage,
        built,
        release_dir,
        (),
        {},
        inputs=inputs,
        build_bundle=capture_bundle,
    )
    assert prior_id == "a" * 64
    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["synthesize_iceberg"] is False

    pointer_bytes = storage.get_bytes(publish.POINTER)
    assert len(pointer_bytes) < 1024
    pointer = json.loads(pointer_bytes)
    assert "iceberg_snapshots" not in pointer
    assert "manifestList" not in pointer_bytes.decode("utf-8")

    manifest, catalog = publish.release(storage, pointer["release_id"])
    [member] = manifest["logical_tables"][0]["members"]
    assert member["footer_sha256"] == expected_footer
    assert catalog["representations"][0]["footerSha256"] == expected_footer
    assert catalog["versions"][0]["reference"]["value"]["footerSha256"] == expected_footer
    assert "iceberg_snapshot" not in manifest["logical_tables"][0]

    # Re-reading the live release preserves footer_sha256 for carried-over tables.
    descriptor = publish_catalog.live_descriptor(manifest, catalog)
    assert descriptor["tables"][0]["members"][0]["footer_sha256"] == expected_footer


def test_unchanged_local_parquet_backfills_missing_footer_sha256_without_reupload(
    tmp_path: Path,
) -> None:
    storage, built, inputs = stage_release(tmp_path, changed=False)
    built_file = built / "dim_state.parquet"
    expected_footer = compute_parquet_footer_sha256(built_file)

    uploads: list[str] = []

    class TrackingRehearsal(publish.Rehearsal):
        def put_bytes(self, key: str, data: bytes, **options):
            if key.startswith("data/objects/"):
                uploads.append(key)
            return super().put_bytes(key, data, **options)

    tracked = TrackingRehearsal(storage.root, online=storage.online)
    publish.publish(tracked, built, tmp_path / "release", inputs=inputs)
    assert uploads == []

    pointer = json.loads(tracked.get_bytes(publish.POINTER))
    manifest, catalog = publish.release(tracked, pointer["release_id"])
    assert manifest["logical_tables"][0]["members"][0]["footer_sha256"] == expected_footer
    assert catalog["representations"][0]["footerSha256"] == expected_footer
    assert catalog["versions"][0]["reference"]["value"]["footerSha256"] == expected_footer


def test_live_descriptor_preserves_present_footer_sha256_and_omits_absent() -> None:
    contract = publish.public_contract("dim_state")
    footer = "f" * 64
    base_member = {
        "remote_key": "data/objects/x/dim_state.parquet",
        "url": f"{publish.SITE}/data/objects/x/dim_state.parquet",
        "sha256": "e" * 64,
        "size": 123,
        "rows": 1,
    }
    manifest = {
        "dataset": "test",
        "logical_tables": [
            {
                "table_name": "dim-state",
                "partition_keys": [],
                "members": [base_member | {"footer_sha256": footer}, base_member],
            }
        ],
    }
    catalog = {
        "id": "urn:ddk:catalog:test",
        "project": {"id": "urn:ddk:project:test", "version": "1.0.0"},
        "audience": "public",
        "currentSelection": {},
        "datasets": [
            {
                "alias": "dim-state",
                "id": "urn:ddk:dataset:dim-state",
                "status": "active",
                "title": contract["name"],
                "role": "derived",
                "origin": "rule",
                "definition": {"object": "dim_state", "contractId": contract["id"], "version": "1"},
                "contract": {"description": contract["description"]},
            }
        ],
        "identities": [],
        "relationships": [],
        "concepts": [],
        "extensions": {
            publish.ASSEMBLY: {
                "projectExtensions": [{"extensions": {}}],
                "datasetDefinitions": {"dim-state": contract["schema"][0]},
            }
        },
    }
    [table] = publish_catalog.live_descriptor(manifest, catalog)["tables"]
    assert table["members"][0]["footer_sha256"] == footer
    assert "footer_sha256" not in table["members"][1]


def test_replace_file_records_footer_sha256(tmp_path: Path) -> None:
    parquet_file = tmp_path / "dim_state.parquet"
    parquet_file.write_bytes(state_bytes(version="v2"))
    table = {"members": [{"sha256": "old"}]}
    assert publish_catalog.replace_file(table, parquet_file)
    assert table["members"][0]["footer_sha256"] == compute_parquet_footer_sha256(parquet_file)


def test_connect_tables_drops_usps_3d_zip3_links_and_exempts_table() -> None:
    removed_ids = publish.SETTINGS["removed_links"]
    assert len(removed_ids) == 2
    assert all("usps-3d-base-service-standards-202611" in rid for rid in removed_ids)
    assert all("usps-fast-facility-routing-2026" in rid for rid in removed_ids)

    descriptor = {
        "project_id": "urn:eavs-clc:project",
        "tables": [
            {
                "contract_object": name,
                "table_name": name.replace("_", "-"),
            }
            for name in sorted(
                {n for item in publish.SETTINGS["linked"] for n in (item["table"], item["to"])}
                | {
                    item["table"]
                    for peer in publish.SETTINGS["peers"].values()
                    for item in peer["links"]
                }
                | {"usps_3d_base_service_standards_202611"}
            )
        ],
        "relationships": [
            {
                "id": rid,
                "source": {"dataset": "usps-3d-base-service-standards-202611"},
                "target": {},
            }
            for rid in removed_ids
        ],
    }
    pins = {name: {"id": peer["id"]} for name, peer in publish.SETTINGS["peers"].items()}
    assert catalog_links.connect_tables(descriptor, publish.SETTINGS, pins) == []
    assert removed_ids[0] not in {r["id"] for r in descriptor["relationships"]}
    assert removed_ids[1] not in {r["id"] for r in descriptor["relationships"]}

    # Fail closed if a retired link ID is still emitted by linked/peers settings.
    conflict_settings = publish.SETTINGS | {
        "removed_links": [
            "urn:eavs-clc:relationship:alfin-state-benchmarks-to-dim-state-state-abbr"
        ]
    }
    with pytest.raises(ValueError, match="still configured"):
        catalog_links.connect_tables(descriptor, conflict_settings, pins)
