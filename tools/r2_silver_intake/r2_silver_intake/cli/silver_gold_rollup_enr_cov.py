"""ENR ballot-mode, PDF summary aggregation, and multi-source coverage rollup builders.

Dependency tier 3: imports guards, schemas, ``silver_gold_rollup_io``, and ``gold_bridge``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
import re
from typing import Any

import duckdb
import pyarrow as pa

from r2_silver_intake.cli.silver_gold_rollup_guards import (
    _map_enr_vote_type,
    is_pdf_summary_parquet_key,
)
from r2_silver_intake.cli.silver_gold_rollup_io import _sql_str
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    _EXCLUDED_SURVEY_MARKERS,
    _ISO_DATE_PREFIX_RE,
    _MDY_DATE_RE,
    _RECON_RANK,
    _TRUST_RANK,
    _YEAR_IN_JSON_RE,
    COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
    COVERAGE_SCHEMA,
    ENR_ALL_PRECINCTS_REPORTED_COL,
    ENR_BALLOT_MODE_SCHEMA,
    LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL,
    read_reporting_flag,
)
from r2_silver_intake.intake.gold_bridge import infer_source_trust, resolve_silver_geo
from r2_silver_intake.intake.gold_bridge_cycle import (
    MIN_ELECTION_YEAR,
    default_max_election_year,
)
from r2_silver_intake.io_utils import iter_table_rows


def _normalize_enr_date(raw_date: str) -> str:
    s = (raw_date or "").strip()
    if not s:
        return ""
    m_iso = _ISO_DATE_PREFIX_RE.match(s)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    m_mdy = _MDY_DATE_RE.match(s)
    if m_mdy:
        return f"{m_mdy.group(3)}-{int(m_mdy.group(1)):02d}-{int(m_mdy.group(2)):02d}"
    return ""


def _map_contest_category(raw_contest_type: str) -> str:
    low = (raw_contest_type or "").strip().lower()
    if "rank" in low:
        return "ranked_choice"
    if re.search(r"(?:measure|prop|question|referendum|amendment|bond)", low):
        return "ballot_measure"
    if not low or "candidate" in low:
        return "candidate"
    return "other"


def _build_enr_rollup(
    con: duckdb.DuckDBPyConnection,
    enr_files: Sequence[Path],
    *,
    max_election_year: int | None = None,
) -> tuple[pa.Table, dict[str, Any]]:
    """Build ``silver_enr_ballot_mode_rollup`` with conditional TOTAL drop & party preservation."""
    eff_max_year = default_max_election_year() if max_election_year is None else max_election_year
    empty_enr = pa.Table.from_pylist([], schema=ENR_BALLOT_MODE_SCHEMA)
    if not enr_files:
        return (
            empty_enr,
            {
                "enr_files_read": 0,
                "summary_rows_retained": 0,
                "coexisting_total_and_split_count": 0,
                "fusion_party_double_count_violations": 0,
                "enr_exclusions_by_reason": {},
            },
        )

    file_list_sql = "[" + ", ".join(_sql_str(str(p)) for p in enr_files) + "]"
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _enr_raw AS
        SELECT
            CAST(source_r2_key AS VARCHAR) AS source_r2_key,
            COALESCE(CAST(source_trust AS VARCHAR), '') AS source_trust,
            COALESCE(CAST(election_name AS VARCHAR), '') AS election_name,
            COALESCE(CAST(election_date AS VARCHAR), '') AS election_date,
            COALESCE(CAST(state_abbr AS VARCHAR), '') AS state_abbr,
            COALESCE(CAST(jurisdiction_name AS VARCHAR), '') AS jurisdiction_name,
            COALESCE(CAST(contest_name AS VARCHAR), '') AS contest_name,
            COALESCE(CAST(contest_type AS VARCHAR), '') AS contest_type,
            COALESCE(CAST(choice_name AS VARCHAR), '') AS choice_name,
            COALESCE(CAST(party AS VARCHAR), '') AS party,
            COALESCE(CAST(vote_type AS VARCHAR), '') AS vote_type,
            CAST(vote_for AS BIGINT) AS vote_for,
            COALESCE(CAST(votes AS BIGINT), 0) AS votes,
            CAST(precincts_participating AS BIGINT) AS precincts_participating,
            CAST(precincts_reported AS BIGINT) AS precincts_reported,
            COALESCE(CAST(is_summary AS BOOLEAN), FALSE) AS is_summary
        FROM read_parquet({file_list_sql}, union_by_name=true)
        WHERE is_summary IS FALSE
        """
    )

    # Resolve geo/cycle/trust per unique (source_r2_key, election_name, election_date, state, jur).
    meta_combos = con.execute(
        """
        SELECT DISTINCT
            source_r2_key, source_trust, election_name, election_date, state_abbr, jurisdiction_name
        FROM _enr_raw
        ORDER BY 1, 2, 3, 4, 5, 6
        """
    ).fetchall()

    exclusion_counts: Counter[str] = Counter()
    resolved_rows: list[tuple[Any, ...]] = []
    for srk, strust_raw, ename, edate_raw, st_raw, jname in meta_combos:
        trust = infer_source_trust(srk, existing_trust=strust_raw or None)
        norm_date = _normalize_enr_date(edate_raw)
        geo = resolve_silver_geo(
            srk,
            election_label=f"{ename} {norm_date or edate_raw}".strip(),
            jurisdiction_name=jname,
            state_abbr=st_raw,
            max_election_year=eff_max_year,
        )
        eff_date = (norm_date or geo.election_date or "").strip() or "unknown"
        eff_year = (
            int(eff_date[:4])
            if len(eff_date) >= 4 and eff_date[:4].isdigit()
            else geo.election_year
        )
        if eff_year is None or not geo.geo_code or not geo.state_abbr:
            exclusion_counts["unresolved_year_or_geo"] += 1
            continue
        if not (MIN_ELECTION_YEAR <= int(eff_year) <= eff_max_year):
            exclusion_counts["out_of_range_election_year"] += 1
            continue
        if geo.resolution_method == "state_fallback":
            exclusion_counts["unresolved_county_state_fallback"] += 1
            continue
        resolved_rows.append(
            (
                srk,
                strust_raw,
                ename,
                edate_raw,
                st_raw,
                jname,
                int(eff_year),
                str(geo.state_abbr),
                str(geo.geo_code),
                str(eff_date),
                str(geo.election_type or "unknown"),
                geo.county_fips_2022,
                str(geo.geo_grain),
                str(geo.canonical_geo_label),
                str(trust),
            )
        )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_meta_map (
            source_r2_key VARCHAR,
            raw_source_trust VARCHAR,
            election_name VARCHAR,
            raw_election_date VARCHAR,
            raw_state_abbr VARCHAR,
            jurisdiction_name VARCHAR,
            Year BIGINT,
            State_Abbr VARCHAR,
            geo_code VARCHAR,
            election_date VARCHAR,
            election_type VARCHAR,
            county_fips_2022 VARCHAR,
            geo_grain VARCHAR,
            canonical_geo_label VARCHAR,
            source_trust VARCHAR
        )
        """
    )
    if resolved_rows:
        con.executemany(
            "INSERT INTO _enr_meta_map VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            resolved_rows,
        )

    vt_vals = [str(r[0]) for r in con.execute("SELECT DISTINCT vote_type FROM _enr_raw").fetchall()]
    vt_map_rows = [(v, *_map_enr_vote_type(v)) for v in sorted(vt_vals)]
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _enr_vt_map ("
        "raw_vt VARCHAR, is_total BOOLEAN, vt_canon VARCHAR)"
    )
    if vt_map_rows:
        con.executemany("INSERT INTO _enr_vt_map VALUES (?,?,?)", vt_map_rows)

    ct_vals = [
        str(r[0]) for r in con.execute("SELECT DISTINCT contest_type FROM _enr_raw").fetchall()
    ]
    ct_map_rows = [(c, _map_contest_category(c)) for c in sorted(ct_vals)]
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _enr_ct_map (raw_ct VARCHAR, contest_category VARCHAR)"
    )
    if ct_map_rows:
        con.executemany("INSERT INTO _enr_ct_map VALUES (?,?)", ct_map_rows)

    # First sum precincts within each source_r2_key, keeping party intact for fusion lines.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_file_choice AS
        SELECT
            m.Year,
            m.State_Abbr,
            m.geo_code,
            m.election_date,
            m.election_type,
            m.county_fips_2022,
            m.geo_grain,
            m.canonical_geo_label,
            m.source_trust,
            r.source_r2_key,
            c.contest_category,
            lower(trim(r.contest_name)) AS contest_key,
            lower(trim(r.choice_name)) AS choice_key,
            lower(trim(r.party)) AS party_key,
            v.is_total,
            v.vt_canon AS vote_type_canonical,
            BOOL_AND(r.vote_for IS NOT DISTINCT FROM 1) AS single_vote,
            SUM(r.votes) AS votes,
            MAX(r.precincts_participating) AS precincts_participating,
            MAX(r.precincts_reported) AS precincts_reported
        FROM _enr_raw r
        INNER JOIN _enr_meta_map m
          ON r.source_r2_key = m.source_r2_key
         AND r.source_trust = m.raw_source_trust
         AND r.election_name = m.election_name
         AND r.election_date = m.raw_election_date
         AND r.state_abbr = m.raw_state_abbr
         AND r.jurisdiction_name = m.jurisdiction_name
        INNER JOIN _enr_vt_map v ON r.vote_type = v.raw_vt
        INNER JOIN _enr_ct_map c ON r.contest_type = c.raw_ct
        GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16
        """
    )

    # Conditional TOTAL drop within each (source_r2_key, geo, date, contest, choice, party).
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_no_intra_total AS
        SELECT *
        FROM (
            SELECT
                *,
                COALESCE(precincts_participating, 0) > 0
                    AND COALESCE(precincts_reported, 0) >= precincts_participating
                    AS fully_reported,
                BOOL_OR(NOT is_total) OVER (
                    PARTITION BY source_r2_key, geo_code, election_date,
                                 contest_key, choice_key, party_key
                ) AS file_has_split
            FROM _enr_file_choice
        )
        WHERE NOT (is_total AND file_has_split)
        """
    )

    # Cross-file dedup keeping highest-trust, split-mode, completeness winner per choice+party+mode.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_dedup AS
        SELECT *
        FROM (
            SELECT
                *,
                ROW_NUMBER() OVER (
                    PARTITION BY geo_code, election_date, contest_key, choice_key,
                                 party_key, vote_type_canonical
                    ORDER BY
                        (CASE source_trust
                            WHEN 'official_or_primary' THEN 3
                            WHEN 'civic_or_academic_reference' THEN 2
                            ELSE 1
                         END) DESC,
                        (CASE WHEN file_has_split THEN 1 ELSE 0 END) DESC,
                        fully_reported DESC,
                        COALESCE(precincts_reported, -1) DESC,
                        votes DESC,
                        source_r2_key ASC
                ) AS rn
            FROM _enr_no_intra_total
        )
        WHERE rn = 1
        """
    )

    # Cross-file conditional TOTAL drop if another file provided split modes for same choice+party.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_clean AS
        SELECT *
        FROM (
            SELECT
                *,
                BOOL_OR(vote_type_canonical <> 'all_modes_unsplit') OVER (
                    PARTITION BY geo_code, election_date, contest_key, choice_key, party_key
                ) AS any_split
            FROM _enr_dedup
        )
        WHERE NOT (vote_type_canonical = 'all_modes_unsplit' AND any_split)
        """
    )

    coexist_count = int(
        con.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT geo_code, election_date, contest_key, choice_key, party_key
                FROM _enr_clean
                GROUP BY 1, 2, 3, 4, 5
                HAVING BOOL_OR(vote_type_canonical = 'all_modes_unsplit')
                   AND BOOL_OR(vote_type_canonical <> 'all_modes_unsplit')
            )
            """
        ).fetchall()[0][0]
    )
    fusion_dup_count = int(
        con.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT
                    geo_code, election_date, contest_key,
                    choice_key, party_key, vote_type_canonical
                FROM _enr_clean
                GROUP BY 1, 2, 3, 4, 5, 6
                HAVING COUNT(*) > 1
            )
            """
        ).fetchall()[0][0]
    )

    # Method counts alone cannot distinguish shared contests from disjoint races.
    # Count the union after deduplication, while the normalized contest key is present.
    enr_rows = con.execute(
        """
        WITH contests AS (
            SELECT Year, State_Abbr, geo_code, election_date, election_type, contest_category,
                   source_trust, contest_key, SUM(votes) AS contest_votes,
                   BOOL_AND(single_vote) AS single_vote
            FROM _enr_clean
            GROUP BY ALL
        ), scope AS (
            SELECT Year, State_Abbr, geo_code, election_date, election_type, contest_category,
                   source_trust,
                   CASE WHEN BOOL_AND(contest_key <> '') THEN COUNT(*) END AS distinct_contests,
                   MAX(contest_votes) FILTER (WHERE single_vote AND contest_category = 'candidate'
                                              AND contest_key <> '') AS top_votes
            FROM contests
            GROUP BY ALL
        )
        SELECT
            Year,
            State_Abbr,
            geo_code,
            election_date,
            election_type,
            contest_category,
            vote_type_canonical,
            source_trust,
            MIN(county_fips_2022) AS county_fips_2022,
            MIN(geo_grain) AS geo_grain,
            MIN(canonical_geo_label) AS canonical_geo_label,
            CAST(SUM(votes) AS BIGINT) AS total_votes,
            CAST(COUNT(DISTINCT contest_key) AS BIGINT) AS n_contests,
            -- Keep a matched pair from the largest incomplete contest, if any.
            -- For equally large incomplete contests, show the biggest reporting gap.
            FIRST(precincts_participating ORDER BY fully_reported, precincts_participating DESC)
                AS precincts_participating,
            FIRST(precincts_reported ORDER BY fully_reported, precincts_participating DESC,
                  CASE WHEN fully_reported THEN -precincts_reported ELSE precincts_reported END
                  NULLS LAST) AS precincts_reported,
            BOOL_AND(fully_reported) AS all_precincts_reported,
            CAST(COUNT(DISTINCT source_r2_key) AS BIGINT) AS source_r2_key_count,
            MAX(distinct_contests) AS n_contests_all_methods,
            MAX(top_votes) AS top_contest_votes
        FROM _enr_clean
        JOIN scope USING (Year, State_Abbr, geo_code, election_date, election_type,
                          contest_category, source_trust)
        GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
        ORDER BY 1, 2, 3, 4, 5, 6, 7, 8
        """
    ).fetchall()

    table = pa.Table.from_pylist(
        [
            {
                "Year": int(r[0]),
                "State_Abbr": str(r[1]),
                "geo_code": str(r[2]),
                "election_date": str(r[3]),
                "election_type": str(r[4]),
                "contest_category": str(r[5]),
                "vote_type_canonical": str(r[6]),
                "source_trust": str(r[7]),
                "county_fips_2022": r[8],
                "geo_grain": str(r[9]),
                "canonical_geo_label": str(r[10]),
                "total_votes": int(r[11]),
                "n_contests": int(r[12]),
                "precincts_participating": int(r[13]) if r[13] is not None else None,
                "precincts_reported": int(r[14]) if r[14] is not None else None,
                ENR_ALL_PRECINCTS_REPORTED_COL: bool(r[15]),
                "source_r2_key_count": int(r[16]),
                "n_contests_all_methods": int(r[17]) if r[17] is not None else None,
                "top_contest_votes": int(r[18]) if r[18] is not None else None,
            }
            for r in enr_rows
        ],
        schema=ENR_BALLOT_MODE_SCHEMA,
    )
    metrics = {
        "enr_files_read": len(enr_files),
        "summary_rows_retained": 0,
        "coexisting_total_and_split_count": coexist_count,
        "fusion_party_double_count_violations": fusion_dup_count,
        "enr_exclusions_by_reason": dict(sorted(exclusion_counts.items())),
    }
    return table, metrics


def _build_pdf_summary_agg(
    con: duckdb.DuckDBPyConnection,
    pdf_summary_files: Sequence[Path],
    *,
    max_election_year: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Aggregate official audit/canvass PDF counts from ``*_summary.parquet`` ONLY."""
    eff_max_year = default_max_election_year() if max_election_year is None else max_election_year
    if not pdf_summary_files:
        return (
            [],
            {
                "pdf_summary_files_read": 0,
                "nationscape_rows_excluded": 0,
                "nationscape_rows_retained": 0,
                "non_official_pdf_rows_excluded": 0,
                "pdf_dups_removed": 0,
                "pdf_exclusions_by_reason": {},
            },
        )
    for p in pdf_summary_files:
        if not is_pdf_summary_parquet_key(p.name):
            raise ValueError(f"Refusing non-summary PDF Parquet: {p.name}")

    file_list_sql = "[" + ", ".join(_sql_str(str(p)) for p in pdf_summary_files) + "]"
    raw_rows = con.execute(
        f"""
        SELECT
            COALESCE(CAST(source_r2_key AS VARCHAR), '') AS source_r2_key,
            COALESCE(CAST(source_sha256 AS VARCHAR), '') AS source_sha256,
            COALESCE(CAST(source_group AS VARCHAR), '') AS source_group,
            COALESCE(CAST(source_trust AS VARCHAR), '') AS source_trust,
            COALESCE(CAST(doc_category AS VARCHAR), '') AS doc_category,
            COALESCE(CAST(pii_flagged AS BOOLEAN), FALSE) AS pii_flagged,
            COALESCE(CAST(detected_years_json AS VARCHAR), '') AS detected_years_json,
            COALESCE(CAST(title_preview AS VARCHAR), '') AS title_preview
        FROM read_parquet({file_list_sql}, union_by_name=true)
        ORDER BY source_r2_key ASC, source_sha256 ASC
        """
    ).fetchall()

    seen_sha: set[str] = set()
    nationscape_excluded = 0
    non_official_excluded = 0
    pdf_dups_removed = 0
    exclusion_counts: Counter[str] = Counter()
    agg: dict[tuple[int, str, str, str], dict[str, Any]] = {}

    for srk, sha, sgroup, strust_raw, doc_cat, pii_flagged, years_json, title in raw_rows:
        haystack = f"{srk} {sgroup}".lower()
        if any(marker in haystack for marker in _EXCLUDED_SURVEY_MARKERS):
            nationscape_excluded += 1
            continue
        if pii_flagged:
            exclusion_counts["pii_flagged"] += 1
            continue
        trust = infer_source_trust(srk, existing_trust=strust_raw or None, source_group=sgroup)
        if trust != "official_or_primary":
            non_official_excluded += 1
            continue
        if "::" in srk and sha.strip():
            member_part = srk.split("::", 1)[1].strip().lower()
            dedup_key = f"{sha.strip().lower()}::{member_part}"
        else:
            dedup_key = sha.strip().lower() if sha.strip() else srk.strip().lower()
        if dedup_key in seen_sha:
            pdf_dups_removed += 1
            continue
        seen_sha.add(dedup_key)

        # Ballot-image PDFs embed random hex tabulator IDs (e.g. dbb2018ce77780fa) in OCR
        # previews; resolve them from the outer dated archive key instead of noisy OCR text.
        is_ballot_img = "::" in srk and (
            "ballot_images" in srk.lower() or title.startswith("Cast Vote Record:")
        )
        eff_title = "" if is_ballot_img else title
        geo = resolve_silver_geo(srk, election_label=eff_title, max_election_year=eff_max_year)
        if (not geo.state_abbr or not geo.geo_code) and (
            "nealmcb_auditcenter" in srk.lower() or "state of colorado" in eff_title.lower()
        ):
            geo = resolve_silver_geo(
                srk, election_label=eff_title, state_abbr="CO", max_election_year=eff_max_year
            )
        eff_year = geo.election_year
        if eff_year is None and years_json:
            yrs = [
                int(y)
                for y in _YEAR_IN_JSON_RE.findall(years_json)
                if MIN_ELECTION_YEAR <= int(y) <= eff_max_year
            ]
            if yrs:
                eff_year = max(yrs)
        if eff_year is None or not geo.geo_code or not geo.state_abbr:
            exclusion_counts["unresolved_year_or_geo"] += 1
            continue
        if not (MIN_ELECTION_YEAR <= int(eff_year) <= eff_max_year):
            exclusion_counts["out_of_range_election_year"] += 1
            continue

        pk = (
            int(eff_year),
            str(geo.state_abbr),
            str(geo.geo_code),
            str(geo.election_type or "unknown"),
        )
        if pk not in agg:
            agg[pk] = {
                "Year": pk[0],
                "State_Abbr": pk[1],
                "geo_code": pk[2],
                "election_type": pk[3],
                "county_fips_2022": geo.county_fips_2022,
                "geo_grain": str(geo.geo_grain),
                "canonical_geo_label": str(geo.canonical_geo_label),
                "official_pdf_doc_count": 0,
                "official_audit_pdf_count": 0,
                "official_canvass_pdf_count": 0,
            }
        agg[pk]["official_pdf_doc_count"] += 1
        cat_low = str(doc_cat).strip().lower()
        # A specific document category takes precedence over keywords in the path.
        if cat_low in {"", "official_election_pdf"}:
            if "audit" in srk.lower():
                cat_low = "post_election_audit"
            elif "canvass" in srk.lower():
                cat_low = "canvass_or_reconciliation"
        if cat_low == "post_election_audit":
            agg[pk]["official_audit_pdf_count"] += 1
        elif cat_low == "canvass_or_reconciliation":
            agg[pk]["official_canvass_pdf_count"] += 1

    rows = [agg[k] for k in sorted(agg.keys())]
    metrics = {
        "pdf_summary_files_read": len(pdf_summary_files),
        "nationscape_rows_excluded": nationscape_excluded,
        "nationscape_rows_retained": 0,
        "non_official_pdf_rows_excluded": non_official_excluded,
        "pdf_dups_removed": pdf_dups_removed,
        "pdf_exclusions_by_reason": dict(sorted(exclusion_counts.items())),
    }
    return rows, metrics


