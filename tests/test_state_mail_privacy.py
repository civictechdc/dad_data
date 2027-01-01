"""North Carolina's own mail counts: what is hidden next to the status funnel, and what isn't."""

import duckdb
import pytest
from test_answer_tables import _duck_answer_sql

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
    CREATE TABLE mail_ballot_totals ("Year" INT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, mailed DOUBLE, returned DOUBLE, counted DOUBLE);
"""
# Sent, returned, accepted, rejected and fixed by the voter. Five ballots are pending, one small status in a large total.
STATUSES = {
    "ACCEPTED": 480,
    "ACCEPTED - CURED": 20,
    "WITNESS INFO INCOMPLETE": 40,
    "NOT RETURNED": 100,
    "PENDING": 5,
}
ALL = (645, 540, 500, 40, 20)
SENT_ONLY = (645, None, None, None, None)
NONE = (None,) * 5
DOMESTIC, OVERSEAS = (600, 500, 465), (30, 40, 35)


@pytest.mark.parametrize(
    "statuses,funnel,expected",
    [
        ({}, [DOMESTIC, OVERSEAS], ALL),
        ({}, [], ALL),
        # The funnel hides what became of the overseas ballots, or how many were sent. The county's totals would give it away.
        ({}, [DOMESTIC, (30, None, None)], SENT_ONLY),
        ({}, [DOMESTIC, (None, None, None)], NONE),
        # The two tables differ by three ballots.
        ({}, [DOMESTIC, (42, 40, 35)], NONE),
        ({}, [DOMESTIC, (30, 43, 35)], SENT_ONLY),
        ({}, [DOMESTIC, (30, 40, 32)], SENT_ONLY),
        # Small groups among the county's own numbers.
        ({"WITNESS INFO INCOMPLETE": 4}, [], (609, None, None, None, None)),
        ({"ACCEPTED - CURED": 7}, [], (632, None, None, None, None)),
        ({"NOT RETURNED": 0}, [], (545, None, None, None, None)),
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
            con.execute("INSERT INTO mail_ballot_totals VALUES (2024, 'NC', '37001', ?, ?, ?)", row)
        # Another state and another year say nothing about this county.
        con.execute(
            "INSERT INTO mail_ballot_totals VALUES (2024, 'GA', '37001', NULL, NULL, NULL), (2026, 'NC', '37001', NULL, NULL, NULL)"
        )
        found = con.execute(f"""
            SELECT state_admin_mail_sent, state_admin_mail_returned, state_admin_mail_accepted,
                   state_admin_mail_rejected, state_admin_mail_cured
            FROM ({_duck_answer_sql("state_mail_ballots")})
        """).fetchall()
    assert found == [expected]
