"""Tests for `lists_not_adding_up`: last list, plus new voters, minus those taken off, should give this list."""

from pathlib import Path
import shutil

from conftest import source
import duckdb
import pyarrow as pa
import pytest
from test_answer_guards import _empty, _run_docspec
from test_answer_tables import add_functions, duck_sql

import answers

LIST_COLUMNS = [
    "eavs_row_id",
    "question",
    "Year",
    "State_Abbr",
    "place_id",
    "place_name",
    "number",
    "evidence",
]


def _usable_table(
    changes: str,
    where: str = "true",
    *,
    office_code_expr: str = "'code ' || o",
    place_id_expr: str = "'place ' || o",
    place_name_expr: str = "'office ' || o",
    years: tuple[int, int, int] = (2006, 2022, 2),
    extra_sql: str = "",
) -> pa.Table:
    """Synthetic `usable_numbers` for twelve offices of one state with 10,000 voters, 1,000 new and 1,000 removed."""
    con = duckdb.connect()
    start, stop, step = years
    union_extra = f"UNION ALL {extra_sql}" if extra_sql else ""
    return con.sql(f"""
        WITH offices AS (
          SELECT * REPLACE ({changes}) FROM (
            SELECT o, y, 10000.0 AS regist_tot, 1000.0 AS reg_valid, 1000.0 AS remov_tot, 400.0 AS remov_moved, 300.0 AS remov_death, 6000.0 AS turnout_tot
            FROM range(1, 13) a(o), range({start}, {stop}, {step}) b(y)
          ) WHERE {where}
        ), base AS (
          SELECT o || '-' || y AS eavs_row_id, CAST(y AS BIGINT) AS "Year", 'AL' AS "State_Abbr",
            {office_code_expr} AS office_code, {place_name_expr} AS place_name, {place_id_expr} AS place_id,
            question, CAST(number AS DOUBLE) AS number
          FROM (UNPIVOT offices ON regist_tot, reg_valid, remov_tot, remov_moved, remov_death, turnout_tot INTO NAME question VALUE number)
        )
        SELECT * FROM base {union_extra}""").to_arrow_table()


def _empty_details() -> pa.Table:
    return source("timeseries_details", [])


def _empty_inconsistent() -> pa.Table:
    return _empty(ints="Year", strs="level eavs_row_id place_id question")


def _run_lists_duckdb(
    usable: pa.Table,
    *,
    details: pa.Table | None = None,
    inconsistent: pa.Table | None = None,
) -> list[dict]:
    con = duckdb.connect(config={"threads": 1})
    con.execute("SET integer_division = true")  # as in DocSpec
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    add_functions(con, "with_commas")
    con.register("usable_numbers", usable)
    con.register("timeseries_details", details if details is not None else _empty_details())
    con.register(
        "survey_inconsistent_numbers",
        inconsistent if inconsistent is not None else _empty_inconsistent(),
    )
    con.execute(f"CREATE TABLE survey_totals AS {duck_sql('survey_totals')}")
    return (
        con.sql(f"""
            SELECT eavs_row_id, question, "Year", "State_Abbr", place_id, place_name, number, evidence
            FROM ({duck_sql("lists_not_adding_up")})
            ORDER BY eavs_row_id, question""")
        .to_arrow_table()
        .to_pylist()
    )


def _run_lists_docspec(
    tmp_path: Path,
    usable: pa.Table,
    *,
    details: pa.Table | None = None,
    inconsistent: pa.Table | None = None,
) -> list[dict]:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    steps = [
        answers.table_step("survey_totals")[0],
        answers.table_step("lists_not_adding_up")[0],
    ]
    return _run_docspec(
        tmp_path,
        {
            "usable_numbers": usable,
            "timeseries_details": details if details is not None else _empty_details(),
            "survey_inconsistent_numbers": (
                inconsistent if inconsistent is not None else _empty_inconsistent()
            ),
        },
        steps,
        [("lists_not_adding_up", LIST_COLUMNS, ["eavs_row_id", "question"])],
    )["lists_not_adding_up"]


def named(changes: str, where: str = "true", **kwargs) -> list[tuple]:
    rows = _run_lists_duckdb(_usable_table(changes, where, **kwargs))
    return [(r["eavs_row_id"], r["question"], r["number"], r["evidence"]) for r in rows]


def test_lists_that_add_up_are_not_named() -> None:
    assert named("regist_tot AS regist_tot") == []


