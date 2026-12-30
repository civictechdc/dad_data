"""Interpret Hart/NIST contest marks and Dominion/ES&S headers before CVR aggregation.

Only ballot labels, counts and flags leave the XML reader. Never retain write-in text.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
import io
from pathlib import Path
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

import pandas as pd

from r2_silver_intake.compression_utils import DEFAULT_MAX_DECOMPRESSED_BYTES
from r2_silver_intake.intake.adapters.tabular import (
    MAX_DECOMPRESSED_XML_BYTES,
    _decode_and_guard_xml_bytes,
    prepare_xml_text_for_et,
    unwrap_excel_formula_literal,
)
from r2_silver_intake.intake.archive_safety import (
    UnsafeElectionMember as UnsafeElectionMember,
)
from r2_silver_intake.intake.archive_safety import (
    UnsafeElectionXML as UnsafeElectionXML,
)
from r2_silver_intake.intake.archive_safety import read_bounded_zip_member

ACTIVE_MARKS = frozenset({"1", "x", "yes", "y", "true", "selected"})
INACTIVE_MARKS = frozenset({"0", "no", "n", "false", ""})
WRITE_IN = re.compile(r"(?<![a-z0-9])write[\s_-]?in(?![a-z0-9])", re.I)
_CONTAINERS = {
    "options",
    "selections",
    "contestselections",
    "cvrcontestselections",
    "selectionpositions",
}
_SELECTIONS = {
    "option",
    "selection",
    "contestselection",
    "cvrcontestselection",
    "selectionposition",
    "writein",
}
_OVER = {"overvote", "overvoted"}
_UNDER = {"undervote", "undervoted", "not-indicated"}
_UNRESOLVED = {"invalidated-rules", "invalid", "needs-adjudication", "unknown"}
_MARK_FIELDS = {
    "value",
    "mark",
    "isvote",
    "hasindication",
    "isallocable",
    "numbervotes",
    "iswritein",
}


def read_election_member(
    zf: zipfile.ZipFile,
    name: str,
    *,
    limit: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    decompress: bool = False,
) -> bytes:
    """Bound the declared size, the ZIP stream and any inner gzip or bzip2 stream."""
    return read_bounded_zip_member(
        zf,
        name,
        limit=limit,
        decompress=decompress,
        xml_cap=True,
        raise_unsafe=True,
    )


def guarded_xml_root(data: bytes, source: str) -> ET.Element:
    """Apply the shared byte and decoded-text DTD checks before ElementTree sees XML."""
    if len(data) > MAX_DECOMPRESSED_XML_BYTES:
        raise UnsafeElectionXML("election_xml_size_exceeded")
    # Every declaration in ASCII XML requires the literal "<!". Other encodings and
    # documents with declarations go through the shared raw and decoded checks below.
    if data.isascii() and b"\x00" not in data and b"<!" not in data:
        return ET.fromstring(data)
    try:
        text = _decode_and_guard_xml_bytes(data, source_r2_key=source)
    except ValueError as exc:
        raise UnsafeElectionXML(str(exc)) from exc
    return ET.fromstring(prepare_xml_text_for_et(text))


def xml_tag(name: str) -> str:
    return name.rpartition("}")[2].lower()


def _children(node: ET.Element) -> Iterator[ET.Element]:
    """Descend only through vendor list wrappers, never into another mark or its metadata."""
    for child in node:
        if xml_tag(child.tag) in _CONTAINERS:
            yield from _children(child)
        else:
            yield child


def _fields(node: ET.Element) -> dict[str, str]:
    """Read attributes and direct properties, keeping nested labels and mark positions separate."""
    fields = {xml_tag(k): v.strip() for k, v in node.attrib.items()}
    for child in node:
        key = xml_tag(child.tag)
        text = (child.text or "").strip()
        if key in ("writeindata", "cvrwritein", "writein"):
            if not any(xml_tag(k) == "nil" and v.lower() in ACTIVE_MARKS for k, v in child.items()):
                if key != "writein" or not text or text.lower() not in INACTIVE_MARKS:
                    fields["iswritein"] = "true"
        elif key in ("name", "description"):
            fields[key] = text or next(
                ((el.text or "").strip() for el in child if xml_tag(el.tag) == "text"), ""
            )
        elif key == "status":
            fields[key] = f"{fields.get(key, '')} {text}".strip()
        elif key == "mark" and (len(child) or child.attrib):
            nested = _fields(child)
            for prop in _MARK_FIELDS & nested.keys():
                fields[prop] = nested[prop]
            if text:
                fields["mark"] = text
            if "status" in nested:
                fields["status"] = f"{fields.get('status', '')} {nested['status']}".strip()
        elif key in ("overvote", "undervote") and not text:
            flags = _fields(child)
            fields[key] = flags.get("value") or flags.get("isvote") or "1"
        elif key not in _CONTAINERS and key not in _SELECTIONS:
            fields[key] = text
    return fields


def _positive_count(value: str) -> int:
    if value.lower() in ACTIVE_MARKS:
        return 1
    return int(value) if value.isdecimal() else 0


def _mark_votes(fields: dict[str, str], *, default: int) -> int | None:
    """Return zero for a blank, None for an unresolved or disallowed mark, or its vote count."""
    status = set(fields.get("status", "").lower().split())
    if status & (_UNRESOLVED | _OVER):
        return None
    if status & _UNDER:
        return 0
    for key in ("hasindication", "isvote", "mark", "value"):
        if key in fields:
            value = fields[key].lower()
            if value in INACTIVE_MARKS:
                return 0
            if value not in ACTIVE_MARKS and not value.isdecimal():
                return None
    if "isallocable" in fields and fields["isallocable"].lower() not in ACTIVE_MARKS:
        return None
    for key in ("numbervotes", "totalnumbervotes", "value", "mark"):
        if key in fields:
            return _positive_count(fields[key])
    if "hasindication" in fields or "isvote" in fields:
        return 1
    return default


def _selection_votes(node: ET.Element) -> tuple[str, bool, int | None]:
    fields = _fields(node)
    tag = xml_tag(node.tag)
    write_in = tag == "writein" or fields.get("iswritein", "").lower() in ACTIVE_MARKS
    label = fields.get("name") or fields.get("description")
    # Legacy flat selections can represent a vote by ID alone. A bare option cannot.
    implicit_vote = tag in ("selection", "cvrcontestselection", "contestselection")
    if tag == "writein":
        label = "WRITE-IN"
        text = (node.text or "").strip() or fields.pop("text", "")
        implicit_vote = text.lower() not in INACTIVE_MARKS and not any(
            xml_tag(child.tag) == "mark" for child in node
        )
    elif not write_in:
        label = label or fields.get("text")
    if not label and not write_in:
        label = next(
            (
                fields[k]
                for k in ("contestselectionid", "selectionid", "optionid", "id")
                if fields.get(k)
            ),
            "",
        )
    positions = [child for child in _children(node) if xml_tag(child.tag) == "selectionposition"]
    if positions:
        # Position counts take precedence over the selection total. Only an explicit
        # parent veto can prevent inspecting the marks, including unresolved ones.
        fields = {
            key: value
            for key, value in fields.items()
            if key in ("status", "isallocable")
            or (key in ("hasindication", "isvote") and value.lower() in INACTIVE_MARKS)
        }
    votes = _mark_votes(fields, default=int(implicit_vote or bool(positions)))
    if votes and positions:
        votes = 0
        unresolved = False
        for position in positions:
            mark = _fields(position)
            count = _mark_votes(mark, default=0)
            if count is None:
                unresolved = True
            elif count:
                votes += count
                write_in |= mark.get("iswritein", "").lower() in ACTIVE_MARKS
        if not votes and unresolved:
            votes = None
    if write_in and not label:
        label = "WRITE-IN"
    return label or "", write_in or bool(WRITE_IN.search(label or "")), votes


def xml_contest_votes(contest: ET.Element) -> Iterator[tuple[str, str, bool, bool, bool, int]]:
    """Yield contest, selection, overvote, undervote, write-in and count for one active contest."""
    fields = _fields(contest)
    name = (
        fields.get("name")
        or fields.get("description")
        or fields.get("contestid")
        or fields.get("id")
    )
    if not name or (
        "primarynovote" in fields and fields["primarynovote"].lower() not in {"0", "false", "no"}
    ):
        return
    status = set(fields.get("status", "").lower().split())
    # A contest-wide overvote invalidates selections. Plural counts can instead represent
    # lost seats alongside valid marks in a multi-seat contest.
    over = _positive_count(fields.get("overvotes", ""))
    under = _positive_count(fields.get("undervotes", ""))
    over_flag = _positive_count(fields.get("overvote", "0") or "1")
    under_flag = _positive_count(fields.get("undervote", "0") or "1")
    if status & _OVER or over_flag:
        yield name, "OVERVOTE", True, False, False, over or over_flag or 1
        return
    if status & _UNRESOLVED:
        return
    under = under or under_flag or int(bool(status & _UNDER))

    blank = True
    for child in _children(contest):
        if xml_tag(child.tag) not in _SELECTIONS:
            continue
        selection, write_in, votes = _selection_votes(child)
        if votes != 0:
            blank = False
        if not votes or not selection:
            continue
        if selection.lower() in ("undervote", "undervotes"):
            under = under or votes
        elif selection.lower() in ("overvote", "overvotes"):
            over = over or votes
        else:
            yield name, selection, False, False, write_in, votes
    if over:
        yield name, "OVERVOTE", True, False, False, over
    if under or (blank and not over):
        yield name, "UNDERVOTE", False, True, False, under or 1


DOMINION_VERSION = re.compile(r"\d+\.\d+\.\d+\.\d+\Z")
_DOMINION_META = {
    "cvrnumber",
    "tabulatornum",
    "batchid",
    "recordid",
    "imprintedid",
    "countinggroup",
    "precinctportion",
    "ballottype",
    "castvoterecord",
}
_CONTINUATION = re.compile(r"(?:unnamed(?::\s*|\s+|_)?\d*|column\s*\d+)", re.I)
_SEATS = re.compile(
    r"\b(?:vote\s+for\s*[:=]?\s*(?:up\s+to\s*)?|not?\s+more\s+than\s+)(\d+)\b", re.I
)
_TOTALS = re.compile(
    r"(?:(?:grand|sub|ballot|contest|row|column)[ _-]?)?totals?"
    r"(?:[ _-]?(?:votes?|ballots?))?(?:[ _-]?cast)?",
    re.I,
)
_XML_DECL_FORBIDDEN_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.I)
_MERGE_CELLS_OPEN_RE = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?mergeCells\b[^>]*?(/>|>)")
_MERGE_CELLS_CLOSE_RE = re.compile(rb"</(?:[A-Za-z_][\w.-]*:)?mergeCells\s*>")
_MERGE_CELL_REF_RE = re.compile(
    rb'<(?:[A-Za-z_][\w.-]*:)?mergeCell\b[^>]*\bref\s*=\s*(["\'])([A-Z]+)(\d+):([A-Z]+)(\d+)\1'
)
_MAX_XLSX_MERGE_SCAN_BYTES = 1 << 30
_MAX_XLSX_TOTAL_SCAN_BYTES = 2 << 30
_MAX_MERGE_BLOCK_BYTES = 4 << 20
_MAX_HEADER_SCAN_ROWS = 5
_MERGE_SCAN_CHUNK_BYTES = 1 << 20
_MERGE_SCAN_OVERLAP_BYTES = 512


def _excel_col_index(col_letters: str) -> int:
    idx = 0
    for ch in col_letters:
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def _normalize_xlsx_target(raw_target: str) -> str | None:
    target = (raw_target or "").strip().replace("\\", "/")
    if not target:
        return None
    normalized = posixpath.normpath(
        target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target)
    )
    if normalized.startswith("../") or normalized == ".." or not normalized.startswith("xl/"):
        return None
    return normalized


def _parse_merge_cell_block(block: bytes, *, max_header_row: int) -> dict[int, dict[int, int]]:
    merges: dict[int, dict[int, int]] = {}
    for m in _MERGE_CELL_REF_RE.finditer(block):
        r1 = int(m.group(3))
        r2 = int(m.group(5))
        if r1 < 1 or r1 > max_header_row or r2 < r1:
            continue
        c1 = _excel_col_index(m.group(2).decode("ascii"))
        c2 = _excel_col_index(m.group(4).decode("ascii"))
        if c2 <= c1:
            continue
        row_map = merges.setdefault(r1 - 1, {})
        row_map[c1] = max(row_map.get(c1, c2), c2)
    return merges


def _stream_header_merges_from_zip_member(
    zf: zipfile.ZipFile,
    member_name: str,
    *,
    max_sheet_bytes: int,
    max_remaining_total_bytes: int,
    max_header_row: int,
) -> tuple[dict[int, dict[int, int]], int]:
    info = zf.getinfo(member_name)
    if info.file_size > max_sheet_bytes:
        raise UnsafeElectionMember("xlsx_sheet_size_exceeded")
    if info.file_size > max_remaining_total_bytes:
        raise UnsafeElectionMember("xlsx_total_scan_size_exceeded")
    total_read = 0
    prev_tail = b""
    capturing = False
    block_buf = bytearray()
    with zf.open(member_name) as fh:
        while True:
            chunk = fh.read(_MERGE_SCAN_CHUNK_BYTES)
            if not chunk:
                break
            if total_read == 0 and b"\x00" in chunk:
                raise UnsafeElectionXML("non_utf8_xlsx_sheet_xml")
            total_read += len(chunk)
            if total_read > max_sheet_bytes:
                raise UnsafeElectionMember("xlsx_sheet_size_exceeded")
            if total_read > max_remaining_total_bytes:
                raise UnsafeElectionMember("xlsx_total_scan_size_exceeded")
            scan_buf = prev_tail + chunk
            if _XML_DECL_FORBIDDEN_RE.search(scan_buf):
                raise UnsafeElectionXML("forbidden_xml_declaration")
            if not capturing:
                open_m = _MERGE_CELLS_OPEN_RE.search(scan_buf)
                if open_m is not None:
                    if open_m.group(1) == b"/>":
                        return {}, total_read
                    capturing = True
                    frag = scan_buf[open_m.start() :]
                    if len(frag) > _MAX_MERGE_BLOCK_BYTES:
                        raise UnsafeElectionMember("xlsx_merge_cells_size_exceeded")
                    block_buf.extend(frag)
                    close_m = _MERGE_CELLS_CLOSE_RE.search(block_buf)
                    if close_m is not None:
                        return (
                            _parse_merge_cell_block(
                                bytes(block_buf[: close_m.end()]),
                                max_header_row=max_header_row,
                            ),
                            total_read,
                        )
            else:
                block_buf.extend(chunk)
                if len(block_buf) > _MAX_MERGE_BLOCK_BYTES:
                    raise UnsafeElectionMember("xlsx_merge_cells_size_exceeded")
                close_m = _MERGE_CELLS_CLOSE_RE.search(block_buf)
                if close_m is not None:
                    return (
                        _parse_merge_cell_block(
                            bytes(block_buf[: close_m.end()]),
                            max_header_row=max_header_row,
                        ),
                        total_read,
                    )
            prev_tail = scan_buf[-_MERGE_SCAN_OVERLAP_BYTES:]
    return {}, total_read


def extract_xlsx_header_merges(
    path: Path,
    *,
    sheet_names: Collection[str] | None = None,
    max_sheet_bytes: int = _MAX_XLSX_MERGE_SCAN_BYTES,
    max_total_bytes: int = _MAX_XLSX_TOTAL_SCAN_BYTES,
    max_header_row: int = _MAX_HEADER_SCAN_ROWS,
) -> dict[str, dict[int, dict[int, int]]]:
    """Extract horizontal/2D OOXML ``<mergeCells>`` spans in rows 1..N per sheet name.

    Uses bounded streaming XML scanning (no full worksheet DOM load), caches distinct
    ZIP member scans against sheet-alias amplification, enforces a cumulative byte
    budget, and propagates ``UnsafeElectionMember``/``UnsafeElectionXML`` guards.
    Returns ``{}`` for non-OOXML workbooks (e.g. legacy ``.xls``).
    """
    target = Path(path)
    if not target.is_file() or not zipfile.is_zipfile(target):
        return {}
    wanted = set(sheet_names) if sheet_names is not None else None
    if wanted is not None and not wanted:
        return {}
    result: dict[str, dict[int, dict[int, int]]] = {}
    member_cache: dict[str, dict[int, dict[int, int]]] = {}
    total_scanned = 0
    with zipfile.ZipFile(target) as zf:
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names or "xl/_rels/workbook.xml.rels" not in names:
            return {}
        wb_root = guarded_xml_root(read_election_member(zf, "xl/workbook.xml"), "xl/workbook.xml")
        rels_root = guarded_xml_root(
            read_election_member(zf, "xl/_rels/workbook.xml.rels"),
            "xl/_rels/workbook.xml.rels",
        )
        rid_to_target: dict[str, str] = {}
        for rel in rels_root.iter():
            if xml_tag(rel.tag) != "relationship":
                continue
            rid = rel.attrib.get("Id", "").strip()
            norm_tgt = _normalize_xlsx_target(rel.attrib.get("Target", ""))
            if rid and norm_tgt and norm_tgt in names:
                rid_to_target[rid] = norm_tgt
        for elem in wb_root.iter():
            if xml_tag(elem.tag) != "sheet":
                continue
            sname = elem.attrib.get("name", "")
            if not sname or (wanted is not None and sname not in wanted):
                continue
            rid = next((v.strip() for k, v in elem.attrib.items() if xml_tag(k) == "id"), "")
            member = rid_to_target.get(rid)
            if not member:
                continue
            if member not in member_cache:
                sheet_merges, scanned = _stream_header_merges_from_zip_member(
                    zf,
                    member,
                    max_sheet_bytes=max_sheet_bytes,
                    max_remaining_total_bytes=max_total_bytes - total_scanned,
                    max_header_row=max_header_row,
                )
                total_scanned += scanned
                member_cache[member] = sheet_merges
            if member_cache[member]:
                result[sname] = member_cache[member]
    return result


def remap_merges_for_nonblank_rows(
    df: pd.DataFrame,
    merges_by_row: Mapping[int, Mapping[int, int]],
) -> dict[int, dict[int, int]]:
    """Remap physical 0-based OOXML merge rows to post-blank-strip logical CSV indices."""
    if not merges_by_row or df.empty:
        return {}
    limit = min(len(df), max(merges_by_row) + 1)
    phys_to_logical: dict[int, int] = {}
    logical = 0
    for phys in range(limit):
        if any(not pd.isna(v) and str(v).strip() for v in df.iloc[phys]):
            phys_to_logical[phys] = logical
            logical += 1
    return {
        phys_to_logical[r]: dict(spans)
        for r, spans in merges_by_row.items()
        if r in phys_to_logical
    }


def trim_trailing_blank_xlsx_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Drop trailing columns whose header AND values are completely blank (e.g. Milwaukee)."""
    out = df
    while out.shape[1] > 1:
        if out.iloc[:, -1].fillna("").astype(str).str.strip().eq("").all():
            out = out.iloc[:, :-1]
        else:
            break
    return out


