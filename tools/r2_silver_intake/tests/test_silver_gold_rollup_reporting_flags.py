"""Tests for dwg-s565 precinct-reporting column rename and legacy read compatibility."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from silver_gold_benchmarks import write_benchmarks

from r2_silver_intake.cli import build_silver_gold_rollups as mod
from r2_silver_intake.cli.silver_gold_rollup_enr_cov import (
    _build_coverage_rollup,
    _build_enr_rollup,
)
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
    ENR_ALL_PRECINCTS_REPORTED_COL,
    LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
    LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL,
    read_reporting_flag,
)
from r2_silver_intake.intake.adapters import ELECTION_RESULTS_ARROW_SCHEMA as ENR_SCHEMA


def _enr_input_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "vendor": "enhanced_voting",
        "source_r2_key": (
            "raw/fetched-tier-bc/tier11_highroi_ev/orange-county-ny_GE2026_export.json.gz"
        ),
        "source_sha256": "b" * 64,
        "source_trust": "official_or_primary",
        "election_name": "2026 General Election",
        "election_date": "2026-11-03",
        "state_abbr": "NY",
        "jurisdiction_name": "Orange County",
        "contest_name": "Governor",
        "contest_type": "candidate",
        "choice_name": "Candidate A",
        "party": "DEM",
        "vote_type": "Election Day",
        "votes": 400,
        "precincts_participating": 25,
        "precincts_reported": 25,
        "is_summary": False,
    }
    base.update(overrides)
    return base


def _rename_column(table: pa.Table, old_name: str, new_name: str) -> pa.Table:
    names = [new_name if c == old_name else c for c in table.column_names]
    return table.rename_columns(names)


def _rewrite_artifact(
    stage_dir: Path,
    manifest: dict[str, Any],
    table_name: str,
    table: pa.Table,
) -> None:
    fname = next(fn for tn, fn, _, _ in mod.TABLE_SPECS if tn == table_name)
    out = stage_dir / fname
    pq.write_table(table, out)
    sha_hex, md5_hex, size_bytes = mod.sha256_and_md5_file(out)
    for ent in manifest["artifacts"]:
        if ent["table_name"] == table_name:
            ent["sha256"] = sha_hex
            ent["md5"] = md5_hex
            ent["size_bytes"] = size_bytes
            ent["row_count"] = int(table.num_rows)
            ent["mirror_key"] = f"raw/dad_data_mirrors/{sha_hex}/{fname}"


def test_complete_reporting_without_canvass_certificate_does_not_imply_certification(
    tmp_path: Path,
) -> None:
    """Planted negative control: 100% precincts reported with 0 canvass PDFs."""
    enr_path = tmp_path / "enr_complete_no_canvass.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [_enr_input_row(precincts_participating=25, precincts_reported=25)],
            schema=ENR_SCHEMA,
        ),
        enr_path,
    )
    bench_paths = write_benchmarks(tmp_path / "bench")
    stage = tmp_path / "stage"
    manifest = mod.build_rollups_from_local_files(
        cvr_files=[],
        enr_files=[enr_path],
        pdf_summary_files=[],
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage,
        canary_targets=True,
    )
    assert manifest["gates_report"]["gate_08_enr_no_double_count_and_cert"]["passed"] is True

    enr_tbl = pq.read_table(stage / mod.ENR_BALLOT_MODE_FILENAME)
    cov_tbl = pq.read_table(stage / mod.COVERAGE_FILENAME)
    assert ENR_ALL_PRECINCTS_REPORTED_COL in enr_tbl.column_names
    assert LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL not in enr_tbl.column_names
    assert COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL in cov_tbl.column_names
    assert LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL not in cov_tbl.column_names

    [enr_row] = enr_tbl.to_pylist()
    [cov_row] = cov_tbl.to_pylist()
    assert enr_row["precincts_participating"] == 25
    assert enr_row["precincts_reported"] == 25
    assert enr_row[ENR_ALL_PRECINCTS_REPORTED_COL] is True
    assert cov_row["has_enr"] is True
    assert cov_row[COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL] is True
    assert cov_row["official_canvass_pdf_count"] == 0
    assert cov_row["official_pdf_doc_count"] == 0


def test_coverage_enr_all_precincts_reported_requires_every_matching_row(tmp_path: Path) -> None:
    """Verify results-row threshold vs coverage conjunction across multiple results rows."""
    enr_path = tmp_path / "enr_mixed.parquet"
    rows = [
        _enr_input_row(
            contest_name="Governor",
            contest_type="candidate",
            precincts_participating=50,
            precincts_reported=50,
        ),
        _enr_input_row(
            contest_name="Bond Measure 1",
            contest_type="ballot_measure",
            precincts_participating=50,
            precincts_reported=40,
        ),
    ]
    pq.write_table(pa.Table.from_pylist(rows, schema=ENR_SCHEMA), enr_path)
    with duckdb.connect() as con:
        enr_tbl, _ = _build_enr_rollup(con, [enr_path])
    by_cat = {r["contest_category"]: r for r in enr_tbl.to_pylist()}
    assert by_cat["candidate"][ENR_ALL_PRECINCTS_REPORTED_COL] is True
    assert by_cat["ballot_measure"][ENR_ALL_PRECINCTS_REPORTED_COL] is False

    empty_cvr = pa.Table.from_pylist([], schema=mod.CVR_FORENSICS_SCHEMA)
    [cov_row] = _build_coverage_rollup(empty_cvr, enr_tbl, []).to_pylist()
    assert cov_row["has_enr"] is True
    assert cov_row[COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL] is False


def test_legacy_historical_parquets_read_with_fallback_and_new_writes_emit_new_names(
    tmp_path: Path,
) -> None:
    """Historical Parquets with legacy flag names remain readable; new writes stay strict."""
    enr_path = tmp_path / "enr.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [_enr_input_row(precincts_participating=20, precincts_reported=20)],
            schema=ENR_SCHEMA,
        ),
        enr_path,
    )
    bench_paths = write_benchmarks(tmp_path / "bench")
    stage = tmp_path / "stage"
    manifest = mod.build_rollups_from_local_files(
        cvr_files=[],
        enr_files=[enr_path],
        pdf_summary_files=[],
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage,
        canary_targets=True,
    )

    enr_tbl = pq.read_table(stage / mod.ENR_BALLOT_MODE_FILENAME)
    cov_tbl = pq.read_table(stage / mod.COVERAGE_FILENAME)
    legacy_enr = _rename_column(
        enr_tbl, ENR_ALL_PRECINCTS_REPORTED_COL, LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL
    )
    legacy_cov = _rename_column(
        cov_tbl,
        COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
        LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
    )

    # 1. _build_coverage_rollup reads a historical ENR Parquet and emits ONLY the new schema.
    empty_cvr = pa.Table.from_pylist([], schema=mod.CVR_FORENSICS_SCHEMA)
    rebuilt_cov = _build_coverage_rollup(empty_cvr, legacy_enr, [])
    assert rebuilt_cov.column_names == mod.COVERAGE_SCHEMA.names
    assert LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL not in rebuilt_cov.column_names
    assert rebuilt_cov.to_pylist()[0][COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL] is True

    # 2. Default strict gate validation rejects legacy columns on newly staged builds (fail closed).
    _rewrite_artifact(stage, manifest, mod.ENR_BALLOT_MODE_TABLE, legacy_enr)
    _rewrite_artifact(stage, manifest, mod.COVERAGE_TABLE, legacy_cov)
    with pytest.raises(mod.RollupGateError) as strict_exc:
        mod.validate_rollups_and_gates(
            stage, manifest, build_metrics=manifest["metrics"], canary_targets=True
        )
    assert strict_exc.value.gates_report["gate_01_schema_and_pks"]["passed"] is False
    assert strict_exc.value.gates_report["gate_08_enr_no_double_count_and_cert"]["passed"] is False

    # 3. Historical inspection mode accepts legacy Parquets and still enforces Gate 8 semantics.
    gates = mod.validate_rollups_and_gates(
        stage,
        manifest,
        build_metrics=manifest["metrics"],
        canary_targets=True,
        allow_legacy_reporting_columns=True,
    )
    assert all(g["passed"] for g in gates.values())

    # 4. Planted bad legacy value STILL fails Gate 8 in historical inspection mode.
    bad_rows = legacy_enr.to_pylist()
    bad_rows[0][LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL] = False
    bad_legacy_enr = pa.Table.from_pylist(bad_rows, schema=legacy_enr.schema)
    _rewrite_artifact(stage, manifest, mod.ENR_BALLOT_MODE_TABLE, bad_legacy_enr)
    with pytest.raises(mod.RollupGateError) as bad_exc:
        mod.validate_rollups_and_gates(
            stage,
            manifest,
            build_metrics=manifest["metrics"],
            canary_targets=True,
            allow_legacy_reporting_columns=True,
        )
    assert bad_exc.value.gates_report["gate_08_enr_no_double_count_and_cert"]["passed"] is False


def test_read_reporting_flag_fallback_and_conflict_guards() -> None:
    """read_reporting_flag reads new or legacy keys and fails closed on conflicts or absence."""
    assert (
        read_reporting_flag(
            {COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL: True},
            COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
            LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
        )
        is True
    )
    assert (
        read_reporting_flag(
            {LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL: True},
            COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
            LEGACY_COVERAGE_ENR_ALL_PRECINCTS_REPORTED_COL,
        )
        is True
    )
    with pytest.raises(ValueError, match="Conflicting"):
        read_reporting_flag(
            {
                ENR_ALL_PRECINCTS_REPORTED_COL: True,
                LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL: False,
            },
            ENR_ALL_PRECINCTS_REPORTED_COL,
            LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL,
        )
    with pytest.raises(KeyError, match="missing"):
        read_reporting_flag(
            {},
            ENR_ALL_PRECINCTS_REPORTED_COL,
            LEGACY_ENR_ALL_PRECINCTS_REPORTED_COL,
        )


def test_count_each_contest_once_before_splitting_methods(tmp_path: Path) -> None:
    path = tmp_path / "methods.parquet"
    rows = [
        _enr_input_row(vote_for=1, vote_type="Election Day", votes=60),
        _enr_input_row(vote_for=1, vote_type="Mail", votes=40),
        _enr_input_row(vote_for=1, vote_type="Total", votes=100),
        _enr_input_row(vote_for=1, contest_name="Mayor", votes=90),
        _enr_input_row(vote_for=3, contest_name="Council", vote_type="Mail", votes=210),
    ]
    pq.write_table(pa.Table.from_pylist(rows, schema=ENR_SCHEMA), path)
    with duckdb.connect() as con:
        result, _ = _build_enr_rollup(con, [path])
    modes = result.to_pylist()
    assert sorted(r["total_votes"] for r in modes) == [150, 250]
    assert {r["n_contests"] for r in modes} == {2}
    assert {r["n_contests_all_methods"] for r in modes} == {3}
    assert {r["top_contest_votes"] for r in modes} == {100}
