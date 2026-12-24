import json
from pathlib import Path
import re

from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project

HERE = Path(__file__).resolve().parents[1]


def test_every_source_is_in_the_project_and_becomes_one_job():
    inventory = load_project(HERE / "project.ddk.json")
    tables = plan_tables(inventory)
    assert {table.name for table in tables} == {
        path.stem for path in (HERE / "sources").glob("*.json")
    }
    raw = {table.name: [Path("raw.parquet") for _ in table.servers] for table in tables}
    job, declaration = write_job(inventory, tables, raw, Path("out"))
    checked = {rule["dataset"] for rule in declaration["qualityQueries"].values()}
    assert len(job["steps"]) == len(checked) == len(tables)


def test_products_list_every_source():
    product = json.loads((HERE / "sources.odps.json").read_text())
    ports = {port["name"] for port in product["outputPorts"]}
    assert ports == {path.stem for path in (HERE / "sources").glob("*.json")}


def test_the_corrections_come_from_the_installed_version_of_eavs():
    [version] = re.findall(r"eavs_clc@(\w+)", (HERE / "pyproject.toml").read_text())
    assert f"/eavs_clc/{version}/" in (HERE / "sources/survey_corrections.json").read_text()
