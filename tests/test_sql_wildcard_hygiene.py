"""SQL wildcard hygiene lint gate and `survey_odd_states` DuckDB/DocSpec parity tests.

Pure static checks plus DuckDB and DocSpec DataFusion parity tests (zero R2/network I/O).
Enforces three fail-closed lint gates across SQL, ODCS contracts, functions, and production code:
(a) no `LIKE` pattern containing `\\` without an explicit `ESCAPE '\\'` clause,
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

_QUESTION_REF = r'(?:(?<![a-z0-9_])[a-z_][a-z0-9_]*\.)?"?(?<![a-z0-9_])question"?(?![a-z0-9_])'
_QUESTION_CALL_INNER = rf"(?:{_QUESTION_REF}|(?<![a-z0-9_])[a-z_][a-z0-9_]*\(\s*{_QUESTION_REF}(?:\s*,\s*[^()]+)?\s*\))"
_QUESTION_LIKE_RE = re.compile(
    rf"""(?ix)
    (?P<lhs>
        {_QUESTION_REF}
        | (?<![a-z0-9_])[a-z_][a-z0-9_]*\(\s*{_QUESTION_CALL_INNER}(?:\s*,\s*[^()]+)?\s*\)
    )
    \s+(?:NOT\s+)?I?LIKE\s+
    '(?P<pat>(?:''|[^'])*)'
    (?:\s+ESCAPE\s+'(?P<esc>(?:''|[^'])*)')?
    """
)

_TS_PAREN_BODY = r"(?:[^()]|\([^()]*\))*"
_TS_RAW_SPLIT_RHS = (
    r"(?:(?:str|String)\(\s*)?"
    r"(?:\(\s*)?"
    r"(?:[a-zA-Z_$][\w$]*\s*\??\.\s*)*\bcolumns!?"
    r"(?:\s*\?\?\s*['\"]['\"])?"
    r"(?:\s*\))*"
    r"\s*\??\.\s*split\(\s*['\"];['\"]\s*\)"
    rf"(?:\s*\??\.\s*(?:map|filter)\({_TS_PAREN_BODY}\))*"
)
_TS_INLINE_INCLUDES_RE = re.compile(rf"{_TS_RAW_SPLIT_RHS}\s*\??\.\s*includes\(")
_TS_INLINE_SET_RE = re.compile(rf"\bnew\s+Set\(\s*{_TS_RAW_SPLIT_RHS}\s*\)")
_TS_INLINE_EQ_SOME_RE = re.compile(
    rf"{_TS_RAW_SPLIT_RHS}\s*\??\.\s*some\(\s*\(?(?P<p>[a-zA-Z_$][\w$]*)\)?\s*=>\s*"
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
    """Return SQL `LIKE` matches whose pattern contains `\\` without `ESCAPE '\\'`."""
    cleaned = _strip_sql_comments(sql)
    hits: list[str] = []
    for match in _LIKE_PATTERN_RE.finditer(cleaned):
        if "\\" in match.group("pat") and match.group("esc") != "\\":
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


def _target_names(node: ast.AST) -> set[str]:
    """Return all bare variable names bound by an assignment/loop/with target."""
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, (ast.Tuple, ast.List, ast.Starred)):
        names: set[str] = set()
        for child in ast.iter_child_nodes(node):
            names |= _target_names(child)
        return names
    return set()


def _arg_names(args: ast.arguments) -> set[str]:
    names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def find_raw_corrections_columns_membership_py(source: str) -> list[str]:
    """Return raw `in ...columns.split(';')` exact-membership matches in Python source."""
    tree = ast.parse(source)
    hits: list[str] = []

    def scan_expr(node: ast.AST | None, tracked: set[str]) -> None:
        if node is None:
            return
        if isinstance(node, ast.Lambda):
            for default in (*node.args.defaults, *node.args.kw_defaults):
                scan_expr(default, tracked)
            scan_expr(node.body, tracked - _arg_names(node.args))
            return
        if isinstance(node, ast.NamedExpr):
            scan_expr(node.value, tracked)
            if _is_semicolon_split_on_columns(node.value):
                tracked.add(node.target.id)
            else:
                tracked.discard(node.target.id)
            return
        if isinstance(node, ast.Compare):
            scan_expr(node.left, tracked)
            for op, comp in zip(node.ops, node.comparators, strict=True):
                scan_expr(comp, tracked)
                if isinstance(op, (ast.In, ast.NotIn)) and (
                    _is_semicolon_split_on_columns(comp)
                    or (isinstance(comp, ast.Name) and comp.id in tracked)
                ):
                    seg = ast.get_source_segment(source, node) or ast.dump(node)
                    hits.append(f"line {node.lineno}: {seg}")
            return
        for child in ast.iter_child_nodes(node):
            scan_expr(child, tracked)

    def scan_body(stmts: list[ast.stmt], inherited: set[str]) -> set[str]:
        tracked = set(inherited)
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    scan_expr(dec, tracked)
                for default in (*stmt.args.defaults, *stmt.args.kw_defaults):
                    scan_expr(default, tracked)
                scan_body(stmt.body, tracked - _arg_names(stmt.args))
                tracked.discard(stmt.name)
            elif isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    scan_expr(dec, tracked)
                for base in stmt.bases:
                    scan_expr(base, tracked)
                scan_body(stmt.body, set(tracked))
                tracked.discard(stmt.name)
            elif isinstance(stmt, ast.Assign):
                scan_expr(stmt.value, tracked)
                is_split = _is_semicolon_split_on_columns(stmt.value)
                for target in stmt.targets:
                    if is_split and isinstance(target, ast.Name):
                        tracked.add(target.id)
                    else:
                        tracked -= _target_names(target)
            elif isinstance(stmt, ast.AnnAssign):
                scan_expr(stmt.value, tracked)
                if stmt.value is not None:
                    if _is_semicolon_split_on_columns(stmt.value) and isinstance(
                        stmt.target, ast.Name
                    ):
                        tracked.add(stmt.target.id)
                    else:
                        tracked -= _target_names(stmt.target)
            elif isinstance(stmt, ast.AugAssign):
                scan_expr(stmt.value, tracked)
                tracked -= _target_names(stmt.target)
            elif isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    tracked -= _target_names(target)
            elif isinstance(stmt, ast.If):
                scan_expr(stmt.test, tracked)
                then_tracked = scan_body(stmt.body, set(tracked))
                else_tracked = scan_body(stmt.orelse, set(tracked))
                tracked = then_tracked | else_tracked
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                scan_expr(stmt.iter, tracked)
                loop_tracked = tracked - _target_names(stmt.target)
                body_tracked = scan_body(stmt.body, loop_tracked)
                else_tracked = scan_body(stmt.orelse, set(tracked))
                tracked = body_tracked | else_tracked
            elif isinstance(stmt, ast.While):
                scan_expr(stmt.test, tracked)
                body_tracked = scan_body(stmt.body, set(tracked))
                else_tracked = scan_body(stmt.orelse, set(tracked))
                tracked = body_tracked | else_tracked
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                with_tracked = set(tracked)
                for item in stmt.items:
                    scan_expr(item.context_expr, with_tracked)
                    if item.optional_vars is not None:
                        with_tracked -= _target_names(item.optional_vars)
                tracked = scan_body(stmt.body, with_tracked)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                try_tracked = scan_body(stmt.body, set(tracked))
                merged = set(try_tracked)
                for handler in stmt.handlers:
                    h_tracked = set(try_tracked | tracked)
                    if handler.name:
                        h_tracked.discard(handler.name)
                    merged |= scan_body(handler.body, h_tracked)
                merged |= scan_body(stmt.orelse, set(try_tracked))
                tracked = scan_body(stmt.finalbody, merged) if stmt.finalbody else merged
            elif isinstance(stmt, ast.Match):
                scan_expr(stmt.subject, tracked)
                merged = set(tracked)
                for case in stmt.cases:
                    case_tracked = set(tracked)
                    scan_expr(case.guard, case_tracked)
                    merged |= scan_body(case.body, case_tracked)
                tracked = merged
            else:
                for child in ast.iter_child_nodes(stmt):
                    scan_expr(child, tracked)
        return tracked

    scan_body(tree.body, set())
    return hits


def _ts_enclosing_block_tail(text: str, start: int) -> str:
    """Slice `text[start:]` up to the closing `}` of the enclosing brace block."""
    depth = 0
    quote: str | None = None
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return text[start:i]
        i += 1
    return text[start:]


def find_raw_corrections_columns_membership_ts(source: str) -> list[str]:
    """Return raw `columns.split(';')` exact-membership checks in TypeScript source."""
    cleaned = _TS_COMMENT_RE.sub("", source)
    hits: list[str] = []
    for regex in (_TS_INLINE_INCLUDES_RE, _TS_INLINE_SET_RE, _TS_INLINE_EQ_SOME_RE):
        hits.extend(m.group(0) for m in regex.finditer(cleaned))
    for match in _TS_ASSIGN_SPLIT_RE.finditer(cleaned):
        var = re.escape(match.group("var"))
        scope_tail = _ts_enclosing_block_tail(cleaned, match.end())
        var_patterns = (
            re.compile(rf"\b{var}\s*\??\.\s*includes\("),
            re.compile(rf"\bnew\s+Set\(\s*{var}\s*\)"),
            re.compile(
                rf"\b{var}\s*\??\.\s*some\(\s*\(?(?P<p>[a-zA-Z_$][\w$]*)\)?\s*=>\s*"
                r"(?:(?P=p)(?:\.trim\(\))?\s*===|[^)\n;]*===\s*(?P=p)(?:\.trim\(\))?)"
            ),
        )
        for vp in var_patterns:
            found = vp.search(scope_tail)
            if found:
                hits.append(f"{match.group(0)} ... {found.group(0)}")
    return hits


def _contract_sql_fields(path: Path, data: dict) -> list[tuple[str, str]]:
    """Extract SQL strings from ODCS contract `transformLogic`, `quality[].query`, and `customProperties`."""
    rel = path.relative_to(ROOT).as_posix()
    out: list[tuple[str, str]] = []
    for idx, schema in enumerate(data.get("schema") or ()):
        if not isinstance(schema, dict):
            continue
        for q_idx, rule in enumerate(schema.get("quality") or ()):
            if isinstance(rule, dict) and isinstance(rule.get("query"), str):
                out.append((f"{rel}:schema[{idx}].quality[{q_idx}].query", rule["query"]))
        for cp_idx, prop in enumerate(schema.get("customProperties") or ()):
            val = prop.get("value") if isinstance(prop, dict) else None
            if not isinstance(val, dict):
                continue
            if isinstance(val.get("where"), str):
                out.append((f"{rel}:schema[{idx}].customProperties[{cp_idx}].where", val["where"]))
            values = val.get("values")
            if isinstance(values, dict):
                for col_name, expr in values.items():
                    if isinstance(expr, str):
                        out.append(
                            (
                                f"{rel}:schema[{idx}].customProperties[{cp_idx}].values.{col_name}",
                                expr,
                            )
                        )
        for col in schema.get("properties") or ():
            if not isinstance(col, dict):
                continue
            cname = col.get("name", "?")
            if isinstance(col.get("transformLogic"), str):
                out.append((f"{rel}:schema[{idx}].{cname}.transformLogic", col["transformLogic"]))
            for q_idx, rule in enumerate(col.get("quality") or ()):
                if isinstance(rule, dict) and isinstance(rule.get("query"), str):
                    out.append(
                        (f"{rel}:schema[{idx}].{cname}.quality[{q_idx}].query", rule["query"])
                    )
    return out


def _sql_targets() -> list[tuple[str, str]]:
    """Return `(label, sql)` for SQL files, `functions/**/*.json`, and ODCS JSON contracts."""
    targets: list[tuple[str, str]] = []
    for pattern in ("sources/**/*.sql", "answers/tables/**/*.sql"):
        for path in sorted(ROOT.glob(pattern)):
            targets.append((path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")))
    for path in sorted(ROOT.glob("functions/**/*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        expr = data.get("expression")
        if isinstance(expr, str):
            targets.append((f"{path.relative_to(ROOT).as_posix()}:expression", expr))
    for pattern in ("sources/**/*.json", "answers/contracts/**/*.json"):
        for path in sorted(ROOT.glob(pattern)):
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                targets.extend(_contract_sql_fields(path, data))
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
    """Rule (a): fail closed on any SQL `LIKE` pattern containing `\\` without `ESCAPE '\\'`."""
    targets = _sql_targets()
    assert targets, "expected SQL/function/contract targets to inspect"
    violations = [
        f"{label}: {hit}" for label, sql in targets for hit in find_unescaped_backslash_like(sql)
    ]
    assert violations == [], "SQL LIKE backslash without ESCAPE '\\':\n" + "\n".join(violations)


def test_no_question_like_percent_underscore_in_repo() -> None:
    """Rule (b): fail closed on unescaped `%_` in `LIKE` predicates on `question` columns."""
    targets = _sql_targets()
    assert targets, "expected SQL/function/contract targets to inspect"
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
    """Planted negative controls prove Rule (a) fails closed unless `ESCAPE '\\'` is explicit."""
    assert find_unescaped_backslash_like("SELECT * FROM t WHERE code(eid) LIKE '%\\_general'")
    assert find_unescaped_backslash_like("CASE WHEN written LIKE '%\\%%' THEN 1 END")
    assert find_unescaped_backslash_like("WHERE col NOT ILIKE '%\\_tot'")
    # Non-backslash ESCAPE does not escape `\` in LIKE patterns.
    assert find_unescaped_backslash_like("WHERE code(eid) LIKE '%\\_general' ESCAPE '!'")
    # Benign controls: explicit ESCAPE '\\', ends_with, strpos, and commented-out LIKE.
    assert find_unescaped_backslash_like("WHERE code(eid) LIKE '%\\_general' ESCAPE '\\'") == []
    assert find_unescaped_backslash_like("WHERE ends_with(code(eid), '_general')") == []
    assert find_unescaped_backslash_like("WHERE strpos(written, '%') > 0") == []
    assert find_unescaped_backslash_like("-- WHERE code(eid) LIKE '%\\_general'\nSELECT 1") == []


def test_lint_rule_b_question_percent_underscore_negative_controls() -> None:
    """Planted negative controls prove Rule (b) catches `%_` on `question` (including nested calls)."""
    assert find_question_percent_underscore_like("WHERE question NOT LIKE '%_oth%'")
    assert find_question_percent_underscore_like("WHERE n.question NOT LIKE '%_oth%'")
    assert find_question_percent_underscore_like("WHERE lower(n.question) LIKE '%_oth%'")
    assert find_question_percent_underscore_like("WHERE lower(trim(n.question)) LIKE '%_oth%'")
    assert find_question_percent_underscore_like(
        "WHERE coalesce(lower(question), '') LIKE '%_oth%'"
    )
    # Calibrated benign controls: prefixes, non-question identifiers, and escaped underscore.
    assert find_question_percent_underscore_like("WHERE s.question LIKE 'mail_rej%'") == []
    assert find_question_percent_underscore_like("WHERE question NOT LIKE 'remov_oth%'") == []
    assert find_question_percent_underscore_like("WHERE j.question LIKE 'mail_%'") == []
    assert find_question_percent_underscore_like("WHERE subquestion LIKE '%_oth%'") == []
    assert find_question_percent_underscore_like("WHERE question_code LIKE '%_oth%'") == []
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
    """Planted negative controls prove Rule (c) catches Python & TS exact-membership bugs cleanly."""
    for bad_py in (
        'def f(row, col):\n    return col in row["columns"].split(";")\n',
        'def f(line):\n    return "regist_tot" in line.columns.split(";")\n',
        'def f(row, col):\n    return col in [c.strip() for c in row.get("columns", "").split(";")]\n',
        'def f(row, col):\n    cols = set(row["columns"].split(";"))\n    return col in cols\n',
        (
            "def f(rows, col):\n"
            "    for row in rows:\n"
            '        cols = row["columns"].split(";")\n'
            "        if col in cols:\n"
            "            return True\n"
        ),
        (
            "def f(row, col):\n"
            "    if True:\n"
            '        cols = row["columns"].split(";")\n'
            "        if col in cols:\n"
            "            return True\n"
        ),
        (
            "def f(ctx, row, col):\n"
            "    with ctx():\n"
            '        cols = row["columns"].split(";")\n'
            "        return col in cols\n"
        ),
        (
            "def f(row, col):\n"
            '    if (cols := row["columns"].split(";")) and col in cols:\n'
            "        return True\n"
        ),
    ):
        assert find_raw_corrections_columns_membership_py(bad_py), bad_py

    for good_py in (
        'import fnmatch\ndef f(row, col):\n    return any(fnmatch.fnmatchcase(col, p) for p in row["columns"].split(";"))\n',
        'import re\ndef f(row, col):\n    for pat in row["columns"].split(";"):\n        if re.fullmatch(pat.replace("*", ".*"), col):\n            return True\n',
        # Non-split reassignment clears tracked status.
        (
            "def f(row, col):\n"
            '    cols = row["columns"].split(";")\n'
            '    cols = ["safe_a", "safe_b"]\n'
            "    return col in cols\n"
        ),
        # Nested function parameter shadows outer tracked variable.
        (
            "def outer(row):\n"
            '    cols = row["columns"].split(";")\n'
            "    def inner(cols, col):\n"
            "        return col in cols\n"
            "    return inner\n"
        ),
    ):
        assert find_raw_corrections_columns_membership_py(good_py) == [], good_py

    for bad_ts in (
        "const hit = str(line.columns).split(';').includes('regist_tot');",
        "const hit = line.columns?.split(';').includes(col);",
        "const cols = (line.columns ?? '').split(';'); if (cols.includes(col)) return true;",
        (
            "function bad(line: Row, col: string) {\n"
            "  const cols = str(line.columns)\n"
            "    .split(';')\n"
            "    .map((s) => s.trim())\n"
            "    .filter(Boolean);\n"
            "  return cols.includes(col);\n"
            "}\n"
        ),
        (
            "const hit = str(line.columns)\n"
            "  .split(';')\n"
            "  .map((s) => s.trim())\n"
            "  .includes(col);"
        ),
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
        # Cross-function reuse of the same variable name must not false-positive.
        (
            "function first(line: Row, col: string) {\n"
            "  const patterns = str(line.columns).split(';');\n"
            "  return patterns.some((p) => covers(p, col));\n"
            "}\n"
            "function second(patterns: string[], col: string) {\n"
            "  return patterns.includes(col);\n"
            "}\n"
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
