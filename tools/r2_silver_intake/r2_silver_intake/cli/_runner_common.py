"""Shared CLI helpers for Wave 2 R2 Silver normalizers (replay, DuckDB, spatial, v2 receipts)."""

from __future__ import annotations

import argparse
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import ExitStack
import csv
from dataclasses import dataclass
from datetime import UTC, datetime
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any
import warnings

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.common import (
    ENCLAVE_CLASSIFICATION,
    RECEIPT_VERSION_V2,
    ReceiptVisibility,
    assert_entity_grain_pii_clean,
    receipt_path_for,
    verify_parquet_receipt,
)
from r2_silver_intake.intake.adapters.archive_unpacker import (
    MAX_ZIP_GZ_UNCOMPRESSED_BYTES,
    _decompress_member_bytes,
    _extract_source_crs_from_meta,
    census_segment_column_names,
    open_zip_or_zip_gz,
    read_zip_member_head_bytes,
    stream_census_cd_pl_zip_duckdb,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    is_dominion_4row_header_lines,
    sniff_cvr_vendor_and_delimiter,
)
from r2_silver_intake.intake.adapters.tabular import (
    _RLA_BALLOT_SERIAL_COLS,
    _is_pure_number_cell,
    _is_year_header_token,
    drop_empty_placeholder_columns,
    is_headerless_first_row,
    is_rla_audit_report,
    read_csv_text_strict,
    strip_all_blank_csv_rows_and_banner,
    strip_leading_hash_header,
    unwrap_dataframe_formula_literals,
)
from r2_silver_intake.intake.overrides import (
    IntakeOverride,
    load_intake_overrides,
    match_intake_override,
)
from r2_silver_intake.intake.pii_policy import (
    detect_pii_columns,
    normalize_policy_col_name,
)
from r2_silver_intake.intake.schema_probe import probe_csv_dialect_and_header
from r2_silver_intake.intake.writers import (
    assert_public_excluded_inputs_clean,
    sanitize_excluded_input_reasons,
    sanitize_excluded_input_sha256,
    stamp_parquet_receipt,
)
from r2_silver_intake.io_utils import (
    apply_default_file_mode,
    bounded_duckdb_pragmas,
    decode_text_bytes,
    open_bounded_duckdb,
    write_text_atomic,
)

PARSER_VERSION: str = "2.0.0"
PUBLIC_SILVER_PREFIX: str = "silver/v1"
PRIVATE_SILVER_PREFIX: str = "silver_private/v1"
ARCHIVE_COMPLETION_MANIFEST_VERSION: str = "archive_completion_manifest.v1"
DUCKDB_MAX_LINE_SIZE: int = 10_485_760

_ARLO_SECTION_RE = re.compile(r"^\s*#{4,}\s*")
_GIS_FEATURE_ID_CANDS: tuple[str, ...] = (
    "id",
    "feature_id",
    "fid",
    "geoid",
    "geoid20",
    "objectid",
)
_FORBIDDEN_TABULAR_CVR_COLS: frozenset[str] = frozenset(
    {
        "cast_vote_record",
        "cast_vote_record_id",
        "ballot_serial",
        "ballot_sequence",
        "cvr_number",
        "cvrnumber",
        "cvr_id",
        "tabulator_cvr",
        "tabulator_num",
        "tabulatornum",
        "imprinted_id",
        "imprintedid",
        "unique_voting_identifier",
        "voting_session_identifier",
        "ballot_internal_uuid",
        "original_ballot_exception",
        "remaining_ballot_exception",
        "record_id_ballot",
    }
)
_BALLOT_ID_COOCCUR_COLS: frozenset[str] = frozenset(
    {
        "contest",
        "contest_name",
        "choice",
        "candidate",
        "selection",
        "ballot_style",
        "precinct",
        "counting_group",
        "tabulator",
        "tabulator_num",
        "batch_id",
    }
)

_CACHED_OVERRIDES: tuple[IntakeOverride, ...] | None = None
_CACHED_OVERRIDES_MTIME: float | None = None


def adapter_parser_version(adapter_id: str, base_version: str = PARSER_VERSION) -> str:
    """Compose a deterministic parser version string for receipts and ``--only-stale``."""
    return f"{adapter_id}@{base_version}" if adapter_id else base_version


def add_selective_replay_args(parser: argparse.ArgumentParser) -> None:
    """Add uniform ``--r2-keys-file``, ``--clusters``, and ``--only-stale`` CLI flags."""
    parser.add_argument(
        "--r2-keys-file",
        type=Path,
        default=None,
        help="Strict allowlist file of r2_keys (newline text with # comments, or JSON).",
    )
    parser.add_argument(
        "--clusters",
        default="",
        help="Comma-separated allowlist of cluster/group identifiers or slugs.",
    )
    parser.add_argument(
        "--only-stale",
        action="store_true",
        help=(
            "Skip outputs whose silver_receipt.v2 matches (raw_sha256, parser_version, visibility)."
        ),
    )


def load_r2_keys_file(path: Path | None) -> frozenset[str] | None:
    """Load an ``r2_key`` allowlist from newline-delimited text or JSON."""
    if path is None:
        return None
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"--r2-keys-file not found: {target}")
    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        return frozenset()
    if raw[0] in ("[", "{"):
        payload = json.loads(raw)
        keys: list[str] = []
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, str) and item.strip():
                    keys.append(item.strip())
                elif isinstance(item, Mapping) and str(item.get("r2_key") or "").strip():
                    keys.append(str(item["r2_key"]).strip())
        elif isinstance(payload, Mapping):
            raw_list = payload.get("r2_keys")
            if raw_list is None:
                raw_list = payload.get("keys")
            if not isinstance(raw_list, list):
                raise ValueError(
                    f"JSON --r2-keys-file {target} dict must contain 'r2_keys' or 'keys' list."
                )
            for item in raw_list:
                if isinstance(item, str) and item.strip():
                    keys.append(item.strip())
                elif isinstance(item, Mapping) and str(item.get("r2_key") or "").strip():
                    keys.append(str(item["r2_key"]).strip())
        else:
            raise ValueError(f"Unsupported JSON shape in --r2-keys-file {target}")
        return frozenset(keys)

    lines: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(stripped)
    return frozenset(lines)


