"""Removals from two copies of a county's voter list: no number gives away a group of 1 to 10 voters, or passes for another's."""

from collections import defaultdict
from fractions import Fraction
from itertools import product

from conftest import KEYS, duck, source
import pyarrow as pa
import pytest
from test_answer_tables import duck_sql

RATE = "voter_churn_rate"
GAPS = ("sentinel_black_vs_white_removal_gap_pp", "sentinel_hisp_vs_white_removal_gap_pp")
MODEL = ("sentinel_eb_posterior_churn_rate", "sentinel_churn_anomaly_z", "sentinel_churn_anomaly_flag")  # fmt: skip
TERMS = "sentinel_source_license"
PUBLISHED = ("observed_removal_rate", "eb_posterior_churn_rate", "excess_churn_zscore", "is_churn_anomaly_flag")  # fmt: skip
SCORE = {
    "Year": 2026,
    "State_Abbr": "NC",
    "source": "sentinel_roll_panel",
    "eric_status": "never_eric",
    "days": 30,
    "removal_rate": 0.05,
    "expected_rate": 0.04,
    "modeled_rate": 0.045,
    "modeled_low": 0.03,
    "modeled_high": 0.06,
    "unusual_score": 1.0,
    "reason_mix_score": 0.1,
    "is_unusual": False,
}
SHOWN, WITHHELD = (0.045, 1.0, False), (None, None, None)
A_MONTH = ("2026-11-14", "2026-12-14")
HIDDEN = {"voters": None, "is_hidden": True}
IN_A_GAP = ("ALL", "WHITE", "BLACK", "HISPANIC")


def a_list(
    county: str, groups: dict[str, tuple[int, int]], dates=A_MONTH, hide: str = ""
) -> list[dict]:
    """A county's rows: for all its voters and for each race, how many were on the first copy, and how many had left the last.
    The source itself hides every number from 1 to 10, as these rows do with `hide`. It also hides larger ones that would give
    a small one away. With "small and next to it" these are the numbers of all other groups in no gap for the same change."""
    row = {"county_fips_2022": county, "first_date": dates[0], "last_date": dates[1]}
    row |= {"license": "CC0-1.0"}
    rows = [
        row
        | {"race": race, "change": f"active_to_{change}"}
        | (HIDDEN if hide and n < 11 else {"voters": n, "is_hidden": False})
        for race, (voters, removed) in groups.items()
        for change, n in (("removed", removed), ("active", voters - removed))
        if n
    ]
    others = [r for r in rows if r["race"] not in IN_A_GAP]
    few = {r["change"] for r in others if r["is_hidden"] and hide == "small and next to it"}
    return [r | HIDDEN if r in others and r["change"] in few else r for r in rows]


def churn(build, scores: list[dict], lists: list[dict], columns: tuple, *tables: str) -> dict:
    given = {
        "voter_removal_scores": source("voter_removal_scores", scores),
        "voter_list_changes": source("voter_list_changes", lists),
        # The federal survey's rate for the one county that a test scores from it.
        "mart_3_list_maintenance_policy": pa.table(
            {"Year": [2024], "county_fips_2022": ["37001"], RATE: [0.05]}
        ),
    }
    rows = build(["voter_roll_churn", *tables], given, [*KEYS, *columns])
    return {tuple(row[k] for k in KEYS): tuple(row[c] for c in columns) for row in rows}


def in_points(white: str, *others: str | None) -> tuple:
    """The gaps to the white rate, in percentage points, from rates such as "50/500"."""
    return tuple(o and pytest.approx(float(Fraction(o) - Fraction(white)) * 100) for o in others)


