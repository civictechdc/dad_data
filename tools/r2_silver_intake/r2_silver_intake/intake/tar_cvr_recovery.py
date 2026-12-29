"""Safe bounded `.tar.gz` / `.tar` CVR bundle recovery and canonical 16-column dispatch.

Pure local stream processing (zero R2 side effects). Supports Dominion JSON CVR bundles
(e.g., ``2024_glenn_json_bundle.tar.gz``) and streaming CSV/Hart TX Crystal-Reports JBC CVR
bundles (e.g., ``montgomery__2015_2022_csvs.tar.gz``) with strict path-traversal, symlink,
PII, and decompression-cap fail-closed guards.
"""

from __future__ import annotations

import codecs
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
import csv
from dataclasses import dataclass
import io
import json
from pathlib import Path
import re
import tarfile
from typing import Any

import pandas as pd

from r2_silver_intake.compression_utils import (
    DEFAULT_MAX_DECOMPRESSED_BYTES,
    decompress_member_bytes,
)
from r2_silver_intake.intake.adapters.archive_member_rules import (
    is_macos_junk_member,
    validate_member_name,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_COLUMNS,
    _detect_delimiter,
    accumulate_dominion_json_cvr_into,
    aggregate_cvr_delimited_lines,
    assert_cvr_source_allowed,
    extract_dominion_manifest_name,
    finalize_dominion_json_counts,
    load_dominion_manifest_bundle_from_mapping,
    strip_windows_image_mask_paths,
)
from r2_silver_intake.intake.adapters.cvr_vendor_fixes import WRITE_IN
from r2_silver_intake.intake.json_pii_scan import is_pii_refusal_error, normalize_r2_key_path
from r2_silver_intake.intake.pii_policy import (
    classify_pii_columns,
    evaluate_ring_routing,
    is_license_restricted,
    is_path_hard_blocked,
)
from r2_silver_intake.io_utils import decode_text_bytes

DEFAULT_MAX_TAR_MEMBERS: int = 10_000
DEFAULT_MAX_MEMBER_BYTES: int = DEFAULT_MAX_DECOMPRESSED_BYTES
DEFAULT_MAX_TOTAL_DECOMPRESSED_BYTES: int = 2 * 1024 * 1024 * 1024  # 2 GiB streaming ceiling

_TX_TS_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}:\d{2}\s*(?:AM|PM)?$", re.I)
_TX_PAGE_RE = re.compile(r"^Page\s+-?\d+\s+of\s+\d+$", re.I)
_PARTY_SUFFIX_RE = re.compile(r"\s*\|\|\s*([A-Za-z0-9/+\-]{1,12})\s*$")
_UNDERVOTE_TOKENS = frozenset(
    {"undervote", "undervotes", "under vote", "blank", "blank vote", "none", "no selection"}
)
_OVERVOTE_TOKENS = frozenset({"overvote", "overvotes", "over vote", "multiple"})

_DOMINION_SIDECAR_NAMES = frozenset(
    {
        "_bundle_manifest.json",
        "configuration.json",
        "ballottypecontestmanifest.json",
        "districtmanifest.json",
        "districtprecinctportionmanifest.json",
        "districttypemanifest.json",
        "outstackconditionmanifest.json",
        "partymanifest.json",
        "tabulatormanifest.json",
    }
)


@dataclass(frozen=True)
class TarCvrRecoveryResult:
    """Structured output of bounded `.tar.gz` CVR bundle extraction and canonical aggregation."""

    source_r2_key: str
    bundle_kind: str
    cvr_df: pd.DataFrame
    members_parsed: tuple[str, ...]
    members_skipped: tuple[dict[str, str], ...]
    bytes_read: int
    total_votes: int