def parse_clusters_arg(raw: str | Sequence[str] | None) -> tuple[str, ...]:
    """Parse comma-separated ``--clusters`` identifiers into lowercased tokens."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        items = raw.split(",")
    else:
        items = [str(x) for x in raw]
    return tuple(dict.fromkeys(tok.strip().lower() for tok in items if tok.strip()))


def matches_selective_filters(
    *,
    r2_keys: str | Sequence[str],
    source_group: str = "",
    header_sig: str = "",
    slug: str = "",
    allowed_r2_keys: frozenset[str] | None = None,
    allowed_clusters: Sequence[str] = (),
) -> bool:
    """Return True iff target matches ``--r2-keys-file`` and ``--clusters`` (intersection)."""
    if allowed_r2_keys is not None:
        key_list = [r2_keys] if isinstance(r2_keys, str) else list(r2_keys)
        if not any(str(k) in allowed_r2_keys for k in key_list):
            return False
    if allowed_clusters:
        candidates = [
            source_group.strip().lower(),
            slug.strip().lower(),
        ]
        if source_group and header_sig:
            candidates.append(f"{source_group}__{header_sig}".strip().lower())
        non_empty = [c for c in candidates if c]
        matched = False
        for token in allowed_clusters:
            tok = token.strip().lower()
            if not tok:
                continue
            if any(tok == c or tok in c for c in non_empty):
                matched = True
                break
        if not matched:
            return False
    return True


# Verified canonical headers for headerless FL DOS precinct TSVs (19 cols, 2012-2026) and
# NYC BOE EDLevel key-value CSVs (22 cols: 11 repeated header labels + 11 corresponding values).
FL_DOS_PRECINCT_19_HEADERS: tuple[str, ...] = (
    "county_code",
    "county_name",
    "election_number",
    "election_date",
    "election_name",
    "precinct_id",
    "precinct_name",
    "registered_voters_total",
    "registered_voters_rep",
    "registered_voters_dem",
    "registered_voters_other",
    "contest_name",
    "district_label",
    "contest_code",
    "choice_label",
    "party_code",
    "candidate_reg_num",
    "doe_can_id",
    "votes",
)
NYC_EDLEVEL_22_HEADERS: tuple[str, ...] = (
    "label_ad",
    "label_ed",
    "label_county",
    "label_edad_status",
    "label_event",
    "label_party_independent_body",
    "label_office_position_title",
    "label_district_key",
    "label_vote_for",
    "label_unit_name",
    "label_tally",
    "ad",
    "ed",
    "county",
    "edad_status",
    "event",
    "party_independent_body",
    "office_position_title",
    "district_key",
    "vote_for",
    "unit_name",
    "tally",
)
_PROVENANCE_NULL_EXCLUDE_COLS: frozenset[str] = frozenset(
    {
        "source_r2_key",
        "source_sha256",
        "source_member",
        "source_bundle_key",
        "source_sheet",
        "source_group",
        "source_trust",
        "source_cols_json",
        "source_url",
    }
)


def resolve_canonical_header_override(
    r2_key: str,
    *,
    col_count: int = 0,
) -> tuple[str, ...] | None:
    """Return verified canonical headers for known headerless FL DOS / NYC EDLevel files."""
    low = (r2_key or "").lower()
    if (
        "st_fl_precinct_results_zips" in low
        or "fl_precinct_results_" in low
        or ("pctresults" in low and "/fl" in low)
    ) and col_count in (0, len(FL_DOS_PRECINCT_19_HEADERS)):
        return FL_DOS_PRECINCT_19_HEADERS
    if ("nyc_edlevel" in low or ("edlevel" in low and "nyc" in low)) and col_count in (
        0,
        len(NYC_EDLEVEL_22_HEADERS),
    ):
        return NYC_EDLEVEL_22_HEADERS
    return None


def assert_r2_keys_group_closure(
    allowed_r2_keys: frozenset[str] | None,
    *,
    part_groups: Mapping[str, Sequence[str]] | None = None,
    cluster_groups: Mapping[str, Sequence[str]] | None = None,
) -> None:
    """Fail closed when ``--r2-keys-file`` selects only part of a ``.partNNN`` or cluster group."""
    if not allowed_r2_keys:
        return
    if part_groups:
        for base_key, part_keys in sorted(part_groups.items()):
            uniq_parts = tuple(dict.fromkeys(str(k) for k in part_keys if str(k)))
            if not uniq_parts or base_key in allowed_r2_keys:
                continue
            hits = [k for k in uniq_parts if k in allowed_r2_keys]
            if 0 < len(hits) < len(uniq_parts):
                missing = sorted(set(uniq_parts) - set(hits))
                raise ValueError(
                    f"r2_keys_file_incomplete_part_group:{base_key}:"
                    f"selected={len(hits)}/{len(uniq_parts)}:missing={missing[:5]}"
                )
    if cluster_groups:
        for cluster_id, member_keys in sorted(cluster_groups.items()):
            uniq_members = tuple(dict.fromkeys(str(k) for k in member_keys if str(k)))
            if len(uniq_members) <= 1:
                continue
            hits = [k for k in uniq_members if k in allowed_r2_keys]
            if 0 < len(hits) < len(uniq_members):
                missing = sorted(set(uniq_members) - set(hits))
                raise ValueError(
                    f"r2_keys_file_incomplete_cluster_group:{cluster_id}:"
                    f"selected={len(hits)}/{len(uniq_members)}:missing={missing[:5]}"
                )


def resolve_override(
    r2_key: str,
    *,
    overrides: Sequence[IntakeOverride] | None = None,
) -> IntakeOverride | None:
    """Resolve the best matching declarative ``IntakeOverride`` for ``r2_key``."""
    global _CACHED_OVERRIDES, _CACHED_OVERRIDES_MTIME
    if not r2_key:
        return None
    if overrides is not None:
        return match_intake_override(r2_key, overrides)

    from r2_silver_intake.intake.overrides import DEFAULT_OVERRIDES_PATH

    cur_mtime: float | None = None
    if DEFAULT_OVERRIDES_PATH.is_file():
        cur_mtime = DEFAULT_OVERRIDES_PATH.stat().st_mtime
    if _CACHED_OVERRIDES is None or _CACHED_OVERRIDES_MTIME != cur_mtime:
        _CACHED_OVERRIDES = load_intake_overrides()
        _CACHED_OVERRIDES_MTIME = cur_mtime
    return match_intake_override(r2_key, _CACHED_OVERRIDES)


def _normalize_sha_mapping(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, Mapping):
        return None
    return {str(k): str(v).strip().lower() for k, v in raw.items()}


def _is_census_cd_pl_receipt(receipt: Mapping[str, Any]) -> bool:
    em = receipt.get("extra_meta")
    return str(receipt.get("adapter_id") or "") == "census_cd_pl_zip" or (
        isinstance(em, Mapping)
        and (
            em.get("archive_kind") == "census_cd_pl_zip"
            or em.get("extractor") == "stream_census_cd_pl_zip_duckdb"
        )
    )


def are_archive_receipts_complete(receipts: Sequence[Mapping[str, Any]]) -> bool:
    """Return False if verified receipts indicate an incomplete Census/multi-member archive."""
    if not receipts:
        return False
    for rec in receipts:
        em = rec.get("extra_meta") if isinstance(rec.get("extra_meta"), Mapping) else {}
        cons = rec.get("conservation") if isinstance(rec.get("conservation"), Mapping) else {}
        if em.get("member_conservation_ok") is False:
            return False
        if _is_census_cd_pl_receipt(rec):
            skipped = cons.get("archive_members_skipped")
            if skipped is None:
                skipped = em.get("archive_members_skipped")
            if isinstance(skipped, int) and not isinstance(skipped, bool) and skipped > 0:
                return False
            total = cons.get("archive_members_total")
            if total is None:
                total = em.get("archive_members_total")
            if (
                isinstance(total, int)
                and not isinstance(total, bool)
                and total > 0
                and len(receipts) < total
            ):
                return False
    return True


def _raw_and_excluded_shas_match(
    actual_raw: Any,
    actual_excluded_raw: Any,
    *,
    expected_raw_shas: Mapping[str, str] | str,
    expected_excluded_sha256: Mapping[str, str] | None,
) -> bool:
    """Fail-closed SHA parity check across ingested ``raw_sha256`` and ``excluded_input_sha256``."""
    if actual_excluded_raw is None:
        act_excl: dict[str, str] = {}
    else:
        norm_act_excl = _normalize_sha_mapping(actual_excluded_raw)
        if norm_act_excl is None or any(not k or not v for k, v in norm_act_excl.items()):
            return False
        act_excl = norm_act_excl

    if expected_excluded_sha256 is not None:
        exp_excl = _normalize_sha_mapping(expected_excluded_sha256)
        if exp_excl is None or any(not k or not v for k, v in exp_excl.items()):
            return False
        if act_excl != exp_excl:
            return False

    if isinstance(expected_raw_shas, Mapping):
        exp_map = _normalize_sha_mapping(expected_raw_shas)
        act_map = _normalize_sha_mapping(actual_raw)
        if not exp_map or act_map is None:
            return False
        if any(not k or not v for k, v in exp_map.items()):
            return False
        if any(not k or not v for k, v in act_map.items()):
            return False
        # Fail closed when ingested and excluded SHA maps overlap on any key (blocks masking).
        if set(act_map) & set(act_excl):
            return False
        if expected_excluded_sha256 is None and not act_map:
            return False
        combined_act = act_map | act_excl
        if expected_excluded_sha256 is not None:
            return act_map == exp_map or combined_act == exp_map
        return combined_act == exp_map

    exp_str = str(expected_raw_shas or "").strip().lower()
    if not exp_str:
        return False
    if expected_excluded_sha256 is None and act_excl:
        return False
    if isinstance(actual_raw, str):
        return actual_raw.strip().lower() == exp_str
    return False


def is_output_fresh(
    parquet_path: Path,
    *,
    expected_raw_shas: Mapping[str, str] | str,
    parser_version: str,
    visibility: ReceiptVisibility,
    expected_excluded_sha256: Mapping[str, str] | None = None,
) -> bool:
    """Strict staleness check on raw/excluded SHA-256, parser_version, and visibility."""
    target = Path(parquet_path)
    if not target.is_file() or not receipt_path_for(target).is_file():
        return False
    try:
        receipt = verify_parquet_receipt(target)
    except Exception:
        return False

    if receipt.get("receipt_version") != RECEIPT_VERSION_V2:
        return False
    if receipt.get("visibility") != visibility:
        return False
    if str(receipt.get("parser_version") or "") != str(parser_version):
        return False
    if visibility == "private":
        if receipt.get("enclave_classification") != ENCLAVE_CLASSIFICATION:
            return False
    em = receipt.get("extra_meta")
    if isinstance(em, Mapping) and em.get("member_conservation_ok") is False:
        return False
    if _is_census_cd_pl_receipt(receipt):
        cons = (
            receipt.get("conservation") if isinstance(receipt.get("conservation"), Mapping) else {}
        )
        skipped = cons.get("archive_members_skipped")
        if skipped is None and isinstance(em, Mapping):
            skipped = em.get("archive_members_skipped")
        if isinstance(skipped, int) and not isinstance(skipped, bool) and skipped > 0:
            return False

    actual_raw = receipt.get("raw_input_sha256")
    if actual_raw is None:
        actual_raw = receipt.get("raw_sha256")
    return _raw_and_excluded_shas_match(
        actual_raw,
        receipt.get("excluded_input_sha256"),
        expected_raw_shas=expected_raw_shas,
        expected_excluded_sha256=expected_excluded_sha256,
    )


def archive_completion_manifest_path(out_dir: Path, slug: str) -> Path:
    """Return canonical path for an atomic per-archive completion manifest."""
    clean_slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(slug).strip()).strip("._") or "archive"
    return Path(out_dir) / "_completion_manifests" / f"{clean_slug}.complete.json"


def _resolve_manifest_artifact_path(
    silver_v1_root: Path,
    art: Mapping[str, Any],
    *,
    visibility: ReceiptVisibility = "public",
) -> tuple[str, str, Path] | None:
    """Resolve an artifact entry safely within ``silver_v1_root`` matching ``visibility``."""
    expected_prefix = (
        f"{PRIVATE_SILVER_PREFIX}/" if visibility == "private" else f"{PUBLIC_SILVER_PREFIX}/"
    )
    silver_key = str(art.get("silver_r2_key") or "").strip()
    rel_path = str(art.get("relative_path") or "").strip()
    if silver_key:
        if not silver_key.startswith(expected_prefix) or "\\" in silver_key:
            return None
        key_rel = silver_key[len(expected_prefix) :]
        if not key_rel or key_rel.startswith("/") or ".." in key_rel.split("/"):
            return None
        if not rel_path:
            rel_path = key_rel
    if not rel_path or "\\" in rel_path or Path(rel_path).is_absolute():
        return None
    root_resolved = Path(silver_v1_root).resolve()
    pq_path = (root_resolved / rel_path).resolve()
    try:
        norm_rel = pq_path.relative_to(root_resolved).as_posix()
    except ValueError:
        return None
    canonical_key = f"{expected_prefix}{norm_rel}"
    if silver_key and silver_key != canonical_key:
        return None
    return canonical_key, norm_rel, pq_path


def write_archive_completion_manifest(
    manifest_path: Path,
    *,
    base_key: str,
    category: str,
    raw_sha256: Mapping[str, str] | str,
    parser_version: str,
    visibility: ReceiptVisibility,
    silver_v1_root: Path,
    artifacts: Sequence[Mapping[str, Any]],
    skipped_members_by_reason: Mapping[str, int] | None = None,
    processed_members: int = 0,
    skipped_members: int = 0,
    excluded_input_sha256: Mapping[str, str] | None = None,
    excluded_input_reasons: Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
) -> Path:
    """Atomically write a leak-checked per-archive completion manifest verified against disk."""
    from r2_silver_intake.cli import assert_no_private_leaks, sha256_and_md5_file

    if visibility not in ("public", "private"):
        raise ValueError(f"Invalid manifest visibility: {visibility!r}")
    clean_base_key = str(base_key).strip()
    if not clean_base_key:
        raise ValueError("base_key must be non-empty for archive completion manifest.")

    if isinstance(raw_sha256, Mapping):
        norm_raw: dict[str, str] | str = {
            str(k).strip(): str(v).strip().lower()
            for k, v in sorted(raw_sha256.items())
            if str(k).strip() and str(v).strip()
        }
        if not norm_raw:
            raise ValueError("raw_sha256 mapping must be non-empty.")
    else:
        norm_raw = str(raw_sha256 or "").strip().lower()
        if not norm_raw:
            raise ValueError("raw_sha256 string must be non-empty.")

    norm_excl_shas = sanitize_excluded_input_sha256(excluded_input_sha256)
    norm_excl_reasons = sanitize_excluded_input_reasons(excluded_input_reasons)
    target = Path(manifest_path)
    assert_public_excluded_inputs_clean(
        {
            "excluded_input_sha256": norm_excl_shas,
            "excluded_input_reasons": norm_excl_reasons,
        },
        visibility=visibility,
        label=target.name,
    )
    norm_skipped_by_reason = {
        str(k): int(v)
        for k, v in sorted((skipped_members_by_reason or {}).items())
        if str(k).strip() and int(v) > 0
    }

    verified_by_key: dict[str, dict[str, Any]] = {}
    for art in artifacts:
        if not isinstance(art, Mapping):
            raise ValueError("Every artifact entry must be a mapping.")
        resolved = _resolve_manifest_artifact_path(
            silver_v1_root,
            art,
            visibility=visibility,
        )
        if resolved is None:
            raise ValueError(f"Cannot resolve artifact under silver_v1_root: {art!r}")
        silver_key, norm_rel, pq_path = resolved
        if not pq_path.is_file():
            raise FileNotFoundError(f"Missing Parquet artifact for completion manifest: {pq_path}")
        rec_path = receipt_path_for(pq_path)
        if not rec_path.is_file():
            raise FileNotFoundError(
                f"Missing sibling receipt for completion manifest artifact: {rec_path}"
            )
        rec = verify_parquet_receipt(pq_path)
        sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
        meta = pq.read_metadata(pq_path)
        verified_by_key[silver_key] = {
            "silver_r2_key": silver_key,
            "receipt_r2_key": f"{silver_key}.sha256.json",
            "relative_path": norm_rel,
            "parquet_bytes": int(size_bytes),
            "parquet_sha256": sha_hex.lower(),
            "parquet_md5": md5_hex.lower(),
            "row_count": int(meta.num_rows),
            "col_count": int(meta.num_columns),
            "parser_version": str(rec.get("parser_version") or parser_version),
        }

    payload: dict[str, Any] = {
        "manifest_version": ARCHIVE_COMPLETION_MANIFEST_VERSION,
        "base_key": clean_base_key,
        "category": str(category).strip(),
        "parser_version": str(parser_version),
        "visibility": visibility,
        "raw_sha256": norm_raw,
        "completed_at_utc": datetime.now(UTC).isoformat(),
        "processed_members": int(processed_members),
        "skipped_members": int(skipped_members),
        "skipped_members_by_reason": norm_skipped_by_reason,
        "artifacts": [verified_by_key[k] for k in sorted(verified_by_key)],
    }
    if norm_excl_shas:
        payload["excluded_input_sha256"] = norm_excl_shas
    if norm_excl_reasons:
        payload["excluded_input_reasons"] = norm_excl_reasons
    if extra_meta:
        payload["extra_meta"] = dict(extra_meta)

    assert_no_private_leaks(payload, label=target.name)
    write_text_atomic(json.dumps(payload, indent=2, sort_keys=True) + "\n", target)
    return target


def load_verified_archive_completion_manifest(
    manifest_path: Path,
    *,
    base_key: str,
    raw_sha256: Mapping[str, str] | str,
    parser_version: str,
    visibility: ReceiptVisibility,
    silver_v1_root: Path,
    expected_excluded_sha256: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Fail-closed verification of a per-archive completion manifest and every disk artifact."""
    from r2_silver_intake.cli import HEX_SHA256_RE, sha256_and_md5_file

    target = Path(manifest_path)
    if not target.is_file():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("manifest_version") != ARCHIVE_COMPLETION_MANIFEST_VERSION:
        return None
    if str(payload.get("base_key") or "") != str(base_key).strip():
        return None
    if payload.get("visibility") != visibility:
        return None
    if str(payload.get("parser_version") or "") != str(parser_version):
        return None

    if not _raw_and_excluded_shas_match(
        payload.get("raw_sha256"),
        payload.get("excluded_input_sha256"),
        expected_raw_shas=raw_sha256,
        expected_excluded_sha256=expected_excluded_sha256,
    ):
        return None

    raw_arts = payload.get("artifacts")
    if not isinstance(raw_arts, list):
        return None

    verified_receipts: list[dict[str, Any]] = []
    for art in raw_arts:
        if not isinstance(art, Mapping):
            return None
        resolved = _resolve_manifest_artifact_path(
            silver_v1_root,
            art,
            visibility=visibility,
        )
        if resolved is None:
            return None
        _silver_key, _norm_rel, pq_path = resolved
        if not pq_path.is_file() or not receipt_path_for(pq_path).is_file():
            return None
        exp_bytes = art.get("parquet_bytes")
        exp_sha = str(art.get("parquet_sha256") or "").strip().lower()
        if (
            isinstance(exp_bytes, bool)
            or not isinstance(exp_bytes, int)
            or exp_bytes < 0
            or not HEX_SHA256_RE.match(exp_sha)
        ):
            return None
        try:
            actual_sha, _actual_md5, actual_bytes = sha256_and_md5_file(pq_path)
            if int(actual_bytes) != exp_bytes or actual_sha.lower() != exp_sha:
                return None
            rec = verify_parquet_receipt(pq_path)
        except Exception:
            return None
        if rec.get("receipt_version") != RECEIPT_VERSION_V2:
            return None
        if rec.get("visibility") != visibility:
            return None
        if visibility == "private" and rec.get("enclave_classification") != ENCLAVE_CLASSIFICATION:
            return None
        rec_raw = rec.get("raw_input_sha256")
        if rec_raw is None:
            rec_raw = rec.get("raw_sha256")
        if not rec_raw:
            return None
        art_pver = str(art.get("parser_version") or "")
        if art_pver and str(rec.get("parser_version") or "") != art_pver:
            return None
        verified_receipts.append(rec)

    if verified_receipts and not are_archive_receipts_complete(verified_receipts):
        return None
    return payload


