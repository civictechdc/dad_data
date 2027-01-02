"""Offline regression tests locking the intentional dual-URN contract (dd-7dp2).

Local DDK source/answer authoring projects use the ``urn:dad-data:*`` namespace, while the
published live catalog retains ``urn:eavs-clc:catalog`` and ``ddk-catalogs/eavs-clc/`` R2 keys
so existing downstream readers (``dad.spicygov.ai``, ``vote.civictechdc.org``) do not break
(see ``docs/context/TRADEOFFS.md`` §4 and ``docs/context/quality-publish.md``).
"""

from __future__ import annotations

import json
from pathlib import Path
import re

import publish
import publish_gates

ROOT = Path(__file__).resolve().parent.parent
LIVE_DATASET_SLUG = "eavs-clc"
LIVE_CATALOG_URN = "urn:eavs-clc:catalog"
LIVE_POINTER_KEY = f"ddk-catalogs/{LIVE_DATASET_SLUG}/current.json"
LIVE_RELEASE_PREFIX = f"ddk-catalogs/{LIVE_DATASET_SLUG}/releases"


def _load_json(rel_path: str) -> dict:
    return json.loads((ROOT / rel_path).read_text(encoding="utf-8"))


def test_local_ddk_projects_use_dad_data_urn_namespace() -> None:
    project = _load_json("project.ddk.json")
    answers = _load_json("answers.ddk.json")

    assert project["id"] == "urn:dad-data:project"
    assert project["catalog"]["id"] == "urn:dad-data:catalog"
    assert answers["id"] == "urn:dad-data:answers"
    assert answers["catalog"]["id"] == "urn:dad-data:catalog:answers"

    for label, doc in (("project.ddk.json", project), ("answers.ddk.json", answers)):
        assert doc["catalog"]["id"] != LIVE_CATALOG_URN, f"{label} drifted to live legacy URN"
        artifacts = doc["artifacts"]
        datasets = [
            (name, artifact)
            for name, artifact in artifacts.items()
            if artifact.get("kind") == "dataset"
        ]
        assert datasets, f"{label} has no dataset artifacts"
        for name, artifact in datasets:
            assert artifact["catalogId"].startswith("urn:dad-data:dataset:"), (
                f"{label} dataset {name!r} left urn:dad-data:dataset: namespace: "
                f"{artifact['catalogId']!r}"
            )
        for name, artifact in artifacts.items():
            if "catalogId" in artifact:
                assert artifact["catalogId"].startswith("urn:dad-data:"), (
                    f"{label} artifact {name!r} left urn:dad-data: namespace: "
                    f"{artifact['catalogId']!r}"
                )


def test_catalog_destination_and_publish_pointers_preserve_live_eavs_clc_keys() -> None:
    catalog = _load_json("catalog.json")
    dest = catalog["destination"]

    assert dest == {
        "owned_prefix": "s3://dad-spicygov",
        "release_prefix": LIVE_RELEASE_PREFIX,
        "pointer_key": LIVE_POINTER_KEY,
        "properties": {"public_base_url": "https://dad.spicygov.ai"},
    }
    bucket, resolved = publish._resolve_destination(catalog, env={})
    assert bucket == "dad-spicygov"
    assert resolved == dest
    assert publish.POINTER == LIVE_POINTER_KEY
    assert publish.RELEASES == LIVE_RELEASE_PREFIX
    assert publish_gates._DEFAULT_POINTER_KEY == LIVE_POINTER_KEY


def test_removed_links_and_downstream_reader_constants_match_live_namespace() -> None:
    catalog = _load_json("catalog.json")
    removed_links = catalog["removed_links"]
    assert removed_links
    for rel_id in removed_links:
        assert rel_id.startswith(f"urn:{LIVE_DATASET_SLUG}:relationship:"), (
            f"Unexpected removed_links URN namespace: {rel_id!r}"
        )

    site_catalog_ts = (ROOT / "site/src/server/catalog.ts").read_text(encoding="utf-8")
    assert re.search(
        rf"export const DDK_CATALOG_ID\s*=\s*['\"]{re.escape(LIVE_DATASET_SLUG)}['\"];",
        site_catalog_ts,
    )

    silver_cli_init = (ROOT / "tools/r2_silver_intake/r2_silver_intake/cli/__init__.py").read_text(
        encoding="utf-8"
    )
    assert re.search(
        rf'DEFAULT_CATALOG_DATASET\s*=\s*"{re.escape(LIVE_DATASET_SLUG)}"',
        silver_cli_init,
    )
