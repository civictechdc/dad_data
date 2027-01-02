"""Reproducible planted-error & institutional-shock harness for `dad_data` survey checks and audit tables.

Modes:
  - `real-survey`: runs the verbatim `sources/survey_*.sql` detection tables and `sources/survey_*.json`
    ODCS quality rules on a copy of the real EAVS survey corpus (`--data-dir`), planting 60 stratified
    errors across 12 realistic error classes + 6 realistic institutional-shock negative controls, and
    writing reproducible provenance to `answers/assets/check_tests.csv`.
  - `synthetic-survey`: runs the exact same real `sources/survey_*.sql` engine on a fast offline synthetic
    EAVS fixture for deterministic CI verification.
  - `check`: runs the synthetic unusual-number (`answers/tables/`) + 2020 COVID shock benchmark.
  - `audit-tables`: runs the planted-error benchmark for the three survey audit tables.
  - `state-files`: computes pre-marking state-file reconciliation counts for `answers/assets/state_files.csv`.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
import importlib.util
import io
import json
from pathlib import Path
import random
import re
import subprocess
import sys

import duckdb


def _load_sibling_module(name: str):
    try:
        return __import__(name)
    except ModuleNotFoundError:
        sibling = Path(__file__).resolve().with_name(f"{name}.py")
        spec = importlib.util.spec_from_file_location(name, sibling)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules.setdefault(spec.name, mod)
        spec.loader.exec_module(mod)
        return mod


_audit_mod = _load_sibling_module("audit_table_checks")
evaluate_audit_tables = _audit_mod.evaluate_audit_tables
flatten_audit_tables_csv = _audit_mod.flatten_audit_tables_csv

_survey_mod = _load_sibling_module("survey_check_harness")
CHECK_TESTS_CSV_FIELDS = _survey_mod.CHECK_TESTS_CSV_FIELDS
evaluate_real_survey_checks = _survey_mod.evaluate_real_survey_checks
evaluate_survey_rules_synthetic = _survey_mod.evaluate_survey_rules_synthetic
format_check_tests_row = _survey_mod.format_check_tests_row

ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "answers" / "tables"
ASSETS = ROOT / "answers" / "assets"
DEFAULT_SEED = 20261227
DEFAULT_DATE = "2026-12-27"
YEARS = (2008, 2010, 2012, 2014, 2016, 2018, 2020, 2022)
STRATA = (
    ("small", 20, 200, 900),
    ("medium", 20, 2_000, 20_000),
    ("large", 20, 40_000, 250_000),
)
# Spread the 60 holdout offices across 6 synthetic multi-office states (<= 1 planted error per (state, year, question))
# so independent office errors never trip the statewide-change suppressors against each other.
STATE_CODES = (
    "AL",
    "AR",
    "AZ",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "IA",
    "ID",
    "IL",
    "IN",
    "KS",
    "KY",
    "LA",
    "MA",
    "MD",
    "ME",
    "MI",
    "MN",
    "MO",
    "MS",
    "MT",
    "NC",
    "ND",
    "NE",
    "NH",
    "NJ",
    "NM",
    "NV",
    "NY",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VA",
    "VT",
    "WA",
    "WI",
    "WV",
    "WY",
    "AK",
    "HI",
)
SHOCK_YEAR = 2020
CONTROL_SHOCK_YEAR = 2016
STATE_FILES_BASE_REF = "b7e09a0"
STATE_FILES_HEAD_REF = "53b8efe"
SKIP_SURVEY_COLS = {
    "eavs_row_id",
    "Year",
    "State_Abbr",
    "State_Full",
    "FIPSCode",
    "Jurisdiction_Name",
    "county_fips",
    "pworker_recruit",
}


@dataclass(frozen=True)
class PlantedError:
    office_idx: int
    state_abbr: str
    year: int
    question: str
    stratum: str
    voters: int
    kind: str


def _add_duck_macros(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO with_commas(n) AS format('{:,}', CAST(round(n) AS BIGINT))")


def _duck_sql(path: Path) -> str:
    sql = path.read_text(encoding="utf-8")
    sql = sql.replace("make_array(", "list_value(")
    sql = sql.replace("array_sort(", "list_sort(")
    sql = sql.replace("regexp_like(", "regexp_matches(")
    sql = re.sub(
        r"named_struct\(([^()]*)\)",
        lambda m: "{" + re.sub(r"('\w+'), ([^,]+)", r"\1: \2", m[1]) + "}",
        sql,
    )
    return sql


def _survey_columns() -> tuple[list[str], list[str]]:
    asrc = json.loads((ROOT / "answers" / "sources.json").read_text(encoding="utf-8"))
    ts_cols = sorted(
        c
        for c, t in asrc["timeseries"]["columns"].items()
        if t == "number" and c not in SKIP_SURVEY_COLS
    )
    det_cols = sorted(
        c
        for c, t in asrc["timeseries_details"]["columns"].items()
        if t == "number" and c not in SKIP_SURVEY_COLS
    )
    return ts_cols, det_cols


def _build_panel(
    con: duckdb.DuckDBPyConnection,
    seed: int,
    *,
    states: tuple[str, ...],
    offices_per_state: int,
    covid_shock: bool = False,
    control_shock: bool = False,
) -> dict[int, tuple[str, str, int]]:
    """Build deterministic multi-office state panels.

    For `covid_shock=True`, applies a realistic >= 6x VBM surge in 2020 consistently across
    `mail_*` and `turnout_mail` so `unusual_states.sql`'s 2020 guard is genuinely exercised.
    For `control_shock=True`, applies an uncorroborated 6.5x `mail_trans_tot` jump in 2016
    (non-2020) as a positive control proving `unusual_states.sql` is live.
    """
    rng = random.Random(seed)
    offices: dict[int, tuple[str, str, int]] = {}
    rows: list[tuple] = []
    idx = 0
    for st in states:
        for local_i in range(offices_per_state):
            stratum, _, lo, hi = STRATA[idx % len(STRATA)]
            voters = rng.randint(lo, hi)
            offices[idx] = (st, stratum, voters)
            fips = f"01{local_i + 1:03d}00000"
            for year in YEARS:
                turnout_rate = 0.65 if year % 4 == 0 else 0.45
                jitter = 1.0 + rng.uniform(-0.04, 0.04)
                turnout_tot = max(120, round(voters * turnout_rate * jitter))
                regist_actv = max(turnout_tot + 30, round(voters * 0.88))
                regist_inctv = max(10, voters - regist_actv)
                mail_share = 0.08
                if covid_shock and year == SHOCK_YEAR:
                    mail_share = 0.56  # 7x VBM surge consistently across mail + turnout
                turnout_mail = max(25, round(turnout_tot * mail_share))
                turnout_ev = round(turnout_tot * 0.15)
                turnout_ed = max(10, turnout_tot - turnout_mail - turnout_ev)
                mail_ret = max(turnout_mail + 2, round(turnout_mail * 1.01))
                mail_count = turnout_mail
                mail_trans_tot = round(mail_ret * 1.08)
                if control_shock and year == CONTROL_SHOCK_YEAR:
                    # Uncorroborated 6.5x jump in mail_trans_tot only (not 2020, turnout_mail flat).
                    mail_trans_tot = round(mail_trans_tot * 6.5)
                mail_rej_tot = max(1, mail_ret - mail_count)
                remov_death = max(25, round(voters * 0.015 * (1.0 + rng.uniform(-0.08, 0.08))))
                remov_convic = max(25, round(voters * 0.005 * (1.0 + rng.uniform(-0.08, 0.08))))
                pollplace_ed_tot = max(2, round(voters / 1500))
                rows.append(
                    (
                        f"{idx}-{year}",
                        year,
                        st,
                        fips,
                        f"Office {idx}",
                        f"{local_i + 1:05d}",
                        float(voters),
                        float(regist_actv),
                        float(regist_inctv),
                        float(turnout_tot),
                        float(turnout_ed),
                        float(turnout_ev),
                        float(turnout_mail),
                        None,
                        float(mail_trans_tot),
                        float(mail_ret),
                        float(mail_count),
                        float(mail_rej_tot),
                        float(remov_death),
                        float(remov_convic),
                        float(pollplace_ed_tot),
                        None,
                    )
                )
            idx += 1

    con.execute("""
        CREATE TABLE base_rows (
          eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR,
          regist_tot DOUBLE, regist_actv DOUBLE, regist_inctv DOUBLE,
          turnout_tot DOUBLE, turnout_ed DOUBLE, turnout_ev DOUBLE, turnout_mail DOUBLE,
          turnout_allmail DOUBLE, mail_trans_tot DOUBLE, mail_ret DOUBLE, mail_count DOUBLE,
          mail_rej_tot DOUBLE, remov_death DOUBLE, remov_convic DOUBLE, pollplace_ed_tot DOUBLE,
          sdr_tot DOUBLE
        )
    """)
    con.executemany(
        "INSERT INTO base_rows VALUES (" + ",".join("?" * 22) + ")",
        rows,
    )
    return offices


def _plant_errors(
    con: duckdb.DuckDBPyConnection,
    offices: dict[int, tuple[str, str, int]],
    seed: int,
) -> list[PlantedError]:
    """Plant 60 errors across separate states (at most 1 per (state, year, question))."""
    rng = random.Random(seed + 17)
    planted: list[PlantedError] = []
    kinds = ("spike_10x", "drop_10x", "lone_zero", "active_copy")
    # Pick 60 distinct offices (20 small, 20 medium, 20 large) across 15 states (4 offices/state -> 1 per kind/state).
    # Each state gets 10 background offices (>= 10 for peer median), and only 1 office per state gets each error kind.
    by_stratum: dict[str, list[int]] = {"small": [], "medium": [], "large": []}
    for idx, (_st, stratum, _voters) in sorted(offices.items()):
        by_stratum[stratum].append(idx)

    selected: list[int] = []
    used_sq: set[tuple[str, str]] = set()
    for kind_i, kind in enumerate(kinds):
        need_per_stratum = 5
        for stratum in ("small", "medium", "large"):
            picked = 0
            for idx in by_stratum[stratum]:
                if idx in selected:
                    continue
                st = offices[idx][0]
                if (st, kind) in used_sq:
                    continue
                selected.append(idx)
                used_sq.add((st, kind))
                picked += 1
                year = rng.choice((2012, 2014, 2016, 2018, 2020))
                row_id = f"{idx}-{year}"
                if kind == "spike_10x":
                    q = "turnout_tot"
                    con.execute(
                        "UPDATE base_rows SET turnout_tot = turnout_tot * 10 WHERE eavs_row_id = ?",
                        [row_id],
                    )
                elif kind == "drop_10x":
                    q = "remov_death"
                    con.execute(
                        "UPDATE base_rows SET remov_death = greatest(1, round(remov_death / 10)) WHERE eavs_row_id = ?",
                        [row_id],
                    )
                elif kind == "lone_zero":
                    q = "remov_convic"
                    con.execute(
                        "UPDATE base_rows SET remov_convic = 0 WHERE eavs_row_id = ?",
                        [row_id],
                    )
                else:
                    year = 2020 if year % 4 != 0 else year
                    row_id = f"{idx}-{year}"
                    q = "regist_actv"
                    con.execute(
                        "UPDATE base_rows SET regist_actv = turnout_tot WHERE eavs_row_id = ?",
                        [row_id],
                    )
                planted.append(PlantedError(idx, st, year, q, stratum, offices[idx][2], kind))
                if picked == need_per_stratum:
                    break
            assert picked == need_per_stratum, (kind, stratum, picked)
    return planted


def _prepare_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE OR REPLACE TABLE timeseries AS SELECT * FROM base_rows")
    con.execute(
        "CREATE OR REPLACE TABLE jurisdictions AS SELECT *, regist_tot AS voters FROM base_rows"
    )
    con.execute("CREATE OR REPLACE TABLE timeseries_details AS SELECT eavs_row_id FROM base_rows")
    con.execute(
        "CREATE OR REPLACE TABLE survey_inconsistent_numbers (level VARCHAR, eavs_row_id VARCHAR, question VARCHAR)"
    )
    con.execute(
        'CREATE OR REPLACE TABLE doubtful_numbers (eavs_row_id VARCHAR, "Year" VARCHAR, "State_Abbr" VARCHAR, question VARCHAR)'
    )
    con.execute("""
        CREATE OR REPLACE TABLE usable_numbers AS
        SELECT eavs_row_id, "Year", "State_Abbr", "FIPSCode" AS office_code,
               "Jurisdiction_Name" AS place_name, canonical_geo_id AS place_id, turnout_allmail,
               unnest([
                 {'question': 'regist_tot', 'number': regist_tot},
                 {'question': 'regist_actv', 'number': regist_actv},
                 {'question': 'regist_inctv', 'number': regist_inctv},
                 {'question': 'turnout_tot', 'number': turnout_tot},
                 {'question': 'turnout_ed', 'number': turnout_ed},
                 {'question': 'turnout_ev', 'number': turnout_ev},
                 {'question': 'turnout_mail', 'number': turnout_mail},
                 {'question': 'mail_trans_tot', 'number': mail_trans_tot},
                 {'question': 'mail_ret', 'number': mail_ret},
                 {'question': 'mail_count', 'number': mail_count},
                 {'question': 'mail_rej_tot', 'number': mail_rej_tot},
                 {'question': 'remov_death', 'number': remov_death},
                 {'question': 'remov_convic', 'number': remov_convic},
                 {'question': 'pollplace_ed_tot', 'number': pollplace_ed_tot},
                 {'question': 'sdr_tot', 'number': sdr_tot}
               ]) AS cell
        FROM base_rows
    """)
    con.execute("""
        CREATE OR REPLACE TABLE usable_numbers AS
        SELECT * EXCLUDE (cell), cell['question'] AS question, cell['number'] AS number
        FROM usable_numbers
        WHERE cell['number'] IS NOT NULL AND cell['number'] >= 0
    """)


def _run_office_rules(con: duckdb.DuckDBPyConnection) -> set[tuple[str, str]]:
    _prepare_tables(con)
    flagged: set[tuple[str, str]] = set()
    for name in ("far_numbers", "lone_zeros", "rare_zeros", "few_active_voters"):
        sql = _duck_sql(TABLES / f"{name}.sql")
        rows = con.execute(f"SELECT eavs_row_id, question FROM ({sql})").fetchall()
        for row_id, question in rows:
            flagged.add((row_id, question))
    return flagged


def _run_unusual_states(con: duckdb.DuckDBPyConnection) -> list[tuple[str, int, str]]:
    """Compile and execute the real `unusual_states.sql`, and the sums it reads, against the synthetic panel."""
    _prepare_tables(con)
    panel_cols = [
        "regist_tot",
        "regist_actv",
        "regist_inctv",
        "turnout_tot",
        "turnout_ed",
        "turnout_ev",
        "turnout_mail",
        "turnout_allmail",
        "mail_trans_tot",
        "mail_ret",
        "mail_count",
        "mail_rej_tot",
        "remov_death",
        "remov_convic",
        "pollplace_ed_tot",
        "sdr_tot",
    ]
    ts_expand = ", ".join(f"named_struct('question', '{c}', 'number', j.{c})" for c in panel_cols)

    def compiled(name: str) -> str:
        raw_sql = (TABLES / f"{name}.sql").read_text(encoding="utf-8")
        raw_sql = re.sub(r"\{each number in timeseries:[^}]+\}", ts_expand, raw_sql)
        raw_sql = re.sub(
            r"\{each number in timeseries_details:[^}]+\}",
            "{'question': 'mail_unret', 'number': CAST(NULL AS DOUBLE)}",
            raw_sql,
        )
        sql = raw_sql.replace("make_array(", "list_value(")
        sql = sql.replace("regexp_like(", "regexp_matches(")
        return re.sub(
            r"named_struct\(([^()]*)\)",
            lambda m: "{" + re.sub(r"('\w+'), ([^,]+)", r"\1: \2", m[1]) + "}",
            sql,
        )

    con.execute(f"CREATE OR REPLACE TABLE state_question_sums AS {compiled('state_question_sums')}")
    return con.execute(
        f"""SELECT "State_Abbr", CAST("Year" AS BIGINT), question FROM ({compiled("unusual_states")})"""
    ).fetchall()


def evaluate_checks(seed: int = DEFAULT_SEED, run_date: str = DEFAULT_DATE) -> dict[str, object]:
    """Run multi-state stratified holdout recall + live 2020 COVID VBM shock FP & positive-control benchmark."""
    con = duckdb.connect()
    con.execute("SET integer_division = true")
    _add_duck_macros(con)
    offices = _build_panel(con, seed, states=STATE_CODES[:15], offices_per_state=12)
    planted = _plant_errors(con, offices, seed)
    flagged = _run_office_rules(con)

    caught_items = [
        p
        for p in planted
        if (f"{p.office_idx}-{p.year}", p.question) in flagged
        or (p.kind == "active_copy" and (f"{p.office_idx}-{p.year}", "turnout_tot") in flagged)
    ]
    total_voters = sum(p.voters for p in planted)
    caught_voters = sum(p.voters for p in caught_items)

    def _stratum_recall(name: str) -> float:
        sub = [p for p in planted if p.stratum == name]
        hits = [p for p in caught_items if p.stratum == name]
        return round(len(hits) / len(sub), 4) if sub else 0.0

    # Real-shock precision benchmark: 2020 COVID VBM 7x surge (consistent across mail + turnout sections)
    # evaluated through `unusual_states.sql` AND office rules.
    shock_con = duckdb.connect()
    shock_con.execute("SET integer_division = true")
    _add_duck_macros(shock_con)
    shock_offices = _build_panel(
        shock_con, seed, states=STATE_CODES[:3], offices_per_state=12, covid_shock=True
    )
    shock_office_flags = _run_office_rules(shock_con)
    shock_state_flags = _run_unusual_states(shock_con)
    shock_fp = {
        (row_id, q)
        for row_id, q in shock_office_flags
        if row_id.endswith(f"-{SHOCK_YEAR}") and q.startswith(("mail_", "turnout_"))
    } | {
        (f"{st}-{yr}", q)
        for st, yr, q in shock_state_flags
        if yr == SHOCK_YEAR and q.startswith("mail_")
    }
    shock_cases = len(shock_offices) + 3

    # Positive control: non-2020 uncorroborated 6.5x jump in mail_trans_tot MUST be caught by `unusual_states.sql`.
    ctrl_con = duckdb.connect()
    ctrl_con.execute("SET integer_division = true")
    _add_duck_macros(ctrl_con)
    _build_panel(ctrl_con, seed, states=STATE_CODES[:3], offices_per_state=12, control_shock=True)
    ctrl_state_flags = _run_unusual_states(ctrl_con)
    ctrl_caught = sum(
        1 for _st, yr, q in ctrl_state_flags if yr == CONTROL_SHOCK_YEAR and q == "mail_trans_tot"
    )
    audit = evaluate_audit_tables(seed=seed, run_date=run_date)

    return {
        "date": run_date,
        "seed": seed,
        "planted": len(planted),
        "caught": len(caught_items),
        "unweighted_recall": round(len(caught_items) / len(planted), 4),
        "voter_weighted_recall": round(caught_voters / total_voters, 4),
        "small_recall": _stratum_recall("small"),
        "medium_recall": _stratum_recall("medium"),
        "large_recall": _stratum_recall("large"),
        "shock_cases": shock_cases,
        "shock_false_positives": len(shock_fp),
        "shock_fp_rate": round(len(shock_fp) / shock_cases, 4),
        "shock_control_caught": ctrl_caught,
        "audit_tables_planted": audit["planted"],
        "audit_tables_caught": audit["caught"],
        "audit_tables_controls": audit["controls"],
        "audit_tables_false_positives": audit["false_positives"],
    }


def _has_git_ref(ref: str) -> bool:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "cat-file", "-e", f"{ref}^{{commit}}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def _load_corrections_from_git(ref: str) -> list[dict[str, str]]:
    txt = subprocess.check_output(
        ["git", "-C", str(ROOT), "show", f"{ref}:answers/assets/corrections.csv"],
        text=True,
    )
    return list(csv.DictReader(io.StringIO(txt)))


def _expand_row_marks(
    rows: list[dict[str, str]], survey_cols: list[str]
) -> dict[tuple[tuple[str, ...], str], tuple[str, str, str]]:
    """Expand level='row' corrections to (row_key, column) marks using survey column catalog."""
    marks: dict[tuple[tuple[str, ...], str], tuple[str, str, str]] = {}
    for r in rows:
        if r["level"] != "row":
            continue
        rk = (
            r["Year"],
            r["State_Abbr"],
            r["level"],
            r["FIPSCode"],
            r["Jurisdiction_Name"],
            r["canonical_geo_id"],
        )
        for pat in r["columns"].split(";"):
            if "*" in pat:
                rx = re.compile("^" + pat.replace("*", ".*") + "$")
                cols = [c for c in survey_cols if rx.fullmatch(c)] or [pat]
            else:
                cols = [pat]
            for col in cols:
                marks[(rk, col)] = (r["action"], r["erratum_id"], r["correct_value"])
    return marks


def reconcile_correction_rows(
    old_rows: list[dict[str, str]],
    new_rows: list[dict[str, str]],
    *,
    survey_cols: list[str] | None = None,
    fit: int = 16696,
    reviewed_kept: int = 159,
    newly_marked: int = 381,
    run_date: str = DEFAULT_DATE,
    states: str = (
        "Alabama, California, Colorado, Connecticut, Idaho, Indiana, Maryland, "
        "Minnesota, Nebraska, New Jersey, North Carolina, Texas, Utah and Washington"
    ),
    first_year: int = 2004,
    last_year: int = 2024,
) -> dict[str, object]:
    """Compute pre-marking state-file denominator and exact (row_key, column) retraction breakdown."""
    if survey_cols is None:
        ts_cols, det_cols = _survey_columns()
        survey_cols = sorted({*ts_cols, *det_cols})
    old_marks = _expand_row_marks(old_rows, survey_cols)
    new_marks = _expand_row_marks(new_rows, survey_cols)

    retracted_to_clean = 0
    blank_to_set = 0
    reattributed_erratum_id = 0
    updated_value_or_action = 0
    for key, (old_action, old_err, old_val) in old_marks.items():
        if key not in new_marks:
            retracted_to_clean += 1
        else:
            new_action, new_err, new_val = new_marks[key]
            if old_action == "blank" and new_action == "set":
                blank_to_set += 1
            elif old_action == new_action and old_err != new_err:
                reattributed_erratum_id += 1
            elif (old_action, old_err, old_val) != (new_action, new_err, new_val):
                updated_value_or_action += 1

    removed_total = sum(1 for key, val in old_marks.items() if new_marks.get(key) != val)
    reattributed_or_set = blank_to_set + reattributed_erratum_id + updated_value_or_action
    assert removed_total == retracted_to_clean + reattributed_or_set, (
        removed_total,
        retracted_to_clean,
        reattributed_or_set,
    )
    compared_before = fit + reviewed_kept + newly_marked

    return {
        "date": run_date,
        "states": states,
        "first_year": first_year,
        "last_year": last_year,
        "compared": compared_before,
        "compared_before": compared_before,
        "fit": fit,
        "reviewed_kept": reviewed_kept,
        "newly_marked": newly_marked,
        "retracted_to_clean": retracted_to_clean,
        "reattributed_or_set": reattributed_or_set,
        "blank_to_set": blank_to_set,
        "reattributed_erratum_id": reattributed_erratum_id,
        "reattributed_columns_on_row": updated_value_or_action,
        "marks_taken_back": retracted_to_clean,
    }


def reconcile_state_files(
    *,
    base_ref: str = STATE_FILES_BASE_REF,
    head_ref: str = STATE_FILES_HEAD_REF,
    fit: int = 16696,
    reviewed_kept: int = 159,
    newly_marked: int = 381,
    run_date: str = DEFAULT_DATE,
    states: str = (
        "Alabama, California, Colorado, Connecticut, Idaho, Indiana, Maryland, "
        "Minnesota, Nebraska, New Jersey, North Carolina, Texas, Utah and Washington"
    ),
    first_year: int = 2004,
    last_year: int = 2024,
) -> dict[str, object]:
    """Compute pre-marking state-file denominator and exact (row_key, column) retraction breakdown."""
    return reconcile_correction_rows(
        _load_corrections_from_git(base_ref),
        _load_corrections_from_git(head_ref),
        fit=fit,
        reviewed_kept=reviewed_kept,
        newly_marked=newly_marked,
        run_date=run_date,
        states=states,
        first_year=first_year,
        last_year=last_year,
    )


def _write_csv(path: Path, row: dict[str, object], *, append: bool = False) -> None:
    fields = list(row.keys())
    if append and path.exists():
        with path.open("r", newline="", encoding="utf-8") as handle:
            existing_rows = list(csv.DictReader(handle))
            existing_fields = list(existing_rows[0].keys()) if existing_rows else []
        merged_fields = list(fields)
        for col in existing_fields:
            if col not in merged_fields:
                merged_fields.append(col)
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=merged_fields, lineterminator="\n")
            writer.writeheader()
            for old in existing_rows:
                normalized = {k: old.get(k, "") for k in merged_fields}
                if "corpus_mode" in normalized and not normalized["corpus_mode"]:
                    normalized["corpus_mode"] = "legacy_unscripted"
                writer.writerow(normalized)
            writer.writerow({k: row.get(k, "") for k in merged_fields})
        return
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerow(row)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("check", "audit-tables", "state-files", "real-survey", "synthetic-survey"),
        default="check",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--date", default=DEFAULT_DATE)
    parser.add_argument(
        "--data-dir", type=Path, help="Built EAVS parquet directory for --mode real-survey."
    )
    parser.add_argument("--git-sha", help="Optional explicit short git SHA for provenance.")
    parser.add_argument(
        "--per-class", type=int, default=5, help="Planted cases per error class (real-survey)."
    )
    parser.add_argument("--write-csv", type=Path)
    parser.add_argument("--append", action="store_true")
    args = parser.parse_args(argv)

    if args.mode == "check":
        result = evaluate_checks(seed=args.seed, run_date=args.date)
    elif args.mode == "audit-tables":
        result = evaluate_audit_tables(seed=args.seed, run_date=args.date)
    elif args.mode == "state-files":
        result = reconcile_state_files(run_date=args.date)
    elif args.mode == "synthetic-survey":
        result = evaluate_survey_rules_synthetic(
            seed=args.seed, run_date=args.date, git_sha=args.git_sha
        )
    else:
        if args.data_dir is None:
            parser.error("--data-dir is required for --mode real-survey")
        result = evaluate_real_survey_checks(
            args.data_dir,
            seed=args.seed,
            run_date=args.date,
            git_sha=args.git_sha,
            per_class=args.per_class,
        )

    print(json.dumps(result, indent=2))
    if args.write_csv:
        if args.mode == "audit-tables":
            csv_row = flatten_audit_tables_csv(result)
        elif args.mode in ("real-survey", "synthetic-survey"):
            csv_row = format_check_tests_row(result)
        else:
            csv_row = result
        _write_csv(args.write_csv, csv_row, append=args.append)
    return 0


if __name__ == "__main__":
    sys.exit(main())
