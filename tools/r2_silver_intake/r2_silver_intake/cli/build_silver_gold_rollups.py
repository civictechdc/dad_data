"""Offline-first Silver-to-Gold DuckDB rollup CLI facade with 10 fail-closed gates.

Dependency tier 4: re-exports modular sibling helpers and hosts CLI orchestration entrypoints.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any

import duckdb
from loguru import logger

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
)
from r2_silver_intake.cli.silver_gold_rollup_cvr import (
    _build_cvr_rollups,
    _load_benchmark_tables,
)
from r2_silver_intake.cli.silver_gold_rollup_enr_cov import (
    _build_coverage_rollup,
    _build_enr_rollup,
    _build_pdf_summary_agg,
)
from r2_silver_intake.cli.silver_gold_rollup_gates import (
    validate_rollups_and_gates as _validate_rollups_and_gates,
)
from r2_silver_intake.cli.silver_gold_rollup_guards import (
    CVR_FORENSICS_PK,
    DEFAULT_MIN_CELL_K,
    VALID_SUPPRESSION_REASONS,
    _apply_k11_and_complementary_suppression,
    _map_enr_vote_type,
    _map_voting_method_group,
    _normalize_token_boundaries,
    _top_of_ticket_priority,
    is_pdf_summary_parquet_key,
    is_pdf_tables_parquet_key,
    is_private_enclave_r2_key,
    mask_writein_votes_k11,
    validate_gate_06_k11_and_complementary_suppression,
    validate_gate_09_private_enclave_and_nationscape,
)
from r2_silver_intake.cli.silver_gold_rollup_io import (
    _configure_duckdb,
    _ensure_r2_cached,
    _fetch_bytes_url,
    _write_table_deterministic,
    select_catalog_artifacts,
)
from r2_silver_intake.cli.silver_gold_rollup_io import (
    ensure_benchmarks as _ensure_benchmarks,
)
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    BENCHMARK_TABLE_NAMES,
    COVERAGE_FILENAME,
    COVERAGE_SCHEMA,
    COVERAGE_TABLE,
    CVR_BALLOT_METHOD_FILENAME,
    CVR_BALLOT_METHOD_SCHEMA,
    CVR_BALLOT_METHOD_TABLE,
    CVR_FORENSICS_FILENAME,
    CVR_FORENSICS_SCHEMA,
    CVR_FORENSICS_TABLE,
    DEFAULT_BENCHMARK_BASE_URL,
    DEFAULT_BENCHMARK_CATALOG_URL,
    DEFAULT_BENCHMARK_USER_AGENT,
    ENR_BALLOT_MODE_FILENAME,
    ENR_BALLOT_MODE_SCHEMA,
    ENR_BALLOT_MODE_TABLE,
    MAX_CANARY_PARQUET_BYTES,
    MAX_FULL_PARQUET_BYTES,
    MIN_CATALOG_RELEASE_ORDINAL,
    MIRROR_KEY_RE,
    TABLE_SPECS,
    RollupGateError,
)
from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.io_utils import apply_default_file_mode

__all__ = [
    "BENCHMARK_TABLE_NAMES",
    "COVERAGE_FILENAME",
    "COVERAGE_SCHEMA",
    "COVERAGE_TABLE",
    "CVR_BALLOT_METHOD_FILENAME",
    "CVR_BALLOT_METHOD_SCHEMA",
    "CVR_BALLOT_METHOD_TABLE",
    "CVR_FORENSICS_FILENAME",
    "CVR_FORENSICS_PK",
    "CVR_FORENSICS_SCHEMA",
    "CVR_FORENSICS_TABLE",
    "DEFAULT_BENCHMARK_USER_AGENT",
    "DEFAULT_MIN_CELL_K",
    "ENR_BALLOT_MODE_FILENAME",
    "ENR_BALLOT_MODE_SCHEMA",
    "ENR_BALLOT_MODE_TABLE",
    "MAX_CANARY_PARQUET_BYTES",
    "MAX_FULL_PARQUET_BYTES",
    "MIRROR_KEY_RE",
    "RollupGateError",
    "TABLE_SPECS",
    "VALID_SUPPRESSION_REASONS",
    "_apply_k11_and_complementary_suppression",
    "_fetch_bytes_url",
    "_map_enr_vote_type",
    "_map_voting_method_group",
    "_normalize_token_boundaries",
    "_top_of_ticket_priority",
    "build_rollups_from_local_files",
    "ensure_benchmarks",
    "is_pdf_summary_parquet_key",
    "is_pdf_tables_parquet_key",
    "is_private_enclave_r2_key",
    "main",
    "mask_writein_votes_k11",
    "parse_args",
    "select_catalog_artifacts",
    "sha256_and_md5_file",
    "validate_gate_06_k11_and_complementary_suppression",
    "validate_gate_09_private_enclave_and_nationscape",
    "validate_rollups_and_gates",
]


def ensure_benchmarks(
    cache_dir: Path,
    *,
    benchmark_dir: Path | None = None,
    catalog_url: str = DEFAULT_BENCHMARK_CATALOG_URL,
    base_url: str = DEFAULT_BENCHMARK_BASE_URL,
    fetcher: Callable[..., bytes] | None = None,
) -> dict[str, Path]:
    """Resolve and SHA-256 verify benchmark Parquets with optional injected ``fetcher``."""
    return _ensure_benchmarks(
        cache_dir,
        benchmark_dir=benchmark_dir,
        catalog_url=catalog_url,
        base_url=base_url,
        fetcher=fetcher if fetcher is not None else _fetch_bytes_url,
    )


def validate_rollups_and_gates(
    stage_dir: Path,
    manifest: Mapping[str, Any],
    *,
    build_metrics: Mapping[str, Any],
    canary_targets: bool = False,
    max_full_parquet_bytes: int | None = None,
    max_canary_parquet_bytes: int | None = None,
    max_election_year: int | None = None,
    allow_legacy_reporting_columns: bool = False,
) -> dict[str, dict[str, Any]]:
    """Run all 10 fail-closed gates on staged Parquets and manifest."""
    return _validate_rollups_and_gates(
        stage_dir,
        manifest,
        build_metrics=build_metrics,
        canary_targets=canary_targets,
        max_full_parquet_bytes=(
            MAX_FULL_PARQUET_BYTES if max_full_parquet_bytes is None else max_full_parquet_bytes
        ),
        max_canary_parquet_bytes=(
            MAX_CANARY_PARQUET_BYTES
            if max_canary_parquet_bytes is None
            else max_canary_parquet_bytes
        ),
        max_election_year=max_election_year,
        allow_legacy_reporting_columns=allow_legacy_reporting_columns,
    )


def build_rollups_from_local_files(
    *,
    cvr_files: Sequence[tuple[str, Path]],
    enr_files: Sequence[Path],
    pdf_summary_files: Sequence[Path],
    benchmark_paths: Mapping[str, Path],
    mirror_stage_dir: Path,
    canary_targets: bool = False,
    input_silver_r2_keys: Sequence[str] = (),
    catalog_release_ordinal: int = MIN_CATALOG_RELEASE_ORDINAL,
    max_election_year: int | None = None,
) -> dict[str, Any]:
    """Build all 4 Tier-C mirror Parquets locally, run all 10 gates, and write manifest."""
    t0 = time.monotonic()
    mirror_stage_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="silver_gold_duckdb_") as spill_td:
        con = duckdb.connect(database=":memory:")
        try:
            _configure_duckdb(con, temp_directory=Path(spill_td))
            bench_metrics = _load_benchmark_tables(con, benchmark_paths)
            forensics_tbl, methods_tbl, cvr_metrics = _build_cvr_rollups(
                con, cvr_files, max_election_year=max_election_year
            )
            enr_tbl, enr_metrics = _build_enr_rollup(
                con, enr_files, max_election_year=max_election_year
            )
            pdf_rows, pdf_metrics = _build_pdf_summary_agg(
                con, pdf_summary_files, max_election_year=max_election_year
            )
            coverage_tbl = _build_coverage_rollup(forensics_tbl, enr_tbl, pdf_rows)
        finally:
            con.close()

    tables = {
        CVR_FORENSICS_TABLE: forensics_tbl,
        CVR_BALLOT_METHOD_TABLE: methods_tbl,
        ENR_BALLOT_MODE_TABLE: enr_tbl,
        COVERAGE_TABLE: coverage_tbl,
    }
    artifacts: list[dict[str, Any]] = []
    for tname, fname, schema, _ in TABLE_SPECS:
        out_path = mirror_stage_dir / fname
        _write_table_deterministic(tables[tname], out_path, schema)
        sha_hex, md5_hex, size_bytes = sha256_and_md5_file(out_path)
        artifacts.append(
            {
                "table_name": tname,
                "filename": fname,
                "sha256": sha_hex,
                "md5": md5_hex,
                "size_bytes": size_bytes,
                "row_count": int(tables[tname].num_rows),
                "mirror_key": f"raw/dad_data_mirrors/{sha_hex}/{fname}",
            }
        )

    build_metrics: dict[str, Any] = {
        "benchmarks": bench_metrics,
        **cvr_metrics,
        **enr_metrics,
        **pdf_metrics,
        "input_silver_r2_keys": sorted(str(k) for k in input_silver_r2_keys),
        "determinism_mismatches": [],
    }
    # A reader could subtract visible counties from either total to recover a hidden count.
    persisted_metrics = dict(build_metrics)
    if build_metrics["rcv_k11_masked"]:
        persisted_metrics["rcv_rank1_raw_votes"] = None
        persisted_metrics["rcv_rank1_retained_votes"] = None
    manifest: dict[str, Any] = {
        "schema_version": "silver_gold_mirror_manifest.v1",
        "catalog_release_ordinal": int(catalog_release_ordinal),
        "canary_targets": bool(canary_targets),
        "artifacts": artifacts,
        "metrics": persisted_metrics,
    }
    gates_report = validate_rollups_and_gates(
        mirror_stage_dir,
        manifest,
        build_metrics=build_metrics,
        canary_targets=canary_targets,
        max_election_year=max_election_year,
    )
    manifest["gates_report"] = gates_report
    manifest["elapsed_seconds"] = round(time.monotonic() - t0, 3)

    assert_no_private_leaks(manifest, label="mirror_manifest.json")
    manifest_path = mirror_stage_dir / "mirror_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    apply_default_file_mode(manifest_path)
    return manifest


def _upload_and_verify_mirrors(
    client: R2Client,
    stage_dir: Path,
    manifest: Mapping[str, Any],
) -> None:
    for art in manifest["artifacts"]:
        fname = str(art["filename"])
        mkey = str(art["mirror_key"])
        if not MIRROR_KEY_RE.fullmatch(mkey):
            raise ValueError(f"Refusing invalid mirror_key upload: {mkey!r}")
        src = stage_dir / fname
        sha_hex, md5_hex, size_bytes = client.put_file(
            mkey, src, content_type="application/octet-stream"
        )
        verify = client.stream_verify_object(mkey, expected_size=size_bytes, expected_etag=md5_hex)
        if verify.sha256.lower() != sha_hex.lower():
            raise ValueError(
                f"R2 readback SHA-256 mismatch for {mkey}: expected {sha_hex}, got {verify.sha256}"
            )
        logger.info(f"Uploaded and verified {mkey} ({size_bytes} bytes)")


def _make_r2_client_factory(*, account_id: str, bucket: str, env_file: Path | None) -> Any:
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
        description="Build offline-first Silver-to-Gold DuckDB rollups with 10 fail-closed gates."
    )
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--mirror-stage-dir", type=Path, required=True)
    parser.add_argument("--benchmark-dir", type=Path, default=None)
    parser.add_argument("--canary-targets", action="store_true")
    parser.add_argument("--upload-mirrors", action="store_true")
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    parser.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    cache_dir: Path = args.cache_dir
    mirror_stage_dir: Path = args.mirror_stage_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(cache_dir)

    client_factory = _make_r2_client_factory(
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

    selected = select_catalog_artifacts(catalog, lineage, canary_targets=args.canary_targets)
    input_keys: list[str] = []
    cvr_files: list[tuple[str, Path]] = []
    enr_files: list[Path] = []
    pdf_files: list[Path] = []

    for fam, target_list in (
        ("cvr_canonical", cvr_files),
        ("enr", enr_files),
        ("pdf_reports", pdf_files),
    ):
        for art in selected[fam]:
            sk = str(art["silver_r2_key"])
            input_keys.append(sk)
            local = _ensure_r2_cached(
                sk,
                cache_dir / sk,
                client_factory=client_factory,
                expected_size=(
                    int(art["parquet_bytes"]) if art.get("parquet_bytes") is not None else None
                ),
                expected_etag=str(art.get("parquet_md5") or "") or None,
                expected_sha256=str(art.get("parquet_sha256") or "") or None,
            )
            if fam == "cvr_canonical":
                cvr_files.append((sk, local))
            else:
                target_list.append(local)

    benchmark_paths = ensure_benchmarks(cache_dir, benchmark_dir=args.benchmark_dir)
    manifest = build_rollups_from_local_files(
        cvr_files=cvr_files,
        enr_files=enr_files,
        pdf_summary_files=pdf_files,
        benchmark_paths=benchmark_paths,
        mirror_stage_dir=mirror_stage_dir,
        canary_targets=args.canary_targets,
        input_silver_r2_keys=input_keys,
        catalog_release_ordinal=int(catalog.get("release_ordinal") or 0),
    )

    if args.upload_mirrors:
        _upload_and_verify_mirrors(client_factory(), mirror_stage_dir, manifest)

    print(
        json.dumps(
            {
                "status": "ok",
                "canary_targets": args.canary_targets,
                "elapsed_seconds": manifest["elapsed_seconds"],
                "artifacts": manifest["artifacts"],
                "gates_passed": sum(
                    1 for g in manifest["gates_report"].values() if g.get("passed")
                ),
                "gates_total": len(manifest["gates_report"]),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
