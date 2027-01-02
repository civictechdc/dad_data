"""Regression tests for voter-PII disposition guard, crash-resume, purge, and markers."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat
import sys
import tempfile
import time
from typing import Any

import pandas as pd
import pytest

from r2_silver_intake.cli import R2ObjectInfo, StreamVerificationResult, verify_etag_and_size
from r2_silver_intake.cli._pdf_ocr_checkpoint import (
    OcrBatchCheckpointWriter,
    load_ocr_resume_state,
)
from r2_silver_intake.cli.build_raw_invalid_inventory import classify_error_reason
from r2_silver_intake.cli.normalize_r2_pdf_ocr import run_pdf_ocr_batch, select_ocr_candidates
from r2_silver_intake.cli.raw_disposition_taxonomy import (
    CUMBERLAND_NJ_2024_CVR_KEY,
    assert_manifest_pii_dispositions,
    build_r2_dedup_dryrun_plan,
    classify_raw_object_disposition,
    detect_enclave_pii_marker,
)
from r2_silver_intake.cli.reconcile_raw_archive import (
    reconcile_raw_archive,
    verify_reconciliation,
)
from r2_silver_intake.intake.adapters.pdf_integrity import (
    classify_pdf_error_reason,
    is_multipart_pdf_key,
)
from r2_silver_intake.intake.adapters.pdf_ocr import PDF_DOCUMENT_SUMMARY_COLUMNS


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


def test_multipart_pdf_parts_explicitly_skipped_and_marker_classifications() -> None:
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
    cands, pre_skipped = select_ocr_candidates(df, source_catalog={}, allow_empty_catalog=True)
    assert [c["source_r2_key"] for c in cands] == [normal_key]
    assert pre_skipped == [{"r2_key": part_key, "reason": "multipart_pdf_unsupported"}]

    assert classify_error_reason(part_key, "multipart_pdf_unsupported")[0] == (
        "unverified_rind_or_deferred"
    )
    assert classify_error_reason(normal_key, "truncated_pdf_missing_eof")[0] == (
        "invalid_corrupt_or_truncated"
    )
    assert classify_error_reason(normal_key, "invalid_pdf_header")[0] == (
        "invalid_corrupt_or_truncated"
    )
    # P2: raw non-OCR pdf_err messages classify accurately.
    assert classify_error_reason(normal_key, "pdf_err: file exceeds max_pdf_bytes")[0] == (
        "unverified_rind_or_deferred"
    )
    assert classify_error_reason(normal_key, "pdf_err: file is empty (0 bytes)")[0] == (
        "invalid_empty_payload"
    )
    # P2-4: filename containing "truncated" does not misclassify non-truncation errors.
    assert (
        classify_pdf_error_reason(ValueError("2024_truncated_report.pdf exceeds max_pdf_bytes"))
        == "pdf_exceeds_max_bytes"
    )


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
        ("companions-cache/standalone_pii.pdf", {"disposition": "standard_raw"}),
    ]
    for rk, meta in cases:
        assert detect_enclave_pii_marker(rk, entry_metadata=meta) is not None
        disp = classify_raw_object_disposition(rk, entry_metadata=meta)
        assert disp.disposition == "ring1_enclave_permanent"
        assert disp.allow_public_silver is False

    assert detect_enclave_pii_marker("raw/co/opinion_letter_pioneer.pdf") is None
    assert (
        classify_raw_object_disposition("raw/co/opinion_letter_pioneer.pdf").disposition
        == "standard_raw"
    )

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


def test_p0_cumberland_roundtrip_ring1_latch_markers_and_p1c_monotonic_merge() -> None:
    cumb_bytes = b"synthetic-cumberland-bytes"
    de_key = "raw/fetched-tier-bc/tier1/de_statewide_abs_permanent.pdf"
    new_pii_key = "raw/fetched-tier-bc/tier1/new_report_2026.pdf"
    blobs = {
        CUMBERLAND_NJ_2024_CVR_KEY: cumb_bytes,
        de_key: b"%PDF-1.4\n%%EOF\n",
        new_pii_key: b"%PDF-1.4\n2%%EOF\n",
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
        return StreamVerificationResult(key=key, size=sz, sha256=sha_hex, md5=md5_hex, etag=md5_hex)

    m1, _, _ = reconcile_raw_archive(live_objects=live, stream_fetcher=_fetch)
    by1 = {o["r2_key"]: o for o in m1["objects"]}
    assert by1[CUMBERLAND_NJ_2024_CVR_KEY]["disposition"] == "pii_fail_closed_verified"
    verify_reconciliation(manifest=m1, live_objects=live)

    with tempfile.TemporaryDirectory() as td:
        man_path = Path(td) / "raw_archive_manifest.v1.json"
        rep_path = Path(td) / "raw_fetch_report.json"
        m1_locked = json.loads(json.dumps(m1))
        for obj in m1_locked["objects"]:
            if obj["r2_key"] == de_key:
                obj["disposition"] = "ring1_enclave_permanent"
            elif obj["r2_key"] == new_pii_key:
                obj["disposition"] = "standard_raw"
        man_path.write_text(json.dumps(m1_locked), encoding="utf-8")
        # P1-C: stale old_obj=standard_raw must NOT clobber new rep_obj PII marker.
        rep_path.write_text(
            json.dumps(
                {
                    "schema_version": "raw_fetch_report.v1",
                    "items": {
                        new_pii_key: {
                            "r2_key": new_pii_key,
                            "disposition": "contains_possible_voter_pii",
                            "status": "uploaded",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        m2, _, _ = reconcile_raw_archive(
            live_objects=live,
            stream_fetcher=_fetch,
            existing_manifest_path=man_path,
            existing_report_path=rep_path,
        )
        by2 = {o["r2_key"]: o for o in m2["objects"]}
        assert by2[CUMBERLAND_NJ_2024_CVR_KEY]["disposition"] == "pii_fail_closed_verified"
        assert by2[de_key]["disposition"] == "ring1_enclave_permanent"
        assert by2[new_pii_key]["disposition"] == "ring1_enclave_permanent"
        verify_reconciliation(manifest=m2, live_objects=live)

        plan = build_r2_dedup_dryrun_plan(live_objects=live, existing_manifest=m1_locked)
        assert (
            plan["disposition_summary"]["by_disposition"]["ring1_enclave_permanent"]["files"] == 1
        )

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


def test_p0_2_p1_2_and_p1a_resume_purge_stale_tables_and_clean_redacted_reentry(
    tmp_path: Path,
) -> None:
    pdf_a = _write_minimal_text_pdf([["Doc A"]], tmp_path / "doc_a.pdf")
    pdf_b = _write_minimal_text_pdf([["Doc B"]], tmp_path / "doc_b.pdf")
    base_body = """
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
mode = "MODE_TOKEN"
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
"""
    shim_clean = _make_fake_fast_ocr(
        tmp_path / "fake_clean.py", base_body.replace("MODE_TOKEN", "clean")
    )
    shim_zero = _make_fake_fast_ocr(
        tmp_path / "fake_zero.py", base_body.replace("MODE_TOKEN", "zero_tables")
    )
    shim_pii = _make_fake_fast_ocr(tmp_path / "fake_pii.py", base_body.replace("MODE_TOKEN", "pii"))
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
        source_catalog={},
        allow_empty_catalog=True,
        engine="fast-ocr",
        fast_ocr_bin=shim_clean,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        workers=1,
        resume=False,
        keep_local=True,
    )
    assert cat1["summary"]["table_rows_extracted"] == 4

    # P1-2c: doc_a re-OCRed with new SHA yielding 0 tables -> evict its 2 stale rows.
    df_zero = df_v1.copy()
    df_zero.loc[df_zero["source_r2_key"] == "raw/co/doc_a.pdf", "source_sha256"] = "1" * 64
    cat_zero = run_pdf_ocr_batch(
        df_zero,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        source_catalog={},
        allow_empty_catalog=True,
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
    assert {r["source_r2_key"] for r in cat_zero["resume_records"]} == {
        "raw/co/doc_a.pdf",
        "raw/co/doc_b.pdf",
    }

    # P0-2: Run 2 doc_a (sha2) becomes pii_blocked -> purged from BOTH Parquets!
    df_pii = df_v1.copy()
    df_pii.loc[df_pii["source_r2_key"] == "raw/co/doc_a.pdf", "source_sha256"] = "2" * 64
    run_pdf_ocr_batch(
        df_pii,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        source_catalog={},
        allow_empty_catalog=True,
        engine="fast-ocr",
        fast_ocr_bin=shim_pii,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        workers=1,
        resume=True,
        keep_local=True,
    )
    assert "raw/co/doc_a.pdf" not in set(
        pd.read_parquet(out_dir / "pdf_ocr_summary.parquet")["source_r2_key"]
    )
    assert "raw/co/doc_a.pdf" not in set(
        pd.read_parquet(out_dir / "pdf_ocr_tables.parquet")["source_r2_key"]
    )

    # P1-A: Run 3 clean redacted replacement (sha3) MUST land back in BOTH Silver Parquets!
    df_redacted = df_v1.copy()
    df_redacted.loc[df_redacted["source_r2_key"] == "raw/co/doc_a.pdf", "source_sha256"] = "3" * 64
    cat_redacted = run_pdf_ocr_batch(
        df_redacted,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        source_catalog={},
        allow_empty_catalog=True,
        engine="fast-ocr",
        fast_ocr_bin=shim_clean,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        workers=1,
        resume=True,
        keep_local=True,
    )
    sum_r3 = pd.read_parquet(out_dir / "pdf_ocr_summary.parquet")
    tbl_r3 = pd.read_parquet(out_dir / "pdf_ocr_tables.parquet")
    assert set(sum_r3["source_r2_key"]) == {"raw/co/doc_a.pdf", "raw/co/doc_b.pdf"}
    assert "raw/co/doc_a.pdf" in set(tbl_r3["source_r2_key"])
    assert "raw/co/doc_a.pdf" not in cat_redacted["pii_blocked_keys"]

    # P1-2a: changing DPI invalidates mismatched prev_sum_path/prev_tbl_path.
    df_only_b = df_v1.loc[df_v1["source_r2_key"] == "raw/co/doc_b.pdf"].copy()
    run_pdf_ocr_batch(
        df_only_b,
        client=fake_r2,  # type: ignore[arg-type]
        stage_dir=stage,
        source_catalog={},
        allow_empty_catalog=True,
        engine="fast-ocr",
        fast_ocr_bin=shim_clean,
        fast_ocr_backend="apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=300,
        workers=1,
        resume=True,
        keep_local=True,
    )
    assert list(pd.read_parquet(out_dir / "pdf_ocr_summary.parquet")["source_r2_key"]) == [
        "raw/co/doc_b.pdf"
    ]


def test_p1_1_crash_resume_receipt_includes_shard_docs_and_filters_mixed_shards(
    tmp_path: Path,
) -> None:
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
    sum_df = pd.read_parquet(out_dir / "pdf_ocr_summary.parquet")
    assert list(sum_df["source_r2_key"]) == ["raw/co/crash_a.pdf"]
    rec = json.loads(rec_sum_path.read_text(encoding="utf-8"))
    assert rec["raw_sha256"] == {"raw/co/crash_a.pdf": "a" * 64}
    assert rec["source_urls"] == ["r2://test-bucket/raw/co/crash_a.pdf"]
    assert rec["extra_meta"]["documents_with_tables"] == 1
    assert stats["summary_rows"] == 1


def test_v2_3_b1_singular_note_evasions_and_pii_flagged_key() -> None:
    """Singular 'note' catches all 18 voter-PII evasion shapes and *_pii_flagged.* keys."""
    evasion_entries: list[tuple[str, str]] = [
        (
            "raw/fetched-tier-bc/tier8_w3_de/de_statewide_abs_permanent.pdf",
            "PII_DETECTED via pdftotext inspection: voter roster columns",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_Deficiency_List.pdf",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_General_Election_Deficiency_List.pdf",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_General_Election_Deficiency_List_.pdf",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/"
            "2024_P_Mail_Ballot_Administrative_Error_Impacted_Voters.pdf",
            "PA impacted voters (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_Special_Election_Deficiency_List.pdf",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2025_General_Election_Deficiency_List.pdf",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/"
            "2025_P_Mail_Ballot_Administrative_Error_Impacted_Voters.pdf",
            "PA impacted voters (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2025_Primary_Election_Deficiency_List.pdf",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2026_Primary_Election_Deficiency_List.pdf",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_Deficiency_List.xlsx",
            "PII_DETECTED via direct XLSX inspection: voter list",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2024_General_Election_Deficiency_List_.xlsx",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/"
            "2024_P_Mail_Ballot_Administrative_Error_Impacted_Voters.xlsx",
            "PA impacted voters (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2025_General_Election_Deficiency_List.xlsx",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/"
            "2025_P_Mail_Ballot_Administrative_Error_Impacted_Voters.xlsx",
            "PA impacted voters (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier22d_rej_nvra_deep/pa/2025_Primary_Election_Deficiency_List.xlsx",
            "PA deficiency list (PII-RESTRICTED voter list)",
        ),
        (
            "raw/fetched-tier-bc/tier8_w3_wa/wa_current_election_counties.tar.gz",
            "WA archive; PII=Voter ID, First Name, Last Name, Address",
        ),
        (
            "raw/fetched-tier-bc/tier8_w3_wa/"
            "wa_current_election_counties_pendoreille_wallawalla.tar.gz",
            "Completes WA counties; PII=Voter ID, First Name, Last Name, Address",
        ),
    ]
    assert len(evasion_entries) == 18
    for rk, note in evasion_entries:
        meta = {"note": note}
        assert detect_enclave_pii_marker(rk, entry_metadata=meta) is not None, (rk, note)
        disp = classify_raw_object_disposition(rk, entry_metadata=meta)
        assert disp.disposition == "ring1_enclave_permanent", rk
        assert disp.allow_public_silver is False, rk
        with pytest.raises(ValueError, match="ring1_enclave_permanent"):
            assert_manifest_pii_dispositions(
                {"objects": [{"r2_key": rk, "disposition": "standard_raw", "note": note}]}
            )

    # Confirm *_pii_flagged.* key is always routed to Ring-1 even with empty note.
    gillespie = (
        "raw/fetched-tier-bc/tier5_county_tx/tx_gillespie_results_and_bbm_pii_flagged.tar.gz"
    )
    assert detect_enclave_pii_marker(gillespie) == "filename_or_key:pii"
    assert classify_raw_object_disposition(gillespie).disposition == "ring1_enclave_permanent"
    with pytest.raises(ValueError, match="ring1_enclave_permanent"):
        assert_manifest_pii_dispositions(
            {"objects": [{"r2_key": gillespie, "disposition": "standard_raw"}]}
        )

    # Confirm plural "notes" still works identically alongside singular "note".
    plural_key = "raw/co/plural_test.pdf"
    assert detect_enclave_pii_marker(plural_key, entry_metadata={"notes": ["voter-PII"]})


@pytest.mark.parametrize(
    "clean_note",
    [
        "orig_ct=application/pdf, pii_hits=[], readback SHA-256 verified)",
        "magic=csv, pii=clean",
        "Official Results doc 1 (magic=csv, pii=clean)",
        "SC Nov 2024 Voter/Absentee History XLSX (PII-scanned)",
        "PA Berks County write-in snippet PDFs; NOT ballot-level CVRs; zero voter PII (5 files)",
    ],
)
def test_v2_3_b1_clean_audit_notes_do_not_false_positive(clean_note: str) -> None:
    rk = "raw/fetched-tier-bc/tier21/clean_public_report.pdf"
    assert detect_enclave_pii_marker(rk, entry_metadata={"note": clean_note}) is None
    disp = classify_raw_object_disposition(rk, entry_metadata={"note": clean_note})
    assert disp.disposition == "standard_raw"
    assert disp.allow_public_silver is True
    assert_manifest_pii_dispositions(
        {"objects": [{"r2_key": rk, "disposition": "standard_raw", "note": clean_note}]}
    )


@pytest.mark.parametrize(
    "clean_status",
    [
        "clean_no_voter_pii",
        "clean_no_voter_pii_sample_check_needed_in_juice",
        "contains_official_contact_phone_no_voter_pii",
        "clean_no_voter_pii_redacted",
    ],
)
def test_v2_3_b1_clean_pii_status_values_do_not_false_positive(clean_status: str) -> None:
    rk = "raw/fetched-tier-bc/tier1/clean_results.csv"
    assert detect_enclave_pii_marker(rk, entry_metadata={"pii_status": clean_status}) is None
    assert (
        classify_raw_object_disposition(rk, entry_metadata={"pii_status": clean_status}).disposition
        == "standard_raw"
    )


@pytest.mark.parametrize(
    "positive_status",
    [
        "contains_voter_pii_private_bucket_only",
        "contains_possible_voter_pii_private_bucket_only",
    ],
)
def test_v2_3_b1_positive_pii_status_still_routes_to_ring1(positive_status: str) -> None:
    rk = "raw/fetched-tier-bc/tier1/flagged_file.csv"
    assert detect_enclave_pii_marker(rk, entry_metadata={"pii_status": positive_status}) is not None
    assert (
        classify_raw_object_disposition(
            rk, entry_metadata={"pii_status": positive_status}
        ).disposition
        == "ring1_enclave_permanent"
    )


@pytest.mark.parametrize(
    "mixed_note",
    [
        "PII-scanned: voter_list with DOB found",
        "PII-scanned: found voter SSNs",
        "PII-scanned (12 voter hits)",
        "pii=clean? NO, voter_list detected",
        "pii_hits=['ssn']",
        "pii_hits=['dob']",
        "PII-scanned; PA 2024 Deficiency List",
        "no voter PII? Wait, residential address found",
        "voter-PII detected; PII-scanned",
        "pii_flagged during intake review",
    ],
)
def test_v2_3_b1_adversarial_mixed_notes_fail_closed_to_ring1(mixed_note: str) -> None:
    rk = "raw/fetched-tier-bc/tier21/mixed_audit.pdf"
    assert detect_enclave_pii_marker(rk, entry_metadata={"note": mixed_note}) is not None
    disp = classify_raw_object_disposition(rk, entry_metadata={"note": mixed_note})
    assert disp.disposition == "ring1_enclave_permanent"
    assert disp.allow_public_silver is False
    with pytest.raises(ValueError, match="ring1_enclave_permanent"):
        assert_manifest_pii_dispositions(
            {"objects": [{"r2_key": rk, "disposition": "standard_raw", "note": mixed_note}]}
        )


def test_p0_3_nested_extra_pii_flags_and_notes_route_to_ring1() -> None:
    """Nested extra.{contains_pii,pii_flagged,pii_note,pii_warning,pii_check} must fail closed."""
    cases = [
        (
            "raw/fetched-tier-bc/tier4_serp_ct/ct_absentee_ballot_11062026.xlsx",
            {"extra": {"pii_flagged": True, "pii_note": "contains voter identifiers"}},
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_tx/tx_bandera_2026_results_and_audits.tar.gz",
            {"extra": {"contains_pii": True}},
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_tx/"
            "tx_tarrant_2026_aggregate_reports_and_audits.part00.tar.gz",
            {"extra": {"contains_pii": True}},
        ),
        (
            "raw/fetched-tier-bc/tier2_me/custom_archive.tar.gz",
            {"extra": {"pii_warning": "contains voter PII roster"}},
        ),
        (
            "raw/fetched-tier-bc/tier2_me/checked_archive.csv",
            {"extra": {"pii_check": {"pii_detected": True}}},
        ),
        (
            "raw/fetched-tier-bc/tier2_me/top_level_flag.csv",
            {"contains_pii": True},
        ),
    ]
    for rk, meta in cases:
        assert detect_enclave_pii_marker(rk, entry_metadata=meta) is not None, (rk, meta)
        disp = classify_raw_object_disposition(rk, entry_metadata=meta)
        assert disp.disposition == "ring1_enclave_permanent", rk
        with pytest.raises(ValueError, match="ring1_enclave_permanent"):
            assert_manifest_pii_dispositions(
                {"objects": [{"r2_key": rk, "disposition": "standard_raw", **meta}]}
            )

    clean_extra = {"extra": {"pii_check": {"pii_detected": False, "checked": True}}}
    assert detect_enclave_pii_marker("raw/co/clean.csv", entry_metadata=clean_extra) is None
    assert classify_raw_object_disposition(
        "raw/co/clean.csv", entry_metadata=clean_extra
    ).allow_public_silver


@pytest.mark.parametrize(
    "evasion_note",
    [
        "not pii-free",
        "not pii_clean",
        "pii_free=false",
        "no_pii=false",
        "no_pii: false",
        "PII-scanned: found voter names and addresses",
        "PII-scanned: FAILED — individual voter roster",
        "PII-scanned: 14 hits detected",
        "PII-scanned: flagged",
        "PII-scanned: positive",
        "PII-scanned: contains birth_year and full_name",
        "pii=clean; actually contains voter names",
    ],
)
def test_p1_1_double_negation_false_overrides_and_scanned_hits_fail_closed(
    evasion_note: str,
) -> None:
    rk = "raw/fetched-tier-bc/tier21/evasion.pdf"
    assert detect_enclave_pii_marker(rk, entry_metadata={"note": evasion_note}) is not None
    assert (
        classify_raw_object_disposition(rk, entry_metadata={"note": evasion_note}).disposition
        == "ring1_enclave_permanent"
    )


def test_p1_1_not_pii_free_filename_and_clean_note_false_positives() -> None:
    assert detect_enclave_pii_marker("raw/co/not_pii_free_roster.csv") is not None
    assert detect_enclave_pii_marker("raw/co/doc.pdf", entry_metadata={"note": "not pii=clean"})
    clean_notes = [
        "NCSL Voter ID Requirements table (no PII)",
        "County polling places with street addresses (magic=csv, pii=clean)",
        "PII-scanned: no SSN, no DOB, no residential addresses found",
        "Verified zero voter PII (no SSNs or DOBs in columns)",
        "PII-scanned: no PII found",
        "No PII found in file",
        "no_pii_found",
        "zero voter PII found",
        "no PII hits",
        "no PII was detected",
        "no PII; not flagged",
        "Audit flagged 0 discrepancies (magic=pdf, pii=clean)",
        "COVID-19 positive test rate by county (no PII)",
    ]
    for note in clean_notes:
        rk = "raw/co/public_policy_report.pdf"
        assert detect_enclave_pii_marker(rk, entry_metadata={"note": note}) is None, note
        assert (
            classify_raw_object_disposition(rk, entry_metadata={"note": note}).disposition
            == "standard_raw"
        ), note


@pytest.mark.parametrize(
    "adversarial",
    [("no SSN, " * 5_000) + "PII-scanned: clean", "not pii" + (" " * 4_000) + "x"],
    ids=["repeated-negations", "long-separator"],
)
def test_negative_marker_scan_stays_under_50ms(adversarial: str) -> None:
    t0 = time.perf_counter()
    assert detect_enclave_pii_marker("raw/co/big.pdf", entry_metadata={"note": adversarial}) is None
    assert (time.perf_counter() - t0) < 0.05


@pytest.mark.parametrize(
    "metadata",
    [
        {"note": "magic=bin, pii=unchecked_binary"},
        {"note": "Official Audit Results.pdf (magic=pdf, pii=unchecked_binary)"},
        {"note": "Voter ID law summary PDF (magic=pdf, pii=unchecked_binary)"},
        {"note": "Modernizing Voter List Maintenance report (magic=pdf, pii=unchecked_binary)"},
        {"note": "Archive fetched (2 failed URLs; magic=pdf, pii=unchecked_binary)"},
        {"notes": ["pii_hits=[]", "PII = UNCHECKED_BINARY"]},
        {"pii_status": "unchecked_binary"},
        {"extra": {"pii_check": {"checked": False, "header_hits": [], "pii_detected": False}}},
        {"pii_check": {"checked": False}, "note": "pii=clean"},
        {"pii_status": "unchecked"},
        {"pii_status": "unreviewed"},
        {"pii_status": "unscanned"},
        {"pii_status": "unchecked_pdf"},
        {"pii": "unchecked"},
        {"extra": {"pii_verdict": "UNSCANNED-PDF"}},
        {"status": "unchecked_binary"},
        {"pii": "unchecked_binary"},
        {"extra": {"pii_status": "unreviewed_binary"}},
        {"extra": {"pii_note": "PII: unchecked binary"}},
        {"note": "pii=clean", "tags": ["unscanned-binary"]},
        {"note": "pii=unchecked_binary; no SSN or DOB found"},
    ],
)
def test_unreviewed_scan_is_held_without_claiming_positive_pii(metadata: dict[str, Any]) -> None:
    key = "raw/co/report.bin"
    assert detect_enclave_pii_marker(key, entry_metadata=metadata) is None
    disp = classify_raw_object_disposition(key, entry_metadata=metadata)
    assert disp.disposition == "quarantine_unreviewed"
    assert disp.allow_public_silver is False
    entry = {"r2_key": key, **metadata, "disposition": disp.disposition}
    assert_manifest_pii_dispositions({"objects": [entry]})
    with pytest.raises(ValueError, match="quarantine_unreviewed"):
        assert_manifest_pii_dispositions({"objects": [{**entry, "disposition": "standard_raw"}]})


@pytest.mark.parametrize(
    "metadata",
    [
        {"note": "pii=unchecked_binary; contains SSN"},
        {"note": "pii=unchecked_binary; voter_list with DOB"},
        {"note": "Deficiency_List; pii=unchecked_binary"},
        {"note": "Deficiency_List"},
        {"pii_status": "unchecked_binary", "notes": ["Deficiency_List"]},
        {"pii_status": "confirmed"},
        {"pii_status": "positive"},
        {"pii_status": "contains_voter_pii_private_bucket_only"},
        {"extra": {"pii_flagged": True}},
        {"extra": {"contains_pii": True}},
        {"extra": {"pii_note": "contains voter identifiers"}},
        {"extra": {"pii_check": {"pii_detected": True}}},
        {"extra": {"pii_check": {"checked": False, "pii_detected": True}}},
        {"pii_status": "unchecked_pdf", "note": "contains SSN"},
        {"tags": ["unchecked_binary", "PII_CONFIRMED"]},
    ],
)
def test_positive_evidence_beats_unreviewed_binary(metadata: dict[str, Any]) -> None:
    key = "raw/co/report.bin"
    entry = {"r2_key": key, "note": "pii=unchecked_binary", **metadata}
    assert detect_enclave_pii_marker(key, entry_metadata=entry) is not None
    disp = classify_raw_object_disposition(key, entry_metadata=entry)
    assert disp.disposition == "ring1_enclave_permanent"
    assert disp.allow_public_silver is False
    with pytest.raises(ValueError, match="ring1_enclave_permanent"):
        assert_manifest_pii_dispositions(
            {"objects": [{**entry, "disposition": "quarantine_unreviewed"}]}
        )


def test_voter_list_maintenance_title_does_not_confirm_pii() -> None:
    key = "raw/fetched-tier-bc/tier14/82791b_BPC_Modernizing-Voter-List-Maintenance_WEB_R02.pdf"
    note = "magic=pdf, pii=unchecked_binary"
    disp = classify_raw_object_disposition(key, entry_metadata={"note": note})
    assert disp.disposition == "quarantine_unreviewed"
    assert disp.allow_public_silver is False
    mixed = classify_raw_object_disposition(key, entry_metadata={"note": note + "; voter_list"})
    assert mixed.disposition == "ring1_enclave_permanent"


def test_unreviewed_marker_keeps_scanning_one_shot_iterables() -> None:
    key = "raw/co/report.bin"
    held = classify_raw_object_disposition(key, pii_markers=iter(["pii=unchecked_binary"]))
    assert held.disposition == "quarantine_unreviewed"
    mixed = classify_raw_object_disposition(
        key, pii_markers=iter(["pii=unchecked_binary", "PII_CONFIRMED"])
    )
    assert mixed.disposition == "ring1_enclave_permanent"
