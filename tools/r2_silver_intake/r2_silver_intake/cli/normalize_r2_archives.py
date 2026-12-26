#!/usr/bin/env python3
"""Wave 4A streaming archive, PrefLib RCV, GIS (GPKG/SHP), .bz2 & KY PDF-tar Silver normalizer.

Reads ``schema_catalog.parquet`` produced by ``probe_r2_archive.py``, selects eligible
non-PII, non-quarantined unmapped archives (``.zip``, ``.tar.xz``, ``.gpkg.gz``,
``.csv.bz2``) plus ``ky_recap_pdfs_2022G_h2b.tar.gz``, reuses local disk assets before
downloading from R2, unpacks each archive inside an immediately cleaned per-archive temp
directory (keeping peak temp disk < 3 GiB), enforces all fail-closed PII, quarantine,
CVR zero-ballot-row, UTF-16 header, and disk headroom gates, and emits collision-free
``arch_*`` ZSTD Silver Parquets + ``.sha256.json`` receipts under ``silver/v1/``.
"""

from __future__ import annotations

import argparse
import bz2
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import gzip
import hashlib
import inspect
import io
import json
from pathlib import Path
import re
import tarfile
import tempfile
from typing import Any
import zipfile

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._runner_common import (
    adapter_parser_version,
    add_selective_replay_args,
    are_archive_receipts_complete,
    assert_r2_keys_group_closure,
    duckdb_stream_csv_to_parquet,
    emit_census_cd_pl_zip_parquets,
    is_output_fresh,
    load_r2_keys_file,
    matches_selective_filters,
    parse_clusters_arg,
    resolve_override,
    stamp_silver_receipt_v2,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    _infer_state_abbr,
    _slug,
    _upload_silver_pair,
)
from r2_silver_intake.cli.probe_r2_archive import (
    load_extra_quarantine_keys,
    resolve_local_asset_path,
)
from r2_silver_intake.common import (
    assert_disk_headroom,
    receipt_path_for,
    verify_parquet_receipt,
)
from r2_silver_intake.intake.adapters import cvr_canonical
from r2_silver_intake.intake.adapters.archive_unpacker import (
    _validate_archive_member_path,
    _write_stream_to_safe_path,
    convert_gis_to_geojson_silver,
    extract_pdf_bundle_archive,
    inspect_and_classify_zip,
    is_gated_oe_sources_tar,
    is_macos_junk_member,
    open_zip_or_zip_gz,
    parse_cvr_zip,
    parse_rcv_tar_xz,
    unpack_bz2_tabular_or_cvr,
    unpack_clarity_tar_bundle,
    unpack_el155_tar_bundle,
    unpack_json_zip,
    unpack_openelections_tar_bundle,
    unpack_sqlite_gz_to_frames,
    unpack_tabular_zip,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
    assert_cvr_source_allowed,
    load_dominion_manifest_bundle_from_zip,
    parse_dominion_election_event_manifest,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
    finalize_enr_frame,
    parse_enhancedvoting_json,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
)
from r2_silver_intake.intake.adapters.json_structured import (
    explode_big_local_election_results,
    is_enhancedvoting_payload,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    PdfExtractionResult,
    pdf_results_to_frames,
)
from r2_silver_intake.intake.adapters.tabular import (
    is_superseded_stata_dta,
    normalize_empty_strings_to_null,
)
from r2_silver_intake.intake.oracle import (
    RemapDirective,
    detect_pii_zip_members,
    extract_election_years,
    lookup_mirror_quarantine_or_remap,
    strip_part_suffix,
)
from r2_silver_intake.intake.pii_policy import (
    check_catalog_record_pii_gate,
    classify_pii_columns,
    sanitize_dataframe_for_silver,
)
from r2_silver_intake.intake.registry import canonical_header_sig
from r2_silver_intake.intake.schema_probe import sanitize_preview_text
from r2_silver_intake.intake.writers import write_silver_parquet

KY_RECAP_TAR_R2_KEY: str = "raw/fetched-tier-bc/tier2_ky/ky_recap_pdfs_2022G_h2b.tar.gz"
ALL_ARCHIVE_KINDS: tuple[str, ...] = (
    "zip",
    "zip_gz",
    "xz",
    "gpkg",
    "kml_gz",
    "sqlite_gz",
    "bz2",
    "ky_tar",
    "el155_tar",
    "clarity_tar",
    "oe_tar",
)
UNMAPPED_TARGET_EXTS: frozenset[str] = frozenset(
    {".zip", ".zip.gz", ".xz", ".gpkg.gz", ".kml.gz", ".sqlite3.gz", ".sqlite.gz", ".bz2"}
)
MIN_ARCHIVE_FREE_DISK_GIB: float = 25.0
_HARD_REMAP_BLOCK_TOKENS: tuple[str, ...] = (
    "pii",
    "ocr",
    "empty_or_corrupt",
    "encrypted_archive",
    "duplicate_",
    "non_cvr_",
    "probe_error",
    "manual",
)
_REMAPPABLE_EXTRA_MISLABELS: frozenset[str] = frozenset({"mislabeled_state", "mislabeled_cycle"})
_REMAPPABLE_QUARANTINE_ROUTES: frozenset[str] = frozenset(
    {
        "quarantine_mislabel",
        "quarantine_remap_state",
        "quarantine_remap_county",
        "quarantine_remap_cycle",
    }
)
_WY_ARCHIVE_KEY_RE = re.compile(
    r"(?:^|/)(?:wy|wyoming)(?:/|$)|(?:^|[/_-])wy(?:[_-]|$)|wyoming",
    re.IGNORECASE,
)
_REMAP_YEAR_RE = re.compile(r"(20(?:0\d|1\d|2\d|30))")

_VALID_TABULAR_ARCHIVE_KINDS: frozenset[str] = frozenset(
    {
        "census_cd_pl_zip",
        "tabular_zip",
        "json_zip",
        "tar",
        "bz2",
        "sqlite_gz",
        "oe_tar",
        "vra_sec203_zip",
    }
)
_COMPACT_OE_TAR_RE = re.compile(r"(?:^|/)oe_[a-z]{2}_\d{4}", re.IGNORECASE)
_HUBBARDTON_BALLOT_ZIP_RE = re.compile(r"hubbardton_file_[123]\.zip$", re.IGNORECASE)


def _is_tar_archive_key(low_rk: str) -> bool:
    return low_rk.endswith((".tar", ".tar.gz", ".tgz"))


def _is_el155_tar_key(rk: str) -> bool:
    low = (rk or "").lower()
    if not _is_tar_archive_key(low):
        return False
    return (
        "tier29a_sc_el155_all" in low
        or ("tier26b_cloud_cvr_12st" in low and "el155" in low)
        or "_el155" in low
    )


def _is_clarity_tar_key(rk: str) -> bool:
    low = (rk or "").lower()
    if not _is_tar_archive_key(low):
        return False
    base = low.rsplit("/", 1)[-1]
    return "tier11_highroi_clarity" in low or base.startswith("clarity_") or "_clarity_" in low


def _is_compact_oe_tar_key(rk: str) -> bool:
    low = (rk or "").lower()
    if not _is_tar_archive_key(low) or is_gated_oe_sources_tar(low):
        return False
    return _COMPACT_OE_TAR_RE.search(low) is not None or "openelections" in low


def _is_vra_sec203_zip(rk: str) -> bool:
    low = (rk or "").lower()
    return "sec203_puf" in low and low.endswith(".zip")


def _archive_hard_skip_reason(rk: str, row: dict[str, Any]) -> str:
    """Return explicit fail-closed skip reason for superseded/PII/gated W2A cohorts."""
    low = (rk or "").replace("\\", "/").lower()
    base = low.rsplit("/", 1)[-1]
    fmt = _clean_str(row.get("detected_format")).lower()
    if "/alfin/" in low or base.startswith("alfin_"):
        return "already_normalized_alfin"
    if is_superseded_stata_dta(rk):
        return "already_normalized_hall_vbm_dta"
    if "w7d_wait_tenex" in low and (low.endswith((".html", ".htm", ".html.gz")) or fmt == "html"):
        return "already_normalized_tenex_html"
    if "co_tracer" in low and not any(
        tok in base for tok in ("aggregate", "summary", "anonymized")
    ):
        return "pii_co_tracer_donor_blocked"
    if _HUBBARDTON_BALLOT_ZIP_RE.search(low):
        return "ballot_image_pdfs_skip"
    if is_gated_oe_sources_tar(rk):
        return "oe_sources_mega_tar_gated"
    return ""


