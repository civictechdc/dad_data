"""Silver release hydration, private lineage and dry run refusals."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from h1_fixtures import _df_to_parquet_bytes, _MockR2Client, _write_schema_catalog
import pandas as pd
import pytest

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    StreamVerificationResult,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
)
from r2_silver_intake.cli.promote_h1_ring0 import (
    PRE_NORMALIZED_SCHEMA_VERSION,
)
from r2_silver_intake.cli.publish_silver_release import (
    _extract_receipt_lineage_from_dict,
    assert_catalog_provenance_complete,
    publish_silver_private_enclave,
    publish_silver_release,
)
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION


def test_publisher_hydration_nondestructive_guards_early_prenorm_and_w4_p2_5(
    tmp_path: Path,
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
    blocked_catalog: dict[str, Any] = {"families": {}, "derived_families": {}}
    carried = pub_mod._merge_live_catalog_entries(
        blocked_catalog,
        live_catalog=live_cat_no_remap,
        existing_objects=existing,
        staged_keys=set(),
        staged_base_keys=set(),
        explicit_prune_keys=set(),
        client=client,
        hydrate_workers=1,
        visibility="public",
    )
    assert not carried
    assert not blocked_catalog["families"]
    assert blocked_catalog["carry_forward_exclusions"] == [
        {
            "silver_r2_key": rk_live,
            "family": "tabular",
            "row_count": 1,
            "reason": "silver_private_provenance",
        }
    ]

    # 4d. Oversized live receipt (res.body is None) fails explicitly!
    limit = pub_mod.LIVE_RECEIPT_CAPTURE_MAX_BYTES
    client.put_raw(rec_key, b" " * (limit + 1))
    existing = {o.key: o for o in client.list_objects(prefix="silver/v1/")}
    with pytest.raises(RuntimeError, match=f"exceeded {limit} byte capture bound"):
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
        [{"r2_key": "raw/id/a.csv", "route": "tabular"}, {"r2_key": "raw/tx/clean.parquet"}],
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
                        "license_class": "public_domain_state",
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
