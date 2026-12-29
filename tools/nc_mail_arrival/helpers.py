"""Minimal self-contained helpers for the standalone NC mail-arrival k>=11 builder.

Replaces the small subset of functions previously imported from ``eavs_clc``
(``companions.common``, ``companions.odcs``, ``companions.state_admin.race_nc``,
``eavs.download``, and ``eavs.io``) so this package runs with zero external repo dependency.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Literal

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

DEFAULT_USER_AGENT: str = "civictechdc-dad-data/1.0 (+https://github.com/civictechdc/dad_data)"
MIN_FREE_DISK_GIB: float = 20.0
DEFAULT_FILE_MODE: int = 0o644

ConnectorTier = Literal["A", "B", "C"]
EntityGrain = Literal["voter_aggregate", "public_facility", "election_office", "public_official"]
ContractOrigin = Literal["publisher", "third_party", "rule", "human", "model"]
ContractVisibility = Literal["public", "internal"]
RelationshipCardinality = Literal["one_to_one", "one_to_many", "many_to_one", "many_to_many"]

PARQUET_KWARGS: dict[str, Any] = {
    "engine": "pyarrow",
    "compression": "zstd",
    "compression_level": 3,
    "index": False,
    "write_statistics": True,
}

_EXACT_INT_FLOAT64_LIMIT: float = float(1 << 53)

# ---------------------------------------------------------------------------
# PII guard, column allowlist, and disk headroom
# ---------------------------------------------------------------------------

_GLOBAL_PII_BLOCK_RE = re.compile(
    r"^contact\d*$|"
    r"(^|_)(ssn|social_sec|dob|date_?of_?birth|birth_?date|birth_?year|voter_?id|"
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
    r"res_?addr|mail_?addr|home_?addr|email|e_?mail|phone|telephone|mobile|cell)($|_)",
    re.IGNORECASE,
)

_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_LOWER_UPPER_RE = re.compile(r"([a-z0-9])([A-Z])")
_COL_SEP_NORM_RE = re.compile(r"[\s\-./]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")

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


def _normalize_pii_column_name(raw_col: Any) -> str:
    """Split camelCase/acronyms and normalize separators to lowercase snake_case."""
    text = str(raw_col).strip()
    text = _CAMEL_ACRONYM_RE.sub(r"\1_\2", text)
    text = _CAMEL_LOWER_UPPER_RE.sub(r"\1_\2", text)
    text = _COL_SEP_NORM_RE.sub("_", text).lower()
    return _MULTI_UNDERSCORE_RE.sub("_", text).strip("_")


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


def assert_entity_grain_pii_clean(
    df: pd.DataFrame,
    *,
    entity_grain: EntityGrain,
    context: str = "DataFrame",
) -> None:
    """Enforce global hard PII block + grain-aware allowlist before any Parquet write."""
    if entity_grain not in _GRAIN_ALLOWED_PREF_COLS:
        raise ValueError(f"Invalid entity_grain: {entity_grain!r}")
    allowed = _GRAIN_ALLOWED_PREF_COLS[entity_grain]
    violations: list[str] = []
    for raw_col in df.columns:
        col = str(raw_col).strip()
        col_norm = _normalize_pii_column_name(raw_col)
        if _GLOBAL_PII_BLOCK_RE.search(col_norm):
            violations.append(f"{col} (global PII block)")
            continue
        if entity_grain == "voter_aggregate":
            if _VOTER_AGG_PII_BLOCK_RE.search(col_norm):
                violations.append(f"{col} (voter_aggregate PII block)")
        elif _VOTER_AGG_PII_BLOCK_RE.search(col_norm) and col_norm not in allowed:
            violations.append(f"{col} (unprefixed PII column for {entity_grain})")
    if violations:
        raise ValueError(
            f"Entity-grain PII guard blocked {context} ({entity_grain}): {', '.join(violations)}"
        )


def project_allowlist_columns(
    df: pd.DataFrame,
    allowed_columns: Sequence[str],
    *,
    strict: bool = False,
) -> pd.DataFrame:
    """Project `df` to explicitly allowlisted columns in declared order without mutating input."""
    if isinstance(allowed_columns, (str, bytes)):
        raise TypeError(
            "allowed_columns must be a sequence of column names, not a bare str or bytes."
        )

    ordered_allowed: list[str] = []
    seen_allowed: set[str] = set()
    for col in allowed_columns:
        if not isinstance(col, str):
            raise TypeError(f"allowed_columns entries must be str, got {type(col).__name__!r}.")
        if col not in seen_allowed:
            seen_allowed.add(col)
            ordered_allowed.append(col)
    if not ordered_allowed:
        raise ValueError("allowed_columns must be non-empty.")

    col_counts: dict[Any, int] = {}
    for col_label in df.columns:
        col_counts[col_label] = col_counts.get(col_label, 0) + 1

    if strict:
        missing = [col for col in ordered_allowed if col not in col_counts]
        if missing:
            raise ValueError(f"Missing required allowlisted column(s): {', '.join(missing)}")

    present = [col for col in ordered_allowed if col in col_counts]
    dup_present = [col for col in present if col_counts[col] > 1]
    if dup_present:
        raise ValueError(f"Duplicate allowlisted column(s) in DataFrame: {', '.join(dup_present)}")

    return df.loc[:, present].copy()


# ---------------------------------------------------------------------------
# File I/O, hashing, Arrow schema enforcement, and receipts
# ---------------------------------------------------------------------------


def apply_default_file_mode(path: Path) -> None:
    """Ensure atomically written files get readable `0o644` permissions instead of `0o600`."""
    if os.name == "posix":
        os.chmod(path, DEFAULT_FILE_MODE)


def file_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of `path` using chunked streaming reads."""
    hasher = sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65_536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def write_text_atomic(content: str, path: Path, *, encoding: str = "utf-8") -> Path:
    """Write text atomically via a sibling temporary file and `os.replace`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(content)
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def _normalize_large_strings_for_parquet(df: pd.DataFrame) -> pd.DataFrame:
    """Cast `StringDtype` / Arrow `large_string` columns to canonical Arrow `string` (`Utf8`)."""
    to_cast = [
        col
        for col, dtype in df.dtypes.items()
        if isinstance(dtype, pd.StringDtype)
        or (isinstance(dtype, pd.ArrowDtype) and pa.types.is_large_string(dtype.pyarrow_dtype))
    ]
    if not to_cast:
        return df
    out = df.copy(deep=False)
    target = pd.ArrowDtype(pa.string())
    for col in to_cast:
        out[col] = out[col].astype(target)
    return out


def write_parquet_atomic(
    df: pd.DataFrame,
    path: Path,
    *,
    single_row_group: bool = True,
) -> Path:
    """Write a ZSTD-3 Parquet file atomically via a sibling temporary file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    out_df = _normalize_large_strings_for_parquet(df)
    kwargs: dict[str, Any] = dict(PARQUET_KWARGS)
    if single_row_group:
        kwargs["row_group_size"] = max(len(out_df), 1)

    with tempfile.NamedTemporaryFile(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
        delete=False,
    ) as tmp_file:
        tmp_path = Path(tmp_file.name)

    try:
        out_df.to_parquet(tmp_path, **kwargs)
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def to_arrow_string(series: pd.Series) -> pd.Series:
    """Safely cast any Series (including mixed-type object Series) to nullable Arrow string."""
    target_dtype = pd.ArrowDtype(pa.string())
    if series.dtype == target_dtype:
        return series
    return series.astype("string").astype(target_dtype)


