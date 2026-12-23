"""Build the tables described in `sources/`, check them, and write their catalog.

    uv run python build.py [TABLE ...] [--refresh] [--answers TABLE ...] [--check]

One JSON contract describes each source: where its files are, how to open them, and each column's
meaning and SQL. DocSpec does all the calculating. DDK checks the contracts and writes the catalog.

--refresh downloads the files again. --answers also builds tables from the SQL that is still in
eavs_clc, reading the sources built here and, for the rest, today's published files. --check only
checks the contracts and writes the catalog.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from ddk.odcs_sql_counters import compile_odcs_quality_counters
import httpx

import read

HERE = Path(__file__).resolve().parent
WORK, OUT = HERE / "work", HERE / "out"
DATA = OUT / "external"
DOCSPEC = os.environ.get("DOCSPEC", "docspec")
PUBLISHED = "https://ddk.spicygov.ai/api/catalogs/eavs-clc"
EAVS = ("https://github.com/mikewolfd/eavs_clc", "36a2b56")
SQL_TYPES = {"Utf8": "VARCHAR", "Int64": "BIGINT", "Float64": "DOUBLE", "Boolean": "BOOLEAN"}
# How a column is read when its contract gives no SQL: from the raw column of the same name.
BY_TYPE = {"string": "{}", "integer": "whole({})", "number": "number({})", "boolean": "yes({})"}
COUNTY = """LEFT JOIN counties county
  ON county.state = '{state}' AND county.county_key = county_key(raw.{name})"""


def setting(item: dict, name: str) -> dict:
    """This project's own setting on a part of a contract."""
    for entry in item.get("customProperties", []):
        if (entry.get("vendor"), entry["property"]) == ("dad_data", name):
            return entry["value"]
    return {}


def columns(contract: dict) -> list[dict]:
    """The contract's columns. A column's own words win over those of its shared definition."""
    found = []
    for column in contract["schema"][0]["properties"]:
        for link in column.get("authoritativeDefinitions", []):
            if link["type"] == "definition":
                shared = json.loads((HERE / "sources" / link["url"]).read_text())
                column = shared | column
        found.append(column)
    return found


def select(name: str, contract: dict, files: int) -> str:
    """The SQL that turns a source's raw text into its table."""
    rows = setting(contract["schema"][0], "rows")
    parts = []
    for column in columns(contract):
        sql = column.get("transformLogic")
        if not sql:
            sql = BY_TYPE[column["logicalType"]].format(f"raw.{column['name'].lower()}")
        parts.append(f'CAST({sql} AS {SQL_TYPES[column["physicalType"]]}) AS "{column["name"]}"')
    raw = "\nUNION ALL ".join(f"SELECT * FROM {name}_raw_{i}" for i in range(files))
    query = f"SELECT {',\n  '.join(parts)}\nFROM ({raw}) raw"
    if "county" in rows:
        query += "\n" + COUNTY.format(**rows["county"])
    if "where" in rows:
        query += f"\nWHERE {rows['where']}"
    if rows.get("group"):
        query += "\nGROUP BY ALL"
    return query


def checks(name: str, contract: dict) -> dict:
    """The contract's own rules as queries that count the rows breaking them. DDK writes them."""
    table = contract["schema"][0] | {"properties": columns(contract)}
    found = compile_odcs_quality_counters(table, name, table_schema=None)
    if found["unmapped"]:
        sys.exit(f"{name}: DDK can't check {found['unmapped']}")
    found["queries"].append({"name": f"rows_{name}", "sql": f"SELECT count(*) AS n FROM {name}"})
    return found


def broken_rules(name: str, rules: list[dict], results: dict[str, dict]) -> list[str]:
    counts = [(rule, results[rule["query"]]) for rule in rules]
    counts = [
        (rule, row[rule["column"]] if rule["column"] else next(iter(row.values())))
        for rule, row in counts
    ]
    broken = [
        f"{name}: {n:,} rows break this rule: {rule['description']}"
        for rule, n in counts
        if n != rule["mustBe"]
    ]
    return broken if results[f"rows_{name}"]["n"] else [f"{name}: no rows"]


def output(name: str, contract: dict) -> dict:
    names = [column["name"] for column in columns(contract)]
    keys = [column["name"] for column in columns(contract) if column.get("primaryKey")]
    # DocSpec lowercases the names it sorts by, so sort by lowercase copies.
    order = [f'"{key}" AS sort_{i}' for i, key in enumerate(keys)]
    return {
        "name": name,
        "path": str(DATA / f"{name}.parquet"),
        "sql": f"SELECT {', '.join([f'"{n}"' for n in names] + order)} FROM {name}",
        "settings": {
            "profile": "whole",
            "row_group_rows": 65536,
            "order_by": [
                {"field": f"sort_{i}", "direction": "asc", "nulls": "nulls_last"}
                for i in range(len(keys))
            ],
            "columns": names,
            "dictionary_columns": [],
            "delta_columns": [],
            "key_column": None,
            "created_by": "dad_data",
            "footer_limit": 1048576,
        },
    }


