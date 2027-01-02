"""Small numbers on another office's row: found by what the total leaves for them."""

import csv
from pathlib import Path

import duckdb
import pytest
from test_survey_rules import wrong_rows

HERE = Path(__file__).parent.parent / "sources"
ASSETS = Path(__file__).parent.parent / "answers" / "assets"
OFFICES = 20

# Raw NC 2022 rows from EAVS_Time_Series_2004_2024.xlsx (survey_offices lines 28816-28937;
# Excel Sheet1 rows 28817-28938 with header row 1):
# (survey_offices line, FIPSCode, Jurisdiction_Name, pollplace_tot, pollplace_ed_tot, pollplace_ev_tot).
NC_2022_SHIFTED_POLLPLACES = [
    (28816, "3717700000", "TYRRELL COUNTY", 14, 7, 7),
    (28827, "3717900000", "UNION COUNTY", 56, 54, 2),
    (28838, "3718100000", "VANCE COUNTY", 29, 14, 15),
    (28849, "3718300000", "WAKE COUNTY", 211, 210, 1),
    (28860, "3718500000", "WARREN COUNTY", 17, 16, 1),
    (28871, "3718700000", "WASHINGTON COUNTY", 13, 7, 6),
    (28882, "3718900000", "WATAUGA COUNTY", 25, 22, 3),
    (28893, "3719100000", "WAYNE COUNTY", 33, 30, 3),
    (28904, "3719300000", "WILKES COUNTY", 31, 28, 3),
    (28915, "3719500000", "WILSON COUNTY", 27, 26, 1),
    (28926, "3719700000", "YADKIN COUNTY", 15, 14, 1),
    (28937, "3719900000", "YANCEY COUNTY", 14, 13, 1),
]


def built(
    filed: dict[int, int], change: str = "SELECT 1", mark: str = "false"
) -> duckdb.DuckDBPyConnection:
    """The table when office n has n % 4 forms from another source, and `filed` instead."""
    con = duckdb.connect()
    forms = [n % 4 for n in range(OFFICES)]
    rows = []
    for n, own in enumerate(forms):
        place = f"2022|GA|{n:010}|{n:02}|1"
        rows += [
            (place, "reg_dup", 50 + own),
            (place, "regdup_mail", 50),
            (place, "regdup_oth1", filed.get(n, own)),
        ]
    con.execute(
        "CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE)"
    )
    con.executemany("INSERT INTO survey_numbers VALUES (?, ?, ?)", rows)
    con.execute(f"""{change};
        CREATE TABLE survey_unmarked_numbers AS SELECT * FROM survey_numbers WHERE NOT ({mark});
        CREATE TABLE survey_lists AS SELECT * FROM read_csv('{HERE / "survey_lists.csv"}');
        CREATE TABLE survey_shifted_parts AS {(HERE / "survey_shifted_parts.sql").read_text()}""")
    return con


def found(filed: dict[int, int], change: str = "SELECT 1", mark: str = "false") -> list[str]:
    """The offices that the rule names."""
    return sorted(row[1] for row in wrong_rows(built(filed, change, mark), "survey_shifted_parts"))


@pytest.mark.parametrize(
    ("filed", "names"),
    [
        ({}, []),
        # Offices 1 to 4 have the number of the office before them: 0, 1, 2 and 3.
        ({1: 0, 2: 1, 3: 2, 4: 3}, ["01", "02", "03", "04"]),
        # Three offices far apart have each other's 1, 2 and 3.
        ({1: 2, 10: 3, 19: 1}, ["01", "10", "19"]),
        # Three typing errors that fit no other office.
        ({1: 7, 10: 9, 19: 8}, []),
        # Two offices are too few to tell a trade from chance.
        ({1: 3, 19: 1}, []),
    ],
)
def test_parts_on_other_rows_are_named_and_other_mistakes_are_not(filed, names):
    assert found(filed) == names


def test_offices_that_only_do_not_add_up_stay_in_the_table():
    con = built({1: 7, 10: 9, 19: 8})
    query = "SELECT office_name, number, own_number, on_other_row FROM survey_shifted_parts WHERE question = 'regdup_oth1' ORDER BY 1"
    assert con.sql(query).fetchall() == [
        ("01", 7, 1, False),
        ("10", 9, 2, False),
        ("19", 8, 3, False),
    ]


