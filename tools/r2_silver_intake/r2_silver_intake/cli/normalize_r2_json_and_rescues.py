#!/usr/bin/env python3
"""Wave 5 Silver normalizer for structured JSON/Esri/Tally/VT ENR, JSON tabular & PII rescues.

Phase A harvests non-EnhancedVoting / non-AZ-CDN ``route in ("json_enr", "json_tabular")`` objects
while honoring ``overrides.json`` ``superseded_skip`` exclusions, S1 ``RemapDirective`` overrides,
and skipping control-plane metadata (``.odcs.json``, ``*_receipt.json``, ``*Manifest.json``,
``appConfig.json``, ``GetElectionInfo.json``, etc.):
- Tally/MO/AR/VT/Clarity/misc ENR JSON -> ``silver/v1/enr/enr_tally_and_misc.parquet``
- Esri ArcGIS JSON & GeoJSON           -> ``silver/v1/geojson/json_gis_{slug}.parquet``
- Tabular JSON / JSONL / Big Local     -> ``silver/v1/tabular/json_tab_{slug}.parquet``

Phase B audits ``route == "quarantine_pii_restricted"`` rows (excluding restricted-license
rows by default unless ``--allow-license-restricted-zero-pii`` is enabled) via
``r2_silver_intake.intake.pii_policy.classify_pii_columns``:
- Every inadmissible row stays quarantined and is explicitly logged in ``still_quarantined_pii``.
- Every audited false-positive row is re-checked on its full parsed columns, stripped of
  ``drop_cols``, safely aliased where needed for Silver audit compliance, and emitted to
  ``silver/v1/geojson/rescued_gis_{slug}.parquet`` or
  ``silver/v1/tabular/rescued_tab_{slug}.parquet`` with full provenance and ``.sha256.json``.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any
import zipfile

import pandas as pd

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
)
from r2_silver_intake.cli._runner_common import (
    adapter_parser_version,
    add_selective_replay_args,
    assert_r2_keys_group_closure,
    extract_df_gap_meta,
    is_output_fresh,
    load_r2_keys_file,
    matches_selective_filters,
    parse_clusters_arg,
    resolve_override,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    _BALLOT_ID_COOCCUR_COLS,
    _FORBIDDEN_TABULAR_CVR_COLS,
    _PROVENANCE_COLS,
    _coerce_frame_to_arrow_strings,
    _fetch_or_reuse_raw,
    _gunzip_if_needed,
    _has_shifted_cvr_header,
    _infer_state_abbr,
    _read_delimited_bytes,
    _slug,
    _upload_silver_pair,
)
from r2_silver_intake.cli.probe_r2_archive import load_extra_quarantine_keys
from r2_silver_intake.common import (
    assert_disk_headroom,
    verify_parquet_receipt,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
    finalize_enr_frame,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
)
from r2_silver_intake.intake.adapters.json_structured import (
    classify_json_payload,
    explode_big_local_election_results,
    extract_json_property_keys,
    is_control_metadata_json,
    parse_esri_json_to_geojson_df,
    parse_structured_json_table,
    parse_tally_enr_json,
)
from r2_silver_intake.intake.adapters.tabular import (
    drop_subtotal_rows,
    normalize_empty_strings_to_null,
    read_excel_workbook_calamine,
    stream_tar_csv_bundle,
)
from r2_silver_intake.intake.oracle import (
    RemapDirective,
    detect_pii_zip_members,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.overrides import IntakeOverride
from r2_silver_intake.intake.pii_policy import (
    _EXACT_AGG_PROVISIONAL_KEYS,
    _NE_PROVISIONAL_ALLOWED_COLS,
    _NE_PROVISIONAL_EXPECTED_TYPE,
    PRIVATE_RESTRICTED_LICENSE,
    check_catalog_record_pii_gate,
    classify_pii_columns,
    is_license_restricted,
    normalize_policy_col_name,
    sanitize_dataframe_for_silver,
)
from r2_silver_intake.intake.registry import canonical_header_sig
from r2_silver_intake.intake.writers import write_silver_parquet

MIN_WAVE4C_FREE_DISK_GIB: float = 25.0
_LARGE_JSON_TAB_SPLIT_BYTES: int = 32 * 1024 * 1024
_EXCLUDED_PHASE_A_VENDORS: frozenset[str] = frozenset({"enhancedvoting_json", "az_cdn_json"})
_PHASE_A_ELIGIBLE_ROUTES: frozenset[str] = frozenset({"json_enr", "json_tabular"})
_REMAPPABLE_QUARANTINE_ROUTES: frozenset[str] = frozenset(
    {
        "quarantine_mislabel",
        "quarantine_remap_state",
        "quarantine_remap_county",
        "quarantine_remap_cycle",
    }
)
_JSON_REMAP_ROUTES: frozenset[str] = frozenset({"json_enr", "json_tabular", "geojson"})
_JSON_CANDIDATE_EXTS: tuple[str, ...] = (
    ".json",
    ".json.gz",
    ".geojson",
    ".geojson.gz",
    ".jsonl",
    ".jsonl.gz",
    ".ndjson",
    ".ndjson.gz",
)
_JSON_CANDIDATE_FORMATS: frozenset[str] = frozenset({"json", "geojson", "jsonl", "ndjson"})
_HARD_REMAP_BLOCK_TOKENS: tuple[str, ...] = ("pii", "ocr", "empty_or_corrupt", "probe_error")
_STRIP_EXT_RE = re.compile(
    r"\.(?:tar\.gz|geojson\.gz|esri\.json\.gz|jsonl\.gz|ndjson\.gz|json\.gz|csv\.gz|"
    r"tsv\.gz|txt\.gz|geojson|jsonl|ndjson|json|csv|tsv|txt|xlsx|xls|zip|tar|gz)$",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_slug(source_group: str, r2_key: str, sha256: str) -> str:
    grp = _slug(source_group or "misc", max_len=24)
    base = r2_key.rsplit("/", 1)[-1]
    stem = _slug(_STRIP_EXT_RE.sub("", base), max_len=36)
    short_h = sha256[:8] if sha256 else hashlib.sha256(r2_key.encode("utf-8")).hexdigest()[:8]
    return f"{grp}__{stem}_{short_h}"


def _is_appledouble_member(member_name: str) -> bool:
    norm = member_name.replace("\\", "/")
    if "__MACOSX/" in norm or norm.startswith("__MACOSX/"):
        return True
    base = Path(norm).name
    return base.startswith("._") or base == ".DS_Store"


def _ensure_sha256(sha: str, raw: bytes) -> str:
    clean = str(sha or "").strip().lower()
    if clean:
        return clean
    return hashlib.sha256(raw).hexdigest()


def _superseded_skip_override(r2_key: str) -> IntakeOverride | None:
    ov = resolve_override(r2_key)
    if ov is not None and ov.format == "superseded_skip":
        return ov
    return None


def _remap_extra_meta(remap_dir: RemapDirective | None) -> dict[str, Any]:
    if remap_dir is None:
        return {}
    meta: dict[str, Any] = {
        "r2_key": remap_dir.r2_key,
        "remapped_from_r2_key": remap_dir.remapped_from_r2_key or remap_dir.r2_key,
        "remap_reason": (remap_dir.reason or "").strip() or "s1_override_remap",
    }
    if remap_dir.remap_state:
        meta["remap_state"] = remap_dir.remap_state
    if remap_dir.remap_county:
        meta["remap_county"] = remap_dir.remap_county
    if remap_dir.remap_cycle:
        meta["remap_cycle"] = remap_dir.remap_cycle
    if remap_dir.remap_route:
        meta["remap_route"] = remap_dir.remap_route
    return meta


def _collect_remap_extra_meta(
    remaps: Sequence[RemapDirective | Mapping[str, Any]],
) -> dict[str, Any]:
    """Build Gate-2-compliant ``remapped_from_r2_key`` / ``remap_reason`` / ``remapped_inputs``."""
    deduped: dict[str, dict[str, Any]] = {}
    for item in remaps:
        entry = (
            _remap_extra_meta(item)
            if isinstance(item, RemapDirective)
            else {k: v for k, v in item.items() if v is not None and v != ""}
        )
        src_key = str(entry.get("remapped_from_r2_key") or entry.get("r2_key") or "").strip()
        if not src_key:
            continue
        reason = str(entry.get("remap_reason") or "").strip() or f"S1 override remap for {src_key}"
        norm_entry: dict[str, Any] = {
            "r2_key": str(entry.get("r2_key") or src_key),
            "remapped_from_r2_key": src_key,
            "remap_reason": reason,
        }
        for k in ("remap_state", "remap_county", "remap_cycle", "remap_route"):
            if entry.get(k):
                norm_entry[k] = entry[k]
        deduped[src_key] = norm_entry
    if not deduped:
        return {}
    entries = [deduped[k] for k in sorted(deduped)]
    if len(entries) == 1:
        only = entries[0]
        meta: dict[str, Any] = {
            "remapped_from_r2_key": only["remapped_from_r2_key"],
            "remap_reason": only["remap_reason"],
            "remapped_inputs": entries,
        }
        for k in ("remap_state", "remap_county", "remap_cycle", "remap_route"):
            if k in only:
                meta[k] = only[k]
        return meta
    return {
        "remapped_from_r2_key": "; ".join(e["remapped_from_r2_key"] for e in entries),
        "remap_reason": "; ".join(
            f"{e['remapped_from_r2_key']}: {e['remap_reason']}" for e in entries
        ),
        "remapped_inputs": entries,
    }


def _is_phase_a_candidate_row(row: Mapping[str, Any]) -> bool:
    """Select Phase A catalog rows, including S1-remapped JSON/GeoJSON quarantine routes."""
    if str(row.get("vendor_hint") or "") in _EXCLUDED_PHASE_A_VENDORS:
        return False
    route = str(row.get("route") or "")
    if route in _PHASE_A_ELIGIBLE_ROUTES:
        return True
    if route not in _REMAPPABLE_QUARANTINE_ROUTES:
        return False
    rk = str(row.get("r2_key") or "")
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
    if q_entry is not None or remap_dir is None:
        return False
    if remap_dir.remap_route and remap_dir.remap_route not in _JSON_REMAP_ROUTES:
        return False
    rk_low = rk.lower()
    fmt = str(row.get("detected_format") or "").strip().lower()
    return (
        remap_dir.remap_route in _JSON_REMAP_ROUTES
        or rk_low.endswith(_JSON_CANDIDATE_EXTS)
        or fmt in _JSON_CANDIDATE_FORMATS
    )


def _check_phase_a_admissible(
    row: dict[str, Any],
    extra_quarantine: dict[str, str],
    *,
    enforce_license_gate: bool = True,
) -> tuple[bool, str, RemapDirective | None]:
    """Fail-closed Phase A admission honoring S1 RemapDirectives while blocking manual gates."""
    rk = str(row.get("r2_key") or "")
    route = str(row.get("route") or "")
    q_reason = str(row.get("quarantine_reason") or "")

    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
    if q_entry is not None:
        return False, q_entry[0], None
    if rk in extra_quarantine:
        ext_q = str(extra_quarantine[rk])
        if remap_dir is None or any(tok in ext_q.lower() for tok in _HARD_REMAP_BLOCK_TOKENS):
            return False, ext_q, None
    pii_ok, pii_reason = check_catalog_record_pii_gate(
        row, enforce_license_gate=enforce_license_gate
    )
    if not pii_ok:
        return False, pii_reason, None
    if route.startswith(("skip_", "quarantine_")) or route == "pdf_needs_ocr":
        if not (remap_dir is not None and route in _REMAPPABLE_QUARANTINE_ROUTES):
            return False, route, None
    if q_reason:
        if remap_dir is None or any(tok in q_reason.lower() for tok in _HARD_REMAP_BLOCK_TOKENS):
            return False, q_reason, None
    return True, "", remap_dir


def _looks_like_big_local_df(df: pd.DataFrame) -> bool:
    """Return True when a tabular DataFrame still holds unexploded Big Local snapshot cells."""
    if df.empty:
        return False
    low_cols = {str(c).lower() for c in df.columns}
    if not (low_cols & {"races", "ballot_measures", "candidates"}):
        return False
    if not (low_cols & {"races", "ballot_measures", "election", "scraped_datetime"}):
        return False
    for rec in df.head(20).to_dict(orient="records"):
        for ck, val in rec.items():
            if str(ck).lower() not in ("races", "ballot_measures", "candidates"):
                continue
            if isinstance(val, list) and val:
                return True
            if isinstance(val, str):
                s = val.strip()
                if s.startswith("[") and "{" in s:
                    return True
    return False


def _maybe_explode_big_local_df(
    df: pd.DataFrame,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_group: str,
    source_trust: str,
    drop_cols: Sequence[str] = (),
) -> tuple[pd.DataFrame, bool]:
    """Explode Big Local News snapshot DataFrames when unexploded JSON-array cells remain."""
    if not _looks_like_big_local_df(df):
        return df, False
    exploded = explode_big_local_election_results(
        df,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_group=source_group or "big_local_election_results",
        source_trust=source_trust,
        drop_cols=drop_cols,
    )
    if exploded.empty:
        return df, False
    return exploded, True


def _sanitize_and_verify_receipt(rec_path: Path, silver_r2_key: str) -> None:
    """Strip any local path keys from a written receipt and assert zero private leaks."""
    payload = json.loads(rec_path.read_text(encoding="utf-8"))
    for key in ("local_path", "output_path", "parquet_path", "stage_dir"):
        payload.pop(key, None)
    payload["silver_r2_key"] = silver_r2_key
    assert_no_private_leaks(payload, label=f"{silver_r2_key}.sha256.json")
    rec_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _resume_artifact_if_valid(
    out_pq: Path,
    silver_r2_key: str,
    *,
    expected_keys: Sequence[str],
    expected_raw_shas: dict[str, str] | None = None,
    only_stale: bool = False,
    adapter_id: str = "",
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
) -> dict[str, Any] | None:
    """Reuse an already-verified local Silver Parquet + receipt when ``--resume`` is active."""
    rec_path = Path(f"{out_pq}.sha256.json")
    if not (out_pq.is_file() and rec_path.is_file()):
        return None
    if only_stale:
        if not expected_raw_shas or not adapter_id:
            return None
        if not is_output_fresh(
            out_pq,
            expected_raw_shas=expected_raw_shas,
            parser_version=adapter_parser_version(adapter_id),
            visibility="public",
        ):
            return None
    try:
        receipt = verify_parquet_receipt(out_pq)
    except Exception:
        return None
    raw_shas = receipt.get("raw_sha256")
    if isinstance(raw_shas, dict) and expected_keys:
        if not set(expected_keys).issubset(set(raw_shas.keys())):
            return None
    _sanitize_and_verify_receipt(rec_path, silver_r2_key)
    return _upload_silver_pair(
        client,
        out_pq,
        rec_path,
        silver_r2_key,
        upload=upload,
        keep_local=keep_local,
    )


def _has_forbidden_tabular_cvr(df: pd.DataFrame) -> bool:
    col_set = set(df.columns)
    if col_set & _FORBIDDEN_TABULAR_CVR_COLS:
        return True
    if "ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS):
        return True
    if any("\ufffd" in str(c) or "\x00" in str(c) for c in df.columns):
        return True
    return _has_shifted_cvr_header(df)


def _emit_gis_parquet(
    df: pd.DataFrame,
    *,
    out_pq: Path,
    silver_r2_key: str,
    source_keys: Sequence[str],
    source_shas: dict[str, str],
    extra_meta: dict[str, Any],
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, Any]:
    out_pq.parent.mkdir(parents=True, exist_ok=True)
    clean_shas = {k: v for k, v in source_shas.items() if k and v}
    pq_path, rec_path = write_silver_parquet(
        df,
        out_pq,
        expected_columns=GEOJSON_FEATURES_COLUMNS,
        arrow_schema=GEOJSON_FEATURES_ARROW_SCHEMA,
        source_urls=[f"r2://{bucket}/{k}" for k in list(source_keys)],
        entity_grain="public_facility",
        raw_sha256=clean_shas or None,
        visibility="public",
        parser_version=adapter_parser_version("json_geojson"),
        adapter_id="json_geojson",
        silver_r2_key=silver_r2_key,
        conservation={"raw_rows": len(df), "silver_rows": len(df), "bad_rows": 0},
        extra_meta=extra_meta,
    )
    _sanitize_and_verify_receipt(rec_path, silver_r2_key)
    return _upload_silver_pair(
        client,
        pq_path,
        rec_path,
        silver_r2_key,
        upload=upload,
        keep_local=keep_local,
    )


def _emit_tabular_parquet(
    df: pd.DataFrame,
    *,
    out_pq: Path,
    silver_r2_key: str,
    source_keys: Sequence[str],
    source_shas: dict[str, str],
    extra_meta: dict[str, Any],
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, Any]:
    out_pq.parent.mkdir(parents=True, exist_ok=True)
    prov_exclude = [
        c for c in df.columns if str(c).startswith("_source_") or str(c) in _PROVENANCE_COLS
    ]
    norm_df = normalize_empty_strings_to_null(df, exclude_cols=prov_exclude)
    clean_shas = {k: v for k, v in source_shas.items() if k and v}
    pq_path, rec_path = write_silver_parquet(
        norm_df,
        out_pq,
        expected_columns=list(norm_df.columns),
        arrow_schema=None,
        source_urls=[f"r2://{bucket}/{k}" for k in list(source_keys)],
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256=clean_shas or None,
        visibility="public",
        parser_version=adapter_parser_version("json_tabular"),
        adapter_id="json_tabular",
        silver_r2_key=silver_r2_key,
        conservation={"raw_rows": len(norm_df), "silver_rows": len(norm_df), "bad_rows": 0},
        extra_meta=extra_meta,
    )
    _sanitize_and_verify_receipt(rec_path, silver_r2_key)
    return _upload_silver_pair(
        client,
        pq_path,
        rec_path,
        silver_r2_key,
        upload=upload,
        keep_local=keep_local,
    )


def _validate_ne_provisional_payload(raw: bytes) -> list[str]:
    """Strictly verify ``ne_provisional_data.json`` holds only county-level aggregate rows."""
    try:
        obj = json.loads(_gunzip_if_needed(raw).decode("utf-8"))
    except Exception as exc:
        raise PermissionError(f"ne_provisional_invalid_json:{exc}") from exc
    if not isinstance(obj, dict) or set(obj.keys()) != {"d"}:
        raise PermissionError("ne_provisional_unexpected_top_level_keys")
    rows = obj.get("d")
    if not isinstance(rows, list) or not rows:
        raise PermissionError("ne_provisional_empty_or_non_list_d")
    observed_keys: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise PermissionError("ne_provisional_non_dict_row")
        if str(row.get("__type") or "") != _NE_PROVISIONAL_EXPECTED_TYPE:
            raise PermissionError("ne_provisional_unexpected_row_type")
        for k, v in row.items():
            kn = normalize_policy_col_name(k)
            if kn not in _NE_PROVISIONAL_ALLOWED_COLS:
                raise PermissionError(f"ne_provisional_disallowed_key:{k}")
            if v is not None and not isinstance(v, (str, int, float, bool)):
                raise PermissionError(f"ne_provisional_non_scalar_value:{k}")
            observed_keys.add(str(k))
    return sorted(observed_keys)


def _parse_catalog_columns(row: dict[str, Any]) -> list[str]:
    cols: list[str] = []
    for field in ("columns_json", "pii_columns_json"):
        raw = row.get(field)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    for item in parsed:
                        s = str(item)
                        if s and s not in cols:
                            cols.append(s)
            except json.JSONDecodeError:
                pass
        elif isinstance(raw, list):
            for item in raw:
                s = str(item)
                if s and s not in cols:
                    cols.append(s)
    return cols


def run_phase_a_json_structured(
    rows: Sequence[dict[str, Any]],
    *,
    client: R2Client,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    resume: bool,
    only_stale: bool = False,
    extra_quarantine: dict[str, str],
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    enforce_license_gate: bool = True,
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, Any]:
    """Phase A: Normalize eligible non-EV/non-AZ ``json_enr`` and ``json_tabular`` rows."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(stage_dir, min_free_gib=MIN_WAVE4C_FREE_DISK_GIB)
    enr_frames: list[pd.DataFrame] = []
    enr_keys: list[str] = []
    enr_shas: dict[str, str] = {}
    enr_remaps: list[RemapDirective] = []
    conservation_mismatches: list[dict[str, Any]] = []

    tab_clusters: dict[
        tuple[str, str], list[tuple[pd.DataFrame, str, str, int, dict[str, Any]]]
    ] = defaultdict(list)
    artifacts: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    excluded_inputs: list[dict[str, Any]] = []
    pii_blocked: list[dict[str, Any]] = []

    processed_enr = 0
    processed_gis = 0
    processed_tab = 0
    resumed_count = 0
    control_meta_skipped = 0

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix="wave4c_phase_a_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, row in enumerate(rows, start=1):
            if idx == 1 or idx % 50 == 0 or idx == len(rows):
                print(
                    f"[wave4c:phase_a] {idx}/{len(rows)} enr={processed_enr} gis={processed_gis} "
                    f"tab={processed_tab} skip={len(skipped)} pii_blk={len(pii_blocked)}",
                    flush=True,
                )
            rk = str(row.get("r2_key") or "")
            route = str(row.get("route") or "")
            vhint = str(row.get("vendor_hint") or "")
            sha = str(row.get("sha256") or "")
            if vhint in _EXCLUDED_PHASE_A_VENDORS:
                skipped.append({"r2_key": rk, "reason": f"excluded_vendor:{vhint}"})
                continue
            sup_ov = _superseded_skip_override(rk)
            if sup_ov is not None:
                excluded_inputs.append(
                    {
                        "r2_key": rk,
                        "sha256": sha,
                        "reason": f"superseded_skip:{sup_ov.reason}",
                    }
                )
                skipped.append({"r2_key": rk, "reason": "superseded_skip"})
                continue
            if is_control_metadata_json(rk):
                control_meta_skipped += 1
                skipped.append({"r2_key": rk, "reason": "control_metadata_json"})
                continue
            ok, reason, remap_dir = _check_phase_a_admissible(
                row, extra_quarantine, enforce_license_gate=enforce_license_gate
            )
            if not ok:
                skipped.append({"r2_key": rk, "reason": reason})
                continue
            stored_bytes = int(row.get("stored_bytes") or 0)
            if stored_bytes > max_bytes:
                skipped.append({"r2_key": rk, "reason": "exceeds_max_file_mib"})
                continue

            s_group = str(row.get("source_group") or "misc")
            lic = str(row.get("license_class") or "")
            trust = str(row.get("source_trust") or "official_or_primary")
            slug = _file_slug(s_group, rk, sha)
            remap_meta = _remap_extra_meta(remap_dir)
            eff_state = (
                remap_dir.remap_state if remap_dir is not None and remap_dir.remap_state else ""
            ) or _infer_state_abbr(rk)

            # Fast resume check for single-file GIS or large tabular outputs before downloading.
            if resume or only_stale:
                gis_pq = stage_dir / "silver" / "v1" / "geojson" / f"json_gis_{slug}.parquet"
                resumed_gis = _resume_artifact_if_valid(
                    gis_pq,
                    f"silver/v1/geojson/json_gis_{slug}.parquet",
                    expected_keys=[rk],
                    expected_raw_shas={rk: sha} if sha else None,
                    only_stale=only_stale,
                    adapter_id="json_geojson",
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                )
                if resumed_gis is not None:
                    artifacts.append(resumed_gis)
                    processed_gis += 1
                    resumed_count += 1
                    continue
                big_tab_pq = stage_dir / "silver" / "v1" / "tabular" / f"json_tab_{slug}.parquet"
                resumed_tab = _resume_artifact_if_valid(
                    big_tab_pq,
                    f"silver/v1/tabular/json_tab_{slug}.parquet",
                    expected_keys=[rk],
                    expected_raw_shas={rk: sha} if sha else None,
                    only_stale=only_stale,
                    adapter_id="json_tabular",
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                )
                if resumed_tab is not None:
                    artifacts.append(resumed_tab)
                    processed_tab += 1
                    resumed_count += 1
                    continue

            raw_path = tmp_root / f"phase_a_{idx}.bin"
            try:
                _fetch_or_reuse_raw(
                    client,
                    rk,
                    raw_path,
                    expected_size=stored_bytes,
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                )
                raw = raw_path.read_bytes()
            except Exception as exc:
                skipped.append({"r2_key": rk, "reason": f"download_err:{str(exc)[:90]}"})
                continue
            finally:
                raw_path.unlink(missing_ok=True)

            sha = _ensure_sha256(sha, raw)
            slug = _file_slug(s_group, rk, sha)

            kind = classify_json_payload(raw, r2_key=rk)
            if kind == "control_metadata":
                control_meta_skipped += 1
                skipped.append({"r2_key": rk, "reason": "control_metadata_json"})
                continue
            if kind == "unreadable":
                skipped.append({"r2_key": rk, "reason": "unreadable_json"})
                continue

            if kind == "tally_enr":
                try:
                    df_enr = parse_tally_enr_json(
                        raw,
                        source_r2_key=rk,
                        source_sha256=sha,
                        state_abbr=eff_state,
                        source_trust=trust,
                    )
                except Exception as exc:
                    skipped.append({"r2_key": rk, "reason": f"enr_parse_err:{str(exc)[:90]}"})
                    continue
                if df_enr.empty:
                    if route != "json_tabular":
                        skipped.append({"r2_key": rk, "reason": "empty_parsed_enr"})
                        continue
                else:
                    mismatches = reconcile_vote_type_totals(df_enr)
                    if mismatches:
                        conservation_mismatches.append(
                            {
                                "r2_key": rk,
                                "mismatch_count": len(mismatches),
                                "sample": mismatches[:3],
                            }
                        )
                        skipped.append({"r2_key": rk, "reason": "enr_conservation_mismatch"})
                        continue
                    enr_frames.append(df_enr)
                    enr_keys.append(rk)
                    enr_shas[rk] = sha
                    if remap_dir is not None:
                        enr_remaps.append(remap_dir)
                    processed_enr += 1
                    continue

            if kind == "esri_gis":
                assert_disk_headroom(stage_dir, min_free_gib=MIN_WAVE4C_FREE_DISK_GIB)
                try:
                    prop_keys = extract_json_property_keys(raw)
                except Exception as exc:
                    skipped.append({"r2_key": rk, "reason": f"gis_keys_err:{str(exc)[:90]}"})
                    continue
                policy = classify_pii_columns(
                    prop_keys,
                    r2_key=rk,
                    license_class=lic,
                    source_group=s_group,
                    enforce_license_gate=enforce_license_gate,
                )
                if not policy["admissible"]:
                    pii_blocked.append(
                        {
                            "r2_key": rk,
                            "source_group": s_group,
                            "reason": policy["reason"],
                            "real_pii_cols": policy["real_pii_cols"],
                        }
                    )
                    continue
                try:
                    df_gis = parse_esri_json_to_geojson_df(
                        raw,
                        source_r2_key=rk,
                        source_sha256=sha,
                        source_group=s_group,
                        source_trust=trust,
                        drop_cols=policy["drop_cols"],
                    )
                except Exception as exc:
                    skipped.append({"r2_key": rk, "reason": f"gis_parse_err:{str(exc)[:90]}"})
                    continue
                if df_gis.empty:
                    skipped.append({"r2_key": rk, "reason": "empty_gis"})
                    continue
                out_pq = stage_dir / "silver" / "v1" / "geojson" / f"json_gis_{slug}.parquet"
                silver_key = f"silver/v1/geojson/json_gis_{slug}.parquet"
                artifacts.append(
                    _emit_gis_parquet(
                        df_gis,
                        out_pq=out_pq,
                        silver_r2_key=silver_key,
                        source_keys=[rk],
                        source_shas={rk: sha},
                        extra_meta={
                            "phase": "wave4c_phase_a_gis",
                            "source_group": _slug(s_group),
                            "source_file_count": 1,
                            "invalid_coord_rows": int((~df_gis["coords_valid"]).sum()),
                            "pii_policy_reason": policy["reason"],
                            "pii_dropped_cols": policy["drop_cols"],
                            **remap_meta,
                            **extract_df_gap_meta(df_gis),
                        },
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                        bucket=bucket,
                    )
                )
                processed_gis += 1
                continue

            # Structured tabular JSON / JSONL (including big_local_election_results & VT indexes)
            try:
                df_tab = parse_structured_json_table(
                    raw,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_group=s_group,
                    source_trust=trust,
                )
                df_tab, _ = _maybe_explode_big_local_df(
                    df_tab,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_group=s_group,
                    source_trust=trust,
                )
            except Exception as exc:
                skipped.append({"r2_key": rk, "reason": f"tab_parse_err:{str(exc)[:90]}"})
                continue
            if df_tab.empty:
                skipped.append({"r2_key": rk, "reason": "empty_json_table"})
                continue

            data_cols = [c for c in df_tab.columns if not str(c).startswith("_source_")]
            policy = classify_pii_columns(
                data_cols,
                r2_key=rk,
                license_class=lic,
                source_group=s_group,
                enforce_license_gate=enforce_license_gate,
            )
            if not policy["admissible"]:
                pii_blocked.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": policy["reason"],
                        "real_pii_cols": policy["real_pii_cols"],
                    }
                )
                continue

            # Re-parse with drop_cols when present so nested JSON cells are also scrubbed.
            tab_gap_meta = extract_df_gap_meta(df_tab)
            if policy["drop_cols"]:
                df_tab = parse_structured_json_table(
                    raw,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_group=s_group,
                    source_trust=trust,
                    drop_cols=policy["drop_cols"],
                )
                df_tab, _ = _maybe_explode_big_local_df(
                    df_tab,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_group=s_group,
                    source_trust=trust,
                    drop_cols=policy["drop_cols"],
                )
                if df_tab.empty:
                    skipped.append({"r2_key": rk, "reason": "empty_after_drop_cols"})
                    continue
                tab_gap_meta = extract_df_gap_meta(df_tab) or tab_gap_meta

            try:
                df_clean, rename_map = sanitize_dataframe_for_silver(
                    df_tab, policy, entity_grain="voter_aggregate", context=rk
                )
            except ValueError as exc:
                pii_blocked.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": f"sanitize_gate:{str(exc)[:100]}",
                        "real_pii_cols": policy["real_pii_cols"],
                    }
                )
                continue

            df_clean = _coerce_frame_to_arrow_strings(df_clean)
            if _has_forbidden_tabular_cvr(df_clean):
                skipped.append({"r2_key": rk, "reason": "cvr_ballot_level_blocked"})
                continue

            df_clean, dropped_sub = drop_subtotal_rows(df_clean)
            if df_clean.empty:
                skipped.append({"r2_key": rk, "reason": "only_subtotal_rows"})
                continue

            eff_cols = [
                c
                for c in df_clean.columns
                if not c.startswith("_source_") and c not in _PROVENANCE_COLS
            ]
            eff_sig = canonical_header_sig(eff_cols) or sha[:12]
            grp_slug = _slug(s_group, max_len=30)

            if stored_bytes >= _LARGE_JSON_TAB_SPLIT_BYTES:
                assert_disk_headroom(stage_dir, min_free_gib=MIN_WAVE4C_FREE_DISK_GIB)
                out_pq = stage_dir / "silver" / "v1" / "tabular" / f"json_tab_{slug}.parquet"
                silver_key = f"silver/v1/tabular/json_tab_{slug}.parquet"
                artifacts.append(
                    _emit_tabular_parquet(
                        df_clean,
                        out_pq=out_pq,
                        silver_r2_key=silver_key,
                        source_keys=[rk],
                        source_shas={rk: sha},
                        extra_meta={
                            "family": "tabular",
                            "phase": "wave4c_phase_a_tabular",
                            "source_group": grp_slug,
                            "header_sig": eff_sig,
                            "source_file_count": 1,
                            "subtotals_dropped": dropped_sub,
                            "pii_policy_reason": policy["reason"],
                            "pii_dropped_cols": policy["drop_cols"],
                            "pii_safe_column_renames": rename_map,
                            **remap_meta,
                            **tab_gap_meta,
                        },
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                        bucket=bucket,
                    )
                )
            else:
                tab_clusters[(grp_slug, eff_sig)].append(
                    (
                        df_clean,
                        rk,
                        sha,
                        dropped_sub,
                        {
                            "reason": policy["reason"],
                            "drop_cols": policy["drop_cols"],
                            "renames": rename_map,
                            "gap_meta": tab_gap_meta,
                            "remap_meta": remap_meta,
                        },
                    )
                )
            processed_tab += 1

    # Emit consolidated Tally / Clarity / VT / misc ENR Parquet
    if enr_frames:
        assert_disk_headroom(stage_dir, min_free_gib=MIN_WAVE4C_FREE_DISK_GIB)
        out_enr = stage_dir / "silver" / "v1" / "enr" / "enr_tally_and_misc.parquet"
        silver_enr_key = "silver/v1/enr/enr_tally_and_misc.parquet"
        resumed_enr = (
            _resume_artifact_if_valid(
                out_enr,
                silver_enr_key,
                expected_keys=enr_keys,
                expected_raw_shas=enr_shas,
                only_stale=True,
                adapter_id="json_enr",
                client=client,
                upload=upload,
                keep_local=keep_local,
            )
            if only_stale
            else None
        )
        if resumed_enr is not None:
            artifacts.append(resumed_enr)
            resumed_count += len(enr_keys)
        else:
            combined_enr = finalize_enr_frame(pd.concat(enr_frames, ignore_index=True))
            enr_extra_meta: dict[str, Any] = {
                "phase": "wave4c_phase_a_enr",
                "source_file_count": len(enr_keys),
                "conservation_mismatch_files": len(conservation_mismatches),
                "vendors": sorted(set(combined_enr["vendor"].astype(str))),
            }
            if enr_remaps:
                enr_extra_meta.update(_collect_remap_extra_meta(enr_remaps))
            out_enr.parent.mkdir(parents=True, exist_ok=True)
            pq_path, rec_path = write_silver_parquet(
                combined_enr,
                out_enr,
                expected_columns=ELECTION_RESULTS_COLUMNS,
                arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
                source_urls=[f"r2://{bucket}/{k}" for k in enr_keys],
                entity_grain="voter_aggregate",
                raw_sha256=enr_shas,
                visibility="public",
                parser_version=adapter_parser_version("json_enr"),
                adapter_id="json_enr",
                silver_r2_key=silver_enr_key,
                conservation={
                    "raw_rows": len(combined_enr),
                    "silver_rows": len(combined_enr),
                    "bad_rows": 0,
                },
                extra_meta=enr_extra_meta,
            )
            _sanitize_and_verify_receipt(rec_path, silver_enr_key)
            artifacts.append(
                _upload_silver_pair(
                    client,
                    pq_path,
                    rec_path,
                    silver_enr_key,
                    upload=upload,
                    keep_local=keep_local,
                )
            )

    # Emit clustered tabular JSON Parquets
    for (grp_slug, eff_sig), items in sorted(tab_clusters.items()):
        assert_disk_headroom(stage_dir, min_free_gib=MIN_WAVE4C_FREE_DISK_GIB)
        c_frames = [it[0] for it in items]
        c_keys = [it[1] for it in items]
        c_shas = {it[1]: it[2] for it in items}
        c_subtotals = sum(it[3] for it in items)
        c_dropped = sorted({c for it in items for c in (it[4].get("drop_cols") or ())})
        c_renames: dict[str, str] = {}
        c_gaps: list[dict[str, Any]] = []
        c_remaps: list[dict[str, Any]] = []
        c_exceeded = False
        for it in items:
            c_renames.update(it[4].get("renames") or {})
            gm = it[4].get("gap_meta") or {}
            if gm.get("exceeded_transfer_limit"):
                c_exceeded = True
            c_gaps.extend(gm.get("source_gaps") or [])
            rm = it[4].get("remap_meta") or {}
            if rm:
                c_remaps.append(rm)
        c_extra_meta: dict[str, Any] = {
            "family": "tabular",
            "phase": "wave4c_phase_a_tabular",
            "source_group": grp_slug,
            "header_sig": eff_sig,
            "source_file_count": len(c_keys),
            "subtotals_dropped": c_subtotals,
            "pii_dropped_cols": c_dropped,
            "pii_safe_column_renames": c_renames,
        }
        if c_remaps:
            c_extra_meta.update(_collect_remap_extra_meta(c_remaps))
        if c_exceeded:
            c_extra_meta["exceeded_transfer_limit"] = True
        if c_gaps:
            c_extra_meta["source_gaps"] = c_gaps

        out_pq = stage_dir / "silver" / "v1" / "tabular" / f"json_tab_{grp_slug}__{eff_sig}.parquet"
        silver_key = f"silver/v1/tabular/json_tab_{grp_slug}__{eff_sig}.parquet"
        resumed_ctab = (
            _resume_artifact_if_valid(
                out_pq,
                silver_key,
                expected_keys=c_keys,
                expected_raw_shas=c_shas,
                only_stale=True,
                adapter_id="json_tabular",
                client=client,
                upload=upload,
                keep_local=keep_local,
            )
            if only_stale
            else None
        )
        if resumed_ctab is not None:
            artifacts.append(resumed_ctab)
            resumed_count += len(c_keys)
            continue

        combined_tab = _coerce_frame_to_arrow_strings(
            pd.concat(c_frames, ignore_index=True, sort=False)
        )
        artifacts.append(
            _emit_tabular_parquet(
                combined_tab,
                out_pq=out_pq,
                silver_r2_key=silver_key,
                source_keys=c_keys,
                source_shas=c_shas,
                extra_meta=c_extra_meta,
                client=client,
                upload=upload,
                keep_local=keep_local,
                bucket=bucket,
            )
        )

    return {
        "phase": "phase_a_json_structured",
        "candidates": len(rows),
        "processed_enr_files": processed_enr,
        "processed_gis_files": processed_gis,
        "processed_tabular_files": processed_tab,
        "processed_files": processed_enr + processed_gis + processed_tab,
        "resumed_files": resumed_count,
        "control_metadata_skipped": control_meta_skipped,
        "excluded_inputs_count": len(excluded_inputs),
        "excluded_inputs": excluded_inputs,
        "pii_blocked_count": len(pii_blocked),
        "pii_blocked": pii_blocked,
        "conservation_mismatch_files": len(conservation_mismatches),
        "skipped_files": len(skipped),
        "skipped_reasons": dict(Counter(s["reason"].split(":", 1)[0] for s in skipped)),
        "artifacts": artifacts,
    }


