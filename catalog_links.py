"""How the tables of a release connect: what a column means, and which tables link to each other.

`publish.py` runs this on the descriptor of a release. The settings are in `catalog.json`:

- `concepts` names the one meaning to keep where the catalog has several for the same thing.
- `linked` lists the links to add between tables that are already published.
- `peers` lists the links to tables in other catalogs. DDK checks each one against a copy of that
  catalog, so a release reads the copy that is live and names it by its checksum.
"""

from collections.abc import Callable, Iterable, Mapping
from itertools import chain
import json
from pathlib import Path
from urllib.parse import quote

from ddk.federation_refresh import _resolve as save_catalog
from ddk.federation_refresh import read_public


def merge_concepts(concepts: list[dict], kept: dict[str, dict]) -> None:
    """Give columns that mean the same thing one meaning, and add explicitly typed concepts.

    `also` names a column of each table where a release adds one. The live catalog keeps what a release
    did, so the next one has nothing left to do.
    """
    for name, entry in kept.items():
        names = {name, *entry.get("replaces", [])}
        found = [concept for concept in concepts if concept["concept"] in names]
        kinds = {concept["conceptKind"] for concept in found}
        if "conceptKind" in entry:
            kind = entry["conceptKind"]
            if kind not in ("identifier", "attribute"):
                raise ValueError(f"{name}: conceptKind must be identifier or attribute")
            kinds.add(kind)
        if len(kinds) > 1:
            raise ValueError(f"{name} can't replace a concept of another kind")
        if not kinds:
            continue

        [kind] = kinds
        merged = (
            min(found, key=lambda c: (c["concept"] != name, c["concept"]))
            if found
            else {"conceptKind": kind}
        )
        fields = [field for concept in found for field in concept["fields"]]
        for table, column in entry.get("also", {}).items():
            field = {"dataset": table.replace("_", "-"), "path": [{"field": column}]}
            if field not in fields:
                fields.append(field)
        merged.update(concept=name, fields=fields)
        if "conceptDescription" in entry:
            merged["description"] = entry["conceptDescription"]
        elif "description" in entry:
            merged["description"] = entry["description"]
        for key in ("exactMatch", "closeMatch"):
            if key in entry:
                merged[key] = entry[key]
            elif len(found) > 1:
                matches = set()
                for concept in found:
                    values = concept.get(key) or ()
                    matches.update((values,) if isinstance(values, str) else values)
                if matches:
                    merged[key] = sorted(matches)
        if "iriTemplate" in entry:
            merged["iriTemplate"] = entry["iriTemplate"]
        if found:
            concepts[:] = [c for c in concepts if c["concept"] not in names or c is merged]
        else:
            concepts.append(merged)


def with_concepts(tables: list[dict], concepts: list[dict]) -> None:
    """Attach the shared meaning and vocabulary mappings to each column.

    DDK 0.3.4 reads identifier templates in local catalogs. Its public disclosure policy
    requires literal URIs, so public settings need to omit templates on that pin.
    """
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
            "exactMatch": concept.get("exactMatch"),
            "closeMatch": concept.get("closeMatch"),
        }
        template = concept.get("iriTemplate")
        if (
            concept["conceptKind"] == "identifier"
            and isinstance(template, str)
            and "{value}" in template
        ):
            links["iriTemplate"] = template
        for field in concept["fields"]:
            if "catalog" in field:
                continue
            [name] = [step["field"] for step in field["path"]]
            if column := columns.get((field["dataset"], name)):
                column["customProperties"] = [
                    {"vendor": "ddk", "property": key, "value": value}
                    for key, value in links.items()
                    if value
                ]


def link_id(
    descriptor: dict, source: str, target: str, column: str | tuple[list[str], list[str]]
) -> str:
    prefix = descriptor["project_id"].removesuffix(":project")
    if isinstance(column, str):
        return f"{prefix}:relationship:{source}-to-{target}-{column.replace('_', '-').lower()}"
    # Preserve case and field boundaries on both sides, even for names containing commas.
    left, right = (",".join(quote(name, safe="") for name in fields) for fields in column)
    return f"{prefix}:relationship:{source}:{target}:{left}:{right}"


