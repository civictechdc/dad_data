#!/usr/bin/env python3
"""Strictly read-only 2-ring Private Silver dry-run promotion auditor.

Evaluates every artifact in ``silver_private/v1/`` against ``pii_policy.py`` (read-only),
explicitly excluding the 1 CT PDF summary as out-of-scope, holding Clark NV ``confidential``
and ``nyt_2024_national_nc`` restricted-license artifacts for explicit review, permanently
blocking all Ring-1 individual voter/absentee/donor/SSN PII tables, and writing a leak-checked
dry-run JSON receipt locally (zero R2 uploads, copies, or deletes).
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tempfile
from typing import Any, Literal

import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    DEFAULT_USER_AGENT,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
)
from r2_silver_intake.cli._ring0_clearance import catalog_by_key, promotion_block, referenced_keys
from r2_silver_intake.cli._source_keys import InvalidSourceKey, source_id
from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path
from r2_silver_intake.intake.path_safety import run_checked_cli
from r2_silver_intake.intake.pii_policy import (
    evaluate_ring_routing,
    is_license_restricted,
    is_path_hard_blocked,
)

DRYRUN_SCHEMA_VERSION = "eavs_private_silver_promotion_dryrun.v1"
DEFAULT_SAMPLE_ROWS = 50

PromotionDisposition = Literal[
    "promote_candidate",
    "hold_explicit_review",
    "ring1_permanent_block",
    "excluded_superseded_or_control",
    "excluded_out_of_scope_pdf",
]

# Explicit Ring-1 voter/absentee/roster/donor path indicators supplementing pii_policy.py
# without modifying pii_policy.py (kept untouched under its 1,314L line cap).
_EXTRA_RING1_PATH_MARKERS: tuple[str, ...] = (
    "voter_roster",
    "voter_rosters",
    "voterfile",
    "removed_voters",
    "impacted_voters",
    "prov_chall",
    "ev_rosters_pii",
    "hcr_tx_dallas_pii",
    "ab_voter_files",
    "ga_absentee",
    "oh_absentee",
    "pa/mail_ballots",
    "absentee_2024",
    "absentee_2026",
    "d6_voter_panel",
)

# Extra state-specific individual voter ID/application column tokens supplementing pii_policy.py.
_EXTRA_RING1_COL_RE = re.compile(
    r"(?:^|_)(?:sure_?id|fpca|impacted_?voters)(?:$|_)",
    re.IGNORECASE,
)

_CONFIDENTIAL_FILENAME_RE = re.compile(r"(?:^|[_\-/])confidential(?:[_\-/.]|$)", re.IGNORECASE)
_NYT_RESTRICTED_RE = re.compile(r"(?:nyt_2024_national_nc|media_nyt_)", re.IGNORECASE)
_PL94_SUPERSEDED_RE = re.compile(r"precinct_block_weigh.*2020_pl", re.IGNORECASE)
_HARVEST_SUMMARY_RE = re.compile(r"(?:^|/)[^/]*harvest_summary[^/]*\.json(?:\.gz)?$", re.I)
_NY_SOCRATA_1K_CAP_RE = re.compile(
    r"(?:5d_finance_weather_n_4j2b_6a2j|d2_finance_election__dqit_zt74|"
    r"4j2b[-_]6a2j|7x2g[-_]h32p|e9ss[-_]239a|dqit[-_]zt74)",
    re.IGNORECASE,
)
_SYNTH_HEADER_RE = re.compile(r"^(?:col_?\d+|column_?\d+|unnamed[:_\s]+\d+|f\d+)$", re.IGNORECASE)
_PROVENANCE_COLS: frozenset[str] = frozenset(
    {
        "source_r2_key",
        "source_sha256",
        "source_group",
        "source_trust",
        "source_member",
        "source_bundle_key",
        "source_sheet",
        "source_cols_json",
        "source_url",
        "_source_r2_key",
        "_source_sha256",
        "_source_group",
        "_source_member",
    }
)


@dataclass(frozen=True)
class ParquetInspection:
    """Schema & bounded sample-row inspection result for one enclave Parquet (zero PII stored)."""

    columns: tuple[str, ...]
    row_count: int
    sample_rows: tuple[Mapping[str, Any], ...] = ()
    invalid_coord_rows: int = 0
    missing_coords_valid: bool = False
    inspection_error: str = ""


ParquetInspector = Callable[[Mapping[str, Any], str], ParquetInspection]
SchemaLookup = Mapping[str, Mapping[str, Any]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def inspect_local_parquet(
    path: Path,
    *,
    family: str,
    sample_rows_limit: int = DEFAULT_SAMPLE_ROWS,
) -> ParquetInspection:
    """Inspect a local Parquet file's schema, bounded sample rows, and GeoJSON coords_valid."""
    pf = pq.ParquetFile(path)
    cols = tuple(str(c) for c in pf.schema_arrow.names)
    num_rows = int(pf.metadata.num_rows)
    samples: list[dict[str, Any]] = []
    if num_rows > 0 and sample_rows_limit > 0:
        for batch in pf.iter_batches(batch_size=min(sample_rows_limit, 256)):
            for row in batch.to_pylist():
                samples.append(row)
                if len(samples) >= sample_rows_limit:
                    break
            if len(samples) >= sample_rows_limit:
                break

    invalid_coords = 0
    missing_coords_valid = family == "geojson" and "coords_valid" not in cols
    if family == "geojson" and not missing_coords_valid and num_rows > 0:
        for batch in pf.iter_batches(columns=["coords_valid"], batch_size=65_536):
            for val in batch.column(0).to_pylist():
                if not bool(val):
                    invalid_coords += 1

    return ParquetInspection(
        columns=cols,
        row_count=num_rows,
        sample_rows=tuple(samples),
        invalid_coord_rows=invalid_coords,
        missing_coords_valid=missing_coords_valid,
    )