def redact_error(exc: BaseException | str, *, max_len: int = 240) -> str:
    """Strip host filesystem paths and collapse whitespace in error diagnostics."""
    msg = re.sub(r"/(?:Users|home|private/tmp|tmp|var/folders)/\S+", "<REDACTED>", str(exc))
    return re.sub(r"\s+", " ", msg).strip()[:max_len]


def sql_literal(val: str) -> str:
    return "'" + str(val).replace("'", "''") + "'"


def sql_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def run_duckdb_json(sql: str, *, timeout: float = 300.0) -> list[dict[str, Any]]:
    """Run SQL in an isolated DuckDB CLI subprocess and parse JSON output."""
    duckdb_bin = shutil.which("duckdb")
    if not duckdb_bin:
        raise RuntimeError("duckdb CLI not found on PATH.")
    proc = subprocess.run(
        [duckdb_bin, "-no-init", "-dark-mode", "-json"],
        input=sql,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"DuckDB CLI failed (exit {proc.returncode}): {redact_error(proc.stderr)}"
        )
    out = (proc.stdout or "").strip()
    if not out:
        return []
    parsed = json.loads(out)
    return parsed if isinstance(parsed, list) else []


def deduplicate_columns(cols: Sequence[str]) -> list[str]:
    """Normalize and deduplicate column names deterministically."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for i, raw in enumerate(cols):
        base = re.sub(r"\s+", " ", str(raw or "")).strip() or f"col_{i}"
        norm = re.sub(r"[^a-zA-Z0-9_]+", "_", base).strip("_").lower() or f"col_{i}"
        count = seen.get(norm, 0)
        seen[norm] = count + 1
        out.append(norm if count == 0 else f"{norm}_{count}")
    return out


def sample_has_quoted_fields(head_text: str, delim: str) -> bool:
    """Return True when sample rows actually wrap fields in matching double quotes."""
    if not delim or not head_text:
        return False
    lines = [ln for ln in head_text.splitlines() if ln.strip()][:25]
    for ln in lines:
        fields = ln.split(delim)
        if any(len(f) >= 2 and f.startswith('"') and f.endswith('"') for f in fields):
            return True
    return False


def _split_multi_section_blocks(text: str) -> list[list[str]]:
    """Split Arlo ``########`` multi-section CSV text into non-empty line blocks."""
    blocks: list[list[str]] = []
    current: list[str] = []
    for ln in text.splitlines():
        if _ARLO_SECTION_RE.match(ln):
            if current:
                blocks.append(current)
                current = []
            continue
        if ln.strip():
            current.append(ln)
    if current:
        blocks.append(current)
    return blocks


def _read_csv_checked_once(
    text: str,
    *,
    sep: str,
    header: int | None,
    names: Sequence[str] | None,
    skiprows: int,
    quoting: int,
    bad_rows_allowed: int,
) -> tuple[pd.DataFrame, int]:
    """Read CSV with ``on_bad_lines='error'`` first; count rejects only if allowed."""
    kwargs: dict[str, Any] = {
        "sep": sep,
        "dtype": str,
        "keep_default_na": False,
        "index_col": False,
        "quoting": quoting,
        "on_bad_lines": "error",
    }
    if skiprows > 0:
        kwargs["skiprows"] = int(skiprows)
    if names is not None:
        kwargs["header"] = None
        kwargs["names"] = list(names)
    else:
        kwargs["header"] = header

    eff_text_for_pandas = text
    if names is None and header == 0:
        raw_lines_hdr = text.splitlines(keepends=True)
        hdr_pos = max(int(skiprows), 0)
        if hdr_pos < len(raw_lines_hdr) and re.match(r'^\s*#+(?=")', raw_lines_hdr[hdr_pos]):
            raw_lines_hdr[hdr_pos] = re.sub(r'^\s*#+(?=")', "", raw_lines_hdr[hdr_pos], count=1)
            eff_text_for_pandas = "".join(raw_lines_hdr)

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", pd.errors.ParserWarning)
            df = pd.read_csv(io.StringIO(eff_text_for_pandas), **kwargs)
        if names is None and header == 0 and len(df.columns) > 0:
            cols_clean = list(df.columns)
            cols_clean[0] = strip_leading_hash_header(str(cols_clean[0]))
            df.columns = cols_clean
        return df, 0
    except (pd.errors.ParserError, pd.errors.ParserWarning) as exc:
        if bad_rows_allowed <= 0:
            raise ValueError(f"csv_bad_lines_blocked:{exc}") from exc
        raw_lines = eff_text_for_pandas.splitlines()
        eff_text = "\n".join(raw_lines[max(int(skiprows), 0) :])
        reader = csv.reader(io.StringIO(eff_text), delimiter=sep, quoting=quoting)
        non_empty_rows = [row for row in reader if row and any(cell.strip() for cell in row)]
        if names is not None:
            expected_cols = [str(c) for c in names]
            data_rows = non_empty_rows
        elif header == 0:
            if not non_empty_rows:
                return pd.DataFrame(), 0
            seen_hdr: dict[str, int] = {}
            expected_cols = []
            for i, raw_col in enumerate(non_empty_rows[0]):
                cleaned_col = strip_leading_hash_header(raw_col) if i == 0 else str(raw_col)
                base = cleaned_col or f"Unnamed: {i}"
                cnt = seen_hdr.get(base, 0)
                seen_hdr[base] = cnt + 1
                expected_cols.append(base if cnt == 0 else f"{base}.{cnt}")
            data_rows = non_empty_rows[1:]
        elif header is None:
            if not non_empty_rows:
                return pd.DataFrame(), 0
            expected_cols = [f"col_{i}" for i in range(len(non_empty_rows[0]))]
            data_rows = non_empty_rows
        else:
            raise ValueError(f"csv_bad_lines_blocked:{exc}") from exc

        width = len(expected_cols)
        good_rows: list[list[str]] = []
        bad_count = 0
        for row in data_rows:
            if len(row) != width:
                bad_count += 1
                continue
            good_rows.append(row)
        if bad_count > bad_rows_allowed:
            raise ValueError(f"csv_rejects_exceeded:{bad_count}>{bad_rows_allowed}") from exc
        df = pd.DataFrame(good_rows, columns=expected_cols, dtype=str).reset_index(drop=True)
        return df, bad_count


def _count_leading_blank_csv_lines(lines: Sequence[str], *, delimiter: str) -> int:
    """Count blank/all-delimiter lines skipped before a caller header index (quote-aware)."""
    strip_chars = (delimiter or ",") + " \t\r\n"
    blank_count = 0
    in_quote = False
    for line in lines:
        if not in_quote and not line.strip(strip_chars):
            blank_count += 1
            continue
        if '"' in line and line.count('"') % 2 == 1:
            in_quote = not in_quote
    return blank_count


