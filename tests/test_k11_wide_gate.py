"""Planted negative controls and schema-driven publish gate tests for wide k>=11 tables."""

from __future__ import annotations

from hashlib import sha256
import io
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import publish_gates
from tools.r2_silver_intake.r2_silver_intake.k11_wide_gate import (
    check_wide_k11_disclosure,
    has_wide_k11_columns,
)


def _parquet_bytes(rows: list[dict[str, Any]], *, row_group_size: int | None = None) -> bytes:
    table = pa.Table.from_pylist(rows)
    buf = io.BytesIO()
    pq.write_table(table, buf, row_group_size=row_group_size)
    return buf.getvalue()


def _open_pf(raw: bytes) -> pq.ParquetFile:
    return pq.ParquetFile(pa.BufferReader(raw))


def _evid_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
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
        "white_checkins_k11": None,
        "black_checkins_k11": None,
        "hispanic_checkins_k11": None,
        "asian_other_unknown_checkins_k11": None,
        "demographic_suppressed_flag": True,
    }
    return base | overrides


def _hourly_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "election_year": 2016,
        "state_abbr": "FL",
        "county_fips_2022": "12086",
        "county_code": "DAD",
        "county_name": "Miami-Dade",
        "voting_date": "2016-11-04",
        "bucket_hour_local": 10,
        "n_polling_locations": 3,
        "n_5min_buckets": 3,
        "total_checkins": 36,
        "after_7pm_checkins": 0,
        "k_suppressed": False,
        "suppression_kind": "none",
        "demographic_suppressed": True,
        "white_checkins_k11": None,
        "black_checkins_k11": None,
        "hispanic_checkins_k11": None,
        "asian_other_unknown_checkins_k11": None,
        "sqlite_county_year_total": None,
    }
    return base | overrides


def _table_entry(
    obj: str,
    raw: bytes,
    *,
    table_name: str | None = None,
    schema_cols: list[str] | None = None,
) -> tuple[dict[str, Any], str, bytes]:
    rk = f"data/{obj}.parquet"
    entry: dict[str, Any] = {
        "contract_object": obj,
        "table_name": table_name or obj.replace("_", "-"),
        "members": [{"remote_key": rk, "sha256": sha256(raw).hexdigest()}],
    }
    if schema_cols is not None:
        entry["contract"] = {"schema": [{"properties": [{"name": col} for col in schema_cols]}]}
    return entry, rk, raw


def _run_gate(entries: list[tuple[dict[str, Any], str, bytes]]) -> None:
    tables = [e[0] for e in entries]
    blobs = {e[1]: e[2] for e in entries}
    publish_gates.check_mail_disparities(tables, {}, blobs.__getitem__)


def test_has_wide_k11_columns_ignores_flag_names() -> None:
    assert has_wide_k11_columns(["total_checkins", "white_checkins_k11"])
    assert not has_wide_k11_columns(["is_k11_suppressed", "denominator_n"])
    assert not has_wide_k11_columns(["county_fips_2022", "total_checkins"])


