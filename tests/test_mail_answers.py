"""Status classification, suppression, source precedence and public mail totals."""

import json
from pathlib import Path
import shutil
import subprocess

from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import _duck_answer_sql, add_functions, answer_sql
from test_survey_oom_parity import _find_docspec
from test_tick11_sql_and_links import _sql_rule

import answers


def _mail_sources() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO election_day(y) AS CAST(y || '-11-05' AS DATE)")
    con.execute(
        "CREATE MACRO election_kind(e) AS CASE WHEN lower(coalesce(e, '')) LIKE '%primary%' THEN 2 ELSE 1 END"
    )
    add_functions(con, "unless", "share", "mail_defect", "reported")
    con.execute("""
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES
          ('23005', 'Cumberland County'), ('13121', 'Fulton County'), ('42101', 'Philadelphia County'),
          ('32031', 'Washoe County'), ('12086', 'Miami-Dade County'), ('06037', 'Los Angeles County')
        ) t(county_fips_2022, county_name);
        CREATE TABLE mail_elections AS SELECT * FROM (VALUES
          ('NV', '2024_general', '2024_general', DATE '2024-11-05', 2024),
          ('CA', '2024_november-general-2024', '2024_general', DATE '2024-11-05', 2024)
        ) t("State_Abbr", label, election_id, election_date, "Year");
        CREATE TABLE nv_washoe_mail_k11_rollup AS SELECT * FROM (VALUES
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Signature Cure Needed', 25, 25, false, 'none'),
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Contact County Clerk', 15, 15, false, 'none'),
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Rejected', 20, 20, false, 'none'),
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Accepted', 40, 40, false, 'none')
        ) t("Year", "State_Abbr", county_fips_2022, election, voting_method, ballot_status, ballot_records, distinct_voters, k_suppressed, suppression_kind);
        CREATE TABLE maine_ballots_by_county AS SELECT * FROM (VALUES
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'ACT', '', 100.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'RNC', '', 5.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'REJ', 'SNR', 3.0)
        ) t("Year", county_fips_2022, municipality, rec_type, issued_type, req_type, ballot_type, ballot_status, rejection_reason, ballot_count);
        CREATE TABLE georgia_mail_ballots AS SELECT * FROM (VALUES
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'A', '', 50.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'R', 'SIGNATURE DOES NOT MATCH', 2.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', '', 'APPLICATION REJECTED', 4.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', '', 'CURE PENDING', 6.0),
          (2024, '13121', 'Fulton', 'IN PERSON', 'A', '', 500.0)
        ) t("Year", county_fips_2022, county_name, ballot_style, ballot_status, status_reason, voter_count);
        CREATE TABLE pa_mail_ballots_by_status AS SELECT * FROM (VALUES
          (2024, '42101', 'Philadelphia', 'APPR', 'VOTE RECORDED', '', 80.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'CANCELLED', 'UNDELIVERABLE', 4.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'CANCELLED', 'REPLACED BY VOTER', 3.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'CANCELLED', 'OTHER ADMIN CODE', 7.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'PENDING', '', 6.0)
        ) t("Year", county_fips_2022, county_name, application, status, reason, ballots);
        CREATE TABLE pennsylvania_mail_totals AS SELECT * FROM (VALUES
          (2024, '42101', 'Philadelphia', 'general', 'general', 100.0, 90.0, 80.0, 10.0),
          (2026, '42101', 'Philadelphia', 'primary', 'primary', 50.0, 40.0, 35.0, 5.0)
        ) t("Year", county_fips_2022, county_name, election_type, election, total_ballots, returned_ballots, recorded_ballots, cancelled_ballots);
        CREATE TABLE north_carolina_mail_ballots AS SELECT 2024 AS "Year", '2024-11-05' AS election_date,
          '37183' AS county_fips_2022, 'WAKE' AS county_name, 'domestic_mail' AS mail_channel,
          10.0 AS ballots_requested, 10.0 AS ballots_sent, 8.0 AS ballots_returned, 7.0 AS ballots_flagged_defect,
          1.0 AS ballots_cured, 0.0 AS ballots_substituted_in_person, 7.0 AS ballots_accepted,
          1.0 AS ballots_rejected_total, 1.0 AS ballots_undeliverable, 0.0 AS ballots_spoiled_or_cancelled,
          0.0 AS rej_postal_late, 1.0 AS rej_signature_mismatch, 0.0 AS rej_signature_missing,
          0.0 AS rej_envelope_objective, 0.0 AS rej_other_admin, 8 AS returned_with_dates,
          0.2 AS share_arrived_by_t7, 0.5 AS share_arrived_by_t3, 0.8 AS share_arrived_by_t1,
          1.0 AS share_arrived_by_t0, 0.0 AS share_arrived_post_eday, 4.0 AS median_send_to_return_days;
        CREATE TABLE eavs_geo_bridge AS SELECT '2024|FL|wrong' AS eavs_row_id, '12086' AS county_fips_2022;
        CREATE TABLE jurisdictions AS SELECT '2024|FL|wrong' AS eavs_row_id, 2024 AS "Year", 'FL' AS "State_Abbr",
          '9999900000' AS "FIPSCode", 'MIAMI-DADE COUNTY' AS "Jurisdiction_Name", '99999' AS county_fips_2022,
          100.0 AS mail_trans_tot, 80.0 AS mail_ret, 5.0 AS mail_cure_tot, 2.0 AS mail_cure_count,
          0.0 AS mail_inperprov, 75.0 AS mail_count, 5.0 AS mail_rej_tot, 2.0 AS mail_undel, 1.0 AS mail_spoil,
          17.0 AS mail_unret, 1.0 AS mail_rej_late, 0.0 AS mail_rej_postmark, 1.0 AS mail_rej_nomatchsign,
          1.0 AS mail_rej_novotersign, 1.0 AS mail_rej_nowitnsign, 0.0 AS mail_rej_unofenvel,
          0.0 AS mail_rej_missballot, 0.0 AS mail_rej_nosecrenvel, 0.0 AS mail_rej_multballot,
          0.0 AS mail_rej_unsealenvel, 0.0 AS mail_rej_noaddress, 0.0 AS mail_rej_noreqdoc, 0.0 AS mail_rej_noeosign,
          CAST(NULL AS VARCHAR) AS wrong_row, CAST(NULL AS VARCHAR) AS wrong_county;
        CREATE TABLE florida_mail_ballots AS SELECT * FROM (VALUES
          (2024, '50900', '11/05/2024', '12086', 'MIAMI-DADE', 'Voted Vote-by-Mail', 10.0),
          (2024, '50900', '11/05/2024', '12086', 'MIAMI-DADE', 'Provided', 5.0),
          (2024, '50899', '03/19/2024', '12086', 'MIAMI-DADE', 'Voted Vote-by-Mail', 3.0),
          (2024, '50899', '03/19/2024', '12086', 'MIAMI-DADE', 'Provided', 1.0),
          (2027, '50901', '01/26/2027', '12086', 'MIAMI-DADE', 'Voted Vote-by-Mail', 4.0),
          (2027, '50901', '01/26/2027', '12086', 'MIAMI-DADE', 'Provided', 2.0)
        ) t("Year", election_number, election_date, county_fips_2022, county_name, stat_type, grand_total);
        CREATE TABLE california_mail_ballots AS SELECT 2024 AS "Year", 'general' AS election, '06037' AS county_fips_2022,
          'Los Angeles' AS county_name, 100.0 AS vbm_issued, 80.0 AS vbm_returned, 76.0 AS vbm_accepted, 4.0 AS vbm_rejected,
          1.0 AS rej_not_received_on_time, 1.0 AS rej_non_matching_signature, 1.0 AS rej_no_voter_signature,
          1.0 AS rej_ballot_missing_from_envelope, 0.0 AS rej_multiple_ballots_in_envelope,
          0.0 AS rej_missing_or_incorrect_address, 0.0 AS rej_no_id_provided,
          0.0 AS rej_voter_already_voted, 0.0 AS rej_contact_county_other;
    """)
    return con


