"""Voter-PII enclave marker detection with token-level clean-audit stripping.

Pure-stdlib + ``json_pii_scan.normalize_r2_key_path`` (zero R2 or filesystem side effects).
Extracted from ``raw_disposition_taxonomy.py`` so both modules stay concise and easy to audit.
Main entrypoint: ``detect_enclave_pii_marker``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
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
    r"not[_ .-]+(?:voter[_ .-]+)?pii\s*[=_ .-]+(?:free|clean)"
    r"|(?:no|non|zero|without|not)[_ .-]+(?:voter[_ .-]+)?pii(?:[_ .-]+detected)?"
    r"\s*[:=]\s*(?:false|no|0|failed|fail)"
    r"|pii[_ .-]+(?:free|clean)\s*[:=]\s*(?:false|no|0|failed|fail)"
    r"|pii\s*=\s*(?:clean|unchecked_binary)\s*\?"
    r"|(?:no|non|zero|without|not)[_ .-]+(?:voter[_ .-]+)?pii(?:[_ .-]+detected)?\s*\?"
    r")(?=$|[^a-z0-9])",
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
    r"|pii\s*=\s*(?:clean|unchecked_binary)"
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

# Positive PII content signals checked when a clean-audit token was stripped.
# Excludes standalone "Voter ID" (law summaries), polling-place "street addresses",
# "Voter List Maintenance" reports, and generic audit words ("found", "failed", "flagged",
# "positive", "detected", "hits") which are checked only after "PII-scanned" below.
_PII_POSITIVE_CONTENT_RE = re.compile(
    r"(?:^|[^a-z0-9])("
    r"ssns?|social\s+security|dobs?|date\s+of\s+birth|birth[_ .-]+year"
    r"|full[_ .-]+name|first[_ .-]+name|last[_ .-]+name"
    r"|residential\s+address(?:es)?|voter[_ .-]+address(?:es)?"
    r"|voter[_ .-]+names?|voter[_ .-]+rosters?"
    r"|voter[_ .-]+lists?(?!\s+maintenance\b)"
    r"|voter[_ .-]+hits?|deficiency[_ .-]+list|impacted[_ .-]+voters"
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
    r"(?:^|[^a-z0-9])(pii_confirmed|contains_possible_voter_pii|pii)(?=$|[^a-z0-9])",
    re.IGNORECASE,
)


def _match_pii_enclave_token(text: str) -> str | None:
    """Return lowercased PII enclave token after token-level clean-audit stripping, else ``None``.

    Double negations, ``=false``/``: no`` overrides, question-marked denials, and mixed notes
    pairing clean-audit tokens (such as ``PII-scanned`` or ``pii=clean``) with positive PII
    content (or scan-failure indicators after ``PII-scanned``) still fail closed.
    """
    dn = _PII_DOUBLE_NEG_OR_FALSE_RE.search(text)
    if dn is not None:
        return re.sub(r"[^a-z0-9]+", "_", dn.group(1).lower()).strip("_")

    had_pii_scanned = bool(_PII_SCANNED_RE.search(text))
    cleaned, stripped_count = _PII_NEGATION_RE.subn(" ", text)
    m = _PII_ENCLAVE_MARKER_RE.search(cleaned)
    if m is not None:
        return m.group(1).lower()
    if stripped_count > 0:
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


def _scan_metadata_mapping(
    meta: Mapping[str, Any],
    *,
    norm_key: str,
    prefix: str,
    scan_extra: bool,
) -> str | None:
    for field in _PII_ENCLAVE_BOOL_FIELDS:
        if meta.get(field) is True:
            return f"{prefix}_flag:{field}"

    pii_check = meta.get("pii_check")
    if isinstance(pii_check, Mapping) and pii_check.get("pii_detected") is True:
        return f"{prefix}_pii_check:pii_detected"

    for field in _PII_ENCLAVE_TEXT_FIELDS:
        val = meta.get(field)
        if val is None:
            continue
        items = val if isinstance(val, (list, tuple, set, frozenset)) else (val,)
        for item in items:
            text = str(item or "").strip()
            if (
                prefix == "metadata"
                and field == "disposition"
                and norm_key == CUMBERLAND_NJ_2024_CVR_KEY
                and text == "pii_fail_closed_verified"
            ):
                continue
            tok = _match_pii_enclave_token(text)
            if tok is not None:
                return f"{prefix}_{field}:{tok}"

    if scan_extra:
        extra = meta.get("extra")
        if isinstance(extra, Mapping):
            return _scan_metadata_mapping(
                extra,
                norm_key=norm_key,
                prefix=f"{prefix}_extra",
                scan_extra=False,
            )
    return None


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
    norm = normalize_r2_key_path(r2_key)
    tok = _match_pii_enclave_token(norm)
    if tok is not None:
        return f"filename_or_key:{tok}"

    for marker in pii_markers:
        tok = _match_pii_enclave_token(str(marker or "").strip())
        if tok is not None:
            return f"marker:{tok}"

    if isinstance(entry_metadata, Mapping):
        return _scan_metadata_mapping(
            entry_metadata,
            norm_key=norm,
            prefix="metadata",
            scan_extra=True,
        )
    return None


__all__ = [
    "CUMBERLAND_NJ_2024_CVR_KEY",
    "detect_enclave_pii_marker",
]
