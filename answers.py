"""Build the answer tables from the SQL in `answers/`.

    uv run python answers.py [TABLE ...] [--data FOLDER] [--allow-missing]

It writes one DocSpec job, runs it, and puts the tables in `out/answers`. Without a TABLE it
builds every table that has a contract. It reads the sources that `ddk run` built in `out/data` and,
for the rest, today's published files, or the files in the --data folder.

`sources.json` lists the source files and the type of each column the SQL reads. Every source
becomes one cleaned step. Rows without a year, state or county are dropped where the source has
those columns. A missing file stops the build, unless the source says why it is `optional` or
--allow-missing is given. Its columns are then empty.

`tables/` holds one SQL file per table, or one JSON file for a table that calls a program. A table
reads sources and other tables by name.

`contracts/` holds one contract per table to publish. Its columns and primary key decide the file's
columns, types and order. When every table is built, its rules are run, and a row
that looks wrong stops the build. `checked_answers.csv` holds the reasons for rows that may stay.
Two more contracts, `numbers_by_state` and `values_by_place`, hold the rules for many tables at once.
"""

import argparse
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from email.utils import parsedate_to_datetime
import fnmatch
from functools import cache, partial
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from ddk.odcs_sql_counters import row_rule
from ddk.odcs_sql_runner import evaluate_catalog_quality
import duckdb
import httpx
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from answers_io import (
    FILES,
    HTTP_MAX_ATTEMPTS,  # noqa: F401
    HTTP_RETRY_BACKOFF,  # noqa: F401
    PUBLISHED,
    USER_AGENT,
    download_published_file,
    fetch_published_manifest,
    open_check_duckdb,
)
from answers_io import file_sha256 as _file_sha256
from answers_io import http_client as _http_client  # noqa: F401
from answers_io import sql_quote as _sql_quote

ROOT = Path(__file__).resolve().parent
HERE = ROOT / "answers"
WORK, OUT = ROOT / "work", ROOT / "out"
DOCSPEC = os.environ.get("DOCSPEC", "docspec")

SOURCES = json.loads((HERE / "sources.json").read_text())
TABLES = {path.stem: path for path in (HERE / "tables").rglob("*.*")}
CONTRACTS = {
    path.stem: path for path in sorted((HERE / "contracts").glob("*.json")) if path.stem in TABLES
}
SQL_TYPES = {
    "year": "BIGINT",
    "number": "DOUBLE",
    "flag": "BOOLEAN",
    "yes_no": "BOOLEAN",
    "date": "DATE",
}
# What says which place a row is about. The first that a table has counts.
PLACES = ("canonical_geo_id", "FIPSCode", "cd_geoid", "county_fips_2022", "State_Abbr")
LISTS_OF_MISTAKES = {
    "survey_inconsistent_numbers",
    "survey_office_comments",
    "survey_unanswered_numbers",
    "survey_unusual_numbers",
}
TIME_LIMIT = 30 * 60  # seconds. A build takes 2 to 5 minutes, but DocSpec has hung once.
UNUSED = "unused_corrections"
FINISHED = "finished.json"  # written beside the tables when all of them are built and checked
REASONS = HERE / "checked_answers.csv"
TABLE_CORRECTIONS = HERE / "assets" / "table_corrections.csv"
REASON_LISTS = ["table", "years", "state_abbr", "item"]
READ = re.compile(r"(?<!DISTINCT )\b(?:FROM|JOIN)\s+([a-z]\w*)")
_INTEGER_LITERAL = re.compile(r"-?(?:0|[1-9]\d*)")
_NUMBER_LITERAL = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?")
# Use the same single thread as DocSpec so sums and row order are reproducible.
_open_check_duckdb = partial(open_check_duckdb, HERE / "limits.json")


def yes_no(column: str, kind: pa.DataType) -> str:
    if pa.types.is_boolean(kind):
        return column
    if pa.types.is_integer(kind) or pa.types.is_floating(kind):
        return f"({column} <> 0)"
    return (
        f"CASE WHEN code({column}) IN ('true', 't', 'yes', 'y', '1') THEN true "
        f"WHEN code({column}) IN ('false', 'f', 'no', 'n', '0') THEN false END"
    )


def clean(column: str, rule: str, kind: pa.DataType) -> str:
    """The SQL that turns a source column into a standard one."""
    if rule in ("flag", "yes_no"):
        value = yes_no(column, kind)
        return f"coalesce({value}, false)" if rule == "flag" else value
    if rule in ("year", "number"):
        return f"TRY_CAST({column} AS {SQL_TYPES[rule]})"
    text = f"CAST({column} AS VARCHAR)"
    if rule == "state":
        code = f"upper(trim({text}))"
        return f"CASE WHEN regexp_like({code}, '^[A-Z]{{2}}$') THEN {code} END"
    if rule == "county":
        digits = f"regexp_replace(regexp_replace(trim({text}), '\\.0$', ''), '\\D', '', 'g')"
        padded = f"lpad({digits}, 5, '0')"
        return (
            f"CASE WHEN length({digits}) BETWEEN 4 AND 5 AND left({padded}, 2) <> '00' "
            f"THEN {padded} "
            f"WHEN length({digits}) = 10 AND right({digits}, 5) = '00000' AND left({digits}, 2) <> '00' "
            f"THEN left({digits}, 5) END"
        )
    if rule == "text":
        return f"nullif(trim({text}), '')"
    if rule == "label":
        blank = "('', 'nan', 'none', '<na>')"
        return f"CASE WHEN lower(trim({text})) NOT IN {blank} THEN trim({text}) END"
    if rule == "date":
        return f"TRY_CAST(left(trim({text}), 10) AS DATE)"
    raise ValueError(f"unknown column rule {rule!r}")


