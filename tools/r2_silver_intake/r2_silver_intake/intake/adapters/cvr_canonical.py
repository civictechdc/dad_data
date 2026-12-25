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

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
import csv
from dataclasses import dataclass
import gzip
import io
import json
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

import pandas as pd
import pyarrow as pa

from r2_silver_intake.excel_helpers import list_excel_sheets_calamine, read_excel_calamine
from r2_silver_intake.intake.oracle import (
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    extract_election_years,
)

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
        "batch",
        "batch id",
        "batchid",
        "batch number",
        "boxid",
        "box id",
        "boxposition",
        "box position",
        "countinggroup",
        "counting group",
        "reporting group",
        "ballot type",
        "ballot type contest",
        "ballot style",
        "ballotstyle",
        "ballot type",
        "ballot_type",
        "ballottypeid",
        "ballot_type_id",
        "ballot type id",
        "counting_group",
        "precinct_portion",
        "batch_id",
        "tabulator_id",
        "choicename",
        "choice_name",
        "ballot style id",
        "ballotstyleid",
        "ballot status",
        "status",
        "disposition",
        "precinct",
        "precinct id",
        "precinctid",
        "precinct portion",
        "precinctportion",
        "poll place",
        "poll place id",
        "machine",
        "sheet",
        "version",
        "count",
        "election id",
        "electionid",
        "image mask",
        "imagemask",
        "image path",
        "imagepath",
        "pdfname",
        "pdf name",
        "sessiontype",
        "session type",
        "uniquevotingidentifier",
        "votingsessionidentifier",
        "timestamp",
        "uuid",
    }
)

CVR_META_CONTEST_RE = re.compile(
    r"^(?:"
    r"unnamed(?::\s*|\s+|_)?\d*|"
    r"col_?\d+|"
    r"cid|"
    r"count|"
    r"status|"
    r"ballots?|"
    r"ballot[\s_]?type(?:[\s_]?id)?|"
    r"choice[\s_]?name|"
    r".*__votes|"
    r".*(?:ballot[\s_]?id|cvr[\s_]?(?:num|number|id)|tabulator[\s_]?(?:cvr|num|id)|"
    r"row[\s_]?num(?:ber)?|audit[\s_]?num(?:ber)?|record[\s_]?id|imprinted[\s_]?id|"
    r"serial[\s_]?num(?:ber)?|box[\s_]?(?:id|pos)|image[\s_]?(?:path|mask)|"
    r"pdf[\s_]?name|voting[\s_]?(?:id|session)|unique[\s_]?voting|timestamp|uuid)"
    r")$",
    re.IGNORECASE,
)


def is_cvr_meta_column(name: str) -> bool:
    """Return True when a CVR header column is ballot/scanner metadata rather than a contest."""
    cleaned = re.sub(r"\s+", " ", (name or "").strip()).lower()
    if not cleaned:
        return True
    if cleaned in _META_COLS:
        return True
    return bool(CVR_META_CONTEST_RE.match(cleaned))


def decode_text_bytes(raw: bytes, *, hint_encoding: str = "") -> str:
    """Decode raw bytes honoring UTF-16/UTF-8 BOMs and failing closed on binary streams."""
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    if raw[:4] in (b"PK\x03\x04", b"PK00", b"%PDF", b"PAR1"):
        raise ValueError("binary_container_not_text")
    if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("ole2_xls_not_text")

    if raw[:2] in (b"\xff\xfe", b"\xfe\xff") or hint_encoding.lower().startswith("utf-16"):
        text = raw.decode("utf-16", errors="replace").lstrip("\ufeff")
    elif raw[:3] == b"\xef\xbb\xbf":
        text = raw.decode("utf-8-sig", errors="replace")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")

    # Strip trailing DOS EOF (Ctrl-Z, \x1a) markers found in legacy county CSV exports
    # before evaluating control-byte density so short valid CSVs don't trip the >2% guard.
    if text.endswith("\x1a"):
        text = text.rstrip("\x1a")

    # Fail closed if decoded prefix looks like binary garbage (>=1% nulls or >2% control bytes).
    # Legitimate SQL Server UTF-16 exports (e.g. NC polling places) can have a stray NUL byte
    # (\x00) inside an address field; strip rare NULs when null density < 1%.
    probe = text[:8192]
    if probe:
        null_count = probe.count("\x00")
        if null_count > 0:
            if (null_count / len(probe)) >= 0.01:
                raise ValueError("binary_null_bytes_in_text")
            text = text.replace("\x00", "")
            probe = text[:8192]
        ctrl = sum(
            1 for ch in probe if (ord(ch) < 32 and ch not in ("\n", "\r", "\t")) or ch == "\ufffd"
        )
        if (ctrl / len(probe)) > 0.02:
            raise ValueError("binary_control_bytes_in_text")
    if "\x1a" in text:
        text = text.replace("\x1a", "")
    return text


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


