"""Assemble the release catalog, provenance and dry-run staging tree."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import contextlib
import json
from pathlib import Path
import shutil
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._release_clearance import pre_normalized_entry_denial
from r2_silver_intake.cli._release_common import DERIVED_FAMILY_NAMES, _fetch_live_catalog, _utc_now
from r2_silver_intake.cli._release_lineage import (
    _build_silver_lineage_sidecar,
    _extract_receipt_lineage,
    _fetch_live_lineage_entries,
    _lineage_entry_from_parts,
)
from r2_silver_intake.cli._release_merge import (
    LiveCarryForward,
    _merge_live_cluster_indexes,
    prepare_live_carry_forward,
)
from r2_silver_intake.cli._release_provenance import (
    _validate_pre_normalized_payload,
    compute_catalog_provenance_coverage,
)
from r2_silver_intake.cli._ring0_clearance import catalog_by_key
from r2_silver_intake.intake.path_safety import safe_files


def sanitize_receipt_payload(
    rec_path: Path,
    silver_r2_key: str,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    expected_md5: str | None = None,
) -> dict[str, Any]:
    """Strip local paths, assert receipt checksums match disk Parquet, and check zero leaks."""
    payload = json.loads(rec_path.read_text(encoding="utf-8"))
    for k in ("local_path", "output_path", "parquet_path", "stage_dir"):
        payload.pop(k, None)
    payload["silver_r2_key"] = silver_r2_key
    if expected_sha256 is not None:
        for field in ("parquet_sha256", "sha256"):
            if field in payload and str(payload[field]).lower() != expected_sha256.lower():
                raise ValueError(
                    f"Receipt {field} mismatch for {silver_r2_key}: "
                    f"{payload[field]} != {expected_sha256}"
                )
    if expected_size is not None:
        for field in ("size_bytes", "bytes", "parquet_bytes"):
            if field in payload and int(payload[field]) != expected_size:
                raise ValueError(
                    f"Receipt {field} mismatch for {silver_r2_key}: "
                    f"{payload[field]} != {expected_size}"
                )
    if expected_md5 is not None and "md5" in payload:
        if str(payload["md5"]).lower() != expected_md5.lower():
            raise ValueError(
                f"Receipt md5 mismatch for {silver_r2_key}: {payload['md5']} != {expected_md5}"
            )
    assert_no_private_leaks(payload, label=f"{silver_r2_key}.sha256.json")
    return payload


def build_final_silver_catalog(
    silver_v1_root: Path,
    *,
    schema_catalog_path: Path,
    audit_receipt: dict[str, Any],
    odcs_receipt: dict[str, Any] | None = None,
    pre_normalized_parquets: dict[str, Any] | None = None,
    wave_catalogs: Sequence[Path] = (),
    bucket: str = DEFAULT_RAW_BUCKET,
    lineage_entries_out: dict[str, dict[str, Any]] | None = None,
    manifest_lookup: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble leak-free ``silver_catalog.v1.json`` directly from verified disk artifacts."""
    sc_sha, sc_md5, sc_bytes = sha256_and_md5_file(schema_catalog_path)
    sc_df = pd.read_parquet(schema_catalog_path)
    route_counts = {str(k): int(v) for k, v in sc_df["route"].value_counts().items()}

    wave_meta: dict[str, Any] = {}
    for wp in wave_catalogs:
        if wp.is_file():
            doc = json.loads(wp.read_text(encoding="utf-8"))
            for sec in ("families", "derived_families"):
                for fam, frep in (doc.get(sec) or {}).items():
                    wave_meta[fam] = {k: v for k, v in frep.items() if k != "artifacts"}

    families: dict[str, dict[str, Any]] = {}
    derived_families: dict[str, dict[str, Any]] = {}
    lineage_entries: dict[str, dict[str, Any]] = {}
    total_parquets = 0
    total_rows = 0
    total_bytes = 0
    derived_parquets = 0
    derived_rows = 0
    derived_bytes = 0

    for pq_path in safe_files(silver_v1_root, "*.parquet"):
        rel = pq_path.relative_to(silver_v1_root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        silver_key = f"silver/v1/{rel}"
        sha_hex, md5_hex, sz = sha256_and_md5_file(pq_path)
        meta = pq.read_metadata(pq_path)

        is_derived = family in DERIVED_FAMILY_NAMES
        target_map = derived_families if is_derived else families
        f_entry = target_map.setdefault(
            family,
            {
                "parquet_count": 0,
                "row_count": 0,
                "parquet_bytes": 0,
                "artifacts": [],
            },
        )
        f_entry["parquet_count"] += 1
        f_entry["row_count"] += int(meta.num_rows)
        f_entry["parquet_bytes"] += int(sz)
        lineage = _extract_receipt_lineage(
            pq_path,
            silver_r2_key=silver_key,
            family=family,
            bucket=bucket,
            visibility="public",
            include_full=True,
        )
        lineage_entries[silver_key] = _lineage_entry_from_parts(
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
        assert_no_private_leaks(art_entry, label=f"catalog:{silver_key}")
        f_entry["artifacts"].append(art_entry)
        total_parquets += 1
        total_rows += int(meta.num_rows)
        total_bytes += int(sz)
        if is_derived:
            derived_parquets += 1
            derived_rows += int(meta.num_rows)
            derived_bytes += int(sz)

    for fam, winfo in wave_meta.items():
        if fam == "sqlite":
            if "tabular" in families:
                runners = families["tabular"].setdefault("pipeline_stats_by_runner", {})
                runners["sqlite"] = winfo
            continue
        target = "pdf_reports" if fam == "pdf_report" else fam
        if target in families:
            families[target]["pipeline_stats"] = winfo
        elif target in derived_families:
            derived_families[target]["pipeline_stats"] = winfo

    catalog = {
        "schema_version": "eavs_silver_catalog.v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "schema_catalog": {
            "r2_key": "manifests/schema_catalog.parquet",
            "bytes": int(sc_bytes),
            "sha256": sc_sha,
            "md5": sc_md5,
            "row_count": int(len(sc_df)),
            "route_counts": dict(sorted(route_counts.items())),
        },
        "pre_pin_blind_audit": {
            "verdict": audit_receipt["verdict"],
            "parquets_audited": int(audit_receipt["parquets_audited"]),
            "p0_failure_count": int(audit_receipt["p0_failure_count"]),
            "p1_warning_count": int(audit_receipt["p1_warning_count"]),
            "p1_warning_counts_by_gate": audit_receipt.get("p1_warning_counts_by_gate") or {},
            "seed": int(audit_receipt.get("seed") or 42),
            "blind_sample_size": int(audit_receipt.get("blind_sample_size") or 0),
        },
        "summary": {
            "total_silver_parquets": total_parquets,
            "total_silver_rows": total_rows,
            "total_silver_bytes": total_bytes,
            "families": sorted(families.keys()),
            "derived_families": sorted(derived_families.keys()),
            "derived_silver_parquets": derived_parquets,
            "derived_silver_rows": derived_rows,
            "derived_silver_bytes": derived_bytes,
        },
        "families": dict(sorted(families.items())),
        "derived_families": dict(sorted(derived_families.items())),
    }
    if odcs_receipt is not None:
        catalog["silver_odcs_quality_gate"] = {
            "verdict": str(odcs_receipt.get("verdict") or ""),
            "engine": str(odcs_receipt.get("engine") or ""),
            "targets_checked": int(odcs_receipt.get("targets_checked") or 0),
            "passed_rule_count": int(odcs_receipt.get("passed_rule_count") or 0),
            "failed_rule_count": int(odcs_receipt.get("failed_rule_count") or 0),
            "ddk_conformance_decision": str(
                (odcs_receipt.get("ddk_conformance") or {}).get("decision") or ""
            ),
        }
    if pre_normalized_parquets is not None:
        validated_pre = _validate_pre_normalized_payload(
            pre_normalized_parquets, label="silver_catalog.pre_normalized_parquets"
        )
        lookup = catalog_by_key(sc_df.to_dict("records"))
        combined_catalog: Mapping[str, Mapping[str, Any]] = lookup
        if manifest_lookup:
            merged_cat: dict[str, Mapping[str, Any]] = dict(lookup)
            for key, record in manifest_lookup.items():
                merged_cat[key] = {**record, "schema_record": merged_cat.get(key)}
            combined_catalog = merged_cat
        for item in validated_pre["entries"]:
            if reason := pre_normalized_entry_denial(
                item,
                schema_lookup=lookup,
                manifest_lookup=manifest_lookup,
                combined_catalog=combined_catalog,
            ):
                raise ValueError(f"Missing Ring-0 source clearance: {reason}")
        catalog["pre_normalized_parquets"] = validated_pre
        catalog["summary"]["pre_normalized_parquet_count"] = int(
            validated_pre["summary"]["admitted_count"]
        )
        catalog["summary"]["pre_normalized_row_count"] = int(
            validated_pre["summary"]["admitted_rows"]
        )
        catalog["summary"]["pre_normalized_bytes"] = int(validated_pre["summary"]["admitted_bytes"])
    catalog["summary"]["provenance_coverage"] = compute_catalog_provenance_coverage(catalog)
    _, _, lineage_pointer = _build_silver_lineage_sidecar(
        lineage_entries,
        catalog_r2_key="manifests/silver_catalog.v1.json",
        sidecar_r2_key="manifests/silver_lineage.v1.json",
        visibility="public",
    )
    catalog["lineage_sidecar"] = lineage_pointer
    if lineage_entries_out is not None:
        lineage_entries_out.clear()
        lineage_entries_out.update(lineage_entries)
    assert_no_private_leaks(catalog, label="silver_catalog.v1.json")
    return catalog


def _stage_dry_run_silver_tree(src_root: Path, dst_root: Path) -> None:
    """Stage checked inputs without symlinks or writes through to the source.

    Only link data Parquets, which sharding reads and unlinks. Copy mutable
    indexes, receipts and scratch files, and copy across filesystem boundaries.
    """
    files = safe_files(src_root)
    if safe_files(dst_root, missing_ok=True):
        raise ValueError("Dry-run staging directory must be empty")
    dst_root.mkdir(parents=True, exist_ok=True)
    for src in files:
        dst = dst_root / src.relative_to(src_root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix == ".parquet" and not src.name.startswith("_"):
            with contextlib.suppress(OSError):
                dst.hardlink_to(src)
                continue
        shutil.copy2(src, dst)


def _build_catalog_with_optional_live_merge(
    *,
    effective_root: Path,
    schema_catalog_path: Path,
    audit_for_catalog: dict[str, Any],
    odcs_receipt: dict[str, Any] | None,
    pre_normalized_payload: dict[str, Any] | None,
    wave_catalogs: Sequence[Path],
    bucket: str,
    release_ordinal: int,
    merge_live: bool,
    live_catalog: dict[str, Any] | None,
    existing_objects: dict[str, Any],
    staged_keys: set[str],
    staged_base_keys: set[str],
    explicit_prune_keys: set[str],
    pre_manifests: Mapping[str, Any],
    lineage_key: str,
    client: R2Client,
    workers: int,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[str], list[str]]:
    """Build catalog + lineage map, optionally carrying forward verified live state (read-only)."""
    effective_pre_normalized = pre_normalized_payload
    carry = LiveCarryForward(artifacts={}, lineage={}, exclusions={})
    merged_indexes: list[str] = []
    manifest_lookup: dict[str, dict[str, Any]] | None = None
    if merge_live and live_catalog is not None:
        prior_lineage_map = _fetch_live_lineage_entries(client, lineage_key, pre_manifests)
        schema_lookup = catalog_by_key(pd.read_parquet(schema_catalog_path).to_dict("records"))
        sources = dict(schema_lookup)
        # A neutral filename can have a permanent hold in the raw inventory.
        manifest, _ = _fetch_live_catalog(
            client, "manifests/raw_archive_manifest.v1.json", pre_manifests
        )
        if manifest is not None:
            manifest_lookup = catalog_by_key(manifest["objects"])
            for key, record in manifest_lookup.items():
                sources[key] = {**record, "schema_record": sources.get(key)}
        carry = prepare_live_carry_forward(
            live_catalog=live_catalog,
            existing_objects=existing_objects,
            staged_keys=staged_keys,
            staged_base_keys=staged_base_keys,
            explicit_prune_keys=explicit_prune_keys,
            client=client,
            bucket=bucket,
            hydrate_workers=workers,
            visibility="public",
            source_catalog=sources,
            prior_lineage_map=prior_lineage_map,
            schema_catalog=schema_lookup,
            manifest_catalog=manifest_lookup,
            include_pre_normalized=effective_pre_normalized is None,
        )
        if effective_pre_normalized is None:
            effective_pre_normalized = carry.pre_normalized_parquets
        stale_index_keys = {
            k
            for k, exc in carry.exclusions.items()
            if k.startswith("silver/v1/") and exc.get("reason") == "stale_cluster_index"
        }
        merged_indexes = _merge_live_cluster_indexes(
            effective_root,
            client=client,
            existing_objects=existing_objects,
            carried_keys=set(carry.artifacts),
            staged_keys=staged_keys,
            stale_index_keys=stale_index_keys,
        )
        carry = carry.without_rebuilt_indexes(merged_indexes)

    lineage_entries: dict[str, dict[str, Any]] = {}
    catalog = build_final_silver_catalog(
        effective_root,
        schema_catalog_path=schema_catalog_path,
        audit_receipt=audit_for_catalog,
        odcs_receipt=odcs_receipt,
        pre_normalized_parquets=effective_pre_normalized,
        wave_catalogs=wave_catalogs,
        bucket=bucket,
        lineage_entries_out=lineage_entries,
        manifest_lookup=manifest_lookup,
    )
    catalog["release_ordinal"] = release_ordinal
    if merge_live and live_catalog is not None:
        carry.apply_to(catalog, live_catalog)
        lineage_entries.update(carry.lineage)
    return catalog, lineage_entries, sorted(carry.artifacts), merged_indexes
