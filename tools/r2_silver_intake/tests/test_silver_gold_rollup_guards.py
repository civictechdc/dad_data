"""Focused regression & planted negative-control tests for silver_gold_rollup_guards."""

from __future__ import annotations

import math
from typing import Any

import pyarrow as pa
import pytest

from r2_silver_intake.cli import build_silver_gold_rollups as mod
from r2_silver_intake.cli import silver_gold_rollup_guards as guards

_WRITEIN_SCHEMA = pa.schema(
    [
        ("writein_votes", pa.float64()),
        ("top_contest_ballots_evaluated", pa.float64()),
        ("all_contests_ballot_evaluations", pa.float64()),
    ]
)


def _method_in(method: str, raw_ballots_cast: int) -> dict[str, Any]:
    return {
        "Year": 2024,
        "State_Abbr": "MI",
        "geo_code": "26045",
        "election_type": "general",
        "trust_lane": "official",
        "voting_method_group": method,
        "county_fips_2022": "26045",
        "raw_ballots_cast": raw_ballots_cast,
    }


def _method_out(
    method: str,
    *,
    ballots_cast: int | None,
    county_total_ballots: int | None,
    ballot_share: float | None,
    is_suppressed: bool,
    suppression_reason: str,
) -> dict[str, Any]:
    return {
        "Year": 2024,
        "State_Abbr": "MI",
        "geo_code": "26045",
        "election_type": "general",
        "trust_lane": "official",
        "voting_method_group": method,
        "county_fips_2022": "26045",
        "ballots_cast": ballots_cast,
        "county_total_ballots": county_total_ballots,
        "ballot_share": ballot_share,
        "is_suppressed": is_suppressed,
        "suppression_reason": suppression_reason,
    }


def _mtbl(rows: list[dict[str, Any]]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=mod.CVR_BALLOT_METHOD_SCHEMA)


def test_gate_06_catches_full_suppressed_count_slack_two_rows() -> None:
    total = 111
    rows = [
        _method_out(
            "provisional",
            ballots_cast=None,
            county_total_ballots=total,
            ballot_share=None,
            is_suppressed=True,
            suppression_reason="k11_suppressed",
        ),
        _method_out(
            "other_or_all",
            ballots_cast=None,
            county_total_ballots=total,
            ballot_share=None,
            is_suppressed=True,
            suppression_reason="k11_suppressed",
        ),
        _method_out(
            "mail_absentee",
            ballots_cast=50,
            county_total_ballots=total,
            ballot_share=50 / total,
            is_suppressed=False,
            suppression_reason="",
        ),
        _method_out(
            "in_person_ed",
            ballots_cast=50,
            county_total_ballots=total,
            ballot_share=50 / total,
            is_suppressed=False,
            suppression_reason="",
        ),
    ]
    errs = guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(rows), None)
    assert any("residual slack 10 <= 11 across 2 suppressed rows" in e for e in errs)


def test_gate_06_catches_three_suppressed_slack_10() -> None:
    # Three hidden methods share 12 ballots, so none could have more than 10.
    rows = [
        _method_out(
            "provisional",
            ballots_cast=None,
            county_total_ballots=112,
            ballot_share=None,
            is_suppressed=True,
            suppression_reason="k11_suppressed",
        ),
        _method_out(
            "other_or_all",
            ballots_cast=None,
            county_total_ballots=112,
            ballot_share=None,
            is_suppressed=True,
            suppression_reason="k11_suppressed",
        ),
        _method_out(
            "early_in_person",
            ballots_cast=None,
            county_total_ballots=112,
            ballot_share=None,
            is_suppressed=True,
            suppression_reason="k11_suppressed",
        ),
        _method_out(
            "mail_absentee",
            ballots_cast=50,
            county_total_ballots=112,
            ballot_share=50 / 112,
            is_suppressed=False,
            suppression_reason="",
        ),
        _method_out(
            "in_person_ed",
            ballots_cast=50,
            county_total_ballots=112,
            ballot_share=50 / 112,
            is_suppressed=False,
            suppression_reason="",
        ),
    ]
    errs = guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(rows), None)
    assert any("residual slack 10 <= 11 across 3 suppressed rows" in e for e in errs)


