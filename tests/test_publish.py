"""The parts of publishing that decide what changes, without a network."""

from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from threading import Thread

from ddk.catalog_access import CatalogError
from ddk.platform import LocalFilesystemStorageAdapter
from ddk.table_compare import table_sha256
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers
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


@pytest.fixture
def built(tmp_path, monkeypatch) -> Path:
    """A finished build of one table."""
    contracts = {"dim_state": answers.CONTRACTS["dim_state"]}
    monkeypatch.setattr(answers, "CONTRACTS", contracts)
    monkeypatch.setattr(publish, "CONTRACTS", contracts)
    folder = tmp_path / "built"
    folder.mkdir()
    (folder / "dim_state.parquet").write_bytes(b"rows")
    made = answers.finished(folder) | {"read": {"timeseries.parquet": "digest"}}
    (folder / answers.FINISHED).write_text(json.dumps(made))
    return folder


def test_only_a_finished_build_is_published(built, tmp_path, monkeypatch):
    seen = []

    def upload(storage, folder, output, carried, read):
        (built / "dim_state.parquet").write_bytes(b"a build that runs meanwhile")
        seen.append((folder / "dim_state.parquet").read_bytes())
        return "id"

    monkeypatch.setattr(publish, "publish_copies", upload)
    assert publish.publish(None, built, tmp_path / "release") == "id"
    assert seen == [b"rows"]
    with pytest.raises(SystemExit, match="finished build"):
        publish.publish(None, built, tmp_path / "release")
    (built / answers.FINISHED).unlink()
    with pytest.raises(SystemExit, match="finished build"):
        publish.publish(None, built, tmp_path / "release")
    (built / "dim_state.parquet").unlink()
    with pytest.raises(FileNotFoundError, match="not built yet: dim_state"):
        publish.publish(None, built, tmp_path / "release")


def test_a_new_survey_file_needs_a_run_of_its_rules(built, tmp_path, monkeypatch):
    survey = tmp_path / "timeseries.parquet"
    survey.write_bytes(b"rows")
    monkeypatch.setattr(publish, "SURVEY_RUN", tmp_path)
    monkeypatch.setattr(publish, "publish_copies", lambda *_: "id")
    with pytest.raises(SystemExit, match="another timeseries.parquet"):
        publish.publish(None, built, tmp_path / "release", [survey])
    digest = sha256(b"rows").hexdigest()
    (tmp_path / "survey_counts.downloads.json").write_text(json.dumps([{"sha256": digest}]))
    (tmp_path / "survey_counts.inputs.sha256").write_text(publish.survey_inputs_digest(survey))
    for contract in (publish.ROOT / "sources").glob("survey_*.json"):
        (tmp_path / f"{contract.stem}.parquet").touch()
    with pytest.raises(SystemExit, match="split_cities was not built"):
        publish.publish(None, built, tmp_path / "release", [survey])
    (tmp_path / "split_cities.parquet").touch()
    assert publish.publish(None, built, tmp_path / "release", [survey]) == "id"
    (tmp_path / "survey_counts.inputs.sha256").write_text("stale-inputs-digest")
    with pytest.raises(SystemExit, match="survey rules or assets changed"):
        publish.publish(None, built, tmp_path / "release", [survey])
    (tmp_path / "survey_counts.inputs.sha256").write_text(publish.survey_inputs_digest(survey))
    places = tmp_path / "eavs_geo_bridge.parquet"
    places.write_bytes(b"places")
    with pytest.raises(SystemExit, match="another eavs_geo_bridge.parquet"):
        publish.publish(None, built, tmp_path / "release", [places])
    (tmp_path / "survey_parts.parquet").unlink()
    with pytest.raises(SystemExit, match="survey_parts was not built"):
        publish.publish(None, built, tmp_path / "release", [survey])


def test_going_back_keeps_a_way_to_return(tmp_path, monkeypatch):
    storage = LocalFilesystemStorageAdapter(tmp_path)
    live, earlier = b'{"release_id": "live"}', b'{"release_id": "earlier"}'
    storage.put_bytes(publish.POINTER, live)
    storage.put_bytes(publish.saved_pointer("earlier"), earlier)
    monkeypatch.setattr(publish, "verify_http_consumer_readback", lambda *args, **kwargs: None)
    publish.restore(storage, "earlier")
    assert storage.get_bytes(publish.POINTER) == earlier
    assert storage.get_bytes(publish.saved_pointer("live")) == live


def test_plain_wording_replaces_the_technical_name_once():
    contract = {"description": {"purpose": "Technical."}, "schema": [{"name": "t"}]}
    table = {"contract_object": "t", "title": "t", "contract": contract}
    words = {"title": "Plain name", "description": "Plain text.", "row_meaning": "One place."}
    publish.add_wording([table], {"t": words | {"description": "First try."}})
    publish.add_wording([table], {"t": words})  # a later release starts from the plain wording
    assert table["title"] == contract["schema"][0]["businessName"] == "Plain name"
    assert contract["description"] == {"purpose": "Plain text.", "usage": "Technical."}


