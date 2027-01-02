"""Core DuckDB execution engine for real `sources/survey_*.sql` detection checks.

Executes the verbatim SQL tables in `sources/survey_*.sql` and their ODCS quality queries in
`sources/survey_*.json` against either a real EAVS survey corpus or a compact synthetic EAVS fixture.
Never duplicates mock SQL; never emits host paths.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import random
import re
import subprocess
from typing import Any

import duckdb

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "sources"
ASSETS = ROOT / "answers" / "assets"

DEFAULT_SEED = 20270101
DEFAULT_DATE = "2027-01-01"

# Anomaly-detection tables and quality rule IDs from `sources/survey_*.json`.
# Excludes staging tables and meta-completeness / retraction-audit rules.
DETECTION_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("survey_odd_offices", ("number_can_be_right",)),
    ("survey_odd_states", ("fits_its_year",)),
    ("survey_broken_lists", ("lists_fit_their_total",)),
    ("survey_own_sums", ("totals_fit_their_parts",)),
    ("survey_sums", ("totals_keep_their_parts",)),
    ("survey_low_parts", ("low_parts_are_marked",)),
    ("survey_ruled_out_zeros", ("zeros_are_marked",)),
    ("survey_missing_rejections", ("rejections_are_reported",)),
    ("survey_filed_again", ("numbers_are_from_their_year",)),
    ("survey_fixed_shares", ("no_fixed_shares",)),
    ("survey_repeated_answers", ("sections_are_from_their_year",)),
    ("survey_repeated_large_numbers", ("large_numbers_are_from_their_year",)),
    ("survey_same_order", ("offices_keep_their_order",)),
    (
        "survey_slipped_rows",
        (
            "numbers_on_their_own_row",
            "questions_slipped_together",
            "polling_answers_slipped_together",
        ),
    ),
    ("survey_mixed_lists", ("list_in_one_order",)),
    ("survey_traded_rows", ("offices_have_not_traded",)),
    ("survey_traded_answers", ("answers_have_not_traded",)),
    ("survey_traded_questions", ("questions_have_not_traded",)),
    ("survey_crossed_answers", ("no_list_on_other_rows",)),
    ("survey_shifted_parts", ("parts_are_on_their_own_row",)),
    ("survey_state_totals", ("states_add_up",)),
    ("survey_state_files", ("state_files_fit",)),
    ("survey_town_votes", ("town_votes_fit",)),
    (
        "survey_places",
        (
            "registered_voters_fit",
            "ballots_fit",
            "own_counts",
            "ballots_match_president",
            "ballots_match_midterm",
            "state_ballots_match_votes",
        ),
    ),
    ("survey_parts", ("parts_fit",)),
    ("survey_contradictions", ("answers_agree",)),
    ("survey_copied_answers", ("own_numbers",)),
    ("survey_two_answers", ("own_answers", "active_voters_are_no_ballots", "same_voters_fit")),
)

# 25 diverse states (>= 15 offices each, spanning all 4 Census regions, all county-level state-file
# comparison states, and RI's 39 towns so `survey_town_votes` executes on real town data while
# avoiding multi-thousand-town O(N^2) DuckDB blowups on WI/MI/ME/MA).
REAL_BENCHMARK_STATES: tuple[str, ...] = (
    "AL",
    "AZ",
    "CA",
    "CO",
    "FL",
    "GA",
    "IA",
    "ID",
    "IL",
    "IN",
    "KS",
    "MD",
    "MN",
    "NC",
    "NE",
    "NJ",
    "NY",
    "OH",
    "PA",
    "RI",
    "TX",
    "UT",
    "VA",
    "WA",
    "WV",
)
EXTERNAL_DATA_TABLES = frozenset({"survey_state_files", "survey_town_votes"})
STATE_FILE_STATES = frozenset(
    {"AL", "CA", "CO", "CT", "ID", "IN", "MD", "MN", "NC", "NE", "NJ", "TX", "UT", "WA"}
)
TOWN_VOTE_STATES = frozenset({"MA", "ME", "NH", "RI", "VT"})
BASE_INPUT_TABLES = (
    "survey_numbers",
    "survey_unmarked_numbers",
    "survey_counts",
    "survey_place_codes",
)
POPULATION_CHECK_TABLES = frozenset(
    {
        "survey_places",
        "survey_state_totals",
        "survey_two_answers",
        "survey_state_files",
        "survey_town_votes",
    }
)
STATE_SCOPED_PAIR_TABLES = frozenset(
    {"survey_slipped_rows", "survey_traded_rows", "survey_crossed_answers"}
)

SURVEY_COUNTS_NUMERIC_COLS: tuple[str, ...] = (
    "turnout_ed",
    "turnout_ev",
    "turnout_mail",
    "turnout_allmail",
    "turnout_uocava",
    "turnout_prov",
    "regist_actv",
    "regist_inctv",
    "remov_tot",
    "remov_moved",
    "remov_death",
    "remov_convic",
    "remov_novote",
    "confnotc_tot",
    "confnotc_udeliv",
    "confnotc_unret",
    "confnotc_nochange",
    "confnotc_update",
    "mail_trans_tot",
    "mail_ret",
    "mail_count",
    "mail_rej_tot",
    "mail_rej_late",
    "mail_rej_novotersign",
    "mail_rej_nomatchsign",
    "mail_cure_tot",
    "mail_cure_count",
    "mail_cure_rej",
    "prov_tot",
    "prov_countfull",
    "prov_countpart",
    "prov_rej",
    "pworker_tot",
    "pworker_ed",
    "pworker_ev",
    "pworker_new",
    "precinct_tot",
    "pollplace_tot",
    "pollplace_ed_tot",
    "pollplace_ev_tot",
    "dropbox_tot",
    "dropbox_ed_tot",
    "dropbox_ev_tot",
)

CHECK_TESTS_CSV_FIELDS: tuple[str, ...] = (
    "date",
    "planted",
    "caught",
    "unweighted_recall",
    "voter_weighted_recall",
    "small_recall",
    "medium_recall",
    "large_recall",
    "shock_cases",
    "shock_false_positives",
    "shock_fp_rate",
    "rules_checked",
    "rule_tables",
    "seed",
    "git_sha",
    "corpus_mode",
)


@dataclass(frozen=True)
class SurveyPlantedCase:
    case_id: str
    error_class: str
    eavs_row_id: str
    state_abbr: str
    year: int
    office_code: str
    place_id: str
    county_fips: str
    office_name: str
    stratum: str
    voters: int
    questions: tuple[str, ...]
    partner_row_id: str = ""
    partner_place_id: str = ""
    partner_office_name: str = ""


@dataclass(frozen=True)
class ShockCase:
    shock_id: str
    kind: str
    state_abbr: str
    year: int
    offices_modified: int
    description: str


def git_short_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def stratum_for_voters(voters: float) -> str:
    if voters < 5_000:
        return "small"
    if voters < 50_000:
        return "medium"
    return "large"


def open_bounded_duckdb() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET threads = 4")
    con.execute("SET memory_limit = '4GB'")
    con.execute("SET max_temp_directory_size = '4GB'")
    con.execute("SET preserve_insertion_order = false")
    return con


def register_duck_macros(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        "CREATE OR REPLACE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)"
    )
    con.execute(
        "CREATE OR REPLACE MACRO place_key(name) AS regexp_replace(upper(name), '[^A-Z]', '', 'g')"
    )
    con.execute(
        "CREATE OR REPLACE MACRO county_key(name) AS regexp_replace(upper(name), '[^A-Z]', '', 'g')"
    )
    con.execute(
        "CREATE OR REPLACE MACRO with_commas(n) AS format('{:,}', CAST(round(n) AS BIGINT))"
    )
    con.execute("CREATE OR REPLACE MACRO whole(v) AS TRY_CAST(v AS BIGINT)")


def load_repo_csv_contracts(
    con: duckdb.DuckDBPyConnection,
    *,
    include_corrections: bool = True,
    corrections_path: Path | None = None,
) -> None:
    con.execute(
        f"""
        CREATE OR REPLACE TABLE survey_lists AS
        SELECT total, list, question,
          lower(adds_up) = 'true' AS adds_up,
          TRY_CAST(nullif(first_year, '') AS BIGINT) AS first_year,
          TRY_CAST(nullif(last_year, '') AS BIGINT) AS last_year
        FROM read_csv('{SOURCES / "survey_lists.csv"}', all_varchar=true, header=true)
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TABLE survey_limits AS
        SELECT question, limit_question, nullif(with_question, '') AS with_question, reason
        FROM read_csv('{SOURCES / "survey_limits.csv"}', all_varchar=true, header=true)
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TABLE survey_zero_pairs AS
        SELECT question, other_question, CAST(at_least AS BIGINT) AS at_least
        FROM read_csv('{SOURCES / "survey_zero_pairs.csv"}', all_varchar=true, header=true)
        """
    )
    if include_corrections:
        con.execute(
            f"""
            CREATE OR REPLACE TABLE survey_answers AS
            SELECT rule, state_abbr AS "State_Abbr", place_id, year AS years, place_name, reason
            FROM read_csv('{SOURCES / "survey_answers.csv"}', all_varchar=true, header=true)
            """
        )
        corr_csv = corrections_path or (ASSETS / "corrections.csv")
        con.execute(
            f"""
            CREATE OR REPLACE TABLE survey_corrections AS
            SELECT
              erratum_id,
              CAST(year AS BIGINT) AS "Year",
              canonical_geo_id AS place_id,
              concat_ws('|', year, state_abbr, coalesce(nullif(fipscode, ''), 'NA'), jurisdiction_name) AS survey_row,
              min(level) AS level,
              state_abbr AS "State_Abbr",
              bool_or(columns LIKE '%regist\\_*%' ESCAPE '\\' OR columns LIKE '%regist\\_tot%' ESCAPE '\\') AS registered_voters_wrong,
              bool_or(action = 'blank' AND (columns LIKE '%turnout\\_*%' ESCAPE '\\' OR columns LIKE '%turnout\\_tot%' ESCAPE '\\')) AS ballots_wrong,
              max(TRY_CAST(nullif(correct_value, '') AS BIGINT)) FILTER (WHERE action = 'set' AND columns = 'turnout_tot') AS official_ballots,
              max(TRY_CAST(nullif(correct_value, '') AS BIGINT)) FILTER (WHERE action = 'set' AND columns = 'mail_rej_tot') AS official_mail_rejected,
              bool_and(cause = 'rows') AS still_adds_up,
              '^(' || string_agg(replace(replace(columns, '*', '.*'), ';', '|'), '|') || ')$' AS wrong_columns
            FROM read_csv('{corr_csv}', all_varchar=true, header=true)
            WHERE nullif(canonical_geo_id, '') IS NOT NULL
            GROUP BY erratum_id, year, canonical_geo_id, state_abbr, fipscode, jurisdiction_name
            """
        )
    else:
        con.execute(
            'CREATE OR REPLACE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR, place_name VARCHAR, reason VARCHAR)'
        )
        con.execute(
            'CREATE OR REPLACE TABLE survey_corrections (erratum_id VARCHAR, "Year" BIGINT, place_id VARCHAR, survey_row VARCHAR, level VARCHAR, "State_Abbr" VARCHAR, registered_voters_wrong BOOLEAN, ballots_wrong BOOLEAN, official_ballots BIGINT, official_mail_rejected BIGINT, still_adds_up BOOLEAN, wrong_columns VARCHAR)'
        )


def rebuild_derived_survey_helpers(con: duckdb.DuckDBPyConnection) -> None:
    """Rebuild `survey_usual_numbers`, `survey_unmarked_numbers`, `survey_ways_of_voting`, and `survey_counts`."""
    for helper in ("survey_usual_numbers", "survey_unmarked_numbers", "survey_ways_of_voting"):
        con.execute(
            f"CREATE OR REPLACE TABLE {helper} AS {(SOURCES / f'{helper}.sql').read_text(encoding='utf-8')}"
        )

    pivot_exprs = ", ".join(
        f"CAST(max(CASE WHEN n.question = '{col}' THEN n.number END) AS DOUBLE) AS {col}"
        for col in SURVEY_COUNTS_NUMERIC_COLS
    )
    con.execute(
        f"""
        CREATE OR REPLACE TABLE survey_counts AS
        SELECT s.eavs_row_id, s."Year", s."State_Abbr", s.office_name,
          nullif(CAST(max(CASE WHEN n.question = 'regist_tot' THEN n.number END) AS DOUBLE), 0) AS registered_voters,
          nullif(CAST(max(CASE WHEN n.question = 'turnout_tot' THEN n.number END) AS DOUBLE), 0) AS ballots,
          {pivot_exprs}
        FROM survey_spine s
        LEFT JOIN survey_numbers n ON n.eavs_row_id = s.eavs_row_id
        GROUP BY s.eavs_row_id, s."Year", s."State_Abbr", s.office_name
        """
    )


def extract_wrong_rows_sql(table_name: str, rule_id: str) -> str:
    contract = json.loads((SOURCES / f"{table_name}.json").read_text(encoding="utf-8"))
    for q in contract["schema"][0].get("quality", []):
        if q.get("id") == rule_id:
            qsql = q["query"].replace("${object}", table_name)
            m = re.match(
                r"^\s*SELECT\s+COUNT\(\*\)\s+FROM\s+\((.*)\)\s+AS\s+wrong_rows\s*$",
                qsql,
                re.DOTALL | re.IGNORECASE,
            )
            if not m:
                raise ValueError(f"Unexpected quality query shape for {table_name}.{rule_id}")
            return m.group(1)
    raise KeyError(f"Quality rule {table_name}.{rule_id} not found")


def _normalize_row_dict(columns: list[str], values: tuple[Any, ...]) -> dict[str, Any]:
    return {
        col: (round(val, 6) if isinstance(val, float) else val)
        for col, val in zip(columns, values, strict=True)
    }


def _violation_fingerprint(rule_key: str, row: dict[str, Any]) -> tuple[Any, ...]:
    return (rule_key, tuple((k, row[k]) for k in sorted(row)))


def _assert_nonempty(con: duckdb.DuckDBPyConnection, table: str, message: str) -> None:
    row = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    if not row or int(row[0]) <= 0:
        raise RuntimeError(message)


def active_detection_rules(
    loaded_states: set[str], *, include_external: bool = True
) -> list[tuple[str, tuple[str, ...]]]:
    """Return the non-vacuous detection rule list for the loaded state universe."""
    active: list[tuple[str, tuple[str, ...]]] = []
    for tbl, rule_ids in DETECTION_RULES:
        if not include_external and tbl in EXTERNAL_DATA_TABLES:
            continue
        if tbl == "survey_state_files" and not (loaded_states & STATE_FILE_STATES):
            continue
        if tbl == "survey_town_votes" and not (loaded_states & TOWN_VOTE_STATES):
            continue
        active.append((tbl, rule_ids))
    return active


def run_real_survey_checks(
    con: duckdb.DuckDBPyConnection,
    *,
    include_external: bool = True,
    touched_states: set[str] | None = None,
) -> tuple[dict[tuple[Any, ...], tuple[str, dict[str, Any]]], int, int]:
    """Execute verbatim `sources/survey_*.sql` detection tables and `sources/survey_*.json` rules."""
    rebuild_derived_survey_helpers(con)
    for base_tbl in BASE_INPUT_TABLES:
        _assert_nonempty(con, base_tbl, f"Vacuous input table {base_tbl}: 0 rows")
    loaded_states = {
        str(r[0])
        for r in con.execute(
            "SELECT DISTINCT split_part(eavs_row_id, '|', 2) FROM survey_numbers"
        ).fetchall()
    }
    scoped_states = sorted(
        (touched_states & loaded_states) if touched_states is not None else loaded_states
    )
    if not scoped_states:
        raise RuntimeError(
            f"Vacuous touched_states {sorted(touched_states or ())}: matched 0 loaded states"
        )
    violations: dict[tuple[Any, ...], tuple[str, dict[str, Any]]] = {}
    rule_tables = 0
    rules_checked = 0

    for tbl, rule_ids in active_detection_rules(loaded_states, include_external=include_external):
        rule_tables += 1
        sql = (SOURCES / f"{tbl}.sql").read_text(encoding="utf-8")

        if tbl in STATE_SCOPED_PAIR_TABLES:
            chunk_size = 5
            chunks = [
                scoped_states[i : i + chunk_size] for i in range(0, len(scoped_states), chunk_size)
            ]
            for chunk in chunks:
                st_in = ", ".join(f"'{s}'" for s in chunk)
                con.execute(
                    f"CREATE OR REPLACE TEMP VIEW _scoped_nums AS SELECT * FROM survey_numbers WHERE split_part(eavs_row_id, '|', 2) IN ({st_in})"
                )
                _assert_nonempty(
                    con,
                    "_scoped_nums",
                    f"Vacuous scoped check {tbl}: _scoped_nums has 0 rows for {chunk}",
                )
                con.execute(
                    f"CREATE OR REPLACE TEMP VIEW _scoped_usual AS SELECT * FROM survey_usual_numbers WHERE split_part(eavs_row_id, '|', 2) IN ({st_in})"
                )
                con.execute(
                    f'CREATE OR REPLACE TEMP VIEW _scoped_unmarked AS SELECT * FROM survey_unmarked_numbers WHERE "State_Abbr" IN ({st_in})'
                )
                con.execute(
                    f"CREATE OR REPLACE TEMP VIEW _scoped_codes AS SELECT * FROM survey_place_codes WHERE split_part(eavs_row_id, '|', 2) IN ({st_in})"
                )
                scoped_sql = (
                    sql.replace("survey_numbers", "_scoped_nums")
                    .replace("survey_usual_numbers", "_scoped_usual")
                    .replace("survey_unmarked_numbers", "_scoped_unmarked")
                    .replace("survey_place_codes", "_scoped_codes")
                )
                con.execute(f"CREATE OR REPLACE TABLE {tbl} AS {scoped_sql}")
                for rule_id in rule_ids:
                    rule_key = f"{tbl}.{rule_id}"
                    cur = con.execute(extract_wrong_rows_sql(tbl, rule_id))
                    cols = [desc[0] for desc in cur.description]
                    for raw in cur.fetchall():
                        row_dict = _normalize_row_dict(cols, raw)
                        violations[_violation_fingerprint(rule_key, row_dict)] = (
                            rule_key,
                            row_dict,
                        )
                con.execute(f"DROP TABLE IF EXISTS {tbl}")
            rules_checked += len(rule_ids)
            continue

        con.execute(f"CREATE OR REPLACE TABLE {tbl} AS {sql}")
        if tbl in POPULATION_CHECK_TABLES:
            _assert_nonempty(con, tbl, f"Vacuous check table {tbl}: evaluated 0 rows")

        for rule_id in rule_ids:
            rules_checked += 1
            rule_key = f"{tbl}.{rule_id}"
            cur = con.execute(extract_wrong_rows_sql(tbl, rule_id))
            cols = [desc[0] for desc in cur.description]
            for raw in cur.fetchall():
                row_dict = _normalize_row_dict(cols, raw)
                violations[_violation_fingerprint(rule_key, row_dict)] = (rule_key, row_dict)

        # Release materialized detection tables immediately to keep bounded DuckDB RAM flat.
        # (`survey_fixed_shares` is retained because `survey_repeated_answers` reads it next.)
        if tbl != "survey_fixed_shares":
            con.execute(f"DROP TABLE IF EXISTS {tbl}")
            if tbl == "survey_repeated_answers":
                con.execute("DROP TABLE IF EXISTS survey_fixed_shares")

    return violations, rule_tables, rules_checked


def violation_matches_case(row: dict[str, Any], case: SurveyPlantedCase) -> bool:
    """Match a newly triggered violation row back to its strictly disjoint planted scenario."""
    for key in ("eavs_row_id", "other_row_id"):
        val = row.get(key)
        if isinstance(val, str) and val:
            if val in (case.eavs_row_id, case.partner_row_id):
                return True
            parts = val.split("|")
            if len(parts) >= 4 and parts[1] == case.state_abbr:
                oc = parts[3] if parts[2] == "NA" else parts[2]
                if oc == case.office_code:
                    return True

    row_state = row.get("State_Abbr")
    row_year = row.get("Year")
    other_year = row.get("other_year")
    if row_state is not None and row_state != case.state_abbr:
        return False

    place_val = row.get("place_id") or row.get("county_fips_2022")
    if place_val is not None:
        return str(place_val) in {case.place_id, case.county_fips, case.partner_place_id}

    office_name = row.get("office_name")
    if office_name is not None:
        return str(office_name).upper() in {
            case.office_name.upper(),
            case.partner_office_name.upper(),
        }

    return row_state == case.state_abbr and (row_year == case.year or other_year == case.year)


def violation_matches_shock(row: dict[str, Any], shock: ShockCase) -> bool:
    """Match any newly triggered violation in the shocked state (including collateral adjacent-year FPs)."""
    for key in ("eavs_row_id", "other_row_id"):
        val = row.get(key)
        if isinstance(val, str) and "|" in val:
            parts = val.split("|")
            if len(parts) >= 2 and parts[1] == shock.state_abbr:
                return True
    return row.get("State_Abbr") == shock.state_abbr


def upsert_number(
    con: duckdb.DuckDBPyConnection, eavs_row_id: str, question: str, value: float
) -> None:
    con.execute(
        "DELETE FROM survey_numbers WHERE eavs_row_id = ? AND question = ?", [eavs_row_id, question]
    )
    con.execute(
        "INSERT INTO survey_numbers VALUES (?, ?, ?)", [eavs_row_id, question, float(value)]
    )


def load_real_corpus(
    con: duckdb.DuckDBPyConnection,
    data_dir: Path,
    *,
    states: tuple[str, ...] | None = REAL_BENCHMARK_STATES,
) -> None:
    register_duck_macros(con)
    skip = {
        "survey_lists",
        "survey_limits",
        "survey_zero_pairs",
        "survey_answers",
        "survey_corrections",
        "survey_numbers",
        "survey_counts",
        "survey_place_codes",
        "survey_usual_numbers",
        "survey_unmarked_numbers",
        "survey_ways_of_voting",
    } | {tbl for tbl, _ in DETECTION_RULES}

    for pq in sorted(data_dir.glob("*.parquet")):
        if pq.stem not in skip:
            con.execute(f"CREATE OR REPLACE VIEW {pq.stem} AS SELECT * FROM read_parquet('{pq}')")

    load_repo_csv_contracts(con, include_corrections=True)
    if states:
        st_in = ", ".join(f"'{s}'" for s in states)
        num_where = f"WHERE split_part(eavs_row_id, '|', 2) IN ({st_in})"
        spine_where = f'WHERE "State_Abbr" IN ({st_in})'
        pc_where = f"WHERE split_part(pc.eavs_row_id, '|', 2) IN ({st_in})"
    else:
        num_where = spine_where = pc_where = ""

    con.execute(
        f"CREATE OR REPLACE TABLE survey_numbers_clean AS SELECT * FROM read_parquet('{data_dir / 'survey_numbers.parquet'}') {num_where}"
    )
    con.execute("CREATE OR REPLACE TABLE survey_numbers AS SELECT * FROM survey_numbers_clean")
    con.execute(
        f'CREATE OR REPLACE TABLE survey_spine AS SELECT eavs_row_id, "Year", "State_Abbr", office_name FROM read_parquet(\'{data_dir / "survey_counts.parquet"}\') {spine_where}'
    )
    con.execute(
        f"""
        CREATE OR REPLACE TABLE survey_place_codes AS
        SELECT pc.eavs_row_id, pc.place_id,
          CASE
            WHEN split_part(pc.eavs_row_id, '|', 2) = 'WI' THEN pc.county_fips_2022
            WHEN split_part(pc.eavs_row_id, '|', 2) = 'CT' AND ct.county_fips_2020 IS NOT NULL THEN ct.county_fips_2020
            ELSE coalesce(nullif(left(split_part(pc.eavs_row_id, '|', 3), 5), 'NA'), pc.county_fips_2022)
          END AS county_fips_2020,
          pc.county_fips_2022
        FROM read_parquet('{data_dir / "survey_place_codes.parquet"}') pc
        LEFT JOIN ct_towns ct ON ct.town_fips_2020 = split_part(pc.eavs_row_id, '|', 3)
        {pc_where}
        """
    )


def fetch_real_candidates(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Fetch clean, unmarked single-county 2016-2024 rows suitable for stratified error planting."""
    cur = con.execute(
        """
        WITH office_vals AS (
          SELECT u.eavs_row_id, u."Year", u."State_Abbr", u.office_code,
            max(CASE WHEN u.question = 'regist_tot' THEN u.number END) AS regist_tot,
            max(CASE WHEN u.question = 'regist_actv' THEN u.number END) AS regist_actv,
            max(CASE WHEN u.question = 'turnout_tot' THEN u.number END) AS turnout_tot,
            max(CASE WHEN u.question = 'turnout_ed' THEN u.number END) AS turnout_ed,
            max(CASE WHEN u.question = 'turnout_ev' THEN u.number END) AS turnout_ev,
            max(CASE WHEN u.question = 'turnout_mail' THEN u.number END) AS turnout_mail,
            max(CASE WHEN u.question = 'mail_trans_tot' THEN u.number END) AS mail_trans_tot,
            max(CASE WHEN u.question = 'mail_ret' THEN u.number END) AS mail_ret,
            max(CASE WHEN u.question = 'mail_count' THEN u.number END) AS mail_count,
            max(CASE WHEN u.question = 'mail_rej_tot' THEN u.number END) AS mail_rej_tot,
            max(CASE WHEN u.question = 'mail_rej_late' THEN u.number END) AS mail_rej_late,
            max(CASE WHEN u.question = 'mail_rej_novotersign' THEN u.number END) AS mail_rej_novotersign,
            max(CASE WHEN u.question = 'mail_cure_rej' THEN u.number END) AS mail_cure_rej,
            max(CASE WHEN u.question = 'remov_tot' THEN u.number END) AS remov_tot,
            max(CASE WHEN u.question = 'remov_death' THEN u.number END) AS remov_death,
            max(CASE WHEN u.question = 'remov_moved' THEN u.number END) AS remov_moved,
            max(CASE WHEN u.question = 'confnotc_tot' THEN u.number END) AS confnotc_tot,
            max(CASE WHEN u.question = 'pworker_tot' THEN u.number END) AS pworker_tot,
            max(CASE WHEN u.question = 'pworker_ed' THEN u.number END) AS pworker_ed,
            max(CASE WHEN u.question = 'reg_tot' THEN u.number END) AS reg_tot,
            max(CASE WHEN u.question = 'reg_valid' THEN u.number END) AS reg_valid
          FROM survey_unmarked_numbers u
          WHERE u."Year" IN (2016, 2018, 2020, 2022, 2024)
            AND split_part(u.eavs_row_id, '|', 5) = '1'
            AND u."State_Abbr" NOT IN ('WI', 'AK', 'DC', 'PR', 'VI', 'GU', 'AS', 'MP')
          GROUP BY u.eavs_row_id, u."Year", u."State_Abbr", u.office_code
        ),
        marked_rows AS (SELECT DISTINCT survey_row FROM survey_corrections WHERE level = 'row'),
        county_counts AS (
          SELECT o."Year", o."State_Abbr", pc.county_fips_2022, count(*) AS offices_in_county
          FROM office_vals o JOIN survey_place_codes pc ON pc.eavs_row_id = o.eavs_row_id
          GROUP BY 1, 2, 3
        )
        SELECT o.*, s.office_name, pc.place_id, pc.county_fips_2022,
          pv.votes AS pres_votes, mv.votes AS mid_votes, d.deaths AS county_deaths_yr
        FROM office_vals o
        JOIN survey_spine s ON s.eavs_row_id = o.eavs_row_id
        JOIN survey_place_codes pc ON pc.eavs_row_id = o.eavs_row_id
        JOIN county_counts cc ON cc."Year" = o."Year" AND cc."State_Abbr" = o."State_Abbr" AND cc.county_fips_2022 = pc.county_fips_2022
        LEFT JOIN marked_rows mr ON mr.survey_row = regexp_replace(o.eavs_row_id, '[|][0-9]+$', '')
        LEFT JOIN presidential_votes pv ON pv."Year" = o."Year" AND pv.county_fips_2022 = pc.county_fips_2022
        LEFT JOIN midterm_votes mv ON mv."Year" = o."Year" AND mv.county_fips_2022 = pc.county_fips_2022
        LEFT JOIN county_deaths d ON d."Year" = o."Year" AND d.county_fips = pc.county_fips_2022
        WHERE mr.survey_row IS NULL AND cc.offices_in_county = 1
          AND o.regist_tot >= 400 AND o.turnout_tot >= 150 AND pc.county_fips_2022 IS NOT NULL
        ORDER BY o."State_Abbr", o."Year", o.eavs_row_id
        """
    )
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def build_synthetic_eavs_db(con: duckdb.DuckDBPyConnection, seed: int) -> list[dict[str, Any]]:
    """Build a realistic multi-state synthetic EAVS database with natural county-level heterogeneity."""
    register_duck_macros(con)
    load_repo_csv_contracts(con, include_corrections=False)
    rng = random.Random(seed)
    states = ("AL", "IA", "KS", "NE", "OH", "VA")
    state_fips = {"AL": "01", "IA": "19", "KS": "20", "NE": "31", "OH": "39", "VA": "51"}
    years = (2014, 2016, 2018, 2020, 2022, 2024)
    strata_bounds = (
        ("small", 1_400, 3_800),
        ("medium", 14_000, 38_000),
        ("large", 85_000, 195_000),
    )

    spine_rows, place_rows, county_rows, census_rows, num_rows = [], [], [], [], []
    pres_rows, mid_rows, death_rows, move_rows, candidates = [], [], [], [], []
    vep_totals: dict[tuple[str, int], int] = {}

    for st in states:
        sf = state_fips[st]
        for idx in range(12):
            cf = f"{sf}{2 * idx + 1:03d}"
            fips10 = f"{cf}00000"
            cname = f"COUNTY_{st}_{idx + 1:02d}"
            county_rows.append((cf, sf, st, cname, re.sub(r"[^A-Z]", "", cname)))
            census_rows.append((cf, st, cname, re.sub(r"[^A-Z]", "", cname)))
            _, lo, hi = strata_bounds[idx % 3]
            base_voters = rng.randint(lo, hi)
            # County-specific baseline rates prevent artificial fixed-share triggers across counties.
            actv_base = rng.uniform(0.80, 0.93)
            mail_base = rng.uniform(0.09, 0.21)
            ev_base = rng.uniform(0.11, 0.26)
            death_base = rng.uniform(0.010, 0.019)
            moved_base = rng.uniform(0.020, 0.042)
            notice_base = rng.uniform(0.055, 0.115)

            for yr in years:
                rid = f"{yr}|{st}|{fips10}|{cname}|1"
                growth = 1.0 + 0.016 * ((yr - 2014) // 2)
                regist_tot = round(base_voters * growth * rng.uniform(0.96, 1.04))
                regist_actv = round(
                    regist_tot * min(0.96, max(0.76, actv_base * rng.uniform(0.97, 1.03)))
                )
                regist_inctv = regist_tot - regist_actv
                tr = (0.64 if yr % 4 == 0 else 0.47) * rng.uniform(0.92, 1.08)
                turnout_tot = round(regist_tot * tr)
                ms = min(
                    0.35, (mail_base * (1.45 if yr == 2020 else 1.0)) * rng.uniform(0.85, 1.15)
                )
                turnout_mail = round(turnout_tot * ms)
                turnout_ev = round(turnout_tot * ev_base * rng.uniform(0.85, 1.15))
                turnout_uocava = max(7, round(turnout_tot * rng.uniform(0.003, 0.009)))
                turnout_prov = max(8, round(turnout_tot * rng.uniform(0.004, 0.011)))
                turnout_ed = max(
                    50, turnout_tot - turnout_mail - turnout_ev - turnout_uocava - turnout_prov
                )
                turnout_tot = turnout_ed + turnout_ev + turnout_mail + turnout_uocava + turnout_prov
                mail_rej_late = max(6, round(turnout_mail * rng.uniform(0.005, 0.014)))
                mail_rej_novotersign = max(5, round(turnout_mail * rng.uniform(0.004, 0.012)))
                mail_rej_tot = mail_rej_late + mail_rej_novotersign
                mail_count = turnout_mail
                mail_ret = mail_count + mail_rej_tot
                mail_trans_tot = round(mail_ret * rng.uniform(1.06, 1.24))
                remov_death = max(18, round(regist_tot * death_base * rng.uniform(0.88, 1.12)))
                remov_moved = max(25, round(regist_tot * moved_base * rng.uniform(0.85, 1.15)))
                remov_novote = max(12, round(regist_tot * rng.uniform(0.008, 0.022)))
                remov_tot = remov_death + remov_moved + remov_novote
                confnotc_udeliv = max(15, round(regist_tot * notice_base * rng.uniform(0.24, 0.38)))
                confnotc_unret = max(20, round(regist_tot * notice_base * rng.uniform(0.32, 0.48)))
                confnotc_nochange = max(
                    15, round(regist_tot * notice_base * rng.uniform(0.18, 0.34))
                )
                confnotc_tot = confnotc_udeliv + confnotc_unret + confnotc_nochange
                confrsn_moved = max(10, round(confnotc_tot * rng.uniform(0.34, 0.46)))
                confrsn_novote = max(10, round(confnotc_tot * rng.uniform(0.26, 0.38)))
                confrsn_undeliv = max(5, confnotc_tot - confrsn_moved - confrsn_novote)
                confnotc_tot = confrsn_moved + confrsn_novote + confrsn_undeliv
                confnotc_nochange = max(5, confnotc_tot - confnotc_udeliv - confnotc_unret)
                pworker_ed = max(14, round(regist_tot / rng.uniform(190, 310)))
                pworker_ev = max(4, round(pworker_ed * rng.uniform(0.18, 0.42)))
                pworker_tot = pworker_ed + pworker_ev
                reg_valid = max(45, round(regist_tot * rng.uniform(0.055, 0.125)))
                reg_dup = max(12, round(regist_tot * rng.uniform(0.009, 0.028)))
                reg_tot = reg_valid + reg_dup
                prov_countfull = turnout_prov
                prov_rej = max(3, round(turnout_prov * rng.uniform(0.12, 0.38)))
                prov_tot = prov_countfull + prov_rej
                pollplace_ed_tot = max(2, round(regist_tot / rng.uniform(1500, 2600)))
                pollplace_tot = pollplace_ed_tot + max(
                    1, round(pollplace_ed_tot * rng.uniform(0.15, 0.45))
                )

                spine_rows.append((rid, yr, st, cname))
                place_rows.append((rid, cf, cf, cf))
                vep_totals[(st, yr)] = vep_totals.get((st, yr), 0) + turnout_tot
                votes = round(turnout_tot * rng.uniform(0.982, 0.996))
                if yr % 4 == 0:
                    pres_rows.append((yr, cf, st, votes))
                else:
                    mid_rows.append((yr, st, cf, votes, "GOV", "p1"))
                deaths_yr = round(regist_tot * rng.uniform(0.011, 0.017))
                death_rows.append((yr, cf, deaths_yr))
                move_rows.append(
                    (yr, cf, round(regist_tot * rng.uniform(0.03, 0.06)), round(regist_tot * 0.95))
                )

                qmap = {
                    "regist_tot": regist_tot,
                    "regist_actv": regist_actv,
                    "regist_inctv": regist_inctv,
                    "turnout_tot": turnout_tot,
                    "turnout_ed": turnout_ed,
                    "turnout_ev": turnout_ev,
                    "turnout_mail": turnout_mail,
                    "turnout_uocava": turnout_uocava,
                    "turnout_prov": turnout_prov,
                    "mail_trans_tot": mail_trans_tot,
                    "mail_ret": mail_ret,
                    "mail_count": mail_count,
                    "mail_rej_tot": mail_rej_tot,
                    "mail_rej_late": mail_rej_late,
                    "mail_rej_novotersign": mail_rej_novotersign,
                    "remov_tot": remov_tot,
                    "remov_death": remov_death,
                    "remov_moved": remov_moved,
                    "remov_novote": remov_novote,
                    "confnotc_tot": confnotc_tot,
                    "confnotc_udeliv": confnotc_udeliv,
                    "confnotc_unret": confnotc_unret,
                    "confnotc_nochange": confnotc_nochange,
                    "confrsn_moved": confrsn_moved,
                    "confrsn_novote": confrsn_novote,
                    "confrsn_undeliv": confrsn_undeliv,
                    "pworker_tot": pworker_tot,
                    "pworker_ed": pworker_ed,
                    "pworker_ev": pworker_ev,
                    "reg_tot": reg_tot,
                    "reg_valid": reg_valid,
                    "reg_dup": reg_dup,
                    "prov_tot": prov_tot,
                    "prov_countfull": prov_countfull,
                    "prov_rej": prov_rej,
                    "pollplace_tot": pollplace_tot,
                    "pollplace_ed_tot": pollplace_ed_tot,
                }
                for q, val in qmap.items():
                    num_rows.append((rid, q, float(val)))
                if yr >= 2016:
                    candidates.append(
                        {
                            "eavs_row_id": rid,
                            "Year": yr,
                            "State_Abbr": st,
                            "office_code": fips10,
                            "office_name": cname,
                            "place_id": cf,
                            "county_fips_2022": cf,
                            "pres_votes": votes if yr % 4 == 0 else None,
                            "mid_votes": votes if yr % 4 != 0 else None,
                            "county_deaths_yr": deaths_yr,
                            **{k: float(v) for k, v in qmap.items()},
                            "mail_cure_rej": None,
                        }
                    )

    con.execute(
        'CREATE TABLE survey_spine (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, office_name VARCHAR)'
    )
    con.executemany("INSERT INTO survey_spine VALUES (?, ?, ?, ?)", spine_rows)
    con.execute(
        "CREATE TABLE survey_place_codes (eavs_row_id VARCHAR, place_id VARCHAR, county_fips_2020 VARCHAR, county_fips_2022 VARCHAR)"
    )
    con.executemany("INSERT INTO survey_place_codes VALUES (?, ?, ?, ?)", place_rows)
    con.execute(
        'CREATE TABLE counties (county_fips_2022 VARCHAR, state_fips VARCHAR, "State_Abbr" VARCHAR, county_name VARCHAR, county_key VARCHAR)'
    )
    con.executemany("INSERT INTO counties VALUES (?, ?, ?, ?, ?)", county_rows)
    con.execute(
        'CREATE TABLE census_places (place_id VARCHAR, "State_Abbr" VARCHAR, place_name VARCHAR, place_key VARCHAR)'
    )
    con.executemany("INSERT INTO census_places VALUES (?, ?, ?, ?)", census_rows)
    con.execute(
        "CREATE TABLE survey_numbers_clean (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE)"
    )
    con.executemany("INSERT INTO survey_numbers_clean VALUES (?, ?, ?)", num_rows)
    con.execute("CREATE TABLE survey_numbers AS SELECT * FROM survey_numbers_clean")
    con.execute(
        'CREATE TABLE presidential_votes ("Year" BIGINT, county_fips_2022 VARCHAR, "State_Abbr" VARCHAR, votes BIGINT)'
    )
    con.executemany("INSERT INTO presidential_votes VALUES (?, ?, ?, ?)", pres_rows)
    con.execute(
        'CREATE TABLE midterm_votes ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, votes BIGINT, race VARCHAR, page VARCHAR)'
    )
    con.executemany("INSERT INTO midterm_votes VALUES (?, ?, ?, ?, ?, ?)", mid_rows)
    con.execute(
        'CREATE TABLE uf_vep_turnout ("Year" BIGINT, "State_Abbr" VARCHAR, total_ballots_counted BIGINT)'
    )
    con.executemany(
        "INSERT INTO uf_vep_turnout VALUES (?, ?, ?)",
        [(yr, st, tot) for (st, yr), tot in sorted(vep_totals.items())],
    )
    con.execute('CREATE TABLE county_deaths ("Year" BIGINT, county_fips VARCHAR, deaths BIGINT)')
    con.executemany("INSERT INTO county_deaths VALUES (?, ?, ?)", death_rows)
    con.execute(
        'CREATE TABLE county_moves ("Year" BIGINT, county_fips VARCHAR, returns_that_left BIGINT, returns_that_stayed BIGINT)'
    )
    con.executemany("INSERT INTO county_moves VALUES (?, ?, ?, ?)", move_rows)
    con.execute(
        "CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, city_name VARCHAR, share_of_people DOUBLE, is_main BOOLEAN, total_is_off BOOLEAN)"
    )
    return candidates


def summarize_benchmark(
    *,
    run_date: str,
    seed: int,
    git_sha: str,
    corpus_mode: str,
    rule_tables: int,
    rules_checked: int,
    planted_cases: list[SurveyPlantedCase],
    caught_map: dict[str, list[str]],
    shock_cases: list[ShockCase],
    shock_fp_map: dict[str, list[str]],
) -> dict[str, Any]:
    caught_cases = [c for c in planted_cases if caught_map.get(c.case_id)]
    total_voters = sum(c.voters for c in planted_cases)
    caught_voters = sum(c.voters for c in caught_cases)

    def _stratum_recall(name: str) -> float:
        sub = [c for c in planted_cases if c.stratum == name]
        hits = [c for c in caught_cases if c.stratum == name]
        return round(len(hits) / len(sub), 4) if sub else 0.0

    by_class: dict[str, dict[str, Any]] = {}
    for c in planted_cases:
        entry = by_class.setdefault(
            c.error_class,
            {"planted": 0, "caught": 0, "voters": 0, "caught_voters": 0, "rules": set()},
        )
        entry["planted"] += 1
        entry["voters"] += c.voters
        rules = caught_map.get(c.case_id, [])
        if rules:
            entry["caught"] += 1
            entry["caught_voters"] += c.voters
            entry["rules"].update(rules)
    by_class_out = {
        k: {
            "planted": v["planted"],
            "caught": v["caught"],
            "recall": round(v["caught"] / v["planted"], 4) if v["planted"] else 0.0,
            "voter_weighted_recall": round(v["caught_voters"] / v["voters"], 4)
            if v["voters"]
            else 0.0,
            "triggered_rules": sorted(v["rules"]),
        }
        for k, v in sorted(by_class.items())
    }

    shock_fp_count = sum(1 for s in shock_cases if shock_fp_map.get(s.shock_id))
    shock_details = [
        {
            **asdict(s),
            "false_positive": bool(shock_fp_map.get(s.shock_id)),
            "triggered_rules": sorted(set(shock_fp_map.get(s.shock_id, []))),
        }
        for s in shock_cases
    ]

    return {
        "date": run_date,
        "planted": len(planted_cases),
        "caught": len(caught_cases),
        "unweighted_recall": round(len(caught_cases) / len(planted_cases), 4)
        if planted_cases
        else 0.0,
        "voter_weighted_recall": round(caught_voters / total_voters, 4) if total_voters else 0.0,
        "small_recall": _stratum_recall("small"),
        "medium_recall": _stratum_recall("medium"),
        "large_recall": _stratum_recall("large"),
        "shock_cases": len(shock_cases),
        "shock_false_positives": shock_fp_count,
        "shock_fp_rate": round(shock_fp_count / len(shock_cases), 4) if shock_cases else 0.0,
        "rules_checked": rules_checked,
        "rule_tables": rule_tables,
        "seed": seed,
        "git_sha": git_sha,
        "corpus_mode": corpus_mode,
        "planted_voters": total_voters,
        "caught_voters": caught_voters,
        "by_class": by_class_out,
        "shock_details": shock_details,
    }


def format_check_tests_row(result: dict[str, Any]) -> dict[str, object]:
    """Extract the canonical `answers/assets/check_tests.csv` row with zero host paths."""
    return {field: result[field] for field in CHECK_TESTS_CSV_FIELDS}
