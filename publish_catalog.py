"""Assemble public catalog metadata and address local Parquet files without writing storage."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import json
from pathlib import Path
import re

from ddk.catalog_access import CatalogError, _norm_etag
from ddk.catalog_query import compute_parquet_footer_sha256
from ddk.platform import ObjectStoragePort
from ddk.publication import _ObjectStorageRangeFile
import pyarrow as pa
import pyarrow.parquet as pq

from answers import CONTRACTS, ROOT, contract_columns, contract_path
from answers_io import file_sha256
from catalog_links import column_of, link, link_id, with_concepts
from publish_gates import _SUPPRESSION_FLAG_COLS, SURVEY_TABLES
from publisher_discovery import (
    ASSEMBLY,
    DISCOVERY,
    EARLIER_TECHNICAL,
    LONG_NOTE,
    TECHNICAL,
    apply_review,
    reviewed_discovery,
    technical_notes,
)

SETTINGS = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
SITE = SETTINGS["destination"]["properties"]["public_base_url"]
# The published tables that `ddk run` makes. They go out with the answers made from them.
REBUILT = (*SURVEY_TABLES, *SETTINGS["rebuilt"])
BOILERPLATE = "Verify Parquet Arrow schema parity"  # what eavs_clc wrote under "usage"
PLACEHOLDER = re.compile(r"\w+ column '[^']*' \(")  # such as "t column 'x' (x; unit/scale: count)."
UNIT = re.compile(r" \(unit/scale: [^()]*\)")
MAKER = {"name": "Civic Tech DC", "url": "https://github.com/civictechdc/dad_data"}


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
    member = (
        "remote_key",
        "url",
        "sha256",
        "footer_sha256",
        "size",
        "rows",
        "etag",
        "partition_values",
    )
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


def _looks_like_plain_limitations(limitations: str, plain_limits: str, record: dict) -> bool:
    """True when `limitations` matches current wording or prior non-technical plain cautions."""
    if not limitations or limitations == plain_limits:
        return True
    prior_plain = {
        c.get("details", "") if c.get("summary") == LONG_NOTE else c.get("summary", "")
        for c in record.get("cautions", [])
        if not c.get("summary", "").startswith((TECHNICAL, EARLIER_TECHNICAL))
    }
    lines = [line for line in limitations.splitlines() if line]
    return bool(lines) and all(line in prior_plain for line in lines)


def add_sources(
    descriptor: dict,
    wording: dict[str, dict],
    sources: dict[str, dict],
    *,
    replaced: Iterable[str] | None = None,
) -> None:
    """Give every table its plain warnings, its original publishers and their licenses.

    The contract's `limitations` hold one plain warning a line. The text for analysts that was there
    moves to `technicalNotes` in the table's discovery record.
    """
    discovery = descriptor["extensions"][DISCOVERY]
    records = {
        r["target"]["datasetId"]: r
        for r in discovery["records"]
        if r["target"].get("kind", "dataset") == "dataset"
    }
    replaced_names = None if replaced is None else set(replaced)
    for table in descriptor["tables"]:
        name, record = table["contract_object"], records[table["catalog_id"]]
        words, description = wording[name], table["contract"]["description"]
        # A table built here comes with its technical text each time, any other only the first time.
        # Unreplaced ones still carry last release's plain limitations in `description`.
        plain_limits = "\n".join(words["limitations"])
        current_limits = description.get("limitations", "")
        reloaded = name in REBUILT and (
            name in replaced_names
            if replaced_names is not None
            else not _looks_like_plain_limitations(current_limits, plain_limits, record)
        )
        if name in CONTRACTS or reloaded:
            record["technicalNotes"] = current_limits
        elif "terms" in discovery.get("defaults", {}):
            record["technicalNotes"] = technical_notes(record)
        else:
            record.setdefault("technicalNotes", current_limits)
        description["limitations"] = plain_limits
        record["cautions"] = [{"summary": warning} for warning in words["limitations"]]
        publishers = [sources["publishers"][key] for key in words["publishers"]]
        record["publishers"] = [
            publisher | {"license": sources["licenses"][publisher["license"]]}
            for publisher in publishers
        ]
        makers = "; ".join(publisher["name"].rstrip(".") for publisher in publishers)
        citation = f"{MAKER['name']}, Data and Democracy. {table['title']}. Made from: {makers}."
        if name in CONTRACTS or len(publishers) > 1:  # a table that we compiled
            record["license"] = own = sources["licenses"][sources["own"]]
            citation += f" License for our own work: {own['name']} ({own['url']})."
            citation += " Each source's own terms still apply to its data."
        record["citation"] = {"text": citation}


def ask_plainly(descriptor: dict, questions: dict[str, dict]) -> None:
    """Give the catalog's questions their words in `questions.json`, their tables' own names and us."""
    tables = {table["catalog_id"]: table for table in descriptor["tables"]}
    for guide in descriptor["extensions"]["urn:ddk:publisher:discovery"].get("guides", []):
        guide |= questions[guide["id"]] | {"author": MAKER}
        for asked in guide["links"]:
            if table := tables.get(asked["target"].get("datasetId")):
                asked |= {"label": table["title"], "purpose": table["description"]}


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


def use_plain_catalog(descriptor: dict, plain: dict[str, str]) -> None:
    """The same for the catalog's links between tables, the places in a table, and its groups of tables."""
    for joined in descriptor["relationships"]:
        if text := plain.get(joined.get("meaning", "")):
            joined["meaning"] = text
    for record in descriptor["extensions"][DISCOVERY]["records"]:
        coverage = record.get("coverage") or {}
        if text := plain.get(coverage.get("geography", "")):
            coverage["geography"] = text
    for group in descriptor["products"].values():
        for words in (group, group.get("description", {})):
            for part in words.keys() & {"name", "purpose", "limitations"}:
                words[part] = plain.get(words[part], words[part])


