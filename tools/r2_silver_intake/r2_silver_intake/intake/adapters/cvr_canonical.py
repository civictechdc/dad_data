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
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
import csv
from dataclasses import dataclass
import gzip
import io
import json
from pathlib import Path
import re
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
    KNOWN_MISLABELED_MIRROR_KEYS,
    extract_election_years,
    lookup_known_mirror_entry,
    strip_part_suffix,
)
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
    r"audit[\s_]?board[\s_]?selection|"
    r"choice[\s_]?per[\s_]?voting[\s_]?computer|"
    r"votes[\s_]?for[\s_]?winner|"
    r"time[\s_]?of[\s_]?submission|"
    r"random[\s_]?number|"
    r"db[\s_]?id|"
    r".*cumulative|"
    r".*__votes|"
    r".*(?:ballot[\s_]?id|cvr[\s_]?(?:num|number|id)|tabulator[\s_]?(?:cvr|num|id)|"
    r"row[\s_]?num(?:ber)?|audit[\s_]?num(?:ber)?|record[\s_]?id|imprinted[\s_]?id|"
    r"serial[\s_]?num(?:ber)?|box[\s_]?(?:id|pos)|image[\s_]?(?:path|mask)|"
    r"pdf[\s_]?name|voting[\s_]?(?:id|session)|unique[\s_]?voting|timestamp|uuid)"
    r")$",
    re.IGNORECASE,
)

_EXCEL_FORMULA_RE = re.compile(r'^=\s*"(.*)"$', re.DOTALL)
_DOMINION_MARK_DENSITY_RE = re.compile(r"\s*\(\s*\d+(?:\.\d+)?%\s*\)$")
_RCV_CONTEST_RE = re.compile(r"\b(?:rcv|ranked[\s\-]?choice|rank)\b", re.IGNORECASE)
_CUMULATIVE_CONTEST_RE = re.compile(r"\bcumulative\b", re.IGNORECASE)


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


