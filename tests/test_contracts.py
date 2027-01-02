import csv
import fnmatch
import json
from pathlib import Path
import re
import shutil
import subprocess

from ddk.catalog_review import TITLE_LIMIT
from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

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
    required = {
        "read.py",
        *(path.name for path in sorted(HERE.glob("read_*.py"))),
        "project.ddk.json",
        "pyproject.toml",
        "uv.lock",
        "limits.json",
    }
    for sql_path in sorted((HERE / "sources").glob("survey_*.sql")):
        text = sql_path.read_text()
        own = set(re.findall(r"\b([a-z]\w*)\s+AS\s*\(", text))
        for ref in re.findall(r"(?<!DISTINCT )\b(?:FROM|JOIN)\s+([a-z]\w*)", text):
            if ref in sources and ref not in own and not ref.startswith("survey_"):
                required.add(f"sources/{ref}.json")
    assert "read_*.py" in patterns, f"survey.yml paths must glob read_*.py: {patterns}"
    missing = sorted(
        item for item in required if not any(fnmatch.fnmatch(item, pat) for pat in patterns)
    )
    assert not missing, f"survey.yml paths missing: {missing}"
    check_yml = (HERE / ".github" / "workflows" / "check.yml").read_text()
    cache_line = next(line for line in check_yml.splitlines() if "key: survey-tables-" in line)
    for required_file in ("read.py", "read_*.py", "publish_gates.py"):
        assert f"'{required_file}'" in cache_line, (
            f"check.yml survey cache key missing {required_file}"
        )


def test_the_survey_table_takes_each_column_from_its_own_question():
    contract = json.loads((HERE / "sources" / "timeseries.json").read_text())
    filled = {"integer": "whole", "number": "answer", "string": "words"}
    columns = contract["schema"][0]["properties"]
    about_the_office = [c["name"] for c in columns if not c["name"].islower()]
    about_the_office += ["eavs_row_id", "county_fips"]
    given = [
        (filled[c["logicalType"]], c["name"], c["name"])
        for c in columns
        if c["name"] not in about_the_office
    ]
    sql = (HERE / "sources" / "timeseries.sql").read_text()
    pattern = r"max\((\w+)\) FILTER \(WHERE question = '(\w+)'\) AS (\w+)"
    assert re.findall(pattern, sql) == given
    assert len(given) == 585


