"""Merge catalog members and cluster indexes from prior releases."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from pathlib import Path
import re
import tempfile
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    verify_etag_and_size,
)
from r2_silver_intake.cli._release_clearance import (
    carry_forward_denial,
    incomplete_keys,
    pre_normalized_entry_denial,
)
from r2_silver_intake.cli._release_common import (
    CLUSTER_INDEX_ADAPTER_ID,
    CLUSTER_INDEX_PARSER_VERSION,
    DERIVED_FAMILY_NAMES,
    LIVE_RECEIPT_CAPTURE_MAX_BYTES,
    PRE_NORMALIZED_SCHEMA_VERSION,
    _base_unsharded_key,
)
from r2_silver_intake.cli._release_lineage import (
    _entry_is_lineage_complete,
    _extract_receipt_lineage_from_dict,
    _lineage_entry_from_parts,
)
from r2_silver_intake.cli._release_provenance import _recompute_catalog_totals
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    source_id,
    text_contains_silver_private,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    TABULAR_INDEX_ARROW_SCHEMA,
    TABULAR_INDEX_COLUMNS,
)
from r2_silver_intake.intake.path_safety import is_safe_dir, safe_files
from r2_silver_intake.intake.writers import write_silver_parquet


def _needs_live_receipt_hydration(art: Mapping[str, Any]) -> bool:
    has_adapter = bool(str(art.get("adapter_id") or "").strip())
    has_parser = bool(str(art.get("parser_version") or "").strip())
    raw_keys = art.get("raw_r2_keys")
    src_urls = art.get("source_urls")
    has_sources = (
        isinstance(raw_keys, list) and any(isinstance(k, str) and k.strip() for k in raw_keys)
    ) or (isinstance(src_urls, list) and any(isinstance(u, str) and u.strip() for u in src_urls))
    return not (has_adapter and has_parser and has_sources)


def _merge_hydrated_lineage_nondestructive(
    art_ref: dict[str, Any],
    lin: Mapping[str, Any],
) -> None:
    """Merge hydrated receipt lineage into ``art_ref`` without clobbering existing values."""
    str_fields = (
        "adapter_id",
        "parser_version",
        "entity_grain",
        "source_trust",
        "promoted_from_enclave_sha256",
        "remapped_from_r2_key",
    )
    for field_name in str_fields:
        existing_str = str(art_ref.get(field_name) or "").strip()
        new_str = str(lin.get(field_name) or "").strip()
        if not existing_str:
            if new_str or field_name not in art_ref or art_ref.get(field_name) is None:
                art_ref[field_name] = new_str

    existing_raw_keys = art_ref.get("raw_r2_keys")
    has_existing_raw = isinstance(existing_raw_keys, list) and any(
        isinstance(k, str) and k.strip() for k in existing_raw_keys
    )
    if not has_existing_raw:
        art_ref["raw_r2_keys"] = list(lin.get("raw_r2_keys") or [])
        art_ref["raw_r2_key_count"] = int(lin.get("raw_r2_key_count") or 0)
        art_ref["raw_r2_keys_truncated"] = bool(lin.get("raw_r2_keys_truncated"))
    else:
        art_ref["raw_r2_key_count"] = max(
            int(art_ref.get("raw_r2_key_count") or 0),
            len(existing_raw_keys),
        )
        if "raw_r2_keys_truncated" not in art_ref:
            art_ref["raw_r2_keys_truncated"] = bool(lin.get("raw_r2_keys_truncated"))

    existing_urls = art_ref.get("source_urls")
    has_existing_urls = isinstance(existing_urls, list) and any(
        isinstance(u, str) and u.strip() for u in existing_urls
    )
    if not has_existing_urls:
        art_ref["source_urls"] = list(lin.get("source_urls") or [])

    art_ref["raw_input_sha256_count"] = max(
        int(art_ref.get("raw_input_sha256_count") or 0),
        int(lin.get("raw_input_sha256_count") or 0),
    )


@dataclass(frozen=True)
class LiveCarryForward:
    """One admission decision for the catalog, its lineage and cluster indexes."""

    artifacts: dict[str, dict[str, Any]]
    lineage: dict[str, dict[str, Any]]
    exclusions: dict[str, dict[str, Any]]
    pre_normalized_parquets: dict[str, Any] | None = None

    def without_rebuilt_indexes(self, rebuilt_families: Sequence[str]) -> LiveCarryForward:
        """Drop ``stale_cluster_index`` exclusions for families whose index was rebuilt."""
        rebuilt_keys = {f"silver/v1/{fam}/_{fam}_cluster_index.parquet" for fam in rebuilt_families}
        if not any(
            k in rebuilt_keys and v.get("reason") == "stale_cluster_index"
            for k, v in self.exclusions.items()
        ):
            return self
        return LiveCarryForward(
            artifacts=self.artifacts,
            lineage=self.lineage,
            exclusions={
                k: v
                for k, v in self.exclusions.items()
                if not (k in rebuilt_keys and v.get("reason") == "stale_cluster_index")
            },
            pre_normalized_parquets=self.pre_normalized_parquets,
        )

    def apply_to(self, catalog: dict[str, Any], live_catalog: Mapping[str, Any]) -> None:
        _append_live_families(catalog, live_catalog, self.artifacts)
        if self.exclusions:
            catalog["carry_forward_exclusions"] = [
                self.exclusions[k] for k in sorted(self.exclusions)
            ]
        _recompute_catalog_totals(catalog)
        assert_no_private_leaks(catalog, label="merged silver catalog")


def filter_live_pre_normalized_parquets(
    raw_doc: Any,
    *,
    schema_lookup: Mapping[str, Mapping[str, Any]],
    manifest_lookup: Mapping[str, Mapping[str, Any]] | None = None,
    combined_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    excluded_silver_keys: set[str] | frozenset[str] = frozenset(),
    label: str = "live_catalog.pre_normalized_parquets",
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Filter live carried ``pre_normalized_parquets`` entries that fail Ring-0 clearance."""
    if not isinstance(raw_doc, Mapping):
        raise ValueError(f"Invalid {label}: expected a JSON object.")
    schema_ver = str(raw_doc.get("schema_version") or "").strip()
    if schema_ver != PRE_NORMALIZED_SCHEMA_VERSION:
        raise ValueError(
            f"Invalid {label}: schema_version={schema_ver!r} != {PRE_NORMALIZED_SCHEMA_VERSION!r}"
        )
    assert_no_private_leaks(raw_doc, label=label)

    raw_entries = raw_doc.get("entries") if "entries" in raw_doc else raw_doc.get("admitted")
    if not isinstance(raw_entries, list):
        raise ValueError(f"Invalid {label}: expected 'admitted' or 'entries' list.")

    if combined_catalog is None:
        if manifest_lookup:
            merged: dict[str, Mapping[str, Any]] = dict(schema_lookup)
            for key, record in manifest_lookup.items():
                merged[key] = {**record, "schema_record": merged.get(key)}
            combined_catalog = merged
        else:
            combined_catalog = schema_lookup

    kept: list[dict[str, Any]] = []
    exclusions: dict[str, dict[str, Any]] = {}
    raw_summary = raw_doc.get("summary") if isinstance(raw_doc.get("summary"), Mapping) else {}
    raw_excl_by = raw_summary.get("excluded_by_reason")
    excluded_by_reason = (
        {str(k): int(v) for k, v in raw_excl_by.items()} if isinstance(raw_excl_by, Mapping) else {}
    )

    for idx, item in enumerate(raw_entries):
        if not isinstance(item, Mapping):
            raise ValueError(f"Invalid {label}: entry must be an object.")
        reason = pre_normalized_entry_denial(
            item,
            schema_lookup=schema_lookup,
            manifest_lookup=manifest_lookup,
            combined_catalog=combined_catalog,
            excluded_silver_keys=excluded_silver_keys,
        )
        if reason is not None:
            rk = str(item.get("r2_key") or "").strip()
            safe_key = "[redacted_private_enclave_key]" if text_contains_silver_private(rk) else rk
            base_id = safe_key if safe_key else f"entry#{idx}"
            excl_key = f"pre_normalized:{base_id}"
            if excl_key in exclusions:
                excl_key = f"pre_normalized:{base_id}#{idx}"
            exclusions[excl_key] = {
                "r2_key": safe_key,
                "family": "pre_normalized_parquets",
                "row_count": int(item.get("row_count") or 0),
                "reason": reason,
            }
            excluded_by_reason[reason] = excluded_by_reason.get(reason, 0) + 1
            continue
        kept.append(dict(item))

    filtered_doc: dict[str, Any] = {
        "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
        "generated_at_utc": str(raw_doc.get("generated_at_utc") or ""),
        "summary": {
            "admitted_count": len(kept),
            "admitted_rows": sum(int(e.get("row_count") or 0) for e in kept),
            "admitted_bytes": sum(int(e.get("parquet_bytes") or 0) for e in kept),
            "excluded_count": int(raw_summary.get("excluded_count") or 0) + len(exclusions),
            "excluded_by_reason": dict(sorted(excluded_by_reason.items())),
        },
        "entries": kept,
    }
    return filtered_doc, exclusions


