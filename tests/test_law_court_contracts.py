"""Run the four public case feeds through the Purcell SQL in DuckDB and DocSpec offline."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess

from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from answers_io import open_check_duckdb

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "sources"
TABLE = "purcell_litigation_cases"
COURTS = {
    "S. Ct.": "scotus",
    "Supreme Court of the United States": "scotus",
    "7th Cir.": "federal_appellate",
    "U.S. Court of Appeals for the Ninth Circuit": "federal_appellate",
    "E.D. Wis.": "federal_district",
    "S.D.N.Y.": "federal_district",
    "D.D.C.": "federal_district",
    "D.R.I.": "federal_district",
    "D.S.D.": "federal_district",
    "D. Utah": "federal_district",
    "N.D. Ala": "federal_district",
    "C.D. Cal. filed July 7, 2020": "federal_district",
    "  Mont. Sup.  Ct  ": "state_supreme",
    "Wisconsin Supreme Court": "state_supreme",
    "Supreme Court of Wisconsin": "state_supreme",
    "N.Y. Ct. App.": "state_supreme",
    "Cal. Ct. App. 3rd App. Dist.": "state_appellate",
    "Mich. Ct. App.": "state_appellate",
    "La. Ct. App., 3d Cir.": "state_appellate",
    "3d Ct. App.": "state_appellate",
    "Mont. Dist. Ct., Yellowstone Cnty.": "state_trial",
    "Wis. Cir. Ct., Dane Cnty.": "state_trial",
    "N.D. Dist. Ct., Burleigh Cnty.": "state_trial",
    "N.Y. Sup. Ct., Albany Cnty.": "state_trial",
    "Unknown court": None,
    "Unknown District Court": None,
    "Supreme Court of Nowhere": None,
    "Unidentified Court of Appeals": None,
    "U.S.": None,
    "Court of Appeals": None,
    "transferred from Arizona Court of Appeals 1-CA-CV 20-0458": None,
    "": None,
    None: None,
}


def _feed(name: str, rows: list[dict], extra: tuple[str, ...] = ()) -> pa.Table:
    """Keep even entirely empty columns typed like the upstream source."""
    doc = json.loads((SOURCES / f"{name}.json").read_text(encoding="utf-8"))
    fields = {
        col["name"]: pa.int64() if col.get("physicalType") == "Int64" else pa.string()
        for col in doc["schema"][0]["properties"]
    }
    fields.update(dict.fromkeys(extra, pa.string()))
    assert all(row.keys() <= fields.keys() for row in rows)
    return pa.Table.from_pylist(rows, schema=pa.schema(fields))


@pytest.fixture(scope="module")
def feeds() -> dict[str, pa.Table]:
    filed = "2020-08-12"
    decided = "2020-09-23"
    dd = "democracy_docket_cases"
    he = "healthy_elections_cases"
    scdb = "supreme_court_voting_cases"
    fjc = "federal_voting_cases"
    return {
        dd: _feed(
            dd,
            [
                {
                    "case_id": "d1",
                    "case_name": "Supreme Court of the United States",
                    "date_filed": filed,
                    "date_decided": decided,
                    "case_text": "Emergency stay citing 549 U.S. 1",
                },
                {
                    "case_id": "d2",
                    "case_name": "Reed v. Purcell",
                    "date_filed": filed,
                    "case_text": "Reed v. Purcell",
                },
            ],
        ),
        he: _feed(
            he,
            [
                {
                    "case_id": str(i),
                    "court_name": court,
                    "state_name": "Wisconsin" if "Wisconsin" in (court or "") else None,
                    "case_name": "Board v. State",
                    "date_filed": filed,
                    "date_decided": "2020-07-01" if court is None else decided,
                    "case_text": "Appeal to the Supreme Court of the United States",
                }
                for i, court in enumerate(COURTS)
            ],
        ),
        scdb: _feed(
            scdb,
            [
                {
                    "case_id": "s1",
                    "case_name": "Purcell v. Gonzalez",
                    "citation": "549 U.S. 1",
                    "date_decided": "2006-10-20",
                },
                {
                    "case_id": "s2",
                    "case_name": "Another decision",
                    "citation": "335 U.S. 281",
                    "date_decided": "1948-12-20",
                },
            ],
        ),
        fjc: _feed(
            fjc,
            [
                {
                    "State_Abbr": "CA",
                    "case_number": 1,
                    "CIRCUIT": " 09 ",
                    "DISP": " 14 ",
                    "date_filed": filed,
                    "date_decided": decided,
                },
                {"State_Abbr": "DC", "case_number": 1, "CIRCUIT": "0", "date_filed": filed},
                {
                    "State_Abbr": "FL",
                    "case_number": 1,
                    "CIRCUIT": "  ",
                    "date_filed": filed,
                    "date_decided": decided,
                },
                {"State_Abbr": "FL", "case_number": 2, "CIRCUIT": None, "date_filed": filed},
            ],
            extra=("CIRCUIT", "DISP"),
        ),
    }


def _run_duckdb(feeds: dict[str, pa.Table]) -> pa.Table:
    with open_check_duckdb(ROOT / "answers/limits.json") as con:
        for name, data in feeds.items():
            con.register(name, data)
        return con.sql((SOURCES / f"{TABLE}.sql").read_text(encoding="utf-8")).to_arrow_table()


@pytest.fixture(scope="module")
def cases(feeds: dict[str, pa.Table]) -> pa.Table:
    result = _run_duckdb(feeds)
    assert result.num_rows == sum(table.num_rows for table in feeds.values())
    assert len(set(result["case_uid"].to_pylist())) == result.num_rows
    return result


def test_declared_columns_and_search_facets(cases: pa.Table) -> None:
    contract = json.loads((SOURCES / f"{TABLE}.json").read_text(encoding="utf-8"))
    columns = {p["name"]: p for p in contract["schema"][0]["properties"]}
    assert cases.column_names == list(columns)
    restored = {
        "court_level",
        "citation_primary",
        "federal_circuit",
        "source_type",
        "data_license",
        "end_date",
        "ends_kind",
    }
    for name in restored:
        assert columns[name]["logicalType"] == "string"
        assert columns[name]["physicalType"] == "Utf8"
        assert cases.schema.field(name).type == pa.string()

    client = (ROOT / "site/src/server/ddk-search-client.ts").read_text(encoding="utf-8")
    policy = re.search(
        r"""['"]purcell-litigation-cases['"]\s*:\s*\{[^}]*?facets:\s*\[([^]]+)]""", client
    )
    assert policy
    facets = set(re.findall(r"""['"](\w+)['"]""", policy[1]))
    assert "court_level" in facets
    assert facets <= columns.keys()


