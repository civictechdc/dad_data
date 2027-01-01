"""Tests for `lists_not_adding_up`: last list, plus new voters, minus those taken off, should give this list."""

import duckdb
from test_answer_tables import add_functions, duck_sql


def named(changes: str, where: str = "true") -> list[tuple]:
    """What the rule lists for twelve offices of one state with 10,000 voters, 1,000 new ones and 1,000 taken off in each survey."""
    con = duckdb.connect()
    con.execute("SET integer_division = true")  # as in DocSpec
    add_functions(con, "with_commas")
    con.execute(f"CREATE TABLE survey_totals AS {duck_sql('survey_totals')}")
    con.execute(f"""
        CREATE TABLE usable_numbers AS
        WITH offices AS (
          SELECT * REPLACE ({changes}) FROM (
            SELECT o, y, 10000.0 AS regist_tot, 1000.0 AS reg_valid, 1000.0 AS remov_tot, 400.0 AS remov_moved, 300.0 AS remov_death
            FROM range(1, 13) a(o), range(2010, 2022, 2) b(y)
          ) WHERE {where}
        )
        SELECT o || '-' || y AS eavs_row_id, y AS "Year", 'AL' AS "State_Abbr", 'code ' || o AS office_code,
          'office ' || o AS place_name, 'place ' || o AS place_id, question, number
        FROM (UNPIVOT offices ON regist_tot, reg_valid, remov_tot, remov_moved, remov_death INTO NAME question VALUE number)""")
    return con.sql(
        f"SELECT eavs_row_id, question, number, evidence FROM ({duck_sql('lists_not_adding_up')}) ORDER BY 1, 2"
    ).fetchall()


def test_lists_that_add_up_are_not_named() -> None:
    assert named("regist_tot AS regist_tot") == []


def test_the_number_that_breaks_the_sum_is_named_once() -> None:
    found = named("""
        CASE WHEN o = 1 AND y = 2014 THEN 4000 ELSE remov_tot END AS remov_tot,
        CASE WHEN o = 2 AND y = 2016 THEN 9000 ELSE reg_valid END AS reg_valid,
        CASE WHEN o = 3 AND y = 2018 THEN 5000 ELSE regist_tot END AS regist_tot""")
    fits = "In the typical office of its state, such a sum fits the list."
    usually = "is the likely reason: for a list of this size, the office usually reports about"
    assert found == [
        (
            "1-2014",
            "remov_tot",
            4000,
            (
                "By the office's own numbers, its list in 2014 should have 7,000 voters: 10,000 in 2012, plus 1,000 new ones, "
                f"minus 4,000 taken off. It has 10,000, which is 3,000 more. {fits} The number taken off {usually} 1,000."
            ),
        ),
        (
            "2-2016",
            "reg_valid",
            9000,
            (
                "By the office's own numbers, its list in 2016 should have 18,000 voters: 10,000 in 2014, plus 9,000 new ones, "
                f"minus 1,000 taken off. It has 10,000, which is 8,000 fewer. {fits} The number of new voters {usually} 1,000."
            ),
        ),
        # The sums of 2018 and of 2020 both fail, because of one list.
        (
            "3-2018",
            "regist_tot",
            5000,
            (
                "By the office's own numbers, its list in 2018 should have 10,000 voters: 10,000 in 2016, plus 1,000 new ones, "
                f"minus 1,000 taken off. It has 5,000, which is 5,000 fewer. {fits} "
                "Its list in 2018 is the likely reason: the office gave 10,000 in 2016 and 10,000 in 2020."
            ),
        ),
    ]


def test_a_part_that_makes_the_total_odd_is_named_too() -> None:
    found = named("""CASE WHEN o IN (1, 2) AND y = 2014 THEN 4000 ELSE remov_tot END AS remov_tot,
        CASE WHEN o = 1 AND y = 2014 THEN 3400 ELSE remov_moved END AS remov_moved,
        CASE WHEN o = 2 AND y = 2014 THEN 3400 ELSE remov_death END AS remov_death""")
    assert [row[:3] for row in found] == [
        ("1-2014", "remov_moved", 3400),
        ("1-2014", "remov_tot", 4000),
        # Not its deaths: they are compared with the deaths in the county.
        ("2-2014", "remov_tot", 4000),
    ]
    whole = "This alone is above the 1,000 that the office usually reports for all voters taken off the list. "
    assert found[0][3] == whole + found[1][3]


def test_an_odd_list_in_the_newest_survey_does_not_hide_behind_the_one_before() -> None:
    found = named("CASE WHEN o = 3 AND y = 2020 THEN 5000 ELSE regist_tot END AS regist_tot")
    assert [row[:3] for row in found] == [("3-2020", "regist_tot", 5000)]
    assert found[0][3].endswith("the office gave 10,000 in 2018 and 10,000 in 2016.")


def test_an_office_is_compared_with_its_state() -> None:
    # Everyone's list is off by the same share, because the state counts people who move within it on one side only.
    assert named("3000 AS remov_tot") == []
    found = named("CASE WHEN o = 1 AND y = 2014 THEN 800 ELSE 3000 END AS remov_tot")
    assert [row[:3] for row in found] == [("1-2014", "remov_tot", 800)]
    assert "the list is about 20% larger than such a sum." in found[0][3]


def test_what_cannot_be_told_is_not_named() -> None:
    wrong = "CASE WHEN o = 1 AND y = 2014 THEN 4000 ELSE remov_tot END AS remov_tot"
    assert named(wrong, "o <= 9") == [], "too few offices to know what is usual in the state"
    only_two = "CASE WHEN o = 3 AND y = 2012 THEN 5000 ELSE regist_tot END AS regist_tot"
    assert named(only_two, "y <= 2012") == [], "either of two lists can be the odd one"
