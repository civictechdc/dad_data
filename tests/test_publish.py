"""The parts of publishing that decide what changes, without a network."""

from dataclasses import replace
from functools import partial
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Thread

from ddk.catalog_access import CatalogError
from ddk.platform import LocalFilesystemStorageAdapter
from ddk.table_compare import table_sha256
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_publish_cas import stage_release, state_bytes, survey_bytes

import answers
import publish
import publish_catalog
from read import survey_inputs_digest

ARCHIVES = (
    "cvr_county_forensics_summary",
    "cvr_county_ballot_method_summary",
    "enr_ballot_mode_county_summary",
    "silver_election_data_coverage",
    "stage_reconciliation_county",
)


@pytest.fixture
def rehearsal(tmp_path):
    online = LocalFilesystemStorageAdapter(tmp_path / "online")
    online.put_bytes("current.json", b"old")
    return publish.Rehearsal(tmp_path / "here", online=online)


def test_a_rehearsal_reads_what_is_online_and_keeps_changes_here(rehearsal):
    live = rehearsal.head_object("current.json")["etag"]
    rehearsal.put_bytes("current.json", b"new", if_match=live)
    assert rehearsal.get_bytes("current.json") == b"new"
    assert rehearsal.online.get_bytes("current.json") == b"old"


def test_a_rehearsal_refuses_what_the_live_storage_would_refuse(rehearsal):
    with pytest.raises(CatalogError):
        rehearsal.put_bytes("current.json", b"new", if_none_match=True)
    with pytest.raises(CatalogError):
        rehearsal.put_bytes("current.json", b"new", if_match='"someone else published"')


def test_a_file_that_is_already_there_must_be_the_same(rehearsal):
    publish.put_once(rehearsal, "current.json", b"old", "application/json")
    with pytest.raises(CatalogError):
        publish.put_once(rehearsal, "current.json", b"different", "application/json")


def test_a_built_table_gets_a_new_address_and_keeps_its_place(tmp_path):
    name = "dim_state"
    file = tmp_path / f"{name}.parquet"
    pq.write_table(pa.table({"rows": range(5)}), file)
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
    digest = table_sha256(file)
    key = f"data/objects/{digest}/{name}.parquet"
    assert list(publish.replace_tables(descriptor, tmp_path, contracts=[name])) == [key]
    assert table["members"][0]["url"] == f"https://dad.spicygov.ai/{key}"
    assert table["contract"]["id"] == "urn:live:dim_state"
    assert table["title"] == json.loads(publish.CONTRACTS[name].read_text())["name"]


def test_a_table_made_elsewhere_can_be_corrected_with_one_file(tmp_path):
    file = tmp_path / "policy_survey.parquet"
    pq.write_table(pa.table({"rows": range(5)}), file)
    tables = [
        {"contract_object": name, "members": [{"sha256": "old"}]}
        for name in (file.stem, "dim_state")
    ]
    descriptor = {"tables": tables}
    [address] = publish.replace_carried(descriptor, [file])
    assert tables[0]["members"][0]["remote_key"] == address
    assert publish.replace_carried(descriptor, [file]) == {}
    with pytest.raises(ValueError, match="dim_state"):
        publish.replace_carried(descriptor, [tmp_path / "dim_state.parquet"])


def test_a_survey_table_is_described_by_its_own_contract(tmp_path):
    file = tmp_path / "timeseries.parquet"
    file.write_bytes(survey_bytes())
    old = {"id": "urn:old", "version": "3", "tags": ["survey"]}
    table = {"contract_object": file.stem, "contract": old, "members": [{"sha256": "old"}]}
    publish.replace_carried({"tables": [table]}, [file])
    own = publish.public_contract(file.stem)
    assert {name: table["contract"][name] for name in old} == old
    assert (table["title"], table["contract"]["description"]) == (own["name"], own["description"])
    assert not table["contract"]["schema"][0].keys() & {"quality", "customProperties"}


