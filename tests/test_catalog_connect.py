"""Offline checks for retired relationships and graph coverage across releases."""

from __future__ import annotations

import json

import pytest
from test_catalog_links import PINS, SETTINGS, linked_tables

import catalog_links


def test_a_table_that_no_link_reaches_is_named():
    """Only tables linked solely to peers become unlinked when peers are cleared."""
    descriptor = linked_tables()
    everything = [table["table_name"] for table in descriptor["tables"]]
    assert catalog_links.unlinked_tables(descriptor) == everything
    assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == []
    peer_links = sum("catalog" in item["target"] for item in descriptor["relationships"])
    assert (len(descriptor["relationships"]) - peer_links, peer_links) == (21, 8)
    first = json.dumps(descriptor)
    assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == []
    assert json.dumps(descriptor) == first
    assert catalog_links.connect_tables(linked_tables(), SETTINGS | {"peers": {}}, {}) == [
        "bridge-county-2020-2022",
        "courtlistener-purcell-citations",
        "irs-990-funder-filings-summary",
        "purcell-litigation-cases",
    ]
    descriptor["tables"].append({"contract_object": "new", "table_name": "a-table-without-a-link"})
    assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == ["a-table-without-a-link"]


def test_refresh_retires_the_local_duplicate_of_the_federation_cisa_link():
    descriptor = linked_tables()
    descriptor["project_id"] = "urn:eavs-clc:project"
    descriptor["relationships"].extend(
        [
            catalog_links.link(
                "urn:eavs-clc:relationship:dim-state-to-spicygov-cisa-dotgov-domains-state-abbr",
                "one_to_many",
                "Domains by state.",
                catalog_links.column_of("dim-state", "State_Abbr"),
                catalog_links.column_of("cisa-dotgov-domains", "state") | {"catalog": "spicygov"},
            ),
            catalog_links.link(
                "urn:eavs-clc:relationship:transparency-scorecard-jurisdiction-to-dim-vcu-jurisdiction-fipscode",
                "many_to_many",
                "Conflicting mixed-length FIPSCode link.",
                catalog_links.column_of("transparency-scorecard-jurisdiction", "FIPSCode"),
                catalog_links.column_of("dim-vcu-jurisdiction", "fips_10_digit"),
            ),
        ]
    )
    for _ in range(2):
        assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == []
        ids = {r["id"] for r in descriptor["relationships"]}
        assert (
            "urn:eavs-clc:relationship:transparency-scorecard-jurisdiction-to-dim-vcu-jurisdiction-fipscode"
            not in ids
        )
        peers = [
            r["target"]["dataset"] for r in descriptor["relationships"] if "catalog" in r["target"]
        ]
        assert "cisa-dotgov-domains" not in peers and peers.count("openstates-people") == 1


def test_retired_postal_links_stay_out_across_releases() -> None:
    descriptor = linked_tables()
    descriptor["project_id"] = "urn:eavs-clc:project"
    descriptor["tables"].append(
        {
            "contract_object": "usps_3d_base_service_standards_202611",
            "table_name": "usps-3d-base-service-standards-202611",
        }
    )
    routing = "usps-fast-facility-routing-2026"
    standards = "usps-3d-base-service-standards-202611"
    for table, field in [
        (standards, "origin_zip3"),
        (standards, "dest_zip3"),
        ("usps-spm-zcta3", "zcta3"),
    ]:
        descriptor["relationships"].append(
            catalog_links.link(
                catalog_links.link_id(descriptor, table, routing, field),
                "many_to_many",
                "Shared ZIP prefix.",
                catalog_links.column_of(table, field),
                catalog_links.column_of(routing, "zip3"),
            )
        )
    retired = {r["id"] for r in descriptor["relationships"]}
    assert retired <= set(SETTINGS["removed_links"])
    for _ in range(2):
        assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == []
        links = descriptor["relationships"]
        assert retired.isdisjoint(r["id"] for r in links)
        routing_links = [r for r in links if r["target"]["dataset"] == routing]
        assert len(routing_links) == 4
        assert all(r["target"] == catalog_links.column_of(routing, "zip5") for r in routing_links)
        assert {
            r["target"]["dataset"] for r in links if r["source"]["dataset"] == "usps-spm-zcta3"
        } == {"dim-postal-district", "usps-spm-county-rollup"}

    conflict = SETTINGS | {
        "removed_links": [
            "urn:eavs-clc:relationship:alfin-state-benchmarks-to-dim-state-state-abbr"
        ]
    }
    with pytest.raises(ValueError, match="still configured"):
        catalog_links.connect_tables(descriptor, conflict, PINS)


@pytest.mark.parametrize(
    "alias", ["fl-2012-2016-evid-5min-checkins", "census-rdo-2027-bef-cd120-sld26"]
)
def test_carry_forward_guards_both_directions_and_keeps_unique_matches(alias: str) -> None:
    descriptor = linked_tables()
    name = alias.replace("-", "_")
    descriptor["tables"].append({"contract_object": name, "table_name": alias})
    source = catalog_links.column_of(alias, "State_Abbr")
    state = catalog_links.column_of("dim-state", "State_Abbr")
    other = catalog_links.column_of("timeseries", "State_Abbr")
    safe = catalog_links.link("safe", "many_to_one", "State.", source, state)
    descriptor["relationships"] = [
        safe,
        catalog_links.link("forward", "many_to_many", "Shared state.", source, other),
        catalog_links.link("reverse", "many_to_many", "Shared state.", other, source),
    ]
    assert catalog_links.connect_tables(descriptor, SETTINGS, PINS) == []
    assert safe in descriptor["relationships"]
    assert {"forward", "reverse"}.isdisjoint(r["id"] for r in descriptor["relationships"])
    bad = {
        "table": name,
        "column": "State_Abbr",
        "to": "timeseries",
        "to_column": "State_Abbr",
        "cardinality": "many_to_many",
        "meaning": "Shared state.",
    }
    with pytest.raises(ValueError, match="still configured"):
        catalog_links.connect_tables(descriptor, SETTINGS | {"linked": [bad]}, PINS)
