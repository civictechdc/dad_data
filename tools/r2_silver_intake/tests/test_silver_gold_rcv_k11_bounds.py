"""Boundary tests for dd-u9fl P2-1 per-PK RCV k>=11 masking and exact int precision."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from silver_gold_benchmarks import write_benchmarks

from r2_silver_intake.cli.silver_gold_rollup_cvr import _build_cvr_rollups, _load_benchmark_tables
from r2_silver_intake.cli.silver_gold_rollup_gates import _public_rcv_count
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA as CVR_SCHEMA


def _rcv_row(
    *,
    key: str,
    jurisdiction: str,
    votes: int,
    ballot_type: str = "Mail RCV_RANK_1",
    sha_char: str = "a",
) -> dict[str, Any]:
    return {
        "vendor_format": "ess_cvr_csv",
        "source_r2_key": key,
        "source_sha256": sha_char * 64,
        "source_trust": "official_or_primary",
        "reconciled_vs_official": True,
        "jurisdiction_name": jurisdiction,
        "election_label": "2024 General Election",
        "precinct_name": "P001",
        "ballot_type": ballot_type,
        "contest_name": "Mayor",
        "selection_name": "Candidate A",
        "party": "",
        "is_overvote": False,
        "is_undervote": False,
        "is_writein": False,
        "votes": votes,
    }


def _run_rcv(tmp_path: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    pq_path = tmp_path / "rcv.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=CVR_SCHEMA), pq_path)
    bench = write_benchmarks(tmp_path / "benchmarks")
    with duckdb.connect(":memory:") as con:
        _load_benchmark_tables(con, bench)
        _, _, metrics = _build_cvr_rollups(
            con,
            [("silver/v1/cvr_canonical/rcv.parquet", pq_path)],
            max_election_year=2026,
        )
    return metrics


@pytest.mark.parametrize(
    ("small_votes", "large_votes", "expect_masked"),
    [
        # Combined sum is 26 >= 11, but one contributing PK has 6 < 11 -> must mask.
        (6, 20, True),
        # Exact boundary: 10 < 11 masks; 11 >= 11 stays unmasked.
        (10, 25, True),
        (11, 25, False),
    ],
)
def test_per_pk_min_rcv_votes_triggers_k11_mask(
    tmp_path: Path, small_votes: int, large_votes: int, expect_masked: bool
) -> None:
    rows = [
        _rcv_row(
            key="raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_2024g_rcv.csv",
            jurisdiction="Eaton County, MI",
            votes=small_votes,
            sha_char="1",
        ),
        _rcv_row(
            key="raw/fetched-tier-bc/tier4_serp_mi/mi_ingham_2024g_rcv.csv",
            jurisdiction="Ingham County, MI",
            votes=large_votes,
            sha_char="2",
        ),
        # Keep non-RCV ballot totals large so manifest_mask alone doesn't mask Eaton/Ingham.
        _rcv_row(
            key="raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_2024g_rcv.csv",
            jurisdiction="Eaton County, MI",
            ballot_type="Election Day",
            votes=100,
            sha_char="1",
        ),
        _rcv_row(
            key="raw/fetched-tier-bc/tier4_serp_mi/mi_ingham_2024g_rcv.csv",
            jurisdiction="Ingham County, MI",
            ballot_type="Election Day",
            votes=100,
            sha_char="2",
        ),
    ]
    metrics = _run_rcv(tmp_path, rows)
    assert metrics["rcv_rank1_raw_votes"] == small_votes + large_votes
    assert metrics["rcv_rank1_retained_votes"] == small_votes + large_votes
    assert metrics["rcv_k11_masked"] is expect_masked


def test_rcv_votes_preserve_exact_int_above_float53_precision(tmp_path: Path) -> None:
    big = (1 << 53) + 1
    metrics = _run_rcv(
        tmp_path,
        [
            _rcv_row(
                key="raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_2024g_rcv.csv",
                jurisdiction="Eaton County, MI",
                votes=big,
            ),
        ],
    )
    raw = metrics["rcv_rank1_raw_votes"]
    retained = metrics["rcv_rank1_retained_votes"]
    assert type(raw) is int
    assert type(retained) is int
    assert raw == big
    assert retained == big
    assert raw != (1 << 53)
    assert metrics["rcv_k11_masked"] is False
    assert _public_rcv_count(retained) is True
