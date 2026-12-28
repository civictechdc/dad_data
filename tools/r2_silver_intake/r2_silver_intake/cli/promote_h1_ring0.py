#!/usr/bin/env python3
"""W5-H1 Zero-Reparse Enclave Promoter & Pre-Normalized Parquet Ring-0 Unifier.

Provides two auditable, fail-closed subcommands:
1. ``promote-enclave``: Inspects ``silver_private_catalog.v1.json`` artifacts, excludes
   superseded P.L. 94-171 geo headers, hard-blocked individual voter/filer paths, and
   capped NY Socrata finance duplicates, screens bounded samples for individual PII / SSNs,
   routes headerless / subtotal-polluted / public-P0-failing artifacts to ``needs_reparse``,
   gap-tags legitimate Socrata 1,000-row and ArcGIS 2,000-row transfer caps, and stages
   verified zero-PII artifacts + sanitized Ring-0 ``silver_receipt.v2`` files under
   ``<out-stage>/silver/v1/<family>/``.
2. ``index-pre-normalized``: Indexes ``route == "skip_already_parquet"`` Parquets from
   ``schema_catalog.parquet`` (reusing verified local corpora files before touching R2),
   enforces fail-closed PII, hard-path, and ``k >= 11`` small-cell disclosure gates, and
   emits ``eavs_pre_normalized_parquets.v1`` for Ring-0 catalog unification.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
import urllib.error

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    MAX_SINGLE_PUT_BYTES,
    R2Client,
    assert_no_private_leaks,
    extract_receipt_shas,
    load_r2_token,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._runner_common import (
    resolve_canonical_header_override,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
    _is_derived_count_column,
    _is_headerless_data_as_header,
    _is_string_like_arrow_type,
    _small_cell_mask_and_array,
    audit_silver_directory,
)
from r2_silver_intake.cli.normalize_r2_silver import _PROVENANCE_COLS
from r2_silver_intake.cli.probe_r2_archive import resolve_local_asset_path
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION, _emit_receipt_v2, receipt_path_for
from r2_silver_intake.compression_utils import decompress_member_bytes
from r2_silver_intake.intake.adapters.geojson import (
    extract_geojson_crs,
    parse_geojson_features,
    reproject_geojson_geometries_duckdb,
)
from r2_silver_intake.intake.adapters.json_structured import (
    classify_json_payload,
    parse_esri_json_to_geojson_df,
)
from r2_silver_intake.intake.adapters.tabular import (
    _DIM_COL_NAME_RE,
    _SYNTH_HEADER_RE,
    drop_subtotal_rows,
    is_placeholder_header,
    subtotal_row_mask,
)
from r2_silver_intake.intake.pii_policy import (
    _SSN_VALUE_RE,
    PRIVATE_RESTRICTED_LICENSE,
    has_individual_pii,
    is_path_hard_blocked,
)
from r2_silver_intake.intake.writers import (
    sanitize_excluded_input_reasons,
    sanitize_excluded_input_sha256,
)
from r2_silver_intake.io_utils import write_parquet_atomic, write_text_atomic

PROMOTER_VERSION = "w5_h1_promoter@1.0.0"
PRE_NORMALIZED_SCHEMA_VERSION = "eavs_pre_normalized_parquets.v1"
H1_REPORT_SCHEMA_VERSION = "eavs_h1_promotion_report.v1"
H1_NEEDS_REPARSE_SCHEMA_VERSION = "eavs_h1_needs_reparse.v1"

DEFAULT_SUBTOTAL_SCAN_ROWS = 100_000
DEFAULT_PROMOTE_SAMPLE_ROWS = 500
DEFAULT_INDEX_SAMPLE_ROWS = 200
DEFAULT_K11_THRESHOLD = 11
DEFAULT_K11_MAX_SCAN_BYTES = 200 * 1024 * 1024
DEFAULT_COMPACT_MAX_BYTES = 180 * 1024 * 1024
DEFAULT_RECEIPT_MAX_BYTES = 512 * 1024
_R2_URL_RE = re.compile(r"^r2://[^/]+/(.+)$")

_SHA256_LOWER_HEX_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_PL94_171_GEO_RE = re.compile(r"precinct_block_weigh.*2020_pl", re.IGNORECASE)
_NY_SOCRATA_FINANCE_CAP_RE = re.compile(
    r"(?:5d_finance_weather_n_4j2b_6a2j|d2_finance_election__dqit_zt74|"
    r"4j2b[-_]6a2j|7x2g[-_]h32p|e9ss[-_]239a|dqit[-_]zt74)",
    re.IGNORECASE,
)
_SOCRATA_HINT_RE = re.compile(
    r"(?:socrata|/resource/|[\-_][a-z0-9]{4}[-_][a-z0-9]{4}(?:[\-_.]|$)|\.json(?:\.gz)?$)",
    re.IGNORECASE,
)
_ARCGIS_HINT_RE = re.compile(
    r"(?:arcgis|featureserver|mapserver|\.esri\.json|\.geojson|esri_json)",
    re.IGNORECASE,
)
_NYC_EDLEVEL_RE = re.compile(r"edlevel", re.IGNORECASE)

_COMPACTABLE_SERIES_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("media_nyt_precinct", re.compile(r"media_nyt_precinct", re.IGNORECASE)),
    ("rdh_list", re.compile(r"rdh_list", re.IGNORECASE)),
)

_PRE_AGG_PUBLIC_SUFFIXES: tuple[str, ...] = (
    "_public_k11.parquet",
    "_agg.parquet",
    "_summary.parquet",
    "_county.parquet",
    "_costs.parquet",
    "_path_index.parquet",
    "_missing_pollbooks.parquet",
    "_churn_k11.parquet",
)
_K11_DISCLOSURE_SUFFIXES: tuple[str, ...] = (
    "_public_k11.parquet",
    "_churn_k11.parquet",
    "_k11.parquet",
)

_PUBLIC_AUDIT_PII_OR_LEAK_GATES: frozenset[str] = frozenset(
    {
        "pii_column_gate",
        "ssn_pattern_in_values",
        "private_restricted_license_leak",
        "mislabel_or_manual_quarantine_leak",
        "tabular_ballot_level_cvr_leak",
        "cvr_ballot_level_column_leak",
        "private_enclave_leak_in_public",
    }
)

_STRIP_RECEIPT_TOP_KEYS: frozenset[str] = frozenset(
    {
        "enclave_classification",
        "silver_prefix",
        "local_path",
        "output_path",
        "parquet_path",
        "stage_dir",
    }
)

_PUBLIC_FORBIDDEN_EXCLUDED_TOKENS: tuple[str, ...] = (
    PRIVATE_RESTRICTED_LICENSE.lower(),
    "silver_private",
    ENCLAVE_CLASSIFICATION.lower(),
    "private_enclave_restricted",
)
_PURE_NUMERIC_STR_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")


class _EnclaveParquetDownloadError(RuntimeError):
    """Raised when downloading or verifying the enclave Parquet itself fails."""


class _EnclaveReceiptMissingError(FileNotFoundError):
    """Raised when the sibling enclave .sha256.json receipt is missing."""


class _EnclaveReceiptInvalidError(ValueError):
    """Raised when the sibling enclave .sha256.json receipt is malformed."""


def _is_r2_not_found_error(exc: BaseException) -> bool:
    if isinstance(exc, FileNotFoundError):
        return True
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
        return True
    resp = getattr(exc, "response", None)
    if resp is not None and getattr(resp, "status_code", None) == 404:
        return True
    return False


def _has_forbidden_private_token(text: str) -> bool:
    low = text.lower()
    return any(tok in low for tok in _PUBLIC_FORBIDDEN_EXCLUDED_TOKENS)


def _redact_private_detail(
    text: str,
    *,
    max_len: int = 200,
    fallback: str = "Artifact failed private-path or secret leak sanitization check (redacted).",
) -> str:
    """Ensure diagnostic detail strings never echo forbidden host paths into reports."""
    clipped = str(text)[:max_len]
    try:
        assert_no_private_leaks(clipped, label="detail")
    except ValueError:
        return fallback
    return clipped


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _link_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _sample_parquet_rows(pf: pq.ParquetFile, max_rows: int) -> list[dict[str, Any]]:
    """Stream up to ``max_rows`` dicts from ``pf`` without loading the entire file."""
    total_rows = int(pf.metadata.num_rows)
    if total_rows <= 0 or max_rows <= 0:
        return []
    out: list[dict[str, Any]] = []
    for batch in pf.iter_batches(batch_size=min(max_rows, 512)):
        for row in batch.to_pylist():
            out.append(row)
            if len(out) >= max_rows:
                return out
    return out


def _scan_sample_for_ssn_columns(sample_rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return sorted column names whose sampled values match ``_SSN_VALUE_RE``."""
    hits: list[str] = []
    seen: set[str] = set()
    for row in sample_rows:
        for k, val in row.items():
            if val is None:
                continue
            if isinstance(val, (str, bytes)) or not isinstance(val, (bool, int, float)):
                text = val.decode("utf-8", errors="ignore") if isinstance(val, bytes) else str(val)
                if _SSN_VALUE_RE.search(text):
                    ks = str(k)
                    if ks not in seen:
                        seen.add(ks)
                        hits.append(ks)
    return sorted(hits)


def _extract_parquet_source_keys_and_shas(
    pf: pq.ParquetFile, max_keys: int = 2000
) -> tuple[list[str], dict[str, str]]:
    """Stream unique ``source_r2_key`` and optional ``source_sha256`` pairs from a Parquet file."""
    col_names = list(pf.schema_arrow.names)
    src_col = next((c for c in ("source_r2_key", "_source_r2_key") if c in col_names), None)
    if src_col is None or int(pf.metadata.num_rows) <= 0:
        return [], {}
    sha_col = next((c for c in ("source_sha256", "_source_sha256") if c in col_names), None)
    seen: set[str] = set()
    shas: dict[str, str] = {}
    cols = [src_col, sha_col] if sha_col is not None else [src_col]
    for batch in pf.iter_batches(columns=cols, batch_size=262_144):
        if sha_col is None:
            for val in batch.column(0).unique().to_pylist():
                if val:
                    seen.add(str(val))
                    if len(seen) >= max_keys:
                        return sorted(seen), shas
        else:
            rks = batch.column(0).to_pylist()
            svals = batch.column(1).to_pylist()
            for rk_v, sha_v in zip(rks, svals, strict=True):
                if not rk_v:
                    continue
                rk_s = str(rk_v).strip()
                if not rk_s:
                    continue
                seen.add(rk_s)
                if sha_v and rk_s not in shas:
                    s_low = str(sha_v).strip().lower()
                    if _SHA256_LOWER_HEX_RE.match(s_low):
                        shas[rk_s] = s_low
                if len(seen) >= max_keys:
                    return sorted(seen), shas
    return sorted(seen), shas


def _extract_parquet_source_keys(pf: pq.ParquetFile, max_keys: int = 2000) -> list[str]:
    """Stream unique ``source_r2_key`` / ``_source_r2_key`` values from a Parquet file."""
    keys, _ = _extract_parquet_source_keys_and_shas(pf, max_keys=max_keys)
    return keys


def _extract_r2_key_from_url(url: str) -> str | None:
    m = _R2_URL_RE.match(str(url or "").strip())
    if not m:
        return None
    key = m.group(1).strip().lstrip("/")
    if not key or "silver_private" in key.lower():
        return None
    return key


def _extract_receipt_raw_keys_and_shas(
    receipt: Mapping[str, Any] | None,
    catalog_raw_keys: Sequence[str] = (),
    parquet_source_keys: Sequence[str] = (),
) -> tuple[list[str], dict[str, str]]:
    """Collect deduplicated raw R2 keys and ``{raw_r2_key: sha256}`` map from receipt + catalog."""
    raw_shas: dict[str, str] = {}
    keys: set[str] = {str(k).strip() for k in catalog_raw_keys if str(k).strip()}
    keys.update(str(k).strip() for k in parquet_source_keys if str(k).strip())

    if isinstance(receipt, Mapping):
        for field_name in ("raw_sha256", "raw_input_sha256"):
            raw_map = receipt.get(field_name)
            if isinstance(raw_map, Mapping):
                for rk, sha in raw_map.items():
                    rk_s = str(rk).strip()
                    if rk_s and "silver_private" not in rk_s.lower():
                        keys.add(rk_s)
                        if isinstance(sha, str) and sha.strip():
                            raw_shas[rk_s] = sha.strip().lower()
        extra = receipt.get("extra_meta")
        if isinstance(extra, Mapping):
            single = extra.get("source_r2_key")
            if isinstance(single, str) and single.strip():
                keys.add(single.strip())
            many = extra.get("source_r2_keys")
            if isinstance(many, (list, tuple)):
                keys.update(str(k).strip() for k in many if str(k).strip())

    clean_keys = sorted(k for k in keys if k and "silver_private" not in k.lower())
    clean_shas = {k: raw_shas[k] for k in sorted(raw_shas)}
    return clean_keys, clean_shas


def _infer_source_group(
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    receipt: Mapping[str, Any] | None,
    schema_lookup: Mapping[str, Mapping[str, Any]],
) -> str:
    if isinstance(receipt, Mapping):
        extra = receipt.get("extra_meta")
        if isinstance(extra, Mapping):
            sg = str(extra.get("source_group") or "").strip()
            if sg and "silver_private" not in sg.lower():
                return sg
    for rk in raw_r2_keys:
        row = schema_lookup.get(rk)
        if row is not None:
            sg = str(row.get("source_group") or "").strip()
            if sg:
                return sg
    stem = Path(silver_r2_key).stem
    for pref in ("priv_tab_", "priv_gis_", "priv_cvr_", "priv_"):
        if stem.startswith(pref):
            stem = stem[len(pref) :]
            break
    return stem.split("__", 1)[0]


def _check_pl94_171_superseded(silver_r2_key: str, raw_r2_keys: Sequence[str]) -> bool:
    if _PL94_171_GEO_RE.search(silver_r2_key):
        return True
    return any(_PL94_171_GEO_RE.search(rk) for rk in raw_r2_keys)


def _check_hard_block_paths(
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    *,
    source_group: str = "",
    columns: Sequence[str] = (),
) -> str | None:
    """Return hard-block reason if any raw key or enclave filename matches hard-blocked paths."""
    if raw_r2_keys:
        for rk in raw_r2_keys:
            hit = is_path_hard_blocked(rk, source_group, allowlist_key=rk, columns=columns)
            if hit is not None:
                return hit
    filename = Path(silver_r2_key).name
    hit_self = is_path_hard_blocked(filename, source_group, allowlist_key=filename, columns=columns)
    if hit_self is not None:
        return hit_self
    return None


