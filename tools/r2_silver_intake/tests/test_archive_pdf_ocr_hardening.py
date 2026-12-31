"""Hardening tests for ``normalize_r2_archive_pdfs_ocr`` (V2-3-B2).

Covers safe tar/zip member extraction (traversal, symlink/hardlink, per-member and cumulative
byte caps), content-addressed ``--resume`` (sha256, etag, dpi, ocr_version, pii_blocked purge
and clean replacement), and incremental bounded Parquet sharding without O(N^2) rewrites.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
import stat
import sys
import tarfile
from typing import Any
import zipfile

import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr import (
    _extract_selected_members,
    run_archive_pdfs_ocr,
)
from r2_silver_intake.intake.adapters.pdf_ocr import PDF_DOCUMENT_SUMMARY_COLUMNS
from r2_silver_intake.intake.archive_safety import UnsafeElectionMember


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
    etag: str = "",
    needs_ocr: bool = True,
    pii_flagged: bool = False,
) -> dict[str, Any]:
    row: dict[str, Any] = {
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
    if etag:
        row["source_etag"] = etag
    return row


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


def _make_tar_bytes(entries: list[tuple[str, bytes, str]]) -> bytes:
    """Build a tar.gz in memory. Entry type is 'file', 'symlink', or 'hardlink'."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, kind in entries:
            ti = tarfile.TarInfo(name=name)
            if kind == "file":
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            elif kind == "symlink":
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/etc/passwd"
                tf.addfile(ti)
            elif kind == "hardlink":
                ti.type = tarfile.LNKTYPE
                ti.linkname = "reports/target.pdf"
                tf.addfile(ti)
    return buf.getvalue()


def test_extract_selected_members_refuses_traversal_links_and_byte_bombs(tmp_path: Path) -> None:
    ext = tmp_path / "ext"
    ext.mkdir()

    # 1. TAR path traversal (.. and absolute path).
    tar_trav = tmp_path / "trav.tar.gz"
    tar_trav.write_bytes(_make_tar_bytes([("../escape.pdf", b"%PDF-1.4\n%%EOF\n", "file")]))
    with pytest.raises(UnsafeElectionMember):
        _extract_selected_members(tar_trav, ["../escape.pdf"], extract_dir=ext)

    tar_abs = tmp_path / "abs.tar.gz"
    tar_abs.write_bytes(_make_tar_bytes([("/abs/evil.pdf", b"%PDF-1.4\n%%EOF\n", "file")]))
    with pytest.raises(UnsafeElectionMember):
        _extract_selected_members(tar_abs, ["/abs/evil.pdf"], extract_dir=ext)

    # 2. TAR symlink and hardlink refused fail-closed.
    tar_sym = tmp_path / "sym.tar.gz"
    tar_sym.write_bytes(_make_tar_bytes([("evil_sym.pdf", b"", "symlink")]))
    with pytest.raises(UnsafeElectionMember, match="non-regular file"):
        _extract_selected_members(tar_sym, ["evil_sym.pdf"], extract_dir=ext)

    tar_lnk = tmp_path / "lnk.tar.gz"
    tar_lnk.write_bytes(_make_tar_bytes([("evil_lnk.pdf", b"", "hardlink")]))
    with pytest.raises(UnsafeElectionMember, match="non-regular file"):
        _extract_selected_members(tar_lnk, ["evil_lnk.pdf"], extract_dir=ext)

    # 3. TAR per-member byte cap & cumulative byte cap (unlinks partial output).
    tar_bomb = tmp_path / "bomb.tar.gz"
    tar_bomb.write_bytes(_make_tar_bytes([("big.pdf", b"A" * 2048, "file")]))
    with pytest.raises(UnsafeElectionMember):
        _extract_selected_members(
            tar_bomb, ["big.pdf"], extract_dir=ext, max_member_bytes=512, max_total_bytes=4096
        )
    assert list(ext.iterdir()) == []

    tar_cum = tmp_path / "cum.tar.gz"
    tar_cum.write_bytes(
        _make_tar_bytes([("a.pdf", b"A" * 400, "file"), ("b.pdf", b"B" * 400, "file")])
    )
    with pytest.raises(UnsafeElectionMember):
        _extract_selected_members(
            tar_cum,
            ["a.pdf", "b.pdf"],
            extract_dir=ext,
            max_member_bytes=1024,
            max_total_bytes=600,
        )

    # 4. ZIP per-member byte cap refused cleanly.
    zip_bomb = tmp_path / "bomb.zip"
    with zipfile.ZipFile(zip_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.pdf", b"Z" * 2048)
    with pytest.raises(UnsafeElectionMember):
        _extract_selected_members(
            zip_bomb, ["big.pdf"], extract_dir=ext, max_member_bytes=512, max_total_bytes=4096
        )

    # 5. Safe ./ prefix extracts cleanly.
    tar_ok = tmp_path / "ok.tar.gz"
    tar_ok.write_bytes(_make_tar_bytes([("./reports/good.pdf", b"%PDF-1.4\n%%EOF\n", "file")]))
    got = _extract_selected_members(tar_ok, ["reports/good.pdf"], extract_dir=ext)
    assert list(got.keys()) == ["reports/good.pdf"]
    assert got["reports/good.pdf"].read_bytes() == b"%PDF-1.4\n%%EOF\n"


def test_run_archive_pdfs_ocr_reraises_archive_safety_errors(tmp_path: Path) -> None:
    """run_archive_pdfs_ocr must fail closed on UnsafeElectionMember rather than skipping."""
    tar_path = tmp_path / "bad.tar.gz"
    tar_path.write_bytes(_make_tar_bytes([("evil_sym.pdf", b"", "symlink")]))
    parent_key = "raw/co/bad.tar.gz"
    df = pd.DataFrame(
        [_make_summary_row(f"{parent_key}::evil_sym.pdf", sha256="a" * 64)],
        columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS),
    )
    shim = _make_fake_fast_ocr(tmp_path / "noop_ocr.py", "import sys; sys.exit(0)")
    with pytest.raises(UnsafeElectionMember):
        run_archive_pdfs_ocr(
            df,
            out_dir=tmp_path / "out",
            summary_filename="arch_sum.parquet",
            tables_filename="arch_tbl.parquet",
            client=_FakeR2({parent_key: tar_path.read_bytes()}),  # type: ignore[arg-type]
            engine="fast-ocr",
            fast_ocr_bin=shim,
            fast_ocr_backend="apple-vision",
            min_free_gib=0.01,
        )


