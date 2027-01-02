"""Fail-fast Silver Parquet writer with PARQUET_TABLE_COLUMNS, PII, and receipt v2 enforcement."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import re
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

from r2_silver_intake.common import (
    ENCLAVE_CLASSIFICATION,
    ConnectorTier,
    EntityGrain,
    ReceiptVisibility,
    assert_entity_grain_pii_clean,
    receipt_path_for,
)
from r2_silver_intake.common import (
    stamp_parquet_receipt as _common_stamp_parquet_receipt,
)
from r2_silver_intake.common import (
    write_parquet_with_receipt as _common_write_parquet_with_receipt,
)
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE
from r2_silver_intake.intake.registry import (
    SCHEMA_CATALOG_ARROW_SCHEMA,
    SCHEMA_CATALOG_COLUMNS,
    SCHEMA_CATALOG_EXTENDED_ARROW_SCHEMA,
    SCHEMA_CATALOG_OPTIONAL_VALIDITY_COLUMNS,
)
from r2_silver_intake.io_utils import apply_arrow_schema, write_parquet_atomic, write_text_atomic

_MAX_EXCLUDED_REASON_CHARS: int = 240
_PUBLIC_FORBIDDEN_EXCLUDED_TOKENS: tuple[str, ...] = (
    PRIVATE_RESTRICTED_LICENSE.lower(),
    "silver_private/",
    ENCLAVE_CLASSIFICATION.lower(),
    "private_enclave_restricted",
)

__all__ = [
    "assert_public_excluded_inputs_clean",
    "sanitize_excluded_input_reasons",
    "sanitize_excluded_input_sha256",
    "stamp_parquet_receipt",
    "validate_table_columns",
    "write_parquet_with_receipt",
    "write_schema_catalog",
    "write_silver_parquet",
]


def sanitize_excluded_input_sha256(
    excluded_input_sha256: Mapping[str, str] | None,
) -> dict[str, str]:
    """Normalize optional ``excluded_input_sha256`` mapping to deterministic lowercase hex."""
    if excluded_input_sha256 is None:
        return {}
    if not isinstance(excluded_input_sha256, Mapping):
        raise ValueError("excluded_input_sha256 must be a mapping or None.")
    cleaned: dict[str, str] = {}
    for raw_k, raw_v in excluded_input_sha256.items():
        key = str(raw_k).strip()
        val = str(raw_v).strip().lower()
        if key and val:
            cleaned[key] = val
    return {k: cleaned[k] for k in sorted(cleaned)}


def sanitize_excluded_input_reasons(
    excluded_input_reasons: Mapping[str, str] | None,
) -> dict[str, str]:
    """Normalize optional ``excluded_input_reasons`` mapping with bounded clean strings."""
    if excluded_input_reasons is None:
        return {}
    if not isinstance(excluded_input_reasons, Mapping):
        raise ValueError("excluded_input_reasons must be a mapping or None.")
    cleaned: dict[str, str] = {}
    for raw_k, raw_v in excluded_input_reasons.items():
        key = str(raw_k).strip()
        val = re.sub(r"\s+", " ", str(raw_v or "")).strip()[:_MAX_EXCLUDED_REASON_CHARS]
        if key and val:
            cleaned[key] = val
    return {k: cleaned[k] for k in sorted(cleaned)}


def assert_public_excluded_inputs_clean(
    fields: Mapping[str, Mapping[str, str]],
    *,
    visibility: ReceiptVisibility,
    label: str,
) -> None:
    """Fail closed on private path/secret leaks and, for public outputs, private/enclave tokens."""
    from r2_silver_intake.cli import assert_no_private_leaks

    non_empty = {k: dict(v) for k, v in fields.items() if v}
    if not non_empty:
        return
    assert_no_private_leaks(non_empty, label=label)
    if visibility != "public":
        return
    for field_name, mapping in non_empty.items():
        for raw_k, raw_v in mapping.items():
            for part_name, text in (("key", str(raw_k)), ("value", str(raw_v))):
                low = text.lower()
                for tok in _PUBLIC_FORBIDDEN_EXCLUDED_TOKENS:
                    if tok in low:
                        raise ValueError(
                            f"Forbidden private/enclave token {tok!r} detected in public "
                            f"{label} ({field_name} {part_name})."
                        )


def _prepare_excluded_receipt_fields(
    excluded_input_sha256: Mapping[str, str] | None,
    excluded_input_reasons: Mapping[str, str] | None,
    *,
    visibility: ReceiptVisibility,
    label: str,
) -> dict[str, dict[str, str]]:
    """Sanitize and leak-check excluded-input receipt fields before any disk write."""
    norm_shas = sanitize_excluded_input_sha256(excluded_input_sha256)
    norm_reasons = sanitize_excluded_input_reasons(excluded_input_reasons)
    fields: dict[str, dict[str, str]] = {}
    if norm_shas:
        fields["excluded_input_sha256"] = norm_shas
    if norm_reasons:
        fields["excluded_input_reasons"] = norm_reasons
    if fields:
        assert_public_excluded_inputs_clean(fields, visibility=visibility, label=label)
    return fields


def _attach_excluded_receipt_fields(
    rec_path: Path,
    fields: Mapping[str, Mapping[str, str]],
) -> Path:
    """Attach sanitized excluded-input fields to a written v2 receipt atomically."""
    if not fields:
        return rec_path
    from r2_silver_intake.cli import assert_no_private_leaks

    payload = json.loads(rec_path.read_text(encoding="utf-8"))
    for key, val in fields.items():
        payload[key] = dict(val)
    assert_no_private_leaks(payload, label=rec_path.name)
    write_text_atomic(json.dumps(payload, indent=2, sort_keys=True) + "\n", rec_path)
    return rec_path


def validate_table_columns(
    df: pd.DataFrame | pa.Table,
    expected_columns: Sequence[str],
    *,
    context: str,
) -> None:
    """Fail fast if any required contract column is missing or misspelled.

    Prevents silent degradation where backward-compatible readers turn typoed
    columns into all-NULL features downstream.
    """
    actual = list(df.column_names) if isinstance(df, pa.Table) else list(df.columns)
    expected = list(expected_columns)
    missing = [c for c in expected if c not in actual]
    extra = [c for c in actual if c not in expected]
    if missing or extra:
        raise ValueError(
            f"Column contract violation for {context}: missing={missing} extra={extra}"
        )


def write_schema_catalog(df: pd.DataFrame, out_path: Path) -> Path:
    """Write ``schema_catalog.parquet`` with centralized Arrow schema enforcement.

    Accepts either the canonical 23-column schema or the 25-column enriched schema that adds
    both ``data_validity_status`` and ``invalid_data_reason``.
    """
    has_validity_cols = any(c in df.columns for c in SCHEMA_CATALOG_OPTIONAL_VALIDITY_COLUMNS)
    expected_cols = (
        SCHEMA_CATALOG_COLUMNS + SCHEMA_CATALOG_OPTIONAL_VALIDITY_COLUMNS
        if has_validity_cols
        else SCHEMA_CATALOG_COLUMNS
    )
    target_schema = (
        SCHEMA_CATALOG_EXTENDED_ARROW_SCHEMA if has_validity_cols else SCHEMA_CATALOG_ARROW_SCHEMA
    )
    validate_table_columns(df, expected_cols, context=str(out_path))
    ordered = df.loc[:, list(expected_cols)].copy()
    typed = apply_arrow_schema(ordered, target_schema)
    return write_parquet_atomic(typed, Path(out_path), single_row_group=True)


def stamp_parquet_receipt(
    parquet_path: Path,
    *,
    source_urls: Sequence[str],
    entity_grain: EntityGrain = "voter_aggregate",
    tier: ConnectorTier = "C",
    raw_sha256: str | Mapping[str, str] | None = None,
    excluded_input_sha256: Mapping[str, str] | None = None,
    excluded_input_reasons: Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    visibility: ReceiptVisibility = "public",
    parser_version: str = "",
    adapter_id: str = "",
    conservation: Mapping[str, Any] | None = None,
    silver_r2_key: str | None = None,
    enclave_classification: str | None = None,
) -> tuple[Path, Path]:
    """Validate and stamp a ``silver_receipt.v2`` (with optional excluded-input parity)."""
    rec_label = receipt_path_for(Path(parquet_path)).name
    excluded_fields = _prepare_excluded_receipt_fields(
        excluded_input_sha256,
        excluded_input_reasons,
        visibility=visibility,
        label=rec_label,
    )
    target, rec_path = _common_stamp_parquet_receipt(
        parquet_path,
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
    _attach_excluded_receipt_fields(rec_path, excluded_fields)
    return target, rec_path


def write_parquet_with_receipt(
    df: pd.DataFrame | pa.Table,
    out_path: Path,
    *,
    source_urls: Sequence[str],
    entity_grain: EntityGrain,
    tier: ConnectorTier,
    raw_sha256: str | Mapping[str, str] | None = None,
    excluded_input_sha256: Mapping[str, str] | None = None,
    excluded_input_reasons: Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    single_row_group: bool = True,
    visibility: ReceiptVisibility = "public",
    parser_version: str = "",
    adapter_id: str = "",
    conservation: Mapping[str, Any] | None = None,
    silver_r2_key: str | None = None,
    enclave_classification: str | None = None,
) -> tuple[Path, Path]:
    """Write atomic ZSTD-3 Parquet and emit ``silver_receipt.v2`` with excluded-input parity."""
    rec_label = receipt_path_for(Path(out_path)).name
    excluded_fields = _prepare_excluded_receipt_fields(
        excluded_input_sha256,
        excluded_input_reasons,
        visibility=visibility,
        label=rec_label,
    )
    target, rec_path = _common_write_parquet_with_receipt(
        df,
        out_path,
        source_urls=source_urls,
        entity_grain=entity_grain,
        tier=tier,
        raw_sha256=raw_sha256,
        extra_meta=extra_meta,
        single_row_group=single_row_group,
        visibility=visibility,
        parser_version=parser_version,
        adapter_id=adapter_id,
        conservation=conservation,
        silver_r2_key=silver_r2_key,
        enclave_classification=enclave_classification,
    )
    _attach_excluded_receipt_fields(rec_path, excluded_fields)
    return target, rec_path


def _dataframe_to_arrow_table(df: pd.DataFrame, schema: pa.Schema) -> pa.Table:
    """Coerce scalars via ``apply_arrow_schema`` and emit a clean ``pa.Table`` (no bad metadata).

    Pandas ``ArrowDtype(pa.list_(...))`` leaks ``"numpy_type": "list<...>[pyarrow]"`` metadata
    that breaks ``pd.read_parquet()``; building a pure ``pa.Table`` avoids that completely.
    """
    scalar_fields = [(f.name, f.type) for f in schema if not pa.types.is_nested(f.type)]
    coerced = apply_arrow_schema(df, scalar_fields) if scalar_fields else df
    arrays: list[pa.Array] = []
    for field in schema:
        if pa.types.is_nested(field.type):
            raw_vals = df[field.name].tolist() if field.name in df.columns else [None] * len(df)
            if pa.types.is_list(field.type) or pa.types.is_large_list(field.type):
                norm_vals = [
                    v.tolist()
                    if isinstance(v, np.ndarray) and v.ndim > 0
                    else (list(v) if isinstance(v, (list, tuple)) else None)
                    for v in raw_vals
                ]
            else:
                norm_vals = [
                    None if v is None or (isinstance(v, float) and bool(np.isnan(v))) else v
                    for v in raw_vals
                ]
            arrays.append(pa.array(norm_vals, type=field.type))
        else:
            arrays.append(pa.array(coerced[field.name], type=field.type, from_pandas=True))
    return pa.Table.from_arrays(arrays, schema=schema)


def write_silver_parquet(
    df: pd.DataFrame | pa.Table,
    out_path: Path,
    *,
    expected_columns: Sequence[str],
    arrow_schema: pa.Schema | None = None,
    source_urls: Sequence[str],
    entity_grain: EntityGrain = "voter_aggregate",
    tier: ConnectorTier = "C",
    raw_sha256: str | Mapping[str, str] | None = None,
    excluded_input_sha256: Mapping[str, str] | None = None,
    excluded_input_reasons: Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    visibility: ReceiptVisibility = "public",
    parser_version: str = "",
    adapter_id: str = "",
    conservation: Mapping[str, Any] | None = None,
    silver_r2_key: str | None = None,
    enclave_classification: str | None = None,
) -> tuple[Path, Path]:
    """Validate columns + PII (public only), enforce Arrow schema, and emit receipt v2."""
    validate_table_columns(df, expected_columns, context=str(out_path))
    if isinstance(df, pa.Table):
        ordered: pd.DataFrame | pa.Table = df.select(list(expected_columns))
    else:
        ordered = df.loc[:, list(expected_columns)].copy()
    if visibility == "public":
        assert_entity_grain_pii_clean(ordered, entity_grain=entity_grain, context=str(out_path))
    if arrow_schema is not None:
        if isinstance(ordered, pa.Table):
            ordered = ordered.cast(arrow_schema)
        elif any(pa.types.is_nested(f.type) for f in arrow_schema):
            ordered = _dataframe_to_arrow_table(ordered, arrow_schema)
        else:
            ordered = apply_arrow_schema(ordered, arrow_schema)
    return write_parquet_with_receipt(
        ordered,
        out_path,
        source_urls=source_urls,
        entity_grain=entity_grain,
        tier=tier,
        raw_sha256=raw_sha256,
        excluded_input_sha256=excluded_input_sha256,
        excluded_input_reasons=excluded_input_reasons,
        extra_meta=extra_meta,
        visibility=visibility,
        parser_version=parser_version,
        adapter_id=adapter_id,
        conservation=conservation,
        silver_r2_key=silver_r2_key,
        enclave_classification=enclave_classification,
    )
