"""Tests for [Pre-W5-1] freshness parity, [Pre-W5-2] completion manifests, and S4 observability."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import tarfile
from typing import Any
from unittest.mock import patch
import zipfile

import pandas as pd
import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli._runner_common import (
    ARCHIVE_COMPLETION_MANIFEST_VERSION,
    adapter_parser_version,
    archive_completion_manifest_path,
    is_output_fresh,
    load_verified_archive_completion_manifest,
    stamp_silver_receipt_v2,
    write_archive_completion_manifest,
)
from r2_silver_intake.cli.normalize_r2_chunked import (
    _summarize_skipped_members,
    group_and_filter_chunked_archives,
    run_chunked_normalization,
)
from r2_silver_intake.common import receipt_path_for
from r2_silver_intake.intake.adapters.pdf_tables import PdfExtractionResult
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE
from r2_silver_intake.intake.writers import (
    write_parquet_with_receipt,
    write_silver_parquet,
)


class _FakeR2Client:
    """In-memory R2 client recording downloads for offline resume/stale tests."""

    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = dict(blobs)
        self.download_calls: list[str] = []

    def download_to_file(self, key: str, dest: Path) -> None:
        self.download_calls.append(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.blobs[key])

    def put_file(self, key: str, path: Path, content_type: str = "") -> None:
        raise AssertionError("No R2 uploads allowed in offline unit tests")

    def put_json(self, key: str, payload: Any) -> None:
        raise AssertionError("No R2 uploads allowed in offline unit tests")


def _split_into_part_records(
    base_key: str,
    payload: bytes,
    *,
    n_parts: int = 2,
    source_group: str = "test_grp",
    license_class: str = "open_academic_civic",
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    chunk_sz = max(1, (len(payload) + n_parts - 1) // n_parts)
    rows: list[dict[str, Any]] = []
    blobs: dict[str, bytes] = {}
    for idx in range(n_parts):
        chunk = payload[idx * chunk_sz : (idx + 1) * chunk_sz]
        if not chunk:
            continue
        r2_key = f"{base_key}.part{idx:03d}"
        sha = hashlib.sha256(chunk).hexdigest()
        blobs[r2_key] = chunk
        rows.append(
            {
                "r2_key": r2_key,
                "sha256": sha,
                "stored_bytes": len(chunk),
                "source_group": source_group,
                "source_trust": "official_or_primary",
                "route": "tabular",
                "license_class": license_class,
                "quarantine_reason": "",
                "pii_flag": False,
            }
        )
    return rows, blobs


# ---------------------------------------------------------------------------
# [Pre-W5-1] Excluded-Input Freshness Parity
# ---------------------------------------------------------------------------


def test_prew5_1_excluded_input_freshness_parity_and_leak_guard(tmp_path: Path) -> None:
    df = pd.DataFrame({"county": ["Adams", "Baker"], "votes": ["10", "20"]})
    out_pq = tmp_path / "silver" / "v1" / "tabular" / "mixed_group.parquet"
    sha_good = "1" * 64
    sha_excl = "2" * 64
    sha_excl_v2 = "3" * 64
    pver = adapter_parser_version("tabular")

    pq_path, rec_path = write_silver_parquet(
        df,
        out_pq,
        expected_columns=["county", "votes"],
        source_urls=["r2://bucket/raw/good.csv"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/good.csv": sha_good},
        excluded_input_sha256={"raw/excluded_pii.csv": sha_excl.upper()},
        excluded_input_reasons={"raw/excluded_pii.csv": "  pii_col_gate: ssn  "},
        visibility="public",
        parser_version=pver,
        adapter_id="tabular",
        silver_r2_key="silver/v1/tabular/mixed_group.parquet",
    )

    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    assert rec["excluded_input_sha256"] == {"raw/excluded_pii.csv": sha_excl}
    assert rec["excluded_input_reasons"] == {"raw/excluded_pii.csv": "pii_col_gate: ssn"}
    assert_no_private_leaks(rec, label=rec_path.name)

    # 1. Mixed group evaluated against (raw_sha256 | excluded_input_sha256) -> fresh!
    assert is_output_fresh(
        pq_path,
        expected_raw_shas={"raw/good.csv": sha_good, "raw/excluded_pii.csv": sha_excl},
        parser_version=pver,
        visibility="public",
    )

    # 2. Explicit expected_excluded_sha256 unchanged (both ingested-only & union raw_shas) -> fresh!
    assert is_output_fresh(
        pq_path,
        expected_raw_shas={"raw/good.csv": sha_good},
        expected_excluded_sha256={"raw/excluded_pii.csv": sha_excl},
        parser_version=pver,
        visibility="public",
    )
    assert is_output_fresh(
        pq_path,
        expected_raw_shas={"raw/good.csv": sha_good, "raw/excluded_pii.csv": sha_excl},
        expected_excluded_sha256={"raw/excluded_pii.csv": sha_excl},
        parser_version=pver,
        visibility="public",
    )

    # 3. Changed excluded input SHA -> invalidates freshness (both with and without explicit kwarg)!
    assert not is_output_fresh(
        pq_path,
        expected_raw_shas={"raw/good.csv": sha_good},
        expected_excluded_sha256={"raw/excluded_pii.csv": sha_excl_v2},
        parser_version=pver,
        visibility="public",
    )
    assert not is_output_fresh(
        pq_path,
        expected_raw_shas={"raw/good.csv": sha_good, "raw/excluded_pii.csv": sha_excl_v2},
        parser_version=pver,
        visibility="public",
    )

    # 4. Adding or removing an excluded input -> invalidates freshness!
    assert not is_output_fresh(
        pq_path,
        expected_raw_shas={"raw/good.csv": sha_good},
        expected_excluded_sha256={},
        parser_version=pver,
        visibility="public",
    )
    assert not is_output_fresh(
        pq_path,
        expected_raw_shas={"raw/good.csv": sha_good},
        expected_excluded_sha256={
            "raw/excluded_pii.csv": sha_excl,
            "raw/excluded_extra.csv": "4" * 64,
        },
        parser_version=pver,
        visibility="public",
    )
    assert not is_output_fresh(
        pq_path,
        expected_raw_shas={"raw/good.csv": sha_good},
        parser_version=pver,
        visibility="public",
    )

    # 5. Backward compatibility when excluded_input_sha256 is omitted (None).
    plain_pq = tmp_path / "silver" / "v1" / "tabular" / "plain_group.parquet"
    pq_plain, rec_plain = write_parquet_with_receipt(
        df,
        plain_pq,
        source_urls=["r2://bucket/raw/good.csv"],
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256={"raw/good.csv": sha_good},
        visibility="public",
        parser_version=pver,
        adapter_id="tabular",
    )
    plain_payload = json.loads(rec_plain.read_text(encoding="utf-8"))
    assert "excluded_input_sha256" not in plain_payload
    assert "excluded_input_reasons" not in plain_payload
    assert is_output_fresh(
        pq_plain,
        expected_raw_shas={"raw/good.csv": sha_good},
        parser_version=pver,
        visibility="public",
    )
    assert is_output_fresh(
        pq_plain,
        expected_raw_shas={"raw/good.csv": sha_good},
        expected_excluded_sha256={},
        parser_version=pver,
        visibility="public",
    )
    assert not is_output_fresh(
        pq_plain,
        expected_raw_shas={"raw/good.csv": sha_good},
        expected_excluded_sha256={"raw/new_excl.csv": sha_excl},
        parser_version=pver,
        visibility="public",
    )

    # 6. Private path token in excluded_input_sha256 / reasons MUST fail closed before write!
    leaked_pq = tmp_path / "silver" / "v1" / "tabular" / "leaked.parquet"
    leaked_host_path = "/" + "Users" + "/alice/private/voters.csv"
    with pytest.raises(ValueError, match="Private path or secret leak"):
        write_silver_parquet(
            df,
            leaked_pq,
            expected_columns=["county", "votes"],
            source_urls=["r2://bucket/raw/good.csv"],
            entity_grain="voter_aggregate",
            raw_sha256={"raw/good.csv": sha_good},
            excluded_input_sha256={leaked_host_path: sha_excl},
            visibility="public",
            parser_version=pver,
            adapter_id="tabular",
        )
    assert not leaked_pq.exists()
    assert not receipt_path_for(leaked_pq).exists()


def test_prew5_1_stamp_silver_receipt_v2_excluded_inputs(tmp_path: Path) -> None:
    pq_p = tmp_path / "stamped.parquet"
    pd.DataFrame({"county": ["Adams"], "votes": ["5"]}).to_parquet(pq_p, index=False)
    sha_a = "a" * 64
    sha_b = "b" * 64
    pver = adapter_parser_version("chunked_tabular")
    stamp_silver_receipt_v2(
        pq_p,
        source_urls=["r2://bucket/raw/a.csv"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/a.csv": sha_a},
        excluded_input_sha256={"raw/b.csv": sha_b},
        excluded_input_reasons={"raw/b.csv": "member_pii_filename"},
        visibility="public",
        parser_version=pver,
        adapter_id="chunked_tabular",
    )
    assert is_output_fresh(
        pq_p,
        expected_raw_shas={"raw/a.csv": sha_a, "raw/b.csv": sha_b},
        parser_version=pver,
        visibility="public",
    )
    assert not is_output_fresh(
        pq_p,
        expected_raw_shas={"raw/a.csv": sha_a},
        expected_excluded_sha256={"raw/b.csv": "c" * 64},
        parser_version=pver,
        visibility="public",
    )


# ---------------------------------------------------------------------------
# [Pre-W5-2] Atomic Per-Archive Completion Manifests
# ---------------------------------------------------------------------------


def test_prew5_2_completion_manifest_unit_verification_and_invalidation(tmp_path: Path) -> None:
    stage_dir = tmp_path / "stage"
    silver_root = stage_dir / "silver" / "v1"
    pq_p = silver_root / "tabular" / "chunk_other_demo.parquet"
    sha_part = "a" * 64
    sha_excl = "e" * 64
    pver = adapter_parser_version("chunked_other")

    write_silver_parquet(
        pd.DataFrame({"county": ["Adams"], "votes": ["42"]}),
        pq_p,
        expected_columns=["county", "votes"],
        source_urls=["r2://bucket/raw/other/demo.zip"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/other/demo.zip.part000": sha_part},
        visibility="public",
        parser_version=adapter_parser_version("chunked_tabular"),
        adapter_id="chunked_tabular",
        silver_r2_key="silver/v1/tabular/chunk_other_demo.parquet",
    )

    mpath = archive_completion_manifest_path(stage_dir, "demo_slug")
    assert mpath.parent.name == "_completion_manifests"
    assert mpath.name == "demo_slug.complete.json"

    # Missing manifest -> fail closed (None).
    assert (
        load_verified_archive_completion_manifest(
            mpath,
            base_key="raw/other/demo.zip",
            raw_sha256={"raw/other/demo.zip.part000": sha_part},
            parser_version=pver,
            visibility="public",
            silver_v1_root=silver_root,
        )
        is None
    )

    write_archive_completion_manifest(
        mpath,
        base_key="raw/other/demo.zip",
        category="other",
        raw_sha256={"raw/other/demo.zip.part000": sha_part},
        parser_version=pver,
        visibility="public",
        silver_v1_root=silver_root,
        artifacts=[{"silver_r2_key": "silver/v1/tabular/chunk_other_demo.parquet"}],
        skipped_members_by_reason={"csv_err": 1, "member_pii_filename": 2},
        processed_members=1,
        skipped_members=3,
        excluded_input_sha256={"raw/other/demo.zip::voters.csv": sha_excl},
    )

    manifest_raw = json.loads(mpath.read_text(encoding="utf-8"))
    assert manifest_raw["manifest_version"] == ARCHIVE_COMPLETION_MANIFEST_VERSION
    assert_no_private_leaks(manifest_raw, label=mpath.name)

    # Verified complete manifest -> returns verified payload.
    loaded = load_verified_archive_completion_manifest(
        mpath,
        base_key="raw/other/demo.zip",
        raw_sha256={"raw/other/demo.zip.part000": sha_part},
        parser_version=pver,
        visibility="public",
        silver_v1_root=silver_root,
        expected_excluded_sha256={"raw/other/demo.zip::voters.csv": sha_excl},
    )
    assert loaded is not None
    assert loaded["processed_members"] == 1
    assert loaded["skipped_members"] == 3
    assert loaded["skipped_members_by_reason"] == {"csv_err": 1, "member_pii_filename": 2}
    assert loaded["artifacts"][0]["parquet_bytes"] == pq_p.stat().st_size

    # Parser version bump -> invalidates.
    assert (
        load_verified_archive_completion_manifest(
            mpath,
            base_key="raw/other/demo.zip",
            raw_sha256={"raw/other/demo.zip.part000": sha_part},
            parser_version=adapter_parser_version("chunked_other", base_version="9.9.9"),
            visibility="public",
            silver_v1_root=silver_root,
            expected_excluded_sha256={"raw/other/demo.zip::voters.csv": sha_excl},
        )
        is None
    )

    # Raw SHA drift -> invalidates.
    assert (
        load_verified_archive_completion_manifest(
            mpath,
            base_key="raw/other/demo.zip",
            raw_sha256={"raw/other/demo.zip.part000": "9" * 64},
            parser_version=pver,
            visibility="public",
            silver_v1_root=silver_root,
            expected_excluded_sha256={"raw/other/demo.zip::voters.csv": sha_excl},
        )
        is None
    )

    # Tampered Parquet bytes after manifest write -> invalidates.
    orig_bytes = pq_p.read_bytes()
    pq_p.write_bytes(orig_bytes + b"tamper")
    assert (
        load_verified_archive_completion_manifest(
            mpath,
            base_key="raw/other/demo.zip",
            raw_sha256={"raw/other/demo.zip.part000": sha_part},
            parser_version=pver,
            visibility="public",
            silver_v1_root=silver_root,
            expected_excluded_sha256={"raw/other/demo.zip::voters.csv": sha_excl},
        )
        is None
    )

    # Restore valid Parquet, then delete sibling receipt -> invalidates.
    pq_p.write_bytes(orig_bytes)
    rec_p = receipt_path_for(pq_p)
    rec_backup = rec_p.read_text(encoding="utf-8")
    rec_p.unlink()
    assert (
        load_verified_archive_completion_manifest(
            mpath,
            base_key="raw/other/demo.zip",
            raw_sha256={"raw/other/demo.zip.part000": sha_part},
            parser_version=pver,
            visibility="public",
            silver_v1_root=silver_root,
            expected_excluded_sha256={"raw/other/demo.zip::voters.csv": sha_excl},
        )
        is None
    )

    # Restore receipt, then delete Parquet -> invalidates.
    rec_p.write_text(rec_backup, encoding="utf-8")
    pq_p.unlink()
    assert (
        load_verified_archive_completion_manifest(
            mpath,
            base_key="raw/other/demo.zip",
            raw_sha256={"raw/other/demo.zip.part000": sha_part},
            parser_version=pver,
            visibility="public",
            silver_v1_root=silver_root,
            expected_excluded_sha256={"raw/other/demo.zip::voters.csv": sha_excl},
        )
        is None
    )


def test_prew5_2_chunked_resume_requires_verified_completion_manifest(tmp_path: Path) -> None:
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        csv_data = b"county,contest,votes\nMaricopa,Gov,1200\n"
        ti = tarfile.TarInfo("results/az_2024.csv")
        ti.size = len(csv_data)
        tf.addfile(ti, io.BytesIO(csv_data))

    base_key = "raw/canvass/az_2024_canvass_tier20.tar.gz"
    rows, blobs = _split_into_part_records(
        base_key, tar_buf.getvalue(), n_parts=2, source_group="tier20_az"
    )
    client = _FakeR2Client(blobs)
    stage = tmp_path / "stage"

    # 1. Full run writes Parquet + receipt + atomic completion manifest.
    cat1 = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["canvass"],
        min_free_gib=0.01,
        keep_local=True,
    )
    assert cat1["summary"]["processed_archives"] == 1
    assert len(client.download_calls) == 2

    manifests = list((stage / "_completion_manifests").glob("*.complete.json"))
    assert len(manifests) == 1
    mpath = manifests[0]

    # 2. Verified manifest present -> --resume and --only-stale BOTH cleanly skip (0 downloads!).
    client.download_calls.clear()
    cat_resume = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["canvass"],
        min_free_gib=0.01,
        keep_local=True,
        resume=True,
    )
    assert cat_resume["summary"]["resumed_archives"] == 1
    assert cat_resume["summary"]["processed_archives"] == 0
    assert client.download_calls == []

    cat_stale = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["canvass"],
        min_free_gib=0.01,
        keep_local=True,
        only_stale=True,
    )
    assert cat_stale["summary"]["resumed_archives"] == 1
    assert client.download_calls == []

    # 3. Simulated crash midway: Parquet on disk, completion manifest missing -> MUST NOT skip!
    mpath.unlink()
    client.download_calls.clear()
    cat_after_crash = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["canvass"],
        min_free_gib=0.01,
        keep_local=True,
        resume=True,
    )
    assert cat_after_crash["summary"]["resumed_archives"] == 0
    assert cat_after_crash["summary"]["processed_archives"] == 1
    assert len(client.download_calls) == 2
    assert mpath.is_file()

    # 4. Tampered Parquet after manifest write -> MUST NOT skip!
    pq_file = stage / cat1["artifacts"][0]["silver_r2_key"]
    pq_file.write_bytes(pq_file.read_bytes() + b"corrupt")
    client.download_calls.clear()
    cat_tampered = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["canvass"],
        min_free_gib=0.01,
        keep_local=True,
        only_stale=True,
    )
    assert cat_tampered["summary"]["resumed_archives"] == 0
    assert cat_tampered["summary"]["processed_archives"] == 1
    assert len(client.download_calls) == 2


def test_prew5_2_canvass_pdf_manifest_written_strictly_after_accumulator_flush(
    tmp_path: Path,
) -> None:
    """Canvass archive adding to shared PDF accumulator writes manifest only after flush."""
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        pdf_stub = b"%PDF-1.4\n%%EOF\n"
        ti = tarfile.TarInfo("reports/canvass_2024.pdf")
        ti.size = len(pdf_stub)
        tf.addfile(ti, io.BytesIO(pdf_stub))

    base_key = "raw/canvass/az_2024_pdf_canvass_tier20.tar.gz"
    rows, blobs = _split_into_part_records(
        base_key, tar_buf.getvalue(), n_parts=2, source_group="tier20_az"
    )
    client = _FakeR2Client(blobs)
    stage = tmp_path / "stage"

    def _fake_extract_pdf(
        _path: Path,
        *,
        source_r2_key: str,
        source_sha256: str,
        source_group: str,
        source_trust: str,
        **_kw: object,
    ) -> PdfExtractionResult:
        return PdfExtractionResult(
            summary={
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "source_group": source_group,
                "source_trust": source_trust,
                "doc_category": "canvass_or_reconciliation",
                "page_count": 1,
                "extracted_pages": 1,
                "mean_chars_per_page": 200.0,
                "needs_ocr": False,
                "pii_flagged": False,
                "detected_years_json": "[2024]",
                "table_rows_extracted": 0,
                "title_preview": "AZ Canvass",
                "extractor_version": "pdf_tables@1.0.0",
                "extractor_tool": "pdftotext",
            },
            table_rows=[],
            needs_ocr=False,
            pii_flagged=False,
        )

    # Simulate crash inside _flush_canvass_pdf_accumulator -> NO manifest written!
    with (
        patch(
            "r2_silver_intake.cli.normalize_r2_chunked.extract_pdf_document",
            side_effect=_fake_extract_pdf,
        ),
        patch(
            "r2_silver_intake.cli.normalize_r2_chunked._flush_canvass_pdf_accumulator",
            side_effect=RuntimeError("simulated_flush_crash"),
        ),
    ):
        with pytest.raises(RuntimeError, match="simulated_flush_crash"):
            run_chunked_normalization(
                rows,
                client=client,  # type: ignore[arg-type]
                stage_dir=stage,
                categories=["canvass"],
                min_free_gib=0.01,
                keep_local=True,
            )
    assert not list((stage / "_completion_manifests").glob("*.complete.json"))

    # Now let flush succeed -> manifest includes shared PDF summary, and --resume skips!
    client.download_calls.clear()
    with patch(
        "r2_silver_intake.cli.normalize_r2_chunked.extract_pdf_document",
        side_effect=_fake_extract_pdf,
    ):
        cat_ok = run_chunked_normalization(
            rows,
            client=client,  # type: ignore[arg-type]
            stage_dir=stage,
            categories=["canvass"],
            min_free_gib=0.01,
            keep_local=True,
        )
        assert cat_ok["summary"]["processed_archives"] == 1
        manifests = list((stage / "_completion_manifests").glob("*.complete.json"))
        assert len(manifests) == 1
        m_doc = json.loads(manifests[0].read_text(encoding="utf-8"))
        assert any(
            a["silver_r2_key"] == "silver/v1/pdf_reports/chunk_canvass_pdf_summary.parquet"
            for a in m_doc["artifacts"]
        )

        client.download_calls.clear()
        cat_resumed = run_chunked_normalization(
            rows,
            client=client,  # type: ignore[arg-type]
            stage_dir=stage,
            categories=["canvass"],
            min_free_gib=0.01,
            keep_local=True,
            resume=True,
        )
        assert cat_resumed["summary"]["resumed_archives"] == 1
        assert client.download_calls == []


# ---------------------------------------------------------------------------
# S4: Chunked Skip Observability & Policy Constant Consolidation
# ---------------------------------------------------------------------------


def test_s4_summarize_skipped_members_normalizes_and_sorts() -> None:
    skipped = [
        {"member": "b.csv", "reason": "csv_err:ParserError line 12"},
        {"member": "c.csv", "reason": "csv_err:UnicodeDecodeError"},
        {"member": "x.xls", "reason": "xls_err:invalid ole2"},
        {"member": "v.csv", "reason": "cvr_err:no contests"},
        {"member": "g.geojson", "reason": "gis_err:ST_Read failed"},
        {"member": "p.pdf", "reason": "pdf_err:timeout"},
        {"member": "t.txt", "reason": "text_err:binary_null_bytes_in_text"},
        {"member": "voters_2024.csv", "reason": "member_pii_filename"},
        {"member": "voters_2020.csv", "reason": "member_pii_filename"},
        {"member": "sums.txt", "reason": "skip_marker_member"},
        {"member": "rla.csv", "reason": "rla_forbidden_cvr_col"},
        {"member": "pii.csv", "reason": "pii_col_gate"},
        {"member": "sig1", "reason": "pii_entity_grain_gate"},
        {"member": "notes.txt", "reason": "non_tabular_text_member"},
        {"member": "huge.json", "reason": "oversized_block_blob"},
        {"member": "scan.pdf", "reason": "pdf_pii_marker_blocked"},
    ]
    summary = _summarize_skipped_members(skipped)
    assert list(summary.keys()) == sorted(summary.keys())
    assert summary == {
        "csv_err": 2,
        "cvr_err": 1,
        "gis_err": 1,
        "member_pii_filename": 2,
        "non_tabular_text_member": 1,
        "oversized_block_blob": 1,
        "pdf_err": 1,
        "pdf_pii_marker_blocked": 1,
        "pii_col_gate": 1,
        "pii_entity_grain_gate": 1,
        "rla_forbidden_cvr_col": 1,
        "skip_marker_member": 1,
        "text_err": 1,
        "xls_err": 1,
    }


def test_s4_mixed_and_gis_archives_emit_skipped_members_by_reason(tmp_path: Path) -> None:
    # 1. Mixed canvass tar.gz: clean CSV + PII filename + skip marker + prose txt + PII col CSV
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        files = {
            "results/clean.csv": b"county,votes\nAdams,100\n",
            "results/voter roll 2024.csv": b"county,votes\nAdams,1\n",
            "results/sha256sums.txt": b"abc123  clean.csv\n",
            "results/notes.txt": b"This is plain prose documentation without delimiters.\n",
            "results/has_pii_col.csv": (
                b"county,ssn,votes\nAdams,123-45-6789,5\nBaker,987-65-4321,8\n"
            ),
        }
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

    r_can, b_can = _split_into_part_records(
        "raw/canvass/az_2024_skip_obs_tier20.tar.gz",
        tar_buf.getvalue(),
        n_parts=2,
        source_group="tier20_az",
    )

    # 2. GIS ZIP with 1 clean CSV + 1 PII filename member + 1 corrupt GeoJSON member
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("vtd_stats.csv", "geoid,pop\n08001,500\n")
        zf.writestr("voter list 2024.csv", "geoid,pop\n08001,1\n")
        zf.writestr("broken.geojson", "not valid geojson {{{")

    r_gis, b_gis = _split_into_part_records(
        "raw/gis/dra2020_vtd_skip_obs.zip",
        zip_buf.getvalue(),
        n_parts=2,
        source_group="dra2020",
    )

    client = _FakeR2Client({**b_can, **b_gis})
    stage = tmp_path / "stage"
    cat = run_chunked_normalization(
        r_can + r_gis,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["canvass", "gis"],
        min_free_gib=0.01,
        keep_local=True,
    )

    by_key = {rep["base_key"]: rep for rep in cat["archives"]}
    can_rep = by_key["raw/canvass/az_2024_skip_obs_tier20.tar.gz"]
    assert can_rep["skipped_members"] == 4
    assert can_rep["skipped_members_by_reason"] == {
        "member_pii_filename": 1,
        "non_tabular_text_member": 1,
        "pii_col_gate": 1,
        "skip_marker_member": 1,
    }

    gis_rep = by_key["raw/gis/dra2020_vtd_skip_obs.zip"]
    assert gis_rep["skipped_members"] == 2
    assert gis_rep["skipped_members_by_reason"] == {
        "gis_err": 1,
        "member_pii_filename": 1,
    }

    assert cat["summary"]["skipped_members_by_reason"] == {
        "gis_err": 1,
        "member_pii_filename": 2,
        "non_tabular_text_member": 1,
        "pii_col_gate": 1,
        "skip_marker_member": 1,
    }
    assert_no_private_leaks(cat, label="s4_catalog")


def test_s4_no_bare_private_restricted_license_literal_in_normalize_r2_chunked() -> None:
    chunked_src = (
        Path(__file__).resolve().parents[1] / "r2_silver_intake" / "cli" / "normalize_r2_chunked.py"
    ).read_text(encoding="utf-8")
    assert '"private_browser_or_terms_restricted"' not in chunked_src
    assert "'private_browser_or_terms_restricted'" not in chunked_src
    assert "PRIVATE_RESTRICTED_LICENSE" in chunked_src

    rows, _ = _split_into_part_records(
        "raw/other/restricted.zip",
        b"PK\x03\x04dummy",
        n_parts=1,
        license_class=PRIVATE_RESTRICTED_LICENSE,
    )
    admitted, excluded = group_and_filter_chunked_archives(rows)
    assert admitted == []
    assert len(excluded) == 1
    assert excluded[0]["reason"] == PRIVATE_RESTRICTED_LICENSE