@dataclass
class _TarByteTracker:
    """Tracks streamed decompressed bytes across an entire tar bundle (fail-closed)."""

    max_member_bytes: int
    max_total_bytes: int
    total_bytes: int = 0

    def charge(self, nbytes: int, *, member_name: str, member_total: int) -> None:
        if member_total > self.max_member_bytes:
            raise ValueError(
                f"decompression_limit_exceeded({member_name}): "
                f"member {member_total} > {self.max_member_bytes}"
            )
        self.total_bytes += nbytes
        if self.total_bytes > self.max_total_bytes:
            raise ValueError(
                f"decompression_limit_exceeded({member_name}): "
                f"total {self.total_bytes} > {self.max_total_bytes}"
            )


def _open_tar_source(source: Path | bytes | bytearray) -> tarfile.TarFile:
    if isinstance(source, (bytes, bytearray)):
        return tarfile.open(fileobj=io.BytesIO(bytes(source)), mode="r:*")
    return tarfile.open(source, mode="r:*")


def _clean_tar_member_name(name: str) -> str:
    norm = normalize_r2_key_path(name)
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _validate_tar_member(
    member: tarfile.TarInfo,
    *,
    source_r2_key: str,
    max_member_bytes: int,
) -> tuple[bool, str]:
    """Validate path safety, member type, header size, macOS junk, and PII hard-blocks."""
    validate_member_name(member.name)
    if member.issym() or member.islnk():
        raise ValueError(f"Unsafe tar member type blocked (link): {member.name!r}")
    if not (member.isfile() or member.isdir()):
        raise ValueError(f"Unsafe tar member type blocked (special file): {member.name!r}")
    if member.size < 0 or member.size > max_member_bytes:
        raise ValueError(
            f"decompression_limit_exceeded({member.name}): {member.size} > {max_member_bytes}"
        )
    if member.isdir():
        if member.size != 0:
            raise ValueError(
                f"Unsafe tar directory member with non-zero size: {member.name!r} ({member.size})"
            )
        return False, "directory"
    if is_macos_junk_member(member.name):
        return False, "macos_junk"
    clean_name = _clean_tar_member_name(member.name)
    if not clean_name or clean_name == ".":
        return False, "empty_member_name"
    path_block = is_path_hard_blocked(source_r2_key, allowlist_key=clean_name)
    if path_block is not None:
        raise ValueError(f"pii_hard_blocked_tar_member({clean_name}): {path_block}")
    return True, clean_name


def _read_member_bytes_bounded(
    fh: Any,
    *,
    member_name: str,
    tracker: _TarByteTracker,
    decompress_inner: bool = True,
) -> bytes:
    """Read one tar member into memory under strict member + total byte caps."""
    chunks: list[bytes] = []
    member_read = 0
    while True:
        cap_rem = min(
            tracker.max_member_bytes - member_read,
            tracker.max_total_bytes - tracker.total_bytes,
        )
        if cap_rem < 0:
            raise ValueError(f"decompression_limit_exceeded({member_name}): budget exhausted")
        block = fh.read(min(1 << 20, cap_rem + 1))
        if not block:
            break
        member_read += len(block)
        tracker.charge(len(block), member_name=member_name, member_total=member_read)
        chunks.append(block)
    raw = b"".join(chunks)
    if decompress_inner and (raw[:2] == b"\x1f\x8b" or raw[:3] == b"BZh"):
        max_inner = min(
            tracker.max_member_bytes,
            max(1, tracker.max_total_bytes - tracker.total_bytes + len(raw)),
        )
        try:
            expanded = decompress_member_bytes(raw, max_bytes=max_inner)
        except OSError as exc:
            if "exceeds_limit" in str(exc):
                raise ValueError(
                    f"decompression_limit_exceeded({member_name}): inner > {max_inner}"
                ) from exc
            raise
        extra = max(0, len(expanded) - len(raw))
        if extra:
            tracker.charge(extra, member_name=member_name, member_total=len(expanded))
        return expanded
    return raw


