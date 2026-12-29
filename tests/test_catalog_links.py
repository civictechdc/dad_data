"""How a release connects its tables, without a network: shared meanings, links and other catalogs."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from ddk.catalog_access import CatalogError
from ddk.catalog_delivery import load_catalog_artifacts
from ddk.documents import CodedError
from ddk.publication import (
    POINTER_SCHEMA_VERSION,
    RemoteDestination,
    build_external_generation_bundle,
)
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import catalog_links
import publish

SETTINGS = publish.SETTINGS
PEER = "https://peer.example/ddk-catalogs/peer/"
PINS = {name: {"id": peer["id"]} for name, peer in SETTINGS["peers"].items()}
STATE_LINK = {
    "table": "alfin_state_benchmarks",
    "to": "dim_state",
    "cardinality": "many_to_one",
    "meaning": "The state.",
}
METHODS = "cvr_county_ballot_method_summary"
FORENSICS = "cvr_county_forensics_summary"
RESULTS = "enr_ballot_mode_county_summary"
COVERAGE = "silver_election_data_coverage"
RATE = "urn:ddk:eavs:concept:all-contest-cvr-residual-vote-rate"


def linked_tables() -> dict:
    """A release with every table that the settings link, and no links yet."""
    linked = {name for item in SETTINGS["linked"] for name in (item["table"], item["to"])}
    linked |= {item["table"] for peer in SETTINGS["peers"].values() for item in peer["links"]}
    tables = [{"contract_object": n, "table_name": n.replace("_", "-")} for n in sorted(linked)]
    return {"project_id": "urn:x:project", "tables": tables, "relationships": []}


def test_reconciliation_links_use_the_full_ballot_and_coverage_keys():
    descriptor = linked_tables()
    catalog_links.add_links(descriptor, SETTINGS["linked"])
    aliases = catalog_links.table_aliases(descriptor)
    links = {
        link["target"]["dataset"]: link
        for link in descriptor["relationships"]
        if link["source"]["dataset"] == aliases["stage_reconciliation_county"]
    }
    assert links.keys() == {aliases[FORENSICS], aliases[COVERAGE]}
    for target in (FORENSICS, COVERAGE):
        link = links[aliases[target]]
        assert link["cardinality"] == "many_to_one"
        key = [field["path"] for field in publish.key_fields(target)]
        assert link["source"]["paths"] == link["target"]["paths"] == key


def test_columns_keep_their_shared_meaning_when_a_table_is_replaced():
    column = {"name": "Year"}
    tables = [{"table_name": "t", "contract": {"schema": [{"properties": [column]}]}}]
    fields = [
        {"dataset": "t", "path": [{"field": "Year"}]},
        {"dataset": "t", "path": [{"field": "a column that is gone"}]},
    ]
    catalog_links.with_concepts(
        tables,
        [
            {"concept": "urn:x:year", "conceptKind": "identifier", "fields": fields},
            {
                "concept": "urn:x:peer-year",
                "conceptKind": "identifier",
                "fields": [fields[0] | {"catalog": "peer"}],
            },
        ],
    )
    assert [item["value"] for item in column["customProperties"]] == ["urn:x:year", "identifier"]


@pytest.mark.parametrize("canonical_first", [False, True])
def test_columns_with_two_names_for_one_meaning_get_one(canonical_first):
    kept = "urn:ddk:eavs:concept:race-taxonomy-vintage"
    entry = SETTINGS["concepts"][kept]
    [old] = entry["replaces"]

    def concept(name: str, table: str, kind: str = "attribute") -> dict:
        fields = [{"dataset": table, "path": [{"field": "vintage"}]}]
        return {"concept": name, "conceptKind": kind, "description": name, "fields": fields}

    canonical = concept(kept, "b") | {
        "exactMatch": ["urn:x:canonical", "urn:x:shared"],
        "closeMatch": ["urn:x:near-canonical"],
    }
    alias = concept(old, "a") | {
        "exactMatch": ["urn:x:shared"],
        "closeMatch": "urn:x:near-alias",
    }
    other = concept("urn:x:other", "c")
    concepts = [canonical, other, alias] if canonical_first else [alias, other, canonical]
    settings = {kept: entry}
    catalog_links.merge_concepts(concepts, settings)
    merged = {item["concept"]: item for item in concepts}
    assert merged.keys() == {kept, "urn:x:other"} and merged["urn:x:other"] is other
    new = [table.replace("_", "-") for table in entry["also"]]
    assert [field["dataset"] for field in merged[kept]["fields"]] == (
        ["b", "a", *new] if canonical_first else ["a", "b", *new]
    )
    assert merged[kept]["description"] == entry["description"]
    assert merged[kept]["exactMatch"] == ["urn:x:canonical", "urn:x:shared"]
    assert merged[kept]["closeMatch"] == ["urn:x:near-alias", "urn:x:near-canonical"]
    # The next release starts from the merged one and changes nothing.
    again = deepcopy(concepts)
    catalog_links.merge_concepts(again, settings)
    assert again == concepts
    with pytest.raises(ValueError, match="another kind"):
        catalog_links.merge_concepts(
            [concept(old, "a"), concept(kept, "b", "identifier")], {kept: entry}
        )
    with pytest.raises(ValueError, match="another kind"):
        catalog_links.merge_concepts(concepts, {kept: {"conceptKind": "identifier"}})
    assert concepts == again


def test_legacy_and_new_concept_settings_work_in_one_release():
    concepts = [{"concept": RATE, "conceptKind": "attribute", "fields": []}]
    new = "urn:x:trust-lane"
    settings = {
        RATE: SETTINGS["concepts"][RATE],
        new: {"conceptKind": "attribute", "also": {FORENSICS: "trust_lane"}},
    }
    catalog_links.merge_concepts(concepts, settings)
    assert {row["concept"]: row["fields"] for row in concepts} == {
        RATE: [
            {
                "dataset": "cvr-county-forensics-summary",
                "path": [{"field": "all_contests_residual_vote_rate"}],
            }
        ],
        new: [{"dataset": "cvr-county-forensics-summary", "path": [{"field": "trust_lane"}]}],
    }


def test_every_added_concept_field_exists_in_its_contract():
    assigned = set()
    for entry in SETTINGS["concepts"].values():
        for table, column in entry.get("also", {}).items():
            assert column in {item["name"] for item in publish.contract_columns(table)}, table
            assert (table, column) not in assigned
            assigned.add((table, column))


def test_refspec_authorities_preserve_the_existing_removal_fields():
    name = "urn:ddk:eavs:concept:nvra-removal-nonvoting-a12e"
    fields = [{"dataset": "timeseries", "path": [{"field": "remov_novote"}]}]
    concepts = [{"concept": name, "conceptKind": "attribute", "fields": deepcopy(fields)}]
    catalog_links.merge_concepts(concepts, SETTINGS["concepts"])
    authorities = {
        c["concept"]: c
        for c in concepts
        if any(
            uri.startswith("urn:ref:federal-register-agency:") for uri in c.get("closeMatch", [])
        )
    }
    assert len(authorities) == 6
    assert authorities[name]["fields"] == fields
    assert all(c["conceptKind"] == "attribute" and c["fields"] for c in authorities.values())
    assert SETTINGS["peers"]["refspec"]["id"] == "urn:refspec:catalog:public"
    assert SETTINGS["peers"]["refspec"]["links"] == []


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
        for old in entry.get("replaces", []):
            assert written(kept), "the search finds the name that is in use"
            assert not written(old), old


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


def test_county_links_respect_geography_vintage_and_the_full_mail_key():
    descriptor = linked_tables()
    catalog_links.add_links(descriptor, SETTINGS["linked"])
    links = descriptor["relationships"]
    assert {
        r["target"]["dataset"]: r["source"]["when"]
        for r in links
        if r["source"]["dataset"] == "usda-ers-ersct-2025"
    } == {
        "dim-county-2022": {"field": "geo_vintage", "equals": "2022_modern"},
        "dim-county-2020": {"field": "geo_vintage", "equals": "2020_legacy"},
    }
    [mail] = [r for r in links if r["target"]["dataset"] == "usps-spm-county-rollup"]
    assert mail["source"] == catalog_links.columns_of(
        "usps-spm-zcta3", ["Year", "week", "mail_class", "primary_county_fips_2022"]
    )
    assert mail["target"]["paths"] == [
        f["path"] for f in publish.key_fields("usps_spm_county_rollup")
    ]
    assert mail["cardinality"] == "many_to_one"


def test_only_the_canonical_jurisdiction_id_is_a_unique_target():
    descriptor = linked_tables()
    catalog_links.add_links(descriptor, SETTINGS["linked"])
    links = [
        r for r in descriptor["relationships"] if r["target"]["dataset"] == "dim-vcu-jurisdiction"
    ]
    assert len(links) == 5
    [canonical] = [r for r in links if r["cardinality"] == "many_to_one"]
    assert canonical["source"] == catalog_links.column_of("eavs-geo-bridge", "canonical_geo_id")
    assert canonical["target"]["paths"] == canonical["source"]["paths"]
    assert {
        r["source"]["dataset"]
        for r in links
        if r["cardinality"] == "many_to_many"
        and r["target"]["paths"] == [[{"field": "fips_10_digit"}]]
    } == {
        "timeseries",
        "eavs-geo-bridge",
        "transparency-scorecard-jurisdiction",
        "verified-voting-2024",
    }


def test_link_ids_distinguish_field_boundaries_and_both_ends():
    descriptor = linked_tables()
    single = STATE_LINK | {"column": "a_b_c", "to_column": "x"}
    pair = STATE_LINK | {"columns": ["a_b", "c"], "to_columns": ["x", "y"]}
    specs = [
        single,
        pair,
        pair | {"columns": ["a", "b_c"]},
        pair | {"to_columns": ["y", "x"], "when": {"Year": 2024}},
        pair | {"columns": ["a,b", "c"]},
        pair | {"columns": ["a", "b,c"]},
    ]
    catalog_links.add_links(descriptor, [*specs, pair])
    links = descriptor["relationships"]
    assert len(links) == len({item["id"] for item in links}) == len(specs)
    assert links[0]["id"] == "urn:x:relationship:alfin-state-benchmarks-to-dim-state-a-b-c"
    assert links[1]["source"]["paths"] == [[{"field": "a_b"}], [{"field": "c"}]]
    assert links[1]["target"]["paths"] == [[{"field": "x"}], [{"field": "y"}]]
    catalog_links.add_links(descriptor, reversed(specs))
    assert len(links) == len(specs)
    with pytest.raises(ValueError, match="already links different columns"):
        catalog_links.add_links(descriptor, [single | {"to_column": "y"}])


@pytest.mark.parametrize(
    "keys, error",
    [
        ({"column": "a", "to_column": "b", "columns": ["a"], "to_columns": ["b"]}, "mix"),
        ({"column": "a", "to_columns": ["b"]}, "mix"),
        ({"columns": ["a"], "to_column": "b"}, "mix"),
        ({"columns": [], "to_columns": []}, "non-empty"),
        ({"columns": ["a"], "to_columns": []}, "non-empty"),
        ({"columns": ["a", "b"], "to_columns": ["c"]}, "length"),
        ({"columns": ["a"], "to_columns": ["x"]}, "at least two"),
        ({"columns": ["a", "a"], "to_columns": ["x", "y"]}, "duplicate column names in columns"),
        ({"columns": ["a", "b"], "to_columns": ["x", "x"]}, "duplicate column names in to_columns"),
        ({"columns": "ab", "to_columns": ["x", "y"]}, "list"),
        ({"columns": ["a"]}, "to_columns"),
        ({"column": "a"}, "column name"),
        ({"column": " a", "to_column": "x"}, "whitespace"),
        ({"columns": ["a", "b"], "to_columns": ["x", "y "]}, "whitespace"),
        ({"columns": ["a", "b"], "to_columns": ["x", " "]}, "column name"),
    ],
)
def test_invalid_keys_stop_a_release(keys: dict, error: str):
    descriptor = linked_tables()
    with pytest.raises(ValueError, match=error):
        catalog_links.add_links(descriptor, [STATE_LINK | keys])
    assert descriptor["relationships"] == []


@pytest.mark.parametrize("side", ["when", "to_when"])
@pytest.mark.parametrize(
    "guard",
    [
        None,
        {},
        "Year",
        {"": 2024},
        {" Year": 2024},
        {2024: "Year"},
        {"Year": 2024.0},
        {"Year": [2024]},
    ],
)
def test_invalid_guards_stop_a_release(side, guard):
    descriptor = linked_tables()
    spec = STATE_LINK | {"column": "State_Abbr", "to_column": "State_Abbr", side: guard}
    valid = STATE_LINK | {"column": "state_name", "to_column": "state_name"}
    with pytest.raises(ValueError, match=side):
        catalog_links.add_links(descriptor, [valid, spec])
    assert descriptor["relationships"] == []


@pytest.mark.parametrize("existing, replacement", [(None, True), (True, None), (True, 1)])
def test_a_carried_link_cannot_change_its_guard(existing, replacement):
    descriptor = linked_tables()
    spec = STATE_LINK | {"column": "State_Abbr", "to_column": "State_Abbr"}
    guards = [
        {"to_when": {"is_current": value}} if value is not None else {}
        for value in (existing, replacement)
    ]
    catalog_links.add_links(descriptor, [spec | guards[0]])
    before = deepcopy(descriptor["relationships"])
    with pytest.raises(ValueError, match="different conditions"):
        catalog_links.add_links(descriptor, [spec | guards[1]])
    assert descriptor["relationships"] == before


@pytest.mark.parametrize("carried_is_guarded", [False, True])
def test_a_different_relationship_id_cannot_bypass_a_guard(carried_is_guarded):
    descriptor = linked_tables()
    spec = STATE_LINK | {"column": "State_Abbr", "to_column": "State_Abbr"}
    guarded = spec | {"when": {"Year": 2024}}
    carried, configured = (guarded, spec) if carried_is_guarded else (spec, guarded)
    catalog_links.add_links(descriptor, [carried])
    descriptor["relationships"][0]["id"] = "urn:x:relationship:old-state-link"
    before = deepcopy(descriptor["relationships"])
    with pytest.raises(ValueError, match="old-state-link.*same endpoints"):
        catalog_links.add_links(descriptor, [configured])
    assert descriptor["relationships"] == before


@pytest.fixture
def wave_g2() -> dict:
    """A release with the district table's existing concept and state link, plus the new tables."""
    district = "mart_8_cd_rollups_cvr_forensics"
    tables = [
        publish.described_by(publish.public_contract(name))
        | {
            "contract_object": name,
            "table_name": name.replace("_", "-"),
            "members": [{"sha256": None}],
        }
        for name in (METHODS, FORENSICS, RESULTS, COVERAGE, district, "dim_state")
    ]
    fields = [
        {
            "dataset": "mart-8-cd-rollups-cvr-forensics",
            "path": [{"field": "cvr_residual_vote_rate"}],
        }
    ]
    concepts = [{"concept": RATE, "conceptKind": "attribute", "fields": fields}]
    catalog_links.merge_concepts(concepts, SETTINGS["concepts"])
    catalog_links.merge_concepts(concepts, SETTINGS["concepts"])
    assert len(concepts[0]["fields"]) == 2
    descriptor = {"project_id": "urn:x:project", "tables": tables, "relationships": []}
    state = STATE_LINK | {"table": district, "column": "State_Abbr", "to_column": "State_Abbr"}
    catalog_links.add_links(descriptor, [state])
    links = [item for item in SETTINGS["linked"] if item["table"] in {METHODS, FORENSICS, RESULTS}]
    assert catalog_links.connect_tables(descriptor, {"linked": links, "peers": {}}, {}) == []
    catalog_links.with_concepts(tables, concepts)
    return descriptor


