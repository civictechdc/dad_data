"""North Carolina's own mail counts: what is hidden next to the status funnel, and what isn't."""

from __future__ import annotations

import duckdb
import pytest
from test_answer_tables import _duck_answer_sql
from test_tick11_sql_and_links import _sql_rule

EMPTY = """
    CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern);
    CREATE MACRO election_kind(e) AS 1;
    CREATE TABLE california_mail_ballots ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, vbm_issued DOUBLE, vbm_returned DOUBLE, vbm_accepted DOUBLE, vbm_rejected DOUBLE);
    CREATE TABLE pennsylvania_mail_totals ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, total_ballots DOUBLE, returned_ballots DOUBLE, recorded_ballots DOUBLE, cancelled_ballots DOUBLE);
    CREATE TABLE pennsylvania_mail_requests ("Year" INT, county_fips_2022 VARCHAR, returned DOUBLE);
    CREATE TABLE nv_mail ("Year" INT, county_fips_2022 VARCHAR, sent DOUBLE, returned DOUBLE, accepted DOUBLE, rejected DOUBLE, cured DOUBLE);
    CREATE TABLE ut_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, accepted DOUBLE, not_cured DOUBLE, not_curable DOUBLE, challenged DOUBLE);
    CREATE TABLE or_mail ("Year" INT, county_fips_2022 VARCHAR, returned DOUBLE);
    CREATE TABLE georgia_mail_ballots ("Year" INT, county_fips_2022 VARCHAR, ballot_style VARCHAR, ballot_status VARCHAR, status_reason VARCHAR, voter_count DOUBLE);
    CREATE TABLE oh_mail ("Year" INT, county_fips_2022 VARCHAR, is_sent INT, is_returned INT, ballots DOUBLE);
    CREATE TABLE wi_mail (as_of_date VARCHAR, county_fips_2022 VARCHAR, sent DOUBLE, returned DOUBLE);
    CREATE TABLE wa_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, returned DOUBLE, accepted DOUBLE, rejected DOUBLE);
    CREATE TABLE nj_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, accepted DOUBLE);
    CREATE TABLE maine_ballots_by_county ("Year" INT, county_fips_2022 VARCHAR, rec_type VARCHAR, issued_type VARCHAR, ballot_status VARCHAR, rejection_reason VARCHAR, ballot_count DOUBLE);
    CREATE TABLE nc_mail ("Year" INT, county_fips_2022 VARCHAR, request VARCHAR, status VARCHAR, ballots DOUBLE);
    CREATE TABLE mail_ballot_totals (
        "Year" INT,
        election_id VARCHAR,
        "State_Abbr" VARCHAR,
        county_fips_2022 VARCHAR,
        mail_channel VARCHAR,
        requested DOUBLE,
        mailed DOUBLE,
        returned DOUBLE,
        counted DOUBLE,
        rejected DOUBLE,
        cured DOUBLE
    );
"""

# Sent=645, returned=540, accepted=500, rejected=40, cured=20. Five ballots are pending,
# one small raw status inside a large total.
STATUSES = {
    "ACCEPTED": 480,
    "ACCEPTED - CURED": 20,
    "WITNESS INFO INCOMPLETE": 40,
    "NOT RETURNED": 100,
    "PENDING": 5,
}
ALL = (645, 540, 500, 40, 20)
NO_CURED = (645, 540, 500, 40, None)
NO_SENT = (None, 540, 500, 40, 20)
SENT_ONLY = (645, None, None, None, None)
NONE = (None,) * 5

# Realistic general-election funnel rows (returned <= mailed <= requested).
# Sum across channels: requested=645, mailed=625, returned=540, counted=500, rejected=40, cured=20.
DOMESTIC = ("2024_general", "domestic_mail", 600, 580, 500, 465, 40, 20)
OVERSEAS = ("2024_general", "uocava_mail", 45, 45, 40, 35, 0, 0)


