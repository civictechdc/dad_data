"""Download a source's raw files and read them into plain text columns.

`ddk run` starts this program and sends it each address in the contracts' `servers`, with the `read`
settings that say how to open the file. A new file type is one new function in READERS. This
program changes no values. Cleaning is SQL, in the contract's columns.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import csv
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import fnmatch
import gzip
import hashlib
from html.parser import HTMLParser
import io
import itertools
import json
import math
import os
from pathlib import Path
import random
import re
import ssl
import sys
import tempfile
import threading
import time
from typing import BinaryIO
import urllib.parse
from xml.etree import ElementTree
import zipfile

import httpx
import pdfplumber
from protego import Protego
import pyarrow as pa
import pyarrow.compute as pac
import pyarrow.csv as pc
import pyarrow.parquet as pq
import python_calamine

from publish_gates import SURVEY_FILE_TABLE, survey_inputs_digest

try:
    import truststore
except ImportError:  # pragma: no cover - declared dependency
    truststore = None

# Some public files list single voters. A name like these stops the build. A count of a place's births
# in a year, such as `births2020`, is not about a person.
PRIVATE = re.compile(
    r"birth(?!s?\d{4}$)|(^|[^a-z])(dob|ssn)([^a-z]|$)|voter_?(id|name)|(first|last)_?name",
    re.IGNORECASE,
)
CONTRACTS = Path(__file__).parent / "sources"
PAGE = 50_000
RETRY_WAITS = (5, 30, 120)  # seconds
RETRY_JITTER_FRACTION = 0.25  # polite jitter up to +25%
RETRY_AFTER_CAP = 120.0  # seconds
USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"
GZIP = b"\x1f\x8b"
INT64_MIN_FLOAT = -9223372036854775808.0  # -2**63 (exact in float64)
INT64_MAX_EXCL_FLOAT = 9223372036854775808.0  # 2**63 (exact in float64; 2**63-1 rounds here)
HTML_STUB = re.compile(
    rb"(?:<!doctype\s+html\b|<html\b|<head\b|<body\b|<script\b|<title\b|<center\b)",
    re.IGNORECASE,
)
XML_FORBIDDEN = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SITE_RULES_LOCK = threading.Lock()
_SITE_HOST_LOCKS: dict[str, threading.Lock] = {}
_SITE_RULES_CACHE: dict[str, Protego] = {}
MIRROR_KEY_RE = re.compile(r"\Araw/dad_data_mirrors/([0-9a-f]{64})/[A-Za-z0-9][A-Za-z0-9._-]*\Z")
DEFAULT_RAW_R2_BUCKET = "dad-spicygov-raw"


def column_name(text: object) -> str:
    """`% Returned of total` becomes `percent_returned_of_total`."""
    words = str(text).replace("%", " percent ").lower()
    return re.sub(r"[^a-z0-9]+", "_", words).strip("_")


def text(value: object) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip() or None


def refuse_private(names: list[str], address: str, checked: Iterable[str] = ()) -> None:
    """Stop at a column whose name says that it is about single voters, unless a person checked it."""
    found = [name for name in names if PRIVATE.search(name) and name not in checked]
    if found:
        raise ValueError(f"{address}: columns about single voters: {', '.join(found)}")


def refuse_private_file(names: Iterable[str], read: dict) -> None:
    """Refuse a whole file, even when only its other columns are kept.

    `not_personal` names columns that a person checked and that `columns` leaves out, such as a flag
    for voter ID laws. It also lets a file of political donations through, since donors' names are
    public by law. `only_values` names those to keep, with every value they may hold.
    """
    checked = [*read.get("not_personal", []), *read.get("only_values", {})]
    refuse_private([column_name(name) for name in names], "the whole file", checked)


def search_words(read: dict) -> list[str]:
    """`search` names a column and a list in `sources/`. A row fits if it has any of its `words`."""
    [path] = read["search"].values()
    with (CONTRACTS / path).open() as file:
        return [line["words"] for line in csv.DictReader(file)]


def socrata_query(address: str, read: dict) -> dict[str, str]:
    """A query that the publisher's server adds up, so no single voter's row is ever sent."""
    if not read.get("group"):
        raise ValueError(f"{address}: a Socrata source must say what to group by")
    named = [f"{sql} AS {name}" for name, sql in read["group"].items()]
    totals = [f"{sql} AS {name}" for name, sql in read.get("totals", {}).items()]
    groups = ", ".join(read["group"].values())
    query = {
        "$select": ", ".join([*named, *totals, "count(*) AS row_count"]),
        "$group": groups,
        "$order": groups,
    }
    conditions = [read["where"]] if "where" in read else []
    if "search" in read:
        [column] = read["search"]
        patterns = [f"%{words.replace(' ', '%')}%" for words in search_words(read)]
        conditions.append(" OR ".join(f"upper({column}) like '{pattern}'" for pattern in patterns))
    if conditions:
        query["$where"] = " AND ".join(f"({condition})" for condition in conditions)
    refuse_private(list(query.values()), address)
    return query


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


def usaspending_rows(client: httpx.Client, address: str, read: dict) -> list[dict]:
    """Every federal award that `filters` picks, with the fields in `columns`."""
    refuse_private([column_name(name) for name in read["columns"]], address)
    rows, page = [], 1
    while True:
        ask = {"filters": read["filters"], "fields": read["columns"], "limit": 100, "page": page}
        found = client.post(address, json={**ask, "sort": read["columns"][0], "order": "asc"})
        answer = checked_response(found, read).json()
        rows += answer["results"]
        if not answer["page_metadata"]["hasNext"]:
            return rows
        page += 1


def arcgis_rows(client: httpx.Client, address: str, read: dict) -> list[dict]:
    """Every row of a map server's table that `where` picks, with the fields in `columns`."""
    refuse_private([column_name(name) for name in read["columns"]], address)
    fields = ",".join(read["columns"])
    ask = {"where": read["where"], "outFields": fields, "orderByFields": read["columns"][0]}
    ask |= {"returnGeometry": "false", "f": "json"}
    rows, more = [], True
    while more:
        found = client.get(f"{address}/query", params={**ask, "resultOffset": str(len(rows))})
        answer = checked_response(found, read).json()
        rows += [feature["attributes"] for feature in answer["features"]]
        more = answer.get("exceededTransferLimit", False)
    return rows


def jsonapi_rows(client: httpx.Client, address: str, read: dict) -> list[dict]:
    """Every record of a JSON:API service. A column that names a related record holds its title.

    The address must ask for those records with `include`.
    """
    refuse_private([column_name(name) for name in read["columns"]], address)
    rows, page = [], address
    while page:
        answer = checked_response(client.get(page), read).json()
        refuse_private_file(_observed_keys([answer]), read)
        titles = {
            (found["type"], found["id"]): found["attributes"].get("title")
            or found["attributes"].get("name")
            for found in answer.get("included") or ()
        }
        for record in answer["data"]:
            row = {name: record["attributes"].get(name) for name in read["columns"]}
            links = record.get("relationships") or {}
            for name in read["columns"]:
                if linked := (links.get(name) or {}).get("data"):
                    row[name] = titles[linked["type"], linked["id"]]
            rows.append(row)
        following = answer["links"].get("next")
        page = following["href"] if isinstance(following, dict) else following
    return rows


