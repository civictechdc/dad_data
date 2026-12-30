"""Fail-closed unit tests & negative controls for PDF integrity, resume, O(N) shards & PII."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
from typing import Any

import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import R2ObjectInfo, StreamVerificationResult, verify_etag_and_size
from r2_silver_intake.cli._pdf_ocr_checkpoint import CHECKPOINT_FILENAME
from r2_silver_intake.cli.build_raw_invalid_inventory import classify_error_reason
from r2_silver_intake.cli.normalize_r2_pdf_ocr import (
    run_pdf_ocr_batch,
    select_ocr_candidates,
)
from r2_silver_intake.cli.raw_disposition_taxonomy import (
    assert_manifest_pii_dispositions,
    classify_raw_object_disposition,
    detect_enclave_pii_marker,
)
from r2_silver_intake.cli.reconcile_raw_archive import (
    reconcile_raw_archive,
    verify_reconciliation,
)
from r2_silver_intake.intake.adapters.pdf_integrity import (
    assess_pdf_page_completeness,
    is_multipart_pdf_key,
    validate_pdf_file,
    validate_pdf_zip_size,
)
from r2_silver_intake.intake.adapters.pdf_ocr import (
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PdfOcrJob,
    ocr_pdf_batch_fast_ocr,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    extract_pdf_document,
    extract_pdf_pages_poppler,
)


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
        pnum = 4 + 2 * i
        cnum = pnum + 1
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


def _make_summary_row(
    r2_key: str,
    *,
    sha256: str,
    needs_ocr: bool = True,
    pii_flagged: bool = False,
) -> dict[str, Any]:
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
        "pii_flagged": pii_flagged,
        "detected_years_json": "[]",
        "table_rows_extracted": 0,
        "title_preview": "",
        "extractor_tool": "poppler-pdftotext-layout",
    }


def _make_fake_fast_ocr(script_path: Path, body: str) -> Path:
    script_path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR)
    return script_path


class _FakeR2:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
        self.downloaded: list[str] = []

    def download_to_file(self, key: str, dest_path: Path) -> None:
        self.downloaded.append(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])


def _hashes(payload: bytes) -> tuple[str, str, int]:
    return hashlib.sha256(payload).hexdigest(), hashlib.md5(payload).hexdigest(), len(payload)


def test_pdf_integrity_rejects_truncated_missing_header_empty_and_oversized(tmp_path: Path) -> None:
    valid_pdf = _write_minimal_text_pdf([["2024 Official Report"]], tmp_path / "valid.pdf")
    assert validate_pdf_file(valid_pdf) == valid_pdf.stat().st_size

    # Planted negative control 1: truncated PDF cut off before %%EOF (simulates 1 MiB cut-off).
    truncated = tmp_path / "truncated_1mib.pdf"
    raw = valid_pdf.read_bytes()
    truncated.write_bytes(raw[: raw.index(b"%%EOF")])
    with pytest.raises(ValueError, match="missing %%EOF"):
        validate_pdf_file(truncated)
    with pytest.raises(ValueError, match="missing %%EOF"):
        extract_pdf_pages_poppler(truncated)
    with pytest.raises(ValueError, match="missing %%EOF"):
        extract_pdf_document(truncated, source_r2_key="raw/co/truncated.pdf")

    # Planted negative control 2: missing %PDF- header.
    bad_hdr = tmp_path / "not_pdf.pdf"
    bad_hdr.write_bytes(b"<html>403 Forbidden</html>\n%%EOF\n")
    with pytest.raises(ValueError, match="%PDF- header"):
        validate_pdf_file(bad_hdr)

    # Planted negative control 3: empty 0-byte PDF.
    empty_pdf = tmp_path / "empty.pdf"
    empty_pdf.write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        validate_pdf_file(empty_pdf)

    # Planted negative control 4: PDF and ZIP max-byte caps fail closed.
    with pytest.raises(ValueError, match="max_pdf_bytes"):
        validate_pdf_file(valid_pdf, max_bytes=32)

    fake_zip = tmp_path / "huge.zip"
    fake_zip.write_bytes(b"PK\x03\x04" + b"0" * 100)
    with pytest.raises(ValueError, match="max_zip_bytes"):
        validate_pdf_zip_size(fake_zip, max_bytes=50)


def test_fast_ocr_timeout_and_missing_pages_never_mark_needs_ocr_false(tmp_path: Path) -> None:
    pdf = _write_minimal_text_pdf([["Page 1"], ["Page 2"]], tmp_path / "two_page.pdf")
    shim = _make_fake_fast_ocr(
        tmp_path / "fake_timeout.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
results = [
    {
        "input": inputs[0],
        "page_index": 0,
        "complete": True,
        "finish_reason": "stop",
        "text": (
            "2024 Official Audit\\n"
            + ("A" * 200)
            + "\\n| County | Votes |\\n| --- | ---: |\\n| Adams | 100 |"
        ),
        "raw_text": "",
    },
    {
        "input": inputs[0],
        "page_index": 1,
        "complete": False,
        "finish_reason": "timeout",
        "text": "",
        "raw_text": "",
    },
]
out_path.write_text(json.dumps({"results": results}), encoding="utf-8")
sys.exit(2)
""",
    )
    out = ocr_pdf_batch_fast_ocr(
        [PdfOcrJob(pdf, "raw/co/two_page.pdf", "1" * 64)],
        fast_ocr_bin=shim,
        max_pages=10,
    )
    df, summary = out["raw/co/two_page.pdf"]
    assert summary["needs_ocr"] is True
    assert summary["complete"] is False
    assert summary["timed_out_pages"] == [2]
    assert summary["page_failure_status"] == "timed_out"
    assert summary["pages_total"] == 2
    assert summary["pages_processed"] == 2
    assert df.empty

    # Missing page from fast-ocr JSON payload also fails closed.
    shim_missing_pg = _make_fake_fast_ocr(
        tmp_path / "fake_missing_pg.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
results = [
    {
        "input": inputs[0],
        "page_index": 0,
        "complete": True,
        "finish_reason": "stop",
        "text": "2024 Official Audit " + ("B" * 200),
        "raw_text": "",
    }
]
out_path.write_text(json.dumps({"results": results}), encoding="utf-8")
sys.exit(0)
""",
    )
    out_miss = ocr_pdf_batch_fast_ocr(
        [PdfOcrJob(pdf, "raw/co/two_page.pdf", "1" * 64)],
        fast_ocr_bin=shim_missing_pg,
        max_pages=10,
    )
    _, miss_sum = out_miss["raw/co/two_page.pdf"]
    assert miss_sum["needs_ocr"] is True
    assert miss_sum["complete"] is False
    assert miss_sum["incomplete_pages"] == [2]
    assert miss_sum["page_failure_status"] == "incomplete"


def test_tesseract_page_timeout_records_timed_out_status_and_needs_ocr_true(
    tmp_path: Path,
) -> None:
    pdf = _write_minimal_text_pdf(
        [
            ["2024 Official Canvass " + ("Alpha " * 25)],
            ["2024 Official Canvass " + ("Beta " * 25)],
        ],
        tmp_path / "tess_timeout.pdf",
    )
    # Use a tiny timeout so real tesseract call times out cleanly without monkey-patching.
    # Also test the pure completeness helper for mixed page 1 ok / page 2 timeout.
    comp = assess_pdf_page_completeness(
        total_pages=2,
        extracted_pages=2,
        max_pages=10,
        mean_chars=450.0,
        min_chars_per_page=50.0,
        timed_out_pages=[2],
    )
    assert comp["needs_ocr"] is True
    assert comp["complete"] is False
    assert comp["page_failure_status"] == "timed_out"
    assert comp["timed_out_pages"] == [2]

    # Create a tiny PATH wrapper for tesseract that sleeps on the 2nd page only via state file.
    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()
    counter_file = tmp_path / "tess_count.txt"
    fake_tess = bin_dir / "tesseract"
    fake_tess.write_text(
        f"#!{sys.executable}\n"
        "import sys, time\n"
        "from pathlib import Path\n"
        f"cf = Path({str(counter_file)!r})\n"
        "n = int(cf.read_text()) + 1 if cf.exists() else 1\n"
        "cf.write_text(str(n))\n"
        "if n == 2:\n"
        "    time.sleep(5.0)\n"
        "sys.stdout.write('2024 Official Audit Summary ' + ('X' * 200))\n",
        encoding="utf-8",
    )
    fake_tess.chmod(fake_tess.stat().st_mode | stat.S_IXUSR)

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json, sys; "
                "from pathlib import Path; "
                "from r2_silver_intake.intake.adapters.pdf_ocr import ocr_pdf_to_tables; "
                f"df, s = ocr_pdf_to_tables(Path({str(pdf)!r}), "
                "source_r2_key='raw/co/tess_timeout.pdf', source_sha256='1'*64, "
                "engine='tesseract', page_timeout_sec=1.5); "
                "print(json.dumps({'empty': df.empty, 's': s}))"
            ),
        ],
        env={
            "PATH": f"{bin_dir}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["empty"] is True
    assert payload["s"]["needs_ocr"] is True
    assert payload["s"]["complete"] is False
    assert payload["s"]["timed_out_pages"] == [2]
    assert payload["s"]["page_failure_status"] == "timed_out"


def test_max_pages_truncation_is_explicit_in_pdf_tables_and_ocr(tmp_path: Path) -> None:
    pdf = _write_minimal_text_pdf(
        [
            [
                "2024 Official Audit Report Page 1 " + ("Data " * 25),
                "Adams County                1,250     1,248",
            ],
            ["2024 Official Audit Report Page 2 " + ("More " * 30)],
        ],
        tmp_path / "two_pages_text.pdf",
    )
    # Born-digital > max_pages keeps needs_ocr=False & preserves digital tables while
    # explicitly marking truncated=True and complete=False.
    res = extract_pdf_document(pdf, source_r2_key="raw/co/two_pages_text.pdf", max_pages=1)
    assert res.needs_ocr is False
    assert res.summary["truncated"] is True
    assert res.summary["complete"] is False
    assert res.summary["pages_total"] == 2
    assert res.summary["pages_processed"] == 1
    assert res.summary["page_failure_status"] == "truncated"
    assert len(res.table_rows) == 1
    assert res.table_rows[0]["label_col"] == "Adams County"


def test_resume_invalidated_by_sha_engine_version_dpi_and_persists_normal_checkpoints(
    tmp_path: Path,
) -> None:
    pdf_ok = _write_minimal_text_pdf([["Official Canvass"]], tmp_path / "ok.pdf")
    pdf_pii = _write_minimal_text_pdf([["PII Roster"]], tmp_path / "pii.pdf")
    pdf_b2 = _write_minimal_text_pdf([["Batch 2 Doc"]], tmp_path / "b2.pdf")
    pdf_b3 = _write_minimal_text_pdf([["Batch 3 Doc"]], tmp_path / "b3.pdf")
    shim = _make_fake_fast_ocr(
        tmp_path / "fake_fast_ocr_resume.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
results = []
for inp in inputs:
    raw = Path(inp).read_bytes()
    is_pii = b"PII Roster" in raw
    text = (
        "Voter Registration Number SSN 123-45-6789 Date of Birth"
        if is_pii
        else (
            "2024 Official Report\\n"
            + ("Text " * 20)
            + "\\n| County | Votes |\\n| --- | ---: |\\n| Adams | 500 |"
        )
    )
    results.append(
        {
            "input": inp,
            "page_index": 0,
            "complete": True,
            "finish_reason": "stop",
            "text": text,
            "raw_text": "",
        }
    )
out_path.write_text(json.dumps({"results": results}), encoding="utf-8")
sys.exit(0)
""",
    )

    blobs = {
        "raw/co/doc_a.pdf": pdf_ok.read_bytes(),
        "raw/co/doc_b_pii.pdf": pdf_pii.read_bytes(),
        "raw/co/doc_c.pdf": pdf_b2.read_bytes(),
        "raw/co/doc_d.pdf": pdf_b3.read_bytes(),
    }
    fake_r2 = _FakeR2(blobs)
    df = pd.DataFrame(
        [
            _make_summary_row("raw/co/doc_a.pdf", sha256="a" * 64),
            _make_summary_row("raw/co/doc_b_pii.pdf", sha256="b" * 64),
            _make_summary_row("raw/co/doc_c.pdf", sha256="c" * 64),
            _make_summary_row("raw/co/doc_d.pdf", sha256="d" * 64),
        ],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )

    stage = tmp_path / "stage"
    # Normal run (resume=False!) MUST persist JSONL checkpoint incl. PII disposition & write
    # bounded non-quadratic batch shards (4 docs, batch_size=2 -> 2 shards, 4 rows sharded once).
    cat1 = run_pdf_ocr_batch(
        df,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        batch_size=2,
        workers=1,
        dpi=180,
        resume=False,
        keep_local=True,
    )
    assert cat1["summary"]["batch_shards_written"] == 2
    assert cat1["summary"]["summary_rows_sharded"] == 3  # 3 clean docs written ONCE (not 2+3=5!)
    assert cat1["summary"]["checkpoint_records_written"] == 4
    ckpt_path = stage / CHECKPOINT_FILENAME
    assert ckpt_path.is_file()
    ckpt_rows = [json.loads(ln) for ln in ckpt_path.read_text(encoding="utf-8").splitlines()]
    by_key = {r["source_r2_key"]: r for r in ckpt_rows}
    assert by_key["raw/co/doc_b_pii.pdf"]["disposition"] == "pii_blocked"
    assert by_key["raw/co/doc_a.pdf"]["ocr_version"] == "pdf_ocr@v1"

    # Verify final Parquet metadata has bounded row groups and NO statistics bloat.
    tbl_pf = pq.ParquetFile(stage / "silver" / "v1" / "pdf_reports" / "pdf_ocr_tables.parquet")
    assert tbl_pf.metadata.row_group(0).column(0).is_stats_set is False

    # Same (key, sha, engine, version, dpi) -> resume skips ALL 4 (3 complete + 1 pii_blocked).
    fake_r2.downloaded.clear()
    cat_same = run_pdf_ocr_batch(
        df,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        batch_size=2,
        workers=1,
        dpi=180,
        resume=True,
        keep_local=True,
    )
    assert fake_r2.downloaded == []
    assert cat_same["summary"]["eligible_candidates"] == 0

    # Planted negative control 1: changed SHA on doc_a forces re-OCR of doc_a ONLY.
    df_sha = df.copy()
    df_sha.loc[df_sha["source_r2_key"] == "raw/co/doc_a.pdf", "source_sha256"] = "9" * 64
    fake_r2.downloaded.clear()
    run_pdf_ocr_batch(
        df_sha,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        batch_size=2,
        workers=1,
        dpi=180,
        resume=True,
        keep_local=True,
    )
    assert fake_r2.downloaded == ["raw/co/doc_a.pdf"]

    # Planted negative control 2: changed DPI invalidates skip for ALL docs.
    fake_r2.downloaded.clear()
    cat_dpi = run_pdf_ocr_batch(
        df,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        batch_size=2,
        workers=1,
        dpi=300,
        resume=True,
        keep_local=True,
    )
    assert len(fake_r2.downloaded) == 4
    assert cat_dpi["summary"]["resumed_existing_keys"] == 0

    # Planted negative control 3: changed ocr_version invalidates skip.
    fake_r2.downloaded.clear()
    cat_ver = run_pdf_ocr_batch(
        df,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v2",
        batch_size=2,
        workers=1,
        dpi=300,
        resume=True,
        keep_local=True,
    )
    assert len(fake_r2.downloaded) == 4
    assert cat_ver["summary"]["resumed_existing_keys"] == 0

    # Planted negative control 4: changed engine/backend invalidates skip.
    fake_r2.downloaded.clear()
    cat_eng = run_pdf_ocr_batch(
        df,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="ovis",
        ocr_version="pdf_ocr@v2",
        batch_size=2,
        workers=1,
        dpi=300,
        resume=True,
        keep_local=True,
    )
    assert len(fake_r2.downloaded) == 4
    assert cat_eng["summary"]["resumed_existing_keys"] == 0


