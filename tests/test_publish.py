"""The parts of publishing that decide what changes, without a network."""

from hashlib import sha256
import json

from ddk.catalog_access import CatalogError
from ddk.platform import LocalFilesystemStorageAdapter
import pytest

import publish


@pytest.fixture
def rehearsal(tmp_path, monkeypatch):
    online = LocalFilesystemStorageAdapter(tmp_path / "online")
    online.put_bytes("current.json", b"old")
    monkeypatch.setattr(publish, "ONLINE", online)
    return publish.Rehearsal(tmp_path / "here")


def test_a_rehearsal_reads_what_is_online_and_keeps_changes_here(rehearsal):
    live = rehearsal.head_object("current.json")["etag"]
    rehearsal.put_bytes("current.json", b"new", if_match=live)
    assert rehearsal.get_bytes("current.json") == b"new"
    assert publish.ONLINE.get_bytes("current.json") == b"old"


def test_a_rehearsal_refuses_what_the_live_storage_would_refuse(rehearsal):
    with pytest.raises(CatalogError):
        rehearsal.put_bytes("current.json", b"new", if_none_match=True)
    with pytest.raises(CatalogError):
        rehearsal.put_bytes("current.json", b"new", if_match='"someone else published"')


def test_a_file_that_is_already_there_must_be_the_same(rehearsal):
    publish.put_once(rehearsal, "current.json", b"old", "application/json")
    with pytest.raises(CatalogError):
        publish.put_once(rehearsal, "current.json", b"different", "application/json")


def test_columns_keep_their_shared_meaning_when_a_table_is_replaced():
    column = {"name": "Year"}
    tables = [{"table_name": "t", "contract": {"schema": [{"properties": [column]}]}}]
    fields = [
        {"dataset": "t", "path": [{"field": "Year"}]},
        {"dataset": "t", "path": [{"field": "a column that is gone"}]},
    ]
    publish.with_concepts(
        tables, [{"concept": "urn:x:year", "conceptKind": "identifier", "fields": fields}]
    )
    assert [item["value"] for item in column["customProperties"]] == ["urn:x:year", "identifier"]


def test_cautions_copied_from_the_old_contract_go_and_others_stay():
    record = {
        "cautions": [{"summary": "Old.", "details": "Old limit."}, {"summary": "Written by hand"}],
        "publishers": [{"name": "Old maker"}, {"name": "Same maker"}],
    }
    contract = {"description": {"limitations": "Old limit. Another."}}
    publish.update_record(record, contract, {"replaced_publishers": {"Old maker": "New maker"}})
    assert record == {
        "cautions": [{"summary": "Written by hand"}],
        "publishers": [{"name": "New maker"}, {"name": "Same maker"}],
    }


def test_a_built_table_gets_a_new_address_and_keeps_its_place(tmp_path, monkeypatch):
    name = "dim_state"
    monkeypatch.setattr(publish, "CONTRACTS", {name: publish.CONTRACTS[name]})
    monkeypatch.setattr(publish.pq, "read_metadata", lambda file: type("M", (), {"num_rows": 5}))
    (tmp_path / f"{name}.parquet").write_bytes(b"rows")
    old = {"id": "urn:live:dim_state", "version": "1.0.0", "description": {}}
    table = {
        "contract_object": name,
        "catalog_id": "urn:live:dataset",
        "contract": old,
        "members": [{"sha256": "old"}],
    }
    discovery = {"records": [{"target": {"datasetId": "urn:live:dataset"}}]}
    descriptor = {
        "tables": [table],
        "extensions": {"urn:ddk:publisher:discovery": discovery},
    }
    digest = sha256(b"rows").hexdigest()
    key = f"data/objects/{digest}/{name}.parquet"
    assert list(publish.replace_tables(descriptor, tmp_path)) == [key]
    assert table["members"][0]["url"] == f"https://dad.spicygov.ai/{key}"
    assert table["contract"]["id"] == "urn:live:dim_state"
    assert table["title"] == json.loads(publish.CONTRACTS[name].read_text())["name"]


def test_a_table_made_elsewhere_can_be_corrected_with_one_file(tmp_path, monkeypatch):
    monkeypatch.setattr(publish.pq, "read_metadata", lambda file: type("M", (), {"num_rows": 5}))
    file = tmp_path / "timeseries.parquet"
    file.write_bytes(b"rows")
    tables = [
        {"contract_object": name, "members": [{"sha256": "old"}]}
        for name in ("timeseries", "dim_state")
    ]
    descriptor = {"tables": tables}
    [address] = publish.replace_carried(descriptor, [file])
    assert tables[0]["members"][0]["remote_key"] == address
    assert publish.replace_carried(descriptor, [file]) == {}
    with pytest.raises(ValueError, match="dim_state"):
        publish.replace_carried(descriptor, [tmp_path / "dim_state.parquet"])


def test_publishing_stops_when_a_table_is_not_built(tmp_path):
    with pytest.raises(FileNotFoundError, match="not built yet"):
        publish.replace_tables(
            {"tables": [], "extensions": {"urn:ddk:publisher:discovery": {"records": []}}}, tmp_path
        )


def test_plain_wording_replaces_the_technical_name_once():
    contract = {"description": {"purpose": "Technical."}, "schema": [{"name": "t"}]}
    table = {"contract_object": "t", "title": "t", "contract": contract}
    words = {"title": "Plain name", "description": "Plain text.", "row_meaning": "One place."}
    publish.add_wording([table], {"t": words | {"description": "First try."}})
    publish.add_wording([table], {"t": words})  # a later release starts from the plain wording
    assert table["title"] == contract["schema"][0]["businessName"] == "Plain name"
    assert contract["description"] == {"purpose": "Plain text.", "usage": "Technical."}


def test_every_table_made_elsewhere_has_its_own_name():
    words = json.loads((publish.ROOT / "wording.json").read_text())
    built = {json.loads(path.read_text())["name"] for path in publish.CONTRACTS.values()}
    titles = [entry["title"] for entry in words.values()]
    assert not words.keys() & publish.CONTRACTS.keys()
    assert len(set(titles) | built) == len(titles) + len(built)


def test_a_published_table_can_be_published_again():
    """Newer releases keep the layer, the description and the row meaning in new places."""
    dataset = {
        "alias": "t",
        "id": "urn:x:t",
        "status": "active",
        "title": "Plain name",
        "rowMeaning": "One place.",
        "role": "derived",
        "origin": "rule",
        "layer": "linked",
        "definition": {"contractId": "c", "version": "1.0.0", "object": "t"},
        "contract": {"description": {"purpose": "Plain text."}},
    }
    extension = {
        "projectExtensions": [{"extensions": {}}],
        "datasetDefinitions": {"t": {"name": "t"}},
    }
    catalog = {
        "id": "urn:x",
        "project": {"id": "urn:x:p", "version": "1.0.0"},
        "audience": "public",
        "currentSelection": {},
        "datasets": [dataset],
        "identities": [],
        "relationships": [],
        "extensions": {publish.ASSEMBLY: extension},
    }
    file = {"remote_key": "k", "url": "u", "sha256": "0", "size": 1, "rows": 1}  # no etag
    manifest = {
        "dataset": "d",
        "logical_tables": [{"table_name": "t", "partition_keys": [], "members": [file]}],
    }
    [table] = publish.live_descriptor(manifest, catalog)["tables"]
    kept = [table[key] for key in ("title", "description", "row_meaning", "layer", "members")]
    assert kept == ["Plain name", "Plain text.", "One place.", "linked", [file]]
