"""Exercise local Silver replay, generated DDK documents, and live storage defaults."""

from __future__ import annotations

from inspect import signature
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from ddk.table_compare import Tolerance
import pyarrow as pa
import pytest

from r2_silver_intake.cli import DEFAULT_CATALOG_DATASET, _runner_common, audit_silver_outputs
from r2_silver_intake.common import write_parquet_with_receipt
from r2_silver_intake.intake import silver_odcs_gate
from r2_silver_intake.intake.replay_diff import compare_silver_tables


def _totals() -> pa.Table:
    return pa.table({"precinct": [f"P{i}" for i in range(30)], "votes": range(100, 130)})


def _write(root: Path, table: pa.Table, rel: str = "tabular/totals.parquet") -> None:
    write_parquet_with_receipt(
        table,
        root / rel,
        source_urls=["r2://example/raw/totals.csv"],
        raw_sha256="a" * 64,
        entity_grain="voter_aggregate",
        tier="C",
        adapter_id="tabular",
        parser_version="tabular@1",
        silver_r2_key=f"silver/v1/{rel}",
    )


def _args(tmp_path: Path) -> list[str]:
    return [
        "--silver-root",
        str(tmp_path / "candidate"),
        "--out",
        str(tmp_path / "report.json"),
        "--baseline-dir",
        str(tmp_path / "baseline"),
    ]


def _report(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))


def _run_cli(tmp_path: Path, expected_status: int) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-m", audit_silver_outputs.__name__, *_args(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == expected_status, (proc.stdout, proc.stderr)
    report = _report(tmp_path)
    assert json.loads(proc.stdout)["verdict"] == report["verdict"]
    assert report["verdict"] == report["replay_diff"]["verdict"]
    output = proc.stdout + proc.stderr + json.dumps(report)
    assert str(tmp_path) not in output
    assert str(tmp_path.resolve()) not in output
    return report


def test_replay_cli_catches_swapped_votes_with_unchanged_totals(tmp_path: Path) -> None:
    """Run the actual module and verify the process status, stdout and written audit."""
    original = _totals()
    for root in ("baseline", "candidate"):
        _write(tmp_path / root, original)
        _write(tmp_path / root, original.slice(0, 1), "tabular/other/totals.parquet")

    passed = _run_cli(tmp_path, 0)
    assert passed["verdict"] == "PASS"
    assert passed["replay_diff"]["tables_compared"] == 2
    metrics = passed["replay_diff"]["tables"]["tabular/totals.parquet"]
    assert metrics["mode"] == "ddk_direct"
    assert metrics["base_rows"] == metrics["candidate_rows"] == 30
    assert metrics["unmatched_rows"] == 0

    swapped = original.set_column(1, "votes", pa.array([101, 100, *range(102, 130)]))
    _write(tmp_path / "candidate", swapped)
    failed = _run_cli(tmp_path, 1)
    assert failed["verdict"] == "FAIL"
    assert failed["replay_diff"]["tables_compared"] == 2
    assert [item["gate"] for item in failed["p0_failures"]] == ["replay_diff"]
    tables = failed["replay_diff"]["tables"]
    assert tables["tabular/totals.parquet"]["unmatched_rows"] == 2
    assert tables["tabular/other/totals.parquet"]["verdict"] == "PASS"
    assert "P0" not in json.dumps(tables)


@pytest.mark.parametrize("side", ["baseline", "candidate"])
@pytest.mark.parametrize("directory", [False, True], ids=["file", "parent"])
def test_replay_cli_rejects_symlinks_before_reading_tables(
    tmp_path: Path, side: str, directory: bool
) -> None:
    for root in ("baseline", "candidate"):
        _write(tmp_path / root, _totals(), "tabular/t.parquet")
    link = tmp_path / side / ("tabular" if directory else "tabular/t.parquet")
    outside = link.rename(tmp_path / ("outside" if directory else "outside.parquet"))
    link.symlink_to(outside, target_is_directory=directory)

    report = _run_cli(tmp_path, 1)
    assert report["p0_failures"] == [
        {"gate": "replay_diff", "reason": "symlink_or_path_escape_rejected"}
    ]
    assert report["replay_diff"]["tables_compared"] == 0
    assert outside.name not in json.dumps(report)
    if side == "candidate":
        assert report["parquets_audited"] == 0


