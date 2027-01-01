"""Check existing Parquet files for public indexing and write the index."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._h1_lineage import (
    _clean_str,
    _extract_lineage_provenance,
    _extract_pre_normalized_receipt_provenance,
    _load_lineage_index,
    _load_sibling_pre_normalized_receipt,
    _match_lineage_entry,
    _parse_catalog_columns,
    _sanitize_public_url_list,
)
from r2_silver_intake.cli._h1_sources import (
    _SHA256_LOWER_HEX_RE,
    DEFAULT_INDEX_SAMPLE_ROWS,
    _extract_parquet_source_keys_and_shas,
    _redact_private_detail,
    _sample_parquet_rows,
    _scan_sample_for_ssn_columns,
    _utc_now,
)
from r2_silver_intake.cli._ring0_clearance import catalog_by_key, promotion_block, referenced_keys
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    is_silver_namespace_key,
    source_id,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
)
from r2_silver_intake.cli.k11_disclosure_audit import (
    DEFAULT_K11_MAX_SCAN_BYTES,
    DEFAULT_K11_THRESHOLD,
    audit_k11_small_cell_disclosure,
)
from r2_silver_intake.intake.pii_policy import (
    has_individual_pii,
    is_path_hard_blocked,
)
from r2_silver_intake.io_utils import write_text_atomic

PRE_NORMALIZED_SCHEMA_VERSION = "eavs_pre_normalized_parquets.v1"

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
    """Delegate ``k >= 11`` disclosure audit (direct, strata, remainders, rounded rates)."""
    eff_max_bytes = DEFAULT_K11_MAX_SCAN_BYTES if max_scan_bytes is None else max_scan_bytes
    return audit_k11_small_cell_disclosure(
        pf,
        parquet_bytes=parquet_bytes,
        threshold=threshold,
        max_scan_bytes=eff_max_bytes,
        require_verifiable_counts=require_verifiable_counts,
    )


def _evaluate_one_pre_normalized(
    *,
    record: Mapping[str, Any],
    corpora_root: Path | None,
    client: R2Client | None,
    lineage_index: Mapping[str, Any] | None = None,
    schema_lookup: Mapping[str, Mapping[str, Any]] | None = None,
    bucket: str = DEFAULT_RAW_BUCKET,
    open_parquet: Callable[..., pq.ParquetFile] = pq.ParquetFile,
    max_scan_bytes: int = DEFAULT_K11_MAX_SCAN_BYTES,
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

    if not rk or is_silver_namespace_key(rk):
        return {
            "status": "excluded",
            "r2_key": rk,
            "source_group": sg,
            "reason": "invalid_pre_normalized_prefix",
            "detail": "Key belongs to silver/ or silver_private/ namespace.",
        }

    def refuse(reason: str) -> dict[str, Any]:
        return {"status": "excluded", "r2_key": rk, "source_group": sg, "reason": reason}

    is_pre_agg = _is_pre_agg_public_summary(rk)
    try:
        source_id(rk)
    except InvalidSourceKey:
        return refuse("quarantine_unreviewed")
    pre_path_block = is_path_hard_blocked(rk, sg, allowlist_key=rk, columns=catalog_cols)
    if pre_path_block is not None and not is_pre_agg:
        return {
            "status": "excluded",
            "r2_key": rk,
            "source_group": sg,
            "reason": "hard_block_path_individual_grain",
            "detail": pre_path_block,
        }
    if issue := promotion_block(rk, record, allow_hard_blocked_path=is_pre_agg):
        return refuse(issue)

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
            pf = open_parquet(inspect_path)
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
        is_hard_blocked_pre_agg = post_path_block is not None and is_pre_agg
        pii_res = has_individual_pii(
            columns,
            sample_rows=sample_rows,
            r2_key="" if is_hard_blocked_pre_agg else rk,
            source_group="" if is_hard_blocked_pre_agg else sg,
            license_class=license_class,
            enforce_license_gate=True,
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
        needs_k11_check = is_hard_blocked_pre_agg or _is_k11_disclosure_key(rk)
        if needs_k11_check:
            ok_k11, k11_reason, k11_detail = _check_k11_small_cell_disclosure(
                pf,
                parquet_bytes=pq_bytes,
                threshold=DEFAULT_K11_THRESHOLD,
                max_scan_bytes=min(max_scan_bytes, DEFAULT_K11_MAX_SCAN_BYTES),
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

        file_sources, _ = _extract_parquet_source_keys_and_shas(pf)
        try:
            ref_keys = referenced_keys(sibling_rec, lineage_match)
        except InvalidSourceKey:
            return refuse("quarantine_unreviewed")
        merged_raw_keys = sorted(
            set(rec_prov["raw_r2_keys"])
            | set(lin_prov["raw_r2_keys"])
            | ref_keys
            | set(file_sources)
        )
        if issue := promotion_block(
            rk, record, sibling_rec, lineage_match, allow_hard_blocked_path=is_pre_agg
        ):
            return refuse(issue)
        for source in merged_raw_keys:
            try:
                src_record = (schema_lookup or {}).get(source_id(source))
            except InvalidSourceKey:
                return refuse("quarantine_unreviewed")
            if issue := promotion_block(source, src_record):
                return refuse(issue)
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
    open_parquet: Callable[..., pq.ParquetFile] = pq.ParquetFile,
    max_scan_bytes: int = DEFAULT_K11_MAX_SCAN_BYTES,
    workers: int = 4,
    limit: int | None = None,
    include_companions_cache_live: bool = False,
) -> dict[str, Any]:
    """Index ``skip_already_parquet`` objects under fail-closed PII, k>=11 & provenance gates."""
    lookup = catalog_by_key(pd.read_parquet(schema_catalog_path).to_dict(orient="records"))
    lineage_index = _load_lineage_index(lineage_json_path)
    candidates = [
        row
        for key, row in lookup.items()
        if row.get("route") == "skip_already_parquet" and key.endswith(".parquet")
    ]
    seen_keys = set(lookup)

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

    def evaluate(record: Mapping[str, Any]) -> dict[str, Any]:
        return _evaluate_one_pre_normalized(
            record=record,
            corpora_root=corpora_root,
            client=client,
            lineage_index=lineage_index,
            schema_lookup=lookup,
            bucket=bucket,
            open_parquet=open_parquet,
            max_scan_bytes=max_scan_bytes,
        )

    if len(candidates) <= 1 or workers <= 1:
        outcomes = [evaluate(rec) for rec in candidates]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(candidates))) as pool:
            outcomes = list(pool.map(evaluate, candidates))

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
