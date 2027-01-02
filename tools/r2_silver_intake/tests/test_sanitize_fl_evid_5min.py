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
    """Zero-shared-code attacker checking cells, single-race, suppressed hours, and cy totals."""
    errors: list[str] = []
    t5 = pq.read_table(sanitized_path).to_pydict()
    th = pq.read_table(hourly_path).to_pydict()
    n5 = len(t5["total_checkins"])

    by_key: dict[tuple[Any, ...], dict[str, Any]] = defaultdict(
        lambda: {
            "rows": 0,
            "pub_rows": 0,
            "sum_tot": 0,
            "hid_tot": 0,
            "sum_aft": 0,
            "hid_aft": 0,
            "demo_pub": [0, 0, 0, 0],
            "demo_hid": [0, 0, 0, 0],
            "demo_n_pub": 0,
        }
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
            acc["pub_rows"] += 1
            acc["sum_tot"] += int(tot)
        else:
            acc["hid_tot"] += 1
        if aft is not None:
            acc["sum_aft"] += int(aft)
        elif aft_flag:
            acc["hid_aft"] += 1
        if any(r is not None for r in races):
            acc["demo_n_pub"] += 1
        for di, rv in enumerate(races):
            if rv is not None:
                acc["demo_pub"][di] += int(rv)
            else:
                acc["demo_hid"][di] += 1

    pub_hr_by_cy: dict[tuple[Any, Any], int] = defaultdict(int)
    sup_keys_by_cy: dict[tuple[Any, Any], list[tuple[Any, ...]]] = defaultdict(list)
    cy_totals: dict[tuple[Any, Any], int] = {}
    for j in range(len(th["total_checkins"])):
        key = tuple(th[k][j] for k in _KEYS)
        cy = (key[0], key[1])
        if th["sqlite_county_year_total"][j] is not None:
            cy_totals[cy] = int(th["sqlite_county_year_total"][j])
        if th["k_suppressed"][j] or th["total_checkins"][j] is None:
            sup_keys_by_cy[cy].append(key)
            if by_key[key]["pub_rows"] > 0:
                errors.append(f"suppressed_hour_unmasked:{key}")
            continue
        h_tot = int(th["total_checkins"][j])
        h_aft = int(th["after_7pm_checkins"][j])
        h_bkt = th["n_5min_buckets"][j]
        pub_hr_by_cy[cy] += h_tot
        acc = by_key[key]
        rem_tot = h_tot - acc["sum_tot"]
        rem_aft = h_aft - acc["sum_aft"]
        if h_bkt is None and acc["hid_tot"] == 0:
            if rem_tot < 0 or (0 < rem_tot < k_min):
                errors.append(f"hourly_tot_subtract:{key}")
        else:
            n_hid_tot = acc["hid_tot"] + (
                max(0, int(h_bkt) - acc["rows"]) if h_bkt is not None else 0
            )
            if rem_tot < 0 or (
                rem_tot > 0 and (n_hid_tot <= 1 or rem_tot - (n_hid_tot - 1) <= k_min)
            ):
                errors.append(f"hourly_tot_subtract:{key}")
        if h_bkt is None and acc["hid_aft"] == 0:
            if rem_aft < 0 or (0 < rem_aft < k_min):
                errors.append(f"hourly_aft_subtract:{key}")
        else:
            n_hid_aft = acc["hid_aft"] + (
                max(0, int(h_bkt) - acc["rows"]) if h_bkt is not None else 0
            )
            if rem_aft < 0 or (
                rem_aft > 0 and (n_hid_aft <= 1 or rem_aft - (n_hid_aft - 1) <= k_min)
            ):
                errors.append(f"hourly_aft_subtract:{key}")
        if th["demographic_suppressed"][j]:
            if acc["demo_n_pub"] > 0:
                errors.append(f"suppressed_demo_hour_unmasked:{key}")
        else:
            n_drop = max(0, int(h_bkt) - acc["rows"]) if h_bkt is not None else 0
            for di, rc in enumerate(_RACE_COLS):
                h_dv = th[rc][j]
                if h_dv is None:
                    continue
                rem_d = int(h_dv) - acc["demo_pub"][di]
                if h_bkt is None and acc["demo_hid"][di] == 0:
                    if rem_d < 0 or (0 < rem_d < k_min):
                        errors.append(f"hourly_demo_subtract:{key}:{rc}")
                else:
                    n_hid_d = acc["demo_hid"][di] + n_drop
                    if rem_d < 0 or (
                        rem_d > 0 and (n_hid_d <= 1 or rem_d - (n_hid_d - 1) <= k_min)
                    ):
                        errors.append(f"hourly_demo_subtract:{key}:{rc}")

    for cy, h_cy in cy_totals.items():
        sup_keys = sup_keys_by_cy[cy]
        unmasked = [k for k in sup_keys if by_key[k]["pub_rows"] > 0]
        vis = pub_hr_by_cy[cy] + sum(by_key[k]["sum_tot"] for k in unmasked)
        n_rem = len(sup_keys) - len(unmasked)
        rem = h_cy - vis
        if rem < 0 or (
            rem > 0
            and (
                rem < k_min
                or n_rem == 0
                or (n_rem == 1 and vis > 0)
                or (n_rem >= 2 and rem - (n_rem - 1) <= k_min)
            )
        ):
            errors.append(f"county_year_leak:{cy}")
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


def _write_hourly(
    path: Path,
    rows: list[dict[str, Any]],
    *,
    extra_sup_hours: set[int] = frozenset(),
    demo_pub_hours: dict[int, tuple[int, int, int, int]] | None = None,
) -> None:
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        grouped[tuple(r[k] for k in _KEYS)].append(r)
    cy_tot = sum(int(r["total_checkins"]) for r in rows)
    h_rows = []
    for key, items in grouped.items():
        tot = sum(int(x["total_checkins"]) for x in items)
        aft = sum(int(x["after_7pm_checkins"]) for x in items)
        sup = tot < 11 or key[3] in extra_sup_hours
        d_vals = None if (sup or not demo_pub_hours) else demo_pub_hours.get(key[3])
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
                "demographic_suppressed": d_vals is None,
                "white_checkins_k11": d_vals[0] if d_vals is not None else None,
                "black_checkins_k11": d_vals[1] if d_vals is not None else None,
                "hispanic_checkins_k11": d_vals[2] if d_vals is not None else None,
                "asian_other_unknown_checkins_k11": d_vals[3] if d_vals is not None else None,
                "sqlite_county_year_total": cy_tot if extra_sup_hours else None,
            }
        )
    pq.write_table(pa.Table.from_pylist(h_rows), path)