@pytest.mark.parametrize("name", ["made_elsewhere", next(iter(publish.CONTRACTS))])
def test_a_table_gets_its_warnings_and_sources_and_keeps_its_technical_notes(name):
    description = {"limitations": "Analyst text."}
    table = {
        "contract_object": name,
        "catalog_id": "urn:x",
        "title": "Plain name",
        "contract": {"description": description},
    }
    record = {"target": {"datasetId": "urn:x"}, "publishers": [{"name": "Us"}]}
    descriptor = {
        "tables": [table],
        "extensions": {"urn:ddk:publisher:discovery": {"records": [record]}},
    }
    sources = {
        "own": "by",
        "licenses": {"free": {"name": "Free to reuse"}, "by": {"name": "Credit us", "url": "v"}},
        "publishers": {"census": {"name": "Census Bureau", "url": "u", "license": "free"}},
    }
    words = {"limitations": ["First.", "Second."], "publishers": ["census"]}
    publish.add_sources(descriptor, {name: words}, sources)
    if name in publish.CONTRACTS:
        description["limitations"] = "Analyst text."  # its contract is read again for each release
    publish.add_sources(descriptor, {name: words}, sources)
    assert description["limitations"] == "First.\nSecond."
    citation = "Civic Tech DC, Data and Democracy. Plain name. Made from: Census Bureau."
    own = {}
    if name in publish.CONTRACTS:  # only a table that we compiled has a license of our own
        own = {"license": {"name": "Credit us", "url": "v"}}
        citation += " License for our own work: Credit us (v)."
        citation += " Each source's own terms still apply to its data."
    assert record == own | {
        "target": {"datasetId": "urn:x"},
        "technicalNotes": "Analyst text.",
        "cautions": [{"summary": "First."}, {"summary": "Second."}],
        "publishers": [{"name": "Census Bureau", "url": "u", "license": {"name": "Free to reuse"}}],
        "citation": {"text": citation},
    }


def test_a_column_description_made_from_its_name_is_no_description():
    texts = {
        "x": "t column 'x' (x; unit/scale: count).",
        "Year": "Year of the election (unit/scale: identifier).",
        "share": "Share of ballots (0 to 1).",
        "bare": None,
    }
    columns = [
        {"name": name} | ({"description": text} if text else {}) for name, text in texts.items()
    ]
    publish.drop_placeholders([{"contract": {"schema": [{"properties": columns}]}}])
    assert [column.get("description") for column in columns] == [
        None,
        "Year of the election.",
        "Share of ballots (0 to 1).",
        None,
    ]


def test_a_column_is_described_only_when_its_contract_does_not():
    columns = [{"name": "votes", "description": "Votes counted."}, {"name": "sites"}]
    tables = [{"contract_object": "t", "contract": {"schema": [{"properties": columns}]}}]
    publish.describe_columns(tables, {"t": {"votes": "Other text.", "sites": "Voting places."}})
    assert [column["description"] for column in columns] == ["Votes counted.", "Voting places."]
    for unknown in ({"t": {"gone": "Text."}}, {"gone": {"votes": "Text."}}):
        with pytest.raises(KeyError, match="gone"):
            publish.describe_columns(tables, unknown)


def test_column_descriptions_are_sentences_about_known_tables():
    columns = json.loads((publish.ROOT / "columns.json").read_text())
    words = json.loads((publish.ROOT / "wording.json").read_text())
    assert columns.keys() <= words.keys()
    for name, texts in columns.items():
        for column, text in texts.items():
            assert not text[0].islower() and text.endswith((".", '."')), f"{name}.{column}"
        if name in publish.CONTRACTS:
            schema = json.loads(publish.CONTRACTS[name].read_text())["schema"][0]
            assert texts.keys() <= {column["name"] for column in schema["properties"]}, name


def test_plain_words_replace_only_the_descriptions_that_they_know():
    columns = [
        {"name": "wait", "description": "Mean wait (min)."},
        {"name": "wait_p90", "description": "Mean wait (min)."},
        {"name": "votes", "description": "Votes counted."},
        {"name": "sites"},
    ]
    tables = [{"contract_object": "t", "contract": {"schema": [{"properties": columns}]}}]
    plain = {
        "texts": {"Mean wait (min).": "The average wait in minutes."},
        "columns": {"t": {"wait_p90": "The longest wait.", "votes": "Not used."}},
    }
    publish.use_plain_words(tables, plain)
    texts = [column.get("description") for column in columns]
    assert texts == ["The average wait in minutes.", "The longest wait.", "Votes counted.", None]


def test_plain_words_are_sentences_and_replace_each_text_once():
    plain = json.loads((publish.ROOT / "plain_words.json").read_text())
    words = json.loads((publish.ROOT / "wording.json").read_text())
    assert plain["columns"].keys() <= words.keys()
    texts = [
        *plain["texts"].values(),
        *(t for own in plain["columns"].values() for t in own.values()),
    ]
    for text in texts:
        assert not text[0].islower() and text.endswith((".", '."')), text
    assert plain["texts"].keys().isdisjoint(texts)


