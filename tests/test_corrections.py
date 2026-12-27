"""The lists of known errors and corrections name real errors, whole places and survey columns."""

from collections import defaultdict
import csv
from fnmatch import filter as fnmatch_filter
from fnmatch import fnmatch
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "answers" / "assets"
# What the tables do about a known error. One without any only explains other corrections.
MARKS = {
    mark
    for path in (ROOT / "answers" / "tables").glob("*_errors.sql")
    for mark in re.findall(
        r"array_has\((?:marks|string_to_array\(marks, ';'\)), '(\w+)'\)", path.read_text()
    )
}
KNOWN_ERROR = {
    "erratum_id": r"\w+",
    "state_abbr": r"[A-Z]{2}",
    "years": r"20\d{2}(;20\d{2})*",
    "scope": "statewide|jurisdiction|multi_jurisdiction",
    # A code that starts with 00 has lost its state, so it would match no place.
    "places": r"((?!00)\d{10}(;(?!00)\d{10})*)?",
    "affected_columns": r"[^;]+(;[^;]+)*",
    "marks": r"(\w+(;\w+)*)?",
    # Whether the filed numbers can't all be right, or we judge one of them to be wrong.
    "basis": "contradiction|judgment",
    "severity": "critical|high|moderate|low",
    "pipeline_handling": ".+",
    "evidence_summary": ".+",
    "source_reference": ".+",
}
# The survey names its columns by group, such as regist_tot and regist_actv. "precinct_*" is
# precinct_tot, and so on. A misspelled group would leave the wrong number in place.
COLUMN_GROUPS = {
    f"{group}_*"
    for group in (
        *("regist", "sdr", "reg", "regtot", "regnew", "regdup", "regrej", "confnotc", "remov"),
        *("turnout", "mail", "precinct", "pollplace", "dropbox", "pworker", "prov"),
    )
}
# Some errors sit in part of a group. The pattern then names a smaller group, or one column.
SMALLER_GROUPS = {"mail_rej_*", "mail_cure_*", "retrn_*", "count_*", "rej_*", "prov_rej_*"}
# The website shows the state's own number for these when a line has one.
OFFICIAL_COLUMNS = {"turnout_tot", "mail_rej_tot"}
PLACE = {"row": r"\d{5}|\d{10}|[A-Z]{2}_\w+", "county_total": r"\d{5}", "state_total": r"[A-Z]{2}"}


def read(name: str) -> list[dict[str, str]]:
    with (ASSETS / name).open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_each_known_error_is_filled_in():
    errors = read("upstream_errata.csv")
    assert len({row["erratum_id"] for row in errors}) == len(errors)
    for row in errors:
        assert list(row) == list(KNOWN_ERROR)
        for column, pattern in KNOWN_ERROR.items():
            assert re.fullmatch(pattern, row[column], re.DOTALL), (row["erratum_id"], column)
        years = row["years"].split(";")
        assert years == sorted(set(years)), row["erratum_id"]
        assert row["places"] or row["scope"] != "jurisdiction", row["erratum_id"]
        assert set(row["marks"].split(";")) - {""} <= MARKS, row["erratum_id"]


def test_each_marked_question_is_listed_as_inconsistent():
    """`survey_inconsistent_numbers` promises every marked number. It reads the questions that sources.json names."""
    sources = json.loads((ROOT / "answers" / "sources.json").read_text())
    listed = {*sources["timeseries"]["columns"], *sources["timeseries_details"]["columns"]}
    marked = {
        name
        for row in read("corrections.csv")
        for name in row["columns"].split(";")
        if "*" not in name
    }
    assert not marked - listed


def test_each_correction_belongs_to_a_known_error():
    errors = {row["erratum_id"]: row for row in read("upstream_errata.csv")}
    for row in read("corrections.csv"):
        error = errors[row["erratum_id"]]
        assert row["State_Abbr"] == error["state_abbr"], row
        assert row["Year"] in error["years"].split(";"), row


