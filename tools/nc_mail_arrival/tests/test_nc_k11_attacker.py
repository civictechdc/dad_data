"""Play the reader who subtracts: can the published table prove that a race's count is 1 to 10?

The attack knows what is published, the county's own totals, and that ballots add up. It shares no
code with `suppression.py`, so it can notice what the engine's own checks agree to miss.
"""

from __future__ import annotations

from datetime import date
import random
from typing import Any

import pandas as pd
import pytest

import reingest_nc_mail_dates as nc_mod
from suppression import suppress_nc_mail_race_k11


def arrived(start: int, end: int) -> str:
    """Ballots dated by day 7 (0 to 1), then by day 3, 1 and 0 (1 to 4), or later (4 to 5)."""
    return f"arrived {start}-{end}"


# Every count splits into two: whole, part, rest.
SPLITS = (
    ("sent", "returned", "never returned"),
    ("returned", "accepted", "rejected"),
    ("accepted", "cured", "not cured"),
    ("rejected", "late", "not late"),
    ("rejected", "defect", "no defect"),
    ("not late", "defect", "other"),
    ("no defect", "late", "other"),
    ("returned", arrived(0, 5), "undated"),
    *(
        (arrived(start, end), arrived(start, cut), arrived(cut, end))
        for start in range(5)
        for cut in range(start + 1, 5)
        for end in range(cut + 1, 6)
    ),
)
NAMES = tuple(dict.fromkeys(name for split in SPLITS for name in split))
COUNTS = {
    "sent": "ballots_sent",
    "returned": "ballots_returned",
    "accepted": "ballots_accepted",
    "cured": "ballots_cured",
    "rejected": "ballots_rejected_total",
    "late": "rej_postal_late",
    "defect": "rej_signature_witness_envelope",
}
SHARES = {
    arrived(0, 1): "share_arrived_by_t7",
    arrived(0, 2): "share_arrived_by_t3",
    arrived(0, 3): "share_arrived_by_t1",
    arrived(0, 4): "share_arrived_by_t0",
}
RATES = {"late": "late_rejection_rate", "defect": "signature_witness_defect_rate"}
Race = dict[str, int]


def race(
    sent: int,
    returned: int,
    *,
    late: int = 0,
    defect: int = 0,
    other: int = 0,
    cured: int = 0,
    by_date: tuple[int, ...] | None = None,
) -> Race:
    """One race's counts. `by_date` holds arrivals by day 7, 3, 1 and 0, then later ones."""
    dates = by_date or (returned, 0, 0, 0, 0)
    row = {"sent": sent, "returned": returned, "late": late, "defect": defect, "cured": cured}
    row |= {"other": other, "rejected": late + defect + other}
    row["accepted"] = returned - row["rejected"]
    row |= {arrived(a, b): sum(dates[a:b]) for a in range(5) for b in range(a + 1, 6)}
    for whole, part, rest in SPLITS:
        row[rest] = row[whole] - row[part]
        assert row[rest] >= 0, (whole, part, row)
    return row


def raw_table(counties: list[list[Race]]) -> pd.DataFrame:
    """The table as the pipeline builds it, before anything is hidden."""

    def ratio(part: int, whole: int) -> float | None:
        return round(part / whole, 6) if whole else None

    return pd.DataFrame(
        {
            "Year": 2024,
            "county_fips_2022": f"{county:05d}",
            "mail_channel": "domestic_mail",
            "race": f"R{number}",
            "ethnicity": "E",
            **{column: row[name] for name, column in COUNTS.items()},
            "arrived_post_eday": row[arrived(4, 5)],
            "returned_with_dates": row[arrived(0, 5)],
            **{column: ratio(row[name], row[arrived(0, 5)]) for name, column in SHARES.items()},
            **{column: ratio(row[name], row["returned"]) for name, column in RATES.items()},
        }
        for county, rows in enumerate(counties)
        for number, row in enumerate(rows)
    )


