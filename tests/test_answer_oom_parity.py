"""DataFusion 56.0.0 4.0 GiB OOM, materialization, and parity tests for wide-unnest answer tables."""

import json
from pathlib import Path
import re
import subprocess
import time

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_survey_oom_parity import _assert_tables_equal, _find_docspec

import answers

I64, F64, STR, BOOL = pa.int64(), pa.float64(), pa.string(), pa.bool_()
LIMITS_8G = answers.HERE / "limits.json"
LIMITS_4G = {
    "compute_threads": 1,
    "memory_bytes": 4_294_967_296,
    "scratch_bytes": 4_294_967_296,
    "batch_rows": 8192,
    "max_batch_bytes": 67_108_864,
    "max_metadata_bytes": 33_554_432,
}
RULE_TYPES = {"year": I64, "number": F64, "flag": BOOL, "yes_no": BOOL}
DUCK_FUNCTIONS = (
    "code",
    "election_day",
    "election_kind",
    "mail_defect",
    "proportion",
    "reported",
    "share",
    "steady",
    "total_of",
    "town_name",
    "unless",
    "with_commas",
)


def _source_table(name: str, rows: list[dict]) -> pa.Table:
    """Build a PyArrow table covering every declared column of `answers.SOURCES[name]`."""
    cols = answers.SOURCES[name]["columns"]
    assert all(row.keys() <= cols.keys() for row in rows), f"unknown column for {name}"
    fields = []
    for col, spec in cols.items():
        rule = spec if isinstance(spec, str) else spec["rule"]
        fields.append((col, RULE_TYPES.get(rule, STR)))
    full_rows = [{col: row.get(col) for col, _ in fields} for row in rows]
    return pa.Table.from_pylist(full_rows, schema=pa.schema(fields))


def _translate_named_structs(sql: str) -> str:
    """Translate DataFusion `named_struct('k', v, ...)` calls (with nested parens) to DuckDB structs."""
    out: list[str] = []
    pos = 0
    for match in re.finditer(r"\bnamed_struct\s*\(", sql, re.IGNORECASE):
        if match.start() < pos:
            continue
        out.append(sql[pos : match.start()])
        i, depth, quoted, arg_start = match.end(), 1, False, match.end()
        args: list[str] = []
        while i < len(sql) and depth:
            ch = sql[i]
            if ch == "'":
                quoted = not quoted
            elif not quoted:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        args.append(sql[arg_start:i].strip())
                elif ch == "," and depth == 1:
                    args.append(sql[arg_start:i].strip())
                    arg_start = i + 1
            i += 1
        assert depth == 0 and len(args) % 2 == 0, f"malformed named_struct near {match.start()}"
        pairs = [f"{args[j]}: {args[j + 1]}" for j in range(0, len(args), 2)]
        out.append("{" + ", ".join(pairs) + "}")
        pos = i
    out.append(sql[pos:])
    return "".join(out)


def _df_to_duck_sql(sql: str) -> str:
    """Translate DataFusion SQL emitted by `answers.job()` into equivalent DuckDB SQL."""
    translated = _translate_named_structs(sql)
    translated = re.sub(r"(\w+_value\(\w+)\) IGNORE NULLS", r"\1 IGNORE NULLS)", translated)
    translated = re.sub(
        r"\bfirst_value\(([^()]+)\)(?!\s*OVER\b)", r"first(\1)", translated, flags=re.IGNORECASE
    )
    translated = re.sub(r"\bcolumn([1-9])\b", lambda m: f"col{int(m[1]) - 1}", translated)
    return (
        translated.replace("make_array(", "list_value(")
        .replace("array_sort(", "list_sort(")
        .replace("array_has_any(", "list_has_any(")
        .replace("array_has(", "list_contains(")
        .replace("string_to_array(", "string_split(")
        .replace("regexp_like(", "regexp_matches(")
        .replace("LEFT ANTI JOIN", "ANTI JOIN")
        .replace("* EXCEPT", "* EXCLUDE")
        .replace(" EXCEPT (", " EXCLUDE (")
    )


