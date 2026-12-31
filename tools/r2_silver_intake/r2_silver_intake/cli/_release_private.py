"""Audit and publish the private Silver enclave."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    MAX_SINGLE_PUT_BYTES,
    R2Client,
    assert_no_private_leaks,
    sha256_and_md5_file,
    verify_etag_and_size,
)
from r2_silver_intake.cli._release_catalog import sanitize_receipt_payload
from r2_silver_intake.cli._release_common import (
    PRIVATE_ENCLAVE_CLASSIFICATION,
    _compute_staged_base_keys,
    _compute_superseded_live_keys,
    _fetch_live_catalog,
    _load_prune_keys_file,
    _normalize_etag,
    _try_build_verified_s3_cas_adapter,
    _utc_now,
)
from r2_silver_intake.cli._release_lineage import (
    _build_silver_lineage_sidecar,
    _extract_receipt_lineage,
    _fetch_live_lineage_entries,
    _hydrate_carried_forward_lineage_entries,
    _lineage_entry_from_parts,
)
from r2_silver_intake.cli._release_manifest import (
    _assert_live_catalog_unchanged,
    _commit_catalog_manifest,
    _compute_orphan_keys,
    _delete_orphan_keys,
)
from r2_silver_intake.cli._release_merge import (
    _merge_live_catalog_entries,
    _pick_family_readback_artifact,
)
from r2_silver_intake.cli._release_provenance import (
    assert_catalog_provenance_complete,
    compute_catalog_provenance_coverage,
)
from r2_silver_intake.cli._release_shards import shard_oversized_parquets
from r2_silver_intake.cli.audit_silver_outputs import (
    audit_silver_directory,
)
from r2_silver_intake.intake.path_safety import is_safe_dir, safe_files


def publish_silver_private_enclave(
    *,
    silver_private_v1_root: Path,
    out_catalog_path: Path,
    client: R2Client,
    schema_catalog_path: Path | None = None,
    audit_json_path: Path | None = None,
    workers: int = 4,
    dry_run: bool = False,
    auto_shard: bool = True,
    merge_live: bool = False,
    prune_orphans: bool = False,
    prune_keys_file: Path | None = None,
    require_s3_cas: bool = False,
    env_file: Path | None = None,
    s3_endpoint_url: str | None = None,
) -> dict[str, Any]:
    """Fail-closed publisher for private-enclave ``silver_private/v1/`` Parquets in private R2.

    Every Parquet must carry a valid `.sha256.json` receipt stamped with
    ``enclave_classification == "private_enclave_do_not_publish_public"`` and zero private
    host-path or ``silver/v1/`` prefix leaks. Publishes strictly under ``silver_private/v1/``
    plus snapshot + CAS/ETag-guarded ``manifests/silver_private_catalog.v1.json`` and verifies
    live R2 ETag/size + per-family SHA-256 readback.
    """
    if not is_safe_dir(silver_private_v1_root):
        raise FileNotFoundError("silver_private/v1 root missing")

    catalog_key = "manifests/silver_private_catalog.v1.json"
    bucket = getattr(client, "bucket", DEFAULT_RAW_BUCKET)
    account_id = getattr(client, "account_id", DEFAULT_ACCOUNT_ID)

    sharding_report: dict[str, Any] = {
        "sharded_source_count": 0,
        "total_shards_written": 0,
        "sharded_files": [],
    }
    if auto_shard:
        sharding_report = shard_oversized_parquets(silver_private_v1_root)

    priv_audit = audit_silver_directory(
        silver_private_v1_root,
        schema_catalog_path=schema_catalog_path,
        audit_json_path=audit_json_path,
        visibility="private",
        require_receipts=True,
        require_documented_provenance=True,
    )
    if priv_audit.get("verdict") != "PASS" or int(priv_audit.get("p0_failure_count", 1)) != 0:
        raise ValueError(
            f"Refusing to publish private enclave: inline private audit FAIL "
            f"(p0={priv_audit.get('p0_failure_count')}): "
            f"{(priv_audit.get('p0_failures') or [])[:3]}"
        )

    explicit_prune_keys = _load_prune_keys_file(
        prune_keys_file, allowed_prefix="silver_private/v1/"
    )

    families: dict[str, dict[str, Any]] = {}
    priv_lineage_entries: dict[str, dict[str, Any]] = {}
    upload_plan: list[tuple[Path, str, Path, bytes, str, int, str]] = []
    total_parquets = 0
    total_rows = 0
    total_bytes = 0

    for pq_path in safe_files(silver_private_v1_root, "*.parquet"):
        rel = pq_path.relative_to(silver_private_v1_root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        silver_key = f"silver_private/v1/{rel}"
        sha_hex, md5_hex, sz = sha256_and_md5_file(pq_path)
        if not dry_run and sz > MAX_SINGLE_PUT_BYTES:
            raise ValueError(
                f"Refusing to upload oversized private Parquet {silver_key} ({sz:,} bytes > "
                f"{MAX_SINGLE_PUT_BYTES:,}); run shard_oversized_parquets() before publish."
            )
        rec_path = Path(str(pq_path) + ".sha256.json")
        if not rec_path.is_file():
            raise ValueError(f"Missing .sha256.json receipt for private enclave {silver_key}")
        raw_rec = json.loads(rec_path.read_text(encoding="utf-8"))
        raw_srk = str(raw_rec.get("silver_r2_key") or "")
        if raw_srk.startswith("silver/v1/"):
            raise ValueError(
                f"Refusing to publish {silver_key}: public silver/v1/ prefix leak in receipt "
                f"silver_r2_key={raw_srk!r}"
            )
        raw_pref = str(raw_rec.get("silver_prefix") or "")
        if raw_pref.startswith("silver/v1"):
            raise ValueError(
                f"Refusing to publish {silver_key}: public silver/v1/ prefix leak in receipt "
                f"silver_prefix={raw_pref!r}"
            )
        rec_payload = sanitize_receipt_payload(
            rec_path,
            silver_key,
            expected_sha256=sha_hex,
            expected_size=sz,
            expected_md5=md5_hex,
        )
        extra = rec_payload.get("extra_meta") or {}
        enclave_cls = rec_payload.get("enclave_classification") or extra.get(
            "enclave_classification"
        )
        if enclave_cls != PRIVATE_ENCLAVE_CLASSIFICATION:
            raise ValueError(
                f"Refusing to publish {silver_key}: missing enclave_classification stamp "
                f"(got {enclave_cls!r})"
            )
        rec_payload["enclave_classification"] = PRIVATE_ENCLAVE_CLASSIFICATION
        rec_payload["silver_prefix"] = "silver_private/v1"
        assert_no_private_leaks(rec_payload, label=f"{silver_key}.sha256.json")
        rec_bytes = (json.dumps(rec_payload, indent=2, sort_keys=True) + "\n").encode("utf-8")

        meta = pq.read_metadata(pq_path)

        f_entry = families.setdefault(
            family,
            {"parquet_count": 0, "row_count": 0, "parquet_bytes": 0, "artifacts": []},
        )
        f_entry["parquet_count"] += 1
        f_entry["row_count"] += int(meta.num_rows)
        f_entry["parquet_bytes"] += int(sz)
        lineage = _extract_receipt_lineage(
            pq_path,
            silver_r2_key=silver_key,
            family=family,
            bucket=bucket,
            visibility="private",
            include_full=True,
        )
        priv_lineage_entries[silver_key] = _lineage_entry_from_parts(
            silver_r2_key=silver_key,
            receipt_r2_key=f"{silver_key}.sha256.json",
            family=family,
            lineage=lineage,
        )
        art_entry = {
            "silver_r2_key": silver_key,
            "receipt_r2_key": f"{silver_key}.sha256.json",
            "adapter_id": lineage["adapter_id"],
            "parser_version": lineage["parser_version"],
            "raw_r2_key_count": lineage["raw_r2_key_count"],
            "raw_r2_keys": lineage["raw_r2_keys"],
            "raw_r2_keys_truncated": lineage["raw_r2_keys_truncated"],
            "source_urls": lineage["source_urls"],
            "entity_grain": lineage["entity_grain"],
            "source_trust": lineage["source_trust"],
            "promoted_from_enclave_sha256": lineage["promoted_from_enclave_sha256"],
            "remapped_from_r2_key": lineage["remapped_from_r2_key"],
            "raw_input_sha256_count": lineage["raw_input_sha256_count"],
            "parquet_bytes": int(sz),
            "parquet_sha256": sha_hex,
            "parquet_md5": md5_hex,
            "row_count": int(meta.num_rows),
            "col_count": int(meta.num_columns),
        }
        assert_no_private_leaks(art_entry, label=f"private_catalog:{silver_key}")
        f_entry["artifacts"].append(art_entry)
        upload_plan.append((pq_path, silver_key, rec_path, rec_bytes, md5_hex, sz, sha_hex))
        total_parquets += 1
        total_rows += int(meta.num_rows)
        total_bytes += int(sz)

    catalog: dict[str, Any] = {
        "schema_version": "eavs_silver_private_catalog.v1",
        "enclave_classification": PRIVATE_ENCLAVE_CLASSIFICATION,
        "silver_prefix": "silver_private/v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "pre_pin_blind_audit": {
            "verdict": priv_audit["verdict"],
            "parquets_audited": int(priv_audit["parquets_audited"]),
            "p0_failure_count": int(priv_audit["p0_failure_count"]),
            "p1_warning_count": int(priv_audit["p1_warning_count"]),
        },
        "summary": {
            "total_silver_parquets": total_parquets,
            "total_silver_rows": total_rows,
            "total_silver_bytes": total_bytes,
            "families": sorted(families.keys()),
        },
        "families": dict(sorted(families.items())),
    }
    priv_lineage_key = "manifests/silver_private_lineage.v1.json"
    catalog["summary"]["provenance_coverage"] = compute_catalog_provenance_coverage(catalog)
    _, priv_lineage_bytes, priv_lineage_ptr = _build_silver_lineage_sidecar(
        priv_lineage_entries,
        catalog_r2_key=catalog_key,
        sidecar_r2_key=priv_lineage_key,
        visibility="private",
    )
    catalog["lineage_sidecar"] = priv_lineage_ptr
    assert_no_private_leaks(catalog, label="silver_private_catalog.v1.json")
    assert_catalog_provenance_complete(catalog)
    out_catalog_path.parent.mkdir(parents=True, exist_ok=True)
    out_catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_catalog_path.parent / "silver_private_lineage.v1.json").write_bytes(priv_lineage_bytes)
    if dry_run:
        return {
            "dry_run": True,
            "sharding": sharding_report,
            "lineage_sidecar": priv_lineage_ptr,
            "summary": catalog["summary"],
        }

    s3_adapter = _try_build_verified_s3_cas_adapter(
        bucket=bucket,
        account_id=account_id,
        catalog_key=catalog_key,
        env_file=env_file,
        s3_endpoint_url=s3_endpoint_url,
        require_s3_cas=require_s3_cas,
    )
    pre_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    prior_etag = (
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

    existing = {obj.key: obj for obj in client.list_objects(prefix="silver_private/v1/")}
    staged_keys = {sk for _, sk, _, _, _, _, _ in upload_plan}
    staged_base_keys = _compute_staged_base_keys(staged_keys)
    prior_catalog_bytes: bytes | None = None
    carried_forward_keys: list[str] = []
    if merge_live:
        live_catalog, prior_catalog_bytes = _fetch_live_catalog(client, catalog_key, pre_manifests)
        carried_forward_keys = _merge_live_catalog_entries(
            catalog,
            live_catalog=live_catalog,
            existing_objects=existing,
            staged_keys=staged_keys,
            staged_base_keys=staged_base_keys,
            explicit_prune_keys=explicit_prune_keys,
            client=client,
            bucket=bucket,
            hydrate_workers=workers,
            visibility="private",
        )
        prior_priv_lin = _fetch_live_lineage_entries(client, priv_lineage_key, pre_manifests)
        _hydrate_carried_forward_lineage_entries(
            family_items=sorted((catalog.get("families") or {}).items()),
            carried_keys=set(carried_forward_keys),
            lineage_entries=priv_lineage_entries,
            prior_lineage_map=prior_priv_lin,
            existing_objects=existing,
            client=client,
            bucket=bucket,
            hydrate_workers=workers,
            visibility="private",
        )
        _, priv_lineage_bytes, priv_lineage_ptr = _build_silver_lineage_sidecar(
            priv_lineage_entries,
            catalog_r2_key=catalog_key,
            sidecar_r2_key=priv_lineage_key,
            visibility="private",
        )
        catalog["lineage_sidecar"] = priv_lineage_ptr
    assert_catalog_provenance_complete(catalog)
    out_catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_catalog_path.parent / "silver_private_lineage.v1.json").write_bytes(priv_lineage_bytes)

    upload_tasks: list[tuple[str, str, Path | bytes]] = []
    expected: dict[str, tuple[int, str]] = {}
    for pq_path, silver_key, _, rec_bytes, pq_md5, pq_sz, _ in upload_plan:
        expected[silver_key] = (pq_sz, pq_md5)
        live_pq = existing.get(silver_key)
        if not (live_pq and live_pq.size == pq_sz and _normalize_etag(live_pq.etag) == pq_md5):
            upload_tasks.append(("file", silver_key, pq_path))
        rec_key = f"{silver_key}.sha256.json"
        rec_md5 = hashlib.md5(rec_bytes).hexdigest()
        expected[rec_key] = (len(rec_bytes), rec_md5)
        live_rec = existing.get(rec_key)
        if not (
            live_rec
            and live_rec.size == len(rec_bytes)
            and _normalize_etag(live_rec.etag) == rec_md5
        ):
            upload_tasks.append(("json_bytes", rec_key, rec_bytes))

    expected_catalog_keys: set[str] = set(expected.keys())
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
                    print(
                        f"[publish_silver_private] uploaded {uploaded_count}/{total_tasks}",
                        flush=True,
                    )

    post_priv = {obj.key: obj for obj in client.list_objects(prefix="silver_private/v1/")}
    missing = sorted(set(expected) - set(post_priv))
    if missing:
        raise RuntimeError(
            f"Live R2 silver_private readback missing {len(missing)} keys: {missing[:5]}"
        )
    for key, (exp_sz, exp_md5) in expected.items():
        live_obj = post_priv[key]
        verify_etag_and_size(
            key=key,
            expected_size=exp_sz,
            actual_size=live_obj.size,
            expected_etag=live_obj.etag,
            actual_md5=exp_md5,
        )

    live_priv_lin = pre_manifests.get(priv_lineage_key)
    priv_lin_needs_upload = not (
        live_priv_lin
        and live_priv_lin.size == len(priv_lineage_bytes)
        and _normalize_etag(live_priv_lin.etag) == priv_lineage_ptr["md5"]
    )
    if priv_lin_needs_upload:
        _assert_live_catalog_unchanged(
            client=client,
            s3_adapter=s3_adapter,
            catalog_key=catalog_key,
            prior_etag=prior_etag,
        )
        client.put_bytes(priv_lineage_key, priv_lineage_bytes, content_type="application/json")
        post_priv_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
        verify_etag_and_size(
            key=priv_lineage_key,
            expected_size=len(priv_lineage_bytes),
            actual_size=post_priv_manifests[priv_lineage_key].size,
            expected_etag=post_priv_manifests[priv_lineage_key].etag,
            actual_md5=priv_lineage_ptr["md5"],
        )

    commit_mode, snapshot_key, prior_snapshot_key, cat_bytes, _cat_md5 = _commit_catalog_manifest(
        client=client,
        s3_adapter=s3_adapter,
        catalog_key=catalog_key,
        catalog=catalog,
        prior_etag=prior_etag,
        prior_catalog_bytes=prior_catalog_bytes,
        pre_manifests=pre_manifests,
        label="silver_private_catalog.v1.json",
    )

    uploaded_priv_pq_keys = {key for kind, key, _ in upload_tasks if kind == "file"}
    sampled_readback: list[dict[str, Any]] = []
    for fam, f_entry in sorted(catalog["families"].items()):
        arts = f_entry.get("artifacts") or []
        first_art = _pick_family_readback_artifact(arts, newly_uploaded_keys=uploaded_priv_pq_keys)
        if first_art is None:
            continue
        res = client.stream_verify_object(
            first_art["silver_r2_key"],
            expected_size=first_art["parquet_bytes"],
            expected_etag=first_art["parquet_md5"],
        )
        if res.sha256 != first_art["parquet_sha256"]:
            raise RuntimeError(
                f"Live private readback SHA-256 mismatch for {first_art['silver_r2_key']}"
            )
        sampled_readback.append(
            {
                "family": fam,
                "r2_key": res.key,
                "bytes": res.size,
                "sha256_prefix": res.sha256[:12],
            }
        )

    superseded_keys = _compute_superseded_live_keys(
        candidate_keys=set(existing.keys()) | set(post_priv.keys()),
        staged_keys=staged_keys,
        staged_base_keys=staged_base_keys,
    )
    orphan_keys = _compute_orphan_keys(
        existing_objects=post_priv,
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
        label="publish_silver_private",
    )

    return {
        "dry_run": False,
        "commit_mode": commit_mode,
        "snapshot_r2_key": snapshot_key,
        "prior_snapshot_r2_key": prior_snapshot_key,
        "sharding": sharding_report,
        "carried_forward_count": len(carried_forward_keys),
        "pruned_orphan_keys": pruned_orphan_keys,
        "uploaded_objects": uploaded_count,
        "skipped_already_live": len(expected) - uploaded_count,
        "verified_private_objects": len(expected),
        "silver_private_catalog_bytes": len(cat_bytes),
        "sampled_family_readbacks": sampled_readback,
        "summary": catalog["summary"],
    }
