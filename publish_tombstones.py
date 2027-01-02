"""Superseded privacy object tombstone registry, 404 verifier, and safe R2/CDN purge CLI.

Pure validation and DI-driven verification helpers (zero import-time I/O or R2 writes).
Entrypoints: `load_tombstones`, `check_no_tombstoned_members`, `verify_tombstones_absent`,
`purge_tombstones`, and CLI `main` (defaults to read-only `--verify`).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import quote

from ddk.catalog_access import CatalogError
from ddk.platform import R2S3StorageAdapter
import httpx

from answers_io import USER_AGENT

SCHEMA_VERSION = "dad_data_privacy_tombstones.v1"
TOMBSTONES_PATH = Path(__file__).resolve().parent / "privacy_tombstones.json"
_CATALOG_PATH = Path(__file__).resolve().parent / "catalog.json"
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_REGISTRY_KEYS = frozenset({"schema_version", "bucket", "public_base_url", "tombstones"})
_ENTRY_KEYS = frozenset(
    {"remote_key", "sha256", "table", "issue_ref", "reason", "superseded_by_release"}
)
_CF_PURGE_BATCH_SIZE = 30
TransportFn = Callable[..., tuple[int, dict[str, str], bytes]]


@dataclass(frozen=True)
class PrivacyTombstone:
    """One retracted pre-remediation object that must never ship or stay publicly readable."""

    remote_key: str
    sha256: str
    table: str
    issue_ref: str
    reason: str
    superseded_by_release: str


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _validate_remote_key(value: Any, label: str) -> str:
    key = _require_text(value, label)
    if key != value or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise ValueError(f"{label} contains whitespace or control characters: {value!r}")
    if key.startswith("/") or key.endswith("/") or "\\" in key or "//" in key:
        raise ValueError(f"{label} must be a canonical relative key: {key!r}")
    if not key.startswith("data/") or any(part in ("", ".", "..") for part in key.split("/")):
        raise ValueError(f"{label} must be a safe 'data/...' key: {key!r}")
    return key


def _validate_hex64(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise ValueError(f"{label} must be 64 lowercase hex characters")
    return value


def _validate_header_token(token: str, env_name: str) -> str:
    cleaned = token.strip()
    if not cleaned or not all(33 <= ord(ch) <= 126 for ch in cleaned):
        raise ValueError(f"{env_name} is missing or contains invalid header characters")
    return cleaned


def _parse_registry(path: Path) -> tuple[dict[str, str], tuple[PrivacyTombstone, ...]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unreadable tombstone registry {path}: {exc}") from exc
    if not isinstance(raw, dict) or set(raw.keys()) != _REGISTRY_KEYS:
        raise ValueError(f"Tombstone registry {path} must have exact keys {sorted(_REGISTRY_KEYS)}")
    if raw["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"Unsupported tombstone schema_version: {raw['schema_version']!r}")
    bucket = _require_text(raw["bucket"], "bucket")
    if "/" in bucket or any(ch.isspace() for ch in bucket):
        raise ValueError(f"Invalid bucket name: {bucket!r}")
    base_url = _require_text(raw["public_base_url"], "public_base_url").rstrip("/")
    if not base_url.startswith(("https://", "http://")) or any(ch.isspace() for ch in base_url):
        raise ValueError(f"Invalid public_base_url: {base_url!r}")
    if not isinstance(raw["tombstones"], list):
        raise TypeError("tombstones must be a JSON list")

    seen_keys: set[str] = set()
    parsed: list[PrivacyTombstone] = []
    for idx, entry in enumerate(raw["tombstones"]):
        p = f"tombstones[{idx}]"
        if not isinstance(entry, dict) or set(entry.keys()) != _ENTRY_KEYS:
            raise ValueError(f"{p} must have exact keys {sorted(_ENTRY_KEYS)}")
        key = _validate_remote_key(entry["remote_key"], f"{p}.remote_key")
        if key in seen_keys:
            raise ValueError(f"{p}.remote_key duplicates {key!r}")
        seen_keys.add(key)
        sha = _validate_hex64(entry["sha256"], f"{p}.sha256")
        sup = _validate_hex64(entry["superseded_by_release"], f"{p}.superseded_by_release")
        table = _require_text(entry["table"], f"{p}.table")
        ref = _require_text(entry["issue_ref"], f"{p}.issue_ref")
        reason = _require_text(entry["reason"], f"{p}.reason")
        parsed.append(PrivacyTombstone(key, sha, table, ref, reason, sup))
    return {"bucket": bucket, "public_base_url": base_url}, tuple(parsed)


def load_tombstones(path: Path = TOMBSTONES_PATH) -> tuple[PrivacyTombstone, ...]:
    """Load and strictly validate the privacy tombstone registry from disk."""
    return _parse_registry(path)[1]


def check_no_tombstoned_members(
    tables: Iterable[Mapping[str, Any]], tombstones: Sequence[PrivacyTombstone]
) -> list[str]:
    """Return errors for any table member matching a tombstoned remote_key or sha256."""
    by_key = {item.remote_key: item for item in tombstones}
    by_sha: dict[str, PrivacyTombstone] = {}
    for item in tombstones:
        by_sha.setdefault(item.sha256, item)
    errors: list[str] = []
    for table in tables:
        name = table.get("contract_object") or table.get("table_name") or "<unknown>"
        for member in table.get("members", ()):
            if not isinstance(member, Mapping):
                errors.append(f"{name}: invalid non-mapping member entry")
                continue
            key, sha = member.get("remote_key"), member.get("sha256")
            if isinstance(key, str) and (hit := by_key.get(key)) is not None:
                errors.append(f"{name}: member remote_key {key} is tombstoned ({hit.issue_ref})")
            elif isinstance(sha, str) and (hit := by_sha.get(sha)) is not None:
                errors.append(f"{name}: member sha256 {sha} is tombstoned ({hit.issue_ref})")
    return errors


def _default_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, dict[str, str], bytes]:
    req_headers = {**headers, "Accept-Encoding": "identity"}
    req_headers.setdefault("User-Agent", USER_AGENT)
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:
        resp = client.request(method, url, headers=req_headers, content=body)
        return resp.status_code, dict(resp.headers), resp.content


def verify_tombstones_absent(
    tombstones: Sequence[PrivacyTombstone],
    *,
    base_url: str,
    transport: TransportFn | None = None,
    timeout: float = 30.0,
) -> list[str]:
    """Fail closed unless both HEAD and GET return HTTP 404 for every tombstoned object."""
    send, root = transport or _default_transport, base_url.rstrip("/")
    headers = {"Cache-Control": "no-cache", "User-Agent": USER_AGENT}
    errors: list[str] = []
    for item in tombstones:
        url = f"{root}/{quote(item.remote_key, safe='/')}"
        for method in ("HEAD", "GET"):
            try:
                status, _, _ = send(method, url, dict(headers), None, timeout)
            except (httpx.HTTPError, OSError, RuntimeError, TimeoutError) as exc:
                errors.append(
                    f"{item.table} ({item.issue_ref}): {method} {item.remote_key} "
                    f"failed: {type(exc).__name__}"
                )
                continue
            if status != 404:
                errors.append(
                    f"{item.table} ({item.issue_ref}): {method} {item.remote_key} "
                    f"returned HTTP {status} (expected 404)"
                )
    return errors


def purge_tombstones(
    tombstones: Sequence[PrivacyTombstone],
    *,
    live_member_keys: set[str],
    live_member_sha256s: set[str],
    delete_object: Callable[[str], None],
    public_verify: Callable[[Sequence[PrivacyTombstone]], list[str]],
    cdn_purge: Callable[[list[str]], None] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Refuse live overlap, optionally delete tombstoned objects and purge CDN, then verify 404."""
    conflicts = [
        f"{t.table} ({t.issue_ref}): {t.remote_key} (sha256={t.sha256})"
        for t in tombstones
        if t.remote_key in live_member_keys or t.sha256 in live_member_sha256s
    ]
    if conflicts:
        msg = "Refusing tombstone purge; live release still references tombstoned objects:\n"
        raise ValueError(msg + "\n".join(conflicts))
    keys = [item.remote_key for item in tombstones]
    base = {"would_delete": [], "deleted": [], "cdn_purged": False, "verification_errors": []}
    if dry_run:
        return base | {"dry_run": True, "would_delete": keys}
    deleted: list[str] = []
    for key in keys:
        delete_object(key)
        deleted.append(key)
    cdn_purged = bool(keys and cdn_purge is not None)
    if cdn_purged and cdn_purge is not None:
        cdn_purge(keys)
    if errors := list(public_verify(tombstones)):
        raise RuntimeError(
            "Tombstone purge finished but public verification failed:\n" + "\n".join(errors)
        )
    return base | {"dry_run": False, "deleted": deleted, "cdn_purged": cdn_purged}


