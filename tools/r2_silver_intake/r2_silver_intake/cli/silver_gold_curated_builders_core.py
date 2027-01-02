"""Curated non-PDF Silver-to-Gold builders: CES, GA RLA, FL EViD, and GeoJSON coverage.

Dependency tier: DuckDB (memory_limit='1536MB', threads=1, preserve_insertion_order=false) +
PyArrow + read-only ``R2Client``. Zero live R2 uploads.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import tempfile
from typing import Any

import duckdb
from loguru import logger
import pyarrow as pa

from r2_silver_intake.cli import R2Client
from r2_silver_intake.cli.silver_gold_curated_schemas import (
    CES_SHARE_RATE_COLUMNS,
    CES_STATE_YEAR_SCHEMA,
    FL_EVID_HOURLY_CHECKINS_SCHEMA,
    GA_RLA_AUDIT_SUMMARY_SCHEMA,
    GEOJSON_PRECINCT_COVERAGE_SCHEMA,
    infer_geojson_state_and_cohort,
    validate_curated_topic_parquet,
)
from r2_silver_intake.cli.silver_gold_rollup_guards import DEFAULT_MIN_CELL_K
from r2_silver_intake.cli.silver_gold_rollup_io import _sql_str, _write_table_deterministic
from r2_silver_intake.io_utils import open_bounded_duckdb

CURATED_DUCKDB_MEMORY_LIMIT = "1536MB"
CURATED_DUCKDB_MAX_TEMP_SIZE = "4GB"


def open_curated_duckdb():
    """Open bounded single-threaded DuckDB session for curated Silver-to-Gold rollups."""
    return open_bounded_duckdb(
        memory_limit=CURATED_DUCKDB_MEMORY_LIMIT,
        threads=1,
        max_temp_directory_size=CURATED_DUCKDB_MAX_TEMP_SIZE,
        preserve_insertion_order=False,
        spill_prefix="dad_w2b_duckdb_",
    )


def table_from_rows(rows: Sequence[Mapping[str, Any]], schema: pa.Schema) -> pa.Table:
    """Build a typed PyArrow table from row dicts without pandas intermediate copies."""
    if not rows:
        return pa.Table.from_pydict({f.name: [] for f in schema}, schema=schema)
    return pa.Table.from_pydict(
        {f.name: [r.get(f.name) for r in rows] for f in schema}, schema=schema
    )


def build_ces_state_year(src_path: Path, out_path: Path) -> dict[str, Any]:
    """Validate and deterministically emit ``silver_ces_state_year.parquet``."""
    cols_sql = ", ".join(f'"{f.name}"' for f in CES_STATE_YEAR_SCHEMA)
    with open_curated_duckdb() as con:
        tbl = con.sql(
            f"SELECT {cols_sql} FROM read_parquet({_sql_str(str(src_path))}) "
            'ORDER BY "Year", "State_Abbr"'
        ).to_arrow_table()
    for col in CES_SHARE_RATE_COLUMNS:
        for val in tbl[col].to_pylist():
            if val is not None and not (0.0 <= float(val) <= 1.0):
                raise ValueError(f"CES share/rate column {col} out of [0, 1]: {val}")
    _write_table_deterministic(tbl, out_path, CES_STATE_YEAR_SCHEMA)
    return validate_curated_topic_parquet("silver_ces_state_year", out_path)


def build_ga_rla_audit_summary(src_path: Path, out_path: Path) -> dict[str, Any]:
    """Aggregate GA RLA audit comparisons to county/jurisdiction/statewide contest summary."""
    sql = f"""
        WITH base AS (
            SELECT
                CAST("Year" AS BIGINT) AS "Year",
                UPPER(TRIM("State_Abbr")) AS "State_Abbr",
                COALESCE(NULLIF(TRIM(county_fips_2022), ''), 'STATE:' || UPPER(TRIM("State_Abbr")))
                    AS geo_code,
                NULLIF(TRIM(county_fips_2022), '') AS county_fips_2022,
                LOWER(TRIM(report_scope)) AS report_scope,
                TRIM(regexp_replace(contest_name, '\\s+', ' ', 'g')) AS contest_name,
                UPPER(TRIM(COALESCE(detail_id, ''))) AS detail_id,
                CAST(original_count AS BIGINT) AS original_count,
                CAST(audit_count AS BIGINT) AS audit_count
            FROM read_parquet({_sql_str(str(src_path))})
            WHERE "Year" IS NOT NULL
              AND TRIM(COALESCE("State_Abbr", '')) <> ''
              AND TRIM(COALESCE(report_scope, '')) <> ''
              AND TRIM(COALESCE(contest_name, '')) <> ''
        )
        SELECT
            "Year",
            "State_Abbr",
            geo_code,
            county_fips_2022,
            report_scope,
            contest_name,
            CAST(
                COALESCE(
                    NULLIF(COUNT(*) FILTER (WHERE detail_id NOT IN ('BC', 'OV', 'UV')), 0),
                    COUNT(*)
                ) AS BIGINT
            ) AS n_batches,
            CAST(
                COALESCE(
                    SUM(original_count) FILTER (WHERE detail_id NOT IN ('BC', 'OV', 'UV')),
                    SUM(original_count) FILTER (WHERE detail_id = 'BC'),
                    0
                ) AS BIGINT
            ) AS sum_original,
            CAST(
                COALESCE(
                    SUM(audit_count) FILTER (WHERE detail_id NOT IN ('BC', 'OV', 'UV')),
                    SUM(audit_count) FILTER (WHERE detail_id = 'BC'),
                    0
                ) AS BIGINT
            ) AS sum_audit,
            CAST(
                COALESCE(
                    SUM(ABS(audit_count - original_count))
                        FILTER (WHERE detail_id NOT IN ('BC', 'OV', 'UV')),
                    SUM(ABS(audit_count - original_count)) FILTER (WHERE detail_id = 'BC'),
                    0
                ) AS BIGINT
            ) AS abs_diff,
            CAST(
                COALESCE(
                    SUM(audit_count - original_count)
                        FILTER (WHERE detail_id NOT IN ('BC', 'OV', 'UV')),
                    SUM(audit_count - original_count) FILTER (WHERE detail_id = 'BC'),
                    0
                ) AS BIGINT
            ) AS net_diff,
            CAST(MAX(original_count) FILTER (WHERE detail_id = 'BC') AS BIGINT)
                AS ballots_cast_original,
            CAST(MAX(audit_count) FILTER (WHERE detail_id = 'BC') AS BIGINT)
                AS ballots_cast_audit
        FROM base
        GROUP BY "Year", "State_Abbr", geo_code, county_fips_2022, report_scope, contest_name
        ORDER BY "Year", "State_Abbr", report_scope, geo_code, contest_name
    """
    with open_curated_duckdb() as con:
        tbl = con.sql(sql).to_arrow_table()
    _write_table_deterministic(tbl, out_path, GA_RLA_AUDIT_SUMMARY_SCHEMA)
    return validate_curated_topic_parquet("silver_ga_rla_audit_summary", out_path)


def build_fl_evid_hourly_checkins(
    evid_5min_path: Path,
    evid_sqlite_path: Path,
    out_path: Path,
    *,
    min_k: int = DEFAULT_MIN_CELL_K,
) -> dict[str, Any]:
    """Roll up FL EViD 5-min check-ins to county-day-hour with k>=11 & SQLite reconciliation."""
    if min_k < DEFAULT_MIN_CELL_K:
        raise ValueError(f"min_k must be >= {DEFAULT_MIN_CELL_K}, got {min_k}")
    with open_curated_duckdb() as con:
        sqlite_rows = con.execute(
            f"""
            SELECT
                TRY_CAST(TRIM(election_label) AS BIGINT),
                UPPER(TRIM(county)),
                CAST(SUM(checkin_count) AS BIGINT)
            FROM read_parquet({_sql_str(str(evid_sqlite_path))})
            WHERE LOWER(TRIM(source_table)) = 'evid'
              AND TRY_CAST(TRIM(election_label) AS BIGINT) IS NOT NULL
              AND TRIM(COALESCE(county, '')) <> ''
            GROUP BY 1, 2
            """
        ).fetchall()
        sqlite_by_cy = {(int(yr), str(cc)): int(tot) for yr, cc, tot in sqlite_rows}

        evid_cy_rows = con.execute(
            f"""
            SELECT CAST(election_year AS BIGINT), UPPER(TRIM(county_code)),
                   CAST(SUM(total_checkins) AS BIGINT)
            FROM read_parquet({_sql_str(str(evid_5min_path))})
            GROUP BY 1, 2
            """
        ).fetchall()
        evid_by_cy = {(int(yr), str(cc)): int(tot) for yr, cc, tot in evid_cy_rows}

        hourly_rows = con.execute(
            f"""
            SELECT
                CAST(election_year AS BIGINT),
                UPPER(TRIM(state_abbr)),
                TRIM(county_fips_2022),
                UPPER(TRIM(county_code)),
                MAX(TRIM(county_name)),
                TRIM(voting_date),
                CAST(bucket_hour_local AS BIGINT),
                CAST(COUNT(DISTINCT polling_location) AS BIGINT),
                CAST(COUNT(*) AS BIGINT),
                CAST(SUM(total_checkins) AS BIGINT),
                CAST(SUM(after_7pm_checkins) AS BIGINT),
                BOOL_OR(COALESCE(demographic_suppressed_flag, TRUE)),
                CAST(SUM(white_checkins_k11) AS BIGINT),
                CAST(SUM(black_checkins_k11) AS BIGINT),
                CAST(SUM(hispanic_checkins_k11) AS BIGINT),
                CAST(SUM(asian_other_unknown_checkins_k11) AS BIGINT)
            FROM read_parquet({_sql_str(str(evid_5min_path))})
            WHERE election_year IS NOT NULL
              AND TRIM(COALESCE(county_fips_2022, '')) <> ''
              AND TRIM(COALESCE(voting_date, '')) <> ''
              AND bucket_hour_local IS NOT NULL
            GROUP BY 1, 2, 3, 4, 6, 7
            ORDER BY 1, 2, 3, 6, 7
            """
        ).fetchall()

    for cy_key, evid_tot in evid_by_cy.items():
        sq_tot = sqlite_by_cy.get(cy_key)
        if sq_tot is not None and abs(sq_tot - evid_tot) > max(200, int(0.01 * evid_tot)):
            raise ValueError(
                f"FL EViD SQLite reconciliation mismatch for {cy_key}: "
                f"sqlite={sq_tot} vs 5min={evid_tot}"
            )

    by_day: dict[tuple[int, str, str], list[int]] = {}
    by_cy: dict[tuple[int, str], list[int]] = {}
    for idx, row in enumerate(hourly_rows):
        by_day.setdefault((int(row[0]), str(row[2]), str(row[5])), []).append(idx)
        by_cy.setdefault((int(row[0]), str(row[2])), []).append(idx)

    def _a7_safe(raw_tot: int, raw_a7: int) -> bool:
        return raw_a7 == 0 or (
            raw_a7 >= min_k and (raw_tot - raw_a7 == 0 or raw_tot - raw_a7 >= min_k)
        )

    suppressed = [
        (0 < int(r[9]) < min_k) or not _a7_safe(int(r[9]), int(r[10])) for r in hourly_rows
    ]
    # Pass 1: county-day complementary suppression (no multi-hour day left with n_sup == 1).
    for idxs in by_day.values():
        if len(idxs) > 1 and sum(suppressed[i] for i in idxs) == 1:
            cands = [
                (int(hourly_rows[i][9]), i)
                for i in idxs
                if int(hourly_rows[i][9]) > 0 and not suppressed[i]
            ]
            if cands:
                suppressed[min(cands)[1]] = True

    # Pass 2: county-year complementary suppression (no county-year left with n_sup == 1
    # or exact-pin / small residual slack rem_cy - (n_sup - 1) <= min_k).
    for idxs in by_cy.values():
        while len(idxs) > 1:
            n_sup = sum(suppressed[i] for i in idxs)
            rem_cy = sum(int(hourly_rows[i][9]) for i in idxs if suppressed[i])
            if n_sup == 0 or (n_sup >= 2 and rem_cy >= min_k and rem_cy - (n_sup - 1) > min_k):
                break
            cands = [
                (int(hourly_rows[i][9]), i)
                for i in idxs
                if int(hourly_rows[i][9]) > 0 and not suppressed[i]
            ]
            if not cands:
                break
            pick = min(cands)[1]
            suppressed[pick] = True
            # Keep multi-hour day marginals safe if the picked hour now leaves n_sup == 1.
            pick_day = (
                int(hourly_rows[pick][0]),
                str(hourly_rows[pick][2]),
                str(hourly_rows[pick][5]),
            )
            day_idxs = by_day[pick_day]
            if len(day_idxs) > 1 and sum(suppressed[i] for i in day_idxs) == 1:
                day_cands = [
                    (int(hourly_rows[i][9]), i)
                    for i in day_idxs
                    if int(hourly_rows[i][9]) > 0 and not suppressed[i]
                ]
                if day_cands:
                    suppressed[min(day_cands)[1]] = True

    out_rows: list[dict[str, Any]] = []
    for r, is_sup in zip(hourly_rows, suppressed, strict=True):
        yr, st, fips, ccode, cname, vdate, hr = (
            int(r[0]),
            str(r[1]),
            str(r[2]),
            str(r[3]),
            str(r[4]),
            str(r[5]),
            int(r[6]),
        )
        n_loc, n_5m, raw_tot, raw_a7 = int(r[7]), int(r[8]), int(r[9]), int(r[10])
        any_demo_sup = bool(r[11]) or is_sup
        raw_demos = [r[12], r[13], r[14], r[15]]

        if is_sup:
            pub_n5m, pub_tot, pub_a7, demo_sup = None, None, None, True
            pub_demos: list[int | None] = [None, None, None, None]
        else:
            pub_tot = raw_tot
            pub_a7 = raw_a7
            demo_ints = [int(v) for v in raw_demos if v is not None]
            demo_ok = (
                not any_demo_sup
                and len(demo_ints) == len(raw_demos)
                and sum(v >= min_k for v in demo_ints) >= 2
                and sum(demo_ints) <= raw_tot
                and not (0 < raw_tot - sum(demo_ints) < min_k)
                and all(v == 0 or (v >= min_k and raw_tot - v >= min_k) for v in demo_ints)
            )
            demo_sup = not demo_ok
            pub_demos = demo_ints if demo_ok else [None, None, None, None]
            is_pigeonhole = n_5m >= 2 and (
                raw_tot - (n_5m - 1) <= min_k
                or (raw_a7 > 0 and raw_a7 - (n_5m - 1) <= min_k)
                or (demo_ok and any(v > 0 and v - (n_5m - 1) <= min_k for v in demo_ints))
            )
            pub_n5m = None if is_pigeonhole else n_5m

        sq_tot = sqlite_by_cy.get((yr, ccode))
        out_rows.append(
            {
                "election_year": yr,
                "state_abbr": st,
                "county_fips_2022": fips,
                "county_code": ccode,
                "county_name": cname,
                "voting_date": vdate,
                "bucket_hour_local": hr,
                "n_polling_locations": n_loc,
                "n_5min_buckets": pub_n5m,
                "total_checkins": pub_tot,
                "after_7pm_checkins": pub_a7,
                "k_suppressed": bool(is_sup),
                "suppression_kind": "k11_suppressed" if is_sup else "none",
                "demographic_suppressed": bool(demo_sup),
                "white_checkins_k11": pub_demos[0],
                "black_checkins_k11": pub_demos[1],
                "hispanic_checkins_k11": pub_demos[2],
                "asian_other_unknown_checkins_k11": pub_demos[3],
                "sqlite_county_year_total": sq_tot,
            }
        )

    tbl = table_from_rows(out_rows, FL_EVID_HOURLY_CHECKINS_SCHEMA)
    _write_table_deterministic(tbl, out_path, FL_EVID_HOURLY_CHECKINS_SCHEMA)
    return validate_curated_topic_parquet("silver_fl_evid_hourly_checkins", out_path)


def _aggregate_one_geojson_parquet(
    con: duckdb.DuckDBPyConnection,
    pq_path: Path,
    *,
    silver_r2_key: str,
) -> list[dict[str, Any]]:
    """Aggregate one GeoJSON Silver Parquet reading ONLY non-geometry/non-properties columns."""
    sql = f"""
        SELECT
            TRIM(source_r2_key) AS source_r2_key,
            COALESCE(NULLIF(TRIM(geometry_type), ''), 'Unknown') AS geometry_type,
            CAST(COUNT(*) AS BIGINT) AS feature_count,
            CAST(SUM(CASE WHEN coords_valid IS TRUE THEN 1 ELSE 0 END) AS BIGINT),
            CAST(SUM(CASE WHEN coords_valid IS NOT TRUE THEN 1 ELSE 0 END) AS BIGINT),
            MIN(CASE WHEN coords_valid IS TRUE THEN lon_min END),
            MIN(CASE WHEN coords_valid IS TRUE THEN lat_min END),
            MAX(CASE WHEN coords_valid IS TRUE THEN lon_max END),
            MAX(CASE WHEN coords_valid IS TRUE THEN lat_max END),
            SUM(CASE WHEN coords_valid IS TRUE AND centroid_lon IS NOT NULL
                     THEN centroid_lon ELSE 0.0 END),
            CAST(COUNT(CASE WHEN coords_valid IS TRUE AND centroid_lon IS NOT NULL
                            THEN 1 END) AS BIGINT),
            SUM(CASE WHEN coords_valid IS TRUE AND centroid_lat IS NOT NULL
                     THEN centroid_lat ELSE 0.0 END),
            CAST(COUNT(CASE WHEN coords_valid IS TRUE AND centroid_lat IS NOT NULL
                            THEN 1 END) AS BIGINT)
        FROM read_parquet({_sql_str(str(pq_path))})
        GROUP BY 1, 2
    """
    rows: list[dict[str, Any]] = []
    for rec in con.execute(sql).fetchall():
        raw_key = str(rec[0] or silver_r2_key)
        state_abbr, cohort = infer_geojson_state_and_cohort(silver_r2_key, raw_key)
        rows.append(
            {
                "state_abbr": state_abbr,
                "cohort": cohort,
                "source_r2_key": raw_key,
                "geometry_type": str(rec[1]),
                "feature_count": int(rec[2]),
                "valid_coords_count": int(rec[3]),
                "invalid_coords_count": int(rec[4]),
                "min_lon": None if rec[5] is None else float(rec[5]),
                "min_lat": None if rec[6] is None else float(rec[6]),
                "max_lon": None if rec[7] is None else float(rec[7]),
                "max_lat": None if rec[8] is None else float(rec[8]),
                "centroid_lon_sum": float(rec[9] or 0.0),
                "centroid_lon_n": int(rec[10] or 0),
                "centroid_lat_sum": float(rec[11] or 0.0),
                "centroid_lat_n": int(rec[12] or 0),
            }
        )
    return rows


def _finalize_geojson_coverage(
    partial_rows: Sequence[Mapping[str, Any]], out_path: Path
) -> dict[str, Any]:
    merged: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for r in partial_rows:
        pk = (
            str(r["state_abbr"]),
            str(r["cohort"]),
            str(r["source_r2_key"]),
            str(r["geometry_type"]),
        )
        cur = merged.get(pk)
        if cur is None:
            merged[pk] = dict(r)
        else:
            cur["feature_count"] += int(r["feature_count"])
            cur["valid_coords_count"] += int(r["valid_coords_count"])
            cur["invalid_coords_count"] += int(r["invalid_coords_count"])
            for k, fn in (("min_lon", min), ("min_lat", min), ("max_lon", max), ("max_lat", max)):
                if r[k] is not None:
                    cur[k] = r[k] if cur[k] is None else fn(cur[k], r[k])
            cur["centroid_lon_sum"] += float(r["centroid_lon_sum"])
            cur["centroid_lon_n"] += int(r["centroid_lon_n"])
            cur["centroid_lat_sum"] += float(r["centroid_lat_sum"])
            cur["centroid_lat_n"] += int(r["centroid_lat_n"])

    final_rows: list[dict[str, Any]] = []
    for pk in sorted(merged.keys()):
        cur = merged[pk]
        lon_n, lat_n = int(cur["centroid_lon_n"]), int(cur["centroid_lat_n"])
        final_rows.append(
            {
                "state_abbr": pk[0],
                "cohort": pk[1],
                "source_r2_key": pk[2],
                "geometry_type": pk[3],
                "feature_count": int(cur["feature_count"]),
                "valid_coords_count": int(cur["valid_coords_count"]),
                "invalid_coords_count": int(cur["invalid_coords_count"]),
                "min_lon": cur["min_lon"],
                "min_lat": cur["min_lat"],
                "max_lon": cur["max_lon"],
                "max_lat": cur["max_lat"],
                "centroid_lon_mean": round(cur["centroid_lon_sum"] / lon_n, 6) if lon_n else None,
                "centroid_lat_mean": round(cur["centroid_lat_sum"] / lat_n, 6) if lat_n else None,
            }
        )
    tbl = table_from_rows(final_rows, GEOJSON_PRECINCT_COVERAGE_SCHEMA)
    _write_table_deterministic(tbl, out_path, GEOJSON_PRECINCT_COVERAGE_SCHEMA)
    return validate_curated_topic_parquet("silver_geojson_precinct_coverage", out_path)


def build_geojson_precinct_coverage(
    geojson_files: Sequence[tuple[str, Path]], out_path: Path
) -> dict[str, Any]:
    """Offline builder over local GeoJSON Silver Parquets using projection pushdown."""
    partial: list[dict[str, Any]] = []
    with open_curated_duckdb() as con:
        for silver_key, pq_path in sorted(geojson_files, key=lambda x: x[0]):
            partial.extend(_aggregate_one_geojson_parquet(con, pq_path, silver_r2_key=silver_key))
    return _finalize_geojson_coverage(partial, out_path)


def stream_geojson_precinct_coverage_from_r2(
    artifacts: Sequence[Mapping[str, Any]],
    *,
    client_factory: Callable[[], R2Client],
    checkpoint_path: Path,
    out_path: Path,
    max_workers: int = 4,
) -> dict[str, Any]:
    """Stream all GeoJSON Silver Parquets via temp files + DuckDB projection pushdown."""
    done: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    if checkpoint_path.is_file():
        for ln in checkpoint_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            rec = json.loads(ln)
            done[str(rec["silver_r2_key"])] = (str(rec.get("parquet_sha256") or ""), rec["rows"])

    todo = [
        a
        for a in sorted(artifacts, key=lambda x: str(x["silver_r2_key"]))
        if done.get(str(a["silver_r2_key"]), ("", []))[0] != str(a.get("parquet_sha256") or "")
        or (not str(a.get("parquet_sha256") or "") and str(a["silver_r2_key"]) not in done)
    ]
    if todo:
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        client = client_factory()
        with tempfile.TemporaryDirectory(prefix="dad_w2b_geo_") as td:
            td_path = Path(td)

            def _download_and_agg(art: Mapping[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
                sk = str(art["silver_r2_key"])
                sha = str(art.get("parquet_sha256") or "")
                h8 = hashlib.sha256(sk.encode("utf-8")).hexdigest()[:12]
                tmp_pq = td_path / f"{h8}.parquet"
                try:
                    client.download_to_file(
                        sk,
                        tmp_pq,
                        expected_size=(
                            int(art["parquet_bytes"])
                            if art.get("parquet_bytes") is not None
                            else None
                        ),
                        expected_etag=str(art.get("parquet_md5") or "") or None,
                    )
                    with open_curated_duckdb() as con:
                        rows = _aggregate_one_geojson_parquet(con, tmp_pq, silver_r2_key=sk)
                finally:
                    tmp_pq.unlink(missing_ok=True)
                return sk, sha, rows

            completed = 0
            with (
                ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as pool,
                checkpoint_path.open("a", encoding="utf-8") as ck_fh,
            ):
                futs = [pool.submit(_download_and_agg, art) for art in todo]
                for fut in as_completed(futs):
                    sk, sha, rows = fut.result()
                    done[sk] = (sha, rows)
                    ck_fh.write(
                        json.dumps(
                            {"silver_r2_key": sk, "parquet_sha256": sha, "rows": rows},
                            sort_keys=True,
                        )
                        + "\n"
                    )
                    ck_fh.flush()
                    completed += 1
                    if completed % 50 == 0 or completed == len(todo):
                        logger.info(f"GeoJSON streamed {completed}/{len(todo)} files")

    all_rows: list[dict[str, Any]] = []
    for art in sorted(artifacts, key=lambda x: str(x["silver_r2_key"])):
        all_rows.extend(done[str(art["silver_r2_key"])][1])
    return _finalize_geojson_coverage(all_rows, out_path)