def test_reporter_rule_catches_missing_and_misattributed_citations(cases: pa.Table) -> None:
    contract = json.loads((SOURCES / f"{TABLE}.json").read_text(encoding="utf-8"))
    rules = contract["schema"][0]["quality"]
    rule = next(rule for rule in rules if rule["id"] == "reporter_citations")
    bad = pa.table(
        {
            "source_feed": ["scdb_2026_01", "democracy_docket"],
            "citation_primary": ["  ", "549 U.S. 1"],
        }
    )
    with open_check_duckdb(ROOT / "answers/limits.json") as con:
        con.register("valid_cases", cases)
        con.register("bad_cases", bad)
        query = rule["query"]
        assert con.execute(query.replace("${object}", "valid_cases")).fetchone() == (
            rule["mustBe"],
        )
        assert con.execute(query.replace("${object}", "bad_cases")).fetchone() == (2,)


def test_feed_provenance_and_licenses(cases: pa.Table) -> None:
    publishers = json.loads((ROOT / "publishers.json").read_text(encoding="utf-8"))
    expected = {
        "democracy_docket": ("court_case", "democracy_docket"),
        "healthy_elections_2020": ("court_case", "healthy"),
        "scdb_2026_01": ("court_order", "scdb"),
        "fjc_idb_nos_441": ("court_case", "fjc"),
    }
    assert set(cases["source_feed"].to_pylist()) == expected.keys()
    for row in cases.to_pylist():
        kind, publisher = expected[row["source_feed"]]
        license_id = publishers["publishers"][publisher]["license"]
        assert row["source_type"] == kind
        assert row["data_license"] == publishers["licenses"][license_id]["name"]
        if publisher != "scdb":
            assert row["citation_primary"] is None
        if publisher != "fjc":
            assert row["federal_circuit"] is None