def is_exact_int_array(values: pd.Series | np.ndarray) -> bool:
    """Return True iff all values are finite exact integers (strict < 2^53 for float/object)."""
    if isinstance(values, pd.Series):
        if pd.api.types.is_integer_dtype(values.dtype):
            return not bool(values.isna().any())
        arr = values.to_numpy(dtype=np.float64, na_value=np.nan)
    else:
        raw = np.asarray(values)
        if np.issubdtype(raw.dtype, np.integer):
            return True
        arr = np.asarray(raw, dtype=np.float64)
    return arr.size == 0 or bool(
        np.all(np.isfinite(arr) & (arr == np.trunc(arr)) & (np.abs(arr) < _EXACT_INT_FLOAT64_LIMIT))
    )


def coerce_arrow_int(series: pd.Series, dtype: pd.ArrowDtype) -> pd.Series:
    """Coerce `series` to nullable Arrow integer without float64 precision loss on int strings."""
    if pd.api.types.is_integer_dtype(series.dtype):
        return series.astype(dtype)
    if pd.api.types.is_float_dtype(series.dtype):
        non_null = series.dropna()
        if not non_null.empty and not is_exact_int_array(
            non_null.to_numpy(dtype="float64", copy=False)
        ):
            raise TypeError(
                "cannot safely cast non-equivalent float Series (fractional, non-finite, or "
                "beyond float64 exact-integer precision) to integer"
            )
        return series.astype("Float64").astype("Int64").astype(dtype)

    parsed: list[int | None] = []
    for val in series.tolist():
        if val is None:
            parsed.append(None)
            continue
        if isinstance(val, (bool, np.bool_)):
            parsed.append(int(val))
            continue
        if isinstance(val, (int, np.integer)):
            parsed.append(int(val))
            continue
        if isinstance(val, (float, np.floating)):
            if np.isnan(val):
                parsed.append(None)
                continue
            if (
                not np.isfinite(val)
                or val != np.trunc(val)
                or abs(float(val)) >= _EXACT_INT_FLOAT64_LIMIT
            ):
                raise TypeError(f"cannot safely cast non-equivalent float {val!r} to integer")
            parsed.append(int(val))
            continue
        if pd.isna(val):
            parsed.append(None)
            continue
        text = str(val).strip()
        if not text:
            parsed.append(None)
            continue
        try:
            parsed.append(int(text))
            continue
        except ValueError:
            pass
        try:
            fval = float(text)
        except ValueError:
            parsed.append(None)
            continue
        if np.isnan(fval):
            parsed.append(None)
            continue
        if not np.isfinite(fval) or fval != np.trunc(fval) or abs(fval) >= _EXACT_INT_FLOAT64_LIMIT:
            raise TypeError(f"cannot safely cast non-equivalent float {text!r} to integer")
        parsed.append(int(fval))
    return pd.Series(parsed, index=series.index, dtype=dtype)


