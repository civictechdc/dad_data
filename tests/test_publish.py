"""The parts of publishing that decide what changes, without a network."""

from hashlib import sha256
import json

from ddk.catalog_access import CatalogError
from ddk.platform import LocalFilesystemStorageAdapter
from ddk.table_compare import table_sha256
import pyarrow as pa
import pyarrow.parquet as pq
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


def test_a_change_needs_a_reason_written_for_the_live_file(tmp_path, monkeypatch):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    new, old = tmp_path / "t.parquet", tmp_path / "online" / "t"
    for path, ballots in ((old, [100, 90]), (new, [100, None])):
        rows = {"State_Abbr": ["OH", "PA"], "Year": [2024, 2024], "ballots": ballots}
        pq.write_table(pa.table(rows), path)
    monkeypatch.setattr(publish, "EXPECTED", tmp_path / "expected.json")

    def found(expected: dict) -> list[str]:
        publish.EXPECTED.write_text(json.dumps(expected))
        return publish.unexpected_changes(storage, {"t": [{"remote_key": "t"}]}, [new])

    place = {"State_Abbr": "PA", "Year": 2024}
    reason = {"rule": "IMPACT-DATA-BLANK", "column": "ballots", "group": place, "reason": "Wrong."}
    assert "ballots: State_Abbr PA, Year 2024" in found({})[1]
    assert found({"t": {"base": table_sha256(old), "accept": [reason]}}) == []
    assert found({"t": {"base": "an earlier file", "accept": [reason]}})
    assert found({"t": {"base": table_sha256(old), "accept": [reason | {"group": {"Year": 2022}}]}})


@pytest.mark.parametrize("gate", ["wrong_rows", "unexpected_changes"])
def test_nothing_is_uploaded_when_a_check_finds_something(tmp_path, monkeypatch, gate):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    storage.put_bytes(publish.POINTER, b'{"release_id": "live"}')
    online = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    fakes = {
        "release": lambda *args: ({}, {}),
        "live_descriptor": lambda *args: {"tables": []},
        "replace_tables": lambda *args: {"data/objects/new": tmp_path / "new.parquet"},
        "wrong_rows": lambda *args: [],
        "unexpected_changes": lambda *args: [],
        gate: lambda *args: ["Ohio is wrong"],
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(publish, name, fake)
    with pytest.raises(SystemExit, match="Ohio is wrong"):
        publish.publish(storage, tmp_path, tmp_path / "release")
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == online
