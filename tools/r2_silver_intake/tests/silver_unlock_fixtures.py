"""Local Silver repair fixtures."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from r2_silver_intake.io_utils import write_parquet_atomic


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _FakeR2Client:
    """Minimal in-memory R2 client supporting download_to_file and stream_verify_object."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = dict(objects)
        self.downloaded: list[str] = []

    def download_to_file(self, key: str, dest: Path, **_kwargs: Any) -> Any:
        from types import SimpleNamespace

        if key not in self._objects:
            raise FileNotFoundError(key)
        self.downloaded.append(key)
        body = self._objects[key]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return SimpleNamespace(
            key=key,
            size=len(body),
            sha256=_sha256_bytes(body),
            md5=hashlib.md5(body).hexdigest(),
            etag=hashlib.md5(body).hexdigest(),
            body=None,
        )

    def stream_verify_object(self, key: str, **_kwargs: Any) -> Any:
        from types import SimpleNamespace

        if key not in self._objects:
            raise FileNotFoundError(key)
        self.downloaded.append(key)
        body = self._objects[key]
        return SimpleNamespace(
            key=key,
            size=len(body),
            sha256=_sha256_bytes(body),
            md5=hashlib.md5(body).hexdigest(),
            etag=hashlib.md5(body).hexdigest(),
            body=body,
        )


def _stage_fake_enclave(
    objects: dict[str, bytes],
    tmp_dir: Path,
    *,
    family: str,
    filename: str,
    df: pd.DataFrame,
    raw_r2_keys: list[str],
    source_group: str,
) -> dict[str, Any]:
    pq_path = tmp_dir / filename
    write_parquet_atomic(df, pq_path)
    pq_bytes = pq_path.read_bytes()
    pq_sha = _sha256_bytes(pq_bytes)
    pq_md5 = hashlib.md5(pq_bytes).hexdigest()
    silver_r2_key = f"silver_private/v1/{family}/{filename}"
    receipt_r2_key = f"{silver_r2_key}.sha256.json"
    receipt = {
        "schema_version": "silver_receipt.v2",
        "visibility": "private",
        "enclave_classification": "private_enclave_do_not_publish_public",
        "silver_r2_key": silver_r2_key,
        "parquet_sha256": pq_sha,
        "parquet_bytes": len(pq_bytes),
        "row_count": len(df),
        "entity_grain": "private_enclave_tabular",
        "adapter_id": f"private_{family}",
        "parser_version": "private@1.0.0",
        "source_urls": [f"r2://dad-spicygov-raw/{k}" for k in raw_r2_keys],
        "raw_sha256": {k: "a" * 64 for k in raw_r2_keys},
        "conservation": {
            "raw_rows": len(df),
            "silver_rows": len(df),
            "banner_rows": 0,
            "header_rows": 0,
            "footer_rows": 0,
            "blank_rows": 0,
            "bad_rows": 0,
        },
        "extra_meta": {"source_group": source_group},
    }
    objects[silver_r2_key] = pq_bytes
    objects[receipt_r2_key] = json.dumps(receipt).encode("utf-8")
    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": receipt_r2_key,
        "parquet_sha256": pq_sha,
        "parquet_md5": pq_md5,
        "parquet_bytes": len(pq_bytes),
        "row_count": len(df),
        "raw_r2_keys": raw_r2_keys,
    }