def _detect_stream_encoding(head: bytes) -> str:
    """Detect UTF-16 BOM / BOM-less UTF-16LE / UTF-8-sig from the leading chunk."""
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if len(head) >= 4:
        sample = head[: min(len(head), 1024)]
        even_nuls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nuls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        pairs = max(len(sample) // 2, 1)
        if odd_nuls / pairs >= 0.35 and even_nuls / pairs <= 0.05:
            return "utf-16-le"
        if even_nuls / pairs >= 0.35 and odd_nuls / pairs <= 0.05:
            return "utf-16-be"
    return "utf-8-sig"


def _decode_8bit_line(raw_line: bytes, *, strip_bom: bool) -> str:
    """Decode one 8-bit CSV line strictly as UTF-8, falling back to cp1252 then latin-1."""
    try:
        return raw_line.decode("utf-8-sig" if strip_bom else "utf-8")
    except UnicodeDecodeError:
        try:
            text = raw_line.decode("cp1252")
        except UnicodeDecodeError:
            text = raw_line.decode("latin-1")
        return text.lstrip("\ufeff") if strip_bom else text


def _iter_bounded_text_lines(
    fh: Any,
    *,
    member_name: str,
    tracker: _TarByteTracker,
    chunk_size: int = 262_144,
) -> Iterator[str]:
    """Stream BOM/UTF-16/cp1252-aware text lines from a tar CSV member under exact byte ceilings."""
    member_read = 0
    leftover_text = ""
    leftover_bytes = b""
    enc: str | None = None
    decoder: codecs.IncrementalDecoder | None = None
    first_8bit_line = True
    while True:
        cap_rem = min(
            tracker.max_member_bytes - member_read,
            tracker.max_total_bytes - tracker.total_bytes,
        )
        if cap_rem < 0:
            raise ValueError(f"decompression_limit_exceeded({member_name}): budget exhausted")
        chunk = fh.read(min(chunk_size, cap_rem + 1))
        if not chunk:
            break
        member_read += len(chunk)
        tracker.charge(len(chunk), member_name=member_name, member_total=member_read)
        if enc is None:
            enc = _detect_stream_encoding(chunk)
            if enc != "utf-8-sig":
                decoder = codecs.getincrementaldecoder(enc)(errors="replace")
        if decoder is not None:
            text_chunk = decoder.decode(chunk, final=False)
            if not text_chunk:
                continue
            combined = leftover_text + text_chunk
            lines = combined.splitlines(keepends=True)
            if lines and not lines[-1].endswith("\n"):
                leftover_text = lines.pop()
            else:
                leftover_text = ""
            yield from lines
        else:
            combined_b = leftover_bytes + chunk
            raw_lines = combined_b.splitlines(keepends=True)
            if raw_lines and not raw_lines[-1].endswith(b"\n"):
                leftover_bytes = raw_lines.pop()
            else:
                leftover_bytes = b""
            for raw_line in raw_lines:
                yield _decode_8bit_line(raw_line, strip_bom=first_8bit_line)
                first_8bit_line = False
    if decoder is not None:
        tail = decoder.decode(b"", final=True)
        if tail:
            leftover_text += tail
        if leftover_text:
            yield from leftover_text.splitlines(keepends=True)
    elif leftover_bytes:
        for raw_line in leftover_bytes.splitlines(keepends=True):
            yield _decode_8bit_line(raw_line, strip_bom=first_8bit_line)
            first_8bit_line = False


def _clean_hart_label(raw: str) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    s = re.sub(r"(?<!\|)\|(?!\|)", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _infer_hart_ballot_type(label: str, member_name: str) -> str:
    hay = f"{label} {member_name}".lower()
    if re.search(r"(?:^|[^a-z])ev(?:[^a-z]|$)|early[_\s-]*vot", hay):
        return "Early Voting"
    if re.search(r"(?:^|[^a-z])ed(?:[^a-z]|$)|election[_\s-]*day", hay):
        return "Election Day"
    if "mail" in hay or "absentee" in hay:
        return "Mail/Absentee"
    return ""


def is_hart_tx_crystal_jbc_rows(rows: Sequence[Sequence[str]]) -> bool:
    """Detect Montgomery TX Crystal-Reports Hart JBC CSVs (2/4-col banners + 5/7-col marks)."""
    if not rows:
        return False
    mark_hits = 0
    has_banner = False
    for r in rows[:16]:
        n = len(r)
        if n in (2, 4) and any("contest title" in str(c).strip().lower() for c in r):
            has_banner = True
        if n == 5 and _TX_TS_RE.match(r[3].strip()) and _TX_PAGE_RE.match(r[4].strip()):
            mark_hits += 1
        elif n == 7 and _TX_TS_RE.match(r[5].strip()) and _TX_PAGE_RE.match(r[6].strip()):
            mark_hits += 1
    return mark_hits >= 2 or (has_banner and mark_hits >= 1)


def aggregate_hart_tx_crystal_jbc_lines(
    lines: Iterable[str],
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    jurisdiction_name: str = "",
    election_label: str = "",
    member_name: str = "",
    reconciled_vs_official: bool = False,
) -> pd.DataFrame:
    """Stream-aggregate Crystal-Reports 5/7-col Hart TX JBC CVR lines into 16 canonical cols."""
    counts: Counter[tuple[str, str, str, str, str, str, bool, bool, bool]] = Counter()
    active_election = election_label.strip()
    reader = csv.reader(lines)

    for row in reader:
        n = len(row)
        if n == 2:
            if row[1].strip().lower() == "votes by precinct" and row[0].strip():
                active_election = _clean_hart_label(row[0])
            continue
        if n == 4:
            if row[1].strip().lower() == "votes by precinct" and row[0].strip():
                active_election = _clean_hart_label(row[0])
            continue

        if n == 5 and _TX_TS_RE.match(row[3].strip()) and _TX_PAGE_RE.match(row[4].strip()):
            raw_contest, raw_sel, raw_extra = row[0], row[1], row[2]
            row_election = active_election
        elif n == 7 and _TX_TS_RE.match(row[5].strip()) and _TX_PAGE_RE.match(row[6].strip()):
            row_election = _clean_hart_label(row[0]) or active_election
            if row_election:
                active_election = row_election
            raw_contest, raw_sel, raw_extra = row[2], row[3], row[4]
        else:
            continue

        contest_full = _clean_hart_label(raw_contest)
        if not contest_full or contest_full.lower() == "contest title":
            continue
        party = ""
        m_party = _PARTY_SUFFIX_RE.search(contest_full)
        if m_party:
            party = m_party.group(1).upper()
            contest_clean = contest_full[: m_party.start()].strip() or contest_full
        else:
            contest_clean = contest_full

        sel_raw = _clean_hart_label(raw_sel)
        extra = _clean_hart_label(raw_extra)
        if not sel_raw and not extra:
            continue
        if not sel_raw and extra:
            sel_raw = f"Write-in: {extra}"
        elif extra and WRITE_IN.search(sel_raw) and extra.lower() not in sel_raw.lower():
            sel_raw = f"{sel_raw}: {extra}"

        sel_low = sel_raw.lower()
        is_under = sel_low in _UNDERVOTE_TOKENS or sel_low == "no choice"
        is_over = sel_low in _OVERVOTE_TOKENS
        is_wi = bool(WRITE_IN.search(sel_raw) or WRITE_IN.search(extra))
        eff_sel = "UNDERVOTE" if is_under else ("OVERVOTE" if is_over else sel_raw)
        btype = _infer_hart_ballot_type(row_election, member_name)
        eff_election = row_election or election_label
        counts[
            (eff_election, "", btype, contest_clean, eff_sel, party, is_over, is_under, is_wi)
        ] += 1

    if not counts:
        return pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))

    rows_out = [
        {
            "vendor_format": "hart_tx_jbc_csv",
            "source_r2_key": source_r2_key,
            "source_sha256": source_sha256,
            "source_trust": source_trust,
            "reconciled_vs_official": bool(reconciled_vs_official),
            "jurisdiction_name": jurisdiction_name,
            "election_label": elab,
            "precinct_name": prec,
            "ballot_type": btype,
            "contest_name": cname,
            "selection_name": sname,
            "party": party,
            "is_overvote": is_over,
            "is_undervote": is_under,
            "is_writein": is_wi,
            "votes": int(votes),
        }
        for (elab, prec, btype, cname, sname, party, is_over, is_under, is_wi), votes in sorted(
            counts.items()
        )
    ]
    return pd.DataFrame(rows_out, columns=list(CVR_CANONICAL_COLUMNS))


