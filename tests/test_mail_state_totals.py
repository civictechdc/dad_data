"""State totals of mail ballots: fail-closed disclosure control, Rule-3 consistency, and contract checks."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
from test_answer_tables import _duck_answer_sql, add_functions
from test_mail_answers import _mail_sources

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "answers/contracts/mail_ballot_state_totals.json").read_text())
RULES = {rule["id"]: rule["query"] for rule in CONTRACT["schema"][0]["quality"]}

SHOWN = (1000, 800, 750, 50, True)
HIDDEN = (None, None, None, None, True)
COUNTS = ("ballots_sent", "ballots_returned", "ballots_counted", "ballots_rejected")


def _unpack_county(county: tuple) -> tuple:
    """Support 5-tuples (m, r, c, j, fits), 6-tuples (+cured), and 8-tuples (+flagged, cured, sub)."""
    if len(county) == 5:
        m, r, c, j, fits = county
        return (m, r, c, j, None, None, None, fits)
    if len(county) == 6:
        m, r, c, j, cured, fits = county
        return (m, r, c, j, None, cured, None, fits)
    if len(county) == 8:
        return county
    raise ValueError(f"Expected 5, 6, or 8 elements per county, got {len(county)}")


def totals(
    whole: tuple | None,
    counties: list[tuple],
    state: str = "GA",
    *,
    raw_counts_fit: bool | None = True,
) -> dict:
    """Build mail_ballot_state_totals from synthetic pre-mask totals and shown counties."""
    with duckdb.connect() as con:
        add_functions(con, "enough_voters", "enough_left_over", "share")
        con.execute("""
            CREATE TABLE mail_lifecycle_funnel_7state (
              "State_Abbr" VARCHAR, "Year" INT, election_id VARCHAR, election_date VARCHAR,
              mail_channel VARCHAR, issuance_regime VARCHAR, source_dataset_id VARCHAR,
              county_fips_2022 VARCHAR, funnel_identity_ok BOOLEAN,
              stage_1_requested BIGINT, stage_2_issued BIGINT,
              stage_3_mailed BIGINT, stage_4_returned BIGINT, stage_5_flagged_defect BIGINT,
              stage_6a_cured_accepted BIGINT, stage_6b_substituted_in_person BIGINT,
              stage_7_counted BIGINT, stage_8_rejected_total BIGINT,
              arrival_share_by_t7 DOUBLE, arrival_share_by_t3 DOUBLE, arrival_share_by_t1 DOUBLE,
              arrival_share_by_t0 DOUBLE, arrival_share_post_t0 DOUBLE
            );
            CREATE TABLE mail_ballots_by_status (
              "State_Abbr" VARCHAR, "Year" INT, election_id VARCHAR, mail_channel VARCHAR,
              state_mailed DOUBLE, state_returned DOUBLE, state_counted DOUBLE, state_rejected DOUBLE,
              state_counts_fit BOOLEAN
            );
            CREATE TABLE north_carolina_mail_ballots (
              "Year" INT, mail_channel VARCHAR, ballots_sent DOUBLE, ballots_returned DOUBLE,
              ballots_accepted DOUBLE, ballots_rejected_total DOUBLE
            );
        """)
        for number, county in enumerate(counties):
            m, r, c, j, flagged, cured, sub, fits = _unpack_county(county)
            con.execute(
                """
                INSERT INTO mail_lifecycle_funnel_7state (
                  "State_Abbr", "Year", election_id, election_date, mail_channel,
                  issuance_regime, source_dataset_id, county_fips_2022, funnel_identity_ok,
                  stage_3_mailed, stage_4_returned, stage_5_flagged_defect,
                  stage_6a_cured_accepted, stage_6b_substituted_in_person,
                  stage_7_counted, stage_8_rejected_total
                )
                VALUES (?, 2026, '2026_general', '2026-11-03', 'domestic_mail',
                        'no_excuse_absentee', 'file', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [state, f"{number:05}", fits, m, r, flagged, cured, sub, c, j],
            )
        if whole is not None and state == "NC":
            con.execute(
                "INSERT INTO north_carolina_mail_ballots VALUES (2026, 'domestic_mail', ?, ?, ?, ?)",
                whole,
            )
        elif whole is not None:
            con.execute(
                """
                INSERT INTO mail_ballots_by_status
                VALUES (?, 2026, '2026_general', 'domestic_mail', ?, ?, ?, ?, ?)
                """,
                [state, *whole, raw_counts_fit],
            )
        con.execute(f"CREATE TABLE answer AS {_duck_answer_sql('mail_ballot_state_totals')}")
        for name, query in RULES.items():
            assert con.execute(query.replace("${object}", "answer")).fetchone() == (0,), name
        found = con.execute("SELECT * FROM answer")
        columns = [column[0] for column in found.description]
        row = found.fetchone()
        return dict(zip(columns, row, strict=True)) if row else {}


