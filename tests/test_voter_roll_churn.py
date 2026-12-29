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


def a_list(county: str, groups: dict[str, tuple[int, int]], dates=A_MONTH) -> list[dict]:
    """A county's rows: for all its voters and for each race, how many were on the first copy, and how many had left the last."""
    row = {"county_fips_2022": county, "first_date": dates[0], "last_date": dates[1]}
    row |= {"is_hidden": False, "license": "CC0-1.0"}
    return [
        row | {"race": race, "change": f"active_to_{change}", "voters": n}
        for race, (voters, removed) in groups.items()
        for change, n in (("removed", removed), ("active", voters - removed))
        if n
    ]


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
ALL_BUT = {"WHITE": (500, 50), "BLACK": (400, 50)}
# Voters on the first copy and how many of them left, for the county and by race, with the county's rate and its two gaps.
COUNTIES = {
    # What the lists show, however few or many voters are in a group.
    "every group is large": (
        {"ALL": (1000, 115), "WHITE": (500, 50), "BLACK": (300, 30), "HISPANIC": (100, 20), "ASIAN_PI": (100, 15)},
        0.115, in_points("50/500", "30/300", "20/100"),
    ),
    "nobody is left over": ({"ALL": (110, 11), "WHITE": (60, 0), "BLACK": (50, 11)}, 0.1, in_points("0/60", "11/50", None)),
    "no one else left the list": (
        {"ALL": (1000, 100), "WHITE": (500, 50), "BLACK": (400, 50), "OTHER": (100, 0)},
        0.1, in_points("50/500", "50/400", None),
    ),
    "a small group hides among others": (
        {"ALL": (1000, 50), "WHITE": (515, 15), "BLACK": (315, 15), "ASIAN_PI": (135, 15), "AIAN": (35, 5)},
        0.05, in_points("15/515", "15/315", None),
    ),
    "too few removals in one of the two gaps": (
        {"ALL": (1000, 105), "WHITE": (500, 50), "BLACK": (300, 30), "HISPANIC": (50, 5), "ASIAN_PI": (150, 20)},
        0.105, in_points("50/500", "30/300", None),
    ),
    "of two that add up to 12 one could be 11": (
        {"ALL": (1000, 112), **ALL_BUT, "HISPANIC": (50, 6), "ASIAN_PI": (50, 6)}, 0.112, in_points("50/500", "50/400", None),
    ),
    # What a reader could work out from the county's total and a gap.
    "7 removals, as 50/401 and 50/503 are the only whole numbers that fit the gap": (
        {"ALL": (1000, 107), "WHITE": (503, 50), "BLACK": (401, 50), "HISPANIC": (50, 3), "ASIAN_PI": (46, 4)}, 0.107, NO_GAPS,
    ),
    "7 removals in two hidden groups": ({"ALL": (1000, 107), **ALL_BUT, "HISPANIC": (50, 3), "ASIAN_PI": (50, 4)}, 0.107, NO_GAPS),
    "a group that nobody left hides nothing": ({"ALL": (1000, 103), **ALL_BUT, "HISPANIC": (50, 3), "OTHER": (50, 0)}, 0.103, NO_GAPS),
    "two that add up to 11 are each under 11": ({"ALL": (1000, 111), **ALL_BUT, "HISPANIC": (50, 6), "ASIAN_PI": (50, 5)}, 0.111, NO_GAPS),
    "one group alone is what is left over": ({"ALL": (1000, 105), **ALL_BUT, "HISPANIC": (100, 5)}, 0.105, NO_GAPS),
    "14 left, and only 4 of them can be of the other race, so 10 or more were Hispanic": (
        {"ALL": (964, 114), **ALL_BUT, "HISPANIC": (60, 10), "OTHER": (4, 4)}, 114 / 964, NO_GAPS,
    ),
    "everyone in a small group left, as did everyone else left over": (
        {"ALL": (924, 124), **ALL_BUT, "AIAN": (4, 4), "OTHER": (20, 20)}, 124 / 924, NO_GAPS,
    ),
    "8 voters are left over": ({"ALL": (908, 100), **ALL_BUT, "OTHER": (8, 0)}, 100 / 908, NO_GAPS),
    "5 voters who stayed are left over": ({"ALL": (940, 135), **ALL_BUT, "HISPANIC": (20, 18), "OTHER": (20, 17)}, 135 / 940, NO_GAPS),
    "the groups have more voters than the county": ({"ALL": (800, 107), **ALL_BUT}, 107 / 800, NO_GAPS),
    # Groups that are too small themselves.
    "4 white voters": ({"ALL": (1000, 110), "WHITE": (4, 0), "BLACK": (496, 60), "HISPANIC": (500, 50)}, 0.11, NO_GAPS),
    "5 Black voters left": ({"ALL": (1000, 105), "WHITE": (500, 100), "BLACK": (500, 5)}, 0.105, NO_GAPS),
    "3 Black voters stayed": ({"ALL": (1000, 62), "WHITE": (985, 50), "BLACK": (15, 12)}, 0.062, NO_GAPS),
    "a county that 5 voters left": ({"ALL": (100, 5), "WHITE": (100, 5)}, None, NO_GAPS),
    "a county that 95 of 100 left": ({"ALL": (100, 95), "WHITE": (60, 60), "BLACK": (40, 35)}, None, NO_GAPS),
    "a county where 3 stayed": ({"ALL": (15, 12)}, None, NO_GAPS),
    "a county of 10": ({"ALL": (10, 0)}, None, NO_GAPS),
    "a county of 11 that nobody left": ({"ALL": (11, 0)}, 0.0, NO_GAPS),
}  # fmt: skip