def published_year(path: Path | None) -> str:
    """The year a file was published, from the download record kept beside it."""
    record = Path(f"{path}.sha256.json")
    if not record.is_file():
        return "NULL"
    date = json.loads(record.read_text()).get("extra_meta", {}).get("raw_last_modified")
    return str(parsedate_to_datetime(date).year) if date else "NULL"


def absent_columns(name: str, schemas: list[pa.Schema]) -> list[str]:
    """Columns that no file has, unless `sources.json` says what is there when they are `missing`."""
    names = {column for schema in schemas for column in schema.names}
    specs = SOURCES[name]["columns"].items()
    return [
        column
        for column, spec in specs
        if isinstance(spec, str) or "missing" not in spec
        if names.isdisjoint([column] if isinstance(spec, str) else spec.get("from", [column]))
    ]


def source_sql(name: str, files: list[tuple[str, pa.Schema, Path]]) -> str:
    """One SELECT per file. A missing column, or a missing file, gives empty values."""
    columns = SOURCES[name]["columns"]
    selects = []
    for table, schema, path in files or [(None, pa.schema([]), None)]:
        parts = []
        for column, spec in columns.items():
            spec = {"rule": spec} if isinstance(spec, str) else spec
            if spec["rule"] == "words":
                words = [clean(f'"{c}"', "text", None) for c in spec["from"] if c in schema.names]
                parts.append(f"concat_ws(' ', {', '.join(words) or 'NULL'}) AS \"{column}\"")
                continue
            found = next((c for c in spec.get("from", [column]) if c in schema.names), None)
            empty = spec.get("missing", "false" if spec["rule"] == "flag" else "NULL")
            if empty == "year published":
                empty = published_year(path)
            value = (
                clean(f'"{found}"', spec["rule"], schema.field(found).type)
                if found
                else f"CAST({empty} AS {SQL_TYPES.get(spec['rule'], 'VARCHAR')})"
            )
            parts.append(f'{value} AS "{column}"')
        select = "SELECT " + ",\n  ".join(parts)
        selects.append(f"{select}\nFROM {table}" if table else f"{select}\nWHERE false")
    keys = [c for c in ("Year", "State_Abbr", "county_fips_2022") if c in columns]
    keep = " AND ".join(f'"{key}" IS NOT NULL' for key in SOURCES[name].get("keys", keys))
    body = "\nUNION ALL\n".join(selects)
    return f"SELECT * FROM (\n{body}\n) s WHERE {keep}" if keep else body


@cache
def _table_column_kinds(table: str) -> dict[str, str] | None:
    if table in SOURCES:
        kinds: dict[str, str] = {}
        for col, spec in SOURCES[table]["columns"].items():
            rule = spec if isinstance(spec, str) else spec["rule"]
            if rule == "year":
                kinds[col] = "integer"
            elif rule == "number":
                kinds[col] = "number"
            elif rule in ("flag", "yes_no"):
                kinds[col] = "boolean"
            else:
                kinds[col] = "string"
        return kinds
    if table in CONTRACTS:
        kinds = {}
        for prop in contract_columns(table):
            physical = prop["physicalType"]
            if physical in ("Int32", "Int64"):
                kinds[prop["name"]] = "integer"
            elif physical == "Float64":
                kinds[prop["name"]] = "number"
            elif physical == "Boolean":
                kinds[prop["name"]] = "boolean"
            else:
                kinds[prop["name"]] = "string"
        return kinds
    return None


def _column_kind(table: str, column: str) -> str | None:
    kinds = _table_column_kinds(table)
    if kinds is None:
        return None
    if column not in kinds:
        raise ValueError(f"table_corrections.csv names unknown column {column!r} on {table}")
    return kinds[column]


def literal(value: str, kind: str | None = None) -> str:
    """The SQL for a value in `table_corrections.csv`. Empty means there is no value."""
    if value == "":
        return "NULL"
    if kind == "string":
        return "'" + value.replace("'", "''") + "'"
    if kind == "boolean":
        if value in ("true", "false"):
            return value
        raise ValueError(f"invalid boolean literal {value!r}")
    if kind == "integer":
        if _INTEGER_LITERAL.fullmatch(value):
            return value
        raise ValueError(f"invalid integer literal {value!r}")
    if kind == "number":
        if _NUMBER_LITERAL.fullmatch(value):
            return value
        raise ValueError(f"invalid numeric literal {value!r}")
    if kind is not None:
        raise ValueError(f"unknown literal kind {kind!r}")
    if value in ("true", "false") or _NUMBER_LITERAL.fullmatch(value):
        return value
    return "'" + value.replace("'", "''") + "'"


