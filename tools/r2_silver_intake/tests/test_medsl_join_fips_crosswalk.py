"""Regression tests for T10-M3 MEDSL reporting-unit classification in CVR benchmarks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli.silver_gold_rollup_benchmarks import _load_benchmark_tables
from r2_silver_intake.cli.silver_gold_rollup_cvr import _build_cvr_rollups
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA as CVR_SCHEMA


def _write_mixed_benchmarks(bench_dir: Path) -> dict[str, Path]:
    bench_dir.mkdir(parents=True, exist_ok=True)
    m4 = pa.Table.from_pylist(
        [
            {
                "Year": 2024,
                "State_Abbr": "MI",
                "county_fips_2022": "26045",
                "eavs_turnout_tot": 1000.0,
            }
        ]
    )
    m1 = pa.Table.from_pylist(
        [
            {
                "Year": 2024,
                "State_Abbr": "AK",
                "eavs_turnout_tot": None,
                "uf_total_ballots_counted": None,
                "medsl_pres_total_votes": None,
            }
        ]
    )
    mp = pa.Table.from_pylist(
        [
            {
                "year": 2024,
                "state_po": st,
                "medsl_join_fips": fips,
                "total_pres_votes": votes,
            }
            for st, fips, votes in [
                ("CT", "09001", 452303),
                ("CT", "09003", 429325),
                ("WI", "55000", 3422918),
                ("VT", "50000", 369422),
                ("AK", "02000", 338177),
                ("MO", "29380", 124288),
                ("MO", "29095", 193729),
                ("SD", "46113", 3062),
            ]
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


def _cvr_row(key: str, jurisdiction: str, votes: int, sha_char: str) -> dict[str, Any]:
    return {
        "vendor_format": "ess_cvr_csv",
        "source_r2_key": key,
        "source_sha256": sha_char * 64,
        "source_trust": "official_or_primary",
        "reconciled_vs_official": True,
        "jurisdiction_name": jurisdiction,
        "election_label": "2024 General Election",
        "precinct_name": "P001",
        "ballot_type": "Election Day",
        "contest_name": "President",
        "selection_name": "Candidate A",
        "party": "DEM",
        "is_overvote": False,
        "is_undervote": False,
        "is_writein": False,
        "votes": votes,
    }


def test_medsl_special_units_never_pollute_county_fips_and_conserve_votes(tmp_path: Path) -> None:
    bench = _write_mixed_benchmarks(tmp_path / "benchmarks")
    with duckdb.connect(":memory:") as con:
        metrics = _load_benchmark_tables(con, bench)
        county_fips = {
            r[0] for r in con.execute("SELECT county_fips_2022 FROM _bench_medsl_county").fetchall()
        }
        assert county_fips == {"29095", "46102"}
        state_bench = {
            (r[0], r[1]): r[2]
            for r in con.execute(
                "SELECT Year, State_Abbr, medsl_state_pres_votes FROM _bench_medsl_state"
            ).fetchall()
        }
        assert state_bench == {
            (2024, "AK"): 338177.0,
            (2024, "VT"): 369422.0,
            (2024, "WI"): 3422918.0,
        }
        ct_rows = con.execute(
            "SELECT medsl_join_fips, reporting_unit_kind, county_fips_2022, geo_code_key "
            "FROM _bench_medsl_unit WHERE State_Abbr = 'CT' ORDER BY medsl_join_fips"
        ).fetchall()
        assert ct_rows == [
            ("09001", "ct_legacy_county", None, None),
            ("09003", "ct_legacy_county", None, None),
        ]
        assert metrics["medsl_county_dups"] == 0
        assert metrics["medsl_state_dups"] == 0
        assert metrics["medsl_special_dups"] == 0
        assert metrics["medsl_county_rows"] == 2
        assert metrics["medsl_state_rows"] == 3
        assert metrics["medsl_special_rows"] == 1
        assert metrics["medsl_ct_legacy_rows"] == 2
        assert metrics["medsl_unmapped_rows"] == 2
        assert metrics["medsl_total_votes"] == (
            metrics["medsl_county_votes"]
            + metrics["medsl_state_votes"]
            + metrics["medsl_special_votes"]
            + metrics["medsl_ct_legacy_votes"]
        )
        assert metrics["medsl_state_votes"] == 3422918 + 369422 + 338177
        assert metrics["medsl_special_votes"] == 124288
        assert metrics["medsl_ct_legacy_votes"] == 452303 + 429325

        # End-to-end join: KCEB (LOCAL:MO:KCEB) and Jackson County (29095) stay cleanly separated,
        # and AK statewide falls back to _bench_medsl_state when mart-1 is NULL.
        cvr_path = tmp_path / "cvr.parquet"
        pq.write_table(
            pa.Table.from_pylist(
                [
                    _cvr_row(
                        "raw/fetched-tier-bc/tier4_serp_mo/kceb_2024g_cvr.csv",
                        "Kansas City Election Board, MO",
                        124288,
                        "1",
                    ),
                    _cvr_row(
                        "raw/fetched-tier-bc/tier4_serp_mo/jackson_2024g_cvr.csv",
                        "Jackson County, MO",
                        193729,
                        "2",
                    ),
                    _cvr_row(
                        "raw/fetched-tier-bc/tier4_serp_ak/ak_statewide_2024g_cvr.csv",
                        "Alaska",
                        338177,
                        "3",
                    ),
                ],
                schema=CVR_SCHEMA,
            ),
            cvr_path,
        )
        forensics, _, cvr_metrics = _build_cvr_rollups(
            con,
            [("silver/v1/cvr_canonical/cvr.parquet", cvr_path)],
            max_election_year=2026,
        )
        by_geo = {r["geo_code"]: r for r in forensics.to_pylist()}
        assert by_geo["LOCAL:MO:KCEB"]["county_fips_2022"] is None
        assert by_geo["LOCAL:MO:KCEB"]["official_benchmark_votes"] == 124288.0
        assert by_geo["29095"]["official_benchmark_votes"] == 193729.0
        assert cvr_metrics["benchmark_pre_join_rows"] == cvr_metrics["benchmark_post_join_rows"]
