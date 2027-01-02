"""A wrong number stays on the website until the next release, so it needs a mark until then."""

import importlib.util
from pathlib import Path

import pandas as pd
import pytest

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


def table(*numbers, extra: dict | None = None, fips: list | None = None):
    data = {**PLACES, "turnout_tot": pd.array(numbers, dtype="Int64")}
    if fips is not None:
        data["FIPSCode"] = fips
    if extra:
        data.update(extra)
    return pd.DataFrame(data)


def marks(*offices, level="row", columns="sdr_tot;turnout_tot", fips_override: str | None = None):
    return pd.DataFrame(
        [
            (
                "2020",
                "RI",
                PLACES["FIPSCode"][i] if fips_override is None else fips_override,
                PLACES["Jurisdiction_Name"][i],
                level,
                columns,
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


def test_wildcard_mark_covers_matching_column_and_not_unrelated_column():
    live = table(13004, 14085, extra={"mail_rej_tot": pd.array([2, 4], dtype="Int64")})
    built = table(14085, 13004, extra={"mail_rej_tot": pd.array([4, 2], dtype="Int64")})
    # Positive: `turnout_*` suppresses `turnout_tot` on both towns; `mail_rej_*` suppresses `mail_rej_tot`.
    both_globs = marks(0, 1, columns="turnout_*;mail_rej_*")
    assert script.unmarked(live, built, both_globs) == []
    # Negative: unrelated wildcard `remov_*` suppresses neither `turnout_tot` nor `mail_rej_tot`.
    unrelated_glob = marks(0, 1, columns="remov_*")
    assert script.unmarked(live, built, unrelated_glob) == [
        "2020 RI 4400378440 WEST WARWICK TOWN: mail_rej_tot 2, now 4",
        "2020 RI 4400378440 WEST WARWICK TOWN: turnout_tot 13,004, now 14,085",
        "2020 RI 4400977000 WESTERLY TOWN: mail_rej_tot 4, now 2",
        "2020 RI 4400977000 WESTERLY TOWN: turnout_tot 14,085, now 13,004",
    ]
    # Partial wildcard: `turnout_*` covers `turnout_tot` only, leaving `mail_rej_tot` reported.
    turnout_only = marks(0, 1, columns="turnout_*")
    assert script.unmarked(live, built, turnout_only) == [
        "2020 RI 4400378440 WEST WARWICK TOWN: mail_rej_tot 2, now 4",
        "2020 RI 4400977000 WESTERLY TOWN: mail_rej_tot 4, now 2",
    ]


def test_none_and_nan_fipscode_match_blank_and_na_marks_and_fail_closed_on_populated_fips():
    live = table(1300, 1400, fips=[None, float("nan")])
    built = table(1500, 1600, fips=[None, float("nan")])
    # Unmarked rows with None/NaN FIPSCode format cleanly without TypeError.
    assert script.unmarked(live, built, marks()) == [
        "2020 RI WEST WARWICK TOWN: turnout_tot 1,300, now 1,500",
        "2020 RI WESTERLY TOWN: turnout_tot 1,400, now 1,600",
    ]
    # Both blank "" and literal "NA" / " na " marks match None/NaN FIPSCode rows.
    assert script.unmarked(live, built, marks(0, fips_override="")) == [
        "2020 RI WESTERLY TOWN: turnout_tot 1,400, now 1,600"
    ]
    assert script.unmarked(live, built, marks(0, fips_override="NA")) == [
        "2020 RI WESTERLY TOWN: turnout_tot 1,400, now 1,600"
    ]
    assert script.unmarked(live, built, marks(1, fips_override=" na ")) == [
        "2020 RI WEST WARWICK TOWN: turnout_tot 1,300, now 1,500"
    ]
    # Literal "NA" in live/built also normalizes to missing and matches blank/NA marks.
    na_live = table(1300, 1400, fips=["NA", " na "])
    na_built = table(1500, 1600, fips=["NA", " na "])
    assert script.unmarked(na_live, na_built, marks(0, 1, fips_override="")) == []

    # Fail-closed negative control: blank "" or "NA" marks must NOT suppress populated-FIPS rows.
    populated_live, populated_built = table(1300, 1400), table(1500, 1600)
    expected_populated = [
        "2020 RI 4400378440 WEST WARWICK TOWN: turnout_tot 1,300, now 1,500",
        "2020 RI 4400977000 WESTERLY TOWN: turnout_tot 1,400, now 1,600",
    ]
    assert script.unmarked(populated_live, populated_built, marks(0, 1, fips_override="")) == (
        expected_populated
    )
    assert script.unmarked(populated_live, populated_built, marks(0, 1, fips_override="NA")) == (
        expected_populated
    )


def test_float_year_and_whitespace_padded_patterns_match():
    live = table(13004, 14085, extra={"mail_rej_tot": pd.array([2, 4], dtype="Int64")})
    built = table(14085, 13004, extra={"mail_rej_tot": pd.array([4, 2], dtype="Int64")})
    live["Year"] = live["Year"].astype(float)  # e.g. 2020.0
    built["Year"] = built["Year"].astype(float)
    padded_marks = marks(0, 1, columns=" turnout_* ; mail_rej_* ")
    assert script.unmarked(live, built, padded_marks) == []


def test_resolve_built_timeseries_fails_closed_when_missing_or_failed(tmp_path: Path):
    (tmp_path / "data").mkdir()
    with pytest.raises(FileNotFoundError, match="No locally built timeseries parquet"):
        script.resolve_built_timeseries(tmp_path)

    (tmp_path / "failed").mkdir()
    (tmp_path / "failed" / "timeseries.parquet").write_bytes(b"")
    with pytest.raises(ValueError, match="failed its checks"):
        script.resolve_built_timeseries(tmp_path)


def test_main_fails_closed_when_built_missing_or_same_as_live(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    live_file = tmp_path / "live" / "timeseries.parquet"
    live_file.parent.mkdir()
    table(13004, 14085).to_parquet(live_file)
    marks_file = tmp_path / "corrections.csv"
    marks().to_csv(marks_file, index=False)

    # Missing local out/data/timeseries.parquet must exit non-zero (never fall back to live).
    empty_out = tmp_path / "out_empty"
    (empty_out / "data").mkdir(parents=True)
    assert script.main(out_dir=empty_out, live_path=live_file, marks_paths=[marks_file]) == 2
    assert "No locally built timeseries parquet" in capsys.readouterr().err

    # Comparing live against itself (same resolved path via symlink in out/data) must fail closed.
    same_out = tmp_path / "out_same"
    (same_out / "data").mkdir(parents=True)
    (same_out / "data" / "timeseries.parquet").symlink_to(live_file)
    assert script.main(out_dir=same_out, live_path=live_file, marks_paths=[marks_file]) == 2
    assert "Refusing to compare timeseries against itself" in capsys.readouterr().err

    # Distinct built file with unmarked change returns 1 and prints the finding.
    good_out = tmp_path / "out_good"
    (good_out / "data").mkdir(parents=True)
    table(14085, 13004).to_parquet(good_out / "data" / "timeseries.parquet")
    assert script.main(out_dir=good_out, live_path=live_file, marks_paths=[marks_file]) == 1
    out_text = capsys.readouterr().out
    assert "WESTERLY TOWN: turnout_tot 14,085, now 13,004" in out_text