def make_r2_parquet_inspector(
    client: R2Client,
    *,
    sample_rows_limit: int = DEFAULT_SAMPLE_ROWS,
) -> ParquetInspector:
    """Build a strictly read-only R2 Parquet inspector that unlinks temp files immediately."""

    def _inspect(artifact: Mapping[str, Any], family: str) -> ParquetInspection:
        srk = str(artifact.get("silver_r2_key") or "")
        expected_sz = artifact.get("parquet_bytes")
        expected_md5 = str(artifact.get("parquet_md5") or "") or None
        with tempfile.TemporaryDirectory(prefix="priv_audit_") as td:
            dest = Path(td) / (Path(srk).name or "artifact.parquet")
            try:
                client.download_to_file(
                    srk,
                    dest,
                    expected_size=int(expected_sz) if expected_sz is not None else None,
                    expected_etag=expected_md5,
                )
                return inspect_local_parquet(
                    dest,
                    family=family,
                    sample_rows_limit=sample_rows_limit,
                )
            except Exception as exc:
                raw_err = f"{type(exc).__name__}: {exc}"
                resolved_td = str(Path(td).resolve())
                clean_err = raw_err.replace(resolved_td, "<tmp>").replace(str(td), "<tmp>")
                try:
                    assert_no_private_leaks(clean_err, label="inspection_error")
                except ValueError:
                    clean_err = f"{type(exc).__name__}: parquet inspection failed (path redacted)"
                return ParquetInspection(
                    columns=(),
                    row_count=int(artifact.get("row_count") or 0),
                    inspection_error=clean_err[:200],
                )
            finally:
                dest.unlink(missing_ok=True)

    return _inspect


def _has_extra_ring1_marker(silver_r2_key: str, raw_r2_keys: Sequence[str]) -> str | None:
    hay = " ".join(
        [normalize_r2_key_path(silver_r2_key), *(normalize_r2_key_path(k) for k in raw_r2_keys)]
    ).lower()
    hits = [m for m in _EXTRA_RING1_PATH_MARKERS if m in hay]
    return f"ring1_path_marker:{','.join(hits)}" if hits else None


