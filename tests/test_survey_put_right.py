"""The survey's answers go back to the office that gave them, and a mistake in our lists stops the build."""

import json
from pathlib import Path
import shutil
import subprocess

from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers

ROOT = Path(__file__).resolve().parents[1]
ABLE = "2018|CT|0900100000|ABLE|1"
BAKER = "2018|CT|0900300000|BAKER|1"
CHARLIE = "2018|CT|0900500000|CHARLIE|1"
DELTA = "2018|CT|NA|DELTA TOWN|1"
OLD_ABLE, OLD_BAKER = "2006|CT|0900100000|ABLE|1", "2006|CT|0900300000|BAKER|1"
# The government's file: year, code, name and answers. The first two have each other's Election Day voters, and their
# totals were added up after that.
FILED = [
    ("2018", "0900100000", "ABLE", {"turnout_ed": 10, "turnout_mail": 5, "turnout_tot": 15}),
    ("2018", "0900300000", "BAKER", {"turnout_ed": 20, "turnout_mail": 7, "turnout_tot": 27}),
    ("2018", "0900500000", "CHARLIE", {"remov_tot": 3, "turnout_tot": -99}),
    ("2018", None, "DELTA  TOWN", {"remov_tot": 4, "turnout_tot": -2, "sdr_tot": -99999}),
    ("2016", "0900100000", "ABLE", {"turnout_ed": 21, "turnout_mail": -88}),
    ("2016", None, "ECHO", {"remov_tot": 6}),
    ("2006", "0900100000", "ABLE", {"regist_inctv": 0, "turnout_tot": 8}),
    ("2006", "0900300000", "BAKER", {"turnout_tot": 9}),
]
MOVED = [
    (ABLE, BAKER, "turnout_*;!turnout_mail;!turnout_tot"),
    (BAKER, ABLE, "turnout_ed"),
    # A list that slid down one row. The file lost the first number, and nobody knows whose the last one is.
    (CHARLIE, None, "remov_tot"),
    (DELTA, CHARLIE, "remov_tot"),
    (None, DELTA, "remov_tot"),
]
SUMS = [("2018", "CT", "turnout_tot", "turnout_ed;turnout_mail")]
ZEROS = [("regist_inctv", "CT", "003")]
RIGHT = [
    (ABLE, "turnout_ed", 20),
    (ABLE, "turnout_mail", 5),
    (ABLE, "turnout_tot", 25),
    (BAKER, "turnout_ed", 10),
    (BAKER, "turnout_mail", 7),
    (BAKER, "turnout_tot", 17),
    (DELTA, "remov_tot", 3),
    ("2016|CT|0900100000|ABLE|1", "turnout_ed", 21),
    ("2016|CT|NA|ECHO|1", "remov_tot", 6),
    (OLD_ABLE, "turnout_tot", 8),
    (OLD_BAKER, "turnout_tot", 9),
    (OLD_BAKER, "regist_inctv", 0),
]


@pytest.fixture(scope="module")
def project():
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    inventory = load_project(ROOT / "project.ddk.json")
    return inventory, plan_tables(inventory, ["survey_changed_values", "survey_missing_answers"])


def build(project, folder: Path, moved=MOVED, sums=SUMS, zeros=ZEROS, published=RIGHT):
    """Every table that starts from the government's file, and the rows that break a rule."""
    offices, given = [], []
    for line, (year, code, name, found) in enumerate(FILED, start=1):
        offices.append((line, year, "CT", code, name))
        given += [(line, question, value) for question, value in found.items()]
    raw = {
        "survey_filed": ("line question value", given),
        "survey_offices": ("line year state_abbr fipscode jurisdiction_name", offices),
        "survey_moved_rows": ("line eavs_row_id numbers_are_on columns", numbered(moved)),
        "survey_added_up_again": ("year state total parts", sums),
        "survey_zeros_2006": ("line column state counties", numbered(zeros)),
        "survey_numbers": ("eavs_row_id question value", published),
    }
    files = {}
    for name, (columns, rows) in raw.items():
        schema = pa.schema([(column, pa.string()) for column in columns.split()])
        texts = [[None if cell is None else str(cell) for cell in row] for row in rows]
        table = pa.Table.from_pylist(
            [dict(zip(schema.names, row, strict=True)) for row in texts], schema
        )
        files[name] = [folder / f"{name}_raw.parquet"]
        pq.write_table(table, files[name][0])
    job, _ = write_job(*project, files, folder)
    (folder / "data").mkdir()
    spec = folder / "job.json"
    spec.write_text(json.dumps(job))
    command = [answers.DOCSPEC, "--limits", str(ROOT / "limits.json"), "job", "--spec", str(spec)]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout[-2000:]
    shown = {
        query["name"].split(".rows.odcs_rows_")[1]: query["data"]
        for query in json.loads(done.stdout)["queries"]
        if ".rows." in query["name"] and query["data"]
    }
    tables = {o["name"]: pq.read_table(o["path"]).to_pylist() for o in job["outputs"]}
    return tables, shown