def apply_arrow_schema(
    df: pd.DataFrame,
    schema: pa.Schema | Sequence[tuple[str, pa.DataType]],
) -> pd.DataFrame:
    """Enforce exact column order and nullable Arrow dtypes on empty or populated DataFrames."""
    fields: list[tuple[str, pa.DataType]] = (
        [(fld.name, fld.type) for fld in schema] if isinstance(schema, pa.Schema) else list(schema)
    )
    if df.empty:
        return pd.DataFrame(
            {col: pd.Series([], dtype=pd.ArrowDtype(pa_type)) for col, pa_type in fields}
        )

    out = df.copy()
    for col, pa_type in fields:
        dtype = pd.ArrowDtype(pa_type)
        if col not in out.columns:
            out[col] = pd.Series([pd.NA] * len(out), index=out.index, dtype=dtype)
        elif out[col].dtype == dtype:
            continue
        elif isinstance(out[col].dtype, pd.ArrowDtype) and pa.types.is_null(
            out[col].dtype.pyarrow_dtype
        ):
            out[col] = out[col].astype(dtype)
        elif pa.types.is_integer(pa_type):
            out[col] = coerce_arrow_int(out[col], dtype)
        elif pa.types.is_floating(pa_type):
            out[col] = pd.to_numeric(out[col], errors="coerce").astype("Float64").astype(dtype)
        elif pa.types.is_boolean(pa_type):
            out[col] = out[col].astype("boolean").astype(dtype)
        elif pa.types.is_string(pa_type):
            out[col] = to_arrow_string(out[col])
        elif pa.types.is_large_string(pa_type):
            out[col] = out[col].astype("string").astype(dtype)
        else:
            out[col] = out[col].astype(dtype)
    return out.loc[:, [col for col, _ in fields]]


def receipt_path_for(parquet_path: Path) -> Path:
    """Return canonical sibling `.sha256.json` receipt path for a Parquet artifact."""
    p = Path(parquet_path)
    return p.with_name(f"{p.name}.sha256.json")


def write_parquet_with_receipt(
    df: pd.DataFrame,
    out_path: Path,
    *,
    source_urls: Sequence[str],
    entity_grain: EntityGrain,
    tier: ConnectorTier,
    raw_sha256: str | Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    single_row_group: bool = True,
) -> tuple[Path, Path]:
    """Run PII guard, write atomic ZSTD-3 Parquet (`0o644`), and write sibling `.sha256.json`."""
    assert_entity_grain_pii_clean(df, entity_grain=entity_grain, context=str(out_path))
    target = write_parquet_atomic(df, Path(out_path), single_row_group=single_row_group)
    meta = pq.read_metadata(target)
    receipt: dict[str, Any] = {
        "artifact": target.name,
        "col_count": int(meta.num_columns),
        "entity_grain": entity_grain,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "parquet_sha256": file_sha256(target),
        "raw_sha256": raw_sha256,
        "row_count": int(meta.num_rows),
        "size_bytes": int(target.stat().st_size),
        "source_urls": [str(u) for u in source_urls],
        "tier": tier,
    }
    if extra_meta:
        receipt["extra_meta"] = dict(extra_meta)
    rec_path = receipt_path_for(target)
    write_text_atomic(json.dumps(receipt, indent=2, sort_keys=True) + "\n", rec_path)
    return target, rec_path


def verify_parquet_receipt(parquet_path: Path) -> dict[str, Any]:
    """Fail-closed verification of a Parquet file against its sibling `.sha256.json`."""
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


# ---------------------------------------------------------------------------
# Minimal ODCS v3.2.0 (urn:ddk:odcs:arrow-declaration:3) generator & verifier
# ---------------------------------------------------------------------------

ODCS_API_VERSION: str = "v3.2.0"
ODCS_CONTRACT_VERSION: str = "1.0.0"
DDK_ARROW_EXACT_PROFILE: str = "urn:ddk:odcs:arrow-declaration:3"
DDK_ARROW_OBSERVER_PROFILE: str = "urn:ddk:metadata:arrow-odcs:3"

_INT_ARROW_TO_ODCS: dict[pa.DataType, tuple[str, str]] = {
    pa.int8(): ("i8", "Int8"),
    pa.int16(): ("i16", "Int16"),
    pa.int32(): ("i32", "Int32"),
    pa.int64(): ("i64", "Int64"),
    pa.uint8(): ("u8", "UInt8"),
    pa.uint16(): ("u16", "UInt16"),
    pa.uint32(): ("u32", "UInt32"),
    pa.uint64(): ("u64", "UInt64"),
}
_INT_FORMAT_TO_ARROW: dict[str, tuple[pa.DataType, str]] = {
    fmt: (atype, phys) for atype, (fmt, phys) in _INT_ARROW_TO_ODCS.items()
}
_FLOAT_ARROW_TO_ODCS: dict[pa.DataType, tuple[str, str]] = {
    pa.float32(): ("f32", "Float32"),
    pa.float64(): ("f64", "Float64"),
}
_FLOAT_FORMAT_TO_ARROW: dict[str, tuple[pa.DataType, str]] = {
    fmt: (atype, phys) for atype, (fmt, phys) in _FLOAT_ARROW_TO_ODCS.items()
}
_FIXED_BIN_RE = re.compile(r"^fixed\[(\d+)\]$")
_DECIMAL128_RE = re.compile(r"^decimal128\((\d+),\s*(-?\d+)\)$")
_DECIMAL256_RE = re.compile(r"^decimal256\((\d+),\s*(-?\d+)\)$")