def test_washoe_suppressed_categories_never_become_zero_or_full_return() -> None:
    con = _mail_sources()
    con.execute("""
        DELETE FROM nv_washoe_mail_k11_rollup;
        INSERT INTO nv_washoe_mail_k11_rollup VALUES
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Accepted', 1000, 1000, false, 'none'),
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Returned Undeliverable', NULL, NULL, true, 'k11_suppressed'),
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Canceled', NULL, NULL, true, 'k11_suppressed'),
          (2022, 'NV', '32031', '2022_general', 'Mail', 'Accepted', 500, 500, false, 'none'),
          (2022, 'NV', '32031', '2022_general', 'ALL_SUPPRESSED', 'ALL_SUPPRESSED', NULL, NULL, true, 'k11_suppressed'),
          (2020, 'NV', '32031', '2020_general', 'Mail', 'Accepted', 100, 100, false, 'none'),
          (2020, 'NV', '32031', '2020_general', 'Mail', 'ALL_SUPPRESSED', NULL, NULL, true, 'k11_suppressed'),
          (2018, 'NV', '32031', '2018_general', 'Mail_UOCAVA', 'Accepted', 100, 100, false, 'none'),
          (2018, 'NV', '32031', '2018_general', 'ALL_SUPPRESSED', 'Accepted', NULL, NULL, true, 'k11_suppressed');
    """)
    for table in ("mail_ballots_by_status", "mail_ballot_totals", "mail_lifecycle_funnel_7state"):
        con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")
    rows = con.sql("""
        SELECT "Year", stage_1_requested, stage_2_issued, stage_3_mailed, attrition_undeliverable,
               attrition_spoiled_or_cancelled, attrition_unreturned_outstanding, return_rate,
               stage_4_returned, stage_7_counted, counted_rate_of_returned, rejection_rate_of_returned
        FROM mail_lifecycle_funnel_7state WHERE "State_Abbr" = 'NV'
    """).fetchall()
    assert {r[0] for r in rows} == {2018, 2020, 2022, 2024}
    for year, *values in rows:
        assert values[:7] == [None] * 7, (year, values)
        if year != 2024:
            assert values[7:] == [None] * 4, (year, values)


def test_two_hidden_statuses_still_need_a_positive_companion() -> None:
    con = _mail_sources()
    con.execute("""
        DELETE FROM pa_mail_ballots_by_status;
        INSERT INTO pa_mail_ballots_by_status VALUES
            (2024, '42101', 'Test', 'APPR', 'PENDING', '', 11),
            (2024, '42101', 'Test', 'APPR', 'VOTE RECORDED', '', 50),
            (2024, '42101', 'Test', 'APPR', 'CANCELLED', 'A', NULL),
            (2024, '42101', 'Test', 'APPR', 'CANCELLED', 'B', NULL)
    """)
    assert con.sql(f"""
        SELECT ballots FROM ({answer_sql("mail_ballots_by_status")})
        WHERE "State_Abbr"='PA' ORDER BY ballots NULLS LAST
    """).fetchall() == [(50,), (None,), (None,), (None,)]


