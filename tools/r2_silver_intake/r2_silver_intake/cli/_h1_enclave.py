"""Evaluate one private Silver file, including repairs, before staging public output."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any

import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    R2Client,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._h1_reparse import _attempt_reparse_repair, _check_tabular_needs_reparse
from r2_silver_intake.cli._h1_sources import (
    DEFAULT_PROMOTE_SAMPLE_ROWS,
    _check_hard_block_paths,
    _check_pl94_171_superseded,
    _detect_truncation_cap_gap,
    _EnclaveParquetDownloadError,
    _EnclaveReceiptInvalidError,
    _EnclaveReceiptMissingError,
    _extract_parquet_source_keys_and_shas,
    _extract_r2_key_from_url,
    _extract_receipt_raw_keys_and_shas,
    _fetch_enclave_artifact_to_temp,
    _infer_source_group,
    _is_harvest_summary_scraper_log,
    _is_ny_socrata_finance_1000_cap,
    _link_or_copy,
    _redact_private_detail,
    _sample_parquet_rows,
    _sanitize_public_source_urls,
    _scan_sample_for_ssn_columns,
    _write_sanitized_ring0_receipt,
)
from r2_silver_intake.cli._ring0_clearance import (
    promotion_block,
    referenced_keys,
    resolve_source_catalog_entry,
)
from r2_silver_intake.cli._source_keys import InvalidSourceKey, source_id
from r2_silver_intake.cli.audit_silver_outputs import (
    audit_silver_directory,
)
from r2_silver_intake.common import receipt_path_for
from r2_silver_intake.intake.pii_policy import (
    has_individual_pii,
)

_PUBLIC_AUDIT_PII_OR_LEAK_GATES: frozenset[str] = frozenset(
    {
        "pii_column_gate",
        "ssn_pattern_in_values",
        "private_restricted_license_leak",
        "promotion_clearance_missing",
        "mislabel_or_manual_quarantine_leak",
        "tabular_ballot_level_cvr_leak",
        "cvr_ballot_level_column_leak",
        "private_enclave_leak_in_public",
    }
)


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
    fetch_artifact: Callable[
        ..., tuple[Path, dict[str, Any], str, str, int]
    ] = _fetch_enclave_artifact_to_temp,
    open_parquet: Callable[..., pq.ParquetFile] = pq.ParquetFile,
) -> dict[str, Any]:
    """Evaluate a single private-enclave artifact and stage it if verified Ring-0 clean."""
    silver_r2_key = str(artifact.get("silver_r2_key") or "").strip()
    receipt_r2_key = str(artifact.get("receipt_r2_key") or f"{silver_r2_key}.sha256.json").strip()
    catalog_rows = int(artifact["row_count"]) if artifact.get("row_count") is not None else None
    try:
        catalog_raw_keys = sorted(referenced_keys(artifact))
    except InvalidSourceKey:
        return {
            "status": "excluded",
            "enclave_r2_key": silver_r2_key,
            "family": family,
            "row_count": catalog_rows,
            "raw_r2_keys": [],
            "excluded_reason": "quarantine_unreviewed",
            "detail": "Invalid source key in enclave artifact metadata.",
        }
    catalog_sha = str(artifact.get("parquet_sha256") or "").strip().lower() or None
    catalog_md5 = str(artifact.get("parquet_md5") or "").strip().lower() or None
    catalog_bytes = (
        int(artifact["parquet_bytes"]) if artifact.get("parquet_bytes") is not None else None
    )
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
    tmp_dir = Path(tmp_dir_obj.name).resolve(strict=True)
    try:
        try:
            tmp_pq, enclave_receipt, actual_sha, actual_md5, actual_bytes = fetch_artifact(
                silver_r2_key=silver_r2_key,
                receipt_r2_key=receipt_r2_key,
                expected_size=catalog_bytes,
                expected_md5=catalog_md5,
                expected_sha256=catalog_sha,
                tmp_dir=tmp_dir,
                client=client,
                local_corpora_root=local_corpora_root,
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
            pf = open_parquet(tmp_pq)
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
        try:
            raw_r2_keys, raw_sha_map = _extract_receipt_raw_keys_and_shas(
                enclave_receipt,
                catalog_raw_keys=catalog_raw_keys,
                parquet_source_keys=parquet_source_keys,
            )
        except InvalidSourceKey:
            return {
                "status": "excluded",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "raw_r2_keys": catalog_raw_keys,
                "excluded_reason": "quarantine_unreviewed",
                "detail": "Invalid source key in enclave receipt metadata.",
            }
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

        def screen_sample() -> dict[str, Any] | None:
            # The same policy applies before and after any repair. A sample can show
            # a reason to refuse a file, but can never establish the right to publish it.
            excluded = {
                "status": "excluded",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "raw_r2_keys": raw_r2_keys,
            }
            declared = int(artifact.get("raw_r2_key_count") or 0)
            if (
                not raw_r2_keys
                or len(raw_r2_keys) < declared
                or (artifact.get("raw_r2_keys_truncated") and not declared)
            ):
                return {**excluded, "excluded_reason": "unreviewed_license"}
            pii_reasons: list[str] = []
            pii_cols: list[str] = []
            ssn_cols = _scan_sample_for_ssn_columns(sample_rows)
            for idx, rk in enumerate(raw_r2_keys):
                try:
                    rk_id = source_id(rk)
                except InvalidSourceKey:
                    return {**excluded, "excluded_reason": "quarantine_unreviewed"}
                record = resolve_source_catalog_entry(schema_lookup, rk_id)
                reason = promotion_block(rk, record, artifact, enclave_receipt)
                if reason:
                    return {**excluded, "excluded_reason": reason}
                result = has_individual_pii(
                    columns,
                    sample_rows=sample_rows if idx == 0 else None,
                    r2_key=rk,
                    source_group=source_group,
                    entity_grain="public_facility" if family == "geojson" else "voter_aggregate",
                    license_class=record["license_class"],
                    enforce_license_gate=True,
                )
                if result["has_pii"]:
                    pii_reasons.append(str(result["reason"]))
                    pii_cols.extend(result["pii_columns"])
                    ssn_cols.extend(result["ssn_columns"])
            if not pii_reasons and not ssn_cols:
                return None
            if ssn_cols and not any("ssn_values" in r for r in pii_reasons):
                pii_reasons.append(f"ssn_values:{','.join(ssn_cols[:5])}")
            return {
                **excluded,
                "excluded_reason": "individual_pii_detected",
                "detail": "; ".join(dict.fromkeys(pii_reasons))[:500],
                "pii_columns": list(dict.fromkeys(pii_cols))[:10],
                "ssn_columns": list(dict.fromkeys(ssn_cols))[:10],
            }

        sample_rows = _sample_parquet_rows(pf, DEFAULT_PROMOTE_SAMPLE_ROWS)
        if refusal := screen_sample():
            return refusal

        def _needs_reparse(reason: str, detail: Any) -> dict[str, Any]:
            return {
                "status": "needs_reparse",
                "enclave_r2_key": silver_r2_key,
                "family": family,
                "row_count": num_rows,
                "parquet_sha256": actual_sha,
                "raw_r2_keys": raw_r2_keys,
                "reason": reason,
                "detail": detail,
            }

        # Optional deterministic --repair-reparse pass (FL-19/NYC-22 headers, subtotal stripping,
        # CVR Unnamed:* fail-closed check, GeoJSON CRS reparse hook).
        orig_enclave_sha = actual_sha
        reparse_repair_tag = ""
        repaired_conservation: dict[str, Any] | None = None
        if repair_reparse:
            try:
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
            except ValueError as exc:
                if not str(exc).startswith("cvr_unnamed_requires_source_reparse:"):
                    raise
                return _needs_reparse(
                    "cvr_unnamed_requires_source_reparse", _redact_private_detail(str(exc))
                )
            if did_repair:
                reparse_repair_tag = repair_tag
                repaired_conservation = repair_cons
                actual_sha, actual_md5, actual_bytes = sha256_and_md5_file(tmp_pq)
                pf = open_parquet(tmp_pq)
                num_rows = int(pf.metadata.num_rows)
                columns = list(pf.schema_arrow.names)
                sample_rows = _sample_parquet_rows(pf, DEFAULT_PROMOTE_SAMPLE_ROWS)
                repaired_keys, _ = _extract_parquet_source_keys_and_shas(pf)
                if not set(repaired_keys) <= set(raw_r2_keys):
                    return _needs_reparse("changed_source_provenance", "Repair added source keys.")
                if refusal := screen_sample():
                    return refusal

        # Check needs_reparse triggers (headerless / NYC EDLevel / subtotals).
        reparse_hit = _check_tabular_needs_reparse(
            pf,
            silver_r2_key=silver_r2_key,
            raw_r2_keys=raw_r2_keys,
            family=family,
            sample_rows=sample_rows,
        )
        if reparse_hit is not None:
            return _needs_reparse(*reparse_hit)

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
            return _needs_reparse(
                "ring0_receipt_sanitization_failed", _redact_private_detail(str(exc))
            )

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
            return _needs_reparse(
                "parquet_data_private_path_leak",
                _redact_private_detail(
                    str(exc),
                    fallback=(
                        "Parquet data or audit payload contained a forbidden private path "
                        "or secret token (redacted)."
                    ),
                ),
            )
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
            return _needs_reparse("audit_public_p0_failure", p0_list[:5])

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
