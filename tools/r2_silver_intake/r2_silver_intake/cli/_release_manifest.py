"""Seal and commit a release and prune only verified orphan objects."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
from typing import Any

from r2_silver_intake.cli import (
    R2Client,
    assert_no_private_leaks,
    verify_etag_and_size,
)
from r2_silver_intake.cli._release_common import (
    _SEAL_KEY_RE,
    _normalize_etag,
    _utc_compact,
    _utc_now,
)


def _collect_derived_artifact_sha256s(catalog: Mapping[str, Any]) -> dict[str, str]:
    """Return sorted ``{silver_r2_key: parquet_sha256}`` map for all derived artifacts."""
    out: dict[str, str] = {}
    derived_sec = catalog.get("derived_families")
    if isinstance(derived_sec, Mapping):
        for _fam, f_entry in sorted(derived_sec.items()):
            if not isinstance(f_entry, Mapping):
                continue
            for art in f_entry.get("artifacts") or ():
                if not isinstance(art, Mapping):
                    continue
                rk = str(art.get("silver_r2_key") or "")
                sha = str(art.get("parquet_sha256") or "")
                if rk and sha:
                    out[rk] = sha
    return dict(sorted(out.items()))


def _compute_next_release_ordinal(
    pre_manifests: Mapping[str, Any],
    live_catalog: Mapping[str, Any] | None = None,
) -> int:
    """Compute strictly monotonic next seal ordinal from live seals and prior catalog."""
    existing_ordinals: list[int] = []
    for key in pre_manifests:
        m = _SEAL_KEY_RE.match(str(key))
        if m:
            existing_ordinals.append(int(m.group(1)))
    if isinstance(live_catalog, Mapping):
        for field in ("release_ordinal", "prior_seal_ordinal"):
            val = live_catalog.get(field)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                existing_ordinals.append(val)
    return max(existing_ordinals, default=0) + 1


def _build_release_seal(
    *,
    catalog: Mapping[str, Any],
    catalog_r2_key: str,
    catalog_sha256: str,
    release_ordinal: int,
    snapshot_r2_key: str | None,
    prior_snapshot_r2_key: str | None,
    generated_at_utc: str | None = None,
    label: str = "silver_release.seal.json",
) -> dict[str, Any]:
    """Build deterministic leak-checked ``eavs_silver_release_seal.v1`` payload."""
    seal: dict[str, Any] = {
        "schema_version": "eavs_silver_release_seal.v1",
        "release_ordinal": int(release_ordinal),
        "generated_at_utc": generated_at_utc or _utc_now(),
        "catalog_r2_key": catalog_r2_key,
        "catalog_sha256": catalog_sha256,
        "snapshot_r2_key": snapshot_r2_key,
        "prior_snapshot_r2_key": prior_snapshot_r2_key,
        "odcs_gate": catalog.get("silver_odcs_quality_gate"),
        "pre_pin_blind_audit": catalog.get("pre_pin_blind_audit"),
        "derived_artifact_sha256s": _collect_derived_artifact_sha256s(catalog),
        "summary": catalog.get("summary"),
    }
    assert_no_private_leaks(seal, label=label)
    return seal


def _delete_orphan_keys(
    client: R2Client,
    orphan_keys: Sequence[str],
    *,
    workers: int,
    label: str,
) -> list[str]:
    """Delete post-commit orphan keys concurrently under the client's rate limiter."""
    keys = sorted(orphan_keys)
    if not keys:
        return []
    total = len(keys)
    max_w = max(1, min(int(workers), total))
    done = 0
    if max_w == 1:
        for key in keys:
            client.delete_object(key)
            done += 1
            if done == 1 or done % 200 == 0 or done == total:
                print(f"[{label}] pruned {done}/{total}", flush=True)
        return keys
    with ThreadPoolExecutor(max_workers=max_w) as pool:
        futs = [pool.submit(client.delete_object, key) for key in keys]
        for fut in as_completed(futs):
            fut.result()
            done += 1
            if done == 1 or done % 200 == 0 or done == total:
                print(f"[{label}] pruned {done}/{total}", flush=True)
    return keys