@dataclass(frozen=True)
class _ConceptMeta:
    urn: str
    kind: Literal["identifier", "attribute"]
    description: str
    type_signature: tuple[str, str | None, str]
    pattern: str | None = None


_CONCEPTS: dict[str, _ConceptMeta] = {
    "election-year": _ConceptMeta(
        urn="urn:ddk:eavs:concept:election-year",
        kind="attribute",
        description="Four-digit federal general election year.",
        type_signature=("integer", "i64", "Int64"),
    ),
    "state-abbr": _ConceptMeta(
        urn="urn:ddk:geography:concept:state-abbr",
        kind="identifier",
        description="Two-letter USPS state, DC, or territory postal abbreviation.",
        type_signature=("string", None, "Utf8"),
        pattern=r"^[A-Z]{2}$",
    ),
    "county-fips-2022": _ConceptMeta(
        urn="urn:ddk:geography:concept:county-fips-2022",
        kind="identifier",
        description=(
            "Five-digit zero-padded Census 2022+ vintage county, county-equivalent, or "
            "Connecticut Planning Region FIPS GEOID (STATE + COUNTY)."
        ),
        type_signature=("string", None, "Utf8"),
        pattern=r"^[0-9]{5}$",
    ),
    "mail-rejection-count": _ConceptMeta(
        urn="urn:ddk:eavs:concept:mail-rejection-count",
        kind="attribute",
        description="Count of rejected mail/absentee ballots.",
        type_signature=("integer", "i64", "Int64"),
    ),
    "race-taxonomy-vintage": _ConceptMeta(
        urn="urn:ddk:eavs:concept:race-taxonomy-vintage",
        kind="attribute",
        description=(
            "Controlled race and ethnicity taxonomy vintage "
            "(omb_1997, omb_2024_spd15, state_voter_file_legacy, bisg_2020_5cat)."
        ),
        type_signature=("string", None, "Utf8"),
    ),
}

_DEFAULT_COLUMN_CONCEPTS: dict[str, str] = {
    "year": "election-year",
    "state_abbr": "state-abbr",
    "county_fips_2022": "county-fips-2022",
}


@dataclass(frozen=True)
class RelationshipSpec:
    """Declared foreign-key or bitemporal bridge relationship in ODCS v3.2.0 / DDK."""

    from_columns: tuple[str, ...]
    to_dataset: str
    to_columns: tuple[str, ...]
    relationship_type: Literal["foreignKey", "project_rule"] = "foreignKey"
    description: str = ""
    cardinality: RelationshipCardinality = "many_to_one"

    def to_odcs_dict(self, *, from_table: str | None = None) -> dict[str, Any]:
        if len(self.from_columns) != len(self.to_columns) or not self.from_columns:
            raise ValueError(
                f"Invalid relationship column mapping: {self.from_columns!r} -> {self.to_columns!r}"
            )
        src_prefix = f"{from_table}." if from_table else ""
        from_val: str | list[str] = (
            f"{src_prefix}{self.from_columns[0]}"
            if len(self.from_columns) == 1
            else [f"{src_prefix}{c}" for c in self.from_columns]
        )
        to_val: str | list[str] = (
            f"{self.to_dataset}.{self.to_columns[0]}"
            if len(self.to_columns) == 1
            else [f"{self.to_dataset}.{c}" for c in self.to_columns]
        )
        rel_id_parts = [p for p in (from_table, "to", self.to_dataset, *self.from_columns) if p]
        rel_id = re.sub(r"[^A-Za-z0-9_-]+", "_", "_".join(rel_id_parts))
        match_mode = "project_rule" if self.relationship_type == "project_rule" else "equal"
        cprops: list[dict[str, Any]] = [
            {"vendor": "ddk", "property": "match", "value": match_mode},
            {"vendor": "ddk", "property": "cardinality", "value": self.cardinality},
        ]
        if self.description:
            cprops.append({"vendor": "eavs", "property": "description", "value": self.description})
        return {
            "id": rel_id,
            "type": "foreignKey",
            "from": from_val,
            "to": to_val,
            "customProperties": cprops,
        }


@dataclass(frozen=True)
class DatasetSpec:
    """Declarative ODCS v3.2.0 metadata contract for one Parquet table."""

    dataset_id: str
    table_name: str
    tier: ConnectorTier
    origin: ContractOrigin
    entity_grain: EntityGrain
    pii_status: str = "no_pii_aggregate"
    primary_key: tuple[str, ...] = ()
    relationships: tuple[RelationshipSpec, ...] = ()
    concept_tags: Mapping[str, str | None] = field(default_factory=dict)
    caveats: tuple[str, ...] = ()
    visibility: ContractVisibility = "public"
    description: str = ""
    physical_name: str | None = None
    domain: str = "dad_data"
    tags: tuple[str, ...] = ()


