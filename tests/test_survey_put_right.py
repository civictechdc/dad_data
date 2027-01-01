"""The survey's answers go back to the office that gave them, and a mistake in our lists stops the build.

The tables that we publish are made from those answers.
"""

import json
from pathlib import Path
import shutil
import subprocess

from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_guards import _run_docspec

import answers

ROOT = Path(__file__).resolve().parents[1]
ABLE = "2018|CT|0900100000|ABLE|1"
BAKER = "2018|CT|0900300000|BAKER|1"
CHARLIE = "2018|CT|0900500000|CHARLIE|1"
DELTA = "2018|CT|NA|DELTA TOWN|1"
EARLIER_ABLE, ECHO = "2016|CT|0900100000|ABLE|1", "2016|CT|NA|ECHO|1"
AUTAUGA = "2020|AL|0100100000|AUTAUGA COUNTY|1"
OLD_ABLE, OLD_BAKER = "2006|CT|0900100000|ABLE|1", "2006|CT|0900300000|BAKER|1"
# The government's file: year, state, code, name and answers. The first two have each other's Election Day voters, and their
# totals were added up after that.
FILED = [
    ("2018", "CT", "0900100000", "ABLE", {"turnout_ed": 10, "turnout_mail": 5, "turnout_tot": 15}),
    ("2018", "CT", "0900300000", "BAKER", {"turnout_ed": 20, "turnout_mail": 7, "turnout_tot": 27}),
    ("2018", "CT", "0900500000", "CHARLIE", {"remov_tot": 3, "turnout_tot": -99}),
    ("2018", "CT", None, "DELTA  TOWN", {"remov_tot": 4, "turnout_tot": -2, "sdr_tot": -99999}),
    ("2016", "CT", "0900100000", "ABLE", {"turnout_ed": 21, "turnout_mail": -88}),
    ("2016", "CT", None, "ECHO", {"remov_tot": 6}),
    ("2006", "CT", "0900100000", "ABLE", {"regist_inctv": 0, "turnout_tot": 8}),
    ("2006", "CT", "0900300000", "BAKER", {"turnout_tot": 9}),
    ("2020", "AL", "0100100000", "AUTAUGA COUNTY", {"regist_tot": 4.0, "pworker_tot": 2.5}),
    ("2020", "CT", "0900108070", "BRIDGEPORT", {}),
    ("2020", "WI", "77300", "TOWN OF STETTIN - MARATHON COUNTY", {}),
    ("2020", "ME", "2300000000", "UOCAVA-ME", {}),
]
# The answers in words, by line of the file. The first two offices have each other's comments too. Able wrote the same in 2016.
WORDS = [
    (1, "turnout_com", "N/A"),
    (2, "turnout_com", "Able counts by hand"),
    (3, "turnout_com", "None"),
    (5, "turnout_com", "Able counts by hand!"),
]
# The comments in the government's file for one year alone, where Able's stands on its own row.
COMMENTS = (
    "year fipscode field value jurisdiction jurisdictionname jurisdiction_name",
    [(2018, "0900100000", "F1Comments", "ABLE COUNTS  BY HAND.", None, None, "ABLE")],
)
PLACES = {
    "survey_listed_places": (
        (
            "line state_abbr jurisdiction_name min_year max_year canonical_geo_id county_fips_2020 county_fips_2022"
            " geo_resolution notes"
        ),
        [
            (1, "CT", "ECHO", 2004, 2030, "0900399999", "09003", "09110", "county", "No code."),
            (
                2,
                "ME",
                "UOCAVA-ME",
                2004,
                2030,
                "ME_NAME_UOCAVA_ME",
                None,
                None,
                "statewide",
                "All.",
            ),
        ],
    ),
    "states": (
        "stusab state state_name",
        [("AL", "01", "Alabama"), ("CT", "09", "Connecticut"), ("ME", "23", "Maine")]
        + [("WI", "55", "Wisconsin")],
    ),
    "counties": (
        "fips state county_name",
        [("01001", "AL", "Autauga County"), ("55073", "WI", "Marathon County")]
        + [
            (code, "CT", f"Region {code}") for code in ("09001", "09003", "09005", "09110", "09120")
        ],
    ),
    "ct_towns": (
        (
            "old_cousub_geoid cousub_namelsad statefp_incits38 old_countyfp_incits31 new_countyfp_incits31"
            " new_county_namelsad cousubfp"
        ),
        [("0900108070", "Bridgeport town", "09", "001", "120", "Greater Bridgeport", "08070")],
    ),
}
MOVED = [
    (ABLE, BAKER, "turnout_*;!turnout_mail;!turnout_tot"),
    (BAKER, ABLE, "turnout_ed;turnout_com"),
    # A list that slid down one row. The file lost the first number, and nobody knows whose the last one is.
    (CHARLIE, None, "remov_tot"),
    (DELTA, CHARLIE, "remov_tot"),
    (None, DELTA, "remov_tot"),
]
SUMS = [("2018", "CT", "turnout_tot", "turnout_ed;turnout_mail")]
ZEROS = [("regist_inctv", "CT", "003")]


