"""End-to-end tests and fail-closed PII controls for Wave 4D fast-ocr + Tesseract PDF OCR."""

from __future__ import annotations

from collections.abc import Sequence
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any
import zipfile
import zlib

import pandas as pd
import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli._runner_common import adapter_parser_version
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr import run_archive_pdfs_ocr
from r2_silver_intake.cli.normalize_r2_pdf_ocr import (
    PDF_OCR_SUMMARY_R2_KEY,
    PDF_OCR_TABLES_R2_KEY,
    build_parser,
    load_pdf_summary_frames,
    main,
    run_pdf_ocr_batch,
    select_ocr_candidates,
)
from r2_silver_intake.intake.adapters.pdf_ocr import (
    OCR_EXTRACTOR_TOOL,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_SUMMARY_COLUMNS,
    PDF_TABLE_COLUMNS,
    PDF_TABLE_ROWS_COLUMNS,
    PdfOcrJob,
    detect_ocr_pii_markers,
    extract_ocr_table_rows,
    ocr_pdf_batch_fast_ocr,
    ocr_pdf_to_tables,
    parse_gfm_markdown_tables,
    parse_html_tables,
    resolve_fast_ocr_binary,
    resolve_ocr_engine,
)
from r2_silver_intake.intake.adapters.pdf_tables import extract_pdf_document
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    lookup_mirror_quarantine_or_remap,
)

_LOCAL_FAST_OCR_BIN: str | None = resolve_fast_ocr_binary()