def _read_rescued_tabular_file(
    raw_path: Path,
    *,
    r2_key: str,
    sha256: str,
    source_group: str,
    source_trust: str,
    detected_format: str,
    delimiter: str,
    header_row_index: int,
    encoding: str,
    pre_drop_cols: Sequence[str] = (),
    stats_out: dict[str, Any] | None = None,
) -> tuple[str, pd.DataFrame | bytes, bytes | None]:
    """Read a rescued non-private raw file, returning ``('gis'|'tab', payload, json_raw)``."""
    raw = raw_path.read_bytes()
    low_key = r2_key.lower()
    fmt = (detected_format or "").lower()

    if fmt == "geojson" or low_key.endswith(
        (".geojson", ".geojson.gz", ".esri.json", ".esri.json.gz")
    ):
        return ("gis", raw, None)

    if fmt == "json" or low_key.endswith(
        (".json", ".json.gz", ".jsonl", ".jsonl.gz", ".ndjson", ".ndjson.gz")
    ):
        if low_key in _EXACT_AGG_PROVISIONAL_KEYS:
            _validate_ne_provisional_payload(raw)
        kind = classify_json_payload(raw, r2_key=r2_key)
        if kind == "esri_gis":
            return ("gis", raw, None)
        df = parse_structured_json_table(
            raw,
            source_r2_key=r2_key,
            source_sha256=sha256,
            source_group=source_group,
            source_trust=source_trust,
            drop_cols=pre_drop_cols,
        )
        return ("tab", df, raw)

    if fmt in ("xlsx", "xls") or low_key.endswith((".xlsx", ".xls", ".xlsm")):
        sheets = read_excel_workbook_calamine(raw_path)
        s_frames: list[pd.DataFrame] = []
        for sname, sdf in sheets.items():
            if sdf.empty:
                continue
            sdf = _coerce_frame_to_arrow_strings(sdf)
            sdf = pd.concat(
                [sdf, pd.DataFrame({"_source_sheet": [str(sname)] * len(sdf)})],
                axis=1,
            )
            s_frames.append(sdf)
        combined = (
            pd.concat(s_frames, ignore_index=True, sort=False) if s_frames else pd.DataFrame()
        )
        return ("tab", combined, None)

    if fmt in ("tar", "tar.gz") or low_key.endswith((".tar.gz", ".tgz", ".tar")):
        tar_stats: dict[str, int] = {}
        df, _ = stream_tar_csv_bundle(
            raw_path,
            source_r2_key=r2_key,
            stats_out=tar_stats,
        )
        if stats_out is not None:
            stats_out["is_tar_bundle"] = True
            stats_out["subtotals_dropped"] = int(tar_stats.get("subtotals_dropped") or 0)
        return ("tab", df, None)

    if fmt == "zip" or raw[:4] in (b"PK\x03\x04", b"PK00") or low_key.endswith(".zip"):
        with zipfile.ZipFile(raw_path) as zf:
            names = [m for m in zf.namelist() if not _is_appledouble_member(m)]
            pii_mem = detect_pii_zip_members(names)
            if pii_mem:
                raise PermissionError(f"pii_zip_members:{','.join(pii_mem[:3])}")
            for name in names:
                nl = name.lower()
                if nl.endswith((".geojson", ".esri.json")):
                    return ("gis", zf.read(name), None)
            frames: list[pd.DataFrame] = []
            for name in names:
                nl = name.lower()
                if nl.endswith((".csv", ".tsv", ".txt")):
                    member_bytes = zf.read(name)
                    mdf = _read_delimited_bytes(
                        member_bytes, delimiter="", header_row_index=0, r2_key=r2_key
                    )
                    if not mdf.empty:
                        mdf = _coerce_frame_to_arrow_strings(mdf)
                        mdf["_source_member"] = name
                        frames.append(mdf)
                elif nl.endswith((".json", ".jsonl")):
                    member_bytes = zf.read(name)
                    mdf = parse_structured_json_table(
                        member_bytes,
                        source_r2_key=r2_key,
                        source_sha256=sha256,
                        source_group=source_group,
                        source_trust=source_trust,
                        drop_cols=pre_drop_cols,
                    )
                    if not mdf.empty:
                        frames.append(mdf)
            combined = (
                pd.concat(frames, ignore_index=True, sort=False) if frames else pd.DataFrame()
            )
            return ("tab", combined, None)

    if fmt in ("csv", "tsv", "txt_tabular") or low_key.endswith(
        (".csv", ".csv.gz", ".tsv", ".tsv.gz", ".txt", ".txt.gz", ".dat", ".tab")
    ):
        payload = _gunzip_if_needed(raw)
        df = _read_delimited_bytes(
            payload,
            delimiter=delimiter,
            header_row_index=header_row_index,
            encoding=encoding,
            r2_key=r2_key,
        )
        return ("tab", df, None)

    raise ValueError(f"unsupported_rescued_format:{fmt or 'unknown'}")


