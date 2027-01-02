"""Regression tests for `county_polling_places.sql` mail_marked, sites_filed/material_blank, and ratio guards."""

from pathlib import Path
import re
import shutil

import duckdb
import pyarrow as pa
import pytest

import answers
from tests.test_answer_guards import _add_macros, _duck_sql, _load_duck, _names, _run_docspec

POLL_FIELDS = _names(
    "regist_actv turnout_tot turnout_ed turnout_ev turnout_mail turnout_allmail "
    "precinct_tot pollplace_ed_tot pollplace_ev_tot pworker_tot"
)
POLL_COLS = _names(
    "Year county_fips_2022 active turnout election_day early mail precincts "
    "early_sites workers sites voters_per_site active_per_site modes_add_up"
)


def _polling_guard_inputs() -> dict[str, pa.Table]:
    """Synthetic counties covering Findings #1 & #2 plus sub-threshold and ratio-mark controls."""
    # (fips, voters, regist_actv, turnout_tot, ed, ev, mail, allmail, prec, sites, ev_sites, workers)
    specs = [
        # 99001: turnout_allmail=0 marked wrong, turnout_mail IS NULL -> mail IS NULL.
        ("99001", 1000.0, 1000.0, 700.0, 500.0, 200.0, None, 0.0, 10.0, 5.0, 1.0, 30.0),
        # 99002: summed branch (500+300+500+600=1900 <= 1.05*2000), smaller positive turnout_mail marked -> mail IS NULL.
        ("99002", 2500.0, 2500.0, 2000.0, 500.0, 300.0, 500.0, 600.0, 20.0, 10.0, 2.0, 60.0),
        # 99003: summed branch, smaller positive turnout_allmail marked -> mail IS NULL.
        ("99003", 2500.0, 2500.0, 2000.0, 500.0, 300.0, 600.0, 500.0, 20.0, 10.0, 2.0, 60.0),
        # 99004: 5% office has pollplace_ed_tot BOTH marked wrong AND impossible_sites (50/100 < 20) -> county sites IS NULL.
        ("99004", 950.0, 950.0, 500.0, 300.0, 100.0, 100.0, None, 10.0, 6.0, 1.0, 30.0),
        ("99004", 50.0, 50.0, 30.0, 20.0, 5.0, 5.0, None, 1.0, 100.0, 1.0, 2.0),
        # 99005 (Weber UT control): turnout_mail=0 marked, turnout_allmail=103138 clean -> mail=103138.0.
        (
            "99005",
            150000.0,
            150000.0,
            110000.0,
            5000.0,
            1000.0,
            0.0,
            103138.0,
            200.0,
            20.0,
            4.0,
            200.0,
        ),
        # 99006 (symmetric Weber control): turnout_mail=103138 clean, turnout_allmail=0 marked -> mail=103138.0.
        (
            "99006",
            150000.0,
            150000.0,
            110000.0,
            5000.0,
            1000.0,
            103138.0,
            0.0,
            200.0,
            20.0,
            4.0,
            200.0,
        ),
        # 99007 (sub-threshold <= 1% material_blank, Grafton NH): 0.5% office marked -> county sites & mail stand.
        ("99007", 9950.0, 9950.0, 6000.0, 3000.0, 1000.0, 2000.0, None, 100.0, 100.0, 2.0, 50.0),
        ("99007", 50.0, 50.0, 30.0, 10.0, 10.0, 10.0, None, 1.0, 1.0, 0.0, 1.0),
        # 99008: unmarked impossible_sites on 5% office (50/100 < 20, NOT in wrong_answer) -> sites=6.0 stands.
        ("99008", 950.0, 950.0, 500.0, 300.0, 100.0, 100.0, None, 10.0, 6.0, 1.0, 30.0),
        ("99008", 50.0, 50.0, 30.0, 20.0, 5.0, 5.0, None, 1.0, 100.0, 1.0, 2.0),
        # 99009: 15% office has turnout_ed & regist_actv marked -> ratios NULL (85% < 90%), sites=10.0 stands.
        ("99009", 850.0, 850.0, 500.0, 300.0, 100.0, 100.0, None, 10.0, 8.0, 1.0, 30.0),
        ("99009", 150.0, 150.0, 100.0, 60.0, 20.0, 20.0, None, 2.0, 2.0, 1.0, 5.0),
        # 99010: 5% office has turnout_ed & regist_actv marked -> 95% ratios exclude the marked office cleanly.
        ("99010", 950.0, 950.0, 500.0, 300.0, 100.0, 100.0, None, 10.0, 6.0, 1.0, 30.0),
        ("99010", 50.0, 99999.0, 30.0, 99999.0, 5.0, 5.0, None, 1.0, 1.0, 1.0, 2.0),
    ]
    marks = {
        ("99001", 1000.0): "^turnout_allmail$",
        ("99002", 2500.0): "^turnout_mail$",
        ("99003", 2500.0): "^turnout_allmail$",
        ("99004", 50.0): "^pollplace_ed_tot$",
        ("99005", 150000.0): "^turnout_mail$",
        ("99006", 150000.0): "^turnout_allmail$",
        ("99007", 50.0): "^(pollplace_ed_tot|turnout_mail)$",
        ("99009", 150.0): "^(turnout_ed|regist_actv)$",
        ("99010", 50.0): "^(turnout_ed|regist_actv)$",
    }
    rows = [
        {
            "Year": 2024,
            "State_Abbr": "AL",
            "county_fips_2022": fips,
            "voters": voters,
            "wrong_answer": marks.get((fips, voters)),
        }
        | dict(zip(POLL_FIELDS, vals, strict=True))
        for fips, voters, *vals in specs
    ]

    def total(offices: list[dict], field: str) -> float | None:
        all_voters = sum(o["voters"] for o in offices)
        filed = [o for o in offices if o[field] is not None]
        blanked = [o for o in filed if o["wrong_answer"] and re.search(o["wrong_answer"], field)]
        clean = [o for o in filed if o not in blanked]
        if sum(o["voters"] for o in clean) < 0.9 * all_voters:
            return None
        raw_sum = sum(o[field] for o in filed)
        blanked_sum = sum(o[field] for o in blanked)
        blanked_voters = sum(o["voters"] for o in blanked)
        if (raw_sum > 0 and blanked_sum > 0.01 * raw_sum) or (
            all_voters > 0 and blanked_voters > 0.01 * all_voters
        ):
            return None
        return sum(o[field] for o in clean)

    totals = []
    for fips in dict.fromkeys(row["county_fips_2022"] for row in rows):
        offices = [row for row in rows if row["county_fips_2022"] == fips]
        totals.append(
            {"Year": 2024, "State_Abbr": "AL", "county_fips_2022": fips}
            | {f"eavs_{field}": total(offices, field) for field in POLL_FIELDS}
        )
    return {
        "county_rows": pa.Table.from_pylist(rows),
        "county_totals": pa.Table.from_pylist(totals),
    }


