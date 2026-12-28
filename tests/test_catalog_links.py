"""How a release connects its tables, without a network: shared meanings, links and other catalogs."""

from copy import deepcopy
from hashlib import sha256
import json

from ddk.documents import CodedError
from ddk.publication import POINTER_SCHEMA_VERSION
import pytest

import catalog_links
import publish

SETTINGS = publish.SETTINGS
PEER = "https://peer.example/ddk-catalogs/peer/"


def linked_tables() -> dict:
    """A release with every table that the settings link, and no links yet."""
    linked = {name for item in SETTINGS["linked"] for name in (item["table"], item["to"])}
    linked |= {item["table"] for peer in SETTINGS["peers"].values() for item in peer["links"]}
    tables = [{"contract_object": n, "table_name": n.replace("_", "-")} for n in sorted(linked)]
    return {"project_id": "urn:x:project", "tables": tables, "relationships": []}


def test_columns_keep_their_shared_meaning_when_a_table_is_replaced():
    column = {"name": "Year"}
    tables = [{"table_name": "t", "contract": {"schema": [{"properties": [column]}]}}]
    fields = [
        {"dataset": "t", "path": [{"field": "Year"}]},
        {"dataset": "t", "path": [{"field": "a column that is gone"}]},
    ]
    catalog_links.with_concepts(
        tables, [{"concept": "urn:x:year", "conceptKind": "identifier", "fields": fields}]
    )
    assert [item["value"] for item in column["customProperties"]] == ["urn:x:year", "identifier"]


def test_columns_with_two_names_for_one_meaning_get_one():
    [(kept, entry)] = SETTINGS["concepts"].items()
    [old] = entry["replaces"]

    def concept(name: str, table: str, kind: str = "attribute") -> dict:
        fields = [{"dataset": table, "path": [{"field": "vintage"}]}]
        return {"concept": name, "conceptKind": kind, "description": name, "fields": fields}

    other = concept("urn:x:other", "c")
    concepts = [concept(old, "a"), other, concept(kept, "b")]
    catalog_links.merge_concepts(concepts, SETTINGS["concepts"])
    merged = {item["concept"]: item for item in concepts}
    assert merged.keys() == {kept, "urn:x:other"} and merged["urn:x:other"] is other
    new = [table.replace("_", "-") for table in entry["also"]]
    assert [field["dataset"] for field in merged[kept]["fields"]] == ["a", "b", *new]
    for table, column in entry["also"].items():
        assert column in {item["name"] for item in publish.contract_columns(table)}
    assert merged[kept]["description"] == entry["description"]
    # The next release starts from the merged one and changes nothing.
    again = deepcopy(concepts)
    catalog_links.merge_concepts(again, SETTINGS["concepts"])
    assert again == concepts
    with pytest.raises(ValueError, match="another kind"):
        catalog_links.merge_concepts(
            [concept(old, "a"), concept(kept, "b", "identifier")], {kept: entry}
        )


def test_a_replaced_name_is_written_nowhere_else():
    folders = ("answers", "functions", "shared", "sources", "tools")
    texts = {
        path: path.read_text()
        for folder in folders
        for path in (publish.ROOT / folder).rglob("*")
        if path.suffix in {".json", ".py", ".sql"}
        and not {".venv", "node_modules"} & set(path.parts)
    }
    texts |= {path: path.read_text() for path in publish.ROOT.glob("*.ddk.json")}

    def written(name: str) -> list[str]:
        return [path.name for path, text in texts.items() if name in text]

    for kept, entry in SETTINGS["concepts"].items():
        assert written(kept), "the search finds the name that is in use"
        assert [written(old) for old in entry["replaces"]] == [[]] * len(entry["replaces"])


def test_published_tables_are_linked_once():
    descriptor = linked_tables()
    catalog_links.add_links(descriptor, SETTINGS["linked"])
    links = descriptor["relationships"]
    assert links[0]["id"] == "urn:x:relationship:alfin-state-benchmarks-to-dim-state-state-abbr"
    assert links[1]["source"]["paths"] == [[{"field": "origin_zip3"}]]
    assert links[1]["target"]["paths"] == [[{"field": "zip3"}]]
    # The next release finds them in the catalog and leaves them there.
    catalog_links.add_links(descriptor, SETTINGS["linked"])
    assert len({link["id"] for link in links}) == len(links) == len(SETTINGS["linked"])