NO_GAPS = (None, None)
TWO = {"WHITE": (500, 50), "BLACK": (400, 50)}
THREE = TWO | {"HISPANIC": (100, 20)}
THE_GAPS = in_points("50/500", "50/400", "20/100")
# Voters on the first copy and how many of them left, for the county and by race, with the county's rate and its two gaps.
COUNTIES = {
    # What the lists show, however few or many voters are in a group.
    "every group is large": ({"ALL": (1100, 135), **THREE, "ASIAN_PI": (100, 15)}, 135 / 1100, THE_GAPS),
    "nobody is left over": ({"ALL": (1000, 120), **THREE}, 0.12, THE_GAPS),
    "no one white left": (
        {"ALL": (210, 22), "WHITE": (60, 0), "BLACK": (50, 11), "HISPANIC": (100, 11)}, 22 / 210, in_points("0/60", "11/50", "11/100"),
    ),
    "no one else left the list": ({"ALL": (1100, 120), **THREE, "OTHER": (100, 0)}, 120 / 1100, THE_GAPS),
    # What a reader could work out from the county's total and a gap.
    "7 removals, as 50/401 and 50/503 are the only whole numbers that fit the gap": (
        {"ALL": (1100, 127), **THREE, "WHITE": (503, 50), "BLACK": (401, 50), "OTHER": (50, 3), "ASIAN_PI": (46, 4)}, 127 / 1100, NO_GAPS,
    ),
    "7 removals in two hidden groups": ({"ALL": (1100, 127), **THREE, "OTHER": (50, 3), "ASIAN_PI": (50, 4)}, 127 / 1100, NO_GAPS),
    "a group that nobody left hides nothing": ({"ALL": (1100, 123), **THREE, "AIAN": (50, 3), "OTHER": (50, 0)}, 123 / 1100, NO_GAPS),
    "two that add up to 11 are each under 11": ({"ALL": (1100, 131), **THREE, "OTHER": (50, 6), "ASIAN_PI": (50, 5)}, 131 / 1100, NO_GAPS),
    "two that add up to 12 can't both be 11": ({"ALL": (1100, 132), **THREE, "OTHER": (50, 6), "ASIAN_PI": (50, 6)}, 0.12, NO_GAPS),
    "20 of two groups of 22 left, and only 10 and 10 hides both": (
        {"ALL": (1044, 140), **THREE, "OTHER": (22, 10), "ASIAN_PI": (22, 10)}, 140 / 1044, NO_GAPS,
    ),
    # A number of 11 or more is there to read in the list of changes, so it hides nothing.
    "10 of 20 others left, as 13 of the 23 left over are shown": (
        {"ALL": (999, 152), "WHITE": (503, 50), "BLACK": (401, 50), "HISPANIC": (60, 29), "OTHER": (20, 10), "AIAN": (15, 13)}, 152 / 999, NO_GAPS,
    ),
    "the same, and 5 of a group of 100 left, as 95 are shown to have stayed": (
        {"ALL": (1099, 157), "WHITE": (503, 50), "BLACK": (401, 50), "HISPANIC": (60, 29), "OTHER": (20, 10), "AIAN": (15, 13), "ASIAN_PI": (100, 5)},
        157 / 1099, NO_GAPS,
    ),
    "a small group next to a large one": ({"ALL": (1170, 140), **THREE, "ASIAN_PI": (135, 15), "AIAN": (35, 5)}, 140 / 1170, NO_GAPS),
    "one group alone is what is left over": ({"ALL": (1100, 125), **THREE, "OTHER": (100, 5)}, 125 / 1100, NO_GAPS),
    "everyone in a small group left, as did everyone else left over": (
        {"ALL": (1024, 144), **THREE, "AIAN": (4, 4), "OTHER": (20, 20)}, 144 / 1024, NO_GAPS,
    ),
    "8 voters are left over": ({"ALL": (1008, 120), **THREE, "OTHER": (8, 0)}, 120 / 1008, NO_GAPS),
    "5 voters who stayed are left over": ({"ALL": (1040, 155), **THREE, "AIAN": (20, 18), "OTHER": (20, 17)}, 155 / 1040, NO_GAPS),
    "the groups have more voters than the county": ({"ALL": (800, 120), **THREE}, 0.15, NO_GAPS),
    # What the Black gap alone would tell. Of the 40 ways in which 39 others can have left this county, 10 Hispanic voters and 29 of
    # the other race is the only one that gave it a Black gap and no Hispanic one, while each of the two gaps was held back by itself.
    "1,004 voters, 139 left, and the Black gap alone": ({"ALL": (1004, 139), **TWO, "HISPANIC": (64, 10), "OTHER": (40, 29)}, 139 / 1004, NO_GAPS),
    "14 others left, and only 4 of them can be of the other race": (
        {"ALL": (964, 114), **TWO, "HISPANIC": (60, 10), "OTHER": (4, 4)}, 114 / 964, NO_GAPS,
    ),
    "too few Hispanic voters left, and enough others": ({"ALL": (1100, 125), **TWO, "HISPANIC": (50, 5), "ASIAN_PI": (150, 20)}, 125 / 1100, NO_GAPS),
    "no Hispanic voters on the lists": ({"ALL": (1000, 120), **TWO, "ASIAN_PI": (100, 20)}, 0.12, NO_GAPS),
    # Groups that are too small themselves.
    "4 white voters": ({"ALL": (1000, 110), "WHITE": (4, 0), "BLACK": (496, 60), "HISPANIC": (500, 50)}, 0.11, NO_GAPS),
    "5 Black voters left": ({"ALL": (1000, 105), "WHITE": (400, 80), "BLACK": (400, 5), "HISPANIC": (200, 20)}, 0.105, NO_GAPS),
    "3 Black voters stayed": ({"ALL": (1000, 62), "WHITE": (785, 30), "BLACK": (15, 12), "HISPANIC": (200, 20)}, 0.062, NO_GAPS),
    "a county that 5 voters left": ({"ALL": (100, 5), "WHITE": (100, 5)}, None, NO_GAPS),
    "a county that 95 of 100 left": ({"ALL": (100, 95), "WHITE": (60, 60), "BLACK": (40, 35)}, None, NO_GAPS),
    "a county where 3 stayed": ({"ALL": (15, 12)}, None, NO_GAPS),
    "a county of 10": ({"ALL": (10, 0)}, None, NO_GAPS),
    "a county of 11 that nobody left": ({"ALL": (11, 0)}, 0.0, NO_GAPS),
}  # fmt: skip
at_the_source = pytest.mark.parametrize("hide", ["", "small", "small and next to it"])