_SIDECAR_SKIP_SUFFIXES: tuple[str, ...] = (".parts.json", ".manifest.json", ".sha256.json")
_PROVENANCE_COLS: frozenset[str] = frozenset(
    {
        "_source_r2_key",
        "_source_sha256",
        "_source_member",
        "_source_sheet",
        "_source_bundle_key",
        "_source_cols_json",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_str(val: Any) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def archive_output_slug(r2_key: str, source_group: str = "") -> str:
    """Build a deterministic, collision-free slug for one archive's ``arch_*`` outputs."""
    base = Path(r2_key).name
    stem = _slug(base.split(".", 1)[0], max_len=28)
    grp = _slug(source_group, max_len=20)
    h8 = hashlib.sha256(r2_key.encode("utf-8")).hexdigest()[:8]
    parts = [p for p in (grp, stem, h8) if p]
    return "_".join(parts)


def _is_appledouble_or_macos_member(member_name: str) -> bool:
    """Return True for macOS AppleDouble forks (``._*``), ``.DS_Store``, or ``__MACOSX/``."""
    norm = member_name.replace("\\", "/")
    if "__MACOSX/" in norm or norm.startswith("__MACOSX/"):
        return True
    base = Path(norm).name
    return base.startswith("._") or base == ".DS_Store"


def _count_appledouble_members_in_zip(zip_path: Path) -> int:
    try:
        with open_zip_or_zip_gz(zip_path) as eff_p, zipfile.ZipFile(eff_p, "r") as zf:
            return sum(1 for m in zf.namelist() if _is_appledouble_or_macos_member(m))
    except (zipfile.BadZipFile, OSError, ValueError):
        return 0


def _parse_remap_cycle_year(remap_cycle: str | None) -> int:
    if not remap_cycle:
        return 0
    m = _REMAP_YEAR_RE.search(str(remap_cycle))
    return int(m.group(1)) if m else 0


def _format_remapped_jurisdiction(
    remap_county: str | None,
    remap_state: str | None,
) -> str:
    jur = _clean_str(remap_county)
    st = _clean_str(remap_state).upper()
    if jur and st and not jur.upper().endswith(f", {st}") and jur.upper() != st:
        return f"{jur}, {st}"
    return jur or st


def _remap_extra_meta(remap_dir: RemapDirective | None) -> dict[str, Any]:
    if remap_dir is None:
        return {}
    meta: dict[str, Any] = {
        "remapped_from_r2_key": remap_dir.remapped_from_r2_key or remap_dir.r2_key,
        "remap_reason": remap_dir.reason or "s1_override_remap",
    }
    if remap_dir.remap_state:
        meta["remap_state"] = remap_dir.remap_state
    if remap_dir.remap_county:
        meta["remap_county"] = remap_dir.remap_county
    if remap_dir.remap_cycle:
        meta["remap_cycle"] = remap_dir.remap_cycle
    return meta


def _apply_remap_to_cvr_df(
    cvr_df: pd.DataFrame,
    remap_dir: RemapDirective | None,
) -> pd.DataFrame:
    """Stamp authoritative S1 remapped ``jurisdiction_name`` and ``election_label`` on CVR rows."""
    if remap_dir is None or cvr_df.empty:
        return cvr_df
    out = cvr_df.copy()
    remapped_jur = _format_remapped_jurisdiction(remap_dir.remap_county, remap_dir.remap_state)
    if remapped_jur and "jurisdiction_name" in out.columns:
        out["jurisdiction_name"] = remapped_jur
    if remap_dir.remap_cycle and "election_label" in out.columns:
        out["election_label"] = remap_dir.remap_cycle
    return out


def _looks_like_wy_dem_ballots_json(raw_bytes: bytes) -> bool:
    """Return True for WY Dem ``ballots.json``: ``{"ballots": [{"id": ..., "votes": [...]}]}``."""
    head = raw_bytes[:16_384].decode("utf-8-sig", errors="replace")
    if '"ballots"' not in head:
        return False
    try:
        obj = json.loads(raw_bytes.decode("utf-8-sig", errors="replace"))
    except json.JSONDecodeError:
        return False
    if not isinstance(obj, dict):
        return False
    ballots = obj.get("ballots")
    if not isinstance(ballots, list) or not ballots:
        return False
    first = ballots[0]
    return isinstance(first, dict) and "votes" in first and isinstance(first.get("votes"), list)


def _call_wy_dem_ballots_parser(
    raw_bytes: bytes,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
) -> pd.DataFrame:
    """Invoke ``cvr_canonical.parse_wy_dem_ballots_json`` with signature-safe optional kwargs."""
    parser_fn = cvr_canonical.parse_wy_dem_ballots_json
    kwargs: dict[str, Any] = {
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
    }
    try:
        sig = inspect.signature(parser_fn)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if has_var_kw or "source_trust" in sig.parameters:
            kwargs["source_trust"] = source_trust
    except (TypeError, ValueError):
        pass
    return parser_fn(raw_bytes, **kwargs)


def _is_wy_dem_archive_key(r2_key: str) -> bool:
    """Return True only when ``r2_key`` explicitly identifies a Wyoming RCV archive."""
    return bool(_WY_ARCHIVE_KEY_RE.search(r2_key))


def _reaggregate_cvr_frames(frames: Sequence[pd.DataFrame]) -> pd.DataFrame:
    """Concatenate canonical CVR frames and groupby-sum ``votes`` across non-vote keys."""
    non_empty = [f for f in frames if f is not None and not f.empty]
    if not non_empty:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    combined = pd.concat(non_empty, ignore_index=True).loc[:, list(CVR_CANONICAL_COLUMNS)]
    key_cols = list(CVR_CANONICAL_COLUMNS[:-1])
    if len(non_empty) == 1 and not combined.duplicated(subset=key_cols).any():
        return combined
    out = combined.copy()
    out["votes"] = pd.to_numeric(out["votes"], errors="coerce").fillna(0).astype("int64")
    grouped = out.groupby(key_cols, dropna=False, as_index=False, sort=True)["votes"].sum()
    return grouped.loc[:, list(CVR_CANONICAL_COLUMNS)]


def _extract_wy_dem_ballots_from_tar(
    archive_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    other_members_tar_path: Path | None = None,
) -> tuple[pd.DataFrame, int, bool]:
    """Scan a WY ``.tar.xz``/``.tar.*`` for WY Dem ``ballots.json`` in one streaming pass.

    Strictly gated on BOTH Wyoming archive identity (``_is_wy_dem_archive_key(source_r2_key)``)
    and structural payload verification (``_looks_like_wy_dem_ballots_json``) so non-WY
    archives are never mislabeled and fall back to ``parse_rcv_tar_xz`` with zero duplicate
    decompression. When ``other_members_tar_path`` is supplied and non-WY members are present,
    writes those members to an uncompressed sibling ``.tar`` during the same single pass.

    Returns ``(cvr_df, appledouble_skipped_count, has_other_cvr_members)``.
    """
    if not _is_wy_dem_archive_key(source_r2_key):
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS)), 0, True

    frames: list[pd.DataFrame] = []
    appledouble_skipped = 0
    has_other_cvr_members = False
    other_tf: tarfile.TarFile | None = None

    def _stash_other_member(member_name: str, data: bytes) -> None:
        nonlocal other_tf
        if other_members_tar_path is None:
            return
        if other_tf is None:
            other_members_tar_path.parent.mkdir(parents=True, exist_ok=True)
            other_tf = tarfile.open(other_members_tar_path, "w")
        ti = tarfile.TarInfo(name=member_name)
        ti.size = len(data)
        other_tf.addfile(ti, io.BytesIO(data))

    open_mode = "r:xz" if str(archive_path).lower().endswith(".xz") else "r:*"
    try:
        with tarfile.open(archive_path, open_mode) as tf:
            for member in tf:
                if not member.isfile():
                    continue
                if _is_appledouble_or_macos_member(member.name):
                    appledouble_skipped += 1
                    continue
                if detect_pii_zip_members([member.name]):
                    raise ValueError(f"pii_tar_member_blocked:{member.name}")
                base = Path(member.name.replace("\\", "/")).name.lower()
                base_no_comp = re.sub(r"\.(?:gz|bz2)$", "", base)
                if not base_no_comp.endswith(".json"):
                    if base_no_comp.endswith(
                        (
                            ".toi",
                            ".toc",
                            ".soi",
                            ".soc",
                            ".csv",
                            ".tsv",
                            ".txt",
                            ".xlsx",
                            ".xls",
                            ".xml",
                            ".cvr",
                            ".jsonl",
                            ".ndjson",
                        )
                    ):
                        has_other_cvr_members = True
                        if other_members_tar_path is not None:
                            fh_other = tf.extractfile(member)
                            if fh_other is not None:
                                _stash_other_member(member.name, fh_other.read())
                    continue
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                orig_b = fh.read()
                if "manifest" in base_no_comp:
                    _stash_other_member(member.name, orig_b)
                    continue
                raw_b = orig_b
                if raw_b[:2] == b"\x1f\x8b":
                    raw_b = gzip.decompress(raw_b)
                elif raw_b[:3] == b"BZh":
                    raw_b = bz2.decompress(raw_b)
                if _looks_like_wy_dem_ballots_json(raw_b):
                    part = _call_wy_dem_ballots_parser(
                        raw_b,
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                    )
                    if part is not None and not part.empty:
                        frames.append(part)
                else:
                    has_other_cvr_members = True
                    _stash_other_member(member.name, orig_b)
    finally:
        if other_tf is not None:
            other_tf.close()

    if not frames:
        return (
            pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS)),
            appledouble_skipped,
            has_other_cvr_members,
        )
    return _reaggregate_cvr_frames(frames), appledouble_skipped, has_other_cvr_members


def _looks_like_big_local_df(df: pd.DataFrame) -> bool:
    """Return True when a tabular DataFrame holds unexploded Big Local election result snapshots."""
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
    license_class: str = "",
    enforce_license_gate: bool = True,
) -> tuple[pd.DataFrame, bool, bool]:
    """Explode Big Local News snapshot DataFrames and enforce Ring-0 PII classification.

    Returns ``(result_df, was_exploded, was_pii_blocked)``.
    """
    if not _looks_like_big_local_df(df):
        return df, False, False
    exploded = explode_big_local_election_results(
        df,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_group=source_group or "big_local_election_results",
        source_trust=source_trust,
    )
    if exploded.empty:
        return df, False, False

    data_cols = [c for c in exploded.columns if not str(c).startswith("_source_")]
    policy = classify_pii_columns(
        data_cols,
        r2_key=source_r2_key,
        license_class=license_class,
        source_group=source_group or "big_local_election_results",
        enforce_license_gate=enforce_license_gate,
    )
    if not policy["admissible"]:
        return pd.DataFrame(), True, True

    if policy["drop_cols"]:
        exploded = explode_big_local_election_results(
            df,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_group=source_group or "big_local_election_results",
            source_trust=source_trust,
            drop_cols=policy["drop_cols"],
        )
        if exploded.empty:
            return pd.DataFrame(), True, False

    try:
        exploded_clean, _rename_map = sanitize_dataframe_for_silver(
            exploded, policy, entity_grain="voter_aggregate", context=source_r2_key
        )
    except ValueError:
        return pd.DataFrame(), True, True

    return exploded_clean, True, False


def classify_catalog_row_kind(row: dict[str, Any]) -> str | None:
    """Return one of ``ALL_ARCHIVE_KINDS`` if eligible, else ``None``."""
    rk = _clean_str(row.get("r2_key"))
    if not rk:
        return None
    low_rk = rk.lower()
    base = low_rk.rsplit("/", 1)[-1]
    if low_rk.endswith(_SIDECAR_SKIP_SUFFIXES) or ".part" in base:
        return None

    if rk == KY_RECAP_TAR_R2_KEY:
        return "ky_tar"

    route = _clean_str(row.get("route"))
    fmt = _clean_str(row.get("detected_format")).lower()
    if route.startswith(("skip_", "quarantine_")) and not (
        lookup_mirror_quarantine_or_remap(rk)[1] is not None
        and route in _REMAPPABLE_QUARANTINE_ROUTES
    ):
        return None

    # Allowlisted tar / tar.gz cohorts (oe_sources_* mega-tars stay gated).
    if _is_el155_tar_key(rk):
        return "el155_tar"
    if _is_clarity_tar_key(rk):
        return "clarity_tar"
    if _is_compact_oe_tar_key(rk):
        return "oe_tar"

    _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
    ext = _clean_str(row.get("declared_ext")).lower()
    if low_rk.endswith(".zip.gz"):
        ext = ".zip.gz"
    elif low_rk.endswith(".kml.gz"):
        ext = ".kml.gz"
    elif low_rk.endswith(".sqlite3.gz"):
        ext = ".sqlite3.gz"
    elif low_rk.endswith(".sqlite.gz"):
        ext = ".sqlite.gz"
    elif ext not in UNMAPPED_TARGET_EXTS:
        if low_rk.endswith(".gpkg.gz"):
            ext = ".gpkg.gz"
        elif low_rk.endswith(".tar.xz") or low_rk.endswith(".xz"):
            ext = ".xz"
        elif low_rk.endswith(".bz2"):
            ext = ".bz2"
        elif low_rk.endswith(".zip"):
            ext = ".zip"
        else:
            return None

    is_remapped_archive = remap_dir is not None and low_rk.endswith(
        (".zip", ".zip.gz", ".tar.xz", ".xz", ".gpkg.gz", ".kml.gz", ".bz2")
    )
    is_tabular_xz = route == "tabular" and ext == ".xz"
    is_kml_route = ext == ".kml.gz" and (route in ("unmapped", "geojson") or fmt == "kml")
    is_sqlite_route = ext in (".sqlite3.gz", ".sqlite.gz") and (
        route in ("unmapped", "sqlite", "tabular") or fmt == "sqlite"
    )
    is_zip_gz_route = ext == ".zip.gz" and route in ("unmapped", "cvr_canonical", "geojson")
    if (
        route != "unmapped"
        and not is_remapped_archive
        and not is_tabular_xz
        and not is_kml_route
        and not is_sqlite_route
        and not is_zip_gz_route
    ):
        return None

    if ext == ".zip":
        return "zip"
    if ext == ".zip.gz":
        return "zip_gz"
    if ext == ".xz":
        return "xz"
    if ext == ".gpkg.gz":
        return "gpkg"
    if ext == ".kml.gz":
        return "kml_gz"
    if ext in (".sqlite3.gz", ".sqlite.gz"):
        return "sqlite_gz"
    if ext == ".bz2":
        return "bz2"
    return None