@cache
def source_sha256_pin(name: str) -> str | None:
    """The pinned SHA-256 declared in `sources/<name>.json`, if present."""
    path = ROOT / "sources" / f"{name}.json"
    if not path.is_file():
        return None
    for server in json.loads(path.read_text()).get("servers", []):
        for prop in server.get("customProperties", []):
            if (
                prop.get("vendor") == "ddk"
                and prop.get("property") == "read"
                and (digest := prop.get("value", {}).get("sha256"))
            ):
                return str(digest)
    return None


@cache
def corrections(name: str) -> list[tuple[str, dict[str, str], str]]:
    """What `table_corrections.csv` fixes in a table: the wrong rows, the new values, the line.

    A line for several years or states gives one fix for each, so that each is checked for use.
    """
    lines = pd.read_csv(TABLE_CORRECTIONS, dtype=str, keep_default_na=False)
    if unknown := set(lines["table"]) - SOURCES.keys() - TABLES.keys():
        raise ValueError(f"table_corrections.csv names unknown tables: {sorted(unknown)}")
    fixes = []
    for line in lines[lines["table"] == name].itertuples():
        columns = line.column.split(";")
        was, value = line.was.split(";"), line.value.split(";")
        held = []
        for c, v in zip(columns, was, strict=True):
            if v.startswith("sha256:"):
                expected = v.removeprefix("sha256:")
                pinned = source_sha256_pin(name)
                if pinned != expected:
                    raise ValueError(
                        f"table_corrections.csv hash mismatch for {name}: expected {expected}, pinned {pinned}"
                    )
                held.append(f'"{c}" IS NOT NULL')
            else:
                held.append(f'"{c}" IS NOT DISTINCT FROM {literal(v, _column_kind(name, c))}')
        new = {c: literal(v, _column_kind(name, c)) for c, v in zip(columns, value, strict=True)}
        keys = [key.split("=") for key in line.key.split(";")]
        for values in product(*(listed.split("|") for _, listed in keys)):
            row = list(zip((column for column, _ in keys), values, strict=True))
            wrong = [f'"{c}" = {literal(v, _column_kind(name, c))}' for c, v in row] + held
            place = ";".join(f"{c}={v}" for c, v in row)
            fixes.append((" AND ".join(wrong), new, f"{place} {line.column}"))
    return fixes


def corrected(name: str) -> str:
    """The SQL that puts the values from `table_corrections.csv` in a table."""
    changes = {}
    for wrong, new, _ in corrections(name):
        for column, value in new.items():
            changes.setdefault(column, []).append(f"WHEN {wrong} THEN {value}")
    values = [f'CASE {" ".join(w)} ELSE "{c}" END AS "{c}"' for c, w in changes.items()]
    columns = ", ".join(f'"{column}"' for column in changes)
    return f"SELECT * EXCEPT ({columns}), {', '.join(values)} FROM uncorrected_{name}"


def unused_corrections(names: list[str]) -> str:
    """The SQL for the lines of `table_corrections.csv` that no row needs any more."""
    lines = [
        f"SELECT {literal(f'{name} {line}', 'string')} AS line WHERE NOT EXISTS "
        f"(SELECT 1 FROM uncorrected_{name} WHERE {wrong})"
        for name in names
        for wrong, _, line in corrections(name)
    ]
    return "\nUNION ALL\n".join(lines)


def matches(path: Path, pattern: str) -> bool:
    return fnmatch.fnmatch(f"/{path.as_posix().lower()}", f"*/{pattern}")


def newest(source: dict, paths: list[Path]) -> list[Path]:
    """The last file, by name, for the first pattern that matches, or all of them."""
    skip = source.get("except", [])
    for pattern in source.get("files", []):
        found = [
            path
            for path in paths
            if matches(path, pattern) and not any(matches(path, bad) for bad in skip)
        ]
        if found:
            found.sort(key=lambda path: (path.name.lower(), path.as_posix()))
            return found if source.get("all") else found[-1:]
    return []


def source_files(name: str, data: Path) -> list[Path]:
    source = SOURCES[name]
    if "path" in source:
        path = data / source["path"]
        return [path] if path.is_file() else []
    return newest(source, data_files(data))


def asset_file(
    name: str,
    work: Path,
    *,
    assets_dir: Path | None = None,
    sources: Mapping[str, Mapping] | None = None,
) -> Path:
    """A reference list kept as CSV under `answers/assets/`, copied to Parquet for DocSpec."""
    src_map = SOURCES if sources is None else sources
    base_dir = (HERE / "assets") if assets_dir is None else assets_dir
    path, asset = work / f"{name}.parquet", base_dir / src_map[name]["asset"]
    if not asset.is_file():
        raise FileNotFoundError(f"missing local asset for {name}: {asset}")
    with asset.open(encoding="utf-8") as file:
        pq.write_table(pa.Table.from_pandas(pd.read_csv(file, dtype=str)), path)
    return path


@cache
def data_files(data: Path) -> list[Path]:
    return [
        path
        for folder in ("external", "enriched")
        for path in sorted((data / folder).rglob("*.parquet"))
        if not path.name.startswith("mart_")
        and not any(part.startswith(".") for part in path.relative_to(data).parts)
    ]


