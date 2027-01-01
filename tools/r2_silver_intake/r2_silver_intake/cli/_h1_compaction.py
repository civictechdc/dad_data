"""Compact approved homogeneous Silver series and audit the combined files."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    MAX_SINGLE_PUT_BYTES,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._h1_sources import (
    DEFAULT_COMPACT_MAX_BYTES,
    PROMOTER_VERSION,
    _write_sanitized_ring0_receipt,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    audit_silver_directory,
)
from r2_silver_intake.common import receipt_path_for

_COMPACTABLE_SERIES_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("media_nyt_precinct", re.compile(r"media_nyt_precinct", re.IGNORECASE)),
    ("rdh_list", re.compile(r"rdh_list", re.IGNORECASE)),
)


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
            td_path = Path(td).resolve(strict=True)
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
