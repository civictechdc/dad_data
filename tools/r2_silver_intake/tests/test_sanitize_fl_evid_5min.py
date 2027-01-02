"""Tests and zero-shared-code attacker oracle for sanitize_fl_evid_5min."""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.sanitize_fl_evid_5min import (
    EXPECTED_COLUMNS,
    sanitize_fl_evid_5min,
)

_RACE_COLS = (
    "white_checkins_k11",
    "black_checkins_k11",
    "hispanic_checkins_k11",
    "asian_other_unknown_checkins_k11",
)
_KEYS = ("county_fips_2022", "election_year", "voting_date", "bucket_hour_local")


def _independent_attack(sanitized_path: Path, hourly_path: Path, *, k_min: int = 11) -> list[str]:
    """Zero-shared-code attacker checking cells, single-race, and n_5min_buckets subtraction."""
    errors: list[str] = []
    t5 = pq.read_table(sanitized_path).to_pydict()
    th = pq.read_table(hourly_path).to_pydict()
    n5 = len(t5["total_checkins"])

    by_key: dict[tuple[Any, ...], dict[str, int]] = defaultdict(
        lambda: {"rows": 0, "sum_tot": 0, "hid_tot": 0, "sum_aft": 0, "hid_aft": 0}
    )
    for i in range(n5):
        tot = t5["total_checkins"][i]
        aft = t5["after_7pm_checkins"][i]
        aft_flag = bool(t5["after_7pm_flag"][i])
        demo_sup = bool(t5["demographic_suppressed_flag"][i])
        races = [t5[c][i] for c in _RACE_COLS]

        if tot is not None and 0 < tot < k_min:
            errors.append(f"small_total:{i}")
        if aft is not None and 0 < aft < k_min:
            errors.append(f"small_after7pm:{i}")
        if tot is not None and aft is not None and 0 < (tot - aft) < k_min:
            errors.append(f"small_daytime_complement:{i}")
        if tot is None and (aft is not None or any(r is not None for r in races)):
            errors.append(f"hidden_total_exposed:{i}")
        if demo_sup and any(r is not None for r in races):
            errors.append(f"suppressed_demo_non_null:{i}")
        if not demo_sup:
            if any(r is None for r in races):
                errors.append(f"partial_demo:{i}")
            elif sum(1 for r in races if r >= k_min) < 2:
                errors.append(f"single_race_exposure:{i}")
            elif tot is not None and (sum(races) > tot or 0 < tot - sum(races) < k_min):
                errors.append(f"demo_residual_leak:{i}")

        acc = by_key[tuple(t5[k][i] for k in _KEYS)]
        acc["rows"] += 1
        if tot is not None:
            acc["sum_tot"] += int(tot)
        else:
            acc["hid_tot"] += 1
        if aft is not None:
            acc["sum_aft"] += int(aft)
        elif aft_flag:
            acc["hid_aft"] += 1

    for j in range(len(th["total_checkins"])):
        if th["k_suppressed"][j] or th["total_checkins"][j] is None:
            continue
        key = tuple(th[k][j] for k in _KEYS)
        h_tot = int(th["total_checkins"][j])
        h_aft = int(th["after_7pm_checkins"][j])
        h_bkt = int(th["n_5min_buckets"][j])
        acc = by_key[key]
        n_dropped = max(0, h_bkt - acc["rows"])
        n_hid_tot = acc["hid_tot"] + n_dropped
        rem_tot = h_tot - acc["sum_tot"]
        if rem_tot < 0 or (rem_tot > 0 and (n_hid_tot <= 1 or rem_tot - (n_hid_tot - 1) < k_min)):
            errors.append(f"hourly_tot_subtract:{key}")
        rem_aft = h_aft - acc["sum_aft"]
        n_hid_aft = acc["hid_aft"] + n_dropped
        if rem_aft < 0 or (rem_aft > 0 and (n_hid_aft <= 1 or rem_aft - (n_hid_aft - 1) < k_min)):
            errors.append(f"hourly_aft_subtract:{key}")
    return errors


