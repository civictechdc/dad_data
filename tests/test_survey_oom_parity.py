"""Parity and DataFusion-planner regression tests for the 4 GB DocSpec survey SQL rewrites."""

from collections import defaultdict
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import subprocess

import duckdb
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "sources"
MODIFIED_TABLES = (
    "survey_usual_numbers",
    "survey_unmarked_numbers",
    "survey_traded_rows",
    "survey_low_parts",
    "survey_ruled_out_zeros",
)
PHYSICAL_TO_SQL = {
    "Utf8": "VARCHAR",
    "Int64": "BIGINT",
    "Float64": "DOUBLE",
    "Boolean": "BOOLEAN",
}


def _find_docspec() -> str | None:
    found = shutil.which("docspec")
    if found:
        return found
    candidate = Path.home() / ".cargo" / "bin" / "docspec"
    return str(candidate) if candidate.is_file() else None


def _row_id(year: int, state: str, code: str, name: str, part: str = "1") -> str:
    return f"{year}|{state}|{code}|{name}|{part}"


def _connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    return con


def _extract_spreads_cte(sql: str) -> str:
    match = re.search(
        r"(spread_ranked AS \(.*?^spreads AS \(.*?^\))", sql, re.MULTILINE | re.DOTALL
    )
    assert match, "spread_ranked/spreads CTEs missing from survey_traded_rows.sql"
    return match.group(1)


def test_traded_rows_window_median_matches_exact_median_odd_even_ties_and_negatives() -> None:
    """`spread_ranked` + `spreads` matches DuckDB exact `median()` for group sizes 1..6."""
    cases = {
        "q1": [-2.5],  # cnt=1, negative size
        "q2": [-3.0, -1.0],  # cnt=2, even
        "q3": [0.1, 0.1, 1.5],  # cnt=3, duplicates, below 0.25 floor
        "q4": [-1.2, -0.4, -0.4, 2.0],  # cnt=4, even with duplicates
        "q5": [0.0, 0.3, 0.7, 0.7, 4.2],  # cnt=5, odd with duplicate median
        "q6": [-5.0, -1.1, 0.2, 1.0, 1.8, 6.0],  # cnt=6, even
    }
    con = _connect()
    con.execute(
        "CREATE TABLE survey_usual_numbers "
        "(eavs_row_id VARCHAR, question VARCHAR, size DOUBLE, usual_size DOUBLE, above_zero BOOLEAN)"
    )
    rows = []
    for question, sizes in cases.items():
        for i, val in enumerate(sizes):
            rows.append((_row_id(2020, "AL", f"01{i:03d}", f"O{i}"), question, val, 0.0, True))
        # NULL usual_size must be excluded from rank/count
        rows.append((_row_id(2022, "AL", "01999", "SKIP"), question, 99.0, None, True))
    con.executemany("INSERT INTO survey_usual_numbers VALUES (?, ?, ?, ?, ?)", rows)

    cte = _extract_spreads_cte((HERE / "survey_traded_rows.sql").read_text())
    got = dict(
        con.execute(f"WITH {cte} SELECT question, spread FROM spreads ORDER BY question").fetchall()
    )
    expected = {
        question: max(statistics.median(abs(v) for v in vals), 0.25)
        for question, vals in cases.items()
    }
    assert set(got) == set(expected)
    for question, exp_val in expected.items():
        assert math.isclose(got[question], exp_val, rel_tol=0.0, abs_tol=1e-12)