def _effective_cvr_quarantine_args(
    rk: str,
    row: dict[str, Any],
    extra_quarantine: dict[str, str],
    remap_dir: RemapDirective | None,
) -> tuple[str, dict[str, str]]:
    """Preserve hard-block quarantine reasons while clearing remapped CVR mislabel annotations."""
    raw_q = _clean_str(row.get("quarantine_reason"))
    is_cvr_remapped = remap_dir is not None and (
        not remap_dir.remap_route or remap_dir.remap_route == "cvr_canonical"
    )
    if not is_cvr_remapped:
        return raw_q, extra_quarantine
    raw_low = raw_q.lower()
    is_remappable_raw_q = raw_low.startswith("mislabeled_") and not any(
        tok in raw_low for tok in _HARD_REMAP_BLOCK_TOKENS
    )
    eff_q = "" if is_remappable_raw_q else raw_q
    if not extra_quarantine:
        return eff_q, extra_quarantine
    base_key = strip_part_suffix(rk)
    if rk not in extra_quarantine and base_key not in extra_quarantine:
        return eff_q, extra_quarantine
    filtered_extra = dict(extra_quarantine)
    for key in (rk, base_key):
        if key in filtered_extra:
            val_low = str(filtered_extra[key]).strip().lower()
            if val_low in _REMAPPABLE_EXTRA_MISLABELS and not any(
                tok in val_low for tok in _HARD_REMAP_BLOCK_TOKENS
            ):
                filtered_extra.pop(key, None)
    return eff_q, filtered_extra


def is_archive_row_admissible(
    row: dict[str, Any],
    *,
    extra_quarantine: dict[str, str],
    max_bytes: int,
    enforce_license_gate: bool = True,
) -> tuple[bool, str]:
    """Fail-closed admission check honoring S1 RemapDirectives BEFORE fetching any archive bytes."""
    rk = _clean_str(row.get("r2_key"))
    route = _clean_str(row.get("route"))
    q_reason = _clean_str(row.get("quarantine_reason"))

    sup_ov = resolve_override(rk)
    if sup_ov is not None and sup_ov.format == "superseded_skip":
        return False, "superseded_skip"

    hard_skip = _archive_hard_skip_reason(rk, row)
    if hard_skip:
        return False, hard_skip

    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
    if q_entry is not None:
        return False, q_entry[0]
    if rk in extra_quarantine:
        ext_q = str(extra_quarantine[rk])
        ext_low = ext_q.strip().lower()
        is_remappable_extra = (
            remap_dir is not None
            and ext_low in _REMAPPABLE_EXTRA_MISLABELS
            and not any(tok in ext_low for tok in _HARD_REMAP_BLOCK_TOKENS)
        )
        if not is_remappable_extra:
            return False, ext_q
    pii_ok, pii_reason = check_catalog_record_pii_gate(
        row, enforce_license_gate=enforce_license_gate
    )
    if not pii_ok:
        return False, pii_reason
    if route.startswith(("skip_", "quarantine_")) or route == "pdf_needs_ocr":
        if not (remap_dir is not None and route in _REMAPPABLE_QUARANTINE_ROUTES):
            return False, route
    if q_reason:
        q_low = q_reason.strip().lower()
        is_remappable_q = (
            remap_dir is not None
            and q_low.startswith("mislabeled_")
            and not any(tok in q_low for tok in _HARD_REMAP_BLOCK_TOKENS)
        )
        if not is_remappable_q:
            return False, q_reason
    stored_bytes = int(row.get("stored_bytes") or 0)
    if max_bytes > 0 and stored_bytes > max_bytes:
        return False, "exceeds_max_file_mib"
    return True, ""


def select_archive_rows(
    records: Sequence[dict[str, Any]],
    *,
    kinds: Sequence[str] = ALL_ARCHIVE_KINDS,
    limit: int = 0,
) -> list[tuple[str, dict[str, Any]]]:
    """Select eligible rows from ``schema_catalog.parquet`` filtered by ``kinds`` and ``limit``."""
    allowed = set(kinds)
    selected: list[tuple[str, dict[str, Any]]] = []
    seen_keys: set[str] = set()
    for row in records:
        kind = classify_catalog_row_kind(row)
        if kind is None or kind not in allowed:
            continue
        rk = _clean_str(row.get("r2_key"))
        if rk in seen_keys:
            continue
        seen_keys.add(rk)
        selected.append((kind, dict(row)))
        if limit > 0 and len(selected) >= limit:
            break
    return selected


def _resolve_or_download_archive(
    client: R2Client | None,
    *,
    r2_key: str,
    dest_dir: Path,
    expected_size: int = 0,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
) -> tuple[Path, bool]:
    """Return ``(local_path, is_temp_download)`` reusing verified local files before R2."""
    local_path = resolve_local_asset_path(
        r2_key,
        eavs_data_dir=eavs_data_dir,
        corpora_root=corpora_root,
    )
    if local_path is not None and (
        expected_size <= 0 or local_path.stat().st_size == expected_size
    ):
        return local_path, False
    if client is None:
        raise RuntimeError(f"No R2Client configured to download missing local asset {r2_key}")
    raw_name = re.sub(r"[^A-Za-z0-9._\-]+", "_", Path(r2_key).name) or "archive.bin"
    dest_path = dest_dir / raw_name
    client.download_to_file(r2_key, dest_path)
    return dest_path, True


def _existing_artifact_info(pq_path: Path, silver_r2_key: str) -> dict[str, Any]:
    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
    meta = pq.read_metadata(pq_path)
    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": f"{silver_r2_key}.sha256.json",
        "parquet_bytes": int(size_bytes),
        "parquet_sha256": sha_hex,
        "parquet_md5": md5_hex,
        "row_count": int(meta.num_rows),
        "col_count": int(meta.num_columns),
        "uploaded": False,
        "resumed": True,
    }


def _find_resumed_artifacts(stage_dir: Path, slug: str) -> list[tuple[str, dict[str, Any]]]:
    """Check whether any ``arch_*_{slug}[__*.parquet|.parquet]`` + receipt exists on disk."""
    silver_v1 = stage_dir / "silver" / "v1"
    families = (
        ("cvr_canonical", "arch_cvr"),
        ("enr", "arch_enr"),
        ("geojson", "arch_gis"),
        ("tabular", "arch_tab"),
    )
    found: list[tuple[str, dict[str, Any]]] = []
    receipts: list[dict[str, Any]] = []
    for fam, prefix in families:
        fam_dir = silver_v1 / fam
        exact = fam_dir / f"{prefix}_{slug}.parquet"
        matches: list[Path] = []
        if exact.is_file():
            matches.append(exact)
        if fam_dir.is_dir():
            matches.extend(sorted(fam_dir.glob(f"{prefix}_{slug}__*.parquet")))
        for pq_path in matches:
            if pq_path.is_file() and receipt_path_for(pq_path).is_file():
                try:
                    rec = verify_parquet_receipt(pq_path)
                except Exception:
                    continue
                silver_key = f"silver/v1/{fam}/{pq_path.name}"
                found.append((fam, _existing_artifact_info(pq_path, silver_key)))
                receipts.append(rec)
    if found and not are_archive_receipts_complete(receipts):
        return []
    return found


def _load_resumed_pdf_keys(stage_dir: Path) -> set[str]:
    """Read already-processed PDF parent archive R2 keys from ``arch_pdf_summary.parquet``."""
    sum_pq = stage_dir / "silver" / "v1" / "pdf_reports" / "arch_pdf_summary.parquet"
    if not (sum_pq.is_file() and receipt_path_for(sum_pq).is_file()):
        return set()
    try:
        df = pd.read_parquet(sum_pq, columns=["source_r2_key"])
    except Exception:
        return set()
    return {str(k).split("::", 1)[0] for k in df["source_r2_key"].dropna().astype(str)}


_PRE_CYCLE_PREFIX_RE = re.compile(r"(?i)(?:^|(?<=[/_-]))pre(20(?:0\d|1\d|2\d|30))__+")
_EXPORT_TS_COMPACT_RE = re.compile(r"(?i)cvr[_-]?exports?[_-]?\d{8,14}")
_EXPORT_TS_DATED_RE = re.compile(
    r"(?i)cvr[_-]?exports?[-_]\d{1,2}[-_]\d{1,2}[-_]\d{4}(?:[-_]\d{1,2}[-_]\d{1,2}[-_]\d{1,2}(?:[-_][ap]m)?)?"
)
_COMPACT_ELECTION_DATE_RE = re.compile(
    r"(?<!\d)(20(?:0\d|1\d|2\d|30))(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)"
)


def _infer_cycle_from_key(r2_key: str) -> int:
    """Infer election cycle year from an R2 key, ignoring ``preYYYY__`` and export timestamps."""
    pre_ceiling = 0
    for m in _PRE_CYCLE_PREFIX_RE.finditer(r2_key):
        yr = int(m.group(1))
        if pre_ceiling == 0 or yr < pre_ceiling:
            pre_ceiling = yr
    cleaned = _PRE_CYCLE_PREFIX_RE.sub("", r2_key)
    cleaned = _EXPORT_TS_COMPACT_RE.sub("", cleaned)
    cleaned_no_dated_export = _EXPORT_TS_DATED_RE.sub("", cleaned)

    years = [int(y) for y in extract_election_years(cleaned_no_dated_export)]
    if not years:
        years = [
            int(m.group(1)) for m in _COMPACT_ELECTION_DATE_RE.finditer(cleaned_no_dated_export)
        ]
    if pre_ceiling > 0:
        years = [y for y in years if y < pre_ceiling]
    return years[0] if years else 0