def _build_bundle(
    descriptor: dict,
    tmp_path: Path,
    *,
    audience: str = "public",
    peer_catalogs: dict[str, Path] | None = None,
):
    files = {}
    for table in descriptor["tables"]:
        columns = table["contract"]["schema"][0]["properties"]
        schema = pa.schema([(c["name"], pa.type_for_alias(c["physicalType"])) for c in columns])
        file = tmp_path / f"{table['contract_object']}.parquet"
        pq.write_table(schema.empty_table(), file)
        files |= publish.replace_file(table, file)
    return build_external_generation_bundle(
        descriptor=descriptor,
        destination=RemoteDestination(**publish.DESTINATION),
        output_dir=tmp_path / "release",
        local_parquet_paths=files,
        peer_catalogs=peer_catalogs,
        audience=audience,
    )


def build_catalog(
    descriptor: dict,
    tmp_path: Path,
    *,
    audience: str = "public",
    peer_catalogs: dict[str, Path] | None = None,
) -> dict:
    """Let DDK validate the real contracts against local Parquet schemas and read back the catalog."""
    bundle = _build_bundle(descriptor, tmp_path, audience=audience, peer_catalogs=peer_catalogs)
    loaded = load_catalog_artifacts(
        bundle.catalog_dir, expected_lock_sha256=bundle.lock_sha256, audience=audience
    )
    assert loaded.report["decision"] == "passed"
    return loaded.catalog