def test_one_number_that_got_lost_does_not_hide_the_others():
    # Offices 4 to 7 have the next one's number, and the first of them gives no total.
    lost = "DELETE FROM survey_numbers WHERE question = 'reg_dup' AND eavs_row_id LIKE '%|04|1'"
    assert found({4: 1, 5: 2, 6: 3, 7: 9}, lost) == ["05", "06", "07"]
    shifted_down = {5: 0, 6: 1, 7: 2, 8: 3}
    lost = "DELETE FROM survey_numbers WHERE question = 'reg_dup' AND eavs_row_id LIKE '%|08|1'"
    assert found(shifted_down, lost) == ["05", "06", "07"]


def test_marked_numbers_and_states_that_do_not_add_up_are_left_alone():
    shifted = {1: 0, 2: 1, 3: 2, 4: 3}
    assert found(shifted, mark="question = 'regdup_oth1' AND number < 9") == []
    loose = "UPDATE survey_numbers SET number = number + 5 WHERE question = 'reg_dup' AND eavs_row_id LIKE '%|1_|1'"
    assert found(shifted, loose) == []


def test_a_total_marked_as_wrong_says_nothing_about_its_parts():
    exchanged = {1: 2, 10: 3, 19: 1}
    assert found(exchanged) == ["01", "10", "19"]
    assert found(exchanged, mark="question = 'reg_dup'") == []


def _nc_2022_moved_ev_map() -> dict[str, str | None]:
    with (HERE / "survey_moved_rows.csv").open(newline="", encoding="utf-8") as handle:
        return {
            row["eavs_row_id"]: row["numbers_are_on"] or None
            for row in csv.DictReader(handle)
            if (row["eavs_row_id"] or "").startswith("2022|NC|")
            and "pollplace_ev_tot" in row["columns"].split(";")
        }


def test_nc_2022_pollplace_tot_row_shift_corrections_reconcile_shifted_rows():
    moved_ev = _nc_2022_moved_ev_map()
    by_eid = {
        f"2022|NC|{fips}|{name}|1": (line, fips, name, tot, ed, ev)
        for line, fips, name, tot, ed, ev in NC_2022_SHIFTED_POLLPLACES
    }
    assert set(moved_ev) == set(by_eid)
    mismatched: dict[str, tuple[str, int, int, int, int | None]] = {}
    unchanged: set[str] = set()
    for eid, (line, fips, name, tot, ed, raw_ev) in by_eid.items():
        assert tot == ed + raw_ev, (name, tot, ed, raw_ev)
        src_eid = moved_ev[eid]
        own_ev = None if src_eid is None else by_eid[src_eid][5]
        if own_ev is None or ed + own_ev != tot:
            mismatched[fips] = (name, tot, ed, raw_ev, None if own_ev is None else ed + own_ev)
        else:
            unchanged.add(fips)

    assert sorted(mismatched) == [
        "3717700000",
        "3717900000",
        "3718100000",
        "3718300000",
        "3718700000",
        "3718900000",
        "3719500000",
    ]
    assert sorted(unchanged) == [
        "3718500000",
        "3719100000",
        "3719300000",
        "3719700000",
        "3719900000",
    ]
    # Verify exact recomputed sums on the six recoverable counties and lost Tyrrell.
    assert mismatched["3717700000"][4] is None
    assert mismatched["3717900000"][4] == 61
    assert mismatched["3718100000"][4] == 16
    assert mismatched["3718300000"][4] == 225
    assert mismatched["3718700000"][4] == 8
    assert mismatched["3718900000"][4] == 28
    assert mismatched["3719500000"][4] == 29

    erratum_id = "NC_2022_POLLPLACE_TOT_ROW_SHIFT"
    with (ASSETS / "upstream_errata.csv").open(newline="", encoding="utf-8") as handle:
        errata = {r["erratum_id"]: r for r in csv.DictReader(handle)}
    entry = errata[erratum_id]
    assert entry["state_abbr"] == "NC"
    assert entry["years"] == "2022"
    assert entry["affected_columns"] == "pollplace_tot"
    assert entry["marks"] == "error"
    assert entry["basis"] == "contradiction"
    assert entry["places"].split(";") == sorted(mismatched)
    for fips, (_name, tot, ed, raw_ev, recomputed) in mismatched.items():
        token = f"2022|NC|{fips}: pollplace_tot={tot}, pollplace_ed_tot={ed}, filed pollplace_ev_tot={raw_ev}"
        assert token in entry["evidence_summary"], (fips, token)
        if recomputed is not None:
            assert f"recomputed {recomputed}" in entry["evidence_summary"], (fips, recomputed)

    with (ASSETS / "corrections.csv").open(newline="", encoding="utf-8") as handle:
        corr = [r for r in csv.DictReader(handle) if r["erratum_id"] == erratum_id]
    row_corr = {
        (r["FIPSCode"], r["canonical_geo_id"], r["cause"], r["action"], r["columns"])
        for r in corr
        if r["level"] == "row"
    }
    ct_corr = {
        (r["canonical_geo_id"], r["cause"], r["action"], r["columns"])
        for r in corr
        if r["level"] == "county_total"
    }
    assert not [r for r in corr if r["level"] == "state_total"]
    assert row_corr == {(f, f[:5], "rows", "blank", "pollplace_tot") for f in mismatched}
    assert ct_corr == {(f[:5], "rows", "blank", "pollplace_tot") for f in mismatched}


