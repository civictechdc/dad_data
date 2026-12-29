"""Offline streaming DuckDB builder for compact federated Gold mirror Parquets.

Dependency tier: stdlib + DuckDB + PyArrow + sibling schema/query modules (zero R2 uploads).
Resolves single-file ``location`` or sharded ``members[].path`` from ``spicygov`` DDK catalogs,
enforces bounded DuckDB resources, explicit SQL residual predicates, ``<= 5 MB`` output ceilings,
fail-closed forbidden-dataset guards, and zero-PII schema gates.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any
from urllib.parse import urljoin
import urllib.request

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

try:
    from r2_silver_intake.cli import federated_rollup_queries as _Q
    from r2_silver_intake.cli import federated_rollup_schemas as _S
except ModuleNotFoundError:  # pragma: no cover - direct CLI execution fallback
    import federated_rollup_queries as _Q  # type: ignore[no-redef]
    import federated_rollup_schemas as _S  # type: ignore[no-redef]

DEFAULT_OUTPUT_DIR = _S.DEFAULT_OUTPUT_DIR
DEFAULT_SPICYGOV_BASE_URL = _S.DEFAULT_SPICYGOV_BASE_URL
DEFAULT_SPICYGOV_CURRENT_URL = _S.DEFAULT_SPICYGOV_CURRENT_URL
DEFAULT_USER_AGENT = _S.DEFAULT_USER_AGENT
FEC_MIRROR_FILENAME = _S.FEC_MIRROR_FILENAME
FEC_MIRROR_NAME = _S.FEC_MIRROR_NAME
FJC_MIRROR_FILENAME = _S.FJC_MIRROR_FILENAME
FJC_MIRROR_NAME = _S.FJC_MIRROR_NAME
IRS_MIRROR_FILENAME = _S.IRS_MIRROR_FILENAME
IRS_MIRROR_NAME = _S.IRS_MIRROR_NAME
MAX_MIRROR_PARQUET_BYTES = _S.MAX_MIRROR_PARQUET_BYTES
FederatedRollupError = _S.FederatedRollupError
MirrorArtifact = _S.MirrorArtifact


def fetch_url_bytes(url: str, *, user_agent: str = DEFAULT_USER_AGENT) -> bytes:
    """Fetch raw bytes over HTTPS with an explicit User-Agent header."""
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def load_spicygov_catalog(
    *,
    current_url: str = DEFAULT_SPICYGOV_CURRENT_URL,
    base_url: str = DEFAULT_SPICYGOV_BASE_URL,
    fetcher: Callable[[str], bytes] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Load the live ``spicygov`` ``current.json`` pointer and its pinned ``catalog.ddk.json``."""
    fetch = fetcher if fetcher is not None else fetch_url_bytes
    current = json.loads(fetch(current_url).decode("utf-8"))
    release_id = str(current.get("release_id") or "").strip()
    rel_key = str((current.get("release_manifest") or {}).get("remote_key") or "").strip()
    if not rel_key:
        raise FederatedRollupError(f"Missing release_manifest.remote_key in {current_url}")
    cat_key = rel_key.rsplit("/", 1)[0] + "/catalog.ddk.json"
    cat_url = urljoin(base_url.rstrip("/") + "/", cat_key.lstrip("/"))
    return release_id, json.loads(fetch(cat_url).decode("utf-8"))