def test_suppression_engine_satisfies_full_suppressed_count_slack() -> None:
    # provisional=5, other_or_all=6, early_in_person=0 (total=111) has hidden_sum=11 across 3
    # suppressed rows (slack 9 < 11); pulling in_person_ed=50 yields hidden_sum=61, slack=58 >= 11.
    out = guards._apply_k11_and_complementary_suppression(
        [
            _method_in("provisional", 5),
            _method_in("other_or_all", 6),
            _method_in("early_in_person", 0),
            _method_in("mail_absentee", 50),
            _method_in("in_person_ed", 50),
        ]
    )
    by_m = {r["voting_method_group"]: r for r in out}
    assert by_m["in_person_ed"]["is_suppressed"] is True
    assert by_m["mail_absentee"]["is_suppressed"] is False
    assert guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(out), None) == []


@pytest.mark.parametrize(
    ("is_suppressed", "reason", "ballots_cast", "ballot_share"),
    [
        (True, "", None, None),
        (True, "rate_total_lt_100", None, None),
        (True, "k11_small_cell", None, None),
        (True, "k11_complement", None, None),
        (False, "k11_suppressed", 50, 0.5),
        (False, "rate_total_lt_100", 50, 0.5),
    ],
)
def test_gate_06_enforces_suppression_flag_reason_bijection(
    is_suppressed: bool,
    reason: str,
    ballots_cast: int | None,
    ballot_share: float | None,
) -> None:
    rows = [
        _method_out(
            "provisional",
            ballots_cast=ballots_cast,
            county_total_ballots=100,
            ballot_share=ballot_share,
            is_suppressed=is_suppressed,
            suppression_reason=reason,
        ),
        _method_out(
            "mail_absentee",
            ballots_cast=None if is_suppressed else 50,
            county_total_ballots=100,
            ballot_share=None if is_suppressed else 0.5,
            is_suppressed=is_suppressed,
            suppression_reason="k11_suppressed" if is_suppressed else "",
        ),
    ]
    errs = guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(rows), None)
    assert errs


def test_gate_06_rejects_unsuppressed_sum_mismatch() -> None:
    rows = [
        _method_out(
            "mail_absentee",
            ballots_cast=50,
            county_total_ballots=120,
            ballot_share=50 / 120,
            is_suppressed=False,
            suppression_reason="",
        ),
        _method_out(
            "in_person_ed",
            ballots_cast=50,
            county_total_ballots=120,
            ballot_share=50 / 120,
            is_suppressed=False,
            suppression_reason="",
        ),
    ]
    errs = guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(rows), None)
    assert any("unsuppressed sum 100 != county_total_ballots 120" in e for e in errs)


def test_sub_k11_county_total_masked_and_gate_06_total_checks() -> None:
    # Single-row total=5 -> county_total_ballots must be None.
    single_out = guards._apply_k11_and_complementary_suppression([_method_in("provisional", 5)])
    assert single_out[0]["is_suppressed"] is True
    assert single_out[0]["county_total_ballots"] is None
    assert guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(single_out), None) == []

    # Multi-row 3 + 4 = 7 -> all suppressed with county_total_ballots=None.
    multi_out = guards._apply_k11_and_complementary_suppression(
        [_method_in("provisional", 3), _method_in("other_or_all", 4)]
    )
    assert all(r["is_suppressed"] and r["county_total_ballots"] is None for r in multi_out)
    assert guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(multi_out), None) == []

    # Leaving 0 < total < 11 unmasked fails Gate 6.
    leaked_total = [{**r, "county_total_ballots": 7} for r in multi_out]
    errs_sub11 = guards.validate_gate_06_k11_and_complementary_suppression(
        _mtbl(leaked_total), None
    )
    assert any("invalid or unmasked county_total_ballots=7" in e for e in errs_sub11)

    # Negative total fails Gate 6.
    neg_total = [{**r, "county_total_ballots": -5} for r in multi_out]
    errs_neg = guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(neg_total), None)
    assert any("invalid or unmasked county_total_ballots=-5" in e for e in errs_neg)

    # Null total on unsuppressed row fails Gate 6.
    null_unsup = [
        _method_out(
            "mail_absentee",
            ballots_cast=50,
            county_total_ballots=None,
            ballot_share=None,
            is_suppressed=False,
            suppression_reason="",
        )
    ]
    errs_null = guards.validate_gate_06_k11_and_complementary_suppression(_mtbl(null_unsup), None)
    assert any("null county_total_ballots with 1 unsuppressed rows" in e for e in errs_null)


