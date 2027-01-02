"""Survey answers compared across years: how many offices gave, and two that the 2024 survey split in two.

The tables are built once with DocSpec from a small survey: Kansas for the answers, Illinois and four states with one
office each for the series.
"""

from collections import Counter
import csv
import json
from pathlib import Path
import shutil

from ddk.odcs_sql_runner import evaluate_catalog_quality
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_tables import add_functions, duck_sql
from test_answers import run_docspec

import answers

IDS = ("eavs_row_id", "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name")
NUMBERS = [
    column
    for source in ("timeseries", "timeseries_details", "timeseries_other_answers")
    for column, kind in answers.SOURCES[source]["columns"].items()
    if kind == "number"
]
NOT_AVAILABLE, NOT_APPLICABLE, SKIPPED, NOT_ASKED = -99, -88, -77, -66
KINDS = {-99999: "not_available", NOT_AVAILABLE: "not_available", NOT_APPLICABLE: "not_applicable"}
KINDS |= {SKIPPED: "valid_skip", NOT_ASKED: "not_asked", None: "blank"}
# Enough offices that answer everything, so that each question counts as asked.
NEBRASKA = [f"31{number:03}00000" for number in range(1, 201, 2)]
# The federal file lost some of this office's answers of 2020 (KS_2020_OVERSEAS_ANSWERS_LOST).
LOST = "2000100000"
STOPPED, ONCE_ZERO, NEVER, NO_OTHER = "2010100000", "2010300000", "2010500000", "2010700000"
KANSAS = [LOST, STOPPED, ONCE_ZERO, NEVER, NO_OTHER]
# For the questions that every survey asked, whichever they are: a count, and one to answer with yes (1) or no (0).
FOLLOWED = {"mail_undel": 5, "scanner_use": 1}
EVERY, SINCE_2022 = "2020, 2022, 2024", "2022, 2024"


def row(year: int, state: str, code: str, name: str, given: dict) -> dict:
    return dict(zip(IDS, (f"{year}|{code}", year, state, code, name), strict=True)) | given


def office(year: int, state: str, code: str) -> dict:
    """What one office answered: five questions of every survey, one that ended in 2020 and two that are newer."""

    def followed(question: str) -> int | None:
        usual = FOLLOWED.get(question, 1)
        given = {
            (2020, STOPPED): usual,
            (2022, STOPPED): NOT_AVAILABLE,
            (2024, STOPPED): NOT_AVAILABLE if question == "scanner_use" else -99999,
            (2020, ONCE_ZERO): 0,
            (2022, ONCE_ZERO): NOT_AVAILABLE,
        }
        return given.get((year, code), usual)

    given = {
        "regist_tot": 1000,
        "trans_tot": None if (year, code) == (2020, LOST) else 10,
        "prov_oth": 1 if code != NO_OTHER else SKIPPED if year == 2020 else None,
        "reg_prereg": 1 if year == 2020 else NOT_ASKED,
        "mail_ret_dropbox_tot": NOT_ASKED if year == 2020 else 3,
        # Nobody in Kansas has an answer to the question that came in 2024.
        "regoth_polls": NOT_ASKED if year < 2024 else NOT_AVAILABLE if state == "KS" else 2,
    }
    if code == NEVER:
        given |= {"trans_tot": NOT_AVAILABLE, "mail_undel": NOT_AVAILABLE, "scanner_use": 1}
    else:
        given |= {question: followed(question) for question in FOLLOWED}
    return row(year, state, code, code, given)


def one_office(year: int, state: str, code: str, name: str, *counts: int | None, **more) -> dict:
    questions = ("reg_tot", "regtot_dmv", "regtot_automatic")
    questions += ("confnotc_tot", "confnotc_nochange", "confnotc_update")
    given = dict(zip(questions, counts, strict=False))
    return row(year, state, code, name, {"regist_tot": 1000} | given | more)


