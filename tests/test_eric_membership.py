"""Unit, parity, and negative-control tests for native functions.eric_membership rules."""

from __future__ import annotations

import ast
import csv
from datetime import date
import importlib.util
import json
from pathlib import Path
import sys
import types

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


def _expect_bool(val: object, expected: bool) -> None:
    assert pd.notna(val) and bool(val) is expected


def _load_run_module(monkeypatch: pytest.MonkeyPatch):
    fake_mod = types.ModuleType("docspec_function")
    fake_mod.table_function = lambda fn: fn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "docspec_function", fake_mod)
    spec = importlib.util.spec_from_file_location("eric_membership_run_test", ERIC_DIR / "run.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeArrowTable:
    def __init__(self, frame: pd.DataFrame) -> None:
        self._frame = frame

    def to_pandas(self) -> pd.DataFrame:
        return self._frame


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


def test_eavs_state_abbrs_ground_truth():
    assert len(EAVS_STATE_ABBRS) == 56
    assert {"DC", "AS", "GU", "MP", "PR", "VI"} <= EAVS_STATE_ABBRS


# Removable once ticket seeufdd-k5bb drops the pinned `eavs` dependency.
def test_parity_with_installed_eavs_policy_survey():
    eavs = pytest.importorskip("eavs")
    ps = pytest.importorskip("eavs.policy_survey")

    eavs_csv = Path(eavs.__file__).parent / "assets" / "eric_membership_timeline.csv"
    assert ERIC_TIMELINE_PATH.read_bytes() == eavs_csv.read_bytes()
    assert EAVS_STATE_ABBRS == ps.EAVS_STATE_ABBRS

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


def test_cycle_counts_statuses_exits_joins_metadata_and_territories():
    op = derive_eric_cycle_membership(use_operational_exit=True)
    bylaw = derive_eric_cycle_membership(use_operational_exit=False)
    assert tuple(op.columns) == ("Year", "State_Abbr", *ERIC_DERIVED_COLUMNS)
    assert op["eric_member_election_day"].dtype == pd.ArrowDtype(pa.bool_())
    assert bylaw["eric_member_election_day"].dtype == pd.ArrowDtype(pa.bool_())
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
    la_2022 = op_idx.loc[(2022, "LA")]
    _expect_bool(la_2022["eric_member_election_day"], False)
    assert la_2022["eric_member_intercycle"] == "exited_mid_cycle"
    assert la_2022["eric_join_date"] == "2014-01-01"
    assert la_2022["eric_exit_announced_date"] == "2022-01-27"
    assert la_2022["eric_exit_operational_date"] == "2022-01-27"
    assert la_2022["eric_exit_effective_date"] == "2022-11-09"
    _expect_bool(bylaw_idx.loc[(2022, "LA"), "eric_member_election_day"], True)
    assert bylaw_idx.loc[(2022, "LA"), "eric_member_intercycle"] == "full_cycle_member"

    # AL 2023 operational and effective exit metadata.
    al_2024 = op_idx.loc[(2024, "AL")]
    assert al_2024["eric_join_date"] == "2015-01-01"
    assert al_2024["eric_exit_announced_date"] == "2023-01-16"
    assert al_2024["eric_exit_operational_date"] == "2023-01-16"
    assert al_2024["eric_exit_effective_date"] == "2023-04-28"

    # VA spell 1 exit in 2024 and spell 2 rejoin in 2026.
    va_2024 = op_idx.loc[(2024, "VA")]
    assert va_2024["eric_member_intercycle"] == "exited_mid_cycle"
    assert va_2024["eric_membership_spell"] == 1
    assert va_2024["eric_join_date"] == "2012-06-01"
    assert va_2024["eric_exit_announced_date"] == "2023-05-11"
    assert va_2024["eric_exit_effective_date"] == "2023-08-10"
    assert pd.isna(va_2024["eric_exit_operational_date"])

    va_2026 = op_idx.loc[(2026, "VA")]
    _expect_bool(va_2026["eric_member_election_day"], True)
    assert va_2026["eric_member_intercycle"] == "rejoined_mid_cycle"
    assert va_2026["eric_membership_spell"] == 2
    assert va_2026["eric_join_date"] == "2026-04-30"
    assert pd.isna(va_2026["eric_exit_announced_date"])
    assert pd.isna(va_2026["eric_exit_effective_date"])
    assert pd.isna(va_2026["eric_exit_operational_date"])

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
            _expect_bool(op_idx.loc[(yr, st), "eric_member_election_day"], True)
            assert op_idx.loc[(yr, st), "eric_member_intercycle"] == "joined_mid_cycle"

    for terr in ("AS", "GU", "MP", "PR", "VI"):
        sub = op[op["State_Abbr"] == terr]
        assert not sub["eric_member_election_day"].any()
        assert set(sub["eric_member_intercycle"]) == {"non_member"}


@pytest.mark.parametrize(
    ("join_dt", "exit_eff", "expected_member", "expected_status"),
    [
        ("2022-11-08", None, True, "full_cycle_member"),
        ("2022-11-09", None, True, "joined_mid_cycle"),
        ("2024-11-05", None, True, "joined_mid_cycle"),
        ("2024-11-06", None, False, "non_member"),
        ("2020-01-01", "2022-11-08", False, "non_member"),
        ("2020-01-01", "2024-11-05", False, "exited_mid_cycle"),
        ("2020-01-01", "2024-11-06", True, "full_cycle_member"),
        ("2024-02-29", None, True, "joined_mid_cycle"),
        ("2020-01-01", "2024-02-29", False, "exited_mid_cycle"),
    ],
)
def test_cycle_boundary_dates_and_leap_day(
    join_dt: str,
    exit_eff: str | None,
    expected_member: bool,
    expected_status: str,
):
    df = _make_df(
        [
            {
                "state_abbr": "CA",
                "membership_spell": 1,
                "join_date": join_dt,
                "exit_announced_date": None,
                "exit_effective_date": exit_eff,
                "exit_operational_date": None,
            }
        ]
    )
    out = derive_eric_cycle_membership(df, years=[2024], states=["CA"])
    assert out["eric_member_election_day"].dtype == pd.ArrowDtype(pa.bool_())
    _expect_bool(out.loc[0, "eric_member_election_day"], expected_member)
    assert out.loc[0, "eric_member_intercycle"] == expected_status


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
    assert custom["eric_member_election_day"].dtype == pd.ArrowDtype(pa.bool_())
    _expect_bool(custom.loc[0, "eric_member_election_day"], True)
    assert custom.loc[0, "eric_member_intercycle"] == "joined_mid_cycle"


def test_run_py_cartesian_empty_and_null_fail_closed(monkeypatch: pytest.MonkeyPatch):
    run_mod = _load_run_module(monkeypatch)
    fn = run_mod.eric_membership

    # Non-empty Cartesian grid over unique requested (Year, State_Abbr).
    grid_in = pa.table(
        {
            "Year": pa.array([2024, 2022], type=pa.int64()),
            "State_Abbr": pa.array(["TX", "VA"], type=pa.string()),
        }
    ).to_pandas(types_mapper=pd.ArrowDtype)
    grid_out = fn({"state_years": _FakeArrowTable(grid_in)}, {})
    assert list(grid_out.columns) == run_mod.COLUMNS
    assert list(zip(grid_out["Year"].tolist(), grid_out["State_Abbr"].tolist(), strict=True)) == [
        (2022, "TX"),
        (2022, "VA"),
        (2024, "TX"),
        (2024, "VA"),
    ]

    # Empty input preserves exact Arrow schema.
    empty_in = pa.table(
        {
            "Year": pa.array([], type=pa.int64()),
            "State_Abbr": pa.array([], type=pa.string()),
        }
    ).to_pandas(types_mapper=pd.ArrowDtype)
    empty_out = fn({"state_years": _FakeArrowTable(empty_in)}, {})
    assert empty_out.empty
    assert empty_out["Year"].dtype == pd.ArrowDtype(pa.int64())
    assert empty_out["State_Abbr"].dtype == pd.ArrowDtype(pa.string())
    assert empty_out["eric_member_election_day"].dtype == pd.ArrowDtype(pa.bool_())
    assert empty_out["eric_member_intercycle"].dtype == pd.ArrowDtype(pa.string())

    # Null Year fails closed with ValueError.
    null_yr = pa.table(
        {
            "Year": pa.array([None], type=pa.int64()),
            "State_Abbr": pa.array(["VA"], type=pa.string()),
        }
    ).to_pandas(types_mapper=pd.ArrowDtype)
    with pytest.raises(ValueError, match="even integer"):
        fn({"state_years": _FakeArrowTable(null_yr)}, {})

    # Null or blank State_Abbr fails closed with ValueError.
    for bad_state in (None, "   "):
        null_st = pa.table(
            {
                "Year": pa.array([2024], type=pa.int64()),
                "State_Abbr": pa.array([bad_state], type=pa.string()),
            }
        ).to_pandas(types_mapper=pd.ArrowDtype)
        with pytest.raises(ValueError, match="state_abbr"):
            fn({"state_years": _FakeArrowTable(null_st)}, {})


@pytest.mark.parametrize(
    ("rows", "header", "match"),
    [
        ([], None, "contains no membership spells"),
        ([_sample_row()], ("bad_col",), "columns !="),
        ([_sample_row() + ["extra"]], None, "wrong column count"),
        ([_sample_row()[:-1]], None, "wrong column count"),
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
        (
            [
                _sample_row(
                    membership_spell="1",
                    exit_operational_date="2022-01-27",
                    exit_effective_date="",
                ),
                _sample_row(membership_spell="2", join_date="2023-01-01"),
            ],
            None,
            "Overlapping ERIC spells",
        ),
        ([_sample_row(), _sample_row()], None, "Duplicate ERIC timeline primary key"),
        ([_sample_row(state_abbr="ZZ")], None, "Invalid or unknown state_abbr"),
        ([_sample_row(state_fips="5")], None, "Invalid 2-digit state_fips"),
        ([_sample_row(state_fips="٠٨")], None, "Invalid 2-digit state_fips"),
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

    with pytest.raises(TypeError, match="use_operational_exit must be a bool"):
        derive_eric_cycle_membership(
            years=[2024],
            states=["VA"],
            use_operational_exit="false",  # type: ignore[arg-type]
        )

    with pytest.raises(TypeError, match="sequence of state codes"):
        derive_eric_cycle_membership(years=[2024], states="VA")

    for bad_state in (None, pd.NA, "   "):
        with pytest.raises(ValueError, match="state_abbr"):
            derive_eric_cycle_membership(years=[2024], states=[bad_state])  # type: ignore[list-item]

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

    for bad_spell in (True, False, 0, -1, 1.9, None):
        df_spell = _make_df(
            [
                {
                    "state_abbr": "VA",
                    "membership_spell": bad_spell,
                    "join_date": "2012-06-01",
                    "exit_announced_date": None,
                    "exit_effective_date": None,
                    "exit_operational_date": None,
                }
            ]
        )
        with pytest.raises(ValueError, match="Invalid membership_spell"):
            derive_eric_cycle_membership(df_spell, years=[2024], states=["VA"])

    for df_bad, match in (
        (
            _make_df(
                [
                    {
                        "state_abbr": "VA",
                        "membership_spell": 1,
                        "join_date": "2020-05-01",
                        "exit_announced_date": None,
                        "exit_effective_date": "2020-04-30",
                        "exit_operational_date": None,
                    }
                ]
            ),
            "Exit date precedes join_date",
        ),
        (
            _make_df(
                [
                    {
                        "state_abbr": "VA",
                        "membership_spell": 1,
                        "join_date": "2012-06-01",
                        "exit_announced_date": None,
                        "exit_effective_date": ["2023-08-10"],
                        "exit_operational_date": None,
                    }
                ]
            ),
            "Invalid ISO date",
        ),
        (
            _make_df(
                [
                    {
                        "state_abbr": "VA",
                        "membership_spell": 1,
                        "join_date": "2012-06-01",
                        "exit_announced_date": "2023-09-01",
                        "exit_effective_date": "2023-08-10",
                        "exit_operational_date": None,
                    }
                ]
            ),
            "exceeds exit_effective_date",
        ),
        (
            _make_df(
                [
                    {
                        "state_abbr": "VA",
                        "membership_spell": 1,
                        "join_date": "2012-06-01",
                        "exit_announced_date": None,
                        "exit_effective_date": "2023-08-10",
                        "exit_operational_date": None,
                    },
                    {
                        "state_abbr": "VA",
                        "membership_spell": 2,
                        "join_date": "2023-05-01",
                        "exit_announced_date": None,
                        "exit_effective_date": None,
                        "exit_operational_date": None,
                    },
                ]
            ),
            "Overlapping ERIC spells",
        ),
    ):
        with pytest.raises(ValueError, match=match):
            derive_eric_cycle_membership(df_bad, years=[2024], states=["VA"])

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
    with pytest.raises(ValueError, match="Overlapping ERIC spells"):
        derive_eric_cycle_membership(df_overlap, years=[2024], states=["VA"])

    for bad_yr in (True, False, 2024.0, 2024.5, None, pd.NA, pa.scalar(False)):
        with pytest.raises(ValueError, match="even integer"):
            derive_eric_cycle_membership(years=[bad_yr], states=["VA"])  # type: ignore[list-item]
