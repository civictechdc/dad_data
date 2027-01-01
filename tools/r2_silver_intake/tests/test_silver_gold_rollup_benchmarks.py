"""Connecticut MEDSL fallbacks through the local DuckDB benchmark and CVR joins."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from silver_gold_benchmarks import write_benchmarks
from test_medsl_join_fips_crosswalk import _cvr_row

from r2_silver_intake.cli.silver_gold_rollup_benchmarks import _load_benchmark_tables
from r2_silver_intake.cli.silver_gold_rollup_cvr import _build_cvr_rollups
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA as CVR_SCHEMA

TOTALS = {2020: 1_823_857, 2024: 1_759_010}
# Published MEDSL county rows from sources/presidential_votes.json, ordered by
# legacy FIPS 09001 through 09015. The two statewide expectations are independent.
COUNTY_VOTES = {
    2020: (472_396, 449_336, 107_544, 99_198, 417_983, 139_604, 80_714, 57_082),
    2024: (452_303, 429_325, 105_969, 97_519, 397_987, 137_500, 81_520, 56_887),
}


def _legacy(year: int) -> list[tuple[int, str, int]]:
    return [
        (year, f"09{n:03}", votes)
        for n, votes in zip(range(1, 16, 2), COUNTY_VOTES[year], strict=True)
    ]


def _benchmarks(root: Path, rows: list[tuple[int, str, int | None]]) -> dict[str, Path]:
    paths = write_benchmarks(root)
    pq.write_table(
        pa.Table.from_pylist(
            [
                dict(year=y, state_po="CT", medsl_join_fips=fips, total_pres_votes=votes)
                for y, fips, votes in rows
            ]
        ),
        paths["medsl-countypres-clean"],
    )
    return paths


def test_ct_legacy_votes_reach_state_cvr_once_per_election(tmp_path: Path) -> None:
    paths = _benchmarks(tmp_path, _legacy(2020) + _legacy(2024))
    cvr = tmp_path / "ct.parquet"
    rows = [
        _cvr_row(
            f"raw/fetched-tier-bc/tier4_serp_ct/ct_statewide_{year}g_cvr.csv",
            "Connecticut",
            votes,
            str(i),
        )
        | {"election_label": f"{year} General Election"}
        for i, (year, votes) in enumerate(TOTALS.items())
    ]
    pq.write_table(pa.Table.from_pylist(rows, schema=CVR_SCHEMA), cvr)
    with duckdb.connect(":memory:") as con:
        metrics = _load_benchmark_tables(con, paths)
        assert con.execute("SELECT * FROM _bench_medsl_state ORDER BY Year").fetchall() == [
            (year, "CT", votes) for year, votes in TOTALS.items()
        ]
        assert metrics["medsl_county_rows"] == metrics["medsl_state_dups"] == 0
        assert metrics["medsl_ct_legacy_votes"] == metrics["medsl_total_votes"] == 3_582_867
        result, _, counts = _build_cvr_rollups(
            con, [("silver/v1/cvr_canonical/ct.parquet", cvr)], max_election_year=2026
        )
        assert counts["benchmark_pre_join_rows"] == counts["benchmark_post_join_rows"] == 2
        assert [
            (r["Year"], r["geo_code"], r["official_benchmark_votes"]) for r in result.to_pylist()
        ] == [(year, "STATE:CT", votes) for year, votes in TOTALS.items()]


@pytest.mark.parametrize(
    "extra, expected",
    [
        ([(2024, "09000", 123)], [(2024, "CT", 123)]),
        ([(2024, "09110", 456)], [(2024, "CT", TOTALS[2024])]),
        ([(2024, "09015", None)], []),
    ],
)
def test_state_totals_never_mix_grains_or_use_partial_coverage(tmp_path, extra, expected):
    counties = _legacy(2024)
    if extra[0][2] is None:
        counties.pop()
    paths = _benchmarks(tmp_path, counties + extra)
    with duckdb.connect(":memory:") as con:
        metrics = _load_benchmark_tables(con, paths)
        assert con.execute("SELECT * FROM _bench_medsl_state").fetchall() == expected
        assert metrics["medsl_mixed_statewide_county_dups"] == 0
