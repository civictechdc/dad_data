"""Regression tests for CA SWDB ``_shp.zip``, CP850 fallback, and DuckDB Fallback 3."""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

import r2_silver_intake.cli._runner_common as _runner_common
from r2_silver_intake.cli._runner_common import CsvStreamResult, duckdb_stream_csv_to_parquet
from r2_silver_intake.cli.normalize_r2_chunked import classify_chunked_archive
import r2_silver_intake.cli.normalize_r2_private_enclave as npe
from r2_silver_intake.cli.normalize_r2_private_enclave import (
    _decode_mixed_line_utf8_cp1252,
    _duckdb_private_csv_to_parquet,
)


@pytest.mark.parametrize(
    "key",
    [
        "raw/gis/ca_swdb/mprec_state_p26_v01_shp.zip",
        "raw/gis/ca_swdb/mprec_state_s25_v01_shp.zip",
        "raw/gis/ca_swdb/srprec_state_p26_v01_shp.zip",
        "raw/gis/ca_swdb/srprec_state_s25_v01_shp.zip",
        "mprec_state_p26_v01_shp.zip",
        "mprec_state_s25_v01_shp.zip",
        "srprec_state_p26_v01_shp.zip",
        "srprec_state_s25_v01_shp.zip",
    ],
)
def test_classify_chunked_archive_ca_swdb_underscore_shp_zip(key: str) -> None:
    """CA SWDB ``_shp.zip`` archives classify as ``gis`` instead of ``other``."""
    assert classify_chunked_archive(key) == "gis"


@pytest.mark.parametrize(
    ("raw_line", "expected"),
    [
        (b"M\x81ller\n", "Müller\n"),
        (b"F\x8dd\n", "Fìd\n"),
        (b"\x8fsa\n", "Åsa\n"),
        (b"\x90lodie\n", "Élodie\n"),
        (b"\x9dresund\n", "Øresund\n"),
        ("García,Peña,José\n".encode("utf-8"), "García,Peña,José\n"),
        (b"O\x92Brien,Pe\xf1a,Jos\xe9\n", "O\u2019Brien,Peña,José\n"),
    ],
)
def test_decode_mixed_line_utf8_cp1252_recovers_cp850_without_fffd(
    raw_line: bytes, expected: str
) -> None:
    """Mixed line decoder preserves UTF-8 and CP1252 and recovers undefined CP1252 via CP850."""
    decoded = _decode_mixed_line_utf8_cp1252(raw_line)
    assert decoded == expected
    assert "\ufffd" not in decoded


