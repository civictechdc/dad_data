"""Offline-first DuckDB builder for SpicyGov CISA .gov coverage & OpenStates civic context.

Dependency tier 2 (stdlib + DuckDB + PyArrow + httpx; ZERO R2 writes, local cache mirrors <= 5 MiB).
Entrypoints: ``build_cisa_dotgov_coverage``, ``build_openstates_summary``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any

import duckdb
import httpx
import pyarrow as pa
import pyarrow.compute as pac
import pyarrow.parquet as pq

from r2_silver_intake.cli._spicygov_civic_sql import (
    CISA_COVERAGE_FILENAME,
    CISA_COVERAGE_SCHEMA,
    CISA_CROSSWALK_VIEWS_SQL,
    CISA_SCOPE_LABEL,
    FORBIDDEN_EVALUATIVE_PHRASES,
    OPENSTATES_SUMMARY_FILENAME,
    OPENSTATES_SUMMARY_SCHEMA,
    cisa_coverage_select_sql,
    openstates_summary_select_sql,
)
from r2_silver_intake.cli.prose_citation_bridge import (
    DROPPED_CITATION_KINDS,
    EXCLUDED_CITATION_STEMS,
    PROSE_TABLE_COLUMN_ALLOWLIST,
    REFSPEC_GATED_CITATION_KINDS,
    UNCONDITIONAL_CITATION_KINDS,
    ProseCitationBatch,
    ProseCitationHit,
    RefSpecCitationAllowlist,
    assert_table_allowed_for_citation_extraction,
    extract_prose_citations,
    load_refspec_citation_allowlist,
    scan_prose_text,
)

__all__ = [
    "CISA_COVERAGE_FILENAME",
    "CISA_COVERAGE_SCHEMA",
    "CISA_SCOPE_LABEL",
    "DEFAULT_DUCKDB_MEMORY_LIMIT",
    "DEFAULT_OUTPUT_DIR",
    "DEFAULT_USER_AGENT",
    "DROPPED_CITATION_KINDS",
    "EAVS_CLC_CATALOG_POINTER_URL",
    "EXCLUDED_CITATION_STEMS",
    "FORBIDDEN_EVALUATIVE_PHRASES",
    "MAX_OUTPUT_PARQUET_BYTES",
    "OPENSTATES_SUMMARY_FILENAME",
    "OPENSTATES_SUMMARY_SCHEMA",
    "PROSE_TABLE_COLUMN_ALLOWLIST",
    "REFSPEC_CATALOG_POINTER_URL",
    "REFSPEC_GATED_CITATION_KINDS",
    "SPICYGOV_CATALOG_POINTER_URL",
    "UNCONDITIONAL_CITATION_KINDS",
    "MirrorBuildArtifact",
    "ProseCitationBatch",
    "ProseCitationHit",
    "RefSpecCitationAllowlist",
    "SpicyGovBuildReport",
    "assert_parquet_size_cap",
    "assert_plain_english_cisa_copy",
    "assert_table_allowed_for_citation_extraction",
    "assert_zero_email_pii",
    "build_all_spicygov_mirrors",
    "build_cisa_dotgov_coverage",
    "build_openstates_summary",
    "configure_bounded_duckdb",
    "extract_prose_citations",
    "load_refspec_citation_allowlist",
    "main",
    "resolve_catalog_table_urls",
    "scan_prose_text",
]

DEFAULT_USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"
DEFAULT_DUCKDB_MEMORY_LIMIT = "1536MB"
DEFAULT_DUCKDB_MAX_TEMP_SIZE = "2GB"
DEFAULT_OUTPUT_DIR = Path.home() / ".cache" / "dad-data-wave3c"
MAX_OUTPUT_PARQUET_BYTES = 5 * 1024 * 1024  # 5 MiB strict local mirror cap

SPICYGOV_CATALOG_POINTER_URL = "https://data.spicygov.ai/ddk-catalogs/spicy-regs/current.json"
REFSPEC_CATALOG_POINTER_URL = "https://data.spicygov.ai/ddk-catalogs/refspec/current.json"
EAVS_CLC_CATALOG_POINTER_URL = "https://dad.spicygov.ai/ddk-catalogs/eavs-clc/current.json"

HttpJsonFetcher = Callable[[str], Mapping[str, Any]]
DuckDBFactory = Callable[[], duckdb.DuckDBPyConnection]


@dataclass(frozen=True)
class MirrorBuildArtifact:
    """Deterministic output artifact receipt (zero R2 writes; local mirror only)."""

    name: str
    path: Path
    row_count: int
    size_bytes: int
    sha256: str
    metrics: Mapping[str, Any]


@dataclass(frozen=True)
class SpicyGovBuildReport:
    """Summary of live/offline SpicyGov civic context mirror builds and RefSpec allowlist."""

    cisa_coverage: MirrorBuildArtifact
    openstates_summary: MirrorBuildArtifact
    spicygov_release_id: str
    refspec_release_id: str | None
    refspec_eo_count: int
    refspec_law_count: int


def _sql_literal(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def configure_bounded_duckdb(
    con: duckdb.DuckDBPyConnection,
    *,
    memory_limit: str = DEFAULT_DUCKDB_MEMORY_LIMIT,
    temp_directory: Path | None = None,
    max_temp_directory_size: str = DEFAULT_DUCKDB_MAX_TEMP_SIZE,
) -> None:
    """Configure deterministic single-threaded bounded DuckDB pragmas."""
    pragmas = [
        f"SET memory_limit={_sql_literal(memory_limit)};",
        "SET threads=1;",
        "SET preserve_insertion_order=true;",
        f"SET max_temp_directory_size={_sql_literal(max_temp_directory_size)};",
    ]
    if temp_directory is not None:
        temp_directory.mkdir(parents=True, exist_ok=True)
        pragmas.append(f"SET temp_directory={_sql_literal(temp_directory)};")
    con.execute("\n".join(pragmas))


def default_http_json_fetcher(
    url: str,
    *,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout_seconds: float = 30.0,
) -> Mapping[str, Any]:
    """Fetch JSON from a public catalog endpoint with explicit User-Agent."""
    with httpx.Client(
        headers={"User-Agent": user_agent},
        follow_redirects=True,
        timeout=timeout_seconds,
    ) as client:
        response = client.get(url)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, Mapping):
        raise ValueError(f"{url}: expected JSON object, got {type(payload).__name__}")
    return payload


def resolve_catalog_table_urls(
    pointer_url: str,
    *,
    base_url: str,
    fetcher: HttpJsonFetcher = default_http_json_fetcher,
) -> tuple[str, dict[str, list[str]]]:
    """Resolve logical table Parquet URLs from a DDK remote pointer + release manifest."""
    pointer = fetcher(pointer_url)
    release_id = str(pointer["release_id"])
    remote_key = str(pointer["release_manifest"]["remote_key"]).lstrip("/")
    manifest = fetcher(f"{base_url.rstrip('/')}/{remote_key}")
    urls: dict[str, list[str]] = {}
    for entry in manifest.get("logical_tables", ()):
        members = entry.get("members") or ()
        name = entry.get("table_name") or (members[0].get("output_name") if members else None)
        if name:
            urls[str(name)] = [str(m["url"]) for m in members if m.get("url")]
    return release_id, urls


def assert_zero_email_pii(table: pa.Table, label: str) -> None:
    """Fail closed if any string column contains an ``@`` email PII character."""
    for name, column in zip(table.column_names, table.columns, strict=True):
        if not (
            pa.types.is_string(column.type)
            or pa.types.is_large_string(column.type)
            or pa.types.is_string_view(column.type)
        ):
            continue
        has_at = pac.match_substring(column, "@")
        at_count = int(pac.sum(pac.cast(pac.fill_null(has_at, False), pa.int64())).as_py() or 0)
        if at_count > 0:
            raise ValueError(
                f"{label}: detected {at_count} '@' email PII character(s) in column {name!r}; "
                "refusing output."
            )


def assert_zero_email_pii_duckdb(
    con: duckdb.DuckDBPyConnection,
    parquet_source: str | Path,
    label: str,
) -> None:
    """Scan every VARCHAR column of a Parquet input in DuckDB and fail closed on any ``@``."""
    src_lit = _sql_literal(parquet_source)
    cols = con.execute(f"DESCRIBE SELECT * FROM read_parquet({src_lit})").fetchall()
    for col_name, col_type, *_ in cols:
        if str(col_type).upper() != "VARCHAR":
            continue
        quoted = '"' + str(col_name).replace('"', '""') + '"'
        hits = con.execute(
            f"SELECT COUNT(*) FROM read_parquet({src_lit}) "
            f"WHERE instr(coalesce({quoted}, ''), '@') > 0"
        ).fetchall()[0][0]
        if int(hits) > 0:
            raise ValueError(
                f"{label}: input column {col_name!r} contains {hits} '@' email PII value(s); "
                "failing closed."
            )


def assert_plain_english_cisa_copy(text: str, label: str) -> None:
    """Require non-evaluative CISA .gov copy and reject cybersecurity-score/unverified framing."""
    lowered = text.lower()
    if CISA_SCOPE_LABEL.lower() not in lowered:
        raise ValueError(
            f"{label}: copy must explicitly state {CISA_SCOPE_LABEL!r} (got {text!r})."
        )
    for forbidden in FORBIDDEN_EVALUATIVE_PHRASES:
        if forbidden in lowered:
            raise ValueError(
                f"{label}: copy contains forbidden evaluative phrase {forbidden!r}; "
                "CISA .gov registration is never a cybersecurity score or unverified-office badge."
            )


def assert_parquet_size_cap(path: Path, *, max_bytes: int = MAX_OUTPUT_PARQUET_BYTES) -> int:
    """Fail closed if a generated mirror Parquet exceeds the strict size cap."""
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"{path.name}: mirror size {size:,} bytes exceeds {max_bytes:,}-byte cap.")
    return size


def _write_deterministic_parquet(
    table: pa.Table,
    out_path: Path,
    schema: pa.Schema,
    *,
    max_bytes: int = MAX_OUTPUT_PARQUET_BYTES,
) -> tuple[int, str]:
    aligned = table.cast(schema.remove_metadata())
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out_path.parent,
            prefix=f".{out_path.name}.",
            suffix=".tmp",
            delete=False,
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
        size_bytes = assert_parquet_size_cap(tmp_path, max_bytes=max_bytes)
        with tmp_path.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        os.replace(tmp_path, out_path)
        tmp_path = None
        return size_bytes, digest
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def build_cisa_dotgov_coverage(
    *,
    cisa_parquet: str | Path,
    counties_parquet: str | Path,
    vcu_parquet: str | Path,
    out_path: Path,
    duckdb_factory: DuckDBFactory = duckdb.connect,
    temp_dir: Path | None = None,
    max_bytes: int = MAX_OUTPUT_PARQUET_BYTES,
) -> MirrorBuildArtifact:
    """Build deterministic CISA .gov county + independent-city + NE/WI VCU coverage mirror."""
    assert_plain_english_cisa_copy(CISA_SCOPE_LABEL, "CISA_SCOPE_LABEL")
    con = duckdb_factory()
    try:
        configure_bounded_duckdb(con, temp_directory=temp_dir)
        assert_zero_email_pii_duckdb(con, cisa_parquet, "cisa_dotgov_domains")

        cisa_lit = _sql_literal(cisa_parquet)
        counties_lit = _sql_literal(counties_parquet)
        vcu_lit = _sql_literal(vcu_parquet)
        con.execute(
            f"CREATE OR REPLACE TEMP VIEW cisa_src AS SELECT * FROM read_parquet({cisa_lit});\n"
            f"CREATE OR REPLACE TEMP VIEW dim_counties AS SELECT * "
            f"FROM read_parquet({counties_lit});\n"
            f"CREATE OR REPLACE TEMP VIEW dim_vcu AS SELECT * FROM read_parquet({vcu_lit});"
        )
        con.execute(CISA_CROSSWALK_VIEWS_SQL)

        county_collisions = int(
            con.execute(
                "SELECT COUNT(*) FROM (SELECT domain_name FROM county_domain_matches "
                "GROUP BY domain_name HAVING count(DISTINCT county_fips_2022) > 1)"
            ).fetchall()[0][0]
        )
        vcu_collisions = int(
            con.execute(
                "SELECT COUNT(*) FROM (SELECT domain_name FROM vcu_domain_matches "
                "GROUP BY domain_name HAVING count(DISTINCT canonical_geo_id) > 1)"
            ).fetchall()[0][0]
        )
        if vcu_collisions > 0:
            raise ValueError(
                f"NE/WI VCU crosswalk produced {vcu_collisions} ambiguous multi-VCU domain(s)."
            )

        latest_observed = con.execute(
            "SELECT max(left(coalesce(observed_at, ''), 10)) FROM cisa_src"
        ).fetchall()[0][0]
        if not latest_observed:
            raise ValueError("cisa_dotgov_domains is missing observed_at provenance timestamps.")

        select_sql = cisa_coverage_select_sql(
            _sql_literal(CISA_SCOPE_LABEL),
            _sql_literal(str(latest_observed)),
        )
        arrow_table = con.sql(select_sql).to_arrow_table()

        metrics_row = con.execute(
            """
            SELECT
                (SELECT count(*) FROM cisa_src),
                (SELECT count(DISTINCT domain_name) FROM county_matches_unique),
                (SELECT count(DISTINCT county_fips_2022) FROM county_matches_unique),
                (SELECT count(*) FROM dim_counties),
                (SELECT count(DISTINCT domain_name) FROM vcu_domain_matches),
                (SELECT count(DISTINCT canonical_geo_id) FROM vcu_domain_matches)
            """
        ).fetchall()[0]
    finally:
        con.close()

    assert_zero_email_pii(arrow_table, CISA_COVERAGE_FILENAME)
    for label in set(arrow_table["registration_scope_label"].to_pylist()):
        assert_plain_english_cisa_copy(str(label or ""), "registration_scope_label")

    size_bytes, digest = _write_deterministic_parquet(
        arrow_table, out_path, CISA_COVERAGE_SCHEMA, max_bytes=max_bytes
    )
    return MirrorBuildArtifact(
        name="federated_cisa_dotgov_coverage",
        path=out_path,
        row_count=arrow_table.num_rows,
        size_bytes=size_bytes,
        sha256=digest,
        metrics={
            "input_domains": int(metrics_row[0]),
            "matched_county_domains": int(metrics_row[1]),
            "matched_counties": int(metrics_row[2]),
            "total_counties": int(metrics_row[3]),
            "matched_vcu_domains": int(metrics_row[4]),
            "matched_vcus": int(metrics_row[5]),
            "county_multi_collisions_dropped": county_collisions,
            "vcu_multi_collisions": vcu_collisions,
            "email_at_chars": 0,
        },
    )


def build_openstates_summary(
    *,
    people_parquet: str | Path,
    organizations_parquet: str | Path,
    source_release_id: str,
    out_path: Path,
    duckdb_factory: DuckDBFactory = duckdb.connect,
    temp_dir: Path | None = None,
    max_bytes: int = MAX_OUTPUT_PARQUET_BYTES,
) -> MirrorBuildArtifact:
    """Build state-level OpenStates active legislator & committee summary (no US/retired)."""
    con = duckdb_factory()
    try:
        configure_bounded_duckdb(con, temp_directory=temp_dir)
        assert_zero_email_pii_duckdb(con, people_parquet, "openstates_people")
        assert_zero_email_pii_duckdb(con, organizations_parquet, "openstates_organizations")

        select_sql = openstates_summary_select_sql(
            _sql_literal(people_parquet),
            _sql_literal(organizations_parquet),
            _sql_literal(source_release_id),
        )
        arrow_table = con.sql(select_sql).to_arrow_table()
    finally:
        con.close()

    assert_zero_email_pii(arrow_table, OPENSTATES_SUMMARY_FILENAME)
    if "US" in set(arrow_table["State_Abbr"].to_pylist()):
        raise ValueError(
            "federated_openstates_summary failed federal filter: found State_Abbr='US'"
        )

    size_bytes, digest = _write_deterministic_parquet(
        arrow_table, out_path, OPENSTATES_SUMMARY_SCHEMA, max_bytes=max_bytes
    )
    return MirrorBuildArtifact(
        name="federated_openstates_summary",
        path=out_path,
        row_count=arrow_table.num_rows,
        size_bytes=size_bytes,
        sha256=digest,
        metrics={
            "active_legislators": int(
                pac.sum(arrow_table["active_legislators_count"]).as_py() or 0
            ),
            "active_executives": int(pac.sum(arrow_table["active_executives_count"]).as_py() or 0),
            "state_committees": int(pac.sum(arrow_table["state_committees_count"]).as_py() or 0),
            "election_committees": int(
                pac.sum(arrow_table["election_committees_count"]).as_py() or 0
            ),
            "email_at_chars": 0,
        },
    )


def build_all_spicygov_mirrors(
    *,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    fetcher: HttpJsonFetcher = default_http_json_fetcher,
    duckdb_factory: DuckDBFactory = duckdb.connect,
    spicygov_pointer_url: str = SPICYGOV_CATALOG_POINTER_URL,
    refspec_pointer_url: str = REFSPEC_CATALOG_POINTER_URL,
    eavs_clc_pointer_url: str = EAVS_CLC_CATALOG_POINTER_URL,
    verify_refspec: bool = True,
) -> SpicyGovBuildReport:
    """Resolve live read-only catalogs and build both local SpicyGov mirrors (0 R2 uploads)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    temp_dir = output_dir / ".duckdb_tmp"

    sg_release, sg_urls = resolve_catalog_table_urls(
        spicygov_pointer_url, base_url="https://data.spicygov.ai", fetcher=fetcher
    )
    _, ec_urls = resolve_catalog_table_urls(
        eavs_clc_pointer_url, base_url="https://dad.spicygov.ai", fetcher=fetcher
    )

    cisa_artifact = build_cisa_dotgov_coverage(
        cisa_parquet=sg_urls["cisa_dotgov_domains"][0],
        counties_parquet=ec_urls["dim-county-2022"][0],
        vcu_parquet=ec_urls["dim-vcu-jurisdiction"][0],
        out_path=output_dir / CISA_COVERAGE_FILENAME,
        duckdb_factory=duckdb_factory,
        temp_dir=temp_dir,
    )
    openstates_artifact = build_openstates_summary(
        people_parquet=sg_urls["openstates_people"][0],
        organizations_parquet=sg_urls["openstates_organizations"][0],
        source_release_id=sg_release,
        out_path=output_dir / OPENSTATES_SUMMARY_FILENAME,
        duckdb_factory=duckdb_factory,
        temp_dir=temp_dir,
    )

    refspec_release: str | None = None
    refspec_eo_count = 0
    refspec_law_count = 0
    if verify_refspec:
        refspec_release, rs_urls = resolve_catalog_table_urls(
            refspec_pointer_url, base_url="https://data.spicygov.ai", fetcher=fetcher
        )
        con = duckdb_factory()
        try:
            configure_bounded_duckdb(con, temp_directory=temp_dir)
            allowlist = load_refspec_citation_allowlist(
                con,
                executive_orders_parquet=rs_urls["executive-orders"][0],
                laws_parquet=rs_urls["laws"][0],
            )
            refspec_eo_count = len(allowlist.executive_orders)
            refspec_law_count = len(allowlist.public_laws)
        finally:
            con.close()

    return SpicyGovBuildReport(
        cisa_coverage=cisa_artifact,
        openstates_summary=openstates_artifact,
        spicygov_release_id=sg_release,
        refspec_release_id=refspec_release,
        refspec_eo_count=refspec_eo_count,
        refspec_law_count=refspec_law_count,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build offline SpicyGov CISA .gov and OpenStates civic context Parquet mirrors."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=(
            "Local output directory for deterministic Parquet mirrors "
            "(default: $HOME/.cache/dad-data-wave3c)."
        ),
    )
    parser.add_argument(
        "--skip-refspec",
        action="store_true",
        help="Skip live RefSpec executive-orders/laws allowlist verification.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = build_all_spicygov_mirrors(
        output_dir=args.output_dir,
        verify_refspec=not args.skip_refspec,
    )
    payload = {
        "spicygov_release_id": report.spicygov_release_id,
        "refspec_release_id": report.refspec_release_id,
        "refspec_eo_count": report.refspec_eo_count,
        "refspec_law_count": report.refspec_law_count,
        "artifacts": {
            art.name: {
                "path": str(art.path),
                "row_count": art.row_count,
                "size_bytes": art.size_bytes,
                "sha256": art.sha256,
                "metrics": dict(art.metrics),
            }
            for art in (report.cisa_coverage, report.openstates_summary)
        },
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