def test_a_reworded_contract_keeps_its_plain_words():
    """The list finds a text by its exact words, so a change in the contract would undo it."""
    plain = json.loads((publish.ROOT / "plain_words.json").read_text())
    for_analysts = re.compile(r"UOCAVA|state-year|NULL|jurisdiction-level|quarantine|denominator")
    for name, path in publish.CONTRACTS.items():
        table = {"contract_object": name, "contract": json.loads(path.read_text())}
        publish.use_plain_words([table], plain)
        for column in table["contract"]["schema"][0]["properties"]:
            text = column.get("description") or ""
            assert not for_analysts.search(text), f"{name}.{column['name']}: {text}"


def test_every_table_has_a_name_of_its_own_warnings_and_known_sources():
    words = json.loads((publish.ROOT / "wording.json").read_text())
    sources = json.loads((publish.ROOT / "publishers.json").read_text())
    # A survey file that eavs_clc makes can have its contract, and so its name, in `sources/`.
    added = json.loads((publish.ROOT / "catalog.json").read_text())["added"]
    published = publish.CONTRACTS.keys() | added.keys()
    assert published <= words.keys()
    for name, entry in words.items():
        assert ("title" in entry) != (name in published), name
        assert entry["limitations"] and all("\n" not in line for line in entry["limitations"]), name
        assert entry["publishers"], name
    built = {publish.public_contract(name)["name"] for name in published}
    titles = [entry["title"] for entry in words.values() if "title" in entry]
    assert len(set(titles) | built) == len(titles) + len(built)
    named = {key for entry in words.values() for key in entry["publishers"]}
    assert named == sources["publishers"].keys()
    licenses = {publisher["license"] for publisher in sources["publishers"].values()}
    assert licenses == sources["licenses"].keys()
    assert "url" in sources["licenses"][sources["own"]]


def test_a_new_table_gets_a_place_in_the_catalog(monkeypatch):
    contract = publish.public_contract("survey_place_codes")  # read by ddk, so it has more in it
    assert not contract.keys() & {"servers"}
    assert not contract["schema"][0].keys() & {"quality", "customProperties"}
    assert "transformLogic" not in json.dumps(contract)
    contract["schema"][0]["dataGranularityDescription"] = "One office."
    monkeypatch.setattr(publish, "public_contract", lambda name: contract)
    monkeypatch.setattr(
        publish,
        "contract_columns",
        lambda name: [
            {"name": "Year", "physicalType": "Int64", "primaryKey": True, "primaryKeyPosition": 2},
            {"name": "office", "physicalType": "Utf8", "primaryKey": True, "primaryKeyPosition": 1},
            {"name": "votes", "physicalType": "Int64"},
        ],
    )
    old = {"table_name": "old-table", "contract_object": "old_table", "title": "Old table"}
    old |= {
        "catalog_id": "urn:x:dataset:old-table",
        "layer": "linked",
        "members": [{"sha256": "0"}],
    }
    waits, turnout = {"id": "waits", "label": "Waits"}, {"id": "turnout", "label": "Turnout"}
    record = {"target": {"datasetId": old["catalog_id"]}, "coverage": {"geography": "Ohio"}}
    record |= {"updateFrequency": "Yearly", "topics": [waits, turnout], "cautions": ["Old."]}
    descriptor = {
        "project_id": "urn:x:project",
        "tables": [old],
        "identities": [{"dataset": "old-table", "kind": "key", "fields": []}],
        "relationships": [],
        "derivations": [],
        "extensions": {"urn:ddk:publisher:discovery": {"records": [record]}},
    }
    fields = [{"dataset": "old-table", "path": [{"field": "Year"}]}]
    concepts = [
        {"fields": fields},
        {"fields": [{"dataset": "old-table", "path": [{"field": "x"}]}]},
    ]
    place = {"like": "old_table", "topics": ["waits"], "links": {"office": "old_table"}}
    added = {"new_table": place | {"made_from": ["old_table"]}}
    publish.add_tables(descriptor, concepts, added)
    table = descriptor["tables"][1]
    assert (table["catalog_id"], table["layer"]) == ("urn:x:dataset:new-table", "linked")
    assert (table["title"], table["row_meaning"]) == (contract["name"], "One office.")
    assert table["contract"]["tags"] == ["waits"]
    assert descriptor["extensions"]["urn:ddk:publisher:discovery"]["records"][1] == {
        "target": {"datasetId": "urn:x:dataset:new-table", "kind": "dataset"},
        "coverage": {"geography": "Ohio"},
        "updateFrequency": "Yearly",
        "topics": [waits],
    }
    key = descriptor["identities"][1]
    assert [part["path"][0]["field"] for part in key["fields"]] == ["office", "Year"]
    [link] = descriptor["relationships"]
    assert link["id"] == "urn:x:relationship:new-table-to-old-table-office"
    assert descriptor["derivations"] == [{"downstream": "new-table", "upstream": "old-table"}]
    assert [len(concept["fields"]) for concept in concepts] == [2, 1]
    # The next release finds it in the catalog and leaves it there.
    publish.add_tables(descriptor, concepts, added)
    assert len(descriptor["tables"]) == len(descriptor["identities"]) == 2


