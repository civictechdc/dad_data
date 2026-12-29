"""Exercise the offline receipts and plant small cells at the disclosure boundary."""

from __future__ import annotations

import ast
import csv
import importlib
import json
from pathlib import Path
import sys

import pyarrow.parquet as pq
import pytest

import export_partner_churn as kit

MAPPING = kit.ColumnMapping(
    voter_id="voter_id",
    county_fips="county",
    status="status",
    age="age",
    birth_year="birth_year",
    party="party",
    race="race",
    confidential_ind="confidential",
)


def _voter(index: int, **changes: str) -> dict[str, str]:
    return {
        "voter_id": f"SYN{index}",
        "county": "49001",
        "status": "A",
        "age": "40",
        "birth_year": str(1970 + index % 20),
        "party": "D",
        "race": "W",
        "confidential": "",
        "first_name": f"TEST{index:04X}",
        "last_name": f"{index:03X}TEST",
        **changes,
    }


def _export(
    tmp_path: Path,
    t0: list[dict],
    t1: list[dict],
    *,
    mapping: kit.ColumnMapping = MAPPING,
    **options: object,
):
    paths = [tmp_path / "t0.csv", tmp_path / "t1.csv"]
    for path, rows in zip(paths, (t0, t1), strict=True):
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    result = kit.export_partner_churn(
        *paths,
        tmp_path / "out",
        state_abbr="UT",
        t0_date="2024-01-01",
        t1_date="2025-01-01",
        mapping=mapping,
        **options,
    )
    receipts = [
        json.loads(path.read_text(encoding="utf-8"))["extra_meta"]
        for path in result.receipts.values()
    ]
    diagnostics = receipts[0]["linkage_diagnostics"]
    assert all(meta["linkage_diagnostics"] == diagnostics for meta in receipts)
    return result, diagnostics


@pytest.mark.parametrize("engine", ["exact", "fellegi_sunter_duckdb"])
@pytest.mark.parametrize("protected_snapshot", ["t0", "t1"])
def test_small_protected_count_blacks_out_every_receipt(tmp_path, engine, protected_snapshot):
    common = [_voter(index) for index in range(40)]
    entrants = [_voter(index) for index in range(40, 80)]
    protected = [_voter(index, confidential="Y") for index in range(80, 83)]
    t0 = common + (protected if protected_snapshot == "t0" else [])
    t1 = common + entrants + (protected if protected_snapshot == "t1" else [])
    result, diagnostics = _export(tmp_path, t0, t1, linkage_engine=engine)
    rows = pq.read_table(result.parquets["county_status_transitions"]).to_pylist()
    transition = "active_to_active" if protected_snapshot == "t0" else "new_active"
    guarded = next(row for row in rows if row["status_transition"] == transition)
    assert guarded["voter_count"] is None  # Cohort survives; its protected margin is hidden.
    assert diagnostics == {"status": "ALL_SUPPRESSED"}


@pytest.mark.parametrize("engine", ["exact", "fellegi_sunter_duckdb"])
def test_large_protected_cohort_cannot_leak_small_protected_drop(tmp_path, engine):
    """Even >=11 protected voters must suppress linkage totals to block Parquet subtraction."""
    public_matched = [_voter(index) for index in range(40)]
    public_dropped = [_voter(index) for index in range(40, 60)]
    protected_matched = [_voter(index, confidential="Y") for index in range(60, 71)]
    protected_dropped = [_voter(71, confidential="Y")]
    t0 = public_matched + public_dropped + protected_matched + protected_dropped
    t1 = public_matched + protected_matched
    _, diagnostics = _export(tmp_path, t0, t1, linkage_engine=engine)
    assert diagnostics == {"status": "ALL_SUPPRESSED"}


@pytest.mark.parametrize("protected", [({"49001": 3}, {}, False), ({}, {"49001": 3}, False)])
def test_protected_count_alone_closes_the_receipt_gate(protected):
    module = importlib.import_module("linkage_diagnostics")
    hygiene = {snap: module.SnapshotCounts(18, 15, False, 220) for snap in ("t0", "t1")}
    plan = kit.SuppressionPlan({}, {}, set())
    receipt = module.build_receipt(
        hygiene,
        (180, 20, 200),
        lambda: pytest.fail("A protected count must stop subgroup collection."),
        plan,
        protected,
        min_k=11,
        needs_secondary=kit._stratum_needs_secondary,
        pii_guard=kit.assert_voter_aggregate_pii_clean,
    )
    assert receipt == {"status": "ALL_SUPPRESSED"}