def _read_dominion_event_meta_from_zip(zip_path: Path) -> tuple[str, str]:
    """Read ``(election_label, jurisdiction)`` from ``ElectionEventManifest.json`` in a ZIP."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for mname in zf.namelist():
                if _is_appledouble_or_macos_member(mname):
                    continue
                if mname.rsplit("/", 1)[-1].lower() == "electioneventmanifest.json":
                    return parse_dominion_election_event_manifest(zf.read(mname))
    except (zipfile.BadZipFile, OSError, KeyError):
        return "", ""
    return "", ""


_SIBLING_DOMINION_MANIFEST_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "votedatabase_cvr_mirror/ca/pre2024__san_bernardino__Attachments-",
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
            "pre2024__san_bernardino__Attachments-2_3_-_CVRs_California_-"
            "_San_Bernardino_County_public_records_request_22-2777.zip",
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
            "pre2024__san_bernardino__Attachments-55_56_57_-_CVRs_California_-"
            "_San_Bernardino_County_public_records_request_22-2777.zip",
        ),
    ),
)
_SIBLING_MANIFEST_CACHE: dict[
    str,
    tuple[
        tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]],
        tuple[str, str],
        tuple[str, ...],
    ],
] = {}
_SIBLING_MANIFEST_LOCK = __import__("threading").Lock()


def _load_sibling_dominion_manifests(
    r2_key: str,
    *,
    client: R2Client | None,
    stage_dir: Path,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
) -> tuple[
    tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]] | None,
    tuple[str, str] | None,
    tuple[str, ...],
]:
    """Load and process-cache cross-attachment Dominion manifests for split FOIA bundles."""
    match_group = next(
        (
            (prefix, sib_keys)
            for prefix, sib_keys in _SIBLING_DOMINION_MANIFEST_GROUPS
            if prefix in r2_key
        ),
        None,
    )
    if match_group is None:
        return None, None, ()
    prefix, sib_keys = match_group
    with _SIBLING_MANIFEST_LOCK:
        cached = _SIBLING_MANIFEST_CACHE.get(prefix)
        if cached is not None:
            return cached[0], cached[1], tuple(k for k in cached[2] if k != r2_key)

        contests: dict[str, str] = {}
        candidates: dict[str, str] = {}
        precincts: dict[str, str] = {}
        groups: dict[str, str] = {}
        ev_label = ""
        ev_jur = ""
        loaded_keys: list[str] = []

        with tempfile.TemporaryDirectory(dir=stage_dir, prefix="sib_manifest_") as td:
            td_root = Path(td)
            for idx, sib_key in enumerate(sib_keys):
                local_sib = resolve_local_asset_path(
                    sib_key, eavs_data_dir=eavs_data_dir, corpora_root=corpora_root
                )
                sib_path: Path | None = None
                if local_sib is not None and local_sib.is_file():
                    sib_path = local_sib
                elif client is not None:
                    dest = td_root / f"sib_{idx}.zip"
                    try:
                        client.download_to_file(sib_key, dest)
                        sib_path = dest
                    except Exception:
                        continue
                if sib_path is None:
                    continue
                try:
                    with zipfile.ZipFile(sib_path, "r") as zf:
                        (sc, scand, sp, scg), (sel, sej) = load_dominion_manifest_bundle_from_zip(
                            zf, _max_depth=2
                        )
                    for src, dst in (
                        (sc, contests),
                        (scand, candidates),
                        (sp, precincts),
                        (scg, groups),
                    ):
                        for k, v in src.items():
                            dst.setdefault(k, v)
                    if sel and not ev_label:
                        ev_label = sel
                    if sej and not ev_jur:
                        ev_jur = sej
                    loaded_keys.append(sib_key)
                except (zipfile.BadZipFile, OSError):
                    continue

        if not any((contests, candidates, precincts, groups)) and not ev_label:
            return None, None, ()
        bundle = (
            (contests, candidates, precincts, groups),
            (ev_label, ev_jur),
            tuple(loaded_keys),
        )
        _SIBLING_MANIFEST_CACHE[prefix] = bundle
        return bundle[0], bundle[1], tuple(k for k in bundle[2] if k != r2_key)


def _emit_cvr_parquet(
    df: pd.DataFrame,
    *,
    stage_dir: Path,
    slug: str,
    r2_key: str,
    sha256: str,
    source_group: str,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    bucket: str,
    extra_meta_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out_dir = stage_dir / "silver" / "v1" / "cvr_canonical"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pq = out_dir / f"arch_cvr_{slug}.parquet"
    silver_key = f"silver/v1/cvr_canonical/arch_cvr_{slug}.parquet"
    extra_meta: dict[str, Any] = {
        "source_group": source_group,
        "source_file_count": 1,
        "total_votes_aggregated": int(df["votes"].sum()),
        "vendor_formats": sorted(set(df["vendor_format"].astype(str))),
    }
    if extra_meta_updates:
        extra_meta.update(extra_meta_updates)
    pq_path, rec_path = write_silver_parquet(
        df,
        out_pq,
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=[f"r2://{bucket}/{r2_key}"],
        entity_grain="voter_aggregate",
        raw_sha256={r2_key: sha256} if sha256 else None,
        visibility="public",
        parser_version=adapter_parser_version("cvr_canonical"),
        adapter_id="cvr_canonical",
        silver_r2_key=silver_key,
        conservation={"raw_rows": len(df), "silver_rows": len(df), "bad_rows": 0},
        extra_meta=extra_meta,
    )
    return _upload_silver_pair(
        client,
        pq_path,
        rec_path,
        silver_key,
        upload=upload,
        keep_local=keep_local,
    )


def _try_parse_enhancedvoting_zip_enr(
    zip_path: Path,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
) -> pd.DataFrame | None:
    """Return finalized ENR DataFrame if ``zip_path`` contains EnhancedVoting ``export.json``."""
    frames: list[pd.DataFrame] = []
    state_abbr = _infer_state_abbr(source_r2_key)
    with zipfile.ZipFile(zip_path, "r") as zf:
        json_members = [
            m
            for m in zf.namelist()
            if not _is_appledouble_or_macos_member(m) and m.lower().endswith(".json")
        ]
        if not json_members:
            return None
        for mname in json_members:
            raw = zf.read(mname)
            try:
                probe = json.loads(raw.decode("utf-8-sig", errors="replace"))
            except json.JSONDecodeError:
                continue
            if is_enhancedvoting_payload(probe):
                df_enr = parse_enhancedvoting_json(
                    raw,
                    source_r2_key=f"{source_r2_key}::{mname}",
                    source_sha256=source_sha256,
                    state_abbr=state_abbr,
                    source_trust=source_trust,
                )
                if not df_enr.empty:
                    mismatches = reconcile_vote_type_totals(df_enr)
                    if mismatches:
                        raise ValueError(
                            f"EnhancedVoting ENR conservation failed in {mname}: {mismatches[:2]}"
                        )
                    frames.append(df_enr)
    if not frames:
        return None
    return finalize_enr_frame(pd.concat(frames, ignore_index=True))


def _emit_enr_parquet(
    df: pd.DataFrame,
    *,
    stage_dir: Path,
    slug: str,
    r2_key: str,
    sha256: str,
    source_group: str,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    bucket: str,
    extra_meta_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out_dir = stage_dir / "silver" / "v1" / "enr"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pq = out_dir / f"arch_enr_{slug}.parquet"
    silver_key = f"silver/v1/enr/arch_enr_{slug}.parquet"
    extra_meta: dict[str, Any] = {
        "source_group": source_group,
        "source_file_count": 1,
        "archive_kind": "json_zip_enhancedvoting",
        "vendors": sorted(set(df["vendor"].astype(str))),
    }
    if extra_meta_updates:
        extra_meta.update(extra_meta_updates)
    pq_path, rec_path = write_silver_parquet(
        df,
        out_pq,
        expected_columns=ELECTION_RESULTS_COLUMNS,
        arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
        source_urls=[f"r2://{bucket}/{r2_key}"],
        entity_grain="voter_aggregate",
        raw_sha256={r2_key: sha256} if sha256 else None,
        visibility="public",
        parser_version=adapter_parser_version("json_enr"),
        adapter_id="json_enr",
        silver_r2_key=silver_key,
        conservation={"raw_rows": len(df), "silver_rows": len(df), "bad_rows": 0},
        extra_meta=extra_meta,
    )
    return _upload_silver_pair(
        client,
        pq_path,
        rec_path,
        silver_key,
        upload=upload,
        keep_local=keep_local,
    )


def _emit_vra_sec203_zip_duckdb(
    archive_path: Path,
    *,
    stage_dir: Path,
    slug: str,
    r2_key: str,
    sha256: str,
    source_group: str,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    bucket: str,
    extra_meta_updates: dict[str, Any] | None = None,
) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    """Stream VRA Sec203 PUF ZIP CSVs via DuckDB (never loading 118 MiB CSVs into pandas RAM)."""
    outputs: list[tuple[str, dict[str, Any]]] = []
    pii_blocked: list[str] = []
    out_dir = stage_dir / "silver" / "v1" / "tabular"
    out_dir.mkdir(parents=True, exist_ok=True)

    with (
        open_zip_or_zip_gz(archive_path) as eff_zip,
        zipfile.ZipFile(eff_zip, "r") as zf,
        tempfile.TemporaryDirectory(prefix="vra_sec203_") as td,
    ):
        td_root = Path(td)
        clean_members = [m for m in zf.namelist() if not is_macos_junk_member(m)]
        zip_pii = detect_pii_zip_members(clean_members)
        if zip_pii:
            raise ValueError(f"pii_zip_members_blocked:{','.join(zip_pii[:3])}")

        for m in sorted(clean_members):
            if m.endswith("/") or not m.lower().endswith(".csv"):
                continue
            _validate_archive_member_path(td_root, m)
            with zf.open(m, "r") as zfh:
                tmp_csv = _write_stream_to_safe_path(zfh, td_root, m)
            try:
                # Fail-closed PII header check before streaming to Parquet.
                with tmp_csv.open("r", encoding="utf-8-sig", errors="replace") as hfh:
                    hdr_line = hfh.readline()
                hdr_cols = [c.strip() for c in hdr_line.split(",") if c.strip()]
                pii_dec = classify_pii_columns(
                    hdr_cols,
                    r2_key=r2_key,
                    allowlist_key=m,
                    enforce_license_gate=False,
                )
                if not pii_dec.get("admissible"):
                    pii_blocked.append(m)
                    continue

                mem_slug = _slug(Path(m).stem, max_len=28)
                fname = f"arch_tab_{slug}__{mem_slug}.parquet"
                out_pq = out_dir / fname
                silver_key = f"silver/v1/tabular/{fname}"
                sres = duckdb_stream_csv_to_parquet(
                    tmp_csv,
                    out_pq,
                    source_r2_key=r2_key,
                    source_sha256=sha256,
                    source_member=m,
                    visibility="public",
                )
                extra_meta: dict[str, Any] = {
                    "family": "tabular",
                    "archive_kind": "vra_sec203_zip",
                    "source_group": source_group,
                    "source_member": m,
                    "source_file_count": 1,
                    "streamed_via": "duckdb_stream_csv_to_parquet",
                }
                if extra_meta_updates:
                    extra_meta.update(extra_meta_updates)
                pq_path, rec_path = stamp_silver_receipt_v2(
                    out_pq,
                    source_urls=[f"r2://{bucket}/{r2_key}"],
                    entity_grain="voter_aggregate",
                    raw_sha256={r2_key: sha256} if sha256 else None,
                    visibility="public",
                    parser_version=adapter_parser_version("tabular"),
                    adapter_id="vra_sec203_zip",
                    silver_r2_key=silver_key,
                    conservation={
                        "raw_rows": int(sres.silver_rows) + int(sres.bad_rows),
                        "silver_rows": int(sres.silver_rows),
                        "bad_rows": int(sres.bad_rows),
                    },
                    extra_meta=extra_meta,
                )
                art = _upload_silver_pair(
                    client,
                    pq_path,
                    rec_path,
                    silver_key,
                    upload=upload,
                    keep_local=keep_local,
                )
                outputs.append(("tabular", art))
            finally:
                tmp_csv.unlink(missing_ok=True)
    return outputs, pii_blocked


def _emit_gis_parquet(
    df: pd.DataFrame,
    *,
    stage_dir: Path,
    slug: str,
    r2_key: str,
    sha256: str,
    source_group: str,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    bucket: str,
    extra_meta_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out_dir = stage_dir / "silver" / "v1" / "geojson"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pq = out_dir / f"arch_gis_{slug}.parquet"
    silver_key = f"silver/v1/geojson/arch_gis_{slug}.parquet"
    extra_meta: dict[str, Any] = {
        "source_group": source_group,
        "source_file_count": 1,
        "invalid_coord_rows": int((~df["coords_valid"]).sum()),
    }
    if extra_meta_updates:
        extra_meta.update(extra_meta_updates)
    pq_path, rec_path = write_silver_parquet(
        df,
        out_pq,
        expected_columns=GEOJSON_FEATURES_COLUMNS,
        arrow_schema=GEOJSON_FEATURES_ARROW_SCHEMA,
        source_urls=[f"r2://{bucket}/{r2_key}"],
        entity_grain="public_facility",
        raw_sha256={r2_key: sha256} if sha256 else None,
        visibility="public",
        parser_version=adapter_parser_version("geojson"),
        adapter_id="geojson",
        silver_r2_key=silver_key,
        conservation={"raw_rows": len(df), "silver_rows": len(df), "bad_rows": 0},
        extra_meta=extra_meta,
    )
    return _upload_silver_pair(
        client,
        pq_path,
        rec_path,
        silver_key,
        upload=upload,
        keep_local=keep_local,
    )


def _emit_tabular_parquet(
    df: pd.DataFrame,
    *,
    stage_dir: Path,
    slug: str,
    r2_key: str,
    sha256: str,
    source_group: str,
    subtotals_dropped: int,
    archive_kind: str,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    bucket: str,
    suffix: str = "",
    extra_meta_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out_dir = stage_dir / "silver" / "v1" / "tabular"
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = f"arch_tab_{slug}__{suffix}.parquet" if suffix else f"arch_tab_{slug}.parquet"
    out_pq = out_dir / fname
    silver_key = f"silver/v1/tabular/{fname}"
    prov_exclude = [
        c for c in df.columns if str(c).startswith("_source_") or str(c) in _PROVENANCE_COLS
    ]
    norm_df = normalize_empty_strings_to_null(df, exclude_cols=prov_exclude)
    data_cols = [c for c in norm_df.columns if c not in _PROVENANCE_COLS]
    hdr_sig = canonical_header_sig(data_cols) or slug[-8:]
    extra_meta: dict[str, Any] = {
        "family": "tabular",
        "archive_kind": archive_kind,
        "source_group": source_group,
        "header_sig": hdr_sig,
        "source_file_count": 1,
        "subtotals_dropped": int(subtotals_dropped),
    }
    if extra_meta_updates:
        extra_meta.update(extra_meta_updates)
    pq_path, rec_path = write_silver_parquet(
        norm_df,
        out_pq,
        expected_columns=list(norm_df.columns),
        arrow_schema=None,
        source_urls=[f"r2://{bucket}/{r2_key}"],
        entity_grain="voter_aggregate",
        raw_sha256={r2_key: sha256} if sha256 else None,
        visibility="public",
        parser_version=adapter_parser_version(archive_kind or "archive_tabular"),
        adapter_id=archive_kind or "archive_tabular",
        silver_r2_key=silver_key,
        conservation={
            "raw_rows": len(norm_df) + int(subtotals_dropped),
            "silver_rows": len(norm_df),
            "footer_rows": int(subtotals_dropped),
            "bad_rows": 0,
        },
        extra_meta=extra_meta,
    )
    return _upload_silver_pair(
        client,
        pq_path,
        rec_path,
        silver_key,
        upload=upload,
        keep_local=keep_local,
    )


def _process_one_archive(
    kind: str,
    row: dict[str, Any],
    *,
    client: R2Client | None,
    stage_dir: Path,
    max_bytes: int,
    upload: bool,
    keep_local: bool,
    resume: bool,
    resumed_pdf_keys: set[str],
    extra_quarantine: dict[str, str],
    eavs_data_dir: Path | None,
    corpora_root: Path | None,
    bucket: str,
    max_pdf_pages: int,
    min_free_gib: float,
    only_stale: bool = False,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Process one archive inside an immediately cleaned per-archive TemporaryDirectory."""
    rk = _clean_str(row.get("r2_key"))
    sha = _clean_str(row.get("sha256"))
    source_group = _clean_str(row.get("source_group")) or "archives"
    source_trust = _clean_str(row.get("source_trust")) or "official_or_primary"
    slug = archive_output_slug(rk, source_group)
    _, remap_dir = lookup_mirror_quarantine_or_remap(rk)
    state_abbr = (
        remap_dir.remap_state if remap_dir is not None and remap_dir.remap_state else ""
    ) or _infer_state_abbr(rk)
    remap_county = (remap_dir.remap_county or "") if remap_dir is not None else ""
    cycle = _parse_remap_cycle_year(
        remap_dir.remap_cycle if remap_dir is not None else None
    ) or _infer_cycle_from_key(rk)

    ok, reason = is_archive_row_admissible(
        row,
        extra_quarantine=extra_quarantine,
        max_bytes=max_bytes,
        enforce_license_gate=enforce_license_gate,
    )
    if not ok:
        return {
            "r2_key": rk,
            "kind": kind,
            "status": "skipped",
            "reason": sanitize_preview_text(reason),
        }

    if only_stale:
        existing = _find_resumed_artifacts(stage_dir, slug)
        if existing:
            exp_shas = {rk: sha} if sha else {}
            all_fresh = bool(exp_shas)
            for _, a in existing:
                skey = str(a["silver_r2_key"])
                pq_f = stage_dir / skey
                rec_f = receipt_path_for(pq_f)
                try:
                    rec_data = json.loads(rec_f.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    all_fresh = False
                    break
                extra_meta = rec_data.get("extra_meta")
                akind = (
                    str(extra_meta.get("archive_kind") or "").strip()
                    if isinstance(extra_meta, dict)
                    else ""
                )
                if "/cvr_canonical/" in skey:
                    exp_pver = adapter_parser_version("cvr_canonical")
                elif "/enr/" in skey:
                    exp_pver = adapter_parser_version("json_enr")
                elif "/geojson/" in skey:
                    exp_pver = adapter_parser_version("geojson")
                elif "/pdf_reports/" in skey:
                    exp_pver = adapter_parser_version("pdf_report")
                elif akind in _VALID_TABULAR_ARCHIVE_KINDS:
                    exp_pver = adapter_parser_version(akind)
                else:
                    exp_pver = adapter_parser_version(kind or "archive_tabular")
                if not is_output_fresh(
                    pq_f,
                    expected_raw_shas=exp_shas,
                    parser_version=exp_pver,
                    visibility="public",
                ):
                    all_fresh = False
                    break
            if all_fresh:
                return {"r2_key": rk, "kind": kind, "status": "resumed", "outputs": existing}
    elif resume:
        if kind == "ky_tar" and rk in resumed_pdf_keys:
            return {"r2_key": rk, "kind": kind, "status": "resumed", "outputs": []}
        existing = _find_resumed_artifacts(stage_dir, slug)
        if existing:
            return {"r2_key": rk, "kind": kind, "status": "resumed", "outputs": existing}
        if kind == "zip" and rk in resumed_pdf_keys:
            return {"r2_key": rk, "kind": kind, "status": "resumed", "outputs": []}

    assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

    outputs: list[tuple[str, dict[str, Any]]] = []
    pdf_results: list[PdfExtractionResult] = []
    pdf_ocr_count = 0
    pdf_pii_blocked = 0
    zip_class = ""
    subtotals_dropped = 0
    appledouble_skipped = 0
    pii_blocked_members: list[str] = []
    common_extra_meta: dict[str, Any] = _remap_extra_meta(remap_dir)

    with tempfile.TemporaryDirectory(dir=stage_dir, prefix="arch_work_") as td:
        td_root = Path(td)
        try:
            archive_path, _ = _resolve_or_download_archive(
                client,
                r2_key=rk,
                dest_dir=td_root,
                expected_size=int(row.get("stored_bytes") or 0),
                eavs_data_dir=eavs_data_dir,
                corpora_root=corpora_root,
            )
            if not sha:
                sha = sha256_and_md5_file(archive_path)[0]
        except Exception as exc:
            return {
                "r2_key": rk,
                "kind": kind,
                "status": "skipped",
                "reason": f"download_err:{sanitize_preview_text(str(exc))[:100]}",
            }

        try:
            if kind == "xz":
                eff_q_reason, eff_extra_q = _effective_cvr_quarantine_args(
                    rk, row, extra_quarantine, remap_dir
                )
                assert_cvr_source_allowed(
                    rk,
                    license_class=_clean_str(row.get("license_class")) or "open_academic_civic",
                    quarantine_reason=eff_q_reason,
                    extra_quarantine_keys=eff_extra_q,
                    enforce_license_gate=enforce_license_gate,
                    source_group=source_group,
                )
                other_tar_path = td_root / "other_rcv_members.tar"
                wy_cvr_df, ad_count, has_other_members = _extract_wy_dem_ballots_from_tar(
                    archive_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_trust=source_trust,
                    other_members_tar_path=other_tar_path,
                )
                appledouble_skipped += ad_count
                if appledouble_skipped > 0:
                    common_extra_meta["appledouble_members_skipped"] = appledouble_skipped

                xz_frames: list[pd.DataFrame] = []
                if not wy_cvr_df.empty:
                    xz_frames.append(wy_cvr_df)
                if has_other_members:
                    rcv_src_path = other_tar_path if other_tar_path.is_file() else archive_path
                    other_cvr_df = parse_rcv_tar_xz(
                        rcv_src_path,
                        source_r2_key=rk,
                        source_sha256=sha,
                        state_abbr=state_abbr,
                        county_or_jurisdiction=remap_county,
                        cycle=cycle,
                        source_trust=source_trust,
                        extra_quarantine_keys=eff_extra_q,
                    )
                    if not other_cvr_df.empty:
                        xz_frames.append(other_cvr_df)
                cvr_df = _reaggregate_cvr_frames(xz_frames)
                cvr_df = _apply_remap_to_cvr_df(cvr_df, remap_dir)
                if remap_dir is not None and not cvr_df.empty:
                    cvr_df = _reaggregate_cvr_frames([cvr_df])
                if cvr_df.empty:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "status": "skipped",
                        "reason": "empty_rcv",
                        "appledouble_members_skipped": appledouble_skipped,
                    }
                art = _emit_cvr_parquet(
                    cvr_df,
                    stage_dir=stage_dir,
                    slug=slug,
                    r2_key=rk,
                    sha256=sha,
                    source_group=source_group,
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                    bucket=bucket,
                    extra_meta_updates=common_extra_meta or None,
                )
                outputs.append(("cvr_canonical", art))

            elif kind in ("gpkg", "kml_gz"):
                gis_df = convert_gis_to_geojson_silver(
                    archive_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_group=source_group,
                    source_trust=source_trust,
                )
                if gis_df.empty:
                    return {"r2_key": rk, "kind": kind, "status": "skipped", "reason": "empty_gis"}
                art = _emit_gis_parquet(
                    gis_df,
                    stage_dir=stage_dir,
                    slug=slug,
                    r2_key=rk,
                    sha256=sha,
                    source_group=source_group,
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                    bucket=bucket,
                    extra_meta_updates=common_extra_meta or None,
                )
                outputs.append(("geojson", art))

            elif kind == "sqlite_gz":
                sres = unpack_sqlite_gz_to_frames(
                    archive_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_trust=source_trust,
                )
                pii_blocked_tables = list(sres["pii_blocked_tables"])
                for tname, tdf in sorted(sres["tables"].items()):
                    if tdf is None or tdf.empty:
                        continue
                    t_meta = dict(common_extra_meta)
                    t_meta["sqlite_table"] = tname
                    if pii_blocked_tables:
                        t_meta["pii_blocked_tables_count"] = len(pii_blocked_tables)
                    art = _emit_tabular_parquet(
                        tdf,
                        stage_dir=stage_dir,
                        slug=slug,
                        r2_key=rk,
                        sha256=sha,
                        source_group=source_group,
                        subtotals_dropped=0,
                        archive_kind="sqlite_gz",
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                        bucket=bucket,
                        suffix=_slug(tname, max_len=24),
                        extra_meta_updates=t_meta,
                    )
                    outputs.append(("tabular", art))
                if not outputs:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "status": "skipped",
                        "reason": "pii_col_gate" if pii_blocked_tables else "empty_sqlite",
                        "pii_blocked_count": len(pii_blocked_tables),
                    }

            elif kind == "el155_tar":
                eres = unpack_el155_tar_bundle(
                    archive_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    state_abbr=state_abbr,
                    county_or_jurisdiction=remap_county,
                    cycle=cycle,
                    source_trust=source_trust,
                )
                cvr_df = _apply_remap_to_cvr_df(eres["cvr_df"], remap_dir)
                if cvr_df.empty:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "status": "skipped",
                        "reason": eres.get("status_reason") or "empty_el155_tar",
                    }
                art = _emit_cvr_parquet(
                    cvr_df,
                    stage_dir=stage_dir,
                    slug=slug,
                    r2_key=rk,
                    sha256=sha,
                    source_group=source_group,
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                    bucket=bucket,
                    extra_meta_updates=common_extra_meta or None,
                )
                outputs.append(("cvr_canonical", art))

            elif kind == "clarity_tar":
                cres = unpack_clarity_tar_bundle(
                    archive_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    state_abbr=state_abbr,
                    source_trust=source_trust,
                )
                enr_df = cres["enr_df"]
                if enr_df.empty:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "status": "skipped",
                        "reason": "empty_clarity_tar",
                    }
                c_meta = dict(common_extra_meta)
                c_meta["elections_ingested"] = int(cres["elections_ingested"])
                art = _emit_enr_parquet(
                    enr_df,
                    stage_dir=stage_dir,
                    slug=slug,
                    r2_key=rk,
                    sha256=sha,
                    source_group=source_group,
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                    bucket=bucket,
                    extra_meta_updates=c_meta,
                )
                outputs.append(("enr", art))

            elif kind == "oe_tar":
                ores = unpack_openelections_tar_bundle(
                    archive_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_trust=source_trust,
                )
                oe_df = ores["tabular_df"]
                if oe_df.empty:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "status": "skipped",
                        "reason": (
                            "pii_col_gate" if ores["pii_blocked_members"] else "empty_oe_tar"
                        ),
                        "pii_blocked_count": len(ores["pii_blocked_members"]),
                    }
                art = _emit_tabular_parquet(
                    oe_df,
                    stage_dir=stage_dir,
                    slug=slug,
                    r2_key=rk,
                    sha256=sha,
                    source_group=source_group,
                    subtotals_dropped=0,
                    archive_kind="oe_tar",
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                    bucket=bucket,
                    extra_meta_updates=common_extra_meta or None,
                )
                outputs.append(("tabular", art))

            elif kind == "bz2":
                target_fam, df, dropped_n, skip_reason = unpack_bz2_tabular_or_cvr(
                    archive_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    state_abbr=state_abbr,
                    source_trust=source_trust,
                )
                subtotals_dropped += dropped_n
                if target_fam == "cvr_canonical" and not df.empty:
                    df = _apply_remap_to_cvr_df(df, remap_dir)
                    art = _emit_cvr_parquet(
                        df,
                        stage_dir=stage_dir,
                        slug=slug,
                        r2_key=rk,
                        sha256=sha,
                        source_group=source_group,
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                        bucket=bucket,
                        extra_meta_updates=common_extra_meta or None,
                    )
                    outputs.append(("cvr_canonical", art))
                elif target_fam == "tabular" and not df.empty:
                    df, bl_exploded, bl_pii_blocked = _maybe_explode_big_local_df(
                        df,
                        source_r2_key=rk,
                        source_sha256=sha,
                        source_group=source_group,
                        source_trust=source_trust,
                        license_class=_clean_str(row.get("license_class")),
                        enforce_license_gate=enforce_license_gate,
                    )
                    if bl_pii_blocked:
                        return {
                            "r2_key": rk,
                            "kind": kind,
                            "status": "skipped",
                            "reason": "pii_col_gate",
                            "pii_blocked_count": 1,
                        }
                    if df.empty:
                        return {
                            "r2_key": rk,
                            "kind": kind,
                            "status": "skipped",
                            "reason": "empty_bz2",
                        }
                    tab_meta = dict(common_extra_meta)
                    if bl_exploded:
                        tab_meta["big_local_exploded"] = True
                    art = _emit_tabular_parquet(
                        df,
                        stage_dir=stage_dir,
                        slug=slug,
                        r2_key=rk,
                        sha256=sha,
                        source_group=source_group,
                        subtotals_dropped=dropped_n,
                        archive_kind="bz2",
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                        bucket=bucket,
                        extra_meta_updates=tab_meta or None,
                    )
                    outputs.append(("tabular", art))
                else:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "status": "skipped",
                        "reason": sanitize_preview_text(skip_reason or "empty_bz2"),
                    }

            elif kind == "ky_tar":
                pdf_out = extract_pdf_bundle_archive(
                    archive_path,
                    source_r2_key=rk,
                    source_sha256=sha,
                    source_group=source_group,
                    source_trust=source_trust,
                    max_pages=max_pdf_pages,
                )
                pdf_results = pdf_out["results"]
                pdf_ocr_count = len(pdf_out["ocr_queue"])
                pdf_pii_blocked = len(pdf_out["pii_blocked"])
                if not pdf_results:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "status": "skipped",
                        "reason": "no_extractable_pdfs",
                    }

            elif kind in ("zip", "zip_gz") and _is_vra_sec203_zip(rk):
                vra_outs, vra_pii = _emit_vra_sec203_zip_duckdb(
                    archive_path,
                    stage_dir=stage_dir,
                    slug=slug,
                    r2_key=rk,
                    sha256=sha,
                    source_group=source_group,
                    client=client,
                    upload=upload,
                    keep_local=keep_local,
                    bucket=bucket,
                    extra_meta_updates=common_extra_meta or None,
                )
                outputs.extend(vra_outs)
                if not outputs:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "zip_class": "vra_sec203_zip",
                        "status": "skipped",
                        "reason": "pii_col_gate" if vra_pii else "empty_vra_sec203_zip",
                        "pii_blocked_count": len(vra_pii),
                    }

            elif kind in ("zip", "zip_gz"):
                appledouble_skipped += _count_appledouble_members_in_zip(archive_path)
                if appledouble_skipped > 0:
                    common_extra_meta["appledouble_members_skipped"] = appledouble_skipped

                info = inspect_and_classify_zip(archive_path, r2_key=rk)
                zip_class = str(info["kind"])
                if info["pii_member_hits"]:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "zip_class": zip_class,
                        "status": "skipped",
                        "reason": f"pii_zip_members:{','.join(info['pii_member_hits'][:3])}",
                        "appledouble_members_skipped": appledouble_skipped,
                    }

                if zip_class == "cvr_zip":
                    _, eff_extra_q = _effective_cvr_quarantine_args(
                        rk, row, extra_quarantine, remap_dir
                    )
                    sib_lookups, sib_ev_meta, sib_manifest_keys = _load_sibling_dominion_manifests(
                        rk,
                        client=client,
                        stage_dir=stage_dir,
                        eavs_data_dir=eavs_data_dir,
                        corpora_root=corpora_root,
                    )
                    cvr_df = parse_cvr_zip(
                        archive_path,
                        source_r2_key=rk,
                        source_sha256=sha,
                        state_abbr=state_abbr,
                        county_or_jurisdiction=remap_county,
                        cycle=cycle,
                        source_trust=source_trust,
                        extra_quarantine_keys=eff_extra_q,
                        external_dominion_lookups=sib_lookups,
                        external_election_meta=sib_ev_meta,
                    )
                    if not cvr_df.empty and "dominion_json_cvr" in set(
                        cvr_df["vendor_format"].astype(str)
                    ):
                        m_label, m_jur = _read_dominion_event_meta_from_zip(archive_path)
                        if not m_label and sib_ev_meta:
                            m_label = sib_ev_meta[0]
                        if not m_jur and sib_ev_meta:
                            m_jur = sib_ev_meta[1]
                        dom_mask = cvr_df["vendor_format"].astype(str) == "dominion_json_cvr"
                        if m_label:
                            cvr_df = cvr_df.copy()
                            cvr_df.loc[dom_mask, "election_label"] = m_label
                        if m_jur:
                            cvr_df = cvr_df.copy()
                            blank_jur = dom_mask & (
                                cvr_df["jurisdiction_name"]
                                .astype(str)
                                .str.strip()
                                .isin({"", state_abbr})
                            )
                            if blank_jur.any():
                                cvr_df.loc[blank_jur, "jurisdiction_name"] = m_jur
                    cvr_df = _apply_remap_to_cvr_df(cvr_df, remap_dir)
                    if cvr_df.empty:
                        return {
                            "r2_key": rk,
                            "kind": kind,
                            "zip_class": zip_class,
                            "status": "skipped",
                            "reason": "empty_cvr_zip",
                            "appledouble_members_skipped": appledouble_skipped,
                        }
                    em_updates: dict[str, Any] = dict(common_extra_meta)
                    if sib_manifest_keys:
                        em_updates["sibling_manifest_r2_keys"] = list(sib_manifest_keys)
                    art = _emit_cvr_parquet(
                        cvr_df,
                        stage_dir=stage_dir,
                        slug=slug,
                        r2_key=rk,
                        sha256=sha,
                        source_group=source_group,
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                        bucket=bucket,
                        extra_meta_updates=em_updates or None,
                    )
                    outputs.append(("cvr_canonical", art))

                elif zip_class == "shapefile_zip":
                    gis_df = convert_gis_to_geojson_silver(
                        archive_path,
                        source_r2_key=rk,
                        source_sha256=sha,
                        source_group=source_group,
                        source_trust=source_trust,
                    )
                    if gis_df.empty:
                        return {
                            "r2_key": rk,
                            "kind": kind,
                            "zip_class": zip_class,
                            "status": "skipped",
                            "reason": "empty_shapefile_zip",
                            "appledouble_members_skipped": appledouble_skipped,
                        }
                    art = _emit_gis_parquet(
                        gis_df,
                        stage_dir=stage_dir,
                        slug=slug,
                        r2_key=rk,
                        sha256=sha,
                        source_group=source_group,
                        client=client,
                        upload=upload,
                        keep_local=keep_local,
                        bucket=bucket,
                        extra_meta_updates=common_extra_meta or None,
                    )
                    outputs.append(("geojson", art))

                elif zip_class == "census_cd_pl_zip":
                    seg_results, stream_res = emit_census_cd_pl_zip_parquets(
                        archive_path,
                        out_dir=stage_dir / "silver" / "v1" / "tabular",
                        file_prefix=f"arch_tab_{slug}",
                        silver_dir_prefix="silver/v1/tabular",
                        source_r2_key=rk,
                        source_sha256=sha,
                        source_urls=[f"r2://{bucket}/{rk}"],
                        raw_sha256={rk: sha} if sha else None,
                        visibility="public",
                        entity_grain="voter_aggregate",
                        adapter_id="census_cd_pl_zip",
                        parser_version=adapter_parser_version("census_cd_pl_zip"),
                        extra_meta_base={
                            "family": "tabular",
                            "archive_kind": "census_cd_pl_zip",
                            "source_group": source_group,
                            "source_file_count": 1,
                            **common_extra_meta,
                        },
                    )
                    for pq_p, rec_p, silver_key, _item in seg_results:
                        art_seg = _upload_silver_pair(
                            client,
                            pq_p,
                            rec_p,
                            silver_key,
                            upload=upload,
                            keep_local=keep_local,
                        )
                        outputs.append(("tabular", art_seg))
                    if not outputs:
                        return {
                            "r2_key": rk,
                            "kind": kind,
                            "zip_class": zip_class,
                            "status": "skipped",
                            "reason": "empty_census_cd_pl_zip",
                            "skipped_members": int(stream_res.get("archive_members_skipped") or 0),
                            "appledouble_members_skipped": appledouble_skipped,
                        }

                elif zip_class == "tabular_zip":
                    res = unpack_tabular_zip(
                        archive_path,
                        source_r2_key=rk,
                        source_sha256=sha,
                        state_abbr=state_abbr,
                        source_trust=source_trust,
                        members=None,
                        is_census_geo=False,
                    )
                    subtotals_dropped += int(res["subtotals_dropped"])
                    pii_blocked_members = list(res["pii_blocked_members"])
                    tab_df: pd.DataFrame = res["tabular_df"]
                    cvr_df = _apply_remap_to_cvr_df(res["cvr_df"], remap_dir)

                    if not cvr_df.empty:
                        art_cvr = _emit_cvr_parquet(
                            cvr_df,
                            stage_dir=stage_dir,
                            slug=slug,
                            r2_key=rk,
                            sha256=sha,
                            source_group=source_group,
                            client=client,
                            upload=upload,
                            keep_local=keep_local,
                            bucket=bucket,
                            extra_meta_updates=common_extra_meta or None,
                        )
                        outputs.append(("cvr_canonical", art_cvr))
                    if not tab_df.empty:
                        tab_df, bl_exploded, bl_pii_blocked = _maybe_explode_big_local_df(
                            tab_df,
                            source_r2_key=rk,
                            source_sha256=sha,
                            source_group=source_group,
                            source_trust=source_trust,
                            license_class=_clean_str(row.get("license_class")),
                            enforce_license_gate=enforce_license_gate,
                        )
                        if bl_pii_blocked:
                            pii_blocked_members.append(f"{rk}::big_local_exploded")
                        elif not tab_df.empty:
                            tab_meta = dict(common_extra_meta)
                            if bl_exploded:
                                tab_meta["big_local_exploded"] = True
                            art_tab = _emit_tabular_parquet(
                                tab_df,
                                stage_dir=stage_dir,
                                slug=slug,
                                r2_key=rk,
                                sha256=sha,
                                source_group=source_group,
                                subtotals_dropped=int(res["subtotals_dropped"]),
                                archive_kind=zip_class,
                                client=client,
                                upload=upload,
                                keep_local=keep_local,
                                bucket=bucket,
                                extra_meta_updates=tab_meta or None,
                            )
                            outputs.append(("tabular", art_tab))
                    if not outputs:
                        skip_r = "pii_col_gate" if pii_blocked_members else f"empty_{zip_class}"
                        return {
                            "r2_key": rk,
                            "kind": kind,
                            "zip_class": zip_class,
                            "status": "skipped",
                            "reason": skip_r,
                            "pii_blocked_count": len(pii_blocked_members),
                            "appledouble_members_skipped": appledouble_skipped,
                        }

                elif zip_class == "json_zip":
                    ev_enr_df = _try_parse_enhancedvoting_zip_enr(
                        archive_path,
                        source_r2_key=rk,
                        source_sha256=sha,
                        source_trust=source_trust,
                    )
                    if ev_enr_df is not None and not ev_enr_df.empty:
                        art_e = _emit_enr_parquet(
                            ev_enr_df,
                            stage_dir=stage_dir,
                            slug=slug,
                            r2_key=rk,
                            sha256=sha,
                            source_group=source_group,
                            client=client,
                            upload=upload,
                            keep_local=keep_local,
                            bucket=bucket,
                            extra_meta_updates=common_extra_meta or None,
                        )
                        outputs.append(("enr", art_e))
                    else:
                        jres = unpack_json_zip(
                            archive_path,
                            source_r2_key=rk,
                            source_sha256=sha,
                        )
                        pii_blocked_members = list(jres["pii_blocked_members"])
                        gdf: pd.DataFrame = jres["geojson_df"]
                        tdf: pd.DataFrame = jres["tabular_df"]
                        part_tables: dict[str, pd.DataFrame] = dict(
                            jres.get("partitioned_tables") or {}
                        )
                        if not gdf.empty:
                            art_g = _emit_gis_parquet(
                                gdf,
                                stage_dir=stage_dir,
                                slug=slug,
                                r2_key=rk,
                                sha256=sha,
                                source_group=source_group,
                                client=client,
                                upload=upload,
                                keep_local=keep_local,
                                bucket=bucket,
                                extra_meta_updates=common_extra_meta or None,
                            )
                            outputs.append(("geojson", art_g))
                        emitted_part = False
                        for part_name, part_df in sorted(part_tables.items()):
                            if part_df is None or part_df.empty:
                                continue
                            part_df, bl_exploded, bl_pii_blocked = _maybe_explode_big_local_df(
                                part_df,
                                source_r2_key=rk,
                                source_sha256=sha,
                                source_group=source_group,
                                source_trust=source_trust,
                                license_class=_clean_str(row.get("license_class")),
                                enforce_license_gate=enforce_license_gate,
                            )
                            if bl_pii_blocked:
                                pii_blocked_members.append(f"{rk}::{part_name}")
                                continue
                            if part_df.empty:
                                continue
                            part_meta = dict(common_extra_meta)
                            if bl_exploded:
                                part_meta["big_local_exploded"] = True
                            art_p = _emit_tabular_parquet(
                                part_df,
                                stage_dir=stage_dir,
                                slug=slug,
                                r2_key=rk,
                                sha256=sha,
                                source_group=source_group,
                                subtotals_dropped=0,
                                archive_kind="json_zip",
                                client=client,
                                upload=upload,
                                keep_local=keep_local,
                                bucket=bucket,
                                suffix=str(part_name),
                                extra_meta_updates=part_meta or None,
                            )
                            outputs.append(("tabular", art_p))
                            emitted_part = True
                        if not emitted_part and not pii_blocked_members and not tdf.empty:
                            tdf, bl_exploded, bl_pii_blocked = _maybe_explode_big_local_df(
                                tdf,
                                source_r2_key=rk,
                                source_sha256=sha,
                                source_group=source_group,
                                source_trust=source_trust,
                                license_class=_clean_str(row.get("license_class")),
                                enforce_license_gate=enforce_license_gate,
                            )
                            if bl_pii_blocked:
                                pii_blocked_members.append(f"{rk}::big_local_exploded")
                            elif not tdf.empty:
                                tdf_meta = dict(common_extra_meta)
                                if bl_exploded:
                                    tdf_meta["big_local_exploded"] = True
                                art_t = _emit_tabular_parquet(
                                    tdf,
                                    stage_dir=stage_dir,
                                    slug=slug,
                                    r2_key=rk,
                                    sha256=sha,
                                    source_group=source_group,
                                    subtotals_dropped=0,
                                    archive_kind="json_zip",
                                    client=client,
                                    upload=upload,
                                    keep_local=keep_local,
                                    bucket=bucket,
                                    extra_meta_updates=tdf_meta or None,
                                )
                                outputs.append(("tabular", art_t))
                    if not outputs:
                        return {
                            "r2_key": rk,
                            "kind": kind,
                            "zip_class": zip_class,
                            "status": "skipped",
                            "reason": "pii_col_gate" if pii_blocked_members else "empty_json_zip",
                            "pii_blocked_count": len(pii_blocked_members),
                            "appledouble_members_skipped": appledouble_skipped,
                        }

                elif zip_class == "pdf_bundle_zip":
                    pdf_out = extract_pdf_bundle_archive(
                        archive_path,
                        source_r2_key=rk,
                        source_sha256=sha,
                        source_group=source_group,
                        source_trust=source_trust,
                        max_pages=max_pdf_pages,
                    )
                    pdf_results = pdf_out["results"]
                    pdf_ocr_count = len(pdf_out["ocr_queue"])
                    pdf_pii_blocked = len(pdf_out["pii_blocked"])
                    if not pdf_results:
                        return {
                            "r2_key": rk,
                            "kind": kind,
                            "zip_class": zip_class,
                            "status": "skipped",
                            "reason": "pdf_pii_or_empty",
                            "pii_blocked_count": pdf_pii_blocked,
                            "appledouble_members_skipped": appledouble_skipped,
                        }
                else:
                    return {
                        "r2_key": rk,
                        "kind": kind,
                        "zip_class": zip_class,
                        "status": "skipped",
                        "reason": "other_unparsed_zip",
                        "appledouble_members_skipped": appledouble_skipped,
                    }
        except Exception as exc:
            return {
                "r2_key": rk,
                "kind": kind,
                "zip_class": zip_class,
                "status": "skipped",
                "reason": f"parse_err:{sanitize_preview_text(str(exc))[:120]}",
                "appledouble_members_skipped": appledouble_skipped,
            }

    return {
        "r2_key": rk,
        "sha256": sha,
        "kind": kind,
        "zip_class": zip_class,
        "status": "ok",
        "outputs": outputs,
        "pdf_results": pdf_results,
        "pdf_ocr_count": pdf_ocr_count,
        "pdf_pii_blocked": pdf_pii_blocked,
        "subtotals_dropped": subtotals_dropped,
        "appledouble_members_skipped": appledouble_skipped,
        "pii_blocked_count": len(pii_blocked_members) + pdf_pii_blocked,
    }


