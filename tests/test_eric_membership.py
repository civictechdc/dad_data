"""Unit, parity, and negative-control tests for native functions.eric_membership rules."""

from __future__ import annotations

import ast
import csv
from datetime import date
import json
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pytest

from functions.eric_membership.rules import (
    EAVS_STATE_ABBRS,
    ERIC_DERIVED_COLUMNS,
    ERIC_INTERCYCLE_STATUSES,
    ERIC_TIMELINE_COLUMNS,
    ERIC_TIMELINE_PATH,
    derive_eric_cycle_membership,
    federal_general_election_day,
    load_eric_timeline,
)

HERE = Path(__file__).resolve().parents[1]
ERIC_DIR = HERE / "functions" / "eric_membership"


def _write_timeline_csv(path: Path, rows: list[list[str]], header: tuple[str, ...] | None = None):
    cols = ERIC_TIMELINE_COLUMNS if header is None else header
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(cols)
        writer.writerows(rows)
    return path


def _sample_row(**overrides: str) -> list[str]:
    base = {
        "state_abbr": "VA",
        "state_fips": "51",
        "membership_spell": "1",
        "join_date": "2012-06-01",
        "join_date_precision": "year",
        "exit_announced_date": "",
        "exit_effective_date": "",
        "exit_operational_date": "",
        "primary_source_url": "https://ericstates.org/who-we-are/",
        "notes": "Synthetic test spell",
    }
    base.update(overrides)
    return [base[col] for col in ERIC_TIMELINE_COLUMNS]


def _make_df(rows: list[dict[str, object]]) -> pd.DataFrame:
    cols = [
        "state_abbr",
        "membership_spell",
        "join_date",
        "exit_announced_date",
        "exit_effective_date",
        "exit_operational_date",
    ]
    return pd.DataFrame(rows, columns=cols)


def test_eric_modules_have_no_eavs_imports_and_function_json_files_exist():
    for filename in ("run.py", "rules.py"):
        tree = ast.parse((ERIC_DIR / filename).read_text(encoding="utf-8"), filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(
                    alias.name == "eavs" or alias.name.startswith("eavs.") for alias in node.names
                ), f"Unexpected eavs import in {filename}: {ast.dump(node)}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "eavs" and not node.module.startswith("eavs."), (
                    f"Unexpected eavs import in {filename}: {node.module}"
                )

    spec = json.loads((ERIC_DIR / "function.json").read_text(encoding="utf-8"))
    listed = spec["files"]
    for rel in (
        "functions/eric_membership/run.py",
        "functions/eric_membership/rules.py",
        "functions/eric_membership/eric_membership_timeline.csv",
    ):
        assert rel in listed
    for rel in listed:
        assert (HERE / rel).is_file(), f"Missing listed file: {rel}"


def test_parity_with_installed_eavs_policy_survey():
    eavs = pytest.importorskip("eavs")
    ps = pytest.importorskip("eavs.policy_survey")

    eavs_csv = Path(eavs.__file__).parent / "assets" / "eric_membership_timeline.csv"
    assert ERIC_TIMELINE_PATH.read_bytes() == eavs_csv.read_bytes()
    assert EAVS_STATE_ABBRS == ps.EAVS_STATE_ABBRS
    assert len(EAVS_STATE_ABBRS) == 56

    pd.testing.assert_frame_equal(
        load_eric_timeline(),
        ps.load_eric_timeline(),
        check_exact=True,
        check_dtype=True,
    )

    years = (2008, 2010, 2012, 2014, 2016, 2018, 2020, 2022, 2024, 2026)
    all_states = sorted(EAVS_STATE_ABBRS)
    for use_op in (True, False):
        pd.testing.assert_frame_equal(
            derive_eric_cycle_membership(
                years=years, states=all_states, use_operational_exit=use_op
            ),
            ps.derive_eric_cycle_membership(
                years=years, states=all_states, use_operational_exit=use_op
            ),
            check_exact=True,
            check_dtype=True,
        )

    for empty_years, empty_states in (([], []), ([], ["VA"]), ([2024], [])):
        pd.testing.assert_frame_equal(
            derive_eric_cycle_membership(years=empty_years, states=empty_states),
            ps.derive_eric_cycle_membership(years=empty_years, states=empty_states),
            check_exact=True,
            check_dtype=True,
        )


def test_federal_general_election_day_ground_truth_and_rejects_invalid():
    expected = {
        2008: date(2008, 11, 4),
        2010: date(2010, 11, 2),
        2012: date(2012, 11, 6),
        2014: date(2014, 11, 4),
        2016: date(2016, 11, 8),
        2018: date(2018, 11, 6),
        2020: date(2020, 11, 3),
        2022: date(2022, 11, 8),
        2024: date(2024, 11, 5),
        2026: date(2026, 11, 3),
    }
    for yr, dt in expected.items():
        assert federal_general_election_day(yr) == dt

    for bad in (2023, True, False):
        with pytest.raises(ValueError, match="even integer"):
            federal_general_election_day(bad)  # type: ignore[arg-type]