def test_only_a_finished_build_is_published(tmp_path):
    storage, built, inputs = stage_release(tmp_path)
    file = built / "dim_state.parquet"
    original = file.read_bytes()
    seen = []

    def check_copies(folder):
        file.write_bytes(state_bytes(version="a build that runs meanwhile"))
        seen.append((folder / file.name).read_bytes())
        return []

    inputs = replace(inputs, check_rows=check_copies)
    run = partial(publish.publish, storage, built, tmp_path / "release", inputs=inputs)
    assert run() == "a" * 64
    assert seen == [original]
    assert storage.get_bytes(f"data/objects/{sha256(original).hexdigest()}/{file.name}") == original
    with pytest.raises(SystemExit, match="finished build"):
        run()
    (built / answers.FINISHED).unlink()
    with pytest.raises(SystemExit, match="finished build"):
        run()
    file.unlink()
    with pytest.raises(FileNotFoundError, match="not built yet: dim_state"):
        run()


def test_a_new_survey_file_needs_a_run_of_its_rules(tmp_path):
    storage, built, inputs = stage_release(tmp_path, survey=True)
    survey = tmp_path / "timeseries.parquet"
    survey.write_bytes(survey_bytes(version="corrected"))
    data = tmp_path / "out" / "data"
    data.mkdir(parents=True)
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / "survey_parts.json").write_text("{}")
    run = partial(publish.publish, storage, built, tmp_path / "release", inputs=inputs)
    with pytest.raises(SystemExit, match="made no timeseries.parquet"):
        run([survey])
    shutil.copy(survey, data)

    def record(rules: str) -> None:
        made = json.dumps([{"sha256": "raw", "inputs_sha256": rules}])
        (data / "survey_filed.downloads.json").write_text(made)
        for table in data.glob("*.parquet"):
            table.touch()

    rules = survey_inputs_digest("raw", tmp_path)
    record(rules)
    (data / "survey_parts.parquet").touch()
    with pytest.raises(SystemExit, match="split_cities was not built"):
        run([survey])
    (data / "split_cities.parquet").touch()
    for sibling in publish.SURVEY_TABLES:
        if sibling != "timeseries":
            (data / f"{sibling}.parquet").touch()
    record("stale-inputs-digest")
    with pytest.raises(SystemExit, match="survey rules or assets changed"):
        run([survey])
    record(rules)
    places = tmp_path / "eavs_geo_bridge.parquet"
    places.write_bytes(survey_bytes("eavs_geo_bridge"))
    (data / "eavs_geo_bridge.parquet").unlink()
    with pytest.raises(SystemExit, match="made no eavs_geo_bridge.parquet"):
        run([places])
    (data / "eavs_geo_bridge.parquet").touch()
    record(rules)
    (data / "survey_parts.parquet").unlink()
    with pytest.raises(SystemExit, match="survey_parts was not built"):
        run([survey])
    assert not list(storage.root.iterdir())
    (data / "survey_parts.parquet").touch()
    assert run([survey]) == "a" * 64


def test_going_back_keeps_a_way_to_return(tmp_path):
    storage, built, inputs = stage_release(tmp_path)
    run = partial(publish.publish, storage, built, tmp_path / "release", inputs=inputs)
    run()
    earlier = storage.get_bytes(publish.POINTER)
    (built / "dim_state.parquet").write_bytes(state_bytes(version="later"))
    made = answers.finished(built, contracts=inputs.contracts)
    (built / answers.FINISHED).write_text(json.dumps(made))
    prior = run()
    live = storage.get_bytes(publish.POINTER)
    assert live != earlier
    publish.restore(storage, prior)
    assert storage.get_bytes(publish.POINTER) == earlier
    assert storage.get_bytes(publish.saved_pointer(json.loads(live)["release_id"])) == live
    assert json.loads(storage.online.get_bytes(publish.POINTER))["release_id"] == "a" * 64


def test_plain_wording_replaces_the_technical_name_once():
    contract = {"description": {"purpose": "Technical."}, "schema": [{"name": "t"}]}
    table = {"contract_object": "t", "title": "t", "contract": contract}
    words = {"title": "Plain name", "description": "Plain text.", "row_meaning": "One place."}
    publish.add_wording([table], {"t": words | {"description": "First try."}})
    publish.add_wording([table], {"t": words})  # a later release starts from the plain wording
    assert table["title"] == contract["schema"][0]["businessName"] == "Plain name"
    assert contract["description"] == {"purpose": "Plain text.", "usage": "Technical."}


