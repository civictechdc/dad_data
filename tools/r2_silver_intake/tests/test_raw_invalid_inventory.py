"""Unit tests for raw invalid-data inventory classification, enrichment, and leak guards."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli.audit_silver_outputs import check_schema_catalog_no_leaks
from r2_silver_intake.cli.build_raw_invalid_inventory import (
    SCHEMA_VERSION,
    VALIDITY_STATUSES,
    build_raw_invalid_inventory,
    classify_error_reason,
    main,
    render_markdown_report,
)
from r2_silver_intake.intake.oracle import KNOWN_MISLABELED_MIRROR_KEYS
from r2_silver_intake.intake.registry import SCHEMA_CATALOG_ARROW_SCHEMA, SCHEMA_CATALOG_COLUMNS


def _make_schema_row(
    r2_key: str,
    *,
    sha256: str = "a" * 64,
    source_group: str = "test_group",
    stored_bytes: int = 1024,
    declared_ext: str = ".csv",
    detected_format: str = "csv",
    route: str = "tabular",
    quarantine_reason: str = "",
    sample_preview: str = "",
) -> dict[str, object]:
    return {
        "r2_key": r2_key,
        "sha256": sha256,
        "source_group": source_group,
        "source_slug": r2_key.rsplit("/", 1)[-1],
        "license_class": "public_domain_state",
        "stored_bytes": stored_bytes,
        "raw_bytes": stored_bytes,
        "declared_ext": declared_ext,
        "detected_format": detected_format,
        "encoding": "utf-8",
        "delimiter": ",",
        "has_bom": False,
        "header_row_index": 0,
        "header_row_span": 1,
        "col_count": 3,
        "header_sig": "0123456789abcdef",
        "columns_json": '["a","b","c"]',
        "vendor_hint": "",
        "quarantine_reason": quarantine_reason,
        "pii_columns_json": "[]",
        "route": route,
        "source_trust": "official_state",
        "sample_preview": sample_preview,
    }


def _write_schema_catalog(path: Path, rows: list[dict[str, object]]) -> None:
    df = pd.DataFrame(rows, columns=list(SCHEMA_CATALOG_COLUMNS))
    table = pa.Table.from_pandas(df, schema=SCHEMA_CATALOG_ARROW_SCHEMA, preserve_index=False)
    pq.write_table(table, path)


@pytest.mark.parametrize(
    ("r2_key", "reason", "expected_status"),
    [
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz",
            "known_mislabeled:MISLABELED_CYCLE",
            "invalid_mislabeled",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/az/"
            "Maricopa__CVR_Export_20221130152512_Redacted.zip",
            "RuntimeError:File 'BallotTypeManifest.json' is encrypted, "
            "password required for extraction",
            "invalid_encrypted_archive",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_Deficiency_List.pdf",
            "RuntimeError:pdftotext failed (exit 1): Syntax Warning: May not be a PDF file "
            "Syntax Error: Couldn't find trailer dictionary",
            "invalid_corrupt_or_truncated",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/"
            "2024_P_Mail_Ballot_Administrative_Error_Impacted_Voters.pdf",
            "RuntimeError:pdftotext failed (exit 1): Syntax Error: Invalid XRef entry 0",
            "invalid_corrupt_or_truncated",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/"
            "pre2024__miami_dade__11032020_General_Election_-_CVR_Report.zip",
            "ValueError:binary_null_bytes_in_text",
            "invalid_corrupt_or_truncated",
        ),
        (
            "raw/fetched-tier-bc/p2/loc_sd/FeatureServer_0_query.json",
            "unreadable_json",
            "invalid_corrupt_or_truncated",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/duval.zip",
            "BadZipFile: binary_container_not_text PK00",
            "invalid_corrupt_or_truncated",
        ),
        (
            "raw/fetched-tier-bc/p2/il_ecanvass/DownloadVoteTotals.aspx",
            "ValueError:non_tabular_prose_or_html",
            "invalid_html_error_page",
        ),
        (
            "raw/fetched-tier-bc/tier1_nc/enrs/2022_12_06/provisional_20221206.txt.gz",
            "empty_csv",
            "invalid_empty_payload",
        ),
        (
            "raw/fetched-tier-bc/tier2_mo/mo_stl_city_precincts_2023.geojson.gz",
            "empty_geojson",
            "invalid_empty_payload",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Denton__SendSafely.zip",
            "empty_cvr",
            "invalid_empty_payload",
        ),
        (
            "raw/fetched-tier-bc/p2/race_nc/nc_provisional_agg/provisional_20241105.txt",
            "ValueError:binary_null_bytes_in_text",
            "recoverable_format_quirk",
        ),
        (
            "raw/fetched-tier-bc/tier1_nc/enrs/2024_11_05/provisional_20241105.txt.gz",
            "ValueError:binary_null_bytes_in_text",
            "recoverable_format_quirk",
        ),
        (
            "raw/tier-bc-harvests/w1_and_w2a/raw/companions/governance/lde/ledb_candidatelevel.csv",
            "RuntimeError:DuckDB CLI failed (exit 1): Parameter Not Allowed Error: "
            "The parallel scanner does not support null_padding",
            "recoverable_format_quirk",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz",
            "tar_cvr_deferred",
            "recoverable_format_quirk",
        ),
        (
            "raw/fetched-tier-bc/tier9_tarrant_2024g_ballots/ballots_90b68412018ad430.zip",
            "rind_tarrant_ballot_images",
            "unverified_rind_or_deferred",
        ),
        (
            "raw/fetched-tier-bc/legiscan/_dataset_list.json",
            "control_metadata_json",
            "unverified_rind_or_deferred",
        ),
        (
            "raw/fetched-tier-bc/tier21d_open_mirrors/WI/WI_precincts_2026-08-26.gpkg.gz",
            "parse_err:pii_columns_in_gis_layer:CONTACT",
            "unverified_rind_or_deferred",
        ),
    ],
)
def test_classify_error_reason_buckets(
    r2_key: str,
    reason: str,
    expected_status: str,
) -> None:
    status, clean_reason = classify_error_reason(r2_key, reason)
    assert status == expected_status
    assert clean_reason
    assert status in VALIDITY_STATUSES


def test_nc_provisional_not_marked_corrupt_while_maricopa_and_pa_pdfs_flagged() -> None:
    nc_status, nc_reason = classify_error_reason(
        "provisional_20241105.txt",
        "ValueError:binary_null_bytes_in_text",
    )
    assert nc_status == "recoverable_format_quirk"
    assert "utf16le" in nc_reason.lower()

    maricopa_status, _ = classify_error_reason(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/az/"
        "Maricopa__CVR_Export_20221130152512_Redacted.zip",
        "RuntimeError:File 'BallotTypeManifest.json' is encrypted, "
        "password required for extraction",
    )
    assert maricopa_status == "invalid_encrypted_archive"

    pa_status, _ = classify_error_reason(
        "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_Deficiency_List.pdf",
        "RuntimeError:pdftotext failed (exit 1): Syntax Error: Couldn't find trailer dictionary",
    )
    assert pa_status == "invalid_corrupt_or_truncated"


def test_end_to_end_synthetic_inventory_enrichment_and_leak_checks(tmp_path: Path) -> None:
    mislabel_known_key = next(iter(KNOWN_MISLABELED_MIRROR_KEYS))
    audit_mislabel_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/zz/extra_wrong_state.csv.gz"
    maricopa_base = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/az/"
        "Maricopa__CVR_Export_20221130152512_Redacted.zip"
    )
    maricopa_part0 = f"{maricopa_base}.part000"
    maricopa_parts_json = f"{maricopa_base}.parts.json"
    pa_corrupt_pdf = "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_Deficiency_List.pdf"
    pk00_zip = "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/duval_2020_cvr.zip"
    html_err_key = "raw/fetched-tier-bc/p2/il_ecanvass/DownloadVoteTotals.aspx"
    empty_geo_key = "raw/fetched-tier-bc/tier2_mo/mo_stl_city_precincts_2023.geojson.gz"
    empty_csv_key = "raw/fetched-tier-bc/tier1_nc/enrs/2022_12_06/provisional_20221206.txt.gz"
    bad_crs_key = "raw/tier-bc-harvests/w5_expansion/ne_cass_ogc.geojson"
    nc_utf16_key = "raw/fetched-tier-bc/p2/race_nc/nc_provisional_agg/provisional_20241105.txt"
    ledb_key = (
        "raw/tier-bc-harvests/w1_and_w2a/raw/companions/governance/lde/ledb_candidatelevel.csv"
    )
    tar_cvr_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz"
    rind_key = (
        "raw/fetched-tier-bc/tier9_tarrant_2024g_ballots/ballots_90b68412018ad430.zip.part000"
    )
    control_key = "manifests/raw_archive_manifest.v1.json"
    valid_silver_key = "raw/fetched-tier-bc/tier1_co/2024_results.csv"
    valid_parquet_key = "companions-cache/eavs_big_harvests/w1/sample.parquet"

    rows = [
        _make_schema_row(mislabel_known_key, route="quarantine_mislabel", stored_bytes=500),
        _make_schema_row(audit_mislabel_key, route="cvr_canonical", stored_bytes=600),
        _make_schema_row(
            maricopa_part0,
            route="skip_ballot_image_parts",
            detected_format="skipped",
            stored_bytes=10_000,
        ),
        _make_schema_row(
            maricopa_parts_json,
            route="skip_ballot_image_parts",
            detected_format="skipped",
            stored_bytes=200,
        ),
        _make_schema_row(
            pa_corrupt_pdf, route="pdf_report", detected_format="pdf", stored_bytes=80
        ),
        _make_schema_row(
            pk00_zip,
            route="cvr_canonical",
            detected_format="csv",
            sample_preview="PK00PK\x03\x04Duval.xls",
            stored_bytes=4096,
        ),
        _make_schema_row(html_err_key, route="quarantine_pii_restricted", stored_bytes=3000),
        _make_schema_row(
            empty_geo_key,
            route="geojson",
            detected_format="geojson",
            sample_preview='{"type":"FeatureCollection","features":[]}',
            stored_bytes=58,
        ),
        _make_schema_row(empty_csv_key, route="quarantine_pii_restricted", stored_bytes=32),
        _make_schema_row(bad_crs_key, route="geojson", detected_format="geojson", stored_bytes=900),
        _make_schema_row(nc_utf16_key, route="quarantine_pii_restricted", stored_bytes=25_000),
        _make_schema_row(ledb_key, route="quarantine_pii_restricted", stored_bytes=15_000),
        _make_schema_row(
            tar_cvr_key, route="cvr_canonical", detected_format="tar.gz", stored_bytes=8000
        ),
        _make_schema_row(
            rind_key,
            route="skip_ballot_image_parts",
            detected_format="skipped",
            stored_bytes=500_000,
        ),
        _make_schema_row(
            control_key,
            route="skip_control_plane",
            detected_format="skipped",
            stored_bytes=1000,
        ),
        _make_schema_row(valid_silver_key, route="tabular", stored_bytes=2048),
        _make_schema_row(
            valid_parquet_key,
            route="skip_already_parquet",
            detected_format="parquet",
            stored_bytes=4096,
        ),
    ]
    schema_catalog = tmp_path / "schema_catalog.parquet"
    _write_schema_catalog(schema_catalog, rows)

    # Synthetic Silver outputs: 1 receipt for valid_silver_key + 1 GeoJSON parquet with bad CRS
    silver_root = tmp_path / "silver" / "v1"
    (silver_root / "tabular").mkdir(parents=True)
    (silver_root / "geojson").mkdir(parents=True)
    (silver_root / "tabular" / "co_results.parquet.sha256.json").write_text(
        json.dumps({"raw_sha256": {valid_silver_key: "b" * 64}}),
        encoding="utf-8",
    )
    geo_df = pd.DataFrame(
        {
            "source_r2_key": [bad_crs_key, bad_crs_key, bad_crs_key],
            "coords_valid": [False, False, True],
        }
    )
    geo_df.to_parquet(silver_root / "geojson" / "w5_expansion.parquet", index=False)

    # Synthetic audit JSON
    audit_json = tmp_path / "votedatabase_mirror_audit.json"
    audit_json.write_text(
        json.dumps(
            {
                "adjudicated_critical_findings": [
                    {
                        "r2_key": audit_mislabel_key,
                        "adjudicated_verdict": "MISLABELED_STATE",
                        "adjudicated_reason": "Header belongs to TX, filed under ZZ",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # Synthetic Wave 4B & Wave 4E catalogs
    wave4b_json = tmp_path / "wave4b_chunked_catalog.json"
    wave4b_json.write_text(
        json.dumps(
            {
                "schema_version": "eavs_chunked_silver_catalog.v1",
                "archives": [
                    {
                        "base_key": maricopa_base,
                        "status": "error",
                        "error": (
                            "RuntimeError:File 'BallotTypeManifest.json' is encrypted, "
                            "password required for extraction"
                        ),
                    }
                ],
                "excluded": [
                    {
                        "base_key": (
                            "raw/fetched-tier-bc/tier9_tarrant_2024g_ballots/"
                            "ballots_90b68412018ad430.zip"
                        ),
                        "reason": "rind_tarrant_ballot_images",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    wave4e_json = tmp_path / "wave4e_private_enclave_catalog.json"
    wave4e_json.write_text(
        json.dumps(
            {
                "schema_version": "eavs_private_enclave_silver_catalog.v1",
                "single_files": [
                    {
                        "r2_key": pa_corrupt_pdf,
                        "status": "error",
                        "error": (
                            "RuntimeError:pdftotext failed (exit 1): "
                            "Syntax Error: Couldn't find trailer dictionary"
                        ),
                    },
                    {
                        "r2_key": html_err_key,
                        "status": "error",
                        "error": "ValueError:non_tabular_prose_or_html",
                    },
                    {
                        "r2_key": empty_csv_key,
                        "status": "skipped",
                        "reason": "empty_csv",
                    },
                    {
                        "r2_key": nc_utf16_key,
                        "status": "error",
                        "error": "ValueError:binary_null_bytes_in_text",
                    },
                    {
                        "r2_key": ledb_key,
                        "status": "error",
                        "error": (
                            "RuntimeError:DuckDB CLI failed (exit 1): "
                            "The parallel scanner does not support null_padding"
                        ),
                    },
                ],
                "chunked_archives": [],
                "excluded": [],
            }
        ),
        encoding="utf-8",
    )

    out_json = tmp_path / "out" / "raw_invalid_data_audit.v1.json"
    out_sc = tmp_path / "out" / "schema_catalog_enriched.parquet"
    out_md = tmp_path / "out" / "raw_invalid_inventory.md"

    rc = main(
        [
            "--schema-catalog",
            str(schema_catalog),
            "--silver-root",
            str(silver_root),
            "--audit-json",
            str(audit_json),
            "--wave-catalog",
            str(wave4b_json),
            "--wave-catalog",
            str(wave4e_json),
            "--out-json",
            str(out_json),
            "--out-schema-catalog",
            str(out_sc),
            "--out-md",
            str(out_md),
        ]
    )
    assert rc == 0
    assert out_json.is_file()
    assert out_sc.is_file()
    assert out_md.is_file()

    # Original input schema_catalog was NOT mutated
    orig_df = pd.read_parquet(schema_catalog)
    assert "data_validity_status" not in orig_df.columns

    # Enriched schema_catalog has exact new columns & zero leaks
    assert check_schema_catalog_no_leaks(out_sc) == []
    enr_df = pd.read_parquet(out_sc)
    assert len(enr_df) == len(rows)
    assert "data_validity_status" in enr_df.columns
    assert "invalid_data_reason" in enr_df.columns

    status_by_key = dict(zip(enr_df["r2_key"], enr_df["data_validity_status"]))
    reason_by_key = dict(zip(enr_df["r2_key"], enr_df["invalid_data_reason"]))

    assert status_by_key[mislabel_known_key] == "invalid_mislabeled"
    assert status_by_key[audit_mislabel_key] == "invalid_mislabeled"
    assert status_by_key[maricopa_part0] == "invalid_encrypted_archive"
    assert status_by_key[maricopa_parts_json] == "unverified_rind_or_deferred"
    assert status_by_key[pa_corrupt_pdf] == "invalid_corrupt_or_truncated"
    assert status_by_key[pk00_zip] == "invalid_corrupt_or_truncated"
    assert status_by_key[html_err_key] == "invalid_html_error_page"
    assert status_by_key[empty_geo_key] == "invalid_empty_payload"
    assert status_by_key[empty_csv_key] == "invalid_empty_payload"
    assert status_by_key[bad_crs_key] == "invalid_geometry_or_crs"
    assert "2/3" in reason_by_key[bad_crs_key]
    assert status_by_key[nc_utf16_key] == "recoverable_format_quirk"
    assert status_by_key[ledb_key] == "recoverable_format_quirk"
    assert status_by_key[tar_cvr_key] == "recoverable_format_quirk"
    assert status_by_key[rind_key] == "unverified_rind_or_deferred"
    assert status_by_key[control_key] == "unverified_rind_or_deferred"
    assert status_by_key[valid_silver_key] == "valid"
    assert reason_by_key[valid_silver_key] == ""
    assert status_by_key[valid_parquet_key] == "valid"
    assert reason_by_key[valid_parquet_key] == ""

    # JSON ledger is leak-free and accurate
    ledger = json.loads(out_json.read_text(encoding="utf-8"))
    assert ledger["schema_version"] == SCHEMA_VERSION
    assert_no_private_leaks(ledger, label="test_ledger")
    assert ledger["summary"]["total_raw_objects"] == len(rows)
    assert ledger["summary"]["counts_by_status"]["invalid_mislabeled"] == 2
    assert ledger["summary"]["counts_by_status"]["invalid_encrypted_archive"] == 1
    assert ledger["summary"]["counts_by_status"]["invalid_corrupt_or_truncated"] == 2
    assert ledger["summary"]["counts_by_status"]["invalid_html_error_page"] == 1
    assert ledger["summary"]["counts_by_status"]["invalid_empty_payload"] == 2
    assert ledger["summary"]["counts_by_status"]["invalid_geometry_or_crs"] == 1
    assert ledger["summary"]["counts_by_status"]["recoverable_format_quirk"] == 3
    assert ledger["summary"]["counts_by_status"]["valid"] == 2
    assert ledger["summary"]["geojson_invalid_feature_summary"]["total_invalid_features"] == 2

    # Markdown report is leak-free and contains expected headings
    md_text = out_md.read_text(encoding="utf-8")
    assert_no_private_leaks(md_text, label="test_md")
    assert "# Raw Archive Invalid-Data Audit Inventory" in md_text
    assert "`invalid_encrypted_archive`" in md_text
    assert "`recoverable_format_quirk`" in md_text
    assert bad_crs_key in md_text


def test_rescued_file_in_silver_beats_earlier_wave_error(tmp_path: Path) -> None:
    """A key verified in Silver stays 'valid' even if an earlier wave logged an error."""
    rk = "raw/fetched-tier-bc/tier1_nc/rescued_utf16.txt"
    schema_catalog = tmp_path / "schema_catalog.parquet"
    _write_schema_catalog(schema_catalog, [_make_schema_row(rk, route="tabular")])

    silver_root = tmp_path / "silver" / "v1"
    (silver_root / "tabular").mkdir(parents=True)
    (silver_root / "tabular" / "nc_rescued.parquet.sha256.json").write_text(
        json.dumps({"raw_sha256": {rk: "c" * 64}}),
        encoding="utf-8",
    )

    wave_err = tmp_path / "wave_err_catalog.json"
    wave_err.write_text(
        json.dumps(
            {
                "schema_version": "eavs_silver_archives_catalog.v1",
                "skipped_sample": [{"r2_key": rk, "reason": "parse_err:utf16_failure"}],
            }
        ),
        encoding="utf-8",
    )

    enr_df, ledger = build_raw_invalid_inventory(
        schema_catalog_path=schema_catalog,
        silver_root=silver_root,
        wave_catalog_paths=[wave_err],
    )
    assert enr_df.loc[0, "data_validity_status"] == "valid"
    assert enr_df.loc[0, "invalid_data_reason"] == ""
    assert ledger["summary"]["invalid_total_count"] == 0
    assert_no_private_leaks(render_markdown_report(ledger), label="rescued_md")


def test_cli_help_smoke() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "r2_silver_intake.cli.build_raw_invalid_inventory", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for flag in (
        "--schema-catalog",
        "--silver-root",
        "--silver-private-root",
        "--audit-json",
        "--wave-catalog",
        "--out-json",
        "--out-schema-catalog",
        "--out-md",
    ):
        assert flag in proc.stdout