def small_counts(rows: list[Race], published: pd.DataFrame) -> set[tuple[str, tuple[int, ...]]]:
    """What one county's rows and totals give away: each small count and the races it is about.

    For one race, the count must be 1 to 10. For several, the total is so low that each count is 1
    to 10 for a reader who knows that each has at least one, including undated returns
    (``ballots_returned - returned_with_dates``) recoverable from arrival-share denominators.
    """
    if (published["race"] == "ALL_SUPPRESSED").any():
        return set()  # one row for the whole county says nothing about any race
    total = {name: sum(row[name] for row in rows) for name in NAMES}
    everyone = range(len(rows))
    low = {(name, i): 0 for name in NAMES for i in everyone}
    high = {(name, i): total[name] for name, i in low}

    def learn(name: str, i: int, least: int, most: int) -> None:
        low[name, i] = max(low[name, i], least)
        high[name, i] = min(high[name, i], most)
        assert low[name, i] <= rows[i][name] <= high[name, i], "the attack itself is wrong"

    by_race = published.set_index("race")
    for i in everyone:
        shown = by_race.loc[f"R{i}"].dropna()
        for name in (name for name, column in COUNTS.items() if column in shown):
            learn(name, i, int(shown[COUNTS[name]]), int(shown[COUNTS[name]]))
        for names, whole in ((SHARES, arrived(0, 5)), (RATES, "returned")):
            for name in (name for name, column in names.items() if column in shown):
                # A share can pin down what it is a share of: 0.454545 is 5 of 11 or 10 of 22.
                learn(whole, i, rows[i][whole], rows[i][whole])
                part = round(shown[names[name]] * rows[i][whole])
                learn(name, i, part, part)

    known = None
    while known != (known := (sum(low.values()), sum(high.values()))):
        for i in everyone:
            for whole, part, rest in SPLITS:
                learn(whole, i, low[part, i] + low[rest, i], high[part, i] + high[rest, i])
                learn(part, i, low[whole, i] - high[rest, i], high[whole, i] - low[rest, i])
                learn(rest, i, low[whole, i] - high[part, i], high[whole, i] - low[part, i])
        for name in NAMES:
            for i in everyone:
                others = [(name, j) for j in everyone if j != i]
                least = total[name] - sum(high[other] for other in others)
                learn(name, i, least, total[name] - sum(low[other] for other in others))
    found = set()
    for name in NAMES:
        found |= {(name, (i,)) for i in everyone if low[name, i] >= 1 and high[name, i] <= 10}
        unsure = tuple(i for i in everyone if low[name, i] < high[name, i])
        some = [rows[i][name] for i in unsure if rows[i][name]]
        if some and len(unsure) < len(rows) and sum(some) - (len(some) - 1) <= 10:
            found.add((name, unsure))
    return found


HEALTHY = [
    race(400, 300, late=30, defect=40, cured=50, by_date=(90, 60, 50, 60, 40)),
    race(500, 350, late=40, defect=50, cured=60, by_date=(100, 70, 60, 70, 50)),
]


@pytest.mark.parametrize(
    ("small", "county"),
    [
        ("never returned", [race(100, 96), *HEALTHY]),
        ("not cured", [race(200, 96, cured=93), *HEALTHY]),
        ("other", [race(200, 100, late=15, defect=20, other=5), *HEALTHY]),
        (arrived(0, 4), [race(200, 100, by_date=(5, 0, 0, 0, 95)), *HEALTHY]),
        (arrived(0, 1), [race(200, 100, by_date=(4, 30, 30, 36, 0)), *HEALTHY]),
        (arrived(2, 5), [race(200, 100, by_date=(50, 46, 4, 0, 0)), *HEALTHY]),
        (arrived(1, 2), [race(200, 100, by_date=(50, 3, 30, 17, 0)), *HEALTHY]),
        (arrived(1, 3), [race(200, 100, by_date=(50, 0, 3, 47, 0)), *HEALTHY]),
        # 2 of the 24 returned have no date. The share 10/22 would pass for 11 of 24.
        (arrived(0, 1), [race(60, 24, by_date=(10, 12, 0, 0, 0)), *HEALTHY]),
        # 1 undated return (Lenoir/Union pattern): denominator search on share_arrived_by_t*
        # recovers returned_with_dates = ballots_returned - 1 and pinpoints the sole undated voter.
        ("undated", [race(150, 98, by_date=(63, 22, 10, 2, 0)), *HEALTHY]),
        ("undated", [race(250, 217, by_date=(114, 47, 34, 21, 0)), *HEALTHY]),
        # The county row repeats an only race.
        (arrived(0, 1), [race(15, 15, by_date=(6, 3, 2, 4, 0))]),
        # The two hidden races had no rejections, so the county's 3 late ones are all the first's.
        ("late", [race(133, 133, late=3, defect=12, cured=21), race(103, 97), race(143, 137)]),
        # Accepted is hidden for the first two. The county still tells that they share 3 not cured.
        ("not cured", [race(90, 60, late=8, cured=49), race(90, 60, late=9, cured=51), *HEALTHY]),
    ],
)
def test_a_small_count_can_be_read_before_suppression_and_not_after(
    small: str, county: list[Race]
) -> None:
    raw = raw_table([county])
    assert (small, (0,)) in small_counts(county, raw)
    assert small_counts(county, suppress_nc_mail_race_k11(raw)) == set()
    # Leaving a count out does not hide it if its share is there.
    counts = ["arrived_post_eday", "rej_postal_late", "rej_signature_witness_envelope"]
    assert small_counts(county, suppress_nc_mail_race_k11(raw.drop(columns=counts))) == set()