@pytest.fixture(scope="module")
def project():
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    return load_project(ROOT / "project.ddk.json")


CHANGES = ["survey_changed_values", "survey_changed_words", "survey_missing_answers"]


def build(
    project,
    folder: Path,
    made=CHANGES,
    moved=MOVED,
    sums=SUMS,
    zeros=ZEROS,
    filed=FILED,
    words=WORDS,
    comments=COMMENTS,
):
    """Every table that starts from the government's file, and the rows that break a rule."""
    offices, given = [], []
    for line, (year, state, code, name, found) in enumerate(filed, start=1):
        offices.append((line, year, state, code, name))
        given += [(line, question, value) for question, value in found.items()]
    raw = {
        "survey_filed": ("line question value", given),
        "survey_filed_words": ("line question value", words),
        "survey_offices": ("line year state_abbr fipscode jurisdiction_name", offices),
        "survey_moved_rows": ("line eavs_row_id numbers_are_on columns", numbered(moved)),
        "survey_added_up_again": ("year state total parts", sums),
        "survey_zeros_2006": ("line column state counties", numbered(zeros)),
        "survey_comments": comments,
    } | PLACES
    files = {}
    for name, (columns, rows) in raw.items():
        schema = pa.schema([(column, pa.string()) for column in columns.split()])
        texts = [[None if cell is None else str(cell) for cell in row] for row in rows]
        table = pa.Table.from_pylist(
            [dict(zip(schema.names, row, strict=True)) for row in texts], schema
        )
        files[name] = [folder / f"{name}_raw.parquet"]
        pq.write_table(table, files[name][0])
    job, _ = write_job(project, plan_tables(project, made), files, folder)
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
    made = [*CHANGES, "timeseries", "eavs_geo_bridge"]
    return build(project, tmp_path_factory.mktemp("survey"), made)


def test_answers_go_back_to_the_office_that_gave_them(built) -> None:
    tables, broken = built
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


def test_the_published_table_has_a_column_for_each_question(built) -> None:
    tables, _ = built
    rows = {row["eavs_row_id"]: row for row in tables["timeseries"]}
    assert len(rows) == len(FILED)
    given = {
        (row, column): value
        for row, cells in rows.items()
        for column, value in cells.items()
        if value is not None and column.islower() and column not in ("eavs_row_id", "county_fips")
    }
    assert given == {
        (ABLE, "turnout_ed"): 20,
        (ABLE, "turnout_mail"): 5,
        (ABLE, "turnout_tot"): 25,
        (BAKER, "turnout_ed"): 10,
        (BAKER, "turnout_mail"): 7,
        (BAKER, "turnout_tot"): 17,
        (DELTA, "remov_tot"): 3,
        # Real non-sentinel negative counts stay visible as filed (only -66/-77/-88/-99/-99999 are dropped).
        (DELTA, "turnout_tot"): -2,
        (EARLIER_ABLE, "turnout_ed"): 21,
        (ECHO, "remov_tot"): 6,
        (OLD_ABLE, "turnout_tot"): 8,
        (OLD_BAKER, "turnout_tot"): 9,
        (OLD_BAKER, "regist_inctv"): 0,
        (AUTAUGA, "regist_tot"): 4,
        (AUTAUGA, "pworker_tot"): 2.5,
        # The words move with the numbers. "None" is an answer, and N/A isn't.
        (ABLE, "turnout_com"): "Able counts by hand",
        (EARLIER_ABLE, "turnout_com"): "Able counts by hand!",
        (CHARLIE, "turnout_com"): "None",
    }
    assert (
        rows[AUTAUGA]
        | {
            "FIPSCode": "0100100000",
            "county_fips": "01001",
            "State_Full": "ALABAMA",
            "State_Abbr": "AL",
            "Jurisdiction_Name": "AUTAUGA COUNTY",
            "Year": 2020,
        }
        == rows[AUTAUGA]
    )