def test_archive_resume_content_addressed_and_sharded_without_quadratic_rewrites(
    tmp_path: Path,
) -> None:
    """Resume skips unchanged (key, sha, etag, engine, ver, dpi) and re-runs on any change.

    Also verifies incremental batch shards are written during execution while final Parquet
    files are published only ONCE at the end (no per-parent cumulative Parquet rewrites).
    """
    pdf_a = _write_minimal_text_pdf([["Doc A"]], tmp_path / "a.pdf")
    pdf_b = _write_minimal_text_pdf([["Doc B"]], tmp_path / "b.pdf")
    pdf_c = _write_minimal_text_pdf([["Doc C"]], tmp_path / "c.pdf")

    tar_a = tmp_path / "arch_a.tar.gz"
    tar_a.write_bytes(_make_tar_bytes([("a.pdf", pdf_a.read_bytes(), "file")]))
    tar_b = tmp_path / "arch_b.tar.gz"
    tar_b.write_bytes(_make_tar_bytes([("b.pdf", pdf_b.read_bytes(), "file")]))
    zip_c = tmp_path / "arch_c.zip"
    with zipfile.ZipFile(zip_c, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("c.pdf", pdf_c.read_bytes())

    blobs = {
        "raw/co/arch_a.tar.gz": tar_a.read_bytes(),
        "raw/co/arch_b.tar.gz": tar_b.read_bytes(),
        "raw/co/arch_c.zip": zip_c.read_bytes(),
    }

    out_root = tmp_path / "stage" / "silver" / "v1" / "pdf_reports"
    probe_log = tmp_path / "mid_run_probe.jsonl"
    shim_body = f"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
out_dir = Path({str(out_root)!r})
shard_dir = out_dir / ".arch_pdf_ocr_summary.ocr_batches"
with open({str(probe_log)!r}, "a", encoding="utf-8") as pf:
    pf.write(json.dumps({{
        "final_sum_exists": (out_dir / "arch_pdf_ocr_summary.parquet").exists(),
        "shards": sorted(p.name for p in shard_dir.glob("sum_b*.parquet"))
            if shard_dir.is_dir() else [],
    }}) + "\\n")

mode = "MODE_TOKEN"
results = []
for inp in inputs:
    raw = Path(inp).read_bytes()
    is_a = b"Doc A" in raw
    if is_a and mode == "pii":
        text = "Voter Registration Number SSN 123-45-6789 Date of Birth"
    elif is_a and mode == "zero":
        text = "2024 Official Narrative Only " + ("Word " * 30)
    else:
        text = (
            "2024 Official Report\\n"
            + ("Word " * 25)
            + "\\n| County | Votes |\\n| --- | ---: |\\n| Adams | 100 |\\n| Baker | 200 |"
        )
    results.append(
        {{"input": inp, "page_index": 0, "complete": True, "finish_reason": "stop", "text": text}}
    )
out_path.write_text(json.dumps({{"results": results}}), encoding="utf-8")
sys.exit(0)
"""
    shim_clean = _make_fake_fast_ocr(
        tmp_path / "fake_clean.py", shim_body.replace("MODE_TOKEN", "clean")
    )
    shim_zero = _make_fake_fast_ocr(
        tmp_path / "fake_zero.py", shim_body.replace("MODE_TOKEN", "zero")
    )
    shim_pii = _make_fake_fast_ocr(tmp_path / "fake_pii.py", shim_body.replace("MODE_TOKEN", "pii"))

    rows_v1 = [
        _make_summary_row("raw/co/arch_a.tar.gz::a.pdf", sha256="a" * 64, etag="etag_a1"),
        _make_summary_row("raw/co/arch_b.tar.gz::b.pdf", sha256="b" * 64, etag="etag_b1"),
        _make_summary_row("raw/co/arch_c.zip::c.pdf", sha256="c" * 64, etag="etag_c1"),
    ]
    df_v1 = pd.DataFrame(rows_v1)

    # Run 1: 3 parents -> 3 shards written; final Parquet does NOT exist during parent 2 & 3!
    r2_1 = _FakeR2(blobs)
    cat1 = run_archive_pdfs_ocr(
        df_v1,
        out_dir=out_root,
        summary_filename="arch_pdf_ocr_summary.parquet",
        tables_filename="arch_pdf_ocr_tables.parquet",
        client=r2_1,  # type: ignore[arg-type]
        engine="fast-ocr",
        fast_ocr_bin=shim_clean,
        fast_ocr_backend="apple-vision",
        min_free_gib=0.01,
        resume=False,
    )
    assert cat1["summary"]["batch_shards_written"] == 3
    assert cat1["summary"]["total_silver_documents"] == 3
    assert cat1["summary"]["total_table_rows"] == 6
    probes = [json.loads(line) for line in probe_log.read_text(encoding="utf-8").splitlines()]
    assert len(probes) == 3
    assert all(not p["final_sum_exists"] for p in probes)
    assert probes[0]["shards"] == []
    assert probes[1]["shards"] == ["sum_b00001.parquet"]
    assert probes[2]["shards"] == ["sum_b00001.parquet", "sum_b00002.parquet"]
    assert not (out_root / ".arch_pdf_ocr_summary.ocr_batches").exists()

    # Final Parquet is ZSTD without statistics bloat and passes Silver ODCS audit!
    meta_tbl = pq.read_metadata(out_root / "arch_pdf_ocr_tables.parquet")
    assert meta_tbl.num_rows == 6
    assert meta_tbl.row_group(0).column(0).compression.lower() == "zstd"
    audit = audit_silver_directory(
        tmp_path / "stage" / "silver" / "v1",
        visibility="public",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["p0_failure_count"] == 0, audit["p0_failures"]
    assert audit["verdict"] == "PASS"

    # Run 2: Identical (key, sha, etag, engine, ver, dpi) skips all downloads!
    r2_skip = _FakeR2(blobs)
    cat2 = run_archive_pdfs_ocr(
        df_v1,
        out_dir=out_root,
        summary_filename="arch_pdf_ocr_summary.parquet",
        tables_filename="arch_pdf_ocr_tables.parquet",
        client=r2_skip,  # type: ignore[arg-type]
        engine="fast-ocr",
        fast_ocr_bin=shim_clean,
        fast_ocr_backend="apple-vision",
        min_free_gib=0.01,
        resume=True,
    )
    assert r2_skip.downloaded == []
    assert cat2["summary"]["documents_processed_this_run"] == 0
    assert cat2["summary"]["total_silver_documents"] == 3
    assert cat2["summary"]["total_table_rows"] == 6

    # Run 3: Changed etag ONLY (same sha256!) forces re-run of arch_a and evicts stale tables!
    df_etag = df_v1.copy()
    df_etag.loc[df_etag["source_r2_key"] == "raw/co/arch_a.tar.gz::a.pdf", "source_etag"] = (
        "etag_a2"
    )
    r2_etag = _FakeR2(blobs)
    cat3 = run_archive_pdfs_ocr(
        df_etag,
        out_dir=out_root,
        summary_filename="arch_pdf_ocr_summary.parquet",
        tables_filename="arch_pdf_ocr_tables.parquet",
        client=r2_etag,  # type: ignore[arg-type]
        engine="fast-ocr",
        fast_ocr_bin=shim_zero,
        fast_ocr_backend="apple-vision",
        min_free_gib=0.01,
        resume=True,
    )
    assert r2_etag.downloaded == ["raw/co/arch_a.tar.gz"]
    assert cat3["summary"]["documents_processed_this_run"] == 1
    assert cat3["summary"]["total_silver_documents"] == 3
    assert cat3["summary"]["total_table_rows"] == 4
    tbl3 = pd.read_parquet(out_root / "arch_pdf_ocr_tables.parquet")
    assert "raw/co/arch_a.tar.gz::a.pdf" not in set(tbl3["source_r2_key"])

    # Run 4: Changed sha256 triggering PII purges arch_a from BOTH finalized Parquets!
    df_pii = df_etag.copy()
    df_pii.loc[df_pii["source_r2_key"] == "raw/co/arch_a.tar.gz::a.pdf", "source_sha256"] = "1" * 64
    r2_pii = _FakeR2(blobs)
    run_archive_pdfs_ocr(
        df_pii,
        out_dir=out_root,
        summary_filename="arch_pdf_ocr_summary.parquet",
        tables_filename="arch_pdf_ocr_tables.parquet",
        client=r2_pii,  # type: ignore[arg-type]
        engine="fast-ocr",
        fast_ocr_bin=shim_pii,
        fast_ocr_backend="apple-vision",
        min_free_gib=0.01,
        resume=True,
    )
    assert r2_pii.downloaded == ["raw/co/arch_a.tar.gz"]
    assert "raw/co/arch_a.tar.gz::a.pdf" not in set(
        pd.read_parquet(out_root / "arch_pdf_ocr_summary.parquet")["source_r2_key"]
    )
    assert "raw/co/arch_a.tar.gz::a.pdf" not in set(
        pd.read_parquet(out_root / "arch_pdf_ocr_tables.parquet")["source_r2_key"]
    )

    # Run 5: Clean redacted replacement (sha3) lands back cleanly!
    df_red = df_pii.copy()
    df_red.loc[df_red["source_r2_key"] == "raw/co/arch_a.tar.gz::a.pdf", "source_sha256"] = "2" * 64
    r2_red = _FakeR2(blobs)
    cat5 = run_archive_pdfs_ocr(
        df_red,
        out_dir=out_root,
        summary_filename="arch_pdf_ocr_summary.parquet",
        tables_filename="arch_pdf_ocr_tables.parquet",
        client=r2_red,  # type: ignore[arg-type]
        engine="fast-ocr",
        fast_ocr_bin=shim_clean,
        fast_ocr_backend="apple-vision",
        min_free_gib=0.01,
        resume=True,
    )
    assert r2_red.downloaded == ["raw/co/arch_a.tar.gz"]
    assert cat5["summary"]["total_silver_documents"] == 3
    assert cat5["summary"]["total_table_rows"] == 6

    # Run 6: Changing dpi invalidates mismatched prior Parquet rather than mixing DPIs.
    df_only_b = df_red.loc[df_red["source_r2_key"] == "raw/co/arch_b.tar.gz::b.pdf"].copy()
    r2_dpi = _FakeR2(blobs)
    cat6 = run_archive_pdfs_ocr(
        df_only_b,
        out_dir=out_root,
        summary_filename="arch_pdf_ocr_summary.parquet",
        tables_filename="arch_pdf_ocr_tables.parquet",
        client=r2_dpi,  # type: ignore[arg-type]
        engine="fast-ocr",
        fast_ocr_bin=shim_clean,
        fast_ocr_backend="apple-vision",
        dpi=300,
        min_free_gib=0.01,
        resume=True,
    )
    assert r2_dpi.downloaded == ["raw/co/arch_b.tar.gz"]
    assert cat6["summary"]["total_silver_documents"] == 1
    assert list(pd.read_parquet(out_root / "arch_pdf_ocr_summary.parquet")["source_r2_key"]) == [
        "raw/co/arch_b.tar.gz::b.pdf"
    ]