def xlsx_sheet_to_csv_lines(df: pd.DataFrame) -> list[str]:
    """Trim trailing blank columns and serialize a raw Excel sheet frame to CSV lines."""
    buf = io.StringIO()
    trim_trailing_blank_xlsx_columns(df).fillna("").replace(r"[\r\n]+", " ", regex=True).to_csv(
        buf, index=False, header=False
    )
    return buf.getvalue().splitlines(keepends=True)


def unwrap_cell(value: str) -> str:
    """Unwrap only Excel string literals, preserving expressions and ordinary quoted names."""
    value = (value or "").strip()
    if value.startswith("="):
        return unwrap_excel_formula_literal(value).strip()
    return value


def is_continuation_header(value: str) -> bool:
    return not value.strip() or bool(_CONTINUATION.fullmatch(value.strip()))


def ess_header_index(rows: Sequence[Sequence[str]]) -> int:
    """Prefer an explicit ballot header over an election title with a separate date cell."""
    fallback = None
    for i, row in enumerate(rows[:5]):
        labels = {unwrap_cell(c.lstrip("\ufeff")).lower() for c in row if c.strip()}
        if "cast vote record" in labels and "precinct" in labels:
            return i
        if fallback is None and sum(bool(c.strip()) for c in row) >= 2:
            fallback = i
    return fallback or 0