def _write_merged_pdf_outputs(
    pdf_results: Sequence[PdfExtractionResult],
    pdf_source_shas: dict[str, str],
    *,
    stage_dir: Path,
    resume: bool,
    client: R2Client | None,
    upload: bool,
    keep_local: bool,
    bucket: str,
) -> list[dict[str, Any]]:
    """Merge new PDF results with any resumed ``arch_pdf_*`` Parquets and write atomically."""
    out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    sum_pq = out_dir / "arch_pdf_summary.parquet"
    tbl_pq = out_dir / "arch_pdf_tables.parquet"

    df_sum, df_rows = pdf_results_to_frames(pdf_results)

    if resume and sum_pq.is_file() and receipt_path_for(sum_pq).is_file():
        try:
            prev_rec = json.loads(receipt_path_for(sum_pq).read_text(encoding="utf-8"))
            prev_shas = prev_rec.get("raw_sha256")
            if isinstance(prev_shas, dict):
                merged_shas = dict(prev_shas)
                merged_shas.update(pdf_source_shas)
                pdf_source_shas = merged_shas
        except Exception:
            pass
        prev_sum = pd.read_parquet(sum_pq)
        if not df_sum.empty:
            df_sum = (
                pd.concat([prev_sum, df_sum], ignore_index=True)
                .drop_duplicates(subset=["source_r2_key"], keep="last")
                .reset_index(drop=True)
            )
        else:
            df_sum = prev_sum

    if resume and tbl_pq.is_file() and receipt_path_for(tbl_pq).is_file():
        prev_rows = pd.read_parquet(tbl_pq)
        if not df_rows.empty:
            df_rows = (
                pd.concat([prev_rows, df_rows], ignore_index=True)
                .drop_duplicates(subset=["source_r2_key", "page_num", "row_index"], keep="last")
                .reset_index(drop=True)
            )
        else:
            df_rows = prev_rows

    artifacts: list[dict[str, Any]] = []
    if not pdf_results and resume:
        if sum_pq.is_file() and receipt_path_for(sum_pq).is_file():
            artifacts.append(
                _existing_artifact_info(sum_pq, "silver/v1/pdf_reports/arch_pdf_summary.parquet")
            )
        if tbl_pq.is_file() and receipt_path_for(tbl_pq).is_file():
            artifacts.append(
                _existing_artifact_info(tbl_pq, "silver/v1/pdf_reports/arch_pdf_tables.parquet")
            )
        return artifacts

    out_dir.mkdir(parents=True, exist_ok=True)
    src_urls = [f"r2://{bucket}/{k}" for k in sorted(pdf_source_shas)]

    if not df_sum.empty:
        pq_path, rec_path = write_silver_parquet(
            df_sum,
            sum_pq,
            expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
            arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
            source_urls=src_urls or [f"r2://{bucket}/manifests/schema_catalog.parquet"],
            entity_grain="voter_aggregate",
            raw_sha256=pdf_source_shas or None,
            visibility="public",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key="silver/v1/pdf_reports/arch_pdf_summary.parquet",
            conservation={"raw_rows": len(df_sum), "silver_rows": len(df_sum), "bad_rows": 0},
            extra_meta={
                "archive_bundle_pdfs": len(df_sum),
                "ocr_queue_count": int(df_sum["needs_ocr"].sum()),
            },
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_path,
                rec_path,
                "silver/v1/pdf_reports/arch_pdf_summary.parquet",
                upload=upload,
                keep_local=keep_local,
            )
        )

    if not df_rows.empty:
        pq_path, rec_path = write_silver_parquet(
            df_rows,
            tbl_pq,
            expected_columns=PDF_TABLE_ROWS_COLUMNS,
            arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
            source_urls=src_urls or [f"r2://{bucket}/manifests/schema_catalog.parquet"],
            entity_grain="voter_aggregate",
            raw_sha256=pdf_source_shas or None,
            visibility="public",
            parser_version=adapter_parser_version("pdf_report"),
            adapter_id="pdf_report",
            silver_r2_key="silver/v1/pdf_reports/arch_pdf_tables.parquet",
            conservation={"raw_rows": len(df_rows), "silver_rows": len(df_rows), "bad_rows": 0},
            extra_meta={"table_rows_extracted": len(df_rows)},
        )
        artifacts.append(
            _upload_silver_pair(
                client,
                pq_path,
                rec_path,
                "silver/v1/pdf_reports/arch_pdf_tables.parquet",
                upload=upload,
                keep_local=keep_local,
            )
        )
    return artifacts