def _write_minimal_text_pdf(pages_lines: Sequence[Sequence[str]], out_pdf: Path) -> Path:
    """Create a minimal multi-page PDF with Courier text lines using pure stdlib."""
    objs: list[bytes] = []
    objs.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    page_obj_nums = [4 + 2 * i for i in range(len(pages_lines))]
    kids_ref = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objs.append(
        (
            f"2 0 obj\n<< /Type /Pages /Kids [{kids_ref}] /Count {len(pages_lines)} >>\nendobj\n"
        ).encode("ascii")
    )
    objs.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n")

    for i, lines in enumerate(pages_lines):
        page_num = 4 + 2 * i
        content_num = page_num + 1
        stream_parts = ["BT", "/F1 11 Tf", "36 740 Td", "18 TL"]
        for line_idx, line in enumerate(lines):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            if line_idx == 0:
                stream_parts.append(f"({escaped}) Tj")
            else:
                stream_parts.append(f"T* ({escaped}) Tj")
        stream_parts.append("ET")
        stream_bytes = "\n".join(stream_parts).encode("latin-1")
        objs.append(
            (
                f"{page_num} 0 obj\n"
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_num} 0 R >>\n"
                f"endobj\n"
            ).encode("ascii")
        )
        objs.append(
            f"{content_num} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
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


def _read_ppm_rgb(ppm_path: Path) -> tuple[int, int, bytes]:
    """Parse a binary P6 PPM image into ``(width, height, rgb_bytes)``."""
    raw = ppm_path.read_bytes()
    idx = 0
    tokens: list[bytes] = []
    while len(tokens) < 4:
        while idx < len(raw) and raw[idx] in b" \t\r\n":
            idx += 1
        if raw[idx : idx + 1] == b"#":
            while idx < len(raw) and raw[idx] != ord("\n"):
                idx += 1
            continue
        start = idx
        while idx < len(raw) and raw[idx] not in b" \t\r\n":
            idx += 1
        tokens.append(raw[start:idx])
    magic, width_b, height_b, maxval_b = tokens
    assert magic == b"P6" and maxval_b == b"255"
    rgb_bytes = raw[idx + 1 :]
    width, height = int(width_b), int(height_b)
    assert len(rgb_bytes) == width * height * 3
    return width, height, rgb_bytes


def _make_image_only_pdf(
    pages_lines: Sequence[Sequence[str]],
    out_pdf: Path,
    *,
    dpi: int = 180,
) -> Path:
    """Render lines into a real image-only PDF with zero text layer (``pdftotext`` == 0 chars)."""
    pdftoppm_bin = shutil.which("pdftoppm") or "/opt/homebrew/bin/pdftoppm"
    with tempfile.TemporaryDirectory(prefix="make_scan_pdf_") as td:
        tmp = Path(td)
        src_pdf = _write_minimal_text_pdf(pages_lines, tmp / "src.pdf")
        subprocess.run(
            [pdftoppm_bin, "-r", str(dpi), str(src_pdf), str(tmp / "pg")],
            check=True,
            capture_output=True,
        )
        ppm_files = sorted(
            tmp.glob("pg-*.ppm"),
            key=lambda p: int(p.stem.rsplit("-", 1)[-1]),
        )
        assert len(ppm_files) == len(pages_lines)

        objs: list[bytes] = []
        objs.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
        page_obj_nums = [3 + 3 * i for i in range(len(ppm_files))]
        kids_ref = " ".join(f"{n} 0 R" for n in page_obj_nums)
        objs.append(
            (
                f"2 0 obj\n<< /Type /Pages /Kids [{kids_ref}] /Count {len(ppm_files)} >>\nendobj\n"
            ).encode("ascii")
        )

        for i, ppm_path in enumerate(ppm_files):
            width, height, rgb_bytes = _read_ppm_rgb(ppm_path)
            compressed = zlib.compress(rgb_bytes, level=6)
            page_num = 3 + 3 * i
            img_num = page_num + 1
            content_num = page_num + 2
            draw_stream = b"q 612 0 0 792 0 0 cm /Im0 Do Q"

            objs.append(
                (
                    f"{page_num} 0 obj\n"
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Resources << /XObject << /Im0 {img_num} 0 R >> >> "
                    f"/Contents {content_num} 0 R >>\n"
                    f"endobj\n"
                ).encode("ascii")
            )
            objs.append(
                (
                    f"{img_num} 0 obj\n"
                    f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} "
                    f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
                    f"/Length {len(compressed)} >>\nstream\n"
                ).encode("ascii")
                + compressed
                + b"\nendstream\nendobj\n"
            )
            objs.append(
                f"{content_num} 0 obj\n<< /Length {len(draw_stream)} >>\nstream\n".encode("ascii")
                + draw_stream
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


def _make_summary_row(
    r2_key: str,
    *,
    sha256: str = "a" * 64,
    needs_ocr: bool = True,
    pii_flagged: bool = False,
    source_group: str = "tier4_serp_co",
) -> dict[str, Any]:
    return {
        "source_r2_key": r2_key,
        "source_sha256": sha256,
        "source_group": source_group,
        "source_trust": "official_or_primary",
        "doc_category": "official_election_pdf",
        "page_count": 1,
        "extracted_pages": 1,
        "mean_chars_per_page": 0.0 if needs_ocr else 850.0,
        "needs_ocr": needs_ocr,
        "pii_flagged": pii_flagged,
        "detected_years_json": "[]",
        "table_rows_extracted": 0 if needs_ocr else 5,
        "title_preview": "" if needs_ocr else "Digital PDF",
        "extractor_tool": "poppler-pdftotext-layout",
    }


def _make_fake_fast_ocr_cli(script_path: Path, payload_script: str) -> Path:
    """Create an executable Python shim emulating ``fast-ocr run ... --out <json>``."""
    script_path.write_text(f"#!{sys.executable}\n{payload_script}\n", encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR)
    return script_path


class _FakeR2Client:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
        self.downloaded_keys: list[str] = []
        self.uploaded_files: dict[str, bytes] = {}
        self.uploaded_jsons: dict[str, Any] = {}

    def download_to_file(self, key: str, dest_path: Path) -> None:
        self.downloaded_keys.append(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        raw = src_path.read_bytes()
        self.uploaded_files[key] = raw
        return "a" * 64, "b" * 32, len(raw)

    def put_json(self, key: str, payload: Any) -> bytes:
        assert_no_private_leaks(payload, label=key)
        self.uploaded_jsons[key] = payload
        return json.dumps(payload).encode("utf-8")


def test_parse_gfm_html_and_layout_waterfall() -> None:
    """GFM Markdown pipe tables, HTML spanned tables, and layout fallback parse cleanly."""
    gfm_page = (
        "# 2024 Post-Election Audit Summary\n\n"
        "| County | Ballots Audited | Turnout |\n"
        "| --- | ---: | ---: |\n"
        "| Adams County | 1,250 | 74.5% |\n"
        "| **Statewide Total** | **4,650** | **76.2%** |\n"
    )
    gfm_rows = parse_gfm_markdown_tables(
        [gfm_page],
        source_r2_key="raw/co/gfm_audit.pdf",
        source_sha256="1" * 64,
        doc_category="post_election_audit",
    )
    assert len(gfm_rows) == 2
    assert gfm_rows[0]["label_col"] == "Adams County"
    assert json.loads(gfm_rows[0]["numeric_values_json"]) == [1250.0, 74.5]
    assert gfm_rows[0]["is_subtotal_row"] is False
    assert gfm_rows[1]["label_col"] == "Statewide Total"
    assert json.loads(gfm_rows[1]["numeric_values_json"]) == [4650.0, 76.2]
    assert gfm_rows[1]["is_subtotal_row"] is True

    html_page = (
        "<table><thead><tr><th>Precinct</th><th>Votes</th></tr></thead>"
        "<tbody><tr><td>Ward 1 &amp; 2</td><td>890</td></tr>"
        "<tr><td>Grand Total</td><td>890</td></tr></tbody></table>"
    )
    html_rows = parse_html_tables(
        [html_page],
        source_r2_key="raw/co/html_audit.pdf",
        source_sha256="2" * 64,
    )
    assert len(html_rows) == 2
    assert html_rows[0]["label_col"] == "Ward 1 & 2"
    assert json.loads(html_rows[0]["numeric_values_json"]) == [890.0]
    assert html_rows[1]["is_subtotal_row"] is True

    mixed_page = f"{gfm_page}\n{html_page}\nSupplemental Precinct     320     318\n"
    combined_rows = extract_ocr_table_rows(
        [mixed_page],
        source_r2_key="raw/co/mixed.pdf",
        source_sha256="3" * 64,
    )
    # 2 GFM + 2 HTML + 1 layout fallback = 5 distinct rows (zero duplication).
    assert len(combined_rows) == 5
    assert [r["row_index"] for r in combined_rows] == [1, 2, 3, 4, 5]
    assert combined_rows[-1]["label_col"] == "Supplemental Precinct"


def test_fast_ocr_batch_exit_code_2_html_and_pii_handling(tmp_path: Path) -> None:
    """Exit code 2 from fast-ocr is handled gracefully per page without failing the batch."""
    pdf_partial = _write_minimal_text_pdf([["Page 1"], ["Page 2"]], tmp_path / "partial.pdf")
    pdf_unreadable = _write_minimal_text_pdf([["Blank"]], tmp_path / "unreadable.pdf")
    pdf_html = _write_minimal_text_pdf([["HTML Table"]], tmp_path / "html_tbl.pdf")
    pdf_pii = _write_minimal_text_pdf([["PII Scan"]], tmp_path / "pii_scan.pdf")

    shim = _make_fake_fast_ocr_cli(
        tmp_path / "fake_fast_ocr.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
assert args[0] == "run"
out_idx = args.index("--out")
out_path = Path(args[out_idx + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]

results = []
for inp in inputs:
    name = Path(inp).name
    if name == "partial.pdf":
        results.append({
            "input": inp,
            "page_index": 0,
            "backend_used": "apple-vision:accurate:b1",
            "finish_reason": "stop",
            "complete": True,
            "text": (
                "2024 Official Audit Summary\\n\\n"
                "| County | Ballots | Hand Count |\\n"
                "| --- | ---: | ---: |\\n"
                "| Adams County | 1,250 | 1,250 |\\n"
                "| Statewide Total | 1,250 | 1,250 |"
            ),
            "raw_text": "",
        })
        results.append({
            "input": inp,
            "page_index": 1,
            "backend_used": "apple-vision:accurate:b1",
            "finish_reason": "unreadable",
            "complete": False,
            "text": "",
            "raw_text": "",
        })
    elif name == "unreadable.pdf":
        results.append({
            "input": inp,
            "page_index": 0,
            "backend_used": "apple-vision:accurate:b1",
            "finish_reason": "unreadable",
            "complete": False,
            "text": "",
            "raw_text": "",
        })
    elif name == "html_tbl.pdf":
        results.append({
            "input": inp,
            "page_index": 0,
            "backend_used": "ovis:ovisocr3-x4v",
            "finish_reason": "stop",
            "complete": True,
            "text": (
                "2024 Official Canvass Report\\n"
                "<table><tr><th>County</th><th>Votes</th></tr>"
                "<tr><td>Boulder County</td><td>3,400</td></tr>"
                "<tr><td>County Total</td><td>3,400</td></tr></table>"
            ),
            "raw_text": "",
        })
    elif name == "pii_scan.pdf":
        results.append({
            "input": inp,
            "page_index": 0,
            "backend_used": "apple-vision:accurate:b1",
            "finish_reason": "length",
            "complete": False,
            "text": "Voter Registration Number | Date of Birth | SSN | Residential Address",
            "raw_text": "Jane Doe 01/01/1980 123-45-6789 100 Main St",
        })

payload = {
    "backend": "auto",
    "output_format": "markdown",
    "table_mode": "gfm",
    "page_count": len(results),
    "results": results,
}
out_path.write_text(json.dumps(payload), encoding="utf-8")
sys.exit(2)
""",
    )

    out = ocr_pdf_batch_fast_ocr(
        [
            PdfOcrJob(pdf_partial, "raw/co/partial.pdf", "1" * 64),
            PdfOcrJob(pdf_unreadable, "raw/co/unreadable.pdf", "2" * 64),
            PdfOcrJob(pdf_html, "raw/co/html_tbl.pdf", "3" * 64),
            PdfOcrJob(pdf_pii, "raw/co/pii_scan.pdf", "4" * 64),
        ],
        fast_ocr_bin=shim,
        backend="auto",
        max_pages=60,
    )

    # 1. Non-retryable unreadable page 2 preserves sibling page 1 GFM table cleanly.
    part_df, part_sum = out["raw/co/partial.pdf"]
    assert (part_sum["extractor_tool"], part_sum["needs_ocr"]) == ("fast-ocr-auto", False)
    assert (part_sum["unreadable_pages"], part_sum["page_failure_status"]) == ([2], "unreadable")
    assert (part_sum["pii_flagged"], part_sum["table_rows_extracted"]) == (False, 2)
    assert set(part_df["page_num"].tolist()) == {1}

    # 2. Unreadable doc stays needs_ocr=True with 0 rows (no crash!).
    unr_df, unr_sum = out["raw/co/unreadable.pdf"]
    assert unr_sum["needs_ocr"] is True
    assert unr_df.empty

    # 3. HTML table doc parses cleanly into canonical PDF_TABLE_ROWS_COLUMNS.
    html_df, html_sum = out["raw/co/html_tbl.pdf"]
    assert html_sum["needs_ocr"] is False
    assert html_sum["table_rows_extracted"] == 2
    assert tuple(html_df.columns) == PDF_TABLE_ROWS_COLUMNS
    assert html_df["label_col"].tolist() == ["Boulder County", "County Total"]

    # 4. Even an incomplete page carrying PII markers fails closed!
    pii_df, pii_sum = out["raw/co/pii_scan.pdf"]
    assert pii_sum["pii_flagged"] is True
    assert pii_df.empty
    assert pii_sum["title_preview"] == ""


@pytest.mark.skipif(
    _LOCAL_FAST_OCR_BIN is None,
    reason="fast-ocr binary not available (set FAST_OCR_BIN or install on PATH)",
)
def test_fast_ocr_real_end_to_end_apple_vision_batch_and_pii(tmp_path: Path) -> None:
    """Real Apple Silicon fast-ocr (apple-vision) end-to-end batch, page cap, and PII gate."""
    scan_pdf = _make_image_only_pdf(
        [
            [
                "2024 Post-Election Risk-Limiting Audit Summary",
                "County                    Ballots        Machine       Hand",
                "Adams County              1,250          1,248         1,248",
                "Boulder County            3,400          3,399         3,400",
                "Statewide Total           4,650          4,647         4,648",
            ],
            [
                "Page 2 Supplemental Audit Totals",
                "Denver County             5,100          5,098         5,100",
            ],
        ],
        tmp_path / "fast_ocr_rla_2024.pdf",
    )
    pii_pdf = _make_image_only_pdf(
        [
            [
                "Confidential Voter Roll Extract",
                "Voter Registration Number  Date of Birth  SSN  Residential Address",
                "Jane Voter                 01/15/1980     123-45-6789  100 Main St",
                "County Total               1,000          999          1",
            ]
        ],
        tmp_path / "fast_ocr_voter_pii.pdf",
    )

    # Confirm zero text layer before OCR.
    poppler_res = extract_pdf_document(
        scan_pdf,
        source_r2_key="raw/co/fast_ocr_rla_2024.pdf",
        source_sha256="1" * 64,
    )
    assert poppler_res.needs_ocr is True
    assert poppler_res.summary["mean_chars_per_page"] == 0.0

    # Verify qpdf/Poppler max_pages=1 trimming preserves original page_count=2.
    bounded_df, bounded_sum = ocr_pdf_to_tables(
        scan_pdf,
        source_r2_key="raw/co/fast_ocr_rla_2024.pdf",
        source_sha256="1" * 64,
        source_group="tier18_greedy_audits",
        max_pages=1,
        dpi=180,
        engine="fast-ocr",
        fast_ocr_bin=_LOCAL_FAST_OCR_BIN,
        fast_ocr_backend="apple-vision",
    )
    assert bounded_sum["extractor_tool"] == "fast-ocr-apple-vision"
    assert (bounded_sum["page_count"], bounded_sum["extracted_pages"]) == (2, 1)
    assert (bounded_sum["truncated"], bounded_sum["complete"]) == (True, False)
    assert (bounded_sum["needs_ocr"], bounded_sum["pages_total"]) == (True, 2)
    assert bounded_sum["pages_processed"] == 1 and bounded_df.empty

    # Single-invocation batch over both clean + PII image-only PDFs!
    batch_out = ocr_pdf_batch_fast_ocr(
        [
            PdfOcrJob(scan_pdf, "raw/co/fast_ocr_rla_2024.pdf", "1" * 64, "tier18_greedy_audits"),
            PdfOcrJob(pii_pdf, "raw/xx/fast_ocr_voter_pii.pdf", "2" * 64, "tier4_serp_xx"),
        ],
        fast_ocr_bin=_LOCAL_FAST_OCR_BIN,
        backend="apple-vision",
        max_pages=60,
        dpi=180,
        triage_dpi=100,
    )
    tables_df, summary = batch_out["raw/co/fast_ocr_rla_2024.pdf"]
    assert summary["extractor_tool"] == "fast-ocr-apple-vision"
    assert summary["needs_ocr"] is False
    assert summary["pii_flagged"] is False
    assert summary["page_count"] == 2
    assert summary["extracted_pages"] == 2
    assert summary["table_rows_extracted"] >= 3
    assert summary["doc_category"] == "post_election_audit"
    assert tuple(tables_df.columns) == PDF_TABLE_ROWS_COLUMNS == PDF_TABLE_COLUMNS
    assert set(PDF_DOCUMENT_SUMMARY_COLUMNS) == set(PDF_SUMMARY_COLUMNS)
    assert set(PDF_DOCUMENT_SUMMARY_COLUMNS).issubset(summary.keys())
    assert any("Total" in lbl for lbl in tables_df.loc[tables_df["is_subtotal_row"], "label_col"])

    pii_df, pii_sum = batch_out["raw/xx/fast_ocr_voter_pii.pdf"]
    assert pii_sum["pii_flagged"] is True
    assert pii_df.empty
    assert pii_sum["table_rows_extracted"] == 0
    assert pii_sum["title_preview"] == ""


def test_tesseract_fallback_end_to_end_and_pii_negative_control(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit tesseract fallback (and auto fallback when fast-ocr is absent) stays green."""
    scan_pdf = _make_image_only_pdf(
        [
            [
                "2024 Post-Election Risk-Limiting Audit Summary",
                "County                Ballots     Machine    Hand",
                "Adams County          1,250       1,248      1,248",
                "Boulder County        3,400       3,399      3,400",
                "Statewide Total       4,650       4,647      4,648",
            ],
            [
                "Page 2 Supplemental Audit Totals",
                "Denver County         5,100       5,098      5,100",
            ],
        ],
        tmp_path / "tess_rla_2024.pdf",
    )
    pii_pdf = _make_image_only_pdf(
        [
            [
                "Confidential Voter Roll Extract",
                "Voter Registration Number  Date of Birth  SSN  Residential Address",
                "Jane Voter                 01/15/1980     123-45-6789  100 Main St",
            ]
        ],
        tmp_path / "tess_pii.pdf",
    )

    # Confirm engine='auto' cleanly falls back to 'tesseract' when fast-ocr is absent.
    monkeypatch.delenv("FAST_OCR_BIN", raising=False)
    real_which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: None if name == "fast-ocr" else real_which(name),
    )
    assert resolve_ocr_engine("auto") == ("tesseract", None)

    tables_df, summary = ocr_pdf_to_tables(
        scan_pdf,
        source_r2_key="raw/co/tess_rla_2024.pdf",
        source_sha256="1" * 64,
        source_group="tier18_greedy_audits",
        max_pages=40,
        dpi=180,
        engine="auto",
    )
    assert summary["extractor_tool"] == OCR_EXTRACTOR_TOOL == "tesseract-ocr-psm6"
    assert summary["needs_ocr"] is False
    assert summary["pii_flagged"] is False
    assert summary["page_count"] == 2
    assert summary["extracted_pages"] == 2
    assert summary["table_rows_extracted"] >= 4
    assert tuple(tables_df.columns) == PDF_TABLE_ROWS_COLUMNS == PDF_TABLE_COLUMNS
    assert set(PDF_DOCUMENT_SUMMARY_COLUMNS) == set(PDF_SUMMARY_COLUMNS)
    assert set(PDF_DOCUMENT_SUMMARY_COLUMNS).issubset(summary.keys())
    assert all(ord(ch) >= 32 and ch != "\ufffd" for ch in summary["title_preview"])

    pii_df, pii_sum = ocr_pdf_to_tables(
        pii_pdf,
        source_r2_key="raw/xx/tess_pii.pdf",
        source_sha256="2" * 64,
        engine="tesseract",
    )
    assert pii_sum["pii_flagged"] is True
    assert pii_df.empty
    assert pii_sum["table_rows_extracted"] == 0
    assert pii_sum["title_preview"] == ""

    assert detect_ocr_pii_markers(["SSN: 123-45-6789"]) is True
    assert detect_ocr_pii_markers(["Date of Birth"]) is True
    assert detect_ocr_pii_markers(["Voter Registration Number"]) is True
    assert detect_ocr_pii_markers(["Residential Address"]) is True
    assert detect_ocr_pii_markers(["Adams County  1,250  1,248"]) is False


def test_normalize_r2_pdf_ocr_multi_summary_resume_and_audit(tmp_path: Path) -> None:
    """Batch CLI supports repeatable summary Parquets, --resume, PII blocking, and passes audit."""
    pdf_a = _make_image_only_pdf(
        [
            [
                "2024 Official Canvass Summary",
                "Precinct                  Ballots        Votes",
                "Precinct Alpha            2,150          2,140",
                "Grand Total               2,150          2,140",
            ]
        ],
        tmp_path / "canvass_a.pdf",
    )
    pdf_b = _make_image_only_pdf(
        [
            [
                "2024 Supplemental Audit Report",
                "County                    Audited        Verified",
                "El Paso County            1,800          1,800",
                "County Total              1,800          1,800",
            ]
        ],
        tmp_path / "audit_b.pdf",
    )
    pdf_pii = _make_image_only_pdf(
        [
            [
                "Voter Roster List",
                "Voter Registration Number  Date of Birth  SSN  Residential Address",
                "John Doe                   04/20/1975     987-65-4321  42 Oak Ave",
            ]
        ],
        tmp_path / "hidden_pii.pdf",
    )

    sum_pq_1 = tmp_path / "pdf_document_summary.parquet"
    sum_pq_2 = tmp_path / "arch_pdf_summary.parquet"
    pd.DataFrame(
        [
            _make_summary_row("raw/co/canvass_a.pdf", sha256="a" * 64),
            _make_summary_row("raw/co/hidden_pii.pdf", sha256="b" * 64),
            _make_summary_row("raw/co/already_text.pdf", sha256="c" * 64, needs_ocr=False),
            _make_summary_row("raw/co/already_pii.pdf", sha256="d" * 64, pii_flagged=True),
        ],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    ).to_parquet(sum_pq_1, index=False)
    pd.DataFrame(
        [
            _make_summary_row("raw/co/audit_b.pdf", sha256="e" * 64),
            # Duplicate key across waves is deduplicated cleanly.
            _make_summary_row("raw/co/canvass_a.pdf", sha256="a" * 64),
        ],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    ).to_parquet(sum_pq_2, index=False)

    combined_df = load_pdf_summary_frames([sum_pq_1, sum_pq_2])
    cands, pre_skipped = select_ocr_candidates(combined_df)
    assert [c["source_r2_key"] for c in cands] == [
        "raw/co/audit_b.pdf",
        "raw/co/canvass_a.pdf",
        "raw/co/hidden_pii.pdf",
    ]
    assert pre_skipped == []

    engine = "fast-ocr" if _LOCAL_FAST_OCR_BIN is not None else "tesseract"
    stage_dir = tmp_path / "stage"
    cat_path = tmp_path / "pdf_ocr_catalog.v1.json"
    fake_client = _FakeR2Client(
        {
            "raw/co/canvass_a.pdf": pdf_a.read_bytes(),
            "raw/co/audit_b.pdf": pdf_b.read_bytes(),
            "raw/co/hidden_pii.pdf": pdf_pii.read_bytes(),
        }
    )

    # Wave 1: process only sum_pq_1 (canvass_a + hidden_pii).
    cat1 = run_pdf_ocr_batch(
        pd.read_parquet(sum_pq_1),
        client=fake_client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        engine=engine,
        fast_ocr_bin=_LOCAL_FAST_OCR_BIN,
        fast_ocr_backend="apple-vision",
        batch_size=8,
        workers=2,
        max_pages=60,
        dpi=180,
        resume=True,
        prior_catalog_path=cat_path,
        keep_local=True,
    )
    cat_path.write_text(json.dumps(cat1, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert sorted(fake_client.downloaded_keys) == ["raw/co/canvass_a.pdf", "raw/co/hidden_pii.pdf"]
    assert (cat1["summary"]["processed_files"], cat1["summary"]["pii_blocked_count"]) == (1, 1)
    assert_no_private_leaks(cat1, label="cat1")

    # Wave 2 with --resume across BOTH summary Parquets: downloads ONLY audit_b.pdf!
    fake_client.downloaded_keys.clear()
    cat2 = run_pdf_ocr_batch(
        combined_df,
        client=fake_client,  # type: ignore[arg-type]
        stage_dir=stage_dir,
        engine=engine,
        fast_ocr_bin=_LOCAL_FAST_OCR_BIN,
        fast_ocr_backend="apple-vision",
        batch_size=8,
        workers=2,
        max_pages=60,
        dpi=180,
        resume=True,
        prior_catalog_path=cat_path,
        keep_local=True,
    )
    assert fake_client.downloaded_keys == ["raw/co/audit_b.pdf"]
    s2 = cat2["summary"]
    assert (s2["resumed_existing_keys"], s2["eligible_candidates"]) == (2, 1)
    assert (s2["processed_files"], s2["total_silver_documents"], s2["pii_blocked_count"]) == (
        1,
        2,
        1,
    )
    assert_no_private_leaks(cat2, label="cat2")

    out_dir = stage_dir / "silver" / "v1" / "pdf_reports"
    out_sum = pd.read_parquet(out_dir / "pdf_ocr_summary.parquet")
    out_tbl = pd.read_parquet(out_dir / "pdf_ocr_tables.parquet")
    assert out_sum["source_r2_key"].tolist() == ["raw/co/audit_b.pdf", "raw/co/canvass_a.pdf"]
    assert set(out_tbl["source_r2_key"].tolist()) == {"raw/co/audit_b.pdf", "raw/co/canvass_a.pdf"}
    assert list(stage_dir.glob("pdf_ocr_raw_*")) == []

    # Verify documented provenance fields on both staged OCR receipts.
    for fname, expected_key in (
        ("pdf_ocr_summary.parquet.sha256.json", PDF_OCR_SUMMARY_R2_KEY),
        ("pdf_ocr_tables.parquet.sha256.json", PDF_OCR_TABLES_R2_KEY),
    ):
        rec = json.loads((out_dir / fname).read_text(encoding="utf-8"))
        assert rec["adapter_id"] == "pdf_ocr"
        assert rec["parser_version"] == adapter_parser_version("pdf_ocr")
        assert rec["silver_r2_key"] == expected_key
        assert rec["source_urls"]
        assert rec["raw_sha256"]

    # Passes full Silver blind audit with 0 P0 failures (including documented provenance gate)!
    audit_receipt = audit_silver_directory(
        stage_dir / "silver" / "v1", sample_size=10, seed=42, require_receipts=True
    )
    assert audit_receipt["verdict"] == "PASS"
    assert audit_receipt["p0_failure_count"] == 0


def test_normalize_r2_pdf_ocr_cli_main_repeatable_summary_and_flags(tmp_path: Path) -> None:
    """CLI main() supports repeatable --pdf-summary-parquet, local reuse, and leak-free JSON."""
    corpora_root = tmp_path / "corpora"
    local_pdf = corpora_root / "eavs_big_harvests" / "tier4_co" / "audit_2024.pdf"
    local_pdf.parent.mkdir(parents=True, exist_ok=True)
    _make_image_only_pdf(
        [
            [
                "2024 Official Audit Results",
                "Jurisdiction              Audited        Verified",
                "El Paso County            1,800          1,800",
                "County Total              1,800          1,800",
            ]
        ],
        local_pdf,
    )

    sum_pq_1 = tmp_path / "s1.parquet"
    sum_pq_2 = tmp_path / "s2.parquet"
    pd.DataFrame(
        [_make_summary_row("raw/tier-bc-harvests/tier4_co/audit_2024.pdf", sha256="e" * 64)],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    ).to_parquet(sum_pq_1, index=False)
    pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS)).to_parquet(sum_pq_2, index=False)

    stage_dir = tmp_path / "cli_stage"
    out_cat = tmp_path / "cli_catalog.json"
    cli_args = [
        "--pdf-summary-parquet",
        str(sum_pq_1),
        "--pdf-summary-parquet",
        str(sum_pq_2),
        "--stage-dir",
        str(stage_dir),
        "--out-catalog",
        str(out_cat),
        "--corpora-root",
        str(corpora_root),
        "--engine",
        "fast-ocr" if _LOCAL_FAST_OCR_BIN is not None else "tesseract",
        "--fast-ocr-backend",
        "apple-vision",
        "--batch-size",
        "16",
        "--workers",
        "2",
        "--max-pages",
        "60",
        "--dpi",
        "180",
        "--max-rps",
        "1.5",
        "--resume",
        "--keep-local",
        "--limit",
        "5",
    ]
    if _LOCAL_FAST_OCR_BIN is not None:
        cli_args.extend(["--fast-ocr-bin", _LOCAL_FAST_OCR_BIN])

    parsed = build_parser().parse_args(cli_args)
    assert len(parsed.pdf_summary_parquet) == 2
    assert parsed.batch_size == 16
    assert parsed.max_pages == 60
    assert parsed.resume is True

    rc = main(cli_args)
    assert rc == 0
    assert local_pdf.is_file()
    cat_doc = json.loads(out_cat.read_text(encoding="utf-8"))
    assert_no_private_leaks(cat_doc, label="cli_catalog.json")
    assert cat_doc["summary"]["local_reused_files"] == 1
    assert cat_doc["summary"]["r2_downloaded_files"] == 0
    assert cat_doc["summary"]["processed_files"] == 1
    assert cat_doc["summary"]["table_rows_extracted"] >= 2
    if _LOCAL_FAST_OCR_BIN is not None:
        assert cat_doc["extractor_tool"] == "fast-ocr-apple-vision"
        assert os.path.basename(_LOCAL_FAST_OCR_BIN) not in json.dumps(cat_doc).replace(
            "fast-ocr", ""
        )


def test_normalize_r2_archive_pdfs_ocr_provenance_public_private_and_empty_runs(
    tmp_path: Path,
) -> None:
    """archive_pdf_ocr passes audit_silver_directory(require_documented_provenance=True)."""
    scan_pdf = _make_image_only_pdf(
        [
            [
                "2024 Official Precinct Canvass",
                "Precinct                Ballots        Votes",
                "Precinct One            1,100          1,095",
                "County Total            1,100          1,095",
            ]
        ],
        tmp_path / "member_canvass.pdf",
    )
    zip_path = tmp_path / "canvass_bundle.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(scan_pdf, arcname="reports/member_canvass.pdf")
    zip_bytes = zip_path.read_bytes()

    parent_key = "raw/co/canvass_bundle.zip"
    member_key = f"{parent_key}::reports/member_canvass.pdf"
    fake_client = _FakeR2Client({parent_key: zip_bytes})
    summary_df = pd.DataFrame(
        [_make_summary_row(member_key, sha256="a" * 64)],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )
    empty_df = pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
    engine = "fast-ocr" if _LOCAL_FAST_OCR_BIN is not None else "tesseract"

    for private_enclave in (False, True):
        vis = "private" if private_enclave else "public"
        prefix = "silver_private/v1" if private_enclave else "silver/v1"

        # 1. Populated archive run
        root_pop = tmp_path / f"pop_{vis}"
        out_pop = root_pop / prefix / "pdf_reports"
        cat_pop = run_archive_pdfs_ocr(
            summary_df,
            out_dir=out_pop,
            summary_filename="arch_pdf_ocr_summary.parquet",
            tables_filename="arch_pdf_ocr_tables.parquet",
            client=fake_client,  # type: ignore[arg-type]
            engine=engine,
            fast_ocr_bin=_LOCAL_FAST_OCR_BIN,
            fast_ocr_backend="apple-vision",
            min_free_gib=0.01,
            private_enclave=private_enclave,
        )
        assert cat_pop["summary"]["total_silver_documents"] == 1
        for fname in (
            "arch_pdf_ocr_summary.parquet.sha256.json",
            "arch_pdf_ocr_tables.parquet.sha256.json",
        ):
            rec = json.loads((out_pop / fname).read_text(encoding="utf-8"))
            assert rec["adapter_id"] == "archive_pdf_ocr"
            assert rec["parser_version"] == adapter_parser_version("archive_pdf_ocr")
            assert rec["visibility"] == vis
            assert rec["silver_r2_key"] == f"{prefix}/pdf_reports/{fname[:-12]}"

        audit_pop = audit_silver_directory(
            root_pop / prefix,
            visibility=vis,
            require_receipts=True,
            require_documented_provenance=True,
        )
        assert audit_pop["p0_failure_count"] == 0, (vis, audit_pop["p0_failures"])
        assert audit_pop["verdict"] == "PASS"

        # 2. Empty run (total_parents == 0) must still emit valid fallback lineage!
        root_empty = tmp_path / f"empty_{vis}"
        out_empty = root_empty / prefix / "pdf_reports"
        cat_empty = run_archive_pdfs_ocr(
            empty_df,
            out_dir=out_empty,
            summary_filename="arch_pdf_ocr_summary.parquet",
            tables_filename="arch_pdf_ocr_tables.parquet",
            client=fake_client,  # type: ignore[arg-type]
            engine=engine,
            fast_ocr_bin=_LOCAL_FAST_OCR_BIN,
            fast_ocr_backend="apple-vision",
            min_free_gib=0.01,
            private_enclave=private_enclave,
        )
        assert cat_empty["summary"]["total_silver_documents"] == 0
        for fname in (
            "arch_pdf_ocr_summary.parquet.sha256.json",
            "arch_pdf_ocr_tables.parquet.sha256.json",
        ):
            rec = json.loads((out_empty / fname).read_text(encoding="utf-8"))
            assert rec["adapter_id"] == "archive_pdf_ocr"
            assert rec["parser_version"] == adapter_parser_version("archive_pdf_ocr")
            assert rec["visibility"] == vis
            assert rec["silver_r2_key"] == f"{prefix}/pdf_reports/{fname[:-12]}"
            assert rec["extra_meta"]["derived_from"] == [
                f"{prefix}/pdf_reports/pdf_document_summary.parquet"
            ]

        audit_empty = audit_silver_directory(
            root_empty / prefix,
            visibility=vis,
            require_receipts=True,
            require_documented_provenance=True,
        )
        assert audit_empty["p0_failure_count"] == 0, (vis, audit_empty["p0_failures"])
        assert audit_empty["verdict"] == "PASS"


def test_normalize_r2_pdf_ocr_s1_remap_and_empty_derived_from_provenance(
    tmp_path: Path,
) -> None:
    """pdf_ocr admits S1 pdf_report remaps, blocks gates/dups/mislabels, & uses derived_from."""
    fl_remap_pdf = (
        "raw/fetched-tier-bc/tier14_greedy_wave5/aud_MO/"
        "57de30_MST-2026-Post-Election-Audit-Report.pdf"
    )
    in_remap_pdf = "raw/fetched-tier-bc/tier4_serp_in/cvr/in_carroll_2022_cvr.pdf"
    unremapped_mislabel = next(
        k
        for k in KNOWN_MISLABELED_MIRROR_KEYS
        if lookup_mirror_quarantine_or_remap(k)[0] is not None
    )
    dup_key = next(iter(KNOWN_DUPLICATE_MIRROR_KEYS))
    manual_gate = next(iter(KNOWN_MANUAL_REVIEW_GATES))

    rows_df = pd.DataFrame(
        [
            _make_summary_row(fl_remap_pdf, sha256="1" * 64),
            _make_summary_row(in_remap_pdf, sha256="2" * 64),
            _make_summary_row(unremapped_mislabel, sha256="3" * 64),
            _make_summary_row(dup_key, sha256="4" * 64),
            _make_summary_row(manual_gate, sha256="5" * 64),
        ],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )
    cands, pre_skipped = select_ocr_candidates(
        rows_df,
        extra_quarantine={fl_remap_pdf: "MISLABELED_STATE"},
    )
    assert [c["source_r2_key"] for c in cands] == sorted([fl_remap_pdf, in_remap_pdf])
    assert {s["r2_key"] for s in pre_skipped} == {unremapped_mislabel, dup_key, manual_gate}

    # 1. Empty run records derived_from (NOT source_r2_keys) and passes Gate-2 audit!
    stage_empty = tmp_path / "stage_empty_pdf_ocr"
    empty_df = pd.DataFrame(columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
    engine = "fast-ocr" if _LOCAL_FAST_OCR_BIN is not None else "tesseract"
    cat_empty = run_pdf_ocr_batch(
        empty_df,
        client=_FakeR2Client({}),  # type: ignore[arg-type]
        stage_dir=stage_empty,
        engine=engine,
        fast_ocr_bin=_LOCAL_FAST_OCR_BIN,
        fast_ocr_backend="apple-vision",
        min_free_gib=0.01,
        keep_local=True,
    )
    assert cat_empty["summary"]["total_silver_documents"] == 0
    out_empty = stage_empty / "silver" / "v1" / "pdf_reports"
    for fname in ("pdf_ocr_summary.parquet.sha256.json", "pdf_ocr_tables.parquet.sha256.json"):
        rec = json.loads((out_empty / fname).read_text(encoding="utf-8"))
        assert rec["extra_meta"]["derived_from"] == [
            "silver/v1/pdf_reports/pdf_document_summary.parquet"
        ]
        assert "source_r2_keys" not in rec["extra_meta"]

    audit_empty = audit_silver_directory(
        stage_empty / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit_empty["p0_failure_count"] == 0, audit_empty["p0_failures"]
    assert audit_empty["verdict"] == "PASS"

    # 2. End-to-end S1-remapped PDF run stamps remap lineage & passes Gate-2 audit!
    scan_pdf = _make_image_only_pdf(
        [
            [
                "Clay County 2026 Post-Election Audit",
                "Precinct                  Audited        Verified",
                "Precinct 101              1,500          1,500",
                "County Total              1,500          1,500",
            ]
        ],
        tmp_path / "clay_fl_audit.pdf",
    )
    stage_remap = tmp_path / "stage_remap_pdf_ocr"
    cat_remap = run_pdf_ocr_batch(
        pd.DataFrame(
            [_make_summary_row(fl_remap_pdf, sha256="1" * 64)],
            columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
        ),
        client=_FakeR2Client({fl_remap_pdf: scan_pdf.read_bytes()}),  # type: ignore[arg-type]
        stage_dir=stage_remap,
        engine=engine,
        fast_ocr_bin=_LOCAL_FAST_OCR_BIN,
        fast_ocr_backend="apple-vision",
        min_free_gib=0.01,
        keep_local=True,
    )
    assert cat_remap["summary"]["processed_files"] == 1
    out_remap = stage_remap / "silver" / "v1" / "pdf_reports"
    sum_rec = json.loads((out_remap / "pdf_ocr_summary.parquet.sha256.json").read_text("utf-8"))
    assert sum_rec["extra_meta"]["remapped_from_r2_key"] == fl_remap_pdf
    assert sum_rec["extra_meta"]["remap_state"] == "FL"
    assert sum_rec["extra_meta"]["remap_reason"]

    audit_remap = audit_silver_directory(
        stage_remap / "silver" / "v1",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit_remap["p0_failure_count"] == 0, audit_remap["p0_failures"]
    assert audit_remap["verdict"] == "PASS"


def test_fast_ocr_missing_or_non_bool_complete_fails_closed_with_pii_scan(
    tmp_path: Path,
) -> None:
    """Missing or non-bool 'complete' excludes page text while still scanning for PII."""
    pdf_missing = _make_image_only_pdf([["Missing complete"]], tmp_path / "missing_complete.pdf")
    pdf_string_flag = _make_image_only_pdf([["String flag"]], tmp_path / "string_flag.pdf")
    pdf_missing_pii = _make_image_only_pdf([["Missing complete PII"]], tmp_path / "missing_pii.pdf")
    shim = _make_fake_fast_ocr_cli(
        tmp_path / "fake_fast_ocr_missing_complete.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]

results = []
for inp in inputs:
    name = Path(inp).name
    if name == "missing_complete.pdf":
        results.append({
            "input": inp,
            "page_index": 0,
            "backend_used": "apple-vision:accurate:b1",
            "finish_reason": "stop",
            "text": (
                "| County | Votes |\\n"
                "| --- | ---: |\\n"
                "| Adams County | 999 |"
            ),
            "raw_text": "",
        })
    elif name == "string_flag.pdf":
        results.append({
            "input": inp,
            "page_index": 0,
            "backend_used": "apple-vision:accurate:b1",
            "finish_reason": "length",
            "complete": "false",
            "text": (
                "| County | Votes |\\n"
                "| --- | ---: |\\n"
                "| Boulder County | 888 |"
            ),
            "raw_text": "",
        })
    elif name == "missing_pii.pdf":
        results.append({
            "input": inp,
            "page_index": 0,
            "backend_used": "apple-vision:accurate:b1",
            "finish_reason": "stop",
            "text": "Voter Registration Number | Date of Birth | SSN | Residential Address",
            "raw_text": "Jane Doe 01/01/1980 123-45-6789 100 Main St",
        })

out_path.write_text(
    json.dumps({"backend": "auto", "page_count": len(results), "results": results}),
    encoding="utf-8",
)
sys.exit(0)
""",
    )

    out = ocr_pdf_batch_fast_ocr(
        [
            PdfOcrJob(pdf_missing, "raw/co/missing_complete.pdf", "a" * 64),
            PdfOcrJob(pdf_string_flag, "raw/co/string_flag.pdf", "b" * 64),
            PdfOcrJob(pdf_missing_pii, "raw/co/missing_pii.pdf", "c" * 64),
        ],
        fast_ocr_bin=shim,
        backend="auto",
        max_pages=10,
    )

    miss_df, miss_sum = out["raw/co/missing_complete.pdf"]
    str_df, str_sum = out["raw/co/string_flag.pdf"]
    pii_df, pii_sum = out["raw/co/missing_pii.pdf"]
    assert (miss_df.empty, miss_sum["needs_ocr"], miss_sum["table_rows_extracted"]) == (
        True,
        True,
        0,
    )
    assert miss_sum["pii_flagged"] is False
    assert (str_df.empty, str_sum["needs_ocr"], str_sum["table_rows_extracted"]) == (True, True, 0)
    assert (pii_df.empty, pii_sum["pii_flagged"], pii_sum["title_preview"]) == (True, True, "")
    assert pii_sum["table_rows_extracted"] == 0