def test_each_new_table_is_built_here_and_links_by_a_column_that_it_has():
    for name, place in publish.SETTINGS["added"].items():
        columns = {column["name"] for column in publish.contract_columns(name)}
        assert place["links"].keys() <= columns, name
        assert name not in publish.SETTINGS["retired"], name


def test_published_tables_are_linked_once():
    names = {name for link in publish.SETTINGS["linked"] for name in (link["table"], link["to"])}
    descriptor = {
        "project_id": "urn:x:project",
        "tables": [
            {"contract_object": name, "table_name": name.replace("_", "-")} for name in names
        ],
        "relationships": [],
    }
    publish.add_links(descriptor, publish.SETTINGS["linked"])
    links = descriptor["relationships"]
    assert links[0]["id"] == "urn:x:relationship:alfin-state-benchmarks-to-dim-state-state-abbr"
    assert links[1]["source"]["paths"] == [[{"field": "origin_zip3"}]]
    assert links[1]["target"]["paths"] == [[{"field": "zip3"}]]
    # The next release finds them in the catalog and leaves them there.
    publish.add_links(descriptor, publish.SETTINGS["linked"])
    assert len({link["id"] for link in links}) == len(links) == len(publish.SETTINGS["linked"])


def test_a_retired_table_leaves_nothing_behind():
    def table(name: str, *columns: str) -> dict:
        schema = {"properties": [{"name": column} for column in columns]}
        contract = {"id": f"contract:{name}", "schema": [schema]}
        return {
            "table_name": f"{name}-alias",
            "contract_object": name,
            "catalog_id": f"id:{name}",
            "contract": contract,
        }

    def link(source: str, target: str, column: str) -> dict:
        ends = (
            {"dataset": f"{name}-alias", "paths": [[{"field": column}]]}
            for name in (source, target)
        )
        return dict(zip(("source", "target"), ends, strict=True))

    ports = [{"contractId": "contract:old"}, {"contractId": "contract:kept"}]
    records = [{"target": {"datasetId": "id:old"}}, {"target": {"datasetId": "id:kept"}}]
    kept = link("kept", "place", "code")
    descriptor = {
        "tables": [table("old", "code"), table("kept", "code"), table("place", "code", "name")],
        "identities": [{"dataset": "old-alias"}, {"dataset": "kept-alias"}],
        # The last link is about a column that the table no longer has.
        "relationships": [link("old", "place", "code"), kept, link("kept", "place", "name")],
        "derivations": [
            {"upstream": "kept-alias", "downstream": "old-alias"},
            {"upstream": "old-alias", "downstream": "kept-alias"},
            {"upstream": "place-alias", "downstream": "kept-alias"},
        ],
        "products": {"p": {"id": "p", "outputPorts": ports}},
        "extensions": {"urn:ddk:publisher:discovery": {"records": records}},
    }
    # A table that an earlier release already left out is no problem.
    publish.retire_tables(descriptor, ["old", "gone long ago"])
    assert [t["contract_object"] for t in descriptor["tables"]] == ["kept", "place"]
    assert descriptor["relationships"] == [kept]
    assert descriptor["derivations"] == [{"upstream": "place-alias", "downstream": "kept-alias"}]
    assert "old" not in json.dumps(descriptor)


def test_a_retired_table_has_a_reason_and_no_other_entry():
    words = json.loads((publish.ROOT / "wording.json").read_text())
    for name, reason in publish.SETTINGS["retired"].items():
        assert reason.endswith("."), name
        assert name not in words and name not in publish.CONTRACTS, name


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
        return publish.unexpected_changes(storage, {"t": [{"remote_key": "t"}]}, [new], {})

    place = {"State_Abbr": "PA", "Year": 2024}
    reason = {"rule": "IMPACT-DATA-BLANK", "column": "ballots", "group": place, "reason": "Wrong."}
    assert "ballots: State_Abbr PA, Year 2024" in found({})[1]
    held = {"base": table_sha256(old), "file": table_sha256(new)}
    assert found({"t": held | {"accept": [reason]}}) == []
    # The new file changed after the reason was written.
    assert found({"t": held | {"file": "an earlier build", "accept": [reason]}})
    assert found({"t": held | {"base": "an earlier file", "accept": [reason]}})
    assert found({"t": held | {"accept": [reason | {"group": {"Year": 2022}}]}})
    # Unused acceptance with zero findings, expired acceptance, orphan entry, and broad value acceptance all fail.
    unused_err = found(
        {"t": held | {"accept": [reason | {"group": {"State_Abbr": "ZZ", "Year": 2024}}]}}
    )
    assert any("IMPACT-DATA-ACCEPT-UNUSED" in line for line in unused_err)
    assert any("orphan" in line for line in found({"other": held | {"accept": []}}))
    broad = {"rule": "IMPACT-DATA-BLANK", "reason": "Too broad."}
    assert any("column and group" in line for line in found({"t": held | {"accept": [broad]}}))
    same_dir = tmp_path / "same"
    same_dir.mkdir()
    same = same_dir / "t.parquet"
    same.write_bytes(old.read_bytes())
    publish.EXPECTED.write_text(
        json.dumps(
            {
                "t": {
                    "base": table_sha256(old),
                    "file": sha256(same.read_bytes()).hexdigest(),
                    "accept": [reason],
                }
            }
        )
    )
    same_err = publish.unexpected_changes(storage, {"t": [{"remote_key": "t"}]}, [same], {})
    assert any("IMPACT-DATA-ACCEPT-UNUSED" in line for line in same_err)
    publish.EXPECTED.write_text(
        json.dumps(
            {
                "t": {
                    "base": "stale-base",
                    "file": sha256(same.read_bytes()).hexdigest(),
                    "accept": [reason],
                }
            }
        )
    )
    exp_err = publish.unexpected_changes(storage, {"t": [{"remote_key": "t"}]}, [same], {})
    assert any("IMPACT-DATA-ACCEPT-EXPIRED" in line for line in exp_err)


