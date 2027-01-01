"""Build lineage entries from receipts and verify carried-forward sources."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
from typing import Any

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
)
from r2_silver_intake.cli._release_common import (
    _R2_URL_KEY_RE,
    CLUSTER_INDEX_ADAPTER_ID,
    CLUSTER_INDEX_PARSER_VERSION,
    LIVE_RECEIPT_CAPTURE_MAX_BYTES,
    _utc_now,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
)


def _infer_legacy_adapter_id(
    rec: Mapping[str, Any],
    *,
    silver_r2_key: str,
    family: str,
) -> str:
    if Path(silver_r2_key).name.endswith("_cluster_index.parquet"):
        return CLUSTER_INDEX_ADAPTER_ID
    extra = rec.get("extra_meta")
    extra_map = extra if isinstance(extra, Mapping) else {}
    extractor = str(extra_map.get("extractor") or "").strip()
    if extractor:
        return extractor
    vformats = extra_map.get("vendor_formats")
    if isinstance(vformats, str) and vformats.strip():
        return vformats.strip()
    if isinstance(vformats, (list, tuple)):
        cleaned = [str(v).strip() for v in vformats if str(v).strip()]
        if cleaned:
            return ",".join(cleaned[:5])
    fam_extra = str(extra_map.get("family") or "").strip()
    if fam_extra:
        return fam_extra
    return str(family or "").strip()


def _extract_receipt_lineage_from_dict(
    rec: Mapping[str, Any] | None,
    *,
    silver_r2_key: str = "",
    family: str = "",
    bucket: str = DEFAULT_RAW_BUCKET,
    visibility: str = "public",
    include_full: bool = False,
) -> dict[str, Any]:
    """Extract normalized universal provenance fields from a parsed receipt dict."""
    if visibility not in ("public", "private"):
        raise ValueError(f"Invalid visibility {visibility!r}; expected 'public' or 'private'.")
    allow_private_refs = visibility == "private"

    def _is_disallowed_private_ref(val: str) -> bool:
        return (not allow_private_refs) and _contains_silver_private(val)

    rec_map = rec if isinstance(rec, Mapping) else {}
    extra = rec_map.get("extra_meta")
    extra_map = extra if isinstance(extra, Mapping) else {}
    is_cluster_index = Path(silver_r2_key).name.endswith("_cluster_index.parquet")

    raw_shas = rec_map.get("raw_sha256")
    if not isinstance(raw_shas, Mapping) or not raw_shas:
        raw_shas = rec_map.get("raw_input_sha256")
    raw_input_sha256_count = len(raw_shas) if isinstance(raw_shas, Mapping) else 0

    src_keys_set: set[str] = set()
    if isinstance(raw_shas, Mapping):
        src_keys_set.update(str(k).strip() for k in raw_shas.keys() if str(k).strip())
    single_rk = extra_map.get("source_r2_key")
    if isinstance(single_rk, str) and single_rk.strip():
        src_keys_set.add(single_rk.strip())
    many_rks = extra_map.get("source_r2_keys")
    if isinstance(many_rks, (list, tuple)):
        src_keys_set.update(str(k).strip() for k in many_rks if str(k).strip())

    clean_urls: list[str] = []
    seen_urls: set[str] = set()
    raw_urls = rec_map.get("source_urls")
    if isinstance(raw_urls, (list, tuple)):
        for item in raw_urls:
            s = str(item or "").strip()
            if not s or _is_disallowed_private_ref(s):
                continue
            try:
                assert_no_private_leaks(s, label="receipt_source_url")
            except ValueError:
                continue
            if s not in seen_urls:
                seen_urls.add(s)
                clean_urls.append(s)
            m = _R2_URL_KEY_RE.match(s)
            if m:
                extracted_k = m.group(1).strip().lstrip("/")
                if extracted_k and not _is_disallowed_private_ref(extracted_k):
                    src_keys_set.add(extracted_k)

    for derived_val in (rec_map.get("derived_from"), extra_map.get("derived_from")):
        derived_items: list[str] = []
        if isinstance(derived_val, str):
            derived_items.append(derived_val)
        elif isinstance(derived_val, (list, tuple)):
            derived_items.extend(str(item or "") for item in derived_val)
        elif isinstance(derived_val, Mapping):
            derived_items.extend(str(k or "") for k in derived_val.keys())
        for raw_item in derived_items:
            d_s = raw_item.strip()
            if not d_s or _is_disallowed_private_ref(d_s):
                continue
            m = _R2_URL_KEY_RE.match(d_s)
            if m:
                extracted_k = m.group(1).strip().lstrip("/")
                if extracted_k and not _is_disallowed_private_ref(extracted_k):
                    src_keys_set.add(extracted_k)
            elif d_s.startswith(("http://", "https://")):
                try:
                    assert_no_private_leaks(d_s, label="receipt_derived_from")
                except ValueError:
                    continue
                if d_s not in seen_urls:
                    seen_urls.add(d_s)
                    clean_urls.append(d_s)
            else:
                src_keys_set.add(d_s)

    if is_cluster_index:
        if not src_keys_set:
            src_keys_set.add("manifests/schema_catalog.parquet")
        if not clean_urls:
            clean_urls.append(f"r2://{bucket}/manifests/schema_catalog.parquet")

    raw_r2_keys = sorted(k for k in src_keys_set if k and not _is_disallowed_private_ref(k))
    clean_urls_full = list(clean_urls)
    if not clean_urls_full and raw_r2_keys:
        clean_urls_full = [f"r2://{bucket}/{rk}" for rk in raw_r2_keys]
    clean_urls = clean_urls_full[:200]

    has_source_prov = bool(raw_r2_keys or clean_urls_full)
    adapter_id = str(rec_map.get("adapter_id") or "").strip()
    parser_version = str(rec_map.get("parser_version") or "").strip()
    if not adapter_id and has_source_prov:
        adapter_id = _infer_legacy_adapter_id(
            rec_map,
            silver_r2_key=silver_r2_key,
            family=family,
        )
    if not parser_version and has_source_prov:
        if is_cluster_index:
            parser_version = CLUSTER_INDEX_PARSER_VERSION
        elif str(rec_map.get("receipt_version") or "").strip() == "silver_receipt.v2":
            parser_version = "silver_receipt.v2"
        else:
            parser_version = "legacy_receipt_v1"

    promoted_sha = str(
        rec_map.get("promoted_from_enclave_sha256")
        or extra_map.get("promoted_from_enclave_sha256")
        or ""
    ).strip()
    remapped_from = str(
        rec_map.get("remapped_from_r2_key") or extra_map.get("remapped_from_r2_key") or ""
    ).strip()
    entity_grain = str(rec_map.get("entity_grain") or "").strip()
    source_trust = str(rec_map.get("source_trust") or extra_map.get("source_trust") or "").strip()

    out_lin: dict[str, Any] = {
        "adapter_id": adapter_id,
        "parser_version": parser_version,
        "raw_r2_key_count": len(raw_r2_keys),
        "raw_r2_keys": raw_r2_keys[:200],
        "raw_r2_keys_truncated": len(raw_r2_keys) > 200,
        "source_urls": clean_urls[:200],
        "entity_grain": entity_grain,
        "source_trust": source_trust,
        "promoted_from_enclave_sha256": promoted_sha,
        "remapped_from_r2_key": remapped_from,
        "raw_input_sha256_count": raw_input_sha256_count,
    }
    if include_full:
        out_lin["raw_r2_keys_full"] = raw_r2_keys
        out_lin["source_urls_full"] = clean_urls_full
        out_lin["source_urls_truncated"] = len(clean_urls_full) > 200
    return out_lin


def _extract_receipt_lineage(
    pq_path: Path,
    *,
    silver_r2_key: str = "",
    family: str = "",
    bucket: str = DEFAULT_RAW_BUCKET,
    visibility: str = "public",
    include_full: bool = False,
) -> dict[str, Any]:
    """Read normalized lineage fields from a sibling ``.sha256.json`` receipt."""
    rec_path = Path(str(pq_path) + ".sha256.json")
    rec: dict[str, Any] = {}
    if rec_path.is_file():
        try:
            loaded = json.loads(rec_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                rec = loaded
        except Exception:
            rec = {}
    eff_key = silver_r2_key or pq_path.name
    eff_family = family or pq_path.parent.name
    return _extract_receipt_lineage_from_dict(
        rec,
        silver_r2_key=eff_key,
        family=eff_family,
        bucket=bucket,
        visibility=visibility,
        include_full=include_full,
    )


def _lineage_entry_from_parts(
    *,
    silver_r2_key: str,
    receipt_r2_key: str,
    family: str,
    lineage: Mapping[str, Any],
) -> dict[str, Any]:
    raw_full = list(lineage.get("raw_r2_keys_full") or lineage.get("raw_r2_keys") or [])
    urls_full = list(lineage.get("source_urls_full") or lineage.get("source_urls") or [])
    eff_count = max(int(lineage.get("raw_r2_key_count") or 0), len(raw_full))
    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": receipt_r2_key,
        "family": family,
        "adapter_id": str(lineage.get("adapter_id") or ""),
        "parser_version": str(lineage.get("parser_version") or ""),
        "raw_r2_key_count": eff_count,
        "raw_r2_keys": raw_full,
        "raw_r2_keys_truncated": len(raw_full) < eff_count,
        "truncated_in_catalog": bool(lineage.get("raw_r2_keys_truncated")) or len(raw_full) > 200,
        "source_urls": urls_full,
        "source_urls_count": len(urls_full),
        "raw_input_sha256_count": int(lineage.get("raw_input_sha256_count") or 0),
        "entity_grain": str(lineage.get("entity_grain") or ""),
        "source_trust": str(lineage.get("source_trust") or ""),
        "promoted_from_enclave_sha256": str(lineage.get("promoted_from_enclave_sha256") or ""),
        "remapped_from_r2_key": str(lineage.get("remapped_from_r2_key") or ""),
    }


def _entry_is_lineage_complete(
    entry: Mapping[str, Any] | None,
    art: Mapping[str, Any],
) -> bool:
    if not isinstance(entry, Mapping):
        return False
    if bool(entry.get("raw_r2_keys_truncated")):
        return False
    raw_keys = entry.get("raw_r2_keys")
    if not isinstance(raw_keys, list):
        return False
    expected = max(
        int(entry.get("raw_r2_key_count") or 0),
        int(art.get("raw_r2_key_count") or 0),
    )
    return len(raw_keys) >= expected


def _hydrate_carried_forward_lineage_entries(
    *,
    family_items: Sequence[tuple[str, Mapping[str, Any]]],
    carried_keys: set[str],
    lineage_entries: dict[str, dict[str, Any]],
    prior_lineage_map: Mapping[str, Mapping[str, Any]],
    existing_objects: Mapping[str, Any],
    client: R2Client | None,
    bucket: str,
    hydrate_workers: int,
    visibility: str,
) -> None:
    """Populate untruncated lineage entries for carried-forward artifacts during ``merge_live``."""
    hydrate_targets: list[tuple[str, str, str, Mapping[str, Any], Mapping[str, Any] | None]] = []
    for fam, f_entry in family_items:
        for art in f_entry.get("artifacts") or []:
            ark = str(art.get("silver_r2_key") or "")
            if not ark or ark not in carried_keys or ark in lineage_entries:
                continue
            rec_key = str(art.get("receipt_r2_key") or f"{ark}.sha256.json").strip()
            prior_entry = prior_lineage_map.get(ark)
            if _entry_is_lineage_complete(prior_entry, art):
                assert prior_entry is not None
                lineage_entries[ark] = dict(prior_entry)
                continue
            art_raw_keys = (
                art.get("raw_r2_keys") if isinstance(art.get("raw_r2_keys"), list) else []
            )
            art_expected = int(art.get("raw_r2_key_count") or 0)
            needs_receipt_hydrate = (
                bool(art.get("raw_r2_keys_truncated"))
                or len(art_raw_keys) < art_expected
                or (prior_entry is not None and bool(prior_entry.get("raw_r2_keys_truncated")))
            )
            if (
                needs_receipt_hydrate
                and client is not None
                and hasattr(client, "stream_verify_object")
            ):
                hydrate_targets.append((fam, ark, rec_key, art, prior_entry))
            elif prior_entry is not None:
                lineage_entries[ark] = dict(prior_entry)
            else:
                lineage_entries[ark] = _lineage_entry_from_parts(
                    silver_r2_key=ark,
                    receipt_r2_key=rec_key,
                    family=fam,
                    lineage=art,
                )

    if not hydrate_targets:
        return

    assert client is not None

    def _hydrate_full_one(
        item: tuple[str, str, str, Mapping[str, Any], Mapping[str, Any] | None],
    ) -> tuple[str, dict[str, Any]]:
        fam_name, ark_key, rec_key, art_ref, prior_entry = item
        rec_obj = existing_objects.get(rec_key) if existing_objects else None
        if existing_objects and rec_obj is None:
            fallback = (
                dict(prior_entry)
                if prior_entry is not None
                else _lineage_entry_from_parts(
                    silver_r2_key=ark_key,
                    receipt_r2_key=rec_key,
                    family=fam_name,
                    lineage=art_ref,
                )
            )
            return ark_key, fallback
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
        rec_pq_sha = str(loaded.get("parquet_sha256") or loaded.get("sha256") or "").strip().lower()
        art_pq_sha = str(art_ref.get("parquet_sha256") or "").strip().lower()
        if rec_pq_sha and art_pq_sha and rec_pq_sha != art_pq_sha:
            raise ValueError(
                f"Live receipt parquet_sha256 mismatch for {ark_key}: "
                f"receipt={rec_pq_sha} != catalog={art_pq_sha}"
            )
        if visibility == "public" and _contains_silver_private(loaded):
            raise ValueError(
                f"Refusing public lineage hydration with silver_private leak: {ark_key}"
            )
        lin = _extract_receipt_lineage_from_dict(
            loaded,
            silver_r2_key=ark_key,
            family=fam_name,
            bucket=bucket,
            visibility=visibility,
            include_full=True,
        )
        entry = _lineage_entry_from_parts(
            silver_r2_key=ark_key,
            receipt_r2_key=rec_key,
            family=fam_name,
            lineage=lin,
        )
        assert_no_private_leaks(entry, label=f"hydrated_lineage:{ark_key}")
        if visibility == "public" and _contains_silver_private(entry):
            raise ValueError(
                f"Refusing public lineage hydration with silver_private leak: {ark_key}"
            )
        return ark_key, entry

    max_w = max(1, min(int(hydrate_workers), len(hydrate_targets)))
    if max_w == 1:
        pairs = [_hydrate_full_one(t) for t in hydrate_targets]
    else:
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            pairs = list(pool.map(_hydrate_full_one, hydrate_targets))
    for ark_key, entry in pairs:
        lineage_entries[ark_key] = entry


def _build_silver_lineage_sidecar(
    entries_by_key: Mapping[str, Mapping[str, Any]],
    *,
    catalog_r2_key: str,
    sidecar_r2_key: str,
    visibility: str = "public",
) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    """Build untruncated ``eavs_silver_lineage.v1`` sidecar document + catalog pointer."""
    ordered = {k: dict(entries_by_key[k]) for k in sorted(entries_by_key)}
    trunc_in_cat = sum(1 for e in ordered.values() if e.get("truncated_in_catalog"))
    doc: dict[str, Any] = {
        "schema_version": "eavs_silver_lineage.v1",
        "catalog_r2_key": catalog_r2_key,
        "generated_at_utc": _utc_now(),
        "visibility": visibility,
        "artifact_count": len(ordered),
        "truncated_in_catalog_count": trunc_in_cat,
        "entries": ordered,
    }
    assert_no_private_leaks(doc, label=sidecar_r2_key)
    raw_bytes = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if visibility == "public" and (
        b"silver_private" in raw_bytes.lower() or _contains_silver_private(doc)
    ):
        raise ValueError(f"Refusing public lineage sidecar {sidecar_r2_key}: silver_private leak.")
    pointer = {
        "r2_key": sidecar_r2_key,
        "schema_version": "eavs_silver_lineage.v1",
        "artifact_count": len(ordered),
        "truncated_in_catalog_count": trunc_in_cat,
        "bytes": len(raw_bytes),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "md5": hashlib.md5(raw_bytes).hexdigest(),
    }
    return doc, raw_bytes, pointer


def _fetch_live_lineage_entries(
    client: R2Client | None,
    sidecar_key: str,
    pre_manifests: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    if client is None or sidecar_key not in pre_manifests:
        return {}
    if not hasattr(client, "stream_verify_object"):
        return {}
    obj = pre_manifests[sidecar_key]
    res = client.stream_verify_object(
        sidecar_key,
        expected_size=obj.size,
        expected_etag=obj.etag,
        capture_max_bytes=128 * 1024 * 1024,
    )
    if res.body is None:
        return {}
    try:
        loaded = json.loads(res.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    raw_entries = loaded.get("entries") if isinstance(loaded, dict) else None
    if not isinstance(raw_entries, dict):
        return {}
    return {str(k): dict(v) for k, v in raw_entries.items() if isinstance(v, Mapping)}
