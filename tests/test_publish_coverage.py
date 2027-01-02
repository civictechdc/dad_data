"""The catalog states the years and places that a table's own rows name."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import publish
from publish_coverage import coverage_of, state_coverage

OTHERS = [f"S{i}" for i in range(48)]
STATES = [
    *({"State_Abbr": abbr, "state_full": abbr, "is_territory": False} for abbr in OTHERS),
    {"State_Abbr": "AK", "state_full": "Alaska", "is_territory": False},
    {"State_Abbr": "UT", "state_full": "Utah", "is_territory": False},
    {"State_Abbr": "DC", "state_full": "District of Columbia", "is_territory": False},
    {"State_Abbr": "GU", "state_full": "Guam", "is_territory": True},
    {"State_Abbr": "PR", "state_full": "Puerto Rico", "is_territory": True},
]


def write(folder: Path, name: str, columns: dict[str, list]) -> Path:
    file = folder / f"{name}.parquet"
    pq.write_table(pa.table(columns), file)
    return file


@pytest.mark.parametrize(
    ("found", "places"),
    [
        (["UT"], "Utah"),
        (["UT", "AK", "DC"], "Alaska, District of Columbia and Utah"),
        ([*OTHERS, "UT", "DC"], "49 states (not Alaska) and the District of Columbia"),
        ([*OTHERS, "UT", "AK", "PR"], "50 states and Puerto Rico"),
        (
            [*OTHERS, "UT", "AK", "DC", "GU", "PR"],
            "50 states, the District of Columbia and 2 territories",
        ),
        (OTHERS[:20], "20 states"),
    ],
)
def test_places_are_named_or_counted_and_missing_states_are_said(tmp_path, found, places):
    # "US" marks a row for the whole country, which isn't a place of its own.
    file = write(tmp_path, "t", {"Year": [2024] * (len(found) + 1), "State_Abbr": [*found, "US"]})
    assert coverage_of(file, STATES) == {
        "geography": places,
        "period": {"start": "2024-01-01", "end": "2024-12-31"},
    }


def test_each_released_table_states_the_coverage_of_its_rows(tmp_path):
    """Utah's table said "50 states, 2018 to 2026", because it was added `like` another table."""
    files = {
        "dim_state": write(tmp_path, "dim_state", {k: [s[k] for s in STATES] for k in STATES[0]}),
        "survey": write(tmp_path, "survey", {"Year": [2004, 2024], "State_Abbr": ["UT", "AK"]}),
        "utah": write(tmp_path, "utah", {"Year": [2026, 2025], "State_Abbr": ["UT", "UT"]}),
        "odd_numbers": write(tmp_path, "odd_numbers", {"Year": [2010], "State_Abbr": ["AK"]}),
        "districts": write(tmp_path, "districts", {"district": ["Alaska"]}),
        "counties": write(tmp_path, "counties", {"State_Abbr": ["UT"]}),
    }
    copied = {
        "geography": "50 U.S. states and District of Columbia",
        "period": {"start": "2018-01-01", "end": "2026-12-31"},
    }
    names = [*files, "not_released"]
    records = [{"target": {"datasetId": name}, "coverage": dict(copied)} for name in names]
    descriptor = {
        "tables": [{"contract_object": name, "catalog_id": name} for name in names],
        "extensions": {"urn:ddk:publisher:discovery": {"records": [{"target": {}}, *records]}},
    }
    added = {
        "utah": {},
        "odd_numbers": {"covers": "survey"},
        "districts": {"coverage": {"geography": "50 postal districts"}},
    }
    state_coverage(descriptor, files, added)
    covered = {record["target"]["datasetId"]: record["coverage"] for record in records}
    survey = {
        "geography": "Alaska and Utah",
        "period": {"start": "2004-01-01", "end": "2024-12-31"},
    }
    assert covered["survey"] == covered["odd_numbers"] == survey
    assert covered["utah"] == {
        "geography": "Utah",
        "period": {"start": "2025-01-01", "end": "2026-12-31"},
    }
    assert covered["districts"] == {"geography": "50 postal districts"}
    # Its rows give no year, so the one that the catalog has for it stays.
    assert covered["counties"] == {"geography": "Utah", "period": copied["period"]}
    assert covered["not_released"] == copied


def test_the_catalog_types_coverage_only_where_rows_cannot_tell():
    for name, place in publish.SETTINGS["added"].items():
        columns = {column["name"] for column in publish.contract_columns(name)}
        assert "period" not in place.get("coverage", {}) or "Year" not in columns, name
        assert not {"coverage", "covers"} <= place.keys(), name
        if "covers" not in place and "State_Abbr" not in columns:
            assert place["coverage"]["geography"], name