def test_no_gap_gives_a_small_group_away(build) -> None:
    counties = {f"37{i:03}": case for i, case in enumerate(COUNTIES)}
    scores = [SCORE | {"county_fips_2022": county} for county in counties]
    lists = [r for county, case in counties.items() for r in a_list(county, COUNTIES[case][0])]
    found = churn(build, scores, lists, (RATE, *GAPS))
    assert {counties[county]: row for (_, county), row in found.items()} == {
        case: (rate and pytest.approx(rate), *gaps) for case, (_, rate, gaps) in COUNTIES.items()
    }


def test_a_number_that_the_source_hides_leaves_no_rate_and_no_gap(build) -> None:
    """Every sum with a hidden number is unknown, however large the rest of it is. A mark or a missing number is enough to hide it."""
    county = {
        "ALL": (2000, 200),
        **ALL_BUT,
        "HISPANIC": (100, 20),
        "OTHER": (500, 45),
        "AIAN": (500, 35),
    }
    one_other = {"ALL": (1000, 130), **ALL_BUT, "OTHER": (100, 30)}

    def hiding(race: str, fips: str, groups: dict, voters=None, is_hidden=True) -> list[dict]:
        rows = a_list(fips, groups)
        hidden = {"change": "inactive_to_removed", "voters": voters, "is_hidden": is_hidden}
        return [*rows, next(row for row in rows if row["race"] == race) | hidden]

    lists = [
        *hiding("ALL", "37001", county),
        *hiding("BLACK", "37003", county, is_hidden=False),
        *hiding("BLACK", "37009", county, voters=50),
        *hiding("OTHER", "37005", county),
        # One group alone is left over, so the number that is hidden could be worked out from the rest.
        *hiding("OTHER", "37007", one_other),
    ]
    scores = [SCORE | {"county_fips_2022": f"3700{i}"} for i in (1, 3, 5, 7, 9)]
    assert churn(build, scores, lists, (RATE, *GAPS)) == {
        (2026, "37001"): (None, *NO_GAPS),
        (2026, "37003"): (0.1, *in_points("50/500", None, "20/100")),
        (2026, "37005"): (0.1, *in_points("50/500", "50/400", "20/100")),
        (2026, "37007"): (0.13, *NO_GAPS),
        (2026, "37009"): (0.1, *in_points("50/500", None, "20/100")),
    }