def test_usual_numbers_leave_one_out_median_and_fallbacks() -> None:
    """`survey_usual_numbers.sql` matches Python leave-one-out median across all regimes."""
    con = _connect()
    con.execute(
        "CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE)"
    )
    rows: list[tuple[str, str, float]] = []
    years = [2014, 2016, 2018, 2020, 2022]

    # State-typical (>=10 offices in AL for q_state): includes negative centered sizes & ties.
    for yr in years:
        for i in range(12):
            num = float((i + 1) * 100)
            if i == 0:
                num = {2014: 10.0, 2016: 10.0, 2018: 50.0, 2020: 100.0, 2022: 5000.0}[yr]
            rows.append((_row_id(yr, "AL", f"01{i:03d}", f"COUNTY {i}"), "q_state", num))

    # A question that hardly any office of a larger state answered, though ten or more did elsewhere: nothing to compare with.
    for yr in years[:4]:
        rows += [
            (_row_id(yr, "AL", f"01{i:03d}", f"COUNTY {i}"), "q_nat", 300.0 if i < 3 else 0.0)
            for i in range(12)
        ]

    # Measured against the whole country (AK never has 10 offices, >=10 offices nationally in TX) for surveys=4.
    for yr in years[:4]:
        for i in range(10):
            rows.append((_row_id(yr, "TX", f"48{i:03d}", f"TX {i}"), "q_nat", float(200 + i * 50)))
        rows.append(
            (
                _row_id(yr, "AK", "02001", "AK ONE"),
                "q_nat",
                {2014: 5.0, 2016: 15.0, 2018: 15.0, 2020: 90.0}[yr],
            )
        )

    # Surveys=1, 2, 3 and number=0.0 in AK, with ten offices in TX to compare with.
    for yr in (2016, 2018, 2020):
        for i in range(10):
            rows.append((_row_id(yr, "TX", f"48{i:03d}", f"TX {i}"), "q_zero", float(20 + i * 10)))
    for code, yr_list, vals in (
        ("02101", [2020], [50.0]),
        ("02102", [2018, 2020], [50.0, 80.0]),
        ("02103", [2016, 2018, 2020], [10.0, 40.0, 90.0]),
        ("02104", [2016, 2018, 2020], [0.0, 40.0, 90.0]),
    ):
        for yr, val in zip(yr_list, vals, strict=True):
            rows.append((_row_id(yr, "AK", code, f"Z {code}"), "q_zero", val))

    # Fewer than 10 offices nationally: nothing to compare with either.
    rows.append((_row_id(2020, "AK", "02001", "AK ONE"), "q_rare", 7.0))

    # Non-primary part ('2') and negative number must be excluded.
    rows.append((_row_id(2020, "AK", "02103", "Z 02103", part="2"), "q_zero", 999.0))
    rows.append((_row_id(2022, "AK", "02103", "Z 02103"), "q_zero", -1.0))

    con.executemany("INSERT INTO survey_numbers VALUES (?, ?, ?)", rows)
    got_rows = con.execute((HERE / "survey_usual_numbers.sql").read_text()).fetchall()
    got = {(rid, q): (size, usual, above_zero) for rid, q, size, usual, above_zero in got_rows}

    # Independent Python computation of baselines and leave-one-out medians.
    valid = [(rid, q, n) for rid, q, n in rows if n >= 0 and rid.split("|")[4] == "1"]
    state_vals: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    nat_vals: dict[tuple[str, str], list[float]] = defaultdict(list)
    codes: dict[str, set[str]] = defaultdict(set)
    for rid, q, n in valid:
        codes[rid.split("|")[1]].add(rid.split("|")[2])
        if n > 0:
            yr, st = rid.split("|")[0], rid.split("|")[1]
            s = math.log(n + 0.5)
            state_vals[(q, st, yr)].append(s)
            nat_vals[(q, yr)].append(s)

    by_office: dict[tuple[str, str, str], list[tuple[str, float, float]]] = defaultdict(list)
    for rid, q, n in valid:
        yr, st, code = rid.split("|")[:3]
        st_list = state_vals[(q, st, yr)]
        nt_list = nat_vals[(q, yr)]
        if len(st_list) >= 10:
            base = statistics.median(st_list)
        elif len(codes[st]) < 10 and len(nt_list) >= 10:
            base = statistics.median(nt_list)
        else:
            continue
        size = math.log(n + 0.5) - base
        by_office[(q, st, code)].append((rid, size, n))

    assert len(got) == sum(len(items) for items in by_office.values())
    assert not [rid for rid, q in got if (q == "q_nat" and "|AL|" in rid) or q == "q_rare"]
    for (q, _, _), items in by_office.items():
        for i, (rid, size, n) in enumerate(items):
            got_size, got_usual, got_above = got[(rid, q)]
            assert math.isclose(got_size, size, rel_tol=0.0, abs_tol=1e-12)
            assert got_above is (n > 0)
            if len(items) < 3:
                assert got_usual is None
            else:
                others = [s for j, (_, s, _) in enumerate(items) if j != i]
                expected_usual = statistics.median(others)
                assert got_usual is not None
                assert math.isclose(got_usual, expected_usual, rel_tol=0.0, abs_tol=1e-12)

    # Confirm negative centered sizes and above_zero=False actually occurred.
    assert any(got[(_row_id(yr, "AL", "01000", "COUNTY 0"), "q_state")][0] < 0 for yr in years)
    assert got[(_row_id(2016, "AK", "02104", "Z 02104"), "q_zero")][2] is False


def test_unmarked_numbers_right_join_excludes_marked_and_keeps_null_usual() -> None:
    """`survey_unmarked_numbers.sql` drops row-marked cells and retains unmarked NULL-usual rows."""
    con = _connect()
    con.execute(
        "CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE);"
        "CREATE TABLE survey_corrections (level VARCHAR, survey_row VARCHAR, wrong_columns VARCHAR);"
        "CREATE TABLE survey_usual_numbers "
        "(eavs_row_id VARCHAR, question VARCHAR, size DOUBLE, usual_size DOUBLE, above_zero BOOLEAN);"
    )
    r1 = _row_id(2020, "AL", "01001", "AUTAUGA")
    r2 = _row_id(2020, "AL", "NA", "NAMELESS", part="2")
    con.executemany(
        "INSERT INTO survey_numbers VALUES (?, ?, ?)",
        [(r1, "regist_tot", 100.0), (r1, "turnout_tot", 60.0), (r2, "regist_tot", 50.0)],
    )
    con.execute(
        "INSERT INTO survey_corrections VALUES ('row', '2020|AL|01001|AUTAUGA', '^turnout_')"
    )
    con.execute("INSERT INTO survey_usual_numbers VALUES (?, 'regist_tot', 1.2, 1.1, true)", [r1])
    got = {
        (row[0], row[1]): row
        for row in con.execute((HERE / "survey_unmarked_numbers.sql").read_text()).fetchall()
    }
    assert set(got) == {(r1, "regist_tot"), (r2, "regist_tot")}
    assert got[(r1, "regist_tot")][5:] == ("01001", 100.0, 1.2, 1.1)
    assert got[(r2, "regist_tot")][5:] == ("NAMELESS", 50.0, None, None)