@pytest.mark.parametrize(
    ("overrides", "expected_reason"),
    [
        ({"total_checkins": 7}, "wide_k11_small_count_below_k11"),
        (
            {
                "after_7pm_flag": True,
                "bucket_hour_local": 19,
                "total_checkins": 20,
                "after_7pm_checkins": 5,
            },
            "wide_k11_small_count_below_k11",
        ),
        (
            {"total_checkins": 20, "after_7pm_checkins": 15},
            "wide_k11_small_after7pm_complement",
        ),
        (
            {"total_checkins": 20, "after_7pm_checkins": 25},
            "wide_k11_after7pm_inconsistent",
        ),
        (
            {
                "total_checkins": 14,
                "white_checkins_k11": 14,
                "black_checkins_k11": 0,
                "hispanic_checkins_k11": 0,
                "asian_other_unknown_checkins_k11": 0,
                "demographic_suppressed_flag": False,
            },
            "wide_k11_single_group_disclosure",
        ),
        (
            {"white_checkins_k11": 12, "demographic_suppressed_flag": True},
            "wide_k11_suppressed_non_null_demographic",
        ),
        (
            {
                "total_checkins": 30,
                "white_checkins_k11": 15,
                "black_checkins_k11": None,
                "hispanic_checkins_k11": 15,
                "asian_other_unknown_checkins_k11": 0,
                "demographic_suppressed_flag": False,
            },
            "wide_k11_incomplete_demographic_split",
        ),
        (
            {
                "total_checkins": 32,
                "white_checkins_k11": 11,
                "black_checkins_k11": 11,
                "hispanic_checkins_k11": 0,
                "asian_other_unknown_checkins_k11": 0,
                "demographic_suppressed_flag": False,
            },
            "wide_k11_small_demo_residual",
        ),
        (
            {
                "total_checkins": 25,
                "white_checkins_k11": 15,
                "black_checkins_k11": 5,
                "hispanic_checkins_k11": 5,
                "asian_other_unknown_checkins_k11": 0,
                "demographic_suppressed_flag": False,
            },
            "wide_k11_small_count_below_k11",
        ),
        (
            {
                "total_checkins": 25,
                "white_checkins_k11": 15,
                "black_checkins_k11": 12,
                "hispanic_checkins_k11": 0,
                "asian_other_unknown_checkins_k11": 0,
                "demographic_suppressed_flag": False,
            },
            "wide_k11_demo_exceeds_total",
        ),
        (
            {"total_checkins": None, "after_7pm_flag": True, "after_7pm_checkins": 14},
            "wide_k11_hidden_total_leak",
        ),
        (
            {
                "total_checkins": None,
                "after_7pm_checkins": None,
                "white_checkins_k11": 12,
                "black_checkins_k11": 12,
                "hispanic_checkins_k11": 0,
                "asian_other_unknown_checkins_k11": 0,
                "demographic_suppressed_flag": False,
            },
            "wide_k11_hidden_total_leak",
        ),
        (
            {"k_suppressed": False, "total_checkins": None, "after_7pm_checkins": None},
            "wide_k11_unsuppressed_null_total",
        ),
        ({"total_checkins": -1}, "wide_k11_invalid_count"),
        ({"demographic_suppressed_flag": None}, "wide_k11_invalid_flag_type"),
    ],
)
def test_wide_k11_gate_rejects_planted_row_leaks(
    overrides: dict[str, Any], expected_reason: str
) -> None:
    raw = _parquet_bytes([_evid_row(**overrides)])
    with _open_pf(raw) as pf:
        ok, reason, _ = check_wide_k11_disclosure(pf, require_wide_columns=True)
    assert not ok
    assert reason == expected_reason


def test_wide_k11_gate_rejects_null_flag_value_in_bool_column() -> None:
    raw = _parquet_bytes([_evid_row(), _evid_row(demographic_suppressed_flag=None)])
    with _open_pf(raw) as pf:
        ok, reason, _ = check_wide_k11_disclosure(pf, require_wide_columns=True)
    assert not ok
    assert reason == "wide_k11_invalid_flag_value"


def test_wide_k11_gate_scans_all_row_groups_and_accepts_safe_multi_race() -> None:
    safe_rows = [
        _evid_row(
            total_checkins=24,
            white_checkins_k11=13,
            black_checkins_k11=0,
            hispanic_checkins_k11=11,
            asian_other_unknown_checkins_k11=0,
            demographic_suppressed_flag=False,
        ),
        _evid_row(polling_location="Site B", total_checkins=None, after_7pm_checkins=None),
    ]
    with _open_pf(_parquet_bytes(safe_rows, row_group_size=1)) as pf:
        assert pf.num_row_groups == 2
        assert check_wide_k11_disclosure(pf, require_wide_columns=True) == (True, "", "")

    leaked_rg2 = [safe_rows[0], _evid_row(polling_location="Site B", total_checkins=3)]
    with _open_pf(_parquet_bytes(leaked_rg2, row_group_size=1)) as pf:
        assert pf.num_row_groups == 2
        ok, reason, _ = check_wide_k11_disclosure(pf, require_wide_columns=True)
    assert not ok
    assert reason == "wide_k11_small_count_below_k11"


