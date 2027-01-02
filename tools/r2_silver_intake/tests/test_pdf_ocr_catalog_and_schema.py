"""Regression & negative-control tests for PDF OCR catalog gate and 22-col summary schema."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import ddk.arrow_mapping as arrow_mapping
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_pdf_ocr_fail_closed import _make_fake_fast_ocr, _write_minimal_text_pdf

from r2_silver_intake.cli._archive_pdf_ocr_checkpoint import finalize_archive_silver_pair
from r2_silver_intake.cli._pdf_ocr_checkpoint import (
    OcrBatchCheckpointWriter,
    align_table_to_schema,
)
from r2_silver_intake.cli._pdf_ocr_selection import (
    PII_DENIALS,
    SCHEMA_CATALOG_R2_KEY,
    load_source_catalog,
    select_ocr_candidates,
)
from r2_silver_intake.cli.normalize_r2_pdf_ocr import (
    load_pdf_summary_frames,
    main,
    run_pdf_ocr_batch,
)
from r2_silver_intake.intake.adapters.pdf_ocr import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PdfOcrJob,
    ocr_pdf_batch_fast_ocr,
    ocr_results_to_frames,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    build_pdf_summary_frame,
    extract_pdf_document,
    pdf_results_to_frames,
)
from r2_silver_intake.intake.path_safety import UnsafePathError
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE
from r2_silver_intake.intake.silver_odcs_gate import (
    CONTRACTS_DIR,
    run_silver_odcs_quality_gate,
)
from r2_silver_intake.intake.writers import write_silver_parquet

_INTEGRITY_COLUMNS = (
    "complete",
    "truncated",
    "pages_total",
    "pages_processed",
    "incomplete_pages",
    "timed_out_pages",
    "unreadable_pages",
    "page_failure_status",
)

_CLEAN_KEY = "raw/tier-bc-harvests/tier4_serp_co/co_2024_audit.pdf"


def _catalog_row(
    r2_key: str,
    *,
    license_class: str = "public_domain_state",
    route: str = "pdf_needs_ocr",
    quarantine_reason: str = "",
    pii_columns_json: str = "[]",
) -> dict[str, str]:
    """Build a row using real ``SCHEMA_CATALOG_COLUMNS`` security/routing fields."""
    return {
        "r2_key": r2_key,
        "license_class": license_class,
        "route": route,
        "quarantine_reason": quarantine_reason,
        "pii_columns_json": pii_columns_json,
    }


_CATALOG_DENIED_CASES: tuple[tuple[dict[str, str], str], ...] = (
    (
        _catalog_row(
            "raw/pa/2024_P_Mail_Ballot_Administrative_Error_Impacted_Voters.pdf",
            license_class=PRIVATE_RESTRICTED_LICENSE,
            route="quarantine_pii_restricted",
            quarantine_reason="restricted_license",
        ),
        "restricted_license",
    ),
    (
        _catalog_row(
            "raw/pa/2025_P_Mail_Ballot_Administrative_Error_Impacted_Voters.pdf",
            license_class=PRIVATE_RESTRICTED_LICENSE,
            route="quarantine_pii_restricted",
            quarantine_reason="restricted_license",
        ),
        "restricted_license",
    ),
    (
        _catalog_row(
            "raw/fetched-tier-bc/tier8_w3_de/de_statewide_abs_permanent.pdf",
            license_class=PRIVATE_RESTRICTED_LICENSE,
            route="quarantine_pii_restricted",
        ),
        "restricted_license",
    ),
    (
        _catalog_row(
            "raw/fetched-tier-bc/tier4_serp_mi/mi_2024_admin_report.pdf",
            route="quarantine_pii_restricted",
            quarantine_reason="ocr_required",
        ),
        "ring1_enclave_permanent",
    ),
    (
        _catalog_row(
            "raw/fetched-tier-bc/tier4_serp_ga/ga_2024_cure_notice_roster.pdf",
            license_class=PRIVATE_RESTRICTED_LICENSE,
        ),
        "restricted_license",
    ),
    (
        _catalog_row(
            "raw/fetched-tier-bc/tier4_serp_az/az_2024_admin_summary.pdf",
            route="quarantine_pii_restricted",
            pii_columns_json='["ssn"]',
        ),
        "ring1_enclave_permanent",
    ),
    (
        _catalog_row(
            "raw/fetched-tier-bc/tier4_serp_wi/wi_2024_report_hold.pdf",
            quarantine_reason="ocr_required; manual_review",
        ),
        "quarantine_unreviewed",
    ),
    (
        _catalog_row(
            "raw/fetched-tier-bc/tier4_serp_ma/cvr/ma_pelham_cvr.pdf",
            quarantine_reason="needs_manual_review",
        ),
        "quarantine_unreviewed",
    ),
)


def _summary_row(key: str, *, sha: str = "a" * 64) -> dict[str, Any]:
    return {
        "source_r2_key": key,
        "source_sha256": sha,
        "source_group": "tier4_serp_co",
        "source_trust": "official_or_primary",
        "doc_category": "official_election_pdf",
        "page_count": 1,
        "extracted_pages": 1,
        "mean_chars_per_page": 0.0,
        "needs_ocr": True,
        "pii_flagged": False,
        "detected_years_json": "[]",
        "table_rows_extracted": 0,
        "title_preview": "",
        "extractor_tool": "poppler-pdftotext-layout",
        "complete": True,
        "truncated": False,
        "pages_total": 1,
        "pages_processed": 1,
        "incomplete_pages": [],
        "timed_out_pages": [],
        "unreadable_pages": [],
        "page_failure_status": "none",
    }


class _CatalogR2:
    def __init__(self, catalog_bytes: bytes | None = None) -> None:
        self.catalog_bytes = catalog_bytes
        self.downloaded: list[str] = []

    def download_to_file(self, key: str, dest_path: Path) -> None:
        self.downloaded.append(key)
        if key != SCHEMA_CATALOG_R2_KEY or self.catalog_bytes is None:
            raise FileNotFoundError(f"missing object: {key}")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.catalog_bytes)


def test_select_ocr_candidates_fails_closed_on_none_and_empty_catalog() -> None:
    df = pd.DataFrame([_summary_row(_CLEAN_KEY)], columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
    with pytest.raises(ValueError, match="source_catalog is required"):
        select_ocr_candidates(df)
    with pytest.raises(ValueError, match="non-empty"):
        select_ocr_candidates(df, source_catalog={})
    cands, skipped = select_ocr_candidates(df, source_catalog={}, allow_empty_catalog=True)
    assert [c["source_r2_key"] for c in cands] == [_CLEAN_KEY]
    assert skipped == []


def test_load_source_catalog_checks_symlinks_columns_empty_and_r2_fallback(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="schema_catalog not found"):
        load_source_catalog(tmp_path / "missing.parquet")

    # Wrong Parquet missing required SCHEMA_CATALOG_COLUMNS fails closed.
    bad_schema_pq = tmp_path / "wrong_schema.parquet"
    pd.DataFrame([{"r2_key": _CLEAN_KEY, "allow_public_silver": True}]).to_parquet(
        bad_schema_pq, index=False
    )
    with pytest.raises(ValueError, match="missing required schema_catalog columns"):
        load_source_catalog(bad_schema_pq)

    # Symlink to valid catalog is refused via is_safe_file().
    valid_pq = tmp_path / "valid_schema.parquet"
    pd.DataFrame([_catalog_row(_CLEAN_KEY, quarantine_reason="ocr_required")]).to_parquet(
        valid_pq, index=False
    )
    symlink_pq = tmp_path / "link_schema.parquet"
    symlink_pq.symlink_to(valid_pq)
    with pytest.raises(UnsafePathError, match="symlink"):
        load_source_catalog(symlink_pq)

    empty_pq = tmp_path / "empty_schema.parquet"
    pd.DataFrame(columns=["r2_key", "license_class", "route", "quarantine_reason"]).to_parquet(
        empty_pq, index=False
    )
    with pytest.raises(ValueError, match="is empty"):
        load_source_catalog(empty_pq)

    with pytest.raises(ValueError, match="--schema-catalog"):
        load_source_catalog(None, client=None)

    empty_r2 = _CatalogR2(empty_pq.read_bytes())
    with pytest.raises(ValueError, match="is empty"):
        load_source_catalog(None, client=empty_r2)
    assert empty_r2.downloaded == [SCHEMA_CATALOG_R2_KEY]

    valid_r2 = _CatalogR2(valid_pq.read_bytes())
    loaded = load_source_catalog(None, client=valid_r2)
    assert _CLEAN_KEY in loaded
    assert valid_r2.downloaded == [SCHEMA_CATALOG_R2_KEY]


def test_real_catalog_allows_ocr_required_and_denies_all_eight_blocked_pdfs(tmp_path: Path) -> None:
    catalog_rows = [
        *[entry for entry, _ in _CATALOG_DENIED_CASES],
        # Real scanned public PDF queued with quarantine_reason="ocr_required" MUST be allowed.
        _catalog_row(_CLEAN_KEY, route="pdf_needs_ocr", quarantine_reason="ocr_required"),
    ]
    schema_pq = tmp_path / "schema_catalog.parquet"
    pd.DataFrame(catalog_rows).to_parquet(schema_pq, index=False)
    source_catalog = load_source_catalog(schema_pq)

    summary_rows = [
        _summary_row(entry["r2_key"], sha=f"{i:x}" * 64)
        for i, (entry, _) in enumerate(_CATALOG_DENIED_CASES, start=1)
    ]
    summary_rows.append(_summary_row(_CLEAN_KEY, sha="0" * 64))
    summary_df = pd.DataFrame(summary_rows, columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))

    cands, skipped = select_ocr_candidates(summary_df, source_catalog=source_catalog)
    assert [c["source_r2_key"] for c in cands] == [_CLEAN_KEY]
    skipped_map = {item["r2_key"]: item["reason"] for item in skipped}
    assert set(skipped_map) == {entry["r2_key"] for entry, _ in _CATALOG_DENIED_CASES}
    for entry, expected_reason in _CATALOG_DENIED_CASES:
        assert skipped_map[entry["r2_key"]] == expected_reason, entry["r2_key"]
    assert "ring1_enclave_permanent" in PII_DENIALS

    # run_pdf_ocr_batch fails closed on missing or empty catalog without opt-in.
    with pytest.raises(ValueError, match="--schema-catalog"):
        run_pdf_ocr_batch(summary_df, client=None, stage_dir=tmp_path / "no_cat", min_free_gib=0.01)
    with pytest.raises(ValueError, match="non-empty"):
        run_pdf_ocr_batch(
            summary_df,
            client=None,
            stage_dir=tmp_path / "empty_cat",
            source_catalog={},
            min_free_gib=0.01,
        )

    # CLI main() rejects missing or empty --schema-catalog fail-closed.
    sum_pq = tmp_path / "pdf_summary.parquet"
    summary_df.to_parquet(sum_pq, index=False)
    empty_pq = tmp_path / "empty_schema.parquet"
    pd.DataFrame(columns=["r2_key", "license_class", "route", "quarantine_reason"]).to_parquet(
        empty_pq, index=False
    )
    with pytest.raises(FileNotFoundError, match="schema_catalog not found"):
        main(
            [
                "--pdf-summary-parquet",
                str(sum_pq),
                "--stage-dir",
                str(tmp_path / "cli_missing"),
                "--schema-catalog",
                str(tmp_path / "missing_schema.parquet"),
                "--min-free-gib",
                "0.01",
            ]
        )
    with pytest.raises(ValueError, match="is empty"):
        main(
            [
                "--pdf-summary-parquet",
                str(sum_pq),
                "--stage-dir",
                str(tmp_path / "cli_empty"),
                "--schema-catalog",
                str(empty_pq),
                "--min-free-gib",
                "0.01",
            ]
        )

    # CLI main() with --schema-catalog allows ocr_required clean PDF and blocks all 8 denied PDFs.
    corpora_root = tmp_path / "corpora"
    local_clean = corpora_root / "eavs_big_harvests" / "tier4_serp_co" / "co_2024_audit.pdf"
    local_clean.parent.mkdir(parents=True, exist_ok=True)
    _write_minimal_text_pdf([["2024 Official Audit Report"]], local_clean)
    shim = _make_fake_fast_ocr(
        tmp_path / "fake_ocr_ok.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
out_path.write_text(
    json.dumps({
        "results": [
            {
                "input": inp,
                "page_index": 0,
                "complete": True,
                "finish_reason": "stop",
                "text": (
                    "2024 Official Audit\\n" + ("Text " * 25)
                    + "\\n| County | Votes |\\n| --- | ---: |\\n| Adams | 100 |"
                ),
            }
            for inp in inputs
        ]
    }),
    encoding="utf-8",
)
sys.exit(0)
""",
    )
    out_cat = tmp_path / "cli_cat.json"
    rc = main(
        [
            "--pdf-summary-parquet",
            str(sum_pq),
            "--stage-dir",
            str(tmp_path / "cli_ok"),
            "--out-catalog",
            str(out_cat),
            "--schema-catalog",
            str(schema_pq),
            "--corpora-root",
            str(corpora_root),
            "--engine",
            "fast-ocr",
            "--fast-ocr-bin",
            str(shim),
            "--min-free-gib",
            "0.01",
        ]
    )
    assert rc == 0
    cat_doc = json.loads(out_cat.read_text(encoding="utf-8"))
    assert cat_doc["summary"]["processed_files"] == 1
    assert {item["r2_key"] for item in cat_doc["pre_skipped"]} == {
        entry["r2_key"] for entry, _ in _CATALOG_DENIED_CASES
    }
    assert (
        "raw/fetched-tier-bc/tier4_serp_mi/mi_2024_admin_report.pdf" in cat_doc["pii_blocked_keys"]
    )
    assert (
        "raw/fetched-tier-bc/tier4_serp_az/az_2024_admin_summary.pdf" in cat_doc["pii_blocked_keys"]
    )


