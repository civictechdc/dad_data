"""Superseded privacy object tombstone registry, 404 verifier, and safe R2/CDN purge CLI.

Pure validation and DI-driven verification helpers (zero import-time I/O or R2 writes).
Entrypoints: `load_tombstones`, `check_no_tombstoned_members`, `verify_tombstones_absent`,
`purge_tombstones`, and CLI `main` (defaults to read-only `--verify`).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import quote, unquote, urlparse

from ddk.catalog_access import CatalogError
from ddk.platform import R2S3StorageAdapter
import httpx

from answers_io import USER_AGENT

SCHEMA_VERSION = "dad_data_privacy_tombstones.v1"
TOMBSTONES_PATH = Path(__file__).resolve().parent / "privacy_tombstones.json"
_CATALOG_PATH = Path(__file__).resolve().parent / "catalog.json"
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_SAFE_KEY_RE = re.compile(r"\Adata/[A-Za-z0-9._/-]+\Z")
_SAFE_REL_RE = re.compile(r"\A[A-Za-z0-9._/-]+\Z")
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


def _norm_sha(raw: str) -> str:
    return raw.strip().lower()


def _norm_key(raw: str) -> str:
    cur = raw.strip()
    for _ in range(4):
        if (decoded := unquote(cur)) == cur:
            break
        cur = decoded
    else:
        raise ValueError(f"Excessive percent-encoding in key: {raw!r}")
    cur = re.sub(r"/+", "/", cur.replace("\\", "/")).lstrip("/")
    parts = cur.split("/")
    if any(part == ".." for part in parts):
        raise ValueError(f"Path traversal in key: {raw!r}")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cur):
        raise ValueError(f"Control/whitespace character in key: {raw!r}")
    return "/".join(part for part in parts if part != ".")


def _validate_remote_key(value: Any, label: str) -> str:
    key = _require_text(value, label)
    if key != value or not _SAFE_KEY_RE.fullmatch(key):
        raise ValueError(f"{label} must be a safe 'data/...' key: {value!r}")
    if key.endswith("/") or "//" in key or any(p in ("", ".", "..") for p in key.split("/")):
        raise ValueError(f"{label} must be a canonical relative key: {key!r}")
    return key


def _validate_hex64(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise ValueError(f"{label} must be 64 lowercase hex characters")
    return value


def _validate_token(token: str, env_name: str) -> str:
    cleaned = token.strip()
    if not cleaned or not all(33 <= ord(ch) <= 126 for ch in cleaned):
        raise ValueError(f"{env_name} is missing or contains invalid header characters")
    return cleaned


def _resolve_bucket(default: str, env: Mapping[str, str] = os.environ) -> str:
    override = env.get("R2_BUCKET_NAME", "").strip()
    val, label = (override, "R2_BUCKET_NAME override") if override else (default, "bucket name")
    if "/" in val or any(ch.isspace() for ch in val):
        raise ValueError(f"Invalid {label}: {val!r}")
    return val


def _parse_registry(path: Path) -> tuple[dict[str, str], tuple[PrivacyTombstone, ...]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unreadable tombstone registry {path}: {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != _REGISTRY_KEYS:
        raise ValueError(f"Registry {path} must have exact keys {sorted(_REGISTRY_KEYS)}")
    if raw["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"Unsupported tombstone schema_version: {raw['schema_version']!r}")
    bucket = _resolve_bucket(_require_text(raw["bucket"], "bucket"), env={})
    base_url = _require_text(raw["public_base_url"], "public_base_url").rstrip("/")
    if not base_url.startswith(("https://", "http://")) or any(ch.isspace() for ch in base_url):
        raise ValueError(f"Invalid public_base_url: {base_url!r}")
    if not isinstance(raw["tombstones"], list):
        raise TypeError("tombstones must be a JSON list")
    seen_keys: set[str] = set()
    parsed: list[PrivacyTombstone] = []
    for idx, entry in enumerate(raw["tombstones"]):
        p = f"tombstones[{idx}]"
        if not isinstance(entry, dict) or set(entry) != _ENTRY_KEYS:
            raise ValueError(f"{p} must have exact keys {sorted(_ENTRY_KEYS)}")
        key = _validate_remote_key(entry["remote_key"], f"{p}.remote_key")
        if key in seen_keys:
            raise ValueError(f"{p}.remote_key duplicates {key!r}")
        seen_keys.add(key)
        sha = _validate_hex64(entry["sha256"], f"{p}.sha256")
        sup = _validate_hex64(entry["superseded_by_release"], f"{p}.superseded_by_release")
        vals = (_require_text(entry[k], f"{p}.{k}") for k in ("table", "issue_ref", "reason"))
        parsed.append(PrivacyTombstone(key, sha, *vals, sup))
    return {"bucket": bucket, "public_base_url": base_url}, tuple(parsed)


def load_tombstones(path: Path = TOMBSTONES_PATH) -> tuple[PrivacyTombstone, ...]:
    """Load and strictly validate the privacy tombstone registry from disk."""
    return _parse_registry(path)[1]


def check_no_tombstoned_members(
    tables: Iterable[Mapping[str, Any]], tombstones: Sequence[PrivacyTombstone]
) -> list[str]:
    """Return errors for any member matching a tombstoned remote_key, url path, or sha256."""
    by_key = {_norm_key(item.remote_key): item for item in tombstones}
    by_sha = {_norm_sha(item.sha256): item for item in reversed(tombstones)}
    errors: list[str] = []
    for table in tables:
        name = table.get("contract_object") or table.get("table_name") or "<unknown>"
        for member in table.get("members", ()):
            if not isinstance(member, Mapping):
                errors.append(f"{name}: invalid non-mapping member entry")
                continue
            for field in ("remote_key", "url"):
                raw_val = member.get(field)
                if not isinstance(raw_val, str) or not raw_val.strip():
                    continue
                target = urlparse(raw_val).path if field == "url" else raw_val
                try:
                    norm_k = _norm_key(target)
                except ValueError as exc:
                    errors.append(f"{name}: invalid member {field} {raw_val!r}: {exc}")
                else:
                    if (hit := by_key.get(norm_k)) is not None:
                        errors.append(f"{name}: {field} {norm_k} is tombstoned ({hit.issue_ref})")
            sha = member.get("sha256")
            if isinstance(sha, str) and sha.strip() and (hit := by_sha.get(_norm_sha(sha))):
                errors.append(f"{name}: sha256 {_norm_sha(sha)} is tombstoned ({hit.issue_ref})")
    return errors


def _default_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, dict[str, str], bytes]:
    hdrs = {**headers, "Accept-Encoding": "identity"}
    hdrs.setdefault("User-Agent", USER_AGENT)
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:
        resp = client.request(method, url, headers=hdrs, content=body)
        return resp.status_code, dict(resp.headers), resp.content


def _verify_with_transport(
    tombstones: Sequence[PrivacyTombstone],
    root: str,
    hdrs: dict[str, str],
    send: TransportFn,
    timeout: float,
) -> list[str]:
    errors: list[str] = []
    for item in tombstones:
        url = f"{root}/{quote(item.remote_key, safe='/')}"
        for method in ("HEAD", "GET"):
            req_hdrs = {**hdrs, "Range": "bytes=0-15"} if method == "GET" else dict(hdrs)
            try:
                status, _, _ = send(method, url, req_hdrs, None, timeout)
            except (httpx.HTTPError, OSError, RuntimeError, TimeoutError) as exc:
                errors.append(f"{item.table}: {method} {item.remote_key} ({type(exc).__name__})")
            else:
                if status != 404:
                    errors.append(f"{item.table}: {method} {item.remote_key} HTTP {status} != 404")
    return errors


def verify_tombstones_absent(
    tombstones: Sequence[PrivacyTombstone],
    *,
    base_url: str,
    transport: TransportFn | None = None,
    timeout: float = 30.0,
) -> list[str]:
    """Fail closed unless HEAD and ranged GET (bytes=0-15) return HTTP 404 for every tombstone."""
    if not tombstones:
        return []
    root, hdrs = base_url.rstrip("/"), {"Cache-Control": "no-cache", "User-Agent": USER_AGENT}
    if transport is not None:
        return _verify_with_transport(tombstones, root, hdrs, transport, timeout)
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:

        def probe(method: str, url: str, h: dict[str, str], body: bytes | None, t: float):
            req_h = {**h, "Accept-Encoding": "identity"}
            with client.stream(method, url, headers=req_h, content=body, timeout=t) as resp:
                return resp.status_code, dict(resp.headers), b""

        return _verify_with_transport(tombstones, root, hdrs, probe, timeout)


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
    if not live_member_keys or not live_member_sha256s:
        raise ValueError("Refusing tombstone purge; live member safety sets must be non-empty.")
    live_keys = {_norm_key(k) for k in live_member_keys}
    live_shas = {_norm_sha(s) for s in live_member_sha256s}
    conflicts = [
        f"{t.table}: {t.remote_key}"
        for t in tombstones
        if _norm_key(t.remote_key) in live_keys or _norm_sha(t.sha256) in live_shas
    ]
    if conflicts:
        raise ValueError("Refusing purge; live release still references:\n" + "\n".join(conflicts))
    keys = [t.remote_key for t in tombstones]
    res: dict[str, Any] = {"dry_run": dry_run, "would_delete": [], "deleted": []}
    res |= {"cdn_purged": False, "verification_errors": []}
    if dry_run:
        return res | {"would_delete": keys}
    deleted = [k for k in keys if (delete_object(k) is None or True)]
    cdn_purged = bool(keys and cdn_purge is not None)
    if cdn_purged and cdn_purge is not None:
        cdn_purge(keys)
    if errors := list(public_verify(tombstones)):
        raise RuntimeError("Tombstone purge public verification failed:\n" + "\n".join(errors))
    return res | {"deleted": deleted, "cdn_purged": cdn_purged}


def fetch_live_member_sets(
    *,
    base_url: str,
    pointer_key: str,
    release_prefix: str,
    transport: TransportFn = _default_transport,
    timeout: float = 30.0,
) -> tuple[str, set[str], set[str]]:
    """Re-read live current.json and release.manifest.json read-only to build safety sets."""
    root, hdrs = base_url.rstrip("/"), {"Cache-Control": "no-cache", "User-Agent": USER_AGENT}

    def get_bytes(key: str) -> bytes:
        url = f"{root}/{quote(key, safe='/')}"
        status, _, body = transport("GET", url, dict(hdrs), None, timeout)
        if status != 200:
            raise RuntimeError(f"Failed to read live {key}: HTTP {status}")
        return body

    ptr = json.loads(get_bytes(pointer_key))
    if not isinstance(ptr, dict):
        raise TypeError("Live pointer payload must be a JSON object")
    rid = _validate_hex64(ptr.get("release_id"), "pointer.release_id")
    rm = ptr.get("release_manifest")
    if rm is not None and not isinstance(rm, dict):
        raise RuntimeError("Live pointer release_manifest must be a JSON object")
    raw_mk = rm.get("remote_key") if isinstance(rm, dict) else None
    fallback = f"{release_prefix.rstrip('/')}/{rid}/catalog/release.manifest.json"
    man_key = _norm_key(raw_mk) if isinstance(raw_mk, str) and raw_mk.strip() else fallback
    if not _SAFE_REL_RE.fullmatch(man_key) or man_key.endswith("/"):
        raise RuntimeError(f"Invalid live manifest key: {man_key!r}")
    man_raw = get_bytes(man_key)
    if isinstance(rm, dict) and rm.get("sha256") is not None:
        exp = _norm_sha(rm["sha256"]) if isinstance(rm["sha256"], str) else ""
        if not _HEX64_RE.fullmatch(exp) or hashlib.sha256(man_raw).hexdigest() != exp:
            raise RuntimeError(f"Live manifest SHA-256 mismatch for {man_key}")
    manifest = json.loads(man_raw)
    if not isinstance(manifest, dict) or manifest.get("release_id") != rid:
        raise RuntimeError("Live manifest release_id does not match pointer release_id")
    if not isinstance(tables := manifest.get("logical_tables"), list):
        raise TypeError("Live manifest logical_tables must be a JSON list")
    members = [m for t in tables if isinstance(t, dict) for m in t.get("members", ())]
    live_keys = {_norm_key(v) for m in members if isinstance(v := m.get("remote_key"), str)}
    live_shas = {_norm_sha(v) for m in members if isinstance(v := m.get("sha256"), str)}
    if not live_keys or not live_shas:
        raise RuntimeError("Live manifest produced empty member safety sets")
    return rid, live_keys, live_shas


def _build_r2_deleter(bucket: str, env: Mapping[str, str] = os.environ) -> Callable[[str], None]:
    admin, acct_id = env.get("R2_ADMIN_TOKEN", ""), env.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    if admin.strip() and acct_id:
        tok = _validate_token(admin, "R2_ADMIN_TOKEN")
        acct, bkt = quote(acct_id, safe=""), quote(bucket, safe="")
        base = f"https://api.cloudflare.com/client/v4/accounts/{acct}/r2/buckets/{bkt}/objects"
        hdrs = {"Authorization": f"Bearer {tok}", "User-Agent": USER_AGENT}

        def delete_rest(key: str) -> None:
            with httpx.Client(follow_redirects=False, timeout=30.0) as client:
                resp = client.delete(f"{base}/{quote(key, safe='/')}", headers=hdrs)
            if resp.status_code not in (200, 204, 404):
                raise RuntimeError(f"R2 REST DELETE failed for {key}: HTTP {resp.status_code}")

        return delete_rest
    s3_vars = ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    if all(env.get(n, "").strip() for n in s3_vars):
        ep, ak, sk = (env[n].strip() for n in s3_vars)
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
    raise RuntimeError("Missing R2 delete credentials for tombstone purge.")


def _build_cdn_purger(
    public_base_url: str, env: Mapping[str, str] = os.environ
) -> Callable[[list[str]], None] | None:
    zone, tok_raw = env.get("CLOUDFLARE_ZONE_ID", "").strip(), env.get("CLOUDFLARE_API_TOKEN", "")
    if not (zone and tok_raw.strip()):
        return None
    tok = _validate_token(tok_raw, "CLOUDFLARE_API_TOKEN")
    url = f"https://api.cloudflare.com/client/v4/zones/{quote(zone, safe='')}/purge_cache"
    hdrs = {"Authorization": f"Bearer {tok}", "User-Agent": USER_AGENT}
    root = public_base_url.rstrip("/")

    def purge(keys: list[str]) -> None:
        urls = [f"{root}/{quote(k, safe='/')}" for k in keys]
        with httpx.Client(follow_redirects=False, timeout=30.0) as client:
            for idx in range(0, len(urls), _CF_PURGE_BATCH_SIZE):
                body = {"files": urls[idx : idx + _CF_PURGE_BATCH_SIZE]}
                resp = client.post(url, headers=hdrs, json=body)
                if resp.status_code != 200:
                    raise RuntimeError(f"Cloudflare purge_cache failed: HTTP {resp.status_code}")
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise RuntimeError(f"purge_cache non-JSON: HTTP {resp.status_code}") from exc
                if not isinstance(data, dict) or data.get("success") is not True:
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
    rid, live_keys, live_shas = fetch_live_member_sets(
        base_url=base_url, pointer_key=dest["pointer_key"], release_prefix=dest["release_prefix"]
    )
    deleter = _build_r2_deleter(_resolve_bucket(meta["bucket"])) if args.purge else lambda _k: None
    result = purge_tombstones(
        tombstones,
        live_member_keys=live_keys,
        live_member_sha256s=live_shas,
        delete_object=deleter,
        public_verify=lambda items: verify_tombstones_absent(items, base_url=base_url),
        cdn_purge=_build_cdn_purger(base_url) if args.purge else None,
        dry_run=not args.purge,
    )
    print(json.dumps({"live_release_id": rid, **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