def test_the_number_that_breaks_the_sum_is_named_once() -> None:
    found = named("""
        CASE WHEN o = 1 AND y = 2014 THEN 4000 ELSE remov_tot END AS remov_tot,
        CASE WHEN o = 2 AND y = 2016 THEN 9000 ELSE reg_valid END AS reg_valid,
        CASE WHEN o = 3 AND y = 2018 THEN 5000 ELSE regist_tot END AS regist_tot""")
    assert found == [
        (
            "1-2014",
            "remov_tot",
            4000,
            (
                "The office reported 10,000 voters in 2012. Adding the 1,000 new registrations and taking off the 4,000 removals "
                "that it reported since then gives 7,000, but it reported 10,000 in 2014. That is 3,000 more, or 30% of the larger list (10,000). "
                "In the state's typical office in 2014, the list and this sum are less than 1% apart. "
                "With the number of removals that is usual for this office before a midterm and for a list of this size (about 1,000), "
                "the difference would be at most half as large. One of these numbers may be wrong, or the office may have changed how it counts its list."
            ),
        ),
        (
            "2-2016",
            "reg_valid",
            9000,
            (
                "The office reported 10,000 voters in 2014. Adding the 9,000 new registrations and taking off the 1,000 removals "
                "that it reported since then gives 18,000, but it reported 10,000 in 2016. That is 8,000 fewer, or 80% of the larger list (10,000). "
                "In the state's typical office in 2016, the list and this sum are less than 1% apart. "
                "With the number of new registrations that is usual for this office before a presidential election "
                "and for a list of this size (about 1,000), "
                "the difference would be at most half as large. One of these numbers may be wrong, or the office may have changed how it counts its list."
            ),
        ),
        # The sums of 2018 and of 2020 both fail, because of one list.
        (
            "3-2018",
            "regist_tot",
            5000,
            (
                "The office reported 10,000 voters in 2016. Adding the 1,000 new registrations and taking off the 1,000 removals "
                "that it reported since then gives 10,000, but it reported 5,000 in 2018. That is 5,000 fewer, or 50% of the larger list (10,000). "
                "In the state's typical office in 2018, the list and this sum are less than 1% apart. "
                "The list of 2018 also stands out from the ones nearby: 10,000 in 2016 and 10,000 in 2020. With the 2020 list in its place, "
                "the difference would be at most half as large. One of these numbers may be wrong, or the office may have changed how it counts its list."
            ),
        ),
    ]


def test_a_part_that_makes_the_total_odd_is_named_too() -> None:
    found = named("""CASE WHEN (o IN (1, 2) AND y = 2014) OR (o = 3 AND y = 2016) THEN 4000 ELSE remov_tot END AS remov_tot,
        CASE WHEN (o = 1 AND y = 2014) OR (o = 3 AND y = 2016) THEN 3400 ELSE remov_moved END AS remov_moved,
        CASE WHEN o = 2 AND y = 2014 THEN 3400 ELSE remov_death END AS remov_death""")
    assert [row[:3] for row in found] == [
        ("1-2014", "remov_moved", 3400),
        ("1-2014", "remov_tot", 4000),
        # Not its deaths: they are compared with the deaths in the county.
        ("2-2014", "remov_tot", 4000),
        ("3-2016", "remov_moved", 3400),
        ("3-2016", "remov_tot", 4000),
    ]
    midterm_whole = "This part alone is above the 1,000 that the office usually reports for all voters taken off the list before a midterm. "
    pres_whole = "This part alone is above the 1,000 that the office usually reports for all voters taken off the list before a presidential election. "
    assert found[0][3] == midterm_whole + found[1][3]
    assert found[3][3] == pres_whole + found[4][3]


def test_an_odd_list_in_the_newest_survey_does_not_hide_behind_the_one_before() -> None:
    # Turnout (6,000) > reported regist_tot (5,000) corroborates the endpoint drop.
    found = named("CASE WHEN o = 3 AND y = 2020 THEN 5000 ELSE regist_tot END AS regist_tot")
    assert [row[:3] for row in found] == [("3-2020", "regist_tot", 5000)]
    assert (
        "The list of 2020 also stands out from the ones nearby: 10,000 in 2018 and 10,000 in 2016. "
        "With the 2016 list in its place," in found[0][3]
    )