@pytest.mark.parametrize(
    ("counts", "k", "expected"),
    [
        ((5, 6), 11, None),
        ((3, 4, 5), 11, None),
        ((0, 5, 6), 11, None),
        ((5, 7), 11, None),
        ((3, 4, 6), 11, None),
        ((5, 8), 11, 13),
        ((3, 4, 7), 11, 14),
        ((5, 7), 12, None),
    ],
)
def test_gate_06_checks_slack_even_when_no_method_is_shown(
    counts: tuple[int, ...], k: int, expected: int | None
) -> None:
    rows = mod._apply_k11_and_complementary_suppression(
        [_method_in(str(i), count) for i, count in enumerate(counts)], min_k=k
    )
    assert all(r["is_suppressed"] and r["county_total_ballots"] == expected for r in rows)
    assert mod.validate_gate_06_k11_and_complementary_suppression(_mtbl(rows), None, min_k=k) == []
    for bad_total in (k + len(rows) - 2, k + len(rows) - 1):
        unsafe = [r | {"county_total_ballots": bad_total} for r in rows]
        errors = mod.validate_gate_06_k11_and_complementary_suppression(
            _mtbl(unsafe), None, min_k=k
        )
        assert any("slack" in e for e in errors), bad_total


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("top_contest_ballots_evaluated", 7),
        ("top_contest_residual_votes", 1),
        ("top_contest_residual_vote_rate", 1 / 7),
        ("writein_votes", 0),
        ("cvr_vs_official_ratio", 0.7),
        ("official_benchmark_votes", 10),
        ("benchmark_eavs_turnout_tot", 10),
        ("reconciliation_grade", "undercount_partial_masked"),
        ("reconciled_vs_official", True),
        ("reconciled_vs_official", None),
        ("all_contests_ballot_evaluations", 7),
        ("all_contests_undervotes", 1),
        ("all_contests_overvotes", 1),
        ("all_contests_residual_votes", 1),
        ("all_contests_residual_vote_rate", 1 / 7),
    ],
)
def test_gate_06_rejects_each_forensics_leak_only_on_the_matching_key(
    column: str, value: Any
) -> None:
    raw = _method_in("mail_absentee", 7)
    methods = _mtbl(mod._apply_k11_and_complementary_suppression([raw]))
    key = {col: raw[col] for col in mod.CVR_FORENSICS_PK}
    masked = key | {"n_contests": 1, "reconciled_vs_official": False}
    other = masked | {
        "trust_lane": "civic_reference",
        "top_contest_ballots_evaluated": 100,
        "reconciliation_grade": "reconciled_strict_1pct",
    }
    safe = pa.Table.from_pylist([other, masked], schema=mod.CVR_FORENSICS_SCHEMA)
    assert mod.validate_gate_06_k11_and_complementary_suppression(methods, safe) == []
    assert mod.validate_gate_06_k11_and_complementary_suppression(None, safe) == []
    bad = pa.Table.from_pylist([other, masked | {column: value}], schema=mod.CVR_FORENSICS_SCHEMA)
    for companion in (methods, None):
        errors = mod.validate_gate_06_k11_and_complementary_suppression(companion, bad)
        if companion is None and column == "top_contest_ballots_evaluated":
            # Only the method table identifies a total that should have been hidden.
            assert not errors
        else:
            assert any(column in error for error in errors)


def test_zero_top_count_is_not_a_privacy_mask() -> None:
    raw = _method_in("mail_absentee", 0)
    methods = _mtbl(mod._apply_k11_and_complementary_suppression([raw]))
    assert methods["county_total_ballots"].to_pylist() == [0]
    row = raw | {
        "top_contest_ballots_evaluated": 0,
        "all_contests_ballot_evaluations": 0,
        "reconciliation_grade": "unbenchmarked",
        "reconciled_vs_official": False,
        "n_contests": 1,
    }
    forensics = pa.Table.from_pylist([row], schema=mod.CVR_FORENSICS_SCHEMA)
    assert mod.validate_gate_06_k11_and_complementary_suppression(methods, forensics) == []
    assert mod.validate_gate_06_k11_and_complementary_suppression(None, forensics) == []


def test_gate_06_requires_a_forensics_row_for_each_hidden_total() -> None:
    methods = _mtbl(mod._apply_k11_and_complementary_suppression([_method_in("mail_absentee", 7)]))
    empty = pa.Table.from_pylist([], schema=mod.CVR_FORENSICS_SCHEMA)
    errors = mod.validate_gate_06_k11_and_complementary_suppression(methods, empty)
    assert any("missing forensics rows" in error for error in errors)