SERIES = [
    one_office(2022, "IL", "1799100000", "A", 100, 40, NOT_ASKED, 100, 12, NOT_ASKED),
    one_office(2024, "IL", "1799100000", "A", 100, 10, 30, 100, 5, 7),
    # This one says that it can't tell the two apart, and its ways of registering still add up to all of them.
    one_office(2024, "IL", "1799200000", "ONE", 100, NOT_AVAILABLE, 50, regtot_online=50),
    one_office(2024, "IL", "1799300000", "NO PROGRAM", 100, 20, NOT_APPLICABLE),
    one_office(2024, "IL", "1799400000", "NO ANSWER", 100, NOT_AVAILABLE, NOT_AVAILABLE),
    one_office(2024, "IL", "1799500000", "MORE THAN ALL", 100, 90, 30),
    # `corrections.csv` marks this automatic number, which was larger than all of the county's forms.
    one_office(2024, "IL", "1714500000", "PERRY COUNTY", 100, 40, 30),
    # From 2026 on the motor vehicle offices' number holds the automatic ones again.
    one_office(2026, "IL", "1799100000", "A", 100, 40, 30, 100, 12, 7),
    # Alaska's program isn't the motor vehicle offices'. Before 2024 the state listed it under "other".
    one_office(2022, "AK", "0200000000", "ALASKA", 100, 8, NOT_ASKED, regtot_oth1=74),
    one_office(2024, "AK", "0200000000", "ALASKA", 100, 9, 75),
    # States whose one office gave 40 motor vehicle registrations in 100, and nothing usable on automatic ones.
    one_office(2024, "DE", "1000100000", "BLANK", 100, 40, None, regtot_online=60),
    one_office(2024, "ID", "1600100000", "SKIPPED", 100, 40, SKIPPED, regtot_online=60),
    one_office(2024, "MT", "3000100000", "NOT ASKED", 100, 40, NOT_ASKED, regtot_online=60),
    one_office(2024, "WY", "5600100000", "60 MISSING", 100, 40, NOT_AVAILABLE, regtot_online=1),
    one_office(2024, "ND", "3800100000", "1 MISSING", 100, 40, NOT_AVAILABLE, regtot_online=59),
    one_office(2024, "RI", "4400100000", "1 TOO MANY", 100, 40, NOT_AVAILABLE, regtot_online=61),
    # `corrections.csv` marks this online number, and this zero for another agency. Both lists add up only with them.
    one_office(
        2024, "UT", "4902700000", "MILLARD COUNTY", 100, 40, NOT_AVAILABLE, regtot_online=60
    ),
    one_office(2024, "MI", "2601700000", "BAY COUNTY", 100, 100, NOT_AVAILABLE, regtot_nvra=0),
    # This one gave a list of all 100. What `corrections.csv` marks is its number of voters on election day.
    one_office(
        *(2024, "VT", "5002303175", "BARRE CITY", 100, 40, NOT_AVAILABLE),
        regtot_online=60,
        turnout_ed=50,
    ),
    # Two that can't tell the parts apart in either series, and put 10 and 11 of each 100 under "other".
    one_office(
        *(2024, "NM", "3500100000", "10 OTHER", 100, 40, NOT_AVAILABLE, 100, 12, NOT_AVAILABLE),
        regtot_online=50,
        regtot_oth1=10,
        confnotc_unret=78,
        confnotc_oth2=10,
    ),
    one_office(
        *(2024, "WI", "5500100000", "11 OTHER", 100, 40, NOT_AVAILABLE, 100, 12, NOT_AVAILABLE),
        regtot_online=49,
        regtot_oth1=6,
        regtot_oth3=5,
        confnotc_unret=77,
        confnotc_oth1=6,
        confnotc_oth2=5,
    ),
]


ONE_OFFICE = ("DE", "ID", "MI", "MT", "ND", "RI", "UT", "VT", "WY")


def write_survey(folder: Path, **asked_too: int) -> None:
    """The survey's files. `asked_too` is a question that every office answered and no source here lists."""
    places = [("NE", code) for code in NEBRASKA] + [("KS", code) for code in KANSAS]
    offices = [office(year, *place) for year in (2020, 2022, 2024) for place in places] + SERIES
    offices = [one | asked_too for one in offices]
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
    (folder / "external").mkdir(parents=True)
    pq.write_table(part(lambda value: value >= 0), folder / "external" / "timeseries.parquet")
    # The survey table can have a number that the office's own row skipped, taken from the row it was filed in.
    offices[0]["regist_tot"] = SKIPPED
    lines = [{"line": line} | {name: one[name] for name in IDS} for line, one in enumerate(offices)]
    given = [
        {"question": question, "line": line, "answer": float(value)}
        for line, one in enumerate(offices)
        for question, value in one.items()
        if question not in IDS and value is not None
    ]
    tables = {"offices": lines, "final_answers": given, "missing_answers": missing}
    for name, rows in tables.items():
        pq.write_table(pa.Table.from_pylist(rows), folder / "external" / f"survey_{name}.parquet")


