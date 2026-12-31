"""Offline fixtures for derived Silver and release checks."""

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
    verify_etag_and_size,
)


def _derived_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "derived_table_id": "mail_rejection_county_2024",
        "state": "GA",
        "geo_grain": "county",
        "geo_id": "13121",
        "k_min": 11,
        "asserted": False,
        "source_trust": "official_or_primary",
        "rule_registry_version": "derived_rules@1.0.0",
        "ballots_cast": 150,
        "voters_active": 400,
        "rejected_count": 12,
        "total_mailed": 180,
        "count": 25,
        "n": 11,
        "ballots_share": 0.08,
        "voters_rate": 0.45,
        "rejected_pct": 4.2,
        "turnout_ratio": 0.62,
        "processing_days": 3,
        "p25": 2,
        "p50": 5,
        "p75": 8,
        "p90": 9,
        "year": 2024,
        "election_year": 2024,
        "is_suppressed": 1,
        "quality_flag": 2,
    }
    row.update(overrides)
    return row


def _write_derived_with_receipt(
    root: Path,
    filename: str,
    rows: list[dict[str, Any]],
    *,
    receipt_overrides: dict[str, Any] | None = None,
    extra_meta: dict[str, Any] | None = None,
    source_r2_key: str = "raw/ga/eavs_2024.csv",
    row_group_size: int | None = None,
) -> tuple[Path, Path]:
    pq_path = root / "derived" / filename
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows)
    if row_group_size is not None:
        tbl = pa.Table.from_pandas(df, preserve_index=False)
        pq.write_table(tbl, pq_path, row_group_size=row_group_size)
    else:
        df.to_parquet(pq_path, index=False, compression="zstd")

    raw_bytes = pq_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    md5 = hashlib.md5(raw_bytes).hexdigest()
    rec: dict[str, Any] = {
        "receipt_version": "silver_receipt.v2",
        "visibility": "public",
        "artifact": pq_path.name,
        "silver_r2_key": f"silver/v1/derived/{pq_path.name}",
        "bytes": len(raw_bytes),
        "size_bytes": len(raw_bytes),
        "sha256": sha,
        "parquet_sha256": sha,
        "md5": md5,
        "rows": len(df),
        "row_count": len(df),
        "col_count": len(df.columns),
        "adapter_id": "derived_builder",
        "parser_version": "derived@1.0.0",
        "asserted": False,
        "disclosure_control": {
            "k_min": 11,
            "rule_registry": "derived_rules@1.0.0",
            "suppressed_record_share": 0.04,
        },
        "raw_sha256": {source_r2_key: "1" * 64},
        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{source_r2_key}"],
        "extra_meta": dict(extra_meta or {"source_group": "ga_derived"}),
    }
    if receipt_overrides:
        for k, v in receipt_overrides.items():
            if v is None:
                rec.pop(k, None)
            else:
                rec[k] = v
    rec_path = Path(str(pq_path) + ".sha256.json")
    rec_path.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return pq_path, rec_path


class _MockR2Client:
    """In-memory mock R2 client for deterministic publish/merge-live/seal verification."""

    def __init__(self, bucket: str = DEFAULT_RAW_BUCKET) -> None:
        self.bucket = bucket
        self.account_id = "174055408ff1560e60601c4d12c561c4"
        self.objects: dict[str, bytes] = {}
        self.ops: list[tuple[str, str]] = []

    def list_objects(self, prefix: str | None = None) -> list[R2ObjectInfo]:
        self.ops.append(("list", prefix or ""))
        return [
            R2ObjectInfo(key=k, size=len(v), etag=hashlib.md5(v).hexdigest())
            for k, v in sorted(self.objects.items())
            if prefix is None or k.startswith(prefix)
        ]

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        raw = src_path.read_bytes()
        self.objects[key] = raw
        self.ops.append(("put_file", key))
        return hashlib.sha256(raw).hexdigest(), hashlib.md5(raw).hexdigest(), len(raw)

    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None:
        self.objects[key] = data
        self.ops.append(("put_bytes", key))

    def put_json(self, key: str, payload: Any) -> bytes:
        raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self.objects[key] = raw
        self.ops.append(("put_json", key))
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
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.objects[key])
        return self.stream_verify_object(
            key, expected_size=expected_size, expected_etag=expected_etag
        )

    def delete_object(self, key: str) -> None:
        self.objects.pop(key, None)
        self.ops.append(("delete", key))


def _write_tabular_with_receipt(root: Path, filename: str, df: pd.DataFrame) -> Path:
    pq_path = root / "tabular" / filename
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(pq_path, index=False, compression="zstd")
    raw = pq_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    md5 = hashlib.md5(raw).hexdigest()
    rec = {
        "receipt_version": "silver_receipt.v2",
        "visibility": "public",
        "adapter_id": "tabular",
        "parser_version": "tabular@2.0.0",
        "artifact": pq_path.name,
        "silver_r2_key": f"silver/v1/tabular/{pq_path.name}",
        "bytes": len(raw),
        "size_bytes": len(raw),
        "sha256": sha,
        "parquet_sha256": sha,
        "md5": md5,
        "rows": len(df),
        "row_count": len(df),
        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/results.csv"],
        "raw_sha256": {"raw/id/results.csv": "2" * 64},
        "extra_meta": {"source_group": pq_path.stem.split("__", 1)[0], "header_sig": "sig1"},
    }
    Path(str(pq_path) + ".sha256.json").write_text(
        json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return pq_path


def _write_schema_catalog(path: Path, rows: list[dict[str, Any]]) -> Path:
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path
