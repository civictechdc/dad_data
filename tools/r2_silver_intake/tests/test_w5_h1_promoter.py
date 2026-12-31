"""Unit tests for W5-H1 Enclave Promoter, Pre-Normalized Ring-0 Indexer, and Publisher."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from h1_fixtures import (
    _df_to_parquet_bytes,
    _licensed_catalog,
    _MockR2Client,
    _stage_enclave_object,
    _write_schema_catalog,
)
import pandas as pd

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    assert_no_private_leaks,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
    _has_valid_promoted_enclave_sha256,
    audit_silver_directory,
)
from r2_silver_intake.cli.promote_h1_ring0 import (
    H1_NEEDS_REPARSE_SCHEMA_VERSION,
    H1_REPORT_SCHEMA_VERSION,
    promote_enclave,
)
from r2_silver_intake.cli.promote_h1_ring0 import main as promote_main
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION


def test_promote_enclave_exclusions_gap_tagging_reparse_and_clean_promotion(
    tmp_path: Path,
) -> None:
    """Exercise promote-enclave gates: PL94-171, hard-block, Socrata caps, PII, reparse, clean."""
    client = _MockR2Client()

    # 1. Raw P.L. 94-171 geo header -> excluded immediately without download.
    pl94_key = "silver_private/v1/tabular/priv_tab_precinct_block_weigh_ca_2020_pl.parquet"
    pl94_art = {
        "silver_r2_key": pl94_key,
        "receipt_r2_key": f"{pl94_key}.sha256.json",
        "raw_r2_keys": ["raw/fetched-tier-bc/precinct_block_weigh/ca_2020_pl.csv"],
        "parquet_bytes": 5000,
        "parquet_sha256": "1" * 64,
        "parquet_md5": "1" * 32,
        "row_count": 250000,
        "col_count": 12,
    }

    # 2. Hard-blocked voter roll & NY Socrata contributions -> excluded without download.
    voter_roll_art = {
        "silver_r2_key": "silver_private/v1/tabular/priv_tab_5f_voter_roll_nc.parquet",
        "receipt_r2_key": "silver_private/v1/tabular/priv_tab_5f_voter_roll_nc.parquet.sha256.json",
        "raw_r2_keys": ["raw/fetched-tier-bc/5f_voter_roll/nc_voters.csv"],
        "parquet_bytes": 5000,
        "parquet_sha256": "2" * 64,
        "parquet_md5": "2" * 32,
        "row_count": 10000,
        "col_count": 8,
    }
    ny_contrib_art = {
        "silver_r2_key": "silver_private/v1/tabular/priv_tab_ny_socrata_contributions.parquet",
        "receipt_r2_key": (
            "silver_private/v1/tabular/priv_tab_ny_socrata_contributions.parquet.sha256.json"
        ),
        "raw_r2_keys": ["raw/fetched-tier-bc/ny_socrata_contributions/data.json"],
        "parquet_bytes": 4000,
        "parquet_sha256": "3" * 64,
        "parquet_md5": "3" * 32,
        "row_count": 1000,
        "col_count": 6,
    }

    # 3. NY Socrata finance 1,000-row capped duplicates -> excluded without download.
    ny_fin_key = "silver_private/v1/tabular/priv_tab_5d_finance_weather_n_4j2b_6a2j.parquet"
    ny_fin_cap_art = {
        "silver_r2_key": ny_fin_key,
        "receipt_r2_key": f"{ny_fin_key}.sha256.json",
        "raw_r2_keys": ["raw/fetched-tier-bc/5d_finance_weather_n/4j2b_6a2j.json"],
        "parquet_bytes": 3000,
        "parquet_sha256": "4" * 64,
        "parquet_md5": "4" * 32,
        "row_count": 1000,
        "col_count": 5,
    }
    ny_dqit_key = "silver_private/v1/tabular/priv_tab_d2_finance_election__dqit_zt74.parquet"
    ny_fin_cap_dqit = {
        "silver_r2_key": ny_dqit_key,
        "receipt_r2_key": f"{ny_dqit_key}.sha256.json",
        "raw_r2_keys": ["raw/fetched-tier-bc/d2_finance_election/dqit-zt74.json"],
        "parquet_bytes": 3000,
        "parquet_sha256": "5" * 64,
        "parquet_md5": "5" * 32,
        "row_count": 1000,
        "col_count": 5,
    }

    # 4. PII column artifact (vuid + first_name) and SSN-in-value artifact -> excluded after scan.
    pii_col_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_clean_looking_path_with_pii.parquet",
        df=pd.DataFrame(
            {
                "vuid": ["V001", "V002"],
                "first_name": ["Alice", "Bob"],
                "last_name": ["Smith", "Jones"],
                "source_r2_key": ["raw/wa/clean_looking.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/wa/clean_looking.csv"],
        source_group="wa_clean",
    )
    ssn_val_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_notes_with_ssn.parquet",
        df=pd.DataFrame(
            {
                "county": ["King", "Pierce"],
                "notes": ["ok", "leaked 123-45-6789 inside note"],
                "source_r2_key": ["raw/wa/notes.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/wa/notes.csv"],
        source_group="wa_notes",
    )

    # 5. Needs reparse: headerless NYC EDLevel col_0..col_3, subtotal row, formula literal.
    nyc_edlevel_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_nyc_edlevel_2024.parquet",
        df=pd.DataFrame(
            {
                "col_0": ["AD01", "AD02"],
                "col_1": ["ED01", "ED02"],
                "col_2": ["President", "President"],
                "col_3": ["120", "145"],
                "source_r2_key": ["raw/ny/nyc_edlevel_2024.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/ny/nyc_edlevel_2024.csv"],
        source_group="nyc_edlevel",
    )
    subtotal_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_county_with_subtotals.parquet",
        df=pd.DataFrame(
            {
                "county": ["Wake", "Durham", "Grand Total"],
                "ballots": [100, 200, 300],
                "source_r2_key": ["raw/nc/county_turnout.csv"] * 3,
            }
        ),
        raw_r2_keys=["raw/nc/county_turnout.csv"],
        source_group="nc_turnout",
    )
    formula_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_excel_formula_leak.parquet",
        df=pd.DataFrame(
            {
                "county_fips": ['="01001"', '="01003"'],
                "votes": [50, 75],
                "source_r2_key": ["raw/al/formula_results.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/al/formula_results.csv"],
        source_group="al_results",
    )
    bad_sha_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_corrupt_sha.parquet",
        df=pd.DataFrame({"county": ["Ada"], "votes": [500], "source_r2_key": ["raw/id/ada.csv"]}),
        raw_r2_keys=["raw/id/ada.csv"],
        source_group="id_ada",
        catalog_sha_override="f" * 64,
    )

    # 6. Clean WA SAO BARS Schedule 01 (reviewed public license, zero PII) -> PROMOTE!
    wa_sao_rk = "raw/fetched-tier-bc/5g_browser_wa_sao/bars_schedule01_2023.csv"
    wa_sao_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_wa_sao_bars_schedule01_2023.parquet",
        df=pd.DataFrame(
            {
                "mcag": ["0001", "0002", "0003"],
                "fiscal_year": [2023, 2023, 2023],
                "bars_code": ["3111000", "3131100", "5144000"],
                "amount": [125000.5, 48000.0, 91200.25],
                "source_r2_key": [wa_sao_rk] * 3,
            }
        ),
        raw_r2_keys=[wa_sao_rk],
        source_group="wa_sao_bars",
    )

    # 7. Legitimate non-finance 1,000-row Socrata cap -> PROMOTE + gap-tag source_gaps!
    socrata_ok_rk = "raw/fetched-tier-bc/wa_socrata_ballot_drops/ab12-cd34.json"
    socrata_ok_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_wa_socrata_ab12_cd34.parquet",
        df=pd.DataFrame(
            {
                "jurisdiction": [f"County {i}" for i in range(1000)],
                "drop_boxes": [i + 1 for i in range(1000)],
                "source_r2_key": [socrata_ok_rk] * 1000,
            }
        ),
        raw_r2_keys=[socrata_ok_rk],
        source_group="wa_socrata_drops",
    )

    # 8. Legitimate 2,000-feature ArcGIS GeoJSON cap -> PROMOTE + gap-tag source_gaps!
    arcgis_rk = "raw/fetched-tier-bc/5e_precinct_gis/wa_precincts.esri.json"
    arcgis_art = _stage_enclave_object(
        client,
        family="geojson",
        filename="priv_gis_wa_precincts_2024.parquet",
        df=pd.DataFrame(
            {
                "source_r2_key": [arcgis_rk] * 2000,
                "source_sha256": ["b" * 64] * 2000,
                "feature_index": list(range(2000)),
                "feature_id": [str(i) for i in range(2000)],
                "geometry_type": ["Point"] * 2000,
                "lon_min": [-122.33] * 2000,
                "lat_min": [47.61] * 2000,
                "lon_max": [-122.33] * 2000,
                "lat_max": [47.61] * 2000,
                "centroid_lon": [-122.33] * 2000,
                "centroid_lat": [47.61] * 2000,
                "coords_valid": [True] * 2000,
                "properties_json": ['{"precinct": "P1"}'] * 2000,
                "geometry_json": ['{"type":"Point","coordinates":[-122.33,47.61]}'] * 2000,
            }
        ),
        raw_r2_keys=[arcgis_rk],
        source_group="wa_precinct_gis",
    )

    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            *(
                {"r2_key": a["raw_r2_keys"][0]}
                for a in (
                    pii_col_art,
                    ssn_val_art,
                    nyc_edlevel_art,
                    subtotal_art,
                    formula_art,
                    bad_sha_art,
                )
            ),
            {"r2_key": wa_sao_rk, "license_class": "public_domain_state"},
            {"r2_key": socrata_ok_rk, "license_class": "public_domain_state"},
            {
                "r2_key": arcgis_rk,
                "license_class": "public_domain_state",
                "declared_ext": ".json",
                "detected_format": "json",
            },
        ],
    )

    private_catalog = {
        "schema_version": "eavs_silver_private_catalog.v1",
        "families": {
            "tabular": {
                "artifacts": [
                    pl94_art,
                    voter_roll_art,
                    ny_contrib_art,
                    ny_fin_cap_art,
                    ny_fin_cap_dqit,
                    pii_col_art,
                    ssn_val_art,
                    nyc_edlevel_art,
                    subtotal_art,
                    formula_art,
                    bad_sha_art,
                    wa_sao_art,
                    socrata_ok_art,
                ]
            },
            "geojson": {"artifacts": [arcgis_art]},
        },
    }

    out_stage = tmp_path / "stage"
    report_out = tmp_path / "report.json"
    needs_reparse_out = tmp_path / "needs_reparse.json"
    promoted_keys_out = tmp_path / "promoted_private_keys.txt"

    report = promote_enclave(
        private_catalog=private_catalog,
        out_stage=out_stage,
        report_out=report_out,
        needs_reparse_out=needs_reparse_out,
        promoted_private_keys_out=promoted_keys_out,
        schema_catalog_path=sc_path,
        client=client,
        existing_public_keys=["silver/v1/tabular/tab_wa_sao_bars_schedule01_2023.parquet"],
        workers=2,
    )

    assert report["schema_version"] == H1_REPORT_SCHEMA_VERSION
    assert report["summary"]["promoted_ring0_count"] == 3
    assert report["summary"]["promoted_enclave_count"] == 3
    assert report["summary"]["gap_tagged_count"] == 2

    # Never downloaded PL94-171, hard-blocked voter roll, NY contrib, or NY Socrata finance caps.
    for skipped_key in (
        pl94_art["silver_r2_key"],
        voter_roll_art["silver_r2_key"],
        ny_contrib_art["silver_r2_key"],
        ny_fin_cap_art["silver_r2_key"],
        ny_fin_cap_dqit["silver_r2_key"],
    ):
        assert skipped_key not in client.downloaded

    excl_map = {e["enclave_r2_key"]: e["excluded_reason"] for e in report["excluded"]}
    assert excl_map[pl94_art["silver_r2_key"]] == "pl94_171_superseded_by_w6_dreams"
    assert excl_map[voter_roll_art["silver_r2_key"]] == "hard_block_path"
    assert excl_map[ny_contrib_art["silver_r2_key"]] == "hard_block_path"
    assert excl_map[ny_fin_cap_art["silver_r2_key"]] == "superseded_socrata_finance_1000_cap"
    assert excl_map[ny_fin_cap_dqit["silver_r2_key"]] == "superseded_socrata_finance_1000_cap"
    assert excl_map[pii_col_art["silver_r2_key"]] == "individual_pii_detected"
    assert excl_map[ssn_val_art["silver_r2_key"]] == "individual_pii_detected"

    reparse_doc = json.loads(needs_reparse_out.read_text(encoding="utf-8"))
    assert reparse_doc["schema_version"] == H1_NEEDS_REPARSE_SCHEMA_VERSION
    rep_map = {i["silver_r2_key"]: i["reason"] for i in reparse_doc["items"]}
    assert rep_map[nyc_edlevel_art["silver_r2_key"]] == "headerless_synthetic_columns"
    assert rep_map[subtotal_art["silver_r2_key"]] == "tabular_subtotal_rows_present"
    assert rep_map[formula_art["silver_r2_key"]] == "audit_public_p0_failure"
    assert rep_map[bad_sha_art["silver_r2_key"]] == "enclave_sha256_mismatch"

    # Verify collision avoidance renamed WA SAO cleanly and preserved exact zero-reparse sha256.
    prom_by_enclave = {p["enclave_r2_key"]: p for p in report["promoted"]}
    wa_prom = prom_by_enclave[wa_sao_art["silver_r2_key"]]
    assert wa_prom["ring0_r2_key"] != "silver/v1/tabular/tab_wa_sao_bars_schedule01_2023.parquet"
    assert wa_prom["ring0_r2_key"].startswith(
        "silver/v1/tabular/h1_tab_wa_sao_bars_schedule01_2023_"
    )
    assert wa_prom["parquet_sha256"] == wa_sao_art["parquet_sha256"]

    # Verify promoted_private_keys.txt lists all 3 original enclave keys.
    pruned_lines = [
        line.strip()
        for line in promoted_keys_out.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert pruned_lines == sorted(
        [
            wa_sao_art["silver_r2_key"],
            socrata_ok_art["silver_r2_key"],
            arcgis_art["silver_r2_key"],
        ]
    )

    # Verify every staged Ring-0 receipt has zero private leaks, valid promoted_from_enclave_sha256,
    # documented provenance, and gap-tagged receipts carry exceeded_transfer_limit + source_gaps.
    for prom in report["promoted"]:
        staged_pq = out_stage / prom["ring0_r2_key"]
        staged_rec_p = Path(str(staged_pq) + ".sha256.json")
        assert staged_pq.is_file()
        assert staged_rec_p.is_file()
        rec = json.loads(staged_rec_p.read_text(encoding="utf-8"))
        assert_no_private_leaks(rec, label=staged_rec_p.name)
        assert not _contains_silver_private(rec)
        assert "enclave_classification" not in rec
        assert rec["visibility"] == "public"
        assert str(rec.get("adapter_id") or "").strip()
        assert str(rec.get("parser_version") or "").strip()
        assert rec.get("source_urls")
        assert rec.get("raw_sha256")
        assert _has_valid_promoted_enclave_sha256(rec)
        if prom["gap_tagged"]:
            assert rec["extra_meta"]["exceeded_transfer_limit"] is True
            assert len(rec["extra_meta"]["source_gaps"]) == 1

    # Full directory public audit must PASS with zero P0 AND zero unannotated truncation P1s!
    full_audit = audit_silver_directory(
        out_stage / "silver" / "v1",
        schema_catalog_path=sc_path,
        visibility="public",
        require_receipts=True,
        workers=1,
    )
    assert full_audit["verdict"] == "PASS", full_audit["p0_failures"]
    assert full_audit["p0_failure_count"] == 0
    assert (
        full_audit["p1_warning_counts_by_gate"].get("receipt_unannotated_truncation_cliff", 0) == 0
    )


def test_promote_enclave_compacts_homogeneous_series_and_skips_schema_drift(tmp_path: Path) -> None:
    """Compact identical-schema media_nyt_precinct shards; keep schema-divergent rdh_list 1:1."""
    client = _MockR2Client()

    nyt_1 = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_media_nyt_precinct_ca.parquet",
        df=pd.DataFrame(
            {
                "precinct_id": ["CA-001", "CA-002"],
                "votes_dem": [120, 150],
                "source_r2_key": ["raw/media_nyt_precinct/ca.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/media_nyt_precinct/ca.csv"],
        source_group="media_nyt_precinct",
    )
    nyt_2 = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_media_nyt_precinct_tx.parquet",
        df=pd.DataFrame(
            {
                "precinct_id": ["TX-001", "TX-002"],
                "votes_dem": [80, 95],
                "source_r2_key": ["raw/media_nyt_precinct/tx.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/media_nyt_precinct/tx.csv"],
        source_group="media_nyt_precinct",
    )
    # Divergent schemas for rdh_list -> must NOT compact.
    rdh_1 = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_rdh_list_ga.parquet",
        df=pd.DataFrame(
            {"precinct_id": ["GA-1"], "votes": [50], "source_r2_key": ["raw/rdh_list/ga.csv"]}
        ),
        raw_r2_keys=["raw/rdh_list/ga.csv"],
        source_group="rdh_list",
    )
    rdh_2 = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_rdh_list_fl.parquet",
        df=pd.DataFrame(
            {
                "precinct_id": ["FL-1"],
                "votes": [60],
                "extra_col": ["x"],
                "source_r2_key": ["raw/rdh_list/fl.csv"],
            }
        ),
        raw_r2_keys=["raw/rdh_list/fl.csv"],
        source_group="rdh_list",
    )

    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": "raw/media_nyt_precinct/ca.csv",
                "license_class": "public_domain_state",
            },
            {
                "r2_key": "raw/media_nyt_precinct/tx.csv",
                "license_class": "public_domain_state",
            },
            {"r2_key": "raw/rdh_list/ga.csv", "license_class": "public_domain_state"},
            {"r2_key": "raw/rdh_list/fl.csv", "license_class": "public_domain_state"},
        ],
    )
    private_catalog = {
        "schema_version": "eavs_silver_private_catalog.v1",
        "families": {"tabular": {"artifacts": [nyt_1, nyt_2, rdh_1, rdh_2]}},
    }

    out_stage = tmp_path / "stage"
    promoted_keys_out = tmp_path / "promoted_keys.txt"
    report = promote_enclave(
        private_catalog=private_catalog,
        out_stage=out_stage,
        report_out=tmp_path / "report.json",
        needs_reparse_out=tmp_path / "reparse.json",
        promoted_private_keys_out=promoted_keys_out,
        schema_catalog_path=sc_path,
        client=client,
        compact_series=True,
        workers=2,
    )

    assert report["summary"]["promoted_enclave_count"] == 4
    assert report["summary"]["promoted_ring0_count"] == 3
    assert report["summary"]["compacted_series_count"] == 1
    assert report["compacted_series"][0]["series"] == "media_nyt_precinct"
    assert report["compacted_series"][0]["row_count"] == 4

    comp_pq = out_stage / "silver" / "v1" / "tabular" / "tab_media_nyt_precinct_compacted.parquet"
    assert comp_pq.is_file()
    assert len(pd.read_parquet(comp_pq)) == 4
    comp_rec = json.loads(Path(str(comp_pq) + ".sha256.json").read_text(encoding="utf-8"))
    assert _has_valid_promoted_enclave_sha256(comp_rec)
    assert len(comp_rec["extra_meta"]["promoted_from_enclave_sha256s"]) == 2
    assert not _contains_silver_private(comp_rec)

    # All 4 original enclave keys are recorded for post-publish enclave pruning.
    pruned = promoted_keys_out.read_text(encoding="utf-8").splitlines()
    assert len(pruned) == 4

    audit = audit_silver_directory(
        out_stage / "silver" / "v1",
        schema_catalog_path=sc_path,
        visibility="public",
        require_receipts=True,
        workers=1,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]


def test_cli_offline_local_corpora_entry_points(tmp_path: Path) -> None:
    """Smoke-test both CLI subcommands end-to-end offline using local corpora roots."""
    corpora = tmp_path / "corpora"
    enclave_pq = corpora / "silver_private" / "v1" / "tabular" / "priv_tab_wa_local.parquet"
    enclave_pq.parent.mkdir(parents=True, exist_ok=True)
    rk = "raw/wa/local_clean.csv"
    df = pd.DataFrame({"county": ["King"], "votes": [900], "source_r2_key": [rk]})
    df.to_parquet(enclave_pq, index=False, compression="zstd")
    raw_b = enclave_pq.read_bytes()
    sha = hashlib.sha256(raw_b).hexdigest()
    md5 = hashlib.md5(raw_b).hexdigest()
    Path(str(enclave_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_r2_key": "silver_private/v1/tabular/priv_tab_wa_local.parquet",
                "sha256": sha,
                "parquet_sha256": sha,
                "md5": md5,
                "bytes": len(raw_b),
                "rows": 1,
                "raw_sha256": {rk: "e" * 64},
                "extra_meta": {"source_group": "wa_local"},
            }
        ),
        encoding="utf-8",
    )

    local_enclave_key = "silver_private/v1/tabular/priv_tab_wa_local.parquet"
    priv_cat_path = tmp_path / "silver_private_catalog.v1.json"
    priv_cat_path.write_text(
        json.dumps(
            {
                "schema_version": "eavs_silver_private_catalog.v1",
                "families": {
                    "tabular": {
                        "artifacts": [
                            {
                                "silver_r2_key": local_enclave_key,
                                "receipt_r2_key": f"{local_enclave_key}.sha256.json",
                                "raw_r2_keys": [rk],
                                "parquet_bytes": len(raw_b),
                                "parquet_sha256": sha,
                                "parquet_md5": md5,
                                "row_count": 1,
                                "col_count": 3,
                            }
                        ]
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    pre_pq = corpora / "eavs_big_harvests" / "w5" / "clean_cli.parquet"
    pre_pq.parent.mkdir(parents=True, exist_ok=True)
    pre_pq.write_bytes(_df_to_parquet_bytes(pd.DataFrame({"county": ["King"], "votes": [55]})))
    Path(str(pre_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "artifact": pre_pq.name,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/clean_cli.csv"],
                "raw_sha256": {"raw/wa/clean_cli.csv": "e" * 64},
            }
        ),
        encoding="utf-8",
    )
    pre_sha = hashlib.sha256(pre_pq.read_bytes()).hexdigest()
    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": "raw/wa/clean_cli.csv"},
            {"r2_key": rk, "license_class": "public_domain_state", "route": "tabular"},
            {
                "r2_key": "companions-cache/eavs_big_harvests/w5/clean_cli.parquet",
                "route": "skip_already_parquet",
                "stored_bytes": pre_pq.stat().st_size,
                "sha256": pre_sha,
            },
        ],
    )

    stage_dir = tmp_path / "cli_stage"
    rc_prom = promote_main(
        [
            "promote-enclave",
            "--private-catalog",
            str(priv_cat_path),
            "--schema-catalog",
            str(sc_path),
            "--out-stage",
            str(stage_dir),
            "--report-out",
            str(tmp_path / "cli_report.json"),
            "--needs-reparse-out",
            str(tmp_path / "cli_reparse.json"),
            "--promoted-private-keys-out",
            str(tmp_path / "cli_keys.txt"),
            "--local-corpora-root",
            str(corpora),
            "--workers",
            "1",
        ]
    )
    assert rc_prom == 0
    assert (stage_dir / "silver" / "v1" / "tabular" / "tab_wa_local.parquet").is_file()

    idx_out = tmp_path / "cli_pre_norm.json"
    rc_idx = promote_main(
        [
            "index-pre-normalized",
            "--schema-catalog",
            str(sc_path),
            "--out",
            str(idx_out),
            "--corpora-root",
            str(corpora),
            "--workers",
            "1",
        ]
    )
    assert rc_idx == 0
    idx_doc = json.loads(idx_out.read_text(encoding="utf-8"))
    assert idx_doc["summary"]["admitted_count"] == 1


def test_promote_enclave_post_download_truncated_raw_keys_and_edge_cases(tmp_path: Path) -> None:
    """Verify truncated catalog raw_r2_keys still block hard-blocked receipt keys and edge cases."""
    client = _MockR2Client()

    # 1. Catalog truncates raw_r2_keys to a benign key, but receipt reveals voter_file key!
    hidden_block_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_truncated_bundle.parquet",
        df=pd.DataFrame(
            {
                "county": ["Travis"],
                "votes": [100],
                "source_r2_key": ["raw/tx/clean_part.csv"],
            }
        ),
        raw_r2_keys=["raw/tx/clean_part.csv", "raw/tx/voter_file/hidden_voters.csv"],
        source_group="tx_bundle",
    )
    hidden_block_art["raw_r2_keys"] = ["raw/tx/clean_part.csv"]
    hidden_block_art["raw_r2_keys_truncated"] = True

    # 2. Data-as-header (NOAA station + YYYYMMDD), corrupt receipt, empty Parquet, metadata index.
    data_as_header_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_noaa_data_as_header.parquet",
        df=pd.DataFrame(
            {
                "USW00094728": ["USW00094728"],
                "20241105": ["20241106"],
                "12.5": ["14.0"],
                "0.0": ["0.2"],
                "source_r2_key": ["raw/ny/weather.csv"],
            }
        ),
        raw_r2_keys=["raw/ny/weather.csv"],
        source_group="ny_weather",
    )
    corrupt_rec_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_corrupt_receipt.parquet",
        df=pd.DataFrame({"county": ["Ada"], "votes": [50], "source_r2_key": ["raw/id/ada.csv"]}),
        raw_r2_keys=["raw/id/ada.csv"],
        receipt_corrupt=True,
    )
    empty_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_empty_rows.parquet",
        df=pd.DataFrame(
            {"county": pd.Series([], dtype="str"), "votes": pd.Series([], dtype="int64")}
        ),
        raw_r2_keys=["raw/id/empty.csv"],
    )
    meta_idx_art = {
        "silver_r2_key": "silver_private/v1/tabular/_tabular_cluster_index.parquet",
        "receipt_r2_key": "silver_private/v1/tabular/_tabular_cluster_index.parquet.sha256.json",
        "raw_r2_keys": [],
        "parquet_bytes": 1000,
        "parquet_sha256": "a" * 64,
        "parquet_md5": "a" * 32,
        "row_count": 5,
        "col_count": 12,
    }

    # 3. Clean tabular with private tokens inside extra_meta -> scrubbed cleanly on promotion!
    scrub_rk = "raw/wa/clean_scrub.csv"
    scrub_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_scrub_test.parquet",
        df=pd.DataFrame({"county": ["King"], "votes": [400], "source_r2_key": [scrub_rk]}),
        raw_r2_keys=[scrub_rk],
        source_group="wa_scrub",
        extra_meta={
            "private_origin": "silver_private/v1/tabular/priv_tab_scrub_test.parquet",
            "notes": "clean note",
        },
    )

    private_catalog = {
        "schema_version": "eavs_silver_private_catalog.v1",
        "families": {
            "tabular": {
                "artifacts": [
                    hidden_block_art,
                    data_as_header_art,
                    corrupt_rec_art,
                    empty_art,
                    meta_idx_art,
                    scrub_art,
                ]
            }
        },
    }

    out_stage = tmp_path / "stage_edge"
    report = promote_enclave(
        schema_catalog_path=_licensed_catalog(tmp_path, data_as_header_art, scrub_art),
        private_catalog=private_catalog,
        out_stage=out_stage,
        report_out=tmp_path / "rep_edge.json",
        needs_reparse_out=tmp_path / "nr_edge.json",
        promoted_private_keys_out=tmp_path / "pk_edge.txt",
        client=client,
        workers=1,
    )
    assert meta_idx_art["silver_r2_key"] not in client.downloaded
    excl_map = {e["enclave_r2_key"]: e["excluded_reason"] for e in report["excluded"]}
    assert excl_map[hidden_block_art["silver_r2_key"]] == "hard_block_path"
    assert excl_map[meta_idx_art["silver_r2_key"]] == "enclave_metadata_index"

    nr_map = {n["enclave_r2_key"]: n["reason"] for n in report["needs_reparse"]}
    assert nr_map[data_as_header_art["silver_r2_key"]] == "headerless_data_as_header"
    assert nr_map[corrupt_rec_art["silver_r2_key"]] == "invalid_enclave_receipt"
    assert nr_map[empty_art["silver_r2_key"]] == "empty_parquet"

    assert report["summary"]["promoted_ring0_count"] == 1
    staged_rec_p = out_stage / "silver" / "v1" / "tabular" / "tab_scrub_test.parquet.sha256.json"
    rec = json.loads(staged_rec_p.read_text(encoding="utf-8"))
    assert not _contains_silver_private(rec)
    assert rec["extra_meta"]["notes"] == "clean note"
    assert "private_origin" not in rec["extra_meta"]


def test_promote_enclave_rejects_missing_source_provenance(tmp_path: Path) -> None:
    """Enclave artifacts lacking both raw_r2_keys and source_urls fail closed to needs_reparse."""
    client = _MockR2Client()
    undoc_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_no_provenance.parquet",
        df=pd.DataFrame({"county": ["King"], "votes": [42]}),
        raw_r2_keys=[],
        source_group="wa_mystery",
    )
    report = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [undoc_art]}},
        },
        out_stage=tmp_path / "stage",
        report_out=tmp_path / "rep.json",
        needs_reparse_out=tmp_path / "nr.json",
        promoted_private_keys_out=tmp_path / "pk.txt",
        client=client,
        workers=1,
    )
    assert report["summary"]["promoted_ring0_count"] == 0
    assert report["needs_reparse"][0]["reason"] == "missing_source_provenance"