TREND = "transparency_trend_state"
TABLES = (TREND, "transparency_scorecard_state", "continuity_series_state", "survey_answer_codes")


def build(home: Path) -> dict[str, list[dict]]:
    data, out, work = home / "data", home / "out", home / "work"
    write_survey(data)
    job = answers.job(data, out, work, list(TABLES), allow_missing=True)
    (work / "job.json").write_text(json.dumps(job))
    run_docspec(work / "job.json")
    return {table: pq.read_table(out / f"{table}.parquet").to_pylist() for table in TABLES}


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> dict[str, list[dict]]:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    return build(tmp_path_factory.mktemp("survey"))


def test_a_group_holds_the_same_questions_in_each_of_its_years(built) -> None:
    """The question that came in 2024 has no answer in Kansas. In one group with the older new one, 100% became 50%."""
    names = ("questions", "reported", "main_questions", "main_reported", "main_applicable_cells")
    groups = {
        (row["Year"], row["question_group"], row["asked_in"]): tuple(row[name] for name in names)
        for row in built[TREND]
        if row["State_Abbr"] == "KS"
    }
    assert groups == {
        (2020, "dropped", "2020"): (1, 5, 0, 0, 0),
        (2020, "every_survey", EVERY): (5, 21, 3, 12, 13),
        (2022, "every_survey", EVERY): (5, 18, 3, 13, 14),
        (2022, "newer", SINCE_2022): (1, 5, 1, 5, 5),
        (2024, "every_survey", EVERY): (5, 20, 3, 13, 14),
        (2024, "newer", SINCE_2022): (1, 5, 1, 5, 5),
        (2024, "newer", "2024"): (1, 0, 0, 0, 0),
    }


def test_the_main_questions_add_up_to_the_reporting_score(built) -> None:
    parts = Counter()
    for row in built[TREND]:
        place = (row["Year"], row["State_Abbr"])
        parts[place, "reported"] += row["main_reported"]
        parts[place, "applicable_cells"] += row["main_applicable_cells"]
        assert (row["main_reported_of_applicable_share"] is None) == (row["main_questions"] == 0)
    score = {
        ((row["Year"], row["State_Abbr"]), name): row[name]
        for row in built["transparency_scorecard_state"]
        for name in ("reported", "applicable_cells")
        if row["State_Abbr"] in ("KS", "NE")
    }
    assert len(score) == 12
    assert {key: parts[key] for key in score} == score


def test_an_answer_that_an_office_stopped_giving_is_told_from_one_that_it_never_gave(built) -> None:
    names = ("Year", "not_available", "not_available_after_number", "not_available_after_zero")
    names += ("not_asked", "valid_skip", "blank", "blank_other", "applicable_cells")
    found = [
        tuple(row[name] for name in names)
        for row in built[TREND]
        if (row["State_Abbr"], row["question_group"]) == ("KS", "every_survey")
    ]
    # The lost answer of 2020 counts as not asked. An empty row for "other" kinds is never a missing answer.
    # One office stopped answering two questions: a count, and one with yes or no (`scanner_use`).
    assert sorted(found) == [
        (2020, 2, 0, 0, 1, 1, 0, 0, 23),
        (2022, 6, 2, 2, 0, 0, 1, 1, 24),
        (2024, 4, 2, 0, 0, 0, 1, 1, 24),
    ]


def broken_rules(folder: Path, **asked_too: int) -> set[str]:
    """The rules that stop a build of the trend, from the same survey and the same SQL, in DuckDB."""
    write_survey(folder, **asked_too)
    con = duckdb.connect()
    add_functions(con, "proportion")
    for name in answers.SOURCES:
        for file in answers.source_files(name, folder):
            con.read_parquet(str(file)).create_view(name)
    con.execute(f"""CREATE TABLE scorecard_questions AS {duck_sql("scorecard_questions")};
        CREATE TABLE timeseries_codes AS {duck_sql("timeseries_codes")};
        CREATE TABLE lost_answer_errors ("Year" BIGINT, "State_Abbr" VARCHAR, variable VARCHAR);
        CREATE TABLE filled_in_answers (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, variable VARCHAR)""")
    file = folder / "trend.parquet"
    con.sql(duck_sql(TREND)).write_parquet(str(file))
    contract = json.loads(answers.CONTRACTS[TREND].read_text(encoding="utf-8"))["schema"][0]
    contract |= {"alias": TREND, "properties": answers.contract_columns(TREND)}
    report = evaluate_catalog_quality(
        {"datasets": [contract]}, parquet_map={TREND: file}, include_join_metrics=False
    )
    return {found["rule_id"] for found in report["violations"]}