def test_one_changed_number_needs_a_reason(tmp_path, monkeypatch):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    new, old = tmp_path / "dim_state.parquet", tmp_path / "online" / "t"
    monkeypatch.setattr(publish, "EXPECTED", tmp_path / "expected.json")
    publish.EXPECTED.write_text("{}")
    key = [c["name"] for c in publish.contract_columns("dim_state") if c.get("primaryKey")]
    for path, number in ((old, 100), (new, 101)):
        rows = {name: [f"{i}" for i in range(50)] for name in key} | {
            "places": [number] + [100] * 49
        }
        pq.write_table(pa.table(rows), path)
    [_, line] = publish.unexpected_changes(storage, {"dim_state": [{"remote_key": "t"}]}, [new], {})
    assert "IMPACT-DATA-CHANGED: places" in line and "100 is now 101" in line


def test_two_places_that_trade_numbers_need_a_reason(tmp_path, monkeypatch):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    descriptor = {
        "tables": [{"table_name": "made-elsewhere", "contract_object": "made_elsewhere"}],
        "identities": [
            {"dataset": "made-elsewhere", "fields": [{"path": [{"field": name}]}]}
            for name in ("eavs_row_id", "another_key")
        ],
    }
    keys = publish.live_keys(descriptor)
    assert keys == {"made_elsewhere": ["eavs_row_id"]}
    new, old = tmp_path / "made_elsewhere.parquet", tmp_path / "online" / "t"
    monkeypatch.setattr(publish, "EXPECTED", tmp_path / "expected.json")
    publish.EXPECTED.write_text("{}")
    for path, ballots in ((old, [100, 90]), (new, [90, 100])):
        rows = {"eavs_row_id": ["a", "b"], "State_Abbr": ["OH", "OH"], "Year": [2024, 2024]}
        pq.write_table(pa.table(rows | {"ballots": ballots}), path)
    live = {"made_elsewhere": [{"remote_key": "t"}]}
    found = publish.unexpected_changes(storage, live, [new], keys)
    assert "IMPACT-DATA-CHANGED: ballots" in found[1]


def test_a_table_with_a_new_key_is_still_compared_row_by_row(tmp_path, monkeypatch):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    new, old = tmp_path / "dim_state.parquet", tmp_path / "online" / "t"
    monkeypatch.setattr(publish, "EXPECTED", tmp_path / "expected.json")
    publish.EXPECTED.write_text("{}")
    key = publish.field_names(publish.key_fields("dim_state"))
    pq.write_table(pa.table({"office": ["a", "b", "c"], "ballots": [1, 2, 3]}), old)
    rows = {name: ["1", "2", "3", "4"] for name in key}
    rows |= {"office": ["a", "b", "c", None], "ballots": [1, 2, 4, 9]}
    pq.write_table(pa.table(rows), new)
    live, keys = {"dim_state": [{"remote_key": "t"}]}, {"dim_state": ["office"]}
    found = publish.unexpected_changes(storage, live, [new], keys)
    assert any("IMPACT-DATA-CHANGED: ballots" in line and "3 is now 4" in line for line in found)


def test_the_catalog_names_the_new_key_of_a_table():
    names = publish.field_names(publish.key_fields("dim_state"))
    table = {"table_name": "dim-state", "contract_object": "dim_state"}
    other = {"dataset": "dim-state", "fields": [{"path": [{"field": "another_key"}]}]}
    descriptor = {"tables": [table], "identities": [other]}
    publish.follow_keys(descriptor)
    assert publish.live_keys(descriptor) == {"dim_state": names}


def test_the_survey_checks_must_read_the_file_that_is_released():
    contract = json.loads((publish.ROOT / "sources" / "survey_counts.json").read_text())
    checked = contract["servers"][0]["location"]
    digest = checked.split("/")[-2]
    read = {"timeseries.parquet": digest, "state_rates.parquet": "never published"}
    assert publish.old_sources([[{"url": checked, "sha256": digest}]], read) == []
    address = f"{publish.SITE}/data/objects/new/timeseries.parquet"
    new = [[{"url": address, "sha256": "new"}]]
    lines = publish.old_sources(new, read)
    assert [line.split(":")[0] for line in lines] == [
        "the answer tables",
        "survey_counts.json",
        "survey_numbers.json",
    ]


