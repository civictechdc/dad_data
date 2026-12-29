"""Exercise Silver directory boundaries with local files only, including dry-run staging."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re
import subprocess
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import (
    audit_silver_outputs,
    build_raw_invalid_inventory,
    reconcile_raw_archive,
)
from r2_silver_intake.cli import publish_silver_release as publish
from r2_silver_intake.intake import replay_diff, silver_odcs_gate


def _plant_link(root: Path, relative: str, kind: str) -> None:
    file = root / relative
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"must not be opened")
    link = {"file": file, "parent": file.parent, "root": root, "ancestor": root.parent}[kind]
    target = link.rename(root.parents[1] / "outside-private")
    link.symlink_to(target, target_is_directory=kind != "file")


def _assert_redacted(message: str, tmp_path: Path) -> None:
    assert str(tmp_path) not in message
    assert str(tmp_path.resolve()) not in message
    assert "outside-private" not in message
    assert "must not be opened" not in message


@pytest.mark.parametrize("kind", ["file", "parent", "root", "ancestor"])
def test_replay_reports_no_candidate_files_on_unsafe_walk(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "input" / "silver"
    _plant_link(root, "enr/votes.parquet", kind)
    files, report = replay_diff.audit_replay_directories(
        tmp_path / "baseline", root, shard_pattern=re.compile(r"(.*)__part\d+\.parquet$")
    )
    assert files == []
    assert report["verdict"] == "FAIL"
    assert report["reason"] == "symlink_or_path_escape_rejected"
    _assert_redacted(json.dumps(report), tmp_path)


def _scan_local(root: Path) -> None:
    reconcile_raw_archive._scan_local_assets(eavs_data_dir=root, corpora_root=None, live_by_key={})


@pytest.mark.parametrize("kind", ["file", "parent", "root", "ancestor"])
@pytest.mark.parametrize(
    ("walk", "relative"),
    [
        (audit_silver_outputs.audit_silver_directory, "enr/votes.parquet"),
        (publish.shard_oversized_parquets, "enr/votes.parquet"),
        (publish.rebuild_cluster_indexes, "tabular/votes.parquet"),
        (publish._has_odcs_family_parquets, "enr/votes.parquet"),
        (silver_odcs_gate.run_silver_odcs_quality_gate, "silver/v1/enr/votes.parquet"),
        (_scan_local, "external/usda_ers/raw/votes.csv"),
        (build_raw_invalid_inventory.scan_silver_outputs, "geojson/votes.parquet.sha256.json"),
    ],
    ids=["audit", "shard", "index", "publish-odcs", "odcs", "reconcile", "inventory"],
)
def test_walks_reject_links_before_reading(
    tmp_path: Path, walk: Callable[[Path], object], relative: str, kind: str
) -> None:
    root = tmp_path / "input" / "silver"
    _plant_link(root, relative, kind)
    with pytest.raises(ValueError, match="symlink") as error:
        walk(root)
    _assert_redacted(str(error.value), tmp_path)


@pytest.mark.parametrize("kind", ["file", "parent"])
def test_shallow_replay_and_scratch_inputs(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "input" / "silver"
    _plant_link(root, "scratch/report.json", kind)
    with pytest.raises(ValueError, match="symlink") as error:
        reconcile_raw_archive.load_fetch_report_items(None, root / "scratch")
    _assert_redacted(str(error.value), tmp_path)

    other = tmp_path / "other" / "input" / "silver"
    _plant_link(other, "enr/votes.parquet", kind)
    for source in (other / "enr", other / "enr/votes.parquet", [other / "enr/votes.parquet"]):
        with pytest.raises(ValueError, match="symlink") as error:
            replay_diff.compare_silver_tables(source, source, table_name="votes")
        _assert_redacted(str(error.value), tmp_path)


@pytest.mark.parametrize("kind", ["file", "parent"])
def test_dry_run_rejects_links_even_in_receipts(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "input" / "silver"
    _plant_link(root, "tabular/votes.parquet.sha256.json", kind)
    with pytest.raises(ValueError, match="symlink") as error:
        publish._stage_dry_run_silver_tree(root, tmp_path / "stage")
    _assert_redacted(str(error.value), tmp_path)


def test_dry_run_stage_can_be_walked_and_rebuilt_without_mutating_source(tmp_path: Path) -> None:
    root, stage = tmp_path / "source", tmp_path / "stage"
    (root / "tabular").mkdir(parents=True)
    index = Path("tabular/_tabular_cluster_index.parquet")
    data = Path("tabular/votes.parquet")
    for rel in (index, data):
        (root / rel).write_bytes(b"original")
    publish._stage_dry_run_silver_tree(root, stage)
    assert not (stage / data).is_symlink()
    assert (stage / data).read_bytes() == b"original"
    assert publish.shard_oversized_parquets(stage)["sharded_source_count"] == 0
    (stage / index).write_bytes(b"rebuilt")
    (stage / data).unlink()
    assert all((root / rel).read_bytes() == b"original" for rel in (index, data))


@pytest.mark.parametrize("target", ["missing", "inside"])
def test_links_are_forbidden_even_when_dangling_or_contained(tmp_path: Path, target: str) -> None:
    (tmp_path / "inside").write_bytes(b"unused")
    (tmp_path / "receipt.sha256.json").symlink_to(tmp_path / target)
    with pytest.raises(ValueError, match="symlink") as error:
        build_raw_invalid_inventory.scan_silver_outputs(None, tmp_path)
    _assert_redacted(str(error.value), tmp_path)


def test_audit_cli_rejects_link_without_printing_a_local_traceback(tmp_path: Path) -> None:
    root = tmp_path / "input" / "silver"
    _plant_link(root, "tabular/votes.parquet", "parent")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            audit_silver_outputs.__name__,
            "--silver-root",
            str(root),
            "--out",
            str(tmp_path / "audit.json"),
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1 and "symlink" in result.stderr
    output = result.stderr + result.stdout
    _assert_redacted(output, tmp_path)
    assert "Traceback" not in output and str(Path.home()) not in output


@pytest.mark.parametrize("kind", ["file", "parent"])
def test_catalog_rejects_link_before_reading_parquet(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "input" / "silver"
    _plant_link(root, "enr/votes.parquet", kind)
    schema = tmp_path / "schema.parquet"
    pq.write_table(pa.table({"route": ["json_enr"]}), schema)
    with pytest.raises(ValueError, match="symlink") as error:
        publish.build_final_silver_catalog(root, schema_catalog_path=schema, audit_receipt={})
    _assert_redacted(str(error.value), tmp_path)


def test_dry_run_sharding_keeps_source_and_receipt_intact(tmp_path: Path) -> None:
    root, stage = tmp_path / "source", tmp_path / "stage"
    root.mkdir()
    source = root / "results.parquet"
    receipt = root / "results.parquet.sha256.json"
    pq.write_table(pa.table({"votes": range(2000)}), source, compression=None)
    receipt.write_text('{"rows": 2000}', encoding="utf-8")
    before = source.read_bytes(), receipt.read_bytes()
    publish._stage_dry_run_silver_tree(root, stage)
    report = publish.shard_oversized_parquets(stage, max_bytes=8192, target_bytes=4096)
    assert report["sharded_source_count"] == 1
    shards = sorted(stage.glob("*.parquet"))
    assert len(shards) == report["total_shards_written"] > 1
    assert [v for p in shards for v in pq.read_table(p)["votes"].to_pylist()] == list(range(2000))
    assert (source.read_bytes(), receipt.read_bytes()) == before
    assert sorted(root.iterdir()) == [source, receipt]
