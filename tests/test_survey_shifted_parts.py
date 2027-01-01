"""Small numbers on another office's row: found by what the total leaves for them."""

from pathlib import Path

import duckdb
import pytest
from test_survey_rules import wrong_rows

HERE = Path(__file__).parent.parent / "sources"
OFFICES = 20


def built(
    filed: dict[int, int], change: str = "SELECT 1", mark: str = "false"
) -> duckdb.DuckDBPyConnection:
    """The table when office n has n % 4 forms from another source, and `filed` instead."""
    con = duckdb.connect()
    forms = [n % 4 for n in range(OFFICES)]
    rows = []
    for n, own in enumerate(forms):
        place = f"2022|GA|{n:010}|{n:02}|1"
        rows += [
            (place, "reg_dup", 50 + own),
            (place, "regdup_mail", 50),
            (place, "regdup_oth1", filed.get(n, own)),
        ]
    con.execute(
        "CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE)"
    )
    con.executemany("INSERT INTO survey_numbers VALUES (?, ?, ?)", rows)
    con.execute(f"""{change};
        CREATE TABLE survey_unmarked_numbers AS SELECT * FROM survey_numbers WHERE NOT ({mark});
        CREATE TABLE survey_lists AS SELECT * FROM read_csv('{HERE / "survey_lists.csv"}');
        CREATE TABLE survey_shifted_parts AS {(HERE / "survey_shifted_parts.sql").read_text()}""")
    return con


def found(filed: dict[int, int], change: str = "SELECT 1", mark: str = "false") -> list[str]:
    """The offices that the rule names."""
    return sorted(row[1] for row in wrong_rows(built(filed, change, mark), "survey_shifted_parts"))


@pytest.mark.parametrize(
    ("filed", "names"),
    [
        ({}, []),
        # Offices 1 to 4 have the number of the office before them: 0, 1, 2 and 3.
        ({1: 0, 2: 1, 3: 2, 4: 3}, ["01", "02", "03", "04"]),
        # Three offices far apart have each other's 1, 2 and 3.
        ({1: 2, 10: 3, 19: 1}, ["01", "10", "19"]),
        # Three typing errors that fit no other office.
        ({1: 7, 10: 9, 19: 8}, []),
        # Two offices are too few to tell a trade from chance.
        ({1: 3, 19: 1}, []),
    ],
)
def test_parts_on_other_rows_are_named_and_other_mistakes_are_not(filed, names):
    assert found(filed) == names


def test_offices_that_only_do_not_add_up_stay_in_the_table():
    con = built({1: 7, 10: 9, 19: 8})
    query = "SELECT office_name, number, own_number, on_other_row FROM survey_shifted_parts WHERE question = 'regdup_oth1' ORDER BY 1"
    assert con.sql(query).fetchall() == [
        ("01", 7, 1, False),
        ("10", 9, 2, False),
        ("19", 8, 3, False),
    ]


def test_one_number_that_got_lost_does_not_hide_the_others():
    # Offices 4 to 7 have the next one's number, and the first of them gives no total.
    lost = "DELETE FROM survey_numbers WHERE question = 'reg_dup' AND eavs_row_id LIKE '%|04|1'"
    assert found({4: 1, 5: 2, 6: 3, 7: 9}, lost) == ["05", "06", "07"]
    shifted_down = {5: 0, 6: 1, 7: 2, 8: 3}
    lost = "DELETE FROM survey_numbers WHERE question = 'reg_dup' AND eavs_row_id LIKE '%|08|1'"
    assert found(shifted_down, lost) == ["05", "06", "07"]


def test_marked_numbers_and_states_that_do_not_add_up_are_left_alone():
    shifted = {1: 0, 2: 1, 3: 2, 4: 3}
    assert found(shifted, mark="question = 'regdup_oth1' AND number < 9") == []
    loose = "UPDATE survey_numbers SET number = number + 5 WHERE question = 'reg_dup' AND eavs_row_id LIKE '%|1_|1'"
    assert found(shifted, loose) == []


def test_a_total_marked_as_wrong_says_nothing_about_its_parts():
    exchanged = {1: 2, 10: 3, 19: 1}
    assert found(exchanged) == ["01", "10", "19"]
    assert found(exchanged, mark="question = 'reg_dup'") == []