def expand(sql: str) -> str:
    """`{each RULE in SOURCE: text}` repeats the text for each column with that rule."""

    def repeat(match: re.Match) -> str:
        rule, source, text = match.groups()
        names = [
            c
            for c, spec in SOURCES[source]["columns"].items()
            if (spec if isinstance(spec, str) else spec["rule"]) == rule
        ]
        if not names:
            raise ValueError(f"no {rule!r} columns in {source!r}")
        return ", ".join(text.replace("$c", name) for name in names)

    return re.sub(r"\{each (\w+) in (\w+): (.*?)\}", repeat, sql, flags=re.DOTALL)


def table_step(name: str) -> tuple[dict, list[str]]:
    """A table's job step, and each name it reads, once per use."""
    path = TABLES[name]
    if path.suffix == ".sql":
        sql = expand(path.read_text())
        # Skip names the query defines itself.
        own = set(re.findall(r"\b([a-z]\w*)\s+AS\s*\(", sql))
        return {"name": name, "sql": sql}, [read for read in READ.findall(sql) if read not in own]
    call = json.loads(path.read_text())
    call["inputs"] = {key: expand(sql) for key, sql in call["inputs"].items()}
    reads = [found for sql in call["inputs"].values() for found in READ.findall(sql)]
    return {"name": name, "function": call}, reads


PHYSICAL_TO_SQL = {
    "Int32": "INT",
    "Int64": "BIGINT",
    "Float64": "DOUBLE",
    "Boolean": "BOOLEAN",
    "Utf8": "VARCHAR",
}


def contract_path(name: str) -> Path:
    """Where a table's contract is: with the answer tables, or with the sources that ddk reads."""
    built = HERE / "contracts" / f"{name}.json"
    return built if built.exists() else ROOT / "sources" / built.name


def contract_columns(name: str) -> list[dict]:
    """The columns in a table's contract, each with the shared definition that it links to."""
    path = contract_path(name)
    columns = json.loads(path.read_text())["schema"][0]["properties"]
    for column in columns:
        for link in column.get("authoritativeDefinitions", []):
            shared = json.loads((path.parent / link["url"]).read_text())
            column |= shared | column
    return columns


def output(name: str, folder: Path, declared: list[dict]) -> dict:
    columns = []
    for column in declared:
        value = f'CAST("{column["name"]}" AS {PHYSICAL_TO_SQL[column["physicalType"]]})'
        # Without `steady`, adding the same rows in another order changes the last digits.
        value = f"steady({value})" if column["physicalType"] == "Float64" else value
        columns.append(f'{value} AS "{column["name"]}"')
    key = sorted(
        (column for column in declared if column.get("primaryKey")),
        key=lambda column: column["primaryKeyPosition"],
    )
    # DocSpec lowercases the names it sorts by, so sort by lowercase copies.
    order = [f'"{column["name"]}" AS sort_{i}' for i, column in enumerate(key)]
    return {
        "name": name,
        "path": str((folder / f"{name}.parquet").resolve()),
        "sql": f"SELECT {', '.join(columns + order)} FROM {name}",
        "settings": {
            "profile": "whole",
            "row_group_rows": 65536,
            "order_by": [f"sort_{i}" for i in range(len(order))],
            "columns": [column["name"] for column in declared],
            "dictionary_columns": [],
            "delta_columns": [],
            "key_column": None,
            "created_by": "dad_data",
            "footer_limit": 1 << 20,
        },
    }


def job(
    data: Path | None,
    folder: Path,
    work: Path,
    names: list[str],
    files=source_files,
    allow_missing: bool = False,
) -> dict:
    """`files` finds a source's files, so a check can supply its own."""
    if both := SOURCES.keys() & TABLES.keys():
        raise ValueError(f"both a source and a table: {', '.join(sorted(both))}")
    folder.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    inputs, steps, done, uses, missing, absent = [], [], set(), Counter(), [], []

    def add(name: str, above: tuple[str, ...] = ()) -> None:
        if name in done:
            return
        if name in above:
            raise ValueError(f"tables read each other in a loop: {' > '.join((*above, name))}")
        if name in SOURCES:
            found = []
            if "asset" in SOURCES[name]:
                paths = [asset_file(name, work)]
            else:
                paths = files(name, data)
            for i, path in enumerate(paths):
                inputs.append(
                    {"kind": "parquet", "name": f"{name}_file_{i}", "path": str(path.resolve())}
                )
                found.append((f"{name}_file_{i}", pq.read_schema(path), path))
            if not found:
                missing.append(name)
            elif lacks := absent_columns(name, [schema for _, schema, _ in found]):
                absent.append(f"{name} ({', '.join(lacks)})")
            step = {"name": name, "sql": source_sql(name, found)}
        elif name in TABLES:
            step, reads = table_step(name)
            uses.update(reads)
            for read in sorted(set(reads)):
                add(read, (*above, name))
        else:
            raise ValueError(
                f"{above[-1] if above else 'the request'} reads unknown table {name!r}"
            )
        if corrections(name):
            steps.append({**step, "name": f"uncorrected_{name}", "materialize": True})
            step = {"name": name, "sql": corrected(name)}
        steps.append(step)
        done.add(name)

    for name in names:
        add(name)
    if absent:
        raise ValueError(f"no file has these columns, were they renamed? {'; '.join(absent)}")
    needed = [name for name in missing if "optional" not in SOURCES[name]]
    if needed and not allow_missing:
        wanted = [
            f"{name} ({SOURCES[name].get('files') or SOURCES[name]['path']})" for name in needed
        ]
        raise FileNotFoundError("no file for " + ", ".join(sorted(wanted)))
    if missing:
        print("empty, since the file is missing:", *sorted(missing), file=sys.stderr)
    # A step is worked out again each time it is read, so keep the result of those read twice.
    for step in steps:
        reads = uses[step["name"]] + (step["name"] in names)
        if step["name"] in TABLES and "sql" in step and reads > 1:
            step["materialize"] = True
    outputs = [output(name, folder, contract_columns(name)) for name in names]
    if fixed := [name for name in done if corrections(name) and name not in missing]:
        steps.append({"name": UNUSED, "sql": unused_corrections(sorted(fixed))})
        line = {"name": "line", "physicalType": "Utf8", "primaryKey": True, "primaryKeyPosition": 1}
        outputs.append(output(UNUSED, work, [line]))
    return {
        "id": "answers",
        "scratch": str(work.resolve()),
        "functions": [{"path": str(ROOT / "functions")}],
        "inputs": inputs,
        "steps": steps,
        "outputs": outputs,
    }


