"""Compare source identities without changing the object names used for downloads."""

from __future__ import annotations

from dataclasses import dataclass
import posixpath
import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlsplit

from r2_silver_intake.intake.json_pii_scan import normalize_r2_key_path
from r2_silver_intake.intake.pii_policy import is_path_hard_blocked

_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_EMBEDDED_BUCKET_URI_RE = re.compile(r"(?:^|[^a-zA-Z0-9+.-])((?:r2|s3)://)", re.IGNORECASE)
_EMBEDDED_FILE_URI_RE = re.compile(r"(?:^|[^a-zA-Z0-9+.-])file://", re.IGNORECASE)
_LEADING_PREFIX_RE = re.compile(r"^(?:[\s/]+|\.(?:/+|$))+")
_ARCHIVE_MEMBER_DELIM_RE = re.compile(r"::|!/")
_BUCKET_SCHEMES: tuple[str, ...] = ("r2://", "s3://")
_MAX_DECODE_ROUNDS = 16
_MAX_NESTED_URL_DEPTH = 4

# Verified Ring-1 individual voter/absentee/roster/pollbook raw prefixes (fail-closed enclave).
RING1_PERMANENT_RAW_PREFIXES: tuple[str, ...] = (
    "raw/fetched-tier-bc/d6_voter_panel/",
    "raw/fetched-tier-bc/pa_voter_file/",
    "raw/fetched-tier-bc/p2/5f_voter_roll_aggs/",
    "raw/fetched-tier-bc/browser_harvest/ga_absentee/",
    "raw/fetched-tier-bc/browser_harvest/oh_absentee/",
    "raw/fetched-tier-bc/tier1_pa/mail_ballots/",
    "raw/fetched-tier-bc/tier10_hcr_crm_ae/hcr_tx_dallas_pii/",
    "raw/fetched-tier-bc/tier2_me/me_2024_2025_ab_voter_files.tar.gz",
    "raw/fetched-tier-bc/tier2_me/me_2026_primary_special_ab_voter_files.tar.gz",
    "raw/fetched-tier-bc/tier4_serp_tx/tx_bandera_2026_voter_rosters_pii.tar.gz",
    "raw/fetched-tier-bc/tier4_serp_tx/tx_lubbock_2026_08_ev_rosters_pii.tar.gz",
    "raw/fetched-tier-bc/tier4_serp_tx/tx_tarrant_2026_voter_rosters_pii.tar.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__geauga__voterfile.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
    "pre2024__mercer__2022__Mercer_County_NJ_TENEX_ePollBook_",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/fl/"
    "2022_Primary_Election_-_City_of_Port_St._Lucie_Voter_List.xlsx",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/fl/"
    "osceola__Osceola_FL_Removed_Voters.xlsx",
)

_RING1_PREFIX_CANDIDATES: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (
        pref,
        tuple(
            dict.fromkeys(
                (
                    pref.lower(),
                    pref.lower().removeprefix("raw/"),
                    pref.lower().removeprefix("raw/fetched-tier-bc/"),
                )
            )
        ),
    )
    for pref in RING1_PERMANENT_RAW_PREFIXES
)


class InvalidSourceKey(ValueError):
    """A source path cannot be interpreted safely."""


@dataclass(frozen=True)
class ParsedSourceUrl:
    """Decoded, canonicalized representation of a non-bucket URL for security screening."""

    scheme: str
    decoded_url: str
    hostname: str
    canonical_path: str
    host_and_path: str
    query_items: tuple[tuple[str, str], ...]
    fragment: str
    catalog_candidates: tuple[str, ...]
    silver_v1_keys: frozenset[str]
    nested_texts: tuple[str, ...] = ()
    has_invalid_nested_url: bool = False
    non_path_candidates: tuple[str, ...] = ()
    bucket_uri_candidates: frozenset[str] = frozenset()


def fold_security_text(text: str) -> str:
    """Normalize compatibility/fullwidth glyphs and casefold, stripping combining marks."""
    nfkc = unicodedata.normalize("NFKC", text).casefold()
    nfkd = unicodedata.normalize("NFKD", nfkc)
    return "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")