def test_load_eric_timeline_integrity():
    tl = load_eric_timeline()
    assert tuple(tl.columns) == ERIC_TIMELINE_COLUMNS
    assert len(tl) == 37
    assert tl["state_abbr"].nunique() == 36
    assert tl["membership_spell"].dtype == pd.ArrowDtype(pa.int64())
    assert tl["state_fips"].dtype == pd.ArrowDtype(pa.string())

    fips = tl.drop_duplicates("state_abbr").set_index("state_abbr")["state_fips"].to_dict()
    assert {k: fips[k] for k in ("AL", "AK", "AZ", "CO", "CT", "VA")} == {
        "AL": "01",
        "AK": "02",
        "AZ": "04",
        "CO": "08",
        "CT": "09",
        "VA": "51",
    }


def test_cycle_counts_statuses_exits_joins_and_territories():
    op = derive_eric_cycle_membership(use_operational_exit=True)
    bylaw = derive_eric_cycle_membership(use_operational_exit=False)
    assert tuple(op.columns) == ("Year", "State_Abbr", *ERIC_DERIVED_COLUMNS)
    assert set(op["eric_member_intercycle"].unique()) == set(ERIC_INTERCYCLE_STATUSES)

    op_counts = op.groupby("Year")["eric_member_election_day"].sum().to_dict()
    assert op_counts == {
        2012: 7,
        2014: 12,
        2016: 21,
        2018: 25,
        2020: 31,
        2022: 33,
        2024: 25,
        2026: 28,
    }
    bylaw_counts = bylaw.groupby("Year")["eric_member_election_day"].sum().to_dict()
    assert bylaw_counts[2022] == 34
    assert bylaw_counts[2024] == 25
    assert bylaw_counts[2026] == 28

    op_idx = op.set_index(["Year", "State_Abbr"])
    bylaw_idx = bylaw.set_index(["Year", "State_Abbr"])

    # LA operational exit (2022-01-27) vs effective exit (2022-11-09, after 2022-11-08 election).
    assert op_idx.loc[(2022, "LA"), "eric_member_election_day"] is False
    assert op_idx.loc[(2022, "LA"), "eric_member_intercycle"] == "exited_mid_cycle"
    assert bylaw_idx.loc[(2022, "LA"), "eric_member_election_day"] is True
    assert bylaw_idx.loc[(2022, "LA"), "eric_member_intercycle"] == "full_cycle_member"

    # VA spell 1 exit in 2024 and spell 2 rejoin in 2026.
    assert op_idx.loc[(2024, "VA"), "eric_member_intercycle"] == "exited_mid_cycle"
    assert op_idx.loc[(2024, "VA"), "eric_membership_spell"] == 1
    assert op_idx.loc[(2026, "VA"), "eric_member_election_day"] is True
    assert op_idx.loc[(2026, "VA"), "eric_member_intercycle"] == "rejoined_mid_cycle"
    assert op_idx.loc[(2026, "VA"), "eric_membership_spell"] == 2

    # All 8 2023 exits appear as exited_mid_cycle in 2024.
    exits_2024 = set(
        op[(op["Year"] == 2024) & (op["eric_member_intercycle"] == "exited_mid_cycle")][
            "State_Abbr"
        ]
    )
    assert exits_2024 == {"AL", "FL", "IA", "MO", "OH", "TX", "VA", "WV"}

    # Mid-cycle joins and non-member territories.
    for yr, sts in ((2020, {"TX"}), (2022, {"ME", "MA", "NJ"}), (2026, {"HI", "NY"})):
        for st in sts:
            assert op_idx.loc[(yr, st), "eric_member_election_day"] is True
            assert op_idx.loc[(yr, st), "eric_member_intercycle"] == "joined_mid_cycle"

    for terr in ("AS", "GU", "MP", "PR", "VI"):
        sub = op[op["State_Abbr"] == terr]
        assert not sub["eric_member_election_day"].any()
        assert set(sub["eric_member_intercycle"]) == {"non_member"}


def test_dedup_normalization_empty_inputs_and_timeline_path_di(tmp_path: Path):
    norm = derive_eric_cycle_membership(years=[2024, 2024], states=[" va ", "VA", "pr"])
    assert len(norm) == 2
    assert norm["Year"].tolist() == [2024, 2024]
    assert norm["State_Abbr"].tolist() == ["PR", "VA"]

    empty = derive_eric_cycle_membership(years=[], states=[])
    assert empty.empty
    assert empty["Year"].dtype == pd.ArrowDtype(pa.int64())
    assert empty["State_Abbr"].dtype == pd.ArrowDtype(pa.string())
    assert empty["eric_member_election_day"].dtype == pd.ArrowDtype(pa.bool_())
    assert empty["eric_member_intercycle"].dtype == pd.ArrowDtype(pa.string())

    custom_csv = _write_timeline_csv(
        tmp_path / "custom.csv",
        [_sample_row(state_abbr="CA", state_fips="06", join_date="2023-05-01")],
    )
    custom = derive_eric_cycle_membership(years=[2024], states=["CA"], timeline_path=custom_csv)
    assert custom.loc[0, "eric_member_election_day"] is True
    assert custom.loc[0, "eric_member_intercycle"] == "joined_mid_cycle"


