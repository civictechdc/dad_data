"""Select record arrays for standalone and archived JSON and scan their nested fields.
Pure Python, with the shared intake privacy rules and no storage access.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
import json
from typing import Any

from r2_silver_intake.intake.archive_safety import MAX_TABLE_CELLS as MAX_TABLE_CELLS
from r2_silver_intake.intake.json_pii_scan import detect_json_pii_key_hits
from r2_silver_intake.intake.pii_policy import classify_pii_columns, normalize_policy_col_name

_TABULAR_WRAPPER_KEYS: tuple[str, ...] = (
    "results",
    "data",
    "items",
    "records",
    "rows",
    "features",
    "filings",
    "bills",
    "locations",
    "elections",
    "candidates",
    "entries",
    "objects",
    "values",
    "output",
    "history",
    "d",
    "feeds",
    "grants",
    "awards",
    "organizations",
    "sites",
    "dropboxes",
    "polling_places",
    "precincts",
    "counties",
    "states",
    "jurisdictions",
    "planning_region_index",
    "docs",
)

_NESTED_TABLES = (
    ("reportsData", "data"),
    ("data", "results"),
    ("data", "records"),
    ("data", "items"),
    ("data", "rows"),
    ("result", "records"),
    ("result", "resources"),
    ("result", "results"),
    ("response", "docs"),
    ("response", "results"),
)


def _named_tables(obj: dict[str, Any]) -> Iterator[Any]:
    """Yield candidates in tie-break order. BEA sometimes splits a table across blocks."""
    bea = obj.get("BEAAPI")
    if isinstance(bea, dict):
        results = bea.get("Results")
        blocks = results if isinstance(results, list) else [results]
        for name in ("Data", "ParamValue"):
            rows = []
            found = False
            for block in blocks:
                if isinstance(block, dict) and name in block:
                    value = block[name]
                    if isinstance(value, (dict, list)):
                        found = True
                        rows.extend(value if isinstance(value, list) else [value])
            if found:
                yield rows
    for outer, inner in _NESTED_TABLES:
        container = obj.get(outer)
        if isinstance(container, dict) and inner in container:
            yield container[inner]
    for key in _TABULAR_WRAPPER_KEYS:
        if key in obj:
            yield obj[key]


def select_wrapper_records(
    obj: dict[str, Any], *, drop_norm: frozenset[str] = frozenset(), depth: int = 0
) -> list[dict[str, Any]] | None:
    """Prefer rows with shared fields, then size, then the declared path order.

    Compare tables before looking inside a lone row. A metadata row can contain a
    long list of links without being the response's main table.
    """
    best = None
    best_score = (False, -1)
    for candidate in _named_tables(obj):
        values = _maybe_parse_json_cell(candidate)
        if not isinstance(values, list):
            continue
        rows = [row for row in values if isinstance(row, dict) and row]
        if values and not rows and any(v is not None and v != {} for v in values):
            continue
        shared = set(rows[0]) if rows else set()
        for row in rows:
            shared.intersection_update(row)
            if not shared:
                break
        score = (len(rows) > 1 and bool(shared), len(rows))
        if score > best_score:
            best_score, best = score, rows
    if best is None:
        return None
    if not best:
        # A table split across states can coexist with an empty named list.
        siblings = [
            v for k, v in obj.items() if k not in ("referencedYears", "metadata", "meta") and v
        ]
        if (
            any(isinstance(v, list) and any(isinstance(r, dict) and r for r in v) for v in siblings)
            or sum(isinstance(v, dict) for v in siblings) >= 2
            or any(
                isinstance(v, dict) and sum(isinstance(x, dict) for x in v.values()) >= 2
                for v in siblings
            )
        ):
            return None
        return []
    flat = _flatten_row_dicts(best, drop_norm=drop_norm)
    if len(flat) == 1:
        nested = _try_unwrap_singleton_row(flat, drop_norm=drop_norm, _depth=depth)
        if nested is not None:
            return nested[1]
    return flat


def _record_keys(rows: Iterable[dict[str, Any]]) -> list[str]:
    """Visit every nested object without sampling or queuing the whole table."""
    keys: dict[str, None] = {}
    for row in rows:
        stack: list[Any] = [row]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                for key in node:
                    keys[str(key)] = None
                node = node.values()
            stack.extend(v for v in node if isinstance(v, (dict, list)))
    return list(keys)


def _bill_for_scan(row: dict[str, Any]) -> dict[str, Any]:
    """Exclude only a public sponsor's own name fields from the scan, never from the data."""
    bill = row.get("bill")
    if not isinstance(bill, dict) or not isinstance(bill.get("sponsors"), list):
        return row
    sponsors = []
    for person in bill["sponsors"]:
        if isinstance(person, dict) and person.get("people_id"):
            person = {
                k: v
                for k, v in person.items()
                if k not in ("first_name", "middle_name", "last_name")
                or isinstance(v, (dict, list))
            }
        sponsors.append(person)
    return {**row, "bill": {**bill, "sponsors": sponsors}}


