"""A build with files missing names many rows. Only those that came with the change count."""

import importlib.util
from pathlib import Path

PATH = Path(__file__).parents[1] / "scripts" / "new_wrong_rows.py"
SPEC = importlib.util.spec_from_file_location("new_wrong_rows", PATH)
script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(script)

RULE = "numbers_by_state.counties_fit_state"
OTHER_RULE = "numbers_by_state.numbers_still_there"
HEADER_ONLY = "cvr_county_ballot_method_summary.k11_suppressed_masked"
WISCONSIN = "  table mart_3, Year 2016, State_Abbr WI, item eavs_regist_tot, total"
RHODE_ISLAND = "  table mart_4, Year 2020, State_Abbr RI, item eavs_turnout_tot, total"


def output(*lines: str) -> str:
    return "\n".join(["Built 43 tables in out/answers.", "", "These rows look wrong:", *lines])


def test_only_a_row_that_was_not_there_before_is_new():
    before = output(f"{RULE} (1)", f"{WISCONSIN} 3157619.0")
    after = output(f"{RULE} (2)", f"{WISCONSIN} 3157000.0", f"{RHODE_ISLAND} 349192.0")
    assert script.new_rows(before, after) == [f"{RULE} (2)", RHODE_ISLAND]
    assert script.new_rows(after, before) == []


def test_the_first_row_that_looks_wrong_is_new():
    nothing_wrong = "Built 43 tables in out/answers.\n"
    after = output(f"{RULE} (1)", f"{RHODE_ISLAND} 349192.0")
    assert script.new_rows(nothing_wrong, after) == [f"{RULE} (1)", RHODE_ISLAND]
    assert script.new_rows(after, nothing_wrong) == []


def test_decimal_drift_alone_is_not_new():
    before = output(f"{RULE} (1)", f"{WISCONSIN} 3157619.0")
    after = output(f"{RULE} (1)", f"{WISCONSIN} 3157000.5")
    assert script.new_rows(before, after) == []


def test_header_only_count_growth_fails_and_unchanged_or_smaller_passes():
    before = output(f"{HEADER_ONLY} (1)")
    grew = output(f"{HEADER_ONLY} (500)")
    same = output(f"{HEADER_ONLY} (1)")
    shrunk = output(f"{HEADER_ONLY} (1)")
    assert script.new_rows(before, grew) == [f"{HEADER_ONLY} (1 -> 500)"]
    assert script.new_rows(before, same) == []
    assert script.new_rows(grew, shrunk) == []
    assert script.new_rows("Built 43 tables in out/answers.\n", before) == [f"{HEADER_ONLY} (1)"]


def test_same_detail_row_under_different_rule_is_caught():
    before = output(f"{RULE} (1)", f"{WISCONSIN} 3157619.0")
    after_new_rule = output(
        f"{RULE} (1)",
        f"{WISCONSIN} 3157619.0",
        f"{OTHER_RULE} (1)",
        f"{WISCONSIN} 3157619.0",
    )
    assert script.new_rows(before, after_new_rule) == [f"{OTHER_RULE} (1)", WISCONSIN]

    before_both = output(
        f"{RULE} (1)",
        f"{WISCONSIN} 3157619.0",
        f"{OTHER_RULE} (1)",
        f"{RHODE_ISLAND} 349192.0",
    )
    after_collision = output(
        f"{RULE} (1)",
        f"{WISCONSIN} 3157619.0",
        f"{OTHER_RULE} (2)",
        f"{RHODE_ISLAND} 349192.0",
        f"{WISCONSIN} 3157619.0",
    )
    assert script.new_rows(before_both, after_collision) == [f"{OTHER_RULE} (2)", WISCONSIN]


def test_count_growth_with_identical_normalized_detail_rows_is_caught():
    before = output(f"{RULE} (1)", f"{WISCONSIN} 1.1")
    after = output(f"{RULE} (2)", f"{WISCONSIN} 1.1", f"{WISCONSIN} 1.2")
    assert script.new_rows(before, after) == [f"{RULE} (1 -> 2)"]


