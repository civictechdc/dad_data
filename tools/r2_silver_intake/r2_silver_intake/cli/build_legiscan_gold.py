"""Offline streaming DuckDB builder for LegiScan GAITS Pro 2007-2027 Gold Parquet mirrors.

Dependency tier 3: DuckDB + PyArrow + stdlib, read-only local/R2 LegiScan inputs, zero R2 writes.
Entrypoints: ``classify_election_bill``, ``build_legiscan_gold``, ``main``.
Attribution: LegiScan GAITS Pro datasets under confirmed CC BY 4.0 attribution.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
import json
import os
from pathlib import Path
import re
import resource
import tempfile
import time
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
)
from r2_silver_intake.io_utils import apply_default_file_mode

DEFAULT_MEMORY_LIMIT = "1536MB"
DEFAULT_MAX_TEMP_SIZE = "8GiB"
MAX_MIRROR_PARQUET_BYTES = 5_000_000
R2_LEGISCAN_PREFIX = "raw/legiscan-gaits-pro-2007-2027"
FEDERAL_STATE_ID = 52

BILLS_SUMMARY_FILENAME = "legiscan_election_bills_summary.parquet"
ROLLCALLS_FILENAME = "legiscan_election_rollcalls.parquet"
CROSSWALK_FILENAME = "legiscan_legislator_crosswalk.parquet"
TEXTS_INDEX_FILENAME = "legiscan_bill_texts_2025_2026_index.parquet"

FORBIDDEN_LEGISCAN_COLUMNS: frozenset[str] = frozenset(
    {
        "bio_json",
        "legislator_first_name",
        "legislator_middle_name",
        "legislator_last_name",
        "first_name",
        "last_name",
        "dob",
        "birth_date",
        "ssn",
        "voter_id",
        "voter_name",
    }
)

CATEGORY_PRIORITY: tuple[str, ...] = (
    "absentee_mail_ballot",
    "voter_registration_nvra",
    "redistricting_reapportionment",
    "election_admin_audit_hava",
    "elections_voting_core",
    "subject_election",
)

# Lossless fast pre-screen: every token in ELECTION_PATTERNS contains one of these substrings.
_FAST_PRESCREEN_PATTERN = (
    r"elect|vot|ballot|suffrag|disenfranch|enfranch|redistrict|reapportion|gerrymander|"
    r"poll|precinct|absentee|drop\s*box|signature\s+verif|nvra|hava|uocava|canvass|"
    r"recount|audit|tabulat|hand\s+count|list\s+maint|registration\s+roll|motor\s+voter|"
    r"preregistration|photo\s+id|same[\s-]day|congressional\s+district|legislative\s+district|"
    r"apportionment\s+commission"
)
_FAST_PRESCREEN_RE = re.compile(_FAST_PRESCREEN_PATTERN, re.IGNORECASE)

ELECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "elections_voting_core",
        re.compile(
            r"\b(?:elections?|electoral\s+(?:college|vote|board|commission|district|system|process|count)|"
            r"voting\s+(?:rights?|machines?|systems?|equipment|centers?|locations?|places?|booths?|hours?|"
            r"early|mail|absentee|laws?|methods?|access|procedures?|districts?|precincts?|integrity|"
            r"security|rolls?|lists?|fraud|drop\s*box(?:es)?|in[\s-]person|ranked[\s-]choice|"
            r"instant[\s-]runoff|approval|curbside|provisional|overseas|military|eligibility|age)|"
            r"early\s+voting|in[\s-]person\s+voting|mail[\s-]in\s+voting|vote[\s-]by[\s-]mail|"
            r"ranked[\s-]choice\s+voting|right\s+to\s+vote|voter(?:s)?|ballot(?:s|ing)?|"
            r"suffrage|disenfranchis\w*|enfranchis\w*|primary\s+election|general\s+election|"
            r"special\s+election|runoff\s+election|municipal\s+election|presidential\s+elector)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "voter_registration_nvra",
        re.compile(
            r"\b(?:voter\s+registration|automatic\s+voter|same[\s-]day\s+(?:voter\s+)?registration|"
            r"online\s+voter\s+registration|voter\s+rolls?|voter\s+lists?|"
            r"voter\s+list\s+maintenance|list\s+maintenance|registration\s+rolls?|"
            r"nvra|national\s+voter\s+registration\s+act|motor\s+voter|"
            r"electronic\s+registration\s+information\s+center|preregistration\s+of\s+voters|"
            r"voter\s+identification|voter\s+id\b|photo\s+id\s+(?:to\s+vote|for\s+voting|for\s+voters))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "absentee_mail_ballot",
        re.compile(
            r"\b(?:absentee\s+(?:ballot|vot\w+|application|request)|"
            r"mail[\s-]in\s+ballot|vote[\s-]by[\s-]mail|postal\s+ballot|"
            r"ballot\s+drop\s*box(?:es)?|drop\s*box(?:es)?\s+(?:for\s+)?ballot|"
            r"ballot\s+harvest\w*|ballot\s+cur(?:e|ing)|ballot\s+return|"
            r"ballot\s+tracking|ballot\s+chain\s+of\s+custody|"
            r"signature\s+verification\s+(?:of|for|on)\s+(?:ballot|absentee|mail|voter)|"
            r"uocava|overseas\s+voter|military\s+voter|provisional\s+ballot)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "election_admin_audit_hava",
        re.compile(
            r"\b(?:poll\s+workers?|election\s+(?:workers?|officials?|judges?|inspectors?|administrat\w+|"
            r"board|commission|observers?|watchers?|challengers?|canvass\w*|recount\w*|audit\w*|"
            r"security|equipment|systems?|machines?|day|precinct|district|code|law|laws|contest|"
            r"certification|fraud|integrity|interference|funding|grants?)|"
            r"polling\s+(?:place|location|site|station|center|hours)s?|"
            r"post[\s-]election\s+audit|risk[\s-]limiting\s+audit|ballot\s+audit|"
            r"hand\s+count\s+(?:of\s+)?(?:ballot|vote)|"
            r"tabulat(?:or|ing|ion)\s+(?:machine|equipment|ballot|vote)|"
            r"hava\b|help\s+america\s+vote\s+act|voting\s+rights\s+act|"
            r"precinct\s+consolidation|election\s+recount|"
            r"canvass(?:ing)?\s+(?:board|of\s+votes|of\s+ballots|of\s+elections))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "redistricting_reapportionment",
        re.compile(
            r"\b(?:redistricting|reapportionment|gerrymander\w*|"
            r"congressional\s+districts?|legislative\s+districts?|"
            r"apportionment\s+commission|independent\s+redistricting)\b",
            re.IGNORECASE,
        ),
    ),
)

SUBJECT_ELECTION_RE = re.compile(
    r"\b(?:elections?|voting|voters?|ballots?|absentee|redistricting|reapportionment|"
    r"suffrage|polling|precincts?|electoral|voter\s+registration|primaries|runoff|"
    r"initiative\s+and\s+referendum|recall\s+elections?)\b",
    re.IGNORECASE,
)
FALSE_POSITIVE_ONLY_RE = re.compile(
    r"\b(?:election\s+of\s+remedies|tax\s+election|elective\s+share|"
    r"homeowners?\s+association|condominium\s+(?:board|association)|"
    r"corporate\s+election|board\s+of\s+directors\s+election|"
    r"retirement\s+election|benefit\s+election|coverage\s+election|"
    r"pass[\s-]through\s+entity\s+tax\s+election|s[\s-]corporation\s+election)\b",
    re.IGNORECASE,
)
_CORE_CONFIRM_RE = re.compile(
    r"\b(?:voter|ballot|polling|precinct|suffrage|absentee|redistricting)\b", re.IGNORECASE
)
# Words that name an election in a bill about something else. Georgia's titles for property tax
# breaks end in "a referendum, [...] mandatory execution of election, and judicial remedies": 65 of
# the 94 acts of 2025 that the patterns above find (Georgia Laws 2025, volumes 1 and 2).
IN_PASSING_RE = re.compile(
    r"\b(?:mandatory\s+execution\s+of\s+(?:an?\s+|the\s+)?elections?|elections?\s+to\s+opt\s+(?:in|out))\b",
    re.IGNORECASE,
)

BILLS_SUMMARY_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("jurisdiction_code", pa.string()),
        ("State_Abbr", pa.string()),
        ("is_federal_congress", pa.bool_()),
        ("session_id", pa.int64()),
        ("primary_sponsor_party", pa.string()),
        ("election_match_category", pa.string()),
        ("bill_count", pa.int64()),
        ("enacted_count", pa.int64()),
        ("rollcall_bill_count", pa.int64()),
        ("html_text_count", pa.int64()),
    ]
)

ROLLCALLS_SCHEMA = pa.schema(
    [
        ("roll_call_id", pa.int64()),
        ("bill_id", pa.int64()),
        ("session_id", pa.int64()),
        ("Year", pa.int64()),
        ("year_end", pa.int64()),
        ("jurisdiction_code", pa.string()),
        ("State_Abbr", pa.string()),
        ("is_federal_congress", pa.bool_()),
        ("congress", pa.int64()),
        ("congress_bill_id", pa.string()),
        ("bill_number", pa.string()),
        ("bill_title", pa.string()),
        ("bill_status", pa.int64()),
        ("bill_enacted", pa.bool_()),
        ("vote_date", pa.string()),
        ("vote_desc", pa.string()),
        ("yea", pa.int64()),
        ("nay", pa.int64()),
        ("nv", pa.int64()),
        ("absent", pa.int64()),
        ("total", pa.int64()),
        ("passed", pa.bool_()),
        ("chamber", pa.string()),
        ("chamber_id", pa.int64()),
    ]
)

CROSSWALK_SCHEMA = pa.schema(
    [
        ("people_id", pa.int64()),
        ("person_hash", pa.string()),
        ("bioguide_id", pa.string()),
        ("opensecrets_id", pa.string()),
        ("votesmart_id", pa.int64()),
        ("ftm_eid", pa.int64()),
        ("knowwho_pid", pa.int64()),
        ("ballotpedia", pa.string()),
        ("state_id", pa.int64()),
        ("jurisdiction_code", pa.string()),
        ("State_Abbr", pa.string()),
        ("is_federal_congress", pa.bool_()),
        ("party_id", pa.int64()),
        ("party", pa.string()),
        ("role_id", pa.int64()),
        ("role", pa.string()),
        ("legislator_name", pa.string()),
        ("district", pa.string()),
        ("state_federal", pa.int64()),
        ("committee_sponsor", pa.int64()),
        ("committee_id", pa.int64()),
        ("first_seen_year", pa.int64()),
        ("last_seen_year", pa.int64()),
        ("sessions_seen_count", pa.int64()),
        ("parties_seen", pa.string()),
        ("roles_seen", pa.string()),
        ("districts_seen", pa.string()),
    ]
)

TEXTS_INDEX_SCHEMA = pa.schema(
    [
        ("doc_id", pa.int64()),
        ("bill_id", pa.int64()),
        ("session_id", pa.int64()),
        ("Year", pa.int64()),
        ("jurisdiction_code", pa.string()),
        ("State_Abbr", pa.string()),
        ("is_federal_congress", pa.bool_()),
        ("bill_number", pa.string()),
        ("enacted", pa.bool_()),
        ("status", pa.int64()),
        ("text_type", pa.string()),
        ("text_date", pa.string()),
        ("mime", pa.string()),
        ("mime_id", pa.int64()),
        ("is_non_pdf_html", pa.bool_()),
        ("decoded_bytes", pa.int64()),
        ("md5", pa.string()),
        ("md5_matches_api", pa.bool_()),
        ("sha256", pa.string()),
        ("rel_path", pa.string()),
    ]
)


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _configure_duckdb(
    con: duckdb.DuckDBPyConnection,
    *,
    temp_directory: Path,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
) -> None:
    con.execute(
        f"SET memory_limit={_sql_str(memory_limit)}; SET threads=1; "
        f"SET preserve_insertion_order=false; SET temp_directory={_sql_str(str(temp_directory))}; "
        f"SET max_temp_directory_size={_sql_str(DEFAULT_MAX_TEMP_SIZE)};"
    )


def _fetch_arrow(con: duckdb.DuckDBPyConnection, query: str) -> pa.Table:
    rel = con.sql(query)
    return rel.to_arrow_table() if hasattr(rel, "to_arrow_table") else rel.fetch_arrow_table()


def select_primary_category(categories: Sequence[str]) -> str:
    """Return one deterministic primary election category from matched categories."""
    cat_set = {c.strip() for c in categories if c and c.strip()}
    for preferred in CATEGORY_PRIORITY:
        if preferred in cat_set:
            return preferred
    return sorted(cat_set)[0] if cat_set else "elections_voting_core"


def classify_election_bill(
    title: str | None, description: str | None, subjects: Sequence[str]
) -> str | None:
    """Return primary election category for an election-related bill, or None if non-election."""
    subj_match = any(
        s and SUBJECT_ELECTION_RE.search(s) and not FALSE_POSITIVE_ONLY_RE.search(s)
        for s in subjects
    )
    blob = IN_PASSING_RE.sub(" ", f"{title or ''}\n{description or ''}")
    text_cats: list[str] = []
    if _FAST_PRESCREEN_RE.search(blob):
        text_cats = [cname for cname, pat in ELECTION_PATTERNS if pat.search(blob)]
        if text_cats == ["elections_voting_core"] and not subj_match:
            if FALSE_POSITIVE_ONLY_RE.search(blob) and not _CORE_CONFIRM_RE.search(blob):
                text_cats = []
    cats = (["subject_election"] if subj_match else []) + text_cats
    return select_primary_category(cats) if cats else None


def _write_deterministic_parquet(table: pa.Table, out_path: Path, schema: pa.Schema) -> None:
    aligned = table.cast(schema.remove_metadata())
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out_path.parent, prefix=f".{out_path.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = Path(fh.name)
        pq.write_table(
            aligned,
            tmp_path,
            compression="zstd",
            compression_level=9,
            use_dictionary=True,
            write_statistics=True,
            row_group_size=max(aligned.num_rows, 1),
        )
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, out_path)
        tmp_path = None
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _validate_gold_parquet(
    out_path: Path,
    pk_cols: Sequence[str],
    *,
    expected_schema: pa.Schema,
    temp_directory: Path,
    memory_limit: str,
) -> dict[str, Any]:
    """Fail closed on >5 MB size, forbidden PII columns, 'US' in State_Abbr, or duplicate PKs."""
    size_bytes = out_path.stat().st_size
    if size_bytes > MAX_MIRROR_PARQUET_BYTES:
        raise ValueError(
            f"{out_path.name} exceeds 5 MB limit: {size_bytes:,} > {MAX_MIRROR_PARQUET_BYTES:,}"
        )
    actual_cols = set(pq.read_schema(out_path).names)
    leaked = sorted(actual_cols & FORBIDDEN_LEGISCAN_COLUMNS)
    if leaked:
        raise ValueError(f"{out_path.name} contains forbidden columns: {leaked}")
    if actual_cols != set(expected_schema.names):
        raise ValueError(
            f"{out_path.name} schema mismatch: "
            f"{sorted(actual_cols)} != {sorted(expected_schema.names)}"
        )
    pk_expr = ", ".join(f'"{c}"' for c in pk_cols)
    con = duckdb.connect(":memory:")
    try:
        _configure_duckdb(con, temp_directory=temp_directory, memory_limit=memory_limit)
        total, uniq, us_state, bad_fed, fed_rows = con.execute(
            f"""
            SELECT count(*), count(DISTINCT ({pk_expr})),
                   count(*) FILTER (WHERE upper(coalesce("State_Abbr", '')) = 'US'),
                   count(*) FILTER (
                       WHERE is_federal_congress IS NULL
                          OR (
                              is_federal_congress
                              AND ("State_Abbr" IS NOT NULL OR jurisdiction_code <> 'US')
                          ) OR (
                              NOT is_federal_congress
                              AND (
                                  "State_Abbr" IS NULL
                                  OR jurisdiction_code = 'US'
                                  OR "State_Abbr" <> jurisdiction_code
                              )
                          )
                   ),
                   count(*) FILTER (WHERE is_federal_congress)
            FROM read_parquet({_sql_str(str(out_path))})
            """
        ).fetchone()
    finally:
        con.close()
    if total == 0 or total != uniq:
        raise ValueError(f"{out_path.name} PK/empty failure: rows={total}, distinct_pk={uniq}")
    if us_state > 0 or bad_fed > 0:
        raise ValueError(
            f"{out_path.name} violated state_id=52 / US federal guard: "
            f"us_in_state_abbr={us_state}, bad_fed_guard={bad_fed}"
        )
    sha_hex, md5_hex, _ = sha256_and_md5_file(out_path)
    return {
        "filename": out_path.name,
        "rows": int(total),
        "federal_rows": int(fed_rows),
        "bytes": int(size_bytes),
        "sha256": sha_hex,
        "md5": md5_hex,
        "mirror_key": f"raw/dad_data_mirrors/{sha_hex}/{out_path.name}",
    }


def _build_bills_and_rollcalls_from_yearly(
    *,
    con: duckdb.DuckDBPyConnection,
    yearly_dirs: Mapping[str, Mapping[int, Path]],
    crosswalk_path: Path,
    work_dir: Path,
) -> tuple[pa.Table, pa.Table]:
    """Stream year-by-year 2007..2027 raw LegiScan tables to build bills summary & rollcalls."""
    summary_parts: list[Path] = []
    rollcall_parts: list[Path] = []
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE people_party AS "
        f"SELECT CAST(people_id AS BIGINT) AS people_id, nullif(trim(party), '') AS party "
        f"FROM read_parquet({_sql_str(str(crosswalk_path))})"
    )
    fed_cond = (
        f"coalesce(b.state_id, 0) = {FEDERAL_STATE_ID} "
        "OR upper(trim(coalesce(b.state_abbr, ''))) = 'US'"
    )

    for year in sorted(yearly_dirs["bills"]):
        bills_file = yearly_dirs["bills"][year]
        subj_by_bill: dict[int, list[str]] = defaultdict(list)
        subj_file = yearly_dirs.get("bill_subjects", {}).get(year)
        if subj_file and subj_file.is_file():
            subj_hits = con.execute(
                f"""
                SELECT CAST(bill_id AS BIGINT), subject_name
                FROM read_parquet({_sql_str(str(subj_file))})
                WHERE bill_id IS NOT NULL AND subject_name IS NOT NULL
                  AND regexp_matches(subject_name, '(?i){SUBJECT_ELECTION_RE.pattern}')
                """
            ).fetchall()
            for bid, sname in subj_hits:
                subj_by_bill[int(bid)].append(str(sname))

        con.register(
            "yr_subj_ids",
            pa.table({"bill_id": pa.array(sorted(subj_by_bill), type=pa.int64())}),
        )
        candidates = con.execute(
            f"""
            SELECT CAST(b.bill_id AS BIGINT), b.title, b.description
            FROM read_parquet({_sql_str(str(bills_file))}) b
            LEFT JOIN yr_subj_ids s ON s.bill_id = CAST(b.bill_id AS BIGINT)
            WHERE b.bill_id IS NOT NULL
              AND (
                  s.bill_id IS NOT NULL
                  OR regexp_matches(
                      coalesce(b.title, '') || ' ' || coalesce(b.description, ''),
                      '(?i){_FAST_PRESCREEN_PATTERN}'
                  )
              )
            """
        ).fetchall()
        con.unregister("yr_subj_ids")

        elec_ids: list[int] = []
        elec_cats: list[str] = []
        for bid, title, desc in candidates:
            cat = classify_election_bill(title, desc, subj_by_bill.get(int(bid), ()))
            if cat is not None:
                elec_ids.append(int(bid))
                elec_cats.append(cat)
        if not elec_ids:
            continue

        con.register(
            "yr_elec",
            pa.table(
                {
                    "bill_id": pa.array(elec_ids, type=pa.int64()),
                    "election_match_category": pa.array(elec_cats, type=pa.string()),
                }
            ),
        )
        sp_file = yearly_dirs.get("bill_sponsors", {}).get(year)
        if sp_file and sp_file.is_file():
            con.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE yr_primary_party AS
                SELECT bill_id, party AS primary_sponsor_party FROM (
                    SELECT bs.bill_id, coalesce(nullif(trim(bs.party), ''), pp.party) AS party,
                           row_number() OVER (
                               PARTITION BY bs.bill_id
                               ORDER BY CASE WHEN bs.sponsor_type_id = 1 THEN 0 ELSE 1 END,
                                        coalesce(bs.sponsor_order, 999999),
                                        coalesce(bs.people_id, 0)
                           ) AS rn
                    FROM read_parquet({_sql_str(str(sp_file))}) bs
                    SEMI JOIN yr_elec e ON e.bill_id = bs.bill_id
                    LEFT JOIN people_party pp ON pp.people_id = bs.people_id
                ) t WHERE rn = 1
                """
            )
        else:
            con.execute(
                "CREATE OR REPLACE TEMP TABLE yr_primary_party "
                "(bill_id BIGINT, primary_sponsor_party VARCHAR)"
            )

        tx_file = yearly_dirs.get("bill_texts", {}).get(year)
        if tx_file and tx_file.is_file():
            con.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE yr_latest_mime AS
                SELECT bill_id, lower(trim(coalesce(mime, ''))) = 'text/html' AS is_html FROM (
                    SELECT bt.bill_id, bt.mime,
                           row_number() OVER (
                               PARTITION BY bt.bill_id
                               ORDER BY CASE WHEN bt.date = '0000-00-00'
                                             THEN '' ELSE coalesce(bt.date, '') END DESC,
                                        CASE bt.type_id WHEN 6 THEN 60 WHEN 5 THEN 50 WHEN 4 THEN 40
                                            WHEN 3 THEN 30 WHEN 14 THEN 25 WHEN 10 THEN 25
                                            WHEN 2 THEN 20 WHEN 1 THEN 10 ELSE 5 END DESC,
                                        coalesce(bt.doc_id, 0) DESC
                           ) AS rn
                    FROM read_parquet({_sql_str(str(tx_file))}) bt
                    SEMI JOIN yr_elec e ON e.bill_id = bt.bill_id
                ) t WHERE rn = 1
                """
            )
        else:
            con.execute(
                "CREATE OR REPLACE TEMP TABLE yr_latest_mime (bill_id BIGINT, is_html BOOLEAN)"
            )

        rc_file = yearly_dirs.get("rollcalls", {}).get(year)
        if rc_file and rc_file.is_file():
            con.execute(
                f"CREATE OR REPLACE TEMP TABLE yr_rc_bills AS "
                f"SELECT DISTINCT rc.bill_id FROM read_parquet({_sql_str(str(rc_file))}) rc "
                f"SEMI JOIN yr_elec e ON e.bill_id = rc.bill_id"
            )
            rc_part = work_dir / f"rc_{year}.parquet"
            con.execute(
                f"""
                COPY (
                    SELECT CAST(rc.roll_call_id AS BIGINT) AS roll_call_id,
                           CAST(rc.bill_id AS BIGINT) AS bill_id,
                           CAST(rc.session_id AS BIGINT) AS session_id,
                           CAST(b.year_start AS BIGINT) AS "Year",
                           CAST(b.year_end AS BIGINT) AS year_end,
                           CASE WHEN {fed_cond} THEN 'US'
                                ELSE upper(trim(b.state_abbr)) END AS jurisdiction_code,
                           CASE WHEN {fed_cond} THEN NULL
                                ELSE upper(trim(b.state_abbr)) END AS "State_Abbr",
                           ({fed_cond}) AS is_federal_congress,
                           CAST(b.congress AS BIGINT) AS congress,
                           CAST(b.congress_bill_id AS VARCHAR) AS congress_bill_id,
                           CAST(b.bill_number AS VARCHAR) AS bill_number,
                           CAST(b.title AS VARCHAR) AS bill_title,
                           CAST(b.status AS BIGINT) AS bill_status,
                           (coalesce(b.status, 0) = 4) AS bill_enacted,
                           CAST(rc.date AS VARCHAR) AS vote_date,
                           CAST(rc."desc" AS VARCHAR) AS vote_desc,
                           CAST(rc.yea AS BIGINT) AS yea,
                           CAST(rc.nay AS BIGINT) AS nay,
                           CAST(rc.nv AS BIGINT) AS nv,
                           CAST(rc.absent AS BIGINT) AS absent,
                           CAST(rc.total AS BIGINT) AS total,
                           CASE WHEN rc.passed IS NOT NULL THEN (rc.passed <> 0) END AS passed,
                           CAST(rc.chamber AS VARCHAR) AS chamber,
                           CAST(rc.chamber_id AS BIGINT) AS chamber_id
                    FROM read_parquet({_sql_str(str(rc_file))}) rc
                    JOIN yr_elec e ON e.bill_id = rc.bill_id
                    JOIN read_parquet({_sql_str(str(bills_file))}) b ON b.bill_id = rc.bill_id
                ) TO {_sql_str(str(rc_part))} (FORMAT PARQUET, COMPRESSION ZSTD)
                """
            )
            rollcall_parts.append(rc_part)
        else:
            con.execute("CREATE OR REPLACE TEMP TABLE yr_rc_bills (bill_id BIGINT)")

        sum_part = work_dir / f"sum_{year}.parquet"
        con.execute(
            f"""
            COPY (
                SELECT CAST(b.year_start AS BIGINT) AS "Year",
                       CASE WHEN {fed_cond} THEN 'US'
                            ELSE upper(trim(b.state_abbr)) END AS jurisdiction_code,
                       CASE WHEN {fed_cond} THEN NULL
                            ELSE upper(trim(b.state_abbr)) END AS "State_Abbr",
                       ({fed_cond}) AS is_federal_congress,
                       CAST(b.session_id AS BIGINT) AS session_id,
                       coalesce(
                           nullif(trim(sp.primary_sponsor_party), ''), 'UNKNOWN'
                       ) AS primary_sponsor_party,
                       e.election_match_category,
                       CAST(count(*) AS BIGINT) AS bill_count,
                       CAST(
                           count(*) FILTER (WHERE coalesce(b.status, 0) = 4) AS BIGINT
                       ) AS enacted_count,
                       CAST(
                           count(*) FILTER (WHERE rcb.bill_id IS NOT NULL) AS BIGINT
                       ) AS rollcall_bill_count,
                       CAST(
                           count(*) FILTER (WHERE lm.is_html IS TRUE) AS BIGINT
                       ) AS html_text_count
                FROM read_parquet({_sql_str(str(bills_file))}) b
                JOIN yr_elec e ON e.bill_id = b.bill_id
                LEFT JOIN yr_primary_party sp ON sp.bill_id = b.bill_id
                LEFT JOIN yr_rc_bills rcb ON rcb.bill_id = b.bill_id
                LEFT JOIN yr_latest_mime lm ON lm.bill_id = b.bill_id
                GROUP BY 1, 2, 3, 4, 5, 6, 7
            ) TO {_sql_str(str(sum_part))} (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
        summary_parts.append(sum_part)
        con.unregister("yr_elec")

    if summary_parts:
        sum_list = ", ".join(_sql_str(str(p)) for p in summary_parts)
        summary_tbl = _fetch_arrow(
            con,
            f"""
            SELECT "Year", jurisdiction_code, "State_Abbr", is_federal_congress, session_id,
                   primary_sponsor_party, election_match_category,
                   CAST(sum(bill_count) AS BIGINT) AS bill_count,
                   CAST(sum(enacted_count) AS BIGINT) AS enacted_count,
                   CAST(sum(rollcall_bill_count) AS BIGINT) AS rollcall_bill_count,
                   CAST(sum(html_text_count) AS BIGINT) AS html_text_count
            FROM read_parquet([{sum_list}])
            GROUP BY 1, 2, 3, 4, 5, 6, 7 ORDER BY 1, 2, 5, 6, 7
            """,
        )
    else:
        summary_tbl = pa.Table.from_pylist([], schema=BILLS_SUMMARY_SCHEMA)
    if rollcall_parts:
        rc_list = ", ".join(_sql_str(str(p)) for p in rollcall_parts)
        rollcalls_tbl = _fetch_arrow(
            con, f"SELECT * FROM read_parquet([{rc_list}]) ORDER BY roll_call_id"
        )
    else:
        rollcalls_tbl = pa.Table.from_pylist([], schema=ROLLCALLS_SCHEMA)
    return summary_tbl, rollcalls_tbl


def build_legiscan_gold(
    *,
    output_dir: Path,
    crosswalk_parquet: Path,
    bill_texts_index_parquet: Path,
    yearly_dirs: Mapping[str, Mapping[int, Path]],
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
) -> dict[str, Any]:
    """Build all 4 deterministic LegiScan Gold Parquet mirrors (<= 5 MB each)."""
    t0 = time.monotonic()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="legiscan_gold_work_") as td_str:
        work = Path(td_str)
        spill = work / "spill"
        spill.mkdir()
        con = duckdb.connect(":memory:")
        try:
            _configure_duckdb(con, temp_directory=spill, memory_limit=memory_limit)
            summary_tbl, rollcalls_tbl = _build_bills_and_rollcalls_from_yearly(
                con=con, yearly_dirs=yearly_dirs, crosswalk_path=crosswalk_parquet, work_dir=work
            )
            cw_fed = (
                f"coalesce(state_id, 0) = {FEDERAL_STATE_ID} "
                "OR upper(trim(coalesce(state_abbr, ''))) = 'US'"
            )
            crosswalk_tbl = _fetch_arrow(
                con,
                f"""
                SELECT CAST(people_id AS BIGINT) AS people_id,
                       CAST(person_hash AS VARCHAR) AS person_hash,
                       nullif(trim(CAST(bioguide_id AS VARCHAR)), '') AS bioguide_id,
                       nullif(trim(CAST(opensecrets_id AS VARCHAR)), '') AS opensecrets_id,
                       CAST(votesmart_id AS BIGINT) AS votesmart_id,
                       CAST(ftm_eid AS BIGINT) AS ftm_eid,
                       CAST(knowwho_pid AS BIGINT) AS knowwho_pid,
                       nullif(trim(CAST(ballotpedia AS VARCHAR)), '') AS ballotpedia,
                       CAST(state_id AS BIGINT) AS state_id,
                       CASE WHEN {cw_fed} THEN 'US'
                            ELSE upper(trim(state_abbr)) END AS jurisdiction_code,
                       CASE WHEN {cw_fed} THEN NULL
                            ELSE upper(trim(state_abbr)) END AS "State_Abbr",
                       ({cw_fed}) AS is_federal_congress,
                       CAST(party_id AS BIGINT) AS party_id,
                       nullif(trim(CAST(party AS VARCHAR)), '') AS party,
                       CAST(role_id AS BIGINT) AS role_id,
                       nullif(trim(CAST(role AS VARCHAR)), '') AS role,
                       nullif(trim(CAST(legislator_name AS VARCHAR)), '') AS legislator_name,
                       nullif(trim(CAST(district AS VARCHAR)), '') AS district,
                       CAST(state_federal AS BIGINT) AS state_federal,
                       CAST(committee_sponsor AS BIGINT) AS committee_sponsor,
                       CAST(committee_id AS BIGINT) AS committee_id,
                       CAST(first_seen_year AS BIGINT) AS first_seen_year,
                       CAST(last_seen_year AS BIGINT) AS last_seen_year,
                       CAST(sessions_seen_count AS BIGINT) AS sessions_seen_count,
                       nullif(trim(CAST(parties_seen AS VARCHAR)), '') AS parties_seen,
                       nullif(trim(CAST(roles_seen AS VARCHAR)), '') AS roles_seen,
                       nullif(trim(CAST(districts_seen AS VARCHAR)), '') AS districts_seen
                FROM read_parquet({_sql_str(str(crosswalk_parquet))}) ORDER BY people_id
                """,
            )
            tx_fed = "upper(trim(coalesce(state_abbr, ''))) = 'US'"
            texts_tbl = _fetch_arrow(
                con,
                f"""
                SELECT CAST(doc_id AS BIGINT) AS doc_id,
                       CAST(bill_id AS BIGINT) AS bill_id,
                       CAST(session_id AS BIGINT) AS session_id,
                       CAST(year_start AS BIGINT) AS "Year",
                       CASE WHEN {tx_fed} THEN 'US'
                            ELSE upper(trim(state_abbr)) END AS jurisdiction_code,
                       CASE WHEN {tx_fed} THEN NULL
                            ELSE upper(trim(state_abbr)) END AS "State_Abbr",
                       ({tx_fed}) AS is_federal_congress,
                       CAST(bill_number AS VARCHAR) AS bill_number,
                       (coalesce(enacted, 0) <> 0 OR coalesce(status, 0) = 4) AS enacted,
                       CAST(status AS BIGINT) AS status,
                       CAST(text_type AS VARCHAR) AS text_type,
                       CAST(text_date AS VARCHAR) AS text_date,
                       CAST(mime AS VARCHAR) AS mime,
                       CAST(mime_id AS BIGINT) AS mime_id,
                       (lower(trim(coalesce(mime, ''))) = 'text/html'
                        OR lower(trim(coalesce(rel_path, ''))) LIKE '%.html'
                        OR lower(trim(coalesce(rel_path, ''))) LIKE '%.htm') AS is_non_pdf_html,
                       CAST(decoded_bytes AS BIGINT) AS decoded_bytes,
                       CAST(md5 AS VARCHAR) AS md5,
                       CAST(md5_matches_api AS BOOLEAN) AS md5_matches_api,
                       CAST(sha256 AS VARCHAR) AS sha256,
                       CAST(rel_path AS VARCHAR) AS rel_path
                FROM read_parquet({_sql_str(str(bill_texts_index_parquet))}) ORDER BY doc_id
                """,
            )
        finally:
            con.close()

        assert_no_private_leaks(texts_tbl.column("rel_path").to_pylist(), label="rel_path")
        outputs = [
            (
                BILLS_SUMMARY_FILENAME,
                summary_tbl,
                BILLS_SUMMARY_SCHEMA,
                (
                    "Year",
                    "jurisdiction_code",
                    "session_id",
                    "primary_sponsor_party",
                    "election_match_category",
                ),
            ),
            (ROLLCALLS_FILENAME, rollcalls_tbl, ROLLCALLS_SCHEMA, ("roll_call_id",)),
            (CROSSWALK_FILENAME, crosswalk_tbl, CROSSWALK_SCHEMA, ("people_id",)),
            (TEXTS_INDEX_FILENAME, texts_tbl, TEXTS_INDEX_SCHEMA, ("doc_id",)),
        ]
        artifacts: dict[str, dict[str, Any]] = {}
        for fname, tbl, schema, pk in outputs:
            out_path = output_dir / fname
            _write_deterministic_parquet(tbl, out_path, schema)
            artifacts[fname] = _validate_gold_parquet(
                out_path,
                pk,
                expected_schema=schema,
                temp_directory=spill,
                memory_limit=memory_limit,
            )

    max_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss_mib = max_rss / (1024 * 1024) if os.uname().sysname == "Darwin" else max_rss / 1024
    report = {
        "artifacts": artifacts,
        "election_bills_total": int(sum(summary_tbl.column("bill_count").to_pylist())),
        "election_bills_enacted": int(sum(summary_tbl.column("enacted_count").to_pylist())),
        "election_rollcalls_total": artifacts[ROLLCALLS_FILENAME]["rows"],
        "legislators_total": artifacts[CROSSWALK_FILENAME]["rows"],
        "bill_texts_2025_2026_total": artifacts[TEXTS_INDEX_FILENAME]["rows"],
        "bill_texts_2025_2026_non_pdf_html": int(
            sum(1 for v in texts_tbl.column("is_non_pdf_html").to_pylist() if v)
        ),
        "peak_rss_mib": round(peak_rss_mib, 1),
        "elapsed_seconds": round(time.monotonic() - t0, 2),
    }
    assert_no_private_leaks(report, label="legiscan_gold_report")
    return report