def test_healthy_courts_use_only_the_reported_court(cases: pa.Table) -> None:
    rows = [r for r in cases.to_pylist() if r["source_feed"] == "healthy_elections_2020"]
    assert {r["court_name"]: r["court_level"] for r in rows} == COURTS
    for r in rows:
        if r["court_name"] is None:
            assert r["date_decided"] == "2020-07-01"
            assert r["end_date"] is r["ends_kind"] is None
        else:
            assert (r["end_date"], r["ends_kind"]) == ("2020-09-23", "last_order")


def test_decisions_and_docket_text_are_distinct(cases: pa.Table) -> None:
    rows = {r["case_uid"]: r for r in cases.to_pylist()}
    for key, citation in [("s1", "549 U.S. 1"), ("s2", "335 U.S. 281")]:
        scdb = rows[f"scdb_2026_01:{key}"]
        assert (scdb["court_level"], scdb["citation_primary"]) == ("scotus", citation)
        assert scdb["end_date"] is scdb["ends_kind"] is None
    decided, pending = rows["democracy_docket:d1"], rows["democracy_docket:d2"]
    assert decided["court_level"] is pending["court_level"] is None
    assert decided["purcell_mentioned_flag"] and decided["emergency_relief_flag"]
    assert not pending["purcell_mentioned_flag"]
    assert (decided["end_date"], decided["ends_kind"]) == ("2020-09-23", "decided")
    assert pending["end_date"] is pending["ends_kind"] is None


def test_fjc_circuit_and_disposition(cases: pa.Table, feeds: dict[str, pa.Table]) -> None:
    rows = [r for r in cases.to_pylist() if r["source_feed"] == "fjc_idb_nos_441"]
    assert {r["court_level"] for r in rows} == {"federal_district"}
    assert {r["case_id"]: (r["federal_circuit"], r["end_date"], r["ends_kind"]) for r in rows} == {
        "CA 2020-08-12 1": ("9", "2020-09-23", "fjc_disp_14"),
        "DC 2020-08-12 1": ("DC", None, None),
        "FL 2020-08-12 1": (None, "2020-09-23", "terminated"),
        "FL 2020-08-12 2": (None, None, None),
    }
    # The current four-column FJC contract omits both fields entirely.
    fjc = "federal_voting_cases"
    narrow = _run_duckdb(feeds | {fjc: feeds[fjc].drop(["CIRCUIT", "DISP"])})
    assert narrow.num_rows == cases.num_rows
    assert narrow["federal_circuit"].null_count == narrow.num_rows


def test_docspec_matches_duckdb(
    tmp_path: Path, feeds: dict[str, pa.Table], cases: pa.Table
) -> None:
    docspec = shutil.which("docspec") or Path.home() / ".cargo/bin/docspec"
    if not Path(docspec).is_file():
        pytest.skip("docspec binary not available")
    inventory = load_project(ROOT / "project.ddk.json")
    table = next(t for t in plan_tables(inventory) if t.name == TABLE)
    job, _ = write_job(inventory, [table], {}, tmp_path)
    for name, data in feeds.items():
        path = tmp_path / f"{name}.parquet"
        pq.write_table(data, path)
        job["inputs"].append({"kind": "parquet", "name": name, "path": str(path)})
    output = Path(job["outputs"][0]["path"])
    output.parent.mkdir()
    spec = tmp_path / "job.json"
    spec.write_text(json.dumps(job), encoding="utf-8")
    result = subprocess.run(
        [docspec, "--limits", ROOT / "limits.json", "job", "--spec", spec],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    actual = pq.read_table(output).sort_by("case_uid")
    expected = cases.sort_by("case_uid")
    assert actual.column_names == expected.column_names
    # DuckDB marks even literal columns nullable. Compare the types and values independently.
    for name in expected.column_names:
        assert actual[name].type == expected[name].type, name
        assert actual[name].to_pylist() == expected[name].to_pylist(), name