@pytest.mark.parametrize(
    "statuses,funnel,expected",
    [
        # Clean general-election baselines.
        ({}, [DOMESTIC, OVERSEAS], ALL),
        ({}, [], ALL),
        # Primary-election rows with NULLs or tight diffs must never contaminate general totals.
        (
            {},
            [
                DOMESTIC,
                OVERSEAS,
                ("2024_primary", "domestic_mail", None, None, None, None, None, None),
                ("2024_primary", "uocava_mail", 644, 644, 539, 499, 39, 19),
            ],
            ALL,
        ),
        # Finding #1: hidden overseas cured (NULL) or abs(t.cured - f.cured) in 1..10 hides cured
        # independently while preserving safe sent/returned/accepted/rejected counts.
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", 45, 45, 40, 35, 0, None)],
            NO_CURED,
        ),
        (
            {"ACCEPTED": 345, "ACCEPTED - CURED": 155},
            [
                ("2024_general", "domestic_mail", 600, 580, 500, 465, 40, 154),
                ("2024_general", "uocava_mail", 45, 45, 40, 35, 0, None),
            ],
            NO_CURED,
        ),
        (
            {"ACCEPTED": 385, "ACCEPTED - CURED": 115},
            [
                ("2024_general", "domestic_mail", 600, 580, 500, 465, 40, 110),
                ("2024_general", "uocava_mail", 45, 45, 40, 35, 0, 0),
            ],
            NO_CURED,
        ),
        # Small cured count or small uncured-accepted complement hides cured only.
        ({"ACCEPTED - CURED": 7}, [], (632, 527, 487, 40, None)),
        ({"ACCEPTED": 5, "ACCEPTED - CURED": 20}, [], (170, 65, 25, 40, None)),
        # Finding #2: hidden requested (req_sent_gap_small) or abs(sent - requested) in 1..10 hides sent.
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", None, 45, 40, 35, 0, 0)],
            NO_SENT,
        ),
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", 42, 45, 40, 35, 0, 0)],
            NO_SENT,
        ),
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", 60, 62, 40, 35, 0, 0)],
            NO_SENT,
        ),
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", None, None, 40, 35, 0, 0)],
            NO_SENT,
        ),
        # Funnel hides outcomes or hides everything.
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", 45, 45, None, None, None, None)],
            SENT_ONLY,
        ),
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", None, None, None, None, None, None)],
            NONE,
        ),
        # Finding #3: hidden rejected or abs(rejected - funnel.rejected) = 3 (Buncombe) hides outcome.
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", 45, 45, 40, 35, None, 0)],
            SENT_ONLY,
        ),
        (
            {},
            [
                ("2024_general", "domestic_mail", 600, 580, 500, 465, 37, 20),
                OVERSEAS,
            ],
            SENT_ONLY,
        ),
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", 45, 45, 43, 35, 0, 0)],
            SENT_ONLY,
        ),
        (
            {},
            [DOMESTIC, ("2024_general", "uocava_mail", 45, 45, 40, 32, 0, 0)],
            SENT_ONLY,
        ),
        # Finding #4: sent-only mode must not leak sent - funnel.returned = 5 when outcome is hidden.
        (
            {"NOT RETURNED": 0, "WITNESS INFO INCOMPLETE": 4},
            [
                ("2024_general", "domestic_mail", 560, 550, 464, 460, 0, 20),
                ("2024_general", "uocava_mail", 40, 40, 40, 40, 0, 0),
            ],
            NONE,
        ),
        # Without a visible funnel returned count, sent=545 alone does not reveal the 5 pending ballots.
        ({"NOT RETURNED": 0}, [], (545, None, None, None, None)),
        # Small returned - accepted gap (4 non-accepted returned ballots) hides outcomes.
        (
            {"WITNESS INFO INCOMPLETE": 0, "RECEIVED": 4},
            [],
            (609, None, None, None, None),
        ),
        # Reversed sign (funnel.returned > t.sent by 5) caught by abs(...) -> hides sent.
        (
            {},
            [
                ("2024_general", "domestic_mail", 660, 660, 610, 465, 40, 20),
                ("2024_general", "uocava_mail", 45, 45, 40, 35, 0, 0),
            ],
            NO_SENT,
        ),
        # Reversed sign (funnel.sent < t.returned by 5) caught by abs(...) -> hides outcome.
        (
            {},
            [
                ("2024_general", "domestic_mail", 490, 490, 480, 465, 40, 20),
                ("2024_general", "uocava_mail", 45, 45, 40, 35, 0, 0),
            ],
            SENT_ONLY,
        ),
        # Small groups among the county's own numbers.
        ({"WITNESS INFO INCOMPLETE": 4}, [], (609, None, None, None, None)),
        (
            {"ACCEPTED": 2, "ACCEPTED - CURED": 0, "WITNESS INFO INCOMPLETE": 0, "NOT RETURNED": 0},
            [],
            NONE,
        ),
        # A status that the state's file already hides leaves no total.
        ({"PENDING": None}, [], NONE),
    ],
)
def test_north_carolina_hides_only_what_shows_a_small_group(statuses, funnel, expected) -> None:
    with duckdb.connect() as con:
        con.execute(EMPTY)
        con.executemany(
            "INSERT INTO nc_mail VALUES (2024, '37001', 'MAIL', ?, ?)",
            list({**STATUSES, **statuses}.items()),
        )
        for row in funnel:
            con.execute(
                "INSERT INTO mail_ballot_totals VALUES (2024, ?, 'NC', '37001', ?, ?, ?, ?, ?, ?, ?)",
                row,
            )
        # Another state and another year say nothing about this county.
        con.execute(
            """
            INSERT INTO mail_ballot_totals VALUES
              (2024, '2024_general', 'GA', '37001', 'domestic_mail', NULL, NULL, NULL, NULL, NULL, NULL),
              (2026, '2026_general', 'NC', '37001', 'domestic_mail', NULL, NULL, NULL, NULL, NULL, NULL)
            """
        )
        found = con.execute(f"""
            SELECT state_admin_mail_sent, state_admin_mail_returned, state_admin_mail_accepted,
                   state_admin_mail_rejected, state_admin_mail_cured
            FROM ({_duck_answer_sql("state_mail_ballots")})
        """).fetchall()
    assert found == [expected]