def _is_ny_socrata_finance_1000_cap(
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    row_count: int | None,
) -> bool:
    if row_count is None or int(row_count) != 1000:
        return False
    hay = " ".join([silver_r2_key, *raw_r2_keys])
    return bool(_NY_SOCRATA_FINANCE_CAP_RE.search(hay))


def _detect_truncation_cap_gap(
    *,
    silver_r2_key: str,
    family: str,
    raw_r2_keys: Sequence[str],
    row_count: int,
    receipt: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Return a ``ddk.source_gaps``-compatible gap record for Socrata 1k / ArcGIS 2k caps."""
    primary_rk = raw_r2_keys[0] if raw_r2_keys else Path(silver_r2_key).name
    extra = receipt.get("extra_meta") if isinstance(receipt, Mapping) else None
    extra_map = extra if isinstance(extra, Mapping) else {}
    existing_exceeded = bool(extra_map.get("exceeded_transfer_limit"))
    urls = receipt.get("source_urls") if isinstance(receipt, Mapping) else ()
    hay = " ".join([silver_r2_key, *raw_r2_keys, *(str(u) for u in (urls or ()))])

    if row_count == 1000 and family in ("tabular", "excel", "geojson"):
        is_socrata = bool(_SOCRATA_HINT_RE.search(hay)) or existing_exceeded
        if is_socrata:
            return {
                "source_r2_key": primary_rk,
                "gap_reason": "incomplete_acquisition",
                "observed_status": "incomplete_acquisition",
                "expected_count": None,
                "observed_count": 1000,
                "exceeded_transfer_limit": True,
                "platform_cap_kind": "socrata_1000_row_cap",
                "detail": (
                    "Observed exact 1,000-row Socrata/API page cap during H1 enclave promotion."
                ),
            }
    if row_count == 2000 and family in ("geojson", "tabular", "excel"):
        is_arcgis = family == "geojson" or bool(_ARCGIS_HINT_RE.search(hay)) or existing_exceeded
        if is_arcgis:
            return {
                "source_r2_key": primary_rk,
                "gap_reason": "incomplete_acquisition",
                "observed_status": "incomplete_acquisition",
                "expected_count": None,
                "observed_count": 2000,
                "exceeded_transfer_limit": True,
                "platform_cap_kind": "arcgis_2000_feature_cap",
                "detail": (
                    "Observed exact 2,000-feature ArcGIS transfer cap during H1 enclave promotion."
                ),
            }
    if existing_exceeded and not extra_map.get("source_gaps"):
        return {
            "source_r2_key": primary_rk,
            "gap_reason": "incomplete_acquisition",
            "observed_status": "incomplete_acquisition",
            "expected_count": None,
            "observed_count": int(row_count),
            "exceeded_transfer_limit": True,
            "platform_cap_kind": "transfer_limit_exceeded",
            "detail": (
                f"Source receipt flagged exceeded_transfer_limit=true after {row_count} records."
            ),
        }
    return None


def _derive_ring0_filename(
    enclave_filename: str,
    *,
    enclave_sha256: str,
    used_names: set[str],
) -> str:
    """Derive a clean, collision-free Ring-0 Parquet filename stripped of ``priv_*`` prefixes."""
    clean = enclave_filename
    if clean.startswith("priv_tab_"):
        candidate = "tab_" + clean[len("priv_tab_") :]
    elif clean.startswith("priv_gis_"):
        candidate = "gis_" + clean[len("priv_gis_") :]
    elif clean.startswith("priv_cvr_"):
        candidate = "cvr_" + clean[len("priv_cvr_") :]
    elif clean.startswith("priv_"):
        candidate = "h1_" + clean[len("priv_") :]
    else:
        candidate = f"h1_{clean}"

    candidate = re.sub(r"silver_private", "ring0", candidate, flags=re.IGNORECASE)
    if candidate not in used_names:
        used_names.add(candidate)
        return candidate

    stem = Path(candidate).stem
    suffix = Path(candidate).suffix or ".parquet"
    disamb = f"h1_{stem}_{enclave_sha256[:8]}{suffix}"
    counter = 2
    while disamb in used_names:
        disamb = f"h1_{stem}_{enclave_sha256[:8]}_{counter}{suffix}"
        counter += 1
    used_names.add(disamb)
    return disamb


def _scrub_private_values(obj: Any) -> Any:
    """Recursively drop or sanitize private-enclave metadata fields for Ring-0 receipts."""
    if isinstance(obj, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            k_low = ks.lower()
            if (
                ks in _STRIP_RECEIPT_TOP_KEYS
                or "enclave_classification" in k_low
                or _has_forbidden_private_token(ks)
            ):
                continue
            val_clean = _scrub_private_values(v)
            if val_clean is None and isinstance(v, str) and _has_forbidden_private_token(v):
                continue
            cleaned[ks] = val_clean
        return cleaned
    if isinstance(obj, list):
        out_list: list[Any] = []
        for item in obj:
            if isinstance(item, str) and _has_forbidden_private_token(item):
                continue
            out_list.append(_scrub_private_values(item))
        return out_list
    if isinstance(obj, str):
        if _has_forbidden_private_token(obj):
            return None
        return obj
    return obj


_HARVEST_SUMMARY_LOG_RE = re.compile(r"(?:^|/)[^/]*harvest_summary[^/]*\.json(?:\.gz)?$", re.I)


def _is_harvest_summary_scraper_log(
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
) -> bool:
    """Return True for control-plane ``harvest_summary*.json`` scraper logs."""
    for k in (silver_r2_key, *raw_r2_keys):
        if _HARVEST_SUMMARY_LOG_RE.search(str(k or "").strip()):
            return True
    return False


def _default_cvr_reparse_fn(
    tmp_pq: Path,
    *,
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    source_group: str,
    local_corpora_root: Path | None,
    client: R2Client | None,
) -> bool:
    """Lazily clean ``Unnamed:*`` columns/sentinel labels on CVRs without loading clean files."""
    pf = pq.ParquetFile(tmp_pq)
    schema_cols = list(pf.schema_arrow.names)
    unnamed_cols = [c for c in schema_cols if re.match(r"^unnamed:\s*\d+$", str(c).strip(), re.I)]
    cvr_label_cols = [
        c for c in ("contest_name", "selection_name", "precinct_name") if c in schema_cols
    ]
    has_unnamed_vals = False
    if cvr_label_cols and not unnamed_cols:
        for batch in pf.iter_batches(columns=cvr_label_cols, batch_size=65_536):
            for c_idx in range(len(cvr_label_cols)):
                arr = batch.column(c_idx)
                if not _is_string_like_arrow_type(arr.type):
                    continue
                if bool(
                    _arrow_str_array_to_pandas(arr)
                    .astype(str)
                    .str.match(r"^Unnamed:\s*\d+$", na=False)
                    .any()
                ):
                    has_unnamed_vals = True
                    break
            if has_unnamed_vals:
                break
    if not unnamed_cols and not has_unnamed_vals:
        return False
    repaired_df = pd.read_parquet(tmp_pq)
    if unnamed_cols:
        repaired_df = repaired_df.drop(columns=unnamed_cols)
    for c in cvr_label_cols:
        mask = repaired_df[c].astype(str).str.match(r"^Unnamed:\s*\d+$", na=False)
        if bool(mask.any()):
            repaired_df.loc[mask, c] = None
    write_parquet_atomic(repaired_df, tmp_pq)
    return True


def _default_geojson_reparse_fn(
    tmp_pq: Path,
    *,
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    source_group: str,
    local_corpora_root: Path | None,
    client: R2Client | None,
) -> bool:
    """Reproject invalid/non-WGS84 GeoJSON enclave artifacts from verified raw source if needed."""
    pf = pq.ParquetFile(tmp_pq)
    schema_cols = set(pf.schema_arrow.names)
    if not {"coords_valid", "lon_min", "lat_min", "geometry_json"}.issubset(schema_cols):
        return False
    needs_crs_fix = False
    for batch in pf.iter_batches(columns=["coords_valid", "lon_min", "lat_min"], batch_size=65_536):
        bdf = batch.to_pandas()
        if (~bdf["coords_valid"].fillna(False).astype(bool)).any():
            needs_crs_fix = True
            break
        lon_vals = pd.to_numeric(bdf["lon_min"], errors="coerce").dropna()
        lat_vals = pd.to_numeric(bdf["lat_min"], errors="coerce").dropna()
        if ((lon_vals.abs() > 180.0).any()) or ((lat_vals.abs() > 90.0).any()):
            needs_crs_fix = True
            break
    if not needs_crs_fix or not raw_r2_keys:
        return False
    rk = str(raw_r2_keys[0])
    local_raw = resolve_local_asset_path(rk, eavs_data_dir=None, corpora_root=local_corpora_root)
    with tempfile.TemporaryDirectory(prefix="h1_geo_fix_") as td:
        if local_raw is not None:
            raw_bytes = local_raw.read_bytes()
        elif client is not None:
            raw_dest = Path(td) / (Path(rk).name or "raw.geojson")
            client.download_to_file(rk, raw_dest)
            raw_bytes = raw_dest.read_bytes()
        else:
            return False
    raw_bytes = decompress_member_bytes(raw_bytes)
    try:
        kind = classify_json_payload(raw_bytes, r2_key=rk)
        if kind == "esri_gis":
            repaired_df = parse_esri_json_to_geojson_df(
                raw_bytes,
                source_r2_key=rk,
                source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
                source_group=source_group,
            )
        else:
            obj = json.loads(raw_bytes.decode("utf-8"))
            src_crs = extract_geojson_crs(obj)
            if src_crs and isinstance(obj.get("features"), list):
                geoms = [
                    (f.get("geometry") if isinstance(f, dict) else {}) or {}
                    for f in obj["features"]
                ]
                reproj = reproject_geojson_geometries_duckdb(geoms, src_crs)
                for f, g in zip(obj["features"], reproj, strict=True):
                    if isinstance(f, dict):
                        f["geometry"] = g
                obj.pop("crs", None)
                raw_bytes = json.dumps(obj).encode("utf-8")
            repaired_df = parse_geojson_features(
                raw_bytes,
                source_r2_key=rk,
                source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
            )
    except Exception:
        return False
    if repaired_df.empty or not bool(repaired_df["coords_valid"].fillna(False).all()):
        return False
    write_parquet_atomic(repaired_df, tmp_pq)
    return True


def _attempt_reparse_repair(
    tmp_pq: Path,
    *,
    family: str,
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    source_group: str,
    local_corpora_root: Path | None,
    client: R2Client | None,
    prior_conservation: Mapping[str, Any] | None = None,
    cvr_reparse_fn: Any | None = None,
    geojson_reparse_fn: Any | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Apply deterministic ``--repair-reparse`` fixes onto ``tmp_pq`` before public P0 gating.

    Handles:
    - FL DOS 19-col & NYC EDLevel 22-col synthetic headerless column renames (falling through
      to subtotal stripping so both defects are fixed in one pass)
    - Tabular subtotal row stripping across all detected subtotal columns (``key_col=sub_col``)
    - CVR ``Unnamed:*`` repair hook (custom callback or lazy schema/batch cleanup)
    - GeoJSON CRS re-projection repair hook (custom callback or DuckDB Spatial on raw source)
    """
    pf = pq.ParquetFile(tmp_pq)
    cols = list(pf.schema_arrow.names)
    orig_rows = int(pf.metadata.num_rows)
    base_cons: dict[str, Any] = {
        "banner_rows": int((prior_conservation or {}).get("banner_rows") or 0),
        "header_rows": int((prior_conservation or {}).get("header_rows") or 0),
        "blank_rows": int((prior_conservation or {}).get("blank_rows") or 0),
    }

    if family in ("tabular", "excel", "tar_bundle"):
        data_cols = [c for c in cols if not c.startswith("_source_") and c not in _PROVENANCE_COLS]
        synth_all = bool(data_cols) and all(_SYNTH_HEADER_RE.match(c.strip()) for c in data_cols)
        tags: list[str] = []
        df: pd.DataFrame | None = None
        if synth_all:
            for rk in raw_r2_keys:
                hdr_ov = resolve_canonical_header_override(rk, col_count=len(data_cols))
                if hdr_ov is not None:
                    df = pd.read_parquet(tmp_pq)
                    data_iter = iter(hdr_ov)
                    df.columns = [
                        c
                        if (c.startswith("_source_") or c in _PROVENANCE_COLS)
                        else next(data_iter)
                        for c in df.columns
                    ]
                    write_parquet_atomic(df, tmp_pq)
                    pf = pq.ParquetFile(tmp_pq)
                    data_cols = [
                        c
                        for c in pf.schema_arrow.names
                        if not c.startswith("_source_") and c not in _PROVENANCE_COLS
                    ]
                    tags.append(
                        "fl_dos_19_headers" if len(hdr_ov) == 19 else "nyc_edlevel_22_headers"
                    )
                    break

        dropped_total = 0
        stripped_cols: list[str] = []
        for _ in range(len(data_cols) + 2):
            sub_col, sub_hits = _scan_tabular_subtotals(pf, data_cols)
            if sub_hits <= 0 or sub_col is None:
                break
            if df is None:
                df = pd.read_parquet(tmp_pq)
            cleaned, dropped_n = drop_subtotal_rows(df, key_col=sub_col)
            if dropped_n <= 0 or cleaned.empty:
                break
            df = cleaned
            dropped_total += int(dropped_n)
            if sub_col not in stripped_cols:
                stripped_cols.append(sub_col)
            write_parquet_atomic(df, tmp_pq)
            pf = pq.ParquetFile(tmp_pq)
        if dropped_total > 0:
            tags.append(f"strip_subtotal_rows:{','.join(stripped_cols)}:{dropped_total}")

        if not tags:
            return False, "", None
        final_rows = int(pf.metadata.num_rows)
        return (
            True,
            "+".join(tags),
            {
                **base_cons,
                "raw_rows": orig_rows,
                "silver_rows": final_rows,
                "footer_rows": dropped_total,
                "bad_rows": 0,
            },
        )

    if family == "cvr_canonical":
        hook = cvr_reparse_fn if cvr_reparse_fn is not None else _default_cvr_reparse_fn
        repaired = hook(
            tmp_pq,
            silver_r2_key=silver_r2_key,
            raw_r2_keys=raw_r2_keys,
            source_group=source_group,
            local_corpora_root=local_corpora_root,
            client=client,
        )
        if repaired:
            new_rows = int(pq.read_metadata(tmp_pq).num_rows)
            tag = (
                "cvr_unnamed_reparse_hook" if cvr_reparse_fn is not None else "cvr_unnamed_cleanup"
            )
            return (
                True,
                tag,
                {
                    **base_cons,
                    "raw_rows": orig_rows,
                    "silver_rows": new_rows,
                    "footer_rows": 0,
                    "bad_rows": 0,
                },
            )
        return False, "", None

    if family == "geojson" and geojson_reparse_fn is not None:
        repaired = geojson_reparse_fn(
            tmp_pq,
            silver_r2_key=silver_r2_key,
            raw_r2_keys=raw_r2_keys,
            source_group=source_group,
            local_corpora_root=local_corpora_root,
            client=client,
        )
        if repaired:
            new_rows = int(pq.read_metadata(tmp_pq).num_rows)
            return (
                True,
                "geojson_crs_reparse_hook",
                {
                    **base_cons,
                    "raw_rows": orig_rows,
                    "silver_rows": new_rows,
                    "footer_rows": 0,
                    "bad_rows": 0,
                },
            )
    return False, "", None


def _sanitize_public_source_urls(
    raw_urls: Sequence[Any] | None,
    raw_r2_keys: Sequence[str],
    bucket: str,
) -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for item in raw_urls or ():
        s = str(item or "").strip()
        if not s or "silver_private" in s.lower():
            continue
        try:
            assert_no_private_leaks(s, label="source_url")
        except ValueError:
            continue
        if s not in seen:
            seen.add(s)
            clean.append(s)
    if not clean:
        for rk in raw_r2_keys:
            url = f"r2://{bucket}/{rk}"
            if url not in seen:
                seen.add(url)
                clean.append(url)
    return clean


def _sanitize_public_conservation(
    raw_conservation: Any,
    *,
    actual_row_count: int,
) -> dict[str, Any] | None:
    if not isinstance(raw_conservation, Mapping):
        return None
    cleaned = _scrub_private_values(raw_conservation)
    if not isinstance(cleaned, dict):
        return None
    if cleaned.get("silver_rows") != actual_row_count:
        return None
    return cleaned


def _sanitize_public_excluded_fields(
    receipt: Mapping[str, Any] | None,
) -> dict[str, dict[str, str]]:
    if not isinstance(receipt, Mapping):
        return {}
    shas = sanitize_excluded_input_sha256(receipt.get("excluded_input_sha256"))
    reasons = sanitize_excluded_input_reasons(receipt.get("excluded_input_reasons"))
    filtered_shas: dict[str, str] = {}
    filtered_reasons: dict[str, str] = {}
    for k, v in shas.items():
        hay = f"{k} {v}".lower()
        if any(tok in hay for tok in _PUBLIC_FORBIDDEN_EXCLUDED_TOKENS):
            continue
        filtered_shas[k] = v
    for k, v in reasons.items():
        hay = f"{k} {v}".lower()
        if any(tok in hay for tok in _PUBLIC_FORBIDDEN_EXCLUDED_TOKENS):
            continue
        filtered_reasons[k] = v
    out: dict[str, dict[str, str]] = {}
    if filtered_shas:
        out["excluded_input_sha256"] = filtered_shas
    if filtered_reasons:
        out["excluded_input_reasons"] = filtered_reasons
    return out


def _write_sanitized_ring0_receipt(
    target_pq: Path,
    *,
    ring0_r2_key: str,
    enclave_sha256: str,
    enclave_receipt: Mapping[str, Any] | None,
    raw_r2_keys: Sequence[str],
    raw_sha256_map: Mapping[str, str],
    family: str,
    source_group: str,
    bucket: str,
    gap_record: Mapping[str, Any] | None = None,
    promoted_enclave_sha256s: Sequence[str] | None = None,
    conservation_override: Mapping[str, Any] | None = None,
    extra_meta_updates: Mapping[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Write a leak-scrubbed, ``silver_receipt.v2`` Ring-0 sidecar receipt atomically."""
    sha_norm = enclave_sha256.strip().lower()
    if not _SHA256_LOWER_HEX_RE.match(sha_norm):
        raise ValueError(f"Invalid promoted_from_enclave_sha256: {enclave_sha256!r}")

    meta = pq.read_metadata(target_pq)
    actual_rows = int(meta.num_rows)

    orig_extra = (
        enclave_receipt.get("extra_meta")
        if isinstance(enclave_receipt, Mapping)
        and isinstance(enclave_receipt.get("extra_meta"), Mapping)
        else {}
    )
    extra_meta = _scrub_private_values(orig_extra)
    if not isinstance(extra_meta, dict):
        extra_meta = {}
    if source_group and not extra_meta.get("source_group"):
        extra_meta["source_group"] = source_group
    extra_meta["promoted_from_enclave_sha256"] = sha_norm
    extra_meta["promoted_by"] = PROMOTER_VERSION
    if extra_meta_updates:
        extra_meta.update(dict(extra_meta_updates))
    if promoted_enclave_sha256s:
        extra_meta["promoted_from_enclave_sha256s"] = sorted(
            {str(s).strip().lower() for s in promoted_enclave_sha256s if str(s).strip()}
        )

    existing_gaps = extra_meta.get("source_gaps")
    gaps_list: list[dict[str, Any]] = []
    if isinstance(existing_gaps, list):
        for g in existing_gaps:
            if isinstance(g, Mapping):
                g_clean = _scrub_private_values(g)
                if isinstance(g_clean, dict):
                    gaps_list.append(g_clean)
    if gap_record is not None:
        gap_rk = str(gap_record.get("source_r2_key") or "")
        if not any(str(g.get("source_r2_key") or "") == gap_rk for g in gaps_list):
            gaps_list.append(dict(gap_record))
        extra_meta["exceeded_transfer_limit"] = True
    if gaps_list:
        extra_meta["source_gaps"] = gaps_list

    entity_grain = "public_facility" if family == "geojson" else "voter_aggregate"
    raw_urls = enclave_receipt.get("source_urls") if isinstance(enclave_receipt, Mapping) else None
    source_urls = _sanitize_public_source_urls(raw_urls, raw_r2_keys, bucket)
    if not source_urls:
        raise ValueError(
            f"Refusing to emit Ring-0 receipt without documented source_urls: {ring0_r2_key}"
        )
    if not raw_sha256_map:
        raise ValueError(
            f"Refusing to emit Ring-0 receipt without documented raw_sha256: {ring0_r2_key}"
        )
    adapter_id = (
        str(
            (enclave_receipt.get("adapter_id") if isinstance(enclave_receipt, Mapping) else "")
            or f"h1_promoted_{family}"
        ).strip()
        or f"h1_promoted_{family}"
    )
    parser_version = (
        str(
            (enclave_receipt.get("parser_version") if isinstance(enclave_receipt, Mapping) else "")
            or PROMOTER_VERSION
        ).strip()
        or PROMOTER_VERSION
    )
    tier_raw = str(
        (enclave_receipt.get("tier") if isinstance(enclave_receipt, Mapping) else "") or "C"
    )
    tier = tier_raw if tier_raw in ("A", "B", "C") else "C"
    conservation = (
        dict(conservation_override)
        if conservation_override is not None
        else _sanitize_public_conservation(
            enclave_receipt.get("conservation") if isinstance(enclave_receipt, Mapping) else None,
            actual_row_count=actual_rows,
        )
    )

    rec_path = _emit_receipt_v2(
        target_pq,
        source_urls=source_urls,
        entity_grain=entity_grain,  # type: ignore[arg-type]
        tier=tier,  # type: ignore[arg-type]
        raw_sha256=dict(raw_sha256_map),
        extra_meta=extra_meta,
        visibility="public",
        parser_version=parser_version,
        adapter_id=adapter_id,
        conservation=conservation,
        silver_r2_key=ring0_r2_key,
        enclave_classification=None,
    )

    # Stamp identical top-level promoted_from_enclave_sha256 + sanitized excluded fields,
    # then fail closed on missing provenance, forbidden host paths, and silver_private leaks.
    payload = json.loads(rec_path.read_text(encoding="utf-8"))
    payload["promoted_from_enclave_sha256"] = sha_norm
    excluded_fields = _sanitize_public_excluded_fields(enclave_receipt)
    for k, v in excluded_fields.items():
        payload[k] = v

    if (
        payload.get("visibility") != "public"
        or not payload.get("source_urls")
        or not payload.get("raw_sha256")
        or not payload.get("raw_input_sha256")
        or not str(payload.get("adapter_id") or "").strip()
        or not str(payload.get("parser_version") or "").strip()
        or not str(payload.get("entity_grain") or "").strip()
    ):
        raise ValueError(f"Ring-0 receipt failed mandatory provenance check: {ring0_r2_key}")

    assert_no_private_leaks(payload, label=rec_path.name)
    if _contains_silver_private(payload):
        raise ValueError(
            f"Refusing to emit public Ring-0 receipt with silver_private leak: {ring0_r2_key}"
        )
    write_text_atomic(json.dumps(payload, indent=2, sort_keys=True) + "\n", rec_path)
    return rec_path, payload


def _arrow_str_array_to_pandas(arr: pa.Array | pa.ChunkedArray) -> pd.Series:
    if pa.types.is_dictionary(arr.type):
        arr = arr.dictionary_decode()
    return arr.to_pandas()


def _scan_tabular_subtotals(
    pf: pq.ParquetFile,
    data_cols: Sequence[str],
    *,
    max_rows: int = DEFAULT_SUBTOTAL_SCAN_ROWS,
) -> tuple[str | None, int]:
    """Scan leading + tail rows across dim and leading string columns for subtotal rows."""
    total_rows = int(pf.metadata.num_rows)
    if not data_cols or total_rows <= 0:
        return None, 0

    schema = pf.schema_arrow
    scan_cols: list[str] = []
    seen_cols: set[str] = set()
    leading_str_added = 0
    for idx, col in enumerate(data_cols):
        ft = schema.field(col).type
        if not _is_string_like_arrow_type(ft):
            continue
        is_dim = bool(_DIM_COL_NAME_RE.search(col))
        is_leading = idx < 3 or leading_str_added < 2 or bool(_SYNTH_HEADER_RE.match(col.strip()))
        if is_dim or is_leading:
            if col not in seen_cols:
                seen_cols.add(col)
                scan_cols.append(col)
            if idx < 3 or leading_str_added < 2:
                leading_str_added += 1

    if not scan_cols:
        return None, 0

    seen_rows = 0
    for batch in pf.iter_batches(columns=scan_cols, batch_size=min(50_000, max_rows)):
        remaining = max_rows - seen_rows
        if remaining <= 0:
            break
        take = min(batch.num_rows, remaining)
        for col_idx, col in enumerate(scan_cols):
            arr = batch.column(col_idx)
            if len(arr) > take:
                arr = arr.slice(0, take)
            hits = int(subtotal_row_mask(_arrow_str_array_to_pandas(arr), col).sum())
            if hits > 0:
                return col, hits
        seen_rows += take

    num_rgs = int(pf.metadata.num_row_groups)
    if total_rows > max_rows and num_rgs > 0:
        tail_table = pf.read_row_group(num_rgs - 1, columns=scan_cols)
        if tail_table.num_rows > max_rows:
            tail_table = tail_table.slice(tail_table.num_rows - max_rows, max_rows)
        for col_idx, col in enumerate(scan_cols):
            hits = int(
                subtotal_row_mask(_arrow_str_array_to_pandas(tail_table.column(col_idx)), col).sum()
            )
            if hits > 0:
                return col, hits
    return None, 0


def _check_tabular_needs_reparse(
    pf: pq.ParquetFile,
    *,
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    family: str,
    sample_rows: Sequence[Mapping[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """Detect headerless / NYC EDLevel / subtotal triggers requiring reparse."""
    if family not in ("tabular", "excel", "tar_bundle"):
        return None
    col_names = list(pf.schema_arrow.names)
    data_cols = [c for c in col_names if not c.startswith("_source_") and c not in _PROVENANCE_COLS]
    if not data_cols:
        return ("empty_data_columns", {"col_names": col_names[:10]})

    row0 = sample_rows[0] if sample_rows else {}
    row1 = [row0.get(c) for c in data_cols] if sample_rows else None

    synth_count = sum(1 for c in data_cols if _SYNTH_HEADER_RE.match(c.strip()))
    if len(data_cols) >= 2 and (
        synth_count == len(data_cols) or (synth_count >= 2 and synth_count * 2 >= len(data_cols))
    ):
        return (
            "headerless_synthetic_columns",
            {
                "cols": data_cols[:8],
                "col_count": len(data_cols),
                "synthetic_col_count": synth_count,
            },
        )

    hay = " ".join([silver_r2_key, *raw_r2_keys])
    if _NYC_EDLEVEL_RE.search(hay) and (
        any(_SYNTH_HEADER_RE.match(c.strip()) for c in data_cols)
        or any(is_placeholder_header(c) for c in data_cols)
    ):
        return (
            "nyc_edlevel_headerless",
            {"cols": data_cols[:8], "col_count": len(data_cols)},
        )

    if _is_headerless_data_as_header(data_cols, row1=row1):
        return (
            "headerless_data_as_header",
            {"cols": data_cols[:8], "col_count": len(data_cols)},
        )

    sub_col, sub_hits = _scan_tabular_subtotals(pf, data_cols)
    if sub_hits > 0 and sub_col is not None:
        return (
            "tabular_subtotal_rows_present",
            {"subtotal_col": sub_col, "subtotal_hits": sub_hits},
        )
    return None


def _resolve_local_enclave_file(
    silver_r2_key: str,
    local_corpora_root: Path | None,
    *,
    expected_sha256: str | None = None,
) -> tuple[Path | None, Path | None]:
    """Check if an exact verified copy of ``silver_r2_key`` exists under ``local_corpora_root``."""
    if local_corpora_root is None or not local_corpora_root.is_dir():
        return None, None
    candidates = [
        local_corpora_root / silver_r2_key,
        local_corpora_root / silver_r2_key.removeprefix("silver_private/"),
    ]
    for cand in candidates:
        if not cand.is_file():
            continue
        if expected_sha256:
            sha_hex, _, _ = sha256_and_md5_file(cand)
            if sha_hex.lower() != expected_sha256.lower():
                continue
        rec_cand = receipt_path_for(cand)
        return cand, (rec_cand if rec_cand.is_file() else None)
    return None, None


def _fetch_enclave_artifact_to_temp(
    *,
    silver_r2_key: str,
    receipt_r2_key: str,
    expected_size: int | None,
    expected_md5: str | None,
    expected_sha256: str | None,
    tmp_dir: Path,
    client: R2Client | None,
    local_corpora_root: Path | None,
) -> tuple[Path, dict[str, Any], str, str, int]:
    """Fetch enclave Parquet + sibling receipt into ``tmp_dir`` and return verified hashes."""
    tmp_pq = tmp_dir / Path(silver_r2_key).name
    tmp_rec = tmp_dir / f"{tmp_pq.name}.sha256.json"

    def _parse_receipt_file(rec_path: Path, *, origin: str) -> dict[str, Any]:
        try:
            parsed = json.loads(rec_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise _EnclaveReceiptInvalidError(
                f"Malformed {origin} receipt JSON for {silver_r2_key}: {exc}"
            ) from exc
        if not isinstance(parsed, dict):
            raise _EnclaveReceiptInvalidError(
                f"Invalid {origin} receipt JSON object for {silver_r2_key}"
            )
        return parsed

    local_pq, local_rec = _resolve_local_enclave_file(
        silver_r2_key,
        local_corpora_root,
        expected_sha256=expected_sha256,
    )
    if local_pq is not None:
        _link_or_copy(local_pq, tmp_pq)
        sha_hex, md5_hex, size_bytes = sha256_and_md5_file(tmp_pq)
        if local_rec is not None:
            receipt = _parse_receipt_file(local_rec, origin="local")
        elif client is not None:
            try:
                client.download_to_file(receipt_r2_key, tmp_rec)
            except Exception as exc:
                if _is_r2_not_found_error(exc):
                    raise _EnclaveReceiptMissingError(
                        f"Missing remote enclave receipt: {receipt_r2_key}"
                    ) from exc
                raise
            receipt = _parse_receipt_file(tmp_rec, origin="remote")
        else:
            raise _EnclaveReceiptMissingError(f"Missing local enclave receipt for {silver_r2_key}")
        return tmp_pq, receipt, sha_hex, md5_hex, size_bytes

    if client is None:
        raise RuntimeError(
            f"Cannot fetch {silver_r2_key}: not found under local_corpora_root and no R2 client."
        )

    try:
        res = client.download_to_file(
            silver_r2_key,
            tmp_pq,
            expected_size=expected_size,
            expected_etag=expected_md5,
        )
    except ValueError as exc:
        raise _EnclaveParquetDownloadError(str(exc)) from exc

    try:
        client.download_to_file(receipt_r2_key, tmp_rec)
    except Exception as exc:
        if _is_r2_not_found_error(exc):
            raise _EnclaveReceiptMissingError(
                f"Missing remote enclave receipt: {receipt_r2_key}"
            ) from exc
        raise
    receipt = _parse_receipt_file(tmp_rec, origin="remote")
    return tmp_pq, receipt, res.sha256, res.md5, res.size


def _match_compactable_series(silver_r2_key: str, raw_r2_keys: Sequence[str]) -> str | None:
    hay = " ".join([silver_r2_key, *raw_r2_keys])
    for series_name, pat in _COMPACTABLE_SERIES_PATTERNS:
        if pat.search(hay):
            return series_name
    return None


def _compact_homogeneous_series(
    *,
    promoted_items: list[dict[str, Any]],
    out_stage: Path,
    schema_catalog_path: Path | None,
    bucket: str,
    existing_public_keys: Sequence[str] = (),
    max_bytes: int = DEFAULT_COMPACT_MAX_BYTES,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Compact identical-schema promoted shards for ``media_nyt_precinct`` / ``rdh_list``."""
    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for idx, item in enumerate(promoted_items):
        series = _match_compactable_series(item["enclave_r2_key"], item["raw_r2_keys"])
        if series is not None:
            groups[(item["family"], series)].append(idx)

    existing_by_fam: dict[str, set[str]] = defaultdict(set)
    for pk in existing_public_keys:
        parts = str(pk).strip().split("/")
        if len(parts) >= 4 and parts[0] == "silver" and parts[1] == "v1":
            existing_by_fam[parts[2]].add(parts[-1])

    compacted_records: list[dict[str, Any]] = []
    replace_indices: dict[int, dict[str, Any] | None] = {}

    for (family, series_name), indices in sorted(groups.items()):
        if len(indices) < 2:
            continue
        members = [promoted_items[i] for i in indices]
        paths = [out_stage / m["ring0_r2_key"] for m in members]
        if not all(p.is_file() for p in paths):
            continue
        est_bytes = sum(int(m["parquet_bytes"]) for m in members)
        if est_bytes > max_bytes:
            continue

        schemas = [pq.ParquetFile(p).schema_arrow for p in paths]
        first_schema = schemas[0]
        first_sig = [(f.name, f.type) for f in first_schema]
        if not all([(f.name, f.type) for f in s] == first_sig for s in schemas[1:]):
            continue
        target_schema = pa.schema(
            [
                pa.field(
                    f.name,
                    f.type,
                    nullable=any(s.field(i).nullable for s in schemas),
                )
                for i, f in enumerate(first_schema)
            ]
        )

        member_enclave_shas = sorted({str(m["enclave_sha256"]).strip().lower() for m in members})
        combined_enclave_sha = hashlib.sha256(
            "\n".join(member_enclave_shas).encode("utf-8")
        ).hexdigest()

        # Stream-write into temp candidate and verify under public audit before replacing.
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cand_dir = td_path / family
            cand_dir.mkdir(parents=True, exist_ok=True)
            prefix = {"tabular": "tab", "geojson": "gis", "cvr_canonical": "cvr"}.get(family, "h1")
            compacted_name = f"{prefix}_{series_name}_compacted.parquet"
            if compacted_name in existing_by_fam[family]:
                compacted_name = (
                    f"{prefix}_{series_name}_compacted_{combined_enclave_sha[:8]}.parquet"
                )
            existing_by_fam[family].add(compacted_name)
            cand_pq = cand_dir / compacted_name
            ring0_key = f"silver/v1/{family}/{compacted_name}"

            writer = pq.ParquetWriter(
                cand_pq,
                target_schema,
                compression="zstd",
                compression_level=3,
            )
            total_rows = 0
            try:
                for p in paths:
                    pf = pq.ParquetFile(p)
                    for batch in pf.iter_batches(batch_size=65_536):
                        tbl = pa.Table.from_batches([batch])
                        if not tbl.schema.equals(target_schema, check_metadata=False):
                            tbl = tbl.cast(target_schema)
                        writer.write_table(tbl)
                        total_rows += batch.num_rows
            finally:
                writer.close()

            c_sha, c_md5, c_bytes = sha256_and_md5_file(cand_pq)
            if c_bytes > MAX_SINGLE_PUT_BYTES:
                continue

            combined_raw_shas: dict[str, str] = {}
            combined_raw_keys: set[str] = set()
            combined_gaps: list[dict[str, Any]] = []
            seen_gap_sigs: set[str] = set()
            for p, m in zip(paths, members, strict=True):
                combined_raw_keys.update(m["raw_r2_keys"])
                rec_p = receipt_path_for(p)
                if rec_p.is_file():
                    rec_doc = json.loads(rec_p.read_text(encoding="utf-8"))
                    rshas = rec_doc.get("raw_sha256")
                    if isinstance(rshas, Mapping):
                        for rk, sha in rshas.items():
                            combined_raw_shas[str(rk)] = str(sha)
                    em = rec_doc.get("extra_meta") or {}
                    for g in em.get("source_gaps") or ():
                        if isinstance(g, Mapping):
                            g_dict = dict(g)
                            g_sig = json.dumps(g_dict, sort_keys=True, default=str)
                            if g_sig not in seen_gap_sigs:
                                seen_gap_sigs.add(g_sig)
                                combined_gaps.append(g_dict)

            synth_receipt: dict[str, Any] = {
                "adapter_id": f"h1_compacted_{family}",
                "parser_version": PROMOTER_VERSION,
                "tier": "C",
                "extra_meta": {
                    "source_group": series_name,
                    "compacted_member_count": len(members),
                    "source_r2_keys": sorted(combined_raw_keys),
                    **({"source_gaps": combined_gaps} if combined_gaps else {}),
                    **({"exceeded_transfer_limit": True} if combined_gaps else {}),
                },
            }
            try:
                _write_sanitized_ring0_receipt(
                    cand_pq,
                    ring0_r2_key=ring0_key,
                    enclave_sha256=combined_enclave_sha,
                    enclave_receipt=synth_receipt,
                    raw_r2_keys=sorted(combined_raw_keys),
                    raw_sha256_map=combined_raw_shas,
                    family=family,
                    source_group=series_name,
                    bucket=bucket,
                    promoted_enclave_sha256s=member_enclave_shas,
                )
                audit_res = audit_silver_directory(
                    td_path,
                    schema_catalog_path=schema_catalog_path,
                    visibility="public",
                    require_receipts=True,
                    workers=1,
                )
            except ValueError:
                continue
            if audit_res["verdict"] != "PASS" or int(audit_res["p0_failure_count"]) != 0:
                continue

            # Replace individual staged files with verified compacted file + receipt.
            final_pq = out_stage / ring0_key
            final_pq.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cand_pq, final_pq)
            shutil.copy2(receipt_path_for(cand_pq), receipt_path_for(final_pq))
            for old_p in paths:
                if old_p.resolve() != final_pq.resolve():
                    old_p.unlink(missing_ok=True)
                    receipt_path_for(old_p).unlink(missing_ok=True)

            compacted_entry = {
                "enclave_r2_key": members[0]["enclave_r2_key"],
                "enclave_r2_keys": sorted(m["enclave_r2_key"] for m in members),
                "enclave_sha256": combined_enclave_sha,
                "enclave_sha256s": member_enclave_shas,
                "ring0_r2_key": ring0_key,
                "family": family,
                "series": series_name,
                "compacted": True,
                "member_count": len(members),
                "row_count": total_rows,
                "parquet_bytes": c_bytes,
                "parquet_sha256": c_sha,
                "parquet_md5": c_md5,
                "raw_r2_keys": sorted(combined_raw_keys),
                "gap_tagged": bool(combined_gaps),
            }
            compacted_records.append(
                {
                    "series": series_name,
                    "family": family,
                    "ring0_r2_key": ring0_key,
                    "member_count": len(members),
                    "enclave_r2_keys": sorted(m["enclave_r2_key"] for m in members),
                    "row_count": total_rows,
                    "parquet_bytes": c_bytes,
                    "parquet_sha256": c_sha,
                }
            )
            replace_indices[indices[0]] = compacted_entry
            for drop_i in indices[1:]:
                replace_indices[drop_i] = None

    if not replace_indices:
        return promoted_items, []

    updated: list[dict[str, Any]] = []
    for idx, item in enumerate(promoted_items):
        if idx in replace_indices:
            repl = replace_indices[idx]
            if repl is not None:
                updated.append(repl)
        else:
            updated.append(item)
    return updated, compacted_records


def _load_schema_catalog_lookup(schema_catalog_path: Path | None) -> dict[str, dict[str, Any]]:
    if schema_catalog_path is None or not schema_catalog_path.is_file():
        return {}
    df = pd.read_parquet(schema_catalog_path)
    out: dict[str, dict[str, Any]] = {}
    for row in df.to_dict(orient="records"):
        rk = str(row.get("r2_key") or "").strip()
        if rk:
            out[rk] = row
    return out


def _evaluate_one_enclave_artifact(
    *,
    family: str,
    artifact: Mapping[str, Any],
    schema_catalog_path: Path | None,
    schema_lookup: Mapping[str, Mapping[str, Any]],
    out_stage: Path,
    client: R2Client | None,
    local_corpora_root: Path | None,
    bucket: str,
    target_filename: str | None = None,
    repair_reparse: bool = False,
    cvr_reparse_fn: Any | None = None,
    geojson_reparse_fn: Any | None = None,
) -> dict[str, Any]:
    """Evaluate a single private-enclave artifact and stage it if verified Ring-0 clean."""
    silver_r2_key = str(artifact.get("silver_r2_key") or "").strip()
    receipt_r2_key = str(artifact.get("receipt_r2_key") or f"{silver_r2_key}.sha256.json").strip()
    catalog_raw_keys = [
        str(k).strip() for k in (artifact.get("raw_r2_keys") or ()) if str(k).strip()
    ]
    catalog_sha = str(artifact.get("parquet_sha256") or "").strip().lower() or None
    catalog_md5 = str(artifact.get("parquet_md5") or "").strip().lower() or None
    catalog_bytes = (
        int(artifact["parquet_bytes"]) if artifact.get("parquet_bytes") is not None else None
    )
    catalog_rows = int(artifact["row_count"]) if artifact.get("row_count") is not None else None
    fname = Path(silver_r2_key).name

    # Skip private metadata cluster indexes immediately.
    if fname.startswith("_"):
        return {
            "status": "excluded",
            "enclave_r2_key": silver_r2_key,
            "family": family,
            "row_count": catalog_rows,
            "raw_r2_keys": catalog_raw_keys,
            "excluded_reason": "enclave_metadata_index",
            "detail": "Private enclave cluster/metadata index is never promoted.",
        }

    # 1. Exclude raw P.L. 94-171 geo headers and harvest_summary scraper logs immediately.
    if _is_harvest_summary_scraper_log(silver_r2_key, catalog_raw_keys):
        return {
            "status": "excluded",
            "enclave_r2_key": silver_r2_key,
            "family": family,
            "row_count": catalog_rows,
            "raw_r2_keys": catalog_raw_keys,
            "excluded_reason": "scraper_log_harvest_summary",
            "detail": "Control-plane harvest_summary*.json scraper log excluded from Ring-0.",
        }
    if _check_pl94_171_superseded(silver_r2_key, catalog_raw_keys):
        return {
            "status": "excluded",
            "enclave_r2_key": silver_r2_key,
            "family": family,
            "row_count": catalog_rows,
            "raw_r2_keys": catalog_raw_keys,
            "excluded_reason": "pl94_171_superseded_by_w6_dreams",
            "detail": "Raw P.L. 94-171 geo header superseded by W6 DREAMS.",
        }

    pre_source_group = _infer_source_group(silver_r2_key, catalog_raw_keys, None, schema_lookup)

    # 2. Hard path check before downloading.
    pre_hard_block = _check_hard_block_paths(
        silver_r2_key,
        catalog_raw_keys,
        source_group=pre_source_group,
    )
    if pre_hard_block is not None:
        return {
            "status": "excluded",
            "enclave_r2_key": silver_r2_key,
            "family": family,
            "row_count": catalog_rows,
            "raw_r2_keys": catalog_raw_keys,
            "excluded_reason": "hard_block_path",
            "detail": pre_hard_block,
        }

    # 3. NY Socrata finance 1,000-row cap exclusion before downloading.
    if _is_ny_socrata_finance_1000_cap(silver_r2_key, catalog_raw_keys, catalog_rows):
        return {
            "status": "excluded",
            "enclave_r2_key": silver_r2_key,
            "family": family,
            "row_count": catalog_rows,
            "raw_r2_keys": catalog_raw_keys,
            "excluded_reason": "superseded_socrata_finance_1000_cap",
            "detail": "Superseded NY Socrata finance 1,000-row capped snapshot.",
        }

    # 4. Stream Parquet + sibling receipt into a bounded temp dir (ALWAYS unlinked in finally).
    tmp_dir_obj = tempfile.TemporaryDirectory(prefix="h1_prom_")
    tmp_dir = Path(tmp_dir_obj.name)
    try:
        try:
            tmp_pq, enclave_receipt, actual_sha, actual_md5, actual_bytes = (
                _fetch_enclave_artifact_to_temp(
                    silver_r2_key=silver_r2_key,
                    receipt_r2_key=receipt_r2_key,
                    expected_size=catalog_bytes,
                    expected_md5=catalog_md5,
                    expected_sha256=catalog_sha,
                    tmp_dir=tmp_dir,
                    client=client,
                    local_corpora_root=local_corpora_root,
                )
            )
        except _EnclaveParquetDownloadError as exc:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": catalog_rows,
                "parquet_sha256": catalog_sha,
                "raw_r2_keys": catalog_raw_keys,
                "reason": "enclave_parquet_download_error",
                "detail": _redact_private_detail(
                    str(exc),
                    fallback="Enclave Parquet download failed (detail redacted).",
                ),
            }
        except _EnclaveReceiptMissingError as exc:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": catalog_rows,
                "parquet_sha256": catalog_sha,
                "raw_r2_keys": catalog_raw_keys,
                "reason": "missing_enclave_receipt",
                "detail": _redact_private_detail(
                    str(exc),
                    fallback="Enclave sibling receipt missing (detail redacted).",
                ),
            }
        except (_EnclaveReceiptInvalidError, json.JSONDecodeError) as exc:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": catalog_rows,
                "parquet_sha256": catalog_sha,
                "raw_r2_keys": catalog_raw_keys,
                "reason": "invalid_enclave_receipt",
                "detail": _redact_private_detail(
                    str(exc),
                    fallback="Enclave sibling receipt invalid or unreadable (detail redacted).",
                ),
            }

        # Verify parquet_sha256 against catalog AND sibling receipt.
        if catalog_sha and actual_sha.lower() != catalog_sha:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": catalog_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": catalog_raw_keys,
                "reason": "enclave_sha256_mismatch",
                "detail": f"Catalog sha256 {catalog_sha} != actual {actual_sha}",
            }
        if isinstance(enclave_receipt, Mapping):
            rec_sha = (
                str(enclave_receipt.get("parquet_sha256") or enclave_receipt.get("sha256") or "")
                .strip()
                .lower()
            )
            if rec_sha and rec_sha != actual_sha.lower():
                return {
                    "status": "needs_reparse",
                    "enclave_r2_key": silver_r2_key,
                    "family": family,
                    "row_count": catalog_rows,
                    "parquet_sha256": actual_sha,
                    "raw_r2_keys": catalog_raw_keys,
                    "reason": "enclave_receipt_sha256_mismatch",
                    "detail": f"Receipt sha256 {rec_sha} != actual {actual_sha}",
                }

        try:
            pf = pq.ParquetFile(tmp_pq)
        except Exception as exc:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": catalog_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": catalog_raw_keys,
                "reason": "unreadable_parquet",
                "detail": _redact_private_detail(
                    str(exc),
                    fallback="Enclave Parquet file unreadable (detail redacted).",
                ),
            }

        num_rows = int(pf.metadata.num_rows)
        columns = list(pf.schema_arrow.names)
        parquet_source_keys, parquet_source_shas = _extract_parquet_source_keys_and_shas(pf)
        raw_r2_keys, raw_sha_map = _extract_receipt_raw_keys_and_shas(
            enclave_receipt,
            catalog_raw_keys=catalog_raw_keys,
            parquet_source_keys=parquet_source_keys,
        )
        for rk_p, sha_p in parquet_source_shas.items():
            raw_sha_map.setdefault(rk_p, sha_p)
        raw_urls_cand = (
            enclave_receipt.get("source_urls") if isinstance(enclave_receipt, Mapping) else None
        )
        cand_source_urls = _sanitize_public_source_urls(raw_urls_cand, raw_r2_keys, bucket)
        for u in cand_source_urls:
            rk_u = _extract_r2_key_from_url(u)
            if rk_u and rk_u not in raw_r2_keys:
                raw_r2_keys = sorted(set(raw_r2_keys) | {rk_u})
        source_group = _infer_source_group(
            silver_r2_key, raw_r2_keys, enclave_receipt, schema_lookup
        )

        # Re-check Steps 1-3 against full un-truncated raw_r2_keys from receipt + Parquet.
        if _is_harvest_summary_scraper_log(silver_r2_key, raw_r2_keys):
            return {
                "status": "excluded",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "raw_r2_keys": raw_r2_keys,
                "excluded_reason": "scraper_log_harvest_summary",
                "detail": "Control-plane harvest_summary*.json scraper log excluded from Ring-0.",
            }
        if _check_pl94_171_superseded(silver_r2_key, raw_r2_keys):
            return {
                "status": "excluded",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "raw_r2_keys": raw_r2_keys,
                "excluded_reason": "pl94_171_superseded_by_w6_dreams",
                "detail": "Raw P.L. 94-171 geo header superseded by W6 DREAMS.",
            }

        post_hard_block = _check_hard_block_paths(
            silver_r2_key,
            raw_r2_keys,
            source_group=source_group,
            columns=columns,
        )
        if post_hard_block is not None:
            return {
                "status": "excluded",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "raw_r2_keys": raw_r2_keys,
                "excluded_reason": "hard_block_path",
                "detail": post_hard_block,
            }

        if _is_ny_socrata_finance_1000_cap(silver_r2_key, raw_r2_keys, num_rows):
            return {
                "status": "excluded",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "raw_r2_keys": raw_r2_keys,
                "excluded_reason": "superseded_socrata_finance_1000_cap",
                "detail": "Superseded NY Socrata finance 1,000-row capped snapshot.",
            }

        if num_rows == 0:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": 0,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": raw_r2_keys,
                "reason": "empty_parquet",
                "detail": "Parquet has zero rows.",
            }

        if not raw_r2_keys and not cand_source_urls:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": [],
                "reason": "missing_source_provenance",
                "detail": "Enclave artifact lacks both raw_r2_keys and source_urls.",
            }

        if not raw_sha_map:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": raw_r2_keys,
                "reason": "missing_raw_sha256_provenance",
                "detail": "Enclave artifact lacks raw_sha256 / raw_input_sha256 provenance.",
            }

        # Sample up to 500 rows for PII + SSN + headerless inspection.
        sample_rows = _sample_parquet_rows(pf, DEFAULT_PROMOTE_SAMPLE_ROWS)
        ssn_cols_direct = _scan_sample_for_ssn_columns(sample_rows)
        entity_grain = "public_facility" if family == "geojson" else "voter_aggregate"

        eval_keys = raw_r2_keys if raw_r2_keys else [""]
        pii_reasons: list[str] = []
        pii_cols: list[str] = []
        ssn_cols: list[str] = list(ssn_cols_direct)
        for idx, rk in enumerate(eval_keys):
            pii_res = has_individual_pii(
                columns,
                sample_rows=sample_rows if idx == 0 else None,
                r2_key=rk,
                source_group=source_group,
                entity_grain=entity_grain,  # type: ignore[arg-type]
                license_class="",
                enforce_license_gate=False,
            )
            if pii_res["has_pii"]:
                if pii_res["reason"] not in pii_reasons:
                    pii_reasons.append(str(pii_res["reason"]))
                for c in pii_res["pii_columns"]:
                    if c not in pii_cols:
                        pii_cols.append(c)
                for c in pii_res["ssn_columns"]:
                    if c not in ssn_cols:
                        ssn_cols.append(c)

        if pii_reasons or ssn_cols:
            if ssn_cols and not any("ssn_values" in r for r in pii_reasons):
                pii_reasons.append(f"ssn_values:{','.join(ssn_cols[:5])}")
            return {
                "status": "excluded",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "raw_r2_keys": raw_r2_keys,
                "excluded_reason": "individual_pii_detected",
                "detail": "; ".join(pii_reasons[:5]),
                "pii_columns": pii_cols[:10],
                "ssn_columns": ssn_cols[:10],
            }

        # Optional deterministic --repair-reparse pass (FL-19/NYC-22 headers, subtotal stripping,
        # CVR Unnamed:* cleanup, GeoJSON CRS reparse hook).
        orig_enclave_sha = actual_sha
        reparse_repair_tag = ""
        repaired_conservation: dict[str, Any] | None = None
        if repair_reparse:
            did_repair, repair_tag, repair_cons = _attempt_reparse_repair(
                tmp_pq,
                family=family,
                silver_r2_key=silver_r2_key,
                raw_r2_keys=raw_r2_keys,
                source_group=source_group,
                local_corpora_root=local_corpora_root,
                client=client,
                prior_conservation=(
                    enclave_receipt.get("conservation")
                    if isinstance(enclave_receipt, Mapping)
                    else None
                ),
                cvr_reparse_fn=cvr_reparse_fn,
                geojson_reparse_fn=geojson_reparse_fn,
            )
            if did_repair:
                reparse_repair_tag = repair_tag
                repaired_conservation = repair_cons
                actual_sha, actual_md5, actual_bytes = sha256_and_md5_file(tmp_pq)
                pf = pq.ParquetFile(tmp_pq)
                num_rows = int(pf.metadata.num_rows)
                columns = list(pf.schema_arrow.names)
                sample_rows = _sample_parquet_rows(pf, DEFAULT_PROMOTE_SAMPLE_ROWS)
                pii_reasons = []
                pii_cols = []
                ssn_cols = list(_scan_sample_for_ssn_columns(sample_rows))
                for idx, rk in enumerate(eval_keys):
                    pii_res = has_individual_pii(
                        columns,
                        sample_rows=sample_rows if idx == 0 else None,
                        r2_key=rk,
                        source_group=source_group,
                        entity_grain=entity_grain,  # type: ignore[arg-type]
                        license_class="",
                        enforce_license_gate=False,
                    )
                    if pii_res["has_pii"]:
                        if pii_res["reason"] not in pii_reasons:
                            pii_reasons.append(str(pii_res["reason"]))
                        for c in pii_res["pii_columns"]:
                            if c not in pii_cols:
                                pii_cols.append(c)
                        for c in pii_res["ssn_columns"]:
                            if c not in ssn_cols:
                                ssn_cols.append(c)
                if pii_reasons or ssn_cols:
                    return {
                        "status": "excluded",
                        "enclave_r2_key": silver_r2_key,
                        "family": family,
                        "row_count": num_rows,
                        "raw_r2_keys": raw_r2_keys,
                        "excluded_reason": "individual_pii_detected",
                        "detail": "; ".join(pii_reasons[:5]),
                        "pii_columns": pii_cols[:10],
                        "ssn_columns": ssn_cols[:10],
                    }

        # Check needs_reparse triggers (headerless / NYC EDLevel / subtotals).
        reparse_hit = _check_tabular_needs_reparse(
            pf,
            silver_r2_key=silver_r2_key,
            raw_r2_keys=raw_r2_keys,
            family=family,
            sample_rows=sample_rows,
        )
        if reparse_hit is not None:
            reparse_reason, reparse_detail = reparse_hit
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": raw_r2_keys,
                "reason": reparse_reason,
                "detail": reparse_detail,
            }

        # Detect legitimate non-finance 1k Socrata / 2k ArcGIS caps for source_gaps tagging.
        gap_record = _detect_truncation_cap_gap(
            silver_r2_key=silver_r2_key,
            family=family,
            raw_r2_keys=raw_r2_keys,
            row_count=num_rows,
            receipt=enclave_receipt,
        )

        # Stage candidate into isolated temp audit root and run full public audit P0 gate.
        cand_name = target_filename or fname
        ring0_r2_key = f"silver/v1/{family}/{cand_name}"
        audit_root = tmp_dir / "audit_stage"
        cand_pq = audit_root / family / cand_name
        _link_or_copy(tmp_pq, cand_pq)
        try:
            repair_extra = (
                {"enclave_source_sha256": orig_enclave_sha, "reparse_repair": reparse_repair_tag}
                if reparse_repair_tag
                else None
            )
            cand_rec_path, _cand_rec = _write_sanitized_ring0_receipt(
                cand_pq,
                ring0_r2_key=ring0_r2_key,
                enclave_sha256=actual_sha,
                enclave_receipt=enclave_receipt,
                raw_r2_keys=raw_r2_keys,
                raw_sha256_map=raw_sha_map,
                family=family,
                source_group=source_group,
                bucket=bucket,
                gap_record=gap_record,
                conservation_override=repaired_conservation,
                extra_meta_updates=repair_extra,
            )
        except ValueError as exc:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": raw_r2_keys,
                "reason": "ring0_receipt_sanitization_failed",
                "detail": _redact_private_detail(str(exc)),
            }

        try:
            audit_res = audit_silver_directory(
                audit_root,
                schema_catalog_path=schema_catalog_path,
                visibility="public",
                require_receipts=True,
                workers=1,
            )
        except ValueError as exc:
            dest_pq = out_stage / ring0_r2_key
            dest_pq.unlink(missing_ok=True)
            receipt_path_for(dest_pq).unlink(missing_ok=True)
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": raw_r2_keys,
                "reason": "parquet_data_private_path_leak",
                "detail": _redact_private_detail(
                    str(exc),
                    fallback=(
                        "Parquet data or audit payload contained a forbidden private path "
                        "or secret token (redacted)."
                    ),
                ),
            }
        if audit_res["verdict"] != "PASS" or int(audit_res["p0_failure_count"]) != 0:
            p0_list = list(audit_res.get("p0_failures") or [])
            gates = {str(f.get("gate") or "") for f in p0_list}
            if gates & _PUBLIC_AUDIT_PII_OR_LEAK_GATES:
                excl_reason = (
                    "individual_pii_detected"
                    if gates & {"pii_column_gate", "ssn_pattern_in_values"}
                    else "audit_p0_quarantine_or_leak"
                )
                return {
                    "status": "excluded",
                    "enclave_r2_key": silver_r2_key,
                    "family": family,
                    "row_count": num_rows,
                    "raw_r2_keys": raw_r2_keys,
                    "excluded_reason": excl_reason,
                    "detail": p0_list[:5],
                }
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": raw_r2_keys,
                "reason": "audit_public_p0_failure",
                "detail": p0_list[:5],
            }

        # Verified Ring-0 clean! Copy Parquet + sanitized receipt into out_stage.
        dest_pq = out_stage / ring0_r2_key
        dest_pq.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tmp_pq, dest_pq)
        shutil.copy2(cand_rec_path, receipt_path_for(dest_pq))

        return {
            "status": "promoted",
            "enclave_r2_key": silver_r2_key,
            "enclave_sha256": actual_sha,
            "ring0_r2_key": ring0_r2_key,
            "family": family,
            "row_count": num_rows,
            "parquet_bytes": actual_bytes,
            "parquet_sha256": actual_sha,
            "parquet_md5": actual_md5,
            "raw_r2_keys": raw_r2_keys,
            "gap_tagged": gap_record is not None,
        }
    finally:
        tmp_dir_obj.cleanup()