def _merge_live_catalog_entries(
    catalog: dict[str, Any],
    *,
    live_catalog: dict[str, Any] | None,
    existing_objects: dict[str, Any],
    staged_keys: set[str],
    staged_base_keys: set[str],
    explicit_prune_keys: set[str],
    client: R2Client | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
    hydrate_workers: int = 8,
    visibility: str = "public",
    source_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    prior_lineage_map: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[str]:
    """Merge directly when no staged cluster indexes need rebuilding."""
    if live_catalog is None:
        return []
    carry = prepare_live_carry_forward(
        live_catalog=live_catalog,
        existing_objects=existing_objects,
        staged_keys=staged_keys,
        staged_base_keys=staged_base_keys,
        explicit_prune_keys=explicit_prune_keys,
        client=client,
        bucket=bucket,
        hydrate_workers=hydrate_workers,
        visibility=visibility,
        source_catalog=source_catalog,
        prior_lineage_map=prior_lineage_map,
    )
    carry.apply_to(catalog, live_catalog)
    return sorted(carry.artifacts)


def prepare_live_carry_forward(
    *,
    live_catalog: dict[str, Any],
    existing_objects: dict[str, Any],
    staged_keys: set[str],
    staged_base_keys: set[str],
    explicit_prune_keys: set[str],
    client: R2Client | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
    hydrate_workers: int = 8,
    visibility: str = "public",
    source_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    prior_lineage_map: Mapping[str, Mapping[str, Any]] | None = None,
    schema_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    manifest_catalog: Mapping[str, Mapping[str, Any]] | None = None,
    include_pre_normalized: bool = False,
) -> LiveCarryForward:
    """Verify candidate objects and complete their source lists before merging indexes."""
    if visibility not in {"public", "private"}:
        raise ValueError(f"Invalid Silver visibility: {visibility!r}")
    prior_lineage_map = prior_lineage_map or {}
    candidates: dict[str, tuple[str, dict[str, Any]]] = {}
    reasons: dict[str, str] = {}
    receipts: dict[str, dict[str, Any]] = {}
    verified: dict[str, dict[str, Any]] = {}
    hydrate_targets: list[tuple[str, str, dict[str, Any]]] = []
    for sec_name in ("families", "derived_families"):
        for fam, live_f in sorted((live_catalog.get(sec_name) or {}).items()):
            for art in live_f.get("artifacts") or []:
                ark = str(art.get("silver_r2_key") or "")
                if not ark:
                    continue
                if ark in staged_keys or ark in explicit_prune_keys:
                    continue
                if (
                    not Path(ark).name.startswith("_")
                    and (_base_unsharded_key(ark) or ark) in staged_base_keys
                ):
                    continue
                live_obj = existing_objects.get(ark)
                if live_obj is None:
                    raise RuntimeError(
                        f"--merge-live cannot carry forward missing live object: {ark}"
                    )
                verify_etag_and_size(
                    key=ark,
                    expected_size=int(art["parquet_bytes"])
                    if art.get("parquet_bytes") is not None
                    else None,
                    actual_size=live_obj.size,
                    expected_etag=live_obj.etag,
                    actual_md5=str(art.get("parquet_md5") or ""),
                )
                if ark in candidates:
                    raise ValueError(f"Duplicate live Silver artifact: {ark}")
                candidates[ark] = (fam, dict(art))
                prior = prior_lineage_map.get(ark)
                if _needs_live_receipt_hydration(art) or (
                    visibility == "public"
                    and (incomplete_keys(art) or (prior and incomplete_keys(prior)))
                ):
                    hydrate_targets.append((str(fam), ark, art))

    if hydrate_targets and client is not None and hasattr(client, "stream_verify_object"):

        def _hydrate_one(
            item: tuple[str, str, dict[str, Any]],
        ) -> tuple[dict[str, Any], dict[str, Any] | None]:
            fam_name, ark_key, art_ref = item
            rec_key = str(art_ref.get("receipt_r2_key") or f"{ark_key}.sha256.json").strip()
            rec_obj = existing_objects.get(rec_key) if existing_objects else None
            if existing_objects and rec_obj is None:
                return art_ref, None
            res = client.stream_verify_object(
                rec_key,
                expected_size=rec_obj.size if rec_obj is not None else None,
                expected_etag=rec_obj.etag if rec_obj is not None else None,
                capture_max_bytes=LIVE_RECEIPT_CAPTURE_MAX_BYTES,
            )
            if res.body is None:
                raise RuntimeError(
                    f"Live receipt {rec_key} exceeded {LIVE_RECEIPT_CAPTURE_MAX_BYTES} byte "
                    f"capture bound (size={res.size})."
                )
            loaded = json.loads(res.body.decode("utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError(f"Live receipt {rec_key} is not a JSON object.")
            rec_pq_sha = (
                str(loaded.get("parquet_sha256") or loaded.get("sha256") or "").strip().lower()
            )
            art_pq_sha = str(art_ref.get("parquet_sha256") or "").strip().lower()
            if rec_pq_sha and art_pq_sha and rec_pq_sha != art_pq_sha:
                raise ValueError(
                    f"Live receipt parquet_sha256 mismatch for {ark_key}: "
                    f"receipt={rec_pq_sha} != catalog={art_pq_sha}"
                )
            # Public extraction strips private references. Decide on the original first.
            if visibility == "public" and _contains_silver_private(loaded):
                return art_ref, {"denial": "silver_private_provenance"}
            lin = _extract_receipt_lineage_from_dict(
                loaded,
                silver_r2_key=ark_key,
                family=fam_name,
                bucket=bucket,
                visibility=visibility,
                include_full=True,
            )
            if visibility == "public":
                lin["receipt_bound"] = bool(
                    re.fullmatch(r"[a-f0-9]{64}", art_pq_sha)
                    and rec_pq_sha == art_pq_sha
                    and loaded.get("silver_r2_key", ark_key) == ark_key
                )
                lin["receipt_evidence"] = loaded
                lin["original_entry"] = art_ref
            return art_ref, lin

        max_w = max(1, min(int(hydrate_workers), len(hydrate_targets)))
        if max_w == 1:
            hydrated_pairs = [_hydrate_one(t) for t in hydrate_targets]
        else:
            with ThreadPoolExecutor(max_workers=max_w) as pool:
                hydrated_pairs = list(pool.map(_hydrate_one, hydrate_targets))
        for art_ref, lin in hydrated_pairs:
            if lin is None:
                continue
            ark = art_ref["silver_r2_key"]
            if denial := lin.get("denial"):
                reasons[ark] = denial
                continue
            receipts[ark] = lin
            art_ref = dict(art_ref)
            _merge_hydrated_lineage_nondestructive(art_ref, lin)
            candidates[ark] = (candidates[ark][0], art_ref)
            if not art_ref.get("receipt_r2_key") and art_ref.get("silver_r2_key"):
                art_ref["receipt_r2_key"] = f"{art_ref['silver_r2_key']}.sha256.json"
            assert_no_private_leaks(art_ref, label=f"hydrated:{art_ref.get('silver_r2_key')}")

    if visibility == "public":
        dependents: dict[str, set[str]] = defaultdict(set)
        for ark, (fam, art) in candidates.items():
            if ark in reasons:
                continue
            prior = prior_lineage_map.get(ark)
            receipt = receipts.get(ark)
            upstream: set[str] = set()
            reason = carry_forward_denial(
                art, prior, receipt, source_catalog=source_catalog, upstream=upstream
            )
            if reason:
                reasons[ark] = reason
                continue
            for key in upstream:
                dependents[key].add(ark)
            if receipt and receipt.get("raw_r2_keys_full"):
                lineage = receipt
            elif prior and _entry_is_lineage_complete(prior, art):
                lineage = prior
            else:
                lineage = art
            verified[ark] = _lineage_entry_from_parts(
                silver_r2_key=ark,
                receipt_r2_key=art.get("receipt_r2_key") or f"{ark}.sha256.json",
                family=fam,
                lineage=lineage,
            )
        _propagate_exclusions(candidates, dependents, reasons, explicit_prune_keys)

    exclusions = {
        ark: {
            "silver_r2_key": ark,
            "family": candidates[ark][0],
            "row_count": int(candidates[ark][1].get("row_count") or 0),
            "reason": reason,
        }
        for ark, reason in reasons.items()
    }
    filtered_pre_normalized: dict[str, Any] | None = None
    if (
        include_pre_normalized
        and visibility == "public"
        and live_catalog.get("pre_normalized_parquets") is not None
    ):
        filtered_pre_normalized, pre_exclusions = filter_live_pre_normalized_parquets(
            live_catalog["pre_normalized_parquets"],
            schema_lookup=schema_catalog if schema_catalog is not None else (source_catalog or {}),
            manifest_lookup=manifest_catalog,
            combined_catalog=source_catalog,
            excluded_silver_keys=set(reasons.keys()) | set(explicit_prune_keys),
            label="live_catalog.pre_normalized_parquets",
        )
        exclusions.update(pre_exclusions)
    return LiveCarryForward(
        artifacts={k: art for k, (_, art) in candidates.items() if k not in reasons},
        lineage={k: v for k, v in verified.items() if k not in reasons},
        exclusions=exclusions,
        pre_normalized_parquets=filtered_pre_normalized,
    )


def _propagate_exclusions(
    candidates: Mapping[str, tuple[str, dict[str, Any]]],
    dependents: Mapping[str, set[str]],
    reasons: dict[str, str],
    explicit_prune_keys: set[str],
) -> None:
    """Follow reverse dependencies to a fixed point, including stale family indexes."""
    indexes = {
        fam: key for key, (fam, _) in candidates.items() if key.endswith("_cluster_index.parquet")
    }
    pending = deque(reasons.keys() | explicit_prune_keys)
    while pending:
        key = pending.popleft()
        try:
            key_id = source_id(key)
        except InvalidSourceKey:
            key_id = None
        for dependent in dependents.get(key_id, ()) if key_id else ():
            if dependent not in reasons:
                reasons[dependent] = "excluded_upstream_silver_input"
                pending.append(dependent)
        if key in candidates:
            index = indexes.get(candidates[key][0])
            if index and index not in reasons:
                reasons[index] = "stale_cluster_index"
                pending.append(index)


def _append_live_families(
    catalog: dict[str, Any],
    live_catalog: Mapping[str, Any],
    carried: Mapping[str, dict[str, Any]],
) -> None:
    """Include only cleared live artifacts. Staged runner statistics take precedence."""
    families = dict(catalog.get("families") or {})
    derived_families = dict(catalog.get("derived_families") or {})
    has_derived_section = "derived_families" in catalog or "derived_families" in live_catalog

    for sec_name in ("families", "derived_families"):
        for fam, live_f in sorted((live_catalog.get(sec_name) or {}).items()):
            target_map = (
                derived_families
                if (
                    (sec_name == "derived_families" or fam in DERIVED_FAMILY_NAMES)
                    and has_derived_section
                )
                else families
            )
            for art in live_f.get("artifacts") or []:
                ark = art.get("silver_r2_key")
                if ark in carried:
                    target_map.setdefault(fam, {"artifacts": []})["artifacts"].append(carried[ark])
            if fam in target_map:
                if "pipeline_stats" not in target_map[fam] and live_f.get("pipeline_stats"):
                    target_map[fam]["pipeline_stats"] = live_f["pipeline_stats"]
                live_runners = live_f.get("pipeline_stats_by_runner")
                if isinstance(live_runners, Mapping) and live_runners:
                    merged_runners = dict(live_runners)
                    existing_runners = target_map[fam].get("pipeline_stats_by_runner")
                    if isinstance(existing_runners, Mapping):
                        merged_runners.update(existing_runners)
                    target_map[fam]["pipeline_stats_by_runner"] = merged_runners

    catalog["families"] = families
    if has_derived_section or derived_families:
        catalog["derived_families"] = derived_families


def _verify_cluster_index_parquet(idx_pq: Path, *, family: str) -> None:
    """Assert merged cluster index fits TABULAR_INDEX_ARROW_SCHEMA with unique keys and no leaks."""
    schema = pq.read_schema(idx_pq)
    if list(schema.names) != list(TABULAR_INDEX_ARROW_SCHEMA.names):
        raise ValueError(
            f"Merged cluster index schema mismatch for {family}: "
            f"{list(schema.names)} != {list(TABULAR_INDEX_ARROW_SCHEMA.names)}"
        )
    df = pd.read_parquet(idx_pq)
    if "silver_r2_key" in df.columns:
        if df["silver_r2_key"].isna().any():
            raise ValueError(f"Merged cluster index for {family} contains null silver_r2_key.")
        keys = df["silver_r2_key"].astype(str).tolist()
        if any(not k.strip() for k in keys) or len(keys) != len(set(keys)):
            raise ValueError(f"Merged cluster index for {family} contains blank or duplicate keys.")
    records = df.to_dict(orient="records")
    assert_no_private_leaks(records, label=f"_{family}_cluster_index.parquet")
    if _contains_silver_private(records):
        raise ValueError(
            f"Merged cluster index for {family} contains restricted silver_private reference."
        )


def _pick_family_readback_artifact(
    artifacts: Sequence[dict[str, Any]],
    *,
    newly_uploaded_keys: set[str],
) -> dict[str, Any] | None:
    """Prefer a newly uploaded Parquet artifact when selecting per-family live readback sample."""
    if not artifacts:
        return None
    for art in artifacts:
        if str(art.get("silver_r2_key") or "") in newly_uploaded_keys:
            return art
    return artifacts[0]


def _write_merged_cluster_index(
    combined: pd.DataFrame,
    *,
    idx_pq: Path,
    idx_key: str,
    family: str,
    bucket_name: str,
) -> None:
    """Sort, deduplicate, write, and verify one merged family cluster index Parquet."""
    if "silver_r2_key" in combined.columns:
        combined = combined.drop_duplicates(subset=["silver_r2_key"], keep="last")
        combined = combined.sort_values("silver_r2_key", kind="mergesort").reset_index(drop=True)
    combined = combined.reindex(columns=list(TABULAR_INDEX_COLUMNS))
    write_silver_parquet(
        combined,
        idx_pq,
        expected_columns=TABULAR_INDEX_COLUMNS,
        arrow_schema=TABULAR_INDEX_ARROW_SCHEMA,
        source_urls=[f"r2://{bucket_name}/manifests/schema_catalog.parquet"],
        entity_grain="voter_aggregate",
        adapter_id=CLUSTER_INDEX_ADAPTER_ID,
        parser_version=CLUSTER_INDEX_PARSER_VERSION,
        silver_r2_key=idx_key,
        extra_meta={
            "family": family,
            "cluster_count": int(len(combined)),
            "source_r2_keys": ["manifests/schema_catalog.parquet"],
        },
    )
    _verify_cluster_index_parquet(idx_pq, family=family)


def _download_filtered_live_cluster_index(
    *,
    client: R2Client,
    idx_key: str,
    idx_name: str,
    live_obj: Any,
    carried_keys: set[str],
) -> pd.DataFrame:
    """Download one live cluster index and keep only rows in ``carried_keys``."""
    with tempfile.TemporaryDirectory() as td:
        live_idx_path = Path(td) / idx_name
        client.download_to_file(
            idx_key,
            live_idx_path,
            expected_size=live_obj.size,
            expected_etag=live_obj.etag,
        )
        live_df = pd.read_parquet(live_idx_path)
    return live_df[live_df["silver_r2_key"].isin(carried_keys)]


def _merge_live_cluster_indexes(
    silver_v1_root: Path,
    *,
    client: R2Client,
    existing_objects: dict[str, Any],
    carried_keys: set[str],
    staged_keys: set[str],
    stale_index_keys: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Preserve untouched cluster rows from live ``_<family>_cluster_index.parquet`` files.

    Also rebuilds a filtered cluster index from live R2 when a family has no newly staged local
    Parquets, its live cluster index was invalidated as ``stale_cluster_index`` due to
    carry-forward exclusions, and surviving carried artifacts remain for that family.
    """
    merged_families: list[str] = []
    bucket_name = getattr(client, "bucket", DEFAULT_RAW_BUCKET)
    for family in ("tabular", "excel", "tar_bundle"):
        fdir = silver_v1_root / family
        idx_pq = fdir / f"_{family}_cluster_index.parquet"
        idx_key = f"silver/v1/{family}/_{family}_cluster_index.parquet"
        if fdir.is_symlink() or (fdir.exists() and not is_safe_dir(fdir)):
            continue
        parquets = safe_files(fdir, "*.parquet", recursive=False) if is_safe_dir(fdir) else []
        if not parquets:
            if idx_key not in stale_index_keys or idx_key not in existing_objects:
                continue
            fam_prefix = f"silver/v1/{family}/"
            if not any(
                k.startswith(fam_prefix) and not Path(k).name.startswith("_") for k in carried_keys
            ):
                continue
            kept_live = _download_filtered_live_cluster_index(
                client=client,
                idx_key=idx_key,
                idx_name=idx_pq.name,
                live_obj=existing_objects[idx_key],
                carried_keys=carried_keys,
            )
            if kept_live.empty:
                continue
            fdir.mkdir(parents=True, exist_ok=True)
            _write_merged_cluster_index(
                kept_live,
                idx_pq=idx_pq,
                idx_key=idx_key,
                family=family,
                bucket_name=bucket_name,
            )
            merged_families.append(family)
            continue

        if idx_pq not in parquets:
            if idx_key in existing_objects:
                raise ValueError(
                    f"Cannot merge live cluster index for {family}: staged Parquets exist "
                    f"and {idx_key} is live, but local {idx_pq.name} is missing."
                )
            continue
        # A previous --no-auto-rebuild-indexes run may have left stale rows locally.
        local_df = pd.read_parquet(idx_pq)
        staged = local_df["silver_r2_key"].isin(staged_keys)
        kept_live = local_df.iloc[0:0]
        if idx_key in existing_objects:
            kept_live = _download_filtered_live_cluster_index(
                client=client,
                idx_key=idx_key,
                idx_name=idx_pq.name,
                live_obj=existing_objects[idx_key],
                carried_keys=carried_keys,
            )
        if kept_live.empty and staged.all():
            _verify_cluster_index_parquet(idx_pq, family=family)
            continue
        local_df = local_df[staged]
        combined = pd.concat([kept_live, local_df], ignore_index=True)
        _write_merged_cluster_index(
            combined,
            idx_pq=idx_pq,
            idx_key=idx_key,
            family=family,
            bucket_name=bucket_name,
        )
        merged_families.append(family)
    return merged_families
