"""Mixed-batch crash-resume regression tests for ``_archive_pdf_ocr_checkpoint``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from r2_silver_intake.cli._archive_pdf_ocr_checkpoint import (
    append_archive_checkpoint_batch,
    archive_checkpoint_paths,
    finalize_archive_silver_pair,
    load_archive_resume_state,
)
from r2_silver_intake.intake.adapters.pdf_ocr import PDF_TABLE_ROWS_COLUMNS


def _row(r2_key: str, *, sha256: str, needs_ocr: bool, table_rows: int = 0) -> dict[str, Any]:
    return {
        "source_r2_key": r2_key,
        "source_sha256": sha256,
        "source_group": "tier4_serp_co",
        "source_trust": "official_or_primary",
        "doc_category": "official_election_pdf",
        "page_count": 1,
        "extracted_pages": 1,
        "mean_chars_per_page": 0.0,
        "needs_ocr": needs_ocr,
        "pii_flagged": False,
        "detected_years_json": "[]",
        "table_rows_extracted": table_rows,
        "title_preview": "",
        "extractor_tool": "poppler-pdftotext-layout",
    }


def _tbl(r2_key: str, sha256: str) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "source_r2_key": r2_key,
                "source_sha256": sha256,
                "source_group": "g",
                "source_trust": "official_or_primary",
                "doc_category": "official_election_pdf",
                "page_num": 1,
                "row_index": 1,
                "label_col": "Adams",
                "cells_json": '["Adams","100"]',
                "numeric_values_json": "[100.0]",
                "is_subtotal_row": False,
            }
        ],
        columns=list(PDF_TABLE_ROWS_COLUMNS),
    )


def test_p1_3_mixed_batch_crash_keeps_summary_and_table_aligned(tmp_path: Path) -> None:
    """Pass 1 must ignore filtered rows so mixed-batch crash leaves zero orphaned table rows."""
    out_dir = tmp_path / "mixed_crash"
    out_dir.mkdir()
    ckpt_path, shard_dir = archive_checkpoint_paths(out_dir, "s.parquet")
    shard_dir.mkdir()
    ka, kb = "raw/co/arch.tar.gz::a.pdf", "raw/co/arch.tar.gz::b.pdf"

    append_archive_checkpoint_batch(
        batch_id="b00001",
        parent_accepted=[
            (_tbl(ka, "1" * 64), _row(ka, sha256="1" * 64, needs_ocr=False, table_rows=1))
        ],
        parent_events=[
            {
                "source_r2_key": ka,
                "source_sha256": "1" * 64,
                "source_etag": "e1",
                "disposition": "complete",
                "truncated": False,
            }
        ],
        shard_dir=shard_dir,
        ckpt_path=ckpt_path,
        ocr_engine="fast-ocr-apple-vision",
        ocr_version="v1",
        dpi=180,
    )
    finalize_archive_silver_pair(
        out_dir=out_dir,
        summary_filename="s.parquet",
        tables_filename="t.parquet",
        bucket="test",
        extractor_tool="fast-ocr-apple-vision",
        parser_version="v1",
        dpi=180,
        max_pages=40,
        private_enclave=False,
        pii_blocked_keys=set(),
        prev_sum_path=None,
        prev_tbl_path=None,
        prior_sum_shards=[],
        prior_tbl_shards=[],
        new_sum_shards=[shard_dir / "sum_b00001.parquet"],
        new_tbl_shards=[shard_dir / "tbl_b00001.parquet"],
        kept_summary_keys=set(),
        shard_dir=shard_dir,
    )

    # Run 2 crashes after writing mixed b00002 (ka needs_ocr_retry + kb complete w/ table).
    shard_dir.mkdir(exist_ok=True)
    append_archive_checkpoint_batch(
        batch_id="b00002",
        parent_accepted=[
            (_tbl(ka, "2" * 64), _row(ka, sha256="2" * 64, needs_ocr=True)),
            (_tbl(kb, "b" * 64), _row(kb, sha256="b" * 64, needs_ocr=False, table_rows=1)),
        ],
        parent_events=[
            {
                "source_r2_key": ka,
                "source_sha256": "2" * 64,
                "source_etag": "e2",
                "disposition": "needs_ocr_retry",
            },
            {
                "source_r2_key": kb,
                "source_sha256": "b" * 64,
                "source_etag": "eb",
                "disposition": "complete",
                "truncated": False,
            },
        ],
        shard_dir=shard_dir,
        ckpt_path=ckpt_path,
        ocr_engine="fast-ocr-apple-vision",
        ocr_version="v1",
        dpi=180,
    )
    rstate = load_archive_resume_state(
        out_dir=out_dir,
        summary_filename="s.parquet",
        tables_filename="t.parquet",
        ocr_engine="fast-ocr-apple-vision",
        ocr_version="v1",
        dpi=180,
        max_pages=40,
        private_enclave=False,
    )
    finalize_archive_silver_pair(
        out_dir=out_dir,
        summary_filename="s.parquet",
        tables_filename="t.parquet",
        bucket="test",
        extractor_tool="fast-ocr-apple-vision",
        parser_version="v1",
        dpi=180,
        max_pages=40,
        private_enclave=False,
        pii_blocked_keys=rstate["pii_blocked"],
        prev_sum_path=rstate["prev_sum_path"],
        prev_tbl_path=rstate["prev_tbl_path"],
        prior_sum_shards=rstate["prior_sum_shards"],
        prior_tbl_shards=rstate["prior_tbl_shards"],
        new_sum_shards=[],
        new_tbl_shards=[],
        kept_summary_keys=rstate["kept_summary_keys"],
        shard_dir=shard_dir,
    )
    s_df = pd.read_parquet(out_dir / "s.parquet")
    t_df = pd.read_parquet(out_dir / "t.parquet")
    assert set(s_df["source_r2_key"]) == set(t_df["source_r2_key"]) == {ka, kb}
    assert s_df.loc[s_df["source_r2_key"] == ka, "source_sha256"].iloc[0] == "1" * 64
    assert t_df.loc[t_df["source_r2_key"] == ka, "source_sha256"].iloc[0] == "1" * 64
