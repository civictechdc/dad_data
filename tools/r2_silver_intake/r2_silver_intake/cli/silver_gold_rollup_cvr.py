"""Benchmark loading and CVR forensics/ballot-method DuckDB rollup builders.

Dependency tier 3: imports guards, schemas, ``silver_gold_rollup_io``, and ``gold_bridge``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa

from r2_silver_intake.cli.silver_gold_rollup_guards import (
    CVR_FORENSICS_PK,
    CVR_TOTAL_MASK_COLUMNS,
    DEFAULT_MIN_CELL_K,
    _apply_k11_and_complementary_suppression,
    _map_voting_method_group,
    _top_of_ticket_priority,
    mask_writein_votes_k11,
)
from r2_silver_intake.cli.silver_gold_rollup_io import _sql_str
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    _EXPLICIT_VOTE_FOR_1_RE,
    _METADATA_CONTEST_NAMES_SQL,
    _MULTI_SEAT_CONTEST_RE,
    _NUMERIC_VERSION_CONTEST_RE_SQL,
    _NYC_CHOICE_NON1_RE_SQL,
    _OVERLAPPING_FULL_SCOPES,
    _RESIDUAL_RANK,
    CVR_BALLOT_METHOD_SCHEMA,
    CVR_FORENSICS_SCHEMA,
)
from r2_silver_intake.intake.gold_bridge import (
    CvrKeyCandidate,
    enforce_trust_reconciliation,
    resolve_silver_geo,
)
from r2_silver_intake.intake.gold_bridge import (
    select_canonical_cvr_keys as _select_canonical_cvr_keys,
)
from r2_silver_intake.intake.gold_bridge_cycle import (
    MIN_ELECTION_YEAR,
    default_max_election_year,
    is_us_presidential_contest,
)


def _contest_pools(
    contests: Sequence[dict[str, Any]],
    *,
    bench_f: float | None,
    election_type: str = "",
) -> tuple[Sequence[dict[str, Any]], Sequence[dict[str, Any]]]:
    """Return candidates for the turnout check and single-winner contests for residual totals."""
    single_seat = [c for c in contests if not c["is_multi_seat_pattern"]]
    candidates = single_seat or contests
    ceiling = None
    if bench_f is not None and bench_f > 0:
        ceiling = 1.10 * bench_f
    elif len(candidates) >= 4:
        # Find the largest >=3-contest sheet cluster near the top of the file (idx <= 8,
        # sheet_count >= 100). Allow 1.0% spread only at idx <= 2 (handling single/double-race
        # outliers above minor ballot-style variation) and require tight 0.1% sheet parity at
        # deeper idx 3..8 so sub-county municipal/school staircases cannot trigger false collapses.
        ranked = sorted(candidates, key=lambda c: c["contest_ballots"], reverse=True)
        counts = [c["contest_ballots"] for c in ranked]
        top_count = counts[0]
        top_is_vf1 = bool(_EXPLICIT_VOTE_FOR_1_RE.search(ranked[0]["contest_name"]))
        sheet_count: float | None = None
        for idx in range(min(9, len(counts) - 2)):
            hi = counts[idx]
            if hi < 100:
                break
            tol = 0.01 if idx <= 2 else 0.001
            if hi - counts[idx + 2] <= tol * hi:
                sheet_count = hi
                break
        if sheet_count is not None and not top_is_vf1:
            is_primary = election_type in ("primary", "primary_runoff")
            min_ratio = 1.80 if is_primary else 1.35
            ratio = top_count / sheet_count
            above = [c for c in ranked if c["contest_ballots"] > 1.15 * sheet_count]
            near_top = [c for c in above if c["contest_ballots"] >= 0.80 * top_count]
            if min_ratio <= ratio <= 12.0 and (
                len(near_top) == 1 or (not is_primary and sheet_count >= 0.20 * top_count)
            ):
                ceiling = 1.15 * sheet_count

    screened = candidates
    if ceiling is not None:
        screened = [c for c in candidates if c["contest_ballots"] <= ceiling]
    # Preserve the turnout comparison if every contest fails either screen. Never
    # include its fallback in the single-winner numerator or denominator.
    return screened or candidates, screened if single_seat else []


def _select_top_contest(pool: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Prefer a top-of-ticket contest among those within 2% of the largest count."""
    max_ballots = max(c["contest_ballots"] for c in pool)
    return max(
        (c for c in pool if c["contest_ballots"] >= 0.98 * max_ballots),
        key=lambda c: (
            _top_of_ticket_priority(c["contest_name"]),
            c["contest_ballots"],
            -len(c["contest_name"]),
        ),
    )


def _canonical_source_group(r2_key: str) -> str:
    norm = (r2_key or "").replace("\\", "/").strip()
    for prefix in ("raw/fetched-tier-bc/", "raw/tier-bc-harvests/", "raw/"):
        if norm.startswith(prefix):
            rest = norm[len(prefix) :]
            return rest.split("/", 1)[0] or "unknown"
    return norm.split("/", 1)[0] or "unknown"


def _is_multi_seat_contest_name(contest_name: str) -> bool:
    name = contest_name or ""
    if _EXPLICIT_VOTE_FOR_1_RE.search(name):
        return False
    return bool(_MULTI_SEAT_CONTEST_RE.search(name))


