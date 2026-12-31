"""Check grouped voter counts against totals available elsewhere. PyArrow only, no I/O."""

from __future__ import annotations

from collections import defaultdict

import pyarrow as pa
import pyarrow.parquet as pq

MAX_RELATIONAL_AUDIT_ROWS = 200_000
_GROUPS = ("race_group", "race", "ethnicity", "ethnicity_group", "demographic_group", "group")
_FLAGS = ("is_k11_suppressed", "k_suppressed", "is_suppressed")
# Suppression reasons, rates, provenance and group-specific fields cannot separate strata.
_KEYS = (
    "state_abbr",
    "state",
    "geo_level",
    "geo_id",
    "geoid",
    "geo",
    "county",
    "county_fips_2022",
    "county_fips_2020",
    "county_fips",
    "fips",
    "year",
    "election_year",
    "election_id",
    "election_type",
    "election_date",
    "mail_channel",
    "return_channel_scope",
    "outcome_metric",
    "estimator_method",
    "metric",
    "stratum",
    "stratum_id",
)
_BASES = ("denominator_n", "denominator", "ballots_sent", "voters", "n")


def _columns(names: list[str]) -> tuple[list[str], list[str], list[str], list[str]]:
    by_name = {name.casefold(): name for name in names}

    def present(options: tuple[str, ...]) -> list[str]:
        return [by_name[key] for key in options if key in by_name]

    return present(_GROUPS), present(_FLAGS), present(_KEYS), present(_BASES)


def _sparse_rows(table: pa.Table, *, before_export: bool) -> tuple[set[int], int]:
    """Find strata without two distinct nonempty groups, across all row groups."""
    labels, flags, keys, bases = _columns(table.column_names)
    if not labels or not keys or (not before_export and not flags):
        raise ValueError("Missing group, stratum or suppression column")
    data = table.select([*labels, *flags, *keys, *bases]).to_pydict()
    strata = defaultdict(list)
    for i in range(table.num_rows):
        strata[tuple(data[name][i] for name in keys)].append(i)

    unsafe: set[int] = set()
    failures = 0
    for indices in strata.values():
        groups = set()
        hidden_groups = set()
        has_hidden = False
        for i in indices:
            group = tuple(str(data[name][i] or "").strip().casefold() for name in labels)
            # A whole-stratum rollover discloses no group identity.
            if all(label == "all_suppressed" for label in group):
                continue
            suppressed = any(data[name][i] for name in flags)
            has_hidden |= suppressed
            if not all(group) or any(
                label in {"all", "total", "all_suppressed"} for label in group
            ):
                continue
            # A hidden denominator is unknown. A published zero is not a companion.
            if bases:
                base = data[bases[0]][i]
                if base in (0, "0") or (base is None and not suppressed):
                    continue
            groups.add(group)
            if suppressed:
                hidden_groups.add(group)
        # A reader can subtract visible groups from a published total.
        if (has_hidden and len(hidden_groups) < 2) or (before_export and len(groups) < 2):
            unsafe.update(indices)
            failures += 1
    return unsafe, failures


def suppress_sparse_strata(table: pa.Table) -> pa.Table:
    """Withhold whole sparse strata before export. Never invent rows for unobserved races."""
    unsafe, _ = _sparse_rows(table, before_export=True)
    return table.filter(pa.array([i not in unsafe for i in range(table.num_rows)], type=pa.bool_()))


def check_grouped_disclosure(
    pf: pq.ParquetFile, *, require_disparities: bool = False
) -> tuple[bool, str, dict[str, int]]:
    """Reject named hidden singletons even if every count column is entirely null."""
    labels, flags, keys, bases = _columns(pf.schema_arrow.names)
    fields = {name.casefold(): name for name in [*keys, *labels]}
    disparity = {"race_group", "outcome_metric"}.issubset(fields)
    required = {"geo_id", "year", "outcome_metric", "race_group"}
    if require_disparities and not required.issubset(fields):
        return False, "k11_unverifiable_strata", {}
    if not labels or (not flags and not require_disparities and not disparity):
        return True, "", {}
    rows = pf.metadata.num_rows
    if not flags or not keys or (require_disparities and not rows):
        return False, "k11_unverifiable_strata", {}
    if rows > MAX_RELATIONAL_AUDIT_ROWS:
        return (
            False,
            "k11_relational_audit_row_limit_exceeded",
            {
                "num_rows": rows,
                "max_rows": MAX_RELATIONAL_AUDIT_ROWS,
            },
        )
    table = pf.read(columns=[*labels, *flags, *keys, *bases])
    if require_disparities and any(table[fields[name]].null_count for name in required):
        return False, "k11_unverifiable_strata", {}
    if any(not pa.types.is_boolean(table[name].type) or table[name].null_count for name in flags):
        return False, "k11_unverifiable_strata", {}
    _, failures = _sparse_rows(table, before_export=False)
    if failures:
        return False, "single_group_stratum_disclosure", {"unsafe_strata": failures}
    return True, "", {}