def run_archive_normalization(
    records: Sequence[dict[str, Any]],
    *,
    client: R2Client | None,
    stage_dir: Path,
    kinds: Sequence[str] = ALL_ARCHIVE_KINDS,
    limit: int = 0,
    max_file_mib: int = 350,
    workers: int = 2,
    upload: bool = False,
    keep_local: bool = True,
    resume: bool = False,
    extra_quarantine: dict[str, str] | None = None,
    eavs_data_dir: Path | None = None,
    corpora_root: Path | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
    max_pdf_pages: int = 80,
    min_free_gib: float = MIN_ARCHIVE_FREE_DISK_GIB,
    only_stale: bool = False,
    enforce_license_gate: bool = True,
) -> dict[str, Any]:
    """Run streaming Wave 4A archive normalization across selected catalog records."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(stage_dir, min_free_gib=min_free_gib)

    selected = select_archive_rows(records, kinds=kinds, limit=limit)
    resumed_pdf_keys = _load_resumed_pdf_keys(stage_dir) if resume else set()
    max_bytes = int(max_file_mib) * 1024 * 1024
    eq = dict(extra_quarantine or {})

    artifacts_by_family: dict[str, list[dict[str, Any]]] = {
        "cvr_canonical": [],
        "enr": [],
        "geojson": [],
        "tabular": [],
        "pdf_reports": [],
    }
    all_pdf_results: list[PdfExtractionResult] = []
    pdf_source_shas: dict[str, str] = {}
    skipped: list[dict[str, Any]] = []
    kind_counts: Counter[str] = Counter()
    zip_class_counts: Counter[str] = Counter()
    processed_count = 0
    resumed_count = 0
    total_subtotals = 0
    total_appledouble_skipped = 0
    total_pii_blocked = 0
    total_pdf_ocr = 0

    def _exec(item: tuple[str, dict[str, Any]]) -> dict[str, Any]:
        kind, row = item
        return _process_one_archive(
            kind,
            row,
            client=client,
            stage_dir=stage_dir,
            max_bytes=max_bytes,
            upload=upload,
            keep_local=keep_local,
            resume=resume,
            resumed_pdf_keys=resumed_pdf_keys,
            extra_quarantine=eq,
            eavs_data_dir=eavs_data_dir,
            corpora_root=corpora_root,
            bucket=bucket,
            max_pdf_pages=max_pdf_pages,
            min_free_gib=min_free_gib,
            only_stale=only_stale,
            enforce_license_gate=enforce_license_gate,
        )

    done = 0
    total = len(selected)

    def _consume(res: dict[str, Any]) -> None:
        nonlocal done, processed_count, resumed_count, total_subtotals, total_pii_blocked
        nonlocal total_pdf_ocr, total_appledouble_skipped
        done += 1
        kind_counts[str(res.get("kind") or "unknown")] += 1
        if res.get("zip_class"):
            zip_class_counts[str(res["zip_class"])] += 1
        total_pii_blocked += int(res.get("pii_blocked_count") or 0)
        total_subtotals += int(res.get("subtotals_dropped") or 0)
        total_appledouble_skipped += int(res.get("appledouble_members_skipped") or 0)
        total_pdf_ocr += int(res.get("pdf_ocr_count") or 0)

        status = str(res.get("status") or "")
        if status == "ok":
            processed_count += 1
            for fam, art in res.get("outputs") or ():
                artifacts_by_family.setdefault(fam, []).append(art)
            pdfs = res.get("pdf_results") or []
            if pdfs:
                all_pdf_results.extend(pdfs)
                rk = str(res.get("r2_key") or "")
                sha = str(res.get("sha256") or "")
                if rk and sha:
                    pdf_source_shas[rk] = sha
        elif status == "resumed":
            resumed_count += 1
            for fam, art in res.get("outputs") or ():
                artifacts_by_family.setdefault(fam, []).append(art)
        else:
            skipped.append(
                {
                    "r2_key": str(res.get("r2_key") or ""),
                    "kind": str(res.get("kind") or ""),
                    "zip_class": str(res.get("zip_class") or ""),
                    "reason": sanitize_preview_text(str(res.get("reason") or "skipped")),
                }
            )

        if done == 1 or done % 10 == 0 or done == total:
            print(
                f"[silver:archives] {done}/{total} "
                f"cvr={len(artifacts_by_family['cvr_canonical'])} "
                f"enr={len(artifacts_by_family['enr'])} "
                f"gis={len(artifacts_by_family['geojson'])} "
                f"tab={len(artifacts_by_family['tabular'])} "
                f"pdfs={len(all_pdf_results)} "
                f"skip={len(skipped)} resume={resumed_count}",
                flush=True,
            )

    max_w = max(1, min(int(workers), max(1, total)))
    if max_w <= 1 or total <= 1:
        for item in selected:
            _consume(_exec(item))
    else:
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_exec, item) for item in selected]
            for fut in as_completed(futs):
                _consume(fut.result())

    pdf_artifacts = _write_merged_pdf_outputs(
        all_pdf_results,
        pdf_source_shas,
        stage_dir=stage_dir,
        resume=resume,
        client=client,
        upload=upload,
        keep_local=keep_local,
        bucket=bucket,
    )
    artifacts_by_family["pdf_reports"].extend(pdf_artifacts)

    all_artifacts = [art for arts in artifacts_by_family.values() for art in arts]
    catalog: dict[str, Any] = {
        "schema_version": "eavs_silver_archives_catalog.v1",
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "kinds_requested": list(kinds),
        "summary": {
            "candidates_selected": total,
            "archives_processed": processed_count,
            "archives_resumed": resumed_count,
            "archives_skipped": len(skipped),
            "total_silver_parquets": len(all_artifacts),
            "total_silver_rows": sum(int(a["row_count"]) for a in all_artifacts),
            "total_silver_bytes": sum(int(a["parquet_bytes"]) for a in all_artifacts),
            "subtotals_dropped": total_subtotals,
            "appledouble_members_skipped": total_appledouble_skipped,
            "pii_blocked_members": total_pii_blocked,
            "pdf_documents_extracted": len(all_pdf_results),
            "pdf_ocr_queue_count": total_pdf_ocr,
            "uploaded_to_r2": bool(upload),
        },
        "kind_counts": dict(sorted(kind_counts.items())),
        "zip_class_counts": dict(sorted(zip_class_counts.items())),
        "skipped_reasons": dict(Counter(str(s["reason"]).split(":", 1)[0] for s in skipped)),
        "skipped_sample": skipped[:50],
        "families": {
            fam: {
                "parquet_count": len(arts),
                "row_count": sum(int(a["row_count"]) for a in arts),
                "parquet_bytes": sum(int(a["parquet_bytes"]) for a in arts),
                "artifacts": sorted(arts, key=lambda a: str(a["silver_r2_key"])),
            }
            for fam, arts in sorted(artifacts_by_family.items())
            if arts
        },
    }
    assert_no_private_leaks(catalog, label="silver_archives_catalog.v1.json")
    return catalog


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
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--keep-local", action="store_true")
    p.add_argument("--upload", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument(
        "--kinds",
        default=",".join(ALL_ARCHIVE_KINDS),
        help=f"Comma-separated subset of {','.join(ALL_ARCHIVE_KINDS)}.",
    )
    p.add_argument("--min-free-gib", type=float, default=MIN_ARCHIVE_FREE_DISK_GIB)
    p.add_argument("--max-pdf-pages", type=int, default=80)
    p.add_argument(
        "--allow-license-restricted-zero-pii",
        action="store_true",
        help=(
            "Allow zero-PII restricted-license archives into public Ring-0 "
            "(hard path/PII checks still fail closed)."
        ),
    )
    add_selective_replay_args(p)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    kinds = [k.strip().lower() for k in args.kinds.split(",") if k.strip()]
    invalid = [k for k in kinds if k not in ALL_ARCHIVE_KINDS]
    if invalid:
        raise ValueError(f"Invalid --kinds {invalid}; valid={ALL_ARCHIVE_KINDS}")

    allowed_r2_keys = load_r2_keys_file(args.r2_keys_file)
    allowed_clusters = parse_clusters_arg(args.clusters)

    cat_df = pd.read_parquet(args.schema_catalog)
    all_records = cat_df.to_dict(orient="records")
    if allowed_r2_keys is not None:
        slug_groups: dict[str, list[str]] = {}
        part_groups: dict[str, list[str]] = {}
        for r in all_records:
            rk_c = str(r.get("r2_key") or "")
            if not rk_c:
                continue
            slug_c = archive_output_slug(rk_c, str(r.get("source_group") or "archives"))
            slug_groups.setdefault(slug_c, []).append(rk_c)
            base_c = strip_part_suffix(rk_c)
            if base_c != rk_c:
                part_groups.setdefault(base_c, []).append(rk_c)
        assert_r2_keys_group_closure(
            allowed_r2_keys,
            part_groups=part_groups,
            cluster_groups=slug_groups,
        )
    records = list(all_records)
    if allowed_r2_keys is not None or allowed_clusters:
        records = [
            r
            for r in records
            if matches_selective_filters(
                r2_keys=str(r.get("r2_key") or ""),
                source_group=str(r.get("source_group") or ""),
                header_sig=str(r.get("header_sig") or ""),
                slug=archive_output_slug(
                    str(r.get("r2_key") or ""),
                    str(r.get("source_group") or "archives"),
                ),
                allowed_r2_keys=allowed_r2_keys,
                allowed_clusters=allowed_clusters,
            )
        ]
    extra_quarantine = load_extra_quarantine_keys(args.audit_json)

    client: R2Client | None = None
    try:
        token = load_r2_token(env_file=args.env_file)
        client = R2Client(
            account_id=args.account_id,
            bucket=args.bucket,
            token=token,
            max_rps=float(args.max_rps),
        )
    except RuntimeError:
        if args.upload:
            raise

    catalog = run_archive_normalization(
        records,
        client=client,
        stage_dir=args.stage_dir,
        kinds=kinds,
        limit=int(args.limit),
        max_file_mib=int(args.max_file_mib),
        workers=int(args.workers),
        upload=bool(args.upload),
        keep_local=bool(args.keep_local or not args.upload),
        resume=bool(args.resume),
        extra_quarantine=extra_quarantine,
        eavs_data_dir=args.eavs_data_dir,
        corpora_root=args.corpora_root,
        bucket=args.bucket,
        max_pdf_pages=int(args.max_pdf_pages),
        min_free_gib=float(args.min_free_gib),
        only_stale=bool(args.only_stale),
        enforce_license_gate=not bool(args.allow_license_restricted_zero_pii),
    )

    out_cat = args.out_catalog or (args.stage_dir / "silver_archives_catalog.v1.json")
    out_cat.parent.mkdir(parents=True, exist_ok=True)
    out_cat.write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(catalog["summary"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