def promote_enclave(
    *,
    private_catalog: Mapping[str, Any],
    out_stage: Path,
    report_out: Path,
    needs_reparse_out: Path,
    promoted_private_keys_out: Path,
    schema_catalog_path: Path | None = None,
    client: R2Client | None = None,
    local_corpora_root: Path | None = None,
    existing_public_keys: Sequence[str] = (),
    bucket: str = DEFAULT_RAW_BUCKET,
    compact_series: bool = True,
    workers: int = 4,
    limit: int | None = None,
    repair_reparse: bool = False,
    cvr_reparse_fn: Any | None = None,
    geojson_reparse_fn: Any | None = None,
) -> dict[str, Any]:
    """Promote verified zero-PII private-enclave Parquets into Ring-0 staging."""
    schema_lookup = _load_schema_catalog_lookup(schema_catalog_path)
    families_map = private_catalog.get("families") or {}
    if not isinstance(families_map, Mapping):
        raise ValueError("private_catalog['families'] must be a JSON object.")

    used_names_by_family: dict[str, set[str]] = defaultdict(set)
    for pk in existing_public_keys:
        parts = str(pk).strip().split("/")
        if len(parts) >= 4 and parts[0] == "silver" and parts[1] == "v1":
            used_names_by_family[parts[2]].add(parts[-1])

    work_items: list[tuple[str, Mapping[str, Any], str]] = []
    for fam in sorted(families_map.keys()):
        f_entry = families_map[fam]
        if not isinstance(f_entry, Mapping):
            continue
        arts = sorted(
            (a for a in (f_entry.get("artifacts") or ()) if isinstance(a, Mapping)),
            key=lambda a: str(a.get("silver_r2_key") or ""),
        )
        for art in arts:
            srk = str(art.get("silver_r2_key") or "").strip()
            sha = str(art.get("parquet_sha256") or "0" * 64).strip().lower()
            target_name = _derive_ring0_filename(
                Path(srk).name,
                enclave_sha256=sha,
                used_names=used_names_by_family[str(fam)],
            )
            work_items.append((str(fam), art, target_name))
            if limit is not None and len(work_items) >= int(limit):
                break
        if limit is not None and len(work_items) >= int(limit):
            break

    results: list[dict[str, Any]] = []
    if len(work_items) <= 1 or workers <= 1:
        for fam, art, target_name in work_items:
            results.append(
                _evaluate_one_enclave_artifact(
                    family=fam,
                    artifact=art,
                    schema_catalog_path=schema_catalog_path,
                    schema_lookup=schema_lookup,
                    out_stage=out_stage,
                    client=client,
                    local_corpora_root=local_corpora_root,
                    bucket=bucket,
                    target_filename=target_name,
                    repair_reparse=repair_reparse,
                    cvr_reparse_fn=cvr_reparse_fn,
                    geojson_reparse_fn=geojson_reparse_fn,
                )
            )
    else:
        max_w = max(1, min(int(workers), len(work_items)))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [
                pool.submit(
                    _evaluate_one_enclave_artifact,
                    family=fam,
                    artifact=art,
                    schema_catalog_path=schema_catalog_path,
                    schema_lookup=schema_lookup,
                    out_stage=out_stage,
                    client=client,
                    local_corpora_root=local_corpora_root,
                    bucket=bucket,
                    target_filename=target_name,
                    repair_reparse=repair_reparse,
                    cvr_reparse_fn=cvr_reparse_fn,
                    geojson_reparse_fn=geojson_reparse_fn,
                )
                for fam, art, target_name in work_items
            ]
            for fut in as_completed(futs):
                results.append(fut.result())

    promoted = sorted(
        (r for r in results if r["status"] == "promoted"),
        key=lambda r: str(r["enclave_r2_key"]),
    )
    excluded = sorted(
        (r for r in results if r["status"] == "excluded"),
        key=lambda r: str(r["enclave_r2_key"]),
    )
    needs_reparse = sorted(
        (r for r in results if r["status"] == "needs_reparse"),
        key=lambda r: str(r["enclave_r2_key"]),
    )

    # Record ALL original promoted enclave keys BEFORE optional series compaction so pruning works.
    promoted_private_keys = sorted(r["enclave_r2_key"] for r in promoted)

    compacted_series: list[dict[str, Any]] = []
    if compact_series and len(promoted) >= 2:
        promoted, compacted_series = _compact_homogeneous_series(
            promoted_items=promoted,
            out_stage=out_stage,
            schema_catalog_path=schema_catalog_path,
            bucket=bucket,
            existing_public_keys=existing_public_keys,
        )

    excluded_by_reason = dict(sorted(Counter(r["excluded_reason"] for r in excluded).items()))
    needs_reparse_by_reason = dict(sorted(Counter(r["reason"] for r in needs_reparse).items()))

    needs_reparse_doc = {
        "schema_version": H1_NEEDS_REPARSE_SCHEMA_VERSION,
        "generated_at_utc": _utc_now(),
        "count": len(needs_reparse),
        "by_reason": needs_reparse_by_reason,
        "items": [
            {
                "silver_r2_key": r["enclave_r2_key"],
                "family": r["family"],
                "row_count": r.get("row_count"),
                "parquet_sha256": r.get("parquet_sha256"),
                "raw_r2_keys": r.get("raw_r2_keys") or [],
                "reason": r["reason"],
                "detail": r.get("detail"),
            }
            for r in needs_reparse
        ],
    }

    report_doc = {
        "schema_version": H1_REPORT_SCHEMA_VERSION,
        "generated_at_utc": _utc_now(),
        "bucket": bucket,
        "summary": {
            "total_evaluated": len(results),
            "promoted_enclave_count": len(promoted_private_keys),
            "promoted_ring0_count": len(promoted),
            "promoted_rows": sum(int(r.get("row_count") or 0) for r in promoted),
            "promoted_bytes": sum(int(r.get("parquet_bytes") or 0) for r in promoted),
            "compacted_series_count": len(compacted_series),
            "excluded_count": len(excluded),
            "excluded_by_reason": excluded_by_reason,
            "needs_reparse_count": len(needs_reparse),
            "needs_reparse_by_reason": needs_reparse_by_reason,
            "gap_tagged_count": sum(1 for r in promoted if r.get("gap_tagged")),
        },
        "promoted": promoted,
        "compacted_series": compacted_series,
        "excluded": excluded,
        "needs_reparse": needs_reparse,
    }

    assert_no_private_leaks(needs_reparse_doc, label=needs_reparse_out.name)
    assert_no_private_leaks(report_doc, label=report_out.name)

    write_text_atomic(
        json.dumps(needs_reparse_doc, indent=2, sort_keys=True) + "\n",
        needs_reparse_out,
    )
    write_text_atomic(
        json.dumps(report_doc, indent=2, sort_keys=True) + "\n",
        report_out,
    )
    keys_text = ("\n".join(promoted_private_keys) + "\n") if promoted_private_keys else ""
    write_text_atomic(keys_text, promoted_private_keys_out)
    return report_doc


