"""Shared R2 client, leak-guard, hashing, and classification helpers for EAVS provenance."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

import httpx

from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE

DEFAULT_ACCOUNT_ID = "174055408ff1560e60601c4d12c561c4"
DEFAULT_RAW_BUCKET = "dad-spicygov-raw"
DEFAULT_PUBLIC_BASE_URL = "https://dad.spicygov.ai"
DEFAULT_CATALOG_DATASET = "eavs-clc"
DEFAULT_USER_AGENT = "spicygov-raw-archiver/1.0 (+https://spicygov.ai)"
MAX_SINGLE_PUT_BYTES = 280 * 1024 * 1024

CONTROL_PLANE_KEYS = frozenset(
    {
        "README.md",
        "manifests/parquet_to_raw_lineage.v1.json",
        "manifests/raw_archive_manifest.v1.json",
        "manifests/raw_fetch_report.json",
        "manifests/raw_invalid_data_audit.v1.json",
        "manifests/schema_catalog.parquet",
        "manifests/silver_catalog.v1.json",
        "manifests/silver_private_catalog.v1.json",
        "manifests/votedatabase_mirror_audit.json",
    }
)

SILVER_PREFIX = "silver/"
SILVER_PRIVATE_PREFIX = "silver_private/"
SILVER_PREFIXES = (SILVER_PREFIX, SILVER_PRIVATE_PREFIX)

PRIVATE_LICENSE_MARKERS = (
    "5g_browser",
    "media_nyt_",
    "precinct_rdh",
    "rdh",
    "voter_roll",
    "5f_voter_roll",
    "st_ca_swdb",
    "st_fl_precinct",
    "st_nc_",
    "loc_nv_",
    "loc_az_",
    "5e_precinct_gis",
    "5a_precinct_ca_fl",
    "w3_cvr",
    "cvr",
)

ACADEMIC_LICENSE_MARKERS = (
    "medsl",
    "verified_voting",
    "acad_",
    "nonprof_",
    "dataverse",
    "ctcl",
    "jansa",
    "chen",
    "hall_",
    "evic",
    "alarm",
    "mit_",
    "uf_vep",
    "map_",
    "covi",
    "sdi",
    "sentencing",
    "openelections",
    "w0_promoted_surveys",
    "5b_policy_surveys",
    "w7a_law_in_force",
    "w7d_wait_tenex",
)

STATE_PUBLIC_PREFIXES = (
    "raw/fetched-tier-bc/la_sos_results/",
    "raw/fetched-tier-bc/tier1_",
    "raw/fetched-tier-bc/tier2_pr_deep/",
    "raw/fetched-tier-bc/tier2_tn/",
    "raw/fetched-tier-bc/tier2_ky/",
    "raw/fetched-tier-bc/tier4_serp_ca/",
    "raw/fetched-tier-bc/tier4_serp_co/",
    "raw/fetched-tier-bc/tier4_serp_de/",
    "raw/fetched-tier-bc/tier4_serp_hi/",
    "raw/fetched-tier-bc/tier4_serp_ny/",
    "raw/fetched-tier-bc/tier4_serp_ok/",
    "raw/fetched-tier-bc/tier4_serp_sc/",
    "raw/fetched-tier-bc/tier4_serp_ut/",
)

TERRITORY_PUBLIC_PREFIXES = (
    "raw/fetched-tier-bc/tier2_as/",
    "raw/fetched-tier-bc/tier2_gu/",
    "raw/fetched-tier-bc/tier2_mp/",
)

COUNTY_PUBLIC_PREFIXES = (
    "raw/fetched-tier-bc/tier4_serp_fl/",
    "raw/fetched-tier-bc/tier4_serp_mo/",
    "raw/fetched-tier-bc/tier4_serp_ri/",
    "raw/fetched-tier-bc/tier4_serp_tx/",
    "raw/fetched-tier-bc/tier5_county_ca/",
    "raw/fetched-tier-bc/tier5_county_ky/",
    "raw/fetched-tier-bc/tier5_county_ms/",
    "raw/fetched-tier-bc/tier5_county_ny/",
    "raw/fetched-tier-bc/tier5_county_oh/",
    "raw/fetched-tier-bc/tier5_county_tx/",
    "raw/fetched-tier-bc/tier5_county_wi/",
)

# Construct forbidden pattern dynamically so guard definitions never trip literal host-path scans.
_FORBIDDEN_HOME = "/" + "(?:Users|home)" + r"/[^\s\"'<>]+"
_FORBIDDEN_URL_HOME = "/" + "Users" + r"/[^\s\"'<>]+"
_FORBIDDEN_TMP = "/" + "(?:private/)?" + "tmp" + r"(?:/|[\"'\s]|$)"
_FORBIDDEN_DOT = r"\." + "(?:gemini|anti" + "gravity)" + r"(?:\b|/)"
_FORBIDDEN_APP = "(?:anti" + "gravity)"
_FORBIDDEN_TILDE = "~" + "/"
_FORBIDDEN_SECRET = r"(?:R2_ADMIN_TOKEN|API_GOV)\s*="
FORBIDDEN_TEXT_RE = re.compile(
    "|".join(
        [
            _FORBIDDEN_HOME,
            _FORBIDDEN_TMP,
            _FORBIDDEN_DOT,
            _FORBIDDEN_APP,
            _FORBIDDEN_TILDE,
            _FORBIDDEN_SECRET,
        ]
    )
)
FORBIDDEN_URL_TEXT_RE = re.compile(
    "|".join(
        [
            _FORBIDDEN_URL_HOME,
            _FORBIDDEN_TMP,
            _FORBIDDEN_DOT,
            _FORBIDDEN_APP,
            _FORBIDDEN_SECRET,
        ]
    )
)

HEX_MD5_RE = re.compile(r"\A[0-9a-f]{32}\Z")
HEX_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_TIER_PREFIX_RE = re.compile(r"^tier\d+_")


@dataclass(frozen=True)
class R2ObjectInfo:
    """Single object metadata entry returned by R2 ListObjects."""

    key: str
    size: int
    etag: str
    last_modified: str = ""


@dataclass(frozen=True)
class StreamVerificationResult:
    """Verified byte count and cryptographic hashes for a streamed R2 object."""

    key: str
    size: int
    sha256: str
    md5: str
    etag: str
    body: bytes | None = None


def is_control_plane_key(key: str) -> bool:
    """Return True when an R2 key belongs to archive manifests or top-level docs."""
    return key in CONTROL_PLANE_KEYS or key.startswith("manifests/")


def is_silver_key(key: str) -> bool:
    """Return True when an R2 key belongs to derived Silver or private-enclave Parquet outputs."""
    return key.startswith(SILVER_PREFIXES)


def find_forbidden_tokens(value: Any, path: str = "$") -> list[str]:
    """Return JSON paths containing forbidden private host paths or inline secret assignments."""
    hits: list[str] = []
    stack: list[tuple[str, Any]] = [(path, value)]
    while stack:
        cur_path, cur = stack.pop()
        if isinstance(cur, str):
            pattern = (
                FORBIDDEN_URL_TEXT_RE
                if cur.startswith(("http://", "https://"))
                else FORBIDDEN_TEXT_RE
            )
            match = pattern.search(cur)
            if match:
                hits.append(f"{cur_path} matched {match.group(0)!r}")
        elif isinstance(cur, dict):
            for k, v in cur.items():
                key_str = str(k)
                key_match = FORBIDDEN_TEXT_RE.search(key_str)
                if key_match:
                    hits.append(f"{cur_path}.{key_str} key matched {key_match.group(0)!r}")
                stack.append((f"{cur_path}.{key_str}", v))
        elif isinstance(cur, (list, tuple)):
            for idx, item in enumerate(cur):
                stack.append((f"{cur_path}[{idx}]", item))
    return hits


def assert_no_private_leaks(value: Any, label: str = "payload") -> None:
    """Fail closed if any private local filesystem path or secret token is present."""
    hits = find_forbidden_tokens(value)
    if hits:
        sample = "; ".join(hits[:5])
        raise ValueError(f"Private path or secret leak detected in {label}: {sample}")


def load_r2_token(env_var: str = "R2_ADMIN_TOKEN", env_file: Path | None = None) -> str:
    """Load an R2 token from process env or a specified .env file without echoing it."""
    token = os.environ.get(env_var, "").strip()
    if token:
        return token
    candidates: list[Path] = []
    if env_file is not None:
        candidates.append(env_file)
    else:
        for base in [Path.cwd(), *Path.cwd().parents]:
            candidate = base / ".env"
            if candidate.is_file():
                candidates.append(candidate)
    for path in candidates:
        if not path.is_file():
            continue
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == env_var:
                cleaned = v.strip().strip('"').strip("'")
                if cleaned:
                    return cleaned
    raise RuntimeError(f"Missing {env_var} in environment or env_file={env_file}")


def sha256_and_md5_file(path: Path, chunk_bytes: int = 1 << 20) -> tuple[str, str, int]:
    """Compute (sha256_hex, md5_hex, size_bytes) for a local file in a single pass."""
    h_sha = hashlib.sha256()
    h_md5 = hashlib.md5()
    total = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_bytes), b""):
            total += len(chunk)
            h_sha.update(chunk)
            h_md5.update(chunk)
    return h_sha.hexdigest(), h_md5.hexdigest(), total


def _iter_file_chunks(path: Path, chunk_bytes: int = 1 << 20) -> Iterator[bytes]:
    """Yield raw file bytes in bounded chunks without buffering the entire file in RAM."""
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk_bytes)
            if not block:
                break
            yield block


def classify_license(rel_key: str) -> str:
    """Infer archive license_class consistently from an R2 key prefix or marker."""
    low = rel_key.lower()
    if any(rel_key.startswith(pref) for pref in STATE_PUBLIC_PREFIXES):
        return "public_domain_state"
    if any(rel_key.startswith(pref) for pref in TERRITORY_PUBLIC_PREFIXES):
        return "public_domain_territory"
    if any(rel_key.startswith(pref) for pref in COUNTY_PUBLIC_PREFIXES):
        return "public_domain_county"
    if any(marker in low for marker in PRIVATE_LICENSE_MARKERS):
        return PRIVATE_RESTRICTED_LICENSE
    if any(marker in low for marker in ACADEMIC_LICENSE_MARKERS):
        return "open_academic_civic"
    return "public_domain_federal"


def derive_category_and_source_group(
    r2_key: str,
    existing_entry: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Derive (category, source_group) for an archive key matching existing manifest conventions."""
    if r2_key.startswith("raw/core-and-tier-a/external/usda_ers/"):
        return "raw_core_tier_a", "eavs_usda_ers"
    if r2_key.startswith("raw/core-and-tier-a/"):
        return "raw_core_tier_a", "eavs_core_tier_a"
    if r2_key.startswith("companions-cache/eavs_big_harvests/"):
        cat = (
            "companions_cache_receipt"
            if r2_key.endswith(".sha256.json")
            else "companions_cache_parquet"
        )
        rest = r2_key.removeprefix("companions-cache/eavs_big_harvests/")
        wave = rest.split("/", 1)[0] if "/" in rest else "unknown"
        return cat, wave
    if r2_key.startswith("companions-cache/hud-usps-crosswalks-2026q3/"):
        cat = (
            "companions_cache_receipt"
            if r2_key.endswith(".sha256.json")
            else "companions_cache_parquet"
        )
        return cat, "hud_usps_crosswalks_2026q3"
    if r2_key.startswith("raw/tier-bc-harvests/"):
        cat = "raw_tier_bc_receipt" if r2_key.endswith(".sha256.json") else "raw_tier_bc"
        rest = r2_key.removeprefix("raw/tier-bc-harvests/")
        wave = rest.split("/", 1)[0] if "/" in rest else "unknown"
        return cat, wave
    if r2_key.startswith("raw/fetched-tier-bc/"):
        if existing_entry and existing_entry.get("source_group"):
            return "raw_tier_bc_fetched", str(existing_entry["source_group"])
        rest = r2_key.removeprefix("raw/fetched-tier-bc/")
        parts = rest.split("/")
        if parts[0] == "p2" and len(parts) >= 3:
            return "raw_tier_bc_fetched", f"{parts[1]}/{parts[2]}"
        if _TIER_PREFIX_RE.match(parts[0]):
            return "raw_tier_bc_fetched", parts[0]
        if len(parts) >= 3 and parts[0] != "votedatabase_cvr_mirror":
            return "raw_tier_bc_fetched", f"{parts[0]}/{parts[1]}"
        return "raw_tier_bc_fetched", parts[0]
    raise ValueError(f"Unrecognized R2 archive key prefix: {r2_key}")


