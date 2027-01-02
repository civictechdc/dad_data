"""Canonical schema-catalog contract, PII column classifier, and DRY adapter registry."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import re
from typing import Literal, get_args

import pyarrow as pa

from r2_silver_intake.common import (
    _GLOBAL_PII_BLOCK_RE,
    _VOTER_AGG_PII_BLOCK_RE,
    EntityGrain,
    _normalize_pii_column_name,
)

AdapterRoute = Literal[
    "skip_already_parquet",
    "skip_ballot_image_parts",
    "skip_control_plane",
    "quarantine_mislabel",
    "quarantine_pii_restricted",
    "tabular",
    "excel",
    "json_enr",
    "json_tabular",
    "clarity_xml",
    "cvr_canonical",
    "geojson",
    "tar_bundle",
    "sqlite",
    "pdf_report",
    "pdf_needs_ocr",
    "unmapped",
]
_VALID_ADAPTER_ROUTES: frozenset[str] = frozenset(get_args(AdapterRoute))

# Centralized column contract (fails fast on typos / schema drift; never silent NULLs).
SCHEMA_CATALOG_COLUMNS: tuple[str, ...] = (
    "r2_key",
    "sha256",
    "source_group",
    "source_slug",
    "license_class",
    "stored_bytes",
    "raw_bytes",
    "declared_ext",
    "detected_format",
    "encoding",
    "delimiter",
    "has_bom",
    "header_row_index",
    "header_row_span",
    "col_count",
    "header_sig",
    "columns_json",
    "vendor_hint",
    "quarantine_reason",
    "pii_columns_json",
    "route",
    "source_trust",
    "sample_preview",
)

SCHEMA_CATALOG_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("r2_key", pa.string()),
        ("sha256", pa.string()),
        ("source_group", pa.string()),
        ("source_slug", pa.string()),
        ("license_class", pa.string()),
        ("stored_bytes", pa.int64()),
        ("raw_bytes", pa.int64()),
        ("declared_ext", pa.string()),
        ("detected_format", pa.string()),
        ("encoding", pa.string()),
        ("delimiter", pa.string()),
        ("has_bom", pa.bool_()),
        ("header_row_index", pa.int64()),
        ("header_row_span", pa.int64()),
        ("col_count", pa.int64()),
        ("header_sig", pa.string()),
        ("columns_json", pa.string()),
        ("vendor_hint", pa.string()),
        ("quarantine_reason", pa.string()),
        ("pii_columns_json", pa.string()),
        ("route", pa.string()),
        ("source_trust", pa.string()),
        ("sample_preview", pa.string()),
    ]
)


SCHEMA_CATALOG_OPTIONAL_VALIDITY_COLUMNS: tuple[str, ...] = (
    "data_validity_status",
    "invalid_data_reason",
)

SCHEMA_CATALOG_EXTENDED_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        *SCHEMA_CATALOG_ARROW_SCHEMA,
        ("data_validity_status", pa.string()),
        ("invalid_data_reason", pa.string()),
    ]
)


def normalize_col_name(raw: str) -> str:
    """Normalize a column header using the shared companions snake_case normalizer."""
    return _normalize_pii_column_name(raw)


def canonical_header_sig(columns: Sequence[str]) -> str:
    """Compute a deterministic 16-hex SHA-256 signature for a normalized column set.

    Sorting after normalization groups files whose columns were reordered or cased
    differently under one adapter spec while remaining stable across runs.
    """
    normed = sorted({normalize_col_name(c) for c in columns if normalize_col_name(c)})
    if not normed:
        return ""
    payload = "\x1f".join(normed).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


_CANDIDATE_PUBLIC_ALLOW_RE = re.compile(
    r"(^|_)(candidate|ballot|office|contest|incumbent|write_?in)(_|$)",
    re.IGNORECASE,
)
_STEM_CELL_BENIGN_RE = re.compile(r"(^|_)stem_cell($|_)", re.IGNORECASE)
_CLEARBALLOT_SIDECAR_RE = re.compile(
    r"(?:^|\.)(?:parties|precincts|choices|contests)(?:_[^/.]+)?\.csv(?:\.(?:gz|bz2))?$",
    re.IGNORECASE,
)


_PART_ARCHIVE_RE = re.compile(r"\.part(?:\d+(?:\.|$)|s\.json$)", re.IGNORECASE)


def _is_cvr_excluded_sidecar(r2_key_low: str) -> bool:
    """Return True for ClearBallot lookup sidecars, manifests, guides, and summary tables."""
    base = r2_key_low.rsplit("/", 1)[-1]
    if _CLEARBALLOT_SIDECAR_RE.search(base):
        return True
    if "faulkner" in r2_key_low and "manifest" in r2_key_low:
        return True
    return any(
        skip_tok in base
        for skip_tok in (
            "manifest",
            "guide",
            "readme",
            "codebook",
            "summary",
            "sovc",
            "statement_of_votes",
        )
    )


_NAME_TOKEN_RE = re.compile(
    r"(^|_)(first_?name|last_?name|middle_?name|full_?name)($|_)",
    re.IGNORECASE,
)
_CANDIDATE_REMAINDER_PII_RE = re.compile(
    r"(^|_)(addr(?:ess)?|street|mail(?:ing)?|signature|res(?:idential)?|home)($|_)",
    re.IGNORECASE,
)


def detect_pii_columns(
    columns: Sequence[str],
    *,
    entity_grain: EntityGrain = "voter_aggregate",
) -> list[str]:
    """Identify potential voter/individual PII columns using shared companions regexes.

    Allows clearly public ballot/candidate columns (e.g., ``Candidate Last Name``,
    ``Full Name On Ballot``) and ballot-measure ``stem cell`` text while still failing
    closed on voter identifiers.
    """
    hits: list[str] = []
    for raw in columns:
        norm = normalize_col_name(raw)
        if not norm:
            continue
        if _STEM_CELL_BENIGN_RE.search(norm):
            stripped = re.sub(r"_+", "_", _STEM_CELL_BENIGN_RE.sub("_", norm)).strip("_")
            if not (
                _GLOBAL_PII_BLOCK_RE.search(stripped)
                or (entity_grain == "voter_aggregate" and _VOTER_AGG_PII_BLOCK_RE.search(stripped))
            ):
                continue
        if _GLOBAL_PII_BLOCK_RE.search(norm):
            hits.append(str(raw))
        elif entity_grain == "voter_aggregate" and _VOTER_AGG_PII_BLOCK_RE.search(norm):
            if (
                _CANDIDATE_PUBLIC_ALLOW_RE.search(norm)
                and "voter" not in norm
                and _NAME_TOKEN_RE.search(norm)
            ):
                rem = re.sub(r"_+", "_", _NAME_TOKEN_RE.sub("_", norm)).strip("_")
                if not (
                    rem
                    and (
                        _GLOBAL_PII_BLOCK_RE.search(rem)
                        or _VOTER_AGG_PII_BLOCK_RE.search(rem)
                        or _CANDIDATE_REMAINDER_PII_RE.search(rem)
                    )
                ):
                    continue
            hits.append(str(raw))
    return hits


@dataclass(frozen=True)
class AdapterSpec:
    """Declarative router rule binding a detected payload shape to one reusable adapter."""

    route: AdapterRoute
    priority: int
    description: str
    match_fn: Callable[[dict[str, object]], bool]


def _str_field(rec: dict[str, object], key: str) -> str:
    val = rec.get(key)
    return str(val).lower() if val is not None else ""


def default_adapter_specs(*, enforce_license_gate: bool = True) -> tuple[AdapterSpec, ...]:
    """Return ordered DRY routing rules (highest-specificity quarantines/skips first)."""
    from r2_silver_intake.intake.pii_policy import check_catalog_record_pii_gate

    specs = (
        AdapterSpec(
            route="skip_control_plane",
            priority=10,
            description="Manifests, README, receipts, ODCS contracts, and control-plane files.",
            match_fn=lambda r: (
                _str_field(r, "r2_key").startswith(("manifests/", "silver/"))
                or _str_field(r, "r2_key") == "readme.md"
                or _str_field(r, "r2_key").endswith((".sha256.json", ".odcs.json", ".odcs.json.gz"))
            ),
        ),
        AdapterSpec(
            route="skip_already_parquet",
            priority=20,
            description="Already-normalized Parquet artifacts and receipts in companions-cache/.",
            match_fn=lambda r: (
                _str_field(r, "r2_key").startswith("companions-cache/")
                or _str_field(r, "detected_format") == "parquet"
            ),
        ),
        AdapterSpec(
            route="quarantine_mislabel",
            priority=30,
            description=(
                "Mirror files flagged MISLABELED_*, DUPLICATE_*, EXACT_INNER_DUPLICATE, NON_CVR_*, "
                "OPAQUE_UUID_ENR, EMPTY_OR_CORRUPT, or ENCRYPTED_ARCHIVE by intake oracle "
                "(EMPTY_OR_CORRUPT and ENCRYPTED_ARCHIVE always fail closed regardless of active "
                "override remaps)."
            ),
            match_fn=lambda r: (
                any(
                    tok in _str_field(r, "quarantine_reason")
                    for tok in (
                        "empty_or_corrupt",
                        "encrypted_archive",
                        "exact_inner_duplicate",
                    )
                )
                or (
                    not bool(r.get("remap_active"))
                    and "override_remap" not in _str_field(r, "quarantine_reason")
                    and any(
                        tok in _str_field(r, "quarantine_reason")
                        for tok in (
                            "mislabeled_",
                            "duplicate_unresolved_dominion_json",
                            "duplicate_mirror_cvr",
                            "exact_inner_duplicate",
                            "non_cvr_",
                            "unmapped_vsap_codebook",
                            "opaque_uuid_enr",
                        )
                    )
                )
            ),
        ),
        AdapterSpec(
            route="quarantine_pii_restricted",
            priority=40,
            description=(
                "Voter/individual-level PII restricted inputs (metadata-only in public Silver)."
            ),
            match_fn=lambda r: (
                not check_catalog_record_pii_gate(r, enforce_license_gate=enforce_license_gate)[0]
            ),
        ),
        AdapterSpec(
            route="skip_ballot_image_parts",
            priority=50,
            description=(
                "Multi-part raw archives (.partNNN / .parts.json / .manifest.json) pointer-only."
            ),
            match_fn=lambda r: (
                bool(_PART_ARCHIVE_RE.search(_str_field(r, "r2_key").rsplit("/", 1)[-1]))
                or _str_field(r, "r2_key").endswith(".manifest.json")
                or bool(r.get("chunked_manifest"))
            ),
        ),
        AdapterSpec(
            route="cvr_canonical",
            priority=60,
            description=(
                "Dominion 4-row/JSON, ES&S, Hart Verity XML, ClearBallot, Macomb JSONL CVRs."
            ),
            match_fn=lambda r: (
                not _is_cvr_excluded_sidecar(_str_field(r, "r2_key"))
                and (
                    _str_field(r, "vendor_hint").startswith(
                        (
                            "dominion_",
                            "ess_",
                            "hart_verity_",
                            "clearballot_",
                            "normalized_cvr",
                            "macomb_ballot_verifier",
                        )
                    )
                    or (
                        _str_field(r, "detected_format") == "json"
                        and "cvrexport" in _str_field(r, "r2_key").rsplit("/", 1)[-1]
                    )
                    or (
                        _str_field(r, "detected_format")
                        in ("csv", "tsv", "xlsx", "xls", "tar.gz", "tar")
                        and any(
                            tok in _str_field(r, "r2_key")
                            for tok in (
                                "votedatabase_cvr_mirror/",
                                "minneapolis_official_cvr",
                                "nv_2026_cvrs/",
                                "/cvr_mirror/",
                                "/cvr_202",
                                "_cvr_export",
                                "_cvr_report",
                                "_cvr_redacted",
                                "_cvr.csv",
                                "_cvr.xlsx",
                                "_cvr.xls",
                                "cast_vote_record",
                                "cast-vote-record",
                                "castvoterecord",
                                "public_cvr",
                                "controlled_cvr",
                            )
                        )
                    )
                    or (
                        int(r.get("header_row_span") or 1) >= 3
                        and "votedatabase" in _str_field(r, "r2_key")
                    )
                )
            ),
        ),
        AdapterSpec(
            route="clarity_xml",
            priority=70,
            description="Clarity ENR <ElectionResult> detail.xml / detail* / summary.zip archives.",
            match_fn=lambda r: (
                _str_field(r, "vendor_hint")
                in ("clarity_xml", "clarity_summary_csv", "clarity_detail_zip")
            ),
        ),
        AdapterSpec(
            route="geojson",
            priority=80,
            description=(
                "GeoJSON FeatureCollection, KML (.kml/.kml.gz), and GeoPackage "
                "(.gpkg/.gpkg.gz) layers (TIGERweb, drop boxes, precincts)."
            ),
            match_fn=lambda r: (
                _str_field(r, "detected_format") in ("geojson", "gpkg", "kml")
                or _str_field(r, "vendor_hint") in ("geojson", "geopackage", "kml")
                or _str_field(r, "r2_key").endswith((".kml", ".kml.gz"))
                or (
                    _str_field(r, "r2_key").endswith((".gpkg", ".gpkg.gz"))
                    and _str_field(r, "detected_format") in ("", "sqlite", "gpkg")
                )
            ),
        ),
        AdapterSpec(
            route="json_enr",
            priority=90,
            description=(
                "Vendor ENR JSON payloads (EnhancedVoting, AZ cdn1.arizona.vote, "
                "Tally ENR, VT ElectionResults)."
            ),
            match_fn=lambda r: (
                _str_field(r, "vendor_hint")
                in (
                    "enhancedvoting_json",
                    "az_cdn_json",
                    "tally_enr_json",
                    "vt_electionresults_json",
                )
                or (
                    _str_field(r, "detected_format") == "json"
                    and any(
                        tok in _str_field(r, "r2_key")
                        for tok in ("ar_tally_enr/", "mo_tally_enr/", "vt_electionresults/")
                    )
                )
            ),
        ),
        AdapterSpec(
            route="json_tabular",
            priority=95,
            description="Structured non-ENR JSON payloads (tabular, API, Esri JSON, metadata).",
            match_fn=lambda r: _str_field(r, "detected_format") == "json",
        ),
        AdapterSpec(
            route="excel",
            priority=100,
            description="OOXML .xlsx and legacy OLE2 .xls workbooks (via python-calamine).",
            match_fn=lambda r: _str_field(r, "detected_format") in ("xlsx", "xls"),
        ),
        AdapterSpec(
            route="tar_bundle",
            priority=110,
            description=(
                "Multi-file .tar / .tar.gz bundles (OpenElections, MA ElectionStats, county packs)."
            ),
            match_fn=lambda r: _str_field(r, "detected_format") in ("tar", "tar.gz"),
        ),
        AdapterSpec(
            route="sqlite",
            priority=115,
            description=(
                "Structured SQLite3 databases (.sqlite/.sqlite3/.db, optional .gz) "
                "excluding GeoPackage layers."
            ),
            match_fn=lambda r: (
                not _str_field(r, "r2_key").endswith((".gpkg", ".gpkg.gz"))
                and (
                    _str_field(r, "detected_format") == "sqlite"
                    or _str_field(r, "vendor_hint") == "sqlite_structured"
                )
            ),
        ),
        AdapterSpec(
            route="tabular",
            priority=120,
            description=(
                "Delimited CSV/TSV/DAT/TAB/TXT tables, FVAP EVAG XMLs, .NET DataSet XMLs, "
                "and Stata .dta files (via DuckDB v2.0.0 sniff_csv)."
            ),
            match_fn=lambda r: (
                _str_field(r, "detected_format") in ("csv", "tsv", "txt_tabular", "stata_dta")
                or _str_field(r, "vendor_hint") in ("dotnet_dataset_xml", "stata_dta")
                or (
                    _str_field(r, "detected_format") == "xml"
                    and (
                        "fvap_evag" in _str_field(r, "r2_key")
                        or _str_field(r, "vendor_hint") == "fvap_evag_xml"
                    )
                )
            ),
        ),
        AdapterSpec(
            route="pdf_needs_ocr",
            priority=130,
            description=(
                "Scanned/low-text PDFs queued explicitly for OCR instead of failing silently."
            ),
            match_fn=lambda r: (
                (
                    _str_field(r, "detected_format") == "pdf"
                    and _str_field(r, "vendor_hint") == "pdf_scanned_needs_ocr"
                )
                or "ocr_required" in _str_field(r, "quarantine_reason")
            ),
        ),
        AdapterSpec(
            route="pdf_report",
            priority=140,
            description=(
                "Text-selectable official PDF reports/audits/canvasses (via common_pdf.py)."
            ),
            match_fn=lambda r: _str_field(r, "detected_format") == "pdf",
        ),
    )
    return tuple(sorted(specs, key=lambda s: s.priority))


def should_suppress_remap_route(record: dict[str, object]) -> bool:
    """Return True when a probe error, corrupt/encrypted gate, or OCR gate must override remap."""
    det = _str_field(record, "detected_format")
    q_reason = _str_field(record, "quarantine_reason")
    vhint = _str_field(record, "vendor_hint")
    return (
        det == "probe_error"
        or "probe_error" in q_reason
        or "empty_or_corrupt" in q_reason
        or "encrypted_archive" in q_reason
        or "exact_inner_duplicate" in q_reason
        or "ocr_required" in q_reason
        or (det == "pdf" and vhint == "pdf_scanned_needs_ocr")
    )


def route_probe_record(
    record: dict[str, object],
    specs: Sequence[AdapterSpec] | None = None,
    *,
    enforce_license_gate: bool = True,
) -> AdapterRoute:
    """Assign a single canonical adapter route to a probed raw object."""
    active_specs = (
        specs
        if specs is not None
        else default_adapter_specs(enforce_license_gate=enforce_license_gate)
    )
    for spec in active_specs:
        if spec.priority <= 50 and spec.match_fn(record):
            return spec.route
    remap_route = "" if should_suppress_remap_route(record) else _str_field(record, "remap_route")
    if remap_route and remap_route in _VALID_ADAPTER_ROUTES:
        return remap_route  # type: ignore[return-value]
    for spec in active_specs:
        if spec.priority > 50 and spec.match_fn(record):
            return spec.route
    return "unmapped"