def _is_pre_agg_public_summary(r2_key: str) -> bool:
    low = r2_key.lower()
    return any(low.endswith(suf) for suf in _PRE_AGG_PUBLIC_SUFFIXES)


def _is_k11_disclosure_key(r2_key: str) -> bool:
    low = r2_key.lower()
    return any(low.endswith(suf) for suf in _K11_DISCLOSURE_SUFFIXES)


def _find_local_pre_normalized_parquet(
    r2_key: str,
    corpora_root: Path | None,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
) -> Path | None:
    """Reuse an exact local copy under ``corpora_root`` before downloading from R2."""
    if corpora_root is None or not corpora_root.is_dir():
        return None
    candidates: list[Path] = []
    if r2_key.startswith("companions-cache/eavs_big_harvests/"):
        rel = r2_key.removeprefix("companions-cache/eavs_big_harvests/")
        candidates.append(corpora_root / "eavs_big_harvests" / rel)
    candidates.append(corpora_root / r2_key)
    if r2_key.startswith("companions-cache/"):
        candidates.append(corpora_root / r2_key.removeprefix("companions-cache/"))

    for cand in candidates:
        if not cand.is_file():
            continue
        if expected_size is not None and expected_size > 0:
            if cand.stat().st_size != expected_size:
                continue
        if expected_sha256 and _SHA256_LOWER_HEX_RE.match(expected_sha256.lower()):
            actual_sha, _, _ = sha256_and_md5_file(cand)
            if actual_sha.lower() != expected_sha256.lower():
                continue
        return cand
    return None