class JsonPiiError(ValueError):
    """A policy refusal with field names for the intake report and no record values."""

    def __init__(self, reason: str, columns: list[str]) -> None:
        self.reason = reason
        self.real_pii_cols = columns
        super().__init__(f"Refusing JSON records under PII policy: {reason}")


def pii_block_entry(
    r2_key: str,
    source_group: str,
    reason: str,
    real_pii_cols: Sequence[str],
) -> dict[str, Any]:
    """Build a uniform PII-refusal receipt entry without copying record values."""
    return {
        "r2_key": r2_key,
        "source_group": source_group,
        "reason": reason,
        "real_pii_cols": list(real_pii_cols),
    }


def assert_records_clean(rows: list[dict[str, Any]], *, legiscan: bool = False) -> None:
    """Apply the strict archive rules before any nested field becomes opaque text."""
    keys = _record_keys(map(_bill_for_scan, rows) if legiscan else rows)
    hits = detect_json_pii_key_hits(keys)
    if hits:
        raise JsonPiiError(f"pii_col_gate:{','.join(hits[:3])}", hits)


def structured_cell_drops(
    rows: list[dict[str, Any]], *, source_r2_key: str, source_group: str, drop_norm: frozenset[str]
) -> frozenset[str]:
    """Keep top-level audit columns visible to Phase A, but scrub nested-only hits now."""
    keys = _record_keys(rows)
    if drop_norm:
        keys = [key for key in keys if normalize_policy_col_name(key) not in drop_norm]
    policy = classify_pii_columns(
        keys, r2_key=source_r2_key, source_group=source_group, enforce_license_gate=False
    )
    if not policy["admissible"]:
        raise JsonPiiError(policy["reason"], policy["real_pii_cols"])
    return drop_norm.union(normalize_policy_col_name(key) for key in policy["drop_cols"])


def _scrub_nested_drop_keys(value: Any, drop_norm: frozenset[str]) -> Any:
    if not drop_norm:
        return value
    if isinstance(value, dict):
        return {
            k: _scrub_nested_drop_keys(v, drop_norm)
            for k, v in value.items()
            if normalize_policy_col_name(k) not in drop_norm
        }
    if isinstance(value, list):
        return [_scrub_nested_drop_keys(item, drop_norm) for item in value]
    return value


def _flatten_row_dicts(
    records: Sequence[dict[str, Any]],
    *,
    drop_norm: frozenset[str],
) -> list[dict[str, Any]]:
    """Unwrap Esri/JSON:API ``attributes`` dicts when rows are wrapper envelopes."""
    out: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if isinstance(rec.get("attributes"), dict) and set(rec.keys()).issubset(
            {"attributes", "geometry", "id", "type", "links", "relationships"}
        ):
            flat: dict[str, Any] = {}
            if "id" in rec:
                flat["id"] = rec["id"]
            if "type" in rec:
                flat["type"] = rec["type"]
            flat.update(rec["attributes"])
            if "relationships" in rec:
                flat["relationships"] = rec["relationships"]
            out.append(_scrub_nested_drop_keys(flat, drop_norm))
        else:
            out.append(_scrub_nested_drop_keys(rec, drop_norm))
    return out


def _maybe_parse_json_cell(val: Any) -> Any:
    """Decode JSON-encoded dict/list string values cleanly, leaving other values unchanged."""
    if not isinstance(val, str):
        return val
    stripped = val.strip()
    if len(stripped) < 2 or stripped[0] not in ("{", "["):
        return val
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return val


