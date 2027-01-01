"""Synthetic planted-error harness for the three survey audit tables.

Exercises the real verbatim SQL in:
- `answers/tables/survey_inconsistent_numbers.sql`
- `answers/tables/survey_unanswered_numbers.sql`
- `answers/tables/survey_unusual_numbers.sql`

Column expansions derive directly from `answers/sources.json` (single source of truth).
Dependency tier: stdlib + `duckdb` (offline, zero network or real-survey reads).
Entrypoint: `evaluate_audit_tables(seed, run_date)`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import random
import re

import duckdb

ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "answers" / "tables"
SOURCES_JSON = ROOT / "answers" / "sources.json"
DEFAULT_SEED = 20261227
DEFAULT_DATE = "2026-12-27"


def _add_duck_macros(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO with_commas(n) AS format('{:,}', CAST(round(n) AS BIGINT))")


def _number_columns(sources_path: Path = SOURCES_JSON) -> tuple[list[str], list[str]]:
    """Load all numeric `timeseries` and `timeseries_details` columns from `answers/sources.json`."""
    data = json.loads(sources_path.read_text(encoding="utf-8"))

    def _extract(section: str) -> list[str]:
        cols = data[section]["columns"]
        return sorted(
            col
            for col, spec in cols.items()
            if spec == "number" or (isinstance(spec, dict) and spec.get("rule") == "number")
        )

    return _extract("timeseries"), _extract("timeseries_details")


def _strip_line_comments(sql: str) -> str:
    """Remove SQL `--` line comments while preserving `--` inside single-quoted literals."""
    out: list[str] = []
    i, n, in_str = 0, len(sql), False
    while i < n:
        ch = sql[i]
        if ch == "'":
            in_str = not in_str
            out.append(ch)
            i += 1
        elif not in_str and ch == "-" and i + 1 < n and sql[i + 1] == "-":
            nl = sql.find("\n", i)
            if nl == -1:
                break
            out.append("\n")
            i = nl + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _rewrite_named_structs(sql: str) -> str:
    """Translate DataFusion `named_struct('k', v, ...)` (including nested calls) to DuckDB."""
    out: list[str] = []
    pos = 0
    marker = "named_struct("
    while (idx := sql.find(marker, pos)) != -1:
        out.append(sql[pos:idx])
        i, depth = idx + len(marker), 1
        args: list[str] = []
        start = i
        in_str = False
        while i < len(sql) and depth > 0:
            ch = sql[i]
            if ch == "'":
                in_str = not in_str
            elif not in_str:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        args.append(sql[start:i].strip())
                        break
                elif ch == "," and depth == 1:
                    args.append(sql[start:i].strip())
                    start = i + 1
            i += 1
        if depth != 0 or len(args) % 2 != 0:
            raise ValueError(f"Unbalanced named_struct call near offset {idx}")
        pairs = [
            f"{args[j]}: {_rewrite_named_structs(args[j + 1])}" for j in range(0, len(args), 2)
        ]
        out.append("{" + ", ".join(pairs) + "}")
        pos = i + 1
    out.append(sql[pos:])
    return "".join(out)


def compile_audit_sql(path: Path, ts_cols: Sequence[str], det_cols: Sequence[str] = ()) -> str:
    """Expand `{each number in ...}` placeholders and translate DataFusion SQL for DuckDB."""
    sql = _strip_line_comments(path.read_text(encoding="utf-8"))

    def _replace_each(match: re.Match[str]) -> str:
        cols = ts_cols if match.group(1) == "timeseries" else det_cols
        template = match.group(2).strip()
        return ", ".join(template.replace("$c", col) for col in cols)

    sql = re.sub(r"\{each number in (timeseries_details|timeseries):([^}]+)\}", _replace_each, sql)
    sql = sql.replace("make_array(", "list_value(")
    sql = sql.replace("array_sort(", "list_sort(")
    sql = sql.replace("regexp_like(", "regexp_matches(")
    return _rewrite_named_structs(sql)


def _score_table(checks: dict[str, bool], controls: dict[str, bool]) -> dict[str, object]:
    return {
        "planted": len(checks),
        "caught": sum(checks.values()),
        "controls": len(controls),
        "false_positives": sum(not ok for ok in controls.values()),
        "checks": checks,
        "control_results": controls,
    }


def _insert_sparse(
    con: duckdb.DuckDBPyConnection,
    table: str,
    prefix: Sequence[object],
    num_cols: Sequence[str],
    values: Mapping[str, float | None],
) -> None:
    if unknown := sorted(set(values) - set(num_cols)):
        raise ValueError(f"Unknown columns for {table}: {unknown}")
    row = [*prefix, *(values.get(c) for c in num_cols)]
    con.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", row)


def _eval_survey_inconsistent_numbers(
    seed: int, ts_cols: Sequence[str], det_cols: Sequence[str]
) -> dict[str, object]:
    """Exercise `survey_inconsistent_numbers.sql` on planted office/county/state errata."""
    rng = random.Random(seed + 101)
    base_reg = float(rng.randint(8_000, 12_000))
    base_turn = float(rng.randint(4_000, 6_000))
    official_turn = base_turn + 250.0
    ts_ddl = ", ".join(f"{c} DOUBLE" for c in ts_cols)
    det_ddl = ", ".join(f"{c} DOUBLE" for c in det_cols)
    con = duckdb.connect()
    try:
        _add_duck_macros(con)
        con.execute(
            f"""
            CREATE TABLE timeseries (
              eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
              "Jurisdiction_Name" VARCHAR, {ts_ddl}
            );
            CREATE TABLE timeseries_details (eavs_row_id VARCHAR, {det_ddl});
            CREATE TABLE jurisdictions (
              eavs_row_id VARCHAR, canonical_geo_id VARCHAR, county_fips_2022 VARCHAR
            );
            CREATE TABLE corrections (
              "Year" BIGINT, "State_Abbr" VARCHAR, level VARCHAR, "FIPSCode" VARCHAR,
              "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, erratum_id VARCHAR,
              columns VARCHAR, action VARCHAR, correct_value DOUBLE, cause VARCHAR
            );
            CREATE TABLE upstream_errata (
              erratum_id VARCHAR, basis VARCHAR, evidence_summary VARCHAR
            );
            CREATE TABLE survey_offices (
              line BIGINT, eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
              "FIPSCode" VARCHAR, "Jurisdiction_Name" VARCHAR
            );
            CREATE TABLE survey_final_answers (
              question VARCHAR, line BIGINT, answer DOUBLE
            );
            """
        )
        offices = [
            (
                ("r1", 2024, "AL", "0100100000", "ALPHA"),
                "01001",
                "01001",
                {
                    "regist_tot": base_reg,
                    "regist_actv": base_reg - 400.0,
                    "turnout_tot": base_turn,
                    "mail_ret": 900.0,
                    "mail_count": 850.0,
                },
                {"regist_oth": 50.0},
            ),
            (
                ("r2", 2024, "AL", "0100100001", "ALPHA TOWN"),
                "0100100001",
                "01001",
                {
                    "regist_tot": 2000.0,
                    "regist_actv": 1800.0,
                    "turnout_tot": 1100.0,
                    "mail_ret": 300.0,
                    "mail_count": 280.0,
                },
                {"regist_oth": 20.0},
            ),
            (
                ("r3", 2024, "AL", "0100300000", "CLEAN CO"),
                "01003",
                "01003",
                {
                    "regist_tot": 5000.0,
                    "regist_actv": 4500.0,
                    "turnout_tot": 3000.0,
                    "mail_ret": 400.0,
                    "mail_count": 380.0,
                },
                {"regist_oth": 10.0},
            ),
        ]
        for meta, geo_id, county_fips, ts_vals, det_vals in offices:
            _insert_sparse(con, "timeseries", meta, ts_cols, ts_vals)
            _insert_sparse(con, "timeseries_details", (meta[0],), det_cols, det_vals)
            con.execute("INSERT INTO jurisdictions VALUES (?,?,?)", [meta[0], geo_id, county_fips])
        con.executemany(
            "INSERT INTO upstream_errata VALUES (?,?,?)",
            [
                ("E_WILD", "contradiction", "Wildcard conflict evidence."),
                ("E_SET", "judgment", "Official state tally replaces turnout."),
                ("E_Z_ROW", "judgment", "Other-row note."),
                ("E_A_CON", "contradiction", "Direct contradiction note."),
                ("E_CNTY", "contradiction", "County sum skewed."),
                ("E_STATE", "judgment", "State total skewed."),
                ("E_NULL", "judgment", "Null cell should not emit."),
            ],
        )
        con.executemany(
            "INSERT INTO corrections VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    2024,
                    "AL",
                    "row",
                    "0100100000",
                    "ALPHA",
                    "01001",
                    "E_WILD",
                    "regist_*;turnout_tot",
                    "blank",
                    None,
                    "conflicts",
                ),
                (
                    2024,
                    "AL",
                    "row",
                    "0100100001",
                    "ALPHA TOWN",
                    "0100100001",
                    "E_SET",
                    "turnout_tot",
                    "set",
                    official_turn,
                    "conflicts",
                ),
                (
                    2024,
                    "AL",
                    "row",
                    "0100100000",
                    "ALPHA",
                    "01001",
                    "E_Z_ROW",
                    "mail_count",
                    "blank",
                    None,
                    "rows",
                ),
                (
                    2024,
                    "AL",
                    "row",
                    "0100100000",
                    "ALPHA",
                    "01001",
                    "E_A_CON",
                    "mail_count",
                    "blank",
                    None,
                    "conflicts",
                ),
                (
                    2024,
                    "AL",
                    "county_total",
                    None,
                    None,
                    "01001",
                    "E_CNTY",
                    "turnout_tot",
                    "blank",
                    None,
                    "conflicts",
                ),
                (
                    2024,
                    "AL",
                    "state_total",
                    None,
                    None,
                    "AL",
                    "E_STATE",
                    "mail_ret",
                    "blank",
                    None,
                    "conflicts",
                ),
                (
                    2024,
                    "AL",
                    "row",
                    "0100100000",
                    "ALPHA",
                    "01001",
                    "E_NULL",
                    "turnout_allmail",
                    "blank",
                    None,
                    "conflicts",
                ),
            ],
        )
        sql = compile_audit_sql(TABLES / "survey_inconsistent_numbers.sql", ts_cols, det_cols)
        rows = con.execute(
            "SELECT level, eavs_row_id, place_id, question, filed_number, number, "
            f"reason, basis, erratum_ids FROM ({sql})"
        ).fetchall()
    finally:
        con.close()

    by_key = {(r[0], r[1], r[2], r[3]): r[4:] for r in rows}
    checks = {
        "office_wildcard_regist_tot": by_key.get(("office", "r1", "01001", "regist_tot"))
        == (base_reg, None, "conflicts", "contradiction", "E_WILD"),
        "office_wildcard_regist_actv": by_key.get(("office", "r1", "01001", "regist_actv"))
        == (base_reg - 400.0, None, "conflicts", "contradiction", "E_WILD"),
        "office_wildcard_details_regist_oth": by_key.get(("office", "r1", "01001", "regist_oth"))
        == (50.0, None, "conflicts", "contradiction", "E_WILD"),
        "office_wildcard_turnout": by_key.get(("office", "r1", "01001", "turnout_tot"))
        == (base_turn, None, "conflicts", "contradiction", "E_WILD"),
        "office_official_set": by_key.get(("office", "r2", "0100100001", "turnout_tot"))
        == (1100.0, official_turn, "official_count", "judgment", "E_SET"),
        "office_multi_errata_merged": by_key.get(("office", "r1", "01001", "mail_count"))
        == (850.0, None, "conflicts", "contradiction", "E_A_CON;E_Z_ROW"),
        "county_total_level": by_key.get(("county", None, "01001", "turnout_tot"))
        == (base_turn + 1100.0, None, "conflicts", "contradiction", "E_CNTY"),
        "state_total_level": by_key.get(("state", None, "AL", "mail_ret"))
        == (1600.0, None, "conflicts", "judgment", "E_STATE"),
    }
    controls = {
        "null_filed_suppressed": ("office", "r1", "01001", "turnout_allmail") not in by_key,
        "clean_office_unflagged": all(k[1] != "r3" for k in by_key),
    }
    return _score_table(checks, controls)


def _eval_survey_unanswered_numbers(
    seed: int, ts_cols: Sequence[str], det_cols: Sequence[str]
) -> dict[str, object]:
    """Exercise `survey_unanswered_numbers.sql` on planted unanswered-zero & rule classes."""
    rng = random.Random(seed + 202)
    actv_voters = float(rng.randint(3_000, 7_000))
    ts_ddl = ", ".join(f"{c} DOUBLE" for c in ts_cols)
    det_ddl = ", ".join(f"{c} DOUBLE" for c in det_cols)
    con = duckdb.connect()
    try:
        _add_duck_macros(con)
        con.execute(
            f"""
            CREATE TABLE timeseries (
              eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
              "Jurisdiction_Name" VARCHAR, {ts_ddl}
            );
            CREATE TABLE timeseries_details (eavs_row_id VARCHAR, {det_ddl});
            CREATE TABLE jurisdictions (
              eavs_row_id VARCHAR, canonical_geo_id VARCHAR,
              workers_are_minimum BOOLEAN, reasons_above_total BOOLEAN, {ts_ddl}
            );
            """
        )

        def _add_row(
            rid: str,
            st: str,
            filed: dict[str, float],
            nulled: set[str],
            *,
            workers_min: bool = False,
            above_tot: bool = False,
            det_incomp: float = 0.0,
        ) -> None:
            used = {k: (None if k in nulled else v) for k, v in filed.items()}
            _insert_sparse(con, "timeseries", (rid, 2024, st, rid), ts_cols, filed)
            _insert_sparse(
                con, "timeseries_details", (rid,), det_cols, {"remov_incomp": det_incomp}
            )
            _insert_sparse(con, "jurisdictions", (rid, rid, workers_min, above_tot), ts_cols, used)

        _add_row(
            "u_min",
            "OH",
            {"pworker_tot": 40.0, "regist_tot": 5000.0},
            {"pworker_tot"},
            workers_min=True,
        )
        _add_row(
            "u_above",
            "OH",
            {"remov_tot": 100.0, "remov_death": 80.0, "remov_moved": 70.0},
            {"remov_death"},
            above_tot=True,
            det_incomp=15.0,
        )
        _add_row("u_parts", "OH", {"turnout_tot": 0.0, "turnout_ed": 500.0}, {"turnout_tot"})
        _add_row("u_other", "OH", {"regist_tot": 0.0, "regist_actv": actv_voters}, {"regist_tot"})
        _add_row("u_unexp", "OH", {"mail_count": 123.0, "regist_tot": 4000.0}, {"mail_count"})
        _add_row("u_clean", "OH", {"regist_tot": 4000.0, "turnout_tot": 2500.0}, set())
        for i in range(7):
            _add_row(f"in_{i}", "IN", {"turnout_ev": 0.0, "turnout_tot": 1000.0}, {"turnout_ev"})
            _add_row(f"nj_{i}", "NJ", {"turnout_ev": 0.0, "turnout_tot": 1000.0}, {"turnout_ev"})

        sql = compile_audit_sql(TABLES / "survey_unanswered_numbers.sql", ts_cols, det_cols)
        rows = con.execute(
            f"SELECT eavs_row_id, question, reason, evidence FROM ({sql})"
        ).fetchall()
    finally:
        con.close()

    by_key = {(r[0], r[1]): (r[2], r[3] or "") for r in rows}
    checks = {
        "legal_minimum": by_key.get(("u_min", "pworker_tot"), ("", ""))[0] == "legal_minimum",
        "above_total": by_key.get(("u_above", "remov_death"), ("", ""))[0] == "above_total"
        and "165" in by_key[("u_above", "remov_death")][1],
        "parts_above_zero": by_key.get(("u_parts", "turnout_tot"), ("", ""))[0]
        == "parts_above_zero"
        and "500" in by_key[("u_parts", "turnout_tot")][1],
        "other_numbers_regist": by_key.get(("u_other", "regist_tot"), ("", ""))[0]
        == "other_numbers"
        and f"{int(actv_voters):,} active registered voters"
        in by_key[("u_other", "regist_tot")][1],
        "whole_state_in_ev": by_key.get(("in_0", "turnout_ev"), ("", ""))[0] == "whole_state",
        "non_in_sd_nj_ev_other": by_key.get(("nj_0", "turnout_ev"), ("", ""))[0] == "other_numbers",
        "nonzero_drop_exposes_null_reason": ("u_unexp", "mail_count") in by_key
        and by_key[("u_unexp", "mail_count")][0] is None,
    }
    return _score_table(checks, {"clean_used_cell_absent": all(k[0] != "u_clean" for k in by_key)})


def _eval_survey_unusual_numbers(
    seed: int, ts_cols: Sequence[str], det_cols: Sequence[str]
) -> dict[str, object]:
    """Exercise `survey_unusual_numbers.sql` on deaths, state_counts, and suppression rules."""
    rng = random.Random(seed + 303)
    catchup_deaths = float(rng.randint(1_050, 1_350))
    ts_ddl = ", ".join(f"{c} DOUBLE" for c in ts_cols)
    det_ddl = ", ".join(f"{c} DOUBLE" for c in det_cols)
    con = duckdb.connect()
    try:
        _add_duck_macros(con)
        con.execute(
            f"""
            CREATE TABLE county_deaths (county_fips VARCHAR, "Year" BIGINT, deaths DOUBLE);
            CREATE TABLE bridge_county_2020_2022 (county_fips_2020 VARCHAR, county_fips_2022 VARCHAR, voter_share_of_2020_county DOUBLE);
            CREATE TABLE timeseries (
              eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
              "Jurisdiction_Name" VARCHAR, {ts_ddl}
            );
            CREATE TABLE timeseries_details (eavs_row_id VARCHAR, {det_ddl});
            CREATE TABLE jurisdictions (
              eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR,
              county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, {ts_ddl}
            );
            CREATE TABLE state_mail_ballots (
              "Year" BIGINT, county_fips_2022 VARCHAR, state_admin_mail_source VARCHAR,
              state_admin_mail_sent DOUBLE, state_admin_mail_returned DOUBLE,
              state_admin_mail_accepted DOUBLE, state_admin_mail_rejected DOUBLE
            );
            CREATE TABLE odd_numbers (
              eavs_row_id VARCHAR, question VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
              place_id VARCHAR, place_name VARCHAR, number DOUBLE, usual_number DOUBLE,
              lowest_other DOUBLE, highest_other DOUBLE, other_surveys BIGINT,
              reason VARCHAR, evidence VARCHAR
            );
            CREATE TABLE few_active_voters (
              eavs_row_id VARCHAR, question VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
              place_id VARCHAR, place_name VARCHAR, number DOUBLE, evidence VARCHAR
            );
            CREATE TABLE lists_not_adding_up AS FROM few_active_voters;
            CREATE TABLE doubtful_numbers (
              eavs_row_id VARCHAR, "Year" VARCHAR, "State_Abbr" VARCHAR,
              question VARCHAR, number DOUBLE, unusual VARCHAR
            );
            CREATE TABLE unusual_states (
              question VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, number DOUBLE, evidence VARCHAR
            );
            CREATE TABLE survey_inconsistent_numbers (
              level VARCHAR, eavs_row_id VARCHAR, "Year" BIGINT, place_id VARCHAR, question VARCHAR
            );
            """
        )

        def _insert_office(rid: str, yr: int, st: str, fips: str, vals: dict[str, float]) -> None:
            _insert_sparse(con, "timeseries", (rid, yr, st, rid), ts_cols, vals)
            _insert_sparse(con, "timeseries_details", (rid,), det_cols, {})
            _insert_sparse(con, "jurisdictions", (rid, yr, st, fips, fips, fips), ts_cols, vals)

        con.executemany(
            "INSERT INTO county_deaths VALUES (?,?,?)",
            [
                ("37001", 2020, 200.0),
                ("37001", 2022, 200.0),
                ("37001", 2024, 200.0),
                ("37003", 2022, 250.0),
                ("37003", 2024, 250.0),
                ("37005", 2022, 250.0),
                ("37005", 2024, 250.0),
            ],
        )
        _insert_office("d_hi_22", 2022, "NC", "37001", {"remov_death": 100.0, "remov_tot": 200.0})
        _insert_office(
            "d_hi_24",
            2024,
            "NC",
            "37001",
            {"remov_death": catchup_deaths, "remov_tot": catchup_deaths + 50.0},
        )
        _insert_office("d_lo_24", 2024, "NC", "37003", {"remov_death": 20.0, "remov_tot": 100.0})
        _insert_office("d_mo_a", 2024, "NC", "37005", {"remov_death": 20.0, "remov_tot": 100.0})
        _insert_office("d_mo_b", 2024, "NC", "37005", {"remov_death": 300.0, "remov_tot": 400.0})

        mail_base = {
            "turnout_tot": 5000.0,
            "turnout_ed": 2000.0,
            "turnout_ev": 1000.0,
            "turnout_mail": 2000.0,
        }
        _insert_office("m_bad", 2024, "NC", "37007", mail_base | {"mail_count": 1000.0})
        _insert_office("m_off", 2024, "NC", "37009", mail_base | {"mail_count": 2000.0})
        con.executemany(
            "INSERT INTO state_mail_ballots VALUES (?,?,?,?,?,?,?)",
            [
                (2024, "37007", "nc_absentee", None, None, 2000.0, None),
                (2024, "37009", "nc_absentee", None, None, 800.0, None),
            ],
        )

        _insert_office(
            "c_bad",
            2024,
            "NC",
            "37011",
            {
                "turnout_tot": 9000.0,
                "turnout_ed": 1000.0,
                "turnout_ev": 1000.0,
                "turnout_mail": 500.0,
            },
        )
        _insert_office(
            "c_ok",
            2024,
            "NC",
            "37013",
            {"regist_tot": 10000.0, "turnout_tot": 5000.0, "remov_convic": 999.0},
        )
        _insert_office(
            "c_inc",
            2024,
            "NC",
            "37015",
            {"regist_tot": 10000.0, "turnout_tot": 5000.0, "remov_convic": 888.0},
        )
        con.executemany(
            "INSERT INTO odd_numbers VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    "c_bad",
                    "turnout_tot",
                    2024,
                    "NC",
                    "37011",
                    "c_bad",
                    9000.0,
                    2500.0,
                    2000.0,
                    3000.0,
                    4,
                    "far_from_other_surveys",
                    "high",
                ),
                (
                    "c_ok",
                    "remov_convic",
                    2024,
                    "NC",
                    "37013",
                    "c_ok",
                    999.0,
                    50.0,
                    30.0,
                    70.0,
                    4,
                    "far_from_other_surveys",
                    "high",
                ),
                (
                    "c_inc",
                    "remov_convic",
                    2024,
                    "NC",
                    "37015",
                    "c_inc",
                    888.0,
                    50.0,
                    30.0,
                    70.0,
                    4,
                    "far_from_other_surveys",
                    "high",
                ),
            ],
        )
        con.execute(
            "INSERT INTO survey_inconsistent_numbers VALUES "
            "('office', 'c_inc', 2024, '37015', 'remov_convic')"
        )
        con.execute(
            "INSERT INTO doubtful_numbers VALUES "
            "(NULL, '2024', 'NC', 'mail_ret', 12345.0, 'Reviewed manually.')"
        )
        con.execute(
            "INSERT INTO unusual_states VALUES "
            "('mail_trans_tot', 2024, 'VA', 99999.0, 'State jump.')"
        )

        con.execute(f"CREATE TABLE survey_totals AS {(TABLES / 'survey_totals.sql').read_text()}")
        sql = compile_audit_sql(TABLES / "survey_unusual_numbers.sql", ts_cols, det_cols)
        rows = con.execute(
            f"SELECT level, eavs_row_id, place_id, question, reason, evidence FROM ({sql})"
        ).fetchall()
    finally:
        con.close()

    by_key = {(r[0], r[1], r[2], r[3]): (r[4], r[5] or "") for r in rows}
    checks = {
        "deaths_high_catchup": by_key.get(("office", "d_hi_24", "37001", "remov_death"), ("", ""))[
            0
        ]
        == "far_from_deaths"
        and "catch-up purge" in by_key[("office", "d_hi_24", "37001", "remov_death")][1],
        "deaths_low_single_office": by_key.get(
            ("office", "d_lo_24", "37003", "remov_death"), ("", "")
        )[0]
        == "far_from_deaths",
        "state_counts_mismatch": by_key.get(("office", "m_bad", "37007", "mail_count"), ("", ""))[0]
        == "far_from_state_count"
        and "North Carolina's own file of absentee ballots"
        in by_key[("office", "m_bad", "37007", "mail_count")][1],
        "uncontradicted_odd_survives": by_key.get(
            ("office", "c_ok", "37013", "remov_convic"), ("", "")
        )[0]
        == "far_from_other_surveys",
        "contradicted_odd_says_so": by_key.get(
            ("office", "c_bad", "37011", "turnout_tot"), ("", "")
        )[0]
        == "contradicted_by_own_answers",
        "doubtful_state_checked": by_key.get(("state", None, "NC", "mail_ret"), ("", ""))[0]
        == "checked_one_by_one",
        "unusual_states_passthrough": by_key.get(("state", None, "VA", "mail_trans_tot"), ("", ""))[
            0
        ]
        == "state_far_from_other_surveys",
    }
    controls = {
        "deaths_low_multi_office_suppressed": ("office", "d_mo_a", "37005", "remov_death")
        not in by_key,
        "state_is_off_suppressed": ("office", "m_off", "37009", "mail_count") not in by_key,
        "inconsistent_dedup_suppressed": ("office", "c_inc", "37015", "remov_convic") not in by_key,
    }
    return _score_table(checks, controls)


def flatten_audit_tables_csv(report: Mapping[str, object]) -> dict[str, object]:
    """Flatten `evaluate_audit_tables()` output into scalar columns safe for CSV export."""
    row: dict[str, object] = {k: v for k, v in report.items() if k != "tables"}
    tables = report.get("tables")
    if isinstance(tables, Mapping):
        for name, sub in tables.items():
            if isinstance(sub, Mapping):
                for metric in ("planted", "caught", "controls", "false_positives"):
                    row[f"{name}_{metric}"] = sub[metric]
    return row


def evaluate_audit_tables(
    seed: int = DEFAULT_SEED, run_date: str = DEFAULT_DATE
) -> dict[str, object]:
    """Run planted-error checks against the three survey audit tables with deterministic seeds."""
    ts_cols, det_cols = _number_columns()
    tables = {
        "survey_inconsistent_numbers": _eval_survey_inconsistent_numbers(seed, ts_cols, det_cols),
        "survey_unanswered_numbers": _eval_survey_unanswered_numbers(seed, ts_cols, det_cols),
        "survey_unusual_numbers": _eval_survey_unusual_numbers(seed, ts_cols, det_cols),
    }
    planted = sum(int(t["planted"]) for t in tables.values())
    caught = sum(int(t["caught"]) for t in tables.values())
    controls = sum(int(t["controls"]) for t in tables.values())
    false_positives = sum(int(t["false_positives"]) for t in tables.values())
    return {
        "date": run_date,
        "seed": seed,
        "planted": planted,
        "caught": caught,
        "recall": round(caught / planted, 4) if planted else 0.0,
        "controls": controls,
        "false_positives": false_positives,
        "tables": tables,
    }