def _check_k11_small_cell_disclosure(
    pf: pq.ParquetFile,
    *,
    parquet_bytes: int,
    threshold: int = DEFAULT_K11_THRESHOLD,
    max_scan_bytes: int | None = None,
    require_verifiable_counts: bool = False,
) -> tuple[bool, str, dict[str, Any]]:
    """Fail-closed ``k >= 11`` small-cell scan reusing ``audit_silver_outputs`` helpers."""
    eff_max_bytes = DEFAULT_K11_MAX_SCAN_BYTES if max_scan_bytes is None else max_scan_bytes
    if parquet_bytes > eff_max_bytes:
        return (
            False,
            "k11_disclosure_unverifiable_oversized",
            {"parquet_bytes": parquet_bytes, "max_scan_bytes": eff_max_bytes},
        )
    num_rows = int(pf.metadata.num_rows)
    col_names = list(pf.schema_arrow.names)
    data_cols = [c for c in col_names if not c.startswith("_source_") and c not in _PROVENANCE_COLS]
    count_cols = [
        c for c in data_cols if _is_derived_count_column(c, pf.schema_arrow.field(c).type)
    ]
    string_count_cols = [
        c
        for c in data_cols
        if _is_string_like_arrow_type(pf.schema_arrow.field(c).type)
        and _is_derived_count_column(c, pa.float64())
    ]

    if num_rows <= 0 or (not count_cols and not string_count_cols):
        if require_verifiable_counts:
            return (
                False,
                "k11_no_verifiable_count_columns",
                {"count_cols_checked": 0, "num_rows": num_rows},
            )
        return True, "", {"count_cols_checked": 0, "num_rows": num_rows}

    leak_count = 0
    leak_samples: list[dict[str, Any]] = []
    if count_cols:
        for batch in pf.iter_batches(columns=count_cols, batch_size=262_144):
            for col_idx, col_name in enumerate(count_cols):
                arr, mask = _small_cell_mask_and_array(batch.column(col_idx), threshold)
                hit_count = int(pc.sum(mask).as_py() or 0)
                if hit_count > 0:
                    leak_count += hit_count
                    if len(leak_samples) < 5:
                        bad_vals = pc.filter(arr, mask).slice(0, 5 - len(leak_samples)).to_pylist()
                        for v in bad_vals:
                            leak_samples.append({"col": col_name, "value": v})

    verified_string_cols: set[str] = set()
    if string_count_cols:
        for batch in pf.iter_batches(columns=string_count_cols, batch_size=262_144):
            for col_idx, col_name in enumerate(string_count_cols):
                arr = batch.column(col_idx)
                if pa.types.is_dictionary(arr.type):
                    arr = arr.dictionary_decode()
                for raw_val in arr.to_pylist():
                    if raw_val is None:
                        continue
                    cleaned = str(raw_val).strip().replace(",", "")
                    if not cleaned or not _PURE_NUMERIC_STR_RE.match(cleaned):
                        continue
                    try:
                        num_val = float(cleaned)
                    except ValueError:
                        continue
                    verified_string_cols.add(col_name)
                    if 0.0 < num_val < float(threshold):
                        leak_count += 1
                        if len(leak_samples) < 5:
                            leak_samples.append({"col": col_name, "value": raw_val})

    if leak_count > 0:
        return (
            False,
            "small_cell_disclosure_below_k11",
            {
                "k_min_threshold": threshold,
                "leak_count": leak_count,
                "samples": leak_samples[:5],
            },
        )

    total_checked = len(count_cols) + len(verified_string_cols)
    if total_checked == 0:
        if require_verifiable_counts:
            return (
                False,
                "k11_no_verifiable_count_columns",
                {"count_cols_checked": 0, "num_rows": num_rows},
            )
        return True, "", {"count_cols_checked": 0, "num_rows": num_rows}

    return True, "", {"count_cols_checked": total_checked, "k_min_verified": threshold}