def is_cvr_meta_column(name: str) -> bool:
    """Return True when a CVR header column is ballot/scanner metadata rather than a contest."""
    cleaned = re.sub(r"\s+", " ", (name or "").strip()).lower()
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
    known = lookup_known_mirror_entry(source_r2_key, KNOWN_MISLABELED_MIRROR_KEYS)
    if known is not None:
        raise ValueError(f"Refusing quarantined mirror key {source_r2_key!r}: {known[0]}")
    gate = lookup_known_mirror_entry(source_r2_key, KNOWN_MANUAL_REVIEW_GATES)
    if gate is not None:
        raise ValueError(f"Refusing manual-review gated key {source_r2_key!r}: {gate[0]}")
    if extra_quarantine_keys:
        base_key = strip_part_suffix(source_r2_key)
        extra_reason = extra_quarantine_keys.get(source_r2_key) or extra_quarantine_keys.get(
            base_key
        )
        if extra_reason is not None:
            raise ValueError(f"Refusing audit-quarantined key {source_r2_key!r}: {extra_reason}")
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
                tok in " ".join(c.lower() for c in parsed_head[i])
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

    r0 = [_unwrap_excel_formula(c) for c in parsed_head[0]]
    r1 = [_unwrap_excel_formula(c) for c in parsed_head[1]]
    r2 = [_unwrap_excel_formula(c) for c in parsed_head[2]] if meta_idx > 2 else []
    r3 = [_unwrap_excel_formula(c) for c in parsed_head[3]] if meta_idx > 3 else []
    meta_row = [_unwrap_excel_formula(c) for c in parsed_head[meta_idx]]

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

    # Identify contest-selection columns (skipping metadata columns where meta_row has a header)
    # and forward-fill blank/Unnamed continuation contest headers from the preceding contest.
    metas: list[_DominionColMeta] = []
    width = max(len(r1), len(r2), len(r3), len(meta_row))
    last_contest = ""
    for i in range(width):
        if i < len(meta_norm) and meta_norm[i] and is_cvr_meta_column(meta_norm[i]):
            last_contest = ""
            continue
        raw_contest = r1[i].strip() if i < len(r1) else ""
        choice = r2[i].strip() if i < len(r2) else ""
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
        party = r3[i].strip() if i < len(r3) else ""
        metas.append(_DominionColMeta(idx=i, contest=contest, choice=choice, party=party))

    raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, str | None]] = Counter()
    rcv_contests: set[str] = {m.contest for m in metas if _RCV_CONTEST_RE.search(m.contest)}

    def _consume_row(row: list[str]) -> None:
        if not row:
            return
        prec = (
            _unwrap_excel_formula(row[prec_idx])
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype = (
            _unwrap_excel_formula(row[btype_idx])
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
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

    for row in parsed_head[meta_idx + 1 :]:
        _consume_row(row)
    for row in csv.reader(line_iter, delimiter=eff_delim):
        _consume_row(row)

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
    header = [_unwrap_excel_formula(c) for c in parsed_head[hdr_idx]]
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

    csv_iter = csv.reader(line_iter, delimiter=eff_delim)
    counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()

    def _consume_row(row: list[str]) -> None:
        if not row:
            return
        prec = (
            _unwrap_excel_formula(row[prec_idx])
            if prec_idx is not None and prec_idx < len(row)
            else ""
        )
        btype = (
            _unwrap_excel_formula(row[btype_idx])
            if btype_idx is not None and btype_idx < len(row)
            else ""
        )
        for i, c_name in contest_cols:
            val = _unwrap_excel_formula(row[i]) if i < len(row) else ""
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
    for row in csv_iter:
        _consume_row(row)

    # Per-contest binary 0/1 indicator matrix detector across ALL rows (never a 200-row sample
    # and never triggering on "Yes"/"No" ballot measures).
    non_special_by_contest: dict[str, Counter[str]] = defaultdict(Counter)
    for (_, _, cname, sname, _, is_over, is_under, _), v in counts.items():
        if is_over or is_under:
            continue
        non_special_by_contest[cname][sname.strip()] += v

    binary_zero_contests: set[str] = set()
    for cname, val_counts in non_special_by_contest.items():
        total_n = sum(val_counts.values())
        zero_n = val_counts.get("0", 0)
        if total_n <= 0 or zero_n <= 0:
            continue
        bin_n = zero_n + val_counts.get("1", 0)
        if bin_n == total_n or ((bin_n / total_n) >= 0.95 and (zero_n / total_n) >= 0.30):
            binary_zero_contests.add(cname)

    if binary_zero_contests:
        counts = Counter(
            {
                k: v
                for k, v in counts.items()
                if not (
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
            c_name = c_display or c_id
            for s_name, is_over, is_under, is_wi, n_votes in sels:
                counts[(prec, eff_btype, c_name, s_name, "", is_over, is_under, is_wi)] += n_votes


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
                    sel_name = cand_map.get(cand_id, str(mark.get("Description") or cand_id))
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

    return election_hint, jurisdiction_hint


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
    if len(r0) < 2:
        return False
    if not _DOMINION_VERSION_RE.match(_unwrap_excel_formula(r0[1]).strip()):
        return False
    r0_non_empty = sum(1 for c in r0 if c.strip())
    if r0_non_empty > 5:
        return False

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
    """Detect versioned OR version-less ultra-wide Dominion 4-row CVR CSV headers.

    Slices each of the first 8 non-empty lines to at most ``16_384`` chars BEFORE
    ``csv.reader`` parsing so 300+ KiB / 5,000+-column rows never clip Rows 2..3
    or fail on trailing incomplete quotes.
    """
    non_empty = [ln[:16_384] for ln in lines[:12] if ln.strip()][:8]
    if len(non_empty) < 4:
        return False
    eff_delim = delimiter or _detect_delimiter(non_empty)
    parsed = [_safe_parse_csv_prefix_line(ln, eff_delim) for ln in non_empty]
    if len(parsed) < 4:
        return False

    # Case 1: Versioned Dominion header (existing _DOMINION_VERSION_RE + structural cues).
    if has_dominion_version_header_cue(non_empty, delimiter=eff_delim):
        return True

    # Case 2: Version-less Dominion 4-row export (e.g. Burlington General Election 2024).
    r0 = parsed[0]
    r1 = parsed[1]
    r0_non_empty = sum(1 for c in r0 if c.strip())
    if 1 <= r0_non_empty <= 5:
        if (
            len(r1) >= 8
            and r1[0].strip() == ""
            and r1[1].strip() == ""
            and r1[2].strip() == ""
            and sum(1 for c in r1 if c.strip()) >= 2
        ):
            for row in parsed[2:6]:
                if _has_dominion_meta_header_row(row):
                    return True
    return False


def _sheet_looks_dominion_4row(csv_lines: Sequence[str]) -> bool:
    """Check whether an Excel/CSV sheet uses Dominion 4-row headers across ALL columns."""
    if len(csv_lines) < 5:
        return False
    if is_dominion_4row_header_lines(csv_lines, delimiter=","):
        return True
    rows = [_safe_parse_csv_prefix_line(ln, ",") for ln in csv_lines[:6]]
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
        df = read_excel_calamine(path, sheet_name=sname, header=None, dtype=str)
        if df.empty:
            continue
        buf = io.StringIO()
        df.fillna("").replace(r"[\r\n]+", " ", regex=True).to_csv(buf, index=False, header=False)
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
        base = _member_basename_lower(mname)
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
        xml_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter()
        dom_raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = (
            Counter()
        )
        dom_ranks_by_contest: dict[str, set[int]] = defaultdict(set)
        dom_election_hint = ""
        dom_jur_hint = ""
        candidacy_lookup: dict[str, str] = {}
        for name in zf.namelist():
            nl = name.lower()
            if nl.endswith("/") or nl.startswith("__macosx/"):
                continue
            if is_cvr_lookup_member(name):
                try:
                    candidacy_lookup.update(load_candidacy_id_lookup(zf.read(name)))
                except (ValueError, json.JSONDecodeError, OSError, UnicodeDecodeError):
                    continue
        for name in zf.namelist():
            nl = name.replace("\\", "/").lower()
            if nl.endswith("/") or nl.startswith("__macosx/"):
                continue
            if is_cvr_lookup_member(name):
                continue
            if nl.endswith((".xlsx", ".xls", ".xlsm", ".xlsb", ".ods")):
                suffix = Path(nl).suffix
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
                    tf.write(zf.read(name))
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
                try:
                    raw_member = zf.read(name)
                    if nl.endswith(".gz") or raw_member[:2] == b"\x1f\x8b":
                        raw_member = gzip.decompress(raw_member)
                    elif nl.endswith(".bz2") or raw_member[:3] == b"BZh":
                        raw_member = bz2.decompress(raw_member)
                    lines = open_text_lines_from_bytes(raw_member)
                except (ValueError, OSError, EOFError):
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