def _duck_oracle(planned: dict, target: str) -> tuple[list[str], list[tuple]]:
    """Execute an `answers.job()` plan in DuckDB using the exact same Parquet inputs and SQL."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("SET integer_division = true")
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    con.create_function(
        "initcap",
        lambda s: re.sub(
            r"[A-Za-z0-9]+", lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), s
        ),
        ["VARCHAR"],
        "VARCHAR",
    )
    for fn_name in DUCK_FUNCTIONS:
        fn = json.loads((answers.ROOT / "functions" / fn_name / "function.json").read_text())
        arg_list = ", ".join(arg["name"] for arg in fn["arguments"])
        expr = fn["expression"].replace("regexp_like(", "regexp_matches(")
        con.execute(f"CREATE MACRO {fn_name}({arg_list}) AS {expr}")

    for inp in planned["inputs"]:
        con.register(inp["name"], pq.read_table(inp["path"]))
    for step in planned["steps"]:
        assert "sql" in step, f"unexpected non-SQL step {step['name']!r}"
        con.execute(f'CREATE TABLE "{step["name"]}" AS {_df_to_duck_sql(step["sql"])}')

    out_spec = next(o for o in planned["outputs"] if o["name"] == target)
    cols = out_spec["settings"]["columns"]
    order_by = out_spec["settings"]["order_by"]
    select_cols = ", ".join(f'"{c}"' for c in cols)
    order_clause = f" ORDER BY {', '.join(order_by)}" if order_by else ""
    rows = con.execute(
        f"SELECT {select_cols} FROM ({_df_to_duck_sql(out_spec['sql'])}) _out{order_clause}"
    ).fetchall()
    return cols, rows


def _run_answers_docspec_parity(
    tmp_path: Path,
    docspec: str,
    target: str,
    sources: dict[str, pa.Table],
    limits_path: Path,
    *,
    tag: str,
) -> tuple[float, dict, list[dict]]:
    """Build `target` via `answers.job()` + `docspec job --spec` and assert DuckDB parity."""
    run_dir = tmp_path / tag
    inputs_dir, out_dir, work_dir = run_dir / "inputs", run_dir / "out", run_dir / "work"
    for folder in (inputs_dir, out_dir, work_dir):
        folder.mkdir(parents=True)

    written: dict[str, list[Path]] = {}
    for name, table in sources.items():
        path = inputs_dir / f"{name}.parquet"
        pq.write_table(table, path)
        written[name] = [path]

    planned = answers.job(
        inputs_dir,
        out_dir,
        work_dir,
        [target],
        files=lambda name, _data: written.get(name, []),
        allow_missing=True,
    )
    spec_path = work_dir / "job.json"
    spec_path.write_text(json.dumps(planned, indent=1))

    t0 = time.perf_counter()
    proc = subprocess.run(
        [docspec, "--limits", str(limits_path), "job", "--spec", str(spec_path)],
        cwd=answers.ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    elapsed = time.perf_counter() - t0
    assert proc.returncode == 0, (
        f"docspec failed for {target} ({tag}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )

    cols, duck_rows = _duck_oracle(planned, target)
    df_table = pq.read_table(out_dir / f"{target}.parquet")
    assert df_table.column_names == cols
    out_spec = next(o for o in planned["outputs"] if o["name"] == target)
    declared = answers.contract_columns(target)
    pk_cols = [
        f'"{c["name"]}"'
        for c in sorted(
            (c for c in declared if c.get("primaryKey")),
            key=lambda c: c["primaryKeyPosition"],
        )
    ]
    assert len(pk_cols) == len(out_spec["settings"]["order_by"])
    df_con = duckdb.connect(config={"threads": 1})
    df_con.register("df_out", df_table)
    select_cols = ", ".join(f'"{c}"' for c in cols)
    df_rows = df_con.execute(
        f"SELECT {select_cols} FROM df_out ORDER BY {', '.join(pk_cols)}"
    ).fetchall()
    _assert_tables_equal(duck_rows, df_rows, f"{target}[{tag}]")
    return elapsed, planned, [dict(zip(cols, row, strict=True)) for row in df_rows]


def _survey_unusual_numbers_fixture() -> dict[str, pa.Table]:
    """Synthetic multi-cycle EAVS panel exercising every wide-unnest branch of survey_unusual_numbers."""
    ts_rows: list[dict] = []
    det_rows: list[dict] = []
    bridge_rows: list[dict] = []

    years = [2008, 2010, 2012, 2014, 2016, 2018, 2020]
    for o in range(1, 13):
        fips = f"99{o:03d}"
        geo = f"99{o:03d}"
        for idx, yr in enumerate(years):
            rid = f"syn-{o}-{yr}"
            # Smooth baseline registration list that balances across consecutive cycles:
            # regist_tot[t] = regist_tot[t-1] + reg_valid[t] - remov_tot[t] (net +200 per cycle).
            regist_tot = 10_000.0 + o * 100.0 + idx * 200.0
            reg_valid = 1_200.0 + o * 10.0
            remov_tot = 1_000.0 + o * 10.0
            regnew_dmv = 600.0
            turnout_tot = 4_000.0 + o * 20.0
            mail_ret = 600.0 + o
            mail_count = 550.0 + o
            prov_tot = 100.0 + o
            turnout_prov = 50.0 + o
            pollplace_ed_tot = 200.0 + o
            precinct_tot = 40.0
            remov_convic = 30.0

            # 1) far_numbers: office 1 spikes precinct_tot in 2012 (no total conflict -> pure far_from_other_surveys).
            if (o, yr) == (1, 2012):
                precinct_tot = 400.0
            # 2) lone_zeros: office 2 drops remov_convic to 0 in 2014 between 30s.
            if (o, yr) == (2, 2014):
                remov_convic = 0.0
            # 3) numbers_above_total via timeseries_details (all_usable_numbers 90-col path):
            #    office 3 has turnout_prov (200) > prov_tot (40) in 2018.
            if (o, yr) == (3, 2018):
                prov_tot = 40.0
                turnout_prov = 200.0
            # 4) numbers_above_total via timeseries (all_usable_numbers base path):
            #    office 4 has mail_count (500) > mail_ret (20) in 2018.
            if (o, yr) == (4, 2018):
                mail_ret = 20.0
                mail_count = 500.0
            # 5) unusual_states: all 12 offices jump 6x on pollplace_ed_tot in 2012.
            if yr == 2012:
                pollplace_ed_tot = 6.0 * (200.0 + o)
            # 6) lists_not_adding_up + detail_parts: office 5 inflates reg_valid (and regnew_dmv) in 2016.
            if (o, yr) == (5, 2016):
                reg_valid = 6_500.0
                regnew_dmv = 6_000.0

            ts_rows.append(
                {
                    "eavs_row_id": rid,
                    "Year": yr,
                    "State_Abbr": "AL",
                    "FIPSCode": fips,
                    "Jurisdiction_Name": f"SYN OFFICE {o}",
                    "county_fips": geo,
                    "regist_tot": regist_tot,
                    "regist_actv": regist_tot * 0.9,
                    "regist_inctv": regist_tot * 0.1,
                    "reg_tot": reg_valid + 100.0,
                    "reg_valid": reg_valid,
                    "remov_tot": remov_tot,
                    "remov_convic": remov_convic,
                    "remov_death": 80.0,
                    "remov_moved": 500.0,
                    "remov_novote": 200.0,
                    "turnout_tot": turnout_tot,
                    "turnout_ed": turnout_tot * 0.6,
                    "turnout_mail": mail_count,
                    "mail_trans_tot": mail_ret + 200.0,
                    "mail_ret": mail_ret,
                    "mail_count": mail_count,
                    "mail_rej_tot": 10.0,
                    "prov_tot": prov_tot,
                    "pollplace_ed_tot": pollplace_ed_tot,
                    "precinct_tot": precinct_tot,
                }
            )
            det_rows.append(
                {
                    "eavs_row_id": rid,
                    "turnout_prov": turnout_prov,
                    "regnew_dmv": regnew_dmv,
                    # Non-survey_totals detail column to prove narrowing ignores unused detail cols.
                    "reg_oth1": 999_999.0,
                }
            )
            bridge_rows.append(
                {
                    "eavs_row_id": rid,
                    "canonical_geo_id": geo,
                    "geo_resolution": "county",
                    "regist_tot_jump_flag": False,
                    "county_fips_2020": geo,
                    "county_fips_2022": geo,
                }
            )

    return {
        "timeseries": _source_table("timeseries", ts_rows),
        "timeseries_details": _source_table("timeseries_details", det_rows),
        "eavs_geo_bridge": _source_table("eavs_geo_bridge", bridge_rows),
    }


def _transparency_trend_fixture() -> dict[str, pa.Table]:
    """Synthetic 2020-2024 panel exercising transparency_trend_state (414-col unnest + filled_in_answers)."""
    ts_rows: list[dict] = []
    det_rows: list[dict] = []
    oth_rows: list[dict] = []
    miss_rows: list[dict] = []
    office_rows: list[dict] = []
    final_rows: list[dict] = []

    line = 1
    for yr in (2020, 2022, 2024):
        # AL office 1 reports regist_tot=1000 in 2020/2022, then -99 in 2024 (after_number > 0).
        rid_al = f"syn-al-{yr}"
        ts_rows.append(
            {
                "eavs_row_id": rid_al,
                "Year": yr,
                "State_Abbr": "AL",
                "FIPSCode": "0100100000",
                "Jurisdiction_Name": "SYN AUTAUGA",
                "regist_tot": 1000.0 if yr < 2024 else -99.0,
                "turnout_tot": 700.0,
            }
        )
        det_rows.append({"eavs_row_id": rid_al, "turnout_prov": 25.0 if yr < 2024 else -99.0})
        oth_rows.append({"eavs_row_id": rid_al})
        office_rows.append(
            {
                "line": line,
                "eavs_row_id": rid_al,
                "Year": yr,
                "State_Abbr": "AL",
                "FIPSCode": "0100100000",
                "Jurisdiction_Name": "SYN AUTAUGA",
            }
        )
        final_rows.extend(
            [
                {"question": "regist_tot", "line": line, "answer": 1000.0 if yr < 2024 else -99.0},
                {"question": "turnout_prov", "line": line, "answer": 25.0 if yr < 2024 else -99.0},
            ]
        )
        line += 1

        # HI Kalawao County (FIPSCode 1500500000) in 2024 triggers HI_2024_KALAWAO_FILLED_IN.
        rid_hi = f"syn-hi-{yr}"
        ts_rows.append(
            {
                "eavs_row_id": rid_hi,
                "Year": yr,
                "State_Abbr": "HI",
                "FIPSCode": "1500500000",
                "Jurisdiction_Name": "KALAWAO COUNTY",
                "regist_tot": -99.0 if yr == 2024 else 50.0,
                "turnout_tot": 40.0,
            }
        )
        det_rows.append({"eavs_row_id": rid_hi, "turnout_prov": -99.0 if yr == 2024 else 5.0})
        oth_rows.append({"eavs_row_id": rid_hi})
        office_rows.append(
            {
                "line": line,
                "eavs_row_id": rid_hi,
                "Year": yr,
                "State_Abbr": "HI",
                "FIPSCode": "1500500000",
                "Jurisdiction_Name": "KALAWAO COUNTY",
            }
        )
        final_rows.extend(
            [
                {"question": "regist_tot", "line": line, "answer": -99.0 if yr == 2024 else 50.0},
                {"question": "turnout_prov", "line": line, "answer": -99.0 if yr == 2024 else 5.0},
            ]
        )
        line += 1

        for st, na_cnt in (("AL", 1 if yr == 2024 else 0), ("HI", 1 if yr == 2024 else 0)):
            for var in ("regist_tot", "turnout_prov"):
                miss_rows.append(
                    {
                        "Year": yr,
                        "State_Abbr": st,
                        "variable": var,
                        "total_jurisdictions": 120.0,
                        "reported": 120.0 - na_cnt,
                        "not_available": float(na_cnt),
                        "not_applicable": 0.0,
                        "valid_skip": 0.0,
                        "negative_anomaly": 0.0,
                        "not_asked": 0.0,
                        "blank": 0.0,
                    }
                )

    return {
        "timeseries": _source_table("timeseries", ts_rows),
        "timeseries_details": _source_table("timeseries_details", det_rows),
        "timeseries_other_answers": _source_table("timeseries_other_answers", oth_rows),
        "survey_missing_answers": _source_table("survey_missing_answers", miss_rows),
        "survey_offices": _source_table("survey_offices", office_rows),
        "survey_final_answers": _source_table("survey_final_answers", final_rows),
    }


def test_all_usable_numbers_matches_survey_totals_detail_columns() -> None:
    """Part A1 drift test: `all_usable_numbers.sql` matches exact 90 `survey_totals` detail cols."""
    sql = (answers.HERE / "tables" / "all_usable_numbers.sql").read_text()
    assert "{each " not in sql, "all_usable_numbers.sql must pre-filter detail cols before unnest"
    pairs = re.findall(r"named_struct\('question', '(\w+)', 'number', d\.(\w+)\)", sql)
    assert pairs, "expected explicit named_struct entries in all_usable_numbers.sql"
    for question, col in pairs:
        assert question == col, f"mismatched question/column pair: {question!r} != {col!r}"
    actual_cols = [col for _, col in pairs]
    assert len(actual_cols) == len(set(actual_cols)), (
        "duplicate detail column in all_usable_numbers"
    )

    con = duckdb.connect()
    totals = con.execute((answers.HERE / "tables" / "survey_totals.sql").read_text()).fetchall()
    detail_nums = [
        col
        for col, spec in answers.SOURCES["timeseries_details"]["columns"].items()
        if (spec if isinstance(spec, str) else spec["rule"]) == "number"
    ]
    expected_cols = {
        col
        for col in detail_nums
        if not re.search(r"_oth[0-9]*$", col)
        and any(col == tot or re.search(pat, col) for tot, pat, _, _ in totals)
    }
    assert set(actual_cols) == expected_cols, (
        f"all_usable_numbers.sql drifted from survey_totals.sql: "
        f"missing={sorted(expected_cols - set(actual_cols))}, "
        f"extra={sorted(set(actual_cols) - expected_cols)}"
    )
    assert len(actual_cols) == 90 < len(detail_nums)

    readers = sorted(
        name for name in answers.TABLES if "all_usable_numbers" in answers.table_step(name)[1]
    )
    assert readers == ["numbers_above_total"], (
        f"all_usable_numbers gained unexpected reader(s) {readers}; re-check detail pre-filter"
    )


def test_unnest_width_handles_comments_quotes_and_threshold() -> None:
    """Unit check for `answers._unnest_width` edge cases."""
    assert answers._unnest_width("SELECT make_array(a, b, c) FROM t") == 0
    assert answers._unnest_width("SELECT unnest(make_array()) FROM t") == 0
    commented = (
        "-- office's array shouldn't break quote tracking\n"
        "SELECT unnest(make_array("
        + ", ".join(f"named_struct('question', 'q{i}', 'number', d.q{i})" for i in range(100))
        + ")) FROM t"
    )
    assert answers._unnest_width(commented) == 100
    below = "SELECT unnest(make_array(" + ", ".join(f"d.q{i}" for i in range(99)) + ")) FROM t"
    assert answers._unnest_width(below) == 99


def test_job_materializes_wide_unnest_helpers_without_leaf_double_write(tmp_path: Path) -> None:
    """Part A2 plan guard: internal wide helpers materialize; leaf outputs never double-write."""
    data, out, work = tmp_path / "data", tmp_path / "out", tmp_path / "work"
    data.mkdir()

    full_job = answers.job(data, out, work, list(answers.CONTRACTS), allow_missing=True)
    by_name = {step["name"]: step for step in full_job["steps"]}

    # Internal wide-unnest helpers (uses > 0, width >= 100) MUST materialize.
    for helper in (
        "state_question_sums",
        "lists_not_adding_up",
        "all_usable_numbers",
        "filled_in_answers",
    ):
        assert by_name[helper].get("materialize") is True, f"{helper} must be materialized"

    # `unusual_states` delegates its wide unnest to `state_question_sums` (read 5x) so it never
    # re-executes 5 concurrent wide-unnest CTE copies inside one DataFusion step.
    assert answers._unnest_width(by_name["state_question_sums"]["sql"]) >= answers.WIDE_UNNEST_COLS
    assert answers._unnest_width(by_name["unusual_states"]["sql"]) == 0
    assert answers.table_step("unusual_states")[1].count("state_question_sums") == 5
    assert by_name["unusual_states"].get("materialize") is not True

    # Leaf contract outputs (uses == 0) MUST NOT materialize (prevents scratch double-writes).
    for leaf in (
        "continuity_series_state",
        "survey_unusual_numbers",
        "transparency_trend_state",
    ):
        assert by_name[leaf].get("materialize") is not True, (
            f"leaf output {leaf} must NOT be materialized"
        )

    # Single-table targeted jobs respect the exact same uses > 0 boundary.
    unusual_job = answers.job(data, out, work, ["survey_unusual_numbers"], allow_missing=True)
    unusual_steps = {step["name"]: step for step in unusual_job["steps"]}
    assert unusual_steps["state_question_sums"].get("materialize") is True
    assert unusual_steps["lists_not_adding_up"].get("materialize") is True
    assert unusual_steps["all_usable_numbers"].get("materialize") is True
    assert unusual_steps["unusual_states"].get("materialize") is not True
    assert unusual_steps["survey_unusual_numbers"].get("materialize") is not True


def test_docspec_datafusion_survey_unusual_numbers_4g_and_8g_parity(tmp_path: Path) -> None:
    """Real DocSpec DataFusion 56.0.0 execution on `survey_unusual_numbers` at 8 GiB and 4.0 GiB."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")

    limits_4g = tmp_path / "limits_4g.json"
    limits_4g.write_text(json.dumps(LIMITS_4G, indent=2))
    sources = _survey_unusual_numbers_fixture()

    _, plan_8g, rows_8g = _run_answers_docspec_parity(
        tmp_path, docspec, "survey_unusual_numbers", sources, LIMITS_8G, tag="unusual_8g"
    )
    _, plan_4g, rows_4g = _run_answers_docspec_parity(
        tmp_path, docspec, "survey_unusual_numbers", sources, limits_4g, tag="unusual_4g"
    )

    for plan in (plan_8g, plan_4g):
        steps = {step["name"]: step for step in plan["steps"]}
        assert steps["state_question_sums"].get("materialize") is True
        assert steps["lists_not_adding_up"].get("materialize") is True
        assert steps["all_usable_numbers"].get("materialize") is True
        assert steps["unusual_states"].get("materialize") is not True
        assert steps["survey_unusual_numbers"].get("materialize") is not True

    assert rows_8g == rows_4g

    # Non-vacuous branch coverage across our synthetic fixture.
    syn_rows = [
        r
        for r in rows_4g
        if (r["eavs_row_id"] or "").startswith("syn-")
        or (
            r["level"] == "state"
            and r["State_Abbr"] == "AL"
            and r["question"] == "pollplace_ed_tot"
        )
    ]
    reasons = {r["reason"] for r in syn_rows}
    assert {
        "far_from_other_surveys",
        "zero_unlike_other_surveys",
        "contradicted_by_own_answers",
        "list_does_not_balance",
        "state_far_from_other_surveys",
    } <= reasons
    # Confirm detail column `turnout_prov` (from narrowed 90-col all_usable_numbers) fired.
    assert any(
        r["eavs_row_id"] == "syn-3-2018" and r["question"] == "turnout_prov" for r in syn_rows
    )
    # Confirm detail part `regnew_dmv` from materialized lists_not_adding_up fired.
    assert any(
        r["eavs_row_id"] == "syn-5-2016"
        and r["question"] == "regnew_dmv"
        and r["reason"] == "list_does_not_balance"
        for r in syn_rows
    )


