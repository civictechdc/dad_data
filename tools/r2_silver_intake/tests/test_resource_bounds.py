"""Planted negative-control & resource-bound tests for sedi8dd-zg6q."""

from __future__ import annotations

import bz2
import gzip
import hashlib
from pathlib import Path
import re

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.normalize_r2_private_enclave import _decode_private_text_bytes
from r2_silver_intake.cli.silver_gold_rollup_gates import (
    RollupGateError,
    validate_rollups_and_gates,
)
from r2_silver_intake.cli.silver_gold_rollup_guards import (
    validate_gate_06_k11_and_complementary_suppression,
)
from r2_silver_intake.cli.silver_gold_rollup_io import _configure_duckdb
from r2_silver_intake.cli.silver_gold_rollup_schemas import TABLE_SPECS
from r2_silver_intake.compression_utils import CorruptCompressedStreamError, decompress_member_bytes
from r2_silver_intake.intake.adapters.geojson import validate_and_repair_geojson_geometries_duckdb
from r2_silver_intake.intake.adapters.json_structured import _decompress_and_decode
from r2_silver_intake.io_utils import (
    bounded_duckdb_pragmas,
    file_sha256,
    iter_table_rows,
    open_bounded_duckdb,
)


def test_open_bounded_duckdb_applies_live_limits_and_cleans_spill_dir(tmp_path: Path) -> None:
    """Live DuckDB connection enforces memory_limit, temp_directory, and spill-dir cleanup."""
    spill_dir_seen: Path | None = None
    with open_bounded_duckdb(
        memory_limit="512MB",
        threads=1,
        max_temp_directory_size="2GB",
        preserve_insertion_order=True,
        spill_prefix="test_bounds_",
        spill_parent=tmp_path,
    ) as con:
        mem, thr, tdir, max_tmp, preserve = con.execute(
            "SELECT "
            "current_setting('memory_limit'), "
            "current_setting('threads'), "
            "current_setting('temp_directory'), "
            "current_setting('max_temp_directory_size'), "
            "current_setting('preserve_insertion_order')"
        ).fetchone()
        spill_dir_seen = Path(str(tdir))
        assert spill_dir_seen.is_dir()
        assert spill_dir_seen.parent.resolve() == tmp_path.resolve()
        assert "MiB" in str(mem) or "MB" in str(mem)
        assert int(thr) == 1
        assert "GiB" in str(max_tmp) or "GB" in str(max_tmp)
        assert preserve is True

    assert spill_dir_seen is not None
    assert not spill_dir_seen.exists()

    # Error-path cleanup: spill directory is still removed if the body raises.
    err_spill: Path | None = None
    with pytest.raises(RuntimeError, match="boom"):
        with open_bounded_duckdb(
            memory_limit="512MB",
            threads=1,
            spill_prefix="test_bounds_err_",
            spill_parent=tmp_path,
        ) as con:
            tdir = con.execute("SELECT current_setting('temp_directory')").fetchone()[0]
            err_spill = Path(str(tdir))
            assert err_spill.is_dir()
            raise RuntimeError("boom")
    assert err_spill is not None
    assert not err_spill.exists()


def test_bounded_duckdb_pragmas_quotes_special_temp_paths(tmp_path: Path) -> None:
    """Single-quote escaping in temp_directory executes cleanly on real DuckDB."""
    quoted_dir = tmp_path / "o'brien_spill"
    quoted_dir.mkdir()
    sql = bounded_duckdb_pragmas(
        memory_limit="512MB",
        threads=1,
        temp_directory=quoted_dir,
        max_temp_directory_size="2GB",
        preserve_insertion_order=False,
    )
    con = duckdb.connect(":memory:")
    try:
        con.execute(sql)
        tdir, preserve = con.execute(
            "SELECT current_setting('temp_directory'), current_setting('preserve_insertion_order')"
        ).fetchone()
        assert Path(str(tdir)).resolve() == quoted_dir.resolve()
        assert preserve is False
    finally:
        con.close()


def test_rollup_configure_duckdb_applies_memory_and_temp_bounds(tmp_path: Path) -> None:
    """Silver-to-Gold _configure_duckdb sets explicit RAM, thread=1, and spill ceilings."""
    spill_dir = tmp_path / "rollup_spill"
    spill_dir.mkdir()
    con = duckdb.connect(":memory:")
    try:
        _configure_duckdb(
            con,
            memory_limit="512MB",
            temp_directory=spill_dir,
            max_temp_directory_size="2GB",
        )
        mem, thr, tdir, max_tmp, preserve = con.execute(
            "SELECT "
            "current_setting('memory_limit'), "
            "current_setting('threads'), "
            "current_setting('temp_directory'), "
            "current_setting('max_temp_directory_size'), "
            "current_setting('preserve_insertion_order')"
        ).fetchone()
        assert "MiB" in str(mem) or "MB" in str(mem)
        assert int(thr) == 1
        assert Path(str(tdir)).resolve() == spill_dir.resolve()
        assert "GiB" in str(max_tmp) or "GB" in str(max_tmp)
        assert preserve is True
    finally:
        con.close()


