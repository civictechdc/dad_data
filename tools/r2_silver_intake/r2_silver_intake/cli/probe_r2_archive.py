#!/usr/bin/env python3
"""Bounded 64 KiB R2 archive schema probe CLI delegating to ``companions.intake.schema_probe``."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import tempfile
from typing import Any

import httpx
import pandas as pd

from r2_silver_intake.cli import R2Client, load_r2_token
from r2_silver_intake.intake.oracle import lookup_mirror_quarantine_or_remap
from r2_silver_intake.intake.pii_policy import check_catalog_record_pii_gate
from r2_silver_intake.intake.registry import (
    SCHEMA_CATALOG_COLUMNS,
    default_adapter_specs,
    route_probe_record,
    should_suppress_remap_route,
)
from r2_silver_intake.intake.schema_probe import probe_manifest_entries, sanitize_preview_text
from r2_silver_intake.intake.writers import write_schema_catalog

_AUDIT_QUARANTINE_VERDICTS = frozenset(
    {
        "MISLABELED_STATE",
        "MISLABELED_CYCLE",
        "EMPTY_OR_CORRUPT",
        "PII_FOUND",
        "PII_REVIEW_REQUIRED",
        "OCR_REQUIRED",
    }
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Bounded 64 KiB schema profiler for R2 archives.")
    p.add_argument("--manifest", type=Path, required=True, help="JSON manifest or tier list file.")
    p.add_argument("--out", type=Path, required=True, help="Output schema_catalog.parquet path.")
    p.add_argument("--unmapped-json", type=Path, default=None, help="Optional cluster summary.")
    p.add_argument("--checkpoint", type=Path, default=None, help="Optional resumable JSONL log.")
    p.add_argument(
        "--existing-catalog",
        type=Path,
        default=None,
        help="Optional existing schema_catalog.parquet to reuse and union with new manifest keys.",
    )
    p.add_argument(
        "--recompute-routes",
        action="store_true",
        help=(
            "Re-evaluate quarantine_reason and Wave 5 adapter routes on existing catalog rows "
            "without re-fetching R2 object headers."
        ),
    )
    p.add_argument(
        "--audit-json",
        type=Path,
        default=None,
        help="Optional votedatabase_mirror_audit.json for extra fail-closed quarantine keys.",
    )
    p.add_argument(
        "--eavs-data-dir",
        type=Path,
        default=None,
        help="Optional local eavs_clc/data directory to reuse before hitting R2.",
    )
    p.add_argument(
        "--corpora-root",
        type=Path,
        default=None,
        help="Optional local corpora root containing eavs_big_harvests/ to reuse locally.",
    )
    p.add_argument("--env-file", type=Path, default=None, help="Optional .env holding R2 token.")
    p.add_argument("--workers", type=int, default=6, help="Bounded concurrent prefix peekers.")
    p.add_argument(
        "--max-rps",
        type=float,
        default=3.6,
        help="Max R2 REST v4 requests/sec (stay safely under Cloudflare 1,200 req/5min limit).",
    )
    p.add_argument("--limit", type=int, default=0, help="0 = all entries.")
    return p


def load_extra_quarantine_keys(audit_json_path: Path | None) -> dict[str, str]:
    """Extract fail-closed quarantine verdicts from a mirror audit JSON document."""
    if audit_json_path is None or not audit_json_path.is_file():
        return {}
    doc = json.loads(audit_json_path.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for section in ("adjudicated_critical_findings", "flagged_findings", "all_files"):
        for item in doc.get(section) or ():
            if not isinstance(item, dict):
                continue
            rk = str(item.get("r2_key") or "")
            verdict = str(item.get("adjudicated_verdict") or item.get("verdict") or "")
            if rk and verdict in _AUDIT_QUARANTINE_VERDICTS:
                out[rk] = verdict
    return out


def resolve_local_asset_path(
    r2_key: str,
    *,
    eavs_data_dir: Path | None,
    corpora_root: Path | None,
) -> Path | None:
    """Resolve an existing local file corresponding to an archived R2 key before downloading."""
    if corpora_root is not None and r2_key.startswith("raw/tier-bc-harvests/"):
        cand = corpora_root / "eavs_big_harvests" / r2_key.removeprefix("raw/tier-bc-harvests/")
        if cand.is_file():
            return cand
    if eavs_data_dir is not None and r2_key.startswith("raw/core-and-tier-a/"):
        cand = eavs_data_dir / r2_key.removeprefix("raw/core-and-tier-a/")
        if cand.is_file():
            return cand
    return None


def _fetch_r2_prefix_stream(
    client: Any,
    r2_key: str,
    max_bytes: int,
    *,
    http_client: httpx.Client | None = None,
    retries: int = 6,
) -> bytes:
    """Read at most ``max_bytes`` from a private R2 object without downloading the full payload."""
    if hasattr(client, "fetch_prefix_stream"):
        return client.fetch_prefix_stream(
            r2_key,
            max_bytes,
            http_client=http_client,
            retries=retries,
        )
    return R2Client.fetch_prefix_stream(
        client,
        r2_key,
        max_bytes,
        http_client=http_client,
        retries=retries,
    )


_INT_CATALOG_COLS: frozenset[str] = frozenset(
    {"stored_bytes", "raw_bytes", "header_row_index", "header_row_span", "col_count"}
)
_BOOL_CATALOG_COLS: frozenset[str] = frozenset({"has_bom"})


def _clean_catalog_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a catalog row mapping to exact ``SCHEMA_CATALOG_COLUMNS`` types."""
    out: dict[str, Any] = {}
    for col in SCHEMA_CATALOG_COLUMNS:
        val = row.get(col)
        is_na = val is None or (isinstance(val, float) and pd.isna(val)) or val is pd.NA
        if col in _INT_CATALOG_COLS:
            out[col] = 0 if is_na else int(val)
        elif col in _BOOL_CATALOG_COLS:
            out[col] = False if is_na else bool(val)
        else:
            default = "[]" if col in ("columns_json", "pii_columns_json") else ""
            out[col] = default if is_na else str(val)
    return out