def test_docspec_datafusion_transparency_trend_state_4g_and_8g_parity(tmp_path: Path) -> None:
    """Real DocSpec DataFusion 56.0.0 execution on `transparency_trend_state` at 8 GiB and 4.0 GiB."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")

    limits_4g = tmp_path / "limits_4g.json"
    limits_4g.write_text(json.dumps(LIMITS_4G, indent=2))
    sources = _transparency_trend_fixture()

    _, plan_8g, rows_8g = _run_answers_docspec_parity(
        tmp_path, docspec, "transparency_trend_state", sources, LIMITS_8G, tag="trend_8g"
    )
    _, plan_4g, rows_4g = _run_answers_docspec_parity(
        tmp_path, docspec, "transparency_trend_state", sources, limits_4g, tag="trend_4g"
    )

    for plan in (plan_8g, plan_4g):
        steps = {step["name"]: step for step in plan["steps"]}
        assert steps["filled_in_answers"].get("materialize") is True
        assert steps["transparency_trend_state"].get("materialize") is not True

    assert rows_8g == rows_4g
    al_2024 = [r for r in rows_4g if r["State_Abbr"] == "AL" and r["Year"] == 2024]
    hi_2024 = [r for r in rows_4g if r["State_Abbr"] == "HI" and r["Year"] == 2024]
    assert al_2024 and al_2024[0]["not_available_after_number"] == 2
    assert hi_2024 and hi_2024[0]["filled_in"] == 2
    assert hi_2024[0]["not_available_after_number"] == 0


def test_docspec_datafusion_unusual_states_detail_and_nd_4g_parity(tmp_path: Path) -> None:
    """`unusual_states` via materialized `state_question_sums` matches DuckDB on detail cols, ND, and split questions."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")

    ts_rows: list[dict] = []
    det_rows: list[dict] = []
    bridge_rows: list[dict] = []
    for yr in (2012, 2014, 2016, 2018, 2020, 2022, 2024):
        # ND has no voter registration (regist_tot NULL); 6x spike on detail col `regnew_dmv` in 2020.
        rid_nd = f"syn-nd-{yr}"
        ts_rows.append(
            {
                "eavs_row_id": rid_nd,
                "Year": yr,
                "State_Abbr": "ND",
                "FIPSCode": "38001",
                "Jurisdiction_Name": "SYN ADAMS",
                "county_fips": "38001",
                "turnout_tot": 10_000.0,
            }
        )
        det_rows.append({"eavs_row_id": rid_nd, "regnew_dmv": 6_000.0 if yr == 2020 else 500.0})
        bridge_rows.append(
            {
                "eavs_row_id": rid_nd,
                "canonical_geo_id": "38001",
                "geo_resolution": "county",
                "regist_tot_jump_flag": False,
                "county_fips_2020": "38001",
                "county_fips_2022": "38001",
            }
        )
        # AL 2024 split-question suppression: regtot_dmv drops to 0 while regtot_automatic holds 500.
        rid_al = f"syn-al-{yr}"
        ts_rows.append(
            {
                "eavs_row_id": rid_al,
                "Year": yr,
                "State_Abbr": "AL",
                "FIPSCode": "01001",
                "Jurisdiction_Name": "SYN AUTAUGA",
                "county_fips": "01001",
                "regist_tot": 10_000.0,
                "turnout_tot": 6_000.0,
            }
        )
        det_rows.append(
            {
                "eavs_row_id": rid_al,
                "regtot_dmv": 0.0 if yr == 2024 else 500.0,
                "regtot_automatic": 500.0 if yr == 2024 else None,
            }
        )
        bridge_rows.append(
            {
                "eavs_row_id": rid_al,
                "canonical_geo_id": "01001",
                "geo_resolution": "county",
                "regist_tot_jump_flag": False,
                "county_fips_2020": "01001",
                "county_fips_2022": "01001",
            }
        )

    sources = {
        "timeseries": _source_table("timeseries", ts_rows),
        "timeseries_details": _source_table("timeseries_details", det_rows),
        "eavs_geo_bridge": _source_table("eavs_geo_bridge", bridge_rows),
    }
    limits_4g = tmp_path / "limits_4g.json"
    limits_4g.write_text(json.dumps(LIMITS_4G, indent=2))

    _, plan_8g, rows_8g = _run_answers_docspec_parity(
        tmp_path, docspec, "survey_unusual_numbers", sources, LIMITS_8G, tag="us_detail_8g"
    )
    _, plan_4g, rows_4g = _run_answers_docspec_parity(
        tmp_path, docspec, "survey_unusual_numbers", sources, limits_4g, tag="us_detail_4g"
    )
    for plan in (plan_8g, plan_4g):
        steps = {step["name"]: step for step in plan["steps"]}
        assert steps["state_question_sums"].get("materialize") is True
        assert steps["unusual_states"].get("materialize") is not True
    assert rows_8g == rows_4g

    state_rows = [r for r in rows_4g if r["level"] == "state"]
    nd_hits = [r for r in state_rows if r["State_Abbr"] == "ND" and r["question"] == "regnew_dmv"]
    assert len(nd_hits) == 1 and nd_hits[0]["Year"] == 2020
    assert "registered voters" not in nd_hits[0]["evidence"]
    assert not any(
        r["State_Abbr"] == "AL" and r["question"] == "regtot_dmv" and r["Year"] == 2024
        for r in state_rows
    )