def text_contains_silver_private(text: str) -> bool:
    """Detect ``silver_private`` across raw, NFKC, Turkish-I, and nested %-encoded text.

    Fails closed (returns ``True``) if repeated percent-decoding still mutates ``text`` after
    ``_MAX_DECODE_ROUNDS`` rounds, while allowing literal ``%`` in ordinary prose.
    """
    cur = text
    for _ in range(_MAX_DECODE_ROUNDS):
        nfkc = unicodedata.normalize("NFKC", cur)
        if "silver_private" in fold_security_text(nfkc):
            return True
        if "%" not in nfkc:
            return False
        decoded = unquote(nfkc, errors="replace")
        if decoded == nfkc:
            return False
        cur = decoded
    return True


def matches_ring1_prefix(path: str) -> str | None:
    """Match any Ring-1 prefix at path segment boundaries (with or without ``raw/`` or ``/``)."""
    norm = normalize_r2_key_path(fold_security_text(path))
    if not norm:
        return None
    padded = f"/{norm}/"
    padded_noslash = f"/{norm}"
    norm_slash = f"{norm}/"
    for pref, needles in _RING1_PREFIX_CANDIDATES:
        for needle in needles:
            # Multi-segment paths (e.g. raw/fetched-tier-bc/..., fetched-tier-bc/...,
            # tier1_pa/mail_ballots/..., browser_harvest/ga_absentee/...) match at any
            # segment boundary. Single-segment directory names (e.g. d6_voter_panel/) match
            # only at the start so public companions-cache/.../d6_voter_panel/*_k11 stays valid.
            if "/" in needle.rstrip("/"):
                token = f"/{needle}"
                if token in padded or token in padded_noslash:
                    return pref
            elif norm_slash.startswith(needle) or norm.startswith(needle):
                return pref
    return None


def extract_silver_v1_keys(text: str) -> set[str]:
    """Extract canonical ``silver/v1/...`` subpaths at any segment boundary for lineage tracking."""
    norm = normalize_r2_key_path(fold_security_text(text))
    if not norm:
        return set()
    if norm.startswith("silver/v1/"):
        return {norm}
    marker = "/silver/v1/"
    idx = f"/{norm}".find(marker)
    if idx >= 0:
        return {norm[idx:]}
    return set()


def extract_raw_subpaths(path: str) -> tuple[str, ...]:
    """Extract every ``raw/...`` subpath across archive segments and nested ``/raw/`` offsets."""
    found: list[str] = []
    for segment in path.split("::"):
        folded = fold_security_text(segment)
        parts = segment.split("/")
        folded_parts = folded.split("/")
        for pos, seg in enumerate(folded_parts):
            if seg == "raw" and pos > 0 and pos + 1 < len(parts):
                found.append("/".join(parts[pos:]))
    return tuple(dict.fromkeys(found))


def extract_raw_subpath(path: str) -> str | None:
    """Extract the first ``raw/...`` subpath from a bucket- or mount-prefixed path."""
    subs = extract_raw_subpaths(path)
    return subs[0] if subs else None


def decode_source(value: str) -> str:
    """Unwrap repeated URL quoting + NFKC, rejecting malformed or overly nested inputs."""
    cur = value
    for _ in range(_MAX_DECODE_ROUNDS):
        cur = unicodedata.normalize("NFKC", cur)
        if "\x00" in cur or _BAD_ESCAPE.search(cur):
            raise InvalidSourceKey("Malformed source path")
        if "%" not in cur:
            return cur
        try:
            nxt = unquote(cur, errors="strict")
        except UnicodeDecodeError as exc:
            raise InvalidSourceKey("Invalid source encoding") from exc
        if nxt == cur:
            return cur
        cur = nxt
    raise InvalidSourceKey("Excessive source encoding depth")


def classify_uri_scheme(value: str) -> tuple[str | None, str]:
    """Decode + NFKC ``value`` and return ``(scheme_lower_or_None, slash_normalized_text)``."""
    decoded = decode_source(value).replace("\\", "/").strip()
    m = _URL_SCHEME_RE.match(decoded)
    if not m:
        return None, decoded
    return m.group(0)[:-3].lower(), decoded


def is_non_bucket_url(value: str) -> bool:
    """Return True if ``value`` (raw, NFKC, or %-encoded) uses a non-bucket ``scheme://``."""
    try:
        scheme, _ = classify_uri_scheme(value)
    except InvalidSourceKey:
        return False
    return scheme is not None and f"{scheme}://" not in _BUCKET_SCHEMES