def read_delimited_text_checked(
    raw: bytes,
    delimiter: str = "",
    header_row_index: int = 0,
    *,
    encoding: str = "",
    r2_key: str = "",
    return_stats: bool = False,
) -> pd.DataFrame | tuple[pd.DataFrame, dict[str, Any]]:
    """Decode and parse delimited text strictly without ``on_bad_lines='skip'``."""
    text = decode_text_bytes(raw, hint_encoding=encoding)
    head_txt = text[:32_768]
    stripped = head_txt.lstrip()
    if not stripped:
        empty = pd.DataFrame()
        stats = {"bad_rows": 0, "header_rows": 0, "banner_rows": 0, "blank_rows": 0, "raw_rows": 0}
        return (empty, stats) if return_stats else empty
    if stripped.startswith(("\\section", "\\subsection", "<!DOCTYPE", "<html")):
        raise ValueError("non_tabular_prose_or_html")

    ov = resolve_override(r2_key)
    delim_hint = (ov.delimiter if ov and ov.delimiter is not None else delimiter) or None
    probe = probe_csv_dialect_and_header(head_txt, r2_key=r2_key, delimiter=delim_hint)
    if probe.header_row_span >= 3 or probe.vendor_hint in (
        "dominion_csv_4row",
        "ess_cvr_csv",
        "dominion_csv_flat",
    ):
        raise ValueError("multirow_or_cvr_header")

    bad_rows_allowed = int(ov.bad_rows_allowed) if ov is not None else 0
    eff_delim = (
        ov.delimiter
        if ov is not None and ov.delimiter is not None
        else (delimiter or probe.delimiter or ",")
    )
    use_quote_none = eff_delim == "\t" and not sample_has_quoted_fields(head_txt, eff_delim)
    quoting_mode = csv.QUOTE_NONE if use_quote_none else csv.QUOTE_MINIMAL

    pre_blank_rows = 0
    pre_banner_rows = 0
    caller_idx = max(int(header_row_index), 0)
    if (
        not probe.is_multi_section
        and not (ov is not None and ov.header_rows)
        and "report generated with electionware" not in text.lower()
    ):
        cleaned_text, trim_stats = strip_all_blank_csv_rows_and_banner(
            text,
            delimiter=eff_delim,
            strip_banner=((ov is None or ov.has_header is None) and bool(probe.has_header)),
        )
        pre_blank_rows = trim_stats["blank_rows_stripped"]
        pre_banner_rows = trim_stats["banner_rows_stripped"]
        if pre_blank_rows > 0 or pre_banner_rows > 0:
            if pre_banner_rows > 0:
                caller_idx = 0
            elif caller_idx > 0:
                leading_blanks = _count_leading_blank_csv_lines(
                    text.splitlines(keepends=True)[:caller_idx],
                    delimiter=eff_delim,
                )
                caller_idx = max(caller_idx - leading_blanks, 0)
            text = cleaned_text
            if not text.strip():
                empty = pd.DataFrame()
                stats = {
                    "bad_rows": 0,
                    "bad_rows_allowed": bad_rows_allowed,
                    "header_rows": 0,
                    "banner_rows": pre_banner_rows,
                    "blank_rows": pre_blank_rows,
                    "raw_rows": 0,
                }
                return (empty, stats) if return_stats else empty
            refreshed_head = text[:32_768]
            probe = probe_csv_dialect_and_header(
                refreshed_head, r2_key=r2_key, delimiter=delim_hint
            )
            if probe.header_row_span >= 3 or probe.vendor_hint in (
                "dominion_csv_4row",
                "ess_cvr_csv",
                "dominion_csv_flat",
            ):
                raise ValueError("multirow_or_cvr_header")
            eff_delim = (
                ov.delimiter
                if ov is not None and ov.delimiter is not None
                else (delimiter or probe.delimiter or ",")
            )
            use_quote_none = eff_delim == "\t" and not sample_has_quoted_fields(
                refreshed_head, eff_delim
            )
            quoting_mode = csv.QUOTE_NONE if use_quote_none else csv.QUOTE_MINIMAL

    def _fallback_strict(
        orig_exc: BaseException,
    ) -> pd.DataFrame | tuple[pd.DataFrame, dict[str, Any]]:
        strict_delim = (
            eff_delim if ((ov is not None and ov.delimiter is not None) or delimiter) else None
        )
        strict_has_hdr = ov.has_header if ov is not None else None
        try:
            df_s, stats_s = read_csv_text_strict(
                text,
                r2_key=r2_key,
                delimiter=strict_delim,
                has_header=strict_has_hdr,
                max_bad_rows=bad_rows_allowed,
            )
        except ValueError:
            if isinstance(orig_exc, ValueError) and "csv_bad_lines_blocked" in str(orig_exc):
                raise orig_exc from None
            raise
        stats_s.setdefault("bad_rows_allowed", bad_rows_allowed)
        stats_s["blank_rows"] = int(stats_s.get("blank_rows", 0)) + pre_blank_rows
        stats_s["banner_rows"] = int(stats_s.get("banner_rows", 0)) + pre_banner_rows
        if int(stats_s.get("header_rows", 0)) > 0:
            df_s = drop_empty_placeholder_columns(df_s)
        df_s = unwrap_dataframe_formula_literals(df_s)
        return (df_s, stats_s) if return_stats else df_s

    def _is_ragged_or_empty_err(exc: BaseException) -> bool:
        if isinstance(exc, pd.errors.EmptyDataError):
            return True
        err_s = str(exc)
        return "csv_bad_lines_blocked" in err_s or "Expected " in err_s or "saw " in err_s

    # Handle Arlo multi-section ######## exports cleanly.
    if probe.is_multi_section:
        blocks = _split_multi_section_blocks(text)
        sec_frames: list[pd.DataFrame] = []
        total_bad = 0
        total_hdr = 0
        for s_idx, block_lines in enumerate(blocks):
            block_txt = "\n".join(block_lines)
            sec_probe = probe_csv_dialect_and_header(
                block_txt[:32_768], r2_key=r2_key, delimiter=eff_delim
            )
            sec_has_hdr = sec_probe.has_header
            sec_skip = max(int(sec_probe.header_row_index), 0) if sec_has_hdr else 0
            if sec_has_hdr:
                sdf, b_n = _read_csv_checked_once(
                    block_txt,
                    sep=eff_delim,
                    header=0,
                    names=None,
                    skiprows=sec_skip,
                    quoting=quoting_mode,
                    bad_rows_allowed=max(bad_rows_allowed - total_bad, 0),
                )
                total_hdr += 1
            else:
                sdf, b_n = _read_csv_checked_once(
                    block_txt,
                    sep=eff_delim,
                    header=None,
                    names=None,
                    skiprows=0,
                    quoting=quoting_mode,
                    bad_rows_allowed=max(bad_rows_allowed - total_bad, 0),
                )
                sdf.columns = [f"col_{i}" for i in range(len(sdf.columns))]
            total_bad += b_n
            if not sdf.empty:
                sdf = sdf.copy()
                sdf["_section_index"] = str(s_idx)
                sec_frames.append(sdf)
        out_df = (
            pd.concat(sec_frames, ignore_index=True, sort=False) if sec_frames else pd.DataFrame()
        )
        out_df = unwrap_dataframe_formula_literals(out_df)
        stats = {
            "bad_rows": total_bad,
            "bad_rows_allowed": bad_rows_allowed,
            "header_rows": total_hdr,
            "banner_rows": pre_banner_rows + max(len(blocks) - 1, 0),
            "blank_rows": pre_blank_rows,
            "raw_rows": len(out_df) + total_bad + total_hdr,
        }
        return (out_df, stats) if return_stats else out_df

    if ov is not None and ov.has_header is not None:
        has_header = bool(ov.has_header)
    else:
        has_header = bool(probe.has_header)

    if ov is not None and ov.header_rows:
        eff_skip = max(int(ov.header_rows[0]), 0)
    elif has_header:
        raw_lines_all = text.splitlines()
        raw_non_empty_indices = [i for i, ln in enumerate(raw_lines_all) if ln.strip()]
        probe_idx = max(int(probe.header_row_index), 0)
        if probe_idx > 0 or caller_idx == 0:
            eff_skip = (
                raw_non_empty_indices[probe_idx]
                if probe_idx < len(raw_non_empty_indices)
                else probe_idx
            )
        else:
            use_caller = False
            if caller_idx < len(raw_lines_all) and raw_lines_all[caller_idx].strip():
                cand_row = next(csv.reader([raw_lines_all[caller_idx]], delimiter=eff_delim), [])
                next_row: list[str] | None = None
                for j in range(caller_idx + 1, len(raw_lines_all)):
                    if raw_lines_all[j].strip():
                        next_row = next(csv.reader([raw_lines_all[j]], delimiter=eff_delim), [])
                        break
                row0_parsed = (
                    next(
                        csv.reader([raw_lines_all[raw_non_empty_indices[0]]], delimiter=eff_delim),
                        [],
                    )
                    if raw_non_empty_indices
                    else []
                )
                cand_has_num = any(
                    _is_pure_number_cell(c) and not _is_year_header_token(c)
                    for c in cand_row
                    if str(c).strip()
                )
                row0_has_num = any(
                    _is_pure_number_cell(c) and not _is_year_header_token(c)
                    for c in row0_parsed
                    if str(c).strip()
                )
                if (
                    cand_row
                    and not is_headerless_first_row(cand_row, next_row)
                    and not (cand_has_num and not row0_has_num)
                ):
                    use_caller = True
            eff_skip = (
                caller_idx
                if use_caller
                else (raw_non_empty_indices[0] if raw_non_empty_indices else 0)
            )
    else:
        eff_skip = 0

    if not has_header:
        names: list[str] | None = None
        if use_quote_none:
            max_cols = max(
                (len(ln.split(eff_delim)) for ln in text.splitlines() if ln.strip()),
                default=0,
            )
            if max_cols <= 0:
                empty = pd.DataFrame()
                stats = {
                    "bad_rows": 0,
                    "bad_rows_allowed": bad_rows_allowed,
                    "header_rows": 0,
                    "banner_rows": pre_banner_rows,
                    "blank_rows": pre_blank_rows,
                    "raw_rows": 0,
                }
                return (empty, stats) if return_stats else empty
            names = [f"col_{i}" for i in range(max_cols)]
        try:
            df, bad_rows = _read_csv_checked_once(
                text,
                sep=eff_delim,
                header=None,
                names=names,
                skiprows=0,
                quoting=quoting_mode,
                bad_rows_allowed=bad_rows_allowed,
            )
        except (ValueError, pd.errors.EmptyDataError) as exc:
            if _is_ragged_or_empty_err(exc):
                return _fallback_strict(exc)
            raise
        if names is None:
            df.columns = [f"col_{i}" for i in range(len(df.columns))]
        df = unwrap_dataframe_formula_literals(df)
        stats = {
            "bad_rows": bad_rows,
            "bad_rows_allowed": bad_rows_allowed,
            "header_rows": 0,
            "banner_rows": pre_banner_rows,
            "blank_rows": pre_blank_rows,
            "raw_rows": len(df) + bad_rows,
        }
        return (df, stats) if return_stats else df

    # Handle uniform trailing comma (N header fields, N+1 data fields ending in empty string).
    if probe.has_trailing_comma:
        raw_lines = text.splitlines()
        hdr_idx = eff_skip
        while hdr_idx < len(raw_lines) and not raw_lines[hdr_idx].strip():
            hdr_idx += 1
        if hdr_idx < len(raw_lines):
            hdr_line = re.sub(r'^\s*#+(?=")', "", raw_lines[hdr_idx], count=1)
            hdr_rows = list(csv.reader([hdr_line], delimiter=eff_delim))
            hdr_cols = [c.strip() for c in (hdr_rows[0] if hdr_rows else [])]
            if hdr_cols:
                hdr_cols[0] = strip_leading_hash_header(hdr_cols[0])
                synth_col = "__r2_trailing_empty__"
                body_lines = [ln for ln in raw_lines[hdr_idx + 1 :] if ln.strip()]
                body_txt = "\n".join(body_lines)
                if not body_txt.strip():
                    df = pd.DataFrame(columns=hdr_cols)
                    stats = {
                        "bad_rows": 0,
                        "bad_rows_allowed": bad_rows_allowed,
                        "header_rows": 1,
                        "banner_rows": pre_banner_rows + hdr_idx,
                        "blank_rows": pre_blank_rows,
                        "raw_rows": 0,
                    }
                    return (df, stats) if return_stats else df
                try:
                    df, bad_rows = _read_csv_checked_once(
                        body_txt,
                        sep=eff_delim,
                        header=None,
                        names=[*hdr_cols, synth_col],
                        skiprows=0,
                        quoting=quoting_mode,
                        bad_rows_allowed=bad_rows_allowed,
                    )
                except (ValueError, pd.errors.EmptyDataError) as exc:
                    if _is_ragged_or_empty_err(exc):
                        return _fallback_strict(exc)
                    raise
                if synth_col in df.columns and df[synth_col].astype(str).str.strip().eq("").all():
                    df = df.drop(columns=[synth_col])
                df = drop_empty_placeholder_columns(df)
                df = unwrap_dataframe_formula_literals(df)
                stats = {
                    "bad_rows": bad_rows,
                    "bad_rows_allowed": bad_rows_allowed,
                    "header_rows": 1,
                    "banner_rows": pre_banner_rows + hdr_idx,
                    "blank_rows": pre_blank_rows,
                    "raw_rows": len(df) + bad_rows,
                }
                return (df, stats) if return_stats else df

    try:
        df, bad_rows = _read_csv_checked_once(
            text,
            sep=eff_delim,
            header=0,
            names=None,
            skiprows=eff_skip,
            quoting=quoting_mode,
            bad_rows_allowed=bad_rows_allowed,
        )
    except (ValueError, pd.errors.EmptyDataError) as exc:
        if _is_ragged_or_empty_err(exc):
            return _fallback_strict(exc)
        raise
    df = drop_empty_placeholder_columns(df)
    df = unwrap_dataframe_formula_literals(df)
    stats = {
        "bad_rows": bad_rows,
        "bad_rows_allowed": bad_rows_allowed,
        "header_rows": 1,
        "banner_rows": pre_banner_rows + eff_skip,
        "blank_rows": pre_blank_rows,
        "raw_rows": len(df) + bad_rows,
    }
    return (df, stats) if return_stats else df