def _parse_catalog_columns(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if x is not None and str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if x is not None and str(x).strip()]
        except json.JSONDecodeError:
            return []
    return []


def _clean_str(val: Any) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def _sanitize_public_url_list(urls: Sequence[Any], *, max_items: int = 200) -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for item in urls:
        s = _clean_str(item)
        if not s or "silver_private" in s.lower():
            continue
        try:
            assert_no_private_leaks(s, label="source_url")
        except ValueError:
            continue
        if s not in seen:
            seen.add(s)
            clean.append(s)
            if len(clean) >= max_items:
                break
    return clean


def _load_lineage_index(lineage_json_path: Path | None) -> dict[str, Any]:
    """Build suffix/exact/basename lookup maps from ``parquet_to_raw_lineage.v1.json``."""
    index: dict[str, Any] = {
        "exact": {},
        "suffix": {},
        "ambiguous_suffixes": set(),
        "basename": {},
        "ambiguous_basenames": set(),
    }
    if lineage_json_path is None or not lineage_json_path.is_file():
        return index

    def _register_suffix(suf: str, entry: dict[str, Any]) -> None:
        if not suf:
            return
        existing = index["suffix"].get(suf)
        if existing is not None and existing["dataset_key"] != entry["dataset_key"]:
            index["ambiguous_suffixes"].add(suf)
        else:
            index["suffix"][suf] = entry

    doc = json.loads(lineage_json_path.read_text(encoding="utf-8"))
    raw_datasets = doc.get("datasets") if isinstance(doc, Mapping) else None
    pairs: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(raw_datasets, Mapping):
        for dk, dv in raw_datasets.items():
            if isinstance(dv, Mapping):
                pairs.append((str(dk).strip(), dv))
    elif isinstance(raw_datasets, list):
        for idx, item in enumerate(raw_datasets):
            if isinstance(item, Mapping):
                dk = _clean_str(
                    item.get("dataset_key")
                    or item.get("r2_key")
                    or item.get("artifact")
                    or f"dataset_{idx}"
                )
                pairs.append((dk, item))

    for dk, rec in pairs:
        entry = {"dataset_key": dk, "record": rec}
        if dk:
            index["exact"][dk] = entry
            if ":" in dk:
                prefix, rest = dk.split(":", 1)
                rest_clean = rest.strip().lstrip("/")
                if rest_clean:
                    _register_suffix(rest_clean, entry)
                    if prefix.strip():
                        _register_suffix(f"{prefix.strip()}/{rest_clean}", entry)
                        _register_suffix(f"companions-cache/{prefix.strip()}/{rest_clean}", entry)
        for field in ("r2_key", "parquet_r2_key", "artifact"):
            val = _clean_str(rec.get(field))
            if val:
                index["exact"][val] = entry
                _register_suffix(val.lstrip("/"), entry)

        basenames: set[str] = set()
        if dk:
            tail = dk.split(":", 1)[-1]
            basenames.add(Path(tail).name)
        for field in ("r2_key", "parquet_r2_key", "artifact"):
            val = _clean_str(rec.get(field))
            if val:
                basenames.add(Path(val).name)
        for bn in basenames:
            if not bn or not bn.endswith(".parquet"):
                continue
            if bn in index["basename"] and index["basename"][bn]["dataset_key"] != dk:
                index["ambiguous_basenames"].add(bn)
            else:
                index["basename"][bn] = entry
    return index