def _has_disallowed_traversal(raw: str, norm: str) -> bool:
    """Reject '..' traversals that drop silver_private, Ring-1, or hard-blocked components."""
    raw_folded = fold_security_text(raw)
    norm_folded = fold_security_text(norm)

    if "silver_private" in raw_folded and "silver_private" not in norm_folded:
        return True

    raw_parts = raw.split("/")
    if ".." in raw_parts:
        stack: list[str] = []
        norm_ring1 = bool(matches_ring1_prefix(norm_folded))
        norm_hard_blocked = bool(is_path_hard_blocked(norm_folded))
        for part in raw_parts:
            if not part or part == ".":
                continue
            if part == "..":
                if stack:
                    traversed = "/".join(stack)
                    traversed_folded = fold_security_text(traversed)
                    if "silver_private" in traversed_folded:
                        return True
                    if matches_ring1_prefix(traversed_folded) and not norm_ring1:
                        return True
                    if is_path_hard_blocked(traversed_folded) and not norm_hard_blocked:
                        return True
                    stack.pop()
            else:
                stack.append(part)
    return False


def _strip_bucket_prefix(segment: str) -> str:
    """Strip ``r2://<bucket>/`` or ``s3://<bucket>/`` without dropping security prefixes."""
    bucket, _, rest = segment[5:].partition("/")
    if not bucket.strip():
        raise InvalidSourceKey("Missing object storage bucket")
    if text_contains_silver_private(bucket):
        raise InvalidSourceKey("Cannot reference private Silver via bucket prefix")
    combined = f"{bucket}/{rest}" if rest else bucket
    combined_folded = fold_security_text(combined)
    rest_folded = fold_security_text(rest)
    # Preserve combined bucket/path if stripping the bucket would drop a Ring-1, hard-blocked,
    # or silver/v1/ prefix (e.g., s3://pa_voter_file/report.csv or s3://silver/v1/a.parquet).
    if matches_ring1_prefix(combined_folded) and not matches_ring1_prefix(rest_folded):
        return combined
    if is_path_hard_blocked(combined_folded) and not is_path_hard_blocked(rest_folded):
        return combined
    rest_norm = posixpath.normpath(normalize_r2_key_path(rest_folded)) if rest_folded else ""
    if fold_security_text(bucket.strip()) == "silver" and (
        rest_norm == "v1" or rest_norm.startswith("v1/")
    ):
        return combined
    return rest


def extract_embedded_bucket_uris(value: str) -> tuple[str, ...]:
    """Extract every ``r2://...`` or ``s3://...`` suffix at a segment start or scheme boundary."""
    found: list[str] = []
    for segment in _ARCHIVE_MEMBER_DELIM_RE.split(decode_source(value).replace("\\", "/")):
        cleaned = segment.strip()
        for match in _EMBEDDED_BUCKET_URI_RE.finditer(cleaned):
            found.append(cleaned[match.start(1) :])
    return tuple(dict.fromkeys(found))


def _has_embedded_file_uri(value: str) -> bool:
    """Return True if ``value`` contains a ``file://`` URI at a segment start or scheme boundary."""
    for segment in _ARCHIVE_MEMBER_DELIM_RE.split(decode_source(value).replace("\\", "/")):
        cleaned = segment.strip()
        if _EMBEDDED_FILE_URI_RE.search(cleaned):
            return True
    return False


def has_bucket_uri_scheme(value: str) -> bool:
    """Return True if ``value`` (or any archive segment) uses an ``r2://`` or ``s3://`` URI."""
    return bool(extract_embedded_bucket_uris(value))


def canonical_source_key(value: str) -> str:
    """Resolve each archive member separately so '..' cannot escape an archive or bucket."""
    parts = []
    for segment in _ARCHIVE_MEMBER_DELIM_RE.split(decode_source(value).replace("\\", "/")):
        segment = segment.strip()
        if _has_embedded_file_uri(segment):
            raise InvalidSourceKey("Embedded file:// URI cannot be canonicalized as an object key")
        stripped = _LEADING_PREFIX_RE.sub("", segment)
        if _URL_SCHEME_RE.match(stripped):
            if stripped.lower().startswith(_BUCKET_SCHEMES):
                segment = _strip_bucket_prefix(stripped)
            else:
                raise InvalidSourceKey("Non-bucket URL cannot be canonicalized as an object key")
        raw = normalize_r2_key_path(segment)
        path = posixpath.normpath(raw)
        if _has_disallowed_traversal(raw, path):
            raise InvalidSourceKey("Cannot leave private Silver, Ring-1, or hard-blocked prefix")
        if path in {".", ".."} or path.startswith("../"):
            raise InvalidSourceKey("Empty source or path outside source root")
        parts.append(path)
    return "::".join(parts)


