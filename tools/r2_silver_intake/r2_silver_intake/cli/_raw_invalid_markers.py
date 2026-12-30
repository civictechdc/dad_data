"""Reason-marker constants for ``build_raw_invalid_inventory`` classification.

Pure-stdlib sibling extracted from ``build_raw_invalid_inventory.py`` to honor the
god-file no-growth ratchet while keeping PDF truncation, byte-cap, and multipart
markers co-located in one owner.
"""

from __future__ import annotations

from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE

ENCRYPTED_MARKERS: tuple[str, ...] = (
    "password required",
    "is encrypted",
    "encrypted_archive",
    "password_protected",
)

HTML_ERROR_MARKERS: tuple[str, ...] = (
    "non_tabular_prose_or_html",
    "html_error_page",
    "html_portal_page",
)

EMPTY_PAYLOAD_MARKERS: tuple[str, ...] = (
    "empty_csv",
    "empty_geojson",
    "empty_parsed_enr",
    "empty_cvr",
    "empty_table",
    "empty_tar_cvr",
    "empty_rcv",
    "empty_gis",
    "empty_json_zip",
    "empty_payload",
    "empty_pdf",
    "is empty (0 bytes)",
    "zero_byte",
)

CORRUPT_MARKERS: tuple[str, ...] = (
    "pdftotext",
    "pdfinfo",
    "pdftoppm_err",
    "syntax error",
    "invalid xref",
    "couldn't find trailer",
    "may not be a pdf",
    "missing 'endstream'",
    "missing %%eof",
    "truncated_pdf_missing_eof",
    "invalid_pdf_header",
    "%pdf-",
    "pdf_err",
    "badzipfile",
    "pk00",
    "binary_container_not_text",
    "unreadable_json",
    "jsondecodeerror",
    "empty_or_corrupt",
    "corrupt",
    "eoferror",
    "badgzipfile",
    "lzmaerror",
    "truncated",
    "binary_null_bytes_in_text",
    "not a zip file",
    "parse_err",
)

DEFERRED_MARKERS: tuple[str, ...] = (
    "control_metadata_json",
    "sidecar_metadata",
    "control_or_cache_prefix",
    "already_rescued_in_public_silver",
    "rind_",
    "excluded_rind",
    "excluded_synthetic_ppmf",
    PRIVATE_RESTRICTED_LICENSE,
    "pii_col_gate",
    "pii_columns_in_gis_layer",
    "pii_entity_grain_gate",
    "pii_review_required",
    "pdf_pii_marker_blocked",
    "pdf_ocr_pii_marker_blocked",
    "pdf_pii_or_empty",
    "still_quarantined_pii",
    "blocked_path",
    "ocr_required",
    "exceeds_max_file_mib",
    "max_pdf_bytes",
    "pdf_exceeds_max_bytes",
    "pdf_exceeds_max_pages",
    "zip_exceeds_max_bytes",
    "multipart_pdf_unsupported",
    "other_unparsed_zip",
    "skipped_members",
    "tar_pdf_deferred",
)

__all__ = [
    "CORRUPT_MARKERS",
    "DEFERRED_MARKERS",
    "EMPTY_PAYLOAD_MARKERS",
    "ENCRYPTED_MARKERS",
    "HTML_ERROR_MARKERS",
]