def test_nc_2022_pollplace_tot_added_up_again_blocks_on_lost_tyrrell_part():
    moved_ev = _nc_2022_moved_ev_map()
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    con.execute(
        """
        CREATE TABLE survey_offices (line BIGINT, "Year" BIGINT, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR);
        CREATE TABLE survey_filed (line BIGINT, question VARCHAR, number DOUBLE);
        CREATE TABLE survey_moved_answers (line BIGINT, question VARCHAR, source_line BIGINT);
        CREATE TABLE survey_added_up_again ("Year" BIGINT, "State_Abbr" VARCHAR, total VARCHAR, parts VARCHAR);
        CREATE TABLE survey_zeros_2006 (question VARCHAR, "State_Abbr" VARCHAR, counties VARCHAR);
        """
    )
    line_by_eid = {}
    for line, fips, name, tot, ed, ev in NC_2022_SHIFTED_POLLPLACES:
        line_by_eid[f"2022|NC|{fips}|{name}|1"] = line
        con.execute("INSERT INTO survey_offices VALUES (?, 2022, 'NC', ?)", [line, fips])
        con.executemany(
            "INSERT INTO survey_filed VALUES (?, ?, ?)",
            [
                (line, "pollplace_tot", tot),
                (line, "pollplace_ed_tot", ed),
                (line, "pollplace_ev_tot", ev),
            ],
        )
    for eid, src_eid in moved_ev.items():
        con.execute(
            "INSERT INTO survey_moved_answers VALUES (?, 'pollplace_ev_tot', ?)",
            [line_by_eid[eid], None if src_eid is None else line_by_eid[src_eid]],
        )
    con.execute(
        "INSERT INTO survey_added_up_again VALUES (2022, 'NC', 'pollplace_tot', 'pollplace_ed_tot;pollplace_ev_tot')"
    )
    rows = con.execute((HERE / "survey_put_right.sql").read_text(encoding="utf-8")).fetchall()
    added = {r[1]: (r[2], r[3]) for r in rows if r[4] == "added_up_again"}
    assert added == {
        28816: (
            14.0,
            None,
        ),  # Tyrrell: lost pollplace_ev_tot -> NULL breaks sums_were_mixed (6 < 7).
        28827: (56.0, 61.0),  # Union
        28838: (29.0, 16.0),  # Vance
        28849: (211.0, 225.0),  # Wake
        28871: (13.0, 8.0),  # Washington
        28882: (25.0, 28.0),  # Watauga
        28915: (27.0, 29.0),  # Wilson
    }
    numbers = sum(1 for _filed, new in added.values() if new is not None)
    totals = len(added)
    assert (numbers, totals) == (6, 7)