@pytest.mark.parametrize(
    ("five_min_rows", "hourly_rows", "expect_ok"),
    [
        # n_hidden=1 with residual=15 leaks the single hidden bucket.
        (
            [
                _evid_row(polling_location="A", total_checkins=20),
                _evid_row(polling_location="B", total_checkins=None, after_7pm_checkins=None),
            ],
            [_hourly_row(n_5min_buckets=2, total_checkins=35)],
            False,
        ),
        # residual=5 < 11 across 2 hidden buckets fails.
        (
            [
                _evid_row(polling_location="A", total_checkins=20),
                _evid_row(polling_location="B", total_checkins=None, after_7pm_checkins=None),
                _evid_row(polling_location="C", total_checkins=None, after_7pm_checkins=None),
            ],
            [_hourly_row(n_5min_buckets=3, total_checkins=25)],
            False,
        ),
        # residual=11 with n_hidden=2 gives residual - (n_hidden - 1) = 10 < 11 -> fails.
        (
            [
                _evid_row(polling_location="A", total_checkins=20),
                _evid_row(polling_location="B", total_checkins=None, after_7pm_checkins=None),
                _evid_row(polling_location="C", total_checkins=None, after_7pm_checkins=None),
            ],
            [_hourly_row(n_5min_buckets=3, total_checkins=31)],
            False,
        ),
        # residual=12 with n_hidden=2 gives residual - (n_hidden - 1) = 11 <= 11 (exact-pin) -> fails.
        (
            [
                _evid_row(polling_location="A", total_checkins=20),
                _evid_row(polling_location="B", total_checkins=None, after_7pm_checkins=None),
                _evid_row(polling_location="C", total_checkins=None, after_7pm_checkins=None),
            ],
            [_hourly_row(n_5min_buckets=3, total_checkins=32)],
            False,
        ),
        # residual=13 with n_hidden=2 gives residual - (n_hidden - 1) = 12 > 11 -> passes.
        (
            [
                _evid_row(polling_location="A", total_checkins=20),
                _evid_row(polling_location="B", total_checkins=None, after_7pm_checkins=None),
                _evid_row(polling_location="C", total_checkins=None, after_7pm_checkins=None),
            ],
            [_hourly_row(n_5min_buckets=3, total_checkins=33)],
            True,
        ),
        # Row-dropping attack: hourly n_5min_buckets=3 vs 2 rows present leaks 15.
        (
            [
                _evid_row(polling_location="A", total_checkins=20),
                _evid_row(polling_location="B", total_checkins=15),
            ],
            [_hourly_row(n_5min_buckets=3, total_checkins=50)],
            False,
        ),
        # Mixed hour after_7pm leak: 2 total hidden rows, only 1 after_7pm hidden row.
        (
            [
                _evid_row(
                    polling_location="A",
                    after_7pm_flag=False,
                    total_checkins=None,
                    after_7pm_checkins=None,
                ),
                _evid_row(
                    polling_location="B",
                    after_7pm_flag=True,
                    total_checkins=None,
                    after_7pm_checkins=None,
                ),
                _evid_row(
                    polling_location="C",
                    after_7pm_flag=True,
                    total_checkins=20,
                    after_7pm_checkins=20,
                ),
            ],
            [_hourly_row(n_5min_buckets=3, total_checkins=40, after_7pm_checkins=35)],
            False,
        ),
        # Upstream k_suppressed=True hourly row is skipped cleanly.
        (
            [_evid_row(polling_location="A", total_checkins=None, after_7pm_checkins=None)],
            [
                _hourly_row(
                    n_5min_buckets=None,
                    total_checkins=None,
                    after_7pm_checkins=None,
                    k_suppressed=True,
                    suppression_kind="k11_suppressed",
                )
            ],
            True,
        ),
    ],
)
def test_wide_k11_gate_hourly_cross_table_closure(
    five_min_rows: list[dict[str, Any]],
    hourly_rows: list[dict[str, Any]],
    expect_ok: bool,
) -> None:
    with (
        _open_pf(_parquet_bytes(five_min_rows)) as pf,
        _open_pf(_parquet_bytes(hourly_rows)) as hpf,
    ):
        ok, reason, _ = check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True)
    assert ok is expect_ok
    if not expect_ok:
        assert reason == "wide_k11_hourly_subtraction_leak"


def test_wide_k11_gate_resolves_alternative_total_column_names() -> None:
    raw = _parquet_bytes(
        [
            {
                "county_fips_2022": "12086",
                "total_voters": 32,
                "white_voters_k11": 11,
                "black_voters_k11": 11,
                "hispanic_voters_k11": 0,
                "demographic_suppressed_flag": False,
            }
        ]
    )
    with _open_pf(raw) as pf:
        ok, reason, _ = check_wide_k11_disclosure(pf, require_wide_columns=True)
    assert not ok
    assert reason == "wide_k11_small_demo_residual"