def _load_benchmark_tables(
    con: duckdb.DuckDBPyConnection,
    benchmark_paths: Mapping[str, Path],
) -> dict[str, Any]:
    """Load pre-aggregated 1:1 county and state benchmark tables into DuckDB."""
    m4_path = _sql_str(str(benchmark_paths["mart-4-polling-access-voter-exp"]))
    m1_path = _sql_str(str(benchmark_paths["mart-1-turnout-residual-votes"]))
    mp_path = _sql_str(str(benchmark_paths["medsl-countypres-clean"]))

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_eavs_county AS
        SELECT
            CAST(Year AS BIGINT) AS Year,
            upper(trim(CAST(State_Abbr AS VARCHAR))) AS State_Abbr,
            lpad(trim(CAST(county_fips_2022 AS VARCHAR)), 5, '0') AS county_fips_2022,
            CASE WHEN COUNT(eavs_turnout_tot) > 0 THEN SUM(CAST(eavs_turnout_tot AS DOUBLE))
                 ELSE NULL END AS benchmark_eavs_turnout_tot
        FROM read_parquet({m4_path})
        WHERE Year IS NOT NULL AND State_Abbr IS NOT NULL
          AND county_fips_2022 IS NOT NULL AND trim(CAST(county_fips_2022 AS VARCHAR)) <> ''
        GROUP BY 1, 2, 3
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_medsl_county AS
        SELECT
            CAST(year AS BIGINT) AS Year,
            upper(trim(CAST(state_po AS VARCHAR))) AS State_Abbr,
            lpad(trim(CAST(medsl_join_fips AS VARCHAR)), 5, '0') AS county_fips_2022,
            CASE WHEN COUNT(total_pres_votes) > 0 THEN SUM(CAST(total_pres_votes AS DOUBLE))
                 ELSE NULL END AS medsl_county_pres_votes
        FROM read_parquet({mp_path})
        WHERE year IS NOT NULL AND state_po IS NOT NULL
          AND medsl_join_fips IS NOT NULL AND trim(CAST(medsl_join_fips AS VARCHAR)) <> ''
        GROUP BY 1, 2, 3
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_state AS
        SELECT
            CAST(Year AS BIGINT) AS Year,
            upper(trim(CAST(State_Abbr AS VARCHAR))) AS State_Abbr,
            COALESCE(
                NULLIF(MAX(CAST(eavs_turnout_tot AS DOUBLE)), 0),
                NULLIF(MAX(CAST(uf_total_ballots_counted AS DOUBLE)), 0),
                NULLIF(MAX(CAST(medsl_pres_total_votes AS DOUBLE)), 0)
            ) AS state_benchmark_votes
        FROM read_parquet({m1_path})
        WHERE Year IS NOT NULL AND State_Abbr IS NOT NULL
        GROUP BY 1, 2
        """
    )
    dup_sql = "SELECT COUNT(*) FROM (SELECT {cols} FROM {tbl} GROUP BY {cols} HAVING COUNT(*) > 1)"
    return {
        "eavs_county_dups": int(
            con.execute(
                dup_sql.format(cols="Year, State_Abbr, county_fips_2022", tbl="_bench_eavs_county")
            ).fetchall()[0][0]
        ),
        "medsl_county_dups": int(
            con.execute(
                dup_sql.format(cols="Year, State_Abbr, county_fips_2022", tbl="_bench_medsl_county")
            ).fetchall()[0][0]
        ),
        "state_dups": int(
            con.execute(dup_sql.format(cols="Year, State_Abbr", tbl="_bench_state")).fetchall()[0][
                0
            ]
        ),
        "eavs_county_rows": int(
            con.execute("SELECT COUNT(*) FROM _bench_eavs_county").fetchall()[0][0]
        ),
        "medsl_county_rows": int(
            con.execute("SELECT COUNT(*) FROM _bench_medsl_county").fetchall()[0][0]
        ),
        "state_rows": int(con.execute("SELECT COUNT(*) FROM _bench_state").fetchall()[0][0]),
    }


def _finalize_cvr_tables(
    forensics_rows: list[dict[str, Any]],
    raw_methods: list[dict[str, Any]],
    *,
    include_hidden: bool = False,
) -> tuple[pa.Table, pa.Table] | tuple[pa.Table, pa.Table, set[tuple[Any, ...]]]:
    """Mask hidden county totals and return groups with any suppressed method for the manifest."""
    methods = _apply_k11_and_complementary_suppression(raw_methods)
    hidden = {
        tuple(r[c] for c in CVR_FORENSICS_PK) for r in methods if r["county_total_ballots"] is None
    }
    if hidden:
        mask = dict.fromkeys(CVR_TOTAL_MASK_COLUMNS) | {"reconciled_vs_official": False}
        forensics_rows = [
            r | mask if tuple(r[c] for c in CVR_FORENSICS_PK) in hidden else r
            for r in forensics_rows
        ]
    tables = (
        pa.Table.from_pylist(forensics_rows, schema=CVR_FORENSICS_SCHEMA),
        pa.Table.from_pylist(methods, schema=CVR_BALLOT_METHOD_SCHEMA),
    )
    if not include_hidden:
        return tables
    # A visible county total minus ranked marks can reveal a suppressed unranked method.
    manifest_mask = hidden.union(
        tuple(r[c] for c in CVR_FORENSICS_PK) for r in methods if r["is_suppressed"]
    )
    return (*tables, manifest_mask)


def _build_cvr_rollups(
    con: duckdb.DuckDBPyConnection,
    cvr_files: Sequence[tuple[str, Path]],
    *,
    max_election_year: int | None = None,
) -> tuple[pa.Table, pa.Table, dict[str, Any]]:
    """Build ``silver_cvr_county_forensics_rollup`` and ``silver_cvr_ballot_method_rollup``."""
    eff_max_year = default_max_election_year() if max_election_year is None else max_election_year
    empty_forensics = pa.Table.from_pylist([], schema=CVR_FORENSICS_SCHEMA)
    empty_methods = pa.Table.from_pylist([], schema=CVR_BALLOT_METHOD_SCHEMA)
    if not cvr_files:
        return (
            empty_forensics,
            empty_methods,
            {
                "cvr_files_read": 0,
                "cvr_exclusions_by_reason": {},
                "metadata_contest_rows_excluded": 0,
                "rcv_rank_non1_rows_excluded": 0,
                "rcv_files_checked": 0,
                "rcv_rank1_raw_votes": 0,
                "rcv_rank1_retained_votes": 0,
                "rcv_rank1_conserved": True,
                "rcv_k11_masked": False,
                "multiseat_violations": 0,
                "benchmark_pre_join_rows": 0,
                "benchmark_post_join_rows": 0,
            },
        )

    # Single-pass streaming pre-aggregation dropping selection_name immediately and
    # short-circuiting regex checks with substring tests (collapses ~19M rows -> compact grain).
    file_map_tbl = pa.Table.from_pydict(
        {
            "filename": [str(lp) for _, lp in cvr_files],
            "bundle_key": [str(bk) for bk, _ in cvr_files],
        },
        schema=pa.schema([("filename", pa.string()), ("bundle_key", pa.string())]),
    )
    con.register("_cvr_file_map", file_map_tbl)
    file_list_sql = "[" + ", ".join(_sql_str(str(lp)) for _, lp in cvr_files) + "]"
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _cvr_agg_all AS
        SELECT
            fm.bundle_key,
            CAST(r.vendor_format AS VARCHAR) AS vendor_format,
            CAST(r.source_r2_key AS VARCHAR) AS source_r2_key,
            CAST(r.source_sha256 AS VARCHAR) AS source_sha256,
            CAST(r.source_trust AS VARCHAR) AS source_trust,
            COALESCE(CAST(r.reconciled_vs_official AS BOOLEAN), FALSE) AS reconciled_vs_official,
            COALESCE(CAST(r.jurisdiction_name AS VARCHAR), '') AS jurisdiction_name,
            COALESCE(CAST(r.election_label AS VARCHAR), '') AS election_label,
            COALESCE(CAST(r.ballot_type AS VARCHAR), '') AS ballot_type,
            COALESCE(CAST(r.contest_name AS VARCHAR), '') AS contest_name,
            COALESCE(CAST(r.is_overvote AS BOOLEAN), FALSE) AS is_overvote,
            COALESCE(CAST(r.is_undervote AS BOOLEAN), FALSE) AS is_undervote,
            COALESCE(CAST(r.is_writein AS BOOLEAN), FALSE) AS is_writein,
            (
                lower(trim(COALESCE(CAST(r.contest_name AS VARCHAR), '')))
                IN {_METADATA_CONTEST_NAMES_SQL}
                OR regexp_matches(
                    trim(COALESCE(CAST(r.contest_name AS VARCHAR), '')),
                    '{_NUMERIC_VERSION_CONTEST_RE_SQL}'
                )
            ) AS is_meta_contest,
            (
                contains(lower(COALESCE(CAST(r.contest_name AS VARCHAR), '')), 'choice')
                OR contains(lower(COALESCE(CAST(r.contest_name AS VARCHAR), '')), 'rank')
            ) AND regexp_matches(
                COALESCE(CAST(r.contest_name AS VARCHAR), ''), '{_NYC_CHOICE_NON1_RE_SQL}'
            ) AS is_rcv_choice_non1,
            contains(lower(COALESCE(CAST(r.ballot_type AS VARCHAR), '')), 'rcv_rank_')
                AS is_rcv_any,
            (
                contains(lower(COALESCE(CAST(r.ballot_type AS VARCHAR), '')), 'rcv_rank_')
                AND regexp_matches(
                    COALESCE(CAST(r.ballot_type AS VARCHAR), ''), '(?i)rcv_rank_1(?:$|[^0-9])'
                )
            ) AS is_rcv_rank1,
            (
                contains(lower(COALESCE(CAST(r.ballot_type AS VARCHAR), '')), 'rcv_rank_')
                AND (
                    contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'exhaust')
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'inactive')
                )
            ) AS is_rcv_exhaustion,
            (
                NOT COALESCE(CAST(r.is_undervote AS BOOLEAN), FALSE)
                AND NOT COALESCE(CAST(r.is_overvote AS BOOLEAN), FALSE)
                AND NOT (
                    contains(lower(COALESCE(CAST(r.ballot_type AS VARCHAR), '')), 'rcv_rank_')
                    AND (
                        contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'exhaust')
                        OR contains(
                            lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'inactive'
                        )
                    )
                )
                AND (
                    contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'under')
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'over')
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'blank')
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'residual')
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'unvoted')
                    OR contains(
                        lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'no selection'
                    )
                )
                AND regexp_matches(
                    lower(trim(COALESCE(CAST(r.selection_name AS VARCHAR), ''))),
                    '(?:under\\s*/\\s*over|over\\s*/\\s*under|blank\\s*/\\s*over|over\\s*/\\s*blank|residual|unvoted|no\\s+selection|blank\\s+ballot)'
                )
            ) AS is_combined_residual,
            CAST(COUNT(*) AS BIGINT) AS row_cnt,
            CAST(SUM(CAST(r.votes AS BIGINT)) AS BIGINT) AS votes
        FROM read_parquet({file_list_sql}, union_by_name=true, filename=true) r
        INNER JOIN _cvr_file_map fm ON r.filename = fm.filename
        WHERE r.votes IS NOT NULL AND r.votes > 0
        GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19
        """
    )

    metadata_contest_rows_excluded, non1_rows, rcv_files_checked = (
        int(x)
        for x in con.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN is_meta_contest THEN row_cnt ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN NOT is_meta_contest
                                   AND ((is_rcv_any AND NOT is_rcv_rank1) OR is_rcv_choice_non1)
                                  THEN row_cnt ELSE 0 END), 0),
                COUNT(DISTINCT CASE WHEN NOT is_meta_contest AND (is_rcv_any OR is_rcv_choice_non1)
                                    THEN source_r2_key ELSE NULL END)
            FROM _cvr_agg_all
            """
        ).fetchall()[0]
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_filtered AS
        SELECT * FROM _cvr_agg_all
        WHERE NOT is_meta_contest AND NOT is_rcv_choice_non1 AND (NOT is_rcv_any OR is_rcv_rank1)
        """
    )

    # Summarize per (bundle_key, source_r2_key, election_label, jurisdiction_name) so multi-county
    # GA zips (all 159 counties inside one source_r2_key) split accurately to county FIPS.
    key_rows = con.execute(
        """
        WITH fmt_ranks AS (
            SELECT bundle_key, source_r2_key, election_label, jurisdiction_name, vendor_format,
                   ROW_NUMBER() OVER (
                       PARTITION BY bundle_key, source_r2_key, election_label, jurisdiction_name
                       ORDER BY SUM(votes) DESC, vendor_format ASC
                   ) AS rn
            FROM _cvr_filtered GROUP BY 1, 2, 3, 4, 5
        ),
        agg AS (
            SELECT
                bundle_key, source_r2_key, election_label, jurisdiction_name,
                MIN(NULLIF(trim(source_sha256), '')) AS source_sha256,
                MIN(NULLIF(trim(source_trust), '')) AS source_trust,
                BOOL_OR(reconciled_vs_official) AS reconciled_vs_official,
                SUM(row_cnt) AS row_count,
                SUM(votes) AS total_votes,
                SUM(CASE WHEN is_undervote AND NOT is_rcv_exhaustion THEN votes ELSE 0 END)
                    AS undervotes,
                SUM(CASE WHEN is_overvote AND NOT is_rcv_exhaustion THEN votes ELSE 0 END)
                    AS overvotes,
                SUM(CASE WHEN is_combined_residual THEN votes ELSE 0 END) AS combined_residual_votes
            FROM _cvr_filtered GROUP BY 1, 2, 3, 4
        )
        SELECT
            a.bundle_key, a.source_r2_key, COALESCE(a.source_sha256, ''),
            COALESCE(a.source_trust, ''), a.reconciled_vs_official, COALESCE(f.vendor_format, ''),
            a.election_label, a.jurisdiction_name, a.row_count, a.total_votes,
            a.undervotes, a.overvotes, a.combined_residual_votes
        FROM agg a
        LEFT JOIN fmt_ranks f
          ON f.bundle_key = a.bundle_key AND f.source_r2_key = a.source_r2_key
         AND f.election_label = a.election_label AND f.jurisdiction_name = a.jurisdiction_name
         AND f.rn = 1
        ORDER BY a.bundle_key ASC, a.source_r2_key ASC,
                 a.election_label ASC, a.jurisdiction_name ASC
        """
    ).fetchall()

    # Count distinct resolved geo_codes per (bundle_key, source_r2_key) so multi-county zips
    # (e.g., GA 2024G/2026P with 159 counties sharing one zip source_sha256) never collapse in
    # Stage 1 SHA-256 dedup while still participating in Stage 1/2 geo+cycle dedup.
    geos_per_source: dict[tuple[str, str], set[str]] = {}
    pre_resolved: list[tuple[Any, ...]] = []
    for row in key_rows:
        bkey, srk, _sha, _st, _rec, _vfmt, elabel, jname, *_rest = row
        geo = resolve_silver_geo(
            srk,
            election_label=elabel,
            jurisdiction_name=jname,
            max_election_year=eff_max_year,
        )
        geos_per_source.setdefault((bkey, srk), set()).add(geo.geo_code)
        pre_resolved.append((row, geo))

    candidates: list[CvrKeyCandidate] = []
    meta_by_key: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row, geo in pre_resolved:
        (bkey, srk, sha, st_raw, rec_flag, vfmt, elabel, jname, rcnt, tvotes, uv, ov, comb) = row
        is_multi_geo_archive = len(geos_per_source.get((bkey, srk), ())) > 1
        scoped_sha = f"{sha}:{geo.geo_code}" if (is_multi_geo_archive and sha) else sha
        candidates.append(
            CvrKeyCandidate(
                source_r2_key=srk,
                source_sha256=scoped_sha,
                source_trust=st_raw,
                vendor_format=vfmt,
                row_count=int(rcnt),
                total_votes=int(tvotes),
                undervotes=int(uv),
                overvotes=int(ov),
                combined_residual_votes=int(comb),
                election_label=elabel,
                jurisdiction_name=jname,
                bundle_key=bkey,
            )
        )
        meta_by_key[(bkey, srk, elabel, jname)] = {
            "election_label": elabel,
            "jurisdiction_name": jname,
            "reconciled_vs_official": bool(rec_flag),
            "geo": geo,
        }

    decisions = _select_canonical_cvr_keys(candidates, max_election_year=eff_max_year)
    exclusion_counts: Counter[str] = Counter()
    kept_map_rows: list[tuple[Any, ...]] = []
    for cand, dec in zip(candidates, decisions, strict=True):
        meta = meta_by_key[
            (cand.bundle_key, cand.source_r2_key, cand.election_label, cand.jurisdiction_name)
        ]
        if not dec.keep:
            exclusion_counts[dec.exclusion_reason or dec.stage] += 1
            continue
        geo = meta["geo"]
        eff_year = dec.election_year if dec.election_year is not None else geo.election_year
        eff_type = dec.election_type or geo.election_type or "unknown"
        if eff_year is None or not dec.geo_code or not geo.state_abbr:
            exclusion_counts["unresolved_year_or_geo"] += 1
            continue
        if not (MIN_ELECTION_YEAR <= int(eff_year) <= eff_max_year):
            exclusion_counts["out_of_range_election_year"] += 1
            continue
        if geo.resolution_method == "state_fallback":
            exclusion_counts["unresolved_county_state_fallback"] += 1
            continue
        kept_map_rows.append(
            (
                cand.bundle_key,
                cand.source_r2_key,
                cand.election_label,
                cand.jurisdiction_name,
                int(eff_year),
                str(geo.state_abbr),
                str(dec.geo_code),
                str(eff_type),
                str(dec.trust_lane),
                geo.county_fips_2022,
                str(geo.geo_grain),
                str(geo.canonical_geo_label),
                str(dec.source_trust),
                enforce_trust_reconciliation(dec.source_trust, meta["reconciled_vs_official"]),
                _canonical_source_group(cand.source_r2_key),
                str(dec.residual_reporting_mode),
                str(dec.contest_scope),
                bool(dec.partial_cvr_coverage),
                str(dec.partial_reason),
            )
        )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_kept_map (
            bundle_key VARCHAR, source_r2_key VARCHAR, election_label VARCHAR,
            jurisdiction_name VARCHAR, Year BIGINT, State_Abbr VARCHAR, geo_code VARCHAR,
            election_type VARCHAR, trust_lane VARCHAR, county_fips_2022 VARCHAR,
            geo_grain VARCHAR, canonical_geo_label VARCHAR, source_trust VARCHAR,
            raw_reconciled BOOLEAN, canonical_source_group VARCHAR,
            residual_reporting_mode VARCHAR, contest_scope VARCHAR,
            partial_cvr_coverage BOOLEAN, partial_reason VARCHAR
        )
        """
    )
    if kept_map_rows:
        # Drop overlapping recount/ballot_review/batch_report scopes when scope='all' exists
        # for the same PK group (e.g., Pueblo CO 2022 recount alongside official full export).
        scopes_by_pk: dict[tuple[Any, ...], set[str]] = {}
        for row in kept_map_rows:
            pk = (row[4], row[5], row[6], row[7], row[8])
            scopes_by_pk.setdefault(pk, set()).add(str(row[16]))
        filtered_kept_rows: list[tuple[Any, ...]] = []
        for row in kept_map_rows:
            pk = (row[4], row[5], row[6], row[7], row[8])
            if "all" in scopes_by_pk[pk] and str(row[16]) in _OVERLAPPING_FULL_SCOPES:
                exclusion_counts["overlapping_full_scope_dropped"] += 1
                continue
            filtered_kept_rows.append(row)
        kept_map_rows = filtered_kept_rows
    if kept_map_rows:
        con.executemany(
            "INSERT INTO _cvr_kept_map VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            kept_map_rows,
        )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_kept AS
        SELECT
            m.Year, m.State_Abbr, m.geo_code, m.election_type, m.trust_lane, m.county_fips_2022,
            m.geo_grain, m.canonical_geo_label, m.election_label, m.source_trust,
            m.canonical_source_group, m.residual_reporting_mode, m.contest_scope,
            m.partial_cvr_coverage, m.partial_reason, f.source_r2_key, f.ballot_type,
            f.contest_name, f.is_undervote, f.is_overvote, f.is_writein, f.is_rcv_rank1,
            f.is_rcv_exhaustion, f.is_combined_residual, f.votes
        FROM _cvr_filtered f
        INNER JOIN _cvr_kept_map m
          ON f.bundle_key = m.bundle_key AND f.source_r2_key = m.source_r2_key
         AND f.election_label = m.election_label AND f.jurisdiction_name = m.jurisdiction_name
        """
    )

    rcv_raw_votes = int(
        con.execute(
            """
            SELECT COALESCE(SUM(f.votes), 0)
            FROM _cvr_filtered f
            INNER JOIN _cvr_kept_map m
              ON f.bundle_key = m.bundle_key AND f.source_r2_key = m.source_r2_key
             AND f.election_label = m.election_label AND f.jurisdiction_name = m.jurisdiction_name
            WHERE f.is_rcv_rank1
            """
        ).fetchall()[0][0]
    )
    # Collect per-PK RCV totals in HUGEINT so multi-group sums never hide a small PK
    # or lose integer precision above 2**53.
    rcv_ret_raw, min_grp_raw, rcv_keys = con.execute(
        f"""
        WITH per_group AS (
            SELECT {", ".join(CVR_FORENSICS_PK)},
                   SUM(CAST(votes AS HUGEINT)) AS group_rcv_votes
            FROM _cvr_kept WHERE is_rcv_rank1
            GROUP BY 1, 2, 3, 4, 5
        )
        SELECT COALESCE(SUM(group_rcv_votes), 0),
               MIN(group_rcv_votes) FILTER (WHERE group_rcv_votes > 0),
               LIST(({", ".join(CVR_FORENSICS_PK)}))
        FROM per_group
        """
    ).fetchone()
    rcv_retained_votes = int(rcv_ret_raw)
    min_grp_rcv = None if min_grp_raw is None else int(min_grp_raw)
    rcv_pk_groups = set(rcv_keys or ())

    contest_rows = con.execute(
        """
        SELECT
            Year, State_Abbr, geo_code, election_type, trust_lane, contest_name,
            SUM(votes) AS contest_ballots,
            SUM(CASE WHEN is_undervote AND NOT is_rcv_exhaustion THEN votes ELSE 0 END)
                AS contest_uv,
            SUM(CASE WHEN is_overvote AND NOT is_rcv_exhaustion THEN votes ELSE 0 END)
                AS contest_ov,
            SUM(CASE WHEN is_combined_residual THEN votes ELSE 0 END) AS contest_comb,
            SUM(CASE WHEN is_writein THEN votes ELSE 0 END) AS contest_wi
        FROM _cvr_kept GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 4, 5, 6
        """
    ).fetchall()

    contests_by_group: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for yr, st, gcode, et, lane, cname, cball, cuv, cov, ccomb, cwi in contest_rows:
        gk = (int(yr), str(st), str(gcode), str(et), str(lane))
        contests_by_group.setdefault(gk, []).append(
            {
                "contest_name": str(cname),
                "contest_ballots": float(cball),
                "contest_uv": float(cuv),
                "contest_ov": float(cov),
                "contest_comb": float(ccomb),
                "contest_res": float(cuv) + float(cov) + float(ccomb),
                "contest_wi": float(cwi),
                "is_multi_seat_pattern": _is_multi_seat_contest_name(str(cname)),
            }
        )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_group_meta AS
        SELECT
            Year, State_Abbr, geo_code, election_type, trust_lane,
            MIN(county_fips_2022) AS county_fips_2022,
            MIN(geo_grain) AS geo_grain,
            MIN(canonical_geo_label) AS canonical_geo_label,
            MIN(CASE WHEN trim(election_label) <> '' THEN election_label ELSE NULL END)
                AS election_label,
            MIN(source_trust) AS source_trust,
            MIN(canonical_source_group) AS canonical_source_group,
            LIST(DISTINCT residual_reporting_mode ORDER BY residual_reporting_mode) AS res_modes,
            LIST(DISTINCT contest_scope ORDER BY contest_scope) AS scopes,
            BOOL_OR(partial_cvr_coverage) AS partial_cvr_coverage,
            LIST(DISTINCT CASE WHEN trim(partial_reason) <> '' THEN partial_reason ELSE NULL END
                 ORDER BY CASE WHEN trim(partial_reason) <> '' THEN partial_reason ELSE NULL END)
                AS partial_reasons,
            COUNT(DISTINCT source_r2_key) AS source_r2_key_count
        FROM _cvr_kept_map GROUP BY 1, 2, 3, 4, 5 ORDER BY 1, 2, 3, 4, 5
        """
    )
    pre_join_rows = int(con.execute("SELECT COUNT(*) FROM _cvr_group_meta").fetchall()[0][0])

    group_meta_rows = con.execute(
        """
        SELECT
            g.Year, g.State_Abbr, g.geo_code, g.election_type, g.trust_lane,
            g.county_fips_2022, g.geo_grain, g.canonical_geo_label,
            COALESCE(g.election_label, ''), g.source_trust, g.canonical_source_group,
            g.res_modes, g.scopes, g.partial_cvr_coverage, g.partial_reasons, g.source_r2_key_count,
            CASE WHEN g.election_type = 'general' THEN e.benchmark_eavs_turnout_tot
                 ELSE NULL END AS benchmark_eavs_turnout_tot,
            CASE
                WHEN g.election_type <> 'general' THEN NULL
                WHEN g.geo_code LIKE 'STATE:%' OR g.geo_code = '11001' THEN
                    COALESCE(NULLIF(e.benchmark_eavs_turnout_tot, 0),
                             NULLIF(s.state_benchmark_votes, 0))
                WHEN g.county_fips_2022 IS NOT NULL THEN
                    COALESCE(NULLIF(e.benchmark_eavs_turnout_tot, 0),
                             NULLIF(m.medsl_county_pres_votes, 0))
                ELSE NULL
            END AS official_benchmark_votes
        FROM _cvr_group_meta g
        LEFT JOIN _bench_eavs_county e
          ON g.Year = e.Year AND g.State_Abbr = e.State_Abbr
         AND g.county_fips_2022 = e.county_fips_2022
        LEFT JOIN _bench_medsl_county m
          ON g.Year = m.Year AND g.State_Abbr = m.State_Abbr
         AND g.county_fips_2022 = m.county_fips_2022
        LEFT JOIN _bench_state s ON g.Year = s.Year AND g.State_Abbr = s.State_Abbr
        ORDER BY g.Year ASC, g.State_Abbr ASC, g.geo_code ASC, g.election_type ASC, g.trust_lane ASC
        """
    ).fetchall()
    post_join_rows = len(group_meta_rows)

    forensics_rows: list[dict[str, Any]] = []
    top_contest_rows: list[tuple[Any, ...]] = []
    multiseat_violations = 0

    for grow in group_meta_rows:
        (
            yr,
            st,
            gcode,
            et,
            lane,
            cfips,
            ggrain,
            clabel,
            elabel,
            strust,
            cgroup,
            res_modes_list,
            scopes_list,
            is_partial,
            partial_reasons_list,
            src_key_count,
            bench_eavs,
            bench_official,
        ) = grow
        gk = (int(yr), str(st), str(gcode), str(et), str(lane))
        contests = contests_by_group.get(gk, [])
        if not contests:
            continue

        res_mode = min(
            (str(m) for m in (res_modes_list or ["separable_explicit"])),
            key=lambda m: (_RESIDUAL_RANK.get(m, 0), m),
        )
        scopes_clean = [str(s) for s in (scopes_list or []) if s]
        contest_scope = scopes_clean[0] if len(scopes_clean) == 1 else "multi_scope"
        partial_reason = ";".join(str(r) for r in (partial_reasons_list or []) if r)

        bench_f = float(bench_official) if bench_official is not None else None
        top_pool, single_winners = _contest_pools(contests, bench_f=bench_f, election_type=str(et))
        top_c = _select_top_contest(top_pool)
        ref_ballots = top_c["contest_ballots"]
        has_major_presidential = any(
            c["contest_ballots"] >= 0.25 * ref_ballots
            and is_us_presidential_contest(c["contest_name"])
            for c in contests
        )
        if int(yr) % 4 != 0 and (
            is_us_presidential_contest(top_c["contest_name"]) or has_major_presidential
        ):
            exclusion_counts["impossible_presidential_year"] += 1
            continue
        if top_c["is_multi_seat_pattern"] and single_winners:
            multiseat_violations += 1
        all_multi_seat = not single_winners and top_c["is_multi_seat_pattern"]
        if all_multi_seat:
            partial_reason = (
                f"{partial_reason};all_multi_seat_contests"
                if partial_reason
                else "all_multi_seat_contests"
            )
        mask_multiseat_special = all_multi_seat and str(et) == "special"
        if not mask_multiseat_special:
            top_contest_rows.append((*gk, top_c["contest_name"]))

        top_name: str = top_c["contest_name"]
        top_ballots: float = top_c["contest_ballots"]
        top_res: float | None = top_c["contest_res"] if single_winners else None
        all_eval: float = sum(c["contest_ballots"] for c in single_winners)
        all_uv: float | None = sum(c["contest_uv"] for c in single_winners)
        all_ov: float | None = sum(c["contest_ov"] for c in single_winners)
        all_res: float | None = sum(c["contest_res"] for c in single_winners)
        # Scope write-in votes to top_contest to match top_contest_ballots_evaluated denominator.
        writein_votes = mask_writein_votes_k11(top_c["contest_wi"], top_ballots)
        top_res_rate = top_res / top_ballots if top_res is not None and top_ballots > 0 else None
        all_res_rate: float | None = (all_res / all_eval) if all_eval > 0 else None

        if is_partial:
            recon_grade = "partial_cvr"
            ratio: float | None = (
                (top_ballots / bench_f) if bench_f is not None and bench_f > 0 else None
            )
        elif bench_f is None or bench_f <= 0:
            recon_grade, ratio = "unbenchmarked", None
        else:
            ratio = top_ballots / bench_f
            if ratio < 0.95:
                recon_grade = "undercount_partial_masked"
            elif ratio > 1.05:
                recon_grade = "overcount_quarantined"
            elif 0.99 <= ratio <= 1.01:
                recon_grade = "reconciled_strict_1pct"
            else:
                recon_grade = "reconciled_within_5pct"

        if res_mode == "candidate_selections_only":
            top_res = top_res_rate = all_uv = all_ov = all_res = all_res_rate = None
        elif res_mode == "combined_residual_only":
            all_uv = all_ov = None

        if recon_grade in ("partial_cvr", "undercount_partial_masked", "overcount_quarantined"):
            top_res_rate = all_res_rate = None
        if recon_grade == "overcount_quarantined":
            top_res = all_uv = all_ov = all_res = None

        reconciled_flag = enforce_trust_reconciliation(
            str(strust),
            str(strust) == "official_or_primary"
            and recon_grade in ("reconciled_strict_1pct", "reconciled_within_5pct"),
        )
        row_out = {
            "Year": int(yr),
            "State_Abbr": str(st),
            "geo_code": str(gcode),
            "election_type": str(et),
            "trust_lane": str(lane),
            "county_fips_2022": cfips,
            "geo_grain": str(ggrain),
            "canonical_geo_label": str(clabel),
            "election_label": str(elabel),
            "source_trust": str(strust),
            "reconciled_vs_official": bool(reconciled_flag),
            "canonical_source_group": str(cgroup),
            "residual_reporting_mode": res_mode,
            "cvr_contest_scope": contest_scope,
            "partial_cvr_coverage": bool(is_partial),
            "partial_reason": partial_reason,
            "top_contest_name": top_name,
            "top_contest_ballots_evaluated": top_ballots,
            "top_contest_residual_votes": top_res,
            "top_contest_residual_vote_rate": top_res_rate,
            "all_contests_ballot_evaluations": all_eval,
            "all_contests_undervotes": all_uv,
            "all_contests_overvotes": all_ov,
            "all_contests_residual_votes": all_res,
            "all_contests_residual_vote_rate": all_res_rate,
            "writein_votes": writein_votes,
            "n_contests": int(len(contests)),
            "official_benchmark_votes": bench_f,
            "benchmark_eavs_turnout_tot": float(bench_eavs) if bench_eavs is not None else None,
            "reconciliation_grade": recon_grade,
            "cvr_vs_official_ratio": ratio,
            "source_r2_key_count": int(src_key_count),
        }
        if mask_multiseat_special:
            # Special all-multi-seat CVRs lack a Vote-For-1 race; mask slot sums so they are
            # never emitted as ballot counts (consistent with Gate 6 null-total contract).
            row_out |= dict.fromkeys(CVR_TOTAL_MASK_COLUMNS) | {"reconciled_vs_official": False}
        forensics_rows.append(row_out)

    # Ballot-method rollup strictly on top_contest_name per PK group (coherently additive).
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_top_contests (
            Year BIGINT, State_Abbr VARCHAR, geo_code VARCHAR,
            election_type VARCHAR, trust_lane VARCHAR, top_contest_name VARCHAR
        )
        """
    )
    if top_contest_rows:
        con.executemany("INSERT INTO _cvr_top_contests VALUES (?,?,?,?,?,?)", top_contest_rows)

    raw_method_rows = con.execute(
        """
        SELECT
            k.Year, k.State_Abbr, k.geo_code, k.election_type, k.trust_lane,
            MIN(k.county_fips_2022) AS county_fips_2022, k.ballot_type, SUM(k.votes) AS ballots
        FROM _cvr_kept k
        INNER JOIN _cvr_top_contests t
          ON k.Year = t.Year AND k.State_Abbr = t.State_Abbr AND k.geo_code = t.geo_code
         AND k.election_type = t.election_type AND k.trust_lane = t.trust_lane
         AND k.contest_name = t.top_contest_name
        GROUP BY 1, 2, 3, 4, 5, 7 ORDER BY 1, 2, 3, 4, 5, 7
        """
    ).fetchall()

    grouped_methods: dict[tuple[Any, ...], dict[str, Any]] = {}
    for yr, st, gcode, et, lane, cfips, btype, ballots in raw_method_rows:
        mgrp = _map_voting_method_group(str(btype))
        mgk = (int(yr), str(st), str(gcode), str(et), str(lane), mgrp)
        if mgk not in grouped_methods:
            grouped_methods[mgk] = {
                "Year": int(yr),
                "State_Abbr": str(st),
                "geo_code": str(gcode),
                "election_type": str(et),
                "trust_lane": str(lane),
                "voting_method_group": mgrp,
                "county_fips_2022": cfips,
                "raw_ballots_cast": 0,
            }
        grouped_methods[mgk]["raw_ballots_cast"] += int(ballots)

    forensics_table, methods_table, manifest_mask = _finalize_cvr_tables(
        forensics_rows, list(grouped_methods.values()), include_hidden=True
    )
    metrics = {
        "cvr_files_read": len(cvr_files),
        "cvr_exclusions_by_reason": dict(sorted(exclusion_counts.items())),
        "metadata_contest_rows_excluded": metadata_contest_rows_excluded,
        "rcv_rank_non1_rows_excluded": non1_rows,
        "rcv_files_checked": rcv_files_checked,
        "rcv_rank1_raw_votes": rcv_raw_votes,
        "rcv_rank1_retained_votes": rcv_retained_votes,
        "rcv_rank1_conserved": rcv_raw_votes == rcv_retained_votes,
        # A rejected contest or small PK can contribute to Gate 5 without a small total.
        "rcv_k11_masked": bool(rcv_pk_groups & manifest_mask)
        or (min_grp_rcv is not None and 0 < min_grp_rcv < DEFAULT_MIN_CELL_K)
        or 0 < rcv_raw_votes < DEFAULT_MIN_CELL_K
        or 0 < rcv_retained_votes < DEFAULT_MIN_CELL_K,
        "multiseat_violations": multiseat_violations,
        "benchmark_pre_join_rows": pre_join_rows,
        "benchmark_post_join_rows": post_join_rows,
    }
    return forensics_table, methods_table, metrics