@pytest.mark.parametrize("groups", [(), ("precinct",)])
def test_empty_baseline_rejects_new_rows(tmp_path: Path, groups: tuple[str, ...]) -> None:
    _write(tmp_path / "baseline", _totals().slice(0, 0))
    _write(tmp_path / "candidate", _totals())
    result = compare_silver_tables(
        tmp_path / "baseline/tabular",
        tmp_path / "candidate/tabular",
        limits=Tolerance(rows=0),
        groups=groups,
    )
    assert result.verdict == "FAIL"
    assert [(f["rule"], f["message"]) for f in result.findings] == [
        ("IMPACT-DATA-ROWS", "had 0 rows and now has 30")
    ]


def test_replay_requires_explicit_permission_for_new_tables(tmp_path: Path) -> None:
    for root in ("baseline", "candidate"):
        _write(tmp_path / root, _totals())
    _write(tmp_path / "candidate", _totals(), "tabular/new.parquet")
    assert audit_silver_outputs.main(_args(tmp_path)) == 1
    report = _report(tmp_path)
    assert [item["gate"] for item in report["p0_failures"]] == ["replay_diff"]
    assert report["replay_diff"]["added_tables"] == ["tabular/new.parquet"]
    assert report["replay_diff"]["tables"]["tabular/totals.parquet"]["verdict"] == "PASS"

    allow_added = [*_args(tmp_path), "--allow-added-tables"]
    assert audit_silver_outputs.main(allow_added) == 0
    replay = _report(tmp_path)["replay_diff"]
    assert replay["allow_added_tables"] is True
    assert replay["added_tables"] == ["tabular/new.parquet"]

    _write(tmp_path / "baseline", _totals(), "tabular/missing.parquet")
    assert audit_silver_outputs.main(allow_added) == 1
    assert _report(tmp_path)["replay_diff"]["missing_tables"] == ["tabular/missing.parquet"]


@pytest.mark.parametrize(
    ("change", "metric", "expected"),
    [
        ("lost_row", "candidate_rows", 29),
        ("changed_key", "unmatched_rows", 1),
        ("added_column", "added_columns", ["extra"]),
        ("removed_column", "removed_columns", ["votes"]),
        ("narrowed_type", "schema_changed", True),
    ],
)
def test_replay_rejects_small_or_aggregate_neutral_changes(
    tmp_path: Path, change: str, metric: str, expected: Any
) -> None:
    original = _totals()
    changed = {
        "lost_row": original.slice(0, 29),
        "changed_key": original.set_column(
            0, "precinct", pa.array(["new", *original["precinct"].slice(1).to_pylist()])
        ),
        "added_column": original.append_column("extra", pa.array(range(30))),
        "removed_column": original.drop_columns(["votes"]),
        "narrowed_type": original.set_column(1, "votes", original["votes"].cast(pa.int32())),
    }[change]
    _write(tmp_path / "baseline", original)
    _write(tmp_path / "candidate", changed)
    assert audit_silver_outputs.main(_args(tmp_path)) == 1
    report = _report(tmp_path)
    assert report["p0_failure_count"] == 1
    diff = report["replay_diff"]["tables"]["tabular/totals.parquet"]
    assert diff["verdict"] == "FAIL"
    assert diff[metric] == expected