def _build_coverage_rollup(
    forensics_table: pa.Table,
    enr_table: pa.Table,
    pdf_rows: Sequence[Mapping[str, Any]],
) -> pa.Table:
    """Combine CVR, ENR, and official PDF coverage at ``(Year, State_Abbr, geo_code, type)``."""
    buckets: dict[tuple[int, str, str, str], dict[str, Any]] = {}

    def _ensure_bucket(
        pk: tuple[int, str, str, str],
        cfips: str | None,
        grain: str,
        label: str,
    ) -> dict[str, Any]:
        if pk not in buckets:
            buckets[pk] = {
                "Year": pk[0],
                "State_Abbr": pk[1],
                "geo_code": pk[2],
                "election_type": pk[3],
                "county_fips_2022": cfips,
                "geo_grain": grain,
                "canonical_geo_label": label,
                "has_official_cvr": False,
                "has_mirror_cvr": False,
                "_cvr_best_rank": (-1, ""),
                "cvr_residual_reporting_mode": None,
                "cvr_reconciliation_grade": None,
                "has_enr": False,
                COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL: False,
                "enr_has_ballot_modes": False,
                "official_pdf_doc_count": 0,
                "official_audit_pdf_count": 0,
                "official_canvass_pdf_count": 0,
            }
        else:
            b = buckets[pk]
            if b["county_fips_2022"] is None and cfips is not None:
                b["county_fips_2022"] = cfips
            if not b["geo_grain"] and grain:
                b["geo_grain"] = grain
            if not b["canonical_geo_label"] and label:
                b["canonical_geo_label"] = label
        return buckets[pk]

    for row in iter_table_rows(forensics_table):
        pk = (
            int(row["Year"]),
            str(row["State_Abbr"]),
            str(row["geo_code"]),
            str(row["election_type"]),
        )
        b = _ensure_bucket(
            pk, row["county_fips_2022"], str(row["geo_grain"]), str(row["canonical_geo_label"])
        )
        lane = str(row["trust_lane"])
        if lane == "official":
            b["has_official_cvr"] = True
        elif lane in {"civic_reference", "third_party_mirror"}:
            b["has_mirror_cvr"] = True
        else:
            raise ValueError(f"Unknown CVR trust_lane={lane!r} for {pk!r}")
        grade = row["reconciliation_grade"]
        rank = (
            _TRUST_RANK.get(str(row["source_trust"]), 0),
            _RECON_RANK.get(grade, 0),
        )
        if rank > b["_cvr_best_rank"]:
            b["_cvr_best_rank"] = rank
            b["cvr_residual_reporting_mode"] = str(row["residual_reporting_mode"])
            b["cvr_reconciliation_grade"] = grade

    for row in iter_table_rows(enr_table):
        pk = (
            int(row["Year"]),
            str(row["State_Abbr"]),
            str(row["geo_code"]),
            str(row["election_type"]),
        )
        b = _ensure_bucket(
            pk, row["county_fips_2022"], str(row["geo_grain"]), str(row["canonical_geo_label"])
        )
        row_all_reported = read_reporting_flag(
            row,
            ENR_ALL_PRECINCTS_REPORTED_COL,
            LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL,
        )
        b[COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL] = (
            not b["has_enr"] or b[COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL]
        ) and row_all_reported
        b["has_enr"] = True
        if str(row["vote_type_canonical"]) != "all_modes_unsplit":
            b["enr_has_ballot_modes"] = True

    for row in pdf_rows:
        pk = (
            int(row["Year"]),
            str(row["State_Abbr"]),
            str(row["geo_code"]),
            str(row["election_type"]),
        )
        b = _ensure_bucket(
            pk, row["county_fips_2022"], str(row["geo_grain"]), str(row["canonical_geo_label"])
        )
        b["official_pdf_doc_count"] += int(row["official_pdf_doc_count"])
        b["official_audit_pdf_count"] += int(row["official_audit_pdf_count"])
        b["official_canvass_pdf_count"] += int(row["official_canvass_pdf_count"])

    out_rows = []
    for pk in sorted(buckets.keys()):
        item = dict(buckets[pk])
        item.pop("_cvr_best_rank", None)
        out_rows.append(item)
    return pa.Table.from_pylist(out_rows, schema=COVERAGE_SCHEMA)
