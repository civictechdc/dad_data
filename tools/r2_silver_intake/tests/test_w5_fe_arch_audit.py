"""Tests for W5-FE-Arch-Audit: DRA2020 adjacency-graph melt & extreme-wide singleton gate."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
import zipfile

import pandas as pd

from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.intake.adapters.archive_unpacker import (
    _is_adjacency_graph_dict,
    unpack_json_zip,
)


def _write_receipt_v2(pq_path: Path, *, source_r2_key: str) -> None:
    sha = hashlib.sha256(pq_path.read_bytes()).hexdigest()
    receipt = {
        "receipt_version": "silver_receipt.v2",
        "adapter_id": "archive_unpacker_test",
        "parser_version": "1.0.0",
        "source_urls": ["https://example.org/test.zip"],
        "raw_sha256": {source_r2_key: sha},
        "output_sha256": sha,
    }
    rec_path = pq_path.with_suffix(".sha256.json")
    rec_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


def test_is_adjacency_graph_dict_boundaries() -> None:
    assert _is_adjacency_graph_dict({str(i): [i + 1, str(i + 2)] for i in range(50)}) is True
    # Empty lists count as valid adjacency lists.
    assert _is_adjacency_graph_dict({str(i): [] for i in range(50)}) is True
    # Fewer than 50 keys -> False.
    assert _is_adjacency_graph_dict({str(i): [i + 1] for i in range(49)}) is False
    # Exactly 84% valid (42/50) -> False; 86% valid (43/50) -> True.
    mixed_84 = {str(i): ([i + 1] if i < 42 else {"nested": 1}) for i in range(50)}
    mixed_86 = {str(i): ([i + 1] if i < 43 else {"nested": 1}) for i in range(50)}
    assert _is_adjacency_graph_dict(mixed_84) is False
    assert _is_adjacency_graph_dict(mixed_86) is True
    # Booleans inside list samples are excluded even though bool subclasses int.
    bool_graph = {str(i): [True, False] for i in range(50)}
    assert _is_adjacency_graph_dict(bool_graph) is False
    # Non-dicts -> False.
    assert _is_adjacency_graph_dict([[1, 2]] * 60) is False


def test_unpack_json_zip_melts_dra2020_adjacency_graph_and_passes_audit(tmp_path: Path) -> None:
    graph = {str(i): ([] if i == 99 else [i + 1, str((i + 2) % 100)]) for i in range(100)}
    zpath = tmp_path / "dra2020_adj.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("dra2020/rollcall/adjacency.json", json.dumps(graph))

    source_r2_key = "raw/test/dra2020_adj.zip"
    res = unpack_json_zip(zpath, source_r2_key=source_r2_key, source_sha256="a" * 64)

    assert res["bills_df"].empty
    assert res["rollcalls_df"].empty
    other_df = res["other_df"]
    assert len(other_df) == 100
    assert {"_source_member", "node_id", "neighbor_count", "neighbors_json"}.issubset(
        other_df.columns
    )
    assert set(other_df["_source_member"]) == {"dra2020/rollcall/adjacency.json"}
    assert other_df.loc[other_df["node_id"] == "99", "neighbor_count"].iloc[0] == "0"
    assert json.loads(other_df.loc[other_df["node_id"] == "0", "neighbors_json"].iloc[0]) == [
        1,
        "2",
    ]
    assert json.loads(other_df.loc[other_df["node_id"] == "99", "neighbors_json"].iloc[0]) == []

    silver_root = tmp_path / "silver" / "v1"
    tab_dir = silver_root / "tabular"
    tab_dir.mkdir(parents=True)
    pq_path = tab_dir / "arch_tab_dra2020_adj__other.parquet"
    other_df.to_parquet(pq_path, index=False)
    _write_receipt_v2(pq_path, source_r2_key=source_r2_key)

    audit = audit_silver_directory(silver_root, sample_size=10, seed=42, workers=1)
    assert not [
        f for f in audit["p0_failures"] if f.get("gate") == "tabular_extreme_wide_singleton"
    ]
    assert audit["p0_failure_count"] == 0
    assert audit["verdict"] == "PASS"


def test_unpack_json_zip_adjacency_graph_atomic_ssn_block(tmp_path: Path) -> None:
    graph = {str(i): [str(i + 1)] for i in range(60)}
    graph["59"] = ["123-45-6789"]
    zpath = tmp_path / "dra2020_ssn.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("dra2020/adj_ssn.json", json.dumps(graph))

    res = unpack_json_zip(zpath, source_r2_key="raw/test/dra2020_ssn.zip", source_sha256="b" * 64)
    assert res["other_df"].empty
    assert res["pii_blocked_members"] == ["dra2020/adj_ssn.json"]
    assert any(
        s["member"] == "dra2020/adj_ssn.json" and s["reason"] == "pii_ssn_value_gate"
        for s in res["skipped_members"]
    )


def test_unpack_json_zip_small_dict_stays_flattened(tmp_path: Path) -> None:
    small_dict = {f"node_{i}": [i + 1] for i in range(10)}
    zpath = tmp_path / "small_dict.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("meta/small.json", json.dumps(small_dict))

    res = unpack_json_zip(zpath, source_r2_key="raw/test/small_dict.zip", source_sha256="c" * 64)
    df = res["other_df"]
    assert len(df) == 1
    assert "node_id" not in df.columns
    assert "neighbors_json" not in df.columns
    assert set(small_dict.keys()).issubset(df.columns)


def test_audit_silver_directory_flags_extreme_wide_singleton_quickly(tmp_path: Path) -> None:
    silver_root = tmp_path / "silver" / "v1"
    tab_dir = silver_root / "tabular"
    tab_dir.mkdir(parents=True)
    wide_data = {f"vertex_{i}": ["1"] for i in range(600)}
    wide_data["_source_r2_key"] = ["raw/test/wide.zip"]
    wide_data["_source_sha256"] = ["d" * 64]
    pq_path = tab_dir / "arch_tab_wide__other.parquet"
    pd.DataFrame(wide_data).to_parquet(pq_path, index=False)
    _write_receipt_v2(pq_path, source_r2_key="raw/test/wide.zip")

    t0 = time.monotonic()
    audit = audit_silver_directory(silver_root, sample_size=10, seed=42, workers=1)
    elapsed = time.monotonic() - t0

    assert elapsed < 10.0
    wide_hits = [
        f for f in audit["p0_failures"] if f.get("gate") == "tabular_extreme_wide_singleton"
    ]
    assert len(wide_hits) == 1
    assert wide_hits[0]["col_count"] == 600
    assert wide_hits[0]["file"].endswith("arch_tab_wide__other.parquet")
    assert audit["verdict"] == "FAIL"