def test_each_error_lists_the_places_that_it_corrects():
    """Otherwise a place would show the reason of another one."""
    errors = {row["erratum_id"]: row for row in read("upstream_errata.csv")}
    corrected = defaultdict(set)
    for row in read("corrections.csv"):
        if row["level"] == "row":
            corrected[row["erratum_id"]].add((row["FIPSCode"], row["Jurisdiction_Name"]))
    for erratum_id, places in corrected.items():
        error = errors[erratum_id]
        assert error["scope"] != "jurisdiction" or len(places) == 1, erratum_id
        if error["scope"] != "statewide":
            # Some towns have a short code of their own, which the list has no room for.
            codes = {code for code, _ in places if len(code) == 10}
            assert codes <= set(error["places"].split(";")), erratum_id


def test_each_place_that_the_evidence_names_is_listed():
    for row in read("upstream_errata.csv"):
        named = re.findall(r"\b\d{4}\|[A-Z]{2}\|(\d{10})\b", row["evidence_summary"])
        assert set(named) <= set(row["places"].split(";")), row["erratum_id"]


def test_each_correction_says_what_to_do_and_where():
    for row in read("corrections.csv"):
        assert re.fullmatch(PLACE[row["level"]], row["canonical_geo_id"]), row
        assert row["cause"] in {"rows", "size"}, row
        # A survey row is found by its code and name, because some rows have no code.
        assert bool(row["Jurisdiction_Name"]) == (row["level"] == "row"), row
        if row["action"] == "set":
            assert row["columns"] in OFFICIAL_COLUMNS, row
            assert re.fullmatch(r"\d+", row["correct_value"]), row
        else:
            assert (row["action"], row["correct_value"]) == ("blank", ""), row


def test_each_official_number_names_its_source():
    errors = {row["erratum_id"]: row for row in read("upstream_errata.csv")}
    for row in read("corrections.csv"):
        if row["action"] == "set":
            assert "https://" in errors[row["erratum_id"]]["source_reference"], row


def test_each_corrected_place_has_its_own_numbers_in_the_evidence():
    """A visitor to one office's page reads what its number was compared with, not an example from another."""
    letters = lambda text: re.sub("[^A-Z]", "", text.upper().replace("SAINT ", "ST "))
    errors = {row["erratum_id"]: row for row in read("upstream_errata.csv")}
    offices = defaultdict(set)
    for row in read("corrections.csv"):
        if row["level"] == "row":
            code = f"{row['Year']}|{row['State_Abbr']}|{row['FIPSCode']}:"
            offices[row["erratum_id"]].add((code, row["Jurisdiction_Name"]))
    for erratum_id, places in offices.items():
        error = errors[erratum_id]
        evidence = error["evidence_summary"]
        assert not re.search("such as [A-Z]|corrections list names", evidence), erratum_id
        # One cause for a whole state is shown with the state's numbers.
        if error["scope"] == "statewide" or len(places) == 1:
            continue
        named = letters(evidence)
        for code, name in places:
            short = letters(
                re.sub(
                    r"^(CITY|TOWN|VILLAGE) OF | - .*| (COUNTY|PARISH|BOROUGH|TOWN|CITY)$", "", name
                )
            )
            assert f"({code}" in evidence or short in named, (erratum_id, name)


def test_each_count_of_votes_names_the_file_it_comes_from():
    for row in read("upstream_errata.csv"):
        if re.search(r"\d votes( for (president|U\.S\. Senate))?[;,)]", row["evidence_summary"]):
            assert "https://" in row["source_reference"], row["erratum_id"]


def test_new_evidence_has_no_long_dashes():
    used = {row["erratum_id"] for row in read("corrections.csv")}
    for row in read("upstream_errata.csv"):
        if row["erratum_id"] in used:
            assert not re.search("[\u2013\u2014]", row["evidence_summary"]), row["erratum_id"]