def _check_delimited_header_pii(
    head_rows: Sequence[Sequence[str]],
    *,
    source_r2_key: str,
    member_name: str,
) -> None:
    """Fail closed if any leading header row or sampled row exposes voter PII or SSNs."""
    if not head_rows:
        return
    sample_row_dicts: list[dict[str, str]] = [
        {f"col_{idx}": str(val).strip() for idx, val in enumerate(row) if str(val).strip()}
        for row in head_rows[:16]
    ]
    for row_idx, row in enumerate(head_rows[:6]):
        tokens = [str(c).strip() for c in row if str(c).strip()]
        if not tokens:
            continue
        ring = evaluate_ring_routing(
            tokens,
            sample_rows=sample_row_dicts if row_idx == 0 else None,
            r2_key=source_r2_key,
            allowlist_key=member_name,
            enforce_license_gate=False,
        )
        if ring["has_pii"] or ring["ring"] != "ring0_public":
            raise ValueError(f"pii_col_gate({member_name}): {ring['reason']}")


def _check_output_contests_pii(
    df: pd.DataFrame,
    *,
    source_r2_key: str,
    member_name: str,
) -> None:
    """Fail closed if aggregated canonical CVR ``contest_name`` labels expose PII headers."""
    if df.empty or "contest_name" not in df.columns:
        return
    contests = [str(c).strip() for c in df["contest_name"].dropna().unique() if str(c).strip()]
    if not contests:
        return
    policy = classify_pii_columns(
        contests,
        r2_key=source_r2_key,
        allowlist_key=member_name,
        enforce_license_gate=False,
    )
    if not policy["admissible"]:
        raise ValueError(f"pii_col_gate({member_name}:contest_name): {policy['reason']}")


