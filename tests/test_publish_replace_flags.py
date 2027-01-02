"""Tests for trailing non-nullable boolean suppression-flag extensions in `replace_carried`."""

from __future__ import annotations

import json
from pathlib import Path

from ddk.publication import verify_parquet_schema_parity
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import publish
from publish_catalog import describe_columns

_TABLE = "nc_2020_2026_early_vote_site_daily"


def _base_table() -> dict:
    props = [
        {
            "name": "county_fips_2022",
            "logicalType": "string",
            "physicalType": "Utf8",
            "required": True,
        },
        {
            "name": "total_checkins",
            "logicalType": "integer",
            "physicalType": "Int64",
            "required": False,
        },
    ]
    return {
        "table_name": _TABLE.replace("_", "-"),
        "contract_object": _TABLE,
        "members": [{"sha256": "old"}],
        "contract": {
            "apiVersion": "v3.2.0",
            "kind": "DataContract",
            "id": f"urn:test:odcs:{_TABLE}",
            "version": "1.0.0",
            "schema": [{"id": _TABLE, "name": _TABLE, "properties": props}],
        },
    }


def _write_parquet(path: Path, fields: list[pa.Field], columns: list[pa.Array]) -> Path:
    table = pa.Table.from_arrays(columns, schema=pa.schema(fields))
    pq.write_table(table, path)
    return path


def test_replace_carried_allows_trailing_non_null_bool_suppression_flags(tmp_path: Path) -> None:
    """Positive control: trailing non-null bool k>=11 flags extend ODCS, copy docs, and pass parity."""
    table = _base_table()
    flags = ("is_suppressed", "sdr_suppressed", "accepted_suppressed")
    parquet_path = _write_parquet(
        tmp_path / f"{_TABLE}.parquet",
        [
            pa.field("county_fips_2022", pa.string(), nullable=False),
            pa.field("total_checkins", pa.int64(), nullable=True),
            *(pa.field(name, pa.bool_(), nullable=False) for name in flags),
        ],
        [
            pa.array(["37183"], type=pa.string()),
            pa.array([12], type=pa.int64()),
            *(pa.array([False], type=pa.bool_()) for _ in flags),
        ],
    )

    added = publish.replace_carried({"tables": [table]}, [parquet_path])
    assert len(added) == 1

    props = table["contract"]["schema"][0]["properties"]
    assert [p["name"] for p in props] == ["county_fips_2022", "total_checkins", *flags]
    assert props[-3:] == [
        {"name": name, "logicalType": "boolean", "physicalType": "Boolean", "required": True}
        for name in flags
    ]

    columns_doc = json.loads((publish.ROOT / "columns.json").read_text(encoding="utf-8"))
    describe_columns([table], {_TABLE: {k: columns_doc[_TABLE][k] for k in flags}})
    for prop in props[-3:]:
        assert prop["description"] == columns_doc[_TABLE][prop["name"]]

    verify_parquet_schema_parity(
        parquet_path, table["contract"], table_name=table["table_name"], check_order=True
    )

    # Idempotent on repeat call with the same file.
    assert publish.replace_carried({"tables": [table]}, [parquet_path]) == {}
    assert [p["name"] for p in table["contract"]["schema"][0]["properties"]] == [
        "county_fips_2022",
        "total_checkins",
        *flags,
    ]


@pytest.mark.parametrize(
    ("label", "fields", "columns", "match"),
    [
        (
            "non_flag_column",
            [
                pa.field("county_fips_2022", pa.string(), nullable=False),
                pa.field("total_checkins", pa.int64(), nullable=True),
                pa.field("extra_col", pa.bool_(), nullable=False),
            ],
            [
                pa.array(["37183"], type=pa.string()),
                pa.array([12], type=pa.int64()),
                pa.array([False], type=pa.bool_()),
            ],
            "disallowed carried column 'extra_col'",
        ),
        (
            "nullable_flag_column",
            [
                pa.field("county_fips_2022", pa.string(), nullable=False),
                pa.field("total_checkins", pa.int64(), nullable=True),
                pa.field("is_suppressed", pa.bool_(), nullable=True),
            ],
            [
                pa.array(["37183"], type=pa.string()),
                pa.array([12], type=pa.int64()),
                pa.array([False], type=pa.bool_()),
            ],
            "disallowed carried column 'is_suppressed'",
        ),
        (
            "non_boolean_flag_column",
            [
                pa.field("county_fips_2022", pa.string(), nullable=False),
                pa.field("total_checkins", pa.int64(), nullable=True),
                pa.field("sdr_suppressed", pa.int64(), nullable=False),
            ],
            [
                pa.array(["37183"], type=pa.string()),
                pa.array([12], type=pa.int64()),
                pa.array([0], type=pa.int64()),
            ],
            "disallowed carried column 'sdr_suppressed'",
        ),
        (
            "middle_inserted_flag_column",
            [
                pa.field("county_fips_2022", pa.string(), nullable=False),
                pa.field("is_suppressed", pa.bool_(), nullable=False),
                pa.field("total_checkins", pa.int64(), nullable=True),
            ],
            [
                pa.array(["37183"], type=pa.string()),
                pa.array([False], type=pa.bool_()),
                pa.array([12], type=pa.int64()),
            ],
            "differ from contract",
        ),
        (
            "case_collision_duplicate_flag",
            [
                pa.field("county_fips_2022", pa.string(), nullable=False),
                pa.field("total_checkins", pa.int64(), nullable=True),
                pa.field("is_suppressed", pa.bool_(), nullable=False),
                pa.field("IS_SUPPRESSED", pa.bool_(), nullable=False),
            ],
            [
                pa.array(["37183"], type=pa.string()),
                pa.array([12], type=pa.int64()),
                pa.array([False], type=pa.bool_()),
                pa.array([False], type=pa.bool_()),
            ],
            "disallowed carried column 'IS_SUPPRESSED'",
        ),
    ],
)
def test_replace_carried_rejects_disallowed_carried_schema_drift(
    tmp_path: Path,
    label: str,
    fields: list[pa.Field],
    columns: list[pa.Array],
    match: str,
) -> None:
    """Negative controls: any non-flag, nullable, non-bool, middle-inserted, or dup column fails."""
    table = _base_table()
    before_props = [dict(p) for p in table["contract"]["schema"][0]["properties"]]
    parquet_path = _write_parquet(tmp_path / f"{_TABLE}.parquet", fields, columns)

    with pytest.raises(ValueError, match=match):
        publish.replace_carried({"tables": [table]}, [parquet_path])

    assert table["contract"]["schema"][0]["properties"] == before_props, label
    assert table["members"] == [{"sha256": "old"}], label
