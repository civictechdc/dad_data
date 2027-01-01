"""ODCS 3-value source-trust classification and mirror reconciliation guards.

Pure-Python module consumed by Silver intake and the Gold bridge facade; zero R2 network calls.
"""

from __future__ import annotations

import re

import pandas as pd

VALID_SOURCE_TRUST_VALUES: frozenset[str] = frozenset(
    {
        "official_or_primary",
        "civic_or_academic_reference",
        "unverified_third_party_mirror",
    }
)
LEGACY_SOURCE_TRUST_MAP: dict[str, str] = {
    "academic_or_research": "civic_or_academic_reference",
}

_UNVERIFIED_MIRROR_SUBSTRINGS: tuple[str, ...] = (
    "votedatabase",
    "cvr_rcv_mirror",
    "tier29c_mirrors",
    "hcr_mirror",
    "activist",
    "unofficial_mirror",
    "third_party_results_mirror",
)
_CVR_MIRROR_SEG_RE = re.compile(r"(?:^|[/_])cvr_mirror(?:/|$|_)", re.IGNORECASE)
_VDB_LEAF_RE = re.compile(r"^vdb_", re.IGNORECASE)

_CIVIC_ACADEMIC_SUBSTRINGS: tuple[str, ...] = (
    "openelections",
    "openelex",
    "jcervas",
    "medsl",
    "fairvote",
    "democracy_fund_voter_study_group",
    "democracy_fund",
    "nationscape",
    "harvard_dataverse",
    "dataverse",
    "academic_catalog",
    "voter_study",
    "voter_survey",
    "5b_policy_surveys_dv",
    "vest_",
    "alarm_fifty_states",
    "round2_wayback_and_faculty",
)
_CIVIC_ACADEMIC_TOKEN_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:rdh|census|eac|mit)(?:[^a-z0-9]|$)|(?:^|[^a-z0-9])acad_",
    re.IGNORECASE,
)
_DV_LEAF_RE = re.compile(r"^dv_", re.IGNORECASE)
_KEY_MIRROR_TOKEN_RE = re.compile(r"(?:^|[^a-z0-9])mirrors?(?:[^a-z0-9]|$)", re.IGNORECASE)
_SAFE_MIRROR_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "tier18_greedy_dataverse_mirrors",
        "round1_open_mirrors",
        "round2_wayback_and_faculty",
        "github_2026",
    }
)
_SAFE_MIRROR_GROUPS: frozenset[str] = frozenset(
    {
        "tier18_greedy_dataverse_mirrors",
        "round1_open_mirrors",
    }
)
_MINNEAPOLIS_OFFICIAL_PATH_MARKER = "round1_open_mirrors/minneapolis_official_cvr/"


def _normalize_path_text(r2_key: str) -> str:
    return (r2_key or "").replace("\\", "/").strip()


def _is_unverified_mirror_key(r2_key: str, source_group: str = "") -> bool:
    norm_key = _normalize_path_text(r2_key).lower()
    norm_group = _normalize_path_text(source_group).lower()
    combined = f"{norm_key} {norm_group}"
    if any(tok in combined for tok in _UNVERIFIED_MIRROR_SUBSTRINGS):
        return True
    if _CVR_MIRROR_SEG_RE.search(norm_key) or _CVR_MIRROR_SEG_RE.search(norm_group):
        return True
    leaf = norm_key.rsplit("/", 1)[-1]
    if _VDB_LEAF_RE.search(leaf):
        return True
    if "tier29e_final_pickups/" in norm_key and ("/vdb_" in norm_key or "mirror" in leaf):
        return True
    if _KEY_MIRROR_TOKEN_RE.search(norm_group) and norm_group not in _SAFE_MIRROR_GROUPS:
        return True
    segments = [s for s in norm_key.split("/") if s]
    if any(
        seg not in _SAFE_MIRROR_PATH_SEGMENTS and _KEY_MIRROR_TOKEN_RE.search(seg)
        for seg in segments
    ):
        return True
    return False


