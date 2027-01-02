"""Say which places and years each table covers, from its own rows."""

from __future__ import annotations

from pathlib import Path

import pyarrow.compute as pc
import pyarrow.parquet as pq

from publisher_discovery import DISCOVERY

NAMED = 12  # up to this many places are named one by one


def _join(parts: list[str]) -> str:
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _places(found: set[str], states: list[dict]) -> str:
    """Such as "Maine and Utah", or "49 states (not Alaska) and the District of Columbia"."""
    here = [place for place in states if place["State_Abbr"] in found]
    if len(here) <= NAMED:
        return _join(sorted(place["state_full"] for place in here)) if here else ""
    mainland = [p for p in states if not p["is_territory"] and p["State_Abbr"] != "DC"]
    missing = [place["state_full"] for place in mainland if place not in here]
    territories = [place["state_full"] for place in here if place["is_territory"]]
    parts = [f"{len(mainland) - len(missing)} states"]
    if 0 < len(missing) <= 3:
        parts[0] += f" (not {_join(missing)})"
    if "DC" in found:
        parts.append("the District of Columbia")
    if territories:
        parts.append(territories[0] if len(territories) == 1 else f"{len(territories)} territories")
    return _join(parts)


def coverage_of(file: Path, states: list[dict]) -> dict:
    """The years and places that the rows name. Empty where a table has no such column."""
    columns = [name for name in ("Year", "State_Abbr") if name in pq.read_schema(file).names]
    rows = pq.read_table(file, columns=columns)
    coverage = {}
    if "State_Abbr" in columns and (
        places := _places(set(rows["State_Abbr"].unique().to_pylist()), states)
    ):
        coverage["geography"] = places
    if "Year" in columns:
        years = pc.min_max(rows["Year"]).as_py()
        if years["min"] is not None:
            coverage["period"] = {"start": f"{years['min']}-01-01", "end": f"{years['max']}-12-31"}
    return coverage


def state_coverage(descriptor: dict, files: dict[str, Path], added: dict[str, dict]) -> None:
    """Give the tables in `files` the years and places of their rows.

    `catalog.json` says what rows can't: a `coverage` of its own, or the table that a list `covers`.
    Such a list names only what was found. A place that isn't in it was looked at too.
    """
    by_id = {
        r["target"].get("datasetId"): r for r in descriptor["extensions"][DISCOVERY]["records"]
    }
    ids = {table["contract_object"]: table["catalog_id"] for table in descriptor["tables"]}
    states = pq.read_table(files["dim_state"]).to_pylist() if "dim_state" in files else []
    for name, file in files.items():
        record = by_id[ids[name]]
        if name in added:  # earlier releases copied its coverage from the table that it is `like`
            before, given = {}, added[name].get("coverage", {})
        else:
            before, given = record.get("coverage", {}), {}
        record["coverage"] = before | coverage_of(file, states) | given
    for name, place in added.items():
        if "covers" in place:
            by_id[ids[name]]["coverage"] = by_id[ids[place["covers"]]]["coverage"]