CARDINALITIES = frozenset({"one_to_one", "one_to_many", "many_to_one", "many_to_many", "unknown"})


def link(name: str, cardinality: str, meaning: str, source: dict, target: dict) -> dict:
    """A link between equal values. An empty value is no value, and a value may have no match."""
    if cardinality not in CARDINALITIES:
        raise ValueError(f"{name}: invalid cardinality {cardinality!r}")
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
    return columns_of(table, [column])


def columns_of(table: str, columns: list[str]) -> dict:
    return {"dataset": table, "paths": [[{"field": column}] for column in columns]}


def link_columns(item: dict) -> tuple[list[str], list[str]]:
    """Read exactly one pair of keys, keeping columns in the order in which they match."""
    where = f"{item['table']} to {item['to']}"
    if item.keys() & {"column", "to_column"}:
        if item.keys() & {"columns", "to_columns"}:
            raise ValueError(f"{where}: cannot mix column/to_column with columns/to_columns")
        left, right = [item.get("column")], [item.get("to_column")]
    else:
        left, right = item.get("columns"), item.get("to_columns")
        if not all(isinstance(key, list) and key for key in (left, right)):
            raise ValueError(f"{where}: columns and to_columns must be non-empty lists")
        if len(left) != len(right):
            raise ValueError(f"{where}: columns and to_columns must have the same length")
        if len(left) < 2:
            raise ValueError(
                f"{where}: composite keys need at least two columns. Use column/to_column for one."
            )
    for field, key in (("columns", left), ("to_columns", right)):
        if not all(isinstance(name, str) and bool(name) and name == name.strip() for name in key):
            raise ValueError(
                f"{where}: each column name must be a non-empty string "
                "without leading or trailing whitespace"
            )
        if len(set(key)) != len(key):
            raise ValueError(f"{where}: duplicate column names in {field}")
    return left, right


def table_aliases(descriptor: dict) -> dict[str, str]:
    return {table["contract_object"]: table["table_name"] for table in descriptor["tables"]}


def link_guard(guard: object, where: str) -> dict:
    """Use one condition directly or require all conditions in the declared order."""
    if not isinstance(guard, Mapping) or not guard:
        raise ValueError(f"{where} must be a non-empty mapping of field names to values")
    clauses = []
    for field, value in guard.items():
        if not isinstance(field, str) or not field or field != field.strip():
            raise ValueError(
                f"{where}: field names must be non-empty strings without surrounding whitespace"
            )
        if not isinstance(value, (str, int, bool)):
            # Treat malformed configuration as a value error throughout this parser.
            raise ValueError(  # noqa: TRY004
                f"{where}: {field!r} needs a string, integer or boolean value"
            )
        clauses.append({"field": field, "equals": value})
    return clauses[0] if len(clauses) == 1 else {"all": clauses}


def check_local_link_guards(relationships: Iterable[dict]) -> None:
    """Reject a qualified link if an unconditional link connects the same ordered keys."""
    seen: dict[str, tuple[str, bool]] = {}
    for relationship in relationships:
        ends = relationship["source"], relationship["target"]
        if any("catalog" in end or "external" in end for end in ends):
            continue
        pair = json.dumps([(end["dataset"], end["paths"]) for end in ends], sort_keys=True)
        guarded = any(end.get("when") for end in ends)
        if pair in seen:
            other_id, other_guarded = seen[pair]
            if guarded != other_guarded:
                raise ValueError(
                    f"{other_id} and {relationship['id']} have the same endpoints. "
                    "An unguarded relationship would bypass the guarded one."
                )
        seen[pair] = relationship["id"], guarded


def add_links(descriptor: dict, links: Iterable[dict]) -> None:
    """Link tables already in the catalog. `when` guards the source and `to_when` the target."""
    aliases = table_aliases(descriptor)
    known = {item["id"]: item for item in descriptor["relationships"]}
    added = []
    for item in links:
        left, right = link_columns(item)
        source, target = aliases[item["table"]], aliases[item["to"]]
        name = link_id(descriptor, source, target, item.get("column", (left, right)))
        ends = columns_of(source, left), columns_of(target, right)
        for endpoint, key in zip(ends, ("when", "to_when"), strict=True):
            if key in item:
                endpoint["when"] = link_guard(item[key], f"{name} {key}")
        if name in known:
            existing = known[name]["source"], known[name]["target"]
            # Compare JSON values so a boolean condition cannot match an integer condition.
            if json.dumps(existing, sort_keys=True) != json.dumps(ends, sort_keys=True):
                raise ValueError(
                    f"{name} already links different columns or has different conditions"
                )
            continue
        known[name] = link(name, item["cardinality"], item["meaning"], *ends)
        added.append(known[name])
    check_local_link_guards(chain(descriptor["relationships"], added))
    if added:
        descriptor["relationships"].extend(added)