def test_wave_g2_catalog_links_and_shared_residual_rate(wave_g2, tmp_path):
    catalog = build_catalog(wave_g2, tmp_path)
    [shared] = [entry for entry in catalog["concepts"] if entry["concept"] == RATE]
    assert shared["description"] == SETTINGS["concepts"][RATE]["description"]
    assert {(f["dataset"], f["path"][0]["field"]) for f in shared["fields"]} == {
        ("cvr-county-forensics-summary", "all_contests_residual_vote_rate"),
        ("mart-8-cd-rollups-cvr-forensics", "cvr_residual_vote_rate"),
    }
    aliases = catalog_links.table_aliases(wave_g2)
    expected = {
        (METHODS, FORENSICS),
        (FORENSICS, COVERAGE),
        (METHODS, COVERAGE),
        (RESULTS, COVERAGE),
    }
    pairs = {
        (item["source"]["dataset"], item["target"]["dataset"]): item
        for item in catalog["relationships"]
        if len(item["source"]["paths"]) > 1
    }
    assert pairs.keys() == {(aliases[src], aliases[dst]) for src, dst in expected}
    for src, dst in expected:
        item = pairs[aliases[src], aliases[dst]]
        assert item["cardinality"] == "many_to_one"
        key = [field["path"] for field in publish.key_fields(dst)]
        assert item["source"]["paths"] == item["target"]["paths"] == key