def test_repacked_replay_counts_duplicate_rows_and_ignores_order(tmp_path: Path) -> None:
    rows = _totals().take([0, 0, 1, 2])
    _write(tmp_path / "baseline", rows)
    first = "tabular/totals__part000.parquet"
    second = "tabular/totals__part001.parquet"
    _write(tmp_path / "candidate", rows.take([2, 0]), first)
    _write(tmp_path / "candidate", rows.take([3, 1]), second)
    assert audit_silver_outputs.main(_args(tmp_path)) == 0
    diff = _report(tmp_path)["replay_diff"]["tables"]["tabular/totals.parquet"]
    assert diff["mode"] == "duckdb_aggregate"
    assert diff["base_rows"] == diff["candidate_rows"] == 4
    assert diff["unmatched_rows"] == 0

    # Keep the same distinct rows and counts but move one duplicate to another key.
    _write(tmp_path / "candidate", rows.take([3, 2]), second)
    assert audit_silver_outputs.main(_args(tmp_path)) == 1
    diff = _report(tmp_path)["replay_diff"]["tables"]["tabular/totals.parquet"]
    assert diff["unmatched_rows"] == 1


def test_opt_in_replay_requires_coverage_but_accepts_valid_empty_tables(tmp_path: Path) -> None:
    empty = _totals().slice(0, 0)
    _write(tmp_path / "candidate", empty)
    assert audit_silver_outputs.main(_args(tmp_path)[:-2]) == 0
    assert "replay_diff" not in _report(tmp_path)
    (tmp_path / "baseline").mkdir()
    assert audit_silver_outputs.main(_args(tmp_path)) == 1
    assert _report(tmp_path)["replay_diff"]["tables_compared"] == 0
    _write(tmp_path / "baseline", empty)
    assert audit_silver_outputs.main(_args(tmp_path)) == 0
    assert _report(tmp_path)["replay_diff"]["tables_compared"] == 1
    _write(tmp_path / "baseline", _totals(), "tabular/missing.parquet")
    assert audit_silver_outputs.main(_args(tmp_path)) == 1
    assert _report(tmp_path)["replay_diff"]["missing_tables"] == ["tabular/missing.parquet"]


def test_unreadable_baseline_fails_without_disclosing_local_paths(tmp_path: Path) -> None:
    _write(tmp_path / "candidate", _totals())
    bad = tmp_path / "baseline" / "tabular" / "totals.parquet"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"truncated")
    assert audit_silver_outputs.main(_args(tmp_path)) == 1
    replay = _report(tmp_path)["replay_diff"]
    assert replay["comparison_errors"] == {"tabular/totals.parquet": "ArrowInvalid"}
    assert str(tmp_path) not in json.dumps(replay)


def test_silver_contracts_and_generated_catalog_use_dad_data() -> None:
    contracts = silver_odcs_gate.load_silver_contracts()
    assert len(contracts) == 5
    for filename, doc in contracts.items():
        assert doc["id"] == f"urn:dad-data:odcs:{filename.removesuffix('.odcs.json')}"
        assert doc["domain"] == "dad_data"
        assert doc["dataProduct"] == "dad-data-silver-intake"
    targets = silver_odcs_gate.SILVER_FAMILY_TARGETS
    project, product = silver_odcs_gate._build_ddk_catalog_documents(contracts, targets)
    assert project["id"] == "urn:dad-data:silver:project:canonical-intake"
    assert project["catalog"]["id"] == "urn:dad-data:silver:catalog:canonical-intake"
    assert product["id"] == "urn:dad-data:silver:product:canonical-intake"
    assert product["domain"] == "dad_data"
    assert product["team"]["name"] == "dad_data maintainers"
    assert product["team"]["members"][0]["username"] == "dad-data-maintainers"
    assert {p["name"]: p["contractId"] for p in product["outputPorts"]} == {
        t.alias: contracts[t.contract_filename]["id"] for t in targets
    }
    for t in targets:
        assert (
            project["artifacts"][t.alias]["catalogId"] == f"urn:dad-data:silver:dataset:{t.alias}"
        )
    assert "urn:eavs-clc:" not in json.dumps([contracts, project, product])


def test_live_storage_names_are_unchanged() -> None:
    assert DEFAULT_CATALOG_DATASET == "eavs-clc"
    assert signature(_runner_common.compact_census_cd_segments).parameters["bucket"].default == (
        "eavs-clc-raw"
    )