def arrow_type_to_odcs(pa_type: pa.DataType, *, field_name: str = "") -> dict[str, Any]:
    """Map a PyArrow DataType to exact ODCS v3.2.0 fields under arrow-declaration:3."""
    if pa.types.is_string(pa_type):
        return {"logicalType": "string", "physicalType": "Utf8"}
    if pa.types.is_large_string(pa_type):
        return {"logicalType": "string", "physicalType": "LargeUtf8"}
    if pa_type in _INT_ARROW_TO_ODCS:
        fmt, phys = _INT_ARROW_TO_ODCS[pa_type]
        return {
            "logicalType": "integer",
            "logicalTypeOptions": {"format": fmt},
            "physicalType": phys,
        }
    if pa_type in _FLOAT_ARROW_TO_ODCS:
        fmt, phys = _FLOAT_ARROW_TO_ODCS[pa_type]
        return {
            "logicalType": "number",
            "logicalTypeOptions": {"format": fmt},
            "physicalType": phys,
        }
    if pa.types.is_boolean(pa_type):
        return {"logicalType": "boolean", "physicalType": "Boolean"}
    if pa.types.is_date32(pa_type):
        return {"logicalType": "date", "physicalType": "Date32"}
    if pa.types.is_decimal128(pa_type):
        return {
            "logicalType": "number",
            "physicalType": f"decimal128({pa_type.precision},{pa_type.scale})",
        }
    if pa.types.is_decimal256(pa_type):
        return {
            "logicalType": "number",
            "physicalType": f"decimal256({pa_type.precision},{pa_type.scale})",
        }
    if pa.types.is_binary(pa_type):
        return {
            "logicalType": "string",
            "logicalTypeOptions": {"format": "binary"},
            "physicalType": "binary",
        }
    if pa.types.is_large_binary(pa_type):
        return {
            "logicalType": "string",
            "logicalTypeOptions": {"format": "binary"},
            "physicalType": "large_binary",
        }
    if pa.types.is_fixed_size_binary(pa_type):
        return {
            "logicalType": "string",
            "logicalTypeOptions": {"format": "binary"},
            "physicalType": f"fixed[{pa_type.byte_width}]",
        }
    if pa.types.is_null(pa_type):
        return {"logicalType": "string", "physicalType": "Null"}
    raise ValueError(f"Unsupported Arrow type {pa_type!r} on field {field_name!r} for ODCS v3.2.0.")


def odcs_property_to_arrow(prop: Mapping[str, Any]) -> pa.DataType:
    """Reconstruct exact PyArrow DataType from an ODCS arrow-declaration:3 property dict."""
    ltype = str(prop.get("logicalType") or "")
    opts = prop.get("logicalTypeOptions") or {}
    phys = str(prop.get("physicalType") or "")
    fmt = opts.get("format") if isinstance(opts, Mapping) else None

    if ltype == "string":
        if fmt == "binary":
            if phys == "binary":
                return pa.binary()
            if phys == "large_binary":
                return pa.large_binary()
            m_fix = _FIXED_BIN_RE.match(phys)
            if m_fix:
                return pa.binary(int(m_fix.group(1)))
            raise ValueError(f"Invalid binary physicalType: {phys!r}")
        if phys == "Null":
            return pa.null()
        if phys == "LargeUtf8":
            return pa.large_string()
        return pa.string()
    if ltype == "integer":
        if not isinstance(fmt, str) or fmt not in _INT_FORMAT_TO_ARROW:
            raise ValueError(f"Integer property missing explicit format (i8..u64): {prop!r}")
        return _INT_FORMAT_TO_ARROW[fmt][0]
    if ltype == "number":
        if fmt is not None:
            if not isinstance(fmt, str) or fmt not in _FLOAT_FORMAT_TO_ARROW:
                raise ValueError(f"Invalid number format: {fmt!r}")
            return _FLOAT_FORMAT_TO_ARROW[fmt][0]
        m128 = _DECIMAL128_RE.match(phys)
        if m128:
            return pa.decimal128(int(m128.group(1)), int(m128.group(2)))
        m256 = _DECIMAL256_RE.match(phys)
        if m256:
            return pa.decimal256(int(m256.group(1)), int(m256.group(2)))
        raise ValueError(
            f"Number property missing float format or canonical decimal physicalType: {prop!r}"
        )
    if ltype == "boolean":
        return pa.bool_()
    if ltype == "date":
        return pa.date32()
    raise ValueError(f"Unsupported ODCS logicalType {ltype!r}: {prop!r}")


def _property_type_signature(prop: Mapping[str, Any]) -> tuple[str, str | None, str]:
    opts = prop.get("logicalTypeOptions")
    fmt = opts.get("format") if isinstance(opts, Mapping) else None
    return (
        str(prop.get("logicalType") or ""),
        str(fmt) if fmt is not None else None,
        str(prop.get("physicalType") or ""),
    )