def _rule_violations(
    rule_id: str,
    counties: list[tuple],
    answer_row: tuple,
    *,
    counts_fit: bool = True,
    return_rate: float | None = None,
    rejection_rate: float | None = None,
) -> int:
    """Evaluate a contract SQL rule directly against a planted (forced) answer row."""
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE mail_lifecycle_funnel_7state (
              "State_Abbr" VARCHAR, "Year" INT, election_id VARCHAR, mail_channel VARCHAR,
              funnel_identity_ok BOOLEAN,
              stage_1_requested BIGINT, stage_2_issued BIGINT,
              stage_3_mailed BIGINT, stage_4_returned BIGINT,
              stage_5_flagged_defect BIGINT, stage_6a_cured_accepted BIGINT,
              stage_6b_substituted_in_person BIGINT, stage_7_counted BIGINT,
              stage_8_rejected_total BIGINT,
              arrival_share_by_t7 DOUBLE, arrival_share_by_t3 DOUBLE, arrival_share_by_t1 DOUBLE,
              arrival_share_by_t0 DOUBLE, arrival_share_post_t0 DOUBLE
            );
            CREATE TABLE answer (
              "State_Abbr" VARCHAR, "Year" INT, election_id VARCHAR, mail_channel VARCHAR,
              counts_fit BOOLEAN, ballots_sent BIGINT, ballots_returned BIGINT,
              ballots_counted BIGINT, ballots_rejected BIGINT,
              return_rate DOUBLE, rejection_rate DOUBLE
            );
        """)
        for county in counties:
            m, r, c, j, flagged, cured, sub, fits = _unpack_county(county)
            con.execute(
                "INSERT INTO mail_lifecycle_funnel_7state ("
                '"State_Abbr", "Year", election_id, mail_channel, funnel_identity_ok, '
                "stage_3_mailed, stage_4_returned, stage_5_flagged_defect, "
                "stage_6a_cured_accepted, stage_6b_substituted_in_person, "
                "stage_7_counted, stage_8_rejected_total"
                ") VALUES ('GA', 2026, 'e', 'm', ?, ?, ?, ?, ?, ?, ?, ?)",
                [fits, m, r, flagged, cured, sub, c, j],
            )
        con.execute(
            "INSERT INTO answer VALUES ('GA', 2026, 'e', 'm', ?, ?, ?, ?, ?, ?, ?)",
            [counts_fit, *answer_row, return_rate, rejection_rate],
        )
        query = RULES[rule_id].replace("${object}", "answer")
        return int(con.execute(query).fetchone()[0])


@pytest.mark.parametrize("state", ["GA", "NC"])
def test_a_state_has_its_totals_although_some_counties_are_hidden(state: str) -> None:
    row = totals((3000, 2400, 2280, 120), [SHOWN, HIDDEN, HIDDEN], state)
    assert [row[name] for name in COUNTS] == [3000, 2400, 2280, 120]
    assert (row["counties"], row["counties_with_blanks"]) == (3, 2)
    assert (row["return_rate"], row["rejection_rate"]) == (0.8, 0.05)


@pytest.mark.parametrize(
    "whole,counties,given",
    [
        # With one hidden county (|S| = 1), the total is that county's exact count.
        ((2000, 1600, 1500, 100), [SHOWN, HIDDEN], (False,) * 4),
        # Seven ballots rejected, or seven neither counted nor rejected, in two hidden counties.
        ((3000, 2400, 2343, 57), [SHOWN, HIDDEN, HIDDEN], (True, False, False, False)),
        ((3000, 2400, 2273, 120), [SHOWN, HIDDEN, HIDDEN], (True, False, False, False)),
        # Residual slack boundary on rejected (|S| = 2): R = 11 -> 11 - 1 = 10 < 11 (hidden);
        # R = 12 -> 12 - 1 = 11 >= 11 (shown).
        ((3000, 2400, 2339, 61), [SHOWN, HIDDEN, HIDDEN], (True, False, False, False)),
        ((3000, 2400, 2338, 62), [SHOWN, HIDDEN, HIDDEN], (True, True, True, True)),
        # Seven of the ballots sent didn't come back. Without ballots_sent, nobody can tell.
        ((3000, 2793, 2673, 120), [SHOWN, HIDDEN, HIDDEN], (False, True, True, True)),
        # The ballots sent are shown for every county (|B| = 2, |D| = 0), so returned would reveal M_B - R_B = 7.
        (
            (3000, 2793, 2673, 120),
            [SHOWN, (1000, None, None, None, True), (1000, None, None, None, True)],
            (True, False, False, False),
        ),
        # One county hides ballots_sent and two hide outcomes: |C|=0, |B|=1, |D|=1 -> no_mailed=1, no_returned=2.
        (
            (3000, 2400, 2280, 120),
            [SHOWN, (1000, None, None, None, True), HIDDEN],
            (False, True, True, True),
        ),
        # Zero rejected residual across hidden counties unmasks j_i = 0 and locks c_i = r_i: fail closed.
        ((3000, 2400, 2350, 50), [SHOWN, HIDDEN, HIDDEN], (True, False, False, False)),
        # The state's file hides some counts itself, so nobody knows the total.
        (None, [SHOWN, HIDDEN, HIDDEN], (False,) * 4),
        # The file gives no number of rejected ballots (e.g. PA DOS / FL daily).
        (
            None,
            [(1000, 800, 750, None, True), (1000, 800, 750, None, True)],
            (True, True, True, False),
        ),
    ],
)
def test_a_total_that_gives_a_hidden_count_away_is_left_out(whole, counties, given) -> None:
    row = totals(whole, counties)
    assert tuple(row[name] is not None for name in COUNTS) == given


def test_blocker1_partial_null_bc_differencing_leaks_suppressed_and_caught() -> None:
    # Attack 1a: |B|=2, |C|=2, |D|=0 where M_B - R_B = 5 (outcomes leak M_B - R_B)
    # while M_C - R_C = 100 (sent alone is safe!).
    counties_1a = [
        SHOWN,
        (500, None, None, None, True),  # B1: true (500, 498, 460, 38)
        (500, None, None, None, True),  # B2: true (500, 497, 460, 37) -> M_B - R_B = 5
        (None, 400, 380, 20, True),  # C1: true (450, 400, 380, 20)
        (None, 400, 380, 20, True),  # C2: true (450, 400, 380, 20) -> M_C - R_C = 100
    ]
    whole_1a = (2900, 2595, 2430, 165)
    row_1a = totals(whole_1a, counties_1a)
    assert (
        row_1a["ballots_sent"],
        row_1a["ballots_returned"],
        row_1a["ballots_counted"],
        row_1a["ballots_rejected"],
    ) == (2900, None, None, None)
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_1a, whole_1a) == 1
    assert (
        _rule_violations("no_total_gives_a_hidden_count_away", counties_1a, (None, 2595, 2430, 165))
        == 1
    )

    # Attack 1b: |B|=1, |C|=2, |D|=0 where M_C - R_C = 5.
    # ballots_returned is already NULL (|B| = 1), and ballots_sent ALONE would leak M_C - R_C = 5!
    counties_1b = [
        SHOWN,
        (500, None, None, None, True),  # B1: |B| = 1 -> no_returned = 1
        (None, 400, 380, 20, True),  # C1: true mailed = 402
        (None, 400, 380, 20, True),  # C2: true mailed = 403 -> M_C - R_C = 5
    ]
    whole_1b = (2305, 2000, 1880, 120)
    row_1b = totals(whole_1b, counties_1b)
    assert [row_1b[name] for name in COUNTS] == [None, None, None, None]
    # Forcing ballots_sent alone MUST be caught by no_total_gives_a_hidden_count_away.
    assert (
        _rule_violations(
            "no_total_gives_a_hidden_count_away", counties_1b, (2305, None, None, None)
        )
        == 1
    )
    # Zero residual M_C - R_C = 0 MUST also be suppressed and caught.
    row_1b_zero = totals((2300, 2000, 1880, 120), counties_1b)
    assert row_1b_zero["ballots_sent"] is None
    assert (
        _rule_violations(
            "no_total_gives_a_hidden_count_away", counties_1b, (2300, None, None, None)
        )
        == 1
    )


def test_blocker2_residual_slack_enforced_including_nc_uocava_mail_case() -> None:
    # Attack 2a: |S| = 11 hidden counties with R_rejected = 11 -> slack 11 - 10 = 1 < 11.
    counties_11 = [SHOWN] + [HIDDEN] * 11
    whole_11 = (10000, 8000, 7939, 61)  # J_hidden = 11 across 11 counties
    row_11 = totals(whole_11, counties_11)
    assert (row_11["ballots_sent"], row_11["ballots_rejected"]) == (10000, None)
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_11, whole_11) == 1

    # Attack 2b: Real NC 2026 uocava_mail regime: |S| = 35 hidden outcome counties,
    # R_rejected = 39 -> slack 39 - 34 = 5 < 11 (MUST fail closed to NULL).
    counties_35 = [SHOWN] + [HIDDEN] * 35
    whole_35_leak = (20000, 15000, 14911, 89)  # J_hidden = 39 across 35 counties
    row_35_leak = totals(whole_35_leak, counties_35, state="NC")
    assert (
        row_35_leak["ballots_sent"],
        row_35_leak["ballots_returned"],
        row_35_leak["ballots_counted"],
        row_35_leak["ballots_rejected"],
    ) == (20000, None, None, None)
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_35, whole_35_leak) == 1

    # Exact threshold check for |S| = 35: R_rejected = 44 (slack 10) fails; R_rejected = 45 (slack 11) passes.
    whole_35_44 = (20000, 15000, 14906, 94)  # J_hidden = 44
    assert totals(whole_35_44, counties_35, state="NC")["ballots_rejected"] is None
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_35, whole_35_44) == 1
    whole_35_45 = (20000, 15000, 14905, 95)  # J_hidden = 45 -> 45 - 34 = 11
    row_35_ok = totals(whole_35_45, counties_35, state="NC")
    assert [row_35_ok[name] for name in COUNTS] == [20000, 15000, 14905, 95]
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_35, whole_35_45) == 0


def test_blocker3_zero_residual_unmasking_and_cured_chain_blocked() -> None:
    # Exact Blocker 3 counterexample:
    # A=(1000,800,750,50,cured=0), B1=(15,15,12,3,cured=12), B2=(20,20,12,8,cured=12)
    # M_B - R_B = 35 - 35 = 0 unmasks r1=15, r2=20 and chains with cured=12 to recover j1=3, j2=8.
    counties_b3 = [
        (1000, 800, 750, 50, 0, True),
        (15, None, None, None, 12, True),
        (20, None, None, None, 12, True),
    ]
    whole_b3 = (1035, 835, 774, 61)
    row_b3 = totals(whole_b3, counties_b3)
    assert [row_b3[name] for name in COUNTS] == [1035, None, None, None]
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_b3, whole_b3) == 1

    # Strengthened variant where J_hidden = 12 passes slack (12 - 1 = 11), but M_B - R_B = 0 still unmasks r_i!
    counties_b3_zero_mb = [
        (1000, 800, 750, 50, 0, True),
        (15, None, None, None, 0, True),
        (21, None, None, None, 0, True),
    ]
    whole_b3_zero_mb = (1036, 836, 774, 62)
    row_zero_mb = totals(whole_b3_zero_mb, counties_b3_zero_mb)
    assert [row_zero_mb[name] for name in COUNTS] == [1036, None, None, None]
    assert (
        _rule_violations(
            "no_total_gives_a_hidden_count_away", counties_b3_zero_mb, whole_b3_zero_mb
        )
        == 1
    )

    # Strengthened variant where M_B - R_B = 74 and J_hidden = 12 both pass slack,
    # but C_hidden - cured_in_hidden_c = 24 - 24 = 0 unmasks c1=12, c2=12!
    counties_b3_cured = [
        (1000, 800, 750, 50, 0, True),
        (50, None, None, None, 12, True),
        (60, None, None, None, 12, True),
    ]
    whole_b3_cured = (1110, 836, 774, 62)
    row_cured = totals(whole_b3_cured, counties_b3_cured)
    assert [row_cured[name] for name in COUNTS] == [1110, None, None, None]
    assert (
        _rule_violations("no_total_gives_a_hidden_count_away", counties_b3_cured, whole_b3_cured)
        == 1
    )


def test_single_hidden_county_caught_on_every_stage() -> None:
    counties = [SHOWN, HIDDEN]
    for forced in (
        (2000, None, None, None),
        (None, 1600, None, None),
        (None, None, 1500, None),
        (None, None, None, 100),
        (2000, 1600, 1500, 100),
    ):
        assert _rule_violations("no_total_gives_a_hidden_count_away", counties, forced) == 1, forced
    # Partial-NULL single hidden county on unexplained (r, c shown; j NULL in 1 county)
    partial_unexp = [SHOWN, (1000, 800, 750, None, True)]
    assert (
        _rule_violations(
            "no_total_gives_a_hidden_count_away", partial_unexp, (2000, 1600, 1500, 100)
        )
        == 1
    )
    # Zero unexplained with partial-NULL among (r, c, j) across 2 counties solves j_i = r_i - c_i!
    partial_unexp_2 = [
        SHOWN,
        (1000, 800, 750, None, True),
        (1000, 800, 750, None, True),
    ]
    assert (
        _rule_violations(
            "no_total_gives_a_hidden_count_away", partial_unexp_2, (3000, 2400, 2250, 150)
        )
        == 1
    )


def test_blocker4_rule3_inconsistent_counts_null_all_totals_and_rates() -> None:
    # FL-style contradiction: counted (810) > returned (800), funnel_identity_ok = False.
    bad_counties = [SHOWN, (1000, 800, 810, 0, False)]
    row = totals(None, bad_counties, state="FL")
    assert row["counts_fit"] is False
    assert [row[name] for name in (*COUNTS, "return_rate", "rejection_rate")] == [None] * 6
    # Single-county NV stays excluded.
    assert totals(None, [SHOWN], "NV") == {}

    # Hidden-county raw contradiction caught even when shown counties all have funnel_identity_ok=True.
    hidden_bad_ga = totals((3000, 2400, 2280, 120), [SHOWN, HIDDEN, HIDDEN], raw_counts_fit=False)
    assert hidden_bad_ga["counts_fit"] is False
    assert [hidden_bad_ga[name] for name in (*COUNTS, "return_rate", "rejection_rate")] == [
        None
    ] * 6

    # Whole-state contradiction (counted + rejected > returned) also forces counts_fit=False & NULLs.
    whole_bad = totals((3000, 2400, 2350, 100), [SHOWN, HIDDEN, HIDDEN])
    assert whole_bad["counts_fit"] is False
    assert [whole_bad[name] for name in (*COUNTS, "return_rate", "rejection_rate")] == [None] * 6

    # Contract rule fits_the_counties catches any forced non-NULL total/rate on counts_fit=False
    # AND catches falsely claiming counts_fit=True when a county has funnel_identity_ok=False.
    assert (
        _rule_violations(
            "fits_the_counties", bad_counties, (2000, 1600, 1560, 50), counts_fit=False
        )
        == 1
    )
    assert (
        _rule_violations(
            "fits_the_counties",
            bad_counties,
            (None, None, None, None),
            counts_fit=False,
            return_rate=0.8,
        )
        == 1
    )
    assert (
        _rule_violations("fits_the_counties", bad_counties, (2000, 1600, 1560, 50), counts_fit=True)
        == 1
    )
    assert (
        _rule_violations(
            "fits_the_counties", bad_counties, (None, None, None, None), counts_fit=False
        )
        == 0
    )


def test_blocker6_nc_upstream_null_never_understates_whole_state_sum() -> None:
    with duckdb.connect() as con:
        add_functions(con, "enough_voters", "enough_left_over", "share")
        con.execute("""
            CREATE TABLE mail_lifecycle_funnel_7state (
              "State_Abbr" VARCHAR, "Year" INT, election_id VARCHAR, election_date VARCHAR,
              mail_channel VARCHAR, issuance_regime VARCHAR, source_dataset_id VARCHAR,
              county_fips_2022 VARCHAR, funnel_identity_ok BOOLEAN,
              stage_1_requested BIGINT, stage_2_issued BIGINT,
              stage_3_mailed BIGINT, stage_4_returned BIGINT, stage_5_flagged_defect BIGINT,
              stage_6a_cured_accepted BIGINT, stage_6b_substituted_in_person BIGINT,
              stage_7_counted BIGINT, stage_8_rejected_total BIGINT,
              arrival_share_by_t7 DOUBLE, arrival_share_by_t3 DOUBLE, arrival_share_by_t1 DOUBLE,
              arrival_share_by_t0 DOUBLE, arrival_share_post_t0 DOUBLE
            );
            CREATE TABLE mail_ballots_by_status (
              "State_Abbr" VARCHAR, "Year" INT, election_id VARCHAR, mail_channel VARCHAR,
              state_mailed DOUBLE, state_returned DOUBLE, state_counted DOUBLE, state_rejected DOUBLE,
              state_counts_fit BOOLEAN
            );
            CREATE TABLE north_carolina_mail_ballots (
              "Year" INT, mail_channel VARCHAR, ballots_sent DOUBLE, ballots_returned DOUBLE,
              ballots_accepted DOUBLE, ballots_rejected_total DOUBLE
            );
            INSERT INTO mail_lifecycle_funnel_7state (
              "State_Abbr", "Year", election_id, election_date, mail_channel,
              issuance_regime, source_dataset_id, county_fips_2022, funnel_identity_ok,
              stage_3_mailed, stage_4_returned, stage_5_flagged_defect,
              stage_6a_cured_accepted, stage_6b_substituted_in_person,
              stage_7_counted, stage_8_rejected_total
            ) VALUES
              ('NC', 2026, '2026_general', '2026-11-03', 'domestic_mail', 'no_excuse_absentee', 'nc', '37001', true, 1000, 800, 50, 0, 0, 750, 50),
              ('NC', 2026, '2026_general', '2026-11-03', 'domestic_mail', 'no_excuse_absentee', 'nc', '37003', true, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
              ('NC', 2026, '2026_general', '2026-11-03', 'domestic_mail', 'no_excuse_absentee', 'nc', '37005', true, NULL, NULL, NULL, NULL, NULL, NULL, NULL);
            -- County 2 has an upstream NULL ballots_sent (would understate state sum if sum() were unguarded).
            INSERT INTO north_carolina_mail_ballots VALUES
              (2026, 'domestic_mail', 1000, 800, 750, 50),
              (2026, 'domestic_mail', NULL, 700, 660, 40),
              (2026, 'domestic_mail', 1500, 900, 870, 30);
        """)
        con.execute(f"CREATE TABLE answer AS {_duck_answer_sql('mail_ballot_state_totals')}")
        for name, query in RULES.items():
            assert con.execute(query.replace("${object}", "answer")).fetchone() == (0,), name
        row = con.execute(
            "SELECT ballots_sent, ballots_returned, ballots_counted, ballots_rejected FROM answer"
        ).fetchone()
        # ballots_sent MUST be NULL (upstream NULL), while complete outcome columns still publish safely.
        assert row == (None, 2400, 2280, 120)


def test_the_state_is_added_up_before_its_counties_are_hidden() -> None:
    con = _mail_sources()
    con.execute("DELETE FROM georgia_mail_ballots; DELETE FROM pa_mail_ballots_by_status")
    for county, counted, rejected in (("13001", 500, 40), ("13003", 300, 4), ("13005", 200, 3)):
        for status, ballots in (("A", counted), ("R", rejected)):
            con.execute(
                'INSERT INTO georgia_mail_ballots ("Year", county_fips_2022, county_name, ballot_style, ballot_status, status_reason, voter_count)'
                " VALUES (2026, ?, 'Test', 'ABSENTEE BY MAIL', ?, '', ?)",
                [county, status, ballots],
            )
    # Pennsylvania's file leaves small groups empty before we read it.
    con.execute("""
        INSERT INTO pa_mail_ballots_by_status VALUES
            (2026, '42101', 'Test', 'APPR', 'VOTE RECORDED', '', 50),
            (2026, '42103', 'Test', 'APPR', 'CANCELLED', 'CANC - NO SIGNATURE', NULL)
    """)
    rows = con.execute(f"""
        SELECT DISTINCT "State_Abbr", state_mailed, state_returned, state_counted, state_rejected, state_counts_fit
        FROM ({_duck_answer_sql("mail_ballots_by_status")}) WHERE "State_Abbr" IN ('GA', 'PA') ORDER BY 1
    """).fetchall()
    assert rows == [("GA", 1047, 1047, 1000, 47, True), ("PA", None, None, None, None, None)]
    hidden = con.execute(f"""
        SELECT county_fips_2022, count(*) - count(ballots) FROM ({_duck_answer_sql("mail_ballots_by_status")})
        WHERE "State_Abbr" = 'GA' GROUP BY 1 ORDER BY 1
    """).fetchall()
    assert hidden == [("13001", 0), ("13003", 2), ("13005", 2)]


def test_end_to_end_duckdb_chain_publishes_safe_states_and_blocks_all_attacks() -> None:
    """Full 4-table chain: mail_ballots_by_status -> mail_ballot_totals -> mail_lifecycle_funnel_7state -> mail_ballot_state_totals."""
    con = _mail_sources()
    add_functions(con, "enough_voters", "enough_left_over")
    # Recreate north_carolina_mail_ballots & jurisdictions with DOUBLE columns
    # (_mail_sources infers DECIMAL(3,1) from literal 10.0).
    con.execute("""
        DROP TABLE north_carolina_mail_ballots;
        CREATE TABLE north_carolina_mail_ballots (
          "Year" INT, election_date VARCHAR, county_fips_2022 VARCHAR, county_name VARCHAR,
          mail_channel VARCHAR, ballots_requested DOUBLE, ballots_sent DOUBLE,
          ballots_returned DOUBLE, ballots_flagged_defect DOUBLE, ballots_cured DOUBLE,
          ballots_substituted_in_person DOUBLE, ballots_accepted DOUBLE,
          ballots_rejected_total DOUBLE, ballots_undeliverable DOUBLE,
          ballots_spoiled_or_cancelled DOUBLE, rej_postal_late DOUBLE,
          rej_signature_mismatch DOUBLE, rej_signature_missing DOUBLE,
          rej_envelope_objective DOUBLE, rej_other_admin DOUBLE, returned_with_dates INT,
          share_arrived_by_t7 DOUBLE, share_arrived_by_t3 DOUBLE, share_arrived_by_t1 DOUBLE,
          share_arrived_by_t0 DOUBLE, share_arrived_post_eday DOUBLE,
          median_send_to_return_days DOUBLE
        );
        DELETE FROM georgia_mail_ballots;
        DELETE FROM maine_ballots_by_county;
        DELETE FROM pa_mail_ballots_by_status;
        DELETE FROM pennsylvania_mail_totals;
        DELETE FROM florida_mail_ballots;
        DELETE FROM california_mail_ballots;
        DELETE FROM jurisdictions;
        DELETE FROM eavs_geo_bridge;
        ALTER TABLE georgia_mail_ballots ALTER voter_count TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_trans_tot TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_ret TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_cure_tot TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_cure_count TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_inperprov TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_count TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_rej_tot TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_undel TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_spoil TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_unret TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_rej_late TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_rej_postmark TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_rej_nomatchsign TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_rej_novotersign TYPE DOUBLE;
        ALTER TABLE jurisdictions ALTER mail_rej_nowitnsign TYPE DOUBLE;
    """)

    # 1. Safe GA 2026 domestic_mail: 3 counties, 2 hidden with R_rejected = 14 (14 - 1 = 13 >= 11)
    #    and R_not_back = 40 (40 - 1 = 39 >= 11). Must publish all 4 totals cleanly.
    for county, accepted, rejected, pending in (
        ("13001", 500, 40, 60),  # shown (all >= 11)
        ("13003", 300, 6, 20),  # hidden (rejected=6 < 11)
        ("13005", 200, 8, 20),  # hidden (rejected=8 < 11) -> R_rej = 14, slack = 13 >= 11
    ):
        for status, count in (("A", accepted), ("R", rejected), ("I", pending)):
            con.execute(
                'INSERT INTO georgia_mail_ballots ("Year", county_fips_2022, county_name, ballot_style, ballot_status, status_reason, voter_count)'
                " VALUES (2026, ?, 'Test', 'ABSENTEE BY MAIL', ?, '', ?)",
                [county, status, count],
            )

    # 2. Unsafe GA 2026 uocava_mail: 2 hidden counties with R_rejected = 7 (7 - 1 = 6 < 11).
    #    ballots_sent (not_back & mailed safe) publishes while outcomes stay NULL.
    for county, accepted, rejected, pending in (
        ("13001", 500, 40, 60),
        ("13003", 300, 3, 20),
        ("13005", 200, 4, 20),
    ):
        for status, count in (("A", accepted), ("R", rejected), ("I", pending)):
            con.execute(
                'INSERT INTO georgia_mail_ballots ("Year", county_fips_2022, county_name, ballot_style, ballot_status, status_reason, voter_count)'
                " VALUES (2026, ?, 'Test', 'ELECTRONIC BALLOT DELIVERY', ?, '', ?)",
                [county, status, count],
            )

    # 3. Safe NC 2024 domestic_mail (|B|=2 with M_B - R_B = 40, J_B = 14, cured safe)
    #    vs Attack 3 NC 2026 domestic_mail (|B|=2 with M_B - R_B = 0, cured=12).
    nc_rows = [
        # Safe NC 2024 domestic_mail
        (2024, "2024-11-05", "37001", "A", "domestic_mail", 1000, 1000, 800, 50, 0, 0, 750, 50),
        (2024, "2024-11-05", "37003", "B1", "domestic_mail", 220, 220, 200, 20, 0, 0, 194, 6),
        (2024, "2024-11-05", "37005", "B2", "domestic_mail", 220, 220, 200, 20, 0, 0, 192, 8),
        # Attack 3 NC 2026 domestic_mail: M_B - R_B = 0 (ballots_sent == ballots_returned in B1, B2)
        (2026, "2026-11-03", "37001", "A", "domestic_mail", 1000, 1000, 800, 50, 0, 0, 750, 50),
        (2026, "2026-11-03", "37003", "B1", "domestic_mail", 15, 15, 15, 15, 12, 0, 12, 3),
        (2026, "2026-11-03", "37005", "B2", "domestic_mail", 20, 20, 20, 20, 12, 0, 12, 8),
    ]
    for year, edate, fips, cname, chan, req, sent, ret, flg, cured, sub, acc, rej in nc_rows:
        con.execute(
            """
            INSERT INTO north_carolina_mail_ballots VALUES
              (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, 0, ?, 0.2, 0.5, 0.8, 1.0, 0.0, 4.0)
            """,
            [year, edate, fips, cname, chan, req, sent, ret, flg, cured, sub, acc, rej, int(ret)],
        )

    # 4. Inconsistent FL 2024 general: 2 counties, one with counted + rejected > returned (Rule 3).
    con.execute("""
        INSERT INTO eavs_geo_bridge VALUES ('2024|FL|1', '12049'), ('2024|FL|2', '12086');
        INSERT INTO jurisdictions VALUES
          ('2024|FL|1', 2024, 'FL', '1204900000', 'HARDEE COUNTY', '12049',
           1200, 979, 10, 3, 0, 979, 7, 2, 1, 218, 2, 0, 2, 2, 1, 0, 0, 0, 0, 0, 0, 0, 0, NULL, NULL),
          ('2024|FL|2', 2024, 'FL', '1208600000', 'MIAMI-DADE COUNTY', '12086',
           2000, 1800, 20, 5, 0, 1780, 20, 5, 5, 190, 5, 0, 5, 5, 5, 0, 0, 0, 0, 0, 0, 0, 0, NULL, NULL);
    """)

    for table in (
        "mail_ballots_by_status",
        "mail_ballot_totals",
        "mail_lifecycle_funnel_7state",
        "mail_ballot_state_totals",
    ):
        con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")

    for name, query in RULES.items():
        assert con.execute(query.replace("${object}", "mail_ballot_state_totals")).fetchone() == (
            0,
        ), name

    got = {
        (r[0], r[1], r[2]): r[3:]
        for r in con.execute("""
            SELECT "State_Abbr", "Year", mail_channel, counts_fit,
                   ballots_sent, ballots_returned, ballots_counted, ballots_rejected,
                   return_rate, rejection_rate
            FROM mail_ballot_state_totals
        """).fetchall()
    }
    # Safe GA domestic publishes all 4 totals cleanly.
    assert got[("GA", 2026, "domestic_mail")][:5] == (True, 1154, 1054, 1000, 54)
    # Unsafe GA uocava (R_rejected = 7) suppresses outcomes while keeping ballots_sent.
    assert got[("GA", 2026, "uocava_mail")] == (True, 1147, None, None, None, None, None)
    # Safe NC 2024 domestic publishes all 4 totals cleanly.
    assert got[("NC", 2024, "domestic_mail")][:5] == (True, 1440, 1200, 1136, 64)
    # Blocker 3 NC 2026 domestic suppresses outcomes (keeps only already-visible ballots_sent).
    assert got[("NC", 2026, "domestic_mail")] == (True, 1035, None, None, None, None, None)
    # Rule 3 FL 2024 leaves ALL totals and rates NULL with counts_fit = False.
    assert got[("FL", 2024, "mail_combined_unsplit")] == (
        False,
        None,
        None,
        None,
        None,
        None,
        None,
    )


def test_r2_blocker1_substituted_in_person_blocks_mb_rb_and_not_back_leaks() -> None:
    # Exploit 1 (|D|=0, |B|=2): B1=(45,15,10,5,sub=30), B2=(55,20,13,7,sub=35) (both m - sub >= 11).
    # Without sub_b, M_B - R_B = 100 - 35 = 65 >= 12 would leak r1=15, r2=20 exactly.
    counties_1 = [
        (1000, 800, 750, 50, None, 0, 0, True),
        (45, None, None, None, None, 0, 30, True),
        (55, None, None, None, None, 0, 35, True),
    ]
    whole_1 = (1100, 835, 773, 62)
    row_1 = totals(whole_1, counties_1)
    assert [row_1[name] for name in COUNTS] == [1100, None, None, None]
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_1, whole_1) == 1
    assert (
        _rule_violations("no_total_gives_a_hidden_count_away", counties_1, (None, 835, 773, 62))
        == 1
    )

    # Exploit 1D (|D|=2, |B|=2 with sub, all B counties m - sub >= 11): not_back_safe MUST subtract
    # sub_not_back so joint publication cannot pin m_i - r_i - sub_i across B U D.
    counties_1d = [
        (1000, 800, 750, 50, None, 0, 0, True),
        (45, None, None, None, None, 0, 30, True),  # true (45,15,10,5,sub=30): m-r-sub = 0
        (55, None, None, None, None, 0, 35, True),  # true (55,20,13,7,sub=35): m-r-sub = 0
        (None, None, None, None, None, 0, 50, True),  # true (100,50,40,10,sub=50): m-r-sub = 0
        (None, None, None, None, None, 0, 45, True),  # true (100,50,40,10,sub=45): m-r-sub = 5
    ]
    whole_1d = (1300, 935, 853, 82)
    row_1d = totals(whole_1d, counties_1d)
    assert [row_1d[name] for name in COUNTS] == [None, 935, 853, 82]
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_1d, whole_1d) == 1
    assert (
        _rule_violations("no_total_gives_a_hidden_count_away", counties_1d, (None, 935, 853, 82))
        == 0
    )

    # Exploit 1E (mixed |B|=2, |C|=1, |D|=1 with sub, all B counties m - sub >= 11): joint publication suppressed and caught.
    counties_1e = [
        (1000, 800, 750, 50, None, 0, 0, True),
        (45, None, None, None, None, 0, 30, True),
        (55, None, None, None, None, 0, 35, True),
        (None, 50, 40, 10, None, 0, 50, True),  # C1: true m=100, r=50, sub=50
        (None, None, None, None, None, 0, 45, True),  # D1: true m=100, r=50, sub=45
    ]
    whole_1e = (1300, 935, 853, 82)
    row_1e = totals(whole_1e, counties_1e)
    assert [row_1e[name] for name in COUNTS] == [None, 935, 853, 82]
    assert _rule_violations("no_total_gives_a_hidden_count_away", counties_1e, whole_1e) == 1


def test_r2_blocker2_nc_flagged_hidden_on_hide_outcome_and_defense_in_depth() -> None:
    # Part A: Full NC 4-table chain verifies mail_ballot_totals.sql suppresses B1.flagged
    # when hide_outcome is true (r - c - j = 5 in [1, 10]), even though flagged=35, cured=20,
    # flagged - cured = 15, flagged - j = 20, flagged - cured - j = 0.
    con = _mail_sources()
    add_functions(con, "enough_voters", "enough_left_over")
    con.execute("""
        DROP TABLE north_carolina_mail_ballots;
        CREATE TABLE north_carolina_mail_ballots (
          "Year" INT, election_date VARCHAR, county_fips_2022 VARCHAR, county_name VARCHAR,
          mail_channel VARCHAR, ballots_requested DOUBLE, ballots_sent DOUBLE,
          ballots_returned DOUBLE, ballots_flagged_defect DOUBLE, ballots_cured DOUBLE,
          ballots_substituted_in_person DOUBLE, ballots_accepted DOUBLE,
          ballots_rejected_total DOUBLE, ballots_undeliverable DOUBLE,
          ballots_spoiled_or_cancelled DOUBLE, rej_postal_late DOUBLE,
          rej_signature_mismatch DOUBLE, rej_signature_missing DOUBLE,
          rej_envelope_objective DOUBLE, rej_other_admin DOUBLE, returned_with_dates INT,
          share_arrived_by_t7 DOUBLE, share_arrived_by_t3 DOUBLE, share_arrived_by_t1 DOUBLE,
          share_arrived_by_t0 DOUBLE, share_arrived_post_eday DOUBLE,
          median_send_to_return_days DOUBLE
        );
        DELETE FROM georgia_mail_ballots;
        DELETE FROM maine_ballots_by_county;
        DELETE FROM pa_mail_ballots_by_status;
        DELETE FROM pennsylvania_mail_totals;
        DELETE FROM florida_mail_ballots;
        DELETE FROM california_mail_ballots;
        DELETE FROM jurisdictions;
        DELETE FROM eavs_geo_bridge;
        INSERT INTO north_carolina_mail_ballots VALUES
          (2026, '2026-11-03', '37001', 'A', 'domestic_mail',
           1000, 1000, 800, 50, 0, 0, 750, 50, 0, 0, 0, 0, 0, 0, 0, 800, 0.2, 0.5, 0.8, 1.0, 0.0, 4.0),
          (2026, '2026-11-03', '37003', 'B1', 'domestic_mail',
           200, 200, 120, 35, 20, 0, 100, 15, 0, 0, 0, 0, 0, 0, 0, 120, 0.2, 0.5, 0.8, 1.0, 0.0, 4.0),
          (2026, '2026-11-03', '37005', 'B2', 'domestic_mail',
           200, 200, 120, 3, 0, 0, 110, 3, 0, 0, 0, 0, 0, 0, 0, 120, 0.2, 0.5, 0.8, 1.0, 0.0, 4.0);
    """)
    for table in (
        "mail_ballots_by_status",
        "mail_ballot_totals",
        "mail_lifecycle_funnel_7state",
        "mail_ballot_state_totals",
    ):
        con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")
    b1_funnel = con.execute("""
        SELECT stage_4_returned, stage_5_flagged_defect, stage_7_counted, stage_8_rejected_total
        FROM mail_lifecycle_funnel_7state
        WHERE county_fips_2022 = '37003'
    """).fetchone()
    assert b1_funnel == (None, None, None, None)
    for name, query in RULES.items():
        assert con.execute(query.replace("${object}", "mail_ballot_state_totals")).fetchone() == (
            0,
        ), name

    # Part B: Direct defense-in-depth in mail_ballot_state_totals.sql + contract rule:
    # if a county row ever exposes stage_5_flagged_defect while stage_8_rejected_total is NULL,
    # outcomes MUST fail closed to NULL even when every residual slack check passes.
    counties_2 = [
        (1000, 800, 750, 50, 50, 0, 0, True),
        (200, None, None, None, 35, 20, 0, True),
        (200, None, None, None, None, 0, 0, True),
    ]
    whole_2 = (1400, 1040, 960, 68)
    row_2 = totals(whole_2, counties_2, state="NC")
    assert [row_2[name] for name in COUNTS] == [1400, None, None, None]
    for forced in (
        whole_2,
        (1400, 1040, None, None),
        (1400, None, 960, None),
        (1400, None, None, 68),
    ):
        assert _rule_violations("no_total_gives_a_hidden_count_away", counties_2, forced) == 1


def test_r2_blocker3_mailed_alone_safe_enforces_hidden_mailed_floor() -> None:
    # Exploit 3: C1=(NULL,32,12,20,cured=0) + D1=(NULL,NULL,NULL,NULL,cured=50).
    # Without mailed_hidden_floor on D1, w.mailed - s.mailed - returned_c = 82 - 32 = 50 >= 12
    # would publish ballots_sent=1082 and force m_C1=32, m_D1=50 exactly.
    counties_3 = [
        (1000, 800, 750, 50, None, 0, 0, True),
        (None, 32, 12, 20, None, 0, 0, True),
        (None, None, None, None, None, 50, 0, True),
    ]
    whole_3 = (1082, 882, 812, 70)
    row_3 = totals(whole_3, counties_3)
    assert row_3["ballots_sent"] is None
    assert (
        _rule_violations("no_total_gives_a_hidden_count_away", counties_3, (1082, None, None, None))
        == 1
    )

    # Also verify stage_6b_substituted_in_person on a hidden-mailed D county counts in mailed_hidden_floor.
    counties_3_sub = [
        (1000, 800, 750, 50, None, 0, 0, True),
        (None, 32, 12, 20, None, 0, 0, True),
        (None, None, None, None, None, 0, 50, True),
    ]
    row_3_sub = totals((1082, 832, 762, 70), counties_3_sub)
    assert row_3_sub["ballots_sent"] is None
    assert (
        _rule_violations(
            "no_total_gives_a_hidden_count_away", counties_3_sub, (1082, None, None, None)
        )
        == 1
    )


def test_r2_note4_zero_mailed_with_null_outcomes_cannot_pad_hidden_count() -> None:
    # A county with stage_3_mailed = 0 and NULL outcomes has forced r=c=j=0 and must never
    # pad no_returned/no_counted/no_rejected >= 2 to unmask a lone real hidden county.
    counties_4 = [
        (1000, 800, 750, 50, None, 0, 0, True),
        (0, None, None, None, None, 0, 0, True),  # forced (0,0,0,0)
        (200, None, None, None, None, 0, 0, True),  # lone real hidden county (200,150,130,20)
    ]
    whole_4 = (1200, 950, 880, 70)
    row_4 = totals(whole_4, counties_4)
    assert [row_4[name] for name in COUNTS] == [1200, None, None, None]
    for forced in (
        whole_4,
        (1200, 950, None, None),
        (1200, None, 880, None),
        (1200, None, None, 70),
    ):
        assert _rule_violations("no_total_gives_a_hidden_count_away", counties_4, forced) == 1


def test_r3_blocker_tight_b_county_cannot_unmask_lone_d_county() -> None:
    # Exploits 4A & 4B (end-to-end 4-table NC pipeline): B1 with m - sub = 2 or m - cured = 2
    # paired with lone completely hidden D1. nc_flags.hide_cure_sub must suppress B1's sub/cured
    # AND mail_ballot_state_totals / contract rule must reject any B county with
    # stage_3_mailed - sub - cured < 11 when paired with hidden outcomes.
    for label, b1_tuple in (
        ("4A_m_minus_sub_2", (22, 22, 2, 2, 0, 20, 0, 2)),
        ("4B_m_minus_cured_2", (27, 27, 27, 27, 25, 0, 25, 2)),
    ):
        con = _mail_sources()
        add_functions(con, "enough_voters", "enough_left_over")
        con.execute("""
            DROP TABLE north_carolina_mail_ballots;
            CREATE TABLE north_carolina_mail_ballots (
              "Year" INT, election_date VARCHAR, county_fips_2022 VARCHAR, county_name VARCHAR,
              mail_channel VARCHAR, ballots_requested DOUBLE, ballots_sent DOUBLE,
              ballots_returned DOUBLE, ballots_flagged_defect DOUBLE, ballots_cured DOUBLE,
              ballots_substituted_in_person DOUBLE, ballots_accepted DOUBLE,
              ballots_rejected_total DOUBLE, ballots_undeliverable DOUBLE,
              ballots_spoiled_or_cancelled DOUBLE, rej_postal_late DOUBLE,
              rej_signature_mismatch DOUBLE, rej_signature_missing DOUBLE,
              rej_envelope_objective DOUBLE, rej_other_admin DOUBLE, returned_with_dates INT,
              share_arrived_by_t7 DOUBLE, share_arrived_by_t3 DOUBLE, share_arrived_by_t1 DOUBLE,
              share_arrived_by_t0 DOUBLE, share_arrived_post_eday DOUBLE,
              median_send_to_return_days DOUBLE
            );
            DELETE FROM georgia_mail_ballots;
            DELETE FROM maine_ballots_by_county;
            DELETE FROM pa_mail_ballots_by_status;
            DELETE FROM pennsylvania_mail_totals;
            DELETE FROM florida_mail_ballots;
            DELETE FROM california_mail_ballots;
            DELETE FROM jurisdictions;
            DELETE FROM eavs_geo_bridge;
        """)
        req, sent, ret, flg, cured, sub, acc, rej = b1_tuple
        for fips, cname, vals in (
            ("37001", "A1", (1000, 1000, 800, 50, 0, 0, 750, 50)),
            ("37003", "B1", (req, sent, ret, flg, cured, sub, acc, rej)),
            ("37005", "D1", (40, 40, 35, 10, 0, 0, 25, 10)),
        ):
            con.execute(
                """
                INSERT INTO north_carolina_mail_ballots VALUES
                  (2026, '2026-11-03', ?, ?, 'domestic_mail', ?, ?, ?, ?, ?, ?, ?, ?,
                   0, 0, 0, 0, 0, 0, 0, ?, 0.2, 0.5, 0.8, 1.0, 0.0, 4.0)
                """,
                [fips, cname, *vals, int(vals[2])],
            )
        for table in (
            "mail_ballots_by_status",
            "mail_ballot_totals",
            "mail_lifecycle_funnel_7state",
            "mail_ballot_state_totals",
        ):
            con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")
        b1_funnel = con.execute("""
            SELECT stage_6a_cured_accepted, stage_6b_substituted_in_person
            FROM mail_lifecycle_funnel_7state
            WHERE county_fips_2022 = '37003'
        """).fetchone()
        assert b1_funnel == (None, None), label
        for name, query in RULES.items():
            assert con.execute(
                query.replace("${object}", "mail_ballot_state_totals")
            ).fetchone() == (0,), f"{label}:{name}"

    # Direct defense-in-depth in mail_ballot_state_totals.sql + contract rule:
    # Exploit 4C (m - sub = 0 / m - cured = 0 width-0 unmasking) and Exploit 4D (m = 10 < 11).
    for counties, whole in (
        (
            [
                (1000, 800, 750, 50, None, 0, 0, True),
                (20, None, None, None, None, 0, 20, True),  # m - sub = 0
                (None, None, None, None, None, 0, 0, True),  # lone D1 (200,150,130,20)
            ],
            (1220, 950, 880, 70),
        ),
        (
            [
                (1000, 800, 750, 50, None, 0, 0, True),
                (25, None, None, None, None, 25, 0, True),  # m - cured = 0
                (None, None, None, None, None, 0, 0, True),  # lone D1 (200,150,130,20)
            ],
            (1225, 975, 905, 70),
        ),
        (
            [
                (1000, 800, 750, 50, None, 0, 0, True),
                (10, None, None, None, None, 0, 0, True),  # m = 10 < 11
                (None, None, None, None, None, 0, 0, True),  # lone D1 (200,155,135,20)
            ],
            (1210, 955, 885, 70),
        ),
    ):
        row = totals(whole, counties, state="NC")
        assert [row[name] for name in COUNTS] == [None, None, None, None]
        for forced in (
            (None, whole[1], whole[2], whole[3]),
            (None, whole[1], None, None),
            (None, None, whole[2], None),
            (None, None, None, whole[3]),
        ):
            assert _rule_violations("no_total_gives_a_hidden_count_away", counties, forced) == 1


def test_tight_returned_partial_null_outcome_withholds_hidden_outcomes() -> None:
    """Defense-in-depth: tight visible returned with partial-NULL counted/rejected never unmasks hidden outcomes."""
    cases = (
        # c1 has r=0 with (c=NULL, j=NULL) -> pins c1=(0,0) and unmasks c2=(40,20) if outcomes publish
        (
            [
                (1000, 800, 750, 50, None, 0, 0, True),
                (100, 0, None, None, None, 0, 0, True),
                (100, 80, None, None, None, 0, 0, True),
            ],
            (1200, 880, 790, 70),
            [1200, 880, None, None],
        ),
        # c1 has r=20, cured=20 with (c=NULL, j=NULL) -> r - cured = 0 < 11
        (
            [
                (1000, 800, 750, 50, None, 0, 0, True),
                (100, 20, None, None, None, 20, 0, True),
                (100, 80, None, None, None, 0, 0, True),
            ],
            (1200, 900, 810, 70),
            [1200, 900, None, None],
        ),
        # c1 has r=25, c=25, j=NULL -> r - c = 0 < 11 unmasks j_1=0 and j_2 (counted is all-visible, rejected withheld)
        (
            [
                (1000, 800, 750, 50, None, 0, 0, True),
                (100, 25, 25, None, None, 0, 0, True),
                (100, 80, 60, None, None, 0, 0, True),
            ],
            (1200, 905, 835, 70),
            [1200, 905, 835, None],
        ),
        # c1 has r=25, c=NULL, j=25 -> r - j = 0 < 11 unmasks c_1=0 and c_2 (rejected is all-visible, counted withheld)
        (
            [
                (1000, 800, 750, 50, None, 0, 0, True),
                (100, 25, None, 25, None, 0, 0, True),
                (100, 80, None, 20, None, 0, 0, True),
            ],
            (1200, 905, 790, 95),
            [1200, 905, None, 95],
        ),
    )
    for counties, whole, expected in cases:
        row = totals(whole, counties, state="NC")
        assert [row[name] for name in COUNTS] == expected
        assert _rule_violations("no_total_gives_a_hidden_count_away", counties, whole) == 1
