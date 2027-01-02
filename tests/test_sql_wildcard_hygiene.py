"""SQL wildcard hygiene lint gate and `survey_odd_states` DuckDB/DocSpec parity tests.

Pure static checks plus DuckDB and DocSpec DataFusion parity tests (zero R2/network I/O).
Enforces three fail-closed lint gates across SQL, function definitions, and production code:
(a) no `LIKE` pattern containing `\\` without an explicit `ESCAPE` clause,
(b) no unescaped `%_` wildcard on `question` columns in `LIKE` predicates, and
(c) no raw exact-membership checks against `corrections.csv` `columns.split(";")`.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re

import duckdb
import pytest
from test_answer_tables import add_functions
from test_survey_oom_parity import (
    HERE,
    ROOT,
    _connect,
    _create_survey_lists_sql,
    _find_docspec,
    _row_id,
    _run_docspec_parity,
)

_SQL_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_TS_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)

_LIKE_PATTERN_RE = re.compile(
    r"""(?ix)
    \b(?:NOT\s+)?I?LIKE\s+
    '(?P<pat>(?:''|[^'])*)'
    (?:\s+ESCAPE\s+'(?P<esc>(?:''|[^'])*)')?
    """
)

_QUESTION_LIKE_RE = re.compile(
    r"""(?ix)
    (?P<lhs>
        (?:[a-z_][a-z0-9_]*\.)?"?question"?
        | [a-z_][a-z0-9_]*\(\s*(?:[a-z_][a-z0-9_]*\.)?"?question"?(?:\s*,\s*[^()]+)?\s*\)
    )
    \s+(?:NOT\s+)?I?LIKE\s+
    '(?P<pat>(?:''|[^'])*)'
    (?:\s+ESCAPE\s+'(?P<esc>(?:''|[^'])*)')?
    """
)

_TS_RAW_SPLIT_RHS = (
    r"(?:(?:str|String)\(\s*)?"
    r"(?:\(\s*)?"
    r"(?:[a-zA-Z_$][\w$]*\.)?columns!?"
    r"(?:\s*\?\?\s*['\"]['\"])?"
    r"(?:\s*\))*"
    r"\.split\(\s*['\"];['\"]\s*\)"
    r"(?:\.(?:map|filter)\([^)]*\))*"
)
_TS_INLINE_INCLUDES_RE = re.compile(rf"{_TS_RAW_SPLIT_RHS}\.includes\(")
_TS_INLINE_SET_RE = re.compile(rf"\bnew\s+Set\(\s*{_TS_RAW_SPLIT_RHS}\s*\)")
_TS_INLINE_EQ_SOME_RE = re.compile(
    rf"{_TS_RAW_SPLIT_RHS}\.some\(\s*\(?(?P<p>[a-zA-Z_$][\w$]*)\)?\s*=>\s*"
    r"(?:(?P=p)(?:\.trim\(\))?\s*===|[^)\n;]*===\s*(?P=p)(?:\.trim\(\))?)"
)
_TS_ASSIGN_SPLIT_RE = re.compile(
    rf"\b(?:const|let|var)\s+(?P<var>[a-zA-Z_$][\w$]*)\s*=\s*{_TS_RAW_SPLIT_RHS}\s*(?:;|\n|$)"
)


def _strip_sql_comments(sql: str) -> str:
    return _SQL_COMMENT_RE.sub("", sql)


def _has_unescaped_percent_underscore(pattern: str, escape: str | None) -> bool:
    """Return True when an unescaped `%` is immediately followed by an unescaped `_`."""
    esc = escape[0] if escape else None
    i = 0
    prev_unescaped_percent = False
    while i < len(pattern):
        ch = pattern[i]
        if esc is not None and ch == esc:
            i += 2
            prev_unescaped_percent = False
            continue
        if prev_unescaped_percent and ch == "_":
            return True
        prev_unescaped_percent = ch == "%"
        i += 1
    return False


def find_unescaped_backslash_like(sql: str) -> list[str]:
    """Return SQL `LIKE` matches whose pattern contains `\\` without an `ESCAPE` clause."""
    cleaned = _strip_sql_comments(sql)
    hits: list[str] = []
    for match in _LIKE_PATTERN_RE.finditer(cleaned):
        if "\\" in match.group("pat") and match.group("esc") is None:
            hits.append(match.group(0))
    return hits


def find_question_percent_underscore_like(sql: str) -> list[str]:
    """Return `LIKE` matches on `question` columns containing an unescaped `%_` wildcard."""
    cleaned = _strip_sql_comments(sql)
    hits: list[str] = []
    for match in _QUESTION_LIKE_RE.finditer(cleaned):
        if _has_unescaped_percent_underscore(match.group("pat"), match.group("esc")):
            hits.append(match.group(0))
    return hits


def _is_columns_expr(node: ast.AST) -> bool:
    """True when an AST node references a `columns` field, subscript, `.get('columns')`, or name."""
    if isinstance(node, ast.Name):
        return node.id == "columns"
    if isinstance(node, ast.Attribute):
        return node.attr == "columns"
    if isinstance(node, ast.Subscript):
        key = node.slice
        return isinstance(key, ast.Constant) and key.value == "columns"
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and first.value == "columns":
                return True
        return any(_is_columns_expr(arg) for arg in node.args)
    if isinstance(node, ast.BoolOp):
        return any(_is_columns_expr(v) for v in node.values)
    if isinstance(node, ast.IfExp):
        return _is_columns_expr(node.body) or _is_columns_expr(node.orelse)
    return False


def _is_semicolon_split_on_columns(node: ast.AST) -> bool:
    """True when `node` evaluates `...columns.split(';')` (directly or wrapped in a collection)."""
    if isinstance(node, ast.Call):
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "split"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == ";"
            and _is_columns_expr(node.func.value)
        ):
            return True
        if isinstance(node.func, ast.Name) and node.func.id in {
            "set",
            "frozenset",
            "list",
            "tuple",
        }:
            return any(_is_semicolon_split_on_columns(arg) for arg in node.args)
        if isinstance(node.func, ast.Attribute):
            return _is_semicolon_split_on_columns(node.func.value)
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        return any(_is_semicolon_split_on_columns(gen.iter) for gen in node.generators)
    return False


def find_raw_corrections_columns_membership_py(source: str) -> list[str]:
    """Return raw `in ...columns.split(';')` exact-membership matches in Python source."""
    tree = ast.parse(source)
    hits: list[str] = []

    def scan_body(stmts: list[ast.stmt], inherited: set[str]) -> None:
        tracked = set(inherited)
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scan_body(stmt.body, tracked)
                continue
            if isinstance(stmt, ast.ClassDef):
                scan_body(stmt.body, tracked)
                continue
            if isinstance(stmt, ast.Assign) and _is_semicolon_split_on_columns(stmt.value):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        tracked.add(target.id)
            elif (
                isinstance(stmt, ast.AnnAssign)
                and stmt.value is not None
                and _is_semicolon_split_on_columns(stmt.value)
                and isinstance(stmt.target, ast.Name)
            ):
                tracked.add(stmt.target.id)
            for node in ast.walk(stmt):
                if isinstance(node, ast.Compare):
                    for op, comp in zip(node.ops, node.comparators, strict=True):
                        if not isinstance(op, (ast.In, ast.NotIn)):
                            continue
                        if _is_semicolon_split_on_columns(comp) or (
                            isinstance(comp, ast.Name) and comp.id in tracked
                        ):
                            seg = ast.get_source_segment(source, node) or ast.dump(node)
                            hits.append(f"line {node.lineno}: {seg}")

    scan_body(tree.body, set())
    return hits


def find_raw_corrections_columns_membership_ts(source: str) -> list[str]:
    """Return raw `columns.split(';')` exact-membership checks in TypeScript source."""
    cleaned = _TS_COMMENT_RE.sub("", source)
    hits: list[str] = []
    for regex in (_TS_INLINE_INCLUDES_RE, _TS_INLINE_SET_RE, _TS_INLINE_EQ_SOME_RE):
        hits.extend(m.group(0) for m in regex.finditer(cleaned))
    for match in _TS_ASSIGN_SPLIT_RE.finditer(cleaned):
        var = re.escape(match.group("var"))
        after = cleaned[match.end() :]
        var_patterns = (
            re.compile(rf"\b{var}\.includes\("),
            re.compile(rf"\bnew\s+Set\(\s*{var}\s*\)"),
            re.compile(
                rf"\b{var}\.some\(\s*\(?(?P<p>[a-zA-Z_$][\w$]*)\)?\s*=>\s*"
                r"(?:(?P=p)(?:\.trim\(\))?\s*===|[^)\n;]*===\s*(?P=p)(?:\.trim\(\))?)"
            ),
        )
        for vp in var_patterns:
            found = vp.search(after)
            if found:
                hits.append(f"{match.group(0)} ... {found.group(0)}")
    return hits


def _sql_targets() -> list[tuple[str, str]]:
    """Return `(relative_label, sql_text)` for `sources/**/*.sql`, `answers/tables/**/*.sql`, `functions/**/*.json`."""
    targets: list[tuple[str, str]] = []
    for pattern in ("sources/**/*.sql", "answers/tables/**/*.sql"):
        for path in sorted(ROOT.glob(pattern)):
            targets.append((path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")))
    for path in sorted(ROOT.glob("functions/**/*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        expr = data.get("expression")
        if isinstance(expr, str):
            targets.append((f"{path.relative_to(ROOT).as_posix()}:expression", expr))
    return targets


def _prod_code_files() -> tuple[list[Path], list[Path]]:
    """Return non-test Python (`*.py`, `scripts/**/*.py`) and TypeScript (`site/src/server/**/*.ts`) files."""
    py_files = [
        p
        for p in sorted([*ROOT.glob("*.py"), *ROOT.glob("scripts/**/*.py")])
        if not p.name.startswith("test_") and not p.name.endswith("_test.py")
    ]
    ts_files = [
        p
        for p in sorted(ROOT.glob("site/src/server/**/*.ts"))
        if not p.name.endswith(".test.ts") and not p.name.endswith(".test.tsx")
    ]
    return py_files, ts_files


def test_no_sql_like_backslash_without_escape_in_repo() -> None:
    """Rule (a): fail closed on any SQL `LIKE` pattern containing `\\` without `ESCAPE`."""
    targets = _sql_targets()
    assert targets, "expected SQL/function targets to inspect"
    violations = [
        f"{label}: {hit}" for label, sql in targets for hit in find_unescaped_backslash_like(sql)
    ]
    assert violations == [], "SQL LIKE backslash without ESCAPE:\n" + "\n".join(violations)


def test_no_question_like_percent_underscore_in_repo() -> None:
    """Rule (b): fail closed on unescaped `%_` in `LIKE` predicates on `question` columns."""
    targets = _sql_targets()
    assert targets, "expected SQL/function targets to inspect"
    violations = [
        f"{label}: {hit}"
        for label, sql in targets
        for hit in find_question_percent_underscore_like(sql)
    ]
    assert violations == [], "Question LIKE with unescaped %_:\n" + "\n".join(violations)


def test_no_raw_corrections_columns_split_membership_in_prod_code() -> None:
    """Rule (c): fail closed on raw exact membership against `corrections.csv` `columns.split(';')`."""
    py_files, ts_files = _prod_code_files()
    assert py_files and ts_files, "expected Python and TypeScript production files to inspect"
    violations: list[str] = []
    for path in py_files:
        rel = path.relative_to(ROOT).as_posix()
        for hit in find_raw_corrections_columns_membership_py(path.read_text(encoding="utf-8")):
            violations.append(f"{rel}: {hit}")
    for path in ts_files:
        rel = path.relative_to(ROOT).as_posix()
        for hit in find_raw_corrections_columns_membership_ts(path.read_text(encoding="utf-8")):
            violations.append(f"{rel}: {hit}")
    assert violations == [], (
        "Raw exact membership on corrections columns.split(';'):\n" + "\n".join(violations)
    )


def test_lint_rule_a_backslash_like_negative_controls() -> None:
    """Planted negative controls prove Rule (a) fails closed and accepts explicit ESCAPE."""
    assert find_unescaped_backslash_like("SELECT * FROM t WHERE code(eid) LIKE '%\\_general'")
    assert find_unescaped_backslash_like("CASE WHEN written LIKE '%\\%%' THEN 1 END")
    assert find_unescaped_backslash_like("WHERE col NOT ILIKE '%\\_tot'")
    # Benign controls: explicit ESCAPE, ends_with, strpos, and commented-out LIKE.
    assert find_unescaped_backslash_like("WHERE code(eid) LIKE '%\\_general' ESCAPE '\\'") == []
    assert find_unescaped_backslash_like("WHERE ends_with(code(eid), '_general')") == []
    assert find_unescaped_backslash_like("WHERE strpos(written, '%') > 0") == []
    assert find_unescaped_backslash_like("-- WHERE code(eid) LIKE '%\\_general'\nSELECT 1") == []


def test_lint_rule_b_question_percent_underscore_negative_controls() -> None:
    """Planted negative controls prove Rule (b) catches `%_` on `question` without false positives."""
    assert find_question_percent_underscore_like("WHERE question NOT LIKE '%_oth%'")
    assert find_question_percent_underscore_like("WHERE n.question NOT LIKE '%_oth%'")
    assert find_question_percent_underscore_like("WHERE lower(n.question) LIKE '%_oth%'")
    # Calibrated benign controls matching origin/main SQL idioms.
    assert find_question_percent_underscore_like("WHERE s.question LIKE 'mail_rej%'") == []
    assert find_question_percent_underscore_like("WHERE question NOT LIKE 'remov_oth%'") == []
    assert find_question_percent_underscore_like("WHERE j.question LIKE 'mail_%'") == []
    assert find_question_percent_underscore_like("WHERE change LIKE '%_to_removed'") == []
    assert (
        find_question_percent_underscore_like("WHERE question = 'x' AND change LIKE '%_to_removed'")
        == []
    )
    assert (
        find_question_percent_underscore_like("WHERE question NOT LIKE '%\\_oth%' ESCAPE '\\'")
        == []
    )


def test_lint_rule_c_corrections_columns_membership_negative_controls() -> None:
    """Planted negative controls prove Rule (c) catches Python & TS exact-membership bugs."""
    for bad_py in (
        'def f(row, col):\n    return col in row["columns"].split(";")\n',
        'def f(line):\n    return "regist_tot" in line.columns.split(";")\n',
        'def f(row, col):\n    return col in [c.strip() for c in row.get("columns", "").split(";")]\n',
        'def f(row, col):\n    cols = set(row["columns"].split(";"))\n    return col in cols\n',
    ):
        assert find_raw_corrections_columns_membership_py(bad_py), bad_py

    for good_py in (
        'import fnmatch\ndef f(row, col):\n    return any(fnmatch.fnmatchcase(col, p) for p in row["columns"].split(";"))\n',
        'import re\ndef f(row, col):\n    for pat in row["columns"].split(";"):\n        if re.fullmatch(pat.replace("*", ".*"), col):\n            return True\n',
    ):
        assert find_raw_corrections_columns_membership_py(good_py) == [], good_py

    for bad_ts in (
        "const hit = str(line.columns).split(';').includes('regist_tot');",
        "const cols = (line.columns ?? '').split(';'); if (cols.includes(col)) return true;",
        "const set = new Set(str(line.columns).split(';'));",
        "const pats = str(line.columns).split(';'); return pats.some((p) => p.trim() === col);",
        "const hit = line.columns.split(';').some((p) => p === col);",
    ):
        assert find_raw_corrections_columns_membership_ts(bad_ts), bad_ts

    for good_ts in (
        (
            "const patterns = str(line.columns).split(';');\n"
            "const covered = columns.filter((c) => patterns.some((p) => covers(p, c)));"
        ),
        (
            "const counts = countsIn(line.columns!.split(';'));\n"
            "const hit = counts.includes('turnout');"
        ),
    ):
        assert find_raw_corrections_columns_membership_ts(good_ts) == [], good_ts


def test_portion_function_matches_duckdb_with_percent_signs() -> None:
    """`functions/portion/function.json` parses `%` values identically on DuckDB without `LIKE`."""
    con = duckdb.connect()
    add_functions(con, "number", "portion")
    got = [
        con.execute("SELECT portion(?)", [val]).fetchone()[0]
        for val in ("0.39", "39.4", "0.5%", "1", "n/a", None)
    ]
    assert got == [
        pytest.approx(0.39),
        pytest.approx(0.394),
        pytest.approx(0.005),
        pytest.approx(1.0),
        None,
        None,
    ]


def test_survey_odd_states_restores_exact_12_timeseries_columns() -> None:
    """`NOT regexp_like(q, '_oth')` restores exact 12 `timeseries.json` columns & excludes 0 extra."""
    contract = json.loads((HERE / "timeseries.json").read_text(encoding="utf-8"))
    names = [prop["name"] for prop in contract["schema"][0]["properties"]]
    con = _connect()
    con.execute("CREATE TABLE cols (q VARCHAR)")
    con.executemany("INSERT INTO cols VALUES (?)", [(n,) for n in names])

    restored = [
        r[0]
        for r in con.execute(
            "SELECT q FROM cols WHERE NOT regexp_like(q, '_oth') AND q LIKE '%_oth%' ORDER BY q"
        ).fetchall()
    ]
    newly_excluded = [
        r[0]
        for r in con.execute(
            "SELECT q FROM cols WHERE regexp_like(q, '_oth') AND q NOT LIKE '%_oth%' ORDER BY q"
        ).fetchall()
    ]
    assert len(restored) == 12
    assert sum(1 for q in restored if q.startswith("regoth_")) == 11
    assert "provrsn_challengedoth" in restored
    assert newly_excluded == []


def _regoth_vs_reg_oth_con() -> duckdb.DuckDBPyConnection:
    """Build a 5-cycle fixture (`n_years >= 5`) with identical 40x jumps on `regoth_dmv`, `provrsn_challengedoth`, and `reg_oth1`."""
    con = _connect()
    con.execute(
        _create_survey_lists_sql()
        + f"CREATE TABLE survey_limits AS SELECT * FROM read_csv('{HERE / 'survey_limits.csv'}');"
        'CREATE TABLE survey_unmarked_numbers (eavs_row_id VARCHAR, question VARCHAR, section VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, office_code VARCHAR, number DOUBLE, size DOUBLE, usual_size DOUBLE);'
        'CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);'
    )
    rows: list[tuple[str, str, str, int, str, str, float, None, None]] = []
    for yr, jump_val in (
        (2014, 50.0),
        (2016, 50.0),
        (2018, 50.0),
        (2020, 50.0),
        (2022, 2000.0),
    ):
        rid = _row_id(yr, "CN", "01", "CN01")
        rows.append((rid, "regist_tot", "regist", yr, "CN", "01", 10000.0, None, None))
        rows.append((rid, "regoth_dmv", "regoth", yr, "CN", "01", jump_val, None, None))
        rows.append((rid, "provrsn_challengedoth", "provrsn", yr, "CN", "01", jump_val, None, None))
        rows.append((rid, "reg_oth1", "reg", yr, "CN", "01", jump_val, None, None))
    con.executemany("INSERT INTO survey_unmarked_numbers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return con


def test_survey_odd_states_catches_regoth_dmv_and_excludes_reg_oth1_duckdb() -> None:
    """With `>= 5` cycles, `survey_odd_states.sql` catches `regoth_dmv` & `provrsn_challengedoth` while keeping `reg_oth1` excluded."""
    con = _regoth_vs_reg_oth_con()
    rows = con.execute((HERE / "survey_odd_states.sql").read_text(encoding="utf-8")).fetchall()
    country_hits = {
        (r[1], r[2], r[3], r[4], r[5]) for r in rows if r[0] == "country_far_from_other_years"
    }
    assert country_hits == {
        ("regoth_dmv", "US", 2022, 2000, 50),
        ("provrsn_challengedoth", "US", 2022, 2000, 50),
    }


def test_survey_odd_states_regoth_dmv_vs_reg_oth1_docspec_parity(tmp_path: Path) -> None:
    """DocSpec DataFusion matches DuckDB on the 5-cycle `regoth_dmv` vs `reg_oth1` fixture."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")
    con = _regoth_vs_reg_oth_con()
    _, out = _run_docspec_parity(
        tmp_path,
        docspec,
        con,
        "survey_odd_states_regoth_parity",
        ("survey_lists", "survey_limits", "survey_unmarked_numbers", "survey_answers"),
        ("survey_odd_states",),
    )
    df_hits = {
        (r[1], r[2], r[3], r[4], r[5])
        for r in out["survey_odd_states"]
        if r[0] == "country_far_from_other_years"
    }
    assert df_hits == {
        ("regoth_dmv", "US", 2022, 2000, 50),
        ("provrsn_challengedoth", "US", 2022, 2000, 50),
    }