@pytest.mark.parametrize("year", [2024, "2024"], ids=["integer-year", "string-year"])
def test_local_link_guards_survive_catalog_build(wave_g2, tmp_path, year):
    [spec] = [
        item for item in SETTINGS["linked"] if item["table"] == METHODS and item["to"] == FORENSICS
    ]
    source, target = (name.replace("_", "-") for name in (METHODS, FORENSICS))
    name = catalog_links.link_id(wave_g2, source, target, (spec["columns"], spec["to_columns"]))
    wave_g2["relationships"] = [item for item in wave_g2["relationships"] if item["id"] != name]
    guarded = spec | {
        "when": {"Year": year},
        "to_when": {"trust_lane": "official", "reconciled_vs_official": True},
    }
    catalog_links.add_links(wave_g2, [guarded])
    if isinstance(year, str):
        with pytest.raises(CatalogError, match="CATALOG-KEY-TYPE"):
            build_catalog(wave_g2, tmp_path)
        return

    catalog = build_catalog(wave_g2, tmp_path)
    [relationship] = [item for item in catalog["relationships"] if item["id"] == name]
    key = [field["path"] for field in publish.key_fields(FORENSICS)]
    assert relationship["source"] == {
        "dataset": source,
        "paths": key,
        "when": {"field": "Year", "equals": 2024},
    }
    assert relationship["target"] == {
        "dataset": target,
        "paths": key,
        "when": {
            "all": [
                {"field": "trust_lane", "equals": "official"},
                {"field": "reconciled_vs_official", "equals": True},
            ]
        },
    }
    carried = wave_g2 | {"relationships": catalog["relationships"]}
    before = deepcopy(carried["relationships"])
    catalog_links.add_links(carried, [guarded])
    assert carried["relationships"] == before


@pytest.mark.parametrize("audience", ["public", "local"])
def test_new_concept_metadata_survives_catalog_build(wave_g2, tmp_path, audience):
    name = "urn:x:trust-lane"
    table = FORENSICS.replace("_", "-")
    metadata = {
        "conceptKind": "identifier",
        "exactMatch": ["https://example.org/vocab/source-trust"],
        "closeMatch": ["https://example.org/vocab/record-origin"],
    }
    if audience == "local":
        # DDK 0.3.4's public policy validates this template as a literal URI.
        metadata["iriTemplate"] = "https://example.org/trust-lane/{value}"
    description = "Which source supplied the ballot records."
    fields = [{"dataset": table, "path": [{"field": "trust_lane"}]}]
    settings = {
        name: metadata | {"conceptDescription": description, "also": {FORENSICS: "trust_lane"}}
    }
    concepts = []
    for _ in range(2):
        catalog_links.merge_concepts(concepts, settings)
        assert concepts == [
            metadata | {"concept": name, "description": description, "fields": fields}
        ]

    concepts[0]["canonicalUrls"] = ["https://example.org/trust-lanes"]
    catalog_links.with_concepts(wave_g2["tables"], concepts)
    [contract] = [
        table["contract"] for table in wave_g2["tables"] if table["contract_object"] == FORENSICS
    ]
    [column] = [c for c in contract["schema"][0]["properties"] if c["name"] == "trust_lane"]
    assert {p["property"]: p["value"] for p in column["customProperties"]} == metadata | {
        "concept": name,
        "conceptDescription": description,
    }

    catalog = build_catalog(wave_g2, tmp_path, audience=audience)
    [concept] = [entry for entry in catalog["concepts"] if entry["concept"] == name]
    assert {key: concept[key] for key in metadata} == metadata
    assert concept["description"] == description
    assert concept["fields"] == fields