def run_phase_b_pii_rescues(
    rows: Sequence[dict[str, Any]],
    *,
    client: R2Client,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    resume: bool,
    only_stale: bool = False,
    extra_quarantine: dict[str, str],
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    enforce_license_gate: bool = True,
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, Any]:
    """Phase B: Audit ``quarantine_pii_restricted`` rows and rescue verified false positives."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(stage_dir, min_free_gib=MIN_WAVE4C_FREE_DISK_GIB)
    artifacts: list[dict[str, Any]] = []
    still_quarantined_pii: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    excluded_inputs: list[dict[str, Any]] = []
    rescued_gis = 0
    rescued_tab = 0
    resumed_count = 0

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix="wave4c_phase_b_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, row in enumerate(rows, start=1):
            if idx == 1 or idx % 25 == 0 or idx == len(rows):
                print(
                    f"[wave4c:phase_b] {idx}/{len(rows)} rescued_gis={rescued_gis} "
                    f"rescued_tab={rescued_tab} kept_quarantined={len(still_quarantined_pii)}",
                    flush=True,
                )
            rk = str(row.get("r2_key") or "")
            sha = str(row.get("sha256") or "")
            s_group = str(row.get("source_group") or "misc")
            lic = str(row.get("license_class") or "")
            trust = str(row.get("source_trust") or "official_or_primary")
            q_reason = str(row.get("quarantine_reason") or "")
            fmt = str(row.get("detected_format") or "")

            sup_ov = _superseded_skip_override(rk)
            if sup_ov is not None:
                excluded_inputs.append(
                    {
                        "r2_key": rk,
                        "sha256": sha,
                        "reason": f"superseded_skip:{sup_ov.reason}",
                    }
                )
                skipped.append({"r2_key": rk, "reason": "superseded_skip"})
                continue

            # Fail-closed checks: license gate (when enforced), oracle blocks, manual review gates.
            if enforce_license_gate and is_license_restricted(lic):
                still_quarantined_pii.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": f"blocked_license:{PRIVATE_RESTRICTED_LICENSE}",
                        "real_pii_cols": [],
                    }
                )
                continue
            q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
            ext_q = str(extra_quarantine.get(rk) or "")
            blocked_by_extra = bool(ext_q) and (
                remap_dir is None or any(tok in ext_q.lower() for tok in _HARD_REMAP_BLOCK_TOKENS)
            )
            blocked_by_qreason = bool(q_reason) and (
                remap_dir is None
                or any(tok in q_reason.lower() for tok in _HARD_REMAP_BLOCK_TOKENS)
            )
            if q_entry is not None or blocked_by_extra or blocked_by_qreason:
                block_detail = q_reason or (q_entry[0] if q_entry is not None else ext_q)
                still_quarantined_pii.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": f"oracle_or_manual_quarantine:{block_detail or 'known_block'}",
                        "real_pii_cols": [],
                    }
                )
                continue
            if is_control_metadata_json(rk):
                skipped.append({"r2_key": rk, "reason": "control_metadata_json"})
                continue
            remap_meta = _remap_extra_meta(remap_dir)

            catalog_cols = _parse_catalog_columns(row)
            if not catalog_cols:
                still_quarantined_pii.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": "empty_catalog_columns_fail_closed",
                        "real_pii_cols": [],
                    }
                )
                continue

            is_ne_exact_prov = rk.lower() in _EXACT_AGG_PROVISIONAL_KEYS
            pre_policy = classify_pii_columns(
                catalog_cols,
                r2_key=rk,
                license_class=lic,
                source_group=s_group,
                enforce_license_gate=enforce_license_gate,
            )
            if not pre_policy["admissible"] and not (is_ne_exact_prov and catalog_cols == ["d"]):
                still_quarantined_pii.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": pre_policy["reason"],
                        "real_pii_cols": pre_policy["real_pii_cols"],
                    }
                )
                continue

            stored_bytes = int(row.get("stored_bytes") or 0)
            if stored_bytes > max_bytes:
                skipped.append({"r2_key": rk, "reason": "exceeds_max_file_mib"})
                continue

            slug = _file_slug(s_group, rk, sha)
            if resume or only_stale:
                gis_pq = stage_dir / "silver" / "v1" / "geojson" / f"rescued_gis_{slug}.parquet"
                resumed_g = _resume_artifact_if_valid(
                    gis_pq,
                    f"silver/v1/geojson/rescued_gis_{slug}.parquet",
                    expected_keys=[rk],
                    expected_raw_shas={rk: sha} if sha else None,
                    only_stale=only_stale,
                    adapter_id="json_geojson",
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                )
                if resumed_g is not None:
                    artifacts.append(resumed_g)
                    rescued_gis += 1
                    resumed_count += 1
                    continue
                tab_pq = stage_dir / "silver" / "v1" / "tabular" / f"rescued_tab_{slug}.parquet"
                resumed_t = _resume_artifact_if_valid(
                    tab_pq,
                    f"silver/v1/tabular/rescued_tab_{slug}.parquet",
                    expected_keys=[rk],
                    expected_raw_shas={rk: sha} if sha else None,
                    only_stale=only_stale,
                    adapter_id="json_tabular",
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                )
                if resumed_t is not None:
                    artifacts.append(resumed_t)
                    rescued_tab += 1
                    resumed_count += 1
                    continue

            suffix = ".bin"
            for ext in (
                ".tar.gz",
                ".geojson.gz",
                ".esri.json.gz",
                ".jsonl.gz",
                ".json.gz",
                ".csv.gz",
                ".xlsx",
                ".xls",
                ".zip",
                ".geojson",
                ".jsonl",
                ".json",
                ".csv",
                ".tsv",
                ".txt",
            ):
                if rk.lower().endswith(ext):
                    suffix = ext
                    break

            raw_path = tmp_root / f"phase_b_{idx}{suffix}"
            json_raw_bytes: bytes | None = None
            try:
                _fetch_or_reuse_raw(
                    client,
                    rk,
                    raw_path,
                    expected_size=stored_bytes,
                    eavs_data_dir=eavs_data_dir,
                    corpora_root=corpora_root,
                )
                if not sha:
                    sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
                    slug = _file_slug(s_group, rk, sha)
                read_stats: dict[str, Any] = {}
                kind, payload, json_raw_bytes = _read_rescued_tabular_file(
                    raw_path,
                    r2_key=rk,
                    sha256=sha,
                    source_group=s_group,
                    source_trust=trust,
                    detected_format=fmt,
                    delimiter=str(row.get("delimiter") or ""),
                    header_row_index=int(row.get("header_row_index") or 0),
                    encoding=str(row.get("encoding") or ""),
                    pre_drop_cols=pre_policy["drop_cols"],
                    stats_out=read_stats,
                )
            except PermissionError as exc:
                still_quarantined_pii.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": str(exc),
                        "real_pii_cols": [],
                    }
                )
                continue
            except Exception as exc:
                skipped.append({"r2_key": rk, "reason": f"rescue_read_err:{str(exc)[:90]}"})
                continue
            finally:
                raw_path.unlink(missing_ok=True)

            assert_disk_headroom(stage_dir, min_free_gib=MIN_WAVE4C_FREE_DISK_GIB)

            if kind == "gis":
                assert isinstance(payload, bytes)
                try:
                    full_prop_keys = extract_json_property_keys(payload)
                except Exception as exc:
                    skipped.append({"r2_key": rk, "reason": f"gis_keys_err:{str(exc)[:90]}"})
                    continue
                post_policy = classify_pii_columns(
                    full_prop_keys,
                    r2_key=rk,
                    license_class=lic,
                    source_group=s_group,
                    enforce_license_gate=enforce_license_gate,
                )
                if not post_policy["admissible"]:
                    still_quarantined_pii.append(
                        {
                            "r2_key": rk,
                            "source_group": s_group,
                            "reason": f"post_parse_{post_policy['reason']}",
                            "real_pii_cols": post_policy["real_pii_cols"],
                        }
                    )
                    continue
                try:
                    df_gis = parse_esri_json_to_geojson_df(
                        payload,
                        source_r2_key=rk,
                        source_sha256=sha,
                        source_group=s_group,
                        source_trust=trust,
                        drop_cols=post_policy["drop_cols"],
                    )
                except Exception as exc:
                    skipped.append({"r2_key": rk, "reason": f"gis_parse_err:{str(exc)[:90]}"})
                    continue
                if df_gis.empty:
                    skipped.append({"r2_key": rk, "reason": "empty_rescued_gis"})
                    continue
                out_pq = stage_dir / "silver" / "v1" / "geojson" / f"rescued_gis_{slug}.parquet"
                silver_key = f"silver/v1/geojson/rescued_gis_{slug}.parquet"
                artifacts.append(
                    _emit_gis_parquet(
                        df_gis,
                        out_pq=out_pq,
                        silver_r2_key=silver_key,
                        source_keys=[rk],
                        source_shas={rk: sha},
                        extra_meta={
                            "phase": "wave4c_phase_b_rescued_gis",
                            "source_group": _slug(s_group),
                            "source_file_count": 1,
                            "invalid_coord_rows": int((~df_gis["coords_valid"]).sum()),
                            "pii_policy_reason": post_policy["reason"],
                            "pii_benign_cols": post_policy["benign_cols"],
                            "pii_dropped_cols": post_policy["drop_cols"],
                            **remap_meta,
                            **extract_df_gap_meta(df_gis),
                        },
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                        bucket=bucket,
                    )
                )
                rescued_gis += 1
                continue

            # Rescued tabular dataset: re-verify ALL actual parsed columns before writing!
            assert isinstance(payload, pd.DataFrame)
            df_tab = payload
            df_tab, _ = _maybe_explode_big_local_df(
                df_tab,
                source_r2_key=rk,
                source_sha256=sha,
                source_group=s_group,
                source_trust=trust,
                drop_cols=pre_policy["drop_cols"],
            )
            if df_tab.empty:
                reason = (
                    "only_subtotal_rows"
                    if int(read_stats.get("subtotals_dropped") or 0) > 0
                    else "empty_rescued_table"
                )
                skipped.append({"r2_key": rk, "reason": reason})
                continue

            data_cols = [
                str(c)
                for c in df_tab.columns
                if not str(c).startswith("_source_") and str(c) not in _PROVENANCE_COLS
            ]
            post_policy = classify_pii_columns(
                data_cols,
                r2_key=rk,
                license_class=lic,
                source_group=s_group,
                enforce_license_gate=enforce_license_gate,
            )
            if not post_policy["admissible"]:
                still_quarantined_pii.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": f"post_parse_{post_policy['reason']}",
                        "real_pii_cols": post_policy["real_pii_cols"],
                    }
                )
                continue

            all_drop_cols = sorted(set(pre_policy["drop_cols"]) | set(post_policy["drop_cols"]))
            all_benign_cols = sorted(
                set(pre_policy["benign_cols"]) | set(post_policy["benign_cols"])
            )
            tab_gap_meta = extract_df_gap_meta(df_tab)
            if json_raw_bytes is not None and post_policy["drop_cols"]:
                df_tab = parse_structured_json_table(
                    json_raw_bytes,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_group=s_group,
                    source_trust=trust,
                    drop_cols=all_drop_cols,
                )
                if df_tab.empty:
                    skipped.append({"r2_key": rk, "reason": "empty_after_drop_cols"})
                    continue
                tab_gap_meta = extract_df_gap_meta(df_tab) or tab_gap_meta

            try:
                df_clean, rename_map = sanitize_dataframe_for_silver(
                    df_tab, post_policy, entity_grain="voter_aggregate", context=rk
                )
            except ValueError as exc:
                still_quarantined_pii.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": f"sanitize_gate:{str(exc)[:100]}",
                        "real_pii_cols": post_policy["real_pii_cols"],
                    }
                )
                continue

            df_clean = _coerce_frame_to_arrow_strings(df_clean)
            if _has_forbidden_tabular_cvr(df_clean):
                still_quarantined_pii.append(
                    {
                        "r2_key": rk,
                        "source_group": s_group,
                        "reason": "cvr_ballot_level_blocked",
                        "real_pii_cols": [],
                    }
                )
                continue

            if read_stats.get("is_tar_bundle"):
                dropped_sub = int(read_stats.get("subtotals_dropped") or 0)
            else:
                df_clean, dropped_sub = drop_subtotal_rows(df_clean)
                if df_clean.empty:
                    skipped.append({"r2_key": rk, "reason": "only_subtotal_rows"})
                    continue

            df_clean = df_clean.reset_index(drop=True)
            prov_cols = {
                "_source_r2_key": [rk] * len(df_clean),
                "_source_sha256": [sha] * len(df_clean),
                "_source_group": [s_group] * len(df_clean),
                "_source_trust": [trust] * len(df_clean),
            }
            existing_prov = [c for c in prov_cols if c in df_clean.columns]
            if existing_prov:
                df_clean = df_clean.drop(columns=existing_prov)
            df_clean = pd.concat([df_clean, pd.DataFrame(prov_cols)], axis=1)

            eff_cols = [
                c
                for c in df_clean.columns
                if not c.startswith("_source_") and c not in _PROVENANCE_COLS
            ]
            eff_sig = canonical_header_sig(eff_cols) or sha[:12]
            out_pq = stage_dir / "silver" / "v1" / "tabular" / f"rescued_tab_{slug}.parquet"
            silver_key = f"silver/v1/tabular/rescued_tab_{slug}.parquet"
            artifacts.append(
                _emit_tabular_parquet(
                    df_clean,
                    out_pq=out_pq,
                    silver_r2_key=silver_key,
                    source_keys=[rk],
                    source_shas={rk: sha},
                    extra_meta={
                        "family": "tabular",
                        "phase": "wave4c_phase_b_rescued_tabular",
                        "source_group": _slug(s_group),
                        "header_sig": eff_sig,
                        "source_file_count": 1,
                        "subtotals_dropped": dropped_sub,
                        "pii_policy_reason": post_policy["reason"],
                        "pii_benign_cols": all_benign_cols,
                        "pii_dropped_cols": all_drop_cols,
                        "pii_safe_column_renames": rename_map,
                        **remap_meta,
                        **tab_gap_meta,
                    },
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                    bucket=bucket,
                )
            )
            rescued_tab += 1

    return {
        "phase": "phase_b_pii_rescues",
        "candidates": len(rows),
        "rescued_gis_files": rescued_gis,
        "rescued_tabular_files": rescued_tab,
        "processed_files": rescued_gis + rescued_tab,
        "resumed_files": resumed_count,
        "excluded_inputs_count": len(excluded_inputs),
        "excluded_inputs": excluded_inputs,
        "still_quarantined_pii_count": len(still_quarantined_pii),
        "still_quarantined_pii": still_quarantined_pii,
        "skipped_files": len(skipped),
        "skipped_reasons": dict(Counter(s["reason"].split(":", 1)[0] for s in skipped)),
        "artifacts": artifacts,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--schema-catalog", type=Path, required=True)
    p.add_argument("--stage-dir", type=Path, required=True)
    p.add_argument("--out-catalog", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--eavs-data-dir", type=Path, default=None)
    p.add_argument("--corpora-root", type=Path, default=None)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument("--max-file-mib", type=int, default=350)
    p.add_argument("--max-rps", type=float, default=1.2)
    p.add_argument("--upload", action="store_true")
    p.add_argument("--keep-local", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--limit", type=int, default=0, help="0 = process all eligible rows per phase.")
    p.add_argument(
        "--phases",
        default="all",
        help="Comma-separated subset of 'a,b' or 'all'.",
    )
    p.add_argument(
        "--allow-license-restricted-zero-pii",
        action="store_true",
        help=(
            "Allow zero-PII restricted-license inputs into public Ring-0 "
            "(hard path/PII checks still fail closed)."
        ),
    )
    add_selective_replay_args(p)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(args.stage_dir, min_free_gib=MIN_WAVE4C_FREE_DISK_GIB)

    raw_phases = args.phases.strip().lower()
    if raw_phases == "all":
        selected_phases = ("a", "b")
    else:
        selected_phases = tuple(p.strip() for p in raw_phases.split(",") if p.strip())
        invalid = [p for p in selected_phases if p not in ("a", "b")]
        if invalid:
            raise ValueError(f"Invalid --phases values {invalid}; expected subset of ('a', 'b').")

    allowed_r2_keys = load_r2_keys_file(args.r2_keys_file)
    allowed_clusters = parse_clusters_arg(args.clusters)

    cat_df = pd.read_parquet(args.schema_catalog)
    all_records = cat_df.to_dict(orient="records")
    extra_quarantine = load_extra_quarantine_keys(args.audit_json)
    enforce_license_gate = not bool(args.allow_license_restricted_zero_pii)
    if allowed_r2_keys is not None and "a" in selected_phases:
        cluster_groups: dict[str, list[str]] = defaultdict(list)
        for r in all_records:
            if not _is_phase_a_candidate_row(r):
                continue
            rk_c = str(r.get("r2_key") or "")
            vh_c = str(r.get("vendor_hint") or "")
            if not rk_c or vh_c in _EXCLUDED_PHASE_A_VENDORS or is_control_metadata_json(rk_c):
                continue
            if _superseded_skip_override(rk_c) is not None:
                continue
            ok_c, _, _ = _check_phase_a_admissible(
                r, extra_quarantine, enforce_license_gate=enforce_license_gate
            )
            if not ok_c:
                continue
            if str(r.get("route") or "") == "json_enr":
                cluster_groups["phase_a_enr"].append(rk_c)
            elif int(r.get("stored_bytes") or 0) < _LARGE_JSON_TAB_SPLIT_BYTES:
                grp_c = _slug(str(r.get("source_group") or "misc"), max_len=30)
                sig_c = (
                    str(r.get("header_sig") or "")
                    or hashlib.sha256(rk_c.encode("utf-8")).hexdigest()[:12]
                )
                cluster_groups[f"phase_a_tab:{grp_c}__{sig_c}"].append(rk_c)
        assert_r2_keys_group_closure(allowed_r2_keys, cluster_groups=cluster_groups)
    records = list(all_records)
    if allowed_r2_keys is not None or allowed_clusters:
        records = [
            r
            for r in records
            if matches_selective_filters(
                r2_keys=str(r.get("r2_key") or ""),
                source_group=str(r.get("source_group") or ""),
                header_sig=str(r.get("header_sig") or ""),
                slug=_slug(str(r.get("source_group") or ""), max_len=40),
                allowed_r2_keys=allowed_r2_keys,
                allowed_clusters=allowed_clusters,
            )
        ]
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        max_rps=float(args.max_rps),
    )
    max_bytes = int(args.max_file_mib) * 1024 * 1024

    phase_reports: dict[str, Any] = {}

    if "a" in selected_phases:
        phase_a_rows = [r for r in records if _is_phase_a_candidate_row(r)]
        if args.limit > 0:
            phase_a_rows = phase_a_rows[: args.limit]
        phase_reports["phase_a_json_structured"] = run_phase_a_json_structured(
            phase_a_rows,
            client=client,
            stage_dir=args.stage_dir,
            max_bytes=max_bytes,
            upload=args.upload,
            keep_local=args.keep_local,
            resume=args.resume,
            only_stale=bool(args.only_stale),
            extra_quarantine=extra_quarantine,
            eavs_data_dir=args.eavs_data_dir,
            corpora_root=args.corpora_root,
            enforce_license_gate=enforce_license_gate,
            bucket=args.bucket,
        )

    if "b" in selected_phases:
        phase_b_rows = [
            r
            for r in records
            if str(r.get("route") or "") == "quarantine_pii_restricted"
            and (
                not enforce_license_gate
                or not is_license_restricted(str(r.get("license_class") or ""))
            )
        ]
        if args.limit > 0:
            phase_b_rows = phase_b_rows[: args.limit]
        phase_reports["phase_b_pii_rescues"] = run_phase_b_pii_rescues(
            phase_b_rows,
            client=client,
            stage_dir=args.stage_dir,
            max_bytes=max_bytes,
            upload=args.upload,
            keep_local=args.keep_local,
            resume=args.resume,
            only_stale=bool(args.only_stale),
            extra_quarantine=extra_quarantine,
            eavs_data_dir=args.eavs_data_dir,
            corpora_root=args.corpora_root,
            enforce_license_gate=enforce_license_gate,
            bucket=args.bucket,
        )

    all_artifacts = [a for r in phase_reports.values() for a in ((r or {}).get("artifacts") or ())]
    all_excluded_inputs = [
        ex for rep in phase_reports.values() for ex in ((rep or {}).get("excluded_inputs") or ())
    ]
    still_quarantined = (phase_reports.get("phase_b_pii_rescues") or {}).get(
        "still_quarantined_pii"
    ) or []
    catalog = {
        "schema_version": "eavs_silver_wave4c_catalog.v1",
        "bucket": args.bucket,
        "generated_at_utc": _utc_now(),
        "phases_run": list(selected_phases),
        "summary": {
            "total_silver_parquets": len(all_artifacts),
            "total_silver_rows": sum(int(a["row_count"]) for a in all_artifacts),
            "total_silver_bytes": sum(int(a["parquet_bytes"]) for a in all_artifacts),
            "total_raw_files_processed": sum(
                int((r or {}).get("processed_files") or 0) for r in phase_reports.values()
            ),
            "excluded_inputs_count": len(all_excluded_inputs),
            "still_quarantined_pii_count": len(still_quarantined),
            "uploaded_to_r2": bool(args.upload),
        },
        "phases": phase_reports,
        "excluded_inputs": all_excluded_inputs,
        "still_quarantined_pii": still_quarantined,
    }
    assert_no_private_leaks(catalog, label="silver_catalog_wave4c.v1.json")

    out_cat = args.out_catalog or (args.stage_dir / "silver_catalog_wave4c.v1.json")
    out_cat.parent.mkdir(parents=True, exist_ok=True)
    out_cat.write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(catalog["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
