"""Military and overseas ballots by state: two sources, backup write-in ballots, and states with too few answers."""

import duckdb
import pytest
from test_answer_tables import add_functions, answer_sql

COLUMNS = (
    "offices offices_with_outcome ballots_sent ballots_returned ballots_counted ballots_rejected"
)


@pytest.fixture
def table():
    """The table of one state and year, from offices of the yearly files and of the survey since 2018."""
    con = duckdb.connect()
    add_functions(con, "reported")
    con.execute("""
        CREATE TABLE survey_overseas_originals ("Year" INT, "State_Abbr" TEXT, sent DOUBLE, returned DOUBLE, counted DOUBLE, rejected DOUBLE);
        CREATE TABLE state_unmarked_rows (eavs_row_id TEXT, "Year" INT, "State_Abbr" TEXT, trans_tot DOUBLE, retrn_tot DOUBLE,
          count_tot DOUBLE, rej_tot DOUBLE, fwab_rec_tot DOUBLE, fwab_count_tot DOUBLE);
        CREATE TABLE timeseries_details (eavs_row_id TEXT, fwab_rej_abscnt_tot DOUBLE)""")

    def read(year: int, offices: list[tuple]) -> dict:
        for number, office in enumerate(offices):
            if year < 2018:
                con.execute(
                    "INSERT INTO survey_overseas_originals VALUES (?, 'AL', ?, ?, ?, ?)",
                    [year, *office],
                )
                continue
            *counts, not_needed = office
            con.execute(
                "INSERT INTO state_unmarked_rows VALUES (?, ?, 'AL', ?, ?, ?, ?, ?, ?)",
                [str(number), year, *counts],
            )
            con.execute("INSERT INTO timeseries_details VALUES (?, ?)", [str(number), not_needed])
        found = con.execute(answer_sql("overseas_ballots_state"))
        return dict(zip([c[0] for c in found.description], found.fetchone(), strict=True))

    return read


def test_the_yearly_files_count_as_filed(table):
    row = table(2012, [(100, 80, 70, 10), (50, 40, 39, 1)])
    assert [row[c] for c in COLUMNS.split()] == [2, 2, 150, 120, 109, 11]
    assert row["rejection_rate"] == pytest.approx(11 / 120)
    assert row["rejected_not_needed"] is None
    assert row["is_outcome_unclear"] is False


def test_write_in_ballots_are_added_where_the_survey_counts_them_apart(table):
    # 10 write-in ballots came, 6 counted. Of the 4 rejected, 3 were not needed. The second office gave none, and a code.
    row = table(2024, [(100, 80, 70, 10, 10, 6, 3), (50, 40, 40, 0, None, None, -99)])
    assert [row[c] for c in COLUMNS.split()] == [2, 2, 150, 130, 116, 14]
    assert row["rejected_not_needed"] == 3


def test_more_write_in_ballots_counted_than_came_take_nothing_off_the_rejected(table):
    row = table(2024, [(100, 80, 70, 10, 2, 5, None)])
    assert row["ballots_rejected"] == 10


def test_an_office_with_only_one_of_the_two_counts_is_in_neither(table):
    row = table(2012, [(90, 80, 70, 10), (10, 9, 8, None)])
    assert [row[c] for c in COLUMNS.split()] == [2, 1, 100, 89, 70, 10]
    assert row["outcome_coverage"] == pytest.approx(0.9)


def test_no_rate_where_too_few_of_the_ballots_have_an_outcome(table):
    row = table(2012, [(70, 60, 50, 10), (30, 25, 25, None)])
    assert row["rejection_rate"] is None
    assert row["ballots_rejected"] == 10


@pytest.mark.parametrize(("returned", "unclear"), [(80, False), (63, True), (107, True)])
def test_counts_far_from_the_ballots_that_came_back_are_unclear(table, returned, unclear):
    row = table(2012, [(200, returned, 70, 10)])
    assert row["is_outcome_unclear"] is unclear
