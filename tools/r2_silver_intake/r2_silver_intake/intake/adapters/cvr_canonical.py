"""Wave 3A canonical CVR aggregator (modeled on NIST SP 1500-103).

Aggregates Dominion 4-row CSV/XLSX, Dominion JSON, ES&S flat CSV/XLSX/XLS, Hart Verity /
NIST XML, and Macomb County MI Ballot Verifier JSONL cast vote records into ONE compact
Silver Parquet schema at:
    (source_r2_key, jurisdiction, election_label, precinct, ballot_type,
     contest, selection, party) -> (votes, is_overvote, is_undervote, is_writein)

Guarantees:
- **Zero individual voter/ballot rows emitted** (eliminates ballot-timing re-ID risk,
  strips all metadata/serial/ID columns, drops high-cardinality ID columns structurally,
  and shrinks 12+ GiB raw mirrors into compact typed counts).
- **Zero fabricated undervotes**: empty cells in wide county/statewide ES&S CSV/XLSX
  tables mean "contest not on this ballot style" and are skipped rather than counted as
  undervotes. Only explicit undervote tokens (``undervote``, ``blank``, ``none``) count.
- **Zero binary corruption**: detects UTF-16 BOM, tab/pipe/semicolon delimiters, legacy
  ``.xls`` OLE2 workbooks, and rejects binary/control-byte streams fail-closed.
- **Honest provenance**: stamps ``source_trust`` and keeps ``reconciled_vs_official=False``
  unless explicitly verified against official canvass totals.
"""

from __future__ import annotations

import bz2
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Iterator, Mapping, Sequence
import csv
from dataclasses import dataclass
import gzip
import io
import itertools
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Any
import xml.etree.ElementTree as ET
import zipfile
import zlib

import pandas as pd
import pyarrow as pa

from r2_silver_intake.excel_helpers import list_excel_sheets_calamine, read_excel_calamine
from r2_silver_intake.intake.oracle import (
    KNOWN_MANUAL_REVIEW_GATES,
    extract_election_years,
    lookup_known_mirror_entry,
    lookup_mirror_quarantine_or_remap,
    strip_part_suffix,
)
from r2_silver_intake.intake.pii_policy import is_license_restricted, is_path_hard_blocked
from r2_silver_intake.io_utils import decode_text_bytes

CVR_CANONICAL_COLUMNS: tuple[str, ...] = (
    "vendor_format",
    "source_r2_key",
    "source_sha256",
    "source_trust",
    "reconciled_vs_official",
    "jurisdiction_name",
    "election_label",
    "precinct_name",
    "ballot_type",
    "contest_name",
    "selection_name",
    "party",
    "is_overvote",
    "is_undervote",
    "is_writein",
    "votes",
)

CVR_CANONICAL_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("vendor_format", pa.string()),
        ("source_r2_key", pa.string()),
        ("source_sha256", pa.string()),
        ("source_trust", pa.string()),
        ("reconciled_vs_official", pa.bool_()),
        ("jurisdiction_name", pa.string()),
        ("election_label", pa.string()),
        ("precinct_name", pa.string()),
        ("ballot_type", pa.string()),
        ("contest_name", pa.string()),
        ("selection_name", pa.string()),
        ("party", pa.string()),
        ("is_overvote", pa.bool_()),
        ("is_undervote", pa.bool_()),
        ("is_writein", pa.bool_()),
        ("votes", pa.int64()),
    ]
)

_ACTIVE_MARK_TOKENS = frozenset({"1", "x", "yes", "y", "true", "selected"})
# Empty "" is intentionally EXCLUDED from _UNDERVOTE_TOKENS: in wide county/statewide
# ES&S matrices an empty cell means "contest not on this ballot style", not an undervote!
_UNDERVOTE_TOKENS = frozenset(
    {"undervote", "undervotes", "under vote", "blank", "blank vote", "none"}
)
_OVERVOTE_TOKENS = frozenset({"overvote", "overvotes", "over vote", "multiple"})
_WRITEIN_RE = re.compile(r"\bwrite[\s\-]?in\b", re.I)

_META_COLS = frozenset(
    {
        "cast vote record",
        "cvr",
        "cvr id",
        "cvrid",
        "cvr number",
        "cvrnumber",
        "cid",
        "record id",
        "recordid",
        "row number",
        "rownumber",
        "ballot id",
        "ballotid",
        "ballots",
        "audit number",
        "auditnumber",
        "imprinted id",
        "imprintedid",
        "serial number",
        "serialnumber",
        "tabulator",
        "tabulator cvr",
        "tabulatornum",
        "tabulator number",
        "tabulator id",
        "tabulatorid",
        "tabnumber",
        "tab number",
        "batch",
        "batch id",
        "batchid",
        "batch number",
        "boxid",
        "box id",
        "boxnumber",
        "box number",
        "boxposition",
        "box position",
        "countinggroup",
        "counting group",
        "reporting group",
        "ballot type",
        "ballot type contest",
        "ballot style",
        "ballotstyle",
        "ballot_type",
        "ballottypeid",
        "ballot_type_id",
        "ballot type id",
        "counting_group",
        "precinct_portion",
        "batch_id",
        "tabulator_id",
        "choiceid",
        "choice id",
        "choicename",
        "choice_name",
        "contestid",
        "contest id",
        "contest",
        "contestname",
        "contest name",
        "contest_name",
        "county",
        "county_name",
        "county name",
        "countyname",
        "discrepancy_reason",
        "discrepancy reason",
        "discrepancyreason",
        "storage_location",
        "storage location",
        "storagelocation",
        "audit_board_comment",
        "audit board comment",
        "auditboardcomment",
        "audit_reason",
        "audit reason",
        "auditreason",
        "audit_random_seed",
        "audit random seed",
        "auditrandomseed",
        "record_type",
        "record type",
        "recordtype",
        "consensus",
        "audited",
        "partyid",
        "party id",
        "party_id",
        "partyname",
        "party name",
        "style",
        "type",
        "ballot style id",
        "ballotstyleid",
        "ballot status",
        "status",
        "disposition",
        "remade",
        "scancomputername",
        "scan computer name",
        "precinctstylename",
        "precinct style name",
        "precinct",
        "precinct name",
        "precinctname",
        "precinct_name",
        "precinct id",
        "precinctid",
        "precinct portion",
        "precinctportion",
        "poll place",
        "poll place id",
        "machine",
        "scanner",
        "card",
        "sheet",
        "version",
        "count",
        "election id",
        "electionid",
        "device serial",
        "deviceserial",
        "device_serial",
        "scanner id",
        "scannerid",
        "scanner_id",
        "# precinct styles",
        "precinct styles",
        "original ballot exception",
        "remaining ballot exception",
        "write-in type",
        "write in type",
        "writein type",
        "write_in_type",
        "results report",
        "choice per audit board",
        "choice_per_audit_board",
        "valid interpretation",
        "valid_interpretation",
        "number of ballot cards audited",
        "no data",
        "image mask",
        "imagemask",
        "image path",
        "imagepath",
        "pdfname",
        "pdf name",
        "sessiontype",
        "session type",
        "paperindex",
        "paper index",
        "markdensity",
        "mark density",
        "isambiguous",
        "is ambiguous",
        "iscurrent",
        "is current",
        "isvote",
        "is vote",
        "undervote",
        "undervotes",
        "overvote",
        "overvotes",
        "uniquevotingidentifier",
        "votingsessionidentifier",
        "timestamp",
        "uuid",
        "filename",
        "machineserial",
        "machine serial",
        "blankballot",
        "blank ballot",
        "candidate",
        "candidatename",
        "candidate name",
    }
)

_REPEATED_HDR_PREC_TOKENS = frozenset(
    {"precinct", "precinct name", "precinctname", "precinctportion", "precinct portion"}
)
_REPEATED_HDR_BTYPE_TOKENS = frozenset(
    {
        "ballot style",
        "ballot type",
        "ballotstyle",
        "ballottype",
        "counting group",
        "countinggroup",
    }
)
_REPEATED_HDR_CONTEST_TOKENS = frozenset(
    {"contest", "contest name", "contest title", "contestname"}
)


def _strip_header_bom(header: Sequence[str]) -> list[str]:
    return [
        _normalize_cell_ws(_unwrap_excel_formula(c)).lstrip("\ufeff")
        if idx == 0
        else _normalize_cell_ws(_unwrap_excel_formula(c))
        for idx, c in enumerate(header)
    ]


def _is_repeated_cvr_header_row(
    row: Sequence[str],
    *,
    header_norm: Sequence[str] | None = None,
    prec_val: str = "",
    btype_val: str = "",
    contest_val: str = "",
) -> bool:
    """Return True when a data row is actually a repeated CVR header row."""
    p_low = re.sub(r"\s+", " ", (prec_val or "").strip()).lower()
    bt_low = re.sub(r"\s+", " ", (btype_val or "").strip()).lower()
    c_low = re.sub(r"\s+", " ", (contest_val or "").strip()).lower()
    if p_low in _REPEATED_HDR_PREC_TOKENS and bt_low in _REPEATED_HDR_BTYPE_TOKENS:
        return True
    if c_low in _REPEATED_HDR_CONTEST_TOKENS:
        return True
    if header_norm:
        limit = min(len(row), len(header_norm), 16)
        non_empty_hdr = sum(1 for i in range(limit) if header_norm[i])
        if non_empty_hdr >= 2:
            matches = 0
            for i in range(limit):
                hk = header_norm[i]
                if not hk:
                    continue
                rk = _norm_header_key(row[i].lstrip("\ufeff") if i == 0 else row[i])
                if rk == hk:
                    matches += 1
            if matches >= min(3, non_empty_hdr):
                return True
    return False


CVR_META_CONTEST_RE = re.compile(
    r"^(?:"
    r"unnamed(?::\s*|\s+|_)?\d*|"
    r"col_?\d+|"
    r"cid|"
    r"count|"
    r"status|"
    r"style|"
    r"type|"
    r"no[\s_]?data|"
    r"ballots?|"
    r"ballot[\s_]?type(?:[\s_]?id)?|"
    r"choice[\s_]?name|"
    r"contest(?:[\s_]?name)?|"
    r"county(?:[\s_]?name)?|"
    r"discrepancy[\s_]?reason|"
    r"precinct[\s_]?name|"
    r"party[\s_]?id|"
    r"device[\s_]?serial|"
    r"scanner[\s_]?id|"
    r"#?\s*precinct[\s_]?styles|"
    r"storage[\s_]?location|"
    r"audit[\s_]?board[\s_]?comment|"
    r"audit[\s_]?reason|"
    r"audit[\s_]?random[\s_]?seed|"
    r"record[\s_]?type|"
    r"consensus|"
    r"audited|"
    r"audit[\s_]?board[\s_]?selection|"
    r"choice[\s_]?per[\s_]?audit[\s_]?board|"
    r"choice[\s_]?per[\s_]?voting[\s_]?computer|"
    r"valid[\s_]?interpretation|"
    r"number[\s_]?of[\s_]?ballot[\s_]?cards[\s_]?audited|"
    r"(?:original|remaining)[\s_]?ballot[\s_]?exception|"
    r"write[\s_\-]?in[\s_\-]?type|"
    r"results[\s_]?report|"
    r"votes[\s_]?for[\s_]?winner|"
    r"time[\s_]?of[\s_]?submission|"
    r"random[\s_]?number|"
    r"db[\s_]?id|"
    r".*cumulative|"
    r".*__votes|"
    r".*(?:ballot[\s_]?id|cvr[\s_]?(?:num|number|id)|tabulator[\s_]?(?:cvr|num|id)|"
    r"row[\s_]?num(?:ber)?|audit[\s_]?num(?:ber)?|record[\s_]?id|imprinted[\s_]?id|"
    r"serial[\s_]?num(?:ber)?|box[\s_]?(?:id|pos|num(?:ber)?)|image[\s_]?(?:path|mask)|"
    r"pdf[\s_]?name|voting[\s_]?(?:id|session)|unique[\s_]?voting|timestamp|uuid)"
    r")$",
    re.IGNORECASE,
)

_EXCEL_FORMULA_RE = re.compile(r'^=\s*"(.*)"$', re.DOTALL)
_DOMINION_MARK_DENSITY_RE = re.compile(r"\s*\(\s*\d+(?:\.\d+)?%\s*\)$")
_RCV_CONTEST_RE = re.compile(r"\b(?:rcv|ranked[\s\-]?choice|rank)\b", re.IGNORECASE)
_CUMULATIVE_CONTEST_RE = re.compile(r"\bcumulative\b", re.IGNORECASE)
_REDACTED_SUFFIX_RE = re.compile(r"\s*\(\s*redacted\s*\)\s*$", re.IGNORECASE)
_TX_TS_RE = re.compile(
    r"^\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}\s*(?:AM|PM)$",
    re.IGNORECASE,
)
_TX_PAGE_RE = re.compile(r"^Page\s+-?\d+\s+of\s+\d+$", re.IGNORECASE)
_CLEARBALLOT_CHOICE_RE = re.compile(r"^Choice_[^:]+:[^:]+:.+", re.IGNORECASE)
_CLEARBALLOT_VOTE_FOR_RE = re.compile(
    r"^(?:vote\s+for|number\s+of\s+winners?)\s*=?\s*\d+$",
    re.IGNORECASE,
)
_PARTY_TOKEN_RE = re.compile(r"^[A-Z]{1,5}$")
_NON_PARTY_UPPER_TOKENS = frozenset({"YES", "NO", "FOR", "ALL", "NONE", "BLANK", "OVER", "UNDER"})
_PLACEHOLDER_COL_RE = re.compile(r"^col(?:umn)?[_\s]*[a-z0-9]+$", re.IGNORECASE)
_DECIMAL_FLOAT_RE = re.compile(r"^[+-]?\d+\.\d+$")
_SHORT_NUM_OR_BIN_RE = re.compile(r"^(?:0|1|true|false|yes|no|y|n|x)$", re.IGNORECASE)
_BINARY_FLAG_COL_RE = re.compile(
    r"\b(?:vote|flag|ind|indicator|dummy|binary)\s*$",
    re.IGNORECASE,
)


def _bump_csv_field_limit() -> None:
    """Safely raise Python's ``csv.field_size_limit`` for ultra-wide quoted headers."""
    target = 16 * 1024 * 1024
    try:
        if csv.field_size_limit() < target:
            csv.field_size_limit(min(target, sys.maxsize))
    except (OverflowError, ValueError):
        pass


def _normalize_cell_ws(val: str) -> str:
    """Collapse internal CR/LF line breaks inside quoted CSV cells to single spaces."""
    return re.sub(r"[\r\n]+", " ", val or "").strip()


def _strip_redacted_suffix(name: str) -> str:
    """Strip trailing ``(Redacted)`` annotation from ClearBallot metadata headers."""
    return _REDACTED_SUFFIX_RE.sub("", _normalize_cell_ws(name)).strip()


def _ensure_line_endings(lines: Iterable[str]) -> Iterator[str]:
    """Yield lines with line endings preserved so ``csv.reader`` handles multiline quotes."""
    for ln in lines:
        if ln.endswith(("\n", "\r")):
            yield ln
        else:
            yield ln + "\n"


def _iter_logical_csv_rows(lines: Iterable[str], delimiter: str = ",") -> Iterator[list[str]]:
    """Parse RFC 4180 logical CSV rows across multiline quoted fields."""
    _bump_csv_field_limit()
    reader = csv.reader(_ensure_line_endings(lines), delimiter=delimiter)
    for row in reader:
        if row and any(c.strip() for c in row):
            yield row


def _norm_header_key(name: str) -> str:
    """Normalize a header token for fuzzy metadata/schema matching."""
    return re.sub(r"[^a-z0-9]+", "", _strip_redacted_suffix(name).lower())


def _unwrap_excel_formula(val: str) -> str:
    """Strip Excel string formula wrappers such as ``=\"1\"`` -> ``1``."""
    s = (val or "").strip()
    if s.startswith("="):
        m = _EXCEL_FORMULA_RE.match(s)
        if m:
            return m.group(1).replace('""', '"').strip()
    return s


def _normalize_cvr_mark_value(val: str) -> str:
    """Unwrap Excel formula wrappers and strip Dominion 5.19+ optical mark-density suffixes."""
    return _DOMINION_MARK_DENSITY_RE.sub("", _unwrap_excel_formula(val)).strip()


def is_excel_payload_bytes(
    head8: bytes,
    *,
    detected_format: str = "",
    r2_key: str = "",
) -> bool:
    """Return True only when payload magic bytes indicate an Excel workbook.

    Real OOXML workbooks (``.xlsx``/``.xlsm``/``.xlsb``/``.ods``) begin with local ZIP file
    header ``PK\\x03\\x04``, and legacy OLE2 BIFF workbooks (``.xls``) begin with
    ``\\xd0\\xcf\\x11\\xe0\\xa1\\xb1\\x1a\\xe1``. Empty payloads and misnamed CSV/text payloads
    (e.g., ``co_teller_*.xlsx`` beginning with ``b"2024 Tel"``) return ``False`` so callers
    route them away from ``calamine``.
    """
    _ = (detected_format, r2_key)
    if not head8:
        return False
    if head8[:4] == b"PK\x03\x04":
        return True
    return head8[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def is_cvr_meta_column(name: str) -> bool:
    """Return True when a CVR header column is ballot/scanner metadata rather than a contest."""
    cleaned = re.sub(r"\s+", " ", _strip_redacted_suffix((name or "").lstrip("\ufeff"))).lower()
    if not cleaned:
        return True
    if cleaned in _META_COLS:
        return True
    return bool(CVR_META_CONTEST_RE.match(cleaned))


def _detect_delimiter(sample_lines: Sequence[str]) -> str:
    """Pick the most consistent CSV/TSV delimiter across the first several non-empty lines."""
    best_delim = ","
    best_score = -1.0
    for delim in (",", "\t", "|", ";"):
        counts: list[int] = []
        for ln in sample_lines[:12]:
            try:
                counts.append(len(next(csv.reader([ln], delimiter=delim))))
            except csv.Error:
                counts.append(0)
        if not counts:
            continue
        modal_cnt, freq = Counter(counts).most_common(1)[0]
        if modal_cnt >= 2:
            score = freq * 2.0 + min(modal_cnt, 60) * 0.05
            if score > best_score:
                best_score = score
                best_delim = delim
    return best_delim


_KNOWN_MANUAL_REVIEW_GATES_LOWER: dict[str, tuple[str, str, str]] = {
    k.lower(): v for k, v in KNOWN_MANUAL_REVIEW_GATES.items()
}
_REMAPPABLE_MISLABEL_VERDICTS: frozenset[str] = frozenset({"mislabeled_state", "mislabeled_cycle"})
_HARD_CVR_QUARANTINE_TOKENS: tuple[str, ...] = (
    "empty_or_corrupt",
    "encrypted_archive",
    "duplicate_",
    "exact_inner_duplicate",
    "non_cvr_",
    "pii",
    "ocr",
    "probe_error",
    "manual",
)


def assert_cvr_source_allowed(
    source_r2_key: str,
    *,
    license_class: str = "open_academic_civic",
    quarantine_reason: str = "",
    allow_quarantined: bool = False,
    allow_la_vsap_codebook: bool = False,
    extra_quarantine_keys: dict[str, str] | None = None,
    enforce_license_gate: bool = True,
    source_group: str = "",
) -> None:
    """Fail closed on known mislabeled/duplicate/encrypted mirrors or PII-restricted CVR inputs.

    Consults :func:`lookup_mirror_quarantine_or_remap` so audited S1 CVR remaps
    (``remap_route == "cvr_canonical"``) are admitted cleanly while unremapped duplicates, OR
    duplicates, encrypted ZIPs, non-CVR remaps, and manual review gates remain fail-closed.
    """
    if allow_quarantined:
        return
    gate = lookup_known_mirror_entry(
        source_r2_key, KNOWN_MANUAL_REVIEW_GATES
    ) or lookup_known_mirror_entry(source_r2_key.lower(), _KNOWN_MANUAL_REVIEW_GATES_LOWER)
    if gate is not None:
        raise ValueError(f"Refusing manual-review gated key {source_r2_key!r}: {gate[0]}")
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(source_r2_key)
    if q_entry is not None:
        if not (allow_la_vsap_codebook and q_entry[0] == "UNMAPPED_VSAP_CODEBOOK"):
            raise ValueError(f"Refusing quarantined mirror key {source_r2_key!r}: {q_entry[0]}")
    elif (
        remap_dir is not None and remap_dir.remap_route and remap_dir.remap_route != "cvr_canonical"
    ):
        raise ValueError(
            f"Refusing quarantined mirror key {source_r2_key!r}: "
            f"remapped to non-CVR route {remap_dir.remap_route!r}"
        )
    is_cvr_remapped = remap_dir is not None and (
        not remap_dir.remap_route or remap_dir.remap_route == "cvr_canonical"
    )
    if extra_quarantine_keys:
        base_key = strip_part_suffix(source_r2_key)
        extra_reason = extra_quarantine_keys.get(source_r2_key) or extra_quarantine_keys.get(
            base_key
        )
        if extra_reason is not None:
            extra_low = str(extra_reason).strip().lower()
            has_hard = any(tok in extra_low for tok in _HARD_CVR_QUARANTINE_TOKENS)
            is_remappable_extra = (
                is_cvr_remapped and extra_low in _REMAPPABLE_MISLABEL_VERDICTS and not has_hard
            )
            is_vsap_extra = (
                allow_la_vsap_codebook and extra_low == "unmapped_vsap_codebook" and not has_hard
            )
            if not (is_remappable_extra or is_vsap_extra):
                raise ValueError(
                    f"Refusing audit-quarantined key {source_r2_key!r}: {extra_reason}"
                )
    if enforce_license_gate and is_license_restricted(license_class):
        raise ValueError(f"Refusing PII-restricted CVR input {source_r2_key!r}")
    path_block = is_path_hard_blocked(source_r2_key, source_group)
    if path_block is not None:
        raise ValueError(
            f"Refusing hard-blocked PII path CVR input {source_r2_key!r}: {path_block}"
        )
    ql = (quarantine_reason or "").strip().lower()
    if any(tok in ql for tok in _HARD_CVR_QUARANTINE_TOKENS):
        raise ValueError(f"Refusing quarantined CVR input {source_r2_key!r}: {quarantine_reason}")
    if "unmapped_vsap_codebook" in ql and not allow_la_vsap_codebook:
        raise ValueError(f"Refusing quarantined CVR input {source_r2_key!r}: {quarantine_reason}")
    if "mislabeled_" in ql and not (is_cvr_remapped and ql.startswith("mislabeled_")):
        raise ValueError(f"Refusing quarantined CVR input {source_r2_key!r}: {quarantine_reason}")


@dataclass(frozen=True)
class _DominionColMeta:
    idx: int
    contest: str
    choice: str
    party: str


def _drop_high_cardinality_id_contests(
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]],
) -> Counter[tuple[str, str, str, str, str, bool, bool, bool]]:
    """Structurally drop any contest whose distinct selection cardinality indicates a ballot ID."""
    if not counts:
        return counts
    unique_sel_by_contest: dict[str, set[str]] = defaultdict(set)
    total_votes_by_contest: Counter[str] = Counter()
    ones_rows_by_contest: Counter[str] = Counter()
    total_rows_by_contest: Counter[str] = Counter()

    for (_, _, cname, sname, _, _, _, _), v in counts.items():
        unique_sel_by_contest[cname].add(sname)
        total_votes_by_contest[cname] += v
        total_rows_by_contest[cname] += 1
        if v == 1:
            ones_rows_by_contest[cname] += 1

    bad_contests: set[str] = set()
    for cname, tot_v in total_votes_by_contest.items():
        if is_cvr_meta_column(cname):
            bad_contests.add(cname)
            continue
        uniq_n = len(unique_sel_by_contest[cname])
        # Real election contests have far fewer distinct selections than ballots cast;
        # a column with >=50 ballots where >60% of values are unique is a ballot/serial ID column!
        if tot_v >= 50 and (uniq_n / tot_v) > 0.60:
            bad_contests.add(cname)
        elif (
            total_rows_by_contest[cname] >= 200
            and uniq_n >= 150
            and (ones_rows_by_contest[cname] / total_rows_by_contest[cname]) > 0.85
        ):
            bad_contests.add(cname)

    if not bad_contests:
        return counts
    return Counter({k: v for k, v in counts.items() if k[2] not in bad_contests})


def _rows_from_counter(
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]],
    *,
    vendor_format: str,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    jurisdiction_name: str,
    election_label: str,
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    cleaned = _drop_high_cardinality_id_contests(counts)
    if not cleaned:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    eff_jur = _normalize_cell_ws(jurisdiction_name)
    eff_label = _normalize_cell_ws(election_label)
    norm_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for k, v in cleaned.items():
        p_norm = _normalize_cell_ws(k[0])
        bt_norm = _normalize_cell_ws(k[1])
        c_norm = _normalize_cell_ws(k[2])
        if _is_repeated_cvr_header_row((), prec_val=p_norm, btype_val=bt_norm, contest_val=c_norm):
            continue
        nk = (
            p_norm,
            bt_norm,
            c_norm,
            _normalize_cell_ws(k[3]),
            _normalize_cell_ws(k[4]),
            k[5],
            k[6],
            k[7],
        )
        norm_counts[nk] += int(v)
    rows = [
        {
            "vendor_format": vendor_format,
            "source_r2_key": source_r2_key,
            "source_sha256": source_sha256,
            "source_trust": source_trust,
            "reconciled_vs_official": bool(reconciled_vs_official),
            "jurisdiction_name": eff_jur,
            "election_label": eff_label,
            "precinct_name": k[0],
            "ballot_type": k[1],
            "contest_name": k[2],
            "selection_name": k[3],
            "party": k[4],
            "is_overvote": k[5],
            "is_undervote": k[6],
            "is_writein": k[7],
            "votes": int(v),
        }
        for k, v in norm_counts.items()
    ]
    return pd.DataFrame(rows, columns=list(CVR_CANONICAL_COLUMNS))


@dataclass(frozen=True)
class _DominionHeaderSpec:
    version_idx: int
    contest_idx: int
    choice_idx: int
    party_idx: int | None
    meta_idx: int
    header_row_indices: frozenset[int]
    header_end_idx: int