def test_a_question_that_no_source_lists_stops_the_build(tmp_path) -> None:
    """Without its column nobody can tell who stopped answering it, and a 0 would say that nobody did."""
    all_listed = broken_rules(tmp_path / "all listed")
    one_more = broken_rules(tmp_path / "one more", asked_by_a_later_survey=1)
    refused = {"not_available_after_number:required", "not_available_after_zero:required"}
    assert refused <= one_more - all_listed


def test_filled_in_answers_excluded_from_stopped_and_counted_as_not_applicable(tmp_path) -> None:
    """Non-empty filled_in_answers moves cells from not_available to not_applicable and excludes them from stopped."""
    folder = tmp_path / "filled_trend"
    write_survey(folder)
    con = duckdb.connect()
    add_functions(con, "proportion")
    for name in answers.SOURCES:
        for file in answers.source_files(name, folder):
            con.read_parquet(str(file)).create_view(name)
    con.execute(f"""CREATE TABLE scorecard_questions AS {duck_sql("scorecard_questions")};
        CREATE TABLE timeseries_codes AS {duck_sql("timeseries_codes")};
        CREATE TABLE lost_answer_errors ("Year" BIGINT, "State_Abbr" VARCHAR, variable VARCHAR);
        CREATE TABLE filled_in_answers (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, variable VARCHAR);
        -- Mark one after-number cell (2024 STOPPED mail_undel=-99999) and one after-zero cell
        -- (2022 ONCE_ZERO scanner_use=-99) as filled in by the form.
        INSERT INTO filled_in_answers VALUES
          ('2024|{STOPPED}', 2024, 'KS', 'mail_undel'),
          ('2022|{ONCE_ZERO}', 2022, 'KS', 'scanner_use')""")
    file = folder / "trend.parquet"
    con.sql(
        f"SELECT * FROM ({duck_sql(TREND)}) WHERE \"State_Abbr\" IN ('KS', 'NE')"
    ).write_parquet(str(file))
    contract = json.loads(answers.CONTRACTS[TREND].read_text(encoding="utf-8"))["schema"][0]
    contract |= {"alias": TREND, "properties": answers.contract_columns(TREND)}
    report = evaluate_catalog_quality(
        {"datasets": [contract]}, parquet_map={TREND: file}, include_join_metrics=False
    )
    unexpected = [v for v in report["violations"] if v["rule_id"] != "row_count"]
    assert unexpected == []

    rows = {
        row["Year"]: row
        for row in pq.read_table(file).to_pylist()
        if (row["State_Abbr"], row["question_group"]) == ("KS", "every_survey")
    }
    # 2022: ONCE_ZERO scanner_use moves out of not_available and not_available_after_zero into not_applicable/filled_in.
    assert (
        rows[2022]["not_available"],
        rows[2022]["not_applicable"],
        rows[2022]["filled_in"],
        rows[2022]["applicable_cells"],
        rows[2022]["not_available_after_number"],
        rows[2022]["not_available_after_zero"],
    ) == (5, 1, 1, 23, 2, 1)
    # 2024: STOPPED mail_undel (-99999) moves out of not_available and not_available_after_number into not_applicable/filled_in,
    # while STOPPED scanner_use (-99) stays in not_available_after_number.
    assert (
        rows[2024]["not_available"],
        rows[2024]["not_applicable"],
        rows[2024]["filled_in"],
        rows[2024]["applicable_cells"],
        rows[2024]["not_available_after_number"],
        rows[2024]["not_available_after_zero"],
    ) == (3, 1, 1, 23, 1, 0)


def test_a_code_stands_only_where_the_survey_table_has_no_number(built) -> None:
    codes = built["survey_answer_codes"]
    assert len(codes) == 3 * len(NEBRASKA + KANSAS) + len(SERIES), "every office has a row"
    overseas = {
        (row["Year"], row["FIPSCode"]): row["trans_tot"]
        for row in codes
        if row["State_Abbr"] == "KS" and row["trans_tot"] is not None
    }
    assert overseas == {(year, NEVER): NOT_AVAILABLE for year in (2020, 2022, 2024)}
    # The planted code of an office whose number was found in another row.
    assert {row["regist_tot"] for row in codes} == {None}