def resolve_dataset_paths(
    catalog: Mapping[str, Any],
    dataset_slug: str,
    *,
    base_url: str = DEFAULT_SPICYGOV_BASE_URL,
) -> list[str]:
    """Resolve single-file ``location`` or sharded ``members[].path`` for ``dataset_slug``."""
    slug = dataset_slug.strip()
    if slug in _S.FORBIDDEN_UPSTREAM_DATASETS:
        raise FederatedRollupError(
            f"Refusing forbidden upstream dataset {slug!r} "
            "(PII/oversized/noncommercial isolation policy)."
        )
    versions = catalog.get("versions") or []
    reps = catalog.get("representations") or []
    matching = [
        v for v in versions if isinstance(v, Mapping) and str(v.get("dataset") or "") == slug
    ]
    if not matching:
        raise FederatedRollupError(f"Dataset {slug!r} not found in catalog versions.")
    version_id = str(matching[-1].get("id") or "")
    rep = next(
        (r for r in reps if isinstance(r, Mapping) and str(r.get("version") or "") == version_id),
        None,
    )
    if rep is None:
        raise FederatedRollupError(f"Representation for {slug!r} ({version_id!r}) not found.")
    members = rep.get("members") or []
    if members:
        out: list[str] = []
        for idx, member in enumerate(members):
            raw = str(member.get("path") or "").strip() if isinstance(member, Mapping) else ""
            if not raw:
                raise FederatedRollupError(f"Sharded dataset {slug!r} member[{idx}] missing path.")
            out.append(
                raw
                if raw.startswith(("http://", "https://"))
                else urljoin(base_url.rstrip("/") + "/", raw.lstrip("/"))
            )
        return out
    location = str(rep.get("location") or "").strip()
    if not location or location.rstrip("/") == base_url.rstrip("/"):
        raise FederatedRollupError(
            f"Dataset {slug!r} has bare/empty location {location!r} with no members[]."
        )
    return [location]


def open_duckdb(
    *,
    temp_dir: Path,
    user_agent: str = DEFAULT_USER_AGENT,
) -> duckdb.DuckDBPyConnection:
    """Open in-memory DuckDB with explicit ``custom_user_agent`` and resource bounds."""
    con = duckdb.connect(":memory:", config={"custom_user_agent": user_agent})
    configure_duckdb(con, temp_dir=temp_dir)
    return con


def configure_duckdb(con: duckdb.DuckDBPyConnection, *, temp_dir: Path) -> None:
    """Apply mandatory bounded-RAM, single-thread, non-order-preserving DuckDB pragmas."""
    con.execute(
        f"SET memory_limit={_Q.sql_quote(_S.DUCKDB_MEMORY_LIMIT)};"
        "SET threads=1;"
        "SET preserve_insertion_order=false;"
        f"SET max_temp_directory_size={_Q.sql_quote(_S.DUCKDB_MAX_TEMP_SIZE)};"
        f"SET temp_directory={_Q.sql_quote(str(temp_dir.resolve()))};"
    )


def _sha256_and_md5(path: Path) -> tuple[str, str, int]:
    h256, hmd5, size = hashlib.sha256(), hashlib.md5(), 0
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            h256.update(chunk)
            hmd5.update(chunk)
            size += len(chunk)
    return h256.hexdigest(), hmd5.hexdigest(), size


def write_verified_mirror(
    table: pa.Table,
    *,
    table_name: str,
    filename: str,
    schema: pa.Schema,
    primary_key: Sequence[str],
    output_dir: Path,
    inputs_read: Sequence[str],
    max_bytes: int = MAX_MIRROR_PARQUET_BYTES,
) -> MirrorArtifact:
    """Validate PII, schema, PK uniqueness, and size cap; write deterministic ZSTD-3 Parquet."""
    _S.assert_zero_pii_columns(table.column_names, table_name=table_name)
    clean_schema = schema.remove_metadata()
    if table.column_names != clean_schema.names:
        raise FederatedRollupError(
            f"{table_name}: column mismatch; got {table.column_names}, "
            f"expected {clean_schema.names}"
        )
    if table.num_rows < 1:
        raise FederatedRollupError(f"{table_name}: refusing to write empty mirror (0 rows).")

    aligned = table.cast(clean_schema)
    keys = list(zip(*(aligned[col].to_pylist() for col in primary_key), strict=True))
    if any(any(v is None for v in row_key) for row_key in keys):
        raise FederatedRollupError(
            f"{table_name}: NULL value detected in primary key {primary_key}"
        )
    if len(set(keys)) != len(keys):
        raise FederatedRollupError(
            f"{table_name}: duplicate primary key on {primary_key} "
            f"({len(keys)} rows vs {len(set(keys))} distinct)."
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / filename
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=output_dir, prefix=f".{filename}.", suffix=".tmp", delete=False
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
        pq.write_table(
            aligned,
            tmp_path,
            compression="zstd",
            compression_level=3,
            write_statistics=True,
            row_group_size=max(aligned.num_rows, 1),
        )
        if os.name == "posix":
            os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_path)
        tmp_path = None
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise

    _S.assert_zero_pii_columns(pq.read_schema(out_path).names, table_name=f"{table_name}[readback]")
    sha_hex, md5_hex, size_bytes = _sha256_and_md5(out_path)
    if size_bytes > max_bytes:
        out_path.unlink(missing_ok=True)
        raise FederatedRollupError(
            f"{table_name}: Parquet size {size_bytes:,} bytes exceeds ceiling {max_bytes:,} bytes."
        )
    mirror_key = f"raw/dad_data_mirrors/{sha_hex}/{filename}"
    if not _S.MIRROR_KEY_RE.fullmatch(mirror_key):
        raise FederatedRollupError(f"Generated invalid mirror_key: {mirror_key!r}")
    return MirrorArtifact(
        table_name=table_name,
        filename=filename,
        path=out_path,
        sha256=sha_hex,
        md5=md5_hex,
        size_bytes=size_bytes,
        row_count=int(aligned.num_rows),
        mirror_key=mirror_key,
        inputs_read=tuple(inputs_read),
    )