def _match_lineage_entry(
    r2_key: str,
    lineage_index: Mapping[str, Any],
) -> dict[str, Any] | None:
    if not lineage_index or not r2_key:
        return None
    exact: Mapping[str, Any] = lineage_index.get("exact") or {}
    suffix_map: Mapping[str, Any] = lineage_index.get("suffix") or {}
    ambiguous_suffixes: set[str] = lineage_index.get("ambiguous_suffixes") or set()
    basename_map: Mapping[str, Any] = lineage_index.get("basename") or {}
    ambiguous: set[str] = lineage_index.get("ambiguous_basenames") or set()

    if r2_key in exact:
        return dict(exact[r2_key])
    stripped = r2_key.removeprefix("companions-cache/")
    for cand in (
        r2_key,
        stripped,
        stripped.removeprefix("eavs_big_harvests/"),
    ):
        if cand in exact:
            return dict(exact[cand])
        if cand in suffix_map and cand not in ambiguous_suffixes:
            return dict(suffix_map[cand])
    if r2_key.startswith("companions-cache/") and "/" in stripped:
        head, tail = stripped.split("/", 1)
        colon_key = f"{head}:{tail}"
        if colon_key in exact:
            return dict(exact[colon_key])

    best_match: dict[str, Any] | None = None
    best_len = 0
    for suf, entry in suffix_map.items():
        if suf in ambiguous_suffixes:
            continue
        if len(suf) > best_len and (r2_key == suf or r2_key.endswith("/" + suf)):
            best_len = len(suf)
            best_match = dict(entry)
    if best_match is not None:
        return best_match

    bn = Path(r2_key).name
    if bn in basename_map and bn not in ambiguous:
        return dict(basename_map[bn])
    return None


def _extract_lineage_provenance(
    lineage_match: Mapping[str, Any] | None,
    *,
    bucket: str,
) -> dict[str, Any]:
    """Extract clean ``raw_r2_keys``, ``source_urls``, ``trace_status``, and SHA counts."""
    if not isinstance(lineage_match, Mapping):
        return {
            "lineage_dataset_key": "",
            "trace_status": "",
            "raw_r2_keys": [],
            "source_urls": [],
            "raw_sha_count": 0,
        }
    rec = lineage_match.get("record")
    if not isinstance(rec, Mapping):
        rec = {}
    dataset_key = _clean_str(lineage_match.get("dataset_key"))
    trace_status = _clean_str(rec.get("trace_status"))

    raw_keys: set[str] = set()
    urls: list[str] = []
    sha_keys: set[str] = set()

    for u in rec.get("source_urls") or ():
        us = _clean_str(u)
        if us:
            urls.append(us)
            rk_u = _extract_r2_key_from_url(us)
            if rk_u:
                raw_keys.add(rk_u)

    for field in ("raw_sources", "direct_inputs", "raw_inputs"):
        items = rec.get(field)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str):
                s = item.strip()
                if not s or "silver_private" in s.lower():
                    continue
                if s.startswith(("http://", "https://", "r2://")):
                    urls.append(s)
                    rk_u = _extract_r2_key_from_url(s)
                    if rk_u:
                        raw_keys.add(rk_u)
                else:
                    try:
                        assert_no_private_leaks(s, label="lineage_raw_source")
                    except ValueError:
                        continue
                    raw_keys.add(s)
            elif isinstance(item, Mapping):
                for kf in ("r2_key", "raw_r2_key", "key"):
                    kv = _clean_str(item.get(kf))
                    if kv and "silver_private" not in kv.lower():
                        try:
                            assert_no_private_leaks(kv, label="lineage_r2_key")
                        except ValueError:
                            continue
                        raw_keys.add(kv)
                for uf in ("source_url", "url"):
                    uv = _clean_str(item.get(uf))
                    if uv:
                        urls.append(uv)
                        rk_u = _extract_r2_key_from_url(uv)
                        if rk_u:
                            raw_keys.add(rk_u)
                for sf in ("sha256", "original_sha256"):
                    sv = _clean_str(item.get(sf)).lower()
                    if _SHA256_LOWER_HEX_RE.match(sv):
                        sha_keys.add(sv)

    clean_keys = sorted(raw_keys)
    clean_urls = _sanitize_public_url_list(urls)
    if not clean_urls and clean_keys:
        clean_urls = [f"r2://{bucket}/{rk}" for rk in clean_keys]

    return {
        "lineage_dataset_key": dataset_key,
        "trace_status": trace_status,
        "raw_r2_keys": clean_keys,
        "source_urls": clean_urls,
        "raw_sha_count": len(sha_keys),
    }


