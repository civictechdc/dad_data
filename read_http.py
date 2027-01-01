"""Polite HTTP clients, OS-trust TLS verification, robots.txt gating, and response safety checks.

Dependency tier: stdlib + httpx + protego + truststore (zero Arrow/Parquet or R2 mutation logic).
Main entrypoints: `_tls_context`, `site_rules`, `refuse_closed`, `_http_client`, `_r2_http_client`,
`checked_response`, `refuse_html_stub`.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
import re
import ssl
import threading

import httpx
from protego import Protego

try:
    import truststore
except ImportError:  # pragma: no cover - declared dependency
    truststore = None

USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"
HTML_STUB = re.compile(
    rb"(?:<!doctype\s+html\b|<html\b|<head\b|<body\b|<script\b|<title\b|<center\b)",
    re.IGNORECASE,
)
_SITE_RULES_LOCK = threading.Lock()
_SITE_HOST_LOCKS: dict[str, threading.Lock] = {}
_SITE_RULES_CACHE: dict[str, Protego] = {}


def _tls_context(
    verify: ssl.SSLContext | None = None,
    *,
    factory: Callable[[int], ssl.SSLContext] | None = None,
) -> ssl.SSLContext:
    """Return a verifying OS-trust TLS client context; never allows disabled verification."""
    if verify is not None:
        ctx = verify
    elif factory is not None:
        ctx = factory(ssl.PROTOCOL_TLS_CLIENT)
    elif truststore is not None:
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    else:
        ctx = ssl.create_default_context()
    if (
        not isinstance(ctx, ssl.SSLContext)
        or ctx.verify_mode != ssl.CERT_REQUIRED
        or not ctx.check_hostname
    ):
        raise ValueError("TLS context must enforce certificate and hostname verification")
    return ctx


def refuse_html_stub(address: str, content: bytes, content_type: str, fmt: str | None) -> None:
    """Stop when a non-HTML endpoint answers with an HTML error, login, or challenge page."""
    if fmt == "html" or not content:
        return
    prefix = content[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    while prefix.startswith(b"<!--"):
        end = prefix.find(b"-->", 4)
        if end == -1:
            break
        prefix = prefix[end + 3 :].lstrip(b" \t\r\n")
    mime = content_type.split(";", 1)[0].strip().lower()
    if HTML_STUB.match(prefix) or (
        mime in ("text/html", "application/xhtml+xml") and fmt != "xml" and prefix.startswith(b"<")
    ):
        raise ValueError(f"{address}: expected {fmt or 'data'}, got an HTML response stub")


def _expected_length(response: httpx.Response) -> int | None:
    encoding = response.headers.get("content-encoding", "").strip().lower()
    raw_len = response.headers.get("content-length")
    if raw_len is None or encoding not in ("", "identity"):
        return None
    try:
        expected = int(raw_len.strip())
    except ValueError as error:
        raise ValueError(f"{response.url}: invalid Content-Length header {raw_len!r}") from error
    if expected < 0:
        raise ValueError(f"{response.url}: invalid negative Content-Length header {expected}")
    return expected


def checked_response(response: httpx.Response, read: dict) -> httpx.Response:
    """Reject error statuses, unexpected 206 partial bodies, truncated bodies, and HTML stubs."""
    response.raise_for_status()
    if response.status_code == 206:
        raise ValueError(f"{response.url}: unexpected HTTP 206 partial content")
    expected = _expected_length(response)
    if expected is not None and len(response.content) != expected:
        raise httpx.RemoteProtocolError(
            f"{response.url}: expected {expected} bytes from Content-Length, "
            f"got {len(response.content)}"
        )
    refuse_html_stub(
        str(response.url),
        response.content,
        response.headers.get("content-type", ""),
        read.get("format"),
    )
    return response


def _clear_site_rules() -> None:
    with _SITE_RULES_LOCK:
        _SITE_RULES_CACHE.clear()
        _SITE_HOST_LOCKS.clear()


def _is_s3_missing_robots(answer: httpx.Response) -> bool:
    """Static Amazon S3 buckets without public ListBucket return XML 403 AccessDenied for absent keys."""
    if answer.status_code != 403:
        return False
    server = (answer.headers.get("server") or "").strip().lower()
    ctype = (answer.headers.get("content-type") or "").lower()
    return server == "amazons3" and "xml" in ctype and "<Code>AccessDenied</Code>" in answer.text


def site_rules(
    site: str,
    *,
    getter: Callable[..., httpx.Response] | None = None,
    verify: ssl.SSLContext | None = None,
) -> Protego:
    """What a site's robots.txt lets programs read, with per-host locking and fail-closed errors."""
    checked_verify = _tls_context(verify) if verify is not None else None
    if getter is None:
        with _SITE_RULES_LOCK:
            if (cached := _SITE_RULES_CACHE.get(site)) is not None:
                return cached
            host_lock = _SITE_HOST_LOCKS.setdefault(site, threading.Lock())
    else:
        host_lock = nullcontext()
    with host_lock:
        if getter is None:
            with _SITE_RULES_LOCK:
                if (cached := _SITE_RULES_CACHE.get(site)) is not None:
                    return cached
        tls = checked_verify if checked_verify is not None else _tls_context()
        answer = (httpx.get if getter is None else getter)(
            f"{site}/robots.txt",
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=30,
            verify=tls,
        )
        if answer.status_code in (404, 410) or _is_s3_missing_robots(answer):
            rules = Protego.parse("")
        elif answer.status_code in (401, 403):
            raise PermissionError(
                f"{site}/robots.txt returned HTTP {answer.status_code}; refusing to assume allow-all"
            )
        elif answer.status_code == 429 or not answer.is_success:
            answer.raise_for_status()
            raise RuntimeError(f"{site}/robots.txt returned unexpected HTTP {answer.status_code}")
        else:
            rules = Protego.parse(answer.text)
        if getter is None:
            with _SITE_RULES_LOCK:
                _SITE_RULES_CACHE[site] = rules
        return rules


site_rules.cache_clear = _clear_site_rules  # type: ignore[attr-defined]


def refuse_closed(address: str, *, verify: ssl.SSLContext | None = None) -> None:
    """A site's wish that programs stay out counts, even where its files would open."""
    url = httpx.URL(address)
    site = str(url.join("/")).rstrip("/")
    if not site_rules(site, verify=verify).can_fetch(address, USER_AGENT):
        raise PermissionError(
            f"{address}: the site's robots.txt asks programs to stay out. Use another source, or"
            " save the file in a browser and set `by_hand` and `sha256`"
        )


def _check_request_robots(request: httpx.Request, *, verify: ssl.SSLContext | None = None) -> None:
    if request.url.path != "/robots.txt":
        refuse_closed(str(request.url), verify=verify)


def _http_client(*, verify: ssl.SSLContext | None = None) -> httpx.Client:
    tls = _tls_context(verify)

    def _robots_hook(request: httpx.Request) -> None:
        _check_request_robots(request, verify=tls)

    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
        timeout=120,
        verify=tls,
        event_hooks={"request": [_robots_hook]},
    )


def _r2_http_client(token: str, *, verify: ssl.SSLContext | None = None) -> httpx.Client:
    return httpx.Client(
        headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
        follow_redirects=False,
        verify=_tls_context(verify),
        timeout=httpx.Timeout(connect=30.0, read=300.0, write=30.0, pool=30.0),
    )