def _unwrap_nested_dict_to_rows(
    val: dict[str, Any],
    *,
    drop_norm: frozenset[str],
    _depth: int,
) -> list[dict[str, Any]] | None:
    """Unwrap a nested dict that is a map-of-records, dict-of-lists, or wrapper dict."""
    if not val or _depth >= 4:
        return None
    # 1. Map-of-records: {"SITE_1": {"name": ...}, "SITE_2": {"name": ...}}
    dict_vals = [(k, v) for k, v in val.items() if isinstance(v, dict) and v]
    if len(dict_vals) >= 2 and (len(dict_vals) / max(len(val), 1)) >= 0.6:
        first_keys = set(dict_vals[0][1].keys())
        overlap = sum(1 for _, v in dict_vals[1:12] if set(v.keys()) & first_keys)
        if overlap >= max(1, min(len(dict_vals) - 1, 11) // 2):
            return _flatten_row_dicts(
                [{"_record_key": str(k), **v} for k, v in dict_vals],
                drop_norm=drop_norm,
            )

    # 2. Homogeneous dict-of-list[dict] partitions: {"Kent": [{...}], "Sussex": [{...}]}
    list_entries: list[tuple[str, list[dict[str, Any]]]] = []
    for k, v in val.items():
        if isinstance(v, list) and v:
            dict_items = [r for r in v if isinstance(r, dict)]
            if dict_items and len(dict_items) >= len(v) // 2:
                list_entries.append((str(k), dict_items))
    if len(list_entries) >= 2:
        ref_keys = set(list_entries[0][1][0].keys())
        compat = [
            entry
            for entry in list_entries
            if ref_keys
            and (
                len(ref_keys & set(entry[1][0].keys()))
                / max(len(ref_keys | set(entry[1][0].keys())), 1)
            )
            >= 0.5
        ]
        if len(compat) >= 2:
            merged: list[dict[str, Any]] = []
            for part_k, items in compat:
                for rec in _flatten_row_dicts(items, drop_norm=drop_norm):
                    merged.append(
                        {"_partition_key": part_k, **rec} if "_partition_key" not in rec else rec
                    )
            if len(merged) >= 2:
                return merged

    # 3. Recursive wrapper dict (e.g. {"meta": ..., "payload": {"history": [...]}})
    rec = _try_unwrap_singleton_row([val], drop_norm=drop_norm, _depth=_depth + 1)
    if rec is not None and len(rec[1]) >= 2:
        return rec[1]
    return None


def _try_unwrap_singleton_row(
    flat_rows: list[dict[str, Any]],
    *,
    drop_norm: frozenset[str],
    _depth: int,
) -> tuple[list[str], list[dict[str, Any]]] | None:
    """Unwrap a 1-row wrapper dict by selecting its largest nested relational child table.

    Evaluates ALL candidate nested ``list[dict]``, array-of-arrays, map-of-records ``dict``,
    nested wrapper ``dict``, and JSON-stringified collection keys in ``only_row`` (never
    short-circuiting on ``_TABULAR_WRAPPER_KEYS`` order) and breaks ties by
    ``_TABULAR_WRAPPER_KEYS`` rank, then dict order. Attaches scalar parent fields onto each
    child row (prefixing ``parent_`` on key collision). Leaves plain ``list[scalar]`` and
    unstructured scalar dicts untouched so oversized blobs still fail closed.
    """
    if len(flat_rows) != 1 or not isinstance(flat_rows[0], dict) or _depth >= 4:
        return None
    only_row = flat_rows[0]
    wrapper_rank_map = {k: idx for idx, k in enumerate(_TABULAR_WRAPPER_KEYS)}
    fallback_rank = len(_TABULAR_WRAPPER_KEYS)

    best_score: tuple[int, int, int] | None = None
    best_rows: list[dict[str, Any]] | None = None

    for ord_idx, (k, raw_val) in enumerate(only_row.items()):
        val = (
            _scrub_nested_drop_keys(_maybe_parse_json_cell(raw_val), drop_norm)
            if isinstance(raw_val, str)
            else raw_val
        )
        cand_rows: list[dict[str, Any]] | None = None

        if isinstance(val, list) and val:
            dict_items = [r for r in val if isinstance(r, dict)]
            if dict_items and len(dict_items) >= len(val) // 2:
                flat_cand = _flatten_row_dicts(dict_items, drop_norm=drop_norm)
                if len(flat_cand) == 1:
                    rec = _try_unwrap_singleton_row(
                        flat_cand, drop_norm=drop_norm, _depth=_depth + 1
                    )
                    if rec is not None:
                        cand_rows = rec[1]
                elif len(flat_cand) >= 2:
                    cand_rows = flat_cand
            elif (
                len(val) >= 3
                and all(isinstance(r, list) for r in val[: min(5, len(val))])
                and val[0]
                and all(isinstance(h, str) and h.strip() for h in val[0])
            ):
                headers = [str(h).strip() for h in val[0]]
                cand_rows = [
                    {
                        headers[i]: (row[i] if i < len(row) else "")
                        for i in range(len(headers))
                        if normalize_policy_col_name(headers[i]) not in drop_norm
                    }
                    for row in val[1:]
                    if isinstance(row, list)
                ]
        elif isinstance(val, dict) and val:
            cand_rows = _unwrap_nested_dict_to_rows(val, drop_norm=drop_norm, _depth=_depth)

        if cand_rows is None or len(cand_rows) < 2:
            continue
        rank = wrapper_rank_map.get(str(k), fallback_rank)
        score = (len(cand_rows), -rank, -ord_idx)
        if best_score is None or score > best_score:
            best_score = score
            best_rows = cand_rows

    if best_rows is None:
        return None

    parent_scalars = {
        k: v
        for k, v in only_row.items()
        if not isinstance(v, (dict, list))
        and not (isinstance(v, str) and v.lstrip().startswith(("{", "[")))
    }
    if not parent_scalars:
        cols = list(dict.fromkeys(k for r in best_rows for k in r))
        return cols, best_rows
    enriched: list[dict[str, Any]] = []
    for child in best_rows:
        merged = dict(child)
        for pk, pv in parent_scalars.items():
            dest_k = pk if pk not in merged else f"parent_{pk}"
            if dest_k not in merged:
                merged[dest_k] = pv
        enriched.append(merged)
    cols = list(dict.fromkeys(k for r in enriched for k in r))
    return cols, enriched