def test_reverse_chronological_distinct_neighbors_name_substituted_year() -> None:
    # Mirrors live CONCORD 03, NH 2020: odd='regist_tot before' compares 2020 against reverse-chronological
    # neighbors (1,507 in 2022 and 2,157 in 2018) and substitutes the 2018 list, not 2022.
    found = named(
        """
        CASE WHEN o = 3 AND y = 2022 THEN 1507
             WHEN o = 3 AND y = 2020 THEN 5000
             WHEN o = 3 AND y <= 2018 THEN 2157
             ELSE regist_tot END AS regist_tot,
        CASE WHEN o = 3 THEN 100 ELSE reg_valid END AS reg_valid,
        CASE WHEN o = 3 THEN 100 ELSE remov_tot END AS remov_tot,
        CASE WHEN o = 3 AND y = 2022 THEN 750
             WHEN o = 3 AND y <= 2018 THEN 1078
             ELSE turnout_tot END AS turnout_tot""",
        years=(2008, 2024, 2),
    )
    assert [row[:3] for row in found] == [("3-2020", "regist_tot", 5000)]
    assert (
        "The list of 2020 also stands out from the ones nearby: 1,507 in 2022 and 2,157 in 2018. "
        "With the 2018 list in its place, the difference would be at most half as large."
        in found[0][3]
    )


def test_singular_removal_and_new_registration_wording() -> None:
    found = named("""
        CASE WHEN o = 1 AND y = 2014 THEN 1
             WHEN o IN (1, 2) THEN 2000
             ELSE remov_tot END AS remov_tot,
        CASE WHEN o = 2 AND y = 2016 THEN 1
             WHEN o IN (1, 2) THEN 2000
             ELSE reg_valid END AS reg_valid""")
    assert [row[:3] for row in found] == [
        ("1-2014", "remov_tot", 1),
        ("2-2016", "reg_valid", 1),
    ]
    assert (
        "Adding the 2,000 new registrations and taking off the 1 removal that it reported since then gives 11,999,"
        in found[0][3]
    )
    assert "1 removals" not in found[0][3]
    assert (
        "Adding the 1 new registration and taking off the 2,000 removals that it reported since then gives 8,001,"
        in found[1][3]
    )
    assert "1 new registrations" not in found[1][3]


def test_an_office_is_compared_with_its_state() -> None:
    # Everyone's list is off by the same share, because the state counts people who move within it on one side only.
    assert named("3000 AS remov_tot") == []
    # In a +20% typical-gap state, an office whose removals drop from 3,000 to 800 has raw gap -2%,
    # which substituting typical 3,000 would WORSEN to +20% (Morgan IN bug) -> must NOT attribute!
    assert named("CASE WHEN o = 1 AND y = 2014 THEN 800 ELSE 3000 END AS remov_tot") == []
    # Conversely, when removals spike to 6,000 (+50% raw gap in a +20% state), substituting 3,000 cuts the
    # raw gap from 50% to 20% (<= 50% of raw gap) AND cuts the peer-adjusted off from 30% to 0%.
    found = named("CASE WHEN o = 1 AND y = 2014 THEN 6000 ELSE 3000 END AS remov_tot")
    assert [row[:3] for row in found] == [("1-2014", "remov_tot", 6000)]
    assert (
        "In the state's typical office in 2014, the list is about 20% above this sum."
        in found[0][3]
    )


def test_what_cannot_be_told_is_not_named() -> None:
    wrong = "CASE WHEN o = 1 AND y = 2014 THEN 4000 ELSE remov_tot END AS remov_tot"
    assert named(wrong, "o <= 9") == [], "too few offices to know what is usual in the state"
    only_two = "CASE WHEN o = 3 AND y = 2012 THEN 5000 ELSE regist_tot END AS regist_tot"
    assert named(only_two, "y <= 2012", years=(2010, 2022, 2)) == [], (
        "either of two lists can be the odd one"
    )