def test_each_office_has_its_place_and_county(built) -> None:
    tables, _ = built
    places = {
        row["eavs_row_id"]: (
            row["canonical_geo_id"],
            row["county_fips_2020"],
            row["county_fips_2022"],
            row["geo_resolution"],
        )
        for row in tables["eavs_geo_bridge"]
    }
    assert len(places) == len(FILED)
    # Five zeros stand for a whole county.
    assert places[AUTAUGA] == ("01001", "01001", "01001", "county")
    # Connecticut has other counties since 2022.
    town = ("0900108070", "09001", "09120", "municipality_single_county")
    assert places["2020|CT|0900108070|BRIDGEPORT|1"] == town
    # The survey has half of the code of a town in Wisconsin. Its county is in its name.
    town = ("WI_77300", "55073", "55073", "municipality_single_county")
    assert places["2020|WI|77300|TOWN OF STETTIN - MARATHON COUNTY|1"] == town
    # Our list comes before the survey's code.
    assert places[ECHO] == ("0900399999", "09003", "09110", "county")
    state = ("ME_NAME_UOCAVA_ME", None, None, "statewide")
    assert places["2020|ME|2300000000|UOCAVA-ME|1"] == state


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


def test_each_moved_text_says_where_it_was_and_whose_it_is(built) -> None:
    tables, _ = built
    changed = {row["eavs_row_id"]: row for row in tables["survey_changed_words"]}
    found = {
        key: (row["question"], row["filed_words"], row["words"], row["filed_on"], row["belongs_to"])
        for key, row in changed.items()
    }
    # Able's own row says N/A, which is no answer.
    assert found == {
        ABLE: ("turnout_com", None, "Able counts by hand", BAKER, None),
        BAKER: ("turnout_com", "Able counts by hand", None, ABLE, ABLE),
    }
    assert changed[ABLE]["evidence"] == (
        "The federal file has this office's words on the row of Baker, the next one. "
        "That row also has 1 of this office's numbers. "
        "The federal file has the same words on this office's own row in other answers (2016). "
        "The federal file for 2018 alone has the words on this office's row."
    )
    assert changed[BAKER]["evidence"] == (
        "The words on this office's row belong to Able. "
        "This office's own answers are on the row of Able, which has no words here. "
        "That row also has 1 of this office's numbers."
    )


@pytest.mark.parametrize("towns", [3, 8])
def test_words_move_without_numbers_only_with_another_reason(project, tmp_path, towns) -> None:
    """All towns have their comments one row too low. For a few of them that can be chance."""
    ids = [f"2010|ME|23001{n:05}|TOWN {n}|1" for n in range(1, towns + 1)]
    tables, broken = build(
        project,
        tmp_path,
        moved=[*MOVED, *zip(ids, [*ids[1:], None], ["sdr_com"] * towns, strict=True)],
        filed=[*FILED, *(("2010", "ME", *town.split("|")[2:4], {}) for town in ids)],
        words=[
            *WORDS,
            *((len(FILED) + n, "sdr_com", f"Town {n - 1}") for n in range(2, towns + 1)),
        ],
    )
    if towns == 3:
        assert broken.keys() == {"survey_changed_words_shown_whose_they_are"}
        return
    assert not broken
    evidence = {
        row["eavs_row_id"]: row["evidence"]
        for row in tables["survey_changed_words"]
        if row["question"] == "sdr_com"
    }
    assert evidence[ids[0]] == (
        "The federal file has this office's words on the row of Town 2, the next one. "
        "For 6 more offices of the state, this question's answers are on another row too."
    )
    assert evidence[ids[-1]] == (
        "The words on this office's row belong to Town 7. "
        "If this office wrote an answer of its own, the federal file doesn't have it."
    )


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
    )
    assert broken.keys() == {
        "survey_moved_rows_known_rows",
        "survey_moved_rows_known_questions",
        "survey_moved_answers_used_once",
        "survey_put_right_sums_were_mixed",
        "survey_zeros_2006_known_counties",
    }