def test_a_table_built_here_can_start_from_the_copy_that_it_replaces():
    contract = json.loads((publish.ROOT / "sources" / "voter_removal_scores.json").read_text())
    name = Path(contract["servers"][0]["location"]).name
    new = {"url": f"{publish.SITE}/data/objects/new/{name}", "sha256": "new"}
    assert publish.old_sources([[new]], {}) == []


def test_old_sources_flags_stale_objects_url_even_for_built_table(tmp_path, monkeypatch):
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "fake.json").write_text(
        json.dumps(
            {
                "servers": [
                    {
                        "location": f"{publish.SITE}/data/objects/old/dim_state.parquet",
                        "customProperties": [],
                    }
                ]
            }
        )
    )
    monkeypatch.setattr(publish, "ROOT", tmp_path)
    new = {"url": f"{publish.SITE}/data/objects/new/dim_state.parquet", "sha256": "new"}
    assert publish.old_sources([[new]], {})


def test_old_sources_distinguishes_colliding_partition_basenames():
    a = {"url": f"{publish.SITE}/data/precinct_crosswalk_2024/state=AL.parquet", "sha256": "aaa"}
    b = {
        "url": f"{publish.SITE}/data/precinct_block_weights_2024/state=AL.parquet",
        "sha256": "bbb",
    }
    ok = {
        "precinct_crosswalk_2024/state=AL.parquet": "aaa",
        "precinct_block_weights_2024/state=AL.parquet": "bbb",
    }
    assert publish.old_sources([[a], [b]], ok) == []
    bad = ok | {"precinct_block_weights_2024/state=AL.parquet": "stale"}
    assert len(publish.old_sources([[a], [b]], bad)) == 1
    assert any(
        "multiple released tables" in line
        for line in publish.old_sources([[a], [b]], {"state=AL.parquet": "aaa"})
    )


def test_old_sources_checks_qualified_local_path_against_unique_object_url():
    contract = json.loads((publish.ROOT / "sources" / "survey_counts.json").read_text())
    checked = contract["servers"][0]["location"]
    digest = checked.split("/")[-2]
    live = {"url": checked, "sha256": digest}
    assert publish.old_sources([[live]], {"cleaned/timeseries.parquet": digest}) == []
    stale = publish.old_sources([[live]], {"cleaned/timeseries.parquet": "0" * 64})
    assert len(stale) == 1
    assert "cleaned/timeseries.parquet" in stale[0]


def test_read_main_inputs_sha256_round_trips_into_unchecked_survey(tmp_path, monkeypatch, capsys):
    import io

    import read

    survey = tmp_path / "timeseries.parquet"
    buf = io.BytesIO()
    pq.write_table(pa.table({"a": ["1"]}), buf)
    survey.write_bytes(buf.getvalue())
    asked = {
        "downloads": str(tmp_path / "dl"),
        "refresh": False,
        "files": [
            {
                "table": "survey_counts",
                "server": {"location": str(survey)},
                "read": {"format": "parquet"},
            }
        ],
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(asked)))
    monkeypatch.setattr(read, "CONTRACTS", publish.ROOT / "sources")
    read.main()
    [item] = json.loads(capsys.readouterr().out)["files"]
    data = tmp_path / "out"
    data.mkdir()
    (data / "survey_counts.downloads.json").write_text(json.dumps([item["record"]]))
    for contract in (publish.ROOT / "sources").glob("survey_*.json"):
        (data / f"{contract.stem}.parquet").touch()
    (data / "split_cities.parquet").touch()
    assert publish.unchecked_survey(survey, data) == []


def test_max_affected_and_key_migration_guards(tmp_path, monkeypatch):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    monkeypatch.setattr(publish, "EXPECTED", tmp_path / "expected.json")
    old, new = tmp_path / "online" / "t", tmp_path / "t.parquet"
    pq.write_table(
        pa.table({"State_Abbr": ["OH", "PA"], "Year": [2024, 2024], "ballots": [10, 20]}), old
    )
    pq.write_table(
        pa.table(
            {
                "State_Abbr": ["OH", "PA"],
                "Year": [2024, 2024],
                "ballots": pa.array([None, None], type=pa.int64()),
            }
        ),
        new,
    )
    held = {"base": table_sha256(old), "file": sha256(new.read_bytes()).hexdigest()}
    cap_rule = {
        "rule": "IMPACT-DATA-BLANK",
        "column": "ballots",
        "reason": "One only.",
        "max_affected": 1,
    }
    publish.EXPECTED.write_text(json.dumps({"t": held | {"accept": [cap_rule]}}))
    cap_err = publish.unexpected_changes(storage, {"t": [{"remote_key": "t"}]}, [new], {})
    assert any("exceeding max_affected=1" in line for line in cap_err)

    # Missing old key columns and unfiltered group failure on key migration must fail closed.
    k_old, k_new = tmp_path / "online" / "d", tmp_path / "dim_state.parquet"
    pq.write_table(pa.table({"old_id": ["a"], "Year": [2024], "ballots": [10]}), k_old)
    key = publish.field_names(publish.key_fields("dim_state"))
    pq.write_table(
        pa.table({name: ["1"] for name in key} | {"Year": [2024], "ballots": [10]}), k_new
    )
    publish.EXPECTED.write_text("{}")
    miss_err = publish.unexpected_changes(
        storage, {"dim_state": [{"remote_key": "d"}]}, [k_new], {"dim_state": ["old_id"]}
    )
    assert any("removed old key columns" in line for line in miss_err)

    pq.write_table(
        pa.table(
            {name: ["1", "2"] for name in key}
            | {"old_id": ["a", None], "Year": [2024, 2024], "ballots": [10, 99]}
        ),
        k_new,
    )
    mig_err = publish.unexpected_changes(
        storage, {"dim_state": [{"remote_key": "d"}]}, [k_new], {"dim_state": ["old_id"]}
    )
    assert any("unfiltered group changes" in line for line in mig_err)


