"""Unit, parity, and negative-control tests for native notice_reason_shares and core helpers."""

from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import sys
import types

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from functions._eavs_core.coverage import (
    MIN_COVERAGE_SHARE,
    combine_dual_voter_base_coverage,
    combine_rate_sentinels,
)
from functions._eavs_core.fips_helpers import align_by_eavs_row_id_or_4tuple
from functions._eavs_core.sentinels import (
    _parse_string_sentinel_code,
    combine_multi_slot_sentinels,
    filter_sentinel_ledger_by_years,
    sentinel_series_for_column,
)
import functions.notice_reason_shares.rules as nrs_rules
from functions.notice_reason_shares.rules import (
    CONFIRMATION_NOTICE_REASON_COLUMNS,
    CONFRSN_SPECS,
    LIST_MAINTENANCE_METHODOLOGY_NOTE,
    compute_confirmation_notice_reason_shares,
)

HERE = Path(__file__).resolve().parents[1]
NRS_DIR = HERE / "functions" / "notice_reason_shares"
CORE_DIR = HERE / "functions" / "_eavs_core"
EXPECTED_REASON_KEYS = [spec[0] for spec in CONFRSN_SPECS]


def _load_run_module(monkeypatch: pytest.MonkeyPatch):
    fake_mod = types.ModuleType("docspec_function")
    fake_mod.table_function = lambda fn: fn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "docspec_function", fake_mod)
    spec = importlib.util.spec_from_file_location(
        "notice_reason_shares_run_test", NRS_DIR / "run.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeArrowTable:
    def __init__(self, frame: pd.DataFrame) -> None:
        self._frame = frame

    def to_pandas(self) -> pd.DataFrame:
        return self._frame


def _build_multi_state_fixture() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build 2022+2024 survey and wide sentinel matrix covering all notice-reason edge cases."""
    survey_rows = [
        # Pre-2024 row (excluded for years=(2024,) and empty for years=(2022,)).
        {
            "eavs_row_id": "2022|GA|1300100000",
            "Year": 2022,
            "State_Abbr": "GA",
            "State_Full": "Georgia",
            "FIPSCode": "1300100000",
            "Jurisdiction_Name": "APPLING COUNTY",
            "regist_tot": 900.0,
            "turnout_tot": 700.0,
            "confnotc_tot": 100.0,
            "confrsn_moved": 50.0,
        },
        # Complete state with single reasons + multi-slot oth1/oth2/oth3.
        {
            "eavs_row_id": "2024|GA|1300100000",
            "Year": 2024,
            "State_Abbr": "GA",
            "State_Full": "Georgia",
            "FIPSCode": "1300100000",
            "Jurisdiction_Name": "APPLING COUNTY",
            "regist_tot": 1000.0,
            "turnout_tot": 800.0,
            "confnotc_tot": 200.0,
            "confrsn_moved": 80.0,
            "confrsn_novote": 40.0,
            "confrsn_oth1": 2.0,
            "confrsn_oth2": 2.0,
            "confrsn_oth3": 1.0,
        },
        # Partial-coverage state (< 80% coverage -> suppressed NaN, meets_coverage_threshold=False).
        {
            "eavs_row_id": "2024|TX|4800100000",
            "Year": 2024,
            "State_Abbr": "TX",
            "State_Full": "Texas",
            "FIPSCode": "4800100000",
            "Jurisdiction_Name": "ANDERSON COUNTY",
            "regist_tot": 700.0,
            "turnout_tot": 560.0,
            "confnotc_tot": 70.0,
            "confrsn_moved": 35.0,
        },
        {
            "eavs_row_id": "2024|TX|4800300000",
            "Year": 2024,
            "State_Abbr": "TX",
            "State_Full": "Texas",
            "FIPSCode": "4800300000",
            "Jurisdiction_Name": "ANDREWS COUNTY",
            "regist_tot": 300.0,
            "turnout_tot": 240.0,
            "confnotc_tot": 30.0,
            "confrsn_moved": np.nan,
        },
        # Statutory -88 state: child -77 propagated to -88 -> not_applicable_share == 1.0.
        {
            "eavs_row_id": "2024|ND|3800100000",
            "Year": 2024,
            "State_Abbr": "ND",
            "State_Full": "North Dakota",
            "FIPSCode": "3800100000",
            "Jurisdiction_Name": "ADAMS COUNTY",
            "regist_tot": np.nan,
            "turnout_tot": 500.0,
            "confnotc_tot": -88.0,
            "confrsn_moved": -77.0,
            "confrsn_oth1": -77.0,
            "confrsn_oth2": -66.0,
            "confrsn_oth3": -77.0,
        },
        # -99 missing state aligned via wide answer_codes sentinel matrix by eavs_row_id.
        {
            "eavs_row_id": "2024|WY|5600100000",
            "Year": 2024,
            "State_Abbr": "WY",
            "State_Full": "Wyoming",
            "FIPSCode": "5600100000",
            "Jurisdiction_Name": "ALBANY COUNTY",
            "regist_tot": 400.0,
            "turnout_tot": 300.0,
            "confnotc_tot": np.nan,
            "confrsn_moved": np.nan,
            "confrsn_oth1": np.nan,
            "confrsn_oth2": np.nan,
            "confrsn_oth3": np.nan,
        },
        # -99 missing state aligned via 4-tuple fallback (missing eavs_row_id on both sides).
        {
            "eavs_row_id": np.nan,
            "Year": 2024,
            "State_Abbr": "MT",
            "State_Full": "Montana",
            "FIPSCode": "3000100000",
            "Jurisdiction_Name": "BEAVERHEAD COUNTY",
            "regist_tot": 600.0,
            "turnout_tot": 450.0,
            "confnotc_tot": 50.0,
            "confrsn_moved": np.nan,
        },
        # Verified-zero-denominator jurisdiction alongside positive county.
        {
            "eavs_row_id": "2024|CO|0800100000",
            "Year": 2024,
            "State_Abbr": "CO",
            "State_Full": "Colorado",
            "FIPSCode": "0800100000",
            "Jurisdiction_Name": "ADAMS COUNTY",
            "regist_tot": 800.0,
            "turnout_tot": 600.0,
            "confnotc_tot": 100.0,
            "confrsn_moved": 25.0,
        },
        {
            "eavs_row_id": "2024|CO|0800300000",
            "Year": 2024,
            "State_Abbr": "CO",
            "State_Full": "Colorado",
            "FIPSCode": "0800300000",
            "Jurisdiction_Name": "ALAMOSA COUNTY",
            "regist_tot": 200.0,
            "turnout_tot": 150.0,
            "confnotc_tot": 0.0,
            "confrsn_moved": 0.0,
        },
        # Anomaly row: confnotc_tot == 0 with confrsn_moved > 0 (excluded from matched sums).
        {
            "eavs_row_id": "2024|FL|1200100000",
            "Year": 2024,
            "State_Abbr": "FL",
            "State_Full": "Florida",
            "FIPSCode": "1200100000",
            "Jurisdiction_Name": "ALACHUA COUNTY",
            "regist_tot": 500.0,
            "turnout_tot": 400.0,
            "confnotc_tot": 0.0,
            "confrsn_moved": 5.0,
        },
        # Sum-of-shares > 1.0 flag.
        {
            "eavs_row_id": "2024|NV|3200100000",
            "Year": 2024,
            "State_Abbr": "NV",
            "State_Full": "Nevada",
            "FIPSCode": "3200100000",
            "Jurisdiction_Name": "CHURCHILL COUNTY",
            "regist_tot": 500.0,
            "turnout_tot": 400.0,
            "confnotc_tot": 100.0,
            "confrsn_moved": 70.0,
            "confrsn_novote": 50.0,
        },
        # Multi-slot -99 / -88 / -77 combination row (oth1=-99, oth2=-88, oth3=-77 -> -99).
        {
            "eavs_row_id": "2024|VA|5100100000",
            "Year": 2024,
            "State_Abbr": "VA",
            "State_Full": "Virginia",
            "FIPSCode": "5100100000",
            "Jurisdiction_Name": "ACCOMACK COUNTY",
            "regist_tot": 500.0,
            "turnout_tot": 400.0,
            "confnotc_tot": 100.0,
            "confrsn_oth1": np.nan,
            "confrsn_oth2": np.nan,
            "confrsn_oth3": np.nan,
        },
        # Multi-slot -88 / -77 / -66 combination row -> -88.
        {
            "eavs_row_id": "2024|OH|3900100000",
            "Year": 2024,
            "State_Abbr": "OH",
            "State_Full": "Ohio",
            "FIPSCode": "3900100000",
            "Jurisdiction_Name": "ADAMS COUNTY",
            "regist_tot": 500.0,
            "turnout_tot": 400.0,
            "confnotc_tot": 100.0,
            "confrsn_oth1": np.nan,
            "confrsn_oth2": np.nan,
            "confrsn_oth3": np.nan,
        },
        # All-null column to exercise .dropna(axis=1, how="all").
    ]
    survey = pd.DataFrame(survey_rows)
    survey["confrsn_undeliv"] = np.nan

    sentinel_rows = [
        {
            "eavs_row_id": "2024|WY|5600100000",
            "Year": 2024,
            "State_Abbr": "WY",
            "FIPSCode": "5600100000",
            "Jurisdiction_Name": "ALBANY COUNTY",
            "confnotc_tot": -99,
            "confrsn_moved": -77,
            "confrsn_oth1": -99,
            "confrsn_oth2": -88,
            "confrsn_oth3": -77,
        },
        {
            "eavs_row_id": np.nan,
            "Year": 2024,
            "State_Abbr": "MT",
            "FIPSCode": "3000100000",
            "Jurisdiction_Name": "  beaverhead   county ",
            "confnotc_tot": np.nan,
            "confrsn_moved": -99,
            "confrsn_oth1": np.nan,
            "confrsn_oth2": np.nan,
            "confrsn_oth3": np.nan,
        },
        {
            "eavs_row_id": "2024|VA|5100100000",
            "Year": 2024,
            "State_Abbr": "VA",
            "FIPSCode": "5100100000",
            "Jurisdiction_Name": "ACCOMACK COUNTY",
            "confnotc_tot": np.nan,
            "confrsn_moved": np.nan,
            "confrsn_oth1": -99,
            "confrsn_oth2": -88,
            "confrsn_oth3": -77,
        },
        {
            "eavs_row_id": "2024|OH|3900100000",
            "Year": 2024,
            "State_Abbr": "OH",
            "FIPSCode": "3900100000",
            "Jurisdiction_Name": "ADAMS COUNTY",
            "confnotc_tot": np.nan,
            "confrsn_moved": np.nan,
            "confrsn_oth1": -88,
            "confrsn_oth2": -77,
            "confrsn_oth3": -66,
        },
    ]
    sentinels = pd.DataFrame(sentinel_rows)
    return survey, sentinels


def test_no_eavs_or_loguru_imports_and_function_json_files_exist():
    checked = [
        NRS_DIR / "run.py",
        NRS_DIR / "rules.py",
        CORE_DIR / "sentinels.py",
        CORE_DIR / "coverage.py",
    ]
    forbidden = ("eavs", "loguru")
    for path in checked:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for pkg in forbidden:
                        assert alias.name != pkg and not alias.name.startswith(f"{pkg}."), (
                            f"Unexpected {pkg} import in {path}: {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                for pkg in forbidden:
                    assert node.module != pkg and not node.module.startswith(f"{pkg}."), (
                        f"Unexpected {pkg} import in {path}: {node.module}"
                    )

    spec = json.loads((NRS_DIR / "function.json").read_text(encoding="utf-8"))
    listed = spec["files"]
    for rel in (
        "functions/notice_reason_shares/run.py",
        "functions/notice_reason_shares/rules.py",
        "functions/_eavs_core/io_helpers.py",
        "functions/_eavs_core/fips_helpers.py",
        "functions/_eavs_core/sentinels.py",
        "functions/_eavs_core/coverage.py",
        "uv.lock",
    ):
        assert rel in listed
    for rel in listed:
        assert (HERE / rel).is_file(), f"Missing listed file: {rel}"


# Removable once ticket seeufdd-k5bb drops the pinned `eavs` dependency.
def test_parity_with_installed_eavs():
    eavs_agg = pytest.importorskip("eavs.aggregate")
    eavs_prov = pytest.importorskip("eavs.provenance")
    eavs_sent = pytest.importorskip("eavs.sentinels")
    eavs_stm = pytest.importorskip("eavs.state_topic_metrics")

    assert MIN_COVERAGE_SHARE == eavs_agg.MIN_COVERAGE_SHARE
    assert LIST_MAINTENANCE_METHODOLOGY_NOTE == eavs_prov.LIST_MAINTENANCE_METHODOLOGY_NOTE
    assert CONFRSN_SPECS == eavs_stm.CONFRSN_SPECS
    assert CONFIRMATION_NOTICE_REASON_COLUMNS == eavs_stm.CONFIRMATION_NOTICE_REASON_COLUMNS

    survey, sentinels = _build_multi_state_fixture()
    survey_clean = survey.dropna(axis=1, how="all")

    for years in ((2024,), (2022,), None):
        native = compute_confirmation_notice_reason_shares(
            survey_clean, sentinels=sentinels, years=years
        )
        ref = eavs_stm.compute_confirmation_notice_reason_shares(
            survey_clean, sentinels=sentinels, years=years
        )
        pd.testing.assert_frame_equal(
            native, ref, check_exact=False, rtol=1e-12, atol=1e-12, check_dtype=True
        )
        assert native.attrs == ref.attrs

    text_samples = [
        "DATA NOT AVAILABLE",
        "DNA",
        "DNA (Data Not Available)",
        "DOES NOT APPLY",
        "N/A",
        "VALID SKIP",
        "ITEM NOT COVERED IN EAVS YEAR",
        "-99.0",
        "-88.0",
        "-77.0",
        "-66.0",
        "DNA / N/A",
        "N/A / VALID SKIP",
        "42",
        "other",
        "",
    ]
    for sample in text_samples:
        assert _parse_string_sentinel_code(sample) == eavs_sent._parse_string_sentinel_code(sample)

    # Confirm exact dual-coverage helper parity.
    p = pd.Series([0.9, 0.7, 0.8], dtype="float64")
    rt_c = pd.Series([90.0, 0.0, 80.0], dtype="float64")
    rt_t = pd.Series([100.0, 0.0, 100.0], dtype="float64")
    tt_c = pd.Series([85.0, 0.0, 75.0], dtype="float64")
    tt_t = pd.Series([100.0, 0.0, 100.0], dtype="float64")
    n_vb, n_eff = combine_dual_voter_base_coverage(p, rt_c, rt_t, tt_c, tt_t)
    r_vb, r_eff = eavs_agg.combine_dual_voter_base_coverage(p, rt_c, rt_t, tt_c, tt_t)
    pd.testing.assert_series_equal(n_vb, r_vb)
    pd.testing.assert_series_equal(n_eff, r_eff)

    ns = pd.Series([-77.0, -99.0, np.nan, -77.0], dtype="float64")
    ds = pd.Series([-88.0, -88.0, -99.0, -99.0], dtype="float64")
    pd.testing.assert_series_equal(
        combine_rate_sentinels(ns, ds),
        eavs_agg.combine_rate_sentinels(ns, ds),
    )


def test_standalone_ground_truth_rules_and_sentinels():
    survey, sentinels = _build_multi_state_fixture()
    survey_clean = survey.dropna(axis=1, how="all")

    out = compute_confirmation_notice_reason_shares(
        survey_clean, sentinels=sentinels, years=(2024,)
    )
    assert out.attrs["methodology_note"] == LIST_MAINTENANCE_METHODOLOGY_NOTE
    assert "Huber, Meredith, Morse & Steele (2021" in out.attrs["methodology_note"]
    assert "Stewart (2018/2019)" in out.attrs["methodology_note"]
    assert list(out.columns) == list(CONFIRMATION_NOTICE_REASON_COLUMNS)
    assert out.index.names == ["Year", "State_Abbr", "reason_key"]

    ga = out.loc[(2024, "GA")]
    assert sorted(ga.index.tolist()) == sorted(EXPECTED_REASON_KEYS)
    assert len(ga) == 12
    assert ga.loc["confrsn_moved", "share_of_notices"] == pytest.approx(0.40)
    assert ga.loc["confrsn_novote", "share_of_notices"] == pytest.approx(0.20)
    assert ga.loc["confrsn_other", "share_of_notices"] == pytest.approx(0.025)
    assert bool(ga.loc["confrsn_moved", "meets_coverage_threshold"]) is True
    assert bool(ga.loc["confrsn_moved", "confrsn_sum_gt_one_flag"]) is False
    assert pd.isna(ga.loc["confrsn_undeliv", "share_of_notices"])
    assert bool(ga.loc["confrsn_undeliv", "meets_coverage_threshold"]) is False

    # TX coverage is 70% < 80% threshold -> suppressed NaN, meets_coverage_threshold=False.
    tx = out.loc[(2024, "TX"), :]
    assert pd.isna(tx.loc["confrsn_moved", "share_of_notices"])
    assert tx.loc["confrsn_moved", "coverage_share"] == pytest.approx(0.70)
    assert bool(tx.loc["confrsn_moved", "meets_coverage_threshold"]) is False

    # ND: confnotc_tot=-88, child -77 propagated to -88 -> not_applicable_share=1.0, never 0.
    nd = out.loc[(2024, "ND")]
    assert pd.isna(nd.loc["confrsn_moved", "share_of_notices"])
    assert nd.loc["confrsn_moved", "not_applicable_share"] == pytest.approx(1.0)
    assert nd.loc["confrsn_moved", "not_available_share"] == pytest.approx(0.0)
    assert nd.loc["confrsn_other", "not_applicable_share"] == pytest.approx(1.0)

    # WY (eavs_row_id sentinel join) & MT (4-tuple fallback sentinel join): not_available_share=1.0.
    wy = out.loc[(2024, "WY")]
    assert pd.isna(wy.loc["confrsn_moved", "share_of_notices"])
    assert wy.loc["confrsn_moved", "not_available_share"] == pytest.approx(1.0)
    assert wy.loc["confrsn_other", "not_available_share"] == pytest.approx(1.0)

    mt = out.loc[(2024, "MT")]
    assert pd.isna(mt.loc["confrsn_moved", "share_of_notices"])
    assert mt.loc["confrsn_moved", "not_available_share"] == pytest.approx(1.0)

    # VA multi-slot (-99, -88, -77) -> -99; OH multi-slot (-88, -77, -66) -> -88.
    assert out.loc[(2024, "VA", "confrsn_other"), "not_available_share"] == pytest.approx(1.0)
    assert out.loc[(2024, "OH", "confrsn_other"), "not_applicable_share"] == pytest.approx(1.0)

    # CO verified-zero-denominator county keeps coverage 100% and exact share 25 / 100 = 0.25.
    co = out.loc[(2024, "CO", "confrsn_moved")]
    assert co["share_of_notices"] == pytest.approx(0.25)
    assert co["coverage_share"] == pytest.approx(1.0)
    assert bool(co["meets_coverage_threshold"]) is True

    # FL anomaly (confnotc_tot=0, confrsn_moved=5) excluded from matched rate sums.
    fl = out.loc[(2024, "FL", "confrsn_moved")]
    assert pd.isna(fl["share_of_notices"])
    assert bool(fl["meets_coverage_threshold"]) is False

    # NV sum of shares 0.70 + 0.50 = 1.20 > 1.0 -> confrsn_sum_gt_one_flag=True.
    assert bool(out.loc[(2024, "NV", "confrsn_moved"), "confrsn_sum_gt_one_flag"]) is True

    # Pre-2024 cycle yields typed empty MultiIndex frame with methodology note intact.
    empty_2022 = compute_confirmation_notice_reason_shares(
        survey_clean, sentinels=sentinels, years=(2022,)
    )
    assert empty_2022.empty
    assert empty_2022.index.names == ["Year", "State_Abbr", "reason_key"]
    assert empty_2022.attrs["methodology_note"] == LIST_MAINTENANCE_METHODOLOGY_NOTE

    # Exact 80% coverage threshold passes (>= MIN_COVERAGE_SHARE).
    boundary = pd.DataFrame(
        [
            {
                "eavs_row_id": "2024|IA|1900100000",
                "Year": 2024,
                "State_Abbr": "IA",
                "FIPSCode": "1900100000",
                "Jurisdiction_Name": "ADAIR COUNTY",
                "regist_tot": 800.0,
                "turnout_tot": 640.0,
                "confnotc_tot": 80.0,
                "confrsn_moved": 20.0,
            },
            {
                "eavs_row_id": "2024|IA|1900300000",
                "Year": 2024,
                "State_Abbr": "IA",
                "FIPSCode": "1900300000",
                "Jurisdiction_Name": "ADAMS COUNTY",
                "regist_tot": 200.0,
                "turnout_tot": 160.0,
                "confnotc_tot": 20.0,
                "confrsn_moved": np.nan,
            },
        ]
    )
    b_out = compute_confirmation_notice_reason_shares(boundary, years=(2024,))
    assert b_out.loc[(2024, "IA", "confrsn_moved"), "coverage_share"] == pytest.approx(0.80)
    assert bool(b_out.loc[(2024, "IA", "confrsn_moved"), "meets_coverage_threshold"]) is True
    assert b_out.loc[(2024, "IA", "confrsn_moved"), "share_of_notices"] == pytest.approx(0.25)


def test_multi_slot_and_wide_sentinel_fast_path():
    ts = pd.DataFrame(
        {
            "eavs_row_id": ["r1", "r2", "r3"],
            "Year": [2024, 2024, 2024],
            "State_Abbr": ["GA", "GA", "GA"],
            "FIPSCode": ["1300100000", "1300300000", "1300500000"],
            "Jurisdiction_Name": ["A", "B", "C"],
            "confrsn_moved": [np.nan, np.nan, 10.0],
        }
    )
    wide = pd.DataFrame(
        {
            "eavs_row_id": ["r1", "r2", "r3"],
            "Year": [2024, 2024, 2024],
            "State_Abbr": ["GA", "GA", "GA"],
            "FIPSCode": ["1300100000", "1300300000", "1300500000"],
            "Jurisdiction_Name": ["A", "B", "C"],
            "confrsn_moved": pd.Series([-99, -88, pd.NA], dtype=pd.ArrowDtype(pa.int8())),
        }
    )
    codes = sentinel_series_for_column(ts, "confrsn_moved", ts["confrsn_moved"], wide)
    assert codes.tolist()[:2] == [-99.0, -88.0]
    assert pd.isna(codes.iloc[2])

    # Non-NA combined value masks out slot sentinels.
    s1 = pd.Series([-99.0, -88.0, -77.0, -77.0])
    s2 = pd.Series([-88.0, -77.0, -66.0, -99.0])
    combined = pd.Series([np.nan, np.nan, np.nan, 5.0])
    res = combine_multi_slot_sentinels([s1, s2], combined)
    assert res.iloc[:3].tolist() == [-99.0, -88.0, -77.0]
    assert pd.isna(res.iloc[3])


def test_run_py_non_empty_pre_2024_and_empty_survey(monkeypatch: pytest.MonkeyPatch):
    run_mod = _load_run_module(monkeypatch)
    survey, sentinels = _build_multi_state_fixture()

    out = run_mod.notice_reason_shares(
        {"survey": _FakeArrowTable(survey), "answer_codes": _FakeArrowTable(sentinels)},
        {},
    )
    assert list(out.columns) == run_mod.COLUMNS
    assert not out.empty
    assert (out["Year"] == 2024).all()
    ga_moved = out[(out["State_Abbr"] == "GA") & (out["reason_key"] == "confrsn_moved")]
    assert ga_moved["share_of_notices"].iloc[0] == pytest.approx(0.40)

    # Pre-2024-only input -> typed empty frame.
    pre_2024 = survey[survey["Year"] < 2024].copy()
    empty_pre = run_mod.notice_reason_shares(
        {"survey": _FakeArrowTable(pre_2024), "answer_codes": _FakeArrowTable(pd.DataFrame())},
        {},
    )
    assert empty_pre.empty
    assert list(empty_pre.columns) == run_mod.COLUMNS
    assert str(empty_pre["Year"].dtype) == "int64"
    assert str(empty_pre["meets_coverage_threshold"].dtype) == "bool"

    # 0-row empty survey (where .dropna(axis=1, how="all") drops ALL columns including Year).
    zero_row = pd.DataFrame(columns=survey.columns)
    empty_zero = run_mod.notice_reason_shares(
        {"survey": _FakeArrowTable(zero_row), "answer_codes": _FakeArrowTable(pd.DataFrame())},
        {},
    )
    assert empty_zero.empty
    assert list(empty_zero.columns) == run_mod.COLUMNS

    # All-null Year column also returns typed empty frame without KeyError.
    null_year = pd.DataFrame({"Year": [pd.NA], "State_Abbr": ["GA"]})
    empty_null = run_mod.notice_reason_shares(
        {"survey": _FakeArrowTable(null_year), "answer_codes": _FakeArrowTable(pd.DataFrame())},
        {},
    )
    assert empty_null.empty
    assert list(empty_null.columns) == run_mod.COLUMNS


def test_negative_controls(monkeypatch: pytest.MonkeyPatch):
    # 1. Retired legacy long-format sentinel ledger fails closed.
    legacy = pd.DataFrame(
        {
            "Year": [2024],
            "State_Abbr": ["GA"],
            "variable": ["confrsn_moved"],
            "sentinel_code": [-99],
        }
    )
    with pytest.raises(ValueError, match="Legacy long-format sentinel ledgers"):
        filter_sentinel_ledger_by_years(legacy, (2024,))
    with pytest.raises(ValueError, match="Legacy long-format sentinel ledgers"):
        sentinel_series_for_column(
            pd.DataFrame({"Year": [2024], "State_Abbr": ["GA"]}),
            "confrsn_moved",
            sentinels=legacy,
        )

    # 2. Text sentinels parse to exact precedence -99 > -88 > -77 > -66 and never coerce to 0.
    assert _parse_string_sentinel_code("DATA NOT AVAILABLE") == -99
    assert _parse_string_sentinel_code("DOES NOT APPLY") == -88
    assert _parse_string_sentinel_code("VALID SKIP") == -77
    assert _parse_string_sentinel_code("ITEM NOT COVERED IN EAVS YEAR") == -66
    assert _parse_string_sentinel_code("-99.0") == -99
    assert _parse_string_sentinel_code("DNA / N/A") == -99
    assert _parse_string_sentinel_code("N/A / VALID SKIP") == -88
    assert _parse_string_sentinel_code("VALID SKIP / ITEM NOT COVERED IN EAVS YEAR") == -77
    assert _parse_string_sentinel_code("0") is None
    assert _parse_string_sentinel_code("not_a_sentinel") is None

    raw_text = pd.Series(["DATA NOT AVAILABLE", "DOES NOT APPLY", "VALID SKIP", "-99.0", "12"])
    parsed = sentinel_series_for_column(
        pd.DataFrame(index=raw_text.index), "confrsn_moved", raw_text
    )
    assert parsed.iloc[:4].tolist() == [-99.0, -88.0, -77.0, -99.0]
    assert pd.isna(parsed.iloc[4])

    # 3. Duplicate (Year, State_Abbr, reason_key) raises ValueError.
    dup_frame = pd.DataFrame(
        {
            "Year": [2024, 2024],
            "State_Abbr": ["GA", "GA"],
            "reason_key": ["confrsn_moved", "confrsn_moved"],
            "reason_label": ["Moved", "Moved"],
            "count": [10.0, 10.0],
            "share_of_notices": [0.1, 0.1],
            "coverage_share": [1.0, 1.0],
            "meets_coverage_threshold": [True, True],
            "not_available_share": [0.0, 0.0],
            "not_applicable_share": [0.0, 0.0],
            "confrsn_sum_gt_one_flag": [False, False],
        }
    )
    monkeypatch.setattr(
        nrs_rules,
        "_build_confirmation_notice_reasons",
        lambda *_args, **_kwargs: dup_frame,
    )
    with pytest.raises(ValueError, match=r"duplicate \(Year, State_Abbr, reason_key\)"):
        compute_confirmation_notice_reason_shares(
            pd.DataFrame({"Year": [2024], "State_Abbr": ["GA"]}),
            years=(2024,),
        )

    # 4. Duplicate 4-tuple right keys raise ValueError when aligning uniquely.
    left = pd.DataFrame(
        {
            "Year": [2024],
            "State_Abbr": ["GA"],
            "FIPSCode": ["1300100000"],
            "Jurisdiction_Name": ["APPLING COUNTY"],
        }
    )
    dup_right = pd.DataFrame(
        {
            "Year": [2024, 2024],
            "State_Abbr": ["GA", "ga"],
            "FIPSCode": ["1300100000", "1300100000"],
            "Jurisdiction_Name": ["APPLING COUNTY", " appling  county "],
            "val": [-99, -88],
        }
    )
    with pytest.raises(ValueError, match="duplicate normalized 4-tuple keys"):
        align_by_eavs_row_id_or_4tuple(
            left, dup_right, value_cols=("val",), require_unique_right=True
        )