def ess_contest_columns(
    header: Sequence[str],
    is_metadata: Callable[[str], bool],
    *,
    merge_spans: Mapping[int, int] | None = None,
) -> Iterator[tuple[int, str]]:
    """Carry an ES&S contest across adjacent seats, respecting merges and seat limits."""
    contest = ""
    remaining: int | None = None
    strict_merges = bool(merge_spans)
    for i, name in enumerate(header):
        name = name.strip()
        if not is_continuation_header(name):
            if is_metadata(name) or _TOTALS.fullmatch(name):
                contest = ""
                remaining = None
                continue
            contest = name
            seats = _SEATS.search(name)
            if seats and int(seats[1]) == 0:
                remaining = 0
            elif merge_spans and i in merge_spans:
                remaining = max(1, int(merge_spans[i]) - i + 1)
            elif seats:
                remaining = int(seats[1])
            elif strict_merges:
                remaining = 1
            else:
                remaining = None
        if not contest or (remaining is not None and remaining <= 0):
            continue
        yield i, contest
        if remaining is not None:
            remaining -= 1


@dataclass(frozen=True)
class DominionHeaderSpec:
    version_idx: int
    contest_idx: int
    choice_idx: int
    party_idx: int | None
    meta_idx: int
    header_row_indices: frozenset[int]
    header_end_idx: int