def numbered(rows: list[tuple]) -> list[tuple]:
    return [(line, *row) for line, row in enumerate(rows, start=1)]


@pytest.fixture(scope="module")
def built(project, tmp_path_factory):
    return build(project, tmp_path_factory.mktemp("survey"))


def test_answers_go_back_to_the_office_that_gave_them(built) -> None:
    tables, broken = built
    # One of the rules compares every number with `RIGHT`.
    assert not broken
    codes = {
        (row["line"], row["question"]): row["answer"]
        for row in tables["survey_final_answers"]
        if row["answer"] < 0
    }
    assert codes == {
        (3, "turnout_tot"): -99,
        (4, "turnout_tot"): -2,
        (4, "sdr_tot"): -99999,
        (5, "turnout_mail"): -88,
    }


def test_each_change_says_where_the_number_was_and_why(built) -> None:
    tables, _ = built
    changed = {
        (row["eavs_row_id"], row["question"]): row for row in tables["survey_changed_values"]
    }
    found = {
        key: (row["filed_number"], row["number"], row["reason"], row["filed_on"])
        for key, row in changed.items()
    }
    assert found == {
        (ABLE, "turnout_ed"): (10, 20, "other_row", BAKER),
        (BAKER, "turnout_ed"): (20, 10, "other_row", ABLE),
        (ABLE, "turnout_tot"): (15, 25, "added_up_again", None),
        (BAKER, "turnout_tot"): (27, 17, "added_up_again", None),
        (CHARLIE, "remov_tot"): (3, None, "other_row", None),
        (DELTA, "remov_tot"): (4, 3, "other_row", CHARLIE),
        (OLD_ABLE, "regist_inctv"): (0, None, "zero_2006", None),
        (OLD_BAKER, "regist_inctv"): (None, 0, "zero_2006", None),
    }
    assert changed[ABLE, "turnout_ed"]["evidence"] == (
        "The federal file has this office's number on the row of Baker. "
        "This office's nearest other surveys have 21 in 2016."
    )
    # Echo has no code either, but it is another place.
    assert "2016" not in changed[DELTA, "remov_tot"]["evidence"]


def test_missing_answers_are_counted_by_reason(built) -> None:
    tables, _ = built
    [ballots] = [
        row
        for row in tables["survey_missing_answers"]
        if (row["Year"], row["variable"]) == (2018, "turnout_tot")
    ]
    counts = {name: value for name, value in ballots.items() if value and name != "Year"}
    assert counts == {
        "State_Abbr": "CT",
        "variable": "turnout_tot",
        "total_jurisdictions": 4,
        "reported": 2,
        "not_available": 1,
        "negative_anomaly": 1,
    }


def test_a_mistake_in_a_list_stops_the_build(project, tmp_path) -> None:
    foxtrot = "2018|CT|0900700000|FOXTROT|1"
    twice = (CHARLIE, ABLE, "turnout_ed")
    _, broken = build(
        project,
        tmp_path,
        moved=[*MOVED, (foxtrot, ABLE, "sdr_tot"), (ABLE, BAKER, "turnuot_ed"), twice],
        sums=[*SUMS, ("2016", "CT", "turnout_tot", "turnout_ed")],
        zeros=[("regist_inctv", "CT", "003 005")],
        published=RIGHT[1:],
    )
    assert broken.keys() == {
        "survey_moved_rows_known_rows",
        "survey_moved_rows_known_questions",
        "survey_moved_answers_used_once",
        "survey_put_right_sums_were_mixed",
        "survey_zeros_2006_known_counties",
        "survey_final_answers_published_table_agrees",
    }


def test_a_lost_answer_stops_the_build(project, tmp_path) -> None:
    """Able's voters are lost, so its total has no number. Nobody gets Baker's, and no line says to drop them."""
    lost = [(ABLE, None, "turnout_ed"), (BAKER, ABLE, "turnout_ed")]
    _, broken = build(project, tmp_path, moved=lost + MOVED[2:])
    assert broken.keys() == {
        "survey_moved_answers_nothing_lost",
        "survey_put_right_sums_were_mixed",
        "survey_final_answers_published_table_agrees",
    }