def test_a_question_gets_plain_words_and_its_tables_own_names():
    questions = json.loads((publish.ROOT / "questions.json").read_text())
    assert not re.search(r"\bMart\b|kill-gate|Manski|\w_\w", json.dumps(list(questions.values())))
    old = {"id": "guide-polling-access-waits", "question": "Old?", "reviewedOn": "2026-12-23"}
    links = [
        {"label": "Mart 4", "purpose": "Mart.", "target": {"datasetId": name}}
        for name in ("waits", "elsewhere")
    ]
    guide = old | {"links": links}
    table = {"catalog_id": "waits", "title": "Waits", "description": "How long people waited."}
    discovery = {"guides": [guide], "records": []}
    descriptor = {
        "tables": [table],
        "extensions": {"urn:ddk:publisher:discovery": discovery},
    }
    publish.ask_plainly(descriptor, questions)
    assert guide == old | questions[old["id"]] | {"links": links}
    assert [link["label"] for link in links] == ["Waits", "Mart 4"]
    assert links[0]["purpose"] == "How long people waited."
    guide["id"] = "guide-new"
    with pytest.raises(KeyError, match="guide-new"):
        publish.ask_plainly(descriptor, questions)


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


def test_links_and_places_get_plain_words():
    plain = json.loads((publish.ROOT / "plain_words.json").read_text())["catalog"]
    for text in plain.values():
        assert not re.search(
            r"foreign key|NULL|[Nn]ullable|FIPS|\bPK\b|EAVS|dim_|PASS|cycle", text
        ), text
    assert plain.keys().isdisjoint(plain.values())
    old, place = "Foreign key to single-PK dim_state.", next(key for key in plain if "PASS" in key)
    links = [{"meaning": old}, {"meaning": "The state's audit laws."}]
    records = [{"coverage": {"geography": place}}, {"coverage": {"geography": "Utah"}}, {}]
    descriptor = {
        "relationships": links,
        "extensions": {publish_catalog.DISCOVERY: {"records": records}},
    }
    publish_catalog.use_plain_catalog(descriptor, plain)
    assert [link["meaning"] for link in links] == [plain[old], "The state's audit laws."]
    assert [record.get("coverage") for record in records] == [
        {"geography": plain[place]},
        {"geography": "Utah"},
        None,
    ]


def test_a_reworded_contract_keeps_its_plain_words():
    """The list finds a text by its exact words, so a change in the contract would undo it."""
    plain = json.loads((publish.ROOT / "plain_words.json").read_text())
    for_analysts = re.compile(
        r"UOCAVA|[Ss]tate-year|matched-coverage|pairwise|BIRDIE|NULL|non-null|jurisdiction-level|quarantine|denominator"
    )
    for name, path in publish.CONTRACTS.items():
        table = {"contract_object": name, "contract": json.loads(path.read_text())}
        publish.use_plain_words([table], plain)
        for column in table["contract"]["schema"][0]["properties"]:
            text = column.get("description") or ""
            assert not for_analysts.search(text), f"{name}.{column['name']}: {text}"


def test_every_table_has_a_name_of_its_own_warnings_and_known_sources():
    words = json.loads((publish.ROOT / "wording.json").read_text())
    sources = json.loads((publish.ROOT / "publishers.json").read_text())
    # The contracts of the survey tables, and so their names, are in `sources/`.
    added = json.loads((publish.ROOT / "catalog.json").read_text())["added"]
    published = publish.CONTRACTS.keys() | added.keys() | set(publish.SURVEY_TABLES)
    assert published <= words.keys()
    # The new election archives have their own reader copy in the catalog.
    archives = set(ARCHIVES)
    copy_fields = {"title", "description", "row_meaning"}
    for name, entry in words.items():
        if name in published and name not in archives:
            assert copy_fields.isdisjoint(entry), name
        else:
            assert all(entry[field].strip() for field in copy_fields), name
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


