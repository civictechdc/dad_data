"""Pure-stdlib R2 path normalization and depth-bounded recursive JSON PII scanner.

Kept free of third-party top-level imports so stdlib-only modules (``oracle.py``,
``overrides.py``) can share :func:`normalize_r2_key_path` without pulling in Arrow/pandas
or creating circular imports.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
import json
import re
from typing import Any

_PII_REFUSAL_TOKENS: tuple[str, ...] = ("pii", "refusing", "unsafe")
_MULTI_SLASH_RE = re.compile(r"/+")
_JSON_KEY_PEEK_RE = re.compile(r'"([A-Za-z_][A-Za-z0-9_ -]{1,60})"\s*:')
_EXTRA_ADDRESS_KEY_RE = re.compile(
    r"(^|_)(?:street|mail(?:ing)?|voter|home|res(?:idential)?)_?addr(?:ess)?($|_)",
    re.IGNORECASE,
)


def normalize_r2_key_path(key: str) -> str:
    """Normalize backslashes, collapse repeated slashes, and strip leading slashes/whitespace."""
    return _MULTI_SLASH_RE.sub("/", (key or "").replace("\\", "/").strip()).lstrip("/")


def is_pii_refusal_error(exc: BaseException) -> bool:
    """Return True when an exception signals a PII, refusal, or safety gate violation."""
    msg = str(exc).lower()
    return any(tok in msg for tok in _PII_REFUSAL_TOKENS)


def collect_json_keys_recursive(
    obj: Any,
    *,
    max_depth: int = 16,
    max_keys: int | None = 512,
    max_list_items: int | None = 32,
    max_nodes: int | None = 16_384,
) -> list[str]:
    """Collect unique JSON object keys breadth-first with depth and optional budget caps.

    Passing ``None`` for ``max_keys``, ``max_list_items``, or ``max_nodes`` disables that
    cap while keeping ``max_depth`` active.
    """
    seen: dict[str, None] = {}
    queue: deque[tuple[Any, int]] = deque([(obj, 0)])
    nodes = 0

    while (
        queue
        and (max_nodes is None or nodes < max_nodes)
        and (max_keys is None or len(seen) < max_keys)
    ):
        cur, depth = queue.popleft()
        nodes += 1
        if isinstance(cur, dict):
            for k, v in cur.items():
                ks = str(k)
                if ks and ks not in seen:
                    seen[ks] = None
                    if max_keys is not None and len(seen) >= max_keys:
                        break
                if depth < max_depth and isinstance(v, (dict, list)):
                    queue.append((v, depth + 1))
        elif isinstance(cur, list) and depth < max_depth:
            if max_list_items is None or len(cur) <= max_list_items:
                sample = cur
            else:
                sample = [*cur[:max_list_items], cur[-1]]
            for item in sample:
                if isinstance(item, (dict, list)):
                    queue.append((item, depth + 1))

    return list(seen.keys())


def detect_json_pii_key_hits(keys: Sequence[str]) -> list[str]:
    """Return deduplicated voter PII key hits across registry, hard PII, and address rules.

    Lazily imports ``registry.detect_pii_columns`` and ``pii_policy._HARD_REAL_PII_COL_RE``
    so this module stays stdlib-only on import while catching identifiers such as
    ``VoterAddress``, ``StreetAddress``, and ``MailingAddress``.
    """
    from r2_silver_intake.intake.pii_policy import (
        _HARD_REAL_PII_COL_RE,
        normalize_policy_col_name,
    )
    from r2_silver_intake.intake.registry import detect_pii_columns

    hits: dict[str, None] = {
        str(k): None for k in detect_pii_columns(keys, entity_grain="voter_aggregate")
    }
    for raw in keys:
        ks = str(raw)
        if ks in hits:
            continue
        norm = normalize_policy_col_name(ks)
        if _HARD_REAL_PII_COL_RE.search(norm) or _EXTRA_ADDRESS_KEY_RE.search(norm):
            hits[ks] = None
    return list(hits.keys())


def scan_json_pii_keys_recursive(obj: Any, *, max_depth: int = 16) -> list[str]:
    """Exhaustively scan all dict keys up to ``max_depth``, checking each unique key once."""
    keys = collect_json_keys_recursive(
        obj,
        max_depth=max_depth,
        max_keys=None,
        max_list_items=None,
        max_nodes=None,
    )
    return detect_json_pii_key_hits(keys)


def detect_recursive_json_pii_keys(
    obj: Any,
    *,
    max_depth: int = 16,
    max_keys: int | None = None,
) -> list[str]:
    """Recursively scan parsed JSON and return voter PII column hits."""
    keys = collect_json_keys_recursive(
        obj,
        max_depth=max_depth,
        max_keys=max_keys,
        max_list_items=None,
        max_nodes=None,
    )
    return detect_json_pii_key_hits(keys)


def assert_dominion_json_pii_clean(
    obj: Any,
    *,
    context: str = "dominion_json_cvr",
) -> None:
    """Fail closed if a parsed Dominion JSON CVR payload contains nested voter PII keys."""
    hits = scan_json_pii_keys_recursive(obj)
    if hits:
        raise ValueError(f"Refusing {context} with voter PII keys: {', '.join(hits[:10])}")


def infer_json_vendor(keys_low: str) -> str:
    """Infer election JSON vendor hint from lowercased space-joined JSON keys."""
    if all(t in keys_low for t in ("countyname", "contestname", "choicetotalvotes")):
        return "az_cdn_json"
    if any(t in keys_low for t in ("ballotinternaluuid", "expected_ballots")):
        return "macomb_ballot_verifier_jsonl"
    # Check Dominion JSON CVRs before EnhancedVoting because Dominion cards also carry "Contests".
    if any(
        t in keys_low for t in ("sessions", "tabulatorid", "castvoterecords", "precinctportionid")
    ):
        return "dominion_json_cvr"
    if any(
        t in keys_low
        for t in ("ballotitems", "groupresults", "precinctsreporting", "electoralgroups")
    ):
        return "enhancedvoting_json"
    if "featurecollection" in keys_low or ("geometry" in keys_low and "properties" in keys_low):
        return "geojson"
    return ""


def sniff_json_keys_and_vendor(text: str) -> tuple[list[str], str]:
    """Extract JSON keys (including all nested PII keys) + vendor hint."""
    stripped = text.lstrip("\ufeff \t\r\n")
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        raw_keys = list(dict.fromkeys(_JSON_KEY_PEEK_RE.findall(stripped[:65536])))
        vendor = infer_json_vendor(" ".join(k.lower() for k in raw_keys))
        return (sorted(set(raw_keys[:40]) | set(detect_json_pii_key_hits(raw_keys))), vendor)
    nested = collect_json_keys_recursive(obj, max_depth=16)
    pii_hits = scan_json_pii_keys_recursive(obj, max_depth=16)
    if isinstance(obj, dict):
        base = [str(k) for k in list(obj.keys())[:64]]
        if obj.get("type") == "FeatureCollection" and "features" in obj:
            feats = obj.get("features") or []
            p0 = feats[0].get("properties") if feats and isinstance(feats[0], dict) else None
            props = [str(k) for k in list(p0.keys())[:48]] if isinstance(p0, dict) else []
            return (list(dict.fromkeys([*(props or base), *nested, *pii_hits])), "geojson")
        return (
            list(dict.fromkeys([*base, *nested, *pii_hits])),
            infer_json_vendor(" ".join(k.lower() for k in base)),
        )
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        base = [str(k) for k in list(obj[0].keys())[:64]]
        return (
            list(dict.fromkeys([*base, *nested, *pii_hits])),
            infer_json_vendor(" ".join(k.lower() for k in base)),
        )
    return (list(dict.fromkeys([*nested, *pii_hits])), "")
