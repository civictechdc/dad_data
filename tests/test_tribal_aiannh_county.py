"""DuckDB and DocSpec DataFusion unit tests for `sources/tribal_aiannh_county_2024.sql`."""

import json
import math
from pathlib import Path
import shutil
import subprocess

import duckdb
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "sources"
SQL = (SOURCES / "tribal_aiannh_county_2024.sql").read_text()
TYPES = {"Utf8": "VARCHAR", "Int64": "BIGINT", "Float64": "DOUBLE", "Boolean": "BOOLEAN"}


def _build_fixture_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("""
        CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern);
        CREATE MACRO share(part, whole) AS
            CASE WHEN whole > 0 THEN CAST(part AS DOUBLE) / CAST(whole AS DOUBLE) END;
        CREATE TABLE counties AS SELECT * FROM (VALUES
            ('09120', '09', 'CT'), ('09160', '09', 'CT'), ('09170', '09', 'CT'),
            ('09180', '09', 'CT'), ('37155', '37', 'NC')
        ) t(county_fips_2022, state_fips, "State_Abbr");
        CREATE TABLE aiannh_tract_2020 AS SELECT * FROM (VALUES
            ('09001100100', '9210', 'Golden Hill Paugussett State Reservation', 1000000::BIGINT, 230::BIGINT),
            ('09005263100', '9430', 'Schaghticoke State Reservation', 2000000::BIGINT, 400000::BIGINT),
            ('09009140100', 'none', NULL::VARCHAR, 2000000::BIGINT, NULL::BIGINT),
            ('09011705101', '2130', 'Mashantucket Pequot Reservation', 1000000::BIGINT, 120000::BIGINT),
            ('09011705101', '2285', 'Mohegan Reservation', 1000000::BIGINT, 80000::BIGINT),
            ('09011705200', 'none', NULL::VARCHAR, 1000000::BIGINT, NULL::BIGINT),
            -- Negative control: multi-county coastal water tracts (990000/990100) must not fan out.
            ('09001990000', 'none', NULL::VARCHAR, 0::BIGINT, NULL::BIGINT),
            ('09009990000', 'none', NULL::VARCHAR, 0::BIGINT, NULL::BIGINT),
            ('09011990000', '9999', 'Planted Water Overlap', 50000::BIGINT, 25000::BIGINT),
            ('09011990100', '9998', 'Planted Water Overlap 2', 30000::BIGINT, 15000::BIGINT),
            ('37155960100', '9815', 'Lumbee SDTSA', 5000000::BIGINT, 5000000::BIGINT)
        ) t(tract_geoid, aiannh_code, aiannh_name, tract_land_sqm, overlap_land_sqm);
        CREATE TABLE cvap_2020_2024_tract AS SELECT * FROM (VALUES
            ('09120100100', 1000::BIGINT), ('09160263100', 2000::BIGINT), ('09170140100', 3000::BIGINT),
            ('09180705101', 1000::BIGINT), ('09180705200', 1500::BIGINT), ('37155960100', 4000::BIGINT),
            ('09120990000', 0::BIGINT), ('09170990000', 0::BIGINT), ('09180990000', 0::BIGINT),
            ('09170990100', 0::BIGINT), ('09180990100', 0::BIGINT)
        ) t(tract_geoid, cvap_est);
        CREATE TABLE cvap_2020_2024_county AS SELECT * FROM (VALUES
            ('09120', 'Greater Bridgeport, CT', 1::BIGINT, 1000::BIGINT), ('09160', 'Northwest Hills, CT', 1::BIGINT, 2000::BIGINT),
            ('09170', 'South Central CT, CT', 1::BIGINT, 3000::BIGINT), ('09180', 'Southeastern CT, CT', 1::BIGINT, 2500::BIGINT),
            ('09180', 'Southeastern CT, CT', 3::BIGINT, 250::BIGINT), ('37155', 'Robeson County, NC', 1::BIGINT, 4000::BIGINT)
        ) t(county_fips_2022, geoname, lnnumber, cvap_est);
    """)
    return con


