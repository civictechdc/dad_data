"""Unit tests for W5-H1 Enclave Promoter, Pre-Normalized Ring-0 Indexer, and Publisher."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2ObjectInfo,
    StreamVerificationResult,
    assert_no_private_leaks,
    verify_etag_and_size,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
    _has_valid_promoted_enclave_sha256,
    audit_silver_directory,
)
from r2_silver_intake.cli.promote_h1_ring0 import (
    H1_NEEDS_REPARSE_SCHEMA_VERSION,
    H1_REPORT_SCHEMA_VERSION,
    PRE_NORMALIZED_SCHEMA_VERSION,
    index_pre_normalized_parquets,
    promote_enclave,
)
from r2_silver_intake.cli.promote_h1_ring0 import main as promote_main
from r2_silver_intake.cli.publish_silver_release import (
    CLUSTER_INDEX_ADAPTER_ID,
    CLUSTER_INDEX_PARSER_VERSION,
    _extract_receipt_lineage_from_dict,
    assert_catalog_provenance_complete,
    compute_catalog_provenance_coverage,
    publish_silver_private_enclave,
    publish_silver_release,
    rebuild_cluster_indexes,
)
from r2_silver_intake.cli.publish_silver_release import build_parser as publish_build_parser
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE


class _MockR2Client:
    """Offline mock R2Client recording download/upload/delete operations."""

    def __init__(self, bucket: str = DEFAULT_RAW_BUCKET) -> None:
        self.bucket = bucket
        self.account_id = "174055408ff1560e60601c4d12c561c4"
        self.objects: dict[str, bytes] = {}
        self.downloaded: list[str] = []
        self.uploaded: list[str] = []
        self.deleted: list[str] = []

    def put_raw(self, key: str, raw: bytes) -> tuple[str, str, int]:
        self.objects[key] = raw
        return hashlib.sha256(raw).hexdigest(), hashlib.md5(raw).hexdigest(), len(raw)

    def list_objects(self, prefix: str | None = None) -> list[R2ObjectInfo]:
        return [
            R2ObjectInfo(key=k, size=len(v), etag=hashlib.md5(v).hexdigest())
            for k, v in sorted(self.objects.items())
            if prefix is None or k.startswith(prefix)
        ]

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        raw = src_path.read_bytes()
        self.objects[key] = raw
        self.uploaded.append(key)
        return hashlib.sha256(raw).hexdigest(), hashlib.md5(raw).hexdigest(), len(raw)

    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None:
        self.objects[key] = data
        self.uploaded.append(key)

    def put_json(self, key: str, payload: Any) -> bytes:
        assert_no_private_leaks(payload, label=key)
        raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self.objects[key] = raw
        self.uploaded.append(key)
        return raw

    def stream_verify_object(
        self,
        key: str,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
        capture_max_bytes: int = 0,
    ) -> StreamVerificationResult:
        raw = self.objects[key]
        sha = hashlib.sha256(raw).hexdigest()
        md5 = hashlib.md5(raw).hexdigest()
        verify_etag_and_size(
            key=key,
            expected_size=expected_size,
            actual_size=len(raw),
            expected_etag=expected_etag,
            actual_md5=md5,
        )
        return StreamVerificationResult(
            key=key,
            size=len(raw),
            sha256=sha,
            md5=md5,
            etag=md5,
            body=raw if capture_max_bytes > 0 and len(raw) <= capture_max_bytes else None,
        )

    def download_to_file(
        self,
        key: str,
        dest_path: Path,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
    ) -> StreamVerificationResult:
        if key not in self.objects:
            raise FileNotFoundError(f"Mock R2 object not found: {key}")
        self.downloaded.append(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.objects[key])
        return self.stream_verify_object(
            key, expected_size=expected_size, expected_etag=expected_etag
        )

    def delete_object(self, key: str) -> None:
        self.objects.pop(key, None)
        self.deleted.append(key)


def _df_to_parquet_bytes(df: pd.DataFrame) -> bytes:
    sink = pa.BufferOutputStream()
    table = pa.Table.from_pandas(df, preserve_index=False)
    pq.write_table(table, sink, compression="zstd")
    return sink.getvalue().to_pybytes()


def _stage_enclave_object(
    client: _MockR2Client,
    *,
    family: str,
    filename: str,
    df: pd.DataFrame,
    raw_r2_keys: list[str],
    source_group: str = "test_group",
    extra_meta: dict[str, Any] | None = None,
    receipt_corrupt: bool = False,
    catalog_sha_override: str | None = None,
) -> dict[str, Any]:
    silver_r2_key = f"silver_private/v1/{family}/{filename}"
    receipt_r2_key = f"{silver_r2_key}.sha256.json"
    raw_pq = _df_to_parquet_bytes(df)
    sha, md5, sz = client.put_raw(silver_r2_key, raw_pq)
    if receipt_corrupt:
        client.put_raw(receipt_r2_key, b"{not valid json")
    else:
        em = {
            "source_group": source_group,
            "enclave_classification": ENCLAVE_CLASSIFICATION,
            "silver_prefix": "silver_private/v1",
        }
        if extra_meta:
            em.update(extra_meta)
        rec = {
            "receipt_version": "silver_receipt.v2",
            "visibility": "private",
            "enclave_classification": ENCLAVE_CLASSIFICATION,
            "silver_prefix": "silver_private/v1",
            "silver_r2_key": silver_r2_key,
            "artifact": filename,
            "bytes": sz,
            "size_bytes": sz,
            "sha256": sha,
            "parquet_sha256": sha,
            "md5": md5,
            "rows": len(df),
            "row_count": len(df),
            "col_count": len(df.columns),
            "adapter_id": f"private_{family}",
            "parser_version": "enclave@1.0.0",
            "raw_sha256": {rk: "a" * 64 for rk in raw_r2_keys},
            "raw_input_sha256": {rk: "a" * 64 for rk in raw_r2_keys},
            "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{rk}" for rk in raw_r2_keys],
            "extra_meta": em,
        }
        client.put_raw(
            receipt_r2_key,
            (json.dumps(rec, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": receipt_r2_key,
        "adapter_id": f"private_{family}",
        "parser_version": "enclave@1.0.0",
        "raw_r2_key_count": len(raw_r2_keys),
        "raw_r2_keys": raw_r2_keys,
        "raw_r2_keys_truncated": False,
        "parquet_bytes": sz,
        "parquet_sha256": catalog_sha_override or sha,
        "parquet_md5": md5,
        "row_count": len(df),
        "col_count": len(df.columns),
    }


def _write_schema_catalog(path: Path, rows: list[dict[str, Any]]) -> Path:
    base_cols = {
        "r2_key": "",
        "sha256": "",
        "source_group": "test_group",
        "source_slug": "test_slug",
        "license_class": "public_domain_state",
        "stored_bytes": 100,
        "raw_bytes": 100,
        "declared_ext": ".csv",
        "detected_format": "csv",
        "route": "tabular",
        "columns_json": "[]",
    }
    norm_rows = [{**base_cols, **r} for r in rows]
    pd.DataFrame(norm_rows).to_parquet(path, index=False)
    return path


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

    # 6. Clean WA SAO BARS Schedule 01 (restricted license in schema_catalog, zero PII) -> PROMOTE!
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
            {"r2_key": wa_sao_rk, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": socrata_ok_rk, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {
                "r2_key": arcgis_rk,
                "license_class": PRIVATE_RESTRICTED_LICENSE,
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
                "license_class": PRIVATE_RESTRICTED_LICENSE,
            },
            {
                "r2_key": "raw/media_nyt_precinct/tx.csv",
                "license_class": PRIVATE_RESTRICTED_LICENSE,
            },
            {"r2_key": "raw/rdh_list/ga.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": "raw/rdh_list/fl.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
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


def test_index_pre_normalized_local_reuse_pii_and_k11_disclosure_gates(tmp_path: Path) -> None:
    """Verify local corpora reuse, hard-block path rejection, PII blocking, and k>=11 gates."""
    client = _MockR2Client()
    corpora_root = tmp_path / "corpora"

    # 1. Local pre-normalized clean Parquet under corpora_root/eavs_big_harvests/ -> reused offline!
    local_rk = "companions-cache/eavs_big_harvests/w5/eavs_2024_clean_summary.parquet"
    local_pq = corpora_root / "eavs_big_harvests" / "w5" / "eavs_2024_clean_summary.parquet"
    local_pq.parent.mkdir(parents=True, exist_ok=True)
    local_df = pd.DataFrame({"county": ["Wake", "Durham"], "turnout_count": [500, 350]})
    local_pq.write_bytes(_df_to_parquet_bytes(local_df))
    local_sha = hashlib.sha256(local_pq.read_bytes()).hexdigest()
    local_sz = local_pq.stat().st_size
    Path(str(local_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "artifact": local_pq.name,
                "source_urls": ["https://eac.gov/eavs/2024.csv"],
                "raw_sha256": {"raw/core-and-tier-a/eavs_2024.csv": "1" * 64},
                "adapter_id": "eavs_companion",
                "parser_version": "eavs@2.0.0",
                "entity_grain": "voter_aggregate",
            }
        ),
        encoding="utf-8",
    )

    # 2. Hard-blocked non-aggregate NY Socrata filers -> excluded without download.
    ny_filers_rk = "companions-cache/eavs_big_harvests/w5/ny_socrata_filers_1974_2026.parquet"

    # 3. Hard-blocked voter_roll aggregate exception WITH k>=11 & zero PII -> ADMITTED via lineage!
    nc_ok_rk = (
        "companions-cache/eavs_big_harvests/w5/nc_voter_roll_county_demo_agg_public_k11.parquet"
    )
    nc_ok_bytes = _df_to_parquet_bytes(
        pd.DataFrame(
            {
                "county": ["Wake", "Mecklenburg", "Durham"],
                "year": [2024, 2024, 2024],
                "voter_count": [15, 0, 11],
                "share_rate": [0.04, 0.0, 0.02],
            }
        )
    )
    nc_ok_sha, _, nc_ok_sz = client.put_raw(nc_ok_rk, nc_ok_bytes)

    # 3b. Clean companions-cache Parquet with NO sibling receipt AND NO lineage -> FAIL CLOSED!
    undoc_rk = "companions-cache/eavs_big_harvests/w5/undocumented_orphan.parquet"
    undoc_bytes = _df_to_parquet_bytes(pd.DataFrame({"county": ["Wake"], "votes": [90]}))
    undoc_sha, _, undoc_sz = client.put_raw(undoc_rk, undoc_bytes)

    # 4. Hard-blocked cure aggregate exception WITH small cell (count=4 < 11) -> EXCLUDED!
    nv_small_rk = (
        "companions-cache/eavs_big_harvests/w5/nv_washoe_daily_mail_cure_agg_public_k11.parquet"
    )
    nv_small_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"cure_date": ["2024-11-01", "2024-11-02"], "cured_ballots": [18, 4]})
    )
    nv_small_sha, _, nv_small_sz = client.put_raw(nv_small_rk, nv_small_bytes)

    # 5. Aggregate exception with PII column (first_name) -> EXCLUDED!
    nc_pii_rk = "companions-cache/eavs_big_harvests/w5/nc_voter_roll_bad_agg.parquet"
    nc_pii_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"county": ["Wake"], "first_name": ["Jane"], "voter_count": [25]})
    )
    nc_pii_sha, _, nc_pii_sz = client.put_raw(nc_pii_rk, nc_pii_bytes)

    # 6. sentinel_voter_churn_k11 with small cell (7 < 11) -> EXCLUDED; clean churn -> ADMITTED!
    churn_bad_rk = "companions-cache/eavs_big_harvests/w5/sentinel_voter_churn_k11.parquet"
    churn_bad_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"county": ["King"], "year": [2024], "churn_count": [7]})
    )
    churn_bad_sha, _, churn_bad_sz = client.put_raw(churn_bad_rk, churn_bad_bytes)

    # 7. Clean non-k11 raw/fetched-tier-bc Parquet -> ADMITTED!
    raw_ok_rk = "raw/fetched-tier-bc/tx/county_turnout_2024.parquet"
    raw_ok_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"county": ["Travis", "Bexar"], "ballots_cast": [5, 100]})
    )
    raw_ok_sha, _, raw_ok_sz = client.put_raw(raw_ok_rk, raw_ok_bytes)

    # 8. Clean path with SSN value in string column -> EXCLUDED!
    ssn_ok_rk = "raw/fetched-tier-bc/tx/notes_table.parquet"
    ssn_ok_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"county": ["Travis"], "note": ["id 999-88-7777"]})
    )
    ssn_ok_sha, _, ssn_ok_sz = client.put_raw(ssn_ok_rk, ssn_ok_bytes)

    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": local_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": local_sz,
                "sha256": local_sha,
            },
            {
                "r2_key": ny_filers_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": 5000,
                "sha256": "9" * 64,
            },
            {
                "r2_key": nc_ok_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "source_slug": "nc_demo_agg",
                "license_class": "public_domain_state",
                "source_trust": "official_or_primary",
                "stored_bytes": nc_ok_sz,
                "sha256": nc_ok_sha,
            },
            {
                "r2_key": undoc_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": undoc_sz,
                "sha256": undoc_sha,
            },
            {
                "r2_key": nv_small_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": nv_small_sz,
                "sha256": nv_small_sha,
            },
            {
                "r2_key": nc_pii_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": nc_pii_sz,
                "sha256": nc_pii_sha,
            },
            {
                "r2_key": churn_bad_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": churn_bad_sz,
                "sha256": churn_bad_sha,
            },
            {
                "r2_key": raw_ok_rk,
                "route": "skip_already_parquet",
                "source_group": "tx",
                "stored_bytes": raw_ok_sz,
                "sha256": raw_ok_sha,
            },
            {
                "r2_key": ssn_ok_rk,
                "route": "skip_already_parquet",
                "source_group": "tx",
                "stored_bytes": ssn_ok_sz,
                "sha256": ssn_ok_sha,
            },
            # Non-matching route must be ignored.
            {"r2_key": "raw/other/file.csv", "route": "tabular", "source_group": "other"},
        ],
    )

    lineage_path = tmp_path / "parquet_to_raw_lineage.v1.json"
    lineage_path.write_text(
        json.dumps(
            {
                "schema_version": "parquet_to_raw_lineage.v1",
                "datasets": {
                    "eavs_big_harvests:w5/nc_voter_roll_county_demo_agg_public_k11.parquet": {
                        "trace_status": "traced_complete",
                        "raw_sources": [
                            {
                                "r2_key": "raw/fetched-tier-bc/nc_sbe/ncvoter_statewide.zip",
                                "sha256": "7" * 64,
                                "url": "https://s3.amazonaws.com/dl.ncsbe.gov/data/ncvoter.zip",
                            }
                        ],
                        "source_urls": ["https://s3.amazonaws.com/dl.ncsbe.gov/data/ncvoter.zip"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    out_json = tmp_path / "pre_normalized_parquets.v1.json"
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=out_json,
        corpora_root=corpora_root,
        lineage_json_path=lineage_path,
        client=client,
        workers=2,
    )

    assert res["schema_version"] == PRE_NORMALIZED_SCHEMA_VERSION
    assert_no_private_leaks(res, label=out_json.name)
    assert not _contains_silver_private(res)

    # Local file and hard-blocked NY filers were NEVER downloaded from R2!
    assert local_rk not in client.downloaded
    assert ny_filers_rk not in client.downloaded

    admitted_by_key = {e["r2_key"]: e for e in res["admitted"]}
    assert sorted(admitted_by_key.keys()) == sorted([local_rk, nc_ok_rk, raw_ok_rk])
    # Sibling receipt provenance on local companions-cache Parquet:
    assert admitted_by_key[local_rk]["receipt_r2_key"] == f"{local_rk}.sha256.json"
    assert admitted_by_key[local_rk]["adapter_id"] == "eavs_companion"
    assert admitted_by_key[local_rk]["parser_version"] == "eavs@2.0.0"
    assert admitted_by_key[local_rk]["source_urls"] == ["https://eac.gov/eavs/2024.csv"]
    assert admitted_by_key[local_rk]["raw_input_sha256_count"] == 1
    # Lineage-joined k>=11 aggregate provenance:
    assert admitted_by_key[nc_ok_rk]["disclosure_k_min_verified"] == 11
    assert admitted_by_key[nc_ok_rk]["trace_status"] == "traced_complete"
    assert admitted_by_key[nc_ok_rk]["lineage_dataset_key"].endswith(
        "nc_voter_roll_county_demo_agg_public_k11.parquet"
    )
    assert admitted_by_key[nc_ok_rk]["raw_r2_keys"] == [
        "raw/fetched-tier-bc/nc_sbe/ncvoter_statewide.zip"
    ]
    assert admitted_by_key[nc_ok_rk]["adapter_id"] == "pre_normalized_parquet"
    assert admitted_by_key[nc_ok_rk]["parser_version"] == "pre_normalized.v1"
    # Self-provenance on raw/fetched-tier-bc/*.parquet:
    assert admitted_by_key[raw_ok_rk]["adapter_id"] == "raw_parquet_passthru"
    assert admitted_by_key[raw_ok_rk]["parser_version"] == "raw_parquet.v1"
    assert admitted_by_key[raw_ok_rk]["trace_status"] == "raw_parquet_self"
    assert admitted_by_key[raw_ok_rk]["raw_r2_keys"] == [raw_ok_rk]
    assert admitted_by_key[raw_ok_rk]["source_urls"] == [f"r2://{DEFAULT_RAW_BUCKET}/{raw_ok_rk}"]

    assert res["summary"]["admitted_count"] == 3
    assert res["summary"]["admitted_rows"] == 7

    excl_by_key = {e["r2_key"]: e["reason"] for e in res["excluded"]}
    assert excl_by_key[ny_filers_rk] == "hard_block_path_individual_grain"
    assert excl_by_key[nv_small_rk] == "small_cell_disclosure_below_k11"
    assert excl_by_key[nc_pii_rk] == "individual_pii_detected"
    assert excl_by_key[churn_bad_rk] == "small_cell_disclosure_below_k11"
    assert excl_by_key[ssn_ok_rk] == "individual_pii_detected"
    assert excl_by_key[undoc_rk] == "missing_documented_provenance"


def test_publish_silver_release_pre_normalized_index_dry_run_merge_live_and_guards(
    tmp_path: Path,
) -> None:
    """Verify --pre-normalized-index dry-run, merge-live carry-forward, leak & 1:1 guards."""
    parser = publish_build_parser()
    parsed = parser.parse_args(
        [
            "--silver-root",
            str(tmp_path / "silver"),
            "--schema-catalog",
            str(tmp_path / "sc.parquet"),
            "--out-catalog",
            str(tmp_path / "out.json"),
            "--pre-normalized-index",
            str(tmp_path / "pre_norm.json"),
        ]
    )
    assert parsed.pre_normalized_index == tmp_path / "pre_norm.json"

    # Stage a clean Ring-0 tabular Parquet + receipt (with valid promoted_from_enclave_sha256!).
    silver_v1 = tmp_path / "silver_v1"
    tab_dir = silver_v1 / "tabular"
    tab_dir.mkdir(parents=True, exist_ok=True)
    rk_raw = "raw/fetched-tier-bc/5g_browser/wa_sao.csv"
    pq_path = tab_dir / "tab_wa_sao.parquet"
    df = pd.DataFrame(
        {"county": ["King", "Pierce"], "amount": [100, 200], "source_r2_key": [rk_raw] * 2}
    )
    df.to_parquet(pq_path, index=False, compression="zstd")
    raw_bytes = pq_path.read_bytes()
    pq_sha = hashlib.sha256(raw_bytes).hexdigest()
    pq_md5 = hashlib.md5(raw_bytes).hexdigest()
    rec = {
        "receipt_version": "silver_receipt.v2",
        "visibility": "public",
        "artifact": pq_path.name,
        "silver_r2_key": f"silver/v1/tabular/{pq_path.name}",
        "adapter_id": "h1_promoted_tabular",
        "parser_version": "w5_h1_promoter@1.0.0",
        "promoted_from_enclave_sha256": pq_sha,
        "bytes": len(raw_bytes),
        "size_bytes": len(raw_bytes),
        "sha256": pq_sha,
        "parquet_sha256": pq_sha,
        "md5": pq_md5,
        "rows": len(df),
        "row_count": len(df),
        "col_count": len(df.columns),
        "raw_sha256": {rk_raw: "a" * 64},
        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{rk_raw}"],
        "extra_meta": {"source_group": "wa_sao", "promoted_from_enclave_sha256": pq_sha},
    }
    Path(str(pq_path) + ".sha256.json").write_text(
        json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": rk_raw, "license_class": PRIVATE_RESTRICTED_LICENSE, "route": "tabular"},
            {
                "r2_key": "companions-cache/eavs_big_harvests/w5/eavs_2024_clean.parquet",
                "license_class": "public_domain_federal",
                "route": "skip_already_parquet",
            },
        ],
    )

    pre_norm_doc = {
        "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
        "generated_at_utc": "2026-12-26T00:00:00Z",
        "bucket": DEFAULT_RAW_BUCKET,
        "summary": {
            "admitted_count": 2,
            "admitted_rows": 350,
            "admitted_bytes": 12000,
            "excluded_count": 1,
            "excluded_by_reason": {"hard_block_path_individual_grain": 1},
        },
        "admitted": [
            {
                "r2_key": "companions-cache/eavs_big_harvests/w5/eavs_2024_clean.parquet",
                "receipt_r2_key": (
                    "companions-cache/eavs_big_harvests/w5/eavs_2024_clean.parquet.sha256.json"
                ),
                "source_group": "w5",
                "adapter_id": "pre_normalized_parquet",
                "parser_version": "pre_normalized.v1",
                "source_urls": ["https://eac.gov/eavs/2024.csv"],
                "raw_r2_keys": ["raw/core-and-tier-a/eavs_2024.csv"],
                "raw_input_sha256_count": 1,
                "trace_status": "receipt_documented",
                "row_count": 250,
                "col_count": 4,
                "columns": ["county", "votes", "year", "state"],
                "parquet_bytes": 8000,
                "parquet_sha256": "c" * 64,
                "parquet_md5": "c" * 32,
            },
            {
                "r2_key": "raw/fetched-tier-bc/tx/county_turnout.parquet",
                "source_group": "tx",
                "adapter_id": "raw_parquet_passthru",
                "parser_version": "raw_parquet.v1",
                "source_urls": [
                    f"r2://{DEFAULT_RAW_BUCKET}/raw/fetched-tier-bc/tx/county_turnout.parquet"
                ],
                "raw_r2_keys": ["raw/fetched-tier-bc/tx/county_turnout.parquet"],
                "raw_input_sha256_count": 1,
                "trace_status": "raw_parquet_self",
                "row_count": 100,
                "col_count": 2,
                "columns": ["county", "ballots_cast"],
                "parquet_bytes": 4000,
                "parquet_sha256": "d" * 64,
                "parquet_md5": "d" * 32,
            },
        ],
        "excluded": [
            {
                "r2_key": (
                    "companions-cache/eavs_big_harvests/w5/ny_socrata_filers_1974_2026.parquet"
                ),
                "reason": "hard_block_path_individual_grain",
            }
        ],
    }
    pre_norm_path = tmp_path / "pre_normalized_parquets.v1.json"
    pre_norm_path.write_text(json.dumps(pre_norm_doc, indent=2) + "\n", encoding="utf-8")

    client = _MockR2Client()
    out_cat_dry = tmp_path / "silver_catalog_dry.v1.json"
    dry_res = publish_silver_release(
        silver_v1_root=silver_v1,
        schema_catalog_path=sc_path,
        out_catalog_path=out_cat_dry,
        client=client,
        pre_normalized_index_path=pre_norm_path,
        dry_run=True,
        auto_rebuild_indexes=False,
        run_odcs_gate=False,
    )
    assert dry_res["dry_run"] is True
    assert dry_res["summary"]["total_silver_parquets"] == 1
    assert dry_res["summary"]["total_silver_rows"] == 2
    assert dry_res["summary"]["pre_normalized_parquet_count"] == 2
    assert dry_res["summary"]["pre_normalized_row_count"] == 350
    assert dry_res["summary"]["pre_normalized_bytes"] == 12000
    dry_cat = json.loads(out_cat_dry.read_text(encoding="utf-8"))
    assert len(dry_cat["pre_normalized_parquets"]["entries"]) == 2
    assert dry_cat["pre_normalized_parquets"]["summary"]["excluded_count"] == 1

    # Negative controls: wrong schema_version, private path leak, and silver/v1/ key inside index.
    bad_ver_path = tmp_path / "bad_ver.json"
    bad_ver_path.write_text(
        json.dumps({**pre_norm_doc, "schema_version": "wrong.v99"}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="schema_version"):
        publish_silver_release(
            silver_v1_root=silver_v1,
            schema_catalog_path=sc_path,
            out_catalog_path=out_cat_dry,
            client=client,
            pre_normalized_index_path=bad_ver_path,
            dry_run=True,
            auto_rebuild_indexes=False,
            run_odcs_gate=False,
        )

    leak_path = tmp_path / "leak_pre.json"
    leak_val = "/" + "Users" + "/alice/secret.parquet"
    leak_doc = json.loads(json.dumps(pre_norm_doc))
    leak_doc["admitted"][0]["source_group"] = leak_val
    leak_path.write_text(json.dumps(leak_doc), encoding="utf-8")
    with pytest.raises(ValueError, match="Private path or secret leak"):
        publish_silver_release(
            silver_v1_root=silver_v1,
            schema_catalog_path=sc_path,
            out_catalog_path=out_cat_dry,
            client=client,
            pre_normalized_index_path=leak_path,
            dry_run=True,
            auto_rebuild_indexes=False,
            run_odcs_gate=False,
        )

    bad_prefix_path = tmp_path / "bad_prefix.json"
    bad_prefix_doc = json.loads(json.dumps(pre_norm_doc))
    bad_prefix_doc["admitted"][0]["r2_key"] = "silver/v1/tabular/oops.parquet"
    bad_prefix_path.write_text(json.dumps(bad_prefix_doc), encoding="utf-8")
    with pytest.raises(ValueError, match="must stay outside silver/v1/"):
        publish_silver_release(
            silver_v1_root=silver_v1,
            schema_catalog_path=sc_path,
            out_catalog_path=out_cat_dry,
            client=client,
            pre_normalized_index_path=bad_prefix_path,
            dry_run=True,
            auto_rebuild_indexes=False,
            run_odcs_gate=False,
        )

    # Live publish 1 with pre_normalized_index_path -> uploads ONLY silver/v1/ + manifests,
    # keeping companions-cache/ and raw/ completely out of silver/v1/ upload & orphan sets!
    out_cat_live1 = tmp_path / "silver_catalog_live1.v1.json"
    live1 = publish_silver_release(
        silver_v1_root=silver_v1,
        schema_catalog_path=sc_path,
        out_catalog_path=out_cat_live1,
        client=client,
        pre_normalized_index_path=pre_norm_path,
        dry_run=False,
        auto_rebuild_indexes=False,
        run_odcs_gate=False,
        prune_orphans=True,
    )
    assert live1["summary"]["pre_normalized_parquet_count"] == 2
    assert not any(k.startswith(("companions-cache/", "raw/")) for k in client.uploaded)
    assert not any(k.startswith(("companions-cache/", "raw/")) for k in client.deleted)

    # Live publish 2 with merge_live=True and pre_normalized_index_path=None -> carries forward!
    out_cat_live2 = tmp_path / "silver_catalog_live2.v1.json"
    live2 = publish_silver_release(
        silver_v1_root=silver_v1,
        schema_catalog_path=sc_path,
        out_catalog_path=out_cat_live2,
        client=client,
        pre_normalized_index_path=None,
        merge_live=True,
        prune_orphans=True,
        dry_run=False,
        auto_rebuild_indexes=False,
        run_odcs_gate=False,
    )
    assert live2["summary"]["pre_normalized_parquet_count"] == 2
    assert live2["summary"]["pre_normalized_row_count"] == 350
    live2_cat = json.loads(out_cat_live2.read_text(encoding="utf-8"))
    assert len(live2_cat["pre_normalized_parquets"]["entries"]) == 2
    assert live2_cat["summary"]["total_silver_parquets"] == 1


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
            {"r2_key": rk, "license_class": PRIVATE_RESTRICTED_LICENSE, "route": "tabular"},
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


def test_index_pre_normalized_stale_local_fallback_clean_k11_and_oversized_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify stale local file falls back to R2, clean churn k>=11 passes, oversized k11 blocks."""
    import r2_silver_intake.cli.promote_h1_ring0 as prom_mod

    client = _MockR2Client()
    corpora_root = tmp_path / "corpora"

    # 1. Stale local file (wrong size/sha) -> must fall back to R2 instead of reusing stale bytes!
    stale_rk = "companions-cache/eavs_big_harvests/w5/stale_local.parquet"
    stale_local = corpora_root / "eavs_big_harvests" / "w5" / "stale_local.parquet"
    stale_local.parent.mkdir(parents=True, exist_ok=True)
    stale_local.write_bytes(b"corrupt stale bytes")
    fresh_bytes = _df_to_parquet_bytes(pd.DataFrame({"county": ["Wake"], "votes": [250]}))
    fresh_sha, _, fresh_sz = client.put_raw(stale_rk, fresh_bytes)
    client.put_raw(
        f"{stale_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "stale_local.parquet",
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/nc/stale_local.csv"],
                "raw_sha256": {"raw/nc/stale_local.csv": "1" * 64},
            }
        ).encode("utf-8"),
    )

    # 2. Clean sentinel_voter_churn_k11 with all counts >= 11 (and 0 / None) -> ADMITTED!
    churn_ok_rk = "companions-cache/eavs_big_harvests/w5/sentinel_voter_churn_k11.parquet"
    churn_ok_bytes = _df_to_parquet_bytes(
        pd.DataFrame(
            {
                "county": ["King", "Pierce", "Spokane"],
                "year": [2024, 2024, 2024],
                "churn_count": [14, 0, None],
                "churn_rate": [0.03, 0.0, None],
            }
        )
    )
    churn_ok_sha, _, churn_ok_sz = client.put_raw(churn_ok_rk, churn_ok_bytes)
    client.put_raw(
        f"{churn_ok_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "sentinel_voter_churn_k11.parquet",
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/voter_churn_src.csv"],
                "raw_sha256": {"raw/wa/voter_churn_src.csv": "2" * 64},
            }
        ).encode("utf-8"),
    )

    # 3. Unlisted companions-cache live Parquet discovered when include_companions_cache_live=True.
    live_extra_rk = "companions-cache/extra/unlisted_clean.parquet"
    client.put_raw(
        live_extra_rk, _df_to_parquet_bytes(pd.DataFrame({"state": ["WA"], "total": [50]}))
    )
    client.put_raw(
        f"{live_extra_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "unlisted_clean.parquet",
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/unlisted_src.csv"],
                "raw_sha256": {"raw/wa/unlisted_src.csv": "3" * 64},
            }
        ).encode("utf-8"),
    )

    sc_path = _write_schema_catalog(
        tmp_path / "sc.parquet",
        [
            {
                "r2_key": stale_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": fresh_sz,
                "sha256": fresh_sha,
            },
            {
                "r2_key": churn_ok_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": churn_ok_sz,
                "sha256": churn_ok_sha,
            },
        ],
    )

    out_json = tmp_path / "pre_norm_live.json"
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=out_json,
        corpora_root=corpora_root,
        client=client,
        include_companions_cache_live=True,
        workers=1,
    )
    assert stale_rk in client.downloaded
    admitted_keys = {e["r2_key"] for e in res["admitted"]}
    assert admitted_keys == {stale_rk, churn_ok_rk, live_extra_rk}
    churn_entry = next(e for e in res["admitted"] if e["r2_key"] == churn_ok_rk)
    assert churn_entry["disclosure_k_min_verified"] == 11

    # 4. Oversized k11 file fails closed rather than skipping disclosure verification.
    monkeypatch.setattr(prom_mod, "DEFAULT_K11_MAX_SCAN_BYTES", 10)
    out_over = tmp_path / "pre_norm_over.json"
    res_over = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=out_over,
        corpora_root=corpora_root,
        client=client,
        workers=1,
    )
    excl_over = {e["r2_key"]: e["reason"] for e in res_over["excluded"]}
    assert excl_over[churn_ok_rk] == "k11_disclosure_unverifiable_oversized"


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


