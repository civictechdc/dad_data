"""Publish the tables built here to the live catalog, next to the tables it already has.

    uv run python publish.py                  # build the release in out/release, change nothing online
    uv run python publish.py --publish        # upload it and make it live
    uv run python publish.py --restore ID     # make an earlier release live again

A release is the live catalog with the tables in `out/answers` put in their place. Every other
table, link and product is carried over as it is. A changed file gets a new address, made from its
contents, so nothing online is overwritten and every earlier release keeps working.

A release stops when a rule in `answers/contracts` names a wrong row, or when a table lost or changed
more than DDK's comparison allows against the live one. `expected_changes.json` gives the reason for
each change that is meant, by table, in the form that `ddk compare --accept` reads. Its `base` is the
live file it was written for and its `file` the new one, so a reason never covers a later release or a
later build. A reason about one state names it in `group`, so that it can't hide a change in another.

`catalog.json` says where the catalog lives, which tables are retired, and where a new table belongs:
which table it is like, its topics, its links and what it was made from. `linked` there lists the links
to add between tables that are already published. `wording.json` holds the plain text of each table, and `publishers.json` the publishers and licenses that it names. `columns.json`
describes the columns whose own contract doesn't. `--publish` and `--restore` need the storage keys in
R2_ENDPOINT, R2_BUCKET_NAME, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY.
"""

import argparse
from collections import Counter
from collections.abc import Callable, Iterable
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any

from ddk.catalog_access import CatalogError
from ddk.platform import (
    CloudflareR2StorageAdapter,
    LocalFilesystemStorageAdapter,
    R2S3StorageAdapter,
)
from ddk.publication import (
    RemoteDestination,
    build_external_generation_bundle,
    publish_and_verify_remote_publication,
    verify_http_consumer_readback,
    verify_parquet_schema_parity,
)
from ddk.table_compare import compare_tables, comparison_diagnostics
import httpx
import pyarrow.compute as pc
import pyarrow.parquet as pq

from answers import CONTRACTS, FINISHED, ROOT, contract_columns, contract_path, finished, wrong_rows
from read import survey_inputs_digest as _survey_inputs_digest

SETTINGS = json.loads((ROOT / "catalog.json").read_text())
BUCKET = os.environ.get("R2_BUCKET_NAME", "rehearsal")
DESTINATION = {"owned_prefix": f"s3://{BUCKET}", **SETTINGS["destination"]}
SITE = DESTINATION["properties"]["public_base_url"]
POINTER = DESTINATION["pointer_key"]
RELEASES = DESTINATION["release_prefix"]
BOILERPLATE = "Verify Parquet Arrow schema parity"  # what eavs_clc wrote under "usage"
PLACEHOLDER = re.compile(r"\w+ column '[^']*' \(")  # such as "t column 'x' (x; unit/scale: count)."
UNIT = re.compile(r" \(unit/scale: [^()]*\)")
ASSEMBLY = "urn:ddk:catalog:assembly"
EXPECTED = ROOT / "expected_changes.json"
SURVEY_RUN = ROOT / "out" / "data"
# The survey's own files, and the contract in `sources/` that reads each one.
SURVEY_FILES = {
    "timeseries": "survey_counts",
    "eavs_geo_bridge": "survey_place_codes",
    "survey_changed_values": "survey_changed_values",
}
GROUPS = ("state_abbr", "state_po", "year")  # every value of these must survive, in any case
USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"
VALUE_RULES = {
    "IMPACT-DATA-BLANK",
    "IMPACT-DATA-CHANGED",
    "IMPACT-DATA-FILLED",
    "IMPACT-DATA-SHIFT",
    "IMPACT-DATA-ZERO",
}
SCHEMA_COLUMN_RULES = {"IMPACT-DATA-COLUMN-LOST", "IMPACT-DATA-TYPE"}