@pytest.mark.parametrize(
    ("rows", "header", "match"),
    [
        ([], None, "contains no membership spells"),
        ([_sample_row()], ("bad_col",), "columns !="),
        (
            [
                _sample_row(membership_spell="1", exit_effective_date=""),
                _sample_row(membership_spell="2", join_date="2020-01-01"),
            ],
            None,
            "Overlapping ERIC spells",
        ),
        (
            [
                _sample_row(membership_spell="1", exit_effective_date="2023-08-10"),
                _sample_row(membership_spell="2", join_date="2023-08-09"),
            ],
            None,
            "Overlapping ERIC spells",
        ),
        ([_sample_row(), _sample_row()], None, "Duplicate ERIC timeline primary key"),
        ([_sample_row(state_abbr="ZZ")], None, "Invalid or unknown state_abbr"),
        ([_sample_row(state_fips="5")], None, "Invalid 2-digit state_fips"),
        (
            [
                _sample_row(membership_spell="1", exit_effective_date="2020-01-01"),
                _sample_row(membership_spell="2", state_fips="52", join_date="2021-01-01"),
            ],
            None,
            "Inconsistent state_fips",
        ),
        ([_sample_row(membership_spell="0")], None, "Invalid membership_spell"),
        ([_sample_row(join_date_precision="decade")], None, "Invalid join_date_precision"),
        ([_sample_row(join_date="")], None, "Missing required join_date"),
        ([_sample_row(join_date="2020-13-99")], None, "Invalid ISO date"),
        (
            [_sample_row(join_date="2020-05-01", exit_effective_date="2020-04-30")],
            None,
            "Exit date precedes join_date",
        ),
        (
            [
                _sample_row(
                    exit_announced_date="2023-09-01",
                    exit_effective_date="2023-08-10",
                )
            ],
            None,
            "exceeds exit_effective_date",
        ),
        (
            [
                _sample_row(
                    exit_operational_date="2023-09-01",
                    exit_effective_date="2023-08-10",
                )
            ],
            None,
            "exceeds exit_effective_date",
        ),
        (
            [_sample_row(primary_source_url="http://ericstates.org/who-we-are/")],
            None,
            "must start with https://",
        ),
    ],
)
def test_load_eric_timeline_rejects_invalid_csv(
    tmp_path: Path,
    rows: list[list[str]],
    header: tuple[str, ...] | None,
    match: str,
):
    bad_csv = _write_timeline_csv(tmp_path / "bad.csv", rows, header=header)
    with pytest.raises(ValueError, match=match):
        load_eric_timeline(bad_csv)


def test_derive_eric_cycle_membership_negative_controls():
    with pytest.raises(ValueError, match="missing required column"):
        derive_eric_cycle_membership(pd.DataFrame({"state_abbr": ["VA"]}), years=[2024])

    for bad_state in (None, "   "):
        df_blank = _make_df(
            [
                {
                    "state_abbr": bad_state,
                    "membership_spell": 1,
                    "join_date": "2012-06-01",
                    "exit_announced_date": None,
                    "exit_effective_date": None,
                    "exit_operational_date": None,
                }
            ]
        )
        with pytest.raises(ValueError, match="null or blank state_abbr"):
            derive_eric_cycle_membership(df_blank, years=[2024], states=["VA"])

    for st_a, st_b in (("VA", "VA"), ("VA", " va ")):
        df_dup = _make_df(
            [
                {
                    "state_abbr": st_a,
                    "membership_spell": 1,
                    "join_date": "2012-06-01",
                    "exit_announced_date": None,
                    "exit_effective_date": None,
                    "exit_operational_date": None,
                },
                {
                    "state_abbr": st_b,
                    "membership_spell": 1,
                    "join_date": "2020-01-01",
                    "exit_announced_date": None,
                    "exit_effective_date": None,
                    "exit_operational_date": None,
                },
            ]
        )
        with pytest.raises(ValueError, match="duplicate"):
            derive_eric_cycle_membership(df_dup, years=[2024], states=["VA"])

    df_overlap = _make_df(
        [
            {
                "state_abbr": "VA",
                "membership_spell": 1,
                "join_date": "2012-06-01",
                "exit_announced_date": None,
                "exit_effective_date": None,
                "exit_operational_date": None,
            },
            {
                "state_abbr": "VA",
                "membership_spell": 2,
                "join_date": "2020-01-01",
                "exit_announced_date": None,
                "exit_effective_date": None,
                "exit_operational_date": None,
            },
        ]
    )
    with pytest.raises(ValueError, match="Multiple overlapping ERIC spells"):
        derive_eric_cycle_membership(df_overlap, years=[2024], states=["VA"])

    for bad_yr in (True, False):
        with pytest.raises(ValueError, match="even integer"):
            derive_eric_cycle_membership(years=[bad_yr], states=["VA"])  # type: ignore[list-item]
