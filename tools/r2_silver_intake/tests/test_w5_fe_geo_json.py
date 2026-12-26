"""Tests for W5-FE GeoJSON ArcGIS ghost-feature filtering and headerless JSON arrays."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from r2_silver_intake.cli.normalize_r2_silver import run_geojson_family
from r2_silver_intake.intake.adapters.geojson import parse_geojson_features
from r2_silver_intake.intake.adapters.json_structured import (
    _extract_tabular_records,
    parse_structured_json_table,
)


class _MockR2Client:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = dict(blobs)

    def download_to_file(self, key: str, dest_path: Path) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _porter_county_style_fc() -> dict[str, Any]:
    features: list[dict[str, Any]] = [
        {
            "type": "Feature",
            "id": 1,
            "properties": {"OBJECTID": 1, "county": "127", "name": "Center 01"},
            "geometry": {"type": "Point", "coordinates": [-87.06, 41.47]},
        },
        {
            "type": "Feature",
            "id": 2,
            "properties": {"OBJECTID": 2, "county": "127", "name": "Portage 02"},
            "geometry": {"type": "Point", "coordinates": [-87.18, 41.58]},
        },
        {
            "type": "Feature",
            "id": 3,
            "properties": {"OBJECTID": 3, "county": "127", "name": "Chesterton 03"},
            "geometry": {"type": "Point", "coordinates": [-87.06, 41.61]},
        },
    ]
    for i in range(17):
        oid = 100 + i
        if i % 3 == 0:
            geom: Any = None
            props: dict[str, Any] = {
                "OBJECTID": oid,
                "GlobalID": f"{{00000000-0000-0000-0000-{oid:012d}}}",
                "Shape__Area": 0.0,
                "Shape__Length": 0.0,
                "created_date": None,
                "last_edited_date": None,
                "created_user": "gis_sync",
                "last_edited_user": "gis_sync",
                "county": None,
                "name": "   ",
            }
            fid: Any = oid
        elif i % 3 == 1:
            geom = {}
            props = {
                "FID": oid,
                "Shape_Area": 0,
                "Shape_Length": 0,
                "CreationDate": 1700000000000,
                "EditDate": 1700000000000,
                "Creator": "admin",
                "Editor": "admin",
                "precinct": "",
            }
            fid = str(oid)
        else:
            gid = f"{{11111111-1111-1111-1111-{oid:012d}}}"
            geom = {"type": "Polygon", "coordinates": []}
            props = {"GlobalID": gid}
            fid = gid
        features.append({"type": "Feature", "id": fid, "properties": props, "geometry": geom})
    return {"type": "FeatureCollection", "features": features}


def test_parse_geojson_drops_empty_arcgis_ghost_features_and_counts_attr() -> None:
    df = parse_geojson_features(
        _porter_county_style_fc(),
        source_r2_key="raw/in/porter_precincts.geojson",
        source_sha256="a" * 64,
    )
    assert len(df) == 3
    assert df.attrs["dropped_empty_null_geometry_features"] == 17
    assert list(df["feature_index"]) == [0, 1, 2]
    assert all(df["coords_valid"])


def test_parse_geojson_all_ghost_features_returns_empty_with_attr() -> None:
    fc = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "id": 1, "properties": {"OBJECTID": 1}, "geometry": None},
            {
                "type": "Feature",
                "properties": {},
                "geometry": {"type": "Polygon", "coordinates": []},
            },
        ],
    }
    df = parse_geojson_features(fc, source_r2_key="raw/in/all_ghost.geojson")
    assert df.empty
    assert df.attrs["dropped_empty_null_geometry_features"] == 2


def test_parse_geojson_retains_attribute_bearing_and_distinct_id_null_geometries() -> None:
    fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": 10,
                "properties": {"OBJECTID": 10, "county": "127"},
                "geometry": None,
            },
            {
                "type": "Feature",
                "id": 11,
                "properties": {"OBJECTID": 11, "name": "Jackson"},
                "geometry": None,
            },
            {
                "type": "Feature",
                "id": "custom-row-12",
                "properties": {"OBJECTID": 12, "Shape__Area": 0},
                "geometry": None,
            },
            {
                "type": "Feature",
                "id": 13,
                "properties": {"OBJECTID": 13, "count": 0},
                "geometry": None,
            },
            {
                "type": "Feature",
                "id": 0,
                "properties": {"OBJECTID": 0},
                "geometry": None,
            },
            {
                "type": "Feature",
                "id": 0,
                "properties": {"OBJECTID": 99},
                "geometry": None,
            },
        ],
    }
    df = parse_geojson_features(fc, source_r2_key="raw/in/attr_null_geoms.geojson")
    assert len(df) == 5
    assert df.attrs["dropped_empty_null_geometry_features"] == 1
    assert list(df["feature_id"]) == ["10", "11", "custom-row-12", "13", "0"]

    no_ghost_fc = {
        "type": "FeatureCollection",
        "features": [fc["features"][0], fc["features"][1]],
    }
    df_clean = parse_geojson_features(no_ghost_fc, source_r2_key="raw/in/clean.geojson")
    assert len(df_clean) == 2
    assert "dropped_empty_null_geometry_features" not in df_clean.attrs


def test_run_geojson_family_records_dropped_ghosts_and_conservation(tmp_path: Path) -> None:
    good_raw = json.dumps(_porter_county_style_fc()).encode("utf-8")
    bad_bbox_fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": 1,
                "properties": {"OBJECTID": 1, "name": "Wrong State"},
                "geometry": {"type": "Point", "coordinates": [12.0, 52.0]},
            },
            {
                "type": "Feature",
                "id": 2,
                "properties": {"OBJECTID": 2},
                "geometry": None,
            },
        ],
    }
    bad_raw = json.dumps(bad_bbox_fc).encode("utf-8")
    good_key = "raw/in/porter_precincts.geojson"
    bad_key = "raw/in/porter_bad_bbox.geojson"
    client = _MockR2Client({good_key: good_raw, bad_key: bad_raw})

    stage_dir = tmp_path / "stage_geo"
    stage_dir.mkdir(parents=True)
    rep = run_geojson_family(
        [
            {
                "r2_key": good_key,
                "sha256": _sha(good_raw),
                "stored_bytes": len(good_raw),
                "source_group": "in_porter_geo",
                "route": "geojson",
                "detected_format": "geojson",
                "license_class": "public_domain_state",
            },
            {
                "r2_key": bad_key,
                "sha256": _sha(bad_raw),
                "stored_bytes": len(bad_raw),
                "source_group": "in_porter_geo",
                "route": "geojson",
                "detected_format": "geojson",
                "license_class": "public_domain_state",
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=10 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 1
    assert rep["total_features"] == 3

    out_pq = stage_dir / "silver" / "v1" / "geojson" / "in_porter_geo.parquet"
    df = pd.read_parquet(out_pq)
    assert len(df) == 3

    rec = json.loads(Path(str(out_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert rec["extra_meta"]["dropped_empty_null_geometry_features"] == 17
    assert rec["conservation"]["raw_rows"] == 20
    assert rec["conservation"]["silver_rows"] == 3
    assert rec["conservation"]["bad_rows"] == 0


def test_extract_tabular_records_headerless_wayback_cdx_and_census_control() -> None:
    cdx_rows = [
        ["20120822224132", "http://example.org/results.html", "200", "374209"],
        ["20120901120000", "http://example.org/results.html", "301", "0", "extra"],
        ["20121015093000", "http://example.org/results.html", "200", "375100"],
    ]
    cols, rows, used_fallback = _extract_tabular_records(cdx_rows, drop_norm=frozenset())
    assert used_fallback is False
    assert cols == ["col_0", "col_1", "col_2", "col_3", "col_4"]
    assert len(rows) == 3
    assert rows[0]["col_0"] == "20120822224132"
    assert rows[0]["col_4"] == ""
    assert rows[1]["col_4"] == "extra"
    assert rows[2]["col_3"] == "375100"

    cdx_df = parse_structured_json_table(
        json.dumps(cdx_rows).encode("utf-8"),
        source_r2_key="raw/wayback/cdx.json",
    )
    assert len(cdx_df) == 3
    assert list(cdx_df["col_0"]) == ["20120822224132", "20120901120000", "20121015093000"]
    assert list(cdx_df["col_3"]) == ["374209", "0", "375100"]

    census_2col = [
        ["NAME", "B01001_001E"],
        ["Alabama", "5024279"],
        ["Alaska", "733391"],
    ]
    c_cols, c_rows, c_fb = _extract_tabular_records(census_2col, drop_norm=frozenset())
    assert c_fb is False
    assert c_cols == ["NAME", "B01001_001E"]
    assert len(c_rows) == 2
    assert c_rows[0] == {"NAME": "Alabama", "B01001_001E": "5024279"}

    census_4col = [
        ["NAME", "B01001_001E", "state", "county"],
        ["Alabama", "5024279", "01", "001"],
    ]
    c4_cols, c4_rows, c4_fb = _extract_tabular_records(census_4col, drop_norm=frozenset())
    assert c4_fb is False
    assert c4_cols == ["NAME", "B01001_001E", "state", "county"]
    assert len(c4_rows) == 1
    assert c4_rows[0]["NAME"] == "Alabama"

    mixed_scalar_rows = [
        [20120822, "http://example.org", 200, ""],
        [20120901, "http://example.org", 301, 0],
    ]
    m_cols, m_rows, m_fb = _extract_tabular_records(mixed_scalar_rows, drop_norm=frozenset())
    assert m_fb is False
    assert m_cols == ["col_0", "col_1", "col_2", "col_3"]
    assert len(m_rows) == 2
    assert m_rows[0] == {
        "col_0": 20120822,
        "col_1": "http://example.org",
        "col_2": 200,
        "col_3": "",
    }
    assert m_rows[1] == {"col_0": 20120901, "col_1": "http://example.org", "col_2": 301, "col_3": 0}

    null_row1_geoid = [
        ["01001", "100"],
        ["01002", None],
    ]
    n_cols, n_rows, n_fb = _extract_tabular_records(null_row1_geoid, drop_norm=frozenset())
    assert n_fb is False
    assert n_cols == ["col_0", "col_1"]
    assert len(n_rows) == 2
    assert n_rows[0] == {"col_0": "01001", "col_1": "100"}
    assert n_rows[1] == {"col_0": "01002", "col_1": None}

    nested_arrays = [[[1, 2], [3, 4]], [[5, 6], [7, 8]]]
    assert _extract_tabular_records(nested_arrays, drop_norm=frozenset()) == ([], [], False)


def test_parse_geojson_truncation_uses_raw_feature_count() -> None:
    fc = _porter_county_style_fc()
    fc["exceededTransferLimit"] = True
    df = parse_geojson_features(fc, source_r2_key="raw/in/porter_truncated.geojson")
    assert len(df) == 3
    assert df.attrs["dropped_empty_null_geometry_features"] == 17
    assert df.attrs["exceeded_transfer_limit"] is True
    assert df.attrs["source_gaps"][0]["observed_count"] == 20