def _make_row(
    loc: str,
    bkt: str,
    hour: int,
    tot: int | None,
    *,
    after7: bool = False,
    races: tuple[int | None, int | None, int | None, int | None] = (None, None, None, None),
    demo_sup: bool = True,
) -> dict[str, Any]:
    return {
        "county_fips_2022": "12086",
        "state_abbr": "FL",
        "county_code": "DAD",
        "county_name": "Miami-Dade",
        "election_year": 2016,
        "voting_date": "2016-11-04",
        "polling_location": loc,
        "bucket_5min_local": bkt,
        "bucket_hour_local": hour,
        "after_7pm_flag": after7,
        "total_checkins": tot,
        "after_7pm_checkins": (tot if after7 else 0) if tot is not None else None,
        "white_checkins_k11": races[0],
        "black_checkins_k11": races[1],
        "hispanic_checkins_k11": races[2],
        "asian_other_unknown_checkins_k11": races[3],
        "demographic_suppressed_flag": demo_sup,
    }


def _write_hourly(path: Path, rows: list[dict[str, Any]]) -> None:
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        grouped[tuple(r[k] for k in _KEYS)].append(r)
    h_rows = []
    for key, items in grouped.items():
        tot = sum(int(x["total_checkins"]) for x in items)
        aft = sum(int(x["after_7pm_checkins"]) for x in items)
        sup = tot < 11
        h_rows.append(
            {
                "election_year": key[1],
                "state_abbr": "FL",
                "county_fips_2022": key[0],
                "county_code": "DAD",
                "county_name": "Miami-Dade",
                "voting_date": key[2],
                "bucket_hour_local": key[3],
                "n_polling_locations": len({x["polling_location"] for x in items}),
                "n_5min_buckets": None if sup else len(items),
                "total_checkins": None if sup else tot,
                "after_7pm_checkins": None if sup else aft,
                "k_suppressed": sup,
                "suppression_kind": "k11_suppressed" if sup else "none",
                "demographic_suppressed": True,
                "white_checkins_k11": None,
                "black_checkins_k11": None,
                "hispanic_checkins_k11": None,
                "asian_other_unknown_checkins_k11": None,
                "sqlite_county_year_total": 1000,
            }
        )
    pq.write_table(pa.Table.from_pylist(h_rows), path)


def test_sanitize_nullable_mode_closes_cells_single_race_and_hours(tmp_path: Path) -> None:
    rows = [
        # Hour 10: 1 small bucket (3) + 12 + 25 (single race -> demo suppressed) + 24 (2 races >=11)
        _make_row("A", "10:00", 10, 3),
        _make_row("B", "10:00", 10, 12),
        _make_row("C", "10:00", 10, 25, races=(25, 0, 0, 0), demo_sup=False),
        _make_row("D", "10:00", 10, 24, races=(13, 0, 11, 0), demo_sup=False),
        # Mixed hour 19: after_7pm small (4) + after_7pm (15) + daytime (12) + daytime (20)
        _make_row("A", "19:00", 19, 4, after7=True),
        _make_row("B", "19:00", 19, 15, after7=True),
        _make_row("C", "19:00", 19, 12, after7=False),
        _make_row("D", "19:00", 19, 20, after7=False),
    ]
    raw_p = tmp_path / "in.parquet"
    hourly_p = tmp_path / "hourly.parquet"
    out_p = tmp_path / "out.parquet"
    pq.write_table(pa.Table.from_pylist(rows), raw_p)
    _write_hourly(hourly_p, rows)

    receipt = sanitize_fl_evid_5min(raw_p, out_p, hourly_parquet=hourly_p)
    assert receipt["gate_passed"] is True
    assert receipt["mode"] == "null_suppressed"
    assert receipt["input_rows"] == receipt["output_rows"] == len(rows)
    assert receipt["rows_dropped"] == 0
    assert receipt["primary_total_suppressed"] == 2
    assert receipt["complementary_total_suppressed"] == 2
    assert receipt["input_single_race_rows"] == 1
    assert receipt["output_demo_unsuppressed_rows"] == 1
    assert tuple(pq.read_schema(out_p).names) == EXPECTED_COLUMNS
    assert _independent_attack(out_p, hourly_p) == []