def _recover_dominion_json_tar(
    source: Path | bytes | bytearray,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    jurisdiction_name: str,
    election_label: str,
    reconciled_vs_official: bool,
    max_members: int,
    max_member_bytes: int,
    max_total_bytes: int,
) -> TarCvrRecoveryResult:
    tracker = _TarByteTracker(max_member_bytes=max_member_bytes, max_total_bytes=max_total_bytes)
    manifest_bytes: dict[str, bytes] = {}
    skipped: list[dict[str, str]] = []
    parsed_members: list[str] = []

    # Pass 1: validate every member & collect all *Manifest.json payloads regardless of tar order.
    declared_total = 0
    with _open_tar_source(source) as tf:
        member_seen = 0
        for member in tf:
            member_seen += 1
            if member_seen > max_members:
                raise ValueError(
                    f"decompression_limit_exceeded({source_r2_key}): members > {max_members}"
                )
            ok, info = _validate_tar_member(
                member,
                source_r2_key=source_r2_key,
                max_member_bytes=max_member_bytes,
            )
            declared_total += member.size
            if declared_total > max_total_bytes:
                raise ValueError(
                    f"decompression_limit_exceeded({member.name}): "
                    f"total {declared_total} > {max_total_bytes}"
                )
            if not ok:
                skipped.append({"member": member.name, "reason": info})
                if member.size > 0:
                    tracker.charge(member.size, member_name=member.name, member_total=member.size)
                continue
            clean_name = info
            if extract_dominion_manifest_name(clean_name) is not None:
                fh = tf.extractfile(member)
                if fh is not None:
                    manifest_bytes[clean_name] = _read_member_bytes_bounded(
                        fh,
                        member_name=clean_name,
                        tracker=tracker,
                    )

    (contests, candidates, precincts, groups), (ev_label, ev_jur) = (
        load_dominion_manifest_bundle_from_mapping(manifest_bytes)
    )
    raw_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool, int | None]] = Counter()
    ranks_by_contest: dict[str, set[int]] = defaultdict(set)
    hint_label = ev_label
    hint_jur = ev_jur

    # Pass 2: stream each CvrExport*.json payload through canonical Dominion JSON aggregator.
    with _open_tar_source(source) as tf:
        for member in tf:
            ok, info = _validate_tar_member(
                member,
                source_r2_key=source_r2_key,
                max_member_bytes=max_member_bytes,
            )
            if not ok:
                continue
            clean_name = info
            base_low = clean_name.rsplit("/", 1)[-1].lower()
            base_uncomp = re.sub(r"\.(?:gz|bz2)$", "", base_low)
            if (
                extract_dominion_manifest_name(clean_name) is not None
                or base_uncomp in _DOMINION_SIDECAR_NAMES
            ):
                skipped.append({"member": clean_name, "reason": "dominion_manifest_or_sidecar"})
                if extract_dominion_manifest_name(clean_name) is None and member.size > 0:
                    tracker.charge(member.size, member_name=clean_name, member_total=member.size)
                continue
            if not base_uncomp.endswith(".json"):
                skipped.append({"member": clean_name, "reason": "non_json_member"})
                if member.size > 0:
                    tracker.charge(member.size, member_name=clean_name, member_total=member.size)
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue
            payload = _read_member_bytes_bounded(fh, member_name=clean_name, tracker=tracker)
            try:
                el, jur = accumulate_dominion_json_cvr_into(
                    payload,
                    raw_counts,
                    ranks_by_contest,
                    contest_lookup=contests,
                    candidate_lookup=candidates,
                    precinct_lookup=precincts,
                    counting_group_lookup=groups,
                )
            except Exception as exc:
                if is_pii_refusal_error(exc):
                    raise
                if isinstance(exc, (json.JSONDecodeError, ValueError)):
                    skipped.append({"member": clean_name, "reason": f"json_skip:{exc}"})
                    continue
                raise
            if el and not hint_label:
                hint_label = el
            if jur and not hint_jur:
                hint_jur = jur
            parsed_members.append(clean_name)

    eff_election = election_label or strip_windows_image_mask_paths(hint_label)
    eff_jur = jurisdiction_name or strip_windows_image_mask_paths(hint_jur)
    cvr_df = finalize_dominion_json_counts(
        raw_counts,
        ranks_by_contest,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=eff_jur,
        election_label=eff_election,
        reconciled_vs_official=reconciled_vs_official,
    )
    total_votes = int(cvr_df["votes"].sum()) if not cvr_df.empty else 0
    return TarCvrRecoveryResult(
        source_r2_key=source_r2_key,
        bundle_kind="dominion_json_tar",
        cvr_df=cvr_df,
        members_parsed=tuple(parsed_members),
        members_skipped=tuple(skipped),
        bytes_read=tracker.total_bytes,
        total_votes=total_votes,
    )


