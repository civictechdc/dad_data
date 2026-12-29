"""Collect aggregate linkage diagnostics in memory and gate their receipt output."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from validation import validate_counts, validate_min_k

ALL_SUPPRESSED = "ALL_SUPPRESSED"
# Only canonical values can reach the receipt, including when a custom map is supplied.
CATEGORY_LABELS = {
    "age": {"UNKNOWN", "18-19", "85+"} | {f"{age}-{age + 4}" for age in range(20, 85, 5)},
    "party": {"DEM", "REP", "UNA", "OTH", "UNK"},
    "race": {"AIAN", "ASIAN_PI", "BLACK", "HISPANIC", "WHITE", "MULTIRACIAL", "OTHER", "UNKNOWN"},
}
DIMENSIONS = {"age": "age_band_5yr", "party": "party_bucket", "race": "self_reported_race"}
# Raw rows, blank IDs, unique nonblank IDs, missing blocking fields, prob-only links, matched pairs.
type GroupCounts = tuple[int, int, int, int, int, int]


class SnapshotCounts(NamedTuple):
    blank: int
    duplicates: int
    protected_blank: bool
    normalized: int


def paired_snapshots_sql(probabilistic: bool) -> str:
    """Return both sides of each resolved pair and keep unmatched records on either side."""
    if probabilistic:
        return """
            norm_t0 t0 FULL JOIN resolved_links lk ON t0.row_uid = lk.t0_uid
            FULL JOIN norm_t1 t1 ON lk.t1_uid = t1.row_uid
        """
    return "norm_t0 t0 FULL JOIN norm_t1 t1 ON t0.voter_key = t1.voter_key"


def protected_counts(con: Any, pairs_sql: str) -> tuple[dict[str, int], dict[str, int], bool]:
    """Count excluded t0 voters and t1 entrants by county for the existing suppression plan."""
    rows = con.execute(
        f"""
        SELECT t0.voter_key IS NULL AS is_entrant,
               CASE WHEN t0.voter_key IS NULL THEN t1.county_fips_2022
                    ELSE t0.county_fips_2022 END,
               COUNT(*)
        FROM {pairs_sql}
        WHERE COALESCE(t0.is_protected, FALSE) OR COALESCE(t1.is_protected, FALSE)
        GROUP BY 1, 2
        """
    ).fetchall()
    t0, entrants = (
        {county: count for entrant, county, count in rows if entrant == side and county is not None}
        for side in (False, True)
    )
    return t0, entrants, any(county is None for _, county, _ in rows)


def snapshot_counts(con: Any, snapshot: str) -> SnapshotCounts:
    """Count blank IDs before filtering and infer duplicates after deterministic deduplication."""
    raw, blank, protected_blank, normalized = con.execute(
        f"""
        SELECT COUNT(*), COUNT(*) FILTER (WHERE voter_key = ''),
               COUNT(*) FILTER (WHERE voter_key = '' AND is_protected) > 0,
               (SELECT COUNT(*) FROM norm_{snapshot})
        FROM prepared_{snapshot}
        """
    ).fetchone()
    return SnapshotCounts(blank, raw - blank - normalized, protected_blank, normalized)


def other_transition_split(
    t1_counts: Mapping[tuple[str, str, str], int],
    matched: int,
    unmatched_t0: int,
) -> tuple[int, int]:
    """Split statewide other_transition rows into matched vs dropped counts via t1_counts."""
    explicit_matched = 0
    explicit_dropped = 0
    for (_, cohort, transition), count in t1_counts.items():
        if cohort != "t0_panel" or transition == "other_transition":
            continue
        if transition.endswith("_to_dropped_from_file"):
            explicit_dropped += count
        else:
            explicit_matched += count
    return matched - explicit_matched, unmatched_t0 - explicit_dropped


def collect_subgroups(con: Any, pairs_sql: str, *, emit_race: bool) -> dict:
    """Blank IDs use raw rows. Blocking fields and probabilistic links use deduplicated IDs.

    A missing name precludes probabilistic matching. A missing county or birth year leaves
    a blocking pass without an input. The surname pass can still match without birth year.
    """
    dimensions = DIMENSIONS if emit_race else {key: DIMENSIONS[key] for key in ("age", "party")}
    columns = ", ".join(dimensions.values())
    categories = ", ".join(f"('{key}', {col})" for key, col in dimensions.items())
    output = {}
    for snap, other in (("t0", "t1"), ("t1", "t0")):
        rows = con.execute(
            f"""
            WITH observations AS (
                SELECT {columns}, TRUE AS raw, voter_key = '' AS blank,
                       FALSE AS missing, FALSE AS probabilistic, FALSE AS matched
                FROM prepared_{snap}
                UNION ALL
                SELECT {", ".join(f"{snap}.{col}" for col in dimensions.values())},
                       FALSE, FALSE, {snap}.missing_blocking_fields,
                       COALESCE({snap}.voter_key <> {other}.voter_key, FALSE),
                       {other}.voter_key IS NOT NULL
                FROM {pairs_sql}
                WHERE {snap}.voter_key IS NOT NULL
            )
            SELECT dimension, category,
                   COUNT(*) FILTER (WHERE raw), COUNT(*) FILTER (WHERE blank),
                   COUNT(*) FILTER (WHERE NOT raw), COUNT(*) FILTER (WHERE missing),
                   COUNT(*) FILTER (WHERE probabilistic), COUNT(*) FILTER (WHERE matched)
            FROM observations
            CROSS JOIN LATERAL (VALUES {categories}) AS buckets(dimension, category)
            GROUP BY 1, 2
            """
        ).fetchall()
        groups = {dim: defaultdict(lambda: (0, 0, 0, 0, 0, 0)) for dim in dimensions}
        for dim, category, *counts in rows:
            if category not in CATEGORY_LABELS[dim]:
                category = "UNK" if dim == "party" else "UNKNOWN"
            previous = groups[dim][category]
            groups[dim][category] = tuple(a + b for a, b in zip(previous, counts, strict=True))
        output[snap] = groups
    return output


def _small(count: int, min_k: int) -> bool:
    return 0 < count < min_k


def _disclosure_counts(group: GroupCounts) -> tuple[int, ...]:
    raw, blank, normalized, missing, probabilistic, matched = group
    return (
        raw,
        blank,
        raw - blank,
        normalized,
        missing,
        normalized - missing,
        probabilistic,
        normalized - probabilistic,
        raw - blank - normalized,
        matched,
        normalized - matched,
        matched - probabilistic,
    )


def suppress_groups(
    groups: Mapping[str, GroupCounts],
    *,
    min_k: int,
    needs_secondary: Callable[..., bool],
) -> dict | str:
    """Hide whole subgroup rows so other rates cannot reveal their denominators."""
    min_k = validate_min_k(min_k)
    counts = {key: _disclosure_counts(group) for key, group in sorted(groups.items())}
    validate_counts({"subgroup": dict(enumerate(n for values in counts.values() for n in values))})
    hidden = {key for key, values in counts.items() if any(_small(n, min_k) for n in values)}

    while hidden:
        siblings = counts.keys() - hidden
        if not siblings:
            return ALL_SUPPRESSED
        # Test all margins together. Zeros supply no slack to hidden positive cells.
        columns = zip(*(counts[key] for key in sorted(hidden)), strict=True)
        unsafe = [
            i
            for i, ns in enumerate(columns)
            if needs_secondary([n for n in ns if n > 0], min_k=min_k)
        ]
        if not unsafe:
            break
        # Prefer a sibling that adds a positive count to the most unsafe margins.
        hidden.add(
            min(siblings, key=lambda k: (-sum(counts[k][i] > 0 for i in unsafe), counts[k][0], k))
        )

    def rate(count: int, denominator: int) -> dict:
        return {
            "count": count,
            "denominator": denominator,
            "rate": count / denominator if denominator else None,
        }

    return {
        key: None
        if key in hidden
        else {
            "blank_id": rate(blank, raw),
            "missing_blocking_fields": rate(missing, normalized),
            "probabilistic_only": rate(probabilistic, normalized),
        }
        for key, (raw, blank, normalized, missing, probabilistic, _matched) in sorted(
            groups.items()
        )
    }


def assert_clean_keys(payload: Any, guard: Callable[..., None]) -> None:
    """Apply the exporter PII guard at every level, including objects in lists."""
    if isinstance(payload, Mapping):
        guard(tuple(payload), context="linkage diagnostics")
        for child in payload.values():
            assert_clean_keys(child, guard)
    elif isinstance(payload, (list, tuple)):
        for child in payload:
            assert_clean_keys(child, guard)


def build_receipt(
    hygiene: Mapping[str, SnapshotCounts],
    match_summary: tuple[int, int, int],
    read_subgroups: Callable[[], dict],
    plan: Any,
    protected: tuple[Mapping[str, int], Mapping[str, int], bool],
    *,
    min_k: int,
    needs_secondary: Callable[..., bool],
    pii_guard: Callable[..., None],
    other_split: tuple[int, int] = (0, 0),
) -> dict:
    """Gate all algebraically related statewide totals together before receipt assembly."""
    min_k = validate_min_k(min_k)
    protected_t0, protected_t1, unassigned = protected
    blank = {snap: counts.blank for snap, counts in hygiene.items()}
    duplicates = {snap: counts.duplicates for snap, counts in hygiene.items()}
    exact, probabilistic, matched = match_summary
    matches = {
        "exact_id_matches": exact,
        "probabilistic_matches": probabilistic,
        "total_matched_pairs": matched,
        "unmatched_t0": hygiene["t0"].normalized - matched,
        "unmatched_t1": hygiene["t1"].normalized - matched,
    }
    totals = {"blank_id_drops": blank, "dup_id_collapses": duplicates, "matches": matches}
    validate_counts(totals)
    validate_counts({"other_split": dict(enumerate(other_split))})
    blackout = (
        unassigned
        or any(
            n > 0 for county_counts in (protected_t0, protected_t1) for n in county_counts.values()
        )
        or any(details.protected_blank for details in hygiene.values())
        or plan.blackout_t0_counties
        or plan.blackout_t1_entrant_counties
        or any(_small(n, min_k) for n in other_split)
        or (probabilistic > 0 and all(n > 0 for n in other_split))
    )
    # These margins can also complete a county aggregate whose cell or subtotal was hidden.
    county_cells_hidden = plan.t1_roles or any(plan.td_roles.values())
    if (
        blackout
        or county_cells_hidden
        or any(_small(n, min_k) for counts in totals.values() for n in counts.values())
    ):
        payload: dict = {"status": ALL_SUPPRESSED}
    else:
        published = {
            snap: {
                dim: suppress_groups(groups, min_k=min_k, needs_secondary=needs_secondary)
                for dim, groups in dimensions.items()
            }
            for snap, dimensions in read_subgroups().items()
        }
        payload = {"grain": "statewide", **totals, "subgroups": published or ALL_SUPPRESSED}
    assert_clean_keys(payload, pii_guard)
    return payload