def test_wide_k11_gate_blocks_suppressed_hour_unmasking_and_county_year_leak() -> None:
    # Manatee-style exploit: two k_suppressed=True hours, county-year total=35,
    # 5-min publishes 25 in hr 8 and hides 10 in hr 17 -> unmasks hr 8 and leaks hr 17=10.
    five_min = [
        _evid_row(bucket_hour_local=8, bucket_5min_local="08:00", total_checkins=25),
        _evid_row(
            bucket_hour_local=17,
            bucket_5min_local="17:00",
            total_checkins=None,
            after_7pm_checkins=None,
        ),
    ]
    hourly = [
        _hourly_row(
            bucket_hour_local=8,
            n_5min_buckets=None,
            total_checkins=None,
            after_7pm_checkins=None,
            k_suppressed=True,
            suppression_kind="k11_suppressed",
            sqlite_county_year_total=35,
        ),
        _hourly_row(
            bucket_hour_local=17,
            n_5min_buckets=None,
            total_checkins=None,
            after_7pm_checkins=None,
            k_suppressed=True,
            suppression_kind="k11_suppressed",
            sqlite_county_year_total=35,
        ),
    ]
    with _open_pf(_parquet_bytes(five_min)) as pf, _open_pf(_parquet_bytes(hourly)) as hpf:
        ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True)
    assert not ok
    assert reason == "wide_k11_hourly_subtraction_leak"
    assert "suppressed_hour_unmasking=1" in detail
    assert "county_year_leaks=1" in detail

    # Dropping both suppressed hours passes cleanly.
    empty_5m = [_evid_row(bucket_hour_local=10, total_checkins=24)]
    hourly_ok = [
        *(dict(r, sqlite_county_year_total=59) for r in hourly),
        _hourly_row(
            bucket_hour_local=10, n_5min_buckets=1, total_checkins=24, sqlite_county_year_total=59
        ),
    ]
    with _open_pf(_parquet_bytes(empty_5m)) as pf, _open_pf(_parquet_bytes(hourly_ok)) as hpf:
        assert check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True) == (
            True,
            "",
            "",
        )


@pytest.mark.parametrize(
    ("five_min_rows", "hourly_tot", "hourly_aft", "expect_ok"),
    [
        # Dropped all 5-min rows when n_5min_buckets is null and h_tot >= 11 -> safe.
        (
            [_evid_row(bucket_hour_local=11, total_checkins=20)],
            30,
            0,
            True,
        ),
        # Partial published 5-min leaves rem=5 < 11 -> fails.
        ([_evid_row(total_checkins=25)], 30, 0, False),
        # Exact match rem=0 -> safe.
        ([_evid_row(total_checkins=30)], 30, 0, True),
        # Overshoot rem=-5 -> fails.
        ([_evid_row(total_checkins=35)], 30, 0, False),
        # Partial after_7pm leaves rem_aft=5 < 11 -> fails.
        (
            [_evid_row(after_7pm_flag=True, total_checkins=25, after_7pm_checkins=25)],
            40,
            30,
            False,
        ),
    ],
)
def test_wide_k11_gate_no_bucket_drop_mode_residuals(
    five_min_rows: list[dict[str, Any]],
    hourly_tot: int,
    hourly_aft: int,
    expect_ok: bool,
) -> None:
    hourly = [
        _hourly_row(
            bucket_hour_local=10,
            n_5min_buckets=None,
            total_checkins=hourly_tot,
            after_7pm_checkins=hourly_aft,
        )
    ]
    if five_min_rows[0]["bucket_hour_local"] == 11:
        hourly.append(
            _hourly_row(
                bucket_hour_local=11, n_5min_buckets=1, total_checkins=20, after_7pm_checkins=0
            )
        )
    with _open_pf(_parquet_bytes(five_min_rows)) as pf, _open_pf(_parquet_bytes(hourly)) as hpf:
        ok, reason, _ = check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True)
    assert ok is expect_ok
    if not expect_ok:
        assert reason == "wide_k11_hourly_subtraction_leak"


