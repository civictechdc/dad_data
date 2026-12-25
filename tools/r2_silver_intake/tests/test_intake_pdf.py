"""Unit tests for Wave 3B selective official PDF layout-table & OCR-queue adapter."""

from __future__ import annotations

import json
from pathlib import Path

from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    PdfExtractionResult,
    infer_pdf_doc_category,
    parse_layout_table_rows,
    pdf_results_to_frames,
)
from r2_silver_intake.intake.writers import write_silver_parquet


def test_parse_layout_table_rows_extracts_numbers_and_flags_subtotals() -> None:
    pages = [
        (
            "2024 Post-Election Risk-Limiting Audit Summary\n"
            "Page 1 of 2\n"
            "County                Ballots Audited    Machine Votes    Hand Count    Variance\n"
            "Adams County                    1,250            1,248         1,248          0\n"
            "Boulder County                  3,400            3,399         3,400          1\n"
            "Statewide Total                 4,650            4,647         4,648          1\n"
        )
    ]
    cat = infer_pdf_doc_category("raw/co/rla_2024_audit.pdf", pages[0])
    assert cat == "post_election_audit"

    rows = parse_layout_table_rows(
        pages,
        source_r2_key="raw/co/rla_2024_audit.pdf",
        source_sha256="a" * 64,
        source_group="tier18_greedy_audits",
        doc_category=cat,
    )
    assert len(rows) == 3
    assert rows[0]["label_col"] == "Adams County"
    assert json.loads(rows[0]["numeric_values_json"]) == [1250.0, 1248.0, 1248.0, 0.0]
    assert rows[0]["is_subtotal_row"] is False
    assert rows[2]["label_col"] == "Statewide Total"
    assert rows[2]["is_subtotal_row"] is True


def test_pdf_results_to_frames_and_silver_write(tmp_path: Path) -> None:
    res_text = PdfExtractionResult(
        summary={
            "source_r2_key": "raw/co/rla_2024_audit.pdf",
            "source_sha256": "a" * 64,
            "source_group": "tier18_greedy_audits",
            "source_trust": "official_or_primary",
            "doc_category": "post_election_audit",
            "page_count": 2,
            "extracted_pages": 2,
            "mean_chars_per_page": 620.5,
            "needs_ocr": False,
            "pii_flagged": False,
            "detected_years_json": '["2024"]',
            "table_rows_extracted": 1,
            "title_preview": "2024 Post-Election RLA Summary",
            "extractor_tool": "poppler-pdftotext-layout",
        },
        table_rows=[
            {
                "source_r2_key": "raw/co/rla_2024_audit.pdf",
                "source_sha256": "a" * 64,
                "source_group": "tier18_greedy_audits",
                "source_trust": "official_or_primary",
                "doc_category": "post_election_audit",
                "page_num": 1,
                "row_index": 1,
                "label_col": "Adams County",
                "cells_json": '["Adams County", "1,250"]',
                "numeric_values_json": "[1250.0]",
                "is_subtotal_row": False,
            }
        ],
        needs_ocr=False,
        pii_flagged=False,
    )
    res_scan = PdfExtractionResult(
        summary={
            "source_r2_key": "raw/ma/ma_pelham_cvr.pdf",
            "source_sha256": "b" * 64,
            "source_group": "tier4_serp_ma",
            "source_trust": "official_or_primary",
            "doc_category": "official_election_pdf",
            "page_count": 14,
            "extracted_pages": 14,
            "mean_chars_per_page": 0.0,
            "needs_ocr": True,
            "pii_flagged": False,
            "detected_years_json": "[]",
            "table_rows_extracted": 0,
            "title_preview": "",
            "extractor_tool": "poppler-pdftotext-layout",
        },
        table_rows=[],
        needs_ocr=True,
        pii_flagged=False,
    )
    df_sum, df_rows = pdf_results_to_frames([res_text, res_scan])
    assert len(df_sum) == 2
    assert int(df_sum["needs_ocr"].sum()) == 1
    assert len(df_rows) == 1

    pq_sum, _ = write_silver_parquet(
        df_sum,
        tmp_path / "pdf_document_summary.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/rla_2024_audit.pdf"],
    )
    pq_rows, _ = write_silver_parquet(
        df_rows,
        tmp_path / "pdf_layout_tables.parquet",
        expected_columns=PDF_TABLE_ROWS_COLUMNS,
        arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        source_urls=["https://example.gov/rla_2024_audit.pdf"],
    )
    assert pq_sum.is_file() and pq_rows.is_file()