def test_mail_ballots_by_status_totals_state_mail_and_town_reports() -> None:
    con = _mail_sources()
    con.execute(f"CREATE TABLE mail_ballots_by_status AS {answer_sql('mail_ballots_by_status')}")
    nv = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_cure_pending),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_returned)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'NV'
    """).fetchone()
    assert nv == (40.0, 60.0, 20.0, 100.0)
    me = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_returned),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_counted)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'ME'
    """).fetchone()
    assert me == (None, None, None, None)
    pa = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_returned),
               sum(ballots) FILTER (WHERE is_spoiled),
               sum(ballots) FILTER (WHERE is_cancelled_other),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_flagged)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'PA'
    """).fetchone()
    assert pa == (None, None, None, None, None)
    ga = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_issued),
               sum(ballots) FILTER (WHERE is_cure_pending),
               sum(ballots) FILTER (WHERE is_rejected)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'GA'
    """).fetchone()
    assert ga == (None, None, None)

    # DuckDB uses \N backreferences in regexp_replace whereas DataFusion uses $N.
    mbt_sql = answer_sql("mail_ballot_totals").replace("'$3-$1-$2'", r"'\3-\1-\2'")
    con.execute(f"CREATE TABLE mail_ballot_totals AS {mbt_sql}")
    # FL 2024 uses eavs_geo_bridge FIPS 12086, suppresses same-date general snapshot 50900, and keeps distinct-date special 50899 as secondary.
    fl_rows = con.execute("""
        SELECT election_id, county_fips_2022, is_primary_cycle_row
        FROM mail_ballot_totals WHERE "State_Abbr" = 'FL' ORDER BY election_id
    """).fetchall()
    assert fl_rows == [
        ("2024_fl_daily_50899", "12086", False),
        ("2024_general", "12086", True),
        ("2027_fl_daily_50901", "12086", True),
    ]
    # PA 2024 comes from pa_sure (not duplicated by pa_dos); PA 2026 primary DOS has NULL rejected.
    pa_rows = con.execute("""
        SELECT election_id, source_dataset_id, rejected, flagged, late
        FROM mail_ballot_totals WHERE "State_Abbr" = 'PA' ORDER BY election_id
    """).fetchall()
    assert pa_rows == [
        ("2024_general", "pa_sure_mail_status_reasons_2024g", None, None, None),
        ("2026_primary", "pa_dos_mail_summary_2026_primary", None, None, None),
    ]
    # CA VoteCal keeps rejected=4.0 while emitting flagged=NULL.
    assert con.execute(
        "SELECT flagged, rejected FROM mail_ballot_totals WHERE \"State_Abbr\" = 'CA'"
    ).fetchone() == (
        None,
        4.0,
    )
    con.execute(
        f"CREATE TABLE mail_lifecycle_funnel_7state AS {answer_sql('mail_lifecycle_funnel_7state')}"
    )
    # All-NULL suppressed GA/ME/NC/PA 2024 rows are unverifiable (funnel_identity_ok IS NULL);
    # no rows conflict (FALSE), and verifiable rows (CA, FL, NV, PA 2026 primary) stay True.
    assert con.execute(
        "SELECT count(*) FROM mail_lifecycle_funnel_7state WHERE funnel_identity_ok IS FALSE"
    ).fetchone() == (0,)
    assert con.execute(
        'SELECT "State_Abbr", election_id FROM mail_lifecycle_funnel_7state '
        "WHERE funnel_identity_ok IS NULL ORDER BY 1, 2"
    ).fetchall() == [
        ("GA", "2024_general"),
        ("ME", "2024_general"),
        ("NC", "2024_general"),
        ("PA", "2024_general"),
    ]
    assert con.execute(
        'SELECT election_id FROM mail_lifecycle_funnel_7state WHERE "State_Abbr" = \'FL\' AND "Year" = 2024 ORDER BY election_id'
    ).fetchall() == [("2024_fl_daily_50899",), ("2024_general",)]

    # No count, balance, or rate can reconstruct any of the hidden status rows.
    panel = con.sql("""SELECT * FROM mail_lifecycle_funnel_7state
        WHERE "State_Abbr" IN ('GA','ME','PA') AND election_id = '2024_general'""").to_arrow_table()
    assert set(panel["State_Abbr"].to_pylist()) == {"GA", "ME", "PA"}
    for row in panel.to_pylist():
        assert row["source_granularity"] == "ballot_level_panel"
        for key in (
            "stage_1_requested",
            "stage_4_returned",
            "stage_7_counted",
            "stage_8_rejected_total",
            "return_rate",
            "rejection_rate_of_returned",
        ):
            assert row[key] is None, key
    rule = _sql_rule("mail_lifecycle_funnel_7state", "ballot_level_panel_k11_clean")
    con.register("panels", panel)
    assert con.execute(rule.replace("${object}", "panels")).fetchone() == (0,)
    for mutation in (
        "1 AS stage_7_counted",
        "10 AS excluded_dropbox_returns",
        "'county_admin_aggregate' AS source_granularity",
        "100 AS stage_4_returned, 99 AS stage_7_counted, NULL AS stage_8_rejected_total",
    ):
        bad = f"(SELECT * REPLACE ({mutation}) FROM panels)"
        assert con.execute(rule.replace("${object}", bad)).fetchone() == (3,), mutation

    # state_mail_ballots: NC adds up the funnel's masked channels; ME RNC returned not rejected;
    # GA sent skips rejected apps & in-person.
    con.execute("""
        CREATE TABLE pennsylvania_mail_requests AS SELECT 2024 AS "Year", '42101' AS county_fips_2022, 80.0 AS returned WHERE false;
        CREATE TABLE nv_mail AS SELECT 2024 AS "Year", '32031' AS county_fips_2022, 1.0 AS sent, 1.0 AS returned, 1.0 AS accepted, 0.0 AS rejected, 0.0 AS cured WHERE false;
        CREATE TABLE ut_mail AS SELECT 2024 AS "Year", '49035' AS county_fips_2022, 'gen' AS election, 1.0 AS accepted, 0.0 AS not_cured, 0.0 AS not_curable, 0.0 AS challenged WHERE false;
        CREATE TABLE or_mail AS SELECT 2024 AS "Year", '41005' AS county_fips_2022, 1.0 AS returned WHERE false;
        CREATE TABLE oh_mail AS SELECT 2024 AS "Year", '39049' AS county_fips_2022, true AS is_sent, true AS is_returned, 1.0 AS ballots WHERE false;
        CREATE TABLE wi_mail AS SELECT '2024-11-05' AS as_of_date, '55025' AS county_fips_2022, 1.0 AS sent, 1.0 AS returned WHERE false;
        CREATE TABLE wa_mail AS SELECT 2024 AS "Year", '53033' AS county_fips_2022, 'gen' AS election, 1.0 AS returned, 1.0 AS accepted, 0.0 AS rejected WHERE false;
        CREATE TABLE nj_mail AS SELECT 2024 AS "Year", '34003' AS county_fips_2022, 'gen' AS election, 1.0 AS accepted WHERE false;
    """)
    sm_sql = answer_sql("state_mail_ballots").replace(
        'FROM pennsylvania_mail_requests r LEFT ANTI JOIN pennsylvania_mail_totals p ON p."Year" = r."Year"',
        'FROM pennsylvania_mail_requests r WHERE NOT EXISTS (SELECT 1 FROM pennsylvania_mail_totals p WHERE p."Year" = r."Year")',
    )
    con.execute(f"CREATE TABLE state_mail_ballots AS {sm_sql}")
    sm = {
        r[0]: r[1:]
        for r in con.execute("""
            SELECT state_admin_mail_source, state_admin_mail_sent, state_admin_mail_returned,
                   state_admin_mail_accepted, state_admin_mail_rejected
            FROM state_mail_ballots
        """).fetchall()
    }
    assert sm["pa_dos_mail"] == (None, None, None, None)
    assert sm["nc_absentee"] == (None, None, None, None)
    assert sm["me_absentee"] == (None, None, None, None)
    assert sm["ga_absentee"] == (None, None, None, None)

    # town_reports: ME RNC not rejected; MA 2020 uses direct mail_ballots_rejected.
    con.execute("""
        CREATE TABLE ma_registration AS SELECT 2020 AS "Year", 'municipality' AS geo_level, 'Boston' AS jurisdiction_name, 100.0 AS registered_voters WHERE false;
        CREATE TABLE ma_turnout AS SELECT 2020 AS "Year", 'Boston' AS town_name, 100.0 AS ballots_cast, 90.0 AS mail_ballots_mailed, 80.0 AS mail_ballots_returned, 60.0 AS mail_ballots_accepted, 60.0 AS mail_ballots_cast, 3.0 AS mail_ballots_rejected;
        CREATE TABLE wi_list_maintenance AS SELECT 2023 AS "Year", '55025' AS county_fips_2022, 'Madison' AS municipality, 1.0 AS total_deactivated, 1.0 AS no_response WHERE false;
        CREATE TABLE rhode_island_audits AS SELECT 2024 AS "Year", 'Providence' AS municipality, 1.0 AS ballots_in_batch, false AS is_sum WHERE false;
        CREATE TABLE mohr_general_finance AS SELECT 2024 AS "Year", 'WI' AS "State_Abbr", '55025' AS county_fips_2022, '1' AS jurisdiction_fips_10, NULL AS ct_town_fips, 'M' AS jurisdiction_name, 'CITY' AS jurisdiction_type, 1.0 AS total_expenditure WHERE false;
        CREATE TABLE local_grants AS SELECT 2024 AS "Year", 'WI' AS "State_Abbr", '55025' AS county_fips_2022, 'City' AS recipient_name, 'M' AS town_name, 1.0 AS total_grant_usd WHERE false;
        CREATE TABLE medsl_2024_precincts AS SELECT 'WI' AS "State_Abbr", '55025' AS county_fips_2022, '1' AS jurisdiction_fips, 'M' AS jurisdiction_name, 'P1' AS precinct, 'US PRESIDENT' AS office, 'GEN' AS stage, 'DEMOCRAT' AS party_simplified, 1.0 AS votes, false AS is_mode_total_duplicate, false AS special, false AS is_residual_or_non_candidate WHERE false;
        CREATE TABLE general_government_spending AS SELECT 2024 AS "Year", 'WI' AS "State_Abbr", '55025' AS county_fips_2022, '1' AS place_id, 'M' AS place_name, 'city' AS place_type, 1.0 AS spending WHERE false;
        CREATE TABLE listed_polling_places AS SELECT 2024 AS "Year", 'WI' AS "State_Abbr", 'A | B' AS jurisdiction_name, 1.0 AS distinct_site_count, 1.0 AS distinct_precinct_count WHERE false;
        CREATE TABLE nyt_precincts_2024 AS SELECT 'WI' AS "State_Abbr", '55025' AS county_fips_2022, 'P1' AS precinct, 1.0 AS votes, 1.0 AS votes_dem, 0.0 AS votes_rep WHERE false;
    """)
    con.execute("CREATE MACRO town_code(x) AS x")
    con.execute("CREATE MACRO town_key(x) AS upper(x)")
    con.execute("CREATE MACRO town_kind(x) AS upper(x)")
    con.execute(
        "CREATE MACRO regexp_match(text, pattern, flags) AS list_value(regexp_extract(text, pattern, 1, flags))"
    )
    con.execute("CREATE MACRO named_struct(k1, v1, k2, v2) AS {'measure': v1, 'value': v2}")
    tr_sql = answer_sql("town_reports").replace("make_array(", "list_value(")
    tr_rows = dict(
        con.execute(f"""
            SELECT measure, sum(value) FROM ({tr_sql})
            WHERE measure IN ('ma_sec_mail_ballots_rejected', 'me_absentee_ballots_rejected')
            GROUP BY 1
        """).fetchall()
    )
    assert tr_rows == {
        "ma_sec_mail_ballots_rejected": 3.0,
        "me_absentee_ballots_rejected": None,
    }

    con.execute("""
        DELETE FROM maine_ballots_by_county;
        INSERT INTO maine_ballots_by_county VALUES
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'ACT', '', 50.0),
          (2024, '23005', NULL, 'MA', 'MV', '', '', 'REJ', '', 3.0),
          (2024, '23001', 'Auburn', 'MA', 'MV', '', '', 'ACT', '', 50.0)
    """)
    assert con.sql(f"""
        SELECT town, sum(value) FROM ({tr_sql}) WHERE measure='me_absentee_ballots_accepted'
        GROUP BY town ORDER BY town
    """).fetchall() == [("AUBURN", 50), ("PORTLAND", None)]

    # One positive below 11 needs a positive companion. Leave the zero
    # and the larger status visible, including on a previously masked input.
    for hidden in (1, None):
        con.execute("DELETE FROM georgia_mail_ballots")
        con.executemany(
            """
            INSERT INTO georgia_mail_ballots VALUES
              (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', ?, '', ?)
        """,
            [("A", 40), ("R", hidden), ("I", 11), ("S", 0)],
        )
        assert con.sql(f"""
            SELECT ballots FROM ({answer_sql("mail_ballots_by_status")})
            WHERE "State_Abbr" = 'GA' ORDER BY ballots NULLS LAST
        """).fetchall() == [(0,), (40,), (None,), (None,)]