@dataclass(frozen=True)
class CsvStreamResult:
    """Row-level conservation accounting returned by ``duckdb_stream_csv_to_parquet``."""

    silver_rows: int
    bad_rows: int
    header_rows: int
    banner_rows: int
    raw_rows: int
    columns: tuple[str, ...]
    bad_rows_allowed: int = 0

    def to_conservation_dict(self) -> dict[str, Any]:
        return {
            "raw_rows": self.raw_rows,
            "silver_rows": self.silver_rows,
            "banner_rows": self.banner_rows,
            "header_rows": self.header_rows,
            "footer_rows": 0,
            "blank_rows": 0,
            "bad_rows": self.bad_rows,
            "bad_rows_allowed": self.bad_rows_allowed,
        }


def _peek_file_head_text(path: Path, *, max_bytes: int = 32_768, encoding: str = "") -> str:
    with path.open("rb") as fh:
        head2 = fh.read(2)
        if head2 == b"\x1f\x8b":
            with gzip.open(path, "rb") as gzf:
                sample = gzf.read(max_bytes)
        else:
            sample = head2 + fh.read(max(max_bytes - len(head2), 0))
    return decode_text_bytes(sample, hint_encoding=encoding)


def _extract_raw_columns_from_head(
    head_txt: str,
    *,
    delim: str,
    has_header: bool,
    skip_rows: int,
    use_quote_none: bool,
) -> list[str]:
    """Extract raw column names from sample text without invoking DuckDB's strict sniffer."""
    lines = head_txt.splitlines()
    idx = max(int(skip_rows), 0)
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines):
        return []
    target_line = lines[idx]
    if use_quote_none:
        fields = target_line.split(delim)
    else:
        parsed = list(csv.reader([target_line], delimiter=delim))
        fields = parsed[0] if parsed else []
    if not fields:
        return []
    if has_header:
        seen: dict[str, int] = {}
        out: list[str] = []
        for i, f in enumerate(fields):
            name = str(f or "").strip() or f"column{i}"
            cnt = seen.get(name, 0)
            seen[name] = cnt + 1
            out.append(name if cnt == 0 else f"{name}_{cnt}")
        return out
    return [f"column{i}" for i in range(len(fields))]


def duckdb_stream_csv_to_parquet(
    csv_path: Path,
    out_parquet: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_member: str = "",
    delimiter: str = "",
    has_header: bool | None = None,
    header_override: Sequence[str] | None = None,
    skip_rows: int = 0,
    encoding: str = "",
    visibility: ReceiptVisibility = "public",
    filter_subtotals: bool = False,
    rfc4180_quoting: bool = False,
    memory_limit: str = "2GB",
    threads: int = 4,
    max_temp_directory_size: str = "10GB",
    timeout: float = 300.0,
) -> CsvStreamResult:
    """Stream delimited text to Parquet via DuckDB ``store_rejects=true`` (strict, no padding)."""
    src_path = Path(csv_path)
    ov = resolve_override(source_r2_key)
    bad_rows_allowed = int(ov.bad_rows_allowed) if ov is not None else 0

    head_txt = _peek_file_head_text(src_path, encoding=encoding)
    delim_hint = (
        ov.delimiter if ov is not None and ov.delimiter is not None else delimiter
    ) or None
    probe = probe_csv_dialect_and_header(head_txt, r2_key=source_r2_key, delimiter=delim_hint)

    eff_delim = (
        ov.delimiter
        if ov is not None and ov.delimiter is not None
        else (delimiter or probe.delimiter or ",")
    )
    if header_override is not None and has_header is not None:
        eff_has_header = bool(has_header)
    elif has_header is not None:
        eff_has_header = bool(has_header)
    elif ov is not None and ov.has_header is not None:
        eff_has_header = bool(ov.has_header)
    else:
        eff_has_header = bool(probe.has_header)

    if skip_rows > 0:
        eff_skip = int(skip_rows)
    elif ov is not None and ov.header_rows:
        eff_skip = max(int(ov.header_rows[0]), 0)
    elif eff_has_header:
        eff_skip = max(int(probe.header_row_index), 0)
    else:
        eff_skip = 0

    use_quote_none = (
        (not rfc4180_quoting)
        and eff_delim == "\t"
        and not sample_has_quoted_fields(head_txt, eff_delim)
    )

    raw_cols = _extract_raw_columns_from_head(
        head_txt,
        delim=eff_delim,
        has_header=eff_has_header,
        skip_rows=eff_skip,
        use_quote_none=use_quote_none,
    )
    src_lit = sql_literal(str(src_path.resolve()))
    base_opts: list[str] = [
        f"header={'true' if eff_has_header else 'false'}",
        f"delim={sql_literal(eff_delim)}",
        f"max_line_size={DUCKDB_MAX_LINE_SIZE}",
    ]
    if eff_skip > 0:
        base_opts.append(f"skip={eff_skip}")
    enc_low = encoding.strip().lower()
    if enc_low in ("cp1252", "windows-1252"):
        base_opts.append("encoding='cp1252'")
    elif enc_low == "iso-8859-1":
        base_opts.append("encoding='iso-8859-1'")
    elif enc_low in ("latin-1", "latin1"):
        base_opts.append("encoding='latin-1'")
    if use_quote_none:
        base_opts.append("quote=''")
    elif rfc4180_quoting:
        base_opts.append("quote='\"'")
        base_opts.append("escape='\"'")

    if raw_cols:
        cols_map = "{" + ", ".join(f"{sql_literal(c)}: 'VARCHAR'" for c in raw_cols) + "}"
        base_opts.append(f"columns={cols_map}")
    else:
        base_opts.append("all_varchar=true")
        desc_opts = ", ".join(base_opts)
        desc_rows = run_duckdb_json(
            f"DESCRIBE SELECT * FROM read_csv({src_lit}, {desc_opts});\n",
            timeout=min(timeout, 180.0),
        )
        raw_cols = [str(r["column_name"]) for r in desc_rows]
    if not raw_cols:
        raise ValueError("empty_csv_schema")

    if header_override is not None:
        raw_header_cols = [
            header_override[i] if i < len(header_override) else f"col_{i}"
            for i in range(len(raw_cols))
        ]
        norm_cols = deduplicate_columns(raw_header_cols)
    elif not eff_has_header:
        raw_header_cols = [f"col_{i}" for i in range(len(raw_cols))]
        norm_cols = list(raw_header_cols)
    else:
        raw_header_cols = list(raw_cols)
        norm_cols = deduplicate_columns(raw_cols)

    rla_source_ctx = f"{source_r2_key}::{source_member}" if source_member else source_r2_key
    if is_rla_audit_report(raw_header_cols, source_name=rla_source_ctx):

        def _is_rla_serial(pre_col: str, norm_col: str) -> bool:
            cands = (
                pre_col,
                norm_col,
                re.sub(r"(?:_|\.)\d+$", "", str(pre_col).strip()),
                re.sub(r"_\d+$", "", str(norm_col).strip()),
            )
            return any(normalize_policy_col_name(c) in _RLA_BALLOT_SERIAL_COLS for c in cands)

        kept_triples = [
            (orig, pre, norm)
            for orig, pre, norm in zip(raw_cols, raw_header_cols, norm_cols, strict=True)
            if not _is_rla_serial(pre, norm)
        ]
        raw_cols = [orig for orig, _, _ in kept_triples]
        raw_header_cols = [pre for _, pre, _ in kept_triples]
        norm_cols = [norm for _, _, norm in kept_triples]
        if not raw_cols:
            raise ValueError("empty_csv_schema")

    if visibility == "public":
        if any("\ufffd" in c or "\x00" in c for c in norm_cols):
            raise ValueError("corrupt_utf_header")
        col_set = set(norm_cols)
        if (col_set & _FORBIDDEN_TABULAR_CVR_COLS) or (
            "ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS)
        ):
            raise ValueError("cvr_ballot_level_blocked")
        pii_hits = detect_pii_columns(norm_cols, entity_grain="voter_aggregate")
        if pii_hits:
            raise ValueError(f"pii_col_gate:{','.join(pii_hits[:3])}")
        assert_entity_grain_pii_clean(
            pd.DataFrame(columns=norm_cols),
            entity_grain="voter_aggregate",
            context=source_r2_key,
        )

    col_set = set(norm_cols)
    select_parts: list[str] = []
    for orig, norm in zip(raw_cols, norm_cols, strict=True):
        ident_orig = sql_ident(orig)
        ident_norm = sql_ident(norm)
        if norm.startswith("_source_") or norm in _PROVENANCE_NULL_EXCLUDE_COLS:
            select_parts.append(f"{ident_orig} AS {ident_norm}")
        else:
            # Stream-normalize empty & ASCII whitespace-only strings (space, tab, LF, VT, FF, CR)
            # to SQL NULL (matches tabular.normalize_empty_strings_to_null without trimming values).
            select_parts.append(
                f"CASE WHEN trim({ident_orig}, "
                "concat(' ', chr(9), chr(10), chr(11), chr(12), chr(13))) = '' "
                f"THEN NULL ELSE {ident_orig} END AS {ident_norm}"
            )
    if "_source_r2_key" not in col_set:
        select_parts.append(f"CAST({sql_literal(source_r2_key)} AS VARCHAR) AS _source_r2_key")
    if "_source_sha256" not in col_set:
        select_parts.append(f"CAST({sql_literal(source_sha256)} AS VARCHAR) AS _source_sha256")
    if source_member and "_source_member" not in col_set:
        select_parts.append(f"CAST({sql_literal(source_member)} AS VARCHAR) AS _source_member")

    where_clause = ""
    if filter_subtotals:
        first_raw = sql_ident(raw_cols[0])
        where_clause = (
            f"WHERE lower(trim(COALESCE({first_raw}, ''))) "
            "NOT IN ('total', 'grand total', 'subtotal', 'county total', 'state total')"
        )

    copy_opts = ", ".join(
        [
            *base_opts,
            "store_rejects=true",
            "rejects_table='__r2_reject_errors'",
            "rejects_scan='__r2_reject_scans'",
        ]
    )

    out_pq = Path(out_parquet)
    out_pq.parent.mkdir(parents=True, exist_ok=True)
    tmp_pq = out_pq.with_suffix(".parquet.tmp")
    dst_lit = sql_literal(str(tmp_pq.resolve()))

    try:
        with tempfile.TemporaryDirectory(prefix="csv_duckdb_") as spill_td:
            sql = (
                bounded_duckdb_pragmas(
                    memory_limit=memory_limit,
                    threads=int(threads),
                    temp_directory=Path(spill_td),
                    max_temp_directory_size=max_temp_directory_size,
                    preserve_insertion_order=False,
                )
                + "COPY (\n"
                f"  SELECT {', '.join(select_parts)}\n"
                f"  FROM read_csv({src_lit}, {copy_opts})\n"
                f"  {where_clause}\n"
                f") TO {dst_lit} (FORMAT PARQUET, COMPRESSION ZSTD);\n"
                "SELECT\n"
                f"  (SELECT COUNT(*) FROM read_parquet({dst_lit})) AS silver_rows,\n"
                "  (SELECT COUNT(*) FROM __r2_reject_errors) AS bad_rows;\n"
            )
            res = run_duckdb_json(sql, timeout=timeout)
        silver_rows = int(res[0]["silver_rows"]) if res else 0
        bad_rows = int(res[0]["bad_rows"]) if res else 0
        if bad_rows > bad_rows_allowed:
            tmp_pq.unlink(missing_ok=True)
            raise ValueError(f"csv_rejects_exceeded:{bad_rows}>{bad_rows_allowed}")
        apply_default_file_mode(tmp_pq)
        os.replace(tmp_pq, out_pq)
    except BaseException:
        tmp_pq.unlink(missing_ok=True)
        raise

    return CsvStreamResult(
        silver_rows=silver_rows,
        bad_rows=bad_rows,
        header_rows=1 if eff_has_header else 0,
        banner_rows=eff_skip,
        raw_rows=silver_rows + bad_rows,
        columns=tuple(norm_cols),
        bad_rows_allowed=bad_rows_allowed,
    )