def _compute_orphan_keys(
    *,
    existing_objects: dict[str, Any],
    expected_keys: set[str],
    superseded_keys: set[str],
    explicit_prune_keys: set[str],
    merge_live: bool,
    prune_orphans: bool,
) -> list[str]:
    """Compute sorted orphan R2 keys eligible for deletion strictly post-commit."""
    candidates: set[str] = set()
    for key in explicit_prune_keys:
        if key in existing_objects and key not in expected_keys:
            candidates.add(key)
        if key.endswith(".parquet"):
            rec = f"{key}.sha256.json"
            if rec in existing_objects and rec not in expected_keys:
                candidates.add(rec)
    if prune_orphans:
        for superseded in superseded_keys:
            if superseded in existing_objects and superseded not in expected_keys:
                candidates.add(superseded)
            if superseded.endswith(".parquet"):
                rec = f"{superseded}.sha256.json"
                if rec in existing_objects and rec not in expected_keys:
                    candidates.add(rec)
        if not merge_live:
            candidates |= set(existing_objects.keys()) - expected_keys
    return sorted(candidates)


def _assert_live_catalog_unchanged(
    *,
    client: R2Client,
    s3_adapter: Any | None,
    catalog_key: str,
    prior_etag: str | None,
) -> None:
    """Abort before mutating supporting manifests if live ``catalog_key`` drifted."""
    if s3_adapter is not None:
        try:
            raw_cur = s3_adapter.head_object(catalog_key).get("etag")
            cur_s3_etag = str(raw_cur).strip() or None if raw_cur is not None else None
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-OBJECT-MISSING" or "CATALOG-OBJECT-MISSING" in str(exc):
                cur_s3_etag = None
            else:
                raise
        if cur_s3_etag != prior_etag:
            raise RuntimeError(
                f"Concurrent S3 CAS conflict detected on {catalog_key} "
                f"(expected etag={prior_etag!r}, found {cur_s3_etag!r})."
            )
        return
    mid_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    cur_etag = (
        _normalize_etag(mid_manifests[catalog_key].etag) if catalog_key in mid_manifests else None
    )
    if cur_etag != _normalize_etag(prior_etag):
        raise RuntimeError(
            f"Concurrent modification detected on {catalog_key}: "
            f"expected etag={prior_etag!r}, found {cur_etag!r}"
        )