def _parse_param_pairs(text: str, *, decode: bool) -> list[tuple[str, str]]:
    """Parse both ``&``- and ``;``-delimited query/fragment key-value parameters."""
    if not text:
        return []
    variants = (text, text.replace(";", "&")) if ";" in text else (text,)
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for variant in variants:
        for raw_k, raw_v in parse_qsl(variant, keep_blank_values=True):
            pair = (decode_source(raw_k), decode_source(raw_v)) if decode else (raw_k, raw_v)
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
    return pairs


def inspect_non_bucket_url(value: str, *, _depth: int = 0) -> ParsedSourceUrl | None:
    """Parse and canonicalize a non-bucket URL (including %-encoded schemes) for screening."""
    if _depth > _MAX_NESTED_URL_DEPTH:
        raise InvalidSourceKey("Excessive nested URL depth")
    scheme, decoded = classify_uri_scheme(value)
    if scheme is None or f"{scheme}://" in _BUCKET_SCHEMES:
        return None

    parsed = urlsplit(decoded)
    hostname = (parsed.hostname or "").strip()
    canonical_path = canonical_source_key(parsed.path) if parsed.path.strip("/") else ""
    host_and_path = (
        f"{hostname}/{canonical_path}"
        if (hostname and canonical_path)
        else (hostname or canonical_path)
    )

    # Parse query strings both before and after full decoding so %26/%3D/%3B and %3F are captured.
    raw_norm = unicodedata.normalize("NFKC", value).replace("\\", "/").strip()
    raw_parsed = urlsplit(raw_norm)
    query_pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for pair in (
        *_parse_param_pairs(raw_parsed.query, decode=True),
        *_parse_param_pairs(parsed.query, decode=False),
    ):
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            query_pairs.append(pair)

    catalog_candidates: list[str] = []
    bucket_uri_candidates: set[str] = set()
    non_path_candidates: list[str] = []
    has_invalid_nested_url = bool(parsed.path.strip("/")) and _has_embedded_file_uri(parsed.path)
    path_embedded_buckets = (
        extract_embedded_bucket_uris(parsed.path) if parsed.path.strip("/") else ()
    )
    path_is_bucket_uri = bool(path_embedded_buckets)
    if canonical_path:
        catalog_candidates.append(canonical_path)
        if path_is_bucket_uri:
            bucket_uri_candidates.add(canonical_path)
        for raw_sub in extract_raw_subpaths(canonical_path):
            catalog_candidates.append(raw_sub)
            if path_is_bucket_uri:
                bucket_uri_candidates.add(raw_sub)
        for embedded_uri in path_embedded_buckets:
            emb_cand = canonical_source_key(embedded_uri)
            catalog_candidates.append(emb_cand)
            non_path_candidates.append(emb_cand)
            bucket_uri_candidates.add(emb_cand)
            for raw_sub in extract_raw_subpaths(emb_cand):
                catalog_candidates.append(raw_sub)
                non_path_candidates.append(raw_sub)
                bucket_uri_candidates.add(raw_sub)
    if scheme not in {"http", "https"} and host_and_path and host_and_path != canonical_path:
        try:
            catalog_candidates.append(canonical_source_key(host_and_path))
        except InvalidSourceKey:
            pass

    silver_v1_keys: set[str] = set()
    if canonical_path:
        silver_v1_keys.update(extract_silver_v1_keys(canonical_path))
    if host_and_path:
        silver_v1_keys.update(extract_silver_v1_keys(host_and_path))
    for emb_cand in non_path_candidates:
        silver_v1_keys.update(extract_silver_v1_keys(emb_cand))

    nested_texts: list[str] = []
    fragment_tokens: list[str] = []
    if parsed.fragment:
        fragment_tokens.append(parsed.fragment)
    for frag_text, needs_decode in ((raw_parsed.fragment, True), (parsed.fragment, False)):
        if not frag_text or not any(sep in frag_text for sep in ("=", ";", "&")):
            continue
        for fk, fv in _parse_param_pairs(frag_text, decode=needs_decode):
            fragment_tokens.extend((fk, fv))

    inspect_tokens = (*(item for pair in query_pairs for item in pair), *fragment_tokens)
    for token in inspect_tokens:
        tok_clean = token.strip()
        if not tok_clean:
            continue
        if is_non_bucket_url(tok_clean):
            nested = inspect_non_bucket_url(tok_clean, _depth=_depth + 1)
            if nested is not None:
                if nested.scheme == "file" or not nested.hostname or nested.has_invalid_nested_url:
                    has_invalid_nested_url = True
                catalog_candidates.extend(nested.catalog_candidates)
                non_path_candidates.extend(nested.catalog_candidates)
                bucket_uri_candidates.update(nested.bucket_uri_candidates)
                silver_v1_keys.update(nested.silver_v1_keys)
                nested_texts.extend(
                    t
                    for t in (
                        nested.decoded_url,
                        nested.host_and_path,
                        nested.canonical_path,
                        nested.fragment,
                        *nested.nested_texts,
                        *(item for pair in nested.query_items for item in pair),
                    )
                    if t
                )
        else:
            if _has_embedded_file_uri(tok_clean):
                has_invalid_nested_url = True
            has_struct = (
                "/" in tok_clean.replace("\\", "/") or "::" in tok_clean or "!/" in tok_clean
            )
            if not has_struct and tok_clean in {".", ".."}:
                continue
            tok_embedded_buckets = extract_embedded_bucket_uris(tok_clean)
            is_bucket_uri = bool(tok_embedded_buckets)
            cand = canonical_source_key(tok_clean)
            catalog_candidates.append(cand)
            non_path_candidates.append(cand)
            if is_bucket_uri:
                bucket_uri_candidates.add(cand)
            silver_v1_keys.update(extract_silver_v1_keys(cand))
            for raw_sub in extract_raw_subpaths(cand):
                catalog_candidates.append(raw_sub)
                non_path_candidates.append(raw_sub)
                if is_bucket_uri:
                    bucket_uri_candidates.add(raw_sub)
            for embedded_uri in tok_embedded_buckets:
                emb_cand = canonical_source_key(embedded_uri)
                catalog_candidates.append(emb_cand)
                non_path_candidates.append(emb_cand)
                bucket_uri_candidates.add(emb_cand)
                silver_v1_keys.update(extract_silver_v1_keys(emb_cand))
                for raw_sub in extract_raw_subpaths(emb_cand):
                    catalog_candidates.append(raw_sub)
                    non_path_candidates.append(raw_sub)
                    bucket_uri_candidates.add(raw_sub)

    return ParsedSourceUrl(
        scheme=scheme,
        decoded_url=decoded,
        hostname=hostname,
        canonical_path=canonical_path,
        host_and_path=host_and_path,
        query_items=tuple(query_pairs),
        fragment=parsed.fragment,
        catalog_candidates=tuple(dict.fromkeys(catalog_candidates)),
        silver_v1_keys=frozenset(silver_v1_keys),
        nested_texts=tuple(dict.fromkeys(nested_texts)),
        has_invalid_nested_url=has_invalid_nested_url,
        non_path_candidates=tuple(dict.fromkeys(non_path_candidates)),
        bucket_uri_candidates=frozenset(bucket_uri_candidates),
    )


def is_silver_namespace_key(value: str) -> bool:
    """Return True if ``value`` targets ``silver/v1/`` or ``silver_private/`` (raw or aliased)."""
    if text_contains_silver_private(value) or extract_silver_v1_keys(value):
        return True
    if is_non_bucket_url(value):
        try:
            url_info = inspect_non_bucket_url(value)
        except InvalidSourceKey:
            return True
        return bool(url_info and url_info.silver_v1_keys)
    try:
        sid = source_id(value)
    except InvalidSourceKey:
        return False
    return sid.startswith(("silver/v1/", "silver_private/")) or bool(extract_silver_v1_keys(sid))


def source_id(value: str) -> str:
    """Case-insensitive comparison key for catalog and lineage checks only."""
    return fold_security_text(canonical_source_key(value))