@at_the_source
def test_no_gap_gives_a_small_group_away(build, hide: str) -> None:
    counties = {f"37{i:03}": case for i, case in enumerate(COUNTIES)}
    scores = [SCORE | {"county_fips_2022": county} for county in counties]
    lists = [
        r for county, case in counties.items() for r in a_list(county, COUNTIES[case][0], hide=hide)
    ]
    found = churn(build, scores, lists, (RATE, *GAPS))
    assert {counties[county]: row for (_, county), row in found.items()} == {
        case: (rate and pytest.approx(rate), *gaps) for case, (_, rate, gaps) in COUNTIES.items()
    }


def test_a_number_that_the_source_hides_leaves_no_rate_and_no_gap(build) -> None:
    """Every sum with a hidden number is unknown, however large the rest of it is. A mark or a missing number is enough to hide it."""
    others = {**THREE, "OTHER": (500, 45), "AIAN": (500, 35)}
    hidden = {"change": "inactive_to_removed", **HIDDEN}
    # Which groups hide a number, how many more voters left than the other numbers show, and the county's rate and gaps.
    cases = [
        ("ALL", hidden, 0, None, NO_GAPS),
        ("BLACK", hidden | {"is_hidden": False}, 0, 0.1, NO_GAPS),
        ("BLACK", hidden | {"voters": 50}, 0, 0.1, NO_GAPS),
        ("OTHER", hidden, 5, 205 / 2005, NO_GAPS),
        ("OTHER", hidden, 30, 230 / 2030, NO_GAPS),
        ("OTHER AIAN", hidden, 500, 700 / 2500, NO_GAPS),
        ("", hidden, 0, 0.1, THE_GAPS),
    ]
    scores, lists, expected = [], [], {}
    for i, (races, row, more, rate, gaps) in enumerate(cases):
        county = f"37{i:03}"
        shown = a_list(county, {"ALL": (2000 + more, 200 + more), **others})
        first = {r["race"]: r for r in reversed(shown)}
        lists += shown + [first[race] | row for race in races.split()]
        scores.append(SCORE | {"county_fips_2022": county})
        expected[2026, county] = (rate, *gaps)
    assert churn(build, scores, lists, (RATE, *GAPS)) == expected


