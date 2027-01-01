"""Keep positive voter-PII evidence separate from incomplete scans.

Pure-stdlib + ``json_pii_scan.normalize_r2_key_path`` (zero R2 or filesystem side effects).
Extracted from ``raw_disposition_taxonomy.py`` so both modules stay concise and easy to audit.
Main entrypoint: ``detect_enclave_pii_marker``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import re
from typing import Any

from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path

CUMBERLAND_NJ_2024_CVR_KEY = (
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/2024__cumberland__CumberlandNJ2024CVR.csv.gz"
)

_PII_ENCLAVE_BOOL_FIELDS: tuple[str, ...] = (
    "contains_possible_voter_pii",
    "contains_pii",
    "pii_confirmed",
    "pii_flagged",
)
_PII_ENCLAVE_TEXT_FIELDS: tuple[str, ...] = (
    "disposition",
    "reason",
    "status",
    "pii",
    "pii_status",
    "pii_verdict",
    "verdict",
    "audit_verdict",
    "adjudicated_verdict",
    "note",
    "notes",
    "pii_note",
    "pii_warning",
    "tags",
)

# Double negations, explicit "=false"/": no"/"=0"/"=failed", and question-marked denials must
# ALWAYS fail closed before any clean-audit phrase is stripped.
_PII_DOUBLE_NEG_OR_FALSE_RE = re.compile(
    r"(?:^|[^a-z0-9])("
    r"not[_ .-]+(?:voter[_ .-]+)?pii[\s=_.-]+(?:free|clean)"
    r"|(?:no|non|zero|without|not)[_ .-]+(?:voter[_ .-]+)?pii(?:[_ .-]+detected)?"
    r"\s*[:=]\s*(?:false|no|0|failed|fail)"
    r"|pii[_ .-]+(?:free|clean)\s*[:=]\s*(?:false|no|0|failed|fail)"
    r"|pii\s*=\s*(?:clean|unchecked_binary)\s*\?"
    r"|(?:no|non|zero|without|not)[_ .-]+(?:voter[_ .-]+)?pii(?:[_ .-]+detected)?\s*\?"
    r")(?=$|[^a-z0-9])",
    re.IGNORECASE,
)

# Only structured PII fields can signal an incomplete scan with a bare status.
_UNREVIEWED = r"(?:unchecked|unreviewed|unscanned)"
_UNREVIEWED_STATUS_RE = re.compile(rf"^{_UNREVIEWED}(?:[_ .-].*)?$", re.IGNORECASE)
# In free text, mask only the binary status so stronger evidence still wins.
_UNREVIEWED_BINARY_RE = re.compile(
    r"(?<![a-z0-9])(?:pii(?:[_ .-]+status)?\s*[:=]\s*)?"
    rf"{_UNREVIEWED}[_ .-]+binary(?![a-z0-9])",
    re.IGNORECASE,
)

# Clean-audit / negation tokens stripped on a token basis before checking PII keywords.
_PII_SCANNED_RE = re.compile(r"(?:^|(?<=[^a-z0-9]))pii[_ .-]+scanned(?=$|[^a-z0-9])", re.IGNORECASE)
_PII_NEGATION_RE = re.compile(
    r"(?:^|(?<=[^a-z0-9]))(?:"
    r"(?:no|non|zero|without|not)[_ .-]+(?:voter[_ .-]+)?pii"
    r"(?:[_ .-]+(?:was[_ .-]+)?(?:detected|found|flagged|hits))?"
    r"|no[_ .-]+pii[_ .-]*;[_ .-]*not[_ .-]+flagged"
    r"|pii[_ .-]+(?:free|clean)"
    r"|pii\s*=\s*clean"
    r"|pii_hits\s*=\s*\[\s*\]"
    r"|pii[_ .-]+scanned"
    r")(?=$|[^a-z0-9])",
    re.IGNORECASE,
)

# Explicit negated PII-content listings (e.g. "no SSN, no DOB, no residential addresses found",
# "no SSNs or DOBs in columns") stripped only when checking mixed notes after a clean-audit token.
_NEGATED_CONTENT_ITEM = (
    r"(?:ssns?|social\s+security(?:\s+numbers?)?|dobs?|date\s+of\s+birth"
    r"|residential\s+address(?:es)?|street\s+address(?:es)?)"
)
_NEGATED_CONTENT_CLAUSE_RE = re.compile(
    rf"(?:^|(?<=[^a-z0-9]))(?:no|zero|without)\s+{_NEGATED_CONTENT_ITEM}"
    rf"(?:\s*(?:,|or|and|nor|/)\s*(?:no\s+)?{_NEGATED_CONTENT_ITEM})*"
    rf"(?:\s+found)?(?=$|[^a-z0-9])",
    re.IGNORECASE,
)

# Check positive content alongside clean or unchecked audit tokens.
# Excludes standalone "Voter ID" (law summaries), polling-place "street addresses",
# "Voter List Maintenance" reports, and generic audit words ("found", "failed", "flagged",
# "positive", "detected", "hits") which are checked only after "PII-scanned" below.
_PII_POSITIVE_CONTENT_RE = re.compile(
    r"(?:^|[^a-z0-9])("
    r"ssns?|social\s+security|dobs?|date\s+of\s+birth|birth[_ .-]+year"
    r"|full[_ .-]+name|first[_ .-]+name|last[_ .-]+name"
    r"|residential\s+address(?:es)?|voter[_ .-]+address(?:es)?"
    r"|voter[_ .-]+names?|voter[_ .-]+rosters?|voter[_ .-]+identifiers?"
    r"|voter[_ .-]+lists?(?![_ .-]+maintenance(?=$|[^a-z0-9]))"
    r"|voter[_ .-]+hits?|impacted[_ .-]+voters"
    r"|voter[_ .-]+id\s*(?:#|numbers?|nos?\b)|drivers?[_ .-]+license"
    r")(?=$|[^a-z0-9])",
    re.IGNORECASE,
)

# Scan-outcome failure/hit indicators checked ONLY when "PII-scanned" was present and
# the remainder is not negated by a clean outcome (no/zero/0/not).
_NEGATED_SCAN_OUTCOME_RE = re.compile(
    r"(?:^|(?<=[^a-z0-9]))(?:no|zero|0|not)\s+(?:was\s+)?(?:failed|positive|flagged|detected|found|hits?)(?=$|[^a-z0-9])",
    re.IGNORECASE,
)
_PII_SCANNED_POSITIVE_RE = re.compile(
    r"(?:^|[^a-z0-9])(failed|positive|flagged|detected|found|\d+\s+hits?)(?=$|[^a-z0-9])",
    re.IGNORECASE,
)

_PII_ENCLAVE_MARKER_RE = re.compile(
    r"(?:^|[^a-z0-9])(pii_confirmed|contains_possible_voter_pii|pii|deficiency[_ .-]+list)"
    r"(?=$|[^a-z0-9])",
    re.IGNORECASE,
)


def _match_pii_enclave_token(text: str, *, unreviewed: bool) -> str | None:
    """Return lowercased PII enclave token after token-level clean-audit stripping, else ``None``.

    Double negations, ``=false``/``: no`` overrides, question-marked denials, and mixed notes
    pairing clean-audit tokens (such as ``PII-scanned`` or ``pii=clean``) with positive PII
    content (or scan-failure indicators after ``PII-scanned``) still fail closed.
    """
    dn = _PII_DOUBLE_NEG_OR_FALSE_RE.search(text)
    if dn is not None:
        return re.sub(r"[^a-z0-9]+", "_", dn.group(1).lower()).strip("_")

    had_pii_scanned = bool(_PII_SCANNED_RE.search(text))
    if unreviewed:
        text = _UNREVIEWED_BINARY_RE.sub(" ", text)
    cleaned, stripped_count = _PII_NEGATION_RE.subn(" ", text)
    m = _PII_ENCLAVE_MARKER_RE.search(cleaned)
    if m is not None:
        return m.group(1).lower()
    if stripped_count > 0 or unreviewed:
        remainder = _NEGATED_CONTENT_CLAUSE_RE.sub(" ", cleaned)
        pos = _PII_POSITIVE_CONTENT_RE.search(remainder)
        if pos is not None:
            return re.sub(r"[^a-z0-9]+", "_", pos.group(1).lower()).strip("_")
        if had_pii_scanned:
            scan_rem = _NEGATED_SCAN_OUTCOME_RE.sub(" ", remainder)
            scan_pos = _PII_SCANNED_POSITIVE_RE.search(scan_rem)
            if scan_pos is not None:
                return re.sub(r"[^a-z0-9]+", "_", scan_pos.group(1).lower()).strip("_")
    return None


@dataclass(frozen=True)
class RawPiiSignals:
    """Positive evidence always takes precedence over a pending review."""

    enclave_marker: str | None = None
    unreviewed: bool = False


def scan_raw_pii_markers(
    r2_key: str,
    *metadata: Mapping[str, Any] | None,
    pii_markers: Iterable[str] = (),
) -> RawPiiSignals:
    """Check the key, supplied markers, manifest and report together, including nested extras."""
    norm = normalize_r2_key_path(r2_key)
    texts = [("filename_or_key", norm)]
    texts.extend(("marker", str(item or "").strip()) for item in pii_markers)
    unreviewed = False
    for entry in metadata:
        if not isinstance(entry, Mapping):
            continue
        for prefix, meta in (("metadata", entry), ("metadata_extra", entry.get("extra"))):
            if not isinstance(meta, Mapping):
                continue
            for field in _PII_ENCLAVE_BOOL_FIELDS:
                if meta.get(field) is True:
                    return RawPiiSignals(f"{prefix}_flag:{field}")
            check = meta.get("pii_check")
            if isinstance(check, Mapping):
                if check.get("pii_detected") is True:
                    return RawPiiSignals(f"{prefix}_pii_check:pii_detected")
                if check.get("checked") is False:
                    unreviewed = True
            for field, text in _metadata_texts(meta):
                if field in {"pii", "pii_status", "pii_verdict"}:
                    if text.lower() in {"positive", "confirmed", "flagged", "detected"}:
                        return RawPiiSignals(f"{prefix}_{field}:{text.lower()}")
                    if _UNREVIEWED_STATUS_RE.match(text):
                        unreviewed = True
                if field == "disposition":
                    if text == "quarantine_unreviewed":
                        unreviewed = True
                    if (
                        prefix == "metadata"
                        and norm == CUMBERLAND_NJ_2024_CVR_KEY
                        and text == "pii_fail_closed_verified"
                    ):
                        continue
                texts.append((f"{prefix}_{field}", text))

    # A separate status or list item can supply the context for a bare content marker.
    unreviewed = unreviewed or any(_UNREVIEWED_BINARY_RE.search(text) for _, text in texts)
    for source, text in texts:
        token = _match_pii_enclave_token(text, unreviewed=unreviewed)
        if token is not None:
            return RawPiiSignals(f"{source}:{token}", unreviewed)
    return RawPiiSignals(unreviewed=unreviewed)


def _metadata_texts(meta: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    for field in _PII_ENCLAVE_TEXT_FIELDS:
        val = meta.get(field)
        if val is None:
            continue
        items = val if isinstance(val, (list, tuple, set, frozenset)) else (val,)
        for item in items:
            yield field, str(item or "").strip()


def detect_enclave_pii_marker(
    r2_key: str,
    *,
    pii_markers: Iterable[str] = (),
    entry_metadata: Mapping[str, Any] | None = None,
) -> str | None:
    """Return the matched voter-PII enclave marker, or ``None`` if no marker is present.

    Matches ``PII_CONFIRMED``, ``contains_possible_voter_pii``, and ``pii`` on
    non-alphanumeric boundaries (stripping single clean-audit phrases safely), inspects
    sequence metadata elements and nested ``entry_metadata["extra"]`` (including
    ``extra.pii_check.pii_detected``), and exempts Cumberland NJ 2024's exact
    ``pii_fail_closed_verified`` disposition value.
    """
    return scan_raw_pii_markers(r2_key, entry_metadata, pii_markers=pii_markers).enclave_marker


__all__ = [
    "CUMBERLAND_NJ_2024_CVR_KEY",
    "RawPiiSignals",
    "detect_enclave_pii_marker",
    "scan_raw_pii_markers",
]
