"""Synthetic turnout and presidential vote benchmarks for local Silver-to-Gold tests."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


def write_benchmarks(bench_dir: Path) -> dict[str, Path]:
    bench_dir.mkdir(parents=True, exist_ok=True)
    # Two sub-county rows for Eaton MI (26045) verify 1:1 pre-aggregation prevents fanout.
    m4 = pa.Table.from_pylist(
        [
            {
                "Year": year,
                "State_Abbr": state,
                "county_fips_2022": county,
                "eavs_turnout_tot": votes,
            }
            for year, state, county, votes in [
                (2024, "MI", "26045", 600.0),
                (2024, "MI", "26045", 400.0),
                (2024, "CO", "08013", 1000.0),
                (2024, "TX", "48113", 5000.0),
                (2020, "PA", "42003", 1000.0),
                (2024, "NJ", "34021", 1000.0),
                (2024, "GA", "13121", 1000.0),
                (2024, "GA", "13001", 500.0),
                (2024, "NV", "32003", 1000.0),
                (2024, "OR", "41051", 1000.0),
                (2024, "OH", "39049", 1000.0),
                (2024, "WI", "55025", 70.0),
            ]
        ]
    )
    m1 = pa.Table.from_pylist(
        [
            {
                "Year": 2024,
                "State_Abbr": "AK",
                "eavs_turnout_tot": 300.0,
                "uf_total_ballots_counted": 300.0,
                "medsl_pres_total_votes": 300.0,
            }
        ]
    )
    mp = pa.Table.from_pylist(
        [
            {
                "year": 2024,
                "state_po": "MI",
                "medsl_join_fips": "26045",
                "total_pres_votes": 1000.0,
            },
            {
                "year": 2024,
                "state_po": "OH",
                "medsl_join_fips": "39049",
                "total_pres_votes": 1000.0,
            },
        ]
    )
    p4 = bench_dir / "mart-4-polling-access-voter-exp.parquet"
    p1 = bench_dir / "mart-1-turnout-residual-votes.parquet"
    pm = bench_dir / "medsl-countypres-clean.parquet"
    pq.write_table(m4, p4)
    pq.write_table(m1, p1)
    pq.write_table(mp, pm)
    return {
        "mart-4-polling-access-voter-exp": p4,
        "mart-1-turnout-residual-votes": p1,
        "medsl-countypres-clean": pm,
    }
