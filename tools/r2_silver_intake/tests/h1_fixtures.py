"""Offline Silver client, artifact and schema fixtures."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2ObjectInfo,
    StreamVerificationResult,
    assert_no_private_leaks,
    verify_etag_and_size,
)
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION


class _MockR2Client:
    """Offline mock R2Client recording download/upload/delete operations."""

    def __init__(self, bucket: str = DEFAULT_RAW_BUCKET) -> None:
        self.bucket = bucket
        self.account_id = "174055408ff1560e60601c4d12c561c4"
        self.objects: dict[str, bytes] = {}
        self.downloaded: list[str] = []
        self.uploaded: list[str] = []
        self.deleted: list[str] = []

    def put_raw(self, key: str, raw: bytes) -> tuple[str, str, int]:
        self.objects[key] = raw
        return hashlib.sha256(raw).hexdigest(), hashlib.md5(raw).hexdigest(), len(raw)

    def list_objects(self, prefix: str | None = None) -> list[R2ObjectInfo]:
        return [
            R2ObjectInfo(key=k, size=len(v), etag=hashlib.md5(v).hexdigest())
            for k, v in sorted(self.objects.items())
            if prefix is None or k.startswith(prefix)
        ]

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        raw = src_path.read_bytes()
        self.objects[key] = raw
        self.uploaded.append(key)
        return hashlib.sha256(raw).hexdigest(), hashlib.md5(raw).hexdigest(), len(raw)

    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None:
        self.objects[key] = data
        self.uploaded.append(key)

    def put_json(self, key: str, payload: Any) -> bytes:
        assert_no_private_leaks(payload, label=key)
        raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self.objects[key] = raw
        self.uploaded.append(key)
        return raw

    def stream_verify_object(
        self,
        key: str,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
        capture_max_bytes: int = 0,
    ) -> StreamVerificationResult:
        raw = self.objects[key]
        sha = hashlib.sha256(raw).hexdigest()
        md5 = hashlib.md5(raw).hexdigest()
        verify_etag_and_size(
            key=key,
            expected_size=expected_size,
            actual_size=len(raw),
            expected_etag=expected_etag,
            actual_md5=md5,
        )
        return StreamVerificationResult(
            key=key,
            size=len(raw),
            sha256=sha,
            md5=md5,
            etag=md5,
            body=raw if capture_max_bytes > 0 and len(raw) <= capture_max_bytes else None,
        )

    def download_to_file(
        self,
        key: str,
        dest_path: Path,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
    ) -> StreamVerificationResult:
        if key not in self.objects:
            raise FileNotFoundError(f"Mock R2 object not found: {key}")
        self.downloaded.append(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.objects[key])
        return self.stream_verify_object(
            key, expected_size=expected_size, expected_etag=expected_etag
        )

    def delete_object(self, key: str) -> None:
        self.objects.pop(key, None)
        self.deleted.append(key)


def _df_to_parquet_bytes(df: pd.DataFrame) -> bytes:
    sink = pa.BufferOutputStream()
    table = pa.Table.from_pandas(df, preserve_index=False)
    pq.write_table(table, sink, compression="zstd")
    return sink.getvalue().to_pybytes()


def _stage_enclave_object(
    client: _MockR2Client,
    *,
    family: str,
    filename: str,
    df: pd.DataFrame,
    raw_r2_keys: list[str],
    source_group: str = "test_group",
    extra_meta: dict[str, Any] | None = None,
    receipt_corrupt: bool = False,
    catalog_sha_override: str | None = None,
) -> dict[str, Any]:
    silver_r2_key = f"silver_private/v1/{family}/{filename}"
    receipt_r2_key = f"{silver_r2_key}.sha256.json"
    raw_pq = _df_to_parquet_bytes(df)
    sha, md5, sz = client.put_raw(silver_r2_key, raw_pq)
    if receipt_corrupt:
        client.put_raw(receipt_r2_key, b"{not valid json")
    else:
        em = {
            "source_group": source_group,
            "enclave_classification": ENCLAVE_CLASSIFICATION,
            "silver_prefix": "silver_private/v1",
        }
        if extra_meta:
            em.update(extra_meta)
        rec = {
            "receipt_version": "silver_receipt.v2",
            "visibility": "private",
            "enclave_classification": ENCLAVE_CLASSIFICATION,
            "silver_prefix": "silver_private/v1",
            "silver_r2_key": silver_r2_key,
            "artifact": filename,
            "bytes": sz,
            "size_bytes": sz,
            "sha256": sha,
            "parquet_sha256": sha,
            "md5": md5,
            "rows": len(df),
            "row_count": len(df),
            "col_count": len(df.columns),
            "adapter_id": f"private_{family}",
            "parser_version": "enclave@1.0.0",
            "raw_sha256": {rk: "a" * 64 for rk in raw_r2_keys},
            "raw_input_sha256": {rk: "a" * 64 for rk in raw_r2_keys},
            "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{rk}" for rk in raw_r2_keys],
            "extra_meta": em,
        }
        client.put_raw(
            receipt_r2_key,
            (json.dumps(rec, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": receipt_r2_key,
        "adapter_id": f"private_{family}",
        "parser_version": "enclave@1.0.0",
        "raw_r2_key_count": len(raw_r2_keys),
        "raw_r2_keys": raw_r2_keys,
        "raw_r2_keys_truncated": False,
        "parquet_bytes": sz,
        "parquet_sha256": catalog_sha_override or sha,
        "parquet_md5": md5,
        "row_count": len(df),
        "col_count": len(df.columns),
    }


def _write_schema_catalog(path: Path, rows: list[dict[str, Any]]) -> Path:
    base_cols = {
        "r2_key": "",
        "sha256": "",
        "source_group": "test_group",
        "source_slug": "test_slug",
        "license_class": "public_domain_state",
        "stored_bytes": 100,
        "raw_bytes": 100,
        "declared_ext": ".csv",
        "detected_format": "csv",
        "route": "tabular",
        "columns_json": "[]",
    }
    norm_rows = [{**base_cols, **r} for r in rows]
    pd.DataFrame(norm_rows).to_parquet(path, index=False)
    return path


def _licensed_catalog(tmp_path: Path, *artifacts: dict[str, Any]) -> Path:
    keys = {key for art in artifacts for key in art["raw_r2_keys"]}
    return _write_schema_catalog(
        tmp_path / "reviewed.parquet", [{"r2_key": key} for key in sorted(keys)]
    )