def _select_paths(
    required: Sequence[str],
    *,
    catalog: Mapping[str, Any] | None,
    dataset_paths: Mapping[str, Sequence[str]] | None,
    base_url: str,
) -> dict[str, list[str]]:
    if dataset_paths is not None:
        forbidden = sorted(set(dataset_paths) & _S.FORBIDDEN_UPSTREAM_DATASETS)
        if forbidden:
            raise FederatedRollupError(
                f"Refusing forbidden upstream dataset(s) in dataset_paths: {forbidden}"
            )
    resolved: dict[str, list[str]] = {}
    for slug in required:
        if slug in _S.FORBIDDEN_UPSTREAM_DATASETS:
            raise FederatedRollupError(f"Refusing forbidden upstream dataset: {slug!r}")
        if dataset_paths is not None and slug in dataset_paths:
            paths = [str(p) for p in dataset_paths[slug]]
            if not paths:
                raise FederatedRollupError(f"Empty injected path list for dataset {slug!r}")
            resolved[slug] = paths
        elif catalog is not None:
            resolved[slug] = resolve_dataset_paths(catalog, slug, base_url=base_url)
        else:
            raise FederatedRollupError(
                f"Dataset {slug!r} missing from dataset_paths and no catalog provided."
            )
    return resolved


def _check_no_forbidden_keys(paths: Mapping[str, Sequence[str]], builder: str) -> None:
    bad = sorted(set(paths) & _S.FORBIDDEN_UPSTREAM_DATASETS)
    if bad:
        raise FederatedRollupError(f"Forbidden dataset(s) passed to {builder}: {bad}")


def build_fec_mirror(
    con: duckdb.DuckDBPyConnection,
    paths: Mapping[str, Sequence[str]],
    *,
    output_dir: Path,
    max_bytes: int = MAX_MIRROR_PARQUET_BYTES,
) -> MirrorArtifact:
    """Build Mirror 1: ``federated_fec_election_summary.parquet`` (dd-3pnb)."""
    _check_no_forbidden_keys(paths, "FEC builder")
    er, ie, ec, cm, fp, osp, lm, af = (
        _Q.parquet_list_sql(paths[k]) for k in _S.FEC_REQUIRED_DATASETS
    )
    query = _Q.fec_summary_sql(er=er, ie=ie, ec=ec, cm=cm, fp=fp, osp=osp, lm=lm, af=af)
    return write_verified_mirror(
        con.sql(query).to_arrow_table(),
        table_name=FEC_MIRROR_NAME,
        filename=FEC_MIRROR_FILENAME,
        schema=_S.FEC_SUMMARY_SCHEMA,
        primary_key=_S.FEC_SUMMARY_PK,
        output_dir=output_dir,
        inputs_read=_S.FEC_REQUIRED_DATASETS,
        max_bytes=max_bytes,
    )