def test_the_attack_recovers_hidden_cells_from_the_county_total() -> None:
    county = [race(200, 96, cured=3), race(200, 96, cured=4), *HEALTHY]
    table = raw_table([county]).astype({"ballots_cured": object})
    table.loc[0, "ballots_cured"] = pd.NA
    assert small_counts(county, table) == {("cured", (0,)), ("cured", (1,))}
    table.loc[1, "ballots_cured"] = pd.NA
    assert small_counts(county, table) == {("cured", (0, 1))}


def test_no_more_is_hidden_than_needed() -> None:
    # 4 and 5 sent are too few to hide each other. The race with 30 is the smallest that helps.
    table = suppress_nc_mail_race_k11(raw_table([[race(4, 0), race(5, 0), race(30, 15), *HEALTHY]]))
    assert table["race"][table["k_suppressed"]].tolist() == ["R0", "R1", "R2"]
    # Hiding the second race's 0 would not hide the first one's 3. The third one's 50 does.
    county = [race(200, 96, cured=3), race(100, 60), *HEALTHY]
    table = suppress_nc_mail_race_k11(raw_table([county]))
    assert table["ballots_cured"].isna().tolist() == [True, False, True, False]


def test_random_counties_give_nothing_away_and_still_say_something() -> None:
    rng = random.Random(20261228)

    def part(whole: int) -> int:
        few, some = min(whole, rng.randint(0, 12)), rng.randint(0, whole)
        return rng.choice((0, whole, few, whole - few, some, some, some, some))

    def random_race() -> Race:
        sent = rng.choice((rng.randint(0, 15), rng.randint(20, 100), rng.randint(100, 900)))
        returned = part(sent)
        late = part(returned) // 2
        defect = part(returned - late) // 2
        other = rng.choice((0, 0, part(returned - late - defect) // 4))
        left, by_date = returned - rng.choice((0, 0, min(returned, rng.randint(1, 30)))), []
        for _ in range(4):
            by_date.append(part(left))
            left -= by_date[-1]
        return race(
            sent,
            returned,
            late=late,
            defect=defect,
            other=other,
            cured=part(returned - late - defect - other),
            by_date=(*by_date, left),
        )

    counties = [[random_race() for _ in range(rng.randint(1, 6))] for _ in range(300)]
    raw = raw_table(counties)
    table = suppress_nc_mail_race_k11(raw)
    before, after = (
        [
            small_counts(rows, frame[frame["county_fips_2022"] == f"{n:05d}"])
            for n, rows in enumerate(counties)
        ]
        for frame in (raw, table)
    )
    assert sum(map(bool, before)) > 250
    assert [found for found in after if found] == []
    assert table["ballots_sent"].notna().sum() > 0
    assert table["share_arrived_by_t7"].notna().sum() > 0


def test_a_county_without_small_counts_is_published_in_full() -> None:
    raw = raw_table([HEALTHY])
    table = suppress_nc_mail_race_k11(raw)
    assert not table["k_suppressed"].any()
    pd.testing.assert_frame_equal(table[raw.columns], raw, check_dtype=False)


@pytest.mark.parametrize("share", [None, float("nan"), pd.NA, True, float("inf"), -0.1, 1.2, "0.5"])
@pytest.mark.parametrize("column", [*SHARES.values(), *RATES.values()])
def test_a_missing_or_impossible_share_stops_the_build(column: str, share: Any) -> None:
    raw = raw_table([HEALTHY]).astype({column: object})
    raw.at[1, column] = share
    with pytest.raises(ValueError, match=f"{column}.*row 1"):
        suppress_nc_mail_race_k11(raw)


@pytest.mark.parametrize("dated", [None, 0, 1_100])
@pytest.mark.parametrize("day", range(4))
def test_a_share_needs_the_right_count_of_dated_returns(day: int, dated: int | None) -> None:
    """A share of .454545 is 10 of the 22 dated returns, but passes for 11 of 24 or 500 of 1,100."""
    by_date = [{day: 10, day + 1: 12}.get(when, 0) for when in range(5)]
    raw = raw_table([[race(60, 24, by_date=tuple(by_date)), *HEALTHY]])
    shares = list(SHARES.values())
    assert raw.at[0, shares.pop(day)] == 0.454545
    raw = raw.drop(columns=shares)  # nothing else gives the 10 away
    if dated is None:
        raw = raw.drop(columns="returned_with_dates")
    else:
        raw.loc[0, "returned_with_dates"] = dated
    with pytest.raises(ValueError, match="returned_with_dates"):
        suppress_nc_mail_race_k11(raw)


@pytest.mark.parametrize(
    ("column", "share"),
    [
        ("share_arrived_by_t0", 0.99),
        ("late_rejection_rate", 0.01),
        ("signature_witness_defect_rate", 0.01),
    ],
)
def test_a_share_that_contradicts_its_count_stops_the_build(column: str, share: float) -> None:
    """The count says 40 or 50, which needs no hiding. A reader of the share works out 4."""
    raw = raw_table([HEALTHY])
    raw.loc[1, column] = share
    with pytest.raises(ValueError, match=f"{column}.*row 1"):
        suppress_nc_mail_race_k11(raw)


@pytest.mark.parametrize(
    ("part", "whole"),
    [("ballots_returned", "ballots_sent"), ("ballots_cured", "ballots_accepted")],
)
def test_a_part_bigger_than_its_whole_stops_the_build(part: str, whole: str) -> None:
    raw = raw_table([HEALTHY])
    raw.loc[1, whole] = raw.loc[1, part] - 1
    with pytest.raises(ValueError, match=f"{part}.*{whole}.*row 1"):
        suppress_nc_mail_race_k11(raw)


def feed(*groups: tuple[str, int, str | None]) -> nc_mod._MailArrivalAccumulator:
    """Run ballots through the pipeline: the race, how many, and the date they came back, if any."""
    ballots = nc_mod._MailArrivalAccumulator()
    for name, count, returned_on in groups:
        for _ in range(count):
            ballots.add_mail_record(
                year=2024,
                election_date_iso="2024-11-05",
                county_fips="37001",
                county_name="ALAMANCE",
                mail_channel="domestic_mail",
                race=name,
                ethnicity="UNDESIGNATED",
                ballot_send_dt="2024-10-01",
                ballot_rtn_dt=returned_on,
                outcome="accepted" if returned_on else "unreturned",
                eday=date(2024, 11, 5),
            )
    return ballots


def test_the_pipeline_measures_shares_against_dated_returns() -> None:
    """10 of 22 dated returns is a share of .454545, which would pass for 11 of all 24 returns."""
    ballots = feed(
        ("ASIAN", 10, "2024-10-20"),
        ("ASIAN", 12, "2024-11-01"),
        ("ASIAN", 2, "no date"),
        ("ASIAN", 20, None),
        ("WHITE", 90, "2024-10-20"),
        ("WHITE", 80, "2024-11-01"),
        ("WHITE", 40, None),
    )
    table = ballots.build_county_race_k11_dataframe().set_index("race")
    assert "returned_with_dates" not in table  # it is for the engine, not for readers
    assert table["ballots_returned"].to_dict() == {"ASIAN": 24, "WHITE": 170}
    assert table["share_arrived_by_t7"].isna().all()


def test_a_race_alone_in_its_county_has_the_county_shares() -> None:
    days = ("2024-10-20", "2024-10-31", "2024-11-02", "2024-11-03", "2024-11-04", "2024-11-05")
    returned = [("WHITE", 20 + n, day) for n, day in enumerate((*days, "2024-11-08"))]
    ballots = feed(*returned, ("WHITE", 40, None))
    shares = list(SHARES.values())
    by_race = ballots.build_county_race_k11_dataframe()[shares]
    pd.testing.assert_frame_equal(by_race, ballots.build_county_dataframe()[shares])
    assert by_race.notna().all(axis=None)