def _recover_delimited_csv_tar(
    source: Path | bytes | bytearray,
    *,
    source_r2_key: str,
    source_sha256: str,
    source_trust: str,
    jurisdiction_name: str,
    election_label: str,
    reconciled_vs_official: bool,
    max_members: int,
    max_member_bytes: int,
    max_total_bytes: int,
) -> TarCvrRecoveryResult:
    tracker = _TarByteTracker(max_member_bytes=max_member_bytes, max_total_bytes=max_total_bytes)
    frames: list[pd.DataFrame] = []
    parsed_members: list[str] = []
    skipped: list[dict[str, str]] = []

    with _open_tar_source(source) as tf:
        member_seen = 0
        for member in tf:
            member_seen += 1
            if member_seen > max_members:
                raise ValueError(
                    f"decompression_limit_exceeded({source_r2_key}): members > {max_members}"
                )
            ok, info = _validate_tar_member(
                member,
                source_r2_key=source_r2_key,
                max_member_bytes=max_member_bytes,
            )
            if not ok:
                skipped.append({"member": member.name, "reason": info})
                if member.size > 0:
                    tracker.charge(member.size, member_name=member.name, member_total=member.size)
                continue
            clean_name = info
            low = clean_name.lower()
            if not low.endswith((".csv", ".tsv", ".txt", ".csv.gz", ".tsv.gz", ".csv.bz2")):
                skipped.append({"member": clean_name, "reason": "non_delimited_member"})
                if member.size > 0:
                    tracker.charge(member.size, member_name=clean_name, member_total=member.size)
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue

            member_r2_key = f"{source_r2_key}::{clean_name}"
            if low.endswith((".gz", ".bz2")):
                raw = _read_member_bytes_bounded(fh, member_name=clean_name, tracker=tracker)
                text = decode_text_bytes(raw)
                line_iter: Iterator[str] = iter(text.splitlines(keepends=True))
            else:
                line_iter = _iter_bounded_text_lines(fh, member_name=clean_name, tracker=tracker)

            # Peek up to 16 non-empty physical lines to sniff delimiter and CVR dialect.
            head_lines: list[str] = []
            for ln in line_iter:
                head_lines.append(ln)
                if sum(1 for x in head_lines if x.strip()) >= 16 or len(head_lines) >= 32:
                    break
            if not head_lines:
                skipped.append({"member": clean_name, "reason": "empty_member"})
                continue

            non_empty_head = [ln for ln in head_lines if ln.strip()]
            eff_delim = _detect_delimiter(non_empty_head) if non_empty_head else ","
            head_rows = list(csv.reader(head_lines, delimiter=eff_delim))

            def _chained_lines(prefix: list[str], rest: Iterator[str]) -> Iterator[str]:
                yield from prefix
                yield from rest

            full_stream = _chained_lines(head_lines, line_iter)
            if is_hart_tx_crystal_jbc_rows(head_rows):
                df = aggregate_hart_tx_crystal_jbc_lines(
                    full_stream,
                    source_r2_key=member_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    election_label=election_label,
                    member_name=clean_name,
                    reconciled_vs_official=reconciled_vs_official,
                )
            else:
                _check_delimited_header_pii(
                    head_rows,
                    source_r2_key=source_r2_key,
                    member_name=clean_name,
                )
                df = aggregate_cvr_delimited_lines(
                    full_stream,
                    source_r2_key=member_r2_key,
                    source_sha256=source_sha256,
                    source_trust=source_trust,
                    jurisdiction_name=jurisdiction_name,
                    election_label=election_label,
                    delimiter=eff_delim,
                    reconciled_vs_official=reconciled_vs_official,
                )
                _check_output_contests_pii(
                    df,
                    source_r2_key=source_r2_key,
                    member_name=clean_name,
                )

            if not df.empty:
                frames.append(df)
                parsed_members.append(clean_name)
            else:
                skipped.append({"member": clean_name, "reason": "zero_cvr_rows"})

    out_df = (
        pd.concat(frames, ignore_index=True)
        if frames
        else pd.DataFrame(columns=list(CVR_CANONICAL_COLUMNS))
    )
    total_votes = int(out_df["votes"].sum()) if not out_df.empty else 0
    return TarCvrRecoveryResult(
        source_r2_key=source_r2_key,
        bundle_kind="delimited_csv_tar",
        cvr_df=out_df,
        members_parsed=tuple(parsed_members),
        members_skipped=tuple(skipped),
        bytes_read=tracker.total_bytes,
        total_votes=total_votes,
    )