def test_a_reader_who_knows_the_rule_cannot_tell_how_many_of_a_small_group_left() -> None:
    """Makes a county for every way in which voters can have left groups of these sizes. Counties that look alike in the table
    are what a reader can't tell apart, who knows how large each group is, how the table is made, and all about the others."""
    compared, others = {"WHITE": (100, 20), "BLACK": (100, 30)}, ("HISPANIC", "OTHER", "AIAN")
    sizes = [(15, 12), (22, 22), (25, 4), (40, 15), (60, 4), (60, 40), (12, 4, 15), (25, 10, 12)]
    counties = [(size, left) for size in sizes for left in product(*(range(n + 1) for n in size))]
    lists = []
    for i, (size, left) in enumerate(counties):
        groups = compared | dict(zip(others, zip(size, left, strict=True), strict=False))
        whole = tuple(map(sum, zip(*groups.values(), strict=True)))
        lists += a_list(f"{i:05}", {"ALL": whole, **groups})
    scores = [SCORE | {"county_fips_2022": f"{i:05}"} for i in range(len(counties))]
    given = {
        "voter_removal_scores": source("voter_removal_scores", scores),
        "voter_list_changes": source("voter_list_changes", lists),
    }
    chosen = ", ".join((KEYS[1], RATE, *GAPS))
    found = duck(given).execute(f"SELECT {chosen} FROM ({duck_sql('voter_roll_churn')})").fetchall()
    alike = defaultdict(list)
    for county, rate, *gaps in found:
        size, left = counties[int(county)]
        if gaps != [None, None]:
            alike[size, rate, *gaps].append(left)
    for (size, *_), ways in alike.items():
        for voters, left in zip(size, map(set, zip(*ways, strict=True)), strict=True):
            for possible in (left, {voters - n for n in left}):
                assert len(possible) > 1 or not 1 <= min(possible) <= 10, (size, ways)
    # A missing Hispanic gap tells that few left, or few stayed. That still leaves ten numbers or more to choose from.
    choices = [len({left for left, *_ in ways}) for (*_, gap), ways in alike.items() if gap is None]
    assert min(choices) >= 10
    assert len(found) == len(counties) and len(choices) > 50 and len(alike) - len(choices) > 50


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
    county = {"ALL": (1000, 50), "WHITE": (500, 25), "BLACK": (500, 25)}
    last_year = ("2025-12-14", "2026-12-14")
    earlier = {"ALL": (1000, 200), "WHITE": (500, 100), "BLACK": (500, 100)}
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
        (2026, "37003"): (0.05, 0.0, None, *SHOWN, *last_year, "CC0-1.0"),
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


def test_lists_with_two_sets_of_terms_name_neither(build) -> None:
    """The first one in the alphabet would pass for the terms of all the rows."""
    whole, white, other = {"ALL": (1000, 50)}, {"WHITE": (1000, 50)}, {"license": "CC-BY-NC-4.0"}
    [removed, stayed] = a_list("37001", whole)
    by_race = [row | other for row in a_list("37003", white)]
    lists = [removed, stayed | other, *a_list("37003", whole), *by_race]
    scores = [SCORE | {"county_fips_2022": county} for county in ("37001", "37003")]
    found = churn(build, scores, lists, (RATE, TERMS))
    assert found == dict.fromkeys(((2026, "37001"), (2026, "37003")), (0.05, None))


def test_a_row_from_the_survey_takes_nothing_from_a_voter_list_of_the_same_year(build) -> None:
    """The survey is in the public domain. A list has its own terms, so none of its numbers may stand under the survey's."""
    groups = {"ALL": (1000, 115), **ALL_BUT, "HISPANIC": (100, 15)}
    survey = SCORE | {"source": "eavs_a12_national", "county_fips_2022": "37001"}
    scores = [survey, SCORE | {"county_fips_2022": "37003", "removal_rate": 0.115}]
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
    gaps = in_points("50/500", "50/400", "15/100")
    assert found == {
        (2026, "37001"): (*[None] * 6, 0.05, "EAVS_PUBLIC_DOMAIN"),
        (2026, "37003"): (*gaps, "self_reported", "state_voter_file_legacy", *A_MONTH, 0.115, "CC0-1.0"),
    }  # fmt: skip