def test_election_archive_copy_reaches_the_catalog_without_changing_table_keys():
    words = json.loads((publish.ROOT / "wording.json").read_text())
    sources = json.loads((publish.ROOT / "publishers.json").read_text())
    plain = json.loads((publish.ROOT / "plain_words.json").read_text())
    internal = re.compile(r"forensics|\w+_\w+", re.IGNORECASE)
    for name in ARCHIVES:
        contract = publish.public_contract(name)
        table = {"contract_object": name, "catalog_id": name, **publish.described_by(contract)}
        record = {"target": {"datasetId": name}}
        descriptor = {
            "tables": [table],
            "extensions": {"urn:ddk:publisher:discovery": {"records": [record]}},
        }
        publish.add_wording([table], words)
        publish.add_sources(descriptor, words, sources)
        publish.drop_placeholders([table])
        publish.use_plain_words([table], plain)
        assert table["contract_object"] == name
        assert table["title"] == contract["schema"][0]["businessName"] == words[name]["title"]
        assert (
            table["description"] == contract["description"]["purpose"] == words[name]["description"]
        )
        assert table["row_meaning"] == words[name]["row_meaning"]
        descriptions = {
            col["name"]: col["description"] for col in contract["schema"][0]["properties"]
        }
        for text in (*descriptions.values(), record["technicalNotes"]):
            assert text.strip() and not internal.search(text), (name, text)

        if name == "enr_ballot_mode_county_summary":
            for text in (descriptions["all_precincts_reported"], record["technicalNotes"]):
                assert "precinct" in text and "report" in text
                assert "does not show whether officials certified" in text
        if name == "silver_election_data_coverage":
            flag = descriptions["enr_all_precincts_reported"]
            assert "all archived results" in flag and "precinct" in flag and "report" in flag
            assert "does not show whether officials certified" in flag