def test_sanitize_defaults_to_drop_mode_and_hides_suppressed_hours(tmp_path: Path) -> None:
    rows = [
        # Hour 10: 1 small (3) + 12 + 25 (single race) + 24 (2 races >=11)
        _make_row("A", "10:00", 10, 3),
        _make_row("B", "10:00", 10, 12),
        _make_row("C", "10:00", 10, 25, races=(25, 0, 0, 0), demo_sup=False),
        _make_row("D", "10:00", 10, 24, races=(13, 0, 11, 0), demo_sup=False),
        # Mixed hour 19: after_7pm small (4) + after_7pm (15) + daytime (12) + daytime (20)
        _make_row("A", "19:00", 19, 4, after7=True),
        _make_row("B", "19:00", 19, 15, after7=True),
        _make_row("C", "19:00", 19, 12, after7=False),
        _make_row("D", "19:00", 19, 20, after7=False),
        # Manatee-style complementary-suppressed hour pair: hr 8 (25) + hr 17 (10), cy=35
        _make_row("A", "08:00", 8, 25),
        _make_row("A", "17:00", 17, 10),
    ]
    raw_p = tmp_path / "in.parquet"
    hourly_p = tmp_path / "hourly.parquet"
    out_p = tmp_path / "out.parquet"
    pq.write_table(pa.Table.from_pylist(rows), raw_p)
    _write_hourly(hourly_p, rows, extra_sup_hours={8, 17})

    # Planted negative control: publishing hr 8 (25) unmasks suppressed hr 8 and leaks hr 17=10.
    unmasked_p = tmp_path / "unmasked.parquet"
    pq.write_table(
        pa.Table.from_pylist([r for r in rows if r["bucket_hour_local"] == 8]), unmasked_p
    )
    errs = _independent_attack(unmasked_p, hourly_p)
    assert any("suppressed_hour_unmasked" in e for e in errs)
    assert any("county_year_leak" in e for e in errs)

    receipt = sanitize_fl_evid_5min(raw_p, out_p, hourly_parquet=hourly_p)
    assert receipt["gate_passed"] is True
    assert receipt["mode"] == "drop_suppressed"
    assert receipt["suppressed_hour_rows_hidden"] == 2
    assert receipt["suppressed_hour_unmasking_leaks"] == 0
    assert receipt["county_year_leaks"] == 0
    assert receipt["output_rows"] == 4
    assert receipt["rows_dropped"] == 6
    assert receipt["output_demo_unsuppressed_rows"] == 0
    assert receipt["suppressed_demo_hour_unmasking_leaks"] == 0
    assert not pq.read_schema(out_p).field("total_checkins").nullable
    assert tuple(pq.read_schema(out_p).names) == EXPECTED_COLUMNS
    assert _independent_attack(out_p, hourly_p) == []