def test_publish_merge_live_receipt_hydration_cluster_index_and_provenance_gate(
    tmp_path: Path,
) -> None:
    """Verify live-receipt hydration (public/private), cluster index receipts & fail-closed gate."""
    client = _MockR2Client()

    # 1. Seed a legacy live public artifact whose live_catalog entry has null provenance fields,
    #    plus a second already-hydrated artifact that must NOT trigger an R2 receipt fetch.
    legacy_key = "silver/v1/tabular/legacy_grp__sig1.parquet"
    legacy_bytes = _df_to_parquet_bytes(pd.DataFrame({"county": ["Ada"], "votes": [10]}))
    leg_sha, leg_md5, leg_sz = client.put_raw(legacy_key, legacy_bytes)
    legacy_rec = {
        "artifact": "legacy_grp__sig1.parquet",
        "sha256": leg_sha,
        "parquet_sha256": leg_sha,
        "md5": leg_md5,
        "bytes": leg_sz,
        "rows": 1,
        "raw_sha256": {"raw/id/legacy.csv": "1" * 64},
        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/legacy.csv"],
        "extra_meta": {"extractor": "legacy_csv_parser", "source_trust": "official_or_primary"},
    }
    client.put_raw(f"{legacy_key}.sha256.json", json.dumps(legacy_rec).encode("utf-8"))

    ready_key = "silver/v1/tabular/ready_grp__sig1.parquet"
    ready_bytes = _df_to_parquet_bytes(pd.DataFrame({"county": ["Boise"], "votes": [20]}))
    rdy_sha, rdy_md5, rdy_sz = client.put_raw(ready_key, ready_bytes)

    live_catalog = {
        "schema_version": "eavs_silver_catalog.v1",
        "bucket": DEFAULT_RAW_BUCKET,
        "families": {
            "tabular": {
                "artifacts": [
                    {
                        "silver_r2_key": legacy_key,
                        "receipt_r2_key": f"{legacy_key}.sha256.json",
                        "adapter_id": None,
                        "parser_version": None,
                        "raw_r2_keys": None,
                        "parquet_bytes": leg_sz,
                        "parquet_sha256": leg_sha,
                        "parquet_md5": leg_md5,
                        "row_count": 1,
                        "col_count": 2,
                    },
                    {
                        "silver_r2_key": ready_key,
                        "receipt_r2_key": f"{ready_key}.sha256.json",
                        "adapter_id": "tabular_adapter",
                        "parser_version": "tabular@2.0.0",
                        "raw_r2_keys": ["raw/id/ready.csv"],
                        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/ready.csv"],
                        "parquet_bytes": rdy_sz,
                        "parquet_sha256": rdy_sha,
                        "parquet_md5": rdy_md5,
                        "row_count": 1,
                        "col_count": 2,
                    },
                ]
            }
        },
        "derived_families": {},
    }
    client.put_raw("manifests/silver_catalog.v1.json", json.dumps(live_catalog).encode("utf-8"))

    # Stage a new tabular Parquet and publish with merge_live=True + auto_rebuild_indexes=True.
    stage = tmp_path / "stage_pub"
    tab_dir = stage / "tabular"
    tab_dir.mkdir(parents=True, exist_ok=True)
    new_pq = tab_dir / "new_grp__sig1.parquet"
    new_df = pd.DataFrame(
        {"county": ["Canyon"], "votes": [30], "source_r2_key": ["raw/id/new.csv"]}
    )
    new_df.to_parquet(new_pq, index=False, compression="zstd")
    new_b = new_pq.read_bytes()
    new_sha = hashlib.sha256(new_b).hexdigest()
    new_md5 = hashlib.md5(new_b).hexdigest()
    Path(str(new_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "artifact": new_pq.name,
                "silver_r2_key": f"silver/v1/tabular/{new_pq.name}",
                "adapter_id": "tabular_adapter",
                "parser_version": "tabular@2.0.0",
                "entity_grain": "voter_aggregate",
                "sha256": new_sha,
                "parquet_sha256": new_sha,
                "md5": new_md5,
                "bytes": len(new_b),
                "rows": 1,
                "raw_sha256": {"raw/id/new.csv": "2" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/new.csv"],
                "extra_meta": {"source_group": "new_grp", "header_sig": "sig1"},
            }
        ),
        encoding="utf-8",
    )

    sc_path = _write_schema_catalog(
        tmp_path / "sc.parquet",
        [{"r2_key": "raw/id/new.csv", "route": "tabular"}],
    )

    # Track stream_verify_object calls to confirm ready_key receipt is NOT fetched.
    streamed_keys: list[str] = []
    orig_stream = client.stream_verify_object

    def _spy_stream(key: str, **kw: Any) -> StreamVerificationResult:
        streamed_keys.append(key)
        return orig_stream(key, **kw)

    client.stream_verify_object = _spy_stream  # type: ignore[method-assign]

    out_cat = tmp_path / "pub_cat.json"
    res = publish_silver_release(
        silver_v1_root=stage,
        schema_catalog_path=sc_path,
        out_catalog_path=out_cat,
        client=client,
        merge_live=True,
        auto_rebuild_indexes=True,
        run_odcs_gate=False,
    )
    assert f"{legacy_key}.sha256.json" in streamed_keys
    assert f"{ready_key}.sha256.json" not in streamed_keys

    cat_doc = json.loads(out_cat.read_text(encoding="utf-8"))
    assert res["summary"]["provenance_coverage"]["coverage_pct"] == 100.0
    assert res["summary"]["provenance_coverage"]["undocumented_tables"] == 0
    arts_by_key = {a["silver_r2_key"]: a for a in cat_doc["families"]["tabular"]["artifacts"]}
    assert arts_by_key[legacy_key]["adapter_id"] == "legacy_csv_parser"
    assert arts_by_key[legacy_key]["parser_version"] == "legacy_receipt_v1"
    assert arts_by_key[legacy_key]["raw_r2_keys"] == ["raw/id/legacy.csv"]
    assert arts_by_key[legacy_key]["source_trust"] == "official_or_primary"

    # Verify cluster index receipt stamps explicit adapter_id & parser_version.
    idx_key = "silver/v1/tabular/_tabular_cluster_index.parquet"
    idx_rec = json.loads(client.objects[f"{idx_key}.sha256.json"].decode("utf-8"))
    assert idx_rec["adapter_id"] == CLUSTER_INDEX_ADAPTER_ID
    assert idx_rec["parser_version"] == CLUSTER_INDEX_PARSER_VERSION
    assert arts_by_key[idx_key]["adapter_id"] == CLUSTER_INDEX_ADAPTER_ID
    assert arts_by_key[idx_key]["parser_version"] == CLUSTER_INDEX_PARSER_VERSION
    assert "manifests/schema_catalog.parquet" in arts_by_key[idx_key]["raw_r2_keys"]

    # 2. Verify private enclave --merge-live hydrates carried-forward legacy private artifact.
    priv_legacy_key = "silver_private/v1/tabular/priv_legacy__sig1.parquet"
    priv_leg_sha, priv_leg_md5, priv_leg_sz = client.put_raw(priv_legacy_key, legacy_bytes)
    client.put_raw(
        f"{priv_legacy_key}.sha256.json",
        json.dumps(
            {
                "artifact": "priv_legacy__sig1.parquet",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_r2_key": priv_legacy_key,
                "raw_sha256": {"raw/id/priv_legacy.csv": "3" * 64},
                "extra_meta": {"family": "tabular"},
            }
        ).encode("utf-8"),
    )
    client.put_raw(
        "manifests/silver_private_catalog.v1.json",
        json.dumps(
            {
                "schema_version": "eavs_silver_private_catalog.v1",
                "families": {
                    "tabular": {
                        "artifacts": [
                            {
                                "silver_r2_key": priv_legacy_key,
                                "receipt_r2_key": f"{priv_legacy_key}.sha256.json",
                                "adapter_id": "",
                                "parser_version": "",
                                "raw_r2_keys": [],
                                "parquet_bytes": priv_leg_sz,
                                "parquet_sha256": priv_leg_sha,
                                "parquet_md5": priv_leg_md5,
                                "row_count": 1,
                                "col_count": 2,
                            }
                        ]
                    }
                },
            }
        ).encode("utf-8"),
    )
    priv_stage = tmp_path / "priv_stage"
    priv_new_pq = priv_stage / "tabular" / "priv_new__sig1.parquet"
    priv_new_pq.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"county": ["Ada"], "votes": [5]}).to_parquet(priv_new_pq, index=False)
    p_b = priv_new_pq.read_bytes()
    p_sha, p_md5 = hashlib.sha256(p_b).hexdigest(), hashlib.md5(p_b).hexdigest()
    Path(str(priv_new_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_prefix": "silver_private/v1",
                "silver_r2_key": "silver_private/v1/tabular/priv_new__sig1.parquet",
                "adapter_id": "private_tabular",
                "parser_version": "enclave@1.0.0",
                "sha256": p_sha,
                "parquet_sha256": p_sha,
                "md5": p_md5,
                "bytes": len(p_b),
                "rows": 1,
                "raw_sha256": {"raw/id/priv_new.csv": "4" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/priv_new.csv"],
            }
        ),
        encoding="utf-8",
    )
    priv_out = tmp_path / "priv_cat.json"
    priv_res = publish_silver_private_enclave(
        silver_private_v1_root=priv_stage,
        out_catalog_path=priv_out,
        client=client,
        merge_live=True,
    )
    assert priv_res["summary"]["provenance_coverage"]["coverage_pct"] == 100.0
    priv_cat = json.loads(priv_out.read_text(encoding="utf-8"))
    priv_arts = {a["silver_r2_key"]: a for a in priv_cat["families"]["tabular"]["artifacts"]}
    assert priv_arts[priv_legacy_key]["adapter_id"] == "tabular"
    assert priv_arts[priv_legacy_key]["parser_version"] == "legacy_receipt_v1"
    assert priv_arts[priv_legacy_key]["raw_r2_keys"] == ["raw/id/priv_legacy.csv"]

    # 3. Direct rebuild_cluster_indexes also stamps explicit adapter_id & parser_version.
    rebuilt = rebuild_cluster_indexes(stage, bucket=DEFAULT_RAW_BUCKET)
    assert rebuilt["tabular"] == 1
    local_idx_rec = json.loads(
        (stage / "tabular" / "_tabular_cluster_index.parquet.sha256.json").read_text(
            encoding="utf-8"
        )
    )
    assert local_idx_rec["adapter_id"] == CLUSTER_INDEX_ADAPTER_ID
    assert local_idx_rec["parser_version"] == CLUSTER_INDEX_PARSER_VERSION

    # 4. assert_catalog_provenance_complete PASS and fail-closed negative controls.
    cov_ok = assert_catalog_provenance_complete(cat_doc)
    assert cov_ok["undocumented_tables"] == 0
    assert compute_catalog_provenance_coverage(cat_doc)["coverage_pct"] == 100.0

    # Missing source_urls & raw_r2_keys -> FAIL CLOSED!
    bad_no_src = json.loads(json.dumps(cat_doc))
    bad_no_src["families"]["tabular"]["artifacts"][0]["raw_r2_keys"] = []
    bad_no_src["families"]["tabular"]["artifacts"][0]["source_urls"] = []
    with pytest.raises(ValueError, match="undocumented table"):
        assert_catalog_provenance_complete(bad_no_src)

    # Missing adapter_id -> FAIL CLOSED!
    bad_no_adapter = json.loads(json.dumps(cat_doc))
    bad_no_adapter["families"]["tabular"]["artifacts"][0]["adapter_id"] = ""
    with pytest.raises(ValueError, match="adapter_id"):
        assert_catalog_provenance_complete(bad_no_adapter)

    # Missing parser_version on pre_normalized_parquets entry -> FAIL CLOSED!
    bad_pre = json.loads(json.dumps(cat_doc))
    bad_pre["pre_normalized_parquets"] = {
        "entries": [
            {
                "r2_key": "raw/tx/a.parquet",
                "raw_r2_keys": ["raw/tx/a.parquet"],
                "parquet_sha256": "a" * 64,
                "adapter_id": "raw_parquet_passthru",
                "parser_version": "",
            }
        ]
    }
    with pytest.raises(ValueError, match="parser_version"):
        assert_catalog_provenance_complete(bad_pre)

    # Verify _extract_receipt_lineage_from_dict extracts fallback raw key from r2:// source_urls.
    lin_url = _extract_receipt_lineage_from_dict(
        {"source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/ga/from_url.csv"]},
        silver_r2_key="silver/v1/tabular/ga.parquet",
        family="tabular",
        bucket=DEFAULT_RAW_BUCKET,
    )
    assert lin_url["raw_r2_keys"] == ["raw/ga/from_url.csv"]
    assert lin_url["adapter_id"] == "tabular"
    assert lin_url["parser_version"] == "legacy_receipt_v1"


