"""Unit tests for Wave 3B selective official PDF layout-table & OCR-queue adapter."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    PdfExtractionResult,
    _scan_remaining_pdf_pages_for_pii,
    extract_pdf_document,
    infer_pdf_doc_category,
    parse_layout_table_rows,
    pdf_results_to_frames,
    scan_pages_for_pii,
)
from r2_silver_intake.intake.writers import write_silver_parquet


def _write_minimal_text_pdf(pages_lines: list[list[str]], out_pdf: Path) -> Path:
    objs: list[bytes] = [b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"]
    page_obj_nums = [4 + 2 * i for i in range(len(pages_lines))]
    kids = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objs.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(pages_lines)} >>\nendobj\n".encode(
            "ascii"
        )
    )
    objs.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n")
    for i, lines in enumerate(pages_lines):
        pnum, cnum = 4 + 2 * i, 5 + 2 * i
        parts = ["BT", "/F1 11 Tf", "36 740 Td", "18 TL"]
        for li, line in enumerate(lines):
            esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            parts.append(f"({esc}) Tj" if li == 0 else f"T* ({esc}) Tj")
        parts.append("ET")
        stream = "\n".join(parts).encode("latin-1")
        objs.append(
            f"{pnum} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {cnum} 0 R >>\nendobj\n".encode(
                "ascii"
            )
        )
        objs.append(
            f"{cnum} 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        )
    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    out_pdf.write_bytes(buf)
    return out_pdf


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
            "complete": True,
            "truncated": False,
            "pages_total": 2,
            "pages_processed": 2,
            "incomplete_pages": [],
            "timed_out_pages": [],
            "unreadable_pages": [],
            "page_failure_status": "none",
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
            "complete": True,
            "truncated": False,
            "pages_total": 14,
            "pages_processed": 14,
            "incomplete_pages": [],
            "timed_out_pages": [],
            "unreadable_pages": [],
            "page_failure_status": "none",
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


def test_extract_pdf_document_scans_pii_past_preview_and_byte_12000(tmp_path: Path) -> None:
    """PII appearing only on page 5 past byte 12,000 must flag pii_flagged and drop rows."""
    filler_line = "2024 Official Canvass Precinct Summary Verified Aggregate Count " + ("X" * 20)
    # 4 pages * 45 lines * ~85 chars = ~15,300 chars (> 12,000 bytes before page 5).
    clean_pages = [[filler_line for _ in range(45)] for _ in range(4)]
    assert sum(len("\n".join(p)) for p in clean_pages) > 12_000

    pii_pages = clean_pages + [
        ["Voter Roster Continuation", "Name   Date of Birth   Precinct"],
        ["Adams County                    1,250     1,248"],
    ]
    pii_pdf = _write_minimal_text_pdf(pii_pages, tmp_path / "late_pii.pdf")
    res_pii = extract_pdf_document(pii_pdf, source_r2_key="raw/co/late_pii.pdf")
    assert res_pii.pii_flagged is True
    assert res_pii.summary["pii_flagged"] is True
    assert res_pii.summary["title_preview"] == ""
    assert json.loads(res_pii.summary["detected_years_json"]) == []
    assert res_pii.table_rows == []
    assert res_pii.summary["table_rows_extracted"] == 0

    # Clean control of equal length stays unflagged and keeps table rows.
    clean_all_pages = clean_pages + [
        ["Adams County                    1,250     1,248"],
        ["Boulder County                  3,400     3,399"],
    ]
    clean_pdf = _write_minimal_text_pdf(clean_all_pages, tmp_path / "clean_long.pdf")
    res_clean = extract_pdf_document(clean_pdf, source_r2_key="raw/co/clean_long.pdf")
    assert res_clean.pii_flagged is False
    assert res_clean.summary["pii_flagged"] is False
    assert len(res_clean.table_rows) == 2


def test_scan_pages_for_pii_catches_cross_page_and_control_obfuscated_markers() -> None:
    assert scan_pages_for_pii(["page 1 clean", "page 2 clean", "trailing Date of", "Birth 1980"])
    assert scan_pages_for_pii(["trailing Date of", "", "Birth 1980"])
    assert scan_pages_for_pii(["Date", "of", "Birth"])
    assert scan_pages_for_pii(["p1", "p2", "p3", "p4", "So\x00cial Security Number"])
    assert scan_pages_for_pii(["p1", "Date\x0bof\x0bBirth"])
    assert scan_pages_for_pii(["Precinct\x0bSocial Security"])
    assert scan_pages_for_pii(["Voter ID # 12345"])
    assert scan_pages_for_pii(["Voter ID #   Name   Address"])
    assert scan_pages_for_pii(["Voter ID#"])
    assert scan_pages_for_pii(["Voter ID #12345"])
    assert not scan_pages_for_pii(["Voter ID law summary report"])
    assert not scan_pages_for_pii(["p1 aggregate", "p2 canvass", "p3 turnout", "p4 audit"])


def test_extract_pdf_document_scans_tail_pages_beyond_max_pages(tmp_path: Path) -> None:
    """PII on page max_pages + 1 (and split across boundary) must flag and clear previews."""
    pdf = _write_minimal_text_pdf(
        [
            ["2024 Official Report Page 1 " + ("Data " * 25), "Adams County   1,250"],
            ["Voter ID # 99887766 Date of Birth 01/02/1980"],
        ],
        tmp_path / "tail_pii.pdf",
    )
    res = extract_pdf_document(pdf, source_r2_key="raw/co/tail_pii.pdf", max_pages=1)
    assert res.pii_flagged is True
    assert res.summary["pii_flagged"] is True
    assert res.summary["title_preview"] == ""
    assert json.loads(res.summary["detected_years_json"]) == []
    assert res.summary["truncated"] is True
    assert res.summary["pages_processed"] == 1
    assert res.table_rows == []

    # P2-1: split marker across page max_pages (1) -> page max_pages + 1 (2).
    split_pdf = _write_minimal_text_pdf(
        [
            ["2024 Official Report " + ("Data " * 25), "Trailing Date of"],
            ["Birth 01/02/1980"],
        ],
        tmp_path / "split_tail_pii.pdf",
    )
    res_split = extract_pdf_document(split_pdf, source_r2_key="raw/co/split_tail.pdf", max_pages=1)
    assert res_split.pii_flagged is True
    assert res_split.summary["title_preview"] == ""
    assert res_split.table_rows == []


@pytest.mark.parametrize(("tail", "expected"), [("County totals", False), ("Date of Birth", True)])
def test_pdf_tail_scan_retries_spurious_readiness(
    tmp_path: Path, tail: str, expected: bool
) -> None:
    pdf = _write_minimal_text_pdf([["Page 1"], [tail]], tmp_path / "tail.pdf")
    reads = 0

    def read_chunk(fd: int, size: int) -> bytes:
        nonlocal reads
        reads += 1
        if reads == 2:
            raise BlockingIOError
        return os.read(fd, size)

    result = _scan_remaining_pdf_pages_for_pii(
        pdf, first_page=2, chunk_bytes=5, read_chunk=read_chunk
    )
    assert reads >= 3
    assert result is expected


@pytest.mark.parametrize(("initial", "tail"), [("Date of", "Birth"), ("", "Date of Birth")])
def test_zero_overlap_drops_prior_page_and_chunk_text(
    tmp_path: Path, initial: str, tail: str
) -> None:
    pdf = _write_minimal_text_pdf([["Page 1"], [tail]], tmp_path / "overlap.pdf")
    assert not _scan_remaining_pdf_pages_for_pii(
        pdf, first_page=2, initial_tail=initial, chunk_bytes=5, overlap_chars=0
    )
    assert _scan_remaining_pdf_pages_for_pii(pdf, first_page=2, initial_tail=initial, chunk_bytes=5)


def test_scan_remaining_pdf_pages_timeout_and_nonzero_exit_fail_closed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Slow or crashing pdftotext tail scan must raise rather than returning False."""
    import stat
    import subprocess
    import sys
    import time

    dummy_pdf = _write_minimal_text_pdf([["Page 1"]], tmp_path / "dummy.pdf")
    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()
    fake = bin_dir / "pdftotext"
    monkeypatch.setenv("PATH", str(bin_dir))

    fake.write_text(f"#!{sys.executable}\nimport time; time.sleep(1.5)\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    t0 = time.monotonic()
    try:
        _scan_remaining_pdf_pages_for_pii(dummy_pdf, first_page=2, timeout=0.2)
    except subprocess.TimeoutExpired:
        assert (time.monotonic() - t0) < 0.8
    else:
        raise AssertionError("Expected TimeoutExpired")

    fake.write_text(f"#!{sys.executable}\nimport sys; sys.exit(2)\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    try:
        _scan_remaining_pdf_pages_for_pii(dummy_pdf, first_page=2, timeout=2.0)
    except RuntimeError as exc:
        assert "exit 2" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError on non-zero pdftotext exit")


@pytest.mark.parametrize(
    "marker", ["SSN", "DOB", "Residential Address", "Voter Reg No", "Voter Registration #", "Email"]
)
def test_page_five_headers_block_native_and_ocr_output(tmp_path: Path, marker: str) -> None:
    from r2_silver_intake.intake.adapters.pdf_ocr import detect_ocr_pii_markers

    clean = ["Official 2024 precinct canvass report with aggregate results", "Total    200"]
    pages = [clean] * 4 + [[marker]]
    pdf = _write_minimal_text_pdf(pages, tmp_path / "canvass.pdf")
    assert detect_ocr_pii_markers(["\n".join(lines) for lines in pages])
    for cap in (4, 5):
        result = extract_pdf_document(pdf, source_r2_key="raw/canvass.pdf", max_pages=cap)
        assert result.pii_flagged
        assert result.summary["title_preview"] == ""
        assert result.summary["detected_years_json"] == "[]"
        assert result.table_rows == []


def _poppler_stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o700)


def test_unavailable_pdftotext_cannot_clear_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _write_minimal_text_pdf([["Report"], ["DOB"]], tmp_path / "report.pdf")
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RuntimeError, match="pdftotext"):
        _scan_remaining_pdf_pages_for_pii(pdf, first_page=2)
    with pytest.raises(RuntimeError, match="pdftotext"):
        extract_pdf_document(pdf, source_r2_key="raw/report.pdf")


