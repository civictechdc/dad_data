#!/usr/bin/env python3
"""Deterministic Phase 3 pre-pin blind audit & 8-rule DRY Universal Detector for Silver releases.

Uses ``ThreadPoolExecutor(8)`` with O(1) Parquet footer inspection + bounded 5-row peeks
and streaming row-group projections so 8,000+ file releases audit in seconds under bounded
RAM while enforcing unified single-owner predicates across all 8 ``INVARIANT_SPECS`` rules:
1. ``pii_and_visibility_isolation`` (P0)
2. ``banner_and_header_integrity`` (P0/P1)
3. ``cvr_meta_and_value_hygiene`` (P0/P1)
4. ``multi_row_json_blob_gate`` (P0/P1)
5. ``receipt_truncation_and_gaps`` (P0/P1)
6. ``geo_state_consistency`` (P0/P1)
7. ``cluster_fragmentation_and_dedup`` (P1)
8. ``null_masking_sentinels_and_derived`` (P0/P1)
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import re
from typing import Any, Literal

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks, find_forbidden_tokens
from r2_silver_intake.cli.normalize_r2_silver import _PROVENANCE_COLS, _infer_state_abbr
from r2_silver_intake.cli.probe_r2_archive import load_extra_quarantine_keys
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION, receipt_path_for
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS, is_cvr_meta_column
from r2_silver_intake.intake.adapters.enr import reconcile_vote_type_totals
from r2_silver_intake.intake.adapters.geojson import validate_state_bbox
from r2_silver_intake.intake.adapters.tabular import (
    _NO_DATA_HEADER_RE,
    detect_early_voting_multigrain,
    detect_row0_header_inversion,
    is_headerless_first_row,
    is_placeholder_header,
    is_sequential_ordinal_header,
    is_suspect_header_token,
    subtotal_row_mask,
)
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_ENCRYPTED_ARCHIVE_KEYS,
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MIRROR_INNER_DUPLICATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    KNOWN_OPAQUE_UUID_ENR_KEYS,
    RemapDirective,
    check_geo_state_consistency,
    lookup_known_encrypted_archive_entry,
    lookup_known_mirror_entry,
    lookup_mirror_quarantine_or_remap,
    strip_part_suffix,
)
from r2_silver_intake.intake.overrides import (
    IntakeOverride,
    load_intake_overrides,
    match_intake_override,
)
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE, has_individual_pii
from r2_silver_intake.intake.registry import canonical_header_sig, normalize_col_name

AuditVisibility = Literal["public", "private"]

INVARIANT_SPECS: tuple[tuple[str, str, str], ...] = (
    (
        "pii_and_visibility_isolation",
        "P0",
        "Unified PII columns, SSN values, license, enclave stamp & prefix isolation.",
    ),
    (
        "banner_and_header_integrity",
        "P0/P1",
        "Placeholder/banner headers, Row-0 inversion, 64-hex checksum tokens, headerless & UTF-16.",
    ),
    (
        "cvr_meta_and_value_hygiene",
        "P0/P1",
        "CVR metadata-as-contest, newlines, blank ENR choice_name & numeric selection >=5%.",
    ),
    (
        "multi_row_json_blob_gate",
        "P0/P1",
        "Unexploded oversized JSON blobs on 1-row (P0) and <=500-row (P1) tabular outputs.",
    ),
    (
        "receipt_truncation_and_gaps",
        "P0/P1",
        "Receipt conservation, bad_rows, member counts, exceeded_transfer_limit & cliffs.",
    ),
    (
        "geo_state_consistency",
        "P0/P1",
        "State/mirror quarantine, geo_state_consistency cross-state check & GeoJSON coords/bbox.",
    ),
    (
        "cluster_fragmentation_and_dedup",
        "P1",
        "O(F) footer schema-hash fragmentation and duplicate raw-SHA cluster rollup.",
    ),
    (
        "null_masking_sentinels_and_derived",
        "P0/P1",
        "Empty-string null masking, Excel formula literals, ENR conservation & derived Gate-6.",
    ),
)

_PRIVATE_HARD_BLOCK_VERDICTS: frozenset[str] = frozenset(
    {"MISLABELED_STATE", "MISLABELED_CYCLE", "EMPTY_OR_CORRUPT"}
)
_EXTRA_QUARANTINE_HARD_BLOCK_VERDICTS_PUBLIC: frozenset[str] = frozenset(
    {"EMPTY_OR_CORRUPT", "PII_FOUND", "PII_REVIEW_REQUIRED", "OCR_REQUIRED"}
)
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
_SHARD_NAME_RE = re.compile(r".*__part\d{3,}\.parquet$")
_JSON_BLOB_MIN_BYTES = 10_240
_JSON_BLOB_MULTIROW_MAX_ROWS = 500
_GEOJSON_MAX_NULL_RATIO = 0.05
_CVR_MIN_TOTAL_VOTES_FOR_UV_COLLAPSE = 20
_CVR_NUMERIC_SELECTION_P1_THRESHOLD = 0.05
_TRUNCATION_CLIFF_ROWS: frozenset[int] = frozenset({1_000, 2_000, 50_000, 1_048_575})

_FORBIDDEN_CVR_BALLOT_COLS = frozenset(
    {
        "cast_vote_record",
        "cvr_number",
        "cvrnumber",
        "cvr_id",
        "tabulator_num",
        "tabulatornum",
        "imprinted_id",
        "imprintedid",
        "unique_voting_identifier",
        "voting_session_identifier",
        "ballot_internal_uuid",
        "voter_id",
        "tabulator_cvr",
        "original_ballot_exception",
        "remaining_ballot_exception",
    }
)
# In private enclave voter-roll tables, `voter_id` is expected; ballot-ID columns stay forbidden.
_FORBIDDEN_PRIVATE_TABULAR_BALLOT_COLS = _FORBIDDEN_CVR_BALLOT_COLS - {"voter_id"}
_BALLOT_ID_COOCCUR_COLS = frozenset(
    {"ballot_style", "ballot_style_id", "precinct_id", "tabulator", "batch", "choice_1_1"}
)
_SHIFTED_CVR_TOKENS = ("cvrnumber", "tabulatornum", "imprintedid", "cast vote record")
_SHA256_LOWER_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_DERIVED_K_MIN_FLOOR = 11
_DERIVED_NON_COUNT_EXACT: frozenset[str] = frozenset(
    {
        "k_min",
        "year",
        "election_year",
        "fiscal_year",
        "p25",
        "p50",
        "p75",
        "p90",
        "version",
        "fips",
        "geoid",
        "zip",
        "zcta",
        "cd",
        "rank",
        "index",
        "ordinal",
        "tier",
    }
)
_DERIVED_NON_COUNT_GEO_RE = re.compile(r"^(?:zcta|cd)\d*$")
_DERIVED_NON_COUNT_SUFFIXES: tuple[str, ...] = (
    "_share",
    "_rate",
    "_pct",
    "_ratio",
    "_days",
    "_flag",
    "_year",
    "_id",
    "_fips",
    "_code",
    "_rank",
    "_index",
    "_ordinal",
    "_tier",
    "_version",
    "_zip",
)
_DERIVED_FLOAT_COUNT_EXACT: frozenset[str] = frozenset({"count", "n", "votes", "ballots", "voters"})
_DERIVED_FLOAT_COUNT_PREFIXES: tuple[str, ...] = (
    "stage_",
    "rej_",
    "attrition_",
    "excluded_",
    "n_",
    "ballots_",
    "voters_",
    "total_",
)
_DERIVED_FLOAT_COUNT_SUFFIXES: tuple[str, ...] = (
    "_n",
    "_count",
    "_total",
    "_tot",
    "_votes",
    "_ballots",
    "_voters",
    "_returns",
)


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


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_schema_catalog_no_leaks(schema_catalog_path: Path) -> list[str]:
    """Scan all string columns of ``schema_catalog.parquet`` for private local paths/secrets."""
    df = pd.read_parquet(schema_catalog_path)
    hits: list[str] = []
    for col in df.columns:
        if pd.api.types.is_string_dtype(df[col]) or pd.api.types.is_object_dtype(df[col]):
            for idx, val in enumerate(df[col].dropna().astype(str)):
                if not val:
                    continue
                found = find_forbidden_tokens(val, path=f"$.{col}[{idx}]")
                if found:
                    hits.extend(found)
                    if len(hits) >= 10:
                        return hits
    return hits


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


def _collect_receipt_source_keys(
    receipt: Mapping[str, Any],
    parquet_source_keys: set[str],
) -> list[str]:
    keys: list[str] = list(parquet_source_keys)
    for field_name in ("raw_input_sha256", "raw_sha256"):
        raw_val = receipt.get(field_name)
        if isinstance(raw_val, Mapping):
            keys.extend(str(k) for k in raw_val.keys() if k)
    extra = receipt.get("extra_meta")
    if isinstance(extra, Mapping):
        single = extra.get("source_r2_key")
        if isinstance(single, str) and single.strip():
            keys.append(single.strip())
        many = extra.get("source_r2_keys")
        if isinstance(many, (list, tuple)):
            keys.extend(str(k) for k in many if k)
    return sorted(set(keys))


def _load_receipt_payload(
    *,
    rel: str,
    pq_path: Path,
    visibility: AuditVisibility,
    require_receipts: bool,
    p0_failures: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, bool]:
    """Load sibling ``.sha256.json`` receipt once and check path/missing enclave rules."""
    rel_has_silver_private = "silver_private" in rel.split("/")
    emitted_private_leak = False
    if visibility == "public" and rel_has_silver_private:
        p0_failures.append(
            {
                "gate": "private_enclave_leak_in_public",
                "file": rel,
                "detail": "Path contains silver_private segment in public audit mode.",
            }
        )
        emitted_private_leak = True

    rp = receipt_path_for(pq_path)
    if not rp.is_file():
        if visibility == "private":
            p0_failures.append(
                {
                    "gate": "missing_private_enclave_stamp",
                    "file": rel,
                    "detail": "Missing sibling .sha256.json receipt in private enclave.",
                }
            )
        elif require_receipts:
            p0_failures.append(
                {
                    "gate": "missing_parquet_receipt",
                    "file": rel,
                    "detail": "Missing sibling .sha256.json receipt.",
                }
            )
        return None, emitted_private_leak

    try:
        receipt = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        p0_failures.append({"gate": "invalid_parquet_receipt", "file": rel, "detail": str(exc)})
        return None, emitted_private_leak
    if not isinstance(receipt, dict):
        p0_failures.append(
            {
                "gate": "invalid_parquet_receipt",
                "file": rel,
                "detail": "Receipt payload is not a JSON object.",
            }
        )
        return None, emitted_private_leak
    return receipt, emitted_private_leak


def _has_nonempty_str_map(val: Any) -> bool:
    """Return True iff ``val`` is a Mapping with >=1 non-empty string key AND value."""
    return isinstance(val, Mapping) and any(
        isinstance(k, str) and bool(k.strip()) and isinstance(v, str) and bool(v.strip())
        for k, v in val.items()
    )


def _has_nonempty_derived_from(val: Any) -> bool:
    """Return True iff ``val`` carries >=1 non-empty string lineage reference."""
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, (list, tuple)):
        return any(isinstance(item, str) and bool(item.strip()) for item in val)
    if isinstance(val, Mapping):
        return _has_nonempty_str_map(val)
    return False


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


def _verified_s1_remap_directive(
    r2_key: str,
    receipt: Mapping[str, Any] | None,
    overrides: Sequence[IntakeOverride],
) -> RemapDirective | None:
    """Return an audited S1 ``RemapDirective`` ONLY when sibling receipt documents remap lineage."""
    if not r2_key or not isinstance(receipt, Mapping):
        return None
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(r2_key, overrides=overrides)
    if q_entry is not None or remap_dir is None:
        return None

    em = receipt.get("extra_meta") if isinstance(receipt.get("extra_meta"), Mapping) else {}
    target_keys = {k for k in (r2_key, remap_dir.remapped_from_r2_key) if k}

    remapped_from = str(
        em.get("remapped_from_r2_key") or receipt.get("remapped_from_r2_key") or ""
    ).strip()
    remap_reason = str(receipt.get("remap_reason") or em.get("remap_reason") or "").strip()
    if remapped_from and remap_reason:
        from_tokens = {tok.strip() for tok in remapped_from.split(";") if tok.strip()}
        if remapped_from in target_keys or bool(from_tokens & target_keys):
            return remap_dir

    remapped_inputs = em.get("remapped_inputs")
    if isinstance(remapped_inputs, Sequence) and not isinstance(remapped_inputs, (str, bytes)):
        for item in remapped_inputs:
            if not isinstance(item, Mapping):
                continue
            item_from = str(item.get("remapped_from_r2_key") or "").strip()
            item_rk = str(item.get("r2_key") or "").strip()
            item_reason = str(item.get("remap_reason") or "").strip()
            if item_reason and (item_from in target_keys or item_rk in target_keys):
                return remap_dir

    return None


def _is_verified_la_vsap_codebook_receipt(
    r2_key: str,
    receipt: Mapping[str, Any] | None,
) -> bool:
    """Return True iff LA VSAP ``la.csv.gz`` carries verified CandidateCodes codebook provenance."""
    if not r2_key or not isinstance(receipt, Mapping):
        return False
    if lookup_known_mirror_entry(r2_key, KNOWN_MANUAL_REVIEW_GATES) is not None:
        return False
    known = lookup_known_mirror_entry(r2_key, KNOWN_MISLABELED_MIRROR_KEYS)
    if known is None or known[0] != "UNMAPPED_VSAP_CODEBOOK":
        return False

    em = receipt.get("extra_meta")
    raw_shas = receipt.get("raw_sha256")
    if not isinstance(em, Mapping) or not isinstance(raw_shas, Mapping):
        return False
    cb_key = str(em.get("la_vsap_codebook_r2_key") or "").strip()
    cb_sha = str(em.get("la_vsap_codebook_sha256") or "").strip()
    if not cb_key or "candidatecodes" not in cb_key.lower():
        return False
    if not _SHA256_LOWER_HEX_RE.match(cb_sha):
        return False
    return str(raw_shas.get(cb_key) or "").strip() == cb_sha


def _validate_receipt_payload(
    *,
    rel: str,
    receipt: Mapping[str, Any],
    emitted_private_leak: bool,
    visibility: AuditVisibility,
    parquet_source_keys: set[str],
    overrides: Sequence[IntakeOverride],
    num_rows: int,
    family: str,
    p0_failures: list[dict[str, Any]],
    p1_warnings: list[dict[str, Any]],
    require_documented_provenance: bool = True,
) -> None:
    """Validate receipt visibility, path leaks, conservation counts, and truncation gaps."""
    leak_hits = find_forbidden_tokens(receipt, path=f"$.receipt[{rel}]")
    if leak_hits:
        p0_failures.append(
            {"gate": "receipt_private_path_leak", "file": rel, "hits": leak_hits[:5]}
        )

    enclave_cls = str(receipt.get("enclave_classification") or "").strip()
    silver_key = str(receipt.get("silver_r2_key") or "").strip()
    silver_prefix = str(receipt.get("silver_prefix") or "").strip()
    receipt_vis = str(receipt.get("visibility") or "").strip()
    extra_meta = receipt.get("extra_meta")
    extra_enclave_cls = (
        str(extra_meta.get("enclave_classification") or "").strip()
        if isinstance(extra_meta, Mapping)
        else ""
    )

    if visibility == "public":
        if not emitted_private_leak and (
            enclave_cls == ENCLAVE_CLASSIFICATION
            or extra_enclave_cls == ENCLAVE_CLASSIFICATION
            or receipt_vis == "private"
            or "silver_private" in silver_prefix
            or silver_key.startswith("silver_private/")
            or "silver_private/" in silver_key
        ):
            p0_failures.append(
                {
                    "gate": "private_enclave_leak_in_public",
                    "file": rel,
                    "enclave_classification": enclave_cls or extra_enclave_cls,
                    "silver_r2_key": silver_key,
                }
            )
    else:
        if receipt_vis == "public":
            p0_failures.append(
                {
                    "gate": "public_prefix_leak_in_private",
                    "file": rel,
                    "visibility": receipt_vis,
                    "detail": "Contradictory visibility='public' stamp in private enclave receipt.",
                }
            )
        if enclave_cls != ENCLAVE_CLASSIFICATION:
            p0_failures.append(
                {
                    "gate": "missing_private_enclave_stamp",
                    "file": rel,
                    "enclave_classification": enclave_cls,
                }
            )
        if "silver/v1/" in silver_key:
            p0_failures.append(
                {
                    "gate": "public_prefix_leak_in_private",
                    "file": rel,
                    "silver_r2_key": silver_key,
                }
            )
        elif not silver_key.startswith("silver_private/v1/"):
            p0_failures.append(
                {
                    "gate": "missing_private_enclave_stamp",
                    "file": rel,
                    "silver_r2_key": silver_key,
                    "detail": "silver_r2_key must start with silver_private/v1/.",
                }
            )

    conservation = receipt.get("conservation")
    if conservation is not None and not isinstance(conservation, Mapping):
        p0_failures.append(
            {
                "gate": "invalid_parquet_receipt",
                "file": rel,
                "detail": "Receipt conservation field must be a JSON object or null.",
            }
        )
        return
    if isinstance(conservation, Mapping):
        bad_rows_raw = conservation.get("bad_rows")
        bad_rows_allowed_raw = conservation.get("bad_rows_allowed")
        bad_rows: int | None = 0 if bad_rows_raw is None else _parse_nonneg_int(bad_rows_raw)
        if bad_rows is None:
            p0_failures.append(
                {
                    "gate": "invalid_parquet_receipt",
                    "file": rel,
                    "detail": f"Invalid conservation.bad_rows value: {bad_rows_raw!r}",
                }
            )
        if bad_rows_allowed_raw is not None and _parse_nonneg_int(bad_rows_allowed_raw) is None:
            p0_failures.append(
                {
                    "gate": "invalid_parquet_receipt",
                    "file": rel,
                    "detail": (
                        f"Invalid conservation.bad_rows_allowed value: {bad_rows_allowed_raw!r}"
                    ),
                }
            )
        if bad_rows is not None:
            cand_keys = _collect_receipt_source_keys(receipt, parquet_source_keys)
            matched_ovs = _matching_overrides(cand_keys, overrides)
            allowed = max((ov.bad_rows_allowed for ov in matched_ovs), default=0)
            if bad_rows > allowed:
                p0_failures.append(
                    {
                        "gate": "receipt_bad_rows_exceeded",
                        "file": rel,
                        "bad_rows": bad_rows,
                        "allowed": allowed,
                    }
                )

        raw_members = {
            "archive_members_total": conservation.get("archive_members_total"),
            "archive_members_ingested": conservation.get("archive_members_ingested"),
            "archive_members_skipped": conservation.get("archive_members_skipped"),
        }
        if any(v is not None for v in raw_members.values()):
            parsed_members: dict[str, int] = {}
            invalid_member_fields: dict[str, Any] = {}
            for k, v in raw_members.items():
                if v is None:
                    continue
                pv = _parse_nonneg_int(v)
                if pv is None:
                    invalid_member_fields[k] = v
                else:
                    parsed_members[k] = pv
            if invalid_member_fields:
                p0_failures.append(
                    {
                        "gate": "invalid_parquet_receipt",
                        "file": rel,
                        "detail": (
                            f"Invalid conservation member count(s): {invalid_member_fields!r}"
                        ),
                    }
                )
            elif (
                len(parsed_members) != 3
                or (
                    parsed_members["archive_members_ingested"]
                    + parsed_members["archive_members_skipped"]
                )
                != parsed_members["archive_members_total"]
            ):
                p0_failures.append(
                    {
                        "gate": "receipt_member_conservation_mismatch",
                        "file": rel,
                        **raw_members,
                    }
                )

    em = extra_meta if isinstance(extra_meta, Mapping) else {}
    is_census_cd_pl = (
        str(receipt.get("adapter_id") or "") == "census_cd_pl_zip"
        or em.get("archive_kind") == "census_cd_pl_zip"
    )
    if is_census_cd_pl:
        cons = conservation if isinstance(conservation, Mapping) else {}
        skipped_raw = cons.get("archive_members_skipped")
        if skipped_raw is None:
            skipped_raw = em.get("archive_members_skipped")
        skipped_int = _parse_nonneg_int(skipped_raw) if skipped_raw is not None else 0
        if em.get("member_conservation_ok") is False or (
            skipped_int is not None and skipped_int > 0
        ):
            p0_failures.append(
                {
                    "gate": "census_member_conservation_failed",
                    "file": rel,
                    "member_conservation_ok": em.get("member_conservation_ok"),
                    "archive_members_total": (
                        cons.get("archive_members_total")
                        if cons.get("archive_members_total") is not None
                        else em.get("archive_members_total")
                    ),
                    "archive_members_ingested": (
                        cons.get("archive_members_ingested")
                        if cons.get("archive_members_ingested") is not None
                        else em.get("archive_members_ingested")
                    ),
                    "archive_members_skipped": skipped_raw,
                }
            )

    # Gate 2 fail-closed documented provenance completeness (public, private, derived & indexes).
    # Never exempt arbitrary `_*.parquet` filenames (e.g., `tabular/_helper.parquet`).
    is_cluster_index = _is_cluster_index_filename(rel)
    if _requires_documented_provenance_for_rel(rel):
        missing_prov: list[str] = []
        if require_documented_provenance:
            raw_source_urls = receipt.get("source_urls")
            clean_source_urls = (
                [u.strip() for u in raw_source_urls if isinstance(u, str) and u.strip()]
                if isinstance(raw_source_urls, list)
                else []
            )
            has_source_urls = bool(clean_source_urls)
            if not has_source_urls:
                missing_prov.append("source_urls")

            raw_sha_val = receipt.get("raw_sha256")
            raw_in_sha_val = receipt.get("raw_input_sha256")
            em_keys = em.get("source_r2_keys")
            em_single_key = em.get("source_r2_key")
            has_derived_from = any(
                _has_nonempty_derived_from(v)
                for v in (receipt.get("derived_from"), em.get("derived_from"))
            )
            has_cluster_catalog_ref = is_cluster_index and any(
                u.endswith("/manifests/schema_catalog.parquet")
                or u == "manifests/schema_catalog.parquet"
                for u in clean_source_urls
            )
            has_raw_lineage = (
                _has_nonempty_str_map(raw_sha_val)
                or (isinstance(raw_sha_val, str) and bool(raw_sha_val.strip()))
                or _has_nonempty_str_map(raw_in_sha_val)
                or (isinstance(raw_in_sha_val, str) and bool(raw_in_sha_val.strip()))
                or (isinstance(em_single_key, str) and bool(em_single_key.strip()))
                or (
                    isinstance(em_keys, (list, tuple))
                    and any(isinstance(k, str) and bool(k.strip()) for k in em_keys)
                )
                or has_derived_from
                or has_cluster_catalog_ref
                or _has_valid_promoted_enclave_sha256(receipt)
            )
            if not has_raw_lineage:
                missing_prov.append("raw_lineage")

            if str(receipt.get("receipt_version") or "").strip() == "silver_receipt.v2":
                if not str(receipt.get("adapter_id") or "").strip():
                    missing_prov.append("adapter_id")
                if not str(receipt.get("parser_version") or "").strip():
                    missing_prov.append("parser_version")

        remapped_from = str(
            em.get("remapped_from_r2_key") or receipt.get("remapped_from_r2_key") or ""
        ).strip()
        if remapped_from:
            remap_reason = str(receipt.get("remap_reason") or em.get("remap_reason") or "").strip()
            if not remap_reason:
                missing_prov.append("remap_reason")

        if missing_prov:
            p0_failures.append(
                {
                    "gate": "receipt_missing_documented_provenance",
                    "file": rel,
                    "missing": missing_prov,
                }
            )

    # Rule 5b: API exceededTransferLimit / exact row-cliff truncation audit.
    if bool(em.get("exceeded_transfer_limit")) and not em.get("source_gaps"):
        p1_warnings.append(
            {
                "gate": "receipt_unannotated_truncation_cliff",
                "file": rel,
                "row_count": num_rows,
                "reason": "exceeded_transfer_limit_without_source_gaps",
            }
        )
    elif (
        family in ("tabular", "excel", "geojson")
        and num_rows in _TRUNCATION_CLIFF_ROWS
        and not em.get("source_gaps")
        and not em.get("exceeded_transfer_limit")
    ):
        p1_warnings.append(
            {
                "gate": "receipt_unannotated_truncation_cliff",
                "file": rel,
                "row_count": num_rows,
                "reason": "exact_platform_row_cliff",
            }
        )


def _audit_parquet_receipt(
    *,
    rel: str,
    pq_path: Path,
    visibility: AuditVisibility,
    require_receipts: bool,
    parquet_source_keys: set[str],
    overrides: Sequence[IntakeOverride],
    p0_failures: list[dict[str, Any]],
    require_documented_provenance: bool | None = None,
) -> None:
    """Compatibility wrapper for direct receipt audit callers."""
    check_prov_fields = (
        True if require_documented_provenance is None else bool(require_documented_provenance)
    )
    require_receipt_for_prov = (require_documented_provenance is True) or (
        require_receipts and check_prov_fields
    )
    receipt, emitted_private_leak = _load_receipt_payload(
        rel=rel,
        pq_path=pq_path,
        visibility=visibility,
        require_receipts=require_receipts,
        p0_failures=p0_failures,
    )
    if receipt is not None:
        dummy_p1: list[dict[str, Any]] = []
        _validate_receipt_payload(
            rel=rel,
            receipt=receipt,
            emitted_private_leak=emitted_private_leak,
            visibility=visibility,
            parquet_source_keys=parquet_source_keys,
            overrides=overrides,
            num_rows=0,
            family=_resolve_family(rel),
            p0_failures=p0_failures,
            p1_warnings=dummy_p1,
            require_documented_provenance=check_prov_fields,
        )
    elif require_receipt_for_prov and _requires_documented_provenance_for_rel(rel):
        p0_failures.append(
            {
                "gate": "receipt_missing_documented_provenance",
                "file": rel,
                "missing": ["receipt_file"],
            }
        )


def _collect_tar_member_col0_sources(
    pf: pq.ParquetFile,
    *,
    cols_json_col: str,
    data_col_set: set[str],
) -> tuple[dict[tuple[str, str], set[str]], set[str]]:
    """Map ``(physical_col, logical_col)`` pairs to exact ``source_cols_json`` strings."""
    unique_json: set[str] = set()
    for batch in pf.iter_batches(columns=[cols_json_col], batch_size=262_144):
        for raw_val in batch.column(0).unique().to_pylist():
            if isinstance(raw_val, str) and raw_val.strip():
                unique_json.add(raw_val)

    sibling_cache: dict[str, list[str]] = {}
    col0_sources: dict[tuple[str, str], set[str]] = defaultdict(set)
    valid_member_json: set[str] = set()
    for raw_s in unique_json:
        try:
            parsed = json.loads(raw_s)
        except (ValueError, TypeError):
            continue
        if not isinstance(parsed, list) or not parsed or not isinstance(parsed[0], str):
            continue
        raw_c0 = parsed[0]
        if not raw_c0 or raw_c0.startswith("_source_"):
            continue
        norm_c0 = normalize_col_name(raw_c0)
        if norm_c0 and not norm_c0.startswith("_source_") and norm_c0 not in _PROVENANCE_COLS:
            if norm_c0 in data_col_set:
                valid_member_json.add(raw_s)
                col0_sources[(norm_c0, norm_c0)].add(raw_s)
                dup_count = sum(
                    1 for c in parsed if isinstance(c, str) and normalize_col_name(c) == norm_c0
                )
                if dup_count == 1:
                    if norm_c0 not in sibling_cache:
                        prefix = f"{norm_c0}_"
                        sibling_cache[norm_c0] = sorted(
                            col
                            for col in data_col_set
                            if col.startswith(prefix)
                            and col[len(prefix) :].isascii()
                            and col[len(prefix) :].isdigit()
                            and int(col[len(prefix) :]) >= 2
                        )
                    for sib in sibling_cache[norm_c0]:
                        col0_sources[(sib, norm_c0)].add(raw_s)
                continue
        if raw_c0 in data_col_set:
            valid_member_json.add(raw_s)
            logical = norm_c0 if norm_c0 and norm_c0 not in _PROVENANCE_COLS else raw_c0
            col0_sources[(raw_c0, logical)].add(raw_s)
    return dict(col0_sources), valid_member_json


def _check_tabular_formula_literals(
    pf: pq.ParquetFile,
    *,
    data_cols: Sequence[str],
    rel: str,
    p0_failures: list[dict[str, Any]],
    p1_warnings: list[dict[str, Any]] | None = None,
    num_rows: int = 0,
) -> None:
    if not data_cols or pf.num_row_groups == 0:
        return
    data_col_set = set(data_cols)
    str_cols: list[str] = []
    truncated = False
    for arrow_field in pf.schema_arrow:
        if arrow_field.name not in data_col_set:
            continue
        if str(arrow_field.type) in ("string", "large_string", "string_view"):
            if len(str_cols) < 512:
                str_cols.append(arrow_field.name)
            else:
                truncated = True
                break
    if not str_cols:
        return
    if truncated and p1_warnings is not None and num_rows > 1:
        p1_warnings.append(
            {
                "gate": "tabular_formula_check_truncated",
                "file": rel,
                "checked_cols": len(str_cols),
                "total_data_cols": len(data_cols),
                "num_rows": num_rows,
            }
        )

    chunks: list[dict[str, list[Any]]] = []
    rg0 = pf.read_row_group(0, columns=str_cols)
    chunks.append(rg0.slice(0, min(256, rg0.num_rows)).to_pydict())
    if pf.num_row_groups > 1:
        extra_rgs = list(range(1, pf.num_row_groups))
        step = max(len(extra_rgs) // 8, 1)
        for rg_idx in extra_rgs[::step][:8]:
            tbl = pf.read_row_group(rg_idx, columns=str_cols)
            if tbl.num_rows > 0:
                chunks.append(tbl.slice(0, min(32, tbl.num_rows)).to_pydict())

    for col in str_cols:
        non_empty = 0
        hits = 0
        sample = ""
        for chunk in chunks:
            for val in chunk.get(col) or ():
                if val is None:
                    continue
                s = str(val).strip()
                if not s:
                    continue
                non_empty += 1
                if _EXCEL_FORMULA_LITERAL_RE.match(s):
                    hits += 1
                    if not sample:
                        sample = s[:60]
        if hits >= 3 or (non_empty > 0 and (hits / non_empty) >= 0.05):
            p0_failures.append(
                {
                    "gate": "tabular_excel_formula_literal",
                    "file": rel,
                    "col": col,
                    "hits": hits,
                    "sampled_non_empty": non_empty,
                    "sample": sample,
                }
            )


def _check_enr_family(ctx: ParquetInspectContext) -> None:
    """Rule 3 / Rule 8 checks for ENR canonical outputs."""
    if ctx.family != "enr" or "votes" not in ctx.col_names:
        return
    df = pd.read_parquet(ctx.pq_path)
    neg_n = int((df["votes"] < 0).sum())
    if neg_n > 0:
        ctx.p0_failures.append({"gate": "negative_votes", "file": ctx.rel, "count": neg_n})
    if "vendor_total_votes" in df.columns:
        mismatches = reconcile_vote_type_totals(df)
        if mismatches:
            ctx.p0_failures.append(
                {
                    "gate": "enr_vote_conservation",
                    "file": ctx.rel,
                    "mismatch_count": len(mismatches),
                    "sample": mismatches[:3],
                }
            )
    if "choice_name" in df.columns:
        c_blank = df["choice_name"].fillna("").astype(str).str.strip().eq("")
        blank_n = int(c_blank.sum())
        if blank_n > 0:
            ctx.p0_failures.append(
                {"gate": "enr_blank_choice_name", "file": ctx.rel, "count": blank_n}
            )
    top = df.nlargest(min(3, len(df)), "votes")
    for _, tr in top.iterrows():
        ctx.slices["high_vote_outliers"].append(
            {
                "file": ctx.rel,
                "vendor": str(tr.get("vendor", "")),
                "contest": str(tr.get("contest_name", ""))[:80],
                "choice": str(tr.get("choice_name", ""))[:80],
                "votes": int(tr["votes"]),
            }
        )


_CVR_HEADER_PREC_TOKENS: frozenset[str] = frozenset(
    {"precinct", "precinct name", "precinctname", "precinctportion", "precinct portion"}
)
_CVR_HEADER_BTYPE_TOKENS: frozenset[str] = frozenset(
    {
        "ballot style",
        "ballot type",
        "ballotstyle",
        "ballottype",
        "counting group",
        "countinggroup",
    }
)
_CVR_HEADER_CONTEST_TOKENS: frozenset[str] = frozenset(
    {"contest", "contest name", "contest title", "contestname"}
)
_INVALID_RAW_KEY_SEG_RE = re.compile(r"(?:^|/)invalid_[^/]+", re.IGNORECASE)


def _check_cvr_family(ctx: ParquetInspectContext) -> None:
    """Rule 3 / Rule 6 checks for canonical CVR Parquets."""
    if ctx.family != "cvr_canonical":
        return
    bad_cols = sorted(set(ctx.col_names) & _FORBIDDEN_CVR_BALLOT_COLS)
    if bad_cols:
        ctx.p0_failures.append(
            {"gate": "cvr_ballot_level_column_leak", "file": ctx.rel, "cols": bad_cols}
        )
    if tuple(ctx.col_names) != CVR_CANONICAL_COLUMNS:
        ctx.p0_failures.append(
            {"gate": "cvr_schema_mismatch", "file": ctx.rel, "cols": ctx.col_names}
        )

    req_cvr = [
        c
        for c in (
            "votes",
            "is_undervote",
            "is_overvote",
            "source_trust",
            "reconciled_vs_official",
            "precinct_name",
            "ballot_type",
            "contest_name",
            "selection_name",
            "jurisdiction_name",
            "source_r2_key",
        )
        if c in ctx.col_names
    ]
    if not req_cvr:
        return

    neg_votes = 0
    bad_trust_rows = 0
    ones_rows = 0
    corrupt_rows = 0
    newline_contest_rows = 0
    numeric_id_rows = 0
    numeric_sel_rows = 0
    repeated_header_rows = 0
    repeated_header_votes = 0
    meta_contests: set[str] = set()
    cross_state_hits: list[dict[str, str]] = []
    seen_state_pairs: set[tuple[str, str]] = set()
    uv_totals_by_key: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    bin_totals_by_key: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    for batch in ctx.pf.iter_batches(columns=req_cvr, batch_size=262_144):
        bdf = batch.to_pandas()
        if "votes" in bdf.columns:
            neg_votes += int((bdf["votes"] < 0).sum())
            ones_rows += int((bdf["votes"] == 1).sum())
        if {"votes", "is_undervote"}.issubset(bdf.columns):
            votes_ser = pd.to_numeric(bdf["votes"], errors="coerce").fillna(0).astype("int64")
            is_uv_flag = bdf["is_undervote"].fillna(False).astype(bool)
            is_ov_flag = (
                bdf["is_overvote"].fillna(False).astype(bool)
                if "is_overvote" in bdf.columns
                else pd.Series(False, index=bdf.index)
            )
            is_uv = is_uv_flag
            if "selection_name" in bdf.columns:
                sel_up = bdf["selection_name"].fillna("").astype(str).str.strip().str.upper()
                is_uv = is_uv | sel_up.eq("UNDERVOTE")
            rk_ser = (
                bdf["source_r2_key"].fillna("").astype(str)
                if "source_r2_key" in bdf.columns
                else pd.Series([ctx.rel] * len(bdf), index=bdf.index)
            )
            grp_df = pd.DataFrame(
                {"rk": rk_ser, "tot": votes_ser, "non_uv": votes_ser.where(~is_uv, 0)}
            )
            for rk_key, row_agg in (
                grp_df.groupby("rk", dropna=False)[["tot", "non_uv"]].sum().iterrows()
            ):
                entry = uv_totals_by_key[str(rk_key or ctx.rel)]
                entry[0] += int(row_agg["tot"])
                entry[1] += int(row_agg["non_uv"])
            if "selection_name" in bdf.columns:
                sel_strip = bdf["selection_name"].fillna("").astype(str).str.strip()
                is_non_uv_ov = ~is_uv_flag & ~is_ov_flag
                is_bin = is_non_uv_ov & sel_strip.isin(("0", "1"))
                bin_df = pd.DataFrame(
                    {
                        "rk": rk_ser,
                        "tot": votes_ser.where(is_non_uv_ov, 0),
                        "bin": votes_ser.where(is_bin, 0),
                    }
                )
                for rk_key, row_agg in (
                    bin_df.groupby("rk", dropna=False)[["tot", "bin"]].sum().iterrows()
                ):
                    b_entry = bin_totals_by_key[str(rk_key or ctx.rel)]
                    b_entry[0] += int(row_agg["tot"])
                    b_entry[1] += int(row_agg["bin"])
        if {"source_trust", "reconciled_vs_official"}.issubset(bdf.columns):
            bad_trust_rows += int(
                (
                    (bdf["source_trust"] == "unverified_third_party_mirror")
                    & (bdf["reconciled_vs_official"] == True)  # noqa: E712
                ).sum()
            )
        if {"jurisdiction_name", "source_r2_key"}.issubset(bdf.columns):
            pairs = bdf[["jurisdiction_name", "source_r2_key"]].drop_duplicates()
            for j_val, rk_val in pairs.itertuples(index=False, name=None):
                j_up = str(j_val or "").strip().upper()
                rk_s = str(rk_val or "")
                if (j_up, rk_s) in seen_state_pairs:
                    continue
                seen_state_pairs.add((j_up, rk_s))
                remap_dir = _verified_s1_remap_directive(rk_s, ctx.receipt, ctx.overrides)
                remapped_state = (remap_dir.remap_state or "") if remap_dir is not None else ""
                mismatch = check_geo_state_consistency(
                    rk_s,
                    j_up,
                    valid_states=_US_STATE_TERR_ABBRS,
                    remapped_state=remapped_state,
                    overrides=ctx.overrides if remap_dir is not None else (),
                )
                if mismatch is not None:
                    cross_state_hits.append(mismatch)
        c_num_mask: pd.Series | None = None
        if "contest_name" in bdf.columns:
            c_raw = bdf["contest_name"].fillna("").astype(str)
            newline_contest_rows += int(c_raw.str.contains(_NEWLINE_RE, regex=True).sum())
            c_str = c_raw.str.strip()
            for cn in c_str[c_str != ""].unique():
                if is_cvr_meta_column(cn):
                    meta_contests.add(cn)
                if _CTRL_OR_REPL_RE.search(cn):
                    corrupt_rows += 1
            c_num_mask = c_str.str.match(_PURE_INT_ID_RE)
        if "selection_name" in bdf.columns:
            s_str = bdf["selection_name"].fillna("").astype(str).str.strip()
            corrupt_rows += int(s_str.str.contains(_CTRL_OR_REPL_RE, regex=True).sum())
            s_num_mask = s_str.str.match(_PURE_INT_ID_RE)
            numeric_sel_rows += int(s_num_mask.sum())
            c_num_mask = s_num_mask if c_num_mask is None else (c_num_mask | s_num_mask)
        if c_num_mask is not None:
            numeric_id_rows += int(c_num_mask.sum())
        hdr_mask = pd.Series(False, index=bdf.index)
        if {"precinct_name", "ballot_type"}.issubset(bdf.columns):
            p_low = bdf["precinct_name"].fillna("").astype(str).str.strip().str.lower()
            bt_low = bdf["ballot_type"].fillna("").astype(str).str.strip().str.lower()
            hdr_mask = hdr_mask | (
                p_low.isin(_CVR_HEADER_PREC_TOKENS) & bt_low.isin(_CVR_HEADER_BTYPE_TOKENS)
            )
        if "contest_name" in bdf.columns:
            cn_low = bdf["contest_name"].fillna("").astype(str).str.strip().str.lower()
            hdr_mask = hdr_mask | cn_low.isin(_CVR_HEADER_CONTEST_TOKENS)
        if bool(hdr_mask.any()):
            repeated_header_rows += int(hdr_mask.sum())
            if "votes" in bdf.columns:
                v_ser = pd.to_numeric(bdf["votes"], errors="coerce").fillna(0).astype("int64")
                repeated_header_votes += int(v_ser.loc[hdr_mask].sum())

    if neg_votes > 0:
        ctx.p0_failures.append({"gate": "cvr_negative_votes", "file": ctx.rel, "count": neg_votes})
    for rk_key, (tot_v, non_uv_v) in sorted(uv_totals_by_key.items()):
        if tot_v >= _CVR_MIN_TOTAL_VOTES_FOR_UV_COLLAPSE and non_uv_v == 0:
            ctx.p0_failures.append(
                {
                    "gate": "cvr_all_undervote_collapse",
                    "file": ctx.rel,
                    "source_r2_key": rk_key,
                    "total_votes": tot_v,
                }
            )
    for rk_key, (non_uv_ov_v, bin_v) in sorted(bin_totals_by_key.items()):
        if non_uv_ov_v >= 50 and bin_v >= max(50, int(non_uv_ov_v * 0.01)):
            ctx.p0_failures.append(
                {
                    "gate": "cvr_binary_selection_collapse",
                    "file": ctx.rel,
                    "source_r2_key": rk_key,
                    "total_votes": non_uv_ov_v,
                    "binary_selection_votes": bin_v,
                }
            )
    if bad_trust_rows > 0:
        ctx.p0_failures.append(
            {"gate": "cvr_mirror_marked_reconciled", "file": ctx.rel, "rows": bad_trust_rows}
        )
    if meta_contests:
        ctx.p0_failures.append(
            {
                "gate": "cvr_meta_contest_leak",
                "file": ctx.rel,
                "contests": sorted(meta_contests)[:10],
            }
        )
    if repeated_header_rows > 0:
        ctx.p0_failures.append(
            {
                "gate": "cvr_repeated_header_row_leak",
                "file": ctx.rel,
                "rows": repeated_header_rows,
                "votes": repeated_header_votes,
            }
        )
    if newline_contest_rows > 0:
        ctx.p0_failures.append(
            {
                "gate": "cvr_newline_in_contest_name",
                "file": ctx.rel,
                "rows": newline_contest_rows,
            }
        )
    if corrupt_rows > 0:
        ctx.p0_failures.append(
            {
                "gate": "cvr_binary_or_utf_corruption",
                "file": ctx.rel,
                "corrupt_hits": corrupt_rows,
            }
        )
    if cross_state_hits:
        ctx.p0_failures.append(
            {
                "gate": "cvr_cross_state_misattribution",
                "file": ctx.rel,
                "mismatches": cross_state_hits[:5],
            }
        )
    if ctx.num_rows > 0 and (
        (numeric_id_rows / ctx.num_rows) > 0.50
        or (numeric_sel_rows / ctx.num_rows) >= _CVR_NUMERIC_SELECTION_P1_THRESHOLD
    ):
        ctx.p1_warnings.append(
            {
                "gate": "cvr_numeric_id_names",
                "file": ctx.rel,
                "numeric_rows": numeric_id_rows,
                "numeric_selection_rows": numeric_sel_rows,
                "total_rows": ctx.num_rows,
                "ratio": round(numeric_id_rows / ctx.num_rows, 4),
                "selection_ratio": round(numeric_sel_rows / ctx.num_rows, 4),
            }
        )
    if ctx.num_rows >= 5000 and (ones_rows / ctx.num_rows) > 0.35:
        ctx.p1_warnings.append(
            {
                "gate": "cvr_high_votes_eq_1_ratio",
                "file": ctx.rel,
                "ones_rows": ones_rows,
                "total_rows": ctx.num_rows,
                "ratio": round(ones_rows / ctx.num_rows, 4),
            }
        )


def _check_geojson_family(ctx: ParquetInspectContext) -> None:
    """Rule 6 GeoJSON geometry validity, null ratio, and state bbox checks."""
    if ctx.family != "geojson":
        return
    if "coords_valid" in ctx.col_names:
        proj_cols = [
            c for c in ("coords_valid", "lon_min", "lat_min", "geometry_type") if c in ctx.col_names
        ]
        has_geom_cols = any(c in ctx.col_names for c in ("lon_min", "lat_min", "geometry_type"))
        invalid_nonempty_n = 0
        null_geom_n = 0
        for batch in ctx.pf.iter_batches(columns=proj_cols, batch_size=262_144):
            bdf = batch.to_pandas()
            is_valid = bdf["coords_valid"].fillna(False).astype(bool)
            if has_geom_cols:
                has_geom = pd.Series(False, index=bdf.index)
                if "lon_min" in bdf.columns:
                    has_geom = has_geom | bdf["lon_min"].notna()
                if "lat_min" in bdf.columns:
                    has_geom = has_geom | bdf["lat_min"].notna()
                if "geometry_type" in bdf.columns:
                    has_geom = has_geom | bdf["geometry_type"].fillna("").astype(
                        str
                    ).str.strip().ne("")
            else:
                has_geom = pd.Series(True, index=bdf.index)
            invalid_nonempty_n += int((has_geom & ~is_valid).sum())
            null_geom_n += int((~has_geom & ~is_valid).sum())
        if invalid_nonempty_n > 0:
            ctx.p0_failures.append(
                {
                    "gate": "geojson_invalid_coords",
                    "file": ctx.rel,
                    "invalid_rows": invalid_nonempty_n,
                    "total_rows": ctx.num_rows,
                }
            )
            ctx.slices["invalid_geojson_coords"].append(
                {
                    "file": ctx.rel,
                    "invalid_rows": invalid_nonempty_n,
                    "total_rows": ctx.num_rows,
                }
            )
        if (
            not ctx.allow_null_geom
            and null_geom_n > 0
            and (null_geom_n / ctx.num_rows) > _GEOJSON_MAX_NULL_RATIO
        ):
            ctx.p0_failures.append(
                {
                    "gate": "geojson_excessive_null_geometries",
                    "file": ctx.rel,
                    "null_geometry_rows": null_geom_n,
                    "total_rows": ctx.num_rows,
                    "ratio": round(null_geom_n / ctx.num_rows, 4),
                }
            )
        elif null_geom_n > 0:
            ctx.slices["invalid_geojson_coords"].append(
                {
                    "file": ctx.rel,
                    "null_geometry_rows": null_geom_n,
                    "total_rows": ctx.num_rows,
                }
            )

    if {"lon_min", "lat_min", "lon_max", "lat_max", "geometry_type"}.issubset(ctx.col_names):
        bbox_src_col = next(
            (c for c in ("source_r2_key", "_source_r2_key") if c in ctx.col_names), None
        )
        bbox_cols = ["lon_min", "lat_min", "lon_max", "lat_max", "geometry_type"]
        if bbox_src_col is not None:
            bbox_cols.append(bbox_src_col)
        bbox_df = pd.read_parquet(ctx.pq_path, columns=bbox_cols)
        if bbox_src_col is not None:
            for rk_val, sub_df in bbox_df.groupby(bbox_src_col, dropna=False):
                rk_s = "" if pd.isna(rk_val) else str(rk_val)
                remap_dir = _verified_s1_remap_directive(rk_s, ctx.receipt, ctx.overrides)
                state_abbr = (
                    remap_dir.remap_state.strip().upper()
                    if (remap_dir is not None and remap_dir.remap_state)
                    else _infer_state_abbr(rk_s)
                )
                bb_res = validate_state_bbox(sub_df, state_abbr=state_abbr)
                _record_bbox_result(ctx, rk_s, bb_res)
        else:
            bb_res = validate_state_bbox(bbox_df, state_abbr="")
            _record_bbox_result(ctx, "", bb_res)


def _record_bbox_result(ctx: ParquetInspectContext, rk_s: str, bb_res: Mapping[str, Any]) -> None:
    if not bb_res["valid"]:
        ctx.p0_failures.append(
            {
                "gate": "geojson_wrong_state_swap",
                "file": ctx.rel,
                "source_r2_key": rk_s,
                "state_abbr": bb_res["state_abbr"],
                "reason": bb_res["reason"],
                "in_state_rows": bb_res["in_state_rows"],
                "in_us_ratio": bb_res["in_us_ratio"],
            }
        )
        return
    if bb_res.get("multi_state_superset"):
        ctx.p1_warnings.append(
            {
                "gate": "geojson_multi_state_superset",
                "file": ctx.rel,
                "source_r2_key": rk_s,
                "state_abbr": bb_res["state_abbr"],
                "warning": bb_res["warning"],
                "distinct_states_hit": bb_res["distinct_states_hit"],
            }
        )
    if bb_res.get("out_of_us_rows", 0) > 0:
        ctx.p1_warnings.append(
            {
                "gate": "geojson_sparse_out_of_us_coords",
                "file": ctx.rel,
                "source_r2_key": rk_s,
                "out_of_us_rows": bb_res["out_of_us_rows"],
                "checked_rows": bb_res["checked_rows"],
                "sample_out_of_us": bb_res["sample_out_of_us"],
            }
        )


def _check_tabular_family(ctx: ParquetInspectContext) -> None:
    """Rules 2, 4, and 8 for tabular, excel, tar_bundle, and root Parquets."""
    if (
        ctx.family not in ("tabular", "excel", "tar_bundle", "root")
        or _is_cluster_index_filename(ctx.rel)
        or ctx.pq_path.name in _CONTROL_PLANE_INDEX_FILENAMES
    ):
        return

    bad_utf_cols = [c for c in ctx.col_names if "\ufffd" in c or "\x00" in c]
    if bad_utf_cols:
        ctx.p0_failures.append(
            {
                "gate": "tabular_utf16_header_corruption",
                "file": ctx.rel,
                "cols": bad_utf_cols[:5],
            }
        )

    data_cols = ctx.data_cols
    is_extreme_wide_singleton = ctx.num_rows == 1 and len(data_cols) >= 500
    if is_extreme_wide_singleton:
        ctx.p0_failures.append(
            {
                "gate": "tabular_extreme_wide_singleton",
                "file": ctx.rel,
                "col_count": len(data_cols),
            }
        )
    head_rows = ctx.head_rows
    row0 = head_rows[0] if head_rows else {}
    row1 = [row0.get(c) for c in data_cols] if head_rows else None

    suspect_cols = [c for c in data_cols if is_suspect_header_token(c)]
    no_data_cols = [c for c in data_cols if _NO_DATA_HEADER_RE.match(c.strip())]
    if suspect_cols or len(no_data_cols) >= 2 or detect_row0_header_inversion(data_cols, row1):
        ctx.p0_failures.append(
            {
                "gate": "tabular_banner_or_checksum_header",
                "file": ctx.rel,
                "cols": (suspect_cols or no_data_cols or data_cols)[:8],
            }
        )
    elif (
        data_cols
        and not all(_SYNTH_COL_RE.match(c.strip()) for c in data_cols)
        and (sum(1 for c in data_cols if is_placeholder_header(c)) / len(data_cols)) >= 0.40
    ):
        ctx.p1_warnings.append(
            {
                "gate": "tabular_high_placeholder_header_ratio",
                "file": ctx.rel,
                "cols": [c for c in data_cols if is_placeholder_header(c)][:8],
                "col_count": len(data_cols),
            }
        )

    if _is_headerless_data_as_header(data_cols, row1=row1):
        ctx.p0_failures.append(
            {
                "gate": "tabular_headerless_data_as_header",
                "file": ctx.rel,
                "cols": data_cols[:8],
            }
        )

    for hrow in head_rows:
        cells = " ".join(str(v or "").strip().lower() for v in list(hrow.values())[:14])
        if sum(1 for tok in _SHIFTED_CVR_TOKENS if tok in cells) >= 2:
            ctx.p0_failures.append({"gate": "tabular_shifted_cvr_header_leak", "file": ctx.rel})
            break

    if not is_extreme_wide_singleton:
        _check_tabular_formula_literals(
            ctx.pf,
            data_cols=data_cols,
            rel=ctx.rel,
            p0_failures=ctx.p0_failures,
            p1_warnings=ctx.p1_warnings,
            num_rows=ctx.num_rows,
        )

    row0_source_group = str(row0.get("_source_group") or "").strip().lower()
    receipt_legiscan = any(
        k.lower().startswith("raw/fetched-tier-bc/legiscan") or "/legiscan/" in k.lower()
        for k in ctx.receipt_keys
    )
    key_legiscan = (
        ctx.pii_r2_key.lower().startswith("raw/fetched-tier-bc/legiscan")
        or "/legiscan/" in ctx.pii_r2_key.lower()
    )
    is_legiscan = (
        ctx.source_group.lower() == "legiscan"
        or receipt_legiscan
        or "legiscan" in ctx.rel.lower()
        or (ctx.receipt is None and key_legiscan)
        or (
            not ctx.strict_receipt_context
            and ctx.receipt is None
            and not ctx.keys_present
            and row0_source_group == "legiscan"
        )
    )
    if not ctx.allow_json_blob and not is_legiscan:
        if ctx.num_rows == 1:
            for col_k in data_cols:
                val = row0.get(col_k)
                if isinstance(val, str):
                    nbytes = len(val.encode("utf-8"))
                    if nbytes > _JSON_BLOB_MIN_BYTES and val.lstrip().startswith(("{", "[")):
                        ctx.p0_failures.append(
                            {
                                "gate": "tabular_oversized_json_blob_row",
                                "file": ctx.rel,
                                "col": col_k,
                                "cell_bytes": nbytes,
                            }
                        )
        elif 2 <= ctx.num_rows <= _JSON_BLOB_MULTIROW_MAX_ROWS:
            blob_col = None
            blob_bytes = 0
            for hrow in head_rows:
                for col_k in data_cols:
                    val = hrow.get(col_k)
                    if isinstance(val, str) and val.lstrip().startswith(("{", "[")):
                        nbytes = len(val.encode("utf-8"))
                        if nbytes > _JSON_BLOB_MIN_BYTES and nbytes > blob_bytes:
                            blob_col = col_k
                            blob_bytes = nbytes
            if blob_col is not None:
                ctx.p1_warnings.append(
                    {
                        "gate": "tabular_multirow_json_blob",
                        "file": ctx.rel,
                        "col": blob_col,
                        "row_count": ctx.num_rows,
                        "cell_bytes": blob_bytes,
                    }
                )

    # Rule 8: Empty-string "" null masking across bounded row-group sample (rg0 + up to 8 RGs).
    if data_cols and ctx.num_rows > 0 and ctx.pf.num_row_groups > 0:
        str_data_cols = [
            col_k
            for col_k in data_cols
            if _is_string_like_arrow_type(ctx.pf.schema_arrow.field(col_k).type)
        ]
        if str_data_cols:
            sample_cols_subset = str_data_cols[:512]
            masked_cols_set: set[str] = set()
            masked_row_count = 0
            rg0 = ctx.pf.read_row_group(0, columns=sample_cols_subset)
            sample_tbls = [rg0.slice(0, min(256, rg0.num_rows))]
            if ctx.pf.num_row_groups > 1:
                extra_rgs = list(range(1, ctx.pf.num_row_groups))
                step = max(len(extra_rgs) // 8, 1)
                for rg_idx in extra_rgs[::step][:8]:
                    tbl = ctx.pf.read_row_group(rg_idx, columns=sample_cols_subset)
                    if tbl.num_rows > 0:
                        sample_tbls.append(tbl.slice(0, min(32, tbl.num_rows)))
            for tbl in sample_tbls:
                tdict = tbl.to_pydict()
                n_t = tbl.num_rows
                row_has_empty = [False] * n_t
                for col_k, vals in tdict.items():
                    for r_i, v in enumerate(vals):
                        if v == "":
                            masked_cols_set.add(col_k)
                            row_has_empty[r_i] = True
                masked_row_count += sum(1 for flag in row_has_empty if flag)
            if masked_cols_set:
                masked_cols = [c for c in sample_cols_subset if c in masked_cols_set]
                ctx.p1_warnings.append(
                    {
                        "gate": "tabular_empty_string_null_masking",
                        "file": ctx.rel,
                        "masked_cols_count": len(masked_cols),
                        "masked_row_count": masked_row_count,
                        "sample_cols": masked_cols[:5],
                    }
                )

    if data_cols:
        _check_tabular_subtotals(ctx)
        if "row_grain" not in data_cols and ctx.num_rows >= 2 and ctx.num_rows <= 50_000:
            ev_probe_cols = [
                c
                for c in data_cols
                if normalize_col_name(c)
                in (
                    "jurisdiction",
                    "county",
                    "county_name",
                    "poll_place",
                    "polling_place",
                    "polling_location",
                    "early_voting_site",
                    "site_name",
                    "ev_site",
                )
            ]
            if len(ev_probe_cols) >= 2:
                ev_df = pd.read_parquet(ctx.pq_path, columns=ev_probe_cols)
                if detect_early_voting_multigrain(ev_df):
                    ctx.p0_failures.append(
                        {
                            "gate": "tabular_multigrain_missing_row_grain",
                            "file": ctx.rel,
                            "cols": ev_probe_cols[:6],
                            "row_count": ctx.num_rows,
                        }
                    )


def _check_tabular_subtotals(ctx: ParquetInspectContext) -> None:
    data_cols = ctx.data_cols
    first_col = data_cols[0]
    cols_json_col = next(
        (c for c in ("source_cols_json", "_source_cols_json") if c in ctx.col_names), None
    )
    member_col0: dict[tuple[str, str], set[str]] = {}
    valid_member_json: set[str] = set()
    if cols_json_col is not None:
        member_col0, valid_member_json = _collect_tar_member_col0_sources(
            ctx.pf, cols_json_col=cols_json_col, data_col_set=set(data_cols)
        )

    sub_hit_counts: dict[str, int] = {}
    if cols_json_col is not None and member_col0:
        targets_by_col: dict[str, list[tuple[str, set[str]]]] = defaultdict(list)
        for (phys_col, logical_col), srcs in sorted(member_col0.items()):
            targets_by_col[phys_col].append((logical_col, srcs))
        check_cols = sorted(set(targets_by_col) | {first_col})
        for chunk_start in range(0, len(check_cols), 64):
            chunk_cols = check_cols[chunk_start : chunk_start + 64]
            for batch in ctx.pf.iter_batches(
                columns=[cols_json_col, *chunk_cols], batch_size=262_144
            ):
                src_series = batch.column(0).to_pandas().fillna("").astype(str)
                fallback_mask = (
                    ~src_series.isin(valid_member_json) if first_col in chunk_cols else None
                )
                for offset, phys_col in enumerate(chunk_cols, start=1):
                    col_series = batch.column(offset).to_pandas()
                    col_mask_total = pd.Series(False, index=col_series.index)
                    col_targets = targets_by_col.get(phys_col, [])
                    for logical_col, srcs in col_targets:
                        row_mask = src_series.isin(srcs)
                        if phys_col == first_col and fallback_mask is not None:
                            row_mask = row_mask | fallback_mask
                        if not bool(row_mask.any()):
                            continue
                        hit_mask = subtotal_row_mask(col_series.loc[row_mask], logical_col)
                        col_mask_total.loc[row_mask] = col_mask_total.loc[row_mask] | hit_mask
                    if (
                        not col_targets
                        and phys_col == first_col
                        and fallback_mask is not None
                        and bool(fallback_mask.any())
                    ):
                        hit_mask = subtotal_row_mask(col_series.loc[fallback_mask], first_col)
                        col_mask_total.loc[fallback_mask] = (
                            col_mask_total.loc[fallback_mask] | hit_mask
                        )
                    hits = int(col_mask_total.sum())
                    if hits > 0:
                        sub_hit_counts[phys_col] = sub_hit_counts.get(phys_col, 0) + hits
    else:
        first_hits = 0
        for batch in ctx.pf.iter_batches(columns=[first_col], batch_size=262_144):
            first_hits += int(subtotal_row_mask(batch.column(0).to_pandas(), first_col).sum())
        if first_hits > 0:
            sub_hit_counts[first_col] = first_hits

    for sub_col, sub_hits in sub_hit_counts.items():
        ctx.p1_warnings.append(
            {
                "gate": "tabular_subtotal_residual",
                "file": ctx.rel,
                "col": sub_col,
                "rows": sub_hits,
            }
        )
        ctx.slices["subtotal_edge_hits"].append(
            {"file": ctx.rel, "col": sub_col, "subtotal_rows": sub_hits}
        )


def _collect_present_values(sources: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> list[Any]:
    vals: list[Any] = []
    for src in sources:
        for k in keys:
            if k in src and src[k] is not None:
                vals.append(src[k])
    return vals


def _parse_finite_number(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return f


def _contains_silver_private(obj: Any) -> bool:
    if isinstance(obj, str):
        return "silver_private" in obj.lower()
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


def _is_derived_count_column(col_name: str, arrow_type: pa.DataType) -> bool:
    low = col_name.strip().lower()
    if not low or low in _DERIVED_NON_COUNT_EXACT or _DERIVED_NON_COUNT_GEO_RE.match(low):
        return False
    if low.startswith("is_") or low.endswith(_DERIVED_NON_COUNT_SUFFIXES):
        return False
    # Fail closed on all non-excluded integer columns in derived tables.
    if pa.types.is_integer(arrow_type):
        return True
    if pa.types.is_floating(arrow_type) or pa.types.is_decimal(arrow_type):
        return (
            low in _DERIVED_FLOAT_COUNT_EXACT
            or low.startswith(_DERIVED_FLOAT_COUNT_PREFIXES)
            or low.endswith(_DERIVED_FLOAT_COUNT_SUFFIXES)
        )
    return False


def _small_cell_mask_and_array(
    arr: pa.Array | pa.ChunkedArray, threshold: int
) -> tuple[pa.Array | pa.ChunkedArray, pa.Array | pa.ChunkedArray]:
    """Build typed PyArrow boolean mask for ``0 < val < threshold`` without int64 overflow."""
    if pa.types.is_decimal(arr.type):
        arr = pc.cast(arr, pa.float64())
    if pa.types.is_floating(arr.type):
        zero = pa.scalar(0.0, type=arr.type)
        hi = pa.scalar(float(threshold), type=arr.type)
        mask = pc.and_(pc.and_(pc.greater(arr, zero), pc.less(arr, hi)), pc.is_finite(arr))
        return arr, mask
    if pa.types.is_unsigned_integer(arr.type):
        max_val = (1 << arr.type.bit_width) - 1
        if threshold > max_val and arr.type.bit_width < 64:
            arr = pc.cast(arr, pa.uint64())
            max_val = (1 << 64) - 1
        zero = pa.scalar(0, type=arr.type)
        if threshold > max_val:
            return arr, pc.greater(arr, zero)
        hi = pa.scalar(threshold, type=arr.type)
        return arr, pc.and_(pc.greater(arr, zero), pc.less(arr, hi))
    max_val = (1 << (arr.type.bit_width - 1)) - 1
    if threshold > max_val and arr.type.bit_width < 64:
        arr = pc.cast(arr, pa.int64())
        max_val = (1 << 63) - 1
    zero = pa.scalar(0, type=arr.type)
    if threshold > max_val:
        return arr, pc.greater(arr, zero)
    hi = pa.scalar(threshold, type=arr.type)
    return arr, pc.and_(pc.greater(arr, zero), pc.less(arr, hi))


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


def _check_derived_family(ctx: ParquetInspectContext) -> None:
    """Gate 6 fail-closed disclosure-control & provenance checks for ``silver/v1/derived/``."""
    if ctx.family != "derived" or ctx.pq_path.name in _CONTROL_PLANE_INDEX_FILENAMES:
        return
    rec = ctx.receipt or {}
    extra = rec.get("extra_meta") if isinstance(rec.get("extra_meta"), Mapping) else {}
    rec_has_asserted = "asserted" in rec and rec.get("asserted") is not None
    extra_has_asserted = "asserted" in extra and extra.get("asserted") is not None
    rec_asserted = rec.get("asserted")
    extra_asserted = extra.get("asserted")
    asserted_ok = (
        (rec_has_asserted or extra_has_asserted)
        and (not rec_has_asserted or rec_asserted is False)
        and (not extra_has_asserted or extra_asserted is False)
    )
    if not asserted_ok:
        ctx.p0_failures.append({"gate": "derived_asserted_must_be_false", "file": ctx.rel})

    dc_top = (
        rec.get("disclosure_control") if isinstance(rec.get("disclosure_control"), Mapping) else {}
    )
    dc_extra = (
        extra.get("disclosure_control")
        if isinstance(extra.get("disclosure_control"), Mapping)
        else {}
    )
    dc_sources = (dc_top, rec, extra, dc_extra)
    reg_sources = (rec, extra, dc_top, dc_extra)

    k_min_vals = _collect_present_values(dc_sources, ("k_min",))
    k_min_parsed = [_parse_finite_number(v) for v in k_min_vals]
    k_min_valid_nums = [v for v in k_min_parsed if v is not None]
    k_min_meta_ok = (
        bool(k_min_vals)
        and all(v is not None for v in k_min_parsed)
        and len(set(k_min_valid_nums)) == 1
    )
    k_min_num: float | None = k_min_valid_nums[0] if k_min_meta_ok else None

    reg_vals = _collect_present_values(reg_sources, ("rule_registry", "rule_registry_version"))
    rule_reg_ok = (
        bool(reg_vals)
        and all(isinstance(v, str) and bool(v.strip()) for v in reg_vals)
        and len({v.strip() for v in reg_vals}) == 1
    )

    supp_vals = _collect_present_values(dc_sources, ("suppressed_record_share",))
    supp_parsed = [_parse_finite_number(v) for v in supp_vals]
    supp_ok = (
        bool(supp_vals)
        and all(v is not None and 0.0 <= v <= 1.0 for v in supp_parsed)
        and len({v for v in supp_parsed if v is not None}) == 1
    )

    missing_meta: list[str] = []
    if not k_min_meta_ok:
        missing_meta.append("k_min")
    if not rule_reg_ok:
        missing_meta.append("rule_registry")
    if not supp_ok:
        missing_meta.append("suppressed_record_share")
    if missing_meta:
        ctx.p0_failures.append(
            {
                "gate": "derived_missing_disclosure_metadata",
                "file": ctx.rel,
                "missing_or_invalid": missing_meta,
            }
        )
    low_k_mins = [
        raw
        for raw, parsed in zip(k_min_vals, k_min_parsed, strict=True)
        if parsed is not None and parsed < _DERIVED_K_MIN_FLOOR
    ]
    if low_k_mins:
        ctx.p0_failures.append(
            {
                "gate": "derived_k_min_below_11",
                "file": ctx.rel,
                "k_min": min(low_k_mins, key=float),
            }
        )

    # Streaming small-cell disclosure scan across count columns (0 < val < effective_k_min).
    effective_k_min = (
        max(_DERIVED_K_MIN_FLOOR, int(math.ceil(k_min_num)))
        if (k_min_num is not None and k_min_num >= _DERIVED_K_MIN_FLOOR)
        else _DERIVED_K_MIN_FLOOR
    )
    count_cols = [
        c for c in ctx.data_cols if _is_derived_count_column(c, ctx.pf.schema_arrow.field(c).type)
    ]
    if count_cols and ctx.num_rows > 0:
        leak_count = 0
        leak_samples: list[dict[str, Any]] = []
        for batch in ctx.pf.iter_batches(columns=count_cols, batch_size=262_144):
            for col_idx, col_name in enumerate(count_cols):
                arr, mask = _small_cell_mask_and_array(batch.column(col_idx), effective_k_min)
                hit_count = int(pc.sum(mask).as_py() or 0)
                if hit_count > 0:
                    leak_count += hit_count
                    if len(leak_samples) < 5:
                        bad_vals = pc.filter(arr, mask).slice(0, 5 - len(leak_samples)).to_pylist()
                        for v in bad_vals:
                            leak_samples.append({"col": col_name, "value": v})
        if leak_count > 0:
            ctx.p0_failures.append(
                {
                    "gate": "derived_small_cell_disclosure_leak",
                    "file": ctx.rel,
                    "k_min_threshold": effective_k_min,
                    "leak_count": leak_count,
                    "samples": leak_samples[:5],
                }
            )

    # Zero forbidden tokens or "silver_private" substrings in receipt OR sampled string columns.
    rec_leaks = find_forbidden_tokens(rec, path=f"$.derived[{ctx.rel}]")
    rec_has_priv = _contains_silver_private(rec)
    data_leaks: list[str] = []
    data_has_priv = False
    str_cols = [
        name
        for name in ctx.col_names
        if _is_string_like_arrow_type(ctx.pf.schema_arrow.field(name).type)
    ]
    if str_cols and ctx.num_rows > 0 and ctx.pf.num_row_groups > 0:
        sample_chunks: list[dict[str, list[Any]]] = []
        rg0 = ctx.pf.read_row_group(0, columns=str_cols)
        sample_chunks.append(rg0.slice(0, min(256, rg0.num_rows)).to_pydict())
        if ctx.pf.num_row_groups > 1:
            extra_rgs = list(range(1, ctx.pf.num_row_groups))
            step = max(len(extra_rgs) // 8, 1)
            for rg_idx in extra_rgs[::step][:8]:
                tbl = ctx.pf.read_row_group(rg_idx, columns=str_cols)
                if tbl.num_rows > 0:
                    sample_chunks.append(tbl.slice(0, min(32, tbl.num_rows)).to_pydict())
        for chunk in sample_chunks:
            for col_name, vals in chunk.items():
                for idx, val in enumerate(vals):
                    if not isinstance(val, str) or not val:
                        continue
                    if "silver_private" in val.lower():
                        data_has_priv = True
                        if len(data_leaks) < 5:
                            data_leaks.append(f"$.{col_name}[{idx}]:silver_private")
                    toks = find_forbidden_tokens(val, path=f"$.{col_name}[{idx}]")
                    if toks and len(data_leaks) < 5:
                        data_leaks.extend(toks[: 5 - len(data_leaks)])
    if rec_leaks or rec_has_priv or data_leaks or data_has_priv:
        ctx.p0_failures.append(
            {
                "gate": "derived_provenance_path_leak",
                "file": ctx.rel,
                "receipt_silver_private": rec_has_priv,
                "data_silver_private": data_has_priv,
                "hits": (rec_leaks + data_leaks)[:5],
            }
        )


def _inspect_one_parquet(
    pq_path: Path,
    *,
    silver_root: Path,
    visibility: AuditVisibility,
    require_receipts: bool,
    blocked_keys: set[str],
    hard_blocked_extra_keys: set[str],
    restricted_keys: set[str],
    ext_mismatch_keys: set[str],
    overrides: Sequence[IntakeOverride],
    seed: int,
    require_documented_provenance: bool | None = None,
) -> dict[str, Any]:
    """Run all file-level rules on one Parquet using O(1) metadata + 5-row peek."""
    rel = pq_path.relative_to(silver_root).as_posix()
    family = _resolve_family(rel)
    size_bytes = pq_path.stat().st_size
    pf = pq.ParquetFile(pq_path)
    num_rows = int(pf.metadata.num_rows)
    col_names = list(pf.schema_arrow.names)
    data_cols = [c for c in col_names if not c.startswith("_source_") and c not in _PROVENANCE_COLS]
    p0_failures: list[dict[str, Any]] = []
    p1_warnings: list[dict[str, Any]] = []
    check_prov_fields = (
        True if require_documented_provenance is None else bool(require_documented_provenance)
    )
    require_receipt_for_prov = (require_documented_provenance is True) or (
        require_receipts and check_prov_fields
    )

    src_col = next((c for c in ("source_r2_key", "_source_r2_key") if c in col_names), None)
    keys_present: set[str] = set()
    if src_col is not None and num_rows > 0:
        for batch in pf.iter_batches(columns=[src_col], batch_size=262_144):
            keys_present.update(str(x) for x in batch.column(0).unique().to_pylist() if x)

    receipt, emitted_private_leak = _load_receipt_payload(
        rel=rel,
        pq_path=pq_path,
        visibility=visibility,
        require_receipts=require_receipts,
        p0_failures=p0_failures,
    )
    receipt_keys: list[str] = []
    source_group = ""
    raw_sha_digest = ""
    if receipt is not None:
        _validate_receipt_payload(
            rel=rel,
            receipt=receipt,
            emitted_private_leak=emitted_private_leak,
            visibility=visibility,
            parquet_source_keys=keys_present,
            overrides=overrides,
            num_rows=num_rows,
            family=family,
            p0_failures=p0_failures,
            p1_warnings=p1_warnings,
            require_documented_provenance=check_prov_fields,
        )
        receipt_keys = _collect_receipt_source_keys(receipt, keys_present)
        em = receipt.get("extra_meta") if isinstance(receipt.get("extra_meta"), Mapping) else {}
        source_group = str(em.get("source_group") or "").strip()
        raw_shas = receipt.get("raw_sha256")
        if isinstance(raw_shas, Mapping) and raw_shas:
            digest_src = "|".join(sorted(f"{k}:{v}" for k, v in raw_shas.items() if v))
            raw_sha_digest = hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:16]
    elif require_receipt_for_prov and _requires_documented_provenance_for_rel(rel):
        p0_failures.append(
            {
                "gate": "receipt_missing_documented_provenance",
                "file": rel,
                "missing": ["receipt_file"],
            }
        )

    pii_r2_key = (
        sorted(keys_present)[0] if keys_present else (receipt_keys[0] if receipt_keys else "")
    )
    matched_file_ovs = _matching_overrides(sorted(keys_present), overrides)
    allow_null_geom = any(ov.format == "geojson_allow_null_geometries" for ov in matched_file_ovs)
    allow_json_blob = any(ov.format == "json_blob_allowlisted" for ov in matched_file_ovs)

    file_rng = random.Random(f"{seed}:{rel}")
    head_rows = _read_head_rows(pf, limit=5)

    ctx = ParquetInspectContext(
        pq_path=pq_path,
        rel=rel,
        family=family,
        size_bytes=size_bytes,
        pf=pf,
        num_rows=num_rows,
        col_names=col_names,
        data_cols=data_cols,
        head_rows=head_rows,
        receipt=receipt,
        keys_present=keys_present,
        receipt_keys=receipt_keys,
        source_group=source_group,
        pii_r2_key=pii_r2_key,
        overrides=overrides,
        allow_null_geom=allow_null_geom,
        allow_json_blob=allow_json_blob,
        rng=file_rng,
        strict_receipt_context=bool(
            receipt is not None or require_receipts or require_receipt_for_prov
        ),
        p0_failures=p0_failures,
        p1_warnings=p1_warnings,
    )

    schema_hash = canonical_header_sig(data_cols)
    is_meta_index = (
        _is_cluster_index_filename(rel) or pq_path.name in _CONTROL_PLANE_INDEX_FILENAMES
    )
    is_shard = bool(_SHARD_NAME_RE.match(pq_path.name))

    if num_rows == 0:
        ctx.p1_warnings.append({"file": rel, "warning": "empty_parquet"})

    grain = "public_facility" if family == "geojson" else "voter_aggregate"
    check_pii = visibility == "public" or family == "cvr_canonical"
    n_pick = 15 if family in ("enr", "pdf_reports") else 4
    picked_rows = _sample_rows_from_parquet(pf, n_pick=n_pick, rng=file_rng) if num_rows > 0 else []
    sampled_dicts = [r for _, r in picked_rows]

    all_keys = sorted(keys_present | set(receipt_keys))
    keys_to_eval = all_keys if all_keys else [""]
    agg_has_col_pii = False
    agg_has_ssn = False
    agg_pii_cols: list[str] = []
    agg_ssn_cols: list[str] = []
    agg_reasons: list[str] = []
    for k_idx, eval_rk in enumerate(keys_to_eval):
        pii_res = has_individual_pii(
            col_names,
            sample_rows=(sampled_dicts + head_rows)
            if (num_rows > 0 and check_pii and k_idx == 0)
            else None,
            r2_key=eval_rk,
            source_group=source_group,
            entity_grain=grain,
            license_class="",
        )
        if pii_res["has_col_pii"]:
            agg_has_col_pii = True
            for c in pii_res["pii_columns"]:
                if c not in agg_pii_cols:
                    agg_pii_cols.append(c)
            if pii_res["reason"] not in agg_reasons:
                agg_reasons.append(pii_res["reason"])
        if pii_res["has_ssn_values"]:
            agg_has_ssn = True
            for c in pii_res["ssn_columns"]:
                if c not in agg_ssn_cols:
                    agg_ssn_cols.append(c)

    if visibility == "public" and agg_has_col_pii:
        ctx.p0_failures.append(
            {
                "gate": "pii_column_gate",
                "file": rel,
                "detail": "; ".join(agg_reasons[:3]) or "pii_column_gate",
                "cols": agg_pii_cols[:8],
            }
        )
    if check_pii and agg_has_ssn:
        for col_k in agg_ssn_cols:
            ctx.p0_failures.append({"gate": "ssn_pattern_in_values", "file": rel, "col": col_k})

    # For sharded Parquets carrying their own source_r2_key values, evaluate quarantined /
    # invalid_* raw-key leakage strictly per-part so sibling shards never cross-taint clean parts.
    part_key_set = set(keys_present) if (is_shard and keys_present) else set(all_keys)
    all_key_set = set(all_keys)
    if part_key_set:
        invalid_prefix_keys = sorted(k for k in part_key_set if _INVALID_RAW_KEY_SEG_RE.search(k))
        if invalid_prefix_keys:
            ctx.p0_failures.append(
                {
                    "gate": "invalid_raw_key_leak",
                    "file": rel,
                    "keys": invalid_prefix_keys[:10],
                }
            )
        blocked_candidates = sorted(
            rk
            for rk in part_key_set
            if (rk_base := strip_part_suffix(rk.split("::", 1)[0])) in blocked_keys
            or lookup_known_encrypted_archive_entry(rk_base) is not None
        )
        leaked_q = [
            rk
            for rk in blocked_candidates
            if not (
                (rk_base := strip_part_suffix(rk.split("::", 1)[0])) not in hard_blocked_extra_keys
                and rk not in hard_blocked_extra_keys
                and lookup_known_mirror_entry(rk_base, KNOWN_DUPLICATE_MIRROR_KEYS) is None
                and lookup_known_mirror_entry(rk_base, KNOWN_MIRROR_INNER_DUPLICATES) is None
                and lookup_known_mirror_entry(rk_base, KNOWN_OPAQUE_UUID_ENR_KEYS) is None
                and lookup_known_encrypted_archive_entry(rk_base) is None
                and (
                    _verified_s1_remap_directive(rk_base, receipt, overrides) is not None
                    or _is_verified_la_vsap_codebook_receipt(rk_base, receipt)
                )
            )
        ]
        if leaked_q:
            ctx.p0_failures.append(
                {
                    "gate": "mislabel_or_manual_quarantine_leak",
                    "file": rel,
                    "keys": leaked_q[:10],
                }
            )
        if visibility == "public":
            leaked_priv = sorted(all_key_set & restricted_keys)
            if leaked_priv:
                promoted_ok = _has_valid_promoted_enclave_sha256(receipt) and not (
                    agg_has_col_pii or agg_has_ssn
                )
                if not promoted_ok:
                    ctx.p0_failures.append(
                        {
                            "gate": "private_restricted_license_leak",
                            "file": rel,
                            "keys": leaked_priv[:10],
                        }
                    )
        for mk in sorted(all_key_set & ext_mismatch_keys)[:5]:
            ctx.slices["extension_mismatches"].append({"file": rel, "source_r2_key": mk})

    _check_derived_family(ctx)

    if num_rows > 0:
        _check_enr_family(ctx)
        _check_cvr_family(ctx)
        _check_geojson_family(ctx)

        if (
            family
            not in (
                "enr",
                "geojson",
                "pdf_reports",
                "cvr_canonical",
                "derived",
            )
            and not is_meta_index
        ):
            col_set = set(col_names)
            forbidden_tab = (
                _FORBIDDEN_CVR_BALLOT_COLS
                if visibility == "public"
                else _FORBIDDEN_PRIVATE_TABULAR_BALLOT_COLS
            )
            bad_ballot_cols = sorted(col_set & forbidden_tab)
            if "ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS):
                bad_ballot_cols.append("ballot_id")
            if bad_ballot_cols:
                ctx.p0_failures.append(
                    {
                        "gate": "tabular_ballot_level_cvr_leak",
                        "file": rel,
                        "cols": bad_ballot_cols,
                    }
                )

        _check_tabular_family(ctx)

        for idx, row_dict in picked_rows:
            ctx.samples.append({"family": family, "file": rel, "row_index": idx, "row": row_dict})

    return {
        "rel": rel,
        "family": family,
        "size_bytes": size_bytes,
        "num_rows": num_rows,
        "col_count": len(col_names),
        "schema_hash": schema_hash,
        "source_group": source_group,
        "raw_sha_digest": raw_sha_digest,
        "is_meta_index": is_meta_index,
        "is_shard": is_shard,
        "p0_failures": ctx.p0_failures,
        "p1_warnings": ctx.p1_warnings,
        "slices": ctx.slices,
        "samples": ctx.samples,
    }


def _check_cluster_fragmentation_and_dedup(
    file_results: Sequence[Mapping[str, Any]],
    *,
    p1_warnings: list[dict[str, Any]],
) -> None:
    """Rule 7: O(F) directory rollup flagging shard explosions & duplicate raw-SHA clusters."""
    by_group: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    by_raw_shape: dict[tuple[str, str, str, int, int], list[str]] = defaultdict(list)

    for res in file_results:
        if res["is_meta_index"] or res["is_shard"] or res["num_rows"] == 0:
            continue
        fam = str(res["family"])
        sg = str(res["source_group"])
        if sg:
            by_group[(fam, sg)].append(res)
        r_digest = str(res["raw_sha_digest"])
        if r_digest:
            key = (
                fam,
                r_digest,
                str(res["schema_hash"]),
                int(res["num_rows"]),
                int(res["col_count"]),
            )
            by_raw_shape[key].append(str(res["rel"]))

    for (fam, sg), items in sorted(by_group.items()):
        if len(items) >= 50:
            distinct_schemas = len({str(it["schema_hash"]) for it in items})
            if distinct_schemas < len(items):
                p1_warnings.append(
                    {
                        "gate": "cluster_schema_fragmentation",
                        "family": fam,
                        "source_group": sg,
                        "parquet_count": len(items),
                        "distinct_schemas": distinct_schemas,
                    }
                )

    for (fam, _, _, n_rows, _), rels in sorted(by_raw_shape.items()):
        if len(rels) >= 2:
            p1_warnings.append(
                {
                    "gate": "duplicate_raw_sha_cluster",
                    "family": fam,
                    "row_count": n_rows,
                    "files": sorted(rels)[:10],
                    "duplicate_count": len(rels),
                }
            )


def audit_silver_directory(
    silver_root: Path,
    *,
    schema_catalog_path: Path | None = None,
    audit_json_path: Path | None = None,
    sample_size: int = 100,
    seed: int = 42,
    visibility: AuditVisibility = "public",
    require_receipts: bool = False,
    require_documented_provenance: bool | None = None,
    workers: int = 8,
) -> dict[str, Any]:
    """Run all 8 fail-closed invariant rules + stratified blind sample in parallel."""
    if visibility not in ("public", "private"):
        raise ValueError(f"Invalid visibility {visibility!r}; expected 'public' or 'private'.")

    overrides = load_intake_overrides()
    extra_quarantine_map = load_extra_quarantine_keys(audit_json_path)
    if visibility == "public":
        blocked_keys = (
            set(KNOWN_MISLABELED_MIRROR_KEYS)
            | set(KNOWN_DUPLICATE_MIRROR_KEYS)
            | set(KNOWN_MIRROR_INNER_DUPLICATES)
            | set(KNOWN_ENCRYPTED_ARCHIVE_KEYS)
            | set(KNOWN_OPAQUE_UUID_ENR_KEYS)
            | set(KNOWN_MANUAL_REVIEW_GATES)
            | set(extra_quarantine_map.keys())
        )
        hard_blocked_extra_keys = {
            rk
            for rk, verdict in extra_quarantine_map.items()
            if verdict in _EXTRA_QUARANTINE_HARD_BLOCK_VERDICTS_PUBLIC
            or verdict not in ("MISLABELED_STATE", "MISLABELED_CYCLE")
        }
    else:
        blocked_keys = (
            set(KNOWN_MISLABELED_MIRROR_KEYS)
            | set(KNOWN_DUPLICATE_MIRROR_KEYS)
            | set(KNOWN_MIRROR_INNER_DUPLICATES)
            | set(KNOWN_ENCRYPTED_ARCHIVE_KEYS)
            | set(KNOWN_OPAQUE_UUID_ENR_KEYS)
            | {
                rk
                for rk, verdict in extra_quarantine_map.items()
                if verdict in _PRIVATE_HARD_BLOCK_VERDICTS
            }
        )
        hard_blocked_extra_keys = {
            rk for rk, verdict in extra_quarantine_map.items() if verdict == "EMPTY_OR_CORRUPT"
        }

    p0_failures: list[dict[str, Any]] = []
    p1_warnings: list[dict[str, Any]] = []
    restricted_keys: set[str] = set()
    ext_mismatch_keys: set[str] = set()

    if schema_catalog_path is not None and schema_catalog_path.is_file():
        sc_leaks = check_schema_catalog_no_leaks(schema_catalog_path)
        if sc_leaks:
            p0_failures.append(
                {
                    "gate": "schema_catalog_private_path_leak",
                    "file": schema_catalog_path.name,
                    "hits": sc_leaks[:5],
                }
            )
        sc_df = pd.read_parquet(
            schema_catalog_path,
            columns=["r2_key", "license_class", "declared_ext", "detected_format"],
        )
        restricted_keys = set(
            sc_df.loc[sc_df["license_class"] == PRIVATE_RESTRICTED_LICENSE, "r2_key"].astype(str)
        )
        for _, r in sc_df.iterrows():
            ext = str(r["declared_ext"] or "").lstrip(".")
            fmt = str(r["detected_format"] or "")
            if ext and fmt and fmt not in ("skipped", "binary", "parquet") and fmt not in ext:
                ext_mismatch_keys.add(str(r["r2_key"]))

    pq_files = sorted(silver_root.rglob("*.parquet"))

    def _run_file(pq_path: Path) -> dict[str, Any]:
        return _inspect_one_parquet(
            pq_path,
            silver_root=silver_root,
            visibility=visibility,
            require_receipts=require_receipts,
            blocked_keys=blocked_keys,
            hard_blocked_extra_keys=hard_blocked_extra_keys,
            restricted_keys=restricted_keys,
            ext_mismatch_keys=ext_mismatch_keys,
            overrides=overrides,
            seed=seed,
            require_documented_provenance=require_documented_provenance,
        )

    if len(pq_files) <= 1 or workers <= 1:
        file_results = [_run_file(p) for p in pq_files]
    else:
        max_w = max(1, min(int(workers), len(pq_files)))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            file_results = list(pool.map(_run_file, pq_files))

    family_stats: dict[str, dict[str, int]] = {}
    sample_by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    adversarial_slices: dict[str, list[dict[str, Any]]] = {
        "extension_mismatches": [],
        "high_vote_outliers": [],
        "invalid_geojson_coords": [],
        "subtotal_edge_hits": [],
    }

    for res in file_results:
        family = str(res["family"])
        fstat = family_stats.setdefault(family, {"parquets": 0, "rows": 0, "bytes": 0})
        fstat["parquets"] += 1
        fstat["bytes"] += int(res["size_bytes"])
        fstat["rows"] += int(res["num_rows"])
        p0_failures.extend(res["p0_failures"])
        p1_warnings.extend(res["p1_warnings"])
        for slice_k, slice_items in res["slices"].items():
            adversarial_slices[slice_k].extend(slice_items)
        for sample_item in res["samples"]:
            sample_by_family[family].append(sample_item)

    _check_cluster_fragmentation_and_dedup(file_results, p1_warnings=p1_warnings)

    rng = random.Random(seed)
    blind_sample: list[dict[str, Any]] = []
    fams = sorted(sample_by_family.keys())
    if fams:
        per_fam = max(sample_size // len(fams), 1)
        leftover: list[dict[str, Any]] = []
        for fam in fams:
            pool = sample_by_family[fam]
            rng.shuffle(pool)
            blind_sample.extend(pool[:per_fam])
            leftover.extend(pool[per_fam:])
        if len(blind_sample) < sample_size and leftover:
            rng.shuffle(leftover)
            blind_sample.extend(leftover[: sample_size - len(blind_sample)])

    receipt = {
        "schema_version": "eavs_silver_blind_audit.v1",
        "generated_at_utc": _utc_now(),
        "visibility": visibility,
        "seed": seed,
        "workers": workers,
        "invariant_rules": [name for name, _, _ in INVARIANT_SPECS],
        "parquets_audited": len(pq_files),
        "p0_failure_count": len(p0_failures),
        "p1_warning_count": len(p1_warnings),
        "verdict": "PASS" if len(p0_failures) == 0 else "FAIL",
        "family_stats": dict(sorted(family_stats.items())),
        "p0_failures": p0_failures,
        "p1_warnings": p1_warnings[:50],
        "p1_warning_counts_by_gate": dict(
            Counter(str(w.get("gate") or w.get("warning")) for w in p1_warnings)
        ),
        "adversarial_slices": {k: v[:20] for k, v in adversarial_slices.items()},
        "blind_sample_size": len(blind_sample),
        "blind_sample_by_family": dict(Counter(s["family"] for s in blind_sample)),
        "blind_sample": blind_sample,
    }
    assert_no_private_leaks(receipt, label="silver_blind_audit_receipt.json")
    return receipt


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--silver-root", type=Path, required=True)
    p.add_argument("--schema-catalog", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--sample-size", type=int, default=100)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--visibility", choices=("public", "private"), default="public")
    p.add_argument("--require-receipts", action="store_true")
    p.add_argument(
        "--require-documented-provenance",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Require documented provenance fields in receipts (default: enabled).",
    )
    p.add_argument("--workers", type=int, default=8)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    receipt = audit_silver_directory(
        args.silver_root,
        schema_catalog_path=args.schema_catalog,
        audit_json_path=args.audit_json,
        sample_size=args.sample_size,
        seed=args.seed,
        visibility=args.visibility,
        require_receipts=args.require_receipts,
        require_documented_provenance=args.require_documented_provenance,
        workers=args.workers,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "verdict": receipt["verdict"],
                "visibility": receipt["visibility"],
                "parquets_audited": receipt["parquets_audited"],
                "p0_failure_count": receipt["p0_failure_count"],
                "p1_warning_count": receipt["p1_warning_count"],
                "p1_warning_counts_by_gate": receipt["p1_warning_counts_by_gate"],
                "blind_sample_by_family": receipt["blind_sample_by_family"],
                "family_stats": receipt["family_stats"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if receipt["p0_failure_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