def test_sanitize_null_mode_opt_in_and_attacker_negative_control(tmp_path: Path) -> None:
    rows = [
        _make_row("A", "10:00", 10, 4),
        _make_row("B", "10:00", 10, 12),
        _make_row("C", "10:00", 10, 30),
    ]
    raw_p, hourly_p = tmp_path / "in.parquet", tmp_path / "hourly.parquet"
    null_p, leak_p = tmp_path / "null.parquet", tmp_path / "leak.parquet"
    pq.write_table(pa.Table.from_pylist(rows), raw_p)
    _write_hourly(hourly_p, rows)

    pq.write_table(pa.Table.from_pylist(rows[1:]), leak_p)
    assert any("hourly_tot_subtract" in e for e in _independent_attack(leak_p, hourly_p))

    receipt = sanitize_fl_evid_5min(
        raw_p, null_p, hourly_parquet=hourly_p, drop_suppressed_rows=False
    )
    assert receipt["mode"] == "null_suppressed"
    assert receipt["output_rows"] == 3
    assert receipt["rows_dropped"] == 0
    assert _independent_attack(null_p, hourly_p) == []


def test_sanitize_rejects_bad_schema_duplicate_hourly_and_small_hourly(tmp_path: Path) -> None:
    bad_p, out_p = tmp_path / "bad.parquet", tmp_path / "out.parquet"
    pq.write_table(
        pa.Table.from_pylist([{"county_fips_2022": "12086", "total_checkins": 12}]), bad_p
    )
    with pytest.raises(ValueError, match="unexpected schema order"):
        sanitize_fl_evid_5min(bad_p, out_p)

    rows = [_make_row("A", "10:00", 10, 20), _make_row("B", "10:00", 10, 15)]
    hourly_p, nulled_p = tmp_path / "hourly.parquet", tmp_path / "nulled.parquet"
    _write_hourly(hourly_p, rows)
    rows_nulled = [dict(rows[0], total_checkins=None, after_7pm_checkins=None), rows[1]]
    pq.write_table(pa.Table.from_pylist(rows_nulled), nulled_p)
    with pytest.raises(ValueError, match="already has null total_checkins"):
        sanitize_fl_evid_5min(nulled_p, out_p, hourly_parquet=hourly_p)

    # Duplicate hourly key rejected even with allow_upstream_pigeonhole=True.
    raw_p = tmp_path / "raw.parquet"
    pq.write_table(pa.Table.from_pylist(rows), raw_p)
    ht = pq.read_table(hourly_p)
    dup_p = tmp_path / "dup_h.parquet"
    pq.write_table(pa.concat_tables([ht, ht]), dup_p)
    with pytest.raises(ValueError, match="duplicate hourly"):
        sanitize_fl_evid_5min(raw_p, out_p, hourly_parquet=dup_p, allow_upstream_pigeonhole=True)

    # Unsuppressed hourly total < k_min rejected even with allow_upstream_pigeonhole=True.
    small_h = tmp_path / "small_h.parquet"
    small_rows = ht.to_pydict()
    small_rows["total_checkins"][0] = 9
    pq.write_table(pa.Table.from_pydict(small_rows), small_h)
    with pytest.raises(ValueError, match="below k_min"):
        sanitize_fl_evid_5min(raw_p, out_p, hourly_parquet=small_h, allow_upstream_pigeonhole=True)


