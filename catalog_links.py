"""How the tables of a release connect: what a column means, and which tables link to each other.

`publish.py` runs this on the descriptor of a release. The settings are in `catalog.json`:

- `concepts` names the one meaning to keep where the catalog has several for the same thing.
- `linked` lists the links to add between tables that are already published.
- `peers` lists the links to tables in other catalogs. DDK checks each one against a copy of that
  catalog, so a release reads the copy that is live and names it by its checksum.
"""

from collections.abc import Callable, Iterable
from pathlib import Path

from ddk.federation_refresh import _resolve as save_catalog
from ddk.federation_refresh import read_public


def merge_concepts(concepts: list[dict], kept: dict[str, dict]) -> None:
    """Give columns that mean the same thing one meaning, where the catalog has several for it.

    `also` names a column of each table where a release adds one. The live catalog keeps what a release
    did, so the next one has nothing left to do.
    """
    for name, entry in kept.items():
        names = {name, *entry["replaces"]}
        found = [concept for concept in concepts if concept["concept"] in names]
        if len({concept["conceptKind"] for concept in found}) > 1:
            raise ValueError(f"{name} can't replace a concept of another kind")
        if not found:
            continue
        fields = [field for concept in found for field in concept["fields"]]
        for table, column in entry.get("also", {}).items():
            field = {"dataset": table.replace("_", "-"), "path": [{"field": column}]}
            fields += [field] if field not in fields else []
        found[0]["fields"] = fields
        found[0] |= {"concept": name, "description": entry["description"]}
        concepts[:] = [c for c in concepts if c["concept"] not in names or c is found[0]]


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


def link_id(descriptor: dict, source: str, target: str, column: str) -> str:
    prefix = descriptor["project_id"].removesuffix(":project")
    return f"{prefix}:relationship:{source}-to-{target}-{column.replace('_', '-').lower()}"


def link(name: str, cardinality: str, meaning: str, source: dict, target: dict) -> dict:
    """A link between equal values. An empty value is no value, and a value may have no match."""
    return {
        "id": name,
        "cardinality": cardinality,
        "match": "equal",
        "meaning": meaning,
        "nulls": "skip",
        "resolution": "unresolved_allowed",
        "scope": "version_pair",
        "source": source,
        "target": target,
    }


def column_of(table: str, column: str) -> dict:
    return {"dataset": table, "paths": [[{"field": column}]]}


def table_aliases(descriptor: dict) -> dict[str, str]:
    return {table["contract_object"]: table["table_name"] for table in descriptor["tables"]}


def add_links(descriptor: dict, links: Iterable[dict[str, str]]) -> None:
    """Link tables that the catalog already has. The next release carries each link over as it is."""
    aliases = table_aliases(descriptor)
    known = {item["id"] for item in descriptor["relationships"]}
    for item in links:
        source, target = aliases[item["table"]], aliases[item["to"]]
        name = link_id(descriptor, source, target, item["column"])
        if name in known:
            continue
        ends = column_of(source, item["column"]), column_of(target, item["to_column"])
        descriptor["relationships"].append(link(name, item["cardinality"], item["meaning"], *ends))


def add_peer_links(descriptor: dict, peers: dict[str, dict], pins: dict[str, dict]) -> None:
    """Link tables to other catalogs, for the copies in `pins`. Each release makes the links in `peers` again.

    A link that it doesn't make stays as it is, such as one by the tax number of whoever got a grant.
    """
    aliases, links = table_aliases(descriptor), []
    for peer, settings in peers.items():
        for item in settings["links"]:
            source = aliases[item["table"]]
            name = link_id(descriptor, source, f"{peer}-{item['to']}", item["column"])
            only = [{"field": field, "equals": value} for field, value in item["when"].items()]
            target = {"catalog": peer, **column_of(item["to"], item["to_column"])}
            ends = column_of(source, item["column"]), target | {"when": {"all": only}}
            links.append(
                link(name, "many_to_one", item["meaning"], *ends)
                | {"unresolvedReason": "scope_boundary"}
            )
    made = {item["id"] for item in links}
    kept = [item for item in descriptor["relationships"] if item["id"] not in made]
    for item in kept:
        peer = item["target"].get("catalog")
        if peer and peer not in pins:
            raise ValueError(
                f"{item['id']} leads to the catalog {peer}. List it under `peers` in catalog.json, so that a release "
                "reads the copy that is live."
            )
    descriptor["relationships"] = kept + links
    descriptor["imports"] = pins


def read_peers(
    peers: dict[str, dict], folder: Path, fetch: Callable[[str], bytes] = read_public
) -> tuple[dict[str, dict], dict[str, Path]]:
    """Save a checked copy of each other catalog in `folder`. Returns their checksums and folders."""
    pins, folders = {}, {}
    for name, peer in peers.items():
        folders[name] = folder / name
        folders[name].mkdir(parents=True)
        place = {key: peer[key] for key in ("id", "current")}
        saved = save_catalog(place, fetch(peer["current"]), folders[name], fetch)
        pins[name] = {
            "id": peer["id"],
            "audience": "public",
            "lockSha256": saved["lockSha256"],
        }
    return pins, folders


def unlinked_tables(descriptor: dict) -> list[str]:
    """Tables that no link reaches. The graph of all our catalogs leaves these out without a word."""
    linked = {
        end["dataset"]
        for item in descriptor["relationships"]
        for end in (item["source"], item["target"])
        if "catalog" not in end
    }
    return sorted(
        table["table_name"] for table in descriptor["tables"] if table["table_name"] not in linked
    )


def connect_tables(descriptor: dict, settings: dict, pins: dict[str, dict]) -> list[str]:
    """Make all the links of a release, and return the tables that none of them reaches.

    The order matters: a table may have no other link than one to another catalog.
    """
    add_links(descriptor, settings["linked"])
    add_peer_links(descriptor, settings["peers"], pins)
    return unlinked_tables(descriptor)
