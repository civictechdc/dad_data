"""Release indexing, receipt hydration and cluster checks."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from h1_fixtures import _df_to_parquet_bytes, _MockR2Client, _write_schema_catalog
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    StreamVerificationResult,
)
from r2_silver_intake.cli.promote_h1_ring0 import (
    PRE_NORMALIZED_SCHEMA_VERSION,
)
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
            {"r2_key": "raw/core-and-tier-a/eavs_2024.csv"},
            {"r2_key": "raw/fetched-tier-bc/tx/county_turnout.parquet"},
            {"r2_key": rk_raw, "license_class": "public_domain_state", "route": "tabular"},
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
                "license_class": "public_domain_federal",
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
                "license_class": "public_domain_federal",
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