def test_permanent_step_change_and_ambiguous_two_candidate_tie_emit_nothing() -> None:
    # Permanent step-change (20,000 -> 20,000 -> 10,000 -> 10,000) in a -5% state: neither side sits outside its neighbors.
    step_change = named("""
        CASE WHEN o = 1 AND y <= 2014 THEN 20000 ELSE 10000 END AS regist_tot,
        CASE WHEN o = 1 AND y <= 2014 THEN 3000 ELSE 1500 END AS reg_valid,
        CASE WHEN o = 1 AND y <= 2014 THEN 2000 ELSE 1000 END AS remov_tot""")
    assert step_change == []

    # Exact two-candidate tie: with least(voters, voters_before) = 10,000, usual is 5,000 for both
    # reg_valid and remov_tot. Shifting reg_valid (+4,000 -> 9,000) and remov_tot (-4,000 -> 1,000)
    # creates gap = -7,000/11,000, and each substitution leaves 3,000/11,000 < 3,500/11,000 equally.
    tied = named("""
        CASE WHEN o = 1 AND y = 2014 THEN 11000 ELSE 10000 END AS regist_tot,
        CASE WHEN o = 1 AND y = 2014 THEN 9000 ELSE 5000 END AS reg_valid,
        CASE WHEN o = 1 AND y = 2014 THEN 1000 ELSE 5000 END AS remov_tot""")
    assert tied == []

    # Non-tautological positive control: if only reg_valid shifts, it is unambiguously named.
    unambiguous = named("""
        CASE WHEN o = 1 AND y = 2014 THEN 11000 ELSE 10000 END AS regist_tot,
        CASE WHEN o = 1 AND y = 2014 THEN 9500 ELSE 5000 END AS reg_valid,
        CASE WHEN o = 1 AND y = 2014 THEN 5000 ELSE 5000 END AS remov_tot""")
    assert [row[:3] for row in unambiguous] == [("1-2014", "reg_valid", 9500)]


def test_year_before_attribution_preserves_prior_place_id_and_place_name() -> None:
    usable = _usable_table(
        "CASE WHEN o = 3 AND y = 2010 THEN 5000 ELSE regist_tot END AS regist_tot",
        years=(2010, 2022, 2),
        place_id_expr="CASE WHEN o = 3 AND y = 2010 THEN 'old-place-3' ELSE 'new-place-' || o END",
        place_name_expr="CASE WHEN o = 3 AND y = 2010 THEN 'Old Office 3' ELSE 'New Office ' || o END",
    )
    rows = _run_lists_duckdb(usable)
    assert len(rows) == 1
    row = rows[0]
    assert (row["eavs_row_id"], row["question"], row["Year"], row["number"]) == (
        "3-2010",
        "regist_tot",
        2010,
        5000.0,
    )
    assert (row["place_id"], row["place_name"]) == ("old-place-3", "Old Office 3")
    assert (
        "also stands out from the ones nearby: 10,000 in 2012 and 10,000 in 2014. "
        "With the 2014 list in its place," in row["evidence"]
    )


def test_duplicate_office_year_and_na_office_code_are_excluded() -> None:
    # Two distinct offices sharing office_code='NA', a blank code, and a duplicate ('AL', 'code 4', 2016)
    # must never interleave or emit false flags, while valid office 1 still triggers.
    extra = """
        SELECT 'dup-4-2016' AS eavs_row_id, 2016::BIGINT AS "Year", 'AL' AS "State_Abbr",
          'code 4' AS office_code, 'office 4 dup' AS place_name, 'place 4' AS place_id,
          'regist_tot' AS question, 4000.0 AS number
        UNION ALL
        SELECT 'na-a-2014', 2014::BIGINT, 'AL', 'NA', 'NA Office A', 'na-a', 'regist_tot', 10000.0
        UNION ALL
        SELECT 'na-b-2016', 2016::BIGINT, 'AL', 'NA', 'NA Office B', 'na-b', 'regist_tot', 4000.0
        UNION ALL
        SELECT 'na-b-2016', 2016::BIGINT, 'AL', 'NA', 'NA Office B', 'na-b', 'reg_valid', 1000.0
        UNION ALL
        SELECT 'na-b-2016', 2016::BIGINT, 'AL', 'NA', 'NA Office B', 'na-b', 'remov_tot', 1000.0
        UNION ALL
        SELECT 'na-a-2018', 2018::BIGINT, 'AL', 'NA', 'NA Office A', 'na-a', 'regist_tot', 10000.0
        UNION ALL
        SELECT 'blank-2016', 2016::BIGINT, 'AL', '   ', 'Blank Office', 'blank', 'regist_tot', 4000.0
    """
    usable = _usable_table(
        "CASE WHEN o = 1 AND y = 2014 THEN 4000 ELSE remov_tot END AS remov_tot",
        extra_sql=extra,
    )
    rows = _run_lists_duckdb(usable)
    assert [(r["eavs_row_id"], r["question"], r["number"]) for r in rows] == [
        ("1-2014", "remov_tot", 4000.0)
    ]


