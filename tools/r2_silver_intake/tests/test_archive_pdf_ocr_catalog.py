"""Fail-closed schema_catalog tests for ``normalize_r2_archive_pdfs_ocr``."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from test_archive_pdf_ocr_hardening import (
    _clean_ocr_shim,
    _FakeR2,
    _make_summary_row,
    _write_minimal_text_pdf,
)

from r2_silver_intake.cli._archive_pdf_ocr_checkpoint import archive_checkpoint_paths
from r2_silver_intake.cli._pdf_ocr_selection import SCHEMA_CATALOG_R2_KEY
from r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr import main, run_archive_pdfs_ocr
from r2_silver_intake.intake.adapters.pdf_ocr import PDF_DOCUMENT_SUMMARY_COLUMNS
from r2_silver_intake.intake.path_safety import UnsafePathError
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE


def test_archive_pdf_ocr_fails_closed_on_missing_empty_symlink_catalog_and_blocks_denied(
    tmp_path: Path,
) -> None:
    """Public archive PDF OCR must never silently fall back to an empty schema_catalog."""
    pdf_ok = _write_minimal_text_pdf([["Clean Report"]], tmp_path / "clean.pdf")
    clean_key = "raw/co/clean.pdf"
    denied_key = "raw/co/denied_roster.pdf"
    pii_key = "raw/co/pii_route.pdf"
    sum_df = pd.DataFrame(
        [
            _make_summary_row(clean_key, sha256="a" * 64),
            _make_summary_row(denied_key, sha256="b" * 64),
            _make_summary_row(pii_key, sha256="c" * 64),
        ],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )
    sum_pq = tmp_path / "sum.parquet"
    sum_df.to_parquet(sum_pq, index=False)
    shim = _clean_ocr_shim(tmp_path / "cat_ocr.py")
    out_dir = tmp_path / "cat_out"

    # Pre-existing checkpoint/shard must survive failed resume=False catalog validation.
    out_dir.mkdir(parents=True)
    ckpt_path, shard_dir = archive_checkpoint_paths(out_dir, "s.parquet")
    shard_dir.mkdir(parents=True)
    ckpt_path.write_text('{"keep": true}\n', encoding="utf-8")
    sentinel_shard = shard_dir / "sum_b00001.parquet"
    sentinel_shard.write_bytes(b"sentinel")

    # 1. Programmatic None / missing client / empty dict fail closed.
    with pytest.raises(ValueError, match="--schema-catalog"):
        run_archive_pdfs_ocr(
            sum_df,
            out_dir=out_dir,
            summary_filename="s.parquet",
            tables_filename="t.parquet",
            client=None,
            engine="fast-ocr",
            fast_ocr_bin=shim,
            min_free_gib=0.01,
        )
    with pytest.raises(ValueError, match="non-empty"):
        run_archive_pdfs_ocr(
            sum_df,
            out_dir=out_dir,
            summary_filename="s.parquet",
            tables_filename="t.parquet",
            client=None,
            source_catalog={},
            engine="fast-ocr",
            fast_ocr_bin=shim,
            min_free_gib=0.01,
        )

    # 2. CLI rejects missing, empty, bad-schema, and symlink --schema-catalog fail-closed.
    empty_pq = tmp_path / "empty_schema.parquet"
    pd.DataFrame(columns=["r2_key", "license_class", "route", "quarantine_reason"]).to_parquet(
        empty_pq, index=False
    )
    bad_cols_pq = tmp_path / "bad_cols.parquet"
    pd.DataFrame([{"r2_key": clean_key, "extra": 1}]).to_parquet(bad_cols_pq, index=False)
    valid_pq = tmp_path / "valid_schema.parquet"
    pd.DataFrame(
        [
            {
                "r2_key": clean_key,
                "license_class": "public_domain_state",
                "route": "pdf_needs_ocr",
                "quarantine_reason": "ocr_required",
                "pii_columns_json": "[]",
            },
            {
                "r2_key": denied_key,
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "route": "pdf_needs_ocr",
                "quarantine_reason": "",
                "pii_columns_json": "[]",
            },
            {
                "r2_key": pii_key,
                "license_class": "public_domain_state",
                "route": "quarantine_pii_restricted",
                "quarantine_reason": "ocr_required",
                "pii_columns_json": "[]",
            },
        ]
    ).to_parquet(valid_pq, index=False)
    sym_pq = tmp_path / "symlink_schema.parquet"
    sym_pq.symlink_to(valid_pq)

    base_argv = [
        "--pdf-summary-parquet",
        str(sum_pq),
        "--out-dir",
        str(out_dir),
        "--summary-filename",
        "s.parquet",
        "--tables-filename",
        "t.parquet",
        "--out-catalog",
        str(tmp_path / "cat.json"),
        "--engine",
        "fast-ocr",
        "--fast-ocr-bin",
        str(shim),
        "--min-free-gib",
        "0.01",
    ]
    with pytest.raises(FileNotFoundError, match="schema_catalog not found"):
        main([*base_argv, "--schema-catalog", str(tmp_path / "missing.parquet")])
    with pytest.raises(ValueError, match="is empty"):
        main([*base_argv, "--schema-catalog", str(empty_pq)])
    with pytest.raises(ValueError, match="missing required schema_catalog columns"):
        main([*base_argv, "--schema-catalog", str(bad_cols_pq)])
    with pytest.raises(UnsafePathError, match="symlink"):
        main([*base_argv, "--schema-catalog", str(sym_pq)])
    assert ckpt_path.read_text(encoding="utf-8") == '{"keep": true}\n'
    assert sentinel_shard.read_bytes() == b"sentinel"

    # 3. R2 fallback loads manifests/schema_catalog.parquet, allows clean, blocks denied/PII.
    r2_ok = _FakeR2({SCHEMA_CATALOG_R2_KEY: valid_pq.read_bytes(), clean_key: pdf_ok.read_bytes()})
    cat = run_archive_pdfs_ocr(
        sum_df,
        out_dir=out_dir,
        summary_filename="s.parquet",
        tables_filename="t.parquet",
        client=r2_ok,  # type: ignore[arg-type]
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        min_free_gib=0.01,
    )
    assert r2_ok.downloaded == [SCHEMA_CATALOG_R2_KEY, clean_key]
    assert cat["summary"]["total_silver_documents"] == 1
    assert denied_key not in r2_ok.downloaded
    assert pii_key not in r2_ok.downloaded
    assert pii_key in cat["pii_blocked_keys"]
    skipped = {item["r2_key"]: item["reason"] for item in cat["pre_skipped"]}
    assert skipped[denied_key] == "restricted_license"
    assert skipped[pii_key] == "ring1_enclave_permanent"
