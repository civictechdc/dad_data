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