def test_pdf_summary_22_columns_odcs_parity_and_pandas_round_trip(tmp_path: Path) -> None:
    assert len(PDF_DOCUMENT_SUMMARY_COLUMNS) == 22
    assert list(PDF_DOCUMENT_SUMMARY_COLUMNS) == PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA.names
    assert all(col in PDF_DOCUMENT_SUMMARY_COLUMNS for col in _INTEGRITY_COLUMNS)

    contract = json.loads((CONTRACTS_DIR / "silver_pdf_reports.odcs.json").read_text("utf-8"))
    ds_summary = next(s for s in contract["schema"] if s["id"] == "silver_pdf_document_summary")
    assert [p["name"] for p in ds_summary["properties"]] == list(PDF_DOCUMENT_SUMMARY_COLUMNS)
    mapped = arrow_mapping.map_declaration(ds_summary, profile=arrow_mapping.EXACT_PROFILE)
    assert [item for item in mapped.coverage if item.get("status") == "unsupported"] == []

    # 1. pdf_results_to_frames preserves all 8 integrity fields on a truncated born-digital PDF.
    two_page_pdf = _write_minimal_text_pdf(
        [
            [
                "2024 Official Audit Page 1 " + ("Data " * 25),
                "Adams County                1,250     1,248",
            ],
            ["2024 Official Audit Page 2 " + ("More " * 25)],
        ],
        tmp_path / "two_page.pdf",
    )
    res = extract_pdf_document(two_page_pdf, source_r2_key=_CLEAN_KEY, max_pages=1)
    df_sum, df_rows = pdf_results_to_frames([res])
    assert tuple(df_sum.iloc[0][c] for c in _INTEGRITY_COLUMNS) == (
        False,
        True,
        2,
        1,
        [],
        [],
        [],
        "truncated",
    )

    # 2. ocr_results_to_frames preserves incomplete + timed_out lists through Parquet.
    three_page_pdf = _write_minimal_text_pdf([["P1"], ["P2"], ["P3"]], tmp_path / "three_page.pdf")
    shim = _make_fake_fast_ocr(
        tmp_path / "fake_mixed_fail.py",
        """
import json, sys
from pathlib import Path

args = sys.argv[1:]
out_path = Path(args[args.index("--out") + 1])
inputs = [a for a in args[1:] if a.endswith(".pdf")]
out_path.write_text(
    json.dumps({
        "results": [
            {
                "input": inputs[0],
                "page_index": 0,
                "complete": True,
                "finish_reason": "stop",
                "text": "2024 Official Audit " + ("A" * 160),
            },
            {
                "input": inputs[0],
                "page_index": 2,
                "complete": False,
                "finish_reason": "timeout",
                "text": "",
            },
        ]
    }),
    encoding="utf-8",
)
sys.exit(2)
""",
    )
    ocr_map = ocr_pdf_batch_fast_ocr(
        [PdfOcrJob(three_page_pdf, "raw/co/three_page.pdf", "b" * 64)],
        fast_ocr_bin=shim,
        max_pages=10,
    )
    ocr_sum, ocr_tbl = ocr_results_to_frames([ocr_map["raw/co/three_page.pdf"]])
    assert ocr_tbl.empty

    # 3. BLOCKER-1 regression: write_silver_parquet output reads cleanly via pd.read_parquet()
    #    AND load_pdf_summary_frames() with [], [1, 3], and None list cells intact!
    mixed_df = pd.concat(
        [
            df_sum,
            ocr_sum,
            build_pdf_summary_frame(
                [
                    {
                        **_summary_row("raw/co/null_lists.pdf", sha="c" * 64),
                        "incomplete_pages": [1, 3],
                        "timed_out_pages": [],
                        "unreadable_pages": None,
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    silver_root = tmp_path / "silver" / "v1"
    sum_pq, _ = write_silver_parquet(
        mixed_df,
        silver_root / "pdf_reports" / "pdf_document_summary.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/audit.pdf"],
    )
    write_silver_parquet(
        df_rows,
        silver_root / "pdf_reports" / "pdf_layout_tables.parquet",
        expected_columns=PDF_TABLE_ROWS_COLUMNS,
        arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        source_urls=["https://example.gov/audit.pdf"],
    )
    assert pq.read_schema(sum_pq).equals(PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA, check_metadata=False)
    for reader_df in (pd.read_parquet(sum_pq), load_pdf_summary_frames([sum_pq])):
        assert list(reader_df.columns) == list(PDF_DOCUMENT_SUMMARY_COLUMNS)
        by_key = {r["source_r2_key"]: r for r in reader_df.to_dict("records")}
        assert list(by_key[_CLEAN_KEY]["incomplete_pages"]) == []
        assert list(by_key["raw/co/three_page.pdf"]["incomplete_pages"]) == [2]
        assert list(by_key["raw/co/three_page.pdf"]["timed_out_pages"]) == [3]
        assert bool(by_key["raw/co/three_page.pdf"]["truncated"]) is True
        assert list(by_key["raw/co/null_lists.pdf"]["incomplete_pages"]) == [1, 3]
        assert list(by_key["raw/co/null_lists.pdf"]["timed_out_pages"]) == []
        assert by_key["raw/co/null_lists.pdf"]["unreadable_pages"] is None

    gate = run_silver_odcs_quality_gate(
        silver_root, engine="duckdb-python", families=["pdf_reports"]
    )
    assert gate["verdict"] == "PASS", gate["failures"]
    assert gate["unmapped_rule_count"] == 0
    assert gate["ddk_conformance"]["decision"] == "passed"


def test_build_pdf_summary_frame_preserves_numpy_array_page_lists() -> None:
    df = build_pdf_summary_frame(
        [
            {
                **_summary_row("raw/co/np_lists.pdf"),
                "incomplete_pages": np.array([1, 3], dtype=np.int64),
                "timed_out_pages": np.array([], dtype=np.int64),
                "unreadable_pages": np.array(5),  # 0-d scalar array ignored safely
            }
        ]
    )
    row = df.iloc[0].to_dict()
    assert row["incomplete_pages"] == [1, 3]
    assert row["timed_out_pages"] == []
    assert row["unreadable_pages"] is None


def test_resume_merges_legacy_14_col_summary_with_22_col_shard(tmp_path: Path) -> None:
    legacy_cols = list(PDF_DOCUMENT_SUMMARY_COLUMNS[:14])
    legacy_schema = pa.schema([PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA.field(c) for c in legacy_cols])
    legacy_key = "raw/co/legacy_14.pdf"
    new_key = "raw/co/new_22.pdf"

    # Missing core identity column still fails closed.
    with pytest.raises(KeyError, match="source_r2_key"):
        align_table_to_schema(
            pa.table({"source_sha256": ["a" * 64]}), PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA
        )

    # 1. OcrBatchCheckpointWriter resume merges legacy 14-col prev_sum_path + new 22-col shard.
    stage = tmp_path / "legacy_stage"
    out_dir = stage / "silver" / "v1" / "pdf_reports"
    out_dir.mkdir(parents=True)
    legacy_row = {
        k: v for k, v in _summary_row(legacy_key, sha="1" * 64).items() if k in legacy_cols
    }
    legacy_pq = out_dir / "pdf_ocr_summary.parquet"
    pq.write_table(pa.Table.from_pylist([legacy_row], schema=legacy_schema), legacy_pq)

    writer = OcrBatchCheckpointWriter(
        stage_dir=stage,
        ocr_engine="fast-ocr-apple-vision",
        ocr_version="pdf_ocr@v1",
        dpi=180,
        resume=True,
    )
    writer._prev_sum_path = legacy_pq
    writer.record_batch(
        accepted=[
            (
                new_key,
                "2" * 64,
                pd.DataFrame(columns=list(PDF_TABLE_ROWS_COLUMNS)),
                {**_summary_row(new_key, sha="2" * 64), "incomplete_pages": [2]},
            )
        ],
        checkpoint_events=[
            {
                "source_r2_key": new_key,
                "source_sha256": "2" * 64,
                "disposition": "complete",
                "truncated": False,
            }
        ],
    )
    writer.finalize_silver_pair(
        out_dir=out_dir,
        bucket="test",
        max_pages=40,
        pii_blocked_count=0,
        summary_r2_key="silver/v1/pdf_reports/pdf_ocr_summary.parquet",
        tables_r2_key="silver/v1/pdf_reports/pdf_ocr_tables.parquet",
        remap_meta={},
    )
    merged = pq.read_table(legacy_pq)
    assert merged.schema.equals(PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA, check_metadata=False)
    by_k = {r["source_r2_key"]: r for r in merged.to_pylist()}
    assert set(by_k) == {legacy_key, new_key}
    assert by_k[legacy_key]["incomplete_pages"] is None
    assert by_k[new_key]["incomplete_pages"] == [2]

    # 2. Archive finalize_archive_silver_pair also merges legacy 14-col prev_sum_path cleanly.
    arch_dir = tmp_path / "arch_legacy"
    arch_dir.mkdir()
    arch_legacy = arch_dir / "arch_sum.parquet"
    pq.write_table(pa.Table.from_pylist([legacy_row], schema=legacy_schema), arch_legacy)
    finalize_archive_silver_pair(
        out_dir=arch_dir,
        summary_filename="arch_sum.parquet",
        tables_filename="arch_tbl.parquet",
        bucket="test",
        extractor_tool="fast-ocr-apple-vision",
        parser_version="v1",
        dpi=180,
        max_pages=40,
        private_enclave=False,
        pii_blocked_keys=set(),
        prev_sum_path=arch_legacy,
        prev_tbl_path=None,
        prior_sum_shards=[],
        prior_tbl_shards=[],
        new_sum_shards=[],
        new_tbl_shards=[],
        kept_summary_keys={legacy_key},
        shard_dir=arch_dir / ".arch_sum.ocr_batches",
    )
    arch_merged = pq.read_table(arch_legacy)
    assert arch_merged.schema.equals(PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA, check_metadata=False)
    assert arch_merged.to_pylist()[0]["source_r2_key"] == legacy_key
    assert arch_merged.to_pylist()[0]["complete"] is None