def test_header_and_detail_transitions_fail_closed():
    header_only = output(f"{RULE} (1)")
    with_details = output(f"{RULE} (1)", f"{WISCONSIN} 3157619.0")
    assert script.new_rows(header_only, with_details) == [f"{RULE} (1)", WISCONSIN]
    assert script.new_rows(with_details, header_only) == [f"{RULE} (1)"]
    assert script.new_rows(with_details, output(f"{RULE} (3)")) == [f"{RULE} (1 -> 3)"]


def test_a_new_table_whose_file_is_missing_may_be_empty_but_an_old_one_may_not():
    empty = f"{script.EMPTY} stage_reconciliation_county"
    after = f"{empty}\n{output('stage_reconciliation_county.row_count (1)')}"
    without_it = f"{script.FILLED} dim_state mart_3\n{output()}"
    with_it = f"{script.FILLED} dim_state stage_reconciliation_county\n{output()}"
    assert script.new_rows(without_it, after) == []
    assert script.new_rows(with_it, after) == ["stage_reconciliation_county.row_count (1)"]

    # Nothing is missing for this one, or another rule finds something.
    unexplained = f"{script.EMPTY}\n{output('stage_reconciliation_county.row_count (1)')}"
    assert script.new_rows(without_it, unexplained) == ["stage_reconciliation_county.row_count (1)"]
    broken = f"{empty}\n{output('stage_reconciliation_county.Year:required (1)')}"
    assert script.new_rows(without_it, broken) == ["stage_reconciliation_county.Year:required (1)"]


def test_a_new_table_that_lacks_a_file_may_lack_states_but_an_old_one_may_not():
    rule = "numbers_by_state.every_state_and_year"
    judges = "  table federal_voting_judges_summary, Year 2024, State_Abbr AK, item all"
    turnout = "  table mart_1, Year 2024, State_Abbr AK, item all"
    partly = f"{script.PARTLY} federal_voting_judges_summary"
    without_it = f"{script.FILLED} dim_state mart_1\n{output()}"
    with_it = f"{script.FILLED} dim_state mart_1 federal_voting_judges_summary\n{output()}"
    after = f"{partly}\n{output(f'{rule} (1)', judges)}"
    assert script.new_rows(without_it, after) == []
    assert script.new_rows(with_it, after) == [f"{rule} (1)", judges]
    assert script.new_rows(without_it, output(f"{rule} (1)", judges)) == [f"{rule} (1)", judges]

    # Another table that lacks a state, now or already before, and another rule.
    both = f"{partly}\n{output(f'{rule} (2)', judges, turnout)}"
    assert script.new_rows(without_it, both) == [f"{rule} (1)", turnout]
    known = f"{script.FILLED} dim_state mart_1\n{output(f'{rule} (1)', turnout)}"
    assert script.new_rows(known, both) == []
    other = f"{partly}\n{output(f'{OTHER_RULE} (1)', judges)}"
    assert script.new_rows(without_it, other) == [f"{OTHER_RULE} (1)", judges]


def test_a_new_table_that_lacks_a_file_is_not_compared_with_its_earlier_years():
    """`overseas_ballots_state` had no years before 2018 on GitHub: their file wasn't public yet."""
    rule = "numbers_by_state.not_far_above_before"
    row = "  table overseas_ballots_state, Year 2024, State_Abbr AZ, item ballots_rejected"
    after = f"{script.PARTLY} overseas_ballots_state\n{output(f'{rule} (1)', row)}"
    without_it = f"{script.FILLED} dim_state\n{output()}"
    assert script.new_rows(without_it, after) == []
    with_it = f"{script.FILLED} dim_state overseas_ballots_state\n{output()}"
    assert script.new_rows(with_it, after) == [f"{rule} (1)", row]


def test_missing_filled_baseline_fails_closed_for_partly_built_tables():
    state_rule = "numbers_by_state.every_state_and_year"
    county_rule = "values_by_place.every_county"
    judges = "  table federal_voting_judges_summary, Year 2024, State_Abbr AK, item all"
    partly = f"{script.PARTLY} federal_voting_judges_summary"
    after = f"{partly}\n{output(f'{state_rule} (1)', judges, f'{county_rule} (1)', judges)}"
    for baseline in ("", "Built 43 tables in out/answers.\n", f"{script.FILLED}\n{output()}"):
        assert script.new_and_partly_built(baseline, after) == set()
        assert script.new_rows(baseline, after) == [
            f"{state_rule} (1)",
            judges,
            f"{county_rule} (1)",
            judges,
        ]