def build_odcs_contract(
    schema: pa.Schema,
    spec: DatasetSpec,
    *,
    enforce_concept_types: bool = True,
) -> dict[str, Any]:
    """Build a standalone ODCS v3.2.0 DataContract under urn:ddk:odcs:arrow-declaration:3."""
    table_name = spec.table_name
    pk_pos = {col: pos for pos, col in enumerate(spec.primary_key, start=1)}
    merged_concepts: dict[str, str] = {}
    for fld in schema:
        low = fld.name.strip().lower()
        if low in _DEFAULT_COLUMN_CONCEPTS:
            merged_concepts[fld.name] = _DEFAULT_COLUMN_CONCEPTS[low]
    for col, key in spec.concept_tags.items():
        if key is None:
            merged_concepts.pop(col, None)
        else:
            merged_concepts[col] = key

    properties: list[dict[str, Any]] = []
    for fld in schema:
        prop: dict[str, Any] = {"name": fld.name}
        prop.update(arrow_type_to_odcs(fld.type, field_name=fld.name))
        prop["required"] = not fld.nullable
        if fld.name in pk_pos:
            prop["primaryKey"] = True
            prop["primaryKeyPosition"] = pk_pos[fld.name]
        cprops: list[dict[str, Any]] = []
        if fld.name in merged_concepts:
            cdef = _CONCEPTS[merged_concepts[fld.name]]
            actual_sig = _property_type_signature(prop)
            if enforce_concept_types and actual_sig != cdef.type_signature:
                raise ValueError(
                    f"Concept type mismatch in {spec.dataset_id}.{fld.name} ({cdef.urn}): "
                    f"actual={actual_sig!r} != canonical={cdef.type_signature!r}."
                )
            if cdef.pattern and prop.get("physicalType") in {"Utf8", "LargeUtf8"}:
                opts = dict(prop.get("logicalTypeOptions") or {})
                opts["pattern"] = cdef.pattern
                prop["logicalTypeOptions"] = opts
            cprops.extend(
                [
                    {"vendor": "ddk", "property": "concept", "value": cdef.urn},
                    {"vendor": "ddk", "property": "conceptKind", "value": cdef.kind},
                    {"vendor": "ddk", "property": "conceptDescription", "value": cdef.description},
                ]
            )
        cprops.append({"vendor": "ddk", "property": "required_tier", "value": spec.tier})
        prop["customProperties"] = cprops
        properties.append(prop)

    schema_obj: dict[str, Any] = {
        "id": table_name,
        "name": table_name,
        "physicalName": spec.physical_name or f"{table_name}.parquet",
        "logicalType": "object",
        "physicalType": "parquet",
        "description": spec.description or f"Normalized {table_name} Parquet table.",
        "properties": properties,
    }
    if spec.primary_key:
        schema_obj["customProperties"] = [
            {"vendor": "ddk", "property": "rowIdentity", "value": list(spec.primary_key)}
        ]
    if spec.relationships:
        schema_obj["relationships"] = [
            rel.to_odcs_dict(from_table=table_name) for rel in spec.relationships
        ]

    contract_custom_props: list[dict[str, Any]] = [
        {"vendor": "ddk", "property": "mappingProfile", "value": DDK_ARROW_EXACT_PROFILE},
        {"vendor": "ddk", "property": "observerProfile", "value": DDK_ARROW_OBSERVER_PROFILE},
        {"vendor": "eavs", "property": "origin", "value": spec.origin},
        {"vendor": "eavs", "property": "tier", "value": spec.tier},
        {"vendor": "eavs", "property": "entity_grain", "value": spec.entity_grain},
        {"vendor": "eavs", "property": "pii_status", "value": spec.pii_status},
        {"vendor": "eavs", "property": "visibility", "value": spec.visibility},
    ]
    if spec.caveats:
        contract_custom_props.append(
            {"vendor": "eavs", "property": "caveats", "value": list(spec.caveats)}
        )

    tags = sorted(
        {
            str(tag).strip()
            for tag in spec.tags
            if isinstance(tag, str) and tag.strip() and ":" not in tag
        }
    )
    description_obj: dict[str, str] = {
        "purpose": spec.description
        or f"Deterministic ODCS {ODCS_API_VERSION} DataContract for {spec.dataset_id}.",
    }
    if spec.caveats:
        description_obj["limitations"] = " ".join(spec.caveats)

    return {
        "apiVersion": ODCS_API_VERSION,
        "kind": "DataContract",
        "id": f"urn:dad-data:odcs:{spec.dataset_id}",
        "version": ODCS_CONTRACT_VERSION,
        "name": f"dad_data {table_name}",
        "status": "active",
        "domain": spec.domain,
        "dataProduct": spec.domain,
        "description": description_obj,
        "tags": tags,
        "customProperties": contract_custom_props,
        "schema": [schema_obj],
    }


def build_odcs_contract_from_parquet(
    parquet_path: Path,
    spec: DatasetSpec,
    *,
    enforce_concept_types: bool = True,
) -> dict[str, Any]:
    """Read Parquet Arrow footer metadata and emit an ODCS v3.2.0 contract."""
    schema = pq.read_schema(Path(parquet_path))
    return build_odcs_contract(schema, spec, enforce_concept_types=enforce_concept_types)


