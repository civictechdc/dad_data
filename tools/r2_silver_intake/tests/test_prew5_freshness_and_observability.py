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
    _resolve_manifest_artifact_path,
    adapter_parser_version,
    archive_completion_manifest_path,
    is_output_fresh,
    load_verified_archive_completion_manifest,
    stamp_silver_receipt_v2,
    write_archive_completion_manifest,
)
from r2_silver_intake.cli.normalize_r2_chunked import (
    ChunkedArchive,
    ChunkPart,
    _summarize_skipped_members,
    _verify_manifest_artifacts_fresh,
    extract_cvr_archive,
    group_and_filter_chunked_archives,
    run_chunked_normalization,
)
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION, receipt_path_for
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


# ---------------------------------------------------------------------------
# Review Regression Tests (Findings 1-5)
# ---------------------------------------------------------------------------


def test_finding1_manifest_artifact_path_rejects_traversal_mismatch_and_prefix_fabrication(
    tmp_path: Path,
) -> None:
    stage_dir = tmp_path / "stage"
    pub_root = stage_dir / "silver" / "v1"
    priv_root = stage_dir / "silver_private" / "v1"
    pub_pq = pub_root / "tabular" / "chunk_other_ok.parquet"
    priv_pq = priv_root / "tabular" / "chunk_priv_ok.parquet"
    sha_p = "a" * 64
    pver = adapter_parser_version("chunked_other")

    write_silver_parquet(
        pd.DataFrame({"county": ["Adams"], "votes": ["10"]}),
        pub_pq,
        expected_columns=["county", "votes"],
        source_urls=["r2://bucket/raw/other/ok.zip"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/other/ok.zip.part000": sha_p},
        visibility="public",
        parser_version=adapter_parser_version("chunked_tabular"),
        adapter_id="chunked_tabular",
        silver_r2_key="silver/v1/tabular/chunk_other_ok.parquet",
    )
    write_silver_parquet(
        pd.DataFrame({"county": ["Adams"], "votes": ["10"]}),
        priv_pq,
        expected_columns=["county", "votes"],
        source_urls=["r2://bucket/raw/private/ok.zip"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/private/ok.zip.part000": sha_p},
        visibility="private",
        parser_version=adapter_parser_version("chunked_tabular"),
        adapter_id="chunked_tabular",
        silver_r2_key="silver_private/v1/tabular/chunk_priv_ok.parquet",
    )

    # Traversal silver_r2_key alongside clean relative_path MUST fail closed!
    bad_entries = [
        {
            "relative_path": "tabular/chunk_other_ok.parquet",
            "silver_r2_key": "silver/v1/../../evil.parquet",
        },
        {
            "relative_path": "tabular/chunk_other_ok.parquet",
            "silver_r2_key": "silver/v1/tabular/different.parquet",
        },
        {
            "relative_path": "tabular/chunk_other_ok.parquet",
            "silver_r2_key": "silver_private/v1/tabular/chunk_other_ok.parquet",
        },
    ]
    for bad in bad_entries:
        assert _resolve_manifest_artifact_path(pub_root, bad, visibility="public") is None
        with pytest.raises(ValueError, match="Cannot resolve artifact"):
            write_archive_completion_manifest(
                archive_completion_manifest_path(stage_dir, "bad"),
                base_key="raw/other/ok.zip",
                category="other",
                raw_sha256={"raw/other/ok.zip.part000": sha_p},
                parser_version=pver,
                visibility="public",
                silver_v1_root=pub_root,
                artifacts=[bad],
            )

    # Private manifest with only relative_path MUST emit silver_private/v1/ (never silver/v1/).
    priv_mpath = archive_completion_manifest_path(stage_dir, "priv_ok")
    write_archive_completion_manifest(
        priv_mpath,
        base_key="raw/private/ok.zip",
        category="other",
        raw_sha256={"raw/private/ok.zip.part000": sha_p},
        parser_version=pver,
        visibility="private",
        silver_v1_root=priv_root,
        artifacts=[{"relative_path": "tabular/chunk_priv_ok.parquet"}],
    )
    priv_doc = json.loads(priv_mpath.read_text(encoding="utf-8"))
    assert priv_doc["artifacts"][0]["silver_r2_key"] == (
        "silver_private/v1/tabular/chunk_priv_ok.parquet"
    )
    assert (
        load_verified_archive_completion_manifest(
            priv_mpath,
            base_key="raw/private/ok.zip",
            raw_sha256={"raw/private/ok.zip.part000": sha_p},
            parser_version=pver,
            visibility="private",
            silver_v1_root=priv_root,
        )
        is not None
    )

    # Tampered silver_r2_key in manifest on disk MUST fail closed on load & fresh check.
    pub_mpath = archive_completion_manifest_path(stage_dir, "pub_ok")
    write_archive_completion_manifest(
        pub_mpath,
        base_key="raw/other/ok.zip",
        category="other",
        raw_sha256={"raw/other/ok.zip.part000": sha_p},
        parser_version=pver,
        visibility="public",
        silver_v1_root=pub_root,
        artifacts=[{"silver_r2_key": "silver/v1/tabular/chunk_other_ok.parquet"}],
    )
    tampered = json.loads(pub_mpath.read_text(encoding="utf-8"))
    tampered["artifacts"][0]["silver_r2_key"] = "silver/v1/../../escape.parquet"
    pub_mpath.write_text(json.dumps(tampered), encoding="utf-8")
    assert (
        load_verified_archive_completion_manifest(
            pub_mpath,
            base_key="raw/other/ok.zip",
            raw_sha256={"raw/other/ok.zip.part000": sha_p},
            parser_version=pver,
            visibility="public",
            silver_v1_root=pub_root,
        )
        is None
    )
    arch = ChunkedArchive(
        base_key="raw/other/ok.zip",
        slug="pub_ok",
        category="other",
        source_group="grp",
        source_trust="official_or_primary",
        parts=(
            ChunkPart(
                r2_key="raw/other/ok.zip.part000",
                part_index=0,
                stored_bytes=10,
                sha256=sha_p,
                license_class="open_academic_civic",
                quarantine_reason="",
                route="tabular",
                source_group="grp",
                source_trust="official_or_primary",
                vendor_hint="",
            ),
        ),
        total_bytes=10,
    )
    assert (
        _verify_manifest_artifacts_fresh(
            tampered, arch, pub_root, {"raw/other/ok.zip.part000": sha_p}
        )
        is None
    )


@pytest.mark.parametrize(
    "forbidden_token",
    [
        PRIVATE_RESTRICTED_LICENSE,
        "silver_private/v1/voters.parquet",
        ENCLAVE_CLASSIFICATION,
        "private_enclave_restricted",
    ],
)
def test_finding2_public_receipts_and_manifests_reject_private_enclave_tokens(
    tmp_path: Path,
    forbidden_token: str,
) -> None:
    df = pd.DataFrame({"county": ["Adams"], "votes": ["10"]})
    sha_a = "1" * 64
    sha_b = "2" * 64
    pver = adapter_parser_version("tabular")

    # 1. Public write_silver_parquet rejects forbidden tokens in excluded_input_reasons & keys.
    out_pq = tmp_path / "silver" / "v1" / "tabular" / "blocked.parquet"
    with pytest.raises(ValueError, match="Forbidden private/enclave token"):
        write_silver_parquet(
            df,
            out_pq,
            expected_columns=["county", "votes"],
            source_urls=["r2://bucket/raw/a.csv"],
            entity_grain="voter_aggregate",
            raw_sha256={"raw/a.csv": sha_a},
            excluded_input_sha256={"raw/b.csv": sha_b},
            excluded_input_reasons={"raw/b.csv": f"blocked:{forbidden_token}"},
            visibility="public",
            parser_version=pver,
            adapter_id="tabular",
        )
    assert not out_pq.exists()

    with pytest.raises(ValueError, match="Forbidden private/enclave token"):
        write_silver_parquet(
            df,
            out_pq,
            expected_columns=["county", "votes"],
            source_urls=["r2://bucket/raw/a.csv"],
            entity_grain="voter_aggregate",
            raw_sha256={"raw/a.csv": sha_a},
            excluded_input_sha256={f"key/{forbidden_token}": sha_b},
            visibility="public",
            parser_version=pver,
            adapter_id="tabular",
        )
    assert not out_pq.exists()

    # 2. Public write_archive_completion_manifest rejects the same forbidden tokens before write.
    clean_pq = tmp_path / "silver" / "v1" / "tabular" / "clean.parquet"
    write_silver_parquet(
        df,
        clean_pq,
        expected_columns=["county", "votes"],
        source_urls=["r2://bucket/raw/a.csv"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/a.csv": sha_a},
        visibility="public",
        parser_version=pver,
        adapter_id="tabular",
        silver_r2_key="silver/v1/tabular/clean.parquet",
    )
    mpath = archive_completion_manifest_path(tmp_path, "pub_blocked")
    with pytest.raises(ValueError, match="Forbidden private/enclave token"):
        write_archive_completion_manifest(
            mpath,
            base_key="raw/other/a.zip",
            category="other",
            raw_sha256={"raw/other/a.zip.part000": sha_a},
            parser_version=pver,
            visibility="public",
            silver_v1_root=tmp_path / "silver" / "v1",
            artifacts=[{"silver_r2_key": "silver/v1/tabular/clean.parquet"}],
            excluded_input_sha256={"raw/b.csv": sha_b},
            excluded_input_reasons={"raw/b.csv": forbidden_token},
        )
    assert not mpath.exists()

    # 3. Private visibility still allows enclave/restricted markers in excluded_input_reasons.
    priv_pq = tmp_path / "silver_private" / "v1" / "tabular" / "priv_ok.parquet"
    write_silver_parquet(
        df,
        priv_pq,
        expected_columns=["county", "votes"],
        source_urls=["r2://bucket/raw/a.csv"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/a.csv": sha_a},
        excluded_input_sha256={"raw/b.csv": sha_b},
        excluded_input_reasons={"raw/b.csv": forbidden_token},
        visibility="private",
        parser_version=pver,
        adapter_id="tabular",
        silver_r2_key="silver_private/v1/tabular/priv_ok.parquet",
    )
    assert priv_pq.is_file()


def test_finding3_overlapping_keys_empty_raw_and_verify_manifest_with_excluded_inputs(
    tmp_path: Path,
) -> None:
    stage_dir = tmp_path / "stage"
    silver_root = stage_dir / "silver" / "v1"
    pq_p = silver_root / "tabular" / "chunk_other_mix.parquet"
    sha_a = "1" * 64
    sha_b = "2" * 64
    sha_tamper = "9" * 64
    pver_tab = adapter_parser_version("chunked_tabular")
    pver_arch = adapter_parser_version("chunked_other")

    write_silver_parquet(
        pd.DataFrame({"county": ["Adams"], "votes": ["10"]}),
        pq_p,
        expected_columns=["county", "votes"],
        source_urls=["r2://bucket/raw/other/mix.zip"],
        entity_grain="voter_aggregate",
        raw_sha256={"raw/other/mix.zip.part000": sha_a},
        excluded_input_sha256={"raw/other/mix.zip::pii.csv": sha_b},
        excluded_input_reasons={"raw/other/mix.zip::pii.csv": "pii_col_gate"},
        visibility="public",
        parser_version=pver_tab,
        adapter_id="chunked_tabular",
        silver_r2_key="silver/v1/tabular/chunk_other_mix.parquet",
    )

    # 1. Valid Parquet with excluded_input_sha256 MUST NOT falsely invalidate in
    #    _verify_manifest_artifacts_fresh!
    mpath = archive_completion_manifest_path(stage_dir, "mix")
    write_archive_completion_manifest(
        mpath,
        base_key="raw/other/mix.zip",
        category="other",
        raw_sha256={"raw/other/mix.zip.part000": sha_a},
        parser_version=pver_arch,
        visibility="public",
        silver_v1_root=silver_root,
        artifacts=[{"silver_r2_key": "silver/v1/tabular/chunk_other_mix.parquet"}],
        excluded_input_sha256={"raw/other/mix.zip::pii.csv": sha_b},
    )
    loaded = load_verified_archive_completion_manifest(
        mpath,
        base_key="raw/other/mix.zip",
        raw_sha256={"raw/other/mix.zip.part000": sha_a},
        parser_version=pver_arch,
        visibility="public",
        silver_v1_root=silver_root,
        expected_excluded_sha256={"raw/other/mix.zip::pii.csv": sha_b},
    )
    assert loaded is not None
    arch = ChunkedArchive(
        base_key="raw/other/mix.zip",
        slug="mix",
        category="other",
        source_group="grp",
        source_trust="official_or_primary",
        parts=(
            ChunkPart(
                r2_key="raw/other/mix.zip.part000",
                part_index=0,
                stored_bytes=10,
                sha256=sha_a,
                license_class="open_academic_civic",
                quarantine_reason="",
                route="tabular",
                source_group="grp",
                source_trust="official_or_primary",
                vendor_hint="",
            ),
        ),
        total_bytes=10,
    )
    verified_arts = _verify_manifest_artifacts_fresh(
        loaded, arch, silver_root, {"raw/other/mix.zip.part000": sha_a}
    )
    assert verified_arts is not None
    assert len(verified_arts) == 1

    # 2. Overlapping key between raw_sha256 and excluded_input_sha256 -> MUST fail closed!
    rec_p = receipt_path_for(pq_p)
    orig_rec = json.loads(rec_p.read_text(encoding="utf-8"))
    overlap_rec = dict(orig_rec)
    overlap_rec["raw_input_sha256"] = {"raw/other/mix.zip.part000": sha_tamper}
    overlap_rec["raw_sha256"] = {"raw/other/mix.zip.part000": sha_tamper}
    overlap_rec["excluded_input_sha256"] = {"raw/other/mix.zip.part000": sha_a}
    rec_p.write_text(json.dumps(overlap_rec), encoding="utf-8")
    assert not is_output_fresh(
        pq_p,
        expected_raw_shas={"raw/other/mix.zip.part000": sha_a},
        parser_version=pver_tab,
        visibility="public",
    )

    # 3. Empty value in raw_sha256 -> MUST fail closed!
    empty_val_rec = dict(orig_rec)
    empty_val_rec["raw_input_sha256"] = {"raw/other/mix.zip.part000": ""}
    empty_val_rec["raw_sha256"] = {"raw/other/mix.zip.part000": ""}
    empty_val_rec.pop("excluded_input_sha256", None)
    rec_p.write_text(json.dumps(empty_val_rec), encoding="utf-8")
    assert not is_output_fresh(
        pq_p,
        expected_raw_shas={"raw/other/mix.zip.part000": sha_a},
        parser_version=pver_tab,
        visibility="public",
    )

    # 4. Empty raw_sha256 satisfied solely by excluded_input_sha256 when expected_excluded is None
    #    -> MUST fail closed!
    empty_raw_rec = dict(orig_rec)
    empty_raw_rec["raw_input_sha256"] = {}
    empty_raw_rec["raw_sha256"] = {}
    empty_raw_rec["excluded_input_sha256"] = {"raw/other/mix.zip::pii.csv": sha_b}
    rec_p.write_text(json.dumps(empty_raw_rec), encoding="utf-8")
    assert not is_output_fresh(
        pq_p,
        expected_raw_shas={"raw/other/mix.zip::pii.csv": sha_b},
        parser_version=pver_tab,
        visibility="public",
    )

    # Same overlapping-key & empty-raw checks on load_verified_archive_completion_manifest!
    rec_p.write_text(json.dumps(orig_rec), encoding="utf-8")
    m_doc = json.loads(mpath.read_text(encoding="utf-8"))
    m_overlap = dict(m_doc)
    m_overlap["raw_sha256"] = {"raw/other/mix.zip.part000": sha_tamper}
    m_overlap["excluded_input_sha256"] = {"raw/other/mix.zip.part000": sha_a}
    mpath.write_text(json.dumps(m_overlap), encoding="utf-8")
    assert (
        load_verified_archive_completion_manifest(
            mpath,
            base_key="raw/other/mix.zip",
            raw_sha256={"raw/other/mix.zip.part000": sha_a},
            parser_version=pver_arch,
            visibility="public",
            silver_v1_root=silver_root,
        )
        is None
    )


def test_finding4_selective_replay_refreshes_untouched_sibling_canvass_pdf_manifests(
    tmp_path: Path,
) -> None:
    """Run 1 (A+B) -> Run 2 (--clusters grp_b --only-stale) -> Run 3 (full --only-stale): 0 dl."""

    def _make_pdf_tar(member_name: str, pdf_bytes: bytes) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            ti = tarfile.TarInfo(member_name)
            ti.size = len(pdf_bytes)
            tf.addfile(ti, io.BytesIO(pdf_bytes))
        return buf.getvalue()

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
                "title_preview": f"Canvass {source_group}",
                "extractor_version": "pdf_tables@1.0.0",
                "extractor_tool": "pdftotext",
            },
            table_rows=[],
            needs_ocr=False,
            pii_flagged=False,
        )

    r_a, b_a = _split_into_part_records(
        "raw/canvass/az_2024_a_tier20.tar.gz",
        _make_pdf_tar("reports/a.pdf", b"%PDF-1.4\n%A-v1\n%%EOF\n"),
        n_parts=2,
        source_group="grp_a",
    )
    r_b_v1, b_b_v1 = _split_into_part_records(
        "raw/canvass/az_2024_b_tier20.tar.gz",
        _make_pdf_tar("reports/b.pdf", b"%PDF-1.4\n%B-v1\n%%EOF\n"),
        n_parts=2,
        source_group="grp_b",
    )
    r_b_v2, b_b_v2 = _split_into_part_records(
        "raw/canvass/az_2024_b_tier20.tar.gz",
        _make_pdf_tar("reports/b.pdf", b"%PDF-1.4\n%B-v2-updated\n%%EOF\n"),
        n_parts=2,
        source_group="grp_b",
    )

    stage = tmp_path / "stage"
    with patch(
        "r2_silver_intake.cli.normalize_r2_chunked.extract_pdf_document",
        side_effect=_fake_extract_pdf,
    ):
        # Run 1: full run over A + B.
        client1 = _FakeR2Client({**b_a, **b_b_v1})
        cat1 = run_chunked_normalization(
            r_a + r_b_v1,
            client=client1,  # type: ignore[arg-type]
            stage_dir=stage,
            categories=["canvass"],
            min_free_gib=0.01,
            keep_local=True,
        )
        assert cat1["summary"]["processed_archives"] == 2

        # Run 2: selective replay of ONLY grp_b (with updated raw bytes -> rewrites shared PDF).
        client2 = _FakeR2Client({**b_a, **b_b_v2})
        cat2 = run_chunked_normalization(
            r_a + r_b_v2,
            client=client2,  # type: ignore[arg-type]
            stage_dir=stage,
            categories=["canvass"],
            min_free_gib=0.01,
            keep_local=True,
            only_stale=True,
            allowed_clusters=("grp_b",),
        )
        assert cat2["summary"]["processed_archives"] == 1
        assert len(client2.download_calls) == 2

        # Run 3: full unfiltered --only-stale over A + B -> BOTH cleanly resumed (0 downloads!).
        client3 = _FakeR2Client({**b_a, **b_b_v2})
        cat3 = run_chunked_normalization(
            r_a + r_b_v2,
            client=client3,  # type: ignore[arg-type]
            stage_dir=stage,
            categories=["canvass"],
            min_free_gib=0.01,
            keep_local=True,
            only_stale=True,
        )
        assert cat3["summary"]["resumed_archives"] == 2
        assert cat3["summary"]["processed_archives"] == 0
        assert client3.download_calls == []


def test_finding5_oversized_pdf_cvr_and_error_report_include_skip_observability(
    tmp_path: Path,
) -> None:
    # 1. oversized_pdf_cvr_skipped return site includes skipped_members & skipped_members_by_reason.
    pdf_path = tmp_path / "huge_cvr.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    arch = ChunkedArchive(
        base_key="raw/cvr/huge_cvr.pdf",
        slug="huge_cvr",
        category="cvr",
        source_group="cvr_grp",
        source_trust="official_or_primary",
        parts=(),
        total_bytes=1024,
    )
    with patch("r2_silver_intake.cli.normalize_r2_chunked.MAX_PDF_CVR_BYTES", 4):
        rep = extract_cvr_archive(
            arch,
            pdf_path,
            "a" * 64,
            tmp_root=tmp_path,
            stage_dir=tmp_path / "stage",
            client=None,
            bucket="bucket",
            upload=False,
            keep_local=True,
            extra_quarantine={},
        )
    assert rep["reason"] == "oversized_pdf_cvr_skipped"
    assert rep["skipped_members"] == 0
    assert rep["skipped_members_by_reason"] == {}

    # 2. run_chunked_normalization error report includes skipped_members* and redacts host paths.
    rows, blobs = _split_into_part_records(
        "raw/other/fail_test.csv",
        b"county,votes\nAdams,1\n",
        n_parts=1,
    )
    leaked_err = RuntimeError("boom at " + "/" + "var/folders" + "/xx/secret_file.csv")
    client = _FakeR2Client(blobs)
    with patch(
        "r2_silver_intake.cli.normalize_r2_chunked.extract_other_archive",
        side_effect=leaked_err,
    ):
        cat = run_chunked_normalization(
            rows,
            client=client,  # type: ignore[arg-type]
            stage_dir=tmp_path / "stage_err",
            categories=["other"],
            min_free_gib=0.01,
            keep_local=True,
        )
    assert cat["summary"]["failed_archives"] == 1
    err_rep = cat["archives"][0]
    assert err_rep["status"] == "error"
    assert err_rep["skipped_members"] == 0
    assert err_rep["skipped_members_by_reason"] == {}
    assert "<REDACTED>" in err_rep["error"]
    assert_no_private_leaks(cat, label="error_report_catalog")


def test_normalize_r2_silver_enr_excluded_input_freshness_parity(tmp_path: Path) -> None:
    import json

    from r2_silver_intake.cli.normalize_r2_silver import run_enr_family

    valid_json = json.dumps(
        {
            "electionDate": "2024-11-05",
            "electionName": "General",
            "results": {
                "id": "1",
                "name": "Countywide",
                "ballotItems": [
                    {
                        "id": "10",
                        "name": "Governor",
                        "voteFor": 1,
                        "ballotOptions": [
                            {"id": "1", "name": "Alice", "voteCount": 10},
                        ],
                    }
                ],
            },
        }
    ).encode("utf-8")
    good_key = "raw/ga/good_enr.json"
    bad_key = "raw/ga/bad_enr.json"
    good_sha = "1" * 64
    bad_sha = "2" * 64
    payloads = {good_key: valid_json, bad_key: b"{not-valid-json"}
    downloads: list[str] = []

    class _FakeClient:
        def download_to_file(self, key: str, dest_path: Path, **_kwargs: Any) -> None:
            downloads.append(key)
            dest_path.write_bytes(payloads[key])

    rows = [
        {
            "r2_key": good_key,
            "sha256": good_sha,
            "stored_bytes": len(valid_json),
            "route": "json_enr",
            "vendor_hint": "enhancedvoting_json",
            "license_class": "open_academic_civic",
            "source_trust": "official_or_primary",
        },
        {
            "r2_key": bad_key,
            "sha256": bad_sha,
            "stored_bytes": len(payloads[bad_key]),
            "route": "json_enr",
            "vendor_hint": "enhancedvoting_json",
            "license_class": "open_academic_civic",
            "source_trust": "official_or_primary",
        },
    ]
    stage_dir = tmp_path / "stage_enr"
    stage_dir.mkdir(parents=True)
    rep1 = run_enr_family(
        rows,
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=10 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=False,
    )
    assert rep1["processed_files"] == 1
    assert rep1["skipped_files"] == 1
    rec_path = (
        stage_dir / "silver" / "v1" / "enr" / "election_results_canonical.parquet.sha256.json"
    )
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    assert rec["raw_sha256"] == {good_key: good_sha}
    assert rec["excluded_input_sha256"] == {bad_key: bad_sha}
    assert "parse_err" in rec["excluded_input_reasons"][bad_key]

    # Run 2: unchanged mixed group skips cleanly with 0 downloads!
    downloads.clear()
    rep2 = run_enr_family(
        rows,
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=10 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=True,
    )
    assert rep2["fresh_skipped"] == 1
    assert downloads == []

    # Run 3: changed SHA on excluded input invalidates freshness!
    rows_changed = [dict(rows[0]), {**rows[1], "sha256": "3" * 64}]
    downloads.clear()
    rep3 = run_enr_family(
        rows_changed,
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=10 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=True,
    )
    assert rep3.get("fresh_skipped", 0) == 0
    assert sorted(downloads) == [bad_key, good_key]


def test_normalize_r2_silver_tabular_mixed_cluster_only_stale_index_parity(tmp_path: Path) -> None:
    import json

    import pandas as pd

    from r2_silver_intake.cli.normalize_r2_silver import (
        _record_excluded_input,
        run_tabular_cluster_family,
    )

    good_csv = b"county,precinct,votes\nWake,01,42\n"
    bad_pii_csv = b"county,vuid,name\nWake,123,Jane Doe\n"
    good_key = "raw/nc/good.csv"
    bad_key = "raw/nc/bad_pii.csv"
    good_sha = "4" * 64
    bad_sha = "5" * 64
    payloads = {good_key: good_csv, bad_key: bad_pii_csv}
    downloads: list[str] = []

    class _FakeClient:
        def download_to_file(self, key: str, dest_path: Path, **_kwargs: Any) -> None:
            downloads.append(key)
            dest_path.write_bytes(payloads[key])

    rows = [
        {
            "r2_key": good_key,
            "sha256": good_sha,
            "stored_bytes": len(good_csv),
            "route": "tabular",
            "source_group": "nc_mix",
            "header_sig": "abc123",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "license_class": "open_academic_civic",
        },
        {
            "r2_key": bad_key,
            "sha256": bad_sha,
            "stored_bytes": len(bad_pii_csv),
            "route": "tabular",
            "source_group": "nc_mix",
            "header_sig": "abc123",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "license_class": "open_academic_civic",
        },
    ]
    stage_dir = tmp_path / "stage_tab"
    stage_dir.mkdir(parents=True)
    rep1 = run_tabular_cluster_family(
        rows,
        family="tabular",
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=10 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=False,
    )
    assert rep1["processed_files"] == 1
    assert rep1["skipped_files"] == 1
    idx_pq = stage_dir / "silver" / "v1" / "tabular" / "_tabular_cluster_index.parquet"
    idx1 = pd.read_parquet(idx_pq)
    assert int(idx1["source_file_count"].iloc[0]) == 1
    assert json.loads(idx1["source_r2_keys_json"].iloc[0]) == [good_key]

    # Run 2: --only-stale skips downloads AND keeps runtime-excluded PII key out of cluster index!
    downloads.clear()
    rep2 = run_tabular_cluster_family(
        rows,
        family="tabular",
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=stage_dir,
        max_bytes=10 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        only_stale=True,
    )
    assert rep2["processed_files"] == 1
    assert downloads == []
    idx2 = pd.read_parquet(idx_pq)
    assert int(idx2["source_file_count"].iloc[0]) == 1
    assert json.loads(idx2["source_r2_keys_json"].iloc[0]) == [good_key]

    # Forbidden-token edge cases (~/ and trailing /tmp without slash) collapse cleanly.
    es: dict[str, str] = {}
    er: dict[str, str] = {}
    _record_excluded_input(es, er, {"r2_key": "k1", "sha256": "a" * 64}, "parse_err:~/secret")
    _record_excluded_input(es, er, {"r2_key": "k2", "sha256": "b" * 64}, "parse_err:/tmp")
    assert er["k1"] == "parse_err"
    assert er["k2"] == "parse_err"