def test_duckdb_private_csv_fallback3_dispatch_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallback 3 calls ``duckdb_stream_csv_to_parquet(..., strict_mode=False)`` and cleans up."""
    monkeypatch.setattr(npe, "resolve_override", lambda _rk: None)
    monkeypatch.setattr(_runner_common, "resolve_override", lambda _rk: None)

    ragged_csv = tmp_path / "ragged_fb3.csv"
    ragged_csv.write_text(
        "county,site,note\nWake,Central Hall,ok\nBAD_ROW_ONLY_TWO,oops\n",
        encoding="utf-8",
    )
    out_pq = tmp_path / "ragged_fb3.parquet"
    calls: list[tuple[str, dict[str, object]]] = []
    expected_result = CsvStreamResult(
        silver_rows=2,
        bad_rows=0,
        header_rows=1,
        banner_rows=0,
        raw_rows=2,
        columns=["county", "site", "note"],
        bad_rows_allowed=0,
    )

    def _succeed_on_strict_false(src: Path, out: Path, **kwargs: object) -> CsvStreamResult:
        calls.append((src.name, dict(kwargs)))
        if kwargs.get("strict_mode") is False:
            return expected_result
        raise RuntimeError("simulated_strict_parse_failure")

    with patch.object(npe, "duckdb_stream_csv_to_parquet", side_effect=_succeed_on_strict_false):
        result = _duckdb_private_csv_to_parquet(
            ragged_csv,
            out_pq,
            source_r2_key="raw/private/test_fb3_dispatch.csv",
            source_sha256="a" * 64,
            delimiter=",",
            has_header=True,
            tmp_root=tmp_path,
        )

    assert result == expected_result
    assert len(calls) >= 2
    fb3_src_name, fb3_kwargs = calls[-1]
    assert ".strict_rfc4180_" not in fb3_src_name
    assert fb3_src_name.startswith(".transcode_mixed_")
    assert fb3_kwargs["strict_mode"] is False
    assert fb3_kwargs["encoding"] == "utf-8"
    assert fb3_kwargs["visibility"] == "private"
    assert fb3_kwargs["filter_subtotals"] is False

    # Failure with csv_rejects_exceeded in Fallback 3 cleans up out_parquet and re-raises it.
    out_pq.write_bytes(b"stale-partial-parquet")

    def _fail_fb3_rejects(_src: Path, out: Path, **kwargs: object) -> CsvStreamResult:
        if kwargs.get("strict_mode") is False:
            out.write_bytes(b"partial-fb3-output")
            raise ValueError("csv_rejects_exceeded:2>0")
        raise RuntimeError("simulated_strict_parse_failure")

    with (
        patch.object(npe, "duckdb_stream_csv_to_parquet", side_effect=_fail_fb3_rejects),
        pytest.raises(ValueError, match=r"csv_rejects_exceeded:2>0"),
    ):
        _duckdb_private_csv_to_parquet(
            ragged_csv,
            out_pq,
            source_r2_key="raw/private/test_fb3_rejects.csv",
            source_sha256="b" * 64,
            delimiter=",",
            has_header=True,
            tmp_root=tmp_path,
        )
    assert not out_pq.exists()

    # RuntimeError in Fallback 3 cleans up out_parquet and preserves csv_rejects_exceeded.
    out_pq.write_bytes(b"stale-partial-parquet")

    def _fail_fb3_runtime(_src: Path, out: Path, **kwargs: object) -> CsvStreamResult:
        if kwargs.get("strict_mode") is False:
            out.write_bytes(b"partial-fb3-output")
            raise RuntimeError("simulated_fb3_runtime_error")
        raise RuntimeError("simulated_strict_parse_failure")

    with (
        patch.object(npe, "duckdb_stream_csv_to_parquet", side_effect=_fail_fb3_runtime),
        pytest.raises(ValueError, match=r"csv_rejects_exceeded:1>0"),
    ):
        _duckdb_private_csv_to_parquet(
            ragged_csv,
            out_pq,
            source_r2_key="raw/private/test_fb3_runtime.csv",
            source_sha256="c" * 64,
            delimiter=",",
            has_header=True,
            tmp_root=tmp_path,
        )
    assert not out_pq.exists()

    # When W1's strict_mode parameter is present, also run real unmocked DuckDB end-to-end checks.
    if "strict_mode" in inspect.signature(duckdb_stream_csv_to_parquet).parameters:
        mixed_csv = tmp_path / "mixed_cp850_unescaped_quote.csv"
        mixed_csv.write_bytes(
            b"county,site,note\n"
            + "Wake,García Hall,ok\n".encode("utf-8")
            + b'Cumberland,"JOHN DOVE "J.D." PONE, SR. RECREATION CENTER",ok\n'
            + b"Durham,M\x81ller Center,ok\n"
        )
        real_out_pq = tmp_path / "mixed_cp850_unescaped_quote.parquet"
        real_res = _duckdb_private_csv_to_parquet(
            mixed_csv,
            real_out_pq,
            source_r2_key="raw/private/test_fb3_real_mixed.csv",
            source_sha256="d" * 64,
            delimiter=",",
            has_header=True,
            tmp_root=tmp_path,
        )
        assert real_res.silver_rows == 3
        assert real_res.bad_rows == 0
        df = pd.read_parquet(real_out_pq)
        assert len(df) == 3
        sites = set(df["site"].astype(str))
        assert "García Hall" in sites
        assert 'JOHN DOVE "J.D." PONE, SR. RECREATION CENTER' in sites
        assert "Müller Center" in sites
        assert all("\ufffd" not in s for s in sites)

        # Negative control: genuinely ragged row must still fail closed with no output parquet.
        neg_out_pq = tmp_path / "ragged_real_neg.parquet"
        with pytest.raises(ValueError, match=r"csv_rejects_exceeded:"):
            _duckdb_private_csv_to_parquet(
                ragged_csv,
                neg_out_pq,
                source_r2_key="raw/private/test_fb3_real_neg.csv",
                source_sha256="e" * 64,
                delimiter=",",
                has_header=True,
                tmp_root=tmp_path,
            )
        assert not neg_out_pq.exists()
