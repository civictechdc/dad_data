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

from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.publish_silver_release import publish_silver_release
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
