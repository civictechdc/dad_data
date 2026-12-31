"""Inspect local or private Parquet samples, receipts and raw source keys for promotion."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
import urllib.error

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    R2Client,
    assert_no_private_leaks,
    sha256_and_md5_file,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
)
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION, _emit_receipt_v2, receipt_path_for
from r2_silver_intake.intake.pii_policy import (
    _SSN_VALUE_RE,
    PRIVATE_RESTRICTED_LICENSE,
    is_path_hard_blocked,
)
from r2_silver_intake.intake.writers import (
    sanitize_excluded_input_reasons,
    sanitize_excluded_input_sha256,
)
from r2_silver_intake.io_utils import write_text_atomic

PROMOTER_VERSION = "w5_h1_promoter@1.0.0"

DEFAULT_SUBTOTAL_SCAN_ROWS = 100_000
DEFAULT_PROMOTE_SAMPLE_ROWS = 500
DEFAULT_INDEX_SAMPLE_ROWS = 200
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