def _fetch_published_manifest(
    client: httpx.Client | None = None, *, sleep: Callable[[float], None] = time.sleep
) -> dict:
    """Resolve `current.json` -> `release.manifest.json` using a pooled client with retry."""
    return fetch_published_manifest(
        published_url=PUBLISHED, user_agent=USER_AGENT, client=client, sleep=sleep
    )


@cache
def published_manifest() -> dict:
    """Resolve `current.json` -> `release.manifest.json` from the live catalog."""
    return _fetch_published_manifest()


@cache
def published_members() -> dict[Path, dict]:
    """Map relative published Parquet paths to their manifest member metadata (url, sha256)."""
    prefix = f"{FILES}/"
    members: dict[Path, dict] = {}
    for table in published_manifest().get("logical_tables", []):
        for member in table.get("members", []):
            url = member.get("url", "")
            if url.startswith(prefix) and url.endswith(".parquet"):
                members[Path(url.removeprefix(prefix))] = member
    return members


@cache
def published_files() -> list[Path]:
    """The tables in today's public catalog, as paths in the published data folder."""
    return sorted(published_members())


def published(
    name: Path,
    *,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    work_dir: Path | None = None,
    members: Mapping[Path, Mapping] | None = None,
    mkstemp: Callable[..., tuple[int, str]] = tempfile.mkstemp,
) -> Path:
    """Today's published copy of a table, verified against the release manifest sha256."""
    return download_published_file(
        name,
        members=published_members() if members is None else members,
        work_dir=WORK if work_dir is None else work_dir,
        files_url=FILES,
        user_agent=USER_AGENT,
        client=client,
        sleep=sleep,
        mkstemp=mkstemp,
    )


def find_files(name: str, folder: Path | None) -> list[Path]:
    """The table that `ddk run` built, or else the source's file in `folder` or in the catalog."""
    if failed := newest(SOURCES[name], sorted((OUT / "failed").glob("*.parquet"))):
        raise ValueError(
            f"{failed[-1]} failed its checks. Correct it, or delete it to use another."
        )
    built = newest(SOURCES[name], sorted((OUT / "data").glob("*.parquet")))
    if built or folder:
        return built or source_files(name, folder)
    # A release keeps a changed file under a new folder, with the same name.
    named = {"files": [Path(SOURCES[name]["path"]).name]} if "path" in SOURCES[name] else {}
    today = newest(SOURCES[name] | named, published_files())
    return [published(found) for found in today]


def given_reasons(path: Path | None = None) -> pd.DataFrame:
    """`checked_answers.csv` with a row for each table, year, state and item that a line lists."""
    reasons = pd.read_csv(path or REASONS, dtype=str, keep_default_na=False)
    reasons["line"] = reasons.index + 2
    for column in REASON_LISTS:
        reasons[column] = reasons[column].str.split()
        reasons = reasons.explode(column)
    return reasons


def _state_measure_sql(column: dict) -> str:
    col = column["name"]
    if column["physicalType"] not in ("Utf8", "Boolean"):
        num = f'CAST("{col}" AS DOUBLE)'
        agg = f"'total': sum({num}), 'largest': max(abs({num}))"
    else:
        agg = "'total': CAST(NULL AS DOUBLE), 'largest': CAST(NULL AS DOUBLE)"
    return f"{{'item': '{col}', 'filled': count(\"{col}\"), {agg}}}"


def _place_measure_sql(column: dict) -> str:
    col = column["name"]
    val = f'"{col}"'
    if column["physicalType"] not in ("Utf8", "Boolean"):
        val = f"CAST({val} AS DOUBLE)"
    return f"{{'item': '{col}', 'value': CAST({val} AS VARCHAR)}}"