def test_negative_expected_and_voters_equal_expected_prose() -> None:
    # Negative expected: 10,000 + 1,000 - 22,482 = -11,482 must format with a comma.
    neg = named("CASE WHEN o = 1 AND y = 2014 THEN 22482 ELSE remov_tot END AS remov_tot")
    assert [row[:3] for row in neg] == [("1-2014", "remov_tot", 22482)]
    assert "gives -11,482, but it reported 10,000 in 2014." in neg[0][3]
    assert "-11482" not in neg[0][3]
    assert "That is 21,482 more, or 215% of the larger list (10,000)." in neg[0][3]

    # Exact match in a skewed state (+20% typical gap): raw gap is 0%, so substituting typical removals
    # would WORSEN the raw gap (0% -> 20%) and must NOT emit an attribution.
    matched = named("CASE WHEN o = 1 AND y = 2014 THEN 1000 ELSE 3000 END AS remov_tot")
    assert matched == []


def test_non_consecutive_years_and_hiatus_bounds() -> None:
    # Missing 2014 creates a 4-year gap to 2016: 2016 must not pair with 2012.
    skipped_prior = named(
        "CASE WHEN o = 1 AND y = 2016 THEN 4000 ELSE remov_tot END AS remov_tot",
        where="NOT (o = 1 AND y = 2014)",
    )
    assert skipped_prior == []

    # Decade-long hiatus (2004, 2018, 2020): 2004 is > 4 years before 2018 so cannot anchor 2020.
    hiatus = named(
        "CASE WHEN o = 3 AND y = 2020 THEN 5000 ELSE regist_tot END AS regist_tot",
        where="o <> 3 OR y IN (2004, 2018, 2020)",
        years=(2004, 2022, 2),
    )
    assert hiatus == []

    # Single skipped survey (2014, 2018, 2020: 2018 - 2014 = 4 <= 4) still catches the 2020 anomaly.
    one_skip = named(
        "CASE WHEN o = 3 AND y = 2020 THEN 5000 ELSE regist_tot END AS regist_tot",
        where="o <> 3 OR y IN (2014, 2018, 2020)",
        years=(2010, 2022, 2),
    )
    assert [row[:3] for row in one_skip] == [("3-2020", "regist_tot", 5000)]
    assert (
        "also stands out from the ones nearby: 10,000 in 2018 and 10,000 in 2014." in one_skip[0][3]
    )


def test_size_floor_catches_latest_cycle_collapse_and_usual_requires_two_other_years() -> None:
    # Latest-cycle regist_tot collapse below 1,000 (10,000 -> 500) is caught via c.size >= 1000.
    collapsed = named("CASE WHEN o = 3 AND y = 2020 THEN 500 ELSE regist_tot END AS regist_tot")
    assert [row[:3] for row in collapsed] == [("3-2020", "regist_tot", 500)]
    assert "but it reported 500 in 2020. That is 9,500 fewer," in collapsed[0][3]

    # Fewer than 2 other same-kind (midterm) years with remov_tot must NOT attribute.
    one_other_year = named(
        "CASE WHEN o = 1 AND y = 2014 THEN 4000 WHEN o = 1 AND y = 2006 THEN NULL ELSE remov_tot END AS remov_tot",
        where="y <= 2014",
    )
    assert one_other_year == []

    # Positive control: with 2 other same-kind midterm years (2006 and 2010), 2014 IS caught.
    two_other_years = named(
        "CASE WHEN o = 1 AND y = 2014 THEN 4000 ELSE remov_tot END AS remov_tot",
        where="y <= 2014",
    )
    assert [row[:3] for row in two_other_years] == [("1-2014", "remov_tot", 4000)]


