"""Survey answers compared across years: how many offices gave, and two that the 2024 survey split in two.

Both tables are built once with DocSpec from a small survey: Kansas for the answers, Illinois for the series.
"""

from collections import Counter
import csv
import json
from pathlib import Path
import shutil

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answers import run_docspec

import answers

IDS = ("eavs_row_id", "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name")
NUMBERS = [c for c, k in answers.SOURCES["timeseries_codes"]["columns"].items() if k == "number"]
NOT_AVAILABLE, NOT_APPLICABLE, SKIPPED, NOT_ASKED = -99, -88, -77, -66
KINDS = {-99999: "not_available", NOT_AVAILABLE: "not_available", NOT_APPLICABLE: "not_applicable"}
KINDS |= {SKIPPED: "valid_skip", NOT_ASKED: "not_asked", None: "blank"}
# Enough offices that answer everything, so that each question counts as asked.
NEBRASKA = [f"31{number:03}00000" for number in range(1, 201, 2)]
# The federal file lost some of this office's answers of 2020 (KS_2020_OVERSEAS_ANSWERS_LOST).
LOST = "2000100000"
STOPPED, ONCE_ZERO, NEVER, NO_OTHER = "2010100000", "2010300000", "2010500000", "2010700000"
KANSAS = [LOST, STOPPED, ONCE_ZERO, NEVER, NO_OTHER]


def row(year: int, state: str, code: str, name: str, given: dict) -> dict:
    return dict(zip(IDS, (f"{year}|{code}", year, state, code, name), strict=True)) | given


def office(year: int, state: str, code: str) -> dict:
    """What one office answered: four questions of every survey, one that ended in 2020 and one that is newer."""
    mail_undel = {
        (2020, STOPPED): 5,
        (2022, STOPPED): NOT_AVAILABLE,
        (2024, STOPPED): -99999,
        (2020, ONCE_ZERO): 0,
        (2022, ONCE_ZERO): NOT_AVAILABLE,
    }
    ballots_abroad = NOT_AVAILABLE if code == NEVER else 10
    given = {
        "regist_tot": 1000,
        "trans_tot": None if (year, code) == (2020, LOST) else ballots_abroad,
        "mail_undel": NOT_AVAILABLE if code == NEVER else mail_undel.get((year, code), 7),
        "prov_oth": 1 if code != NO_OTHER else SKIPPED if year == 2020 else None,
        "reg_prereg": 1 if year == 2020 else NOT_ASKED,
        "mail_ret_dropbox_tot": NOT_ASKED if year == 2020 else 3,
    }
    return row(year, state, code, code, given)


def illinois(year: int, code: str, name: str, *answers_given: int) -> dict:
    questions = ("reg_tot", "regtot_dmv", "regtot_automatic")
    questions += ("confnotc_tot", "confnotc_nochange", "confnotc_update")
    given = dict(zip(questions, answers_given, strict=False))
    return row(year, "IL", code, name, {"regist_tot": 1000} | given)


ILLINOIS = [
    illinois(2022, "1799100000", "A", 100, 40, NOT_ASKED, 100, 12, NOT_ASKED),
    illinois(2024, "1799100000", "A", 100, 10, 30, 100, 5, 7),
    illinois(2024, "1799200000", "ONE NUMBER", 100, NOT_AVAILABLE, 50),
    illinois(2024, "1799300000", "NO PROGRAM", 100, 20, NOT_APPLICABLE),
    illinois(2024, "1799400000", "NO ANSWER", 100, NOT_AVAILABLE, NOT_AVAILABLE),
    illinois(2024, "1799500000", "MORE THAN ALL", 100, 90, 30),
    # `corrections.csv` marks this automatic number, which was larger than all of the county's forms.
    illinois(2024, "1714500000", "PERRY COUNTY", 100, 40, 30),
    # From 2026 on the motor vehicle offices' number holds the automatic ones again.
    illinois(2026, "1799100000", "A", 100, 40, 30, 100, 12, 7),
]


def write_survey(folder: Path) -> None:
    places = [("NE", code) for code in NEBRASKA] + [("KS", code) for code in KANSAS]
    offices = [office(year, *place) for year in (2020, 2022, 2024) for place in places] + ILLINOIS
    texts = [c for c, kind in answers.SOURCES["timeseries"]["columns"].items() if kind != "number"]
    kinds = dict.fromkeys(texts, pa.string()) | dict.fromkeys(NUMBERS, pa.float64())
    schema = pa.schema((kinds | {"Year": pa.int64()}).items())

    def part(keep) -> pa.Table:
        rows = [
            {c: v for c, v in one.items() if c in IDS or v is not None and keep(v)}
            for one in offices
        ]
        return pa.Table.from_pylist(rows, schema=schema)

    counts = Counter()
    for one in offices:
        for question in one.keys() - set(IDS):
            value = one[question]
            place = (one["Year"], one["State_Abbr"], question)
            counts[place, "total_jurisdictions"] += 1
            counts[place, KINDS[value] if value is None or value < 0 else "reported"] += 1
    names = ("total_jurisdictions", "reported", "not_available", "not_applicable", "valid_skip")
    names += ("not_asked", "negative_anomaly", "blank")
    missing = [
        dict(zip(("Year", "State_Abbr", "variable"), place, strict=True))
        | {name: counts[place, name] for name in names}
        for place in sorted({place for place, _ in counts})
    ]
    folder.mkdir(parents=True)
    pq.write_table(part(lambda value: value >= 0), folder / "timeseries.parquet")
    pq.write_table(part(lambda value: value < 0), folder / "timeseries_sentinels.parquet")
    pq.write_table(pa.Table.from_pylist(missing), folder / "timeseries_missingness.parquet")