def test_a_lost_answer_stops_the_build(project, tmp_path) -> None:
    """Able's voters are lost, so its total has no number. Nobody gets Baker's, and no line says to drop them."""
    lost = [(ABLE, None, "turnout_ed;turnout_com"), (BAKER, ABLE, "turnout_ed;turnout_com")]
    _, broken = build(project, tmp_path, moved=lost + MOVED[2:])
    assert broken.keys() == {
        "survey_moved_answers_no_words_lost",
        "survey_moved_answers_nothing_lost",
        "survey_put_right_sums_were_mixed",
    }


def test_timeseries_codes_normalizes_minus_99999_to_minus_99(built) -> None:
    tables, _ = built
    sql = answers.expand((answers.HERE / "tables" / "timeseries_codes.sql").read_text())
    con = duckdb.connect()
    con.register("survey_offices", pa.Table.from_pylist(tables["survey_offices"]))
    con.register("survey_final_answers", pa.Table.from_pylist(tables["survey_final_answers"]))
    rows = {row["eavs_row_id"]: row for row in con.sql(sql).to_arrow_table().to_pylist()}
    assert rows[DELTA]["sdr_tot"] == -99
    assert rows[DELTA]["turnout_tot"] is None
    assert rows[CHARLIE]["turnout_tot"] == -99
    assert rows["2016|CT|0900100000|ABLE|1"]["turnout_mail"] == -88
    bounds = json.loads((ROOT / "shared" / "answer_code.json").read_text())["logicalTypeOptions"]
    for row in rows.values():
        for key, value in row.items():
            if key not in ("eavs_row_id", "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name"):
                assert value is None or bounds["minimum"] <= value <= bounds["maximum"]


