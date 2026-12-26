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
from r2_silver_intake.cli.publish_silver_release import build_parser as publish_build_parser
from r2_silver_intake.cli.publish_silver_release import publish_silver_release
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
    # and gap-tagged receipts carry exceeded_transfer_limit + source_gaps.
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

    # 2. Hard-blocked non-aggregate NY Socrata filers -> excluded without download.
    ny_filers_rk = "companions-cache/eavs_big_harvests/w5/ny_socrata_filers_1974_2026.parquet"

    # 3. Hard-blocked voter_roll aggregate exception WITH k>=11 & zero PII -> ADMITTED!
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
                "stored_bytes": nc_ok_sz,
                "sha256": nc_ok_sha,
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

    out_json = tmp_path / "pre_normalized_parquets.v1.json"
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=out_json,
        corpora_root=corpora_root,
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
    assert admitted_by_key[nc_ok_rk]["disclosure_k_min_verified"] == 11
    assert res["summary"]["admitted_count"] == 3
    assert res["summary"]["admitted_rows"] == 7

    excl_by_key = {e["r2_key"]: e["reason"] for e in res["excluded"]}
    assert excl_by_key[ny_filers_rk] == "hard_block_path_individual_grain"
    assert excl_by_key[nv_small_rk] == "small_cell_disclosure_below_k11"
    assert excl_by_key[nc_pii_rk] == "individual_pii_detected"
    assert excl_by_key[churn_bad_rk] == "small_cell_disclosure_below_k11"
    assert excl_by_key[ssn_ok_rk] == "individual_pii_detected"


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
                "source_group": "w5",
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

    # 3. Unlisted companions-cache live Parquet discovered when include_companions_cache_live=True.
    live_extra_rk = "companions-cache/extra/unlisted_clean.parquet"
    client.put_raw(
        live_extra_rk, _df_to_parquet_bytes(pd.DataFrame({"state": ["WA"], "total": [50]}))
    )
    client.put_raw(f"{live_extra_rk}.sha256.json", b'{"ignored": true}')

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
