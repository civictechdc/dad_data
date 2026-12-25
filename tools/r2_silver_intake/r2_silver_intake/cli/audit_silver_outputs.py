#!/usr/bin/env python3
"""Deterministic Phase 3 pre-pin blind audit & invariant gate for Silver Parquet releases.

Streams PyArrow row groups with strict column projection so 700M+ row releases audit
exhaustively in seconds under bounded RAM while enforcing all fail-closed gates:
1. Visibility-aware quarantine, private-license, enclave stamp, and prefix isolation gates.
2. Entity-grain PII column + SSN value + schema_catalog private-path leak gates.
3. ENR vote-type conservation (P0) + negative-vote guard (P0).
4. CVR zero-ballot-row, metadata-as-contest, binary/UTF-16 corruption, 100% undervote
   collapse (P0), numeric ID warning (P1), high-`votes=1` ratio, and mirror trust gates.
5. GeoJSON non-empty `coords_valid=False` (P0), excessive null-geometry >5%/100% (P0),
   and two-tier US/state bbox guard (P0 swap/out-of-US, P1 multi-state superset).
6. Tabular/Excel/Tar-bundle ballot-level CVR leak (incl. shifted row 0..4 Dominion
   headers), UTF-16 ``\\ufffd`` header corruption, Excel formula literal ``="…"`` (P0),
   oversized 1-row JSON blob (P0), headerless data-as-header (P0), and subtotal residuals.
7. Receipt conservation gates: ``bad_rows`` vs declarative override threshold (P0) and
   archive member conservation arithmetic consistency (P0).
8. Stratified seeded blind sample guaranteeing coverage across ALL Silver families.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import re
from typing import Any, Literal

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks, find_forbidden_tokens
from r2_silver_intake.cli.normalize_r2_silver import _PROVENANCE_COLS, _infer_state_abbr
from r2_silver_intake.cli.probe_r2_archive import load_extra_quarantine_keys
from r2_silver_intake.common import (
    ENCLAVE_CLASSIFICATION,
    assert_entity_grain_pii_clean,
    receipt_path_for,
)
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS, is_cvr_meta_column
from r2_silver_intake.intake.adapters.enr import reconcile_vote_type_totals
from r2_silver_intake.intake.adapters.geojson import validate_state_bbox
from r2_silver_intake.intake.adapters.tabular import (
    is_headerless_first_row,
    is_sequential_ordinal_header,
    subtotal_row_mask,
)
from r2_silver_intake.intake.oracle import KNOWN_MANUAL_REVIEW_GATES, KNOWN_MISLABELED_MIRROR_KEYS
from r2_silver_intake.intake.overrides import (
    IntakeOverride,
    load_intake_overrides,
    match_intake_override,
)
from r2_silver_intake.intake.registry import normalize_col_name

AuditVisibility = Literal["public", "private"]

_PRIVATE_HARD_BLOCK_VERDICTS: frozenset[str] = frozenset(
    {"MISLABELED_STATE", "MISLABELED_CYCLE", "EMPTY_OR_CORRUPT"}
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
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CTRL_OR_REPL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]")
_EXCEL_FORMULA_LITERAL_RE = re.compile(r'^=".*"$', re.DOTALL)
_NOAA_STATION_COL_RE = re.compile(r"^[a-z]{2}(?=.*\d)[a-z0-9]{9}$", re.IGNORECASE)
_KNOWN_FAMILIES: frozenset[str] = frozenset(
    {"enr", "geojson", "cvr_canonical", "tabular", "excel", "tar_bundle", "pdf_reports"}
)
_YYYYMMDD_COL_RE = re.compile(r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")
_FULL_DATE_COL_RE = re.compile(r"^(?:\d{4}[-_/]\d{2}[-_/]\d{2}|\d{1,2}[-_/]\d{1,2}[-_/]\d{4})$")
_PURE_NUM_COL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_SYNTH_COL_RE = re.compile(r"^(?:col_\d+|unnamed:\s*\d+)$", re.IGNORECASE)
_PURE_INT_ID_RE = re.compile(r"^\d+(?:\.0+)?$")
_JSON_BLOB_MIN_BYTES = 10_240
_GEOJSON_MAX_NULL_RATIO = 0.05
_CVR_MIN_TOTAL_VOTES_FOR_UV_COLLAPSE = 20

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
    if is_sequential_ordinal_header(data_cols, row1=row1):
        return False
    has_noaa_station = any(_NOAA_STATION_COL_RE.match(c.strip()) for c in data_cols)
    has_yyyymmdd = any(_YYYYMMDD_COL_RE.match(c.strip()) for c in data_cols)
    if has_noaa_station and has_yyyymmdd:
        return True
    if is_headerless_first_row(data_cols, row1=row1):
        return True
    date_cols = sum(1 for c in data_cols if _FULL_DATE_COL_RE.match(c.strip()))
    non_year_num_cols = sum(
        1 for c in data_cols if _PURE_NUM_COL_RE.match(c.strip()) and not _is_year_token(c.strip())
    )
    return date_cols >= 2 and non_year_num_cols >= 2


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


def _audit_parquet_receipt(
    *,
    rel: str,
    pq_path: Path,
    visibility: AuditVisibility,
    require_receipts: bool,
    parquet_source_keys: set[str],
    overrides: Sequence[IntakeOverride],
    p0_failures: list[dict[str, Any]],
) -> None:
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
        return

    try:
        receipt = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        p0_failures.append({"gate": "invalid_parquet_receipt", "file": rel, "detail": str(exc)})
        return
    if not isinstance(receipt, Mapping):
        p0_failures.append(
            {
                "gate": "invalid_parquet_receipt",
                "file": rel,
                "detail": "Receipt payload is not a JSON object.",
            }
        )
        return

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

    extra_meta = receipt.get("extra_meta")
    is_census_cd_pl = str(receipt.get("adapter_id") or "") == "census_cd_pl_zip" or (
        isinstance(extra_meta, Mapping) and extra_meta.get("archive_kind") == "census_cd_pl_zip"
    )
    if is_census_cd_pl:
        em = extra_meta if isinstance(extra_meta, Mapping) else {}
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


def _collect_tar_member_col0_sources(
    pf: pq.ParquetFile,
    *,
    cols_json_col: str,
    data_col_set: set[str],
) -> tuple[dict[tuple[str, str], set[str]], set[str]]:
    """Map ``(physical_col, logical_col)`` pairs to exact ``source_cols_json`` strings.

    Returns ``(col0_sources, valid_member_json)`` where ``valid_member_json`` holds every
    JSON array string that yielded a valid non-provenance string column-0 name so callers
    can apply fallback scanning only on null/empty/corrupt rows.
    """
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
) -> None:
    if not data_cols or pf.num_row_groups == 0:
        return
    str_cols = [
        name
        for name in data_cols
        if str(pf.schema_arrow.field(name).type) in ("string", "large_string", "string_view")
    ]
    if not str_cols:
        return

    # Bounded sample: up to 256 rows from row group 0 plus small slices across later row groups.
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


def audit_silver_directory(
    silver_root: Path,
    *,
    schema_catalog_path: Path | None = None,
    audit_json_path: Path | None = None,
    sample_size: int = 100,
    seed: int = 42,
    visibility: Literal["public", "private"] = "public",
    require_receipts: bool = False,
) -> dict[str, Any]:
    """Run all fail-closed invariant gates + stratified blind sample across staged Silver files."""
    if visibility not in ("public", "private"):
        raise ValueError(f"Invalid visibility {visibility!r}; expected 'public' or 'private'.")

    overrides = load_intake_overrides()
    extra_quarantine_map = load_extra_quarantine_keys(audit_json_path)
    if visibility == "public":
        blocked_keys = (
            set(KNOWN_MISLABELED_MIRROR_KEYS)
            | set(KNOWN_MANUAL_REVIEW_GATES)
            | set(extra_quarantine_map.keys())
        )
    else:
        blocked_keys = set(KNOWN_MISLABELED_MIRROR_KEYS) | {
            rk
            for rk, verdict in extra_quarantine_map.items()
            if verdict in _PRIVATE_HARD_BLOCK_VERDICTS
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
            sc_df.loc[
                sc_df["license_class"] == "private_browser_or_terms_restricted", "r2_key"
            ].astype(str)
        )
        for _, r in sc_df.iterrows():
            ext = str(r["declared_ext"] or "").lstrip(".")
            fmt = str(r["detected_format"] or "")
            if ext and fmt and fmt not in ("skipped", "binary", "parquet") and fmt not in ext:
                ext_mismatch_keys.add(str(r["r2_key"]))

    pq_files = sorted(silver_root.rglob("*.parquet"))
    family_stats: dict[str, dict[str, int]] = {}
    sample_by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    adversarial_slices: dict[str, list[dict[str, Any]]] = {
        "extension_mismatches": [],
        "high_vote_outliers": [],
        "invalid_geojson_coords": [],
        "subtotal_edge_hits": [],
    }

    rng = random.Random(seed)

    for pq_path in pq_files:
        rel = pq_path.relative_to(silver_root).as_posix()
        family = _resolve_family(rel)
        fstat = family_stats.setdefault(family, {"parquets": 0, "rows": 0, "bytes": 0})
        fstat["parquets"] += 1
        fstat["bytes"] += pq_path.stat().st_size

        pf = pq.ParquetFile(pq_path)
        num_rows = int(pf.metadata.num_rows)
        col_names = list(pf.schema_arrow.names)
        fstat["rows"] += num_rows

        # Collect source keys early so receipt override resolution and quarantine checks share them.
        src_col = next((c for c in ("source_r2_key", "_source_r2_key") if c in col_names), None)
        keys_present: set[str] = set()
        if src_col is not None and num_rows > 0:
            for batch in pf.iter_batches(columns=[src_col], batch_size=262_144):
                keys_present.update(str(x) for x in batch.column(0).unique().to_pylist() if x)

        # Receipt visibility, enclave stamp, prefix isolation, and conservation checks.
        _audit_parquet_receipt(
            rel=rel,
            pq_path=pq_path,
            visibility=visibility,
            require_receipts=require_receipts,
            parquet_source_keys=keys_present,
            overrides=overrides,
            p0_failures=p0_failures,
        )

        if num_rows == 0:
            p1_warnings.append({"file": rel, "warning": "empty_parquet"})
            continue

        grain = "public_facility" if family == "geojson" else "voter_aggregate"
        check_pii = visibility == "public" or family == "cvr_canonical"

        # Gate 2: Entity-grain PII column check (public always; private skips non-CVR tables)
        if visibility == "public":
            try:
                assert_entity_grain_pii_clean(
                    pd.DataFrame(columns=col_names),
                    entity_grain=grain,
                    context=rel,
                )
            except ValueError as exc:
                p0_failures.append({"gate": "pii_column_gate", "file": rel, "detail": str(exc)})

        # Gate 1 & 2b: Blocked quarantine keys & private_browser_or_terms_restricted keys
        if keys_present:
            leaked_q = sorted(keys_present & blocked_keys)
            if leaked_q:
                p0_failures.append(
                    {
                        "gate": "mislabel_or_manual_quarantine_leak",
                        "file": rel,
                        "keys": leaked_q[:10],
                    }
                )
            if visibility == "public":
                leaked_priv = sorted(keys_present & restricted_keys)
                if leaked_priv:
                    p0_failures.append(
                        {
                            "gate": "private_restricted_license_leak",
                            "file": rel,
                            "keys": leaked_priv[:10],
                        }
                    )
            mismatched = sorted(keys_present & ext_mismatch_keys)
            for mk in mismatched[:5]:
                adversarial_slices["extension_mismatches"].append(
                    {"file": rel, "source_r2_key": mk}
                )

        matched_file_ovs = _matching_overrides(sorted(keys_present), overrides)
        allow_null_geom = any(
            ov.format == "geojson_allow_null_geometries" for ov in matched_file_ovs
        )
        allow_json_blob = any(ov.format == "json_blob_allowlisted" for ov in matched_file_ovs)

        # Gate 3: ENR vote conservation (P0) + negative vote guard (P0)
        if family == "enr" and "votes" in col_names:
            df = pd.read_parquet(pq_path)
            neg_n = int((df["votes"] < 0).sum())
            if neg_n > 0:
                p0_failures.append({"gate": "negative_votes", "file": rel, "count": neg_n})
            if "vendor_total_votes" in df.columns:
                mismatches = reconcile_vote_type_totals(df)
                if mismatches:
                    p0_failures.append(
                        {
                            "gate": "enr_vote_conservation",
                            "file": rel,
                            "mismatch_count": len(mismatches),
                            "sample": mismatches[:3],
                        }
                    )
            top = df.nlargest(min(3, len(df)), "votes")
            for _, tr in top.iterrows():
                adversarial_slices["high_vote_outliers"].append(
                    {
                        "file": rel,
                        "vendor": str(tr.get("vendor", "")),
                        "contest": str(tr.get("contest_name", ""))[:80],
                        "choice": str(tr.get("choice_name", ""))[:80],
                        "votes": int(tr["votes"]),
                    }
                )

        # Gate 4: CVR ballot-ID, undervote collapse, numeric ID, metadata, corruption & trust
        if family == "cvr_canonical":
            bad_cols = sorted(set(col_names) & _FORBIDDEN_CVR_BALLOT_COLS)
            if bad_cols:
                p0_failures.append(
                    {"gate": "cvr_ballot_level_column_leak", "file": rel, "cols": bad_cols}
                )
            if tuple(col_names) != CVR_CANONICAL_COLUMNS:
                p0_failures.append({"gate": "cvr_schema_mismatch", "file": rel, "cols": col_names})
            req_cvr = [
                c
                for c in (
                    "votes",
                    "is_undervote",
                    "is_overvote",
                    "source_trust",
                    "reconciled_vs_official",
                    "contest_name",
                    "selection_name",
                    "jurisdiction_name",
                    "source_r2_key",
                )
                if c in col_names
            ]
            if req_cvr:
                neg_votes = 0
                bad_trust_rows = 0
                ones_rows = 0
                corrupt_rows = 0
                numeric_id_rows = 0
                meta_contests: set[str] = set()
                cross_state_hits: list[dict[str, str]] = []
                seen_state_pairs: set[tuple[str, str]] = set()
                uv_totals_by_key: dict[str, list[int]] = defaultdict(lambda: [0, 0])
                bin_totals_by_key: dict[str, list[int]] = defaultdict(lambda: [0, 0])
                for batch in pf.iter_batches(columns=req_cvr, batch_size=262_144):
                    bdf = batch.to_pandas()
                    if "votes" in bdf.columns:
                        neg_votes += int((bdf["votes"] < 0).sum())
                        ones_rows += int((bdf["votes"] == 1).sum())
                    if {"votes", "is_undervote"}.issubset(bdf.columns):
                        votes_ser = (
                            pd.to_numeric(bdf["votes"], errors="coerce").fillna(0).astype("int64")
                        )
                        is_uv_flag = bdf["is_undervote"].fillna(False).astype(bool)
                        is_ov_flag = (
                            bdf["is_overvote"].fillna(False).astype(bool)
                            if "is_overvote" in bdf.columns
                            else pd.Series(False, index=bdf.index)
                        )
                        is_uv = is_uv_flag
                        if "selection_name" in bdf.columns:
                            sel_up = (
                                bdf["selection_name"].fillna("").astype(str).str.strip().str.upper()
                            )
                            is_uv = is_uv | sel_up.eq("UNDERVOTE")
                        rk_ser = (
                            bdf["source_r2_key"].fillna("").astype(str)
                            if "source_r2_key" in bdf.columns
                            else pd.Series([rel] * len(bdf), index=bdf.index)
                        )
                        grp_df = pd.DataFrame(
                            {
                                "rk": rk_ser,
                                "tot": votes_ser,
                                "non_uv": votes_ser.where(~is_uv, 0),
                            }
                        )
                        for rk_key, row_agg in (
                            grp_df.groupby("rk", dropna=False)[["tot", "non_uv"]].sum().iterrows()
                        ):
                            entry = uv_totals_by_key[str(rk_key or rel)]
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
                                b_entry = bin_totals_by_key[str(rk_key or rel)]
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
                            if j_up not in _US_STATE_TERR_ABBRS:
                                continue
                            dir_states = [
                                seg.upper()
                                for seg in rk_s.split("/")[:-1]
                                if len(seg) == 2 and seg.upper() in _US_STATE_TERR_ABBRS
                            ]
                            if dir_states and dir_states[-1] != j_up:
                                cross_state_hits.append(
                                    {
                                        "jurisdiction_name": j_up,
                                        "expected_dir_state": dir_states[-1],
                                        "source_r2_key": rk_s,
                                    }
                                )
                    c_num_mask: pd.Series | None = None
                    if "contest_name" in bdf.columns:
                        c_str = bdf["contest_name"].fillna("").astype(str).str.strip()
                        c_uniq = c_str[c_str != ""].unique()
                        for cn in c_uniq:
                            if is_cvr_meta_column(cn):
                                meta_contests.add(cn)
                            if _CTRL_OR_REPL_RE.search(cn):
                                corrupt_rows += 1
                        c_num_mask = c_str.str.match(_PURE_INT_ID_RE)
                    if "selection_name" in bdf.columns:
                        s_str = bdf["selection_name"].fillna("").astype(str).str.strip()
                        corrupt_rows += int(s_str.str.contains(_CTRL_OR_REPL_RE, regex=True).sum())
                        s_num_mask = s_str.str.match(_PURE_INT_ID_RE)
                        c_num_mask = s_num_mask if c_num_mask is None else (c_num_mask | s_num_mask)
                    if c_num_mask is not None:
                        numeric_id_rows += int(c_num_mask.sum())
                if neg_votes > 0:
                    p0_failures.append(
                        {"gate": "cvr_negative_votes", "file": rel, "count": neg_votes}
                    )
                for rk_key, (tot_v, non_uv_v) in sorted(uv_totals_by_key.items()):
                    if tot_v >= _CVR_MIN_TOTAL_VOTES_FOR_UV_COLLAPSE and non_uv_v == 0:
                        p0_failures.append(
                            {
                                "gate": "cvr_all_undervote_collapse",
                                "file": rel,
                                "source_r2_key": rk_key,
                                "total_votes": tot_v,
                            }
                        )
                for rk_key, (non_uv_ov_v, bin_v) in sorted(bin_totals_by_key.items()):
                    if non_uv_ov_v >= 50 and bin_v >= max(50, int(non_uv_ov_v * 0.01)):
                        p0_failures.append(
                            {
                                "gate": "cvr_binary_selection_collapse",
                                "file": rel,
                                "source_r2_key": rk_key,
                                "total_votes": non_uv_ov_v,
                                "binary_selection_votes": bin_v,
                            }
                        )
                if bad_trust_rows > 0:
                    p0_failures.append(
                        {
                            "gate": "cvr_mirror_marked_reconciled",
                            "file": rel,
                            "rows": bad_trust_rows,
                        }
                    )
                if meta_contests:
                    p0_failures.append(
                        {
                            "gate": "cvr_meta_contest_leak",
                            "file": rel,
                            "contests": sorted(meta_contests)[:10],
                        }
                    )
                if corrupt_rows > 0:
                    p0_failures.append(
                        {
                            "gate": "cvr_binary_or_utf_corruption",
                            "file": rel,
                            "corrupt_hits": corrupt_rows,
                        }
                    )
                if cross_state_hits:
                    p0_failures.append(
                        {
                            "gate": "cvr_cross_state_misattribution",
                            "file": rel,
                            "mismatches": cross_state_hits[:5],
                        }
                    )
                if num_rows > 0 and (numeric_id_rows / num_rows) > 0.50:
                    p1_warnings.append(
                        {
                            "gate": "cvr_numeric_id_names",
                            "file": rel,
                            "numeric_rows": numeric_id_rows,
                            "total_rows": num_rows,
                            "ratio": round(numeric_id_rows / num_rows, 4),
                        }
                    )
                if num_rows >= 5000 and (ones_rows / num_rows) > 0.35:
                    p1_warnings.append(
                        {
                            "gate": "cvr_high_votes_eq_1_ratio",
                            "file": rel,
                            "ones_rows": ones_rows,
                            "total_rows": num_rows,
                            "ratio": round(ones_rows / num_rows, 4),
                        }
                    )

        # Gate 5: GeoJSON invalid coords (P0), excessive null geometry (P0), 2-tier bbox guard
        if family == "geojson" and "coords_valid" in col_names:
            proj_cols = [
                c for c in ("coords_valid", "lon_min", "lat_min", "geometry_type") if c in col_names
            ]
            has_geom_cols = any(c in col_names for c in ("lon_min", "lat_min", "geometry_type"))
            invalid_nonempty_n = 0
            null_geom_n = 0
            for batch in pf.iter_batches(columns=proj_cols, batch_size=262_144):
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
                p0_failures.append(
                    {
                        "gate": "geojson_invalid_coords",
                        "file": rel,
                        "invalid_rows": invalid_nonempty_n,
                        "total_rows": num_rows,
                    }
                )
                adversarial_slices["invalid_geojson_coords"].append(
                    {"file": rel, "invalid_rows": invalid_nonempty_n, "total_rows": num_rows}
                )
            if (
                not allow_null_geom
                and null_geom_n > 0
                and (null_geom_n / num_rows) > _GEOJSON_MAX_NULL_RATIO
            ):
                p0_failures.append(
                    {
                        "gate": "geojson_excessive_null_geometries",
                        "file": rel,
                        "null_geometry_rows": null_geom_n,
                        "total_rows": num_rows,
                        "ratio": round(null_geom_n / num_rows, 4),
                    }
                )
            elif null_geom_n > 0:
                adversarial_slices["invalid_geojson_coords"].append(
                    {
                        "file": rel,
                        "null_geometry_rows": null_geom_n,
                        "total_rows": num_rows,
                    }
                )

        if family == "geojson" and {
            "lon_min",
            "lat_min",
            "lon_max",
            "lat_max",
            "geometry_type",
        }.issubset(col_names):
            bbox_src_col = next(
                (c for c in ("source_r2_key", "_source_r2_key") if c in col_names), None
            )
            bbox_cols = ["lon_min", "lat_min", "lon_max", "lat_max", "geometry_type"]
            if bbox_src_col is not None:
                bbox_cols.append(bbox_src_col)
            bbox_df = pd.read_parquet(pq_path, columns=bbox_cols)
            if bbox_src_col is not None:
                for rk_val, sub_df in bbox_df.groupby(bbox_src_col, dropna=False):
                    rk_s = "" if pd.isna(rk_val) else str(rk_val)
                    inferred_state = _infer_state_abbr(rk_s)
                    bb_res = validate_state_bbox(sub_df, state_abbr=inferred_state)
                    if not bb_res["valid"]:
                        p0_failures.append(
                            {
                                "gate": "geojson_wrong_state_swap",
                                "file": rel,
                                "source_r2_key": rk_s,
                                "state_abbr": bb_res["state_abbr"],
                                "reason": bb_res["reason"],
                                "in_state_rows": bb_res["in_state_rows"],
                                "in_us_ratio": bb_res["in_us_ratio"],
                            }
                        )
                    elif bb_res.get("multi_state_superset"):
                        p1_warnings.append(
                            {
                                "gate": "geojson_multi_state_superset",
                                "file": rel,
                                "source_r2_key": rk_s,
                                "state_abbr": bb_res["state_abbr"],
                                "warning": bb_res["warning"],
                                "distinct_states_hit": bb_res["distinct_states_hit"],
                            }
                        )
                    if bb_res["valid"] and bb_res.get("out_of_us_rows", 0) > 0:
                        p1_warnings.append(
                            {
                                "gate": "geojson_sparse_out_of_us_coords",
                                "file": rel,
                                "source_r2_key": rk_s,
                                "out_of_us_rows": bb_res["out_of_us_rows"],
                                "checked_rows": bb_res["checked_rows"],
                                "sample_out_of_us": bb_res["sample_out_of_us"],
                            }
                        )
            else:
                bb_res = validate_state_bbox(bbox_df, state_abbr="")
                if not bb_res["valid"]:
                    p0_failures.append(
                        {
                            "gate": "geojson_wrong_state_swap",
                            "file": rel,
                            "source_r2_key": "",
                            "state_abbr": bb_res["state_abbr"],
                            "reason": bb_res["reason"],
                            "in_state_rows": bb_res["in_state_rows"],
                            "in_us_ratio": bb_res["in_us_ratio"],
                        }
                    )
                elif bb_res.get("out_of_us_rows", 0) > 0:
                    p1_warnings.append(
                        {
                            "gate": "geojson_sparse_out_of_us_coords",
                            "file": rel,
                            "source_r2_key": "",
                            "out_of_us_rows": bb_res["out_of_us_rows"],
                            "checked_rows": bb_res["checked_rows"],
                            "sample_out_of_us": bb_res["sample_out_of_us"],
                        }
                    )

        # Gate 3b: Ballot-ID leak across non-ENR/GeoJSON/PDF/CVR-canonical tables
        if family not in (
            "enr",
            "geojson",
            "pdf_reports",
            "cvr_canonical",
        ) and not pq_path.name.startswith("_"):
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
                p0_failures.append(
                    {
                        "gate": "tabular_ballot_level_cvr_leak",
                        "file": rel,
                        "cols": bad_ballot_cols,
                    }
                )

        # Gate 3c: Tabular UTF-16 header, formula literals, JSON blobs, shifted CVR & headerless
        if family in ("tabular", "excel", "tar_bundle", "root") and not pq_path.name.startswith(
            "_"
        ):
            bad_utf_cols = [c for c in col_names if "\ufffd" in c or "\x00" in c]
            if bad_utf_cols:
                p0_failures.append(
                    {
                        "gate": "tabular_utf16_header_corruption",
                        "file": rel,
                        "cols": bad_utf_cols[:5],
                    }
                )

            data_cols = [
                c for c in col_names if not c.startswith("_source_") and c not in _PROVENANCE_COLS
            ]
            # Inspect rows 0..4 first so row1 feeds headerless detection and shifted CVR scan.
            head_tbl = pf.read_row_group(0).slice(0, min(5, num_rows))
            head_rows = head_tbl.to_pylist()
            row0 = head_rows[0] if head_rows else {}
            row1 = [row0.get(c) for c in data_cols] if head_rows else None
            if _is_headerless_data_as_header(data_cols, row1=row1):
                p0_failures.append(
                    {
                        "gate": "tabular_headerless_data_as_header",
                        "file": rel,
                        "cols": data_cols[:8],
                    }
                )

            for hrow in head_rows:
                cells = " ".join(str(v or "").strip().lower() for v in list(hrow.values())[:14])
                if sum(1 for tok in _SHIFTED_CVR_TOKENS if tok in cells) >= 2:
                    p0_failures.append({"gate": "tabular_shifted_cvr_header_leak", "file": rel})
                    break

            _check_tabular_formula_literals(
                pf, data_cols=data_cols, rel=rel, p0_failures=p0_failures
            )

            if num_rows == 1 and not allow_json_blob:
                for col_k in data_cols:
                    val = row0.get(col_k)
                    if isinstance(val, str):
                        nbytes = len(val.encode("utf-8"))
                        if nbytes > _JSON_BLOB_MIN_BYTES and val.lstrip().startswith(("{", "[")):
                            p0_failures.append(
                                {
                                    "gate": "tabular_oversized_json_blob_row",
                                    "file": rel,
                                    "col": col_k,
                                    "cell_bytes": nbytes,
                                }
                            )

            if data_cols:
                first_col = data_cols[0]
                cols_json_col = next(
                    (c for c in ("source_cols_json", "_source_cols_json") if c in col_names),
                    None,
                )
                member_col0: dict[tuple[str, str], set[str]] = {}
                valid_member_json: set[str] = set()
                if cols_json_col is not None:
                    member_col0, valid_member_json = _collect_tar_member_col0_sources(
                        pf,
                        cols_json_col=cols_json_col,
                        data_col_set=set(data_cols),
                    )

                sub_hit_counts: dict[str, int] = {}
                if cols_json_col is not None and member_col0:
                    targets_by_col: dict[str, list[tuple[str, set[str]]]] = defaultdict(list)
                    for (phys_col, logical_col), srcs in sorted(member_col0.items()):
                        targets_by_col[phys_col].append((logical_col, srcs))
                    check_cols = sorted(set(targets_by_col) | {first_col})
                    for chunk_start in range(0, len(check_cols), 64):
                        chunk_cols = check_cols[chunk_start : chunk_start + 64]
                        for batch in pf.iter_batches(
                            columns=[cols_json_col, *chunk_cols],
                            batch_size=262_144,
                        ):
                            src_series = batch.column(0).to_pandas().fillna("").astype(str)
                            fallback_mask = (
                                ~src_series.isin(valid_member_json)
                                if first_col in chunk_cols
                                else None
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
                                    hit_mask = subtotal_row_mask(
                                        col_series.loc[row_mask], logical_col
                                    )
                                    col_mask_total.loc[row_mask] = (
                                        col_mask_total.loc[row_mask] | hit_mask
                                    )
                                if (
                                    not col_targets
                                    and phys_col == first_col
                                    and fallback_mask is not None
                                    and bool(fallback_mask.any())
                                ):
                                    hit_mask = subtotal_row_mask(
                                        col_series.loc[fallback_mask], first_col
                                    )
                                    col_mask_total.loc[fallback_mask] = (
                                        col_mask_total.loc[fallback_mask] | hit_mask
                                    )
                                hits = int(col_mask_total.sum())
                                if hits > 0:
                                    sub_hit_counts[phys_col] = (
                                        sub_hit_counts.get(phys_col, 0) + hits
                                    )
                else:
                    first_hits = 0
                    for batch in pf.iter_batches(columns=[first_col], batch_size=262_144):
                        series = batch.column(0).to_pandas()
                        first_hits += int(subtotal_row_mask(series, first_col).sum())
                    if first_hits > 0:
                        sub_hit_counts[first_col] = first_hits

                for sub_col, sub_hits in sub_hit_counts.items():
                    p1_warnings.append(
                        {
                            "gate": "tabular_subtotal_residual",
                            "file": rel,
                            "col": sub_col,
                            "rows": sub_hits,
                        }
                    )
                    adversarial_slices["subtotal_edge_hits"].append(
                        {"file": rel, "col": sub_col, "subtotal_rows": sub_hits}
                    )

        # Gate 2c: Spot-check sampled rows across row groups + collect stratified sample pool
        n_pick = 15 if family in ("enr", "pdf_reports") else 4
        for idx, row_dict in _sample_rows_from_parquet(pf, n_pick=n_pick, rng=rng):
            if check_pii:
                for col_k, val_s in row_dict.items():
                    if _SSN_RE.search(val_s):
                        p0_failures.append(
                            {"gate": "ssn_pattern_in_values", "file": rel, "col": col_k}
                        )
            sample_by_family[family].append(
                {"family": family, "file": rel, "row_index": idx, "row": row_dict}
            )

    # Build stratified blind sample guaranteeing representation across ALL families!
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