def recompute_catalog_routes(
    rows: Sequence[Mapping[str, Any]],
    *,
    extra_quarantine_keys: Mapping[str, str] | None = None,
    enforce_license_gate: bool = True,
) -> list[dict[str, Any]]:
    """Re-evaluate Wave 5 routing, PII gate, and S1 remaps on catalog rows with zero R2 calls."""
    specs = default_adapter_specs(enforce_license_gate=enforce_license_gate)
    updated: list[dict[str, Any]] = []
    for raw_row in rows:
        row = _clean_catalog_row(raw_row)
        rk = row["r2_key"]
        low_rk = rk.lower()

        if low_rk.endswith((".odcs.json", ".odcs.json.gz")):
            row["detected_format"] = "control"
        elif low_rk.endswith((".gpkg", ".gpkg.gz")) and row["detected_format"] in (
            "",
            "sqlite",
            "gpkg",
        ):
            row["detected_format"] = "gpkg"
            if not row["vendor_hint"]:
                row["vendor_hint"] = "geopackage"
        elif row["detected_format"] == "xml" and "fvap_evag" in low_rk and not row["vendor_hint"]:
            row["vendor_hint"] = "fvap_evag_xml"
        elif row["detected_format"] == "json" and not row["vendor_hint"]:
            if "az_cdn" in low_rk:
                row["vendor_hint"] = "az_cdn_json"
            elif any(tok in low_rk for tok in ("ar_tally_enr/", "mo_tally_enr/")):
                row["vendor_hint"] = "tally_enr_json"
            elif "vt_electionresults/" in low_rk:
                row["vendor_hint"] = "vt_electionresults_json"

        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        cur_q = row["quarantine_reason"]
        if remap_dir is not None:
            if any(
                tok in cur_q.lower() for tok in ("pii", "ocr", "probe_error", "empty_or_corrupt")
            ):
                quarantine = cur_q
            elif extra_quarantine_keys and rk in extra_quarantine_keys:
                ext_q = str(extra_quarantine_keys[rk])
                quarantine = (
                    ext_q
                    if any(
                        tok in ext_q.lower()
                        for tok in ("pii", "ocr", "probe_error", "empty_or_corrupt")
                    )
                    else ""
                )
            else:
                quarantine = ""
        elif q_entry is not None:
            quarantine = q_entry[0]
        elif extra_quarantine_keys and rk in extra_quarantine_keys:
            quarantine = str(extra_quarantine_keys[rk])
        else:
            quarantine = cur_q
        row["quarantine_reason"] = sanitize_preview_text(quarantine)

        route_input: dict[str, object] = {
            "r2_key": rk,
            "source_group": row["source_group"],
            "detected_format": row["detected_format"],
            "license_class": row["license_class"],
            "quarantine_reason": row["quarantine_reason"],
            "vendor_hint": row["vendor_hint"],
            "header_row_span": row["header_row_span"],
            "columns_json": row["columns_json"],
            "pii_columns_json": row["pii_columns_json"],
            "remap_active": remap_dir is not None,
            "remap_route": (remap_dir.remap_route or "") if remap_dir is not None else "",
        }
        if should_suppress_remap_route(route_input):
            route_input["remap_route"] = ""
        pii_ok, _ = check_catalog_record_pii_gate(
            route_input, enforce_license_gate=enforce_license_gate
        )
        route_input["has_pii_columns"] = not pii_ok
        row["route"] = route_probe_record(
            route_input,
            specs=specs,
            enforce_license_gate=enforce_license_gate,
        )
        updated.append(row)
    return updated