def build(home: Path) -> dict[str, list[dict]]:
    data, out, work = home / "data", home / "out", home / "work"
    write_survey(data / "cleaned")
    tables = ["transparency_trend_state", "transparency_scorecard_state", "continuity_series_state"]
    job = answers.job(data, out, work, tables, allow_missing=True)
    (work / "job.json").write_text(json.dumps(job))
    run_docspec(work / "job.json")
    return {table: pq.read_table(out / f"{table}.parquet").to_pylist() for table in tables}


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> dict[str, list[dict]]:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    return build(tmp_path_factory.mktemp("survey"))


def test_old_questions_are_counted_apart_from_new_ones(built) -> None:
    names = ("questions", "reported", "main_questions", "main_reported", "main_applicable_cells")
    groups = {
        (row["Year"], row["question_group"]): tuple(row[name] for name in names)
        for row in built["transparency_trend_state"]
        if row["State_Abbr"] == "KS"
    }
    assert groups == {
        (2020, "dropped"): (1, 5, 0, 0, 0),
        (2020, "every_survey"): (4, 16, 3, 12, 13),
        (2022, "every_survey"): (4, 15, 3, 13, 14),
        (2022, "newer"): (1, 5, 1, 5, 5),
        (2024, "every_survey"): (4, 16, 3, 13, 14),
        (2024, "newer"): (1, 5, 1, 5, 5),
    }


def test_the_main_questions_add_up_to_the_reporting_score(built) -> None:
    parts = Counter()
    for row in built["transparency_trend_state"]:
        place = (row["Year"], row["State_Abbr"])
        parts[place, "reported"] += row["main_reported"]
        # The score counts an empty row for "other" kinds as a missing answer. The trend doesn't.
        parts[place, "applicable_cells"] += row["main_applicable_cells"] + row["blank_other"]
        assert (row["main_reported_of_applicable_share"] is None) == (row["main_questions"] == 0)
    score = {
        ((row["Year"], row["State_Abbr"]), name): row[name]
        for row in built["transparency_scorecard_state"]
        for name in ("reported", "applicable_cells")
        if row["State_Abbr"] in ("KS", "NE")
    }
    # The file lost Kansas's answers of 2020 to more questions than this small survey asks.
    del score[(2020, "KS"), "applicable_cells"]
    assert len(score) == 11
    assert {key: parts[key] for key in score} == score


def test_an_answer_that_an_office_stopped_giving_is_told_from_one_that_it_never_gave(built) -> None:
    names = ("Year", "not_available", "not_available_after_number", "not_available_after_zero")
    names += ("not_asked", "valid_skip", "blank", "blank_other", "applicable_cells")
    found = [
        tuple(row[name] for name in names)
        for row in built["transparency_trend_state"]
        if (row["State_Abbr"], row["question_group"]) == ("KS", "every_survey")
    ]
    # The lost answer of 2020 counts as not asked. An empty row for "other" kinds is never a missing answer.
    assert sorted(found) == [
        (2020, 2, 0, 0, 1, 1, 0, 0, 18),
        (2022, 4, 1, 1, 0, 0, 1, 1, 19),
        (2024, 3, 1, 0, 0, 0, 1, 1, 19),
    ]


def test_two_answers_are_added_up_only_in_the_year_that_split_them(built) -> None:
    names = ("Year", "series", "offices", "offices_counted", "offices_with_one_number")
    names += ("total_counted", "combined", "asked_apart", "combined_share", "coverage_share")
    found = [
        tuple(row[name] for name in names)
        for row in built["continuity_series_state"]
        if row["State_Abbr"] == "IL"
    ]
    cars, notices = "motor_vehicle_registrations", "answered_notices"
    assert sorted(found) == [
        (2022, notices, 1, 1, 0, 100, 12, None, 0.12, 1),
        (2022, cars, 1, 1, 0, 100, 40, None, 0.4, 1),
        (2024, notices, 6, 1, 0, 100, 12, 7, 0.12, pytest.approx(1 / 6)),
        (2024, cars, 6, 3, 1, 300, 110, 80, pytest.approx(110 / 300), 0.5),
        (2026, notices, 1, 1, 0, 100, 12, None, 0.12, 1),
        (2026, cars, 1, 1, 0, 100, 40, None, 0.4, 1),
    ]


def test_the_survey_split_those_answers_in_2024_only() -> None:
    lists = (answers.ROOT / "sources" / "survey_lists.csv").read_text(encoding="utf-8")
    ends = {
        line["question"]: line["last_year"]
        for line in csv.DictReader(lists.splitlines())
        if line["total"] in ("reg_tot", "confnotc_tot")
    }
    assert (ends["regtot_automatic"], ends["confnotc_update"]) == ("2024", "2024")
    assert (ends["regtot_dmv"], ends["confnotc_nochange"]) == ("", "")