def test_publish_copies_blocks_put_once_on_schema_parity_failure(tmp_path, monkeypatch):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    storage.put_bytes(
        publish.POINTER,
        json.dumps({"release_id": "r1", "federation": {"url": "https://x"}}).encode(),
    )
    bad = tmp_path / "dim_state.parquet"
    pq.write_table(pa.table({"wrong_col": [1]}), bad)
    contracts = {"dim_state": publish.CONTRACTS["dim_state"]}
    monkeypatch.setattr(publish, "CONTRACTS", contracts)
    monkeypatch.setattr(publish, "SETTINGS", {"added": {}, "linked": [], "retired": {}})
    monkeypatch.setattr(publish, "release", lambda *args: ({}, {"concepts": []}))
    table = {
        "contract_object": "dim_state",
        "table_name": "dim-state",
        "catalog_id": "urn:x",
        "contract": {
            "id": "urn:c",
            "version": "1.0.0",
            "description": {"purpose": "p", "limitations": ""},
            "schema": [{"properties": []}],
        },
        "members": [{"sha256": "old"}],
    }
    monkeypatch.setattr(
        publish,
        "live_descriptor",
        lambda *args: {
            "project_id": "urn:x:project",
            "tables": [table],
            "identities": [],
            "relationships": [],
            "derivations": [],
            "products": {},
            "extensions": {
                "urn:ddk:publisher:discovery": {
                    "records": [{"target": {"datasetId": "urn:x"}, "topics": []}]
                }
            },
        },
    )
    monkeypatch.setattr(publish, "old_sources", lambda *args: [])
    monkeypatch.setattr(publish, "wrong_rows", lambda *args: [])
    monkeypatch.setattr(publish, "unexpected_changes", lambda *args: [])
    monkeypatch.setattr(publish, "add_sources", lambda *args: None)
    monkeypatch.setattr(publish, "describe_columns", lambda *args: None)
    monkeypatch.setattr(publish, "use_plain_words", lambda *args: None)
    monkeypatch.setattr(
        publish,
        "build_external_generation_bundle",
        lambda **kwargs: type("B", (), {"release_id": "r2"})(),
    )
    uploaded = []
    monkeypatch.setattr(publish, "put_once", lambda *args: uploaded.append(args[1]))
    with pytest.raises(CatalogError, match="schema parity failed"):
        publish.publish_copies(storage, tmp_path, tmp_path / "out", [], {})
    assert uploaded == []


def test_a_file_whose_address_has_no_checksum_can_be_the_released_one():
    released = [[{"url": f"{publish.SITE}/data/cleaned/policy_survey.parquet", "sha256": "same"}]]
    assert publish.old_sources(released, {"policy_survey.parquet": "same"}) == []
    assert len(publish.old_sources(released, {"policy_survey.parquet": "other"})) == 1


def test_a_large_public_file_arrives_whole():
    file = bytes(9 * 1024**2)

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(file)))
            self.end_headers()
            self.wfile.write(file)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as site:
        Thread(target=site.serve_forever, daemon=True).start()
        address = f"http://127.0.0.1:{site.server_port}/file"
        status, headers, content = publish.whole_answer("GET", address, {}, None, 10)
        site.shutdown()
    assert (status, headers["content-length"], content) == (200, str(len(file)), file)


