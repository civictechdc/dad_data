"""Reusable format-family adapters mapping raw archives into canonical Silver tables."""

from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
    aggregate_cvr_zip_bytes,
    aggregate_dominion_4row_csv,
    aggregate_dominion_json_cvr,
    aggregate_ess_flat_csv,
    aggregate_ess_xlsx_cvr,
    aggregate_macomb_jsonl_cvr,
    aggregate_nist_or_hart_xml,
    assert_cvr_source_allowed,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
    parse_az_cdn_json,
    parse_clarity_detail_xml,
    parse_enhancedvoting_json,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
    parse_geojson_features,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
    PdfExtractionResult,
    extract_pdf_document,
    infer_pdf_doc_category,
    parse_layout_table_rows,
    pdf_results_to_frames,
)

__all__ = [
    "CVR_CANONICAL_ARROW_SCHEMA",
    "CVR_CANONICAL_COLUMNS",
    "ELECTION_RESULTS_ARROW_SCHEMA",
    "ELECTION_RESULTS_COLUMNS",
    "GEOJSON_FEATURES_ARROW_SCHEMA",
    "GEOJSON_FEATURES_COLUMNS",
    "PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA",
    "PDF_DOCUMENT_SUMMARY_COLUMNS",
    "PDF_TABLE_ROWS_ARROW_SCHEMA",
    "PDF_TABLE_ROWS_COLUMNS",
    "PdfExtractionResult",
    "aggregate_cvr_zip_bytes",
    "aggregate_dominion_4row_csv",
    "aggregate_dominion_json_cvr",
    "aggregate_ess_flat_csv",
    "aggregate_ess_xlsx_cvr",
    "aggregate_macomb_jsonl_cvr",
    "aggregate_nist_or_hart_xml",
    "assert_cvr_source_allowed",
    "extract_pdf_document",
    "infer_pdf_doc_category",
    "parse_az_cdn_json",
    "parse_clarity_detail_xml",
    "parse_enhancedvoting_json",
    "parse_geojson_features",
    "parse_layout_table_rows",
    "pdf_results_to_frames",
    "reconcile_vote_type_totals",
]