def add_texts(
    descriptor: dict,
    concepts: list[dict],
    *,
    root: Path = ROOT,
    settings: dict = SETTINGS,
    replaced: Iterable[str] | None = None,
) -> None:
    """Say what every table and column means, in the words that visitors read."""
    tables = descriptor["tables"]
    texts = {
        name: json.loads((root / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("wording", "publishers", "columns", "plain_words", "questions")
    }
    with_concepts(tables, concepts)
    add_wording(tables, texts["wording"])
    project = {"id": descriptor["project_id"], "version": descriptor["version"]}
    review = reviewed_discovery(root, project, settings["discovery_sha256"])
    discovery = descriptor["extensions"][DISCOVERY]
    previous = {
        r["target"]["datasetId"]: r.copy()
        for r in discovery["records"]
        if r["target"]["kind"] == "dataset"
    }
    add_sources(descriptor, texts["wording"], texts["publishers"], replaced=replaced)
    ask_plainly(descriptor, texts["questions"])
    descriptor["extensions"][DISCOVERY] = apply_review(discovery, review, previous)
    drop_placeholders(tables)
    describe_columns(tables, texts["columns"])
    use_plain_words(tables, texts["plain_words"])
    use_plain_catalog(descriptor, texts["plain_words"]["catalog"])


def replace_file(
    table: dict, file: Path, *, digests: dict[Path, str] | None = None
) -> dict[str, Path]:
    """Point a table at a new file. Returns the file by its address, or nothing if it is the same."""
    digest = digests[file] if digests is not None and file in digests else file_sha256(file)
    if digest == table["members"][0]["sha256"]:
        if not table["members"][0].get("footer_sha256"):
            table["members"][0]["footer_sha256"] = compute_parquet_footer_sha256(file)
        return {}
    key = f"data/objects/{digest}/{file.name}"
    table["members"] = [
        {
            "remote_key": key,
            "url": f"{SITE}/{key}",
            "sha256": digest,
            "footer_sha256": compute_parquet_footer_sha256(file),
            "size": file.stat().st_size,
            "rows": pq.read_metadata(file).num_rows,
        }
    ]
    return {key: file}


def strong_etag(storage: ObjectStoragePort, key: str) -> str:
    etag = storage.head_object(key).get("etag")
    if _norm_etag(etag) is None:
        raise CatalogError("CATALOG-REMOTE-INTEGRITY", f"{key} has no strong ETag")
    return etag


def backfill_carried_footers(descriptor: dict, storage: ObjectStoragePort) -> None:
    """Hash missing Parquet footers in place after replacements and retirements."""
    for table in descriptor["tables"]:
        for member in table["members"]:
            if member.get("footer_sha256"):
                continue
            key = member["remote_key"]
            # Pin all three ranges (header, trailer, metadata) to the same object version.
            etag = member.get("etag") or strong_etag(storage, key)
            with _ObjectStorageRangeFile(
                storage,
                key,
                expected_size=member["size"],
                expected_sha256=member["sha256"],
                expected_etag=etag,
            ) as reader:
                member["footer_sha256"] = compute_parquet_footer_sha256(reader, reader.size)


def _extend_carried_suppression_flags(table: dict, file: Path) -> None:
    """Allow trailing non-null boolean k>=11 flag columns on carried `--replace` files."""
    contract = table.get("contract")
    if not isinstance(contract, dict):
        return
    schemas = contract.get("schema")
    if not isinstance(schemas, list) or not schemas or not isinstance(schemas[0], dict):
        return
    schema = schemas[0]
    existing_props = list(schema.get("properties", ()))
    existing_names = [prop["name"] for prop in existing_props]
    fields = list(pq.read_schema(file))
    if [field.name for field in fields[: len(existing_names)]] != existing_names:
        raise ValueError(
            f"{file.stem}: carried replacement columns differ from contract "
            f"(expected prefix {existing_names}, got {[field.name for field in fields]})"
        )
    trailing = fields[len(existing_names) :]
    if not trailing:
        return
    existing_folded = {name.casefold() for name in existing_names}
    added = []
    for field in trailing:
        folded = field.name.casefold()
        if (
            folded in existing_folded
            or folded not in _SUPPRESSION_FLAG_COLS
            or not pa.types.is_boolean(field.type)
            or field.nullable
        ):
            raise ValueError(
                f"{file.stem}: disallowed carried column {field.name!r} "
                f"({field.type}, nullable={field.nullable}); only trailing non-nullable "
                "boolean k>=11 suppression flags are allowed"
            )
        existing_folded.add(folded)
        added.append(
            {
                "name": field.name,
                "logicalType": "boolean",
                "physicalType": "Boolean",
                "required": True,
            }
        )
    schema["properties"] = [*existing_props, *added]


def replace_carried(
    descriptor: dict, files: Iterable[Path], *, digests: dict[Path, str] | None = None
) -> dict[str, Path]:
    """Correct tables made elsewhere, and put in those that `ddk run` made.

    Each file is named after its table. One made elsewhere keeps its columns (except trailing
    non-nullable boolean k>=11 suppression flags), and one made here brings its own contract.
    """
    tables = {table["contract_object"]: table for table in descriptor["tables"]}
    new = {}
    for file in files:
        table = tables[file.stem]
        if file.stem in CONTRACTS or len(table["members"]) != 1:
            raise ValueError(f"{file.stem} can't be replaced by one file")
        if file.stem in REBUILT:
            describe(table, public_contract(file.stem))
        else:
            _extend_carried_suppression_flags(table, file)
        new |= replace_file(table, file, digests=digests)
    return new


def public_contract(name: str) -> dict:
    """The contract of a table, as the catalog shows it.

    The catalog has the shared definitions in place, so it needs no links. How `ddk run` reads a
    source is of no use to a reader of the table, and neither is a rule that compares two sources.
    """
    contract = json.loads(contract_path(name).read_text(encoding="utf-8"))
    schema = contract["schema"][0]
    schema["businessName"] = contract["name"]
    schema["properties"] = [
        {k: v for k, v in column.items() if k not in ("authoritativeDefinitions", "transformLogic")}
        for column in contract_columns(name)
    ]
    contract.pop("servers", None)
    if name not in CONTRACTS:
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


def describe(table: dict, contract: dict) -> None:
    """Describe a table that the catalog has already by this contract."""
    # Readers and products know the table by the contract it had, so its name stays.
    contract["id"], contract["version"] = table["contract"]["id"], table["contract"]["version"]
    contract["tags"] = table["contract"].get("tags", [])
    table |= described_by(contract)


def key_field(column: dict) -> dict:
    return {
        "path": [{"field": column["name"]}],
        "physicalType": column["physicalType"],
        "virtual": False,
    }


def _primary_key(columns: list[dict]) -> list[dict]:
    key = sorted((c for c in columns if c.get("primaryKey")), key=lambda c: c["primaryKeyPosition"])
    return [key_field(column) for column in key]


def key_fields(name: str) -> list[dict]:
    """The columns that identify a row in a table, from its contract."""
    return _primary_key(contract_columns(name))


def keys_of(name: str, *, columns: list[dict] | None = None) -> list[list[dict]]:
    """The table's primary key, then each other unique column."""
    if columns is None:
        columns = contract_columns(name)
    others = [c for c in columns if c.get("unique") and not c.get("primaryKey")]
    return [_primary_key(columns), *([key_field(column)] for column in others)]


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


def replace_tables(
    descriptor: dict,
    folder: Path,
    *,
    contracts: Iterable[str] = CONTRACTS,
    digests: dict[Path, str] | None = None,
) -> dict[str, Path]:
    """Put the tables in `folder` in the descriptor. Returns the new files by address."""
    tables = {table["contract_object"]: table for table in descriptor["tables"]}
    new = {}
    for name in contracts:
        table, file = tables[name], folder / f"{name}.parquet"
        describe(table, public_contract(name))
        new |= replace_file(table, file, digests=digests)
    return new


def add_tables(
    descriptor: dict,
    concepts: list[dict],
    added: dict[str, dict],
    *,
    load_contract: Callable[[str], dict] = public_contract,
) -> None:
    """Make room for the tables that the catalog doesn't have yet. Their files are put in later.

    What a contract can't say, such as how often a table changes, comes from the table it is `like`.
    The years and places never do: `state_coverage` takes them from the rows.
    """
    tables = {table["contract_object"]: table for table in descriptor["tables"]}
    records = descriptor["extensions"][DISCOVERY]["records"]
    topics = {topic["id"]: topic for record in records for topic in record.get("topics", [])}
    new = [name for name in added if name not in tables]
    for name, place in added.items():
        own = {"origin": place["origin"]} if "origin" in place else {}
        if name in tables:
            tables[name] |= own
            continue  # an earlier release added it
        like, alias = tables[place["like"]], name.replace("_", "-")
        contract = load_contract(name) | {"tags": place["topics"]}
        table = like | {
            "table_name": alias,
            "catalog_id": like["catalog_id"].removesuffix(like["table_name"]) + alias,
            "contract_object": name,
            "partition_keys": [],
            "members": [{"sha256": None}],
        }
        table |= described_by(contract) | own
        descriptor["tables"].append(table)
        tables[name] = table
        [record] = [r for r in records if r["target"].get("datasetId") == like["catalog_id"]]
        records.append(
            {"updateFrequency": record["updateFrequency"]}
            | {"target": {"datasetId": table["catalog_id"], "kind": "dataset"}}
            | {"topics": [topics[topic] for topic in place["topics"]]}
        )
        columns = contract["schema"][0]["properties"]
        names = {column["name"] for column in columns}
        [identity, *_] = [i for i in descriptor["identities"] if i["dataset"] == like["table_name"]]
        descriptor["identities"] += [
            identity | {"dataset": alias, "fields": fields}
            for fields in keys_of(name, columns=columns)
        ]
        for concept in concepts:  # a column means the same as in the table that it is like
            concept["fields"] += [
                field | {"dataset": alias}
                for field in concept["fields"]
                if field["dataset"] == like["table_name"] and field["path"][0]["field"] in names
            ]
    for name in new:  # a new table may link to another new one, or be made from it
        alias = tables[name]["table_name"]
        for column, target in added[name]["links"].items():
            to = tables[target]["table_name"]
            descriptor["relationships"].append(
                link(
                    link_id(descriptor, alias, to, column),
                    "many_to_one",
                    f"The row's match in the table {tables[target]['title']!r}.",
                    column_of(alias, column),
                    column_of(to, column),
                )
            )
        descriptor["derivations"] += [
            {"downstream": alias, "upstream": tables[source]["table_name"]}
            for source in added[name]["made_from"]
        ]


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
            if "catalog" not in end  # another catalog has columns of its own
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
    discovery = descriptor["extensions"][DISCOVERY]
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
