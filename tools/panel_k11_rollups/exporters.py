"""Ring-1 local voter-panel k>=11 rollup exporters for Washoe NV, Maine, and Utah.

Reads local Ring-1 Parquet files via memory-bounded DuckDB aggregation (dropping `voter_hmac`
and fine `precinct` crossings before Python ever sees rows), applies strict 2D `k >= 11`
suppression, attaches explicit zero-double-count Parquet schema metadata, and writes
public-safe Parquets to `Path.home() / ".cache/dad-data-panel-k11/"` (or DI output dir).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
import tempfile

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from tools.panel_k11_rollups.suppression import (
    K_SUPPRESSION_THRESHOLD,
    OPAQUE_SUPPRESSION_TOKEN,
    ROLLOVER_LABEL,
    assert_zero_pii_columns,
    suppress_2d_k11,
    validate_k_threshold,
)

DEFAULT_PANEL_DIR: Path = Path.home() / "Work" / "corpora" / "private_voter_panel"
DEFAULT_CACHE_DIR: Path = Path.home() / ".cache" / "dad-data-panel-k11"
DEFAULT_DUCKDB_MEMORY_LIMIT: str = "2GB"
DEFAULT_DUCKDB_MAX_TEMP_SIZE: str = "4GB"


@dataclass(frozen=True)
class PanelExportArtifact:
    """Summary receipt for one emitted k>=11 rollup Parquet (zero PII or raw small counts)."""

    name: str
    output_path: Path
    source_panel: str
    row_count: int
    suppressed_rows: int
    published_rows: int
    collapsed_groups: int
    rollup_scope: str
    excludes_gold_double_count_of: str | None


@dataclass(frozen=True)
class PanelExportSummary:
    """Aggregated export receipt across one or more k>=11 Parquet artifacts."""

    artifacts: tuple[PanelExportArtifact, ...]


def _connect_bounded_duckdb(
    *,
    memory_limit: str = DEFAULT_DUCKDB_MEMORY_LIMIT,
    max_temp_directory_size: str = DEFAULT_DUCKDB_MAX_TEMP_SIZE,
) -> tuple[duckdb.DuckDBPyConnection, tempfile.TemporaryDirectory[str]]:
    """Open a single-threaded, memory- and spill-bounded in-memory DuckDB connection."""
    temp_dir = tempfile.TemporaryDirectory(prefix="dad_panel_k11_")
    con = duckdb.connect(":memory:")
    con.execute("SET threads = 1;")
    con.execute(f"SET memory_limit = '{memory_limit}';")
    con.execute(f"SET max_temp_directory_size = '{max_temp_directory_size}';")
    escaped_dir = temp_dir.name.replace("'", "''")
    con.execute(f"SET temp_directory = '{escaped_dir}';")
    return con, temp_dir


def _quote_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "''")


def _write_k11_parquet(
    df: pd.DataFrame,
    output_path: Path,
    *,
    metadata: Mapping[str, str],
) -> None:
    """Write a k>=11 suppressed DataFrame to Parquet with explicit provenance & guard metadata."""
    assert_zero_pii_columns(list(df.columns))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pandas(df, preserve_index=False)
    existing_meta = dict(table.schema.metadata or {})
    for k, v in metadata.items():
        existing_meta[k.encode("utf-8")] = v.encode("utf-8")
    table = table.replace_schema_metadata(existing_meta)
    pq.write_table(table, output_path, compression="zstd")


def _export_table(
    raw_df: pd.DataFrame,
    *,
    name: str,
    source_panel: str,
    output_dir: Path,
    stratum_cols: Sequence[str],
    breakdown_cols: Sequence[str],
    count_cols: Sequence[str],
    marginal_axes: Sequence[Sequence[str]],
    parent_bounds: Mapping[str, str],
    rollup_scope: str,
    excludes_gold_double_count_of: str | None,
    do_not_sum_with: str | None,
    threshold: int,
    cumulative_snapshot_col: str | None = None,
    extra_static_cols: Mapping[str, str] | None = None,
) -> PanelExportArtifact:
    suppressed_df = suppress_2d_k11(
        raw_df,
        stratum_cols=stratum_cols,
        breakdown_cols=breakdown_cols,
        count_cols=count_cols,
        marginal_axes=marginal_axes,
        parent_bounds=parent_bounds,
        cumulative_snapshot_col=cumulative_snapshot_col,
        threshold=threshold,
    )
    # Only Utah pools dates. The suppression algorithm needs its internal label
    # until all axes converge, but a date column on disk must remain castable.
    if "snapshot_date" in breakdown_cols:
        dates = suppressed_df["snapshot_date"].replace(ROLLOVER_LABEL, None)
        suppressed_df["snapshot_date"] = pd.array(dates, dtype=pd.ArrowDtype(pa.string()))
    for col, val in (extra_static_cols or {}).items():
        suppressed_df[col] = pd.Series([val] * len(suppressed_df), dtype=pd.ArrowDtype(pa.string()))

    output_path = output_dir / f"{name}.parquet"
    meta: dict[str, str] = {
        "dad_data.k_suppression_threshold": str(threshold),
        "dad_data.suppression_token": OPAQUE_SUPPRESSION_TOKEN,
        "dad_data.source_panel": source_panel,
        "dad_data.rollup_scope": rollup_scope,
        "dad_data.pii_dropped": "voter_hmac,precinct",
    }
    if excludes_gold_double_count_of:
        meta["dad_data.excludes_gold_double_count_of"] = excludes_gold_double_count_of
    if do_not_sum_with:
        meta["dad_data.do_not_sum_with"] = do_not_sum_with

    _write_k11_parquet(suppressed_df, output_path, metadata=meta)
    n_sup = int(suppressed_df["k_suppressed"].sum()) if len(suppressed_df) else 0
    return PanelExportArtifact(
        name=name,
        output_path=output_path,
        source_panel=source_panel,
        row_count=len(suppressed_df),
        suppressed_rows=n_sup,
        published_rows=len(suppressed_df) - n_sup,
        collapsed_groups=int(suppressed_df.attrs.get("collapsed_groups", 0)),
        rollup_scope=rollup_scope,
        excludes_gold_double_count_of=excludes_gold_double_count_of,
    )


_WASHOE_STATUS_RANK_LIST = (
    "['Queued', 'Created but not yet Mailed', 'Canceled', 'Sent', 'Mailed', "
    "'Returned Undeliverable', 'Received', 'Returned', 'Under Review', "
    "'Contact County Clerk', 'Signature Cure Needed', 'Voted In Person', "
    "'Surrendered and Voted in Person', 'Rejected', 'Accepted']"
)


def _washoe_final_status_cte(quoted: str, cols: set[str]) -> str:
    """Build DuckDB CTE selecting ONE mutually exclusive final status row per (election, voter).

    Matches the exact window ranking of prior `answers/tables/mail_ballots_by_status.sql` so
    multi-snapshot status transitions (e.g., Mailed -> Accepted) are never double-counted.
    """
    snap_expr = (
        "COALESCE(CAST(last_snapshot_date AS VARCHAR), '')"
        if "last_snapshot_date" in cols
        else "''"
    )
    where_clause = (
        "WHERE report_type IS NULL OR report_type = 'mail_ballot_detail'"
        if "report_type" in cols
        else ""
    )
    return f"""
        WITH ranked AS (
            SELECT
                *,
                ROW_NUMBER() OVER (
                    PARTITION BY election, voter_hmac
                    ORDER BY
                        {snap_expr} DESC,
                        COALESCE(list_position({_WASHOE_STATUS_RANK_LIST}, ballot_status), 0) DESC,
                        COALESCE(cure_status = 'CURED', FALSE) DESC,
                        TRY_CAST(ballot_returned_date AS DATE) DESC NULLS LAST,
                        TRY_CAST(ballot_mail_date AS DATE) DESC NULLS LAST
                ) AS place
            FROM read_parquet('{quoted}')
            {where_clause}
        ), final_rows AS (
            SELECT * FROM ranked WHERE place = 1
        )
    """


def export_nv_washoe_rollups(
    input_path: Path,
    output_dir: Path,
    *,
    threshold: int = K_SUPPRESSION_THRESHOLD,
) -> PanelExportSummary:
    """Export 4 county-level k>=11 rollups for Washoe County NV (dropping voter_hmac & precinct)."""
    threshold = validate_k_threshold(threshold)
    if not input_path.is_file():
        raise FileNotFoundError(f"Washoe NV panel not found: {input_path}")

    quoted = _quote_path(input_path)
    cols = set(pq.read_schema(input_path).names)
    dedup_cte = _washoe_final_status_cte(quoted, cols)
    con, tmp = _connect_bounded_duckdb()
    try:
        method_status_df = con.execute(
            f"""
            {dedup_cte}
            SELECT
                COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'NV') AS state_abbr,
                COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '32031')
                    AS county_fips_2022,
                COALESCE(NULLIF(TRIM(CAST(election AS VARCHAR)), ''), 'UNKNOWN') AS election,
                COALESCE(NULLIF(TRIM(CAST(voting_method AS VARCHAR)), ''), 'UNKNOWN')
                    AS voting_method,
                COALESCE(NULLIF(TRIM(CAST(ballot_status AS VARCHAR)), ''), 'UNKNOWN')
                    AS ballot_status,
                COUNT(*)::BIGINT AS ballot_records,
                COUNT(DISTINCT voter_hmac)::BIGINT AS distinct_voters
            FROM final_rows
            GROUP BY 1, 2, 3, 4, 5
            ORDER BY 1, 2, 3, 4, 5
            """
        ).df()

        cure_df = con.execute(
            f"""
            {dedup_cte}
            SELECT
                COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'NV') AS state_abbr,
                COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '32031')
                    AS county_fips_2022,
                COALESCE(NULLIF(TRIM(CAST(election AS VARCHAR)), ''), 'UNKNOWN') AS election,
                COALESCE(NULLIF(TRIM(CAST(cure_status AS VARCHAR)), ''), 'NONE') AS cure_status,
                COUNT(*)::BIGINT AS ballot_records,
                COUNT(DISTINCT voter_hmac)::BIGINT AS distinct_voters
            FROM final_rows
            GROUP BY 1, 2, 3, 4
            ORDER BY 1, 2, 3, 4
            """
        ).df()

        uocava_df = con.execute(
            f"""
            {dedup_cte}
            SELECT
                COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'NV') AS state_abbr,
                COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '32031')
                    AS county_fips_2022,
                COALESCE(NULLIF(TRIM(CAST(election AS VARCHAR)), ''), 'UNKNOWN') AS election,
                CASE
                    WHEN uocava_flag IS TRUE THEN 'true'
                    WHEN uocava_flag IS FALSE THEN 'false'
                    ELSE 'unknown'
                END AS uocava_flag,
                COUNT(*)::BIGINT AS ballot_records,
                COUNT(DISTINCT voter_hmac)::BIGINT AS distinct_voters
            FROM final_rows
            GROUP BY 1, 2, 3, 4
            ORDER BY 1, 2, 3, 4
            """
        ).df()

        transit_df = con.execute(
            f"""
            {dedup_cte}, dated AS (
                SELECT
                    COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'NV') AS state_abbr,
                    COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '32031')
                        AS county_fips_2022,
                    COALESCE(NULLIF(TRIM(CAST(election AS VARCHAR)), ''), 'UNKNOWN') AS election,
                    voter_hmac,
                    TRY_CAST(ballot_mail_date AS DATE) AS mail_dt,
                    TRY_CAST(ballot_returned_date AS DATE) AS ret_dt
                FROM final_rows
            ), bucketed AS (
                SELECT
                    state_abbr,
                    county_fips_2022,
                    election,
                    voter_hmac,
                    CASE
                        WHEN mail_dt IS NULL OR ret_dt IS NULL THEN 'missing_mail_or_return_date'
                        WHEN DATEDIFF('day', mail_dt, ret_dt) < 0 THEN 'negative_date_order'
                        WHEN DATEDIFF('day', mail_dt, ret_dt) <= 3 THEN '0_3_days'
                        WHEN DATEDIFF('day', mail_dt, ret_dt) <= 7 THEN '4_7_days'
                        WHEN DATEDIFF('day', mail_dt, ret_dt) <= 14 THEN '8_14_days'
                        WHEN DATEDIFF('day', mail_dt, ret_dt) <= 30 THEN '15_30_days'
                        ELSE '31_plus_days'
                    END AS transit_day_bucket
                FROM dated
            )
            SELECT
                state_abbr,
                county_fips_2022,
                election,
                transit_day_bucket,
                COUNT(*)::BIGINT AS ballot_records,
                COUNT(DISTINCT voter_hmac)::BIGINT AS distinct_voters
            FROM bucketed
            GROUP BY 1, 2, 3, 4
            ORDER BY 1, 2, 3, 4
            """
        ).df()
    finally:
        con.close()
        tmp.cleanup()

    stratum = ("state_abbr", "county_fips_2022", "election")
    counts = ("ballot_records", "distinct_voters")
    bounds = {"distinct_voters": "ballot_records"}
    artifacts = (
        _export_table(
            method_status_df,
            name="nv_washoe_election_method_status_k11",
            source_panel="nv_washoe_mail_panel.parquet",
            output_dir=output_dir,
            stratum_cols=stratum,
            breakdown_cols=("voting_method", "ballot_status"),
            count_cols=counts,
            marginal_axes=(
                (*stratum, "voting_method"),
                (*stratum, "ballot_status"),
            ),
            parent_bounds=bounds,
            rollup_scope="county_level_k11_rollup",
            excludes_gold_double_count_of=None,
            do_not_sum_with=None,
            threshold=threshold,
        ),
        _export_table(
            cure_df,
            name="nv_washoe_election_cure_status_k11",
            source_panel="nv_washoe_mail_panel.parquet",
            output_dir=output_dir,
            stratum_cols=stratum,
            breakdown_cols=("cure_status",),
            count_cols=counts,
            marginal_axes=(),
            parent_bounds=bounds,
            rollup_scope="county_level_k11_rollup",
            excludes_gold_double_count_of=None,
            do_not_sum_with=None,
            threshold=threshold,
        ),
        _export_table(
            uocava_df,
            name="nv_washoe_election_uocava_k11",
            source_panel="nv_washoe_mail_panel.parquet",
            output_dir=output_dir,
            stratum_cols=stratum,
            breakdown_cols=("uocava_flag",),
            count_cols=counts,
            marginal_axes=(),
            parent_bounds=bounds,
            rollup_scope="county_level_k11_rollup",
            excludes_gold_double_count_of=None,
            do_not_sum_with=None,
            threshold=threshold,
        ),
        _export_table(
            transit_df,
            name="nv_washoe_election_transit_buckets_k11",
            source_panel="nv_washoe_mail_panel.parquet",
            output_dir=output_dir,
            stratum_cols=stratum,
            breakdown_cols=("transit_day_bucket",),
            count_cols=counts,
            marginal_axes=(),
            parent_bounds=bounds,
            rollup_scope="county_level_k11_rollup",
            excludes_gold_double_count_of=None,
            do_not_sum_with=None,
            threshold=threshold,
        ),
    )
    return PanelExportSummary(artifacts=artifacts)


def export_me_absentee_incremental_rollups(
    input_path: Path,
    output_dir: Path,
    *,
    threshold: int = K_SUPPRESSION_THRESHOLD,
) -> PanelExportSummary:
    """Export strictly incremental ME panel-only k>=11 rollups (zero Gold double-counting).

    Gold `me_absentee_summary` (`mail_ballots_by_status.sql`, `state_mail_ballots.sql`) already
    publishes county absentee totals by status/reason without `snapshot_date` or `party`. These
    two tables isolate strictly panel-only dimensions (`snapshot_date` trajectory and
    `county x party x status_reason`) with explicit `panel_*` column naming and guard metadata.
    """
    threshold = validate_k_threshold(threshold)
    if not input_path.is_file():
        raise FileNotFoundError(f"Maine absentee panel not found: {input_path}")

    quoted = _quote_path(input_path)
    con, tmp = _connect_bounded_duckdb()
    try:
        trajectory_df = con.execute(
            f"""
            SELECT
                COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'ME') AS state_abbr,
                CAST(election_year AS BIGINT) AS election_year,
                COALESCE(NULLIF(TRIM(CAST(snapshot_date AS VARCHAR)), ''), 'UNKNOWN')
                    AS snapshot_date,
                COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '23000')
                    AS county_fips_2022,
                COALESCE(NULLIF(TRIM(CAST(ballot_status AS VARCHAR)), ''), 'UNKNOWN')
                    AS ballot_status,
                COUNT(*)::BIGINT AS panel_ballot_records
            FROM read_parquet('{quoted}')
            GROUP BY 1, 2, 3, 4, 5
            ORDER BY 1, 2, 3, 4, 5
            """
        ).df()

        party_reason_df = con.execute(
            f"""
            SELECT
                COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'ME') AS state_abbr,
                CAST(election_year AS BIGINT) AS election_year,
                COALESCE(NULLIF(TRIM(CAST(snapshot_date AS VARCHAR)), ''), 'UNKNOWN')
                    AS snapshot_date,
                COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '23000')
                    AS county_fips_2022,
                COALESCE(NULLIF(TRIM(CAST(ballot_status AS VARCHAR)), ''), 'UNKNOWN')
                    AS ballot_status,
                COALESCE(NULLIF(TRIM(CAST(party AS VARCHAR)), ''), 'UNKNOWN') AS party,
                COALESCE(NULLIF(TRIM(CAST(status_reason AS VARCHAR)), ''), 'NONE_OR_ACCEPTED')
                    AS status_reason,
                COUNT(*)::BIGINT AS panel_ballot_records
            FROM read_parquet('{quoted}')
            GROUP BY 1, 2, 3, 4, 5, 6, 7
            ORDER BY 1, 2, 3, 4, 5, 6, 7
            """
        ).df()
    finally:
        con.close()
        tmp.cleanup()

    # Single additive count avoids exposing 1..10 reissued-ballot deltas (records - distinct_voters).
    counts = ("panel_ballot_records",)
    bounds: dict[str, str] = {}
    artifacts = (
        _export_table(
            trajectory_df,
            name="me_absentee_panel_snapshot_trajectory_k11",
            source_panel="me_absentee_panel.parquet",
            output_dir=output_dir,
            stratum_cols=("state_abbr", "election_year", "snapshot_date", "county_fips_2022"),
            breakdown_cols=("ballot_status",),
            count_cols=counts,
            marginal_axes=(("state_abbr", "election_year", "snapshot_date", "ballot_status"),),
            parent_bounds=bounds,
            rollup_scope="incremental_panel_only",
            excludes_gold_double_count_of="me_absentee_summary",
            do_not_sum_with="mail_ballots_by_status,state_mail_ballots",
            threshold=threshold,
            cumulative_snapshot_col="snapshot_date",
            extra_static_cols={
                "panel_only_dimension": "snapshot_date_trajectory",
                "gold_overlap_guard": "do_not_union_with_me_absentee_summary",
            },
        ),
        _export_table(
            party_reason_df,
            name="me_absentee_panel_county_party_status_reason_k11",
            source_panel="me_absentee_panel.parquet",
            output_dir=output_dir,
            stratum_cols=("state_abbr", "election_year", "snapshot_date", "county_fips_2022"),
            breakdown_cols=("ballot_status", "party", "status_reason"),
            count_cols=counts,
            marginal_axes=(
                (
                    "state_abbr",
                    "election_year",
                    "snapshot_date",
                    "county_fips_2022",
                    "ballot_status",
                ),
                ("state_abbr", "election_year", "snapshot_date", "ballot_status"),
                (
                    "state_abbr",
                    "election_year",
                    "snapshot_date",
                    "county_fips_2022",
                    "status_reason",
                ),
                ("state_abbr", "election_year", "snapshot_date", "county_fips_2022", "party"),
                ("state_abbr", "election_year", "snapshot_date", "party", "status_reason"),
            ),
            parent_bounds=bounds,
            rollup_scope="incremental_panel_only",
            excludes_gold_double_count_of="me_absentee_summary",
            do_not_sum_with="mail_ballots_by_status,state_mail_ballots",
            threshold=threshold,
            cumulative_snapshot_col="snapshot_date",
            extra_static_cols={
                "panel_only_dimension": "county_x_ballot_status_x_party_x_status_reason",
                "gold_overlap_guard": "do_not_union_with_me_absentee_summary",
            },
        ),
    )
    return PanelExportSummary(artifacts=artifacts)


def export_ut_nvra_incremental_rollups(
    input_path: Path,
    output_dir: Path,
    *,
    threshold: int = K_SUPPRESSION_THRESHOLD,
) -> PanelExportSummary:
    """Export strictly incremental UT NVRA cohort k>=11 rollups (zero Gold double-counting).

    Gold `ut_nvra_monthly` (`state_removals.sql`) aggregates annual county removals without
    `snapshot_date` cohorts or distinct voter tracking. This exporter emits strictly
    `county x snapshot_date x removal_reason` cohorts with explicit `panel_*` naming and
    zero-double-count metadata.
    """
    threshold = validate_k_threshold(threshold)
    if not input_path.is_file():
        raise FileNotFoundError(f"Utah NVRA panel not found: {input_path}")

    quoted = _quote_path(input_path)
    con, tmp = _connect_bounded_duckdb()
    try:
        cohorts_df = con.execute(
            f"""
            SELECT
                COALESCE(NULLIF(TRIM(CAST(state_abbr AS VARCHAR)), ''), 'UT') AS state_abbr,
                CAST(election_year AS BIGINT) AS election_year,
                COALESCE(NULLIF(TRIM(CAST(county_fips_2022 AS VARCHAR)), ''), '49000')
                    AS county_fips_2022,
                CAST(CAST(snapshot_date AS DATE) AS VARCHAR) AS snapshot_date,
                COALESCE(NULLIF(TRIM(CAST(removal_reason AS VARCHAR)), ''), 'UNKNOWN')
                    AS removal_reason,
                COUNT(*)::BIGINT AS panel_removal_records
            FROM read_parquet('{quoted}')
            GROUP BY 1, 2, 3, 4, 5
            ORDER BY 1, 2, 3, 4, 5
            """
        ).df()
    finally:
        con.close()
        tmp.cleanup()

    if cohorts_df["snapshot_date"].isna().any():
        raise ValueError("Missing Utah snapshot date before suppression")

    # Single additive count avoids exposing 1..10 multi-notice deltas (records - distinct_voters).
    counts = ("panel_removal_records",)
    bounds: dict[str, str] = {}
    artifact = _export_table(
        cohorts_df,
        name="ut_nvra_panel_cohort_removals_k11",
        source_panel="ut_nvra_panel.parquet",
        output_dir=output_dir,
        stratum_cols=("state_abbr", "election_year", "county_fips_2022"),
        breakdown_cols=("snapshot_date", "removal_reason"),
        count_cols=counts,
        marginal_axes=(
            ("state_abbr", "election_year", "county_fips_2022", "snapshot_date"),
            ("state_abbr", "election_year", "county_fips_2022", "removal_reason"),
            ("state_abbr", "election_year", "snapshot_date", "removal_reason"),
        ),
        parent_bounds=bounds,
        rollup_scope="incremental_panel_only",
        excludes_gold_double_count_of="ut_nvra_monthly",
        do_not_sum_with="state_removals",
        threshold=threshold,
        extra_static_cols={
            "panel_only_dimension": "county_x_snapshot_date_x_removal_reason_cohort",
            "gold_overlap_guard": "do_not_union_with_ut_nvra_monthly",
        },
    )
    return PanelExportSummary(artifacts=(artifact,))


def export_all_local_panels(
    panel_dir: Path = DEFAULT_PANEL_DIR,
    output_dir: Path = DEFAULT_CACHE_DIR,
    *,
    threshold: int = K_SUPPRESSION_THRESHOLD,
) -> PanelExportSummary:
    """Export all 3 Ring-1 local panels to zero-PII k>=11 Parquets under `output_dir`."""
    threshold = validate_k_threshold(threshold)
    nv = export_nv_washoe_rollups(
        panel_dir / "nv_washoe_mail_panel.parquet", output_dir, threshold=threshold
    )
    me = export_me_absentee_incremental_rollups(
        panel_dir / "me_absentee_panel.parquet", output_dir, threshold=threshold
    )
    ut = export_ut_nvra_incremental_rollups(
        panel_dir / "ut_nvra_panel.parquet", output_dir, threshold=threshold
    )
    return PanelExportSummary(artifacts=(*nv.artifacts, *me.artifacts, *ut.artifacts))