def test_iter_table_rows_streams_multi_batch_and_chunked_tables() -> None:
    """Bounded RecordBatch row iteration matches full-table output across chunked arrays."""
    tbl = pa.table(
        {
            "id": pa.chunked_array([[1, 2, 3], [4, 5], [6, 7, 8, 9, 10, 11]], type=pa.int64()),
            "label": pa.chunked_array(
                [["a", "b", "c"], ["d", None], ["f", "g", "h", "i", "j", "k"]],
                type=pa.string(),
            ),
        }
    )
    streamed = list(iter_table_rows(tbl, batch_size=3))
    assert streamed == tbl.to_pylist()

    empty_tbl = pa.table({"id": pa.array([], type=pa.int64())})
    assert list(iter_table_rows(empty_tbl, batch_size=2)) == []


def test_file_sha256_streams_multi_chunk_and_empty_files(tmp_path: Path) -> None:
    """Streaming file_sha256 matches hashlib.sha256 on multi-chunk and empty files."""
    payload = (b"dad_data_streaming_hash_chunk_" * 15_000) + b"tail"
    assert len(payload) > 256 * 1024
    multi = tmp_path / "multi_chunk.bin"
    multi.write_bytes(payload)
    assert file_sha256(multi) == hashlib.sha256(payload).hexdigest()

    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    assert file_sha256(empty) == hashlib.sha256(b"").hexdigest()


def test_bounded_decompression_guards_callers_against_corrupt_and_bomb_streams() -> None:
    """Callers reject corrupt/oversized compressed payloads while decoding valid ones."""
    valid_json = b'{"county": "Arlington", "votes": 42}'
    assert _decompress_and_decode(gzip.compress(valid_json)) == valid_json.decode("utf-8")
    assert _decode_private_text_bytes(bz2.compress(valid_json)) == valid_json.decode("utf-8")

    with pytest.raises(CorruptCompressedStreamError):
        _decompress_and_decode(b"\x1f\x8b\x08\x00corrupt_gzip_tail")
    with pytest.raises(CorruptCompressedStreamError):
        _decode_private_text_bytes(b"BZh91AY&SYtruncated")

    bomb_bz2 = bz2.compress(b"\x00" * (2 * 1024 * 1024))
    assert len(bomb_bz2) < 10_000
    with pytest.raises(CorruptCompressedStreamError, match="decompressed_size_exceeds_limit"):
        decompress_member_bytes(bomb_bz2, max_bytes=1_048_576)


def test_validate_and_repair_geojson_uses_bounded_duckdb_cleanly() -> None:
    """GeoJSON DuckDB spatial repair works under bounded DuckDB without regressions."""
    pt = {"type": "Point", "coordinates": [-77.0365, 38.8977]}
    repaired, stats = validate_and_repair_geojson_geometries_duckdb([pt], memory_limit="512MB")
    assert len(repaired) == 1
    assert repaired[0]["type"] == "Point"
    assert stats["unrepairable_count"] == 0


def test_validate_rollups_and_gates_reports_schema_mismatch_without_keyerror(
    tmp_path: Path,
) -> None:
    """Schema-mismatched rollup Parquets raise structured RollupGateError, never KeyError."""
    bad_tbl = pa.table({"only_col": ["x"]})
    for _tname, fname, _schema, _pk in TABLE_SPECS:
        pq.write_table(bad_tbl, tmp_path / fname)

    with pytest.raises(RollupGateError) as exc_info:
        validate_rollups_and_gates(tmp_path, manifest={"artifacts": []}, build_metrics={})
    gates = exc_info.value.gates_report
    assert gates["gate_01_schema_and_pks"]["passed"] is False
    assert gates["gate_03_trust_and_non_pooling"]["passed"] is False
    assert gates["gate_04_no_fake_zero_residual"]["passed"] is False
    assert gates["gate_06_k11_and_complementary_suppression"]["passed"] is False
    assert gates["gate_07_reconciliation_and_no_eavs_fanout"]["passed"] is False
    assert gates["gate_08_enr_no_double_count_and_cert"]["passed"] is False

    g6_errs = validate_gate_06_k11_and_complementary_suppression(bad_tbl, bad_tbl)
    assert any("ballot_method table missing required columns" in e for e in g6_errs)
    assert any("forensics table missing required columns" in e for e in g6_errs)


def test_no_raw_unbounded_decompress_or_whole_file_hash_regressions() -> None:
    """Package-wide static guard: zero raw gzip/bz2.decompress or raw_path.read_bytes() hashes."""
    pkg_root = Path(__file__).resolve().parents[1] / "r2_silver_intake"
    raw_decomp_re = re.compile(r"\b(?:gzip|bz2)\.decompress\s*\(")
    raw_hash_re = re.compile(r"hashlib\.sha256\s*\(\s*raw_path\.read_bytes\s*\(\s*\)\s*\)")

    offenders: list[str] = []
    for py_path in sorted(pkg_root.rglob("*.py")):
        rel = py_path.relative_to(pkg_root)
        text = py_path.read_text(encoding="utf-8")
        if raw_decomp_re.search(text):
            offenders.append(f"raw_decompress:{rel}")
        if raw_hash_re.search(text):
            offenders.append(f"raw_read_bytes_hash:{rel}")
    assert offenders == []
