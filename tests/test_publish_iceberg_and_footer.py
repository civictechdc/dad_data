"""Regression tests for T10-B1 (no synthetic Iceberg manifestList + footer_sha256)."""

from __future__ import annotations

import json
from pathlib import Path

from ddk.catalog_query import compute_parquet_footer_sha256
import pytest
from test_publish_cas import stage_release, state_bytes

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


def test_carried_file_gets_footer_in_release_without_local_copy(tmp_path: Path) -> None:
    storage, built, inputs = stage_release(tmp_path, changed=False, survey=True)
    previous, _ = publish.release(storage, "a" * 64)
    carried = previous["logical_tables"][1]["members"][0]
    key = carried["remote_key"]
    expected = compute_parquet_footer_sha256(storage.online.root / key)
    assert not (built / "timeseries.parquet").exists()

    publish.publish(storage, built, tmp_path / "release", inputs=inputs)
    pointer = json.loads(storage.get_bytes(publish.POINTER))
    manifest, catalog = publish.release(storage, pointer["release_id"])
    [member] = next(t for t in manifest["logical_tables"] if t["table_name"] == "timeseries")[
        "members"
    ]
    assert member["footer_sha256"] == expected
    assert member["remote_key"] == key
    assert member["sha256"] == carried["sha256"]
    assert not (storage.root / key).exists()
    assert expected in {r["footerSha256"] for r in catalog["representations"]}
    assert expected in {v["reference"]["value"]["footerSha256"] for v in catalog["versions"]}


def test_backfill_reads_only_missing_partition_ranges_and_refuses_damage(tmp_path: Path) -> None:
    class RangesOnly(publish.LocalFilesystemStorageAdapter):
        def get_bytes(self, key, *, byte_range=None, if_match=None):
            assert key == "data/external/example.parquet"
            assert byte_range is not None and if_match
            return super().get_bytes(key, byte_range=byte_range, if_match=if_match)

    storage = RangesOnly(tmp_path)
    key = "data/external/example.parquet"
    data = state_bytes()
    storage.put_bytes(key, data)
    known = {"remote_key": "already-hashed.parquet", "footer_sha256": "a" * 64}
    missing = {
        "remote_key": key,
        "size": len(data),
        "sha256": publish.sha256(data).hexdigest(),
        "footer_sha256": None,
    }
    descriptor = {"tables": [{"members": [known, missing]}]}
    publish_catalog.backfill_carried_footers(descriptor, storage)
    assert known["footer_sha256"] == "a" * 64
    assert missing["footer_sha256"] == compute_parquet_footer_sha256(tmp_path / key)

    del missing["footer_sha256"]
    storage.put_bytes(key, data[:-4] + b"FAIL")
    with pytest.raises(publish.CatalogError, match="footer magic"):
        publish_catalog.backfill_carried_footers(descriptor, storage)
    assert "footer_sha256" not in missing

    class Unversioned(RangesOnly):
        def head_object(self, key):
            return super().head_object(key) | {"etag": None}

    with pytest.raises(publish.CatalogError, match="no strong ETag"):
        publish_catalog.backfill_carried_footers(descriptor, Unversioned(tmp_path))
    assert "footer_sha256" not in missing
