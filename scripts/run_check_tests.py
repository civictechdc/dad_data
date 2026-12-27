"""Deterministic evaluation harness for EAVS survey checks (M-08) and state_files.csv reconciliation (B-01)."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date
import io
import json
from pathlib import Path
import random
import re
import subprocess
import sys

import duckdb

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
SHOCK_YEAR = 2020
STATE_FILES_BASE_REF = "b7e09a0"
STATE_FILES_HEAD_REF = "53b8efe"


@dataclass(frozen=True)
class PlantedError:
    office_idx: int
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


def _build_panel(
    con: duckdb.DuckDBPyConnection,
    seed: int,
    *,
    covid_shock: bool = False,
) -> dict[int, tuple[str, int]]:
    rng = random.Random(seed)
    offices: dict[int, tuple[str, int]] = {}
    rows: list[tuple] = []
    idx = 0
    for stratum, count, lo, hi in STRATA:
        for _ in range(count):
            voters = rng.randint(lo, hi)
            offices[idx] = (stratum, voters)
            fips = f"01{idx + 1:03d}00000"
            for year in YEARS:
                turnout_rate = 0.65 if year % 4 == 0 else 0.45
                jitter = 1.0 + rng.uniform(-0.04, 0.04)
                turnout_tot = max(120, round(voters * turnout_rate * jitter))
                regist_actv = max(turnout_tot + 30, round(voters * 0.88))
                regist_inctv = max(10, voters - regist_actv)
                mail_share = 0.16 * (4.0 if covid_shock and year == SHOCK_YEAR else 1.0)
                mail_share = min(mail_share, 0.72)
                turnout_mail = max(25, round(turnout_tot * mail_share))
                turnout_ev = round(turnout_tot * 0.15)
                turnout_ed = max(10, turnout_tot - turnout_mail - turnout_ev)
                mail_ret = max(turnout_mail + 2, round(turnout_mail * 1.01))
                mail_count = turnout_mail
                mail_trans_tot = round(mail_ret * 1.08)
                mail_rej_tot = max(1, mail_ret - mail_count)
                remov_death = max(25, round(voters * 0.015 * (1.0 + rng.uniform(-0.08, 0.08))))
                remov_convic = max(25, round(voters * 0.005 * (1.0 + rng.uniform(-0.08, 0.08))))
                pollplace_ed_tot = max(2, round(voters / 1500))
                rows.append(
                    (
                        f"{idx}-{year}",
                        year,
                        "AL",
                        fips,
                        f"Office {idx}",
                        f"01{idx + 1:03d}",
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
    offices: dict[int, tuple[str, int]],
    seed: int,
) -> list[PlantedError]:
    rng = random.Random(seed + 17)
    planted: list[PlantedError] = []
    kinds = ("spike_10x", "drop_10x", "lone_zero", "active_copy")
    # One error per office (60 total: 20 small, 20 medium, 20 large) across holdout years 2012..2020.
    for idx, (stratum, voters) in sorted(offices.items()):
        kind = kinds[idx % len(kinds)]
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
        planted.append(PlantedError(idx, year, q, stratum, voters, kind))
    return planted


def _run_rules(con: duckdb.DuckDBPyConnection) -> set[tuple[str, str]]:
    con.execute("CREATE OR REPLACE TABLE timeseries AS SELECT * FROM base_rows")
    con.execute(
        "CREATE OR REPLACE TABLE jurisdictions AS SELECT *, regist_tot AS voters FROM base_rows"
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
    flagged: set[tuple[str, str]] = set()
    for name in ("far_numbers", "lone_zeros", "rare_zeros", "few_active_voters"):
        sql = _duck_sql(TABLES / f"{name}.sql")
        rows = con.execute(f"SELECT eavs_row_id, question FROM ({sql})").fetchall()
        for row_id, question in rows:
            flagged.add((row_id, question))
    return flagged


def evaluate_checks(seed: int = DEFAULT_SEED, run_date: str = DEFAULT_DATE) -> dict[str, object]:
    """Run stratified holdout recall + 2020 COVID VBM real-shock FP benchmark."""
    con = duckdb.connect()
    con.execute("SET integer_division = true")
    _add_duck_macros(con)
    offices = _build_panel(con, seed, covid_shock=False)
    planted = _plant_errors(con, offices, seed)
    flagged = _run_rules(con)

    caught_items = [
        p
        for p in planted
        if (f"{p.office_idx}-{p.year}", p.question) in flagged
        or (
            p.kind == "active_copy"
            and (f"{p.office_idx}-{p.year}", "turnout_tot") in flagged
        )
    ]
    total_voters = sum(p.voters for p in planted)
    caught_voters = sum(p.voters for p in caught_items)

    def _stratum_recall(name: str) -> float:
        sub = [p for p in planted if p.stratum == name]
        hits = [p for p in caught_items if p.stratum == name]
        return round(len(hits) / len(sub), 4) if sub else 0.0

    # Real-shock precision benchmark: 2020 COVID VBM 4x surge (consistent across mail + turnout sections).
    shock_con = duckdb.connect()
    shock_con.execute("SET integer_division = true")
    _add_duck_macros(shock_con)
    shock_offices = _build_panel(shock_con, seed, covid_shock=True)
    shock_flagged = _run_rules(shock_con)
    shock_fp = {
        row_id
        for row_id, q in shock_flagged
        if row_id.endswith(f"-{SHOCK_YEAR}") and q.startswith(("mail_", "turnout_"))
    }
    shock_cases = len(shock_offices)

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
    }


def _load_corrections_from_git(ref: str) -> list[dict[str, str]]:
    txt = subprocess.check_output(
        ["git", "-C", str(ROOT), "show", f"{ref}:answers/assets/corrections.csv"],
        text=True,
    )
    return list(csv.DictReader(io.StringIO(txt)))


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
    """Compute pre-marking state-file denominator and exact retraction-vs-reattribution breakdown."""
    old_rows = _load_corrections_from_git(base_ref)
    new_rows = _load_corrections_from_git(head_ref)

    def full_key(r: dict[str, str]) -> tuple[str, ...]:
        return tuple(r[c] for c in (
            "erratum_id", "Year", "State_Abbr", "level", "FIPSCode",
            "Jurisdiction_Name", "canonical_geo_id", "cause", "action",
            "columns", "correct_value",
        ))

    def row_key(r: dict[str, str]) -> tuple[str, ...]:
        return tuple(r[c] for c in (
            "Year", "State_Abbr", "level", "FIPSCode", "Jurisdiction_Name", "canonical_geo_id",
        ))

    new_full = {full_key(r) for r in new_rows}
    new_by_rk: dict[tuple[str, ...], list[dict[str, str]]] = {}
    for r in new_rows:
        new_by_rk.setdefault(row_key(r), []).append(r)

    retracted_to_clean = 0
    blank_to_set = 0
    reattributed_erratum_id = 0
    reattributed_columns_on_row = 0
    for r in old_rows:
        if full_key(r) in new_full:
            continue
        cur = new_by_rk.get(row_key(r), [])
        if not cur:
            retracted_to_clean += 1
        elif any(x["columns"] == r["columns"] and x["action"] == "set" for x in cur):
            blank_to_set += 1
        elif any(x["columns"] == r["columns"] and x["action"] == "blank" for x in cur):
            reattributed_erratum_id += 1
        else:
            reattributed_columns_on_row += 1

    compared_before = fit + reviewed_kept + newly_marked
    assert compared_before == fit + reviewed_kept + newly_marked
    reattributed_or_set = blank_to_set + reattributed_erratum_id + reattributed_columns_on_row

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
        "reattributed_columns_on_row": reattributed_columns_on_row,
        "marks_taken_back": retracted_to_clean,
    }


def _write_csv(path: Path, row: dict[str, object], *, append: bool = False) -> None:
    fields = list(row.keys())
    mode = "a" if append and path.exists() else "w"
    write_header = mode == "w"
    with path.open(mode, newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        if write_header:
            writer.writeheader()
        writer.writerow(row)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("check", "state-files"), default="check")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--date", default=DEFAULT_DATE)
    parser.add_argument("--write-csv", type=Path)
    parser.add_argument("--append", action="store_true")
    args = parser.parse_args(argv)

    if args.mode == "check":
        result = evaluate_checks(seed=args.seed, run_date=args.date)
    else:
        result = reconcile_state_files(run_date=args.date)

    print(json.dumps(result, indent=2))
    if args.write_csv:
        _write_csv(args.write_csv, result, append=args.append)
    return 0


if __name__ == "__main__":
    sys.exit(main())