def run_docspec(job: dict, folder: Path, cwd: Path = HERE, runner: tuple = ()) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    spec = folder / "job.json"
    spec.write_text(json.dumps(job, indent=1))
    command = [*runner, DOCSPEC, "--limits", str(HERE / "limits.json"), "job", "--spec", str(spec)]
    done = subprocess.run(command, check=False, cwd=cwd, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"DocSpec failed on {spec}\n{done.stderr[-3000:]}{done.stdout[-3000:]}")
    (folder / "result.json").write_text(done.stdout)
    return json.loads(done.stdout)


def published_files() -> list[str]:
    """The addresses of the tables in today's public catalog."""
    saved = WORK / "published.json"
    if not saved.exists():
        page = httpx.get(PUBLISHED, timeout=120, follow_redirects=True).raise_for_status().text
        found = re.findall(r"https://dad\.spicygov\.ai/data/[^\"\\ ]+?\.parquet", page)
        WORK.mkdir(exist_ok=True)
        saved.write_text(json.dumps(sorted(set(found)), indent=1))
    return json.loads(saved.read_text())


def published(address: str) -> Path:
    """Today's published copy of a table, for what isn't built here yet."""
    path = WORK / "published" / address.split("/data/")[1]
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(httpx.get(address, timeout=300).raise_for_status().content)
    return path


def eavs() -> Path:
    """The pinned copy of eavs_clc, which holds the survey's rules and, for now, the answer SQL."""
    address, commit = EAVS
    folder = WORK / f"eavs_clc-{commit}"
    if not folder.exists():
        half = folder.with_suffix(".part")
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", address, half], check=True)
        subprocess.run(["git", "-C", half, "checkout", "-q", commit], check=True)
        half.rename(folder)
    return folder


def matching(source: dict, addresses: list[str]) -> list[str]:
    """The files that eavs_clc's `sources.json` means, by its own rule: last name first."""
    if "path" in source:
        return [a for a in addresses if a.endswith(f"/data/{source['path']}")]
    for pattern in source.get("files", []):
        found = [
            address
            for address in addresses
            if fnmatch.fnmatch(address.lower(), f"*/{pattern}")
            and not any(
                fnmatch.fnmatch(address.lower(), f"*/{bad}") for bad in source.get("except", [])
            )
        ]
        if found:
            found.sort(key=lambda address: address.rsplit("/", 1)[1].lower())
            return found if source.get("all") else found[-1:]
    return []


def build_answers(names: list[str]) -> None:
    code, data, folder = eavs(), WORK / "data", WORK / "answers"
    python = ["uv", "run", "-q", "--project", str(code)]

    def plan(source_folder: Path) -> dict:
        command = ["python", "docspec/build.py", source_folder, OUT / "answers", folder / "tmp"]
        done = subprocess.run(
            [*python, *command, *names], check=False, cwd=code, capture_output=True, text=True
        )
        if done.returncode:
            sys.exit(f"eavs_clc couldn't plan {', '.join(names)}\n{done.stderr[-3000:]}")
        return json.loads(done.stdout)

    for path in (data, folder / "empty", folder / "tmp", OUT / "answers"):
        path.mkdir(parents=True, exist_ok=True)
    sources = json.loads((code / "docspec" / "sources.json").read_text())
    needed = [step["name"] for step in plan(folder / "empty")["steps"] if step["name"] in sources]
    shutil.rmtree(data)
    ours = [f"{path.as_posix()}" for path in sorted(DATA.glob("*.parquet"))]
    absent = []
    for name in needed:
        built = matching(sources[name], ours)
        files = built or [published(a) for a in matching(sources[name], published_files())]
        for path in map(Path, files):
            home = sources[name].get("path", f"external/{path.name}")
            (data / home).parent.mkdir(parents=True, exist_ok=True)
            (data / home).unlink(missing_ok=True)
            (data / home).symlink_to(path)
        if not files and "asset" not in sources[name]:
            absent.append(name)
    for name in names:
        (OUT / "answers" / f"{name}.parquet").unlink(missing_ok=True)
    run_docspec(plan(data), folder, code, python)
    print(f"Built {', '.join(names)} from {len(needed)} sources.")
    if absent:
        print(f"Not public, so left empty: {', '.join(absent)}.")