def write_check_tables(
    con: duckdb.DuckDBPyConnection,
    folder: Path,
    *,
    tables: Mapping[str, list[dict]] | None = None,
) -> None:
    """Two tables only for the rules, made by turning columns into rows.

    `numbers_by_state` adds up every column of the tables with years, by state. `values_by_place`
    holds the columns that two of them share. `elections_ago` is 0 for the newest year that has at
    least half as many rows as the fullest one, 1 for the year before it, and -1 for a later year.
    A list of mistakes has no row for a state without any, so `LISTS_OF_MISTAKES` aren't in them.
    """
    source_tables = (
        {name: contract_columns(name) for name in CONTRACTS if name not in LISTS_OF_MISTAKES}
        if tables is None
        else {name: cols for name, cols in tables.items() if name not in LISTS_OF_MISTAKES}
    )
    tables = {
        name: cols for name, cols in source_tables.items() if any(c["name"] == "Year" for c in cols)
    }
    uses = Counter(column["name"] for columns in tables.values() for column in columns)
    by_state, by_place, created_temp = [], [], []
    try:
        for table, columns in tables.items():
            names = [column["name"] for column in columns]
            place = next(name for name in PLACES if name in names)
            head = {"Year", "State_Abbr", place, "eavs_row_id"}
            parts = [
                f'"{c["name"]}"' for c in columns if c.get("primaryKey") and c["name"] not in head
            ]
            state = "" if "State_Abbr" in names else ', dim_county_2022."State_Abbr"'
            joined = (
                "" if "State_Abbr" in names else "JOIN dim_county_2022 USING (county_fips_2022)"
            )
            con.execute(f"""
                CREATE TEMP TABLE dated_{table} AS
                WITH years AS (SELECT "Year", count(*) AS n FROM {table} GROUP BY 1),
                full_years AS (
                  SELECT "Year", row_number() OVER (ORDER BY "Year" DESC) - 1 AS elections_ago
                  FROM years WHERE n * 2 >= (SELECT max(n) FROM years)
                )
                SELECT {table}.*, coalesce(
                  elections_ago, CASE WHEN "Year" > (SELECT max("Year") FROM full_years) THEN -1 END
                ) AS elections_ago{state}
                FROM {table} LEFT JOIN full_years USING ("Year") {joined}
            """)
            created_temp.append(f"dated_{table}")
            measures = [c for c in columns if c["name"] not in head and not c.get("primaryKey")]
            # A table that shares no column gives its first, so that the rules see its places.
            compared = [c for c in measures if uses[c["name"]] > 1] or measures[:1]
            if measures:
                items = ", ".join(_state_measure_sql(c) for c in measures)
                by_state.append(
                    f'SELECT \'{table}\' AS "table", "Year", elections_ago, "State_Abbr", '
                    f"__chk_m.item, __chk_rows AS rows, __chk_m.filled, __chk_m.total, __chk_m.largest "
                    f'FROM (SELECT "Year", elections_ago, "State_Abbr", count(*) AS __chk_rows, '
                    f'[{items}] AS __chk_items FROM dated_{table} WHERE "State_Abbr" IS NOT NULL '
                    f'GROUP BY "Year", elections_ago, "State_Abbr"), UNNEST(__chk_items) AS __chk_u(__chk_m)'
                )
            if compared:
                part_args = ", ".join(parts) or "''"
                items = ", ".join(_place_measure_sql(c) for c in compared)
                by_place.append(
                    f'SELECT \'{table}\' AS "table", "Year", elections_ago, "State_Abbr", '
                    f"'{place}' AS place_kind, __chk_place AS place, __chk_part AS part, "
                    f"__chk_m.item, __chk_m.value FROM ("
                    f'SELECT "Year", elections_ago, "State_Abbr", "{place}" AS __chk_place, '
                    f"concat_ws(' ', {part_args}) AS __chk_part, [{items}] AS __chk_items "
                    f'FROM dated_{table} WHERE "State_Abbr" IS NOT NULL), '
                    f"UNNEST(__chk_items) AS __chk_u(__chk_m)"
                )
        for name, selects in {"numbers_by_state": by_state, "values_by_place": by_place}.items():
            con.execute(
                f"COPY ({' UNION ALL '.join(selects)}) TO {_sql_quote(f'{folder / name}.parquet')}"
            )
    finally:
        for temp_name in created_temp:
            con.execute(f"DROP TABLE IF EXISTS {temp_name}")


def recipe() -> str:
    """A checksum of everything here that decides the numbers in the tables."""
    folders = (
        HERE / "tables",
        HERE / "assets",
        HERE / "contracts",
        ROOT / "functions",
        ROOT / "shared",
        ROOT / "sources",
    )
    files = [
        ROOT / "answers.py",
        ROOT / "answers_io.py",
        ROOT / "answers.ddk.json",
        HERE / "limits.json",
        ROOT / "read.py",
        ROOT / "uv.lock",
        HERE / "sources.json",
    ]
    files += [path for folder in folders for path in folder.rglob("*") if path.suffix != ".pyc"]
    digest = sha256()
    for path in sorted(path for path in files if path.is_file()):
        digest.update(f"{path.relative_to(ROOT).as_posix()} ".encode() + path.read_bytes())
    return digest.hexdigest()