def test_site_table_corrections_columns_exist_in_local_contracts():
    contracts: dict[str, set[str]] = {}
    for directory in (HERE / "sources", HERE / "answers" / "contracts"):
        for path in sorted(directory.glob("*.json")):
            doc = json.loads(path.read_text(encoding="utf-8"))
            if doc.get("schema"):
                contracts[path.stem.replace("_", "-")] = {
                    prop["name"] for prop in doc["schema"][0]["properties"]
                }

    checked: set[str] = set()
    missing: dict[str, list[str]] = {}
    with (HERE / "site" / "src" / "data" / "table_corrections.csv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            table = row["table"]
            if table not in contracts:
                continue
            checked.add(table)
            referenced = set(row["column"].split(";")) | {
                part.split("=", 1)[0] for part in row["key"].split(";")
            }
            absent = sorted(referenced - contracts[table])
            if absent:
                missing.setdefault(table, []).extend(absent)
    assert {"law-in-force-events", "purcell-litigation-cases"} <= checked
    deduped = {k: sorted(set(v)) for k, v in missing.items()}
    assert not deduped, (
        f"table_corrections.csv references columns missing from local contracts: {deduped}"
    )


def test_law_and_purcell_contracts_cover_site_columns_and_execute_in_docspec(tmp_path: Path):
    expected_site_columns = {
        "law_in_force_events": {
            "event_id",
            "State_Abbr",
            "policy",
            "value",
            "days",
            "effective_date",
            "effective_precision",
            "end_date",
            "ends_kind",
            "is_temporary",
            "is_judicial_override",
            "source_type",
            "direction",
            "notes",
            "source_name",
            "source_url",
        },
        "purcell_litigation_cases": {
            "case_uid",
            "source_feed",
            "source_url",
            "State_Abbr",
            "court_name",
            "case_name",
            "case_parties",
            "docket_number",
            "is_voting_rights_case",
            "Year",
            "date_filed",
            "status",
            "topics",
            "purcell_mentioned_flag",
            "emergency_relief_flag",
            "summary_excerpt",
        },
    }
    for name, required in expected_site_columns.items():
        contract = json.loads((HERE / "sources" / f"{name}.json").read_text(encoding="utf-8"))
        present = {prop["name"] for prop in contract["schema"][0]["properties"]}
        assert not (required - present), (
            f"{name} missing site columns: {sorted(required - present)}"
        )

    # Execute actual DataFusion transforms for law_in_force_events + purcell_litigation_cases +
    # all 4 upstream court contracts against minimal synthetic Parquet inputs.
    inventory = load_project(HERE / "project.ddk.json")
    wanted = {
        "states",
        "law_in_force_events",
        "democracy_docket_cases",
        "healthy_elections_cases",
        "supreme_court_voting_cases",
        "federal_voting_cases",
        "purcell_litigation_cases",
    }
    tables = [t for t in plan_tables(inventory) if t.name in wanted]

    def _write(name: str, rows: list[dict[str, str | None]]) -> Path:
        path = tmp_path / f"{name}.parquet"
        cols = list(rows[0].keys())
        schema = pa.schema([(c, pa.string()) for c in cols])
        pq.write_table(
            pa.table({c: [r[c] for r in rows] for c in cols}, schema=schema),
            path,
        )
        return path

    raw_paths: dict[str, list[Path]] = {
        "states": [
            _write(
                "states_raw",
                [
                    {"state": "02", "stusab": "AK", "state_name": "Alaska"},
                    {"state": "11", "stusab": "DC", "state_name": "District of Columbia"},
                    {"state": "12", "stusab": "FL", "state_name": "Florida"},
                    {"state": "17", "stusab": "IL", "state_name": "Illinois"},
                    {"state": "30", "stusab": "MT", "state_name": "Montana"},
                    {"state": "55", "stusab": "WI", "state_name": "Wisconsin"},
                ],
            )
        ],
        "law_in_force_events": [
            _write(
                "law_raw",
                [
                    {
                        "id": "ak-db-2024",
                        "state": "AK",
                        "policy": "drop_boxes",
                        "value": "permitted",
                        "days": "15",
                        "effective": "2024-01-01",
                        "effective_precision": "exact",
                        "ends": None,
                        "ends_kind": None,
                        "temporary": "false",
                        "source_type": "statute",
                        "citation": "Alaska Stat. 15.20.066",
                        "url": "https://example.org/ak",
                        "enacted": "2023-06-01",
                        "first_election": "2024-general",
                        "supersedes": None,
                        "direction": "expands",
                        "locations": None,
                        "notes": "Statewide drop box rule",
                        "source_name": "HB 100",
                        "source_summary": "Lets every region place drop boxes.",
                    }
                ],
            )
        ],
        "democracy_docket_cases": [
            _write(
                "dd_raw",
                [
                    {
                        "id": "24924",
                        "title": "{'rendered': 'DC Voting Case &amp; Order'}",
                        "date": "2024-09-01T12:00:00",
                        "link": "https://www.democracydocket.com/cases/dc-voting-case/",
                        "content": "{'rendered': '<p>Emergency stay citing Purcell principle.</p><a href=\"https://example.org/a.pdf?x=1&amp;y=2\">Order</a><a href=\"https://example.org/news\">Story</a>', 'protected': False}",
                        "excerpt": "{'rendered': '<p>Summary of DC&#8217;s voting case.</p>\\n', 'protected': False}",
                        "meta": "{'case_parties': 'Voters v. Board', 'date_filed': '2024-08-15', 'date_decided': '2024-09-10'}",
                        "class_list": "post-24924;state-district-of-columbia;topic-mail-voting;topic-registration;case-status-decided",
                    },
                    {
                        "id": "24925",
                        "title": "{'rendered': 'Empty Excerpt Case'}",
                        "date": "2024-09-02T12:00:00",
                        "link": "https://www.democracydocket.com/cases/empty-excerpt-case/",
                        "content": "{'rendered': '', 'protected': False}",
                        "excerpt": "{'rendered': '', 'protected': False}",
                        "meta": "{'date_filed': '2024-08-20'}",
                        "class_list": "post-24925;state-district-of-columbia;case-status-filed",
                    },
                ],
            )
        ],
        "healthy_elections_cases": [
            _write(
                "he_raw",
                [
                    {
                        "core_case_id": "254",
                        "name": "Luft v. Evers, No. 16-3003 (7th Cir.)",
                        "state": "Wisconsin",
                        "status": "Active",
                        "filing_date_formatted": "06/03/2020",
                        "last_order_formatted": "10/01/2020",
                        "summary": "Challenge to absentee witness rules.",
                        "issues": "<b>Vote-by-Mail</b>",
                        "documents": (
                            '<a href="file?id=64">Order</a>'
                            '<a href="https://example.org/case?x=2&amp;y=1">Filing</a>'
                            '<a href="file?id=64">Copy</a>'
                        ),
                    },
                    {
                        "core_case_id": "255",
                        "name": "Driscoll v. Stapleton, No. DV 20-408 (Mont. Dist. Ct., Yellowstone Cnty.)",
                        "state": "Montana",
                        "status": "Closed",
                        "filing_date_formatted": "07/10/2020",
                        "last_order_formatted": "09/25/2020",
                        "summary": "State-court ballot deadline challenge.",
                        "issues": "<b>Mail Ballot Deadlines</b>",
                        "documents": None,
                    },
                ],
            )
        ],
        "supreme_court_voting_cases": [
            _write(
                "scdb_raw",
                [
                    {
                        "caseid": "2006-001",
                        "docket": "06-532",
                        "term": "2006",
                        "casename": "PURCELL v. GONZALEZ",
                        "datedecision": "10/20/2006",
                        "uscite": "549 U.S. 1",
                        "sctcite": "127 S. Ct. 5",
                        "issue": "20030",
                        "caseoriginstate": "17",
                    },
                    {
                        "caseid": "2020-046",
                        "docket": "19-1257",
                        "term": "2020",
                        "casename": "BRNOVICH v. DEMOCRATIC NATIONAL COMMITTEE",
                        "datedecision": "07/01/2021",
                        "uscite": "",
                        "sctcite": "141 S. Ct. 2321",
                        "issue": "20010",
                        "caseoriginstate": "4",
                    },
                ],
            )
        ],
        "federal_voting_cases": [
            _write(
                "fjc_raw",
                [
                    {
                        "circuit": "11",
                        "district": "3A",
                        "nos": "441",
                        "filedate": "08/08/2024",
                        "termdate": "03/03/2025",
                        "disp": disp,
                    }
                    for disp in (None, " 14 ", "02")
                ],
            )
        ],
        "purcell_litigation_cases": [],
    }
    # Write empty placeholder for multi-server democracy_docket pages 2..13.
    dd_table = next(t for t in tables if t.name == "democracy_docket_cases")
    if len(dd_table.servers) > 1:
        empty_dd = tmp_path / "dd_empty.parquet"
        pq.write_table(pq.read_table(raw_paths["democracy_docket_cases"][0]).slice(0, 0), empty_dd)
        raw_paths["democracy_docket_cases"].extend([empty_dd] * (len(dd_table.servers) - 1))

    docspec_bin = shutil.which("docspec")
    if not docspec_bin:
        candidate = Path.home() / ".cargo" / "bin" / "docspec"
        docspec_bin = str(candidate) if candidate.is_file() else None
    if not docspec_bin:
        pytest.skip("docspec binary not available")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    job, _ = write_job(inventory, tables, raw_paths, out_dir)
    for out_spec in job["outputs"]:
        Path(out_spec["path"]).parent.mkdir(parents=True, exist_ok=True)
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps(job), encoding="utf-8")
    res = subprocess.run(
        [docspec_bin, "--limits", str(HERE / "limits.json"), "job", "--spec", str(job_path)],
        cwd=HERE,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"docspec run failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"

    outputs = {o["name"]: Path(o["path"]) for o in job["outputs"]}
    law_rows = pq.read_table(outputs["law_in_force_events"]).to_pylist()
    assert len(law_rows) == 1
    assert law_rows[0]["value"] == "permitted"
    assert law_rows[0]["days"] == 15
    assert law_rows[0]["citation_raw"] == "Alaska Stat. 15.20.066"
    assert law_rows[0]["source_name"] == "HB 100"
    assert law_rows[0]["source_summary"] == "Lets every region place drop boxes."

    purcell_list = pq.read_table(outputs["purcell_litigation_cases"]).to_pylist()
    by_uid = {r["case_uid"]: r for r in purcell_list}
    assert {r["source_feed"] for r in purcell_list} == {
        "democracy_docket",
        "healthy_elections_2020",
        "scdb_2026_01",
        "fjc_idb_nos_441",
    }
    dd1 = by_uid["democracy_docket:24924"]
    assert dd1["case_parties"] == "Voters v. Board"
    assert dd1["court_order_urls"] == "https://example.org/a.pdf?x=1&y=2"
    assert by_uid["democracy_docket:24925"]["court_order_urls"] is None
    assert dd1["status"] == "decided"
    assert dd1["topics"] == "mail voting; registration"
    assert dd1["summary_excerpt"] == "Summary of DC's voting case."
    assert dd1["Year"] == 2024
    assert dd1["purcell_mentioned_flag"] is True
    assert by_uid["democracy_docket:24925"]["summary_excerpt"] is None

    he1 = by_uid["healthy_elections_2020:254 Luft v. Evers, No. 16-3003 (7th Cir.)"]
    assert he1["court_name"] == "7th Cir."
    assert he1["docket_number"] == "16-3003"
    assert he1["court_order_urls"] == (
        "https://example.org/case?x=2&y=1 | https://healthyelections-case-tracker.stanford.edu/file?id=64"
    )
    assert he1["status"] == "Active"
    he2 = by_uid[
        "healthy_elections_2020:255 Driscoll v. Stapleton, No. DV 20-408 "
        "(Mont. Dist. Ct., Yellowstone Cnty.)"
    ]
    assert he2["docket_number"] == "DV 20-408"
    assert he2["court_name"] == "Mont. Dist. Ct., Yellowstone Cnty."

    scdb = by_uid["scdb_2026_01:2006-001"]
    assert scdb["court_name"] == "Supreme Court of the United States"
    assert scdb["citation_primary"] == "549 U.S. 1"
    assert scdb["emergency_relief_flag"] is True
    assert scdb["is_voting_rights_case"] is True
    scdb_recent = by_uid["scdb_2026_01:2020-046"]
    assert scdb_recent["citation_primary"] == "141 S. Ct. 2321"
    fjc = by_uid["fjc_idb_nos_441:FL 2024-08-08 1"]
    assert (fjc["federal_circuit"], fjc["ends_kind"]) == ("11", "fjc_disp_2")
    assert by_uid["fjc_idb_nos_441:FL 2024-08-08 2"]["ends_kind"] == "fjc_disp_14"
    assert by_uid["fjc_idb_nos_441:FL 2024-08-08 3"]["ends_kind"] == "terminated"
    assert fjc["status"] == "terminated"
    assert fjc["Year"] == 2024


# Frozen pre-existing answer contracts with 49..70-char titles (dd-u6sw ratchet).
# Remove entries as titles are shortened to <= 48 chars; never add entries or grow lengths.
LEGACY_LONG_ANSWER_TITLES: dict[str, int] = {
    "checked_answers": 56,
    "continuity_series_state": 56,
    "cvr_county_ballot_method_summary": 50,
    "cvr_county_forensics_summary": 52,
    "enr_ballot_mode_county_summary": 58,
    "federal_voting_judges_summary": 59,
    "law_in_force_master_panel": 53,
    "mart_6_governance_finance_shocks": 55,
    "me_absentee_panel_cohorts": 51,
    "polling_wait_times_mrp_county": 56,
    "silver_election_data_coverage": 63,
    "survey_inconsistent_numbers": 51,
    "survey_office_comments": 54,
    "survey_unusual_numbers": 52,
    "transparency_scorecard_jurisdiction": 52,
    "transparency_trend_state": 53,
    "values_by_place": 50,
    "verified_voting_dre_audit_2024_jurisdiction": 54,
}


def test_answer_contract_titles_respect_48_char_ratchet() -> None:
    contracts = {
        path.stem: json.loads(path.read_text(encoding="utf-8")).get("name", "")
        for path in sorted((HERE / "answers" / "contracts").glob("*.json"))
    }
    assert contracts
    assert set(LEGACY_LONG_ANSWER_TITLES) <= contracts.keys()
    assert len(contracts["cd_zcta_manski_bounds"]) <= 48
    assert len(contracts["nv_washoe_mail_cure_transit"]) <= 48
    for stem, title in contracts.items():
        assert title.strip(), f"{stem} has an empty title"
        assert len(title) <= TITLE_LIMIT, (
            f"{stem} title is {len(title)} chars (> DDK TITLE_LIMIT={TITLE_LIMIT}): {title!r}"
        )
        if stem in LEGACY_LONG_ANSWER_TITLES:
            max_len = LEGACY_LONG_ANSWER_TITLES[stem]
            assert len(title) <= max_len, (
                f"legacy title {stem} grew from {max_len} to {len(title)} chars: {title!r}"
            )
            assert len(title) > 48, (
                f"{stem} is now <= 48 chars ({len(title)}); remove it from LEGACY_LONG_ANSWER_TITLES"
            )
        else:
            assert len(title) <= 48, f"{stem} title is {len(title)} chars (> 48): {title!r}"


def test_nc_city_nul_padding_does_not_erase_the_place(tmp_path: Path) -> None:
    if not shutil.which("docspec"):
        pytest.skip("docspec binary not available")
    from test_answer_guards import _run_docspec

    contract = json.loads((HERE / "sources/nc_polling_places.json").read_text(encoding="utf-8"))
    city = next(c for c in contract["schema"][0]["properties"] if c["name"] == "city")
    raw = pa.table({"id": [1, 2, 3, 4], "city": ["\x00", " Wad\x00esboro\x00 ", None, "Peachland"]})
    places = _run_docspec(
        tmp_path,
        {"raw": raw},
        [{"name": "places", "sql": f"SELECT id, {city['transformLogic']} AS city FROM raw"}],
        [("places", ["id", "city"], ["id"])],
    )["places"]
    assert [p["city"] for p in places] == [None, "Wadesboro", None, "Peachland"]