def concat_parquet_files_streaming(
    src_parquets: Sequence[Path],
    out_parquet: Path,
) -> int:
    """Combine identically-schema'd Parquets by streaming row groups (bounded RAM)."""
    out_pq = Path(out_parquet)
    out_pq.parent.mkdir(parents=True, exist_ok=True)
    if len(src_parquets) == 1:
        apply_default_file_mode(src_parquets[0])
        os.replace(src_parquets[0], out_pq)
        return int(pq.read_metadata(out_pq).num_rows)

    tmp_pq = out_pq.with_suffix(".parquet.tmp")
    total_rows = 0
    first_schema = pq.ParquetFile(src_parquets[0]).schema_arrow
    writer = pq.ParquetWriter(tmp_pq, first_schema, compression="zstd", compression_level=3)
    try:
        for sp in src_parquets:
            pf = pq.ParquetFile(sp)
            for rg_i in range(pf.num_row_groups):
                tbl = pf.read_row_group(rg_i)
                if tbl.schema != first_schema:
                    tbl = tbl.cast(first_schema)
                writer.write_table(tbl)
                total_rows += tbl.num_rows
    except BaseException:
        writer.close()
        tmp_pq.unlink(missing_ok=True)
        raise
    else:
        writer.close()
        apply_default_file_mode(tmp_pq)
        os.replace(tmp_pq, out_pq)
    return total_rows


def extract_crs_candidates(layer_meta: Mapping[str, Any]) -> list[str]:
    """Return ordered source CRS candidates for ``ST_Transform``, or ``[]`` when already WGS84."""
    primary = _extract_source_crs_from_meta(dict(layer_meta))
    if not primary:
        return []
    out = [primary]
    gfields = layer_meta.get("geometry_fields") or []
    if gfields and isinstance(gfields[0], dict):
        crs = gfields[0].get("crs")
        if isinstance(crs, dict):
            for k in ("proj4", "wkt"):
                v = str(crs.get(k) or "").strip()
                if v and v not in out:
                    out.append(v)
    return out


_CENSUS_FIPS_PAD_WIDTHS: dict[str, int] = {
    "STATEFP": 2,
    "COUNTYFP": 3,
    "TRACTCE": 6,
    "BLOCKCE": 4,
    "BLKGRPCE": 1,
    "ZCTA5CE": 5,
    "COUSUBFP": 5,
    "PLACEFP": 5,
}
_CENSUS_FIPS_COL_RE = re.compile(
    r"^(STATEFP|COUNTYFP|TRACTCE|BLOCKCE|BLKGRPCE|ZCTA5CE|COUSUBFP|PLACEFP)(?:\d{2})?$",
    re.IGNORECASE,
)
_NUMERIC_DUCKDB_TYPES: tuple[str, ...] = (
    "INT",
    "BIGINT",
    "SMALLINT",
    "TINYINT",
    "HUGEINT",
    "DECIMAL",
    "DOUBLE",
    "FLOAT",
)


def _census_fips_pack_expr(col_name: str, col_type: str) -> str:
    """Zero-pad numeric or digit-only string Census/FIPS fields inside ``struct_pack``."""
    ident = sql_ident(col_name)
    m = _CENSUS_FIPS_COL_RE.match(col_name.strip())
    if not m:
        return ident
    width = _CENSUS_FIPS_PAD_WIDTHS[m.group(1).upper()]
    ct = (col_type or "").upper()
    if any(tok in ct for tok in _NUMERIC_DUCKDB_TYPES):
        val_expr = f"CAST(TRY_CAST({ident} AS BIGINT) AS VARCHAR)"
        return (
            f"CASE WHEN TRY_CAST({ident} AS BIGINT) IS NULL THEN NULL "
            f"ELSE LPAD({val_expr}, CAST(GREATEST(length({val_expr}), {width}) AS INTEGER), '0') "
            f"END"
        )
    if "VARCHAR" in ct or "CHAR" in ct or "TEXT" in ct:
        trimmed = f"trim(CAST({ident} AS VARCHAR))"
        return (
            f"CASE WHEN {ident} IS NULL OR {trimmed} = '' THEN NULL "
            f"WHEN regexp_matches({trimmed}, '^[0-9]+$') "
            f"THEN LPAD({trimmed}, CAST(GREATEST(length({trimmed}), {width}) AS INTEGER), '0') "
            f"ELSE CAST({ident} AS VARCHAR) END"
        )
    return ident


def extract_df_gap_meta(df: pd.DataFrame | None) -> dict[str, Any]:
    """Extract gap metadata (transfer limit, ``source_gaps``, dropped empty geoms) from attrs."""
    if df is None:
        return {}
    out: dict[str, Any] = {}
    if df.attrs.get("exceeded_transfer_limit"):
        out["exceeded_transfer_limit"] = True
    gaps = df.attrs.get("source_gaps")
    if gaps:
        out["source_gaps"] = list(gaps) if isinstance(gaps, (list, tuple)) else [gaps]
    raw_dropped = df.attrs.get("dropped_empty_null_geometry_features")
    dropped_empty_geom = 0 if isinstance(raw_dropped, bool) else int(raw_dropped or 0)
    if dropped_empty_geom > 0:
        out["dropped_empty_null_geometry_features"] = dropped_empty_geom
    return out


def duckdb_spatial_to_geojson_parquet(
    gis_path: Path,
    out_parquet: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    visibility: ReceiptVisibility = "public",
    tmp_root: Path | None = None,
    memory_limit: str = "2GB",
    threads: int = 4,
    timeout: float = 600.0,
) -> int:
    """Unified DuckDB spatial reader with ``geometry_always_xy=true`` and WGS84 ``ST_Transform``."""
    src_lit = sql_literal(str(Path(gis_path).resolve()))
    meta_sql = (
        f"LOAD spatial;\nSET geometry_always_xy = true;\nSELECT * FROM ST_Read_Meta({src_lit});\n"
    )
    meta_rows = run_duckdb_json(meta_sql, timeout=120.0)
    if not meta_rows:
        raise RuntimeError(f"DuckDB ST_Read_Meta returned no metadata for {Path(gis_path).name}")

    raw_layers = meta_rows[0].get("layers") or []
    spatial_layers = [
        ly for ly in raw_layers if isinstance(ly, dict) and (ly.get("geometry_fields") or [])
    ]
    if not spatial_layers:
        raise RuntimeError(f"No spatial geometry layer found in {Path(gis_path).name}")

    owned_td: Path | None = None
    work_root = tmp_root
    if work_root is None:
        owned_td = Path(tempfile.mkdtemp(prefix="r2_spatial_"))
        work_root = owned_td

    layer_pqs: list[Path] = []
    spill_dir = Path(tempfile.mkdtemp(dir=work_root, prefix="duckdb_spill_"))
    try:
        for ly_idx, ly in enumerate(spatial_layers):
            ly_name = str(ly.get("name") or "")
            layer_arg = f", layer={sql_literal(ly_name)}" if ly_name else ""
            read_expr = f"ST_Read({src_lit}{layer_arg})"

            desc_rows = run_duckdb_json(
                "LOAD spatial;\n"
                "SET geometry_always_xy = true;\n"
                f"DESCRIBE SELECT * FROM {read_expr};\n",
                timeout=120.0,
            )
            if not desc_rows:
                continue

            geom_col = ""
            attr_cols: list[str] = []
            attr_types: dict[str, str] = {}
            for drow in desc_rows:
                cname = str(drow.get("column_name") or "")
                ctype = str(drow.get("column_type") or "").upper()
                if not geom_col and (ctype.startswith("GEOMETRY") or ctype == "WKB_BLOB"):
                    geom_col = cname
                elif ctype.startswith("GEOMETRY") or ctype in ("BLOB", "WKB_BLOB"):
                    continue
                elif cname.upper() == "OGC_FID":
                    continue
                else:
                    attr_cols.append(cname)
                    attr_types[cname] = ctype

            if not geom_col:
                continue

            if visibility == "public":
                pii_set = set(detect_pii_columns(attr_cols, entity_grain="public_facility"))
                kept_attrs = [c for c in attr_cols if c not in pii_set]
                if kept_attrs:
                    assert_entity_grain_pii_clean(
                        pd.DataFrame(columns=kept_attrs),
                        entity_grain="public_facility",
                        context=source_r2_key,
                    )
            else:
                kept_attrs = list(attr_cols)

            lower_attr_map = {c.lower(): c for c in kept_attrs}
            fid_col = next(
                (lower_attr_map[cand] for cand in _GIS_FEATURE_ID_CANDS if cand in lower_attr_map),
                None,
            )
            fid_expr = f"CAST(COALESCE({sql_ident(fid_col)}, '') AS VARCHAR)" if fid_col else "''"

            if kept_attrs:
                pack_items = ", ".join(
                    f"{sql_ident(c)} := {_census_fips_pack_expr(c, attr_types.get(c, ''))}"
                    for c in kept_attrs
                )
                if len(spatial_layers) > 1 and ly_name:
                    pack_items += f', "_gis_layer" := {sql_literal(ly_name)}'
                props_expr = f"CAST(to_json(struct_pack({pack_items})) AS VARCHAR)"
            elif len(spatial_layers) > 1 and ly_name:
                ly_lit = sql_literal(ly_name)
                props_expr = f'CAST(to_json(struct_pack("_gis_layer" := {ly_lit})) AS VARCHAR)'
            else:
                props_expr = "'{}'"

            crs_candidates = extract_crs_candidates(ly)
            attempts: list[str] = crs_candidates if crs_candidates else [""]
            g_ident = sql_ident(geom_col)
            name_h6 = hashlib.sha256(Path(gis_path).name.encode()).hexdigest()[:6]
            layer_pq = work_root / f"spatial_layer_{ly_idx}_{name_h6}.parquet"
            dst_lit = sql_literal(str(layer_pq.resolve()))

            last_err: Exception | None = None
            wrote_rows = 0
            for src_crs in attempts:
                if src_crs:
                    g_expr = (
                        f"CASE WHEN {g_ident} IS NULL OR ST_IsEmpty({g_ident}) THEN NULL "
                        f"ELSE ST_Transform(ST_Force2D({g_ident}), "
                        f"{sql_literal(src_crs)}, 'EPSG:4326', true) END"
                    )
                else:
                    g_expr = (
                        f"CASE WHEN {g_ident} IS NULL OR ST_IsEmpty({g_ident}) THEN NULL "
                        f"ELSE ST_Force2D({g_ident}) END"
                    )

                gt_u = "upper(CAST(ST_GeometryType(__g) AS VARCHAR))"
                copy_sql = (
                    bounded_duckdb_pragmas(
                        memory_limit=memory_limit,
                        threads=int(threads),
                        temp_directory=spill_dir,
                        preserve_insertion_order=False,
                        load_spatial=True,
                    )
                    + "COPY (\n"
                    f"  WITH src AS (SELECT * FROM {read_expr}),\n"
                    f"  norm AS (SELECT *, {g_expr} AS __g FROM src)\n"
                    "  SELECT\n"
                    f"    CAST({sql_literal(source_r2_key)} AS VARCHAR) AS source_r2_key,\n"
                    f"    CAST({sql_literal(source_sha256)} AS VARCHAR) AS source_sha256,\n"
                    "    CAST(ROW_NUMBER() OVER () - 1 AS BIGINT) AS feature_index,\n"
                    f"    CAST({fid_expr} AS VARCHAR) AS feature_id,\n"
                    "    CASE\n"
                    "      WHEN __g IS NULL OR ST_IsEmpty(__g) THEN ''\n"
                    f"      WHEN {gt_u} = 'POINT' THEN 'Point'\n"
                    f"      WHEN {gt_u} = 'LINESTRING' THEN 'LineString'\n"
                    f"      WHEN {gt_u} = 'POLYGON' THEN 'Polygon'\n"
                    f"      WHEN {gt_u} = 'MULTIPOINT' THEN 'MultiPoint'\n"
                    f"      WHEN {gt_u} = 'MULTILINESTRING' THEN 'MultiLineString'\n"
                    f"      WHEN {gt_u} = 'MULTIPOLYGON' THEN 'MultiPolygon'\n"
                    f"      WHEN {gt_u} = 'GEOMETRYCOLLECTION' THEN 'GeometryCollection'\n"
                    "      ELSE CAST(ST_GeometryType(__g) AS VARCHAR)\n"
                    "    END AS geometry_type,\n"
                    "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                    "ELSE CAST(ST_XMin(__g) AS DOUBLE) END AS lon_min,\n"
                    "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                    "ELSE CAST(ST_YMin(__g) AS DOUBLE) END AS lat_min,\n"
                    "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                    "ELSE CAST(ST_XMax(__g) AS DOUBLE) END AS lon_max,\n"
                    "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                    "ELSE CAST(ST_YMax(__g) AS DOUBLE) END AS lat_max,\n"
                    "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                    "ELSE CAST(ST_X(ST_Centroid(__g)) AS DOUBLE) END AS centroid_lon,\n"
                    "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN NULL::DOUBLE "
                    "ELSE CAST(ST_Y(ST_Centroid(__g)) AS DOUBLE) END AS centroid_lat,\n"
                    "    CAST(\n"
                    "      CASE\n"
                    "        WHEN __g IS NULL OR ST_IsEmpty(__g) THEN FALSE\n"
                    "        ELSE (\n"
                    "          ST_XMin(__g) BETWEEN -180.0 AND 180.0\n"
                    "          AND ST_XMax(__g) BETWEEN -180.0 AND 180.0\n"
                    "          AND ST_YMin(__g) BETWEEN -90.0 AND 90.0\n"
                    "          AND ST_YMax(__g) BETWEEN -90.0 AND 90.0\n"
                    "        )\n"
                    "      END AS BOOLEAN\n"
                    "    ) AS coords_valid,\n"
                    f"    CAST({props_expr} AS VARCHAR) AS properties_json,\n"
                    "    CASE WHEN __g IS NULL OR ST_IsEmpty(__g) THEN '{}' "
                    "ELSE CAST(ST_AsGeoJSON(__g) AS VARCHAR) END AS geometry_json\n"
                    "  FROM norm\n"
                    f") TO {dst_lit} (FORMAT PARQUET, COMPRESSION ZSTD);\n"
                    f"SELECT COUNT(*) AS n FROM read_parquet({dst_lit});\n"
                )
                try:
                    res = run_duckdb_json(copy_sql, timeout=timeout)
                    wrote_rows = int(res[0]["n"]) if res else 0
                    last_err = None
                    break
                except Exception as exc:
                    layer_pq.unlink(missing_ok=True)
                    last_err = exc
                    continue

            if last_err is not None:
                raise RuntimeError(
                    f"DuckDB spatial ST_Transform failed for {Path(gis_path).name}: "
                    f"{redact_error(last_err)}"
                ) from last_err
            if wrote_rows > 0:
                layer_pqs.append(layer_pq)
            else:
                layer_pq.unlink(missing_ok=True)

        if not layer_pqs:
            return 0
        return concat_parquet_files_streaming(layer_pqs, out_parquet)
    finally:
        for lp in layer_pqs:
            lp.unlink(missing_ok=True)
        shutil.rmtree(spill_dir, ignore_errors=True)
        if owned_td is not None:
            shutil.rmtree(owned_td, ignore_errors=True)


