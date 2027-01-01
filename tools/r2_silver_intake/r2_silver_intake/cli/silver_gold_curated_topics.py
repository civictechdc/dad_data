"""CLI facade for the 7 zero-overlap curated non-PDF Silver-to-Gold DuckDB rollups.

Dependency tier: read-only ``R2Client`` + sibling curated builders. NEVER writes or uploads to R2;
stages deterministic <=5 MB ZSTD-3 Parquet mirrors into ``Path.home() / ".cache/dad-data-wave2b/"``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import json
import os
from pathlib import Path
import time
from typing import Any

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
)
from r2_silver_intake.cli.silver_gold_curated_builders_core import (
    CURATED_DUCKDB_MAX_TEMP_SIZE,
    CURATED_DUCKDB_MEMORY_LIMIT,
    build_ces_state_year,
    build_fl_evid_hourly_checkins,
    build_ga_rla_audit_summary,
    build_geojson_precinct_coverage,
    stream_geojson_precinct_coverage_from_r2,
)
from r2_silver_intake.cli.silver_gold_curated_builders_tally import (
    build_openelections_county_summary,
    build_state_precinct_turnout_excel,
    build_tx_2024_vtd_county_summary,
)
from r2_silver_intake.cli.silver_gold_curated_schemas import (
    CES_STATE_YEAR_R2_KEY,
    CURATED_EXCEL_GLOBS,
    CURATED_OPENELECTIONS_GLOBS,
    CURATED_TOPIC_SPECS,
    FL_EVID_5MIN_R2_KEY,
    FL_EVID_SQLITE_R2_KEY,
    GA_RLA_AUDIT_R2_KEY,
    TX_2024_VTD_R2_KEY,
    validate_curated_topic_parquet,
)
from r2_silver_intake.cli.silver_gold_rollup_io import _ensure_r2_cached, select_catalog_artifacts
from r2_silver_intake.io_utils import apply_default_file_mode

__all__ = [
    "CURATED_DUCKDB_MAX_TEMP_SIZE",
    "CURATED_DUCKDB_MEMORY_LIMIT",
    "CURATED_TOPIC_SPECS",
    "build_ces_state_year",
    "build_fl_evid_hourly_checkins",
    "build_ga_rla_audit_summary",
    "build_geojson_precinct_coverage",
    "build_openelections_county_summary",
    "build_state_precinct_turnout_excel",
    "build_tx_2024_vtd_county_summary",
    "main",
    "parse_args",
    "stream_geojson_precinct_coverage_from_r2",
    "validate_curated_topic_parquet",
]


def _make_readonly_r2_client_factory(
    *, account_id: str, bucket: str, env_file: Path | None
) -> Callable[[], R2Client]:
    holder: list[R2Client] = []

    def _get() -> R2Client:
        if not holder:
            resolved_env = env_file
            if resolved_env is None and os.environ.get("SPICYGOV_ENV_FILE"):
                resolved_env = Path(os.environ["SPICYGOV_ENV_FILE"])
            token = load_r2_token(env_var="R2_ADMIN_TOKEN", env_file=resolved_env)
            holder.append(R2Client(account_id=account_id, bucket=bucket, token=token))
        return holder[0]

    return _get


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build 7 zero-overlap curated non-PDF Silver-to-Gold Parquet mirrors locally."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path.home() / ".cache" / "dad-data-wave2b",
        help="Local directory for built <=5 MB Parquet mirrors (never uploaded to R2).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Optional local R2 read cache directory (defaults to <output-dir>/_r2_cache).",
    )
    parser.add_argument(
        "--topics",
        nargs="+",
        choices=sorted(CURATED_TOPIC_SPECS.keys()),
        default=None,
        help="Optional subset of curated topics to build (default: all 7).",
    )
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    parser.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    parser.add_argument("--geojson-workers", type=int, default=4)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    t0 = time.monotonic()
    args = parse_args(argv)
    out_dir: Path = args.output_dir
    cache_dir: Path = args.cache_dir or (out_dir / "_r2_cache")
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    selected_topics = set(args.topics or CURATED_TOPIC_SPECS.keys())

    client_factory = _make_readonly_r2_client_factory(
        account_id=args.account_id, bucket=args.bucket, env_file=args.env_file
    )
    cat_path = _ensure_r2_cached(
        "manifests/silver_catalog.v1.json",
        cache_dir / "silver_catalog.v1.json",
        client_factory=client_factory,
    )
    lin_path = _ensure_r2_cached(
        "manifests/silver_lineage.v1.json",
        cache_dir / "silver_lineage.v1.json",
        client_factory=client_factory,
    )
    catalog = json.loads(cat_path.read_text(encoding="utf-8"))
    lineage = json.loads(lin_path.read_text(encoding="utf-8"))
    curated = select_catalog_artifacts(
        catalog,
        lineage,
        curated_allowlist={
            "geojson": ("*.parquet",),
            "tar_bundle": CURATED_OPENELECTIONS_GLOBS,
            "excel": CURATED_EXCEL_GLOBS,
            "tabular": (
                "chunk_fl_evid_checkins_agg.parquet",
                "arch_tab_tier10_crm_tx_2024_general_vtds_*.parquet",
            ),
            "pre_normalized_parquets": (
                "*ces_state_year.parquet",
                "*ga_rla_audit_comparisons.parquet",
                "*fl_2012_2016_evid_5min_checkins.parquet",
            ),
        },
    )

    def _cache_key(r2_key: str) -> Path:
        return _ensure_r2_cached(r2_key, cache_dir / r2_key, client_factory=client_factory)

    artifacts: list[dict[str, Any]] = []
    if "silver_ces_state_year" in selected_topics:
        artifacts.append(
            build_ces_state_year(
                _cache_key(CES_STATE_YEAR_R2_KEY), out_dir / "silver_ces_state_year.parquet"
            )
        )
    if "silver_ga_rla_audit_summary" in selected_topics:
        artifacts.append(
            build_ga_rla_audit_summary(
                _cache_key(GA_RLA_AUDIT_R2_KEY), out_dir / "silver_ga_rla_audit_summary.parquet"
            )
        )
    if "silver_fl_evid_hourly_checkins" in selected_topics:
        artifacts.append(
            build_fl_evid_hourly_checkins(
                _cache_key(FL_EVID_5MIN_R2_KEY),
                _cache_key(FL_EVID_SQLITE_R2_KEY),
                out_dir / "silver_fl_evid_hourly_checkins.parquet",
            )
        )
    if "silver_openelections_county_summary" in selected_topics:
        oe_paths = [_cache_key(str(a["silver_r2_key"])) for a in curated["tar_bundle"]]
        artifacts.append(
            build_openelections_county_summary(
                oe_paths, out_dir / "silver_openelections_county_summary.parquet"
            )
        )
    if "silver_tx_2024_vtd_county_summary" in selected_topics:
        artifacts.append(
            build_tx_2024_vtd_county_summary(
                _cache_key(TX_2024_VTD_R2_KEY),
                out_dir / "silver_tx_2024_vtd_county_summary.parquet",
            )
        )
    if "silver_state_precinct_turnout_excel" in selected_topics:
        ex_paths = [_cache_key(str(a["silver_r2_key"])) for a in curated["excel"]]
        artifacts.append(
            build_state_precinct_turnout_excel(
                ex_paths, out_dir / "silver_state_precinct_turnout_excel.parquet"
            )
        )
    if "silver_geojson_precinct_coverage" in selected_topics:
        artifacts.append(
            stream_geojson_precinct_coverage_from_r2(
                curated["geojson"],
                client_factory=client_factory,
                checkpoint_path=cache_dir / "geojson_coverage_checkpoint.jsonl",
                out_path=out_dir / "silver_geojson_precinct_coverage.parquet",
                max_workers=args.geojson_workers,
            )
        )

    manifest = {
        "schema_version": "silver_gold_curated_topics_manifest.v1",
        "catalog_release_ordinal": int(catalog.get("release_ordinal") or 0),
        "elapsed_seconds": round(time.monotonic() - t0, 3),
        "artifacts": sorted(artifacts, key=lambda a: str(a["table_name"])),
    }
    assert_no_private_leaks(manifest, label="curated_topics_manifest.json")
    manifest_path = out_dir / "curated_topics_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    apply_default_file_mode(manifest_path)
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