def test_groups_cannot_hide_their_numbers_behind_each_other(build) -> None:
    """The source also hides a number of 11 or more that would give a small one away. What it doesn't hide can still tell."""
    three = {"WHITE": (503, 50), "BLACK": (401, 50), "HISPANIC": (100, 20)}
    # The other groups. All of their numbers are hidden, but the one that is named.
    cases = [
        # All 24 others left the list, so all 4 of the small group did. Or all of them stayed.
        ({"AIAN": (4, 4), "OTHER": (20, 20)}, None),
        ({"AIAN": (4, 0), "OTHER": (20, 0)}, None),
        # 20 of 100 are shown to have stayed, so 80 left, and only 12 are left over for the other two groups.
        ({"OTHER": (100, 80), "AIAN": (4, 2), "ASIAN_PI": (60, 10)}, ("OTHER", "active_to_active")),
        # 34 left and 30 stayed, but the list has no row for anyone of the small group who stayed.
        ({"AIAN": (4, 4), "OTHER": (60, 30)}, None),
        # 22 left. If only two groups that hide everything had gaps, the gaps would tell that 1 of these 2 did.
        ({"AIAN": (2, 1), "OTHER": (60, 21)}, None),
    ]
    scores, lists, expected = [], [], {}
    for i, (others, shown) in enumerate(cases):
        county = f"37{i:03}"
        voters, removed = map(sum, zip(*three.values(), *others.values(), strict=True))
        rows = a_list(county, {"ALL": (voters, removed), **three, **others})
        lists += [
            r | HIDDEN if r["race"] in others and (r["race"], r["change"]) != shown else r
            for r in rows
        ]
        scores.append(SCORE | {"county_fips_2022": county})
        expected[2026, county] = (removed / voters, *NO_GAPS)
    assert churn(build, scores, lists, (RATE, *GAPS)) == expected


# How many voters the groups that a reader knows least about had on the first copy. The reader knows all about the others.
UNKNOWN = [
    # 1,004 voters, of which 900 are white or Black.
    {"HISPANIC": 64, "OTHER": 40},
    *({"HISPANIC": h, "OTHER": o} for h, o in [(15, 12), (22, 22), (25, 4), (4, 25), (40, 15), (60, 4)]),
    *({"HISPANIC": h, "OTHER": o, "AIAN": a} for h, o, a in [(12, 4, 15), (25, 10, 12), (12, 12, 14)]),
    *({"OTHER": o, "AIAN": a} for o, a in [(15, 12), (22, 22), (60, 4), (40, 30)]),
    *({"BLACK": b, "HISPANIC": h} for b, h in [(15, 12), (40, 30)]),
    {"BLACK": 15, "HISPANIC": 12, "OTHER": 13},
]  # fmt: skip
# The others are these three large groups, or also some of which a number is too small to show: 2 of 15 stayed, or 5 of 100 left.
CASES = [(THREE, sizes) for sizes in UNKNOWN] + [
    (THREE | {"AIAN": (15, 13)}, {"HISPANIC": 60, "OTHER": 20}),
    (THREE | {"AIAN": (15, 13), "ASIAN_PI": (100, 5)}, {"HISPANIC": 40, "OTHER": 20}),
]