def _is_skip_or_quarantine_route(route: str) -> bool:
    return route.startswith(("skip_", "quarantine_")) or route == "pdf_needs_ocr"


def _write_unmapped_summary(
    rows: Sequence[Mapping[str, Any]],
    route_counts: Mapping[str, int],
    unmapped_json: Path | None,
) -> None:
    if unmapped_json is None:
        return
    unmapped_clusters: Counter[tuple[str, str, str]] = Counter()
    for r in rows:
        route = str(r.get("route") or "")
        vhint = str(r.get("vendor_hint") or "")
        if route == "unmapped" or not vhint:
            if route in ("tabular", "json_enr", "json_tabular", "excel", "unmapped"):
                unmapped_clusters[
                    (route, str(r.get("detected_format") or ""), str(r.get("header_sig") or ""))
                ] += 1
    payload = {
        "total_probed": len(rows),
        "by_route": dict(sorted(route_counts.items())),
        "top_header_clusters": [
            {"route": k[0], "detected_format": k[1], "header_sig": k[2], "count": v}
            for k, v in unmapped_clusters.most_common(50)
        ],
    }
    unmapped_json.parent.mkdir(parents=True, exist_ok=True)
    unmapped_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _build_fetcher(
    entries: Sequence[Mapping[str, Any]],
    *,
    args: argparse.Namespace,
    client: Any,
    http_client: httpx.Client,
) -> Any:
    expected_sizes = {
        str(e.get("r2_key") or ""): int(e.get("bytes") or 0) for e in entries if isinstance(e, dict)
    }

    def _fetch_prefix(r2_key: str, nbytes: int) -> bytes:
        local_path = resolve_local_asset_path(
            r2_key,
            eavs_data_dir=args.eavs_data_dir,
            corpora_root=args.corpora_root,
        )
        if local_path is not None:
            exp_sz = expected_sizes.get(r2_key, 0)
            sz = local_path.stat().st_size
            if exp_sz <= 0 or sz == exp_sz:
                # For small ZIPs (<= 5 MiB) read full bytes so central directory parses cleanly.
                with local_path.open("rb") as fh:
                    head = fh.read(nbytes)
                if head[:4] == b"PK\x03\x04" and sz <= 5 * 1024 * 1024:
                    return local_path.read_bytes()
                return head
        return _fetch_r2_prefix_stream(
            client,
            r2_key,
            max_bytes=nbytes,
            http_client=http_client,
        )

    return _fetch_prefix


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    raw = json.loads(args.manifest.read_text(encoding="utf-8"))
    entries = (
        raw
        if isinstance(raw, list)
        else (raw.get("objects") or raw.get("files") or raw.get("entries") or [])
    )
    if args.limit > 0:
        entries = entries[: args.limit]
    extra_quarantine = load_extra_quarantine_keys(args.audit_json)
    workers = max(1, int(args.workers))

    if args.existing_catalog is not None:
        if not args.existing_catalog.is_file():
            raise FileNotFoundError(f"Existing schema catalog not found: {args.existing_catalog}")
        existing_df = pd.read_parquet(args.existing_catalog)
        existing_rows = [_clean_catalog_row(r) for r in existing_df.to_dict(orient="records")]
        prior_fmt_by_key = {r["r2_key"]: r["detected_format"] for r in existing_rows}
        if args.recompute_routes:
            existing_rows = recompute_catalog_routes(
                existing_rows, extra_quarantine_keys=extra_quarantine
            )
        reprobe_keys: set[str] = (
            {
                r["r2_key"]
                for r in existing_rows
                if prior_fmt_by_key.get(r["r2_key"]) == "skipped"
                and not _is_skip_or_quarantine_route(r["route"])
            }
            if args.recompute_routes
            else set()
        )
        existing_keys = {r["r2_key"] for r in existing_rows} - reprobe_keys
        new_entries = [
            e
            for e in entries
            if isinstance(e, dict) and str(e.get("r2_key") or "") not in existing_keys
        ]
        new_rows: list[dict[str, Any]] = []
        if new_entries:
            token = load_r2_token(env_file=args.env_file)
            client = R2Client(token=token, max_rps=float(args.max_rps))
            limits = httpx.Limits(
                max_connections=max(16, workers * 2),
                max_keepalive_connections=max(8, workers),
            )
            with (
                httpx.Client(limits=limits, timeout=20.0) as http_client,
                tempfile.TemporaryDirectory(prefix="probe_inc_") as tmp_dir,
            ):
                fetch_fn = _build_fetcher(
                    new_entries, args=args, client=client, http_client=http_client
                )
                tmp_out = Path(tmp_dir) / "new_catalog.parquet"
                new_df, _ = probe_manifest_entries(
                    new_entries,
                    fetch_sample_fn=fetch_fn,
                    out_parquet=tmp_out,
                    unmapped_json=None,
                    max_workers=workers,
                    checkpoint_jsonl=args.checkpoint,
                    extra_quarantine_keys=extra_quarantine,
                )
                new_rows = [_clean_catalog_row(r) for r in new_df.to_dict(orient="records")]
                if args.recompute_routes and new_rows:
                    new_rows = recompute_catalog_routes(
                        new_rows, extra_quarantine_keys=extra_quarantine
                    )

        merged_by_key: dict[str, dict[str, Any]] = {r["r2_key"]: r for r in existing_rows}
        for r in new_rows:
            merged_by_key[r["r2_key"]] = r
        merged_rows = [merged_by_key[k] for k in sorted(merged_by_key)]
        merged_df = (
            pd.DataFrame(merged_rows, columns=list(SCHEMA_CATALOG_COLUMNS))
            if merged_rows
            else pd.DataFrame(columns=list(SCHEMA_CATALOG_COLUMNS))
        )
        write_schema_catalog(merged_df, args.out)
        counts = dict(sorted(Counter(r["route"] for r in merged_rows).items()))
        _write_unmapped_summary(merged_rows, counts, args.unmapped_json)
        print(
            json.dumps(
                {
                    "out": str(args.out),
                    "existing_rows": len(existing_rows),
                    "new_probed_rows": len(new_rows),
                    "total_rows": len(merged_rows),
                    "recomputed_routes": bool(args.recompute_routes),
                    "route_counts": counts,
                },
                indent=2,
            )
        )
        return 0

    token = load_r2_token(env_file=args.env_file)
    client = R2Client(token=token, max_rps=float(args.max_rps))
    limits = httpx.Limits(
        max_connections=max(16, workers * 2),
        max_keepalive_connections=max(8, workers),
    )
    with httpx.Client(limits=limits, timeout=20.0) as http_client:
        fetch_fn = _build_fetcher(entries, args=args, client=client, http_client=http_client)
        df, counts = probe_manifest_entries(
            entries,
            fetch_sample_fn=fetch_fn,
            out_parquet=args.out,
            unmapped_json=args.unmapped_json,
            max_workers=workers,
            checkpoint_jsonl=args.checkpoint,
            extra_quarantine_keys=extra_quarantine,
        )
    if args.recompute_routes:
        rows = recompute_catalog_routes(
            df.to_dict(orient="records"), extra_quarantine_keys=extra_quarantine
        )
        recomp_df = (
            pd.DataFrame(rows, columns=list(SCHEMA_CATALOG_COLUMNS))
            if rows
            else pd.DataFrame(columns=list(SCHEMA_CATALOG_COLUMNS))
        )
        write_schema_catalog(recomp_df, args.out)
        counts = dict(sorted(Counter(r["route"] for r in rows).items()))
        _write_unmapped_summary(rows, counts, args.unmapped_json)
    print(json.dumps({"out": str(args.out), "route_counts": counts}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