def test_a_table_that_no_link_reaches_is_named():
    descriptor = linked_tables()
    everything = [table["table_name"] for table in descriptor["tables"]]
    assert catalog_links.unlinked_tables(descriptor) == everything
    pins = {name: {"id": peer["id"]} for name, peer in SETTINGS["peers"].items()}
    catalog_links.add_links(descriptor, SETTINGS["linked"])
    catalog_links.add_peer_links(descriptor, SETTINGS["peers"], pins)
    assert catalog_links.unlinked_tables(descriptor) == []
    mail = "usps-district-tail-variance-fy21-fy26"
    descriptor["relationships"] = [
        link for link in descriptor["relationships"] if link["source"]["dataset"] != mail
    ]
    assert catalog_links.unlinked_tables(descriptor) == [mail]


def test_a_link_to_another_catalog_is_made_again_for_each_release():
    descriptor = linked_tables()
    for checksum in ("0" * 64, "1" * 64):
        pins = {"spicyentities": {"audience": "public", "lockSha256": checksum}}
        catalog_links.add_peer_links(descriptor, SETTINGS["peers"], pins)
        assert descriptor["imports"] == pins
        assert [link["source"]["dataset"] for link in descriptor["relationships"]] == [
            "irs-990-election-grants-2021-2025",
            "irs-990-funder-filings-summary",
        ]


def test_a_tax_number_only_finds_an_organization_by_its_tax_number():
    """The other catalog keeps every kind of ID in one column, and people beside organizations."""
    descriptor = linked_tables()
    catalog_links.add_peer_links(descriptor, SETTINGS["peers"], {})
    for link in descriptor["relationships"]:
        assert link["source"]["paths"] == [[{"field": "funder_ein"}]]
        assert link["target"]["dataset"] == "entity-identifiers"
        assert link["target"]["when"]["all"] == [
            {"field": "entity_kind", "equals": "organization"},
            {"field": "source_system", "equals": "ein"},
        ]
        assert "a match doesn't show that two are the same" in link["meaning"]


def peer_site() -> dict[str, bytes]:
    """A published catalog as its site serves it: a pointer, a list of files, a lock and one file."""
    release = "a" * 64
    folder = f"{PEER}releases/{release}/catalog/"

    def listed(name: str, data: bytes) -> dict:
        key = (folder + name).removeprefix("https://peer.example/")
        return {"remote_key": key, "sha256": sha256(data).hexdigest(), "size": len(data)}

    catalog = b'{"id": "urn:peer"}'
    rows = [{"path": "catalog.ddk.json", "sha256": sha256(catalog).hexdigest(), "role": "catalog"}]
    lock = json.dumps({"extensions": {"urn:ddk:catalog:output-set": rows}}).encode()
    files = {"catalog.ddk.json": catalog, "catalog.lock.json": lock}
    head = {"schema_version": POINTER_SCHEMA_VERSION, "release_id": release}
    head |= {"dataset": "peer", "epoch": 1}
    artifacts = [{"name": name, **listed(name, data)} for name, data in files.items()]
    manifest = json.dumps(head | {"catalog_artifacts": artifacts}).encode()
    pointer = head | {"release_manifest": listed("release.manifest.json", manifest)}
    site = {folder + name: data for name, data in files.items()}
    site[f"{folder}release.manifest.json"] = manifest
    return site | {f"{PEER}current.json": json.dumps(pointer).encode()}


def test_another_catalog_is_read_whole_and_named_by_its_checksum(tmp_path):
    site = peer_site()
    peers = {"peer": {"id": "urn:peer", "current": f"{PEER}current.json", "links": []}}
    pins, folders = catalog_links.read_peers(peers, tmp_path / "good", site.__getitem__)
    lock = (folders["peer"] / "catalog.lock.json").read_bytes()
    checksum = sha256(lock).hexdigest()
    assert pins == {"peer": {"id": "urn:peer", "audience": "public", "lockSha256": checksum}}
    assert (folders["peer"] / "catalog.ddk.json").read_bytes() == b'{"id": "urn:peer"}'
    [address] = [name for name in site if name.endswith("catalog.ddk.json")]
    site[address] = b'{"id": "urn:evil"}'
    with pytest.raises(CodedError, match="digest mismatch"):
        catalog_links.read_peers(peers, tmp_path / "changed", site.__getitem__)