def test_office_ids_trim_and_coalesce_null_with_na(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    contract = json.loads((ROOT / "sources" / "survey_offices.json").read_text())
    expr = next(
        c["transformLogic"]
        for c in contract["schema"][0]["properties"]
        if c["name"] == "eavs_row_id"
    )
    raw = pa.table(
        {
            "line": ["1", "2"],
            "year": ["2018", "2018"],
            "state_abbr": ["CT", "CT"],
            "fipscode": [None, "NA"],
            "jurisdiction_name": ["  DELTA  TOWN  ", "DELTA TOWN"],
        }
    )
    sql = f"SELECT {expr} AS eavs_row_id FROM raw ORDER BY whole(raw.line)"
    # `whole()` is a DocSpec catalog function, so test with CAST in DocSpec directly.
    sql = sql.replace("whole(raw.line)", "CAST(raw.line AS BIGINT)")
    out = _run_docspec(
        tmp_path,
        {"raw": raw},
        [{"name": "out", "sql": sql}],
        [("out", ["eavs_row_id"], ["eavs_row_id"])],
    )
    assert [row["eavs_row_id"] for row in out["out"]] == [
        "2018|CT|NA|DELTA TOWN|1",
        "2018|CT|NA|DELTA TOWN|2",
    ]


def test_put_right_guards_negative_sentinels_and_null_filed_total(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    sql = (ROOT / "sources" / "survey_put_right.sql").read_text()
    offices = pa.table(
        {
            "line": [1, 2, 3],
            "Year": [2018, 2018, 2018],
            "State_Abbr": ["CT", "CT", "CT"],
            "FIPSCode": ["0900100000", "0900300000", "0900500000"],
        }
    )
    filed = pa.table(
        {
            "line": [1, 2, 2, 3, 3, 3],
            "question": [
                "turnout_ed",
                "turnout_ed",
                "turnout_tot",
                "turnout_ed",
                "turnout_mail",
                "turnout_tot",
            ],
            "number": [10.0, 5.0, 5.0, 0.0, 5.0, -5.0],
        }
    )
    # Line 1 has a lost part and no filed total, yet receives line 2's total (matching line 2's filed_sum = 5).
    # Line 3 uses `-turnout_mail` so filed_sum = -5, matching its negative sentinel total (-5).
    moved = pa.table(
        {
            "line": [1, 1, 3],
            "question": ["turnout_ed", "turnout_tot", "turnout_mail"],
            "source_line": pa.array([None, 2, None], type=pa.int64()),
        }
    )
    sums = pa.table(
        {
            "Year": [2018],
            "State_Abbr": ["CT"],
            "total": ["turnout_tot"],
            "parts": ["turnout_ed;-turnout_mail"],
        }
    )
    zeros = pa.table(
        {
            "question": pa.array([], type=pa.string()),
            "State_Abbr": pa.array([], type=pa.string()),
            "counties": pa.array([], type=pa.string()),
        }
    )
    out = _run_docspec(
        tmp_path,
        {
            "survey_offices": offices,
            "survey_filed": filed,
            "survey_moved_answers": moved,
            "survey_added_up_again": sums,
            "survey_zeros_2006": zeros,
        },
        [{"name": "survey_put_right", "sql": sql}],
        [
            (
                "survey_put_right",
                ["question", "line", "filed_number", "number", "reason", "source_line"],
                ["question", "line"],
            )
        ],
    )["survey_put_right"]
    by_key = {(r["line"], r["question"]): r for r in out}
    assert by_key[1, "turnout_tot"]["reason"] == "added_up_again"
    assert by_key[1, "turnout_tot"]["filed_number"] is None
    assert by_key[1, "turnout_tot"]["number"] is None
    assert (3, "turnout_tot") not in by_key


def test_public_words_hide_contacts_and_decode_once_without_changing_filed_text(project, tmp_path):
    raw = (
        "A &amp; B &lt; 11 &gt; 0 &amp;lt; &HS; â€“ \ufffd "
        "desk@example.invalid (555) 123-4567/555-123-4568"
    )
    public = (
        "A & B < 11 > 0 &lt; &HS; – [unreadable] "
        "[e-mail address left out] [phone number left out]/[phone number left out]"
    )
    tables, broken = build(
        project,
        tmp_path,
        made=["timeseries", "survey_changed_words"],
        words=[
            (1, "turnout_com", "N/A"),
            (2, "turnout_com", raw),
            (3, "regist_oth_str", raw),
            # This earlier answer looks identical only after redaction.
            (5, "turnout_com", raw.replace("desk@", "other@")),
        ],
    )
    assert not broken
    rows = {row["eavs_row_id"]: row for row in tables["timeseries"]}
    assert rows[ABLE]["turnout_com"] == rows[CHARLIE]["regist_oth_str"] == public
    changes = {row["eavs_row_id"]: row for row in tables["survey_changed_words"]}
    assert changes[ABLE]["words"] == changes[BAKER]["filed_words"] == public
    assert changes[ABLE]["filed_on"] == BAKER
    assert rows[EARLIER_ABLE]["turnout_com"] == public
    assert "in other answers" not in changes[ABLE]["evidence"]
    assert any(row["words"] == raw for row in tables["survey_filed_words"])


@pytest.mark.parametrize(
    ("annual", "series", "office", "expected"),
    [
        (
            "Mail &amp; In-Person. Call 555-123-4567 or desk@example.invalid",
            "Mail &amp; In-Person. Call 555-123-4567 or desk@example.invalid",
            ABLE,
            "this office's row.",
        ),
        ("County’s count", "County\ufffds count", BAKER, "that other row too."),
        ("County\ufffds count", "County’s count", ABLE, "this office's row."),
    ],
)
def test_annual_evidence_follows_the_cleaned_moved_comment(
    project, tmp_path, annual, series, office, expected
):
    code, name = office.split("|")[2:4]
    tables, broken = build(
        project,
        tmp_path,
        made=["survey_changed_words"],
        words=[(2, "turnout_com", series)],
        comments=(COMMENTS[0], [(2018, code, "F1Comments", annual, None, None, name)]),
    )
    assert not broken
    [change] = [r for r in tables["survey_changed_words"] if r["eavs_row_id"] == ABLE]
    assert change["filed_on"] == BAKER
    assert change["evidence"].endswith(
        f"The federal file for 2018 alone has the words on {expected}"
    )


def test_distinct_email_only_comments_supply_no_annual_evidence(project, tmp_path):
    annual = (2018, "0900300000", "F1Comments", "first@example.invalid", None, None, "BAKER")
    tables, broken = build(
        project,
        tmp_path,
        made=["survey_changed_words"],
        words=[(2, "turnout_com", "second@example.invalid")],
        comments=(COMMENTS[0], [annual]),
    )
    assert not broken
    [comment] = tables["survey_comments"]
    [change] = [r for r in tables["survey_changed_words"] if r["eavs_row_id"] == ABLE]
    assert change["filed_on"] == BAKER
    assert comment["comment"] == change["words"] == "[e-mail address left out]"
    assert "of this office's numbers." in change["evidence"]
    assert "The federal file for 2018 alone" not in change["evidence"]