def test_ddk_rejects_two_string_keys_in_the_wrong_order(wave_g2, tmp_path):
    paths = wave_g2["relationships"][-1]["target"]["paths"]
    paths[-2], paths[-1] = paths[-1], paths[-2]
    with pytest.raises(CatalogError, match="CATALOG-KEY-INCOMPLETE"):
        build_catalog(wave_g2, tmp_path)


@pytest.mark.parametrize("name", [METHODS, FORENSICS])
def test_losing_the_last_key_column_retires_only_the_link_that_uses_it(wave_g2, name):
    wave_g2.update(
        identities=[],
        derivations=[],
        products={},
        extensions={"urn:ddk:publisher:discovery": {"records": []}},
    )
    [table] = [t for t in wave_g2["tables"] if t["contract_object"] == name]
    schema = table["contract"]["schema"][0]
    schema["properties"] = [c for c in schema["properties"] if c["name"] != "trust_lane"]
    kept = [r for r in wave_g2["relationships"] if len(r["target"]["paths"]) != 5]
    assert len(kept) == 4
    publish.retire_tables(wave_g2, [])
    assert wave_g2["relationships"] == kept
    assert catalog_links.unlinked_tables(wave_g2) == []


def test_a_table_that_no_link_reaches_is_named():
    """Only tables linked solely to peers become unlinked when peers are cleared."""
    descriptor = linked_tables()
    everything = [table["table_name"] for table in descriptor["tables"]]
    assert catalog_links.unlinked_tables(descriptor) == everything
    assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == []
    peer_links = sum("catalog" in item["target"] for item in descriptor["relationships"])
    assert (len(descriptor["relationships"]) - peer_links, peer_links) == (25, 7)
    first = json.dumps(descriptor)
    assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == []
    assert json.dumps(descriptor) == first
    assert catalog_links.connect_tables(linked_tables(), SETTINGS | {"peers": {}}, {}) == [
        "irs-990-funder-filings-summary",
        "purcell-litigation-cases",
    ]
    descriptor["tables"].append({"contract_object": "new", "table_name": "a-table-without-a-link"})
    assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == ["a-table-without-a-link"]


def test_a_link_to_another_catalog_is_made_again_for_each_release():
    descriptor = linked_tables()
    for checksum in ("0" * 64, "1" * 64):
        pins = {
            name: {"id": peer["id"], "audience": "public", "lockSha256": checksum}
            for name, peer in SETTINGS["peers"].items()
        }
        catalog_links.add_peer_links(descriptor, SETTINGS["peers"], pins)
        assert descriptor["imports"] == pins
        assert set(descriptor["imports"]) == {
            "spicyentities",
            "refspec",
            "spicygov",
            "congressional-tech",
        }
        assert [
            (link["target"]["catalog"], link["source"]["dataset"], link["target"]["dataset"])
            for link in descriptor["relationships"]
        ] == [
            ("spicyentities", "irs-990-election-grants-2021-2025", "entity-identifiers"),
            ("spicyentities", "irs-990-funder-filings-summary", "entity-identifiers"),
            ("spicygov", "irs-990-election-grants-2021-2025", "irs-eo-bmf"),
            ("spicygov", "irs-990-funder-filings-summary", "irs-eo-bmf"),
            ("spicygov", "purcell-litigation-cases", "scdb-cases"),
            ("spicygov", "dim-state", "cisa-dotgov-domains"),
            ("spicygov", "dim-state", "openstates-people"),
        ]


def test_a_release_keeps_the_links_to_another_catalog_that_it_does_not_make():
    """The live catalog can have a link by the tax number of whoever got a grant, beside ours by the giver's."""
    descriptor = linked_tables()
    grants = "irs-990-election-grants-2021-2025"
    recipient = catalog_links.link(
        f"urn:x:relationship:{grants}-to-spicyentities-entity-identifiers-recipient-ein",
        "many_to_one",
        "The organization that got the grant.",
        catalog_links.column_of(grants, "recipient_ein"),
        {
            "catalog": "spicyentities",
            **catalog_links.column_of("entity-identifiers", "source_identifier"),
        },
    )
    descriptor["relationships"] = [recipient]
    for _ in range(2):  # the next release finds ours too, and makes them again
        assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == []
        columns = [
            (
                link["target"]["catalog"],
                link["source"]["dataset"],
                link["source"]["paths"][0][0]["field"],
            )
            for link in descriptor["relationships"]
            if "catalog" in link["target"]
        ]
        assert sorted(columns) == [
            ("spicyentities", grants, "funder_ein"),
            ("spicyentities", grants, "recipient_ein"),
            ("spicyentities", "irs-990-funder-filings-summary", "funder_ein"),
            ("spicygov", "dim-state", "State_Abbr"),
            ("spicygov", "dim-state", "State_Abbr"),
            ("spicygov", grants, "funder_ein"),
            ("spicygov", "irs-990-funder-filings-summary", "funder_ein"),
            ("spicygov", "purcell-litigation-cases", "source_case_id"),
        ]
        assert recipient in descriptor["relationships"]

    # A catalog that a release doesn't read can't be checked, so a link to it stops the release.
    descriptor["relationships"] = [
        recipient | {"target": recipient["target"] | {"catalog": "gone"}}
    ]
    with pytest.raises(ValueError, match="leads to the catalog gone. List it under `peers`"):
        catalog_links.connect_tables(descriptor, SETTINGS, PINS)


