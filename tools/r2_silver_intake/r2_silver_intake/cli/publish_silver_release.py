#!/usr/bin/env python3
"""Fail-closed atomic Silver Parquet publisher & live readback verifier for private R2.

Refuses to upload until the Phase 3 pre-pin blind audit receipt passes with zero P0
failures, rebuilds clean family cluster indexes matching exact post-audit Parquet files,
uploads all Silver Parquets + leak-scrubbed `.sha256.json` receipts idempotently under
`silver/v1/`, publishes `manifests/schema_catalog.parquet` and
`manifests/silver_catalog.v1.json`, and verifies live R2 readback.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import contextlib
import hashlib
import inspect
import json
from pathlib import Path
import tempfile
from typing import Any

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    MAX_SINGLE_PUT_BYTES,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
    verify_etag_and_size,
)
from r2_silver_intake.cli._release_catalog import _build_catalog_with_optional_live_merge
from r2_silver_intake.cli._release_catalog import (
    _stage_dry_run_silver_tree as _stage_dry_run_silver_tree,
)
from r2_silver_intake.cli._release_catalog import (
    build_final_silver_catalog as build_final_silver_catalog,
)
from r2_silver_intake.cli._release_catalog import (
    sanitize_receipt_payload as sanitize_receipt_payload,
)
from r2_silver_intake.cli._release_common import (
    CLUSTER_INDEX_ADAPTER_ID as CLUSTER_INDEX_ADAPTER_ID,
)
from r2_silver_intake.cli._release_common import (
    CLUSTER_INDEX_PARSER_VERSION as CLUSTER_INDEX_PARSER_VERSION,
)
from r2_silver_intake.cli._release_common import DEFAULT_SHARD_MAX_BYTES as DEFAULT_SHARD_MAX_BYTES
from r2_silver_intake.cli._release_common import (
    DEFAULT_SHARD_TARGET_BYTES as DEFAULT_SHARD_TARGET_BYTES,
)
from r2_silver_intake.cli._release_common import DERIVED_FAMILY_NAMES as DERIVED_FAMILY_NAMES
from r2_silver_intake.cli._release_common import (
    LIVE_RECEIPT_CAPTURE_MAX_BYTES as LIVE_RECEIPT_CAPTURE_MAX_BYTES,
)
from r2_silver_intake.cli._release_common import (
    PRE_NORMALIZED_SCHEMA_VERSION as PRE_NORMALIZED_SCHEMA_VERSION,
)
from r2_silver_intake.cli._release_common import (
    PRIVATE_ENCLAVE_CLASSIFICATION as PRIVATE_ENCLAVE_CLASSIFICATION,
)
from r2_silver_intake.cli._release_common import (
    _compute_staged_base_keys,
    _compute_superseded_live_keys,
    _fetch_live_catalog,
    _load_prune_keys_file,
    _normalize_etag,
    _utc_compact,
)
from r2_silver_intake.cli._release_common import (
    _has_odcs_family_parquets as _has_odcs_family_parquets,
)
from r2_silver_intake.cli._release_common import (
    _try_build_verified_s3_cas_adapter as _try_build_verified_s3_cas_adapter,
)
from r2_silver_intake.cli._release_common import _utc_now as _utc_now
from r2_silver_intake.cli._release_lineage import _build_silver_lineage_sidecar
from r2_silver_intake.cli._release_lineage import (
    _extract_receipt_lineage as _extract_receipt_lineage,
)
from r2_silver_intake.cli._release_lineage import (
    _extract_receipt_lineage_from_dict as _extract_receipt_lineage_from_dict,
)
from r2_silver_intake.cli._release_lineage import (
    _lineage_entry_from_parts as _lineage_entry_from_parts,
)
from r2_silver_intake.cli._release_manifest import (
    _assert_live_catalog_unchanged,
    _build_release_seal,
    _commit_catalog_manifest,
    _compute_orphan_keys,
)
from r2_silver_intake.cli._release_manifest import (
    _compute_next_release_ordinal as _compute_next_release_ordinal,
)
from r2_silver_intake.cli._release_manifest import _delete_orphan_keys as _delete_orphan_keys
from r2_silver_intake.cli._release_merge import (
    _merge_live_catalog_entries as _merge_live_catalog_entries,
)
from r2_silver_intake.cli._release_merge import _merge_live_cluster_indexes
from r2_silver_intake.cli._release_merge import (
    _pick_family_readback_artifact as _pick_family_readback_artifact,
)
from r2_silver_intake.cli._release_merge import (
    _verify_cluster_index_parquet as _verify_cluster_index_parquet,
)
from r2_silver_intake.cli._release_private import (
    publish_silver_private_enclave as publish_silver_private_enclave,
)
from r2_silver_intake.cli._release_provenance import (
    _is_table_artifact_documented as _is_table_artifact_documented,
)
from r2_silver_intake.cli._release_provenance import (
    _iter_catalog_family_entries,
    _load_and_validate_pre_normalized_index,
)
from r2_silver_intake.cli._release_provenance import (
    _validate_pre_normalized_payload as _validate_pre_normalized_payload,
)
from r2_silver_intake.cli._release_provenance import (
    assert_catalog_provenance_complete as assert_catalog_provenance_complete,
)
from r2_silver_intake.cli._release_provenance import (
    compute_catalog_provenance_coverage as compute_catalog_provenance_coverage,
)
from r2_silver_intake.cli._release_shards import rebuild_cluster_indexes as rebuild_cluster_indexes
from r2_silver_intake.cli._release_shards import (
    shard_oversized_parquets as shard_oversized_parquets,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    audit_silver_directory,
    check_schema_catalog_no_leaks,
)
from r2_silver_intake.intake.path_safety import run_checked_cli, safe_files
from r2_silver_intake.intake.silver_odcs_gate import (
    run_silver_odcs_quality_gate,
)


def _call_audit_silver_directory(
    silver_root: Path,
    *,
    schema_catalog_path: Path | None = None,
    audit_json_path: Path | None = None,
    visibility: str = "public",
    require_receipts: bool = False,
    require_documented_provenance: bool | None = None,
) -> dict[str, Any]:
    """Call ``audit_silver_directory`` passing Wave 2C kwargs only when supported."""
    params = inspect.signature(audit_silver_directory).parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {
        "schema_catalog_path": schema_catalog_path,
        "audit_json_path": audit_json_path,
    }
    if "visibility" in params or has_var_kw:
        kwargs["visibility"] = visibility
    if "require_receipts" in params or has_var_kw:
        kwargs["require_receipts"] = require_receipts
    if require_documented_provenance is not None and (
        "require_documented_provenance" in params or has_var_kw
    ):
        kwargs["require_documented_provenance"] = require_documented_provenance
    return audit_silver_directory(silver_root, **kwargs)


def publish_silver_release(
    *,
    silver_v1_root: Path,
    schema_catalog_path: Path,
    audit_receipt_path: Path | None = None,
    audit_json_path: Path | None = None,
    out_catalog_path: Path,
    client: R2Client,
    invalid_audit_path: Path | None = None,
    pre_normalized_index_path: Path | None = None,
    wave_catalogs: Sequence[Path] = (),
    workers: int = 4,
    dry_run: bool = False,
    auto_shard: bool = True,
    auto_rebuild_indexes: bool = True,
    run_odcs_gate: bool = True,
    merge_live: bool = False,
    prune_orphans: bool = False,
    prune_keys_file: Path | None = None,
    require_s3_cas: bool = False,
    env_file: Path | None = None,
    s3_endpoint_url: str | None = None,
    require_documented_provenance: bool | None = None,
) -> dict[str, Any]:
    """Gate on inline audit + ODCS quality gate, upload Silver Parquets + snapshot/CAS catalog."""
    if not dry_run and require_documented_provenance is False:
        raise ValueError("Refusing live Silver publish with require_documented_provenance=False.")
    enforce_provenance = (
        True
        if not dry_run
        else (
            pre_normalized_index_path is not None
            if require_documented_provenance is None
            else bool(require_documented_provenance)
        )
    )
    audit_require_prov: bool | None = True if enforce_provenance else require_documented_provenance
    catalog_key = "manifests/silver_catalog.v1.json"
    bucket = getattr(client, "bucket", DEFAULT_RAW_BUCKET)
    account_id = getattr(client, "account_id", DEFAULT_ACCOUNT_ID)

    # 1. Optional external audit receipt pre-check (preserved negative-control order).
    external_audit: dict[str, Any] | None = None
    if audit_receipt_path is not None:
        external_audit = json.loads(audit_receipt_path.read_text(encoding="utf-8"))
        if (
            external_audit.get("verdict") != "PASS"
            or int(external_audit.get("p0_failure_count", 1)) != 0
        ):
            raise ValueError(
                "Refusing to publish Silver release: "
                f"audit verdict={external_audit.get('verdict')!r}, "
                f"p0_failure_count={external_audit.get('p0_failure_count')!r}"
            )

    # 2. schema_catalog.parquet private leak guard (preserved negative-control order).
    sc_leaks = check_schema_catalog_no_leaks(schema_catalog_path)
    if sc_leaks:
        raise ValueError(
            f"Refusing to publish schema_catalog.parquet with private leaks: {sc_leaks[:3]}"
        )

    # 2b. Validate optional prune-keys & pre-normalized index BEFORE mutating disk.
    explicit_prune_keys = _load_prune_keys_file(prune_keys_file, allowed_prefix="silver/v1/")
    pre_normalized_payload: dict[str, Any] | None = (
        _load_and_validate_pre_normalized_index(pre_normalized_index_path)
        if pre_normalized_index_path is not None
        else None
    )

    # Simulate dry-run --merge-live in an isolated temp directory so silver_v1_root
    # is never mutated and zero R2 writes/deletes are performed.
    lineage_key = "manifests/silver_lineage.v1.json"
    with contextlib.ExitStack() as stack:
        effective_root = silver_v1_root
        if dry_run and merge_live:
            sim_td = stack.enter_context(
                tempfile.TemporaryDirectory(prefix="silver_dry_run_merge_")
            )
            effective_root = Path(sim_td).resolve(strict=True) / "silver_v1"
            _stage_dry_run_silver_tree(silver_v1_root, effective_root)

        # 3. Auto-shard oversized Parquets and rebuild family cluster indexes.
        sharding_report: dict[str, Any] = {
            "sharded_source_count": 0,
            "total_shards_written": 0,
            "sharded_files": [],
        }
        if auto_shard:
            sharding_report = shard_oversized_parquets(effective_root)
        rebuilt: dict[str, int] = {}
        if auto_rebuild_indexes:
            rebuilt = rebuild_cluster_indexes(effective_root, bucket=bucket)

        # 4. Inline visibility-aware blind audit.
        inline_audit = _call_audit_silver_directory(
            effective_root,
            schema_catalog_path=schema_catalog_path,
            audit_json_path=audit_json_path,
            visibility="public",
            require_receipts=(not dry_run) or enforce_provenance,
            require_documented_provenance=audit_require_prov,
        )
        if (
            inline_audit.get("verdict") != "PASS"
            or int(inline_audit.get("p0_failure_count", 1)) != 0
        ):
            raise ValueError(
                f"Refusing to publish Silver release: inline public audit FAIL "
                f"(p0={inline_audit.get('p0_failure_count')}): "
                f"{(inline_audit.get('p0_failures') or [])[:3]}"
            )

        # 5. Inline Silver ODCS v3.2.0 quality gate when canonical ODCS families are present.
        odcs_receipt: dict[str, Any] | None = None
        if run_odcs_gate and _has_odcs_family_parquets(effective_root):
            odcs_receipt = run_silver_odcs_quality_gate(effective_root, require_all_families=False)
            if odcs_receipt.get("verdict") != "PASS":
                raise ValueError(
                    f"Refusing to publish Silver release: Silver ODCS quality gate FAIL "
                    f"(failed_rules={odcs_receipt.get('failed_rule_count')}): "
                    f"{(odcs_receipt.get('failures') or [])[:3]}"
                )

        audit_for_catalog = inline_audit

        if dry_run:
            dry_pre_manifests: dict[str, Any] = {}
            dry_existing: dict[str, Any] = {}
            dry_live_catalog: dict[str, Any] | None = None
            dry_staged_keys: set[str] = set()
            dry_staged_base_keys: set[str] = set()
            dry_merged_index_families: list[str] = []
            dry_release_ordinal = 1
            if merge_live:
                dry_pre_manifests = {
                    obj.key: obj for obj in client.list_objects(prefix="manifests/")
                }
                dry_existing = {obj.key: obj for obj in client.list_objects(prefix="silver/v1/")}
                dry_staged_keys = {
                    f"silver/v1/{p.relative_to(effective_root).as_posix()}"
                    for p in safe_files(effective_root, "*.parquet")
                }
                dry_staged_base_keys = _compute_staged_base_keys(dry_staged_keys)
                if catalog_key in dry_pre_manifests:
                    dry_live_catalog, _ = _fetch_live_catalog(
                        client, catalog_key, dry_pre_manifests
                    )
                dry_merged_index_families = _merge_live_cluster_indexes(
                    effective_root,
                    client=client,
                    existing_objects=dry_existing,
                    staged_keys=dry_staged_keys,
                    staged_base_keys=dry_staged_base_keys,
                    explicit_prune_keys=explicit_prune_keys,
                )
                dry_release_ordinal = _compute_next_release_ordinal(
                    dry_pre_manifests, dry_live_catalog
                )

            catalog, lineage_entries_dry, dry_carried_keys = (
                _build_catalog_with_optional_live_merge(
                    effective_root=effective_root,
                    schema_catalog_path=schema_catalog_path,
                    audit_for_catalog=audit_for_catalog,
                    odcs_receipt=odcs_receipt,
                    pre_normalized_payload=pre_normalized_payload,
                    wave_catalogs=wave_catalogs,
                    bucket=bucket,
                    release_ordinal=dry_release_ordinal,
                    merge_live=merge_live,
                    live_catalog=dry_live_catalog,
                    existing_objects=dry_existing,
                    staged_keys=dry_staged_keys,
                    staged_base_keys=dry_staged_base_keys,
                    explicit_prune_keys=explicit_prune_keys,
                    pre_manifests=dry_pre_manifests,
                    lineage_key=lineage_key,
                    client=client,
                    workers=workers,
                )
            )
            _, lineage_bytes_dry, lineage_ptr_dry = _build_silver_lineage_sidecar(
                lineage_entries_dry,
                catalog_r2_key=catalog_key,
                sidecar_r2_key=lineage_key,
                visibility="public",
            )
            catalog["lineage_sidecar"] = lineage_ptr_dry
            if enforce_provenance:
                assert_catalog_provenance_complete(catalog)
            catalog_text = json.dumps(catalog, indent=2, sort_keys=True) + "\n"
            out_catalog_path.parent.mkdir(parents=True, exist_ok=True)
            out_catalog_path.write_text(catalog_text, encoding="utf-8")
            out_lineage_path = out_catalog_path.parent / "silver_lineage.v1.json"
            out_lineage_path.write_bytes(lineage_bytes_dry)
            cat_sha_preview = hashlib.sha256(catalog_text.encode("utf-8")).hexdigest()
            seal_preview = _build_release_seal(
                catalog=catalog,
                catalog_r2_key=catalog_key,
                catalog_sha256=cat_sha_preview,
                release_ordinal=dry_release_ordinal,
                snapshot_r2_key=None,
                prior_snapshot_r2_key=None,
                label="silver_release.seal.preview.json",
            )
            return {
                "dry_run": True,
                "merge_live": bool(merge_live),
                "release_ordinal": dry_release_ordinal,
                "sharding": sharding_report,
                "rebuilt_indexes": rebuilt,
                "merged_index_families": dry_merged_index_families,
                "carried_forward_count": len(dry_carried_keys),
                "odcs_gate": catalog.get("silver_odcs_quality_gate"),
                "lineage_sidecar": lineage_ptr_dry,
                "seal_preview": seal_preview,
                "summary": catalog["summary"],
            }

    # Capture live manifest/ETag state and optional S3-CAS adapter before uploading.
    s3_adapter = _try_build_verified_s3_cas_adapter(
        bucket=bucket,
        account_id=account_id,
        catalog_key=catalog_key,
        env_file=env_file,
        s3_endpoint_url=s3_endpoint_url,
        require_s3_cas=require_s3_cas,
    )
    pre_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    prior_etag: str | None = (
        str(pre_manifests[catalog_key].etag).strip() or None
        if catalog_key in pre_manifests
        else None
    )
    if s3_adapter is not None:
        try:
            raw_etag = s3_adapter.head_object(catalog_key).get("etag")
            prior_etag = str(raw_etag).strip() or None if raw_etag is not None else None
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-OBJECT-MISSING" or "CATALOG-OBJECT-MISSING" in str(exc):
                prior_etag = None
            else:
                raise

    existing = {obj.key: obj for obj in client.list_objects(prefix="silver/v1/")}
    staged_keys = {
        f"silver/v1/{p.relative_to(silver_v1_root).as_posix()}"
        for p in safe_files(silver_v1_root, "*.parquet")
    }
    staged_base_keys = _compute_staged_base_keys(staged_keys)

    live_catalog: dict[str, Any] | None = None
    prior_catalog_bytes: bytes | None = None
    merged_index_families: list[str] = []
    if catalog_key in pre_manifests:
        live_catalog, prior_catalog_bytes = _fetch_live_catalog(client, catalog_key, pre_manifests)
    if merge_live:
        merged_index_families = _merge_live_cluster_indexes(
            silver_v1_root,
            client=client,
            existing_objects=existing,
            staged_keys=staged_keys,
            staged_base_keys=staged_base_keys,
            explicit_prune_keys=explicit_prune_keys,
        )

    release_ordinal = _compute_next_release_ordinal(pre_manifests, live_catalog)

    catalog, lineage_entries_live, carried_forward_keys = _build_catalog_with_optional_live_merge(
        effective_root=silver_v1_root,
        schema_catalog_path=schema_catalog_path,
        audit_for_catalog=audit_for_catalog,
        odcs_receipt=odcs_receipt,
        pre_normalized_payload=pre_normalized_payload,
        wave_catalogs=wave_catalogs,
        bucket=bucket,
        release_ordinal=release_ordinal,
        merge_live=merge_live,
        live_catalog=live_catalog,
        existing_objects=existing,
        staged_keys=staged_keys,
        staged_base_keys=staged_base_keys,
        explicit_prune_keys=explicit_prune_keys,
        pre_manifests=pre_manifests,
        lineage_key=lineage_key,
        client=client,
        workers=workers,
    )

    _, lineage_bytes, lineage_pointer = _build_silver_lineage_sidecar(
        lineage_entries_live,
        catalog_r2_key=catalog_key,
        sidecar_r2_key=lineage_key,
        visibility="public",
    )
    catalog["lineage_sidecar"] = lineage_pointer
    assert_catalog_provenance_complete(catalog)

    out_catalog_path.parent.mkdir(parents=True, exist_ok=True)
    out_catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_catalog_path.parent / "silver_lineage.v1.json").write_bytes(lineage_bytes)

    # Build upload plan: every staged Parquet + sanitized receipt under silver/v1/
    upload_tasks: list[tuple[str, str, Path | bytes]] = []
    expected_silver: dict[str, tuple[int, str]] = {}

    for pq_path in safe_files(silver_v1_root, "*.parquet"):
        rel = pq_path.relative_to(silver_v1_root).as_posix()
        silver_key = f"silver/v1/{rel}"
        pq_sha, pq_md5, pq_sz = sha256_and_md5_file(pq_path)
        if pq_sz > MAX_SINGLE_PUT_BYTES:
            raise ValueError(
                f"Refusing to upload oversized Parquet {silver_key} ({pq_sz:,} bytes > "
                f"{MAX_SINGLE_PUT_BYTES:,}); run shard_oversized_parquets() before publish."
            )
        expected_silver[silver_key] = (pq_sz, pq_md5)
        live_pq = existing.get(silver_key)
        if not (live_pq and live_pq.size == pq_sz and _normalize_etag(live_pq.etag) == pq_md5):
            upload_tasks.append(("file", silver_key, pq_path))

        rec_path = Path(str(pq_path) + ".sha256.json")
        if rec_path.is_file():
            rec_key = f"{silver_key}.sha256.json"
            rec_payload = sanitize_receipt_payload(
                rec_path,
                silver_key,
                expected_sha256=pq_sha,
                expected_size=pq_sz,
                expected_md5=pq_md5,
            )
            rec_bytes = (json.dumps(rec_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
            rec_md5 = hashlib.md5(rec_bytes).hexdigest()
            expected_silver[rec_key] = (len(rec_bytes), rec_md5)
            live_rec = existing.get(rec_key)
            if not (
                live_rec
                and live_rec.size == len(rec_bytes)
                and _normalize_etag(live_rec.etag) == rec_md5
            ):
                upload_tasks.append(("json_bytes", rec_key, rec_bytes))

    # Include carried-forward live artifacts in expected keys so orphan pruning never touches them.
    expected_catalog_keys: set[str] = set(expected_silver.keys())
    for art_key in carried_forward_keys:
        expected_catalog_keys.add(art_key)
        rec_key = f"{art_key}.sha256.json"
        if rec_key in existing:
            expected_catalog_keys.add(rec_key)

    uploaded_count = 0
    total_tasks = len(upload_tasks)

    def _do_upload(task: tuple[str, str, Path | bytes]) -> str:
        kind, key, payload = task
        if kind == "file":
            assert isinstance(payload, Path)
            client.put_file(key, payload, content_type="application/octet-stream")
        else:
            assert isinstance(payload, bytes)
            client.put_bytes(key, payload, content_type="application/json")
        return key

    if upload_tasks:
        max_w = max(1, min(int(workers), total_tasks))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_do_upload, t) for t in upload_tasks]
            for fut in as_completed(futs):
                fut.result()
                uploaded_count += 1
                if (
                    uploaded_count == 1
                    or uploaded_count % 100 == 0
                    or uploaded_count == total_tasks
                ):
                    print(f"[publish_silver] uploaded {uploaded_count}/{total_tasks}", flush=True)

    # Verify uploaded Silver objects exist with matching size/ETag BEFORE touching live manifests.
    post_silver = {obj.key: obj for obj in client.list_objects(prefix="silver/v1/")}
    missing_silver = sorted(set(expected_silver) - set(post_silver))
    if missing_silver:
        raise RuntimeError(
            f"Live R2 Silver readback missing {len(missing_silver)} keys: {missing_silver[:5]}"
        )
    for key, (exp_sz, exp_md5) in expected_silver.items():
        live_obj = post_silver[key]
        verify_etag_and_size(
            key=key,
            expected_size=exp_sz,
            actual_size=live_obj.size,
            expected_etag=live_obj.etag,
            actual_md5=exp_md5,
        )

    # Check whether supporting live manifests need uploading; skip redundant identical uploads.
    sc_sha, sc_md5, sc_sz = sha256_and_md5_file(schema_catalog_path)
    live_sc = pre_manifests.get("manifests/schema_catalog.parquet")
    sc_needs_upload = not (
        live_sc and live_sc.size == sc_sz and _normalize_etag(live_sc.etag) == sc_md5
    )

    inv_payload: Any = None
    inv_bytes: bytes | None = None
    inv_md5 = ""
    inv_needs_upload = False
    if invalid_audit_path is not None and invalid_audit_path.is_file():
        inv_payload = json.loads(invalid_audit_path.read_text(encoding="utf-8"))
        assert_no_private_leaks(inv_payload, label="raw_invalid_data_audit.v1.json")
        inv_bytes = (json.dumps(inv_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        inv_md5 = hashlib.md5(inv_bytes).hexdigest()
        live_inv = pre_manifests.get("manifests/raw_invalid_data_audit.v1.json")
        inv_needs_upload = not (
            live_inv
            and live_inv.size == len(inv_bytes)
            and _normalize_etag(live_inv.etag) == inv_md5
        )

    live_lin = pre_manifests.get(lineage_key)
    lin_needs_upload = not (
        live_lin
        and live_lin.size == len(lineage_bytes)
        and _normalize_etag(live_lin.etag) == lineage_pointer["md5"]
    )
    # Guard live catalog state BEFORE mutating any supporting live manifest.
    if sc_needs_upload or inv_needs_upload or lin_needs_upload:
        _assert_live_catalog_unchanged(
            client=client,
            s3_adapter=s3_adapter,
            catalog_key=catalog_key,
            prior_etag=prior_etag,
        )
        if sc_needs_upload:
            sc_sha, sc_md5, sc_sz = client.put_file(
                "manifests/schema_catalog.parquet",
                schema_catalog_path,
                content_type="application/octet-stream",
            )
        if inv_needs_upload:
            inv_bytes = client.put_json("manifests/raw_invalid_data_audit.v1.json", inv_payload)
            inv_md5 = hashlib.md5(inv_bytes).hexdigest()
        if lin_needs_upload:
            client.put_bytes(lineage_key, lineage_bytes, content_type="application/json")

        post_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
        verify_etag_and_size(
            key="manifests/schema_catalog.parquet",
            expected_size=sc_sz,
            actual_size=post_manifests["manifests/schema_catalog.parquet"].size,
            expected_etag=post_manifests["manifests/schema_catalog.parquet"].etag,
            actual_md5=sc_md5,
        )
        if inv_bytes is not None:
            verify_etag_and_size(
                key="manifests/raw_invalid_data_audit.v1.json",
                expected_size=len(inv_bytes),
                actual_size=post_manifests["manifests/raw_invalid_data_audit.v1.json"].size,
                expected_etag=post_manifests["manifests/raw_invalid_data_audit.v1.json"].etag,
                actual_md5=inv_md5,
            )
        if lin_needs_upload:
            verify_etag_and_size(
                key=lineage_key,
                expected_size=len(lineage_bytes),
                actual_size=post_manifests[lineage_key].size,
                expected_etag=post_manifests[lineage_key].etag,
                actual_md5=lineage_pointer["md5"],
            )

    # Dual-mode prior archive + immutable snapshot + live catalog commit.
    commit_mode, snapshot_key, prior_snapshot_key, cat_bytes, _cat_md5 = _commit_catalog_manifest(
        client=client,
        s3_adapter=s3_adapter,
        catalog_key=catalog_key,
        catalog=catalog,
        prior_etag=prior_etag,
        prior_catalog_bytes=prior_catalog_bytes,
        pre_manifests=pre_manifests,
        label="silver_catalog.v1.json",
    )

    # Emit monotonic detached sibling release seal after catalog commit + verify live readback.
    cat_sha = hashlib.sha256(cat_bytes).hexdigest()
    seal_key = f"manifests/seals/silver_release.{release_ordinal:06d}.{_utc_compact()}.seal.json"
    if seal_key in pre_manifests:
        seal_key = (
            f"manifests/seals/silver_release.{release_ordinal:06d}."
            f"{_utc_compact()}.{cat_sha[:8]}.seal.json"
        )
    seal_payload = _build_release_seal(
        catalog=catalog,
        catalog_r2_key=catalog_key,
        catalog_sha256=cat_sha,
        release_ordinal=release_ordinal,
        snapshot_r2_key=snapshot_key,
        prior_snapshot_r2_key=prior_snapshot_key,
        label=seal_key,
    )
    seal_bytes = client.put_json(seal_key, seal_payload)
    seal_sha = hashlib.sha256(seal_bytes).hexdigest()
    seal_md5 = hashlib.md5(seal_bytes).hexdigest()
    seal_readback = client.stream_verify_object(
        seal_key,
        expected_size=len(seal_bytes),
        expected_etag=seal_md5,
    )
    if seal_readback.sha256 != seal_sha:
        raise RuntimeError(
            f"Live seal readback SHA-256 mismatch for {seal_key}: "
            f"{seal_readback.sha256} != {seal_sha}"
        )

    # Stream-verify 1 newly-uploaded (or fallback first) live Silver Parquet per family from R2!
    uploaded_pq_keys = {key for kind, key, _ in upload_tasks if kind == "file"}
    sampled_readback: list[dict[str, Any]] = []
    for fam, f_entry in _iter_catalog_family_entries(catalog):
        arts = f_entry.get("artifacts") or []
        first_art = _pick_family_readback_artifact(arts, newly_uploaded_keys=uploaded_pq_keys)
        if first_art is None:
            continue
        res = client.stream_verify_object(
            first_art["silver_r2_key"],
            expected_size=first_art["parquet_bytes"],
            expected_etag=first_art["parquet_md5"],
        )
        if res.sha256 != first_art["parquet_sha256"]:
            raise RuntimeError(f"Live readback SHA-256 mismatch for {first_art['silver_r2_key']}")
        sampled_readback.append(
            {
                "family": fam,
                "r2_key": res.key,
                "bytes": res.size,
                "sha256_prefix": res.sha256[:12],
            }
        )

    # Delete orphaned/superseded keys STRICTLY AFTER snapshot + live catalog commit succeed.
    superseded_keys = _compute_superseded_live_keys(
        candidate_keys=set(existing.keys()) | set(post_silver.keys()),
        staged_keys=staged_keys,
        staged_base_keys=staged_base_keys,
    )
    orphan_keys = _compute_orphan_keys(
        existing_objects=post_silver,
        expected_keys=expected_catalog_keys,
        superseded_keys=superseded_keys,
        explicit_prune_keys=explicit_prune_keys,
        merge_live=merge_live,
        prune_orphans=prune_orphans,
    )
    pruned_orphan_keys = _delete_orphan_keys(
        client,
        orphan_keys,
        workers=workers,
        label="publish_silver",
    )

    return {
        "dry_run": False,
        "commit_mode": commit_mode,
        "release_ordinal": release_ordinal,
        "seal_r2_key": seal_key,
        "snapshot_r2_key": snapshot_key,
        "prior_snapshot_r2_key": prior_snapshot_key,
        "sharding": sharding_report,
        "rebuilt_indexes": rebuilt,
        "merged_index_families": merged_index_families,
        "carried_forward_count": len(carried_forward_keys),
        "pruned_orphan_keys": pruned_orphan_keys,
        "odcs_gate": catalog.get("silver_odcs_quality_gate"),
        "uploaded_objects": uploaded_count,
        "skipped_already_live": len(expected_silver) - uploaded_count,
        "verified_silver_objects": len(expected_silver),
        "schema_catalog_sha256": sc_sha,
        "silver_catalog_bytes": len(cat_bytes),
        "sampled_family_readbacks": sampled_readback,
        "summary": catalog["summary"],
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--silver-root", type=Path, required=True)
    p.add_argument("--schema-catalog", type=Path, required=True)
    p.add_argument("--audit-receipt", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--out-catalog", type=Path, required=True)
    p.add_argument("--silver-private-root", type=Path, default=None)
    p.add_argument("--out-private-catalog", type=Path, default=None)
    p.add_argument("--invalid-audit", type=Path, default=None)
    p.add_argument("--pre-normalized-index", type=Path, default=None)
    p.add_argument("--wave-catalog", type=Path, action="append", default=[])
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument("--s3-endpoint-url", default=None)
    p.add_argument("--require-s3-cas", action="store_true")
    p.add_argument("--merge-live", action="store_true")
    p.add_argument("--prune-orphans", action="store_true")
    p.add_argument("--prune-keys-file", type=Path, default=None)
    p.add_argument("--private-prune-keys-file", type=Path, default=None)
    p.add_argument("--no-auto-shard", action="store_true")
    p.add_argument("--no-auto-rebuild-indexes", action="store_true")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max-rps", type=float, default=3.5)
    p.add_argument("--dry-run", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        max_rps=float(args.max_rps),
    )
    result = publish_silver_release(
        silver_v1_root=args.silver_root,
        schema_catalog_path=args.schema_catalog,
        audit_receipt_path=args.audit_receipt,
        audit_json_path=args.audit_json,
        out_catalog_path=args.out_catalog,
        client=client,
        invalid_audit_path=args.invalid_audit,
        pre_normalized_index_path=args.pre_normalized_index,
        wave_catalogs=args.wave_catalog,
        workers=args.workers,
        dry_run=args.dry_run,
        auto_shard=not args.no_auto_shard,
        auto_rebuild_indexes=not args.no_auto_rebuild_indexes,
        merge_live=args.merge_live,
        prune_orphans=args.prune_orphans,
        prune_keys_file=args.prune_keys_file,
        require_s3_cas=args.require_s3_cas,
        env_file=args.env_file,
        s3_endpoint_url=args.s3_endpoint_url,
    )
    if args.silver_private_root is not None:
        priv_out = args.out_private_catalog or (
            args.out_catalog.parent / "silver_private_catalog.v1.json"
        )
        result["silver_private"] = publish_silver_private_enclave(
            silver_private_v1_root=args.silver_private_root,
            out_catalog_path=priv_out,
            client=client,
            schema_catalog_path=args.schema_catalog,
            audit_json_path=args.audit_json,
            workers=args.workers,
            dry_run=args.dry_run,
            auto_shard=not args.no_auto_shard,
            merge_live=args.merge_live,
            prune_orphans=args.prune_orphans,
            prune_keys_file=args.private_prune_keys_file,
            require_s3_cas=args.require_s3_cas,
            env_file=args.env_file,
            s3_endpoint_url=args.s3_endpoint_url,
        )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    run_checked_cli(main)