def fetch_json_url(
    url: str,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout: int = 60,
    retries: int = 4,
) -> Any:
    """Fetch JSON over HTTPS with an explicit User-Agent and exponential retry backoff."""
    last_exc: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (
            urllib.error.HTTPError,
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
        ) as exc:
            last_exc = exc
            if isinstance(exc, urllib.error.HTTPError) and exc.code not in {
                429,
                500,
                502,
                503,
                504,
            }:
                raise
            if attempt + 1 < retries:
                time.sleep(min(2**attempt, 8))
    assert last_exc is not None
    raise last_exc


def verify_etag_and_size(
    *,
    key: str,
    expected_size: int | None,
    actual_size: int,
    expected_etag: str | None,
    actual_md5: str,
) -> None:
    """Assert byte-size and single-part MD5 ETag equality when provided."""
    if expected_size is not None and actual_size != expected_size:
        raise ValueError(f"Size mismatch for {key}: expected {expected_size}, got {actual_size}")
    if expected_etag:
        clean_etag = expected_etag.strip('"').lower()
        if HEX_MD5_RE.fullmatch(clean_etag) and actual_md5.lower() != clean_etag:
            raise ValueError(
                f"ETag/MD5 mismatch for {key}: expected {clean_etag}, got {actual_md5}"
            )