def recover_tar_cvr_bundle(
    source: Path | bytes | bytearray,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    source_trust: str = "unverified_third_party_mirror",
    license_class: str = "open_academic_civic",
    jurisdiction_name: str = "",
    election_label: str = "",
    reconciled_vs_official: bool = False,
    enforce_license_gate: bool = True,
    allow_quarantined: bool = False,
    max_members: int = DEFAULT_MAX_TAR_MEMBERS,
    max_member_bytes: int = DEFAULT_MAX_MEMBER_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_DECOMPRESSED_BYTES,
) -> TarCvrRecoveryResult:
    """Safely extract and canonically aggregate a `.tar.gz` / `.tar` JSON or CSV CVR bundle."""
    # Enforce license and hard-path blocks unconditionally before assert_cvr_source_allowed
    # so allow_quarantined=True can never bypass privacy/license gates.
    if enforce_license_gate and is_license_restricted(license_class):
        raise ValueError(f"Refusing PII-restricted CVR input {source_r2_key!r}")
    path_block = is_path_hard_blocked(source_r2_key)
    if path_block is not None:
        raise ValueError(
            f"Refusing hard-blocked PII path CVR input {source_r2_key!r}: {path_block}"
        )
    assert_cvr_source_allowed(
        source_r2_key,
        license_class=license_class,
        allow_quarantined=allow_quarantined,
        enforce_license_gate=enforce_license_gate,
    )

    # Pre-scan member table once to validate path/type/size safety and choose JSON vs CSV dispatch.
    json_count = 0
    csv_count = 0
    declared_total = 0
    with _open_tar_source(source) as tf:
        seen = 0
        for member in tf:
            seen += 1
            if seen > max_members:
                raise ValueError(
                    f"decompression_limit_exceeded({source_r2_key}): members > {max_members}"
                )
            ok, info = _validate_tar_member(
                member,
                source_r2_key=source_r2_key,
                max_member_bytes=max_member_bytes,
            )
            declared_total += member.size
            if declared_total > max_total_bytes:
                raise ValueError(
                    f"decompression_limit_exceeded({member.name}): "
                    f"total {declared_total} > {max_total_bytes}"
                )
            if not ok:
                continue
            low = info.lower()
            if low.endswith((".json", ".json.gz", ".json.bz2")):
                json_count += 1
            elif low.endswith((".csv", ".tsv", ".txt", ".csv.gz", ".tsv.gz", ".csv.bz2")):
                csv_count += 1

    if json_count > 0 and json_count >= csv_count:
        return _recover_dominion_json_tar(
            source,
            source_r2_key=source_r2_key,
            source_sha256=source_sha256,
            source_trust=source_trust,
            jurisdiction_name=jurisdiction_name,
            election_label=election_label,
            reconciled_vs_official=reconciled_vs_official,
            max_members=max_members,
            max_member_bytes=max_member_bytes,
            max_total_bytes=max_total_bytes,
        )
    return _recover_delimited_csv_tar(
        source,
        source_r2_key=source_r2_key,
        source_sha256=source_sha256,
        source_trust=source_trust,
        jurisdiction_name=jurisdiction_name,
        election_label=election_label,
        reconciled_vs_official=reconciled_vs_official,
        max_members=max_members,
        max_member_bytes=max_member_bytes,
        max_total_bytes=max_total_bytes,
    )


__all__ = [
    "DEFAULT_MAX_MEMBER_BYTES",
    "DEFAULT_MAX_TAR_MEMBERS",
    "DEFAULT_MAX_TOTAL_DECOMPRESSED_BYTES",
    "TarCvrRecoveryResult",
    "aggregate_hart_tx_crystal_jbc_lines",
    "is_hart_tx_crystal_jbc_rows",
    "recover_tar_cvr_bundle",
]
