"""Shared Parquet inspection state, sampling and source classification for Silver audits."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
import random
import re
from typing import Any, Literal
from urllib.parse import unquote

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.intake.adapters.tabular import (
    is_headerless_first_row,
    is_sequential_ordinal_header,
)
from r2_silver_intake.intake.overrides import (
    IntakeOverride,
    match_intake_override,
)

_SHA256_LOWER_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")


AuditVisibility = Literal["public", "private"]

_US_STATE_TERR_ABBRS = frozenset(
    {
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "DC",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
        "PR",
        "GU",
        "VI",
        "AS",
        "MP",
    }
)
_CTRL_OR_REPL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]")
_NEWLINE_RE = re.compile(r"[\r\n]")
_EXCEL_FORMULA_LITERAL_RE = re.compile(r'^=".*"$', re.DOTALL)
_NOAA_STATION_COL_RE = re.compile(r"^[a-z]{2}(?=.*\d)[a-z0-9]{9}$", re.IGNORECASE)
_KNOWN_FAMILIES: frozenset[str] = frozenset(
    {"enr", "geojson", "cvr_canonical", "tabular", "excel", "tar_bundle", "pdf_reports", "derived"}
)
_YYYYMMDD_COL_RE = re.compile(r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")
_FULL_DATE_COL_RE = re.compile(r"^(?:\d{4}[-_/]\d{2}[-_/]\d{2}|\d{1,2}[-_/]\d{1,2}[-_/]\d{4})$")
_PURE_NUM_COL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_SYNTH_COL_RE = re.compile(r"^(?:col_\d+|unnamed:\s*\d+)$", re.IGNORECASE)
_PURE_INT_ID_RE = re.compile(r"^\d+(?:\.0+)?$")
_SHARD_NAME_RE = re.compile(r"^(.*)__part\d{3,}\.parquet$")
_JSON_BLOB_MIN_BYTES = 10_240
_JSON_BLOB_MULTIROW_MAX_ROWS = 500
_GEOJSON_MAX_NULL_RATIO = 0.05


@dataclass
class ParquetInspectContext:
    """Bounded O(1)-footer + 5-row-peek inspection context for one Silver Parquet file."""

    pq_path: Path
    rel: str
    family: str
    size_bytes: int
    pf: pq.ParquetFile
    num_rows: int
    col_names: list[str]
    data_cols: list[str]
    head_rows: list[dict[str, Any]]
    receipt: dict[str, Any] | None
    keys_present: set[str]
    receipt_keys: list[str]
    source_group: str
    pii_r2_key: str
    overrides: Sequence[IntakeOverride]
    allow_null_geom: bool
    allow_json_blob: bool
    rng: random.Random
    strict_receipt_context: bool = False
    p0_failures: list[dict[str, Any]] = field(default_factory=list)
    p1_warnings: list[dict[str, Any]] = field(default_factory=list)
    slices: dict[str, list[dict[str, Any]]] = field(
        default_factory=lambda: {
            "extension_mismatches": [],
            "high_vote_outliers": [],
            "invalid_geojson_coords": [],
            "subtotal_edge_hits": [],
        }
    )
    samples: list[dict[str, Any]] = field(default_factory=list)


def _sample_rows_from_parquet(
    pf: pq.ParquetFile, n_pick: int, rng: random.Random
) -> list[tuple[int, dict[str, Any]]]:
    """Read up to ``n_pick`` random rows across row groups using zero-copy row slices."""
    num_rg = pf.num_row_groups
    total_rows = pf.metadata.num_rows
    if total_rows == 0 or num_rg == 0:
        return []
    out: list[tuple[int, dict[str, Any]]] = []
    rg_picks = [rng.randrange(num_rg) for _ in range(min(n_pick, total_rows))]
    for rg_idx in sorted(set(rg_picks)):
        rg_count = rg_picks.count(rg_idx)
        tbl = pf.read_row_group(rg_idx)
        rg_n = tbl.num_rows
        if rg_n == 0:
            continue
        chosen = rng.sample(range(rg_n), min(rg_count, rg_n))
        for local_i in chosen:
            row_map = tbl.slice(local_i, 1).to_pylist()[0]
            out.append(
                (
                    rg_idx * 100_000 + local_i,
                    {str(k): ("" if v is None else str(v)[:140]) for k, v in row_map.items()},
                )
            )
    return out


def _read_head_rows(pf: pq.ParquetFile, *, limit: int = 5) -> list[dict[str, Any]]:
    """Peek up to ``limit`` leading rows without materializing full row groups."""
    if pf.metadata.num_rows == 0 or pf.num_row_groups == 0:
        return []
    try:
        batch = next(pf.iter_batches(batch_size=limit))
        return batch.to_pylist()[:limit]
    except StopIteration:
        return []


def _is_year_token(token: str) -> bool:
    s = token.strip()
    return len(s) == 4 and s.isdigit() and 1900 <= int(s) <= 2099


def _resolve_family(rel: str) -> str:
    """Resolve canonical Silver family from deepest known directory segment."""
    parts = rel.split("/")
    for seg in reversed(parts[:-1]):
        if seg in _KNOWN_FAMILIES:
            return seg
    return parts[0] if "/" in rel else "root"


def _parse_nonneg_int(val: Any) -> int | None:
    """Strictly parse a non-negative integer, rejecting bools, floats, strings, and negatives."""
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        return None
    return val


def _is_headerless_data_as_header(
    data_cols: Sequence[str],
    row1: Sequence[Any] | None = None,
) -> bool:
    if len(data_cols) < 4:
        return False
    if all(_SYNTH_COL_RE.match(c.strip()) for c in data_cols):
        return False
    has_noaa_station = any(_NOAA_STATION_COL_RE.match(c.strip()) for c in data_cols)
    has_yyyymmdd = any(_YYYYMMDD_COL_RE.match(c.strip()) for c in data_cols)
    if has_noaa_station and has_yyyymmdd:
        return True
    date_cols = sum(1 for c in data_cols if _FULL_DATE_COL_RE.match(c.strip()))
    non_year_num_cols = sum(
        1 for c in data_cols if _PURE_NUM_COL_RE.match(c.strip()) and not _is_year_token(c.strip())
    )
    if date_cols >= 2 and non_year_num_cols >= 2:
        return True
    if is_sequential_ordinal_header(data_cols, row1=row1):
        return False
    return is_headerless_first_row(data_cols, row1=row1)


def _matching_overrides(
    keys: Sequence[str],
    overrides: Sequence[IntakeOverride],
) -> list[IntakeOverride]:
    out: list[IntakeOverride] = []
    for k in keys:
        ov = match_intake_override(k, overrides)
        if ov is not None:
            out.append(ov)
    return out


_CONTROL_PLANE_INDEX_FILENAMES: frozenset[str] = frozenset(
    {
        "_derived_index.parquet",
        "_path_index.parquet",
    }
)


def _is_cluster_index_filename(rel: str) -> bool:
    rel_name = Path(rel).name
    return rel_name.startswith("_") and rel_name.endswith("_cluster_index.parquet")


def _requires_documented_provenance_for_rel(rel: str) -> bool:
    """Enforce Gate 2 on all Parquets (including cluster indexes & arbitrary ``_*.parquet``).

    Only explicit control-plane index filenames (``_derived_index.parquet``,
    ``_path_index.parquet``) are exempted.
    """
    return Path(rel).name not in _CONTROL_PLANE_INDEX_FILENAMES


def _text_contains_silver_private(text: str) -> bool:
    cur = text
    for _ in range(16):
        if "silver_private" in cur.lower():
            return True
        if "%" not in cur:
            return False
        decoded = unquote(cur, errors="replace")
        if decoded == cur:
            return False
        cur = decoded
    return "silver_private" in cur.lower()


def _contains_silver_private(obj: Any) -> bool:
    if isinstance(obj, str):
        return _text_contains_silver_private(obj)
    if isinstance(obj, Mapping):
        return any(
            _contains_silver_private(k) or _contains_silver_private(v) for k, v in obj.items()
        )
    if isinstance(obj, (list, tuple, set)):
        return any(_contains_silver_private(item) for item in obj)
    return False


def _is_string_like_arrow_type(ft: pa.DataType) -> bool:
    if pa.types.is_string(ft) or pa.types.is_large_string(ft) or pa.types.is_string_view(ft):
        return True
    if pa.types.is_dictionary(ft):
        vt = ft.value_type
        return pa.types.is_string(vt) or pa.types.is_large_string(vt) or pa.types.is_string_view(vt)
    return False


def _has_valid_promoted_enclave_sha256(receipt: Mapping[str, Any] | None) -> bool:
    """Return True iff sibling receipt carries a valid 64-hex ``promoted_from_enclave_sha256``."""
    if not isinstance(receipt, Mapping):
        return False
    extra = receipt.get("extra_meta")
    extra_map = extra if isinstance(extra, Mapping) else {}
    top_val = receipt.get("promoted_from_enclave_sha256")
    extra_val = extra_map.get("promoted_from_enclave_sha256")
    if top_val is not None and extra_val is not None and top_val != extra_val:
        return False
    val = top_val if top_val is not None else extra_val
    return isinstance(val, str) and bool(_SHA256_LOWER_HEX_RE.match(val))
