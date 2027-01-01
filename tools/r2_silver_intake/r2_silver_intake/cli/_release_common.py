"""Silver release settings, storage access and source key handling."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

from r2_silver_intake.cli import (
    R2Client,
)
from r2_silver_intake.intake.silver_odcs_gate import (
    silver_family_files,
)

DEFAULT_SHARD_MAX_BYTES = 180 * 1024 * 1024
DEFAULT_SHARD_TARGET_BYTES = 135 * 1024 * 1024
PRIVATE_ENCLAVE_CLASSIFICATION = "private_enclave_do_not_publish_public"
PRE_NORMALIZED_SCHEMA_VERSION = "eavs_pre_normalized_parquets.v1"
CLUSTER_INDEX_ADAPTER_ID = "cluster_index"
CLUSTER_INDEX_PARSER_VERSION = "silver_cluster_index.v2"
LIVE_RECEIPT_CAPTURE_MAX_BYTES = 8 * 1024 * 1024
DERIVED_FAMILY_NAMES: frozenset[str] = frozenset({"derived"})
_SHARDED_KEY_RE = re.compile(r"^(.*?)__part\d{3,}\.parquet$")
_SEAL_KEY_RE = re.compile(r"^manifests/seals/silver_release\.(\d+)\.[^/]+\.seal\.json$")
_R2_URL_KEY_RE = re.compile(r"^r2://[^/]+/(.+)$", re.IGNORECASE)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _read_env_file_map(env_file: Path | None) -> dict[str, str]:
    """Parse key=value pairs from an optional ``.env`` file without echoing values."""
    if env_file is None or not env_file.is_file():
        return {}
    out: dict[str, str] = {}
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cleaned = v.strip().strip('"').strip("'")
        if cleaned:
            out[k.strip()] = cleaned
    return out


def _try_build_verified_s3_cas_adapter(
    *,
    bucket: str,
    account_id: str,
    catalog_key: str,
    env_file: Path | None = None,
    s3_endpoint_url: str | None = None,
    require_s3_cas: bool = False,
) -> Any | None:
    """Build and HEAD-verify ``R2S3StorageAdapter`` only for explicit bucket-matched creds.

    Checks ``DAD_RAW_R2_ACCESS_KEY_ID`` + ``DAD_RAW_R2_SECRET_ACCESS_KEY``, or
    ``R2_ACCESS_KEY_ID`` + ``R2_SECRET_ACCESS_KEY`` ONLY when ``R2_BUCKET_NAME == bucket``.
    Never reads ``REFSPEC_R2_*`` or falls back to ambient ``AWS_*`` credentials.
    """
    file_env = _read_env_file_map(env_file)
    sources: list[dict[str, str]] = [dict(os.environ)]
    if file_env:
        sources.append(file_env)

    access_key = ""
    secret_key = ""
    for src in sources:
        ak = src.get("DAD_RAW_R2_ACCESS_KEY_ID", "").strip()
        sk = src.get("DAD_RAW_R2_SECRET_ACCESS_KEY", "").strip()
        if ak and sk:
            access_key, secret_key = ak, sk
            break
        if src.get("R2_BUCKET_NAME", "").strip() == bucket:
            ak = src.get("R2_ACCESS_KEY_ID", "").strip()
            sk = src.get("R2_SECRET_ACCESS_KEY", "").strip()
            if ak and sk:
                access_key, secret_key = ak, sk
                break

    if not (access_key and secret_key):
        if require_s3_cas:
            raise RuntimeError(
                f"S3 CAS required for bucket {bucket!r}, but no bucket-matching S3 credentials "
                f"were provided (expected DAD_RAW_R2_* or R2_* with R2_BUCKET_NAME={bucket!r})."
            )
        return None

    try:
        from ddk.platform import R2S3StorageAdapter
    except ImportError as exc:
        if require_s3_cas:
            raise RuntimeError(
                "S3 CAS required, but ddk.platform.R2S3StorageAdapter/boto3 is unavailable."
            ) from exc
        print(
            "[publish_silver] WARNING: ddk.platform.R2S3StorageAdapter unavailable; "
            "falling back to REST v4 snapshot + ETag guard.",
            file=sys.stderr,
            flush=True,
        )
        return None

    adapter = R2S3StorageAdapter(
        bucket=bucket,
        account_id=account_id,
        endpoint_url=s3_endpoint_url,
        access_key_id=access_key,
        secret_access_key=secret_key,
        timeout_seconds=120.0,
    )
    try:
        adapter.head_object(catalog_key)
    except Exception as exc:
        err_code = getattr(exc, "code", None)
        if err_code == "CATALOG-OBJECT-MISSING" or "CATALOG-OBJECT-MISSING" in str(exc):
            return adapter
        if require_s3_cas:
            raise RuntimeError(
                f"S3 CAS verification HEAD failed for {bucket}/{catalog_key}: {exc}"
            ) from exc
        print(
            f"[publish_silver] WARNING: S3 CAS HEAD probe denied/failed for "
            f"{bucket}/{catalog_key} ({err_code or type(exc).__name__}); "
            "falling back to REST v4 snapshot + ETag guard.",
            file=sys.stderr,
            flush=True,
        )
        return None
    return adapter


def _normalize_etag(etag: str | None) -> str | None:
    if etag is None:
        return None
    cleaned = str(etag).strip().strip('"').lower()
    return cleaned or None


def _base_unsharded_key(silver_r2_key: str) -> str | None:
    m = _SHARDED_KEY_RE.match(silver_r2_key)
    if not m:
        return None
    return f"{m.group(1)}.parquet"


def _compute_staged_base_keys(staged_keys: set[str]) -> set[str]:
    """Return canonical unsharded base keys for all non-index staged Parquet keys."""
    return {(_base_unsharded_key(k) or k) for k in staged_keys if not Path(k).name.startswith("_")}


def _compute_superseded_live_keys(
    *,
    candidate_keys: Sequence[str] | set[str],
    staged_keys: set[str],
    staged_base_keys: set[str],
) -> set[str]:
    """Return non-staged live Parquet keys replaced via shard transitions.

    Handles ``unsharded -> sharded``, ``sharded -> unsharded``, and ``N -> M < N`` shards.
    """
    superseded: set[str] = set()
    for key in candidate_keys:
        if key.endswith(".sha256.json") or key in staged_keys or Path(key).name.startswith("_"):
            continue
        if (_base_unsharded_key(key) or key) in staged_base_keys:
            superseded.add(key)
    return superseded


def _load_prune_keys_file(path: Path | None, *, allowed_prefix: str) -> set[str]:
    """Load explicit orphan-prune R2 keys (newline text or JSON) scoped to ``allowed_prefix``."""
    if path is None:
        return set()
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return set()
    items: list[str] = []
    if raw.startswith(("[", "{")):
        doc = json.loads(raw)
        if isinstance(doc, list):
            items = [str(x).strip() for x in doc if str(x).strip()]
        elif isinstance(doc, dict):
            seq = doc.get("prune_keys") or doc.get("r2_keys") or doc.get("keys") or []
            items = [str(x).strip() for x in seq if str(x).strip()]
        else:
            raise ValueError(f"Unsupported prune-keys JSON structure in {path}")
    else:
        for line in raw.splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                items.append(s)
    out: set[str] = set()
    for key in items:
        if not key.startswith(allowed_prefix):
            raise ValueError(
                f"Refusing to prune key {key!r} outside allowed prefix {allowed_prefix!r}"
            )
        out.add(key)
    return out


def _fetch_live_catalog(
    client: R2Client,
    catalog_key: str,
    pre_manifests: dict[str, Any],
) -> tuple[dict[str, Any] | None, bytes | None]:
    """Fetch raw bytes and parsed JSON for the live catalog if present in ``pre_manifests``."""
    if catalog_key not in pre_manifests:
        return None, None
    res = client.stream_verify_object(catalog_key, capture_max_bytes=50 * 1024 * 1024)
    if res.body is None:
        raise RuntimeError(f"Live catalog {catalog_key} exceeded 50 MiB capture bound.")
    doc = json.loads(res.body.decode("utf-8"))
    if not isinstance(doc, dict):
        raise RuntimeError(f"Live catalog {catalog_key} is not a JSON object.")
    return doc, res.body


def _has_odcs_family_parquets(silver_v1_root: Path) -> bool:
    return any(silver_family_files(silver_v1_root).values())
