"""Regression tests for CA SWDB ``_shp.zip``, 5-byte CP850 repair, and RFC-4180 Fallback 2."""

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
        (b"\x81\x8d\x8f\x90\x9d\n", "üìÅÉØ\n"),
        (b"O\x92Brien,Pe\xf1a,Ctrl\x81Name\n", "O\u2019Brien,Peña,CtrlüName\n"),
        ("García,Peña,José\n".encode("utf-8"), "García,Peña,José\n"),
        (b"O\x92Brien,Pe\xf1a,Jos\xe9\n", "O\u2019Brien,Peña,José\n"),
    ],
)
def test_decode_mixed_line_utf8_cp1252_recovers_cp850_undef5_without_mojibake(
    raw_line: bytes, expected: str
) -> None:
    """Mixed decoder preserves UTF-8/CP1252 and repairs only the 5 undefined CP1252 bytes."""
    decoded = _decode_mixed_line_utf8_cp1252(raw_line)
    assert decoded == expected
    assert "\ufffd" not in decoded


def test_duckdb_private_csv_fallback2_passes_rfc4180_quoting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallback 2 calls ``duckdb_stream_csv_to_parquet(rfc_csv, ..., rfc4180_quoting=True)``."""
    monkeypatch.setattr(npe, "resolve_override", lambda _rk: None)
    monkeypatch.setattr(_runner_common, "resolve_override", lambda _rk: None)

    sample_csv = tmp_path / "fb2_rfc4180.csv"
    sample_csv.write_text(
        'county,site,note\nWake,Central Hall,ok\nCumberland,"JOHN DOVE ""J.D."" PONE, REC",ok\n',
        encoding="utf-8",
    )
    out_pq = tmp_path / "fb2_rfc4180.parquet"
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

    def _succeed_on_rfc_csv(src: Path, _out: Path, **kwargs: object) -> CsvStreamResult:
        calls.append((src.name, dict(kwargs)))
        if ".strict_rfc4180_" in src.name:
            return expected_result
        raise RuntimeError("simulated_duckdb_sniffer_failure")

    with patch.object(npe, "duckdb_stream_csv_to_parquet", side_effect=_succeed_on_rfc_csv):
        result = _duckdb_private_csv_to_parquet(
            sample_csv,
            out_pq,
            source_r2_key="raw/private/test_fb2_rfc4180.csv",
            source_sha256="a" * 64,
            delimiter=",",
            has_header=True,
            tmp_root=tmp_path,
        )

    assert result == expected_result
    assert len(calls) >= 2
    fb2_src_name, fb2_kwargs = calls[-1]
    assert ".strict_rfc4180_" in fb2_src_name
    assert fb2_kwargs["rfc4180_quoting"] is True
    assert fb2_kwargs["encoding"] == "utf-8"
    assert fb2_kwargs["visibility"] == "private"
    assert fb2_kwargs["filter_subtotals"] is False

    # When W1's rfc4180_quoting parameter is present, run real unmocked DuckDB end-to-end checks.
    if "rfc4180_quoting" in inspect.signature(duckdb_stream_csv_to_parquet).parameters:
        rows = [b"county,site,note\n"]
        rows.extend([f"WAKE,SITE_{i},ok\n".encode("utf-8") for i in range(2500)])
        rows.append(b'Cumberland,"JOHN DOVE ""J.D."" PONE, SR. RECREATION CENTER",ok\n')
        rows.append(b'Harnett,"JOHN DOVE "J.D." PONE SR. RECREATION CENTER",ok\n')
        rows.append(b"Durham,O\x92Brien M\x81ller Center,ok\n")
        mixed_csv = tmp_path / "quote_free_2500_plus_rfc4180_cp850.csv"
        mixed_csv.write_bytes(b"".join(rows))

        real_out_pq = tmp_path / "quote_free_2500_plus_rfc4180_cp850.parquet"
        real_res = _duckdb_private_csv_to_parquet(
            mixed_csv,
            real_out_pq,
            source_r2_key="raw/private/test_fb2_real_rfc4180.csv",
            source_sha256="b" * 64,
            delimiter=",",
            has_header=True,
            tmp_root=tmp_path,
        )
        expected_rows = 2503
        assert real_res.silver_rows == expected_rows
        assert real_res.bad_rows == 0
        df = pd.read_parquet(real_out_pq)
        assert len(df) == expected_rows
        sites = set(df["site"].astype(str))
        assert 'JOHN DOVE "J.D." PONE, SR. RECREATION CENTER' in sites
        assert "O\u2019Brien Müller Center" in sites
        assert all("\ufffd" not in s for s in sites)

        # Negative control: genuinely ragged row must still fail closed with csv_rejects_exceeded.
        ragged_csv = tmp_path / "ragged_real_neg.csv"
        ragged_csv.write_text(
            "county,site,note\nWake,Central Hall,ok\nBAD_ROW_ONLY_TWO,oops\n",
            encoding="utf-8",
        )
        neg_out_pq = tmp_path / "ragged_real_neg.parquet"
        with pytest.raises(ValueError, match=r"csv_rejects_exceeded:1>0"):
            _duckdb_private_csv_to_parquet(
                ragged_csv,
                neg_out_pq,
                source_r2_key="raw/private/test_fb2_real_neg.csv",
                source_sha256="c" * 64,
                delimiter=",",
                has_header=True,
                tmp_root=tmp_path,
            )
        assert not neg_out_pq.exists()