def test_sanitize_drop_mode_and_attacker_negative_control(tmp_path: Path) -> None:
    rows = [
        _make_row("A", "10:00", 10, 4),
        _make_row("B", "10:00", 10, 12),
        _make_row("C", "10:00", 10, 30),
    ]
    raw_p, hourly_p = tmp_path / "in.parquet", tmp_path / "hourly.parquet"
    drop_p, leak_p = tmp_path / "drop.parquet", tmp_path / "leak.parquet"
    pq.write_table(pa.Table.from_pylist(rows), raw_p)
    _write_hourly(hourly_p, rows)

    # Planted negative control: dropping only row A leaks 4 via n_5min_buckets & total subtraction.
    pq.write_table(pa.Table.from_pylist(rows[1:]), leak_p)
    assert any("hourly_tot_subtract" in e for e in _independent_attack(leak_p, hourly_p))

    receipt = sanitize_fl_evid_5min(
        raw_p, drop_p, hourly_parquet=hourly_p, drop_suppressed_rows=True
    )
    assert receipt["mode"] == "drop_suppressed"
    assert receipt["output_rows"] == 1
    assert receipt["rows_dropped"] == 2
    assert not pq.read_schema(drop_p).field("total_checkins").nullable
    assert _independent_attack(drop_p, hourly_p) == []


def test_sanitize_rejects_bad_schema_and_prenulled_input(tmp_path: Path) -> None:
    bad_p, out_p = tmp_path / "bad.parquet", tmp_path / "out.parquet"
    pq.write_table(
        pa.Table.from_pylist([{"county_fips_2022": "12086", "total_checkins": 12}]), bad_p
    )
    with pytest.raises(ValueError, match="unexpected schema order"):
        sanitize_fl_evid_5min(bad_p, out_p)

    rows = [_make_row("A", "10:00", 10, 20), _make_row("B", "10:00", 10, 15)]
    hourly_p, nulled_p = tmp_path / "hourly.parquet", tmp_path / "nulled.parquet"
    _write_hourly(hourly_p, rows)
    rows[0]["total_checkins"] = None
    rows[0]["after_7pm_checkins"] = None
    pq.write_table(pa.Table.from_pylist(rows), nulled_p)
    with pytest.raises(ValueError, match="already has null total_checkins"):
        sanitize_fl_evid_5min(nulled_p, out_p, hourly_parquet=hourly_p)


def test_sanitize_upstream_pigeonhole_fails_closed_by_default(tmp_path: Path) -> None:
    # Hourly total=12 across 4 buckets has max_possible=12-3=9 < 11 even with all rows hidden.
    rows = [_make_row(loc, "10:00", 10, 3) for loc in ("A", "B", "C", "D")]
    raw_p, hourly_p, out_p = tmp_path / "in.parquet", tmp_path / "h.parquet", tmp_path / "o.parquet"
    pq.write_table(pa.Table.from_pylist(rows), raw_p)
    _write_hourly(hourly_p, rows)

    with pytest.raises(ValueError, match="wide_k11_hourly_subtraction_leak"):
        sanitize_fl_evid_5min(raw_p, out_p, hourly_parquet=hourly_p)
    assert not out_p.exists()

    receipt = sanitize_fl_evid_5min(
        raw_p, out_p, hourly_parquet=hourly_p, allow_upstream_pigeonhole=True
    )
    assert receipt["row_gate_passed"] is True
    assert receipt["hourly_gate_passed"] is False
    assert receipt["gate_passed"] is False
    assert receipt["partial_hourly_leaks"] == 0
    assert receipt["upstream_hourly_pigeonhole_total_hours"] == 1
    assert receipt["upstream_hourly_pigeonhole_5min_rows_suppressed"] == 4


def test_cli_help_and_receipt_has_no_home_leaks(tmp_path: Path) -> None:
    help_res = subprocess.run(
        [sys.executable, "-m", "r2_silver_intake.cli.sanitize_fl_evid_5min", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--drop-suppressed-rows" in help_res.stdout

    rows = [
        _make_row("A", "10:00", 10, 5),
        _make_row("B", "10:00", 10, 14),
        _make_row("C", "10:00", 10, 22),
    ]
    raw_p, hourly_p = tmp_path / "in.parquet", tmp_path / "hourly.parquet"
    out_p, rec_p = tmp_path / "out.parquet", tmp_path / "receipt.json"
    pq.write_table(pa.Table.from_pylist(rows), raw_p)
    _write_hourly(hourly_p, rows)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "r2_silver_intake.cli.sanitize_fl_evid_5min",
            "--input",
            str(raw_p),
            "--hourly",
            str(hourly_p),
            "--output",
            str(out_p),
            "--receipt",
            str(rec_p),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    text = rec_p.read_text(encoding="utf-8")
    assert "/Users/" not in text
    assert "~/" not in text
    doc = json.loads(text)
    assert doc["gate_passed"] is True
    assert _independent_attack(out_p, hourly_p) == []