def test_wide_k11_gate_rejects_unverifiable_hourly_join() -> None:
    raw5 = _parquet_bytes([_evid_row()])
    bad_hourly = _parquet_bytes([{"county_fips_2022": "12086", "total_checkins": 24}])
    with _open_pf(raw5) as pf, _open_pf(bad_hourly) as hpf:
        ok, reason, _ = check_wide_k11_disclosure(pf, hourly_pf=hpf)
    assert not ok
    assert reason == "wide_k11_unverifiable_hourly_join"

    dup_hourly = _parquet_bytes([_hourly_row(total_checkins=24), _hourly_row(total_checkins=24)])
    with _open_pf(raw5) as pf, _open_pf(dup_hourly) as hpf:
        ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf)
    assert not ok
    assert reason == "wide_k11_unverifiable_hourly_join"
    assert "duplicate_hourly_key" in detail

    small_hourly = _parquet_bytes([_hourly_row(total_checkins=9)])
    with _open_pf(raw5) as pf, _open_pf(small_hourly) as hpf:
        ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf)
    assert not ok
    assert reason == "wide_k11_unverifiable_hourly_join"
    assert "unsuppressed_hourly_small_total" in detail


def test_publish_gates_schema_driven_auto_detects_unlisted_wide_k11_table() -> None:
    assert "mystery_site_checkins" not in {n for n, _ in publish_gates.K11_GATED_TABLES}
    assert "mystery_site_checkins" not in publish_gates.WIDE_K11_GATED_TABLES
    bad = _parquet_bytes(
        [
            _evid_row(
                total_checkins=14,
                white_checkins_k11=14,
                black_checkins_k11=0,
                hispanic_checkins_k11=0,
                asian_other_unknown_checkins_k11=0,
                demographic_suppressed_flag=False,
            )
        ]
    )
    cols = list(_evid_row().keys())
    with pytest.raises(SystemExit, match="wide_k11_single_group_disclosure"):
        _run_gate([_table_entry("mystery_site_checkins", bad, schema_cols=cols)])

    # Schema-stripping bypass (contract declares *_k11, parquet drops them) fails closed.
    stripped = _parquet_bytes([{"county_fips_2022": "12086", "total_checkins": 20}])
    with pytest.raises(SystemExit, match="wide_k11_missing_columns"):
        _run_gate([_table_entry("mystery_site_checkins", stripped, schema_cols=cols)])

    # Non-wide flag column `is_k11_suppressed` must not trigger wide gating.
    flag_only = _parquet_bytes(
        [{"county_fips_2022": "12086", "voters": 5, "is_k11_suppressed": False}]
    )
    _run_gate(
        [
            _table_entry(
                "summary_with_flag",
                flag_only,
                schema_cols=["county_fips_2022", "voters", "is_k11_suppressed"],
            )
        ]
    )


def test_publish_gates_blocks_fl_evid_and_pairs_hourly_regardless_of_order() -> None:
    # Live-like leak rejected via explicit WIDE_K11_GATED_TABLES (both publish and rollback).
    leaked = _parquet_bytes([_evid_row(total_checkins=4)])
    with pytest.raises(SystemExit, match="wide_k11_small_count_below_k11"):
        _run_gate([_table_entry("fl_2012_2016_evid_5min_checkins", leaked)])
    rollback_entry = {
        "table_name": "fl-2012-2016-evid-5min-checkins",
        "members": [{"remote_key": "r", "sha256": sha256(leaked).hexdigest()}],
    }
    with pytest.raises(SystemExit, match="wide_k11_small_count_below_k11"):
        publish_gates.check_mail_disparities([rollback_entry], {}, {"r": leaked}.__getitem__)

    # Row-safe 5min table still fails when paired with hourly revealing single hidden bucket.
    row_safe = _parquet_bytes(
        [
            _evid_row(polling_location="A", total_checkins=20),
            _evid_row(polling_location="B", total_checkins=None, after_7pm_checkins=None),
        ]
    )
    hourly = _parquet_bytes([_hourly_row(n_5min_buckets=2, total_checkins=35)])
    with pytest.raises(SystemExit, match="wide_k11_hourly_subtraction_leak"):
        _run_gate(
            [
                _table_entry("fl_2012_2016_evid_5min_checkins", row_safe),
                _table_entry("silver_fl_evid_hourly_checkins", hourly),
            ]
        )

    # Safe sanitized 5min + hourly passes in either table order.
    closed = _parquet_bytes(
        [
            _evid_row(polling_location="A", total_checkins=20),
            _evid_row(polling_location="B", total_checkins=None, after_7pm_checkins=None),
            _evid_row(polling_location="C", total_checkins=None, after_7pm_checkins=None),
        ]
    )
    hourly_ok = _parquet_bytes([_hourly_row(n_5min_buckets=3, total_checkins=35)])
    _run_gate(
        [
            _table_entry("fl_2012_2016_evid_5min_checkins", closed),
            _table_entry("silver_fl_evid_hourly_checkins", hourly_ok),
        ]
    )
    _run_gate(
        [
            _table_entry("silver_fl_evid_hourly_checkins", hourly_ok),
            _table_entry("fl_2012_2016_evid_5min_checkins", closed),
        ]
    )