@pytest.mark.parametrize("is_reversed", [False, True])
def test_one_release_can_add_a_table_and_another_that_is_made_from_it(is_reversed):
    names = ["survey_inconsistent_numbers", "continuity_series_state"]
    added = {name: SETTINGS["added"][name] for name in (names[::-1] if is_reversed else names)}
    live = {name for place in added.values() for name in (place["like"], *place["links"].values())}
    descriptor = {
        "project_id": "urn:x:project",
        "tables": [
            {
                "contract_object": name,
                "table_name": name.replace("_", "-"),
                "catalog_id": f"urn:x:{name.replace('_', '-')}",
                "title": name,
            }
            for name in sorted(live)
        ],
        "identities": [{"dataset": name.replace("_", "-"), "fields": []} for name in sorted(live)],
        "relationships": [],
        "derivations": [],
    }
    topics = [{"id": topic} for place in added.values() for topic in place["topics"]]
    records = [
        {
            "target": {"datasetId": table["catalog_id"]},
            "topics": topics,
            "coverage": {},
            "updateFrequency": "",
        }
        for table in descriptor["tables"]
    ]
    descriptor["extensions"] = {"urn:ddk:publisher:discovery": {"records": records}}
    publish.add_tables(descriptor, [], added)
    assert {
        "downstream": "continuity-series-state",
        "upstream": "survey-inconsistent-numbers",
    } in descriptor["derivations"]
    linked = [
        (link["source"]["dataset"], link["target"]["dataset"])
        for link in descriptor["relationships"]
    ]
    assert sorted(linked) == [
        ("continuity-series-state", "dim-state"),
        ("survey-inconsistent-numbers", "dim-state"),
        ("survey-inconsistent-numbers", "timeseries"),
    ]


def test_a_tax_number_only_finds_an_organization_by_its_tax_number():
    """The other catalog keeps every kind of ID in one column, and people beside organizations."""
    descriptor = linked_tables()
    catalog_links.add_peer_links(descriptor, SETTINGS["peers"], {})
    links = [
        r for r in descriptor["relationships"] if r["target"].get("catalog") == "spicyentities"
    ]
    assert len(links) == 2
    for link in links:
        assert link["source"]["paths"] == [[{"field": "funder_ein"}]]
        assert link["target"]["dataset"] == "entity-identifiers"
        assert link["target"]["when"]["all"] == [
            {"field": "entity_kind", "equals": "organization"},
            {"field": "source_system", "equals": "ein"},
        ]
        assert "a match doesn't show that two are the same" in link["meaning"]


def test_peer_links_can_be_unguarded_or_restricted_to_one_target_value():
    descriptor = linked_tables()
    item = {
        "table": "alfin_state_benchmarks",
        "column": "State_Abbr",
        "to": "states",
        "to_column": "abbr",
        "meaning": "State code.",
    }
    for guard in ({}, {"when": {"year": 2024}}, {}):
        peers = {"peer": {"links": [item | guard]}}
        catalog_links.add_peer_links(descriptor, peers, {"peer": {}})
        [link] = descriptor["relationships"]
        assert link["id"] == "urn:x:relationship:alfin-state-benchmarks-to-peer-states-state-abbr"
        assert link["source"] == catalog_links.column_of("alfin-state-benchmarks", "State_Abbr")
        target = {"catalog": "peer", **catalog_links.column_of("states", "abbr")}
        if guard:
            target["when"] = {"field": "year", "equals": 2024}
        assert link["target"] == target
        assert link["cardinality"] == "many_to_one"
        assert link["unresolvedReason"] == "scope_boundary"


def test_composite_peer_link_preserves_both_key_orders_and_cardinality():
    descriptor = linked_tables()
    item = STATE_LINK | {
        "columns": ["Year", "State_Abbr"],
        "to": "totals",
        "to_columns": ["cycle", "state"],
        "cardinality": "many_to_many",
    }
    catalog_links.add_peer_links(descriptor, {"peer": {"links": [item]}}, {"peer": {}})
    [link] = descriptor["relationships"]
    assert (
        link["id"]
        == "urn:x:relationship:alfin-state-benchmarks:peer-totals:Year,State_Abbr:cycle,state"
    )
    assert link["source"] == catalog_links.columns_of(
        "alfin-state-benchmarks", ["Year", "State_Abbr"]
    )
    assert link["target"] == {
        "catalog": "peer",
        **catalog_links.columns_of("totals", ["cycle", "state"]),
    }
    assert link["cardinality"] == "many_to_many"


@pytest.mark.parametrize(
    "bad, error",
    [
        ({"when": {}}, "target when must be a non-empty mapping"),
        ({"when": None}, "target when must be a non-empty mapping"),
        ({"source_when": {}}, "source_when must be a non-empty mapping"),
        ({"source_when": None}, "source_when must be a non-empty mapping"),
        ({"source_when": {"source_feed": 1.5}}, "needs a string, integer or boolean value"),
        ({"cardinality": "bogus"}, "invalid cardinality"),
        ({"to_columns": ["x", "y"]}, "cannot mix"),
    ],
)
def test_invalid_peer_links_leave_the_release_unchanged(bad, error):
    descriptor = linked_tables()
    item = STATE_LINK | {"column": "State_Abbr", "to_column": "state"}
    peers = {"peer": {"links": [item, item | bad]}}
    with pytest.raises(ValueError, match=error):
        catalog_links.add_peer_links(descriptor, peers, {"peer": {}})
    assert descriptor == linked_tables()