def test_b09_m20_m22_mail_lifecycle_statuses_filters_and_precedence() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO election_day(y) AS CAST(y || '-11-05' AS DATE)")
    con.execute(
        "CREATE MACRO election_kind(e) AS CASE WHEN lower(coalesce(e, '')) LIKE '%primary%' THEN 2 ELSE 1 END"
    )
    add_functions(con, "unless", "share", "mail_defect", "reported")
    con.execute("""
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES
          ('23005', 'Cumberland County'), ('13121', 'Fulton County'), ('42101', 'Philadelphia County'),
          ('32031', 'Washoe County'), ('12049', 'Hardee County'), ('06037', 'Los Angeles County')
        ) t(county_fips_2022, county_name);
        CREATE TABLE mail_elections AS SELECT * FROM (VALUES
          ('NV', '2024_general', '2024_general', DATE '2024-11-05', 2024),
          ('CA', '2024_november-general-2024', '2024_general', DATE '2024-11-05', 2024)
        ) t("State_Abbr", label, election_id, election_date, "Year");
        CREATE TABLE nv_washoe_mail_k11_rollup AS SELECT * FROM (VALUES
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Signature Cure Needed', 25, 25, false, 'none'),
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Contact County Clerk', 15, 15, false, 'none'),
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Rejected', 20, 20, false, 'none'),
          (2024, 'NV', '32031', '2024_general', 'Mail', 'Accepted', 40, 40, false, 'none')
        ) t("Year", "State_Abbr", county_fips_2022, election, voting_method, ballot_status, ballot_records, distinct_voters, k_suppressed, suppression_kind);
        CREATE TABLE maine_ballots_by_county AS SELECT * FROM (VALUES
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'ACT', '', 100.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'RNC', '', 5.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'REJ', 'SNR', 3.0),
          (2024, '23005', 'Portland', 'MA', 'MV', '', '', 'REJ', 'BRU', 4.0),
          (2024, '23005', 'Portland', 'IP', 'IP', '', '', 'REJ', 'SNR', 99.0),
          (2024, '23005', 'Portland', 'DB', 'MV', '', '', 'ACT', '', 20.0)
        ) t("Year", county_fips_2022, municipality, rec_type, issued_type, req_type, ballot_type, ballot_status, rejection_reason, ballot_count);
        CREATE TABLE georgia_mail_ballots AS SELECT * FROM (VALUES
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'A', '', 50.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'R', 'SIGNATURE DOES NOT MATCH', 2.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', '', 'APPLICATION REJECTED', 4.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', '', 'CURE PENDING', 6.0),
          (2024, '13121', 'Fulton', 'ADVANCE IN PERSON', 'A', '', 500.0),
          (2024, '13121', 'Fulton', NULL, 'R', 'LATE', 9.0)
        ) t("Year", county_fips_2022, county_name, ballot_style, ballot_status, status_reason, voter_count);
        CREATE TABLE pa_mail_ballots_by_status AS SELECT * FROM (VALUES
          (2024, '42101', 'Philadelphia', 'APPR', 'Vote Recorded', 'RECORD - BALLOT RETURNED', 80.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - UNDELIVERABLE', 4.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - REPLACED', 3.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - VOTER CANCELLED', 2.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - RETURNED AFTER DEADLINE', 5.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - NO SIGNATURE', 1.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Cancelled', 'CANC - OTHER', 7.0),
          (2024, '42101', 'Philadelphia', 'APPR', 'Pending', 'PEND - NOT YET RETURNED', 6.0)
        ) t("Year", county_fips_2022, county_name, application, status, reason, ballots);
        CREATE TABLE pennsylvania_mail_totals AS SELECT * FROM (VALUES
          (2024, '42101', 'Philadelphia', 'general', 'general', 108.0, 90.0, 80.0, 10.0),
          (2026, '42101', 'Philadelphia', 'primary', 'primary', 50.0, 40.0, 35.0, 5.0)
        ) t("Year", county_fips_2022, county_name, election_type, election, total_ballots, returned_ballots, recorded_ballots, cancelled_ballots);
        CREATE TABLE north_carolina_mail_ballots AS SELECT 2024 AS "Year", '2024-11-05' AS election_date,
          '37001' AS county_fips_2022, 'ALAMANCE' AS county_name, 'domestic_mail' AS mail_channel,
          100.0 AS ballots_requested, 90.0 AS ballots_sent, 80.0 AS ballots_returned, 5.0 AS ballots_flagged_defect,
          2.0 AS ballots_cured, 1.0 AS ballots_substituted_in_person, 75.0 AS ballots_accepted, 5.0 AS ballots_rejected_total,
          2.0 AS ballots_undeliverable, 1.0 AS ballots_spoiled_or_cancelled, 1.0 AS rej_postal_late,
          1.0 AS rej_signature_mismatch, 1.0 AS rej_signature_missing, 1.0 AS rej_envelope_objective, 1.0 AS rej_other_admin,
          80 AS returned_with_dates, 0.2 AS share_arrived_by_t7, 0.4 AS share_arrived_by_t3, 0.7 AS share_arrived_by_t1,
          0.9 AS share_arrived_by_t0, 0.1 AS share_arrived_post_eday, 5.0 AS median_send_to_return_days;
        CREATE TABLE eavs_geo_bridge AS SELECT '2024|FL|hardee' AS eavs_row_id, '12049' AS county_fips_2022;
        CREATE TABLE jurisdictions AS SELECT '2024|FL|hardee' AS eavs_row_id, 2024 AS "Year", 'FL' AS "State_Abbr",
          '9999900000' AS "FIPSCode", 'HARDEE COUNTY' AS "Jurisdiction_Name", '99999' AS county_fips_2022,
          1200.0 AS mail_trans_tot, 979.0 AS mail_ret, 10.0 AS mail_cure_tot, 3.0 AS mail_cure_count,
          0.0 AS mail_inperprov, 979.0 AS mail_count, 7.0 AS mail_rej_tot, 2.0 AS mail_undel, 1.0 AS mail_spoil,
          218.0 AS mail_unret, 2.0 AS mail_rej_late, 0.0 AS mail_rej_postmark, 2.0 AS mail_rej_nomatchsign,
          2.0 AS mail_rej_novotersign, 1.0 AS mail_rej_nowitnsign, 0.0 AS mail_rej_unofenvel,
          0.0 AS mail_rej_missballot, 0.0 AS mail_rej_nosecrenvel, 0.0 AS mail_rej_multballot,
          0.0 AS mail_rej_unsealenvel, 0.0 AS mail_rej_noaddress, 0.0 AS mail_rej_noreqdoc, 0.0 AS mail_rej_noeosign,
          CAST(NULL AS VARCHAR) AS wrong_row, CAST(NULL AS VARCHAR) AS wrong_county;
        CREATE TABLE florida_mail_ballots AS SELECT * FROM (VALUES
          (2024, '50900', '11/05/2024', '12049', 'HARDEE', 'Voted Vote-by-Mail', 10.0),
          (2024, '50900', '11/05/2024', '12049', 'HARDEE', 'Provided', 5.0),
          (2024, '50901', '08/20/2024', '12049', 'HARDEE', 'Voted Vote-by-Mail', 4.0),
          (2024, '50901', '08/20/2024', '12049', 'HARDEE', 'Provided', 2.0)
        ) t("Year", election_number, election_date, county_fips_2022, county_name, stat_type, grand_total);
        CREATE TABLE california_mail_ballots AS SELECT 2024 AS "Year", 'general' AS election, '06037' AS county_fips_2022,
          'Los Angeles' AS county_name, 100.0 AS vbm_issued, 80.0 AS vbm_returned, 76.0 AS vbm_accepted, 4.0 AS vbm_rejected,
          1.0 AS rej_not_received_on_time, 1.0 AS rej_non_matching_signature, 1.0 AS rej_no_voter_signature,
          1.0 AS rej_ballot_missing_from_envelope, 0.0 AS rej_multiple_ballots_in_envelope,
          0.0 AS rej_missing_or_incorrect_address, 0.0 AS rej_no_id_provided,
          0.0 AS rej_voter_already_voted, 0.0 AS rej_contact_county_other;
        CREATE TABLE wi_mail (as_of_date VARCHAR, county_fips_2022 VARCHAR, sent DOUBLE, returned DOUBLE);
        CREATE TABLE pennsylvania_mail_requests ("Year" INT, county_fips_2022 VARCHAR, returned DOUBLE);
        CREATE TABLE nv_mail ("Year" INT, county_fips_2022 VARCHAR, sent DOUBLE, returned DOUBLE, accepted DOUBLE, rejected DOUBLE, cured DOUBLE);
        CREATE TABLE ut_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, accepted DOUBLE, not_cured DOUBLE, not_curable DOUBLE, challenged DOUBLE);
        CREATE TABLE or_mail ("Year" INT, county_fips_2022 VARCHAR, returned DOUBLE);
        CREATE TABLE oh_mail ("Year" INT, county_fips_2022 VARCHAR, is_sent INT, is_returned INT, ballots DOUBLE);
        CREATE TABLE wa_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, returned DOUBLE, accepted DOUBLE, rejected DOUBLE);
        CREATE TABLE nj_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, accepted DOUBLE);
    """)
    # Exercise classification above k. The small-cell fixture above covers privacy.
    con.execute("""
        ALTER TABLE maine_ballots_by_county ALTER ballot_count TYPE DOUBLE;
        ALTER TABLE georgia_mail_ballots ALTER voter_count TYPE DOUBLE;
        ALTER TABLE pa_mail_ballots_by_status ALTER ballots TYPE DOUBLE;
        UPDATE maine_ballots_by_county SET ballot_count = 11 * ballot_count;
        UPDATE georgia_mail_ballots SET voter_count = 11 * voter_count;
        UPDATE pa_mail_ballots_by_status SET ballots = 11 * ballots;
    """)
    con.execute(f"CREATE TABLE mail_ballots_by_status AS {answer_sql('mail_ballots_by_status')}")
    assert con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_cure_pending),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_returned)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'NV'
    """).fetchone() == (40.0, 60.0, 20.0, 100.0)
    assert con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_returned),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_counted)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'ME'
    """).fetchone() == (1188, 88, 33, 1100)
    assert con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_returned),
               sum(ballots) FILTER (WHERE is_flagged),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_cancelled_other)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'PA'
    """).fetchone() == (946, 66, 66, 77)
    con.execute(f"CREATE TABLE mail_ballot_totals AS {_duck_answer_sql('mail_ballot_totals')}")
    pa_dos = con.execute(
        "SELECT rejected FROM mail_ballot_totals WHERE \"State_Abbr\" = 'PA' AND election_id = '2026_primary'"
    ).fetchone()
    assert pa_dos == (None,)
    assert (
        con.execute(
            "SELECT count(*) FROM mail_ballot_totals WHERE \"State_Abbr\" = 'PA' AND election_id = '2024_general'"
        ).fetchone()[0]
        == 1
    )
    assert con.execute(
        "SELECT flagged, rejected FROM mail_ballot_totals WHERE \"State_Abbr\" = 'CA'"
    ).fetchone() == (None, 4.0)
    fl_rows = con.execute(
        "SELECT election_id, county_fips_2022, is_primary_cycle_row FROM mail_ballot_totals WHERE \"State_Abbr\" = 'FL' ORDER BY 1"
    ).fetchall()
    assert fl_rows == [("2024_fl_daily_50901", "12049", False), ("2024_general", "12049", True)]
    # M-22: Hardee 12049 (counted=979 + rejected=7 > returned=979) fails funnel_identity_ok and masks rates.
    con.execute(
        f"CREATE TABLE mail_lifecycle_funnel_7state AS {answer_sql('mail_lifecycle_funnel_7state')}"
    )
    add_functions(con, "code")
    hardee = con.execute(f"""
        SELECT county_fips_2022, mail_funnel_unreturned_rate, mail_funnel_late_rejection_rate
        FROM ({answer_sql("mail_ballot_tracking")})
        WHERE county_fips_2022 = '12049'
    """).fetchone()
    assert hardee == ("12049", None, None)
    # M-20: state_mail_ballots mirrors GA & ME filters.
    smb = {
        r[0]: r[1:]
        for r in con.execute(f"""
            SELECT state_admin_mail_source, state_admin_mail_sent, state_admin_mail_returned,
                   state_admin_mail_accepted, state_admin_mail_rejected
            FROM ({_duck_answer_sql("state_mail_ballots")})
        """).fetchall()
    }
    assert smb["ga_absentee"] == (572, None, 550, 22)
    assert smb["me_absentee"] == (1232, 1188, 1100, 33)


def test_sure_server_groups_are_masked_before_the_answer(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    project = load_project(answers.ROOT / "project.ddk.json")
    name = "pa_mail_ballots_by_status"
    table = next(t for t in plan_tables(project) if t.name == name)
    job, _ = write_job(project, [table], {name: [Path("raw.parquet")] * 2}, tmp_path)
    inputs = {
        "counties": pa.table(
            {
                "State_Abbr": ["PA"],
                "county_key": ["TEST"],
                "county_name": ["TEST"],
                "county_fips_2022": ["42001"],
            }
        )
    }
    for i, counts in enumerate(((1, 11, 40), (11, 12, 40))):
        inputs[f"{name}_raw_{i}"] = pa.Table.from_pylist(
            [
                {
                    "county": " test " if pos == 0 else "TEST",
                    "year": str(2024 + 2 * i),
                    "application": "APPROVED",
                    "status": "CANCELLED",
                    "reason": str(pos),
                    "row_count": str(n),
                }
                for pos, n in enumerate(counts)
            ]
        )
    rows = _run_docspec(
        tmp_path, inputs, job["steps"], [(name, ["Year", "reason", "ballots"], ["Year", "reason"])]
    )[name]
    assert [row["ballots"] for row in rows] == [None, None, 40, 11, 12, 40]


@pytest.mark.parametrize(
    "counted,rejected,mailed,valid",
    [
        (10299, 12, 12000, False),
        (9990, 20, 12000, False),
        (10001, None, 12000, False),
        (None, 10001, 12000, False),
        (9980, 20, 9999, False),
        (9980, 20, 12000, True),
    ],
)
def test_florida_keeps_counts_but_only_rates_consistent_rows(counted, rejected, mailed, valid):
    con = _mail_sources()
    con.execute(
        """CREATE OR REPLACE TABLE jurisdictions AS SELECT * REPLACE (
             10000.0 AS mail_ret, ?::DOUBLE AS mail_count, ?::DOUBLE AS mail_rej_tot,
             ?::DOUBLE AS mail_trans_tot) FROM jurisdictions""",
        [counted, rejected, mailed],
    )
    for name in ("mail_ballots_by_status", "mail_ballot_totals"):
        con.execute(f"CREATE TABLE {name} AS {_duck_answer_sql(name)}")
    con.execute("""
        UPDATE mail_ballot_totals SET by_t7=0.2, by_t3=0.4, by_t1=0.6, by_t0=0.8, after_t0=0.2
        WHERE "State_Abbr"='FL'
    """)
    (row,) = (
        con.sql(f"""
        SELECT * FROM ({_duck_answer_sql("mail_lifecycle_funnel_7state")})
        WHERE "State_Abbr"='FL' AND election_id='2024_general'
    """)
        .to_arrow_table()
        .to_pylist()
    )
    assert (row["stage_4_returned"], row["stage_7_counted"], row["stage_8_rejected_total"]) == (
        10000,
        counted,
        rejected,
    )
    assert row["funnel_identity_ok"] is valid
    rates = {k: v for k, v in row.items() if "_share_" in k or "_rate" in k}
    assert len(rates) == 12
    if valid:
        assert rates["counted_rate_of_returned"] == 0.998
        assert rates["rejection_rate_of_returned"] == 0.002
        assert rates["return_rate"] == 0.833333
        assert rates["arrival_share_by_t0"] == 0.8
    else:
        assert all(v is None for v in rates.values()), rates


def test_b2b_bounded_disclosure_null_patterns_closed_and_enforced() -> None:
    """Close all three B2b revealing NULL patterns in mail_ballot_totals and funnel contract."""
    con = _mail_sources()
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
        INSERT INTO georgia_mail_ballots VALUES
          -- Pattern (b) in counted CTE: unreturned status hidden (5), returned >= 11 visible.
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'A', '', 50.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'R', 'SIGNATURE DOES NOT MATCH', 15.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'I', '', 5.0),
          (2024, '13121', 'Fulton', 'ABSENTEE BY MAIL', 'S', '', 12.0);
        INSERT INTO north_carolina_mail_ballots VALUES
          -- Pattern (a): req - sent = 4 in 1..10. Must hide requested, issued, mailed AND outcomes.
          (2024, '2024-11-05', '37001', 'A', 'domestic_mail',
           204, 200, 150, 20, 0, 0, 130, 20, 0, 0, 20, 0, 0, 0, 0, 150, 0.2, 0.5, 0.8, 1.0, 0.0, 4.0),
          -- Pattern (b): sent - returned = 5 in 1..10. Must hide mailed AND returned/outcomes.
          (2024, '2024-11-05', '37003', 'B', 'uocava_mail',
           100, 100, 95, 20, 0, 0, 75, 20, 0, 0, 20, 0, 0, 0, 0, 95, 0.2, 0.5, 0.8, 1.0, 0.0, 4.0),
          -- Pattern (c): rejected=0, returned_with_dates=100, post-E-Day arrival=3 in 1..10.
          -- Must keep rej_postal_late=0 visible while hiding arrival_share_by_t0/post_t0.
          (2024, '2024-11-05', '37005', 'C', 'domestic_mail',
           200, 200, 100, 0, 0, 0, 100, 0, 0, 0, 0, 0, 0, 0, 0, 100, 0.2, 0.5, 0.8, 0.97, 0.03, 4.0),
          -- Pattern (d) / MEDIUM-1: ballots_returned - returned_with_dates = 4 in 1..10.
          -- Must hide stage_4_returned alongside arrival_curve_n so undated gap stays hidden.
          (2024, '2024-11-05', '37007', 'D', 'domestic_mail',
           200, 200, 100, 0, 0, 0, 100, 0, 0, 0, 0, 0, 0, 0, 0, 96, 0.2, 0.5, 0.8, 1.0, 0.0, 4.0);
    """)
    for table in ("mail_ballots_by_status", "mail_ballot_totals", "mail_lifecycle_funnel_7state"):
        con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")

    got = {
        (r[0], r[1]): r[2:]
        for r in con.execute("""
            SELECT "State_Abbr", county_fips_2022,
                   stage_1_requested, stage_2_issued, stage_3_mailed, stage_4_returned,
                   stage_8_rejected_total, rej_postal_late,
                   arrival_curve_n, arrival_share_by_t0, arrival_share_post_t0
            FROM mail_lifecycle_funnel_7state
            WHERE "State_Abbr" IN ('GA', 'NC')
        """).fetchall()
    }
    # Pattern (a) & (b): coupled sent + outcomes all NULL.
    assert got[("NC", "37001")][:6] == (None, None, None, None, None, None)
    assert got[("NC", "37003")][:6] == (None, None, None, None, None, None)
    assert got[("GA", "13121")][:6] == (None, None, None, None, None, None)
    # Pattern (c): rejected=0 keeps rej_postal_late=0 while by_t0/post_t0 stay NULL.
    assert got[("NC", "37005")] == (200, 200, 200, 100, 0, 0, 100, None, None)
    # Pattern (d) / MEDIUM-1: arrival_small hides stage_4_returned and arrival_curve_n together.
    assert got[("NC", "37007")] == (200, 200, 200, None, None, None, None, None, None)

    rule = _sql_rule("mail_lifecycle_funnel_7state", "ballot_level_panel_k11_clean")
    assert con.execute(rule.replace("${object}", "mail_lifecycle_funnel_7state")).fetchone() == (0,)

    # Planted negative controls proving the contract rule rejects all four B2b patterns.
    base_nc = "(SELECT * FROM mail_lifecycle_funnel_7state WHERE county_fips_2022 = '37005')"
    for mutation in (
        "NULL AS stage_1_requested",
        "NULL AS stage_2_issued",
        "NULL AS stage_3_mailed",
        "NULL AS arrival_curve_n",
        "NULL AS rej_postal_late",
    ):
        bad = f"(SELECT * REPLACE ({mutation}) FROM {base_nc})"
        assert con.execute(rule.replace("${object}", bad)).fetchone() == (1,), mutation


