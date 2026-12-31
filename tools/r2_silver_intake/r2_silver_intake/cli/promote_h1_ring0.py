#!/usr/bin/env python3
"""W5-H1 Zero-Reparse Enclave Promoter & Pre-Normalized Parquet Ring-0 Unifier.

Provides two auditable, fail-closed subcommands:
1. ``promote-enclave``: Inspects ``silver_private_catalog.v1.json`` artifacts, excludes
   superseded P.L. 94-171 geo headers, hard-blocked individual voter/filer paths, and
   capped NY Socrata finance duplicates, requires public clearance for every raw source,
   screens bounded samples for individual PII / SSNs,
   routes headerless / subtotal-polluted / public-P0-failing artifacts to ``needs_reparse``,
   gap-tags legitimate Socrata 1,000-row and ArcGIS 2,000-row transfer caps, and stages
   verified zero-PII artifacts + sanitized Ring-0 ``silver_receipt.v2`` files under
   ``<out-stage>/silver/v1/<family>/``.
2. ``index-pre-normalized``: Indexes ``route == "skip_already_parquet"`` Parquets from
   ``schema_catalog.parquet`` (reusing verified local corpora files before touching R2),
   enforces license, PII, hard-path, and ``k >= 11`` small-cell disclosure gates, and
   emits ``eavs_pre_normalized_parquets.v1`` for Ring-0 catalog unification.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from typing import Any

import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
)
from r2_silver_intake.cli._h1_compaction import _compact_homogeneous_series
from r2_silver_intake.cli._h1_enclave import _evaluate_one_enclave_artifact
from r2_silver_intake.cli._h1_lineage import _load_lineage_index as _load_lineage_index
from r2_silver_intake.cli._h1_lineage import _match_lineage_entry as _match_lineage_entry
from r2_silver_intake.cli._h1_pre_normalized import (
    PRE_NORMALIZED_SCHEMA_VERSION as PRE_NORMALIZED_SCHEMA_VERSION,
)
from r2_silver_intake.cli._h1_pre_normalized import (
    _check_k11_small_cell_disclosure as _check_k11_small_cell_disclosure,
)
from r2_silver_intake.cli._h1_pre_normalized import (
    _evaluate_one_pre_normalized as _evaluate_one_pre_normalized,
)
from r2_silver_intake.cli._h1_pre_normalized import index_pre_normalized_parquets
from r2_silver_intake.cli._h1_reparse import _attempt_reparse_repair as _attempt_reparse_repair
from r2_silver_intake.cli._h1_reparse import _default_cvr_reparse_fn as _default_cvr_reparse_fn
from r2_silver_intake.cli._h1_reparse import (
    _default_geojson_reparse_fn as _default_geojson_reparse_fn,
)
from r2_silver_intake.cli._h1_sources import PROMOTER_VERSION as PROMOTER_VERSION
from r2_silver_intake.cli._h1_sources import (
    _fetch_enclave_artifact_to_temp,
    _load_schema_catalog_lookup,
    _utc_now,
)
from r2_silver_intake.cli._h1_sources import (
    _is_harvest_summary_scraper_log as _is_harvest_summary_scraper_log,
)
from r2_silver_intake.cli._h1_sources import _scrub_private_values as _scrub_private_values
from r2_silver_intake.io_utils import write_text_atomic

H1_REPORT_SCHEMA_VERSION = "eavs_h1_promotion_report.v1"
H1_NEEDS_REPARSE_SCHEMA_VERSION = "eavs_h1_needs_reparse.v1"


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
    fetch_artifact: Callable[
        ..., tuple[Path, dict[str, Any], str, str, int]
    ] = _fetch_enclave_artifact_to_temp,
    open_parquet: Callable[..., pq.ParquetFile] = pq.ParquetFile,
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

    def evaluate(item: tuple[str, Mapping[str, Any], str]) -> dict[str, Any]:
        family, artifact, target = item
        return _evaluate_one_enclave_artifact(
            family=family,
            artifact=artifact,
            target_filename=target,
            schema_catalog_path=schema_catalog_path,
            schema_lookup=schema_lookup,
            out_stage=out_stage,
            client=client,
            local_corpora_root=local_corpora_root,
            bucket=bucket,
            repair_reparse=repair_reparse,
            cvr_reparse_fn=cvr_reparse_fn,
            geojson_reparse_fn=geojson_reparse_fn,
            fetch_artifact=fetch_artifact,
            open_parquet=open_parquet,
        )

    if len(work_items) <= 1 or workers <= 1:
        results = [evaluate(item) for item in work_items]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(work_items))) as pool:
            results = list(pool.map(evaluate, work_items))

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
        help="Stage licensed, reviewed enclave Parquets after public data checks.",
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
            "CVR Unnamed:* fail-closed check) before public P0 audit gating."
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


def main(
    argv: Sequence[str] | None = None, *, client_factory: Callable[..., R2Client] = _build_client
) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "promote-enclave":
        client: R2Client | None = None
        if args.live or args.local_corpora_root is None:
            client = client_factory(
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
            client = client_factory(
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
