"""The lists of known errors and corrections name real errors, whole places and survey columns."""

from collections import defaultdict
import csv
from fnmatch import filter as fnmatch_filter
from fnmatch import fnmatch
import json
from pathlib import Path
import re

import duckdb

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
    # Maine's row for voters overseas has only the state's code.
    "places": r"((?!00)\d{10}(;(?!00)\d{10})*|(?!00)\d\d)?",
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
    assert re.fullmatch(KNOWN_ERROR["places"], "00") is None
    assert re.fullmatch(KNOWN_ERROR["places"], "23") is not None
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
            corrected[row["erratum_id"]].add(
                (row["FIPSCode"], row["Jurisdiction_Name"], row["canonical_geo_id"])
            )
    for erratum_id, places in corrected.items():
        error = errors[erratum_id]
        assert error["scope"] != "jurisdiction" or len(places) == 1, erratum_id
        if error["scope"] != "statewide":
            # Some towns have a short code of their own, which the list has no room for.
            codes = {
                canonical if len(canonical) == 10 else code
                for code, _, canonical in places
                if len(code) == 10
            }
            assert codes <= set(error["places"].split(";")), erratum_id


def test_each_place_that_the_evidence_names_is_listed():
    for row in read("upstream_errata.csv"):
        named = re.findall(r"\b\d{4}\|[A-Z]{2}\|(\d{10})\b", row["evidence_summary"])
        assert set(named) <= set(row["places"].split(";")), row["erratum_id"]


def test_a_repeated_row_is_not_taken_for_an_exchanged_one():
    # Exchanged numbers still add up to a state's total. A copy or an earlier survey's numbers don't.
    evidence = {row["erratum_id"]: row["evidence_summary"] for row in read("upstream_errata.csv")}
    for row in read("corrections.csv"):
        if row["cause"] != "size":
            repeated = "number for number" in evidence[row["erratum_id"]]
            assert repeated == (row["cause"] in {"copied", "old_year"}), row["erratum_id"]
        if row["cause"] == "old_year":
            assert re.search(r"an earlier survey|filed for \d{4}", evidence[row["erratum_id"]]), (
                row["erratum_id"]
            )


def test_each_correction_says_what_to_do_and_where():
    for row in read("corrections.csv"):
        assert re.fullmatch(PLACE[row["level"]], row["canonical_geo_id"]), row
        assert row["cause"] in {"rows", "copied", "old_year", "size"}, row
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


def test_registration_conflicts_over_one_percent_withhold_the_affected_state_counts():
    # EAVS 2004-2024 v2.0. Compare each conflict sum with its own statewide
    # denominator. George County crosses 1% for active voters only.
    both = {"regist_actv", "regist_tot"}
    expected = {
        ("2008", "CA"): both,
        ("2008", "NC"): both,
        ("2008", "WI"): both,
        ("2008", "WV"): both,
        ("2010", "OH"): both,
        ("2012", "CA"): both,
        ("2012", "VT"): both,
        ("2014", "MS"): {"regist_actv"},
    }
    held = defaultdict(set)
    for row in read("corrections.csv"):
        key = row["Year"], row["State_Abbr"]
        if key in expected and row["level"] == "state_total" and row["action"] == "blank":
            patterns = row["columns"].split(";")
            held[key].update(c for c in both if any(fnmatch(c, p) for p in patterns))
    assert held == expected