def stamp_silver_receipt_v2(
    parquet_path: Path,
    *,
    source_urls: Sequence[str],
    entity_grain: Any,
    raw_sha256: str | Mapping[str, str] | None = None,
    excluded_input_sha256: Mapping[str, str] | None = None,
    excluded_input_reasons: Mapping[str, str] | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    visibility: ReceiptVisibility = "public",
    parser_version: str = PARSER_VERSION,
    adapter_id: str = "",
    conservation: Mapping[str, Any] | None = None,
    silver_r2_key: str | None = None,
    enclave_classification: str | None = None,
) -> tuple[Path, Path]:
    """Stamp a unified ``silver_receipt.v2`` sidecar, preserving ``silver_prefix`` for private."""
    merged_extra = dict(extra_meta or {})
    if visibility == "private":
        merged_extra["enclave_classification"] = ENCLAVE_CLASSIFICATION
        merged_extra["silver_prefix"] = PRIVATE_SILVER_PREFIX
    pq_p, rec_p = stamp_parquet_receipt(
        parquet_path,
        source_urls=source_urls,
        entity_grain=entity_grain,
        tier="C",
        raw_sha256=raw_sha256,
        excluded_input_sha256=excluded_input_sha256,
        excluded_input_reasons=excluded_input_reasons,
        extra_meta=merged_extra,
        visibility=visibility,
        parser_version=parser_version,
        adapter_id=adapter_id,
        conservation=conservation,
        silver_r2_key=silver_r2_key,
        enclave_classification=enclave_classification,
    )
    if visibility == "private":
        # Preserve legacy top-level silver_prefix expected by enclave consumers/tests.
        payload = json.loads(rec_p.read_text(encoding="utf-8"))
        if payload.get("silver_prefix") != PRIVATE_SILVER_PREFIX:
            payload["silver_prefix"] = PRIVATE_SILVER_PREFIX
            write_text_atomic(json.dumps(payload, indent=2, sort_keys=True) + "\n", rec_p)
    return pq_p, rec_p