def finished(
    folder: Path,
    *,
    contracts: Iterable[str] | None = None,
    recipe_fn: Callable[[], str] = recipe,
) -> dict:
    """What a finished build is made of: how it was made, and the checksum of each table."""
    names = CONTRACTS if contracts is None else contracts
    tables = {n: _file_sha256(folder / f"{n}.parquet") for n in names}
    return {"recipe": recipe_fn(), "tables": tables}


def _hash_input_paths(paths: list[Path]) -> dict[str, str]:
    unique = list(dict.fromkeys(path.resolve() for path in paths))
    counts = Counter(path.name for path in unique)
    return {
        (f"{path.parent.name}/{path.name}" if counts[path.name] > 1 else path.name): _file_sha256(
            path
        )
        for path in unique
    }


def _non_asset_input_paths(planned: dict) -> list[Path]:
    non_asset = {name for name, source in SOURCES.items() if "asset" not in source}
    paths: list[Path] = []
    for table in planned["inputs"]:
        match = re.fullmatch(r"(.+)_file_\d+", table["name"])
        if match and match.group(1) in non_asset:
            paths.append(Path(table["path"]))
    return paths


def _source_contract_stems() -> set[str]:
    return {path.stem for path in (ROOT / "sources").glob("*.json")}


def _is_local_built_input(path: Path, resolved_built: Path | None, stems: set[str]) -> bool:
    return (
        resolved_built is not None
        and path.resolve().is_relative_to(resolved_built)
        and path.stem in stems
    )


def files_read(
    planned: dict, *, built_dir: Path | None = None, source_stems: set[str] | None = None
) -> dict[str, str]:
    """The checksum of every non-asset input Parquet file not built from a local source contract."""
    resolved_built = built_dir.resolve() if built_dir is not None else None
    stems = _source_contract_stems() if source_stems is None else source_stems
    paths = [
        path
        for path in _non_asset_input_paths(planned)
        if not _is_local_built_input(path, resolved_built, stems)
    ]
    return _hash_input_paths(paths)


def files_built(
    planned: dict, *, built_dir: Path, source_stems: set[str] | None = None
) -> dict[str, str]:
    """The checksum of every local `ddk run` input Parquet built in `built_dir` from `sources/`."""
    resolved_built = built_dir.resolve()
    stems = _source_contract_stems() if source_stems is None else source_stems
    paths = [
        path
        for path in _non_asset_input_paths(planned)
        if _is_local_built_input(path, resolved_built, stems)
    ]
    return _hash_input_paths(paths)


def unused_reasons(
    con: duckdb.DuckDBPyConnection,
    rules: list[tuple[str, str]],
    *,
    reasons: pd.DataFrame | None = None,
) -> list[str]:
    """Match each expanded exemption against the rows found with all exemptions disabled."""
    reasons = given_reasons() if reasons is None else reasons
    con.execute("CREATE OR REPLACE VIEW checked_answers AS SELECT * FROM reasons WHERE false")
    unused = reasons
    if rules:
        named = " UNION ALL ".join(
            f"""SELECT {_sql_quote(rule)} AS rule, "table", "Year", "State_Abbr", item FROM ({rows}) r"""
            for rule, rows in rules
        )
        unused = con.execute(f"""
            SELECT r.line, r.rule, r."table", r.years, r.state_abbr, r.item
            FROM reasons r ANTI JOIN ({named}) n ON r.rule = n.rule
              AND r."table" IN (n."table", 'all') AND r.years IN (CAST(n."Year" AS VARCHAR), 'all')
              AND r.state_abbr IN (n."State_Abbr", 'all') AND r.item IN (n.item, 'all')
        """).df()
    # Keep the short warning for a single list. Crossed lists need the whole combination.
    counts = reasons.groupby("line")[REASON_LISTS].nunique()
    lines = []
    for line, group in unused.groupby("line"):
        prefix = f"checked_answers.csv line {line}: nothing needs"
        lists = [c for c in REASON_LISTS if counts.at[line, c] > 1]
        if len(lists) > 1:
            keys = group[["rule", *REASON_LISTS]].itertuples(index=False, name=None)
            lines.extend(f"{prefix} {' '.join(key)}" for key in sorted(set(keys)))
        else:
            for column in lists or REASON_LISTS:
                lines.extend(f"{prefix} {word} in {column}" for word in sorted(set(group[column])))
    return lines


def empty_tables(folder: Path, names: Iterable[str] | None = None) -> list[str]:
    """Contract tables that built with zero rows."""
    target = CONTRACTS if names is None else names
    return [name for name in target if pq.read_metadata(folder / f"{name}.parquet").num_rows == 0]


def without_files(planned: dict) -> set[str]:
    """The tables of a build that read a source without a file, themselves or through a table."""
    given = {re.sub(r"_file_\d+$", "", table["name"]) for table in planned["inputs"]}
    found = {name for name in SOURCES.keys() - given if "optional" not in SOURCES[name]}
    for name in (step["name"] for step in planned["steps"]):  # each one after those it reads
        if name in TABLES and not found.isdisjoint(table_step(name)[1]):
            found.add(name)
    return found & TABLES.keys()


