"""Pooled HTTP downloads, streaming SHA-256 hashing, and bounded DuckDB check connections.

Dependency tier: stdlib + `duckdb` + `httpx` (zero build-plan or contract imports).
Entrypoints: `fetch_published_manifest`, `download_published_file`, `file_sha256`,
and `open_check_duckdb`.
"""

from __future__ import annotations

import atexit
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from functools import cache
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any

import duckdb
import httpx

PUBLISHED = "https://dad.spicygov.ai/ddk-catalogs/eavs-clc/current.json"
FILES = "https://dad.spicygov.ai/data"
USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"
HTTP_MAX_ATTEMPTS = 3
HTTP_RETRY_BACKOFF = 1.0


def sql_quote(value: str) -> str:
    """Single-quote a string literal for DuckDB SQL statements."""
    return "'" + value.replace("'", "''") + "'"


def file_sha256(path: Path) -> str:
    """Compute a file's hex SHA-256 digest via streaming chunks."""
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


@cache
def http_client() -> httpx.Client:
    """Shared connection-pooled HTTP client for published catalog and Parquet fetches."""
    client = httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True)
    atexit.register(client.close)
    return client


def is_retryable_http_error(exc: BaseException) -> bool:
    """Return True for transient network errors, HTTP 429, or 5xx responses."""
    return isinstance(exc, httpx.TransportError) or (
        isinstance(exc, httpx.HTTPStatusError)
        and (exc.response.status_code == 429 or 500 <= exc.response.status_code < 600)
    )


def with_http_retry[T](
    action: Callable[[], T], *, sleep: Callable[[float], None] = time.sleep
) -> T:
    """Run an HTTP operation with bounded exponential backoff on transient failures."""
    for attempt in range(HTTP_MAX_ATTEMPTS):
        try:
            return action()
        except BaseException as exc:
            if is_retryable_http_error(exc) and attempt + 1 < HTTP_MAX_ATTEMPTS:
                sleep(HTTP_RETRY_BACKOFF * (2**attempt))
                continue
            raise
    raise AssertionError("unreachable")


def fetch_published_manifest(
    *,
    published_url: str = PUBLISHED,
    user_agent: str = USER_AGENT,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Resolve `current.json` -> `release.manifest.json` using a pooled client with retry."""
    http, headers = http_client() if client is None else client, {"User-Agent": user_agent}

    def get(url: str) -> httpx.Response:
        resp = http.get(url, headers=headers, timeout=120, follow_redirects=True)
        resp.raise_for_status()
        return resp

    base = published_url.rsplit("/", 1)[0]
    current = with_http_retry(lambda: get(published_url), sleep=sleep).json()
    manifest_info = current.get("release_manifest") or {}
    remote_key = manifest_info.get("remote_key") or (
        f"ddk-catalogs/eavs-clc/releases/{current['release_id']}/catalog/release.manifest.json"
    )
    manifest_url = f"{base.split('/ddk-catalogs/', 1)[0]}/{remote_key.lstrip('/')}"
    resp = with_http_retry(lambda: get(manifest_url), sleep=sleep)
    expected_sha = manifest_info.get("sha256")
    if not expected_sha:
        raise ValueError(f"{published_url}: release_manifest omits sha256")
    if sha256(resp.content).hexdigest() != expected_sha:
        raise ValueError(f"{manifest_url}: manifest sha256 mismatch against current.json")
    return resp.json()


def download_published_file(
    name: Path,
    *,
    members: Mapping[Path, Mapping[str, Any]],
    work_dir: Path,
    files_url: str = FILES,
    user_agent: str = USER_AGENT,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    mkstemp: Callable[..., tuple[int, str]] = tempfile.mkstemp,
) -> Path:
    """Download and verify a published Parquet atomically with FD-safe retries."""
    member = members.get(name)
    if member is None:
        raise FileNotFoundError(f"{name}: not listed in release.manifest.json")
    expected = member.get("sha256")
    if not expected:
        raise ValueError(f"{name}: release.manifest.json omits sha256")
    url = str(member.get("url") or f"{files_url}/{name.as_posix()}")
    path = work_dir / "published" / name
    if path.is_file() and file_sha256(path) == expected:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    http, headers = http_client() if client is None else client, {"User-Agent": user_agent}

    def download() -> Path:
        fd, tmp_name = mkstemp(dir=path.parent, prefix=f".{path.name}.")
        tmp, digest = Path(tmp_name), sha256()
        try:
            with (
                os.fdopen(fd, "wb") as out,
                http.stream(
                    "GET", url, headers=headers, timeout=300, follow_redirects=True
                ) as response,
            ):
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    if chunk:
                        digest.update(chunk)
                        out.write(chunk)
            actual = digest.hexdigest()
            if actual != expected:
                raise ValueError(
                    f"{url}: sha256 {actual} does not match release.manifest.json {expected}"
                )
            os.replace(tmp, path)
            return path
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    return with_http_retry(download, sleep=sleep)


@contextmanager
def open_check_duckdb(
    limits_path: Path,
    *,
    spill_parent: Path | None = None,
) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open a single-threaded DuckDB connection bounded by `answers/limits.json`."""
    limits = json.loads(limits_path.read_text(encoding="utf-8"))
    threads = max(1, int(limits.get("compute_threads", 1)))
    mem_mb = max(1, int(limits.get("memory_bytes", 8 * 1024**3)) // (1024 * 1024))
    tmp_mb = max(1, int(limits.get("scratch_bytes", 8 * 1024**3)) // (1024 * 1024))
    with tempfile.TemporaryDirectory(dir=spill_parent, prefix="answers_duckdb_") as spill_td:
        con = duckdb.connect(config={"threads": threads})
        try:
            con.execute(
                f"SET memory_limit = {sql_quote(f'{mem_mb}MiB')};\n"
                f"SET max_temp_directory_size = {sql_quote(f'{tmp_mb}MiB')};\n"
                f"SET temp_directory = {sql_quote(str(Path(spill_td).resolve()))};\n"
            )
            yield con
        finally:
            con.close()
