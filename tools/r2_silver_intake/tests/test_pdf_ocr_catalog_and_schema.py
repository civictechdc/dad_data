"""Regression & negative-control tests for PDF OCR catalog gate and 22-col summary schema."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import ddk.arrow_mapping as arrow_mapping
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_pdf_ocr_fail_closed import _make_fake_fast_ocr, _write_minimal_text_pdf

from r2_silver_intake.cli._pdf_ocr_selection import (
    SCHEMA_CATALOG_R2_KEY,
    load_source_catalog,
    select_ocr_candidates,
)
from r2_silver_intake.cli.normalize_r2_pdf_ocr import main, run_pdf_ocr_batch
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
    extract_pdf_document,
    pdf_results_to_frames,
)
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

_CATALOG_DENIED_CASES: tuple[tuple[dict[str, Any], str], ...] = (
    (
        {
            "r2_key": "raw/pa/2024_P_Mail_Ballot_Administrative_Error_Impacted_Voters.pdf",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
        },
        "restricted_license",
    ),
    (
        {
            "r2_key": "raw/pa/2025_P_Mail_Ballot_Administrative_Error_Impacted_Voters.pdf",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
        },
        "restricted_license",
    ),
    (
        {
            "r2_key": "raw/fetched-tier-bc/tier8_w3_de/de_statewide_abs_permanent.pdf",
            "license_tag": PRIVATE_RESTRICTED_LICENSE,
        },
        "restricted_license",
    ),
    (
        {
            "r2_key": "raw/fetched-tier-bc/tier4_serp_mi/mi_2024_admin_report.pdf",
            "disposition": "quarantine_pii_restricted",
        },
        "ring1_enclave_permanent",
    ),
    (
        {
            "r2_key": "raw/fetched-tier-bc/tier4_serp_ga/ga_2024_cure_notice_roster.pdf",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
        },
        "restricted_license",
    ),
    (
        {
            "r2_key": "raw/fetched-tier-bc/tier4_serp_az/az_2024_admin_summary.pdf",
            "disposition": "quarantine_pii_restricted",
        },
        "ring1_enclave_permanent",
    ),
    (
        {
            "r2_key": "raw/fetched-tier-bc/tier4_serp_wi/wi_2024_report_hold.pdf",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
        },
        "restricted_license",
    ),
    (
        {
            "r2_key": "raw/fetched-tier-bc/tier4_serp_ma/cvr/ma_pelham_cvr.pdf",
            "allow_public_silver": False,
        },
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


def test_select_ocr_candidates_fails_closed_when_source_catalog_is_none() -> None:
    df = pd.DataFrame([_summary_row(_CLEAN_KEY)], columns=list(PDF_DOCUMENT_SUMMARY_COLUMNS))
    with pytest.raises(ValueError, match="source_catalog is required"):
        select_ocr_candidates(df)


def test_load_source_catalog_fails_closed_on_missing_empty_and_no_client(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="schema_catalog not found"):
        load_source_catalog(tmp_path / "missing.parquet")

    empty_pq = tmp_path / "empty_schema.parquet"
    pd.DataFrame(columns=["r2_key", "license_class"]).to_parquet(empty_pq, index=False)
    with pytest.raises(ValueError, match="schema_catalog is empty"):
        load_source_catalog(empty_pq)

    with pytest.raises(ValueError, match="--schema-catalog"):
        load_source_catalog(None, client=None)

    empty_r2 = _CatalogR2(empty_pq.read_bytes())
    with pytest.raises(ValueError, match="is empty"):
        load_source_catalog(None, client=empty_r2)
    assert empty_r2.downloaded == [SCHEMA_CATALOG_R2_KEY]

    valid_pq = tmp_path / "valid_schema.parquet"
    pd.DataFrame([{"r2_key": _CLEAN_KEY, "allow_public_silver": True}]).to_parquet(
        valid_pq, index=False
    )
    valid_r2 = _CatalogR2(valid_pq.read_bytes())
    loaded = load_source_catalog(None, client=valid_r2)
    assert _CLEAN_KEY in loaded
    assert valid_r2.downloaded == [SCHEMA_CATALOG_R2_KEY]


def test_all_eight_catalog_denied_pdfs_blocked_and_cli_fails_closed(tmp_path: Path) -> None:
    catalog_rows = [
        *[entry for entry, _ in _CATALOG_DENIED_CASES],
        {"r2_key": _CLEAN_KEY, "license_class": "public_domain_state", "allow_public_silver": True},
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

    # run_pdf_ocr_batch fails closed without source_catalog/schema_catalog_path/client.
    with pytest.raises(ValueError, match="--schema-catalog"):
        run_pdf_ocr_batch(summary_df, client=None, stage_dir=tmp_path / "no_cat", min_free_gib=0.01)

    # CLI main() rejects missing or empty --schema-catalog fail-closed.
    sum_pq = tmp_path / "pdf_summary.parquet"
    summary_df.to_parquet(sum_pq, index=False)
    empty_pq = tmp_path / "empty_schema.parquet"
    pd.DataFrame(columns=["r2_key", "allow_public_silver"]).to_parquet(empty_pq, index=False)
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
    with pytest.raises(ValueError, match="schema_catalog is empty"):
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

    # CLI main() with --schema-catalog denies all 8 catalog-denied PDFs and processes only clean.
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


def test_pdf_summary_22_columns_odcs_parity_and_parquet_round_trip(tmp_path: Path) -> None:
    assert len(PDF_DOCUMENT_SUMMARY_COLUMNS) == 22
    assert list(PDF_DOCUMENT_SUMMARY_COLUMNS) == PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA.names
    assert all(col in PDF_DOCUMENT_SUMMARY_COLUMNS for col in _INTEGRITY_COLUMNS)

    contract = json.loads((CONTRACTS_DIR / "silver_pdf_reports.odcs.json").read_text("utf-8"))
    ds_summary = next(s for s in contract["schema"] if s["id"] == "silver_pdf_document_summary")
    assert [p["name"] for p in ds_summary["properties"]] == list(PDF_DOCUMENT_SUMMARY_COLUMNS)

    mapped = arrow_mapping.map_declaration(ds_summary, profile=arrow_mapping.EXACT_PROFILE)
    unsupported = [item for item in mapped.coverage if item.get("status") == "unsupported"]
    assert unsupported == [], unsupported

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
    assert list(df_sum.columns) == list(PDF_DOCUMENT_SUMMARY_COLUMNS)
    row = df_sum.iloc[0].to_dict()
    assert (
        row["complete"],
        row["truncated"],
        row["pages_total"],
        row["pages_processed"],
        row["incomplete_pages"],
        row["timed_out_pages"],
        row["unreadable_pages"],
        row["page_failure_status"],
    ) == (False, True, 2, 1, [], [], [], "truncated")

    # 2. ocr_results_to_frames preserves incomplete + timed_out page lists through Parquet.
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
    assert list(ocr_sum.columns) == list(PDF_DOCUMENT_SUMMARY_COLUMNS)
    orow = ocr_sum.iloc[0].to_dict()
    assert (
        orow["complete"],
        orow["truncated"],
        orow["pages_total"],
        orow["pages_processed"],
        orow["incomplete_pages"],
        orow["timed_out_pages"],
        orow["unreadable_pages"],
        orow["page_failure_status"],
    ) == (False, True, 3, 2, [2], [3], [], "incomplete_and_timed_out")

    # 3. Direct PyArrow Parquet round-trip + write_silver_parquet + ODCS quality gate PASS.
    rt_path = tmp_path / "ocr_round_trip.parquet"
    pq.write_table(
        pa.Table.from_pandas(
            ocr_sum, schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA, preserve_index=False, safe=False
        ),
        rt_path,
    )
    rt_tbl = pq.read_table(rt_path)
    assert rt_tbl.schema.equals(PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA, check_metadata=False)
    rt_row = rt_tbl.to_pylist()[0]
    assert (
        rt_row["complete"],
        rt_row["truncated"],
        rt_row["pages_total"],
        rt_row["pages_processed"],
        rt_row["incomplete_pages"],
        rt_row["timed_out_pages"],
        rt_row["unreadable_pages"],
        rt_row["page_failure_status"],
    ) == (False, True, 3, 2, [2], [3], [], "incomplete_and_timed_out")

    silver_root = tmp_path / "silver" / "v1"
    write_silver_parquet(
        df_sum,
        silver_root / "pdf_reports" / "pdf_document_summary.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/audit.pdf"],
    )
    write_silver_parquet(
        ocr_sum,
        silver_root / "pdf_reports" / "pdf_ocr_summary.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/ocr.pdf"],
    )
    write_silver_parquet(
        df_rows,
        silver_root / "pdf_reports" / "pdf_layout_tables.parquet",
        expected_columns=PDF_TABLE_ROWS_COLUMNS,
        arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        source_urls=["https://example.gov/audit.pdf"],
    )
    assert ocr_tbl.empty
    gate = run_silver_odcs_quality_gate(
        silver_root,
        engine="duckdb-python",
        families=["pdf_reports"],
    )
    assert gate["verdict"] == "PASS", gate["failures"]
    assert gate["unmapped_rule_count"] == 0
    assert gate["ddk_conformance"]["decision"] == "passed"