@at_the_source
def test_a_reader_who_knows_the_rule_cannot_tell_how_many_of_a_small_group_left(hide: str) -> None:
    """Makes a county for every way in which voters can have left groups of these sizes. Counties that look alike in the table
    are what a reader can't tell apart, who knows how large each group is, how the table is made, and all about the others.
    That a county has no gaps is something to go by too. A second reader also has the list of changes, and so each number of the
    groups in no gap that isn't 1 to 10."""
    counties = [
        (case, dict(zip(sizes, left, strict=True)))
        for case, (_, sizes) in enumerate(CASES)
        for left in product(*(range(n + 1) for n in sizes.values()))
    ]
    lists = []
    for i, (case, left) in enumerate(counties):
        known, sizes = CASES[case]
        groups = known | {race: (voters, left[race]) for race, voters in sizes.items()}
        whole = tuple(map(sum, zip(*groups.values(), strict=True)))
        lists += a_list(f"{i:05}", {"ALL": whole, **groups}, hide=hide)
    scores = [SCORE | {"county_fips_2022": f"{i:05}"} for i in range(len(counties))]
    given = {
        "voter_removal_scores": source("voter_removal_scores", scores),
        "voter_list_changes": source("voter_list_changes", lists),
    }
    chosen = ", ".join((KEYS[1], RATE, *GAPS))
    found = duck(given).execute(f"SELECT {chosen} FROM ({duck_sql('voter_roll_churn')})").fetchall()
    # The counties that look alike by the rate alone, and by the gaps, or that there are none, as well.
    by_rate, alike = defaultdict(list), defaultdict(list)
    small = set(range(1, 11))
    for county, rate, *gaps in found:
        case, left = counties[int(county)]
        # Whoever knows how large a group is needs only one of its two numbers.
        others = [(n, CASES[case][1][race] - n) for race, n in left.items() if race not in THREE]
        for seen in (None, tuple(None if {*both} <= small else both for both in others)):
            by_rate[case, seen, rate].append(left)
            alike[case, seen, rate, *gaps].append(left)
    blank = 0
    for (case, seen, rate, *gaps), ways in alike.items():
        assert gaps.count(None) != 1, "one gap alone tells that the other group is small"
        blank += None in gaps
        for race, voters in CASES[case][1].items():
            left, before = ({w[race] for w in some} for some in (ways, by_rate[case, seen, rate]))
            for possible in (left, {voters - n for n in left}):
                told = len(possible) == 1 and possible <= small and len(before) > 1
                assert not told, (CASES[case], seen, race, ways)
            # Without gaps, at least the ten small numbers stay possible, or as many as the rate alone allows.
            enough = None not in gaps or len(left) >= min(len(before), 10)
            assert enough, (CASES[case], seen, race, ways)
    assert len(found) == len(counties) and blank > 50 and len(alike) - blank > 50


def test_every_way_off_the_list_counts_as_a_removal(build) -> None:
    [removed, stayed] = a_list("37001", {"ALL": (970, 20)})
    lists = [
        removed,
        stayed,
        removed | {"change": "inactive_to_dropped_from_file", "voters": 30},
        # Someone new wasn't on the first copy, so can't have left it.
        removed | {"change": "new_registrant", "voters": 400},
    ]
    found = churn(build, [SCORE | {"county_fips_2022": "37001"}], lists, (RATE, *MODEL))
    assert found == {(2026, "37001"): (0.05, *SHOWN)}


