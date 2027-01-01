"""North Carolina's counts in state_mail_ballots: two channels added up, and never more than the funnel shows."""

from __future__ import annotations

import duckdb
import pytest
from test_answer_tables import _duck_answer_sql
from test_tick11_sql_and_links import _sql_rule

EMPTY = """
    CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern);
    CREATE MACRO election_kind(e) AS CASE WHEN e LIKE '%primary' THEN 3 WHEN e LIKE '%general' THEN 1 ELSE 2 END;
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
    CREATE TABLE mail_ballot_totals ("Year" INT, election_id VARCHAR, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, mail_channel VARCHAR, mailed DOUBLE, returned DOUBLE, counted DOUBLE, rejected DOUBLE, cured DOUBLE);
"""
DOMESTIC = ("2024_general", "domestic_mail", 580, 500, 465, 35, 20)
OVERSEAS = ("2024_general", "uocava_mail", 45, 40, 40, 0, 0)


@pytest.mark.parametrize(
    "rows,expected",
    [
        ([DOMESTIC, OVERSEAS], (625, 540, 505, 35, 20)),
        # A county without ballots from abroad.
        ([DOMESTIC], (580, 500, 465, 35, 20)),
        # One hidden part hides the county's number. The other part alone would pass for the whole.
        ([DOMESTIC, ("2024_general", "uocava_mail", 45, None, None, None, None)], (625, *[None] * 4)),
        ([DOMESTIC, ("2024_general", "uocava_mail", None, 40, 40, 0, 0)], (None, 540, 505, 35, 20)),
        ([DOMESTIC, ("2024_general", "uocava_mail", 45, 40, 40, 0, None)], (625, 540, 505, 35, None)),
        ([DOMESTIC, ("2024_general", "uocava_mail", *[None] * 5)], (None,) * 5),
        # A primary in the same year is another election.
        ([DOMESTIC, OVERSEAS, ("2024_primary", "domestic_mail", 90, 80, 80, 0, 0)], (625, 540, 505, 35, 20)),
        ([DOMESTIC, OVERSEAS, ("2024_primary", "domestic_mail", *[None] * 5)], (625, 540, 505, 35, 20)),
    ],
)  # fmt: skip
def test_north_carolina_adds_up_what_the_funnel_shows(rows, expected) -> None:
    with duckdb.connect() as con:
        con.execute(EMPTY)
        con.executemany(
            "INSERT INTO mail_ballot_totals VALUES (2024, ?, 'NC', '37001', ?, ?, ?, ?, ?, ?)", rows
        )
        # Other states have files of their own.
        con.execute(
            "INSERT INTO mail_ballot_totals VALUES (2024, '2024_general', 'GA', '13001', 'domestic_mail', 99, 99, 99, 0, 0)"
        )
        found = con.execute(f"""
            SELECT state_admin_mail_source, state_admin_mail_channel, state_admin_mail_sent, state_admin_mail_returned,
                   state_admin_mail_accepted, state_admin_mail_rejected, state_admin_mail_cured
            FROM ({_duck_answer_sql("state_mail_ballots")})
        """).fetchall()
    assert found == [("nc_absentee", "mail_incl_uocava", *expected)]


def test_the_contract_refuses_a_small_group() -> None:
    rule = _sql_rule("mart_2_mail_rejection_lost_votes", "mart2-state-admin-mail-k11-clean")
    row = (
        "SELECT '{source}' AS state_admin_mail_source, {sent}::DOUBLE AS state_admin_mail_sent, 540.0 AS state_admin_mail_returned, "
        "{accepted}::DOUBLE AS state_admin_mail_accepted, {rejected}::DOUBLE AS state_admin_mail_rejected, 20.0 AS state_admin_mail_cured"
    )
    good = {"source": "nc_absentee", "sent": 625, "accepted": 505, "rejected": 35}
    with duckdb.connect() as con:
        for change, broken in [
            ({}, 0),
            ({"rejected": 3, "accepted": 537}, 1),  # the count itself
            ({"rejected": 30}, 1),  # returned, but neither counted nor rejected
            ({"sent": 545}, 1),  # sent, but not returned
            ({"rejected": "NULL", "accepted": 536}, 1),  # the hidden count of rejected ballots
            # California publishes its small counts itself.
            ({"source": "ca_votecal", "rejected": 3, "accepted": 537}, 0),
        ]:
            table = f"({row.format(**{**good, **change})})"
            assert con.execute(rule.replace("${object}", table)).fetchone() == (broken,), change
