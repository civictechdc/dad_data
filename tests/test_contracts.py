import fnmatch
import json
from pathlib import Path
import re

from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project

from read import MIRROR_KEY_RE

HERE = Path(__file__).resolve().parents[1]
SYNTHESIZED_FORMATS = {"arcgis", "usaspending", "jsonapi", "socrata"}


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


def test_by_hand_sources_are_pinned_and_not_synthesized():
    unpinned = set()
    synthesized = []
    merged_copies = []
    for path in sorted((HERE / "sources").glob("*.json")):
        contract = json.loads(path.read_text())
        for server in contract.get("servers", []):
            cfg = next(
                (
                    prop["value"]
                    for prop in server.get("customProperties", [])
                    if prop.get("vendor") == "ddk" and prop.get("property") == "read"
                ),
                {},
            )
            if not cfg.get("by_hand"):
                continue
            merged = cfg.get("format") in SYNTHESIZED_FORMATS or "next" in cfg
            if merged and not cfg.get("merged_copy"):
                synthesized.append(path.stem)
            if cfg.get("merged_copy"):
                merged_copies.append((path.stem, server["server"]))
            if not cfg.get("sha256"):
                unpinned.add(path.stem)
    assert not synthesized, f"by_hand cannot use synthesized multi-page formats: {synthesized}"
    # The one list that the project keeps reading from our saved copy (2026-12-27).
    assert merged_copies == [("voting_places_2026", "milwaukee")]
    assert not unpinned, f"by_hand sources must pin sha256: {sorted(unpinned)}"


def test_mirror_keys_match_pinned_sha256_and_safe_format():
    invalid = []
    for path in sorted((HERE / "sources").glob("*.json")):
        contract = json.loads(path.read_text())
        for server in contract.get("servers", []):
            cfg = next(
                (
                    prop["value"]
                    for prop in server.get("customProperties", [])
                    if prop.get("vendor") == "ddk" and prop.get("property") == "read"
                ),
                {},
            )
            mirror_key = cfg.get("mirror_key")
            if mirror_key is None:
                continue
            sha = cfg.get("sha256")
            match = MIRROR_KEY_RE.fullmatch(mirror_key) if isinstance(mirror_key, str) else None
            if not cfg.get("by_hand") or not sha or not match or match.group(1) != sha:
                invalid.append((path.stem, server.get("server"), mirror_key))
    assert not invalid, f"invalid mirror_key entries: {invalid}"


def test_survey_workflow_paths_cover_inputs():
    yml = (HERE / ".github" / "workflows" / "survey.yml").read_text()
    patterns = [
        line.strip().removeprefix("- ").strip()
        for line in yml.split("paths:", 1)[1].split("permissions:", 1)[0].splitlines()
        if line.strip().startswith("- ")
    ]
    sources = {path.stem for path in (HERE / "sources").glob("*.json")}
    required = {"read.py", "project.ddk.json", "pyproject.toml", "uv.lock", "limits.json"}
    for sql_path in sorted((HERE / "sources").glob("survey_*.sql")):
        text = sql_path.read_text()
        own = set(re.findall(r"\b([a-z]\w*)\s+AS\s*\(", text))
        for ref in re.findall(r"(?<!DISTINCT )\b(?:FROM|JOIN)\s+([a-z]\w*)", text):
            if ref in sources and ref not in own and not ref.startswith("survey_"):
                required.add(f"sources/{ref}.json")
    missing = sorted(
        item for item in required if not any(fnmatch.fnmatch(item, pat) for pat in patterns)
    )
    assert not missing, f"survey.yml paths missing: {missing}"