def assert_cvr_source_allowed(
    source_r2_key: str,
    *,
    license_class: str = "open_academic_civic",
    quarantine_reason: str = "",
    allow_quarantined: bool = False,
    extra_quarantine_keys: dict[str, str] | None = None,
) -> None:
    """Fail closed on known mislabeled mirrors or PII-restricted CVR inputs."""
    if allow_quarantined:
        return
    if source_r2_key in KNOWN_MISLABELED_MIRROR_KEYS:
        verdict = KNOWN_MISLABELED_MIRROR_KEYS[source_r2_key][0]
        raise ValueError(f"Refusing quarantined mirror key {source_r2_key!r}: {verdict}")
    if source_r2_key in KNOWN_MANUAL_REVIEW_GATES:
        verdict = KNOWN_MANUAL_REVIEW_GATES[source_r2_key][0]
        raise ValueError(f"Refusing manual-review gated key {source_r2_key!r}: {verdict}")
    if extra_quarantine_keys and source_r2_key in extra_quarantine_keys:
        raise ValueError(
            f"Refusing audit-quarantined key {source_r2_key!r}: "
            f"{extra_quarantine_keys[source_r2_key]}"
        )
    if license_class == "private_browser_or_terms_restricted":
        raise ValueError(f"Refusing PII-restricted CVR input {source_r2_key!r}")
    ql = (quarantine_reason or "").lower()
    if "mislabeled_" in ql or "pii_" in ql or "empty_or_corrupt" in ql:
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
    rows = [
        {
            "vendor_format": vendor_format,
            "source_r2_key": source_r2_key,
            "source_sha256": source_sha256,
            "source_trust": source_trust,
            "reconciled_vs_official": bool(reconciled_vs_official),
            "jurisdiction_name": jurisdiction_name,
            "election_label": election_label,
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
        for k, v in cleaned.items()
    ]
    return pd.DataFrame(rows, columns=list(CVR_CANONICAL_COLUMNS))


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
    """Stream-aggregate a Dominion 4-row CVR CSV export into canonical Silver counts."""
    line_iter = iter(lines)
    head_lines: list[str] = []
    for _ in range(10):
        try:
            ln = next(line_iter)
        except StopIteration:
            break
        if ln.strip():
            head_lines.append(ln)
    if len(head_lines) < 4:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    eff_delim = delimiter or _detect_delimiter(head_lines)
    parsed_head = [next(csv.reader([ln], delimiter=eff_delim)) for ln in head_lines]

    # Locate the metadata header row (row 3 or row 4: CvrNumber/Cast Vote Record/TabulatorNum).
    meta_idx = next(
        (
            i
            for i in range(2, min(6, len(parsed_head)))
            if any(
                tok in " ".join(c.lower() for c in parsed_head[i][:12])
                for tok in (
                    "cast vote record",
                    "cvrnumber",
                    "tabulatornum",
                    "imprintedid",
                    "tabulator",
                )
            )
        ),
        min(4, len(parsed_head) - 1),
    )

    r0 = parsed_head[0]
    r1 = parsed_head[1]
    r2 = parsed_head[2] if meta_idx > 2 else []
    r3 = parsed_head[3] if meta_idx > 3 else []
    meta_row = parsed_head[meta_idx]

    eff_election = election_label or (r0[0].strip() if r0 else "")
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

    # Identify contest-selection columns (skipping metadata columns where meta_row has a header).
    metas: list[_DominionColMeta] = []
    width = max(len(r1), len(r2), len(r3), len(meta_row))
    for i in range(width):
        if i < len(meta_norm) and meta_norm[i] and is_cvr_meta_column(meta_norm[i]):
            continue
        contest = r1[i].strip() if i < len(r1) else ""
        if not contest or is_cvr_meta_column(contest):
            continue
        choice = r2[i].strip() if i < len(r2) else ""
        party = r3[i].strip() if i < len(r3) else ""
        metas.append(_DominionColMeta(idx=i, contest=contest, choice=choice, party=party))

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()

    def _consume_row(row: list[str]) -> None:
        if not row:
            return
        prec = row[prec_idx].strip() if prec_idx is not None and prec_idx < len(row) else ""
        btype = row[btype_idx].strip() if btype_idx is not None and btype_idx < len(row) else ""
        for m in metas:
            if m.idx >= len(row):
                continue
            val = row[m.idx].strip()
            low = val.lower()
            if not low or low == "0":
                continue
            ch_low = m.choice.lower()
            is_over = ch_low in _OVERVOTE_TOKENS or low in _OVERVOTE_TOKENS
            is_under = ch_low in _UNDERVOTE_TOKENS or low in _UNDERVOTE_TOKENS
            is_wi = bool(_WRITEIN_RE.search(m.choice) or _WRITEIN_RE.search(val))
            if low in _ACTIVE_MARK_TOKENS or is_over or is_under:
                key = (prec, btype, m.contest, m.choice or val, m.party, is_over, is_under, is_wi)
                counts[key] += 1
            elif val.isdigit() and int(val) <= 10:
                # Multi-mark rank or vote count within a single ballot is small (<=10);
                # never sum giant IDs/serials accidentally caught in a cell.
                key = (prec, btype, m.contest, m.choice, m.party, is_over, is_under, is_wi)
                counts[key] += int(val)

    for row in parsed_head[meta_idx + 1 :]:
        _consume_row(row)
    for row in csv.reader(line_iter, delimiter=eff_delim):
        _consume_row(row)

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
    line_iter = iter(lines)
    head_lines: list[str] = []
    for _ in range(10):
        try:
            ln = next(line_iter)
        except StopIteration:
            break
        if ln.strip():
            head_lines.append(ln)
    if not head_lines:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    eff_delim = delimiter or _detect_delimiter(head_lines)
    parsed_head = [next(csv.reader([ln], delimiter=eff_delim)) for ln in head_lines]

    # Pick first row with >=2 non-empty cells as header (skips single-cell election title banners).
    hdr_idx = next(
        (i for i, r in enumerate(parsed_head[:5]) if sum(1 for c in r if c.strip()) >= 2),
        0,
    )
    header = parsed_head[hdr_idx]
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
    contest_cols = [
        (i, header[i].strip())
        for i in range(len(header))
        if header[i].strip() and not is_cvr_meta_column(header[i])
    ]
    if not contest_cols:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()

    def _consume_row(row: list[str]) -> None:
        if not row:
            return
        prec = row[prec_idx].strip() if prec_idx is not None and prec_idx < len(row) else ""
        btype = row[btype_idx].strip() if btype_idx is not None and btype_idx < len(row) else ""
        for i, c_name in contest_cols:
            val = row[i].strip() if i < len(row) else ""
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
    for row in csv.reader(line_iter, delimiter=eff_delim):
        _consume_row(row)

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
    root = ET.fromstring(xml_bytes)
    for cvr in root.iter():
        if _strip_ns(cvr.tag).lower() not in ("cvr", "castvoterecord"):
            continue
        prec = ""
        btype = ""
        for child in cvr.iter():
            t = _strip_ns(child.tag).lower()
            if t in ("precinct", "gpunitid", "precinctsplit") and (child.text or "").strip():
                prec = prec or child.text.strip()
            elif t in ("ballottype", "ballotstyleid", "batchid") and (child.text or "").strip():
                btype = btype or child.text.strip()
        for contest in cvr.iter():
            if _strip_ns(contest.tag).lower() not in ("cvrcontest", "contest"):
                continue
            c_name = contest.attrib.get("id") or ""
            sels: list[tuple[str, bool, bool, bool]] = []
            for sub in contest:
                st = _strip_ns(sub.tag).lower()
                if st in ("contestid", "name", "description") and (sub.text or "").strip():
                    c_name = sub.text.strip()
                elif st in ("cvrcontestselection", "selection", "option"):
                    s_name = sub.attrib.get("name") or sub.attrib.get("id") or ""
                    for ssub in sub.iter():
                        sst = _strip_ns(ssub.tag).lower()
                        if sst in ("selectionid", "name") and (ssub.text or "").strip():
                            s_name = ssub.text.strip()
                    is_wi = bool(_WRITEIN_RE.search(s_name))
                    sels.append((s_name, False, False, is_wi))
                elif st in ("overvotes",) and (sub.text or "").strip() not in ("", "0"):
                    sels.append(("OVERVOTE", True, False, False))
                elif st in ("undervotes",) and (sub.text or "").strip() not in ("", "0"):
                    sels.append(("UNDERVOTE", False, True, False))
            for s_name, is_over, is_under, is_wi in sels:
                counts[(prec, btype, c_name, s_name, "", is_over, is_under, is_wi)] += 1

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
            if payload[:2] == b"\x1f\x8b":
                payload = gzip.decompress(payload)
            doc: Any = json.loads(payload.decode("utf-8-sig", errors="replace"))
        elif isinstance(payload, str):
            doc = json.loads(payload)
        else:
            doc = payload
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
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
        base = mname.rsplit("/", 1)[-1].lower()
        if base == "electioneventmanifest.json":
            try:
                return parse_dominion_election_event_manifest(zf.read(mname))
            except KeyError:
                return "", ""
    return "", ""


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
    if isinstance(payload, (bytes, bytearray)):
        if payload[:2] == b"\x1f\x8b":
            payload = gzip.decompress(payload)
        obj = json.loads(payload.decode("utf-8-sig", errors="replace"))
    elif isinstance(payload, str):
        obj = json.loads(payload)
    else:
        obj = payload

    eff_election = election_label
    eff_jurisdiction = jurisdiction_name
    if election_event_manifest is not None:
        manifest_label, manifest_jur = parse_dominion_election_event_manifest(
            election_event_manifest
        )
        if manifest_label:
            eff_election = manifest_label
        if manifest_jur and not eff_jurisdiction:
            eff_jurisdiction = manifest_jur
    elif isinstance(obj, dict) and (obj.get("ElectionDate") or obj.get("ElectionEvent")):
        manifest_src = (
            obj.get("ElectionEvent") if isinstance(obj.get("ElectionEvent"), dict) else obj
        )
        manifest_label, manifest_jur = parse_dominion_election_event_manifest(manifest_src)
        if manifest_label and not eff_election:
            eff_election = manifest_label
        if manifest_jur and not eff_jurisdiction:
            eff_jurisdiction = manifest_jur

    c_map = contest_lookup or {}
    cand_map = candidate_lookup or {}
    p_map = precinct_lookup or {}
    cg_map = counting_group_lookup or {}

    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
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
        cg_id = str(sess.get("CountingGroupId") or sess.get("SessionType") or "")
        btype = cg_map.get(cg_id, cg_id)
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
            prec = p_map.get(prec_id, prec_id)
            if not btype:
                bt_id = str(card.get("BallotTypeId") or ballot_state.get("BallotTypeId") or "")
                btype = cg_map.get(bt_id, bt_id)
            for contest in card.get("Contests") or ():
                if not isinstance(contest, dict):
                    continue
                cid = str(contest.get("Id") or contest.get("ContestId") or "")
                cname = c_map.get(cid, str(contest.get("Description") or cid))
                overvotes = int(contest.get("Overvotes") or 0)
                undervotes = int(contest.get("Undervotes") or 0)
                if overvotes > 0:
                    counts[(prec, btype, cname, "OVERVOTE", "", True, False, False)] += overvotes
                if undervotes > 0:
                    counts[(prec, btype, cname, "UNDERVOTE", "", False, True, False)] += undervotes
                for mark in contest.get("Marks") or ():
                    if not isinstance(mark, dict):
                        continue
                    if mark.get("IsVote") is False:
                        continue
                    cand_id = str(mark.get("CandidateId") or mark.get("SelectionId") or "")
                    sel_name = cand_map.get(cand_id, str(mark.get("Description") or cand_id))
                    is_wi = bool(
                        mark.get("WriteinIndex") is not None
                        or mark.get("IsWriteIn")
                        or _WRITEIN_RE.search(sel_name)
                    )
                    counts[(prec, btype, cname, sel_name, "", False, False, is_wi)] += 1

    return _rows_from_counter(
        counts,
        vendor_format="dominion_json_cvr",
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
    """Stream-aggregate official Macomb County MI Ballot Verifier JSONL CVR exports."""
    contest_names: dict[str, str] = {}
    cand_names: dict[tuple[str, str], tuple[str, bool]] = {}
    eff_label = election_label
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("_record_type") == "event_header":
            if not eff_label:
                eff_label = str(obj.get("election_date") or obj.get("event_id") or "")
            for c in obj.get("contests") or ():
                if not isinstance(c, dict):
                    continue
                cid = str(c.get("id") or "")
                office_name = str((c.get("office") or {}).get("name") or "").strip()
                div_name = str((c.get("division") or {}).get("displayName") or "").strip()
                raw_name = str(c.get("name") or "").strip()
                etype = str(c.get("eventTypeDisplayName") or "").strip()
                parts = [p for p in (raw_name, office_name, div_name) if p]
                cname = (
                    " — ".join(dict.fromkeys(parts)) if parts else f"{etype} Contest {cid}".strip()
                )
                if cid:
                    contest_names[cid] = cname
                for cand in c.get("candidates") or ():
                    if not isinstance(cand, dict):
                        continue
                    cand_id = str(cand.get("id") or "")
                    dname = str(cand.get("displayName") or cand_id)
                    is_wi = bool(cand.get("isWriteIn") or _WRITEIN_RE.search(dname))
                    if cid and cand_id:
                        cand_names[(cid, cand_id)] = (dname, is_wi)
            continue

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
                dname, is_wi = cand_names.get((cid, cand_id), (fallback_name, fallback_wi))
                low = dname.strip().lower()
                is_under = low in _UNDERVOTE_TOKENS
                is_over = low in _OVERVOTE_TOKENS
                sel = "UNDERVOTE" if is_under else ("OVERVOTE" if is_over else dname)
                counts[(prec, btype, cname, sel, "", is_over, is_under, is_wi)] += 1

    return _rows_from_counter(
        counts,
        vendor_format="macomb_ballot_verifier_jsonl",
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=eff_label,
        reconciled_vs_official=reconciled_vs_official,
    )


def _sheet_looks_dominion_4row(csv_lines: Sequence[str]) -> bool:
    """Check whether an Excel sheet exported as CSV uses Dominion 4-row headers."""
    if len(csv_lines) < 5:
        return False
    rows = [next(csv.reader([ln])) for ln in csv_lines[:6]]
    r1_low = " ".join(c.lower() for c in rows[1][:12])
    if "vote for=" in r1_low:
        return True
    for i in range(2, min(6, len(rows))):
        low = " ".join(c.lower() for c in rows[i][:12])
        if any(
            tok in low for tok in ("cvrnumber", "tabulatornum", "imprintedid", "cast vote record")
        ):
            if sum(1 for c in rows[0] if c.strip()) <= 5:
                return True
    return False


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
    """Aggregate ES&S or Dominion Excel (``.xlsx``/``.xls``) CVRs via ``python-calamine``."""
    frames: list[pd.DataFrame] = []
    for sname in list_excel_sheets_calamine(path):
        df = read_excel_calamine(path, sheet_name=sname)
        if df.empty:
            continue
        buf = io.StringIO()
        df.to_csv(buf, index=False)
        csv_lines = buf.getvalue().splitlines()
        if _sheet_looks_dominion_4row(csv_lines):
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
            part = aggregate_ess_flat_csv(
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


def _load_dominion_zip_lookups(
    zf: zipfile.ZipFile,
) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
    """Read optional Dominion manifest lookup tables inside a CVR ZIP archive."""
    contests: dict[str, str] = {}
    candidates: dict[str, str] = {}
    precincts: dict[str, str] = {}
    groups: dict[str, str] = {}

    def _fill(name: str, target: dict[str, str]) -> None:
        try:
            doc = json.loads(zf.read(name).decode("utf-8-sig", errors="replace"))
        except (KeyError, json.JSONDecodeError, UnicodeDecodeError):
            return
        items = doc.get("List") if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
        for it in items or ():
            if isinstance(it, dict) and it.get("Id") is not None:
                target[str(it["Id"])] = str(it.get("Description") or it.get("Name") or it["Id"])

    for mname in zf.namelist():
        base = mname.rsplit("/", 1)[-1].lower()
        if base == "contestmanifest.json":
            _fill(mname, contests)
        elif base == "candidatemanifest.json":
            _fill(mname, candidates)
        elif base == "precinctportionmanifest.json":
            _fill(mname, precincts)
        elif base in ("countinggroupmanifest.json", "ballottypemanifest.json"):
            _fill(mname, groups)
    return contests, candidates, precincts, groups


def open_text_lines_from_bytes(data: bytes, *, hint_encoding: str = "") -> list[str]:
    """Decode raw CSV/gzip-CSV bytes cleanly (UTF-16/UTF-8 safe, fails on binary)."""
    return decode_text_bytes(data, hint_encoding=hint_encoding).splitlines()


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
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Aggregate all matching CVR members inside a ZIP archive (fails closed on quarantine)."""
    assert_cvr_source_allowed(
        source_r2_key,
        license_class=license_class,
        quarantine_reason=quarantine_reason,
        extra_quarantine_keys=extra_quarantine_keys,
    )
    frames: list[pd.DataFrame] = []
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    with zf_ctx as zf:
        c_map, cand_map, p_map, cg_map = _load_dominion_zip_lookups(zf)
        manifest_label, manifest_jur = _load_dominion_event_metadata(zf)
        eff_dom_label = manifest_label or election_label
        eff_dom_jur = jurisdiction_name or manifest_jur
        for name in zf.namelist():
            nl = name.lower()
            if nl.endswith("/") or nl.startswith("__macosx/"):
                continue
            if vendor_format == "hart_or_nist_xml" and nl.endswith(".xml"):
                frames.append(
                    aggregate_nist_or_hart_xml(
                        zf.read(name),
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=jurisdiction_name,
                        election_label=election_label,
                        reconciled_vs_official=reconciled_vs_official,
                    )
                )
            elif vendor_format == "dominion_json_cvr" and nl.endswith(".json"):
                base = nl.rsplit("/", 1)[-1]
                if "manifest" in base:
                    continue
                frames.append(
                    aggregate_dominion_json_cvr(
                        zf.read(name),
                        source_r2_key=source_r2_key,
                        source_sha256=source_sha256,
                        source_trust=source_trust,
                        jurisdiction_name=eff_dom_jur,
                        election_label=eff_dom_label,
                        contest_lookup=c_map,
                        candidate_lookup=cand_map,
                        precinct_lookup=p_map,
                        counting_group_lookup=cg_map,
                        reconciled_vs_official=reconciled_vs_official,
                    )
                )
            elif nl.endswith((".csv", ".tsv", ".txt")):
                try:
                    lines = open_text_lines_from_bytes(zf.read(name))
                except ValueError:
                    continue
                if vendor_format == "dominion_csv_4row" or _sheet_looks_dominion_4row(lines[:8]):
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
                        aggregate_ess_flat_csv(
                            lines,
                            source_r2_key=source_r2_key,
                            source_sha256=source_sha256,
                            source_trust=source_trust,
                            jurisdiction_name=jurisdiction_name,
                            election_label=election_label,
                            reconciled_vs_official=reconciled_vs_official,
                        )
                    )
    non_empty = [f for f in frames if not f.empty]
    if not non_empty:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    return (
        pd.concat(non_empty, ignore_index=True)
        .groupby(
            [c for c in CVR_CANONICAL_COLUMNS if c != "votes"],
            dropna=False,
            as_index=False,
        )["votes"]
        .sum()
    )