def _is_superseded_or_control(
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
    row_count: int,
) -> str | None:
    hay = " ".join([silver_r2_key, *raw_r2_keys])
    if _PL94_SUPERSEDED_RE.search(hay):
        return "superseded_pl94_171_geo_header"
    if any(_HARVEST_SUMMARY_RE.search(k) for k in (silver_r2_key, *raw_r2_keys)):
        return "control_plane_harvest_summary_log"
    if row_count == 1000 and _NY_SOCRATA_1K_CAP_RE.search(hay):
        return "superseded_ny_socrata_finance_1000_cap"
    return None


def _detect_explicit_review_hold(
    silver_r2_key: str,
    raw_r2_keys: Sequence[str],
) -> tuple[str, str] | None:
    hay = " ".join([silver_r2_key, *raw_r2_keys])
    if _CONFIDENTIAL_FILENAME_RE.search(hay):
        return (
            "hold_confidential_filename_review",
            "Artifact/raw filename carries 'confidential' marker (e.g., Clark NV CVR); "
            "requires explicit human authorization before public Ring-0 promotion.",
        )
    if _NYT_RESTRICTED_RE.search(hay):
        return (
            "hold_restricted_license_review",
            "Artifact belongs to restricted-license NYT precinct series "
            "(nyt_2024_national_nc); held pending explicit licensing review.",
        )
    return None


def _detect_quality_hold(
    family: str,
    inspection: ParquetInspection,
) -> tuple[str, str] | None:
    if inspection.inspection_error:
        return ("hold_inspection_error", inspection.inspection_error)
    if inspection.row_count <= 0:
        return ("hold_empty_parquet", "Parquet contains 0 rows.")
    if family == "geojson" and inspection.missing_coords_valid:
        return (
            "hold_geojson_missing_coords_valid",
            "GeoJSON Parquet is missing required coords_valid column; failing closed to hold.",
        )
    if family == "geojson" and inspection.invalid_coord_rows > 0:
        return (
            "hold_geojson_invalid_coords_reparse",
            f"GeoJSON has {inspection.invalid_coord_rows}/{inspection.row_count} invalid CRS rows.",
        )
    if family == "tabular":
        data_cols = [
            c
            for c in inspection.columns
            if not c.startswith("_source_") and c not in _PROVENANCE_COLS
        ]
        if not data_cols:
            return ("hold_no_data_columns", "Parquet has only provenance columns.")
        synth_n = sum(1 for c in data_cols if _SYNTH_HEADER_RE.match(c.strip()))
        if len(data_cols) >= 2 and synth_n * 2 >= len(data_cols):
            return (
                "hold_headerless_synthetic_columns",
                f"Tabular artifact has {synth_n}/{len(data_cols)} synthetic column headers.",
            )
    return None


def _infer_source_group(silver_r2_key: str, raw_r2_keys: Sequence[str]) -> str:
    if raw_r2_keys:
        parts = normalize_r2_key_path(raw_r2_keys[0]).split("/")
        if len(parts) >= 3 and parts[0] == "raw":
            if parts[1] == "fetched-tier-bc" and parts[2] == "p2" and len(parts) >= 4:
                return parts[3]
            return parts[2]
    stem = Path(silver_r2_key).stem
    for pref in ("priv_tab_", "priv_gis_", "priv_cvr_", "priv_"):
        if stem.startswith(pref):
            stem = stem[len(pref) :]
            break
    return stem.split("__", 1)[0]


