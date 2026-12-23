"""Download a source's raw files and read them into plain text columns.

`ddk run` starts this program and sends it each address in the contracts' `servers`, with the `read`
settings that say how to open the file. A new file type is one new function in READERS. This
program changes no values. Cleaning is SQL, in the contract's columns.
"""

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import UTC, datetime
import hashlib
import io
import json
from pathlib import Path
import re
import sys

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import python_calamine

# Some public files list single voters. A name like these stops the build.
PRIVATE = re.compile(
    r"birth|(^|[^a-z])(dob|ssn)([^a-z]|$)|voter_?(id|name)|(first|last)_?name", re.IGNORECASE
)
PAGE = 50_000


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


def refuse_private(names: list[str], address: str) -> None:
    found = [name for name in names if PRIVATE.search(name)]
    if found:
        raise ValueError(f"{address}: columns about single voters: {', '.join(found)}")


def socrata_query(address: str, read: dict) -> dict[str, str]:
    """A query that the publisher's server adds up, so no single voter's row is ever sent."""
    if not read.get("group"):
        raise ValueError(f"{address}: a Socrata source must say what to group by")
    named = [f"{sql} AS {name}" for name, sql in read["group"].items()]
    groups = ", ".join(read["group"].values())
    query = {
        "$select": ", ".join([*named, "count(*) AS row_count"]),
        "$group": groups,
        "$order": groups,
    }
    refuse_private(list(query.values()), address)
    return query


def download(address: str, read: dict) -> bytes:
    with httpx.Client(follow_redirects=True, timeout=120) as client:
        if read["format"] != "socrata":
            return client.get(address).raise_for_status().content
        rows, query = [], socrata_query(address, read)
        while True:
            page = {**query, "$limit": str(PAGE), "$offset": str(len(rows))}
            found = client.get(address, params=page).raise_for_status().json()
            rows += found
            if len(found) < PAGE:
                return json.dumps(rows).encode()


def read_csv(content: bytes, read: dict) -> list[list]:
    lines = io.StringIO(content.decode(read.get("encoding", "utf-8-sig")), newline="")
    return list(csv.reader(lines, delimiter=read.get("delimiter", ",")))


def read_excel(content: bytes, read: dict) -> list[list]:
    book = python_calamine.CalamineWorkbook.from_filelike(io.BytesIO(content))
    return book.get_sheet_by_name(read["sheet"]).to_python()


def read_socrata(content: bytes, read: dict) -> list[list]:
    names = [*read["group"], "row_count"]
    return [names, *([row.get(name) for name in names] for row in json.loads(content))]


def read_parquet(content: bytes, read: dict) -> list[list]:
    table = pq.read_table(io.BytesIO(content))
    return [table.column_names, *(list(row.values()) for row in table.to_pylist())]


READERS = {"csv": read_csv, "excel": read_excel, "socrata": read_socrata, "parquet": read_parquet}


def raw_table(address: str, read: dict, content: bytes) -> pa.Table:
    """The file as text. Codes in `missing` become empty and `add` holds facts about the file."""
    header, *rows = READERS[read["format"]](content, read)
    names = [column_name(name) for name in header]
    refuse_private(names, address)
    if len(set(names)) < len(names):
        raise ValueError(f"{address}: two columns share a name")
    if any(len(row) != len(names) for row in rows):
        raise ValueError(f"{address}: a row is longer or shorter than the header")
    missing = set(read.get("missing", []))
    values = [[text(value) for value in row] for row in rows]
    columns = {
        name: [None if row[i] in missing else row[i] for row in values]
        for i, name in enumerate(names)
    }
    for name, value in read.get("add", {}).items():
        columns[name] = [text(value)] * len(rows)
    return pa.table({name: pa.array(column, pa.string()) for name, column in columns.items()})


def fetch(address: str, read: dict, folder: Path, refresh: bool = False) -> tuple[Path, dict]:
    """The text table for one address, and a record of the download. Kept until `refresh`."""
    key = hashlib.sha256(json.dumps([address, read], sort_keys=True).encode()).hexdigest()[:16]
    raw, record_file = folder / key, folder / f"{key}.json"
    if refresh or not record_file.exists():
        folder.mkdir(parents=True, exist_ok=True)
        content = download(address, read)
        raw.write_bytes(content)
        record = {
            "address": address,
            "downloaded": datetime.now(UTC).isoformat(timespec="seconds"),
            "bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        record_file.write_text(json.dumps(record, indent=1) + "\n")
    record, content = json.loads(record_file.read_text()), raw.read_bytes()
    if hashlib.sha256(content).hexdigest() != record["sha256"]:
        raise ValueError(f"{raw} changed after it was downloaded")
    table = folder / f"{key}.parquet"
    pq.write_table(raw_table(address, read, content), table)
    return table, record


def main() -> None:
    asked = json.load(sys.stdin)

    def one(file: dict) -> dict:
        folder = Path(asked["downloads"]) / file["table"]
        path, record = fetch(file["server"]["location"], file["read"], folder, asked["refresh"])
        return {"path": str(path), "record": record}

    with ThreadPoolExecutor(8) as pool:
        json.dump({"files": list(pool.map(one, asked["files"]))}, sys.stdout)


if __name__ == "__main__":
    main()