def test_p0_1_k11_hard_blocked_pre_agg_string_counts_and_zero_count_cols_fail_closed(
    tmp_path: Path,
) -> None:
    """P0-1: Hard-blocked _PRE_AGG_PUBLIC_SUFFIXES must block string <11 & zero count cols."""
    client = _MockR2Client()

    def _put_with_receipt(rk: str, df: pd.DataFrame) -> tuple[str, int]:
        raw_b = _df_to_parquet_bytes(df)
        sha, _, sz = client.put_raw(rk, raw_b)
        client.put_raw(
            f"{rk}.sha256.json",
            json.dumps(
                {
                    "artifact": Path(rk).name,
                    "parquet_sha256": sha,
                    "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/nc/source.csv"],
                    "raw_sha256": {"raw/nc/source.csv": "1" * 64},
                }
            ).encode("utf-8"),
        )
        return sha, sz

    # 1. Hard-blocked voter_roll + _county.parquet with string-encoded count "5" -> BLOCKED!
    bad_str_rk = "companions-cache/eavs_big_harvests/w5/voter_roll_bad_county.parquet"
    bad_str_sha, bad_str_sz = _put_with_receipt(
        bad_str_rk, pd.DataFrame({"county": ["Wake", "Durham"], "voter_count": ["25", "5"]})
    )

    # 2. Hard-blocked voter_roll + _county.parquet with zero count columns -> BLOCKED!
    no_cnt_rk = "companions-cache/eavs_big_harvests/w5/voter_roll_nocount_county.parquet"
    no_cnt_sha, no_cnt_sz = _put_with_receipt(
        no_cnt_rk, pd.DataFrame({"county": ["Wake"], "status": ["active"]})
    )

    # 3. Hard-blocked voter_roll + _county.parquet with zero rows -> BLOCKED!
    empty_rk = "companions-cache/eavs_big_harvests/w5/voter_roll_empty_county.parquet"
    empty_sha, empty_sz = _put_with_receipt(
        empty_rk,
        pd.DataFrame(
            {"county": pd.Series([], dtype="str"), "voter_count": pd.Series([], dtype="int64")}
        ),
    )

    # 4. Hard-blocked voter_roll + _county.parquet with string counts >= 11 -> ADMITTED!
    good_str_rk = "companions-cache/eavs_big_harvests/w5/voter_roll_good_county.parquet"
    good_str_sha, good_str_sz = _put_with_receipt(
        good_str_rk, pd.DataFrame({"county": ["Wake", "Durham"], "voter_count": ["15", "1,250"]})
    )

    # 5. Non-hard-blocked _k11.parquet with zero count cols -> admitted WITHOUT k11 stamp!
    meta_k11_rk = "companions-cache/eavs_big_harvests/w5/county_labels_k11.parquet"
    meta_k11_sha, meta_k11_sz = _put_with_receipt(
        meta_k11_rk, pd.DataFrame({"county": ["Wake"], "region": ["Piedmont"]})
    )

    sc_path = _write_schema_catalog(
        tmp_path / "sc_k11.parquet",
        [
            {
                "r2_key": bad_str_rk,
                "route": "skip_already_parquet",
                "stored_bytes": bad_str_sz,
                "sha256": bad_str_sha,
            },
            {
                "r2_key": no_cnt_rk,
                "route": "skip_already_parquet",
                "stored_bytes": no_cnt_sz,
                "sha256": no_cnt_sha,
            },
            {
                "r2_key": empty_rk,
                "route": "skip_already_parquet",
                "stored_bytes": empty_sz,
                "sha256": empty_sha,
            },
            {
                "r2_key": good_str_rk,
                "route": "skip_already_parquet",
                "stored_bytes": good_str_sz,
                "sha256": good_str_sha,
            },
            {
                "r2_key": meta_k11_rk,
                "route": "skip_already_parquet",
                "stored_bytes": meta_k11_sz,
                "sha256": meta_k11_sha,
            },
        ],
    )
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=tmp_path / "out_k11.json",
        client=client,
        workers=1,
    )
    excl = {e["r2_key"]: e["reason"] for e in res["excluded"]}
    assert excl[bad_str_rk] == "small_cell_disclosure_below_k11"
    assert excl[no_cnt_rk] == "k11_no_verifiable_count_columns"
    assert excl[empty_rk] == "k11_no_verifiable_count_columns"

    adm = {e["r2_key"]: e for e in res["admitted"]}
    assert adm[good_str_rk]["disclosure_k_min_verified"] == 11
    assert "disclosure_k_min_verified" not in adm[meta_k11_rk]