def test_publish_gates_auto_detects_unlisted_grouped_k11_suffix() -> None:
    single = _parquet_bytes(
        [
            {
                "geo_id": "37001",
                "Year": 2024,
                "race_group": "white_nh",
                "is_k11_suppressed": True,
            }
        ]
    )
    with pytest.raises(SystemExit, match="single_group_stratum_disclosure"):
        _run_gate([_table_entry("future_grouped_counts_k11", single)])


def test_wide_k11_gate_hourly_demographic_closure_and_unmasking() -> None:
    base_5m = [
        _evid_row(
            polling_location="A",
            total_checkins=24,
            white_checkins_k11=13,
            black_checkins_k11=0,
            hispanic_checkins_k11=11,
            asian_other_unknown_checkins_k11=0,
            demographic_suppressed_flag=False,
        ),
        _evid_row(polling_location="B", total_checkins=None, after_7pm_checkins=None),
        _evid_row(polling_location="C", total_checkins=None, after_7pm_checkins=None),
    ]
    # Exact-pin demographic residual: white 25 - 13 = 12 across 2 hidden -> 12 - 1 == 11 -> FAIL.
    hr_exact_pin = [
        _hourly_row(
            n_5min_buckets=3,
            total_checkins=50,
            after_7pm_checkins=0,
            demographic_suppressed=False,
            white_checkins_k11=25,
            black_checkins_k11=0,
            hispanic_checkins_k11=25,
            asian_other_unknown_checkins_k11=0,
        )
    ]
    with _open_pf(_parquet_bytes(base_5m)) as pf, _open_pf(_parquet_bytes(hr_exact_pin)) as hpf:
        ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True)
    assert not ok
    assert reason == "wide_k11_hourly_subtraction_leak"
    assert "demo_hour_leaks=1" in detail

    # Suppressed hourly demographic unmasked by non-null 5-min demographic counts -> FAIL.
    hr_sup_demo = [
        _hourly_row(
            n_5min_buckets=3,
            total_checkins=50,
            after_7pm_checkins=0,
            demographic_suppressed=True,
            white_checkins_k11=None,
            black_checkins_k11=None,
            hispanic_checkins_k11=None,
            asian_other_unknown_checkins_k11=None,
        )
    ]
    with _open_pf(_parquet_bytes(base_5m)) as pf, _open_pf(_parquet_bytes(hr_sup_demo)) as hpf:
        ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True)
    assert not ok
    assert reason == "wide_k11_hourly_subtraction_leak"
    assert "suppressed_demo_hour_unmasking=1" in detail

    # Safe residual slack (>= 12 after subtracting n_hid - 1) passes cleanly.
    hr_safe = [
        _hourly_row(
            n_5min_buckets=3,
            total_checkins=50,
            after_7pm_checkins=0,
            demographic_suppressed=False,
            white_checkins_k11=26,
            black_checkins_k11=0,
            hispanic_checkins_k11=24,
            asian_other_unknown_checkins_k11=0,
        )
    ]
    with _open_pf(_parquet_bytes(base_5m)) as pf, _open_pf(_parquet_bytes(hr_safe)) as hpf:
        assert check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True) == (
            True,
            "",
            "",
        )

    # Small unsuppressed hourly demographic count fails unverifiable hourly join.
    hr_small_demo = [
        _hourly_row(
            n_5min_buckets=3,
            total_checkins=50,
            after_7pm_checkins=0,
            demographic_suppressed=False,
            white_checkins_k11=26,
            black_checkins_k11=5,
            hispanic_checkins_k11=19,
            asian_other_unknown_checkins_k11=0,
        )
    ]
    with _open_pf(_parquet_bytes(base_5m)) as pf, _open_pf(_parquet_bytes(hr_small_demo)) as hpf:
        ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True)
    assert not ok
    assert reason == "wide_k11_unverifiable_hourly_join"
    assert "unsuppressed_hourly_small_demographic" in detail