def build_irs_mirror(
    con: duckdb.DuckDBPyConnection,
    paths: Mapping[str, Sequence[str]],
    *,
    output_dir: Path,
    extra_anchor_eins: Sequence[str] = (),
    max_bytes: int = MAX_MIRROR_PARQUET_BYTES,
) -> MirrorArtifact:
    """Build Mirror 2: ``federated_irs_election_finance.parquet`` (dd-bn95)."""
    _check_no_forbidden_keys(paths, "IRS builder")
    bmf, f990, g990, f8871, f8872, c527, e527 = (
        _Q.parquet_list_sql(paths[k]) for k in _S.IRS_REQUIRED_DATASETS
    )
    anchors: dict[str, str] = dict(_S.ANCHOR_ELECTION_FUNDER_EINS)
    for raw_ein in extra_anchor_eins:
        digits = re.sub(r"[^0-9]", "", str(raw_ein))
        if len(digits) == 9 and digits not in anchors:
            anchors[digits] = ""
    con.execute("CREATE OR REPLACE TEMP TABLE anchor_eins (ein VARCHAR, anchor_name VARCHAR)")
    con.executemany("INSERT INTO anchor_eins VALUES (?, ?)", sorted(anchors.items()))

    stage_ddl, final_select = _Q.irs_stage_sql(
        bmf=bmf, f990=f990, g990=g990, f8871=f8871, f8872=f8872, c527=c527, e527=e527
    )
    con.execute(stage_ddl)
    return write_verified_mirror(
        con.sql(final_select).to_arrow_table(),
        table_name=IRS_MIRROR_NAME,
        filename=IRS_MIRROR_FILENAME,
        schema=_S.IRS_FINANCE_SCHEMA,
        primary_key=_S.IRS_FINANCE_PK,
        output_dir=output_dir,
        inputs_read=_S.IRS_REQUIRED_DATASETS,
        max_bytes=max_bytes,
    )


def build_fjc_mirror(
    con: duckdb.DuckDBPyConnection,
    paths: Mapping[str, Sequence[str]],
    *,
    output_dir: Path,
    start_year: int = _S.FJC_START_YEAR,
    end_year: int = _S.FJC_END_YEAR,
    max_bytes: int = MAX_MIRROR_PARQUET_BYTES,
) -> MirrorArtifact:
    """Build Mirror 3: ``federated_fjc_judges.parquet`` (dd-vcjs; US Gov Public Domain ONLY)."""
    _check_no_forbidden_keys(paths, "FJC builder")
    judges, appts, courts, terms = (_Q.parquet_list_sql(paths[k]) for k in _S.FJC_REQUIRED_DATASETS)

    mapped_courts: list[tuple[str, str, str, str]] = []
    for cid, ctype, cname in con.execute(
        f"SELECT DISTINCT court_label_id, court_type_raw, court_name_raw FROM {courts}"
    ).fetchall():
        mapped = _S.map_fjc_court(str(ctype or ""), str(cname or ""))
        if mapped is not None and cid:
            mapped_courts.append((str(cid), *mapped))
    if not mapped_courts:
        raise FederatedRollupError("No modern Article III courts mapped from fjc-courts.")

    con.execute(
        "CREATE OR REPLACE TEMP TABLE fjc_court_map ("
        "court_label_id VARCHAR, court_level VARCHAR, federal_circuit VARCHAR, state_abbr VARCHAR)"
    )
    con.executemany("INSERT INTO fjc_court_map VALUES (?, ?, ?, ?)", mapped_courts)
    query = _Q.fjc_judges_sql(
        judges=judges, appts=appts, terms=terms, start_year=start_year, end_year=end_year
    )
    return write_verified_mirror(
        con.sql(query).to_arrow_table(),
        table_name=FJC_MIRROR_NAME,
        filename=FJC_MIRROR_FILENAME,
        schema=_S.FJC_JUDGES_SCHEMA,
        primary_key=_S.FJC_JUDGES_PK,
        output_dir=output_dir,
        inputs_read=_S.FJC_REQUIRED_DATASETS,
        max_bytes=max_bytes,
    )