class R2Client:
    """Read/write client for Cloudflare R2 REST v4 API with explicit User-Agent and verification."""

    def __init__(
        self,
        *,
        account_id: str = DEFAULT_ACCOUNT_ID,
        bucket: str = DEFAULT_RAW_BUCKET,
        token: str,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: int = 120,
        max_rps: float = 3.6,
    ) -> None:
        self.account_id = account_id
        self.bucket = bucket
        self._token = token
        self.user_agent = user_agent
        self.timeout = timeout
        self.max_rps = float(max_rps)
        self._pace_lock = threading.Lock()
        self._next_slot = 0.0
        self.base_url = (
            f"https://api.cloudflare.com/client/v4/accounts/{account_id}/r2/buckets/{bucket}"
        )

    def _pace(self) -> None:
        """Polite token-bucket pacing to stay safely under Cloudflare API v4 1,200 req/5min."""
        if self.max_rps <= 0:
            return
        interval = 1.0 / self.max_rps
        with self._pace_lock:
            now = time.monotonic()
            wait = self._next_slot - now
            if wait > 0:
                self._next_slot += interval
            else:
                self._next_slot = now + interval
                wait = 0.0
        if wait > 0:
            time.sleep(wait)

    @staticmethod
    def _retry_delay(exc: Exception, attempt: int) -> float:
        if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
            ra = exc.headers.get("Retry-After") if exc.headers else None
            if ra and ra.isdigit():
                return min(max(float(ra), 2.0), 65.0)
            return min(15.0 * (attempt + 1), 60.0)
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
            ra = exc.response.headers.get("Retry-After")
            if ra and ra.isdigit():
                return min(max(float(ra), 2.0), 65.0)
            return min(15.0 * (attempt + 1), 65.0)
        return float(min(2**attempt, 10))

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "User-Agent": self.user_agent,
        }
        if extra:
            headers.update(extra)
        return headers

    def _request_with_retry(
        self,
        url: str,
        *,
        method: str = "GET",
        data: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
        retries: int = 4,
    ) -> bytes:
        last_exc: Exception | None = None
        for attempt in range(retries):
            self._pace()
            req = urllib.request.Request(
                url,
                data=data,
                method=method,
                headers=self._headers(extra_headers),
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.read()
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
                last_exc = exc
                if isinstance(exc, urllib.error.HTTPError) and not (
                    exc.code == 429 or exc.code >= 500
                ):
                    raise
                if attempt + 1 < retries:
                    time.sleep(self._retry_delay(exc, attempt))
        assert last_exc is not None
        raise last_exc

    def list_objects(self, prefix: str | None = None) -> list[R2ObjectInfo]:
        """Enumerate all live objects in the R2 bucket via paginated ListObjects."""
        objects: list[R2ObjectInfo] = []
        cursor = ""
        while True:
            params: dict[str, Any] = {"per_page": 1000}
            if cursor:
                params["cursor"] = cursor
            if prefix:
                params["prefix"] = prefix
            url = f"{self.base_url}/objects?{urllib.parse.urlencode(params)}"
            payload = json.loads(self._request_with_retry(url).decode("utf-8"))
            if not payload.get("success"):
                raise RuntimeError(f"R2 ListObjects failed for bucket {self.bucket}: {payload}")
            result = payload.get("result") or []
            for item in result:
                objects.append(
                    R2ObjectInfo(
                        key=str(item["key"]),
                        size=int(item["size"]),
                        etag=str(item.get("etag") or "").strip('"').lower(),
                        last_modified=str(item.get("last_modified") or ""),
                    )
                )
            info = payload.get("result_info") or {}
            if not info.get("is_truncated"):
                break
            next_cursor = str(info.get("cursor") or "")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return objects

    def _object_url(self, key: str) -> str:
        quoted = urllib.parse.quote(key, safe="/")
        return f"{self.base_url}/objects/{quoted}"

    def stream_verify_object(
        self,
        key: str,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
        capture_max_bytes: int = 0,
        chunk_bytes: int = 1 << 20,
        retries: int = 4,
    ) -> StreamVerificationResult:
        """Stream an R2 object in chunks, computing SHA-256 + MD5 and verifying size/ETag."""
        url = self._object_url(key)
        last_exc: Exception | None = None
        for attempt in range(retries):
            req = urllib.request.Request(url, method="GET", headers=self._headers())
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    h_sha = hashlib.sha256()
                    h_md5 = hashlib.md5()
                    total = 0
                    chunks: list[bytes] = []
                    capturing = capture_max_bytes > 0
                    while True:
                        block = resp.read(chunk_bytes)
                        if not block:
                            break
                        total += len(block)
                        h_sha.update(block)
                        h_md5.update(block)
                        if capturing:
                            if total <= capture_max_bytes:
                                chunks.append(block)
                            else:
                                capturing = False
                                chunks.clear()
                    actual_sha = h_sha.hexdigest()
                    actual_md5 = h_md5.hexdigest()
                    verify_etag_and_size(
                        key=key,
                        expected_size=expected_size,
                        actual_size=total,
                        expected_etag=expected_etag,
                        actual_md5=actual_md5,
                    )
                    return StreamVerificationResult(
                        key=key,
                        size=total,
                        sha256=actual_sha,
                        md5=actual_md5,
                        etag=(expected_etag or actual_md5).strip('"').lower(),
                        body=b"".join(chunks) if capturing else None,
                    )
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError) as exc:
                last_exc = exc
                if isinstance(exc, urllib.error.HTTPError) and exc.code not in {
                    429,
                    500,
                    502,
                    503,
                    504,
                }:
                    raise
                if attempt + 1 < retries:
                    time.sleep(min(2**attempt, 10))
        assert last_exc is not None
        raise last_exc

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/json") -> None:
        """Upload raw bytes to R2 and verify upload response."""
        url = self._object_url(key)
        resp = self._request_with_retry(
            url,
            method="PUT",
            data=data,
            extra_headers={"Content-Type": content_type},
        )
        try:
            parsed = json.loads(resp.decode("utf-8"))
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, dict) and parsed.get("success") is False:
            raise RuntimeError(f"R2 PUT failed for {key}: {parsed}")

    def put_json(self, key: str, payload: Any) -> bytes:
        """Validate zero leaks, serialize JSON deterministically, upload to R2, and return bytes."""
        assert_no_private_leaks(payload, label=key)
        raw_bytes = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self.put_bytes(key, raw_bytes, content_type="application/json")
        return raw_bytes

    def download_to_file(
        self,
        key: str,
        dest_path: Path,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
        chunk_bytes: int = 1 << 20,
        retries: int = 4,
    ) -> StreamVerificationResult:
        """Stream an R2 object directly to ``dest_path``, verifying size and MD5/ETag."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
        url = self._object_url(key)
        last_exc: Exception | None = None
        for attempt in range(retries):
            self._pace()
            req = urllib.request.Request(url, method="GET", headers=self._headers())
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    h_sha = hashlib.sha256()
                    h_md5 = hashlib.md5()
                    total = 0
                    with tmp_path.open("wb") as out:
                        while True:
                            block = resp.read(chunk_bytes)
                            if not block:
                                break
                            out.write(block)
                            total += len(block)
                            h_sha.update(block)
                            h_md5.update(block)
                actual_sha = h_sha.hexdigest()
                actual_md5 = h_md5.hexdigest()
                verify_etag_and_size(
                    key=key,
                    expected_size=expected_size,
                    actual_size=total,
                    expected_etag=expected_etag,
                    actual_md5=actual_md5,
                )
                tmp_path.replace(dest_path)
                return StreamVerificationResult(
                    key=key,
                    size=total,
                    sha256=actual_sha,
                    md5=actual_md5,
                    etag=(expected_etag or actual_md5).strip('"').lower(),
                    body=None,
                )
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError) as exc:
                tmp_path.unlink(missing_ok=True)
                last_exc = exc
                if isinstance(exc, urllib.error.HTTPError) and not (
                    exc.code == 429 or exc.code >= 500
                ):
                    raise
                if attempt + 1 < retries:
                    time.sleep(self._retry_delay(exc, attempt))
        assert last_exc is not None
        raise last_exc

    def fetch_prefix_stream(
        self,
        key: str,
        max_bytes: int,
        *,
        http_client: httpx.Client | None = None,
        retries: int = 6,
    ) -> bytes:
        """Read at most ``max_bytes`` from a private R2 object without full-payload buffering."""
        url = self._object_url(key)
        base_headers = self._headers()
        pace_fn = getattr(self, "_pace", None)
        delay_fn = getattr(self, "_retry_delay", R2Client._retry_delay)
        last_exc: Exception | None = None

        for attempt in range(retries):
            if callable(pace_fn):
                pace_fn()
            req_headers = dict(base_headers)
            req_headers["Range"] = f"bytes=0-{max(max_bytes - 1, 0)}"
            # R2 REST v4 returns HTTP 200 streaming the full object; Connection: close avoids
            # keep-alive drain stalls when closing early after reading the prefix.
            req_headers["Connection"] = "close"
            try:
                if http_client is not None:
                    stream_ctx = http_client.stream("GET", url, headers=req_headers, timeout=20.0)
                else:
                    stream_ctx = httpx.stream("GET", url, headers=req_headers, timeout=20.0)
                with stream_ctx as resp:
                    if resp.status_code == 416:
                        return b""
                    if resp.status_code == 429 or resp.status_code >= 500:
                        raise httpx.HTTPStatusError(
                            f"Retryable status {resp.status_code}",
                            request=resp.request,
                            response=resp,
                        )
                    resp.raise_for_status()
                    buf = bytearray()
                    for chunk in resp.iter_bytes(chunk_size=16_384):
                        buf.extend(chunk)
                        if len(buf) >= max_bytes:
                            break
                    return bytes(buf[:max_bytes])
            except (httpx.HTTPError, OSError, TimeoutError) as exc:
                last_exc = exc
                if isinstance(exc, httpx.HTTPStatusError) and not (
                    exc.response.status_code == 429 or exc.response.status_code >= 500
                ):
                    raise
                if attempt + 1 < retries:
                    time.sleep(delay_fn(exc, attempt))
        assert last_exc is not None
        raise last_exc

    def put_file(
        self,
        key: str,
        src_path: Path,
        *,
        content_type: str = "application/octet-stream",
    ) -> tuple[str, str, int]:
        """Stream a local file to R2 in 1 MiB chunks and return ``(sha256, md5, size_bytes)``."""
        sha_hex, md5_hex, size_bytes = sha256_and_md5_file(src_path)
        if size_bytes > MAX_SINGLE_PUT_BYTES:
            raise ValueError(
                f"Refusing single PUT for {key}: {size_bytes:,} bytes exceeds "
                f"MAX_SINGLE_PUT_BYTES ({MAX_SINGLE_PUT_BYTES:,})."
            )
        url = self._object_url(key)
        headers = self._headers(
            {
                "Content-Type": content_type,
                "Content-Length": str(size_bytes),
            }
        )
        retries = 4
        last_exc: Exception | None = None
        with httpx.Client(timeout=self.timeout) as http_client:
            for attempt in range(retries):
                self._pace()
                try:
                    resp = http_client.put(
                        url,
                        headers=headers,
                        content=_iter_file_chunks(src_path),
                    )
                    if resp.status_code == 429 or resp.status_code >= 500:
                        raise httpx.HTTPStatusError(
                            f"Retryable status {resp.status_code}",
                            request=resp.request,
                            response=resp,
                        )
                    resp.raise_for_status()
                    body_text = resp.text
                    try:
                        parsed = json.loads(body_text) if body_text else {}
                    except json.JSONDecodeError:
                        parsed = {}
                    if isinstance(parsed, dict) and parsed.get("success") is False:
                        raise RuntimeError(f"R2 PUT failed for {key}: {parsed}")
                    return sha_hex, md5_hex, size_bytes
                except (httpx.HTTPError, OSError, TimeoutError) as exc:
                    last_exc = exc
                    if isinstance(exc, httpx.HTTPStatusError) and not (
                        exc.response.status_code == 429 or exc.response.status_code >= 500
                    ):
                        raise
                    if attempt + 1 < retries:
                        time.sleep(self._retry_delay(exc, attempt))
        assert last_exc is not None
        raise last_exc

    def delete_object(self, key: str) -> None:
        """Delete a single object from R2 via REST API v4."""
        url = self._object_url(key)
        resp = self._request_with_retry(url, method="DELETE")
        if resp:
            try:
                parsed = json.loads(resp.decode("utf-8"))
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, dict) and parsed.get("success") is False:
                raise RuntimeError(f"R2 DELETE failed for {key}: {parsed}")


def extract_receipt_shas(receipt: dict[str, Any]) -> dict[str, str]:
    """Extract {filename_or_key: sha256_hex} from heterogeneous .parquet.sha256.json receipts."""
    found: dict[str, str] = {}
    for field in ("raw_sha256", "raw_pdf_sha256"):
        val = receipt.get(field)
        if isinstance(val, str):
            low = val.strip().lower()
            if HEX_SHA256_RE.fullmatch(low):
                found[str(receipt.get("artifact") or field)] = low
        elif isinstance(val, dict):
            for k, v in val.items():
                if isinstance(v, str):
                    low = v.strip().lower()
                    if HEX_SHA256_RE.fullmatch(low):
                        found[str(k)] = low
        elif isinstance(val, list):
            for idx, item in enumerate(val):
                if isinstance(item, str):
                    low = item.strip().lower()
                    if HEX_SHA256_RE.fullmatch(low):
                        found[f"{field}_{idx}"] = low
                elif isinstance(item, dict):
                    sha = str(item.get("sha256") or item.get("original_sha256") or "").lower()
                    if HEX_SHA256_RE.fullmatch(sha):
                        found[str(item.get("name") or item.get("r2_key") or f"{field}_{idx}")] = sha

    for field in ("raw_inputs", "raw_sources"):
        for entry in receipt.get(field) or []:
            if isinstance(entry, dict):
                for cand in (entry.get("sha256"), entry.get("original_sha256")):
                    if isinstance(cand, str):
                        low = cand.strip().lower()
                        if HEX_SHA256_RE.fullmatch(low):
                            found[str(entry.get("name") or entry.get("r2_key") or low)] = low
    return found


def build_wave4c_catalog(
    phase_reports: Mapping[str, Mapping[str, Any] | None],
    *,
    bucket: str,
    selected_phases: Sequence[str],
    uploaded_to_r2: bool,
    generated_at_utc: str,
) -> dict[str, Any]:
    """Assemble the wave4c catalog document, tolerating explicit null phase reports."""
    all_artifacts = [a for r in phase_reports.values() for a in ((r or {}).get("artifacts") or ())]
    all_excluded_inputs = [
        ex for rep in phase_reports.values() for ex in ((rep or {}).get("excluded_inputs") or ())
    ]
    still_quarantined = (phase_reports.get("phase_b_pii_rescues") or {}).get(
        "still_quarantined_pii"
    ) or []
    return {
        "schema_version": "eavs_silver_wave4c_catalog.v1",
        "bucket": bucket,
        "generated_at_utc": generated_at_utc,
        "phases_run": list(selected_phases),
        "summary": {
            "total_silver_parquets": len(all_artifacts),
            "total_silver_rows": sum(int(a["row_count"]) for a in all_artifacts),
            "total_silver_bytes": sum(int(a["parquet_bytes"]) for a in all_artifacts),
            "total_raw_files_processed": sum(
                int((r or {}).get("processed_files") or 0) for r in phase_reports.values()
            ),
            "excluded_inputs_count": len(all_excluded_inputs),
            "still_quarantined_pii_count": len(still_quarantined),
            "uploaded_to_r2": bool(uploaded_to_r2),
        },
        "phases": phase_reports,
        "excluded_inputs": all_excluded_inputs,
        "still_quarantined_pii": still_quarantined,
    }


def iter_unique_preserve_order(items: Iterable[str]) -> list[str]:
    """Deduplicate strings while preserving first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _clean_catalog_str(val: Any) -> str:
    text = "" if val is None or (isinstance(val, float) and val != val) else str(val).strip()
    return "" if text.lower() in {"nan", "none", "<na>", "nat"} else text