def test_multipart_pdf_parts_explicitly_skipped_and_deferred_not_corrupt() -> None:
    part_key = "raw/fetched-tier-bc/tier4_serp_tx/tx_big_cvr.pdf.part000"
    normal_key = "raw/fetched-tier-bc/tier4_serp_tx/tx_small.pdf"
    assert is_multipart_pdf_key(part_key) is True
    assert is_multipart_pdf_key(normal_key) is False

    df = pd.DataFrame(
        [
            _make_summary_row(part_key, sha256="1" * 64),
            _make_summary_row(normal_key, sha256="2" * 64),
        ],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )
    cands, pre_skipped = select_ocr_candidates(df)
    assert [c["source_r2_key"] for c in cands] == [normal_key]
    assert pre_skipped == [{"r2_key": part_key, "reason": "multipart_pdf_unsupported"}]

    st, _ = classify_error_reason(part_key, "multipart_pdf_unsupported")
    assert st == "unverified_rind_or_deferred"
    st_eof, _ = classify_error_reason(normal_key, "truncated_pdf_missing_eof")
    assert st_eof == "invalid_corrupt_or_truncated"
    st_hdr, _ = classify_error_reason(normal_key, "invalid_pdf_header")
    assert st_hdr == "invalid_corrupt_or_truncated"


