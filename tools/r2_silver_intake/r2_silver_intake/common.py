"""Guard Silver disk space and PII, write atomic Parquet files, and verify their receipts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Literal

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.io_utils import (
    apply_default_file_mode,
    file_sha256,
    write_parquet_atomic,
    write_text_atomic,
)

ConnectorTier = Literal["A", "B", "C"]
EntityGrain = Literal["voter_aggregate", "public_facility", "election_office", "public_official"]
ReceiptVisibility = Literal["public", "private"]

RECEIPT_VERSION_V2: str = "silver_receipt.v2"
ENCLAVE_CLASSIFICATION: str = "private_enclave_do_not_publish_public"
_VALID_VISIBILITIES: frozenset[str] = frozenset({"public", "private"})
_MAX_SKIPPED_SUMMARY_ITEMS: int = 50
_MAX_SKIPPED_SUMMARY_CHARS: int = 200

MIN_FREE_DISK_GIB: float = 20.0

_GLOBAL_PII_BLOCK_RE = re.compile(
    r"^contact\d*$|"
    r"(^|_)(ssn|social_sec|dob|date_?of_?birth|birth_?date|birth_?year|voter_?id|"
    r"vuid|registrant_?id|state_?voter_?id|voter_?reg(?:_?(?:id|num|number|no))?|"
    r"sos_?voter|ncid|county_?voter_?id|driver_?lic|ip_?addr|user_?ip|remote_?addr|"
    r"contact\d*_?(?:name|email|e_?mail|phone|tel(?:ephone)?|mobile|cell|fax|person|user|"
    r"addr(?:ess)?|info|num(?:ber)?)|"
    r"poc\d*_?(?:name|email|e_?mail|phone|tel(?:ephone)?|mobile|cell|fax|contact|person|user|"
    r"addr(?:ess)?|info|num(?:ber)?)|"
    r"editor\d*|creator\d*|last_?edited_?user\d*|last_?edit_?user\d*|edit_?user\d*|"
    r"created_?user\d*|create_?user\d*|"
    r"modified_?by\d*|updated_?by\d*|last_?edited_?by\d*|edited_?by\d*|created_?by\d*|"
    r"staff_?name\d*|clerk_?name\d*)($|_)",
    re.IGNORECASE,
)

_VOTER_AGG_PII_BLOCK_RE = re.compile(
    r"(^|_)(first_?name|last_?name|middle_?name|full_?name|voter_?name|street_?addr|"
    r"res_?addr|mail_?addr|home_?addr|email\d*|e_?mail\d*|phone\d*|telephone\d*|mobile|cell)($|_)",
    re.IGNORECASE,
)

_VOTER_ROSTER_ID_COOCCUR_RE = re.compile(
    r"(^|_)(vuid|voter_?id|registrant_?id|state_?voter_?id|county_?voter_?id|"
    r"ncid|sos_?voter(?:_?id)?|voter_?reg(?:_?(?:id|num|number|no))?|res_?addr(?:ess)?)($|_)",
    re.IGNORECASE,
)

_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_LOWER_UPPER_RE = re.compile(r"([a-z0-9])([A-Z])")
_COL_SEP_NORM_RE = re.compile(r"[\s\-./]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")


def _normalize_pii_column_name(raw_col: Any) -> str:
    """Split camelCase/acronyms and normalize separators to lowercase snake_case."""
    text = str(raw_col).strip()
    text = _CAMEL_ACRONYM_RE.sub(r"\1_\2", text)
    text = _CAMEL_LOWER_UPPER_RE.sub(r"\1_\2", text)
    text = _COL_SEP_NORM_RE.sub("_", text).lower()
    return _MULTI_UNDERSCORE_RE.sub("_", text).strip("_")


_GRAIN_ALLOWED_PREF_COLS: dict[EntityGrain, frozenset[str]] = {
    "voter_aggregate": frozenset(),
    "public_facility": frozenset(
        {
            "facility_name",
            "facility_address",
            "facility_street_address",
            "facility_city",
            "facility_state",
            "facility_zip",
            "facility_phone",
            "site_name",
            "site_address",
            "polling_place_name",
            "polling_place_address",
            "address",
            "street_address",
            "city",
            "zip",
            "zip_code",
        }
    ),
    "election_office": frozenset(
        {
            "office_name",
            "office_address",
            "office_street_address",
            "office_phone",
            "office_email",
            "office_fax",
            "office_website",
            "official_title",
            "address",
        }
    ),
    "public_official": frozenset(
        {
            "legislator_first_name",
            "legislator_last_name",
            "legislator_name",
            "official_name",
            "official_first_name",
            "official_last_name",
            "candidate_name",
            "candidate_first_name",
            "candidate_last_name",
            "sponsor_name",
            "office_email",
            "office_phone",
        }
    ),
}


def assert_disk_headroom(path: Path, *, min_free_gib: float = MIN_FREE_DISK_GIB) -> float:
    """Fail closed if free disk space on the filesystem containing `path` drops below floor."""
    probe = Path(path).resolve()
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    free_gib = usage.free / (1024**3)
    if free_gib < min_free_gib:
        raise RuntimeError(
            f"Disk headroom floor breached at {probe}: {free_gib:.2f} GiB free < "
            f"{min_free_gib:.2f} GiB minimum."
        )
    return free_gib


def _assert_columns_pii_clean(
    columns: Sequence[Any],
    *,
    entity_grain: EntityGrain,
    context: str = "DataFrame",
) -> None:
    """Enforce global hard PII block + grain-aware allowlist over raw column names."""
    if entity_grain not in _GRAIN_ALLOWED_PREF_COLS:
        raise ValueError(f"Invalid entity_grain: {entity_grain!r}")
    allowed = _GRAIN_ALLOWED_PREF_COLS[entity_grain]
    normed = [_normalize_pii_column_name(c) for c in columns]
    has_roster_id = any(_VOTER_ROSTER_ID_COOCCUR_RE.search(n) for n in normed if n)
    violations: list[str] = []
    for raw_col, col_norm in zip(columns, normed, strict=True):
        col = str(raw_col).strip()
        if _GLOBAL_PII_BLOCK_RE.search(col_norm):
            violations.append(f"{col} (global PII block)")
            continue
        if entity_grain == "voter_aggregate":
            if _VOTER_AGG_PII_BLOCK_RE.search(col_norm):
                violations.append(f"{col} (voter_aggregate PII block)")
            elif has_roster_id and col_norm in ("name", "full_name"):
                violations.append(f"{col} (bare name with voter roster ID)")
        else:
            if _VOTER_AGG_PII_BLOCK_RE.search(col_norm) and col_norm not in allowed:
                violations.append(f"{col} (unprefixed PII column for {entity_grain})")
    if violations:
        raise ValueError(
            f"Entity-grain PII guard blocked {context} ({entity_grain}): {', '.join(violations)}"
        )


def assert_entity_grain_pii_clean(
    df: pd.DataFrame | pa.Table,
    *,
    entity_grain: EntityGrain,
    context: str = "DataFrame",
) -> None:
    """Enforce global hard PII block + grain-aware allowlist before any Parquet write."""
    cols = df.column_names if isinstance(df, pa.Table) else list(df.columns)
    _assert_columns_pii_clean(cols, entity_grain=entity_grain, context=context)


def receipt_path_for(parquet_path: Path) -> Path:
    """Return canonical sibling `.sha256.json` receipt path for a Parquet artifact."""
    p = Path(parquet_path)
    return p.with_name(f"{p.name}.sha256.json")


def _validate_visibility(visibility: str) -> ReceiptVisibility:
    if visibility not in _VALID_VISIBILITIES:
        raise ValueError(
            f"Invalid receipt visibility {visibility!r}; expected 'public' or 'private'."
        )
    return visibility  # type: ignore[return-value]


def _strict_nonneg_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"conservation.{name} must be a non-negative integer, got {value!r}.")
    return value


def _opt_nonneg_int(value: Any, name: str) -> int | None:
    if value is None:
        return None
    return _strict_nonneg_int(value, name)


def _normalize_conservation(
    conservation: Mapping[str, Any] | None,
    *,
    silver_rows: int,
) -> dict[str, Any] | None:
    """Normalize a ``silver_receipt.v2`` conservation block with bounded diagnostics."""
    if conservation is None:
        return None
    if not isinstance(conservation, Mapping):
        raise ValueError("conservation must be a mapping or None.")
    raw_summary = conservation.get("skipped_members_summary")
    if raw_summary is None:
        summary: list[str] = []
    elif isinstance(raw_summary, (str, bytes)) or not isinstance(raw_summary, Sequence):
        raise ValueError("conservation.skipped_members_summary must be a sequence of strings.")
    else:
        summary = [
            str(item)[:_MAX_SKIPPED_SUMMARY_CHARS]
            for item in raw_summary[:_MAX_SKIPPED_SUMMARY_ITEMS]
        ]
    normalized: dict[str, Any] = {
        "raw_rows": _opt_nonneg_int(conservation.get("raw_rows"), "raw_rows"),
        "silver_rows": _strict_nonneg_int(
            conservation.get("silver_rows", silver_rows), "silver_rows"
        ),
        "banner_rows": _strict_nonneg_int(conservation.get("banner_rows", 0), "banner_rows"),
        "header_rows": _strict_nonneg_int(conservation.get("header_rows", 0), "header_rows"),
        "footer_rows": _strict_nonneg_int(conservation.get("footer_rows", 0), "footer_rows"),
        "blank_rows": _strict_nonneg_int(conservation.get("blank_rows", 0), "blank_rows"),
        "bad_rows": _strict_nonneg_int(conservation.get("bad_rows", 0), "bad_rows"),
        "archive_members_total": _opt_nonneg_int(
            conservation.get("archive_members_total"), "archive_members_total"
        ),
        "archive_members_ingested": _opt_nonneg_int(
            conservation.get("archive_members_ingested"), "archive_members_ingested"
        ),
        "archive_members_skipped": _opt_nonneg_int(
            conservation.get("archive_members_skipped"), "archive_members_skipped"
        ),
        "skipped_members_summary": summary,
    }
    for key, val in conservation.items():
        if key not in normalized:
            normalized[str(key)] = val
    return normalized


def _write_pyarrow_table_atomic(
    table: pa.Table,
    path: Path,
    *,
    single_row_group: bool = True,
) -> Path:
    """Write a PyArrow Table atomically as ZSTD-3 Parquet (`0o644`), normalizing large_string."""
    if any(pa.types.is_large_string(f.type) for f in table.schema):
        target_schema = pa.schema(
            [
                pa.field(f.name, pa.string(), nullable=f.nullable, metadata=f.metadata)
                if pa.types.is_large_string(f.type)
                else f
                for f in table.schema
            ],
            metadata=table.schema.metadata,
        )
        table = table.cast(target_schema)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
        kwargs: dict[str, Any] = {
            "compression": "zstd",
            "compression_level": 3,
            "write_statistics": True,
        }
        if single_row_group:
            kwargs["row_group_size"] = max(table.num_rows, 1)
        pq.write_table(table, tmp_path, **kwargs)
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, target)
        tmp_path = None
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def _resolve_enclave_classification(
    visibility: ReceiptVisibility,
    enclave_classification: str | None,
) -> str | None:
    """Validate enclave classification against receipt visibility (fail closed)."""
    if visibility == "public":
        if enclave_classification is not None and str(enclave_classification).strip():
            raise ValueError(
                "Public receipt cannot set enclave_classification "
                f"({enclave_classification!r}); use visibility='private'."
            )
        return None
    if enclave_classification and enclave_classification != ENCLAVE_CLASSIFICATION:
        raise ValueError(
            f"Private receipt enclave_classification must be {ENCLAVE_CLASSIFICATION!r}, "
            f"got {enclave_classification!r}."
        )
    return ENCLAVE_CLASSIFICATION


def _validate_and_normalize_conservation(
    conservation: Mapping[str, Any] | None,
    *,
    actual_row_count: int,
) -> dict[str, Any] | None:
    norm = _normalize_conservation(conservation, silver_rows=actual_row_count)
    if norm is not None and norm["silver_rows"] != actual_row_count:
        raise ValueError(
            f"conservation.silver_rows ({norm['silver_rows']}) does not match "
            f"actual Parquet row count ({actual_row_count})."
        )
    return norm


def _build_receipt_v2_payload(
    target: Path,
    *,
    row_count: int,
    col_count: int,
    sha256_hex: str,
    md5_hex: str,
    size_bytes: int,
    source_urls: Sequence[str],
    entity_grain: EntityGrain,
    tier: ConnectorTier,
    raw_sha256: str | Mapping[str, str] | None,
    extra_meta: Mapping[str, Any] | None,
    visibility: ReceiptVisibility,
    parser_version: str,
    adapter_id: str,
    conservation: Mapping[str, Any] | None,
    silver_r2_key: str | None,
    enclave_classification: str | None,
) -> dict[str, Any]:
    raw_input = dict(raw_sha256) if isinstance(raw_sha256, Mapping) else raw_sha256
    effective_enclave = _resolve_enclave_classification(visibility, enclave_classification)
    norm_conservation = _validate_and_normalize_conservation(
        conservation, actual_row_count=row_count
    )
    receipt: dict[str, Any] = {
        "adapter_id": str(adapter_id),
        "artifact": target.name,
        "bytes": size_bytes,
        "col_count": col_count,
        "conservation": norm_conservation,
        "entity_grain": entity_grain,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "md5": md5_hex,
        "parquet_sha256": sha256_hex,
        "parser_version": str(parser_version),
        "raw_input_sha256": raw_input,
        "raw_sha256": raw_input,
        "receipt_version": RECEIPT_VERSION_V2,
        "row_count": row_count,
        "rows": row_count,
        "sha256": sha256_hex,
        "size_bytes": size_bytes,
        "source_urls": [str(u) for u in source_urls],
        "tier": tier,
        "visibility": visibility,
    }
    if silver_r2_key is not None and str(silver_r2_key).strip():
        receipt["silver_r2_key"] = str(silver_r2_key)
    if effective_enclave is not None and str(effective_enclave).strip():
        receipt["enclave_classification"] = str(effective_enclave)
    if extra_meta:
        receipt["extra_meta"] = dict(extra_meta)
    return receipt


def _emit_receipt_v2(
    target: Path,
    *,
    source_urls: Sequence[str],
    entity_grain: EntityGrain,
    tier: ConnectorTier,
    raw_sha256: str | Mapping[str, str] | None,
    extra_meta: Mapping[str, Any] | None,
    visibility: ReceiptVisibility,
    parser_version: str,
    adapter_id: str,
    conservation: Mapping[str, Any] | None,
    silver_r2_key: str | None,
    enclave_classification: str | None,
) -> Path:
    """Build, leak-check, and atomically write a unified ``silver_receipt.v2`` sidecar."""
    from r2_silver_intake.cli import assert_no_private_leaks, sha256_and_md5_file

    meta = pq.read_metadata(target)
    sha256_hex, md5_hex, size_bytes = sha256_and_md5_file(target)
    receipt = _build_receipt_v2_payload(
        target,
        row_count=int(meta.num_rows),
        col_count=int(meta.num_columns),
        sha256_hex=sha256_hex,
        md5_hex=md5_hex,
        size_bytes=size_bytes,
        source_urls=source_urls,
        entity_grain=entity_grain,
        tier=tier,
        raw_sha256=raw_sha256,
        extra_meta=extra_meta,
        visibility=visibility,
        parser_version=parser_version,
        adapter_id=adapter_id,
        conservation=conservation,
        silver_r2_key=silver_r2_key,
        enclave_classification=enclave_classification,
    )
    rec_path = receipt_path_for(target)
    assert_no_private_leaks(receipt, label=rec_path.name)
    write_text_atomic(json.dumps(receipt, indent=2, sort_keys=True) + "\n", rec_path)
    return rec_path


def stamp_parquet_receipt(
    parquet_path: Path,
    *,
    source_urls: Sequence[str],
    entity_grain: EntityGrain = "voter_aggregate",
    tier: ConnectorTier = "C",
    raw_sha256: str | Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    visibility: ReceiptVisibility = "public",
    parser_version: str = "",
    adapter_id: str = "",
    conservation: Mapping[str, Any] | None = None,
    silver_r2_key: str | None = None,
    enclave_classification: str | None = None,
) -> tuple[Path, Path]:
    """Validate and stamp a unified ``silver_receipt.v2`` onto an existing Parquet file.

    Designed for PyArrow-streamed and DuckDB ``COPY`` Parquet outputs.
    """
    vis = _validate_visibility(visibility)
    target = Path(parquet_path)
    if not target.is_file():
        raise FileNotFoundError(f"Cannot stamp missing Parquet file: {target}")
    if vis == "public":
        schema = pq.read_schema(target)
        _assert_columns_pii_clean(schema.names, entity_grain=entity_grain, context=str(target))
    rec_path = _emit_receipt_v2(
        target,
        source_urls=source_urls,
        entity_grain=entity_grain,
        tier=tier,
        raw_sha256=raw_sha256,
        extra_meta=extra_meta,
        visibility=vis,
        parser_version=parser_version,
        adapter_id=adapter_id,
        conservation=conservation,
        silver_r2_key=silver_r2_key,
        enclave_classification=enclave_classification,
    )
    return target, rec_path


def write_parquet_with_receipt(
    df: pd.DataFrame | pa.Table,
    out_path: Path,
    *,
    source_urls: Sequence[str],
    entity_grain: EntityGrain,
    tier: ConnectorTier,
    raw_sha256: str | Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    single_row_group: bool = True,
    visibility: ReceiptVisibility = "public",
    parser_version: str = "",
    adapter_id: str = "",
    conservation: Mapping[str, Any] | None = None,
    silver_r2_key: str | None = None,
    enclave_classification: str | None = None,
) -> tuple[Path, Path]:
    """Validate PII & receipt metadata, write atomic ZSTD-3 Parquet, and emit receipt v2."""
    from r2_silver_intake.cli import assert_no_private_leaks

    vis = _validate_visibility(visibility)
    if vis == "public":
        assert_entity_grain_pii_clean(df, entity_grain=entity_grain, context=str(out_path))
    target_path = Path(out_path)
    row_count = int(df.num_rows) if isinstance(df, pa.Table) else int(len(df))
    col_count = int(df.num_columns) if isinstance(df, pa.Table) else int(len(df.columns))
    # Pre-validate metadata, enclave classification, conservation, and leaks before disk write.
    draft_receipt = _build_receipt_v2_payload(
        target_path,
        row_count=row_count,
        col_count=col_count,
        sha256_hex="0" * 64,
        md5_hex="0" * 32,
        size_bytes=0,
        source_urls=source_urls,
        entity_grain=entity_grain,
        tier=tier,
        raw_sha256=raw_sha256,
        extra_meta=extra_meta,
        visibility=vis,
        parser_version=parser_version,
        adapter_id=adapter_id,
        conservation=conservation,
        silver_r2_key=silver_r2_key,
        enclave_classification=enclave_classification,
    )
    assert_no_private_leaks(draft_receipt, label=receipt_path_for(target_path).name)
    if isinstance(df, pa.Table):
        target = _write_pyarrow_table_atomic(df, target_path, single_row_group=single_row_group)
    else:
        target = write_parquet_atomic(df, target_path, single_row_group=single_row_group)
    rec_path = _emit_receipt_v2(
        target,
        source_urls=source_urls,
        entity_grain=entity_grain,
        tier=tier,
        raw_sha256=raw_sha256,
        extra_meta=extra_meta,
        visibility=vis,
        parser_version=parser_version,
        adapter_id=adapter_id,
        conservation=conservation,
        silver_r2_key=silver_r2_key,
        enclave_classification=enclave_classification,
    )
    return target, rec_path


def verify_parquet_receipt(parquet_path: Path) -> dict[str, Any]:
    """Fail-closed verification of a Tier C Parquet file against its sibling `.sha256.json`."""
    target = Path(parquet_path)
    rec_path = receipt_path_for(target)
    if not target.is_file():
        raise FileNotFoundError(f"Missing receipt-backed Parquet artifact: {target}")
    if not rec_path.is_file():
        raise FileNotFoundError(f"Missing sibling provenance receipt: {rec_path}")
    receipt = json.loads(rec_path.read_text(encoding="utf-8"))
    actual_sha = file_sha256(target)
    expected_sha = str(receipt.get("parquet_sha256") or "")
    if actual_sha.lower() != expected_sha.lower():
        raise ValueError(
            f"Parquet receipt SHA-256 mismatch for {target}: "
            f"expected {expected_sha}, got {actual_sha}."
        )
    meta = pq.read_metadata(target)
    if int(meta.num_rows) != int(receipt.get("row_count", -1)):
        raise ValueError(
            f"Parquet row count mismatch for {target}: "
            f"disk={meta.num_rows} vs receipt={receipt.get('row_count')}."
        )
    return receipt