@pytest.mark.parametrize(
    ("raw_wi", "top_ballots", "expected"),
    [
        (None, 100.0, None),
        (0.0, 0.0, 0.0),
        (math.nan, 100.0, None),
        (math.inf, 100.0, None),
        (-math.inf, 100.0, None),
        (25.0, math.nan, None),
        (25.0, math.inf, None),
        (25.0, -math.inf, None),
        (25.0, None, None),
        (25.0, 30.0, None),
        (10.0, 100.0, None),
        (-5.0, 100.0, None),
        (25.0, 25.0, None),
        (11.0, 22.0, 11.0),
        (25.0, 100.0, 25.0),
    ],
)
def test_mask_writein_votes_k11_finite_and_bounds(
    raw_wi: float | None,
    top_ballots: float | None,
    expected: float | None,
) -> None:
    assert mod.mask_writein_votes_k11(raw_wi, top_ballots) == expected


@pytest.mark.parametrize(
    ("wi", "top_ballots"),
    [
        (math.nan, 100.0),
        (math.inf, 100.0),
        (-math.inf, 100.0),
        (25.0, math.nan),
        (25.0, math.inf),
        (25.0, -math.inf),
    ],
)
def test_gate_06_rejects_nonfinite_writein_and_denom(wi: float, top_ballots: float) -> None:
    ftbl = pa.Table.from_pylist(
        [
            {
                "writein_votes": wi,
                "top_contest_ballots_evaluated": top_ballots,
                "all_contests_ballot_evaluations": 1000.0,
            }
        ],
        schema=_WRITEIN_SCHEMA,
    )
    errs = guards.validate_gate_06_k11_and_complementary_suppression(None, ftbl)
    assert errs


@pytest.mark.parametrize(
    ("raw_vt", "expected"),
    [
        ("total_votes", (True, "all_modes_unsplit")),
        ("TOTAL_VOTES", (True, "all_modes_unsplit")),
        ("total  votes", (True, "all_modes_unsplit")),
        ("pre_process", (False, "mail_absentee")),
        ("pre-process", (False, "mail_absentee")),
        ("pre process", (False, "mail_absentee")),
    ],
)
def test_map_enr_vote_type_normalizes_total_and_preprocess(
    raw_vt: str, expected: tuple[bool, str]
) -> None:
    assert mod._map_enr_vote_type(raw_vt) == expected


def test_overvote_suppression_hides_the_subtraction_partner_and_rejects_restored_counts() -> None:
    from r2_silver_intake.cli.silver_gold_rollup_cvr import _finalize_cvr_tables

    rows = [
        _method_in("mail_absentee", 100)
        | {
            "geo_code": str(i),
            "top_contest_ballots_evaluated": 100,
            "all_contests_overvotes": n,
            "all_contests_undervotes": 20,
            "all_contests_residual_votes": 20 + n,
        }
        for i, n in enumerate((0, 1, 10, 11))
    ]
    table, _ = _finalize_cvr_tables(rows, [])
    assert table["all_contests_overvotes"].to_pylist() == [0, None, None, 11]
    assert table["all_contests_undervotes"].to_pylist() == [20, None, None, 20]
    check = guards.validate_gate_06_k11_and_complementary_suppression
    assert check(None, table) == []
    leaked = pa.Table.from_pylist(rows, schema=table.schema)
    assert any("overvotes" in e for e in check(None, leaked))


@pytest.mark.parametrize("scope", ["all_contests", "top_contest"])
@pytest.mark.parametrize(("votes", "rate"), [(5.0, 0.005), (None, 0.005)])
def test_gate_06_rejects_small_residual_or_orphan_rate_on_hidden_split(scope, votes, rate) -> None:
    row = _method_in("mail_absentee", 1000) | {
        "top_contest_ballots_evaluated": 1000,
        "all_contests_ballot_evaluations": 1000,
        "all_contests_overvotes": None,
        "all_contests_undervotes": None,
        f"{scope}_residual_votes": votes,
        f"{scope}_residual_vote_rate": rate,
    }
    table = pa.Table.from_pylist([row], schema=mod.CVR_FORENSICS_SCHEMA)
    errors = guards.validate_gate_06_k11_and_complementary_suppression(None, table)
    assert any(f"{scope}_residual" in error for error in errors)
    from r2_silver_intake.cli.silver_gold_rollup_cvr import _finalize_cvr_tables

    safe, _ = _finalize_cvr_tables([row], [])
    assert safe[f"{scope}_residual_votes"].to_pylist() == [None]
    assert safe[f"{scope}_residual_vote_rate"].to_pylist() == [None]
    assert guards.validate_gate_06_k11_and_complementary_suppression(None, safe) == []