def _assert_expected(rows: dict[str, dict]) -> None:
    expected = {
        "09120": (True, True, 1, 1_000_000, 230, 1, 1),
        "09160": (True, True, 1, 2_000_000, 400_000, 1, 1),
        "09170": (True, False, 0, 2_000_000, 0, 1, 0),
        "09180": (True, True, 2, 2_000_000, 200_000, 2, 1),
        "37155": (True, False, 0, 5_000_000, 0, 1, 0),
    }
    keys = [
        "has_rel2020_coverage",
        "has_aiannh_overlap",
        "aiannh_count",
        "county_land_area_sqm",
        "aiannh_land_area_sqm",
        "total_tracts_2020",
        "aiannh_overlap_tracts_2020",
    ]
    assert set(rows) == set(expected)
    for fips, exp in expected.items():
        assert tuple(rows[fips][k] for k in keys) == exp, f"{fips}: mismatch"
    assert rows["09180"]["aiannh_codes"] == "2130|2285"
    assert math.isclose(rows["09180"]["aiannh_land_area_share"], 0.1, abs_tol=1e-12)
    assert math.isclose(rows["09180"]["aiannh_tract_cvap_est"], 200.0, abs_tol=1e-9)


def _docspec_output(out_path: Path) -> dict:
    contract = json.loads((SOURCES / "tribal_aiannh_county_2024.json").read_text())
    cols = []
    for p in contract["schema"][0]["properties"]:
        for link in p.get("authoritativeDefinitions", []):
            if link.get("type") == "definition":
                p = json.loads((SOURCES / link["url"]).read_text()) | p
        cols.append(p)
    casts = ", ".join(
        f'CAST("{c["name"]}" AS {TYPES[c["physicalType"]]}) AS "{c["name"]}"' for c in cols
    )
    names = [c["name"] for c in cols]
    return {
        "name": "tribal_aiannh_county_2024",
        "path": str(out_path.resolve()),
        "sql": f'SELECT {casts}, "county_fips_2022" AS sort_0 FROM tribal_aiannh_county_2024',
        "settings": {
            "profile": "whole",
            "row_group_rows": 65536,
            "order_by": ["sort_0"],
            "columns": names,
            "dictionary_columns": [],
            "delta_columns": [],
            "key_column": None,
            "created_by": "dad_data",
            "footer_limit": 1 << 20,
        },
    }


def test_tribal_aiannh_county_duckdb_and_docspec_datafusion(tmp_path: Path) -> None:
    con = _build_fixture_db()
    raw = con.sql(f"SELECT * FROM ({SQL}) t ORDER BY county_fips_2022")
    cols = raw.columns
    duck_rows = [dict(zip(cols, r, strict=True)) for r in raw.fetchall()]
    _assert_expected({r["county_fips_2022"]: r for r in duck_rows})
    docspec = shutil.which("docspec") or str(Path.home() / ".cargo" / "bin" / "docspec")
    if not Path(docspec).is_file():
        pytest.skip("docspec binary not available")
    inputs = []
    for name in ("counties", "aiannh_tract_2020", "cvap_2020_2024_tract", "cvap_2020_2024_county"):
        path = (tmp_path / f"{name}.parquet").resolve()
        con.execute(f"COPY {name} TO '{path}' (FORMAT parquet)")
        inputs.append({"kind": "parquet", "name": name, "path": str(path)})
    (tmp_path / "work").mkdir()
    spec = tmp_path / "job.json"
    job = {
        "id": "tribal_aiannh_test",
        "scratch": str((tmp_path / "work").resolve()),
        "functions": [{"path": str(ROOT / "functions")}],
        "inputs": inputs,
        "steps": [{"name": "tribal_aiannh_county_2024", "sql": SQL, "materialize": True}],
        "outputs": [_docspec_output(tmp_path / "out.parquet")],
    }
    spec.write_text(json.dumps(job))
    cmd = [docspec, "--limits", str(ROOT / "limits.json"), "job", "--spec", str(spec)]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, f"docspec failed:\n{proc.stdout}\n{proc.stderr}"
    df_rows = pq.read_table(tmp_path / "out.parquet").to_pylist()
    _assert_expected({r["county_fips_2022"]: r for r in df_rows})
    for k in cols:
        for d_row, f_row in zip(duck_rows, df_rows, strict=True):
            if isinstance(d_row[k], float):
                assert math.isclose(d_row[k], f_row[k], rel_tol=1e-9, abs_tol=1e-9), k
            else:
                assert d_row[k] == f_row[k], k