def test_each_column_is_one_of_the_survey_or_names_a_group():
    contract = json.loads((ASSETS.parents[1] / "sources" / "timeseries.json").read_text())
    survey = {column["name"] for column in contract["schema"][0]["properties"]}
    patterns = {part for row in read("corrections.csv") for part in row["columns"].split(";")}
    assert patterns <= COLUMN_GROUPS | SMALLER_GROUPS | survey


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
    dn_office = {
        (r["Year"], r["State_Abbr"], r["FIPSCode"][:5]) for r in doubtful if r["eavs_row_id"]
    }
    dn_state = {(r["Year"], r["State_Abbr"]) for r in doubtful if not r["eavs_row_id"]}
    for row in answers:
        assert row["category"] in allowed, row
        if row["category"] == "doubtful_logged":
            joined = (row["year"], row["state_abbr"], row["place_id"][:5]) in dn_office or (
                row["place_id"] == "all" and (row["year"], row["state_abbr"]) in dn_state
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


def find_doubtful_correction_overlaps(
    doubtful_rows: list[dict[str, str]],
    correction_rows: list[dict[str, str]],
) -> list[tuple[str, str, str, str, str, str]]:
    """Return doubtful entries already covered by row or state_total corrections."""
    row_index: dict[tuple[str, str, str, str], list[tuple[str, list[str]]]] = defaultdict(list)
    state_index: dict[tuple[str, str], list[tuple[str, list[str]]]] = defaultdict(list)
    for corr in correction_rows:
        patterns = corr["columns"].split(";")
        if corr["level"] == "row":
            key = (corr["Year"], corr["State_Abbr"], corr["FIPSCode"], corr["Jurisdiction_Name"])
            row_index[key].append((corr["erratum_id"], patterns))
        elif corr["level"] == "state_total":
            state_index[(corr["Year"], corr["State_Abbr"])].append((corr["erratum_id"], patterns))

    overlaps: list[tuple[str, str, str, str, str, str]] = []
    for row in doubtful_rows:
        question = row["question"]
        if row["eavs_row_id"]:
            parts = row["eavs_row_id"].split("|")
            name = parts[3] if len(parts) > 3 else ""
            candidates = row_index[(row["Year"], row["State_Abbr"], row["FIPSCode"], name)]
            level = "row"
        else:
            candidates = state_index[(row["Year"], row["State_Abbr"])]
            level = "state_total"
        for erratum_id, patterns in candidates:
            if any(fnmatch(question, pat) for pat in patterns):
                key = (level, row["Year"], row["State_Abbr"], row["eavs_row_id"], question)
                overlaps.append((*key, erratum_id))
    return overlaps


def test_doubtful_numbers_disjoint_from_corrections():
    assert not find_doubtful_correction_overlaps(
        read("doubtful_numbers.csv"), read("corrections.csv")
    )
    dn_keys = ("eavs_row_id", "Year", "State_Abbr", "FIPSCode", "question")
    c_keys = (
        "erratum_id",
        "Year",
        "State_Abbr",
        "level",
        "FIPSCode",
        "Jurisdiction_Name",
        "columns",
    )
    planted_dn = [
        dict(zip(dn_keys, v))
        for v in [
            ("2010|MA|2502357600|ROCHESTER TOWN|1", "2010", "MA", "2502357600", "turnout_mail"),
            ("2020|KS|2018900000|STEVENS COUNTY|1", "2020", "KS", "2018900000", "confnotc_udeliv"),
            ("", "2018", "NM", "", "remov_tot"),
            ("", "2020", "KS", "", "mail_rej_tot"),
        ]
    ]
    planted_c = [
        dict(zip(c_keys, v))
        for v in [
            ("MA_EX", "2010", "MA", "row", "2502357600", "ROCHESTER TOWN", "mail_ret;turnout_mail"),
            ("KS_GL", "2020", "KS", "row", "2018900000", "STEVENS COUNTY", "confnotc_*"),
            ("NM_GL", "2018", "NM", "state_total", "", "", "remov_*"),
        ]
    ]
    got = find_doubtful_correction_overlaps(planted_dn, planted_c)
    assert [(x[0], x[1], x[2], x[4], x[5]) for x in got] == [
        ("row", "2010", "MA", "turnout_mail", "MA_EX"),
        ("row", "2020", "KS", "confnotc_udeliv", "KS_GL"),
        ("state_total", "2018", "NM", "remov_tot", "NM_GL"),
    ]


def test_remapped_ten_digit_places_use_canonical_geo_id():
    errors = {row["erratum_id"]: row for row in read("upstream_errata.csv")}
    corrections = read("corrections.csv")
    canon_by_err = defaultdict(set)
    for r in corrections:
        if len(r["canonical_geo_id"]) == 10:
            canon_by_err[r["erratum_id"]].add(r["canonical_geo_id"])
    remapped = [
        r
        for r in corrections
        if len(r["FIPSCode"]) == len(r["canonical_geo_id"]) == 10
        and r["FIPSCode"] != r["canonical_geo_id"]
        and errors[r["erratum_id"]]["scope"] != "statewide"
    ]
    assert remapped
    for r in remapped:
        eid, listed = r["erratum_id"], set(errors[r["erratum_id"]]["places"].split(";"))
        assert r["canonical_geo_id"] in listed, (eid, r["canonical_geo_id"])
        if r["FIPSCode"] not in canon_by_err[eid]:
            assert r["FIPSCode"] not in listed, (eid, r["FIPSCode"])

    opt = lambda v: v.strip() or None
    schemas = {
        "upstream_errata": (
            "erratum_id VARCHAR, state_abbr VARCHAR, years VARCHAR, "
            "scope VARCHAR, places VARCHAR, marks VARCHAR"
        ),
        "corrections": (
            'erratum_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, '
            'level VARCHAR, "FIPSCode" VARCHAR, canonical_geo_id VARCHAR, action VARCHAR, columns VARCHAR'
        ),
        "historical_places": (
            "canonical_geo_id VARCHAR, geo_resolution VARCHAR, county_fips_2022 VARCHAR"
        ),
        "ct_towns": "legacy_cousub_fips VARCHAR, planning_region_fips VARCHAR",
        "eavs_geo_bridge": "canonical_geo_id VARCHAR, county_fips_2022 VARCHAR",
        "split_cities": "place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN",
    }
    rows = {
        "upstream_errata": [
            (
                r["erratum_id"],
                r["state_abbr"],
                r["years"],
                r["scope"],
                opt(r["places"]),
                opt(r["marks"]),
            )
            for r in errors.values()
        ],
        "corrections": [
            (
                r["erratum_id"],
                int(r["Year"]),
                r["State_Abbr"],
                r["level"],
                opt(r["FIPSCode"]),
                opt(r["canonical_geo_id"]),
                opt(r["action"]),
                opt(r["columns"]),
            )
            for r in corrections
        ],
        "historical_places": [
            (r["canonical_geo_id"], r["geo_resolution"], opt(r["county_fips_2022"]))
            for r in read("historical_geo_overrides.csv")
        ],
        "ct_towns": [
            (r["legacy_cousub_fips"], r["planning_region_fips"])
            for r in read("ct_town_planning_region_fips.csv")
        ],
    }
    with duckdb.connect() as con:
        con.execute("CREATE MACRO code(v) AS lower(trim(CAST(v AS VARCHAR)))")
        con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
        for table, ddl in schemas.items():
            con.execute(f"CREATE TABLE {table} ({ddl})")
        for table, data in rows.items():
            marks = ", ".join("?" * len(data[0]))
            con.executemany(f"INSERT INTO {table} VALUES ({marks})", data)
        for name in ("known_errors", "county_errors"):
            sql = (ROOT / "answers" / "tables" / f"{name}.sql").read_text(encoding="utf-8")
            con.execute(f"CREATE VIEW {name} AS {sql}")
        me_2008 = {
            c
            for (c,) in con.execute(
                'SELECT county_fips_2022 FROM county_errors WHERE "Year" = 2008 AND "State_Abbr" = \'ME\''
            ).fetchall()
        }
    assert "23019" in me_2008 and "23031" not in me_2008


def test_vendored_geo_assets_schema_and_integrity():
    with (ASSETS / "ct_town_planning_region_fips.csv").open(newline="", encoding="utf-8") as handle:
        ct_reader = csv.DictReader(handle)
        assert ct_reader.fieldnames == ["legacy_cousub_fips", "planning_region_fips", "town_name"]
        ct_rows = list(ct_reader)
    assert len(ct_rows) == len({r["legacy_cousub_fips"] for r in ct_rows}) == 169
    for row in ct_rows:
        assert re.fullmatch(r"09\d{8}", row["legacy_cousub_fips"]), row
        assert re.fullmatch(r"091[1-9]0", row["planning_region_fips"]), row
        assert row["town_name"].strip(), row

    expected_fields = [
        "state_abbr",
        "jurisdiction_name",
        "min_year",
        "max_year",
        "canonical_geo_id",
        "county_fips_2020",
        "county_fips_2022",
        "geo_resolution",
        "notes",
    ]
    with (ASSETS / "historical_geo_overrides.csv").open(newline="", encoding="utf-8") as handle:
        ov_reader = csv.DictReader(handle)
        assert ov_reader.fieldnames == expected_fields
        ov_rows = list(ov_reader)
    assert len(ov_rows) == 145
    for row in ov_rows:
        assert int(row["min_year"]) <= int(row["max_year"]), row
        assert row["canonical_geo_id"].strip(), row
    me_pairs = {
        (r["jurisdiction_name"], r["canonical_geo_id"], r["county_fips_2022"])
        for r in ov_rows
        if r["state_abbr"] == "ME"
    }
    assert ("OLD TOWN", "2301955225", "23019") in me_pairs
    assert ("OLD ORCHARD BEACH", "2303155085", "23031") in me_pairs
    [shannon] = [
        r for r in ov_rows if r["state_abbr"] == "SD" and r["jurisdiction_name"] == "SHANNON COUNTY"
    ]
    assert (shannon["county_fips_2020"], shannon["county_fips_2022"]) == ("46102", "46102")
    [bedford] = [
        r for r in ov_rows if r["state_abbr"] == "VA" and r["jurisdiction_name"] == "BEDFORD CITY"
    ]
    assert (bedford["county_fips_2020"], bedford["county_fips_2022"]) == ("51515", "51019")


def test_county_codes_keeps_oglala_lakota_name_and_drops_46113():
    with (ASSETS / "historical_geo_overrides.csv").open(newline="", encoding="utf-8") as handle:
        hist_rows = [
            (
                r["county_fips_2020"] or None,
                r["county_fips_2022"] or None,
                r["geo_resolution"],
                r["jurisdiction_name"],
            )
            for r in csv.DictReader(handle)
        ]
    with duckdb.connect() as con:
        con.execute(
            "CREATE TABLE historical_places (county_fips_2020 VARCHAR, county_fips_2022 VARCHAR, "
            "geo_resolution VARCHAR, jurisdiction_name VARCHAR)"
        )
        con.executemany("INSERT INTO historical_places VALUES (?, ?, ?, ?)", hist_rows)
        con.execute(
            "CREATE TABLE eavs_geo_bridge (county_fips_2020 VARCHAR, county_fips_2022 VARCHAR)"
        )
        con.execute("CREATE TABLE county_cvap (county_fips_2022 VARCHAR)")
        con.execute("CREATE TABLE county_district_people (county_fips_2022 VARCHAR)")
        con.execute("CREATE TABLE usda_rucc (county_fips_2022 VARCHAR, name VARCHAR)")
        con.execute("CREATE TABLE usda_uic (county_fips_2022 VARCHAR, name VARCHAR)")
        con.execute(
            "INSERT INTO usda_rucc VALUES ('46102', 'OGLALA LAKOTA COUNTY'), ('51019', 'BEDFORD COUNTY')"
        )
        con.execute(
            'CREATE TABLE dim_state (state_fips VARCHAR, "State_Abbr" VARCHAR); '
            "INSERT INTO dim_state VALUES ('09','CT'),('23','ME'),('25','MA'),"
            "('33','NH'),('44','RI'),('46','SD'),('50','VT'),('51','VA');"
        )
        con.create_function(
            "initcap",
            lambda s: s.title() if s is not None else None,
            parameters=["VARCHAR"],
            return_type="VARCHAR",
        )
        county_codes_sql = (
            (ROOT / "answers" / "tables" / "county_codes.sql")
            .read_text(encoding="utf-8")
            .replace(") v\n", ") v (column1, column2)\n")
            .replace("first_value(", "first(")
        )
        con.execute("CREATE VIEW county_codes AS " + county_codes_sql)
        con.execute(
            "CREATE VIEW dim_county_2020 AS "
            + (ROOT / "answers" / "tables" / "dim_county_2020.sql").read_text(encoding="utf-8")
        )
        rows = {
            r[0]: (r[1], r[2])
            for r in con.execute(
                "SELECT county_fips_2020, county_name, is_historical_override FROM dim_county_2020"
            ).fetchall()
        }
    assert "46113" not in rows
    assert rows["46102"] == ("OGLALA LAKOTA COUNTY", False)
    assert rows["51515"] == ("Bedford City", True)
    assert rows["09001"] == ("Fairfield County", False)


def _moved_columns_for_pattern(patterns_str: str, all_survey_cols: set[str]) -> set[str]:
    patterns = patterns_str.split(";")
    excluded = [pat[1:] for pat in patterns if pat.startswith("!")]
    included = [pat for pat in patterns if not pat.startswith("!")]
    return {
        col
        for col in all_survey_cols
        if any(fnmatch(col, pat) for pat in included)
        and not any(fnmatch(col, pat) for pat in excluded)
    }


def test_cause_rows_corrections_do_not_overlap_survey_moved_rows():
    """Rows already repaired by survey_moved_rows.csv must not also be blanked as cause='rows'."""
    # CT_2018_TOTALS_ADDED_UP_OVER_TWO_TOWNS is a legitimate exception: survey_moved_rows.csv
    # moves individual registration sources while reg_tot/reg_valid were pre-summed over two towns.
    allowed_exceptions = {"CT_2018_TOTALS_ADDED_UP_OVER_TWO_TOWNS"}
    contract = json.loads((ROOT / "sources" / "timeseries.json").read_text(encoding="utf-8"))
    all_survey_cols = {prop["name"] for prop in contract["schema"][0]["properties"]}
    moved_by_row: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    with (ROOT / "sources" / "survey_moved_rows.csv").open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            parts = row["eavs_row_id"].split("|")
            if len(parts) >= 4:
                moved_by_row[(parts[0], parts[1], parts[2], parts[3])].update(
                    _moved_columns_for_pattern(row["columns"], all_survey_cols)
                )

    overlaps = []
    for row in read("corrections.csv"):
        if row["level"] != "row" or row["cause"] != "rows":
            continue
        if row["erratum_id"] in allowed_exceptions:
            continue
        key = (row["Year"], row["State_Abbr"], row["FIPSCode"], row["Jurisdiction_Name"])
        moved_cols = moved_by_row.get(key)
        if not moved_cols:
            continue
        for pat in row["columns"].split(";"):
            matched = sorted(col for col in moved_cols if fnmatch(col, pat))
            if matched:
                overlaps.append((row["erratum_id"], key, pat, matched[:5]))
    assert not overlaps, overlaps[:10]


def test_state_total_blanks_have_supporting_row_blanks_or_documented_state_check():
    """No state_total blank may silently orphan a column that has zero row blanks (e.g., NJ 2020)."""
    # Documented non-statewide state-level exceptions (state-total-only checks and breakdown carryovers).
    documented_state_checks = {
        ("AL_2004_BALLOTS_TOTAL_OFF", "turnout_*"),
        ("NM_2004_BALLOTS_TOTAL_OFF", "turnout_*"),
        ("HI_2006_BALLOTS_TOTAL_OFF", "turnout_*"),
        ("DC_2008_BALLOTS_TOTAL_OFF", "turnout_*"),
        ("IL_2008_BALLOTS_TOTAL_OFF", "turnout_*"),
        ("MS_2012_BALLOTS_TOTAL_OFF", "turnout_*"),
        ("HI_2014_BALLOTS_TOTAL_OFF", "turnout_*"),
        ("AR_2018_BALLOTS_TOTAL_OFF", "turnout_*"),
        ("SD_2006_BALLOTS_DO_NOT_FIT", "turnout_ev"),
        ("NM_2012_BALLOTS_DO_NOT_FIT", "turnout_allmail"),
        ("NM_2012_BALLOTS_DO_NOT_FIT", "turnout_ed"),
        ("WA_2016_CLARK_REGIST_TOO_HIGH", "regist_inctv"),
    }
    errors = {row["erratum_id"]: row for row in read("upstream_errata.csv")}
    corrections = read("corrections.csv")
    row_blanks: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for row in corrections:
        if row["level"] == "row" and row["action"] == "blank":
            row_blanks[(row["erratum_id"], row["Year"], row["State_Abbr"])].update(
                row["columns"].split(";")
            )

    orphans = []
    for row in corrections:
        if row["level"] != "state_total" or row["action"] != "blank":
            continue
        if errors[row["erratum_id"]]["scope"] == "statewide":
            continue
        rcols = row_blanks[(row["erratum_id"], row["Year"], row["State_Abbr"])]
        for col in row["columns"].split(";"):
            if (row["erratum_id"], col) in documented_state_checks:
                continue
            if not any(fnmatch(col, rc) or fnmatch(rc, col) for rc in rcols):
                orphans.append((row["erratum_id"], row["Year"], row["State_Abbr"], col))
    assert not orphans, orphans


def test_every_used_erratum_has_non_empty_marks_and_il_2010_cause_is_size():
    """Every erratum referenced by corrections.csv must carry marks (unless answers_lost)."""
    errors = {row["erratum_id"]: row for row in read("upstream_errata.csv")}
    corrections = read("corrections.csv")
    used = {row["erratum_id"] for row in corrections}
    missing_marks = sorted(eid for eid in used if not errors[eid]["marks"].strip())
    assert not missing_marks, missing_marks

    il_causes = {
        row["cause"] for row in corrections if row["erratum_id"] == "IL_2010_REJECTED_FORMS_TRADED"
    }
    assert il_causes == {"size"}, il_causes
