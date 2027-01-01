"""A wrong number stays on the website until the next release, so it needs a mark until then."""

import importlib.util
from pathlib import Path

import pandas as pd

PATH = Path(__file__).parents[1] / "scripts" / "unmarked_changes.py"
SPEC = importlib.util.spec_from_file_location("unmarked_changes", PATH)
script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(script)

PLACES = {
    "eavs_row_id": ["a", "b"],
    "Year": [2020, 2020],
    "State_Abbr": ["RI", "RI"],
    "FIPSCode": ["4400378440", "4400977000"],
    "Jurisdiction_Name": ["WEST WARWICK TOWN", "WESTERLY TOWN"],
}


def table(*numbers):
    return pd.DataFrame({**PLACES, "turnout_tot": pd.array(numbers, dtype="Int64")})


def marks(*offices, level="row"):
    return pd.DataFrame(
        [
            (
                "2020",
                "RI",
                PLACES["FIPSCode"][i],
                PLACES["Jurisdiction_Name"][i],
                level,
                "sdr_tot;turnout_tot",
            )
            for i in offices
        ],
        columns=[*script.PLACE, "level", "columns"],
    )


def test_a_changed_number_without_a_mark_is_named():
    live, built = table(13004, 14085), table(14085, 13004)
    assert script.unmarked(live, built, marks(0)) == [
        "2020 RI 4400977000 WESTERLY TOWN: turnout_tot 14,085, now 13,004"
    ]
    assert script.unmarked(live, built, marks(0, 1)) == []
    assert script.unmarked(live, live, marks()) == []


def test_a_mark_on_the_county_is_not_enough():
    assert (
        len(
            script.unmarked(table(1300, 1400), table(1400, 1300), marks(0, 1, level="county_total"))
        )
        == 2
    )


def test_a_number_that_goes_needs_a_mark_and_one_that_comes_does_not():
    assert script.unmarked(table(1300, None), table(None, 1400), marks()) == [
        "2020 RI 4400378440 WEST WARWICK TOWN: turnout_tot 1,300, now nothing"
    ]
