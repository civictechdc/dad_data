"""Offline-first I/O, caching, benchmark resolution, and catalog selection for rollups.

Dependency tier 2: imports guards, schemas, and ``r2_silver_intake.cli`` verification helpers.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import fnmatch
import json
import os
from pathlib import Path
import tempfile
from typing import Any
import urllib.request

import duckdb
from loguru import logger
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    R2Client,
    sha256_and_md5_file,
    verify_etag_and_size,
)
from r2_silver_intake.cli.silver_gold_rollup_guards import (
    is_pdf_summary_parquet_key,
    is_pdf_tables_parquet_key,
    is_private_enclave_r2_key,
)
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    BENCHMARK_TABLE_NAMES,
    CANARY_CVR_PATTERNS,
    DEFAULT_BENCHMARK_BASE_URL,
    DEFAULT_BENCHMARK_CATALOG_URL,
    DEFAULT_BENCHMARK_USER_AGENT,
    MIN_CATALOG_RELEASE_ORDINAL,
)
from r2_silver_intake.io_utils import (
    DEFAULT_DUCKDB_MAX_TEMP_SIZE,
    DEFAULT_DUCKDB_MEMORY_LIMIT,
    apply_default_file_mode,
    bounded_duckdb_pragmas,
)


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _configure_duckdb(
    con: duckdb.DuckDBPyConnection,
    *,
    memory_limit: str = DEFAULT_DUCKDB_MEMORY_LIMIT,
    temp_directory: Path | None = None,
    max_temp_directory_size: str = DEFAULT_DUCKDB_MAX_TEMP_SIZE,
) -> None:
    con.execute(
        bounded_duckdb_pragmas(
            memory_limit=memory_limit,
            threads=1,
            temp_directory=temp_directory,
            max_temp_directory_size=max_temp_directory_size,
            preserve_insertion_order=True,
        )
    )


def _write_table_deterministic(table: pa.Table, out_path: Path, schema: pa.Schema) -> None:
    """Write a single-row-group ZSTD-3 Parquet atomically with pinned schema and no timestamps."""
    clean_schema = schema.remove_metadata()
    aligned = table.cast(clean_schema)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out_path.parent,
            prefix=f".{out_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
        pq.write_table(
            aligned,
            tmp_path,
            compression="zstd",
            compression_level=3,
            write_statistics=True,
            row_group_size=max(aligned.num_rows, 1),
        )
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, out_path)
        tmp_path = None
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _verify_local_file(
    path: Path,
    *,
    key: str,
    expected_size: int | None = None,
    expected_etag: str | None = None,
    expected_sha256: str | None = None,
) -> tuple[str, str, int] | None:
    if not path.is_file():
        return None
    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(path)
    try:
        verify_etag_and_size(
            key=key,
            expected_size=expected_size,
            actual_size=size_bytes,
            expected_etag=expected_etag,
            actual_md5=md5_hex,
        )
        if expected_sha256 and sha_hex.lower() != expected_sha256.strip().lower():
            raise ValueError(
                f"SHA-256 mismatch for {key}: expected {expected_sha256}, got {sha_hex}"
            )
    except ValueError as exc:
        logger.warning(f"Cached file failed verification ({key}): {exc}")
        return None
    return sha_hex, md5_hex, size_bytes


def _ensure_r2_cached(
    key: str,
    dest_path: Path,
    *,
    client_factory: Any,
    expected_size: int | None = None,
    expected_etag: str | None = None,
    expected_sha256: str | None = None,
) -> Path:
    verified = _verify_local_file(
        dest_path,
        key=key,
        expected_size=expected_size,
        expected_etag=expected_etag,
        expected_sha256=expected_sha256,
    )
    if verified is not None:
        return dest_path
    client: R2Client = client_factory()
    res = client.download_to_file(
        key,
        dest_path,
        expected_size=expected_size,
        expected_etag=expected_etag,
    )
    if expected_sha256 and res.sha256.lower() != expected_sha256.strip().lower():
        dest_path.unlink(missing_ok=True)
        raise ValueError(
            f"Downloaded SHA-256 mismatch for {key}: expected {expected_sha256}, got {res.sha256}"
        )
    return dest_path


def _fetch_bytes_url(url: str, *, user_agent: str = DEFAULT_BENCHMARK_USER_AGENT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def ensure_benchmarks(
    cache_dir: Path,
    *,
    benchmark_dir: Path | None = None,
    catalog_url: str = DEFAULT_BENCHMARK_CATALOG_URL,
    base_url: str = DEFAULT_BENCHMARK_BASE_URL,
    fetcher: Callable[..., bytes] | None = None,
) -> dict[str, Path]:
    """Resolve and SHA-256 verify the 3 published ``eavs-clc`` benchmark Parquets."""
    fetch = fetcher if fetcher is not None else _fetch_bytes_url
    if benchmark_dir is not None:
        paths: dict[str, Path] = {}
        for name in BENCHMARK_TABLE_NAMES:
            p = benchmark_dir / f"{name}.parquet"
            if not p.is_file():
                raise FileNotFoundError(f"Missing benchmark Parquet in --benchmark-dir: {p}")
            paths[name] = p
        return paths

    bench_dir = cache_dir / "benchmarks"
    bench_dir.mkdir(parents=True, exist_ok=True)
    meta_path = bench_dir / "benchmark_manifest_cache.json"

    # Reuse cached benchmark manifest & SHA-256-verified Parquets before touching the network.
    if meta_path.is_file():
        cached_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        cached_paths: dict[str, Path] = {}
        all_ok = True
        for name in BENCHMARK_TABLE_NAMES:
            info = cached_meta.get(name) or {}
            p = bench_dir / f"{name}.parquet"
            exp_sha = str(info.get("sha256") or "")
            exp_size = info.get("size")
            if (
                not exp_sha
                or _verify_local_file(
                    p,
                    key=name,
                    expected_size=int(exp_size) if exp_size is not None else None,
                    expected_sha256=exp_sha,
                )
                is None
            ):
                all_ok = False
                break
            cached_paths[name] = p
        if all_ok:
            return cached_paths

    current = json.loads(fetch(catalog_url).decode("utf-8"))
    rel_key = str((current.get("release_manifest") or {}).get("remote_key") or "").strip()
    if not rel_key:
        raise ValueError(f"Missing release_manifest.remote_key in {catalog_url}")
    rel_bytes = fetch(f"{base_url.rstrip('/')}/{rel_key.lstrip('/')}")
    release = json.loads(rel_bytes.decode("utf-8"))
    tables = {
        str(t.get("table_name") or t.get("name")): t for t in (release.get("logical_tables") or [])
    }

    paths = {}
    new_meta: dict[str, dict[str, Any]] = {}
    for name in BENCHMARK_TABLE_NAMES:
        entry = tables.get(name)
        if not entry or not (entry.get("members") or []):
            raise ValueError(f"Benchmark table {name!r} missing from eavs-clc release manifest.")
        member = entry["members"][0]
        url = str(member["url"])
        exp_sha = str(member["sha256"]).strip().lower()
        exp_size = int(member["size"])
        dest = bench_dir / f"{name}.parquet"
        if (
            _verify_local_file(dest, key=name, expected_size=exp_size, expected_sha256=exp_sha)
            is None
        ):
            payload = fetch(url)
            tmp = dest.with_suffix(".parquet.part")
            tmp.write_bytes(payload)
            if (
                _verify_local_file(tmp, key=name, expected_size=exp_size, expected_sha256=exp_sha)
                is None
            ):
                tmp.unlink(missing_ok=True)
                raise ValueError(f"Downloaded benchmark {name} failed SHA-256/size verification.")
            os.replace(tmp, dest)
        paths[name] = dest
        new_meta[name] = {"sha256": exp_sha, "size": exp_size, "remote_key": member["remote_key"]}
    meta_path.write_text(json.dumps(new_meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return paths


def _hydrate_raw_keys(
    artifact: Mapping[str, Any],
    lineage_entries: Mapping[str, Any],
) -> list[str]:
    silver_key = str(artifact.get("silver_r2_key") or "")
    if artifact.get("raw_r2_keys_truncated"):
        lin = lineage_entries.get(silver_key)
        if not isinstance(lin, Mapping) or "raw_r2_keys" not in lin:
            raise ValueError(
                f"Truncated raw_r2_keys for {silver_key} missing from silver_lineage.v1.json."
            )
        return [str(k) for k in (lin.get("raw_r2_keys") or [])]
    return [str(k) for k in (artifact.get("raw_r2_keys") or [])]


def _matches_canary_cvr(silver_r2_key: str, raw_r2_keys: Sequence[str]) -> bool:
    haystack = " ".join([silver_r2_key, *raw_r2_keys])
    return any(pat.search(haystack) for _, pat in CANARY_CVR_PATTERNS)


def _matches_allowlist(
    silver_r2_key: str,
    allowlist: Sequence[str] | Callable[[Mapping[str, Any]], bool],
    artifact: Mapping[str, Any],
) -> bool:
    if callable(allowlist):
        return bool(allowlist(artifact))
    leaf = silver_r2_key.rsplit("/", 1)[-1]
    return any(
        fnmatch.fnmatch(silver_r2_key, pat) or fnmatch.fnmatch(leaf, pat) for pat in allowlist
    )


def select_catalog_artifacts(
    catalog: Mapping[str, Any],
    lineage: Mapping[str, Any],
    *,
    canary_targets: bool = False,
    curated_allowlist: Mapping[str, Sequence[str] | Callable[[Mapping[str, Any]], bool]]
    | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Select verified public artifacts from ``silver_catalog.v1.json`` and hydrate lineage.

    Preserves the default 3-family selection (``cvr_canonical``, ``enr``, ``pdf_reports``) when
    ``curated_allowlist`` is omitted, and optionally appends explicitly allowlisted families
    (such as ``geojson``, ``tabular``, ``tar_bundle``, ``excel``, or ``pre_normalized_parquets``)
    without admitting private-enclave keys.
    """
    ordinal = int(catalog.get("release_ordinal") or 0)
    if ordinal < MIN_CATALOG_RELEASE_ORDINAL:
        raise ValueError(
            f"silver_catalog.v1.json release_ordinal={ordinal} < {MIN_CATALOG_RELEASE_ORDINAL}"
        )
    families = catalog.get("families") or {}
    lineage_entries = lineage.get("entries") or {}
    selected: dict[str, list[dict[str, Any]]] = {"cvr_canonical": [], "enr": [], "pdf_reports": []}

    for fam in ("cvr_canonical", "enr", "pdf_reports"):
        fam_info = families.get(fam) or {}
        for art in fam_info.get("artifacts") or []:
            sk = str(art.get("silver_r2_key") or "").strip()
            if not sk:
                continue
            if is_private_enclave_r2_key(sk):
                raise ValueError(f"Refusing private-enclave key in public catalog: {sk}")
            if fam == "pdf_reports" and (
                is_pdf_tables_parquet_key(sk) or not is_pdf_summary_parquet_key(sk)
            ):
                continue
            raw_keys = _hydrate_raw_keys(art, lineage_entries)
            if fam == "cvr_canonical" and canary_targets and not _matches_canary_cvr(sk, raw_keys):
                continue
            item = dict(art)
            item["hydrated_raw_r2_keys"] = raw_keys
            selected[fam].append(item)
        selected[fam].sort(key=lambda a: str(a.get("silver_r2_key") or ""))

    if curated_allowlist:
        pre_norm = (catalog.get("pre_normalized_parquets") or {}).get("entries") or []
        for fam, matcher in curated_allowlist.items():
            if fam == "pre_normalized_parquets":
                chosen: list[dict[str, Any]] = []
                for entry in pre_norm:
                    rk = str(entry.get("r2_key") or entry.get("silver_r2_key") or "").strip()
                    if not rk:
                        continue
                    if is_private_enclave_r2_key(rk):
                        raise ValueError(f"Refusing private-enclave key in public catalog: {rk}")
                    if _matches_allowlist(rk, matcher, entry):
                        item = dict(entry)
                        item.setdefault("silver_r2_key", rk)
                        chosen.append(item)
                chosen.sort(key=lambda a: str(a.get("silver_r2_key") or ""))
                selected[fam] = chosen
                continue

            fam_info = families.get(fam) or {}
            chosen = []
            for art in fam_info.get("artifacts") or []:
                sk = str(art.get("silver_r2_key") or "").strip()
                if not sk:
                    continue
                if is_private_enclave_r2_key(sk):
                    raise ValueError(f"Refusing private-enclave key in public catalog: {sk}")
                if not _matches_allowlist(sk, matcher, art):
                    continue
                raw_keys = _hydrate_raw_keys(art, lineage_entries)
                item = dict(art)
                item["hydrated_raw_r2_keys"] = raw_keys
                chosen.append(item)
            chosen.sort(key=lambda a: str(a.get("silver_r2_key") or ""))
            selected[fam] = chosen
    return selected