# A county's two copies of its list, next to an upstream rate of 5% over 30 days: the rate, the model's numbers, and the terms.
CHECKED = {
    "no lists": ({}, (None, *WITHHELD, None)),
    "5 of 100 left": ({"ALL": (100, 5)}, (None, *WITHHELD, "CC0-1.0")),
    "50 of 1,000 left": ({"ALL": (1000, 50)}, (0.05, *SHOWN, "CC0-1.0")),
    # The model's numbers are made from an upstream 5%, so they stand for some other count of voters.
    "the lists give 10%": ({"ALL": (1000, 100)}, (0.1, *WITHHELD, "CC0-1.0")),
}


def test_a_rate_from_voter_lists_needs_the_lists_to_show_enough_voters(build) -> None:
    counties = {f"3700{2 * i + 1}": case for i, case in enumerate(CHECKED)}
    survey = {"Year": 2024, "source": "eavs_a12_national", "county_fips_2022": "37001"}
    scores = [SCORE | {"county_fips_2022": county} for county in counties] + [SCORE | survey]
    lists = [r for county, case in counties.items() for r in a_list(county, CHECKED[case][0])]
    expected = {(2026, county): CHECKED[case][1] for county, case in counties.items()}
    found = churn(build, scores, lists, (RATE, *MODEL, TERMS))
    assert found == expected | {(2024, "37001"): (0.05, *SHOWN, "EAVS_PUBLIC_DOMAIN")}

    # The scores that we publish keep the ones that the lists confirm, and the survey's.
    found = churn(build, scores, lists, PUBLISHED, "sentinel_churn_anomaly_scores")
    nothing = (None, *WITHHELD)
    assert found == {(2026, county): nothing for county in counties} | {
        (2026, "37005"): (0.05, *SHOWN),
        (2024, "37001"): (0.05, *SHOWN),
    }


def test_lists_that_nobody_left_confirm_no_rate(build) -> None:
    """A rate of 0.0000008 is one voter of 1,250,000. It is close to 0, but it isn't what these lists show."""
    lists = a_list("37001", {"ALL": (1_250_000, 0)}) + a_list("37003", {"ALL": (1_250_000, 0)})
    scores = [
        SCORE | {"county_fips_2022": county, "removal_rate": rate}
        for county, rate in (("37001", 0.0000008), ("37003", 0.0))
    ]
    zero = (0.0, *WITHHELD)
    found = churn(build, scores, lists, (RATE, *MODEL))
    assert found == {(2026, "37001"): zero, (2026, "37003"): zero}
    found = churn(build, scores, lists, PUBLISHED, "sentinel_churn_anomaly_scores")
    assert set(found.values()) == {(None, *WITHHELD)}


def test_one_voter_more_or_less_is_another_rate(build) -> None:
    """In a county of 1,250,000, rates that differ by less than one in a million can stand for different voters."""
    lists = a_list("37001", {"ALL": (1_250_000, 62_500)}) + a_list(
        "37003", {"ALL": (1_250_000, 62_501)}
    )
    scores = [SCORE | {"county_fips_2022": county} for county in ("37001", "37003")]
    found = churn(build, scores, lists, (RATE, *MODEL))
    assert found == {(2026, "37001"): (0.05, *SHOWN), (2026, "37003"): (62_501 / 1_250_000, *WITHHELD)}  # fmt: skip