def test_a_new_table_gets_a_place_in_the_catalog():
    contract = publish.public_contract("survey_place_codes")  # read by ddk, so it has more in it
    assert not contract.keys() & {"servers"}
    assert not contract["schema"][0].keys() & {"quality", "customProperties"}
    assert "transformLogic" not in json.dumps(contract)
    contract["schema"][0]["dataGranularityDescription"] = "One office."
    contract["schema"][0]["properties"] = [
        {"name": "Year", "physicalType": "Int64", "primaryKey": True, "primaryKeyPosition": 2},
        {"name": "office", "physicalType": "Utf8", "primaryKey": True, "primaryKeyPosition": 1},
        {"name": "votes", "physicalType": "Int64"},
        {"name": "code", "physicalType": "Utf8", "unique": True},
    ]
    add = partial(publish.add_tables, load_contract=lambda name: contract)
    old = {"table_name": "old-table", "contract_object": "old_table", "title": "Old table"}
    old |= {
        "catalog_id": "urn:x:dataset:old-table",
        "layer": "linked",
        "origin": "model",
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
    add(descriptor, concepts, added)
    table = descriptor["tables"][1]
    assert (table["catalog_id"], table["layer"]) == ("urn:x:dataset:new-table", "linked")
    assert (table["title"], table["row_meaning"]) == (contract["name"], "One office.")
    assert table["contract"]["tags"] == ["waits"]
    assert descriptor["extensions"]["urn:ddk:publisher:discovery"]["records"][1] == {
        "target": {"datasetId": "urn:x:dataset:new-table", "kind": "dataset"},
        "updateFrequency": "Yearly",
        "topics": [waits],
    }
    keys = [publish.field_names(key["fields"]) for key in descriptor["identities"][1:]]
    assert keys == [["office", "Year"], ["code"]]
    [link] = descriptor["relationships"]
    assert link["id"] == "urn:x:relationship:new-table-to-old-table-office"
    assert descriptor["derivations"] == [{"downstream": "new-table", "upstream": "old-table"}]
    assert [len(concept["fields"]) for concept in concepts] == [2, 1]
    # The next release finds it in the catalog and leaves it there.
    add(descriptor, concepts, added)
    assert (len(descriptor["tables"]), len(descriptor["identities"])) == (2, 3)
    assert table["origin"] == "model"
    # `catalog.json` can say that a table is made in another way, also once the catalog has it.
    added["new_table"]["origin"] = "rule"
    add(descriptor, concepts, added)
    assert (table["origin"], old["origin"]) == ("rule", "model")


def test_each_new_table_is_built_here_and_links_by_a_column_that_it_has():
    for name, place in publish.SETTINGS["added"].items():
        columns = {column["name"] for column in publish.contract_columns(name)}
        assert place["links"].keys() <= columns, name
        assert name not in publish.SETTINGS["retired"], name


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

    def abroad(source: str, column: str) -> dict:
        return link(source, "x", column) | {"target": {"catalog": "other", **column_of_x}}

    column_of_x = {"dataset": "x", "paths": [[{"field": "a column of its own"}]]}
    ports = [{"contractId": "contract:old"}, {"contractId": "contract:kept"}]
    records = [{"target": {"datasetId": "id:old"}}, {"target": {"datasetId": "id:kept"}}]
    kept, far = link("kept", "place", "code"), abroad("kept", "code")
    descriptor = {
        "tables": [table("old", "code"), table("kept", "code"), table("place", "code", "name")],
        "identities": [{"dataset": "old-alias"}, {"dataset": "kept-alias"}],
        # The others are of the table that goes, or about a column that the table no longer has.
        "relationships": [
            link("old", "place", "code"),
            kept,
            link("kept", "place", "name"),
            abroad("old", "code"),
            far,
            abroad("kept", "name"),
        ],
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
    assert descriptor["relationships"] == [kept, far]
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


def test_a_change_needs_a_reason_written_for_the_live_file(tmp_path):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    new, old = tmp_path / "t.parquet", tmp_path / "online" / "t"
    for path, ballots in ((old, [100, 90]), (new, [100, None])):
        rows = {"State_Abbr": ["OH", "PA"], "Year": [2024, 2024], "ballots": ballots}
        pq.write_table(pa.table(rows), path)
    expected_path = tmp_path / "expected.json"
    compare = partial(publish.unexpected_changes, expected_path=expected_path)

    def found(expected: dict) -> list[str]:
        expected_path.write_text(json.dumps(expected))
        return compare(storage, {"t": [{"remote_key": "t"}]}, [new], {})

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
    expected_path.write_text(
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
    same_err = compare(storage, {"t": [{"remote_key": "t"}]}, [same], {})
    assert any("IMPACT-DATA-ACCEPT-UNUSED" in line for line in same_err)
    expected_path.write_text(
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
    exp_err = compare(storage, {"t": [{"remote_key": "t"}]}, [same], {})
    assert any("IMPACT-DATA-ACCEPT-EXPIRED" in line for line in exp_err)


def test_one_changed_number_needs_a_reason(tmp_path):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    new, old = tmp_path / "dim_state.parquet", tmp_path / "online" / "t"
    expected_path = tmp_path / "expected.json"
    compare = partial(publish.unexpected_changes, expected_path=expected_path)
    expected_path.write_text("{}")
    key = [c["name"] for c in publish.contract_columns("dim_state") if c.get("primaryKey")]
    for path, number in ((old, 100), (new, 101)):
        rows = {name: [f"{i}" for i in range(50)] for name in key} | {
            "places": [number] + [100] * 49
        }
        pq.write_table(pa.table(rows), path)
    [_, line] = compare(storage, {"dim_state": [{"remote_key": "t"}]}, [new], {})
    assert "IMPACT-DATA-CHANGED: places" in line and "100 is now 101" in line


def test_two_places_that_trade_numbers_need_a_reason(tmp_path):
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
    expected_path = tmp_path / "expected.json"
    compare = partial(publish.unexpected_changes, expected_path=expected_path)
    expected_path.write_text("{}")
    for path, ballots in ((old, [100, 90]), (new, [90, 100])):
        rows = {"eavs_row_id": ["a", "b"], "State_Abbr": ["OH", "OH"], "Year": [2024, 2024]}
        pq.write_table(pa.table(rows | {"ballots": ballots}), path)
    live = {"made_elsewhere": [{"remote_key": "t"}]}
    found = compare(storage, live, [new], keys)
    assert "IMPACT-DATA-CHANGED: ballots" in found[1]


def test_a_table_with_a_new_key_is_still_compared_row_by_row(tmp_path):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    new, old = tmp_path / "dim_state.parquet", tmp_path / "online" / "t"
    expected_path = tmp_path / "expected.json"
    compare = partial(publish.unexpected_changes, expected_path=expected_path)
    expected_path.write_text("{}")
    key = publish.field_names(publish.key_fields("dim_state"))
    pq.write_table(pa.table({"office": ["a", "b", "c"], "ballots": [1, 2, 3]}), old)
    rows = {name: ["1", "2", "3", "4"] for name in key}
    rows |= {"office": ["a", "b", "c", None], "ballots": [1, 2, 4, 9]}
    pq.write_table(pa.table(rows), new)
    live, keys = {"dim_state": [{"remote_key": "t"}]}, {"dim_state": ["office"]}
    digests = {}
    found = compare(storage, live, [new], keys, digests=digests)
    assert digests == {new: table_sha256(new)}  # includes the row with no old key
    assert any("IMPACT-DATA-CHANGED: ballots" in line and "3 is now 4" in line for line in found)


def test_the_catalog_names_the_new_key_of_a_table():
    names = publish.field_names(publish.key_fields("dim_state"))
    table = {"table_name": "dim-state", "contract_object": "dim_state"}
    other = {"dataset": "dim-state", "fields": [{"path": [{"field": "another_key"}]}]}
    descriptor = {"tables": [table], "identities": [other]}
    publish.follow_keys(descriptor)
    assert publish.live_keys(descriptor) == {"dim_state": names}


def published_source(name: str) -> tuple[str, str]:
    """The address and checksum of the published table that a contract in `sources/` reads."""
    contract = json.loads((publish.ROOT / "sources" / f"{name}.json").read_text())
    [address] = [s["location"] for s in contract["servers"] if publish.SITE in s["location"]]
    return address, address.split("/")[-2]


def test_the_checks_must_read_the_file_that_is_released():
    checked, digest = published_source("presidential_votes")
    name = Path(checked).name
    read = {name: digest, "state_rates.parquet": "never published"}
    assert publish.old_sources([[{"url": checked, "sha256": digest}]], read) == []
    address = f"{publish.SITE}/data/objects/new/{name}"
    lines = publish.old_sources([[{"url": address, "sha256": "new"}]], read)
    assert [line.split(":")[0] for line in lines] == [
        "the answer tables",
        "presidential_votes.json",
    ]


def test_the_survey_tables_go_with_the_answers_made_from_them(tmp_path):
    made = [tmp_path / f"{name}.parquet" for name in publish.SURVEY_TABLES]
    given = Path("elsewhere/policy_survey.parquet")
    assert publish.with_survey_tables([given], tmp_path) == [given]
    for file in made:
        file.touch()
    assert set(publish.with_survey_tables([given], tmp_path)) == {*made, given}
    own = Path("elsewhere/timeseries.parquet")
    assert set(publish.with_survey_tables([own], tmp_path)) == {own, *made[1:]}


def test_a_table_built_here_can_start_from_the_copy_that_it_replaces():
    contract = json.loads((publish.ROOT / "sources" / "voter_removal_scores.json").read_text())
    name = Path(contract["servers"][0]["location"]).name
    new = {"url": f"{publish.SITE}/data/objects/new/{name}", "sha256": "new"}
    assert publish.old_sources([[new]], {}) == []


def test_old_sources_flags_stale_objects_url_even_for_built_table(tmp_path):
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
    new = {"url": f"{publish.SITE}/data/objects/new/dim_state.parquet", "sha256": "new"}
    assert publish.old_sources([[new]], {}, root=tmp_path)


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
    checked, digest = published_source("presidential_votes")
    live, local = {"url": checked, "sha256": digest}, f"cleaned/{Path(checked).name}"
    assert publish.old_sources([[live]], {local: digest}) == []
    stale = publish.old_sources([[live]], {local: "0" * 64})
    assert len(stale) == 1
    assert local in stale[0]


def test_read_main_inputs_sha256_round_trips_into_unchecked_survey(tmp_path):
    import io

    survey = tmp_path / "timeseries.parquet"
    buf = io.BytesIO()
    pq.write_table(pa.table({"a": ["1"]}), buf)
    survey.write_bytes(buf.getvalue())
    asked = {
        "downloads": str(tmp_path / "dl"),
        "refresh": False,
        "files": [
            {
                "table": "survey_filed",
                "server": {"location": str(survey)},
                "read": {"format": "parquet"},
            }
        ],
    }
    result = subprocess.run(
        [sys.executable, str(publish.ROOT / "read.py")],
        input=json.dumps(asked),
        capture_output=True,
        text=True,
        check=True,
    )
    [item] = json.loads(result.stdout)["files"]
    data = tmp_path / "out"
    data.mkdir()
    (data / "survey_filed.downloads.json").write_text(json.dumps([item["record"]]))
    shutil.copy(survey, data)
    for contract in (publish.ROOT / "sources").glob("survey_*.json"):
        (data / f"{contract.stem}.parquet").touch()
    (data / "split_cities.parquet").touch()
    for name in publish.SURVEY_TABLES:
        (data / f"{name}.parquet").touch()
    assert publish.unchecked_survey(survey, data) == []


def test_max_affected_and_key_migration_guards(tmp_path):
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    expected_path = tmp_path / "expected.json"
    compare = partial(publish.unexpected_changes, expected_path=expected_path)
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
    expected_path.write_text(json.dumps({"t": held | {"accept": [cap_rule]}}))
    cap_err = compare(storage, {"t": [{"remote_key": "t"}]}, [new], {})
    assert any("exceeding max_affected=1" in line for line in cap_err)

    # Missing old key columns and unfiltered group failure on key migration must fail closed.
    k_old, k_new = tmp_path / "online" / "d", tmp_path / "dim_state.parquet"
    pq.write_table(pa.table({"old_id": ["a"], "Year": [2024], "ballots": [10]}), k_old)
    key = publish.field_names(publish.key_fields("dim_state"))
    pq.write_table(
        pa.table({name: ["1"] for name in key} | {"Year": [2024], "ballots": [10]}), k_new
    )
    expected_path.write_text("{}")
    miss_err = compare(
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
    mig_err = compare(
        storage, {"dim_state": [{"remote_key": "d"}]}, [k_new], {"dim_state": ["old_id"]}
    )
    assert any("unfiltered group changes" in line for line in mig_err)


def test_publish_copies_blocks_put_once_on_schema_parity_failure(tmp_path):
    storage, built, inputs = stage_release(tmp_path)
    (built / "dim_state.parquet").write_bytes(state_bytes(wrong_schema=True))
    with pytest.raises(CatalogError, match="schema parity failed"):
        publish.publish_copies(storage, built, tmp_path / "out", [], {}, inputs=inputs)
    assert not list(storage.root.iterdir())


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


@pytest.mark.parametrize(
    ("gate", "message"),
    [
        ("old_sources", "read another version"),
        ("wrong_rows", "Ohio is wrong"),
        ("unexpected_changes", "orphan entry"),
        ("connect_tables", "No link reaches"),
    ],
)
def test_nothing_is_uploaded_when_a_check_finds_something(tmp_path, gate, message):
    storage, built, inputs = stage_release(tmp_path)
    if gate == "old_sources":
        record = built / answers.FINISHED
        made = json.loads(record.read_text()) | {"read": {"dim_state.parquet": "stale"}}
        record.write_text(json.dumps(made))
    elif gate == "wrong_rows":
        inputs = replace(inputs, check_rows=lambda _: ["Ohio is wrong"])
    elif gate == "unexpected_changes":
        (tmp_path / "expected_changes.json").write_text('{"orphan": {}}')
    elif gate == "connect_tables":
        inputs = replace(inputs, settings=inputs.settings | {"linked": []})

    online = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    with pytest.raises(SystemExit, match=message):
        publish.publish(storage, built, tmp_path / "release", inputs=inputs)
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == online


def test_publish_refuses_split_brain_built_survey_digest(tmp_path):
    storage, built, inputs = stage_release(tmp_path, survey=True)
    record = built / answers.FINISHED
    made = json.loads(record.read_text()) | {"built": {"timeseries.parquet": "stale-built-sha"}}
    record.write_text(json.dumps(made))
    with pytest.raises(SystemExit, match="timeseries.parquet stale-built-sha"):
        publish.publish(storage, built, tmp_path / "release", inputs=inputs)
    assert not list(storage.root.iterdir())
    made = json.loads(record.read_text()) | {"built": "not-a-dict"}
    record.write_text(json.dumps(made))
    with pytest.raises(SystemExit, match="finished build"):
        publish.publish(storage, built, tmp_path / "release", inputs=inputs)
    assert not list(storage.root.iterdir())