CARS, NOTICES = "motor_vehicle_registrations", "answered_notices"


def series(built, *names: str) -> dict[str, list[tuple]]:
    """The rows of the series table, by state."""
    found = {}
    for row in built["continuity_series_state"]:
        found.setdefault(row["State_Abbr"], []).append(tuple(row[name] for name in names))
    return {state: sorted(rows) for state, rows in found.items()}


def test_two_answers_are_added_up_only_in_the_year_that_split_them(built) -> None:
    names = ("Year", "series", "offices", "offices_counted", "offices_with_one_number")
    names += ("total_counted", "combined", "combined_share", "coverage_share")
    assert series(built, *names)["IL"] == [
        (2022, NOTICES, 1, 1, 0, 100, 12, 0.12, 1),
        (2022, CARS, 1, 1, 0, 100, 40, 0.4, 1),
        (2024, NOTICES, 6, 1, 0, 100, 12, 0.12, pytest.approx(1 / 6)),
        (2024, CARS, 6, 3, 1, 300, 110, pytest.approx(110 / 300), 0.5),
        (2026, NOTICES, 1, 1, 0, 100, 12, 0.12, 1),
        (2026, CARS, 1, 1, 0, 100, 40, 0.4, 1),
    ]


def test_a_missing_part_is_not_a_zero(built) -> None:
    """40 in 100 with an unknown number on top isn't 40%, and that office doesn't count as covered. One form too few or
    too many on its list is enough to say so, and so is an inconsistent number on it. Only a sound list of all 100 leaves
    nothing for the part that it can't tell."""
    names = ("Year", "series", "offices", "offices_counted", "offices_with_one_number")
    found = series(built, *names, "combined", "combined_share", "coverage_share")
    cars = {state: row for state in ONE_OFFICE for row in found[state] if row[1] == CARS}
    left_out = dict.fromkeys(ONE_OFFICE, (2024, CARS, 1, 0, 0, None, None, 0))
    assert cars == left_out | {"VT": (2024, CARS, 1, 1, 1, 40, 0.4, 1)}


def test_over_a_tenth_under_other_could_be_the_missing_part(built) -> None:
    """In 2024 Wisconsin put 81% of its notices there, as "unknown if returned". Its list added up, and its share was 1%."""
    names = ("series", "offices_with_one_number", "combined_share", "coverage_share")
    found = series(built, *names)
    assert found["NM"] == [(NOTICES, 1, 0.12, 1), (CARS, 1, 0.4, 1)]
    assert found["WI"] == [(NOTICES, 0, None, 0), (CARS, 0, None, 0)]


def test_the_parts_are_compared_only_at_offices_that_gave_both(built) -> None:
    """Two of the three offices counted know their parts: 30 motor vehicle registrations in 200, and 30 automatic ones."""
    names = ("Year", "series", "voters_split", "total_split", "combined_split", "asked_apart")
    assert series(built, *names)["IL"] == [
        (2022, NOTICES, None, None, None, None),
        (2022, CARS, None, None, None, None),
        (2024, NOTICES, 1000, 100, 12, 7),
        (2024, CARS, 2000, 200, 60, 30),
        (2026, NOTICES, None, None, None, None),
        (2026, CARS, None, None, None, None),
    ]


def test_alaskas_automatic_program_was_never_in_the_motor_vehicle_offices_number(built) -> None:
    """It signs up people who apply for the state's dividend. Added to 90,747 others in 2024, it made 8% look like 84%."""
    names = ("Year", "series", "combined", "total_split", "combined_split", "asked_apart")
    cars = [row for row in series(built, *names)["AK"] if row[1] == CARS]
    assert cars == [(2022, CARS, 8, None, None, None), (2024, CARS, 9, 100, 9, None)]


def test_the_survey_split_those_answers_in_2024_only() -> None:
    lists = (answers.ROOT / "sources" / "survey_lists.csv").read_text(encoding="utf-8")
    ends = {
        line["question"]: line["last_year"]
        for line in csv.DictReader(lists.splitlines())
        if line["total"] in ("reg_tot", "confnotc_tot")
    }
    assert (ends["regtot_automatic"], ends["confnotc_update"]) == ("2024", "2024")
    assert (ends["regtot_dmv"], ends["confnotc_nochange"]) == ("", "")