def test_a_score_is_checked_only_against_lists_as_many_days_apart(build) -> None:
    county = {"ALL": (1000, 50), "WHITE": (400, 20), "BLACK": (300, 15), "HISPANIC": (300, 15)}
    last_year = ("2025-12-14", "2026-12-14")
    earlier = {race: (voters, 4 * left) for race, (voters, left) in county.items()}
    lists = [
        # Thirty days can't confirm a score that covers a year.
        *a_list("37001", county),
        # With both, the year's copies count, and nobody is counted twice.
        *a_list("37003", earlier),
        *a_list("37003", county, last_year),
        # Two months of the same year: the score doesn't say which one it is from.
        *a_list("37005", county),
        *a_list("37005", county, ("2026-09-14", "2026-10-14")),
        # The same month of the year before.
        *a_list("37007", county, ("2025-11-14", "2025-12-14")),
    ]
    dates = ("sentinel_snapshot_t0_date", "sentinel_snapshot_t1_date")
    days = {"37001": 365, "37003": 365, "37005": 30, "37007": 30}
    scores = [SCORE | {"county_fips_2022": fips, "days": n} for fips, n in days.items()]
    found = churn(build, scores, lists, (RATE, *GAPS, *MODEL, *dates, TERMS))
    nothing = (None, *NO_GAPS, *WITHHELD, None, None, None)
    assert found == {
        (2026, "37001"): nothing,
        (2026, "37003"): (0.05, 0.0, 0.0, *SHOWN, *last_year, "CC0-1.0"),
        (2026, "37005"): nothing,
        (2026, "37007"): nothing,
    }
    found = churn(build, scores, lists, PUBLISHED, "sentinel_churn_anomaly_scores")
    assert found == {(2026, fips): (None, *WITHHELD) for fips in days} | {
        (2026, "37003"): (0.05, *SHOWN)
    }


def test_the_surveys_rate_confirms_no_score_from_a_voter_list(build) -> None:
    """The survey gave the same rate for this county and year. No copies of a list do."""
    scores = [SCORE | {"Year": 2024, "county_fips_2022": "37001"}]
    found = churn(build, scores, [], PUBLISHED, "sentinel_churn_anomaly_scores")
    assert found == {(2024, "37001"): (None, *WITHHELD)}


def test_lists_with_two_sets_of_terms_or_rows_without_any_have_none(build) -> None:
    """The first one in the alphabet, or the only one there is, would pass for the terms of all the rows."""
    whole, white, other = {"ALL": (1000, 50)}, {"WHITE": (1000, 50)}, {"license": "CC-BY-NC-4.0"}
    unknown, blank = {"license": None}, {"license": ""}

    def with_terms(county: str, *terms: dict) -> list[dict]:
        [removed, stayed] = a_list(county, whole)
        return [removed, stayed | terms[0], *(row | terms[1] for row in a_list(county, white))]

    cases = [(other, {}), ({}, other), (unknown, {}), ({}, unknown), (blank, {}), ({}, blank)]
    lists = [r for i, terms in enumerate(cases) for r in with_terms(f"3700{i}", *terms)]
    lists += [row | unknown for row in a_list("37006", whole)] + with_terms("37007", {}, {})
    scores = [SCORE | {"county_fips_2022": f"3700{i}"} for i in range(8)]
    found = churn(build, scores, lists, (RATE, TERMS))
    assert found.pop((2026, "37007")) == (0.05, "CC0-1.0")
    assert found == {(2026, f"3700{i}"): (0.05, None) for i in range(7)}


def test_a_row_from_the_survey_takes_nothing_from_a_voter_list_of_the_same_year(build) -> None:
    """The survey is in the public domain. A list has its own terms, so none of its numbers may stand under the survey's."""
    groups = {"ALL": (1000, 120), **THREE}
    survey = SCORE | {"source": "eavs_a12_national", "county_fips_2022": "37001"}
    scores = [survey, SCORE | {"county_fips_2022": "37003", "removal_rate": 0.12}]
    lists = a_list("37001", groups) + a_list("37003", groups)
    columns = (
        *GAPS,
        "sentinel_race_disparity_source",
        "sentinel_race_taxonomy_vintage",
        "sentinel_snapshot_t0_date",
        "sentinel_snapshot_t1_date",
        RATE,
        TERMS,
    )
    found = churn(build, scores, lists, columns)
    assert found == {
        (2026, "37001"): (*[None] * 6, 0.05, "EAVS_PUBLIC_DOMAIN"),
        (2026, "37003"): (*THE_GAPS, "self_reported", "state_voter_file_legacy", *A_MONTH, 0.12, "CC0-1.0"),
    }  # fmt: skip