def test_no_place_is_corrected_twice_for_one_column():
    seen = defaultdict(set)
    for row in read("corrections.csv"):
        if row["level"] != "row":
            continue
        key = (row["Year"], row["State_Abbr"], row["FIPSCode"], row["Jurisdiction_Name"])
        columns = set(row["columns"].split(";"))
        # A group such as turnout_* holds each of its columns.
        twice = [
            (new, old)
            for new in columns
            for old in seen[key]
            if fnmatch(new, old) or fnmatch(old, new)
        ]
        assert not twice, (row["erratum_id"], key, twice)
        seen[key] |= columns


def test_each_error_names_every_column_that_it_marks():
    """A group marked for its total once hid thousands of numbers that no explanation spoke of."""
    errors = {row["erratum_id"]: row for row in read("upstream_errata.csv")}
    for row in read("corrections.csv"):
        named = errors[row["erratum_id"]]["affected_columns"].split(";")
        for column in row["columns"].split(";"):
            assert any(fnmatch(column, name) for name in named), (column, row)


def test_a_group_in_an_error_does_not_stand_next_to_its_own_columns():
    for row in read("upstream_errata.csv"):
        named = row["affected_columns"].split(";")
        for group in (name for name in named if "*" in name):
            assert fnmatch_filter(named, group) == [group], row["erratum_id"]


def test_a_state_total_is_marked_by_the_error_that_marks_its_offices():
    """The site looks for the offices behind a state's mark and drops the whole rate without any."""
    offices = defaultdict(set)
    totals = []
    for row in read("corrections.csv"):
        key = row["Year"], row["State_Abbr"]
        columns = row["columns"].split(";")
        if row["level"] == "row":
            offices[key].update((row["erratum_id"], column) for column in columns)
        elif row["level"] == "state_total" and "*" not in row["columns"]:
            totals += [(key, row["erratum_id"], column) for column in columns]
    for key, error, column in totals:
        marking = {name for name, group in offices[key] if fnmatch(column, group)}
        # An error without offices is about the state's number itself.
        if marking and any(name == error for name, _ in offices[key]):
            assert error in marking, (key, error, column, marking)


def test_each_column_is_one_of_the_survey_or_names_a_group():
    contract = json.loads((ASSETS.parents[1] / "sources" / "survey_numbers.json").read_text())
    read_options = contract["servers"][0]["customProperties"][0]["value"]
    patterns = {part for row in read("corrections.csv") for part in row["columns"].split(";")}
    assert patterns <= COLUMN_GROUPS | SMALLER_GROUPS | set(read_options["columns"])


def test_survey_answers_have_typed_category_and_doubtful_rows_join():
    allowed = {
        "state_file_error",
        "definition_mismatch",
        "common_source_error",
        "doubtful_logged",
        "upstream_resubmission",
        "geo_boundary_change",
        "low_count_noise",
        "internal_rule_verified",
    }
    with (ROOT / "sources" / "survey_answers.csv").open(newline="", encoding="utf-8") as handle:
        answers = list(csv.DictReader(handle))
    doubtful = read("doubtful_numbers.csv")
    dn_office = {(r["Year"], r["State_Abbr"], r["FIPSCode"][:5]) for r in doubtful if r["eavs_row_id"]}
    dn_state = {(r["Year"], r["State_Abbr"]) for r in doubtful if not r["eavs_row_id"]}
    for row in answers:
        assert row["category"] in allowed, row
        if row["category"] == "doubtful_logged":
            joined = (
                (row["year"], row["state_abbr"], row["place_id"][:5]) in dn_office
                or (row["place_id"] == "all" and (row["year"], row["state_abbr"]) in dn_state)
            )
            assert joined, row


def test_state_files_summary_reconciles_pre_marking_denominator():
    rows = read("state_files.csv")
    assert len(rows) == 1
    row = rows[0]
    for col in (
        "compared_before",
        "fit",
        "reviewed_kept",
        "newly_marked",
        "retracted_to_clean",
        "reattributed_or_set",
        "marks_taken_back",
    ):
        assert col in row, col
    assert int(row["compared_before"]) == (
        int(row["fit"]) + int(row["reviewed_kept"]) + int(row["newly_marked"])
    )
    assert int(row["marks_taken_back"]) == int(row["retracted_to_clean"])
