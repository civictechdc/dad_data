"""What can a reader deduce from the two published ballot tables?

Only the fixture calls the builder. The reader uses published values, no production
guards, and the fact that every synthetic ballot appears in both contests.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import product
import math
import random
from typing import Any

import pytest

from r2_silver_intake.cli.silver_gold_rollup_cvr import _finalize_cvr_tables

Row = dict[str, Any]
METHODS = ("mail_absentee", "provisional", "early_in_person", "in_person_ed", "other_or_all")
KEY = ("Year", "State_Abbr", "geo_code", "election_type", "trust_lane")


def readable_totals(methods: list[Row], county: Row | None) -> set[int]:
    """Read totals directly or invert a published share, rate or turnout ratio."""
    totals = {m["county_total_ballots"] for m in methods if m["county_total_ballots"] is not None}
    for m in methods:
        if m["ballots_cast"] is not None and m["ballot_share"]:
            totals.add(round(m["ballots_cast"] / m["ballot_share"]))
    if county is None:
        return totals
    if (top := county.get("top_contest_ballots_evaluated")) is not None:
        totals.add(round(top))
    if (ratio := county.get("cvr_vs_official_ratio")) is not None:
        totals.add(round(ratio * county["official_benchmark_votes"]))
    if county.get("reconciliation_grade") == "reconciled_strict_1pct":
        benchmark = county.get("official_benchmark_votes") or county.get(
            "benchmark_eavs_turnout_tot"
        )
        if benchmark and math.ceil(0.99 * benchmark) == math.floor(1.01 * benchmark):
            totals.add(round(benchmark))
    if (evaluations := county.get("all_contests_ballot_evaluations")) is not None:
        totals.add(round(evaluations / county["n_contests"]))
    for prefix, repeats in (("top_contest", 1), ("all_contests", county["n_contests"])):
        votes = county.get(f"{prefix}_residual_votes")
        rate = county.get(f"{prefix}_residual_vote_rate")
        if votes is not None and rate:
            totals.add(round(votes / rate / repeats))
    return totals


def exposed_methods(methods: list[Row], county: Row | None = None) -> set[str]:
    """Find small counts, or hidden counts pinned down exactly by subtraction."""
    exposed = set()
    known = {}
    for row in methods:
        name = row["voting_method_group"]
        known[name] = row["ballots_cast"]
        if row["suppression_reason"] == "k11_small_cell":
            exposed.add(name)
        if known[name] is not None and 1 <= known[name] <= 10:
            exposed.add(name)

    for total in readable_totals(methods, county):
        for row in methods:
            if row["ballot_share"] is not None:
                known[row["voting_method_group"]] = round(total * row["ballot_share"])
        for name, count in known.items():
            others = [n for method, n in known.items() if method != name]
            if count is None:
                # Give every other unseen method one ballot. Could this one still have 11?
                # A visible zero costs nothing. Count every hidden row, even a hidden zero.
                most = total - sum(n if n is not None else 1 for n in others)
                if None not in others or most < 11:
                    exposed.add(name)
            elif 1 <= count <= 10 or 1 <= total - count <= 10:
                exposed.add(name)
    return exposed


def published(
    groups: list[tuple[int, ...]], *, benchmark: int = 1000
) -> list[tuple[list[Row], Row]]:
    """Build both Arrow outputs in one batch, pairing different trust lanes in each place."""
    raw, counties = [], []
    for index, counts in enumerate(groups):
        key = {
            "Year": 2024,
            "State_Abbr": "MI",
            "geo_code": f"{index // 2:05d}",
            "election_type": "general",
            "trust_lane": "official" if index % 2 == 0 else "civic_reference",
        }
        for name, count in zip(METHODS[: len(counts)], counts, strict=True):
            raw.append(
                key
                | {
                    "voting_method_group": name,
                    "raw_ballots_cast": count,
                    "county_fips_2022": key["geo_code"],
                }
            )
        total = sum(counts)
        residual = int(total > 0)
        counties.append(
            key
            | {
                "n_contests": 2,
                "top_contest_name": "President",
                "top_contest_ballots_evaluated": total,
                "top_contest_residual_votes": residual,
                "top_contest_residual_vote_rate": residual / total if total else None,
                "all_contests_ballot_evaluations": 2 * total,
                "all_contests_undervotes": 2 * residual,
                "all_contests_overvotes": 0,
                "all_contests_residual_votes": 2 * residual,
                "all_contests_residual_vote_rate": residual / total if total else None,
                "writein_votes": 0,
                "official_benchmark_votes": benchmark,
                "benchmark_eavs_turnout_tot": benchmark,
                "cvr_vs_official_ratio": total / benchmark,
                "reconciliation_grade": "reconciled_strict_1pct" if total == benchmark else None,
            }
        )
    forensics, methods = _finalize_cvr_tables(counties, raw)
    assert (forensics.num_rows, methods.num_rows) == (len(groups), len(raw))
    by_key = defaultdict(list)
    for row in methods.to_pylist():
        by_key[tuple(row[k] for k in KEY)].append(row)
    return [(by_key.pop(tuple(r[k] for k in KEY)), r) for r in forensics.to_pylist()]


def test_swapping_five_and_315_does_not_identify_the_small_method() -> None:
    pair = published([(315, 5)])
    assert pair == published([(5, 315)])
    [(rows, _)] = pair
    assert len(rows) == 2
    assert {r["suppression_reason"] for r in rows} == {"k11_suppressed"}
    assert readable_totals(rows, None) == {320}
    assert exposed_methods(rows) == set()
    legacy = [
        r | {"suppression_reason": "k11_small_cell"}
        if r["voting_method_group"] == "provisional"
        else r
        for r in rows
    ]
    assert exposed_methods(legacy) == {"provisional"}


@pytest.mark.parametrize("counts", [(7,), (5, 6), (3, 4, 5), (0, 5, 6)])
def test_each_way_of_restoring_a_hidden_total_exposes_the_methods(counts: tuple[int, ...]) -> None:
    [(rows, county)] = published([counts])
    assert readable_totals(rows, county) == set()
    assert exposed_methods(rows, county) == set()
    total = sum(counts)
    names = set(METHODS[: len(counts)])
    assert exposed_methods([r | {"county_total_ballots": total} for r in rows]) == names
    for leak in (
        {"top_contest_ballots_evaluated": total},
        {"all_contests_ballot_evaluations": total * 2},
        {"cvr_vs_official_ratio": total / 1000, "official_benchmark_votes": 1000},
        {"top_contest_residual_votes": 1, "top_contest_residual_vote_rate": 1 / total},
        {"all_contests_residual_votes": 2, "all_contests_residual_vote_rate": 1 / total},
    ):
        assert exposed_methods(rows, county | leak) == names, leak


def test_a_zero_can_remain_visible_and_a_share_can_undo_a_mask() -> None:
    [(rows, county)] = published([(0, 100, 5)])
    by_method = {r["voting_method_group"]: r for r in rows}
    assert by_method["mail_absentee"]["ballots_cast"] == 0
    assert by_method["mail_absentee"]["ballot_share"] == 0
    assert exposed_methods(rows, county) == set()
    by_method["early_in_person"]["ballot_share"] = 5 / 105
    assert "early_in_person" in exposed_methods(rows)


def test_a_close_match_to_a_small_benchmark_gives_an_exact_total() -> None:
    [(rows, county)] = published([(5, 6)], benchmark=11)
    assert county["reconciliation_grade"] == "reconciled_strict_1pct"
    assert not exposed_methods(rows, county)
    for column in ("official_benchmark_votes", "benchmark_eavs_turnout_tot"):
        assert exposed_methods(rows, county | {column: 11}) == {"mail_absentee", "provisional"}


def test_reader_finds_no_small_method_alone_or_with_forensics() -> None:
    edge = (*range(16), 50, 315)
    groups = [counts for size in (1, 2, 3) for counts in product(edge, repeat=size)]
    rng = random.Random(20261229)
    groups.extend(tuple(rng.choices(edge, k=rng.choice((4, 5)))) for _ in range(300))
    hidden = visible = 0
    for counts, (rows, county) in zip(groups, published(groups), strict=True):
        assert len(rows) == len(counts)
        assert not exposed_methods(rows), counts
        assert not exposed_methods(rows, county), counts
        assert county["n_contests"] == 2
        totals = readable_totals(rows, None)
        assert totals == readable_totals(rows, county), counts
        if totals:
            assert totals == {sum(counts)}
            assert county["top_contest_ballots_evaluated"] == sum(counts)
            assert county["all_contests_ballot_evaluations"] == sum(counts) * 2
            visible += 1
        else:
            hidden += 1
        for row in rows:
            if row["is_suppressed"]:
                assert row["suppression_reason"] == "k11_suppressed"
                assert row["ballots_cast"] is None and row["ballot_share"] is None
            else:
                assert row["ballots_cast"] == counts[METHODS.index(row["voting_method_group"])]
                assert row["suppression_reason"] == (
                    "rate_total_lt_100" if sum(counts) < 100 else ""
                )
    assert hidden > 100 and visible > 1000
