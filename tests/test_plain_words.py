"""Tests for plain-English catalog link and geography wording."""

from __future__ import annotations

import json
import re

import publish
import publish_catalog

EXPECTED_CATALOG_LINK_OVERRIDES = frozenset(
    {
        "The jurisdiction identified by the survey geography crosswalk, including places that lack a survey FIPS code.",
        "Jurisdictions matching the survey code in the geography crosswalk. Use the canonical geography ID to identify a single jurisdiction.",
        "The CourtListener court record in RefSpec for the court that issued the citing opinion.",
        "The Census county-boundary succession history in RefSpec for counties that split, merged, or changed FIPS codes. Unchanged counties have no match.",
        "The Supreme Court Database record for this Supreme Court voting decision. Its CC BY-NC 3.0 US noncommercial terms stay isolated in the peer catalog rather than copying rows here.",
    }
)


def test_links_places_and_groups_get_plain_words():
    plain = json.loads((publish.ROOT / "plain_words.json").read_text(encoding="utf-8"))["catalog"]
    for text in plain.values():
        assert not re.search(
            r"foreign key|NULL|[Nn]ullable|FIPS|\bPK\b|EAVS|dim_|PASS|cycle|\bPII\b|SHA-256|k>=",
            text,
        ), text
    assert plain.keys().isdisjoint(plain.values())
    old, place = "Foreign key to single-PK dim_state.", next(key for key in plain if "PASS" in key)
    links = [{"meaning": old}, {"meaning": "The state's audit laws."}]
    records = [{"coverage": {"geography": place}}, {"coverage": {"geography": "Utah"}}, {}]
    jargon = next(key for key in plain if "Bucket 1" in key)
    description = {"purpose": "Mail ballots.", "limitations": jargon}
    group = {"name": "Analytical Marts (Flagship Answers)", "description": description}
    descriptor = {
        "relationships": links,
        "products": {"answers": group},
        "extensions": {publish_catalog.DISCOVERY: {"records": records}},
    }
    publish_catalog.use_plain_catalog(descriptor, plain)
    assert group["name"] == "Answers made from many sources"
    assert group["description"] == description | {"limitations": plain[jargon]}
    assert [link["meaning"] for link in links] == [plain[old], "The state's audit laws."]
    assert [record.get("coverage") for record in records] == [
        {"geography": plain[place]},
        {"geography": "Utah"},
        None,
    ]


def test_use_plain_catalog_handles_missing_meaning_and_null_coverage():
    plain = {
        "Foreign key to single-PK dim_state.": "The row's state, D.C. or territory.",
        "50 U.S. states (45 PASS)": "50 states",
    }
    links = [
        {},
        {"meaning": None},
        {"meaning": "Foreign key to single-PK dim_state."},
    ]
    records = [
        {"coverage": None},
        {"coverage": {}},
        {"coverage": {"geography": None}},
        {"coverage": {"geography": "50 U.S. states (45 PASS)"}},
    ]
    descriptor = {
        "relationships": links,
        "products": {},
        "extensions": {publish_catalog.DISCOVERY: {"records": records}},
    }
    publish_catalog.use_plain_catalog(descriptor, plain)
    assert links == [
        {},
        {"meaning": None},
        {"meaning": "The row's state, D.C. or territory."},
    ]
    assert records == [
        {"coverage": None},
        {"coverage": {}},
        {"coverage": {"geography": None}},
        {"coverage": {"geography": "50 states"}},
    ]


def test_catalog_link_plain_word_keys_match_catalog_json():
    """Guard against catalog.json link meaning edits silently drifting out of plain_words.json."""
    catalog = json.loads((publish.ROOT / "catalog.json").read_text(encoding="utf-8"))
    plain = json.loads((publish.ROOT / "plain_words.json").read_text(encoding="utf-8"))["catalog"]
    catalog_meanings = {
        entry["meaning"]
        for entry in [
            *catalog.get("linked", []),
            *(link for peer in catalog.get("peers", {}).values() for link in peer.get("links", [])),
        ]
        if "meaning" in entry
    }
    assert EXPECTED_CATALOG_LINK_OVERRIDES <= catalog_meanings
    assert EXPECTED_CATALOG_LINK_OVERRIDES <= plain.keys()
    assert (catalog_meanings & plain.keys()) == EXPECTED_CATALOG_LINK_OVERRIDES