def test_p1_1_and_p2_4_pre_normalized_r2_sha_mismatch_stale_local_receipt_and_live_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1 & P2-4: Verify R2 SHA mismatch, no stale local receipt pairing, and live CLI error."""
    import r2_silver_intake.cli.promote_h1_ring0 as prom_mod

    client = _MockR2Client()
    corpora_root = tmp_path / "corpora"

    # 1. R2 fallback where size matches stored_bytes but sha256 differs -> sha256_mismatch!
    bad_sha_rk = "raw/tx/sha_mismatch.parquet"
    raw_b = _df_to_parquet_bytes(pd.DataFrame({"county": ["Travis"], "votes": [100]}))
    _, _, sz = client.put_raw(bad_sha_rk, raw_b)

    # 2. Stale local file + stale local receipt with WRONG sha; fresh R2 file + fresh R2 receipt!
    stale_rk = "companions-cache/eavs_big_harvests/w5/stale_pair.parquet"
    stale_local = corpora_root / "eavs_big_harvests" / "w5" / "stale_pair.parquet"
    stale_local.parent.mkdir(parents=True, exist_ok=True)
    stale_local.write_bytes(b"stale-local-bytes")
    Path(str(stale_local) + ".sha256.json").write_text(
        json.dumps(
            {
                "artifact": "stale_pair.parquet",
                "parquet_sha256": "0" * 64,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/old/stale.csv"],
                "raw_sha256": {"raw/old/stale.csv": "0" * 64},
            }
        ),
        encoding="utf-8",
    )
    fresh_b = _df_to_parquet_bytes(pd.DataFrame({"county": ["Wake"], "votes": [500]}))
    fresh_sha, _, fresh_sz = client.put_raw(stale_rk, fresh_b)
    client.put_raw(
        f"{stale_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "stale_pair.parquet",
                "parquet_sha256": fresh_sha,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/nc/fresh.csv"],
                "raw_sha256": {"raw/nc/fresh.csv": "9" * 64},
            }
        ).encode("utf-8"),
    )

    # 3. Receipt with mismatched parquet_sha256 -> receipt_sha256_mismatch!
    bad_rec_rk = "companions-cache/eavs_big_harvests/w5/bad_rec_sha.parquet"
    br_sha, _, br_sz = client.put_raw(bad_rec_rk, fresh_b)
    client.put_raw(
        f"{bad_rec_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "bad_rec_sha.parquet",
                "parquet_sha256": "f" * 64,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/nc/other.csv"],
                "raw_sha256": {"raw/nc/other.csv": "8" * 64},
            }
        ).encode("utf-8"),
    )

    sc_path = _write_schema_catalog(
        tmp_path / "sc_sha.parquet",
        [
            {
                "r2_key": bad_sha_rk,
                "route": "skip_already_parquet",
                "stored_bytes": sz,
                "sha256": "e" * 64,
            },
            {
                "r2_key": stale_rk,
                "route": "skip_already_parquet",
                "stored_bytes": fresh_sz,
                "sha256": fresh_sha,
            },
            {
                "r2_key": bad_rec_rk,
                "route": "skip_already_parquet",
                "stored_bytes": br_sz,
                "sha256": br_sha,
            },
        ],
    )
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=tmp_path / "out_sha.json",
        corpora_root=corpora_root,
        client=client,
        workers=1,
    )
    excl = {e["r2_key"]: e["reason"] for e in res["excluded"]}
    assert excl[bad_sha_rk] == "sha256_mismatch"
    assert excl[bad_rec_rk] == "receipt_sha256_mismatch"
    adm = {e["r2_key"]: e for e in res["admitted"]}
    # Must have used the fresh R2 receipt, NEVER the stale local receipt!
    assert adm[stale_rk]["raw_r2_keys"] == ["raw/nc/fresh.csv"]

    # CLI --include-companions-cache-live MUST fail closed if _build_client raises!
    def _boom(**_kw: Any) -> Any:
        raise RuntimeError("Missing R2_ADMIN_TOKEN")

    monkeypatch.setattr(prom_mod, "_build_client", _boom)
    with pytest.raises(RuntimeError, match="Missing R2_ADMIN_TOKEN"):
        promote_main(
            [
                "index-pre-normalized",
                "--schema-catalog",
                str(sc_path),
                "--out",
                str(tmp_path / "fail_live.json"),
                "--corpora-root",
                str(corpora_root),
                "--include-companions-cache-live",
            ]
        )


def test_p1_3_enclave_missing_receipt_transport_error_and_list_objects_propagation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-3: Missing enclave receipt fails closed; transport & list_objects errors propagate."""
    import r2_silver_intake.cli.promote_h1_ring0 as prom_mod

    client = _MockR2Client()

    # 1. Missing sibling enclave receipt -> needs_reparse: missing_enclave_receipt!
    df_ok = pd.DataFrame(
        {"county": ["King"], "votes": [200], "source_r2_key": ["raw/wa/no_rec.csv"]}
    )
    no_rec_key = "silver_private/v1/tabular/priv_tab_missing_rec.parquet"
    no_rec_sha, no_rec_md5, no_rec_sz = client.put_raw(no_rec_key, _df_to_parquet_bytes(df_ok))
    missing_rec_art = {
        "silver_r2_key": no_rec_key,
        "receipt_r2_key": f"{no_rec_key}.sha256.json",
        "raw_r2_keys": ["raw/wa/no_rec.csv"],
        "parquet_bytes": no_rec_sz,
        "parquet_sha256": no_rec_sha,
        "parquet_md5": no_rec_md5,
        "row_count": 1,
        "col_count": 3,
    }

    # 2. Parquet download mismatch -> enclave_parquet_download_error (separate from invalid receipt)
    bad_dl_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_bad_md5.parquet",
        df=df_ok,
        raw_r2_keys=["raw/wa/bad_md5.csv"],
    )
    bad_dl_art["parquet_md5"] = "0" * 32

    rep = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [missing_rec_art, bad_dl_art]}},
        },
        out_stage=tmp_path / "stage_p13",
        report_out=tmp_path / "rep_p13.json",
        needs_reparse_out=tmp_path / "nr_p13.json",
        promoted_private_keys_out=tmp_path / "pk_p13.txt",
        client=client,
        workers=1,
    )
    nr_map = {n["enclave_r2_key"]: n["reason"] for n in rep["needs_reparse"]}
    assert nr_map[no_rec_key] == "missing_enclave_receipt"
    assert nr_map[bad_dl_art["silver_r2_key"]] == "enclave_parquet_download_error"

    # 3. Non-404 transport error when fetching sibling receipt MUST propagate!
    orig_dl = client.download_to_file

    def _dl_500(key: str, dest: Path, **kw: Any) -> StreamVerificationResult:
        if key.endswith(".sha256.json"):
            raise ConnectionError("R2 503 transient failure")
        return orig_dl(key, dest, **kw)

    client.download_to_file = _dl_500  # type: ignore[method-assign]
    with pytest.raises(ConnectionError, match="R2 503"):
        promote_enclave(
            private_catalog={
                "schema_version": "eavs_silver_private_catalog.v1",
                "families": {"tabular": {"artifacts": [missing_rec_art]}},
            },
            out_stage=tmp_path / "stage_503",
            report_out=tmp_path / "rep_503.json",
            needs_reparse_out=tmp_path / "nr_503.json",
            promoted_private_keys_out=tmp_path / "pk_503.txt",
            client=client,
            workers=1,
        )

    # 4. main() promote-enclave MUST propagate client.list_objects(prefix="silver/v1/") errors!
    priv_cat_path = tmp_path / "pc.json"
    priv_cat_path.write_text(
        json.dumps({"schema_version": "eavs_silver_private_catalog.v1", "families": {}}),
        encoding="utf-8",
    )

    class _FailingListClient(_MockR2Client):
        def list_objects(self, prefix: str | None = None) -> list[R2ObjectInfo]:
            raise RuntimeError("list_objects exploded")

    monkeypatch.setattr(prom_mod, "_build_client", lambda **_kw: _FailingListClient())
    with pytest.raises(RuntimeError, match="list_objects exploded"):
        promote_main(
            [
                "promote-enclave",
                "--private-catalog",
                str(priv_cat_path),
                "--out-stage",
                str(tmp_path / "s_fail"),
                "--report-out",
                str(tmp_path / "r_fail.json"),
                "--needs-reparse-out",
                str(tmp_path / "n_fail.json"),
                "--promoted-private-keys-out",
                str(tmp_path / "k_fail.txt"),
            ]
        )