def linked_rows(client: httpx.Client, address: str, read: dict) -> bytes:
    """Every page of a JSON answer. `next` names the part that holds the next page's address."""
    rows, page = [], address
    while page:
        answer = checked_response(client.get(page), read).json()
        rows += answer[read["rows"]]
        page = answer[read["next"]]
    return json.dumps({read["rows"]: rows}).encode()


PAGED = {"usaspending": usaspending_rows, "arcgis": arcgis_rows, "jsonapi": jsonapi_rows}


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


def site_rules(
    site: str,
    *,
    getter: Callable[..., httpx.Response] | None = None,
    verify: ssl.SSLContext | None = None,
) -> Protego:
    """What a site's robots.txt lets programs read, with per-host locking and fail-closed errors."""
    if verify is not None:
        _tls_context(verify)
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
        answer = (httpx.get if getter is None else getter)(
            f"{site}/robots.txt",
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=30,
            verify=_tls_context(verify),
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


def refuse_closed(address: str) -> None:
    """A site's wish that programs stay out counts, even where its files would open."""
    url = httpx.URL(address)
    site = str(url.join("/")).rstrip("/")
    if not site_rules(site).can_fetch(address, USER_AGENT):
        raise PermissionError(
            f"{address}: the site's robots.txt asks programs to stay out. Use another source, or"
            " save the file in a browser and set `by_hand` and `sha256`"
        )


def _check_request_robots(request: httpx.Request) -> None:
    if request.url.path != "/robots.txt":
        refuse_closed(str(request.url))


def _http_client(
    *,
    verify: ssl.SSLContext | None = None,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    extra = {"transport": transport} if transport is not None else {}
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
        timeout=120,
        verify=_tls_context(verify),
        event_hooks={"request": [_check_request_robots]},
        **extra,
    )


def download(address: str, read: dict) -> bytes:
    if "://" not in address:
        return Path(address).read_bytes()
    refuse_closed(address)
    with _http_client() as client:
        if read["format"] in PAGED:
            return json.dumps(PAGED[read["format"]](client, address, read)).encode()
        if "form" in read:
            return checked_response(client.post(address, data=read["form"]), read).content
        if "next" in read:
            return linked_rows(client, address, read)
        if read["format"] != "socrata":
            return checked_response(client.get(address), read).content
        rows, query = [], socrata_query(address, read)
        while True:
            page = {**query, "$limit": str(PAGE), "$offset": str(len(rows))}
            found = checked_response(client.get(address, params=page), read).json()
            rows += found
            if len(found) < PAGE:
                return json.dumps(rows).encode()


_DEFAULT_DOWNLOAD = download


@contextmanager
def _atomic_file(dest: Path) -> Iterator[BinaryIO]:
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            yield out
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_write_bytes(dest: Path, data: bytes) -> tuple[int, str]:
    with _atomic_file(dest) as out:
        out.write(data)
    return len(data), hashlib.sha256(data).hexdigest()


def _stream_response_to_file(
    response: httpx.Response,
    dest: Path,
    label: str,
    *,
    fmt: str | None = None,
    check_html: bool = False,
    expected_sha256: str | None = None,
    chunk_size: int | None = None,
) -> tuple[int, str]:
    response.raise_for_status()
    if response.status_code == 206:
        where = " from R2 mirror" if expected_sha256 is not None else ""
        raise ValueError(f"{label}: unexpected HTTP 206 partial content{where}")
    expected, content_type = _expected_length(response), response.headers.get("content-type", "")
    digest, size, prefix, checked = hashlib.sha256(), 0, bytearray(), False
    with _atomic_file(dest) as out:
        for chunk in response.iter_bytes(chunk_size=chunk_size):
            if not chunk:
                continue
            if check_html and not checked:
                prefix.extend(chunk[: 2048 - len(prefix)])
                if len(prefix) >= 2048:
                    refuse_html_stub(label, bytes(prefix), content_type, fmt)
                    checked = True
            digest.update(chunk)
            out.write(chunk)
            size += len(chunk)
        if check_html and not checked and prefix:
            refuse_html_stub(label, bytes(prefix), content_type, fmt)
        if expected is not None and size != expected:
            raise httpx.RemoteProtocolError(
                f"{label}: expected {expected} bytes from Content-Length, got {size}"
            )
        actual = digest.hexdigest()
        if expected_sha256 is not None and actual != expected_sha256:
            raise ValueError(
                f"{label}: R2 mirror SHA-256 mismatch (expected {expected_sha256}, got {actual})"
            )
    return size, actual


def _stream_download_to_file(address: str, read: dict, dest: Path) -> tuple[int, str]:
    """Stream one GET/POST response to disk, computing size and SHA-256 in a single pass."""
    refuse_closed(address)
    method, kwargs = ("POST", {"data": read["form"]}) if "form" in read else ("GET", {})
    with _http_client() as client, client.stream(method, address, **kwargs) as response:
        return _stream_response_to_file(
            response, dest, str(response.url), fmt=read.get("format"), check_html=True
        )


def _hash_file(path: Path) -> tuple[int, str]:
    size = path.stat().st_size
    with path.open("rb") as stream:
        return size, hashlib.file_digest(stream, "sha256").hexdigest()


def _copy_local_to_file(src: Path, dest: Path) -> tuple[int, str]:
    digest, size = hashlib.sha256(), 0
    with src.open("rb") as inp, _atomic_file(dest) as out:
        while chunk := inp.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def unpacked(content: bytes | Path, read: dict) -> BinaryIO:
    """The file, unzipped a piece at a time. Some are too big to hold unzipped."""
    raw = content.open("rb") if isinstance(content, Path) else io.BytesIO(content)
    head = raw.read(len(GZIP))
    raw.seek(0)
    file: BinaryIO = gzip.GzipFile(fileobj=raw) if head == GZIP else raw
    return zipfile.ZipFile(file).open(read["member"]) if "member" in read else file


def _is_ignored_zip_member(name: str) -> bool:
    """True for directory entries, `__MACOSX/` trees, and macOS AppleDouble/Finder metadata."""
    norm = name.replace("\\", "/")
    parts = [part for part in norm.split("/") if part]
    return (
        not parts
        or norm.endswith("/")
        or any(part.upper() == "__MACOSX" for part in parts)
        or parts[-1].startswith("._")
        or parts[-1] == ".DS_Store"
    )


def _matching_zip_members(archive: zipfile.ZipFile, pattern: str) -> list[str]:
    """Return sorted non-metadata archive members matching `pattern`, or fail closed."""
    found = sorted(
        name
        for name in archive.namelist()
        if not _is_ignored_zip_member(name) and fnmatch.fnmatchcase(name, pattern)
    )
    if not found:
        raise ValueError(f"no file inside it is named {pattern}")
    return found


def files_inside(content: bytes | Path, read: dict) -> list[dict]:
    """The settings for each file to read. A `*` in `member` can name many files inside a zip."""
    if "*" not in read.get("member", ""):
        return [read]
    source = content.open("rb") if isinstance(content, Path) else io.BytesIO(content)
    with source, zipfile.ZipFile(source) as archive:
        found = _matching_zip_members(archive, read["member"])
    return [{**read, "member": name} for name in found]


def stacked(read: dict) -> list[str]:
    """The columns that hold the same thing for different days, months or the like."""
    return [name for names in read.get("stack", {}).values() for name in names]


def read_csv(content: bytes, read: dict) -> pa.Table:
    """Every value stays text. `columns` keeps only some columns of a very wide file.

    `names` lists the columns, in order, of a file with no header, or of one whose `header` they
    replace. To keep only some columns, it gives the place of each, such as {"8": "record"}. `bad_rows` is how many rows with too many or too few values may be left out. More than
    that stops the build.
    """
    bad = []

    def leave_out(row: pc.InvalidRow) -> str:
        bad.append(row.number)
        return "skip" if len(bad) <= read.get("bad_rows", 0) else "error"

    names = read.get("names")
    places = (
        {f"f{int(n) - 1}": name for n, name in names.items()} if isinstance(names, dict) else {}
    )
    options = pc.ReadOptions(
        encoding=read.get("encoding", "utf8"),
        column_names=[*names, *stacked(read)] if names and not places else None,
        autogenerate_column_names=bool(places),
        skip_rows=max(read.get("header", [0])),
    )
    parse = pc.ParseOptions(
        delimiter=read.get("delimiter", ","),
        quote_char=read.get("quote", '"'),
        newlines_in_values=True,
        invalid_row_handler=leave_out if "bad_rows" in read else None,
    )
    header = pc.open_csv(unpacked(content, read), options, parse).schema.names
    bad.clear()
    refuse_private_file((places.get(name, name) for name in header), read)
    kept = list(places) or read.get("columns", header)
    convert = pc.ConvertOptions(
        column_types=dict.fromkeys(kept, pa.string()), include_columns=kept, null_values=[]
    )
    table = pc.read_csv(unpacked(content, read), options, parse, convert)
    return table.rename_columns(places) if places else table


def read_cast_votes(content: bytes, read: dict) -> pa.Table:
    """A Dominion voting system's list of ballots, counted so that no single ballot is kept.

    Line 2 names each column's contest and line 4 the ballot's own columns. A row of the answer says
    how many `ballots` put how many `marks` in a `contest`, for each value of the own `columns`. A
    contest that is not on a ballot is blank there. Where the publisher hides a vote, with a word
    listed in `missing`, `marks` is empty. Some systems write an overvote as no marks at all.
    """
    lines = csv.reader(io.TextIOWrapper(unpacked(content, read), read.get("encoding", "utf-8-sig")))
    _, contests, _, own = ([cell.strip('="') for cell in next(lines)] for _ in range(4))
    refuse_private_file([*contests, *own], read)
    by = read.get("columns", [])
    choices: dict[str, list[int]] = {}
    for i, contest in enumerate(contests):
        if contest:
            choices.setdefault(contest, []).append(i)
    names = [str(i) for i in range(len(contests))]
    kept = [own.index(name) for name in by] + [i for places in choices.values() for i in places]
    ballots = pc.open_csv(
        unpacked(content, read),
        pc.ReadOptions(column_names=names, skip_rows=4, block_size=1 << 24),
        convert_options=pc.ConvertOptions(
            column_types=dict.fromkeys(names, pa.string()),
            include_columns=[names[i] for i in kept],
        ),
    )
    hidden = pa.array(read.get("missing", []), pa.string())
    keys, counts = [*by, "contest", "marks"], []
    for batch in ballots:
        cells = {name: pac.utf8_trim(batch[name], '="') for name in batch.schema.names}
        cells = {n: pac.if_else(pac.is_in(c, hidden), None, c) for n, c in cells.items()}
        for contest, places in choices.items():
            marked = pac.binary_join_element_wise(*(cells[names[i]] for i in places), "")
            if not pac.all(pac.match_substring_regex(marked, "^[01]*$")).as_py():
                raise ValueError(f"{contest} has a mark that is not 0 or 1")
            table = pa.table(
                {name: cells[names[own.index(name)]] for name in by}
                | {"marks": pac.count_substring(marked, "1")}
            )
            table = (
                table.filter(pac.fill_null(pac.not_equal(marked, ""), True))
                .group_by([*by, "marks"])
                .aggregate([([], "count_all")])
            )
            counts.append(table.append_column("contest", pa.repeat(contest, len(table))))
    total = pa.concat_tables(counts).group_by(keys).aggregate([("count_all", "sum")])
    total = total.rename_columns([*keys, "ballots"])
    return total.cast(pa.schema([(name, pa.string()) for name in total.column_names]))


def read_cast_choices(content: bytes, read: dict) -> pa.Table:
    """An ES&S voting system's list of ballots, counted into the same table as `read_cast_votes`.

    A contest has a column for each vote it allows, and only the first has its name. A cell holds a
    choice, `undervote` or `overvote`. An overvoted contest counts one mark more than it allows.
    """
    lines = csv.reader(io.TextIOWrapper(unpacked(content, read), read.get("encoding", "utf-8-sig")))
    header = next(lines)
    refuse_private_file(header, read)
    first = header.index("Ballot Style") + 1
    starts = [i for i in range(first, len(header)) if header[i]]
    contests = [
        (f"{header[start]} (Vote For={end - start})", start, end)
        for start, end in itertools.pairwise([*starts, len(header)])
    ]
    counts: Counter[tuple[str, int]] = Counter()
    for ballot in lines:
        for contest, start, end in contests:
            votes = [cell for cell in ballot[start:end] if cell]
            if "overvote" in votes:
                counts[contest, end - start + 1] += 1
            elif votes:
                counts[contest, sum(vote != "undervote" for vote in votes)] += 1
    rows = [(contest, str(marks), str(ballots)) for (contest, marks), ballots in counts.items()]
    return pa.table(
        dict(zip(["contest", "marks", "ballots"], zip(*rows, strict=True), strict=True))
    )


def read_ranked_votes(content: bytes, read: dict) -> pa.Table:
    """The same system's list of ballots as JSON, counted by the names marked in each contest.

    A row says how many `ballots` hold the same choices in a `contest`. `choice_1` is the first, and
    `ranks` is how many a voter could rank. A rank left blank is empty. One with several marks is
    `overvote`. A contest that has no ranks has only a `choice_1`.
    """
    with zipfile.ZipFile(io.BytesIO(content)) as files:

        def listed(name: str) -> dict:
            return {
                item["Id"]: item for item in json.loads(files.read(f"{name}Manifest.json"))["List"]
            }

        contests, people = listed("Contest"), listed("Candidate")
        if several := [c["Description"] for c in contests.values() if c["VoteFor"] > 1]:
            raise ValueError(f"a voter could choose several people for {', '.join(several)}")
        counts = Counter()
        for name in _matching_zip_members(files, "CvrExport_*.json"):
            cvr_doc = json.loads(files.read(name))
            refuse_private_file(_observed_keys([cvr_doc]), read)
            for ballot in cvr_doc["Sessions"]:
                changed = ballot.get("Modified") or {}
                version = changed if changed.get("IsCurrent") else ballot["Original"]
                for card in version["Cards"] or ():
                    for contest in card["Contests"] or ():
                        marks = {}
                        for mark in contest["Marks"] or ():
                            marks.setdefault(mark["Rank"], []).append(mark)
                        choices = []
                        for rank in range(1, max(contests[contest["Id"]]["NumOfRanks"], 1) + 1):
                            votes = {m["CandidateId"] for m in marks.get(rank, []) if m["IsVote"]}
                            clear = {
                                m["CandidateId"]
                                for m in marks.get(rank, [])
                                if not m["IsAmbiguous"]
                            }
                            if len(votes) == 1:
                                choices.append(votes.pop())
                            else:
                                several = votes or (len(clear) > 1 and contest["Overvotes"])
                                choices.append("overvote" if several else None)
                        counts[contest["Id"], *choices] += 1
    most = max(contest["NumOfRanks"] for contest in contests.values())
    rows = []
    for (contest, *choices), ballots in counts.items():
        names = [people[c]["Description"] if c in people else c for c in choices]
        blank = [None] * (most - len(names))
        rows.append([contests[contest]["Description"], len(names), *names, *blank, ballots])
    return rows_table(
        ["contest", "ranks", *(f"choice_{i}" for i in range(1, most + 1)), "ballots"], rows
    )


def read_fixed(content: bytes, read: dict) -> pa.Table:
    """A file with no separators. `columns` gives each column's first and last position in a line."""
    refuse_private_file(read["columns"], read)
    lines = pc.read_csv(
        unpacked(content, read),
        pc.ReadOptions(encoding=read.get("encoding", "utf8"), column_names=["line"]),
        pc.ParseOptions(delimiter="\x01", quote_char=False),
        pc.ConvertOptions(column_types={"line": pa.string()}, null_values=[]),
    )["line"]
    return pa.table(
        {
            name: pac.utf8_slice_codeunits(lines, first - 1, last)
            for name, (first, last) in read["columns"].items()
        }
    )


def turned_words(page: pdfplumber.page.Page) -> list[dict]:
    """The words of a page whose lines run upwards, placed as they are after a quarter turn."""
    return [
        {
            "text": word["text"],
            "x0": page.height - word["bottom"],
            "x1": page.height - word["top"],
            "top": word["x0"],
        }
        for word in page.extract_words(char_dir_rotated="btt")
    ]


def read_pdf(content: bytes, read: dict) -> pa.Table:
    """A table on one `page`, from the first to the last of two, or on `"all"`.

    `columns` gives each column's left and right side, in points. `turned` is for a page whose lines
    run upwards: turned a quarter, it reads like any other page.

    A word belongs to the column that its right side is in. Lines of text that are not part of the
    table are rows too, so the contract's `where` has to pick the rows to keep.
    """
    refuse_private_file(read["columns"], read)
    page = read.get("page", 1)
    with pdfplumber.open(io.BytesIO(content)) as book:
        first, last = page if isinstance(page, list) else (page, page)
        pages = book.pages if page == "all" else book.pages[first - 1 : last]
        words = [
            turned_words(page) if read.get("turned") else page.extract_words() for page in pages
        ]
    rows = []
    for found in words:
        top = None
        for word in sorted(found, key=lambda word: word["top"]):
            if top is None or word["top"] - top > 3:
                rows.append([])
                top = word["top"]
            rows[-1].append(word)
    return rows_table(
        list(read["columns"]),
        [
            [
                " ".join(
                    word["text"]
                    for word in sorted(row, key=lambda word: word["x0"])
                    if left < word["x1"] <= right
                )
                for left, right in read["columns"].values()
            ]
            for row in rows
        ],
    )


def rows_table(names: list, rows: list[list]) -> pa.Table:
    if any(len(row) != len(names) for row in rows):
        raise ValueError("a row is longer or shorter than the header")
    columns = [[text(row[i]) for row in rows] for i in range(len(names))]
    return pa.table([pa.array(c, pa.string()) for c in columns], names=[str(n) for n in names])


def excel_header(rows: list[list], read: dict) -> list[str]:
    """`header` lists the rows, counted from 1, that name the columns. The lowest name wins.

    With `join_header`, a name is every row's text together, and a group heading such as "Active"
    covers the columns to its right. `names` gives a name to a column, by position, that has none.
    A list of `names` replaces them all.
    """
    if isinstance(read.get("names"), list):
        return read["names"] + [""] * (len(rows[0]) - len(read["names"]))
    lines = read.get("header", [1])
    header = ["" for _ in rows[0]]
    for line in lines:
        cells = [text(cell) or "" for cell in rows[line - 1]]
        if read.get("join_header"):
            if line != lines[-1]:
                for i in range(1, len(cells)):
                    cells[i] = cells[i] or cells[i - 1]
            pairs = zip(header, cells, strict=True)
            header = [f"{name} {cell}".strip() if cell else "" for name, cell in pairs]
        else:
            header = [cell or name for cell, name in zip(cells, header, strict=True)]
    for position, name in read.get("names", {}).items():
        if header[int(position) - 1]:
            raise ValueError(f"column {position} is already named {header[int(position) - 1]!r}")
        header[int(position) - 1] = name
    return header


def read_excel(content: bytes, read: dict) -> pa.Table:
    """Columns that nothing names are left out. `last_row` stops above a second table.

    A name can stand over two columns only when they hold the same values.
    """
    book = python_calamine.CalamineWorkbook.from_filelike(io.BytesIO(content))
    rows = book.get_sheet_by_name(read["sheet"]).to_python(skip_empty_area=False)
    header = excel_header(rows, read)
    refuse_private_file(header, read)
    names = read.get("columns", [name for name in header if name])
    rows = rows[max(read.get("header", [1])) : read.get("last_row")]
    places = {name: [i for i, other in enumerate(header) if other == name] for name in names}
    differ = [
        name for name, at in places.items() if any(len({row[i] for i in at}) > 1 for row in rows)
    ]
    if differ:
        raise ValueError(f"more than one column is named {', '.join(sorted(differ))}")
    return rows_table(list(places), [[row[at[0]] for at in places.values()] for row in rows])


def inside(record: object, path: str) -> object:
    """The part that a path such as `area.features` leads to. Text on the way is JSON itself."""
    for name in path.split("."):
        record = json.loads(record) if isinstance(record, str) else record
        if not isinstance(record, dict) or name not in record:
            raise KeyError(path)
        record = record[name]
    return record


def read_json(content: bytes, read: dict) -> pa.Table:
    """A list of records. `rows` leads to the part of the answer that holds it.

    With `lines`, each line of the file is a record.
    """
    found = [*map(json.loads, content.splitlines())] if read.get("lines") else json.loads(content)
    found = inside(found, read["rows"]) if "rows" in read else found
    return records_table(found, read)


def _refuse_xml_dtd(content: bytes) -> None:
    """Reject DTD and ENTITY declarations across UTF-8 and UTF-16 (with or without BOM)."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        sample = content.decode("utf-16", errors="ignore").encode("utf-8", errors="ignore")
    elif b"\x00" in content[:64]:
        sample = content.replace(b"\x00", b"")
    else:
        sample = content
    if XML_FORBIDDEN.search(sample):
        raise ValueError("XML input contains forbidden DOCTYPE or ENTITY declaration")


def _observed_keys(records: list) -> list[str]:
    """Every name at every depth. Nesting too deep to follow raises, so it can't hide a name."""
    seen: dict[str, None] = {}

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                seen.setdefault(str(key))
                walk(inner)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(records)
    return [*seen]


def read_xml(content: bytes, read: dict) -> pa.Table:
    """Each part of the file that has the name in `rows` is a record. No attribute is kept."""
    _refuse_xml_dtd(content)

    def record(part: ElementTree.Element) -> object:
        names = [column.tag.rpartition("}")[2] for column in part]
        if len(set(names)) < len(names):
            raise ValueError(f"{part.tag} holds two parts with one name")
        return dict(zip(names, map(record, part), strict=True)) if names else part.text

    root = ElementTree.fromstring(content)
    attributes = {name.rpartition("}")[2]: None for part in root.iter() for name in part.attrib}
    refuse_private_file(attributes, read)
    return records_table([record(part) for part in root.iterfind(f".//{{*}}{read['rows']}")], read)


def records_table(found: list, read: dict) -> pa.Table:
    refuse_private_file(_observed_keys(found), read)
    names = read.get("columns") or [*read["group"], *read.get("totals", {}), "row_count"]
    records, seen = [], set()
    for record in found:
        values = []
        for name in names:
            try:
                value = inside(record, name)
                seen.add(name)
            except KeyError:
                value = None
            values.append(";".join(map(str, value)) if isinstance(value, list) else value)
        records.append(values)
    # A record can leave out an empty value, so a name is wrong only when no record has it.
    if "columns" in read and found and (absent := set(names) - seen):
        raise ValueError(f"no record has {', '.join(sorted(absent))}")
    return rows_table(names, records)


class Sections(HTMLParser):
    """The text under each heading of a web page, with each paragraph or break on its own line."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[list[str]] = []  # a heading, then the text under it
        self.within = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if re.fullmatch("h[1-6]", tag):
            self.found.append(["", ""])
            self.within = "heading"
        elif tag in ("script", "style"):
            self.within = None
        elif self.found and tag in ("p", "br", "div", "li", "tr"):
            self.found[-1][1] += "\n"

    def handle_endtag(self, tag: str) -> None:
        if self.found and re.fullmatch("h[1-6]|script|style", tag):
            self.within = "text"

    def handle_data(self, data: str) -> None:
        if self.within:
            self.found[-1][self.within == "text"] += re.sub(r"\s+", " ", data)


class Tables(HTMLParser):
    """The rows of each table on a web page, handling HTML5 omitted end tags and colspan."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[list[list[str]]] = []
        self._stack: list[dict] = []  # nested table states: {"rows", "within", "more"}

    def _flush_colspan(self, state: dict) -> None:
        if state["more"] > 0 and state["rows"]:
            state["rows"][-1].extend([""] * state["more"])
        state["more"] = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "table":
            rows: list[list[str]] = []
            self._stack.append({"rows": rows, "within": False, "more": 0})
            self.found.append(rows)
            return
        if not self._stack:
            return
        state = self._stack[-1]
        if tag == "tr":
            self._flush_colspan(state)
            state["rows"].append([])
            state["within"] = False
        elif tag in ("td", "th"):
            self._flush_colspan(state)
            if not state["rows"]:
                state["rows"].append([])  # some pages leave out the first row's own tag
            state["rows"][-1].append("")
            state["within"] = True
            raw_span = dict(attrs).get("colspan")
            try:
                span = int(str(raw_span).strip()) if raw_span not in (None, "") else 1
            except ValueError:
                span = 1
            state["more"] = max(1, span) - 1

    def handle_endtag(self, tag: str) -> None:
        if not self._stack:
            return
        state = self._stack[-1]
        if (tag in ("td", "th") and state["within"]) or tag == "tr":
            self._flush_colspan(state)
            state["within"] = False
        elif tag == "table":
            self._flush_colspan(state)
            self._stack.pop()

    def handle_data(self, data: str) -> None:
        if self._stack and self._stack[-1]["within"] and self._stack[-1]["rows"]:
            self._stack[-1]["rows"][-1][-1] += data


def read_html(content: bytes, read: dict) -> pa.Table:
    """A web page as one row. `columns` names the heading that each column's text is under.

    With `table`, the rows of the table whose first column has that name.
    """
    page = Tables() if "table" in read else Sections()
    page.feed(content.decode(read.get("encoding", "utf8")))
    page.close()
    if "table" in read:
        tables = [[[" ".join(cell.split()) for cell in row] for row in rows] for rows in page.found]
        tables = [rows for rows in tables if rows and rows[0][:1] == [read["table"]]]
        if len(tables) != 1:
            raise ValueError(f"{len(tables)} tables start with {read['table']!r}, not 1")
        header = excel_header(tables[0], read)
        refuse_private_file(header, read)
        return rows_table(header, tables[0][1:])
    refuse_private_file(read["columns"], read)
    sections = [[part.strip() for part in found] for found in page.found]
    row = []
    for heading in read["columns"].values():
        texts = [text for name, text in sections if name == heading]
        if len(texts) != 1:
            raise ValueError(f"{len(texts)} headings say {heading!r}, not 1")
        row.append("\n".join(line.strip() for line in texts[0].split("\n") if line.strip()))
    return rows_table(list(read["columns"]), [row])


def _py_text_array(array: pa.Array) -> pa.Array:
    return pa.array([text(value) for value in array.to_pylist()], type=pa.string())


def _patch_indices(result: pa.Array, source: pa.Array, mask: pa.Array) -> pa.Array:
    indices = pac.indices_nonzero(pac.fill_null(mask, False))
    count = len(indices)
    if count == 0:
        return result
    if count == len(result):
        return _py_text_array(source)
    if count > 256:
        values = result.to_pylist()
        for idx, raw in zip(indices.to_pylist(), source.take(indices).to_pylist(), strict=True):
            values[idx] = text(raw)
        return pa.array(values, type=pa.string())
    parts: list[pa.Array] = []
    pos = 0
    for idx in indices.to_pylist():
        if idx > pos:
            parts.append(result.slice(pos, idx - pos))
        parts.append(pa.array([text(source[idx].as_py())], type=pa.string()))
        pos = idx + 1
    if pos < len(result):
        parts.append(result.slice(pos))
    return pa.concat_arrays(parts)


def _float_array_to_string(array: pa.Array) -> pa.Array:
    floats = array if pa.types.is_float64(array.type) else array.cast(pa.float64())
    finite = pac.is_finite(floats)
    in_i64 = pac.and_kleene(
        pac.greater_equal(floats, INT64_MIN_FLOAT),
        pac.less(floats, INT64_MAX_EXCL_FLOAT),
    )
    is_int_i64 = pac.fill_null(
        pac.and_kleene(pac.and_kleene(finite, pac.equal(pac.floor(floats), floats)), in_i64),
        False,
    )
    float_str = floats.cast(pa.string())
    if pac.any(is_int_i64).as_py():
        int_str = (
            pac.if_else(is_int_i64, floats, pa.scalar(0.0, pa.float64()))
            .cast(pa.int64())
            .cast(pa.string())
        )
        result = pac.if_else(is_int_i64, int_str, float_str)
    else:
        result = float_str
    abs_val = pac.abs(floats)
    out_of_range = pac.or_kleene(
        pac.greater_equal(abs_val, 1e10),
        pac.and_kleene(pac.greater(abs_val, 0.0), pac.less(abs_val, 1e-4)),
    )
    needs_py = pac.and_kleene(pac.and_kleene(finite, pac.invert(is_int_i64)), out_of_range)
    return _patch_indices(result, floats, needs_py)


def _timestamp_array_to_string(array: pa.Array) -> pa.Array:
    dtype = array.type
    ts = array.cast(pa.timestamp("us", tz=dtype.tz)) if dtype.unit == "ms" else array
    strings = ts.cast(pa.string())
    if dtype.unit in ("ms", "us"):
        strings = pac.replace_substring(strings, ".000000", "")
    elif dtype.unit == "ns":
        strings = pac.replace_substring_regex(strings, r"(\.\d{6})000(Z|[+-]\d{4}|)$", r"\1\2")
        strings = pac.replace_substring_regex(strings, r"\.0{6}(Z|[+-]\d{4}|)$", r"\1")
    if dtype.tz == "UTC":
        strings = pac.replace_substring(strings, "Z", "+00:00")
    elif dtype.tz is not None:
        strings = pac.replace_substring_regex(strings, r"Z$", "+00:00")
        strings = pac.replace_substring_regex(strings, r"([+-]\d{2})(\d{2})$", r"\1:\2")
    return strings


def _array_to_string(array: pa.Array) -> pa.Array:
    if len(array) == 0:
        return pa.array([], type=pa.string())
    dtype = array.type
    if pa.types.is_null(dtype):
        return pa.nulls(len(array), type=pa.string())
    if pa.types.is_dictionary(dtype):
        return pac.take(_array_to_string(array.dictionary), array.indices)
    if (
        pa.types.is_string(dtype)
        or pa.types.is_large_string(dtype)
        or pa.types.is_string_view(dtype)
    ):
        strings = array if pa.types.is_string(dtype) else array.cast(pa.string())
        trimmed = pac.utf8_trim_whitespace(strings)
        return pac.if_else(pac.equal(trimmed, ""), pa.scalar(None, pa.string()), trimmed)
    if pa.types.is_boolean(dtype) or pa.types.is_integer(dtype) or pa.types.is_date(dtype):
        return array.cast(pa.string())
    if pa.types.is_decimal(dtype) and dtype.scale >= 0:
        return array.cast(pa.string())
    if pa.types.is_floating(dtype):
        return _float_array_to_string(array)
    if pa.types.is_timestamp(dtype):
        return _timestamp_array_to_string(array)
    if pa.types.is_time32(dtype) or (pa.types.is_time64(dtype) and dtype.unit == "us"):
        times = (
            array.cast(pa.time64("us"))
            if pa.types.is_time32(dtype) and dtype.unit == "ms"
            else array
        )
        strings = times.cast(pa.string())
        if pa.types.is_time64(dtype) or dtype.unit == "ms":
            strings = pac.replace_substring_regex(strings, r"\.0{6}$", "")
        return strings
    return _py_text_array(array)


def column_to_string(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """Convert an Arrow column to plain text matching `text()` without row materialization."""
    if column.num_chunks == 0:
        return pa.chunked_array([], type=pa.string())
    return pa.chunked_array([_array_to_string(chunk) for chunk in column.chunks], type=pa.string())


def read_parquet(content: bytes, read: dict) -> pa.Table:
    refuse_private_file(pq.read_schema(io.BytesIO(content)).names, read)
    table = pq.read_table(io.BytesIO(content), columns=read.get("columns"))
    return pa.table([column_to_string(c) for c in table.columns], names=table.column_names)


READERS = {
    "csv": read_csv,
    "cast_choices": read_cast_choices,
    "cast_votes": read_cast_votes,
    "excel": read_excel,
    "fixed": read_fixed,
    "html": read_html,
    "json": read_json,
    "socrata": read_json,
    "usaspending": read_json,
    "arcgis": read_json,
    "jsonapi": read_json,
    "parquet": read_parquet,
    "pdf": read_pdf,
    "ranked_votes": read_ranked_votes,
    "xml": read_xml,
}
# These readers unzip a big file a piece at a time.
STREAMED = ("csv", "cast_choices", "cast_votes", "fixed")


def rows_inside(content: bytes | Path, read: dict) -> pa.Table:
    tables = []
    for one in files_inside(content, read):
        if read["format"] in STREAMED:
            file = content
        else:
            with unpacked(content, one) as stream:
                file = stream.read()
        tables.append(READERS[read["format"]](file, one))
    return pa.concat_tables(tables)


def beside(tables: list[pa.Table]) -> pa.Table:
    """Files that hold different columns of the same rows. A column in both must be the same."""
    columns: dict[str, pa.ChunkedArray] = {}
    for table in tables:
        for name, column in zip(table.column_names, table.columns, strict=True):
            if not columns.setdefault(name, column).equals(column):
                raise ValueError(f"{name} differs between the files, so their rows don't match")
    return pa.table(columns)


def raw_table(address: str, read: dict, content: bytes) -> pa.Table:
    """Read text, blank missing codes and add facts about the file.
    `line` numbers rows, `stack` unpivots columns and absent `optional_columns` stay null.
    """
    try:
        table = beside([rows_inside(content, read | part) for part in read.get("beside", [{}])])
    except (pa.ArrowException, ValueError) as error:
        raise ValueError(f"{address}: {error}") from error
    names = [column_name(name) for name in table.column_names]
    listed = read.get("only_values", {})
    refuse_private(names, address, listed)
    if len(set(names)) < len(names):
        raise ValueError(f"{address}: two columns share a name")
    empty = pa.array(["", *read.get("missing", [])])
    columns = {}
    for name, column in zip(names, table.columns, strict=True):
        trimmed = pac.utf8_trim_whitespace(column)
        columns[name] = pac.if_else(
            pac.is_in(trimmed, empty), pa.scalar(None, pa.string()), trimmed
        )
    for name, values in listed.items():
        other = pac.invert(pac.is_in(columns[name], pa.array([*values, None], pa.string())))
        if pac.any(other).as_py():
            raise ValueError(f"{address}: {name} holds a value that `only_values` doesn't list")
    for name in sorted(set(read.get("optional_columns", [])) - columns.keys()):
        columns[name] = pa.nulls(len(table), pa.string())
    if read.get("line"):
        columns["line"] = pa.array(map(str, range(1, len(table) + 1)))
    for name, value in read.get("add", {}).items():
        columns[name] = pa.repeat(pa.scalar(text(value), pa.string()), len(table))
    for label, those in read.get("stack", {}).items():
        values = {name: columns.pop(column_name(name)) for name in those}
        rows = [columns | {label: pa.repeat(n, len(table)), "value": v} for n, v in values.items()]
        return pa.concat_tables(map(pa.table, rows))
    return pa.table(columns)


def request(address: str, read: dict) -> str:
    """What was asked of the publisher. Tables that ask the same thing share one download."""
    asked = [address, read.get("format"), read.get("rows"), read.get("next"), read.get("group")]
    asked += [read["where"]] if "where" in read else []
    asked += [read.get("filters"), read["columns"]] if read.get("format") in PAGED else []
    asked += [read[setting] for setting in ("form", "totals") if setting in read]
    asked += [read["search"], search_words(read)] if "search" in read else []
    asked += [read["mirror_key"]] if read.get("mirror_key") is not None else []
    return json.dumps(asked, sort_keys=True)


def retry_delay(wait: float, error: Exception) -> float:
    """Back off at least `wait` seconds (or server `Retry-After`, capped), plus polite jitter."""
    delay = float(wait)
    if isinstance(error, httpx.HTTPStatusError):
        raw_after = error.response.headers.get("retry-after")
        if raw_after:
            stripped = raw_after.strip()
            parsed = 0.0
            try:
                parsed = float(stripped)
            except ValueError:
                try:
                    when = parsedate_to_datetime(stripped)
                    parsed = max(0.0, (when - datetime.now(UTC)).total_seconds())
                except (TypeError, ValueError):
                    parsed = 0.0
            if math.isfinite(parsed) and parsed > 0:
                delay = max(delay, min(parsed, RETRY_AFTER_CAP))
    return delay + random.uniform(0.0, delay * RETRY_JITTER_FRACTION)


def _with_retries[T](call: Callable[[], T]) -> T:
    for wait in RETRY_WAITS:
        try:
            return call()
        except httpx.TransportError as error:
            caught: Exception = error
        except httpx.HTTPStatusError as error:
            if error.response.status_code not in (429, 500, 502, 503, 504):
                raise
            caught = error
        time.sleep(retry_delay(wait, caught))
    return call()


def _download_with_retries_to_file(address: str, read: dict, dest: Path) -> tuple[int, str]:
    fmt = read.get("format")
    streamable = download is _DEFAULT_DOWNLOAD and "next" not in read and fmt != "socrata"
    use_stream = "://" in address and streamable and fmt not in PAGED

    def attempt() -> tuple[int, str]:
        if download is _DEFAULT_DOWNLOAD and "://" not in address:
            return _copy_local_to_file(Path(address), dest)
        if use_stream:
            return _stream_download_to_file(address, read, dest)
        return _atomic_write_bytes(dest, download(address, read))

    return _with_retries(attempt)


def download_with_retries(address: str, read: dict) -> bytes:
    """Try again, after a jittered wait, when a publisher drops the connection or is too busy."""
    return _with_retries(lambda: download(address, read))


def _raw_mirror_config() -> tuple[str, str, str] | None:
    """Return (account_id, bucket, token) when private R2 mirror env vars are configured."""
    token = os.environ.get("R2_ADMIN_TOKEN", "").strip()
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    if not (token and account_id):
        return None
    if not all(33 <= ord(ch) <= 126 for ch in token):
        raise ValueError("R2_ADMIN_TOKEN contains invalid header characters")
    bucket = os.environ.get("DAD_RAW_R2_BUCKET", "").strip() or DEFAULT_RAW_R2_BUCKET
    return account_id, bucket, token


def _validate_mirror_key(mirror_key: object, sha256: str, address: str) -> None:
    match = MIRROR_KEY_RE.fullmatch(mirror_key) if isinstance(mirror_key, str) else None
    if not match or match.group(1) != sha256:
        raise ValueError(
            f"{address}: invalid mirror_key {mirror_key!r}; expected "
            f"'raw/dad_data_mirrors/{sha256}/<safe_filename>'"
        )


def _r2_http_client(token: str) -> httpx.Client:
    return httpx.Client(
        headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
        follow_redirects=False,
        timeout=httpx.Timeout(connect=30.0, read=300.0, write=30.0, pool=30.0),
    )


def _download_r2_mirror_to_file(
    mirror_key: str,
    expected_sha256: str,
    dest: Path,
    account_id: str,
    bucket: str,
    token: str,
) -> tuple[int, str]:
    """Stream one pinned object from private R2 with retries, SHA-256 check, and atomic write."""
    quote = urllib.parse.quote
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{quote(account_id, safe='')}"
        f"/r2/buckets/{quote(bucket, safe='')}/objects/{quote(mirror_key, safe='/')}"
    )

    def _once() -> tuple[int, str]:
        with _r2_http_client(token) as client, client.stream("GET", url) as response:
            return _stream_response_to_file(
                response, dest, mirror_key, expected_sha256=expected_sha256, chunk_size=1 << 20
            )

    return _with_retries(_once)


def fetch(address: str, read: dict, folder: Path, refresh: bool = False) -> tuple[Path, dict]:
    """One address's file, and a record of the download. Kept until `refresh`."""
    if read.get("by_hand"):
        if not read.get("sha256"):
            raise ValueError(f"{address}: a by_hand source must pin `sha256`")
        if read.get("mirror_key") is not None:
            _validate_mirror_key(read["mirror_key"], read["sha256"], address)
        # `merged_copy`: pages merged by our own prior build before publisher rules were read.
        if (read.get("format") in (*PAGED, "socrata") or "next" in read) and not read.get(
            "merged_copy"
        ):
            bad_fmt = read.get("format") or "next"
            raise ValueError(f"{address}: by_hand is not allowed for multi-page format {bad_fmt!r}")
        if refresh:
            raise ValueError(f"{address}: cannot refresh a by_hand source; update saved file")
    key = hashlib.sha256(request(address, read).encode()).hexdigest()[:16]
    raw, record_file = folder / key, folder / f"{key}.json"
    expected_sha = read.get("sha256")
    if "sha256" in read and (not isinstance(expected_sha, str) or not expected_sha):
        raise ValueError(f"{address}: invalid `sha256` pin {expected_sha!r}")
    mismatch = f"{address} is not the file that the contract's `sha256` names"
    has_cached = record_file.exists() and raw.exists()
    cached = json.loads(record_file.read_text()) if has_cached and not refresh else None
    stale_pin = bool(
        cached is not None
        and not read.get("by_hand")
        and "://" in address
        and expected_sha is not None
        and cached.get("sha256") != expected_sha
    )
    if refresh or stale_pin or "://" not in address or not has_cached:
        folder.mkdir(parents=True, exist_ok=True)
        if not read.get("by_hand") and expected_sha is not None:
            fd, tmp_name = tempfile.mkstemp(dir=folder, prefix=f".{key}.")
            staged = Path(tmp_name)
            try:
                os.close(fd)
                size, digest = _download_with_retries_to_file(address, read, staged)
                if digest != expected_sha:
                    raise ValueError(mismatch)
                os.replace(staged, raw)
            except BaseException:
                staged.unlink(missing_ok=True)
                raise
        elif not read.get("by_hand"):
            size, digest = _download_with_retries_to_file(address, read, raw)
        elif not raw.exists():
            if (mk := read.get("mirror_key")) and (cfg := _raw_mirror_config()) is not None:
                size, digest = _download_r2_mirror_to_file(mk, read["sha256"], raw, *cfg)
            else:
                hint = (
                    f"Copy our saved file of {address} from the last release to {raw}"
                    if read.get("merged_copy")
                    else f"Download {address} in a browser and save it as {raw}"
                )
                raise FileNotFoundError(f"The publisher asks programs to stay out. {hint}")
        else:
            size, digest = _hash_file(raw)
            if digest != read["sha256"]:
                raise ValueError(mismatch)
        mtime = datetime.fromtimestamp(raw.stat().st_mtime, UTC).isoformat(timespec="seconds")
        record = {"address": address, "downloaded": mtime, "bytes": size, "sha256": digest}
        _atomic_write_bytes(record_file, (json.dumps(record, indent=1) + "\n").encode())
    else:
        record = cached
    _, actual_digest = _hash_file(raw)
    if actual_digest != record["sha256"]:
        raise ValueError(f"{raw} changed after it was downloaded")
    if expected_sha is not None and record["sha256"] != expected_sha:
        raise ValueError(mismatch)
    return raw, record


def place(server: dict) -> str:
    """A web address, or for a list kept in this repository, its path."""
    return server.get("location") or server["path"]


def refuse_absent(contract: dict, files: list[tuple[dict, list[str]]]) -> None:
    """Every file has what each column of the contract is made from, or its `absent` names the column.

    A setting that lists the file's `columns` has said what it holds. Without this check, a column
    that a publisher renamed in one file would be empty for that file.
    """
    every = {name for _, names in files for name in names}
    made_from = {
        column["name"]: every
        & set(
            re.findall(
                r"[a-z_0-9]+",
                re.sub(r"'(?:''|[^'])*'", "", column.get("transformLogic", column["name"].lower())),
            )
        )
        for column in contract["schema"][0]["properties"]
    }
    for read, names in files:
        if "columns" in read:
            continue
        absent = [name for name, parts in made_from.items() if parts and parts.isdisjoint(names)]
        if set(absent) != set(read.get("absent", [])):
            raise ValueError(
                f"the file with {read.get('add')} has nothing for {absent or 'no column'}, "
                f"but its `absent` names {read.get('absent', 'none')}"
            )


def filled(setting: object, values: dict) -> object:
    """A setting with `{name}` replaced by its value, in every text it holds."""
    if isinstance(setting, dict):
        return {key: filled(part, values) for key, part in setting.items()}
    if isinstance(setting, list):
        return [filled(part, values) for part in setting]
    if isinstance(setting, str):
        for name, value in values.items():
            setting = setting.replace(f"{{{name}}}", str(value))
    return setting


def every_file(file: dict) -> list[tuple[str, dict]]:
    """The address and settings of each file that one server stands for.

    `file` is the rest of the address, and `each` lists the values of a name that it or another
    setting holds in braces, such as `{year}`. There is a file for every value, or for every
    combination of the values of two names. The value is a column too.
    """
    address, read = place(file["server"]), dict(file["read"])
    lists, rest = read.pop("each", {}), read.pop("file", "")
    files = []
    for combination in itertools.product(*lists.values()):
        values = dict(zip(lists, combination, strict=True))
        one = filled(read, values)
        files.append((address + filled(rest, values), {**one, "add": values | one.get("add", {})}))
    return files


def main() -> None:
    asked = json.load(sys.stdin)
    folder = Path(asked["downloads"])
    servers = [every_file(file) for file in asked["files"]]
    different = {request(*file): file for files in servers for file in files}

    def get(file: tuple[str, dict]) -> tuple[Path, dict]:
        return fetch(*file, folder, asked["refresh"])

    with ThreadPoolExecutor(8) as pool:
        found = dict(zip(different, pool.map(get, different.values()), strict=True))
    answers, tables = [], {}
    for i, (file, files) in enumerate(zip(asked["files"], servers, strict=True)):
        path = folder / f"{file['table']}_{i}.parquet"
        writer, records = None, []
        for address, read in files:
            raw, record = found[request(address, read)]
            if file["table"] == SURVEY_FILE_TABLE:
                record = record | {
                    "inputs_sha256": survey_inputs_digest(record["sha256"], CONTRACTS.parent)
                }
            content = raw if read.get("format") in STREAMED else raw.read_bytes()
            table = raw_table(address, read, content)
            records.append(record)
            tables.setdefault(file["table"], []).append((read, table.column_names))
            writer = writer or pq.ParquetWriter(path, table.schema)
            if table.schema != writer.schema:
                raise ValueError(
                    f"{address}: the other files have {', '.join(writer.schema.names)}"
                )
            writer.write_table(table)
        if writer is not None:
            writer.close()
        answers.append(
            {"path": str(path), "record": records[0] if len(records) == 1 else {"files": records}}
        )
    for name, read in tables.items():
        if len(read) > 1:
            contract = json.loads((CONTRACTS / f"{name}.json").read_text())
            try:
                refuse_absent(contract, read)
            except ValueError as error:
                raise ValueError(f"{name}: {error}") from error
    json.dump({"files": answers}, sys.stdout)


if __name__ == "__main__":
    main()