def evaluate_private_silver_artifact(
    *,
    family: str,
    artifact: Mapping[str, Any],
    parquet_inspector: ParquetInspector | None = None,
    schema_lookup: SchemaLookup | None = None,
    public_raw_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Evaluate a single ``silver_private/v1/`` artifact under 2-ring ``pii_policy`` rules."""
    srk = str(artifact.get("silver_r2_key") or "")
    row_count = int(artifact.get("row_count") or 0)
    col_count = int(artifact.get("col_count") or 0)
    parquet_bytes = int(artifact.get("parquet_bytes") or 0)
    parquet_sha256 = str(artifact.get("parquet_sha256") or "")
    try:
        raw_keys = sorted(referenced_keys(artifact))
        # Only legacy callers without a schema can use the artifact as their source record.
        records = {
            key: schema_lookup.get(source_id(key)) if schema_lookup is not None else artifact
            for key in raw_keys
        }
    except InvalidSourceKey:
        return {
            "silver_r2_key": srk,
            "family": family,
            "row_count": row_count,
            "col_count": col_count,
            "parquet_bytes": parquet_bytes,
            "parquet_sha256": parquet_sha256,
            "raw_r2_key_count": 0,
            "raw_r2_keys_sample": [],
            "source_group": _infer_source_group(srk, ()),
            "license_restricted": False,
            "already_in_public_silver": False,
            "disposition": "hold_explicit_review",
            "reason": "quarantine_unreviewed",
            "detail": "Invalid source key cannot be interpreted safely; failing closed to hold.",
            "pii_columns": [],
            "ssn_columns": [],
        }
    source_group = _infer_source_group(srk, raw_keys)
    license_restricted = any(
        is_license_restricted(str(entry.get(field, "")))
        for entry in (artifact, *records.values())
        if entry
        for field in ("license_class", "license_tag")
    )
    already_in_public = bool(raw_keys and all(k in public_raw_keys for k in raw_keys))

    base: dict[str, Any] = {
        "silver_r2_key": srk,
        "family": family,
        "row_count": row_count,
        "col_count": col_count,
        "parquet_bytes": parquet_bytes,
        "parquet_sha256": parquet_sha256,
        "raw_r2_key_count": len(raw_keys),
        "raw_r2_keys_sample": raw_keys[:5],
        "source_group": source_group,
        "license_restricted": license_restricted,
        "already_in_public_silver": already_in_public,
    }

    # 1. Explicit out-of-scope PDF summary exclusion (1 CT PDF summary).
    if family == "pdf_reports":
        return {
            **base,
            "disposition": "excluded_out_of_scope_pdf",
            "reason": "out_of_scope_pdf_reports_family",
            "detail": "PDF summary table excluded from Wave 1B non-PDF promotion audit.",
            "pii_columns": [],
            "ssn_columns": [],
        }

    # 2. Permanent Ring-1 path blocks (fast, no download needed).
    for rk in (*raw_keys, Path(srk).name):
        hb = is_path_hard_blocked(rk, source_group)
        if hb is not None:
            return {
                **base,
                "disposition": "ring1_permanent_block",
                "reason": hb,
                "detail": "Hard-blocked by pii_policy.is_path_hard_blocked.",
                "pii_columns": [],
                "ssn_columns": [],
            }
    extra_ring1 = _has_extra_ring1_marker(srk, raw_keys)
    if extra_ring1 is not None:
        return {
            **base,
            "disposition": "ring1_permanent_block",
            "reason": extra_ring1,
            "detail": "Verified Ring-1 individual voter/absentee/roster enclave artifact.",
            "pii_columns": [],
            "ssn_columns": [],
        }

    # 3. Superseded P.L. 94-171 geo headers, scraper logs, and NY Socrata 1k finance caps.
    sup_reason = _is_superseded_or_control(srk, raw_keys, row_count)
    if sup_reason is not None:
        return {
            **base,
            "disposition": "excluded_superseded_or_control",
            "reason": sup_reason,
            "detail": "Superseded or control-plane artifact excluded from Ring-0 promotion.",
            "pii_columns": [],
            "ssn_columns": [],
        }

    # 4. Inspect actual Parquet schema + bounded sample rows (fail-closed if unavailable).
    if parquet_inspector is None:
        return {
            **base,
            "disposition": "hold_explicit_review",
            "reason": "hold_no_parquet_inspector",
            "detail": "Parquet schema inspection not provided; failing closed to hold.",
            "pii_columns": [],
            "ssn_columns": [],
        }

    inspection = parquet_inspector(artifact, family)
    if inspection.inspection_error:
        return {
            **base,
            "disposition": "hold_explicit_review",
            "reason": "hold_parquet_inspection_error",
            "detail": inspection.inspection_error,
            "pii_columns": [],
            "ssn_columns": [],
        }

    # Evaluate each raw key against the declared license, columns and bounded sample.
    entity_grain = "public_facility" if family == "geojson" else "voter_aggregate"
    eval_keys = raw_keys if raw_keys else [Path(srk).name]
    all_pii_cols: list[str] = [
        c for c in inspection.columns if _EXTRA_RING1_COL_RE.search(str(c).strip())
    ]
    all_ssn_cols: list[str] = []
    pii_reasons: list[str] = (
        [f"extra_ring1_columns:{','.join(all_pii_cols[:5])}"] if all_pii_cols else []
    )
    for idx, rk in enumerate(eval_keys):
        record = records.get(rk)
        ring_res = evaluate_ring_routing(
            inspection.columns,
            sample_rows=inspection.sample_rows if idx == 0 else None,
            r2_key=rk,
            source_group=source_group,
            license_class=str(record.get("license_class", "")) if record else "",
            entity_grain=entity_grain,  # type: ignore[arg-type]
            enforce_license_gate=True,
        )
        if ring_res["has_pii"] or ring_res["ring"] != "ring0_public":
            if ring_res["reason"] not in pii_reasons:
                pii_reasons.append(str(ring_res["reason"]))
            for c in ring_res["pii_columns"]:
                if c not in all_pii_cols:
                    all_pii_cols.append(c)
            for c in ring_res["ssn_columns"]:
                if c not in all_ssn_cols:
                    all_ssn_cols.append(c)

    if pii_reasons or all_pii_cols or all_ssn_cols:
        return {
            **base,
            "row_count": inspection.row_count,
            "col_count": len(inspection.columns),
            "disposition": "ring1_permanent_block",
            "reason": "; ".join(pii_reasons[:5]) or "individual_pii_detected",
            "detail": "Blocked by pii_policy.evaluate_ring_routing on Parquet schema/sample.",
            "pii_columns": all_pii_cols[:15],
            "ssn_columns": all_ssn_cols[:10],
        }

    # 5. Explicit policy holds (Clark NV confidential filename, NYT restricted license).
    explicit_hold = _detect_explicit_review_hold(srk, raw_keys)
    if explicit_hold is not None:
        return {
            **base,
            "row_count": inspection.row_count,
            "col_count": len(inspection.columns),
            "disposition": "hold_explicit_review",
            "reason": explicit_hold[0],
            "detail": explicit_hold[1],
            "pii_columns": [],
            "ssn_columns": [],
        }

    # 5b. Missing raw_r2_keys provenance fails closed to explicit review hold.
    if (
        not raw_keys
        or artifact.get("raw_r2_keys_truncated")
        or len(raw_keys) < int(artifact.get("raw_r2_key_count") or 0)
    ):
        return {
            **base,
            "row_count": inspection.row_count,
            "col_count": len(inspection.columns),
            "disposition": "hold_explicit_review",
            "reason": "hold_missing_raw_provenance",
            "detail": "Enclave artifact lacks raw_r2_keys provenance; failing closed to hold.",
            "pii_columns": [],
            "ssn_columns": [],
        }

    for key, record in records.items():
        if reason := promotion_block(key, record, artifact):
            return {
                **base,
                "disposition": "hold_explicit_review",
                "reason": reason,
                "detail": "Public clearance is required before promotion.",
                "pii_columns": [],
                "ssn_columns": [],
            }

    # 6. Quality / reparse holds (invalid GeoJSON CRS, synthetic headers, empty tables).
    quality_hold = _detect_quality_hold(family, inspection)
    if quality_hold is not None:
        return {
            **base,
            "row_count": inspection.row_count,
            "col_count": len(inspection.columns),
            "disposition": "hold_explicit_review",
            "reason": quality_hold[0],
            "detail": quality_hold[1],
            "pii_columns": [],
            "ssn_columns": [],
        }

    return {
        **base,
        "row_count": inspection.row_count,
        "col_count": len(inspection.columns),
        "disposition": "promote_candidate",
        "reason": "zero_pii_ring0_verified",
        "detail": (
            "Passed pii_policy.evaluate_ring_routing (0 PII cols, 0 SSN hits, "
            "no confidential/NYT hold, schema quality verified)."
        ),
        "pii_columns": [],
        "ssn_columns": [],
    }


def audit_private_silver_catalog(
    private_catalog: Mapping[str, Any],
    *,
    parquet_inspector: ParquetInspector | None = None,
    schema_lookup: SchemaLookup | None = None,
    public_catalog: Mapping[str, Any] | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Run a strictly read-only 2-ring dry-run audit over every table in ``silver_private/v1/``."""
    pub_raw_set: set[str] = set()
    if isinstance(public_catalog, Mapping):
        for fval in (public_catalog.get("families") or {}).values():
            if not isinstance(fval, Mapping):
                continue
            for art in fval.get("artifacts") or ():
                if isinstance(art, Mapping):
                    for rk in art.get("raw_r2_keys") or ():
                        if rk:
                            pub_raw_set.add(str(rk))
    pub_raw_keys = frozenset(pub_raw_set)

    work_items: list[tuple[str, Mapping[str, Any]]] = []
    for fam, fval in sorted((private_catalog.get("families") or {}).items()):
        if not isinstance(fval, Mapping):
            continue
        for art in fval.get("artifacts") or ():
            if isinstance(art, Mapping):
                work_items.append((str(fam), art))

    def evaluate(item: tuple[str, Mapping[str, Any]]) -> dict[str, Any]:
        family, artifact = item
        return evaluate_private_silver_artifact(
            family=family,
            artifact=artifact,
            parquet_inspector=parquet_inspector,
            schema_lookup=schema_lookup,
            public_raw_keys=pub_raw_keys,
        )

    if max_workers <= 1 or len(work_items) <= 1:
        results = [evaluate(item) for item in work_items]
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(work_items))) as pool:
            results = list(pool.map(evaluate, work_items))

    results.sort(key=lambda r: (r["disposition"], r["family"], r["silver_r2_key"]))

    counts_by_disp = Counter(r["disposition"] for r in results)
    bytes_by_disp: Counter[str] = Counter()
    rows_by_disp: Counter[str] = Counter()
    by_family_disp: dict[str, dict[str, int]] = {}
    hold_reasons = Counter(
        r["reason"] for r in results if r["disposition"] == "hold_explicit_review"
    )
    block_reasons = Counter(
        r["reason"] for r in results if r["disposition"] == "ring1_permanent_block"
    )
    for r in results:
        d = r["disposition"]
        f = r["family"]
        bytes_by_disp[d] += int(r["parquet_bytes"])
        rows_by_disp[d] += int(r["row_count"])
        by_family_disp.setdefault(f, {})
        by_family_disp[f][d] = by_family_disp[f].get(d, 0) + 1

    non_pdf_count = sum(1 for r in results if r["disposition"] != "excluded_out_of_scope_pdf")
    report: dict[str, Any] = {
        "schema_version": DRYRUN_SCHEMA_VERSION,
        "mode": "read_only_dry_run",
        "mutations_performed": 0,
        "bucket": bucket,
        "generated_at_utc": _utc_now(),
        "summary": {
            "total_catalog_tables": len(results),
            "audited_non_pdf_tables": non_pdf_count,
            "excluded_out_of_scope_pdf_tables": int(
                counts_by_disp.get("excluded_out_of_scope_pdf", 0)
            ),
            "promote_candidate_count": int(counts_by_disp.get("promote_candidate", 0)),
            "promote_candidate_bytes": int(bytes_by_disp.get("promote_candidate", 0)),
            "promote_candidate_rows": int(rows_by_disp.get("promote_candidate", 0)),
            "hold_explicit_review_count": int(counts_by_disp.get("hold_explicit_review", 0)),
            "hold_explicit_review_bytes": int(bytes_by_disp.get("hold_explicit_review", 0)),
            "ring1_permanent_block_count": int(counts_by_disp.get("ring1_permanent_block", 0)),
            "ring1_permanent_block_bytes": int(bytes_by_disp.get("ring1_permanent_block", 0)),
            "excluded_superseded_or_control_count": int(
                counts_by_disp.get("excluded_superseded_or_control", 0)
            ),
            "excluded_superseded_or_control_bytes": int(
                bytes_by_disp.get("excluded_superseded_or_control", 0)
            ),
            "counts_by_disposition": dict(sorted(counts_by_disp.items())),
            "bytes_by_disposition": dict(sorted(bytes_by_disp.items())),
            "by_family_and_disposition": {
                k: dict(sorted(v.items())) for k, v in sorted(by_family_disp.items())
            },
            "hold_reason_counts": dict(sorted(hold_reasons.items())),
            "top_block_reasons": dict(block_reasons.most_common(20)),
        },
        "promote_candidates": [r for r in results if r["disposition"] == "promote_candidate"],
        "held_for_review": [r for r in results if r["disposition"] == "hold_explicit_review"],
        "ring1_permanent_blocks": [
            r for r in results if r["disposition"] == "ring1_permanent_block"
        ],
        "excluded_superseded_or_control": [
            r for r in results if r["disposition"] == "excluded_superseded_or_control"
        ],
        "excluded_out_of_scope_pdf": [
            r for r in results if r["disposition"] == "excluded_out_of_scope_pdf"
        ],
    }
    assert_no_private_leaks(report, label="private_silver_promotion_dryrun.json")
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    parser.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    parser.add_argument("--sample-rows", type=int, default=DEFAULT_SAMPLE_ROWS)
    parser.add_argument("--max-workers", type=int, default=6)
    parser.add_argument(
        "--out-json",
        type=Path,
        default=Path.home()
        / ".cache"
        / "dad-data-r2-corpora"
        / "private_silver_promotion_dryrun.json",
    )
    return parser


