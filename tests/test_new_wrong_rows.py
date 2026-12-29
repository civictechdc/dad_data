"""A build with files missing names many rows. Only those that came with the change count."""

import importlib.util
from pathlib import Path

PATH = Path(__file__).parents[1] / "scripts" / "new_wrong_rows.py"
SPEC = importlib.util.spec_from_file_location("new_wrong_rows", PATH)
script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(script)

RULE = "numbers_by_state.counties_fit_state"
WISCONSIN = "  table mart_3, Year 2016, State_Abbr WI, item eavs_regist_tot, total"
RHODE_ISLAND = "  table mart_4, Year 2020, State_Abbr RI, item eavs_turnout_tot, total"


def output(*lines: str) -> str:
    return "\n".join(["Built 43 tables in out/answers.", "", "These rows look wrong:", *lines])


def test_only_a_row_that_was_not_there_before_is_new():
    before = output(f"{RULE} (1)", f"{WISCONSIN} 3157619.0")
    after = output(f"{RULE} (2)", f"{WISCONSIN} 3157000.0", f"{RHODE_ISLAND} 349192.0")
    assert script.new_rows(before, after) == [RHODE_ISLAND]
    assert script.new_rows(after, before) == []


def test_the_first_row_that_looks_wrong_is_new():
    nothing_wrong = "Built 43 tables in out/answers.\n"
    after = output(f"{RULE} (1)", f"{RHODE_ISLAND} 349192.0")
    assert script.new_rows(nothing_wrong, after) == [RULE, RHODE_ISLAND]
    assert script.new_rows(after, nothing_wrong) == []
