#!/usr/bin/env python3
"""Deterministic raw-object disposition taxonomy, extended prefix routing, and R2 dedup planner.

Pure-stdlib + local intake policy/oracle rules (read-only R2 CLI entrypoint; zero R2 writes).
Encodes permanent rind skips, Ring-1 enclave boundaries, misfiled NJ/MD quarantines, the
Cumberland NJ 2024 fail-closed PII guard, recoverable ``.tar.gz`` CVR targets, extended
``raw/*`` prefix mapping, and exact ``(etag, bytes)`` duplicate-group classification.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Literal

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    DEFAULT_USER_AGENT,
    R2Client,
    R2ObjectInfo,
    assert_no_private_leaks,
    is_control_plane_key,
    is_silver_key,
    load_r2_token,
)
from r2_silver_intake.cli._raw_pii_markers import (
    CUMBERLAND_NJ_2024_CVR_KEY,
    detect_enclave_pii_marker,
    scan_raw_pii_markers,
)
from r2_silver_intake.cli._source_keys import (
    RING1_PERMANENT_RAW_PREFIXES,
    InvalidSourceKey,
    canonical_source_key,
    extract_embedded_bucket_uris,
    fold_security_text,
    inspect_non_bucket_url,
    matches_ring1_prefix,
    text_contains_silver_private,
)
from r2_silver_intake.cli.raw_collision_guard import classify_duplicate_group
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.gold_bridge_trust import infer_source_trust
from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_MIRROR_INNER_DUPLICATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    strip_part_suffix,
)
from r2_silver_intake.intake.path_safety import run_checked_cli
from r2_silver_intake.intake.pii_policy import (
    PRIVATE_RESTRICTED_LICENSE,
    classify_pii_columns,
    has_individual_pii,
    is_path_hard_blocked,
)

DEDUP_PLAN_SCHEMA_VERSION = "eavs_r2_dedup_dryrun_plan.v1"

RawDispositionKind = Literal[
    "permanent_rind_skip",
    "ring1_enclave_permanent",
    "quarantine_misfiled",
    "quarantine_unreviewed",
    "pii_fail_closed_verified",
    "recoverable_tar_cvr",
    "standard_raw",
]

# Extended live raw/* prefixes beyond original core-and-tier-a / tier-bc-harvests / fetched-tier-bc.
# Tuple fields: (prefix, category, source_group, default_license_class)
EXTENDED_RAW_PREFIX_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("raw/dad_data_mirrors/", "raw_dad_data_mirror", "dad_data_mirrors", "open_academic_civic"),
    (
        "raw/legiscan-gaits-pro-2007-2027/",
        "raw_legiscan_gaits",
        "legiscan-gaits-pro-2007-2027",
        PRIVATE_RESTRICTED_LICENSE,
    ),
    (
        "raw/census-cd-zcta-crosswalks-2026/",
        "raw_census_crosswalks",
        "census-cd-zcta-crosswalks-2026",
        "public_domain_federal",
    ),
    (
        "raw/congress-legislators-term-dates-2026-10-05/",
        "raw_congress_legislators",
        "congress-legislators-term-dates-2026-10-05",
        "public_domain_federal",
    ),
    (
        "raw/eavs_marts_and_odcs_2026/",
        "raw_eavs_marts_odcs",
        "eavs_marts_and_odcs_2026",
        "open_academic_civic",
    ),
)

# Exact 3 Maryland-named Cumberland CVR files misfiled under votedatabase_cvr_mirror/nj/.
MISFILED_NJ_MD_CUMBERLAND_KEYS: frozenset[str] = frozenset(
    {
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
        "pre2024__cumberland__CumberlandMDCVRHouse.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
        "pre2024__cumberland__CumberlandMDCVRPresident.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
        "pre2024__cumberland__CumberlandMDCVRSenator.csv.gz",
    }
)

_MISFILED_NJ_MD_CUMBERLAND_LOWER: frozenset[str] = frozenset(
    k.lower() for k in MISFILED_NJ_MD_CUMBERLAND_KEYS
)

RECOVERABLE_TAR_CVR_KEYS: frozenset[str] = frozenset(
    {
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/montgomery__2015_2022_csvs.tar.gz",
    }
)
_RECOVERABLE_TAR_CVR_LOWER: frozenset[str] = frozenset(k.lower() for k in RECOVERABLE_TAR_CVR_KEYS)
_KNOWN_MISLABELED_MIRROR_LOWER: dict[str, tuple[str, str, str]] = {
    k.lower(): v for k, v in KNOWN_MISLABELED_MIRROR_KEYS.items()
}

_TARRANT_BALLOTS_RE = re.compile(
    r"(?:^|/)(?:raw/)?(?:fetched-tier-bc/)?tier9_tarrant_2024g_ballots/"
    r"ballots_[^/]+\.zip(?:\.part\d+|\.parts\.json)?$",
    re.IGNORECASE,
)
_OPENSTATES_PGDUMP_RE = re.compile(
    r"(?:^|/)(?:raw/)?(?:fetched-tier-bc/)?openstates_pgdump(?:/|$)",
    re.IGNORECASE,
)
_DAS_PPMF_RE = re.compile(r"(?:^|/)[^/]*ppmf20_[^/]*_per", re.IGNORECASE)

_TRUST_SORT_RANK: dict[str, int] = {
    "official_or_primary": 0,
    "civic_or_academic_reference": 1,
    "unverified_third_party_mirror": 2,
}


@dataclass(frozen=True)
class RawDisposition:
    """Explicit deterministic disposition for one raw R2 object."""

    r2_key: str
    disposition: RawDispositionKind
    reason: str
    allow_public_silver: bool
    evidence: str = ""
    canonical_projection_cols: tuple[str, ...] = ()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def derive_extended_category_and_source_group(
    r2_key: str,
    existing_entry: Mapping[str, Any] | None = None,
) -> tuple[str, str] | None:
    """Classify newly added live ``raw/*`` prefixes beyond legacy core/tier-bc roots."""
    norm = normalize_r2_key_path(r2_key)
    for prefix, category, default_group, _ in EXTENDED_RAW_PREFIX_SPECS:
        if norm.startswith(prefix):
            if existing_entry and existing_entry.get("source_group"):
                return category, str(existing_entry["source_group"])
            return category, default_group
    return None


def classify_extended_raw_license(r2_key: str) -> str | None:
    """Return authoritative license_class for extended ``raw/*`` prefixes, or None."""
    norm = normalize_r2_key_path(r2_key)
    for prefix, _, _, license_class in EXTENDED_RAW_PREFIX_SPECS:
        if norm.startswith(prefix):
            return license_class
    return None


def _classify_non_bucket_url_disposition(
    r2_key: str,
    *,
    pii_markers: Iterable[str],
    entry_metadata: Mapping[str, Any] | None,
    report_metadata: Mapping[str, Any] | None,
) -> RawDisposition | None:
    """Classify non-bucket URLs (including %-encoded schemes) before key canonicalization."""
    url_info = inspect_non_bucket_url(r2_key)
    if url_info is None:
        return None
    texts = [
        url_info.decoded_url,
        url_info.host_and_path,
        url_info.canonical_path,
        url_info.fragment,
        *url_info.nested_texts,
        *(item for pair in url_info.query_items for item in pair),
    ]
    if any(text_contains_silver_private(t) for t in texts if t):
        return RawDisposition(
            url_info.decoded_url, "ring1_enclave_permanent", "silver_private_provenance", False
        )
    if any(
        isinstance(entry, Mapping)
        and str(entry.get("disposition") or "").strip() == "ring1_enclave_permanent"
        for entry in (entry_metadata, report_metadata)
    ):
        return RawDisposition(
            url_info.decoded_url,
            "ring1_enclave_permanent",
            "ring1_enclave_locked_prior_disposition",
            False,
            "Fail-closed latch preserving prior ring1_enclave_permanent disposition.",
        )
    for text in texts:
        if not text:
            continue
        if pref := matches_ring1_prefix(text):
            return RawDisposition(
                url_info.decoded_url,
                "ring1_enclave_permanent",
                f"ring1_enclave_prefix:{pref.rstrip('/')}",
                False,
                "Verified Ring-1 individual voter/absentee/roster PII prefix.",
            )
        hard_block = is_path_hard_blocked(fold_security_text(text))
        if hard_block is not None:
            return RawDisposition(
                url_info.decoded_url,
                "ring1_enclave_permanent",
                hard_block,
                False,
                "Blocked by pii_policy.is_path_hard_blocked fail-closed gate.",
            )
    for probe in dict.fromkeys((url_info.decoded_url, fold_security_text(url_info.decoded_url))):
        signals = scan_raw_pii_markers(
            probe, entry_metadata, report_metadata, pii_markers=pii_markers
        )
        if signals.enclave_marker is not None:
            return RawDisposition(
                url_info.decoded_url,
                "ring1_enclave_permanent",
                f"pii_marker_enclave_guard:{signals.enclave_marker}",
                False,
            )
        if signals.unreviewed:
            return RawDisposition(
                url_info.decoded_url, "quarantine_unreviewed", "unchecked_binary", False
            )
    if url_info.scheme == "file" or not url_info.hostname or url_info.has_invalid_nested_url:
        return RawDisposition(
            url_info.decoded_url, "quarantine_unreviewed", "invalid_or_file_url", False
        )
    for cand in url_info.catalog_candidates:
        cand_disp = classify_raw_object_disposition(
            cand,
            pii_markers=pii_markers,
            entry_metadata=entry_metadata,
            report_metadata=report_metadata,
        )
        if not cand_disp.allow_public_silver:
            return cand_disp
    return RawDisposition(url_info.decoded_url, "standard_raw", "standard_raw_archive_object", True)


def classify_raw_object_disposition(
    r2_key: str,
    *,
    pii_markers: Iterable[str] = (),
    entry_metadata: Mapping[str, Any] | None = None,
    report_metadata: Mapping[str, Any] | None = None,
    allow_hard_blocked_path: bool = False,
) -> RawDisposition:
    """Classify the key using evidence from both the manifest and the fetch report."""
    try:
        url_disp = _classify_non_bucket_url_disposition(
            r2_key,
            pii_markers=pii_markers,
            entry_metadata=entry_metadata,
            report_metadata=report_metadata,
        )
        if url_disp is not None:
            return url_disp
        norm = canonical_source_key(r2_key)
        emb_norms = [canonical_source_key(u) for u in extract_embedded_bucket_uris(r2_key)]
    except InvalidSourceKey:
        if text_contains_silver_private(r2_key):
            return RawDisposition(
                r2_key, "ring1_enclave_permanent", "silver_private_provenance", False
            )
        return RawDisposition(r2_key, "quarantine_unreviewed", "invalid_source_key", False)
    for emb_norm in emb_norms:
        if emb_norm != norm:
            emb_disp = classify_raw_object_disposition(
                emb_norm,
                pii_markers=pii_markers,
                entry_metadata=entry_metadata,
                report_metadata=report_metadata,
                allow_hard_blocked_path=False,
            )
            if not emb_disp.allow_public_silver:
                return emb_disp
    base_norm = strip_part_suffix(norm)
    norm_lower = fold_security_text(norm)
    base_lower = fold_security_text(base_norm)
    segments = norm_lower.split("::")
    if text_contains_silver_private(r2_key) or any("silver_private" in part for part in segments):
        return RawDisposition(norm, "ring1_enclave_permanent", "silver_private_provenance", False)

    # 1. Ring-1 permanent private enclave (latch, prefixes, hard-blocked paths, and PII markers).
    if any(
        isinstance(entry, Mapping)
        and str(entry.get("disposition") or "").strip() == "ring1_enclave_permanent"
        for entry in (entry_metadata, report_metadata)
    ):
        return RawDisposition(
            r2_key=norm,
            disposition="ring1_enclave_permanent",
            reason="ring1_enclave_locked_prior_disposition",
            allow_public_silver=False,
            evidence="Fail-closed latch preserving prior ring1_enclave_permanent disposition.",
        )
    for segment in segments:
        if pref := matches_ring1_prefix(segment):
            return RawDisposition(
                r2_key=norm,
                disposition="ring1_enclave_permanent",
                reason=f"ring1_enclave_prefix:{pref.rstrip('/')}",
                allow_public_silver=False,
                evidence="Verified Ring-1 individual voter/absentee/roster PII prefix.",
            )
    hard_block = None if allow_hard_blocked_path else is_path_hard_blocked(norm_lower)
    if hard_block is not None:
        return RawDisposition(
            r2_key=norm,
            disposition="ring1_enclave_permanent",
            reason=hard_block,
            allow_public_silver=False,
            evidence="Blocked by pii_policy.is_path_hard_blocked fail-closed gate.",
        )

    signals = scan_raw_pii_markers(norm, entry_metadata, report_metadata, pii_markers=pii_markers)
    if signals.enclave_marker is None and norm_lower != norm.lower():
        signals = scan_raw_pii_markers(
            norm_lower, entry_metadata, report_metadata, pii_markers=pii_markers
        )
    if signals.enclave_marker is not None:
        return RawDisposition(
            r2_key=norm,
            disposition="ring1_enclave_permanent",
            reason=f"pii_marker_enclave_guard:{signals.enclave_marker}",
            allow_public_silver=False,
            evidence=(
                "Standalone PDF or archive carries PII_CONFIRMED, "
                "contains_possible_voter_pii, or _pii marker; routed fail-closed to Ring-1."
            ),
        )

    # 2. Permanent rind skip (72.01 GiB pointer-only non-Silver payloads).
    if any(_TARRANT_BALLOTS_RE.search(seg) for seg in segments):
        return RawDisposition(
            r2_key=norm,
            disposition="permanent_rind_skip",
            reason="rind_tarrant_ballot_images",
            allow_public_silver=False,
            evidence="Multi-part ballot image archive (49.71 GiB pointer-only rind).",
        )
    if any(_DAS_PPMF_RE.search(seg) for seg in segments):
        return RawDisposition(
            r2_key=norm,
            disposition="permanent_rind_skip",
            reason="rind_census_das_ppmf",
            allow_public_silver=False,
            evidence="Census DAS PPMF synthetic person replicate files (12.20 GiB rind).",
        )
    if any(_OPENSTATES_PGDUMP_RE.search(seg) for seg in segments):
        return RawDisposition(
            r2_key=norm,
            disposition="permanent_rind_skip",
            reason="rind_openstates_pgdump",
            allow_public_silver=False,
            evidence="PostgreSQL binary dump archive (10.11 GiB pointer-only rind).",
        )

    # 3. Quarantine misfiled (explicit 3 MD-named files under nj/ + oracle mislabels).
    if (
        norm_lower in _MISFILED_NJ_MD_CUMBERLAND_LOWER
        or base_lower in _MISFILED_NJ_MD_CUMBERLAND_LOWER
    ):
        return RawDisposition(
            r2_key=norm,
            disposition="quarantine_misfiled",
            reason="misfiled_cumberland_md_under_nj_folder",
            allow_public_silver=False,
            evidence=(
                "CumberlandMDCVR{House,President,Senator}.csv.gz filed under "
                "votedatabase_cvr_mirror/nj/ with state/filename conflict; quarantined."
            ),
        )
    m_entry = _KNOWN_MISLABELED_MIRROR_LOWER.get(norm_lower) or _KNOWN_MISLABELED_MIRROR_LOWER.get(
        base_lower
    )
    if m_entry is not None:
        return RawDisposition(
            r2_key=norm,
            disposition="quarantine_misfiled",
            reason=f"oracle_mislabeled:{m_entry[0]}",
            allow_public_silver=False,
            evidence=m_entry[2],
        )

    # 4. Require a binary review before any public route, including CVR exceptions.
    if signals.unreviewed:
        return RawDisposition(
            r2_key=norm,
            disposition="quarantine_unreviewed",
            reason="unchecked_binary",
            allow_public_silver=False,
            evidence="Binary contents await review for voter PII.",
        )

    # 5. Explicit PII fail-closed verified guard (Cumberland NJ 2024 CVR).
    if norm_lower == CUMBERLAND_NJ_2024_CVR_KEY.lower():
        return RawDisposition(
            r2_key=norm,
            disposition="pii_fail_closed_verified",
            reason="cumberland_nj_2024_cvr_canonical_projection_only",
            allow_public_silver=True,
            evidence=(
                "Raw CSV blocked from non-CVR tabular admission (votedatabase_mirror_audit "
                "ADDRESS:Street hit was candidate 'Joann Thompson Street'); only 16-col "
                "canonical CVR aggregate projection is admissible."
            ),
            canonical_projection_cols=CVR_CANONICAL_COLUMNS,
        )

    # 6. Recoverable .tar.gz CVR bundles (44.88 MiB).
    if norm_lower in _RECOVERABLE_TAR_CVR_LOWER:
        glenn_note = (
            " (note: oracle.py flags exact inner-member duplicate of ca_glenn_2024_cvr.zip)"
            if "2024_glenn_json_bundle" in norm
            else ""
        )
        return RawDisposition(
            r2_key=norm,
            disposition="recoverable_tar_cvr",
            reason="tar_cvr_recovery_candidate",
            allow_public_silver=True,
            evidence=(
                f"Recoverable .tar.gz CVR bundle handled by intake/tar_cvr_recovery.py.{glenn_note}"
            ),
            canonical_projection_cols=CVR_CANONICAL_COLUMNS,
        )

    return RawDisposition(
        r2_key=norm,
        disposition="standard_raw",
        reason="standard_raw_archive_object",
        allow_public_silver=True,
    )


def assert_manifest_pii_dispositions(manifest: Mapping[str, Any]) -> None:
    """Require the same non-public routing as intake without logging keys or notes."""
    violations: list[str] = []
    for index, entry in enumerate(manifest.get("objects") or ()):
        if not isinstance(entry, Mapping):
            continue
        rk = str(entry.get("r2_key") or "").strip()
        if not rk:
            continue
        expected = classify_raw_object_disposition(rk, entry_metadata=entry)
        if expected.allow_public_silver:
            continue
        disp = str(entry.get("disposition") or "").strip()
        if disp != expected.disposition or entry.get("allow_public_silver"):
            violations.append(
                f"objects[{index}] requires {expected.disposition} and no public Silver"
            )
    if violations:
        sample = "; ".join(violations[:5])
        raise ValueError(f"Fail-closed PII disposition violation: {sample}")


def verify_cumberland_nj_2024_pii_guard(
    *,
    raw_non_cvr_columns: Sequence[str] | None = None,
    canonical_columns: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Fail-closed verifier asserting Cumberland NJ 2024 raw CSV blocks non-CVR leakage.

    Verifies three invariants simultaneously:
    1. Raw file remains blocked under default restricted-license tabular gating.
    2. Raw non-CVR admission with an address/street column fails closed even when
       ``enforce_license_gate=False`` (pure 2-ring PII check).
    3. The 16-column canonical CVR projection passes ``pii_policy`` with zero PII columns.
    """
    probe_raw_cols = list(
        raw_non_cvr_columns
        if raw_non_cvr_columns is not None
        else (
            "CvrNumber",
            "TabulatorNum",
            "PrecinctPortion",
            "street_address",
            "Joann Thompson Street",
        )
    )
    proj_cols = tuple(canonical_columns if canonical_columns is not None else CVR_CANONICAL_COLUMNS)

    raw_license_gate = classify_pii_columns(
        probe_raw_cols,
        r2_key=CUMBERLAND_NJ_2024_CVR_KEY,
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=True,
    )
    raw_pure_pii_gate = classify_pii_columns(
        probe_raw_cols,
        r2_key=CUMBERLAND_NJ_2024_CVR_KEY,
        license_class="",
        enforce_license_gate=False,
    )
    canonical_cls = classify_pii_columns(
        proj_cols,
        r2_key=CUMBERLAND_NJ_2024_CVR_KEY,
        license_class="",
        enforce_license_gate=False,
    )
    canonical_pii = has_individual_pii(
        proj_cols,
        r2_key=CUMBERLAND_NJ_2024_CVR_KEY,
        license_class="",
        enforce_license_gate=False,
    )

    if raw_license_gate["admissible"]:
        raise ValueError(
            "Cumberland NJ 2024 PII guard failed: raw license gate unexpectedly admitted file"
        )
    if raw_pure_pii_gate["admissible"]:
        raise ValueError(
            "Cumberland NJ 2024 PII guard failed: raw address/street columns were not blocked"
        )
    if len(proj_cols) != 16 or tuple(proj_cols) != CVR_CANONICAL_COLUMNS:
        raise ValueError(
            f"Cumberland NJ 2024 PII guard failed: expected 16 canonical CVR columns, "
            f"got {len(proj_cols)}"
        )
    if not canonical_cls["admissible"] or canonical_pii["has_pii"]:
        raise ValueError(
            "Cumberland NJ 2024 PII guard failed: 16-col canonical CVR projection "
            f"flagged PII: {canonical_pii['reason']}"
        )

    return {
        "r2_key": CUMBERLAND_NJ_2024_CVR_KEY,
        "disposition": "pii_fail_closed_verified",
        "raw_non_cvr_license_gate_blocked": True,
        "raw_non_cvr_address_gate_blocked": True,
        "raw_blocked_columns": list(raw_pure_pii_gate["real_pii_cols"]),
        "canonical_cvr_projection_col_count": len(proj_cols),
        "canonical_cvr_projection_columns": list(proj_cols),
        "canonical_cvr_projection_pii_clean": True,
        "audit_adjudication": (
            "votedatabase_mirror_audit.json ADDRESS:Street hit was candidate name "
            "'Joann Thompson Street', not a voter address column; raw CSV stays blocked "
            "from non-CVR tabular ingestion while 16-col canonical CVR aggregates are clean."
        ),
    }


def _survivor_sort_key(
    r2_key: str,
    *,
    lineage_keys: frozenset[str] = frozenset(),
) -> tuple[int, int, int, int, str]:
    norm = normalize_r2_key_path(r2_key)
    base = strip_part_suffix(norm)
    norm_lower = norm.lower()
    base_lower = base.lower()
    is_mislabeled = int(
        norm_lower in _KNOWN_MISLABELED_MIRROR_LOWER
        or base_lower in _KNOWN_MISLABELED_MIRROR_LOWER
        or norm_lower in _MISFILED_NJ_MD_CUMBERLAND_LOWER
    )
    is_known_dup = int(
        norm in KNOWN_DUPLICATE_MIRROR_KEYS
        or base in KNOWN_DUPLICATE_MIRROR_KEYS
        or norm in KNOWN_MIRROR_INNER_DUPLICATES
        or base in KNOWN_MIRROR_INNER_DUPLICATES
    )
    not_in_lineage = int(
        bool(lineage_keys) and norm not in lineage_keys and base not in lineage_keys
    )
    trust = infer_source_trust(norm)
    trust_rank = _TRUST_SORT_RANK.get(trust, 2)
    return (is_mislabeled, is_known_dup, not_in_lineage, trust_rank, norm)


def compute_etag_duplicate_groups(
    objects: Iterable[R2ObjectInfo],
    *,
    manifest_keys: frozenset[str] = frozenset(),
    lineage_keys: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Group live raw/companion objects by exact ``(etag, bytes)`` and classify collisions."""
    buckets: dict[tuple[str, int], list[R2ObjectInfo]] = defaultdict(list)
    for obj in objects:
        if obj.size <= 0 or not obj.etag:
            continue
        if is_control_plane_key(obj.key) or is_silver_key(obj.key):
            continue
        buckets[(obj.etag.lower(), int(obj.size))].append(obj)

    groups: list[dict[str, Any]] = []
    for (etag, size), members in sorted(
        buckets.items(),
        key=lambda kv: (-(len(kv[1]) - 1) * kv[0][1], kv[0][0]),
    ):
        if len(members) < 2:
            continue
        sorted_keys = sorted(
            (m.key for m in members),
            key=lambda k: _survivor_sort_key(k, lineage_keys=lineage_keys),
        )
        canonical_survivor = sorted_keys[0]
        redundant_keys = sorted_keys[1:]

        oracle_mislabeled_keys = [
            rk
            for rk in sorted_keys
            if rk.lower() in _KNOWN_MISLABELED_MIRROR_LOWER
            or strip_part_suffix(rk).lower() in _KNOWN_MISLABELED_MIRROR_LOWER
            or rk.lower() in _MISFILED_NJ_MD_CUMBERLAND_LOWER
        ]
        cls = classify_duplicate_group(
            sorted_keys,
            oracle_mislabeled_keys=oracle_mislabeled_keys,
        )

        redundant_bytes = size * len(redundant_keys)
        groups.append(
            {
                "etag": etag,
                "bytes": size,
                "copy_count": len(sorted_keys),
                "redundant_copy_count": len(redundant_keys),
                "redundant_bytes": redundant_bytes,
                "group_kind": cls.group_kind,
                "collision_disposition": cls.collision_disposition,
                "mismatch_axes": list(cls.mismatch_axes),
                "classification_reasons": list(cls.reasons),
                "canonical_survivor": canonical_survivor,
                "redundant_keys": redundant_keys,
                "all_keys": sorted_keys,
                "oracle_mislabeled_keys": oracle_mislabeled_keys,
                "referenced_in_raw_manifest_count": (
                    sum(1 for k in sorted_keys if k in manifest_keys) if manifest_keys else 0
                ),
                "referenced_in_silver_lineage_count": (
                    sum(1 for k in sorted_keys if k in lineage_keys) if lineage_keys else 0
                ),
            }
        )
    return groups


def _summarize_duplicate_groups(groups: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    canonical = [g for g in groups if g["group_kind"] == "confirmed_canonical_duplicate"]
    collisions = [g for g in groups if g["group_kind"] == "mislabeled_cross_county_collision"]
    protected = [g for g in groups if g["group_kind"] == "protected_distinct_metadata"]
    axis_counts = {
        axis: sum(1 for g in collisions if axis in g.get("mismatch_axes", ()))
        for axis in ("county", "election", "party")
    }
    return {
        "total_duplicate_groups": len(groups),
        "total_redundant_copies": sum(int(g["redundant_copy_count"]) for g in groups),
        "total_redundant_bytes": sum(int(g["redundant_bytes"]) for g in groups),
        "confirmed_canonical_duplicate_groups": len(canonical),
        "confirmed_canonical_redundant_copies": sum(
            int(g["redundant_copy_count"]) for g in canonical
        ),
        "confirmed_canonical_redundant_bytes": sum(int(g["redundant_bytes"]) for g in canonical),
        "mislabeled_cross_county_collision_groups": len(collisions),
        "mislabeled_cross_county_redundant_copies": sum(
            int(g["redundant_copy_count"]) for g in collisions
        ),
        "mislabeled_cross_county_redundant_bytes": sum(
            int(g["redundant_bytes"]) for g in collisions
        ),
        "cross_axis_collision_groups_by_axis": axis_counts,
        "protected_distinct_metadata_groups": len(protected),
        "protected_distinct_metadata_redundant_copies": sum(
            int(g["redundant_copy_count"]) for g in protected
        ),
        "protected_distinct_metadata_redundant_bytes": sum(
            int(g["redundant_bytes"]) for g in protected
        ),
    }


def build_etag_duplicate_summary(
    objects: Iterable[R2ObjectInfo],
    *,
    manifest_keys: frozenset[str] = frozenset(),
    lineage_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Compute concise summary counts/bytes separating canonical dupes, collisions, and sidecars."""
    groups = compute_etag_duplicate_groups(
        objects,
        manifest_keys=manifest_keys,
        lineage_keys=lineage_keys,
    )
    return _summarize_duplicate_groups(groups)


def _second_level_prefix(r2_key: str) -> str:
    parts = r2_key.split("/")
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}/"
    return r2_key


def build_r2_dedup_dryrun_plan(
    *,
    live_objects: Sequence[R2ObjectInfo],
    existing_manifest: Mapping[str, Any] | None = None,
    silver_lineage: Mapping[str, Any] | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
) -> dict[str, Any]:
    """Build a strictly read-only manifest-drift, disposition, and R2 dedup dry-run plan."""
    from r2_silver_intake.cli import derive_category_and_source_group

    live_data = [
        o for o in live_objects if not is_control_plane_key(o.key) and not is_silver_key(o.key)
    ]
    live_control = [o for o in live_objects if is_control_plane_key(o.key)]
    live_silver = [
        o for o in live_objects if not is_control_plane_key(o.key) and is_silver_key(o.key)
    ]
    live_data_by_key = {o.key: o for o in live_data}

    manifest_objs = (existing_manifest or {}).get("objects") or []
    manifest_by_key = {
        str(e.get("r2_key") or ""): e for e in manifest_objs if isinstance(e, Mapping)
    }
    manifest_keys = frozenset(k for k in manifest_by_key if k)

    # Extract referenced raw keys from silver_lineage.v1.json (handles dict or list layouts).
    lineage_keys_set: set[str] = set()
    if isinstance(silver_lineage, Mapping):
        for field_name in ("by_raw_key", "raw_to_silver", "raw_keys"):
            val = silver_lineage.get(field_name)
            if isinstance(val, Mapping):
                lineage_keys_set.update(str(k) for k in val)
        for container_field in ("entries", "artifacts", "edges", "tables"):
            val = silver_lineage.get(container_field)
            items = (
                list(val.values())
                if isinstance(val, Mapping)
                else (val if isinstance(val, list) else [])
            )
            for item in items:
                if isinstance(item, Mapping):
                    for kfield in ("raw_r2_key", "source_r2_key"):
                        if item.get(kfield):
                            lineage_keys_set.add(str(item[kfield]))
                    for klist in ("raw_r2_keys", "source_r2_keys"):
                        for rk in item.get(klist) or ():
                            if rk:
                                lineage_keys_set.add(str(rk))
    lineage_keys = frozenset(lineage_keys_set)

    # Verify 100% prefix coverage across live data keys.
    unrecognized_keys: list[str] = []
    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"files": 0, "bytes": 0})
    by_disposition: dict[str, dict[str, int]] = defaultdict(lambda: {"files": 0, "bytes": 0})
    disposition_samples: dict[str, list[str]] = defaultdict(list)

    for obj in sorted(live_data, key=lambda o: o.key):
        old_entry = manifest_by_key.get(obj.key)
        try:
            cat, _ = derive_category_and_source_group(
                obj.key, dict(old_entry) if isinstance(old_entry, Mapping) else None
            )
            by_category[cat]["files"] += 1
            by_category[cat]["bytes"] += obj.size
        except ValueError:
            unrecognized_keys.append(obj.key)
        disp = classify_raw_object_disposition(
            obj.key,
            entry_metadata=old_entry if isinstance(old_entry, Mapping) else None,
        )
        by_disposition[disp.disposition]["files"] += 1
        by_disposition[disp.disposition]["bytes"] += obj.size
        if disp.disposition != "standard_raw" and len(disposition_samples[disp.disposition]) < 20:
            disposition_samples[disp.disposition].append(obj.key)

    # Manifest drift vs live R2.
    missing_from_manifest = sorted(set(live_data_by_key) - set(manifest_keys))
    stale_in_manifest = sorted(set(manifest_keys) - set(live_data_by_key))
    size_or_etag_mismatches: list[dict[str, Any]] = []
    for k in sorted(set(live_data_by_key) & set(manifest_keys)):
        live_o = live_data_by_key[k]
        man_e = manifest_by_key[k]
        man_sz = int(man_e.get("bytes") or -1)
        man_etag = str(man_e.get("etag") or "").lower()
        if man_sz != live_o.size or (man_etag and man_etag != live_o.etag):
            size_or_etag_mismatches.append(
                {
                    "r2_key": k,
                    "live_bytes": live_o.size,
                    "manifest_bytes": man_sz,
                    "live_etag": live_o.etag,
                    "manifest_etag": man_etag,
                }
            )

    missing_by_prefix = Counter(_second_level_prefix(k) for k in missing_from_manifest)
    missing_bytes_by_prefix: dict[str, int] = defaultdict(int)
    for k in missing_from_manifest:
        missing_bytes_by_prefix[_second_level_prefix(k)] += live_data_by_key[k].size

    dup_groups = compute_etag_duplicate_groups(
        live_data,
        manifest_keys=manifest_keys,
        lineage_keys=lineage_keys,
    )
    dup_summary = _summarize_duplicate_groups(dup_groups)
    cumberland_guard = verify_cumberland_nj_2024_pii_guard()

    plan: dict[str, Any] = {
        "schema_version": DEDUP_PLAN_SCHEMA_VERSION,
        "mode": "read_only_dry_run",
        "mutations_performed": 0,
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "live_inventory": {
            "total_objects": len(live_objects),
            "total_bytes": sum(o.size for o in live_objects),
            "data_objects": len(live_data),
            "data_bytes": sum(o.size for o in live_data),
            "control_plane_objects": len(live_control),
            "control_plane_bytes": sum(o.size for o in live_control),
            "silver_prefix_objects": len(live_silver),
            "silver_prefix_bytes": sum(o.size for o in live_silver),
            "unrecognized_prefix_count": len(unrecognized_keys),
            "unrecognized_prefix_keys": unrecognized_keys[:25],
            "by_category": dict(sorted(by_category.items())),
        },
        "manifest_drift": {
            "existing_manifest_objects": len(manifest_keys),
            "missing_from_manifest_count": len(missing_from_manifest),
            "missing_from_manifest_bytes": sum(
                live_data_by_key[k].size for k in missing_from_manifest
            ),
            "missing_by_prefix": {
                p: {"files": int(missing_by_prefix[p]), "bytes": int(missing_bytes_by_prefix[p])}
                for p in sorted(missing_by_prefix)
            },
            "stale_in_manifest_count": len(stale_in_manifest),
            "stale_in_manifest_keys": stale_in_manifest,
            "size_or_etag_mismatch_count": len(size_or_etag_mismatches),
            "size_or_etag_mismatches": size_or_etag_mismatches[:50],
            "reconcilable_to_zero_drift": len(unrecognized_keys) == 0,
        },
        "disposition_summary": {
            "by_disposition": dict(sorted(by_disposition.items())),
            "sample_keys_by_disposition": dict(sorted(disposition_samples.items())),
            "misfiled_nj_md_cumberland_keys": sorted(MISFILED_NJ_MD_CUMBERLAND_KEYS),
            "recoverable_tar_cvr_keys": sorted(RECOVERABLE_TAR_CVR_KEYS),
        },
        "cumberland_nj_2024_pii_guard": cumberland_guard,
        "duplicate_summary": dup_summary,
        "duplicate_groups": dup_groups,
    }
    assert_no_private_leaks(plan, label="r2_dedup_dryrun_plan.json")
    return plan


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    parser.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    parser.add_argument(
        "--out-plan",
        type=Path,
        default=Path.home() / ".cache" / "dad-data-r2-corpora" / "r2_dedup_dryrun_plan.json",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    token = load_r2_token(env_file=args.env_file)
    client = R2Client(
        account_id=args.account_id,
        bucket=args.bucket,
        token=token,
        user_agent=args.user_agent,
    )
    live_objects = client.list_objects()
    live_keys = {o.key for o in live_objects}
    existing_manifest: dict[str, Any] | None = None
    if "manifests/raw_archive_manifest.v1.json" in live_keys:
        res = client.stream_verify_object(
            "manifests/raw_archive_manifest.v1.json",
            capture_max_bytes=32 << 20,
        )
        if res.body is not None:
            existing_manifest = json.loads(res.body.decode("utf-8"))
    silver_lineage: dict[str, Any] | None = None
    if "manifests/silver_lineage.v1.json" in live_keys:
        res = client.stream_verify_object(
            "manifests/silver_lineage.v1.json",
            capture_max_bytes=32 << 20,
        )
        if res.body is not None:
            silver_lineage = json.loads(res.body.decode("utf-8"))

    plan = build_r2_dedup_dryrun_plan(
        live_objects=live_objects,
        existing_manifest=existing_manifest,
        silver_lineage=silver_lineage,
        bucket=args.bucket,
    )
    args.out_plan.parent.mkdir(parents=True, exist_ok=True)
    args.out_plan.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary_out = {
        "schema_version": plan["schema_version"],
        "mode": plan["mode"],
        "live_total_objects": plan["live_inventory"]["total_objects"],
        "unrecognized_prefix_count": plan["live_inventory"]["unrecognized_prefix_count"],
        "missing_from_manifest_count": plan["manifest_drift"]["missing_from_manifest_count"],
        "stale_in_manifest_count": plan["manifest_drift"]["stale_in_manifest_count"],
        "by_disposition": plan["disposition_summary"]["by_disposition"],
        "duplicate_summary": plan["duplicate_summary"],
    }
    print(json.dumps(summary_out, indent=2, sort_keys=True))
    return 0


__all__ = [
    "CUMBERLAND_NJ_2024_CVR_KEY",
    "DEDUP_PLAN_SCHEMA_VERSION",
    "EXTENDED_RAW_PREFIX_SPECS",
    "MISFILED_NJ_MD_CUMBERLAND_KEYS",
    "RECOVERABLE_TAR_CVR_KEYS",
    "RING1_PERMANENT_RAW_PREFIXES",
    "RawDisposition",
    "RawDispositionKind",
    "assert_manifest_pii_dispositions",
    "build_etag_duplicate_summary",
    "build_r2_dedup_dryrun_plan",
    "classify_extended_raw_license",
    "classify_raw_object_disposition",
    "compute_etag_duplicate_groups",
    "derive_extended_category_and_source_group",
    "detect_enclave_pii_marker",
    "verify_cumberland_nj_2024_pii_guard",
]


if __name__ == "__main__":
    run_checked_cli(main)