def main(argv: list[str] | None = None, *, client: R2Client | None = None) -> int:
    args = build_parser().parse_args(argv)
    if client is None:
        client = R2Client(
            account_id=args.account_id,
            bucket=args.bucket,
            token=load_r2_token(env_file=args.env_file),
            user_agent=args.user_agent,
        )
    # This catalog is authoritative. A failed download or unreadable schema stops the run.
    with tempfile.TemporaryDirectory(prefix="priv_audit_schema_") as folder:
        schema_path = Path(folder) / "schema_catalog.parquet"
        client.download_to_file("manifests/schema_catalog.parquet", schema_path)
        schema_lookup = catalog_by_key(pq.read_table(schema_path).to_pylist())
    priv_res = client.stream_verify_object(
        "manifests/silver_private_catalog.v1.json",
        capture_max_bytes=16 << 20,
    )
    if priv_res.body is None:
        raise RuntimeError("Failed to read manifests/silver_private_catalog.v1.json from R2")
    private_catalog = json.loads(priv_res.body.decode("utf-8"))

    public_catalog: dict[str, Any] | None = None
    try:
        pub_res = client.stream_verify_object(
            "manifests/silver_catalog.v1.json",
            capture_max_bytes=32 << 20,
        )
        if pub_res.body is not None:
            public_catalog = json.loads(pub_res.body.decode("utf-8"))
    except Exception:
        public_catalog = None

    inspector = make_r2_parquet_inspector(client, sample_rows_limit=args.sample_rows)
    report = audit_private_silver_catalog(
        private_catalog,
        parquet_inspector=inspector,
        public_catalog=public_catalog,
        schema_lookup=schema_lookup,
        bucket=args.bucket,
        max_workers=args.max_workers,
    )
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2, sort_keys=True))
    return 0


__all__ = [
    "DEFAULT_SAMPLE_ROWS",
    "DRYRUN_SCHEMA_VERSION",
    "ParquetInspection",
    "ParquetInspector",
    "PromotionDisposition",
    "audit_private_silver_catalog",
    "evaluate_private_silver_artifact",
    "inspect_local_parquet",
    "make_r2_parquet_inspector",
]


if __name__ == "__main__":
    run_checked_cli(main)