def test_p1_4_subtotal_scan_dictionary_multidim_and_tail_row_group(tmp_path: Path) -> None:
    """P1-4: Catch subtotals in dictionary cols, secondary dim cols, and >100k tail row group."""
    client = _MockR2Client()

    # 1. Dictionary-encoded county column with "Grand Total".
    dict_tbl = pa.table(
        {
            "state": pa.array(["WA", "WA"]),
            "county": pa.array(["King", "Grand Total"]).dictionary_encode(),
            "votes": pa.array([100, 100]),
            "source_r2_key": pa.array(["raw/wa/dict_sub.csv"] * 2),
        }
    )
    sink1 = pa.BufferOutputStream()
    pq.write_table(dict_tbl, sink1, compression="zstd")
    dict_key = "silver_private/v1/tabular/priv_tab_dict_sub.parquet"
    d_sha, d_md5, d_sz = client.put_raw(dict_key, sink1.getvalue().to_pybytes())
    client.put_raw(
        f"{dict_key}.sha256.json",
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_r2_key": dict_key,
                "sha256": d_sha,
                "parquet_sha256": d_sha,
                "md5": d_md5,
                "bytes": d_sz,
                "rows": 2,
                "adapter_id": "private_tabular",
                "parser_version": "enclave@1.0.0",
                "raw_sha256": {"raw/wa/dict_sub.csv": "1" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/dict_sub.csv"],
            }
        ).encode("utf-8"),
    )
    dict_art = {
        "silver_r2_key": dict_key,
        "receipt_r2_key": f"{dict_key}.sha256.json",
        "raw_r2_keys": ["raw/wa/dict_sub.csv"],
        "parquet_bytes": d_sz,
        "parquet_sha256": d_sha,
        "parquet_md5": d_md5,
        "row_count": 2,
        "col_count": 4,
    }

    # 2. >100,000-row Parquet across 2 row groups with trailing "Grand Total" in last row group!
    rg1 = pa.table(
        {
            "state": pa.array(["WA"] * 100_050),
            "county": pa.array(["King"] * 100_050),
            "votes": pa.array([10] * 100_050),
            "source_r2_key": pa.array(["raw/wa/tail_sub.csv"] * 100_050),
        }
    )
    rg2 = pa.table(
        {
            "state": pa.array(["WA", "WA"]),
            "county": pa.array(["Pierce", "Grand Total"]),
            "votes": pa.array([20, 1000520]),
            "source_r2_key": pa.array(["raw/wa/tail_sub.csv"] * 2),
        }
    )
    tail_pq = tmp_path / "tail_sub.parquet"
    with pq.ParquetWriter(tail_pq, rg1.schema, compression="zstd") as writer:
        writer.write_table(rg1)
        writer.write_table(rg2)
    tail_key = "silver_private/v1/tabular/priv_tab_tail_sub.parquet"
    t_sha, t_md5, t_sz = client.put_raw(tail_key, tail_pq.read_bytes())
    client.put_raw(
        f"{tail_key}.sha256.json",
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_r2_key": tail_key,
                "sha256": t_sha,
                "parquet_sha256": t_sha,
                "md5": t_md5,
                "bytes": t_sz,
                "rows": 100_052,
                "adapter_id": "private_tabular",
                "parser_version": "enclave@1.0.0",
                "raw_sha256": {"raw/wa/tail_sub.csv": "2" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/tail_sub.csv"],
            }
        ).encode("utf-8"),
    )
    tail_art = {
        "silver_r2_key": tail_key,
        "receipt_r2_key": f"{tail_key}.sha256.json",
        "raw_r2_keys": ["raw/wa/tail_sub.csv"],
        "parquet_bytes": t_sz,
        "parquet_sha256": t_sha,
        "parquet_md5": t_md5,
        "row_count": 100_052,
        "col_count": 4,
    }

    rep = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [dict_art, tail_art]}},
        },
        out_stage=tmp_path / "stage_sub",
        report_out=tmp_path / "rep_sub.json",
        needs_reparse_out=tmp_path / "nr_sub.json",
        promoted_private_keys_out=tmp_path / "pk_sub.txt",
        client=client,
        workers=1,
    )
    nr_map = {n["enclave_r2_key"]: n for n in rep["needs_reparse"]}
    assert nr_map[dict_key]["reason"] == "tabular_subtotal_rows_present"
    assert nr_map[dict_key]["detail"]["subtotal_col"] == "county"
    assert nr_map[tail_key]["reason"] == "tabular_subtotal_rows_present"
    assert nr_map[tail_key]["detail"]["subtotal_col"] == "county"