def build_all_mirrors(
    *,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    catalog: Mapping[str, Any] | None = None,
    dataset_paths: Mapping[str, Sequence[str]] | None = None,
    current_url: str = DEFAULT_SPICYGOV_CURRENT_URL,
    base_url: str = DEFAULT_SPICYGOV_BASE_URL,
    fetcher: Callable[[str], bytes] | None = None,
    targets: Sequence[str] = (FEC_MIRROR_NAME, IRS_MIRROR_NAME, FJC_MIRROR_NAME),
    extra_anchor_eins: Sequence[str] = (),
    max_bytes: int = MAX_MIRROR_PARQUET_BYTES,
) -> dict[str, Any]:
    """Build selected Wave 3B mirrors locally (zero R2 writes) and write a JSON receipt."""
    t0 = time.monotonic()
    if not targets:
        raise FederatedRollupError("Refusing empty targets list; specify at least one mirror.")
    unknown_targets = sorted(set(targets) - _S.VALID_MIRROR_TARGETS)
    if unknown_targets:
        raise FederatedRollupError(
            f"Unknown mirror target(s): {unknown_targets}; "
            f"valid targets: {sorted(_S.VALID_MIRROR_TARGETS)}"
        )
    release_id, resolved_catalog = "offline-injected", catalog
    if resolved_catalog is None and dataset_paths is None:
        release_id, resolved_catalog = load_spicygov_catalog(
            current_url=current_url, base_url=base_url, fetcher=fetcher
        )

    artifacts: list[MirrorArtifact] = []
    with tempfile.TemporaryDirectory(prefix="federated_rollups_duckdb_") as spill_td:
        con = open_duckdb(temp_dir=Path(spill_td))
        try:
            if FEC_MIRROR_NAME in targets:
                fec_paths = _select_paths(
                    _S.FEC_REQUIRED_DATASETS,
                    catalog=resolved_catalog,
                    dataset_paths=dataset_paths,
                    base_url=base_url,
                )
                artifacts.append(
                    build_fec_mirror(con, fec_paths, output_dir=output_dir, max_bytes=max_bytes)
                )
            if IRS_MIRROR_NAME in targets:
                irs_paths = _select_paths(
                    _S.IRS_REQUIRED_DATASETS,
                    catalog=resolved_catalog,
                    dataset_paths=dataset_paths,
                    base_url=base_url,
                )
                artifacts.append(
                    build_irs_mirror(
                        con,
                        irs_paths,
                        output_dir=output_dir,
                        extra_anchor_eins=extra_anchor_eins,
                        max_bytes=max_bytes,
                    )
                )
            if FJC_MIRROR_NAME in targets:
                fjc_paths = _select_paths(
                    _S.FJC_REQUIRED_DATASETS,
                    catalog=resolved_catalog,
                    dataset_paths=dataset_paths,
                    base_url=base_url,
                )
                artifacts.append(
                    build_fjc_mirror(con, fjc_paths, output_dir=output_dir, max_bytes=max_bytes)
                )
        finally:
            con.close()

    manifest: dict[str, Any] = {
        "schema_version": "federated_rollups_manifest.v1",
        "source_catalog_url": current_url,
        "source_release_id": release_id,
        "max_mirror_bytes": int(max_bytes),
        "forbidden_datasets_enforced": sorted(_S.FORBIDDEN_UPSTREAM_DATASETS),
        "elapsed_seconds": round(time.monotonic() - t0, 3),
        "artifacts": [
            {
                "table_name": a.table_name,
                "filename": a.filename,
                "sha256": a.sha256,
                "md5": a.md5,
                "size_bytes": a.size_bytes,
                "row_count": a.row_count,
                "mirror_key": a.mirror_key,
                "inputs_read": list(a.inputs_read),
            }
            for a in artifacts
        ],
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "federated_rollups_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build Wave 3B compact federated Gold mirrors locally (zero R2 uploads)."
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--current-url", default=DEFAULT_SPICYGOV_CURRENT_URL)
    parser.add_argument("--base-url", default=DEFAULT_SPICYGOV_BASE_URL)
    parser.add_argument(
        "--targets",
        nargs="+",
        choices=[FEC_MIRROR_NAME, IRS_MIRROR_NAME, FJC_MIRROR_NAME],
        default=[FEC_MIRROR_NAME, IRS_MIRROR_NAME, FJC_MIRROR_NAME],
    )
    parser.add_argument("--max-bytes", type=int, default=MAX_MIRROR_PARQUET_BYTES)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    manifest = build_all_mirrors(
        output_dir=args.output_dir,
        current_url=args.current_url,
        base_url=args.base_url,
        targets=args.targets,
        max_bytes=args.max_bytes,
    )
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