def fetch_live_member_sets(
    *,
    base_url: str,
    pointer_key: str,
    release_prefix: str,
    transport: TransportFn = _default_transport,
    timeout: float = 30.0,
) -> tuple[str, set[str], set[str]]:
    """Re-read live current.json and release.manifest.json read-only to build safety sets."""
    root = base_url.rstrip("/")
    headers = {"Cache-Control": "no-cache", "User-Agent": USER_AGENT}

    def get_json(key: str) -> Any:
        url = f"{root}/{quote(key, safe='/')}"
        status, _, body = transport("GET", url, headers, None, timeout)
        if status != 200:
            raise RuntimeError(f"Failed to read live {key}: HTTP {status}")
        return json.loads(body)

    release_id = get_json(pointer_key)["release_id"]
    manifest = get_json(f"{release_prefix.rstrip('/')}/{release_id}/catalog/release.manifest.json")
    members = [m for t in manifest["logical_tables"] for m in t["members"]]
    return release_id, {m["remote_key"] for m in members}, {m["sha256"] for m in members}


def _build_r2_deleter(bucket: str, env: Mapping[str, str] = os.environ) -> Callable[[str], None]:
    admin_raw, acct_id = env.get("R2_ADMIN_TOKEN", ""), env.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    if admin_raw.strip() and acct_id:
        token = _validate_header_token(admin_raw, "R2_ADMIN_TOKEN")
        acct, bkt = quote(acct_id, safe=""), quote(bucket, safe="")
        base = f"https://api.cloudflare.com/client/v4/accounts/{acct}/r2/buckets/{bkt}/objects"
        headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}

        def delete_rest(key: str) -> None:
            with httpx.Client(follow_redirects=False, timeout=30.0) as client:
                resp = client.delete(f"{base}/{quote(key, safe='/')}", headers=headers)
            if resp.status_code not in (200, 204, 404):
                raise RuntimeError(f"R2 REST DELETE failed for {key}: HTTP {resp.status_code}")

        return delete_rest
    s3_vars = ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    if all(env.get(name, "").strip() for name in s3_vars):
        ep, ak, sk = (env[name].strip() for name in s3_vars)
        adapter = R2S3StorageAdapter(
            bucket=bucket,
            endpoint_url=ep,
            access_key_id=ak,
            secret_access_key=sk,
            timeout_seconds=60,
        )

        def delete_s3(key: str) -> None:
            try:
                adapter.delete_object(key)
            except CatalogError as exc:
                if exc.code != "CATALOG-OBJECT-MISSING":
                    raise

        return delete_s3
    raise RuntimeError(
        "Missing R2 delete credentials: set R2_ADMIN_TOKEN+CLOUDFLARE_ACCOUNT_ID "
        "or R2_ENDPOINT+R2_ACCESS_KEY_ID+R2_SECRET_ACCESS_KEY."
    )


