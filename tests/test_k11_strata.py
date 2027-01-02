"""Unit, negative-control, and publish integration tests for k11_strata, k11_wide_gate, and publish_gates."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from ddk.platform import LocalFilesystemStorageAdapter
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import publish
import publish_gates
from tools.r2_silver_intake.r2_silver_intake.k11_strata import (
    _sparse_rows,
    check_flagged_suppression_margins,
    check_grouped_disclosure,
)
from tools.r2_silver_intake.r2_silver_intake.k11_wide_gate import check_wide_k11_disclosure


def _pq_bytes(rows: list[dict[str, object]]) -> bytes:
    buf = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pylist(rows), buf)
    return buf.getvalue().to_pybytes()


def _open_pf(raw: bytes) -> pq.ParquetFile:
    return pq.ParquetFile(pa.BufferReader(raw))


def _table_entry(
    name: str,
    raw: bytes,
    *,
    schema_cols: list[str] | None = None,
) -> dict:
    entry: dict = {
        "table_name": name.replace("_", "-"),
        "contract_object": name,
        "members": [{"remote_key": "r", "sha256": sha256(raw).hexdigest()}],
    }
    if schema_cols is not None:
        entry["contract"] = {"schema": [{"properties": [{"name": c} for c in schema_cols]}]}
    return entry


def _churn_row(
    transition: str,
    count: int | None,
    *,
    suppressed: bool = False,
    dim: str = "overall",
    val: str = "ALL",
    total: int | None = 10666,
    cohort: str = "t0_panel",
    county: str = "37041",
) -> dict[str, object]:
    return {
        "State_Abbr": "NC",
        "county_fips_2022": county,
        "snapshot_t0_date": "2024-11-05",
        "snapshot_t1_date": "2026-12-14",
        "eric_status": "never_eric",
        "cohort_group": cohort,
        "status_transition": transition,
        "stratification_dim": dim,
        "stratum_value": val,
        "voter_count": count,
        "county_t0_total": total,
        "is_suppressed": suppressed,
    }


def _evid_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "county_fips_2022": "12086",
        "state_abbr": "FL",
        "county_code": "DAD",
        "county_name": "Miami-Dade",
        "election_year": 2016,
        "voting_date": "2016-11-04",
        "polling_location": "Site A",
        "bucket_5min_local": "10:00",
        "bucket_hour_local": 10,
        "after_7pm_flag": False,
        "total_checkins": 24,
        "after_7pm_checkins": 0,
        "white_checkins_k11": 12,
        "black_checkins_k11": 12,
        "hispanic_checkins_k11": 0,
        "asian_other_unknown_checkins_k11": 0,
        "demographic_suppressed_flag": False,
    }
    return base | overrides


def _hourly_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "election_year": 2016,
        "state_abbr": "FL",
        "county_fips_2022": "12086",
        "county_code": "DAD",
        "county_name": "Miami-Dade",
        "voting_date": "2016-11-04",
        "bucket_hour_local": 10,
        "n_polling_locations": 2,
        "n_5min_buckets": 2,
        "total_checkins": 24,
        "after_7pm_checkins": 0,
        "k_suppressed": False,
        "suppression_kind": "none",
        "demographic_suppressed": False,
        "white_checkins_k11": 12,
        "black_checkins_k11": 12,
        "hispanic_checkins_k11": 0,
        "asian_other_unknown_checkins_k11": 0,
        "sqlite_county_year_total": None,
    }
    return base | overrides


def test_sparse_rows_skips_all_total_rollover_before_has_hidden() -> None:
    rows = [
        _churn_row("active_to_active", 10653),
        _churn_row("active_to_dropped_from_file", None, suppressed=True, val=" ALL "),
        _churn_row("inactive_to_inactive", None, suppressed=True, val="total"),
        _churn_row("new_registrant", 10799, total=119587, cohort="t1_entrants"),
    ]
    with _open_pf(_pq_bytes(rows)) as pf:
        ok, reason, detail = check_grouped_disclosure(pf, require_grouped=True)
    assert (ok, reason, detail) == (True, "", {})

    # Partial rollover naming a real group alongside ALL must still fail closed.
    partial = pa.Table.from_pylist(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "race": "A",
                "ethnicity": "ALL",
                "k_suppressed": True,
                "ballots_sent": None,
            }
        ]
    )
    _, failures = _sparse_rows(partial, before_export=False)
    assert failures == 1


@pytest.mark.parametrize(
    ("rows", "expected_reason"),
    [
        # Exact 10666 - 10661 = 5 silent k<11 leak on a single suppressed overall transition.
        (
            [
                _churn_row("active_to_active", 10661),
                _churn_row("inactive_to_inactive", None, suppressed=True),
            ],
            "county_t0_total_margin_disclosure",
        ),
        # Exact (11, 1) pin across 2 suppressed overall transitions (rem=12, slack=11<=11).
        (
            [
                _churn_row("active_to_active", 10654),
                _churn_row("active_to_dropped_from_file", None, suppressed=True),
                _churn_row("inactive_to_inactive", None, suppressed=True),
            ],
            "county_t0_total_margin_disclosure",
        ),
        # Zero-reveal (rem=0 with suppressed transition and positive published sum).
        (
            [
                _churn_row("active_to_active", 10666),
                _churn_row("inactive_to_inactive", None, suppressed=True),
            ],
            "county_t0_total_margin_disclosure",
        ),
        # Published overall sum exceeds county_t0_total.
        (
            [
                _churn_row("active_to_active", 10670),
                _churn_row("inactive_to_inactive", None, suppressed=True),
            ],
            "county_t0_total_margin_disclosure",
        ),
        # Small residual (0 < rem < 11) even without suppressed rows.
        (
            [_churn_row("active_to_active", 10660)],
            "county_t0_total_margin_disclosure",
        ),
        # Negative and conflicting county_t0_total fail closed (uniform None is shielded below).
        (
            [_churn_row("active_to_active", 100, total=-1)],
            "k11_unverifiable_strata",
        ),
        (
            [
                _churn_row("active_to_active", 1000, total=10666),
                _churn_row("inactive_to_inactive", 9666, total=10667),
            ],
            "k11_unverifiable_strata",
        ),
    ],
)
def test_county_t0_total_cross_transition_margin_guard(
    rows: list[dict[str, object]], expected_reason: str
) -> None:
    with _open_pf(_pq_bytes(rows)) as pf:
        ok, reason, _ = check_grouped_disclosure(pf, require_grouped=True)
    assert not ok
    assert reason == expected_reason


def test_k11_strata_checks_all_bases_not_only_first() -> None:
    # ballots_sent is safe (bases[0]), while ballots_returned (bases[1]) exposes an ALL margin leak.
    margin_leak = [
        {
            "Year": 2024,
            "county_fips_2022": "37001",
            "race": "ALL",
            "k_suppressed": False,
            "ballots_sent": 100,
            "ballots_returned": 100,
        },
        {
            "Year": 2024,
            "county_fips_2022": "37001",
            "race": "WHITE",
            "k_suppressed": False,
            "ballots_sent": 40,
            "ballots_returned": 40,
        },
        {
            "Year": 2024,
            "county_fips_2022": "37001",
            "race": "BLACK",
            "k_suppressed": False,
            "ballots_sent": 40,
            "ballots_returned": 48,
        },
        {
            "Year": 2024,
            "county_fips_2022": "37001",
            "race": "ASIAN",
            "k_suppressed": True,
            "ballots_sent": None,
            "ballots_returned": None,
        },
        {
            "Year": 2024,
            "county_fips_2022": "37001",
            "race": "OTHER",
            "k_suppressed": True,
            "ballots_sent": None,
            "ballots_returned": None,
        },
    ]
    with _open_pf(_pq_bytes(margin_leak)) as pf:
        ok, reason, _ = check_grouped_disclosure(pf, require_grouped=True)
    assert not ok
    assert reason == "exact_pin_margin_slack_disclosure"

    # Leaked zero in bases[1] on a suppressed row disqualifies it as a hidden companion.
    zero_in_second = pa.Table.from_pylist(
        [
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "race": "WHITE",
                "k_suppressed": True,
                "ballots_sent": None,
                "ballots_returned": None,
            },
            {
                "Year": 2024,
                "county_fips_2022": "37001",
                "race": "BLACK",
                "k_suppressed": True,
                "ballots_sent": None,
                "ballots_returned": 0,
            },
        ]
    )
    _, failures = _sparse_rows(zero_in_second, before_export=False)
    assert failures == 1


@pytest.mark.parametrize(
    ("hourly_rows", "expected_ok", "expected_reason"),
    [
        # Single suppressed row with exposed county-year total (even with vis_cy == 0) leaks 15.
        (
            [
                _hourly_row(
                    total_checkins=None,
                    after_7pm_checkins=None,
                    k_suppressed=True,
                    suppression_kind="k11_suppressed",
                    demographic_suppressed=True,
                    white_checkins_k11=None,
                    black_checkins_k11=None,
                    hispanic_checkins_k11=None,
                    asian_other_unknown_checkins_k11=None,
                    sqlite_county_year_total=15,
                )
            ],
            False,
            "wide_k11_hourly_subtraction_leak",
        ),
        # Exact (11, 1) pin across 2 suppressed hours (rem=12, slack=11<=11).
        (
            [
                _hourly_row(bucket_hour_local=10, total_checkins=24, sqlite_county_year_total=36),
                _hourly_row(
                    bucket_hour_local=11,
                    total_checkins=None,
                    after_7pm_checkins=None,
                    k_suppressed=True,
                    suppression_kind="k11_suppressed",
                    demographic_suppressed=True,
                    white_checkins_k11=None,
                    black_checkins_k11=None,
                    hispanic_checkins_k11=None,
                    asian_other_unknown_checkins_k11=None,
                    sqlite_county_year_total=36,
                ),
                _hourly_row(
                    bucket_hour_local=12,
                    total_checkins=None,
                    after_7pm_checkins=None,
                    k_suppressed=True,
                    suppression_kind="k11_suppressed",
                    demographic_suppressed=True,
                    white_checkins_k11=None,
                    black_checkins_k11=None,
                    hispanic_checkins_k11=None,
                    asian_other_unknown_checkins_k11=None,
                    sqlite_county_year_total=36,
                ),
            ],
            False,
            "wide_k11_hourly_subtraction_leak",
        ),
        # Safe residual slack (rem=13 across 2 suppressed hours).
        (
            [
                _hourly_row(bucket_hour_local=10, total_checkins=24, sqlite_county_year_total=37),
                _hourly_row(
                    bucket_hour_local=11,
                    total_checkins=None,
                    after_7pm_checkins=None,
                    k_suppressed=True,
                    suppression_kind="k11_suppressed",
                    demographic_suppressed=True,
                    white_checkins_k11=None,
                    black_checkins_k11=None,
                    hispanic_checkins_k11=None,
                    asian_other_unknown_checkins_k11=None,
                    sqlite_county_year_total=37,
                ),
                _hourly_row(
                    bucket_hour_local=12,
                    total_checkins=None,
                    after_7pm_checkins=None,
                    k_suppressed=True,
                    suppression_kind="k11_suppressed",
                    demographic_suppressed=True,
                    white_checkins_k11=None,
                    black_checkins_k11=None,
                    hispanic_checkins_k11=None,
                    asian_other_unknown_checkins_k11=None,
                    sqlite_county_year_total=37,
                ),
            ],
            True,
            "",
        ),
        # Conflicting sqlite_county_year_total fails closed.
        (
            [
                _hourly_row(bucket_hour_local=10, total_checkins=24, sqlite_county_year_total=48),
                _hourly_row(bucket_hour_local=11, total_checkins=24, sqlite_county_year_total=49),
            ],
            False,
            "wide_k11_unverifiable_county_year_total",
        ),
    ],
)
def test_wide_k11_standalone_sqlite_county_year_total_closure(
    hourly_rows: list[dict[str, object]], expected_ok: bool, expected_reason: str
) -> None:
    with _open_pf(_pq_bytes(hourly_rows)) as pf:
        ok, reason, _ = check_wide_k11_disclosure(pf, require_wide_columns=True)
    assert ok is expected_ok
    assert reason == expected_reason


@pytest.mark.parametrize(
    ("h_tot", "h_aft", "expected_ok", "expected_reason", "expected_detail"),
    [
        (
            24,
            25,
            False,
            "wide_k11_unverifiable_hourly_join",
            "invalid_hourly_after7pm_exceeds_total",
        ),
        (
            20,
            15,
            False,
            "wide_k11_hourly_subtraction_leak",
            "hourly_after7pm_complement_leaks=1",
        ),
        (24, 24, True, "", ""),
        (24, 13, True, "", ""),
    ],
)
def test_load_hourly_state_validates_after7pm_bounds(
    h_tot: int,
    h_aft: int,
    expected_ok: bool,
    expected_reason: str,
    expected_detail: str,
) -> None:
    five_min_aft = h_aft if h_aft <= h_tot and (h_tot == h_aft or h_tot - h_aft >= 11) else 0
    five_min = _pq_bytes(
        [
            _evid_row(
                total_checkins=h_tot,
                after_7pm_checkins=five_min_aft,
                white_checkins_k11=None,
                black_checkins_k11=None,
                hispanic_checkins_k11=None,
                asian_other_unknown_checkins_k11=None,
                demographic_suppressed_flag=True,
            )
        ]
    )
    hourly = _pq_bytes(
        [
            _hourly_row(
                total_checkins=h_tot,
                after_7pm_checkins=h_aft,
                n_5min_buckets=1,
                white_checkins_k11=None,
                black_checkins_k11=None,
                hispanic_checkins_k11=None,
                asian_other_unknown_checkins_k11=None,
                demographic_suppressed=True,
            )
        ]
    )
    with _open_pf(five_min) as pf, _open_pf(hourly) as hpf:
        ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf)
    assert ok is expected_ok
    assert reason == expected_reason
    if expected_detail:
        assert expected_detail in detail


def test_require_fl_evid_hourly_companion_and_publish_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    five_min = _pq_bytes(
        [_evid_row(total_checkins=24, white_checkins_k11=12, black_checkins_k11=12)]
    )
    hourly_leak = tmp_path / "hourly_leak.parquet"
    hourly_safe = tmp_path / "hourly_safe.parquet"
    # Hourly publishes demo splits that match total but leak 5min demo counts via residual.
    hourly_leak.write_bytes(
        _pq_bytes(
            [
                _hourly_row(
                    n_5min_buckets=2,
                    total_checkins=36,
                    white_checkins_k11=18,
                    black_checkins_k11=18,
                )
            ]
        )
    )
    hourly_safe.write_bytes(
        _pq_bytes(
            [
                _hourly_row(
                    n_5min_buckets=1,
                    total_checkins=24,
                    white_checkins_k11=12,
                    black_checkins_k11=12,
                )
            ]
        )
    )
    entry = _table_entry("fl_2012_2016_evid_5min_checkins", five_min)

    monkeypatch.delenv("DAD_SILVER_FL_EVID_HOURLY_PATH", raising=False)
    with pytest.raises(SystemExit, match="requires silver_fl_evid_hourly_checkins"):
        publish_gates.check_mail_disparities(
            [entry], {}, {"r": five_min}.__getitem__, require_fl_evid_hourly_companion=True
        )
    with pytest.raises(SystemExit, match="demo_hour_leaks=2"):
        publish_gates.check_mail_disparities(
            [entry],
            {},
            {"r": five_min}.__getitem__,
            external_companions={"silver_fl_evid_hourly_checkins": hourly_leak},
            require_fl_evid_hourly_companion=True,
        )
    publish_gates.check_mail_disparities(
        [entry],
        {},
        {"r": five_min}.__getitem__,
        external_companions={"silver_fl_evid_hourly_checkins": hourly_safe},
        require_fl_evid_hourly_companion=True,
    )

    # Verify publish.restore() fails closed on Rehearsal without companion and passes with safe one.
    storage = LocalFilesystemStorageAdapter(tmp_path / "local")
    key = "data/objects/fl.parquet"
    storage.put_bytes(key, five_min)
    ptr_bytes = json.dumps({"release_id": "a" * 64}).encode()
    storage.put_bytes(publish.saved_pointer("a" * 64), ptr_bytes)
    storage.put_bytes(publish.POINTER, ptr_bytes)
    prior = {
        "manifest": {
            "logical_tables": [
                {
                    "table_name": "fl-2012-2016-evid-5min-checkins",
                    "members": [{"remote_key": key, "sha256": sha256(five_min).hexdigest()}],
                }
            ]
        },
        "catalog": {
            "datasets": [
                {
                    "alias": "fl-2012-2016-evid-5min-checkins",
                    "definition": {"object": "fl_2012_2016_evid_5min_checkins"},
                }
            ]
        },
    }
    monkeypatch.setattr(publish, "verify_http_consumer_readback", lambda *a, **kw: prior)
    monkeypatch.setattr(publish, "load_tombstones", lambda *a, **kw: ())
    with pytest.raises(SystemExit, match="requires silver_fl_evid_hourly_checkins"):
        publish.restore(storage, "a" * 64, require_fl_evid_hourly_companion=True)
    publish.restore(
        storage,
        "a" * 64,
        external_companions={"silver_fl_evid_hourly_checkins": hourly_safe},
        require_fl_evid_hourly_companion=True,
    )
    assert publish.PublishInputs().external_companions is None


@pytest.mark.parametrize(
    "flag_col",
    [
        "k_suppressed",
        "is_suppressed",
        "is_k11_suppressed",
        "suppression_flag",
        "demographic_suppressed",
        "demographic_suppressed_flag",
    ],
)
def test_schema_driven_discovery_checks_all_suppression_flag_names(flag_col: str) -> None:
    bad_rows = [
        {
            "Year": 2022,
            "State_Abbr": "TX",
            "county_fips_2022": "48349",
            "record_stage": "ballot_rejected",
            "record_count": None,
            "county_stage_total": 12,
            flag_col: True,
        },
        {
            "Year": 2022,
            "State_Abbr": "TX",
            "county_fips_2022": "48349",
            "record_stage": "ballot_rejected",
            "record_count": None,
            "county_stage_total": 12,
            flag_col: True,
        },
    ]
    raw = _pq_bytes(bad_rows)
    entry = _table_entry("custom_mail_rejections", raw, schema_cols=list(bad_rows[0].keys()))
    with pytest.raises(SystemExit, match="exact_pin_margin_slack_disclosure"):
        publish_gates.check_mail_disparities([entry], {}, {"r": raw}.__getitem__)

    # Stripping the flag from Parquet fails closed.
    stripped = _pq_bytes([{"Year": 2022, "county_fips_2022": "48349", "record_count": 50}])
    entry_stripped = _table_entry(
        "custom_mail_rejections", stripped, schema_cols=list(bad_rows[0].keys())
    )
    with pytest.raises(SystemExit, match="k11_unverifiable_strata"):
        publish_gates.check_mail_disparities([entry_stripped], {}, {"r": stripped}.__getitem__)


def test_flagged_suppression_margins_catches_tx_and_cvr_and_passes_summary_marts() -> None:
    # Safe parent total (rem=13 across 2 suppressed rows) passes.
    safe_tx = _pq_bytes(
        [
            {
                "Year": 2022,
                "State_Abbr": "TX",
                "county_fips_2022": "48349",
                "record_stage": "ballot_rejected",
                "record_count": None,
                "county_stage_total": 13,
                "is_k11_suppressed": True,
            },
            {
                "Year": 2022,
                "State_Abbr": "TX",
                "county_fips_2022": "48349",
                "record_stage": "ballot_rejected",
                "record_count": None,
                "county_stage_total": 13,
                "is_k11_suppressed": True,
            },
        ]
    )
    with _open_pf(safe_tx) as pf:
        assert check_flagged_suppression_margins(pf, flag_cols=("is_k11_suppressed",)) == (
            True,
            "",
            {},
        )

    # CVR ballot method exact-pin (909 - 897 = 12 across 2 suppressed rows) fails closed.
    bad_cvr = _pq_bytes(
        [
            {
                "Year": 2025,
                "State_Abbr": "GA",
                "geo_code": "13287",
                "election_type": "general",
                "trust_lane": "official",
                "county_fips_2022": "13287",
                "voting_method_group": "early_in_person",
                "ballots_cast": 401,
                "county_total_ballots": 909,
                "is_suppressed": False,
            },
            {
                "Year": 2025,
                "State_Abbr": "GA",
                "geo_code": "13287",
                "election_type": "general",
                "trust_lane": "official",
                "county_fips_2022": "13287",
                "voting_method_group": "in_person_ed",
                "ballots_cast": 496,
                "county_total_ballots": 909,
                "is_suppressed": False,
            },
            {
                "Year": 2025,
                "State_Abbr": "GA",
                "geo_code": "13287",
                "election_type": "general",
                "trust_lane": "official",
                "county_fips_2022": "13287",
                "voting_method_group": "mail_absentee",
                "ballots_cast": None,
                "county_total_ballots": 909,
                "is_suppressed": True,
            },
            {
                "Year": 2025,
                "State_Abbr": "GA",
                "geo_code": "13287",
                "election_type": "general",
                "trust_lane": "official",
                "county_fips_2022": "13287",
                "voting_method_group": "provisional",
                "ballots_cast": None,
                "county_total_ballots": 909,
                "is_suppressed": True,
            },
        ]
    )
    entry_cvr = _table_entry(
        "cvr_county_ballot_method_summary",
        bad_cvr,
        schema_cols=[
            "Year",
            "State_Abbr",
            "geo_code",
            "election_type",
            "trust_lane",
            "county_fips_2022",
            "voting_method_group",
            "ballots_cast",
            "county_total_ballots",
            "is_suppressed",
        ],
    )
    with pytest.raises(SystemExit, match="exact_pin_margin_slack_disclosure"):
        publish_gates.check_mail_disparities([entry_cvr], {}, {"r": bad_cvr}.__getitem__)

    # Non-grouped forensics/mart summary with is_suppressed masking under/over passes cleanly.
    forensics = _pq_bytes(
        [
            {
                "Year": 2018,
                "State_Abbr": "MI",
                "county_fips_2022": "26003",
                "n_counties_total": 1,
                "all_contests_undervotes": None,
                "all_contests_overvotes": None,
                "all_contests_residual_votes": 8580.0,
                "top_contest_residual_votes": 4.0,
                "is_suppressed": True,
            }
        ]
    )
    entry_f = _table_entry(
        "cvr_county_forensics_summary",
        forensics,
        schema_cols=[
            "Year",
            "State_Abbr",
            "county_fips_2022",
            "n_counties_total",
            "all_contests_undervotes",
            "all_contests_overvotes",
            "all_contests_residual_votes",
            "top_contest_residual_votes",
            "is_suppressed",
        ],
    )
    publish_gates.check_mail_disparities([entry_f], {}, {"r": forensics}.__getitem__)

    # Panel table with unsuppressed small count fails closed.
    bad_panel = _pq_bytes(
        [
            {
                "Year": 2026,
                "State_Abbr": "ME",
                "county_fips_2022": "23001",
                "panel_ballot_records": 5,
                "k_suppressed": False,
            }
        ]
    )
    entry_p = _table_entry(
        "me_absentee_panel_cohorts",
        bad_panel,
        schema_cols=[
            "Year",
            "State_Abbr",
            "county_fips_2022",
            "panel_ballot_records",
            "k_suppressed",
        ],
    )
    with pytest.raises(SystemExit, match="grouped_small_count_below_k11"):
        publish_gates.check_mail_disparities([entry_p], {}, {"r": bad_panel}.__getitem__)


def test_county_t0_total_cohort_shielded_and_missing_overall_controls() -> None:
    # t1_entrants with voter_count > county_t0_total and rem == 5 both pass (not t0_panel).
    t1_ok = [
        _churn_row("active_to_active", 10666),
        _churn_row("new_registrant", 12000, total=10666, cohort="t1_entrants"),
        _churn_row("new_registrant", 10661, total=10666, cohort="t1_entrants", county="37043"),
        _churn_row("active_to_active", 10666, county="37043"),
    ]
    with _open_pf(_pq_bytes(t1_ok)) as pf:
        assert check_grouped_disclosure(pf, require_grouped=True) == (True, "", {})

    # Uniformly-None protected-voter slice passes when voter_churn_rate is null.
    shielded_ok = [{**_churn_row("active_to_active", 100, total=None), "voter_churn_rate": None}]
    with _open_pf(_pq_bytes(shielded_ok)) as pf:
        assert check_grouped_disclosure(pf, require_grouped=True) == (True, "", {})

    # Uniformly-None county_t0_total with published voter_churn_rate fails closed.
    shielded_bad = [{**_churn_row("active_to_active", 100, total=None), "voter_churn_rate": 0.05}]
    with _open_pf(_pq_bytes(shielded_bad)) as pf:
        assert check_grouped_disclosure(pf, require_grouped=True)[:2] == (
            False,
            "k11_unverifiable_strata",
        )

    # Dropped t0_panel transition (n_sup == 0, rem == 15) fails closed.
    dropped = [_churn_row("active_to_active", 10651, total=10666)]
    with _open_pf(_pq_bytes(dropped)) as pf:
        assert check_grouped_disclosure(pf, require_grouped=True)[:2] == (
            False,
            "county_t0_total_margin_disclosure",
        )

    # Unknown cohort_group fails closed.
    bad_cohort = [_churn_row("active_to_active", 10666, cohort="other_cohort")]
    with _open_pf(_pq_bytes(bad_cohort)) as pf:
        assert check_grouped_disclosure(pf, require_grouped=True)[:2] == (
            False,
            "k11_unverifiable_strata",
        )

    # t0_panel missing overall rows (both small total=5 and normal total=100) fails closed.
    missing_ov_small = [_churn_row("active_to_active", 20, dim="party_bucket", val="DEM", total=5)]
    with _open_pf(_pq_bytes(missing_ov_small)) as pf:
        assert check_grouped_disclosure(pf, require_grouped=True)[:2] == (
            False,
            "county_t0_total_margin_disclosure",
        )
    missing_ov_norm = [_churn_row("active_to_active", 20, dim="party_bucket", val="DEM", total=100)]
    with _open_pf(_pq_bytes(missing_ov_norm)) as pf:
        assert check_grouped_disclosure(pf, require_grouped=True)[:2] == (
            False,
            "k11_unverifiable_strata",
        )

    # Mixed None / non-None county_t0_total in one slice fails closed.
    mixed_t0 = [
        _churn_row("active_to_active", 100, total=10666),
        _churn_row("inactive_to_inactive", 10566, total=None),
    ]
    with _open_pf(_pq_bytes(mixed_t0)) as pf:
        assert check_grouped_disclosure(pf, require_grouped=True)[:2] == (
            False,
            "k11_unverifiable_strata",
        )


def test_flagged_margins_general_counts_singletons_and_secondary_columns() -> None:
    # Unsuppressed ballots_rejected=5 and suppressed ballots_rejected=5 both fail closed.
    unsup_rej = _pq_bytes(
        [{"Year": 2024, "county_fips_2022": "37001", "ballots_rejected": 5, "k_suppressed": False}]
    )
    with _open_pf(unsup_rej) as pf:
        assert check_flagged_suppression_margins(pf, flag_cols=("k_suppressed",))[:2] == (
            False,
            "grouped_small_count_below_k11",
        )
    sup_rej = _pq_bytes(
        [{"Year": 2024, "county_fips_2022": "37001", "ballots_rejected": 5, "k_suppressed": True}]
    )
    with _open_pf(sup_rej) as pf:
        assert check_flagged_suppression_margins(pf, flag_cols=("k_suppressed",))[:2] == (
            False,
            "suppressed_non_null_base_count",
        )

    # county_t0_total is NOT skipped when stratification_dim lacks a _GROUPS label column.
    no_label_t0 = _pq_bytes(
        [
            {
                "State_Abbr": "NC",
                "county_fips_2022": "37041",
                "stratification_dim": "overall",
                "voter_count": 10661,
                "county_t0_total": 10666,
                "is_suppressed": False,
            }
        ]
    )
    with _open_pf(no_label_t0) as pf:
        assert check_flagged_suppression_margins(pf, flag_cols=("is_suppressed",))[:2] == (
            False,
            "exact_pin_margin_slack_disclosure",
        )

    # Singleton suppression (n_vis >= 1, n_sup == 1) on multi-row panel fails closed.
    singleton_panel = _pq_bytes(
        [
            {
                "Year": 2026,
                "county_fips_2022": "32031",
                "transit_bucket": "0_3_days",
                "ballot_records": 100,
                "k_suppressed": False,
            },
            {
                "Year": 2026,
                "county_fips_2022": "32031",
                "transit_bucket": "31_plus_days",
                "ballot_records": None,
                "k_suppressed": True,
            },
        ]
    )
    with _open_pf(singleton_panel) as pf:
        assert check_flagged_suppression_margins(pf, flag_cols=("k_suppressed",))[:2] == (
            False,
            "single_group_stratum_disclosure",
        )

    # Secondary subset column (ballots_rejected=27) alongside partitioning ballots_cast=100 passes.
    secondary_ok = _pq_bytes(
        [
            {
                "Year": 2024,
                "election": "general",
                "county_fips_2022": "37001",
                "voting_method_group": "mail",
                "ballots_cast": 60,
                "ballots_rejected": 15,
                "county_total_ballots": 100,
                "is_suppressed": False,
            },
            {
                "Year": 2024,
                "election": "general",
                "county_fips_2022": "37001",
                "voting_method_group": "early",
                "ballots_cast": 40,
                "ballots_rejected": 12,
                "county_total_ballots": 100,
                "is_suppressed": False,
            },
        ]
    )
    with _open_pf(secondary_ok) as pf:
        assert check_flagged_suppression_margins(pf, flag_cols=("is_suppressed",)) == (
            True,
            "",
            {},
        )


def test_suffix_k11_margins_contractless_flags_and_hourly_null_after7pm() -> None:
    # suffix_is_k11 table carrying county_stage_total exact-pin leak fails closed via margins.
    k11_parent = _pq_bytes(
        [
            {
                "Year": 2024,
                "county_fips_2022": "48349",
                "race_group": "WHITE",
                "voter_count": None,
                "county_stage_total": 12,
                "is_k11_suppressed": True,
            },
            {
                "Year": 2024,
                "county_fips_2022": "48349",
                "race_group": "BLACK",
                "voter_count": None,
                "county_stage_total": 12,
                "is_k11_suppressed": True,
            },
        ]
    )
    entry_k11 = _table_entry("custom_stage_k11", k11_parent)
    with pytest.raises(SystemExit, match="exact_pin_margin_slack_disclosure"):
        publish_gates.check_mail_disparities([entry_k11], {}, {"r": k11_parent}.__getitem__)

    # Contractless non-_k11 table with suppression flag column still fails closed.
    contractless = _pq_bytes(
        [
            {
                "Year": 2024,
                "county_fips_2022": "48349",
                "record_count": None,
                "county_stage_total": 12,
                "is_k11_suppressed": True,
            },
            {
                "Year": 2024,
                "county_fips_2022": "48349",
                "record_count": None,
                "county_stage_total": 12,
                "is_k11_suppressed": True,
            },
        ]
    )
    entry_no_ct = {
        "table_name": "contractless-rejections",
        "members": [{"remote_key": "r", "sha256": sha256(contractless).hexdigest()}],
    }
    with pytest.raises(SystemExit, match="exact_pin_margin_slack_disclosure"):
        publish_gates.check_mail_disparities([entry_no_ct], {}, {"r": contractless}.__getitem__)

    # _load_hourly_state rejects null after_7pm_checkins when k_suppressed=False.
    five_min = _pq_bytes([_evid_row(total_checkins=24, after_7pm_checkins=0)])
    hourly_null_aft = _pq_bytes(
        [_hourly_row(total_checkins=24, after_7pm_checkins=None, n_5min_buckets=1)]
    )
    with _open_pf(five_min) as pf, _open_pf(hourly_null_aft) as hpf:
        ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf)
    assert not ok
    assert reason == "wide_k11_unverifiable_hourly_join"
    assert "unsuppressed_hourly_null_after7pm" in detail