def test_docspec_datafusion_parity_for_lists_not_adding_up(tmp_path: Path) -> None:
    usable = _usable_table(
        """
        CASE WHEN o = 1 AND y = 2014 THEN 22482 ELSE remov_tot END AS remov_tot,
        CASE WHEN o = 1 AND y = 2014 THEN 19000 ELSE remov_moved END AS remov_moved,
        CASE WHEN o = 2 AND y = 2016 THEN 9000 ELSE reg_valid END AS reg_valid,
        CASE WHEN o = 3 AND y = 2010 THEN 5000
             WHEN o = 4 AND y = 2020 THEN 500
             WHEN o = 5 AND y <= 2014 THEN 20000
             ELSE regist_tot END AS regist_tot""",
        years=(2006, 2022, 2),
        where="o <> 3 OR y >= 2010",
        place_id_expr="CASE WHEN o = 3 AND y = 2010 THEN 'old-3' ELSE 'place-' || o END",
        place_name_expr="CASE WHEN o = 3 AND y = 2010 THEN 'Old County 3' ELSE 'County ' || o END",
    )
    duck_rows = _run_lists_duckdb(usable)
    docspec_rows = _run_lists_docspec(tmp_path, usable)
    assert docspec_rows == duck_rows
    assert [
        (r["eavs_row_id"], r["question"], r["Year"], r["place_id"], r["place_name"], r["number"])
        for r in docspec_rows
    ] == [
        ("1-2014", "remov_moved", 2014, "place-1", "County 1", 19000.0),
        ("1-2014", "remov_tot", 2014, "place-1", "County 1", 22482.0),
        ("2-2016", "reg_valid", 2016, "place-2", "County 2", 9000.0),
        ("3-2010", "regist_tot", 2010, "old-3", "Old County 3", 5000.0),
        ("4-2020", "regist_tot", 2020, "place-4", "County 4", 500.0),
    ]
    assert "gives -11,482, but it reported 10,000 in 2014." in docspec_rows[1]["evidence"]

    # Also verify skewed-state DocSpec DataFusion parity (worsening substitution blocked; spike caught).
    skewed_dir = tmp_path / "skewed"
    skewed_dir.mkdir()
    skewed = _usable_table("CASE WHEN o = 1 AND y = 2014 THEN 6000 ELSE 3000 END AS remov_tot")
    skewed_docspec = _run_lists_docspec(skewed_dir, skewed)
    assert skewed_docspec == _run_lists_duckdb(skewed)
    assert len(skewed_docspec) == 1
    assert "the list is about 20% above this sum." in skewed_docspec[0]["evidence"]