def test_answered_flags_handle_place_id_all_and_missing_place_code() -> None:
    """`survey_low_parts.sql` and `survey_ruled_out_zeros.sql` match prior INNER-JOIN `EXISTS`."""
    con = _connect()
    con.execute(
        _create_survey_lists_sql()
        + f"CREATE TABLE survey_zero_pairs AS SELECT * FROM read_csv('{HERE / 'survey_zero_pairs.csv'}');"
        "CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE);"
        "CREATE TABLE survey_corrections (level VARCHAR, survey_row VARCHAR, wrong_columns VARCHAR);"
        'CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);'
        "CREATE TABLE survey_place_codes (eavs_row_id VARCHAR, place_id VARCHAR, county_fips_2022 VARCHAR);"
    )
    low_vals = (
        ("regist_tot", 100.0),
        ("regist_actv", 10.0),
        ("regist_inctv", 90.0),
        ("precinct_tot", 0.0),
        ("turnout_ed", 600.0),
    )
    norm_vals = (
        ("regist_tot", 1000.0),
        ("regist_actv", 800.0),
        ("regist_inctv", 200.0),
        ("precinct_tot", 20.0),
        ("turnout_ed", 600.0),
    )
    num_rows, place_rows, corr_rows = [], [], []
    # AL: 01001 answered by place_id, 01003 unanswered, 01005 missing place_code.
    # GA: 13001 answered via 'all', 13003 missing place_code (must remain False!).
    for st, prefix, label, count, targets, missing_idx in (
        ("AL", "01", "OFF", 13, (0, 1, 2), 2),
        ("GA", "13", "GA", 12, (0, 1), 1),
    ):
        for i in range(count):
            code, name = f"{prefix}{i * 2 + 1:03d}", f"{label} {i}"
            for yr in (2016, 2018, 2020, 2022):
                rid = _row_id(yr, st, code, name)
                if not (i == missing_idx and yr == 2022):
                    place_rows.append((rid, code, code))
                vals = low_vals if (i in targets and yr == 2022) else norm_vals
                num_rows.extend((rid, q, v) for q, v in vals)
                if i in targets and yr == 2022:
                    corr_rows.append(("row", f"2022|{st}|{code}|{name}", "^regist_tot$"))
    con.executemany("INSERT INTO survey_numbers VALUES (?, ?, ?)", num_rows)
    con.executemany("INSERT INTO survey_place_codes VALUES (?, ?, ?)", place_rows)
    con.executemany("INSERT INTO survey_corrections VALUES (?, ?, ?)", corr_rows)
    con.execute(
        "INSERT INTO survey_answers VALUES "
        "('low_parts_are_marked.regist_actv', 'AL', '01001', '2022'),"
        "('zeros_are_marked.precinct_tot', 'AL', '01001', '2022'),"
        "('low_parts_are_marked.regist_actv', 'GA', 'all', '2022'),"
        "('zeros_are_marked.precinct_tot', 'GA', 'all', '2022')"
    )
    con.execute(
        f"CREATE TABLE survey_usual_numbers AS {(HERE / 'survey_usual_numbers.sql').read_text()};"
        f"CREATE TABLE survey_unmarked_numbers AS {(HERE / 'survey_unmarked_numbers.sql').read_text()}"
    )
    low_parts = {
        r[0]: r[-1]
        for r in con.execute((HERE / "survey_low_parts.sql").read_text()).fetchall()
        if r[1] == "regist_actv"
    }
    zeros = {
        r[0]: r[-1]
        for r in con.execute((HERE / "survey_ruled_out_zeros.sql").read_text()).fetchall()
        if r[1] == "precinct_tot" and r[4] == "other_answer"
    }
    expected_flags = {
        _row_id(2022, "AL", "01001", "OFF 0"): True,
        _row_id(2022, "AL", "01003", "OFF 1"): False,
        _row_id(2022, "AL", "01005", "OFF 2"): False,
        _row_id(2022, "GA", "13001", "GA 0"): True,
        _row_id(2022, "GA", "13003", "GA 1"): False,
    }
    assert low_parts == expected_flags and zeros == expected_flags


def _create_survey_lists_sql() -> str:
    return (
        "CREATE TABLE survey_lists AS SELECT total, list, question, adds_up, "
        "CAST(first_year AS VARCHAR) AS first_year, CAST(last_year AS VARCHAR) AS last_year "
        f"FROM read_csv('{HERE / 'survey_lists.csv'}', types={{'first_year': 'VARCHAR', 'last_year': 'VARCHAR'}});"
    )


def _docspec_output_spec(name: str, folder: Path) -> dict:
    contract = json.loads((HERE / f"{name}.json").read_text())
    declared = []
    for col in contract["schema"][0]["properties"]:
        for link in col.get("authoritativeDefinitions", []):
            if link.get("type") == "definition":
                shared = json.loads((HERE / link["url"]).read_text())
                col = shared | col
        declared.append(col)
    cols = [
        f'CAST("{c["name"]}" AS {PHYSICAL_TO_SQL[c["physicalType"]]}) AS "{c["name"]}"'
        for c in declared
    ]
    key = sorted(
        (c for c in declared if c.get("primaryKey")),
        key=lambda c: c["primaryKeyPosition"],
    )
    order = [f'"{c["name"]}" AS sort_{i}' for i, c in enumerate(key)]
    return {
        "name": name,
        "path": str((folder / f"{name}.parquet").resolve()),
        "sql": f"SELECT {', '.join(cols + order)} FROM {name}",
        "settings": {
            "profile": "whole",
            "row_group_rows": 65536,
            "order_by": [f"sort_{i}" for i in range(len(order))],
            "columns": [c["name"] for c in declared],
            "dictionary_columns": [],
            "delta_columns": [],
            "key_column": None,
            "created_by": "dad_data",
            "footer_limit": 1 << 20,
        },
    }


def _assert_tables_equal(duck_rows: list[tuple], df_rows: list[tuple], table: str) -> None:
    assert len(df_rows) == len(duck_rows), (
        f"{table}: row count mismatch {len(df_rows)} != {len(duck_rows)}"
    )
    assert len(df_rows) > 0, f"{table}: fixture produced 0 rows (vacuous check)"
    for idx, (got, exp) in enumerate(zip(df_rows, duck_rows, strict=True)):
        assert len(got) == len(exp), f"{table} row {idx}: column count mismatch"
        for col, (g, e) in enumerate(zip(got, exp, strict=True)):
            if isinstance(e, float) and isinstance(g, float):
                assert math.isclose(g, e, rel_tol=1e-9, abs_tol=1e-9), (
                    f"{table} row {idx} col {col}: {g!r} != {e!r}"
                )
            else:
                assert g == e, f"{table} row {idx} col {col}: {g!r} != {e!r}"