def _is_civic_or_academic_key(r2_key: str, source_group: str = "") -> bool:
    norm_key = _normalize_path_text(r2_key).lower()
    norm_group = _normalize_path_text(source_group).lower()
    combined = f"{norm_key} {norm_group}"
    if _MINNEAPOLIS_OFFICIAL_PATH_MARKER in norm_key:
        return False
    if any(tok in combined for tok in _CIVIC_ACADEMIC_SUBSTRINGS):
        return True
    leaf = norm_key.rsplit("/", 1)[-1]
    if "5h_tier2_enrichment/" in norm_key and _DV_LEAF_RE.search(leaf):
        return True
    return bool(_CIVIC_ACADEMIC_TOKEN_RE.search(combined))


def infer_source_trust(
    r2_key: str,
    *,
    existing_trust: str | None = None,
    source_group: str = "",
) -> str:
    """Classify an artifact strictly into the 3-value ODCS ``source_trust`` enum.

    Third-party mirror patterns and unrecognized non-empty existing trust strings always fail
    closed to ``"unverified_third_party_mirror"``. Legacy ``"academic_or_research"`` maps to
    ``"civic_or_academic_reference"``. Civic/academic sources never receive
    ``"official_or_primary"``.
    """
    raw_existing = (existing_trust or "").strip().lower()
    mapped_existing = LEGACY_SOURCE_TRUST_MAP.get(raw_existing, raw_existing)

    if _is_unverified_mirror_key(r2_key, source_group):
        return "unverified_third_party_mirror"
    if mapped_existing == "unverified_third_party_mirror":
        return "unverified_third_party_mirror"
    if mapped_existing and mapped_existing not in VALID_SOURCE_TRUST_VALUES:
        return "unverified_third_party_mirror"
    if _is_civic_or_academic_key(r2_key, source_group):
        return "civic_or_academic_reference"
    if mapped_existing == "civic_or_academic_reference":
        return "civic_or_academic_reference"
    return "official_or_primary"


def enforce_trust_reconciliation(
    source_trust: str,
    reconciled_vs_official: bool,
) -> bool:
    """Enforce ODCS ``cvr-no-unverified-mirror-reconciled`` fail-closed."""
    raw = (source_trust or "").strip().lower()
    normalized = LEGACY_SOURCE_TRUST_MAP.get(raw, raw)
    if normalized not in ("official_or_primary", "civic_or_academic_reference"):
        return False
    return bool(reconciled_vs_official)


def normalize_trust_columns(
    df: pd.DataFrame,
    *,
    source_key_col: str = "source_r2_key",
    source_group_col: str = "source_group",
    trust_col: str = "source_trust",
    reconciled_col: str = "reconciled_vs_official",
) -> pd.DataFrame:
    """Return a copy of ``df`` with normalized ODCS trust enum and mirror reconciliation guard."""
    if df.empty:
        return df.copy()
    out = df.copy()
    has_key = source_key_col in out.columns
    has_group = source_group_col in out.columns
    has_trust = trust_col in out.columns

    keys = out[source_key_col].fillna("").astype(str).tolist() if has_key else [""] * len(out)
    groups = out[source_group_col].fillna("").astype(str).tolist() if has_group else [""] * len(out)
    existing = out[trust_col].fillna("").astype(str).tolist() if has_trust else [""] * len(out)

    new_trusts = [
        infer_source_trust(rk, existing_trust=et or None, source_group=sg)
        for rk, sg, et in zip(keys, groups, existing, strict=False)
    ]
    out[trust_col] = new_trusts
    if reconciled_col in out.columns:
        is_mirror = pd.Series(
            [t == "unverified_third_party_mirror" for t in new_trusts],
            index=out.index,
            dtype=bool,
        )
        if is_mirror.any():
            out.loc[is_mirror, reconciled_col] = False
    return out
