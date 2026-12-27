"""Wave 6 Stream 1C-a regression & negative-control tests (T0A-1..4, T0B-1..2)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import R2ObjectInfo, StreamVerificationResult
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.publish_silver_release import (
    _lineage_entry_from_parts,
    build_final_silver_catalog,
    publish_silver_release,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_COLUMNS,
    aggregate_cvr_delimited_lines,
    aggregate_ess_xlsx_cvr,
    aggregate_macomb_jsonl_cvr,
    is_cvr_meta_column,
)
from r2_silver_intake.intake.adapters.geojson import (
    parse_geojson_features,
    parse_geopackage_features,
    validate_and_repair_geojson_geometries_duckdb,
    validate_state_bbox,
)
from r2_silver_intake.intake.adapters.json_structured import (
    parse_esri_json_to_geojson_df,
    parse_tally_enr_json,
)
from r2_silver_intake.intake.adapters.tabular import (
    annotate_early_voting_row_grain,
    detect_early_voting_multigrain,
    drop_orphan_partial_footer_rows,
    read_csv_bytes_strict,
    read_csv_text_strict,
    read_excel_workbook_calamine,
)
from r2_silver_intake.intake.registry import SCHEMA_CATALOG_COLUMNS


def _write_receipt(pq_path: Path, payload: dict[str, Any]) -> None:
    rec_path = Path(str(pq_path) + ".sha256.json")
    rec_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# T0A-1: Allegheny PA BOM + ballotstyle + ES&S repeated headers
# ---------------------------------------------------------------------------


def test_allegheny_pa_bom_routes_long_and_preserves_ballotstyle() -> None:
    lines = [
        "\ufeffcvrNumber,filename,precinct,ballotstyle,party,TabulatorCVR,"
        "MachineSerial,BlankBallot,ReportingGroup,contest,candidate",
        '1,1c.txt,"PITTSBURGH WARD 27 DIST 5 ",'
        '"PAPER PITTSBURGH WARD 27 DIST 5 [ Sheet Number 1 ] ",'
        '"Nonpartisan ","025d90806701da80 ","DS200 - 0319372448 ","NO ",Election Day,'
        "Attorney General (18937),Heather Heidelbaugh (15445)",
        '2,2c.txt,"PITTSBURGH WARD 27 DIST 5 ",'
        '"PAPER PITTSBURGH WARD 27 DIST 5 [ Sheet Number 1 ] ",'
        '"Nonpartisan ","03563a6ac64c74a4 ","DS200 - 0319372448 ","NO ",Election Day,'
        "Attorney General (18937),Josh Shapiro (15443)",
        # Repeated literal header row embedded mid-file
        "cvrNumber,filename,precinct,ballotstyle,party,TabulatorCVR,"
        "MachineSerial,BlankBallot,ReportingGroup,contest,candidate",
    ]
    df = aggregate_cvr_delimited_lines(
        lines,
        source_r2_key="raw/pa/allegheny_2020g__AlleghenyCVRAttorneyGeneral.csv.gz",
    )
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    assert set(df["vendor_format"]) == {"dominion_long_csv"}
    assert int(df["votes"].sum()) == 2
    assert set(df["contest_name"]) == {"Attorney General (18937)"}
    assert set(df["ballot_type"]) == {"PAPER PITTSBURGH WARD 27 DIST 5 [ Sheet Number 1 ]"}
    assert "contest" not in set(df["contest_name"].str.lower())
    assert "MachineSerial" not in set(df["contest_name"])
    assert "BlankBallot" not in set(df["contest_name"])


def test_ess_flat_csv_drops_repeated_paginated_headers_and_keeps_ballots() -> None:
    lines = [
        "Cast Vote Record,Precinct,Ballot Style,President,US Senator",
        "1,PCT 1,Style A,Alice,Carol",
        "2,PCT 1,Style A,Bob,Dave",
        "Cast Vote Record,Precinct,Ballot Style,President,US Senator",
        "3,PCT 2,Style B,Alice,Carol",
        "4,PCT 2,Style B,Bob,undervote",
        # Shifted/partial repeated header with literal Precinct + Ballot Style tokens
        "999,Precinct,Ballot Style,President,US Senator",
    ]
    df = aggregate_cvr_delimited_lines(lines, source_r2_key="raw/mi/mi_macomb_2024g_cvr.csv.gz")
    assert set(df["vendor_format"]) == {"ess_cvr_csv"}
    assert int(df["votes"].sum()) == 8
    assert "Precinct" not in set(df["precinct_name"])
    assert "Ballot Style" not in set(df["ballot_type"])


def test_cvr_unnamed_and_meta_columns_stripped_in_csv_and_xlsx(tmp_path: Path) -> None:
    for col in ("Unnamed: 14", "Unnamed: 106", "Unnamed:100", "contest", "MachineSerial"):
        assert is_cvr_meta_column(col) is True

    xlsx_path = tmp_path / "umatilla_sample.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(
        [
            "Cast Vote Record",
            "Precinct",
            "Ballot Style",
            "Unnamed: 14",
            "Mayor",
            "Unnamed: 106",
            "Council",
        ]
    )
    ws.append(["1", "P1", "S1", "X", "Alice", "Y", "Bob"])
    ws.append(["2", "P1", "S1", "X", "Carol", "Y", "Dave"])
    # Repeated header row inside Excel
    ws.append(
        [
            "Cast Vote Record",
            "Precinct",
            "Ballot Style",
            "Unnamed: 14",
            "Mayor",
            "Unnamed: 106",
            "Council",
        ]
    )
    wb.save(xlsx_path)

    df = aggregate_ess_xlsx_cvr(xlsx_path, source_r2_key="raw/or/umatilla_sample.xlsx")
    assert set(df["contest_name"]) == {"Mayor", "Council"}
    # Unnamed: 14 (before Mayor) is dropped; Unnamed: 106 (after Mayor) is a multi-seat
    # continuation column folded into Mayor — never leaked as contest_name="Unnamed: 106".
    assert int(df["votes"].sum()) == 6
    assert not any("unnamed" in c.lower() for c in df["contest_name"])


# ---------------------------------------------------------------------------
# T0A-2: SC EV-Totals multi-grain annotation & orphan footer Row 187 drop
# ---------------------------------------------------------------------------


def test_sc_ev_totals_splits_row_grain_and_drops_orphan_footer() -> None:
    header = (
        "Jurisdiction,Election Name,Poll Place,10/19/2026,10/20/2026,10/21/2026,10/22/2026,Total,,"
    )
    rows = [
        "Election Date,Report Date,,,,,,,,",
        "11/03/2026,11/2/2026,,,,,,,,",
        ",,,,,,,,,",
        header,
        'South Carolina,,,"1,000","900","800","700","3,400",,',
        "Abbeville,Statewide General Election,,400,300,200,100,1000,,",
        ",,Abbeville VR Office,400,300,200,100,1000,,",
        "Aiken,Statewide General Election,,600,600,600,600,2400,,",
        ",,Aiken Site 1,250,250,250,250,1000,,",
        ",,Aiken Site 2,350,350,350,350,1400,,",
        ",,,,,,,,,",
        ",,,294226,,,,,,",
    ]
    raw = ("\n".join(rows) + "\n").encode("utf-8")
    df, stats = read_csv_bytes_strict(
        raw,
        r2_key="raw/race_sc/EV-Totals-10-31-26.csv",
        normalize_empty_to_null=True,
    )
    assert stats["orphan_footer_rows_dropped"] == 1
    assert df.attrs["orphan_footer_rows_dropped"] == 1
    assert "294226" not in df["10/19/2026"].astype(str).tolist()
    assert len(df) == 6
    assert "row_grain" in df.columns
    assert df["row_grain"].value_counts().to_dict() == {
        "polling_site": 3,
        "county_total": 2,
        "state_total": 1,
    }
    state_total = int(
        df.loc[df["row_grain"] == "state_total", "Total"].str.replace(",", "").iloc[0]
    )
    county_sum = int(
        df.loc[df["row_grain"] == "county_total", "Total"].str.replace(",", "").astype(int).sum()
    )
    site_sum = int(
        df.loc[df["row_grain"] == "polling_site", "Total"].str.replace(",", "").astype(int).sum()
    )
    assert state_total == county_sum == site_sum == 3400


def test_ev_totals_negative_controls_single_grain_and_full_footer() -> None:
    single = (
        "Jurisdiction,Election Name,Poll Place,10/19/2026,10/20/2026,10/21/2026,10/22/2026,Total\n"
        "A,Gen,Site 1,10,20,30,40,100\n"
        "A,Gen,Site 2,15,25,35,45,120\n"
        "B,Gen,Site 3,12,22,32,42,108\n"
        "B,Gen,Site 4,14,24,34,44,116\n"
        "C,Gen,Site 5,16,26,36,46,124\n"
    )
    df_s, stats_s = read_csv_text_strict(single, r2_key="raw/single_grain.csv")
    assert "row_grain" not in df_s.columns
    assert stats_s["orphan_footer_rows_dropped"] == 0
    assert len(df_s) == 5

    # Full-width blank-dim total row must NOT be dropped as malformed partial footer.
    full_footer = single + ",,,67,117,167,217,568\n"
    df_f, _ = read_csv_text_strict(full_footer, r2_key="raw/full_footer.csv")
    _, dropped = drop_orphan_partial_footer_rows(df_f)
    assert dropped == 0
    assert len(df_f) == 6

    # Fallback state_total inference without literal state name (sum of county_total rows).
    anon_df = pd.DataFrame(
        [
            {
                "Jurisdiction": "Region Total",
                "Election Name": None,
                "Poll Place": None,
                "Total": "300",
            },
            {
                "Jurisdiction": "County A",
                "Election Name": "Gen",
                "Poll Place": None,
                "Total": "100",
            },
            {
                "Jurisdiction": "County B",
                "Election Name": "Gen",
                "Poll Place": None,
                "Total": "200",
            },
            {"Jurisdiction": None, "Election Name": None, "Poll Place": "Site 1", "Total": "100"},
        ]
    )
    assert detect_early_voting_multigrain(anon_df) is True
    ann = annotate_early_voting_row_grain(anon_df)
    assert ann["row_grain"].tolist() == [
        "state_total",
        "county_total",
        "county_total",
        "polling_site",
    ]


# ---------------------------------------------------------------------------
# T0A-3 + T0B-1: DuckDB-Spatial ST_MakeValid & MN/MA CRS ST_Transform
# ---------------------------------------------------------------------------


def test_geojson_and_esri_repair_bowtie_drop_unrepairable_keep_null_attrs() -> None:
    bowtie = {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [1.0, 1.0], [1.0, 0.0], [0.0, 1.0], [0.0, 0.0]]],
    }
    valid_poly = {
        "type": "Polygon",
        "coordinates": [
            [[-84.5, 33.7], [-84.3, 33.7], [-84.3, 33.9], [-84.5, 33.9], [-84.5, 33.7]]
        ],
    }
    degenerate_poly = {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]]],
    }

    repaired, stats = validate_and_repair_geojson_geometries_duckdb(
        [bowtie, valid_poly, degenerate_poly],
        repair_invalid=True,
    )
    # DuckDB ST_MakeValid repairs both bowtie -> valid polygon and degenerate -> valid point.
    assert stats["repaired_count"] == 2
    assert stats["unrepairable_count"] == 0
    assert repaired[0] != {}
    assert repaired[1] == valid_poly
    assert repaired[2] != {}

    con = duckdb.connect(":memory:")
    con.execute("LOAD spatial; SET geometry_always_xy = true;")
    try:
        for idx in (0, 1, 2):
            is_valid = con.execute(
                "SELECT ST_IsValid(ST_GeomFromGeoJSON(?))", [json.dumps(repaired[idx])]
            ).fetchone()[0]
            assert is_valid is True
    finally:
        con.close()

    fc = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "id": 1, "properties": {"name": "bowtie"}, "geometry": bowtie},
            {"type": "Feature", "id": 2, "properties": {"name": "valid"}, "geometry": valid_poly},
            {
                "type": "Feature",
                "id": 3,
                "properties": {"name": "degen"},
                "geometry": degenerate_poly,
            },
            {"type": "Feature", "id": 4, "properties": {"name": "has_attr"}, "geometry": None},
            {
                "type": "Feature",
                "properties": {},
                "geometry": {"type": "Polygon", "coordinates": []},
            },
        ],
    }
    gdf = parse_geojson_features(fc, source_r2_key="raw/ga/test.geojson")
    assert gdf["feature_id"].tolist() == ["1", "2", "3", "4"]
    assert gdf.attrs["repaired_invalid_geometries"] == 2
    assert gdf.attrs["dropped_empty_null_geometry_features"] == 1

    # Also verify Esri JSON path repairs invalid rings.
    esri = {
        "geometryType": "esriGeometryPolygon",
        "spatialReference": {"wkid": 4326},
        "features": [
            {
                "attributes": {"OBJECTID": 1, "name": "b"},
                "geometry": {"rings": bowtie["coordinates"]},
            },
            {
                "attributes": {"OBJECTID": 2, "name": "v"},
                "geometry": {"rings": valid_poly["coordinates"]},
            },
            {
                "attributes": {"OBJECTID": 3, "name": "d"},
                "geometry": {"rings": degenerate_poly["coordinates"]},
            },
        ],
    }
    edf = parse_esri_json_to_geojson_df(esri, source_r2_key="raw/wi/dane_test.json")
    assert edf["feature_id"].tolist() == ["1", "2", "3"]
    assert edf.attrs["repaired_invalid_geometries"] == 2


def test_esri_reprojects_hennepin_epsg26915_and_boston_epsg26986() -> None:
    mn_esri = {
        "geometryType": "esriGeometryPolygon",
        "spatialReference": {"wkid": 26915, "latestWkid": 26915},
        "features": [
            {
                "attributes": {"OBJECTID": 1, "NAME_TXT": "Saint Anthony P-01"},
                "geometry": {
                    "rings": [
                        [
                            [483622.0, 4985729.0],
                            [484022.0, 4985729.0],
                            [484022.0, 4985329.0],
                            [483622.0, 4985329.0],
                            [483622.0, 4985729.0],
                        ]
                    ]
                },
            }
        ],
    }
    mn_df = parse_esri_json_to_geojson_df(mn_esri, source_r2_key="raw/mn/hennepin.json")
    assert len(mn_df) == 1
    assert bool(mn_df["coords_valid"].all()) is True
    assert validate_state_bbox(mn_df, state_abbr="MN")["valid"] is True

    ma_esri = {
        "geometryType": "esriGeometryPolygon",
        "spatialReference": {"wkid": 26986, "latestWkid": 26986},
        "features": [
            {
                "attributes": {"OBJECTID": 15, "WP_NAME": "Ashburnham Precinct 2"},
                "geometry": {
                    "rings": [
                        [
                            [170596.0, 931532.0],
                            [171096.0, 931532.0],
                            [171096.0, 931032.0],
                            [170596.0, 931032.0],
                            [170596.0, 931532.0],
                        ]
                    ]
                },
            }
        ],
    }
    ma_df = parse_esri_json_to_geojson_df(ma_esri, source_r2_key="raw/ma/boston.json")
    assert len(ma_df) == 1
    assert bool(ma_df["coords_valid"].all()) is True
    assert validate_state_bbox(ma_df, state_abbr="MA")["valid"] is True


def test_geopackage_repairs_invalid_ring_via_duckdb_sql(tmp_path: Path) -> None:
    gpkg_path = tmp_path / "bowtie.gpkg"
    con = duckdb.connect(":memory:")
    con.execute("LOAD spatial; SET geometry_always_xy = true;")
    try:
        con.execute(
            f"""
            COPY (
                SELECT
                    1 AS objectid,
                    'bowtie' AS name,
                    ST_GeomFromText('POLYGON((0 0, 1 1, 1 0, 0 1, 0 0))') AS geom
            ) TO '{gpkg_path}'
            WITH (FORMAT GDAL, DRIVER 'GPKG', SRS 'EPSG:4326');
            """
        )
    finally:
        con.close()

    df = parse_geopackage_features(gpkg_path, source_r2_key="raw/test/bowtie.gpkg")
    assert len(df) == 1
    assert bool(df["coords_valid"].iloc[0]) is True

    con2 = duckdb.connect(":memory:")
    con2.execute("LOAD spatial;")
    try:
        ok = con2.execute(
            "SELECT ST_IsValid(ST_GeomFromGeoJSON(?))", [df["geometry_json"].iloc[0]]
        ).fetchone()[0]
        assert ok is True
    finally:
        con2.close()


# ---------------------------------------------------------------------------
# T0B-2: Civera GraphQL NDJSON/Envelope/Array + Macomb + AR Tally ENR JSON
# ---------------------------------------------------------------------------


def test_civera_graphql_ndjson_envelope_and_array_and_macomb_control() -> None:
    meta = {
        "_meta": True,
        "state": "CA",
        "county": "san_francisco",
        "cycle": "2025-11-04",
        "event_name": "2025 Nov 04 - Special",
        "contests": [
            {
                "id": "1",
                "office": None,
                "division": {"id": "1", "displayName": "State of California"},
                "ballotQuestion": {
                    "questionNumber": "50",
                    "questionNickname": "Redistricting",
                    "questionText": "Temp maps",
                },
                "candidates": [
                    {"id": "29", "displayName": "Yes", "isWriteIn": False, "party": None},
                    {"id": "22", "displayName": "No", "isWriteIn": False, "party": None},
                    {"id": "26", "displayName": "Undervotes", "isWriteIn": False, "party": None},
                    {"id": "32", "displayName": "Overvotes", "isWriteIn": False, "party": None},
                ],
            }
        ],
    }
    ballots = [
        {
            "id": 1,
            "uuid": "2025-11-04_B3_T2_R82",
            "m": False,
            "a": False,
            "v": [[1, None, None, "29", "Yes", False]],
        },
        {
            "id": 2,
            "uuid": "2025-11-04_B3_T2_R83",
            "m": False,
            "a": True,
            "v": [[1, None, None, "22", "No", False]],
        },
        {
            "id": 3,
            "uuid": "2025-11-04_B3_T2_R84",
            "m": False,
            "a": False,
            "v": [[1, None, None, "26", "Undervotes", False]],
        },
        {
            "id": 4,
            "uuid": "2025-11-04_B3_T2_R85",
            "m": False,
            "a": False,
            "v": [[1, None, None, "32", "Overvotes", False]],
        },
        {
            "id": 5,
            "uuid": "2025-11-04_B3_T2_R86",
            "m": False,
            "a": False,
            "v": [[1, 1, "DEM", "99", "Write-in: Pat", True]],
        },
    ]

    # 1. NDJSON / JSONL
    ndjson_lines = [json.dumps(meta), *[json.dumps(b) for b in ballots]]
    df_nd = aggregate_macomb_jsonl_cvr(ndjson_lines, source_r2_key="raw/civera/sf.jsonl.gz")
    assert set(df_nd["vendor_format"]) == {"civera_graphql_jsonl"}
    assert set(df_nd["jurisdiction_name"]) == {"San Francisco County, CA"}
    assert set(df_nd["election_label"]) == {"2025-11-04"}
    assert set(df_nd["precinct_name"]) == {""}  # No batch/tab/row UUID leak!
    assert int(df_nd["votes"].sum()) == 5
    assert bool(df_nd["is_undervote"].any()) is True
    assert bool(df_nd["is_overvote"].any()) is True
    assert bool(df_nd["is_writein"].any()) is True

    # 2. Single GraphQL envelope
    envelope = json.dumps(
        {
            "data": {
                "contests": meta["contests"],
                "ballots": ballots,
                "cycle": "2025-11-04",
                "state": "CA",
                "county": "san_francisco",
            }
        }
    )
    df_env = aggregate_macomb_jsonl_cvr(envelope.splitlines(), source_r2_key="raw/civera/sf.json")
    assert set(df_env["vendor_format"]) == {"civera_graphql_jsonl"}
    assert int(df_env["votes"].sum()) == 5

    # 3. Multi-object JSON array
    arr = json.dumps([meta, *ballots])
    df_arr = aggregate_macomb_jsonl_cvr(arr.splitlines(), source_r2_key="raw/civera/sf_arr.json")
    assert set(df_arr["vendor_format"]) == {"civera_graphql_jsonl"}
    assert int(df_arr["votes"].sum()) == 5

    # Negative control: Macomb Ballot Verifier JSONL stays macomb_ballot_verifier_jsonl.
    mac_lines = [
        json.dumps(
            {
                "_record_type": "event_header",
                "election_date": "2024-11-05",
                "contests": [
                    {
                        "id": "10",
                        "office": {"name": "President"},
                        "candidates": [{"id": "1", "displayName": "Alice", "isWriteIn": False}],
                    }
                ],
            }
        ),
        json.dumps(
            {
                "isAdjudicated": False,
                "ballotInternalUuid": "2024-11-05_PCT01_0001",
                "votes": [{"contestId": "10", "votedFor": [{"candidateInContest": {"id": "1"}}]}],
            }
        ),
    ]
    df_mac = aggregate_macomb_jsonl_cvr(mac_lines, source_r2_key="raw/mi/macomb.jsonl")
    assert set(df_mac["vendor_format"]) == {"macomb_ballot_verifier_jsonl"}
    assert set(df_mac["precinct_name"]) == {"PCT01"}
    assert int(df_mac["votes"].sum()) == 1


def test_parse_tally_enr_json_appconfig_and_fulldatafile() -> None:
    app_cfg = {"appName": "Tally", "defaultLanguage": "en"}
    assert parse_tally_enr_json(
        app_cfg, source_r2_key="raw/ar_tally_enr/appConfig.json.gz", state_abbr="AR"
    ).empty

    full = {
        "ElectionData": {"ElectionName": "2026 General", "ElectionDate": "2026-11-03"},
        "TurnoutData": {"PrecinctsParticipating": 10, "PrecinctsReporting": 10},
        "ContestData": [
            {
                "ContestId": "1",
                "ContestName": "Governor",
                "Choices": [
                    {"ChoiceId": "1", "ChoiceName": "Alice", "Party": "DEM", "Votes": 1200},
                    {"ChoiceId": "2", "ChoiceName": "Bob", "Party": "REP", "Votes": 800},
                ],
            }
        ],
    }
    df = parse_tally_enr_json(
        full, source_r2_key="raw/ar_tally_enr/FullDataFile.json.gz", state_abbr="AR"
    )
    assert len(df) == 2
    assert set(df["vendor"]) == {"tally_enr_json"}
    assert int(df["votes"].sum()) == 2000


# ---------------------------------------------------------------------------
# T0A-4: Untruncated lineage sidecar & Gate 2 audit tightening
# ---------------------------------------------------------------------------


def test_publish_emits_untruncated_lineage_sidecar_for_512_raw_keys(tmp_path: Path) -> None:
    silver_root = tmp_path / "silver_v1"
    tab_dir = silver_root / "tabular"
    tab_dir.mkdir(parents=True)
    pq_path = tab_dir / "tier29e_rollup.parquet"
    tbl = pa.table(
        {
            "state": pa.array(["AR", "AR"]),
            "metric_value": pa.array(["10", "20"]),
            "_source_r2_key": pa.array(["raw/tier29e/k_000.csv", "raw/tier29e/k_001.csv"]),
        }
    )
    pq.write_table(tbl, pq_path)
    pq_bytes = pq_path.read_bytes()
    pq_sha = hashlib.sha256(pq_bytes).hexdigest()
    pq_md5 = hashlib.md5(pq_bytes).hexdigest()

    raw_shas = {f"raw/tier29e/k_{i:03d}.csv": f"{i:064x}" for i in range(512)}
    _write_receipt(
        pq_path,
        {
            "receipt_version": "silver_receipt.v2",
            "adapter_id": "tabular_csv",
            "parser_version": "w6",
            "silver_r2_key": "silver/v1/tabular/tier29e_rollup.parquet",
            "parquet_sha256": pq_sha,
            "parquet_bytes": len(pq_bytes),
            "md5": pq_md5,
            "raw_sha256": raw_shas,
            "source_urls": [f"r2://dad-spicygov-raw/{k}" for k in sorted(raw_shas)],
        },
    )

    sc_path = tmp_path / "schema_catalog.parquet"
    sc_df = pd.DataFrame(
        [
            {
                c: (
                    "raw/tier29e/k_000.csv"
                    if c == "r2_key"
                    else (
                        "tabular"
                        if c == "route"
                        else (
                            0
                            if c
                            in (
                                "stored_bytes",
                                "raw_bytes",
                                "header_row_index",
                                "header_row_span",
                                "col_count",
                            )
                            else (False if c == "has_bom" else "")
                        )
                    )
                )
                for c in SCHEMA_CATALOG_COLUMNS
            }
        ]
    )
    sc_df.to_parquet(sc_path, index=False)

    out_cat = tmp_path / "manifests" / "silver_catalog.v1.json"

    class _DummyClient:
        bucket = "dad-spicygov-raw"
        account_id = "acct"

    res = publish_silver_release(
        silver_v1_root=silver_root,
        schema_catalog_path=sc_path,
        out_catalog_path=out_cat,
        client=_DummyClient(),  # type: ignore[arg-type]
        dry_run=True,
        auto_shard=False,
        auto_rebuild_indexes=False,
        run_odcs_gate=False,
    )
    assert res["dry_run"] is True
    cat = json.loads(out_cat.read_text(encoding="utf-8"))
    art = cat["families"]["tabular"]["artifacts"][0]
    assert art["raw_r2_key_count"] == 512
    assert len(art["raw_r2_keys"]) == 200
    assert art["raw_r2_keys_truncated"] is True

    sidecar_path = out_cat.parent / "silver_lineage.v1.json"
    assert sidecar_path.is_file()
    sidecar_bytes = sidecar_path.read_bytes()
    assert cat["lineage_sidecar"]["r2_key"] == "manifests/silver_lineage.v1.json"
    assert cat["lineage_sidecar"]["sha256"] == hashlib.sha256(sidecar_bytes).hexdigest()
    assert cat["lineage_sidecar"]["truncated_in_catalog_count"] == 1
    sidecar = json.loads(sidecar_bytes.decode("utf-8"))
    entry = sidecar["entries"]["silver/v1/tabular/tier29e_rollup.parquet"]
    assert len(entry["raw_r2_keys"]) == 512
    assert len(entry["source_urls"]) == 512
    assert entry["raw_r2_keys_truncated"] is False
    assert entry["truncated_in_catalog"] is True


def test_audit_gate2_cvr_headers_per_part_invalid_multigrain_and_rule8(tmp_path: Path) -> None:
    root = tmp_path / "silver_v1"
    (root / "cvr_canonical").mkdir(parents=True)
    (root / "tabular").mkdir(parents=True)

    # 1. Literal CVR repeated header rows caught as P0
    cvr_pq = root / "cvr_canonical" / "bad_headers.parquet"
    cvr_df = pd.DataFrame(
        [
            {
                "vendor_format": "ess_cvr_csv",
                "source_r2_key": "raw/mi/x.csv.gz",
                "source_sha256": "a" * 64,
                "source_trust": "unverified_third_party_mirror",
                "reconciled_vs_official": False,
                "jurisdiction_name": "MI",
                "election_label": "2024",
                "precinct_name": "Precinct",
                "ballot_type": "Ballot Style",
                "contest_name": "President",
                "selection_name": "Alice",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 5,
            }
        ],
        columns=list(CVR_CANONICAL_COLUMNS),
    )
    cvr_df.to_parquet(cvr_pq, index=False)

    # 2. Per-part invalid_* raw-key leakage: part000 tainted, clean sibling part001 NOT tainted
    shared_receipt = {
        "source_urls": ["r2://b/raw/ok/good.csv", "r2://b/raw/invalid_corrupt/bad.csv"],
        "raw_sha256": {
            "raw/ok/good.csv": "1" * 64,
            "raw/invalid_corrupt/bad.csv": "2" * 64,
        },
    }
    p0 = root / "tabular" / "bundle__part000.parquet"
    pd.DataFrame({"state": ["CA"], "_source_r2_key": ["raw/invalid_corrupt/bad.csv"]}).to_parquet(
        p0, index=False
    )
    _write_receipt(p0, shared_receipt)

    p1 = root / "tabular" / "bundle__part001.parquet"
    pd.DataFrame({"state": ["CA"], "_source_r2_key": ["raw/ok/good.csv"]}).to_parquet(
        p1, index=False
    )
    _write_receipt(p1, shared_receipt)

    # 3. Multi-grain EV sheet lacking row_grain -> P0
    ev_bad = root / "tabular" / "sc_ev_bad.parquet"
    pd.DataFrame(
        [
            {"Jurisdiction": "South Carolina", "Poll Place": None, "Total": "100"},
            {"Jurisdiction": "Abbeville", "Poll Place": None, "Total": "100"},
            {"Jurisdiction": None, "Poll Place": "Site 1", "Total": "100"},
        ]
    ).to_parquet(ev_bad, index=False)

    # 4. Rule 8 empty-string null masking past row 5 (row 20)
    r8 = root / "tabular" / "rule8_late_empty.parquet"
    notes = [f"v{i}" for i in range(25)]
    notes[20] = ""
    pd.DataFrame({"id": [str(i) for i in range(25)], "note": notes}).to_parquet(r8, index=False)

    rep = audit_silver_directory(root, require_documented_provenance=False, workers=1)
    assert rep["verdict"] == "FAIL"
    p0_by_file_gate = {(f["file"], f["gate"]) for f in rep["p0_failures"]}
    assert ("cvr_canonical/bad_headers.parquet", "cvr_repeated_header_row_leak") in p0_by_file_gate
    assert ("tabular/bundle__part000.parquet", "invalid_raw_key_leak") in p0_by_file_gate
    assert ("tabular/bundle__part001.parquet", "invalid_raw_key_leak") not in p0_by_file_gate
    assert ("tabular/sc_ev_bad.parquet", "tabular_multigrain_missing_row_grain") in p0_by_file_gate

    r8_warns = [
        w
        for w in rep["p1_warnings"]
        if w.get("file") == "tabular/rule8_late_empty.parquet"
        and w.get("gate") == "tabular_empty_string_null_masking"
    ]
    assert len(r8_warns) == 1
    assert r8_warns[0]["masked_row_count"] == 1


# ---------------------------------------------------------------------------
# Blind Reviewer P1/P2 regression tests
# ---------------------------------------------------------------------------


def test_geojson_and_gpkg_survive_unrepairable_rings_and_1pt_linestring(tmp_path: Path) -> None:
    unclosed_poly = {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]],
    }
    one_pt_line = {"type": "LineString", "coordinates": [[0.0, 0.0]]}
    valid_poly = {
        "type": "Polygon",
        "coordinates": [
            [[-84.5, 33.7], [-84.3, 33.7], [-84.3, 33.9], [-84.5, 33.9], [-84.5, 33.7]]
        ],
    }

    repaired, stats = validate_and_repair_geojson_geometries_duckdb(
        [unclosed_poly, one_pt_line, valid_poly],
        repair_invalid=True,
    )
    assert stats["unrepairable_count"] == 2
    assert stats["repaired_count"] == 0
    assert repaired[0] == {}
    assert repaired[1] == {}
    assert repaired[2] == valid_poly

    fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": 1,
                "properties": {"n": "unclosed"},
                "geometry": unclosed_poly,
            },
            {"type": "Feature", "id": 2, "properties": {"n": "line1"}, "geometry": one_pt_line},
            {"type": "Feature", "id": 3, "properties": {"n": "ok"}, "geometry": valid_poly},
        ],
    }
    gdf = parse_geojson_features(fc, source_r2_key="raw/ga/mixed_unrepairable.geojson")
    assert gdf["feature_id"].tolist() == ["3"]
    assert gdf.attrs["dropped_unrepairable_geometries"] == 2

    # GeoPackage path: unclosed polygon ring dropped via TRY(ST_MakeValid), valid sibling kept.
    gpkg_path = tmp_path / "unclosed_and_valid.gpkg"
    con = duckdb.connect(":memory:")
    con.execute("LOAD spatial; SET geometry_always_xy = true;")
    try:
        con.execute(
            f"""
            COPY (
                SELECT 1 AS objectid, 'bad' AS name,
                       ST_GeomFromGeoJSON('{json.dumps(unclosed_poly)}') AS geom
                UNION ALL
                SELECT 2 AS objectid, 'good' AS name,
                       ST_GeomFromGeoJSON('{json.dumps(valid_poly)}') AS geom
            ) TO '{gpkg_path}'
            WITH (FORMAT GDAL, DRIVER 'GPKG', SRS 'EPSG:4326');
            """
        )
    finally:
        con.close()

    gpkg_df = parse_geopackage_features(gpkg_path, source_r2_key="raw/test/mixed.gpkg")
    assert gpkg_df["feature_id"].tolist() == ["2"]
    assert gpkg_df.attrs["dropped_unrepairable_geometries"] == 1


def test_merge_live_lineage_carries_forward_and_hydrates_truncated_receipt(tmp_path: Path) -> None:
    # Negative control: _lineage_entry_from_parts never hardcodes raw_r2_keys_truncated=False.
    partial_entry = _lineage_entry_from_parts(
        silver_r2_key="silver/v1/tabular/partial.parquet",
        receipt_r2_key="silver/v1/tabular/partial.parquet.sha256.json",
        family="tabular",
        lineage={
            "raw_r2_key_count": 250,
            "raw_r2_keys": [f"raw/p/k_{i:03d}.csv" for i in range(200)],
            "raw_r2_keys_truncated": True,
        },
    )
    assert partial_entry["raw_r2_keys_truncated"] is True

    # Build staged Parquet + receipt + schema catalog.
    silver_root = tmp_path / "silver_v1"
    (silver_root / "tabular").mkdir(parents=True)
    staged_pq = silver_root / "tabular" / "staged_new.parquet"
    pq.write_table(
        pa.table({"state": ["AR"], "_source_r2_key": ["raw/staged/s0.csv"]}),
        staged_pq,
    )
    s_bytes = staged_pq.read_bytes()
    s_sha = hashlib.sha256(s_bytes).hexdigest()
    s_md5 = hashlib.md5(s_bytes).hexdigest()
    _write_receipt(
        staged_pq,
        {
            "receipt_version": "silver_receipt.v2",
            "adapter_id": "tabular_csv",
            "parser_version": "w6",
            "silver_r2_key": "silver/v1/tabular/staged_new.parquet",
            "parquet_sha256": s_sha,
            "parquet_bytes": len(s_bytes),
            "md5": s_md5,
            "raw_sha256": {"raw/staged/s0.csv": "a" * 64},
            "source_urls": ["r2://dad-spicygov-raw/raw/staged/s0.csv"],
        },
    )
    sc_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame(
        [
            {
                c: (
                    "raw/staged/s0.csv"
                    if c == "r2_key"
                    else (
                        "tabular"
                        if c == "route"
                        else (
                            0
                            if c
                            in (
                                "stored_bytes",
                                "raw_bytes",
                                "header_row_index",
                                "header_row_span",
                                "col_count",
                            )
                            else (False if c == "has_bom" else "")
                        )
                    )
                )
                for c in SCHEMA_CATALOG_COLUMNS
            }
        ]
    ).to_parquet(sc_path, index=False)

    # Verify build_final_silver_catalog emits no internal _lineage_entries_full key.
    out_lin: dict[str, dict[str, Any]] = {}
    built = build_final_silver_catalog(
        silver_root,
        schema_catalog_path=sc_path,
        audit_receipt={
            "verdict": "PASS",
            "parquets_audited": 1,
            "p0_failure_count": 0,
            "p1_warning_count": 0,
        },
        lineage_entries_out=out_lin,
    )
    assert "_lineage_entries_full" not in built
    assert "silver/v1/tabular/staged_new.parquet" in out_lin

    # Build two carried-forward live artifacts:
    # - carried_a: already complete in prior silver_lineage.v1.json (must NOT refetch receipt)
    # - carried_b: 250 keys truncated to 200 in prior catalog, missing from prior lineage
    #   (first rollout -> must hydrate full 250 keys from live .sha256.json receipt)
    carried_a_key = "silver/v1/tabular/carried_a.parquet"
    carried_b_key = "silver/v1/tabular/carried_b.parquet"
    a_pq_bytes = staged_pq.read_bytes()
    b_pq_bytes = staged_pq.read_bytes()
    a_sha, a_md5 = hashlib.sha256(a_pq_bytes).hexdigest(), hashlib.md5(a_pq_bytes).hexdigest()
    b_sha, b_md5 = hashlib.sha256(b_pq_bytes).hexdigest(), hashlib.md5(b_pq_bytes).hexdigest()
    b_all_keys = [f"raw/cb/k_{i:03d}.csv" for i in range(250)]
    b_rec_bytes = json.dumps(
        {
            "receipt_version": "silver_receipt.v2",
            "adapter_id": "tabular_csv",
            "parser_version": "w5",
            "silver_r2_key": carried_b_key,
            "parquet_sha256": b_sha,
            "parquet_bytes": len(b_pq_bytes),
            "md5": b_md5,
            "raw_sha256": {k: f"{idx:064x}" for idx, k in enumerate(b_all_keys)},
            "source_urls": [f"r2://dad-spicygov-raw/{k}" for k in b_all_keys],
        }
    ).encode("utf-8")

    prior_lineage_bytes = json.dumps(
        {
            "schema_version": "eavs_silver_lineage.v1",
            "catalog_r2_key": "manifests/silver_catalog.v1.json",
            "entries": {
                carried_a_key: {
                    "silver_r2_key": carried_a_key,
                    "receipt_r2_key": f"{carried_a_key}.sha256.json",
                    "family": "tabular",
                    "adapter_id": "tabular_csv",
                    "parser_version": "w5",
                    "raw_r2_key_count": 2,
                    "raw_r2_keys": ["raw/ca/0.csv", "raw/ca/1.csv"],
                    "raw_r2_keys_truncated": False,
                    "truncated_in_catalog": False,
                    "source_urls": [
                        "r2://dad-spicygov-raw/raw/ca/0.csv",
                        "r2://dad-spicygov-raw/raw/ca/1.csv",
                    ],
                    "source_urls_count": 2,
                    "raw_input_sha256_count": 2,
                    "entity_grain": "",
                    "source_trust": "",
                    "promoted_from_enclave_sha256": "",
                    "remapped_from_r2_key": "",
                }
            },
        }
    ).encode("utf-8")

    live_catalog_bytes = json.dumps(
        {
            "schema_version": "eavs_silver_catalog.v1",
            "release_ordinal": 1,
            "families": {
                "tabular": {
                    "parquet_count": 2,
                    "row_count": 2,
                    "parquet_bytes": len(a_pq_bytes) + len(b_pq_bytes),
                    "artifacts": [
                        {
                            "silver_r2_key": carried_a_key,
                            "receipt_r2_key": f"{carried_a_key}.sha256.json",
                            "adapter_id": "tabular_csv",
                            "parser_version": "w5",
                            "raw_r2_key_count": 2,
                            "raw_r2_keys": ["raw/ca/0.csv", "raw/ca/1.csv"],
                            "raw_r2_keys_truncated": False,
                            "source_urls": [
                                "r2://dad-spicygov-raw/raw/ca/0.csv",
                                "r2://dad-spicygov-raw/raw/ca/1.csv",
                            ],
                            "parquet_bytes": len(a_pq_bytes),
                            "parquet_sha256": a_sha,
                            "parquet_md5": a_md5,
                            "row_count": 1,
                            "col_count": 2,
                        },
                        {
                            "silver_r2_key": carried_b_key,
                            "receipt_r2_key": f"{carried_b_key}.sha256.json",
                            "adapter_id": "tabular_csv",
                            "parser_version": "w5",
                            "raw_r2_key_count": 250,
                            "raw_r2_keys": b_all_keys[:200],
                            "raw_r2_keys_truncated": True,
                            "source_urls": [f"r2://dad-spicygov-raw/{k}" for k in b_all_keys[:200]],
                            "parquet_bytes": len(b_pq_bytes),
                            "parquet_sha256": b_sha,
                            "parquet_md5": b_md5,
                            "row_count": 1,
                            "col_count": 2,
                        },
                    ],
                }
            },
        }
    ).encode("utf-8")

    class _MemR2Client:
        bucket = "dad-spicygov-raw"
        account_id = "acct"

        def __init__(self, objs: dict[str, bytes]) -> None:
            self.objs = dict(objs)
            self.stream_reads: list[str] = []

        def list_objects(self, prefix: str = "") -> list[R2ObjectInfo]:
            return [
                R2ObjectInfo(
                    key=k,
                    size=len(v),
                    etag=hashlib.md5(v).hexdigest(),
                )
                for k, v in sorted(self.objs.items())
                if k.startswith(prefix)
            ]

        def put_bytes(self, key: str, data: bytes, content_type: str = "") -> None:
            _ = content_type
            self.objs[key] = bytes(data)

        def put_file(self, key: str, path: Path, content_type: str = "") -> tuple[str, str, int]:
            _ = content_type
            data = path.read_bytes()
            self.objs[key] = data
            return hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest(), len(data)

        def put_json(self, key: str, payload: Any) -> bytes:
            data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
            self.objs[key] = data
            return data

        def stream_verify_object(
            self,
            key: str,
            *,
            expected_size: int | None = None,
            expected_etag: str | None = None,
            capture_max_bytes: int = 0,
        ) -> StreamVerificationResult:
            _ = (expected_size, expected_etag, capture_max_bytes)
            self.stream_reads.append(key)
            data = self.objs[key]
            md5 = hashlib.md5(data).hexdigest()
            return StreamVerificationResult(
                key=key,
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                md5=md5,
                etag=md5,
                body=data,
            )

    fake_client = _MemR2Client(
        {
            "manifests/silver_catalog.v1.json": live_catalog_bytes,
            "manifests/silver_lineage.v1.json": prior_lineage_bytes,
            carried_a_key: a_pq_bytes,
            carried_b_key: b_pq_bytes,
            f"{carried_b_key}.sha256.json": b_rec_bytes,
        }
    )
    out_cat = tmp_path / "manifests" / "silver_catalog.v1.json"
    res = publish_silver_release(
        silver_v1_root=silver_root,
        schema_catalog_path=sc_path,
        out_catalog_path=out_cat,
        client=fake_client,  # type: ignore[arg-type]
        merge_live=True,
        auto_shard=False,
        auto_rebuild_indexes=False,
        run_odcs_gate=False,
        workers=1,
    )
    assert res["carried_forward_count"] == 2
    assert f"{carried_a_key}.sha256.json" not in fake_client.stream_reads
    assert f"{carried_b_key}.sha256.json" in fake_client.stream_reads

    uploaded_lineage = json.loads(
        fake_client.objs["manifests/silver_lineage.v1.json"].decode("utf-8")
    )
    ea = uploaded_lineage["entries"][carried_a_key]
    eb = uploaded_lineage["entries"][carried_b_key]
    assert ea["raw_r2_keys"] == ["raw/ca/0.csv", "raw/ca/1.csv"]
    assert ea["raw_r2_keys_truncated"] is False
    assert len(eb["raw_r2_keys"]) == 250
    assert eb["raw_r2_keys_truncated"] is False
    assert eb["truncated_in_catalog"] is True


def test_civera_minified_unwrapped_envelope_and_no_meta_clears_macomb_default() -> None:
    single_line = json.dumps(
        {
            "state": "ID",
            "county": "ada",
            "cycle": "2023-03-14",
            "contests": [
                {
                    "id": "2129",
                    "division": {"displayName": "Kuna SD"},
                    "ballotQuestion": {"questionText": "Bond"},
                    "candidates": [{"id": "1", "displayName": "Yes", "isWriteIn": False}],
                }
            ],
            "ballots": [
                {
                    "id": 1,
                    "uuid": "U1",
                    "m": False,
                    "a": False,
                    "v": [[2129, None, None, "1", "Yes", False]],
                }
            ],
        }
    )
    df_env = aggregate_macomb_jsonl_cvr([single_line], source_r2_key="raw/civera/ada.json")
    assert set(df_env["vendor_format"]) == {"civera_graphql_jsonl"}
    assert set(df_env["jurisdiction_name"]) == {"Ada County, ID"}
    assert int(df_env["votes"].sum()) == 1

    # _meta-less Civera JSONL must NOT inherit default "Macomb County, MI".
    nometa_line = json.dumps(
        {"id": 1, "uuid": "U2", "m": False, "a": False, "v": [[1, None, None, "2", "No", False]]}
    )
    df_nm = aggregate_macomb_jsonl_cvr([nometa_line], source_r2_key="raw/civera/unknown.jsonl")
    assert set(df_nm["vendor_format"]) == {"civera_graphql_jsonl"}
    assert set(df_nm["jurisdiction_name"]) == {""}
    assert int(df_nm["votes"].sum()) == 1


def test_ev_state_named_county_guard_excel_and_bom_parity(tmp_path: Path) -> None:
    # 1. State-named US counties (Washington, Delaware, Ohio) stay county_total when elec_col
    #    is populated and total does not reconcile to the remaining counties' sum.
    mixed = pd.DataFrame(
        [
            {
                "Jurisdiction": "South Carolina",
                "Election Name": None,
                "Poll Place": None,
                "Total": "500",
            },
            {
                "Jurisdiction": "Washington",
                "Election Name": "Statewide General Election",
                "Poll Place": None,
                "Total": "150",
            },
            {
                "Jurisdiction": "Delaware",
                "Election Name": "Statewide General Election",
                "Poll Place": None,
                "Total": "200",
            },
            {
                "Jurisdiction": "Ohio",
                "Election Name": "Statewide General Election",
                "Poll Place": None,
                "Total": "150",
            },
            {"Jurisdiction": None, "Election Name": None, "Poll Place": "Site W", "Total": "150"},
            {"Jurisdiction": None, "Election Name": None, "Poll Place": "Site D", "Total": "200"},
            {"Jurisdiction": None, "Election Name": None, "Poll Place": "Site O", "Total": "150"},
        ]
    )
    ann = annotate_early_voting_row_grain(mixed)
    assert ann["row_grain"].tolist() == [
        "state_total",
        "county_total",
        "county_total",
        "county_total",
        "polling_site",
        "polling_site",
        "polling_site",
    ]

    # 2. Excel multigrain EV sheet annotates row_grain and drops trailing orphan footer row.
    xlsx_path = tmp_path / "ev_multigrain.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Jurisdiction", "Election Name", "Poll Place", "D1", "D2", "D3", "D4", "Total"])
    ws.append(["South Carolina", None, None, "100", "100", "100", "100", "400"])
    ws.append(["Washington", "Gen", None, "40", "40", "40", "40", "160"])
    ws.append([None, None, "Site W", "40", "40", "40", "40", "160"])
    ws.append(["Aiken", "Gen", None, "60", "60", "60", "60", "240"])
    ws.append([None, None, "Site A", "60", "60", "60", "60", "240"])
    ws.append([None, None, None, "999999", None, None, None, None])
    wb.save(xlsx_path)

    sheets = read_excel_workbook_calamine(xlsx_path)
    ev_df = next(iter(sheets.values()))
    assert "row_grain" in ev_df.columns
    assert "999999" not in ev_df["D1"].astype(str).tolist()
    assert ev_df["row_grain"].tolist() == [
        "state_total",
        "county_total",
        "polling_site",
        "county_total",
        "polling_site",
    ]

    # 3. BOM stripping in is_cvr_meta_column + precinctname parity in audit_silver_outputs.
    assert is_cvr_meta_column("\ufeffcontest") is True
    assert is_cvr_meta_column("\ufeffMachineSerial") is True

    root = tmp_path / "audit_bom"
    (root / "cvr_canonical").mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "vendor_format": "ess_cvr_csv",
                "source_r2_key": "raw/mi/x.csv.gz",
                "source_sha256": "a" * 64,
                "source_trust": "unverified_third_party_mirror",
                "reconciled_vs_official": False,
                "jurisdiction_name": "MI",
                "election_label": "2024",
                "precinct_name": "precinctname",
                "ballot_type": "Ballot Style",
                "contest_name": "President",
                "selection_name": "Alice",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 3,
            }
        ],
        columns=list(CVR_CANONICAL_COLUMNS),
    ).to_parquet(root / "cvr_canonical" / "pn_hdr.parquet", index=False)
    rep = audit_silver_directory(root, require_documented_provenance=False, workers=1)
    assert any(f["gate"] == "cvr_repeated_header_row_leak" for f in rep["p0_failures"])


def test_w2a_ar_opaque_uuid_enr_quarantined_and_named_kept(tmp_path: Path) -> None:
    from r2_silver_intake.intake.oracle import (
        KNOWN_OPAQUE_UUID_ENR_KEYS,
        MirrorFileInput,
        evaluate_mirror_batch,
        lookup_mirror_quarantine_or_remap,
    )
    from r2_silver_intake.intake.registry import route_probe_record
    from r2_silver_intake.intake.writers import stamp_parquet_receipt

    assert len(KNOWN_OPAQUE_UUID_ENR_KEYS) == 9
    sample_opaque_key = (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260106_232c8b44_2026_january_special_election_FullDataFile.json.gz"
    )
    assert sample_opaque_key in KNOWN_OPAQUE_UUID_ENR_KEYS

    for rk in KNOWN_OPAQUE_UUID_ENR_KEYS:
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        assert q_entry is not None
        assert q_entry[0] == "OPAQUE_UUID_ENR"
        assert remap_dir is None
        route = route_probe_record(
            {
                "r2_key": rk,
                "detected_format": "json",
                "vendor_hint": "tally_enr_json",
                "quarantine_reason": q_entry[0],
            }
        )
        assert route == "quarantine_mislabel"

    for apply_remaps in (False, True):
        verdicts = evaluate_mirror_batch(
            [MirrorFileInput(r2_key=sample_opaque_key, state_folder="AR", expected_year="2026")],
            apply_remap_overrides=apply_remaps,
        )
        assert len(verdicts) == 1
        assert verdicts[0].verdict == "OPAQUE_UUID_ENR"
        assert verdicts[0].admissible_for_l1 is False

    # Named 2026 AR files must NOT be quarantined.
    for named_key in (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20261215_61533870_2026_special_general_election_senate_18_FullDataFile.json.gz",
        "raw/fetched-tier-bc/tier17_github_tally_ncs3/ar_tally_enr/"
        "ar_2026g_tally_FullDataFile.json.gz",
    ):
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(named_key)
        assert q_entry is None
        assert remap_dir is None
        assert (
            route_probe_record(
                {
                    "r2_key": named_key,
                    "detected_format": "json",
                    "vendor_hint": "enhancedvoting_json",
                    "quarantine_reason": "",
                }
            )
            == "json_enr"
        )

    # Defense-in-depth: parse_tally_enr_json emits 0 rows on opaque UUID-only payload.
    opaque_payload = {
        "ElectionData": {"ElectionID": "232c8b44-41a9-48d0-99bd-68eeb1bd6692", "IsOfficial": True},
        "TurnoutData": {"RegisteredVoters": 37301, "TotalBallotsCast": 4421},
        "ContestData": [
            {
                "ContestID": "b68ee089-b49f-4856-9da7-6687cc0e0159",
                "TotalVotes": 1434,
                "Choices": [
                    {
                        "ChoiceID": "9925352a-9a50-4e2d-b34a-9b64b4d6b735",
                        "PartyID": "4c1a540e-cfe4-4ba0-8435-1dd7c3eeb1e6",
                        "TotalVotes": 1434,
                    }
                ],
            }
        ],
    }
    assert parse_tally_enr_json(opaque_payload, source_r2_key=sample_opaque_key).empty

    # Gate 2 audit catches leaked opaque-UUID AR key as P0.
    root = tmp_path / "audit_ar_uuid"
    (root / "enr").mkdir(parents=True)
    pq_path = root / "enr" / "ar_leak.parquet"
    pd.DataFrame(
        [
            {
                "vendor": "tally_enr_json",
                "source_r2_key": sample_opaque_key,
                "source_sha256": "a" * 64,
                "source_trust": "official_or_primary",
                "election_name": "",
                "election_date": "",
                "state_abbr": "AR",
                "jurisdiction_name": "",
                "precinct_name": "",
                "contest_id": "b68ee089",
                "contest_name": "b68ee089",
                "contest_type": "",
                "vote_for": 1,
                "choice_id": "9925352a",
                "choice_name": "9925352a",
                "party": "",
                "vote_type": "Total",
                "votes": 1434,
                "precincts_participating": 10,
                "precincts_reported": 10,
                "vendor_total_votes": 1434,
                "is_virtual_precinct": False,
                "jurisdiction_level": "statewide",
                "is_summary": False,
            }
        ]
    ).to_parquet(pq_path, index=False)
    stamp_parquet_receipt(
        pq_path,
        source_urls=[f"r2://dad-spicygov-raw/{sample_opaque_key}"],
        entity_grain="voter_aggregate",
        raw_sha256={sample_opaque_key: "a" * 64},
        visibility="public",
        parser_version="test@1",
        adapter_id="tally_enr_json",
        silver_r2_key="silver/v1/enr/ar_leak.parquet",
    )
    rep = audit_silver_directory(root, require_documented_provenance=False, workers=1)
    assert any(f["gate"] == "mislabel_or_manual_quarantine_leak" for f in rep["p0_failures"])


def test_w2a_sqlite_wave_meta_preserved_in_catalog_and_merge_live(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from r2_silver_intake.intake.writers import stamp_parquet_receipt

    for var in ("DAD_RAW_R2_ACCESS_KEY_ID", "R2_ACCESS_KEY_ID"):
        monkeypatch.delenv(var, raising=False)

    silver_root = tmp_path / "silver_v1"
    (silver_root / "tabular").mkdir(parents=True)
    pq_path = silver_root / "tabular" / "sqlite_tbl.parquet"
    pd.DataFrame({"county": ["Ada"], "votes": ["10"]}).to_parquet(pq_path, index=False)
    stamp_parquet_receipt(
        pq_path,
        source_urls=["r2://dad-spicygov-raw/raw/db/sample.sqlite"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/db/sample.sqlite": "b" * 64},
        visibility="public",
        parser_version="sqlite@2.0.0",
        adapter_id="sqlite",
        silver_r2_key="silver/v1/tabular/sqlite_tbl.parquet",
    )

    sc_path = tmp_path / "sc.parquet"
    pd.DataFrame(
        [
            {
                c: (
                    "raw/db/sample.sqlite"
                    if c == "r2_key"
                    else (
                        "b" * 64
                        if c == "sha256"
                        else (
                            "sqlite"
                            if c in ("detected_format", "route")
                            else (
                                "[]"
                                if c in ("columns_json", "pii_columns_json")
                                else (
                                    0
                                    if c
                                    in (
                                        "stored_bytes",
                                        "raw_bytes",
                                        "header_row_index",
                                        "header_row_span",
                                        "col_count",
                                    )
                                    else (False if c == "has_bom" else "")
                                )
                            )
                        )
                    )
                )
                for c in SCHEMA_CATALOG_COLUMNS
            }
        ]
    ).to_parquet(sc_path, index=False)

    wave_cat = tmp_path / "wave_cat.json"
    wave_cat.write_text(
        json.dumps(
            {
                "families": {
                    "tabular": {"candidates": 5, "processed_files": 5, "artifacts": []},
                    "sqlite": {
                        "candidates": 2,
                        "processed_files": 1,
                        "skipped_files": 1,
                        "pii_blocked_tables": ["voters"],
                        "artifacts": [],
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    built = build_final_silver_catalog(
        silver_root,
        schema_catalog_path=sc_path,
        audit_receipt={
            "verdict": "PASS",
            "parquets_audited": 1,
            "p0_failure_count": 0,
            "p1_warning_count": 0,
        },
        wave_catalogs=[wave_cat],
    )
    assert "sqlite" not in built["families"]
    assert built["families"]["tabular"]["pipeline_stats"]["processed_files"] == 5
    assert (
        built["families"]["tabular"]["pipeline_stats_by_runner"]["sqlite"]["processed_files"] == 1
    )
    assert built["families"]["tabular"]["pipeline_stats_by_runner"]["sqlite"][
        "pii_blocked_tables"
    ] == ["voters"]

    # Also verify sqlite-only wave catalog preserves runner stats without overwriting tabular.
    sqlite_only_cat = tmp_path / "sqlite_only.json"
    sqlite_only_cat.write_text(
        json.dumps(
            {
                "families": {
                    "sqlite": {"candidates": 3, "processed_files": 2, "artifacts": []},
                }
            }
        ),
        encoding="utf-8",
    )
    built_sq = build_final_silver_catalog(
        silver_root,
        schema_catalog_path=sc_path,
        audit_receipt={
            "verdict": "PASS",
            "parquets_audited": 1,
            "p0_failure_count": 0,
            "p1_warning_count": 0,
        },
        wave_catalogs=[sqlite_only_cat],
    )
    assert "pipeline_stats" not in built_sq["families"]["tabular"]
    assert (
        built_sq["families"]["tabular"]["pipeline_stats_by_runner"]["sqlite"]["processed_files"]
        == 2
    )

    # Verify --merge-live merges pipeline_stats_by_runner cleanly (preserving untouched runners
    # while overriding staged runner keys).
    from r2_silver_intake.cli.publish_silver_release import _merge_live_catalog_entries

    live_cat = {
        "families": {
            "tabular": {
                "parquet_count": 0,
                "row_count": 0,
                "parquet_bytes": 0,
                "pipeline_stats": {"processed_files": 99},
                "pipeline_stats_by_runner": {
                    "sqlite": {"processed_files": 1},
                    "other_runner": {"processed_files": 7},
                },
                "artifacts": [],
            }
        },
        "derived_families": {},
    }
    _merge_live_catalog_entries(
        built_sq,
        live_catalog=live_cat,
        existing_objects={},
        staged_keys={"silver/v1/tabular/sqlite_tbl.parquet"},
        staged_base_keys={"silver/v1/tabular/sqlite_tbl.parquet"},
        explicit_prune_keys=set(),
    )
    assert built_sq["families"]["tabular"]["pipeline_stats"] == {"processed_files": 99}
    assert built_sq["families"]["tabular"]["pipeline_stats_by_runner"] == {
        "sqlite": {"candidates": 3, "processed_files": 2},
        "other_runner": {"processed_files": 7},
    }


def test_parse_cvr_zip_skips_dominion_manifest_csv_sidecars(tmp_path: Path) -> None:
    import zipfile

    from r2_silver_intake.intake.adapters.archive_unpacker import parse_cvr_zip

    zpath = tmp_path / "ca_alameda_2024_cvr_manifests.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr(
            "Alameda County CVR manifests/csv/PrecinctPortionManifest.csv",
            "Description,Id,ExternalId,DistrictId\nPCT 1102,1,1102,193\nPCT 2160,2,2160,203\n",
        )
        zf.writestr(
            "Alameda County CVR manifests/csv/CandidateManifest.csv",
            "Description,Id,ContestId,PartyId\nAlice,10,1,1\n",
        )
        zf.writestr(
            "Alameda County CVR manifests/csv/Configuration.csv",
            "Key,Value\nIncludeTabulatorFilter,1\nSplitFilesPerBatch,1\n",
        )
    df = parse_cvr_zip(
        zpath,
        source_r2_key="raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_alameda_2024_cvr_manifests.zip",
        source_sha256="c" * 64,
        state_abbr="CA",
        county_or_jurisdiction="Alameda",
        cycle=2024,
        source_trust="official_or_primary",
    )
    assert df.empty
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)


def test_parse_rcv_tar_xz_skips_dominion_manifest_csv_sidecars(tmp_path: Path) -> None:
    import io
    import tarfile

    from r2_silver_intake.intake.adapters.archive_unpacker import parse_rcv_tar_xz

    tpath = tmp_path / "ca_alameda_2024_rcv_manifests.tar.xz"
    members = {
        "Alameda/csv/PrecinctPortionManifest.csv": (
            b"Description,Id,ExternalId,DistrictId\nPCT 1102,1,1102,193\nPCT 2160,2,2160,203\n"
        ),
        "Alameda/csv/Configuration.csv": b"Key,Value\nIncludeTabulatorFilter,1\n",
        "Alameda/csv/CandidateManifest.csv.gz": __import__("gzip").compress(
            b"Description,Id,ContestId,PartyId\nAlice,10,1,1\n"
        ),
    }
    with tarfile.open(tpath, "w:xz") as tf:
        for mname, payload in members.items():
            ti = tarfile.TarInfo(name=mname)
            ti.size = len(payload)
            tf.addfile(ti, io.BytesIO(payload))

    df = parse_rcv_tar_xz(
        tpath,
        source_r2_key=(
            "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_alameda_2024_rcv_manifests.tar.xz"
        ),
        source_sha256="d" * 64,
        state_abbr="CA",
        county_or_jurisdiction="Alameda",
        cycle=2024,
        source_trust="official_or_primary",
    )
    assert df.empty
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)


def test_parse_private_cvr_zip_skips_dominion_manifest_csv_sidecars(tmp_path: Path) -> None:
    import zipfile

    from r2_silver_intake.cli.normalize_r2_private_enclave import _parse_private_cvr_zip

    zpath = tmp_path / "ca_alameda_2024_private_cvr_manifests.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr(
            "Alameda County CVR manifests/csv/PrecinctPortionManifest.csv",
            "Description,Id,ExternalId,DistrictId\nPCT 1102,1,1102,193\n",
        )
        zf.writestr(
            "Alameda County CVR manifests/csv/Configuration.csv",
            "Key,Value\nIncludeTabulatorFilter,1\n",
        )
        zf.writestr(
            "Alameda County CVR manifests/csv/CandidateManifest.csv",
            "Description,Id,ContestId,PartyId\nAlice,10,1,1\n",
        )
    df = _parse_private_cvr_zip(
        zpath,
        source_r2_key=(
            "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_alameda_2024_private_cvr_manifests.zip"
        ),
        source_sha256="e" * 64,
        state_abbr="CA",
        cycle=2024,
        source_trust="official_or_primary",
        tmp_root=tmp_path / "work",
    )
    assert df.empty
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)


def test_parse_clarity_detail_xls_spreadsheetml_merge_across_and_blank_col0() -> None:
    import io
    import zipfile

    from r2_silver_intake.intake.adapters.archive_unpacker import (
        _parse_spreadsheetml_xml_sheets,
        parse_clarity_detail_xls,
    )

    xml_bytes = (
        "<?xml version='1.0'?>"
        "<?mso-application progid='Excel.Sheet'?>"
        '<s:Workbook xmlns:s="urn:schemas-microsoft-com:office:spreadsheet">'
        '<s:Worksheet s:Name="Table of Contents"><s:Table>'
        '<s:Row><s:Cell s:MergeAcross="1">'
        '<s:Data s:Type="String">Table of Contents</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">Page</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Contest</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">3</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Electors of President</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">4</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Senator</s:Data></s:Cell></s:Row>'
        "</s:Table></s:Worksheet>"
        '<s:Worksheet s:Name="Registered Voters"><s:Table>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Registered Voters</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Ballots Cast</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">Bellevue Township, Precinct 1</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">2473</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">1768</s:Data></s:Cell></s:Row>'
        "</s:Table></s:Worksheet>"
        '<s:Worksheet s:Name="3"><s:Table>'
        '<s:Row><s:Cell s:MergeAcross="4"><s:Data s:Type="String">'
        "Electors of President and Vice-President of the United States ( 1)"
        "</s:Data></s:Cell></s:Row>"
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell s:MergeAcross="2"><s:Data s:Type="String">'
        "Joseph R. Biden/Kamala D. Harris"
        "</s:Data></s:Cell>"
        '<s:Cell s:MergeAcross="2"><s:Data s:Type="String">'
        "Donald J. Trump/Michael R. Pence"
        "</s:Data></s:Cell>"
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Registered Voters</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total Votes</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total Votes</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">Bellevue Township, Precinct 1</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">2473</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">294</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">152</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">446</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">441</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">850</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">1291</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">1737</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">Total:</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">2473</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">294</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">152</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">446</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">441</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">850</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">1291</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">1737</s:Data></s:Cell></s:Row>'
        "</s:Table></s:Worksheet>"
        '<s:Worksheet s:Name="4"><s:Table>'
        '<s:Row><s:Cell><s:Data s:Type="String">Senator</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell s:Index="3" s:MergeAcross="2">'
        '<s:Data s:Type="String">Alice</s:Data></s:Cell>'
        '<s:Cell s:Index="7" s:MergeAcross="1">'
        '<s:Data s:Type="String">Bob</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Registered Voters</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total Votes</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Registered Voters</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        "</s:Row>"
        '<s:Row><s:Cell><s:Data s:Type="String">Pct 1</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">500</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">10</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">20</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">30</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">500</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">5</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">7</s:Data></s:Cell></s:Row>'
        "</s:Table></s:Worksheet>"
        '<s:Worksheet s:Name="17"><s:Table>'
        '<s:Row><s:Cell s:MergeAcross="4">'
        '<s:Data s:Type="String">County Commissioner 1st District ( 1)</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell s:MergeAcross="2"><s:Data s:Type="String">Carol</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Registered Voters</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total Votes</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">Pct 1</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">500</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">40</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">60</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">100</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">100</s:Data></s:Cell></s:Row>'
        "</s:Table></s:Worksheet>"
        '<s:Worksheet s:Name="15"><s:Table>'
        '<s:Row><s:Cell s:MergeAcross="4">'
        '<s:Data s:Type="String">Treasurer ( 1)</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell s:MergeAcross="2"><s:Data s:Type="String">Bob Robinson</s:Data></s:Cell>'
        '<s:Cell s:MergeAcross="2"><s:Data s:Type="String">Unassigned write-ins</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Registered Voters</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total Votes</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">Bellevue Township, Precinct 1</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">2473</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">200</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">292</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">492</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">1</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">2</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">3</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">495</s:Data></s:Cell></s:Row>'
        "</s:Table></s:Worksheet>"
        '<s:Worksheet s:Name="34"><s:Table>'
        '<s:Row><s:Cell s:MergeAcross="4">'
        '<s:Data s:Type="String">Treasurer ( 1)</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell s:MergeAcross="2"><s:Data s:Type="String">Sharon L. Coltson</s:Data></s:Cell>'
        '<s:Cell s:MergeAcross="2"><s:Data s:Type="String">Unassigned write-ins</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String"></s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String"></s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Registered Voters</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total Votes</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Absentee</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Election</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total Votes</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">Bellevue Township, Precinct 1</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">2473</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">500</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">886</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">1386</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">0</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">4</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">4</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">1390</s:Data></s:Cell></s:Row>'
        "</s:Table></s:Worksheet>"
        "</s:Workbook>"
    ).encode("utf-8")

    # Verify MergeAcross + Index expansion directly.
    sheets = _parse_spreadsheetml_xml_sheets(xml_bytes, source_r2_key="raw/mi/eaton.xls")
    assert sheets["3"][1] == [
        "",
        "",
        "Joseph R. Biden/Kamala D. Harris",
        "",
        "",
        "Donald J. Trump/Michael R. Pence",
        "",
        "",
        "",
    ]
    assert sheets["4"][1] == ["", "", "Alice", "", "", "", "Bob", ""]

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("detail.xls", xml_bytes)

    df = parse_clarity_detail_xls(
        zbuf.getvalue(),
        source_r2_key="raw/mi/eaton_detailxls.zip",
        state_abbr="MI",
    )
    assert not df.empty
    assert set(df["jurisdiction_level"]) == {"precinct"}
    assert set(df["precinct_name"]) == {"Bellevue Township, Precinct 1", "Pct 1"}
    assert "Total:" not in set(df["precinct_name"])
    assert set(df["contest_name"]) == {
        "Electors of President and Vice-President of the United States ( 1)",
        "Senator",
        "County Commissioner 1st District ( 1)",
        "Treasurer ( 1)",
    }

    treas = df[df["contest_name"] == "Treasurer ( 1)"]
    assert set(treas["contest_id"]) == {"15", "34"}
    assert not df["choice_id"].str.contains("#dup", na=False).any()
    assert int(treas.loc[treas["contest_id"] == "15", "votes"].sum()) == 495
    assert int(treas.loc[treas["contest_id"] == "34", "votes"].sum()) == 1390
    # Blank subheader cell inside sheet 15 must not emit a bogus vote_type="total" row.
    assert set(treas.loc[treas["contest_id"] == "15", "vote_type"]) == {
        "absentee_mail",
        "election",
    }

    cc = df[df["contest_name"] == "County Commissioner 1st District ( 1)"]
    assert int(cc["votes"].sum()) == 100

    pres = df[df["contest_name"].str.startswith("Electors of President")]
    biden = pres[pres["choice_name"] == "Joseph R. Biden/Kamala D. Harris"]
    trump = pres[pres["choice_name"] == "Donald J. Trump/Michael R. Pence"]
    assert dict(zip(biden["vote_type"], biden["votes"], strict=True)) == {
        "absentee_mail": 294,
        "election": 152,
    }
    assert int(biden["votes"].sum()) == 446
    assert dict(zip(trump["vote_type"], trump["votes"], strict=True)) == {
        "absentee_mail": 441,
        "election": 850,
    }
    assert int(trump["votes"].sum()) == 1291
    assert int(pres["votes"].sum()) == 1737

    sen = df[df["contest_name"] == "Senator"]
    assert int(sen.loc[sen["choice_name"] == "Alice", "votes"].sum()) == 30
    assert int(sen.loc[sen["choice_name"] == "Bob", "votes"].sum()) == 12


def test_cvr_summary_filename_and_ssrs_header_guards(tmp_path: Path) -> None:
    import zipfile

    from r2_silver_intake.cli.normalize_r2_private_enclave import _parse_private_cvr_zip
    from r2_silver_intake.intake.adapters.archive_unpacker import (
        _is_non_cvr_summary_member,
        parse_cvr_zip,
    )
    from r2_silver_intake.intake.adapters.cvr_canonical import is_non_cvr_summary_or_log_csv

    # (a) Filename guard catches summary reports (incl. compressed) but spares CVR-named files.
    assert _is_non_cvr_summary_member("Canvass Results-11-17-2020.csv")
    assert _is_non_cvr_summary_member("reports/Cumulative Results-7-30-2020.xlsx")
    assert _is_non_cvr_summary_member("Detailed vote totals-5-14-2021.CSV.gz")
    assert _is_non_cvr_summary_member("Precinct_Results_2020.csv")
    assert not _is_non_cvr_summary_member("Precinct_Results_CVR_2020.csv")
    assert not _is_non_cvr_summary_member("Cast Vote Record Export.csv")

    summary_zip = tmp_path / "titus_like_summary.zip"
    with zipfile.ZipFile(summary_zip, "w") as zf:
        zf.writestr(
            "Canvass Results-11-17-2020.csv",
            "Precinct,Choice,Votes,VotingTypeName3\n1,Alice,80,Early Voting\n",
        )
        zf.writestr(
            "Cumulative Results-7-30-2020.xlsx",
            b"not-needed-skipped-by-name",
        )
        zf.writestr(
            "export.csv",
            "tbContestName,Textbox55,VotingTypeName4,ChoiceName,ID1__VotesP\n"
            "President,Absentee,Early,Alice,50.0%\n",
        )
    for got in (
        parse_cvr_zip(
            summary_zip,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/titus_like.zip",
            source_sha256="f" * 64,
            state_abbr="TX",
            county_or_jurisdiction="Titus",
            cycle=2020,
            source_trust="unverified_third_party_mirror",
        ),
        _parse_private_cvr_zip(
            summary_zip,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/titus_like.zip",
            source_sha256="f" * 64,
            state_abbr="TX",
            cycle=2020,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_path / "work",
        ),
    ):
        assert got.empty
        assert list(got.columns) == list(CVR_CANONICAL_COLUMNS)

    # (b) Header-level SSRS / summary tokens block generic filenames even without ballot IDs.
    assert is_non_cvr_summary_or_log_csv(
        ["tbContestName,Textbox55,VotingTypeName4,ChoiceName,ID1__VotesP\n", "Pres,a,b,Alice,1\n"]
    )
    assert is_non_cvr_summary_or_log_csv(
        [
            "#FormatVersion 1\n",
            "#Precinct,Precinct ID,Precinct Reporting,Choice Name,Total Undervotes\n",
            "1,1,Partially Reporting,Alice,0\n",
        ]
    )
    assert is_non_cvr_summary_or_log_csv(
        ["Contest,ChoiceName,ChoicePartyNames,Votes\n", "Pres,Alice,DEM,10\n"]
    )

    # (c) Positive control: legitimate ES&S flat CVR CSV still parses cleanly.
    ess_zip = tmp_path / "ess_real_cvr.zip"
    with zipfile.ZipFile(ess_zip, "w") as zf:
        zf.writestr(
            "Cast Vote Record Export.csv",
            "Cast Vote Record,Precinct,Ballot Style,President\n"
            "1,Precinct 1,Style A,Alice\n"
            "2,Precinct 1,Style A,Bob\n",
        )
    ess_df = parse_cvr_zip(
        ess_zip,
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/ess_real_cvr.zip",
        source_sha256="1" * 64,
        state_abbr="TX",
        county_or_jurisdiction="Example",
        cycle=2020,
        source_trust="unverified_third_party_mirror",
    )
    assert not ess_df.empty
    assert int(ess_df["votes"].sum()) == 2
    assert set(ess_df["selection_name"]) == {"Alice", "Bob"}


def test_is_non_cvr_summary_member_dots_camelcase_and_cvr_guards() -> None:
    from r2_silver_intake.intake.adapters.archive_unpacker import _is_non_cvr_summary_member

    for summary_name in (
        "Precinct.Results.csv",
        "reports/statement.of.votes.csv",
        "SummaryReport.csv",
        "CanvassResults2020.xlsx",
        "DetailedVoteTotals.csv.gz",
        "Cumulative.Results-7-30-2020.xlsx",
        "HTTPSSummaryReport.csv",
    ):
        assert _is_non_cvr_summary_member(summary_name) is True, summary_name

    for cvr_name in (
        "CVR_Precinct_Results.csv",
        "Cast_Vote_Record_Precinct_Results.csv",
        "CastVoteRecord_Precinct.Results.csv",
        "Precinct_Results_CVR_2020.csv",
        "Cast Vote Record Export.csv",
    ):
        assert _is_non_cvr_summary_member(cvr_name) is False, cvr_name


def test_spreadsheetml_col_index_has_distinct_constant() -> None:
    from r2_silver_intake.intake.adapters import archive_unpacker as au

    assert hasattr(au, "_MAX_SPREADSHEETML_COL_INDEX")
    assert hasattr(au, "_MAX_SPREADSHEETML_MERGE_ACROSS")
    assert au._MAX_SPREADSHEETML_COL_INDEX == 16_384
    assert au._MAX_SPREADSHEETML_MERGE_ACROSS == 16_384

    xml_payload = (
        '<?xml version="1.0"?>'
        '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"'
        ' xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">'
        '<Worksheet ss:Name="Test"><Table>'
        '<Row><Cell ss:Index="3"><Data ss:Type="String">Alice</Data></Cell>'
        '<Cell><Data ss:Type="Number">42</Data></Cell></Row>'
        "</Table></Worksheet></Workbook>"
    ).encode("utf-8")
    sheets = au._parse_spreadsheetml_xml_sheets(xml_payload, source_r2_key="raw/test/detail.xls")
    assert sheets["Test"] == [["", "", "Alice", "42"]]


def test_non_cvr_summary_zip_separated_from_empty_cvr_zip(tmp_path: Path) -> None:
    import zipfile

    from r2_silver_intake.cli.build_raw_invalid_inventory import (
        build_raw_invalid_inventory,
        classify_error_reason,
    )
    from r2_silver_intake.cli.normalize_r2_archives import run_archive_normalization
    from r2_silver_intake.intake.adapters.archive_unpacker import (
        classify_empty_cvr_zip_reason,
        inspect_and_classify_zip,
    )

    titus_zip = tmp_path / "Titus__Titus_lots_of_files.zip"
    with zipfile.ZipFile(titus_zip, "w") as zf:
        zf.writestr("Canvass Results-11-17-2020.csv", "Precinct,Choice,Votes\n1,Alice,10\n")
        zf.writestr("Precinct.Results.csv", "Precinct,Choice,Votes\n1,Alice,10\n")
        zf.writestr("Cumulative Results-7-30-2020.xlsx", b"placeholder")
        zf.writestr("Audit Log.pdf", b"%PDF-1.4")

    empty_zip = tmp_path / "Empty__empty_cvr.zip"
    with zipfile.ZipFile(empty_zip, "w") as zf:
        zf.writestr("README.md", "No ballot records here\n")

    mixed_ssrs_zip = tmp_path / "Mixed__ssrs.zip"
    with zipfile.ZipFile(mixed_ssrs_zip, "w") as zf:
        zf.writestr("SummaryReport.csv", "Contest,Choice,Votes\nPres,Alice,5\n")
        zf.writestr(
            "export.csv",
            "tbContestName,Textbox55,VotingTypeName4,ChoiceName,ID1__VotesP\nPres,a,b,Alice,1\n",
        )

    titus_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Titus__Titus_lots_of_files.zip"
    empty_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Empty__empty_cvr.zip"
    mixed_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Mixed__ssrs.zip"

    assert inspect_and_classify_zip(titus_zip, r2_key=titus_key)["kind"] == "non_cvr_summary_zip"
    assert inspect_and_classify_zip(mixed_ssrs_zip, r2_key=mixed_key)["kind"] == (
        "non_cvr_summary_zip"
    )
    assert classify_empty_cvr_zip_reason(titus_zip) == "non_cvr_summary_zip"
    assert classify_empty_cvr_zip_reason(mixed_ssrs_zip) == "non_cvr_summary_zip"
    assert classify_empty_cvr_zip_reason(empty_zip) == "empty_cvr_zip"

    assert classify_error_reason(titus_key, "non_cvr_summary_zip")[0] == "invalid_mislabeled"
    assert classify_error_reason(empty_key, "empty_cvr_zip")[0] == "invalid_empty_payload"

    local_map = {titus_key: titus_zip, mixed_key: mixed_ssrs_zip}

    # Verify run_archive_normalization emits non_cvr_summary_zip via monkeypatched resolver.
    import r2_silver_intake.cli.normalize_r2_archives as arch_mod

    orig_resolve = arch_mod.resolve_local_asset_path
    try:
        arch_mod.resolve_local_asset_path = lambda rk, **_: local_map.get(rk)  # type: ignore[assignment]
        arch_cat = run_archive_normalization(
            [
                {
                    "r2_key": titus_key,
                    "route": "unmapped",
                    "declared_ext": ".zip",
                    "detected_format": "zip",
                    "stored_bytes": titus_zip.stat().st_size,
                    "license_class": "",
                },
                {
                    "r2_key": mixed_key,
                    "route": "unmapped",
                    "declared_ext": ".zip",
                    "detected_format": "zip",
                    "stored_bytes": mixed_ssrs_zip.stat().st_size,
                    "license_class": "",
                },
            ],
            client=None,
            stage_dir=tmp_path / "stage_arch",
            kinds=("zip",),
            workers=1,
        )
    finally:
        arch_mod.resolve_local_asset_path = orig_resolve

    assert arch_cat["zip_class_counts"]["non_cvr_summary_zip"] == 2
    assert arch_cat["skipped_reasons"]["non_cvr_summary_zip"] == 2
    assert "empty_cvr_zip" not in arch_cat["skipped_reasons"]

    sc_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame(
        [
            {
                "r2_key": titus_key,
                "route": "cvr_canonical",
                "detected_format": "zip",
                "stored_bytes": titus_zip.stat().st_size,
            },
            {
                "r2_key": empty_key,
                "route": "cvr_canonical",
                "detected_format": "zip",
                "stored_bytes": empty_zip.stat().st_size,
            },
        ]
    ).to_parquet(sc_path, index=False)
    wave_path = tmp_path / "wave_arch.json"
    wave_path.write_text(
        json.dumps(
            {
                **arch_cat,
                "skipped_sample": [
                    *arch_cat["skipped_sample"],
                    {"r2_key": empty_key, "reason": "empty_cvr_zip"},
                ],
            }
        ),
        encoding="utf-8",
    )
    inv_df, _ = build_raw_invalid_inventory(
        schema_catalog_path=sc_path,
        silver_root=tmp_path / "empty_silver_1",
        wave_catalog_paths=[wave_path],
    )
    by_key = dict(zip(inv_df["r2_key"], inv_df["data_validity_status"], strict=True))
    assert by_key[titus_key] == "invalid_mislabeled"
    assert by_key[empty_key] == "invalid_empty_payload"


def test_archive_errors_uncapped_and_inventory_dedups_kerr_corrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from r2_silver_intake.cli.build_raw_invalid_inventory import (
        WaveCatalogEvidence,
        _ingest_wave_catalog_doc,
        build_raw_invalid_inventory,
    )
    import r2_silver_intake.cli.normalize_r2_archives as arch_mod

    kerr_keys = [
        f"raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Kerr__corrupt_{i}.zip" for i in range(3)
    ]
    rows: list[dict[str, Any]] = [
        {
            "r2_key": f"raw/misc/benign_skip_{i}.zip",
            "route": "unmapped",
            "declared_ext": ".zip",
            "detected_format": "zip",
            "stored_bytes": 100,
            "license_class": "",
        }
        for i in range(55)
    ]
    rows.extend(
        {
            "r2_key": rk,
            "route": "unmapped",
            "declared_ext": ".zip",
            "detected_format": "zip",
            "stored_bytes": 100,
            "license_class": "",
        }
        for rk in kerr_keys
    )
    rows.append(
        {
            "r2_key": "raw/misc/pii_late.zip",
            "route": "unmapped",
            "declared_ext": ".zip",
            "detected_format": "zip",
            "stored_bytes": 100,
            "license_class": "",
        }
    )

    def _fake_process(_kind: str, row: dict[str, Any], **_: Any) -> dict[str, Any]:
        rk = str(row["r2_key"])
        if "Kerr__corrupt_" in rk:
            return {
                "r2_key": rk,
                "kind": "zip",
                "zip_class": "",
                "status": "skipped",
                "reason": "parse_err:BadZipFile: File is not a zip file",
            }
        if rk.endswith("pii_late.zip"):
            return {
                "r2_key": rk,
                "kind": "zip",
                "zip_class": "tabular_zip",
                "status": "skipped",
                "reason": "pii_col_gate",
                "pii_blocked_count": 1,
            }
        return {
            "r2_key": rk,
            "kind": "zip",
            "zip_class": "other_unparsed",
            "status": "skipped",
            "reason": "other_unparsed_zip",
        }

    monkeypatch.setattr(arch_mod, "_process_one_archive", _fake_process)
    cat = arch_mod.run_archive_normalization(
        rows,
        client=None,
        stage_dir=tmp_path / "stage_err",
        kinds=("zip",),
        workers=1,
    )
    assert len(cat["skipped_sample"]) == 50
    error_keys = [e["r2_key"] for e in cat["errors"]]
    assert error_keys == [*kerr_keys, "raw/misc/pii_late.zip"]

    # Include one Kerr key inside skipped_sample as well to verify zero double-counting.
    wave_doc = {
        **cat,
        "skipped_sample": [cat["errors"][0], *cat["skipped_sample"][:49]],
    }
    ev = WaveCatalogEvidence()
    _ingest_wave_catalog_doc(wave_doc, "arch_cat.json", ev)
    for rk in kerr_keys:
        assert len(ev.observations_by_key[rk]) == 1

    sc_path = tmp_path / "sc_err.parquet"
    pd.DataFrame(
        [
            {
                "r2_key": rk,
                "route": "cvr_canonical",
                "detected_format": "zip",
                "stored_bytes": 1234,
            }
            for rk in kerr_keys
        ]
    ).to_parquet(sc_path, index=False)
    wave_path = tmp_path / "wave_err.json"
    wave_path.write_text(json.dumps(wave_doc), encoding="utf-8")

    inv_df, ledger = build_raw_invalid_inventory(
        schema_catalog_path=sc_path,
        silver_root=tmp_path / "empty_silver_2",
        wave_catalog_paths=[wave_path],
    )
    assert len(inv_df) == 3
    assert set(inv_df["data_validity_status"]) == {"invalid_corrupt_or_truncated"}
    assert ledger["summary"]["counts_by_status"]["invalid_corrupt_or_truncated"] == 3


def test_normalize_enr_concat_has_no_pandas_future_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import warnings

    import r2_silver_intake.cli.normalize_r2_silver as norm_mod
    from r2_silver_intake.intake.adapters.enr import ELECTION_RESULTS_COLUMNS

    def _make_enr_df(rk: str, *, all_na_nullable: bool) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "vendor": "clarity",
                    "source_r2_key": rk,
                    "source_sha256": "a" * 64,
                    "source_trust": "official_or_primary",
                    "election_name": "General",
                    "election_date": "2024-11-05",
                    "state_abbr": "TX",
                    "jurisdiction_name": "Example County",
                    "precinct_name": "P1",
                    "contest_id": "1",
                    "contest_name": "President",
                    "contest_type": "federal",
                    "vote_for": None if all_na_nullable else 1,
                    "choice_id": "c1",
                    "choice_name": "Alice",
                    "party": "DEM",
                    "vote_type": "total",
                    "votes": 10,
                    "precincts_participating": None if all_na_nullable else 5,
                    "precincts_reported": None if all_na_nullable else 5,
                    "vendor_total_votes": None if all_na_nullable else 10,
                    "is_virtual_precinct": False,
                    "jurisdiction_level": "county",
                    "is_summary": None if all_na_nullable else False,
                }
            ],
            columns=list(ELECTION_RESULTS_COLUMNS),
        )

    calls = 0

    def _fake_parse_xml(raw: bytes, *, source_r2_key: str, **_: Any) -> pd.DataFrame:
        nonlocal calls
        calls += 1
        return _make_enr_df(source_r2_key, all_na_nullable=(calls == 1))

    class _FakeClient:
        bucket = "dad-spicygov-raw"

        def download_to_file(self, key: str, dest: Path, **_: Any) -> None:
            dest.write_bytes(b"<ElectionResult/>")

    monkeypatch.setattr(norm_mod, "parse_clarity_detail_xml", _fake_parse_xml)
    rows = [
        {
            "r2_key": "raw/enr/a_detail.xml",
            "route": "enr",
            "vendor_hint": "clarity_xml",
            "sha256": "1" * 64,
            "stored_bytes": 17,
            "license_class": "",
        },
        {
            "r2_key": "raw/enr/b_detail.xml",
            "route": "enr",
            "vendor_hint": "clarity_xml",
            "sha256": "2" * 64,
            "stored_bytes": 17,
            "license_class": "",
        },
    ]
    enr_stage = tmp_path / "stage_enr"
    enr_stage.mkdir(parents=True, exist_ok=True)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", FutureWarning)
        res = norm_mod.run_enr_family(
            rows,
            client=_FakeClient(),  # type: ignore[arg-type]
            stage_dir=enr_stage,
            max_bytes=10_000_000,
            upload=False,
            keep_local=True,
            extra_quarantine={},
        )
    assert res["processed_files"] == 2
    concat_warnings = [
        str(w.message)
        for w in caught
        if issubclass(w.category, FutureWarning) and "concat" in str(w.message).lower()
    ]
    assert concat_warnings == []


def test_j03_is_excel_payload_bytes_and_magic_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gzip
    import io
    import tarfile
    import zipfile

    import r2_silver_intake.cli.normalize_r2_private_enclave as enclave_mod
    import r2_silver_intake.cli.normalize_r2_silver as norm_mod
    from r2_silver_intake.intake.adapters import is_excel_payload_bytes as exported_helper
    from r2_silver_intake.intake.adapters.archive_unpacker import (
        parse_clarity_detail_xls,
        parse_cvr_path,
        parse_cvr_zip,
    )
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        aggregate_cvr_zip_bytes,
        is_excel_payload_bytes,
    )

    assert exported_helper is is_excel_payload_bytes
    assert is_excel_payload_bytes(b"PK\x03\x04\x14\x00\x00\x00", detected_format="csv") is True
    assert is_excel_payload_bytes(b"PK\x05\x06\x00\x00\x00\x00", detected_format="xlsx") is False
    assert is_excel_payload_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", detected_format="") is True
    assert (
        is_excel_payload_bytes(
            b"2024 Tel",
            detected_format="csv",
            r2_key="co_teller_2024_pres_primary_cvr.xlsx",
        )
        is False
    )
    assert (
        is_excel_payload_bytes(
            b"2024 Tel",
            detected_format="xlsx",
            r2_key="co_teller_2024_pres_primary_cvr.xlsx",
        )
        is False
    )
    for fmt in (
        "csv",
        "tsv",
        "txt",
        "json",
        "jsonl",
        "ndjson",
        "xml",
        "gz",
        "tar",
        "tar.gz",
        "parquet",
        "xlsx",
        "xls",
        "xlsm",
        "",
    ):
        assert is_excel_payload_bytes(b"", detected_format=fmt, r2_key="x.xlsx") is False

    # 1. run_cvr_family routes CSV-as-.xlsx to delimited parser (even with stale fmt='xlsx'),
    #    real PK\x03\x04 .xlsx to aggregate_ess_xlsx_cvr, and real .zip to aggregate_cvr_zip_bytes.
    csv_cvr_bytes = (
        "2024 Teller County Presidential Primary\n"
        "Cast Vote Record,Batch,Ballot Style,Precinct,President\n"
        "1,B1,S1,P1,Alice\n"
        "2,B1,S1,P1,Bob\n"
    ).encode("utf-8")
    xlsx_called: list[str] = []
    zip_called: list[str] = []

    def _fake_xlsx(path: Path, *, source_r2_key: str, **_: Any) -> pd.DataFrame:
        xlsx_called.append(source_r2_key)
        return pd.DataFrame()

    def _fake_zip(raw: bytes, *, source_r2_key: str, **_: Any) -> pd.DataFrame:
        zip_called.append(source_r2_key)
        return pd.DataFrame()

    class _FakeClient:
        bucket = "dad-spicygov-raw"

        def download_to_file(self, key: str, dest: Path, **_: Any) -> None:
            if key.endswith("co_teller_csv.xlsx") or key.endswith("co_teller_stale.xlsx"):
                dest.write_bytes(csv_cvr_bytes)
            elif key.endswith("real.xlsx"):
                dest.write_bytes(b"PK\x03\x04" + b"\x00" * 32)
            elif key.endswith("empty.xlsx"):
                dest.write_bytes(b"")
            elif key.endswith("bundle.zip"):
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    zf.writestr("cvr.csv", csv_cvr_bytes.decode("utf-8"))
                dest.write_bytes(buf.getvalue())

    monkeypatch.setattr(norm_mod, "aggregate_ess_xlsx_cvr", _fake_xlsx)
    monkeypatch.setattr(norm_mod, "aggregate_cvr_zip_bytes", _fake_zip)
    cvr_rows = [
        {
            "r2_key": "raw/co/co_teller_csv.xlsx",
            "route": "cvr_canonical",
            "detected_format": "csv",
            "stored_bytes": len(csv_cvr_bytes),
        },
        {
            "r2_key": "raw/co/co_teller_stale.xlsx",
            "route": "cvr_canonical",
            "detected_format": "xlsx",
            "stored_bytes": len(csv_cvr_bytes),
        },
        {
            "r2_key": "raw/co/empty.xlsx",
            "route": "cvr_canonical",
            "detected_format": "xlsx",
            "stored_bytes": 0,
        },
        {
            "r2_key": "raw/co/real.xlsx",
            "route": "cvr_canonical",
            "detected_format": "xlsx",
            "stored_bytes": 36,
        },
        {
            "r2_key": "raw/co/bundle.zip",
            "route": "cvr_canonical",
            "detected_format": "zip",
            "stored_bytes": 200,
        },
    ]
    stage_j03 = tmp_path / "stage_j03"
    stage_j03.mkdir(parents=True, exist_ok=True)
    res = norm_mod.run_cvr_family(
        cvr_rows,
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_j03,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert xlsx_called == ["raw/co/real.xlsx"]
    assert zip_called == ["raw/co/bundle.zip"]
    assert res["processed_files"] == 2
    assert res["total_votes_aggregated"] == 4
    assert {"r2_key": "raw/co/empty.xlsx", "reason": "empty_cvr"} in res["errors"]

    # 2. parse_cvr_path & parse_cvr_zip parse CSV-as-.xlsx member cleanly.
    plain_csv_xlsx = tmp_path / "co_teller_2024_pres_primary_cvr.xlsx"
    plain_csv_xlsx.write_bytes(
        (
            "Cast Vote Record,Batch,Ballot Style,Precinct,President\n"
            "1,B1,S1,P1,Alice\n"
            "2,B1,S1,P1,Bob\n"
        ).encode("utf-8")
    )
    direct_df = parse_cvr_path(plain_csv_xlsx, source_r2_key="raw/co/teller.xlsx")
    assert int(direct_df["votes"].sum()) == 2

    zpath = tmp_path / "csv_as_xlsx_member.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("co_teller_2024_pres_primary_cvr.xlsx", plain_csv_xlsx.read_bytes())
    zdf = parse_cvr_zip(zpath, source_r2_key="raw/co/csv_as_xlsx_member.zip")
    assert int(zdf["votes"].sum()) == 2

    # 2b. aggregate_cvr_zip_bytes & _aggregate_cvr_tar_bundle route CSV-as-.xlsx to delimited
    #     CVR parsing while preserving PII header checks inside TAR bundles.
    cz_df = aggregate_cvr_zip_bytes(
        zpath.read_bytes(),
        source_r2_key="raw/co/csv_as_xlsx_member.zip",
        vendor_format="ess_flat_csv",
    )
    assert int(cz_df["votes"].sum()) == 2

    tar_path = tmp_path / "csv_as_xlsx.tar.gz"
    csv_payload = plain_csv_xlsx.read_bytes()
    with tarfile.open(tar_path, "w:gz") as tf:
        info = tarfile.TarInfo("co_teller_2024_pres_primary_cvr.xlsx")
        info.size = len(csv_payload)
        tf.addfile(info, io.BytesIO(csv_payload))
    tar_df, tar_skip = norm_mod._aggregate_cvr_tar_bundle(
        tar_path,
        source_r2_key="raw/co/csv_as_xlsx.tar.gz",
        source_sha256="c" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert tar_skip == ""
    assert tar_df is not None and int(tar_df["votes"].sum()) == 2

    pii_tar_path = tmp_path / "pii_csv_as_xlsx.tar.gz"
    pii_payload = b"VoterName,SSN,Cast Vote Record,President\nJane Doe,123-45-6789,1,Alice\n"
    with tarfile.open(pii_tar_path, "w:gz") as tf:
        info = tarfile.TarInfo("bad_pii.xlsx")
        info.size = len(pii_payload)
        tf.addfile(info, io.BytesIO(pii_payload))
    pii_df, pii_skip = norm_mod._aggregate_cvr_tar_bundle(
        pii_tar_path,
        source_r2_key="raw/co/pii_csv_as_xlsx.tar.gz",
        source_sha256="d" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert pii_df is None
    assert pii_skip == "pii_member_blocked"

    # 3. Private enclave ZIP member check routes CSV-as-.xlsx (incl. .xlsx.gz) to delimited
    #    parser and real .xlsx to calamine.
    priv_xlsx_calls: list[str] = []
    priv_delim_calls: list[str] = []

    def _fake_priv_xlsx(path: Path, **_: Any) -> pd.DataFrame:
        priv_xlsx_calls.append(path.name)
        return pd.DataFrame()

    def _fake_priv_delim(path: Path, **_: Any) -> pd.DataFrame:
        priv_delim_calls.append(path.name)
        return pd.DataFrame()

    monkeypatch.setattr(enclave_mod, "aggregate_ess_xlsx_cvr", _fake_priv_xlsx)
    monkeypatch.setattr(enclave_mod, "_aggregate_private_cvr_delimited_file", _fake_priv_delim)
    priv_zip = tmp_path / "priv_mixed.zip"
    with zipfile.ZipFile(priv_zip, "w") as zf:
        zf.writestr("fake_csv.xlsx", plain_csv_xlsx.read_bytes())
        zf.writestr("fake_csv_gz.xlsx.gz", gzip.compress(plain_csv_xlsx.read_bytes()))
        zf.writestr("real_ooxml.xlsx", b"PK\x03\x04" + b"\x00" * 16)
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(parents=True, exist_ok=True)
    enclave_mod._parse_private_cvr_zip(
        priv_zip,
        source_r2_key="raw/priv/priv_mixed.zip",
        source_sha256="b" * 64,
        state_abbr="CO",
        cycle=2024,
        source_trust="unverified_third_party_mirror",
        tmp_root=priv_tmp,
    )
    assert len(priv_delim_calls) == 2
    assert len(priv_xlsx_calls) == 1

    # 4. SpreadsheetML <s:Workbook> dispatch inside .xls remains intact (bypasses calamine).
    from r2_silver_intake.intake.adapters.archive_unpacker import (
        _payload_looks_like_spreadsheetml_xml,
    )

    sml = (
        '<?xml version="1.0"?>'
        '<s:Workbook xmlns:s="urn:schemas-microsoft-com:office:spreadsheet">'
        '<s:Worksheet s:Name="Registered Voters"><s:Table>'
        '<s:Row><s:Cell><s:Data s:Type="String">County</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="String">Total</s:Data></s:Cell></s:Row>'
        '<s:Row><s:Cell><s:Data s:Type="String">TestCo</s:Data></s:Cell>'
        '<s:Cell><s:Data s:Type="Number">42</s:Data></s:Cell></s:Row>'
        "</s:Table></s:Worksheet></s:Workbook>"
    ).encode("utf-8")
    assert _payload_looks_like_spreadsheetml_xml(sml) is True
    sml_df = parse_clarity_detail_xls(sml, source_r2_key="raw/ga/detail.xls")
    assert isinstance(sml_df, pd.DataFrame)


def test_j05_ess_ballot_review_log_guard_and_error_telemetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from r2_silver_intake.cli.build_raw_invalid_inventory import (
        WaveCatalogEvidence,
        _ingest_wave_catalog_doc,
        classify_error_reason,
    )
    import r2_silver_intake.cli.normalize_r2_archives as arch_mod
    import r2_silver_intake.cli.normalize_r2_silver as norm_mod
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        is_cvr_meta_column,
        is_non_cvr_summary_or_log_csv,
    )

    for meta_col in (
        "Cast Vote Record",
        "Batch",
        "Ballot Status",
        "Original Ballot Exception",
        "Remaining Ballot Exception",
        "Write-in Type",
        "write_in_type",
        "Results Report",
        "Ballot Style",
        "Reporting Group",
        "Tabulator CVR",
        "Type",
        "Poll Place",
        "Poll Place ID",
        "Precinct",
        "Precinct ID",
        "Machine",
        "Scanner",
        "Card",
    ):
        assert is_cvr_meta_column(meta_col) is True, meta_col
    assert is_cvr_meta_column("President of the United States") is False

    # Positive: 5-line ES&S Ballot Review banner + metadata-only header at idx=5
    ess_exception_log = [
        "Ballots,,,,,,,,,,,,,,,\n",
        "County General Election,,,,,,,,,,,,,,,\n",
        "Generated 11/10/2020,,,,,,,,,,,,,,,\n",
        "Report Filter: Exceptions,,,,,,,,,,,,,,,\n",
        "TableViewPageablePanel3,,,,,,,,,,,,,,,\n",
        (
            "Cast Vote Record,Batch,Ballot Status,Original Ballot Exception,"
            "Remaining Ballot Exception,Write-in Type,Results Report,Ballot Style,"
            "Reporting Group,Tabulator CVR,Type,Poll Place,Poll Place ID,Precinct,"
            "Precinct ID,Machine\n"
        ),
        "1001,1,Accepted,Blank,,None,Official,Style 1,Election Day,1,Paper,P1,1,Pct 1,1,M1\n",
    ]
    assert is_non_cvr_summary_or_log_csv(ess_exception_log) is True

    # Negative control: genuine ES&S flat CVR with a contest column MUST return False
    real_ess_cvr = [
        "Cast Vote Record,Batch,Ballot Style,Tabulator CVR,President of the United States\n",
        "1,1,Style 1,1,Alice\n",
    ]
    assert is_non_cvr_summary_or_log_csv(real_ess_cvr) is False
    real_ess_cvr_banner = [
        "Ballots,,,,\n",
        "County General Election,,,,\n",
        "Generated 11/10/2020,,,,\n",
        "Header,,,,\n",
        "TableViewPageablePanel3,,,,\n",
        "Cast Vote Record,Batch,Ballot Style,Tabulator CVR,President of the United States\n",
        "1,1,Style 1,1,Alice\n",
    ]
    assert is_non_cvr_summary_or_log_csv(real_ess_cvr_banner) is False

    # Negative controls: valid tidy-long, Dominion-long, and nonpartisan 4-row Dominion CVRs
    tidy_long_cvr = [
        "Cast Vote Record,Batch,Ballot Status,Precinct,Contest,Candidate\n",
        "1,B1,Accepted,P1,President,Alice\n",
    ]
    assert is_non_cvr_summary_or_log_csv(tidy_long_cvr) is False
    dominion_long_cvr = [
        "Cast Vote Record,Tabulator CVR,Precinct,Contest Name,Choice Name,IsVote\n",
        "1,10,P1,President,Alice,1\n",
    ]
    assert is_non_cvr_summary_or_log_csv(dominion_long_cvr) is False
    nonpartisan_dom_4row = [
        "General Election 2024,5.17.17.1,,,,,,\n",
        ",,,,Measure 1 (Vote For=1),Measure 1 (Vote For=1),Measure 2 (Vote For=1),\n",
        ",,,,Yes,No,Approve,Reject\n",
        "Cast Vote Record,Tabulator CVR,Batch,Precinct,,,,\n",
        "1,1,1,P1,1,0,1,0\n",
    ]
    assert is_non_cvr_summary_or_log_csv(nonpartisan_dom_4row) is False

    # Uncapped non_cvr_summary_zip in normalize_r2_archives["errors"]
    assert arch_mod._is_error_or_pii_skip_reason("non_cvr_summary_zip") is True
    rows = [
        {
            "r2_key": f"raw/misc/benign_{i}.zip",
            "route": "unmapped",
            "declared_ext": ".zip",
            "detected_format": "zip",
            "stored_bytes": 100,
            "license_class": "",
        }
        for i in range(55)
    ] + [
        {
            "r2_key": "raw/misc/late_summary_only.zip",
            "route": "unmapped",
            "declared_ext": ".zip",
            "detected_format": "zip",
            "stored_bytes": 100,
            "license_class": "",
        }
    ]

    def _fake_archive(_kind: str, row: dict[str, Any], **_: Any) -> dict[str, Any]:
        rk = str(row["r2_key"])
        if rk.endswith("late_summary_only.zip"):
            return {
                "r2_key": rk,
                "kind": "zip",
                "zip_class": "non_cvr_summary_zip",
                "status": "skipped",
                "reason": "non_cvr_summary_zip",
            }
        return {
            "r2_key": rk,
            "kind": "zip",
            "zip_class": "other_unparsed",
            "status": "skipped",
            "reason": "other_unparsed_zip",
        }

    monkeypatch.setattr(arch_mod, "_process_one_archive", _fake_archive)
    cat = arch_mod.run_archive_normalization(
        rows,
        client=None,
        stage_dir=tmp_path / "stage_j05_arch",
        kinds=("zip",),
        workers=1,
    )
    assert len(cat["skipped_sample"]) == 50
    assert [e["r2_key"] for e in cat["errors"]] == ["raw/misc/late_summary_only.zip"]

    # run_cvr_family emits full skipped list under "errors" and inventory ingests it
    class _FakeCvrClient:
        bucket = "dad-spicygov-raw"

        def download_to_file(self, key: str, dest: Path, **_: Any) -> None:
            dest.write_text("".join(ess_exception_log), encoding="utf-8")

    stage_j05_cvr = tmp_path / "stage_j05_cvr"
    stage_j05_cvr.mkdir(parents=True, exist_ok=True)
    cvr_rep = norm_mod.run_cvr_family(
        [
            {
                "r2_key": "raw/ess/ballot_review_log.csv",
                "route": "cvr_canonical",
                "detected_format": "csv",
                "stored_bytes": 256,
            }
        ],
        client=_FakeCvrClient(),  # type: ignore[arg-type]
        stage_dir=stage_j05_cvr,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert cvr_rep["errors"] == [
        {"r2_key": "raw/ess/ballot_review_log.csv", "reason": "non_cvr_summary_or_log"}
    ]
    ev = WaveCatalogEvidence()
    _ingest_wave_catalog_doc(
        {"schema_version": "eavs_silver.v1", "families": {"cvr_canonical": cvr_rep}},
        "silver_catalog.json",
        ev,
    )
    assert len(ev.observations_by_key["raw/ess/ballot_review_log.csv"]) == 1
    assert ev.observations_by_key["raw/ess/ballot_review_log.csv"][0].status == "invalid_mislabeled"

    # classify_error_reason mappings
    assert classify_error_reason("raw/a.csv", "non_cvr_summary_or_log")[0] == "invalid_mislabeled"
    assert (
        classify_error_reason("raw/a2.xlsx", "non_cvr_summary_banner_sheet")[0]
        == "invalid_mislabeled"
    )
    assert classify_error_reason("raw/c.tar.gz", "empty_tar_cvr")[0] == "invalid_empty_payload"
    assert (
        classify_error_reason("raw/b.tar.gz", "tar_pdf_deferred")[0]
        == "unverified_rind_or_deferred"
    )

    # P0-1 regression: parse_err containing a private host path is redacted in run_cvr_family()
    # ["errors"] so assert_no_private_leaks passes, and routine sidecar/superseded skips are
    # excluded from ["errors"].
    from r2_silver_intake.cli import assert_no_private_leaks

    class _LeakExcClient:
        bucket = "dad-spicygov-raw"

        def download_to_file(self, key: str, dest: Path, **_: Any) -> None:
            if key.endswith("boom.csv"):
                raise FileNotFoundError("/private/tmp/secret/cvr_1_0.bin")
            dest.write_text("".join(real_ess_cvr), encoding="utf-8")

    stage_p01 = tmp_path / "stage_p01"
    stage_p01.mkdir(parents=True, exist_ok=True)
    p01_rep = norm_mod.run_cvr_family(
        [
            {
                "r2_key": "raw/ess/boom.csv",
                "route": "cvr_canonical",
                "detected_format": "csv",
                "sha256": "1" * 64,
                "stored_bytes": 100,
            },
            {
                "r2_key": "raw/ess/ContestManifest.json",
                "route": "cvr_canonical",
                "detected_format": "json",
                "sha256": "2" * 64,
                "stored_bytes": 100,
            },
            {
                "r2_key": "raw/ess/good_cvr.csv",
                "route": "cvr_canonical",
                "detected_format": "csv",
                "sha256": "3" * 64,
                "stored_bytes": 100,
            },
        ],
        client=_LeakExcClient(),  # type: ignore[arg-type]
        stage_dir=stage_p01,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert_no_private_leaks(p01_rep, label="p01_cvr_report")
    assert p01_rep["skipped_reasons"]["dominion_manifest_sidecar"] == 1
    assert [e["r2_key"] for e in p01_rep["errors"]] == ["raw/ess/boom.csv"]
    assert "<REDACTED>" in p01_rep["errors"][0]["reason"]
    assert "parse_err:" in p01_rep["errors"][0]["reason"]

    # P1-6 regression: only_stale=True hydrates excluded_input_reasons from fresh receipt!
    stale_rep = norm_mod.run_cvr_family(
        [
            {
                "r2_key": "raw/ess/boom.csv",
                "route": "cvr_canonical",
                "detected_format": "csv",
                "sha256": "1" * 64,
                "stored_bytes": 100,
            },
            {
                "r2_key": "raw/ess/ContestManifest.json",
                "route": "cvr_canonical",
                "detected_format": "json",
                "sha256": "2" * 64,
                "stored_bytes": 100,
            },
            {
                "r2_key": "raw/ess/good_cvr.csv",
                "route": "cvr_canonical",
                "detected_format": "csv",
                "sha256": "3" * 64,
                "stored_bytes": 100,
            },
        ],
        client=_LeakExcClient(),  # type: ignore[arg-type]
        stage_dir=stage_p01,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=True,
    )
    assert_no_private_leaks(stale_rep, label="p16_stale_cvr_report")
    assert stale_rep["skipped_reasons"].get("parse_err") == 1
    assert [e["r2_key"] for e in stale_rep["errors"]] == ["raw/ess/boom.csv"]


def test_dominion_manifest_tar_bundle_and_prefix_names(tmp_path: Path) -> None:
    """Tar bundles decode bare and single-underscore Dominion JSON manifests from raw bytes."""
    import bz2
    import gzip
    import io
    import json
    import tarfile
    import zipfile

    import r2_silver_intake.cli.normalize_r2_silver as norm_mod
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        extract_dominion_manifest_name,
        is_dominion_manifest_or_config_key,
        load_dominion_manifest_bundle_from_mapping,
        load_dominion_manifest_bundle_from_zip,
    )

    assert extract_dominion_manifest_name("ContestManifest.json") == "contestmanifest.json"
    assert (
        extract_dominion_manifest_name("nj/pre2024__camden__CandidateManifest.json.gz")
        == "candidatemanifest.json"
    )
    assert (
        extract_dominion_manifest_name("Walworth2025/Walworth2025_ContestManifest.json")
        == "contestmanifest.json"
    )
    assert (
        extract_dominion_manifest_name("Walworth2025_BallotTypeContestManifest.json")
        == "ballottypecontestmanifest.json"
    )
    assert (
        extract_dominion_manifest_name("Walworth2025_DistrictPrecinctPortionManifest.json.bz2")
        == "districtprecinctportionmanifest.json"
    )
    for non_manifest in (
        "_manifest.json",
        "_bundle_manifest.json",
        "_ContestManifest.json",
        "._ContestManifest.json",
        "./._Walworth2025_ContestManifest.json",
        "graph/ca-graph-manifest.json",
        "foo__",
        "",
    ):
        assert extract_dominion_manifest_name(non_manifest) is None, non_manifest
        assert is_dominion_manifest_or_config_key(non_manifest) is False, non_manifest
        assert norm_mod._dominion_manifest_suffix_name(non_manifest) == "", non_manifest

    cvr_payload = json.dumps(
        {
            "Sessions": [
                {
                    "CountingGroupId": 1,
                    "Original": {
                        "PrecinctPortionId": 5,
                        "Contests": [
                            {"Id": 10, "Marks": [{"CandidateId": 101, "IsVote": True}]},
                        ],
                    },
                }
            ]
        }
    ).encode("utf-8")

    # 1. Bare manifest filenames (including gzipped and bz2 manifests) inside a tar bundle.
    bare_tar = tmp_path / "dominion_bare.tar.gz"
    bare_members = {
        "ContestManifest.json": json.dumps(
            {"List": [{"Id": 10, "Description": "President of the United States"}]}
        ).encode("utf-8"),
        "CandidateManifest.json.gz": gzip.compress(
            json.dumps({"List": [{"Id": 101, "Description": "Alice Candidate"}]}).encode("utf-8")
        ),
        "PrecinctPortionManifest.json.bz2": bz2.compress(
            json.dumps({"List": [{"Id": 5, "Description": "Ward 1 Precinct 2"}]}).encode("utf-8")
        ),
        "CountingGroupManifest.json": json.dumps(
            {"List": [{"Id": 1, "Description": "Absentee Mail"}]}
        ).encode("utf-8"),
        "ElectionEventManifest.json": json.dumps(
            {
                "List": [
                    {
                        "ElectionDate": "2024-11-05T00:00:00",
                        "Jurisdiction": "Example County, WI",
                    }
                ]
            }
        ).encode("utf-8"),
        "CvrExport_0.json": cvr_payload,
    }
    with tarfile.open(bare_tar, "w:gz") as tf:
        for name, data in bare_members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    bare_df, bare_skip = norm_mod._aggregate_cvr_tar_bundle(
        bare_tar,
        source_r2_key="raw/wi/dominion_bare.tar.gz",
        source_sha256="a" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert bare_skip == ""
    assert bare_df is not None and int(bare_df["votes"].sum()) == 1
    row_b = bare_df.iloc[0]
    assert row_b["contest_name"] == "President of the United States"
    assert row_b["selection_name"] == "Alice Candidate"
    assert row_b["precinct_name"] == "Ward 1 Precinct 2"
    assert row_b["ballot_type"] == "Absentee Mail"
    assert row_b["election_label"] == "2024"
    assert row_b["jurisdiction_name"] == "Example County, WI"

    # 2. Single-underscore prefixed manifests (incl. BallotTypeContestManifest + PrecinctManifest).
    prefixed_tar = tmp_path / "walworth_prefixed.tar.gz"
    prefixed_members = {
        "Walworth2025/Walworth2025_ContestManifest.json": json.dumps(
            {"List": [{"Id": 10, "Description": "County Executive"}]}
        ).encode("utf-8"),
        "Walworth2025/Walworth2025_BallotTypeContestManifest.json": json.dumps(
            {"List": [{"Id": 999, "Description": "SHOULD_NOT_OVERRIDE_CONTEST"}]}
        ).encode("utf-8"),
        "Walworth2025/Walworth2025_CandidateManifest.json": json.dumps(
            {"List": [{"Id": 101, "Description": "Bob Candidate"}]}
        ).encode("utf-8"),
        "Walworth2025/Walworth2025_PrecinctManifest.json": json.dumps(
            {"List": [{"Id": 5, "Description": "City of Elkhorn Ward 1"}]}
        ).encode("utf-8"),
        "Walworth2025/Walworth2025_CountingGroupManifest.json": json.dumps(
            {"List": [{"Id": 1, "Description": "Election Day"}]}
        ).encode("utf-8"),
        "Walworth2025/Walworth2025_CvrExport_0.json": cvr_payload,
    }
    with tarfile.open(prefixed_tar, "w:gz") as tf:
        for name, data in prefixed_members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    pref_df, pref_skip = norm_mod._aggregate_cvr_tar_bundle(
        prefixed_tar,
        source_r2_key="raw/wi/walworth_prefixed.tar.gz",
        source_sha256="b" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert pref_skip == ""
    assert pref_df is not None and int(pref_df["votes"].sum()) == 1
    row_p = pref_df.iloc[0]
    assert row_p["contest_name"] == "County Executive"
    assert row_p["selection_name"] == "Bob Candidate"
    assert row_p["precinct_name"] == "City of Elkhorn Ward 1"
    assert row_p["ballot_type"] == "Election Day"
    assert "999" not in row_p["contest_name"]
    assert row_p["contest_name"] != "10"
    assert row_p["selection_name"] != "101"

    # 3. ZIP manifest loader also handles single-underscore prefixes and precinctmanifest fallback.
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        for name, data in prefixed_members.items():
            zf.writestr(name, data)
    with zipfile.ZipFile(io.BytesIO(zbuf.getvalue()), "r") as zf:
        (zc, zcand, zp, zcg), _ = load_dominion_manifest_bundle_from_zip(zf)
    assert zc == {"10": "County Executive"}
    assert zcand == {"101": "Bob Candidate"}
    assert zp == {"5": "City of Elkhorn Ward 1"}
    assert zcg == {"1": "Election Day"}

    # 4. Passing a parsed dict instead of raw bytes fails loudly rather than silently returning {}.
    with pytest.raises(KeyError):
        load_dominion_manifest_bundle_from_mapping(
            {"contestmanifest.json": {"List": []}}  # type: ignore[dict-item]
        )

    # 5. ZIP manifest loader decompresses .bz2 and .gz prefixed manifests (incl. ElectionEvent).
    zbuf_bz2 = io.BytesIO()
    with zipfile.ZipFile(zbuf_bz2, "w") as zf:
        zf.writestr(
            "Walworth2025_ContestManifest.json.bz2",
            bz2.compress(
                json.dumps({"List": [{"Id": 10, "Description": "County Clerk"}]}).encode("utf-8")
            ),
        )
        zf.writestr(
            "Walworth2025_ElectionEventManifest.json.bz2",
            bz2.compress(
                json.dumps(
                    {
                        "List": [
                            {
                                "ElectionDate": "2025-04-01T00:00:00",
                                "Jurisdiction": "Walworth County, WI",
                            }
                        ]
                    }
                ).encode("utf-8")
            ),
        )
        zf.writestr(
            "Walworth2025_CandidateManifest.json.gz",
            gzip.compress(
                json.dumps({"List": [{"Id": 101, "Description": "Carol Clerk"}]}).encode("utf-8")
            ),
        )
    with zipfile.ZipFile(io.BytesIO(zbuf_bz2.getvalue()), "r") as zf:
        (bz_c, bz_cand, _, _), (bz_label, bz_jur) = load_dominion_manifest_bundle_from_zip(zf)
    assert bz_c == {"10": "County Clerk"}
    assert bz_cand == {"101": "Carol Clerk"}
    assert (bz_label, bz_jur) == ("2025", "Walworth County, WI")

    # 6. Truncated .gz/.bz2 manifests skip cleanly without raising EOFError or zlib.error.
    trunc_gz = gzip.compress(
        json.dumps({"List": [{"Id": 10, "Description": "Truncated"}]}).encode("utf-8")
    )[:-10]
    trunc_bz2 = bz2.compress(
        json.dumps({"List": [{"Id": 10, "Description": "Truncated"}]}).encode("utf-8")
    )[:-10]
    (tc, tcand, _, _), _ = load_dominion_manifest_bundle_from_mapping(
        {
            "ContestManifest.json.gz": trunc_gz,
            "ElectionEventManifest.json.bz2": trunc_bz2,
            "CandidateManifest.json": json.dumps(
                {"List": [{"Id": 101, "Description": "Surviving Candidate"}]}
            ).encode("utf-8"),
        }
    )
    assert tc == {}
    assert tcand == {"101": "Surviving Candidate"}

    trunc_tar = tmp_path / "dominion_trunc_gz.tar.gz"
    with tarfile.open(trunc_tar, "w:gz") as tf:
        for name, data in (
            ("ContestManifest.json.gz", trunc_gz),
            (
                "CandidateManifest.json",
                json.dumps({"List": [{"Id": 101, "Description": "Surviving Candidate"}]}).encode(
                    "utf-8"
                ),
            ),
            ("CvrExport_0.json", cvr_payload),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    trunc_df, trunc_skip = norm_mod._aggregate_cvr_tar_bundle(
        trunc_tar,
        source_r2_key="raw/wi/dominion_trunc_gz.tar.gz",
        source_sha256="e" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert trunc_skip == ""
    assert trunc_df is not None and int(trunc_df["votes"].sum()) == 1
    assert trunc_df.iloc[0]["selection_name"] == "Surviving Candidate"


def test_hart_jbc_plaintext_report_rejected_and_controls(tmp_path: Path) -> None:
    """Line-wrapped plain-text Hart JBC reports are rejected without affecting delimited CVRs."""
    import io
    import tarfile

    import r2_silver_intake.cli.normalize_r2_silver as norm_mod
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        aggregate_cvr_delimited_lines,
        is_non_cvr_summary_or_log_csv,
        sniff_cvr_vendor_and_delimiter,
    )

    harrison_lines = [
        "Device Cast Vote Records - JBC - C025DA\n",
        "Nov 3 2020 Election Day\n",
        "Polling Place: Airport Total CVRs:  6\n",
        "Precinct: 11-CITY 7\n",
        "Party: NP\n",
        "Contest Title Candidate/Option\n",
        "Donald J. Trump|Michael \n",
        "R. Pence\n",
        "Joseph R. Biden|Kamala \n",
        "D. Harris\n",
    ]
    assert is_non_cvr_summary_or_log_csv(harrison_lines) is True
    assert sniff_cvr_vendor_and_delimiter(harrison_lines)[0] == "non_cvr_summary"
    assert aggregate_cvr_delimited_lines(
        harrison_lines, source_r2_key="raw/tx/Harrison_CVR_txt_001.txt"
    ).empty
    assert aggregate_cvr_delimited_lines(
        iter(harrison_lines), source_r2_key="raw/tx/Harrison_CVR_txt_001.txt"
    ).empty
    assert aggregate_cvr_delimited_lines(
        iter(harrison_lines), source_r2_key="raw/tx/Harrison_CVR_txt_001.txt", delimiter=","
    ).empty

    # Single 2-comma date line in head5 must not defeat Hart JBC plain-text detection.
    harrison_date_commas = [
        "Device Cast Vote Records - JBC - C025DA\n",
        "Tuesday, Nov 3, 2020\n",
        "Polling Place: Airport Total CVRs:  6\n",
        "Precinct: 11-CITY 7\n",
        "Party: NP\n",
        "Contest Title Candidate/Option\n",
        "Donald J. Trump|Michael \n",
        "R. Pence\n",
    ]
    assert is_non_cvr_summary_or_log_csv(harrison_date_commas) is True
    assert sniff_cvr_vendor_and_delimiter(harrison_date_commas)[0] == "non_cvr_summary"

    # Alternate trigger: polling place + total cvrs without Contest Title Candidate/Option
    harrison_alt = [
        "Device Cast Vote Records - JBC - C025DA\n",
        "Nov 3, 2020 Election Day\n",
        "Polling Place: Courthouse Total CVRs: 12\n",
        "Precinct: 01\n",
        "President\n",
        "Alice Candidate\n",
    ]
    assert is_non_cvr_summary_or_log_csv(harrison_alt) is True

    # Tar bundle skips Harrison JBC plain-text report cleanly.
    jbc_tar = tmp_path / "harrison_jbc.tar.gz"
    jbc_bytes = "".join(harrison_lines).encode("utf-8")
    with tarfile.open(jbc_tar, "w:gz") as tf:
        info = tarfile.TarInfo("Harrison_CVR_txt_001.txt")
        info.size = len(jbc_bytes)
        tf.addfile(info, io.BytesIO(jbc_bytes))
    jbc_df, jbc_skip = norm_mod._aggregate_cvr_tar_bundle(
        jbc_tar,
        source_r2_key="raw/tx/harrison_jbc.tar.gz",
        source_sha256="c" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert jbc_df is None
    assert jbc_skip == "empty_tar_cvr"

    # Positive controls: valid structured CSV and TSV CVRs never flagged.
    valid_csv = [
        "Cast Vote Record,Precinct,President,Governor\n",
        "1,Pct 1,Alice,Carol\n",
        "2,Pct 1,Bob,Dan\n",
    ]
    assert is_non_cvr_summary_or_log_csv(valid_csv) is False
    valid_banner_csv = [
        "Device Cast Vote Records\n",
        "Cast Vote Record,Precinct,President,Governor\n",
        "Polling Place: Airport Total CVRs: 2\n",
        "1,Pct 1,Alice,Carol\n",
    ]
    assert is_non_cvr_summary_or_log_csv(valid_banner_csv) is False
    valid_tsv = [
        "Device Cast Vote Records\n",
        "Cast Vote Record\tPrecinct\tPresident\tGovernor\n",
        "1\tPct 1\tAlice\tCarol\n",
    ]
    assert is_non_cvr_summary_or_log_csv(valid_tsv) is False


def test_headerless_ess_ballot_review_logs_rejected_and_controls(tmp_path: Path) -> None:
    """Headerless Dallas_br_br.csv and Lake_br.csv are skipped while real CVRs keep parsing."""
    import io
    import tarfile

    import r2_silver_intake.cli.normalize_r2_silver as norm_mod
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        is_non_cvr_summary_or_log_csv,
        is_non_cvr_summary_or_log_rows,
    )

    dallas_lines = [
        "1,EV Vote Center - 81,Not Reviewed,Undervote,,,N,4523-6453,"
        "EV In-Person,00082a8d156c06e1\n",
        "2,EV Vote Center - 81,Reviewed,Write-in,,,Y,4523-6453,EV In-Person,00082a8d156c06e2\n",
        "3,EV Vote Center - 82,Not Reviewed,Overvote,,,N,4523-6454,Election Day,00082a8d156c06e3\n",
        "4,EV Vote Center - 82,Not Reviewed,Undervote,,,N,4523-6454,"
        "Election Day,00082a8d156c06e4\n",
    ]
    lake_br_lines = [
        "ExpressVote,Antioch Senior Center,300,Antioch 6,0006,Antioch 6,Valid,180947,"
        "d8a03a62f46328b0,DS200 - 0315380904,,,0,0,\n",
        "ExpressVote,Antioch Senior Center,300,Antioch 6,0006,Antioch 6,Valid,180948,"
        "d8a03a62f46328b1,DS200 - 0315380904,,,0,0,\n",
        "ExpressVote,Antioch Senior Center,300,Antioch 6,0006,Antioch 6,Valid,180949,"
        "d8a03a62f46328b2,DS450 - 0315380905,,,0,0,\n",
        "DS200,Antioch Senior Center,300,Antioch 6,0006,Antioch 6,Valid,180950,"
        "d8a03a62f46328b3,DS850 - 0315380906,,,0,0,\n",
    ]
    digits_valid_yn_lines = [
        "101,Center A,Status,Note,Valid,Y,Group,00082a8d156c06f1\n",
        "102,Center A,Status,Note,Rejected,N,Group,00082a8d156c06f2\n",
        "103,Center A,Status,Note,Valid,Y,Group,00082a8d156c06f3\n",
    ]
    for sample in (dallas_lines, lake_br_lines, digits_valid_yn_lines):
        assert is_non_cvr_summary_or_log_csv(sample) is True
        assert is_non_cvr_summary_or_log_rows([ln.strip().split(",") for ln in sample]) is True

    # Tar bundle containing Lake_br.csv AND a valid precinct CVR skips Lake_br.csv only.
    real_lake_cvr = (
        "Cast Vote Record,Precinct,President of the United States\n"
        "1,Antioch 6,Alice Candidate\n"
        "2,Antioch 6,Alice Candidate\n"
        "3,Antioch 6,Bob Candidate\n"
    ).encode("utf-8")
    lake_br_bytes = "".join(lake_br_lines).encode("utf-8")
    lake_tar = tmp_path / "lake_bundle.tar.gz"
    with tarfile.open(lake_tar, "w:gz") as tf:
        for name, data in (
            ("Lake_br.csv", lake_br_bytes),
            ("Lake_GE2020_TV_Pct_001.csv", real_lake_cvr),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    lake_df, lake_skip = norm_mod._aggregate_cvr_tar_bundle(
        lake_tar,
        source_r2_key="raw/il/lake_bundle.tar.gz",
        source_sha256="d" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert lake_skip == ""
    assert lake_df is not None
    assert int(lake_df["votes"].sum()) == 3
    assert set(lake_df["contest_name"]) == {"President of the United States"}
    assert set(lake_df["selection_name"]) == {"Alice Candidate", "Bob Candidate"}
    assert all("Lake_br.csv" not in str(k) for k in lake_df["source_r2_key"])

    # Positive controls: valid Hart 5-col, tidy-long, Dominion-long, Dominion 4-row,
    # ClearBallot 1-row, and ES&S headered flat CVR (even with 16-char hex IDs) return False.
    hart_5col_rows = [
        ["Mayor", "Alice", "", "9/14/2022  1:57:19PM", "Page -1 of 1"],
        ["Mayor", "Bob", "", "9/14/2022  1:57:19PM", "Page -1 of 1"],
        ["Mayor", "Alice", "", "9/14/2022  1:57:19PM", "Page -1 of 1"],
    ]
    tidy_long_rows = [
        ["BallotID", "Precinct", "Contest", "Candidate", "HexId", "Status", "Flag", "Tab"],
        ["1", "P1", "Mayor", "Alice", "00082a8d156c06e1", "Not Reviewed", "N", "DS200 - 1"],
        ["2", "P1", "Mayor", "Bob", "00082a8d156c06e2", "Not Reviewed", "N", "DS200 - 1"],
        ["3", "P1", "Mayor", "Alice", "00082a8d156c06e3", "Not Reviewed", "N", "DS200 - 1"],
    ]
    dominion_4row_rows = [
        ["County General 2024", "5.17.17.1", "", "", "", "", "", ""],
        ["", "", "", "", "President", "President", "Mayor", "Mayor"],
        ["", "", "", "", "Alice", "Bob", "Carol", "Dan"],
        ["CvrNumber", "TabulatorNum", "BatchId", "Precinct", "", "", "", ""],
        ["1", "1", "1", "P1", "1", "0", "1", "0"],
    ]
    clearballot_rows = [
        [
            "RowNumber",
            "BoxID",
            "BallotType",
            "Precinct",
            "Choice_1_1:President:Alice",
            "Choice_1_2:President:Bob",
            "Scanner",
            "HexId",
        ],
        ["1", "10", "Mail", "P1", "1", "0", "DS200 - 1", "00082a8d156c06e1"],
        ["2", "10", "Mail", "P1", "0", "1", "DS200 - 1", "00082a8d156c06e2"],
        ["3", "10", "Mail", "P1", "1", "0", "DS200 - 1", "00082a8d156c06e3"],
    ]
    ess_headered_rows = [
        [
            "Cast Vote Record",
            "Precinct",
            "Ballot Style",
            "Tabulator CVR",
            "Review Status",
            "Flag",
            "President",
            "Governor",
        ],
        ["1", "P1", "S1", "00082a8d156c06e1", "Not Reviewed", "N", "Alice", "Carol"],
        ["2", "P1", "S1", "00082a8d156c06e2", "Reviewed", "Y", "Bob", "Dan"],
        ["3", "P1", "S1", "00082a8d156c06e3", "Not Reviewed", "N", "Alice", "Carol"],
    ]
    ess_headered_9col_rows = [
        [
            "Cast Vote Record",
            "Tabulator",
            "Ballot Style",
            "Machine",
            "BallotHash",
            "President",
            "Governor",
            "Mayor",
            "Sheriff",
        ],
        [
            "1",
            "DS200 - 0315380904",
            "S1",
            "M1",
            "00082a8d156c06e1",
            "Alice",
            "Carol",
            "Eve",
            "Grace",
        ],
        [
            "2",
            "DS200 - 0315380904",
            "S1",
            "M1",
            "00082a8d156c06e2",
            "Bob",
            "Dan",
            "Frank",
            "Heidi",
        ],
        [
            "3",
            "DS200 - 0315380904",
            "S1",
            "M1",
            "00082a8d156c06e3",
            "Alice",
            "Carol",
            "Eve",
            "Grace",
        ],
    ]
    for valid_rows in (
        hart_5col_rows,
        tidy_long_rows,
        dominion_4row_rows,
        clearballot_rows,
        ess_headered_rows,
        ess_headered_9col_rows,
    ):
        assert is_non_cvr_summary_or_log_rows(valid_rows) is False, valid_rows[0]


def test_dominion_sibling_manifests_isolated_by_prefix_and_conflict_guard(
    tmp_path: Path,
) -> None:
    """Single-underscore sibling manifests in one directory never bleed across counties."""
    import gzip
    import json

    import r2_silver_intake.cli.normalize_r2_silver as norm_mod
    from r2_silver_intake.intake.adapters.cvr_canonical import extract_dominion_manifest_prefix

    assert extract_dominion_manifest_prefix("._ContestManifest.json") is None
    assert extract_dominion_manifest_prefix("./._Walworth2025_ContestManifest.json") is None
    assert extract_dominion_manifest_prefix(
        "tier29e_final_pickups/ga/vdb_Georgia_Coffee_ContestManifest.json.gz"
    ) == ("vdb_georgia_coffee", "contestmanifest.json")

    base_dir = "raw/fetched-tier-bc/tier29e_final_pickups/ga"
    cvr_raw = gzip.compress(
        json.dumps(
            {
                "Sessions": [
                    {
                        "CountingGroupId": 1,
                        "Original": {
                            "PrecinctPortionId": 5,
                            "Contests": [
                                {"Id": 10, "Marks": [{"CandidateId": 101, "IsVote": True}]}
                            ],
                        },
                    }
                ]
            }
        ).encode("utf-8")
    )
    payloads: dict[str, bytes] = {
        f"{base_dir}/vdb_Georgia_Coffee_CvrExport_0.json.gz": cvr_raw,
        f"{base_dir}/vdb_Georgia_Hancock_CvrExport_0.json.gz": cvr_raw,
        f"{base_dir}/vdb_Georgia_Sutter_CvrExport_0.json.gz": cvr_raw,
        f"{base_dir}/vdb_Georgia_Coffee_ContestManifest.json.gz": gzip.compress(
            json.dumps({"List": [{"Id": 10, "Description": "Coffee County Commission"}]}).encode(
                "utf-8"
            )
        ),
        f"{base_dir}/vdb_Georgia_Coffee_CandidateManifest.json.gz": gzip.compress(
            json.dumps({"List": [{"Id": 101, "Description": "Coffee Candidate"}]}).encode("utf-8")
        ),
        f"{base_dir}/vdb_Georgia_Hancock_ContestManifest.json.gz": gzip.compress(
            json.dumps({"List": [{"Id": 10, "Description": "Hancock County Commission"}]}).encode(
                "utf-8"
            )
        ),
        f"{base_dir}/vdb_Georgia_Hancock_CandidateManifest.json.gz": gzip.compress(
            json.dumps({"List": [{"Id": 101, "Description": "Hancock Candidate"}]}).encode("utf-8")
        ),
    }

    class _FakeGaClient:
        bucket = "dad-spicygov-raw"

        def download_to_file(self, key: str, dest: Path, **_: Any) -> None:
            dest.write_bytes(payloads[key])

    rows = [
        {
            "r2_key": k,
            "route": "cvr_canonical",
            "detected_format": "json",
            "sha256": f"{i:064x}",
            "stored_bytes": len(v),
        }
        for i, (k, v) in enumerate(payloads.items(), start=1)
    ]

    stage_iso = tmp_path / "stage_ga_iso"
    stage_iso.mkdir(parents=True, exist_ok=True)
    iso_rep = norm_mod.run_cvr_family(
        rows,
        client=_FakeGaClient(),  # type: ignore[arg-type]
        stage_dir=stage_iso,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        catalog_rows=rows,
    )
    pq_files = [stage_iso / art["silver_r2_key"] for art in iso_rep["artifacts"]]
    assert pq_files
    combined = pd.concat([pd.read_parquet(p) for p in pq_files], ignore_index=True)

    coffee = combined[combined["source_r2_key"].str.contains("Coffee_CvrExport")]
    hancock = combined[combined["source_r2_key"].str.contains("Hancock_CvrExport")]
    sutter = combined[combined["source_r2_key"].str.contains("Sutter_CvrExport")]
    assert not coffee.empty and not hancock.empty and not sutter.empty
    assert set(coffee["contest_name"]) == {"Coffee County Commission"}
    assert set(coffee["selection_name"]) == {"Coffee Candidate"}
    assert set(hancock["contest_name"]) == {"Hancock County Commission"}
    assert set(hancock["selection_name"]) == {"Hancock Candidate"}
    assert set(sutter["contest_name"]) == {"10"}
    assert set(sutter["selection_name"]) == {"101"}

    # Fail-closed conflict guard: conflicting bare ContestManifest.json.gz drops contestmanifest
    # rather than silently overwriting Coffee with another manifest.
    conflict_key = f"{base_dir}/ContestManifest.json.gz"
    payloads_conflict = {
        **payloads,
        conflict_key: gzip.compress(
            json.dumps({"List": [{"Id": 10, "Description": "Conflicting Bare Contest"}]}).encode(
                "utf-8"
            )
        ),
    }
    rows_conflict = [
        *rows,
        {
            "r2_key": conflict_key,
            "route": "cvr_canonical",
            "detected_format": "json",
            "sha256": f"{99:064x}",
            "stored_bytes": len(payloads_conflict[conflict_key]),
        },
    ]

    class _FakeGaConflictClient:
        bucket = "dad-spicygov-raw"

        def download_to_file(self, key: str, dest: Path, **_: Any) -> None:
            dest.write_bytes(payloads_conflict[key])

    stage_conflict = tmp_path / "stage_ga_conflict"
    stage_conflict.mkdir(parents=True, exist_ok=True)
    cf_rep = norm_mod.run_cvr_family(
        rows_conflict,
        client=_FakeGaConflictClient(),  # type: ignore[arg-type]
        stage_dir=stage_conflict,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        catalog_rows=rows_conflict,
    )
    cf_files = [stage_conflict / art["silver_r2_key"] for art in cf_rep["artifacts"]]
    assert cf_files
    cf_df = pd.concat([pd.read_parquet(p) for p in cf_files], ignore_index=True)
    coffee_cf = cf_df[cf_df["source_r2_key"].str.contains("Coffee_CvrExport")]
    assert not coffee_cf.empty
    assert set(coffee_cf["contest_name"]) == {"10"}
    assert set(coffee_cf["selection_name"]) == {"Coffee Candidate"}
