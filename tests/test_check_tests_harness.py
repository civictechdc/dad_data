"""Tests for planted-error audit-table coverage in `scripts/run_check_tests.py`."""

from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _load_harness() -> Any:
    spec = importlib.util.spec_from_file_location(
        "run_check_tests", ROOT / "scripts" / "run_check_tests.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_evaluate_audit_tables_covers_all_three_survey_audit_tables_deterministically() -> None:
    mod = _load_harness()
    r1 = mod.evaluate_audit_tables(seed=mod.DEFAULT_SEED, run_date="2026-12-28")
    r2 = mod.evaluate_audit_tables(seed=mod.DEFAULT_SEED, run_date="2026-12-28")
    r_alt = mod.evaluate_audit_tables(seed=20270101, run_date="2026-12-28")

    assert r1 == r2
    assert r1["planted"] == 22
    assert r1["caught"] == 22
    assert r1["recall"] == 1.0
    assert r1["controls"] == 6
    assert r1["false_positives"] == 0
    assert r_alt["caught"] == r_alt["planted"] == 22
    assert r_alt["false_positives"] == 0

    tables = r1["tables"]
    assert set(tables) == {
        "survey_inconsistent_numbers",
        "survey_unanswered_numbers",
        "survey_unusual_numbers",
    }
    for name, report in tables.items():
        assert report["caught"] == report["planted"], f"{name}: {report['checks']}"
        assert report["false_positives"] == 0, f"{name}: {report['control_results']}"
        assert all(report["checks"].values()), f"{name}: {report['checks']}"
        assert all(report["control_results"].values()), f"{name}: {report['control_results']}"


def test_evaluate_checks_includes_audit_table_summary_and_cli_mode(
    tmp_path: Path, capsys: Any
) -> None:
    mod = _load_harness()
    checks = mod.evaluate_checks(seed=mod.DEFAULT_SEED)
    assert checks["audit_tables_planted"] == 22
    assert checks["audit_tables_caught"] == 22
    assert checks["audit_tables_controls"] == 6
    assert checks["audit_tables_false_positives"] == 0

    csv_out = tmp_path / "audit.csv"
    rc = mod.main(
        ["--mode", "audit-tables", "--seed", str(mod.DEFAULT_SEED), "--write-csv", str(csv_out)]
    )
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["planted"] == 22
    assert parsed["caught"] == 22
    assert parsed["false_positives"] == 0

    with csv_out.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert "tables" not in rows[0]
    assert int(rows[0]["planted"]) == 22
    assert int(rows[0]["survey_inconsistent_numbers_caught"]) == 8
    assert int(rows[0]["survey_unanswered_numbers_caught"]) == 7
    assert int(rows[0]["survey_unusual_numbers_caught"]) == 7
    assert all(not v.startswith("{") for v in rows[0].values())


def test_compile_audit_sql_rewrites_nested_named_structs_and_rejects_unbalanced(
    tmp_path: Path,
) -> None:
    import duckdb
    import pytest

    from scripts.audit_table_checks import _insert_sparse, compile_audit_sql

    good = tmp_path / "good.sql"
    good.write_text(
        "-- comment mentioning named_struct('ignored', 1\n"
        "SELECT make_array({each number in timeseries: "
        "named_struct('q', '$c', 'inner', named_struct('v', CAST(coalesce(t.$c, 0) AS DOUBLE)))})",
        encoding="utf-8",
    )
    compiled = compile_audit_sql(good, ("regist_tot", "turnout_tot"))
    assert (
        "list_value({'q': 'regist_tot', 'inner': {'v': CAST(coalesce(t.regist_tot, 0) AS DOUBLE)}}"
        in compiled
    )
    assert "named_struct" not in compiled

    bad = tmp_path / "bad.sql"
    bad.write_text("SELECT named_struct('q', 'x'", encoding="utf-8")
    with pytest.raises(ValueError, match="Unbalanced named_struct"):
        compile_audit_sql(bad, ())

    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE t (id VARCHAR, a DOUBLE)")
        with pytest.raises(ValueError, match="Unknown columns for t: \\['bogus'\\]"):
            _insert_sparse(con, "t", ("r1",), ("a",), {"bogus": 1.0})
    finally:
        con.close()