def has_dominion_meta_header(row: Sequence[str]) -> bool:
    """Match distinct metadata tokens, allowing blank prefixes and Excel literal wrappers."""
    hits: set[str] = set()
    for cell in row:
        if not cell:
            continue
        key = re.sub(r"[\s_]+", "", unwrap_cell(cell.lstrip("\ufeff"))).lower()
        if key in _DOMINION_META:
            hits.add(key)
            if len(hits) >= 2:
                return True
    return False


def has_version_token(row: Sequence[str]) -> bool:
    return any(DOMINION_VERSION.fullmatch(unwrap_cell(c.lstrip("\ufeff"))) for c in row if c)


def reject_incomplete_dominion(rows: Sequence[Sequence[str]]) -> None:
    """Never feed a damaged Dominion export to the flat candidate-name parser."""
    if rows and has_version_token(rows[0]) and any(has_dominion_meta_header(r) for r in rows[1:5]):
        raise ValueError("missing_dominion_candidate_headers")


def looks_like_ballot_data(row: Sequence[str]) -> bool:
    """Reject numeric ballot identifiers and binary marks in proposed header rows."""
    values = [unwrap_cell(c) for c in row if c.strip()]
    if not values:
        return False
    return (
        sum(v in ("0", "1") for v in values) >= 2
        or sum(unwrap_cell(c).isdigit() for c in row[:8]) >= 3
        or sum(v.isdigit() for v in values) * 2 >= len(values)
    )