def _row_is_dominion_version(row: Sequence[str]) -> bool:
    """Return True when a row is a Dominion election/version banner row."""
    non_empty = [
        (i, _normalize_cell_ws(_unwrap_excel_formula(c)))
        for i, c in enumerate(row)
        if _normalize_cell_ws(_unwrap_excel_formula(c))
    ]
    if not (1 <= len(non_empty) <= 5) or max(i for i, _ in non_empty) > 8:
        return False
    return any(_DOMINION_VERSION_RE.match(v) for _, v in non_empty)


def _row_is_dominion_versionless_banner(row: Sequence[str]) -> bool:
    """Return True for a version-less Dominion title row (1..5 cells at start, blanks after)."""
    non_empty = [i for i, c in enumerate(row) if _normalize_cell_ws(c)]
    if not (1 <= len(non_empty) <= 5):
        return False
    # Election banner text should not be pure 0/1/integer ballot row values.
    if all(_SHORT_NUM_OR_BIN_RE.match(_unwrap_excel_formula(row[i]).strip()) for i in non_empty):
        return False
    return non_empty[0] == 0 and max(non_empty) <= 4


def _peek_logical_csv_rows(
    lines: Iterable[str],
    delimiter: str,
    *,
    max_logical_rows: int = 8,
    max_physical_lines: int = 2000,
) -> tuple[list[list[str]], Iterable[str]]:
    """Read up to ``max_logical_rows`` RFC 4180 logical rows without clipping multiline quotes.

    Returns ``(head_rows, replay_lines)`` so streaming iterators can be passed straight to
    downstream parsers without losing a single physical line.
    """
    if isinstance(lines, Sequence):
        head_rows = list(
            itertools.islice(_iter_logical_csv_rows(lines, delimiter), max_logical_rows)
        )
        return head_rows, lines

    buf: list[str] = []

    def _recording_iter() -> Iterator[str]:
        for ln in lines:
            buf.append(ln)
            yield ln
            if len(buf) >= max_physical_lines:
                return

    head_rows = list(
        itertools.islice(_iter_logical_csv_rows(_recording_iter(), delimiter), max_logical_rows)
    )
    return head_rows, itertools.chain(buf, lines)


def _row_looks_like_ballot_data(row: Sequence[str]) -> bool:
    """Return True when a row looks like ballot-level data (digits/0-1 marks), not a header."""
    non_empty = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in row if _normalize_cell_ws(c)]
    if not non_empty:
        return False
    bin_hits = sum(1 for v in non_empty if v in ("0", "1"))
    if bin_hits >= 2:
        return True
    head_digits = sum(1 for c in row[:8] if _normalize_cell_ws(_unwrap_excel_formula(c)).isdigit())
    if head_digits >= 3:
        return True
    num_hits = sum(1 for v in non_empty if v.isdigit())
    return (num_hits / len(non_empty)) >= 0.50


def _classify_dominion_header_block(
    block: Sequence[Sequence[str]],
    *,
    base_offset: int = 0,
) -> _DominionHeaderSpec | None:
    """Match a 4-row or 5-row Dominion header block in ANY row permutation."""
    n = len(block)
    if n not in (4, 5):
        return None
    meta_candidates = [i for i, r in enumerate(block) if _has_dominion_meta_header_row(r)]
    if not meta_candidates:
        return None
    # Prefer the row with the strongest metadata token count.
    meta_idx = meta_candidates[0]

    rem = [i for i in range(n) if i != meta_idx]
    ver_candidates = [i for i in rem if _row_is_dominion_version(block[i])]
    if ver_candidates:
        version_idx = ver_candidates[0]
    else:
        vl_candidates = [i for i in rem if _row_is_dominion_versionless_banner(block[i])]
        if not vl_candidates:
            return None
        version_idx = vl_candidates[0]
        # Require at least one other row to have >= 3 leading blanks + >= 2 non-empty cells
        # or "vote for=" to prevent false positives on arbitrary CSVs.
        other_rows = [block[i] for i in rem if i != version_idx]
        has_struct = any("vote for=" in " ".join(c.lower() for c in r) for r in other_rows) or any(
            len(r) >= 8
            and not _normalize_cell_ws(r[0])
            and not _normalize_cell_ws(r[1])
            and not _normalize_cell_ws(r[2])
            and sum(1 for c in r if _normalize_cell_ws(c)) >= 2
            for r in other_rows
        )
        if not has_struct:
            return None

    rem2 = [i for i in rem if i != version_idx]
    if len(rem2) < 2:
        return None

    # Never allow a ballot data row inside a 5-row header block (e.g., 4-row SLO/El Dorado/Wood
    # where row 4 is already ballot 1 with digits + 'Vote by Mail' + 0/1 marks!).
    if n == 5:
        if any(_row_looks_like_ballot_data(block[i]) for i in rem2):
            return None

    # Score remaining rows to identify contest_row, choice_row, and optional party_row.
    def _vote_for_hits(r: Sequence[str]) -> int:
        return sum(1 for c in r if "vote for=" in c.lower())

    def _non_empty_after_meta(r: Sequence[str]) -> list[str]:
        return [_normalize_cell_ws(c) for c in r if _normalize_cell_ws(c)]

    def _party_ratio(r: Sequence[str]) -> float:
        vals = _non_empty_after_meta(r)
        if not vals:
            return 0.0
        hits = sum(1 for v in vals if _PARTY_TOKEN_RE.match(v))
        return hits / len(vals)

    def _repeat_ratio(r: Sequence[str]) -> float:
        vals = _non_empty_after_meta(r)
        if len(vals) < 2:
            return 0.0
        return 1.0 - (len(set(vals)) / len(vals))

    # Avoid misclassifying pure data rows as contest/choice rows.
    for idx in rem2:
        vals = _non_empty_after_meta(block[idx])
        if not vals:
            return None
        if all(_SHORT_NUM_OR_BIN_RE.match(v) for v in vals) or _row_looks_like_ballot_data(
            block[idx]
        ):
            return None

    # For 5-row blocks, identify party_row FIRST so repeated short codes ("DEM", "REP", "NON")
    # never steal contest_idx via high repeat_ratio when "vote for=" is absent!
    # Also require a candidate party_row in a 5-row block to have blank leading metadata cells
    # (matching contest_row/choice_row) so Ballot #1 (e.g., "CVR-A,TAB-A,...,X,") is never
    # swallowed as party_row — fall back cleanly to 4-row instead.
    if n == 5:
        meta_lead_end = 0
        for i, cell in enumerate(block[meta_idx][:12]):
            if _normalize_cell_ws(_unwrap_excel_formula(cell)):
                meta_lead_end = i + 1
            else:
                break
        min_blank_lead = min(2, max(1, meta_lead_end))

        def _has_blank_lead(r: Sequence[str]) -> bool:
            lead = r[:min_blank_lead]
            return len(lead) >= min_blank_lead and all(
                not _normalize_cell_ws(_unwrap_excel_formula(c)) for c in lead
            )

        party_candidates = [
            i
            for i in rem2
            if _vote_for_hits(block[i]) == 0
            and _party_ratio(block[i]) >= 0.50
            and _has_blank_lead(block[i])
        ]
        if not party_candidates:
            return None
        party_idx: int | None = max(party_candidates, key=lambda i: (_party_ratio(block[i]), i))
        p_vals = _non_empty_after_meta(block[party_idx])
        if p_vals and any(v.isdigit() for v in p_vals):
            return None
        rem_no_party = [i for i in rem2 if i != party_idx]
        contest_idx = max(
            rem_no_party,
            key=lambda i: (_vote_for_hits(block[i]), _repeat_ratio(block[i]), -i),
        )
        choice_candidates = [i for i in rem_no_party if i != contest_idx]
        if not choice_candidates:
            return None
        choice_idx = choice_candidates[0]
    else:
        party_idx = None
        contest_idx = max(
            rem2,
            key=lambda i: (_vote_for_hits(block[i]), _repeat_ratio(block[i]), -i),
        )
        rem3 = [i for i in rem2 if i != contest_idx]
        choice_idx = rem3[0]

    # Guard against matching a ballot data row as choice_row in a 4-row block.
    if _vote_for_hits(block[contest_idx]) == 0:
        c_non_empty = _non_empty_after_meta(block[contest_idx])
        ch_non_empty = _non_empty_after_meta(block[choice_idx])
        if not c_non_empty or not ch_non_empty:
            return None
        if _party_ratio(block[choice_idx]) > 0.9 and _repeat_ratio(block[choice_idx]) > 0.5:
            # Unlikely to be candidate names if everything is DEM/REP
            return None
        if not any(any(ch.isalpha() for ch in v) for v in c_non_empty):
            return None
        if not any(any(ch.isalpha() for ch in v) for v in ch_non_empty):
            return None

    return _DominionHeaderSpec(
        version_idx=base_offset + version_idx,
        contest_idx=base_offset + contest_idx,
        choice_idx=base_offset + choice_idx,
        party_idx=(base_offset + party_idx) if party_idx is not None else None,
        meta_idx=base_offset + meta_idx,
        header_row_indices=frozenset(base_offset + i for i in range(n)),
        header_end_idx=base_offset + n,
    )


def _extract_dominion_4row_header_block(
    rows: Sequence[Sequence[str]],
    *,
    allow_tail: bool = True,
) -> _DominionHeaderSpec | None:
    """Locate a 4-row or 5-row Dominion header block (any permutation) at head or tail."""
    if len(rows) < 4:
        return None
    # Try leading 5-row block first, then leading 4-row block.
    if len(rows) >= 5:
        spec5 = _classify_dominion_header_block(rows[:5], base_offset=0)
        if spec5 is not None:
            return spec5
    spec4 = _classify_dominion_header_block(rows[:4], base_offset=0)
    if spec4 is not None:
        return spec4
    # Try trailing 5-row FIRST so tail-sorted 5-row Dominion exports preserve their party row,
    # then trailing 4-row (e.g., Chaves NM 2020 General).
    if allow_tail and len(rows) >= 5:
        tail5_off = len(rows) - 5
        spec_t5 = _classify_dominion_header_block(rows[tail5_off:], base_offset=tail5_off)
        if spec_t5 is not None:
            return spec_t5
        tail4_off = len(rows) - 4
        spec_t4 = _classify_dominion_header_block(rows[tail4_off:], base_offset=tail4_off)
        if spec_t4 is not None:
            return spec_t4
    return None


def _meta_cell_as_party(raw_val: str) -> str:
    """Extract a party label from a 4-row Dominion meta row (skipping ColA/ColB placeholders)."""
    s = _normalize_cell_ws(_unwrap_excel_formula(raw_val))
    if not s or _PLACEHOLDER_COL_RE.match(s) or is_cvr_meta_column(s):
        return ""
    return s


