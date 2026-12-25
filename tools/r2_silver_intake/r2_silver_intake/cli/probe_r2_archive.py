#!/usr/bin/env python3
"""Bounded 64 KiB R2 archive schema probe CLI delegating to ``companions.intake.schema_probe``."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import time
from typing import Any

import httpx

from r2_silver_intake.cli import R2Client, load_r2_token
from r2_silver_intake.intake.schema_probe import probe_manifest_entries

_AUDIT_QUARANTINE_VERDICTS = frozenset(
    {
        "MISLABELED_STATE",
        "MISLABELED_CYCLE",
        "EMPTY_OR_CORRUPT",
        "PII_FOUND",
        "PII_REVIEW_REQUIRED",
        "OCR_REQUIRED",
    }
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Bounded 64 KiB schema profiler for R2 archives.")
    p.add_argument("--manifest", type=Path, required=True, help="JSON manifest or tier list file.")
    p.add_argument("--out", type=Path, required=True, help="Output schema_catalog.parquet path.")
    p.add_argument("--unmapped-json", type=Path, default=None, help="Optional cluster summary.")
    p.add_argument("--checkpoint", type=Path, default=None, help="Optional resumable JSONL log.")
    p.add_argument(
        "--audit-json",
        type=Path,
        default=None,
        help="Optional votedatabase_mirror_audit.json for extra fail-closed quarantine keys.",
    )
    p.add_argument(
        "--eavs-data-dir",
        type=Path,
        default=None,
        help="Optional local eavs_clc/data directory to reuse before hitting R2.",
    )
    p.add_argument(
        "--corpora-root",
        type=Path,
        default=None,
        help="Optional local corpora root containing eavs_big_harvests/ to reuse locally.",
    )
    p.add_argument("--env-file", type=Path, default=None, help="Optional .env holding R2 token.")
    p.add_argument("--workers", type=int, default=6, help="Bounded concurrent prefix peekers.")
    p.add_argument(
        "--max-rps",
        type=float,
        default=3.6,
        help="Max R2 REST v4 requests/sec (stay safely under Cloudflare 1,200 req/5min limit).",
    )
    p.add_argument("--limit", type=int, default=0, help="0 = all entries.")
    return p


def load_extra_quarantine_keys(audit_json_path: Path | None) -> dict[str, str]:
    """Extract fail-closed quarantine verdicts from a mirror audit JSON document."""
    if audit_json_path is None or not audit_json_path.is_file():
        return {}
    doc = json.loads(audit_json_path.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for section in ("adjudicated_critical_findings", "flagged_findings", "all_files"):
        for item in doc.get(section) or ():
            if not isinstance(item, dict):
                continue
            rk = str(item.get("r2_key") or "")
            verdict = str(item.get("adjudicated_verdict") or item.get("verdict") or "")
            if rk and verdict in _AUDIT_QUARANTINE_VERDICTS:
                out[rk] = verdict
    return out


def resolve_local_asset_path(
    r2_key: str,
    *,
    eavs_data_dir: Path | None,
    corpora_root: Path | None,
) -> Path | None:
    """Resolve an existing local file corresponding to an archived R2 key before downloading."""
    if corpora_root is not None and r2_key.startswith("raw/tier-bc-harvests/"):
        cand = corpora_root / "eavs_big_harvests" / r2_key.removeprefix("raw/tier-bc-harvests/")
        if cand.is_file():
            return cand
    if eavs_data_dir is not None and r2_key.startswith("raw/core-and-tier-a/"):
        cand = eavs_data_dir / r2_key.removeprefix("raw/core-and-tier-a/")
        if cand.is_file():
            return cand
    return None


def _fetch_r2_prefix_stream(
    client: Any,
    r2_key: str,
    max_bytes: int,
    *,
    http_client: httpx.Client | None = None,
    retries: int = 6,
) -> bytes:
    """Read at most ``max_bytes`` from a private R2 object without downloading the full payload."""
    url = client._object_url(r2_key)
    base_headers = client._headers()
    last_exc: Exception | None = None

    for attempt in range(retries):
        if hasattr(client, "_pace"):
            client._pace()
        req_headers = dict(base_headers)
        req_headers["Range"] = f"bytes=0-{max(max_bytes - 1, 0)}"
        # R2 REST v4 returns HTTP 200 streaming the full object; Connection: close avoids
        # keep-alive drain stalls when closing early after 64 KiB.
        req_headers["Connection"] = "close"
        try:
            if http_client is not None:
                stream_ctx = http_client.stream("GET", url, headers=req_headers, timeout=20.0)
            else:
                stream_ctx = httpx.stream("GET", url, headers=req_headers, timeout=20.0)
            with stream_ctx as resp:
                if resp.status_code == 416:
                    return b""
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise httpx.HTTPStatusError(
                        f"Retryable status {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                resp.raise_for_status()
                buf = bytearray()
                for chunk in resp.iter_bytes(chunk_size=16_384):
                    buf.extend(chunk)
                    if len(buf) >= max_bytes:
                        break
                return bytes(buf[:max_bytes])
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            last_exc = exc
            if isinstance(exc, httpx.HTTPStatusError) and not (
                exc.response.status_code == 429 or exc.response.status_code >= 500
            ):
                raise
            if attempt + 1 < retries:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                    ra = exc.response.headers.get("Retry-After")
                    delay = (
                        min(max(float(ra), 5.0), 65.0)
                        if (ra and ra.isdigit())
                        else min(15.0 * (attempt + 1), 65.0)
                    )
                else:
                    delay = float(min(2**attempt, 10))
                time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    raw = json.loads(args.manifest.read_text(encoding="utf-8"))
    entries = (
        raw
        if isinstance(raw, list)
        else (raw.get("objects") or raw.get("files") or raw.get("entries") or [])
    )
    if args.limit > 0:
        entries = entries[: args.limit]
    extra_quarantine = load_extra_quarantine_keys(args.audit_json)
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(token=token, max_rps=float(args.max_rps))

    # Build expected-size lookup so local disk reuse verifies exact byte match before reading.
    expected_sizes = {
        str(e.get("r2_key") or ""): int(e.get("bytes") or 0) for e in entries if isinstance(e, dict)
    }

    workers = max(1, int(args.workers))
    limits = httpx.Limits(
        max_connections=max(16, workers * 2),
        max_keepalive_connections=max(8, workers),
    )
    with httpx.Client(limits=limits, timeout=20.0) as http_client:

        def _fetch_prefix(r2_key: str, nbytes: int) -> bytes:
            local_path = resolve_local_asset_path(
                r2_key,
                eavs_data_dir=args.eavs_data_dir,
                corpora_root=args.corpora_root,
            )
            if local_path is not None:
                exp_sz = expected_sizes.get(r2_key, 0)
                sz = local_path.stat().st_size
                if exp_sz <= 0 or sz == exp_sz:
                    # For small ZIPs (<= 5 MiB) read full bytes so central directory parses cleanly.
                    with local_path.open("rb") as fh:
                        head = fh.read(nbytes)
                    if head[:4] == b"PK\x03\x04" and sz <= 5 * 1024 * 1024:
                        return local_path.read_bytes()
                    return head
            return _fetch_r2_prefix_stream(
                client,
                r2_key,
                max_bytes=nbytes,
                http_client=http_client,
            )

        _, counts = probe_manifest_entries(
            entries,
            fetch_sample_fn=_fetch_prefix,
            out_parquet=args.out,
            unmapped_json=args.unmapped_json,
            max_workers=workers,
            checkpoint_jsonl=args.checkpoint,
            extra_quarantine_keys=extra_quarantine,
        )
    print(json.dumps({"out": str(args.out), "route_counts": counts}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