def test_sanitize_upstream_pigeonhole_fails_closed_by_default(tmp_path: Path) -> None:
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
    assert receipt["mode"] == "drop_suppressed"
    assert receipt["output_rows"] == 0
    assert receipt["rows_dropped"] == 4
    assert receipt["row_gate_passed"] is True
    assert receipt["hourly_gate_passed"] is False
    assert receipt["gate_passed"] is False
    assert receipt["partial_hourly_leaks"] == 0
    assert receipt["suppressed_hour_unmasking_leaks"] == 0
    assert receipt["county_year_leaks"] == 0
    assert receipt["upstream_hourly_pigeonhole_total_hours"] == 1
    assert receipt["upstream_hourly_pigeonhole_5min_rows_suppressed"] == 4


def test_cli_help_and_receipt_has_no_home_leaks(tmp_path: Path) -> None:
    help_res = subprocess.run(
        [sys.executable, "-m", "r2_silver_intake.cli.sanitize_fl_evid_5min", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--null-suppressed-rows" in help_res.stdout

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
    assert doc["mode"] == "drop_suppressed"
    assert _independent_attack(out_p, hourly_p) == []


def test_sanitize_closes_exact_pin_and_hourly_demographic_residuals(tmp_path: Path) -> None:
    # Exact-pin boundary on total_checkins: 1 + 11 = 12 across 2 hidden -> must suppress C (12)!
    rows_pin = [
        _make_row("A", "10:00", 10, 1),
        _make_row("B", "10:00", 10, 11),
        _make_row("C", "10:00", 10, 12),
        _make_row("D", "10:00", 10, 30),
    ]
    raw_pin, hr_pin, out_pin = tmp_path / "pin.pq", tmp_path / "hr_pin.pq", tmp_path / "o_pin.pq"
    pq.write_table(pa.Table.from_pylist(rows_pin), raw_pin)
    _write_hourly(hr_pin, rows_pin)
    rec_pin = sanitize_fl_evid_5min(raw_pin, out_pin, hourly_parquet=hr_pin)
    assert rec_pin["gate_passed"] is True
    assert rec_pin["output_rows"] == 1
    assert _independent_attack(out_pin, hr_pin) == []

    # Hourly demographic closure: hour 10 publishes white=40, black=40.
    # A (15,12) + B (13,15) + C (12,13, demo_sup=True) leaves white rem=12, n_hid=1 -> must close!
    rows_demo = [
        _make_row("A", "10:00", 10, 27, races=(15, 12, 0, 0), demo_sup=False),
        _make_row("B", "10:00", 10, 28, races=(13, 15, 0, 0), demo_sup=False),
        _make_row("C", "10:00", 10, 25, races=(12, 13, 0, 0), demo_sup=True),
    ]
    raw_d, hr_d, out_d = tmp_path / "d.pq", tmp_path / "hr_d.pq", tmp_path / "o_d.pq"
    pq.write_table(pa.Table.from_pylist(rows_demo), raw_d)
    _write_hourly(hr_d, rows_demo, demo_pub_hours={10: (40, 40, 0, 0)})
    # Planted negative control: publishing A and B while C is nulled leaks C's white=12.
    leaked_d = tmp_path / "leaked_d.pq"
    pq.write_table(
        pa.Table.from_pylist(
            [rows_demo[0], rows_demo[1], _make_row("C", "10:00", 10, 25, demo_sup=True)]
        ),
        leaked_d,
    )
    assert any("hourly_demo_subtract" in e for e in _independent_attack(leaked_d, hr_d))

    rec_d = sanitize_fl_evid_5min(raw_d, out_d, hourly_parquet=hr_d)
    assert rec_d["gate_passed"] is True
    assert rec_d["output_rows"] == 3
    assert rec_d["output_demo_unsuppressed_rows"] == 1
    assert rec_d["partial_demo_hourly_leaks"] == 0
    assert _independent_attack(out_d, hr_d) == []

    # Suppressed hourly demographic unmasked by raw 5-min -> sanitizer suppresses demo only.
    hr_sup_d = tmp_path / "hr_sup_d.pq"
    _write_hourly(hr_sup_d, rows_demo)
    assert any("suppressed_demo_hour_unmasked" in e for e in _independent_attack(raw_d, hr_sup_d))
    out_sup_d = tmp_path / "o_sup_d.pq"
    rec_sd = sanitize_fl_evid_5min(raw_d, out_sup_d, hourly_parquet=hr_sup_d)
    assert rec_sd["gate_passed"] is True
    assert rec_sd["output_rows"] == 3
    assert rec_sd["output_demo_unsuppressed_rows"] == 0
    assert rec_sd["suppressed_demo_hour_unmasking_leaks"] == 0
    assert _independent_attack(out_sup_d, hr_sup_d) == []


def test_sanitize_closes_demo_group_under_drop_mode_when_n_5min_buckets_null(
    tmp_path: Path,
) -> None:
    """MAJOR #2: dropped hidden rows must NOT inflate n_hid_d when n_5min_buckets is NULL."""
    from r2_silver_intake.k11_wide_gate import check_wide_k11_disclosure

    rows = [
        _make_row("A", "10:00", 10, 30, races=(15, 15, 0, 0), demo_sup=False),
        _make_row("B", "10:00", 10, 20, races=(20, 0, 0, 0), demo_sup=True),
        _make_row("C", "10:00", 10, 8),
        _make_row("D", "10:00", 10, 7),
    ]
    hourly_rows = [
        {
            "election_year": 2016,
            "state_abbr": "FL",
            "county_fips_2022": "12086",
            "county_code": "DAD",
            "county_name": "Miami-Dade",
            "voting_date": "2016-11-04",
            "bucket_hour_local": 10,
            "n_polling_locations": 4,
            "n_5min_buckets": None,
            "total_checkins": 65,
            "after_7pm_checkins": 0,
            "k_suppressed": False,
            "suppression_kind": "none",
            "demographic_suppressed": False,
            "white_checkins_k11": 35,
            "black_checkins_k11": 30,
            "hispanic_checkins_k11": 0,
            "asian_other_unknown_checkins_k11": 0,
            "sqlite_county_year_total": None,
        }
    ]
    raw_p, hr_p, out_p = tmp_path / "r.pq", tmp_path / "h.pq", tmp_path / "o.pq"
    pq.write_table(pa.Table.from_pylist(rows), raw_p)
    pq.write_table(pa.Table.from_pylist(hourly_rows), hr_p)

    receipt = sanitize_fl_evid_5min(raw_p, out_p, hourly_parquet=hr_p, drop_suppressed_rows=True)
    assert receipt["gate_passed"] is True
    assert receipt["output_rows"] == 2
    assert receipt["output_demo_unsuppressed_rows"] == 0
    assert receipt["partial_demo_hourly_leaks"] == 0
    with pq.ParquetFile(out_p) as pf, pq.ParquetFile(hr_p) as hpf:
        assert check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True) == (
            True,
            "",
            "",
        )
    assert _independent_attack(out_p, hr_p) == []