@pytest.mark.parametrize("info", [None, "echo 'Pages: 1'; exit 1", "echo 'Unreadable'"])
def test_pdfinfo_cannot_silently_hide_appendix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, info: str | None
) -> None:
    pdf = _write_minimal_text_pdf([["Report"], ["DOB"]], tmp_path / "report.pdf")
    monkeypatch.setenv("PATH", str(tmp_path))
    if info is not None:
        _poppler_stub(tmp_path / "pdfinfo", info)
    _poppler_stub(tmp_path / "pdftotext", r"printf 'Totals    42\f'")
    with pytest.raises(RuntimeError, match="pdfinfo"):
        extract_pdf_document(pdf, source_r2_key="raw/report.pdf", max_pages=1)


def test_garbled_fifth_page_suppresses_native_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _write_minimal_text_pdf([["Report"]] * 5, tmp_path / "report.pdf")
    monkeypatch.setenv("PATH", str(tmp_path))
    _poppler_stub(tmp_path / "pdfinfo", "echo 'Pages: 5'")
    clean = "Official canvass " * 100 + r"\nTotal   100\f"
    _poppler_stub(tmp_path / "pdftotext", "printf '" + clean * 4 + r"\001\002\003bad\f'")
    result = extract_pdf_document(pdf, source_r2_key="raw/report.pdf")
    assert result.summary["extracted_pages"] == 5
    assert result.needs_ocr and not result.pii_flagged
    assert result.table_rows == []


@pytest.mark.parametrize("cap", [1, 2])
def test_successful_exit_with_incomplete_text_cannot_clear_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: int
) -> None:
    pdf = _write_minimal_text_pdf([["Report"], ["SSN"]], tmp_path / "report.pdf")
    monkeypatch.setenv("PATH", str(tmp_path))
    _poppler_stub(tmp_path / "pdfinfo", "echo 'Pages: 2'")
    _poppler_stub(
        tmp_path / "pdftotext", r"""if [ "$1" = "-layout" ]; then printf 'Totals    42\f'; fi"""
    )
    with pytest.raises(RuntimeError, match="pdftotext .* of .* pages"):
        extract_pdf_document(pdf, source_r2_key="raw/report.pdf", max_pages=cap)