def test_mart2_state_admin_mail_k11_contract_rule_catches_all_nc_leaks() -> None:
    rule = _sql_rule("mart_2_mail_rejection_lost_votes", "mart2-state-admin-mail-k11-clean")
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE base AS
            SELECT 'nc_absentee' AS state_admin_mail_source,
                   645.0 AS state_admin_mail_sent,
                   540.0 AS state_admin_mail_returned,
                   500.0 AS state_admin_mail_accepted,
                   40.0 AS state_admin_mail_rejected,
                   20.0 AS state_admin_mail_cured,
                   'domestic_mail' AS mail_funnel_channel,
                   600.0 AS mail_funnel_requested_count,
                   580.0 AS mail_funnel_sent_count,
                   500.0 AS mail_funnel_returned_count,
                   465.0 AS mail_funnel_accepted_count,
                   20.0 AS mail_funnel_cured_count
            UNION ALL
            -- Official county-aggregate states (e.g. CA VoteCal) may legitimately report 1..10 rejections.
            SELECT 'ca_votecal', 500.0, 450.0, 448.0, 2.0, NULL,
                   'mail_combined_unsplit', 500.0, 500.0, 450.0, 448.0, NULL
        """)
        assert con.execute(rule.replace("${object}", "base")).fetchone() == (0,)

        leaks = [
            # Brunswick cured diff=1 and Buncombe cured diff=5 against domestic funnel.
            "155.0 AS state_admin_mail_cured, 154.0 AS mail_funnel_cured_count",
            "115.0 AS state_admin_mail_cured, 110.0 AS mail_funnel_cured_count",
            # Hidden funnel cured with visible state_admin_mail_cured.
            "CAST(NULL AS DOUBLE) AS mail_funnel_cured_count",
            # Hidden funnel requested with visible state_admin_mail_sent.
            "CAST(NULL AS DOUBLE) AS mail_funnel_requested_count",
            # Small sent - requested gap.
            "642.0 AS mail_funnel_requested_count",
            # Sent-only leak against funnel returned.
            (
                "545.0 AS state_admin_mail_sent, CAST(NULL AS DOUBLE) AS state_admin_mail_returned, "
                "CAST(NULL AS DOUBLE) AS state_admin_mail_accepted, CAST(NULL AS DOUBLE) AS state_admin_mail_rejected, "
                "CAST(NULL AS DOUBLE) AS state_admin_mail_cured, 540.0 AS mail_funnel_returned_count"
            ),
            # Reversed-sign within-row diff abs(returned - accepted) = 4.
            "500.0 AS state_admin_mail_returned, 504.0 AS state_admin_mail_accepted",
            # Direct small count (rejected = 3).
            "3.0 AS state_admin_mail_rejected",
        ]
        for mutation in leaks:
            bad = (
                f"(SELECT * REPLACE ({mutation}) FROM base "
                "WHERE state_admin_mail_source = 'nc_absentee')"
            )
            assert con.execute(rule.replace("${object}", bad)).fetchone() == (1,), mutation
