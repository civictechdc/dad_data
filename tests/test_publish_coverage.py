"""The catalog states the years and places that a table's own rows name."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import publish
from publish_coverage import coverage_of, state_coverage

OTHERS = [f"S{i}" for i in range(47)]
STATES = [
    *({"State_Abbr": abbr, "state_full": abbr, "is_territory": False} for abbr in OTHERS),
    # AK before AL mirrors dim_state sorted by State_Abbr, not state_full.
    {"State_Abbr": "AK", "state_full": "Alaska", "is_territory": False},
    {"State_Abbr": "AL", "state_full": "Alabama", "is_territory": False},
    {"State_Abbr": "UT", "state_full": "Utah", "is_territory": False},
    {"State_Abbr": "DC", "state_full": "District of Columbia", "is_territory": False},
    {"State_Abbr": "GU", "state_full": "Guam", "is_territory": True},
    {"State_Abbr": "PR", "state_full": "Puerto Rico", "is_territory": True},
]


def write(folder: Path, name: str, columns: dict[str, list | pa.Array]) -> Path:
    file = folder / f"{name}.parquet"
    pq.write_table(pa.table(columns), file)
    return file


@pytest.mark.parametrize(
    ("found", "places"),
    [
        (["UT"], "Utah"),
        (["UT", "AK", "DC"], "Alaska, District of Columbia and Utah"),
        ([*OTHERS, "AL", "UT", "DC"], "49 states (not Alaska) and the District of Columbia"),
        ([*OTHERS, "UT"], "48 states (not Alabama and Alaska)"),
        ([*OTHERS, "AL", "UT", "AK", "PR"], "50 states and Puerto Rico"),
        (
            [*OTHERS, "AL", "UT", "AK", "DC", "GU", "PR"],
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


def test_year_validation_handles_nulls_empty_int_floats_and_invalid_values(tmp_path):
    null_years = write(tmp_path, "nulls", {"Year": pa.array([None, None], type=pa.int64())})
    assert coverage_of(null_years, STATES) == {}

    null_typed = write(tmp_path, "null_typed", {"Year": pa.array([None], type=pa.null())})
    assert coverage_of(null_typed, STATES) == {}

    empty_years = write(tmp_path, "empty", {"Year": pa.array([], type=pa.int64())})
    assert coverage_of(empty_years, STATES) == {}

    int_floats = write(
        tmp_path,
        "int_floats",
        {"Year": pa.array([2020.0, None, 2024.0], type=pa.float64())},
    )
    assert coverage_of(int_floats, STATES) == {
        "period": {"start": "2020-01-01", "end": "2024-12-31"}
    }

    non_int_float = write(tmp_path, "frac", {"Year": pa.array([2020.5, float("nan")])})
    assert coverage_of(non_int_float, STATES) == {}

    out_of_range = write(tmp_path, "oor", {"Year": [0, 99, 10000, -2024]})
    assert coverage_of(out_of_range, STATES) == {}

    bad_strings = write(tmp_path, "strings", {"Year": ["2024", "unknown"]})
    assert coverage_of(bad_strings, STATES) == {}

    bool_years = write(tmp_path, "bools", {"Year": [True, False]})
    assert coverage_of(bool_years, STATES) == {}


def test_coverage_of_skips_parquet_read_when_no_coverage_columns(tmp_path, monkeypatch):
    file = write(tmp_path, "no_cov_cols", {"district": ["Alaska"]})

    def fail_read(*args, **kwargs):
        raise AssertionError("pq.read_table should not be called when columns is empty")

    monkeypatch.setattr(pq, "read_table", fail_read)
    assert coverage_of(file, STATES) == {}


def test_each_released_table_states_the_coverage_of_its_rows(tmp_path):
    """Utah's table said "50 states, 2018 to 2026", because it was added `like` another table."""
    files = {
        "dim_state": write(tmp_path, "dim_state", {k: [s[k] for s in STATES] for k in STATES[0]}),
        "survey": write(tmp_path, "survey", {"Year": [2004, 2024], "State_Abbr": ["UT", "AK"]}),
        "utah": write(tmp_path, "utah", {"Year": [2026, 2025], "State_Abbr": ["UT", "UT"]}),
        # Non-existent path proves Loop 1 skips reading Parquets for `covers` tables.
        "odd_numbers": tmp_path / "never_read.parquet",
        "districts": write(tmp_path, "districts", {"district": ["Alaska"]}),
        "counties": write(tmp_path, "counties", {"State_Abbr": ["UT"]}),
        "empty_added": write(tmp_path, "empty_added", {"district": ["Only"]}),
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
        "empty_added": {},
    }
    state_coverage(descriptor, files, added)
    by_name = {record["target"]["datasetId"]: record for record in records}
    survey = {
        "geography": "Alaska and Utah",
        "period": {"start": "2004-01-01", "end": "2024-12-31"},
    }
    assert by_name["survey"]["coverage"] == by_name["odd_numbers"]["coverage"] == survey
    # `covers` copies coverage deeply so mutating one record never mutates the other.
    assert by_name["survey"]["coverage"] is not by_name["odd_numbers"]["coverage"]
    assert (
        by_name["survey"]["coverage"]["period"] is not by_name["odd_numbers"]["coverage"]["period"]
    )
    by_name["odd_numbers"]["coverage"]["geography"] = "Mutated"
    by_name["odd_numbers"]["coverage"]["period"]["start"] = "1999-01-01"
    assert by_name["survey"]["coverage"] == survey

    assert by_name["utah"]["coverage"] == {
        "geography": "Utah",
        "period": {"start": "2025-01-01", "end": "2026-12-31"},
    }
    assert by_name["districts"]["coverage"] == {"geography": "50 postal districts"}
    # Its rows give no year, so the one that the catalog has for it stays.
    assert by_name["counties"]["coverage"] == {"geography": "Utah", "period": copied["period"]}
    assert by_name["not_released"]["coverage"] == copied
    # Never write an empty `coverage: {}` dict when nothing was derived or given.
    assert "coverage" not in by_name["empty_added"]