def test_pii_disposition_guard_routes_to_ring1_and_fails_closed_on_standard_raw() -> None:
    cases = [
        ("raw/fetched-tier-bc/tier4_serp_tx/county_roster_pii.pdf", {}),
        ("raw/fetched-tier-bc/tier4_serp_co/county_report.pdf", {"verdict": "PII_CONFIRMED"}),
        (
            "raw/fetched-tier-bc/tier4_serp_ga/county_scan.pdf",
            {"contains_possible_voter_pii": True},
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_fl/county_archive.zip",
            {"reason": "contains_possible_voter_pii"},
        ),
        (
            "companions-cache/standalone_pii.pdf",
            {"disposition": "standard_raw"},
        ),
    ]
    for rk, meta in cases:
        assert detect_enclave_pii_marker(rk, entry_metadata=meta) is not None
        disp = classify_raw_object_disposition(rk, entry_metadata=meta)
        assert disp.disposition == "ring1_enclave_permanent"
        assert disp.allow_public_silver is False

    # Non-PII substring words like "opinion" or "pioneer" must not false-positive.
    assert detect_enclave_pii_marker("raw/co/opinion_letter_pioneer.pdf") is None
    assert (
        classify_raw_object_disposition("raw/co/opinion_letter_pioneer.pdf").disposition
        == "standard_raw"
    )

    # Planted negative control: manifest validator fails closed if tagged standard_raw!
    for bad_entry in (
        {"r2_key": "raw/co/voter_extract_pii.pdf", "disposition": "standard_raw"},
        {
            "r2_key": "raw/co/clean_name.pdf",
            "disposition": "standard_raw",
            "verdict": "PII_CONFIRMED",
        },
        {
            "r2_key": "raw/co/clean_name2.pdf",
            "disposition": "standard_raw",
            "contains_possible_voter_pii": True,
        },
    ):
        with pytest.raises(ValueError, match="ring1_enclave_permanent"):
            assert_manifest_pii_dispositions({"objects": [bad_entry]})

    # End-to-end reconcile_raw_archive promotes _pii PDF to ring1_enclave_permanent
    # and verify_reconciliation rejects tampered standard_raw manifest.
    blobs = {
        "raw/fetched-tier-bc/tier4_serp_tx/county_roster_pii.pdf": b"%PDF-1.4\n%%EOF\n",
        "raw/fetched-tier-bc/tier4_serp_tx/public_report.pdf": b"%PDF-1.4\n%%EOF\n",
    }
    live = [R2ObjectInfo(key=k, size=len(v), etag=_hashes(v)[1]) for k, v in blobs.items()]

    def _fetch(
        key: str,
        expected_size: int | None,
        expected_etag: str | None,
        cap: int,
    ) -> StreamVerificationResult:
        raw = blobs[key]
        sha_hex, md5_hex, sz = _hashes(raw)
        verify_etag_and_size(
            key=key,
            expected_size=expected_size,
            actual_size=sz,
            expected_etag=expected_etag,
            actual_md5=md5_hex,
        )
        return StreamVerificationResult(key=key, size=sz, sha256=sha_hex, md5=md5_hex, etag=md5_hex)

    manifest, _, _ = reconcile_raw_archive(live_objects=live, stream_fetcher=_fetch)
    by_rk = {o["r2_key"]: o for o in manifest["objects"]}
    assert (
        by_rk["raw/fetched-tier-bc/tier4_serp_tx/county_roster_pii.pdf"]["disposition"]
        == "ring1_enclave_permanent"
    )
    assert (
        by_rk["raw/fetched-tier-bc/tier4_serp_tx/public_report.pdf"]["disposition"]
        == "standard_raw"
    )

    tampered = json.loads(json.dumps(manifest))
    for obj in tampered["objects"]:
        if obj["r2_key"].endswith("county_roster_pii.pdf"):
            obj["disposition"] = "standard_raw"
    with pytest.raises(ValueError, match="ring1_enclave_permanent"):
        verify_reconciliation(manifest=tampered, live_objects=live)


