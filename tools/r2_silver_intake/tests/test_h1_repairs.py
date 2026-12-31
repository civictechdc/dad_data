"""Test source reparsing and preservation of repair provenance."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from h1_fixtures import _licensed_catalog
import pandas as pd
import pyarrow.parquet as pq
from silver_unlock_fixtures import _FakeR2Client, _sha256_bytes, _stage_fake_enclave

from r2_silver_intake.cli._runner_common import (
    FL_DOS_PRECINCT_19_HEADERS,
    NYC_EDLEVEL_22_HEADERS,
    resolve_canonical_header_override,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    run_geojson_family,
)
from r2_silver_intake.cli.promote_h1_ring0 import (
    _default_cvr_reparse_fn,
    _default_geojson_reparse_fn,
    _is_harvest_summary_scraper_log,
    promote_enclave,
)
from r2_silver_intake.common import receipt_path_for

# ---------------------------------------------------------------------------
# 2. T0B-1: FL-19 / NYC-22 headers, harvest_summary exclusion, subtotal/CVR/GeoJSON repairs
# ---------------------------------------------------------------------------


def test_canonical_header_overrides_fl19_and_nyc22() -> None:
    fl_rk = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2020_2026/2025-gen_sd-15-hd-40.zip::ORA_PctResults20250902.txt"
    )
    nyc_rk = (
        "raw/fetched-tier-bc/nyc/nyc_edlevel_residual_votes/"
        "00000100000Citywide_President_Vice_President_Citywide_EDLevel.csv"
    )
    assert resolve_canonical_header_override(fl_rk, col_count=19) == FL_DOS_PRECINCT_19_HEADERS
    assert resolve_canonical_header_override(fl_rk, col_count=18) is None
    assert resolve_canonical_header_override(nyc_rk, col_count=22) == NYC_EDLEVEL_22_HEADERS
    assert resolve_canonical_header_override(nyc_rk, col_count=4) is None


def test_promote_enclave_excludes_harvest_summary_and_repairs_fl_nyc_subtotals_cvr_geo(
    tmp_path: Path,
) -> None:
    objects: dict[str, bytes] = {}
    stage_src = tmp_path / "src"
    stage_src.mkdir()

    # 1. Scraper log harvest_summary*.json -> always excluded even without repair_reparse.
    hs_rk = "raw/tier-bc-harvests/w5_expansion/5e_precinct_gis/harvest_summary_5e.json"
    assert _is_harvest_summary_scraper_log("silver_private/v1/tabular/x.parquet", [hs_rk])
    hs_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="tabular",
        filename="priv_tab_w5_expansion_harvest_summary_5e.parquet",
        df=pd.DataFrame({"summary": ["ok"], "source_r2_key": [hs_rk]}),
        raw_r2_keys=[hs_rk],
        source_group="w5_expansion",
    )

    # 2. FL DOS 19-col headerless col_0..col_18
    fl_rk = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2020_2026/2025-gen_sd-15-hd-40.zip"
    )
    fl_df = pd.DataFrame({f"col_{i}": [f"v{i}"] for i in range(19)} | {"_source_r2_key": [fl_rk]})
    fl_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="tabular",
        filename="priv_tab_st_fl_precinct_2025.parquet",
        df=fl_df,
        raw_r2_keys=[fl_rk],
        source_group="st_fl_precinct_results_zips",
    )

    # 3. NYC EDLevel 22-col headerless col_0..col_21
    nyc_rk = (
        "raw/fetched-tier-bc/nyc/nyc_edlevel_residual_votes/"
        "00000100000Citywide_President_Vice_President_Citywide_EDLevel.csv"
    )
    nyc_df = pd.DataFrame({f"col_{i}": [f"v{i}"] for i in range(22)} | {"_source_r2_key": [nyc_rk]})
    nyc_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="tabular",
        filename="priv_tab_nyc_edlevel_pres.parquet",
        df=nyc_df,
        raw_r2_keys=[nyc_rk],
        source_group="nyc_edlevel",
    )

    # 4. Subtotal-polluted nv_vr_2026
    nv_rk = "raw/fetched-tier-bc/local_browser_harvest/nv_vr_2026/nv_2026_excel_0_20681.xlsx"
    nv_df = pd.DataFrame(
        {
            "county": ["Clark", "Washoe", "Total"],
            "active_voters": ["100", "200", "300"],
            "_source_r2_key": [nv_rk] * 3,
        }
    )
    nv_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="tabular",
        filename="priv_tab_nv_vr_2026_0.parquet",
        df=nv_df,
        raw_r2_keys=[nv_rk],
        source_group="nv_vr_2026",
    )

    # 5. CVR Unnamed:* repair hook
    cvr_rk = "raw/fetched-tier-bc/tier7_hcr_gov_cvr/or/umatilla_2026g.xlsx"
    cvr_df = pd.DataFrame(
        {
            "vendor_format": ["ess"],
            "source_r2_key": [cvr_rk],
            "source_sha256": ["a" * 64],
            "source_trust": ["official_or_primary"],
            "reconciled_vs_official": [False],
            "jurisdiction_name": ["Umatilla, OR"],
            "election_label": ["2026G"],
            "precinct_name": ["P1"],
            "ballot_type": ["All"],
            "contest_name": ["President"],
            "selection_name": ["Unnamed: 3"],
            "party": ["DEM"],
            "is_overvote": [False],
            "is_undervote": [False],
            "is_writein": [False],
            "votes": [42],
        }
    )
    cvr_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="cvr_canonical",
        filename="priv_cvr_umatilla_2026g.parquet",
        df=cvr_df,
        raw_r2_keys=[cvr_rk],
        source_group="tier7_hcr_gov_cvr",
    )

    # 6. GeoJSON CRS repair hook
    geo_rk = "raw/fetched-tier-bc/p2/st_ma_massgis_boston_precincts_gis/wards.json"
    geo_df = pd.DataFrame(
        {
            "source_r2_key": [geo_rk],
            "source_sha256": ["a" * 64],
            "feature_index": [0],
            "feature_id": ["1"],
            "geometry_type": ["Point"],
            "lon_min": [-71.06],
            "lat_min": [42.36],
            "lon_max": [-71.06],
            "lat_max": [42.36],
            "centroid_lon": [-71.06],
            "centroid_lat": [42.36],
            "coords_valid": [True],
            "properties_json": ['{"ward": "1"}'],
            "geometry_json": ['{"type":"Point","coordinates":[-71.06,42.36]}'],
        }
    )
    geo_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="geojson",
        filename="priv_gis_ma_wards.parquet",
        df=geo_df,
        raw_r2_keys=[geo_rk],
        source_group="st_ma_massgis",
    )

    geo_hook_called: list[str] = []

    def _geo_hook(pq_path: Path, **kwargs: Any) -> bool:
        geo_hook_called.append(kwargs["silver_r2_key"])
        return True

    private_catalog = {
        "schema_version": "eavs_silver_private_catalog.v1",
        "families": {
            "tabular": {"artifacts": [hs_art, fl_art, nyc_art, nv_art]},
            "cvr_canonical": {"artifacts": [cvr_art]},
            "geojson": {"artifacts": [geo_art]},
        },
    }
    client = _FakeR2Client(objects)
    out_stage = tmp_path / "out_stage"
    report = promote_enclave(
        schema_catalog_path=_licensed_catalog(
            tmp_path, hs_art, fl_art, nyc_art, nv_art, cvr_art, geo_art
        ),
        private_catalog=private_catalog,
        out_stage=out_stage,
        report_out=tmp_path / "report.json",
        needs_reparse_out=tmp_path / "needs_reparse.json",
        promoted_private_keys_out=tmp_path / "promoted_keys.txt",
        client=client,  # type: ignore[arg-type]
        workers=1,
        repair_reparse=True,
        geojson_reparse_fn=_geo_hook,
    )

    excl_map = {e["enclave_r2_key"]: e["excluded_reason"] for e in report["excluded"]}
    assert excl_map[hs_art["silver_r2_key"]] == "scraper_log_harvest_summary"
    assert hs_art["silver_r2_key"] not in client.downloaded

    prom_map = {p["enclave_r2_key"]: p for p in report["promoted"]}
    assert fl_art["silver_r2_key"] in prom_map
    assert nyc_art["silver_r2_key"] in prom_map
    assert nv_art["silver_r2_key"] in prom_map
    assert cvr_art["silver_r2_key"] not in prom_map
    nr_map = {n["enclave_r2_key"]: n["reason"] for n in report["needs_reparse"]}
    assert nr_map[cvr_art["silver_r2_key"]] == "cvr_unnamed_requires_source_reparse"
    assert geo_art["silver_r2_key"] in prom_map
    assert geo_hook_called == [geo_art["silver_r2_key"]]

    # Verify repaired schemas and receipts.
    fl_out = out_stage / prom_map[fl_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_schema(fl_out).names[:19] == list(FL_DOS_PRECINCT_19_HEADERS)
    nyc_out = out_stage / prom_map[nyc_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_schema(nyc_out).names[:22] == list(NYC_EDLEVEL_22_HEADERS)
    nv_out = out_stage / prom_map[nv_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_metadata(nv_out).num_rows == 2
    nv_rec = json.loads(receipt_path_for(nv_out).read_text(encoding="utf-8"))
    assert nv_rec["extra_meta"]["reparse_repair"].startswith("strip_subtotal_rows:")
    assert nv_rec["extra_meta"]["enclave_source_sha256"] == nv_art["parquet_sha256"]


def test_geojson_family_single_skip_count_and_col1_subtotal_repair_plus_default_hooks(
    tmp_path: Path,
) -> None:
    # 1. Single inadmissible GeoJSON must report skipped_files == 1 (not 2).
    bad_geo_row = {
        "r2_key": (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Erath__CVR_November_2020.zip.part000"
        ),
        "sha256": "0" * 64,
        "stored_bytes": 100,
        "source_group": "bad_geo",
        "route": "geojson",
    }
    (tmp_path / "geo_stage").mkdir(parents=True, exist_ok=True)
    geo_rep = run_geojson_family(
        [bad_geo_row],
        client=_FakeR2Client({}),  # type: ignore[arg-type]
        stage_dir=tmp_path / "geo_stage",
        max_bytes=1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert geo_rep["skipped_files"] == 1

    # 2. promote_h1_ring0 strips subtotals in col 1 (key_col=sub_col), chains FL-19 rename +
    #    subtotal stripping, preserves banner/header/blank conservation, and runs default hooks.
    objects: dict[str, bytes] = {}
    src = tmp_path / "src"
    src.mkdir()
    fl_rk = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2020_2026/2025-fl-sub.zip"
    )
    row_data = {f"col_{i}": [f"v{i}", "Total"] for i in range(19)} | {"_source_r2_key": [fl_rk] * 2}
    fl_art = _stage_fake_enclave(
        objects,
        src,
        family="tabular",
        filename="priv_tab_fl_sub.parquet",
        df=pd.DataFrame(row_data),
        raw_r2_keys=[fl_rk],
        source_group="st_fl_precinct_results_zips",
    )
    rec_obj = json.loads(objects[fl_art["receipt_r2_key"]].decode("utf-8"))
    rec_obj["conservation"]["banner_rows"] = 2
    rec_obj["conservation"]["header_rows"] = 1
    objects[fl_art["receipt_r2_key"]] = json.dumps(rec_obj).encode("utf-8")

    col1_rk = "raw/az/az_vr.csv"
    col1_art = _stage_fake_enclave(
        objects,
        src,
        family="tabular",
        filename="priv_tab_az_vr_col1.parquet",
        df=pd.DataFrame(
            {
                "state": ["AZ", "AZ", "AZ"],
                "county": ["Maricopa", "Pima", "Grand Total"],
                "registered": ["10", "20", "30"],
                "_source_r2_key": [col1_rk] * 3,
            }
        ),
        raw_r2_keys=[col1_rk],
        source_group="az_vr",
    )
    # 3. Default GeoJSON CRS repair reprojects EPSG:3857 raw GeoJSON.
    geo_rk = "raw/mn/wards_3857.geojson"
    raw_3857 = json.dumps(
        {
            "type": "FeatureCollection",
            "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
            "features": [
                {
                    "type": "Feature",
                    "properties": {"ward": "1"},
                    "geometry": {"type": "Point", "coordinates": [-10383882.0, 5617665.0]},
                }
            ],
        }
    ).encode("utf-8")
    objects[geo_rk] = raw_3857
    geo_art = _stage_fake_enclave(
        objects,
        src,
        family="geojson",
        filename="priv_gis_mn_3857.parquet",
        df=pd.DataFrame(
            {
                "source_r2_key": [geo_rk],
                "source_sha256": [_sha256_bytes(raw_3857)],
                "feature_index": [0],
                "feature_id": ["1"],
                "geometry_type": ["Point"],
                "lon_min": [-10383882.0],
                "lat_min": [5617665.0],
                "lon_max": [-10383882.0],
                "lat_max": [5617665.0],
                "centroid_lon": [-10383882.0],
                "centroid_lat": [5617665.0],
                "coords_valid": [False],
                "properties_json": ['{"ward": "1"}'],
                "geometry_json": ['{"type":"Point","coordinates":[-10383882.0,5617665.0]}'],
            }
        ),
        raw_r2_keys=[geo_rk],
        source_group="mn_wards",
    )
    client = _FakeR2Client(objects)
    out_stage = tmp_path / "prom_out"
    rep = promote_enclave(
        schema_catalog_path=_licensed_catalog(tmp_path, fl_art, col1_art, geo_art),
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {
                "tabular": {"artifacts": [fl_art, col1_art]},
                "geojson": {"artifacts": [geo_art]},
            },
        },
        out_stage=out_stage,
        report_out=tmp_path / "rep.json",
        needs_reparse_out=tmp_path / "nr.json",
        promoted_private_keys_out=tmp_path / "pk.txt",
        client=client,  # type: ignore[arg-type]
        workers=1,
        repair_reparse=True,
        cvr_reparse_fn=_default_cvr_reparse_fn,
        geojson_reparse_fn=_default_geojson_reparse_fn,
    )
    prom_map = {p["enclave_r2_key"]: p for p in rep["promoted"]}
    assert fl_art["silver_r2_key"] in prom_map
    assert col1_art["silver_r2_key"] in prom_map
    assert geo_art["silver_r2_key"] in prom_map
    fl_out = out_stage / prom_map[fl_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_schema(fl_out).names[:19] == list(FL_DOS_PRECINCT_19_HEADERS)
    assert pq.read_metadata(fl_out).num_rows == 1
    fl_rec = json.loads(receipt_path_for(fl_out).read_text(encoding="utf-8"))
    assert fl_rec["conservation"]["banner_rows"] == 2
    assert fl_rec["conservation"]["header_rows"] == 1
    assert fl_rec["conservation"]["footer_rows"] == 1
    col1_out = out_stage / prom_map[col1_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_metadata(col1_out).num_rows == 2
    geo_out = out_stage / prom_map[geo_art["silver_r2_key"]]["ring0_r2_key"]
    gdf = pd.read_parquet(geo_out)
    assert bool(gdf["coords_valid"].all())
    assert -94.0 < float(gdf["lon_min"].iloc[0]) < -92.5