def _load_sibling_pre_normalized_receipt(
    *,
    r2_key: str,
    local_path: Path | None,
    client: R2Client | None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Load sibling ``<r2_key>.sha256.json`` from verified ``local_path`` or R2."""
    rec_key = f"{r2_key}.sha256.json"
    if local_path is not None:
        cand = receipt_path_for(local_path)
        if cand.is_file():
            try:
                parsed = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    return rec_key, parsed
            except (OSError, json.JSONDecodeError):
                return None, None

    if client is not None and hasattr(client, "stream_verify_object"):
        try:
            res = client.stream_verify_object(
                rec_key,
                capture_max_bytes=DEFAULT_RECEIPT_MAX_BYTES,
            )
            if res.body is not None:
                parsed = json.loads(res.body.decode("utf-8"))
                if isinstance(parsed, dict):
                    return rec_key, parsed
        except Exception as exc:
            if _is_r2_not_found_error(exc) or isinstance(exc, (KeyError, json.JSONDecodeError)):
                return None, None
            raise
    return None, None


def _extract_pre_normalized_receipt_provenance(
    receipt: Mapping[str, Any] | None,
    *,
    bucket: str,
) -> dict[str, Any]:
    """Extract clean provenance fields from a pre-normalized sibling ``.sha256.json``."""
    if not isinstance(receipt, Mapping):
        return {
            "source_urls": [],
            "raw_r2_keys": [],
            "raw_input_sha256_count": 0,
            "adapter_id": "",
            "parser_version": "",
            "entity_grain": "",
        }
    extra = receipt.get("extra_meta")
    extra_map = extra if isinstance(extra, Mapping) else {}

    raw_keys: set[str] = set()
    raw_shas_all = extract_receipt_shas(dict(receipt))
    for field in ("raw_sha256", "raw_input_sha256"):
        val = receipt.get(field)
        if isinstance(val, Mapping):
            for k, v in val.items():
                ks = _clean_str(k)
                vs = _clean_str(v).lower()
                if ks and "silver_private" not in ks.lower():
                    try:
                        assert_no_private_leaks(ks, label="receipt_raw_key")
                    except ValueError:
                        continue
                    raw_keys.add(ks)
                    if _SHA256_LOWER_HEX_RE.match(vs):
                        raw_shas_all[ks] = vs

    single_rk = _clean_str(extra_map.get("source_r2_key"))
    if single_rk and "silver_private" not in single_rk.lower():
        try:
            assert_no_private_leaks(single_rk, label="receipt_source_r2_key")
            raw_keys.add(single_rk)
        except ValueError:
            pass
    many_rks = extra_map.get("source_r2_keys")
    if isinstance(many_rks, (list, tuple)):
        for item in many_rks:
            s = _clean_str(item)
            if s and "silver_private" not in s.lower():
                try:
                    assert_no_private_leaks(s, label="receipt_source_r2_keys")
                    raw_keys.add(s)
                except ValueError:
                    continue

    raw_urls = receipt.get("source_urls")
    urls = _sanitize_public_url_list(raw_urls if isinstance(raw_urls, list) else [])
    for u in urls:
        rk_u = _extract_r2_key_from_url(u)
        if rk_u:
            raw_keys.add(rk_u)

    clean_keys = sorted(raw_keys)
    if not urls and clean_keys:
        urls = [f"r2://{bucket}/{rk}" for rk in clean_keys if rk.startswith(("raw/", "manifests/"))]

    return {
        "source_urls": urls,
        "raw_r2_keys": clean_keys,
        "raw_input_sha256_count": len(raw_shas_all),
        "adapter_id": _clean_str(receipt.get("adapter_id")),
        "parser_version": _clean_str(receipt.get("parser_version")),
        "entity_grain": _clean_str(receipt.get("entity_grain")),
    }


def _evaluate_one_pre_normalized(
    *,
    record: Mapping[str, Any],
    corpora_root: Path | None,
    client: R2Client | None,
    lineage_index: Mapping[str, Any] | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, Any]:
    """Inspect and gate one ``skip_already_parquet`` candidate for Ring-0 indexing."""
    rk = _clean_str(record.get("r2_key"))
    sg = _clean_str(record.get("source_group"))
    source_slug = _clean_str(record.get("source_slug"))
    license_class = _clean_str(record.get("license_class"))
    source_trust = _clean_str(record.get("source_trust"))
    raw_sb = record.get("stored_bytes")
    expected_size = (
        int(raw_sb) if raw_sb is not None and not pd.isna(raw_sb) and int(raw_sb) > 0 else None
    )
    raw_sha = _clean_str(record.get("sha256")).lower()
    expected_sha = raw_sha if _SHA256_LOWER_HEX_RE.match(raw_sha) else None
    catalog_cols = _parse_catalog_columns(record.get("columns_json"))

    if not rk or rk.startswith(("silver/v1/", "silver_private/")):
        return {
            "status": "excluded",
            "r2_key": rk,
            "source_group": sg,
            "reason": "invalid_pre_normalized_prefix",
            "detail": "Key belongs to silver/ or silver_private/ namespace.",
        }

    is_pre_agg = _is_pre_agg_public_summary(rk)
    pre_path_block = is_path_hard_blocked(rk, sg, allowlist_key=rk, columns=catalog_cols)
    if pre_path_block is not None and not is_pre_agg:
        return {
            "status": "excluded",
            "r2_key": rk,
            "source_group": sg,
            "reason": "hard_block_path_individual_grain",
            "detail": pre_path_block,
        }

    local_path = _find_local_pre_normalized_parquet(
        rk,
        corpora_root,
        expected_size=expected_size,
        expected_sha256=expected_sha,
    )
    tmp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
    try:
        if local_path is not None:
            inspect_path = local_path
        else:
            if client is None:
                return {
                    "status": "excluded",
                    "r2_key": rk,
                    "source_group": sg,
                    "reason": "unavailable_offline",
                    "detail": "Not found under corpora_root and no R2 client provided.",
                }
            tmp_dir_obj = tempfile.TemporaryDirectory(prefix="h1_prenorm_")
            inspect_path = Path(tmp_dir_obj.name) / Path(rk).name
            client.download_to_file(rk, inspect_path, expected_size=expected_size)

        pq_sha, pq_md5, pq_bytes = sha256_and_md5_file(inspect_path)
        if expected_sha and pq_sha.lower() != expected_sha.lower():
            return {
                "status": "excluded",
                "r2_key": rk,
                "source_group": sg,
                "reason": "sha256_mismatch",
                "detail": f"Expected sha256 {expected_sha} != actual {pq_sha}",
            }
        try:
            pf = pq.ParquetFile(inspect_path)
        except Exception as exc:
            return {
                "status": "excluded",
                "r2_key": rk,
                "source_group": sg,
                "reason": "unreadable_parquet",
                "detail": _redact_private_detail(
                    str(exc),
                    fallback="Pre-normalized Parquet file unreadable (detail redacted).",
                ),
            }

        row_count = int(pf.metadata.num_rows)
        col_count = int(pf.metadata.num_columns)
        columns = list(pf.schema_arrow.names)
        sample_rows = _sample_parquet_rows(pf, DEFAULT_INDEX_SAMPLE_ROWS)
        ssn_cols_direct = _scan_sample_for_ssn_columns(sample_rows)

        post_path_block = is_path_hard_blocked(rk, sg, allowlist_key=rk, columns=columns)
        if post_path_block is not None and not is_pre_agg:
            return {
                "status": "excluded",
                "r2_key": rk,
                "source_group": sg,
                "reason": "hard_block_path_individual_grain",
                "detail": post_path_block,
            }

        # For recognized pre-aggregated summary files on hard-blocked paths, run strict
        # column + value PII inspection with empty path (zero path allowlists, zero path
        # exemptions) plus mandatory full k >= 11 small-cell disclosure verification.
        if post_path_block is not None and is_pre_agg:
            pii_res = has_individual_pii(
                columns,
                sample_rows=sample_rows,
                r2_key="",
                source_group="",
                license_class="",
                enforce_license_gate=False,
            )
        else:
            pii_res = has_individual_pii(
                columns,
                sample_rows=sample_rows,
                r2_key=rk,
                source_group=sg,
                license_class="",
                enforce_license_gate=False,
            )

        if pii_res["has_pii"] or ssn_cols_direct:
            detail_parts: list[str] = []
            if pii_res["has_pii"]:
                detail_parts.append(str(pii_res["reason"]))
            if ssn_cols_direct and not any("ssn_values" in d for d in detail_parts):
                detail_parts.append(f"ssn_values:{','.join(ssn_cols_direct[:5])}")
            return {
                "status": "excluded",
                "r2_key": rk,
                "source_group": sg,
                "reason": "individual_pii_detected",
                "detail": "; ".join(detail_parts),
            }

        k11_verified: int | None = None
        is_hard_blocked_pre_agg = post_path_block is not None and is_pre_agg
        needs_k11_check = is_hard_blocked_pre_agg or _is_k11_disclosure_key(rk)
        if needs_k11_check:
            ok_k11, k11_reason, k11_detail = _check_k11_small_cell_disclosure(
                pf,
                parquet_bytes=pq_bytes,
                threshold=DEFAULT_K11_THRESHOLD,
                require_verifiable_counts=is_hard_blocked_pre_agg,
            )
            if not ok_k11:
                return {
                    "status": "excluded",
                    "r2_key": rk,
                    "source_group": sg,
                    "reason": k11_reason,
                    "detail": k11_detail,
                }
            if int(k11_detail.get("count_cols_checked") or 0) > 0:
                k11_verified = DEFAULT_K11_THRESHOLD

        # Universal Table Provenance join: sibling .sha256.json + --lineage-json + raw/ self-prov.
        receipt_r2_key, sibling_rec = _load_sibling_pre_normalized_receipt(
            r2_key=rk,
            local_path=local_path,
            client=client,
        )
        if isinstance(sibling_rec, Mapping):
            rec_pq_sha = (
                str(sibling_rec.get("parquet_sha256") or sibling_rec.get("sha256") or "")
                .strip()
                .lower()
            )
            if rec_pq_sha and rec_pq_sha != pq_sha.lower():
                return {
                    "status": "excluded",
                    "r2_key": rk,
                    "source_group": sg,
                    "reason": "receipt_sha256_mismatch",
                    "detail": f"Receipt sha256 {rec_pq_sha} != actual {pq_sha}",
                }
        rec_prov = _extract_pre_normalized_receipt_provenance(sibling_rec, bucket=bucket)
        lineage_match = _match_lineage_entry(rk, lineage_index or {})
        lin_prov = _extract_lineage_provenance(lineage_match, bucket=bucket)

        merged_raw_keys = sorted(set(rec_prov["raw_r2_keys"]) | set(lin_prov["raw_r2_keys"]))
        merged_source_urls = _sanitize_public_url_list(
            [*rec_prov["source_urls"], *lin_prov["source_urls"]]
        )
        raw_input_sha256_count = max(
            int(rec_prov["raw_input_sha256_count"]),
            int(lin_prov["raw_sha_count"]),
        )
        is_raw_self = rk.startswith("raw/")

        if is_raw_self:
            self_url = f"r2://{bucket}/{rk}"
            if self_url not in merged_source_urls:
                merged_source_urls = [self_url, *merged_source_urls]
            if rk not in merged_raw_keys:
                merged_raw_keys = sorted(set(merged_raw_keys) | {rk})
            raw_input_sha256_count = max(raw_input_sha256_count, 1)
            adapter_id = rec_prov["adapter_id"] or "raw_parquet_passthru"
            parser_version = rec_prov["parser_version"] or "raw_parquet.v1"
            trace_status = lin_prov["trace_status"] or "raw_parquet_self"
        else:
            has_documented_prov = bool(merged_source_urls or merged_raw_keys)
            if not has_documented_prov:
                return {
                    "status": "excluded",
                    "r2_key": rk,
                    "source_group": sg,
                    "reason": "missing_documented_provenance",
                    "detail": (
                        "Non-raw pre-normalized Parquet lacks documented source_urls/raw_r2_keys "
                        "from both sibling .sha256.json receipt and lineage manifest."
                    ),
                }
            adapter_id = rec_prov["adapter_id"] or "pre_normalized_parquet"
            parser_version = rec_prov["parser_version"] or "pre_normalized.v1"
            trace_status = lin_prov["trace_status"] or (
                "receipt_documented" if sibling_rec is not None else "lineage_documented"
            )

        admitted_entry: dict[str, Any] = {
            "r2_key": rk,
            "receipt_r2_key": receipt_r2_key,
            "source_group": sg,
            "source_slug": source_slug,
            "license_class": license_class,
            "source_trust": source_trust,
            "lineage_dataset_key": lin_prov["lineage_dataset_key"],
            "trace_status": trace_status,
            "entity_grain": rec_prov["entity_grain"] or "voter_aggregate",
            "adapter_id": adapter_id,
            "parser_version": parser_version,
            "source_urls": merged_source_urls,
            "raw_r2_keys": merged_raw_keys,
            "raw_input_sha256_count": raw_input_sha256_count,
            "row_count": row_count,
            "col_count": col_count,
            "columns": columns,
            "parquet_bytes": pq_bytes,
            "parquet_sha256": pq_sha,
            "parquet_md5": pq_md5,
        }
        if k11_verified is not None:
            admitted_entry["disclosure_k_min_verified"] = k11_verified
        return {
            "status": "admitted",
            "entry": admitted_entry,
        }
    finally:
        if tmp_dir_obj is not None:
            tmp_dir_obj.cleanup()


def index_pre_normalized_parquets(
    *,
    schema_catalog_path: Path,
    out_path: Path,
    corpora_root: Path | None = None,
    lineage_json_path: Path | None = None,
    client: R2Client | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
    workers: int = 4,
    limit: int | None = None,
    include_companions_cache_live: bool = False,
) -> dict[str, Any]:
    """Index ``skip_already_parquet`` objects under fail-closed PII, k>=11 & provenance gates."""
    sc_df = pd.read_parquet(schema_catalog_path)
    lineage_index = _load_lineage_index(lineage_json_path)
    candidates: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    if "route" in sc_df.columns and "r2_key" in sc_df.columns:
        sub = sc_df[sc_df["route"].astype(str) == "skip_already_parquet"]
        for row in sub.to_dict(orient="records"):
            rk = str(row.get("r2_key") or "").strip()
            if not rk or not rk.endswith(".parquet") or rk.endswith(".sha256.json"):
                continue
            if rk in seen_keys:
                continue
            seen_keys.add(rk)
            candidates.append(row)

    if include_companions_cache_live and client is not None:
        for obj in client.list_objects(prefix="companions-cache/"):
            rk = obj.key
            if not rk.endswith(".parquet") or rk.endswith(".sha256.json"):
                continue
            if rk in seen_keys:
                continue
            seen_keys.add(rk)
            candidates.append(
                {
                    "r2_key": rk,
                    "source_group": rk.split("/")[2] if len(rk.split("/")) > 2 else "companions",
                    "stored_bytes": obj.size,
                    "sha256": "",
                    "columns_json": "[]",
                }
            )

    candidates.sort(key=lambda r: str(r.get("r2_key") or ""))
    if limit is not None:
        candidates = candidates[: int(limit)]

    outcomes: list[dict[str, Any]] = []
    if len(candidates) <= 1 or workers <= 1:
        for rec in candidates:
            outcomes.append(
                _evaluate_one_pre_normalized(
                    record=rec,
                    corpora_root=corpora_root,
                    client=client,
                    lineage_index=lineage_index,
                    bucket=bucket,
                )
            )
    else:
        max_w = max(1, min(int(workers), len(candidates)))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [
                pool.submit(
                    _evaluate_one_pre_normalized,
                    record=rec,
                    corpora_root=corpora_root,
                    client=client,
                    lineage_index=lineage_index,
                    bucket=bucket,
                )
                for rec in candidates
            ]
            for fut in as_completed(futs):
                outcomes.append(fut.result())

    admitted = sorted(
        (o["entry"] for o in outcomes if o["status"] == "admitted"),
        key=lambda e: str(e["r2_key"]),
    )
    excluded = sorted(
        (
            {
                "r2_key": o["r2_key"],
                "source_group": o.get("source_group", ""),
                "reason": o["reason"],
                "detail": o.get("detail"),
            }
            for o in outcomes
            if o["status"] == "excluded"
        ),
        key=lambda e: str(e["r2_key"]),
    )
    excluded_by_reason = dict(sorted(Counter(e["reason"] for e in excluded).items()))

    payload: dict[str, Any] = {
        "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
        "generated_at_utc": _utc_now(),
        "bucket": bucket,
        "summary": {
            "admitted_count": len(admitted),
            "admitted_rows": sum(int(e["row_count"]) for e in admitted),
            "admitted_bytes": sum(int(e["parquet_bytes"]) for e in admitted),
            "excluded_count": len(excluded),
            "excluded_by_reason": excluded_by_reason,
        },
        "admitted": admitted,
        "excluded": excluded,
    }
    assert_no_private_leaks(payload, label=out_path.name)
    if _contains_silver_private(payload):
        raise ValueError(
            f"Refusing to emit {out_path.name}: detected silver_private reference in payload."
        )
    write_text_atomic(json.dumps(payload, indent=2, sort_keys=True) + "\n", out_path)
    return payload


def _build_client(
    *,
    env_file: Path | None,
    account_id: str,
    bucket: str,
    max_rps: float,
) -> R2Client:
    token = load_r2_token(env_file=env_file)
    return R2Client(
        account_id=account_id,
        bucket=bucket,
        token=token,
        max_rps=float(max_rps),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_prom = sub.add_parser(
        "promote-enclave",
        help="Zero-reparse promote verified zero-PII private-enclave Parquets into Ring-0.",
    )
    p_prom.add_argument("--private-catalog", type=Path, default=None)
    p_prom.add_argument("--live", action="store_true")
    p_prom.add_argument("--schema-catalog", type=Path, default=None)
    p_prom.add_argument("--out-stage", type=Path, required=True)
    p_prom.add_argument("--report-out", type=Path, required=True)
    p_prom.add_argument("--needs-reparse-out", type=Path, required=True)
    p_prom.add_argument("--promoted-private-keys-out", type=Path, required=True)
    p_prom.add_argument("--env-file", type=Path, default=None)
    p_prom.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p_prom.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p_prom.add_argument("--local-corpora-root", type=Path, default=None)
    p_prom.add_argument("--no-compact-series", action="store_true")
    p_prom.add_argument("--workers", type=int, default=4)
    p_prom.add_argument("--max-rps", type=float, default=3.5)
    p_prom.add_argument("--limit", type=int, default=None)
    p_prom.add_argument(
        "--repair-reparse",
        action="store_true",
        help=(
            "Apply deterministic repairs (FL-19/NYC-22 headers, subtotal stripping, "
            "CVR Unnamed:* cleanup) before public P0 audit gating."
        ),
    )

    p_idx = sub.add_parser(
        "index-pre-normalized",
        help="Index skip_already_parquet datasets under strict PII & k>=11 gates.",
    )
    p_idx.add_argument("--schema-catalog", type=Path, required=True)
    p_idx.add_argument("--out", type=Path, required=True)
    p_idx.add_argument("--corpora-root", type=Path, default=None)
    p_idx.add_argument("--lineage-json", type=Path, default=None)
    p_idx.add_argument("--env-file", type=Path, default=None)
    p_idx.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p_idx.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p_idx.add_argument("--include-companions-cache-live", action="store_true")
    p_idx.add_argument("--workers", type=int, default=4)
    p_idx.add_argument("--max-rps", type=float, default=3.5)
    p_idx.add_argument("--limit", type=int, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "promote-enclave":
        client: R2Client | None = None
        if args.live or args.local_corpora_root is None:
            client = _build_client(
                env_file=args.env_file,
                account_id=args.account_id,
                bucket=args.bucket,
                max_rps=args.max_rps,
            )
        if args.live and args.private_catalog is None:
            assert client is not None
            res = client.stream_verify_object(
                "manifests/silver_private_catalog.v1.json",
                capture_max_bytes=50 * 1024 * 1024,
            )
            if res.body is None:
                raise RuntimeError("Live silver_private_catalog.v1.json exceeded 50 MiB bound.")
            private_catalog = json.loads(res.body.decode("utf-8"))
        elif args.private_catalog is not None:
            private_catalog = json.loads(args.private_catalog.read_text(encoding="utf-8"))
        else:
            raise SystemExit("Either --private-catalog or --live must be specified.")

        existing_public_keys: list[str] = []
        if client is not None:
            existing_public_keys = [o.key for o in client.list_objects(prefix="silver/v1/")]

        report = promote_enclave(
            private_catalog=private_catalog,
            out_stage=args.out_stage,
            report_out=args.report_out,
            needs_reparse_out=args.needs_reparse_out,
            promoted_private_keys_out=args.promoted_private_keys_out,
            schema_catalog_path=args.schema_catalog,
            client=client,
            local_corpora_root=args.local_corpora_root,
            existing_public_keys=existing_public_keys,
            bucket=args.bucket,
            compact_series=not args.no_compact_series,
            workers=args.workers,
            limit=args.limit,
            repair_reparse=bool(args.repair_reparse),
            cvr_reparse_fn=_default_cvr_reparse_fn if args.repair_reparse else None,
            geojson_reparse_fn=_default_geojson_reparse_fn if args.repair_reparse else None,
        )
        print(json.dumps(report["summary"], indent=2, sort_keys=True))
        return 0

    if args.command == "index-pre-normalized":
        client = None
        try:
            client = _build_client(
                env_file=args.env_file,
                account_id=args.account_id,
                bucket=args.bucket,
                max_rps=args.max_rps,
            )
        except RuntimeError:
            if args.corpora_root is None or args.include_companions_cache_live:
                raise
        result = index_pre_normalized_parquets(
            schema_catalog_path=args.schema_catalog,
            out_path=args.out,
            corpora_root=args.corpora_root,
            lineage_json_path=args.lineage_json,
            client=client,
            bucket=args.bucket,
            workers=args.workers,
            limit=args.limit,
            include_companions_cache_live=args.include_companions_cache_live,
        )
        print(json.dumps(result["summary"], indent=2, sort_keys=True))
        return 0

    raise SystemExit(f"Unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