@pytest.mark.parametrize("engine", ["duckdb", "docspec"])
def test_end_to_end_survey_unusual_numbers_integration(tmp_path: Path, engine: str) -> None:
    if engine == "docspec" and shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")

    # 12 offices x 6 surveys (2010..2020):
    # - Office 1 (2014): remov_tot=4,000 + remov_moved=3,400 -> lists_not_adding_up -> survey_unusual_numbers (E5).
    # - Office 2 (2016): reg_valid=9,000 -> also in doubtful_numbers -> FULL JOIN merges to checked_one_by_one (E4), 0 PK collisions.
    # - Office 3 (2014): regist_tot=5,000 -> marked in survey_inconsistent_numbers -> omitted from usable_numbers, does NOT smear 3-2016.
    # - Office 4 (2014): remov_tot=4,000 -> marked in survey_inconsistent_numbers -> excluded from survey_unusual_numbers.
    ts_rows = []
    geo_ids = []
    for o in range(1, 13):
        for y in range(2006, 2022, 2):
            regist_tot = 5000.0 if (o, y) == (3, 2014) else 10000.0
            reg_valid = 9000.0 if (o, y) == (2, 2016) else 1000.0
            remov_tot = 4000.0 if (o, y) in ((1, 2014), (4, 2014)) else 1000.0
            remov_moved = 3400.0 if (o, y) == (1, 2014) else 400.0
            ts_rows.append(
                {
                    "eavs_row_id": f"{o}-{y}",
                    "Year": y,
                    "State_Abbr": "AL",
                    "FIPSCode": f"01{o:03d}00000",
                    "Jurisdiction_Name": f"Office {o}",
                    "regist_tot": regist_tot,
                    "reg_valid": reg_valid,
                    "remov_tot": remov_tot,
                    "remov_moved": remov_moved,
                }
            )
            geo_ids.append(f"01{o:03d}")

    surveys = source("timeseries", ts_rows)
    jurisdictions = surveys
    for col in ("canonical_geo_id", "county_fips_2020", "county_fips_2022"):
        jurisdictions = jurisdictions.append_column(col, pa.array(geo_ids))

    office_signals = _empty(
        ints="Year other_surveys",
        floats="number usual_number lowest_other highest_other",
        strs="eavs_row_id question State_Abbr place_id place_name reason evidence",
    )
    plain_signals = office_signals.select(LIST_COLUMNS)
    given = {
        "timeseries": surveys,
        "timeseries_details": source(
            "timeseries_details", [{"eavs_row_id": row["eavs_row_id"]} for row in ts_rows]
        ),
        "jurisdictions": jurisdictions,
        "county_deaths": _empty(ints="Year", floats="deaths", strs="county_fips"),
        "bridge_county_2020_2022": _empty(
            strs="county_fips_2020 county_fips_2022", floats="voter_share_of_2020_county"
        ),
        "state_mail_ballots": _empty(
            ints="Year",
            floats=(
                "state_admin_mail_sent state_admin_mail_returned "
                "state_admin_mail_accepted state_admin_mail_rejected"
            ),
            strs="county_fips_2022 state_admin_mail_source",
        ),
        "odd_numbers": office_signals,
        "few_active_voters": plain_signals,
        "unusual_states": _empty(ints="Year", floats="number", strs="question State_Abbr evidence"),
        "survey_inconsistent_numbers": pa.table(
            {
                "level": ["office", "office"],
                "eavs_row_id": ["3-2014", "4-2014"],
                "Year": [2014, 2014],
                "question": ["regist_tot", "remov_tot"],
                "place_id": ["01003", "01004"],
            }
        ),
        "doubtful_numbers": source(
            "doubtful_numbers",
            [
                {
                    "eavs_row_id": "2-2016",
                    "Year": "2016",
                    "State_Abbr": "AL",
                    "question": "reg_valid",
                    "number": "9000",
                    "unusual": "Reviewed by hand: new voter count could not be settled.",
                }
            ],
        ),
    }

    out_cols = [
        "number_id",
        "eavs_row_id",
        "question",
        "Year",
        "place_id",
        "place_name",
        "number",
        "reason",
        "signal_tier",
        "corroboration_anchor",
        "evidence_grade",
        "evidence",
    ]
    step_names = [
        "survey_totals",
        "usable_numbers",
        "lists_not_adding_up",
        "survey_unusual_numbers",
    ]
    if engine == "docspec":
        steps = [answers.table_step(name)[0] for name in step_names]
        rows = _run_docspec(
            tmp_path,
            given,
            steps,
            [("survey_unusual_numbers", out_cols, ["number_id"])],
        )["survey_unusual_numbers"]
    else:
        con = duckdb.connect(config={"threads": 1})
        con.execute("SET integer_division = true")
        con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
        add_functions(con, "with_commas")
        for name, table in given.items():
            con.register(name, table)
        for name in step_names[:-1]:
            con.execute(f"CREATE TABLE {name} AS {duck_sql(name)}")
        wanted = ", ".join(f'"{c}"' for c in out_cols)
        rows = (
            con.sql(
                f"SELECT {wanted} FROM ({duck_sql('survey_unusual_numbers')}) ORDER BY number_id"
            )
            .to_arrow_table()
            .to_pylist()
        )

    number_ids = [r["number_id"] for r in rows]
    assert len(number_ids) == len(set(number_ids)), "number_id primary key must be unique"
    assert [
        (
            r["number_id"],
            r["Year"],
            r["place_id"],
            r["place_name"],
            r["number"],
            r["reason"],
            r["signal_tier"],
            r["corroboration_anchor"],
            r["evidence_grade"],
        )
        for r in rows
    ] == [
        (
            "office|1-2014|remov_moved",
            2014,
            "01001",
            "Office 1",
            3400.0,
            "list_does_not_balance",
            "tier_2a_single_source_outlier",
            "eavs_internal_ratio",
            "E5",
        ),
        (
            "office|1-2014|remov_tot",
            2014,
            "01001",
            "Office 1",
            4000.0,
            "list_does_not_balance",
            "tier_2a_single_source_outlier",
            "eavs_internal_ratio",
            "E5",
        ),
        (
            "office|2-2016|reg_valid",
            2016,
            "01002",
            "Office 2",
            9000.0,
            "checked_one_by_one",
            "tier_2c_human_reviewed_unresolved",
            "manual_review",
            "E4",
        ),
    ]
    assert rows[2]["evidence"] == "Reviewed by hand: new voter count could not be settled."