def _mail_ballot_tracking_fixture() -> pa.Table:
    """Fixture with literal `_general` elections and a planted `2024Xgeneral` negative control."""
    base = {
        "Year": 2024,
        "mail_channel": "domestic_mail",
        "funnel_identity_ok": True,
        "stage_1_requested": 100.0,
        "stage_2_issued": 100.0,
        "stage_3_mailed": 100.0,
        "stage_4_returned": 80.0,
        "stage_6a_cured_accepted": 2.0,
        "stage_6_cured_or_substituted": 2.0,
        "stage_7_counted": 76.0,
        "rej_postal_late": 1.0,
        "return_rate": 0.8,
        "postal_late_share_of_returned": 0.0125,
    }
    return pa.Table.from_pylist(
        [
            base | {"election_id": "2024_general", "county_fips_2022": "06037"},
            base | {"election_id": " 2024_GENERAL ", "county_fips_2022": "32031"},
            # Planted negative control: unescaped LIKE '%_general' matches 'X' as wildcard.
            base | {"election_id": "2024Xgeneral", "county_fips_2022": "12086"},
            base | {"election_id": "2024_primary", "county_fips_2022": "42101"},
        ]
    )


def test_mail_ballot_tracking_ends_with_general_rejects_wildcard_char() -> None:
    """DuckDB runs raw `mail_ballot_tracking.sql` with no ESCAPE rewrite and rejects `2024Xgeneral`."""
    con = duckdb.connect()
    add_functions(con, "code", "unless", "share")
    con.register("mail_lifecycle_funnel_7state", _mail_ballot_tracking_fixture())
    rows = con.execute(
        f'SELECT "Year", county_fips_2022, mail_funnel_channel, '
        f"mail_funnel_unreturned_rate, mail_funnel_late_rejection_rate "
        f"FROM ({answer_sql('mail_ballot_tracking')}) ORDER BY county_fips_2022"
    ).fetchall()
    assert rows == [
        (2024, "06037", "domestic_mail", pytest.approx(0.2), pytest.approx(0.0125)),
        (2024, "32031", "domestic_mail", pytest.approx(0.2), pytest.approx(0.0125)),
    ]