def build_sources(names: list[str], refresh: bool) -> None:
    shared = eavs() / "docspec" / "functions"
    contracts = {
        name: json.loads((HERE / "sources" / f"{name}.json").read_text()) for name in names
    }
    [counties] = [a for a in published_files() if a.endswith("/dim_county_2022.parquet")]
    inputs = [{"kind": "parquet", "name": "county_list", "path": str(published(counties))}]
    steps = [
        {
            "name": "counties",
            "sql": 'SELECT "State_Abbr" AS state, state_fips, county_fips_2022, county_name, '
            "county_key(county_name) AS county_key FROM county_list",
        }
    ]
    with ThreadPoolExecutor(8) as pool:
        waiting = {
            name: [
                pool.submit(
                    read.fetch,
                    server["location"],
                    setting(contract, "read") | setting(server, "read"),
                    WORK / "raw" / name,
                    refresh,
                )
                for server in contract["servers"]
            ]
            for name, contract in contracts.items()
        }
    DATA.mkdir(parents=True, exist_ok=True)
    for name, contract in contracts.items():
        records = []
        for i, download in enumerate(waiting[name]):
            table, record = download.result()
            inputs.append({"kind": "parquet", "name": f"{name}_raw_{i}", "path": str(table)})
            records.append(record)
        steps.append(
            {"name": name, "sql": select(name, contract, len(records)), "materialize": True}
        )
        (DATA / f"{name}.downloads.json").write_text(json.dumps(records, indent=1) + "\n")
        (DATA / f"{name}.parquet").unlink(missing_ok=True)
    tests = {name: checks(name, contract) for name, contract in contracts.items()}
    result = run_docspec(
        {
            "id": "urn:dad-data:job:sources",
            "scratch": str(WORK / "scratch"),
            "functions": [{"path": str(HERE / "functions")}, {"path": str(shared / "share")}],
            "inputs": inputs,
            "steps": steps,
            "outputs": [output(name, contract) for name, contract in contracts.items()],
            "queries": [query for rules in tests.values() for query in rules["queries"]],
        },
        WORK / "sources",
    )
    results = {query["name"]: query["data"][0] for query in result["queries"]}
    broken = []
    for name, rules in tests.items():
        print(f"{name}: {results[f'rows_{name}']['n']:,} rows, {len(rules['rules'])} rules checked")
        if found := broken_rules(name, rules["rules"], results):
            (DATA / f"{name}.parquet").unlink()
            broken += found
    if broken:
        sys.exit("\n".join(broken))


def write_catalog() -> None:
    """Check every contract with DDK and write the catalog preview."""
    artifacts, ports = {}, []
    for path in sorted((HERE / "sources").glob("*.json")):
        artifacts[path.stem.replace("_", "-")] = {
            "kind": "dataset",
            "path": f"sources/{path.name}",
            "object": path.stem,
            "catalogId": f"urn:dad-data:dataset:{path.stem}",
            "role": "source_record",
            "origin": "publisher",
        }
        contract = json.loads(path.read_text())
        port = {"name": path.stem, "contractId": contract["id"], "version": contract["version"]}
        ports.append(port)
    for path in sorted((HERE / "shared").glob("*.json")):
        name = path.stem.lower().replace("_", "-")
        artifacts[f"shared-{name}"] = {"kind": "definition", "path": f"shared/{path.name}"}
    product = {
        "apiVersion": "v1.1.0",
        "kind": "DataProduct",
        "id": "urn:dad-data:product:sources",
        "version": "1.0.0",
        "name": "Election data sources",
        "status": "draft",
        "type": "sourceAligned",
        "domain": "elections",
        "outputPorts": ports,
    }
    (HERE / "sources.odps.json").write_text(json.dumps(product, indent=2) + "\n")
    artifacts["sources"] = {"kind": "product", "path": "sources.odps.json"}
    project = {
        "specVersion": "0.1",
        "kind": "project",
        "id": "urn:dad-data:project",
        "version": "1.0.0",
        "artifacts": artifacts,
        "requiredChecks": [
            "core.documents",
            "core.references",
            "core.datasets",
            "core.policies",
        ],
        "catalog": {"id": "urn:dad-data:catalog"},
    }
    file = HERE / "project.ddk.json"
    file.write_text(json.dumps(project, indent=2) + "\n")
    shutil.rmtree(OUT / "catalog", ignore_errors=True)
    for command in (["check", file], ["catalog", file, "--output", OUT / "catalog"]):
        done = subprocess.run(["ddk", *command], check=False, capture_output=True, text=True)
        if done.returncode:
            sys.exit(f"ddk {command[0]} failed\n{done.stdout[-3000:]}{done.stderr[-3000:]}")
    print(f"DDK checked {len(artifacts)} files and wrote the catalog to {OUT / 'catalog'}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("tables", nargs="*")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--answers", nargs="+", default=[])
    parser.add_argument("--check", action="store_true")
    chosen = parser.parse_args()
    if chosen.check:
        write_catalog()
        sys.exit()
    every = sorted(path.stem for path in (HERE / "sources").glob("*.json"))
    build_sources(chosen.tables or every, chosen.refresh)
    if chosen.answers:
        build_answers(chosen.answers)
    write_catalog()
