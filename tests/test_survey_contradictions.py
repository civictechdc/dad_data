"""Tests for small-count polling-place and drop-box contradictions."""

import pytest
from test_survey_rules import CONTRADICTIONS, STEADY, survey, wrong_rows


@pytest.mark.parametrize(
    ("change", "column", "reading"),
    [
        # These counts are small, so a small difference stands out: 1 place for Election Day out of 4, or 6 out of 3.
        ({"pollplace_tot": 4, "pollplace_ed_tot": 1, "pollplace_ev_tot": 0}, "pollplace_ed_tot", "polling_places"),
        ({"pollplace_tot": 3, "pollplace_ed_tot": 6, "pollplace_ev_tot": 2}, "pollplace_ed_tot", "polling_places"),
        ({"dropbox_tot": 2, "dropbox_ed_tot": 11, "dropbox_ev_tot": 2}, "dropbox_ed_tot", "drop_boxes"),
        ({"dropbox_tot": 15, "dropbox_ed_tot": 15, "dropbox_ev_tot": 17}, "dropbox_tot", "drop_boxes"),
    ],
)  # fmt: skip
def test_small_place_counts_that_contradict_each_other_are_found(change, column, reading):
    correction = ("2024|AL|0100300000|OFFICE", "row", "01003", f"^({column})$")
    for office, lines, found in (
        (STEADY, [], []),
        (STEADY | change, [], [reading]),
        (STEADY | change, [correction], []),
    ):
        con = survey([office], lines)
        con.execute(f"CREATE TABLE survey_contradictions AS {CONTRADICTIONS}")
        assert [row[3] for row in wrong_rows(con, "survey_contradictions")] == found


def test_places_that_open_for_both_ways_of_voting_are_no_contradiction():
    fits = [
        {"pollplace_tot": 3, "pollplace_ed_tot": 1, "pollplace_ev_tot": None},
        {"pollplace_tot": 5, "pollplace_ed_tot": 6, "pollplace_ev_tot": 5},
        {"dropbox_tot": 5, "dropbox_ed_tot": 5, "dropbox_ev_tot": 5},
        {"dropbox_tot": 5, "dropbox_ed_tot": None, "dropbox_ev_tot": None},
    ]
    for places in fits:
        con = survey([STEADY | places], [])
        con.execute(f"CREATE TABLE survey_contradictions AS {CONTRADICTIONS}")
        assert wrong_rows(con, "survey_contradictions") == [], places
