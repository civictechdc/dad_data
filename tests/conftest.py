"""Builds answer tables from made-up rows, in the build's own engine and in DuckDB."""

from pathlib import Path
import shutil

import duckdb
import pyarrow as pa
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import add_functions, duck_sql

import answers

KINDS = {"year": pa.int64(), "number": pa.float64(), "flag": pa.bool_()}
FUNCTIONS = (
    "code",
    "election_kind",
    "enough_voters",
    "enough_left_over",
    "enough_for_each",
    "share",
    "sort_key",
    "unless",
)
KEYS = ["Year", "county_fips_2022"]


def source(name: str, rows: list[dict]) -> pa.Table:
    """A source as the build reads it: every column that it declares, with the ones left out empty."""
    kinds = answers.SOURCES[name]["columns"]
    assert all(row.keys() <= kinds.keys() for row in rows)
    rule = {c: kind["rule"] if isinstance(kind, dict) else kind for c, kind in kinds.items()}
    fields = [(c, KINDS.get(kind, pa.string())) for c, kind in rule.items()]
    return pa.Table.from_pylist(rows, schema=pa.schema(fields))


def duck(given: dict[str, pa.Table]) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"threads": 1})
    con.execute("""CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b),
        (a, b, c) AS regexp_matches(a, b, c)""")
    add_functions(con, *FUNCTIONS)
    for name, table in given.items():
        con.register(name, table)
    return con


@pytest.fixture(params=["docspec", "duckdb"])
def build(request, tmp_path: Path):
    """Builds answer tables in order, each from the given ones and those before it. Returns the last one's rows."""

    def in_docspec(tables: list[str], given: dict[str, pa.Table], columns: list[str]) -> list[dict]:
        if shutil.which(answers.DOCSPEC) is None:
            pytest.skip("docspec binary not available")
        steps = [{"name": t, "sql": answers.table_step(t)[0]["sql"]} for t in tables]
        return _run_docspec(tmp_path, given, steps, [(tables[-1], columns, KEYS)])[tables[-1]]

    def in_duckdb(tables: list[str], given: dict[str, pa.Table], columns: list[str]) -> list[dict]:
        con = duck(given)
        for name in tables:
            con.execute(f"CREATE TABLE {name} AS {duck_sql(name)}")
        chosen = ", ".join(f'"{c}"' for c in columns)
        found = con.execute(f"SELECT {chosen} FROM {tables[-1]} ORDER BY {', '.join(KEYS)}")
        return found.to_arrow_table().to_pylist()

    return {"docspec": in_docspec, "duckdb": in_duckdb}[request.param]