def verify_odcs_arrow_parity(
    parquet_or_schema: Path | pa.Schema | pq.ParquetFile,
    contract: Mapping[str, Any],
    *,
    table_name: str | None = None,
) -> list[str]:
    """Return list of exact Arrow parity drift diagnostics (empty list == 100% parity)."""
    errors: list[str] = []
    if contract.get("apiVersion") != ODCS_API_VERSION:
        errors.append(
            f"Expected apiVersion={ODCS_API_VERSION!r}, got {contract.get('apiVersion')!r}."
        )
    if contract.get("kind") != "DataContract":
        errors.append(f"Expected kind='DataContract', got {contract.get('kind')!r}.")

    schema_list = contract.get("schema")
    if not isinstance(schema_list, Sequence) or not schema_list:
        return [*errors, "Contract missing non-empty 'schema' array."]

    target_obj: Mapping[str, Any] | None = None
    if table_name is None:
        if len(schema_list) != 1:
            return [
                *errors,
                f"Contract has {len(schema_list)} schema objects; pass table_name to select one.",
            ]
        target_obj = schema_list[0]
    else:
        for obj in schema_list:
            if isinstance(obj, Mapping) and obj.get("name") == table_name:
                target_obj = obj
                break
        if target_obj is None:
            return [*errors, f"Table {table_name!r} not found in ODCS contract schema."]

    if isinstance(parquet_or_schema, pa.Schema):
        actual = parquet_or_schema
    elif isinstance(parquet_or_schema, pq.ParquetFile):
        actual = parquet_or_schema.schema_arrow
    else:
        pq_path = Path(parquet_or_schema)
        try:
            actual = pq.read_schema(pq_path)
        except (pa.ArrowInvalid, OSError) as exc:
            return [*errors, f"Unreadable or corrupt Parquet file {pq_path.name}: {exc}"]
    props = target_obj.get("properties")
    if not isinstance(props, Sequence) or not props:
        return [*errors, "ODCS schema object missing non-empty 'properties'."]

    actual_names = [f.name for f in actual]
    declared_names = [str(p.get("name")) for p in props]
    if actual_names != declared_names:
        errors.append(
            f"Column name/order mismatch: actual={actual_names[:10]} vs "
            f"declared={declared_names[:10]} (len {len(actual_names)} vs {len(declared_names)})."
        )
        return errors

    for fld, prop in zip(actual, props, strict=True):
        try:
            expected_type = odcs_property_to_arrow(prop)
        except ValueError as exc:
            errors.append(f"Column {fld.name!r}: invalid ODCS declaration ({exc}).")
            continue
        if fld.type != expected_type:
            errors.append(
                f"Column {fld.name!r}: Arrow type mismatch actual={fld.type!r} "
                f"vs declared={expected_type!r}."
            )
        expected_nullable = not bool(prop.get("required", False))
        if fld.nullable != expected_nullable:
            errors.append(
                f"Column {fld.name!r}: nullability mismatch actual={fld.nullable} "
                f"vs declared={expected_nullable}."
            )
    return errors


def assert_odcs_arrow_parity(
    parquet_or_schema: Path | pa.Schema,
    contract: Mapping[str, Any],
    *,
    table_name: str | None = None,
) -> None:
    """Fail closed if Parquet/Arrow schema diverges from its ODCS v3.2.0 DataContract."""
    errors = verify_odcs_arrow_parity(parquet_or_schema, contract, table_name=table_name)
    if errors:
        raise ValueError("ODCS Arrow schema parity failure:\n- " + "\n- ".join(errors))


def write_odcs_contract(contract: Mapping[str, Any], out_path: Path) -> Path:
    """Atomically write an ODCS v3.2.0 DataContract JSON file with `0o644` permissions."""
    payload = json.dumps(contract, indent=2, ensure_ascii=False) + "\n"
    return write_text_atomic(payload, Path(out_path), encoding="utf-8")


# ---------------------------------------------------------------------------
# North Carolina S3 URLs and 100-county FIPS lookup
# ---------------------------------------------------------------------------

NC_S3_BASE_URL: str = "https://s3.amazonaws.com/dl.ncsbe.gov"
NC_ABSENTEE_2024G_URL: str = f"{NC_S3_BASE_URL}/ENRS/2024_11_05/absentee_20241105.zip"
NC_ABSENTEE_2026G_URL: str = f"{NC_S3_BASE_URL}/ENRS/2026_11_03/absentee_20261103.zip"