def test_mail_ballot_tracking_ends_with_general_docspec_parity(tmp_path: Path) -> None:
    """DocSpec DataFusion matches DuckDB on `mail_ballot_tracking.sql`, rejecting `2024Xgeneral`."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")
    fixture = _mail_ballot_tracking_fixture()
    cols = [
        "Year",
        "county_fips_2022",
        "mail_funnel_channel",
        "mail_funnel_unreturned_rate",
        "mail_funnel_late_rejection_rate",
    ]
    in_path = tmp_path / "mail_lifecycle_funnel_7state.parquet"
    out_path = tmp_path / "out_mail_ballot_tracking.parquet"
    pq.write_table(fixture, in_path)
    spec_path = tmp_path / "job.json"
    spec_path.write_text(
        json.dumps(
            {
                "id": "mail_ballot_tracking_parity",
                "scratch": str(tmp_path.resolve()),
                "functions": [{"path": str(answers.ROOT / "functions")}],
                "inputs": [
                    {
                        "kind": "parquet",
                        "name": "mail_lifecycle_funnel_7state",
                        "path": str(in_path.resolve()),
                    }
                ],
                "steps": [
                    {
                        "name": "mail_ballot_tracking",
                        "sql": answer_sql("mail_ballot_tracking"),
                        "materialize": True,
                    }
                ],
                "outputs": [
                    {
                        "name": "mail_ballot_tracking",
                        "path": str(out_path.resolve()),
                        "sql": (
                            f"SELECT {', '.join(f'{c!r}'.replace(chr(39), chr(34)) for c in cols)}, "
                            '"Year" AS sort_0, "county_fips_2022" AS sort_1 '
                            "FROM mail_ballot_tracking"
                        ),
                        "settings": {
                            "profile": "whole",
                            "row_group_rows": 65536,
                            "order_by": ["sort_0", "sort_1"],
                            "columns": cols,
                            "dictionary_columns": [],
                            "delta_columns": [],
                            "key_column": None,
                            "created_by": "dad_data",
                            "footer_limit": 1 << 20,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    done = subprocess.run(
        [docspec, "--limits", str(answers.HERE / "limits.json"), "job", "--spec", str(spec_path)],
        check=False,
        cwd=answers.ROOT,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    df_rows = pq.read_table(out_path).to_pylist()

    con = duckdb.connect()
    add_functions(con, "code", "unless", "share")
    con.register("mail_lifecycle_funnel_7state", fixture)
    duck_rows = (
        con.sql(
            f"SELECT {', '.join(f'{c!r}'.replace(chr(39), chr(34)) for c in cols)} "
            f'FROM ({answer_sql("mail_ballot_tracking")}) ORDER BY "Year", "county_fips_2022"'
        )
        .to_arrow_table()
        .to_pylist()
    )

    assert [row["county_fips_2022"] for row in df_rows] == ["06037", "32031"]
    assert len(df_rows) == len(duck_rows)
    for got, exp in zip(df_rows, duck_rows, strict=True):
        assert got["Year"] == exp["Year"]
        assert got["county_fips_2022"] == exp["county_fips_2022"]
        assert got["mail_funnel_channel"] == exp["mail_funnel_channel"]
        assert got["mail_funnel_unreturned_rate"] == pytest.approx(
            exp["mail_funnel_unreturned_rate"]
        )
        assert got["mail_funnel_late_rejection_rate"] == pytest.approx(
            exp["mail_funnel_late_rejection_rate"]
        )
