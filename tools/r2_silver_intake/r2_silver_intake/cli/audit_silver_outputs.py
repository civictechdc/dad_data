#!/usr/bin/env python3
"""Deterministic Phase 3 pre-pin blind audit & 8-rule DRY Universal Detector for Silver releases.

Uses ``ThreadPoolExecutor(8)`` with O(1) Parquet footer inspection + bounded 5-row peeks
and streaming row-group projections so 8,000+ file releases audit in seconds under bounded
RAM while enforcing unified single-owner predicates across all 8 ``INVARIANT_SPECS`` rules:
1. ``pii_and_visibility_isolation`` (P0)
2. ``banner_and_header_integrity`` (P0/P1)
3. ``cvr_meta_and_value_hygiene`` (P0/P1)
4. ``multi_row_json_blob_gate`` (P0/P1)
5. ``receipt_truncation_and_gaps`` (P0/P1)
6. ``geo_state_consistency`` (P0/P1)
7. ``cluster_fragmentation_and_dedup`` (P1)
8. ``null_masking_sentinels_and_derived`` (P0/P1)
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks, find_forbidden_tokens
from r2_silver_intake.cli._audit_context import (
    _CONTROL_PLANE_INDEX_FILENAMES,
    _SHARD_NAME_RE,
    ParquetInspectContext,
    _is_cluster_index_filename,
    _matching_overrides,
    _read_head_rows,
    _resolve_family,
    _sample_rows_from_parquet,
)
from r2_silver_intake.cli._audit_context import AuditVisibility as AuditVisibility
from r2_silver_intake.cli._audit_context import _contains_silver_private as _contains_silver_private
from r2_silver_intake.cli._audit_context import (
    _has_valid_promoted_enclave_sha256 as _has_valid_promoted_enclave_sha256,
)
from r2_silver_intake.cli._audit_context import (
    _is_headerless_data_as_header as _is_headerless_data_as_header,
)
from r2_silver_intake.cli._audit_context import (
    _is_string_like_arrow_type as _is_string_like_arrow_type,
)
from r2_silver_intake.cli._audit_context import (
    _requires_documented_provenance_for_rel as _requires_documented_provenance_for_rel,
)
from r2_silver_intake.cli._audit_derived import _check_derived_family as _check_derived_family
from r2_silver_intake.cli._audit_derived import _is_derived_count_column as _is_derived_count_column
from r2_silver_intake.cli._audit_derived import (
    _small_cell_mask_and_array as _small_cell_mask_and_array,
)
from r2_silver_intake.cli._audit_election import (
    _BALLOT_ID_COOCCUR_COLS,
    _FORBIDDEN_CVR_BALLOT_COLS,
    _INVALID_RAW_KEY_SEG_RE,
    _check_cvr_family,
    _check_enr_family,
    _check_geojson_family,
)
from r2_silver_intake.cli._audit_receipts import (
    _collect_receipt_source_keys,
    _is_verified_la_vsap_codebook_receipt,
    _load_receipt_payload,
    _validate_receipt_payload,
    _verified_s1_remap_directive,
)
from r2_silver_intake.cli._audit_tabular import (
    _FORBIDDEN_PRIVATE_TABULAR_BALLOT_COLS,
    _check_tabular_family,
)
from r2_silver_intake.cli._ring0_clearance import (
    catalog_by_key,
    promotion_block,
    public_denial,
    referenced_keys,
    resolve_source_catalog_entry,
)
from r2_silver_intake.cli._source_keys import InvalidSourceKey, source_id
from r2_silver_intake.cli.normalize_r2_silver import _PROVENANCE_COLS
from r2_silver_intake.cli.probe_r2_archive import load_extra_quarantine_keys
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_ENCRYPTED_ARCHIVE_KEYS,
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MIRROR_INNER_DUPLICATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    KNOWN_OPAQUE_UUID_ENR_KEYS,
    lookup_known_encrypted_archive_entry,
    lookup_known_mirror_entry,
    strip_part_suffix,
)
from r2_silver_intake.intake.overrides import (
    IntakeOverride,
    load_intake_overrides,
)
from r2_silver_intake.intake.path_safety import run_checked_cli, safe_files
from r2_silver_intake.intake.pii_policy import has_individual_pii
from r2_silver_intake.intake.registry import canonical_header_sig

INVARIANT_SPECS: tuple[tuple[str, str, str], ...] = (
    (
        "pii_and_visibility_isolation",
        "P0",
        "Unified PII columns, SSN values, license, enclave stamp & prefix isolation.",
    ),
    (
        "banner_and_header_integrity",
        "P0/P1",
        "Placeholder/banner headers, Row-0 inversion, 64-hex checksum tokens, headerless & UTF-16.",
    ),
    (
        "cvr_meta_and_value_hygiene",
        "P0/P1",
        "CVR metadata-as-contest, newlines, blank ENR choice_name & numeric selection >=5%.",
    ),
    (
        "multi_row_json_blob_gate",
        "P0/P1",
        "Unexploded oversized JSON blobs on 1-row (P0) and <=500-row (P1) tabular outputs.",
    ),
    (
        "receipt_truncation_and_gaps",
        "P0/P1",
        "Receipt conservation, bad_rows, member counts, exceeded_transfer_limit & cliffs.",
    ),
    (
        "geo_state_consistency",
        "P0/P1",
        "State/mirror quarantine, geo_state_consistency cross-state check & GeoJSON coords/bbox.",
    ),
    (
        "cluster_fragmentation_and_dedup",
        "P1",
        "O(F) footer schema-hash fragmentation and duplicate raw-SHA cluster rollup.",
    ),
    (
        "null_masking_sentinels_and_derived",
        "P0/P1",
        "Empty-string null masking, Excel formula literals, ENR conservation & derived Gate-6.",
    ),
)

_PRIVATE_HARD_BLOCK_VERDICTS: frozenset[str] = frozenset(
    {"MISLABELED_STATE", "MISLABELED_CYCLE", "EMPTY_OR_CORRUPT"}
)
_EXTRA_QUARANTINE_HARD_BLOCK_VERDICTS_PUBLIC: frozenset[str] = frozenset(
    {"EMPTY_OR_CORRUPT", "PII_FOUND", "PII_REVIEW_REQUIRED", "OCR_REQUIRED"}
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_schema_catalog_no_leaks(schema_catalog_path: Path) -> list[str]:
    """Scan all string columns of ``schema_catalog.parquet`` for private local paths/secrets."""
    df = pd.read_parquet(schema_catalog_path)
    hits: list[str] = []
    for col in df.columns:
        if pd.api.types.is_string_dtype(df[col]) or pd.api.types.is_object_dtype(df[col]):
            for idx, val in enumerate(df[col].dropna().astype(str)):
                if not val:
                    continue
                found = find_forbidden_tokens(val, path=f"$.{col}[{idx}]")
                if found:
                    hits.extend(found)
                    if len(hits) >= 10:
                        return hits
    return hits


def _inspect_one_parquet(
    pq_path: Path,
    *,
    silver_root: Path,
    visibility: AuditVisibility,
    require_receipts: bool,
    blocked_keys: set[str],
    hard_blocked_extra_keys: set[str],
    source_catalog: dict[str, dict[str, Any]],
    ext_mismatch_keys: set[str],
    overrides: Sequence[IntakeOverride],
    seed: int,
    require_documented_provenance: bool | None = None,
) -> dict[str, Any]:
    """Run all file-level rules on one Parquet using O(1) metadata + 5-row peek."""
    rel = pq_path.relative_to(silver_root).as_posix()
    family = _resolve_family(rel)
    size_bytes = pq_path.stat().st_size
    pf = pq.ParquetFile(pq_path)
    num_rows = int(pf.metadata.num_rows)
    col_names = list(pf.schema_arrow.names)
    data_cols = [c for c in col_names if not c.startswith("_source_") and c not in _PROVENANCE_COLS]
    p0_failures: list[dict[str, Any]] = []
    p1_warnings: list[dict[str, Any]] = []
    check_prov_fields = (
        True if require_documented_provenance is None else bool(require_documented_provenance)
    )
    require_receipt_for_prov = (require_documented_provenance is True) or (
        require_receipts and check_prov_fields
    )

    keys_present: set[str] = set()
    for src_col in ("source_r2_key", "_source_r2_key"):
        if src_col in col_names and num_rows > 0:
            for batch in pf.iter_batches(columns=[src_col], batch_size=262_144):
                keys_present.update(
                    str(x).strip() for x in batch.column(0).unique().to_pylist() if x
                )

    receipt, emitted_private_leak = _load_receipt_payload(
        rel=rel,
        pq_path=pq_path,
        visibility=visibility,
        require_receipts=require_receipts,
        p0_failures=p0_failures,
    )
    receipt_keys: list[str] = []
    source_group = ""
    raw_sha_digest = ""
    if receipt is not None:
        _validate_receipt_payload(
            rel=rel,
            receipt=receipt,
            emitted_private_leak=emitted_private_leak,
            visibility=visibility,
            parquet_source_keys=keys_present,
            overrides=overrides,
            num_rows=num_rows,
            family=family,
            p0_failures=p0_failures,
            p1_warnings=p1_warnings,
            require_documented_provenance=check_prov_fields,
        )
        receipt_keys = _collect_receipt_source_keys(receipt, keys_present)
        em = receipt.get("extra_meta") if isinstance(receipt.get("extra_meta"), Mapping) else {}
        source_group = str(em.get("source_group") or "").strip()
        raw_shas = receipt.get("raw_sha256")
        if isinstance(raw_shas, Mapping) and raw_shas:
            digest_src = "|".join(sorted(f"{k}:{v}" for k, v in raw_shas.items() if v))
            raw_sha_digest = hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:16]
    elif require_receipt_for_prov and _requires_documented_provenance_for_rel(rel):
        p0_failures.append(
            {
                "gate": "receipt_missing_documented_provenance",
                "file": rel,
                "missing": ["receipt_file"],
            }
        )

    pii_r2_key = (
        sorted(keys_present)[0] if keys_present else (receipt_keys[0] if receipt_keys else "")
    )
    matched_file_ovs = _matching_overrides(sorted(keys_present), overrides)
    allow_null_geom = any(ov.format == "geojson_allow_null_geometries" for ov in matched_file_ovs)
    allow_json_blob = any(ov.format == "json_blob_allowlisted" for ov in matched_file_ovs)

    file_rng = random.Random(f"{seed}:{rel}")
    head_rows = _read_head_rows(pf, limit=5)

    ctx = ParquetInspectContext(
        pq_path=pq_path,
        rel=rel,
        family=family,
        size_bytes=size_bytes,
        pf=pf,
        num_rows=num_rows,
        col_names=col_names,
        data_cols=data_cols,
        head_rows=head_rows,
        receipt=receipt,
        keys_present=keys_present,
        receipt_keys=receipt_keys,
        source_group=source_group,
        pii_r2_key=pii_r2_key,
        overrides=overrides,
        allow_null_geom=allow_null_geom,
        allow_json_blob=allow_json_blob,
        rng=file_rng,
        strict_receipt_context=bool(
            receipt is not None or require_receipts or require_receipt_for_prov
        ),
        p0_failures=p0_failures,
        p1_warnings=p1_warnings,
    )

    schema_hash = canonical_header_sig(data_cols)
    is_meta_index = (
        _is_cluster_index_filename(rel) or pq_path.name in _CONTROL_PLANE_INDEX_FILENAMES
    )
    is_shard = bool(_SHARD_NAME_RE.match(pq_path.name))

    if num_rows == 0:
        ctx.p1_warnings.append({"file": rel, "warning": "empty_parquet"})

    grain = "public_facility" if family == "geojson" else "voter_aggregate"
    check_pii = visibility == "public" or family == "cvr_canonical"
    n_pick = 15 if family in ("enr", "pdf_reports") else 4
    picked_rows = _sample_rows_from_parquet(pf, n_pick=n_pick, rng=file_rng) if num_rows > 0 else []
    sampled_dicts = [r for _, r in picked_rows]

    promoted = _has_valid_promoted_enclave_sha256(receipt)
    all_keys = sorted(keys_present | set(receipt_keys))
    if visibility == "public" and receipt:
        extra = receipt.get("extra_meta")
        marked = "promoted_from_enclave_sha256" in receipt or (
            isinstance(extra, Mapping) and "promoted_from_enclave_sha256" in extra
        )
        try:
            all_keys = sorted(set(all_keys) | referenced_keys(receipt))
        except InvalidSourceKey:
            ctx.p0_failures.append(
                {
                    "gate": "promotion_clearance_missing",
                    "reason": "quarantine_unreviewed",
                    "file": rel,
                    "keys": [],
                }
            )
        if marked and (not promoted or not all_keys):
            ctx.p0_failures.append({"gate": "promotion_clearance_missing", "file": rel})

    keys_to_eval = all_keys if all_keys else [""]
    agg_has_col_pii = False
    agg_has_ssn = False
    agg_pii_cols: list[str] = []
    agg_ssn_cols: list[str] = []
    agg_reasons: list[str] = []
    for k_idx, eval_rk in enumerate(keys_to_eval):
        if visibility == "public":
            try:
                record = (
                    resolve_source_catalog_entry(source_catalog, source_id(eval_rk))
                    if eval_rk
                    else None
                )
            except InvalidSourceKey:
                record = None
            check = promotion_block if promoted else public_denial
            if reason := check(eval_rk, record, receipt):
                ctx.p0_failures.append(
                    {
                        "gate": "private_restricted_license_leak"
                        if reason == "restricted_license"
                        else "promotion_clearance_missing",
                        "reason": reason,
                        "file": rel,
                        "keys": [eval_rk] if eval_rk else [],
                    }
                )
        pii_res = has_individual_pii(
            col_names,
            sample_rows=(sampled_dicts + head_rows)
            if (num_rows > 0 and check_pii and k_idx == 0)
            else None,
            r2_key=eval_rk,
            source_group=source_group,
            entity_grain=grain,
            license_class="",
        )
        if pii_res["has_col_pii"]:
            agg_has_col_pii = True
            for c in pii_res["pii_columns"]:
                if c not in agg_pii_cols:
                    agg_pii_cols.append(c)
            if pii_res["reason"] not in agg_reasons:
                agg_reasons.append(pii_res["reason"])
        if pii_res["has_ssn_values"]:
            agg_has_ssn = True
            for c in pii_res["ssn_columns"]:
                if c not in agg_ssn_cols:
                    agg_ssn_cols.append(c)

    if visibility == "public" and agg_has_col_pii:
        ctx.p0_failures.append(
            {
                "gate": "pii_column_gate",
                "file": rel,
                "detail": "; ".join(agg_reasons[:3]) or "pii_column_gate",
                "cols": agg_pii_cols[:8],
            }
        )
    if check_pii and agg_has_ssn:
        for col_k in agg_ssn_cols:
            ctx.p0_failures.append({"gate": "ssn_pattern_in_values", "file": rel, "col": col_k})

    # For sharded Parquets carrying their own source_r2_key values, evaluate quarantined /
    # invalid_* raw-key leakage strictly per-part so sibling shards never cross-taint clean parts.
    part_key_set = set(keys_present) if (is_shard and keys_present) else set(all_keys)
    all_key_set = set(all_keys)
    if part_key_set:
        invalid_prefix_keys = sorted(k for k in part_key_set if _INVALID_RAW_KEY_SEG_RE.search(k))
        if invalid_prefix_keys:
            ctx.p0_failures.append(
                {
                    "gate": "invalid_raw_key_leak",
                    "file": rel,
                    "keys": invalid_prefix_keys[:10],
                }
            )
        blocked_candidates = sorted(
            rk
            for rk in part_key_set
            if (rk_base := strip_part_suffix(rk.split("::", 1)[0])) in blocked_keys
            or lookup_known_encrypted_archive_entry(rk_base) is not None
        )
        leaked_q = [
            rk
            for rk in blocked_candidates
            if not (
                (rk_base := strip_part_suffix(rk.split("::", 1)[0])) not in hard_blocked_extra_keys
                and rk not in hard_blocked_extra_keys
                and lookup_known_mirror_entry(rk_base, KNOWN_DUPLICATE_MIRROR_KEYS) is None
                and lookup_known_mirror_entry(rk_base, KNOWN_MIRROR_INNER_DUPLICATES) is None
                and lookup_known_mirror_entry(rk_base, KNOWN_OPAQUE_UUID_ENR_KEYS) is None
                and lookup_known_encrypted_archive_entry(rk_base) is None
                and (
                    _verified_s1_remap_directive(rk_base, receipt, overrides) is not None
                    or _is_verified_la_vsap_codebook_receipt(rk_base, receipt)
                )
            )
        ]
        if leaked_q:
            ctx.p0_failures.append(
                {
                    "gate": "mislabel_or_manual_quarantine_leak",
                    "file": rel,
                    "keys": leaked_q[:10],
                }
            )
        for mk in sorted(all_key_set & ext_mismatch_keys)[:5]:
            ctx.slices["extension_mismatches"].append({"file": rel, "source_r2_key": mk})

    _check_derived_family(ctx)

    if num_rows > 0:
        _check_enr_family(ctx)
        _check_cvr_family(ctx)
        _check_geojson_family(ctx)

        if (
            family
            not in (
                "enr",
                "geojson",
                "pdf_reports",
                "cvr_canonical",
                "derived",
            )
            and not is_meta_index
        ):
            col_set = set(col_names)
            forbidden_tab = (
                _FORBIDDEN_CVR_BALLOT_COLS
                if visibility == "public"
                else _FORBIDDEN_PRIVATE_TABULAR_BALLOT_COLS
            )
            bad_ballot_cols = sorted(col_set & forbidden_tab)
            if "ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS):
                bad_ballot_cols.append("ballot_id")
            if bad_ballot_cols:
                ctx.p0_failures.append(
                    {
                        "gate": "tabular_ballot_level_cvr_leak",
                        "file": rel,
                        "cols": bad_ballot_cols,
                    }
                )

        _check_tabular_family(ctx)

        for idx, row_dict in picked_rows:
            ctx.samples.append({"family": family, "file": rel, "row_index": idx, "row": row_dict})

    return {
        "rel": rel,
        "family": family,
        "size_bytes": size_bytes,
        "num_rows": num_rows,
        "col_count": len(col_names),
        "schema_hash": schema_hash,
        "source_group": source_group,
        "raw_sha_digest": raw_sha_digest,
        "is_meta_index": is_meta_index,
        "is_shard": is_shard,
        "p0_failures": ctx.p0_failures,
        "p1_warnings": ctx.p1_warnings,
        "slices": ctx.slices,
        "samples": ctx.samples,
    }


def _check_cluster_fragmentation_and_dedup(
    file_results: Sequence[Mapping[str, Any]],
    *,
    p1_warnings: list[dict[str, Any]],
) -> None:
    """Rule 7: O(F) directory rollup flagging shard explosions & duplicate raw-SHA clusters."""
    by_group: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    by_raw_shape: dict[tuple[str, str, str, int, int], list[str]] = defaultdict(list)

    for res in file_results:
        if res["is_meta_index"] or res["is_shard"] or res["num_rows"] == 0:
            continue
        fam = str(res["family"])
        sg = str(res["source_group"])
        if sg:
            by_group[(fam, sg)].append(res)
        r_digest = str(res["raw_sha_digest"])
        if r_digest:
            key = (
                fam,
                r_digest,
                str(res["schema_hash"]),
                int(res["num_rows"]),
                int(res["col_count"]),
            )
            by_raw_shape[key].append(str(res["rel"]))

    for (fam, sg), items in sorted(by_group.items()):
        if len(items) >= 50:
            distinct_schemas = len({str(it["schema_hash"]) for it in items})
            if distinct_schemas < len(items):
                p1_warnings.append(
                    {
                        "gate": "cluster_schema_fragmentation",
                        "family": fam,
                        "source_group": sg,
                        "parquet_count": len(items),
                        "distinct_schemas": distinct_schemas,
                    }
                )

    for (fam, _, _, n_rows, _), rels in sorted(by_raw_shape.items()):
        if len(rels) >= 2:
            p1_warnings.append(
                {
                    "gate": "duplicate_raw_sha_cluster",
                    "family": fam,
                    "row_count": n_rows,
                    "files": sorted(rels)[:10],
                    "duplicate_count": len(rels),
                }
            )


def audit_silver_directory(
    silver_root: Path,
    *,
    baseline_dir: Path | None = None,
    allow_added_tables: bool = False,
    schema_catalog_path: Path | None = None,
    audit_json_path: Path | None = None,
    sample_size: int = 100,
    seed: int = 42,
    visibility: AuditVisibility = "public",
    require_receipts: bool = False,
    require_documented_provenance: bool | None = None,
    workers: int = 8,
) -> dict[str, Any]:
    """Run all 8 fail-closed invariant rules + stratified blind sample in parallel."""
    if visibility not in ("public", "private"):
        raise ValueError(f"Invalid visibility {visibility!r}; expected 'public' or 'private'.")

    overrides = load_intake_overrides()
    extra_quarantine_map = load_extra_quarantine_keys(audit_json_path)
    if visibility == "public":
        blocked_keys = (
            set(KNOWN_MISLABELED_MIRROR_KEYS)
            | set(KNOWN_DUPLICATE_MIRROR_KEYS)
            | set(KNOWN_MIRROR_INNER_DUPLICATES)
            | set(KNOWN_ENCRYPTED_ARCHIVE_KEYS)
            | set(KNOWN_OPAQUE_UUID_ENR_KEYS)
            | set(KNOWN_MANUAL_REVIEW_GATES)
            | set(extra_quarantine_map.keys())
        )
        hard_blocked_extra_keys = {
            rk
            for rk, verdict in extra_quarantine_map.items()
            if verdict in _EXTRA_QUARANTINE_HARD_BLOCK_VERDICTS_PUBLIC
            or verdict not in ("MISLABELED_STATE", "MISLABELED_CYCLE")
        }
    else:
        blocked_keys = (
            set(KNOWN_MISLABELED_MIRROR_KEYS)
            | set(KNOWN_DUPLICATE_MIRROR_KEYS)
            | set(KNOWN_MIRROR_INNER_DUPLICATES)
            | set(KNOWN_ENCRYPTED_ARCHIVE_KEYS)
            | set(KNOWN_OPAQUE_UUID_ENR_KEYS)
            | {
                rk
                for rk, verdict in extra_quarantine_map.items()
                if verdict in _PRIVATE_HARD_BLOCK_VERDICTS
            }
        )
        hard_blocked_extra_keys = {
            rk for rk, verdict in extra_quarantine_map.items() if verdict == "EMPTY_OR_CORRUPT"
        }

    p0_failures: list[dict[str, Any]] = []
    p1_warnings: list[dict[str, Any]] = []
    source_catalog: dict[str, dict[str, Any]] = {}
    ext_mismatch_keys: set[str] = set()

    if schema_catalog_path is not None and schema_catalog_path.is_file():
        sc_leaks = check_schema_catalog_no_leaks(schema_catalog_path)
        if sc_leaks:
            p0_failures.append(
                {
                    "gate": "schema_catalog_private_path_leak",
                    "file": schema_catalog_path.name,
                    "hits": sc_leaks[:5],
                }
            )
        source_catalog = catalog_by_key(pd.read_parquet(schema_catalog_path).to_dict("records"))
        for r in source_catalog.values():
            ext = str(r.get("declared_ext") or "").lstrip(".")
            fmt = str(r.get("detected_format") or "")
            if ext and fmt and fmt not in ("skipped", "binary", "parquet") and fmt not in ext:
                ext_mismatch_keys.add(str(r["r2_key"]))

    if baseline_dir is None:
        pq_files, replay = safe_files(silver_root, "*.parquet"), None
    else:
        from r2_silver_intake.intake.replay_diff import audit_replay_directories

        pq_files, replay = audit_replay_directories(
            baseline_dir,
            silver_root,
            shard_pattern=_SHARD_NAME_RE,
            allow_added_tables=allow_added_tables,
        )
        if replay["verdict"] != "PASS":
            p0_failures.append({"gate": "replay_diff", "reason": replay["reason"]})

    def _run_file(pq_path: Path) -> dict[str, Any]:
        return _inspect_one_parquet(
            pq_path,
            silver_root=silver_root,
            visibility=visibility,
            require_receipts=require_receipts,
            blocked_keys=blocked_keys,
            hard_blocked_extra_keys=hard_blocked_extra_keys,
            source_catalog=source_catalog,
            ext_mismatch_keys=ext_mismatch_keys,
            overrides=overrides,
            seed=seed,
            require_documented_provenance=require_documented_provenance,
        )

    if len(pq_files) <= 1 or workers <= 1:
        file_results = [_run_file(p) for p in pq_files]
    else:
        max_w = max(1, min(int(workers), len(pq_files)))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            file_results = list(pool.map(_run_file, pq_files))

    family_stats: dict[str, dict[str, int]] = {}
    sample_by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    adversarial_slices: dict[str, list[dict[str, Any]]] = {
        "extension_mismatches": [],
        "high_vote_outliers": [],
        "invalid_geojson_coords": [],
        "subtotal_edge_hits": [],
    }

    for res in file_results:
        family = str(res["family"])
        fstat = family_stats.setdefault(family, {"parquets": 0, "rows": 0, "bytes": 0})
        fstat["parquets"] += 1
        fstat["bytes"] += int(res["size_bytes"])
        fstat["rows"] += int(res["num_rows"])
        p0_failures.extend(res["p0_failures"])
        p1_warnings.extend(res["p1_warnings"])
        for slice_k, slice_items in res["slices"].items():
            adversarial_slices[slice_k].extend(slice_items)
        for sample_item in res["samples"]:
            sample_by_family[family].append(sample_item)

    _check_cluster_fragmentation_and_dedup(file_results, p1_warnings=p1_warnings)

    rng = random.Random(seed)
    blind_sample: list[dict[str, Any]] = []
    fams = sorted(sample_by_family.keys())
    if fams:
        per_fam = max(sample_size // len(fams), 1)
        leftover: list[dict[str, Any]] = []
        for fam in fams:
            pool = sample_by_family[fam]
            rng.shuffle(pool)
            blind_sample.extend(pool[:per_fam])
            leftover.extend(pool[per_fam:])
        if len(blind_sample) < sample_size and leftover:
            rng.shuffle(leftover)
            blind_sample.extend(leftover[: sample_size - len(blind_sample)])

    receipt = {
        "schema_version": "eavs_silver_blind_audit.v1",
        "generated_at_utc": _utc_now(),
        "visibility": visibility,
        "seed": seed,
        "workers": workers,
        "invariant_rules": [name for name, _, _ in INVARIANT_SPECS],
        "parquets_audited": len(pq_files),
        "p0_failure_count": len(p0_failures),
        "p1_warning_count": len(p1_warnings),
        "verdict": "PASS" if len(p0_failures) == 0 else "FAIL",
        "family_stats": dict(sorted(family_stats.items())),
        "p0_failures": p0_failures,
        "p1_warnings": p1_warnings[:50],
        "p1_warning_counts_by_gate": dict(
            Counter(str(w.get("gate") or w.get("warning")) for w in p1_warnings)
        ),
        "adversarial_slices": {k: v[:20] for k, v in adversarial_slices.items()},
        "blind_sample_size": len(blind_sample),
        "blind_sample_by_family": dict(Counter(s["family"] for s in blind_sample)),
        "blind_sample": blind_sample,
    }
    if replay is not None:
        receipt["replay_diff"] = replay
    assert_no_private_leaks(receipt, label="silver_blind_audit_receipt.json")
    return receipt


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--silver-root", type=Path, required=True)
    p.add_argument(
        "--baseline-dir",
        type=Path,
        help="Require the same Silver tables, schemas and rows as the baseline.",
    )
    p.add_argument(
        "--allow-added-tables",
        action="store_true",
        help="With --baseline-dir, allow additional candidate tables and report their names.",
    )
    p.add_argument("--schema-catalog", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--sample-size", type=int, default=100)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--visibility", choices=("public", "private"), default="public")
    p.add_argument("--require-receipts", action="store_true")
    p.add_argument(
        "--require-documented-provenance",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Require documented provenance fields in receipts (default: enabled).",
    )
    p.add_argument("--workers", type=int, default=8)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    receipt = audit_silver_directory(
        args.silver_root,
        baseline_dir=args.baseline_dir,
        allow_added_tables=args.allow_added_tables,
        schema_catalog_path=args.schema_catalog,
        audit_json_path=args.audit_json,
        sample_size=args.sample_size,
        seed=args.seed,
        visibility=args.visibility,
        require_receipts=args.require_receipts,
        require_documented_provenance=args.require_documented_provenance,
        workers=args.workers,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary_keys = (
        "verdict",
        "visibility",
        "parquets_audited",
        "p0_failure_count",
        "p1_warning_count",
        "p1_warning_counts_by_gate",
        "blind_sample_by_family",
        "family_stats",
    )
    print(json.dumps({key: receipt[key] for key in summary_keys}, indent=2, sort_keys=True))
    return 0 if receipt["p0_failure_count"] == 0 else 1


if __name__ == "__main__":
    run_checked_cli(main)