def test_safe_receipt_reports_linkage_and_id_hygiene(tmp_path):
    common = [
        _voter(index, first_name="" if index < 15 else f"TEST{index}") for index in range(180)
    ]
    rotating = [_voter(index) for index in range(180, 200)]
    unmatched_t0 = [_voter(index, party="", first_name="") for index in range(200, 220)]
    unmatched_t1 = [_voter(index, party="", first_name="") for index in range(220, 240)]
    blanks = [_voter(index, voter_id=" " if index % 2 else "") for index in range(240, 258)]
    duplicates = [dict(row, voter_id=f" {row['voter_id'].lower()} ") for row in common[:15]]
    result, diagnostics = _export(
        tmp_path,
        common + rotating + unmatched_t0 + blanks + duplicates,
        common + [dict(row, voter_id=f"NEW{row['voter_id']}") for row in rotating] + unmatched_t1,
        allow_self_reported_race=True,
        linkage_engine="fellegi_sunter_duckdb",
    )
    assert diagnostics["blank_id_drops"] == {"t0": 18, "t1": 0}
    assert diagnostics["dup_id_collapses"] == {"t0": 15, "t1": 0}
    assert diagnostics["matches"] == {
        "exact_id_matches": 180,
        "probabilistic_matches": 20,
        "total_matched_pairs": 200,
        "unmatched_t0": 20,
        "unmatched_t1": 20,
    }
    groups = diagnostics["subgroups"]["t0"]
    age = groups["age"]["40-44"]
    assert age["blank_id"] == {"count": 18, "denominator": 253, "rate": 18 / 253}
    assert age["missing_blocking_fields"] == {"count": 35, "denominator": 220, "rate": 35 / 220}
    assert age["probabilistic_only"] == {"count": 20, "denominator": 220, "rate": 20 / 220}
    assert groups["party"]["UNK"]["probabilistic_only"]["count"] == 0
    assert groups["race"]["WHITE"] == age
    for path in result.parquets.values():
        kit.assert_voter_aggregate_pii_clean(pq.read_schema(path).names)
    diagnostics_module = importlib.import_module("linkage_diagnostics")
    diagnostics_module.assert_clean_keys(diagnostics, kit.assert_voter_aggregate_pii_clean)
    assert "SYN" not in json.dumps(diagnostics)
    assert "49001" not in json.dumps(diagnostics)


def test_exact_receipt_preserves_zeros_and_uses_canonical_categories(tmp_path):
    snapshot = [_voter(index, party="D") for index in range(40)]
    mapping = kit.ColumnMapping(
        voter_id="voter_id",
        county_fips="county",
        status="status",
        party="party",
        party_map={"D": "unapproved_label"},
        race="race",
    )
    _, diagnostics = _export(tmp_path, snapshot, snapshot, mapping=mapping)
    assert diagnostics["matches"] == {
        "exact_id_matches": 40,
        "probabilistic_matches": 0,
        "total_matched_pairs": 40,
        "unmatched_t0": 0,
        "unmatched_t1": 0,
    }
    groups = diagnostics["subgroups"]["t0"]
    assert set(groups) == {"age", "party"}
    assert set(groups["party"]) == {"UNK"}
    assert groups["age"]["UNKNOWN"]["probabilistic_only"]["count"] == 0


def test_statewide_match_total_cannot_reveal_a_hidden_county(tmp_path):
    snapshot = [_voter(index) for index in range(40)] + [
        _voter(index, county="49003") for index in range(40, 44)
    ]
    result, diagnostics = _export(tmp_path, snapshot, snapshot)
    matched = {
        row["county_fips_2022"]: row["voter_count"]
        for row in pq.read_table(result.parquets["county_status_transitions"]).to_pylist()
        if row["status_transition"] == "active_to_active"
    }
    assert matched == {"49001": 40, "49003": None}
    assert diagnostics == {"status": "ALL_SUPPRESSED"}


def test_small_statewide_duplicate_count_hides_dependent_totals(tmp_path):
    snapshot = [_voter(index) for index in range(40)]
    _, diagnostics = _export(tmp_path, snapshot + snapshot[:4], snapshot)
    assert diagnostics == {"status": "ALL_SUPPRESSED"}


def test_receipt_hides_two_party_groups_even_with_a_published_blank_total(tmp_path):
    snapshot = [
        _voter(index, party=party)
        for party_index, party in enumerate(("D", "R", "U"))
        for index in range(30 * party_index, 30 * (party_index + 1))
    ]
    blanks = [_voter(index, voter_id="", party="D" if index < 4 else "R") for index in range(19)]
    _, diagnostics = _export(tmp_path, snapshot + blanks, snapshot)
    assert diagnostics["blank_id_drops"]["t0"] == 19
    party = diagnostics["subgroups"]["t0"]["party"]
    assert party["DEM"] is None
    assert party["REP"] is None
    assert party["UNA"]["blank_id"]["count"] == 0