def _trust_rank(trust: str) -> int:
    if trust == "unverified_third_party_mirror":
        return 0
    if trust == "civic_or_academic_reference":
        return 1
    return 2


def resolve_catalog_row_source_trust(
    r2_key: str,
    *,
    row: Mapping[str, Any] | None = None,
    existing_trust: str | None = None,
    source_group: str = "",
    default_trust: str | None = None,
) -> str:
    """Normalize a catalog row's ``source_trust`` via ``infer_source_trust`` (fail-closed)."""
    from r2_silver_intake.intake.gold_bridge_trust import infer_source_trust

    row_map: Mapping[str, Any] = {} if row is None else row
    raw = _clean_catalog_str(
        existing_trust if existing_trust is not None else row_map.get("source_trust")
    )
    groups = tuple(
        dict.fromkeys(
            g
            for g in (
                _clean_catalog_str(source_group),
                _clean_catalog_str(row_map.get("source_group")),
            )
            if g
        )
    ) or ("",)
    eff_existing, key = raw or _clean_catalog_str(default_trust) or None, _clean_catalog_str(r2_key)
    keys = (
        (key, key.replace("::", "/"), *(p for p in key.split("::") if p)) if "::" in key else (key,)
    )
    cands = (
        infer_source_trust(k, existing_trust=eff_existing, source_group=g)
        for k in keys
        for g in groups
    )
    return min(cands, key=_trust_rank)