def test_duplicate_peer_link_stops_a_release():
    descriptor = linked_tables()
    item = STATE_LINK | {"column": "State_Abbr", "to_column": "state"}
    with pytest.raises(ValueError, match="duplicate peer relationship"):
        catalog_links.add_peer_links(descriptor, {"peer": {"links": [item, item]}}, {"peer": {}})
    assert descriptor == linked_tables()


def test_peer_links_support_source_when_and_both_side_guards():
    descriptor = linked_tables()
    scdb, people = (
        item
        for item in SETTINGS["peers"]["spicygov"]["links"]
        if item["to"] in {"scdb-cases", "openstates-people"}
    )
    both = people | {"source_when": {"is_territory": False, "has_county_election_admin": True}}
    pins = {"spicygov": {"id": "urn:spicy-regs:catalog:public"}, "refspec": {"id": "urn:refspec"}}
    catalog_links.add_peer_links(
        descriptor, {"spicygov": {"links": [scdb, both]}, "refspec": {"links": []}}, pins
    )
    assert descriptor["imports"] == pins
    by_target = {r["target"]["dataset"]: r for r in descriptor["relationships"]}
    assert by_target["scdb-cases"]["source"]["when"] == {
        "field": "source_feed",
        "equals": "scdb_2026_01",
    }
    assert "when" not in by_target["scdb-cases"]["target"]
    assert by_target["openstates-people"]["source"]["when"] == {
        "all": [
            {"field": "is_territory", "equals": False},
            {"field": "has_county_election_admin", "equals": True},
        ]
    }
    assert by_target["openstates-people"]["target"]["when"] == {
        "field": "record_status",
        "equals": "active",
    }
    assert by_target["openstates-people"]["cardinality"] == "one_to_many"


def test_configured_peers_declare_verified_coordinates_and_spicygov_links():
    base = "https://data.spicygov.ai/ddk-catalogs"
    assert {k: (v["id"], v["current"]) for k, v in SETTINGS["peers"].items()} == {
        "spicyentities": ("urn:spicyentities:catalog:public", f"{base}/spicyentities/current.json"),
        "refspec": ("urn:refspec:catalog:public", f"{base}/refspec/current.json"),
        "spicygov": ("urn:spicy-regs:catalog:public", f"{base}/spicy-regs/current.json"),
        "congressional-tech": (
            "urn:congressional-tech:catalog:archive",
            "https://congressional-data.spicygov.ai/ddk-catalogs/congressional-tech/current.json",
        ),
    }
    assert SETTINGS["peers"]["refspec"]["links"] == []
    assert SETTINGS["peers"]["congressional-tech"]["links"] == []
    descriptor = linked_tables()
    catalog_links.add_peer_links(descriptor, SETTINGS["peers"], PINS)
    sg = {
        (r["source"]["dataset"], r["target"]["dataset"]): r
        for r in descriptor["relationships"]
        if r["target"].get("catalog") == "spicygov"
    }
    assert sg.keys() == {
        ("irs-990-election-grants-2021-2025", "irs-eo-bmf"),
        ("irs-990-funder-filings-summary", "irs-eo-bmf"),
        ("purcell-litigation-cases", "scdb-cases"),
        ("dim-state", "cisa-dotgov-domains"),
        ("dim-state", "openstates-people"),
    }
    scdb = sg["purcell-litigation-cases", "scdb-cases"]
    assert scdb["source"] == {
        "dataset": "purcell-litigation-cases",
        "paths": [[{"field": "source_case_id"}]],
        "when": {"field": "source_feed", "equals": "scdb_2026_01"},
    }
    assert scdb["target"] == {
        "catalog": "spicygov",
        "dataset": "scdb-cases",
        "paths": [[{"field": "case_id"}]],
    }
    assert scdb["cardinality"] == "many_to_one" and "CC BY-NC 3.0 US" in scdb["meaning"]
    cisa, people = sg["dim-state", "cisa-dotgov-domains"], sg["dim-state", "openstates-people"]
    assert cisa["cardinality"] == "one_to_many" and "when" not in cisa["target"]
    assert people["cardinality"] == "one_to_many"
    assert people["target"]["when"] == {"field": "record_status", "equals": "active"}


def _minimal_table(name: str, pk: str, *cols: str) -> dict:
    title = name.replace("_", " ").title()
    props = [
        {"name": c, "logicalType": "string", "physicalType": "Utf8"}
        | ({"primaryKey": True, "primaryKeyPosition": 1} if c == pk else {})
        for c in (pk, *cols)
    ]
    contract = publish.public_contract("dim_state") | {
        "id": f"urn:test:contract:{name}",
        "name": title,
        "description": {"purpose": f"Records for {title.lower()}."},
    }
    contract["schema"][0] |= {"id": name, "name": name, "businessName": title, "properties": props}
    return publish.described_by(contract) | {
        "contract_object": name,
        "table_name": name.replace("_", "-"),
        "members": [{"sha256": None}],
    }