def test_sentinel_voter_churn_exact_pin_rejected_and_safe_slack_passes() -> None:
    def _churn_rows(ov_total: int) -> list[dict[str, Any]]:
        common = {
            "county_fips_2022": "37003",
            "State_Abbr": "NC",
            "snapshot_t0_date": "2024-11-05",
            "snapshot_t1_date": "2026-12-14",
            "eric_status": "never_eric",
            "cohort_group": "t0_panel",
            "status_transition": "inactive_to_inactive",
        }
        return [
            common
            | {
                "stratification_dim": "overall",
                "stratum_value": "ALL",
                "voter_count": ov_total,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "18-19",
                "voter_count": ov_total - 12 if ov_total == 683 else ov_total - 13,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "20-24",
                "voter_count": None,
                "is_suppressed": True,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "25-29",
                "voter_count": None,
                "is_suppressed": True,
            },
        ]

    # Exact-pin: rem=12 across n_sup=2 -> 12 - (2 - 1) == 11 -> REJECTED.
    bad = _parquet_bytes(_churn_rows(683))
    with pytest.raises(SystemExit, match="exact_pin_margin_slack_disclosure"):
        _run_gate([_table_entry("sentinel_voter_churn_k11", bad)])

    # Safe slack: rem=13 across n_sup=2 -> 13 - (2 - 1) == 12 > 11 -> PASSES.
    good = _parquet_bytes(_churn_rows(684))
    _run_gate([_table_entry("sentinel_voter_churn_k11", good)])