def test_tesseract_normal_run_persists_checkpoint_and_pii_dispositions(tmp_path: Path) -> None:
    pdf_a = _write_minimal_text_pdf([["2024 Official Report"]], tmp_path / "tess_a.pdf")
    pdf_pii = _write_minimal_text_pdf([["PII Roster"]], tmp_path / "tess_pii.pdf")
    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()
    fake_tess = bin_dir / "tesseract"
    counter_file = tmp_path / "tess_ckpt_count.txt"
    fake_tess.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "from pathlib import Path\n"
        f"cf = Path({str(counter_file)!r})\n"
        "n = int(cf.read_text()) + 1 if cf.exists() else 1\n"
        "cf.write_text(str(n))\n"
        "if n == 2:\n"
        "    sys.stdout.write('Voter Registration Number SSN 123-45-6789 Date of Birth')\n"
        "else:\n"
        "    sys.stdout.write('2024 Official Audit Summary ' + ('X' * 200))\n",
        encoding="utf-8",
    )
    fake_tess.chmod(fake_tess.stat().st_mode | stat.S_IXUSR)

    stage = tmp_path / "tess_stage"
    blobs_dir = tmp_path / "blobs"
    blobs_dir.mkdir()
    (blobs_dir / "tess_a.pdf").write_bytes(pdf_a.read_bytes())
    (blobs_dir / "tess_pii.pdf").write_bytes(pdf_pii.read_bytes())

    script = (
        "import json\n"
        "from pathlib import Path\n"
        "import pandas as pd\n"
        "from r2_silver_intake.cli.normalize_r2_pdf_ocr import run_pdf_ocr_batch\n"
        "from r2_silver_intake.intake.adapters.pdf_ocr import PDF_DOCUMENT_SUMMARY_COLUMNS\n"
        "class FakeR2:\n"
        "    def download_to_file(self, key, dest):\n"
        f"        src = Path({str(blobs_dir)!r}) / Path(key).name\n"
        "        dest.parent.mkdir(parents=True, exist_ok=True)\n"
        "        dest.write_bytes(src.read_bytes())\n"
        "df = pd.DataFrame([\n"
        "    dict(source_r2_key='raw/co/tess_a.pdf', source_sha256='1'*64,"
        " source_group='t', source_trust='official_or_primary',"
        " doc_category='official_election_pdf', page_count=1, extracted_pages=1,"
        " mean_chars_per_page=0.0, needs_ocr=True, pii_flagged=False,"
        " detected_years_json='[]', table_rows_extracted=0, title_preview='',"
        " extractor_tool='poppler-pdftotext-layout'),\n"
        "    dict(source_r2_key='raw/co/tess_pii.pdf', source_sha256='2'*64,"
        " source_group='t', source_trust='official_or_primary',"
        " doc_category='official_election_pdf', page_count=1, extracted_pages=1,"
        " mean_chars_per_page=0.0, needs_ocr=True, pii_flagged=False,"
        " detected_years_json='[]', table_rows_extracted=0, title_preview='',"
        " extractor_tool='poppler-pdftotext-layout'),\n"
        "], columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))\n"
        f"cat = run_pdf_ocr_batch(df, client=FakeR2(), stage_dir=Path({str(stage)!r}), "
        "engine='tesseract', batch_size=1, workers=1, resume=False, keep_local=True)\n"
        "print(json.dumps(cat['summary']))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env={
            "PATH": f"{bin_dir}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    summary = json.loads(proc.stdout.strip().splitlines()[-1])
    assert summary["batch_shards_written"] == 1
    assert summary["checkpoint_records_written"] == 2
    assert summary["pii_blocked_count"] == 1
    ckpt_lines = [
        json.loads(ln)
        for ln in (stage / CHECKPOINT_FILENAME).read_text(encoding="utf-8").splitlines()
    ]
    by_k = {r["source_r2_key"]: r for r in ckpt_lines}
    assert set(by_k) == {"raw/co/tess_a.pdf", "raw/co/tess_pii.pdf"}
    assert by_k["raw/co/tess_a.pdf"]["disposition"] == "complete"
    assert by_k["raw/co/tess_pii.pdf"]["disposition"] == "pii_blocked"
    assert all(r["ocr_engine"] == "tesseract-ocr-psm6" for r in ckpt_lines)


def test_p0_cumberland_roundtrip_and_ring1_latch_and_marker_boundaries() -> None:
    from r2_silver_intake.cli.raw_disposition_taxonomy import (
        CUMBERLAND_NJ_2024_CVR_KEY,
        build_r2_dedup_dryrun_plan,
    )

    # P0-1: Cumberland NJ 2024 reconciles, verifies, and re-reconciles cleanly.
    cumb_bytes = b"synthetic-cumberland-bytes"
    de_key = "raw/fetched-tier-bc/tier1/de_statewide_abs_permanent.pdf"
    de_bytes = b"%PDF-1.4\n%%EOF\n"
    blobs = {CUMBERLAND_NJ_2024_CVR_KEY: cumb_bytes, de_key: de_bytes}
    live = [R2ObjectInfo(key=k, size=len(v), etag=_hashes(v)[1]) for k, v in blobs.items()]

    def _fetch(
        key: str,
        expected_size: int | None,
        expected_etag: str | None,
        cap: int,
    ) -> StreamVerificationResult:
        raw = blobs[key]
        sha_hex, md5_hex, sz = _hashes(raw)
        return StreamVerificationResult(key=key, size=sz, sha256=sha_hex, md5=md5_hex, etag=md5_hex)

    m1, _, _ = reconcile_raw_archive(live_objects=live, stream_fetcher=_fetch)
    by1 = {o["r2_key"]: o for o in m1["objects"]}
    assert by1[CUMBERLAND_NJ_2024_CVR_KEY]["disposition"] == "pii_fail_closed_verified"
    verify_reconciliation(manifest=m1, live_objects=live)

    # P0-3: Simulate existing manifest locking de_statewide_abs_permanent.pdf as Ring-1.
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        man_path = Path(td) / "raw_archive_manifest.v1.json"
        m1_locked = json.loads(json.dumps(m1))
        for obj in m1_locked["objects"]:
            if obj["r2_key"] == de_key:
                obj["disposition"] = "ring1_enclave_permanent"
        man_path.write_text(json.dumps(m1_locked), encoding="utf-8")

        m2, _, _ = reconcile_raw_archive(
            live_objects=live, stream_fetcher=_fetch, existing_manifest_path=man_path
        )
        by2 = {o["r2_key"]: o for o in m2["objects"]}
        assert by2[CUMBERLAND_NJ_2024_CVR_KEY]["disposition"] == "pii_fail_closed_verified"
        assert by2[de_key]["disposition"] == "ring1_enclave_permanent"
        verify_reconciliation(manifest=m2, live_objects=live)

        plan = build_r2_dedup_dryrun_plan(live_objects=live, existing_manifest=m1_locked)
        assert (
            plan["disposition_summary"]["by_disposition"]["ring1_enclave_permanent"]["files"] == 1
        )

    # P0-3 token boundary & negation controls.
    assert detect_enclave_pii_marker("raw/co/Voter Roster (PII).pdf") is not None
    assert (
        detect_enclave_pii_marker("raw/co/doc.pdf", entry_metadata={"tags": ["official", "pii"]})
        is not None
    )
    assert (
        detect_enclave_pii_marker("raw/co/doc.pdf", entry_metadata={"reason": "no_pii_detected"})
        is None
    )
    assert detect_enclave_pii_marker("raw/co/mississippii_2024.pdf") is None
    assert (
        classify_raw_object_disposition(
            "raw/co/doc.pdf", entry_metadata={"disposition": "pii_fail_closed_verified"}
        ).disposition
        == "ring1_enclave_permanent"
    )
    with pytest.raises(ValueError, match="ring1_enclave_permanent"):
        bad_obj = {"r2_key": "raw/co/Voter Roster (PII).pdf", "disposition": "standard_raw"}
        assert_manifest_pii_dispositions({"objects": [bad_obj]})


def test_p0_2_and_p1_2_resume_purges_pii_and_stale_tables_and_mismatched_receipts(
    tmp_path: Path,
) -> None:
    pdf_a = _write_minimal_text_pdf([["Doc A"]], tmp_path / "doc_a.pdf")
    pdf_b = _write_minimal_text_pdf([["Doc B"]], tmp_path / "doc_b.pdf")
    shim = _make_fake_fast_ocr(
        tmp_path / "fake_p0_2.py",
        """
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
mode = os.environ.get("FAKE_OCR_MODE", "clean")
results = []
for inp in inputs:
    raw = Path(inp).read_bytes()
    is_a = b"Doc A" in raw
    if is_a and mode == "pii":
        text = "Voter Registration Number SSN 123-45-6789 Date of Birth"
    elif is_a and mode == "zero_tables":
        text = "2024 Official Narrative Only " + ("Word " * 30)
    else:
        text = (
            "2024 Official Report\\n"
            + ("Word " * 25)
            + "\\n| County | Votes |\\n| --- | ---: |\\n| Adams | 100 |\\n| Baker | 200 |"
        )
    results.append(
        {"input": inp, "page_index": 0, "complete": True, "finish_reason": "stop", "text": text}
    )
out_path.write_text(json.dumps({"results": results}), encoding="utf-8")
sys.exit(0)
""",
    )
    blobs = {"raw/co/doc_a.pdf": pdf_a.read_bytes(), "raw/co/doc_b.pdf": pdf_b.read_bytes()}
    df_v1 = pd.DataFrame(
        [
            _make_summary_row("raw/co/doc_a.pdf", sha256="a" * 64),
            _make_summary_row("raw/co/doc_b.pdf", sha256="b" * 64),
        ],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )
    stage = tmp_path / "stage_purge"
    fake_r2 = _FakeR2(blobs)
    cat1 = run_pdf_ocr_batch(
        df_v1,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        workers=1,
        resume=False,
        keep_local=True,
    )
    assert cat1["summary"]["table_rows_extracted"] == 4

    # P1-2c: doc_a re-OCRed with new SHA yielding 0 tables -> evict its 2 stale rows.
    shim_zero = _make_fake_fast_ocr(
        tmp_path / "fake_zero.py",
        shim.read_text(encoding="utf-8").split("\n", 1)[1].replace('"clean"', '"zero_tables"'),
    )
    df_zero = df_v1.copy()
    df_zero.loc[df_zero["source_r2_key"] == "raw/co/doc_a.pdf", "source_sha256"] = "1" * 64
    cat_zero = run_pdf_ocr_batch(
        df_zero,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim_zero,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        workers=1,
        resume=True,
        keep_local=True,
    )
    out_dir = stage / "silver" / "v1" / "pdf_reports"
    tbl_zero = pd.read_parquet(out_dir / "pdf_ocr_tables.parquet")
    assert set(tbl_zero["source_r2_key"]) == {"raw/co/doc_b.pdf"}
    assert len(tbl_zero) == 2
    # P2-3: prior resume_records preserved for doc_b on --resume.
    assert {r["source_r2_key"] for r in cat_zero["resume_records"]} == {
        "raw/co/doc_a.pdf",
        "raw/co/doc_b.pdf",
    }

    # P0-2: doc_a re-OCRed with new SHA becomes pii_blocked -> purged from BOTH Parquets!
    shim_pii = _make_fake_fast_ocr(
        tmp_path / "fake_pii.py",
        shim.read_text(encoding="utf-8").split("\n", 1)[1].replace('"clean"', '"pii"'),
    )
    df_pii = df_v1.copy()
    df_pii.loc[df_pii["source_r2_key"] == "raw/co/doc_a.pdf", "source_sha256"] = "2" * 64
    run_pdf_ocr_batch(
        df_pii,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim_pii,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        workers=1,
        resume=True,
        keep_local=True,
    )
    sum_after = pd.read_parquet(out_dir / "pdf_ocr_summary.parquet")
    tbl_after = pd.read_parquet(out_dir / "pdf_ocr_tables.parquet")
    assert "raw/co/doc_a.pdf" not in set(sum_after["source_r2_key"])
    assert "raw/co/doc_a.pdf" not in set(tbl_after["source_r2_key"])
    assert list(sum_after["source_r2_key"]) == ["raw/co/doc_b.pdf"]

    # P1-2a: changing DPI invalidates mismatched prev_sum_path/prev_tbl_path.
    df_only_b = df_v1.loc[df_v1["source_r2_key"] == "raw/co/doc_b.pdf"].copy()
    run_pdf_ocr_batch(
        df_only_b,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=300,
        workers=1,
        resume=True,
        keep_local=True,
    )
    sum_dpi = pd.read_parquet(out_dir / "pdf_ocr_summary.parquet")
    assert list(sum_dpi["source_r2_key"]) == ["raw/co/doc_b.pdf"]


def test_p1_1_crash_resume_receipt_includes_shard_docs_and_filters_mixed_shards(
    tmp_path: Path,
) -> None:
    from r2_silver_intake.cli._pdf_ocr_checkpoint import (
        OcrBatchCheckpointWriter,
        load_ocr_resume_state,
    )

    stage = tmp_path / "crash_stage"
    stage.mkdir()
    writer1 = OcrBatchCheckpointWriter(
        stage_dir=stage,
        ocr_engine="fast-ocr-apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        resume=False,
    )
    sum_row_a = {
        **_make_summary_row("raw/co/crash_a.pdf", sha256="a" * 64, needs_ocr=False),
        "table_rows_extracted": 1,
    }
    tbl_a = pd.DataFrame(
        [
            {
                "source_r2_key": "raw/co/crash_a.pdf",
                "source_sha256": "a" * 64,
                "source_group": "t",
                "source_trust": "official_or_primary",
                "doc_category": "official_election_pdf",
                "page_num": 1,
                "row_index": 1,
                "label_col": "Adams",
                "cells_json": '["Adams","100"]',
                "numeric_values_json": "[100.0]",
                "is_subtotal_row": False,
            }
        ]
    )
    # Mixed batch 1: crash_a is complete, crash_retry is non-terminal needs_ocr_retry.
    sum_row_retry = {
        **_make_summary_row("raw/co/crash_retry.pdf", sha256="r" * 64, needs_ocr=True),
        "table_rows_extracted": 0,
    }
    writer1.record_batch(
        accepted=[
            ("raw/co/crash_a.pdf", "a" * 64, tbl_a, sum_row_a),
            ("raw/co/crash_retry.pdf", "r" * 64, pd.DataFrame(), sum_row_retry),
        ],
        checkpoint_events=[
            {
                "source_r2_key": "raw/co/crash_a.pdf",
                "source_sha256": "a" * 64,
                "disposition": "complete",
                "truncated": False,
            },
            {
                "source_r2_key": "raw/co/crash_retry.pdf",
                "source_sha256": "r" * 64,
                "disposition": "needs_ocr_retry",
                "truncated": False,
            },
        ],
    )
    # Simulated crash: NO final Parquet exists yet! Resume and finalize.
    rstate = load_ocr_resume_state(
        stage, ocr_engine="fast-ocr-apple-vision", ocr_version="pdf_ocr@v1", dpi=180
    )
    assert rstate.prev_sum_path is None
    writer2 = OcrBatchCheckpointWriter(
        stage_dir=stage,
        ocr_engine="fast-ocr-apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        resume=True,
        resume_state=rstate,
    )
    out_dir = stage / "silver" / "v1" / "pdf_reports"
    (_, rec_sum_path), _, stats = writer2.finalize_silver_pair(
        out_dir=out_dir,
        bucket="test-bucket",
        max_pages=60,
        pii_blocked_count=0,
        summary_r2_key="silver/v1/pdf_reports/pdf_ocr_summary.parquet",
        tables_r2_key="silver/v1/pdf_reports/pdf_ocr_tables.parquet",
        remap_meta={},
    )
    # P1-2b: non-terminal crash_retry excluded from finalized shard!
    sum_df = pd.read_parquet(out_dir / "pdf_ocr_summary.parquet")
    assert list(sum_df["source_r2_key"]) == ["raw/co/crash_a.pdf"]
    # P1-1: receipt raw_sha256, source_urls, and documents_with_tables include crash_a!
    rec = json.loads(rec_sum_path.read_text(encoding="utf-8"))
    assert rec["raw_sha256"] == {"raw/co/crash_a.pdf": "a" * 64}
    assert rec["source_urls"] == ["r2://test-bucket/raw/co/crash_a.pdf"]
    assert rec["extra_meta"]["documents_with_tables"] == 1
    assert stats["summary_rows"] == 1


def test_p1_3_and_p2_unreadable_siblings_null_page_idx_precheck_and_nan_sha(
    tmp_path: Path,
) -> None:
    from r2_silver_intake.intake.adapters.pdf_integrity import classify_pdf_error_reason

    pdf_two = _write_minimal_text_pdf([["P1"], ["P2"]], tmp_path / "two.pdf")
    pdf_bad = tmp_path / "bad.pdf"
    pdf_bad.write_bytes(b"<html>not a pdf</html>")
    # P2-4: filename containing "truncated" does not misclassify non-truncation errors.
    assert (
        classify_pdf_error_reason(ValueError("2024_truncated_report.pdf exceeds max_pdf_bytes"))
        == "pdf_exceeds_max_bytes"
    )
    # P2-5: NaN SHA in summary_df does not crash select_ocr_candidates.
    nan_df = pd.DataFrame(
        [_make_summary_row("raw/co/two.pdf", sha256=float("nan"))],  # type: ignore[arg-type]
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )
    cands, _ = select_ocr_candidates(
        nan_df,
        completed_resume_keys={("other", "x", "e", "v", 180)},
        ocr_engine="e",
        ocr_version="v",
        dpi=180,
    )
    assert len(cands) == 1

    # P1-3 + P2-5: null page_index fails closed; unreadable page keeps sibling table.
    call_log = tmp_path / "batch_calls.txt"
    shim = _make_fake_fast_ocr(
        tmp_path / "fake_unr_null.py",
        f"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
Path({str(call_log)!r}).open("a").write(f"{{len(inputs)}}\\n")
results = []
for inp in inputs:
    raw = Path(inp).read_bytes()
    if b"NullPage" in raw:
        results.append({{"input": inp, "page_index": None, "complete": True, "text": "X" * 200}})
    else:
        results.extend([
            {{
                "input": inp,
                "page_index": 0,
                "complete": True,
                "finish_reason": "stop",
                "text": (
                    "2024 Audit\\n"
                    + ("W" * 160)
                    + "\\n| County | Votes |\\n| --- | ---: |\\n| Adams | 99 |"
                ),
            }},
            {{
                "input": inp,
                "page_index": 1,
                "complete": False,
                "finish_reason": "unreadable",
                "incomplete_reason": "unreadable",
                "text": "",
            }},
        ])
out_path.write_text(json.dumps({{"results": results}}), encoding="utf-8")
sys.exit(2)
""",
    )
    pdf_null = _write_minimal_text_pdf([["NullPage"]], tmp_path / "null_pg.pdf")
    res_map = ocr_pdf_batch_fast_ocr(
        [
            PdfOcrJob(pdf_two, "raw/co/two.pdf", "1" * 64),
            PdfOcrJob(pdf_null, "raw/co/null.pdf", "2" * 64),
        ],
        fast_ocr_bin=shim,
        max_pages=10,
    )
    two_df, two_sum = res_map["raw/co/two.pdf"]
    assert two_sum["needs_ocr"] is False
    assert two_sum["unreadable_pages"] == [2]
    assert two_sum["page_failure_status"] == "unreadable"
    assert len(two_df) == 1

    null_df, null_sum = res_map["raw/co/null.pdf"]
    assert null_sum["needs_ocr"] is True
    assert null_sum["complete"] is False
    assert null_df.empty

    # P1-3 max_pages pre-check + P2-2 pre-validation: batch sees ONLY valid 1-page pdf_null.
    call_log.unlink(missing_ok=True)
    stage = tmp_path / "precheck_stage"
    df_pre = pd.DataFrame(
        [
            _make_summary_row("raw/co/bad.pdf", sha256="b" * 64),
            _make_summary_row("raw/co/two.pdf", sha256="t" * 64),
            _make_summary_row("raw/co/ok1.pdf", sha256="o" * 64),
        ],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )
    fake_pre = _FakeR2(
        {
            "raw/co/bad.pdf": pdf_bad.read_bytes(),
            "raw/co/two.pdf": pdf_two.read_bytes(),
            "raw/co/ok1.pdf": _write_minimal_text_pdf([["OK1"]], tmp_path / "ok1.pdf").read_bytes(),
        }
    )
    cat_pre = run_pdf_ocr_batch(
        df_pre,
        client=fake_pre,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        max_pages=1,
        dpi=180,
        workers=1,
        resume=False,
        keep_local=True,
    )
    assert call_log.read_text(encoding="utf-8").splitlines() == ["1"]
    assert cat_pre["skipped_reasons"]["invalid_pdf_header"] == 1
    assert cat_pre["skipped_reasons"]["pdf_exceeds_max_pages"] == 1

    # Re-running with --resume at SAME max_pages=1 does NOT re-download deferred two.pdf.
    fake_pre.downloaded.clear()
    run_pdf_ocr_batch(
        df_pre.loc[df_pre["source_r2_key"] == "raw/co/two.pdf"].copy(),
        client=fake_pre,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        max_pages=1,
        dpi=180,
        workers=1,
        resume=True,
        keep_local=True,
    )
    assert fake_pre.downloaded == []

    # Raising max_pages=5 re-queues two.pdf cleanly!
    fake_pre.downloaded.clear()
    run_pdf_ocr_batch(
        df_pre.loc[df_pre["source_r2_key"] == "raw/co/two.pdf"].copy(),
        client=fake_pre,  # type: ignore[arg-type]
        stage_dir=stage,
        engine="fast-ocr",
        fast_ocr_bin=shim,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        max_pages=5,
        dpi=180,
        workers=1,
        resume=True,
        keep_local=True,
    )
    assert fake_pre.downloaded == ["raw/co/two.pdf"]