def _run_docspec_parity(
    tmp_path: Path,
    docspec: str,
    con: duckdb.DuckDBPyConnection,
    job_id: str,
    base_inputs: tuple[str, ...],
    tables: tuple[str, ...],
) -> tuple[Path, dict[str, list[tuple]]]:
    """Export inputs, execute `docspec job --spec`, and assert DuckDB == DataFusion parity."""
    inputs_dir, out_dir, work_dir = tmp_path / "inputs", tmp_path / "out", tmp_path / "work"
    for folder in (inputs_dir, out_dir, work_dir):
        folder.mkdir()
    input_specs = []
    for name in base_inputs:
        path = inputs_dir / f"{name}.parquet"
        con.execute(f"COPY {name} TO '{path}' (FORMAT parquet)")
        input_specs.append({"kind": "parquet", "name": name, "path": str(path.resolve())})
    for table in tables:
        con.execute(f"CREATE TABLE {table} AS {(HERE / f'{table}.sql').read_text()}")
    spec_path = tmp_path / "job.json"
    spec_path.write_text(
        json.dumps(
            {
                "id": job_id,
                "scratch": str(work_dir.resolve()),
                "functions": [{"path": str(ROOT / "functions")}],
                "inputs": input_specs,
                "steps": [
                    {"name": t, "sql": (HERE / f"{t}.sql").read_text(), "materialize": True}
                    for t in tables
                ],
                "outputs": [_docspec_output_spec(t, out_dir) for t in tables],
            }
        )
    )
    proc = subprocess.run(
        [docspec, "--limits", str(ROOT / "limits.json"), "job", "--spec", str(spec_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"docspec failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    results: dict[str, list[tuple]] = {}
    for table in tables:
        props = json.loads((HERE / f"{table}.json").read_text())["schema"][0]["properties"]
        keys = [
            f'"{c["name"]}"'
            for c in sorted(
                (p for p in props if p.get("primaryKey")), key=lambda p: p["primaryKeyPosition"]
            )
        ]
        order = f"ORDER BY {', '.join(keys)}"
        duck_rows = con.execute(f"SELECT * FROM {table} {order}").fetchall()
        df_con = duckdb.connect()
        df_con.register("df_out", pq.read_table(out_dir / f"{table}.parquet"))
        df_rows = df_con.execute(f"SELECT * FROM df_out {order}").fetchall()
        _assert_tables_equal(duck_rows, df_rows, table)
        results[table] = df_rows
    return out_dir, results


def test_docspec_datafusion_runs_all_five_tables_with_duckdb_parity(tmp_path: Path) -> None:
    """Real DataFusion execution via `docspec job --spec` matches DuckDB on all 5 SQL files."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")

    con = _connect()
    con.execute(
        _create_survey_lists_sql()
        + f"CREATE TABLE survey_zero_pairs AS SELECT * FROM read_csv('{HERE / 'survey_zero_pairs.csv'}');"
        "CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE);"
        "CREATE TABLE survey_corrections (level VARCHAR, survey_row VARCHAR, wrong_columns VARCHAR);"
        'CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);'
        "CREATE TABLE survey_place_codes (eavs_row_id VARCHAR, place_id VARCHAR, county_fips_2022 VARCHAR);"
    )
    years = [2016, 2018, 2020, 2022]
    questions = {
        "regist_tot": 1000.0,
        "regist_actv": 800.0,
        "regist_inctv": 200.0,
        "turnout_tot": 600.0,
        "turnout_ed": 500.0,
        "precinct_tot": 20.0,
    }
    for i in range(12):
        code = f"01{i + 1:03d}"
        name = f"OFFICE {i:02d}"
        for yr in years:
            rid = _row_id(yr, "AL", code, name)
            if not (i == 3 and yr == 2022):
                con.execute("INSERT INTO survey_place_codes VALUES (?, ?, ?)", [rid, code, code])
            for q, base in questions.items():
                val = base * (1.0 + i * 0.2) * (1.0 + (yr - 2016) * 0.01)
                # Plant a 2022 trade between offices 0 and 1 so survey_traded_rows is non-empty.
                if (yr == 2022 and i == 0) or (yr != 2022 and i == 1):
                    val = base * 10.0
                elif (yr == 2022 and i == 1) or (yr != 2022 and i == 0):
                    val = base * 1.0
                # Plant low_parts + ruled_out_zero in 2022 on offices 2 (place_id), 3 (no place_code), 4 (no answer).
                if yr == 2022 and i in (2, 3, 4):
                    val = {
                        "regist_tot": 100.0,
                        "regist_actv": 10.0,
                        "regist_inctv": 90.0,
                        "precinct_tot": 0.0,
                    }.get(q, val)
                con.execute("INSERT INTO survey_numbers VALUES (?, ?, ?)", [rid, q, val])
    for i in (2, 3, 4):
        con.execute(
            "INSERT INTO survey_corrections VALUES ('row', ?, '^regist_tot$')",
            [f"2022|AL|01{i + 1:03d}|OFFICE {i:02d}"],
        )
    con.execute(
        "INSERT INTO survey_answers VALUES "
        "('low_parts_are_marked.regist_actv', 'AL', '01003', '2022'),"
        "('zeros_are_marked.precinct_tot', 'AL', '01003', '2022'),"
        "('offices_have_not_traded', 'AL', '01001', '2022'),"
        "('low_parts_are_marked.regist_actv', 'VA', 'all', '2022'),"
        "('zeros_are_marked.precinct_tot', 'VA', 'all', '2022')"
    )

    # VA: namesake mail swap (RICHMOND), staggered-notice-suppressed namesake notices swap (FAIRFAX),
    # and 'all' answers with present (51011) vs missing (51013) survey_place_codes.
    va_questions = {
        "regist_tot": 1000.0,
        "regist_actv": 800.0,
        "regist_inctv": 200.0,
        "turnout_ed": 500.0,
        "precinct_tot": 20.0,
        "mail_trans_tot": 300.0,
        "mail_ret": 250.0,
        "mail_count": 200.0,
        "confnotc_tot": 100.0,
        "confnotc_mailed": 80.0,
        "confrsn_moved": 60.0,
    }
    va_offices = [(f"51{i * 2 + 11:03d}", f"ALPHA {i:02d}", 1.0 + i * 0.1) for i in range(10)]
    va_offices.extend(
        [
            ("51001", "RICHMOND COUNTY", 1.0),
            ("51510", "RICHMOND CITY", 10.0),
            ("51059", "FAIRFAX COUNTY", 1.0),
            ("51600", "FAIRFAX CITY", 10.0),
        ]
    )
    for code, name, scale in va_offices:
        for yr in years:
            rid = _row_id(yr, "VA", code, name)
            if not (code == "51013" and yr == 2022):
                con.execute("INSERT INTO survey_place_codes VALUES (?, ?, ?)", [rid, code, code])
            for q, base in va_questions.items():
                val = base * scale * (1.0 + (yr - 2016) * 0.01)
                # Make VA 2022 a staggered-notice state (>10% jump >5x on >=5 offices):
                # 2 up 10x and 2 down 10x keep the state median unchanged for FAIRFAX.
                if q == "confnotc_tot" and code in ("51015", "51017"):
                    val = base * scale * (10.0 if yr == 2022 else 1.0)
                elif q == "confnotc_tot" and code in ("51019", "51021"):
                    val = base * scale * (0.1 if yr == 2022 else 1.0)
                # RICHMOND: 3-question `mail` namesake swap in 2022 (not suppressed).
                if yr == 2022 and q in ("mail_trans_tot", "mail_ret", "mail_count"):
                    if code == "51001":
                        val = base * 10.0
                    elif code == "51510":
                        val = base * 1.0
                # FAIRFAX: 3-question `notices` namesake swap in 2022 (suppressed by staggered-notice guard).
                if yr == 2022 and q in ("confnotc_tot", "confnotc_mailed", "confrsn_moved"):
                    if code == "51059":
                        val = base * 10.0
                    elif code == "51600":
                        val = base * 1.0
                # VA 'all' answer targets: 51011 (has place_code -> True), 51013 (missing -> False).
                if yr == 2022 and code in ("51011", "51013"):
                    val = {
                        "regist_tot": 100.0,
                        "regist_actv": 10.0,
                        "regist_inctv": 90.0,
                        "precinct_tot": 0.0,
                    }.get(q, val)
                con.execute("INSERT INTO survey_numbers VALUES (?, ?, ?)", [rid, q, val])
    for code, name in (("51011", "ALPHA 00"), ("51013", "ALPHA 01")):
        con.execute(
            "INSERT INTO survey_corrections VALUES ('row', ?, '^regist_tot$')",
            [f"2022|VA|{code}|{name}"],
        )

    # AK: surveys in {1, 2, 3}, number=0.0 (above_zero=False), and part='2' (NULL usual_size in unmarked).
    for code, yr_list, vals in (
        ("02001", [2022], [50.0]),
        ("02002", [2020, 2022], [0.0, 80.0]),
        ("02003", [2018, 2020, 2022], [10.0, 40.0, 90.0]),
    ):
        for yr, val in zip(yr_list, vals, strict=True):
            rid = _row_id(yr, "AK", code, f"AK {code}")
            con.execute("INSERT INTO survey_place_codes VALUES (?, ?, ?)", [rid, code, code])
            con.execute("INSERT INTO survey_numbers VALUES (?, 'regist_tot', ?)", [rid, val])
    con.execute(
        "INSERT INTO survey_numbers VALUES (?, 'regist_tot', 77.0)",
        [_row_id(2022, "AK", "02003", "AK 02003", part="2")],
    )

    out_dir, _ = _run_docspec_parity(
        tmp_path,
        docspec,
        con,
        "survey_oom_parity",
        (
            "survey_lists",
            "survey_zero_pairs",
            "survey_numbers",
            "survey_corrections",
            "survey_answers",
            "survey_place_codes",
        ),
        MODIFIED_TABLES,
    )

    # Verify rewritten DataFusion branches actually fired (non-vacuous branch coverage).
    df_read = duckdb.connect()
    traded_df = df_read.execute(
        f"SELECT section, by_one_question, answered, pair_kind, eavs_row_id, other_row_id "
        f"FROM read_parquet('{out_dir / 'survey_traded_rows.parquet'}')"
    ).fetchall()
    assert any(r[3] == "namesake" and r[0] == "mail" for r in traded_df)
    assert {r[1] for r in traded_df} == {True, False}
    assert any(r[2] is True for r in traded_df)
    # Confirm the staggered-notice guard actually suppressed a qualifying namesake notices row.
    traded_sql = (HERE / "survey_traded_rows.sql").read_text()
    unguarded_rows = con.execute(
        traded_sql[: traded_sql.index("WHERE NOT (found.pair_kind")]
    ).fetchall()
    assert any(
        "51059" in r[0] and "51600" in r[1] and r[2] == "notices" and r[8] == "namesake"
        for r in unguarded_rows
    )
    assert not any("51059" in r[4] and "51600" in r[5] and r[0] == "notices" for r in traded_df)

    usual_df = df_read.execute(
        f"SELECT count(*) FILTER (WHERE NOT above_zero), count(*) FILTER (WHERE usual_size IS NULL) "
        f"FROM read_parquet('{out_dir / 'survey_usual_numbers.parquet'}')"
    ).fetchone()
    assert usual_df[0] > 0 and usual_df[1] > 0

    unmarked_part2 = df_read.execute(
        f"SELECT usual_size FROM read_parquet('{out_dir / 'survey_unmarked_numbers.parquet'}') "
        f"WHERE eavs_row_id = '{_row_id(2022, 'AK', '02003', 'AK 02003', part='2')}'"
    ).fetchall()
    assert unmarked_part2 == [(None,)]

    for table, q_name in (
        ("survey_low_parts", "regist_actv"),
        ("survey_ruled_out_zeros", "precinct_tot"),
    ):
        va_flags = dict(
            df_read.execute(
                f"SELECT eavs_row_id, answered FROM read_parquet('{out_dir / f'{table}.parquet'}') "
                f"WHERE \"State_Abbr\" = 'VA' AND question = '{q_name}'"
            ).fetchall()
        )
        assert va_flags == {
            _row_id(2022, "VA", "51011", "ALPHA 00"): True,
            _row_id(2022, "VA", "51013", "ALPHA 01"): False,
        }


def _strip_sql_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", sql).lower()


def _extract_exists_blocks(sql: str) -> list[str]:
    blocks = []
    for match in re.finditer(r"\bexists\s*\(", sql):
        depth = 1
        idx = match.end()
        while idx < len(sql) and depth > 0:
            if sql[idx] == "(":
                depth += 1
            elif sql[idx] == ")":
                depth -= 1
            idx += 1
        assert depth == 0, "unbalanced parentheses in EXISTS block"
        blocks.append(sql[match.end() : idx - 1])
    return blocks


def test_modified_survey_sql_avoids_oom_and_exists_join_patterns() -> None:
    """Structural guards prevent regressions back to DataFusion OOM or correlated-JOIN EXISTS."""
    traded = _strip_sql_comments((HERE / "survey_traded_rows.sql").read_text())
    assert "median(" not in traded
    assert "row_number() over (order by eavs_row_id)" not in traded

    usual = _strip_sql_comments((HERE / "survey_usual_numbers.sql").read_text())
    assert "array_agg(" not in usual
    assert "left join" not in usual

    unmarked = _strip_sql_comments((HERE / "survey_unmarked_numbers.sql").read_text())
    assert "left join" not in unmarked

    # Negative control: balanced-paren scanner catches JOIN past nested subqueries/whitespace.
    join_place_codes = re.compile(r"\bjoin\s+survey_place_codes\b")
    for planted in (
        (
            "exists (select 1 from (select * from survey_answers) a "
            "join survey_place_codes code on true)"
        ),
        (
            "exists (select 1 from (select * from survey_answers) a "
            "join\n  survey_place_codes code on true)"
        ),
    ):
        assert any(join_place_codes.search(block) for block in _extract_exists_blocks(planted))

    for path in sorted(HERE.glob("survey_*.sql")):
        sql = _strip_sql_comments(path.read_text())
        exists_blocks = _extract_exists_blocks(sql)
        if path.name in (
            "survey_low_parts.sql",
            "survey_ruled_out_zeros.sql",
            "survey_odd_states.sql",
        ):
            assert exists_blocks, f"{path.name} should retain its EXISTS check"
        for block in exists_blocks:
            assert not join_place_codes.search(block), path.name

    odd_states = _strip_sql_comments((HERE / "survey_odd_states.sql").read_text())
    assert "median(" not in odd_states
    assert "wide as (" not in odd_states
    assert "left join numbers" not in odd_states
    assert "left join active_parts" not in odd_states
    assert "left join list_part_agg" not in odd_states


def _extract_sql_cte_block(sql: str, start_cte: str, end_cte: str) -> str:
    match = re.search(
        rf"({re.escape(start_cte)} AS \(.*?^{re.escape(end_cte)} AS \(.*?^\))",
        sql,
        re.MULTILINE | re.DOTALL,
    )
    assert match, f"{start_cte}..{end_cte} CTEs missing from survey_odd_states.sql"
    return match.group(1)


def _add_prov_rej_cycle(add, yr: int, st: str, z_count: int) -> None:
    """Populate 10 offices with 2 active parts (5 offices >= 1 each) and `z_count` explicit zeros."""
    for i in range(10):
        add(yr, st, i, "prov_rej_tot", 10.0)
        if i < 5:
            add(yr, st, i, "prov_rej_notreginstate", 10.0)
            if i < min(z_count, 5):
                add(yr, st, i, "prov_rej_wrongjuris", 0.0)
        else:
            add(yr, st, i, "prov_rej_wrongjuris", 10.0)
            if i - 5 < max(z_count - 5, 0):
                add(yr, st, i, "prov_rej_notreginstate", 0.0)


def _add_prov_rej_2022(add, st: str, oth_end: int) -> None:
    """Populate 2022 with 3 part1-only, 3 part2-only, `_oth1`-only up to `oth_end`, rest blank."""
    for i in range(10):
        add(2022, st, i, "prov_rej_tot", 10.0)
        if i < 3:
            add(2022, st, i, "prov_rej_notreginstate", 10.0)
        elif i < 6:
            add(2022, st, i, "prov_rej_wrongjuris", 10.0)
        elif i < oth_end:
            add(2022, st, i, "prov_rej_oth1", 10.0)


def test_odd_states_in_thousands_even_boundary_and_steady_guard() -> None:
    """`big_series`..`big_steady` matches exact median, even-`cnt` boundary, ties, and steady guard."""
    cte = _extract_sql_cte_block(
        (HERE / "survey_odd_states.sql").read_text(), "big_series", "big_steady"
    )
    cases = {
        "even_pass": [100.0, 1999.0, 2001.0, 5000.0],  # med=2000.0
        "even_reject": [100.0, 1998.0, 2001.0, 5000.0],  # med=1999.5
        "dup_ties_pass": [500.0, 2000.0, 2000.0, 3000.0],  # med=2000.0
        "dup_ties_reject": [500.0, 1999.0, 2000.0, 3000.0],  # med=1999.5
        "steady_pass": [99.0, 2000.0, 2000.0, 2000.0],  # low_cnt=1
        "steady_reject": [99.0, 99.0, 2000.0, 2000.0],  # low_cnt=2
        "low_boundary": [100.0, 100.0, 2000.0, 2000.0],  # med=1050.0
        "low_boundary_exact": [100.0, 100.0, 2000.0, 2000.0, 2000.0],  # 20*100==2000 -> low_cnt=0
    }
    con = _connect()
    con.execute(
        'CREATE TABLE numbers (eavs_row_id VARCHAR, question VARCHAR, section VARCHAR, "Year" BIGINT, '
        '"State_Abbr" VARCHAR, office_code VARCHAR, number DOUBLE)'
    )
    con.executemany(
        "INSERT INTO numbers VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (_row_id(2014 + 2 * idx, "AL", code, code), code, "qk", 2014 + 2 * idx, "AL", code, v)
            for code, vals in cases.items()
            for idx, v in enumerate(vals)
        ],
    )
    got = {
        q: (med, low)
        for q, med, low in con.execute(
            f"WITH {cte} SELECT DISTINCT question, med, low_cnt FROM big_steady WHERE low_cnt <= 1"
        ).fetchall()
    }
    expected = {
        code: (med, low)
        for code, vals in cases.items()
        if (med := statistics.median(vals)) >= 2000
        and len(vals) >= 4
        and (low := sum(1 for v in vals if 20 * v < med)) <= 1
    }
    assert (
        set(got)
        == set(expected)
        == {"even_pass", "dup_ties_pass", "steady_pass", "low_boundary_exact"}
    )
    for code, (exp_med, exp_low) in expected.items():
        assert (
            math.isclose(got[code][0], exp_med, rel_tol=0.0, abs_tol=1e-12)
            and got[code][1] == exp_low
        )


def test_odd_states_list_zeros_active_filled_zero_and_leave_one_out() -> None:
    """`list_defs`..`list_zeros_loo` handles `_oth1`-only, zero-part rows, <3 strays, and LOO medians."""
    cte = _extract_sql_cte_block(
        (HERE / "survey_odd_states.sql").read_text(), "list_defs", "list_zeros_loo"
    )
    con = _connect()
    con.execute(
        "CREATE TABLE survey_lists (total VARCHAR, list VARCHAR, question VARCHAR, adds_up BOOLEAN, first_year VARCHAR, last_year VARCHAR);"
        'CREATE TABLE numbers (eavs_row_id VARCHAR, question VARCHAR, section VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, office_code VARCHAR, number DOUBLE);'
    )
    con.executemany(
        "INSERT INTO survey_lists VALUES ('prov_rej_tot', 'reason', ?, true, '', '')",
        [
            (q,)
            for q in (
                "prov_rej_notreginstate",
                "prov_rej_wrongjuris",
                "prov_rej_id",
                "prov_rej_oth1",
            )
        ],
    )
    rows: list[tuple[str, str, str, int, str, str, float]] = []

    def add(yr: int, st: str, idx: int, q: str, val: float) -> None:
        code = f"{idx:03d}"
        rows.append((_row_id(yr, st, code, f"O{idx}"), q, "prov", yr, st, code, val))

    # A4 (n_years=4, 2 `_oth1`-only + 2 zero-part-row offices) and A5 (n_years=5, 4 `_oth1`-only).
    for yr, z_count in ((2016, 4), (2018, 8), (2020, 10)):
        _add_prov_rej_cycle(add, yr, "A4", z_count)
        add(yr, "A4", 0, "prov_rej_id", 1.0)
        add(yr, "A4", 1, "prov_rej_id", 1.0)  # Stray (<3 offices) must NOT activate prov_rej_id.
    _add_prov_rej_2022(add, "A4", 8)
    for yr, z_count in ((2014, 3), (2016, 5), (2018, 8), (2020, 10)):
        _add_prov_rej_cycle(add, yr, "A5", z_count)
    _add_prov_rej_2022(add, "A5", 10)
    con.executemany("INSERT INTO numbers VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    active_a4 = con.execute(
        f"WITH {cte} SELECT DISTINCT question FROM active_parts WHERE \"State_Abbr\" = 'A4' ORDER BY question"
    ).fetchall()
    assert [r[0] for r in active_a4] == ["prov_rej_notreginstate", "prov_rej_wrongjuris"]
    got = {
        (st, yr): rest
        for st, yr, *rest in con.execute(
            f'WITH {cte} SELECT "State_Abbr", "Year", offices, zeros, cells, zero_rate, forced_zero_offices, other_med FROM list_zeros_loo'
        ).fetchall()
    }
    for st, by_yr in (
        ("A4", {2016: 0.20, 2018: 0.40, 2020: 0.50, 2022: 0.0}),
        ("A5", {2014: 0.15, 2016: 0.25, 2018: 0.40, 2020: 0.50, 2022: 0.0}),
    ):
        for yr, rate in by_yr.items():
            offices, zeros, cells, zero_rate, forced, other_med = got[(st, yr)]
            exp_med = statistics.median(v for y, v in by_yr.items() if y != yr)
            assert (offices, cells, zeros) == (10, 20, round(rate * 20))
            assert math.isclose(zero_rate, rate, rel_tol=0.0, abs_tol=1e-12)
            assert math.isclose(other_med, exp_med, rel_tol=0.0, abs_tol=1e-12)
            if (st, yr) in {("A4", 2022), ("A5", 2022)}:
                assert forced == (8 if st == "A4" else 10)


def test_docspec_datafusion_survey_odd_states_matches_duckdb(tmp_path: Path) -> None:
    """Real DataFusion execution of `survey_odd_states.sql` matches DuckDB across all 13 readings."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")
    con = _connect()
    con.execute(
        _create_survey_lists_sql()
        + f"CREATE TABLE survey_limits AS SELECT * FROM read_csv('{HERE / 'survey_limits.csv'}');"
        'CREATE TABLE survey_unmarked_numbers (eavs_row_id VARCHAR, question VARCHAR, section VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, office_code VARCHAR, number DOUBLE, size DOUBLE, usual_size DOUBLE);'
        'CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);'
    )
    rows: list[tuple[str, str, str, int, str, str, float, None, None]] = []

    def add(yr: int, st: str, code: str, q: str, val: float, sec: str | None = None) -> None:
        rows.append(
            (
                _row_id(yr, st, code, f"{st}{code}"),
                q,
                sec or q.split("_", 1)[0],
                yr,
                st,
                code,
                val,
                None,
                None,
            )
        )

    # 1a. zeros_left_out ('all', exact 0.50*100=50) & 1b. per-list with `_oth1`-only offices.
    for yr, zeros in ((2016, 50), (2018, 50), (2020, 50), (2022, 0)):
        for i in range(100):
            add(yr, "Z1", "01", f"qz_{i:03d}", 0.0 if i < zeros else 7.0, "qz")

    def add_idx(yr: int, st: str, i: int, q: str, v: float) -> None:
        add(yr, st, f"{i:02d}", q, v)

    for yr in (2014, 2016, 2018, 2020):
        _add_prov_rej_cycle(add_idx, yr, "Z2", 10)
    _add_prov_rej_2022(add_idx, "Z2", 10)

    # 2a/2b. double-count (mail+ways), 3. sent_without_unreturned, 9. sources_far, 10. limits (added+fwab), 11. total_without_inactive, 13. poll_workers.
    specs = {
        "M1": (
            5,
            "mail_trans_tot=100 mail_ret=40 mail_undel=5 mail_spoil=5 mail_unret=10 mail_oth1=10 trans_tot=30",
        ),
        "T1": (5, "turnout_ed=50 turnout_mail=20 turnout_oth=10 turnout_uocava=15 turnout_tot=80"),
        "S1": (5, "mail_trans_tot=50 mail_ret=50 mail_unret=10"),
        "SF": (8, "reg_valid=500 regnew_mail=800"),
        "L1": (5, "mail_ret=100 mail_count=100 mail_rej_tot=200"),
        "L2": (
            5,
            "retrn_tot=100 fwab_rec_tot=50 fwab_count_tot=20 turnout_uocava=400 count_tot=380",
        ),
        "TI": (5, "regist_tot=1000 regist_actv=1000 regist_inctv=50"),
        "PW": (15, "precinct_tot=4 pworker_tot=20"),
    }
    for st, (cnt, kv) in specs.items():
        for i in range(cnt):
            for tok in kv.split():
                q, v = tok.split("=")
                add(2022, st, f"{i:02d}", q, float(v))
    # 4. rejected_include_others (mail_trans_tot omitted/NULL for SQL 3VL IN).
    for i in range(6):
        for tok in f"mail_ret=100 mail_count=80 mail_undel=10 mail_spoil=5 mail_rej_tot={35 if i < 5 else 99}".split():
            q, v = tok.split("=")
            add(2022, "R1", f"{i:02d}", q, float(v))
    # 5. overseas_voters_of_another_year, 6. filed_again, 7. in_thousands (even-cnt [6, 1999, 2001, 5000]).
    for i in range(8):
        add(2020, "O1", f"{i:02d}", "count_tot", float(50 + i))
        add(2022, "O1", f"{i:02d}", "turnout_uocava", float(50 + i))
    for i in range(3):
        for qi, q in enumerate(("reg_a", "reg_b", "reg_c", "reg_d")):
            for yr in (2020, 2022):
                add(yr, "F1", f"{i:02d}", q, float(100 + i * 10 + qi), "reg")
    for i in range(5):
        vals = (1999.0, 2001.0, 5000.0, 6.0) if i == 0 else (2000.0, 2000.0, 2000.0, 6.0)
        for yr, v in zip((2016, 2018, 2020, 2022), vals, strict=True):
            add(yr, "K1", f"{i:02d}", "q_k", v, "qk")
    # 8. same_as_another_question (rare pair fires in P0; common pair suppressed in C0..C9).
    for st_i in range(10):
        rem = 100 if st_i == 0 else 200
        for i in range(8):
            c = f"{i:02d}"
            add(2022, f"P{st_i}", c, "reg_tot", float(100 + i), "reg")
            add(2022, f"P{st_i}", c, "remov_tot", float(rem + i), "remov")
            add(2022, f"C{st_i}", c, "pworker_under18", float(100 + i), "pworker")
            add(2022, f"C{st_i}", c, "reg_valid", float(100 + i), "reg")
    # 12. country_far_from_other_years (exact integer 0.005*10000=50).
    for yr, v in ((2014, 50.0), (2016, 50.0), (2018, 50.0), (2020, 50.0), (2022, 2000.0)):
        add(yr, "CN", "01", "regist_tot", 10000.0)
        add(yr, "CN", "01", "q_nat", v, "qnat")

    con.executemany("INSERT INTO survey_unmarked_numbers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.execute(
        "INSERT INTO survey_answers VALUES "
        "('fits_its_year.zeros_left_out.all', 'Z1', 'all', '2022'),"
        "('fits_its_year.poll_workers_worked_out.pworker_tot', 'PW', 'all', '2022')"
    )
    _, out = _run_docspec_parity(
        tmp_path,
        docspec,
        con,
        "survey_odd_states_parity",
        ("survey_lists", "survey_limits", "survey_unmarked_numbers", "survey_answers"),
        ("survey_odd_states",),
    )
    df_rows = out["survey_odd_states"]
    assert {r[0] for r in df_rows} == {
        "zeros_left_out",
        "state_exact_double_count",
        "sent_without_unreturned",
        "rejected_include_others",
        "overseas_voters_of_another_year",
        "filed_again",
        "in_thousands",
        "same_as_another_question",
        "sources_far_from_total",
        "above_its_limit",
        "total_without_inactive",
        "country_far_from_other_years",
        "poll_workers_worked_out",
    }
    assert {r[1] for r in df_rows if r[0] == "zeros_left_out"} == {"all", "prov_rej_tot_reason"}
    assert {r[1] for r in df_rows if r[0] == "state_exact_double_count"} == {
        "mail_trans_tot_minus_parts_eq_trans_tot",
        "ways_minus_turnout_eq_turnout_uocava",
    }
    assert not any(
        r[0] == "same_as_another_question" and "pworker_under18" in r[1] for r in df_rows
    )
    assert {r[-1] for r in df_rows} == {True, False}
    limit_rows = {(r[1], r[2]): (r[4], r[5]) for r in df_rows if r[0] == "above_its_limit"}
    assert limit_rows[("mail_rej_tot_and_mail_ret", "L1")] == (1500, 500)
    assert limit_rows[("turnout_uocava_and_retrn_tot", "L2")] == (2000, 750)
    assert limit_rows[("count_tot_and_retrn_tot", "L2")] == (1900, 600)