def test_p1_5_and_w2_w5_enclave_isolation_scrub_mixed_synth_lineage_and_compaction(
    tmp_path: Path,
) -> None:
    """P1-5 & W2/W5: Host-path receipt isolates to needs_reparse, mixed synth, ambiguous suffix."""
    from r2_silver_intake.cli.promote_h1_ring0 import (
        _load_lineage_index,
        _match_lineage_entry,
        _scrub_private_values,
    )

    client = _MockR2Client()

    # 1. Host path leak inside extra_meta isolates THAT artifact without crashing sibling!
    leak_path_str = "/" + "Users" + "/alice/local_cache/data.csv"
    bad_meta_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_host_path_meta.parquet",
        df=pd.DataFrame({"county": ["King"], "votes": [50], "source_r2_key": ["raw/wa/a.csv"]}),
        raw_r2_keys=["raw/wa/a.csv"],
        extra_meta={"debug_src": leak_path_str},
    )
    good_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_sibling_clean.parquet",
        df=pd.DataFrame({"county": ["King"], "votes": [60], "source_r2_key": ["raw/wa/b.csv"]}),
        raw_r2_keys=["raw/wa/b.csv"],
        extra_meta={
            "license_tag": PRIVATE_RESTRICTED_LICENSE,
            "flag": "private_enclave_restricted",
            "ok_note": "keep_me",
        },
    )
    # 2. Mixed synthetic headers >=50% -> headerless_synthetic_columns.
    mixed_synth_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_mixed_synth.parquet",
        df=pd.DataFrame(
            {
                "county": ["King"],
                "col_0": ["10"],
                "col_1": ["20"],
                "source_r2_key": ["raw/wa/mixed.csv"],
            }
        ),
        raw_r2_keys=["raw/wa/mixed.csv"],
    )

    rep = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [bad_meta_art, good_art, mixed_synth_art]}},
        },
        out_stage=tmp_path / "stage_iso",
        report_out=tmp_path / "rep_iso.json",
        needs_reparse_out=tmp_path / "nr_iso.json",
        promoted_private_keys_out=tmp_path / "pk_iso.txt",
        client=client,
        workers=1,
    )
    assert rep["summary"]["promoted_ring0_count"] == 1
    nr_map = {n["enclave_r2_key"]: n["reason"] for n in rep["needs_reparse"]}
    assert nr_map[bad_meta_art["silver_r2_key"]] == "ring0_receipt_sanitization_failed"
    assert nr_map[mixed_synth_art["silver_r2_key"]] == "headerless_synthetic_columns"

    # Verify _scrub_private_values dropped PRIVATE_RESTRICTED_LICENSE & private_enclave_restricted.
    scrubbed = _scrub_private_values(
        {
            "a": PRIVATE_RESTRICTED_LICENSE,
            "b": "private_enclave_restricted",
            "c": ["ok", PRIVATE_RESTRICTED_LICENSE],
        }
    )
    assert "a" not in scrubbed and "b" not in scrubbed
    assert scrubbed["c"] == ["ok"]

    # 3. _load_lineage_index tracks ambiguous_suffixes and refuses cross-matching them.
    lin_path = tmp_path / "ambig_lineage.json"
    lin_path.write_text(
        json.dumps(
            {
                "datasets": {
                    "bucket_a:shared/dup.parquet": {"trace_status": "a", "raw_sources": []},
                    "bucket_b:shared/dup.parquet": {"trace_status": "b", "raw_sources": []},
                }
            }
        ),
        encoding="utf-8",
    )
    lin_idx = _load_lineage_index(lin_path)
    assert "shared/dup.parquet" in lin_idx["ambiguous_suffixes"]
    assert _match_lineage_entry("companions-cache/other/shared/dup.parquet", lin_idx) is None
    assert (
        _match_lineage_entry("companions-cache/bucket_a/shared/dup.parquet", lin_idx)["dataset_key"]
        == "bucket_a:shared/dup.parquet"
    )

    # 4. Compaction handles differing nullability (nullable=False vs nullable=True) cleanly.
    c2 = _MockR2Client()
    schema_nn = pa.schema(
        [
            pa.field("precinct_id", pa.string(), nullable=False),
            pa.field("votes", pa.int64(), nullable=False),
            pa.field("source_r2_key", pa.string(), nullable=False),
        ]
    )
    schema_nl = pa.schema(
        [
            pa.field("precinct_id", pa.string(), nullable=True),
            pa.field("votes", pa.int64(), nullable=True),
            pa.field("source_r2_key", pa.string(), nullable=True),
        ]
    )
    t1 = pa.table(
        {"precinct_id": ["P1"], "votes": [10], "source_r2_key": ["raw/media_nyt_precinct/a.csv"]},
        schema=schema_nn,
    )
    t2 = pa.table(
        {"precinct_id": ["P2"], "votes": [None], "source_r2_key": ["raw/media_nyt_precinct/b.csv"]},
        schema=schema_nl,
    )
    arts_comp = []
    for name, tbl, rk in (
        ("priv_tab_media_nyt_precinct_a.parquet", t1, "raw/media_nyt_precinct/a.csv"),
        ("priv_tab_media_nyt_precinct_b.parquet", t2, "raw/media_nyt_precinct/b.csv"),
    ):
        s_buf = pa.BufferOutputStream()
        pq.write_table(tbl, s_buf, compression="zstd")
        srk = f"silver_private/v1/tabular/{name}"
        sha, md5, sz = c2.put_raw(srk, s_buf.getvalue().to_pybytes())
        c2.put_raw(
            f"{srk}.sha256.json",
            json.dumps(
                {
                    "receipt_version": "silver_receipt.v2",
                    "visibility": "private",
                    "enclave_classification": ENCLAVE_CLASSIFICATION,
                    "silver_r2_key": srk,
                    "sha256": sha,
                    "parquet_sha256": sha,
                    "md5": md5,
                    "bytes": sz,
                    "rows": 1,
                    "adapter_id": "private_tabular",
                    "parser_version": "enclave@1.0.0",
                    "raw_sha256": {rk: "1" * 64},
                    "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{rk}"],
                }
            ).encode("utf-8"),
        )
        arts_comp.append(
            {
                "silver_r2_key": srk,
                "receipt_r2_key": f"{srk}.sha256.json",
                "raw_r2_keys": [rk],
                "parquet_bytes": sz,
                "parquet_sha256": sha,
                "parquet_md5": md5,
                "row_count": 1,
                "col_count": 3,
            }
        )
    rep_comp = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": arts_comp}},
        },
        out_stage=tmp_path / "stage_comp_nl",
        report_out=tmp_path / "rep_comp_nl.json",
        needs_reparse_out=tmp_path / "nr_comp_nl.json",
        promoted_private_keys_out=tmp_path / "pk_comp_nl.txt",
        client=c2,
        compact_series=True,
        workers=1,
    )
    assert rep_comp["summary"]["compacted_series_count"] == 1
    assert rep_comp["compacted_series"][0]["row_count"] == 2