def test_absent_dim_state_preserves_prior_geography_and_omits_empty_coverage(tmp_path):
    files = {
        "survey": write(tmp_path, "survey", {"Year": [2022, 2024], "State_Abbr": ["UT", "UT"]}),
        "utah": write(tmp_path, "utah", {"Year": [2025, 2026], "State_Abbr": ["UT", "UT"]}),
        "blank": write(tmp_path, "blank", {"district": ["None"]}),
    }
    records = [
        {
            "target": {"datasetId": "survey"},
            "coverage": {
                "geography": "50 states",
                "period": {"start": "2004-01-01", "end": "2020-12-31"},
            },
        },
        {
            "target": {"datasetId": "utah"},
            "coverage": {
                "geography": "Utah",
                "period": {"start": "2024-01-01", "end": "2024-12-31"},
            },
        },
        {"target": {"datasetId": "blank"}},
    ]
    descriptor = {
        "tables": [{"contract_object": name, "catalog_id": name} for name in files],
        "extensions": {"urn:ddk:publisher:discovery": {"records": records}},
    }
    state_coverage(descriptor, files, {"utah": {}})
    by_name = {record["target"]["datasetId"]: record for record in records}
    assert by_name["survey"]["coverage"] == {
        "geography": "50 states",
        "period": {"start": "2022-01-01", "end": "2024-12-31"},
    }
    assert by_name["utah"]["coverage"] == {
        "geography": "Utah",
        "period": {"start": "2025-01-01", "end": "2026-12-31"},
    }
    assert "coverage" not in by_name["blank"]


def test_the_catalog_types_coverage_only_where_rows_cannot_tell():
    for name, place in publish.SETTINGS["added"].items():
        columns = {column["name"] for column in publish.contract_columns(name)}
        assert "period" not in place.get("coverage", {}) or "Year" not in columns, name
        assert not {"coverage", "covers"} <= place.keys(), name
        if "covers" not in place and "State_Abbr" not in columns:
            assert place["coverage"]["geography"], name