def test_grouped_k11_blocker1_major3_and_suppressed_hourly_non_null() -> None:
    common = {
        "county_fips_2022": "37003",
        "State_Abbr": "NC",
        "snapshot_t0_date": "2024-11-05",
        "snapshot_t1_date": "2026-12-14",
        "eric_status": "never_eric",
        "cohort_group": "t0_panel",
        "status_transition": "inactive_to_inactive",
    }

    # 1a. Unknown numeric count column (n_voters) with stratification_dim -> REJECTED.
    unk_dim = _parquet_bytes(
        [
            common
            | {
                "stratification_dim": "overall",
                "stratum_value": "ALL",
                "n_voters": 50,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "18-19",
                "n_voters": 38,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "20-24",
                "n_voters": None,
                "is_suppressed": True,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "25-29",
                "n_voters": None,
                "is_suppressed": True,
            },
        ]
    )
    with pytest.raises(SystemExit, match="k11_unrecognized_grouped_schema"):
        _run_gate([_table_entry("sentinel_voter_churn_k11", unk_dim)])

    # 1b. Unknown numeric count column (n_voters) without stratification_dim -> REJECTED.
    unk_plain = _parquet_bytes(
        [
            {
                "county_fips_2022": "37003",
                "Year": 2024,
                "race_group": "white",
                "n_voters": 38,
                "is_suppressed": False,
            },
            {
                "county_fips_2022": "37003",
                "Year": 2024,
                "race_group": "black",
                "n_voters": None,
                "is_suppressed": True,
            },
            {
                "county_fips_2022": "37003",
                "Year": 2024,
                "race_group": "hispanic",
                "n_voters": None,
                "is_suppressed": True,
            },
        ]
    )
    with pytest.raises(SystemExit, match="k11_unrecognized_grouped_schema"):
        _run_gate([_table_entry("unknown_counts_k11", unk_plain)])

    # 1c. Unsuppressed small base count (voter_count=5) -> REJECTED.
    small_unsup = _parquet_bytes(
        [
            common
            | {
                "stratification_dim": "overall",
                "stratum_value": "ALL",
                "voter_count": 50,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "self_reported_race",
                "stratum_value": "WHITE",
                "voter_count": 45,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "self_reported_race",
                "stratum_value": "BLACK",
                "voter_count": 5,
                "is_suppressed": False,
            },
        ]
    )
    with pytest.raises(SystemExit, match="grouped_small_count_below_k11"):
        _run_gate([_table_entry("sentinel_voter_churn_k11", small_unsup)])

    # 1d. Suppressed row leaking non-null voter_count=5 -> REJECTED.
    sup_leak = _parquet_bytes(
        [
            common
            | {
                "stratification_dim": "overall",
                "stratum_value": "ALL",
                "voter_count": 50,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "self_reported_race",
                "stratum_value": "BLACK",
                "voter_count": 5,
                "is_suppressed": True,
            },
            common
            | {
                "stratification_dim": "self_reported_race",
                "stratum_value": "HISPANIC",
                "voter_count": None,
                "is_suppressed": True,
            },
        ]
    )
    with pytest.raises(SystemExit, match="suppressed_non_null_base_count"):
        _run_gate([_table_entry("sentinel_voter_churn_k11", sup_leak)])

    # 1e. Unsuppressed overall row with voter_count=None -> REJECTED.
    null_overall = _parquet_bytes(
        [
            common
            | {
                "stratification_dim": "overall",
                "stratum_value": "ALL",
                "voter_count": None,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "self_reported_race",
                "stratum_value": "BLACK",
                "voter_count": None,
                "is_suppressed": True,
            },
            common
            | {
                "stratification_dim": "self_reported_race",
                "stratum_value": "HISPANIC",
                "voter_count": None,
                "is_suppressed": True,
            },
        ]
    )
    with pytest.raises(SystemExit, match="k11_unverifiable_strata"):
        _run_gate([_table_entry("sentinel_voter_churn_k11", null_overall)])

    # 3a. Non-stratification_dim ALL label exact-pin (50 - 38 = 12, n_sup=2) -> REJECTED.
    all_label_pin = _parquet_bytes(
        [
            {
                "county_fips_2022": "37003",
                "Year": 2024,
                "race": "ALL",
                "voter_count": 50,
                "is_suppressed": False,
            },
            {
                "county_fips_2022": "37003",
                "Year": 2024,
                "race": "white",
                "voter_count": 38,
                "is_suppressed": False,
            },
            {
                "county_fips_2022": "37003",
                "Year": 2024,
                "race": "black",
                "voter_count": None,
                "is_suppressed": True,
            },
            {
                "county_fips_2022": "37003",
                "Year": 2024,
                "race": "hispanic",
                "voter_count": None,
                "is_suppressed": True,
            },
        ]
    )
    with pytest.raises(SystemExit, match="exact_pin_margin_slack_disclosure"):
        _run_gate([_table_entry("race_summary_k11", all_label_pin)])

    # 3b. Sole ALL_SUPPRESSED whole-stratum rollover under stratification_dim -> PASSES.
    sole_rollover = _parquet_bytes(
        [
            common
            | {
                "stratification_dim": "overall",
                "stratum_value": "ALL",
                "voter_count": 50,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "ALL_SUPPRESSED",
                "voter_count": None,
                "is_suppressed": True,
            },
        ]
    )
    _run_gate([_table_entry("sentinel_voter_churn_k11", sole_rollover)])

    # 3c. Partial rollover (ALL_SUPPRESSED + visible real sibling) -> REJECTED.
    partial_rollover = _parquet_bytes(
        [
            common
            | {
                "stratification_dim": "overall",
                "stratum_value": "ALL",
                "voter_count": 50,
                "is_suppressed": False,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "ALL_SUPPRESSED",
                "voter_count": None,
                "is_suppressed": True,
            },
            common
            | {
                "stratification_dim": "age_band_5yr",
                "stratum_value": "18-19",
                "voter_count": 30,
                "is_suppressed": False,
            },
        ]
    )
    with pytest.raises(SystemExit, match="exact_pin_margin_slack_disclosure"):
        _run_gate([_table_entry("sentinel_voter_churn_k11", partial_rollover)])

    # 5. Suppressed hourly row leaking non-null count/bucket -> REJECTED.
    raw5 = _parquet_bytes([_evid_row(total_checkins=None, after_7pm_checkins=None)])
    for leak_field in (
        {"total_checkins": 24},
        {"after_7pm_checkins": 12},
        {"n_5min_buckets": 2},
    ):
        bad_hr = _parquet_bytes(
            [
                _hourly_row(
                    n_5min_buckets=None,
                    total_checkins=None,
                    after_7pm_checkins=None,
                    k_suppressed=True,
                    suppression_kind="k11_suppressed",
                )
                | leak_field
            ]
        )
        with _open_pf(raw5) as pf, _open_pf(bad_hr) as hpf:
            ok, reason, detail = check_wide_k11_disclosure(pf, hourly_pf=hpf)
        assert not ok
        assert reason == "wide_k11_unverifiable_hourly_join"
        assert "suppressed_hourly_non_null_count" in detail