def whole_answer(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple:
    """Ask the public site for a file. DDK's own reader cuts it off at 8 MiB and doesn't say so."""
    headers = {"User-Agent": USER_AGENT} | headers | {"Accept-Encoding": "identity"}
    answer = httpx.request(method, url, headers=headers, content=body, timeout=timeout)
    return answer.status_code, dict(answer.headers), answer.content


ONLINE = CloudflareR2StorageAdapter(
    bucket="public", public_base_url=SITE, http_transport=whole_answer, timeout_seconds=120
)


def release(storage: Any, release_id: str) -> tuple[dict, dict]:
    """The file list and the catalog of a published release."""
    folder = f"{RELEASES}/{release_id}/catalog"
    names = ("release.manifest.json", "catalog.ddk.json")
    manifest, catalog = (json.loads(storage.get_bytes(f"{folder}/{name}")) for name in names)
    return manifest, catalog


def carried_contract(dataset: dict, definition: dict) -> dict:
    """The public part of a live table's contract."""
    return {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": dataset["definition"]["contractId"],
        "version": dataset["definition"]["version"],
        "status": dataset["status"],
        **dataset["contract"],
        "schema": [{**definition, "id": definition["name"], "businessName": dataset["title"]}],
    }


def with_concepts(tables: list[dict], concepts: list[dict]) -> None:
    """Say what each column means, which the catalog lists apart from the contracts."""
    columns = {
        (table["table_name"], column["name"]): column
        for table in tables
        for column in table["contract"]["schema"][0]["properties"]
    }
    for concept in concepts:
        links = {
            "concept": concept["concept"],
            "conceptKind": concept["conceptKind"],
            "conceptDescription": concept.get("description"),
        }
        for field in concept["fields"]:
            [name] = [step["field"] for step in field["path"]]
            if column := columns.get((field["dataset"], name)):
                column["customProperties"] = [
                    {"vendor": "ddk", "property": key, "value": value}
                    for key, value in links.items()
                    if value
                ]


def product(item: dict, contracts: dict[str, dict]) -> dict:
    ports: dict[str, list] = {"inputPorts": [], "outputPorts": []}
    for port in item["ports"]:
        contract = contracts[port["dataset"]]
        ports[f"{port['direction']}Ports"].append(
            {"name": port["port"], "version": port["version"], "contractId": contract["id"]}
        )
    kept = ("id", "name", "version", "status", "domain", "description")
    return {
        "apiVersion": "v1.1.0",
        "kind": "DataProduct",
        **{key: item[key] for key in kept if key in item},
        **{key: value for key, value in ports.items() if value},
    }


def live_descriptor(manifest: dict, catalog: dict) -> dict:
    """Describe a published release again, in the form that DDK publishes from."""
    assembly = catalog["extensions"][ASSEMBLY]
    [project] = assembly["projectExtensions"]
    files = {table["table_name"]: table for table in manifest["logical_tables"]}
    contracts = {
        dataset["alias"]: carried_contract(
            dataset, assembly["datasetDefinitions"][dataset["alias"]]
        )
        for dataset in catalog["datasets"]
    }
    member = ("remote_key", "url", "sha256", "size", "rows", "etag", "partition_values")
    tables = [
        {
            "table_name": dataset["alias"],
            "catalog_id": dataset["id"],
            "contract": contracts[dataset["alias"]],
            "contract_object": dataset["definition"]["object"],
            "title": dataset["title"],
            "description": contracts[dataset["alias"]]["description"]["purpose"],
            "role": dataset["role"],
            "origin": dataset["origin"],
            "layer": dataset.get("layer"),
            "row_meaning": dataset.get("rowMeaning"),
            "partition_keys": files[dataset["alias"]]["partition_keys"],
            "members": [
                {key: file[key] for key in member if key in file}
                for file in files[dataset["alias"]]["members"]
            ],
        }
        for dataset in catalog["datasets"]
    ]
    return {
        "dataset": manifest["dataset"],
        "catalog_id": catalog["id"],
        "project_id": catalog["project"]["id"],
        "version": catalog["project"]["version"],
        "audience": catalog["audience"],
        **catalog["currentSelection"],
        "base_url": SITE,
        "tables": tables,
        "identities": catalog["identities"],
        "relationships": catalog["relationships"],
        "series": catalog.get("series", []),
        "derivations": project["extensions"].get("urn:ddk:lineage:derivations", []),
        "extensions": {
            key: value
            for key, value in project["extensions"].items()
            if key != "urn:ddk:lineage:derivations"
        },
        "products": {
            item["alias"]: product(item, contracts) for item in catalog.get("products", [])
        },
    }


def add_wording(tables: list[dict], wording: dict[str, dict]) -> None:
    """Give the tables made elsewhere the plain names and descriptions in `wording.json`."""
    for table in tables:
        words = wording.get(table["contract_object"], {})
        if "title" in words:  # a table built here has these in its contract
            description = table["contract"]["description"]
            if description.get("usage", BOILERPLATE).startswith(BOILERPLATE):
                description["usage"] = description["purpose"]  # keep the technical description
            description["purpose"] = words["description"]
            table["contract"]["schema"][0]["businessName"] = words["title"]
            table |= {key: words[key] for key in ("title", "description", "row_meaning")}


def add_sources(descriptor: dict, wording: dict[str, dict], sources: dict[str, dict]) -> None:
    """Give every table its plain warnings, its original publishers and their licenses.

    The contract's `limitations` hold one plain warning a line. The text for analysts that was there
    moves to `technicalNotes` in the table's discovery record.
    """
    discovery = descriptor["extensions"]["urn:ddk:publisher:discovery"]
    records = {record["target"]["datasetId"]: record for record in discovery["records"]}
    for table in descriptor["tables"]:
        name, record = table["contract_object"], records[table["catalog_id"]]
        words, description = wording[name], table["contract"]["description"]
        # A table built here comes with its technical text each time, any other only the first time.
        if name in CONTRACTS or "technicalNotes" not in record:
            record["technicalNotes"] = description.get("limitations", "")
        description["limitations"] = "\n".join(words["limitations"])
        record["cautions"] = [{"summary": warning} for warning in words["limitations"]]
        publishers = [sources["publishers"][key] for key in words["publishers"]]
        record["publishers"] = [
            publisher | {"license": sources["licenses"][publisher["license"]]}
            for publisher in publishers
        ]
        makers = "; ".join(publisher["name"].rstrip(".") for publisher in publishers)
        citation = f"Civic Tech DC, Data and Democracy. {table['title']}. Made from: {makers}."
        if name in CONTRACTS or len(publishers) > 1:  # a table that we compiled
            record["license"] = own = sources["licenses"][sources["own"]]
            citation += f" License for our own work: {own['name']} ({own['url']})."
            citation += " Each source's own terms still apply to its data."
        record["citation"] = {"text": citation}


def drop_placeholders(tables: list[dict]) -> None:
    """Take out column descriptions that eavs_clc made from the column's name, and their endings."""
    for table in tables:
        for column in table["contract"]["schema"][0]["properties"]:
            text = column.get("description", "")
            if PLACEHOLDER.match(text):
                del column["description"]
            elif text:
                column["description"] = UNIT.sub("", text)


def describe_columns(tables: list[dict], columns: dict[str, dict[str, str]]) -> None:
    """Describe the columns that `columns.json` names, unless their contract already does."""
    published = {table["contract_object"]: table for table in tables}
    for name, texts in columns.items():
        properties = published[name]["contract"]["schema"][0]["properties"]
        found = {column["name"]: column for column in properties}
        for column, text in texts.items():
            if not found[column].get("description"):
                found[column]["description"] = text


def use_plain_words(tables: list[dict], plain: dict[str, dict]) -> None:
    """Replace the analysts' descriptions that `plain_words.json` lists. Newer descriptions stay."""
    for table in tables:
        own = plain["columns"].get(table["contract_object"], {})
        for column in table["contract"]["schema"][0]["properties"]:
            if text := plain["texts"].get(column.get("description")):
                column["description"] = own.get(column["name"], text)


def replace_file(table: dict, file: Path) -> dict[str, Path]:
    """Point a table at a new file. Returns the file by its address, or nothing if it is the same."""
    digest = sha256(file.read_bytes()).hexdigest()
    if digest == table["members"][0]["sha256"]:
        return {}
    key = f"data/objects/{digest}/{file.name}"
    table["members"] = [
        {
            "remote_key": key,
            "url": f"{SITE}/{key}",
            "sha256": digest,
            "size": file.stat().st_size,
            "rows": pq.read_metadata(file).num_rows,
        }
    ]
    return {key: file}


def replace_carried(descriptor: dict, files: Iterable[Path]) -> dict[str, Path]:
    """Correct tables made elsewhere. Each file is named after its table and keeps its columns."""
    tables = {table["contract_object"]: table for table in descriptor["tables"]}
    new = {}
    for file in files:
        table = tables[file.stem]
        if file.stem in CONTRACTS or len(table["members"]) != 1:
            raise ValueError(f"{file.stem} can't be replaced by one file")
        new |= replace_file(table, file)
    return new


def public_contract(name: str) -> dict:
    """The contract of a table, as the catalog shows it.

    The catalog has the shared definitions in place, so it needs no links. How `ddk run` reads a
    source is of no use to a reader of the table, and neither is a rule that compares two sources.
    """
    contract = json.loads(contract_path(name).read_text())
    schema = contract["schema"][0]
    schema["businessName"] = contract["name"]
    schema["properties"] = [
        {k: v for k, v in column.items() if k not in ("authoritativeDefinitions", "transformLogic")}
        for column in contract_columns(name)
    ]
    if contract.pop("servers", None):
        for key in ("quality", "customProperties"):
            schema.pop(key, None)
    return contract


def described_by(contract: dict) -> dict:
    """What the catalog says about a table, from its contract."""
    return {
        "contract": contract,
        "title": contract["name"],
        "description": contract["description"]["purpose"],
        "row_meaning": contract["schema"][0]["dataGranularityDescription"],
    }


def key_fields(name: str) -> list[dict]:
    """The columns that identify a row in a table, from its contract."""
    key = sorted(
        (c for c in contract_columns(name) if c.get("primaryKey")),
        key=lambda c: c["primaryKeyPosition"],
    )
    return [
        {"path": [{"field": c["name"]}], "physicalType": c["physicalType"], "virtual": False}
        for c in key
    ]


def field_names(fields: Iterable[dict]) -> list[str]:
    return [field["path"][0]["field"] for field in fields]


def follow_keys(descriptor: dict) -> None:
    """Say what identifies a row now, for each table whose contract has a new key."""
    for table in descriptor["tables"]:
        if table["contract_object"] not in CONTRACTS:
            continue
        fields = key_fields(table["contract_object"])
        keys = [i for i in descriptor["identities"] if i["dataset"] == table["table_name"]]
        if keys and not any(
            set(field_names(k["fields"])) == set(field_names(fields)) for k in keys
        ):
            keys[0]["fields"] = fields


def replace_tables(descriptor: dict, folder: Path) -> dict[str, Path]:
    """Put the tables in `folder` in the descriptor. Returns the new files by address."""
    tables = {table["contract_object"]: table for table in descriptor["tables"]}
    new = {}
    for name in CONTRACTS:
        table, file = tables[name], folder / f"{name}.parquet"
        contract = public_contract(name)
        # Readers and products know the table by the contract it had, so its name stays.
        contract["id"], contract["version"] = table["contract"]["id"], table["contract"]["version"]
        contract["tags"] = table["contract"].get("tags", [])
        table |= described_by(contract)
        new |= replace_file(table, file)
    return new


def add_tables(descriptor: dict, concepts: list[dict], added: dict[str, dict]) -> None:
    """Make room for the tables that the catalog doesn't have yet. Their files are put in later.

    What a contract can't say, such as the years that a table covers, comes from the table it is `like`.
    """
    tables = {table["contract_object"]: table for table in descriptor["tables"]}
    records = descriptor["extensions"]["urn:ddk:publisher:discovery"]["records"]
    topics = {topic["id"]: topic for record in records for topic in record["topics"]}
    for name, place in added.items():
        if name in tables:
            continue  # an earlier release added it
        like, alias = tables[place["like"]], name.replace("_", "-")
        contract = public_contract(name) | {"tags": place["topics"]}
        table = like | {
            "table_name": alias,
            "catalog_id": like["catalog_id"].removesuffix(like["table_name"]) + alias,
            "contract_object": name,
            "partition_keys": [],
            "members": [{"sha256": None}],
        }
        table |= described_by(contract)
        descriptor["tables"].append(table)
        [record] = [r for r in records if r["target"]["datasetId"] == like["catalog_id"]]
        records.append(
            {key: record[key] for key in ("coverage", "updateFrequency")}
            | {"target": {"datasetId": table["catalog_id"], "kind": "dataset"}}
            | {"topics": [topics[topic] for topic in place["topics"]]}
        )
        columns = contract_columns(name)
        [identity, *_] = [i for i in descriptor["identities"] if i["dataset"] == like["table_name"]]
        descriptor["identities"].append(identity | {"dataset": alias, "fields": key_fields(name)})
        for column, target in place["links"].items():
            descriptor["relationships"].append(
                {
                    "id": f"{descriptor['project_id'].removesuffix(':project')}:relationship:"
                    f"{alias}-to-{tables[target]['table_name']}-{column.replace('_', '-').lower()}",
                    "cardinality": "many_to_one",
                    "match": "equal",
                    "meaning": f"The row's match in the table {tables[target]['title']!r}.",
                    "nulls": "skip",
                    "resolution": "unresolved_allowed",
                    "scope": "version_pair",
                    "source": {"dataset": alias, "paths": [[{"field": column}]]},
                    "target": {
                        "dataset": tables[target]["table_name"],
                        "paths": [[{"field": column}]],
                    },
                }
            )
        descriptor["derivations"] += [
            {"downstream": alias, "upstream": tables[source]["table_name"]}
            for source in place["made_from"]
        ]
        for concept in concepts:  # a column means the same as in the table that it is like
            concept["fields"] += [
                field | {"dataset": alias}
                for field in concept["fields"]
                if field["dataset"] == like["table_name"]
                and field["path"][0]["field"] in {c["name"] for c in columns}
            ]


def add_links(descriptor: dict, links: Iterable[dict[str, str]]) -> None:
    """Link tables that the catalog already has. The next release carries each link over as it is."""
    aliases = {table["contract_object"]: table["table_name"] for table in descriptor["tables"]}
    prefix = f"{descriptor['project_id'].removesuffix(':project')}:relationship:"
    known = {link["id"] for link in descriptor["relationships"]}
    for link in links:
        source, target = aliases[link["table"]], aliases[link["to"]]
        name = f"{prefix}{source}-to-{target}-{link['column'].replace('_', '-').lower()}"
        if name in known:
            continue
        descriptor["relationships"].append(
            {
                "id": name,
                "cardinality": link["cardinality"],
                "match": "equal",
                "meaning": link["meaning"],
                "nulls": "skip",
                "resolution": "unresolved_allowed",
                "scope": "version_pair",
                "source": {"dataset": source, "paths": [[{"field": link["column"]}]]},
                "target": {"dataset": target, "paths": [[{"field": link["to_column"]}]]},
            }
        )


def retire_tables(descriptor: dict, names: Iterable[str]) -> None:
    """Leave out tables that we stopped publishing, and links to a table or column that is gone.

    Their files stay online, so older releases and saved addresses keep working.
    """
    tables = {table["contract_object"]: table for table in descriptor["tables"]}
    gone = [tables[name] for name in names if name in tables]
    aliases = {table["table_name"] for table in gone}
    datasets = {table["catalog_id"] for table in gone}
    contracts = {table["contract"]["id"] for table in gone}
    descriptor["tables"] = [table for table in descriptor["tables"] if table not in gone]
    columns = {
        (table["table_name"], column["name"])
        for table in descriptor["tables"]
        for column in table["contract"]["schema"][0]["properties"]
    }
    descriptor["identities"] = [
        key for key in descriptor["identities"] if key["dataset"] not in aliases
    ]
    descriptor["relationships"] = [
        link
        for link in descriptor["relationships"]
        if all(
            (end["dataset"], path[0]["field"]) in columns
            for end in (link["source"], link["target"])
            for path in end["paths"]
        )
    ]
    descriptor["derivations"] = [
        step
        for step in descriptor["derivations"]
        if aliases.isdisjoint((step["upstream"], step["downstream"]))
    ]
    for item in descriptor["products"].values():
        for ports in item.keys() & {"inputPorts", "outputPorts"}:
            item[ports] = [port for port in item[ports] if port["contractId"] not in contracts]
    discovery = descriptor["extensions"]["urn:ddk:publisher:discovery"]
    discovery["records"] = [
        record
        for record in discovery["records"]
        if record["target"].get("datasetId") not in datasets
    ]


def live_keys(descriptor: dict) -> dict[str, list[str]]:
    """What identifies a row in each published table, by the table's name."""
    names = {table["table_name"]: table["contract_object"] for table in descriptor["tables"]}
    keys: dict[str, list[str]] = {}
    for key in descriptor["identities"]:
        # Some tables have a second key, such as a district's name. The first is the contract's.
        keys.setdefault(names[key["dataset"]], field_names(key["fields"]))
    return keys


def _validate_acceptance_caps(table_name: str, reasons: dict) -> tuple[dict, list[int | None]]:
    """Strip optional max_affected caps and enforce column/group scoping on acceptances."""
    if not isinstance(reasons, dict):
        raise TypeError(f"{table_name}: expected_changes entry must be a JSON object")
    cleaned = dict(reasons)
    items = cleaned.get("accept")
    if not isinstance(items, list):
        return cleaned, []
    stripped_items, caps = [], []
    for idx, raw_item in enumerate(items):
        if not isinstance(raw_item, dict):
            stripped_items.append(raw_item)
            caps.append(None)
            continue
        item = dict(raw_item)
        cap = item.pop("max_affected", None)
        if cap is not None and (not isinstance(cap, int) or isinstance(cap, bool) or cap < 1):
            raise ValueError(f"{table_name} accept[{idx}]: max_affected must be a positive integer")
        rule = item.get("rule", "")
        has_group = isinstance(item.get("group"), dict) and bool(item["group"])
        has_col = isinstance(item.get("column"), str) and bool(item["column"].strip())
        prefix = f"{table_name} accept[{idx}] ({rule}): must specify"
        if rule in SCHEMA_COLUMN_RULES and not has_col:
            raise ValueError(f"{prefix} column")
        if rule in VALUE_RULES and not ((has_col and has_group) or cap is not None):
            raise ValueError(f"{prefix} both column and group (or max_affected)")
        if rule not in VALUE_RULES | SCHEMA_COLUMN_RULES and not (has_group or cap is not None):
            raise ValueError(f"{prefix} group (or max_affected)")
        stripped_items.append(item)
        caps.append(cap)
    cleaned["accept"] = stripped_items
    return cleaned, caps


def unexpected_changes(
    storage: Any, live: dict[str, list], files: Iterable[Path], live_keys: dict[str, list[str]]
) -> list[str]:
    """What each new file lost or changed against the live one, whose address is in `live`."""
    expected = json.loads(EXPECTED.read_text())
    if not isinstance(expected, dict):
        return [f"{EXPECTED.name}: must be a JSON object"]
    file_list = list(files)
    file_stems = {file.stem for file in file_list}
    lines = [
        f"{name}: orphan entry in {EXPECTED.name} (table is not being updated or is not live)"
        for name in sorted(set(expected) - (file_stems & set(live)))
    ]
    with tempfile.TemporaryDirectory() as folder:
        for file in file_list:
            if file.stem not in live:
                print(f"{file.stem} is a new table with {pq.read_metadata(file).num_rows:,} rows.")
                continue
            old = Path(folder) / file.name
            old.write_bytes(storage.get_bytes(live[file.stem][0]["remote_key"]))
            old_names, new_names = pq.read_schema(old).names, pq.read_schema(file).names
            names = [n for n in old_names if n in new_names]
            groups = [name for name in names if name.lower() in GROUPS]
            # Without a key, a table gets only the group checks.
            keys = (
                [c["name"] for c in contract_columns(file.stem) if c.get("primaryKey")]
                if file.stem in CONTRACTS
                else live_keys.get(file.stem, [])
            )
            new, migrated_key = file, not set(keys) <= set(names)
            if migrated_key:
                # The live file has another key. Check groups on unfiltered rows first, then compare
                # surviving keyed rows row-by-row if the old key columns are still present.
                keys = live_keys.get(file.stem, [])
                missing_old_keys = [name for name in keys if name not in new_names]
                if missing_old_keys:
                    lines.append(
                        f"{file.stem}: removed old key columns {missing_old_keys}; cannot migrate comparison"
                    )
                    keys = []
                else:
                    rows = pq.read_table(file)
                    for name in keys:
                        rows = rows.filter(pc.is_valid(rows[name]))
                    new = Path(folder) / f"new-{file.name}"
                    pq.write_table(rows, new)
            reasons, caps = None, []
            if file.stem in expected:
                if not isinstance(raw_reasons := expected[file.stem], dict):
                    lines.append(f"{file.stem}: expected_changes entry must be a JSON object")
                    continue
                # A reason was written next to one new file. After any later change it is read again.
                reasons, digest = dict(raw_reasons), sha256(file.read_bytes()).hexdigest()
                if reasons.pop("file", None) != digest:
                    lines.append(f"{file.stem}: its reasons are not for this new file, {digest}")
                try:
                    reasons, caps = _validate_acceptance_caps(file.stem, reasons)
                except (TypeError, ValueError) as error:
                    lines.append(str(error))
                    continue
            found = compare_tables(old, new, groups=groups, keys=keys, acceptances=reasons)
            if migrated_key:
                unfiltered = compare_tables(old, file, groups=groups, keys=(), acceptances=None)
                if unfiltered.findings:
                    lines.append(
                        f"{file.stem}, unfiltered group changes against {unfiltered.base_sha256}:"
                    )
                    lines += [
                        f"  {line['code']}: {line['message']}"
                        for line in comparison_diagnostics(unfiltered, file)
                    ]
            if found.accepted:
                # A reason covers a column and a state, not a number, so say how much it covers.
                covered = Counter(reason.reason for _, reason in found.accepted)
                print(f"{file.stem}, changes that have a reason:")
                print(*(f"  {n}: {reason}" for reason, n in covered.most_common()), sep="\n")
                if reasons is not None:
                    raw_accept = reasons.get("accept", [])
                    for idx, cap in enumerate(caps):
                        if cap is not None and idx < len(raw_accept):
                            spec = raw_accept[idx]
                            hits = sum(
                                1
                                for _, matched in found.accepted
                                if matched.rule == spec.get("rule")
                                and matched.reason == spec.get("reason")
                                and matched.column == spec.get("column")
                                and dict(matched.group) == dict(spec.get("group", {}))
                            )
                            if hits > cap:
                                lines.append(
                                    f"{file.stem}: acceptance ({spec.get('reason')}) covered "
                                    f"{hits} findings, exceeding max_affected={cap}"
                                )
            diagnostics = comparison_diagnostics(found, file)
            if found.findings or found.acceptances_expired or found.unused:
                lines.append(f"{file.stem}, against the live file {found.base_sha256}:")
                lines += [f"  {line['code']}: {line['message']}" for line in diagnostics]
    return lines


def old_sources(members: Iterable[list[dict]], read: dict[str, str]) -> list[str]:
    """What was made from another version of a table than the release has.

    `read` holds the checksum of each published file that the answer tables were built from.
    """
    all_members = [member for group in members for member in group]
    by_rel = {
        f"{Path(member['url']).parent.name}/{Path(member['url']).name}": member
        for member in all_members
    }
    name_counts = Counter(Path(member["url"]).name for member in all_members)
    released = {
        Path(member["url"]).name: member
        for member in all_members
        if name_counts[Path(member["url"]).name] == 1
    }
    lines: list[str] = []
    for key, digest in sorted(read.items()):
        if key in by_rel:
            if digest != by_rel[key]["sha256"]:
                lines.append(f"the answer tables: {key} {digest}, not {by_rel[key]['sha256']}")
        elif name_counts[key] > 1:
            lines.append(
                f"the answer tables: {key} matches multiple released tables; qualify with parent folder"
            )
        elif key in released and digest != released[key]["sha256"]:
            lines.append(f"the answer tables: {key} {digest}, not {released[key]['sha256']}")
        elif (
            "/" in key
            and (base := Path(key).name) in released
            and digest != released[base]["sha256"]
        ):
            lines.append(f"the answer tables: {key} {digest}, not {released[base]['sha256']}")
    for path in sorted((ROOT / "sources").glob("*.json")):
        for server in json.loads(path.read_text()).get("servers", []):
            address = server.get("location", "")
            read_cfg = next(
                (
                    prop["value"]
                    for prop in server.get("customProperties", [])
                    if prop.get("vendor") == "ddk" and prop.get("property") == "read"
                ),
                {},
            )
            if (
                Path(address).stem in CONTRACTS
                and "/data/objects/" not in address
                and read_cfg.get("sha256")
            ):
                continue  # an explicitly sha256-pinned pre-correction raw copy of a table built here
            rel_key = f"{Path(address).parent.name}/{Path(address).name}"
            if rel_key in by_rel:
                current = by_rel[rel_key]["url"]
            elif name_counts[Path(address).name] > 1:
                lines.append(f"{path.name}: {address} matches multiple released tables")
                continue
            else:
                current = released.get(Path(address).name, {"url": address})["url"]
            if address.startswith(f"{SITE}/") and current != address:
                lines.append(f"{path.name}: {address}, not {current}")
    return lines


def survey_inputs_digest(survey: Path) -> str:
    """Hash the survey file's SHA-256 together with all local survey rules, assets, and contracts."""
    return _survey_inputs_digest(sha256(survey.read_bytes()).hexdigest(), ROOT)


def unchecked_survey(survey: Path, data: Path) -> list[str]:
    """What is missing from a run of the survey rules on this survey file.

    `ddk run` leaves tables in `data` only when every rule passes.
    """
    record = data / f"{SURVEY_FILES[survey.stem]}.downloads.json"
    read = json.loads(record.read_text()) if record.is_file() else []
    if not isinstance(read, list):
        return [f"the last run read another {survey.name}"]
    survey_sha = sha256(survey.read_bytes()).hexdigest()
    matching = [f for f in read if isinstance(f, dict) and f.get("sha256") == survey_sha]
    if not matching:
        return [f"the last run read another {survey.name}"]
    expected_inputs = survey_inputs_digest(survey)
    sidecar = data / f"{SURVEY_FILES[survey.stem]}.inputs.sha256"
    recorded_inputs = (
        sidecar.read_text().strip()
        if sidecar.is_file()
        else next((f.get("inputs_sha256") for f in matching if "inputs_sha256" in f), None)
    )
    if recorded_inputs != expected_inputs:
        msg = f"the survey rules or assets changed since the last run on {survey.name}"
        return [f"{msg} (expected inputs digest {expected_inputs[:12]})"]
    issues = []
    failed_dir = data.parent / "failed"
    if failed_dir.is_dir() and any(failed_dir.iterdir()):
        issues.append(f"previous survey run left failed tables in {failed_dir.name}/")
    record_mtime_ns = record.stat().st_mtime_ns
    names = [path.stem for path in (ROOT / "sources").glob("survey_*.json")] + ["split_cities"]
    for name in sorted(names):
        table = data / f"{name}.parquet"
        if not table.is_file():
            issues.append(f"{name} was not built from it")
        elif table.stat().st_mtime_ns < record_mtime_ns:
            issues.append(f"{name} is older than {record.name} (stale parquet from an earlier run)")
    return issues


class Rehearsal(LocalFilesystemStorageAdapter):
    """The live storage as everyone sees it, with every change kept in a folder here instead."""

    thread_safe = True

    def _here(self, key: str) -> bool:
        return self._resolve(key).is_file()

    def get_bytes(self, key: str, **options: Any) -> bytes:
        return (super() if self._here(key) else ONLINE).get_bytes(key, **options)

    def head_object(self, key: str) -> dict[str, Any]:
        return (super() if self._here(key) else ONLINE).head_object(key)

    def put_bytes(self, key: str, data: bytes, **options: Any) -> dict[str, Any]:
        if not self._here(key):
            try:
                live = ONLINE.head_object(key)
            except CatalogError as error:
                if error.code != "CATALOG-OBJECT-MISSING":
                    raise
            else:
                if options.get("if_none_match") or options.get("if_match") != live["etag"]:
                    raise CatalogError("CATALOG-REMOTE-CONFLICT", f"{key} is already online")
                options.pop("if_match")
        return super().put_bytes(key, data, **options)


def live_storage() -> R2S3StorageAdapter:
    return R2S3StorageAdapter(
        bucket=BUCKET,
        endpoint_url=os.environ["R2_ENDPOINT"],
        access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        timeout_seconds=120,
    )


def reader(storage: Any) -> Callable:
    """Read files back from the rehearsal, or as any visitor would, without a key."""
    source = storage if isinstance(storage, Rehearsal) else ONLINE

    def fetch(key: str) -> tuple[bytes, str | None]:
        return source.get_bytes(key), source.head_object(key).get("etag")

    fetch.head_object = source.head_object
    fetch.thread_safe = True
    return fetch


def put_once(storage: Any, key: str, data: bytes, content_type: str) -> None:
    """Add a file that never changes. A file that is already there must be the same."""
    try:
        storage.put_bytes(key, data, content_type=content_type, if_none_match=True)
    except CatalogError as error:
        if error.code != "CATALOG-REMOTE-CONFLICT" or storage.get_bytes(key) != data:
            raise


def publish(storage: Any, folder: Path, output: Path, carried: Iterable[Path] = ()) -> str:
    """Make a release from the live one, the tables in `folder` and the corrected files `carried`.

    It checks and uploads its own copy of the files, so a build that runs meanwhile changes nothing.
    """
    if absent := [name for name in CONTRACTS if not (folder / f"{name}.parquet").exists()]:
        raise FileNotFoundError(f"not built yet: {', '.join(absent)}")
    with tempfile.TemporaryDirectory() as copies:
        tables, others = Path(copies) / "tables", Path(copies) / "others"
        tables.mkdir()
        others.mkdir()
        for name in CONTRACTS:
            shutil.copy(folder / f"{name}.parquet", tables)
        record = folder / FINISHED
        made = json.loads(record.read_text()) if record.exists() else {}
        read = made.pop("read", {})
        made.pop("built", None)
        if made != finished(tables):
            sys.exit(
                "Nothing was published. These tables aren't from a finished build of this version. "
                "Run answers.py without --allow-missing."
            )
        files = [Path(shutil.copy(file, others)) for file in carried]
        for file in files:
            if file.stem in SURVEY_FILES and (found := unchecked_survey(file, SURVEY_RUN)):
                sys.exit(
                    "\n".join(["Nothing was published. Run the survey rules on this file:", *found])
                )
        return publish_copies(storage, tables, output, files, read)


def publish_copies(
    storage: Any, folder: Path, output: Path, carried: Iterable[Path], read: dict[str, str]
) -> str:
    pointer = storage.get_bytes(POINTER)
    live = json.loads(pointer)
    manifest, catalog = release(storage, live["release_id"])
    descriptor = live_descriptor(manifest, catalog)
    before = {t["contract_object"]: t["members"] for t in descriptor["tables"]}
    keys = live_keys(descriptor)
    add_tables(descriptor, catalog["concepts"], SETTINGS["added"])
    new = replace_tables(descriptor, folder) | replace_carried(descriptor, carried)
    follow_keys(descriptor)
    if found := old_sources((table["members"] for table in descriptor["tables"]), read):
        sys.exit(
            "\n".join(["Nothing was published. These read another version of a table:", *found])
        )
    if found := wrong_rows(folder):
        sys.exit("\n".join(["Nothing was published. These rows look wrong:", *found]))
    if found := unexpected_changes(storage, before, new.values(), keys):
        advice = f"Correct each one, or give its reason in {EXPECTED.name}."
        sys.exit(
            "\n".join(["Nothing was published. These changes have no reason:", *found, advice])
        )
    add_links(descriptor, SETTINGS["linked"])
    retire_tables(descriptor, SETTINGS["retired"])
    with_concepts(descriptor["tables"], catalog["concepts"])
    wording = json.loads((ROOT / "wording.json").read_text())
    add_wording(descriptor["tables"], wording)
    add_sources(descriptor, wording, json.loads((ROOT / "publishers.json").read_text()))
    drop_placeholders(descriptor["tables"])
    describe_columns(descriptor["tables"], json.loads((ROOT / "columns.json").read_text()))
    use_plain_words(descriptor["tables"], json.loads((ROOT / "plain_words.json").read_text()))
    shutil.rmtree(output, ignore_errors=True)
    bundle = build_external_generation_bundle(
        descriptor=descriptor,
        destination=RemoteDestination(**DESTINATION),
        output_dir=output,
        storage=storage,
        expected_prior_release_id=live["release_id"],
        federation_url=live["federation"]["url"],
        verify_schema_parity=False,  # verified locally below before uploading any Parquet to R2
    )
    tables_by_key = {
        member["remote_key"]: table
        for table in descriptor["tables"]
        for member in table["members"]
        if member.get("remote_key") in new
    }
    for key, file in new.items():
        table = tables_by_key[key]
        verify_parquet_schema_parity(
            file, table["contract"], table_name=table["table_name"], check_order=True
        )
    for key, file in new.items():
        put_once(storage, key, file.read_bytes(), "application/vnd.apache.parquet")
    put_once(storage, saved_pointer(live["release_id"]), pointer, "application/json")
    publish_and_verify_remote_publication(
        bundle,
        storage=storage,
        expected_prior_release_id=live["release_id"],
        anonymous_fetch=reader(storage),
    )
    print(f"{len(new)} new files. Release {bundle.release_id} replaces {live['release_id']}.")
    return live["release_id"]


def saved_pointer(release_id: str) -> str:
    return f"{POINTER.removesuffix('current.json')}pointers/{release_id}.json"


def _read_pointer_with_etag(storage: Any) -> tuple[bytes, str]:
    """Read POINTER bytes bound to a matching ETag, retrying if a concurrent flip occurred."""
    for _ in range(3):
        etag_before = storage.head_object(POINTER)["etag"]
        payload = storage.get_bytes(POINTER)
        etag_after = storage.head_object(POINTER)["etag"]
        if etag_before == etag_after:
            return payload, etag_after
    raise CatalogError("CATALOG-REMOTE-CONFLICT", f"{POINTER} changed concurrently during read")


def restore(storage: Any, release_id: str) -> None:
    """Make an earlier release live again, after checking that all its files are still online."""
    pointer = storage.get_bytes(saved_pointer(release_id))
    replaced, live = _read_pointer_with_etag(storage)
    fetch = reader(storage)
    checks = {"expected_release_id": release_id, "verify_member_head": True}
    destination = RemoteDestination(**DESTINATION).to_payload()
    verify_http_consumer_readback(fetch, destination, staged_pointer_bytes=pointer, **checks)
    put_once(
        storage, saved_pointer(json.loads(replaced)["release_id"]), replaced, "application/json"
    )
    storage.put_bytes(POINTER, pointer, content_type="application/json", if_match=live)
    verify_http_consumer_readback(fetch, destination, **checks)
    print(f"Release {release_id} is live again.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--folder", type=Path, default=ROOT / "out" / "answers")
    parser.add_argument(
        "--replace",
        type=Path,
        nargs="+",
        default=[],
        metavar="FILE",
        help="corrected files of tables made elsewhere, each named after its table",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--publish", action="store_true")
    action.add_argument("--restore", metavar="RELEASE")
    args = parser.parse_args()
    if args.restore:
        restore(live_storage(), args.restore)
    elif args.publish:
        publish(live_storage(), args.folder, ROOT / "out" / "release", args.replace)
    else:
        rehearsal = ROOT / "out" / "rehearsal"
        shutil.rmtree(rehearsal, ignore_errors=True)
        storage = Rehearsal(rehearsal)
        before = publish(storage, args.folder, ROOT / "out" / "release", args.replace)
        new = storage.get_bytes(POINTER)
        restore(storage, before)
        storage._resolve(POINTER).write_bytes(new)
        print(f"Rehearsal only. Nothing online changed; the release is in {rehearsal}.")


if __name__ == "__main__":
    main()