def add_peer_links(descriptor: dict, peers: dict[str, dict], pins: dict[str, dict]) -> None:
    """Rebuild configured links to pinned catalogs.

    Optional `source_when` guards the local source endpoint and `when` guards the peer target.
    A link that it doesn't make stays as it is, such as one by the tax number of whoever got a grant.
    """
    aliases, links, made = table_aliases(descriptor), [], set()
    for peer, settings in peers.items():
        for item in settings["links"]:
            left, right = link_columns(item)
            source = aliases[item["table"]]
            name = link_id(
                descriptor, source, f"{peer}-{item['to']}", item.get("column", (left, right))
            )
            source_end = columns_of(source, left)
            if "source_when" in item:
                source_end["when"] = link_guard(item["source_when"], f"{name} source_when")
            target = {"catalog": peer, **columns_of(item["to"], right)}
            if "when" in item:
                target["when"] = link_guard(item["when"], f"{name} target when")
            cardinality = item.get("cardinality", "many_to_one")
            built = link(name, cardinality, item["meaning"], source_end, target) | {
                "unresolvedReason": "scope_boundary"
            }
            if name in made:
                raise ValueError(f"{name}: duplicate peer relationship")
            links.append(built)
            made.add(name)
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


def remove_links(descriptor: dict, removed_ids: Iterable[str]) -> None:
    """Drop explicitly retired relationship IDs carried over from an earlier live release."""
    drop = set(removed_ids)
    if drop:
        descriptor["relationships"] = [
            item for item in descriptor["relationships"] if item["id"] not in drop
        ]


def unlinked_tables(
    descriptor: dict, *, exempt: Mapping[str, str] | Iterable[str] = ()
) -> list[str]:
    """Tables that no link reaches. The graph of all our catalogs leaves these out without a word."""
    exempt_names = set(exempt)
    exempt_names |= {name.replace("_", "-") for name in exempt_names}
    linked = {
        end["dataset"]
        for item in descriptor["relationships"]
        for end in (item["source"], item["target"])
        if "catalog" not in end
    }
    return sorted(
        table["table_name"]
        for table in descriptor["tables"]
        if table["table_name"] not in linked
        and table["table_name"] not in exempt_names
        and table.get("contract_object") not in exempt_names
    )


def _many_to_many_ids(descriptor: dict, guarded: set[str]) -> set[str]:
    """Find inherited or new links that multiply rows in a high-volume table."""
    return {
        item["id"]
        for item in descriptor["relationships"]
        if item.get("cardinality") == "many_to_many"
        and any(
            end.get("dataset") in guarded and "catalog" not in end and "external" not in end
            for end in (item["source"], item["target"])
        )
    }


def connect_tables(descriptor: dict, settings: dict, pins: dict[str, dict]) -> list[str]:
    """Make all the links of a release, and return the tables that none of them reaches.

    The order matters: a table may have no other link than one to another catalog.
    """
    removed = set(settings.get("removed_links", ()))
    guarded = {
        alias
        for name, alias in table_aliases(descriptor).items()
        if name in settings.get("no_many_to_many", ())
    }
    remove_links(descriptor, removed | _many_to_many_ids(descriptor, guarded))
    add_links(descriptor, settings["linked"])
    add_peer_links(descriptor, settings["peers"], pins)
    conflicts = removed & {item["id"] for item in descriptor["relationships"]}
    conflicts |= _many_to_many_ids(descriptor, guarded)
    if conflicts:
        raise ValueError(f"Retired or unsafe links are still configured: {sorted(conflicts)}")
    return unlinked_tables(descriptor, exempt=settings.get("unlinked_exempt", ()))