NC_COUNTY_NAME_TO_FIPS: dict[str, str] = {
    "ALAMANCE": "37001",
    "ALEXANDER": "37003",
    "ALLEGHANY": "37005",
    "ANSON": "37007",
    "ASHE": "37009",
    "AVERY": "37011",
    "BEAUFORT": "37013",
    "BERTIE": "37015",
    "BLADEN": "37017",
    "BRUNSWICK": "37019",
    "BUNCOMBE": "37021",
    "BURKE": "37023",
    "CABARRUS": "37025",
    "CALDWELL": "37027",
    "CAMDEN": "37029",
    "CARTERET": "37031",
    "CASWELL": "37033",
    "CATAWBA": "37035",
    "CHATHAM": "37037",
    "CHEROKEE": "37039",
    "CHOWAN": "37041",
    "CLAY": "37043",
    "CLEVELAND": "37045",
    "COLUMBUS": "37047",
    "CRAVEN": "37049",
    "CUMBERLAND": "37051",
    "CURRITUCK": "37053",
    "DARE": "37055",
    "DAVIDSON": "37057",
    "DAVIE": "37059",
    "DUPLIN": "37061",
    "DURHAM": "37063",
    "EDGECOMBE": "37065",
    "FORSYTH": "37067",
    "FRANKLIN": "37069",
    "GASTON": "37071",
    "GATES": "37073",
    "GRAHAM": "37075",
    "GRANVILLE": "37077",
    "GREENE": "37079",
    "GUILFORD": "37081",
    "HALIFAX": "37083",
    "HARNETT": "37085",
    "HAYWOOD": "37087",
    "HENDERSON": "37089",
    "HERTFORD": "37091",
    "HOKE": "37093",
    "HYDE": "37095",
    "IREDELL": "37097",
    "JACKSON": "37099",
    "JOHNSTON": "37101",
    "JONES": "37103",
    "LEE": "37105",
    "LENOIR": "37107",
    "LINCOLN": "37109",
    "MCDOWELL": "37111",
    "MACON": "37113",
    "MADISON": "37115",
    "MARTIN": "37117",
    "MECKLENBURG": "37119",
    "MITCHELL": "37121",
    "MONTGOMERY": "37123",
    "MOORE": "37125",
    "NASH": "37127",
    "NEW HANOVER": "37129",
    "NORTHAMPTON": "37131",
    "ONSLOW": "37133",
    "ORANGE": "37135",
    "PAMLICO": "37137",
    "PASQUOTANK": "37139",
    "PENDER": "37141",
    "PERQUIMANS": "37143",
    "PERSON": "37145",
    "PITT": "37147",
    "POLK": "37149",
    "RANDOLPH": "37151",
    "RICHMOND": "37153",
    "ROBESON": "37155",
    "ROCKINGHAM": "37157",
    "ROWAN": "37159",
    "RUTHERFORD": "37161",
    "SAMPSON": "37163",
    "SCOTLAND": "37165",
    "STANLY": "37167",
    "STOKES": "37169",
    "SURRY": "37171",
    "SWAIN": "37173",
    "TRANSYLVANIA": "37175",
    "TYRRELL": "37177",
    "UNION": "37179",
    "VANCE": "37181",
    "WAKE": "37183",
    "WARREN": "37185",
    "WASHINGTON": "37187",
    "WATAUGA": "37189",
    "WAYNE": "37191",
    "WILKES": "37193",
    "WILSON": "37195",
    "YADKIN": "37197",
    "YANCEY": "37199",
}

_NC_COUNTY_ALIASES: dict[str, str] = {
    "MC DOWELL": "37111",
    "NEWHANOVER": "37129",
}

_NC_SUMMARY_TOKENS: frozenset[str] = frozenset(
    {"TOTAL", "TOTALS", "STATE TOTAL", "STATEWIDE", "GRAND TOTAL", "NORTH CAROLINA", "COUNTY"}
)

_COUNTY_SUFFIX_RE = re.compile(
    r"\s+(?:COUNTY|PARISH|BOROUGH|CENSUS\s+AREA|MUNICIPALITY|MUNICIPIO)\s*$",
    re.IGNORECASE,
)


def normalize_county_name(name: str | None, *, state_abbr: str | None = None) -> str:
    """Normalize county/parish/borough names."""
    del state_abbr
    if name is None or pd.isna(name):
        return ""
    text = str(name).strip().upper()
    text = re.sub(r"[.'`\u2019]", "", text)
    text = re.sub(r"[-/]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return _COUNTY_SUFFIX_RE.sub("", text).strip()


def resolve_nc_county_fips(
    raw_name: str | None,
    *,
    extra_lookup: Mapping[tuple[str, str], str] | None = None,
) -> tuple[str | None, str]:
    """Resolve an NC county name to its 5-digit FIPS ``37001..37199``."""
    norm = normalize_county_name(raw_name, state_abbr="NC")
    if not norm or norm in _NC_SUMMARY_TOKENS:
        return None, norm
    if norm in NC_COUNTY_NAME_TO_FIPS:
        return NC_COUNTY_NAME_TO_FIPS[norm], norm
    if norm in _NC_COUNTY_ALIASES:
        fips = _NC_COUNTY_ALIASES[norm]
        canon = next(k for k, v in NC_COUNTY_NAME_TO_FIPS.items() if v == fips)
        return fips, canon
    compact = norm.replace(" ", "")
    for key, fips in NC_COUNTY_NAME_TO_FIPS.items():
        if key.replace(" ", "") == compact:
            return fips, key
    if extra_lookup and ("NC", norm) in extra_lookup:
        return extra_lookup[("NC", norm)], norm
    return None, norm