def _peer_bundle(tmp_path: Path, name: str, cid: str, tables: list[dict]) -> tuple[dict, Path]:
    peer_dir = tmp_path / f"peer_{name}"
    peer_dir.mkdir()
    desc = {
        "catalog_id": cid,
        "project_id": f"{cid}:project",
        "tables": tables,
        "relationships": [],
    }
    bundle = _build_bundle(desc, peer_dir)
    return {"id": cid, "audience": "public", "lockSha256": bundle.lock_sha256}, bundle.catalog_dir


@pytest.mark.parametrize(
    "source_feed_value", ["scdb_2026_01", 2026], ids=["valid-string", "wrong-int-type"]
)
def test_peer_guards_and_empty_peer_pin_survive_ddk_bundle_roundtrip(tmp_path, source_feed_value):
    sg_tables = [
        _minimal_table("scdb_cases", "case_id"),
        _minimal_table("openstates_people", "ocd_person_id", "state_code", "record_status"),
    ]
    sg_pin, sg_dir = _peer_bundle(tmp_path, "spicygov", "urn:spicy-regs:catalog:public", sg_tables)
    rs_pin, rs_dir = _peer_bundle(
        tmp_path, "refspec", "urn:refspec:catalog:public", [_minimal_table("omb", "control_number")]
    )
    local = [
        _minimal_table("dim_state", "State_Abbr"),
        _minimal_table("purcell_litigation_cases", "case_uid", "source_feed", "source_case_id"),
    ]
    descriptor = {"project_id": "urn:x:project", "tables": local, "relationships": []}
    scdb, people = (
        i
        for i in SETTINGS["peers"]["spicygov"]["links"]
        if i["to"] in {"scdb-cases", "openstates-people"}
    )
    peers = {
        "spicygov": {"links": [scdb | {"source_when": {"source_feed": source_feed_value}}, people]},
        "refspec": {"links": []},
    }
    pins = {"spicygov": sg_pin, "refspec": rs_pin}
    peer_dirs = {"spicygov": sg_dir, "refspec": rs_dir}
    catalog_links.add_peer_links(descriptor, peers, pins)
    if isinstance(source_feed_value, int):
        with pytest.raises(CatalogError, match="CATALOG-KEY-TYPE"):
            build_catalog(descriptor, tmp_path, peer_catalogs=peer_dirs)
        return
    catalog = build_catalog(descriptor, tmp_path, peer_catalogs=peer_dirs)
    assert catalog["imports"] == pins
    rels = {r["target"]["dataset"]: r for r in catalog["relationships"]}
    assert rels["scdb-cases"]["source"]["when"] == {
        "field": "source_feed",
        "equals": "scdb_2026_01",
    }
    assert rels["openstates-people"]["target"]["when"] == {
        "field": "record_status",
        "equals": "active",
    }
    assert rels["openstates-people"]["cardinality"] == "one_to_many"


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


def test_wave_s2s3_added_tables_link_and_build_valid_ddk_catalog(tmp_path):
    new_tables = (
        "me_absentee_panel_cohorts",
        "ut_nvra_panel_cohorts",
        "nv_washoe_mail_cure_transit",
        "cd_zcta_manski_bounds",
        "state_election_legislation",
        "federal_voting_judges_summary",
    )
    added = {name: SETTINGS["added"][name] for name in new_tables}
    base_names = sorted(
        {
            target
            for spec in added.values()
            for target in (spec["like"], *spec["links"].values(), *spec["made_from"])
        }
    )
    words = json.loads((publish.ROOT / "wording.json").read_text(encoding="utf-8"))
    sources = json.loads((publish.ROOT / "publishers.json").read_text(encoding="utf-8"))

    def _base_table(name: str) -> dict:
        contract = publish.public_contract(name)
        if "dataGranularityDescription" not in contract["schema"][0]:
            contract["schema"][0]["dataGranularityDescription"] = words[name]["row_meaning"]
        return publish.described_by(contract) | {
            "contract_object": name,
            "table_name": name.replace("_", "-"),
            "catalog_id": f"urn:x:dataset:{name.replace('_', '-')}",
            "members": [{"sha256": None}],
        }

    tables = [_base_table(name) for name in base_names]
    topics = [
        {"id": tid, "label": tid}
        for tid in sorted({t for spec in added.values() for t in spec["topics"]})
    ]
    records = [
        {
            "target": {"datasetId": t["catalog_id"], "kind": "dataset"},
            "topics": topics,
            "coverage": {"geography": "U.S."},
            "updateFrequency": "Periodic",
        }
        for t in tables
    ]
    descriptor = {
        "project_id": "urn:x:project",
        "tables": tables,
        "identities": [
            {
                "dataset": t["table_name"],
                "kind": "key",
                "scope": "dataset_version",
                "meaning": "Primary key.",
                "fields": publish.key_fields(t["contract_object"]),
            }
            for t in tables
        ],
        "relationships": [],
        "derivations": [],
        "extensions": {"urn:ddk:publisher:discovery": {"schemaVersion": 1, "records": records}},
    }
    publish.add_tables(descriptor, [], added)
    publish.add_wording(descriptor["tables"], words)
    publish.add_sources(descriptor, words, sources)
    added_aliases = {n.replace("_", "-") for n in new_tables}
    assert added_aliases.isdisjoint(catalog_links.unlinked_tables(descriptor))
    del descriptor["extensions"]
    catalog = build_catalog(descriptor, tmp_path)
    assert added_aliases <= {d["alias"] for d in catalog["datasets"]}
    linked_sources = {r["source"]["dataset"] for r in catalog["relationships"]}
    assert added_aliases <= linked_sources