def test_publisher_hydration_nondestructive_guards_early_prenorm_and_w4_p2_5(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify P1-2/P1-3/P1-5/W1/W4/P2-5 fixes in publish_silver_release.py."""
    import r2_silver_intake.cli.publish_silver_release as pub_mod

    # 1. W4: Reject [""] in _is_table_artifact_documented / assert_catalog_provenance_complete.
    bad_blank_cat = {
        "families": {
            "tabular": {
                "artifacts": [
                    {
                        "silver_r2_key": "silver/v1/tabular/a.parquet",
                        "receipt_r2_key": "silver/v1/tabular/a.parquet.sha256.json",
                        "parquet_sha256": "a" * 64,
                        "adapter_id": "tab",
                        "parser_version": "1.0",
                        "raw_r2_keys": [""],
                        "source_urls": ["   "],
                    }
                ]
            }
        }
    }
    with pytest.raises(ValueError, match="raw_r2_keys_or_source_urls"):
        assert_catalog_provenance_complete(bad_blank_cat)

    # 2. P2-5 & provenance completeness in _validate_pre_normalized_payload.
    base_entry = {
        "r2_key": "raw/tx/clean.parquet",
        "parquet_sha256": "a" * 64,
        "adapter_id": "raw_parquet_passthru",
        "parser_version": "raw_parquet.v1",
        "source_urls": ["r2://dad-spicygov-raw/raw/tx/clean.parquet"],
        "raw_r2_keys": ["raw/tx/clean.parquet"],
        "columns": ["county", "votes"],
    }
    with pytest.raises(ValueError, match="must be a list"):
        pub_mod._validate_pre_normalized_payload(
            {
                "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
                "admitted": [{**base_entry, "source_urls": "https://eac.gov/a.csv"}],
            }
        )
    with pytest.raises(ValueError, match="missing mandatory provenance fields"):
        pub_mod._validate_pre_normalized_payload(
            {
                "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
                "admitted": [{**base_entry, "adapter_id": ""}],
            }
        )

    # 3. W1: Invalid pre_normalized_index_path fails BEFORE rebuild_cluster_indexes mutates disk!
    stage_w1 = tmp_path / "stage_w1"
    tab_w1 = stage_w1 / "tabular"
    tab_w1.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"county": ["Ada"], "votes": [10]}).to_parquet(tab_w1 / "a.parquet", index=False)
    sc_w1 = _write_schema_catalog(tmp_path / "sc_w1.parquet", [{"r2_key": "raw/id/a.csv"}])
    bad_pn = tmp_path / "bad_pn.json"
    bad_pn.write_text(json.dumps({"schema_version": "wrong.v0", "admitted": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="schema_version"):
        publish_silver_release(
            silver_v1_root=stage_w1,
            schema_catalog_path=sc_w1,
            out_catalog_path=tmp_path / "out_w1.json",
            client=_MockR2Client(),
            pre_normalized_index_path=bad_pn,
            dry_run=True,
            auto_rebuild_indexes=True,
            run_odcs_gate=False,
        )
    assert not (tab_w1 / "_tabular_cluster_index.parquet").exists()

    # 4. _merge_live_catalog_entries: non-destructive merge, expected_size/etag, sha mismatch,
    #    oversized receipt error, and public silver_private leak guard.
    client = _MockR2Client()
    rk_live = "silver/v1/tabular/keep_fields.parquet"
    pq_b = _df_to_parquet_bytes(pd.DataFrame({"county": ["Ada"], "votes": [5]}))
    pq_sha, pq_md5, pq_sz = client.put_raw(rk_live, pq_b)
    rec_key = f"{rk_live}.sha256.json"
    client.put_raw(
        rec_key,
        json.dumps(
            {
                "artifact": "keep_fields.parquet",
                "parquet_sha256": pq_sha,
                "raw_sha256": {"raw/id/keep.csv": "1" * 64},
            }
        ).encode("utf-8"),
    )
    existing = {o.key: o for o in client.list_objects(prefix="silver/v1/")}

    seen_stream_kwargs: list[dict[str, Any]] = []
    orig_svo = client.stream_verify_object

    def _spy_svo(key: str, **kw: Any) -> StreamVerificationResult:
        seen_stream_kwargs.append({"key": key, **kw})
        return orig_svo(key, **kw)

    client.stream_verify_object = _spy_svo  # type: ignore[method-assign]

    live_cat = {
        "families": {
            "tabular": {
                "artifacts": [
                    {
                        "silver_r2_key": rk_live,
                        "receipt_r2_key": rec_key,
                        "adapter_id": "custom_kept_adapter",
                        "parser_version": "custom@9.9.9",
                        "source_trust": "official_or_primary",
                        "entity_grain": "precinct_result",
                        "remapped_from_r2_key": "raw/id/orig_name.csv",
                        "raw_r2_keys": [],
                        "source_urls": [],
                        "parquet_bytes": pq_sz,
                        "parquet_sha256": pq_sha,
                        "parquet_md5": pq_md5,
                        "row_count": 1,
                        "col_count": 2,
                    }
                ]
            }
        }
    }
    cat_out: dict[str, Any] = {"families": {}, "derived_families": {}}
    pub_mod._merge_live_catalog_entries(
        cat_out,
        live_catalog=live_cat,
        existing_objects=existing,
        staged_keys=set(),
        staged_base_keys=set(),
        explicit_prune_keys=set(),
        client=client,
        hydrate_workers=2,
        visibility="public",
    )
    art_h = cat_out["families"]["tabular"]["artifacts"][0]
    assert art_h["adapter_id"] == "custom_kept_adapter"
    assert art_h["parser_version"] == "custom@9.9.9"
    assert art_h["source_trust"] == "official_or_primary"
    assert art_h["entity_grain"] == "precinct_result"
    assert art_h["remapped_from_r2_key"] == "raw/id/orig_name.csv"
    assert art_h["raw_r2_keys"] == ["raw/id/keep.csv"]
    assert seen_stream_kwargs[0]["expected_size"] == existing[rec_key].size
    assert seen_stream_kwargs[0]["expected_etag"] == existing[rec_key].etag

    # 4b. Mismatched receipt parquet_sha256 fails closed!
    client.put_raw(
        rec_key,
        json.dumps(
            {
                "artifact": "keep_fields.parquet",
                "parquet_sha256": "b" * 64,
                "raw_sha256": {"raw/id/keep.csv": "1" * 64},
            }
        ).encode("utf-8"),
    )
    existing = {o.key: o for o in client.list_objects(prefix="silver/v1/")}
    with pytest.raises(ValueError, match="parquet_sha256 mismatch"):
        pub_mod._merge_live_catalog_entries(
            {"families": {}, "derived_families": {}},
            live_catalog=live_cat,
            existing_objects=existing,
            staged_keys=set(),
            staged_base_keys=set(),
            explicit_prune_keys=set(),
            client=client,
            hydrate_workers=1,
            visibility="public",
        )

    # 4c. Public-mode hydration rejects silver_private leak in hydrated fields!
    client.put_raw(
        rec_key,
        json.dumps(
            {
                "artifact": "keep_fields.parquet",
                "parquet_sha256": pq_sha,
                "raw_sha256": {"raw/id/keep.csv": "1" * 64},
                "extra_meta": {"remapped_from_r2_key": "silver_private/v1/tabular/oops.parquet"},
            }
        ).encode("utf-8"),
    )
    existing = {o.key: o for o in client.list_objects(prefix="silver/v1/")}
    live_cat_no_remap = json.loads(json.dumps(live_cat))
    live_cat_no_remap["families"]["tabular"]["artifacts"][0]["remapped_from_r2_key"] = ""
    with pytest.raises(ValueError, match="silver_private leak"):
        pub_mod._merge_live_catalog_entries(
            {"families": {}, "derived_families": {}},
            live_catalog=live_cat_no_remap,
            existing_objects=existing,
            staged_keys=set(),
            staged_base_keys=set(),
            explicit_prune_keys=set(),
            client=client,
            hydrate_workers=1,
            visibility="public",
        )

    # 4d. Oversized live receipt (res.body is None) fails explicitly!
    monkeypatch.setattr(pub_mod, "LIVE_RECEIPT_CAPTURE_MAX_BYTES", 10)
    with pytest.raises(RuntimeError, match="exceeded 10 byte capture bound"):
        pub_mod._merge_live_catalog_entries(
            {"families": {}, "derived_families": {}},
            live_catalog=live_cat,
            existing_objects=existing,
            staged_keys=set(),
            staged_base_keys=set(),
            explicit_prune_keys=set(),
            client=client,
            hydrate_workers=1,
            visibility="public",
        )


def test_promote_enclave_isolates_parquet_data_row_private_path_leak(tmp_path: Path) -> None:
    """Data-row host path leak (e.g. ca_swdb_g20_sov_svprec) isolates cleanly to needs_reparse."""
    client = _MockR2Client()

    leaked_host_path = "/" + "Users" + "/someone/corpora/foo/ca_swdb_g20_sov_svprec.parquet"
    leaked_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_ca_swdb_g20_sov_svprec.parquet",
        df=pd.DataFrame(
            {
                "svprec": ["0001", "0002"],
                "votes": [120, 140],
                "parquet_path": [leaked_host_path, leaked_host_path],
                "receipt_path": [f"{leaked_host_path}.sha256.json"] * 2,
                "source_r2_key": ["raw/st_ca_swdb_svra/ca_swdb_g20_sov_svprec.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/st_ca_swdb_svra/ca_swdb_g20_sov_svprec.csv"],
        source_group="st_ca_swdb_svra",
    )
    clean_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_clean_sibling.parquet",
        df=pd.DataFrame(
            {
                "county": ["Alameda", "Contra Costa"],
                "votes": [500, 400],
                "source_r2_key": ["raw/ca/clean_sibling.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/ca/clean_sibling.csv"],
        source_group="ca_clean",
    )

    out_stage = tmp_path / "stage_data_leak"
    report_out = tmp_path / "report_data_leak.json"
    needs_reparse_out = tmp_path / "needs_reparse_data_leak.json"
    promoted_keys_out = tmp_path / "promoted_keys_data_leak.txt"

    report = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [leaked_art, clean_art]}},
        },
        out_stage=out_stage,
        report_out=report_out,
        needs_reparse_out=needs_reparse_out,
        promoted_private_keys_out=promoted_keys_out,
        client=client,
        workers=2,
    )

    # Batch completes cleanly: clean sibling promotes, leaked artifact routes to needs_reparse.
    assert report["summary"]["promoted_ring0_count"] == 1
    assert report["summary"]["needs_reparse_count"] == 1
    nr_doc = json.loads(needs_reparse_out.read_text(encoding="utf-8"))
    assert len(nr_doc["items"]) == 1
    assert nr_doc["items"][0]["silver_r2_key"] == leaked_art["silver_r2_key"]
    assert nr_doc["items"][0]["reason"] == "parquet_data_private_path_leak"

    # No leaked file or receipt exists in staging; clean sibling IS staged.
    staged_parquets = sorted(
        p.name for p in (out_stage / "silver" / "v1" / "tabular").glob("*.parquet")
    )
    assert staged_parquets == ["tab_clean_sibling.parquet"]
    assert not (
        out_stage / "silver" / "v1" / "tabular" / "tab_ca_swdb_g20_sov_svprec.parquet"
    ).exists()
    assert not (
        out_stage / "silver" / "v1" / "tabular" / "tab_ca_swdb_g20_sov_svprec.parquet.sha256.json"
    ).exists()

    # Manifests contain zero private host path tokens.
    assert_no_private_leaks(nr_doc, label=needs_reparse_out.name)
    assert_no_private_leaks(report, label=report_out.name)
    assert "/" + "Users" + "/" not in needs_reparse_out.read_text(encoding="utf-8")
    assert "/" + "Users" + "/" not in report_out.read_text(encoding="utf-8")


def test_ff_private_enclave_preserves_derived_from_and_public_strips_silver_private(
    tmp_path: Path,
) -> None:
    """W7: Private enclave preserves silver_private derived_from/source_urls; public strips all."""
    fallback_key = "silver_private/v1/pdf_reports/pdf_document_summary.parquet"
    fallback_url = f"r2://{DEFAULT_RAW_BUCKET}/{fallback_key}"
    empty_priv_rec = {
        "receipt_version": "silver_receipt.v2",
        "visibility": "private",
        "enclave_classification": ENCLAVE_CLASSIFICATION,
        "silver_prefix": "silver_private/v1",
        "silver_r2_key": "silver_private/v1/pdf_reports/arch_pdf_ocr_summary.parquet",
        "adapter_id": "archive_pdf_ocr",
        "parser_version": "archive_pdf_ocr@1.0.0",
        "source_urls": [fallback_url],
        "extra_meta": {
            "enclave_classification": ENCLAVE_CLASSIFICATION,
            "derived_from": [fallback_key],
            "documents_processed": 0,
        },
    }

    # 1. Public extraction strips ALL silver_private source_urls & derived_from references.
    pub_lin = _extract_receipt_lineage_from_dict(
        empty_priv_rec,
        silver_r2_key="silver/v1/pdf_reports/arch_pdf_ocr_summary.parquet",
        family="pdf_reports",
        bucket=DEFAULT_RAW_BUCKET,
        visibility="public",
    )
    assert pub_lin["raw_r2_keys"] == []
    assert pub_lin["source_urls"] == []
    assert not _contains_silver_private(pub_lin)

    # 2. Private extraction preserves silver_private/v1/... fallback lineage.
    priv_lin = _extract_receipt_lineage_from_dict(
        empty_priv_rec,
        silver_r2_key="silver_private/v1/pdf_reports/arch_pdf_ocr_summary.parquet",
        family="pdf_reports",
        bucket=DEFAULT_RAW_BUCKET,
        visibility="private",
    )
    assert priv_lin["raw_r2_keys"] == [fallback_key]
    assert priv_lin["source_urls"] == [fallback_url]
    assert priv_lin["adapter_id"] == "archive_pdf_ocr"
    assert priv_lin["parser_version"] == "archive_pdf_ocr@1.0.0"

    # 3. End-to-end publish_silver_private_enclave (dry_run & live) PASSES provenance check!
    priv_stage = tmp_path / "priv_empty_ocr"
    pq_path = priv_stage / "pdf_reports" / "arch_pdf_ocr_summary.parquet"
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"source_r2_key": pd.Series([], dtype="string")}).to_parquet(pq_path, index=False)
    pq_bytes = pq_path.read_bytes()
    pq_sha = hashlib.sha256(pq_bytes).hexdigest()
    pq_md5 = hashlib.md5(pq_bytes).hexdigest()
    rec_disk = {
        **empty_priv_rec,
        "artifact": pq_path.name,
        "sha256": pq_sha,
        "parquet_sha256": pq_sha,
        "md5": pq_md5,
        "bytes": len(pq_bytes),
        "size_bytes": len(pq_bytes),
        "rows": 0,
        "row_count": 0,
    }
    Path(f"{pq_path}.sha256.json").write_text(
        json.dumps(rec_disk, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    client = _MockR2Client()
    dry_out = tmp_path / "priv_dry.json"
    dry_res = publish_silver_private_enclave(
        silver_private_v1_root=priv_stage,
        out_catalog_path=dry_out,
        client=client,
        dry_run=True,
    )
    assert dry_res["dry_run"] is True
    assert dry_res["summary"]["provenance_coverage"]["coverage_pct"] == 100.0
    assert dry_res["summary"]["provenance_coverage"]["undocumented_tables"] == 0

    live_out = tmp_path / "priv_live.json"
    live_res = publish_silver_private_enclave(
        silver_private_v1_root=priv_stage,
        out_catalog_path=live_out,
        client=client,
        dry_run=False,
    )
    assert live_res["summary"]["provenance_coverage"]["coverage_pct"] == 100.0
    live_cat = json.loads(live_out.read_text(encoding="utf-8"))
    art = live_cat["families"]["pdf_reports"]["artifacts"][0]
    assert art["raw_r2_keys"] == [fallback_key]
    assert art["source_urls"] == [fallback_url]


def test_ff_dry_run_pre_normalized_and_private_fail_closed_on_undocumented_provenance(
    tmp_path: Path,
) -> None:
    """P1-4: dry_run=True with --pre-normalized-index (or explicit flag) fails closed."""
    sc_path = _write_schema_catalog(
        tmp_path / "sc.parquet",
        [{"r2_key": "raw/id/a.csv", "route": "tabular"}],
    )
    pre_norm_path = tmp_path / "pre_norm.json"
    pre_norm_path.write_text(
        json.dumps(
            {
                "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
                "generated_at_utc": "2026-12-26T00:00:00Z",
                "bucket": DEFAULT_RAW_BUCKET,
                "admitted": [
                    {
                        "r2_key": "raw/tx/clean.parquet",
                        "source_group": "tx",
                        "adapter_id": "raw_parquet_passthru",
                        "parser_version": "raw_parquet.v1",
                        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/tx/clean.parquet"],
                        "raw_r2_keys": ["raw/tx/clean.parquet"],
                        "row_count": 10,
                        "col_count": 2,
                        "columns": ["county", "votes"],
                        "parquet_bytes": 512,
                        "parquet_sha256": "a" * 64,
                        "parquet_md5": "a" * 32,
                    }
                ],
                "excluded": [],
            }
        ),
        encoding="utf-8",
    )

    # 1. Missing receipt under silver_v1 -> dry_run=True + --pre-normalized-index MUST FAIL!
    stage_no_rcp = tmp_path / "stage_no_rcp"
    tab_dir = stage_no_rcp / "tabular"
    tab_dir.mkdir(parents=True)
    pd.DataFrame({"county": ["Ada"], "votes": [10]}).to_parquet(
        tab_dir / "undoc.parquet", index=False
    )
    client = _MockR2Client()
    with pytest.raises(ValueError, match="inline public audit FAIL"):
        publish_silver_release(
            silver_v1_root=stage_no_rcp,
            schema_catalog_path=sc_path,
            out_catalog_path=tmp_path / "dry_no_rcp.json",
            client=client,
            pre_normalized_index_path=pre_norm_path,
            dry_run=True,
            auto_rebuild_indexes=False,
            run_odcs_gate=False,
        )

    # 2. Receipt present but missing documented provenance -> dry_run=True + pre_norm MUST FAIL!
    undoc_pq = tab_dir / "undoc.parquet"
    undoc_b = undoc_pq.read_bytes()
    Path(f"{undoc_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "artifact": undoc_pq.name,
                "sha256": hashlib.sha256(undoc_b).hexdigest(),
                "parquet_sha256": hashlib.sha256(undoc_b).hexdigest(),
                "md5": hashlib.md5(undoc_b).hexdigest(),
                "bytes": len(undoc_b),
                "rows": 1,
                "adapter_id": "",
                "parser_version": "",
                "source_urls": [],
                "raw_sha256": {},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="inline public audit FAIL"):
        publish_silver_release(
            silver_v1_root=stage_no_rcp,
            schema_catalog_path=sc_path,
            out_catalog_path=tmp_path / "dry_bad_rcp.json",
            client=client,
            pre_normalized_index_path=pre_norm_path,
            dry_run=True,
            auto_rebuild_indexes=False,
            run_odcs_gate=False,
        )

    # 3. Private enclave dry_run=True fails closed on undocumented receipt too!
    priv_bad = tmp_path / "priv_undoc"
    priv_pq = priv_bad / "tabular" / "priv_undoc.parquet"
    priv_pq.parent.mkdir(parents=True)
    pd.DataFrame({"county": ["Ada"], "votes": [5]}).to_parquet(priv_pq, index=False)
    priv_b = priv_pq.read_bytes()
    Path(f"{priv_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_prefix": "silver_private/v1",
                "silver_r2_key": "silver_private/v1/tabular/priv_undoc.parquet",
                "sha256": hashlib.sha256(priv_b).hexdigest(),
                "parquet_sha256": hashlib.sha256(priv_b).hexdigest(),
                "md5": hashlib.md5(priv_b).hexdigest(),
                "bytes": len(priv_b),
                "rows": 1,
                "source_urls": [],
                "raw_sha256": {},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="inline private audit FAIL"):
        publish_silver_private_enclave(
            silver_private_v1_root=priv_bad,
            out_catalog_path=tmp_path / "priv_dry_fail.json",
            client=client,
            dry_run=True,
        )


def test_ff_promote_h1_redacts_host_paths_from_oserror_and_arrow_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W8: OSError/ArrowInvalid with /private/tmp or /Users paths are redacted cleanly."""
    import r2_silver_intake.cli.promote_h1_ring0 as prom_mod

    leaked_tmp_path = "/" + "private/tmp/h1_prom_abc/secret.parquet"
    leaked_user_path = "/" + "Users" + "/alice/Work/dad_data/enclave.parquet"

    # 1. Enclave promotion: download/receipt OSError & ArrowInvalid with host paths -> redacted!
    client = _MockR2Client()
    bad_dl_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_dl_err.parquet",
        df=pd.DataFrame({"county": ["Ada"], "votes": [10]}),
        raw_r2_keys=["raw/id/dl_err.csv"],
        source_group="id_dl",
    )
    missing_rcp_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_miss_rcp.parquet",
        df=pd.DataFrame({"county": ["Ada"], "votes": [11]}),
        raw_r2_keys=["raw/id/miss_rcp.csv"],
        source_group="id_miss",
    )
    invalid_rcp_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_inv_rcp.parquet",
        df=pd.DataFrame({"county": ["Ada"], "votes": [12]}),
        raw_r2_keys=["raw/id/inv_rcp.csv"],
        source_group="id_inv",
    )
    corrupt_key = "silver_private/v1/tabular/priv_tab_corrupt.parquet"
    corrupt_bytes = b"not-a-valid-parquet-file"
    c_sha, c_md5, c_sz = client.put_raw(corrupt_key, corrupt_bytes)
    client.put_raw(
        f"{corrupt_key}.sha256.json",
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_r2_key": corrupt_key,
                "sha256": c_sha,
                "parquet_sha256": c_sha,
                "md5": c_md5,
                "bytes": c_sz,
                "rows": 1,
                "raw_sha256": {"raw/id/corrupt.csv": "9" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/corrupt.csv"],
            }
        ).encode("utf-8"),
    )
    corrupt_art = {
        "silver_r2_key": corrupt_key,
        "receipt_r2_key": f"{corrupt_key}.sha256.json",
        "parquet_sha256": c_sha,
        "parquet_md5": c_md5,
        "parquet_bytes": c_sz,
        "row_count": 1,
        "raw_r2_keys": ["raw/id/corrupt.csv"],
    }

    orig_fetch = prom_mod._fetch_enclave_artifact_to_temp

    def _patched_fetch(**kw: Any) -> Any:
        srk = kw["silver_r2_key"]
        if srk == bad_dl_art["silver_r2_key"]:
            raise prom_mod._EnclaveParquetDownloadError(
                f"OSError: [Errno 2] No such file or directory: {leaked_user_path}"
            )
        if srk == missing_rcp_art["silver_r2_key"]:
            raise prom_mod._EnclaveReceiptMissingError(
                f"Missing receipt at {leaked_tmp_path}.sha256.json"
            )
        if srk == invalid_rcp_art["silver_r2_key"]:
            raise prom_mod._EnclaveReceiptInvalidError(
                f"Corrupt JSON receipt at {leaked_user_path}.sha256.json"
            )
        return orig_fetch(**kw)

    orig_pq_file = pq.ParquetFile

    def _patched_pq_file(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path).name == "priv_tab_corrupt.parquet":
            raise pa.ArrowInvalid(f"Parquet magic bytes not found in {leaked_tmp_path}")
        return orig_pq_file(path, *args, **kwargs)

    monkeypatch.setattr(prom_mod, "_fetch_enclave_artifact_to_temp", _patched_fetch)
    monkeypatch.setattr(prom_mod.pq, "ParquetFile", _patched_pq_file)

    out_stage = tmp_path / "stage_redact"
    report_out = tmp_path / "report_redact.json"
    nr_out = tmp_path / "nr_redact.json"
    keys_out = tmp_path / "keys_redact.txt"
    rep = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {
                "tabular": {
                    "artifacts": [bad_dl_art, missing_rcp_art, invalid_rcp_art, corrupt_art]
                }
            },
        },
        out_stage=out_stage,
        report_out=report_out,
        needs_reparse_out=nr_out,
        promoted_private_keys_out=keys_out,
        client=client,
        workers=1,
    )
    assert rep["summary"]["needs_reparse_count"] == 4
    nr_doc = json.loads(nr_out.read_text(encoding="utf-8"))
    assert_no_private_leaks(nr_doc, label="nr_redact.json")
    assert_no_private_leaks(rep, label="report_redact.json")
    nr_by_key = {it["silver_r2_key"]: it for it in nr_doc["items"]}
    for key_k, expected_reason in (
        (bad_dl_art["silver_r2_key"], "enclave_parquet_download_error"),
        (missing_rcp_art["silver_r2_key"], "missing_enclave_receipt"),
        (invalid_rcp_art["silver_r2_key"], "invalid_enclave_receipt"),
        (corrupt_key, "unreadable_parquet"),
    ):
        assert nr_by_key[key_k]["reason"] == expected_reason
        assert "redacted" in nr_by_key[key_k]["detail"].lower()
    assert "/" + "Users" + "/" not in nr_out.read_text(encoding="utf-8")
    assert "/" + "private/tmp/" not in nr_out.read_text(encoding="utf-8")

    # 2. Pre-normalized indexer: ArrowInvalid mentioning /Users/... -> excluded with redaction!
    pre_rk = "raw/tx/corrupt_prenorm.parquet"
    pre_sha, pre_md5, pre_sz = client.put_raw(pre_rk, b"bad-bytes")
    sc_path = _write_schema_catalog(
        tmp_path / "sc_prenorm.parquet",
        [
            {
                "r2_key": pre_rk,
                "route": "skip_already_parquet",
                "source_group": "tx",
                "license_class": "public_domain_state",
                "stored_bytes": pre_sz,
                "raw_bytes": pre_sz,
                "sha256": pre_sha,
            }
        ],
    )

    def _patched_pq_prenorm(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path).name == "corrupt_prenorm.parquet":
            raise pa.ArrowInvalid(f"Invalid parquet at {leaked_user_path}")
        return orig_pq_file(path, *args, **kwargs)

    monkeypatch.setattr(prom_mod.pq, "ParquetFile", _patched_pq_prenorm)
    pre_out = tmp_path / "pre_norm_redact.json"
    pre_idx = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=pre_out,
        client=client,
        workers=1,
    )
    assert pre_idx["summary"]["excluded_count"] == 1
    assert pre_idx["excluded"][0]["reason"] == "unreadable_parquet"
    assert "redacted" in pre_idx["excluded"][0]["detail"].lower()
    assert_no_private_leaks(pre_idx, label="pre_norm_redact.json")
    assert "/" + "Users" + "/" not in pre_out.read_text(encoding="utf-8")


