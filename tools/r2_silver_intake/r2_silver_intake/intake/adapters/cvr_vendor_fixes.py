"""Interpret Hart/NIST contest marks and Dominion/ES&S headers before CVR aggregation.

Only ballot labels, counts and flags leave the XML reader. Never retain write-in text.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
import re
import xml.etree.ElementTree as ET
import zipfile

from r2_silver_intake.compression_utils import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    CorruptCompressedStreamError,
    decompress_bytes_if_needed,
)
from r2_silver_intake.intake.adapters.tabular import (
    MAX_DECOMPRESSED_XML_BYTES,
    _decode_and_guard_xml_bytes,
    prepare_xml_text_for_et,
    unwrap_excel_formula_literal,
)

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


class UnsafeElectionMember(ValueError):
    """Preserve guard refusals across archive handlers that skip corrupt members."""


class UnsafeElectionXML(UnsafeElectionMember):
    def __init__(self, reason: str) -> None:
        # The file-based archive reader propagates ValueErrors starting with "Unsafe".
        super().__init__(f"Unsafe election XML: {reason}")


def read_election_member(
    zf: zipfile.ZipFile,
    name: str,
    *,
    limit: int = DEFAULT_MAX_DECOMPRESSED_BYTES,
    decompress: bool = False,
) -> bytes:
    """Bound the declared size, the ZIP stream and any inner gzip or bzip2 stream."""
    if name.lower().endswith((".xml", ".xml.gz", ".xml.bz2")):
        limit = min(limit, MAX_DECOMPRESSED_XML_BYTES)
    info = zf.getinfo(name)
    error = f"Unsafe election ZIP: zip_member_size_exceeded:{limit}"
    if info.file_size > limit:
        raise UnsafeElectionMember(error)
    with zf.open(info) as member:
        data = member.read(limit + 1)
    if len(data) > limit:
        raise UnsafeElectionMember(error)
    if not decompress:
        return data
    try:
        return decompress_bytes_if_needed(data, max_bytes=limit)
    except CorruptCompressedStreamError as exc:
        raise UnsafeElectionMember(error) from exc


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
    header: Sequence[str], is_metadata: Callable[[str], bool]
) -> Iterator[tuple[int, str]]:
    """Carry an ES&S contest across adjacent seats only, respecting explicit seat limits."""
    contest = ""
    remaining: int | None = None
    for i, name in enumerate(header):
        name = name.strip()
        if not is_continuation_header(name):
            if is_metadata(name) or _TOTALS.fullmatch(name):
                contest = ""
                remaining = None
                continue
            contest = name
            seats = _SEATS.search(name)
            remaining = int(seats[1]) if seats else None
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