def _build_cdn_purger(
    public_base_url: str, env: Mapping[str, str] = os.environ
) -> Callable[[list[str]], None] | None:
    zone_id, token_raw = (
        env.get("CLOUDFLARE_ZONE_ID", "").strip(),
        env.get("CLOUDFLARE_API_TOKEN", ""),
    )
    if not (zone_id and token_raw.strip()):
        return None
    token = _validate_header_token(token_raw, "CLOUDFLARE_API_TOKEN")
    endpoint = f"https://api.cloudflare.com/client/v4/zones/{quote(zone_id, safe='')}/purge_cache"
    headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}
    root = public_base_url.rstrip("/")

    def purge(keys: list[str]) -> None:
        urls = [f"{root}/{quote(key, safe='/')}" for key in keys]
        with httpx.Client(follow_redirects=False, timeout=30.0) as client:
            for idx in range(0, len(urls), _CF_PURGE_BATCH_SIZE):
                resp = client.post(
                    endpoint,
                    headers=headers,
                    json={"files": urls[idx : idx + _CF_PURGE_BATCH_SIZE]},
                )
                if resp.status_code != 200 or not resp.json().get("success", False):
                    raise RuntimeError(f"Cloudflare purge_cache failed: HTTP {resp.status_code}")

    return purge


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify or purge tombstoned privacy objects.")
    parser.add_argument("--tombstones", type=Path, default=TOMBSTONES_PATH)
    parser.add_argument("--base-url", default=None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="check HEAD and GET return HTTP 404")
    mode.add_argument("--purge-dry-run", action="store_true", help="show keys without deleting")
    mode.add_argument("--purge", action="store_true", help="delete non-live tombstones and verify")
    args = parser.parse_args(argv)
    meta, tombstones = _parse_registry(args.tombstones)
    base_url = (args.base_url or meta["public_base_url"]).rstrip("/")
    if not args.purge_dry_run and not args.purge:
        if errors := verify_tombstones_absent(tombstones, base_url=base_url):
            print("\n".join(errors), file=sys.stderr)
            return 1
        print(f"Verified {len(tombstones)} tombstoned object(s) return HTTP 404 on HEAD and GET.")
        return 0
    dest = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))["destination"]
    release_id, live_keys, live_shas = fetch_live_member_sets(
        base_url=base_url,
        pointer_key=dest["pointer_key"],
        release_prefix=dest["release_prefix"],
    )
    bucket = os.environ.get("R2_BUCKET_NAME", "").strip() or meta["bucket"]
    result = purge_tombstones(
        tombstones,
        live_member_keys=live_keys,
        live_member_sha256s=live_shas,
        delete_object=_build_r2_deleter(bucket) if args.purge else (lambda _key: None),
        public_verify=lambda items: verify_tombstones_absent(items, base_url=base_url),
        cdn_purge=_build_cdn_purger(base_url) if args.purge else None,
        dry_run=not args.purge,
    )
    print(json.dumps({"live_release_id": release_id, **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