@pytest.mark.parametrize("gate", ["old_sources", "wrong_rows", "unexpected_changes"])
def test_nothing_is_uploaded_when_a_check_finds_something(built, tmp_path, monkeypatch, gate):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    storage.put_bytes(publish.POINTER, b'{"release_id": "live"}')
    online = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    fakes = {
        "release": lambda *args: ({}, {"concepts": []}),
        "live_descriptor": lambda *args: {"tables": [], "identities": []},
        "add_tables": lambda *args: None,
        "replace_tables": lambda *args: {"data/objects/new": tmp_path / "new.parquet"},
        "old_sources": lambda *args: [],
        "wrong_rows": lambda *args: [],
        "unexpected_changes": lambda *args: [],
        gate: lambda *args: ["Ohio is wrong"],
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(publish, name, fake)
    with pytest.raises(SystemExit, match="Ohio is wrong"):
        publish.publish(storage, built, tmp_path / "release")
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == online


def test_expected_changes_enforces_shift_zero_schema_column_and_non_null_entries(
    tmp_path, monkeypatch
):
    assert {"IMPACT-DATA-SHIFT", "IMPACT-DATA-ZERO"} <= publish.VALUE_RULES
    assert "IMPACT-DATA-VALUES" not in publish.VALUE_RULES
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    monkeypatch.setattr(publish, "EXPECTED", tmp_path / "expected.json")
    old, new = tmp_path / "online" / "t", tmp_path / "t.parquet"
    place = {"State_Abbr": "PA", "Year": 2024}

    def check(expected: object) -> list[str]:
        publish.EXPECTED.write_text(json.dumps(expected))
        return publish.unexpected_changes(storage, {"t": [{"remote_key": "t"}]}, [new], {})

    def accept(*items: dict) -> list[str]:
        held = {"base": table_sha256(old), "file": table_sha256(new)}
        return check({"t": held | {"accept": list(items)}})

    def write(path: Path, ballots: list) -> None:
        rows = {"State_Abbr": ["OH", "PA", "PA"], "Year": [2024, 2024, 2024], "ballots": ballots}
        pq.write_table(pa.table(rows), path)

    write(old, [100, 100, 100])
    write(new, [100, 500, 500])
    shift = {"rule": "IMPACT-DATA-SHIFT", "group": place, "reason": "Broad."}
    for bad in (shift, shift | {"column": " "}, shift | {"column": "ballots", "group": {}}):
        assert any("column and group" in line for line in accept(bad))
    assert accept(shift | {"column": "ballots"}) == []
    for bad_entry in ({"t": None}, {"t": ["not", "a", "dict"]}, []):
        assert any("must be a JSON object" in line for line in check(bad_entry))

    write(old, [10, 10, 10])
    write(new, [10, 0, 0])
    zero = {"rule": "IMPACT-DATA-ZERO", "group": place, "reason": "All zeros."}
    assert any("column and group" in line for line in accept(zero))
    assert accept(zero | {"column": "ballots"}, shift | {"column": "ballots"}) == []

    pq.write_table(pa.table({"State_Abbr": ["OH", "PA", "PA"], "Year": [2024, 2024, 2024]}), new)
    lost = {"rule": "IMPACT-DATA-COLUMN-LOST", "group": place, "max_affected": 1, "reason": "Drop."}
    assert any("must specify column" in line for line in accept(lost))
    assert accept({"rule": "IMPACT-DATA-COLUMN-LOST", "column": "ballots", "reason": "Drop."}) == []

    write(new, ["10", "10", "10"])
    kind = {"rule": "IMPACT-DATA-TYPE", "group": place, "max_affected": 1, "reason": "Text."}
    assert any("must specify column" in line for line in accept(kind))
    assert accept({"rule": "IMPACT-DATA-TYPE", "column": "ballots", "reason": "Text."}) == []


def test_unchecked_survey_rejects_stale_parquets_and_nonempty_failed_dir(tmp_path):
    run = tmp_path / "run"
    data = run / "data"
    data.mkdir(parents=True)
    survey = tmp_path / "timeseries.parquet"
    survey.write_bytes(b"rows")
    digest = sha256(b"rows").hexdigest()
    record = data / "survey_counts.downloads.json"
    record.write_text(json.dumps([{"sha256": digest}]))
    (data / "survey_counts.inputs.sha256").write_text(publish.survey_inputs_digest(survey))
    record_ns = record.stat().st_mtime_ns
    for contract in (publish.ROOT / "sources").glob("survey_*.json"):
        table = data / f"{contract.stem}.parquet"
        table.touch()
        os.utime(table, ns=(record_ns, record_ns))
    split = data / "split_cities.parquet"
    split.touch()
    os.utime(split, ns=(record_ns, record_ns))
    assert publish.unchecked_survey(survey, data) == []

    parts = data / "survey_parts.parquet"
    os.utime(parts, ns=(record_ns - 1_000_000_000, record_ns - 1_000_000_000))
    stale = publish.unchecked_survey(survey, data)
    assert any("survey_parts" in line and "older than" in line for line in stale)
    os.utime(parts, ns=(record_ns, record_ns))
    assert publish.unchecked_survey(survey, data) == []

    failed = run / "failed"
    failed.mkdir()
    leftover = failed / "survey_totals.parquet"
    leftover.touch()
    assert any("failed" in line for line in publish.unchecked_survey(survey, data))
    leftover.unlink()
    assert publish.unchecked_survey(survey, data) == []

    parts.unlink()
    parts.mkdir()
    assert any("survey_parts" in line for line in publish.unchecked_survey(survey, data))
    parts.rmdir()
    parts.touch()
    os.utime(parts, ns=(record_ns, record_ns))
    record.write_text("{}")
    assert any(
        "another timeseries.parquet" in line for line in publish.unchecked_survey(survey, data)
    )
