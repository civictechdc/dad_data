"""Prose-only federal statutory and case citation bridge with RefSpec membership gating.

Dependency tier 1 (pure stdlib + optional ``spicy_docs_citations`` delegation, zero R2/network I/O).
Entrypoints: ``extract_prose_citations``, ``load_refspec_citation_allowlist``, ``scan_prose_text``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
import importlib
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any

#: Federal citation kinds admitted unconditionally (strict/balanced, truncated=False).
UNCONDITIONAL_CITATION_KINDS: frozenset[str] = frozenset(
    {
        "usc_section",
        "us_reports_cite",
        "cfr_section",
        "cfr_part",
        "omb_instrument",
    }
)

#: Citation kinds requiring RefSpec membership (blocks state EO & state P.L. false positives).
REFSPEC_GATED_CITATION_KINDS: frozenset[str] = frozenset(
    {
        "executive_order",
        "public_law",
    }
)

#: Citation kinds explicitly dropped from asserted election-law citation edges.
DROPPED_CITATION_KINDS: frozenset[str] = frozenset(
    {
        "docket_number",
        "regulations_gov_document",
        "fiscal_year",
        "act_relative",
    }
)

#: Exact prose-only column allowlist per supported election litigation table (never IDs/URLs/files).
PROSE_TABLE_COLUMN_ALLOWLIST: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "purcell_litigation_cases": (
            "case_name",
            "citation_primary",
            "summary_excerpt",
            "topics",
        ),
        "scotus_shadow_docket_elections": (
            "petitioner",
            "respondent",
            "action_text_excerpt",
            "election_match_reason",
            "relief",
        ),
        "courtlistener_purcell_citations": (
            "cited_landmark_name",
            "cited_landmark_citation",
            "case_name",
            "parenthetical_text",
        ),
    }
)

#: Tables/assets explicitly excluded from citation extraction (fail closed if passed).
EXCLUDED_CITATION_STEMS: frozenset[str] = frozenset({"upstream_errata"})

_USC_RE = re.compile(
    r"\b(?P<title>[1-9]\d?)\s+U\.?\s*S\.?\s*C\.?\s*(?:§+\s*|Sec(?:tion|\.)?\s*)?"
    r"(?P<section>\d+[A-Za-z0-9\-]*)\b",
    re.IGNORECASE,
)
_US_REPORTS_RE = re.compile(r"\b(?P<vol>[1-9]\d{0,2})\s+U\.?\s*S\.?\s+(?P<page>[1-9]\d{0,3})\b")
_CFR_SECTION_RE = re.compile(
    r"\b(?P<title>[1-9]\d?)\s+C\.?\s*F\.?\s*R\.?\s*(?:§+\s*|Sec(?:tion|\.)?\s*)?"
    r"(?P<part>\d+)\.(?P<sec>\d+[A-Za-z0-9\-]*)\b",
    re.IGNORECASE,
)
_CFR_PART_RE = re.compile(
    r"\b(?P<title>[1-9]\d?)\s+C\.?\s*F\.?\s*R\.?\s+Part\s+(?P<part>\d+)\b",
    re.IGNORECASE,
)
_OMB_RE = re.compile(
    r"\bOMB(?:\s+Control)?\s+(?:No\.?|Number|#)\s*:?\s*(?P<num>\d{4}-\d{4})\b",
    re.IGNORECASE,
)
_EO_RE = re.compile(
    r"\b(?:Executive\s+Order|Exec\.\s+Order|E\.O\.)\s*(?:No\.?\s*)?(?P<num>\d{1,5})\b",
    re.IGNORECASE,
)
_PUB_LAW_RE = re.compile(
    r"\b(?:Pub(?:lic)?\.?\s*L(?:aw)?\.?\s*(?:No\.?\s*)?(?P<cong>\d{2,3})-(?P<num>\d{1,4})"
    r"|(?P<state_pl>\d{1,4}-public-\d{4}))\b",
    re.IGNORECASE,
)
_DOCKET_NOISE_RE = re.compile(
    r"\b(?:EAVS_TIME_SERIES_\d{4}_\d{4}|[A-Z]{2,6}-\d{4}-\d{4}(?:-\d{4})?|"
    r"No\.?\s+\d{2,4}-[A-Za-z0-9\-]+)\b"
)
_FISCAL_YEAR_RE = re.compile(r"\b(?:FY|Fiscal\s+Year)\s*\d{2,4}\b", re.IGNORECASE)
_ACT_RELATIVE_RE = re.compile(
    r"\b(?:Section|Sec\.)\s+\d+[A-Za-z0-9\-]*\s+of\s+the\s+[A-Z][A-Za-z\s]{2,40}Act\b"
)


@dataclass(frozen=True)
class RefSpecCitationAllowlist:
    """Authoritative RefSpec membership sets for federal executive orders and public laws."""

    executive_orders: frozenset[str]
    public_laws: frozenset[str]


@dataclass(frozen=True)
class RawCitationCandidate:
    """Pre-gate citation hit emitted by either ``spicy_docs_citations`` or the zero-dep scanner."""

    source_column: str
    kind: str
    canonical_key: str
    raw_text: str


@dataclass(frozen=True)
class ProseCitationHit:
    """Verified prose citation hit surviving column, kind, truncation, and RefSpec gates."""

    table_name: str
    row_key: str
    source_column: str
    kind: str
    canonical_key: str
    raw_text: str
    refspec_verified: bool


@dataclass(frozen=True)
class ProseCitationBatch:
    """Auditable result of prose-only citation extraction on a batch of table rows."""

    hits: tuple[ProseCitationHit, ...]
    rows_scanned: int
    truncated: bool
    dropped_unverified_count: int
    dropped_kind_count: int
    backend: str


CitationExtractorFn = Callable[
    [Mapping[str, str]],
    tuple[Sequence[RawCitationCandidate], bool, str],
]


def _normalize_table_name(table_name: str) -> str:
    raw = table_name.strip().replace("\\", "/")
    stem = Path(raw).stem if "/" in raw or raw.endswith(".csv") else raw
    return stem.replace("-", "_").lower()


def assert_table_allowed_for_citation_extraction(table_name: str) -> tuple[str, ...]:
    """Fail closed on excluded tables (like ``upstream_errata.csv``) and unallowlisted tables."""
    normalized = _normalize_table_name(table_name)
    if normalized in EXCLUDED_CITATION_STEMS or "upstream_errata" in table_name.lower():
        raise ValueError(
            f"Refusing citation extraction on excluded source {table_name!r}: "
            "answers/assets/upstream_errata.csv contains dataset filenames such as "
            "'EAVS_TIME_SERIES_2004_2024' and 0 federal prose citations."
        )
    allowed = PROSE_TABLE_COLUMN_ALLOWLIST.get(normalized)
    if allowed is None:
        supported = ", ".join(sorted(PROSE_TABLE_COLUMN_ALLOWLIST))
        raise ValueError(
            f"Table {table_name!r} is not in PROSE_TABLE_COLUMN_ALLOWLIST; "
            f"supported prose-only tables: {supported}"
        )
    return allowed


def load_refspec_citation_allowlist(
    con: Any,
    *,
    executive_orders_parquet: str | Path,
    laws_parquet: str | Path,
) -> RefSpecCitationAllowlist:
    """Load RefSpec federal EO numbers and Public Law ``table3_key`` values via DuckDB."""
    eo_sql = str(executive_orders_parquet).replace("'", "''")
    laws_sql = str(laws_parquet).replace("'", "''")
    eo_rows = con.execute(
        f"SELECT DISTINCT trim(CAST(executive_order AS VARCHAR)) "
        f"FROM read_parquet('{eo_sql}') WHERE executive_order IS NOT NULL"
    ).fetchall()
    law_rows = con.execute(
        f"SELECT DISTINCT trim(CAST(table3_key AS VARCHAR)) "
        f"FROM read_parquet('{laws_sql}') WHERE table3_key IS NOT NULL"
    ).fetchall()
    return RefSpecCitationAllowlist(
        executive_orders=frozenset(row[0] for row in eo_rows if row[0]),
        public_laws=frozenset(row[0] for row in law_rows if row[0]),
    )


def scan_prose_text(source_column: str, text: str) -> list[RawCitationCandidate]:
    """Zero-dependency scanner detecting federal statutory/case citations and droppable noise."""
    if not text or not text.strip():
        return []
    found: list[RawCitationCandidate] = []
    seen: set[tuple[str, str]] = set()

    def _add(kind: str, canonical_key: str, raw_text: str) -> None:
        sig = (kind, canonical_key)
        if sig not in seen:
            seen.add(sig)
            found.append(
                RawCitationCandidate(
                    source_column=source_column,
                    kind=kind,
                    canonical_key=canonical_key,
                    raw_text=raw_text.strip(),
                )
            )

    for match in _USC_RE.finditer(text):
        _add("usc_section", f"{match.group('title')}-{match.group('section')}", match.group(0))
    for match in _US_REPORTS_RE.finditer(text):
        _add("us_reports_cite", f"{match.group('vol')}-{match.group('page')}", match.group(0))
    for match in _CFR_SECTION_RE.finditer(text):
        key = f"{match.group('title')}-{match.group('part')}.{match.group('sec')}"
        _add("cfr_section", key, match.group(0))
    for match in _CFR_PART_RE.finditer(text):
        _add("cfr_part", f"{match.group('title')}-{match.group('part')}", match.group(0))
    for match in _OMB_RE.finditer(text):
        _add("omb_instrument", match.group("num"), match.group(0))
    for match in _EO_RE.finditer(text):
        _add("executive_order", match.group("num").lstrip("0") or "0", match.group(0))
    for match in _PUB_LAW_RE.finditer(text):
        if match.group("state_pl"):
            _add("public_law", match.group("state_pl").lower(), match.group(0))
        else:
            _add("public_law", f"{match.group('cong')}-{match.group('num')}", match.group(0))
    for match in _DOCKET_NOISE_RE.finditer(text):
        token = match.group(0)
        is_reg_doc = re.fullmatch(r"[A-Z]{2,6}-\d{4}-\d{4}-\d{4}", token)
        kind = "regulations_gov_document" if is_reg_doc else "docket_number"
        _add(kind, token, token)
    for match in _FISCAL_YEAR_RE.finditer(text):
        _add("fiscal_year", match.group(0), match.group(0))
    for match in _ACT_RELATIVE_RE.finditer(text):
        _add("act_relative", match.group(0), match.group(0))
    return found


def _try_spicy_docs_extractor(
    fields: Mapping[str, str],
) -> tuple[Sequence[RawCitationCandidate], bool, str] | None:
    """Delegate to ``spicy_docs_citations`` when installed, keeping zero hard dependency."""
    try:
        mod = importlib.import_module("spicy_docs_citations.engine_evidence")
    except ModuleNotFoundError:
        return None
    fn = getattr(mod, "extract_document_citation_evidence", None)
    if fn is None:
        return None
    evidence = fn(fields, rigor="strict")
    truncated = bool(getattr(evidence, "truncated", False))
    candidates: list[RawCitationCandidate] = []
    for occ in getattr(evidence, "occurrences", ()) or ():
        if isinstance(occ, Mapping):
            selector = str(occ.get("selector") or occ.get("cited_reference") or "")
            col = str(occ.get("source_field") or occ.get("field") or "")
            raw_text = str(occ.get("quote") or occ.get("matched_text") or selector)
        else:
            selector = str(getattr(occ, "selector", "") or getattr(occ, "cited_reference", ""))
            col = str(getattr(occ, "source_field", "") or getattr(occ, "field", ""))
            raw_text = str(
                getattr(occ, "quote", "") or getattr(occ, "matched_text", "") or selector
            )
        if ":" in selector:
            kind, key = selector.split(":", 1)
            candidates.append(RawCitationCandidate(col, kind, key, raw_text))
    return candidates, truncated, "spicy_docs_citations"


def _default_scan_fields(
    fields: Mapping[str, str],
    *,
    prefer_spicy_docs: bool = True,
) -> tuple[Sequence[RawCitationCandidate], bool, str]:
    if prefer_spicy_docs:
        delegated = _try_spicy_docs_extractor(fields)
        if delegated is not None:
            return delegated
    candidates: list[RawCitationCandidate] = []
    for col, value in fields.items():
        candidates.extend(scan_prose_text(col, value))
    return candidates, False, "zero_dep_prose_scanner"


def _normalize_refspec_key(kind: str, canonical_key: str) -> str:
    cleaned = canonical_key.strip()
    if kind == "executive_order":
        stripped = re.sub(r"^(?:eo|executive_order)[:\-\s]*", "", cleaned, flags=re.IGNORECASE)
        return stripped.lstrip("0") or "0"
    if kind == "public_law":
        stripped = re.sub(
            r"^(?:pl|pub\.?l\.?|public_law)[:\-\s]*", "", cleaned, flags=re.IGNORECASE
        )
        pub_match = re.fullmatch(r"(\d+)-public-(\d+)", stripped, flags=re.IGNORECASE)
        if pub_match:
            return f"{pub_match.group(1)}-{pub_match.group(2)}"
        return stripped
    return cleaned


def extract_prose_citations(
    table_name: str,
    rows: Iterable[Mapping[str, Any]],
    *,
    refspec_allowlist: RefSpecCitationAllowlist | None = None,
    row_key_field: str | None = None,
    extractor: CitationExtractorFn | None = None,
    prefer_spicy_docs: bool = True,
) -> ProseCitationBatch:
    """Extract verified federal citations from allowlisted prose columns with RefSpec gating."""
    normalized_table = _normalize_table_name(table_name)
    allowed_columns = assert_table_allowed_for_citation_extraction(table_name)
    hits: list[ProseCitationHit] = []
    rows_scanned = 0
    dropped_unverified = 0
    dropped_kind = 0
    backend = "injected" if extractor is not None else "zero_dep_prose_scanner"

    for index, row in enumerate(rows):
        rows_scanned += 1
        raw_key = row.get(row_key_field) if row_key_field else None
        row_key = str(raw_key) if raw_key is not None else str(index)
        fields = {
            col: str(row[col]).strip()
            for col in allowed_columns
            if col in row and row[col] is not None and str(row[col]).strip()
        }
        if not fields:
            continue
        if extractor is not None:
            candidates, truncated, backend = extractor(fields)
        else:
            candidates, truncated, backend = _default_scan_fields(
                fields, prefer_spicy_docs=prefer_spicy_docs
            )
        if truncated:
            raise ValueError(
                f"Citation extraction truncated on {normalized_table} row {row_key!r}; "
                "refusing partial citation evidence (truncated=False required)."
            )
        seen_row_hits: set[tuple[str, str, str]] = set()
        for cand in candidates:
            if cand.source_column and cand.source_column not in allowed_columns:
                continue
            if cand.kind in DROPPED_CITATION_KINDS:
                dropped_kind += 1
                continue
            if cand.kind in UNCONDITIONAL_CITATION_KINDS:
                sig = (cand.source_column, cand.kind, cand.canonical_key)
                if sig not in seen_row_hits:
                    seen_row_hits.add(sig)
                    hits.append(
                        ProseCitationHit(
                            table_name=normalized_table,
                            row_key=row_key,
                            source_column=cand.source_column,
                            kind=cand.kind,
                            canonical_key=cand.canonical_key,
                            raw_text=cand.raw_text,
                            refspec_verified=False,
                        )
                    )
                continue
            if cand.kind in REFSPEC_GATED_CITATION_KINDS:
                norm_key = _normalize_refspec_key(cand.kind, cand.canonical_key)
                is_verified = False
                if refspec_allowlist is not None:
                    if cand.kind == "executive_order":
                        is_verified = norm_key in refspec_allowlist.executive_orders
                    elif cand.kind == "public_law":
                        is_verified = norm_key in refspec_allowlist.public_laws
                if not is_verified:
                    dropped_unverified += 1
                    continue
                sig = (cand.source_column, cand.kind, norm_key)
                if sig not in seen_row_hits:
                    seen_row_hits.add(sig)
                    hits.append(
                        ProseCitationHit(
                            table_name=normalized_table,
                            row_key=row_key,
                            source_column=cand.source_column,
                            kind=cand.kind,
                            canonical_key=norm_key,
                            raw_text=cand.raw_text,
                            refspec_verified=True,
                        )
                    )
                continue
            dropped_kind += 1

    return ProseCitationBatch(
        hits=tuple(hits),
        rows_scanned=rows_scanned,
        truncated=False,
        dropped_unverified_count=dropped_unverified,
        dropped_kind_count=dropped_kind,
        backend=backend,
    )