def wrong_rows(folder: Path, some_missing: bool = False) -> list[str]:
    """What the rules in `answers/contracts` find in the finished tables, one line each.

    With `some_missing`, many rows look wrong only because a file was left out. Then every row is
    named, so that two builds can be compared, and no reason counts as unused.
    """
    with _open_check_duckdb() as con:
        for name in CONTRACTS:
            con.read_parquet(str(folder / f"{name}.parquet")).create_view(name)
        reasons = given_reasons()
        reasons.to_parquet(folder / "checked_answers.parquet", index=False)
        write_check_tables(con, folder)
        contracts = json.loads((ROOT / "answers.ddk.json").read_text())["artifacts"]
        datasets, files = [], {}
        for alias, artifact in contracts.items():
            name = Path(artifact["path"]).stem
            schema = json.loads((ROOT / artifact["path"]).read_text())["schema"][0]
            datasets.append({**schema, "properties": contract_columns(name), "alias": alias})
            files[alias] = folder / f"{name}.parquet"
            if name not in CONTRACTS:
                con.read_parquet(str(files[alias])).create_view(name)
        report = evaluate_catalog_quality(
            {"datasets": datasets}, parquet_map=files, include_join_metrics=False
        )
        if report["unmapped_count"]:
            raise ValueError(f"DDK can't run {report['unmapped_count']} of the rules")
        listed = {
            (dataset["alias"], rule["id"]): found["rows"].replace("${object}", dataset["name"])
            for dataset in datasets
            for rule in dataset.get("quality", [])
            if (found := row_rule(rule))
        }
        lines = []
        for found in report["violations"]:
            lines.append(f"{found['table_name']}.{found['rule_id']} ({found['observed']})")
            if rows := listed.get((found["alias"], found["rule_id"])):
                limit = "" if some_missing else "LIMIT 20"
                result = con.sql(f"SELECT * FROM ({rows}) r ORDER BY ALL {limit}")
                for row in result.fetchall():
                    pairs = zip(result.columns, row, strict=True)
                    lines.append("  " + ", ".join(f"{name} {value}" for name, value in pairs))
        if some_missing:
            return lines
        answered = [(rule, rows) for (_, rule), rows in listed.items() if "checked_answers" in rows]
        return lines + unused_reasons(con, answered, reasons=reasons)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("tables", nargs="*", help="every table, if left out")
    parser.add_argument(
        "--data", type=Path, help="a folder with the sources that ddk run doesn't build"
    )
    parser.add_argument("--allow-missing", action="store_true", help="leave out missing files")
    args = parser.parse_args()
    names, folder, scratch = args.tables or list(CONTRACTS), OUT / "answers", WORK / "answers"
    spec, record = scratch / "job.json", folder / FINISHED
    record.unlink(missing_ok=True)
    made_by = recipe()  # before the build, so an edit made during it doesn't count
    planned = job(args.data, folder, scratch, names, find_files, args.allow_missing)
    spec.write_text(json.dumps(planned, indent=1))
    for table in planned["outputs"]:
        Path(table["path"]).unlink(missing_ok=True)
    unused_path = scratch / f"{UNUSED}.parquet"
    unused_path.unlink(missing_ok=True)
    command = [DOCSPEC, "--limits", str(HERE / "limits.json"), "job", "--spec", str(spec)]
    try:
        done = subprocess.run(
            command, check=False, cwd=ROOT, capture_output=True, text=True, timeout=TIME_LIMIT
        )
    except subprocess.TimeoutExpired:
        sys.exit(f"DocSpec was stopped after {TIME_LIMIT // 60} minutes. Run it again.")
    if done.returncode:
        found = re.search(r'"message": (".*")', done.stdout)
        reason = json.loads(found[1]) if found else done.stderr[-3000:] + done.stdout[-3000:]
        sys.exit(f"DocSpec failed on {spec}\n{reason}")
    (scratch / "result.json").write_text(done.stdout)
    print(f"Built {len(names)} tables in {folder}.")
    if set(names) != set(CONTRACTS):
        print("The rules run only when every table is built.")
        return
    empty = empty_tables(folder, names)
    if empty and not args.allow_missing:
        sys.exit(f"Full build produced 0 rows for: {', '.join(empty)}")
    if args.allow_missing:  # `scripts/new_wrong_rows.py` reads these lines
        print("Tables with rows:", *(name for name in names if name not in empty))
        lacking = without_files(planned)
        print("Empty, since a file is missing:", *(name for name in empty if name in lacking))
        partly = (name for name in names if name in lacking and name not in empty)
        print("Built without a file:", *partly)
    has_unused = any(table["name"] == UNUSED for table in planned["outputs"])
    unused = pq.read_table(unused_path)["line"].to_pylist() if has_unused else []
    found = wrong_rows(folder, args.allow_missing)
    if not args.allow_missing:
        found += [f"table_corrections.csv: nothing needs {line}" for line in unused]
    if found:
        print("\nThese rows look wrong:", *found, sep="\n")
        # Numbers that need a missing file are empty, which can look wrong.
        if not args.allow_missing:
            sys.exit("Correct each one, or give the reason in answers/checked_answers.csv.")
    if not args.allow_missing:
        built_dir = OUT / "data"
        made = finished(folder) | {
            "recipe": made_by,
            "read": files_read(planned, built_dir=built_dir),
            "built": files_built(planned, built_dir=built_dir),
        }
        record.write_text(json.dumps(made, indent=1))


if __name__ == "__main__":
    main()