def standard_dominion_header(
    block: Sequence[Sequence[str]], offset: int
) -> DominionHeaderSpec | None:
    """Recognize ordered exports before generic row scoring mistakes Yes/No for ballot marks."""
    banner, contests, choices, *rest = block
    meta = rest[-1]
    versioned = has_version_token(banner)
    # Require aligned contest and choice labels, not just an IPv4-like version or a
    # repeated flat header. The first columns below the banner hold ballot metadata.
    first = next((i for i, c in enumerate(contests) if unwrap_cell(c)), None)
    if not first or any(unwrap_cell(c) for c in choices[:first]):
        return None
    known_meta = has_dominion_meta_header(meta[:first])
    if not versioned and (
        not known_meta or looks_like_ballot_data(contests) or looks_like_ballot_data(choices)
    ):
        return None
    labels = (unwrap_cell(c) for c in choices[first:] if c)
    if not any(label and not label.isdigit() for label in labels):
        return None
    if not known_meta:
        # A version alone needs a real header below the labels. Never consume ballot 1.
        if not any(unwrap_cell(c) for c in meta[:first]) or any(
            unwrap_cell(c).isdigit() for c in meta if c
        ):
            return None
    party = len(block) == 5
    if party and (
        any(unwrap_cell(c) for c in rest[0][:first]) or has_dominion_meta_header(rest[0])
    ):
        return None
    end = offset + len(block)
    return DominionHeaderSpec(
        offset,
        offset + 1,
        offset + 2,
        offset + 3 if party else None,
        end - 1,
        frozenset(range(offset, end)),
        end,
    )