def _aggregate_dominion_with_spec(
    parsed_rows: Iterable[list[str]],
    spec: _DominionHeaderSpec,
    header_rows_map: dict[int, list[str]],
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    jurisdiction_name: str,
    election_label: str,
    reconciled_vs_official: bool,
) -> pd.DataFrame:
    """Aggregate Dominion CVR rows given a resolved ``_DominionHeaderSpec``."""
    v_row = [
        _normalize_cell_ws(_unwrap_excel_formula(c)) for c in header_rows_map[spec.version_idx]
    ]
    c_row = [
        _normalize_cell_ws(_unwrap_excel_formula(c)) for c in header_rows_map[spec.contest_idx]
    ]
    ch_row = [
        _normalize_cell_ws(_unwrap_excel_formula(c)) for c in header_rows_map[spec.choice_idx]
    ]
    p_row = (
        [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in header_rows_map[spec.party_idx]]
        if spec.party_idx is not None
        else []
    )
    meta_row = [
        _normalize_cell_ws(_unwrap_excel_formula(c)) for c in header_rows_map[spec.meta_idx]
    ]

    eff_election = election_label or next(
        (c.strip() for c in v_row if c.strip() and not _DOMINION_VERSION_RE.match(c.strip())),
        "",
    )
    meta_norm = [c.strip().lower() for c in meta_row]
    prec_idx = next((i for i, c in enumerate(meta_norm) if "precinct" in c), None)
    btype_idx = next(
        (
            i
            for i, c in enumerate(meta_norm)
            if c in ("ballot type", "ballottype", "countinggroup", "counting group")
        ),
        None,
    )

    metas: list[_DominionColMeta] = []
    width = max(len(c_row), len(ch_row), len(p_row), len(meta_row))
    last_contest = ""
    for i in range(width):
        m_norm = meta_norm[i] if i < len(meta_norm) else ""
        if m_norm and is_cvr_meta_column(m_norm):
            last_contest = ""
            continue
        raw_contest = c_row[i] if i < len(c_row) else ""
        choice = ch_row[i] if i < len(ch_row) else ""
        if not raw_contest or _is_continuation_header(raw_contest):
            if not last_contest or not choice:
                continue
            contest = last_contest
        elif is_cvr_meta_column(raw_contest):
            last_contest = ""
            continue
        else:
            contest = raw_contest
            last_contest = raw_contest
        if p_row:
            party = p_row[i] if i < len(p_row) else ""
        else:
            party = _meta_cell_as_party(meta_row[i]) if i < len(meta_row) else ""
        metas.append(_DominionColMeta(idx=i, contest=contest, choice=choice, party=party))

    raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, str | None]] = Counter()
    rcv_contests: set[str] = {m.contest for m in metas if _RCV_CONTEST_RE.search(m.contest)}
    skip_indices = spec.header_row_indices

    meta_row_norm = [
        _norm_header_key(c.lstrip("\ufeff") if idx == 0 else c) for idx, c in enumerate(meta_row)
    ]
    for row_idx, row in enumerate(parsed_rows):
        if row_idx in skip_indices or not row:
            continue
        prec = (
            _normalize_cell_ws(_unwrap_excel_formula(row[prec_idx]))
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype = (
            _normalize_cell_ws(_unwrap_excel_formula(row[btype_idx]))
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        if _is_repeated_cvr_header_row(
            row, header_norm=meta_row_norm, prec_val=prec, btype_val=btype
        ):
            continue
        ranks_on_ballot: dict[str, set[str]] = defaultdict(set)
        for m in metas:
            if m.idx >= len(row):
                continue
            val = _normalize_cvr_mark_value(row[m.idx])
            low = val.lower()
            if not low or low == "0" or (val.isdigit() and int(val) == 0):
                continue
            ch_low = m.choice.lower()
            is_over = ch_low in _OVERVOTE_TOKENS or low in _OVERVOTE_TOKENS
            is_under = ch_low in _UNDERVOTE_TOKENS or low in _UNDERVOTE_TOKENS
            is_wi = bool(_WRITEIN_RE.search(m.choice) or _WRITEIN_RE.search(val))
            if is_over or is_under:
                key = (
                    prec,
                    btype,
                    m.contest,
                    m.choice or val,
                    m.party,
                    is_over,
                    is_under,
                    is_wi,
                    None,
                )
                raw_counts[key] += 1
            elif val.isdigit() and 0 < int(val) <= 10:
                norm_digit = str(int(val))
                ranks_on_ballot[m.contest].add(norm_digit)
                key = (
                    prec,
                    btype,
                    m.contest,
                    m.choice or val,
                    m.party,
                    False,
                    False,
                    is_wi,
                    norm_digit,
                )
                raw_counts[key] += 1
            elif low in _ACTIVE_MARK_TOKENS:
                key = (prec, btype, m.contest, m.choice or val, m.party, False, False, is_wi, None)
                raw_counts[key] += 1
        for cname, rset in ranks_on_ballot.items():
            if len(rset) >= 2 and not _CUMULATIVE_CONTEST_RE.search(cname):
                rcv_contests.add(cname)

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for (
        prec,
        btype,
        contest,
        choice,
        party,
        is_over,
        is_under,
        is_wi,
        digit_val,
    ), occ in raw_counts.items():
        if digit_val is None:
            counts[(prec, btype, contest, choice, party, is_over, is_under, is_wi)] += occ
        elif contest in rcv_contests:
            eff_btype = f"{btype}|rcv_rank_{digit_val}" if btype else f"rcv_rank_{digit_val}"
            counts[(prec, eff_btype, contest, choice, party, is_over, is_under, is_wi)] += occ
        elif _CUMULATIVE_CONTEST_RE.search(contest):
            counts[(prec, btype, contest, choice, party, is_over, is_under, is_wi)] += occ * int(
                digit_val
            )
        elif digit_val == "1":
            counts[(prec, btype, contest, choice, party, is_over, is_under, is_wi)] += occ
        else:
            # Non-cumulative digit 2..10 without explicit RCV label: still count as 1 vote per mark,
            # never inflate by multiplying by rank value!
            eff_btype = f"{btype}|rcv_rank_{digit_val}" if btype else f"rcv_rank_{digit_val}"
            counts[(prec, eff_btype, contest, choice, party, is_over, is_under, is_wi)] += occ

    return _rows_from_counter(
        counts,
        vendor_format="dominion_csv_4row",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=eff_election,
        reconciled_vs_official=reconciled_vs_official,
    )


def aggregate_dominion_4row_csv(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    delimiter: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Stream-aggregate a Dominion 4-row/5-row CVR CSV (multiline & reordered/tail-safe)."""
    is_seq = isinstance(lines, Sequence)
    if is_seq:
        sample_chunk = [ln[:16_384] for ln in lines[:12] if ln.strip()][:8]
        eff_delim = delimiter or (_detect_delimiter(sample_chunk) if sample_chunk else ",")
    else:
        eff_delim = delimiter or ","

    row_iter = _iter_logical_csv_rows(lines, eff_delim)
    head_rows: list[list[str]] = []
    for _ in range(8):
        try:
            head_rows.append(next(row_iter))
        except StopIteration:
            break
    if len(head_rows) < 4:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    # Re-detect delimiter when streaming iterator wasn't a Sequence.
    if not delimiter and not is_seq and len(head_rows[0]) < 2:
        raw_sample = [",".join(r) for r in head_rows]
        alt_delim = _detect_delimiter(raw_sample)
        if alt_delim != eff_delim:
            eff_delim = alt_delim
            row_iter = _iter_logical_csv_rows(
                itertools.chain([raw_sample[0]], raw_sample[1:], lines),
                eff_delim,
            )
            head_rows = list(itertools.islice(row_iter, 8))

    spec = _extract_dominion_4row_header_block(head_rows, allow_tail=False)
    if spec is not None:
        hdr_map = {i: head_rows[i] for i in spec.header_row_indices}
        return _aggregate_dominion_with_spec(
            itertools.chain(head_rows, row_iter),
            spec,
            hdr_map,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name,
            election_label=election_label,
            reconciled_vs_official=reconciled_vs_official,
        )

    # Leading rows did not carry a Dominion header: check trailing rows (e.g., Chaves 2020
    # alphabetically sorted CSV whose 4/5 Dominion header rows sit at EOF!).
    if is_seq:
        tail_slice = list(lines[-24:])
        tail_rows = list(_iter_logical_csv_rows(tail_slice, eff_delim))
        tail_spec = _extract_dominion_4row_header_block(tail_rows, allow_tail=True)
        if tail_spec is not None:
            hdr_map_local = {i: tail_rows[i] for i in tail_spec.header_row_indices}
            hdr_sigs = {tuple(_normalize_cell_ws(c) for c in r) for r in hdr_map_local.values()}
            shifted_spec = _DominionHeaderSpec(
                version_idx=tail_spec.version_idx,
                contest_idx=tail_spec.contest_idx,
                choice_idx=tail_spec.choice_idx,
                party_idx=tail_spec.party_idx,
                meta_idx=tail_spec.meta_idx,
                header_row_indices=frozenset(),
                header_end_idx=0,
            )
            filtered_rows = (
                r
                for r in itertools.chain(head_rows, row_iter)
                if tuple(_normalize_cell_ws(c) for c in r) not in hdr_sigs
            )
            return _aggregate_dominion_with_spec(
                filtered_rows,
                shifted_spec,
                hdr_map_local,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                jurisdiction_name=jurisdiction_name,
                election_label=election_label,
                reconciled_vs_official=reconciled_vs_official,
            )
    elif is_unlabeled_binary_cvr_rows(head_rows):
        # Streaming iterator with unlabeled binary head: spool to disk (bounded RAM) while
        # tracking the last 24 rows so tail-sorted Dominion exports (Chavez 2020) still recover!
        tail_dq: deque[list[str]] = deque(head_rows, maxlen=24)
        with tempfile.SpooledTemporaryFile(
            max_size=16 * 1024 * 1024, mode="w+", encoding="utf-8", newline=""
        ) as spool:
            writer = csv.writer(spool, delimiter=eff_delim)
            for r in head_rows:
                writer.writerow(r)
            for r in row_iter:
                tail_dq.append(r)
                writer.writerow(r)
            tail_rows = list(tail_dq)
            tail_spec = _extract_dominion_4row_header_block(tail_rows, allow_tail=True)
            if tail_spec is not None:
                hdr_map_local = {i: tail_rows[i] for i in tail_spec.header_row_indices}
                hdr_sigs = {tuple(_normalize_cell_ws(c) for c in r) for r in hdr_map_local.values()}
                shifted_spec = _DominionHeaderSpec(
                    version_idx=tail_spec.version_idx,
                    contest_idx=tail_spec.contest_idx,
                    choice_idx=tail_spec.choice_idx,
                    party_idx=tail_spec.party_idx,
                    meta_idx=tail_spec.meta_idx,
                    header_row_indices=frozenset(),
                    header_end_idx=0,
                )
                spool.seek(0)
                filtered_rows = (
                    r
                    for r in csv.reader(spool, delimiter=eff_delim)
                    if r and tuple(_normalize_cell_ws(c) for c in r) not in hdr_sigs
                )
                return _aggregate_dominion_with_spec(
                    filtered_rows,
                    shifted_spec,
                    hdr_map_local,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    election_label=election_label,
                    reconciled_vs_official=reconciled_vs_official,
                )
        raise ValueError("headerless_unlabeled_binary_cvr")

    if is_unlabeled_binary_cvr_rows(head_rows):
        raise ValueError("headerless_unlabeled_binary_cvr")

    return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))


_CLEARBALLOT_SIDECAR_RE = re.compile(
    r"(?:^|\.|__)(?:parties|precincts|choices|contests)(?:_\d+_?)?\.csv(?:\.(?:gz|bz2))?$",
    re.IGNORECASE,
)
DOMINION_MANIFEST_FILENAMES: tuple[str, ...] = (
    "districtprecinctportionmanifest.json",
    "ballottypecontestmanifest.json",
    "precinctportionmanifest.json",
    "outstackconditionmanifest.json",
    "countinggroupmanifest.json",
    "electioneventmanifest.json",
    "candidatemanifest.json",
    "ballottypemanifest.json",
    "districttypemanifest.json",
    "contestmanifest.json",
    "precinctmanifest.json",
    "tabulatormanifest.json",
    "districtmanifest.json",
    "partymanifest.json",
    "configuration.json",
)


def extract_dominion_manifest_prefix(name: str) -> tuple[str, str] | None:
    """Return ``(stem_prefix, canonical_name)`` for a Dominion manifest/config file, or None.

    Strips directory path, trailing ``.gz``/``.bz2``, lowercases, and rejects macOS AppleDouble
    (``._*``) files. Preserves the dataset prefix before ``__<canonical>`` or ``_<canonical>``
    (returning ``""`` for bare ``<canonical>``).
    """
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    if not base or base.startswith("._"):
        return None
    if base.endswith((".gz", ".bz2")):
        base = base.rsplit(".", 1)[0]
    if not base:
        return None
    if "__" in base:
        prefix, tail = base.rsplit("__", 1)
        if not tail:
            return None
        for canonical in DOMINION_MANIFEST_FILENAMES:
            if tail == canonical:
                return prefix, canonical
            if tail.endswith(f"_{canonical}") and len(tail) > len(canonical) + 1:
                inner_prefix = tail[: -(len(canonical) + 1)]
                return f"{prefix}__{inner_prefix}" if prefix else inner_prefix, canonical
        return None
    for canonical in DOMINION_MANIFEST_FILENAMES:
        if base == canonical:
            return "", canonical
        if base.endswith(f"_{canonical}") and len(base) > len(canonical) + 1:
            return base[: -(len(canonical) + 1)], canonical
    return None


def extract_dominion_manifest_name(name: str) -> str | None:
    """Return canonical lowercased Dominion manifest/config filename, or None."""
    parsed = extract_dominion_manifest_prefix(name)
    return parsed[1] if parsed is not None else None


def is_clearballot_sidecar_member(name: str) -> bool:
    """Return True for ClearBallot lookup sidecar CSVs (parties, precincts, choices, contests)."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return bool(base and _CLEARBALLOT_SIDECAR_RE.search(base))


def is_dominion_manifest_or_config_key(name: str) -> bool:
    """Return True for standalone Dominion ``*Manifest.json(.gz)`` or ``Configuration.json``."""
    return extract_dominion_manifest_name(name) is not None


_CONTINUATION_HEADER_RE = re.compile(
    r"^(?:unnamed(?::\s*|\s+|_)?\d*|column\s*\d+)$",
    re.IGNORECASE,
)
_DOMINION_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+\.\d+$")
_CVR_LOOKUP_MEMBER_RE = re.compile(
    r"(?:candidacy[\s_]?id[\s_]?to[\s_]?name|candidate[\s_]?id[\s_]?to[\s_]?name|"
    r"lookup[\s_]?table|id[\s_]?mapping)[^/]*\.(?:xlsx|xls|xlsm|csv|tsv|json)$",
    re.IGNORECASE,
)


def _is_continuation_header(raw_header: str) -> bool:
    """Return True for blank, ``Unnamed:*``, or ``ColumnN`` multi-seat continuation headers."""
    cleaned = (raw_header or "").strip()
    if not cleaned:
        return True
    return bool(_CONTINUATION_HEADER_RE.match(cleaned))


def is_cvr_lookup_member(name: str) -> bool:
    """Return True when an archive member is a candidate ID lookup table, not ballot rows."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not base:
        return False
    return bool(_CVR_LOOKUP_MEMBER_RE.search(base))


def _normalize_lookup_id(val: str) -> str:
    cleaned = (val or "").strip()
    if re.fullmatch(r"\d+\.0+", cleaned):
        return cleaned.split(".", 1)[0]
    return cleaned


def _lookup_from_json_obj(doc: Any) -> dict[str, str]:
    """Extract a ``CandidacyID -> CandidateName`` map from a JSON dict or list."""
    if isinstance(doc, dict):
        if isinstance(doc.get("List"), list):
            return _lookup_from_json_obj(doc["List"])
        direct: dict[str, str] = {}
        for k, v in doc.items():
            cid = _normalize_lookup_id(str(k))
            if isinstance(v, str) and cid and v.strip():
                direct[cid] = v.strip()
            elif isinstance(v, dict):
                name = str(
                    v.get("DefaultBallotName")
                    or v.get("BallotName")
                    or v.get("CandidateName")
                    or v.get("DisplayName")
                    or v.get("Name")
                    or ""
                ).strip()
                if cid and name:
                    direct[cid] = name
        return direct
    if isinstance(doc, list):
        items = [it for it in doc if isinstance(it, dict)]
        if not items:
            return {}
        return load_candidacy_id_lookup(pd.DataFrame(items))
    return {}


def load_candidacy_id_lookup(source: Path | bytes | bytearray | pd.DataFrame) -> dict[str, str]:
    """Load a ``CandidacyID -> CandidateName`` lookup from XLSX, CSV/TSV, JSON, or DataFrame."""
    df: pd.DataFrame | None = None
    if isinstance(source, pd.DataFrame):
        df = source.copy()
    elif isinstance(source, Path):
        suf = source.suffix.lower()
        if suf in (".xlsx", ".xls", ".xlsm", ".xlsb", ".ods"):
            df = read_excel_calamine(source, dtype=str)
        elif suf == ".json":
            doc = json.loads(decode_text_bytes(source.read_bytes()))
            return _lookup_from_json_obj(doc)
        else:
            text = decode_text_bytes(source.read_bytes())
            lines = [ln for ln in text.splitlines() if ln.strip()]
            if not lines:
                return {}
            delim = _detect_delimiter(lines)
            df = pd.read_csv(io.StringIO(text), sep=delim, dtype=str, keep_default_na=False)
    elif isinstance(source, (bytes, bytearray)):
        raw = bytes(source)
        if raw[:4] == b"PK\x03\x04" or raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            suffix = ".xls" if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" else ".xlsx"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
                tf.write(raw)
                tmp_path = Path(tf.name)
            try:
                df = read_excel_calamine(tmp_path, dtype=str)
            finally:
                tmp_path.unlink(missing_ok=True)
        elif raw.lstrip().startswith((b"{", b"[")):
            doc = json.loads(decode_text_bytes(raw))
            return _lookup_from_json_obj(doc)
        else:
            text = decode_text_bytes(raw)
            lines = [ln for ln in text.splitlines() if ln.strip()]
            if not lines:
                return {}
            delim = _detect_delimiter(lines)
            df = pd.read_csv(io.StringIO(text), sep=delim, dtype=str, keep_default_na=False)
    if df is None or df.empty or len(df.columns) < 2:
        return {}

    norm_cols = {re.sub(r"[^a-z0-9]+", "", str(c).strip().lower()): c for c in df.columns}
    id_col = next(
        (
            norm_cols[k]
            for k in ("candidacyid", "candidateid", "selectionid", "id")
            if k in norm_cols
        ),
        df.columns[0],
    )
    name_col = next(
        (
            norm_cols[k]
            for k in (
                "defaultballotname",
                "ballotname",
                "candidatename",
                "displayname",
                "name",
            )
            if k in norm_cols and norm_cols[k] != id_col
        ),
        next((c for c in df.columns if c != id_col), df.columns[1]),
    )

    lookup: dict[str, str] = {}
    for raw_id, raw_name in zip(df[id_col].fillna(""), df[name_col].fillna(""), strict=False):
        cid = _normalize_lookup_id(str(raw_id))
        cname = str(raw_name).strip()
        if cid and cname:
            lookup[cid] = cname
    return lookup


def apply_candidacy_id_lookup(df: pd.DataFrame, lookup: dict[str, str]) -> pd.DataFrame:
    """Map numeric ``selection_name`` candidacy IDs to real candidate names when present."""
    if df.empty or not lookup or "selection_name" not in df.columns:
        return df
    norm_lookup: dict[str, str] = {}
    for raw_k, raw_v in lookup.items():
        nk = _normalize_lookup_id(str(raw_k))
        if nk:
            norm_lookup[nk] = raw_v
            if nk.isdigit():
                norm_lookup.setdefault(nk.lstrip("0") or "0", raw_v)

    def _resolve(val: Any) -> str:
        s = str(val)
        nk = _normalize_lookup_id(s)
        if nk in norm_lookup:
            return norm_lookup[nk]
        if nk.isdigit():
            stripped = nk.lstrip("0") or "0"
            if stripped in norm_lookup:
                return norm_lookup[stripped]
        return s

    out = df.copy()
    mapped = out["selection_name"].map(_resolve)
    out["selection_name"] = mapped
    if "is_writein" in out.columns:
        out["is_writein"] = out["is_writein"].astype(bool) | mapped.map(
            lambda v: bool(_WRITEIN_RE.search(str(v)))
        )
    return out


def _extract_clearballot_1row_col(col_name: str) -> tuple[str, str, str, str] | None:
    """Parse ``Choice_<id>:<Contest>[:<rank>][:Vote For k]:<Selection>[:<Party>]``.

    Anchors on ``Vote For k`` / ``Number of Winners k`` when present so colons inside contest
    or candidate names never shift fields, accepts only strict uppercase party codes, and rejects
    pure-binary ``"0"``/``"1"`` as ``selection_name``.
    """
    raw = _normalize_cell_ws(col_name)
    if not _CLEARBALLOT_CHOICE_RE.match(raw):
        return None
    parts = [p.strip() for p in raw.split(":")]
    if len(parts) < 3:
        return None
    body = [p for p in parts[1:] if p]
    if len(body) < 2:
        return None

    vf_idx = next((i for i, p in enumerate(body) if _CLEARBALLOT_VOTE_FOR_RE.match(p)), None)
    rank_str = ""
    if vf_idx is not None and vf_idx >= 1:
        contest_parts = body[:vf_idx]
        if len(contest_parts) >= 2 and contest_parts[-1].isdigit():
            rank_str = str(int(contest_parts[-1]))
            contest_parts = contest_parts[:-1]
        contest = ": ".join(contest_parts).strip()
        rest = body[vf_idx + 1 :]
    else:
        contest = body[0]
        rest = body[1:]
        if rest and rest[0].isdigit() and len(rest) >= 2:
            rank_str = str(int(rest[0]))
            rest = rest[1:]

    if not contest or not rest:
        return None

    party = ""
    if (
        len(rest) >= 2
        and _PARTY_TOKEN_RE.match(rest[-1])
        and rest[-1] not in _NON_PARTY_UPPER_TOKENS
    ):
        party = rest[-1]
        selection = ": ".join(rest[:-1]).strip()
    else:
        selection = ": ".join(rest).strip()
    if not selection or selection in ("0", "1") or _CLEARBALLOT_VOTE_FOR_RE.match(selection):
        return None
    return (contest, selection, party, rank_str)


def is_clearballot_1row_header(header: Sequence[str]) -> bool:
    """Return True when a CSV header carries ClearBallot ``Choice_<id>:...`` columns."""
    return any(_CLEARBALLOT_CHOICE_RE.match(_normalize_cell_ws(c)) for c in header)


def aggregate_clearballot_1row_csv(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    delimiter: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Aggregate 1-row colon-encoded ClearBallot wide CSVs (incl. RCV like Portland D1)."""
    is_seq = isinstance(lines, Sequence)
    if is_seq:
        sample_chunk = [ln[:16_384] for ln in lines[:8] if ln.strip()][:6]
        eff_delim = delimiter or (_detect_delimiter(sample_chunk) if sample_chunk else ",")
    else:
        eff_delim = delimiter or ","

    row_iter = _iter_logical_csv_rows(lines, eff_delim)
    try:
        header_raw = next(row_iter)
    except StopIteration:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    header = _strip_header_bom(header_raw)
    norm_keys = [_norm_header_key(c) for c in header]

    prec_idx = next(
        (i for i, k in enumerate(norm_keys) if k == "precinctstylename"),
        next((i for i, k in enumerate(norm_keys) if k in ("precinct", "precinctid")), None),
    )
    btype_idx = next(
        (i for i, k in enumerate(norm_keys) if k in ("ballotstyleid", "ballotstyle")),
        next(
            (i for i, k in enumerate(norm_keys) if k in ("ballottype", "countinggroup")),
            None,
        ),
    )

    choice_cols: list[tuple[int, str, str, str, str]] = []
    for i, col in enumerate(header):
        parsed = _extract_clearballot_1row_col(col)
        if parsed is None:
            continue
        contest, sel, party, rank_str = parsed
        if is_cvr_meta_column(contest):
            continue
        choice_cols.append((i, contest, sel, party, rank_str))

    if not choice_cols:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for row in row_iter:
        prec = (
            _normalize_cell_ws(_unwrap_excel_formula(row[prec_idx]))
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype = (
            _normalize_cell_ws(_unwrap_excel_formula(row[btype_idx]))
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        if _is_repeated_cvr_header_row(row, header_norm=norm_keys, prec_val=prec, btype_val=btype):
            continue
        for i, contest, sel, party, rank_str in choice_cols:
            if i >= len(row):
                continue
            val = _normalize_cvr_mark_value(row[i])
            low = val.lower()
            if not low or low == "0" or (val.isdigit() and int(val) == 0):
                continue
            eff_rank = rank_str
            is_active = low in _ACTIVE_MARK_TOKENS
            if not is_active and val.isdigit() and 0 < int(val) <= 10:
                eff_rank = eff_rank or str(int(val))
                is_active = True
            if not is_active:
                continue
            sel_low = sel.lower()
            is_over = sel_low in _OVERVOTE_TOKENS
            is_under = sel_low in _UNDERVOTE_TOKENS
            is_wi = bool(_WRITEIN_RE.search(sel))
            eff_sel = "OVERVOTE" if is_over else ("UNDERVOTE" if is_under else sel)
            eff_btype = (
                (f"{btype}|rcv_rank_{eff_rank}" if btype else f"rcv_rank_{eff_rank}")
                if eff_rank
                else btype
            )
            counts[(prec, eff_btype, contest, eff_sel, party, is_over, is_under, is_wi)] += 1

    return _rows_from_counter(
        counts,
        vendor_format="clearballot_csv",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


_CLEARBALLOT_2ROW_META_KEYS: frozenset[str] = frozenset(
    {
        "rownumber",
        "boxid",
        "boxposition",
        "ballotid",
        "precinctid",
        "ballotstyleid",
        "precinctstylename",
        "scancomputername",
        "status",
        "remade",
        "cvrnumber",
        "batchid",
        "recordid",
        "countinggroup",
        "precinct",
        "precinctportion",
        "ballottype",
        "tabulatornum",
        "imprintedid",
    }
)


def is_clearballot_2row_header_rows(rows: Sequence[Sequence[str]]) -> bool:
    """Detect 2-row binary wide CVR matrices (HI 2024 mirror, Douglas/Coos OR ClearBallot)."""
    if len(rows) < 3:
        return False
    r0 = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in rows[0]]
    r1 = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in rows[1]]
    width = max(len(r0), len(r1))
    if width < 6:
        return False

    # Count leading metadata columns named in EITHER row 0 (HI style) OR row 1 (OR ClearBallot).
    meta_end = 0
    meta_hits = 0
    for i in range(min(width, 20)):
        k0 = _norm_header_key(r0[i]) if i < len(r0) else ""
        k1 = _norm_header_key(r1[i]) if i < len(r1) else ""
        if k1 in _CLEARBALLOT_2ROW_META_KEYS or k0 in _CLEARBALLOT_2ROW_META_KEYS:
            meta_hits += 1
            meta_end = i + 1
        elif not k0 and not k1:
            continue
        else:
            break
    if meta_hits < 3 or meta_end >= width:
        return False

    # Require non-empty contest name(s) in row 0 and candidate/selection names in row 1 after meta
    # (allows valid single-contest 2-row exports where row 0 has 1 non-blank contest header).
    contest_vals = [r0[i] for i in range(meta_end, len(r0)) if r0[i]]
    choice_vals = [r1[i] for i in range(meta_end, len(r1)) if r1[i]]
    if len(contest_vals) < 1 or len(choice_vals) < 2:
        return False
    if not any(any(ch.isalpha() for ch in v) for v in contest_vals):
        return False
    if not any(any(ch.isalpha() for ch in v) for v in choice_vals):
        return False
    if r0[meta_end : meta_end + 4] == r1[meta_end : meta_end + 4]:
        return False

    # Verify data rows 2+ contain ONLY binary/empty marks in contest columns (never tallies!).
    checked_marks = 0
    for data_row in rows[2:8]:
        for i in range(meta_end, min(len(data_row), width)):
            val = _normalize_cvr_mark_value(data_row[i]).lower()
            if not val:
                continue
            checked_marks += 1
            if val not in ("0", "1", "true", "false", "yes", "no", "y", "n", "x"):
                return False
    return checked_marks > 0


def aggregate_clearballot_2row_csv(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    delimiter: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Aggregate 2-row binary matrix CVR CSVs (HI 2024 statewide mirror, Douglas/Coos OR)."""
    is_seq = isinstance(lines, Sequence)
    if is_seq:
        sample_chunk = [ln[:16_384] for ln in lines[:8] if ln.strip()][:6]
        eff_delim = delimiter or (_detect_delimiter(sample_chunk) if sample_chunk else ",")
    else:
        eff_delim = delimiter or ","

    row_iter = _iter_logical_csv_rows(lines, eff_delim)
    head_rows = list(itertools.islice(row_iter, 6))
    if not is_clearballot_2row_header_rows(head_rows):
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    r0 = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in head_rows[0]]
    r1 = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in head_rows[1]]
    width = max(len(r0), len(r1))

    # Resolve metadata header names from either row 1 (OR ClearBallot) or row 0 (HI),
    # aligning leading blank-column skipping with is_clearballot_2row_header_rows.
    meta_cols: dict[int, str] = {}
    first_choice_idx = width
    meta_hits = 0
    for i in range(width):
        k1 = _norm_header_key(r1[i]) if i < len(r1) else ""
        k0 = _norm_header_key(r0[i]) if i < len(r0) else ""
        if k1 in _CLEARBALLOT_2ROW_META_KEYS and (i >= len(r0) or not r0[i]):
            meta_cols[i] = k1
            meta_hits += 1
        elif k0 in _CLEARBALLOT_2ROW_META_KEYS and (i >= len(r1) or not r1[i]):
            meta_cols[i] = k0
            meta_hits += 1
        elif k1 in _CLEARBALLOT_2ROW_META_KEYS and k0 in _CLEARBALLOT_2ROW_META_KEYS:
            meta_cols[i] = k1
            meta_hits += 1
        elif not k0 and not k1:
            continue
        else:
            first_choice_idx = i
            break
    if meta_hits < 3:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    prec_idx = next(
        (i for i, k in meta_cols.items() if k in ("precinctstylename", "precinct")),
        next((i for i, k in meta_cols.items() if k in ("precinctid", "precinctportion")), None),
    )
    btype_idx = next(
        (i for i, k in meta_cols.items() if k in ("ballotstyleid", "countinggroup", "ballottype")),
        None,
    )

    # Forward-fill contest names from row 0 ONLY over columns that have non-metadata
    # candidate/selection names in row 1. Exempt OVERVOTE/UNDERVOTE tokens so they are never
    # treated as metadata columns or allowed to clear last_contest for trailing choices!
    _special_vote_tokens = _OVERVOTE_TOKENS | _UNDERVOTE_TOKENS
    col_specs: list[tuple[int, str, str]] = []
    last_contest = ""
    for i in range(first_choice_idx, width):
        raw_contest = r0[i] if i < len(r0) else ""
        raw_choice = r1[i] if i < len(r1) else ""
        k0 = _norm_header_key(raw_contest) if raw_contest else ""
        k1 = _norm_header_key(raw_choice) if raw_choice else ""
        is_special_choice = bool(raw_choice and raw_choice.strip().lower() in _special_vote_tokens)
        if i in meta_cols:
            last_contest = ""
            continue
        if (
            raw_choice
            and not is_special_choice
            and is_cvr_meta_column(raw_choice)
            and not raw_contest
        ):
            last_contest = ""
            continue
        if (
            raw_contest
            and not raw_choice
            and (k0 in _CLEARBALLOT_2ROW_META_KEYS or is_cvr_meta_column(raw_contest))
        ):
            last_contest = ""
            continue
        if not raw_choice:
            if k1 in _CLEARBALLOT_2ROW_META_KEYS:
                last_contest = ""
            continue
        if raw_contest and not _is_continuation_header(raw_contest):
            if is_cvr_meta_column(raw_contest):
                last_contest = ""
                continue
            last_contest = raw_contest
        if not last_contest:
            continue
        col_specs.append((i, last_contest, raw_choice))

    if not col_specs:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    header_norm_2r = [
        _norm_header_key(c.lstrip("\ufeff") if idx == 0 else c) for idx, c in enumerate(r1)
    ]
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for row in itertools.chain(head_rows[2:], row_iter):
        prec = (
            _normalize_cell_ws(_unwrap_excel_formula(row[prec_idx]))
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype = (
            _normalize_cell_ws(_unwrap_excel_formula(row[btype_idx]))
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        if _is_repeated_cvr_header_row(
            row, header_norm=header_norm_2r, prec_val=prec, btype_val=btype
        ):
            continue
        for i, contest, sel in col_specs:
            if i >= len(row):
                continue
            val = _normalize_cvr_mark_value(row[i]).lower()
            if not val or val == "0" or val not in _ACTIVE_MARK_TOKENS:
                continue
            sel_low = sel.lower()
            is_over = sel_low in _OVERVOTE_TOKENS
            is_under = sel_low in _UNDERVOTE_TOKENS
            is_wi = bool(_WRITEIN_RE.search(sel))
            eff_sel = "OVERVOTE" if is_over else ("UNDERVOTE" if is_under else sel)
            counts[(prec, btype, contest, eff_sel, "", is_over, is_under, is_wi)] += 1

    return _rows_from_counter(
        counts,
        vendor_format="clearballot_2row_csv",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


def is_dominion_long_header(header: Sequence[str]) -> bool:
    """Detect long-format Dominion/tidy ballot-row CSVs (AlpenaCVRX, Chippewah, Denton TX)."""
    norm_keys = {_norm_header_key(c) for c in header if _normalize_cell_ws(c)}
    if not norm_keys:
        return False
    # Exclude adjudication activity logs and pre-aggregated ENR/summary count tables!
    if norm_keys & {
        "adjudicationtype",
        "adjudicationcount",
        "rowtype",
        "votes",
        "votecount",
        "totalvotes",
        "total",
        "ballotscast",
        "percentage",
        "percent",
    }:
        return False
    has_contest = bool(norm_keys & {"contest", "contestname", "race", "racename"})
    has_choice = bool(
        norm_keys & {"candidate", "candidatename", "choice", "choicename", "selection"}
    )
    has_indicator = bool(
        norm_keys
        & {
            "isvote",
            "undervote",
            "undervotes",
            "overvote",
            "overvotes",
            "iscurrent",
            "cvrnumber",
            "recordid",
            "markdensity",
            "cid",
            "deviceserial",
            "devicetype",
            "votingtype",
        }
    )
    return has_contest and has_choice and has_indicator


def _truthy_count(raw_val: str) -> int:
    s = _normalize_cell_ws(_unwrap_excel_formula(raw_val))
    low = s.lower()
    if not low or low in _FALSY_VOTE_TOKENS:
        return 0
    if low in _TRUTHY_VOTE_TOKENS:
        return 1
    if s.isdigit():
        return int(s)
    return 0


def aggregate_dominion_long_csv(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    delimiter: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Stream-aggregate long-format Dominion ballot-row CSVs (AlpenaCVRX, Chippewah, etc.)."""
    is_seq = isinstance(lines, Sequence)
    if is_seq:
        sample_chunk = [ln[:16_384] for ln in lines[:8] if ln.strip()][:6]
        eff_delim = delimiter or (_detect_delimiter(sample_chunk) if sample_chunk else ",")
    else:
        eff_delim = delimiter or ","

    row_iter = _iter_logical_csv_rows(lines, eff_delim)
    try:
        header_raw = next(row_iter)
    except StopIteration:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    header = _strip_header_bom(header_raw)
    if not is_dominion_long_header(header):
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    header_norm = [_norm_header_key(c) for c in header]
    norm_map = {k: i for i, k in enumerate(header_norm)}

    def _find(*names: str) -> int | None:
        return next((norm_map[n] for n in names if n in norm_map), None)

    c_idx = _find("contest", "contestname", "race", "racename")
    cand_idx = _find("candidate", "candidatename", "choice", "choicename", "selection")
    party_idx = _find("party", "partyname")
    prec_idx = _find(
        "precinctportion",
        "precinctname",
        "precinct",
        "precinctportionid",
        "tabulatorname",
    )
    btype_idx = _find(
        "countinggroup",
        "ballottype",
        "ballotstyle",
        "ballottypeid",
        "sessiontype",
        "votingtype",
    )
    is_cur_idx = _find("iscurrent")
    over_idx = _find("overvotes", "overvote")
    under_idx = _find("undervotes", "undervote")
    is_vote_idx = _find("isvote")
    is_wi_idx = _find("iswritein", "writein")

    if c_idx is None or cand_idx is None:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for row in row_iter:
        if is_cur_idx is not None and is_cur_idx < len(row):
            if _unwrap_excel_formula(row[is_cur_idx]).strip().lower() in ("0", "false", "no", "n"):
                continue
        contest = _normalize_cell_ws(_unwrap_excel_formula(row[c_idx])) if c_idx < len(row) else ""
        if not contest or is_cvr_meta_column(contest):
            continue
        prec = (
            _normalize_cell_ws(_unwrap_excel_formula(row[prec_idx]))
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype = (
            _normalize_cell_ws(_unwrap_excel_formula(row[btype_idx]))
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        if _is_repeated_cvr_header_row(
            row, header_norm=header_norm, prec_val=prec, btype_val=btype, contest_val=contest
        ):
            continue
        party = (
            _normalize_cell_ws(_unwrap_excel_formula(row[party_idx]))
            if party_idx is not None and party_idx < len(row)
            else ""
        )
        n_over = _truthy_count(row[over_idx]) if over_idx is not None and over_idx < len(row) else 0
        n_under = (
            _truthy_count(row[under_idx]) if under_idx is not None and under_idx < len(row) else 0
        )
        is_vote_val = (
            _unwrap_excel_formula(row[is_vote_idx]).strip().lower()
            if is_vote_idx is not None and is_vote_idx < len(row)
            else ""
        )
        cand = (
            _normalize_cell_ws(_unwrap_excel_formula(row[cand_idx])) if cand_idx < len(row) else ""
        )
        if n_over > 0:
            counts[(prec, btype, contest, "OVERVOTE", party, True, False, False)] += n_over
            if not (cand and is_vote_val in _TRUTHY_VOTE_TOKENS):
                continue
        if n_under > 0:
            counts[(prec, btype, contest, "UNDERVOTE", party, False, True, False)] += n_under
            if not (cand and is_vote_val in _TRUTHY_VOTE_TOKENS):
                continue
        if is_vote_idx is not None and is_vote_idx < len(row):
            if is_vote_val in _FALSY_VOTE_TOKENS:
                continue
        if not cand:
            continue
        cand_low = cand.lower()
        is_over = cand_low in _OVERVOTE_TOKENS
        is_under = cand_low in _UNDERVOTE_TOKENS
        flag_wi = (
            is_wi_idx is not None
            and is_wi_idx < len(row)
            and row[is_wi_idx].strip().lower() in _TRUTHY_VOTE_TOKENS
        )
        is_wi = flag_wi or bool(_WRITEIN_RE.search(cand))
        eff_cand = "OVERVOTE" if is_over else ("UNDERVOTE" if is_under else cand)
        counts[(prec, btype, contest, eff_cand, party, is_over, is_under, is_wi)] += 1

    return _rows_from_counter(
        counts,
        vendor_format="dominion_long_csv",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


_TIDY_LONG_EXCLUDED_KEYS: frozenset[str] = frozenset(
    {
        "adjudicationtype",
        "adjudicationcount",
        "rowtype",
        "percentage",
        "percent",
        "linenumber",
        "precinctsreporting",
        "precinctsparticipating",
        "votecount",
        "totalvotes",
        "ballotscast",
    }
)
_TIDY_LONG_CONTEXT_KEYS: frozenset[str] = frozenset(
    {
        "county",
        "countyname",
        "precinct",
        "precinctname",
        "precinctportion",
        "ballottype",
        "ballotstyle",
        "countinggroup",
        "votingtype",
        "ballots",
        "votes",
        "rank",
        "party",
        "partyname",
        "cvr",
        "cvrnumber",
        "ballotid",
        "batch",
        "tabulator",
        "imprintedid",
        "auditnumber",
        "choiceid",
        "contestid",
    }
)


def is_tidy_long_cvr_header(header: Sequence[str]) -> bool:
    """Detect tidy long-format CVR tables (e.g. Fort Collins ``{county, contest, choice}``)."""
    norm_keys = {_norm_header_key(c) for c in header if _normalize_cell_ws(c)}
    if not norm_keys:
        return False
    if norm_keys & _TIDY_LONG_EXCLUDED_KEYS:
        return False
    has_contest = bool(norm_keys & {"contest", "contestname", "race", "racename"})
    has_choice = bool(
        norm_keys
        & {"candidate", "candidatename", "choice", "choicename", "selection", "selectionname"}
    )
    if not (has_contest and has_choice):
        return False
    return bool(norm_keys & _TIDY_LONG_CONTEXT_KEYS) or len(norm_keys) <= 8


def _aggregate_tidy_long_rows(
    header: Sequence[str],
    rows: Iterable[list[str]],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    clean_hdr = _strip_header_bom(header)
    header_norm = [_norm_header_key(c) for c in clean_hdr]
    norm_map = {k: i for i, k in enumerate(header_norm)}

    def _find(*names: str) -> int | None:
        return next((norm_map[n] for n in names if n in norm_map), None)

    c_idx = _find("contest", "contestname", "race", "racename")
    cand_idx = _find(
        "candidate", "candidatename", "choice", "choicename", "selection", "selectionname"
    )
    if c_idx is None or cand_idx is None:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    party_idx = _find("party", "partyname")
    prec_idx = _find("precinctportion", "precinctname", "precinct", "precinctid")
    county_idx = _find("countyname", "county")
    btype_idx = _find("countinggroup", "ballottype", "ballotstyle", "sessiontype", "votingtype")
    rank_idx = _find("rank", "rcvrank")
    weight_idx = _find("votes", "ballots")
    is_wi_idx = _find("iswritein", "writein")

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for row in rows:
        contest = _normalize_cell_ws(_unwrap_excel_formula(row[c_idx])) if c_idx < len(row) else ""
        if not contest or is_cvr_meta_column(contest):
            continue
        prec_probe = (
            _normalize_cell_ws(_unwrap_excel_formula(row[prec_idx]))
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype_probe = (
            _normalize_cell_ws(_unwrap_excel_formula(row[btype_idx]))
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        if _is_repeated_cvr_header_row(
            row,
            header_norm=header_norm,
            prec_val=prec_probe,
            btype_val=btype_probe,
            contest_val=contest,
        ):
            continue
        cand = (
            _normalize_cell_ws(_unwrap_excel_formula(row[cand_idx])) if cand_idx < len(row) else ""
        )
        if not cand:
            continue
        weight = 1
        if weight_idx is not None and weight_idx < len(row):
            raw_w = _normalize_cell_ws(_unwrap_excel_formula(row[weight_idx])).replace(",", "")
            if not raw_w:
                continue
            weight = _parse_nonneg_int(raw_w)
            if weight <= 0:
                continue
        prec = (
            _normalize_cell_ws(_unwrap_excel_formula(row[prec_idx]))
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        if not prec and county_idx is not None and county_idx < len(row):
            prec = _normalize_cell_ws(_unwrap_excel_formula(row[county_idx]))
        btype = (
            _normalize_cell_ws(_unwrap_excel_formula(row[btype_idx]))
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        if rank_idx is not None and rank_idx < len(row):
            r_val = _parse_nonneg_int(_unwrap_excel_formula(row[rank_idx]))
            if r_val > 0:
                btype = f"{btype}|rcv_rank_{r_val}" if btype else f"rcv_rank_{r_val}"
        party = (
            _normalize_cell_ws(_unwrap_excel_formula(row[party_idx]))
            if party_idx is not None and party_idx < len(row)
            else ""
        )
        cand_low = cand.lower()
        is_over = cand_low in _OVERVOTE_TOKENS
        is_under = cand_low in _UNDERVOTE_TOKENS
        flag_wi = (
            is_wi_idx is not None
            and is_wi_idx < len(row)
            and _unwrap_excel_formula(row[is_wi_idx]).strip().lower() in _TRUTHY_VOTE_TOKENS
        )
        is_wi = flag_wi or bool(_WRITEIN_RE.search(cand))
        eff_cand = "OVERVOTE" if is_over else ("UNDERVOTE" if is_under else cand)
        counts[(prec, btype, contest, eff_cand, party, is_over, is_under, is_wi)] += weight

    return _rows_from_counter(
        counts,
        vendor_format="tidy_long_cvr_csv",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


def aggregate_tidy_long_cvr_csv(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    delimiter: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Aggregate tidy long-format CVR CSVs (e.g., Fort Collins ``county, contest, choice``)."""
    is_seq = isinstance(lines, Sequence)
    if is_seq:
        sample_chunk = [ln[:16_384] for ln in lines[:8] if ln.strip()][:6]
        eff_delim = delimiter or (_detect_delimiter(sample_chunk) if sample_chunk else ",")
    else:
        eff_delim = delimiter or ","

    row_iter = _iter_logical_csv_rows(lines, eff_delim)
    try:
        header_raw = next(row_iter)
    except StopIteration:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    header = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in header_raw]
    if not is_tidy_long_cvr_header(header):
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    return _aggregate_tidy_long_rows(
        header,
        row_iter,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


def _clean_hart_tx_label(raw: str) -> str:
    """Clean single ``|`` line-wrap pipes inside Hart/TX labels while keeping ``||`` intact."""
    s = _normalize_cell_ws(raw)
    s = re.sub(r"(?<!\|)\|(?!\|)", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def is_hart_tx_5col_headerless_rows(rows: Sequence[Sequence[str]]) -> bool:
    """Detect headerless 5-col Hart/TX ballot-choice CSVs (McLennan, Montgomery TX)."""
    if not rows:
        return False
    hits = 0
    for r in rows[:8]:
        if len(r) >= 5 and _TX_TS_RE.match(r[3].strip()) and _TX_PAGE_RE.match(r[4].strip()):
            hits += 1
    return hits >= min(2, len(rows[:8])) and hits >= 1


def aggregate_hart_tx_5col_csv(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    delimiter: str = ",",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Aggregate headerless 5-col Hart/TX ballot-choice long CSVs (McLennan, Montgomery)."""
    eff_delim = delimiter or ","
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for row in _iter_logical_csv_rows(lines, eff_delim):
        if len(row) < 5:
            continue
        ts_val = row[3].strip()
        pg_val = row[4].strip()
        if not (_TX_TS_RE.match(ts_val) and _TX_PAGE_RE.match(pg_val)):
            continue
        contest = _clean_hart_tx_label(row[0])
        if (
            not contest
            or _TX_TS_RE.match(contest)
            or _TX_PAGE_RE.match(contest)
            or is_cvr_meta_column(contest)
        ):
            continue
        sel_raw = _clean_hart_tx_label(row[1])
        extra = _clean_hart_tx_label(row[2])
        if not sel_raw and not extra:
            continue
        if not sel_raw and extra:
            sel_raw = f"Write-in: {extra}"
        elif extra and _WRITEIN_RE.search(sel_raw) and extra.lower() not in sel_raw.lower():
            sel_raw = f"{sel_raw}: {extra}"
        sel_low = sel_raw.lower()
        is_under = sel_low in _UNDERVOTE_TOKENS or sel_low in ("no selection", "no choice")
        is_over = sel_low in _OVERVOTE_TOKENS
        is_wi = bool(_WRITEIN_RE.search(sel_raw) or _WRITEIN_RE.search(extra))
        eff_sel = "UNDERVOTE" if is_under else ("OVERVOTE" if is_over else sel_raw)
        counts[("", "", contest, eff_sel, "", is_over, is_under, is_wi)] += 1

    return _rows_from_counter(
        counts,
        vendor_format="hart_tx_5col_csv",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


_SUMMARY_BALLOT_ID_TOKENS = frozenset(
    {
        "castvoterecord",
        "cvrnumber",
        "ballotid",
        "tabulator",
        "tabulatornum",
        "batchid",
        "recordid",
    }
)
_PRECINCT_MATRIX_BALLOT_ID_TOKENS = _SUMMARY_BALLOT_ID_TOKENS | frozenset(
    {
        "imprintedid",
        "rownumber",
        "boxid",
    }
)
_CALLTHEMAP_SUMMARY_TOKENS = frozenset(
    {
        "calledutc",
        "countupdatedutc",
        "uncontested",
        "finished",
        "leads",
        "votesother",
        "sharepct",
        "seats",
        "yessharepct",
        "yesvotes",
        "novotes",
    }
)
_TX_CANVASS_VALUE_TOKENS = frozenset(
    {
        "earlyvotes",
        "electiondayvotes",
        "absenteevotes",
        "totalvotes",
        "regvoters",
        "totalprovisionalballots",
        "totalprovisionalballotscounted",
    }
)
_COOKE_PCT_HEADER_TOKENS = frozenset(
    {
        "methodofvoting",
        "provisionaltotal",
        "registeredvoterstotal",
        "ballotscasttotal",
    }
)
_INT_OR_WHOLE_FLOAT_RE = re.compile(r"\d+(?:\.0+)?")
_FIXED_WIDTH_GAP_RE = re.compile(r"\S\s{4,}\S")
_FIXED_WIDTH_HEADER_GUARD_TOKENS = _SUMMARY_BALLOT_ID_TOKENS | frozenset(
    {
        "imprintedid",
        "contest",
        "contestname",
        "candidate",
        "candidatename",
        "precinct",
        "precinctname",
    }
)


_SSRS_LAYOUT_HEADER_RE = re.compile(
    r"^(?:textbox\d+$|votingtypename\d+$|id\d+__votes)",
    re.IGNORECASE,
)
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")
_ESS_BR_HEADER_GUARD_TOKENS = frozenset(
    {
        "contest",
        "contestname",
        "race",
        "racename",
        "candidate",
        "candidatename",
        "choice",
        "choicename",
        "selection",
        "selectionname",
        "precinct",
        "precinctname",
        "precinctportion",
        "precinctid",
        "precinctsplit",
        "isvote",
        "castvoterecord",
        "ballotstyle",
        "cvrnumber",
        "tabulatornum",
        "batchid",
        "rownumber",
        "boxid",
        "ballotid",
        "ballottype",
    }
)


def _is_hart_jbc_plaintext_lines(non_empty: Sequence[str]) -> bool:
    """Detect line-wrapped plain-text Hart InterCivic JBC reports lacking CSV/TSV headers."""
    if not non_empty:
        return False
    head5 = non_empty[:5]
    # Require >=2 lines with >=3 parsed columns for the same ,/\t/; delimiter to treat as CSV/TSV
    # so a single 2-comma date/address line (e.g. "Tuesday, Nov 3, 2020") cannot defeat detection.
    for delim in (",", "\t", ";"):
        wide_lines = 0
        for ln in head5:
            try:
                if len(next(csv.reader([ln], delimiter=delim), ())) >= 3:
                    wide_lines += 1
            except csv.Error:
                if ln.count(delim) >= 2:
                    wide_lines += 1
        if wide_lines >= 2:
            return False
    norm_head5 = " ".join(_normalize_cell_ws(ln).lower() for ln in head5)
    if "device cast vote records" not in norm_head5:
        return False
    norm_head12 = " ".join(_normalize_cell_ws(ln).lower() for ln in non_empty[:12])
    return "contest title candidate/option" in norm_head12 or (
        "polling place:" in norm_head12 and "total cvrs:" in norm_head12
    )


def is_non_cvr_summary_or_log_rows(rows: Sequence[Sequence[str]]) -> bool:
    """Detect non-CVR summary, ENR, GEMS precinct tally, adjudication log, and RLA sheets."""
    if not rows:
        return False
    # Check rows 0..11 for strong RLA/summary signatures; restrict row-level
    # header heuristics (rules 1..5, 7..15) to rows 0..2 so legitimate CVR ballot data
    # at rows 3..11 (e.g. a Redacted ballot in an ES&S flat CVR) is never misclassified.
    top5_norms: list[set[str]] = []
    for idx, r in enumerate(rows[:12]):
        norm_set = {_norm_header_key(c) for c in r if _normalize_cell_ws(c)}
        if idx < 5:
            top5_norms.append(norm_set)
        if not norm_set:
            continue
        strong_rla = norm_set & {
            "auditboard",
            "auditboardcomment",
            "auditreason",
            "storagelocation",
            "auditrandomseed",
            "randomseed",
            "roundsummary",
            "risklimitmet",
            "dilutedmargin",
            "choiceperauditboard",
            "choicepervotingcomputer",
            "reauditballotcomment",
            "auditedsamplecount",
            "totalballotcardsaudited",
            "numberofballotcardsaudited",
        }
        if strong_rla:
            return True
        if {"recordtype", "consensus"} <= norm_set:
            return True
        if any(k.endswith("countysummaryreport") for k in norm_set):
            return True
        # ES&S Ballot Review exception/status logs carry a 5-line banner (e.g.
        # Ballots,,, / TableViewPageablePanel3,,,) placing the header around row 5,
        # and contain only CVR metadata columns (zero contest columns).
        # Guard against valid tidy-long, Dominion-long, Dominion 4-row (incl.
        # nonpartisan trailing-blank rows), and ClearBallot 2-row CVR headers,
        # because _META_COLS also contains long-format keys such as Contest/Candidate.
        if (
            "castvoterecord" in norm_set
            and (
                "ballotstatus" in norm_set
                or "tabulatorcvr" in norm_set
                or "originalballotexception" in norm_set
            )
            and not is_tidy_long_cvr_header(r)
            and not is_dominion_long_header(r)
            and not (
                norm_set
                & {
                    "contest",
                    "contestname",
                    "race",
                    "racename",
                    "candidate",
                    "candidatename",
                    "choice",
                    "choicename",
                    "selection",
                    "selectionname",
                    "isvote",
                }
            )
            and _extract_dominion_4row_header_block(rows, allow_tail=False) is None
            and not is_clearballot_2row_header_rows(rows)
            and all(is_cvr_meta_column(c) for c in r if _normalize_cell_ws(c))
        ):
            last_non_empty = max(
                (i for i, c in enumerate(r) if _normalize_cell_ws(c)),
                default=-1,
            )
            has_sibling_cols_past_meta = last_non_empty >= 0 and any(
                any(_normalize_cell_ws(c) for c in other_r[last_non_empty + 1 :])
                for other_i, other_r in enumerate(rows[:12])
                if other_i != idx and len(other_r) > last_non_empty + 1
            )
            if not has_sibling_cols_past_meta:
                return True

        if idx >= 3:
            continue

        # 1. Clarity / ticket summary CSV (eaton__summary, essex__2020_Cast_Vote_Records)
        if "linenumber" in norm_set and "contestname" in norm_set:
            return True
        # 2. State ENR summary (marquette__results__State_ENR)
        if "votecount" in norm_set and (
            "precinctname" in norm_set or "contestfullname" in norm_set
        ):
            return True
        # 3. WI / county multi-row export summary (LaCross__20FALREC_EXPORT / 20NOVGEN_EXPORT)
        if {"countynumber", "precinctcode", "precinctname"} <= norm_set:
            return True
        # 4. PR Colegios precinct summary (Colegios.zip)
        if {"prekey", "unikey", "colkey"} <= norm_set:
            return True
        # 5. Adjudication activity log (Mercer_County_NJ_2022...Adjudication_Activity_Log)
        if "rowtype" in norm_set and (
            "adjudicationtype" in norm_set or "adjudicationcount" in norm_set
        ):
            return True
        # 6. RLA header-level multiplicity/margin/round fallback on rows 0..2
        has_contest_cand = bool(norm_set & {"contest", "contestname"}) and bool(
            norm_set & {"candidate", "candidatename", "selection", "choice"}
        )
        if (norm_set & {"multiplicity", "minmargin"}) and not has_contest_cand:
            return True
        if {"round", "counted", "scannerid"} <= norm_set and not has_contest_cand:
            return True
        # 7. Tabulator batch summary sheets (PlacerCoCATabulators.xlsx)
        if {"batch", "tabulator"} <= norm_set and (
            {"cumt", "cumb"} & norm_set
            or "percentofcounts" in norm_set
            or any("trumpbiden" in k for k in norm_set)
        ):
            return True
        # 8. PrecinctsRedactedFromNov2020CVRReports.xlsx (only non-precinct col is Voters Cast)
        non_prec = {k for k in norm_set if "precinct" not in k}
        if (
            len(non_prec) == 1
            and non_prec <= {"voterscast", "ballotscast", "count", "total", "redacted"}
            and any("precinct" in k for k in norm_set)
        ):
            return True
        # 9. Unisyn OpenElect multi-record-type precinct summary export (Coles IL 2018-2021)
        if {"recordtype", "source", "electionid"} <= norm_set and (
            "precinctbysplit" in norm_set or "includespecialprecincts" in norm_set
        ):
            return True
        # 10. Scanner hardware status reports (e.g., Clinton OH 2019-2022)
        scanner_hw_hits = norm_set & {
            "scannerserial",
            "scanstation",
            "scannermodel",
            "precinctstyles",
            "unreadable",
        }
        if len(scanner_hw_hits) >= 2 and not has_contest_cand:
            return True
        # 11. Batch/container manifest reports (e.g., Orange CA manifest report)
        if {"batchname", "numberofballots"} <= norm_set or (
            {"container", "numberofballots"} <= norm_set and not has_contest_cand
        ):
            return True
        # 12. Tidy county/contest ballot-count summary lacking any candidate/choice column
        # (e.g., Fort Collins nealmcb audit summary {county, contest, ballots}).
        if (
            bool(norm_set & {"contest", "contestname"})
            and not bool(
                norm_set
                & {
                    "candidate",
                    "candidatename",
                    "choice",
                    "choicename",
                    "selection",
                    "selectionname",
                }
            )
            and bool(
                norm_set
                & {
                    "county",
                    "countyname",
                    "ballots",
                    "votes",
                    "votecount",
                    "totalvotes",
                    "ballotscast",
                    "count",
                    "total",
                }
            )
        ):
            return True
        has_ballot_id = bool(norm_set & _SUMMARY_BALLOT_ID_TOKENS)
        # 13. TX precinct/canvass vote-total CSV (e.g., Palo_Pinto_TX.csv.gz)
        if {"racename", "candidatename"} <= norm_set and bool(norm_set & _TX_CANVASS_VALUE_TOKENS):
            return True
        # 14. Election-results trackers / live feeds (Tarrant_TX, CallTheMap 2026g CSVs)
        if (
            {"precinctsreporting", "totalvotes"} <= norm_set
            or {"totalnonabsenteevotes", "totalabsenteevotes"} <= norm_set
            or len(norm_set & _CALLTHEMAP_SUMMARY_TOKENS) >= 2
            or ({"measure", "choice", "votes"} <= norm_set and not has_ballot_id)
        ):
            return True
        # 15a. SOS precinct-by-precinct canvass headers (Cooke__SOS_PCT_BY_PCT_*)
        if not has_ballot_id and (
            {"voters", "ballotscast"} <= norm_set
            or (
                {"countynumber", "precinctname"} <= norm_set
                and bool(norm_set & _COOKE_PCT_HEADER_TOKENS)
            )
        ):
            return True
        # 17. SSRS / Hart election-summary report headers (e.g., Titus TX reports)
        raw_hdr_lows = [_normalize_cell_ws(c).lower() for c in r if _normalize_cell_ws(c)]
        if any(_SSRS_LAYOUT_HEADER_RE.match(tok) for tok in raw_hdr_lows):
            return True
        if not has_ballot_id and bool(
            norm_set & {"precinctreporting", "choicepartynames", "totalundervotes"}
        ):
            return True

    # 15b. Transposed precinct-matrix summary sheets (Cooke__GENERAL_ELECTION_*.xlsx)
    if top5_norms and not any(ns & _PRECINCT_MATRIX_BALLOT_ID_TOKENS for ns in top5_norms):
        for r, ns in zip(rows[:5], top5_norms, strict=True):
            if (ns & {"precincts", "precinct"}) and sum(
                1 for c in r if _INT_OR_WHOLE_FLOAT_RE.fullmatch(_normalize_cell_ws(c))
            ) >= 5:
                return True

    # 16. Fixed-width text reports without delimited headers (Hood__cvr.txt.gz)
    head_rows = rows[:10]
    if (
        len(head_rows) >= 3
        and max(len(r) for r in head_rows) <= 3
        and sum(1 for r in head_rows if any(_FIXED_WIDTH_GAP_RE.search(c) for c in r))
        >= max(2, len(head_rows) // 2)
        and not any(ns & _FIXED_WIDTH_HEADER_GUARD_TOKENS for ns in top5_norms[:3])
    ):
        return True

    # 10. GEMS Sovereign 24-col headerless precinct summary (Coles, Macon IL)
    gems_hits = 0
    for r in rows[:6]:
        if (
            len(r) >= 20
            and r[1].strip().isdigit()
            and (r[3].strip() == "" or r[3].strip().isdigit())
            and (
                r[5].strip().lower() == "race statistics"
                or r[4].strip() == "999999"
                or (len(r) > 20 and r[20].strip().lower() == "total")
            )
        ):
            gems_hits += 1
    if gems_hits >= min(2, len(rows[:6])) and gems_hits >= 1:
        return True

    # 18. Headerless ES&S Ballot Review CSV logs (e.g., Dallas_br_br.csv, Lake_br.csv)
    non_empty_rows = [r for r in rows if any(_normalize_cell_ws(c) for c in r)]
    if len(non_empty_rows) >= 3:
        top3_norms = [
            {_norm_header_key(c) for c in r if _normalize_cell_ws(c)} for r in non_empty_rows[:3]
        ]
        if not any(
            (ns & _ESS_BR_HEADER_GUARD_TOKENS) or any("precinct" in tok for tok in ns)
            for ns in top3_norms
        ):
            br_hits = 0
            for r in non_empty_rows[:5]:
                if not (8 <= len(r) <= 18):
                    continue
                cells = [_normalize_cell_ws(c) for c in r]
                if not any(_HEX16_RE.fullmatch(c) for c in cells):
                    continue
                cells_low = [c.lower() for c in cells]
                has_marker = (
                    any(c in ("not reviewed", "reviewed", "expressvote") for c in cells_low)
                    or any(c.startswith(("ds200 -", "ds450 -", "ds850 -")) for c in cells_low)
                    or (
                        cells_low[0].isdigit()
                        and any(c in ("valid", "rejected") for c in cells_low)
                        and any(c in ("y", "n") for c in cells_low)
                    )
                )
                if has_marker:
                    br_hits += 1
            if br_hits >= 3:
                return True
    return False


def is_non_cvr_summary_or_log_csv(lines: Sequence[str], *, delimiter: str = "") -> bool:
    """Detect non-CVR summary/ENR/GEMS/adjudication-log/RLA CSV text lines."""
    lines_slice = list(itertools.islice(lines, 512))
    non_empty = [ln[:16_384] for ln in lines_slice if ln.strip()]
    if not non_empty:
        return False
    if _is_hart_jbc_plaintext_lines(non_empty):
        return True
    sample_phys = non_empty[:12]
    eff_delim = delimiter or _detect_delimiter(sample_phys)
    try:
        rows = list(itertools.islice(_iter_logical_csv_rows(lines_slice, eff_delim), 12))
    except csv.Error:
        rows = [_safe_parse_csv_prefix_line(ln, eff_delim) for ln in sample_phys]
    if not rows:
        rows = [_safe_parse_csv_prefix_line(ln, eff_delim) for ln in sample_phys]
    if is_non_cvr_summary_or_log_rows(rows):
        return True
    if len(rows) < 2 and len(non_empty) >= 3:
        fallback_rows = [_safe_parse_csv_prefix_line(ln, eff_delim) for ln in sample_phys]
        return is_non_cvr_summary_or_log_rows(fallback_rows)
    return False


def is_unlabeled_binary_cvr_rows(rows: Sequence[Sequence[str]]) -> bool:
    """Return True when rows appear to be headerless/unlabeled binary 0/1 ballot marks."""
    if len(rows) < 2:
        return False
    r0 = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in rows[0]]
    if len(r0) < 6:
        return False
    # If row 0 contains alphabetic contest/header names (not just Early/Mail/etc. in a single col),
    # it's not completely unlabeled.
    non_empty_r0 = [c for c in r0 if c]
    if len(non_empty_r0) < 6:
        return False
    bin_r0 = sum(1 for c in non_empty_r0 if c in ("0", "1"))
    num_r0 = sum(1 for c in non_empty_r0 if c.isdigit())
    return bin_r0 >= 3 and (num_r0 / len(non_empty_r0)) >= 0.70


def sniff_cvr_vendor_and_delimiter(lines: Sequence[str], *, r2_key: str = "") -> tuple[str, str]:
    """Classify CVR CSV lines into vendor format + delimiter using logical CSV rows."""
    _ = r2_key
    sample_phys = [ln[:16_384] for ln in lines[:20] if ln.strip()][:12]
    if not sample_phys:
        return "ess_cvr_csv", ","
    eff_delim = _detect_delimiter(sample_phys)
    if _is_hart_jbc_plaintext_lines(sample_phys):
        return "non_cvr_summary", eff_delim

    # Parse logical rows directly across multiline quoted headers (e.g. El Dorado spans 272 lines).
    head_rows = list(itertools.islice(_iter_logical_csv_rows(lines, eff_delim), 12))
    if not head_rows:
        head_rows = [_safe_parse_csv_prefix_line(ln, eff_delim) for ln in sample_phys[:12]]

    if is_non_cvr_summary_or_log_rows(head_rows):
        return "non_cvr_summary", eff_delim
    if is_hart_tx_5col_headerless_rows(head_rows):
        return "hart_tx_5col_csv", eff_delim
    if _extract_dominion_4row_header_block(head_rows, allow_tail=False) is not None:
        return "dominion_csv_4row", eff_delim
    if is_clearballot_1row_header(head_rows[0]):
        return "clearballot_csv", eff_delim
    if is_clearballot_2row_header_rows(head_rows):
        return "clearballot_2row_csv", eff_delim
    if is_dominion_long_header(head_rows[0]):
        return "dominion_long_csv", eff_delim
    if is_tidy_long_cvr_header(head_rows[0]):
        return "tidy_long_cvr_csv", eff_delim

    # Check tail for sorted-to-EOF Dominion 4-row headers (e.g., Chaves 2020)
    if len(lines) >= 8:
        tail_rows = list(_iter_logical_csv_rows(list(lines[-24:]), eff_delim))
        if _extract_dominion_4row_header_block(tail_rows, allow_tail=True) is not None:
            return "dominion_csv_4row", eff_delim

    return "ess_cvr_csv", eff_delim


def aggregate_cvr_delimited_lines(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    delimiter: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Unified CVR delimited dispatcher (Dominion 4/5-row, ClearBallot 1/2-row, Long, TX, ES&S)."""
    if isinstance(lines, Sequence):
        vfmt, sniff_delim = sniff_cvr_vendor_and_delimiter(lines, r2_key=source_r2_key)
        eff_delim = delimiter or sniff_delim
        stream: Iterable[str] = lines
    else:
        # Streaming iterator: buffer raw physical lines FIRST, guard plain-text Hart JBC
        # unconditionally (even when delimiter is passed explicitly), then detect delimiter.
        raw_buf: list[str] = []
        for ln in lines:
            raw_buf.append(ln)
            if sum(1 for x in raw_buf if x.strip()) >= 12 or len(raw_buf) >= 32:
                break
        if not raw_buf:
            return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
        sample_phys = [ln[:16_384] for ln in raw_buf if ln.strip()][:12]
        if _is_hart_jbc_plaintext_lines(sample_phys):
            return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
        eff_delim = delimiter or (_detect_delimiter(sample_phys) if sample_phys else ",")
        stream_raw = itertools.chain(raw_buf, lines)
        head_rows, stream = _peek_logical_csv_rows(stream_raw, eff_delim, max_logical_rows=12)
        if not head_rows:
            return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
        if is_non_cvr_summary_or_log_rows(head_rows):
            vfmt = "non_cvr_summary"
        elif is_hart_tx_5col_headerless_rows(head_rows):
            vfmt = "hart_tx_5col_csv"
        elif _extract_dominion_4row_header_block(head_rows, allow_tail=False) is not None:
            vfmt = "dominion_csv_4row"
        elif is_clearballot_1row_header(head_rows[0]):
            vfmt = "clearballot_csv"
        elif is_clearballot_2row_header_rows(head_rows):
            vfmt = "clearballot_2row_csv"
        elif is_dominion_long_header(head_rows[0]):
            vfmt = "dominion_long_csv"
        elif is_tidy_long_cvr_header(head_rows[0]):
            vfmt = "tidy_long_cvr_csv"
        elif is_unlabeled_binary_cvr_rows(head_rows):
            vfmt = "dominion_csv_4row"
        else:
            vfmt = "ess_cvr_csv"

    kwargs: dict[str, Any] = {
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
        "source_trust": source_trust,
        "jurisdiction_name": jurisdiction_name,
        "election_label": election_label,
        "delimiter": eff_delim,
        "reconciled_vs_official": reconciled_vs_official,
    }
    if vfmt == "non_cvr_summary":
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    if vfmt == "dominion_csv_4row":
        return aggregate_dominion_4row_csv(stream, **kwargs)
    if vfmt == "clearballot_csv":
        return aggregate_clearballot_1row_csv(stream, **kwargs)
    if vfmt == "clearballot_2row_csv":
        return aggregate_clearballot_2row_csv(stream, **kwargs)
    if vfmt == "dominion_long_csv":
        return aggregate_dominion_long_csv(stream, **kwargs)
    if vfmt == "tidy_long_cvr_csv":
        return aggregate_tidy_long_cvr_csv(stream, **kwargs)
    if vfmt == "hart_tx_5col_csv":
        return aggregate_hart_tx_5col_csv(stream, **kwargs)
    return aggregate_ess_flat_csv(stream, **kwargs)


def aggregate_ess_flat_csv(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    delimiter: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Stream-aggregate an ES&S flat CVR CSV/TSV export (1 row/ballot, 1 col/contest)."""
    is_seq = isinstance(lines, Sequence)
    if is_seq:
        sample_chunk = [ln[:16_384] for ln in lines[:12] if ln.strip()][:8]
        eff_delim = delimiter or (_detect_delimiter(sample_chunk) if sample_chunk else ",")
    else:
        eff_delim = delimiter or ","

    row_iter = _iter_logical_csv_rows(lines, eff_delim)
    parsed_head = list(itertools.islice(row_iter, 10))
    if not parsed_head:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    if is_non_cvr_summary_or_log_rows(parsed_head):
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    if is_unlabeled_binary_cvr_rows(parsed_head):
        raise ValueError("headerless_unlabeled_binary_cvr")

    # Pick first row with >=2 non-empty cells as header (skips single-cell election title banners).
    hdr_idx = next(
        (i for i, r in enumerate(parsed_head[:5]) if sum(1 for c in r if c.strip()) >= 2),
        0,
    )
    header = _strip_header_bom(parsed_head[hdr_idx])
    header_norm = [_norm_header_key(c) for c in header]
    if is_tidy_long_cvr_header(header):
        return _aggregate_tidy_long_rows(
            header,
            itertools.chain(parsed_head[hdr_idx + 1 :], row_iter),
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name,
            election_label=election_label,
            reconciled_vs_official=reconciled_vs_official,
        )
    norm = [c.strip().lower() for c in header]
    prec_idx = next((i for i, c in enumerate(norm) if "precinct" in c), None)
    btype_idx = next(
        (
            i
            for i, c in enumerate(norm)
            if c in ("ballot style", "ballotstyle", "ballot type", "ballottype", "counting group")
        ),
        None,
    )

    # Forward-fill blank / Unnamed / ColumnN multi-seat continuation headers from the immediately
    # preceding valid contest header (e.g., Wood WV -23,123 dropped votes & SD Column1..6).
    contest_cols: list[tuple[int, str]] = []
    last_contest = ""
    for i, raw_col in enumerate(header):
        cleaned = raw_col.strip()
        if not cleaned or _is_continuation_header(cleaned):
            # Ignore a trailing blank '' header column after a single-seat (Vote For 1)
            # contest (e.g., Milwaukee 'Marked Sheet' trailing blank column), while preserving
            # multi-seat continuation columns (e.g., Wood WV / SD Column1..6).
            is_trailing_blank = not cleaned and i == len(header) - 1
            if is_trailing_blank and re.search(
                r"\bvote\s+for\s*=\s*1\b|\bvote\s+for\s+1\b", last_contest, re.IGNORECASE
            ):
                continue
            if last_contest:
                contest_cols.append((i, last_contest))
            continue
        if is_cvr_meta_column(cleaned):
            last_contest = ""
            continue
        last_contest = cleaned
        contest_cols.append((i, cleaned))

    if not contest_cols:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()

    def _consume_row(row: list[str]) -> None:
        if not row:
            return
        prec = (
            _normalize_cell_ws(_unwrap_excel_formula(row[prec_idx]))
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype = (
            _normalize_cell_ws(_unwrap_excel_formula(row[btype_idx]))
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        if _is_repeated_cvr_header_row(
            row, header_norm=header_norm, prec_val=prec, btype_val=btype
        ):
            return
        for i, c_name in contest_cols:
            val = _normalize_cell_ws(_unwrap_excel_formula(row[i])) if i < len(row) else ""
            if not val:
                # Empty cell in a wide ES&S matrix means contest not on this ballot style;
                # NEVER fabricate an undervote!
                continue
            low = val.lower()
            is_under = low in _UNDERVOTE_TOKENS
            is_over = low in _OVERVOTE_TOKENS
            is_wi = bool(_WRITEIN_RE.search(val))
            sel = "UNDERVOTE" if is_under else ("OVERVOTE" if is_over else val)
            counts[(prec, btype, c_name, sel, "", is_over, is_under, is_wi)] += 1

    for row in parsed_head[hdr_idx + 1 :]:
        _consume_row(row)
    for row in row_iter:
        _consume_row(row)

    # Per-contest binary 0/1 indicator and numeric ratio detector across ALL rows:
    # - Drops pure float/ratio analyst columns (e.g., St_Croix "Trump/Biden": 2.6666...).
    # - If the table ALSO has genuine non-binary candidate-name contest columns (e.g., St_Croix
    #   "President / Vice President (152)"), drops unlabeled binary 0/1 flag columns completely
    #   (e.g., "Trump Vote", "Biden Vote").
    # - If ALL contests are binary 0/1 matrices (e.g., Burlington NJ "Senate: Alice"), skips "0"
    #   and preserves "1" marks.
    non_special_by_contest: dict[str, Counter[str]] = defaultdict(Counter)
    for (_, _, cname, sname, _, is_over, is_under, _), v in counts.items():
        if is_over or is_under:
            continue
        non_special_by_contest[cname][sname.strip()] += v

    ratio_contests: set[str] = set()
    pure_binary_contests: set[str] = set()
    binary_zero_contests: set[str] = set()
    non_binary_contests: set[str] = set()
    for cname, val_counts in non_special_by_contest.items():
        total_n = sum(val_counts.values())
        if total_n <= 0:
            continue
        float_n = sum(v for s, v in val_counts.items() if _DECIMAL_FLOAT_RE.match(s))
        if (float_n / total_n) >= 0.80:
            ratio_contests.add(cname)
            continue
        zero_n = val_counts.get("0", 0)
        one_n = val_counts.get("1", 0)
        bin_n = zero_n + one_n
        if bin_n == total_n:
            pure_binary_contests.add(cname)
            if zero_n > 0:
                binary_zero_contests.add(cname)
        elif (bin_n / total_n) >= 0.95 and (zero_n / total_n) >= 0.30:
            binary_zero_contests.add(cname)
        else:
            non_binary_contests.add(cname)

    drop_contests = set(ratio_contests)
    if non_binary_contests:
        drop_contests |= {c for c in pure_binary_contests if _BINARY_FLAG_COL_RE.search(c)}

    if drop_contests or binary_zero_contests:
        counts = Counter(
            {
                k: v
                for k, v in counts.items()
                if k[2] not in drop_contests
                and not (
                    k[2] in binary_zero_contests and not k[5] and not k[6] and k[3].strip() == "0"
                )
            }
        )

    return _rows_from_counter(
        counts,
        vendor_format="ess_cvr_csv",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


_TRUTHY_VOTE_TOKENS = frozenset({"1", "yes", "y", "true", "x", "selected"})
_FALSY_VOTE_TOKENS = frozenset({"0", "no", "n", "false", ""})


def _member_basename_lower(name: str) -> str:
    """Return lowercased archive member basename, normalizing Windows backslashes."""
    return name.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _parse_nonneg_int(raw_val: Any) -> int:
    if raw_val is None or isinstance(raw_val, bool):
        return 0
    if isinstance(raw_val, int):
        return raw_val if raw_val > 0 else 0
    if not isinstance(raw_val, str):
        return 0
    txt = raw_val.strip()
    if not txt:
        return 0
    try:
        parsed = int(txt)
    except ValueError:
        return 0
    return parsed if parsed > 0 else 0


def _iter_contest_entries(contest: ET.Element) -> Iterable[ET.Element]:
    """Yield direct contest children, descending into Options/Selections container wrappers."""
    for child in contest:
        tag = _strip_ns(child.tag).lower()
        if tag in ("options", "selections", "cvrcontestselections"):
            yield from _iter_contest_entries(child)
        else:
            yield child


def _elem_attr_ci(elem: ET.Element, *names: str) -> str:
    targets = {n.lower() for n in names}
    for k, v in elem.attrib.items():
        if _strip_ns(k).lower() in targets:
            val = (v or "").strip()
            if val:
                return val
    return ""


def _select_active_cvr_snapshot(cvr: ET.Element) -> ET.Element:
    """Select the single active ``<CVRSnapshot>`` inside ``<CVR>`` to prevent double-counting."""
    snapshots = [el for el in cvr.iter() if _strip_ns(el.tag).lower() == "cvrsnapshot"]
    if not snapshots:
        return cvr
    current_snap_id = _elem_attr_ci(cvr, "currentsnapshotid")
    if not current_snap_id:
        for el in cvr.iter():
            if _strip_ns(el.tag).lower() == "currentsnapshotid" and (el.text or "").strip():
                current_snap_id = el.text.strip()
                break
    if current_snap_id:
        for snap in snapshots:
            if _elem_attr_ci(snap, "objectid", "id") == current_snap_id:
                return snap

    def _snap_type(snap: ET.Element) -> str:
        t = _elem_attr_ci(snap, "type")
        if t:
            return t.lower()
        for ch in snap:
            if _strip_ns(ch.tag).lower() == "type" and (ch.text or "").strip():
                return ch.text.strip().lower()
        return ""

    mod_snaps = [s for s in snapshots if _snap_type(s) == "modified"]
    if mod_snaps:
        return mod_snaps[-1]
    orig_snaps = [s for s in snapshots if _snap_type(s) == "original"]
    if orig_snaps:
        return orig_snaps[0]
    return snapshots[-1]


def _extract_xml_selection_votes(sel_elem: ET.Element) -> tuple[str, bool, int]:
    """Extract ``(selection_name, is_writein, vote_count)`` from a Hart/NIST selection node.

    Honors explicit voted indicators (``Value``, ``IsVote``, ``HasIndication``,
    ``IsAllocable``, ``SelectionPosition/NumberVotes``) on both element children and attributes
    so unvoted or non-allocable options are never counted, while preserving backward compatibility
    for flat NIST ``<CVRContestSelection>`` nodes that omit explicit indicators.
    """
    display_name = _elem_attr_ci(sel_elem, "name")
    fallback_id = _elem_attr_ci(sel_elem, "contestselectionid", "selectionid", "optionid", "id")
    is_wi = False
    has_indicator = False
    direct_value: str | None = None
    direct_is_vote: str | None = None
    direct_has_ind: str | None = None
    direct_is_alloc: str | None = None
    direct_num_votes: str | None = None
    pos_elems: list[ET.Element] = []

    for attr_k, attr_v in sel_elem.attrib.items():
        ak = _strip_ns(attr_k).lower()
        if ak == "value":
            has_indicator = True
            direct_value = attr_v
        elif ak == "isvote":
            has_indicator = True
            direct_is_vote = attr_v
        elif ak == "hasindication":
            has_indicator = True
            direct_has_ind = attr_v
        elif ak == "isallocable":
            has_indicator = True
            direct_is_alloc = attr_v
        elif ak == "numbervotes":
            has_indicator = True
            direct_num_votes = attr_v
        elif ak == "iswritein" and (attr_v or "").strip().lower() in _TRUTHY_VOTE_TOKENS:
            is_wi = True

    def _walk_sel(node: ET.Element) -> None:
        nonlocal display_name, fallback_id, is_wi, has_indicator
        nonlocal direct_value, direct_is_vote, direct_has_ind, direct_is_alloc, direct_num_votes
        for ssub in node:
            sst = _strip_ns(ssub.tag).lower()
            txt = (ssub.text or "").strip()
            if sst == "selectionposition":
                pos_elems.append(ssub)
                has_indicator = True
                continue
            if sst in ("name", "description", "text") and txt:
                if not display_name:
                    display_name = txt
            elif sst in ("contestselectionid", "selectionid", "optionid", "id") and txt:
                if not fallback_id:
                    fallback_id = txt
            elif sst == "value":
                has_indicator = True
                direct_value = txt
            elif sst == "isvote":
                has_indicator = True
                direct_is_vote = txt
            elif sst == "hasindication":
                has_indicator = True
                direct_has_ind = txt
            elif sst == "isallocable":
                has_indicator = True
                direct_is_alloc = txt
            elif sst == "numbervotes":
                has_indicator = True
                if direct_num_votes is None:
                    direct_num_votes = txt
            elif sst in ("iswritein", "writein") and txt.lower() in _TRUTHY_VOTE_TOKENS:
                is_wi = True
            elif sst == "writeindata":
                is_wi = True
            if len(ssub):
                _walk_sel(ssub)

    _walk_sel(sel_elem)

    s_name = display_name or fallback_id
    is_wi = is_wi or bool(_WRITEIN_RE.search(s_name))
    if not s_name and is_wi:
        s_name = "WRITE-IN"

    if not has_indicator:
        return s_name, is_wi, (1 if s_name else 0)

    # Selection-level explicit falsy overrides any NumberVotes/child position tally.
    if (
        (direct_is_alloc is not None and direct_is_alloc.strip().lower() in _FALSY_VOTE_TOKENS)
        or (direct_has_ind is not None and direct_has_ind.strip().lower() in _FALSY_VOTE_TOKENS)
        or (direct_is_vote is not None and direct_is_vote.strip().lower() in _FALSY_VOTE_TOKENS)
    ):
        return s_name, is_wi, 0

    if pos_elems:
        pos_votes = 0
        for pos in pos_elems:
            p_num: str | None = None
            p_ind: str | None = None
            p_is_vote: str | None = None
            p_is_alloc: str | None = None
            p_is_wi = False
            for attr_k, attr_v in pos.attrib.items():
                ak = _strip_ns(attr_k).lower()
                if ak == "numbervotes":
                    p_num = attr_v
                elif ak == "hasindication":
                    p_ind = attr_v
                elif ak == "isvote":
                    p_is_vote = attr_v
                elif ak == "isallocable":
                    p_is_alloc = attr_v
                elif ak == "iswritein" and (attr_v or "").strip().lower() in _TRUTHY_VOTE_TOKENS:
                    p_is_wi = True
            for psub in pos.iter():
                if psub is pos:
                    continue
                pst = _strip_ns(psub.tag).lower()
                ptxt = (psub.text or "").strip()
                if pst == "numbervotes":
                    p_num = ptxt
                elif pst == "hasindication":
                    p_ind = ptxt
                elif pst == "isvote":
                    p_is_vote = ptxt
                elif pst == "isallocable":
                    p_is_alloc = ptxt
                elif pst == "writeindata":
                    p_is_wi = True
                elif pst in ("iswritein", "writein") and ptxt.lower() in _TRUTHY_VOTE_TOKENS:
                    p_is_wi = True
            if (
                (p_is_alloc is not None and p_is_alloc.strip().lower() in _FALSY_VOTE_TOKENS)
                or (p_ind is not None and p_ind.strip().lower() in _FALSY_VOTE_TOKENS)
                or (p_is_vote is not None and p_is_vote.strip().lower() in _FALSY_VOTE_TOKENS)
            ):
                continue
            num_val = _parse_nonneg_int(p_num) if p_num is not None else 0
            has_pos_ind = (
                (p_ind is not None and p_ind.strip().lower() in _TRUTHY_VOTE_TOKENS)
                or (p_is_vote is not None and p_is_vote.strip().lower() in _TRUTHY_VOTE_TOKENS)
                or num_val > 0
            )
            if has_pos_ind:
                if p_is_wi:
                    is_wi = True
                pos_votes += num_val if p_num is not None else 1
        if not s_name and is_wi:
            s_name = "WRITE-IN"
        return s_name, is_wi, pos_votes

    if direct_num_votes is not None:
        return s_name, is_wi, _parse_nonneg_int(direct_num_votes)
    if direct_value is not None:
        vlow = direct_value.strip().lower()
        if vlow in _FALSY_VOTE_TOKENS:
            return s_name, is_wi, 0
        if vlow in _TRUTHY_VOTE_TOKENS:
            return s_name, is_wi, 1
        return s_name, is_wi, _parse_nonneg_int(direct_value)
    if direct_is_vote is not None:
        return s_name, is_wi, (1 if direct_is_vote.strip().lower() in _TRUTHY_VOTE_TOKENS else 0)
    if direct_has_ind is not None:
        return s_name, is_wi, (1 if direct_has_ind.strip().lower() in _TRUTHY_VOTE_TOKENS else 0)
    return s_name, is_wi, 0


_XML_METADATA_SKIP_TAGS = frozenset(
    {"contests", "cvrcontest", "contest", "cvrcontestselection", "selection", "option"}
)
_XML_CVR_DIRECT_SKIP_TAGS = _XML_METADATA_SKIP_TAGS | {"cvrsnapshot"}


def _extract_xml_node_label(node: ET.Element) -> str:
    """Extract a label from direct text, direct Name/Description child, or fallback Id child."""
    direct = (node.text or "").strip()
    if direct:
        return direct
    fallback_id = ""
    for ch in node:
        ct = _strip_ns(ch.tag).lower()
        txt = (ch.text or "").strip()
        if not txt:
            continue
        if ct in ("name", "description"):
            return txt
        if ct == "id" and not fallback_id:
            fallback_id = txt
    return fallback_id


def _extract_xml_ballot_metadata(
    root: ET.Element,
    *,
    skip_direct_tags: frozenset[str],
    prec: str,
    btype: str,
    ballot_party: str,
) -> tuple[str, str, str]:
    """Scan non-contest metadata children of ``root`` for precinct, ballot type, and party."""
    for child in root:
        ct = _strip_ns(child.tag).lower()
        if ct in skip_direct_tags:
            continue
        stack = [child]
        while stack:
            node = stack.pop()
            t = _strip_ns(node.tag).lower()
            if t in _XML_METADATA_SKIP_TAGS:
                continue
            if not prec and t in ("precinct", "gpunitid", "precinctsplit"):
                prec = _extract_xml_node_label(node)
            elif not btype and t in ("ballottype", "ballotstyleid", "batchid"):
                btype = _extract_xml_node_label(node)
            elif not ballot_party and t == "party":
                ballot_party = _extract_xml_node_label(node)
            if prec and btype and ballot_party:
                return prec, btype, ballot_party
            if len(node):
                stack.extend(reversed(node))
    return prec, btype, ballot_party


def accumulate_nist_or_hart_xml_into(
    xml_bytes: bytes,
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]],
) -> None:
    """Parse NIST SP 1500-103 / Hart Verity CVR XML and accumulate directly into ``counts``."""
    root = ET.fromstring(xml_bytes)
    for cvr in root.iter():
        if _strip_ns(cvr.tag).lower() not in ("cvr", "castvoterecord"):
            continue
        prec, btype, ballot_party = _extract_xml_ballot_metadata(
            cvr,
            skip_direct_tags=_XML_CVR_DIRECT_SKIP_TAGS,
            prec="",
            btype="",
            ballot_party="",
        )
        active_snap = _select_active_cvr_snapshot(cvr)
        if active_snap is not cvr:
            prec, btype, ballot_party = _extract_xml_ballot_metadata(
                active_snap,
                skip_direct_tags=_XML_METADATA_SKIP_TAGS,
                prec=prec,
                btype=btype,
                ballot_party=ballot_party,
            )
        if ballot_party:
            eff_btype = (
                f"{btype}|{ballot_party}"
                if (btype and ballot_party.lower() != btype.lower())
                else (btype or ballot_party)
            )
        else:
            eff_btype = btype
        for contest in active_snap.iter():
            if _strip_ns(contest.tag).lower() not in ("cvrcontest", "contest"):
                continue
            c_display = ""
            c_id = contest.attrib.get("id") or ""
            sels: list[tuple[str, bool, bool, bool, int]] = []
            for sub in _iter_contest_entries(contest):
                st = _strip_ns(sub.tag).lower()
                if st in ("name", "description") and (sub.text or "").strip():
                    c_display = c_display or sub.text.strip()
                elif st in ("contestid", "id") and (sub.text or "").strip():
                    c_id = c_id or sub.text.strip()
                elif st in ("cvrcontestselection", "selection", "option"):
                    s_name, is_wi, n_votes = _extract_xml_selection_votes(sub)
                    if n_votes > 0 and s_name:
                        sels.append((s_name, False, False, is_wi, n_votes))
                elif st == "overvotes":
                    n_over = _parse_nonneg_int(sub.text)
                    if n_over > 0:
                        sels.append(("OVERVOTE", True, False, False, n_over))
                elif st == "undervotes":
                    n_under = _parse_nonneg_int(sub.text)
                    if n_under > 0:
                        sels.append(("UNDERVOTE", False, True, False, n_under))
            c_name = _normalize_cell_ws(c_display or c_id)
            for s_name, is_over, is_under, is_wi, n_votes in sels:
                counts[
                    (
                        prec,
                        eff_btype,
                        c_name,
                        _normalize_cell_ws(s_name),
                        "",
                        is_over,
                        is_under,
                        is_wi,
                    )
                ] += n_votes


def finalize_nist_or_hart_xml_counts(
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Materialize accumulated NIST / Hart XML vote counts into canonical Silver rows."""
    return _rows_from_counter(
        counts,
        vendor_format="hart_or_nist_xml",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


def aggregate_nist_or_hart_xml(
    xml_bytes: bytes,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Aggregate NIST SP 1500-103 / Hart Verity CVR XML into canonical Silver counts."""
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    accumulate_nist_or_hart_xml_into(xml_bytes, counts)
    return finalize_nist_or_hart_xml_counts(
        counts,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


_DOMINION_EVENT_DATE_YEAR_RE = re.compile(r"^(20(?:0\d|1\d|2\d|30))")


def parse_dominion_election_event_manifest(
    payload: bytes | dict[str, Any] | list[Any] | str,
) -> tuple[str, str]:
    """Extract ``(election_label, jurisdiction_name)`` from Dominion ``ElectionEventManifest.json``.

    Prefers the 4-digit election year from ``ElectionDate`` (e.g. ``"20201103"`` -> ``"2020"``),
    falling back to years found in ``Description`` / ``Name`` and finally the raw description.
    """
    try:
        if isinstance(payload, (bytes, bytearray)):
            decompressed = _decompress_manifest_bytes(bytes(payload))
            if decompressed is None:
                return "", ""
            doc: Any = json.loads(decompressed.decode("utf-8-sig", errors="replace"))
        elif isinstance(payload, str):
            doc = json.loads(payload)
        else:
            doc = payload
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError, OSError, EOFError, zlib.error):
        return "", ""

    if isinstance(doc, dict):
        if isinstance(doc.get("List"), list):
            items = [it for it in doc["List"] if isinstance(it, dict)]
        else:
            items = [doc]
    elif isinstance(doc, list):
        items = [it for it in doc if isinstance(it, dict)]
    else:
        items = []

    if not items:
        return "", ""

    first = items[0]
    jurisdiction = str(first.get("Jurisdiction") or "").strip()
    edate = str(first.get("ElectionDate") or "").strip()
    desc = str(first.get("Description") or first.get("Name") or "").strip()

    year = ""
    m_date = _DOMINION_EVENT_DATE_YEAR_RE.match(edate)
    if m_date:
        year = m_date.group(1)
    if not year and edate:
        years = extract_election_years(edate)
        if years:
            year = years[0]
    if not year and desc:
        years = extract_election_years(desc)
        if years:
            year = years[0]

    return (year or desc), jurisdiction


def _load_dominion_event_metadata(zf: zipfile.ZipFile) -> tuple[str, str]:
    """Read ``ElectionEventManifest.json`` from a Dominion CVR ZIP when present."""
    for mname in zf.namelist():
        base = _member_basename_lower(mname)
        if base == "electioneventmanifest.json":
            try:
                return parse_dominion_election_event_manifest(zf.read(mname))
            except KeyError:
                return "", ""
    return "", ""


def accumulate_dominion_json_cvr_into(
    payload: bytes | dict[str, Any] | list[Any] | str,
    raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]],
    ranks_by_contest: dict[str, set[int]],
    *,
    contest_lookup: dict[str, str] | None = None,
    candidate_lookup: dict[str, str] | None = None,
    precinct_lookup: dict[str, str] | None = None,
    counting_group_lookup: dict[str, str] | None = None,
    election_event_manifest: bytes | dict[str, Any] | list[Any] | str | None = None,
) -> tuple[str, str]:
    """Parse one Dominion JSON CVR payload and accumulate into shared counters.

    Returns ``(election_hint, jurisdiction_hint)`` extracted from ``election_event_manifest``
    or root ``ElectionDate`` / ``ElectionEvent`` fields when present.
    """
    if isinstance(payload, (bytes, bytearray)):
        if payload[:2] == b"\x1f\x8b":
            payload = gzip.decompress(payload)
        obj = json.loads(payload.decode("utf-8-sig", errors="replace"))
    elif isinstance(payload, str):
        obj = json.loads(payload)
    else:
        obj = payload

    election_hint = ""
    jurisdiction_hint = ""
    if election_event_manifest is not None:
        election_hint, jurisdiction_hint = parse_dominion_election_event_manifest(
            election_event_manifest
        )
    elif isinstance(obj, dict) and (obj.get("ElectionDate") or obj.get("ElectionEvent")):
        manifest_src = (
            obj.get("ElectionEvent") if isinstance(obj.get("ElectionEvent"), dict) else obj
        )
        election_hint, jurisdiction_hint = parse_dominion_election_event_manifest(manifest_src)

    c_map = contest_lookup or {}
    cand_map = candidate_lookup or {}
    p_map = precinct_lookup or {}
    cg_map = counting_group_lookup or {}

    sessions: list[dict[str, Any]] = []
    if isinstance(obj, dict):
        if isinstance(obj.get("Sessions"), list):
            sessions = [s for s in obj["Sessions"] if isinstance(s, dict)]
        elif isinstance(obj.get("CastVoteRecords"), list):
            sessions = [s for s in obj["CastVoteRecords"] if isinstance(s, dict)]
        elif isinstance(obj.get("Original"), dict) or isinstance(obj.get("Modified"), dict):
            sessions = [obj]
    elif isinstance(obj, list):
        sessions = [s for s in obj if isinstance(s, dict)]

    for sess in sessions:
        if sess.get("IsCurrent") is False:
            continue
        cg_id = str(sess.get("CountingGroupId") or sess.get("SessionType") or "")
        btype = strip_windows_image_mask_paths(cg_map.get(cg_id, cg_id))
        ballot_state = sess.get("Modified") or sess.get("Original") or sess
        cards = ballot_state.get("Cards") if isinstance(ballot_state, dict) else None
        if not isinstance(cards, list):
            cards = [ballot_state] if isinstance(ballot_state, dict) else []
        for card in cards:
            if not isinstance(card, dict):
                continue
            prec_id = str(
                card.get("PrecinctPortionId")
                or ballot_state.get("PrecinctPortionId")
                or sess.get("PrecinctPortionId")
                or ""
            )
            prec = strip_windows_image_mask_paths(p_map.get(prec_id, prec_id))
            if not btype:
                bt_id = str(card.get("BallotTypeId") or ballot_state.get("BallotTypeId") or "")
                btype = strip_windows_image_mask_paths(cg_map.get(bt_id, bt_id))
            for contest in card.get("Contests") or ():
                if not isinstance(contest, dict):
                    continue
                cid = str(contest.get("Id") or contest.get("ContestId") or "")
                cname = strip_windows_image_mask_paths(
                    c_map.get(cid, str(contest.get("Description") or cid))
                )
                overvotes = _parse_nonneg_int(contest.get("Overvotes"))
                undervotes = _parse_nonneg_int(contest.get("Undervotes"))
                if overvotes > 0:
                    raw_counts[(prec, btype, cname, "OVERVOTE", "", True, False, False, None)] += (
                        overvotes
                    )
                if undervotes > 0:
                    raw_counts[(prec, btype, cname, "UNDERVOTE", "", False, True, False, None)] += (
                        undervotes
                    )
                for mark in contest.get("Marks") or ():
                    if not isinstance(mark, dict):
                        continue
                    if mark.get("IsVote") is False:
                        continue
                    cand_id = str(mark.get("CandidateId") or mark.get("SelectionId") or "")
                    sel_name = strip_windows_image_mask_paths(
                        cand_map.get(cand_id, str(mark.get("Description") or cand_id))
                    )
                    # Guard against unresolved Dominion numeric CandidateId="0"/"1" tripping
                    # cvr_binary_selection_collapse when a split FOIA attachment lacks manifests.
                    if cand_id in ("0", "1") and sel_name == cand_id:
                        sel_name = f"candidate_id:{cand_id}"
                    is_wi = bool(
                        mark.get("WriteinIndex") is not None
                        or mark.get("IsWriteIn")
                        or _WRITEIN_RE.search(sel_name)
                    )
                    raw_rank = mark.get("Rank")
                    rank_val: int | None = None
                    if raw_rank is not None and not isinstance(raw_rank, bool):
                        try:
                            parsed_r = int(raw_rank)
                            if parsed_r > 0:
                                rank_val = parsed_r
                                ranks_by_contest[cname].add(parsed_r)
                        except (TypeError, ValueError):
                            pass
                    raw_counts[
                        (prec, btype, cname, sel_name, "", False, False, is_wi, rank_val)
                    ] += 1

    return (
        strip_windows_image_mask_paths(election_hint),
        strip_windows_image_mask_paths(jurisdiction_hint),
    )


def finalize_dominion_json_counts(
    raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]],
    ranks_by_contest: dict[str, set[int]],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Materialize accumulated Dominion JSON vote counts (with cross-file RCV ranks)."""
    multi_rank_contests = {
        cname
        for cname, rset in ranks_by_contest.items()
        if len(rset) > 1 or any(r > 1 for r in rset) or _RCV_CONTEST_RE.search(cname)
    }
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for (
        prec,
        btype,
        cname,
        sel_name,
        party,
        is_over,
        is_under,
        is_wi,
        rank_val,
    ), occ in raw_counts.items():
        if rank_val is not None and cname in multi_rank_contests:
            eff_btype = f"{btype}|rcv_rank_{rank_val}" if btype else f"rcv_rank_{rank_val}"
        else:
            eff_btype = btype
        counts[(prec, eff_btype, cname, sel_name, party, is_over, is_under, is_wi)] += occ

    return _rows_from_counter(
        counts,
        vendor_format="dominion_json_cvr",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


def aggregate_dominion_json_cvr(
    payload: bytes | dict[str, Any] | list[Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    contest_lookup: dict[str, str] | None = None,
    candidate_lookup: dict[str, str] | None = None,
    precinct_lookup: dict[str, str] | None = None,
    counting_group_lookup: dict[str, str] | None = None,
    election_event_manifest: bytes | dict[str, Any] | list[Any] | str | None = None,
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Aggregate Dominion Democracy Suite JSON CVR exports (``Sessions``) into Silver counts."""
    raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = Counter()
    ranks_by_contest: dict[str, set[int]] = defaultdict(set)
    hint_label, hint_jur = accumulate_dominion_json_cvr_into(
        payload,
        raw_counts,
        ranks_by_contest,
        contest_lookup=contest_lookup,
        candidate_lookup=candidate_lookup,
        precinct_lookup=precinct_lookup,
        counting_group_lookup=counting_group_lookup,
        election_event_manifest=election_event_manifest,
    )
    eff_election = election_label
    eff_jurisdiction = jurisdiction_name
    if election_event_manifest is not None:
        if hint_label:
            eff_election = hint_label
        if hint_jur and not eff_jurisdiction:
            eff_jurisdiction = hint_jur
    else:
        if hint_label and not eff_election:
            eff_election = hint_label
        if hint_jur and not eff_jurisdiction:
            eff_jurisdiction = hint_jur

    return finalize_dominion_json_counts(
        raw_counts,
        ranks_by_contest,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=eff_jurisdiction,
        election_label=eff_election,
        reconciled_vs_official=reconciled_vs_official,
    )


def _macomb_precinct_from_uuid(uuid_val: str) -> str:
    """Extract aggregate precinct label from Macomb UUID ``YYYY-MM-DD_<PRECINCT>_<SEQ>``."""
    parts = (uuid_val or "").split("_")
    if len(parts) >= 3:
        return "_".join(parts[1:-1]).strip()
    return ""


def _format_verifier_contest_name(c: Mapping[str, Any], cid: str) -> str:
    """Format a Macomb/Civera GraphQL contest label (office, ballotQuestion, division)."""
    office_raw = c.get("office")
    office_name = str(office_raw.get("name") or "").strip() if isinstance(office_raw, dict) else ""
    mod_raw = c.get("officeModifier")
    if isinstance(mod_raw, dict):
        mod_name = str(mod_raw.get("name") or mod_raw.get("displayName") or "").strip()
    else:
        mod_name = str(mod_raw or "").strip()
    div_raw = c.get("division")
    div_name = str(div_raw.get("displayName") or "").strip() if isinstance(div_raw, dict) else ""
    raw_name = str(c.get("name") or "").strip()
    bq = c.get("ballotQuestion")
    bq_name = ""
    if isinstance(bq, dict):
        q_num = str(bq.get("questionNumber") or "").strip()
        q_nick = str(bq.get("questionNickname") or "").strip()
        q_txt = _normalize_cell_ws(str(bq.get("questionText") or ""))
        if q_num and q_nick:
            bq_name = f"Measure {q_num}: {q_nick}"
        elif q_num and q_txt:
            bq_name = f"Measure {q_num}: {q_txt[:120]}"
        elif q_num:
            bq_name = f"Measure {q_num}"
        elif q_nick:
            bq_name = q_nick
        elif q_txt:
            bq_name = q_txt[:120]
    etype = str(c.get("eventTypeDisplayName") or "").strip()
    parts = [p for p in (raw_name, office_name, mod_name, bq_name, div_name) if p]
    return " — ".join(dict.fromkeys(parts)) if parts else f"{etype} Contest {cid}".strip()


def _extract_verifier_json_objects(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """Yield dict records from NDJSON/JSONL, JSON arrays, or single/GraphQL JSON envelopes."""
    it = iter(lines)
    first_non_empty = ""
    for raw in it:
        s = raw.strip().lstrip("\ufeff")
        if s:
            first_non_empty = s
            break
    if not first_non_empty:
        return

    # Fast streaming path for NDJSON/JSONL (Macomb & Civera .jsonl.gz).
    if first_non_empty.startswith("{"):
        try:
            first_obj = json.loads(first_non_empty)
        except json.JSONDecodeError:
            first_obj = None
        if isinstance(first_obj, dict):
            data_env = first_obj.get("data")
            if isinstance(data_env, dict) and any(
                k in data_env for k in ("contests", "ballots", "castVoteRecords", "event")
            ):
                yield from _unwrap_graphql_envelope(data_env)
                return
            if any(k in first_obj for k in ("ballots", "castVoteRecords", "event")):
                yield from _unwrap_graphql_envelope(first_obj)
                return
            yield first_obj
            for raw in it:
                s = raw.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    yield obj
            return

    # Fallback: pretty-printed JSON object, GraphQL envelope, or JSON array.
    blob = "\n".join([first_non_empty, *it]).strip()
    try:
        parsed = json.loads(blob)
    except json.JSONDecodeError:
        return
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, dict):
                yield item
        return
    if isinstance(parsed, dict):
        data_env = parsed.get("data")
        if isinstance(data_env, dict) and any(
            k in data_env for k in ("contests", "ballots", "castVoteRecords", "event")
        ):
            yield from _unwrap_graphql_envelope(data_env)
            return
        yield from _unwrap_graphql_envelope(parsed)


def _unwrap_graphql_envelope(doc: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """Expand a single GraphQL/Civera JSON envelope into ``_meta`` header + ballot dicts."""
    event_node = doc.get("event") if isinstance(doc.get("event"), dict) else doc
    contests = doc.get("contests") or event_node.get("contests")
    ballots = (
        doc.get("ballots")
        or doc.get("castVoteRecords")
        or event_node.get("ballots")
        or event_node.get("castVoteRecords")
    )
    if isinstance(ballots, list):
        if isinstance(contests, list):
            header_obj: dict[str, Any] = {
                "_meta": True,
                "contests": contests,
                "cycle": doc.get("cycle") or event_node.get("cycle") or "",
                "event_name": doc.get("event_name") or event_node.get("event_name") or "",
                "state": doc.get("state") or event_node.get("state") or "",
                "county": doc.get("county") or event_node.get("county") or "",
            }
            yield header_obj
        for b in ballots:
            if isinstance(b, dict):
                yield b
        return
    yield dict(doc)


def aggregate_macomb_jsonl_cvr(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "official_or_primary",
    jurisdiction_name: str = "Macomb County, MI",
    election_label: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Stream-aggregate Macomb Ballot Verifier JSONL & Civera GraphQL JSON/JSONL CVRs."""
    contest_names: dict[str, str] = {}
    cand_names: dict[tuple[str, str], tuple[str, bool, str]] = {}
    eff_label = election_label
    eff_jur = jurisdiction_name
    civera_jur_resolved = False
    is_civera = False
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()

    def _register_header(obj: Mapping[str, Any], *, civera_meta: bool) -> None:
        nonlocal eff_label, eff_jur, civera_jur_resolved, is_civera
        if civera_meta:
            is_civera = True
        if not eff_label:
            eff_label = str(
                obj.get("election_date")
                or obj.get("cycle")
                or obj.get("event_name")
                or obj.get("event_id")
                or ""
            ).strip()
        if civera_meta and (not eff_jur or eff_jur == "Macomb County, MI"):
            cnty = str(obj.get("county") or "").replace("_", " ").strip().title()
            st = str(obj.get("state") or "").strip().upper()
            if cnty and st:
                eff_jur = f"{cnty} County, {st}"
                civera_jur_resolved = True
            elif cnty or st:
                eff_jur = cnty or st
                civera_jur_resolved = True
            elif eff_jur == "Macomb County, MI":
                eff_jur = ""
        for c in obj.get("contests") or ():
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or "")
            cname = _format_verifier_contest_name(c, cid)
            if cid:
                contest_names[cid] = cname
            for cand in c.get("candidates") or ():
                if not isinstance(cand, dict):
                    continue
                cand_id = str(cand.get("id") or "")
                dname = str(cand.get("displayName") or cand_id)
                party_raw = cand.get("party")
                if isinstance(party_raw, dict):
                    party_s = str(
                        party_raw.get("abbreviation") or party_raw.get("name") or ""
                    ).strip()
                else:
                    party_s = str(party_raw or "").strip()
                is_wi = bool(cand.get("isWriteIn") or _WRITEIN_RE.search(dname))
                if cid and cand_id:
                    cand_names[(cid, cand_id)] = (dname, is_wi, party_s)

    for obj in _extract_verifier_json_objects(lines):
        if obj.get("_record_type") == "event_header":
            _register_header(obj, civera_meta=False)
            continue
        if obj.get("_meta") is True:
            _register_header(obj, civera_meta=True)
            continue

        # Civera compact ballot format: {"id": ..., "uuid": ..., "m": bool, "a": bool, "v": [...]}
        if "v" in obj and isinstance(obj.get("v"), list) and "votes" not in obj:
            is_civera = True
            if not civera_jur_resolved and eff_jur == "Macomb County, MI":
                eff_jur = ""
            btype_base = "adjudicated" if obj.get("a") else "standard"
            # Never emit ballot-level batch/tabulator/row or UUID tokens as precinct_name.
            prec = ""
            for item in obj.get("v") or ():
                if not isinstance(item, (list, tuple)) or len(item) < 4:
                    continue
                cid = str(item[0]) if item[0] is not None else ""
                cname = contest_names.get(cid, cid)
                if not cname or is_cvr_meta_column(cname):
                    continue
                rank_val = item[1]
                rank_i = _parse_nonneg_int(rank_val) if rank_val is not None else 0
                btype = f"{btype_base}|rcv_rank_{rank_i}" if rank_i > 0 else btype_base
                party_v = str(item[2] or "").strip()
                cand_id = str(item[3]) if item[3] is not None else ""
                fallback_name = str(item[4]) if len(item) >= 5 and item[4] is not None else cand_id
                fallback_wi = (bool(item[5]) if len(item) >= 6 else False) or bool(
                    _WRITEIN_RE.search(fallback_name)
                )
                dname, is_wi, cand_party = cand_names.get(
                    (cid, cand_id), (fallback_name, fallback_wi, "")
                )
                party = party_v or cand_party
                low = dname.strip().lower()
                is_under = low in _UNDERVOTE_TOKENS
                is_over = low in _OVERVOTE_TOKENS
                sel = "UNDERVOTE" if is_under else ("OVERVOTE" if is_over else dname)
                if not sel:
                    continue
                counts[(prec, btype, cname, sel, party, is_over, is_under, is_wi)] += 1
            continue

        # Macomb Ballot Verifier: {"isAdjudicated", "ballotInternalUuid", "votes": [...]}
        btype = "adjudicated" if obj.get("isAdjudicated") else "standard"
        prec = _macomb_precinct_from_uuid(str(obj.get("ballotInternalUuid") or ""))
        for v in obj.get("votes") or ():
            if not isinstance(v, dict):
                continue
            cid = str(v.get("contestId") or "")
            cname = contest_names.get(cid, cid)
            voted_for = v.get("votedFor") or ()
            if not voted_for:
                counts[(prec, btype, cname, "UNDERVOTE", "", False, True, False)] += 1
                continue
            for vf in voted_for:
                if not isinstance(vf, dict):
                    continue
                cic = vf.get("candidateInContest")
                if not isinstance(cic, dict):
                    continue
                cand_id = str(cic.get("id") or "")
                fallback_name = str(cic.get("displayName") or cand_id)
                fallback_wi = bool(cic.get("isWriteIn") or _WRITEIN_RE.search(fallback_name))
                dname, is_wi, party = cand_names.get(
                    (cid, cand_id), (fallback_name, fallback_wi, "")
                )
                low = dname.strip().lower()
                is_under = low in _UNDERVOTE_TOKENS
                is_over = low in _OVERVOTE_TOKENS
                sel = "UNDERVOTE" if is_under else ("OVERVOTE" if is_over else dname)
                counts[(prec, btype, cname, sel, party, is_over, is_under, is_wi)] += 1

    return _rows_from_counter(
        counts,
        vendor_format="civera_graphql_jsonl" if is_civera else "macomb_ballot_verifier_jsonl",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=eff_jur,
        election_label=eff_label,
        reconciled_vs_official=reconciled_vs_official,
    )


_DOMINION_META_HEADER_TOKENS: tuple[str, ...] = (
    "cvrnumber",
    "tabulatornum",
    "batchid",
    "recordid",
    "imprintedid",
    "countinggroup",
    "precinctportion",
    "ballottype",
    "cast vote record",
)


def _safe_parse_csv_prefix_line(
    line: str,
    delimiter: str,
    *,
    max_chars: int = 16_384,
) -> list[str]:
    """Parse up to ``max_chars`` of a CSV line, handling trailing incomplete quotes cleanly."""
    clipped = line[:max_chars]
    try:
        return next(csv.reader([clipped], delimiter=delimiter), [])
    except csv.Error:
        return [c.strip().strip('"') for c in clipped.split(delimiter)]


def _has_dominion_meta_header_row(row: Sequence[str]) -> bool:
    """Return True when the first 12 cells contain >= 2 Dominion metadata header columns."""
    head_low = [re.sub(r"\s+", " ", c.strip()).lower() for c in row[:12]]
    hits = 0
    for tok in _DOMINION_META_HEADER_TOKENS:
        tok_compact = tok.replace(" ", "")
        if any(tok in cell or tok_compact in cell.replace(" ", "") for cell in head_low):
            hits += 1
            if hits >= 2:
                return True
    return False


def has_dominion_version_header_cue(
    lines: Sequence[str],
    *,
    delimiter: str = ",",
) -> bool:
    """Return True when leading lines carry a Dominion version string plus structural cues.

    Prevents IPv4 / non-CVR lines like ``Scanner1,192.168.1.10,OK`` from matching
    ``_DOMINION_VERSION_RE`` without confirming Dominion multi-row structure across rows 1..5.
    """
    non_empty = [ln for ln in lines[:10] if ln.strip()]
    if len(non_empty) < 4:
        return False
    eff_delim = delimiter or _detect_delimiter([ln[:16_384] for ln in non_empty[:8]])
    r0 = _safe_parse_csv_prefix_line(non_empty[0], eff_delim)
    if not _row_is_dominion_version(r0):
        return False
    r0_non_empty = sum(1 for c in r0 if _normalize_cell_ws(c))

    parsed_after = [_safe_parse_csv_prefix_line(ln, eff_delim) for ln in non_empty[1:6]]
    if not parsed_after:
        return False

    r1 = parsed_after[0]
    r1_low = " ".join(c.lower() for c in r1[:12])
    if "vote for=" in r1_low:
        return True
    if (
        len(r1) > r0_non_empty
        and len(r1) >= 4
        and r1[0].strip() == ""
        and any(c.strip() for c in r1)
    ):
        return True
    for row in parsed_after[1:]:
        low = " ".join(c.lower() for c in row[:12])
        if any(
            tok in low for tok in ("cast vote record", "cvrnumber", "tabulatornum", "imprintedid")
        ):
            return True
    return False


def is_dominion_4row_header_lines(
    lines: Sequence[str],
    *,
    delimiter: str = "",
) -> bool:
    """Detect versioned, version-less, multiline, or reordered/tail Dominion 4/5-row headers."""
    if not lines:
        return False
    sample_phys = [ln[:16_384] for ln in lines[:16] if ln.strip()][:8]
    if len(sample_phys) < 4:
        return False
    eff_delim = delimiter or _detect_delimiter(sample_phys)

    # First try RFC 4180 logical CSV row parsing across multiline quoted headers.
    parsed_logical: list[list[str]] = []
    try:
        parsed_logical = list(itertools.islice(_iter_logical_csv_rows(lines, eff_delim), 8))
    except csv.Error:
        parsed_logical = []

    if len(parsed_logical) >= 4:
        if _extract_dominion_4row_header_block(parsed_logical, allow_tail=False) is not None:
            return True

    # Fallback: clipped single-line prefixes (handles 300+ KiB truncated preview lines).
    parsed = [
        r
        for r in (_safe_parse_csv_prefix_line(ln, eff_delim) for ln in sample_phys)
        if any(c.strip() for c in r)
    ]
    if len(parsed) >= 4:
        if _extract_dominion_4row_header_block(parsed, allow_tail=False) is not None:
            return True
        if has_dominion_version_header_cue(sample_phys, delimiter=eff_delim):
            return True

    # Check trailing rows for sorted-to-EOF Dominion 4-row headers (e.g., Chaves 2020).
    if len(lines) >= 8:
        try:
            tail_logical = list(_iter_logical_csv_rows(list(lines[-24:]), eff_delim))
        except csv.Error:
            tail_logical = []
        if _extract_dominion_4row_header_block(tail_logical, allow_tail=True) is not None:
            return True
    return False


def _sheet_looks_dominion_4row(csv_lines: Sequence[str]) -> bool:
    """Check whether an Excel/CSV sheet uses Dominion 4-row headers across ALL columns."""
    if len(csv_lines) < 5:
        return False
    if is_dominion_4row_header_lines(csv_lines, delimiter=","):
        return True
    rows = [
        r
        for r in (_safe_parse_csv_prefix_line(ln, ",") for ln in csv_lines[:12])
        if any(c.strip() for c in r)
    ][:6]
    if _extract_dominion_4row_header_block(rows, allow_tail=False) is not None:
        return True
    r0_nonempty = [
        c.strip() for c in rows[0] if c.strip() and not c.strip().lower().startswith("unnamed:")
    ]
    r1_low = " ".join(c.lower() for c in rows[1])
    if "vote for=" in r1_low:
        return True
    for i in range(2, min(6, len(rows))):
        low = " ".join(c.lower() for c in rows[i])
        if any(
            tok in low for tok in ("cvrnumber", "tabulatornum", "imprintedid", "cast vote record")
        ):
            if len(r0_nonempty) <= 5:
                return True
    return False


_WINDOWS_IMAGE_MASK_PATH_RE = re.compile(
    r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+?\\)+[^\\/:*?\"<>|\r\n]+?\."
    r"(?:tif|tiff|png|jpe?g|bmp|gif|pdf|json|xml|csv|txt)\b"
    r"|[A-Za-z]:\\[^\s\"':*?<>|\r\n]+",
    re.IGNORECASE,
)


def strip_windows_image_mask_paths(text: str) -> str:
    """Strip Windows NAS / drive paths (e.g. ``C:\\NAS\\...``) from CVR text fields."""
    if not text or ":\\" not in text:
        return text
    return re.sub(r"\s+", " ", _WINDOWS_IMAGE_MASK_PATH_RE.sub("", text)).strip()


def strip_dominion_image_mask_fields(obj: Any) -> Any:
    """Recursively strip ``ImageMask`` keys and Windows NAS paths from Dominion JSON objects."""
    if isinstance(obj, dict):
        return {
            k: strip_dominion_image_mask_fields(v)
            for k, v in obj.items()
            if str(k).lower() != "imagemask"
        }
    if isinstance(obj, list):
        return [strip_dominion_image_mask_fields(v) for v in obj]
    if isinstance(obj, str):
        return strip_windows_image_mask_paths(obj)
    return obj


_NON_CVR_SHEET_NAME_SUBSTRS: tuple[str, ...] = (
    "redacted for privacy",
    "ballots redacted",
    "redacted ballots",
)
_NON_CVR_SHEET_NAME_EXACT: frozenset[str] = frozenset(
    {"readme", "instructions", "notes", "manifest", "summary", "totals"}
)


def _sheet_is_non_cvr_summary(csv_lines: Sequence[str], *, sheet_name: str = "") -> bool:
    """Return True for non-CVR summary/redaction/tabulator/RLA Excel sheets."""
    sn_low = (sheet_name or "").strip().lower()
    if sn_low in _NON_CVR_SHEET_NAME_EXACT or any(
        tok in sn_low for tok in _NON_CVR_SHEET_NAME_SUBSTRS
    ):
        return True
    if not csv_lines:
        return True
    rows = list(itertools.islice(_iter_logical_csv_rows(csv_lines[:20], ","), 12))
    if is_non_cvr_summary_or_log_rows(rows):
        return True
    if rows and not _sheet_looks_dominion_4row(csv_lines):
        hdr = next((r for r in rows[:3] if sum(1 for c in r if c.strip()) >= 2), None)
        if hdr and not is_tidy_long_cvr_header(hdr) and not is_dominion_long_header(hdr):
            non_empty = [c.strip() for c in hdr if c.strip()]
            if non_empty and all(is_cvr_meta_column(c) for c in non_empty):
                return True
    return False


def _trim_trailing_blank_xlsx_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Drop trailing columns whose header AND values are completely blank (e.g. Milwaukee)."""
    out = df
    while out.shape[1] > 1:
        col_vals = out.iloc[:, -1].fillna("").astype(str).str.strip()
        if col_vals.eq("").all():
            out = out.iloc[:, :-1]
        else:
            break
    return out


def aggregate_ess_xlsx_cvr(
    path: Path,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Aggregate ES&S or Dominion Excel (``.xlsx``/``.xls``) CVRs via ``python-calamine``.

    When ANY sheet in a workbook is ``dominion_xlsx_4row``, non-4row auxiliary analyst
    sheets (e.g., Monroe MI ``Worksheet``) are skipped. Non-CVR summary/redaction sheets
    (e.g., San Bernardino ``PrecinctsRedactedFromNov2020CVRReports.xlsx``, Adams CO
    ``ballots redacted for privacy``) are also skipped. Trailing completely blank columns
    (e.g., Milwaukee ``Marked Sheet``) are trimmed while FL Jackson ``Marked Sheet`` files
    lacking ``Precinct``/``Ballot Style`` columns emit canonical rows with ``precinct_name=""``.
    """
    loaded_sheets: list[tuple[str, list[str], str]] = []
    has_dominion_4row_sheet = False

    for sname in list_excel_sheets_calamine(path):
        df = read_excel_calamine(path, sheet_name=sname, header=None, dtype=str)
        if df.empty:
            continue
        df = _trim_trailing_blank_xlsx_columns(df)
        buf = io.StringIO()
        df.fillna("").replace(r"[\r\n]+", " ", regex=True).to_csv(buf, index=False, header=False)
        csv_lines = buf.getvalue().splitlines(keepends=True)
        if not csv_lines:
            continue
        if _sheet_is_non_cvr_summary(csv_lines, sheet_name=sname):
            continue
        if _sheet_looks_dominion_4row(csv_lines):
            has_dominion_4row_sheet = True
            loaded_sheets.append((sname, csv_lines, "dominion_xlsx_4row"))
        else:
            vfmt, _ = sniff_cvr_vendor_and_delimiter(csv_lines, r2_key=source_r2_key)
            if vfmt == "non_cvr_summary":
                continue
            loaded_sheets.append((sname, csv_lines, vfmt))

    frames: list[pd.DataFrame] = []
    for _sname, csv_lines, vfmt in loaded_sheets:
        if has_dominion_4row_sheet and vfmt != "dominion_xlsx_4row":
            continue
        if vfmt == "dominion_xlsx_4row":
            part = aggregate_dominion_4row_csv(
                csv_lines,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                jurisdiction_name=jurisdiction_name,
                election_label=election_label,
                delimiter=",",
                reconciled_vs_official=reconciled_vs_official,
            )
            if not part.empty:
                part["vendor_format"] = "dominion_xlsx_4row"
                frames.append(part)
        else:
            try:
                part = aggregate_cvr_delimited_lines(
                    csv_lines,
                    source_r2_key=source_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    election_label=election_label,
                    delimiter=",",
                    reconciled_vs_official=reconciled_vs_official,
                )
            except ValueError:
                continue
            if not part.empty:
                if vfmt == "ess_cvr_csv":
                    part["vendor_format"] = "ess_cvr_xlsx"
                frames.append(part)
    if not frames:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    return (
        pd.concat(frames, ignore_index=True)
        .groupby(
            [c for c in CVR_CANONICAL_COLUMNS if c != "votes"],
            dropna=False,
            as_index=False,
        )["votes"]
        .sum()
    )


def is_votekit_non_cvr_member(member_path: str) -> bool:
    """Return True for VoteKit repo test fixtures / non-CVR pref-profile text members."""
    nl = (member_path or "").replace("\\", "/").lower()
    base = nl.rsplit("/", 1)[-1]
    return (
        "cleaned_votekit_pref_profile" in base
        or "raw_votekit_format" in base
        or ("votekit" in nl and ("/tests/" in nl or "_condensed.csv" in base))
        or "/load_ranking_csv/" in nl
    )


def _decompress_manifest_bytes(raw: bytes) -> bytes | None:
    """Decompress optional gzip/bz2 Dominion manifest bytes; return None if corrupt."""
    if raw[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(raw)
        except (OSError, EOFError, zlib.error):
            return None
    if raw[:3] == b"BZh":
        try:
            return bz2.decompress(raw)
        except (OSError, EOFError, ValueError):
            return None
    return raw


def _merge_dominion_manifest_bytes(raw_bytes: bytes, target: dict[str, str]) -> None:
    decompressed = _decompress_manifest_bytes(raw_bytes)
    if decompressed is None:
        return
    try:
        doc = json.loads(decompressed.decode("utf-8-sig", errors="replace"))
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return
    items = doc.get("List") if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
    for it in items or ():
        if isinstance(it, dict) and it.get("Id") is not None:
            target[str(it["Id"])] = str(it.get("Description") or it.get("Name") or it["Id"])


def load_dominion_manifest_bundle_from_mapping(
    named_bytes: Mapping[str, bytes],
) -> tuple[tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]], tuple[str, str]]:
    """Load Dominion ``*Manifest.json(.gz)`` lookups + event metadata from named payloads."""
    contests: dict[str, str] = {}
    candidates: dict[str, str] = {}
    precincts: dict[str, str] = {}
    fallback_precincts: dict[str, str] = {}
    groups: dict[str, str] = {}
    ev_label = ""
    ev_jur = ""

    for name, raw in named_bytes.items():
        suffix_name = extract_dominion_manifest_name(name)
        if suffix_name is None:
            continue
        payload = _decompress_manifest_bytes(raw)
        if payload is None:
            continue
        if suffix_name == "contestmanifest.json":
            _merge_dominion_manifest_bytes(payload, contests)
        elif suffix_name == "candidatemanifest.json":
            _merge_dominion_manifest_bytes(payload, candidates)
        elif suffix_name == "precinctportionmanifest.json":
            _merge_dominion_manifest_bytes(payload, precincts)
        elif suffix_name == "precinctmanifest.json":
            _merge_dominion_manifest_bytes(payload, fallback_precincts)
        elif suffix_name in ("countinggroupmanifest.json", "ballottypemanifest.json"):
            _merge_dominion_manifest_bytes(payload, groups)
        elif suffix_name == "electioneventmanifest.json" and not ev_label:
            ev_label, ev_jur = parse_dominion_election_event_manifest(payload)

    for k, v in fallback_precincts.items():
        precincts.setdefault(k, v)

    return (contests, candidates, precincts, groups), (ev_label, ev_jur)


def load_dominion_manifest_bundle_from_zip(
    zf: zipfile.ZipFile,
    *,
    skipped_members: list[dict[str, Any]] | None = None,
    _depth: int = 0,
    _max_depth: int = 2,
    _max_nested_bytes: int = 256 * 1024 * 1024,
) -> tuple[tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]], tuple[str, str]]:
    """Recursively load Dominion ``*Manifest.json`` lookups + event metadata from a ZIP."""
    contests: dict[str, str] = {}
    candidates: dict[str, str] = {}
    precincts: dict[str, str] = {}
    fallback_precincts: dict[str, str] = {}
    groups: dict[str, str] = {}
    ev_label = ""
    ev_jur = ""

    def _safe_read_manifest(mname: str) -> bytes | None:
        try:
            return zf.read(mname)
        except (KeyError, OSError, EOFError, zlib.error, zipfile.BadZipFile) as exc:
            if skipped_members is not None:
                skipped_members.append({"member": mname, "error": str(exc)})
            return None

    for mname in zf.namelist():
        nl = mname.replace("\\", "/").lower()
        base = _member_basename_lower(mname)
        if nl.endswith("/") or nl.startswith("__macosx/") or base.startswith("._"):
            continue
        suffix_name = extract_dominion_manifest_name(mname)
        if suffix_name == "contestmanifest.json":
            raw = _safe_read_manifest(mname)
            if raw is not None:
                _merge_dominion_manifest_bytes(raw, contests)
        elif suffix_name == "candidatemanifest.json":
            raw = _safe_read_manifest(mname)
            if raw is not None:
                _merge_dominion_manifest_bytes(raw, candidates)
        elif suffix_name == "precinctportionmanifest.json":
            raw = _safe_read_manifest(mname)
            if raw is not None:
                _merge_dominion_manifest_bytes(raw, precincts)
        elif suffix_name == "precinctmanifest.json":
            raw = _safe_read_manifest(mname)
            if raw is not None:
                _merge_dominion_manifest_bytes(raw, fallback_precincts)
        elif suffix_name in ("countinggroupmanifest.json", "ballottypemanifest.json"):
            raw = _safe_read_manifest(mname)
            if raw is not None:
                _merge_dominion_manifest_bytes(raw, groups)
        elif suffix_name == "electioneventmanifest.json" and not ev_label:
            raw = _safe_read_manifest(mname)
            if raw is not None:
                ev_label, ev_jur = parse_dominion_election_event_manifest(raw)

    if _depth < _max_depth:
        for mname in zf.namelist():
            nl = mname.replace("\\", "/").lower()
            base = _member_basename_lower(mname)
            if nl.endswith("/") or nl.startswith("__macosx/") or base.startswith("._"):
                continue
            if not nl.endswith(".zip"):
                continue
            try:
                info = zf.getinfo(mname)
                if info.file_size > _max_nested_bytes:
                    continue
                with zipfile.ZipFile(io.BytesIO(zf.read(mname))) as nzf:
                    (nc, ncand, np, ncg), (nel, nej) = load_dominion_manifest_bundle_from_zip(
                        nzf,
                        skipped_members=skipped_members,
                        _depth=_depth + 1,
                        _max_depth=_max_depth,
                        _max_nested_bytes=_max_nested_bytes,
                    )
                for src, dst in (
                    (nc, contests),
                    (ncand, candidates),
                    (np, precincts),
                    (ncg, groups),
                ):
                    for k, v in src.items():
                        dst.setdefault(k, v)
                if nel and not ev_label:
                    ev_label = nel
                if nej and not ev_jur:
                    ev_jur = nej
            except (KeyError, OSError, EOFError, zlib.error, zipfile.BadZipFile):
                continue

    for k, v in fallback_precincts.items():
        precincts.setdefault(k, v)

    return (contests, candidates, precincts, groups), (ev_label, ev_jur)


def _load_dominion_zip_lookups(
    zf: zipfile.ZipFile,
    *,
    skipped_members: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
    """Read optional Dominion manifest lookup tables inside a CVR ZIP (incl. nested ZIPs)."""
    lookups, _ = load_dominion_manifest_bundle_from_zip(zf, skipped_members=skipped_members)
    return lookups


def open_text_lines_from_bytes(data: bytes, *, hint_encoding: str = "") -> list[str]:
    """Decode raw CSV/gzip-CSV bytes cleanly (UTF-16/UTF-8 safe, fails on binary)."""
    return decode_text_bytes(data, hint_encoding=hint_encoding).splitlines()


_MAX_NESTED_ZIP_BYTES = 256 * 1024 * 1024
_MAX_NESTED_ZIP_DEPTH = 2


def aggregate_cvr_zip_bytes(
    zip_bytes: bytes,
    *,
    source_r2_key: str,
    vendor_format: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    license_class: str = "open_academic_civic",
    quarantine_reason: str = "",
    extra_quarantine_keys: dict[str, str] | None = None,
    enforce_license_gate: bool = True,
    reconciled_vs_official: bool = False,
    external_dominion_lookups: tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]
    | None = None,
    external_election_meta: tuple[str, str] | None = None,
    _depth: int = 0,
    _outer_lookups: tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]
    | None = None,
) -> pd.DataFrame:
    """Aggregate all matching CVR members inside a ZIP archive (incl. bounded nested ZIPs)."""
    if _depth == 0:
        assert_cvr_source_allowed(
            source_r2_key,
            license_class=license_class,
            quarantine_reason=quarantine_reason,
            extra_quarantine_keys=extra_quarantine_keys,
            enforce_license_gate=enforce_license_gate,
        )
    frames: list[pd.DataFrame] = []
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    with zf_ctx as zf:
        (c_map, cand_map, p_map, cg_map), (manifest_label, manifest_jur) = (
            load_dominion_manifest_bundle_from_zip(
                zf, _depth=_depth, _max_depth=_MAX_NESTED_ZIP_DEPTH
            )
        )
        # Merge external (split FOIA) and outer-ZIP lookups as defaults overridden by local.
        if external_dominion_lookups is not None:
            ec, ecand, ep, ecg = external_dominion_lookups
            c_map = {**ec, **c_map}
            cand_map = {**ecand, **cand_map}
            p_map = {**ep, **p_map}
            cg_map = {**ecg, **cg_map}
        if _outer_lookups is not None:
            oc, ocand, op, ocg = _outer_lookups
            c_map = {**oc, **c_map}
            cand_map = {**ocand, **cand_map}
            p_map = {**op, **p_map}
            cg_map = {**ocg, **cg_map}
        merged_lookups = (c_map, cand_map, p_map, cg_map)

        ext_label, ext_jur = external_election_meta or ("", "")
        eff_dom_label = manifest_label or ext_label or election_label
        eff_dom_jur = manifest_jur or ext_jur or jurisdiction_name
        xml_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
        dom_raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = (
            Counter()
        )
        dom_ranks_by_contest: dict[str, set[int]] = defaultdict(set)
        dom_election_hint = ""
        dom_jur_hint = ""
        candidacy_lookup: dict[str, str] = {}
        for name in zf.namelist():
            nl = name.replace("\\", "/").lower()
            base = _member_basename_lower(name)
            if nl.endswith("/") or nl.startswith("__macosx/") or base.startswith("._"):
                continue
            if is_cvr_lookup_member(name):
                try:
                    candidacy_lookup.update(load_candidacy_id_lookup(zf.read(name)))
                except (ValueError, json.JSONDecodeError, OSError, UnicodeDecodeError):
                    continue

        def _append_delimited_member(raw_member: bytes) -> None:
            try:
                text = decode_text_bytes(raw_member)
                lines = text.splitlines(keepends=True)
            except (ValueError, OSError, EOFError):
                return
            try:
                if vendor_format == "dominion_csv_4row" and _sheet_looks_dominion_4row(lines):
                    frames.append(
                        aggregate_dominion_4row_csv(
                            lines,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                            election_label=election_label,
                            reconciled_vs_official=reconciled_vs_official,
                        )
                    )
                else:
                    frames.append(
                        aggregate_cvr_delimited_lines(
                            lines,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                            election_label=election_label,
                            reconciled_vs_official=reconciled_vs_official,
                        )
                    )
            except ValueError:
                return

        for name in zf.namelist():
            nl = name.replace("\\", "/").lower()
            base = _member_basename_lower(name)
            if nl.endswith("/") or nl.startswith("__macosx/") or base.startswith("._"):
                continue
            if is_cvr_lookup_member(name):
                continue
            if nl.endswith(".zip") and _depth < _MAX_NESTED_ZIP_DEPTH:
                try:
                    info = zf.getinfo(name)
                    if info.file_size > _MAX_NESTED_ZIP_BYTES:
                        continue
                    nested_bytes = zf.read(name)
                    # Re-detect nested ZIP vendor format (e.g., San Bernardino Dominion JSON inside
                    # nested Archive NN.zip!).
                    nested_vfmt = vendor_format
                    try:
                        with zipfile.ZipFile(io.BytesIO(nested_bytes)) as nzf:
                            n_names = [
                                m.lower()
                                for m in nzf.namelist()
                                if not m.endswith("/") and "__macosx/" not in m.lower()
                            ]
                            if any(
                                m.endswith("manifest.json")
                                or "cvrexport" in m
                                and m.endswith(".json")
                                for m in n_names
                            ):
                                nested_vfmt = "dominion_json_cvr"
                            elif any(m.endswith(".xml") for m in n_names):
                                nested_vfmt = "hart_or_nist_xml"
                    except zipfile.BadZipFile:
                        continue
                    nested_df = aggregate_cvr_zip_bytes(
                        nested_bytes,
                        source_r2_key=source_r2_key,
                        vendor_format=nested_vfmt,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=eff_dom_jur,
                        election_label=eff_dom_label,
                        license_class=license_class,
                        quarantine_reason=quarantine_reason,
                        extra_quarantine_keys=extra_quarantine_keys,
                        enforce_license_gate=enforce_license_gate,
                        reconciled_vs_official=reconciled_vs_official,
                        _depth=_depth + 1,
                        _outer_lookups=merged_lookups,
                    )
                    if not nested_df.empty:
                        frames.append(nested_df)
                except (ValueError, OSError, EOFError, zlib.error, zipfile.BadZipFile):
                    continue
                continue
            if nl.endswith(
                (
                    ".xlsx",
                    ".xls",
                    ".xlsm",
                    ".xlsb",
                    ".ods",
                    ".xlsx.gz",
                    ".xls.gz",
                    ".xlsm.gz",
                    ".xlsx.bz2",
                    ".xls.bz2",
                    ".xlsm.bz2",
                )
            ):
                try:
                    raw_member = zf.read(name)
                    if nl.endswith(".gz") or raw_member[:2] == b"\x1f\x8b":
                        raw_member = gzip.decompress(raw_member)
                    elif nl.endswith(".bz2") or raw_member[:3] == b"BZh":
                        raw_member = bz2.decompress(raw_member)
                except (ValueError, OSError, EOFError, zlib.error, zipfile.BadZipFile):
                    continue
                if is_excel_payload_bytes(raw_member[:8], r2_key=name):
                    base_excel = re.sub(r"\.(?:gz|bz2)$", "", nl)
                    suffix = Path(base_excel).suffix
                    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
                        tf.write(raw_member)
                        tmp_xlsx = Path(tf.name)
                    try:
                        frames.append(
                            aggregate_ess_xlsx_cvr(
                                tmp_xlsx,
                                source_r2_key=source_r2_key,
                                source_sha256=source_sha256,
                                source_trust=source_trust,
                                jurisdiction_name=jurisdiction_name,
                                election_label=election_label,
                                reconciled_vs_official=reconciled_vs_official,
                            )
                        )
                    finally:
                        tmp_xlsx.unlink(missing_ok=True)
                else:
                    _append_delimited_member(raw_member)
            elif vendor_format == "hart_or_nist_xml" and nl.endswith(
                (".xml", ".xml.gz", ".xml.bz2")
            ):
                try:
                    raw_xml = zf.read(name)
                    if nl.endswith(".gz") or raw_xml[:2] == b"\x1f\x8b":
                        raw_xml = gzip.decompress(raw_xml)
                    elif nl.endswith(".bz2") or raw_xml[:3] == b"BZh":
                        raw_xml = bz2.decompress(raw_xml)
                    accumulate_nist_or_hart_xml_into(raw_xml, xml_counts)
                except ValueError as exc:
                    if any(tok in str(exc) for tok in ("pii", "Refusing", "Unsafe")):
                        raise
                    continue
                except (ET.ParseError, OSError, EOFError, zlib.error, zipfile.BadZipFile):
                    continue
            elif vendor_format == "dominion_json_cvr" and nl.endswith(
                (".json", ".json.gz", ".json.bz2")
            ):
                base = _member_basename_lower(name)
                if "manifest" in base:
                    continue
                try:
                    raw_json = zf.read(name)
                    if nl.endswith(".gz") or raw_json[:2] == b"\x1f\x8b":
                        raw_json = gzip.decompress(raw_json)
                    elif nl.endswith(".bz2") or raw_json[:3] == b"BZh":
                        raw_json = bz2.decompress(raw_json)
                    hint_label, hint_jur = accumulate_dominion_json_cvr_into(
                        raw_json,
                        dom_raw_counts,
                        dom_ranks_by_contest,
                        contest_lookup=c_map,
                        candidate_lookup=cand_map,
                        precinct_lookup=p_map,
                        counting_group_lookup=cg_map,
                    )
                except ValueError as exc:
                    if any(tok in str(exc) for tok in ("pii", "Refusing", "Unsafe")):
                        raise
                    continue
                except (json.JSONDecodeError, OSError, EOFError, zlib.error, zipfile.BadZipFile):
                    continue
                if not dom_election_hint and hint_label:
                    dom_election_hint = hint_label
                if not dom_jur_hint and hint_jur:
                    dom_jur_hint = hint_jur
            elif nl.endswith(
                (
                    ".csv",
                    ".tsv",
                    ".txt",
                    ".csv.gz",
                    ".tsv.gz",
                    ".txt.gz",
                    ".csv.bz2",
                    ".tsv.bz2",
                    ".txt.bz2",
                )
            ):
                # Skip VoteKit non-CVR pref-profile text files, pytest fixtures, and ClearBallot
                # lookup sidecars inside CVR/code-repo ZIPs.
                if is_votekit_non_cvr_member(name) or is_clearballot_sidecar_member(name):
                    continue
                try:
                    raw_member = zf.read(name)
                    if nl.endswith(".gz") or raw_member[:2] == b"\x1f\x8b":
                        raw_member = gzip.decompress(raw_member)
                    elif nl.endswith(".bz2") or raw_member[:3] == b"BZh":
                        raw_member = bz2.decompress(raw_member)
                except (ValueError, OSError, EOFError):
                    continue
                _append_delimited_member(raw_member)
    if xml_counts:
        frames.append(
            finalize_nist_or_hart_xml_counts(
                xml_counts,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                jurisdiction_name=jurisdiction_name,
                election_label=election_label,
                reconciled_vs_official=reconciled_vs_official,
            )
        )
    if dom_raw_counts:
        frames.append(
            finalize_dominion_json_counts(
                dom_raw_counts,
                dom_ranks_by_contest,
                source_r2_key=source_r2_key,
                source_sha256=source_sha256,
                source_trust=source_trust,
                jurisdiction_name=eff_dom_jur or dom_jur_hint,
                election_label=eff_dom_label or dom_election_hint,
                reconciled_vs_official=reconciled_vs_official,
            )
        )
    non_empty = [f for f in frames if not f.empty]
    if not non_empty:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    combined = pd.concat(non_empty, ignore_index=True)
    if candidacy_lookup:
        combined = apply_candidacy_id_lookup(combined, candidacy_lookup)
    return combined.groupby(
        [c for c in CVR_CANONICAL_COLUMNS if c != "votes"],
        dropna=False,
        as_index=False,
    )["votes"].sum()


_LA_VSAP_GENERIC_COL_RE = re.compile(
    r"^(?:selections?|choices?|candidates?|marks?|votes?|tall(?:y|ies)|"
    r"(?:col|field|mark|choice|selection|vote)[_\s]*\d+)$",
    re.IGNORECASE,
)
_LA_VSAP_LIST_SPLIT_RE = re.compile(r"[;,|\s]+")


def _normalize_la_vsap_code_entry(
    entry: Any,
) -> tuple[str, str, str]:
    """Normalize a LA VSAP codebook value into ``(contest_name, selection_name, party)``."""
    if isinstance(entry, str):
        return ("", _normalize_cell_ws(entry), "")
    if isinstance(entry, (tuple, list)):
        if len(entry) >= 3:
            return (
                _normalize_cell_ws(str(entry[0] or "")),
                _normalize_cell_ws(str(entry[1] or "")),
                _normalize_cell_ws(str(entry[2] or "")),
            )
        if len(entry) == 2:
            return (
                _normalize_cell_ws(str(entry[0] or "")),
                _normalize_cell_ws(str(entry[1] or "")),
                "",
            )
        if len(entry) == 1:
            return ("", _normalize_cell_ws(str(entry[0] or "")), "")
    if isinstance(entry, Mapping):
        return (
            _normalize_cell_ws(str(entry.get("contest_name") or entry.get("contest") or "")),
            _normalize_cell_ws(
                str(
                    entry.get("selection_name")
                    or entry.get("candidate_name")
                    or entry.get("name")
                    or ""
                )
            ),
            _normalize_cell_ws(str(entry.get("party") or "")),
        )
    return ("", _normalize_cell_ws(str(entry or "")), "")


def load_la_vsap_candidate_codes(raw_bytes: bytes) -> dict[str, tuple[str, str, str]]:
    """Parse LA VSAP ``CandidateCodes.csv(.gz)`` -> ``code: (contest_name, selection, party)``.

    Supports both LA's duplicate-header ``code,name,name[,party]`` layout (automatically
    disambiguating the lower-cardinality contest column from the higher-cardinality candidate
    column) and explicit ``(contest_id, candidate_id, contest_name, candidate_name[, party])``
    or 2-column ``(code, name)`` CSVs.
    """
    if not raw_bytes:
        return {}
    text = decode_text_bytes(raw_bytes)
    raw_lines = [ln for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return {}
    delim = _detect_delimiter(raw_lines)
    rows = list(_iter_logical_csv_rows(raw_lines, delim))
    if len(rows) < 2:
        return {}

    header = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in rows[0]]
    norm_headers = [_norm_header_key(c) for c in header]
    data_rows = rows[1:]

    def _find_idx(*targets: str, exclude: set[int] | None = None) -> int | None:
        ex = exclude or set()
        for t in targets:
            for i, nk in enumerate(norm_headers):
                if i not in ex and nk == t:
                    return i
        return None

    code_idx = _find_idx(
        "candidatecode", "code", "candidateid", "candidacyid", "choiceid", "selectionid", "id"
    )
    contest_id_idx = _find_idx(
        "contestid", "contestcode", exclude={code_idx} if code_idx is not None else set()
    )
    contest_name_idx = _find_idx("contestname", "contest", "racename", "race", "office")
    cand_name_idx = _find_idx(
        "candidatename", "selectionname", "choicename", "candidate", "selection", "choice"
    )
    party_idx = _find_idx("party", "partyname", "partyabbr", "politicalparty")

    if code_idx is None:
        code_idx = 0

    # Handle duplicate "name,name" columns (LA VSAP CandidateCodes.csv.gz) or generic "name".
    used = {
        i
        for i in (code_idx, contest_id_idx, contest_name_idx, cand_name_idx, party_idx)
        if i is not None
    }
    name_indices = [
        i
        for i, nk in enumerate(norm_headers)
        if i not in used and nk in ("name", "title", "description", "label")
    ]
    if contest_name_idx is None and cand_name_idx is None:
        if len(name_indices) >= 2:
            i0, i1 = name_indices[0], name_indices[1]
            u0 = {
                _normalize_cell_ws(_unwrap_excel_formula(r[i0]))
                for r in data_rows
                if i0 < len(r) and _normalize_cell_ws(_unwrap_excel_formula(r[i0]))
            }
            u1 = {
                _normalize_cell_ws(_unwrap_excel_formula(r[i1]))
                for r in data_rows
                if i1 < len(r) and _normalize_cell_ws(_unwrap_excel_formula(r[i1]))
            }
            if len(data_rows) >= 2 and len(u1) < len(u0):
                contest_name_idx, cand_name_idx = i1, i0
            else:
                contest_name_idx, cand_name_idx = i0, i1
        elif len(name_indices) == 1:
            cand_name_idx = name_indices[0]
        else:
            rem = [i for i in range(len(header)) if i not in used]
            if len(rem) >= 2:
                contest_name_idx, cand_name_idx = rem[0], rem[1]
            elif len(rem) == 1:
                cand_name_idx = rem[0]
    elif contest_name_idx is not None and cand_name_idx is None and name_indices:
        cand_name_idx = name_indices[0]
    elif cand_name_idx is not None and contest_name_idx is None and name_indices:
        contest_name_idx = name_indices[0]

    if cand_name_idx is None:
        return {}

    lookup: dict[str, tuple[str, str, str]] = {}
    for r in data_rows:
        if code_idx >= len(r):
            continue
        raw_code = _normalize_lookup_id(_unwrap_excel_formula(r[code_idx]))
        if not raw_code:
            continue
        c_name = (
            _normalize_cell_ws(_unwrap_excel_formula(r[contest_name_idx]))
            if contest_name_idx is not None and contest_name_idx < len(r)
            else ""
        )
        s_name = (
            _normalize_cell_ws(_unwrap_excel_formula(r[cand_name_idx]))
            if cand_name_idx < len(r)
            else ""
        )
        party = (
            _normalize_cell_ws(_unwrap_excel_formula(r[party_idx]))
            if party_idx is not None and party_idx < len(r)
            else ""
        )
        if not s_name:
            continue
        entry = (c_name, s_name, party)
        lookup[raw_code] = entry
        if raw_code.isdigit():
            lookup.setdefault(raw_code.lstrip("0") or "0", entry)
        if contest_id_idx is not None and contest_id_idx < len(r):
            cid = _normalize_lookup_id(_unwrap_excel_formula(r[contest_id_idx]))
            if cid:
                lookup[f"{cid}:{raw_code}"] = entry
                if cid.isdigit() and raw_code.isdigit():
                    lookup.setdefault(
                        f"{cid.lstrip('0') or '0'}:{raw_code.lstrip('0') or '0'}", entry
                    )
    return lookup


_LA_VSAP_NUMERIC_CODE_RE = re.compile(r"^\d+(?:\.0+)?$")


def _is_la_vsap_numeric_code(tok: str) -> bool:
    """Return True for integer or float-formatted numeric VSAP codes (e.g. ``9999.0``)."""
    return bool(_LA_VSAP_NUMERIC_CODE_RE.match((tok or "").strip()))


def _split_la_vsap_tokens(
    cell_val: str, norm_codes: Mapping[str, tuple[str, str, str]]
) -> list[str]:
    """Split a LA VSAP cell into candidate-code or selection tokens."""
    s = _normalize_cell_ws(cell_val)
    if not s:
        return []
    if s in norm_codes or (s.isdigit() and (s.lstrip("0") or "0") in norm_codes):
        return [s]
    low = s.lower()
    if low in _UNDERVOTE_TOKENS or low in _OVERVOTE_TOKENS:
        return [s]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [
            t.strip().strip("'\"")
            for t in _LA_VSAP_LIST_SPLIT_RE.split(inner)
            if t.strip().strip("'\"")
        ]
    if ";" in s or "|" in s:
        return [t.strip() for t in re.split(r"[;|]+", s) if t.strip()]
    # Bracketless comma-separated numeric/code tokens (e.g. "1001,1002" or "1001, 1002.0")
    if "," in s:
        parts = [p.strip().strip("'\"") for p in s.split(",") if p.strip().strip("'\"")]
        if len(parts) >= 2 and all(
            _is_la_vsap_numeric_code(p)
            or _normalize_lookup_id(p) in norm_codes
            or p.lower() in _UNDERVOTE_TOKENS
            or p.lower() in _OVERVOTE_TOKENS
            for p in parts
        ):
            return parts
    # Space-separated numeric codes (e.g. "1001 1002 1005")
    if " " in s:
        parts = [p.strip() for p in s.split() if p.strip()]
        if parts and all(_is_la_vsap_numeric_code(p) or p in norm_codes for p in parts):
            return parts
    return [s]


def parse_la_vsap_cvr_bytes(
    raw_bytes: bytes,
    candidate_codes: Mapping[str, Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "Los Angeles County, CA",
    election_label: str = "",
    reconciled_vs_official: bool = False,
    max_numeric_selection_ratio: float = 0.05,
) -> pd.DataFrame:
    """Stream-parse LA VSAP CVR CSV(.gz) using ``CandidateCodes`` and fail closed on unmapped IDs.

    Ignores ``BoxNumber`` and other scanner/ballot metadata columns, decodes wide contest cells,
    binary-marked code headers, or encoded tally-array tokens via ``candidate_codes``, and raises
    ``ValueError`` if ``candidate_codes`` is empty, if a generic selections column resolves a
    code lacking ``contest_name``, or if non-undervote/overvote numeric-only / unmapped
    ``selection_name`` votes exceed ``max_numeric_selection_ratio`` (default 5%).
    """
    if not candidate_codes:
        raise ValueError("la_vsap_empty_candidate_codes")

    norm_codes: dict[str, tuple[str, str, str]] = {}
    for raw_k, raw_v in candidate_codes.items():
        nk = _normalize_lookup_id(str(raw_k))
        if not nk:
            continue
        norm_v = _normalize_la_vsap_code_entry(raw_v)
        if not norm_v[1]:
            continue
        norm_codes[nk] = norm_v
        if nk.isdigit():
            norm_codes.setdefault(nk.lstrip("0") or "0", norm_v)

    if not norm_codes:
        raise ValueError("la_vsap_empty_candidate_codes")

    assert_cvr_source_allowed(source_r2_key, allow_la_vsap_codebook=True)

    text = decode_text_bytes(raw_bytes)
    lines = text.splitlines(keepends=True)
    sample_phys = [ln[:16_384] for ln in lines[:12] if ln.strip()][:8]
    if not sample_phys:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    eff_delim = _detect_delimiter(sample_phys)

    row_iter = _iter_logical_csv_rows(lines, eff_delim)
    try:
        header_raw = next(row_iter)
    except StopIteration:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    header = _strip_header_bom(header_raw)
    norm_keys = [_norm_header_key(c) for c in header]

    prec_idx = next(
        (
            i
            for i, k in enumerate(norm_keys)
            if k in ("precinct", "precinctname", "precinctportion", "precinctid")
        ),
        next((i for i, k in enumerate(norm_keys) if k == "reportinggroup"), None),
    )
    btype_idx = next(
        (
            i
            for i, k in enumerate(norm_keys)
            if i != prec_idx
            and k in ("ballottype", "ballotstyle", "countinggroup", "votingtype", "reportinggroup")
        ),
        None,
    )

    def _lookup_code(tok: str, col_hint: str = "") -> tuple[str, str, str] | None:
        nt = _normalize_lookup_id(tok)
        if not nt:
            return None
        if col_hint:
            nc = _normalize_lookup_id(col_hint)
            if f"{nc}:{nt}" in norm_codes:
                return norm_codes[f"{nc}:{nt}"]
            if nc.isdigit() and nt.isdigit():
                k2 = f"{nc.lstrip('0') or '0'}:{nt.lstrip('0') or '0'}"
                if k2 in norm_codes:
                    return norm_codes[k2]
        if nt in norm_codes:
            return norm_codes[nt]
        if nt.isdigit():
            stripped = nt.lstrip("0") or "0"
            if stripped in norm_codes:
                return norm_codes[stripped]
        return None

    # Classify non-metadata value columns.
    value_cols: list[tuple[int, str, tuple[str, str, str] | None, bool]] = []
    for i, raw_col in enumerate(header):
        if i in (prec_idx, btype_idx):
            continue
        col_clean = raw_col.strip()
        if not col_clean:
            continue
        hdr_code_match = _lookup_code(col_clean)
        if hdr_code_match is None and is_cvr_meta_column(col_clean):
            continue
        is_generic = bool(_LA_VSAP_GENERIC_COL_RE.match(col_clean))
        value_cols.append((i, col_clean, hdr_code_match, is_generic))

    if not value_cols:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    non_special_votes = 0
    numeric_only_votes = 0

    for row in row_iter:
        prec = (
            _normalize_cell_ws(_unwrap_excel_formula(row[prec_idx]))
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype = (
            _normalize_cell_ws(_unwrap_excel_formula(row[btype_idx]))
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        for i, col_clean, hdr_code_match, is_generic in value_cols:
            if i >= len(row):
                continue
            raw_cell = _normalize_cvr_mark_value(row[i])
            if not raw_cell:
                continue
            # Case 1: Column header itself is a candidate code with binary mark cell (0/1/X).
            if hdr_code_match is not None:
                low_c = raw_cell.lower()
                if low_c == "0" or low_c in _FALSY_VOTE_TOKENS:
                    continue
                if low_c in _ACTIVE_MARK_TOKENS:
                    c_name, s_name, party = hdr_code_match
                    eff_contest = c_name or col_clean
                    if not eff_contest or is_cvr_meta_column(eff_contest):
                        continue
                    s_low = s_name.lower()
                    is_over = s_low in _OVERVOTE_TOKENS
                    is_under = s_low in _UNDERVOTE_TOKENS
                    is_wi = bool(_WRITEIN_RE.search(s_name))
                    eff_sel = "OVERVOTE" if is_over else ("UNDERVOTE" if is_under else s_name)
                    counts[
                        (prec, btype, eff_contest, eff_sel, party, is_over, is_under, is_wi)
                    ] += 1
                    if not is_over and not is_under:
                        non_special_votes += 1
                        if _is_la_vsap_numeric_code(eff_sel):
                            numeric_only_votes += 1
                    continue

            # Case 2: Cell holds 1 or more candidate codes (or explicit undervote/overvote).
            for tok in _split_la_vsap_tokens(raw_cell, norm_codes):
                t_low = tok.lower()
                if t_low in _UNDERVOTE_TOKENS:
                    if not is_generic and not is_cvr_meta_column(col_clean):
                        counts[(prec, btype, col_clean, "UNDERVOTE", "", False, True, False)] += 1
                    continue
                if t_low in _OVERVOTE_TOKENS:
                    if not is_generic and not is_cvr_meta_column(col_clean):
                        counts[(prec, btype, col_clean, "OVERVOTE", "", True, False, False)] += 1
                    continue
                resolved = _lookup_code(tok, col_hint=col_clean if not is_generic else "")
                if resolved is not None:
                    c_name, s_name, party = resolved
                    if is_generic and not c_name:
                        raise ValueError(
                            f"la_vsap_missing_contest_name_for_generic_column: "
                            f"code={tok!r} in column={col_clean!r} resolved to {s_name!r} "
                            f"without contest_name in {source_r2_key!r}"
                        )
                    eff_contest = c_name or col_clean
                    if not eff_contest or is_cvr_meta_column(eff_contest):
                        continue
                    s_low = s_name.lower()
                    is_over = s_low in _OVERVOTE_TOKENS
                    is_under = s_low in _UNDERVOTE_TOKENS
                    is_wi = bool(_WRITEIN_RE.search(s_name))
                    eff_sel = "OVERVOTE" if is_over else ("UNDERVOTE" if is_under else s_name)
                    counts[
                        (prec, btype, eff_contest, eff_sel, party, is_over, is_under, is_wi)
                    ] += 1
                    if not is_over and not is_under:
                        non_special_votes += 1
                        if _is_la_vsap_numeric_code(eff_sel):
                            numeric_only_votes += 1
                else:
                    eff_contest = col_clean if not is_generic else "UNMAPPED_VSAP_CONTEST"
                    if is_cvr_meta_column(eff_contest):
                        continue
                    is_wi = bool(_WRITEIN_RE.search(tok))
                    counts[(prec, btype, eff_contest, tok, "", False, False, is_wi)] += 1
                    non_special_votes += 1
                    if eff_contest == "UNMAPPED_VSAP_CONTEST" or _is_la_vsap_numeric_code(tok):
                        numeric_only_votes += 1

    if non_special_votes > 0:
        ratio = numeric_only_votes / non_special_votes
        if ratio > max_numeric_selection_ratio:
            raise ValueError(
                f"la_vsap_unmapped_numeric_selections_exceeded: ratio={ratio:.4f} "
                f"> {max_numeric_selection_ratio:.4f} "
                f"({numeric_only_votes}/{non_special_votes} votes in {source_r2_key!r})"
            )

    return _rows_from_counter(
        counts,
        vendor_format="la_vsap_cvr",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
    )


_EXCEL_MONTH_ABBR_TO_NUM: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_EXCEL_DAY_MON_RE = re.compile(
    r"^(\d{1,2})[\-/ ](Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)$",
    re.IGNORECASE,
)
_EXCEL_MON_DAY_RE = re.compile(
    r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[\-/ ](\d{1,2})$",
    re.IGNORECASE,
)
_RCV_RANK_SUFFIX_RE = re.compile(r"\|rcv_rank_\d+$", re.IGNORECASE)


def _unmangle_excel_date_precinct_candidates(token: str) -> tuple[int, int, list[str]] | None:
    """Return ``(month, day, candidates)`` for an Excel-mangled date token like ``2-Dec``."""
    s = _normalize_cell_ws(token)
    if not s:
        return None
    m1 = _EXCEL_DAY_MON_RE.match(s)
    if m1 is not None:
        day = int(m1.group(1))
        month = _EXCEL_MONTH_ABBR_TO_NUM[m1.group(2).lower()]
    else:
        m2 = _EXCEL_MON_DAY_RE.match(s)
        if m2 is None:
            return None
        month = _EXCEL_MONTH_ABBR_TO_NUM[m2.group(1).lower()]
        day = int(m2.group(2))
    if not (1 <= day <= 31):
        return None
    cands = list(
        dict.fromkeys(
            [
                f"{month:02d}-{day}",
                f"{month}-{day}",
                f"{month:02d}-{day:02d}",
                f"{month}-{day:02d}",
                f"{day}-{month}",
                f"{day:02d}-{month:02d}",
                f"{day}-{month:02d}",
                f"{day:02d}-{month}",
            ]
        )
    )
    return month, day, cands


def load_clearballot_precincts_csv(raw_bytes: bytes) -> dict[str, tuple[str, str]]:
    """Parse ClearBallot ``*.precincts.csv(.gz)`` -> ``precinct_id: (precinct_name, style_id)``."""
    if not raw_bytes:
        return {}
    text = decode_text_bytes(raw_bytes)
    raw_lines = [ln for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return {}
    delim = _detect_delimiter(raw_lines)
    rows = list(_iter_logical_csv_rows(raw_lines, delim))
    if len(rows) < 2:
        return {}

    header = [_normalize_cell_ws(_unwrap_excel_formula(c)) for c in rows[0]]
    norm_map = {_norm_header_key(c): i for i, c in enumerate(header)}

    pid_idx = next(
        (norm_map[k] for k in ("precinctid", "precinctportionid", "id") if k in norm_map),
        0,
    )
    bstyle_idx = next(
        (
            norm_map[k]
            for k in ("ballotstyleid", "ballotstyle", "styleid", "ballottypeid")
            if k in norm_map
        ),
        1 if len(header) > 1 and pid_idx != 1 else None,
    )
    pname_idx = next(
        (
            norm_map[k]
            for k in ("precinctname", "precinctstylename", "precinct", "name")
            if k in norm_map
        ),
        next((i for i in range(len(header)) if i not in (pid_idx, bstyle_idx)), None),
    )
    if pname_idx is None:
        return {}

    lookup: dict[str, tuple[str, str]] = {}
    for row in rows[1:]:
        if pid_idx >= len(row) or pname_idx >= len(row):
            continue
        pid = _normalize_lookup_id(_unwrap_excel_formula(row[pid_idx]))
        pname = _normalize_cell_ws(_unwrap_excel_formula(row[pname_idx]))
        bstyle = (
            _normalize_lookup_id(_unwrap_excel_formula(row[bstyle_idx]))
            if bstyle_idx is not None and bstyle_idx < len(row)
            else ""
        )
        if not pid or not pname:
            continue
        entry = (pname, bstyle)
        lookup[pid] = entry
        if pid.isdigit():
            lookup.setdefault(pid.lstrip("0") or "0", entry)
    return lookup


def apply_clearballot_precinct_crosswalk(
    df: pd.DataFrame,
    precincts_lookup: Mapping[str, tuple[str, str]],
) -> pd.DataFrame:
    """Repair blank and Excel-date-mangled ClearBallot ``precinct_name`` values via crosswalk.

    Handles:
    - Blank ``precinct_name`` (e.g., Wasco, Coos, Linn OR) resolved from unambiguous
      ``BallotStyleID -> PrecinctName`` mappings via ``ballot_type``.
    - Raw ``PrecinctID`` tokens replaced with canonical ``PrecinctName``.
    - Excel date-mangled precinct tokens such as ``'2-Dec'`` -> ``'12-2'`` or ``'1-Mar'`` ->
      ``'03-1'`` (e.g., Deschutes OR), matched against ``precincts_lookup`` keys/names first
      and deterministically unmangled with the crosswalk's padding style otherwise.
    Re-aggregates vote counts after repair so zero duplicate rows or lost votes remain.
    """
    if df.empty or "precinct_name" not in df.columns:
        return df

    # Build normalized lookup indexes from precincts_lookup: id -> (precinct_name, ballot_style_id).
    id_lookup: dict[str, tuple[str, str]] = {}
    name_ci_lookup: dict[str, tuple[str, str]] = {}
    style_to_names: dict[str, set[str]] = defaultdict(set)
    uses_zero_padded_month = False

    for raw_id, pair in (precincts_lookup or {}).items():
        if not isinstance(pair, (tuple, list)) or not pair:
            continue
        pname = _normalize_cell_ws(str(pair[0] or ""))
        bstyle = _normalize_lookup_id(str(pair[1] or "")) if len(pair) >= 2 else ""
        pid = _normalize_lookup_id(str(raw_id))
        if not pname:
            continue
        if re.match(r"^0[1-9]-\d{1,2}$", pid) or re.match(r"^0[1-9]-\d{1,2}$", pname):
            uses_zero_padded_month = True
        if pid:
            id_lookup[pid] = (pname, bstyle)
            if pid.isdigit():
                id_lookup.setdefault(pid.lstrip("0") or "0", (pname, bstyle))
        name_ci_lookup[pname.lower()] = (pname, bstyle)
        if bstyle:
            style_to_names[bstyle].add(pname)
            if bstyle.isdigit():
                style_to_names[bstyle.lstrip("0") or "0"].add(pname)

    unambiguous_style: dict[str, str] = {
        k: next(iter(v)) for k, v in style_to_names.items() if len(v) == 1
    }

    out = df.copy()
    has_btype = "ballot_type" in out.columns
    new_precs: list[str] = []
    new_btypes: list[str] = []

    btype_vals = (
        out["ballot_type"].fillna("").astype(str).tolist() if has_btype else [""] * len(out)
    )
    for raw_prec, raw_btype in zip(
        out["precinct_name"].fillna("").astype(str).tolist(),
        btype_vals,
        strict=True,
    ):
        prec = _normalize_cell_ws(raw_prec)
        btype = _normalize_cell_ws(raw_btype)
        base_btype = _RCV_RANK_SUFFIX_RE.sub("", btype).strip()
        norm_base_btype = _normalize_lookup_id(base_btype)

        resolved_prec = prec
        resolved_btype = btype

        if not prec:
            # Blank precinct_name -> resolve via ballot_type / BallotStyleID.
            if norm_base_btype in unambiguous_style:
                resolved_prec = unambiguous_style[norm_base_btype]
            elif (
                norm_base_btype.isdigit()
                and (norm_base_btype.lstrip("0") or "0") in unambiguous_style
            ):
                resolved_prec = unambiguous_style[norm_base_btype.lstrip("0") or "0"]
            elif norm_base_btype in id_lookup:
                resolved_prec = id_lookup[norm_base_btype][0]
        else:
            norm_p = _normalize_lookup_id(prec)
            date_info = _unmangle_excel_date_precinct_candidates(prec)
            if date_info is not None:
                month, day, cands = date_info
                matched: tuple[str, str] | None = None
                for cand in cands:
                    if cand in id_lookup:
                        matched = id_lookup[cand]
                        break
                    if cand.lower() in name_ci_lookup:
                        matched = name_ci_lookup[cand.lower()]
                        break
                if matched is not None:
                    resolved_prec = matched[0]
                    if not resolved_btype and matched[1]:
                        resolved_btype = matched[1]
                elif norm_base_btype in unambiguous_style:
                    resolved_prec = unambiguous_style[norm_base_btype]
                else:
                    resolved_prec = (
                        f"{month:02d}-{day}" if uses_zero_padded_month else f"{month}-{day}"
                    )
            elif norm_p in id_lookup:
                resolved_prec, lu_style = id_lookup[norm_p]
                if not resolved_btype and lu_style:
                    resolved_btype = lu_style
            elif norm_p.isdigit() and (norm_p.lstrip("0") or "0") in id_lookup:
                resolved_prec, lu_style = id_lookup[norm_p.lstrip("0") or "0"]
                if not resolved_btype and lu_style:
                    resolved_btype = lu_style

        new_precs.append(resolved_prec)
        new_btypes.append(resolved_btype)

    out["precinct_name"] = new_precs
    if has_btype:
        out["ballot_type"] = new_btypes

    if "votes" in out.columns:
        group_cols = [c for c in out.columns if c != "votes"]
        out = out.groupby(group_cols, dropna=False, as_index=False)["votes"].sum()
        if all(c in out.columns for c in CVR_CANONICAL_COLUMNS):
            out = out.loc[:, list(CVR_CANONICAL_COLUMNS)]
    return out


_WY_RCV_CONTEST_PREFIX = "2020 Wyoming Democratic Caucus"
_WY_RCV_UNDERVOTE_TOKENS: frozenset[str] = _UNDERVOTE_TOKENS | frozenset({"under"})
_WY_RCV_OVERVOTE_TOKENS: frozenset[str] = _OVERVOTE_TOKENS | frozenset({"over"})


def parse_wy_dem_ballots_json(
    raw_bytes: bytes,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "WY",
    election_label: str = "2020_dem_primary",
) -> pd.DataFrame:
    """Aggregate WY 2020 Democratic Caucus RCV ``ballots.json`` into canonical CVR rows.

    Expects ``{"ballots": [{"id": "...", "votes": ["Candidate", "under", "over", ...]}]}``
    (e.g. ``rcv_report_WY_dem_2020_04.tar.xz`` -> ``04/ballots.json``). Emits one aggregated
    row per ``(precinct, ballot_type, contest_name, selection_name)`` with zero individual
    ballot IDs, naming each rank ``"2020 Wyoming Democratic Caucus | rcv_rank_1"`` .. ``_N``
    and mapping ``"under"``/``""`` to ``UNDERVOTE`` and ``"over"`` to ``OVERVOTE``.
    """
    if not raw_bytes:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    text = decode_text_bytes(raw_bytes)
    payload = json.loads(text)
    if not isinstance(payload, Mapping) or not isinstance(payload.get("ballots"), list):
        raise ValueError(
            f"wy_dem_ballots_json_missing_ballots_list: expected JSON object with 'ballots' list "
            f"in {source_r2_key!r}"
        )

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
    for ballot_idx, ballot in enumerate(payload["ballots"]):
        if not isinstance(ballot, Mapping):
            raise ValueError(
                f"wy_dem_ballots_json_malformed_ballot: entry {ballot_idx} is "
                f"{type(ballot).__name__}, expected object in {source_r2_key!r}"
            )
        votes = ballot.get("votes")
        if not isinstance(votes, list):
            raise ValueError(
                f"wy_dem_ballots_json_malformed_votes: entry {ballot_idx} has "
                f"{type(votes).__name__}, expected list in {source_r2_key!r}"
            )
        prec = _normalize_cell_ws(str(ballot.get("precinct") or ballot.get("precinct_name") or ""))
        btype = _normalize_cell_ws(str(ballot.get("ballot_type") or ""))
        if not votes:
            counts[
                (
                    prec,
                    btype,
                    f"{_WY_RCV_CONTEST_PREFIX} | rcv_rank_1",
                    "UNDERVOTE",
                    "",
                    False,
                    True,
                    False,
                )
            ] += 1
            continue
        for rank_idx, raw_choice in enumerate(votes, start=1):
            contest_name = f"{_WY_RCV_CONTEST_PREFIX} | rcv_rank_{rank_idx}"
            choice = _normalize_cell_ws("" if raw_choice is None else str(raw_choice))
            low = choice.lower()
            if not choice or low in _WY_RCV_UNDERVOTE_TOKENS:
                counts[(prec, btype, contest_name, "UNDERVOTE", "", False, True, False)] += 1
            elif low in _WY_RCV_OVERVOTE_TOKENS:
                counts[(prec, btype, contest_name, "OVERVOTE", "", True, False, False)] += 1
            else:
                is_wi = bool(_WRITEIN_RE.search(choice))
                counts[(prec, btype, contest_name, choice, "", False, False, is_wi)] += 1

    return _rows_from_counter(
        counts,
        vendor_format="wy_rcv_ballots_json",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=False,
    )