def _commit_catalog_manifest(
    *,
    client: R2Client,
    s3_adapter: Any | None,
    catalog_key: str,
    catalog: dict[str, Any],
    prior_etag: str | None,
    prior_catalog_bytes: bytes | None,
    pre_manifests: dict[str, Any],
    label: str,
) -> tuple[str, str, str | None, bytes, str]:
    """Archive prior live catalog (if any), write immutable snapshot, and commit live pointer."""
    assert_no_private_leaks(catalog, label=label)
    catalog_bytes = (json.dumps(catalog, indent=2, sort_keys=True) + "\n").encode("utf-8")
    cat_sha = hashlib.sha256(catalog_bytes).hexdigest()
    cat_md5 = hashlib.md5(catalog_bytes).hexdigest()
    catalog_stem = Path(catalog_key).stem
    snapshot_key = f"manifests/snapshots/{catalog_stem}.{_utc_compact()}.json"
    if snapshot_key in pre_manifests:
        snapshot_key = f"manifests/snapshots/{catalog_stem}.{_utc_compact()}.{cat_sha[:8]}.json"

    has_prior_live = (
        prior_catalog_bytes is not None or prior_etag is not None or catalog_key in pre_manifests
    )
    prior_snapshot_key: str | None = None
    prior_bytes: bytes | None = prior_catalog_bytes
    if has_prior_live and prior_bytes is None:
        res = client.stream_verify_object(catalog_key, capture_max_bytes=50 * 1024 * 1024)
        if res.body is None:
            raise RuntimeError(f"Live catalog {catalog_key} exceeded 50 MiB capture bound.")
        prior_bytes = res.body

    if prior_bytes is not None:
        prior_sha = hashlib.sha256(prior_bytes).hexdigest()
        prior_tag = (_normalize_etag(prior_etag) or prior_sha)[:8]
        prior_snapshot_key = (
            f"manifests/snapshots/{catalog_stem}.prior.{prior_tag}.{_utc_compact()}.json"
        )
        if prior_snapshot_key in pre_manifests:
            prior_snapshot_key = (
                f"manifests/snapshots/{catalog_stem}.prior.{prior_tag}."
                f"{_utc_compact()}.{prior_sha[:8]}.json"
            )

    if s3_adapter is not None:
        if prior_snapshot_key is not None and prior_bytes is not None:
            try:
                s3_adapter.put_bytes(
                    prior_snapshot_key,
                    prior_bytes,
                    content_type="application/json",
                    if_none_match=True,
                )
            except Exception as exc:
                err_code = getattr(exc, "code", None)
                if err_code == "CATALOG-REMOTE-CONFLICT" or "CATALOG-REMOTE-CONFLICT" in str(exc):
                    prior_sha = hashlib.sha256(prior_bytes).hexdigest()
                    prior_tag = (_normalize_etag(prior_etag) or prior_sha)[:8]
                    prior_snapshot_key = (
                        f"manifests/snapshots/{catalog_stem}.prior.{prior_tag}."
                        f"{_utc_compact()}.{prior_sha[:8]}.json"
                    )
                    s3_adapter.put_bytes(
                        prior_snapshot_key,
                        prior_bytes,
                        content_type="application/json",
                        if_none_match=True,
                    )
                else:
                    raise
        try:
            s3_adapter.put_bytes(
                snapshot_key,
                catalog_bytes,
                content_type="application/json",
                if_none_match=True,
            )
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-REMOTE-CONFLICT" or "CATALOG-REMOTE-CONFLICT" in str(exc):
                snapshot_key = (
                    f"manifests/snapshots/{catalog_stem}.{_utc_compact()}.{cat_sha[:8]}.json"
                )
                s3_adapter.put_bytes(
                    snapshot_key,
                    catalog_bytes,
                    content_type="application/json",
                    if_none_match=True,
                )
            else:
                raise
        try:
            if prior_etag is not None:
                s3_adapter.put_bytes(
                    catalog_key,
                    catalog_bytes,
                    content_type="application/json",
                    if_match=prior_etag,
                )
            else:
                s3_adapter.put_bytes(
                    catalog_key,
                    catalog_bytes,
                    content_type="application/json",
                    if_none_match=True,
                )
        except Exception as exc:
            err_code = getattr(exc, "code", None)
            if err_code == "CATALOG-REMOTE-CONFLICT" or "CATALOG-REMOTE-CONFLICT" in str(exc):
                raise RuntimeError(
                    f"Concurrent S3 CAS conflict detected on {catalog_key} "
                    f"(expected etag={prior_etag!r})."
                ) from exc
            raise
        readback = client.stream_verify_object(
            catalog_key,
            expected_size=len(catalog_bytes),
            expected_etag=cat_md5,
        )
        if readback.sha256 != cat_sha:
            raise RuntimeError(
                f"Live catalog readback SHA-256 mismatch for {catalog_key}: "
                f"{readback.sha256} != {cat_sha}"
            )
        return "s3_cas", snapshot_key, prior_snapshot_key, catalog_bytes, cat_md5

    # Mode B: REST v4 immutable snapshots + pre-write ETag guard (never send fake If-Match).
    if prior_snapshot_key is not None and prior_bytes is not None:
        client.put_bytes(prior_snapshot_key, prior_bytes, content_type="application/json")
    client.put_json(snapshot_key, catalog)
    mid_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    cur_etag = (
        _normalize_etag(mid_manifests[catalog_key].etag) if catalog_key in mid_manifests else None
    )
    if cur_etag != _normalize_etag(prior_etag):
        raise RuntimeError(
            f"Concurrent modification detected on {catalog_key}: "
            f"expected etag={prior_etag!r}, found {cur_etag!r}"
        )
    written_bytes = client.put_json(catalog_key, catalog)
    written_sha = hashlib.sha256(written_bytes).hexdigest()
    written_md5 = hashlib.md5(written_bytes).hexdigest()
    post_manifests = {obj.key: obj for obj in client.list_objects(prefix="manifests/")}
    verify_etag_and_size(
        key=catalog_key,
        expected_size=len(written_bytes),
        actual_size=post_manifests[catalog_key].size,
        expected_etag=post_manifests[catalog_key].etag,
        actual_md5=written_md5,
    )
    readback = client.stream_verify_object(
        catalog_key,
        expected_size=len(written_bytes),
        expected_etag=written_md5,
    )
    if readback.sha256 != written_sha:
        raise RuntimeError(
            f"Live catalog readback SHA-256 mismatch for {catalog_key}: "
            f"{readback.sha256} != {written_sha}"
        )
    return (
        "rest_v4_snapshot_etag_guard",
        snapshot_key,
        prior_snapshot_key,
        written_bytes,
        written_md5,
    )