def emit_census_cd_pl_zip_parquets(
    zip_path: Path,
    *,
    out_dir: Path,
    file_prefix: str,
    silver_dir_prefix: str,
    source_r2_key: str,
    source_sha256: str,
    source_urls: Sequence[str],
    raw_sha256: str | Mapping[str, str] | None,
    visibility: ReceiptVisibility = "public",
    entity_grain: Any = "voter_aggregate",
    adapter_id: str = "census_cd_pl_zip",
    parser_version: str = PARSER_VERSION,
    extra_meta_base: Mapping[str, Any] | None = None,
    memory_limit: str = "1GB",
    threads: int = 2,
) -> tuple[list[tuple[Path, Path, str, dict[str, Any]]], dict[str, Any]]:
    """Run ``stream_census_cd_pl_zip_duckdb`` and emit all segment Parquets with v2 receipts."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[tuple[Path, Path, str, dict[str, Any]]] = []
    with tempfile.TemporaryDirectory(dir=out_dir.parent, prefix="census_cd_pl_") as seg_td:
        stream_res = stream_census_cd_pl_zip_duckdb(
            zip_path,
            out_dir=Path(seg_td),
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            memory_limit=memory_limit,
            threads=threads,
        )
        total_members = int(stream_res["archive_members_total"])
        ingested_members = int(stream_res["archive_members_ingested"])
        skipped_members = int(stream_res["archive_members_skipped"])
        skipped_summary = [
            f"{s.get('member', '')}:{s.get('reason', '')}"[:120]
            for s in (stream_res.get("skipped_members") or [])[:20]
        ]
        for item in stream_res["outputs"]:
            seg_pq = Path(item["parquet_path"])
            seg_id = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(item["segment_id"]))
            seg_label = "geo" if item.get("is_geo") else seg_id
            fname = f"{file_prefix}__{seg_label}.parquet"
            dest_pq = out_dir / fname
            silver_key = f"{silver_dir_prefix.rstrip('/')}/{fname}"
            apply_default_file_mode(seg_pq)
            os.replace(seg_pq, dest_pq)
            row_count = int(item["row_count"])
            conservation = {
                "raw_rows": row_count,
                "silver_rows": row_count,
                "banner_rows": 0,
                "header_rows": 0,
                "footer_rows": 0,
                "blank_rows": 0,
                "bad_rows": 0,
                "archive_members_total": total_members,
                "archive_members_ingested": ingested_members,
                "archive_members_skipped": skipped_members,
                "skipped_members_summary": skipped_summary,
            }
            meta = {
                **dict(extra_meta_base or {}),
                **dict(item.get("extra_meta") or {}),
                "source_member": str(item["member"]),
                "segment_id": str(item["segment_id"]),
                "is_geo": bool(item.get("is_geo")),
                "archive_members_total": total_members,
                "archive_members_ingested": ingested_members,
                "archive_members_skipped": skipped_members,
                "member_conservation_ok": bool(stream_res["member_conservation_ok"]),
                "detected_encoding": str(item.get("detected_encoding") or ""),
                "extractor": "stream_census_cd_pl_zip_duckdb",
            }
            pq_p, rec_p = stamp_silver_receipt_v2(
                dest_pq,
                source_urls=source_urls,
                entity_grain=entity_grain,
                raw_sha256=raw_sha256,
                extra_meta=meta,
                visibility=visibility,
                parser_version=parser_version,
                adapter_id=adapter_id,
                conservation=conservation,
                silver_r2_key=silver_key,
            )
            results.append((pq_p, rec_p, silver_key, item))
    return results, stream_res


def sniff_cvr_format_from_lines(lines: Sequence[str], *, r2_key: str = "") -> tuple[str, str]:
    """Re-sniff downloaded CVR header lines at intake time -> ``(vendor_format, delimiter)``."""
    vfmt, eff_delim = sniff_cvr_vendor_and_delimiter(lines, r2_key=r2_key)
    if vfmt != "ess_cvr_csv":
        return vfmt, eff_delim
    non_empty = [ln[:16_384] for ln in lines[:12] if ln.strip()][:8]
    if is_dominion_4row_header_lines(lines, delimiter=eff_delim):
        return "dominion_csv_4row", eff_delim
    head = "\n".join(non_empty)
    probe = probe_csv_dialect_and_header(head, r2_key=r2_key)
    delim = probe.delimiter or eff_delim or ","
    if probe.vendor_hint == "dominion_csv_4row" or probe.header_row_span >= 3:
        return "dominion_csv_4row", delim
    return "ess_cvr_csv", delim


def sniff_cvr_zip_vendor_format(
    zip_path_or_bytes: Path | bytes,
    *,
    _depth: int = 0,
    _max_depth: int = 2,
) -> str:
    """Re-sniff CVR archive member contents at intake time (ignores stale ``vendor_hint``)."""
    import zipfile

    try:
        with ExitStack() as stack:
            if isinstance(zip_path_or_bytes, (bytes, bytearray)):
                raw_z = bytes(zip_path_or_bytes)
                if raw_z[:2] == b"\x1f\x8b":
                    raw_z = _decompress_member_bytes(
                        raw_z,
                        max_bytes=MAX_ZIP_GZ_UNCOMPRESSED_BYTES,
                        context="sniff_cvr_zip",
                    )
                zf = stack.enter_context(zipfile.ZipFile(io.BytesIO(raw_z), "r"))
            else:
                eff_zip = stack.enter_context(open_zip_or_zip_gz(Path(zip_path_or_bytes)))
                zf = stack.enter_context(zipfile.ZipFile(eff_zip, "r"))
            names = [
                n
                for n in zf.namelist()
                if not n.endswith("/")
                and not n.lower().startswith("__macosx/")
                and not n.replace("\\", "/").rsplit("/", 1)[-1].startswith("._")
            ]
            low_names = [n.lower() for n in names]
            if any(n.endswith("manifest.json") or n.endswith("cvrexport.json") for n in low_names):
                return "dominion_json_cvr"
            if any(n.endswith(".xml") for n in low_names):
                return "hart_or_nist_xml"
            delim_names = [
                n
                for n in names
                if n.lower().endswith((".csv", ".tsv", ".txt", ".csv.gz", ".csv.bz2"))
            ]
            for name in delim_names[:15]:
                try:
                    sample = read_zip_member_head_bytes(zf, name)
                    txt = decode_text_bytes(sample)
                    vfmt, _ = sniff_cvr_format_from_lines(
                        txt.splitlines(keepends=True), r2_key=name
                    )
                    if vfmt in (
                        "dominion_csv_4row",
                        "clearballot_csv",
                        "clearballot_2row_csv",
                        "dominion_long_csv",
                        "hart_tx_5col_csv",
                    ):
                        return vfmt
                except Exception:
                    continue
            # Peek up to 3 nested ZIPs (filter by .zip BEFORE slicing!; bounded depth).
            if _depth < _max_depth:
                nested_zips = [n for n in names if n.lower().endswith(".zip")]
                for name in nested_zips[:3]:
                    try:
                        info = zf.getinfo(name)
                        if info.file_size <= 64 * 1024 * 1024:
                            nested_vfmt = sniff_cvr_zip_vendor_format(
                                zf.read(name),
                                _depth=_depth + 1,
                                _max_depth=_max_depth,
                            )
                            if nested_vfmt != "ess_cvr_csv":
                                return nested_vfmt
                    except Exception:
                        continue
            if any(n.endswith(".json") for n in low_names):
                return "dominion_json_cvr"
    except (zipfile.BadZipFile, OSError, ValueError):
        pass
    return "ess_cvr_csv"


def build_pdf_source_urls(
    source_keys: Iterable[str],
    *,
    bucket: str,
    limit: int = 200,
) -> list[str]:
    """Deduplicate archive-level ``raw/...`` source URLs before bounding to ``limit``."""
    base_keys = sorted({str(k).split("::", 1)[0] for k in source_keys if str(k).strip()})
    return [f"r2://{bucket}/{bk}" for bk in base_keys[:limit]]


def merge_pdf_receipt_shas(
    existing_parquet_path: Path,
    pdf_results: Sequence[Any],
    retained_keys: Collection[str] | None = None,
    *,
    resume: bool,
    fallback_df: pd.DataFrame | None = None,
) -> dict[str, str]:
    """Merge frame digests, prior receipt ``raw_sha256``, and new PDFs across ``--resume``."""
    merged: dict[str, str] = {}
    if resume and fallback_df is not None and not fallback_df.empty:
        if {"source_r2_key", "source_sha256"}.issubset(fallback_df.columns):
            pairs = (
                fallback_df[["source_r2_key", "source_sha256"]]
                .dropna()
                .drop_duplicates("source_r2_key")
            )
            for rk, sha in zip(
                pairs["source_r2_key"].astype(str),
                pairs["source_sha256"].astype(str),
                strict=False,
            ):
                if rk and sha:
                    merged[rk] = sha
    if resume:
        rp = receipt_path_for(existing_parquet_path)
        if rp.is_file():
            try:
                prior = json.loads(rp.read_text(encoding="utf-8")).get("raw_sha256")
                if isinstance(prior, Mapping):
                    merged.update({str(k): str(v) for k, v in prior.items() if k and v})
            except Exception:
                pass
    for r in pdf_results:
        rk = str(r.summary.get("source_r2_key") or "")
        sha = str(r.summary.get("source_sha256") or "")
        if rk and sha:
            merged[rk] = sha
    if retained_keys is not None:
        retained_set = set(retained_keys)
        return {k: v for k, v in merged.items() if k in retained_set}
    return merged


def compact_census_cd_segments(
    stage_dirs: Sequence[Path],
    out_dir: Path,
    *,
    bucket: str = "eavs-clc-raw",
    memory_limit: str = "2GB",
    threads: int = 2,
    compression_level: int = 3,
) -> dict[str, Any]:
    """Compact state-by-segment Census CD/PL Parquets into national named segment Parquets.

    Groups all staged Census CD118/CD119 shards by ``(congress_vintage, segment_label)``,
    renames any legacy ``column00..columnN`` columns to official ``geo2020`` /
    ``FILEID..LOGRECNO + segNN_cXXX`` names, sorts by ``(STUSAB, LOGRECNO)``, verifies
    exact row conservation per group, and writes ``census_2020_{congress}__{seg}.parquet`` +
    merged ``silver_receipt.v2`` receipts into ``out_dir``.
    """

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    grouped: dict[tuple[str, str], list[tuple[Path, dict[str, Any]]]] = {}
    for sd in stage_dirs:
        sd_path = Path(sd)
        search_root = (
            sd_path / "silver" / "v1" / "tabular"
            if (sd_path / "silver" / "v1" / "tabular").is_dir()
            else sd_path
        )
        if not search_root.is_dir():
            continue
        for pq_path in sorted(search_root.glob("*.parquet")):
            if pq_path.name.startswith("_"):
                continue
            rec_path = receipt_path_for(pq_path)
            if not rec_path.is_file():
                continue
            try:
                rec = json.loads(rec_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            extra = rec.get("extra_meta") or {}
            if (
                str(rec.get("adapter_id") or "") != "census_cd_pl_zip"
                and str(extra.get("archive_kind") or "") != "census_cd_pl_zip"
            ):
                continue
            cong = str(extra.get("congress_vintage") or "").strip().lower()
            if not cong:
                mem = str(extra.get("source_member") or "").lower()
                if "cd18" in mem or "cd118" in pq_path.name.lower():
                    cong = "cd118"
                elif "cd19" in mem or "cd119" in pq_path.name.lower():
                    cong = "cd119"
                else:
                    cong = "pl94_171"
            is_geo = bool(extra.get("is_geo"))
            seg_id = str(extra.get("segment_id") or ("geo2020" if is_geo else "")).strip()
            seg_label = "geo" if is_geo else (seg_id or pq_path.stem.split("__")[-1])
            grouped.setdefault((cong, seg_label), []).append((pq_path, rec))

    if not grouped:
        raise FileNotFoundError("No staged Census CD/PL Parquets found across stage_dirs.")

    outputs: list[dict[str, Any]] = []
    total_input_files = 0
    total_input_rows = 0
    total_output_rows = 0

    for (cong, seg_label), items in sorted(grouped.items()):
        pq_paths = [p for p, _ in items]
        first_schema = pq.read_schema(pq_paths[0])
        first_cols = list(first_schema.names)
        is_geo = seg_label == "geo"
        seg_id = "geo2020" if is_geo else seg_label
        target_names = census_segment_column_names(
            len(first_cols), is_geo=is_geo, segment_id=seg_id
        )
        if not target_names:
            target_names = first_cols
        for p in pq_paths[1:]:
            cols_p = list(pq.read_schema(p).names)
            if cols_p != first_cols:
                raise ValueError(
                    f"Schema mismatch in Census compaction ({cong}, {seg_label}): "
                    f"{p.name} cols={len(cols_p)} != {pq_paths[0].name} cols={len(first_cols)}"
                )

        input_rows = 0
        raw_shas: dict[str, str] = {}
        urls_set: set[str] = set()
        src_groups: set[str] = set()
        members_total = 0
        members_ingested = 0
        members_skipped = 0
        for p, rec in items:
            meta = pq.read_metadata(p)
            input_rows += int(meta.num_rows)
            r_raw = rec.get("raw_sha256")
            if isinstance(r_raw, Mapping):
                raw_shas.update({str(k): str(v) for k, v in r_raw.items() if k and v})
            for u in rec.get("source_urls") or ():
                if u:
                    urls_set.add(str(u))
            em = rec.get("extra_meta") or {}
            if em.get("source_group"):
                src_groups.add(str(em["source_group"]))
            cons = rec.get("conservation") or {}
            members_total += int(
                cons.get("archive_members_total") or em.get("archive_members_total") or 0
            )
            members_ingested += int(
                cons.get("archive_members_ingested") or em.get("archive_members_ingested") or 0
            )
            members_skipped += int(
                cons.get("archive_members_skipped") or em.get("archive_members_skipped") or 0
            )

        out_fname = f"census_2020_{cong}__{seg_label}.parquet"
        dest_pq = out_dir / out_fname
        silver_key = f"silver/v1/tabular/{out_fname}"
        select_exprs = [
            f"{sql_ident(src_c)} AS {sql_ident(dst_c)}"
            for src_c, dst_c in zip(first_cols, target_names, strict=True)
        ]
        order_cols = [c for c in ("STUSAB", "LOGRECNO") if c in target_names]
        order_sql = f" ORDER BY {', '.join(sql_ident(c) for c in order_cols)}" if order_cols else ""
        src_list_sql = "[" + ", ".join(sql_literal(str(p.resolve())) for p in pq_paths) + "]"

        with tempfile.TemporaryDirectory(dir=out_dir, prefix="census_compact_") as td:
            tmp_pq = Path(td) / out_fname
            with open_bounded_duckdb(
                memory_limit=memory_limit,
                threads=int(threads),
                max_temp_directory_size="16GB",
                preserve_insertion_order=False,
                spill_prefix="spill_",
                spill_parent=Path(td),
            ) as con:
                con.execute(
                    f"COPY (\n"
                    f"  SELECT {', '.join(select_exprs)}\n"
                    f"  FROM read_parquet({src_list_sql}, union_by_name = true)\n"
                    f"  {order_sql}\n"
                    f") TO {sql_literal(str(tmp_pq.resolve()))} (\n"
                    f"  FORMAT PARQUET,\n"
                    f"  COMPRESSION ZSTD,\n"
                    f"  COMPRESSION_LEVEL {int(compression_level)}\n"
                    f");\n"
                )
            apply_default_file_mode(tmp_pq)
            out_meta = pq.read_metadata(tmp_pq)
            out_rows = int(out_meta.num_rows)
            if out_rows != input_rows:
                raise RuntimeError(
                    f"Census compaction row conservation mismatch for ({cong}, {seg_label}): "
                    f"out={out_rows} != in={input_rows}"
                )
            os.replace(tmp_pq, dest_pq)
        source_urls = sorted(urls_set) or [f"r2://{bucket}/{k}" for k in sorted(raw_shas)]
        stamp_silver_receipt_v2(
            dest_pq,
            source_urls=source_urls,
            entity_grain="voter_aggregate",
            raw_sha256=raw_shas,
            extra_meta={
                "family": "tabular",
                "archive_kind": "census_cd_pl_zip",
                "census_vintage": "2020",
                "congress_vintage": cong,
                "segment_id": seg_id,
                "is_geo": is_geo,
                "has_das_noise": True,
                "source_group": sorted(src_groups)[0]
                if len(src_groups) == 1
                else f"decennial_2020_cd/{cong}",
                "source_file_count": len(pq_paths),
                "compacted_from_shards": len(pq_paths),
                "archive_members_total": members_total or len(pq_paths),
                "archive_members_ingested": members_ingested or len(pq_paths),
                "archive_members_skipped": members_skipped,
                "member_conservation_ok": members_skipped == 0,
                "extractor": "compact_census_cd_segments",
            },
            visibility="public",
            parser_version=adapter_parser_version("census_cd_pl_zip"),
            adapter_id="census_cd_pl_zip",
            conservation={
                "raw_rows": out_rows,
                "silver_rows": out_rows,
                "banner_rows": 0,
                "header_rows": 0,
                "footer_rows": 0,
                "blank_rows": 0,
                "bad_rows": 0,
                "archive_members_total": members_total or len(pq_paths),
                "archive_members_ingested": members_ingested or len(pq_paths),
                "archive_members_skipped": members_skipped,
            },
            silver_r2_key=silver_key,
        )
        total_input_files += len(pq_paths)
        total_input_rows += input_rows
        total_output_rows += out_rows
        outputs.append(
            {
                "congress_vintage": cong,
                "segment_label": seg_label,
                "parquet_path": str(dest_pq),
                "silver_r2_key": silver_key,
                "input_shards": len(pq_paths),
                "row_count": out_rows,
                "col_count": len(target_names),
                "size_bytes": int(dest_pq.stat().st_size),
            }
        )

    return {
        "compacted_groups": len(outputs),
        "total_input_shards": total_input_files,
        "total_input_rows": total_input_rows,
        "total_output_rows": total_output_rows,
        "outputs": outputs,
    }