def normalize_precanonical_cvr_trust(
    df: Any,
    *,
    r2_key: str,
    row: Mapping[str, Any] | None = None,
    source_group: str = "",
    default_trust: str | None = None,
) -> Any:
    """Normalize ``source_trust`` and ``reconciled_vs_official`` on a pre-canonical CVR frame."""
    import pandas as pd

    from r2_silver_intake.intake.gold_bridge_trust import enforce_trust_reconciliation

    out = df.copy()
    if out.empty:
        return out
    outer_trust = resolve_catalog_row_source_trust(
        r2_key,
        row=row,
        source_group=source_group,
        default_trust=default_trust,
    )
    row_keys = (
        out["source_r2_key"].tolist() if "source_r2_key" in out.columns else [r2_key] * len(out)
    )
    row_trusts = (
        out["source_trust"].tolist() if "source_trust" in out.columns else [None] * len(out)
    )
    normalized: list[str] = []
    for rk_val, tr_val in zip(row_keys, row_trusts, strict=True):
        rk_clean = _clean_catalog_str(rk_val) or _clean_catalog_str(r2_key)
        tr_clean = _clean_catalog_str(tr_val) or None
        row_trust = resolve_catalog_row_source_trust(
            rk_clean,
            existing_trust=tr_clean,
            source_group=source_group,
        )
        normalized.append(min((outer_trust, row_trust), key=_trust_rank))
    out["source_trust"] = normalized
    if "reconciled_vs_official" in out.columns:
        out["reconciled_vs_official"] = [
            enforce_trust_reconciliation(t, bool(v) if pd.notna(v) else False)
            for t, v in zip(normalized, out["reconciled_vs_official"].tolist(), strict=True)
        ]
    return out
