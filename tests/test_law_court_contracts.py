"""Run the four public case feeds through the Purcell SQL in DuckDB and DocSpec offline."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import subprocess
from zipfile import ZipFile

from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from answers_io import open_check_duckdb
from read import raw_table

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "sources"
TABLE = "purcell_litigation_cases"
FJC = "federal_voting_cases"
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


def _feed(name: str, rows: list[dict]) -> pa.Table:
    """Keep even entirely empty columns typed like the upstream source."""
    doc = json.loads((SOURCES / f"{name}.json").read_text(encoding="utf-8"))
    fields = {
        col["name"]: pa.int64() if col.get("physicalType") == "Int64" else pa.string()
        for col in doc["schema"][0]["properties"]
    }
    assert all(row.keys() <= fields.keys() for row in rows)
    return pa.Table.from_pylist(rows, schema=pa.schema(fields))


@pytest.fixture(scope="module")
def feeds() -> dict[str, pa.Table]:
    filed = "2020-08-12"
    decided = "2020-09-23"
    dd = "democracy_docket_cases"
    he = "healthy_elections_cases"
    scdb = "supreme_court_voting_cases"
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
        FJC: _feed(
            FJC,
            [
                {
                    "State_Abbr": state,
                    "case_number": number,
                    "CIRCUIT": circuit,
                    "DISP": disposition,
                    "date_filed": filed,
                    "date_decided": closed,
                }
                for state, number, circuit, disposition, closed in [
                    ("CA", 1, " 09 ", " 14 ", decided),
                    ("CA", 2, "09", "-8", decided),
                    ("CA", 3, "09", "  ", decided),
                    ("DC", 1, "0", "14", None),
                    ("DC", 2, "00", "02", decided),
                    ("FL", 1, "  ", None, decided),
                    ("FL", 2, None, None, None),
                    ("FL", 3, "11", "2", decided),
                    ("FL", 4, "11", "0", decided),
                    ("FL", 5, "11", "00", decided),
                ]
            ],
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
            assert r["date_filed"] == "2020-08-12"
            assert r["date_decided"] == "2020-07-01"
            assert r["decision_before_filing"] is True
            assert r["end_date"] is r["ends_kind"] is None
        else:
            assert r["decision_before_filing"] is False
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
    assert pending["decision_before_filing"] is None
    assert pending["end_date"] is pending["ends_kind"] is None


def test_fjc_read_and_transform() -> None:
    doc = json.loads((SOURCES / f"{FJC}.json").read_text(encoding="utf-8"))
    server = doc["servers"][0]
    cfg = next(p["value"] for p in server["customProperties"] if p["property"] == "read")
    assert cfg["columns"] == ["CIRCUIT", "DISTRICT", "NOS", "FILEDATE", "TERMDATE", "DISP"]
    schema = doc["schema"][0]
    columns = {p["name"]: p for p in schema["properties"]}
    for name in ("CIRCUIT", "DISP"):
        assert columns[name]["logicalType"] == "string"
        assert columns[name]["physicalType"] == "Utf8"
        assert not columns[name].get("required")

    archive = BytesIO()
    with ZipFile(archive, "w") as z:
        z.writestr(
            "cv88on.txt",
            "CIRCUIT\tDISTRICT\tNOS\tFILEDATE\tTERMDATE\tDISP\tDOCKET\n"
            "09\t71\t441\t08/12/2020\t09/23/2020\t14\tomitted\n"
            " 09 \t71\t441\t08/12/2020\t09/23/2020\t 02 \tomitted\n"
            "00\t90\t441\t08/12/2020\t01/01/1900\t-8\tomitted\n"
            " \t3A\t441\t08/12/2020\t09/23/2020\t \tomitted\n"
            "11\t3A\t999\t08/12/2020\t09/23/2020\t14\texcluded\n",
        )
    raw = raw_table(server["location"], cfg, archive.getvalue())
    assert raw.column_names == [c.lower() for c in cfg["columns"]]
    build = next(p["value"] for p in schema["customProperties"] if p["property"] == "build")
    dates = ", ".join(f"{expr} AS {name}" for name, expr in build["values"].items())
    select = ", ".join(f'{p["transformLogic"]} AS "{name}"' for name, p in columns.items())
    with open_check_duckdb(ROOT / "answers/limits.json") as con:
        con.register("fjc_input", raw)
        con.execute("CREATE MACRO to_date(s, fmt) AS CAST(strptime(s, fmt) AS DATE)")
        cases = con.sql(f"""
            SELECT {select} FROM (SELECT *, {dates} FROM fjc_input raw) raw
            WHERE {build["where"]} ORDER BY "State_Abbr", case_number
        """)
        assert cases.fetchall() == [
            ("CA", "2020-08-12", 1, "2020-09-23", "09", "02"),
            ("CA", "2020-08-12", 2, "2020-09-23", "09", "14"),
            ("DC", "2020-08-12", 1, None, "00", "-8"),
            ("FL", "2020-08-12", 1, "2020-09-23", None, None),
        ]


def test_fjc_circuit_and_disposition(cases: pa.Table) -> None:
    rows = [r for r in cases.to_pylist() if r["source_feed"] == "fjc_idb_nos_441"]
    assert {r["court_level"] for r in rows} == {"federal_district"}
    assert {r["case_id"]: (r["federal_circuit"], r["end_date"], r["ends_kind"]) for r in rows} == {
        "CA 2020-08-12 1": ("9", "2020-09-23", "fjc_disp_14"),
        "CA 2020-08-12 2": ("9", "2020-09-23", "terminated"),
        "CA 2020-08-12 3": ("9", "2020-09-23", "terminated"),
        "DC 2020-08-12 1": ("DC", None, None),
        "DC 2020-08-12 2": ("DC", "2020-09-23", "fjc_disp_2"),
        "FL 2020-08-12 1": (None, "2020-09-23", "terminated"),
        "FL 2020-08-12 2": (None, None, None),
        "FL 2020-08-12 3": ("11", "2020-09-23", "fjc_disp_2"),
        "FL 2020-08-12 4": ("11", "2020-09-23", "fjc_disp_0"),
        "FL 2020-08-12 5": ("11", "2020-09-23", "fjc_disp_0"),
    }


@pytest.mark.parametrize("narrow", [False, True], ids=["current", "four-column"])
def test_docspec_matches_duckdb(
    tmp_path: Path, feeds: dict[str, pa.Table], cases: pa.Table, narrow: bool
) -> None:
    if narrow:
        feeds = feeds | {FJC: feeds[FJC].drop(["CIRCUIT", "DISP"])}
        legacy = _run_duckdb(feeds)
        assert legacy.num_rows == cases.num_rows
        assert legacy["federal_circuit"].null_count == legacy.num_rows
        for row in legacy.to_pylist():
            if row["source_feed"] == "fjc_idb_nos_441":
                assert row["ends_kind"] == ("terminated" if row["end_date"] else None)
        cases = legacy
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