@pytest.mark.parametrize("blank_count", [4, 16])
def test_small_numerator_or_complement_hides_a_second_subgroup(blank_count):
    module = importlib.import_module("linkage_diagnostics")
    groups = {
        "DEM": (20, blank_count, 20 - blank_count, 0, 0, 20 - blank_count),
        "REP": (30, 15, 15, 0, 0, 15),
        "UNA": (50, 0, 50, 0, 0, 50),
    }
    published = module.suppress_groups(
        groups, min_k=11, needs_secondary=kit._stratum_needs_secondary
    )
    assert published["DEM"] is None
    assert published["REP"] is None
    assert published["UNA"]["blank_id"] == {"count": 0, "denominator": 50, "rate": 0.0}


def test_inadequate_sibling_slack_hides_entire_stratum():
    module = importlib.import_module("linkage_diagnostics")
    published = module.suppress_groups(
        {"DEM": (20, 4, 16, 0, 0, 16), "REP": (20, 5, 15, 0, 0, 15)},
        min_k=11,
        needs_secondary=kit._stratum_needs_secondary,
    )
    assert published == "ALL_SUPPRESSED"


def test_other_transition_split_blocks_small_unmatched_recovery(tmp_path):
    """P0-1 negative control: 15 OTHER->ACTIVE + 1 OTHER->dropped must suppress totals."""
    active_keep = [_voter(i) for i in range(40)]
    active_drop = [_voter(i) for i in range(40, 55)]
    other_keep_t0 = [_voter(i, status="OTHER") for i in range(55, 70)]
    other_keep_t1 = [_voter(i, status="A") for i in range(55, 70)]
    other_drop = [_voter(70, status="OTHER")]
    t0 = active_keep + active_drop + other_keep_t0 + other_drop
    t1 = active_keep + other_keep_t1
    _, diagnostics = _export(tmp_path, t0, t1, linkage_engine="exact")
    assert diagnostics == {"status": "ALL_SUPPRESSED"}


def test_subgroup_t1_switcher_cannot_leak_via_parquet_subtraction(tmp_path):
    """P0-2B negative control: 1 DEM->REP switcher with 20 REP entrants must hide REP & DEM."""
    dem_stay = [_voter(i, party="D") for i in range(50)]
    switcher_t0 = [_voter(50, party="D")]
    switcher_t1 = [_voter(50, party="R")]
    rep_entrants = [_voter(i, party="R") for i in range(51, 71)]
    _, diagnostics = _export(
        tmp_path,
        dem_stay + switcher_t0,
        dem_stay + switcher_t1 + rep_entrants,
        linkage_engine="exact",
    )
    assert diagnostics["subgroups"]["t1"]["party"] == "ALL_SUPPRESSED"


def test_subgroup_exact_match_subtraction_suppressed():
    """P0-2A negative control: 16 matched (15 prob + 1 exact) must hide REP & secondary sibling."""
    module = importlib.import_module("linkage_diagnostics")
    published = module.suppress_groups(
        {
            "DEM": (50, 0, 50, 0, 0, 35),
            "REP": (36, 0, 36, 0, 15, 16),
        },
        min_k=11,
        needs_secondary=kit._stratum_needs_secondary,
    )
    assert published == "ALL_SUPPRESSED"


def test_probabilistic_mixed_other_transition_suppresses_receipt():
    """P0-3 negative control: mixed other_transition under prob links blocks subgroup leak."""
    module = importlib.import_module("linkage_diagnostics")
    hygiene = {snap: module.SnapshotCounts(0, 0, False, 141) for snap in ("t0", "t1")}
    plan = kit.SuppressionPlan({}, {}, set())
    receipt = module.build_receipt(
        hygiene,
        (40, 55, 95),
        lambda: pytest.fail("Mixed probabilistic other_transition must skip subgroup collection."),
        plan,
        ({}, {}, False),
        min_k=11,
        needs_secondary=kit._stratum_needs_secondary,
        pii_guard=kit.assert_voter_aggregate_pii_clean,
        other_split=(15, 16),
    )
    assert receipt == {"status": "ALL_SUPPRESSED"}


@pytest.mark.parametrize("threshold", [10, True, 11.0])
def test_invalid_threshold_fails_closed(threshold):
    module = importlib.import_module("linkage_diagnostics")
    with pytest.raises(ValueError, match="threshold k >= 11"):
        module.suppress_groups({}, min_k=threshold, needs_secondary=kit._stratum_needs_secondary)


def test_nested_pii_keys_fail_closed():
    module = importlib.import_module("linkage_diagnostics")
    with pytest.raises(ValueError, match="PII guard blocked linkage diagnostics"):
        module.assert_clean_keys(
            {"subgroups": [{"person.voterId": 11}]}, kit.assert_voter_aggregate_pii_clean
        )


def test_diagnostics_dependencies_are_offline():
    path = Path(kit.__file__).with_name("linkage_diagnostics.py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    allowed = (sys.stdlib_module_names | {"validation"}) - {"importlib", "socket", "http", "urllib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name.split(".")[0] in allowed for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in allowed
