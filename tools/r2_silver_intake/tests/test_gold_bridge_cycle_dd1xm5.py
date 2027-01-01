"""Unit tests and planted negative controls for dd-1xm5 cycle typing and special multi-seat CVRs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from silver_gold_benchmarks import write_benchmarks

from r2_silver_intake.cli import build_silver_gold_rollups as mod
from r2_silver_intake.cli.silver_gold_rollup_guards import CVR_TOTAL_MASK_COLUMNS
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA as CVR_SCHEMA
from r2_silver_intake.intake.gold_bridge_cycle import _parse_election_year_and_type


@pytest.mark.parametrize(
    ("r2_key", "label", "expected"),
    [
        # (a) 4-digit no-separator Nov2021 token beats parent 2022_primaries/ folder.
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/"
            "wayne__Wayne_OH_CVR_Export_Nov2021.zip",
            "",
            (2021, "general"),
        ),
        # (b) safe_member_leaf beats outer_dir when member explicitly names the election type.
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/"
            "archive_2021.zip::2021_General_CVR.csv",
            "",
            (2021, "general"),
        ),
        # (c) Year-stamped 2022_primaries/ cannot impose primary on a conflicting 2021 file.
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/wayne_2021_cvr.csv.gz",
            "",
            (2021, "unknown"),
        ),
        # Negative control: matching-year 2022 file under 2022_primaries/ stays primary.
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/wayne_2022_cvr.csv.gz",
            "",
            (2022, "primary"),
        ),
        # Gogebic County MI August 2022 primary (26053).
        (
            "raw/fetched-tier-bc/tier4_serp_mi/gogebic_20220802_cvr.csv.gz",
            "Gogebic County MI August 2022",
            (2022, "primary"),
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_mi/mi/gogebic_aug2022_cvr.csv.gz",
            "",
            (2022, "primary"),
        ),
        # Negative controls for August MI heuristic.
        (
            "raw/fetched-tier-bc/tier4_serp_mi/mi/gogebic_aug2022_special_cvr.csv.gz",
            "",
            (2022, "special"),
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_mi/mi/gogebic_aug2021_cvr.csv.gz",
            "",
            (2021, "unknown"),
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_ga/ga/some_county_aug2022_cvr.csv.gz",
            "",
            (2022, "unknown"),
        ),
        # Los Alamos County NM 2021 Regular Local Election (35028 -> municipal).
        (
            "raw/fetched-tier-bc/tier4_serp_nm/los_alamos_2021_regular_local_election_cvr.csv.gz",
            "Los Alamos County NM 2021 Regular Local Election",
            (2021, "municipal"),
        ),
    ],
)
def test_parse_election_year_and_type_dd1xm5(
    r2_key: str, label: str, expected: tuple[int | None, str]
) -> None:
    assert _parse_election_year_and_type(r2_key, label, max_election_year=2026) == expected


def test_special_all_multiseat_cvr_masks_slot_totals(tmp_path: Path) -> None:
    # Delta County CO 2025 special election (08029): all contests Vote For=3, no Vote For=1 race.
    # Slot sum (5,686) must never be emitted as ballot count or ballot-method total.
    rows: list[dict[str, Any]] = [
        {
            "vendor_format": "dominion_cvr_json",
            "source_r2_key": "raw/fetched-tier-bc/tier4_serp_co/co_delta_2025_special_cvr.csv.gz",
            "source_sha256": "d" * 64,
            "source_trust": "official_or_primary",
            "reconciled_vs_official": True,
            "jurisdiction_name": "Delta County, CO",
            "election_label": "2025 Special Election",
            "precinct_name": "P001",
            "ballot_type": "Mail",
            "contest_name": "School Board Director (Vote for 3)",
            "selection_name": "Candidate A",
            "party": "",
            "is_overvote": False,
            "is_undervote": False,
            "is_writein": False,
            "votes": 4000,
        },
        {
            "vendor_format": "dominion_cvr_json",
            "source_r2_key": "raw/fetched-tier-bc/tier4_serp_co/co_delta_2025_special_cvr.csv.gz",
            "source_sha256": "d" * 64,
            "source_trust": "official_or_primary",
            "reconciled_vs_official": True,
            "jurisdiction_name": "Delta County, CO",
            "election_label": "2025 Special Election",
            "precinct_name": "P001",
            "ballot_type": "Mail",
            "contest_name": "School Board Director (Vote for 3)",
            "selection_name": "UNDERVOTE",
            "party": "",
            "is_overvote": False,
            "is_undervote": True,
            "is_writein": False,
            "votes": 1686,
        },
    ]
    in_path = tmp_path / "delta_special.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=CVR_SCHEMA), in_path)
    stage = tmp_path / "stage"
    manifest = mod.build_rollups_from_local_files(
        cvr_files=[("silver/v1/cvr_canonical/delta_special.parquet", in_path)],
        enr_files=[],
        pdf_summary_files=[],
        benchmark_paths=write_benchmarks(tmp_path / "benchmarks"),
        mirror_stage_dir=stage,
        canary_targets=True,
        max_election_year=2026,
    )
    assert all(g["passed"] for g in manifest["gates_report"].values())
    assert manifest["gates_report"]["gate_04_no_fake_zero_residual"]["passed"] is True
    assert manifest["gates_report"]["gate_06_k11_and_complementary_suppression"]["passed"] is True
    assert manifest["gates_report"]["gate_07_reconciliation_and_no_eavs_fanout"]["passed"] is True

    (forensics,) = pq.read_table(stage / mod.CVR_FORENSICS_FILENAME).to_pylist()
    assert forensics["geo_code"] == "08029"
    assert forensics["election_type"] == "special"
    assert "all_multi_seat_contests" in forensics["partial_reason"].split(";")
    assert forensics["reconciled_vs_official"] is False
    for col in CVR_TOTAL_MASK_COLUMNS:
        assert forensics[col] is None, col

    methods = pq.read_table(stage / mod.CVR_BALLOT_METHOD_FILENAME).to_pylist()
    assert methods == []