def _assert_polling_guard_regressions(rows: dict[str, dict]) -> None:
    # Finding #2: zero-only marked turnout_allmail and summed-branch smaller positive marks.
    assert rows["99001"]["mail"] is None
    assert rows["99002"]["mail"] is None
    assert rows["99003"]["mail"] is None
    # Weber UT positive controls (both directions).
    assert rows["99005"]["mail"] == pytest.approx(103138.0)
    assert rows["99006"]["mail"] == pytest.approx(103138.0)

    # Finding #1: marked + impossible_sites on 5% office must withhold county sites total (Decision A4).
    both = rows["99004"]
    assert both["sites"] is None
    assert both["voters_per_site"] == pytest.approx(50.0)
    assert both["active_per_site"] == pytest.approx(950.0 / 6.0)

    # Sub-threshold <= 1% marked office (Grafton NH) keeps county totals intact.
    sub = rows["99007"]
    assert sub["sites"] == pytest.approx(100.0)
    assert sub["mail"] == pytest.approx(2000.0)

    # Unmarked impossible_sites on 5% office must NOT trip material_blank.
    assert rows["99008"]["sites"] == pytest.approx(6.0)

    # election_day_marked & active_marked coverage and ratio exclusion.
    r15 = rows["99009"]
    assert r15["sites"] == pytest.approx(10.0)
    assert r15["voters_per_site"] is None
    assert r15["active_per_site"] is None

    r05 = rows["99010"]
    assert r05["sites"] == pytest.approx(7.0)
    assert r05["voters_per_site"] == pytest.approx(50.0)
    assert r05["active_per_site"] == pytest.approx(950.0 / 6.0)


def test_county_polling_places_r1_guards_duckdb() -> None:
    con = duckdb.connect(config={"threads": 1})
    _add_macros(
        con, "unless", "share", "few_answered", "material_blank", "reported", "impossible_sites"
    )
    _load_duck(con, _polling_guard_inputs())
    cur = con.execute(_duck_sql("county_polling_places"))
    cols = [d[0] for d in cur.description]
    rows = {
        r[cols.index("county_fips_2022")]: dict(zip(cols, r, strict=True)) for r in cur.fetchall()
    }
    _assert_polling_guard_regressions(rows)


def test_county_polling_places_r1_guards_docspec_datafusion(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    sql = answers.expand(
        (answers.ROOT / "answers" / "tables" / "county_polling_places.sql").read_text()
    )
    out = _run_docspec(
        tmp_path,
        _polling_guard_inputs(),
        [{"name": "county_polling_places", "sql": sql}],
        [("county_polling_places", POLL_COLS, ["Year", "county_fips_2022"])],
    )
    _assert_polling_guard_regressions(
        {r["county_fips_2022"]: r for r in out["county_polling_places"]}
    )