def test_external_neighbor_rejects_drifting_step_changes_and_catches_drifting_collapses_and_spikes() -> (
    None
):
    """Non-zero voter-roll drift must not defeat step-change guards or suppress genuine collapses/spikes."""
    # Permanent step-change with 1% drift (20,200 -> 20,000 -> 10,000 -> 10,200): must NOT blame 2016.
    step_a = named("""
        CASE WHEN o = 1 AND y = 2010 THEN 20200
             WHEN o = 1 AND y = 2012 THEN 20200
             WHEN o = 1 AND y = 2014 THEN 20000
             WHEN o = 1 AND y = 2016 THEN 10000
             WHEN o = 1 AND y >= 2018 THEN 10200
             ELSE 10000 END AS regist_tot""")
    assert step_a == []

    # Symmetric permanent step-change with drift (19,900 -> 20,000 -> 10,000 -> 9,900): must NOT blame 2014.
    step_b = named("""
        CASE WHEN o = 1 AND y = 2010 THEN 19900
             WHEN o = 1 AND y = 2012 THEN 19900
             WHEN o = 1 AND y = 2014 THEN 20000
             WHEN o = 1 AND y = 2016 THEN 10000
             WHEN o = 1 AND y >= 2018 THEN 9900
             ELSE 10000 END AS regist_tot""")
    assert step_b == []

    # Accelerating steady growth in the latest cycle (16,000 -> 20,000 -> 25,000): must NOT blame 2020.
    growth = named("""
        CASE WHEN o = 3 AND y = 2016 THEN 16000
             WHEN o = 3 AND y = 2018 THEN 20000
             WHEN o = 3 AND y = 2020 THEN 25000
             ELSE 10000 END AS regist_tot""")
    assert growth == []

    # Genuine latest-cycle collapse with 2% and 1-voter prior growth (must NOT drop via matches=2).
    collapse_2pct = named("""
        CASE WHEN o = 3 AND y = 2016 THEN 9800
             WHEN o = 3 AND y = 2018 THEN 10000
             WHEN o = 3 AND y = 2020 THEN 500
             ELSE 10000 END AS regist_tot""")
    assert [row[:3] for row in collapse_2pct] == [("3-2020", "regist_tot", 500)]

    collapse_1voter = named("""
        CASE WHEN o = 3 AND y = 2016 THEN 9999
             WHEN o = 3 AND y = 2018 THEN 10000
             WHEN o = 3 AND y = 2020 THEN 500
             ELSE 10000 END AS regist_tot""")
    assert [row[:3] for row in collapse_1voter] == [("3-2020", "regist_tot", 500)]

    # Genuine latest-cycle 5x spike with 2% prior decline.
    spike = named("""
        CASE WHEN o = 3 AND y = 2016 THEN 10200
             WHEN o = 3 AND y = 2018 THEN 10000
             WHEN o = 3 AND y = 2020 THEN 50000
             ELSE 10000 END AS regist_tot""")
    assert [row[:3] for row in spike] == [("3-2020", "regist_tot", 50000)]

    # Genuine earliest-cycle 50% collapse with 1-voter later decline.
    earliest = named(
        """
        CASE WHEN o = 3 AND y = 2010 THEN 5000
             WHEN o = 3 AND y = 2012 THEN 10000
             WHEN o = 3 AND y = 2014 THEN 9999
             ELSE 10000 END AS regist_tot""",
        years=(2010, 2022, 2),
    )
    assert [row[:3] for row in earliest] == [("3-2010", "regist_tot", 5000)]

    # Genuine interior 50% collapse with mild outer drift (9,800 -> 10,000 -> 5,000 -> 10,200 -> 10,100).
    interior = named("""
        CASE WHEN o = 3 AND y = 2012 THEN 9800
             WHEN o = 3 AND y = 2014 THEN 10000
             WHEN o = 3 AND y = 2016 THEN 5000
             WHEN o = 3 AND y = 2018 THEN 10200
             WHEN o = 3 AND y = 2020 THEN 10100
             ELSE 10000 END AS regist_tot""")
    assert [row[:3] for row in interior] == [("3-2016", "regist_tot", 5000)]


def test_a_list_without_the_inactive_voters_is_not_compared() -> None:
    """Counting active voters only is another way of counting, not a mistake in the list, the new or the removed."""
    half = "CASE WHEN o = 3 AND y = 2014 THEN 5000 ELSE 10000 END AS regist_tot"

    def count(question: str, number: int) -> str:
        return f"SELECT '3-2014', 2014, 'AL', 'code 3', 'office 3', 'place 3', '{question}', {number}.0"

    def with_counts(active: int, inactive: int) -> list[tuple]:
        counts = f"{count('regist_actv', active)} UNION ALL {count('regist_inctv', inactive)}"
        return [row[:3] for row in named(half, extra_sql=counts)]

    odd = [("3-2014", "regist_tot", 5000)]
    assert with_counts(5000, 5000) == []
    # Hardly any inactive voters, or a total that isn't the active voters: then the list itself is odd.
    assert with_counts(5000, 40) == odd
    assert with_counts(4000, 1000) == odd