@pytest.mark.parametrize(
    ("scope", "residual", "mode", "should_mask"),
    [
        ("all_contests", 10.5, "separable_explicit", True),
        ("all_contests", 11.0, "separable_explicit", True),
        ("all_contests", 11.5, "separable_explicit", True),
        ("all_contests", 12.0, "separable_explicit", True),
        ("all_contests", 12.5, "separable_explicit", False),
        ("all_contests", 13.0, "separable_explicit", False),
        ("all_contests", 0.0, "separable_explicit", True),  # impossible when overvotes was 1..10
        ("all_contests", 12.0, "combined_residual_only", True),
        ("all_contests", 0.0, "combined_residual_only", False),  # genuine combined zero stays zero
        ("top_contest", 10.5, "separable_explicit", True),
        ("top_contest", 11.0, "separable_explicit", True),
        ("top_contest", 12.0, "separable_explicit", True),
        ("top_contest", 12.5, "separable_explicit", False),
        ("top_contest", 13.0, "separable_explicit", False),
        ("top_contest", 0.0, "separable_explicit", False),  # top contest may have 0 residuals
        ("all_contests", -1.0, "separable_explicit", True),
        ("top_contest", math.nan, "separable_explicit", True),
        ("all_contests", math.inf, "separable_explicit", True),
    ],
)
def test_forensics_residual_exact_pin_12_and_nonfinite(
    scope: str, residual: float, mode: str, should_mask: bool
) -> None:
    from r2_silver_intake.cli.silver_gold_rollup_cvr import _finalize_cvr_tables

    count_col = f"{scope}_residual_votes"
    rate_col = f"{scope}_residual_vote_rate"
    rate = residual / 1000.0 if math.isfinite(residual) else 0.01
    row = _method_in("mail_absentee", 1000) | {
        "residual_reporting_mode": mode,
        "top_contest_ballots_evaluated": 1000,
        "all_contests_ballot_evaluations": 1000,
        "all_contests_overvotes": None,
        "all_contests_undervotes": None,
        "all_contests_residual_votes": 100.0,
        "all_contests_residual_vote_rate": 0.1,
        "top_contest_residual_votes": 100.0,
        "top_contest_residual_vote_rate": 0.1,
        count_col: residual,
        rate_col: rate,
    }
    raw_tbl = pa.Table.from_pylist([row], schema=mod.CVR_FORENSICS_SCHEMA)
    errors = guards.validate_gate_06_k11_and_complementary_suppression(None, raw_tbl)
    if should_mask:
        assert any(count_col in e for e in errors), (scope, residual, mode, errors)
    else:
        assert errors == [], (scope, residual, mode, errors)

    finalized, _ = _finalize_cvr_tables([row], [])
    expected_val = None if should_mask else residual
    expected_rate = None if should_mask else rate
    assert finalized[count_col].to_pylist() == [expected_val]
    assert finalized[rate_col].to_pylist() == [expected_rate]
    assert guards.validate_gate_06_k11_and_complementary_suppression(None, finalized) == []


def test_forensics_suppressed_overvotes_masks_both_residuals_at_12() -> None:
    from r2_silver_intake.cli.silver_gold_rollup_cvr import _finalize_cvr_tables

    row = _method_in("mail_absentee", 1000) | {
        "residual_reporting_mode": "separable_explicit",
        "n_contests": 25,
        "top_contest_ballots_evaluated": 1000,
        "top_contest_residual_votes": 12.0,
        "top_contest_residual_vote_rate": 0.012,
        "all_contests_ballot_evaluations": 1000,
        "all_contests_overvotes": 1.0,
        "all_contests_undervotes": 11.0,
        "all_contests_residual_votes": 12.0,
        "all_contests_residual_vote_rate": 0.012,
    }
    finalized, _ = _finalize_cvr_tables([row], [])
    assert finalized["all_contests_overvotes"].to_pylist() == [None]
    assert finalized["all_contests_undervotes"].to_pylist() == [None]
    assert finalized["all_contests_residual_votes"].to_pylist() == [None]
    assert finalized["all_contests_residual_vote_rate"].to_pylist() == [None]
    assert finalized["top_contest_residual_votes"].to_pylist() == [None]
    assert finalized["top_contest_residual_vote_rate"].to_pylist() == [None]
    assert guards.validate_gate_06_k11_and_complementary_suppression(None, finalized) == []