def _ensure_local_or_r2(
    local_candidate: Path, r2_key: str, cache_dir: Path, downloader: Callable[[str, Path], Path]
) -> Path:
    if local_candidate.is_file():
        return local_candidate
    cached = cache_dir / r2_key.removeprefix(f"{R2_LEGISCAN_PREFIX}/")
    if cached.is_file():
        return cached
    cached.parent.mkdir(parents=True, exist_ok=True)
    return downloader(r2_key, cached)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build 4 LegiScan Gold Parquet mirrors (<= 5 MB each)."
    )
    parser.add_argument(
        "--output-dir", type=Path, default=Path.home() / ".cache" / "dad-data-wave2c"
    )
    parser.add_argument(
        "--legiscan-dir",
        type=Path,
        default=Path.home() / "Work" / "corpora" / "legiscan-gaits-pro-2007-2027",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=Path.home() / ".cache" / "dad-data-wave2c" / "inputs" / "legiscan",
    )
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    parser.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    parser.add_argument("--memory-limit", default=DEFAULT_MEMORY_LIMIT)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    holder: list[R2Client] = []

    def _client() -> R2Client:
        if not holder:
            token = load_r2_token(env_var="R2_ADMIN_TOKEN", env_file=args.env_file)
            holder.append(R2Client(account_id=args.account_id, bucket=args.bucket, token=token))
        return holder[0]

    def _download_r2(r2_key: str, dest: Path) -> Path:
        _client().download_to_file(r2_key, dest)
        return dest

    crosswalk_path = _ensure_local_or_r2(
        args.legiscan_dir / "parquet_consolidated" / "legiscan_people_crosswalk.parquet",
        f"{R2_LEGISCAN_PREFIX}/parquet_consolidated/legiscan_people_crosswalk.parquet",
        args.cache_dir,
        _download_r2,
    )
    texts_index_path = _ensure_local_or_r2(
        args.legiscan_dir
        / "election_bill_texts_2025_2026"
        / "election_bill_texts_2025_2026_index.parquet",
        f"{R2_LEGISCAN_PREFIX}/election_bill_texts_2025_2026/election_bill_texts_2025_2026_index.parquet",
        args.cache_dir,
        _download_r2,
    )
    needed_tables = ("bills", "bill_subjects", "bill_sponsors", "rollcalls", "bill_texts")
    yearly_dirs: dict[str, dict[int, Path]] = {t: {} for t in needed_tables}
    for tname in needed_tables:
        local_tdir = args.legiscan_dir / "parquet_by_year" / tname
        cached_tdir = args.cache_dir / "parquet_by_year" / tname
        src_dir = (
            local_tdir
            if (local_tdir.is_dir() and any(local_tdir.glob("*.parquet")))
            else cached_tdir
        )
        if src_dir.is_dir() and any(src_dir.glob("*.parquet")):
            for p in sorted(src_dir.glob("*.parquet")):
                if p.stem.isdigit():
                    yearly_dirs[tname][int(p.stem)] = p
        else:
            for obj in _client().list_objects(
                prefix=f"{R2_LEGISCAN_PREFIX}/parquet_by_year/{tname}/"
            ):
                stem = Path(obj.key).stem
                if obj.key.endswith(".parquet") and stem.isdigit():
                    dest = cached_tdir / Path(obj.key).name
                    if not dest.is_file():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        _client().download_to_file(obj.key, dest)
                    yearly_dirs[tname][int(stem)] = dest

    report = build_legiscan_gold(
        output_dir=args.output_dir,
        crosswalk_parquet=crosswalk_path,
        bill_texts_index_parquet=texts_index_path,
        yearly_dirs=yearly_dirs,
        memory_limit=args.memory_limit,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