def test_merge_live_merges_cluster_indexes_when_auto_rebuild_false(tmp_path: Path) -> None:
    """merge_live=True must still merge live cluster indexes when auto_rebuild_indexes=False."""
    client = _MockR2Client()

    def _write_tab_with_receipt(root: Path, filename: str, df: pd.DataFrame, r2_raw: str) -> bytes:
        tab_dir = root / "tabular"
        tab_dir.mkdir(parents=True, exist_ok=True)
        pq_path = tab_dir / filename
        raw_pq = _df_to_parquet_bytes(df)
        pq_path.write_bytes(raw_pq)
        pq_sha = hashlib.sha256(raw_pq).hexdigest()
        pq_md5 = hashlib.md5(raw_pq).hexdigest()
        rec = {
            "receipt_version": "silver_receipt.v2",
            "visibility": "public",
            "artifact": filename,
            "silver_r2_key": f"silver/v1/tabular/{filename}",
            "adapter_id": "tabular_adapter",
            "parser_version": "tabular@2.0.0",
            "entity_grain": "voter_aggregate",
            "sha256": pq_sha,
            "parquet_sha256": pq_sha,
            "md5": pq_md5,
            "bytes": len(raw_pq),
            "size_bytes": len(raw_pq),
            "rows": len(df),
            "row_count": len(df),
            "raw_sha256": {r2_raw: "1" * 64},
            "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{r2_raw}"],
            "extra_meta": {"source_group": filename.split("__", 1)[0], "header_sig": "sig1"},
        }
        Path(str(pq_path) + ".sha256.json").write_text(
            json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return raw_pq

    # 1. Seed existing live object + live _tabular_cluster_index.parquet + live catalog on R2.
    live_stage = tmp_path / "live_seed"
    live_key = "silver/v1/tabular/live_grp__sig1.parquet"
    live_bytes = _write_tab_with_receipt(
        live_stage,
        "live_grp__sig1.parquet",
        pd.DataFrame({"county": ["Ada"], "votes": [10], "source_r2_key": ["raw/id/live.csv"]}),
        "raw/id/live.csv",
    )
    leg_sha, leg_md5, leg_sz = client.put_raw(live_key, live_bytes)
    client.put_raw(
        f"{live_key}.sha256.json",
        (live_stage / "tabular" / "live_grp__sig1.parquet.sha256.json").read_bytes(),
    )
    assert rebuild_cluster_indexes(live_stage)["tabular"] == 1
    idx_rel = "silver/v1/tabular/_tabular_cluster_index.parquet"
    client.put_raw(
        idx_rel,
        (live_stage / "tabular" / "_tabular_cluster_index.parquet").read_bytes(),
    )
    client.put_raw(
        f"{idx_rel}.sha256.json",
        (live_stage / "tabular" / "_tabular_cluster_index.parquet.sha256.json").read_bytes(),
    )
    client.put_raw(
        "manifests/silver_catalog.v1.json",
        json.dumps(
            {
                "schema_version": "eavs_silver_catalog.v1",
                "bucket": DEFAULT_RAW_BUCKET,
                "families": {
                    "tabular": {
                        "artifacts": [
                            {
                                "silver_r2_key": live_key,
                                "receipt_r2_key": f"{live_key}.sha256.json",
                                "adapter_id": "tabular_adapter",
                                "parser_version": "tabular@2.0.0",
                                "raw_r2_keys": ["raw/id/live.csv"],
                                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/live.csv"],
                                "parquet_bytes": leg_sz,
                                "parquet_sha256": leg_sha,
                                "parquet_md5": leg_md5,
                                "row_count": 1,
                                "col_count": 3,
                            }
                        ]
                    }
                },
                "derived_families": {},
            }
        ).encode("utf-8"),
    )

    # 2. Stage a new dataset, pre-build local cluster index (1 row), and publish with
    #    merge_live=True + auto_rebuild_indexes=False.
    stage_pub = tmp_path / "stage_pub"
    staged_key = "silver/v1/tabular/new_grp__sig1.parquet"
    _write_tab_with_receipt(
        stage_pub,
        "new_grp__sig1.parquet",
        pd.DataFrame({"county": ["Canyon"], "votes": [30], "source_r2_key": ["raw/id/new.csv"]}),
        "raw/id/new.csv",
    )
    assert rebuild_cluster_indexes(stage_pub)["tabular"] == 1
    assert len(pd.read_parquet(stage_pub / "tabular" / "_tabular_cluster_index.parquet")) == 1

    sc_path = _write_schema_catalog(
        tmp_path / "sc_merge_idx.parquet",
        [{"r2_key": "raw/id/new.csv", "route": "tabular"}],
    )
    res = publish_silver_release(
        silver_v1_root=stage_pub,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "out_merge_idx.json",
        client=client,
        merge_live=True,
        auto_shard=False,
        auto_rebuild_indexes=False,
        run_odcs_gate=False,
    )
    assert "tabular" in res["merged_index_families"]
    merged_idx_path = tmp_path / "uploaded_idx.parquet"
    merged_idx_path.write_bytes(client.objects[idx_rel])
    merged_df = pd.read_parquet(merged_idx_path)
    assert merged_df["silver_r2_key"].tolist() == [live_key, staged_key]

    # 3. Missing local cluster index with staged family Parquets and a live index must fail closed.
    missing_idx_stage = tmp_path / "stage_missing_idx"
    _write_tab_with_receipt(
        missing_idx_stage,
        "new_grp__sig2.parquet",
        pd.DataFrame({"county": ["Ada"], "votes": [40], "source_r2_key": ["raw/id/new2.csv"]}),
        "raw/id/new2.csv",
    )
    sc_missing = _write_schema_catalog(
        tmp_path / "sc_missing_idx.parquet",
        [{"r2_key": "raw/id/new2.csv", "route": "tabular"}],
    )
    with pytest.raises(ValueError, match="Cannot merge live cluster index for tabular"):
        publish_silver_release(
            silver_v1_root=missing_idx_stage,
            schema_catalog_path=sc_missing,
            out_catalog_path=tmp_path / "out_missing_idx.json",
            client=client,
            merge_live=True,
            auto_shard=False,
            auto_rebuild_indexes=False,
            run_odcs_gate=False,
        )


def test_verify_cluster_index_parquet_rejects_silver_private_token(tmp_path: Path) -> None:
    """Merged cluster index verification must reject restricted silver_private references."""
    from r2_silver_intake.cli.normalize_r2_silver import TABULAR_INDEX_ARROW_SCHEMA
    from r2_silver_intake.cli.publish_silver_release import _verify_cluster_index_parquet

    priv_idx = tmp_path / "_tabular_cluster_index.parquet"
    df = pd.DataFrame(
        [
            {
                "silver_r2_key": "silver/v1/tabular/ok.parquet",
                "family": "tabular",
                "source_group": "id_tab",
                "header_sig": "sig1",
                "source_file_count": 1,
                "row_count": 1,
                "col_count": 2,
                "subtotals_dropped": 0,
                "parquet_bytes": 100,
                "parquet_sha256": "a" * 64,
                "columns_json": '["county","votes"]',
                "source_r2_keys_json": '["silver_private/v1/tabular/secret.parquet"]',
            }
        ]
    )
    pq.write_table(
        pa.Table.from_pandas(df, schema=TABULAR_INDEX_ARROW_SCHEMA, preserve_index=False),
        priv_idx,
    )
    with pytest.raises(ValueError, match="restricted silver_private reference"):
        _verify_cluster_index_parquet(priv_idx, family="tabular")
